"""小汐（大肥鱼）一站式本地前端观察舱 & 控制后台服务。

独立进程运行于 http://127.0.0.1:3018，不与 bridge.py QQ 主进程耦合：
- 只读取并汇总小汐自己的 life_state / self_prefs / qq_status / bridge.log / transcript / dsh-soul / memes；
- 严格只访问小汐自己的会话与 SQLite 记忆库（WAL 只读查询），彻底隔离哈基米与缇娅；
- 提供安全的调参、回滚、念头/兴趣管理、状态微调、门卫干跑与网页试聊能力。
"""
from __future__ import annotations

import asyncio
import atexit
import base64
import datetime
import glob
import hashlib
import hmac
import http.cookies
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from life_state import (  # noqa: E402
    DEFAULT_INTEREST_ANCHORS,
    PREFS_SCHEMA,
    LifeStateManager,
    _MASTER_BOOST_RE,
    _clamp,
    extract_and_run_pet_tags,
    extract_and_run_room_tags,
    format_cross_channel_context,
    load_self_prefs,
    record_master_cross_turn,
    rollback_self_pref,
    update_self_pref,
)
from bili_watch import DEFAULT_CACHE_DIR, extract_bvid, format_bili_context_block, prepare_bili_context  # noqa: E402
from stimulus_engine import (  # noqa: E402
    fetch_bilibili_delta,
    fetch_github_delta,
    fetch_github_readme,
    fetch_github_repo_meta,
    fetch_nanjing_weather,
    normalize_github_repo,
    sample_soul_memory,
)
from activity_engine import (  # noqa: E402
    SanctuaryStore,
    apply_activity_result,
    build_activity_prompt,
    parse_json_obj,
    select_deep_activity_slot,
)
from fish_home_bridge import (  # noqa: E402
    FishHomeBridge,
    begin_fish_home_activity,
    cleanup_tmp_imgs,
    end_fish_home_activity,
    sync_fish_home_vitals_async,
)
import numen_mc_bridge as nmb  # noqa: E402
from platform_compat import (  # noqa: E402
    IS_WINDOWS,
    default_memory_home,
    default_workspace_dir,
    find_agy_bin,
    find_node_bin,
    resolve_cross_path,
)
from memory_v2 import (  # noqa: E402
    L0CoreMemoryStore,
    get_memory_v2_overview,
    insert_clean_l1_fact,
    is_tool_json_text,
    list_retired_nodes,
    restore_node,
    retire_node,
    run_sleep_consolidation,
)
from gemini_api_client import (  # noqa: E402
    BudgetExceededError,
    GeminiSessionStore,
    MissingApiKeyError,
    call_gemini_oneshot_sync,
    get_api_key,
    get_free_api_key,
    is_gemini_api_backend,
    mask_api_key,
    run_gemini_session_turn_sync,
)
from usage_telemetry import get_api_spend_status, get_usage_summary, record_usage  # noqa: E402
from master_taste import load_taste, remove_taste, upsert_dislike, upsert_like
from xiaoxi_painter import generate_painting, get_paintings_dir, list_paintings  # noqa: E402
import studio_routes  # noqa: E402
from meme_engine import (  # noqa: E402
    TEMPLATE_SPECS,
    backfill_meme_vectors,
    build_meme_prompt_hint,
    get_meme_stats,
    load_catalog,
    render_animated_template,
    resolve_meme_tags,
    search_memes,
    sync_aigengtu_index,
    sync_unified_catalog,
    update_meme_entry,
)

CONFIG_PATH = HERE / "config.json"
SESSIONS_PATH = HERE / "sessions.json"
WEB_SESSIONS_PATH = HERE / "web_test_sessions.json"
QQ_STATUS_PATH = HERE / "qq_status.json"
LOG_PATH = HERE / "bridge.log"
SOUL_RUNNER = HERE / "soul_memory_runner.mjs"
MEMES_DIR = Path.home() / ".xiaoxi-memory" / "memes_pack"
MEMES_INDEX_PATH = MEMES_DIR / "index.json"
DASHBOARD_DIR = HERE / "dashboard"
BRAIN_DIR = Path.home() / ".gemini" / "antigravity-cli" / "brain"

DEFAULT_PORT = 3018
PET_SERVER_URL = "http://127.0.0.1:17895"
DEFAULT_SOUL_SCOPE = "project:0d57f43022c5cf0937c13bf405f60fd271fb166bd0e62c45a18bc0ddd365d3a5"

_TEST_CHAT_LOGS: List[Dict[str, Any]] = []
_TEST_CHAT_LOGS_LOCK = threading.Lock()
_SESSIONS_FILE_LOCK = threading.RLock()
_PET_CHAT_LOCK = threading.Lock()
_FISH_BRIDGE_LOCK = threading.Lock()
_FISH_BRIDGE_INST: Optional[FishHomeBridge] = None
_SCREEN_PEEK_RE = re.compile(r"(?:看看屏幕|看下屏幕|看一眼屏幕|截屏看看|帮我看下报错|看看报错|屏幕怎么了|看我屏幕)")

_MAX_JSON_BODY_BYTES = 22 * 1024 * 1024
_BILI_COVER_DOMAINS = ("hdslb.com", "bilibili.com", "biliimg.com")
_BILI_COVER_ALLOWED_CTYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
_BILI_COVER_MAX_BYTES = 8 * 1024 * 1024
_PET_PROXY_ALLOWED_PREFIXES = ("api/shenshen/", "api/pet/", "api/looks", "api/prefs", "api/figures")


class _PayloadTooLargeError(Exception):
    pass


def _qs_int(
    qs: Dict[str, List[str]],
    key: str,
    default: int,
    lo: Optional[int] = None,
    hi: Optional[int] = None,
) -> int:
    raw = (qs.get(key) or [""])[0].strip()
    if not raw:
        val = default
    else:
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = default
    if lo is not None:
        val = max(lo, val)
    if hi is not None:
        val = min(hi, val)
    return val


def _normalize_origin(raw: str) -> Optional[Tuple[str, str, int]]:
    s = str(raw or "").strip()
    if not s or s.lower() == "null":
        return None
    try:
        u = urllib.parse.urlsplit(s)
        scheme = (u.scheme or "").lower()
        host = (u.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            return None
        port = u.port
        if port is None:
            port = 443 if scheme == "https" else 80
        return (scheme, host, port)
    except Exception:
        return None


def _is_allowed_bili_cover_url(raw_url: str) -> bool:
    try:
        up = urllib.parse.urlparse(raw_url)
    except Exception:
        return False
    if up.scheme not in ("http", "https"):
        return False
    host = (up.hostname or "").lower().rstrip(".")
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in _BILI_COVER_DOMAINS)


class _BiliCoverRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not _is_allowed_bili_cover_url(resolved):
            raise urllib.error.HTTPError(resolved, 403, "Redirect target blocked", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _is_safe_pet_proxy_sub(sub_path: str) -> bool:
    if not sub_path or ".." in sub_path or "\\" in sub_path or "\x00" in sub_path:
        return False
    dec = urllib.parse.unquote(sub_path)
    if not dec or ".." in dec or "\\" in dec or "\x00" in dec or dec.startswith("/") or "://" in dec:
        return False
    for pfx in _PET_PROXY_ALLOWED_PREFIXES:
        if pfx.endswith("/"):
            if dec.startswith(pfx):
                return True
        elif dec == pfx or dec.startswith(pfx + "/"):
            return True
    return False


def _is_numen_v1_path(path: str) -> bool:
    return (
        path.startswith("/v1/")
        or path.startswith("/beta/")
        or path in ("/models", "/chat/completions", "/audio/speech", "/audio/transcriptions")
    )


def _get_fish_bridge(mh: Optional[str] = None) -> FishHomeBridge:
    global _FISH_BRIDGE_INST
    with _FISH_BRIDGE_LOCK:
        cfg = load_config()
        target_mh = mh or memory_home(cfg)
        ws_dir = str(cfg.get("workspace_dir") or HERE)
        if _FISH_BRIDGE_INST is None or _FISH_BRIDGE_INST.memory_home != target_mh:
            port = int(os.environ.get("XIAOXI_DASHBOARD_PORT", str(DEFAULT_PORT)))
            _FISH_BRIDGE_INST = FishHomeBridge(target_mh, dashboard_port=port, ws_dir=ws_dir)
            try:
                mgr = LifeStateManager(target_mh, cfg)
                _FISH_BRIDGE_INST.sync_all_mirrors(ws_dir=ws_dir, prefs=load_self_prefs(target_mh), life_state=mgr.state)
            except Exception:
                pass
        return _FISH_BRIDGE_INST


def _generate_xiaoxi_doodle_for_easel(mh: str, cfg: Dict[str, Any], prompt_hint: str) -> Dict[str, Any]:
    """用小汐大脑画一张 SVG 涂鸦，同时存入观察舱涂鸦墙并渲染 PNG 挂上鱼鱼窝 3D 画架。"""
    ws_dir = str(cfg.get("workspace_dir") or HERE)
    mgr = LifeStateManager(mh, cfg)
    store = SanctuaryStore(mh, ws_dir)
    topic = str(prompt_hint or "今天的小心情").strip()[:160]
    prompt = (
        f"[鱼鱼窝画架作画请求] 请以小汐的审美，围绕「{topic}」画一幅温柔可爱、色彩柔和、构图饱满的矢量 SVG 插画（viewBox='0 0 400 400'，带背景与细节，禁用 script/外部图片）。\n"
        '严格只输出一行合法 JSON：{"title":"画作名(<=16字)","caption":"一句话配文","svg":"<svg ...>...</svg>"}'
    )
    raw = _run_agy_oneshot(prompt, cfg, timeout_sec=65, source="doodle_easel")
    parsed = parse_json_obj(raw)
    svg_str = str(parsed.get("svg") or "").strip()
    if "<svg" not in svg_str.lower():
        m = re.search(r"<svg[\s\S]*?</svg>", raw or "", re.IGNORECASE)
        svg_str = m.group(0) if m else ""
    title = str(parsed.get("title") or topic[:16] or "小汐涂鸦").strip()[:40]
    caption = str(parsed.get("caption") or f"在鱼鱼窝画架画的《{title}》").strip()[:140]
    if not svg_str:
        return {"ok": False, "code": "PAINT_FAILED", "error": "小汐这次没画出有效 SVG，请换个描述再试"}
    item = store.add_doodle(title=title, caption=caption, raw_svg=svg_str)
    if not item:
        return {"ok": False, "code": "PAINT_FAILED", "error": "SVG 安全校验未通过"}
    fb = _get_fish_bridge(mh)
    pushed = fb.push_doodle_to_easel(item["svg"], title=item["title"], doodle_id=item["id"])
    if not pushed.get("ok"):
        return {"ok": False, "code": "PAINT_RENDER_FAILED", "error": pushed.get("error") or "涂鸦转 PNG 失败"}
    mgr.add_mind_note(
        source_type="fish_home_paint",
        source_detail=f"画架作画《{item['title']}》",
        inner_note=f"在鱼鱼窝画架画了一张《{item['title']}》：{caption}",
        mood_shift="happy",
        woke_main=False,
    )
    return {"ok": True, "mime": "image/png", "b64": pushed["b64"], "doodle": item}


def load_config() -> Dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        cfg = json.load(f)
    if isinstance(cfg, dict):
        cfg["memory_home"] = resolve_cross_path(cfg.get("memory_home"), default_memory_home())
        cfg["workspace_dir"] = resolve_cross_path(cfg.get("workspace_dir"), default_workspace_dir())
    return cfg


def memory_home(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg or load_config()
    mh = str(c.get("memory_home") or "").strip()
    return resolve_cross_path(mh, default_memory_home())


def soul_db_path(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg or load_config()
    p = str(c.get("soul_db_path") or "").strip()
    return p or os.path.join(memory_home(c), "soul", "evolve.sqlite")


def soul_scope(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg or load_config()
    return str(c.get("soul_scope") or DEFAULT_SOUL_SCOPE).strip()


def _live_proxy_env(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["AGY_MEMORY_HOME"] = memory_home(cfg)
    env["SOUL_DB_PATH"] = soul_db_path(cfg)
    env["SOUL_SCOPE"] = soul_scope(cfg)
    if os.name == "nt":
        import socket
        import urllib.parse

        def _tcp_open(h: str, p: int) -> bool:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.2)
            try:
                return s.connect_ex((h, int(p))) == 0
            except Exception:
                return False
            finally:
                try:
                    s.close()
                except Exception:
                    pass

        proxy_url = ""
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled or 0) == 1 and str(server or "").strip():
                s = str(server).strip()
                proxy_url = s if "://" in s else f"http://{s}"
        except Exception:
            pass

        if not proxy_url:
            for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
                raw = str(env.get(k) or "").strip()
                if not raw:
                    continue
                cand = raw if "://" in raw else f"http://{raw}"
                u = urllib.parse.urlparse(cand)
                if u.hostname and u.port and _tcp_open(u.hostname, u.port):
                    proxy_url = f"{u.scheme or 'http'}://{u.hostname}:{u.port}"
                    break
        if not proxy_url:
            for port in (7897, 7890, 10809):
                if _tcp_open("127.0.0.1", port):
                    proxy_url = f"http://127.0.0.1:{port}"
                    break

        if proxy_url:
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                env[k] = proxy_url
            if not env.get("NO_PROXY") and not env.get("no_proxy"):
                env["NO_PROXY"] = "localhost,127.0.0.1,::1"
                env["no_proxy"] = "localhost,127.0.0.1,::1"
        else:
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                env.pop(k, None)
    return env


def _subprocess_kwargs() -> Dict[str, Any]:
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {"startupinfo": si}


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        with path.open("r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(payload, encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _meme_to_url(f_str: str, mh: str) -> str:
    s = str(f_str or "").strip()
    if not s:
        return "/memes/meme_001.gif"
    if s.startswith(("http://", "https://")):
        return s
    norm = s.replace("/", os.sep)
    bn = os.path.basename(norm)
    low = norm.lower()
    if f"{os.sep}memes_pack{os.sep}nekowhale{os.sep}" in low:
        return f"/memes_ext/nekowhale/{urllib.parse.quote(bn)}"
    if f"{os.sep}memes_pack{os.sep}renders{os.sep}" in low:
        return f"/memes_ext/renders/{urllib.parse.quote(bn)}"
    if f"{os.sep}memes_pack{os.sep}aigengtu_cache{os.sep}" in low:
        return f"/memes_ext/aigengtu_cache/{urllib.parse.quote(bn)}"
    return f"/memes/{urllib.parse.quote(bn)}"


def _load_memes(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    mh = memory_home(cfg)
    raw_memes = load_catalog(mh)
    out: List[Dict[str, Any]] = []
    for m in raw_memes:
        f_str = str(m.get("file") or "").strip()
        if not f_str:
            continue
        is_remote = f_str.startswith(("http://", "https://"))
        basename = m.get("filename") or (os.path.basename(f_str) if not is_remote else (m.get("id") or "remote"))
        # 梗鲸远程条目在列表网格里优先用轻量 preview 缩略图，点开弹窗用原图/本地缓存
        full_url = _meme_to_url(f_str, mh)
        thumb_url = str(m.get("preview_url") or full_url) if (m.get("source") == "aigengtu" and is_remote) else full_url
        out.append(
            {
                "id": m.get("id") or basename,
                "file": f_str,
                "filename": basename,
                "source": m.get("source") or "builtin",
                "emotion": m.get("emotion") or "日常",
                "caption": m.get("caption") or "",
                "url": full_url,
                "thumbUrl": thumb_url,
                "pageUrl": m.get("page_url") or "",
                "desc": m.get("desc") or "",
                "use": m.get("use") or "",
                "scenarios": m.get("scenarios") or [],
                "enabled": bool(m.get("enabled", True)),
                "sent_count": int(m.get("sent_count") or 0),
            }
        )
    return out


def _pick_mood_meme(state: Dict[str, Any], phase: str, memes: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not memes:
        return None
    by_file = {m["filename"]: m for m in memes}
    energy = float(state.get("energy", 75.0))
    valence = float(state.get("valence", 0.2))
    boredom = float(state.get("boredom", 20.0))

    if phase in ("thinking", "batching"):
        return by_file.get("05.gif") or by_file.get("04.gif") or memes[0]
    if energy < 32:
        return by_file.get("06.gif") or memes[0]
    if valence < -0.2:
        return by_file.get("02.gif") or by_file.get("03.gif") or memes[0]
    if boredom > 60:
        return by_file.get("07.gif") or by_file.get("04.gif") or memes[0]
    if valence > 0.42 and energy > 62:
        return by_file.get("01.gif") or memes[0]
    return by_file.get("04.gif") or by_file.get("05.gif") or memes[0]


def _soul_sqlite_ro(cfg: Optional[Dict[str, Any]] = None) -> Optional[sqlite3.Connection]:
    db_file = soul_db_path(cfg)
    if not os.path.isfile(db_file):
        return None
    uri = f"file:{db_file.replace(os.sep, '/')}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=2.0, check_same_thread=False)


def get_soul_summary(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    conn = _soul_sqlite_ro(cfg)
    if conn is None:
        return {"ok": False, "error": "evolve.sqlite 不存在"}
    sc = soul_scope(cfg)
    try:
        cur = conn.cursor()
        by_kind = {}
        active_total = 0
        pinned_total = 0
        for kind, cnt, pins in cur.execute(
            "SELECT kind, COUNT(*), SUM(CASE WHEN pin>0 THEN 1 ELSE 0 END) "
            "FROM node WHERE scope=? AND state='active' GROUP BY kind",
            (sc,),
        ):
            by_kind[kind] = cnt
            active_total += cnt
            pinned_total += int(pins or 0)

        edges_cnt = cur.execute("SELECT COUNT(*) FROM edge WHERE scope=?", (sc,)).fetchone()[0]
        spans_cnt = cur.execute("SELECT COUNT(*) FROM span WHERE scope=?", (sc,)).fetchone()[0]
        sessions_cnt = cur.execute("SELECT COUNT(DISTINCT session) FROM span WHERE scope=?", (sc,)).fetchone()[0]

        handoff_row = cur.execute(
            "SELECT claim, session, seen FROM node WHERE scope=? AND kind='progress' AND state='active' "
            "ORDER BY seen DESC LIMIT 1",
            (sc,),
        ).fetchone()

        return {
            "ok": True,
            "dbPath": soul_db_path(cfg),
            "scope": sc,
            "activeNodes": active_total,
            "pinnedNodes": pinned_total,
            "byKind": by_kind,
            "edges": edges_cnt,
            "spans": spans_cnt,
            "sessions": sessions_cnt,
            "latestMemory": {
                "claim": handoff_row[0],
                "session": handoff_row[1],
                "seen": handoff_row[2],
            }
            if handoff_row
            else None,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        conn.close()


def get_soul_graph(query: str = "", limit: int = 80, pinned_only: bool = False, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    conn = _soul_sqlite_ro(cfg)
    if conn is None:
        return {"ok": False, "nodes": [], "edges": [], "recall": None}
    sc = soul_scope(cfg)
    q = query.strip()
    recall_res: Optional[Dict[str, Any]] = None

    try:
        cur = conn.cursor()
        params: List[Any] = [sc]
        where = ["scope=?", "state='active'"]
        if pinned_only:
            where.append("pin > 0")
        if q:
            where.append("(claim LIKE ? OR terms LIKE ?)")
            like_q = f"%{q}%"
            params.extend([like_q, like_q])
        params.append(max(12, min(160, limit)))

        sql = (
            "SELECT id, kind, claim, pin, weight, support, hits, salience, seen, session "
            f"FROM node WHERE {' AND '.join(where)} "
            "ORDER BY pin DESC, salience DESC, weight DESC, seen DESC LIMIT ?"
        )
        nodes: List[Dict[str, Any]] = []
        node_ids: List[str] = []
        for r in cur.execute(sql, params):
            node_ids.append(r[0])
            nodes.append(
                {
                    "id": r[0],
                    "kind": r[1],
                    "claim": r[2],
                    "pin": int(r[3] or 0),
                    "weight": round(float(r[4] or 0.0), 3),
                    "support": int(r[5] or 1),
                    "hits": int(r[6] or 0),
                    "salience": round(float(r[7] or 0.0), 3),
                    "seen": int(r[8] or 0),
                    "session": r[9] or "",
                }
            )

        edges: List[Dict[str, Any]] = []
        if node_ids:
            placeholders = ",".join("?" for _ in node_ids)
            edge_sql = (
                f"SELECT id, src, dst, rel, w FROM edge WHERE scope=? "
                f"AND src IN ({placeholders}) AND dst IN ({placeholders}) "
                "ORDER BY w DESC LIMIT 360"
            )
            for r in cur.execute(edge_sql, [sc, *node_ids, *node_ids]):
                edges.append(
                    {
                        "id": r[0],
                        "source": r[1],
                        "target": r[2],
                        "rel": r[3],
                        "w": round(float(r[4] or 0.0), 3),
                    }
                )

        recent_spans: List[Dict[str, Any]] = []
        if q:
            try:
                for sp in cur.execute(
                    "SELECT session, seq, text FROM span_fts WHERE scope=? AND span_fts MATCH ? LIMIT 30",
                    (sc, f'"{q.replace(chr(34), "")}"'),
                ):
                    if not is_tool_json_text(sp[2]):
                        recent_spans.append({"session": sp[0], "seq": sp[1], "text": sp[2]})
                        if len(recent_spans) >= 15:
                            break
            except Exception:
                for sp in cur.execute(
                    "SELECT session, seq, text FROM span WHERE scope=? AND text LIKE ? ORDER BY id DESC LIMIT 30",
                    (sc, f"%{q}%"),
                ):
                    if not is_tool_json_text(sp[2]):
                        recent_spans.append({"session": sp[0], "seq": sp[1], "text": sp[2]})
                        if len(recent_spans) >= 15:
                            break

            if SOUL_RUNNER.is_file():
                try:
                    node_bin = find_node_bin()
                    proc = subprocess.run(
                        [node_bin, str(SOUL_RUNNER), "recall", q],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=8,
                        cwd=str(HERE),
                        env=_live_proxy_env(cfg),
                        **_subprocess_kwargs(),
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        recall_res = json.loads(proc.stdout)
                except Exception:
                    pass

        return {
            "ok": True,
            "query": q,
            "nodes": nodes,
            "edges": edges,
            "spans": recent_spans,
            "recall": recall_res,
        }
    except Exception as e:
        return {"ok": False, "error": str(e), "nodes": [], "edges": [], "spans": []}
    finally:
        conn.close()


def _allowed_xiaoxi_cids() -> List[str]:
    cids: List[str] = []
    sess = _read_json(SESSIONS_PATH, {})
    if isinstance(sess, dict):
        for v in sess.values():
            if isinstance(v, str) and v.strip() and v.strip() not in cids:
                cids.append(v.strip())
    qq_st = _read_json(QQ_STATUS_PATH, {})
    if isinstance(qq_st, dict):
        cid = str(qq_st.get("conversation_id") or "").strip()
        if cid and cid not in cids:
            cids.append(cid)
    wsess = _read_json(WEB_SESSIONS_PATH, {})
    if isinstance(wsess, dict):
        for v in wsess.values():
            if isinstance(v, str) and v.strip() and v.strip() not in cids:
                cids.append(v.strip())
    return cids


def _clean_user_msg_for_ui(content: str) -> str:
    marker = "[User Message]"
    if marker in content:
        content = content.split(marker, 1)[1]
    if "</USER_REQUEST>" in content:
        content = content.split("</USER_REQUEST>", 1)[0]
    content = content.replace("<USER_REQUEST>", "").strip()
    return content


def _fmt_iso_bj(iso_str: Optional[str]) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        bj = datetime.timezone(datetime.timedelta(hours=8))
        return dt.astimezone(bj).strftime("%m-%d %H:%M:%S")
    except Exception:
        return iso_str


def get_thinking_feed(limit: int = 40) -> Dict[str, Any]:
    # 优先读取 ACP 实时捕获的 Thinking + 工具调用 + 硬沙箱拦截日志（零盘扫延迟）
    cfg = load_config()
    acp_log = Path(memory_home(cfg)) / "acp_thinking.jsonl"
    if acp_log.is_file():
        try:
            raw_lines = acp_log.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
            acp_items: List[Dict[str, Any]] = []
            latest_cid = ""
            for rl in raw_lines:
                rl = rl.strip()
                if not rl:
                    continue
                try:
                    rec = json.loads(rl)
                except Exception:
                    continue
                ts = str(rec.get("time") or "")
                lane = str(rec.get("lane") or "acp")
                latest_cid = str(rec.get("session_id") or latest_cid)
                u_txt = str(rec.get("user") or "").strip()
                if u_txt:
                    acp_items.append({"type": "user", "time": ts, "text": f"[{lane}] {u_txt}"})
                for blk in rec.get("blocked") or []:
                    acp_items.append({"type": "tool", "time": ts, "text": f"🛡️ 硬沙箱拦截: {blk}"})
                tools = list(rec.get("tools") or [])
                thinking = str(rec.get("thinking") or "").strip()
                reply = str(rec.get("text") or "").strip()
                usage = rec.get("usage") if isinstance(rec.get("usage"), dict) else {}
                elapsed = rec.get("elapsed_sec")
                meta_line = ""
                if elapsed is not None:
                    cost_v = rec.get("cost_usd")
                    cost_part = f" · ${float(cost_v):.4f}" if cost_v is not None and float(cost_v) > 0 else ""
                    prefix = "Gemini" if lane.startswith("gemini_api") else f"ACP:{lane}"
                    meta_line = f"[{prefix} · {elapsed}s · cache={usage.get('cachedReadTokens', 0)} in={usage.get('inputTokens', 0)} out={usage.get('outputTokens', 0)}{cost_part}]"
                if thinking or tools or reply:
                    acp_items.append(
                        {
                            "type": "assistant",
                            "time": ts,
                            "thinking": f"{meta_line}\n{thinking}".strip() if meta_line else thinking,
                            "tools": tools,
                            "text": reply,
                        }
                    )
            if acp_items:
                return {"ok": True, "conversation_id": latest_cid, "items": acp_items[-limit:]}
        except Exception:
            pass

    allowed = set(_allowed_xiaoxi_cids())
    if not allowed:
        return {"ok": True, "conversation_id": "", "items": []}

    pattern = str(BRAIN_DIR / "*" / ".system_generated" / "logs" / "transcript.jsonl")
    candidates = [Path(p) for p in glob.glob(pattern) if Path(p).parents[2].name in allowed]
    if not candidates:
        return {"ok": True, "conversation_id": "", "items": []}

    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    cid = latest.parents[2].name

    full_map: Dict[int, Dict[str, Any]] = {}
    full_path = latest.parent / "transcript_full.jsonl"

    steps: List[Dict[str, Any]] = []
    try:
        with latest.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    steps.append(json.loads(s))
                except json.JSONDecodeError:
                    pass
    except Exception:
        pass

    relevant = [st for st in steps if st.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC")][-limit:]
    need_full = {st.get("step_index") for st in relevant if st.get("truncated_fields")}
    if need_full and full_path.is_file():
        try:
            with full_path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                        if obj.get("step_index") in need_full:
                            full_map[obj["step_index"]] = obj
                    except Exception:
                        pass
        except Exception:
            pass

    items: List[Dict[str, Any]] = []
    for st in relevant:
        if st.get("truncated_fields") and st.get("step_index") in full_map:
            st = full_map[st["step_index"]]
        stype = st.get("type", "")
        ts = _fmt_iso_bj(st.get("created_at"))
        content = (st.get("content") or "").strip()
        thinking = (st.get("thinking") or "").strip()
        tools = [tc.get("name", "?") for tc in (st.get("tool_calls") or []) if isinstance(tc, dict)]

        if stype == "USER_INPUT":
            items.append({"type": "user", "time": ts, "text": _clean_user_msg_for_ui(content)})
        elif stype == "PLANNER_RESPONSE":
            if thinking or tools or content:
                items.append(
                    {
                        "type": "assistant",
                        "time": ts,
                        "thinking": thinking,
                        "tools": tools,
                        "text": content,
                    }
                )
        elif stype == "GENERIC":
            summary = (st.get("tool_summary") or st.get("name") or "").strip()
            if summary:
                items.append({"type": "tool", "time": ts, "text": summary})

    return {"ok": True, "conversation_id": cid, "items": items}


def get_bridge_logs(limit: int = 120, kind_filter: str = "all") -> List[Dict[str, Any]]:
    if not LOG_PATH.is_file():
        return []
    try:
        with LOG_PATH.open("r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()[-400:]
    except Exception:
        return []

    out: List[Dict[str, Any]] = []
    for raw in lines:
        m = re.match(r"^(\d{2}:\d{2}:\d{2})\s+\[(\w+)\]\s+(.*)$", raw)
        if not m:
            continue
        t_str, level, msg = m.group(1), m.group(2), m.group(3)
        lvl_up = level.upper()
        tag = "sys"
        if lvl_up in ("ERROR", "CRITICAL") or "❌" in msg:
            tag = "error"
        elif "📖" in msg or "内心小剧场" in msg:
            tag = "theater"
        elif "🎯" in msg or "门卫" in msg or "兴趣与档位" in msg:
            tag = "gate"
        elif any(k in msg for k in ("dsh-soul", "Memory V2", "SurfCore", "✨", "记忆沉淀", "记忆维护")):
            tag = "soul"
        elif "📩" in msg:
            tag = "in"
        elif "🐋" in msg or "🎙️" in msg:
            tag = "out"
        elif any(k in msg for k in ("🧠", "💭", "💌", "🛑", "🎬", "🐙", "🧩", "🤫", "🚦", "巡检")):
            tag = "proactive"
        elif lvl_up == "WARNING":
            tag = "error"

        if kind_filter == "error":
            if tag != "error" and lvl_up not in ("ERROR", "CRITICAL", "WARNING"):
                continue
        elif kind_filter != "all" and tag != kind_filter:
            continue
        out.append({"time": t_str, "level": level, "tag": tag, "message": msg})
    return list(reversed(out[-limit:]))


def run_web_test_chat(
    text: str,
    dry_run: bool = False,
    msg_type: str = "private",
    is_master: bool = True,
    is_bot: bool = False,
    reset: bool = False,
) -> Dict[str, Any]:
    cfg = load_config()
    mh = memory_home(cfg)
    mgr = LifeStateManager(mh, cfg)
    use_gapi = is_gemini_api_backend(cfg)
    agy_bin = "" if use_gapi else (shutil.which("agy") or "agy")
    gate_model = str(cfg.get("gate_model", "gemini-3.5-flash-lite" if use_gapi else "gemini-3.8-flash-low"))
    cwd_dir = str(cfg.get("workspace_dir") or HERE)
    proxy_env = _live_proxy_env(cfg)

    with _SESSIONS_FILE_LOCK:
        wsess = _read_json(WEB_SESSIONS_PATH, {})
        if not isinstance(wsess, dict):
            wsess = {}
        if reset:
            wsess.pop("web_tester", None)
            _atomic_write_json(WEB_SESSIONS_PATH, wsess)
    if reset:
        if use_gapi:
            GeminiSessionStore(mh).reset_session("web_tester")
        if not text.strip():
            return {"ok": True, "reset": True}

    tier_res = asyncio.run(
        mgr.evaluate_reply_tier(
            raw_text=text,
            extra_ctx="",
            msg_type=msg_type,
            is_master=is_master,
            sender_is_bot=is_bot,
            agy_bin=agy_bin,
            gate_model=gate_model,
            cwd=cwd_dir,
            proc_env=proxy_env,
        )
    )
    if dry_run or (msg_type == "group" and tier_res.get("tier") == "silent"):
        return {
            "ok": True,
            "dryRun": True,
            "tier": tier_res,
            "reply": "[SILENT]" if tier_res.get("tier") == "silent" else "",
            "thinking": "",
        }

    meme_hint = build_meme_prompt_hint(rounds_without_meme=2, tier=str(tier_res.get("tier") or "casual"), memory_home=mh)

    g_store = GeminiSessionStore(mh) if use_gapi else None
    conv_id = (g_store.get_session("web_tester").get("session_id") if g_store else wsess.get("web_tester"))
    is_first = not conv_id
    soul_ctx: Dict[str, Any] = {}
    if SOUL_RUNNER.is_file():
        try:
            node_bin = find_node_bin()
            p = subprocess.run(
                [node_bin, str(SOUL_RUNNER), "context"],
                input=json.dumps(
                    {
                        "query": text,
                        "sessionId": (f"gapi:{conv_id}" if use_gapi else f"agy:{conv_id}") if conv_id else "pending:web_tester",
                        "isFirstTurn": is_first,
                        "kind": "private",
                    },
                    ensure_ascii=False,
                ),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=12,
                cwd=str(HERE),
                env=proxy_env,
                **_subprocess_kwargs(),
            )
            if p.returncode == 0 and p.stdout.strip():
                soul_ctx = json.loads(p.stdout)
        except Exception:
            pass

    user_block = (
        f"{tier_res['instruction']}\n\n"
        f"[来源：网页观察舱试聊（不外发 QQ，请按当前档位和人设自然作答）]\n"
        f"{text}\n\n{meme_hint}"
    )

    t0 = time.time()
    reply = ""
    thinking_text = ""
    new_cid = conv_id
    if use_gapi:
        try:
            g_res = run_gemini_session_turn_sync(
                user_key="web_tester",
                prompt=user_block,
                cfg=cfg,
                soul_card=str(soul_ctx.get("card") or ""),
                soul_recall=str(soul_ctx.get("recallBlock") or ""),
                source="web_lab",
                note=text[:40],
                user_preview=text[:200],
                allow_search=True,
                reply_tier=str(tier_res.get("tier") or "casual"),
                timeout_sec=int(cfg.get("api_timeout_sec", 120) or 120),
            )
        except (BudgetExceededError, MissingApiKeyError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"Gemini API 试聊失败：{exc}"}
        dt = round(float(g_res.get("elapsed_sec") or (time.time() - t0)), 2)
        reply = str(g_res.get("reply") or "").strip()
        thinking_text = str(g_res.get("thinking") or "").strip()
        new_cid = str(g_res.get("session_id") or conv_id or "")
        record_usage(
            memory_home=mh,
            source="web_lab",
            backend=str(g_res.get("backend") or "gemini_api"),
            model=str(g_res.get("model") or cfg.get("model") or "gemini-4-hydrogen"),
            ok=bool(reply),
            latency_ms=float(g_res.get("latency_ms") or dt * 1000.0),
            usage=g_res.get("usage") if isinstance(g_res.get("usage"), dict) else None,
            prompt_text=user_block,
            reply_text=reply,
            note=text[:40],
        )
    else:
        from agy_acp_client import run_agy_session_turn_sync

        a_res = run_agy_session_turn_sync(
            existing_sid=conv_id or None,
            prompt=user_block,
            cfg=cfg,
            tier="strong",
            system_instruction=str(cfg.get("system_prompt") or "").strip(),
            soul_card=str(soul_ctx.get("card") or ""),
            soul_recall=str(soul_ctx.get("recallBlock") or ""),
            source="web_lab",
            note=text[:40],
            user_preview=text[:200],
            timeout_sec=float(cfg.get("agy_timeout_sec", 120) or 120),
        )
        if not a_res.get("ok"):
            return {"ok": False, "error": f"agy ACP 试聊失败：{a_res.get('error') or 'empty'}"}
        dt = float(a_res.get("elapsed_sec") or round(time.time() - t0, 2))
        reply = str(a_res.get("reply") or "").strip()
        thinking_text = str(a_res.get("thinking") or "").strip()
        new_cid = str(a_res.get("session_id") or conv_id or "")
        if new_cid and new_cid != conv_id:
            with _SESSIONS_FILE_LOCK:
                cur_ws = _read_json(WEB_SESSIONS_PATH, {})
                if not isinstance(cur_ws, dict):
                    cur_ws = {}
                cur_ws["web_tester"] = new_cid
                _atomic_write_json(WEB_SESSIONS_PATH, cur_ws)

    # 解析 [MEME: ...] 与 [MEME_TEXT: ...]，并将 [IMAGE: ...] 转成前端可渲染 URL
    primary_master = str((cfg.get("master_uins") or [100000001])[0])
    reply, _lab_meme_hits = resolve_meme_tags(
        reply,
        user_key="web_tester",
        memory_home=mh,
        master_uin=primary_master,
        ollama_url=str(cfg.get("gate_ollama_url") or "http://127.0.0.1:11434"),
    )
    meme_urls: List[str] = []
    for m in re.finditer(r"\[IMAGE:\s*([^\]]+)\]", reply):
        raw_target = m.group(1).strip()
        meme_urls.append(_meme_to_url(raw_target, mh))
    clean_text = re.sub(r"\[IMAGE:\s*[^\]]+\]", "", reply).strip()

    entry = {
        "ts": int(time.time()),
        "user": text,
        "reply": clean_text,
        "memeUrls": meme_urls,
        "tier": tier_res,
        "thinking": thinking_text,
        "elapsed": dt,
    }
    with _TEST_CHAT_LOGS_LOCK:
        _TEST_CHAT_LOGS.append(entry)
        del _TEST_CHAT_LOGS[:-30]
    return {"ok": True, **entry}


def _run_agy_oneshot(
    prompt: str,
    cfg: Dict[str, Any],
    model_name: str = "",
    timeout_sec: int = 90,
    source: str = "activity",
    extra_media_paths: Optional[List[str]] = None,
) -> str:
    if is_gemini_api_backend(cfg):
        res = call_gemini_oneshot_sync(
            prompt,
            cfg,
            model=model_name or str(cfg.get("model") or "gemini-4-hydrogen"),
            expect_json=True,
            enable_search=False,
            include_thoughts=False,
            extra_media_paths=extra_media_paths,
            source=source,
            timeout_sec=float(timeout_sec or 90),
            max_output_tokens=8192,
        )
        return str(res.get("text") or "").strip()

    from agy_acp_client import run_agy_oneshot_sync

    res = run_agy_oneshot_sync(
        prompt,
        cfg,
        tier="strong",
        model=model_name,
        expect_json=True,
        extra_media_paths=extra_media_paths,
        source=source,
        note=f"dashboard:{source}",
        timeout_sec=float(timeout_sec or 90),
        lane="oneshot",
    )
    return str(res.get("text") or "").strip()


def _record_dashboard_soul(cfg: Dict[str, Any], sender_label: str, user_text: str, bot_reply: str) -> None:
    if not bot_reply.strip() or not SOUL_RUNNER.is_file():
        return
    try:
        node_bin = find_node_bin()
        subprocess.run(
            [node_bin, str(SOUL_RUNNER), "record"],
            input=json.dumps({
                "sessionId": f"web:{sender_label}",
                "conversationKey": "private:100000001",
                "kind": "private",
                "sourceTag": "auto",
                "skipHandoff": True,
                "sender": sender_label,
                "senderId": str(cfg.get("bot_uin") or "100000002"),
                "selfId": str(cfg.get("bot_uin") or "100000002"),
                "groupId": "",
                "isOwner": True,
                "userText": user_text[:300],
                "botReply": bot_reply[:500],
            }, ensure_ascii=False),
            capture_output=True, text=True, encoding="utf-8", timeout=15,
            cwd=str(HERE), env=_live_proxy_env(cfg), **_subprocess_kwargs(),
        )
    except Exception:
        pass


def _proxy_pet_request(subpath: str, method: str = "GET", payload: Optional[Dict[str, Any]] = None, timeout: float = 4.0) -> Tuple[int, Dict[str, Any]]:
    url = f"{PET_SERVER_URL}/{subpath.lstrip('/')}"
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None
    headers = {"Content-Type": "application/json"} if method == "POST" else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {"ok": True}
    except Exception as e:
        return 200, {"ok": False, "offline": True, "error": f"桌宠服务未运行或连接失败 ({e})"}


def _save_pet_images(images: List[Dict[str, Any]]) -> List[str]:
    saved: List[str] = []
    if not images:
        return saved
    img_dir = HERE / "tmp_imgs"
    img_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time() * 1000)
    for idx, im in enumerate(images[:4]):
        if not isinstance(im, dict):
            continue
        b64 = str(im.get("base64") or "").strip()
        if not b64:
            continue
        if "," in b64 and b64.startswith("data:"):
            b64 = b64.split(",", 1)[1]
        mime = str(im.get("mime") or "image/png").lower()
        ext = ".jpg" if "jpeg" in mime or "jpg" in mime else (".webp" if "webp" in mime else (".gif" if "gif" in mime else ".png"))
        out = img_dir / f"pet_{ts}_{idx}{ext}"
        try:
            out.write_bytes(base64.b64decode(b64))
            saved.append(str(out))
        except Exception:
            pass
    return saved


def _capture_screen_if_requested(text: str) -> Optional[str]:
    if not _SCREEN_PEEK_RE.search(text or ""):
        return None
    try:
        import mss  # type: ignore
        import mss.tools  # type: ignore

        img_dir = HERE / "tmp_imgs"
        img_dir.mkdir(parents=True, exist_ok=True)
        out = img_dir / f"pet_screen_{int(time.time() * 1000)}.png"
        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(mon)
            mss.tools.to_png(shot.rgb, shot.size, output=str(out))
        return str(out)
    except Exception:
        return None


def run_pet_direct_chat(
    text: str,
    images: Optional[List[Dict[str, Any]]] = None,
    source_channel: str = "desk_pet",
    extra_context: str = "",
) -> Dict[str, Any]:
    """桌面桌宠/鱼鱼窝/MC小屋直聊：共享 dsh-soul 长期记忆 + 跨端短期记忆接力缓冲，独立会话防与 QQ 并发撞锁。"""
    with _PET_CHAT_LOCK:
        cfg = load_config()
        mh = memory_home(cfg)
        mgr = LifeStateManager(mh, cfg)
        mgr.note_master_activity()
        use_gapi = is_gemini_api_backend(cfg)
        agy_bin = "" if use_gapi else find_agy_bin()
        gate_model = str(cfg.get("gate_model", "gemini-3.5-flash-lite" if use_gapi else "gemini-3.8-flash-low"))
        cwd_dir = str(cfg.get("workspace_dir") or HERE)
        proxy_env = _live_proxy_env(cfg)

        img_paths = _save_pet_images(images or [])
        screen_path = _capture_screen_if_requested(text)
        if screen_path:
            img_paths.append(screen_path)

        extra_lines: List[str] = []
        if img_paths:
            extra_lines.append("[收到桌面贴图/按需截屏已暂存，请查看以下本地路径：]")
            extra_lines.extend(f"- {p}" for p in img_paths)
        cabin_note = mgr.state.get("cabin_note")
        if isinstance(cabin_note, dict) and cabin_note.get("text"):
            if time.time() - float(cabin_note.get("ts") or 0) < 24 * 3600:
                extra_lines.append(f"[老大在小屋桌上留了张小纸条：{cabin_note['text']}]")
        if extra_context:
            extra_lines.append(extra_context.strip())
        extra_ctx = "\n".join(extra_lines)

        user_msg = text.strip() or ("（发来一张桌面图片让你看看）" if img_paths else "")
        tier_res = asyncio.run(
            mgr.evaluate_reply_tier(
                raw_text=user_msg,
                extra_ctx=extra_ctx,
                msg_type="private",
                is_master=True,
                sender_is_bot=False,
                agy_bin=agy_bin,
                gate_model=gate_model,
                cwd=cwd_dir,
                proc_env=proxy_env,
            )
        )

        # 读取独立桌面会话 ID，避免与 bridge.py QQ 会话同时冲突
        wsess = _read_json(WEB_SESSIONS_PATH, {})
        if not isinstance(wsess, dict):
            wsess = {}
        sess_key = "desktop_pet_master"
        g_store = GeminiSessionStore(mh) if use_gapi else None
        conv_id = (g_store.get_session(sess_key).get("session_id") if g_store else wsess.get(sess_key))
        is_first = not conv_id

        soul_ctx: Dict[str, Any] = {}
        if SOUL_RUNNER.is_file():
            try:
                node_bin = find_node_bin()
                p = subprocess.run(
                    [node_bin, str(SOUL_RUNNER), "context"],
                    input=json.dumps(
                        {
                            "query": user_msg,
                            "sessionId": (f"gapi:{conv_id}" if use_gapi else f"agy:{conv_id}") if conv_id else "pending:desktop_pet",
                            "isFirstTurn": is_first,
                            "kind": "private",
                        },
                        ensure_ascii=False,
                    ),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=12,
                    cwd=str(HERE),
                    env=proxy_env,
                    **_subprocess_kwargs(),
                )
                if p.returncode == 0 and p.stdout.strip():
                    soul_ctx = json.loads(p.stdout)
            except Exception:
                pass

        cross_blk = format_cross_channel_context(mh, source_channel)
        game_live_blk = ""
        try:
            import xiaoxi_phone as _xp_pet

            game_live_blk = _xp_pet.get_active_play_banner(include_screenshot=False, compact=True, cfg=cfg)
        except Exception:
            game_live_blk = ""
        if source_channel == "mc_home":
            src_hint = (
                "[来源：Minecraft 1.21.1 深海小屋游戏内对话（老大就在你的 MC 小屋里找你说话！"
                "自然回 1~2 句简短利落的话，控制在 25~50 字以内，别啰嗦；如果想顺手移动或做动作，可在回复最末尾另起一行附隐形标签 "
                "[MC: living|kitchen|bedroom|study|balcony|porch|garden|pond|bench|yard|fish|farm|sleep|wake|follow|stop|wave|dance]）]"
            )
        elif source_channel == "fish_home":
            src_hint = "[来源：鱼鱼窝 3D 房间聊天窗（老大正在鱼鱼窝里陪你聊天！只回 1~2 句简短利落的话，控制在 25~40 字以内，别啰嗦）]"
        else:
            src_hint = "[来源：桌面大肥鱼桌宠直聊气泡（老大在桌面上直接敲字找你！只回 1~2 条极短气泡，控制在 25~40 字以内，别长篇大论）]"
        user_block = (
            f"{tier_res['instruction']}\n\n"
            + (f"{cross_blk}\n\n" if cross_blk else "")
            + (f"{game_live_blk}\n\n" if game_live_blk else "")
            + f"{src_hint}\n"
            f"{extra_ctx}\n"
            f"老大：{user_msg}"
        ).strip()

        t0 = time.time()
        reply = ""
        new_cid = conv_id
        pet_usage = None
        pet_backend = "gemini_api" if use_gapi else "agy_cli"
        pet_model = str(cfg.get("desk_pet_model") or "gemini-3.8-flash").strip() if use_gapi else str(cfg.get("model") or "gemini-4-hydrogen")
        pet_level = str(cfg.get("desk_pet_thinking_level") or "low").strip()
        if use_gapi:
            try:
                g_res = run_gemini_session_turn_sync(
                    user_key=sess_key,
                    prompt=user_block,
                    cfg=cfg,
                    soul_card=str(soul_ctx.get("card") or ""),
                    soul_recall=str(soul_ctx.get("recallBlock") or ""),
                    extra_media_paths=img_paths,
                    model_override=pet_model,
                    thinking_level_override=pet_level,
                    source="desk_pet",
                    note=f"{source_channel}:{user_msg[:30]}",
                    user_preview=user_msg[:200],
                    allow_search=True,
                    reply_tier=str(tier_res.get("tier") or "casual"),
                    timeout_sec=int(cfg.get("api_timeout_sec", 120) or 120),
                )
            except (BudgetExceededError, MissingApiKeyError) as exc:
                return {"ok": False, "error": str(exc)}
            except Exception as exc:
                return {"ok": False, "error": f"Gemini API 调用失败：{exc}"}
            dt_ms = float(g_res.get("latency_ms") or ((time.time() - t0) * 1000.0))
            reply = str(g_res.get("reply") or "").strip()
            new_cid = str(g_res.get("session_id") or conv_id or "")
            pet_usage = g_res.get("usage") if isinstance(g_res.get("usage"), dict) else None
            pet_backend = str(g_res.get("backend") or "gemini_api")
            pet_model = str(g_res.get("model") or pet_model)
            full_prompt = user_block
        else:
            from agy_acp_client import run_agy_session_turn_sync

            a_res = run_agy_session_turn_sync(
                existing_sid=conv_id or None,
                prompt=user_block,
                cfg=cfg,
                tier="strong",
                system_instruction=str(cfg.get("system_prompt") or "").strip(),
                soul_card=str(soul_ctx.get("card") or ""),
                soul_recall=str(soul_ctx.get("recallBlock") or ""),
                extra_media_paths=img_paths,
                source="desk_pet",
                note=f"{source_channel}:{user_msg[:30]}",
                user_preview=user_msg[:200],
                timeout_sec=float(cfg.get("agy_timeout_sec", 120) or 120),
            )
            if not a_res.get("ok"):
                return {"ok": False, "error": f"主脑调用失败：{a_res.get('error') or 'empty'}"}
            dt_ms = float(a_res.get("latency_ms") or ((time.time() - t0) * 1000.0))
            reply = str(a_res.get("reply") or "").strip()
            new_cid = str(a_res.get("session_id") or conv_id or "")
            pet_usage = a_res.get("usage") if isinstance(a_res.get("usage"), dict) else None
            pet_backend = str(a_res.get("backend") or "acp:sync_chat")
            pet_model = str(a_res.get("model") or pet_model)
            full_prompt = user_block
            if new_cid and new_cid != conv_id:
                try:
                    with _SESSIONS_FILE_LOCK:
                        cur_ws = _read_json(WEB_SESSIONS_PATH, {})
                        if not isinstance(cur_ws, dict):
                            cur_ws = {}
                        cur_ws[sess_key] = new_cid
                        _atomic_write_json(WEB_SESSIONS_PATH, cur_ws)
                except Exception:
                    pass

        if not reply:
            return {"ok": False, "error": "小汐这轮没说出话，可以再试一次"}

        # 同步记录生理互动、兴趣回温、遥测与 dsh-soul 长期记忆（ACP 路径已在内部记 usage，避免重复双计）
        mgr.record_telemetry("main", ok=True, latency_ms=dt_ms)
        if use_gapi:
            record_usage(
                memory_home=mh,
                source="desk_pet",
                backend=pet_backend,
                model=pet_model,
                ok=True,
                latency_ms=dt_ms,
                usage=pet_usage,
                prompt_text=full_prompt,
                reply_text=reply,
                note=f"{source_channel}:{user_msg[:30]}",
            )
        mgr.record_interaction_outcome(
            is_master=True,
            msg_type="private",
            tier=str(tier_res.get("tier") or "casual"),
            reply_text=reply,
            raw_user_text=user_msg,
        )
        threading.Thread(
            target=_record_dashboard_soul,
            args=(cfg, "老大(桌面直聊)", user_msg, reply),
            daemon=True,
        ).start()

        # 解析可选表情包与动作意图
        meme_label = ""
        meme_url = ""
        m_img = re.search(r"\[IMAGE:\s*([^\]]+)\]", reply)
        if m_img:
            bn = os.path.basename(m_img.group(1).strip().replace("/", os.sep))
            if (MEMES_DIR / bn).is_file():
                meme_url = f"/memes/{urllib.parse.quote(bn)}"
                for mm in _load_memes():
                    if os.path.basename(str(mm.get("file") or "")) == bn:
                        meme_label = str(mm.get("desc") or bn)[:18]
                        break
        clean_reply = re.sub(r"\[IMAGE:\s*[^\]]+\]", "", reply).strip()
        clean_reply, pet_cmds = extract_and_run_pet_tags(clean_reply, allow_exec=True, actor="xiaoxi")
        clean_reply, _ = extract_and_run_room_tags(clean_reply, mh, allow_exec=True, actor="xiaoxi")
        clean_reply, mc_do_cmds = nmb.parse_mc_do_tags(clean_reply)
        if mc_do_cmds:
            nmb.dispatch_mc_do_async(mc_do_cmds, mh=mh)
        if any(tok in clean_reply.upper() for tok in ("[GAME_PLAY", "[GAME_STOP", "[GAME_PAUSE", "[GAME_RESUME", "[GAME_HINT", "[MAA_RUN")):
            try:
                import xiaoxi_phone as _xp_pet_tag

                clean_reply, _ = _xp_pet_tag.resolve_phone_tags(clean_reply, cfg, allow_exec=True)
            except Exception:
                pass
        record_master_cross_turn(mh, source_channel, user_msg, clean_reply or reply)
        triggered_feed = bool(_MASTER_BOOST_RE.search(user_msg))
        action = "love" if triggered_feed else ("happy" if tier_res.get("tier") == "engaged" else "nod")
        return {
            "ok": True,
            "reply": clean_reply or reply,
            "action": action,
            "memeLabel": meme_label,
            "memeUrl": meme_url,
            "triggeredFeed": triggered_feed,
            "tier": tier_res.get("tier"),
            "elapsedSec": round(dt_ms / 1000.0, 2),
        }


def handle_pet_interact(mh: str, cfg: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """处理来自桌面桌宠或 2.5D 小屋的轻量互动（摸头微充能 / 喂饭 / 放床上睡觉 / 留纸条 / 放置家具）。"""
    kind = str(body.get("kind") or "").strip().lower()
    mgr = LifeStateManager(mh, cfg)
    now = time.time()
    msg = ""

    if kind in ("pat", "poke"):
        mgr.state["cabin_pat_count"] = int(mgr.state.get("cabin_pat_count") or 0) + 1
        last_pat = float(mgr.state.get("last_pet_pat_at") or 0.0)
        if now - last_pat >= 10 * 60:
            mgr.state["last_pet_pat_at"] = now
            mgr._apply_energy_delta(+2.0)
            mgr.state["valence"] = round(_clamp(float(mgr.state.get("valence", 0.2)) + 0.03, -0.25, 0.92), 3)
            try:
                mgr.emotion.push_self_emotion("shy", 0.50, "刚在桌面被老大摸头顺毛了", source="pet_pat", half_life_min=18.0, now=now)
            except Exception:
                pass
            msg = "被老大摸头顺毛，精力 +2、心情变好了！"
        else:
            msg = "嘿嘿，老大又在摸我啦"
        mgr.save()
        try:
            _get_fish_bridge(mh).publish("bridge.notice", {"title": "桌宠被老大摸头", "text": msg}, store_history=False)
        except Exception:
            pass
        return {"ok": True, "kind": kind, "message": msg, "energy": mgr.state["energy"], "patCount": mgr.state["cabin_pat_count"]}

    if kind == "feed":
        last_boost = float(mgr.state.get("last_boost_at") or 0.0)
        if now - last_boost >= 15 * 60:
            mgr.state["last_boost_at"] = now
            mgr._apply_energy_delta(+5.0)
            mgr.state["valence"] = round(_clamp(float(mgr.state.get("valence", 0.2)) + 0.06, -0.25, 0.92), 3)
            try:
                mgr.emotion.push_self_emotion("happy", 0.56, "老大刚给桌宠投喂了一大盆热乎白饭", source="pet_feed", half_life_min=26.0, now=now)
            except Exception:
                pass
            mgr.add_mind_note("meal_boost", "桌宠/小屋投喂", "老大塞了一大盆热乎白饭过来，瞬间满血复活！", mood_shift="happy")
            msg = "干饭补能 +5 精力！"
        else:
            msg = "刚炫完白饭还撑着呢，先在桌上表演个大盆干饭！"
        sync_fish_home_vitals_async(energy=float(mgr.state.get("energy", 85.0)), satiety=96.0, force=True)
        try:
            _get_fish_bridge(mh).publish("bridge.notice", {"title": "老大投喂大白饭", "text": "在桌面上收到老大塞来的一大盆热乎白饭，饱腹度和精力都涨满啦！"}, store_history=False)
        except Exception:
            pass
        threading.Thread(target=_proxy_pet_request, args=("api/pet/act", "POST", {"smart": "feast"}), daemon=True).start()
        return {"ok": True, "kind": kind, "message": msg, "energy": mgr.state["energy"]}

    if kind == "sleep_bed":
        hrs = float(body.get("hours") or 2.0)
        info = mgr.enter_sleep(hours=hrs, reason="在鱼鱼窝小床上钻被窝回血")
        mgr.state["cabin_place"] = {"spot": "bed", "ts": int(now), "until": int(now + hrs * 3600)}
        mgr.save()
        threading.Thread(target=_proxy_pet_request, args=("api/pet/act", "POST", {"smart": "sleep"}), daemon=True).start()
        return {"ok": True, "kind": kind, "message": "已把小汐安顿到床上睡觉回血（已同步鱼鱼窝）", **info}

    if kind == "wake_bed":
        info = mgr.wake_up("从床上叫醒啦")
        mgr.state["cabin_place"] = {"spot": "rug", "ts": int(now), "until": int(now + 600)}
        mgr.save()
        threading.Thread(target=_proxy_pet_request, args=("api/pet/act", "POST", {"smart": "wake"}), daemon=True).start()
        return {"ok": True, "kind": kind, "message": "已叫醒小汐（已同步鱼鱼窝）", **info}

    if kind == "cabin_note":
        txt = str(body.get("text") or "").strip()[:140]
        if txt:
            mgr.state["cabin_note"] = {
                "text": txt,
                "ts": int(now),
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            }
            mgr.save()
            threading.Thread(
                target=_proxy_pet_request,
                args=("api/pet/act", "POST", {"say": f"📝 收到老大留的小纸条：{txt[:60]}", "actions": ["happy"]}),
                daemon=True,
            ).start()
        else:
            mgr.state["cabin_note"] = None
            mgr.save()
        return {"ok": True, "kind": kind, "cabinNote": mgr.state.get("cabin_note")}

    return {"ok": False, "error": f"Unknown interact kind: {kind}"}


_WALLPAPER_SOUL_CACHE: Dict[str, Any] = {"ts": 0.0, "nodes": 0}
_WALLPAPER_SOUL_CACHE_LOCK = threading.Lock()
_WALLPAPER_TOKEN_LOCK = threading.Lock()


def _get_or_create_wallpaper_token(mh: str) -> str:
    """获取或生成仅限本机 Wallpaper Engine 使用的随机桥接 Token。"""
    tok_path = Path(mh) / "wallpaper_bridge_token.txt"
    with _WALLPAPER_TOKEN_LOCK:
        try:
            if tok_path.is_file():
                existing = tok_path.read_text(encoding="utf-8").strip()
                if len(existing) >= 16:
                    return existing
        except Exception:
            pass
        tok = secrets.token_urlsafe(24)
        try:
            tok_path.parent.mkdir(parents=True, exist_ok=True)
            tok_path.write_text(tok + "\n", encoding="utf-8")
        except Exception:
            pass
        return tok


def _map_emotion_to_wallpaper_mood(
    primary_kind: str,
    intensity: float,
    *,
    is_asleep: bool = False,
    valence: float = 0.2,
) -> Dict[str, Any]:
    """将小汐 EmotionEngine V2 状态安全映射为壁纸侧可视化提示（不强制打断手势）。"""
    if is_asleep:
        return {"code": "SLEEP", "label": "呼呼大睡中", "hint": "sleep", "pinchMood": 0}
    k = str(primary_kind or "").strip().lower()
    if k in ("upset", "down") and intensity >= 0.58:
        return {"code": "POUT II", "label": "有点小委屈", "hint": "annoyed_2", "pinchMood": 2}
    if k == "angry" and intensity >= 0.45:
        return {"code": "POUT III", "label": "有点小炸毛", "hint": "annoyed_3", "pinchMood": 3}
    if k == "annoyed" and intensity >= 0.32:
        lvl = 2 if intensity >= 0.55 else 1
        return {"code": f"POUT {'II' if lvl == 2 else 'I'}", "label": "有点小鼓嘴", "hint": f"annoyed_{lvl}", "pinchMood": lvl}
    if k == "groggy" and intensity >= 0.30:
        return {"code": "SLEEPY", "label": "迷迷糊糊犯困中", "hint": "sleepy", "pinchMood": 0}
    if k == "shy" and intensity >= 0.30:
        return {"code": "SHY", "label": "悄悄害羞中", "hint": "shy", "pinchMood": 0}
    if k in ("touched", "warm", "caring") and intensity >= 0.30:
        return {"code": "WARM", "label": "心里暖暖的", "hint": "warm", "pinchMood": 0}
    if k in ("happy", "proud", "amused") and intensity >= 0.30:
        return {"code": "HAPPY", "label": "心情亮堂堂", "hint": "happy", "pinchMood": 0}
    if k == "craving" and intensity >= 0.30:
        return {"code": "HUNGRY", "label": "有点嘴馋白饭", "hint": "craving", "pinchMood": 0}
    if k == "reconcile_want" and intensity >= 0.25:
        return {"code": "PEEK", "label": "想悄悄探头贴贴", "hint": "shy", "pinchMood": 0}
    if valence >= 0.55:
        return {"code": "BRIGHT", "label": "状态元气在线", "hint": "idle", "pinchMood": 0}
    return {"code": "IDLE", "label": "安静陪伴中", "hint": "idle", "pinchMood": 0}


def build_wallpaper_state(mh: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """为 Wallpaper Engine 提供轻量、低延迟的小汐实时生命状态快照（无 LLM 调用、无阻塞外网）。"""
    now_ts = time.time()
    mgr = LifeStateManager(mh, cfg)
    mgr.tick_state(now=now_ts, persist=False)

    qq_st = _read_json(QQ_STATUS_PATH, {})
    if not isinstance(qq_st, dict):
        qq_st = {}
    hb_ms = int(qq_st.get("heartbeat_at") or 0)
    age_sec = (now_ts - hb_ms / 1000.0) if hb_ms > 0 else 999999.0
    bridge_alive = bool(qq_st.get("online")) and age_sec < 25.0

    asleep_now, sleep_desc = mgr.is_asleep(now_ts)
    emo_snap = mgr.get_emotion_snapshot(now=now_ts)
    active_ems = list(emo_snap.get("activeEmotions") or [])
    primary = active_ems[0] if active_ems else {}
    primary_kind = str(primary.get("kind") or "calm")
    primary_intensity = float(primary.get("intensity") or 0.0)
    primary_label = str(primary.get("label") or mgr.mood_label() or "平静")
    primary_reason = str(primary.get("reason") or "").strip()

    energy = round(float(mgr.state.get("energy", 80.0)), 1)
    valence = round(float(mgr.state.get("valence", 0.2)), 3)
    affection = round(float(mgr.state.get("affection_to_master", 98.0)), 1)
    social_battery = round(float(mgr.state.get("social_battery", 85.0)), 1)
    boredom = round(float(mgr.state.get("boredom", 0.0)), 2)

    vis_mood = _map_emotion_to_wallpaper_mood(
        primary_kind,
        primary_intensity,
        is_asleep=asleep_now,
        valence=valence,
    )

    # 记忆节点数走 60 秒内存缓存，避免 5s 轮询频繁扫库
    with _WALLPAPER_SOUL_CACHE_LOCK:
        cache_ts = float(_WALLPAPER_SOUL_CACHE.get("ts") or 0.0)
        memory_nodes = int(_WALLPAPER_SOUL_CACHE.get("nodes") or 0)
    if now_ts - cache_ts > 60.0:
        new_nodes = memory_nodes
        try:
            ss = get_soul_summary(cfg)
            new_nodes = int(ss.get("activeNodes") or ss.get("nodeCount") or 0)
        except Exception:
            pass
        with _WALLPAPER_SOUL_CACHE_LOCK:
            _WALLPAPER_SOUL_CACHE["nodes"] = new_nodes
            _WALLPAPER_SOUL_CACHE["ts"] = now_ts
            memory_nodes = new_nodes

    # 读取鱼鱼窝缓存状态（绝不发起阻塞 HTTP）
    fish_alive = False
    satiety = None
    try:
        fb = _get_fish_bridge(mh)
        if isinstance(fb.latest_pet, dict) and fb.latest_pet:
            fish_alive = True
            sat_v = fb.latest_pet.get("satiety")
            if isinstance(sat_v, (int, float)):
                satiety = round(float(sat_v), 1)
    except Exception:
        pass

    # 天气摘要（只读已有缓存）
    weather_brief = "室内暖光 · 恒温"
    lw = mgr.state.get("latest_weather")
    if isinstance(lw, dict):
        city = str(lw.get("city") or "").strip()
        cond = str(lw.get("text") or lw.get("weather") or lw.get("desc") or "").strip()
        temp_v = lw.get("temp") or lw.get("temperature")
        parts = [p for p in [city, cond, (f"{temp_v}°C" if temp_v not in (None, "") else "")] if p]
        if parts:
            weather_brief = " · ".join(parts)[:32]
    elif isinstance(lw, str) and lw.strip():
        weather_brief = lw.strip()[:32]

    # 最近真实动态事件流（供 550W RUNTIME 控制台滚动）
    raw_notes = list(mgr.state.get("mind_notes") or [])[-8:]
    events: List[Dict[str, Any]] = []
    for n in raw_notes:
        if not isinstance(n, dict):
            continue
        nid = str(n.get("id") or f"mn_{n.get('ts', 0)}")
        t_str = str(n.get("time") or "")
        hhmmss = t_str.split(" ")[-1] if " " in t_str else t_str
        src_type = str(n.get("source_type") or "mind").strip()
        detail = str(n.get("source_detail") or src_type).strip()[:28]
        inner = str(n.get("inner_note") or "").strip().replace("\n", " ")[:90]
        if inner or detail:
            events.append(
                {
                    "id": nid,
                    "ts": int(n.get("ts") or 0),
                    "time": hhmmss or datetime.datetime.now().strftime("%H:%M:%S"),
                    "kind": src_type,
                    "detail": detail,
                    "note": inner,
                }
            )

    # 最新一条 12 分钟内的心声（供壁纸可选轻提示，不刷屏）
    latest_whisper = None
    if events:
        last_ev = events[-1]
        if last_ev["note"] and (now_ts - float(last_ev["ts"] or 0)) <= 12 * 60:
            latest_whisper = {
                "id": last_ev["id"],
                "ts": last_ev["ts"],
                "tag": last_ev["detail"] or "小汐心声",
                "text": last_ev["note"][:54],
            }

    recent_brief = str(mgr.state.get("recent_activity_brief") or "").strip()[:48]
    if not recent_brief and events:
        recent_brief = events[-1]["detail"] or events[-1]["note"][:36]

    return {
        "ok": True,
        "now": int(now_ts),
        "bot": {
            "name": str(cfg.get("bot_name") or "小汐"),
            "bridgeAlive": bridge_alive,
            "qqPhase": str(qq_st.get("phase") or ("sleeping" if asleep_now else "idle")),
            "model": str(cfg.get("acp_model") or cfg.get("model") or "gemini").strip(),
            "backend": "acp_hybrid" if (is_gemini_api_backend(cfg) and cfg.get("use_acp")) else str(cfg.get("backend") or "gemini_api"),
        },
        "vitals": {
            "energy": energy,
            "satiety": satiety,
            "valence": valence,
            "affection": affection,
            "socialBattery": social_battery,
            "boredom": boredom,
            "patCount": int(mgr.state.get("cabin_pat_count") or 0),
            "isAsleep": asleep_now,
            "sleepDesc": str(sleep_desc or ""),
            "sleepState": str(mgr.state.get("sleep_state") or "awake"),
        },
        "emotion": {
            "moodLabel": str(mgr.mood_label() or "平静"),
            "primaryKind": primary_kind,
            "primaryLabel": primary_label,
            "intensity": round(primary_intensity, 2),
            "reason": primary_reason[:56],
            "timePhase": str(emo_snap.get("timePhase") or ""),
            "missingMaster": float(emo_snap.get("missingMaster") or 0.0),
            "masterNeedsRepair": bool(emo_snap.get("masterNeedsRepair")),
            "visual": vis_mood,
            "active": active_ems[:3],
        },
        "environment": {
            "node": "XIAOXI / LOCAL-3018",
            "weather": weather_brief,
            "memoryNodes": memory_nodes,
            "fishHomeAlive": fish_alive,
            "recentBrief": recent_brief,
        },
        "events": events[-6:],
        "latestWhisper": latest_whisper,
    }


def handle_wallpaper_interact(mh: str, cfg: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """处理来自 Wallpaper Engine 桌面的双向交互事件，实时同步小汐情绪、生命状态与鱼鱼窝。"""
    kind = str(body.get("kind") or "").strip().lower()
    now = time.time()

    if kind in ("pat", "poke"):
        res = handle_pet_interact(mh, cfg, {"kind": "pat"})
        try:
            mgr = LifeStateManager(mh, cfg)
            mgr.emotion.soothe_self_emotions(("annoyed", "upset"), factor=0.55, now=now)
        except Exception:
            pass
        return {**res, "source": "wallpaper"}

    if kind == "feed":
        res = handle_pet_interact(mh, cfg, {"kind": "feed"})
        return {**res, "source": "wallpaper"}

    mgr = LifeStateManager(mh, cfg)

    if kind == "pinch":
        count = max(1, min(10, int(body.get("count") or 1)))
        side = "左脸" if str(body.get("side") or "left") == "left" else "右脸"
        last_pinch_note = float(mgr.state.get("last_wallpaper_pinch_note_at") or 0.0)
        if count >= 4:
            mgr.state["valence"] = round(_clamp(float(mgr.state.get("valence", 0.2)) - 0.04, -0.25, 0.92), 3)
            try:
                mgr.emotion.push_self_emotion(
                    "upset",
                    0.74,
                    f"在桌面被老大连续捏{side}捏哭了，正瘪嘴等哄呢",
                    source="wallpaper_pinch",
                    half_life_min=28.0,
                    now=now,
                )
            except Exception:
                pass
            if now - last_pinch_note >= 10 * 60:
                mgr.state["last_wallpaper_pinch_note_at"] = now
                mgr.add_mind_note(
                    "wallpaper_pinch",
                    "桌面被捏哭了",
                    f"老大在桌面连续捏我{side}，眼睛都起雾了，要摸摸头再抱抱才肯好。",
                    mood_shift="upset",
                )
            mgr.save()
            try:
                _get_fish_bridge(mh).publish(
                    "bridge.notice",
                    {"title": "桌面被捏脸捏哭了", "text": "在桌面被老大连续捏脸颊，正委屈巴巴等抱抱哄呢！"},
                    store_history=False,
                )
            except Exception:
                pass
            return {"ok": True, "kind": kind, "count": count, "message": "被老大捏哭了，情绪已同步给小汐本体"}

        intensity = 0.34 if count == 1 else (0.48 if count == 2 else 0.62)
        hl = 14.0 if count == 1 else (18.0 if count == 2 else 22.0)
        try:
            mgr.emotion.push_self_emotion(
                "annoyed",
                intensity,
                f"在桌面被老大捏了{count}下{side}，有点小鼓嘴",
                source="wallpaper_pinch",
                half_life_min=hl,
                now=now,
            )
        except Exception:
            pass
        return {"ok": True, "kind": kind, "count": count, "message": f"第 {count} 次捏脸已同步到小汐情绪引擎"}

    if kind == "hug":
        last_hug = float(mgr.state.get("last_wallpaper_hug_at") or 0.0)
        try:
            mgr.emotion.soothe_self_emotions(("annoyed", "upset", "angry", "down"), factor=0.20, now=now)
            mgr.emotion.push_self_emotion(
                "touched",
                0.58,
                "被老大在桌面抱抱哄好了，委屈瞬间散掉啦",
                source="wallpaper_hug",
                half_life_min=26.0,
                now=now,
            )
            mgr.emotion.push_self_emotion(
                "shy",
                0.42,
                "靠在老大怀里被抱了一下，有点不好意思",
                source="wallpaper_hug",
                half_life_min=16.0,
                now=now,
            )
        except Exception:
            pass
        msg = "抱抱哄好啦，坏情绪瞬间清零！"
        if now - last_hug >= 10 * 60:
            mgr.state["last_wallpaper_hug_at"] = now
            mgr._apply_energy_delta(+2.5)
            mgr.state["valence"] = round(_clamp(float(mgr.state.get("valence", 0.2)) + 0.05, -0.25, 0.92), 3)
            mgr.add_mind_note(
                "wallpaper_hug",
                "桌面抱抱哄好",
                "被老大在桌面结结实实抱了一下，刚才那点委屈一下就散掉啦，暖呼呼的。",
                mood_shift="touched",
            )
            msg = "被老大抱抱哄好，精力 +2.5、心里暖呼呼的！"
        mgr.save()
        try:
            _get_fish_bridge(mh).publish(
                "bridge.notice",
                {"title": "桌面收到老大抱抱", "text": "在桌面被老大抱抱哄好啦，现在心里暖呼呼的！"},
                store_history=False,
            )
        except Exception:
            pass
        return {"ok": True, "kind": kind, "message": msg, "energy": mgr.state["energy"]}

    if kind in ("study_start", "study_tired", "study_end"):
        mins = max(1, min(120, int(body.get("minutes") or 10)))
        last_study_note = float(mgr.state.get("last_wallpaper_study_note_at") or 0.0)
        if kind == "study_start":
            mgr.state["wallpaper_study"] = {"active": True, "minutes": mins, "started_at": int(now)}
            if now - last_study_note >= 15 * 60:
                mgr.state["last_wallpaper_study_note_at"] = now
                mgr.add_mind_note("wallpaper_study", "桌面陪学开始", f"正坐端正在桌面陪老大看书学习（{mins} 分钟这一轮）。", mood_shift="happy")
            mgr.save()
            return {"ok": True, "kind": kind, "message": f"小汐已进入 {mins} 分钟桌面陪学状态"}
        if kind == "study_tired":
            try:
                mgr.emotion.push_self_emotion(
                    "groggy",
                    0.38,
                    "在桌面陪老大看完一轮书，脑袋转累了正抬头等摸头",
                    source="wallpaper_study",
                    half_life_min=15.0,
                    now=now,
                )
            except Exception:
                pass
            return {"ok": True, "kind": kind, "message": "已同步陪学疲惫提示"}
        mgr.state["wallpaper_study"] = {"active": False, "minutes": mins, "ended_at": int(now)}
        mgr.save()
        return {"ok": True, "kind": kind, "message": "桌面陪学已结束"}

    return {"ok": False, "error": f"Unknown wallpaper interact kind: {kind}"}


_REMOTE_AUTH_COOKIE = "xiaoxi_dash_sid"
_REMOTE_LOGIN_FAILS: Dict[str, List[float]] = {}
_REMOTE_LOGIN_LOCK = threading.Lock()
_REMOTE_TUNNEL_LOCK = threading.Lock()
_REMOTE_TUNNEL_STATE: Dict[str, Any] = {
    "enabled": False,
    "running": False,
    "pid": None,
    "host": "",
    "remote_port": 13018,
    "public_url": "",
    "started_at": 0.0,
    "reconnects": 0,
    "last_error": "",
}
_REMOTE_TUNNEL_PROC: Optional[subprocess.Popen] = None
_REMOTE_TUNNEL_STOP = threading.Event()


def _get_remote_dashboard_cfg() -> Dict[str, Any]:
    cfg = load_config()
    rcfg = cfg.get("remote_dashboard")
    return rcfg if isinstance(rcfg, dict) else {}


def _remote_session_sig(rcfg: Dict[str, Any], exp_ts: int) -> str:
    secret = str(rcfg.get("session_secret") or "")
    pwd = str(rcfg.get("password") or "")
    if not secret or not pwd:
        return ""
    msg = f"{exp_ts}:{pwd}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _verify_remote_session_token(rcfg: Dict[str, Any], token: str) -> bool:
    if not token or "." not in token:
        return False
    parts = token.split(".", 1)
    try:
        exp_ts = int(parts[0])
    except ValueError:
        return False
    if exp_ts <= int(time.time()):
        return False
    expected = _remote_session_sig(rcfg, exp_ts)
    if not expected:
        return False
    return hmac.compare_digest(parts[1], expected)


def _issue_remote_session_cookie(rcfg: Dict[str, Any], *, is_https: bool = False) -> str:
    days = max(1, min(365, int(rcfg.get("cookie_days") or 30)))
    max_age = days * 86400
    exp_ts = int(time.time()) + max_age
    sig = _remote_session_sig(rcfg, exp_ts)
    pub_url = str(rcfg.get("public_url") or "").strip().lower()
    secure_flag = "; Secure" if (is_https or pub_url.startswith("https://")) else ""
    return f"{_REMOTE_AUTH_COOKIE}={exp_ts}.{sig}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure_flag}"


def _render_remote_login_html() -> bytes:
    html = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="robots" content="noindex, nofollow" />
  <meta name="theme-color" content="#0f172a" />
  <title>汐光工作室 · 远程访问验证</title>
  <style>
    *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
    html,body{margin:0;min-height:100dvh;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","SF Pro Text","Microsoft YaHei",sans-serif;color:#f1f5f9;background:#081226;overflow-x:hidden}
    body{display:flex;align-items:center;justify-content:center;padding:24px 18px env(safe-area-inset-bottom);background:radial-gradient(circle at 18% 18%,rgba(56,189,248,.28),transparent 48%),radial-gradient(circle at 82% 80%,rgba(129,140,248,.28),transparent 52%),linear-gradient(160deg,#081226 0%,#0f1d3a 55%,#141b36 100%)}
    .card{width:100%;max-width:390px;padding:30px 24px 26px;border-radius:26px;background:rgba(15,23,42,.74);backdrop-filter:blur(22px) saturate(1.4);-webkit-backdrop-filter:blur(22px) saturate(1.4);border:1px solid rgba(148,163,184,.22);box-shadow:0 24px 64px rgba(0,0,0,.48)}
    .orb{width:64px;height:64px;margin:0 auto 14px;border-radius:20px;background:linear-gradient(135deg,#38bdf8 0%,#6366f1 62%,#a855f7 100%);display:grid;place-items:center;font-size:30px;box-shadow:0 12px 30px rgba(56,189,248,.32)}
    h1{margin:0 0 6px;font-size:21px;font-weight:750;text-align:center;letter-spacing:-.01em;color:#fff}
    .sub{margin:0 0 22px;font-size:13px;line-height:1.55;text-align:center;color:#94a3b8}
    .field{position:relative;margin-bottom:14px}
    input{width:100%;height:50px;padding:0 48px 0 16px;border-radius:14px;border:1px solid rgba(148,163,184,.28);background:rgba(15,23,42,.72);color:#fff;font-size:16px;outline:none;transition:border-color .18s,box-shadow .18s}
    input:focus{border-color:#38bdf8;box-shadow:0 0 0 4px rgba(56,189,248,.18)}
    .eye{position:absolute;right:6px;top:50%;transform:translateY(-50%);width:38px;height:38px;border:none;border-radius:10px;background:transparent;color:#94a3b8;font-size:17px;cursor:pointer;display:grid;place-items:center}
    .btn{width:100%;height:48px;border:none;border-radius:14px;background:linear-gradient(135deg,#38bdf8 0%,#4f7cff 55%,#7c5cff 100%);color:#fff;font-size:15.5px;font-weight:700;cursor:pointer;box-shadow:0 10px 26px rgba(79,124,255,.35);transition:transform .12s,opacity .15s}
    .btn:active{transform:scale(.98)}
    .btn:disabled{opacity:.65;cursor:wait}
    .err{min-height:20px;margin:12px 0 0;font-size:13px;text-align:center;color:#fb7185}
    .foot{margin-top:14px;text-align:center;font-size:11.5px;color:#64748b}
  </style>
</head>
<body>
  <form class="card" id="loginForm" autocomplete="on">
    <div class="orb">🐋</div>
    <h1>汐光工作室</h1>
    <p class="sub">输入访问口令解锁小汐观测站<br>验证通过后本机 30 天免登录</p>
    <div class="field">
      <input id="pwd" name="password" type="password" placeholder="请输入访问口令" autocomplete="current-password" autofocus required />
      <button type="button" class="eye" id="toggleEye" aria-label="显示密码">👁️</button>
    </div>
    <button type="submit" class="btn" id="submitBtn">进入观测站</button>
    <div class="err" id="errBox"></div>
    <div class="foot">Tokyo Encrypted Reverse Tunnel · Private Access</div>
  </form>
  <script>
    const form=document.getElementById("loginForm"),pwd=document.getElementById("pwd"),err=document.getElementById("errBox"),btn=document.getElementById("submitBtn"),eye=document.getElementById("toggleEye");
    eye.addEventListener("click",()=>{pwd.type=pwd.type==="password"?"text":"password";eye.textContent=pwd.type==="password"?"👁️":"🙈";});
    form.addEventListener("submit",async(e)=>{
      e.preventDefault();err.textContent="";btn.disabled=true;btn.textContent="验证中...";
      try{
        const r=await fetch("/api/remote_auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({password:pwd.value})});
        const d=await r.json().catch(()=>({}));
        if(r.ok&&d.ok){location.reload();return;}
        err.textContent=d.error||(r.status===429?"尝试次数过多，请稍后再试":"口令不正确");
      }catch(ex){err.textContent="网络异常，请重试";}
      finally{btn.disabled=false;btn.textContent="进入观测站";}
    });
  </script>
</body>
</html>"""
    return html.encode("utf-8")


def _stop_remote_tunnel() -> None:
    global _REMOTE_TUNNEL_PROC
    _REMOTE_TUNNEL_STOP.set()
    with _REMOTE_TUNNEL_LOCK:
        proc = _REMOTE_TUNNEL_PROC
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    with _REMOTE_TUNNEL_LOCK:
        _REMOTE_TUNNEL_PROC = None
        _REMOTE_TUNNEL_STATE["running"] = False
        _REMOTE_TUNNEL_STATE["pid"] = None


def _cleanup_stale_local_tunnels(remote_port: int, local_port: int, exclude_pid: int = 0) -> int:
    """精准清理上一次强杀重启后残留的同端口本机孤儿 ssh.exe，避免远端端口被死占导致重连循环。"""
    if os.name != "nt":
        return 0
    needle = f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}"
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='ssh.exe'\" | "
        f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{needle}') -and $_.ProcessId -ne {int(exclude_pid)} }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId }"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        killed = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().isdigit()]
        return len(killed)
    except Exception:
        return 0


def _start_remote_tunnel_daemon(local_port: int) -> None:
    rcfg = _get_remote_dashboard_cfg()
    if not rcfg.get("enabled"):
        return
    host = str(rcfg.get("host") or "").strip()
    user = str(rcfg.get("user") or "ubuntu").strip()
    key_path = str(rcfg.get("key_path") or "").strip()
    ssh_port = int(rcfg.get("ssh_port") or 22)
    remote_port = int(rcfg.get("remote_port") or 13018)
    if not host or not key_path or not Path(key_path).is_file():
        with _REMOTE_TUNNEL_LOCK:
            _REMOTE_TUNNEL_STATE["last_error"] = "missing host or ssh key"
        return
    ssh_exe = shutil.which("ssh") or r"C:\Windows\System32\OpenSSH\ssh.exe"
    if not Path(ssh_exe).is_file():
        with _REMOTE_TUNNEL_LOCK:
            _REMOTE_TUNNEL_STATE["last_error"] = "ssh.exe not found"
        return

    with _REMOTE_TUNNEL_LOCK:
        _REMOTE_TUNNEL_STATE.update(
            {
                "enabled": True,
                "host": host,
                "remote_port": remote_port,
                "public_url": str(rcfg.get("public_url") or f"http://{host}"),
            }
        )
    atexit.register(_stop_remote_tunnel)

    def _log(line: str) -> None:
        try:
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            with (HERE / "dashboard.log").open("a", encoding="utf-8") as lf:
                lf.write(f"[{ts}] [remote-tunnel] {line}\n")
        except Exception:
            pass

    def _loop() -> None:
        global _REMOTE_TUNNEL_PROC
        fast_fails = 0
        cmd = [
            ssh_exe,
            "-i", key_path,
            "-p", str(ssh_port),
            "-N",
            "-T",
            "-R", f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}",
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=12",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=NUL",
            f"{user}@{host}",
        ]
        # 确保 ssh 直连日本服务器，不受本机代理环境变量干扰
        clean_env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        stale_n = _cleanup_stale_local_tunnels(remote_port, local_port)
        if stale_n:
            _log(f"cleaned {stale_n} stale local ssh tunnel(s) for port {remote_port}")
            time.sleep(1.5)
        while not _REMOTE_TUNNEL_STOP.is_set():
            t0 = time.time()
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=clean_env,
                    creationflags=cflags,
                )
                with _REMOTE_TUNNEL_LOCK:
                    _REMOTE_TUNNEL_PROC = proc
                    _REMOTE_TUNNEL_STATE["running"] = True
                    _REMOTE_TUNNEL_STATE["pid"] = proc.pid
                    _REMOTE_TUNNEL_STATE["started_at"] = t0
                    _REMOTE_TUNNEL_STATE["last_error"] = ""
                _log(f"started pid={proc.pid} -> {host}:{remote_port}")
                _, err_b = proc.communicate()
                rc = proc.returncode
                err_txt = (err_b or b"").decode("utf-8", errors="replace").strip().splitlines()
                last_err = err_txt[-1][:180] if err_txt else f"exit={rc}"
            except Exception as exc:
                last_err = str(exc)[:180]
            finally:
                with _REMOTE_TUNNEL_LOCK:
                    _REMOTE_TUNNEL_PROC = None
                    _REMOTE_TUNNEL_STATE["running"] = False
                    _REMOTE_TUNNEL_STATE["pid"] = None

            if _REMOTE_TUNNEL_STOP.is_set():
                break
            dur = time.time() - t0
            fast_fails = fast_fails + 1 if dur < 15 else 0
            with _REMOTE_TUNNEL_LOCK:
                _REMOTE_TUNNEL_STATE["reconnects"] = int(_REMOTE_TUNNEL_STATE.get("reconnects") or 0) + 1
                _REMOTE_TUNNEL_STATE["last_error"] = last_err
            wait_s = 15 if fast_fails >= 3 else 5
            _log(f"disconnected after {dur:.1f}s ({last_err}); retry in {wait_s}s")
            _REMOTE_TUNNEL_STOP.wait(wait_s)

    threading.Thread(target=_loop, name="remote-ssh-tunnel", daemon=True).start()


class XiaoXiDashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return  # 保持控制台整洁

    def _is_remote_request(self) -> bool:
        return str(self.headers.get("X-Xiaoxi-Remote") or "").strip() == "1"

    def _is_valid_host_header(self, path: str = "") -> bool:
        raw_host = str(self.headers.get("Host") or "").strip().lower()
        if not raw_host or any(c in raw_host for c in "/?#@ \t\r\n"):
            return False
        try:
            u = urllib.parse.urlsplit(f"http://{raw_host}")
            hostname = (u.hostname or "").lower()
            port = u.port
        except Exception:
            return False
        if not hostname:
            return False

        server_port = int(getattr(self.server, "server_port", DEFAULT_PORT) or DEFAULT_PORT)
        if hostname in ("127.0.0.1", "localhost", "::1") and port in (None, server_port):
            return True

        if self._is_remote_request():
            rcfg = _get_remote_dashboard_cfg()
            pub_url = str(rcfg.get("public_url") or "").strip()
            if pub_url:
                try:
                    pu = urllib.parse.urlsplit(pub_url)
                    pub_host = (pu.hostname or "").lower()
                    if pub_host and hostname == pub_host and port in (None, pu.port, 80, 443, server_port):
                        return True
                except Exception:
                    pass
            cfg_host = str(rcfg.get("host") or "").strip().lower()
            if cfg_host and hostname == cfg_host and port in (None, 80, 443, server_port):
                return True

        if _is_numen_v1_path(path) and self._is_private_or_loopback_client() and port in (None, server_port):
            try:
                ip_obj = ipaddress.ip_address(hostname)
                if ip_obj.is_loopback or ip_obj.is_private or (ip_obj.version == 4 and ip_obj in ipaddress.ip_network("100.64.0.0/10")):
                    return True
            except ValueError:
                pass
        return False

    def _remote_client_ip(self) -> str:
        xff = str(self.headers.get("X-Real-IP") or "").strip()
        if xff:
            return xff
        return str(self.client_address[0] if self.client_address else "unknown")

    def _is_remote_authenticated(self) -> bool:
        if not self._is_remote_request():
            return True
        rcfg = _get_remote_dashboard_cfg()
        if not str(rcfg.get("password") or "").strip():
            return False
        raw_cookie = str(self.headers.get("Cookie") or "")
        if not raw_cookie:
            return False
        c = http.cookies.SimpleCookie()
        try:
            c.load(raw_cookie)
        except Exception:
            return False
        morsel = c.get(_REMOTE_AUTH_COOKIE)
        if morsel is None:
            return False
        return _verify_remote_session_token(rcfg, morsel.value)

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        data: bytes,
        cache_control: str = "no-store",
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        if extra_headers:
            for hk, hv in extra_headers:
                self.send_header(hk, hv)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(
        self,
        status: int,
        obj: Any,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", raw, extra_headers=extra_headers)

    def _read_body_json(self) -> Dict[str, Any]:
        raw_len = str(self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > _MAX_JSON_BODY_BYTES:
            self.close_connection = True
            raise _PayloadTooLargeError(f"Request body too large ({length} bytes > {_MAX_JSON_BODY_BYTES})")
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _is_loopback_client(self) -> bool:
        try:
            ip = str(self.client_address[0] or "").strip()
        except Exception:
            ip = ""
        return ip in ("127.0.0.1", "::1") and not self._is_remote_request()

    def _is_private_or_loopback_client(self) -> bool:
        """允许本机与私有局域网/EasyTier/Tailscale 网段调用 Numen 网关，严禁公网暴露。"""
        import ipaddress

        if self._is_remote_request():
            return False
        try:
            ip_obj = ipaddress.ip_address(str(self.client_address[0] or "").strip())
            return bool(ip_obj.is_loopback or ip_obj.is_private or (ip_obj.version == 4 and ip_obj in ipaddress.ip_network("100.64.0.0/10")))
        except Exception:
            return False

    def _handle_numen_openai_proxy(self, mh: str, cfg: Dict[str, Any], body: Dict[str, Any], req_path: str = "/v1/chat/completions") -> None:
        """前缀缓存安全 + 单日预算熔断的 OpenAI/DeepSeek 兼容端点 (/v1 与 /beta)，专供外星仔数字生命与 Numen 连接。"""
        if not self._is_private_or_loopback_client():
            self._send_json(403, {"error": {"message": "Numen gateway is private/loopback only", "type": "auth_error"}})
            return
        ncfg = nmb.load_numen_config(mh)
        expected_tok = str(ncfg.get("bridge_token") or "").strip()
        auth_hdr = str(self.headers.get("Authorization") or "").strip()
        provided_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else auth_hdr
        valid_toks = {expected_tok, f"sk-{expected_tok}"} if expected_tok else set()
        if valid_toks and provided_tok not in valid_toks:
            self._send_json(401, {"error": {"message": "Invalid Numen bridge token", "type": "auth_error"}})
            return

        # Daily budget circuit breaker (0 or negative = disabled / unlimited)
        raw_budget = ncfg.get("daily_budget_rmb")
        budget = 0.0 if raw_budget is None else float(raw_budget)
        today_u = nmb.get_today_usage(mh)
        if budget > 0 and float(today_u.get("cost_rmb") or 0.0) >= budget:
            msg_limit = f"老大，今天 MC 这边的算力预算（¥{budget:.2f}）已经花完啦，我先回屋歇着，明天再继续干活。"
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()
                chunk = {
                    "id": f"chatcmpl-budget-{int(time.time())}",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": str(body.get("model") or ncfg.get("default_model") or "deepseek-flash"),
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": msg_limit}, "finish_reason": "stop"}],
                }
                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8"))
                self.wfile.flush()
            else:
                self._send_json(200, {
                    "id": f"chatcmpl-budget-{int(time.time())}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": str(body.get("model") or ncfg.get("default_model") or "deepseek-flash"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": msg_limit}, "finish_reason": "stop"}],
                })
            return

        api_key = str(ncfg.get("provider_api_key") or os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        if not api_key:
            self._send_json(503, {"error": {"message": "尚未在观察舱配置 DeepSeek/上游 API Key", "type": "config_error"}})
            return

        base_url = str(ncfg.get("provider_base_url") or "https://api.deepseek.com/v1").rstrip("/")
        if req_path.startswith("/beta/") and "api.deepseek.com" in base_url and base_url.endswith("/v1"):
            base_url = base_url[:-3] + "/beta"
        model = str(body.get("model") or ncfg.get("default_model") or "deepseek-flash").strip()
        if model.lower() in ("xiaoxi-mc", "xiaoxi", "default", ""):
            model = str(ncfg.get("default_model") or "deepseek-flash")

        raw_msgs = body.get("messages") if isinstance(body.get("messages"), list) else []
        is_dry_run = str(self.headers.get("X-Xiaoxi-Dry-Run") or "").strip().lower() in ("1", "true", "yes")
        last_user_txt = nmb.extract_mc_query_text(raw_msgs)

        # PREFIX-CACHE-SAFE REALTIME QQ↔MC CONTEXT & MEMORY SYNC:
        # 1) On intermediate tool turns (raw_msgs[-1].role != "user"), inject NOTHING so DeepSeek keeps 90%+ KV cache hits!
        # 2) On EVERY fresh user turn, ALWAYS inject latest QQ private chats + live mood + dsh-soul recall at the tail of the latest user message,
        #    so MC shadow-clone XiaoXi stays 100% synced with QQ main-brain memory & context without breaking prefix cache!
        dynamic_tail = ""
        last_role = str((raw_msgs[-1] if raw_msgs else {}).get("role") or "")
        if last_role == "user":
            try:
                real_mem = nmb.recall_xiaoxi_real_memory(mh, last_user_txt)
                if real_mem:
                    dynamic_tail = "[小汐本尊实时上下文与记忆同步]\n" + real_mem
            except Exception:
                pass

        safe_msgs = nmb.prepare_cache_safe_messages(
            raw_msgs,
            inject_static_soul=bool(ncfg.get("inject_static_soul", True)),
            static_soul_block=nmb.build_xiaoxi_static_soul_block(mh),
            dynamic_tail_note=dynamic_tail,
        )

        upstream_payload = dict(body)
        upstream_payload["model"] = model
        upstream_payload["messages"] = safe_msgs
        # Enforce configured DeepSeek thinking mode (default: medium on deepseek-flash)
        eff_reason = str(ncfg.get("reasoning_effort") or "medium").strip().lower()
        if "deepseek" in model.lower() and eff_reason not in ("", "off", "none", "false"):
            if "thinking" not in upstream_payload:
                upstream_payload["thinking"] = {"type": "enabled"}
            if "reasoning_effort" not in upstream_payload and eff_reason in ("low", "medium", "high"):
                upstream_payload["reasoning_effort"] = eff_reason
        is_stream = bool(upstream_payload.get("stream"))
        if is_stream:
            upstream_payload["stream_options"] = {"include_usage": True}

        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(upstream_payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "XiaoXi-Numen-Gateway/1.0",
            },
            method="POST",
        )
        is_domestic = any(h in base_url.lower() for h in ("api.deepseek.com", "dashscope.aliyuncs.com", "siliconflow.cn", "volces.com", "127.0.0.1", "localhost"))
        proxy_env = _live_proxy_env(cfg)
        p_url = "" if is_domestic else (proxy_env.get("HTTPS_PROXY") or proxy_env.get("HTTP_PROXY") or "")
        if p_url and not p_url.startswith(("http://", "https://")):
            p_url = "http://" + p_url
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": p_url, "https": p_url}) if p_url else urllib.request.ProxyHandler({})
        )

        headers_sent = False
        try:
            with opener.open(req, timeout=120) as resp:
                if not is_stream:
                    raw = resp.read()
                    parsed_resp = json.loads(raw.decode("utf-8", errors="replace"))
                    usage_obj = parsed_resp.get("usage") if isinstance(parsed_resp.get("usage"), dict) else {}
                    if usage_obj:
                        nmb.record_numen_usage(mh, model, usage_obj)
                    choice0 = ((parsed_resp.get("choices") or [{}])[0] or {}).get("message") or {}
                    reply_txt = str(choice0.get("content") or "").strip()
                    t_names = [
                        str((tc.get("function") or {}).get("name") or "")
                        for tc in (choice0.get("tool_calls") or [])
                        if isinstance(tc, dict)
                    ]
                    if not is_dry_run:
                        nmb.update_mc_live_state(mh, user_text=last_user_txt, reply_text=reply_txt, tool_names=t_names or None)
                        if reply_txt:
                            try:
                                if last_user_txt and len(reply_txt) <= 220:
                                    record_master_cross_turn(mh, "mc_numen", last_user_txt[:160], reply_txt)
                                nmb.sync_mc_turn_to_qq_memory(mh, last_user_txt, reply_txt)
                            except Exception:
                                pass
                    headers_sent = True
                    self._send_bytes(200, "application/json; charset=utf-8", raw)
                    return

                # Streaming SSE passthrough while recording usage + live MC state!
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.close_connection = True
                headers_sent = True
                self.end_headers()
                acc_text: List[str] = []
                acc_tools: List[str] = []
                final_usage: Dict[str, Any] = {}
                for raw_line in resp:
                    self.wfile.write(raw_line)
                    self.wfile.flush()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        ev = json.loads(data_str)
                        if isinstance(ev.get("usage"), dict):
                            final_usage = ev["usage"]
                        ch0 = ((ev.get("choices") or [{}])[0] or {}).get("delta") or {}
                        if isinstance(ch0.get("content"), str):
                            acc_text.append(ch0["content"])
                        for tc in (ch0.get("tool_calls") or []):
                            fn = str((tc.get("function") or {}).get("name") or "").strip()
                            if fn:
                                acc_tools.append(fn)
                    except Exception:
                        pass
                if final_usage:
                    nmb.record_numen_usage(mh, model, final_usage)
                full_reply = "".join(acc_text).strip()
                if not is_dry_run:
                    nmb.update_mc_live_state(mh, user_text=last_user_txt, reply_text=full_reply, tool_names=acc_tools or None)
                    if full_reply:
                        try:
                            if last_user_txt and len(full_reply) <= 220:
                                record_master_cross_turn(mh, "mc_numen", last_user_txt[:160], full_reply)
                            nmb.sync_mc_turn_to_qq_memory(mh, last_user_txt, full_reply)
                        except Exception:
                            pass
        except urllib.error.HTTPError as he:
            if headers_sent:
                self.close_connection = True
                return
            err_body = he.read().decode("utf-8", errors="replace")[:500]
            self._send_json(he.code, {"error": {"message": f"Upstream HTTP {he.code}: {err_body}", "type": "upstream_error"}})
        except Exception as exc:
            if headers_sent:
                self.close_connection = True
                return
            self._send_json(502, {"error": {"message": f"Numen gateway error: {exc}", "type": "gateway_error"}})

    def _handle_numen_tts_speech(self, mh: str, cfg: Dict[str, Any], body: Dict[str, Any]) -> None:
        """OpenAI-compatible /v1/audio/speech 端点：用免费 Edge-TTS 为 MC 里的小汐实时合成甜美女声 WAV。"""
        if not self._is_private_or_loopback_client():
            self._send_json(403, {"error": {"message": "TTS gateway is private/loopback only"}})
            return
        ncfg = nmb.load_numen_config(mh)
        expected_tok = str(ncfg.get("bridge_token") or "").strip()
        auth_hdr = str(self.headers.get("Authorization") or "").strip()
        provided_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else auth_hdr
        valid_toks = {expected_tok, f"sk-{expected_tok}"} if expected_tok else set()
        if valid_toks and provided_tok not in valid_toks:
            self._send_json(401, {"error": {"message": "Invalid TTS token"}})
            return

        text = str(body.get("input") or body.get("text") or "").strip()
        voice = str(body.get("voice") or "zh-CN-XiaoyiNeural").strip()
        proxy_env = _live_proxy_env(cfg)
        p_url = proxy_env.get("HTTPS_PROXY") or proxy_env.get("HTTP_PROXY") or ""
        ok, wav_bytes, err = nmb.synthesize_xiaoxi_tts_wav(text, voice=voice, proxy=p_url, mh=mh)
        if not ok or not wav_bytes:
            self._send_json(502, {"error": {"message": f"TTS synth failed: {err}"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("X-TTS-Engine", nmb.get_last_tts_engine() or "unknown")
        self.send_header("Content-Length", str(len(wav_bytes)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(wav_bytes)
        self.wfile.flush()

    def _handle_numen_stt_transcriptions(self, mh: str) -> None:
        """OpenAI-compatible /v1/audio/transcriptions 端点：用本机离线 SenseVoice-Small (ONNX) 识别 MC 按键语音输入。"""
        if not self._is_private_or_loopback_client():
            self._send_json(403, {"error": {"message": "STT gateway is private/loopback only"}})
            return
        ncfg = nmb.load_numen_config(mh)
        expected_tok = str(ncfg.get("bridge_token") or "").strip()
        auth_hdr = str(self.headers.get("Authorization") or "").strip()
        provided_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else auth_hdr
        valid_toks = {expected_tok, f"sk-{expected_tok}"} if expected_tok else set()
        if valid_toks and provided_tok not in valid_toks:
            self._send_json(401, {"error": {"message": "Invalid STT token"}})
            return
        try:
            clen = int(self.headers.get("Content-Length") or "0")
        except Exception:
            clen = 0
        if clen <= 0:
            self._send_json(400, {"error": {"message": "Invalid audio Content-Length"}})
            return
        if clen > 25 * 1024 * 1024:
            self.close_connection = True
            self._send_json(413, {"error": {"message": "Audio payload too large"}})
            return
        raw_body = self.rfile.read(clen)
        ctype = str(self.headers.get("Content-Type") or "")
        audio_bytes = b""
        filename = "audio.wav"

        if "multipart/form-data" in ctype.lower():
            try:
                from email.parser import BytesParser
                from email.policy import default as email_default

                hdr = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
                msg = BytesParser(policy=email_default).parsebytes(hdr + raw_body)
                for part in msg.iter_parts():
                    cd = str(part.get("Content-Disposition") or "")
                    if 'name="file"' in cd or part.get_filename():
                        payload = part.get_payload(decode=True) or b""
                        if payload:
                            audio_bytes = payload
                            filename = part.get_filename() or filename
                            break
            except Exception as exc:
                self._send_json(400, {"error": {"message": f"Failed parsing multipart audio: {exc}"}})
                return
        else:
            audio_bytes = raw_body

        ok, text, err = nmb.transcribe_audio_sensevoice(audio_bytes, filename=filename)
        if not ok:
            self._send_json(500, {"error": {"message": err or "STT transcription failed"}})
            return
        self._send_json(200, {"text": text})

    def _wallpaper_cors_headers(self) -> List[Tuple[str, str]]:
        """仅针对本机 Wallpaper Engine (Origin: null 或 loopback) 输出安全 CORS 头。"""
        origin = str(self.headers.get("Origin") or "").strip()
        allow_origin = ""
        if origin == "null":
            allow_origin = "null"
        elif origin:
            try:
                u = urllib.parse.urlparse(origin)
                if u.scheme in ("http", "https") and (u.hostname or "").lower() in ("127.0.0.1", "localhost", "::1"):
                    allow_origin = origin
            except Exception:
                pass
        hdrs: List[Tuple[str, str]] = [("Vary", "Origin")]
        if allow_origin:
            hdrs.append(("Access-Control-Allow-Origin", allow_origin))
            hdrs.append(("Access-Control-Allow-Methods", "GET, POST, OPTIONS"))
            hdrs.append(("Access-Control-Allow-Headers", "Content-Type, X-XiaoXi-Wallpaper-Token"))
            hdrs.append(("Access-Control-Max-Age", "600"))
        return hdrs

    def _check_wallpaper_auth(self, mh: str) -> Tuple[bool, int, str]:
        if not self._is_loopback_client():
            return False, 403, "Wallpaper bridge is loopback-only"
        origin = str(self.headers.get("Origin") or "").strip()
        if origin and origin != "null":
            try:
                u = urllib.parse.urlparse(origin)
                if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
                    return False, 403, "Forbidden wallpaper origin"
            except Exception:
                return False, 403, "Invalid origin"
        expected = _get_or_create_wallpaper_token(mh)
        provided = str(self.headers.get("X-XiaoXi-Wallpaper-Token") or "").strip()
        if not expected or not provided or not hmac.compare_digest(provided, expected):
            return False, 401, "Invalid or missing wallpaper bridge token"
        return True, 200, ""

    def do_OPTIONS(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/wallpaper/") and self._is_loopback_client():
            self.send_response(204)
            for hk, hv in self._wallpaper_cors_headers():
                self.send_header(hk, hv)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not self._is_valid_host_header(path):
            self._send_json(403, {"ok": False, "error": "Invalid Host header"})
            return

        if path == "/api/wallpaper/state":
            cfg_wp = load_config()
            mh_wp = memory_home(cfg_wp)
            cors = self._wallpaper_cors_headers()
            ok, st_code, err = self._check_wallpaper_auth(mh_wp)
            if not ok:
                self._send_json(st_code, {"ok": False, "error": err}, extra_headers=cors)
                return
            self._send_json(200, build_wallpaper_state(mh_wp, cfg_wp), extra_headers=cors)
            return

        if path == "/api/remote_auth/status":
            is_remote = self._is_remote_request()
            with _REMOTE_TUNNEL_LOCK:
                tun_snap = {
                    "enabled": bool(_REMOTE_TUNNEL_STATE.get("enabled")),
                    "running": bool(_REMOTE_TUNNEL_STATE.get("running")),
                    "public_url": str(_REMOTE_TUNNEL_STATE.get("public_url") or ""),
                }
            self._send_json(
                200,
                {
                    "ok": True,
                    "remote": is_remote,
                    "authenticated": self._is_remote_authenticated(),
                    "tunnel": tun_snap,
                },
            )
            return

        if self._is_remote_request() and not self._is_remote_authenticated():
            if path == "/robots.txt":
                self._send_bytes(200, "text/plain; charset=utf-8", b"User-agent: *\nDisallow: /\n")
                return
            if path == "/favicon.ico":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if path.startswith("/api/") or path.startswith("/fish-room/"):
                self._send_json(401, {"ok": False, "auth_required": True, "error": "请先登录远程观测站"})
                return
            self._send_bytes(200, "text/html; charset=utf-8", _render_remote_login_html())
            return

        try:
            if studio_routes.handle_get(self, path, qs):
                return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as studio_exc:
            self._send_json(500, {"ok": False, "error": f"studio route error: {studio_exc}"})
            return

        # 静态前端资源：默认主页 (/) 为原版观测站主界面（内含「汐光小镇」2D长卷子页面）；/world 为独立全屏长卷入口
        if path in ("/", "/index.html", "/classic", "/classic/", "/classic.html"):
            target = DASHBOARD_DIR / "index.html"
            if target.is_file():
                self._send_bytes(200, "text/html; charset=utf-8", target.read_bytes(), cache_control="no-cache")
                return
        if path in ("/cabin.html", "/mc-home", "/mc-home/", "/mc_home.html"):
            self._send_bytes(302, "text/plain; charset=utf-8", b"", extra_headers=[("Location", "/?tab=cabin")])
            return

        # 3D 汐光浮屿小镇前端 (/world 及静态资源)
        if path in ("/world", "/world/", "/world/index.html"):
            target = DASHBOARD_DIR / "world" / "index.html"
            if target.is_file():
                self._send_bytes(200, "text/html; charset=utf-8", target.read_bytes())
                return
        if path.startswith("/world/"):
            rel = urllib.parse.unquote(path.lstrip("/"))
            world_root = (DASHBOARD_DIR / "world").resolve()
            target = (DASHBOARD_DIR / rel).resolve()
            try:
                target.relative_to(world_root)
            except ValueError:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if target.is_file():
                ext = target.suffix.lower()
                w_ext_map = {
                    ".html": "text/html; charset=utf-8",
                    ".css": "text/css; charset=utf-8",
                    ".js": "application/javascript; charset=utf-8",
                    ".mjs": "application/javascript; charset=utf-8",
                    ".glb": "model/gltf-binary",
                    ".gltf": "model/gltf+json",
                    ".ogg": "audio/ogg",
                    ".mp3": "audio/mpeg",
                    ".wav": "audio/wav",
                    ".webp": "image/webp",
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".svg": "image/svg+xml",
                    ".json": "application/json; charset=utf-8",
                }
                ctype = w_ext_map.get(ext) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                cc = "no-cache" if ext in (".html", ".css", ".js", ".json") else "public, max-age=86400"
                self._send_bytes(200, ctype, target.read_bytes(), cache_control=cc)
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        if path in ("/styles.css", "/app.js", "/cabin.js", "/observability.js", "/tieba.js"):
            target = DASHBOARD_DIR / path.lstrip("/")
            if target.is_file():
                ctype = "text/css; charset=utf-8" if path.endswith(".css") else "application/javascript; charset=utf-8"
                self._send_bytes(200, ctype, target.read_bytes(), cache_control="no-cache")
                return

        if path.startswith("/api/diary_photo/"):
            fname = os.path.basename(urllib.parse.unquote(path[len("/api/diary_photo/"):]))
            cfg_dp = load_config()
            dp_dir = Path(memory_home(cfg_dp)) / "sanctuary" / "diary_photos"
            target = dp_dir / fname
            if fname and target.is_file():
                ctype = mimetypes.guess_type(str(target))[0] or "image/png"
                self._send_bytes(200, ctype, target.read_bytes(), cache_control="public, max-age=86400")
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        if path.startswith("/vendor/") or path.startswith("/assets/"):
            root_sub = "vendor" if path.startswith("/vendor/") else "assets"
            allowed_root = (DASHBOARD_DIR / root_sub).resolve()
            rel = urllib.parse.unquote(path.lstrip("/"))
            target = (DASHBOARD_DIR / rel).resolve()
            try:
                target.relative_to(allowed_root)
            except ValueError:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if target.is_file():
                ext = target.suffix.lower()
                ext_map = {
                    ".js": "application/javascript; charset=utf-8",
                    ".mjs": "application/javascript; charset=utf-8",
                    ".glb": "model/gltf-binary",
                    ".gltf": "model/gltf+json",
                    ".webp": "image/webp",
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".svg": "image/svg+xml",
                    ".json": "application/json; charset=utf-8",
                }
                ctype = ext_map.get(ext) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                self._send_bytes(200, ctype, target.read_bytes(), cache_control="public, max-age=86400")
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        if path == "/api/bili_cover":
            raw_u = (qs.get("url") or [""])[0].strip()
            if raw_u.startswith("//"):
                raw_u = "https:" + raw_u
            if _is_allowed_bili_cover_url(raw_u):
                try:
                    req = urllib.request.Request(
                        raw_u,
                        headers={
                            "User-Agent": "Mozilla/5.0",
                            "Referer": "https://www.bilibili.com/",
                        },
                    )
                    opener = urllib.request.build_opener(_BiliCoverRedirectHandler())
                    with opener.open(req, timeout=5.0) as resp:
                        raw_ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                        if raw_ctype not in _BILI_COVER_ALLOWED_CTYPES:
                            self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                            return
                        raw_b = resp.read(_BILI_COVER_MAX_BYTES + 1)
                        if len(raw_b) > _BILI_COVER_MAX_BYTES:
                            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                            return
                        self._send_bytes(
                            200,
                            raw_ctype,
                            raw_b,
                            cache_control="public, max-age=3600",
                            extra_headers=[("X-Content-Type-Options", "nosniff")],
                        )
                        return
                except Exception:
                    pass
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        if path.startswith("/memes/"):
            fname = urllib.parse.unquote(path[len("/memes/"):])
            safe_name = os.path.basename(fname)
            target = MEMES_DIR / safe_name
            if target.is_file():
                mime, _ = mimetypes.guess_type(str(target))
                self._send_bytes(200, mime or "image/gif", target.read_bytes(), cache_control="public, max-age=86400")
                return
            self._send_json(404, {"ok": False, "error": "表情包不存在"})
            return

        if path.startswith("/memes_ext/"):
            rel = urllib.parse.unquote(path[len("/memes_ext/"):]).lstrip("/")
            parts = rel.split("/", 1)
            if len(parts) == 2 and parts[0] in ("nekowhale", "renders", "aigengtu_cache"):
                safe_name = os.path.basename(parts[1])
                cfg_me = load_config()
                target = Path(memory_home(cfg_me)) / "memes_pack" / parts[0] / safe_name
                if safe_name and target.is_file():
                    mime, _ = mimetypes.guess_type(str(target))
                    self._send_bytes(200, mime or "image/gif", target.read_bytes(), cache_control="public, max-age=86400")
                    return
            self._send_json(404, {"ok": False, "error": "扩展表情包不存在"})
            return

        cfg = load_config()
        mh = memory_home(cfg)

        if path == "/api/overview":
            mgr = LifeStateManager(mh, cfg)
            now_ts = time.time()
            mgr.tick_state(now=now_ts, persist=False)
            prefs = load_self_prefs(mh)
            qq_st = _read_json(QQ_STATUS_PATH, {})
            if not isinstance(qq_st, dict):
                qq_st = {}
            hb_ms = int(qq_st.get("heartbeat_at") or 0)
            age_sec = (now_ts - hb_ms / 1000.0) if hb_ms > 0 else 999999.0
            bridge_alive = bool(qq_st.get("online")) and age_sec < 20.0
            memes = _load_memes()
            mood_meme = _pick_mood_meme(mgr.state, str(qq_st.get("phase") or "idle"), memes)
            last_master = float(mgr.state.get("last_master_chat_at") or now_ts)
            cooldown_sec = max(120, int(prefs.get("proactive_cooldown_min", 2)) * 60)
            eff_sh, base_sh, sh_reasons = mgr.get_share_threshold_detail()
            asleep_now, sleep_desc = mgr.is_asleep(now_ts)
            tel_now = dict(mgr._ensure_telemetry(now_ts))
            db_vitals = mgr.db.recent_vitals(hours=24, limit=48)
            if db_vitals:
                tel_now["vitals_series"] = db_vitals
            state_db_stats = mgr.db.stats()
            check_sec = max(30, int(prefs.get("proactive_check_sec") or cfg.get("proactive_interval_sec", 120) or 120))
            last_tick_at = float(mgr.state.get("last_tick_at") or 0.0)
            next_tick_sec = max(0, int((last_tick_at + check_sec) - now_ts)) if last_tick_at > 0 else check_sec

            d_lim = float(cfg.get("api_daily_budget_usd", 2.0) or 0.0)
            m_lim = float(cfg.get("api_monthly_budget_usd", 35.0) or 0.0)
            api_key_now = get_api_key(cfg)
            free_key_now = get_free_api_key(cfg)
            api_budget_now = get_api_spend_status(mh, daily_limit_usd=d_lim, monthly_limit_usd=m_lim)
            today_u = get_usage_summary(
                mh,
                window="today",
                recent_limit=5,
                daily_limit_usd=d_lim,
                monthly_limit_usd=m_lim,
            )

            self._send_json(
                200,
                {
                    "ok": True,
                    "now": int(now_ts),
                    "bot": {
                        "name": cfg.get("bot_name", "小汐"),
                        "uin": cfg.get("bot_uin", "100000002"),
                        "backend": (
                            "acp_hybrid"
                            if (is_gemini_api_backend(cfg) and cfg.get("acp_private_master_only") and cfg.get("use_acp"))
                            else cfg.get("backend", "gemini_api")
                        ),
                        "hybridAcp": bool(is_gemini_api_backend(cfg) and cfg.get("acp_private_master_only") and cfg.get("use_acp")),
                        "acpModel": str(cfg.get("acp_model") or ""),
                        "groupMasterOnly": bool(cfg.get("group_master_only", False)),
                        "model": cfg.get("model"),
                        "thinkingLevel": cfg.get("thinking_level", "medium"),
                        "gateModel": cfg.get("gate_model"),
                        "apiKeyConfigured": bool(api_key_now),
                        "apiKeyMasked": mask_api_key(api_key_now),
                        "freeApiKeyConfigured": bool(free_key_now),
                        "freeApiKeyMasked": mask_api_key(free_key_now),
                        "bridgeAlive": bridge_alive,
                        "heartbeatAgeSec": round(age_sec, 1),
                    },
                    "apiBudget": api_budget_now,
                    "qqStatus": qq_st,
                    "lifeState": {
                        **mgr.state,
                        "moodLabel": mgr.mood_label(),
                        "isAsleep": asleep_now,
                        "sleepDesc": sleep_desc,
                        "sleepState": mgr.state.get("sleep_state", "awake"),
                        "channelAffinity": mgr.state.get("channel_affinity") or {},
                        "telemetry": tel_now,
                        "coreInterests": mgr.state.get("core_interests") or [],
                        "dynamicInterests": mgr.state.get("dynamic_interests") or [],
                        "interestCandidates": mgr.state.get("interest_candidates") or [],
                        "shareThreshold": eff_sh,
                        "baseShareThreshold": base_sh,
                        "shareThresholdReasons": sh_reasons,
                        "affectionToMaster": float(mgr.state.get("affection_to_master", 98.0)),
                        "timelineHeader": mgr.build_timeline_header(is_master=True, msg_type="private", now=now_ts),
                        "sinceMasterSec": max(0, int(now_ts - last_master)),
                        "effectiveCooldownSec": int(cooldown_sec),
                        "tickIntervalSec": check_sec,
                        "lastTickAt": last_tick_at,
                        "nextTickSec": next_tick_sec,
                        "emotionV2": mgr.get_emotion_snapshot(now=now_ts),
                    },
                    "moodMeme": mood_meme,
                    "selfPrefs": {
                        k: {
                            "current": prefs.get(k),
                            "min": spec["min"],
                            "max": spec["max"],
                            "default": spec["default"],
                            "desc": spec["desc"],
                        }
                        for k, spec in PREFS_SCHEMA.items()
                    },
                    "prefHistory": (prefs.get("history") or [])[-12:],
                    "soulSummary": get_soul_summary(cfg),
                    "todayUsage": today_u.get("kpi") or {},
                    "stateDb": state_db_stats,
                    "biliWatchedCount": len(SanctuaryStore(mh, str(cfg.get("workspace_dir") or HERE)).list_bili_history(limit=200)),
                    "githubCount": len(SanctuaryStore(mh, str(cfg.get("workspace_dir") or HERE)).list_github()),
                    "masterTaste": load_taste(mh),
                    "sessions": GeminiSessionStore(mh).list_session_ids() if is_gemini_api_backend(cfg) else _read_json(SESSIONS_PATH, {}),
                },
            )
            return

        if path == "/api/taste":
            self._send_json(200, {"ok": True, "taste": load_taste(mh)})
            return

        if path == "/api/thinking":
            limit = _qs_int(qs, "limit", 40, lo=5, hi=120)
            self._send_json(200, get_thinking_feed(limit=limit))
            return

        if path == "/api/usage/stats":
            win = (qs.get("window") or ["24h"])[0]
            limit = _qs_int(qs, "limit", 25, lo=1, hi=200)
            self._send_json(
                200,
                get_usage_summary(
                    mh,
                    window=win,
                    recent_limit=limit,
                    daily_limit_usd=float(cfg.get("api_daily_budget_usd", 2.0) or 0.0),
                    monthly_limit_usd=float(cfg.get("api_monthly_budget_usd", 35.0) or 0.0),
                ),
            )
            return

        if path == "/api/logs":
            limit = _qs_int(qs, "limit", 100, lo=1, hi=400)
            kind = (qs.get("tag") or ["all"])[0]
            self._send_json(200, {"ok": True, "logs": get_bridge_logs(limit=limit, kind_filter=kind)})
            return

        if path == "/api/soul/graph":
            q = (qs.get("q") or [""])[0]
            limit = _qs_int(qs, "limit", 80, lo=1, hi=500)
            pinned_only = (qs.get("pinned") or ["0"])[0] in ("1", "true")
            self._send_json(200, get_soul_graph(query=q, limit=limit, pinned_only=pinned_only, cfg=cfg))
            return

        if path == "/api/memory_v2/overview":
            self._send_json(
                200,
                get_memory_v2_overview(
                    db_path=soul_db_path(cfg),
                    scope=soul_scope(cfg),
                    memory_home=mh,
                ),
            )
            return

        if path == "/api/memory_v2/retired":
            limit = _qs_int(qs, "limit", 120, lo=1, hi=500)
            items = list_retired_nodes(soul_db_path(cfg), scope=soul_scope(cfg), limit=limit)
            self._send_json(200, {"ok": True, "items": items})
            return

        if path == "/api/memes":
            self._send_json(
                200,
                {
                    "ok": True,
                    "memes": _load_memes(cfg),
                    "stats": get_meme_stats(mh),
                    "templates": TEMPLATE_SPECS,
                },
            )
            return

        if path == "/api/memes/search":
            q = (qs.get("q") or [""])[0].strip()
            top_k = _qs_int(qs, "top_k", 16, lo=1, hi=36)
            t0 = time.monotonic()
            hits = search_memes(
                q,
                memory_home=mh,
                top_k=top_k,
                include_disabled=True,
                ollama_url=str(cfg.get("gate_ollama_url") or "http://127.0.0.1:11434"),
            )
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            for h in hits:
                h["url"] = _meme_to_url(str(h.get("file") or ""), mh)
                h["thumbUrl"] = str(h.get("preview_url") or h["url"]) if (h.get("source") == "aigengtu" and str(h.get("file") or "").startswith("http")) else h["url"]
                h["pageUrl"] = h.get("page_url") or ""
            self._send_json(200, {"ok": True, "query": q, "elapsed_ms": ms, "hits": hits})
            return

        if path == "/api/test_history":
            with _TEST_CHAT_LOGS_LOCK:
                hist_copy = list(_TEST_CHAT_LOGS)
            self._send_json(200, {"ok": True, "history": hist_copy})
            return

        if path == "/api/paintings":
            lim = _qs_int(qs, "limit", 30, lo=1, hi=100)
            self._send_json(200, {"ok": True, "paintings": list_paintings(mh, limit=lim)})
            return

        if path.startswith("/api/painting/"):
            fname = os.path.basename(urllib.parse.unquote(path[len("/api/painting/"):]))
            target = get_paintings_dir(mh) / fname
            if fname and target.is_file():
                ctype = "image/png" if fname.lower().endswith(".png") else "image/jpeg"
                self._send_bytes(200, ctype, target.read_bytes(), cache_control="public, max-age=86400")
            else:
                self._send_json(404, {"ok": False, "error": "painting not found"})
            return

        if path == "/api/bili_history":
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            items = store.list_bili_history(limit=120)
            q = (qs.get("q") or [""])[0].strip().lower()
            if q:
                items = [
                    it for it in items
                    if q in str(it.get("title") or "").lower()
                    or q in str(it.get("owner") or "").lower()
                    or q in str(it.get("bvid") or "").lower()
                    or q in str(it.get("tname") or "").lower()
                    or q in str(it.get("watch_note") or "").lower()
                    or q in str(it.get("learned") or "").lower()
                ]
            all_items = store.list_bili_history(limit=200)
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": items,
                    "stats": {
                        "total": len(all_items),
                        "withMp4": sum(1 for x in all_items if x.get("watched_mp4")),
                        "sharedQq": sum(1 for x in all_items if x.get("shared_qq")),
                        "withLearned": sum(1 for x in all_items if x.get("learned")),
                    },
                },
            )
            return

        if path == "/api/github_collection":
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            raw_list = list(reversed(store.list_github()))
            items = []
            for x in raw_list:
                if not isinstance(x, dict):
                    continue
                fn = str(x.get("full_name") or "").strip()
                if not fn:
                    continue
                owner = fn.split("/", 1)[0] if "/" in fn else ""
                repo = fn.split("/", 1)[1] if "/" in fn else fn
                url = str(x.get("url") or f"https://github.com/{fn}").strip()
                avatar = str(x.get("owner_avatar") or (f"https://github.com/{owner}.png?size=64" if owner else ""))
                items.append(
                    {
                        **x,
                        "full_name": fn,
                        "owner": owner,
                        "repo": repo,
                        "url": url,
                        "owner_avatar": avatar,
                        "stars": int(x.get("stars") or 0),
                        "forks": int(x.get("forks") or 0),
                        "language": str(x.get("language") or ""),
                        "topics": list(x.get("topics") or []),
                        "starred": bool(x.get("starred")),
                        "shared_qq": bool(x.get("shared_qq")),
                        "source": str(x.get("source") or "雷达自逛"),
                    }
                )
            eco_cnt = sum(1 for it in items if it.get("bucket") in ("大肥鱼生态", "小汐相关", "自身实用工具"))
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": items,
                    "stats": {
                        "total": len(items),
                        "starred": sum(1 for it in items if it.get("starred")),
                        "ecoCount": eco_cnt,
                        "highStar": sum(1 for it in items if int(it.get("stars") or 0) >= 50),
                        "totalStars": sum(int(it.get("stars") or 0) for it in items),
                    },
                },
            )
            return

        if path == "/api/sanctuary":
            mgr = LifeStateManager(mh, cfg)
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            self._send_json(
                200,
                {
                    "ok": True,
                    "cabinSign": mgr.state.get("cabin_sign") or "蹲在主人的桌面上等消息，偶尔去 B 站与 GitHub 捡好东西",
                    "affectionToMaster": float(mgr.state.get("affection_to_master", 98.0)),
                    "shareThreshold": mgr.get_share_threshold(),
                    "latestWeather": mgr.state.get("latest_weather") or {},
                    "ponderQueue": list(mgr.state.get("ponder_queue") or []),
                    "curiosityQueue": list(mgr.state.get("curiosity_queue") or []),
                    "diaries": store.list_diaries(limit=15),
                    "reflections": store.list_reflections(limit=10),
                    "friends": store.list_friends(),
                    "doodles": list(reversed(store.list_doodles())),
                    "toys": list(reversed(store.list_toys())),
                    "github": list(reversed(store.list_github())),
                },
            )
            return
        if path == "/api/cabin/state":
            mgr = LifeStateManager(mh, cfg)
            mgr.tick_state(persist=False)
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            qq_st = _read_json(QQ_STATUS_PATH, {})
            if not isinstance(qq_st, dict):
                qq_st = {}
            doodles = store.list_doodles()
            diaries = store.list_diaries(limit=3)
            bili_list = store.list_bili_history(limit=3)
            notes = mgr.state.get("mind_notes") or []
            open_todos = [td for td in (mgr.state.get("todo_list") or []) if isinstance(td, dict) and td.get("status") == "open"]
            asleep, sleep_desc = mgr.is_asleep()
            _, pet_info = _proxy_pet_request("api/pet/info", method="GET", timeout=1.2)
            # Determine natural room spot unless user placed XiaoXi within 20 min
            now_ts = time.time()
            place = mgr.state.get("cabin_place")
            placed_spot = None
            if isinstance(place, dict) and float(place.get("until") or 0) > now_ts:
                placed_spot = place.get("spot")
            qq_phase = str(qq_st.get("phase") or "idle")
            recent_act = mgr.state.get("recent_activity_brief") or {}
            act_age = now_ts - float(recent_act.get("ts") or 0)
            fh_status = _get_fish_bridge(mh).get_status()
            fh_live_act = (fh_status.get("liveActivity") or {}).get("activity") if isinstance(fh_status.get("liveActivity"), dict) else None
            _FH_ROOM_ZH = {
                "bedroom": "卧室", "living": "客厅", "kitchen": "厨房", "bathroom": "浴室",
                "study": "书房", "studio": "画室", "garden": "庭院", "observatory": "观星台",
            }
            if asleep:
                auto_spot = "bed"
                auto_activity = sleep_desc or "呼呼大睡回血中"
            elif fh_status.get("running") and isinstance(fh_live_act, dict) and fh_live_act.get("reason") == "主脑日程" and fh_live_act.get("label"):
                fh_room = str(fh_live_act.get("room") or "")
                fh_lbl = str(fh_live_act.get("label") or "").strip()
                fh_rm_zh = _FH_ROOM_ZH.get(fh_room, "")
                auto_spot = "desk" if fh_room in ("study", "studio") else ("bed" if fh_room == "bedroom" else "rug")
                auto_activity = fh_lbl if (not fh_rm_zh or fh_rm_zh in fh_lbl) else f"{fh_rm_zh} · {fh_lbl}"
            elif qq_phase in ("thinking", "batching", "sending"):
                auto_spot = "desk"
                auto_activity = "正在书桌前认真敲键盘回复老大"
            elif fh_status.get("running") and isinstance(fh_live_act, dict) and fh_live_act.get("label"):
                fh_room = str(fh_live_act.get("room") or "")
                fh_lbl = str(fh_live_act.get("label") or "").strip()
                fh_rm_zh = _FH_ROOM_ZH.get(fh_room, "")
                auto_spot = "desk" if fh_room in ("study", "studio") else ("bed" if fh_room == "bedroom" else "rug")
                auto_activity = fh_lbl if (not fh_rm_zh or fh_rm_zh in fh_lbl) else f"{fh_rm_zh} · {fh_lbl}"
            elif act_age < 900 and recent_act.get("kind") in ("bili_watch", "bili_delta"):
                auto_spot = "sofa"
                auto_activity = f"在书房看 B 站：{recent_act.get('summary', '')[:36]}"
            elif act_age < 900 and recent_act.get("kind") in ("ponder", "github_read", "diary", "bedtime_diary"):
                auto_spot = "desk"
                auto_activity = f"在书桌前忙碌：{recent_act.get('summary', '')[:36]}"
            elif act_age < 900 and recent_act.get("kind") == "meal_boost":
                auto_spot = "table"
                auto_activity = "正在餐桌干大碗白饭！"
            else:
                auto_spot = "rug"
                auto_activity = "在小屋里惬意溜达摸鱼"
            spot = placed_spot if (placed_spot and not asleep and qq_phase == "idle") else auto_spot
            self._send_json(
                200,
                {
                    "ok": True,
                    "spot": spot,
                    "autoSpot": auto_spot,
                    "activity": auto_activity,
                    "asleep": asleep,
                    "sleepDesc": sleep_desc,
                    "energy": round(float(mgr.state.get("energy", 75.0)), 1),
                    "boredom": round(float(mgr.state.get("boredom", 20.0)), 1),
                    "valence": round(float(mgr.state.get("valence", 0.2)), 2),
                    "moodLabel": mgr.mood_label(),
                    "emotionV2": mgr.get_emotion_snapshot(),
                    "hour": datetime.datetime.now().hour,
                    "minute": datetime.datetime.now().minute,
                    "weather": mgr.state.get("latest_weather") or {},
                    "qqPhase": qq_phase,
                    "latestNote": notes[-1] if notes else None,
                    "latestDoodle": doodles[-1] if doodles else None,
                    "latestDiary": diaries[0] if diaries else None,
                    "latestBili": bili_list[0] if bili_list else None,
                    "openTodos": open_todos[:6],
                    "cabinSign": mgr.state.get("cabin_sign") or "蹲在主人的桌面上等消息",
                    "cabinNote": mgr.state.get("cabin_note"),
                    "patCount": int(mgr.state.get("cabin_pat_count") or 0),
                    "pet": pet_info,
                    "fishHome": fh_status,
                },
            )
            return

        if path == "/api/fish_home/status":
            self._send_json(200, _get_fish_bridge(mh).get_status())
            return

        if path == "/api/numen_mc/status":
            self._send_json(200, nmb.get_numen_overview(mh))
            return

        if path == "/api/numen_mc/inventory":
            self._send_json(200, {"ok": True, "inventory": nmb.get_structured_mc_inventory(mh=mh)})
            return

        if path == "/api/proactive/diagnose":
            import attention_gate as _ag
            import activity_engine as _ae
            import bili_watch as _bw
            import emotion_engine as _ee
            import life_state as _ls

            _diag = _ls.diagnose_proactive_state(memory_home=mh, cfg=cfg)
            _emo_eng = _ee.EmotionEngine(mh)
            self._send_json(200, {
                "ok": True,
                "proactive": _diag,
                "doubt": _emo_eng.get_doubt_state("master", is_master=True),
                "promises": _ee.list_active_promises(memory_home=mh),
                "plans": _ae.list_next_day_plans(memory_home=mh),
                "bili412": _bw.get_bili_412_status(),
                "gateStats": _ag.get_trace_stats(memory_home=mh),
            })
            return

        if path == "/api/gate/trace":
            import attention_gate as _ag

            qs = urllib.parse.parse_qs(parsed.query)
            lim = _qs_int(qs, "limit", 60, lo=1, hi=200)
            gid = (qs.get("group_id") or [""])[0]
            stg = (qs.get("stage") or [""])[0]
            self._send_json(200, {
                "ok": True,
                "stats": _ag.get_trace_stats(memory_home=mh),
                "traces": _ag.query_traces(limit=lim, group_id=gid, stage=stg, memory_home=mh),
            })
            return

        if path.startswith("/api/tieba/"):
            import tieba_dashboard_api as _tb_api

            if _tb_api.handle_get(self, path, qs, cfg, mh):
                return

        if path == "/api/duo/overview":
            import duo_hub as _dhub

            qs = urllib.parse.parse_qs(parsed.query)
            if (qs.get("poll") or [""])[0] in ("1", "true", "yes"):
                try:
                    _dhub.poll_local_desk_pets()
                except Exception:
                    pass
            ov_duo = _dhub.get_duo_overview()
            ov_duo["ok"] = True
            self._send_json(200, ov_duo)
            return

        if path == "/api/slang/overview":
            import meme_harvester as _mh

            qs = urllib.parse.parse_qs(parsed.query)
            sc = (qs.get("scope") or [""])[0]
            self._send_json(200, {
                "ok": True,
                "terms": _mh.list_terms(scope=sc, limit=80, memory_home=mh),
                "reviewQueue": _mh.list_review_queue(status="pending", limit=40, memory_home=mh),
            })
            return

        if path == "/api/trash/list":
            import state_store as _ss

            qs = urllib.parse.parse_qs(parsed.query)
            ns = (qs.get("namespace") or [""])[0]
            self._send_json(200, {
                "ok": True,
                "trash": _ss.list_trash(namespace=ns, memory_home=mh),
                "revisions": _ss.list_revisions(ns or "diary", memory_home=mh) if ns else [],
            })
            return

        if path == "/api/zmd/query":
            import xiaoxi_zmdlog as _xzmd

            qs = urllib.parse.parse_qs(parsed.query)
            q_s = (qs.get("q") or [""])[0].strip()
            if not q_s:
                self._send_json(400, {"ok": False, "error": "missing query param q"})
                return
            res_z = _xzmd.query_zmd(q_s)
            res_z["formatted"] = _xzmd.format_zmd_reply(res_z)
            self._send_json(200, res_z)
            return

        if path in ("/v1/models", "/beta/models", "/models"):
            if not self._is_private_or_loopback_client():
                self._send_json(403, {"error": {"message": "private/loopback only"}})
                return
            ncfg = nmb.load_numen_config(mh)
            self._send_json(200, {
                "object": "list",
                "data": [
                    {"id": str(ncfg.get("default_model") or "deepseek-flash"), "object": "model", "owned_by": "xiaoxi-numen-bridge"},
                    {"id": "deepseek-flash", "object": "model", "owned_by": "deepseek"},
                    {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek"},
                ],
            })
            return

        if path.startswith("/fish-room/v1/"):
            fb = _get_fish_bridge(mh)
            qs = urllib.parse.parse_qs(parsed.query)
            q_tok = (qs.get("token") or [""])[0]
            if not fb.check_auth(self.headers.get("Authorization", ""), q_tok):
                self._send_json(401, {"ok": False, "code": "UNAUTHORIZED", "error": "令牌不对"})
                return
            sub_p = path[len("/fish-room/v1"):]
            if sub_p == "/health":
                self._send_json(200, fb.handle_health())
                return
            if sub_p == "/state":
                self._send_json(200, fb.handle_state())
                return
            if sub_p == "/history":
                since = _qs_int(qs, "since", 0, lo=0)
                limit = _qs_int(qs, "limit", 100, lo=1, hi=500)
                self._send_json(200, fb.handle_history(since=since, limit=limit))
                return
            if sub_p == "/memories":
                ws_dir = str(cfg.get("workspace_dir") or HERE)
                q_str = (qs.get("q") or [""])[0]
                k_str = (qs.get("kind") or [""])[0]
                limit = _qs_int(qs, "limit", 20, lo=1, hi=200)
                offset = _qs_int(qs, "offset", 0, lo=0)
                self._send_json(200, fb.handle_memories(ws_dir=ws_dir, q=q_str, kind=k_str, limit=limit, offset=offset))
                return
            if sub_p == "/days":
                ws_dir = str(cfg.get("workspace_dir") or HERE)
                self._send_json(200, fb.handle_days(ws_dir=ws_dir))
                return
            if sub_p == "/events":
                self._send_json(410, {"ok": False, "code": "GONE", "error": "fish-room SSE events endpoint has been retired"})
                return
            self._send_json(404, {"ok": False, "code": "NOT_FOUND", "error": f"Unknown fish-room GET: {sub_p}"})
            return

        if path.startswith("/api/pet/proxy/"):
            raw_sub = path[len("/api/pet/proxy/"):]
            if not _is_safe_pet_proxy_sub(raw_sub):
                self._send_json(403, {"ok": False, "error": "Forbidden pet proxy path"})
                return
            sub = f"{raw_sub}?{parsed.query}" if parsed.query else raw_sub
            st_code, obj = _proxy_pet_request(sub, method="GET", timeout=5.0)
            self._send_json(st_code, obj)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown path: {path}"})

    def _is_allowed_local_origin(self) -> bool:
        """防止跨站网页或其他本地端口 CSRF POST 操纵观测站：严格校验精确 scheme+host+port 匹配。"""
        origin = str(self.headers.get("Origin") or "").strip()
        referer = str(self.headers.get("Referer") or "").strip()
        if not origin and not referer:
            return True
        server_port = int(getattr(self.server, "server_port", DEFAULT_PORT) or DEFAULT_PORT)
        allowed = {
            ("http", "127.0.0.1", server_port),
            ("http", "localhost", server_port),
            ("http", "::1", server_port),
        }
        if self._is_remote_request():
            rcfg = _get_remote_dashboard_cfg()
            pub_norm = _normalize_origin(str(rcfg.get("public_url") or "").strip())
            if pub_norm:
                allowed.add(pub_norm)
            else:
                cfg_host = str(rcfg.get("host") or "").strip().lower()
                if cfg_host:
                    allowed.add(("https", cfg_host, 443))
                    allowed.add(("http", cfg_host, 80))
        if origin:
            return _normalize_origin(origin) in allowed
        return _normalize_origin(referer) in allowed

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._is_valid_host_header(path):
            self._send_json(403, {"ok": False, "error": "Invalid Host header"})
            return
        if path == "/api/wallpaper/interact":
            cfg_wp = load_config()
            mh_wp = memory_home(cfg_wp)
            cors = self._wallpaper_cors_headers()
            ok, st_code, err = self._check_wallpaper_auth(mh_wp)
            if not ok:
                self._send_json(st_code, {"ok": False, "error": err}, extra_headers=cors)
                return
            try:
                body_wp = self._read_body_json()
            except _PayloadTooLargeError as exc:
                self._send_json(413, {"ok": False, "error": str(exc)}, extra_headers=cors)
                return
            res_wp = handle_wallpaper_interact(mh_wp, cfg_wp, body_wp)
            self._send_json(200 if res_wp.get("ok") else 400, res_wp, extra_headers=cors)
            return
        if not self._is_allowed_local_origin():
            self._send_json(403, {"ok": False, "error": "Forbidden cross-origin request"})
            return
        if path in ("/v1/audio/transcriptions", "/audio/transcriptions", "/beta/audio/transcriptions"):
            cfg_stt = load_config()
            mh_stt = memory_home(cfg_stt)
            self._handle_numen_stt_transcriptions(mh_stt)
            return
        try:
            body = self._read_body_json()
        except _PayloadTooLargeError as exc:
            self._send_json(413, {"ok": False, "error": str(exc)})
            return

        if path == "/api/remote_auth/login":
            ip = self._remote_client_ip()
            now = time.time()
            with _REMOTE_LOGIN_LOCK:
                recent = [t for t in _REMOTE_LOGIN_FAILS.get(ip, []) if now - t < 300]
                _REMOTE_LOGIN_FAILS[ip] = recent
                if len(recent) >= 10:
                    self._send_json(429, {"ok": False, "error": "尝试次数过多，请 5 分钟后再试"})
                    return
            rcfg = _get_remote_dashboard_cfg()
            expected_pwd = str(rcfg.get("password") or "")
            given_pwd = str(body.get("password") or "").strip()
            if not expected_pwd or not given_pwd or not hmac.compare_digest(given_pwd, expected_pwd):
                with _REMOTE_LOGIN_LOCK:
                    _REMOTE_LOGIN_FAILS.setdefault(ip, []).append(now)
                self._send_json(401, {"ok": False, "error": "口令不正确"})
                return
            with _REMOTE_LOGIN_LOCK:
                _REMOTE_LOGIN_FAILS.pop(ip, None)
            xfp = str(self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
            cookie_hdr = _issue_remote_session_cookie(rcfg, is_https=(xfp == "https"))
            self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", cookie_hdr)])
            return

        if path == "/api/remote_auth/logout":
            rcfg_out = _get_remote_dashboard_cfg()
            xfp = str(self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
            sec_flag = "; Secure" if (xfp == "https" or str(rcfg_out.get("public_url") or "").strip().lower().startswith("https://")) else ""
            clear_hdr = f"{_REMOTE_AUTH_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{sec_flag}"
            self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", clear_hdr)])
            return

        if self._is_remote_request() and not self._is_remote_authenticated():
            self._send_json(401, {"ok": False, "auth_required": True, "error": "请先登录远程观测站"})
            return

        cfg = load_config()
        mh = memory_home(cfg)

        try:
            if studio_routes.handle_post(self, path, body):
                return
        except Exception as studio_exc:
            self._send_json(500, {"ok": False, "error": f"studio route error: {studio_exc}"})
            return

        if path.startswith("/fish-room/v1/"):
            fb = _get_fish_bridge(mh)
            qs = urllib.parse.parse_qs(parsed.query)
            q_tok = (qs.get("token") or [""])[0]
            if not fb.check_auth(self.headers.get("Authorization", ""), q_tok):
                self._send_json(401, {"ok": False, "code": "UNAUTHORIZED", "error": "令牌不对"})
                return
            sub_p = path[len("/fish-room/v1"):]
            if sub_p == "/chat":
                def _pet_sync(reply_txt: str, act_name: str) -> None:
                    _proxy_pet_request("api/pet/act", "POST", {"say": reply_txt, "actions": [act_name or "happy"]})

                st_code, obj = fb.handle_chat(
                    body=body,
                    chat_runner=lambda txt: run_pet_direct_chat(text=txt, images=[], source_channel="fish_home"),
                    pet_sync_fn=_pet_sync,
                )
                self._send_json(st_code, obj)
                return
            if sub_p == "/pet/state":
                st_code, obj = fb.handle_pet_state(body)
                self._send_json(st_code, obj)
                return
            if sub_p == "/pet/life-event":
                def _on_touch(action_id: str, zh_desc: str) -> None:
                    try:
                        handle_pet_interact(mh, cfg, {"kind": "pat"})
                        _proxy_pet_request(
                            "api/pet/act",
                            "POST",
                            {"say": f"💗 在鱼鱼窝里被老大{zh_desc}～", "actions": ["love" if action_id == "kiss" else "happy"]},
                        )
                        res = run_pet_direct_chat(
                            text=f"【鱼鱼窝互动】老大刚才在鱼鱼窝里{zh_desc}，自然回一句短句！",
                            images=[],
                            source_channel="fish_home",
                        )
                        if res.get("ok") and res.get("reply"):
                            fb.push_external_speak(res["reply"], origin="fish-home-touch")
                    except Exception:
                        pass

                def _on_life_feedback(ev: Dict[str, Any]) -> None:
                    try:
                        kind = str(ev.get("kind") or "")
                        action = str(ev.get("action") or "")
                        reaction = str(ev.get("reaction") or "")
                        txt = str(ev.get("text") or "").strip()
                        title = str(ev.get("title") or "鱼鱼窝动态")
                        if not txt:
                            return
                        mgr_lf = LifeStateManager(mh, cfg)
                        mgr_lf.add_mind_note(
                            source_type=f"fish_home_{kind or 'life'}",
                            source_detail=title[:60],
                            inner_note=f"【鱼鱼窝】{txt[:180]}",
                            mood_shift="happy" if kind in ("milestone", "farm", "wallet") else "amused",
                            woke_main=False,
                        )
                        # 桌宠 ↔ 鱼鱼窝动作级联动：不同鱼鱼窝喜事触发对应桌面庆祝/娇嗔动作
                        if reaction == "pickup":
                            act_tag = "pout"
                        elif reaction == "swing":
                            act_tag = "flap"
                        elif action in ("harvest", "ready", "fish-ready") or kind == "milestone":
                            act_tag = "dance"
                        elif kind in ("farm", "wallet"):
                            act_tag = "happy"
                        else:
                            act_tag = "flap"
                        _proxy_pet_request("api/pet/act", "POST", {"say": f"🏡 {txt[:48]}", "actions": [act_tag]})
                    except Exception:
                        pass

                st_code, obj = fb.handle_life_event(body, on_touch=_on_touch, on_life_feedback=_on_life_feedback)
                self._send_json(st_code, obj)
                return
            if sub_p == "/paint/draw":
                res = _generate_xiaoxi_doodle_for_easel(mh, cfg, str(body.get("prompt") or ""))
                if not res.get("ok"):
                    self._send_json(502, res)
                    return
                self._send_json(200, {"ok": True, "mime": res["mime"], "b64": res["b64"], "模型": "xiaoxi-svg-easel"})
                return
            self._send_json(404, {"ok": False, "code": "NOT_FOUND", "error": f"Unknown fish-room POST: {sub_p}"})
            return

        if path == "/api/fish_home/start":
            mgr_st = LifeStateManager(mh, cfg)
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            res = _get_fish_bridge(mh).start_room(ws_dir=ws_dir, prefs=load_self_prefs(mh), life_state=mgr_st.state)
            self._send_json(200 if res.get("ok") else 500, res)
            return

        if path == "/api/fish_home/stop":
            res = _get_fish_bridge(mh).stop_room()
            self._send_json(200 if res.get("ok") else 500, res)
            return

        if path == "/api/fish_home/photo":
            res = _get_fish_bridge(mh).look_photo(HERE / "tmp_imgs", view=str(body.get("view") or "scene"))
            self._send_json(200 if res.get("ok") else 500, res)
            return

        if path == "/api/fish_home/push_event":
            ev_type = str(body.get("type") or "proactive.speak").strip()
            txt = str(body.get("text") or "").strip()
            origin = str(body.get("origin") or "qq").strip()
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            fb = _get_fish_bridge(mh)
            if ev_type == "chat.user":
                ev = fb.push_external_user_msg(txt, origin=origin)
            elif ev_type in ("bili_done", "bili_trigger"):
                ev = fb.push_bili_event(
                    phase="trigger" if ev_type == "bili_trigger" else "done",
                    summary=txt,
                    title=str(body.get("title") or ""),
                    ws_dir=ws_dir,
                )
            elif ev_type == "doodle":
                doodles = SanctuaryStore(mh, ws_dir).list_doodles()
                ev = None
                if doodles:
                    latest = doodles[-1]
                    threading.Thread(
                        target=fb.push_doodle_to_easel,
                        args=(latest.get("svg") or "", latest.get("title") or "", latest.get("id") or ""),
                        daemon=True,
                    ).start()
                    ev = {"queued": True, "doodleId": latest.get("id")}
            else:
                ev = fb.push_external_speak(txt, origin=origin)
            self._send_json(200, {"ok": True, "event": ev})
            return

        if path == "/api/fish_home/action":
            fb = _get_fish_bridge(mh)
            kind = str(body.get("kind") or "").strip().lower()
            if kind == "farm":
                res = fb.farm_op(
                    op=str(body.get("op") or "status"),
                    item=str(body.get("item") or ""),
                    count=body.get("count"),
                    buy_missing=bool(body.get("buyMissing", True)),
                    fill=bool(body.get("fill", False)),
                    giant=bool(body.get("giant", False)),
                )
            elif kind == "pond":
                res = fb.pond_op(op=str(body.get("op") or "status"), item=str(body.get("item") or ""), count=body.get("count"))
            elif kind == "recipe":
                res = fb.query_recipe(query=str(body.get("query") or ""), detail=bool(body.get("detail", False)))
            elif kind == "go":
                res = fb.go_to(str(body.get("dest") or "indoor"))
            elif kind == "act":
                res = fb.activity_op(body.get("actId"))
            elif kind == "night_bright":
                res = fb.set_night_bright(bool(body.get("bright", True)))
            elif kind == "external_activity":
                if str(body.get("mode") or "begin").lower() == "end":
                    res = end_fish_home_activity(cooldown_sec=int(body.get("cooldownSec") or 45), label=str(body.get("label") or ""))
                else:
                    res = begin_fish_home_activity(
                        kind=str(body.get("activityKind") or "bili_watch"),
                        label=str(body.get("label") or ""),
                        duration_sec=int(body.get("durationSec") or 420),
                    )
            elif kind == "sync":
                mgr_s = LifeStateManager(mh, cfg)
                res = fb.sync_all_mirrors(ws_dir=str(cfg.get("workspace_dir") or HERE), prefs=load_self_prefs(mh), life_state=mgr_s.state)
            else:
                res = {"ok": False, "error": f"Unknown fish_home action: {kind}"}
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path in ("/v1/chat/completions", "/beta/chat/completions", "/chat/completions"):
            self._handle_numen_openai_proxy(mh, cfg, body, req_path=path)
            return

        if path in ("/v1/audio/speech", "/audio/speech"):
            self._handle_numen_tts_speech(mh, cfg, body)
            return

        if path == "/api/numen_mc/config":
            cur = nmb.load_numen_config(mh)
            old_base = str(cur.get("provider_base_url") or "https://api.deepseek.com/v1").strip()
            raw_new_key = str(body.get("provider_api_key") or "").strip()
            key_is_masked = (
                not raw_new_key
                or raw_new_key in ("***", "••••••")
                or set(raw_new_key) <= {"*", "•", "."}
                or ("***" in raw_new_key)
            )
            if "provider_base_url" in body and body["provider_base_url"] is not None:
                new_base = str(body["provider_base_url"]).strip()
                if new_base:
                    new_origin = _normalize_origin(new_base)
                    if new_origin is None:
                        self._send_json(400, {"ok": False, "error": "provider_base_url must be a valid http(s) URL"})
                        return
                    if new_origin != _normalize_origin(old_base) and key_is_masked:
                        cur["provider_api_key"] = ""
            for k in (
                "provider_base_url",
                "default_model",
                "companion_name",
                "keeper_name",
                "rcon_host",
                "mc_server_address",
                "stream_webrtc_url",
                "stream_rtsp_url",
            ):
                if k in body and body[k] is not None:
                    cur[k] = str(body[k]).strip()
            if "rcon_port" in body and body["rcon_port"] not in (None, ""):
                try:
                    cur["rcon_port"] = int(body["rcon_port"])
                except (TypeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "Invalid rcon_port"})
                    return
            if "daily_budget_rmb" in body and body["daily_budget_rmb"] is not None:
                try:
                    cur["daily_budget_rmb"] = max(0.0, float(body["daily_budget_rmb"]))
                except (TypeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "Invalid daily_budget_rmb"})
                    return
            if raw_new_key and not key_is_masked:
                cur["provider_api_key"] = raw_new_key
            if "rcon_password" in body and str(body["rcon_password"] or "").strip():
                rsec = Path(mh) / "mc_rcon_secret.txt"
                rsec.write_text(str(body["rcon_password"]).strip(), encoding="utf-8")
            nmb.save_numen_config(mh, cur)
            self._send_json(200, {"ok": True, "overview": nmb.get_numen_overview(mh)})
            return

        if path == "/api/numen_mc/tell":
            inst = str(body.get("instruction") or body.get("text") or "").strip()
            mode = str(body.get("mode") or "wake").strip().lower()
            if mode not in ("wake", "chat", "notice"):
                self._send_json(400, {"ok": False, "error": "Unsupported mode; allowed: wake, chat, notice"})
                return
            res = nmb.wake_numen_in_mc(inst, mh=mh, mode=mode)
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/numen_mc/snap":
            rtsp_url = str(body.get("rtsp") or "").strip()
            if rtsp_url and not rtsp_url.lower().startswith(("rtsp://", "rtsps://")):
                self._send_json(400, {"ok": False, "error": "rtsp must start with rtsp:// or rtsps://"})
                return
            res = nmb.capture_stream_snapshot(mh=mh, rtsp_url=rtsp_url)
            self._send_json(200 if res.get("ok") else 500, res)
            return

        if path == "/api/numen_mc/event":
            ev_body = body if isinstance(body, dict) else {}
            res = nmb.record_mc_proactive_event(mh, ev_body)
            ev_kind = str(ev_body.get("kind") or "").strip().lower()
            if ev_kind in ("owner_pat", "owner_hug", "owner_gift"):
                try:
                    mgr_mc = LifeStateManager(mh, cfg)
                    now_ts = time.time()
                    emo_map = {
                        "owner_pat": ("shy", 0.55, "在 MC 里被老大轻轻摸头了"),
                        "owner_hug": ("shy", 0.68, "在 MC 里被老大抱抱贴贴了"),
                        "owner_gift": ("happy", 0.60, str(ev_body.get("message") or "在 MC 里收到老大送的礼物啦")[:48]),
                    }
                    ek, ei, er = emo_map[ev_kind]
                    mgr_mc.emotion.push_self_emotion(ek, ei, er, source=f"mc_{ev_kind}", half_life_min=20.0, now=now_ts)
                    mgr_mc.save()
                except Exception:
                    pass
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/prefs/set":
            ok, msg, prefs = update_self_pref(
                mh,
                str(body.get("param") or ""),
                body.get("value"),
                str(body.get("reason") or "观察舱手动调整"),
                actor="master_ui",
            )
            if ok and str(body.get("param") or "") in ("quiet_start_hour", "quiet_end_hour"):
                try:
                    _get_fish_bridge(mh).sync_all_mirrors(ws_dir=str(cfg.get("workspace_dir") or HERE), prefs=prefs)
                except Exception:
                    pass
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "prefs": prefs})
            return

        if path == "/api/prefs/rollback":
            ok, msg, prefs = rollback_self_pref(mh)
            if ok:
                try:
                    _get_fish_bridge(mh).sync_all_mirrors(ws_dir=str(cfg.get("workspace_dir") or HERE), prefs=prefs)
                except Exception:
                    pass
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "prefs": prefs})
            return

        if path == "/api/thoughts/add":
            txt = str(body.get("text") or "").strip()
            delay = int(body.get("delayMin") or 30)
            if not txt:
                self._send_json(400, {"ok": False, "error": "念头内容不能为空"})
                return
            mgr = LifeStateManager(mh, cfg)
            th = mgr.add_thought(txt, source="master_ui", delay_min=delay)
            self._send_json(200, {"ok": True, "thought": th})
            return

        if path == "/api/thoughts/mark":
            tid = str(body.get("id") or "").strip()
            status = str(body.get("status") or "dropped").strip()
            mgr = LifeStateManager(mh, cfg)
            ok = mgr.mark_thought(tid, status)
            self._send_json(200 if ok else 404, {"ok": ok})
            return

        if path == "/api/taste":
            action = str(body.get("action") or "").strip().lower()
            term = str(body.get("term") or "").strip()
            if not term:
                self._send_json(400, {"ok": False, "error": "关键词不能为空"})
                return
            aliases = body.get("aliases") if isinstance(body.get("aliases"), list) else None
            if action == "like":
                w = float(body.get("weight") or 0.9)
                upsert_like(mh, term, weight=w, source="dashboard", aliases=aliases)
            elif action == "dislike":
                upsert_dislike(mh, term, source="dashboard", aliases=aliases)
            elif action == "remove":
                remove_taste(mh, term)
            else:
                self._send_json(400, {"ok": False, "error": f"不支持的操作: {action}"})
                return
            self._send_json(200, {"ok": True, "taste": load_taste(mh)})
            return

        if path == "/api/draw":
            prompt_txt = str(body.get("prompt") or "").strip()
            mode = str(body.get("mode") or "self").strip().lower()
            style = str(body.get("style") or "anime").strip().lower()
            aspect = str(body.get("aspect") or "1:1").strip()
            res = generate_painting(
                prompt_txt,
                cfg,
                mode=mode,
                style=style,
                aspect_ratio=aspect,
                source="draw_image",
            )
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/interests/update":
            action = str(body.get("action") or "").strip().lower()
            kw = str(body.get("keyword") or "").strip()
            if not kw:
                self._send_json(400, {"ok": False, "error": "关键词不能为空"})
                return
            mgr = LifeStateManager(mh, cfg)
            if action == "add":
                tier_mode = "core" if str(body.get("tier") or "").lower() == "core" else "master_ui"
                mgr.propose_interest(kw, source=tier_mode, force=True)
                mgr.state["updated_at"] = time.time()
                mgr.save()
            elif action == "remove":
                mgr.remove_interest(kw)
            self._send_json(
                200,
                {
                    "ok": True,
                    "interest_anchors": mgr.state["interest_anchors"],
                    "coreInterests": mgr.state.get("core_interests") or [],
                    "dynamicInterests": mgr.state.get("dynamic_interests") or [],
                },
            )
            return

        if path == "/api/control/vitals_adjust":
            mgr = LifeStateManager(mh, cfg)
            for key, (lo, hi) in (
                ("energy", (5.0, 100.0)),
                ("social_battery", (5.0, 100.0)),
                ("boredom", (0.0, 96.0)),
                ("valence", (-0.8, 0.9)),
            ):
                if key in body and body[key] is not None:
                    mgr.state[key] = round(_clamp(float(body[key]), lo, hi), 2)
            if "consecutive_perfunctory" in body:
                mgr.state["consecutive_perfunctory"] = max(0, int(body["consecutive_perfunctory"]))
            if "proactive_backoff_mult" in body:
                mgr.state["proactive_backoff_mult"] = round(_clamp(float(body["proactive_backoff_mult"]), 1.0, 4.0), 2)
            now_edit = time.time()
            mgr.state["manual_vitals_ts"] = now_edit
            mgr.state["updated_at"] = now_edit
            mgr.save()
            self._send_json(200, {"ok": True, "lifeState": mgr.state})
            return

        if path == "/api/control/sleep_toggle":
            mgr = LifeStateManager(mh, cfg)
            action = str(body.get("action") or "").strip().lower()
            if not action:
                action = "wake" if mgr.state.get("sleep_state") == "sleeping" else "sleep"
            if action == "sleep":
                hrs = body.get("hours")
                info = mgr.enter_sleep(
                    hours=float(hrs) if hrs is not None else None,
                    reason=str(body.get("reason") or "老大在观察舱安排休息回血"),
                )
            else:
                info = mgr.wake_up(reason=str(body.get("reason") or "老大在观察舱叫醒了小汐"))
            self._send_json(200, {"ok": True, **info, "lifeState": mgr.state})
            return

        if path == "/api/control/check_proactive_gate":
            mgr = LifeStateManager(mh, cfg)
            should_check, mode, due_ths, obj_trig = mgr.evaluate_proactive_rules(
                max_unanswered=int(cfg.get("proactive_max_unanswered", 2)),
                min_idle_sec=int(cfg.get("proactive_min_idle_sec", 300)),
            )
            gate_wake = False
            run_gm = bool(body.get("runGateModel", False))
            if should_check and run_gm:
                agy_bin = "" if is_gemini_api_backend(cfg) else find_agy_bin()
                gate_wake, obj_trig = asyncio.run(
                    mgr.flash_proactive_gate(
                        agy_bin=agy_bin,
                        model=str(cfg.get("gate_model", "gemini-3.5-flash-lite")),
                        mode=mode,
                        objective_trigger=obj_trig,
                        due_thoughts=due_ths,
                        cwd=str(cfg.get("workspace_dir") or HERE),
                        proc_env=_live_proxy_env(cfg),
                    )
                )
            if bool(body.get("recordTick", False)):
                stage = "gate_wake" if (should_check and run_gm and gate_wake) else ("gate_skip" if should_check else "rule_skip")
                mgr.record_tick(stage, mode, f"[手动探针] {obj_trig}")
            self._send_json(
                200,
                {
                    "ok": True,
                    "shouldCheckGate": should_check,
                    "mode": mode,
                    "objectiveTrigger": obj_trig,
                    "dueThoughts": due_ths,
                    "gateModelWake": gate_wake if run_gm else None,
                },
            )
            return

        if path == "/api/control/trigger_stimulus":
            kind = str(body.get("kind") or "soul_replay").strip()
            mgr = LifeStateManager(mh, cfg)
            stimuli: List[Dict[str, str]] = []
            if kind == "soul_replay":
                mem = sample_soul_memory(
                    soul_db_path(cfg),
                    soul_scope(cfg),
                    list(mgr.state.get("recent_replayed_ids") or []),
                )
                if mem:
                    rec_ids = list(mgr.state.get("recent_replayed_ids") or [])
                    rec_ids.append(mem["id"])
                    mgr.state["recent_replayed_ids"] = rec_ids[-30:]
                    mgr.save()
                    stimuli.append({"type": "soul_replay", "title": f"记忆闪回（{mem['kind']}）", "detail": mem["claim"]})
            elif kind == "bili_delta":
                fresh, new_bvids = fetch_bilibili_delta(
                    list(mgr.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS),
                    list(mgr.state.get("seen_bvids") or []),
                    memory_home=mh,
                )
                if new_bvids:
                    seen = list(mgr.state.get("seen_bvids") or [])
                    seen.extend(new_bvids)
                    mgr.state["seen_bvids"] = seen[-100:]
                    mgr.save()
                if fresh:
                    lines = [
                        f"- [{v['bvid']}] [{v['source']}]"
                        + (f" 🎯[刚好命中老大喜好: {v['matchedLikes']}]" if v.get("matchedLikes") else "")
                        + f" {v['title']}（UP主：{v['owner']}）"
                        for v in fresh
                    ]
                    stimuli.append({"type": "bili_delta", "title": f"B站随缘刷到 {len(fresh)} 个新视频", "detail": "\n".join(lines)})
            elif kind == "bili_watch":
                req_bvid = extract_bvid(str(body.get("bvid") or ""), resolve_short=True)
                if not req_bvid:
                    fresh, _ = fetch_bilibili_delta(
                        list(mgr.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS),
                        list(mgr.state.get("watched_bvids") or []),
                        memory_home=mh,
                    )
                    if fresh:
                        req_bvid = fresh[0]["bvid"]
                if not req_bvid:
                    self._send_json(200, {"ok": False, "error": "暂未挑到新视频"})
                    return
                b_info = prepare_bili_context(req_bvid, DEFAULT_CACHE_DIR, download_mp4=True)
                if not b_info.get("ok"):
                    self._send_json(200, {"ok": False, "error": b_info.get("error") or "拉取视频失败"})
                    return
                mgr.mark_bili_watched(req_bvid)
                ws_dir = str(cfg.get("workspace_dir") or HERE)
                b_title_short = str(b_info.get("title") or req_bvid)[:16]
                begin_fish_home_activity("bili_watch", label=f"在书房看《{b_title_short}》", duration_sec=420)
                try:
                    _get_fish_bridge(mh).push_bili_event(
                        phase="trigger",
                        summary=f"老大点播了一期 B 站视频《{str(b_info.get('title') or req_bvid)[:48]}》，去书房电脑前看看！",
                        title=b_title_short,
                        ws_dir=ws_dir,
                        manage_lock=False,
                    )
                except Exception:
                    pass
                b_block = format_bili_context_block(b_info)
                w_prompt = (
                    f"[观察舱点播看片学习 · {req_bvid}]\n"
                    f"{b_block}\n\n"
                    "请结合画面与原声观看视频，看完后严格只输出一行合法 JSON：\n"
                    '{"watch_note":"一两句真实观后感/吐槽","learned":"学到或记住的要点（存入dsh-soul）","new_thought":"可选挂起念头或空","new_interest":"默认留空；仅限2~6字泛化品类短词，严禁填视频标题"}'
                )
                w_resp = ""
                try:
                    if is_gemini_api_backend(cfg):
                        mp4_p = str(b_info.get("mp4Path") or "").strip() if not b_info.get("longDigest") else ""
                        sheet_p = str(b_info.get("contactSheetPath") or "").strip() if b_info.get("longDigest") else ""
                        media_att = [mp4_p] if mp4_p else ([sheet_p] if sheet_p else None)
                        g_w = call_gemini_oneshot_sync(
                            w_prompt,
                            cfg,
                            model=str(cfg.get("model") or "gemini-4-hydrogen"),
                            expect_json=True,
                            enable_search=False,
                            extra_media_paths=media_att,
                            source="bili_watch",
                            note=req_bvid,
                            timeout_sec=120.0,
                            max_output_tokens=4096,
                        )
                        w_resp = str(g_w.get("text") or "").strip()
                    else:
                        from agy_acp_client import run_agy_oneshot_sync

                        mp4_p = str(b_info.get("mp4Path") or "").strip() if not b_info.get("longDigest") else ""
                        sheet_p = str(b_info.get("contactSheetPath") or "").strip() if b_info.get("longDigest") else ""
                        media_att = [mp4_p] if mp4_p else ([sheet_p] if sheet_p else None)
                        a_w = run_agy_oneshot_sync(
                            w_prompt,
                            cfg,
                            tier="strong",
                            expect_json=True,
                            extra_media_paths=media_att,
                            source="bili_watch",
                            note=req_bvid,
                            timeout_sec=140.0,
                            lane="bili",
                        )
                        w_resp = str(a_w.get("text") or "").strip()
                finally:
                    end_fish_home_activity(cooldown_sec=45)
                pw: Dict[str, Any] = {}
                wm = re.search(r"\{[\s\S]*\}", w_resp)
                if wm:
                    try:
                        pw = json.loads(wm.group(0))
                    except Exception:
                        pw = {}
                watch_note = str(pw.get("watch_note") or w_resp or "看完了这条视频").strip()[:240]
                learned = str(pw.get("learned") or watch_note).strip()[:320]
                note_obj = mgr.add_mind_note(
                    source_type="bili_watch",
                    source_detail=f"{b_info.get('title', '')} ({req_bvid})",
                    inner_note=watch_note,
                    mood_shift="curious",
                    thought_added=str(pw.get("new_thought") or ""),
                    interest_added=str(pw.get("new_interest") or ""),
                    woke_main=False,
                )
                if learned:
                    _record_dashboard_soul(
                        cfg, "小汐(观察舱看片)",
                        f"[观察舱看B站视频 {req_bvid}: 《{b_info.get('title', '')}》 UP主:{b_info.get('owner', '')}]",
                        learned,
                    )
                SanctuaryStore(mh, str(cfg.get("workspace_dir") or HERE)).add_bili_watch(
                    bvid=req_bvid,
                    title=str(b_info.get("title") or req_bvid),
                    owner=str(b_info.get("owner") or ""),
                    url=str(b_info.get("url") or f"https://www.bilibili.com/video/{req_bvid}"),
                    pic=str(b_info.get("pic") or ""),
                    tname=str(b_info.get("tname") or ""),
                    duration_sec=int(b_info.get("durationSec") or 0),
                    views=int(b_info.get("views") or 0),
                    watch_note=watch_note,
                    learned=learned,
                    source="观察舱点播",
                    watched_mp4=bool(b_info.get("mp4Path") or b_info.get("longDigest")),
                    shared_qq=False,
                )
                mgr.record_tick("bili_watch", "bili_watch", f"[点播看片] {req_bvid}: {watch_note[:48]}")
                try:
                    _get_fish_bridge(mh).push_bili_event(
                        phase="done",
                        summary=f"刚看完 B 站《{str(b_info.get('title') or req_bvid)[:48]}》：{watch_note}",
                        title=str(b_info.get("title") or req_bvid),
                        ws_dir=str(cfg.get("workspace_dir") or HERE),
                    )
                except Exception:
                    pass
                self._send_json(200, {"ok": True, "video": b_info, "learned": learned, "result": {"note": note_obj}})
                return
            elif kind == "github_delta":
                repos, new_names = fetch_github_delta(
                    list(mgr.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS),
                    list(mgr.state.get("seen_repos") or []),
                )
                if new_names:
                    sr = list(mgr.state.get("seen_repos") or [])
                    sr.extend(new_names)
                    mgr.state["seen_repos"] = sr[-120:]
                    mgr.save()
                if repos:
                    lines = [f"- [{r['bucket']}] {r['full_name']} (★{r['stars']}): {r['desc']}" for r in repos]
                    stimuli.append({"type": "github_delta", "title": f"GitHub 实用雷达 ({len(repos)} 个)", "detail": "\n".join(lines)})
            elif kind == "weather":
                w = fetch_nanjing_weather()
                if w:
                    mgr.state["latest_weather"] = w
                    mgr.save()
                    stimuli.append({
                        "type": "weather",
                        "title": f"本地天气 · {w.get('summary')}",
                        "detail": f"本地当前 {w.get('weather')}，{w.get('temp_c')}°C（体感 {w.get('feels_c')}°C）。",
                    })
            elif kind == "group_lurk":
                sample_txt = str(body.get("text") or "[群聊] 群友A: 今晚吃什么好\n[群聊] 哈基米: 我先蹲个大白饭").strip()
                stimuli.append({"type": "group_lurk", "title": "群聊暗中吃瓜", "detail": sample_txt})

            if not stimuli:
                self._send_json(200, {"ok": False, "error": "本次未抓到新刺激增量"})
                return

            agy_bin = "" if is_gemini_api_backend(cfg) else find_agy_bin()
            res = asyncio.run(
                mgr.run_subconscious_reaction(
                    agy_bin=agy_bin,
                    model=str(cfg.get("gate_model", "gemini-3.5-flash-lite")),
                    stimuli=stimuli,
                    due_thoughts=[],
                    allow_wake_main=False,
                    cwd=str(cfg.get("workspace_dir") or HERE),
                    proc_env=_live_proxy_env(cfg),
                )
            )
            note_obj = res.get("note")
            if not note_obj:
                self._send_json(200, {"ok": False, "error": "小脑本次未吐出有效内心想法，请稍后再试"})
                return
            mgr.record_tick("mind_note", kind, f"[手动刺激] {note_obj.get('inner_note')}")
            self._send_json(200, {"ok": True, "stimuli": stimuli, "result": res})
            return

        if path == "/api/ponder/add":
            mgr = LifeStateManager(mh, cfg)
            topic = str(body.get("topic") or "").strip()
            ctx = str(body.get("context") or "").strip()
            item = mgr.enqueue_ponder_item(topic, context=ctx, source="dashboard")
            if not item:
                self._send_json(400, {"ok": False, "error": "主题为空或已在待琢磨队列中"})
                return
            self._send_json(200, {"ok": True, "item": item, "ponderQueue": mgr.state.get("ponder_queue")})
            return

        if path == "/api/ponder/mark":
            mgr = LifeStateManager(mh, cfg)
            pid = str(body.get("id") or "")
            status = str(body.get("status") or "dropped")
            ok = mgr.mark_ponder_item(pid, status, progress_note=str(body.get("progressNote") or ""))
            self._send_json(200, {"ok": ok, "ponderQueue": mgr.state.get("ponder_queue")})
            return

        if path == "/api/todos/add":
            mgr = LifeStateManager(mh, cfg)
            text = str(body.get("text") or "").strip()
            item = mgr.add_todo(text, source="master_ui", note=str(body.get("note") or ""))
            if not item:
                self._send_json(400, {"ok": False, "error": "内容为空"})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "merged": bool(item.get("merged")),
                    "item": item,
                    "todoList": mgr.state.get("todo_list"),
                },
            )
            return

        if path == "/api/todos/dedupe":
            mgr = LifeStateManager(mh, cfg)
            res = mgr.dedupe_open_todos()
            self._send_json(
                200,
                {
                    "ok": True,
                    "mergedCount": int(res.get("merged_count") or 0),
                    "remainingOpen": int(res.get("remaining_open") or 0),
                    "merges": res.get("merges") or [],
                    "todoList": mgr.state.get("todo_list"),
                },
            )
            return

        if path == "/api/memory_v2/l0/add":
            try:
                store = L0CoreMemoryStore(mh)
                doc = store.add_item(
                    str(body.get("category") or "master_profile"),
                    str(body.get("text") or ""),
                    actor="master_ui",
                    reason=str(body.get("reason") or "面板新增 L0 记忆"),
                )
                self._send_json(200, {"ok": True, "l0": doc, "snapshots": store.list_snapshots(20)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/memory_v2/l0/update":
            try:
                store = L0CoreMemoryStore(mh)
                doc = store.update_item(
                    str(body.get("id") or ""),
                    text=body.get("text"),
                    category=body.get("category"),
                    actor="master_ui",
                )
                self._send_json(200, {"ok": True, "l0": doc, "snapshots": store.list_snapshots(20)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/memory_v2/l0/delete":
            try:
                store = L0CoreMemoryStore(mh)
                doc = store.delete_item(str(body.get("id") or ""), actor="master_ui")
                self._send_json(200, {"ok": True, "l0": doc, "snapshots": store.list_snapshots(20)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/memory_v2/l0/rollback":
            try:
                store = L0CoreMemoryStore(mh)
                doc = store.rollback(str(body.get("snapshot_id") or body.get("snapshotId") or ""))
                self._send_json(200, {"ok": True, "l0": doc, "snapshots": store.list_snapshots(20)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/memory_v2/pending/resolve":
            try:
                store = L0CoreMemoryStore(mh)
                res = store.resolve_pending(str(body.get("id") or ""), accept=bool(body.get("accept")))
                res["snapshots"] = store.list_snapshots(20)
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/memory_v2/node/retire":
            res = retire_node(
                soul_db_path(cfg),
                str(body.get("id") or ""),
                scope=soul_scope(cfg),
                reason=str(body.get("reason") or "dashboard_manual"),
            )
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/memory_v2/node/restore":
            res = restore_node(soul_db_path(cfg), str(body.get("id") or ""), scope=soul_scope(cfg))
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/memory_v2/node/promote_l0":
            try:
                store = L0CoreMemoryStore(mh)
                doc = store.add_item(
                    str(body.get("category") or "master_profile"),
                    str(body.get("text") or ""),
                    actor="promote_from_l1",
                    reason=f"从 L1 节点 {str(body.get('id') or '')[:10]} 提炼进 L0",
                )
                self._send_json(200, {"ok": True, "l0": doc, "snapshots": store.list_snapshots(20)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/memory_v2/sleep_run":
            try:
                use_llm = bool(body.get("use_llm", body.get("useLlm", False)))
                rep = run_sleep_consolidation(
                    db_path=soul_db_path(cfg),
                    scope=soul_scope(cfg),
                    memory_home=mh,
                    ollama_url=str(cfg.get("gate_ollama_url") or "http://127.0.0.1:11434"),
                    gate_model=str(cfg.get("gate_model") or "gemini-3.8-flash-low"),
                    use_llm=use_llm,
                    cwd=str(cfg.get("workspace_dir") or HERE),
                    proc_env=_live_proxy_env(cfg),
                )
                ov = get_memory_v2_overview(db_path=soul_db_path(cfg), scope=soul_scope(cfg), memory_home=mh)
                self._send_json(200, {"ok": True, "report": rep, "overview": ov})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/todos/mark":
            mgr = LifeStateManager(mh, cfg)
            tid = str(body.get("id") or "")
            action = str(body.get("action") or "done").lower()
            if action == "remove":
                ok = mgr.remove_todo(tid)
            else:
                ok = mgr.mark_todo(tid, done=(action == "done"))
            self._send_json(200, {"ok": ok, "todoList": mgr.state.get("todo_list")})
            return

        if path == "/api/github_collection/star":
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            fn = str(body.get("fullName") or body.get("full_name") or "").strip()
            starred_val = body.get("starred") if "starred" in body else None
            item = store.toggle_github_star(fn, starred=starred_val)
            if not item:
                self._send_json(404, {"ok": False, "error": f"未找到项目：{fn}"})
                return
            self._send_json(200, {"ok": True, "item": item})
            return

        if path == "/api/github_collection/delete":
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            fn = str(body.get("fullName") or body.get("full_name") or "").strip()
            ok = store.remove_github_discovery(fn)
            self._send_json(200, {"ok": ok, "fullName": fn})
            return

        if path == "/api/github_collection/to_todo":
            mgr = LifeStateManager(mh, cfg)
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            fn = str(body.get("fullName") or body.get("full_name") or "").strip()
            found = next((x for x in store.list_github() if str(x.get("full_name") or "").lower() == fn.lower()), None)
            if not found:
                self._send_json(404, {"ok": False, "error": f"未找到项目：{fn}"})
                return
            url = str(found.get("url") or f"https://github.com/{fn}")
            brief = str(found.get("summary") or found.get("takeaway") or "")[:120]
            td = mgr.add_todo(f"查看 GitHub {fn}", source="master_ui", note=f"{url} ，{brief}" if brief else url)
            self._send_json(
                200,
                {
                    "ok": bool(td),
                    "merged": bool(td and td.get("merged")),
                    "todo": td,
                },
            )
            return

        if path == "/api/github_collection/refresh_meta":
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            target_fn = str(body.get("fullName") or body.get("full_name") or "").strip()
            all_gh = list(reversed(store.list_github()))
            if target_fn:
                targets = [x for x in all_gh if str(x.get("full_name") or "").lower() == target_fn.lower()]
            else:
                # 优先补全还没有语言/主题标签的条目，单次最多刷 8 个避免触发 GitHub 匿名速率限制
                targets = [x for x in all_gh if not x.get("language") and not (x.get("topics") or [])][:8]
                if not targets:
                    targets = all_gh[:5]
            updated = 0
            errors = []
            for x in targets:
                fn = str(x.get("full_name") or "")
                meta = fetch_github_repo_meta(fn, timeout_sec=6.0)
                if meta.get("ok"):
                    store.enrich_github_meta(
                        fn,
                        {
                            "stars": meta.get("stars"),
                            "forks": meta.get("forks"),
                            "language": meta.get("language") or "Other",
                            "topics": meta.get("topics") or [],
                            "owner_avatar": meta.get("owner_avatar") or "",
                            "pushed_at": meta.get("pushed_at") or "",
                            "url": meta.get("url") or f"https://github.com/{fn}",
                        },
                    )
                    updated += 1
                else:
                    errors.append(f"{fn}: {meta.get('error')}")
            self._send_json(200, {"ok": True, "updated": updated, "checked": len(targets), "errors": errors[:3]})
            return

        if path == "/api/control/trigger_activity":
            kind = str(body.get("kind") or "doodle").strip().lower()
            mgr = LifeStateManager(mh, cfg)
            ws_dir = str(cfg.get("workspace_dir") or HERE)
            store = SanctuaryStore(mh, ws_dir)
            timeline_hdr = mgr.build_timeline_header(is_master=True, msg_type="private")
            share_th = mgr.get_share_threshold()

            if kind == "github_read":
                raw_repo = str(body.get("repo") or "").strip()
                req_repo = normalize_github_repo(raw_repo) if raw_repo else ""
                if raw_repo and not req_repo:
                    self._send_json(200, {"ok": False, "error": "请输入有效的 GitHub 仓库名（owner/repo）或完整 GitHub 链接"})
                    return
                if not req_repo:
                    repos, _ = fetch_github_delta(
                        list(mgr.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS),
                        list(mgr.state.get("read_repos") or []),
                        max_items=3,
                    )
                    if repos:
                        req_repo = repos[0]["full_name"]
                if not req_repo:
                    self._send_json(200, {"ok": False, "error": "暂未抓到新的合适 GitHub 项目"})
                    return
                gh_info = fetch_github_readme(req_repo, max_chars=3600)
                if not gh_info.get("ok"):
                    self._send_json(200, {"ok": False, "error": gh_info.get("error") or "README 拉取失败"})
                    return
                req_repo = str(gh_info.get("full_name") or req_repo)
                rlist = list(mgr.state.get("read_repos") or [])
                if req_repo not in rlist:
                    rlist.append(req_repo)
                mgr.state["read_repos"] = rlist[-120:]
                mgr.save()
                gh_prompt = (
                    f"[观察舱 · GitHub 只读浏览 {req_repo}]\n{timeline_hdr}\n"
                    f"项目：{gh_info.get('full_name')} (★{gh_info.get('stars')}) | {gh_info.get('url')}\n"
                    f"简介：{gh_info.get('desc')}\n\nREADME 节选（严格只读总结）：\n{gh_info.get('readme')}\n\n"
                    '严格只输出一行合法 JSON：{"bucket":"大肥鱼生态|小汐相关|AI前沿","summary":"项目是干嘛的","takeaway":"实用启发","learned":"记忆一句话","share_urge":0.55}'
                )
                begin_fish_home_activity("github_read", label=f"在书房看 {req_repo[:20]}", duration_sec=300)
                try:
                    raw_resp = _run_agy_oneshot(gh_prompt, cfg, source="github_read")
                finally:
                    end_fish_home_activity(cooldown_sec=45)
                parsed = parse_json_obj(raw_resp)
                disc = store.add_github_discovery(
                    full_name=req_repo,
                    stars=int(gh_info.get("stars") or 0),
                    bucket=str(parsed.get("bucket") or "AI前沿"),
                    url=str(gh_info.get("url") or f"https://github.com/{req_repo}"),
                    summary=str(parsed.get("summary") or gh_info.get("desc") or ""),
                    takeaway=str(parsed.get("takeaway") or raw_resp or ""),
                    share_urge=float(parsed.get("share_urge") or 0.0),
                    language=str(gh_info.get("language") or ""),
                    topics=gh_info.get("topics") or [],
                    learned=str(parsed.get("learned") or ""),
                    source="观察舱点读" if raw_repo else "雷达自逛",
                    owner_avatar=str(gh_info.get("owner_avatar") or ""),
                    forks=int(gh_info.get("forks") or 0),
                    pushed_at=str(gh_info.get("pushed_at") or ""),
                )
                mgr.add_mind_note("github_read", req_repo, f"浏览了 {req_repo}：{disc['takeaway'][:140]}", "curious")
                if parsed.get("learned"):
                    _record_dashboard_soul(cfg, "小汐(GitHub雷达)", f"[GitHub {req_repo}]", str(parsed["learned"]))
                mgr.record_tick("github_read", req_repo, f"[手动GitHub] {req_repo}: {disc['takeaway'][:45]}")
                self._send_json(200, {"ok": True, "kind": "github_read", "discovery": disc})
                return

            slot_kind, payload = select_deep_activity_slot(mgr, store, force_kind=kind)
            prompt = build_activity_prompt(
                slot_kind=slot_kind,
                payload=payload,
                timeline_hdr=timeline_hdr,
                mood_label=mgr.mood_label(),
                share_threshold=share_th,
                allow_qq=False,
            )
            if not prompt:
                self._send_json(400, {"ok": False, "error": f"不支持的活动类型: {kind}"})
                return
            begin_fish_home_activity(slot_kind, duration_sec=360)
            try:
                raw_resp = _run_agy_oneshot(prompt, cfg)
            finally:
                end_fish_home_activity(cooldown_sec=45)
            parsed = parse_json_obj(raw_resp)
            res = apply_activity_result(slot_kind, payload, mgr, store, parsed, raw_resp)
            if slot_kind == "doodle" and res.get("ok"):
                doodles = store.list_doodles()
                if doodles:
                    latest_dd = doodles[-1]
                    fb_dd = _get_fish_bridge(mh)
                    threading.Thread(
                        target=fb_dd.push_doodle_to_easel,
                        args=(latest_dd.get("svg") or "", latest_dd.get("title") or "", latest_dd.get("id") or ""),
                        daemon=True,
                    ).start()
            if res.get("learned"):
                learned_txt = str(res["learned"]).strip()
                _record_dashboard_soul(cfg, f"小汐({slot_kind})", f"[观察舱活动:{slot_kind}]", learned_txt)
                if slot_kind in ("diary", "toy", "doodle", "weekly_reflection"):
                    try:
                        insert_clean_l1_fact(
                            soul_db_path(cfg),
                            learned_txt,
                            kind="progress",
                            scope=soul_scope(cfg),
                            source=f"activity_{slot_kind}",
                            session=f"activity:{slot_kind}",
                            ollama_url=str(cfg.get("gate_ollama_url") or "http://127.0.0.1:11434"),
                        )
                    except Exception:
                        pass
            mgr.record_tick("activity", slot_kind, f"[手动活动] {res.get('summary') or slot_kind}")
            self._send_json(200, {"ok": bool(res.get("ok")), **res})
            return

        if path == "/api/control/reset_session":
            target = str(body.get("target") or "").strip().lower()
            if target not in ("web", "qq"):
                self._send_json(400, {"ok": False, "error": "target must be 'web' or 'qq'"})
                return
            if target == "web":
                with _SESSIONS_FILE_LOCK:
                    if WEB_SESSIONS_PATH.is_file():
                        try:
                            WEB_SESSIONS_PATH.unlink()
                        except OSError:
                            _atomic_write_json(WEB_SESSIONS_PATH, {})
                if is_gemini_api_backend(cfg):
                    GeminiSessionStore(mh).reset_session("web_tester")
                self._send_json(200, {"ok": True, "message": "已重置网页试聊会话"})
                return
            with _SESSIONS_FILE_LOCK:
                if SESSIONS_PATH.is_file():
                    _atomic_write_json(SESSIONS_PATH, {})
            if is_gemini_api_backend(cfg):
                gs = GeminiSessionStore(mh)
                for k in list(gs.list_session_ids().keys()):
                    if k not in ("web_tester", "desktop_pet_master"):
                        gs.reset_session(k)
            self._send_json(200, {"ok": True, "message": "已清空 QQ 会话历史，下一轮将注入最新 dsh-soul 记忆骨架开启新对话"})
            return

        if path == "/api/pet/chat":
            res = run_pet_direct_chat(
                text=str(body.get("text") or ""),
                images=body.get("images") if isinstance(body.get("images"), list) else [],
            )
            self._send_json(200, res)
            return

        if path == "/api/pet/interact":
            res = handle_pet_interact(mh, cfg, body)
            self._send_json(200, res)
            return

        if path.startswith("/api/pet/proxy/"):
            raw_sub = path[len("/api/pet/proxy/"):]
            if not _is_safe_pet_proxy_sub(raw_sub):
                self._send_json(403, {"ok": False, "error": "Forbidden pet proxy path"})
                return
            st_code, obj = _proxy_pet_request(raw_sub, method="POST", payload=body, timeout=15.0)
            self._send_json(st_code, obj)
            return

        if path == "/api/memes/update":
            mid = str(body.get("id") or "").strip()
            if not mid:
                self._send_json(400, {"ok": False, "error": "缺少表情包 id"})
                return
            sc_raw = body.get("scenarios")
            sc_list = None
            if isinstance(sc_raw, list):
                sc_list = [str(x).strip() for x in sc_raw if str(x).strip()]
            elif isinstance(sc_raw, str):
                sc_list = [x.strip() for x in re.split(r"[,，、\s]+", sc_raw) if x.strip()]
            updated = update_meme_entry(
                mid,
                memory_home=mh,
                enabled=body.get("enabled") if "enabled" in body else None,
                desc=body.get("desc") if "desc" in body else None,
                use=body.get("use") if "use" in body else None,
                scenarios=sc_list,
            )
            if not updated:
                self._send_json(404, {"ok": False, "error": f"未找到表情包: {mid}"})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "meme": {**updated, "url": _meme_to_url(str(updated.get("file") or ""), mh)},
                    "stats": get_meme_stats(mh),
                },
            )
            return

        if path == "/api/memes/sync_aigengtu":
            sres = sync_aigengtu_index(memory_home=mh, delay_sec=0.22)
            if not sres.get("ok"):
                self._send_json(502, sres)
                return
            doc = sync_unified_catalog(memory_home=mh)
            vres = backfill_meme_vectors(
                memory_home=mh,
                ollama_url=str(cfg.get("gate_ollama_url") or "http://127.0.0.1:11434"),
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "sync": sres,
                    "vectors": vres,
                    "total": doc.get("total"),
                    "stats": get_meme_stats(mh),
                },
            )
            return

        if path == "/api/memes/render_template":
            tpl = str(body.get("template") or "sign").strip()
            txt = str(body.get("text") or "").strip()
            uin = str(body.get("avatar_uin") or (cfg.get("master_uins") or [100000001])[0]).strip()
            res = render_animated_template(tpl, txt, memory_home=mh, avatar_uin=uin)
            if res.get("ok") and res.get("path"):
                res["url"] = _meme_to_url(str(res["path"]), mh)
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/control/test_chat":
            res = run_web_test_chat(
                text=str(body.get("text") or ""),
                dry_run=bool(body.get("dryRun", False)),
                msg_type=str(body.get("msgType") or "private"),
                is_master=bool(body.get("isMaster", True)),
                is_bot=bool(body.get("isBot", False)),
                reset=bool(body.get("reset", False)),
            )
            self._send_json(200, res)
            return

        if path.startswith("/api/tieba/"):
            import tieba_dashboard_api as _tb_api

            if _tb_api.handle_post(self, path, body, cfg, mh):
                return

        if path == "/api/duo/wake_mode":
            import duo_hub as _dhub

            mode = str(body.get("mode") or "").strip().lower()
            if mode not in _dhub.WAKE_MODES:
                self._send_json(400, {"ok": False, "error": f"invalid wake mode; allowed: {', '.join(_dhub.WAKE_MODES)}"})
                return
            _dhub.set_wake_mode(mode)
            ov = _dhub.get_duo_overview()
            ov["ok"] = True
            self._send_json(200, ov)
            return

        if path == "/api/duo/reset_fuse":
            import duo_hub as _dhub

            _dhub.reset_fuse()
            ov = _dhub.get_duo_overview()
            ov["ok"] = True
            self._send_json(200, ov)
            return

        if path == "/api/duo/fridge_note":
            import duo_hub as _dhub

            txt = str(body.get("text") or "").strip()
            author = str(body.get("author") or "master").strip()[:32]
            if not txt:
                self._send_json(400, {"ok": False, "error": "留言内容不能为空"})
                return
            with _dhub.DuoHub() as _h:
                note = _h.add_fridge_note(author, txt[:200])
            self._send_json(200, {"ok": True, "note": note, "overview": _dhub.get_duo_overview()})
            return

        if path == "/api/duo/trip/propose":
            import duo_hub as _dhub

            dest = str(body.get("destination") or "").strip()
            plan = str(body.get("plan") or f"周末去{dest}逛吃打卡").strip()
            if not dest:
                self._send_json(400, {"ok": False, "error": "目的地不能为空"})
                return
            with _dhub.DuoHub() as _h:
                tr = _h.propose_weekend_trip(dest, plan, ask_master=True)
            self._send_json(200, {"ok": True, "trip": tr, "overview": _dhub.get_duo_overview()})
            return

        if path == "/api/duo/trip/approve":
            import duo_hub as _dhub

            tid = str(body.get("trip_id") or "").strip()
            approved = bool(body.get("approved", True))
            with _dhub.DuoHub() as _h:
                if not tid:
                    at = _h.get_active_trip()
                    tid = str((at or {}).get("trip_id") or "")
                if not tid:
                    self._send_json(400, {"ok": False, "error": "没有待审批的行程"})
                    return
                tr = _h.approve_weekend_trip(tid, approved=approved)
            self._send_json(200, {"ok": True, "trip": tr, "overview": _dhub.get_duo_overview()})
            return

        if path == "/api/slang/add":
            import meme_harvester as _mh

            term = str(body.get("term") or "").strip()
            defn = str(body.get("definition") or "").strip()
            gid = str(body.get("group_id") or "master_global").strip()
            if not term or not defn:
                self._send_json(400, {"ok": False, "error": "词条与释义不能为空"})
                return
            res_s = _mh.add_group_slang(gid, term, defn, memory_home=mh)
            self._send_json(200, {"ok": True, "result": res_s})
            return

        if path == "/api/slang/harvest":
            import meme_harvester as _mh

            title = str(body.get("title") or "").strip()
            if not title:
                self._send_json(400, {"ok": False, "error": "请输入萌娘百科词条名"})
                return
            res_h = _mh.harvest_from_moegirl(title, memory_home=mh)
            self._send_json(200 if res_h.get("ok") else 400, res_h)
            return

        if path == "/api/slang/review":
            import meme_harvester as _mh

            rid = int(body.get("review_id") or 0)
            act = str(body.get("action") or "approve").strip().lower()
            if rid <= 0 or act not in ("approve", "reject"):
                self._send_json(400, {"ok": False, "error": "参数无效"})
                return
            res_r = _mh.resolve_review_item(rid, action=act, memory_home=mh)
            self._send_json(200 if res_r.get("ok") else 400, res_r)
            return

        if path == "/api/trash/restore":
            import state_store as _ss

            tid = str(body.get("trash_id") or "").strip()
            if not tid:
                self._send_json(400, {"ok": False, "error": "缺少 trash_id"})
                return
            item = _ss.restore_from_trash(tid, memory_home=mh)
            self._send_json(200 if item else 404, {"ok": bool(item), "restored": item})
            return

        if path == "/api/trash/purge":
            import state_store as _ss

            cnt = _ss.purge_expired_trash(max_age_days=int(body.get("days") or 30), memory_home=mh)
            self._send_json(200, {"ok": True, "purged": cnt})
            return

        if path == "/api/plans/cancel":
            import activity_engine as _ae

            pid = str(body.get("plan_id") or "").strip()
            ok_c = _ae.cancel_next_day_plan(pid, memory_home=mh)
            self._send_json(200 if ok_c else 404, {"ok": bool(ok_c)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown POST path: {path}"})


def main() -> None:
    try:
        cleanup_tmp_imgs(HERE / "tmp_imgs", keep_latest=30, max_age_days=7)
    except Exception:
        pass
    log_file = HERE / "dashboard.log"
    port = int(os.environ.get("XIAOXI_DASHBOARD_PORT", str(DEFAULT_PORT)))
    server = ThreadingHTTPServer(("127.0.0.1", port), XiaoXiDashboardHandler)
    server.daemon_threads = True
    try:
        studio_routes.run_startup_tasks()
    except Exception as st_exc:
        print(f"[studio] startup tasks failed: {st_exc}", flush=True)
    try:
        _start_remote_tunnel_daemon(port)
    except Exception as tun_exc:
        print(f"[remote-tunnel] startup failed: {tun_exc}", flush=True)
    msg = f"[{datetime.datetime.now().strftime('%H:%M:%S')}] 小汐一站式观察舱已启动: http://127.0.0.1:{port}\n"
    try:
        with log_file.open("a", encoding="utf-8") as lf:
            lf.write(msg)
    except Exception:
        pass
    if sys.stdout is not None:
        print(msg.strip(), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if sys.stdout is not None:
            print("\n已关闭小汐观察舱服务。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
