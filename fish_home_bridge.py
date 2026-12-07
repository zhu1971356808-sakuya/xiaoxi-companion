"""鱼鱼 3D 小窝已正式退场（由 Minecraft 1.21.1 Numen + CPM 小屋替代）。

本模块仅保留轻量空操作兼容桩与纯内存 SVG 涂鸦转 PNG 辅助函数，确保历史调用点零报错、零后台进程、零磁盘镜像。
"""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DEST_ALIASES: Dict[str, str] = {}


def render_svg_to_png_b64(svg_markup: str, title: str = "") -> Optional[str]:
    """保留给 QQ 空间涂鸦发图使用的轻量纯内存 SVG→PNG 转换（resvg_py 可用时生效）。"""
    svg = str(svg_markup or "").strip()
    if "<svg" not in svg.lower():
        return None
    if not re.search(r'xmlns\s*=\s*["\']http://www\.w3\.org/2000/svg["\']', svg, re.IGNORECASE):
        svg = re.sub(r"<svg\b", '<svg xmlns="http://www.w3.org/2000/svg"', svg, count=1, flags=re.IGNORECASE)
    try:
        import resvg_py  # type: ignore

        png_bytes = resvg_py.svg_to_bytes(svg_string=svg, width=960, height=960)
        if png_bytes:
            return base64.b64encode(png_bytes).decode("ascii")
    except Exception:
        pass
    return None


def begin_fish_home_activity(kind: str = "", label: str = "", duration_sec: int = 300) -> Dict[str, Any]:
    return {"ok": False, "retired": True}


def end_fish_home_activity(cooldown_sec: int = 45, label: str = "") -> Dict[str, Any]:
    return {"ok": False, "retired": True}


def check_fish_home_immersive_busy() -> Tuple[bool, str]:
    return False, ""


def cleanup_tmp_imgs(*args: Any, **kwargs: Any) -> int:
    return 0


def sync_fish_home_vitals_async(*args: Any, **kwargs: Any) -> None:
    return None


def sync_fish_home_sleep_async(*args: Any, **kwargs: Any) -> None:
    return None


def sync_mood_mirror(*args: Any, **kwargs: Any) -> None:
    return None


def format_fish_home_brief(*args: Any, **kwargs: Any) -> str:
    return ""


class FishHomeBridge:
    """鱼鱼窝退场后的只读空桩。"""

    def __init__(self, memory_home: str | Path = "", dashboard_port: int = 3018, ws_dir: str = "") -> None:
        self.memory_home = str(memory_home)

    def get_room_health(self, timeout: float = 1.0) -> Dict[str, Any]:
        return {"ok": True, "running": False, "retired": True}

    def get_status(self) -> Dict[str, Any]:
        return {"ok": True, "running": False, "retired": True, "brief": "鱼鱼窝已退场，升级为 MC 1.21.1 小屋"}

    def start_room(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": False, "retired": True, "error": "鱼鱼 3D 小窝已移除，请使用 MC 1.21.1 小屋"}

    def stop_room(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True, "retired": True, "message": "鱼鱼窝已移除"}

    def look_photo(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": False, "retired": True, "error": "鱼鱼窝已移除"}

    def sync_settings(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True, "retired": True}

    def sync_all_mirrors(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"ok": True, "retired": True}

    def check_auth(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def __getattr__(self, name: str) -> Any:
        def _noop(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            return {"ok": False, "retired": True}
        return _noop
