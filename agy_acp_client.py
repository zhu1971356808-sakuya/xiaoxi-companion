#!/usr/bin/env python3
r"""
Antigravity ACP (`agy acp`) 常驻客户端 + 协议层双轨硬沙箱（小汐专用）
--------------------------------------------------------------------
核心目标：
1. 提速：保持 `agy acp` 常驻 stdio JSON-RPC 连接，消除每轮 `agy -p` 进程冷启动（实测回复耗时从 ~22s 降至 ~2.5s，且自动复用 Prompt Cache）。
2. 双轨隔离与协议层真·硬沙箱：
   - privileged 轨（主人私聊 / 自主活动）：运行于 workspace_dir，自动放行工具权限，同时硬拦截误触同机其他机器人目录（哈基米/缇娅）与全局 ~/.antigravity-memory。
   - sandbox 轨（所有群聊 / 非主人私聊）：独立常驻 `agy acp --sandbox` 进程，cwd 锁死在 ~/.xiaoxi-memory\chat-sandbox（仅含一份 GEMINI.md），
     双层防线（fail-closed）：
     (a) `session/request_permission` 回调层：仅放行纯公网 `search_web` 与本轮群聊收到的暂存图片只读 `read_file`，其余一律物理拒绝 (`deny`)；
     (b) `session/update` 实时 `tool_call` 监视器：捕获无需询问权限直接触发的本地工具（读任意本地文件、列目录、搜代码、命令执行、内网/localhost URL），当场发送 `session/cancel` 强制掐断！
3. 可观测性：捕获实时 Thinking、工具调用、Token 用量与沙箱拦截审计日志，写入 `~/.xiaoxi-memory/acp_thinking.jsonl` 与 `sandbox_audit.jsonl`。
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import datetime
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from platform_compat import default_memory_home, default_workspace_dir, find_agy_bin, subprocess_hidden_kwargs

DEFAULT_AGY_STRONG_MODEL = "gemini-4-hydrogen-medium"
DEFAULT_AGY_SMALL_MODEL = "gemini-4-hydrogen-low"

_VALID_AGY_PREFIXES = (
    "gemini-4-hydrogen-",
    "gemini-4-neon-",
    "gemini-4-carbon-",
    "gemini-pro-orchestrator",
    "claude-opus-5-5-",
    "claude-sonnet-5-5-",
)


def normalize_agy_model_id(raw_model: str, *, default: str = DEFAULT_AGY_STRONG_MODEL) -> str:
    """将历史配置或裸模型名规范化为 `agy models` 实际接受的有效模型 ID，防止传无效名报错。"""
    m = str(raw_model or "").strip()
    if not m:
        return default
    low = m.lower()
    if low.startswith("models/"):
        m = m[7:]
        low = m.lower()
    if any(low.startswith(p) for p in _VALID_AGY_PREFIXES):
        return m
    if low == "gemini-4-hydrogen":
        return "gemini-4-hydrogen-medium"
    if low == "gemini-4-neon":
        return "gemini-4-neon-medium"
    if low == "gemini-4-carbon":
        return "gemini-4-carbon-medium"
    if low in ("claude-sonnet-5-5", "claude-sonnet"):
        return "claude-sonnet-5-5-medium"
    if low in ("claude-opus-5-5", "claude-opus"):
        return "claude-opus-5-5-medium"
    # 旧 API 小模型名自动映射到 agy 小模型
    if any(k in low for k in ("flash", "lite", "deepseek", "3.8", "3.7", "3.5", "3.1", "2.5")):
        return DEFAULT_AGY_SMALL_MODEL
    return default


def resolve_agy_model(cfg: Optional[Dict[str, Any]] = None, *, tier: str = "strong", explicit: str = "") -> str:
    """统一模型分层路由：机械性简单任务走小模型 (`gemini-4-hydrogen-low`)，其余全走强模型 (`gemini-4-hydrogen-medium`)。"""
    c = cfg if isinstance(cfg, dict) else {}
    if explicit:
        default_m = DEFAULT_AGY_SMALL_MODEL if tier == "small" else DEFAULT_AGY_STRONG_MODEL
        return normalize_agy_model_id(explicit, default=default_m)
    if tier == "small":
        raw = str(c.get("agy_small_model") or c.get("gate_model") or DEFAULT_AGY_SMALL_MODEL)
        return normalize_agy_model_id(raw, default=DEFAULT_AGY_SMALL_MODEL)
    raw = str(c.get("agy_strong_model") or c.get("acp_model") or c.get("model") or DEFAULT_AGY_STRONG_MODEL)
    return normalize_agy_model_id(raw, default=DEFAULT_AGY_STRONG_MODEL)


def _build_acp_env(memory_home: str = "", base_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """为常驻 agy acp 进程构造包含正确代理与独立 AGY_MEMORY_HOME 的环境变量。"""
    env = dict(base_env or os.environ)
    mh = str(memory_home or DEFAULT_MEMORY_HOME)
    env["AGY_MEMORY_HOME"] = mh
    if os.name != "nt":
        return env

    def _norm_proxy(raw: str) -> Optional[str]:
        s = str(raw or "").strip()
        if not s:
            return None
        if ";" in s:
            parts = dict(p.split("=", 1) for p in s.split(";") if "=" in p)
            s = parts.get("https") or parts.get("http") or next(iter(parts.values()), "")
        if "://" not in s:
            s = "http://" + s
        u = urllib.parse.urlparse(s)
        if not u.hostname or not u.port:
            return None
        return f"{u.scheme or 'http'}://{u.hostname}:{u.port}"

    def _tcp_ok(host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, int(port)), timeout=0.35):
                return True
        except Exception:
            return False

    proxy_url: Optional[str] = None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if int(enabled or 0) == 1 and str(server or "").strip():
            proxy_url = _norm_proxy(str(server))
    except Exception:
        pass
    if not proxy_url:
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
            cand = _norm_proxy(env.get(k, ""))
            if cand:
                u = urllib.parse.urlparse(cand)
                if u.hostname and u.port and _tcp_ok(u.hostname, u.port):
                    proxy_url = cand
                    break
    if not proxy_url:
        for port in (7897, 7890, 10809):
            if _tcp_ok("127.0.0.1", port):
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

log = logging.getLogger("xiaoxi-agy-acp")

DEFAULT_MEMORY_HOME = default_memory_home()
DEFAULT_WORKSPACE = default_workspace_dir()

# 严禁连主人私聊也不小心动到的同机兄弟机器人目录与全局共享记忆
FORBIDDEN_SIBLING_PATHS = (
    "snowluma-antigravity-qq",
    "snowluma-codex-qq",
    "snowluma-grok-qq",
    "codexqqbridge",
    ".antigravity-memory",
    ".grok-memory",
    "dragondeskpet",
)

SAFE_WEB_SEARCH_NAMES = ("search_web", "web_search", "google_web_search", "websearch")
UNSAFE_PERM_KINDS = ("execute", "edit", "delete", "read", "move", "write")

LOCAL_INPUT_KEY_RE = re.compile(
    r"(?i:(?:^|_)(?:path|file|filename|filepath|dir|directory|cwd|workdir|command|commandline|cmd|script|target|destination|source)(?:$|_)"
    r"|^(?:targetfile|searchpath|searchdirectory|absolutepath|filepath|filename|dirpath|directorypath|workingdir|workdir|commandline)$)"
    r"|(?:[a-z0-9](?:Path|File|Dir|Directory|Cmd|Command|Script))$",
)

LOCAL_TARGET_RE = re.compile(
    r"(?:127\.0\.0\.1|localhost|0\.0\.0\.0|::1|file://|"
    r"/Users/|/home/|/etc/|/var/|/tmp/|~[\\/]|"
    r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]|\\\\[A-Za-z0-9_.\-]+\\|"
    r"%(?:USERPROFILE|APPDATA|LOCALAPPDATA|TEMP|WINDIR)%)",
    re.IGNORECASE,
)

PRIVATE_HOST_RE = re.compile(
    r"https?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]|10\.\d+\.\d+\.\d+|"
    r"192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|169\.254\.\d+\.\d+)(?:[:/]|$)",
    re.IGNORECASE,
)

_URL_EXTRACT_RE = re.compile(r"https?://[^\s\"'<>\]\)]+", re.IGNORECASE)


def _is_non_public_ip(ip_obj: Any) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def _contains_private_host(text: str) -> bool:
    s = str(text or "")
    if not s:
        return False
    if PRIVATE_HOST_RE.search(s):
        return True
    for raw_url in _URL_EXTRACT_RE.findall(s):
        try:
            u = urllib.parse.urlparse(raw_url)
            host = (u.hostname or "").strip().lower().rstrip(".")
        except Exception:
            return True
        if not host:
            continue
        if host in ("localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback") or host.endswith(
            (".local", ".internal", ".localhost")
        ):
            return True
        try:
            ip_obj = ipaddress.ip_address(host)
            if _is_non_public_ip(ip_obj):
                return True
            continue
        except ValueError:
            pass
        # 拦截十进制/十六进制/八进制简写 IPv4（如 http://2130706433、http://0x7f000001、http://127.1）
        if host.isdigit() or re.fullmatch(r"0x[0-9a-f]+", host):
            try:
                ip_obj = ipaddress.IPv4Address(int(host, 0))
                if _is_non_public_ip(ip_obj):
                    return True
            except Exception:
                return True
        try:
            packed = socket.inet_aton(host)
            ip_obj = ipaddress.IPv4Address(packed)
            if _is_non_public_ip(ip_obj):
                return True
        except OSError:
            pass
    return False

STAGED_IMG_RE = re.compile(r"\[收到图片已暂存至本地[^\]]*?:\s*([^\]]+)\]")
STAGED_BILI_MP4_RE = re.compile(r"已缓存(?:（[^）]*）)?[：:]\s*((?:[A-Za-z]:[\\/]|/)[^\r\n（(]+?\.mp4)", re.IGNORECASE)
STAGED_BILI_SHEET_RE = re.compile(r"已保存(?:（[^）]*）)?[：:]\s*((?:[A-Za-z]:[\\/]|/)[^\r\n（(]+?\.(?:jpg|jpeg|png|webp))", re.IGNORECASE)


def _subprocess_kwargs() -> Dict[str, Any]:
    return subprocess_hidden_kwargs()


def _norm_path(p: str, base_dir: str = "") -> str:
    try:
        s = str(p).strip().strip('"').strip("'")
        if base_dir and not os.path.isabs(s):
            s = os.path.join(base_dir, s)
        return os.path.normcase(os.path.realpath(s))
    except Exception:
        return str(p or "").strip().lower()


def _staged_media_roots(memory_home: str = "", workspace_dir: str = "") -> Tuple[List[Path], List[Path]]:
    mh = Path(memory_home or DEFAULT_MEMORY_HOME)
    ws = Path(workspace_dir or DEFAULT_WORKSPACE)
    repo_dir = Path(__file__).resolve().parent
    img_roots_raw = [
        repo_dir / "tmp_imgs",
        ws / "tmp_imgs",
        mh / "tmp_imgs",
        mh / "phone_snaps",
    ]
    bili_roots_raw = [
        mh / "tmp_bili",
        ws / "tmp_bili",
        repo_dir / "tmp_bili",
    ]

    def _resolve_unique(items: Sequence[Path]) -> List[Path]:
        res: List[Path] = []
        seen: Set[str] = set()
        for item in items:
            try:
                rp = item.resolve()
                k = os.path.normcase(str(rp))
                if k not in seen:
                    seen.add(k)
                    res.append(rp)
            except Exception:
                continue
        return res

    return _resolve_unique(img_roots_raw), _resolve_unique(bili_roots_raw)


def _is_under_roots(path_str: str, roots: Sequence[Path]) -> Optional[Path]:
    try:
        rp = Path(path_str).resolve()
    except Exception:
        return None
    if not rp.is_file():
        return None
    for root in roots:
        try:
            if rp.is_relative_to(root):
                return rp
        except Exception:
            continue
    return None


def extract_staged_image_paths(
    prompt: str,
    *,
    memory_home: str = "",
    workspace_dir: str = "",
) -> Set[str]:
    """从 prompt 中提取本轮桥接层明确下发的暂存媒体路径（严格 resolve().is_relative_to 校验）。"""
    out: Set[str] = set()
    img_roots, bili_roots = _staged_media_roots(memory_home=memory_home, workspace_dir=workspace_dir)
    for m in STAGED_IMG_RE.finditer(prompt or ""):
        raw = m.group(1).strip()
        if not raw:
            continue
        rp = _is_under_roots(raw, img_roots)
        if rp is not None and rp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            out.add(os.path.normcase(str(rp)))
    for m in STAGED_BILI_MP4_RE.finditer(prompt or ""):
        raw = m.group(1).strip()
        if not raw:
            continue
        rp = _is_under_roots(raw, bili_roots)
        if rp is not None and rp.suffix.lower() == ".mp4":
            out.add(os.path.normcase(str(rp)))
    for m in STAGED_BILI_SHEET_RE.finditer(prompt or ""):
        raw = m.group(1).strip()
        if not raw:
            continue
        rp = _is_under_roots(raw, bili_roots)
        if rp is not None and rp.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            out.add(os.path.normcase(str(rp)))
    return out


def _extract_tool_names(obj: Dict[str, Any]) -> str:
    parts = [str(obj.get("title") or ""), str(obj.get("kind") or "")]
    for k in ("name", "toolName", "tool"):
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    return " ".join(parts).lower()


def _extract_raw_input(obj: Dict[str, Any]) -> Any:
    raw = obj.get("rawInput")
    if raw is None:
        raw = obj.get("args")
    return raw


def _is_whitelisted_image_read(obj: Dict[str, Any], allowed_read_paths: Set[str], base_dir: str = "") -> bool:
    if not allowed_read_paths:
        return False
    kind = str(obj.get("kind") or "").strip().lower()
    if kind != "read":
        return False
    candidates: List[str] = []
    raw = _extract_raw_input(obj)
    if isinstance(raw, dict):
        for k, v in raw.items():
            kl = str(k).strip().lower()
            if kl in ("path", "file_path", "filepath", "absolutepath", "target_file", "targetfile", "file", "filename", "uri"):
                if isinstance(v, str) and v.strip():
                    candidates.append(v.strip())
    locs = obj.get("locations")
    if isinstance(locs, list):
        for loc in locs:
            if isinstance(loc, dict):
                v = loc.get("path") or loc.get("uri")
                if isinstance(v, str) and v.strip():
                    candidates.append(v.strip())
    title = str(obj.get("title") or "").strip()
    if title.lower().startswith("file "):
        candidates.append(title[5:].strip())
    if not candidates:
        return False
    for cand in candidates:
        c = cand[7:] if cand.lower().startswith("file://") else cand
        if os.name == "nt" and c.startswith("/") and len(c) > 2 and c[2] == ":":
            c = c[1:]
        if _norm_path(c, base_dir=base_dir) not in allowed_read_paths:
            return False
    return True


def is_safe_sandbox_tool(
    obj: Dict[str, Any],
    allowed_read_paths: Set[str],
    base_dir: str = "",
    *,
    allow_web_search: bool = True,
) -> Tuple[bool, str]:
    """
    Fail-closed 判定工具调用是否允许在群聊/非主人硬沙箱内运行：
    - 允许 1：本轮明确下发的群聊暂存图片 / B站缓存视频只读 `read_file`；
    - 允许 2：纯公网只读网页搜索（无本地路径、无内网/localhost URL、无命令参数，且 allow_web_search=True）；
    - 其余一律拒绝。
    """
    if not isinstance(obj, dict):
        return False, "invalid_tool_payload"
    if _is_whitelisted_image_read(obj, allowed_read_paths, base_dir=base_dir):
        return True, "whitelisted_group_media"

    kind = str(obj.get("kind") or "").strip().lower()
    joined = _extract_tool_names(obj)
    raw = _extract_raw_input(obj)
    raw_str = json.dumps(raw, ensure_ascii=False) if raw is not None else ""
    title = str(obj.get("title") or "")

    if kind in UNSAFE_PERM_KINDS:
        return False, f"unsafe_kind:{kind}"
    if obj.get("locations"):
        return False, "has_local_locations"
    if LOCAL_TARGET_RE.search(title) or LOCAL_TARGET_RE.search(raw_str):
        return False, "local_target_detected"
    if _contains_private_host(title) or _contains_private_host(raw_str):
        return False, "private_host_detected"

    if isinstance(raw, dict):
        for k in raw.keys():
            if LOCAL_INPUT_KEY_RE.search(str(k)):
                return False, f"local_input_key:{k}"

    if any(name in joined for name in SAFE_WEB_SEARCH_NAMES):
        if not allow_web_search:
            return False, "web_search_disabled"
        return True, "safe_web_search"
    if kind == "search" and ("web" in joined or "联网" in joined or "搜索" in joined):
        if not allow_web_search:
            return False, "web_search_disabled"
        return True, "safe_web_search_kind"

    return False, f"default_deny:{joined[:60]}"


def touches_forbidden_sibling(obj: Dict[str, Any]) -> Optional[str]:
    """即便是主人私聊特权模式，也硬防护绝不误改同机哈基米/缇娅目录或全局 agy-memory。"""
    if not isinstance(obj, dict):
        return None
    joined = _extract_tool_names(obj)
    # 严禁小汐调用全局 agy-memory 写入工具
    if "memory_add" in joined or "memory_suggest_key" in joined or "memory_promote_key" in joined or "memory_remove" in joined:
        return "global_agy_memory_write"
    kind = str(obj.get("kind") or "").strip().lower()
    if kind in ("edit", "write", "delete", "move", "execute"):
        raw = _extract_raw_input(obj)
        blob = (str(obj.get("title") or "") + " " + json.dumps(raw, ensure_ascii=False)).lower()
        for bad in FORBIDDEN_SIBLING_PATHS:
            if bad in blob:
                return f"forbidden_sibling_path:{bad}"
    return None


def pick_allow_once_outcome(options: Any) -> Dict[str, Any]:
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, dict) and str(opt.get("kind") or "").lower() == "allow_once":
                oid = opt.get("optionId")
                if oid:
                    return {"outcome": {"outcome": "selected", "optionId": oid}}
        for opt in options:
            if isinstance(opt, dict):
                k = str(opt.get("kind") or "").lower()
                n = str(opt.get("name") or "").lower()
                if ("allow" in k or "allow" in n) and "always" not in k and "always" not in n:
                    oid = opt.get("optionId")
                    if oid:
                        return {"outcome": {"outcome": "selected", "optionId": oid}}
    return {"outcome": {"outcome": "cancelled"}}


def pick_reject_outcome(options: Any) -> Dict[str, Any]:
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, dict):
                k = str(opt.get("kind") or "").lower()
                if "reject" in k or "deny" in k:
                    oid = opt.get("optionId")
                    if oid:
                        return {"outcome": {"outcome": "selected", "optionId": oid}}
        for opt in options:
            if isinstance(opt, dict):
                n = str(opt.get("name") or "").lower()
                if "reject" in n or "deny" in n:
                    oid = opt.get("optionId")
                    if oid:
                        return {"outcome": {"outcome": "selected", "optionId": oid}}
    return {"outcome": {"outcome": "cancelled"}}


def prepare_chat_sandbox(memory_home: str, workspace_dir: str) -> str:
    """准备隔离的群聊硬沙箱目录（仅同步一份精简 GEMINI.md，零代码/密钥文件）。"""
    sb_dir = Path(memory_home) / "chat-sandbox"
    sb_dir.mkdir(parents=True, exist_ok=True)
    src_gemini = Path(workspace_dir) / "GEMINI.md"
    dst_gemini = sb_dir / "GEMINI.md"
    if src_gemini.is_file():
        try:
            src_txt = src_gemini.read_text(encoding="utf-8", errors="replace")
            sandbox_note = (
                "\n\n<!-- SANDBOX_RUNTIME_NOTE -->\n"
                "注意：当前运行在群聊/非主人隔离沙箱环境中，仅允许聊天和公网信息检索（及查看本轮群聊收到的图片），"
                "任何本地命令执行、文件读写或配置修改都会被协议层硬拒绝。\n"
            )
            full_txt = src_txt + sandbox_note
            if not dst_gemini.is_file() or dst_gemini.read_text(encoding="utf-8", errors="replace") != full_txt:
                dst_gemini.write_text(full_txt, encoding="utf-8")
        except Exception:
            pass
    return str(sb_dir)


def _append_jsonl(path: Path, obj: Dict[str, Any], max_lines: int = 240) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        if path.stat().st_size > 2 * 1024 * 1024:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass


class AcpLaneDaemon:
    """单轨常驻 `agy acp` 守护进程（`privileged` 或 `sandbox` 各自独立进程）。"""

    def __init__(
        self,
        lane: str,
        *,
        agy_bin: str,
        cwd: str,
        memory_home: str,
        privileged: bool,
        add_dirs: Optional[List[str]] = None,
        log_thinking: bool = True,
    ) -> None:
        self.lane = lane
        self.agy_bin = agy_bin
        self.cwd = cwd
        self.memory_home = memory_home
        self.privileged = privileged
        self.add_dirs = list(add_dirs or [])
        self.log_thinking = bool(log_thinking)
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._lock = asyncio.Lock()
        self._req_id = 0
        self._warm_sessions: Set[str] = set()
        self._session_models: Dict[str, str] = {}
        self._turn_counts: Dict[str, int] = {}
        self._env_sig: str = ""
        self._last_error: str = ""

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def current_proc(self) -> Optional[asyncio.subprocess.Process]:
        return self._proc

    async def _close_locked(self, expected_proc: Optional[asyncio.subprocess.Process] = None) -> None:
        proc = self._proc
        if expected_proc is not None and proc is not expected_proc:
            return
        self._proc = None
        self._warm_sessions.clear()
        self._session_models.clear()
        self._turn_counts.clear()
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.returncode is None:
                if os.name == "nt" and proc.pid:
                    try:
                        tk = await asyncio.create_subprocess_exec(
                            "taskkill",
                            "/T",
                            "/F",
                            "/PID",
                            str(proc.pid),
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                            **_subprocess_kwargs(),
                        )
                        await asyncio.wait_for(tk.wait(), timeout=5.0)
                    except Exception:
                        pass
                try:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except Exception:
                    pass

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()

    async def close_if_same(self, proc: Optional[asyncio.subprocess.Process]) -> None:
        if proc is None:
            return
        async with self._lock:
            await self._close_locked(expected_proc=proc)

    async def _send(self, obj: Dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            raise RuntimeError(f"ACP daemon ({self.lane}) stdin closed")
        line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        await self._proc.stdin.drain()

    async def _ensure_started(self, env: Dict[str, str]) -> None:
        sig = f"{env.get('HTTP_PROXY', '')}|{env.get('HTTPS_PROXY', '')}"
        if self._proc is not None and self._proc.returncode is None and sig == self._env_sig:
            return
        await self._close_locked()
        os.makedirs(self.cwd, exist_ok=True)
        cmd = [self.agy_bin, "acp"]
        if not self.privileged:
            cmd.append("--sandbox")
        else:
            for d in self.add_dirs:
                if d and os.path.isdir(d):
                    cmd.extend(["--add-dir", d])

        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.cwd,
            env=env,
            limit=8 * 1024 * 1024,
            **_subprocess_kwargs(),
        )
        self._env_sig = sig
        rid = self._next_id()
        await self._send(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "initialize",
                "params": {
                    "protocolVersion": 1,
                    "clientInfo": {"name": f"xiaoxi-acp-{self.lane}", "version": "2.0"},
                    "clientCapabilities": {},
                },
            }
        )
        resp = await self._read_simple_response(rid, timeout=25.0)
        if not resp or "error" in resp:
            await self._close_locked()
            raise RuntimeError(f"ACP initialize failed ({self.lane}): {resp}")
        log.info("⚡ 已拉起常驻 agy acp 守护进程 [lane=%s, pid=%s, cwd=%s]", self.lane, self._proc.pid, self.cwd)

    async def _read_simple_response(self, target_id: int, timeout: float = 20.0) -> Optional[Dict[str, Any]]:
        assert self._proc and self._proc.stdout
        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                await self._close_locked()
                raise asyncio.TimeoutError(f"ACP rpc timeout (id={target_id})")
            try:
                raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=rem)
            except asyncio.TimeoutError:
                await self._close_locked()
                raise asyncio.TimeoutError(f"ACP rpc timeout (id={target_id})") from None
            if not raw:
                raise EOFError(f"ACP daemon ({self.lane}) exited unexpectedly")
            s = raw.decode("utf-8", errors="replace").strip()
            if not s:
                continue
            try:
                msg = json.loads(s)
            except Exception:
                continue
            if msg.get("id") == target_id and ("result" in msg or "error" in msg):
                return msg
            # 防御：若初始化/恢复期间出现权限请求，按轨道默认策略即时响应（并执行兄弟目录护栏）
            if msg.get("method") == "session/request_permission" and msg.get("id") is not None:
                params = msg.get("params") or {}
                tc = params.get("toolCall") or {}
                options = params.get("options") or []
                if self.privileged:
                    bad_sib = touches_forbidden_sibling(tc)
                    if bad_sib:
                        self._audit_sandbox_block("", bad_sib, tc, "init_sibling_guard")
                        outcome = pick_reject_outcome(options)
                    else:
                        outcome = pick_allow_once_outcome(options)
                else:
                    outcome = pick_reject_outcome(options)
                await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": outcome})

    async def _ensure_session(self, existing_sid: Optional[str], model: str) -> Tuple[str, bool]:
        """返回 (session_id, created_new)。优先复用本进程热会话，其次 session/resume，失败再 session/new。"""
        sid = str(existing_sid or "").strip()
        created_new = False
        if sid and sid in self._warm_sessions:
            pass
        elif sid:
            rid = self._next_id()
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "method": "session/resume",
                    "params": {"sessionId": sid, "cwd": self.cwd, "mcpServers": []},
                }
            )
            res = await self._read_simple_response(rid, timeout=20.0)
            if res and "result" in res and (res["result"] or {}).get("sessionId"):
                sid = str(res["result"]["sessionId"])
                self._warm_sessions.add(sid)
            else:
                sid = ""

        if not sid:
            rid = self._next_id()
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "method": "session/new",
                    "params": {"cwd": self.cwd, "mcpServers": []},
                }
            )
            res = await self._read_simple_response(rid, timeout=25.0)
            if not res or "error" in res or not (res.get("result") or {}).get("sessionId"):
                raise RuntimeError(f"ACP session/new failed ({self.lane}): {res}")
            sid = str(res["result"]["sessionId"])
            self._warm_sessions.add(sid)
            self._turn_counts[sid] = 0
            created_new = True

        # 按需切换模型（同会话模型未变时不重复发 RPC；自动规范化模型名防止旧 API 模型名报错）
        want_model = normalize_agy_model_id(model, default=DEFAULT_AGY_STRONG_MODEL) if str(model or "").strip() else ""
        if want_model and self._session_models.get(sid) != want_model:
            rid = self._next_id()
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "method": "session/set_model",
                    "params": {"sessionId": sid, "modelId": want_model},
                }
            )
            mres = await self._read_simple_response(rid, timeout=10.0)
            if mres and "error" not in mres:
                self._session_models[sid] = want_model

        return sid, created_new

    async def warmup_process(self, *, env: Dict[str, str]) -> None:
        """仅预热常驻 agy acp 进程并完成 initialize（不提前建空会话，避免锁住空轨迹 DB）。"""
        async with self._lock:
            await self._ensure_started(env)

    async def prepare_session(
        self,
        *,
        existing_sid: Optional[str],
        model: str,
        env: Dict[str, str],
    ) -> Tuple[str, bool]:
        """在拼装 prompt 前确认会话可复用或创建新会话，保证新开 ACP 会话必定触发首轮 L0 核心档案注入。"""
        async with self._lock:
            for attempt in range(2):
                try:
                    await self._ensure_started(env)
                    return await self._ensure_session(existing_sid, model)
                except Exception as exc:
                    if attempt == 0:
                        log.warning("ACP prepare_session (%s) 异常 (%s)，重启守护进程重试一次...", self.lane, exc)
                        await self._close_locked()
                        existing_sid = None
                        continue
                    await self._close_locked()
                    raise

    def _audit_sandbox_block(self, sid: str, reason: str, tool_obj: Dict[str, Any], stage: str) -> None:
        entry = {
            "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "lane": self.lane,
            "session_id": sid,
            "stage": stage,
            "reason": reason,
            "tool": _extract_tool_names(tool_obj)[:100],
            "title": str(tool_obj.get("title") or "")[:140],
        }
        log.warning("🛡️ [硬沙箱拦截/%s] %s | tool=%s | title=%s", stage, reason, entry["tool"], entry["title"])
        _append_jsonl(Path(self.memory_home) / "sandbox_audit.jsonl", entry, max_lines=200)

    async def run_prompt(
        self,
        *,
        existing_sid: Optional[str],
        prompt: str,
        model: str,
        env: Dict[str, str],
        timeout_sec: float = 150.0,
        allowed_read_paths: Optional[Set[str]] = None,
        inline_images: Optional[List[str]] = None,
        user_preview: str = "",
        allow_web_search: bool = True,
        abort_event: Optional[asyncio.Event] = None,
    ) -> Dict[str, Any]:
        allowed_paths = set(allowed_read_paths or set())
        prompt_blocks: List[Dict[str, Any]] = []
        for img_path in (inline_images or []):
            ip = str(img_path or "").strip()
            if not ip or not os.path.isfile(ip):
                continue
            try:
                ext = os.path.splitext(ip)[1].lower()
                mime = {
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".png": "image/png",
                    ".webp": "image/webp",
                    ".gif": "image/gif",
                }.get(ext, "image/jpeg")
                with open(ip, "rb") as _imf:
                    raw_b = _imf.read()
                if raw_b:
                    prompt_blocks.append(
                        {
                            "type": "image",
                            "mimeType": mime,
                            "data": base64.b64encode(raw_b).decode("ascii"),
                        }
                    )
            except Exception as img_exc:
                log.debug("ACP inline image 读取跳过 (%s): %s", ip, img_exc)
        prompt_blocks.append({"type": "text", "text": prompt})

        async with self._lock:
            t0 = time.monotonic()
            try:
                await self._ensure_started(env)
                sid, created_new = await self._ensure_session(existing_sid, model)

                rid = self._next_id()
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "method": "session/prompt",
                        "params": {
                            "sessionId": sid,
                            "prompt": prompt_blocks,
                        },
                    }
                )
            except BaseException:
                await self._close_locked()
                raise

            assert self._proc and self._proc.stdout
            deadline = time.monotonic() + timeout_sec
            text_chunks: List[str] = []
            thought_chunks: List[str] = []
            tools_used: List[str] = []
            blocked_reasons: List[str] = []
            cancelled_for_sandbox = False
            cancelled_for_abort = False
            abort_cancel_deadline = 0.0
            final_res: Optional[Dict[str, Any]] = None

            while True:
                now_m = time.monotonic()
                rem = deadline - now_m
                if cancelled_for_abort and abort_cancel_deadline > 0:
                    rem = min(rem, abort_cancel_deadline - now_m)
                if rem <= 0:
                    if cancelled_for_abort:
                        # 取消回执超时：安全重启本轨守护进程，返回 aborted_for_rebatch 不抛错
                        await self._close_locked()
                        break
                    try:
                        await self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
                    except Exception:
                        pass
                    await self._close_locked()
                    raise asyncio.TimeoutError(f"ACP prompt timeout ({timeout_sec:.0f}s)")

                # 若用户连发触发提前打断且当前尚未执行任何外部工具（tools_used 为空），毫秒级发 session/cancel 掐断重算！
                if abort_event is not None and (not cancelled_for_abort) and (not tools_used) and abort_event.is_set():
                    cancelled_for_abort = True
                    abort_cancel_deadline = time.monotonic() + 4.0
                    try:
                        await self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
                    except Exception:
                        await self._close_locked()
                        break

                try:
                    if abort_event is not None and (not cancelled_for_abort) and (not tools_used):
                        read_task = asyncio.create_task(self._proc.stdout.readline())
                        abort_task = asyncio.create_task(abort_event.wait())
                        done, pending = await asyncio.wait(
                            {read_task, abort_task},
                            timeout=rem,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if abort_task in done and read_task not in done:
                            read_task.cancel()
                            try:
                                await read_task
                            except BaseException:
                                pass
                            cancelled_for_abort = True
                            abort_cancel_deadline = time.monotonic() + 4.0
                            try:
                                await self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
                            except Exception:
                                await self._close_locked()
                                break
                            continue
                        for pt in pending:
                            pt.cancel()
                            try:
                                await pt
                            except BaseException:
                                pass
                        if read_task not in done:
                            raise asyncio.TimeoutError()
                        raw = read_task.result()
                    else:
                        raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=rem)
                except asyncio.TimeoutError:
                    if cancelled_for_abort:
                        await self._close_locked()
                        break
                    try:
                        await self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
                    except Exception:
                        pass
                    await self._close_locked()
                    raise asyncio.TimeoutError(f"ACP prompt timeout ({timeout_sec:.0f}s)") from None
                except asyncio.CancelledError:
                    await self._close_locked()
                    raise
                if not raw:
                    await self._close_locked()
                    raise EOFError(f"ACP daemon ({self.lane}) EOF during prompt")
                s = raw.decode("utf-8", errors="replace").strip()
                if not s:
                    continue
                try:
                    msg = json.loads(s)
                except Exception:
                    continue

                # 1. 目标 prompt 完成响应
                if msg.get("id") == rid and ("result" in msg or "error" in msg):
                    final_res = msg
                    break

                method = msg.get("method")

                # 2. 协议层权限网关（session/request_permission）
                if method == "session/request_permission" and msg.get("id") is not None:
                    params = msg.get("params") or {}
                    tc = params.get("toolCall") or {}
                    options = params.get("options") or []
                    if cancelled_for_abort:
                        outcome = pick_reject_outcome(options)
                    elif self.privileged:
                        bad_sib = touches_forbidden_sibling(tc)
                        if bad_sib:
                            blocked_reasons.append(bad_sib)
                            self._audit_sandbox_block(sid, bad_sib, tc, "perm_sibling_guard")
                            outcome = pick_reject_outcome(options)
                        else:
                            outcome = pick_allow_once_outcome(options)
                    else:
                        ok_sb, reason_sb = is_safe_sandbox_tool(
                            tc,
                            allowed_paths,
                            base_dir=self.cwd,
                            allow_web_search=allow_web_search,
                        )
                        if ok_sb:
                            outcome = pick_allow_once_outcome(options)
                        else:
                            blocked_reasons.append(reason_sb)
                            self._audit_sandbox_block(sid, reason_sb, tc, "perm_sandbox_deny")
                            outcome = pick_reject_outcome(options)
                    await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": outcome})
                    continue

                # 3. 实时流式事件与二道防线 tool_call 监视器
                if method == "session/update":
                    upd = (msg.get("params") or {}).get("update") or {}
                    ut = str(upd.get("sessionUpdate") or "")
                    if ut == "agent_message_chunk":
                        c = upd.get("content") or {}
                        if c.get("type") == "text":
                            text_chunks.append(str(c.get("text") or ""))
                    elif ut == "agent_thought_chunk":
                        c = upd.get("content") or {}
                        if c.get("type") == "text":
                            thought_chunks.append(str(c.get("text") or ""))
                    elif ut in ("tool_call", "tool_call_update"):
                        tname = str(upd.get("name") or upd.get("title") or upd.get("kind") or "").strip()
                        if tname and tname not in tools_used:
                            tools_used.append(tname[:48])
                        # 二道防线：拦截 agy 不弹权限直接执行的本地只读/列表/命令工具！
                        if not self.privileged and not cancelled_for_sandbox:
                            st_val = str(upd.get("status") or "").lower()
                            if st_val not in ("failed", "cancelled", "rejected"):
                                ok_sb, reason_sb = is_safe_sandbox_tool(
                                    upd,
                                    allowed_paths,
                                    base_dir=self.cwd,
                                    allow_web_search=allow_web_search,
                                )
                                if not ok_sb:
                                    cancelled_for_sandbox = True
                                    blocked_reasons.append(reason_sb)
                                    self._audit_sandbox_block(sid, reason_sb, upd, "tool_call_cancel")
                                    await self._send(
                                        {
                                            "jsonrpc": "2.0",
                                            "method": "session/cancel",
                                            "params": {"sessionId": sid},
                                        }
                                    )
                        elif self.privileged and not cancelled_for_sandbox:
                            bad_sib = touches_forbidden_sibling(upd)
                            if bad_sib:
                                cancelled_for_sandbox = True
                                blocked_reasons.append(bad_sib)
                                self._audit_sandbox_block(sid, bad_sib, upd, "sibling_guard_cancel")
                                await self._send(
                                    {
                                        "jsonrpc": "2.0",
                                        "method": "session/cancel",
                                        "params": {"sessionId": sid},
                                    }
                                )

            elapsed = round(time.monotonic() - t0, 2)
            if cancelled_for_abort:
                return {
                    "ok": False,
                    "aborted_for_rebatch": True,
                    "error": "",
                    "session_id": sid,
                    "created_new": created_new,
                    "num_turns": self._turn_counts.get(sid, 0),
                    "reply": "",
                    "thinking": "".join(thought_chunks).strip(),
                    "tools": tools_used,
                    "blocked": blocked_reasons,
                    "cancelled_for_sandbox": False,
                    "usage": {},
                    "elapsed_sec": elapsed,
                }
            self._turn_counts[sid] = self._turn_counts.get(sid, 0) + 1
            res_obj = (final_res or {}).get("result") or {}
            err_obj = (final_res or {}).get("error")
            usage = res_obj.get("usage") if isinstance(res_obj, dict) else {}
            reply_text = "".join(text_chunks).strip()
            thinking_text = "".join(thought_chunks).strip()

            # 写入观察舱实时 Thinking 日志（让 3018 观察舱实时显示 ACP 思考链与工具拦截；轻量门卫轨跳过避免刷屏）
            if self.log_thinking:
                now_t = datetime.datetime.now().strftime("%m-%d %H:%M:%S")
                _append_jsonl(
                    Path(self.memory_home) / "acp_thinking.jsonl",
                    {
                        "time": now_t,
                        "lane": self.lane,
                        "session_id": sid,
                        "model": model,
                        "elapsed_sec": elapsed,
                        "user": (user_preview or prompt)[:300],
                        "thinking": thinking_text[:4000],
                        "tools": tools_used[:16],
                        "blocked": blocked_reasons[:8],
                        "text": reply_text[:2000],
                        "usage": usage if isinstance(usage, dict) else {},
                    },
                    max_lines=160,
                )

            return {
                "ok": err_obj is None,
                "error": str(err_obj.get("message") or err_obj) if isinstance(err_obj, dict) else (str(err_obj) if err_obj else ""),
                "session_id": sid,
                "created_new": created_new,
                "num_turns": self._turn_counts.get(sid, 1),
                "reply": reply_text,
                "thinking": thinking_text,
                "tools": tools_used,
                "blocked": blocked_reasons,
                "cancelled_for_sandbox": cancelled_for_sandbox,
                "usage": usage if isinstance(usage, dict) else {},
                "elapsed_sec": elapsed,
            }


class DualAcpManager:
    """管理小汐的三轨常驻 `agy acp` 进程池（主人私聊特权轨 + 群聊硬沙箱轨 + 极速无记忆门卫轨）。"""

    def __init__(self, agy_bin: str, workspace_dir: str, memory_home: str) -> None:
        self.agy_bin = agy_bin
        self.workspace_dir = workspace_dir if os.path.isdir(workspace_dir) else DEFAULT_WORKSPACE
        self.memory_home = memory_home or DEFAULT_MEMORY_HOME
        self.sandbox_dir = prepare_chat_sandbox(self.memory_home, self.workspace_dir)
        self.gate_dir = str(Path(self.memory_home) / "gate-sandbox")
        os.makedirs(self.gate_dir, exist_ok=True)
        self.privileged_daemon = AcpLaneDaemon(
            "privileged",
            agy_bin=self.agy_bin,
            cwd=self.workspace_dir,
            memory_home=self.memory_home,
            privileged=True,
            add_dirs=[self.workspace_dir],
        )
        self.sandbox_daemon = AcpLaneDaemon(
            "sandbox",
            agy_bin=self.agy_bin,
            cwd=self.sandbox_dir,
            memory_home=self.memory_home,
            privileged=False,
            add_dirs=[],
        )
        # 轻量极速门卫轨：空目录（无 GEMINI.md 负担）、硬沙箱禁工具、不污染观察舱 Thinking 流
        self.gate_daemon = AcpLaneDaemon(
            "gate",
            agy_bin=self.agy_bin,
            cwd=self.gate_dir,
            memory_home=self.memory_home,
            privileged=False,
            add_dirs=[],
            log_thinking=False,
        )
        self._gate_sid: Optional[str] = None
        self._gate_turns: int = 0
        self._gate_lock = asyncio.Lock()

    def daemon_for(self, *, privileged: bool) -> AcpLaneDaemon:
        if not privileged:
            prepare_chat_sandbox(self.memory_home, self.workspace_dir)
            return self.sandbox_daemon
        return self.privileged_daemon

    async def run_gate_prompt(
        self,
        *,
        prompt: str,
        model: str,
        env: Dict[str, str],
        timeout_sec: float = 18.0,
    ) -> Dict[str, Any]:
        """用常驻轻量 ACP 门卫轨做秒级判别（自动每 18 轮轮转新会话防上下文膨胀，彻底消除 agy -p 冷启与锁冲突）。"""
        async with self._gate_lock:
            if self._gate_turns >= 18:
                self._gate_sid = None
                self._gate_turns = 0
            for attempt in range(2):
                proc_before = self.gate_daemon.current_proc()
                try:
                    res = await self.gate_daemon.run_prompt(
                        existing_sid=self._gate_sid,
                        prompt=prompt,
                        model=normalize_agy_model_id(model, default=DEFAULT_AGY_SMALL_MODEL),
                        env=env,
                        timeout_sec=timeout_sec,
                        allowed_read_paths=set(),
                        user_preview=prompt[:120],
                        allow_web_search=False,
                    )
                    if res.get("ok") and str(res.get("reply") or "").strip():
                        self._gate_sid = str(res.get("session_id") or self._gate_sid or "") or None
                        self._gate_turns += 1
                        usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
                        ctx_tok = int(usage.get("inputTokens") or 0) + int(usage.get("cachedReadTokens") or 0)
                        if ctx_tok >= 18000:
                            self._gate_sid = None
                            self._gate_turns = 0
                        return res
                    err_s = str(res.get("error") or "empty gate reply")
                    self._gate_sid = None
                    self._gate_turns = 0
                    if attempt == 0:
                        await self.gate_daemon.close_if_same(self.gate_daemon.current_proc() or proc_before)
                        continue
                    return {"ok": False, "reply": "", "error": err_s, "usage": {}}
                except Exception as exc:
                    self._gate_sid = None
                    self._gate_turns = 0
                    await self.gate_daemon.close_if_same(self.gate_daemon.current_proc() or proc_before)
                    if attempt == 0:
                        continue
                    return {"ok": False, "reply": "", "error": str(exc)[:140], "usage": {}}
            return {"ok": False, "reply": "", "error": "gate failed", "usage": {}}

    async def close_all(self) -> None:
        await self.privileged_daemon.close()
        await self.sandbox_daemon.close()
        await self.gate_daemon.close()


# ==============================================================================
# 统一跨线程常驻 SyncAcpClient：供空间说说、看片精读、手机视觉、记忆提炼、观察舱/桌宠零冷启调用 agy ACP
# ==============================================================================

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


class SyncAcpClient:
    """进程级单例同步 ACP 调度器：独立守护线程运行 asyncio 事件循环，按轨道按需懒启动常驻 `agy acp`。"""

    def __init__(self, *, agy_bin: str, workspace_dir: str, memory_home: str) -> None:
        self.agy_bin = agy_bin or find_agy_bin()
        self.workspace_dir = workspace_dir if (workspace_dir and os.path.isdir(workspace_dir)) else DEFAULT_WORKSPACE
        self.memory_home = memory_home or DEFAULT_MEMORY_HOME
        self.gate_dir = str(Path(self.memory_home) / "gate-sandbox")
        os.makedirs(self.gate_dir, exist_ok=True)
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, name="xiaoxi-sync-acp", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)
        self._daemons: Dict[str, AcpLaneDaemon] = {}
        self._daemons_lock = threading.Lock()
        atexit.register(self.close_sync)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_forever()

    def _get_daemon(self, lane: str) -> AcpLaneDaemon:
        key = str(lane or "oneshot").strip().lower()
        with self._daemons_lock:
            d = self._daemons.get(key)
            if d is not None:
                return d
            if key == "chat":
                d = AcpLaneDaemon(
                    "sync_chat",
                    agy_bin=self.agy_bin,
                    cwd=self.workspace_dir,
                    memory_home=self.memory_home,
                    privileged=True,
                    add_dirs=[self.workspace_dir],
                    log_thinking=True,
                )
            elif key == "phone":
                d = AcpLaneDaemon(
                    "sync_phone",
                    agy_bin=self.agy_bin,
                    cwd=self.gate_dir,
                    memory_home=self.memory_home,
                    privileged=False,
                    add_dirs=[],
                    log_thinking=False,
                )
            elif key == "bili":
                d = AcpLaneDaemon(
                    "sync_bili",
                    agy_bin=self.agy_bin,
                    cwd=self.gate_dir,
                    memory_home=self.memory_home,
                    privileged=False,
                    add_dirs=[],
                    log_thinking=False,
                )
            else:
                d = AcpLaneDaemon(
                    f"sync_{key}",
                    agy_bin=self.agy_bin,
                    cwd=self.gate_dir,
                    memory_home=self.memory_home,
                    privileged=False,
                    add_dirs=[],
                    log_thinking=False,
                )
            self._daemons[key] = d
            return d

    def run_coro(self, coro: Any, timeout: float = 180.0) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def close_sync(self) -> None:
        try:
            if not self._loop.is_running():
                return
            with self._daemons_lock:
                daemons = list(self._daemons.values())
                self._daemons.clear()

            async def _close_all() -> None:
                for d in daemons:
                    try:
                        await d.close()
                    except Exception:
                        pass

            fut = asyncio.run_coroutine_threadsafe(_close_all(), self._loop)
            fut.result(timeout=6.0)
        except Exception:
            pass

    def oneshot(
        self,
        prompt: str,
        *,
        model: str,
        system_instruction: str = "",
        extra_media_paths: Optional[Sequence[str]] = None,
        timeout_sec: float = 90.0,
        lane: str = "oneshot",
        user_preview: str = "",
        allow_web_search: bool = True,
    ) -> Dict[str, Any]:
        inline_imgs: List[str] = []
        allowed_reads: Set[str] = set()
        file_notes: List[str] = []
        for mp in (extra_media_paths or []):
            p_str = str(mp or "").strip()
            if not p_str or not os.path.isfile(p_str):
                continue
            ext = os.path.splitext(p_str)[1].lower()
            if ext in _IMAGE_EXTS:
                inline_imgs.append(p_str)
            else:
                allowed_reads.add(_norm_path(p_str))
                file_notes.append(f"[附带本地媒体文件，请务必调用 `read_file` 完整查看画面并聆听音频: {p_str}]")

        blocks: List[str] = []
        if system_instruction and system_instruction.strip():
            blocks.append(f"[System Instruction]\n{system_instruction.strip()}")
        if file_notes:
            blocks.append("\n".join(file_notes))
        blocks.append(prompt)
        full_prompt = "\n\n".join(blocks)

        daemon = self._get_daemon(lane)
        env = _build_acp_env(self.memory_home)
        eff_model = normalize_agy_model_id(model, default=DEFAULT_AGY_STRONG_MODEL)

        async def _call() -> Dict[str, Any]:
            last_err = ""
            for attempt in range(2):
                proc_before = daemon.current_proc()
                try:
                    res = await daemon.run_prompt(
                        existing_sid=None,
                        prompt=full_prompt,
                        model=eff_model,
                        env=env,
                        timeout_sec=float(timeout_sec),
                        allowed_read_paths=allowed_reads,
                        inline_images=inline_imgs or None,
                        user_preview=(user_preview or prompt)[:160],
                        allow_web_search=allow_web_search,
                    )
                    if res.get("ok") and str(res.get("reply") or "").strip():
                        return res
                    last_err = str(res.get("error") or "empty ACP reply")
                    if attempt == 0:
                        await daemon.close_if_same(daemon.current_proc() or proc_before)
                        continue
                    return res
                except Exception as exc:
                    last_err = str(exc)[:180]
                    await daemon.close_if_same(proc_before)
                    if attempt == 0:
                        continue
                    return {"ok": False, "reply": "", "thinking": "", "error": last_err, "usage": {}, "tools": [], "elapsed_sec": 0.0}
            return {"ok": False, "reply": "", "thinking": "", "error": last_err, "usage": {}, "tools": [], "elapsed_sec": 0.0}

        return self.run_coro(_call(), timeout=float(timeout_sec) + 25.0)

    def chat_turn(
        self,
        *,
        existing_sid: Optional[str],
        prompt: str,
        model: str,
        system_instruction: str = "",
        soul_card: str = "",
        soul_recall: str = "",
        extra_media_paths: Optional[Sequence[str]] = None,
        timeout_sec: float = 120.0,
        user_preview: str = "",
    ) -> Dict[str, Any]:
        inline_imgs: List[str] = []
        allowed_reads: Set[str] = set()
        for mp in (extra_media_paths or []):
            p_str = str(mp or "").strip()
            if not p_str or not os.path.isfile(p_str):
                continue
            ext = os.path.splitext(p_str)[1].lower()
            if ext in _IMAGE_EXTS:
                inline_imgs.append(p_str)
            else:
                allowed_reads.add(_norm_path(p_str))

        daemon = self._get_daemon("chat")
        env = _build_acp_env(self.memory_home)
        eff_model = normalize_agy_model_id(model, default=DEFAULT_AGY_STRONG_MODEL)

        async def _call() -> Dict[str, Any]:
            sid_in = existing_sid
            for attempt in range(2):
                proc_used = None
                try:
                    prepared_sid, created_new = await daemon.prepare_session(
                        existing_sid=sid_in,
                        model=eff_model,
                        env=env,
                    )
                    proc_used = daemon.current_proc()
                    is_first = (not sid_in) or created_new
                    parts: List[str] = []
                    if is_first:
                        if system_instruction and system_instruction.strip():
                            parts.append(f"[System Instruction]\n{system_instruction.strip()}")
                        if soul_card and soul_card.strip():
                            parts.append(f"[L0 核心记忆档案与交接]\n{soul_card.strip()}")
                    if soul_recall and soul_recall.strip():
                        parts.append(f"[dsh-soul 相关回忆]\n{soul_recall.strip()}")
                    parts.append(f"[User Message]\n{prompt}" if is_first else prompt)
                    full_prompt = "\n\n".join(parts)

                    res = await daemon.run_prompt(
                        existing_sid=prepared_sid,
                        prompt=full_prompt,
                        model=eff_model,
                        env=env,
                        timeout_sec=float(timeout_sec),
                        allowed_read_paths=allowed_reads,
                        inline_images=inline_imgs or None,
                        user_preview=(user_preview or prompt)[:200],
                    )
                    if res.get("ok") and str(res.get("reply") or "").strip():
                        return res
                    if attempt == 0:
                        sid_in = None
                        await daemon.close_if_same(proc_used)
                        continue
                    return res
                except Exception as exc:
                    await daemon.close_if_same(proc_used)
                    if attempt == 0:
                        sid_in = None
                        continue
                    return {"ok": False, "reply": "", "thinking": "", "session_id": "", "error": str(exc)[:180], "usage": {}, "elapsed_sec": 0.0}
            return {"ok": False, "reply": "", "thinking": "", "session_id": "", "error": "acp chat failed", "usage": {}, "elapsed_sec": 0.0}

        return self.run_coro(_call(), timeout=float(timeout_sec) + 25.0)


_SYNC_ACP_CLIENT: Optional[SyncAcpClient] = None
_SYNC_ACP_LOCK = threading.Lock()


def get_sync_acp_client(cfg: Optional[Dict[str, Any]] = None) -> SyncAcpClient:
    global _SYNC_ACP_CLIENT
    c = cfg if isinstance(cfg, dict) else {}
    with _SYNC_ACP_LOCK:
        if _SYNC_ACP_CLIENT is None:
            _SYNC_ACP_CLIENT = SyncAcpClient(
                agy_bin=find_agy_bin(),
                workspace_dir=str(c.get("workspace_dir") or DEFAULT_WORKSPACE),
                memory_home=str(c.get("memory_home") or DEFAULT_MEMORY_HOME),
            )
        return _SYNC_ACP_CLIENT


def run_agy_oneshot_sync(
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    tier: str = "strong",
    model: str = "",
    system_instruction: str = "",
    expect_json: bool = False,
    extra_media_paths: Optional[Sequence[str]] = None,
    source: str = "other",
    note: str = "",
    timeout_sec: float = 90.0,
    lane: str = "oneshot",
    allow_web_search: bool = True,
) -> Dict[str, Any]:
    """统一同步 agy ACP 单次调用入口（支持纯文本、JSON、原生图片视觉、本地视频 read_file、联网搜索，零冷启）。"""
    c = cfg if isinstance(cfg, dict) else {}
    eff_model = resolve_agy_model(c, tier=tier, explicit=model)
    client = get_sync_acp_client(c)
    t0 = time.time()
    try:
        raw = client.oneshot(
            prompt,
            model=eff_model,
            system_instruction=system_instruction,
            extra_media_paths=extra_media_paths,
            timeout_sec=timeout_sec,
            lane=lane,
            user_preview=note or prompt[:120],
            allow_web_search=allow_web_search,
        )
    except Exception as exc:
        return {
            "ok": False,
            "text": "",
            "thinking": "",
            "model": eff_model,
            "backend": f"acp:{lane}",
            "latency_ms": round((time.time() - t0) * 1000.0, 1),
            "usage": {},
            "cost_usd": 0.0,
            "grounded": False,
            "error": str(exc)[:200],
        }

    dt_ms = round(float(raw.get("elapsed_sec") or (time.time() - t0)) * 1000.0, 1)
    text = str(raw.get("reply") or "").strip()
    thinking = str(raw.get("thinking") or "").strip()
    tools = list(raw.get("tools") or [])
    usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    ok = bool(raw.get("ok")) and bool(text)
    err = str(raw.get("error") or ("" if ok else "empty response"))

    try:
        from usage_telemetry import record_usage

        record_usage(
            memory_home=str(c.get("memory_home") or DEFAULT_MEMORY_HOME),
            source=source,
            backend=f"acp:{lane}",
            model=eff_model,
            ok=ok,
            latency_ms=dt_ms,
            usage=usage,
            prompt_text=prompt[:800],
            reply_text=text[:800],
            note=note[:80],
        )
    except Exception:
        pass

    return {
        "ok": ok,
        "text": text,
        "thinking": thinking,
        "model": eff_model,
        "backend": f"acp:{lane}",
        "latency_ms": dt_ms,
        "usage": usage,
        "cost_usd": 0.0,
        "grounded": any("search" in str(t).lower() for t in tools),
        "error": err,
    }


def run_agy_session_turn_sync(
    *,
    existing_sid: Optional[str],
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    tier: str = "strong",
    model: str = "",
    system_instruction: str = "",
    soul_card: str = "",
    soul_recall: str = "",
    extra_media_paths: Optional[Sequence[str]] = None,
    source: str = "desk_pet",
    note: str = "",
    user_preview: str = "",
    timeout_sec: float = 120.0,
) -> Dict[str, Any]:
    """统一同步 agy ACP 多轮会话入口（供观察舱/桌宠/鱼鱼窝/MC小屋零冷启对话，复用常驻 sync_chat 守护进程）。"""
    c = cfg if isinstance(cfg, dict) else {}
    eff_model = resolve_agy_model(c, tier=tier, explicit=model)
    client = get_sync_acp_client(c)
    t0 = time.time()
    try:
        raw = client.chat_turn(
            existing_sid=existing_sid,
            prompt=prompt,
            model=eff_model,
            system_instruction=system_instruction,
            soul_card=soul_card,
            soul_recall=soul_recall,
            extra_media_paths=extra_media_paths,
            timeout_sec=timeout_sec,
            user_preview=user_preview or note or prompt[:160],
        )
    except Exception as exc:
        dt_s = time.time() - t0
        return {
            "ok": False,
            "reply": "",
            "thinking": "",
            "session_id": str(existing_sid or ""),
            "model": eff_model,
            "backend": "acp:sync_chat",
            "latency_ms": round(dt_s * 1000.0, 1),
            "elapsed_sec": round(dt_s, 2),
            "usage": {},
            "cost_usd": 0.0,
            "error": str(exc)[:200],
        }
    dt_s = float(raw.get("elapsed_sec") or (time.time() - t0))
    dt_ms = round(dt_s * 1000.0, 1)
    reply = str(raw.get("reply") or "").strip()
    thinking = str(raw.get("thinking") or "").strip()
    sid = str(raw.get("session_id") or existing_sid or "")
    usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    ok = bool(raw.get("ok")) and bool(reply)
    err = str(raw.get("error") or ("" if ok else "empty response"))

    try:
        from usage_telemetry import record_usage

        record_usage(
            memory_home=str(c.get("memory_home") or DEFAULT_MEMORY_HOME),
            source=source,
            backend="acp:sync_chat",
            model=eff_model,
            ok=ok,
            latency_ms=dt_ms,
            usage=usage,
            prompt_text=prompt[:800],
            reply_text=reply[:800],
            note=note[:80],
        )
    except Exception:
        pass

    return {
        "ok": ok,
        "reply": reply,
        "thinking": thinking,
        "session_id": sid,
        "model": eff_model,
        "backend": "acp:sync_chat",
        "latency_ms": dt_ms,
        "elapsed_sec": round(dt_s, 2),
        "usage": usage,
        "cost_usd": 0.0,
        "error": err,
    }
