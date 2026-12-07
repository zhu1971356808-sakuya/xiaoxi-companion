"""小汐统一状态与遥测存储层（SQLite WAL + ACID 事务）。

取代原先多进程（bridge.py / dashboard_server.py / self_prefs_cli.py）裸读写散落 JSON 文件的方式：
1. 开启 PRAGMA journal_mode=WAL + busy_timeout=5000 + BEGIN IMMEDIATE，从底层消灭跨进程覆盖丢失（Lost Update）。
2. 首次读取若库中暂无对应键，自动从旧版 JSON 文件无损迁移；写库后可按需同步写一份只读 JSON 镜像便于人工排查。
3. 内置独立索引的 vitals_log 时间序列表与 telemetry_daily 每日健康指标表，支持长周期（24h/7d）趋势查询。
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

log = logging.getLogger("xiaoxi-state-store")

DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")
TRASH_REVISIONS_DIRNAME = ".trash_revisions"
MAX_REVISIONS_PER_ITEM = 20
DEFAULT_TRASH_MAX_AGE_DAYS = 30
_TRASH_REV_LOCK = threading.RLock()
_SAFE_TRASH_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


def _backup_corrupt_json_file(path: Path, exc: BaseException) -> Optional[Path]:
    """将损坏的 JSON 文件重命名（被占用时回退复制）为 <stem>.corrupt-<YYYYMMDD_HHMMSS><suffix>，防止被后续写入静默覆盖。"""
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = path.with_name(f"{path.stem}.corrupt-{ts}{path.suffix}")
    if backup.exists():
        backup = path.with_name(f"{path.stem}.corrupt-{ts}-{uuid.uuid4().hex[:6]}{path.suffix}")
    moved = False
    for attempt in range(3):
        try:
            os.replace(path, backup)
            moved = True
            break
        except PermissionError:
            time.sleep(0.03 * (attempt + 1))
        except OSError:
            break
    if not moved:
        try:
            shutil.copy2(path, backup)
            moved = True
        except Exception as copy_exc:
            log.warning("损坏 JSON 备份失败 (%s -> %s): %s", path, backup, copy_exc)
            return None
    log.warning("检测到损坏的 JSON 文件 %s (%s)，已自动隔离备份至 %s 后返回默认值", path, exc, backup)
    return backup


def safe_read_json(
    path: Optional[Union[str, os.PathLike[str]]],
    default: Any = None,
    *,
    backup_corrupt: bool = True,
) -> Any:
    """安全读取 JSON 文件：若已存在的非空文件解析触发 JSONDecodeError，先自动备份为 .corrupt-<ts> 再返回 default。"""
    if not path:
        return default
    p = Path(path)
    if not p.is_file():
        return default
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except OSError as exc:
        log.warning("读取 JSON 文件失败 (%s): %s", p, exc)
        return default
    if not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        if backup_corrupt:
            _backup_corrupt_json_file(p, exc)
        return default


def _read_legacy_json(path: Optional[str]) -> Optional[Any]:
    return safe_read_json(path, default=None, backup_corrupt=True)


def _write_mirror_json(path: Optional[str], data: Any) -> None:
    """尽力写一份可读 JSON 镜像供外部查看或人工备份，绝不因短暂文件占用影响主库提交。"""
    if not path:
        return
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.03 * (attempt + 1))
    except Exception:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass


_INITIALIZED_PATHS: set[str] = set()


class StateStore:
    """基于 SQLite WAL 的多进程安全状态存储（小汐独立库：~/.xiaoxi-memory/state.sqlite）。"""

    def __init__(self, memory_home: str):
        self.memory_home = memory_home
        self.db_path = os.path.join(memory_home, "state.sqlite")
        os.makedirs(memory_home, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=6.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _ensure_schema(self) -> None:
        if self.db_path in _INITIALIZED_PATHS and os.path.isfile(self.db_path):
            return
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv_state (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS vitals_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    time_str TEXT NOT NULL,
                    energy REAL NOT NULL,
                    social REAL NOT NULL,
                    boredom REAL NOT NULL,
                    valence REAL NOT NULL,
                    arousal REAL NOT NULL DEFAULT 0.45,
                    asleep INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_vitals_ts ON vitals_log(ts);
                CREATE TABLE IF NOT EXISTS telemetry_daily (
                    day TEXT PRIMARY KEY,
                    main_calls INTEGER NOT NULL DEFAULT 0,
                    main_errors INTEGER NOT NULL DEFAULT 0,
                    main_avg_ms INTEGER NOT NULL DEFAULT 0,
                    gate_calls INTEGER NOT NULL DEFAULT 0,
                    gate_errors INTEGER NOT NULL DEFAULT 0,
                    gate_avg_ms INTEGER NOT NULL DEFAULT 0,
                    gate_backend TEXT NOT NULL DEFAULT 'agy_cli',
                    proactive_sent INTEGER NOT NULL DEFAULT 0,
                    proactive_silent INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                );
                """
            )
            _INITIALIZED_PATHS.add(self.db_path)
        finally:
            conn.close()

    def get_with_version(
        self,
        key: str,
        default: Any = None,
        legacy_file: Optional[str] = None,
    ) -> Tuple[Any, int]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT value_json, version FROM kv_state WHERE key=?", (key,)).fetchone()
            if row is not None:
                try:
                    return json.loads(row[0]), int(row[1])
                except Exception:
                    return default, int(row[1])
            # 自动无损迁移旧 JSON 文件
            legacy = _read_legacy_json(legacy_file)
            if legacy is not None:
                now = time.time()
                raw_s = json.dumps(legacy, ensure_ascii=False)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO kv_state(key, value_json, version, updated_at) VALUES(?, ?, 1, ?)",
                        (key, raw_s, now),
                    )
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                row2 = conn.execute("SELECT value_json, version FROM kv_state WHERE key=?", (key,)).fetchone()
                if row2 is not None:
                    return json.loads(row2[0]), int(row2[1])
            return default, 0
        finally:
            conn.close()

    def get_json(self, key: str, default: Any = None, legacy_file: Optional[str] = None) -> Any:
        val, _ = self.get_with_version(key, default=default, legacy_file=legacy_file)
        return val

    def get_version(self, key: str) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT version FROM kv_state WHERE key=?", (key,)).fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    def set_json(
        self,
        key: str,
        data: Any,
        mirror_file: Optional[str] = None,
    ) -> int:
        raw_s = json.dumps(data, ensure_ascii=False)
        now = time.time()
        conn = self._connect()
        new_ver = 1
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT version FROM kv_state WHERE key=?", (key,)).fetchone()
                if row is None:
                    new_ver = 1
                    conn.execute(
                        "INSERT INTO kv_state(key, value_json, version, updated_at) VALUES(?, ?, ?, ?)",
                        (key, raw_s, new_ver, now),
                    )
                else:
                    new_ver = int(row[0]) + 1
                    conn.execute(
                        "UPDATE kv_state SET value_json=?, version=?, updated_at=? WHERE key=?",
                        (raw_s, new_ver, now, key),
                    )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        if mirror_file:
            _write_mirror_json(mirror_file, data)
        return new_ver

    def update_json_tx(
        self,
        key: str,
        mutator: Callable[[Any, int], Any],
        default_factory: Callable[[], Any] = dict,
        legacy_file: Optional[str] = None,
        mirror_file: Optional[str] = None,
    ) -> Tuple[Any, int]:
        """跨进程强一致 ACID 读改写事务（BEGIN IMMEDIATE），彻底杜绝 Lost Update。"""
        conn = self._connect()
        now = time.time()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT value_json, version FROM kv_state WHERE key=?", (key,)).fetchone()
                if row is not None:
                    cur_ver = int(row[1])
                    try:
                        cur_data = json.loads(row[0])
                    except Exception:
                        cur_data = default_factory()
                else:
                    cur_ver = 0
                    legacy = _read_legacy_json(legacy_file)
                    cur_data = legacy if legacy is not None else default_factory()

                updated = mutator(cur_data, cur_ver)
                new_ver = cur_ver + 1
                raw_s = json.dumps(updated, ensure_ascii=False)
                if cur_ver == 0:
                    conn.execute(
                        "INSERT INTO kv_state(key, value_json, version, updated_at) VALUES(?, ?, ?, ?)",
                        (key, raw_s, new_ver, now),
                    )
                else:
                    conn.execute(
                        "UPDATE kv_state SET value_json=?, version=?, updated_at=? WHERE key=?",
                        (raw_s, new_ver, now, key),
                    )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        if mirror_file:
            _write_mirror_json(mirror_file, updated)
        return updated, new_ver

    def list_prefix(self, prefix: str) -> List[Tuple[str, Any]]:
        conn = self._connect()
        try:
            escaped = str(prefix or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = conn.execute(
                "SELECT key, value_json FROM kv_state WHERE key LIKE ? ESCAPE '\\' ORDER BY key DESC",
                (f"{escaped}%",),
            ).fetchall()
            out: List[Tuple[str, Any]] = []
            for k, v in rows:
                try:
                    out.append((str(k), json.loads(v)))
                except Exception:
                    pass
            return out
        finally:
            conn.close()

    def append_vital(
        self,
        ts: int,
        time_str: str,
        energy: float,
        social: float,
        boredom: float,
        valence: float,
        arousal: float = 0.45,
        asleep: bool = False,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                last = conn.execute("SELECT ts FROM vitals_log ORDER BY ts DESC LIMIT 1").fetchone()
                if last and (int(ts) - int(last[0])) < 25 * 60:
                    conn.execute("COMMIT")
                    return
                conn.execute(
                    "INSERT INTO vitals_log(ts, time_str, energy, social, boredom, valence, arousal, asleep) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        int(ts),
                        str(time_str)[:16],
                        round(float(energy), 1),
                        round(float(social), 1),
                        round(float(boredom), 1),
                        round(float(valence), 2),
                        round(float(arousal), 3),
                        1 if asleep else 0,
                    ),
                )
                # 保留最近 14 天生理曲线
                cutoff = int(ts) - 14 * 86400
                conn.execute("DELETE FROM vitals_log WHERE ts < ?", (cutoff,))
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def recent_vitals(self, hours: int = 24, limit: int = 48) -> List[Dict[str, Any]]:
        cutoff = int(time.time()) - max(1, int(hours)) * 3600
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT ts, time_str, energy, social, boredom, valence, arousal, asleep "
                "FROM vitals_log WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
                (cutoff, max(1, int(limit))),
            ).fetchall()
            rows.reverse()
            return [
                {
                    "ts": int(r[0]),
                    "time": str(r[1]),
                    "energy": float(r[2]),
                    "social": float(r[3]),
                    "boredom": float(r[4]),
                    "valence": float(r[5]),
                    "arousal": float(r[6]),
                    "asleep": bool(r[7]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def stats(self) -> Dict[str, Any]:
        conn = self._connect()
        try:
            kv_cnt = conn.execute("SELECT COUNT(*) FROM kv_state").fetchone()[0]
            vit_cnt = conn.execute("SELECT COUNT(*) FROM vitals_log").fetchone()[0]
            size_kb = round(os.path.getsize(self.db_path) / 1024.0, 1) if os.path.isfile(self.db_path) else 0.0
            return {
                "ok": True,
                "dbPath": self.db_path,
                "kvKeys": int(kv_cnt),
                "vitalsRows": int(vit_cnt),
                "sizeKb": size_kb,
            }
        finally:
            conn.close()


# ==============================================================================
# 30-day Soft-Delete Recycle Bin & Revision History (<memory_home>/.trash_revisions/)
# ==============================================================================

def _trash_revisions_root(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    base = Path(str(memory_home or DEFAULT_MEMORY_HOME))
    root = base / TRASH_REVISIONS_DIRNAME
    (root / "revisions").mkdir(parents=True, exist_ok=True)
    (root / "trash").mkdir(parents=True, exist_ok=True)
    return root


def _safe_storage_key(raw: str, prefix: str = "item") -> str:
    s = str(raw or "").strip()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_")[:40] or prefix
    digest = hashlib.sha1(s.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{slug}_{digest}"


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        last_exc: Optional[BaseException] = None
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except (PermissionError, OSError) as exc:
                last_exc = exc
                time.sleep(0.025 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _revision_file_path(namespace: str, item_id: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    root = _trash_revisions_root(memory_home)
    ns_dir = root / "revisions" / _safe_storage_key(namespace, prefix="ns")
    ns_dir.mkdir(parents=True, exist_ok=True)
    return ns_dir / f"{_safe_storage_key(item_id, prefix='item')}.json"


def save_revision(
    namespace: str,
    item_id: str,
    payload: Any,
    *,
    note: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """保存某个条目的历史快照（同一 item_id 最多保留最近 20 个版本）。"""
    ns = str(namespace or "default").strip() or "default"
    iid = str(item_id or "").strip()
    if not iid:
        raise ValueError("item_id must be non-empty")

    now = time.time()
    now_dt = datetime.datetime.fromtimestamp(now)
    ts_tag = now_dt.strftime("%Y%m%d_%H%M%S")
    rev_id = f"rev_{ts_tag}_{uuid.uuid4().hex[:8]}"
    iso_str = now_dt.strftime("%Y-%m-%dT%H:%M:%S")
    stored_payload = copy.deepcopy(payload)

    entry = {
        "rev_id": rev_id,
        "namespace": ns,
        "item_id": iid,
        "note": str(note or "").strip()[:500],
        "created_at": round(now, 4),
        "created_iso": iso_str,
        "payload": stored_payload,
    }

    with _TRASH_REV_LOCK:
        fp = _revision_file_path(ns, iid, memory_home=memory_home)
        doc = safe_read_json(fp, default=None)
        if not isinstance(doc, dict) or not isinstance(doc.get("revisions"), list):
            doc = {"namespace": ns, "item_id": iid, "revisions": []}
        revs: List[Dict[str, Any]] = [r for r in doc["revisions"] if isinstance(r, dict) and r.get("rev_id")]
        revs.insert(0, entry)
        revs = revs[:MAX_REVISIONS_PER_ITEM]
        doc["namespace"] = ns
        doc["item_id"] = iid
        doc["updated_at"] = round(now, 4)
        doc["revisions"] = revs
        _write_json_atomic(fp, doc)
        total = len(revs)

    return {
        "rev_id": rev_id,
        "namespace": ns,
        "item_id": iid,
        "note": entry["note"],
        "created_at": entry["created_at"],
        "created_iso": iso_str,
        "total_revisions": total,
    }


def list_revisions(
    namespace: str,
    item_id: str = "",
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> List[Dict[str, Any]]:
    """列出指定命名空间（或单个条目）的历史快照元数据（按时间倒序）。"""
    ns = str(namespace or "default").strip() or "default"
    iid = str(item_id or "").strip()
    root = _trash_revisions_root(memory_home)
    ns_dir = root / "revisions" / _safe_storage_key(ns, prefix="ns")
    if not ns_dir.is_dir():
        return []

    files: List[Path]
    if iid:
        target = ns_dir / f"{_safe_storage_key(iid, prefix='item')}.json"
        files = [target] if target.is_file() else []
    else:
        files = sorted(ns_dir.glob("*.json"))

    results: List[Dict[str, Any]] = []
    with _TRASH_REV_LOCK:
        for fp in files:
            if ".corrupt-" in fp.name:
                continue
            doc = safe_read_json(fp, default=None)
            if not isinstance(doc, dict) or not isinstance(doc.get("revisions"), list):
                continue
            if doc.get("namespace") != ns:
                continue
            if iid and doc.get("item_id") != iid:
                continue
            for idx, r in enumerate(doc["revisions"]):
                if not isinstance(r, dict) or not r.get("rev_id"):
                    continue
                results.append(
                    {
                        "rev_id": str(r["rev_id"]),
                        "namespace": str(r.get("namespace") or ns),
                        "item_id": str(r.get("item_id") or doc.get("item_id") or ""),
                        "note": str(r.get("note") or ""),
                        "created_at": float(r.get("created_at") or 0.0),
                        "created_iso": str(r.get("created_iso") or ""),
                        "_order": idx,
                    }
                )
    if iid:
        # Preserve exact insertion order (newest first) for a single item
        for row in results:
            row.pop("_order", None)
        return results
    results.sort(key=lambda x: (float(x.get("created_at") or 0.0), -int(x.get("_order") or 0)), reverse=True)
    for row in results:
        row.pop("_order", None)
    return results


def revert_revision(
    namespace: str,
    item_id: str,
    rev_id: str,
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Optional[Any]:
    """按 rev_id 取出对应历史版本的深拷贝快照载荷（不存在返回 None）。"""
    ns = str(namespace or "default").strip() or "default"
    iid = str(item_id or "").strip()
    rid = str(rev_id or "").strip()
    if not iid or not rid:
        return None
    with _TRASH_REV_LOCK:
        fp = _revision_file_path(ns, iid, memory_home=memory_home)
        doc = safe_read_json(fp, default=None)
        if not isinstance(doc, dict) or not isinstance(doc.get("revisions"), list):
            return None
        for r in doc["revisions"]:
            if isinstance(r, dict) and str(r.get("rev_id") or "") == rid:
                return copy.deepcopy(r.get("payload"))
    return None


def move_to_trash(
    namespace: str,
    item_id: str,
    payload: Any,
    *,
    title: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """软删除条目至 30 天回收站（<memory_home>/.trash_revisions/trash/）。"""
    ns = str(namespace or "default").strip() or "default"
    iid = str(item_id or "").strip()
    if not iid:
        raise ValueError("item_id must be non-empty")

    now = time.time()
    now_dt = datetime.datetime.fromtimestamp(now)
    ts_tag = now_dt.strftime("%Y%m%d_%H%M%S")
    trash_id = f"trash_{ts_tag}_{uuid.uuid4().hex[:8]}"
    iso_str = now_dt.strftime("%Y-%m-%dT%H:%M:%S")
    expires_at = round(now + DEFAULT_TRASH_MAX_AGE_DAYS * 86400.0, 4)

    rec = {
        "trash_id": trash_id,
        "namespace": ns,
        "item_id": iid,
        "title": str(title or iid).strip()[:300],
        "deleted_at": round(now, 4),
        "deleted_iso": iso_str,
        "expires_at": expires_at,
        "payload": copy.deepcopy(payload),
    }

    with _TRASH_REV_LOCK:
        root = _trash_revisions_root(memory_home)
        fp = root / "trash" / f"{trash_id}.json"
        _write_json_atomic(fp, rec)

    return {
        "trash_id": trash_id,
        "namespace": ns,
        "item_id": iid,
        "title": rec["title"],
        "deleted_at": rec["deleted_at"],
        "deleted_iso": iso_str,
        "expires_at": expires_at,
    }


def list_trash(
    namespace: str = "",
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> List[Dict[str, Any]]:
    """列出回收站中的软删除记录元数据（可选按 namespace 过滤，按删除时间倒序）。"""
    ns_filter = str(namespace or "").strip()
    root = _trash_revisions_root(memory_home)
    trash_dir = root / "trash"
    if not trash_dir.is_dir():
        return []

    now = time.time()
    out: List[Dict[str, Any]] = []
    with _TRASH_REV_LOCK:
        for fp in sorted(trash_dir.glob("*.json")):
            if ".corrupt-" in fp.name:
                continue
            rec = safe_read_json(fp, default=None)
            if not isinstance(rec, dict) or not rec.get("trash_id"):
                continue
            ns = str(rec.get("namespace") or "")
            if ns_filter and ns != ns_filter:
                continue
            del_at = float(rec.get("deleted_at") or 0.0)
            out.append(
                {
                    "trash_id": str(rec["trash_id"]),
                    "namespace": ns,
                    "item_id": str(rec.get("item_id") or ""),
                    "title": str(rec.get("title") or ""),
                    "deleted_at": del_at,
                    "deleted_iso": str(rec.get("deleted_iso") or ""),
                    "expires_at": float(rec.get("expires_at") or (del_at + DEFAULT_TRASH_MAX_AGE_DAYS * 86400.0)),
                    "age_days": round(max(0.0, (now - del_at) / 86400.0), 2) if del_at > 0 else 0.0,
                }
            )
    out.sort(key=lambda x: float(x.get("deleted_at") or 0.0), reverse=True)
    return out


def restore_from_trash(
    trash_id: str,
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Optional[Dict[str, Any]]:
    """从回收站恢复条目（返回含 payload 的完整记录并移出回收站；不存在返回 None）。"""
    tid = str(trash_id or "").strip()
    if not tid or not _SAFE_TRASH_ID_RE.fullmatch(tid) or tid in (".", ".."):
        return None
    with _TRASH_REV_LOCK:
        root = _trash_revisions_root(memory_home)
        fp = root / "trash" / f"{tid}.json"
        if not fp.is_file():
            return None
        rec = safe_read_json(fp, default=None)
        if not isinstance(rec, dict) or str(rec.get("trash_id") or "") != tid:
            return None
        try:
            fp.unlink()
        except OSError as exc:
            log.warning("恢复回收站条目后清理文件失败 (%s): %s", fp, exc)
        restored = copy.deepcopy(rec)
        restored["restored_at"] = round(time.time(), 4)
        return restored


def purge_expired_trash(
    max_age_days: int = DEFAULT_TRASH_MAX_AGE_DAYS,
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> int:
    """清理回收站中超过 max_age_days 天的过期记录，返回实际清理条数。"""
    days = max(0.0, float(max_age_days))
    cutoff = time.time() - days * 86400.0
    root = _trash_revisions_root(memory_home)
    trash_dir = root / "trash"
    if not trash_dir.is_dir():
        return 0

    purged = 0
    with _TRASH_REV_LOCK:
        for fp in list(trash_dir.glob("*.json")):
            if ".corrupt-" in fp.name:
                continue
            rec = safe_read_json(fp, default=None)
            if not isinstance(rec, dict):
                continue
            del_at = float(rec.get("deleted_at") or 0.0)
            if del_at <= 0.0:
                try:
                    del_at = fp.stat().st_mtime
                except OSError:
                    del_at = 0.0
            if del_at <= cutoff:
                try:
                    fp.unlink()
                    purged += 1
                except OSError as exc:
                    log.warning("清理过期回收站文件失败 (%s): %s", fp, exc)
    return purged
