#!/usr/bin/env python3
"""小汐 <-> agy 姐姐 实时双向专线核心模块（跨进程原子安全 + 防死循环保护）。

数据目录：~/.xiaoxi-memory/agy_sister_chat/
  - messages.jsonl : 追加式双向对话记录（sender: xiaoxi | agy | master）
  - state.json     : 已读游标、防循环跳数、agy 在线状态与暂停开关
  - chat.lock      : 跨进程互斥锁（兼容 Windows / POSIX）
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from platform_compat import default_memory_home, default_workspace_dir

_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))

ASK_AGY_TAG_RE = re.compile(r"[\[【]\s*ASK_AGY\s*[:：]", re.IGNORECASE)
TELL_MASTER_TAG_RE = re.compile(r"[\[【]\s*TELL_MASTER\s*[:：]", re.IGNORECASE)
END_AGY_CHAT_RE = re.compile(r"[\[【]\s*END_AGY_CHAT\s*[\]】]", re.IGNORECASE)


def _extract_balanced_tags(text: str, start_re: re.Pattern[str]) -> Tuple[str, List[str]]:
    """支持嵌套方括号（例如 [TELL_MASTER: 老大快看！[IMAGE: ...]]）的稳健标签提取器。"""
    if not text:
        return "", []
    items: List[str] = []
    out_parts: List[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = start_re.search(text, pos)
        if not m:
            out_parts.append(text[pos:])
            break
        out_parts.append(text[pos : m.start()])
        i = m.end()
        depth = 1
        while i < n and depth > 0:
            ch = text[i]
            if ch in ("[", "【"):
                depth += 1
            elif ch in ("]", "】"):
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth == 0:
            body = text[m.end() : i].strip()
            if body:
                items.append(body)
            pos = i + 1
        else:
            # 未闭合兜底：取到行尾或文尾，避免吞掉正文
            nl = text.find("\n", m.end())
            end_i = n if nl == -1 else nl
            body = text[m.end() : end_i].strip().rstrip("]】").strip()
            if body:
                items.append(body)
            pos = end_i
    cleaned = "".join(out_parts)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, items

DEFAULT_MAX_AUTO_HOPS = 5


def _bj_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).astimezone(_BJ_TZ)


def _bj_str(ts: Optional[float] = None) -> str:
    if ts is None:
        dt = _bj_now()
    else:
        dt = datetime.datetime.fromtimestamp(float(ts), tz=datetime.timezone.utc).astimezone(_BJ_TZ)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def chat_dir(memory_home: Optional[str] = None) -> Path:
    base = Path(str(memory_home or default_memory_home()))
    d = base / "agy_sister_chat"
    d.mkdir(parents=True, exist_ok=True)
    return d


def messages_path(memory_home: Optional[str] = None) -> Path:
    return chat_dir(memory_home) / "messages.jsonl"


def state_path(memory_home: Optional[str] = None) -> Path:
    return chat_dir(memory_home) / "state.json"


def _lock_path(memory_home: Optional[str] = None) -> Path:
    return chat_dir(memory_home) / "chat.lock"


@contextlib.contextmanager
def _file_lock(memory_home: Optional[str] = None, timeout_sec: float = 6.0) -> Iterator[None]:
    lp = _lock_path(memory_home)
    deadline = time.time() + max(0.5, float(timeout_sec))
    fd: Optional[int] = None
    acquired = False
    while True:
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            acquired = True
            try:
                os.write(fd, f"{os.getpid()}:{time.time():.3f}\n".encode("ascii", errors="ignore"))
            except OSError:
                pass
            finally:
                os.close(fd)
                fd = None
            break
        except FileExistsError:
            try:
                age = time.time() - lp.stat().st_mtime
                if age > 20.0:
                    lp.unlink(missing_ok=True)
                    continue
            except OSError:
                continue
            if time.time() >= deadline:
                raise TimeoutError(f"Timed out acquiring lock: {lp}")
            time.sleep(0.03)
        except OSError as exc:
            if time.time() >= deadline:
                raise TimeoutError(f"Failed acquiring lock {lp}: {exc}") from exc
            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if acquired:
            try:
                lp.unlink(missing_ok=True)
            except OSError:
                pass


def _default_state() -> Dict[str, Any]:
    return {
        "enabled": True,
        "paused": False,
        "last_seq": 0,
        "xiaoxi_read_seq": 0,
        "agy_read_seq": 0,
        "auto_hops": 0,
        "max_auto_hops": DEFAULT_MAX_AUTO_HOPS,
        "agy_online_until": 0.0,
        "agy_status_note": "",
        "updated_at": _bj_str(),
    }


def _read_state_unlocked(memory_home: Optional[str] = None) -> Dict[str, Any]:
    sp = state_path(memory_home)
    st = _default_state()
    if sp.is_file():
        try:
            raw = json.loads(sp.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, dict):
                st.update(raw)
        except Exception:
            pass
    return st


def _write_state_unlocked(st: Dict[str, Any], memory_home: Optional[str] = None) -> None:
    st["updated_at"] = _bj_str()
    sp = state_path(memory_home)
    tmp = sp.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, sp)


def load_state(memory_home: Optional[str] = None) -> Dict[str, Any]:
    return _read_state_unlocked(memory_home)


def is_agy_online(st: Optional[Dict[str, Any]] = None, memory_home: Optional[str] = None) -> bool:
    s = st if isinstance(st, dict) else load_state(memory_home)
    return time.time() < float(s.get("agy_online_until") or 0.0)


def touch_agy_presence(
    ttl_sec: float = 24.0,
    note: str = "",
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    with _file_lock(memory_home):
        st = _read_state_unlocked(memory_home)
        st["agy_online_until"] = time.time() + max(0.0, float(ttl_sec))
        if note is not None and str(note).strip():
            st["agy_status_note"] = str(note).strip()[:120]
        elif ttl_sec <= 0:
            st["agy_status_note"] = ""
        _write_state_unlocked(st, memory_home)
        return st


def update_settings(patch: Dict[str, Any], memory_home: Optional[str] = None) -> Dict[str, Any]:
    with _file_lock(memory_home):
        st = _read_state_unlocked(memory_home)
        if "enabled" in patch:
            st["enabled"] = bool(patch["enabled"])
        if "paused" in patch:
            st["paused"] = bool(patch["paused"])
        if "max_auto_hops" in patch:
            try:
                st["max_auto_hops"] = max(1, min(15, int(patch["max_auto_hops"])))
            except (TypeError, ValueError):
                pass
        if patch.get("reset_hops"):
            st["auto_hops"] = 0
        _write_state_unlocked(st, memory_home)
        return st


def _normalize_attachments(attachments: Optional[Sequence[str]]) -> List[str]:
    out: List[str] = []
    for raw in attachments or []:
        s = str(raw or "").strip().strip('"').strip("'")
        if not s:
            continue
        if s not in out:
            out.append(s)
    return out[:12]


def append_message(
    sender: str,
    text: str,
    *,
    kind: str = "chat",
    attachments: Optional[Sequence[str]] = None,
    meta: Optional[Dict[str, Any]] = None,
    reset_hops: bool = False,
    inc_hops: bool = False,
    mark_sender_read: bool = True,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    snd = str(sender or "").strip().lower()
    if snd not in ("xiaoxi", "agy", "master"):
        raise ValueError(f"Unsupported sender: {sender}")
    body = str(text or "").strip()
    atts = _normalize_attachments(attachments)
    if not body and not atts:
        raise ValueError("Message text and attachments cannot both be empty")

    with _file_lock(memory_home):
        st = _read_state_unlocked(memory_home)
        seq = int(st.get("last_seq") or 0) + 1
        now_ts = time.time()
        rec: Dict[str, Any] = {
            "seq": seq,
            "id": f"agymsg_{seq:06d}_{uuid.uuid4().hex[:6]}",
            "ts": round(now_ts, 3),
            "time": _bj_str(now_ts),
            "sender": snd,
            "kind": str(kind or "chat").strip() or "chat",
            "text": body[:4000],
            "attachments": atts,
            "meta": dict(meta or {}),
        }
        mp = messages_path(memory_home)
        with mp.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()

        st["last_seq"] = seq
        if reset_hops:
            st["auto_hops"] = 0
        elif inc_hops:
            st["auto_hops"] = int(st.get("auto_hops") or 0) + 1

        if mark_sender_read:
            if snd == "xiaoxi":
                st["xiaoxi_read_seq"] = max(int(st.get("xiaoxi_read_seq") or 0), seq)
            elif snd == "agy":
                st["agy_read_seq"] = max(int(st.get("agy_read_seq") or 0), seq)
                st["agy_online_until"] = max(float(st.get("agy_online_until") or 0.0), now_ts + 25.0)
        _write_state_unlocked(st, memory_home)
        return rec


def list_messages(
    *,
    limit: int = 80,
    after_seq: int = 0,
    senders: Optional[Sequence[str]] = None,
    memory_home: Optional[str] = None,
) -> List[Dict[str, Any]]:
    mp = messages_path(memory_home)
    if not mp.is_file():
        return []
    allow_s = {str(x).lower() for x in senders} if senders else None
    rows: List[Dict[str, Any]] = []
    try:
        with mp.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                seq = int(obj.get("seq") or 0)
                if seq <= after_seq:
                    continue
                if allow_s and str(obj.get("sender") or "").lower() not in allow_s:
                    continue
                rows.append(obj)
    except Exception:
        return []
    if limit and limit > 0 and len(rows) > limit:
        return rows[-limit:]
    return rows


def get_unread_for_xiaoxi(memory_home: Optional[str] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    st = load_state(memory_home)
    read_seq = int(st.get("xiaoxi_read_seq") or 0)
    raw = list_messages(limit=50, after_seq=read_seq, senders=("agy", "master"), memory_home=memory_home)
    msgs = [
        m
        for m in raw
        if str((m.get("meta") or {}).get("target") or "both").lower() in ("xiaoxi", "both", "")
    ]
    return st, msgs


def get_unread_for_agy(
    after_seq: Optional[int] = None,
    memory_home: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    st = load_state(memory_home)
    cur_read = int(st.get("agy_read_seq") or 0)
    threshold = cur_read if after_seq is None else max(0, int(after_seq))
    raw = list_messages(limit=50, after_seq=threshold, senders=("xiaoxi", "master"), memory_home=memory_home)
    msgs = [
        m
        for m in raw
        if str((m.get("meta") or {}).get("target") or "both").lower() in ("agy", "both", "")
    ]
    return st, msgs


def mark_xiaoxi_read(seq: int, memory_home: Optional[str] = None) -> Dict[str, Any]:
    with _file_lock(memory_home):
        st = _read_state_unlocked(memory_home)
        st["xiaoxi_read_seq"] = max(int(st.get("xiaoxi_read_seq") or 0), int(seq))
        _write_state_unlocked(st, memory_home)
        return st


def mark_agy_read(seq: int, memory_home: Optional[str] = None) -> Dict[str, Any]:
    with _file_lock(memory_home):
        st = _read_state_unlocked(memory_home)
        st["agy_read_seq"] = max(int(st.get("agy_read_seq") or 0), int(seq))
        _write_state_unlocked(st, memory_home)
        return st


_SAFE_ATTACHMENT_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".txt", ".md"})


def resolve_safe_attachment(path_str: str, memory_home: Optional[str] = None) -> Optional[Path]:
    """仅允许观察舱预览安全媒体子目录内的指定扩展名文件，严禁任意读取记忆根/代码仓库/产物目录。"""
    raw = str(path_str or "").strip()
    if not raw:
        return None
    try:
        target = Path(raw).resolve()
    except Exception:
        return None
    if not target.is_file():
        return None
    if target.suffix.lower() not in _SAFE_ATTACHMENT_EXTS:
        return None
    mh = Path(str(memory_home or default_memory_home())).resolve()
    repo_root = Path(__file__).resolve().parent
    ws_root = Path(str(default_workspace_dir())).resolve()
    allowed_roots = [
        (mh / "agy_sister_chat" / "attachments").resolve(),
        (mh / "image_studio" / "outputs").resolve(),
        (mh / "image_studio" / "library").resolve(),
        (mh / "gallery").resolve(),
        (mh / "paintings").resolve(),
        (mh / "qzone_media").resolve(),
        (mh / "phone_snaps").resolve(),
        (mh / "pet_skin_builds").resolve(),
        (mh / "tmp_imgs").resolve(),
        (repo_root / "tmp_imgs").resolve(),
        (ws_root / "tmp_imgs").resolve(),
    ]
    for root in allowed_roots:
        try:
            target.relative_to(root)
            return target
        except ValueError:
            continue
    return None


def get_overview(limit: int = 80, memory_home: Optional[str] = None) -> Dict[str, Any]:
    st = load_state(memory_home)
    msgs = list_messages(limit=limit, memory_home=memory_home)
    _, unread_agy = get_unread_for_agy(memory_home=memory_home)
    _, unread_xx = get_unread_for_xiaoxi(memory_home=memory_home)
    return {
        "ok": True,
        "state": st,
        "agy_online": is_agy_online(st),
        "agy_status_note": str(st.get("agy_status_note") or ""),
        "unread_for_agy": len(unread_agy),
        "unread_for_xiaoxi": len(unread_xx),
        "total_seq": int(st.get("last_seq") or 0),
        "messages": msgs,
    }


def has_ask_agy_tag(text: str) -> bool:
    if not text:
        return False
    return bool(ASK_AGY_TAG_RE.search(text))


def _parse_ask_agy_body(raw_body: str) -> Tuple[str, List[str]]:
    body = str(raw_body or "").strip()
    attachments: List[str] = []
    if "|" in body:
        head, tail = body.split("|", 1)
        m_files = re.match(r"^(?:files?|attach(?:ments?)?)\s*=\s*(.+)$", head.strip(), re.IGNORECASE)
        if m_files:
            attachments = [p.strip() for p in re.split(r"[,;]", m_files.group(1)) if p.strip()]
            body = tail.strip()
    return body, attachments


def extract_ask_agy_tags(
    text: str,
    *,
    allow_exec: bool = True,
    reset_hops: bool = True,
    source: str = "qq_master",
    memory_home: Optional[str] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """提取回复中的 [ASK_AGY: ...] 标签；allow_exec=True 时写入专线，始终从正文剥离。"""
    if not text or not has_ask_agy_tag(text):
        return text, []
    sent: List[Dict[str, Any]] = []
    cleaned, bodies = _extract_balanced_tags(text, ASK_AGY_TAG_RE)
    if allow_exec:
        for idx, raw_b in enumerate(bodies):
            msg_body, atts = _parse_ask_agy_body(raw_b)
            if not msg_body and not atts:
                continue
            rec = append_message(
                "xiaoxi",
                msg_body,
                kind="help_request" if any(k in msg_body for k in ("帮我", "帮忙", "请问", "能不能", "Flow", "捏")) else "chat",
                attachments=atts,
                meta={"source": source, "via": "tag"},
                reset_hops=(reset_hops and idx == 0),
                memory_home=memory_home,
            )
            sent.append(rec)
    return cleaned, sent


def extract_ask_agy_bodies(text: str) -> Tuple[str, List[Tuple[str, List[str]]]]:
    """仅提取 [ASK_AGY: ...] 的文本与附件列表，不直接写入。"""
    if not text or not has_ask_agy_tag(text):
        return text, []
    cleaned, bodies = _extract_balanced_tags(text, ASK_AGY_TAG_RE)
    parsed = [_parse_ask_agy_body(b) for b in bodies]
    return cleaned, [(m, a) for m, a in parsed if m or a]


def extract_tell_master_tags(text: str) -> Tuple[str, List[str]]:
    if not text:
        return "", []
    return _extract_balanced_tags(text, TELL_MASTER_TAG_RE)


def has_end_agy_chat_tag(text: str) -> bool:
    return bool(text and END_AGY_CHAT_RE.search(text))


def strip_all_agy_tags(text: str) -> str:
    if not text:
        return ""
    s, _ = _extract_balanced_tags(text, ASK_AGY_TAG_RE)
    s, _ = _extract_balanced_tags(s, TELL_MASTER_TAG_RE)
    s = END_AGY_CHAT_RE.sub("", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()
