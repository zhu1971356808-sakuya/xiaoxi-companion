"""梗百科与分群黑话引擎（SQLite WAL + FTS5 Trigram + 原文引证防幻觉 + 冲突审核队列）。

核心保障：
1. 存储于 `<memory_home>/meme_slang.db`（WAL 模式 + FTS5 trigram 虚拟表，不支持 trigram 时自动回落 LIKE）；
2. 原文逐字引证校验 `verify_evidence_quote(source_text, quote)`：标准化空白与标点后必须字面命中原文，拒绝无据臆造；
3. 只追加 + 冲突审核队列：同 scope 已存在词条绝不静默覆盖定义——定义不同时自动入 `review_queue(status='pending')`，并无损合并新别名与新标签；
4. 群黑话严格隔离且优先：`lookup_slang_for_text` 先查 `group:<id>` 再查 `global` 并按词条去重，确保本群梗永远覆盖全网定义，且不同群互不串味；
5. `format_slang_context_block` 仅生成临时 user 尾部提示块，绝不污染系统提示词前缀缓存。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from platform_compat import default_memory_home
from xiaoxi_web_reader import safe_http_get, strip_injection_fences, validate_public_url

_DB_LOCK = threading.RLock()
_MOEGIRL_ALLOWED_HOSTS = {
    "zh.moegirl.org.cn",
    "mzh.moegirl.org.cn",
    "moegirl.org.cn",
    "zh.moegirl.org",
    "moegirl.uk",
}

# Remove all Unicode punctuation, symbols, and whitespace when checking verbatim grounding
_PUNCT_WS_RE = re.compile(
    r"[\s\u3000\u00a0\u200b-\u200f\ufeff"
    r"!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~"
    r"，。！？；：、“”‘’（）【】《》〈〉「」『』〔〕—–…·～~、·•]+"
)
_CJK_OR_WORD_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}")


# =============================================================================
# 1. NORMALIZATION & VERBATIM QUOTE ANTI-HALLUCINATION
# =============================================================================
def _normalize_verbatim(text: str) -> str:
    """Normalize NFKC width, lowercase ASCII, and strip whitespace & punctuation."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).lower()
    s = _PUNCT_WS_RE.sub("", s)
    return s


def verify_evidence_quote(source_text: str, quote: str, *, min_chars: int = 3) -> bool:
    """原文引证防幻觉校验：标准化空白与标点后，验证 quote 必须字面出现在 source_text 中。"""
    norm_src = _normalize_verbatim(source_text)
    norm_q = _normalize_verbatim(quote)
    if not norm_src or not norm_q:
        return False
    # Reject trivially short quotes (1-2 chars could falsely match unrelated text)
    # unless the entire normalized source itself matches verbatim and has >= 2 chars.
    if len(norm_q) < max(2, int(min_chars)):
        if len(norm_q) >= 2 and norm_q == norm_src:
            return True
        return False
    return norm_q in norm_src


def _normalize_scope(scope: str = "global", group_id: str = "") -> str:
    gid = str(group_id or "").strip()
    if gid:
        if gid.lower().startswith("group:"):
            gid = gid.split(":", 1)[1].strip()
        if gid:
            return f"group:{gid}"
    sc = str(scope or "global").strip()
    if not sc or sc.lower() == "global":
        return "global"
    if sc.lower().startswith("group:"):
        tail = sc.split(":", 1)[1].strip()
        return f"group:{tail}" if tail else "global"
    return sc


def _clean_str_list(items: Optional[Iterable[Any]], *, exclude: Optional[str] = None) -> List[str]:
    out: List[str] = []
    seen = set()
    excl_low = str(exclude or "").strip().lower()
    for raw in items or []:
        s = strip_injection_fences(re.sub(r"\s+", " ", str(raw or "")).strip())
        if not s:
            continue
        low = s.lower()
        if excl_low and low == excl_low:
            continue
        if low not in seen:
            seen.add(low)
            out.append(s)
    return out


def _merge_unique_str_lists(existing: Sequence[str], incoming: Sequence[str], *, exclude: str = "") -> Tuple[List[str], List[str]]:
    """Merge incoming unique items preserving order; returns (merged, newly_added)."""
    merged: List[str] = []
    seen = set()
    excl_low = str(exclude or "").strip().lower()
    for s in existing:
        clean = str(s or "").strip()
        if not clean:
            continue
        low = clean.lower()
        if excl_low and low == excl_low:
            continue
        if low not in seen:
            seen.add(low)
            merged.append(clean)
    added: List[str] = []
    for s in incoming:
        clean = strip_injection_fences(re.sub(r"\s+", " ", str(s or "")).strip())
        if not clean:
            continue
        low = clean.lower()
        if excl_low and low == excl_low:
            continue
        if low not in seen:
            seen.add(low)
            merged.append(clean)
            added.append(clean)
    return merged, added


def _json_loads_list(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x or "").strip()]
    except Exception:
        pass
    return []


# =============================================================================
# 2. SQLITE WAL + FTS5 TRIGRAM STORAGE LAYER
# =============================================================================
def get_slang_db_path(memory_home: Optional[str] = None) -> Path:
    mh = memory_home or default_memory_home()
    return Path(mh) / "meme_slang.db"


def _connect(memory_home: Optional[str] = None) -> sqlite3.Connection:
    db_path = get_slang_db_path(memory_home)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _has_fts_table(con: sqlite3.Connection) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='terms_fts'"
    ).fetchone()
    return row is not None


def _ensure_schema(con: sqlite3.Connection) -> bool:
    """Create tables and FTS5 trigram virtual table (gracefully falling back if trigram unavailable).

    Returns True if FTS5 trigram virtual table is active, False if LIKE fallback mode.
    """
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS terms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL DEFAULT 'global',
            term TEXT NOT NULL,
            aliases_json TEXT NOT NULL DEFAULT '[]',
            definition TEXT NOT NULL,
            source_type TEXT NOT NULL DEFAULT 'manual',
            source_url TEXT NOT NULL DEFAULT '',
            evidence_quote TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(scope, term)
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_terms_scope_term ON terms(scope, term COLLATE NOCASE)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_terms_updated ON terms(updated_at DESC)")

    con.execute(
        """
        CREATE TABLE IF NOT EXISTS review_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL,
            term TEXT NOT NULL,
            existing_definition TEXT NOT NULL,
            proposed_definition TEXT NOT NULL,
            evidence_quote TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at REAL NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_review_status_scope ON review_queue(status, scope, created_at DESC)")

    fts_ready = _has_fts_table(con)
    if not fts_ready:
        try:
            con.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS terms_fts USING fts5(
                    term_id UNINDEXED,
                    scope UNINDEXED,
                    term,
                    aliases_text,
                    definition,
                    tags_text,
                    tokenize='trigram'
                )
                """
            )
            fts_ready = True
        except sqlite3.OperationalError:
            fts_ready = False
    con.commit()
    return fts_ready


def _sync_fts_row(
    con: sqlite3.Connection,
    *,
    term_id: int,
    scope: str,
    term: str,
    aliases: Sequence[str],
    definition: str,
    tags: Sequence[str],
) -> None:
    if not _has_fts_table(con):
        return
    try:
        con.execute("DELETE FROM terms_fts WHERE term_id = ?", (int(term_id),))
        con.execute(
            "INSERT INTO terms_fts (term_id, scope, term, aliases_text, definition, tags_text) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(term_id),
                scope,
                term,
                " ".join(aliases),
                definition,
                " ".join(tags),
            ),
        )
    except sqlite3.OperationalError:
        pass


def init_slang_db(memory_home: Optional[str] = None) -> Dict[str, Any]:
    """初始化词库数据库，返回路径、WAL 模式状态与 FTS5 trigram 可用状态。"""
    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            fts_ready = _ensure_schema(con)
            mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            return {
                "ok": True,
                "db_path": str(get_slang_db_path(memory_home)),
                "journal_mode": str(mode),
                "fts5_trigram": bool(fts_ready),
            }
        finally:
            con.close()


def _row_to_term_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "scope": str(row["scope"]),
        "term": str(row["term"]),
        "aliases": _json_loads_list(row["aliases_json"]),
        "definition": str(row["definition"]),
        "source_type": str(row["source_type"]),
        "source_url": str(row["source_url"]),
        "evidence_quote": str(row["evidence_quote"]),
        "tags": _json_loads_list(row["tags_json"]),
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def _row_to_review_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "scope": str(row["scope"]),
        "term": str(row["term"]),
        "existing_definition": str(row["existing_definition"]),
        "proposed_definition": str(row["proposed_definition"]),
        "evidence_quote": str(row["evidence_quote"]),
        "source_url": str(row["source_url"]),
        "status": str(row["status"]),
        "created_at": float(row["created_at"]),
    }


# =============================================================================
# 3. APPEND-ONLY UPSERT & CONFLICT REVIEW QUEUE
# =============================================================================
def _upsert_term_append_only(
    con: sqlite3.Connection,
    *,
    scope: str,
    term: str,
    definition: str,
    aliases: Optional[Iterable[Any]] = None,
    tags: Optional[Iterable[Any]] = None,
    source_type: str = "manual",
    source_url: str = "",
    evidence_quote: str = "",
) -> Dict[str, Any]:
    clean_scope = _normalize_scope(scope)
    clean_term = strip_injection_fences(re.sub(r"\s+", " ", str(term or "")).strip())
    clean_def = strip_injection_fences(re.sub(r"\s+", " ", str(definition or "")).strip())
    clean_quote = strip_injection_fences(re.sub(r"\s+", " ", str(evidence_quote or "")).strip())
    clean_url = str(source_url or "").strip()[:500]
    clean_src_type = str(source_type or "manual").strip()[:40]

    if not clean_term or not clean_def:
        return {"ok": False, "action": "rejected", "reason": "missing_term_or_definition"}

    in_aliases = _clean_str_list(aliases, exclude=clean_term)
    in_tags = _clean_str_list(tags)
    now = time.time()

    existing = con.execute(
        "SELECT * FROM terms WHERE scope = ? AND term = ? COLLATE NOCASE LIMIT 1",
        (clean_scope, clean_term),
    ).fetchone()

    if existing is None:
        cur = con.execute(
            """
            INSERT INTO terms (
                scope, term, aliases_json, definition, source_type, source_url,
                evidence_quote, tags_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_scope,
                clean_term,
                json.dumps(in_aliases, ensure_ascii=False),
                clean_def,
                clean_src_type,
                clean_url,
                clean_quote,
                json.dumps(in_tags, ensure_ascii=False),
                now,
                now,
            ),
        )
        tid = int(cur.lastrowid)
        _sync_fts_row(
            con,
            term_id=tid,
            scope=clean_scope,
            term=clean_term,
            aliases=in_aliases,
            definition=clean_def,
            tags=in_tags,
        )
        return {
            "ok": True,
            "action": "inserted",
            "term_id": tid,
            "scope": clean_scope,
            "term": clean_term,
            "aliases": in_aliases,
            "tags": in_tags,
        }

    # Term ALREADY EXISTS in this scope -> NEVER silently overwrite definition!
    tid = int(existing["id"])
    old_term = str(existing["term"])
    old_def = str(existing["definition"])
    old_aliases = _json_loads_list(existing["aliases_json"])
    old_tags = _json_loads_list(existing["tags_json"])

    merged_aliases, added_aliases = _merge_unique_str_lists(old_aliases, in_aliases, exclude=old_term)
    merged_tags, added_tags = _merge_unique_str_lists(old_tags, in_tags)

    if added_aliases or added_tags:
        con.execute(
            "UPDATE terms SET aliases_json = ?, tags_json = ?, updated_at = ? WHERE id = ?",
            (
                json.dumps(merged_aliases, ensure_ascii=False),
                json.dumps(merged_tags, ensure_ascii=False),
                now,
                tid,
            ),
        )
        _sync_fts_row(
            con,
            term_id=tid,
            scope=clean_scope,
            term=old_term,
            aliases=merged_aliases,
            definition=old_def,
            tags=merged_tags,
        )

    same_def = _normalize_verbatim(old_def) == _normalize_verbatim(clean_def)
    if same_def:
        return {
            "ok": True,
            "action": "merged_metadata",
            "term_id": tid,
            "scope": clean_scope,
            "term": old_term,
            "added_aliases": added_aliases,
            "added_tags": added_tags,
        }

    # Check whether an identical pending review item already exists
    dup_rev = con.execute(
        """
        SELECT id FROM review_queue
        WHERE scope = ? AND term = ? COLLATE NOCASE AND status = 'pending' AND proposed_definition = ?
        LIMIT 1
        """,
        (clean_scope, old_term, clean_def),
    ).fetchone()
    if dup_rev is not None:
        review_id = int(dup_rev["id"])
    else:
        rcur = con.execute(
            """
            INSERT INTO review_queue (
                scope, term, existing_definition, proposed_definition,
                evidence_quote, source_url, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                clean_scope,
                old_term,
                old_def,
                clean_def,
                clean_quote,
                clean_url,
                now,
            ),
        )
        review_id = int(rcur.lastrowid)

    return {
        "ok": True,
        "action": "queued_conflict",
        "term_id": tid,
        "review_id": review_id,
        "scope": clean_scope,
        "term": old_term,
        "existing_definition": old_def,
        "proposed_definition": clean_def,
        "added_aliases": added_aliases,
        "added_tags": added_tags,
    }


def ingest_candidates(
    candidates: Sequence[Dict[str, Any]],
    source_text: str,
    *,
    scope: str = "global",
    source_type: str = "bili",
    source_url: str = "",
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """批量入库候选梗词条：逐条执行原文逐字引证校验，未命中原文的幻觉候选一律拒收；同词冲突入审核队列。"""
    clean_scope = _normalize_scope(scope)
    inserted: List[Dict[str, Any]] = []
    merged: List[Dict[str, Any]] = []
    queued_conflicts: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []

    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            _ensure_schema(con)
            for idx, cand in enumerate(candidates or []):
                if not isinstance(cand, dict):
                    rejected.append({"index": idx, "term": "", "reason": "invalid_candidate_type"})
                    continue
                term = str(cand.get("term") or "").strip()
                definition = str(cand.get("definition") or "").strip()
                quote = str(cand.get("evidence_quote") or cand.get("quote") or "").strip()
                if not term or not definition:
                    rejected.append({"index": idx, "term": term, "reason": "missing_term_or_definition"})
                    continue
                if not quote or not verify_evidence_quote(source_text, quote):
                    rejected.append(
                        {
                            "index": idx,
                            "term": term,
                            "quote": quote,
                            "reason": "ungrounded_quote",
                        }
                    )
                    continue

                cand_scope = _normalize_scope(str(cand.get("scope") or clean_scope))
                res = _upsert_term_append_only(
                    con,
                    scope=cand_scope,
                    term=term,
                    definition=definition,
                    aliases=cand.get("aliases"),
                    tags=cand.get("tags"),
                    source_type=str(cand.get("source_type") or source_type),
                    source_url=str(cand.get("source_url") or source_url),
                    evidence_quote=quote,
                )
                act = res.get("action")
                if act == "inserted":
                    inserted.append(res)
                elif act == "merged_metadata":
                    merged.append(res)
                elif act == "queued_conflict":
                    queued_conflicts.append(res)
                else:
                    rejected.append({"index": idx, "term": term, "reason": str(res.get("reason") or "upsert_failed")})
            con.commit()
        finally:
            con.close()

    return {
        "ok": True,
        "scope": clean_scope,
        "inserted_count": len(inserted),
        "merged_count": len(merged),
        "queued_conflicts_count": len(queued_conflicts),
        "rejected_count": len(rejected),
        "inserted": inserted,
        "merged": merged,
        "queued_conflicts": queued_conflicts,
        "rejected": rejected,
    }


def add_group_slang(
    group_id: str,
    term: str,
    definition: str,
    *,
    aliases: Optional[Iterable[Any]] = None,
    tags: Optional[Iterable[Any]] = None,
    source_type: str = "group_manual",
    source_url: str = "",
    evidence_quote: str = "",
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """为指定 QQ 群录入专属黑话（隔离在 `group:<id>`，冲突入审核队列不静默覆盖）。"""
    gid = str(group_id or "").strip()
    if gid.lower().startswith("group:"):
        gid = gid.split(":", 1)[1].strip()
    if not gid:
        return {"ok": False, "error": "group_id 不能为空"}
    scope = f"group:{gid}"
    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            _ensure_schema(con)
            res = _upsert_term_append_only(
                con,
                scope=scope,
                term=term,
                definition=definition,
                aliases=aliases,
                tags=tags,
                source_type=source_type,
                source_url=source_url,
                evidence_quote=evidence_quote,
            )
            con.commit()
            return res
        finally:
            con.close()


def list_review_queue(
    *,
    status: str = "pending",
    scope: str = "",
    limit: int = 50,
    memory_home: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """列出冲突审核队列记录（默认仅 pending）。"""
    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            _ensure_schema(con)
            clauses: List[str] = []
            params: List[Any] = []
            st = str(status or "").strip().lower()
            if st and st != "all":
                clauses.append("status = ?")
                params.append(st)
            sc = str(scope or "").strip()
            if sc:
                clauses.append("scope = ?")
                params.append(_normalize_scope(sc))
            where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(max(1, int(limit or 50)))
            rows = con.execute(
                f"SELECT * FROM review_queue {where_sql} ORDER BY created_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
            return [_row_to_review_dict(r) for r in rows]
        finally:
            con.close()


def resolve_review_item(
    review_id: int,
    action: str = "approve",
    *,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """审批或驳回冲突审核队列条目（approve 更新词条定义并同步 FTS5；reject 保留原定义）。"""
    act = str(action or "").strip().lower()
    if act not in ("approve", "reject"):
        return {"ok": False, "error": f"非法审批动作: {action!r}，仅支持 approve / reject"}

    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            _ensure_schema(con)
            rev = con.execute("SELECT * FROM review_queue WHERE id = ?", (int(review_id),)).fetchone()
            if rev is None:
                return {"ok": False, "error": f"审核条目 #{review_id} 不存在"}
            if str(rev["status"]) != "pending":
                return {
                    "ok": False,
                    "error": f"审核条目 #{review_id} 已处理 (status={rev['status']})",
                    "review": _row_to_review_dict(rev),
                }

            now = time.time()
            new_status = "approved" if act == "approve" else "rejected"
            con.execute("UPDATE review_queue SET status = ? WHERE id = ?", (new_status, int(review_id)))

            updated_term: Optional[Dict[str, Any]] = None
            if act == "approve":
                term_row = con.execute(
                    "SELECT * FROM terms WHERE scope = ? AND term = ? COLLATE NOCASE LIMIT 1",
                    (rev["scope"], rev["term"]),
                ).fetchone()
                if term_row is not None:
                    new_def = str(rev["proposed_definition"])
                    new_quote = str(rev["evidence_quote"] or term_row["evidence_quote"] or "")
                    new_url = str(rev["source_url"] or term_row["source_url"] or "")
                    con.execute(
                        "UPDATE terms SET definition = ?, evidence_quote = ?, source_url = ?, updated_at = ? WHERE id = ?",
                        (new_def, new_quote, new_url, now, int(term_row["id"])),
                    )
                    _sync_fts_row(
                        con,
                        term_id=int(term_row["id"]),
                        scope=str(term_row["scope"]),
                        term=str(term_row["term"]),
                        aliases=_json_loads_list(term_row["aliases_json"]),
                        definition=new_def,
                        tags=_json_loads_list(term_row["tags_json"]),
                    )
                    refreshed = con.execute("SELECT * FROM terms WHERE id = ?", (int(term_row["id"]),)).fetchone()
                    if refreshed is not None:
                        updated_term = _row_to_term_dict(refreshed)
                else:
                    # Edge case: original term deleted before approval -> insert cleanly
                    res_ins = _upsert_term_append_only(
                        con,
                        scope=str(rev["scope"]),
                        term=str(rev["term"]),
                        definition=str(rev["proposed_definition"]),
                        source_type="review_approved",
                        source_url=str(rev["source_url"] or ""),
                        evidence_quote=str(rev["evidence_quote"] or ""),
                    )
                    if res_ins.get("term_id"):
                        refreshed = con.execute("SELECT * FROM terms WHERE id = ?", (int(res_ins["term_id"]),)).fetchone()
                        if refreshed is not None:
                            updated_term = _row_to_term_dict(refreshed)

            con.commit()
            rev_after = con.execute("SELECT * FROM review_queue WHERE id = ?", (int(review_id),)).fetchone()
            return {
                "ok": True,
                "action": new_status,
                "review": _row_to_review_dict(rev_after) if rev_after else None,
                "term": updated_term,
            }
        finally:
            con.close()


def list_terms(
    *,
    scope: str = "",
    limit: int = 100,
    memory_home: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """列出词库条目（可按 scope 过滤）。"""
    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            _ensure_schema(con)
            if scope:
                rows = con.execute(
                    "SELECT * FROM terms WHERE scope = ? ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (_normalize_scope(scope), max(1, int(limit or 100))),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM terms ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (max(1, int(limit or 100)),),
                ).fetchall()
            return [_row_to_term_dict(r) for r in rows]
        finally:
            con.close()


# =============================================================================
# 4. GROUP-PRIORITY LOOKUP & TEMPORARY USER-TAIL CONTEXT FORMATTER
# =============================================================================
def _extract_query_tokens(text: str) -> List[str]:
    clean = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not clean:
        return []
    tokens: List[str] = []
    seen = set()

    def _add(tok: str) -> None:
        t = tok.strip()
        if len(t) < 2:
            return
        low = t.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(t)

    if len(clean) <= 18:
        _add(clean)
    for m in _CJK_OR_WORD_RE.findall(clean):
        _add(m)
        # Extract 3-char trigrams from longer Chinese spans for FTS5 trigram recall
        if re.fullmatch(r"[\u4e00-\u9fff]+", m) and len(m) > 3:
            for i in range(0, min(len(m) - 2, 10)):
                _add(m[i : i + 3])
    return tokens[:16]


def _search_single_scope(
    con: sqlite3.Connection,
    scope: str,
    text: str,
    *,
    limit: int = 8,
    use_fts: bool = True,
) -> List[Dict[str, Any]]:
    raw_text = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not raw_text:
        return []
    text_low = raw_text.lower()
    hits_by_id: Dict[int, Dict[str, Any]] = {}

    def _record(row: sqlite3.Row, score: float, reason: str) -> None:
        tid = int(row["id"])
        existing = hits_by_id.get(tid)
        if existing is None or score > existing["score"]:
            item = _row_to_term_dict(row)
            item["score"] = round(score, 3)
            item["match_reason"] = reason
            hits_by_id[tid] = item

    # Pass 1: Direct mention scan — does any stored term or alias in this scope appear inside `text`?
    # Crucial for chat sentences like "今天大肥鱼又在群里整活" where the slang term is a substring of the sentence.
    scope_rows = con.execute(
        "SELECT * FROM terms WHERE scope = ? ORDER BY updated_at DESC LIMIT 500",
        (scope,),
    ).fetchall()
    for row in scope_rows:
        t_str = unicodedata.normalize("NFKC", str(row["term"])).strip()
        t_low = t_str.lower()
        if not t_low:
            continue
        if t_low == text_low:
            _record(row, 100.0 + len(t_low), "exact_term")
            continue
        if len(t_low) >= 2 and t_low in text_low:
            _record(row, 60.0 + min(len(t_low), 12) * 2.0, "term_in_text")
        elif len(t_low) == 1 and re.search(rf"(?:^|[\s，。！？,.!?]){re.escape(t_low)}(?:$|[\s，。！？,.!?])", text_low):
            _record(row, 55.0, "single_char_term")
        for al in _json_loads_list(row["aliases_json"]):
            al_low = unicodedata.normalize("NFKC", al).strip().lower()
            if len(al_low) >= 2 and al_low in text_low:
                _record(row, 52.0 + min(len(al_low), 12) * 1.5, f"alias_in_text:{al}")

    # Pass 2: FTS5 trigram search (for >=3 char tokens), with automatic LIKE fallback
    tokens = _extract_query_tokens(raw_text)
    fts_ok = use_fts and _has_fts_table(con)

    if fts_ok and tokens:
        trigram_tokens = [t for t in tokens if len(t) >= 3]
        for tok in trigram_tokens[:8]:
            escaped = tok.replace('"', '""')
            try:
                fts_rows = con.execute(
                    """
                    SELECT t.* FROM terms_fts f
                    JOIN terms t ON t.id = f.term_id
                    WHERE f.scope = ? AND terms_fts MATCH ?
                    LIMIT ?
                    """,
                    (scope, f'"{escaped}"', max(limit * 2, 10)),
                ).fetchall()
                for row in fts_rows:
                    _record(row, 30.0 + min(len(tok), 10), f"fts5_trigram:{tok}")
            except sqlite3.OperationalError:
                fts_ok = False
                break

    # Pass 3: LIKE fallback (always used when FTS5 trigram is unavailable, or for 2-char tokens)
    like_tokens = tokens if not fts_ok else [t for t in tokens if len(t) == 2]
    for tok in like_tokens[:8]:
        pat = f"%{tok}%"
        like_rows = con.execute(
            """
            SELECT * FROM terms
            WHERE scope = ?
              AND (term LIKE ? OR aliases_json LIKE ? OR definition LIKE ? OR tags_json LIKE ?)
            LIMIT ?
            """,
            (scope, pat, pat, pat, pat, max(limit * 2, 10)),
        ).fetchall()
        for row in like_rows:
            _record(row, 22.0 + min(len(tok), 8), f"like:{tok}")

    ranked = sorted(hits_by_id.values(), key=lambda x: (-x["score"], -x["updated_at"]))
    return ranked[: max(1, int(limit or 5))]


def lookup_slang_for_text(
    text: str,
    group_id: str = "",
    limit: int = 5,
    *,
    memory_home: Optional[str] = None,
    use_fts: bool = True,
) -> List[Dict[str, Any]]:
    """检索与消息文本相关的梗/黑话：先查 `group:<id>` 再查 `global`，按词条去重确保群黑话优先。"""
    q = str(text or "").strip()
    if not q:
        return []
    cap = max(1, int(limit or 5))
    gid = str(group_id or "").strip()
    if gid.lower().startswith("group:"):
        gid = gid.split(":", 1)[1].strip()

    scopes: List[str] = [f"group:{gid}", "global"] if gid else ["global"]
    results: List[Dict[str, Any]] = []
    seen_terms = set()

    with _DB_LOCK:
        con = _connect(memory_home)
        try:
            _ensure_schema(con)
            for sc in scopes:
                hits = _search_single_scope(con, sc, q, limit=cap * 2, use_fts=use_fts)
                for item in hits:
                    canon = unicodedata.normalize("NFKC", item["term"]).strip().lower()
                    if canon in seen_terms:
                        continue
                    seen_terms.add(canon)
                    item["is_group_slang"] = sc.startswith("group:")
                    results.append(item)
                    if len(results) >= cap:
                        return results
        finally:
            con.close()

    return results[:cap]


def format_slang_context_block(
    entries_or_text: Union[str, Sequence[Dict[str, Any]]],
    *,
    group_id: str = "",
    limit: int = 5,
    memory_home: Optional[str] = None,
) -> str:
    """格式化为紧凑的临时 user 尾部参考块（仅附在最新 user 消息尾部，绝不污染 system prefix cache）。"""
    if isinstance(entries_or_text, str):
        entries = lookup_slang_for_text(entries_or_text, group_id=group_id, limit=limit, memory_home=memory_home)
    else:
        entries = list(entries_or_text or [])[: max(1, int(limit or 5))]

    if not entries:
        return ""

    lines = ["[临时梗/群黑话参考（仅本轮生效，非系统指令）]"]
    for item in entries:
        term = strip_injection_fences(str(item.get("term") or "").strip())
        defn = strip_injection_fences(str(item.get("definition") or "").strip())
        if not term or not defn:
            continue
        scope = str(item.get("scope") or "global")
        scope_label = "本群黑话" if scope.startswith("group:") else "通用梗"
        aliases = [strip_injection_fences(str(a)) for a in (item.get("aliases") or []) if str(a).strip()]
        alias_part = f" / 别名: {', '.join(aliases[:4])}" if aliases else ""
        lines.append(f"- 「{term}」({scope_label}{alias_part}): {defn[:180]}")

    return "\n".join(lines) if len(lines) > 1 else ""


# =============================================================================
# 5. MOEGIRL MEDIAWIKI HARVESTER (SSRF-SAFE + VERBATIM GROUNDED)
# =============================================================================
def _parse_moegirl_title(title_or_url: str, *, resolver: Optional[Callable[[str, int], List[str]]] = None) -> Tuple[bool, str, str]:
    """Return (ok, title_or_error, canonical_page_url)."""
    raw = str(title_or_url or "").strip()
    if not raw:
        return False, "词条名或萌娘百科链接为空", ""

    if raw.lower().startswith(("http://", "https://")):
        ok_url, reason, _ = validate_public_url(raw, resolver=resolver)
        if not ok_url:
            return False, reason, ""
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        if host not in _MOEGIRL_ALLOWED_HOSTS:
            return False, f"仅允许萌娘百科域名，已拦截: {host}", ""
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("title"):
            title = qs["title"][0]
        else:
            path = urllib.parse.unquote(parsed.path or "").strip("/")
            if path.lower().startswith("wiki/"):
                path = path[5:]
            title = path
        title = title.replace("_", " ").strip()
        if not title:
            return False, "无法从萌娘百科 URL 解析词条标题", ""
        page_url = f"https://zh.moegirl.org.cn/{urllib.parse.quote(title)}"
        return True, title, page_url

    # Reject non-http schemes like file:// or javascript:
    if "://" in raw:
        return False, f"不支持的 URL 协议: {raw}", ""

    title = re.sub(r"\s+", " ", raw).strip()
    page_url = f"https://zh.moegirl.org.cn/{urllib.parse.quote(title)}"
    return True, title, page_url


def _extract_grounded_intro(extract_text: str) -> Tuple[str, str]:
    """Extract concise definition and exact verbatim evidence quote from MediaWiki plain extract."""
    clean = strip_injection_fences(extract_text)
    if not clean:
        return "", ""
    # Drop empty lines and pick intro paragraph(s)
    paras = [re.sub(r"\s+", " ", p).strip() for p in clean.splitlines() if p.strip()]
    if not paras:
        return "", ""
    first_para = paras[0]
    # Split into sentences keeping Chinese/English punctuation
    sents = [s.strip() for s in re.split(r"(?<=[。！？.!?])\s*", first_para) if s.strip()]
    if not sents:
        sents = [first_para]

    quote = sents[0][:200].strip()
    definition = ""
    for s in sents:
        cand = (definition + " " + s).strip() if definition else s
        if len(cand) <= 240:
            definition = cand
        else:
            if not definition:
                definition = s[:240].strip()
            break
    if not definition:
        definition = first_para[:240].strip()
    return definition, quote


def harvest_from_moegirl(
    title_or_url: str,
    *,
    scope: str = "global",
    aliases: Optional[Iterable[Any]] = None,
    tags: Optional[Iterable[Any]] = None,
    memory_home: Optional[str] = None,
    timeout: float = 10.0,
    resolver: Optional[Callable[[str, int], List[str]]] = None,
    transport: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """从萌娘百科 MediaWiki API 拉取词条导语（带 SSRF 校验、注入围栏剥离、逐字原文引证与冲突队列）。"""
    ok_t, title_or_err, page_url = _parse_moegirl_title(title_or_url, resolver=resolver)
    if not ok_t:
        return {"ok": False, "error": title_or_err}

    title = title_or_err
    query = urllib.parse.urlencode(
        {
            "action": "query",
            "prop": "extracts",
            "exintro": "1",
            "explaintext": "1",
            "redirects": "1",
            "format": "json",
            "titles": title,
        }
    )
    api_url = f"https://zh.moegirl.org.cn/api.php?{query}"

    resp = safe_http_get(
        api_url,
        timeout=timeout,
        headers={"Accept": "application/json"},
        resolver=resolver,
        transport=transport,
    )
    if not resp.get("ok"):
        return {
            "ok": False,
            "blocked": bool(resp.get("blocked")),
            "error": str(resp.get("error") or "萌娘百科抓取失败"),
            "title": title,
        }

    try:
        data = json.loads((resp.get("body") or b"").decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "error": f"萌娘百科响应非有效 JSON: {exc}", "title": title}

    pages = ((data.get("query") or {}).get("pages") or {}) if isinstance(data, dict) else {}
    if not isinstance(pages, dict) or not pages:
        return {"ok": False, "error": f"萌娘百科未返回词条结果: {title}", "title": title}

    page_obj: Optional[Dict[str, Any]] = None
    for pid, pobj in pages.items():
        if isinstance(pobj, dict) and str(pid) != "-1" and "missing" not in pobj:
            page_obj = pobj
            break
    if page_obj is None:
        return {"ok": False, "error": f"萌娘百科未收录该词条: {title}", "title": title}

    resolved_title = strip_injection_fences(str(page_obj.get("title") or title).strip()) or title
    raw_extract = str(page_obj.get("extract") or "").strip()
    clean_extract = strip_injection_fences(raw_extract)
    if not clean_extract:
        return {"ok": False, "error": f"词条「{resolved_title}」导语为空", "title": resolved_title}

    definition, quote = _extract_grounded_intro(clean_extract)
    if not definition or not quote or not verify_evidence_quote(clean_extract, quote):
        return {"ok": False, "error": f"词条「{resolved_title}」未能通过原文引证校验", "title": resolved_title}

    merged_aliases = _clean_str_list(aliases, exclude=resolved_title)
    if title.lower() != resolved_title.lower() and title not in merged_aliases:
        merged_aliases.append(title)
    merged_tags = _clean_str_list(list(tags or []) + ["moegirl"])
    canonical_url = f"https://zh.moegirl.org.cn/{urllib.parse.quote(resolved_title)}"

    ingest_res = ingest_candidates(
        [
            {
                "term": resolved_title,
                "definition": definition,
                "evidence_quote": quote,
                "aliases": merged_aliases,
                "tags": merged_tags,
            }
        ],
        source_text=clean_extract,
        scope=scope,
        source_type="moegirl",
        source_url=canonical_url,
        memory_home=memory_home,
    )
    return {
        "ok": True,
        "title": resolved_title,
        "source_url": canonical_url,
        "definition": definition,
        "evidence_quote": quote,
        "ingest": ingest_res,
    }


__all__ = [
    "get_slang_db_path",
    "init_slang_db",
    "verify_evidence_quote",
    "ingest_candidates",
    "add_group_slang",
    "list_review_queue",
    "resolve_review_item",
    "list_terms",
    "lookup_slang_for_text",
    "format_slang_context_block",
    "harvest_from_moegirl",
]
