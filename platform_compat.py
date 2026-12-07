"""跨平台兼容层（Windows + macOS Apple Silicon M4 + Linux）。

集中封装路径解析、跨系统 config.json Windows 路径自动重映射、node/agy 可执行文件发现，
以及无弹窗子进程参数，保证小汐全家桶在 Windows 与 macOS M4 上一套代码原生运行。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

IS_WINDOWS = os.name == "nt"
IS_MACOS = os.uname().sysname == "Darwin" if hasattr(os, "uname") else False

_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def default_memory_home() -> str:
    return str(Path.home() / ".xiaoxi-memory")


def default_workspace_dir() -> str:
    return str(Path.home() / ".gemini" / "antigravity" / "xiaoxi-workspace")


def resolve_cross_path(raw: str, fallback: str) -> str:
    """将 config.json 中的路径在跨平台迁移时自动映射到当前系统 HOME 目录。"""
    s = str(raw or "").strip()
    if not s:
        return fallback
    if not IS_WINDOWS and _WIN_ABS_RE.match(s):
        norm = s.replace("\\", "/")
        low = norm.lower()
        for marker, base in (
            ("/.xiaoxi-memory", Path.home() / ".xiaoxi-memory"),
            ("/.gemini/antigravity/xiaoxi-workspace", Path.home() / ".gemini" / "antigravity" / "xiaoxi-workspace"),
            ("/.gemini/antigravity/scratch/snowluma-xiaoxi-qq", Path(__file__).resolve().parent),
        ):
            idx = low.find(marker)
            if idx != -1:
                tail = norm[idx + len(marker):].lstrip("/")
                return str(base / tail) if tail else str(base)
        return fallback
    return os.path.expanduser(s)


def find_node_bin() -> str:
    hit = shutil.which("node")
    if hit:
        return hit
    candidates = (
        [r"C:\Program Files\nodejs\node.exe"]
        if IS_WINDOWS
        else ["/opt/homebrew/bin/node", "/usr/local/bin/node", str(Path.home() / ".nvm/current/bin/node")]
    )
    for c in candidates:
        if os.path.isfile(c):
            return c
    return "node"


def find_agy_bin() -> str:
    hit = shutil.which("agy")
    if hit:
        return hit
    candidates = (
        [str(Path.home() / "AppData/Local/agy/bin/agy.EXE")]
        if IS_WINDOWS
        else [
            "/opt/homebrew/bin/agy",
            "/usr/local/bin/agy",
            str(Path.home() / ".local/bin/agy"),
            "/Applications/Antigravity.app/Contents/Resources/app/bin/agy",
        ]
    )
    for c in candidates:
        if os.path.isfile(c):
            return c
    return "agy"


def subprocess_hidden_kwargs() -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": si}
