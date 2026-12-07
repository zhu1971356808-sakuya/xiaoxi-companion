#!/usr/bin/env python3
"""小汐双通道安卓手机操控引擎（在家自动 ADB / 在外自动 Remote MCP）。

架构设计：
1. 自动路由 (`mode = "auto"`):
   - 通道 1（在家快通道 · `adb`）：探测本机 USB ADB 或局域网无线 ADB（`adb_wifi_host`），
     支持 `Mobilerun Portal` 无障碍 ContentProvider 协同（优先）与原生 `uiautomator dump` + `screencap` 回退，
     自动兼容中文输入（Portal Keyboard / ADBKeyboard / 剪贴板粘贴）。
   - 通道 2（外出远程通道 · `mcp`）：当本机 ADB 离线时，自动切换至运行在安卓手机上的
     `danielealbano/android-remote-control-mcp`（标准 Streamable HTTP MCP JSON-RPC 2.0，
     支持手机自带 E2E 加密 HTTPS 隧道、Cloudflare Tunnel 或自建反代），并动态通过 `tools/list`
     识别不同设备 slug 的工具名。
2. 大脑规划：直接复用 `agy_acp_client.run_agy_oneshot_sync` 常驻 ACP 通道（零冷启、零外部 API），
   每步结合「精简编号 UI 控件树 + 缩放后截屏」决策下一步操作，支持 `tap_element` 精准点击控件中心。
3. 安全护栏：
   - 敏感包名黑名单（支付宝、微信支付、银行、钱包等）与危险文案关键词（确认支付、输入支付密码、恢复出厂等）命中即硬熔断停手；
   - 默认仅响应主人主动下达的任务（不交由后台小脑乱点）；支持步数上限与随时紧急中止。
4. 多入口复用：
   - QQ 聊天标签 `[PHONE: 任务描述]` / `[PHONE_SNAP]`（经 `resolve_phone_tags`）；
   - 观测站 Web/手机端实时控制面板 (`/api/phone/*`)；
   - 命令行 CLI (`python xiaoxi_phone.py --status | --snap | --task "..."`).
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime
import io
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from PIL import Image, ImageDraw, ImageFont

from usage_telemetry import DEFAULT_MEMORY_HOME
import xiaoxi_game_soul as xgs
import xiaoxi_mumu_fast as xmf
import xiaoxi_maa_bridge as xmaa
import xiaoxi_game_bus as xgb

log = logging.getLogger("xiaoxi-phone")
_FILE_IO_LOCK = threading.RLock()
_VALID_KEYCODE_RE = re.compile(r"^(KEYCODE_)?[A-Z0-9_]+$")
_VALID_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]*$")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _atomic_write_json(path: Path, data: Any, *, trailing_newline: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + ("\n" if trailing_newline else "")
    with _FILE_IO_LOCK:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            last_err: Optional[Exception] = None
            for attempt in range(5):
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError as exc:
                    last_err = exc
                    time.sleep(0.03 * (attempt + 1))
            if last_err is not None:
                raise last_err
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"

PHONE_TAG_RE = re.compile(r"\[PHONE[:：]\s*([^\]]+)\]", re.IGNORECASE)
PHONE_SNAP_RE = re.compile(r"\[PHONE_SNAP\]", re.IGNORECASE)
GAME_PLAY_TAG_RE = re.compile(r"\[GAME_PLAY[:：]\s*([^\]]+)\]", re.IGNORECASE)
GAME_STOP_TAG_RE = re.compile(r"\[GAME_STOP\]", re.IGNORECASE)
GAME_PAUSE_TAG_RE = re.compile(r"\[GAME_PAUSE\]", re.IGNORECASE)
GAME_RESUME_TAG_RE = re.compile(r"\[GAME_RESUME\]", re.IGNORECASE)
GAME_HINT_TAG_RE = re.compile(r"\[GAME_HINT[:：]\s*([^\]]+)\]", re.IGNORECASE)
MAA_RUN_TAG_RE = re.compile(r"\[MAA_RUN[:：]\s*([^\]]+)\]", re.IGNORECASE)

_LIVE_NOTES_LOCK = threading.Lock()
_LIVE_MASTER_NOTES: List[str] = []


def inject_live_master_note(
    note: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    replace_goal: bool = False,
) -> bool:
    """当小汐正在沉浸连玩时，将老大在 QQ 里的实时提醒或新目标跨进程写入指令信箱并同步进本进程队列。
    - `replace_goal=True` 时发送 `goal` 指令，直接覆写当前运行中的主目标 `task`（彻底解决 4 步失忆问题）。
    """
    clean = str(note or "").strip()[:220]
    if not clean:
        return False
    live = xgb.read_live_game_state(cfg)
    if not (_RUNTIME_STATE.get("running") or live.get("running")):
        return False
    cmd_kind = "goal" if replace_goal else "hint"
    xgb.send_game_control_cmd(cmd_kind, payload=clean, origin="master_qq", cfg=cfg)
    marker = f"GOAL::{clean}" if replace_goal else clean
    with _LIVE_NOTES_LOCK:
        if not _LIVE_MASTER_NOTES or _LIVE_MASTER_NOTES[-1] != marker:
            _LIVE_MASTER_NOTES.append(marker)
            if len(_LIVE_MASTER_NOTES) > 6:
                del _LIVE_MASTER_NOTES[:-6]
    return True


def pop_live_master_notes() -> List[str]:
    with _LIVE_NOTES_LOCK:
        if not _LIVE_MASTER_NOTES:
            return []
        out = list(_LIVE_MASTER_NOTES)
        _LIVE_MASTER_NOTES.clear()
        return out


def clear_live_master_notes() -> None:
    with _LIVE_NOTES_LOCK:
        _LIVE_MASTER_NOTES.clear()

DEFAULT_BLOCKED_PACKAGES: Tuple[str, ...] = (
    "com.eg.android.AlipayGphone",
    "com.unionpay",
    "com.icbc",
    "com.chinamworld.main",
    "com.cmbchina",
    "com.android.bankabc",
    "com.bankcomm",
    "com.boc.bocsoft.phonebanking",
    "com.google.android.apps.walletnfcrel",
    "com.samsung.android.spay",
    "com.android.vending",
    "com.onepassword",
    "com.x8bit.bitwarden",
)

DEFAULT_BLOCKED_KEYWORDS: Tuple[str, ...] = (
    "确认支付",
    "立即付款",
    "输入支付密码",
    "验证支付密码",
    "指纹支付",
    "人脸支付",
    "确认转账",
    "立即转账",
    "确认免密",
    "确认充值",
    "立即充值",
    "购买宝石",
    "恢复出厂设置",
    "清除所有数据",
    "課金",
    "ジュエル購入",
    "有償ジュエル",
    "購入を完了",
    "ワンタップで購入",
    "Google Play 決済",
)

COMMON_APP_PACKAGES: Dict[str, str] = {
    "微信": "com.tencent.mm",
    "wechat": "com.tencent.mm",
    "qq": "com.tencent.mobileqq",
    "b站": "tv.danmaku.bili",
    "哔哩哔哩": "tv.danmaku.bili",
    "bilibili": "tv.danmaku.bili",
    "网易云": "com.netease.cloudmusic",
    "网易云音乐": "com.netease.cloudmusic",
    "qq音乐": "com.tencent.qqmusic",
    "spotify": "com.spotify.music",
    "youtube": "com.google.android.youtube",
    "油管": "com.google.android.youtube",
    "抖音": "com.ss.android.ugc.aweme",
    "小红书": "com.xingin.xhs",
    "微博": "com.sina.weibo",
    "知乎": "com.zhihu.android",
    "淘宝": "com.taobao.taobao",
    "京东": "com.jingdong.app.mall",
    "拼多多": "com.xunmeng.pinduoduo",
    "美团": "com.sankuai.meituan",
    "饿了么": "me.ele",
    "高德": "com.autonavi.minimap",
    "高德地图": "com.autonavi.minimap",
    "百度地图": "com.baidu.BaiduMap",
    "chrome": "com.android.chrome",
    "浏览器": "com.android.chrome",
    "telegram": "org.telegram.messenger",
    "tg": "org.telegram.messenger",
    "x": "com.twitter.android",
    "twitter": "com.twitter.android",
    "设置": "com.android.settings",
    "settings": "com.android.settings",
    "相机": "com.android.camera2",
    "时钟": "com.google.android.deskclock",
    "闹钟": "com.google.android.deskclock",
    "日历": "com.google.android.calendar",
    "计算器": "com.google.android.calculator",
    "相册": "com.google.android.apps.photos",
    "clash": "com.github.metacubex.clash.meta",
    "pixiv": "jp.pxv.android",
    "lofter": "com.lofter.android",
    "贴吧": "com.baidu.tieba",
    "nga": "gov.pianzong.androidnga",
    "taptap": "com.taptap",
    "豆瓣": "com.douban.frodo",
    "闲鱼": "com.taobao.idlefish",
    "旅行青蛙": "jp.co.hit_point.tabikaeru",
    "月兔漫游": "com.hyperbeard.odyssey",
    "猫咪后院": "jp.co.hit_point.nekoatsume",
    "米家": "com.xiaomi.smarthome",
    "米游社": "com.mihoyo.hyperion",
    "森空岛": "com.hypergryph.skland",
    "菜鸟": "com.cainiao.wireless",
    "学园偶像大师": "com.bandainamcoent.idolmaster_gakuen",
    "学马士": "com.bandainamcoent.idolmaster_gakuen",
    "学マス": "com.bandainamcoent.idolmaster_gakuen",
    "蔚蓝档案": "com.bilibili.star.bili",
    "明日方舟": "com.hypergryph.arknights",
    "终末地": "com.hypergryph.endfield",
    "fgo": "com.bilibili.fatego",
}

PKG_TO_FRIENDLY_NAME: Dict[str, str] = {}
for _k_app, _v_pkg in COMMON_APP_PACKAGES.items():
    if _v_pkg not in PKG_TO_FRIENDLY_NAME or any("\u4e00" <= ch <= "\u9fff" for ch in _k_app):
        if _v_pkg not in PKG_TO_FRIENDLY_NAME:
            PKG_TO_FRIENDLY_NAME[_v_pkg] = _k_app

SAFE_SYSTEM_PACKAGE_HINTS: Tuple[str, ...] = (
    "launcher",
    "systemui",
    "permissioncontroller",
    "android.intent",
    "inputmethod",
    "adbkeyboard",
    "mobilerun.portal",
    "droidrun.portal",
)

DEFAULT_AUTONOMOUS_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "cooldown_min": 30,
    "daily_limit": 0,          # 0 = 每日次数不限
    "daily_play_minutes": 0,   # 0 = 每日游玩总时长不限，想玩多久玩多久
    "max_session_minutes": 0,  # 0 = 单次连玩不限时，玩到尽兴自己收尾
    "continuous_play": True,
    "segment_steps": 10,
    "max_steps": 10,
    "off_game_guide_enabled": True,
    "daily_guide_limit": 2,    # 每日局外自主查攻略上限（严格按需，避免刷屏）
    "guide_cooldown_min": 180,
    "boredom_threshold": 42,
    "quiet_hours": [1, 8],
    "allow_qq_share": True,
    "share_threshold": 8,
    "whitelist_apps": [],
}

DEFAULT_PHONE_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "mode": "auto",  # auto | mumu | adb | mcp
    "mumu_path": "",
    "mumu_instance_id": 0,
    "local_ocr_enabled": False,
    "smart_fast_brain": True,
    "reflex_auto_tap": True,
    "maa_gakumasu_dir": r"D:\MaaGakumasu",
    "adb_path": r"C:\DevTools\android-sdk\platform-tools\adb.exe",
    "adb_serial": "",
    "adb_wifi_host": "",
    "use_mobilerun_portal": True,
    "remote_mcp_url": "",
    "remote_mcp_token": "",
    "remote_mcp_use_proxy": True,
    "max_steps": 14,
    "model": "gemini-3.8-flash",
    "use_agy_main_brain_vision": True,
    "deep_thinking": True,
    "thinking_level": "medium",
    "game_immersion": True,
    "blocked_packages": list(DEFAULT_BLOCKED_PACKAGES),
    "blocked_keywords": list(DEFAULT_BLOCKED_KEYWORDS),
    "autonomous": dict(DEFAULT_AUTONOMOUS_CONFIG),
}

_TASK_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
_RUNTIME_STATE: Dict[str, Any] = {
    "running": False,
    "task_id": "",
    "task": "",
    "app_name": "",
    "continuous_flow": False,
    "session_budget_sec": 0,
    "elapsed_sec": 0.0,
    "transport": "",
    "device_label": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "current_step": 0,
    "max_steps": 14,
    "status": "idle",  # idle | running | done | failed | stopped | blocked
    "summary": "",
    "error": "",
    "blocked_by_safety": False,
    "last_screenshot": "",
    "last_screenshot_url": "",
    "steps": [],
}


# --------------------------------------------------------------------------- Config & Paths
def _load_full_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get_phone_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    full = _load_full_cfg(cfg)
    raw = full.get("phone_control") if isinstance(full.get("phone_control"), dict) else {}
    merged = dict(DEFAULT_PHONE_CONFIG)
    merged.update(raw)
    if not isinstance(merged.get("blocked_packages"), list):
        merged["blocked_packages"] = list(DEFAULT_BLOCKED_PACKAGES)
    else:
        merged["blocked_packages"] = list(dict.fromkeys(list(DEFAULT_BLOCKED_PACKAGES) + list(merged["blocked_packages"])))
    if not isinstance(merged.get("blocked_keywords"), list):
        merged["blocked_keywords"] = list(DEFAULT_BLOCKED_KEYWORDS)
    else:
        merged["blocked_keywords"] = list(dict.fromkeys(list(DEFAULT_BLOCKED_KEYWORDS) + list(merged["blocked_keywords"])))
    auto_raw = raw.get("autonomous") if isinstance(raw.get("autonomous"), dict) else {}
    auto_merged = dict(DEFAULT_AUTONOMOUS_CONFIG)
    auto_merged.update(auto_raw)
    if not isinstance(auto_merged.get("whitelist_apps"), list):
        auto_merged["whitelist_apps"] = []
    if not isinstance(auto_merged.get("quiet_hours"), list) or len(auto_merged["quiet_hours"]) != 2:
        auto_merged["quiet_hours"] = [1, 8]
    merged["autonomous"] = auto_merged
    return merged


def save_phone_cfg(updates: Dict[str, Any]) -> Dict[str, Any]:
    with _FILE_IO_LOCK:
        full = _load_full_cfg()
        cur = get_phone_cfg(full)
        allowed_keys = (
            "enabled",
            "mode",
            "mumu_instance_id",
            "local_ocr_enabled",
            "smart_fast_brain",
            "reflex_auto_tap",
            "maa_gakumasu_dir",
            "adb_serial",
            "adb_wifi_host",
            "use_mobilerun_portal",
            "remote_mcp_url",
            "remote_mcp_token",
            "remote_mcp_use_proxy",
            "max_steps",
            "model",
            "deep_thinking",
            "thinking_level",
            "game_immersion",
            "blocked_packages",
            "blocked_keywords",
        )
        for k in allowed_keys:
            if k not in updates:
                continue
            val = updates[k]
            if k == "remote_mcp_token" and val in ("***", "••••••"):
                continue
            if k == "mode" and str(val) not in ("auto", "mumu", "adb", "mcp"):
                continue
            if k == "max_steps":
                try:
                    val = max(3, min(30, int(val)))
                except Exception:
                    continue
            cur[k] = val
        if isinstance(updates.get("autonomous"), dict):
            auto_cur = dict(cur.get("autonomous") or DEFAULT_AUTONOMOUS_CONFIG)
            au = updates["autonomous"]
            for ak in ("enabled", "allow_qq_share", "continuous_play", "off_game_guide_enabled"):
                if ak in au:
                    auto_cur[ak] = bool(au[ak])
            for ak, lo, hi in (
                ("cooldown_min", 0, 720),
                ("daily_limit", 0, 999),
                ("daily_play_minutes", 0, 1440),
                ("max_session_minutes", 0, 720),
                ("segment_steps", 5, 25),
                ("max_steps", 3, 24),
                ("daily_guide_limit", 0, 999),
                ("guide_cooldown_min", 0, 1440),
                ("boredom_threshold", 0, 95),
                ("share_threshold", 1, 10),
            ):
                if ak in au:
                    try:
                        auto_cur[ak] = max(lo, min(hi, int(au[ak])))
                    except Exception:
                        pass
            if isinstance(au.get("quiet_hours"), list) and len(au["quiet_hours"]) == 2:
                try:
                    auto_cur["quiet_hours"] = [max(0, min(23, int(au["quiet_hours"][0]))), max(0, min(23, int(au["quiet_hours"][1])))]
                except Exception:
                    pass
            if isinstance(au.get("whitelist_apps"), list):
                cleaned_wl: List[Dict[str, str]] = []
                seen_pkgs: set = set()
                for item in au["whitelist_apps"]:
                    if isinstance(item, str) and item.strip():
                        pkg = item.strip()
                        name = PKG_TO_FRIENDLY_NAME.get(pkg, pkg.split(".")[-1])
                        hint = ""
                    elif isinstance(item, dict):
                        pkg = str(item.get("package") or "").strip()
                        name = str(item.get("name") or PKG_TO_FRIENDLY_NAME.get(pkg, pkg.split(".")[-1])).strip()
                        hint = str(item.get("hint") or "").strip()[:120]
                    else:
                        continue
                    if pkg and pkg not in seen_pkgs:
                        seen_pkgs.add(pkg)
                        cleaned_wl.append({"package": pkg, "name": name or pkg, "hint": hint})
                auto_cur["whitelist_apps"] = cleaned_wl
            cur["autonomous"] = auto_cur
        full["phone_control"] = cur
        _atomic_write_json(CONFIG_PATH, full, trailing_newline=True)
        return cur


def _journal_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    p = Path(_memory_home(cfg)) / "phone_journal.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _play_now_signal_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    p = Path(_memory_home(cfg)) / "phone_play_now.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_phone_journal(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    fp = _journal_file(cfg)
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    default = {
        "daily_date": today,
        "daily_count": 0,
        "daily_play_sec": 0.0,
        "daily_guide_count": 0,
        "last_auto_play_at": 0.0,
        "last_guide_at": 0.0,
        "entries": [],
    }
    if not fp.is_file():
        return default
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
    except Exception:
        return default
    if data.get("daily_date") != today:
        data["daily_date"] = today
        data["daily_count"] = 0
        data["daily_play_sec"] = 0.0
        data["daily_guide_count"] = 0
    for k, dv in (("daily_play_sec", 0.0), ("daily_guide_count", 0), ("last_guide_at", 0.0)):
        data.setdefault(k, dv)
    if not isinstance(data.get("entries"), list):
        data["entries"] = []
    return data


def _save_phone_journal(data: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> None:
    _atomic_write_json(_journal_file(cfg), data)


def append_phone_journal(
    entry: Dict[str, Any],
    *,
    is_autonomous: bool = True,
    elapsed_sec: float = 0.0,
    kind: str = "play",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    with _FILE_IO_LOCK:
        data = load_phone_journal(cfg)
        now = time.time()
        dur = max(0.0, float(elapsed_sec or entry.get("duration_sec") or 0.0))
        rec = {
            "id": str(entry.get("id") or f"pj_{int(now * 1000) % 100000000}"),
            "ts": int(now),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            "kind": kind,
            "autonomous": bool(is_autonomous),
            "duration_sec": round(dur, 1),
            "transport": str(entry.get("transport") or ""),
            "app_package": str(entry.get("app_package") or ""),
            "app_name": str(entry.get("app_name") or ""),
            "goal": str(entry.get("goal") or "")[:160],
            "play_note": str(entry.get("play_note") or "")[:360],
            "learned": str(entry.get("learned") or "")[:360],
            "share_score": int(entry.get("share_score") or 0),
            "shared_qq": bool(entry.get("shared_qq", False)),
            "screenshot_url": str(entry.get("screenshot_url") or ""),
            "screenshot_path": str(entry.get("screenshot_path") or ""),
        }
        data["entries"].insert(0, rec)
        data["entries"] = data["entries"][:35]
        if is_autonomous and kind == "play":
            data["daily_count"] = int(data.get("daily_count") or 0) + 1
            data["daily_play_sec"] = round(float(data.get("daily_play_sec") or 0.0) + dur, 1)
            data["last_auto_play_at"] = now
        _save_phone_journal(data, cfg)
        return rec


def record_off_game_guide(
    game_name: str,
    query: str,
    takeaway: str,
    *,
    package: str = "",
    reason: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """记录小汐局外空闲时自主查阅的一篇攻略，计入当日局外查攻略配额并显示在手账中。"""
    with _FILE_IO_LOCK:
        data = load_phone_journal(cfg)
        now = time.time()
        data["daily_guide_count"] = int(data.get("daily_guide_count") or 0) + 1
        data["last_guide_at"] = now
        rec = {
            "id": f"pg_{int(now * 1000) % 100000000}",
            "ts": int(now),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            "kind": "off_game_guide",
            "autonomous": True,
            "duration_sec": 0.0,
            "transport": "web_search",
            "app_package": package,
            "app_name": f"{game_name} · 局外查攻略",
            "goal": f"[{reason or '自主研究'}] {query}"[:160],
            "play_note": f"局外查了《{game_name}》攻略（{query[:36]}）：{takeaway[:260]}",
            "learned": takeaway[:320],
            "share_score": 0,
            "shared_qq": False,
            "screenshot_url": "",
            "screenshot_path": "",
        }
        data["entries"].insert(0, rec)
        data["entries"] = data["entries"][:35]
        _save_phone_journal(data, cfg)
        return rec


def touch_off_game_guide_cooldown(cfg: Optional[Dict[str, Any]] = None) -> None:
    """刷新局外查攻略冷却时间戳（用于主脑判断无需查询或命中已有笔记去重时，避免短时间反复唤醒主脑）。"""
    with _FILE_IO_LOCK:
        data = load_phone_journal(cfg)
        data["last_guide_at"] = time.time()
        _save_phone_journal(data, cfg)


def get_active_play_banner(
    *,
    include_screenshot: bool = True,
    compact: bool = False,
    cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """跨进程读取实时游戏运行快照（兼容视觉手打与 MaaGakumasu、兼容 bridge 与桌宠），让小汐随时清楚自己此刻具体在干嘛！"""
    live = xgb.read_live_game_state(cfg)
    if not live.get("running"):
        # 兜底检查本进程内存态
        if not _RUNTIME_STATE.get("running"):
            return ""
        live = {
            "running": True,
            "paused": False,
            "engine": "visual_agent",
            "app_name": _RUNTIME_STATE.get("app_name") or _RUNTIME_STATE.get("task") or "游戏",
            "goal": _RUNTIME_STATE.get("task") or "",
            "started_at": _RUNTIME_STATE.get("started_at") or 0.0,
            "current_step": _RUNTIME_STATE.get("current_step") or 0,
            "transport": _RUNTIME_STATE.get("transport") or "mumu",
            "continuous_flow": _RUNTIME_STATE.get("continuous_flow", False),
            "latest_screenshot": _RUNTIME_STATE.get("last_screenshot") or "",
            "recent_observations": [],
            "last_action": "",
        }
    app = str(live.get("app_name") or "游戏").strip()[:36]
    eng = str(live.get("engine") or "visual_agent")
    paused = bool(live.get("paused", False))
    started = float(live.get("started_at") or 0.0)
    elapsed_min = max(0.1, (time.time() - started) / 60.0) if started > 0 else 0.1
    step = int(live.get("current_step") or 0)
    phase = str(live.get("phase_guess") or "").strip()
    tr = str(live.get("transport") or "mumu").lower()
    dev = "电脑本地 MuMu 模拟器 12" if tr == "mumu" else "安卓平板/手机"
    eng_txt = "MaaGakumasu 极速代理" if eng == "maa_gakumasu" else ("无上限沉浸连玩" if live.get("continuous_flow") else "操作中")
    if paused:
        eng_txt = "已挂起暂停中（保留当前画面）"
    goal = str(live.get("goal") or "").strip()[:90]
    last_act = str(live.get("last_action") or "").strip()[:100]
    obs_list = [str(x).strip()[:95] for x in (live.get("recent_observations") or [])[-5:] if str(x or "").strip()]
    milestones_list = [str(x).strip()[:100] for x in (live.get("milestones") or [])[-8:] if str(x or "").strip()]
    guides_list = [str(x).strip()[:85] for x in (live.get("recent_guides") or [])[-2:] if str(x or "").strip()]
    snap_p = str(live.get("latest_screenshot") or "").strip()

    if compact:
        tail_obs = obs_list[-1] if obs_list else last_act
        return (
            f"【实时状态 · 正在玩游戏】你此刻正开着{dev}玩「{app}」"
            f"（{eng_txt}，已玩 {elapsed_min:.1f} 分钟"
            + (f"，当前：{phase}" if phase else f"，第 {step} 步")
            + (f"，刚才画面：{tail_obs}" if tail_obs else "")
            + "）。"
        )

    lines = [
        f"【实时状态 · 正在玩游戏（你此刻亲眼看到的实况）】",
        f"- 当前设备与模式：{dev} | 「{app}」| {eng_txt} | 已玩 {elapsed_min:.1f} 分钟 | 第 {step} 步" + (f" ({phase})" if phase else ""),
    ]
    if goal:
        lines.append(f"- 本轮目标：{goal}")
    if last_act:
        lines.append(f"- 刚刚执行：{last_act}")
    if milestones_list:
        lines.append("- 本局关键里程碑（永久保留，绝不失忆）：")
        for ms in milestones_list:
            lines.append(f"  * {ms}")
    if obs_list:
        lines.append("- 最近看到的画面与台词：")
        for o in obs_list:
            lines.append(f"  · {o}")
    if guides_list:
        lines.append("- 本局刚查过的攻略：" + "；".join(guides_list))
    if include_screenshot and snap_p and Path(snap_p).is_file():
        lines.append(f"[收到图片已暂存至本地: {snap_p}]")
    lines.append(
        "【随时响应老大的 4 级控制标签】"
        "普通闲聊直接自然接话（游戏继续不中断）；"
        "老大给游戏下具体指令（如别跳剧情/点哪张卡/买道具/抽卡）时另起一行附 `[GAME_HINT: 明确动作要求]` 2秒内照做；"
        "老大叫你先停一下保留进度附 `[GAME_PAUSE]`，喊接着玩附 `[GAME_RESUME]`；"
        "老大喊彻底别玩了/急停附 `[GAME_STOP]`（对视觉手打和 Maa 均秒停）。"
    )
    return "\n".join(lines)


def request_play_now_signal(
    goal_hint: str = "",
    app_package: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    *,
    origin: str = "dashboard",
    force_direct: bool = False,
    play_mode: str = "",
    maa_options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    payload = {
        "ts": time.time(),
        "goal_hint": str(goal_hint or "").strip()[:160],
        "app_package": str(app_package or "").strip()[:120],
        "origin": str(origin or "dashboard").strip()[:32],
        "force_direct": bool(force_direct),
        "play_mode": str(play_mode or "").strip()[:40],
        "maa_options": dict(maa_options) if isinstance(maa_options, dict) else {},
    }
    _play_now_signal_file(cfg).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "queued": True, **payload}


def consume_play_now_signal(cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    fp = _play_now_signal_file(cfg)
    if not fp.is_file():
        return None
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        fp.unlink(missing_ok=True)
        if isinstance(data, dict) and (time.time() - float(data.get("ts") or 0)) < 300:
            return data
    except Exception:
        try:
            fp.unlink(missing_ok=True)
        except Exception:
            pass
    return None


def _memory_home(cfg: Optional[Dict[str, Any]] = None) -> str:
    full = _load_full_cfg(cfg)
    return str(full.get("memory_home") or DEFAULT_MEMORY_HOME)


def get_snaps_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    d = Path(_memory_home(cfg)) / "phone_snaps"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _prune_old_snaps(snaps_dir: Path, keep: int = 40) -> None:
    try:
        files = sorted(snaps_dir.glob("snap_*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            try:
                old.unlink()
            except Exception:
                pass
    except Exception:
        pass


def _state_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    p = Path(_memory_home(cfg)) / "phone_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _persist_state(cfg: Optional[Dict[str, Any]] = None) -> None:
    try:
        snap = dict(_RUNTIME_STATE)
        _atomic_write_json(_state_file(cfg), snap)
    except Exception:
        pass


def _detect_local_proxy_url() -> str:
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        v = str(os.environ.get(k) or "").strip()
        if v:
            return v
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as key:
                en, _ = winreg.QueryValueEx(key, "ProxyEnable")
                srv, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(en or 0) == 1 and str(srv or "").strip():
                pu = str(srv).strip()
                return pu if "://" in pu else "http://" + pu
        except Exception:
            pass
    # 探测本地常见代理端口（即使 Windows System Proxy 关闭也能直连 Clash Verge / sing-box）
    import socket

    for port in (7897, 7890, 10809):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.15)
        try:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return f"http://127.0.0.1:{port}"
        except Exception:
            pass
        finally:
            s.close()
    return ""


def _is_lan_or_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    if host.startswith(("192.168.", "10.", "100.")) or host.endswith(".local"):
        return True
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return True
    return False


# --------------------------------------------------------------------------- Data Models
@dataclass
class UIElement:
    idx: int
    text: str
    desc: str
    cls: str
    res_id: str
    bounds: Tuple[int, int, int, int]
    clickable: bool = False
    editable: bool = False
    scrollable: bool = False

    @property
    def center(self) -> Tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    def to_line(self) -> str:
        label = self.text or self.desc or (self.res_id.split("/")[-1] if "/" in self.res_id else self.res_id) or self.cls.split(".")[-1]
        label = re.sub(r"\s+", " ", label).strip()[:48]
        flags = []
        if self.clickable:
            flags.append("点")
        if self.editable:
            flags.append("输")
        if self.scrollable:
            flags.append("滑")
        cx, cy = self.center
        ftag = f"({'/'.join(flags)})" if flags else ""
        return f"[{self.idx}] {label} {ftag} @({cx},{cy})"


@dataclass
class ScreenState:
    transport: str
    device_label: str
    package: str = ""
    activity: str = ""
    width: int = 1080
    height: int = 2400
    elements: List[UIElement] = field(default_factory=list)
    ocr_boxes: List[Dict[str, Any]] = field(default_factory=list)
    raw_tree_text: str = ""
    screenshot_path: Optional[Path] = None
    ai_image_path: Optional[Path] = None

    def ui_summary_text(self, max_elements: int = 65) -> str:
        if self.elements:
            lines = [el.to_line() for el in self.elements[:max_elements]]
            return "\n".join(lines)
        if self.raw_tree_text:
            return self.raw_tree_text[:4500]
        return "（游戏/画布界面无系统控件树，请直接看截图输出 0~1000 归一化坐标）"

    def all_visible_text(self) -> str:
        parts = [self.package, self.activity]
        for el in self.elements:
            if el.text:
                parts.append(el.text)
            if el.desc:
                parts.append(el.desc)
        if self.raw_tree_text:
            parts.append(self.raw_tree_text[:4000])
        return "\n".join(parts)


def _prepare_ai_image(src_png: Path) -> Path:
    """将高分手机截图压缩为 <=720px 宽 JPEG 给视觉模型识图，省 70% 视觉 Token 且更快。"""
    try:
        out = src_png.with_suffix(".ai.jpg")
        with Image.open(src_png) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w > 720:
                nh = max(1, int(h * 720 / w))
                im = im.resize((720, nh), Image.Resampling.BILINEAR)
            im.save(out, format="JPEG", quality=75, optimize=False)
        return out
    except Exception:
        return src_png


_GRID_FONT_CACHE: Optional[Any] = None


def _get_grid_font(size: int = 12) -> Any:
    global _GRID_FONT_CACHE
    if _GRID_FONT_CACHE is not None:
        return _GRID_FONT_CACHE
    for fp in (
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\consola.ttf",
    ):
        if Path(fp).is_file():
            try:
                _GRID_FONT_CACHE = ImageFont.truetype(fp, size)
                return _GRID_FONT_CACHE
            except Exception:
                pass
    _GRID_FONT_CACHE = ImageFont.load_default()
    return _GRID_FONT_CACHE


def _annotate_vision_grid(
    src_img: Optional[Path],
    *,
    last_click: Optional[Dict[str, Any]] = None,
) -> Optional[Path]:
    """仅给视觉模型/主脑看的标尺辅助图（绝不污染发给老大的原图）：
    1. 叠加半透明 0~1000 归一化坐标网格（每 100 格标线 + 边缘 50 半格刻度 + 四边黑底高对比数字刻度）；
    2. 若提供 `last_click`（上一步实际落点），绘制醒目红色靶心圆环十字与 `LAST(x,y)` 标签，帮模型直观纠偏小按钮。
    """
    if not src_img or not src_img.is_file():
        return src_img
    try:
        out = src_img.with_name("latest_vision_grid.jpg")
        with Image.open(src_img) as base_raw:
            base = base_raw.convert("RGBA")
        w, h = base.size
        if w > 720:
            nh = max(1, int(round(h * 720.0 / float(w))))
            base = base.resize((720, nh), Image.Resampling.BILINEAR)
            w, h = base.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        font = _get_grid_font(11 if min(w, h) < 600 else 13)

        # 1) 100 步长主网格线 + 50 步长边缘短刻度
        for val in range(50, 1000, 50):
            gx = int(round(val * w / 1000.0))
            gy = int(round(val * h / 1000.0))
            if val % 100 == 0:
                col = (0, 255, 255, 130) if val == 500 else (0, 235, 255, 82)
                draw.line([(gx, 0), (gx, h)], fill=col, width=1)
                draw.line([(0, gy), (w, gy)], fill=col, width=1)
                lbl = str(val)
                # 顶部 & 底部 X 刻度
                for ty in (2, max(2, h - 18)):
                    bx = max(2, min(w - 28, gx - 12))
                    draw.rectangle([bx - 1, ty, bx + 25, ty + 14], fill=(0, 0, 0, 165))
                    draw.text((bx + 1, ty), lbl, fill=(255, 248, 150, 245), font=font)
                # 左侧 & 右侧 Y 刻度
                for lx in (2, max(2, w - 28)):
                    by = max(18, min(h - 32, gy - 7))
                    draw.rectangle([lx - 1, by, lx + 25, by + 14], fill=(0, 0, 0, 165))
                    draw.text((lx + 1, by), lbl, fill=(255, 248, 150, 245), font=font)
            else:
                tick_col = (0, 235, 255, 135)
                draw.line([(gx, 0), (gx, 8)], fill=tick_col, width=1)
                draw.line([(gx, h - 8), (gx, h)], fill=tick_col, width=1)
                draw.line([(0, gy), (8, gy)], fill=tick_col, width=1)
                draw.line([(w - 8, gy), (w, gy)], fill=tick_col, width=1)

        # 2) 上一步落点红色靶心标记（点偏一眼就能纠偏！）
        if isinstance(last_click, dict) and last_click.get("nx") is not None and last_click.get("ny") is not None:
            nx = max(0, min(1000, int(round(float(last_click["nx"])))))
            ny = max(0, min(1000, int(round(float(last_click["ny"])))))
            cx = int(round(nx * w / 1000.0))
            cy = int(round(ny * h / 1000.0))
            red = (255, 42, 42, 240)
            white = (255, 255, 255, 235)
            # 外白描边 + 红圈双环 + 十字准星
            draw.ellipse([cx - 17, cy - 17, cx + 17, cy + 17], outline=white, width=3)
            draw.ellipse([cx - 15, cy - 15, cx + 15, cy + 15], outline=red, width=2)
            draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=red, outline=white, width=1)
            draw.line([(cx - 22, cy), (cx - 7, cy)], fill=red, width=2)
            draw.line([(cx + 7, cy), (cx + 22, cy)], fill=red, width=2)
            draw.line([(cx, cy - 22), (cx, cy - 7)], fill=red, width=2)
            draw.line([(cx, cy + 7), (cx, cy + 22)], fill=red, width=2)
            # 若上步是滑动，画滑动轨迹红线
            if last_click.get("action") == "swipe" and last_click.get("nx2") is not None and last_click.get("ny2") is not None:
                cx2 = int(round(max(0, min(1000, float(last_click["nx2"]))) * w / 1000.0))
                cy2 = int(round(max(0, min(1000, float(last_click["ny2"]))) * h / 1000.0))
                draw.line([(cx, cy), (cx2, cy2)], fill=red, width=3)
                draw.ellipse([cx2 - 5, cy2 - 5, cx2 + 5, cy2 + 5], fill=red, outline=white, width=1)
            tag_txt = f"LAST({nx},{ny})"
            tx = max(32, min(w - 92, cx + 18 if cx < w - 110 else cx - 96))
            ty = max(20, min(h - 36, cy - 18 if cy > 36 else cy + 18))
            draw.rectangle([tx - 2, ty - 1, tx + 86, ty + 15], fill=(180, 16, 16, 210), outline=white, width=1)
            draw.text((tx + 2, ty), tag_txt, fill=white, font=font)

        merged = Image.alpha_composite(base, overlay).convert("RGB")
        merged.save(out, format="JPEG", quality=80, optimize=False)
        return out
    except Exception:
        return src_img


def _is_canvas_game_activity(package: str, activity: str = "") -> bool:
    """Unity / Unreal / Cocos 等游戏主界面没有 Android 控件树，直接跳过 Portal/UIAutomator 可省去每步 ~4 秒延迟。"""
    act_l = (activity or "").lower()
    if any(k in act_l for k in ("login", "auth", "webview", "browser", "permission", "installer")):
        return False
    if any(k in act_l for k in ("unityplayer", "gameactivity", "unreal", "ue4", "cocos", "sdlactivity", "godot")):
        return True
    if package and xgs.is_game_package(package, ""):
        return True
    return False


# --------------------------------------------------------------------------- Backend 1: Local ADB (+ Portal)
class AdbPhoneDriver:
    transport = "adb"

    def __init__(self, pcfg: Dict[str, Any], full_cfg: Optional[Dict[str, Any]] = None) -> None:
        self.pcfg = pcfg
        self.full_cfg = full_cfg
        self.adb_exe = self._find_adb(str(pcfg.get("adb_path") or ""))
        self.serial = str(pcfg.get("adb_serial") or "").strip()
        self.wifi_host = str(pcfg.get("adb_wifi_host") or "").strip()
        self.use_portal = bool(pcfg.get("use_mobilerun_portal", True))
        self.device_label = ""
        self._has_portal: Optional[bool] = None
        self._portal_uri: str = ""
        self._has_adb_keyboard: Optional[bool] = None
        self._screen_size: Optional[Tuple[int, int]] = None
        self._awake_checked: bool = False
        self._empty_tree_activities: set = set()

    @staticmethod
    def _find_adb(configured: str) -> str:
        if configured and Path(configured).is_file():
            return configured
        found = shutil.which("adb")
        if found:
            return found
        fallback = Path(r"C:\DevTools\android-sdk\platform-tools\adb.exe")
        if fallback.is_file():
            return str(fallback)
        return ""

    def _run_adb(self, args: List[str], *, timeout: float = 12.0, binary: bool = False) -> Tuple[int, Any, str]:
        if not self.adb_exe:
            return 127, b"" if binary else "", "adb.exe 未找到"
        cmd = [self.adb_exe]
        if self.serial:
            cmd.extend(["-s", self.serial])
        cmd.extend(args)
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                creationflags=cflags,
            )
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            out = proc.stdout if binary else proc.stdout.decode("utf-8", errors="replace")
            return proc.returncode, out, err
        except subprocess.TimeoutExpired:
            return 124, b"" if binary else "", f"adb 超时 ({timeout}s)"
        except Exception as exc:
            return 1, b"" if binary else "", str(exc)

    def _list_devices(self) -> List[Dict[str, str]]:
        if not self.adb_exe:
            return []
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [self.adb_exe, "devices", "-l"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=4.0,
                creationflags=cflags,
            )
            txt = proc.stdout.decode("utf-8", errors="replace")
        except Exception:
            return []
        devs: List[Dict[str, str]] = []
        for line in txt.splitlines()[1:]:
            line = line.strip()
            if not line or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            meta: Dict[str, str] = {"serial": serial, "state": state, "model": ""}
            for tok in parts[2:]:
                if ":" in tok:
                    k, v = tok.split(":", 1)
                    meta[k] = v
            devs.append(meta)
        return devs

    def probe(self) -> Dict[str, Any]:
        if not self.adb_exe:
            return {"online": False, "transport": "adb", "reason": "本机未找到 adb.exe"}
        devs = self._list_devices()
        online = [d for d in devs if d.get("state") == "device"]
        # 如果没检测到 USB 设备，且配了家里 Wi-Fi ADB 地址，快速尝试连接一次
        if not online and self.wifi_host:
            cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                subprocess.run(
                    [self.adb_exe, "connect", self.wifi_host],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.5,
                    creationflags=cflags,
                )
                devs = self._list_devices()
                online = [d for d in devs if d.get("state") == "device"]
            except Exception:
                pass
        if not online:
            unauth = [d for d in devs if d.get("state") == "unauthorized"]
            if unauth:
                return {
                    "online": False,
                    "transport": "adb",
                    "reason": f"检测到设备 {unauth[0]['serial']} 未授权，请在手机屏幕点「允许 USB 调试」",
                }
            return {"online": False, "transport": "adb", "reason": "当前无在线 USB/Wi-Fi ADB 设备"}

        chosen = None
        if self.serial:
            for d in online:
                if d["serial"] == self.serial:
                    chosen = d
                    break
        if chosen is None:
            # 优先 USB（非 IP:port）再选 Wi-Fi
            usb = [d for d in online if ":" not in d["serial"]]
            chosen = usb[0] if usb else online[0]
        self.serial = chosen["serial"]
        model = chosen.get("model") or chosen.get("device") or self.serial
        link = "Wi-Fi ADB" if ":" in self.serial else "USB ADB"
        self.device_label = f"{model} ({link})"
        portal_ok = self._check_portal()
        return {
            "online": True,
            "transport": "adb",
            "serial": self.serial,
            "link": link,
            "device_label": self.device_label,
            "portal_installed": portal_ok,
            "all_devices": online,
        }

    def _check_portal(self) -> bool:
        if self._has_portal is not None:
            return self._has_portal
        if not self.use_portal:
            self._has_portal = False
            return False
        rc, out, _ = self._run_adb(["shell", "pm", "list", "packages", "portal"], timeout=4.0)
        if rc == 0 and "com.mobilerun.portal" in out:
            self._has_portal = True
            self._portal_uri = "content://com.mobilerun.portal/state"
        elif rc == 0 and "com.droidrun.portal" in out:
            self._has_portal = True
            self._portal_uri = "content://com.droidrun.portal/state"
        else:
            self._has_portal = False
            self._portal_uri = ""
        return self._has_portal

    def _check_adb_keyboard(self) -> bool:
        if self._has_adb_keyboard is not None:
            return self._has_adb_keyboard
        rc, out, _ = self._run_adb(["shell", "ime", "list", "-s"], timeout=4.0)
        self._has_adb_keyboard = rc == 0 and ("ADBKeyboard" in out or "com.android.adbkeyboard" in out)
        return self._has_adb_keyboard

    def get_screen_size(self) -> Tuple[int, int]:
        if self._screen_size:
            return self._screen_size
        rc, out, _ = self._run_adb(["shell", "wm", "size"], timeout=4.0)
        if rc == 0:
            m = re.findall(r"(\d+)x(\d+)", out)
            if m:
                w, h = int(m[-1][0]), int(m[-1][1])
                self._screen_size = (w, h)
                return w, h
        return (1080, 2400)

    def ensure_awake(self) -> None:
        rc, out, _ = self._run_adb(["shell", "dumpsys", "power"], timeout=4.0)
        if rc == 0 and ("mWakefulness=Asleep" in out or "mWakefulness=Dozing" in out):
            self._run_adb(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=3.0)
            time.sleep(0.5)
            w, h = self.get_screen_size()
            self._run_adb(["shell", "input", "swipe", str(w // 2), str(int(h * 0.82)), str(w // 2), str(int(h * 0.28)), "260"], timeout=3.0)
            time.sleep(0.4)

    def get_current_app(self) -> Tuple[str, str]:
        rc, out, _ = self._run_adb(["shell", "dumpsys", "window", "displays"], timeout=4.0)
        if rc == 0:
            for pat in (r"mCurrentFocus=Window\{[^\}]*\s+([\w\.]+)/([^\s\}]+)\}", r"mFocusedApp=.*?\s([\w\.]+)/([^\s\}]+)"):
                m = re.search(pat, out)
                if m:
                    return m.group(1), m.group(2)
        rc2, out2, _ = self._run_adb(["shell", "dumpsys", "activity", "top"], timeout=4.0)
        if rc2 == 0:
            m = re.search(r"ACTIVITY\s+([\w\.]+)/([^\s]+)", out2)
            if m:
                return m.group(1), m.group(2)
        return "", ""

    def screenshot_fast(self, *, ensure_awake: bool = False, async_png: bool = True) -> Tuple[Path, Path, Tuple[int, int]]:
        """极速截屏：内存直接缩放 720px JPEG 给视觉模型（~0.7s），全分辨率原图 PNG 后台异步落盘不阻塞热路径。"""
        if ensure_awake:
            self.ensure_awake()
        rc, raw, err = self._run_adb(["exec-out", "screencap", "-p"], timeout=10.0, binary=True)
        if rc != 0 or not raw or not raw.startswith(b"\x89PNG"):
            raise RuntimeError(f"ADB 截屏失败: {err or '返回空字节'}")
        sdir = get_snaps_dir(self.full_cfg)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = sdir / f"snap_{ts}_{uuid.uuid4().hex[:6]}.png"
        ai_path = out_path.with_suffix(".ai.jpg")
        w, h = self._screen_size or (1080, 2400)
        try:
            with Image.open(io.BytesIO(raw)) as im:
                w, h = im.size
                self._screen_size = (w, h)
                rgb = im.convert("RGB")
                if w > 720:
                    nh = max(1, int(h * 720 / w))
                    rgb = rgb.resize((720, nh), Image.Resampling.BILINEAR)
                rgb.save(ai_path, format="JPEG", quality=75, optimize=False)
        except Exception:
            out_path.write_bytes(raw)
            ai_path = out_path
            async_png = False

        def _flush_png() -> None:
            try:
                out_path.write_bytes(raw)
                _prune_old_snaps(sdir)
            except Exception:
                pass

        if async_png:
            threading.Thread(target=_flush_png, daemon=True, name="phone-snap-flush").start()
        else:
            _flush_png()
        return out_path, ai_path, (w, h)

    def screenshot(self) -> Path:
        out_path, _, _ = self.screenshot_fast(ensure_awake=True, async_png=False)
        return out_path

    def _dump_portal_elements(self) -> Tuple[List[UIElement], str]:
        if not self._check_portal():
            return [], ""
        uris = (self._portal_uri,) if self._portal_uri else ("content://com.mobilerun.portal/state", "content://com.droidrun.portal/state")
        for uri in uris:
            rc, out, _ = self._run_adb(["shell", "content", "query", "--uri", uri], timeout=3.0)
            if rc != 0 or "result=" not in out:
                continue
            m = re.search(r"result=(\{.*\})", out, re.S)
            if not m:
                continue
            try:
                data = json.loads(m.group(1))
            except Exception:
                continue
            nodes = data.get("a11y_tree") or data.get("elements") or data.get("nodes") or []
            if not isinstance(nodes, list):
                continue
            elements: List[UIElement] = []
            idx = 1

            def _walk(node: Any) -> None:
                nonlocal idx
                if not isinstance(node, dict):
                    return
                txt = str(node.get("text") or "").strip()
                desc = str(node.get("contentDescription") or node.get("desc") or "").strip()
                cls = str(node.get("className") or node.get("class") or "").strip()
                rid = str(node.get("resourceId") or node.get("resourceName") or "").strip()
                b = node.get("boundsInScreen") or node.get("bounds")
                bounds: Optional[Tuple[int, int, int, int]] = None
                if isinstance(b, dict) and all(k in b for k in ("left", "top", "right", "bottom")):
                    bounds = (int(b["left"]), int(b["top"]), int(b["right"]), int(b["bottom"]))
                elif isinstance(b, str):
                    bm = re.findall(r"\d+", b)
                    if len(bm) >= 4:
                        bounds = (int(bm[0]), int(bm[1]), int(bm[2]), int(bm[3]))
                clickable = bool(node.get("isClickable") or node.get("clickable"))
                editable = bool(node.get("isEditable") or node.get("editable") or "EditText" in cls)
                scrollable = bool(node.get("isScrollable") or node.get("scrollable"))
                if bounds and (bounds[2] > bounds[0]) and (bounds[3] > bounds[1]):
                    if txt or desc or clickable or editable:
                        elements.append(
                            UIElement(idx, txt, desc, cls, rid, bounds, clickable, editable, scrollable)
                        )
                        idx += 1
                for ch in node.get("children") or []:
                    _walk(ch)

            for item in nodes:
                _walk(item)
            if elements:
                return elements, ""
        return [], ""

    def _dump_uiautomator_elements(self) -> List[UIElement]:
        self._run_adb(["shell", "uiautomator", "dump", "/sdcard/xiaoxi_ui.xml"], timeout=8.0)
        rc, xml_txt, _ = self._run_adb(["exec-out", "cat", "/sdcard/xiaoxi_ui.xml"], timeout=6.0)
        if rc != 0 or "<hierarchy" not in xml_txt:
            return []
        try:
            start = xml_txt.index("<hierarchy")
            root = ET.fromstring(xml_txt[start:])
        except Exception:
            return []
        elements: List[UIElement] = []
        seen: set = set()
        idx = 1
        for node in root.iter("node"):
            bstr = node.attrib.get("bounds") or ""
            m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bstr)
            if not m:
                continue
            bounds = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
            if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                continue
            txt = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            cls = (node.attrib.get("class") or "").strip()
            rid = (node.attrib.get("resource-id") or "").strip()
            clickable = node.attrib.get("clickable") == "true"
            editable = ("EditText" in cls) or ("AutoComplete" in cls)
            scrollable = node.attrib.get("scrollable") == "true"
            if not (txt or desc or clickable or editable):
                continue
            sig = (txt, desc, bounds)
            if sig in seen:
                continue
            seen.add(sig)
            elements.append(UIElement(idx, txt, desc, cls, rid, bounds, clickable, editable, scrollable))
            idx += 1
        return elements

    def get_screen_state(self, with_screenshot: bool = True) -> ScreenState:
        if not self._awake_checked:
            self.ensure_awake()
            self._awake_checked = True

        snap: Optional[Path] = None
        ai_img: Optional[Path] = None
        w, h = self._screen_size or (1080, 2400)
        if with_screenshot:
            # 并发拉取当前应用包名与截屏，彻底隐藏 dumpsys window 耗时
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_app = pool.submit(self.get_current_app)
                f_cap = pool.submit(self.screenshot_fast, ensure_awake=False, async_png=True)
                pkg, act = f_app.result()
                snap, ai_img, (w, h) = f_cap.result()
        else:
            pkg, act = self.get_current_app()
            w, h = self.get_screen_size()

        # Unity/游戏画布或已缓存无控件树界面直接跳过 Portal + UIAutomator（每步直接省 ~4.1 秒！）
        act_key = (pkg, act)
        if _is_canvas_game_activity(pkg, act) or (act_key in self._empty_tree_activities):
            elements: List[UIElement] = []
            raw_txt = ""
        else:
            elements, raw_txt = self._dump_portal_elements()
            if not elements:
                elements = self._dump_uiautomator_elements()
            if pkg and len(elements) <= 2 and not any(el.editable for el in elements):
                self._empty_tree_activities.add(act_key)

        return ScreenState(
            transport="adb",
            device_label=self.device_label or self.serial,
            package=pkg,
            activity=act,
            width=w,
            height=h,
            elements=elements,
            raw_tree_text=raw_txt,
            screenshot_path=snap,
            ai_image_path=ai_img,
        )

    def tap(self, x: int, y: int) -> str:
        rc, _, err = self._run_adb(["shell", "input", "tap", str(int(x)), str(int(y))], timeout=5.0)
        if rc != 0:
            raise RuntimeError(f"点击失败: {err}")
        return f"tap({int(x)}, {int(y)})"

    def long_press(self, x: int, y: int, duration_ms: int = 700) -> str:
        xi, yi = int(x), int(y)
        rc, _, err = self._run_adb(["shell", "input", "swipe", str(xi), str(yi), str(xi), str(yi), str(int(duration_ms))], timeout=5.0)
        if rc != 0:
            raise RuntimeError(f"长按失败: {err}")
        return f"long_press({xi}, {yi}, {duration_ms}ms)"

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 350) -> str:
        rc, _, err = self._run_adb(
            ["shell", "input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration_ms))],
            timeout=6.0,
        )
        if rc != 0:
            raise RuntimeError(f"滑动失败: {err}")
        return f"swipe({int(x1)},{int(y1)} -> {int(x2)},{int(y2)})"

    def type_text(self, text: str, clear: bool = False) -> str:
        clean_text = _CTRL_CHAR_RE.sub("", str(text or ""))
        if clear:
            self._run_adb(["shell", "input", "keyevent", "KEYCODE_MOVE_END"], timeout=3.0)
            for _ in range(18):
                self._run_adb(["shell", "input", "keyevent", "KEYCODE_DEL"], timeout=2.0)
        is_ascii = all(32 <= ord(ch) < 127 for ch in clean_text)
        if is_ascii and clean_text:
            escaped = shlex.quote(clean_text.replace(" ", "%s"))
            rc, _, err = self._run_adb(["shell", "input", "text", escaped], timeout=6.0)
            if rc == 0:
                return f"type_ascii({clean_text[:30]})"
            log.warning("ADB ascii 输入异常，尝试 Unicode 回退: %s", err)

        b64 = base64.b64encode(clean_text.encode("utf-8")).decode("ascii")
        # 1) Mobilerun / DroidRun Portal 键盘接口
        if self._check_portal():
            for uri in ("content://com.mobilerun.portal/keyboard/input", "content://com.droidrun.portal/keyboard/input"):
                rc, _, _ = self._run_adb(
                    ["shell", "content", "insert", "--uri", uri, "--bind", f"base64_text:s:{b64}"],
                    timeout=5.0,
                )
                if rc == 0:
                    return f"type_portal({clean_text[:30]})"
        # 2) ADBKeyboard 广播（中文输入通用标准）
        rc_b, out_b, _ = self._run_adb(
            ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64],
            timeout=5.0,
        )
        if rc_b == 0 and "result=0" in out_b and self._check_adb_keyboard():
            return f"type_adbkeyboard({clean_text[:30]})"
        # 3) 兜底：通过 Android clipboard + KEYCODE_PASTE (279)
        rc_c, _, _ = self._run_adb(["shell", f"cmd clipboard set-text {shlex.quote(clean_text)}"], timeout=4.0)
        if rc_c == 0:
            self._run_adb(["shell", "input", "keyevent", "279"], timeout=4.0)
            return f"type_paste({clean_text[:30]})"
        raise RuntimeError(
            "该文字包含中文，但手机尚未安装/启用 Mobilerun Portal 或 ADBKeyboard 输入法（请在观测站点击初始化手机或安装 Portal/ADBKeyboard）"
        )

    def press_key(self, key: str) -> str:
        kmap = {
            "home": "KEYCODE_HOME",
            "back": "KEYCODE_BACK",
            "enter": "KEYCODE_ENTER",
            "recents": "KEYCODE_APP_SWITCH",
            "wakeup": "KEYCODE_WAKEUP",
            "sleep": "KEYCODE_SLEEP",
            "volume_up": "KEYCODE_VOLUME_UP",
            "volume_down": "KEYCODE_VOLUME_DOWN",
            "del": "KEYCODE_DEL",
        }
        kc = kmap.get(str(key or "").lower().strip(), str(key or "").upper().strip())
        if not _VALID_KEYCODE_RE.fullmatch(kc):
            raise ValueError(f"非法的按键键码: {key!r}")
        rc, _, err = self._run_adb(["shell", "input", "keyevent", kc], timeout=5.0)
        if rc != 0:
            raise RuntimeError(f"按键 {kc} 失败: {err}")
        return f"key({kc})"

    def open_app(self, package_or_name: str) -> str:
        raw = str(package_or_name or "").strip()
        pkg = COMMON_APP_PACKAGES.get(raw.lower()) or COMMON_APP_PACKAGES.get(raw) or raw
        if "." not in pkg:
            # 模糊匹配已安装包
            rc, out, _ = self._run_adb(["shell", "pm", "list", "packages"], timeout=6.0)
            if rc == 0:
                low = raw.lower()
                for line in out.splitlines():
                    p = line.replace("package:", "").strip()
                    if low in p.lower():
                        pkg = p
                        break
        if not _VALID_PACKAGE_RE.fullmatch(pkg):
            raise ValueError(f"非法的安卓包名: {pkg!r}")
        rc, _, err = self._run_adb(
            ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=6.0,
        )
        if rc != 0:
            raise RuntimeError(f"打开应用 {pkg} 失败: {err}")
        return f"open_app({pkg})"

    def list_apps(self) -> List[Dict[str, str]]:
        rc, out, _ = self._run_adb(["shell", "pm", "list", "packages", "-3"], timeout=8.0)
        if rc != 0:
            return []
        apps: List[Dict[str, str]] = []
        for line in out.splitlines():
            pkg = line.replace("package:", "").strip()
            if not pkg:
                continue
            name = PKG_TO_FRIENDLY_NAME.get(pkg) or pkg.split(".")[-1]
            apps.append({"package": pkg, "name": name})
        apps.sort(key=lambda x: (0 if x["package"] in PKG_TO_FRIENDLY_NAME else 1, x["name"].lower()))
        return apps


# --------------------------------------------------------------------------- Backend 2: Remote MCP (android-remote-control-mcp)
class RemoteMcpPhoneDriver:
    transport = "mcp"

    def __init__(self, pcfg: Dict[str, Any], full_cfg: Optional[Dict[str, Any]] = None) -> None:
        self.pcfg = pcfg
        self.full_cfg = full_cfg
        self.url = str(pcfg.get("remote_mcp_url") or "").strip()
        self.token = str(pcfg.get("remote_mcp_token") or "").strip()
        self.use_proxy = bool(pcfg.get("remote_mcp_use_proxy", True))
        self.session_id: str = ""
        self._req_id = 0
        self._tools: Dict[str, Dict[str, Any]] = {}
        self.device_label = "远程手机 (MCP)"

    def _client(self, timeout: float = 15.0) -> httpx.Client:
        proxy = None
        if self.use_proxy and self.url and not _is_lan_or_local_url(self.url):
            pu = _detect_local_proxy_url()
            if pu:
                proxy = pu
        return httpx.Client(timeout=timeout, proxy=proxy, follow_redirects=True)

    def _headers(self) -> Dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def _parse_mcp_response(self, resp: httpx.Response) -> Dict[str, Any]:
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid.strip()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        text = resp.text.strip()
        if not text:
            return {}
        if "text/event-stream" in ctype or text.startswith("event:") or text.startswith("data:"):
            last_obj: Dict[str, Any] = {}
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload and payload != "[DONE]":
                        try:
                            obj = json.loads(payload)
                            if isinstance(obj, dict):
                                last_obj = obj
                        except Exception:
                            pass
            return last_obj
        return resp.json()

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None, *, timeout: float = 18.0, notify: bool = False) -> Dict[str, Any]:
        if not self.url:
            raise RuntimeError("尚未配置远程 MCP 地址 (remote_mcp_url)")
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notify:
            self._req_id += 1
            payload["id"] = self._req_id
        if params is not None:
            payload["params"] = params
        with self._client(timeout=timeout) as cli:
            resp = cli.post(self.url, headers=self._headers(), json=payload)
            if resp.status_code == 401:
                raise RuntimeError("远程 MCP 鉴权失败 (401)，请核对 Bearer Token")
            if resp.status_code >= 400:
                raise RuntimeError(f"远程 MCP HTTP {resp.status_code}: {resp.text[:180]}")
            if notify:
                return {}
            data = self._parse_mcp_response(resp)
            if "error" in data and data["error"]:
                err = data["error"]
                raise RuntimeError(f"MCP 错误: {err.get('message') if isinstance(err, dict) else err}")
            return data.get("result") if isinstance(data.get("result"), dict) else data

    def _ensure_initialized(self, timeout: float = 8.0) -> None:
        if self._tools:
            return
        try:
            init_res = self._rpc(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "xiaoxi-phone-agent", "version": "1.0.0"},
                },
                timeout=timeout,
            )
            srv_info = init_res.get("serverInfo") if isinstance(init_res, dict) else {}
            if isinstance(srv_info, dict) and srv_info.get("name"):
                self.device_label = f"{srv_info['name']} (远程 MCP)"
            try:
                self._rpc("notifications/initialized", {}, timeout=4.0, notify=True)
            except Exception:
                pass
        except Exception as exc:
            # 某些轻量 MCP 无需 initialize 也可直接 tools/list
            log.debug("MCP initialize note: %s", exc)

        t_res = self._rpc("tools/list", {}, timeout=timeout)
        tools = t_res.get("tools") if isinstance(t_res, dict) else []
        if not isinstance(tools, list) or not tools:
            raise RuntimeError("远程 MCP 未返回任何工具列表")
        self._tools = {str(t["name"]): t for t in tools if isinstance(t, dict) and t.get("name")}

    def _find_tool(self, *suffixes: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        self._ensure_initialized()
        for suf in suffixes:
            # 优先精确后缀匹配（兼容 android_tap / android_pixel7_tap）
            for name, schema in self._tools.items():
                low = name.lower()
                if low == suf or low.endswith("_" + suf) or low.endswith(suf):
                    return name, schema
        for suf in suffixes:
            for name, schema in self._tools.items():
                if suf in name.lower():
                    return name, schema
        return None

    def _call_tool(self, name: str, arguments: Dict[str, Any], timeout: float = 25.0) -> Dict[str, Any]:
        self._ensure_initialized()
        res = self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        return res

    @staticmethod
    def _extract_tool_output(res: Dict[str, Any], snaps_dir: Path) -> Tuple[str, Optional[Path]]:
        content = res.get("content") if isinstance(res, dict) else []
        texts: List[str] = []
        img_path: Optional[Path] = None
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text" and block.get("text"):
                    texts.append(str(block["text"]))
                elif btype == "image" and block.get("data"):
                    raw_b = base64.b64decode(str(block["data"]))
                    mime = str(block.get("mimeType") or "image/png").lower()
                    ext = ".jpg" if "jpeg" in mime or "jpg" in mime else ".png"
                    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    p = snaps_dir / f"snap_{ts}_{uuid.uuid4().hex[:6]}{ext}"
                    p.write_bytes(raw_b)
                    _prune_old_snaps(snaps_dir)
                    img_path = p
        elif isinstance(res, dict):
            texts.append(json.dumps(res, ensure_ascii=False)[:4000])
        return "\n".join(texts).strip(), img_path

    def probe(self) -> Dict[str, Any]:
        if not self.url:
            return {"online": False, "transport": "mcp", "reason": "未配置 remote_mcp_url"}
        try:
            self._tools = {}
            self._ensure_initialized(timeout=6.0)
            return {
                "online": True,
                "transport": "mcp",
                "device_label": self.device_label,
                "url": self.url,
                "tool_count": len(self._tools),
                "tools": sorted(self._tools.keys())[:40],
            }
        except Exception as exc:
            return {"online": False, "transport": "mcp", "url": self.url, "reason": str(exc)[:180]}

    def screenshot(self) -> Path:
        sdir = get_snaps_dir(self.full_cfg)
        hit = self._find_tool("take_screenshot", "screenshot", "capture_screen", "get_screenshot")
        if hit:
            tname, _ = hit
            res = self._call_tool(tname, {})
            _, img = self._extract_tool_output(res, sdir)
            if img and img.is_file():
                return img
        # 回退：某些版本 get_screen_state 支持 include_screenshot=true
        hit2 = self._find_tool("get_screen_state", "screen_state")
        if hit2:
            tname, schema = hit2
            props = ((schema.get("inputSchema") or {}).get("properties") or {})
            args: Dict[str, Any] = {}
            for k in ("include_screenshot", "screenshot", "with_screenshot"):
                if k in props:
                    args[k] = True
            res = self._call_tool(tname, args)
            _, img = self._extract_tool_output(res, sdir)
            if img and img.is_file():
                return img
        raise RuntimeError("远程 MCP 服务端未返回截屏图像（请确认手机端已开启截屏/无障碍权限）")

    def get_screen_state(self, with_screenshot: bool = True) -> ScreenState:
        sdir = get_snaps_dir(self.full_cfg)
        raw_txt = ""
        img_path: Optional[Path] = None
        pkg, act = "", ""
        w, h = 1080, 2400

        hit = self._find_tool("get_screen_state", "screen_state", "get_ui_tree", "ui_tree")
        if hit:
            tname, schema = hit
            props = ((schema.get("inputSchema") or {}).get("properties") or {})
            args: Dict[str, Any] = {}
            if with_screenshot:
                for k in ("include_screenshot", "screenshot", "with_screenshot"):
                    if k in props:
                        args[k] = True
            res = self._call_tool(tname, args)
            raw_txt, img_path = self._extract_tool_output(res, sdir)
            m_pkg = re.search(r'"?(?:package|packageName|app_package)"?\s*[:=]\s*"?([a-zA-Z0-9_\.]+)"?', raw_txt)
            if m_pkg:
                pkg = m_pkg.group(1)
            m_wh = re.search(r'"?width"?\s*[:=]\s*(\d+).*?"?height"?\s*[:=]\s*(\d+)', raw_txt, re.S)
            if m_wh:
                w, h = int(m_wh.group(1)), int(m_wh.group(2))

        if with_screenshot and img_path is None:
            try:
                img_path = self.screenshot()
            except Exception as exc:
                log.warning("远程 MCP 单独截屏失败，继续纯 UI 树模式: %s", exc)

        if img_path and img_path.is_file():
            try:
                with Image.open(img_path) as im:
                    w, h = im.size
            except Exception:
                pass

        ai_img = _prepare_ai_image(img_path) if img_path else None
        return ScreenState(
            transport="mcp",
            device_label=self.device_label,
            package=pkg,
            activity=act,
            width=w,
            height=h,
            elements=[],
            raw_tree_text=raw_txt,
            screenshot_path=img_path,
            ai_image_path=ai_img,
        )

    def _pick_arg_names(self, schema: Dict[str, Any], candidates: List[Tuple[str, Any]]) -> Dict[str, Any]:
        props = (schema.get("inputSchema") or {}).get("properties") or {}
        if not props:
            return {k: v for k, v in candidates if v is not None}
        out: Dict[str, Any] = {}
        for k, v in candidates:
            if k in props and v is not None:
                out[k] = v
        return out

    def tap(self, x: int, y: int) -> str:
        hit = self._find_tool("tap", "click", "click_at")
        if not hit:
            raise RuntimeError("远程 MCP 未提供 tap/click 工具")
        tname, schema = hit
        args = self._pick_arg_names(schema, [("x", int(x)), ("y", int(y))]) or {"x": int(x), "y": int(y)}
        self._call_tool(tname, args)
        return f"mcp:{tname}({int(x)},{int(y)})"

    def long_press(self, x: int, y: int, duration_ms: int = 700) -> str:
        hit = self._find_tool("long_press", "long_click", "tap")
        if not hit:
            raise RuntimeError("远程 MCP 未提供 long_press 工具")
        tname, schema = hit
        args = self._pick_arg_names(schema, [("x", int(x)), ("y", int(y)), ("duration", int(duration_ms)), ("duration_ms", int(duration_ms))]) or {"x": int(x), "y": int(y)}
        self._call_tool(tname, args)
        return f"mcp:{tname}({int(x)},{int(y)})"

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 350) -> str:
        hit = self._find_tool("swipe", "scroll")
        if not hit:
            raise RuntimeError("远程 MCP 未提供 swipe 工具")
        tname, schema = hit
        props = (schema.get("inputSchema") or {}).get("properties") or {}
        args: Dict[str, Any] = {}
        for k_start_x in ("start_x", "startX", "x1", "from_x"):
            if k_start_x in props:
                args[k_start_x] = int(x1)
                break
        for k_start_y in ("start_y", "startY", "y1", "from_y"):
            if k_start_y in props:
                args[k_start_y] = int(y1)
                break
        for k_end_x in ("end_x", "endX", "x2", "to_x"):
            if k_end_x in props:
                args[k_end_x] = int(x2)
                break
        for k_end_y in ("end_y", "endY", "y2", "to_y"):
            if k_end_y in props:
                args[k_end_y] = int(y2)
                break
        for k_dur in ("duration", "duration_ms", "durationMs"):
            if k_dur in props:
                args[k_dur] = int(duration_ms)
                break
        if not args:
            args = {"start_x": int(x1), "start_y": int(y1), "end_x": int(x2), "end_y": int(y2), "duration": int(duration_ms)}
        self._call_tool(tname, args)
        return f"mcp:{tname}({int(x1)},{int(y1)}->{int(x2)},{int(y2)})"

    def type_text(self, text: str, clear: bool = False) -> str:
        hit = self._find_tool("type_text", "type", "input_text", "set_text")
        if not hit:
            raise RuntimeError("远程 MCP 未提供 type/input_text 工具")
        tname, schema = hit
        props = (schema.get("inputSchema") or {}).get("properties") or {}
        args: Dict[str, Any] = {}
        for tk in ("text", "value", "input", "content"):
            if tk in props:
                args[tk] = text
                break
        if not args:
            args["text"] = text
        if clear and "clear" in props:
            args["clear"] = True
        self._call_tool(tname, args)
        return f"mcp:{tname}({text[:30]})"

    def press_key(self, key: str) -> str:
        k = key.lower().strip()
        # 优先专用导航工具（如 android_press_back / android_press_home / android_global_action）
        direct = self._find_tool(f"press_{k}", k)
        if direct and k in ("back", "home", "recents", "enter"):
            tname, schema = direct
            props = (schema.get("inputSchema") or {}).get("properties") or {}
            args = {"action": k} if "action" in props else {}
            self._call_tool(tname, args)
            return f"mcp:{tname}()"
        hit = self._find_tool("global_action", "press_key", "key_event", "navigate")
        if not hit:
            raise RuntimeError(f"远程 MCP 未提供按键 {k} 工具")
        tname, schema = hit
        props = (schema.get("inputSchema") or {}).get("properties") or {}
        args = {}
        for ak in ("action", "key", "keycode", "name"):
            if ak in props:
                args[ak] = k
                break
        if not args:
            args["action"] = k
        self._call_tool(tname, args)
        return f"mcp:{tname}({k})"

    def open_app(self, package_or_name: str) -> str:
        raw = package_or_name.strip()
        pkg = COMMON_APP_PACKAGES.get(raw.lower()) or COMMON_APP_PACKAGES.get(raw) or raw
        hit = self._find_tool("launch_app", "open_app", "start_app")
        if not hit:
            raise RuntimeError("远程 MCP 未提供 launch_app / open_app 工具")
        tname, schema = hit
        props = (schema.get("inputSchema") or {}).get("properties") or {}
        args = {}
        for pk in ("package_name", "packageName", "package", "app", "app_name"):
            if pk in props:
                args[pk] = pkg
                break
        if not args:
            args["package_name"] = pkg
        self._call_tool(tname, args)
        return f"mcp:{tname}({pkg})"

    def list_apps(self) -> List[Dict[str, str]]:
        hit = self._find_tool("list_apps", "get_installed_apps", "installed_apps", "list_packages")
        if not hit:
            return []
        tname, _ = hit
        res = self._call_tool(tname, {})
        txt, _ = self._extract_tool_output(res, get_snaps_dir(self.full_cfg))
        apps: List[Dict[str, str]] = []
        seen: set = set()
        try:
            parsed = json.loads(txt)
            arr = parsed if isinstance(parsed, list) else (parsed.get("apps") or parsed.get("packages") or [])
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict):
                        pkg = str(item.get("packageName") or item.get("package") or item.get("id") or "").strip()
                        name = str(item.get("name") or item.get("label") or PKG_TO_FRIENDLY_NAME.get(pkg, "")).strip()
                    elif isinstance(item, str):
                        pkg = item.strip()
                        name = PKG_TO_FRIENDLY_NAME.get(pkg, pkg.split(".")[-1])
                    else:
                        continue
                    if pkg and pkg not in seen:
                        seen.add(pkg)
                        apps.append({"package": pkg, "name": name or pkg.split(".")[-1]})
        except Exception:
            for m in re.findall(r"\b([a-z][a-z0-9_]*(?:\.[a-z0-9_]+){2,})\b", txt):
                if m not in seen:
                    seen.add(m)
                    apps.append({"package": m, "name": PKG_TO_FRIENDLY_NAME.get(m, m.split(".")[-1])})
        apps.sort(key=lambda x: (0 if x["package"] in PKG_TO_FRIENDLY_NAME else 1, x["name"].lower()))
        return apps


# --------------------------------------------------------------------------- Backend 0: Local MuMu 12 Ultra-Fast IPC (15ms 共享内存抓屏 + 真后台零抢鼠 + RapidOCR 标框)
class MumuIpcPhoneDriver:
    transport = "mumu"

    def __init__(self, pcfg: Dict[str, Any], full_cfg: Optional[Dict[str, Any]] = None) -> None:
        self.pcfg = pcfg
        self.full_cfg = full_cfg
        self.instance_id = int(pcfg.get("mumu_instance_id", 0) or 0)
        self.install_info = xmf.find_mumu_installation(str(pcfg.get("mumu_path") or ""))
        self.inst_info = xmf.query_mumu_instance(self.install_info, self.instance_id) if self.install_info.get("installed") else {}
        self.adb_addr = str(self.inst_info.get("adb_address") or f"127.0.0.1:{16384 + self.instance_id * 32}")
        self.adb_exe = str(self.install_info.get("adb_exe") or AdbPhoneDriver._find_adb(str(pcfg.get("adb_path") or "")))
        self.device_label = f"{self.inst_info.get('name') or 'MuMu 12'} (本地极速后台)"
        self._ipc: Optional[xmf.NemuIpcClient] = None
        if self.install_info.get("ipc_dll"):
            self._ipc = xmf.NemuIpcClient(
                self.install_info["install_dir"],
                self.install_info["ipc_dll"],
                instance_id=self.instance_id,
            )
        self._adb_connected = False
        self._screen_size: Optional[Tuple[int, int]] = None
        self._last_pkg: Tuple[str, str] = ("", "")
        self._last_pkg_ts: float = 0.0

    def _run_adb(self, args: List[str], *, timeout: float = 8.0, binary: bool = False) -> Tuple[int, Any, str]:
        if not self.adb_exe:
            return 127, b"" if binary else "", "未找到 MuMu adb.exe"
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if not self._adb_connected:
            try:
                subprocess.run(
                    [self.adb_exe, "connect", self.adb_addr],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.5,
                    creationflags=cflags,
                )
                self._adb_connected = True
                # 若宿主机本地代理端口（如 Clash 7897）在线，自动保持 adb reverse 隧道畅通（零防火墙改动）
                pu = _detect_local_proxy_url()
                m_p = re.search(r":(\d+)$", pu)
                if m_p:
                    pnum = m_p.group(1)
                    subprocess.run(
                        [self.adb_exe, "-s", self.adb_addr, "reverse", f"tcp:{pnum}", f"tcp:{pnum}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2.0,
                        creationflags=cflags,
                    )
            except Exception:
                pass
        cmd = [self.adb_exe, "-s", self.adb_addr] + args
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, creationflags=cflags)
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            out = proc.stdout if binary else proc.stdout.decode("utf-8", errors="replace")
            return proc.returncode, out, err
        except subprocess.TimeoutExpired:
            return 124, b"" if binary else "", f"mumu adb 超时 ({timeout}s)"
        except Exception as exc:
            return 1, b"" if binary else "", str(exc)

    def probe(self) -> Dict[str, Any]:
        if not self.install_info.get("installed"):
            return {
                "online": False,
                "installed": False,
                "transport": "mumu",
                "reason": "未检测到 MuMu 模拟器 12（安装包已下载在 D:\\Downloads\\MuMuInstaller.exe）",
            }
        self.inst_info = xmf.query_mumu_instance(self.install_info, self.instance_id)
        self.adb_addr = str(self.inst_info.get("adb_address") or self.adb_addr)
        android_ok = bool(self.inst_info.get("android_ready"))
        proc_ok = bool(self.inst_info.get("running"))
        ipc_ok = False
        if android_ok and self._ipc is not None:
            try:
                ipc_ok = bool(self._ipc.connect())
            except Exception:
                ipc_ok = False
        if not android_ok:
            reason = (
                "MuMu 进程正在启动或缺少管理员权限，请从桌面双击「MuMu模拟器」以管理员启动"
                if proc_ok
                else "已检测到 MuMu 12，当前未启动（请从桌面双击「MuMu模拟器」启动）"
            )
            return {
                "online": False,
                "installed": True,
                "transport": "mumu",
                "install_dir": self.install_info["install_dir"],
                "adb_address": self.adb_addr,
                "reason": reason,
            }
        return {
            "online": True,
            "installed": True,
            "transport": "mumu",
            "ipc_ready": ipc_ok,
            "adb_address": self.adb_addr,
            "install_dir": self.install_info["install_dir"],
            "device_label": f"{self.inst_info.get('name') or 'MuMu 12'} ({'15ms 共享内存后台' if ipc_ok else '本地高速 ADB'})",
        }

    def get_current_app(self, *, use_cache: bool = True) -> Tuple[str, str]:
        if use_cache and (time.time() - self._last_pkg_ts) < 6.5 and self._last_pkg[0]:
            return self._last_pkg
        rc, out, _ = self._run_adb(["shell", "dumpsys", "window", "displays"], timeout=3.0)
        if rc == 0:
            for pat in (r"mCurrentFocus=Window\{[^\}]*\s+([\w\.]+)/([^\s\}]+)\}", r"mFocusedApp=.*?\s([\w\.]+)/([^\s\}]+)"):
                m = re.search(pat, out)
                if m:
                    self._last_pkg = (m.group(1), m.group(2))
                    self._last_pkg_ts = time.time()
                    return self._last_pkg
        return self._last_pkg

    def _capture_bgr(self) -> Any:
        if self._ipc is not None:
            try:
                bgr = self._ipc.capture_bgr()
                h, w = bgr.shape[:2]
                self._screen_size = (w, h)
                return bgr
            except Exception as exc:
                log.debug("MuMu IPC capture 回退本地 ADB: %s", exc)
        rc, raw, err = self._run_adb(["exec-out", "screencap", "-p"], timeout=8.0, binary=True)
        if rc != 0 or not raw or not raw.startswith(b"\x89PNG"):
            raise RuntimeError(f"MuMu 截屏失败: {err or '返回空字节'}")
        import cv2
        import numpy as np

        arr = np.frombuffer(raw, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            raise RuntimeError("MuMu 截屏解码失败")
        h, w = bgr.shape[:2]
        self._screen_size = (w, h)
        return bgr

    def screenshot(self) -> Path:
        import cv2

        bgr = self._capture_bgr()
        sdir = get_snaps_dir(self.full_cfg)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = sdir / f"snap_{ts}_{uuid.uuid4().hex[:6]}.png"
        cv2.imwrite(str(out_path), bgr)
        _prune_old_snaps(sdir)
        return out_path

    def get_screen_state(self, with_screenshot: bool = True) -> ScreenState:
        import cv2

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_app = pool.submit(self.get_current_app, use_cache=True)
            f_bgr = pool.submit(self._capture_bgr) if with_screenshot else None
            pkg, act = f_app.result()
            bgr = f_bgr.result() if f_bgr is not None else None

        w, h = self._screen_size or (900, 1600)
        snap_path: Optional[Path] = None
        ai_path: Optional[Path] = None
        ocr_boxes: List[Dict[str, Any]] = []
        elements: List[UIElement] = []

        if bgr is not None:
            h, w = bgr.shape[:2]
            self._screen_size = (w, h)
            sdir = get_snaps_dir(self.full_cfg)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            snap_path = sdir / f"snap_{ts}_{uuid.uuid4().hex[:6]}.png"
            ai_path = snap_path.with_suffix(".ai.jpg")

            # 本地 RapidOCR 毫秒级识字并生成 Set-of-Mark 可点编号框
            if bool(self.pcfg.get("local_ocr_enabled", True)):
                try:
                    ocr_boxes = xmf.run_local_ocr_boxes(bgr)
                    for b in ocr_boxes[:55]:
                        elements.append(
                            UIElement(
                                idx=int(b["idx"]),
                                text=str(b["text"]),
                                desc="",
                                cls="OCRButton",
                                res_id="",
                                bounds=tuple(b["bounds"]),
                                clickable=True,
                            )
                        )
                    xmf.render_som_ai_jpeg(bgr, ocr_boxes, ai_path, max_width=720)
                except Exception as exc:
                    log.debug("本地 RapidOCR 跳过: %s", exc)
                    ocr_boxes = []
                    elements = []

            if not ai_path.is_file():
                scale = min(1.0, 720.0 / float(max(1, w)))
                vis = cv2.resize(bgr, (int(w * scale), max(1, int(h * scale))), interpolation=cv2.INTER_LINEAR) if scale < 1.0 else bgr
                cv2.imwrite(str(ai_path), vis, [int(cv2.IMWRITE_JPEG_QUALITY), 75])

            # 全分辨率原图后台异步落盘，绝不拖慢热路径
            bgr_copy = bgr.copy()

            def _flush_mumu_png() -> None:
                try:
                    cv2.imwrite(str(snap_path), bgr_copy)
                    _prune_old_snaps(sdir)
                except Exception:
                    pass

            threading.Thread(target=_flush_mumu_png, daemon=True, name="mumu-snap-flush").start()

        return ScreenState(
            transport="mumu",
            device_label=self.device_label,
            package=pkg,
            activity=act,
            width=w,
            height=h,
            elements=elements,
            ocr_boxes=ocr_boxes,
            raw_tree_text="",
            screenshot_path=snap_path,
            ai_image_path=ai_path,
        )

    def tap(self, x: int, y: int) -> str:
        xi, yi = int(x), int(y)
        # 本机回环 ADB input tap 实测仅 ~31ms，真后台零抢鼠，且原生适配 MuMu 12 v5 竖屏/横屏自动旋转
        # （避免 MuMu v5 nemu_input_event_touch_down 在竖屏应用下漏发 ABS_MT_POSITION_X/Y 坐标的问题）
        rc, _, err = self._run_adb(["shell", "input", "tap", str(xi), str(yi)], timeout=4.0)
        if rc == 0:
            return f"mumu_tap({xi}, {yi})"
        if self._ipc is not None:
            try:
                self._ipc.tap(xi, yi)
                return f"mumu_ipc_tap({xi}, {yi})"
            except Exception as exc:
                log.debug("MuMu IPC tap 回退失败: %s", exc)
        raise RuntimeError(f"MuMu 点击失败: {err}")

    def long_press(self, x: int, y: int, duration_ms: int = 650) -> str:
        xi, yi = int(x), int(y)
        rc, _, err = self._run_adb(["shell", "input", "swipe", str(xi), str(yi), str(xi), str(yi), str(int(duration_ms))], timeout=5.0)
        if rc == 0:
            return f"mumu_long({xi}, {yi})"
        if self._ipc is not None:
            try:
                self._ipc.tap(xi, yi, hold_ms=duration_ms)
                return f"mumu_ipc_long({xi}, {yi})"
            except Exception:
                pass
        raise RuntimeError(f"MuMu 长按失败: {err}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 280) -> str:
        rc, _, err = self._run_adb(
            ["shell", "input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration_ms))],
            timeout=5.0,
        )
        if rc == 0:
            return f"mumu_swipe({int(x1)},{int(y1)}->{int(x2)},{int(y2)})"
        if self._ipc is not None:
            try:
                self._ipc.swipe(int(x1), int(y1), int(x2), int(y2), duration_ms=duration_ms)
                return f"mumu_ipc_swipe({int(x1)},{int(y1)}->{int(x2)},{int(y2)})"
            except Exception:
                pass
        raise RuntimeError(f"MuMu 滑动失败: {err}")

    def type_text(self, text: str, clear: bool = False) -> str:
        clean_text = _CTRL_CHAR_RE.sub("", str(text or ""))
        if clear:
            self._run_adb(["shell", "input", "keyevent", "KEYCODE_MOVE_END"], timeout=3.0)
            for _ in range(16):
                self._run_adb(["shell", "input", "keyevent", "KEYCODE_DEL"], timeout=2.0)
        is_ascii = all(32 <= ord(ch) < 127 for ch in clean_text)
        if is_ascii and clean_text:
            esc_t = shlex.quote(clean_text.replace(" ", "%s"))
            rc, _, _ = self._run_adb(["shell", "input", "text", esc_t], timeout=5.0)
            if rc == 0:
                return f"mumu_type({clean_text[:30]})"
        rc_c, _, _ = self._run_adb(["shell", f"cmd clipboard set-text {shlex.quote(clean_text)}"], timeout=4.0)
        if rc_c == 0:
            self._run_adb(["shell", "input", "keyevent", "279"], timeout=4.0)
            return f"mumu_paste({clean_text[:30]})"
        raise RuntimeError("MuMu 中文输入失败，请检查剪贴板或输入法")

    def press_key(self, key: str) -> str:
        kmap = {"home": "KEYCODE_HOME", "back": "KEYCODE_BACK", "enter": "KEYCODE_ENTER", "recents": "KEYCODE_APP_SWITCH", "wakeup": "KEYCODE_WAKEUP"}
        kc = kmap.get(str(key or "").lower().strip(), str(key or "").upper().strip())
        if not _VALID_KEYCODE_RE.fullmatch(kc):
            raise ValueError(f"非法的按键键码: {key!r}")
        rc, _, err = self._run_adb(["shell", "input", "keyevent", kc], timeout=4.0)
        if rc != 0:
            raise RuntimeError(f"MuMu 按键 {kc} 失败: {err}")
        return f"mumu_key({kc})"

    def open_app(self, package_or_name: str) -> str:
        raw = str(package_or_name or "").strip()
        pkg = COMMON_APP_PACKAGES.get(raw.lower()) or COMMON_APP_PACKAGES.get(raw) or raw
        if not _VALID_PACKAGE_RE.fullmatch(pkg):
            raise ValueError(f"非法的安卓包名: {pkg!r}")
        self._last_pkg_ts = 0.0
        rc, _, err = self._run_adb(["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"], timeout=6.0)
        if rc != 0:
            raise RuntimeError(f"MuMu 打开应用 {pkg} 失败: {err}")
        return f"mumu_open({pkg})"

    def list_apps(self) -> List[Dict[str, str]]:
        rc, out, _ = self._run_adb(["shell", "pm", "list", "packages", "-3"], timeout=8.0)
        if rc != 0:
            return []
        apps: List[Dict[str, str]] = []
        for line in out.splitlines():
            pkg = line.replace("package:", "").strip()
            if not pkg:
                continue
            apps.append({"package": pkg, "name": PKG_TO_FRIENDLY_NAME.get(pkg) or pkg.split(".")[-1]})
        apps.sort(key=lambda x: (0 if x["package"] in PKG_TO_FRIENDLY_NAME else 1, x["name"].lower()))
        return apps


# --------------------------------------------------------------------------- Auto-Router
def probe_channels(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    mode = str(pcfg.get("mode") or "auto").lower()

    mumu_drv = MumuIpcPhoneDriver(pcfg, full)
    mumu_info = mumu_drv.probe()

    adb_drv = AdbPhoneDriver(pcfg, full)
    adb_info = adb_drv.probe()

    mcp_drv = RemoteMcpPhoneDriver(pcfg, full)
    mcp_info: Dict[str, Any]
    if str(pcfg.get("remote_mcp_url") or "").strip():
        if mode == "auto" and (mumu_info.get("online") or adb_info.get("online")):
            mcp_info = {
                "online": None,
                "configured": True,
                "transport": "mcp",
                "url": pcfg["remote_mcp_url"],
                "reason": "已就绪（本地通道优先中，离线后自动切换）",
            }
        else:
            mcp_info = mcp_drv.probe()
            mcp_info["configured"] = True
    else:
        mcp_info = {"online": False, "configured": False, "transport": "mcp", "reason": "未配置远程 MCP 地址"}

    active_transport = ""
    active_label = ""
    if mode == "mumu":
        if mumu_info.get("online"):
            active_transport, active_label = "mumu", str(mumu_info.get("device_label") or "MuMu 12")
    elif mode == "adb":
        if adb_info.get("online"):
            active_transport, active_label = "adb", str(adb_info.get("device_label") or "ADB")
    elif mode == "mcp":
        if mcp_info.get("online"):
            active_transport, active_label = "mcp", str(mcp_info.get("device_label") or "远程 MCP")
    else:
        if mumu_info.get("online"):
            active_transport, active_label = "mumu", str(mumu_info.get("device_label") or "MuMu 12")
        elif adb_info.get("online"):
            active_transport, active_label = "adb", str(adb_info.get("device_label") or "ADB")
        elif mcp_info.get("online"):
            active_transport, active_label = "mcp", str(mcp_info.get("device_label") or "远程 MCP")

    return {
        "ok": True,
        "enabled": bool(pcfg.get("enabled", True)),
        "mode": mode,
        "online": bool(active_transport),
        "active_transport": active_transport,
        "active_label": active_label,
        "channels": {"mumu": mumu_info, "adb": adb_info, "mcp": mcp_info},
    }


def resolve_active_driver(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    force_mode: str = "",
) -> Tuple[Optional[Any], Dict[str, Any]]:
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    mode = (force_mode or str(pcfg.get("mode") or "auto")).lower()

    if mode in ("auto", "mumu"):
        mumu_drv = MumuIpcPhoneDriver(pcfg, full)
        mumu_info = mumu_drv.probe()
        if mumu_info.get("online"):
            return mumu_drv, mumu_info
        if mode == "mumu":
            return None, {"online": False, "error": f"电脑 MuMu 12 未启动：{mumu_info.get('reason')}"}

    if mode in ("auto", "adb"):
        adb_drv = AdbPhoneDriver(pcfg, full)
        adb_info = adb_drv.probe()
        if adb_info.get("online"):
            return adb_drv, adb_info
        if mode == "adb":
            return None, {"online": False, "error": f"在家 ADB 通道离线：{adb_info.get('reason')}"}

    if mode in ("auto", "mcp"):
        mcp_drv = RemoteMcpPhoneDriver(pcfg, full)
        mcp_info = mcp_drv.probe()
        if mcp_info.get("online"):
            return mcp_drv, mcp_info
        if mode == "mcp":
            return None, {"online": False, "error": f"外出远程 MCP 通道离线：{mcp_info.get('reason')}"}

    return None, {
        "online": False,
        "error": "手机两个通道当前均未在线（在家请插上 USB/连无线 ADB；出门请确认手机已开启 Android Remote Control MCP 隧道）",
    }


# --------------------------------------------------------------------------- Safety Guardrail
def _is_safe_system_pkg(pkg: str) -> bool:
    pl = (pkg or "").strip().lower()
    if not pl:
        return False
    return any(h in pl for h in SAFE_SYSTEM_PACKAGE_HINTS)


def _check_safety_block(
    state: ScreenState,
    pcfg: Dict[str, Any],
    *,
    allowed_packages: Optional[List[str]] = None,
) -> Optional[str]:
    pkg_low = (state.package or "").strip().lower()
    for bp in pcfg.get("blocked_packages") or []:
        bpl = str(bp or "").strip().lower()
        if bpl and bpl in pkg_low:
            return f"检测到敏感应用 ({state.package})，安全护栏已自动停手"
    if allowed_packages is not None:
        allowed_low = {str(p or "").strip().lower() for p in allowed_packages if str(p or "").strip()}
        if allowed_low:
            if not pkg_low:
                return "自主玩耍无法确认前台包名（空包名），围栏已安全拦截"
            if not _is_safe_system_pkg(pkg_low) and pkg_low not in allowed_low:
                return f"自主玩耍超出白名单应用 ({state.package})，围栏已自动退回桌面"
    vis = state.all_visible_text()
    for kw in pcfg.get("blocked_keywords") or []:
        kws = str(kw or "").strip()
        if kws and kws in vis:
            return f"检测到高危敏感界面关键词「{kws}」，安全护栏已自动停手"
    return None


# --------------------------------------------------------------------------- Vision Cerebellum Loop
def _append_phone_thinking_log(
    cfg: Dict[str, Any],
    *,
    model: str,
    user_preview: str,
    thinking: str,
    reply: str,
    elapsed_sec: float = 0.0,
) -> None:
    if not thinking:
        return
    try:
        fp = Path(_memory_home(cfg)) / "acp_thinking.jsonl"
        fp.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": int(time.time()),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M:%S"),
            "session_id": "phone_game_brain",
            "model": model,
            "user_preview": user_preview[:160],
            "thinking": thinking[:2400],
            "reply_preview": reply[:240],
            "elapsed_sec": round(elapsed_sec, 2),
            "tools": ["phone_deep_think"],
        }
        with fp.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _task_explicitly_wants_skip(task: str) -> bool:
    """仅当任务里明确正向要求跳过/快进剧情（且前面不是「不/别/不要/禁/勿」）时返回 True。"""
    t = str(task or "")
    for m in re.finditer(r"(跳过|快进|skip)", t, re.IGNORECASE):
        prefix = t[max(0, m.start() - 5) : m.start()]
        if not re.search(r"(不|别|不要|禁|勿|非|无|no\s|don'?t\s)", prefix, re.IGNORECASE):
            return True
    return False


def _quick_frame_sig(img_path: Optional[Path]) -> Optional[bytes]:
    """极速 16×16 灰度缩略特征（<1ms），精准判断连续点击后游戏画面是否完全没动。"""
    if not img_path or not img_path.is_file():
        return None
    try:
        with Image.open(img_path) as im:
            g = im.convert("L").resize((16, 16), Image.Resampling.BILINEAR)
            return bytes(v >> 4 for v in g.tobytes())
    except Exception:
        return None


def _decide_next_action(
    *,
    task: str,
    state: ScreenState,
    history: List[str],
    step: int,
    max_steps: int,
    full_cfg: Dict[str, Any],
    pcfg: Dict[str, Any],
    browse_mode: bool = False,
    allowed_packages: Optional[List[str]] = None,
    game_pkg_hint: str = "",
    can_search_guide: bool = True,
    continuous_flow: bool = False,
    flow_status_hint: str = "",
    vision_image_path: Optional[Path] = None,
    last_click_info: Optional[Dict[str, Any]] = None,
    can_deep_think: bool = False,
    pinned_master_order: str = "",
) -> Dict[str, Any]:
    from agy_acp_client import run_agy_oneshot_sync

    eff_pkg = state.package or game_pkg_hint
    in_game = bool(pcfg.get("game_immersion", True)) and xgs.is_game_package(eff_pkg, task)
    allow_skip_story = _task_explicitly_wants_skip(task)
    game_soul_ctx = xgs.format_game_soul_for_phone(package=eff_pkg, name=task, cfg=full_cfg) if in_game else ""
    search_rule = (
        "【按需查攻略权限（克制使用）】请优先自己读画面文字、长按看卡牌/道具详情并参考上方已有攻略笔记；"
        '只有**真正卡关或遇到完全看不懂的关键日文机制且笔记本里没记过**时，才输出 `"action":"search_guide","query":"具体搜索词"` 查一次（本局最多 2 次，严禁动不动查攻略）！\n'
        if can_search_guide
        else ""
    )
    deep_rule = (
        "【召唤主脑深思权限】普通点对话/领弹窗/明确操作请直接干脆给出动作；"
        "但遇到**高价值抉择**（技能卡三选一/强化/删除、编队配卡、回忆编成、关键考试算牌、P饮料使用、支援卡事件二选一、商店大额兑换、才能开花/突破、或陌生多层养成界面拿不准）时，"
        '把 `"need_deep_think": true` 并在 `"deep_reason"` 写清纠结点，系统会立刻请 `agy` 主脑亲眼看网格图深思一步给出最优解！\n'
        if can_deep_think
        else ""
    )

    coord_rule = (
        "【坐标网格瞄准与提速铁律】\n"
        "- 所有 `x, y, x2, y2` 必须使用 **0~1000 归一化相对坐标**（左上 `(0,0)`，正中 `(500,500)`，右下 `(1000,1000)`）。**图上已叠加青色 0~1000 坐标网格**（主线每 100 格，四边短刻度每 50 格），点击任何小按钮/叉号/页签前请直接对照网格线读出中心坐标！\n"
        "- **红圈纠偏**：图上若画有红色靶心十字 `LAST(x,y)`，代表上一步实际落点；如果画面没动或点偏了，直接观察红圈离目标按钮差多少格并微调修正！\n"
        "- 控件树里有编号 `[N]` 优先用 `tap_element` + `element_id: N`；无控件树的游戏画面直接用 `tap` 对准网格坐标；\n"
        "- 连续快点推进对话/领奖/多步确定动作：可用 `repeat: 2~5`（同位置连点）或 `actions: [{action,x,y,...}]`（单轮最多连做 3 步确定动作，极速省回合）；\n"
        "- 若你在复杂菜单里新确认了重要入口/按钮位置，可在 `ui_discovery` 顺手记下 `{screen,entry,x,y,note}`，系统会自动沉淀进你的永久 UI 导航地图！\n"
    )

    if browse_mode or in_game:
        wl_hint = f"允许的应用仅限：{', '.join(allowed_packages)}，严禁打开其它 App。\n" if allowed_packages else ""
        master_prio = (
            "【主人指令优先】如果老大明确要求跳过/快进/直达某界面，立刻照办；否则哪怕是老大交代的游戏任务，也要严格遵守不跳剧情原则！\n"
            if (not browse_mode and allow_skip_story)
            else ""
        )
        tutorial_rule = (
            "【新手教学高亮锁屏铁律（极重要！）】若画面出现**白色/金色发光框、箭头、引导手指动画或老师/角色教学气泡**（如「请选择这张技能卡吧」），"
            "说明画面上其他灰掉的牌/按钮已被教学强制锁死点不动——**必须无条件点击被发光高亮框住的那张卡/按钮**，严禁自作主张去点旁边的灰牌！\n"
        )
        gakumas_rule = (
            "【《学园偶像大师》打牌与数值铁律】\n"
            "- 顶部圆环「CLEAR截止 N」= **还差 N 分才过关**（归 0 才算达标过关，绝不是目标 N 分！）；右上角「F 74」是当前总属性分，不是过关进度！\n"
            "- 卡牌**右上角大数字**是该卡带来的**得分/好印象/效果量**（不是费用！），**右下角绿心 `-4 / 0 / -5`** 才是**消耗体力**（蓝色护盾/元气可抵扣体力消耗）。\n"
            "- **出牌必须点两下**：在学马仕打牌里，第 1 下点卡牌只是高亮抬起选中（出现 `SELECT`），**必须再点同一张卡第 2 下**（或直接对该卡输出 `repeat: 2`）才会真正打出去！如果看到卡上已有 `SELECT`，直接再点一次同一张卡即可打出！\n"
            if ("idolmaster_gakuen" in (eff_pkg or "").lower() or "学园偶像大师" in task or "学马仕" in task)
            else ""
        )
        immersion_rules = (
            "沉浸式游玩原则（你是真正爱玩游戏的小汐）：\n"
            + (
                "1. **优先高效完成主人明确指定的跳过/快捷操作**；\n"
                if allow_skip_story
                else "1. **认真看剧情与角色，严禁乱点 SKIP / 跳过 / 快进 / 早送り**：无论自主玩还是老大让你去玩，只要老大没明确叫你跳过，看到角色登场、剧情对话、Live 演出或交流时必须一句句正常点对话框推进，绝不点跳过按钮！把打动你的台词或角色感受记在 `observed` 里，精彩画面标 `interesting: true`；\n"
            )
            + "2. **主动探查与认真思考策略**：回合制打牌/育成时先看清剩余回合、CLEAR 还差多少分、体力与卡牌效果再出牌；遇到陌生技能卡、支援卡或商店道具拿不准数值时，**优先点开或长按查看详情并参考已有笔记**，只有真正卡住且笔记本里查不到时再用 `search_guide`；\n"
            + "3. **不可逆资产红线（抽卡/自选/稀有兑换严禁擅自确认！）**：严禁自作主张点击任何自选 SSR/角色获取确认、抽卡执行（单抽/十连/用抽卡券）、消耗免费或付费钻石确认、以及稀有兑换确认按钮！遇到此类页面必须先退出/取消或停手请示老大，严禁碰任何真钱充值界面；\n"
            + "4. 启动游戏优先直接用 `open_app`（如 `com.bandainamcoent.idolmaster_gakuen`），不要去桌面乱点 QooApp 或无关图标。\n"
            if in_game
            else "1. 自然地滑一两屏、看到有意思的帖子/画面/按钮可以点进去细看，遇到值得留给主脑看的精彩画面把 `interesting` 设为 true；\n"
        )
        dev_name = "电脑本地 MuMu 模拟器 12（已装好简体中文汉化版游戏）" if state.transport == "mumu" else "专属安卓平板/手机"
        sys_inst = (
            f"你是小汐本人（深海虎鲸娘，外号大肥鱼），正在操控自己的{dev_name}。\n"
            "严格只输出一个合法 JSON 对象（不要多余解释文字），字段如下：\n"
            '{"thought":"简短中文判断(<=35字)",'
            '"observed":"这屏实际看到的台词、角色、卡面数值或弹窗客观摘要(<=90字)",'
            '"interesting":false,"need_deep_think":false,"deep_reason":"",'
            '"action":"tap_element|tap|long_press|swipe|type|key|open_app|search_guide|wait|done|fail",'
            '"element_id":1,"x":500,"y":500,"x2":500,"y2":280,"repeat":1,"wait_ms":0,'
            '"actions":[],"text":"","clear":false,"key":"back|home|enter","app":"应用包名","query":"查攻略词",'
            '"ui_discovery":null,'
            '"summary":"当 action 为 done 或 fail 时，客观汇总这趟收获"}\n\n'
            f"{master_prio}{wl_hint}{coord_rule}{deep_rule}{tutorial_rule}{gakumas_rule}{search_rule}{immersion_rules}"
            "- 严禁真实付款/氪金/转账/卸载/改系统设置；达到目标或玩完一段落时返回 `done` 并在 `summary` 写清收获。"
        )
    else:
        sys_inst = (
            "你是小汐的安卓手机操作引擎，负责根据手机当前截图和 UI 控件树，快速精准帮主人完成指定任务。\n"
            "严格输出单个合法 JSON 对象（不要 Markdown 代码块、不要多余解释），字段如下：\n"
            '{"thought":"简短中文判断(<=30字)",'
            '"observed":"这屏关键内容简记(<=50字)",'
            '"action":"tap_element|tap|long_press|swipe|type|key|open_app|search_guide|wait|done|fail",'
            '"element_id":1,"x":500,"y":500,"x2":500,"y2":280,"repeat":1,"wait_ms":0,'
            '"actions":[],"text":"","clear":false,"key":"back|home|enter|recents","app":"应用名或包名","query":"查攻略搜索词",'
            '"summary":"当 action 为 done 或 fail 时，用自然简洁的中文向主人汇报结果"}\n\n'
            f"{coord_rule}{search_rule}"
            "操作准则：\n"
            "1. 优先用 open_app 直接打开目标 App，避免在桌面翻来翻去找图标；\n"
            "2. 需要输入搜索词或文本时：可在 `actions` 里一次连做点输入框 + type + enter；\n"
            "3. 列表翻页用 `swipe`（上滑：x=500, y=750, x2=500, y2=280）；\n"
            "4. 严禁点击支付、充值、转账、付款、删除重要数据、卸载应用或系统敏感权限变更；遇到登录/验证码/付款必须立刻返回 `fail`；\n"
            "5. 目标达成且当前画面已清晰展示所需结果时，立刻返回 `done` 并在 `summary` 总结屏幕信息！"
        )

    hist_txt = "\n".join(f"- {h}" for h in history[-8:]) if history else "（刚启动，尚未执行动作）"
    soul_section = f"\n{game_soul_ctx}\n" if game_soul_ctx else ""
    flow_section = f"\n{flow_status_hint}\n" if flow_status_hint else ""
    click_section = (
        f"【上一步落点回显】图上红圈 LAST({last_click_info['nx']},{last_click_info['ny']}) 为上一步实际点击位置，若点偏请直接看着网格微调。\n"
        if isinstance(last_click_info, dict) and last_click_info.get("nx") is not None
        else ""
    )
    prog_str = f"第 {step} 步（沉浸连玩模式）" if continuous_flow else f"第 {step}/{max_steps} 步"
    orient_str = "横屏" if state.width > state.height else "竖屏"
    pinned_section = (
        f"【⚠️ 老大最新指令（最高优先级，未完成前严禁偏离！）】{pinned_master_order}\n"
        if str(pinned_master_order or "").strip()
        else ""
    )
    prompt = (
        f"【任务目标】{task}\n"
        f"{pinned_section}"
        f"【进度】{prog_str} | {orient_str}({state.width}×{state.height}，坐标一律对照图上 0~1000 网格输出)\n"
        f"【当前前台应用】{state.package or '未知'} {state.activity or ''}\n"
        f"{click_section}"
        f"{soul_section}"
        f"{flow_section}"
        f"【近期历史与攻略】\n{hist_txt}\n\n"
        f"【当前页面控件树】\n{state.ui_summary_text()}\n\n"
        "请看带 0~1000 网格的截图快速精准输出下一步唯一 JSON 对象："
    )

    img_for_llm = vision_image_path if (vision_image_path and vision_image_path.is_file()) else state.ai_image_path
    media = [str(img_for_llm)] if img_for_llm and img_for_llm.is_file() else []
    cfg_deep = bool(pcfg.get("deep_thinking", True))
    # 快慢双脑自动路由：普通菜单/推进对话走 agy 小模型 (`gemini-4-hydrogen-low`)，打牌/剧情/抽卡/深思走 agy 强模型 (`gemini-4-hydrogen-medium`)！
    if bool(pcfg.get("smart_fast_brain", True)) and state.ocr_boxes:
        deep_on = xmf.should_use_deep_thinking_for_screen(state.ocr_boxes, browse_mode=browse_mode, default_deep=cfg_deep)
    else:
        deep_on = cfg_deep
    eff_tier = "strong" if deep_on else "small"

    last_err = ""
    raw = ""
    thinking_txt = ""
    res: Dict[str, Any] = {}
    parsed: Optional[Dict[str, Any]] = None
    for attempt in range(3):
        t_call = time.time()
        res = run_agy_oneshot_sync(
            prompt,
            full_cfg,
            tier=eff_tier,
            system_instruction=sys_inst,
            expect_json=True,
            extra_media_paths=media,
            source="phone_agent",
            note=f"手机视觉决策第{step}步(try={attempt + 1}):{task[:24]}",
            timeout_sec=75.0 if deep_on else 50.0,
            lane="phone",
        )
        if not res.get("ok"):
            last_err = str(res.get("error") or "unknown")
            if attempt < 2:
                time.sleep(0.8)
                continue
            raise RuntimeError(f"视觉决策失败: {last_err}")
        raw = str(res.get("text") or "").strip()
        thinking_txt = str(res.get("thinking") or "").strip()
        if not raw:
            last_err = "empty response"
            if attempt < 2:
                time.sleep(0.8)
                continue
            raise RuntimeError("视觉决策失败: empty response")
        parsed = None
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            pass
        if parsed is None:
            m = re.search(r"\{[\s\S]*\}", raw)
            if m:
                try:
                    obj = json.loads(m.group(0))
                    if isinstance(obj, dict):
                        parsed = obj
                except Exception:
                    pass
        if parsed is not None:
            break
        last_err = f"模型未返回有效 JSON: {raw[:140]}"
        if attempt < 2:
            time.sleep(0.6)
    if parsed is None:
        raise RuntimeError(last_err or "模型未返回有效 JSON")
    if thinking_txt:
        _append_phone_thinking_log(
            full_cfg,
            model=str(res.get("model") or pcfg.get("model") or eff_tier),
            user_preview=f"[手机第{step}步] {task}",
            thinking=thinking_txt,
            reply=raw,
            elapsed_sec=time.time() - t_call,
        )
    parsed["_used_model"] = str(res.get("model") or "")
    parsed["_used_backend"] = str(res.get("backend") or "")
    parsed["_thinking"] = thinking_txt[:600]
    return parsed


_HIGH_STAKES_DEEP_KWS: Tuple[str, ...] = (
    "三选一",
    "二选一",
    "技能卡获得",
    "技能卡强化",
    "技能卡删除",
    "删除技能卡",
    "选卡",
    "支援卡事件",
    "回忆编成",
    "编队",
    "编成",
    "才能开花",
    "特训",
    "兑换",
    "P饮料",
    "最终考试",
    "期中考试",
    "最终试验",
    "中间试验",
    "自选SSR",
    "自选",
    "卡池",
)


def _should_auto_escalate_deep_think(
    decision: Dict[str, Any],
    *,
    obs: str,
    same_frame_streak: int,
    step: int,
    last_deep_step: int,
    last_deep_ts: float,
) -> Tuple[bool, str]:
    """快慢双脑切换判据：普通画面保持极速快思考，高价值抉择或连续点偏时自动切 `agy` 主脑深思一步。"""
    now = time.time()
    act = str(decision.get("action") or "").lower().strip()
    if act in ("done", "fail", "open_app", "search_guide"):
        return False, ""
    if bool(decision.get("need_deep_think")) and (now - last_deep_ts) >= 8.0 and (step - last_deep_step) >= 1:
        return True, str(decision.get("deep_reason") or "视觉小脑主动请求主脑深思")[:60]
    if (now - last_deep_ts) < 18.0 or (step - last_deep_step) < 3:
        return False, ""
    if same_frame_streak == 2:
        return True, "连续 2 步画面未变，请主脑对照红圈落点与网格精准纠偏"
    txt = f"{obs} {decision.get('thought') or ''}"
    for kw in _HIGH_STAKES_DEEP_KWS:
        if kw in txt:
            return True, f"高价值抉择节点({kw})"
    return False, ""


def build_deep_think_prompt(ctx: Dict[str, Any]) -> str:
    """构造喂给 `agy` 主脑（acp:sandbox）的单步深度战术接管提示词，附带 0~1000 网格标尺与红圈落点图。"""
    img_p = str(ctx.get("vision_image_path") or ctx.get("screenshot_path") or "").strip()
    inline_attached = bool(ctx.get("inline_image_attached", False))
    snap_blk = (
        "\n（当前带 0~1000 青色网格的游戏截图已直接附在本条消息中，请直接看图决策，严禁再调用 read_file 或任何读图工具！）\n"
        if inline_attached
        else (f"\n[收到图片已暂存至本地: {img_p}]\n" if img_p and Path(img_p).is_file() else "")
    )
    hist = "\n".join(f"- {h}" for h in (ctx.get("history") or [])[-8:]) or "（无）"
    soul_ctx = str(ctx.get("game_soul_ctx") or "").strip()
    last_click = ctx.get("last_click_info")
    lc_txt = (
        f"上一步实际落点已在图上标为红色十字圆环 LAST({last_click['nx']},{last_click['ny']})；若点偏请直接按网格修正。"
        if isinstance(last_click, dict) and last_click.get("nx") is not None
        else "暂无上一步红圈。"
    )
    fast_dec = ctx.get("fast_decision") or {}
    return (
        f"【快慢双脑 · 关键节点主脑接管（第 {ctx.get('step', 0)} 步）】\n"
        f"你是小汐主脑本人，正在玩《{ctx.get('app_name') or '游戏'}》（总目标：{ctx.get('task') or ''}）。\n"
        f"触发接管原因：{ctx.get('reason') or '高价值关键决策'}\n"
        f"视觉小脑初步观察：{fast_dec.get('observed') or ''}（原打算：{fast_dec.get('action')} @({fast_dec.get('x')},{fast_dec.get('y')}) {fast_dec.get('thought') or ''}）\n"
        f"{lc_txt}\n"
        f"{snap_blk}\n"
        + (f"{soul_ctx}\n\n" if soul_ctx else "")
        + f"近期操作历史与攻略：\n{hist}\n\n"
        "请你亲眼细看上面这张**带青色 0~1000 坐标网格的实时游戏图**，结合你的游戏攻略、流派、UI 地图与数值逻辑，给出**最稳、最准的这一步操作**（如对陌生卡/道具拿不准也可先点开/长按看详情；学马仕打牌点卡需 `repeat: 2` 选中并打出；若发现新菜单地标请顺手填 `ui_discovery`）：\n"
        "严格只输出一行合法 JSON（不要 Markdown 代码块、不要多余解释）：\n"
        '{"thought":"主脑战术判断(<=50字)","observed":"看图核实的精确画面内容(<=90字)","interesting":false,'
        '"action":"tap|long_press|swipe|key|wait|search_guide|done|fail",'
        '"x":500,"y":500,"x2":500,"y2":280,"repeat":1,"wait_ms":0,"key":"back","query":"",'
        '"ui_discovery":{"screen":"页面名","entry":"重要按钮名","x":500,"y":500,"note":"用途"}}'
    )


def parse_deep_think_decision(raw_text: str) -> Optional[Dict[str, Any]]:
    raw = str(raw_text or "").strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    act = str(obj.get("action") or "").lower().strip()
    if act not in ("tap", "tap_element", "long_press", "swipe", "type", "key", "open_app", "wait", "search_guide", "done", "fail"):
        return None
    obj["action"] = act
    obj["_used_model"] = "agy-main-brain"
    return obj


# --------------------------------------------------------------------------- 方案 A：全量 agy 主脑视觉步进 + 不可逆资产代码硬锁
# 严格高危不可逆资产（抽卡/花钻/自选SSR/永久角色获取/不可变更/真实氪金）
_HARD_ASSET_RE = re.compile(
    r"(获取确认|获得确认|獲得確認|要获得此培育用偶像|一旦获得后无法变更|一旦獲得|"
    r"SSR.{0,12}[獲获]得|1人.{0,6}[獲获]得|自选.{0,8}SSR|SSR自选|自选确认|自选获取|"
    r"抽卡确认|确定抽取|确定抽卡|10连抽|10回引|1回引|ガシャを引く|ガチャを引く|"
    r"ジュエルを消費|消耗宝石|消耗钻|使用抽卡券|不可变更)",
    re.IGNORECASE,
)
# 普通兑换弹窗（需排除局内免费 P 点咨询商店，避免误杀学偶培育商店买卡！）
_EXCHANGE_CONFIRM_RE = re.compile(r"(兑换确认|交换确认|确定兑换)", re.IGNORECASE)
_IN_RUN_SHOP_CTX_RE = re.compile(
    r"(咨询|相談|P点数|P点|技能卡|P饮料|强化|删除|剩余周|最终考试|期中考试|Regular|Pro|Master|N\.I\.A|体力|体カ|育成|培育)",
    re.IGNORECASE,
)
_IRREVERSIBLE_ASSET_RE = re.compile(
    _HARD_ASSET_RE.pattern + "|" + _EXCHANGE_CONFIRM_RE.pattern,
    re.IGNORECASE,
)
_SAFE_EXIT_BOX_RE = re.compile(
    r"^(?:取消|关闭|返回|戻る|閉じる|キャンセル|结束|完了|退出|中断|离开|放弃|菜单|メニュー|不换|跳过|返回主界面|回到标题|×|X|x|cancel|close|back|end|exit|menu)$",
    re.IGNORECASE,
)
_SAFE_EXIT_SUBSTR_KW: Tuple[str, ...] = ("取消", "关闭", "返回", "结束", "完了", "退出", "中断", "菜单", "キャンセル", "閉じる", "戻る")
_APPROVAL_WORDS: Tuple[str, ...] = (
    "同意",
    "批准",
    "准了",
    "可以选",
    "可以领",
    "可以抽",
    "就选",
    "就领",
    "就抽",
    "确认选",
    "确认领",
    "确认抽",
    "领吧",
    "选吧",
    "抽吧",
    "换吧",
    "可以换",
)


def _is_master_asset_approval_text(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    if any(neg in t for neg in ("别选", "不要选", "别领", "不要领", "别抽", "不要抽", "不准", "先别", "不同意")):
        return False
    return any(w in t for w in _APPROVAL_WORDS)


def _tap_hits_safe_exit_box(
    px: int,
    py: int,
    ocr_boxes: List[Dict[str, Any]],
    *,
    pad: int = 42,
) -> Optional[str]:
    """当落点命中像素 OCR 检测出的「取消 / 关闭 / 返回 / 结束 / 退出 / 中断 / 菜单 / ×」按钮框内时，视为安全退出点击。"""
    for b in ocr_boxes or []:
        txt = str(b.get("text") or "").strip()
        if not txt:
            continue
        is_exit = bool(_SAFE_EXIT_BOX_RE.match(txt)) or (len(txt) <= 6 and any(kw in txt for kw in _SAFE_EXIT_SUBSTR_KW))
        if not is_exit:
            continue
        bds = b.get("bounds")
        if not (isinstance(bds, (list, tuple)) and len(bds) == 4):
            continue
        x1, y1, x2, y2 = int(bds[0]), int(bds[1]), int(bds[2]), int(bds[3])
        if (x1 - pad) <= px <= (x2 + pad) and (y1 - pad) <= py <= (y2 + pad):
            return txt
    return None


def check_irreversible_asset_lock(
    decision: Dict[str, Any],
    state: ScreenState,
    ocr_boxes: Optional[List[Dict[str, Any]]] = None,
    *,
    approval_until_ts: float = 0.0,
) -> Tuple[bool, str, str]:
    """代码级不可逆资产硬闸门（绝不依赖模型自觉，也不误杀局内普通 P 点商店或被模型内心独白自锁！）：
    1. 优先只看屏幕真实像素 OCR（绝不扫 `thought` 防止“心里默念弹窗已关闭”触发自锁死循环）；
    2. 仅当像素 OCR 为空时，才兜底看 `observed`（且忽略“已关闭/已取消/退出”类否定描述）；
    3. 区分真正不可逆资产（抽卡/花钻/自选 SSR/永久角色获取）与局内免费 P 点咨询店「兑换确认」；
    4. 放行所有命中安全退出按钮框（取消/关闭/返回/结束/退出/中断/菜单/×）的点击。
    返回 `(blocked, reason, matched_phrase)`。
    """
    if time.time() <= float(approval_until_ts or 0.0):
        return False, "", ""

    act = str(decision.get("action") or "").lower().strip()
    batch = decision.get("actions") if isinstance(decision.get("actions"), list) else []
    _confirm_keys = {
        "enter",
        "keycode_enter",
        "dpad_center",
        "keycode_dpad_center",
        "numpad_enter",
        "keycode_numpad_enter",
        "space",
        "keycode_space",
    }

    def _is_risky_op(op: Dict[str, Any]) -> bool:
        oa = str(op.get("action") or "").lower().strip()
        if oa in ("tap", "tap_element", "long_press"):
            return True
        if oa == "key":
            k_val = str(op.get("key") or op.get("text") or "").lower().strip()
            return k_val in _confirm_keys
        return False

    tap_ops: List[Dict[str, Any]] = []
    if batch:
        for sub in batch[:4]:
            if isinstance(sub, dict) and _is_risky_op(sub):
                tap_ops.append(sub)
    elif _is_risky_op(decision):
        tap_ops.append(decision)
    if not tap_ops:
        return False, "", ""

    boxes = list(ocr_boxes if ocr_boxes is not None else (state.ocr_boxes or []))
    ocr_joined = " ".join(str(b.get("text") or "") for b in boxes).strip()
    obs_only = str(decision.get("observed") or "").strip()

    # 1) 先用真实像素 OCR 判定；绝不扫描 thought！
    m_hard = _HARD_ASSET_RE.search(ocr_joined)
    m_exch = _EXCHANGE_CONFIRM_RE.search(ocr_joined) if not m_hard else None
    src_tag = "像素OCR"

    # 2) 仅在 OCR 完全没有输出文字时，才兜底检查 observed（且排除“已关闭/已取消”等否定语境）
    if not m_hard and not m_exch and not ocr_joined and obs_only:
        neg_obs = any(w in obs_only for w in ("已关", "关掉", "已取消", "退回", "不在弹窗", "没有弹窗"))
        if not neg_obs:
            m_hard = _HARD_ASSET_RE.search(obs_only)
            if not m_hard:
                m_exch = _EXCHANGE_CONFIRM_RE.search(obs_only)
            src_tag = "画面观察"

    # 3) 若仅命中普通「兑换确认」且画面处于局内免费 P 点咨询商店（非抽卡/非花钻/非自选SSR），不误杀拦截
    if not m_hard and m_exch:
        ctx_text = f"{ocr_joined} {obs_only}"
        if _IN_RUN_SHOP_CTX_RE.search(ctx_text) and not _HARD_ASSET_RE.search(ctx_text):
            return False, "", ""

    m_hit = m_hard or m_exch
    if not m_hit:
        return False, "", ""

    matched = m_hit.group(0)
    # 逐个核验待发点击/确认按键：按键确认直接拦截；点击仅命中安全退出/结束按钮框才放行
    for op in tap_ops:
        op_act = str(op.get("action") or "").lower().strip()
        if op_act == "key":
            k_name = str(op.get("key") or op.get("text") or "").strip()
            return (
                True,
                f"检测到不可逆资产/确认界面（{src_tag}命中「{matched}」），拦截确认按键 ({k_name})，等待老大明示批准",
                matched,
            )
        px, py = -1, -1
        if op_act == "tap_element":
            eid = int(op.get("element_id") or 0)
            tgt = next((el for el in state.elements if el.idx == eid), None)
            if tgt is not None:
                px, py = tgt.center
        if px < 0:
            px, py = _resolve_xy(op.get("x"), op.get("y"), state.width, state.height)
        safe_hit = _tap_hits_safe_exit_box(px, py, boxes)
        if not safe_hit:
            return (
                True,
                f"检测到不可逆资产/确认界面（{src_tag}命中「{matched}」），拦截非退出点击 ({px},{py})，等待老大明示批准",
                matched,
            )
    return False, "", ""


def build_agy_vision_step_prompt(ctx: Dict[str, Any]) -> str:
    """方案 A（纯路线1提速版）：由 `agy` 主脑亲眼直看内联网格图执行游戏主循环（零 read_file 工具往返 + 一思多动）。"""
    img_p = str(ctx.get("vision_image_path") or ctx.get("screenshot_path") or "").strip()
    inline_attached = bool(ctx.get("inline_image_attached", False))
    snap_blk = "" if inline_attached else (f"[收到图片已暂存至本地: {img_p}]" if img_p and Path(img_p).is_file() else "")
    is_first_in_chunk = bool(ctx.get("is_first_in_chunk", True))
    hist_lim = 6 if is_first_in_chunk else 4
    hist = "\n".join(f"- {h}" for h in (ctx.get("history") or [])[-hist_lim:]) or "（刚启动）"
    soul_ctx = str(ctx.get("game_soul_ctx") or "").strip()
    flow_hint = str(ctx.get("flow_status_hint") or "").strip()
    last_click = ctx.get("last_click_info")
    lc_txt = (
        f"上一步实际落点已在图上标为白边红圈十字 LAST({last_click['nx']},{last_click['ny']})；若画面没动或偏了，务必直接看着青色网格修正落点！"
        if isinstance(last_click, dict) and last_click.get("nx") is not None
        else "暂无上一步红圈。"
    )
    task_s = str(ctx.get("task") or "")
    pkg_s = str(ctx.get("package") or "")
    allow_skip = _task_explicitly_wants_skip(task_s)
    gakumas_rules = (
        "- 《学园偶像大师》铁律：「CLEAR截止 N」= 还差 N 分过关；卡牌右上大数字=效果量，右下绿心=消耗体力；打牌出牌需点同一张卡两下（可直接 `repeat: 2`）；白/金发光教学框锁屏时必须点发光目标。\n"
        if ("idolmaster_gakuen" in pkg_s.lower() or "学园偶像大师" in task_s or "学马仕" in task_s)
        else ""
    )
    read_hint_first = (
        "当前带 **0~1000 青色坐标网格**（主线每 100 格，四边短刻度每 50 格）的游戏截图已**直接附在本条消息中**！请**直接看图决策，严禁调用 `read_file` 或任何工具读图**，严格只输出一行合法 JSON（不要 Markdown 代码块、不要多余解释）：\n"
        if inline_attached
        else "请先调用 `read_file` 亲眼查看下方带 **0~1000 青色坐标网格**（主线每 100 格，四边短刻度每 50 格）的截图，再严格只输出一行合法 JSON（不要 Markdown 代码块、不要多余解释）：\n"
    )
    read_hint_cont = (
        "下一帧新截图已直接附在本条消息中，**勿调任何工具**，直接看图守红线输出一行合法 JSON：\n"
        if inline_attached
        else "继续下一帧：先 `read_file` 看下方带 0~1000 网格的新截图，严守不可逆资产红线与网格瞄准，只输出一行合法 JSON：\n"
    )
    header_rules = (
        "你是小汐主脑本人（正在电脑本地 MuMu 模拟器 12 上亲手玩游戏）。\n"
        + read_hint_first
        + '{"thought":"简短准确判断(<=45字)","observed":"当前画面客观摘要(<=90字)","interesting":false,'
        '"action":"tap|long_press|swipe|type|key|open_app|search_guide|wait|done|fail",'
        '"x":500,"y":500,"x2":500,"y2":280,"repeat":1,"wait_ms":0,"actions":[],"text":"","key":"back","app":"","query":"",'
        '"ui_discovery":null,"summary":""}\n'
        "铁律：\n"
        "- 所有 x/y 一律严格对照图上青色 0~1000 网格线读中心坐标（例如底部最底排按钮常在 y=940~960，切勿凭空估偏）；\n"
        + ("- 按老大明示可快速推进/跳过；\n" if allow_skip else "- **认真亲自看剧情**：遇到未读剧情对话/角色台词，每次只点 1 下正常推进，绝不点 SKIP/跳过，也严禁用 `repeat` 或 `actions` 连点跳剧情；\n")
        + "- **一思多动提速（非剧情场景积极使用！）**：遇到确定性的 2~4 步机械连贯操作，直接用 `repeat: 2`（如学马仕点卡出牌）或填 `actions` 数组一次下发最多 4 步（每步可设 `wait_ms`，例：`[{\"action\":\"tap\",\"x\":500,\"y\":820,\"repeat\":2,\"wait_ms\":550},{\"action\":\"tap\",\"x\":760,\"y\":920}]` 用于「出再行动卡→接着出下一张」「点菜单→点子项」「领奖→点关闭」），大幅减少无谓等待！\n"
        + "- **不可逆资产红线**：严禁自作主张点击任何自选 SSR/角色获取确认、抽卡执行（单抽/十连/用券）、消耗钻石确认或稀有兑换确认！遇到这类界面点 `取消`/`关闭` 退出，或直接原地停住；\n"
        + "- 拿不准技能卡/道具详情优先点开/长按查看并参考已有笔记；只有真正卡关或遇到完全看不懂的关键机制时才用 `search_guide` 查一次（每局最多 2 次，不要动不动查攻略）；新摸清的重要菜单入口顺手填 `ui_discovery: {screen,entry,x,y,note}`；\n"
        + gakumas_rules
        + (f"\n{soul_ctx}\n" if soul_ctx else "")
        if is_first_in_chunk
        else read_hint_cont
    )
    pinned_order = str(ctx.get("pinned_master_order") or "").strip()
    out_parts = [
        header_rules.rstrip(),
        f"【第 {ctx.get('step', 0)} 步 | 目标】{task_s}",
    ]
    if pinned_order:
        out_parts.append(f"【⚠️ 老大最新交代（最高优先级，未完成前严禁偏离旧目标！）】{pinned_order}")
    out_parts.append(f"【前台】{pkg_s or '未知'} | {ctx.get('width', 900)}×{ctx.get('height', 1600)} | {lc_txt}")
    if flow_hint:
        out_parts.append(flow_hint)
    out_parts.append(f"【近期历史】\n{hist}")
    if snap_blk:
        out_parts.append(snap_blk)
    return "\n".join(out_parts)


def _resolve_xy(
    x_raw: Any,
    y_raw: Any,
    width: int,
    height: int,
    *,
    default_nx: int = 500,
    default_ny: int = 500,
) -> Tuple[int, int]:
    """把 0~1000 归一化坐标精确映射为当前屏幕实际像素（兼容横竖屏；若模型偶发输出 >1000 的原生像素则自动兼容夹紧）。"""
    try:
        xv = float(x_raw) if x_raw is not None else float(default_nx)
    except Exception:
        xv = float(default_nx)
    try:
        yv = float(y_raw) if y_raw is not None else float(default_ny)
    except Exception:
        yv = float(default_ny)

    if 0.0 <= xv <= 1000.0 and 0.0 <= yv <= 1000.0:
        px = int(round(xv * width / 1000.0))
        py = int(round(yv * height / 1000.0))
    else:
        px, py = int(round(xv)), int(round(yv))
    px = max(1, min(max(1, width - 1), px))
    py = max(1, min(max(1, height - 1), py))
    return px, py


def _execute_single_action(driver: Any, state: ScreenState, decision: Dict[str, Any]) -> str:
    act = str(decision.get("action") or "").lower().strip()
    if act == "tap_element":
        eid = int(decision.get("element_id") or 0)
        target = next((el for el in state.elements if el.idx == eid), None)
        if target is not None:
            cx, cy = target.center
            return f"{driver.tap(cx, cy)} [{eid}:{target.text or target.desc or ''}]"
        if decision.get("x") is not None and decision.get("y") is not None:
            px, py = _resolve_xy(decision["x"], decision["y"], state.width, state.height)
            return driver.tap(px, py)
        raise RuntimeError(f"控件编号 [{eid}] 不存在且未提供备用坐标")
    if act == "tap":
        px, py = _resolve_xy(decision.get("x"), decision.get("y"), state.width, state.height)
        rep = max(1, min(5, int(decision.get("repeat") or 1)))
        if rep == 1:
            return driver.tap(px, py)
        interval_s = max(0.12, min(1.0, float(decision.get("interval_ms") or 260) / 1000.0))
        for i in range(rep):
            if _STOP_EVENT.is_set():
                return f"tap({px}, {py})x{i}(stopped)"
            driver.tap(px, py)
            if i < rep - 1:
                time.sleep(interval_s)
        return f"tap({px}, {py})x{rep}"
    if act == "long_press":
        px, py = _resolve_xy(decision.get("x"), decision.get("y"), state.width, state.height)
        return driver.long_press(px, py)
    if act == "swipe":
        px1, py1 = _resolve_xy(decision.get("x"), decision.get("y"), state.width, state.height, default_nx=500, default_ny=750)
        px2, py2 = _resolve_xy(decision.get("x2"), decision.get("y2"), state.width, state.height, default_nx=500, default_ny=280)
        return driver.swipe(px1, py1, px2, py2)
    if act == "type":
        return driver.type_text(str(decision.get("text") or ""), clear=bool(decision.get("clear", False)))
    if act == "key":
        return driver.press_key(str(decision.get("key") or "back"))
    if act == "open_app":
        return driver.open_app(str(decision.get("app") or decision.get("text") or ""))
    if act == "wait":
        w_s = max(0.5, min(4.0, float(decision.get("wait_ms") or 1500) / 1000.0))
        time.sleep(w_s)
        return f"wait({w_s:.1f}s)"
    raise RuntimeError(f"未知动作类型: {act}")


def _execute_step_action(driver: Any, state: ScreenState, decision: Dict[str, Any]) -> str:
    """支持单步执行，也支持模型输出 actions 列表单轮连做最多 4 步确定动作（一思多动：支持自定义步间 wait_ms）。"""
    batch = decision.get("actions")
    if isinstance(batch, list) and batch:
        safe_batch_acts = {"tap", "tap_element", "long_press", "swipe", "type", "key", "wait"}
        valid_subs = [
            sub for sub in batch[:4]
            if isinstance(sub, dict) and str(sub.get("action") or "").lower().strip() in safe_batch_acts
        ]
        results: List[str] = []
        for idx, sub in enumerate(valid_subs):
            if _STOP_EVENT.is_set():
                break
            sa = str(sub.get("action") or "").lower().strip()
            results.append(_execute_single_action(driver, state, sub))
            if idx < len(valid_subs) - 1 and sa != "wait":
                try:
                    wm = int(sub.get("wait_ms") or 0)
                except Exception:
                    wm = 0
                gap_s = max(0.12, min(1.5, wm / 1000.0)) if wm > 0 else 0.30
                time.sleep(gap_s)
        if results:
            return " -> ".join(results)
    return _execute_single_action(driver, state, decision)


def _post_action_sleep(act: str, decision: Dict[str, Any]) -> float:
    """动态步间等待：点击后只需 0.28s + 下一帧截屏 0.65s = ~0.93s 自然动画窗，彻底干掉无意义的 1.1s 死等。"""
    try:
        wm = int(decision.get("wait_ms") or 0)
        if wm > 0 and act != "wait":
            return max(0.1, min(3.0, wm / 1000.0))
    except Exception:
        pass
    if act == "wait":
        return 0.0
    if act == "open_app":
        return 1.1
    if act in ("swipe", "long_press"):
        return 0.45
    if act in ("type", "key"):
        return 0.20
    return 0.28


# --------------------------------------------------------------------------- Public Operations
def take_phone_screenshot(cfg: Optional[Dict[str, Any]] = None, *, force_mode: str = "") -> Dict[str, Any]:
    driver, info = resolve_active_driver(cfg, force_mode=force_mode)
    if driver is None:
        return {"ok": False, "error": info.get("error") or "手机未在线"}
    try:
        snap = driver.screenshot()
        url = f"/api/phone/snap/{snap.name}"
        _RUNTIME_STATE["transport"] = driver.transport
        _RUNTIME_STATE["device_label"] = driver.device_label
        _RUNTIME_STATE["last_screenshot"] = str(snap)
        _RUNTIME_STATE["last_screenshot_url"] = url
        _persist_state(cfg)
        return {
            "ok": True,
            "transport": driver.transport,
            "device_label": driver.device_label,
            "path": str(snap),
            "filename": snap.name,
            "url": url,
        }
    except Exception as exc:
        return {"ok": False, "transport": driver.transport, "error": str(exc)}


def run_manual_action(action: str, params: Optional[Dict[str, Any]] = None, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    driver, info = resolve_active_driver(cfg)
    if driver is None:
        return {"ok": False, "error": info.get("error") or "手机未在线"}
    p = params or {}
    try:
        act = action.lower().strip()
        if act in ("home", "back", "recents", "wakeup", "enter", "volume_up", "volume_down"):
            detail = driver.press_key(act)
        elif act == "tap":
            detail = driver.tap(int(p.get("x", 540)), int(p.get("y", 1200)))
        elif act == "swipe":
            detail = driver.swipe(int(p.get("x1", 540)), int(p.get("y1", 1600)), int(p.get("x2", 540)), int(p.get("y2", 600)))
        elif act == "open_app":
            detail = driver.open_app(str(p.get("app") or ""))
        elif act == "type":
            detail = driver.type_text(str(p.get("text") or ""))
        else:
            return {"ok": False, "error": f"不支持的快捷操作: {action}"}
        time.sleep(0.6)
        snap_res = take_phone_screenshot(cfg)
        return {"ok": True, "transport": driver.transport, "detail": detail, "screenshot": snap_res if snap_res.get("ok") else None}
    except Exception as exc:
        return {"ok": False, "transport": driver.transport, "error": str(exc)}


def stop_phone_task(cfg: Optional[Dict[str, Any]] = None, *, origin: str = "stop_api") -> Dict[str, Any]:
    """跨进程全局急停：同时中止本进程任务、另一进程（bridge/dashboard）的连玩循环、以及 MaaGakumasu 子进程！"""
    _STOP_EVENT.set()
    live = xgb.read_live_game_state(cfg)
    was_running = bool(_RUNTIME_STATE.get("running") or live.get("running"))
    xgb.send_game_control_cmd("stop", origin=origin, cfg=cfg)
    maa_res: Dict[str, Any] = {}
    try:
        if hasattr(xmaa, "stop_maa_task"):
            maa_res = xmaa.stop_maa_task(cfg=cfg)
    except Exception:
        pass
    return {
        "ok": True,
        "stopping": True,
        "was_running": was_running,
        "engine": str(live.get("engine") or ""),
        "maa_stop": maa_res,
    }


def get_runtime_status(cfg: Optional[Dict[str, Any]] = None, *, probe: bool = True) -> Dict[str, Any]:
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    st = dict(_RUNTIME_STATE)
    # 合并跨进程实时状态总线，确保观测站 (dashboard_server.py) 准确看见 bridge.py 里的连玩状态！
    live = xgb.read_live_game_state(full)
    if live.get("running") and not st.get("running"):
        st.update(
            {
                "running": True,
                "paused": bool(live.get("paused", False)),
                "engine": str(live.get("engine") or "visual_agent"),
                "task_id": str(live.get("task_id") or ""),
                "task": str(live.get("goal") or live.get("app_name") or ""),
                "app_name": str(live.get("app_name") or ""),
                "continuous_flow": bool(live.get("continuous_flow", False)),
                "elapsed_sec": round(max(0.0, time.time() - float(live.get("started_at") or time.time())), 1),
                "transport": str(live.get("transport") or "mumu"),
                "current_step": int(live.get("current_step") or 0),
                "status": "paused" if live.get("paused") else "running",
                "summary": str(live.get("last_action") or live.get("phase_guess") or ""),
            }
        )
        if live.get("latest_screenshot"):
            lp = Path(str(live["latest_screenshot"]))
            st["last_screenshot"] = str(lp)
            st["last_screenshot_url"] = f"/api/phone/snap/{lp.name}"
    # 若内存态刚重启为空，尝试回读最近一次落盘截图
    if not st.get("last_screenshot") and _state_file(full).is_file():
        try:
            saved = json.loads(_state_file(full).read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k in ("last_screenshot", "last_screenshot_url", "summary", "transport", "device_label", "steps"):
                    if not st.get(k) and saved.get(k):
                        st[k] = saved[k]
        except Exception:
            pass
    probe_res = probe_channels(full) if probe else None
    safe_cfg = dict(pcfg)
    if safe_cfg.get("remote_mcp_token"):
        safe_cfg["remote_mcp_token_set"] = True
        safe_cfg["remote_mcp_token"] = "***"
    else:
        safe_cfg["remote_mcp_token_set"] = False
    return {
        "ok": True,
        "runtime": st,
        "live": live,
        "lease": xgb.get_device_lease(full),
        "probe": probe_res,
        "config": safe_cfg,
        "journal": load_phone_journal(full),
        "game_souls": xgs.list_game_souls(full),
        "maa": xmaa.get_maa_status(full),
    }


def list_installed_apps(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    wl_pkgs = {str(x.get("package") or "") for x in (pcfg.get("autonomous") or {}).get("whitelist_apps") or [] if isinstance(x, dict)}
    driver, info = resolve_active_driver(full)
    if driver is None:
        return {"ok": False, "error": info.get("error") or "手机当前离线", "apps": []}
    try:
        raw_apps = driver.list_apps()
        for a in raw_apps:
            a["whitelisted"] = a["package"] in wl_pkgs
        return {
            "ok": True,
            "transport": driver.transport,
            "device_label": driver.device_label,
            "apps": raw_apps,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "apps": []}


def _guess_game_phase(obs: str, thought: str, act: str) -> str:
    txt = f"{obs} {thought}"
    if any(k in txt for k in ("抽卡", "ガシャ", "ガチャ", "十连", "出金")):
        return "抽卡"
    if any(k in txt for k in ("剩余回合", "CLEAR", "技能卡", "出牌", "体力", "好印象", "干劲", "打牌", "期中", "期末", "考试")):
        return "打牌育成"
    if any(k in txt for k in ("对话", "台词", "剧情", "交流", "学园长", "老师", "Live", "演唱会", "舞台")):
        return "看剧情/演出"
    if any(k in txt for k in ("下载", "加载", "连接", "LOADING")):
        return "加载中"
    if act == "search_guide":
        return "局内查攻略"
    return "游戏中"


def run_phone_task(
    task: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    max_steps: Optional[int] = None,
    force_mode: str = "",
    browse_mode: bool = False,
    allowed_packages: Optional[List[str]] = None,
    initial_app: str = "",
    app_name: str = "",
    continuous_flow: bool = False,
    max_session_sec: float = 0.0,
    remaining_daily_sec: float = 0.0,
    segment_steps: int = 10,
    on_step: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_heartbeat: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_highlight: Optional[Callable[[Dict[str, Any]], None]] = None,
    highlight_cooldown_sec: float = 600.0,
    on_deep_think: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
    vision_decider: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
    on_approval_needed: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    task = str(task or "").strip()
    if not task:
        return {"ok": False, "error": "任务描述不能为空"}

    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    if not pcfg.get("enabled", True):
        return {"ok": False, "error": "手机操控功能已在 config.json 中关闭"}

    if not _TASK_LOCK.acquire(blocking=False):
        return {"ok": False, "error": f"小汐正在执行另一个手机任务：{_RUNTIME_STATE.get('task', '')}"}

    t0 = time.time()
    _STOP_EVENT.clear()
    clear_live_master_notes()
    acfg = pcfg.get("autonomous") or {}
    if continuous_flow:
        cfg_sess_min = int(acfg.get("max_session_minutes", 0) or 0)
        cfg_day_min = int(acfg.get("daily_play_minutes", 0) or 0)
        sess_cap = float(max_session_sec) if max_session_sec > 0 else (float(cfg_sess_min) * 60.0 if cfg_sess_min > 0 else 0.0)
        daily_rem = float(remaining_daily_sec) if remaining_daily_sec > 0 else (float(cfg_day_min) * 60.0 if cfg_day_min > 0 else 0.0)
        caps = [x for x in (sess_cap, daily_rem) if x > 0]
        eff_time_limit = max(90.0, min(caps)) if caps else 0.0  # 0.0 = 彻底不限时，想玩多久玩多久
        limit = 0  # 0 = 沉浸连玩不设硬步数封顶，由小汐自己玩尽兴/卡死保护/紧急停止结束
    else:
        eff_time_limit = float(max_session_sec or 0.0)
        limit = max(1, min(30, int(max_steps or pcfg.get("max_steps") or 14)))
    eff_seg = max(5, int(segment_steps or acfg.get("segment_steps") or 10))
    # 局内查攻略不设篇数上限（仅防连续两步查完全一样的词）
    task_id = f"pt_{datetime.datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:4]}"
    eff_app_name = app_name or PKG_TO_FRIENDLY_NAME.get(initial_app, "") or task[:24]

    lease_ok, lease_info = xgb.acquire_device_lease(
        "visual_agent",
        task_id=task_id,
        engine="visual_agent",
        app_name=eff_app_name,
        label=task[:40],
        cfg=full,
    )
    if not lease_ok:
        _TASK_LOCK.release()
        holder = str(lease_info.get("engine") or lease_info.get("holder") or "另一任务")
        h_lbl = str(lease_info.get("label") or lease_info.get("app_name") or "")
        return {"ok": False, "error": f"设备当前正被 {holder} 独占使用中（{h_lbl}），请先停止后再启动"}

    xgb.reset_game_control_state(full)
    seen_cmd_ids: set = set()
    is_paused = False

    def _sleep_interruptible(sec: float) -> bool:
        """可被跨进程 stop/pause 秒级打断的等待；返回 True 表示收到急停信号。"""
        end_t = time.time() + max(0.0, float(sec))
        while time.time() < end_t:
            if _STOP_EVENT.is_set():
                return True
            _, stop_req, _ = xgb.poll_game_control_cmds(t0, seen_ids=None, cfg=full)
            if stop_req:
                _STOP_EVENT.set()
                return True
            rem = end_t - time.time()
            if rem <= 0:
                break
            _STOP_EVENT.wait(timeout=min(0.25, rem))
        return _STOP_EVENT.is_set()

    try:
        driver, info = resolve_active_driver(full, force_mode=force_mode)
        if driver is None:
            return {"ok": False, "error": info.get("error") or "手机当前离线"}

        _RUNTIME_STATE.update(
            {
                "running": True,
                "task_id": task_id,
                "task": task,
                "app_name": eff_app_name,
                "continuous_flow": bool(continuous_flow),
                "session_budget_sec": int(eff_time_limit) if continuous_flow else 0,
                "elapsed_sec": 0.0,
                "transport": driver.transport,
                "device_label": driver.device_label,
                "started_at": t0,
                "finished_at": 0.0,
                "current_step": 0,
                "max_steps": limit,
                "status": "running",
                "summary": "",
                "error": "",
                "blocked_by_safety": False,
                "steps": [],
            }
        )
        _persist_state(full)
        xgb.update_live_game_state(
            {
                "running": True,
                "paused": False,
                "engine": "visual_agent",
                "task_id": task_id,
                "app_name": eff_app_name,
                "package": initial_app,
                "transport": driver.transport,
                "device_label": driver.device_label,
                "continuous_flow": bool(continuous_flow),
                "goal": task[:160],
                "started_at": t0,
                "current_step": 0,
                "elapsed_sec": 0.0,
                "phase_guess": "启动中",
                "recent_observations": [],
                "recent_guides": [],
                "last_action": "",
                "latest_screenshot": "",
                "status": "running",
            },
            cfg=full,
        )

        if initial_app:
            try:
                driver.open_app(initial_app)
                _sleep_interruptible(1.6)
            except Exception as open_exc:
                log.warning("预打开目标应用 %s 失败，将交由模型处理: %s", initial_app, open_exc)

        history: List[str] = []
        observations: List[str] = []
        milestones: List[str] = []
        guides_checked: List[Dict[str, Any]] = []
        last_guide_query = ""
        last_snap: Optional[Path] = None
        highlight_snap: Optional[Path] = None
        last_highlight_share_ts = t0  # 至少玩满首段冷却后再中途冒泡，避免开局前几秒刷屏
        final_summary = ""
        status = "failed"
        blocked = False
        last_hb_ts = t0
        last_step_sig: Optional[Tuple[str, str, str]] = None
        last_frame_sig: Optional[bytes] = None
        same_frame_streak = 0
        stall_streak = 0
        last_click_info: Optional[Dict[str, Any]] = None
        last_deep_step = -10
        last_deep_ts = 0.0
        approval_until_ts = 0.0
        pinned_master_order = ""
        use_agy_primary = bool(vision_decider is not None and pcfg.get("use_agy_main_brain_vision", True))

        _GOAL_SWITCH_HINT_RE = re.compile(
            r"(看\s*box|翻\s*box|查\s*box|回主界面|中断培育|退出培育|中断育成|退出育成|"
            r"别推|别继续|别打了|先别打|先去|改去|换去|换个|停下来先|主界面)",
            re.IGNORECASE,
        )

        def _add_milestone(msg_m: str) -> None:
            s_m = f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {str(msg_m or '').strip()[:95]}"
            if not milestones or milestones[-1] != s_m:
                milestones.append(s_m)
                if len(milestones) > 12:
                    del milestones[:-12]

        def _apply_master_directive(raw_text: str, *, force_replace_goal: bool = False) -> None:
            nonlocal task, pinned_master_order, approval_until_ts, stall_streak, same_frame_streak
            txt_d = str(raw_text or "").strip()
            if not txt_d:
                return
            is_goal = bool(force_replace_goal)
            if txt_d.startswith("GOAL::"):
                txt_d = txt_d[6:].strip()
                is_goal = True
            if not txt_d:
                return
            if not is_goal and _GOAL_SWITCH_HINT_RE.search(txt_d):
                is_goal = True
            pinned_master_order = txt_d[:220]
            if is_goal:
                task = txt_d[:220]
                _RUNTIME_STATE["task"] = task
                # 切目标时清空旧培育历史，彻底避免旧上下文把模型拉回老任务
                history[:] = [f"【老大刚刚改派新目标！立即放弃旧任务，全力执行】{task}"]
                _add_milestone(f"改派主目标：{task[:55]}")
                xgb.update_live_game_state(
                    {
                        "goal": task[:160],
                        "phase_guess": f"切目标·{task[:16]}",
                        "milestones": list(milestones[-12:]),
                    },
                    cfg=full,
                )
            else:
                tag_line = f"【老大刚刚在 QQ 实时交代，请立刻照做】{txt_d}"
                if not history or history[-1] != tag_line:
                    history.append(tag_line)
                _add_milestone(f"收到老大实时指令：{txt_d[:55]}")
            if _is_master_asset_approval_text(txt_d):
                approval_until_ts = time.time() + 45.0
                _add_milestone(f"老大已明确批准本次资产确认（45s有效）：{txt_d[:45]}")
            stall_streak = 0
            same_frame_streak = 0

        _add_milestone(f"启动《{eff_app_name}》({'agy主脑手打' if use_agy_primary else '视觉手打'})：{task[:45]}")

        step = 0
        while True:
            step += 1
            if limit > 0 and step > limit:
                status = "done" if history else "failed"
                final_summary = (
                    "；".join(observations[-3:])
                    if (browse_mode and observations)
                    else f"已执行完 {limit} 步上限，最后一步：{history[-1] if history else '无'}"
                )
                break

            # 跨进程轮询控制指令（急停 / 暂停 / 恢复 / 改主目标 / 实时指导），并续期独占租约
            xgb.renew_device_lease(task_id, cfg=full)
            new_cmds, stop_req, paused_flag = xgb.poll_game_control_cmds(t0, seen_ids=seen_cmd_ids, cfg=full)
            if stop_req or _STOP_EVENT.is_set():
                status = "stopped"
                final_summary = "已按主人指令中止游戏操作"
                break
            for c_it in new_cmds:
                ctype = str(c_it.get("cmd") or "")
                cpay = str(c_it.get("payload") or "").strip()
                if ctype == "goal" and cpay:
                    _apply_master_directive(cpay, force_replace_goal=True)
                    is_paused = False
                elif ctype == "hint" and cpay:
                    _apply_master_directive(cpay, force_replace_goal=False)
                elif ctype == "pause":
                    is_paused = True
                elif ctype == "resume":
                    is_paused = False
            if paused_flag:
                is_paused = True

            # 挂起暂停循环（保留游戏当前画面与进度，直到老大喊继续或急停）
            if is_paused:
                _RUNTIME_STATE["status"] = "paused"
                xgb.update_live_game_state({"paused": True, "status": "paused", "phase_guess": "已暂停等老大喊继续"}, cfg=full)
                log.info("⏸️ 小汐游戏连玩已挂起暂停（保留当前画面）")
                while is_paused:
                    if _STOP_EVENT.is_set():
                        break
                    xgb.renew_device_lease(task_id, cfg=full)
                    p_cmds, p_stop, p_flag = xgb.poll_game_control_cmds(t0, seen_ids=seen_cmd_ids, cfg=full)
                    if p_stop:
                        _STOP_EVENT.set()
                        break
                    for pc in p_cmds:
                        pct = str(pc.get("cmd") or "")
                        ppay = str(pc.get("payload") or "").strip()
                        if pct == "resume":
                            is_paused = False
                        elif pct == "goal" and ppay:
                            _apply_master_directive(ppay, force_replace_goal=True)
                            is_paused = False
                        elif pct == "hint" and ppay:
                            _apply_master_directive(ppay, force_replace_goal=False)
                            is_paused = False
                            try:
                                res_unp = xgb.send_game_control_cmd("resume", origin="master_hint_unpause", cfg=full)
                                if isinstance(res_unp, dict) and res_unp.get("id"):
                                    seen_cmd_ids.add(str(res_unp["id"]))
                            except Exception:
                                pass
                    if not p_flag:
                        is_paused = False
                    if is_paused:
                        _STOP_EVENT.wait(timeout=0.5)
                if _STOP_EVENT.is_set():
                    status = "stopped"
                    final_summary = "已按主人指令中止游戏操作"
                    break
                _RUNTIME_STATE["status"] = "running"
                xgb.update_live_game_state({"paused": False, "status": "running", "phase_guess": "恢复继续玩"}, cfg=full)
                log.info("▶️ 小汐游戏连玩已原地恢复继续")
                step -= 1
                continue

            # 兜底吸收同进程队列里的实时指导/目标切换（去重）
            live_notes = pop_live_master_notes()
            if live_notes:
                for ln in live_notes:
                    if ln.startswith("GOAL::"):
                        _apply_master_directive(ln[6:], force_replace_goal=True)
                    elif ln != pinned_master_order:
                        _apply_master_directive(ln, force_replace_goal=False)

            now_step = time.time()
            elapsed_now = now_step - t0
            _RUNTIME_STATE["elapsed_sec"] = round(elapsed_now, 1)
            if continuous_flow and eff_time_limit > 0 and elapsed_now >= eff_time_limit:
                status = "done"
                final_summary = (
                    f"一口气专心玩了 {elapsed_now / 60.0:.1f} 分钟（达到设定时长上限，开心收尾）"
                    + (f"：{'；'.join(observations[-3:])}" if observations else "")
                )
                break

            if on_heartbeat and (now_step - last_hb_ts) >= 45.0:
                last_hb_ts = now_step
                try:
                    on_heartbeat(
                        {
                            "step": step,
                            "elapsed_sec": round(elapsed_now, 1),
                            "app_name": _RUNTIME_STATE["app_name"],
                        }
                    )
                except Exception:
                    pass

            _RUNTIME_STATE["current_step"] = step
            state = driver.get_screen_state(with_screenshot=True)
            if state.screenshot_path:
                last_snap = state.screenshot_path
                _RUNTIME_STATE["last_screenshot"] = str(last_snap)
                _RUNTIME_STATE["last_screenshot_url"] = f"/api/phone/snap/{last_snap.name}"
            cur_fsig = _quick_frame_sig(state.ai_image_path or state.screenshot_path)
            if cur_fsig is not None and last_frame_sig is not None and cur_fsig == last_frame_sig:
                same_frame_streak += 1
                if same_frame_streak == 2:
                    history.append(
                        "【画面未变化警告】连续 2 步画面几乎纹丝不动！可能原因：① 处于新手教学锁屏，只能点击带白色发光框/手指引导的那张高亮卡或按钮；② 技能卡需要先点一下选中(SELECT)再点同一张卡第 2 下打出（可用 repeat:2）；③ 点偏了。请换点高亮引导目标或双击确认！"
                    )
                elif same_frame_streak >= 6:
                    status = "done"
                    final_summary = f"画面连续 {same_frame_streak} 步未产生变化，先停手保留当前界面并汇报老大"
                    break
            else:
                same_frame_streak = 0
            last_frame_sig = cur_fsig

            block_reason = _check_safety_block(state, pcfg, allowed_packages=allowed_packages)
            if block_reason:
                blocked = True
                status = "blocked"
                final_summary = block_reason
                rec = {"step": step, "action": "blocked", "thought": block_reason, "detail": state.package}
                _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [rec])[-40:]
                if on_step:
                    on_step(rec)
                if browse_mode:
                    try:
                        driver.press_key("home")
                    except Exception:
                        pass
                break

            flow_hint = ""
            if continuous_flow:
                if eff_time_limit > 0:
                    rem_sess_min = max(0.0, (eff_time_limit - elapsed_now) / 60.0)
                    if (eff_time_limit - elapsed_now) <= 95.0:
                        flow_hint = (
                            f"【沉浸连玩 · 时间快到啦】你已经连续玩了 {elapsed_now / 60.0:.1f} 分钟，设定时长只剩约 {rem_sess_min:.1f} 分钟。"
                            "请尽快在当前合适节点收尾并返回 action='done'（不要再开一整局新的长育成），总结好这趟收获！"
                        )
                    elif step >= eff_seg and (step % eff_seg == 0):
                        flow_hint = (
                            f"【沉浸连玩 · 阶段自检】你已经连续专心玩了 {elapsed_now / 60.0:.1f} 分钟（本轮还可继续约 {rem_sess_min:.1f} 分钟）。"
                            "如果你正上头或一局育成/剧情还没打完，就放手继续玩下去，完全不用中途退出；"
                            "如果刚打完一整局觉得满足了、或者卡关想歇会儿，再返回 action='done' 优雅收尾。"
                        )
                    elif step == 1:
                        flow_hint = (
                            f"【沉浸连玩模式已开启】现在完全属于你的游戏时间（本轮最多 {eff_time_limit / 60.0:.0f} 分钟，期间不会切去刷B站或干别的事）。"
                            "放开去完整体验剧情、研究打牌（优先结合画面详情与已有笔记自己判断，只有真卡关时才查攻略），玩尽兴或告一段落时再自己返回 action='done'！"
                        )
                else:
                    if step == 1:
                        flow_hint = (
                            "【自由沉浸连玩】现在完全属于你的游戏时间，期间不会切去刷B站或干别的事。"
                            "专心体验剧情和育成打牌，优先自己看界面与已有攻略笔记判断，只有在真正卡关或遇到完全看不懂的关键机制时才用 search_guide（每局最多 2 次）；玩尽兴或想歇会儿时再返回 action='done'！"
                        )
                    elif step >= eff_seg and (step % eff_seg == 0):
                        flow_hint = (
                            f"【自由沉浸连玩 · 状态提醒】你已经连续专心玩了 {elapsed_now / 60.0:.1f} 分钟（当前无时长上限）。"
                            "如果还在兴头上或者一局育成/剧情没打完，就继续痛快玩下去；如果刚打完觉得满足了、或者想先歇会儿，就自己返回 action='done' 收尾。"
                        )

            # 低 CPU 线程上限 + 静止帧缓存的本地 OCR（优先读已同步落盘的 ai_image_path，避免与异步 PNG 落盘竞态，并精准还原至原屏坐标）
            cur_ocr_boxes: List[Dict[str, Any]] = list(state.ocr_boxes or [])
            if not cur_ocr_boxes:
                _ocr_src = (
                    state.ai_image_path
                    if (state.ai_image_path and state.ai_image_path.is_file())
                    else (state.screenshot_path if (state.screenshot_path and state.screenshot_path.is_file()) else None)
                )
                if _ocr_src is not None:
                    try:
                        import cv2

                        bgr_o = cv2.imread(str(_ocr_src))
                        if bgr_o is not None:
                            oh, ow = bgr_o.shape[:2]
                            raw_boxes = xmf.run_local_ocr_boxes(bgr_o, max_side=640, use_cache=True)
                            sx = float(state.width) / float(max(1, ow))
                            sy = float(state.height) / float(max(1, oh))
                            if abs(sx - 1.0) > 0.01 or abs(sy - 1.0) > 0.01:
                                scaled_boxes: List[Dict[str, Any]] = []
                                for b in raw_boxes:
                                    x1, y1, x2, y2 = b["bounds"]
                                    nx1, ny1 = int(round(x1 * sx)), int(round(y1 * sy))
                                    nx2, ny2 = int(round(x2 * sx)), int(round(y2 * sy))
                                    nb = dict(b)
                                    nb["bounds"] = (nx1, ny1, nx2, ny2)
                                    nb["center"] = ((nx1 + nx2) // 2, (ny1 + ny2) // 2)
                                    scaled_boxes.append(nb)
                                cur_ocr_boxes = scaled_boxes
                            else:
                                cur_ocr_boxes = raw_boxes
                    except Exception:
                        pass

            # 0-Token 本地极速反射层（严格排除剧情对话，仅对纯 LOADING / 标题页 / 一键领取 / 纯领奖弹窗毫秒级处理）
            decision = None
            if bool(pcfg.get("reflex_auto_tap", True)) and cur_ocr_boxes:
                decision = xmf.try_local_reflex_decision(
                    cur_ocr_boxes,
                    width=state.width,
                    height=state.height,
                    task=task,
                    browse_mode=browse_mode,
                )

            # 仅当需要唤醒视觉模型/主脑时才绘制 0~1000 网格标尺 + 红圈落点辅助图（反射命中时零开销跳过）
            vision_img = (
                _annotate_vision_grid(state.ai_image_path or state.screenshot_path, last_click=last_click_info)
                if decision is None
                else None
            )

            # 方案 A：优先由 agy 主脑亲眼直看内联网格图做主循环决策；若主脑偶发异常再优雅回退 Gemini Flash
            if decision is None and use_agy_primary and vision_decider is not None:
                eff_pkg_v = state.package or initial_app
                v_ctx = {
                    "step": step,
                    "task": task,
                    "app_name": _RUNTIME_STATE["app_name"],
                    "package": eff_pkg_v,
                    "width": state.width,
                    "height": state.height,
                    "vision_image_path": str(vision_img) if vision_img else "",
                    "screenshot_path": str(state.screenshot_path) if state.screenshot_path else "",
                    "history": list(history[-8:]),
                    "flow_status_hint": flow_hint,
                    "pinned_master_order": pinned_master_order,
                    "last_click_info": dict(last_click_info) if isinstance(last_click_info, dict) else None,
                    "game_soul_ctx": xgs.format_game_soul_for_phone(package=eff_pkg_v, name=_RUNTIME_STATE["app_name"], cfg=full)
                    if xgs.is_game_package(eff_pkg_v, task)
                    else "",
                }
                for _va in range(2):
                    try:
                        agy_dec = vision_decider(v_ctx)
                        if isinstance(agy_dec, dict) and agy_dec.get("action"):
                            decision = agy_dec
                            break
                    except Exception as agy_exc:
                        log.warning("⚠️ agy 主脑视觉步进异常 (try=%d): %s", _va + 1, str(agy_exc)[:120])
                        time.sleep(0.5)

            if decision is None:
                decision = _decide_next_action(
                    task=task,
                    state=state,
                    history=history,
                    step=step,
                    max_steps=limit,
                    full_cfg=full,
                    pcfg=pcfg,
                    browse_mode=browse_mode,
                    allowed_packages=allowed_packages,
                    game_pkg_hint=initial_app,
                    can_search_guide=True,
                    continuous_flow=continuous_flow,
                    flow_status_hint=flow_hint,
                    vision_image_path=vision_img,
                    last_click_info=last_click_info,
                    can_deep_think=bool(on_deep_think),
                    pinned_master_order=pinned_master_order,
                )

            # 非方案A（降级跑视觉小脑）时保留快慢双脑升级兜底（本地 0-Token 反射命中的纯加载/标题帧绝不误升级）
            if (not use_agy_primary or str(decision.get("_used_model") or "") != "agy-main-brain") and on_deep_think and decision is not None and not decision.get("_is_reflex"):
                esc_ok, esc_reason = _should_auto_escalate_deep_think(
                    decision,
                    obs=str(decision.get("observed") or ""),
                    same_frame_streak=same_frame_streak,
                    step=step,
                    last_deep_step=last_deep_step,
                    last_deep_ts=last_deep_ts,
                )
                if esc_ok:
                    last_deep_step = step
                    last_deep_ts = time.time()
                    xgb.update_live_game_state(
                        {
                            "phase_guess": f"主脑深度接管({esc_reason[:16]})",
                            "last_action": f"第{step}步 召唤 agy 主脑深思：{esc_reason[:32]}",
                        },
                        cfg=full,
                    )
                    try:
                        eff_pkg_d = state.package or initial_app
                        deep_dec = on_deep_think(
                            {
                                "step": step,
                                "task": task,
                                "app_name": _RUNTIME_STATE["app_name"],
                                "package": eff_pkg_d,
                                "reason": esc_reason,
                                "vision_image_path": str(vision_img) if vision_img else "",
                                "screenshot_path": str(state.screenshot_path) if state.screenshot_path else "",
                                "history": list(history[-8:]),
                                "fast_decision": dict(decision),
                                "last_click_info": dict(last_click_info) if isinstance(last_click_info, dict) else None,
                                "game_soul_ctx": xgs.format_game_soul_for_phone(package=eff_pkg_d, name=_RUNTIME_STATE["app_name"], cfg=full)
                                if xgs.is_game_package(eff_pkg_d, task)
                                else "",
                            }
                        )
                        if isinstance(deep_dec, dict) and deep_dec.get("action"):
                            log.info(
                                "🧠 [快慢双脑·主脑接管一步] step=%d reason=%s -> %s @(%s,%s) %s",
                                step,
                                esc_reason,
                                deep_dec.get("action"),
                                deep_dec.get("x"),
                                deep_dec.get("y"),
                                str(deep_dec.get("thought") or "")[:40],
                            )
                            decision = deep_dec
                    except Exception as deep_exc:
                        log.debug("主脑单步深思回退快脑决策: %s", deep_exc)

            # 实时沉淀新探索到的 UI 地标到游戏灵魂地图
            ui_disc = decision.get("ui_discovery")
            if isinstance(ui_disc, dict) and str(ui_disc.get("entry") or "").strip():
                g_pkg_u = state.package or initial_app
                if xgs.is_game_package(g_pkg_u, task):
                    try:
                        xgs.record_ui_discovery(
                            package=g_pkg_u,
                            game_name=_RUNTIME_STATE["app_name"],
                            screen=str(ui_disc.get("screen") or ""),
                            entry=str(ui_disc.get("entry") or ""),
                            x=ui_disc.get("x"),
                            y=ui_disc.get("y"),
                            note=str(ui_disc.get("note") or ""),
                            cfg=full,
                        )
                    except Exception:
                        pass
            act = str(decision.get("action") or "").lower().strip()
            thought = str(decision.get("thought") or "")[:140]
            thinking_snip = str(decision.get("_thinking") or "")[:280]
            obs = str(decision.get("observed") or "").strip()[:140]
            if obs:
                observations.append(obs)
                if len(observations) > 36:
                    observations = observations[-36:]
            if decision.get("interesting") and state.screenshot_path:
                highlight_snap = state.screenshot_path
            used_mdl = str(decision.get("_used_model") or pcfg.get("model") or "")

            if act == "done":
                status = "done"
                final_summary = str(decision.get("summary") or thought or "任务已完成")
                if state.screenshot_path and highlight_snap is None:
                    highlight_snap = state.screenshot_path
                rec = {"step": step, "action": "done", "thought": thought, "thinking": thinking_snip, "detail": final_summary, "model": used_mdl}
                _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [rec])[-40:]
                if on_step:
                    on_step(rec)
                break
            if act == "fail":
                status = "failed"
                final_summary = str(decision.get("summary") or thought or "无法继续完成该任务")
                rec = {"step": step, "action": "fail", "thought": thought, "thinking": thinking_snip, "detail": final_summary, "model": used_mdl}
                _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [rec])[-40:]
                if on_step:
                    on_step(rec)
                break

            if act == "search_guide":
                q = str(decision.get("query") or decision.get("text") or "").strip()
                g_pkg = state.package or initial_app
                g_name = app_name or PKG_TO_FRIENDLY_NAME.get(g_pkg, "") or task[:24]
                if len(guides_checked) >= 2:
                    detail = "本局已经查过 2 次攻略了，请先结合已有笔记和画面信息直接操作，不要反复查攻略"
                    history.append(f"第{step}步 {detail}")
                elif not q or q.lower() == last_guide_query.lower():
                    detail = "刚才已经查过完全一样的问题了，请直接操作画面或看已有笔记"
                    history.append(f"第{step}步 {detail}")
                else:
                    existing_g = xgs.find_similar_guide(package=g_pkg, game_name=g_name, query=q, cfg=full)
                    if existing_g is not None:
                        last_guide_query = q
                        cached_tk = str(existing_g.get("takeaway") or "")
                        history.append(f"第{step}步 命中本地攻略笔记[{existing_g.get('query','')}] -> {cached_tk[:260]}")
                        detail = f"笔记本里已有相似攻略，直接复用不再重复联网：{cached_tk[:140]}"
                        stall_streak = 0
                    else:
                        last_guide_query = q
                        gres = xgs.research_game_guide(g_name, q, package=g_pkg, cfg=full)
                        if gres.get("ok"):
                            takeaway = str(gres.get("takeaway") or "")
                            guides_checked.append({"query": q, "takeaway": takeaway})
                            history.append(f"第{step}步 自主查攻略[{q}] -> {takeaway[:260]}")
                            detail = f"已查到攻略并记入笔记本：{takeaway[:140]}"
                            stall_streak = 0
                        else:
                            detail = f"查攻略失败：{gres.get('error')}"
                            history.append(f"第{step}步 查攻略[{q}] 失败")
                rec = {"step": step, "action": "search_guide", "thought": thought, "thinking": thinking_snip, "detail": detail, "model": used_mdl}
                _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [rec])[-40:]
                _persist_state(full)
                if on_step:
                    on_step(rec)
                continue

            # 自主模式下阻止模型偷偷 open_app 到白名单外的包
            if act == "open_app" and allowed_packages is not None:
                req_app = str(decision.get("app") or decision.get("text") or "").strip()
                resolved_pkg = COMMON_APP_PACKAGES.get(req_app.lower()) or COMMON_APP_PACKAGES.get(req_app) or req_app
                allowed_low = {str(p or "").strip().lower() for p in allowed_packages if str(p or "").strip()}
                resolved_low = str(resolved_pkg or "").strip().lower()
                if allowed_low and (not resolved_low or resolved_low not in allowed_low):
                    detail = f"白名单拦截: 拒绝打开 {resolved_pkg}"
                    history.append(f"第{step}步 {detail}")
                    _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [{"step": step, "action": "blocked_open", "thought": thought, "detail": detail, "model": used_mdl}])[-40:]
                    continue

            # 代码级不可逆资产硬锁（自选 SSR / 获取确认 / 抽卡执行 / 稀有兑换）：在发出 tap 前强制拦截、原地挂起并拍屏请示老大！
            asset_locked, lock_reason, lock_phrase = check_irreversible_asset_lock(
                decision,
                state,
                cur_ocr_boxes,
                approval_until_ts=approval_until_ts,
            )
            if asset_locked:
                log.warning("🛑 [不可逆资产硬锁拦截] step=%d %s", step, lock_reason)
                _add_milestone(f"🛑 硬锁拦截「{lock_phrase}」并自动挂起等老大拍板")
                history.append(f"【系统硬锁已拦截】{lock_reason}，未经老大明示禁止确认！")
                rec = {"step": step, "action": "asset_lock_pause", "thought": lock_reason, "detail": lock_phrase, "model": used_mdl}
                _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [rec])[-40:]
                _RUNTIME_STATE["status"] = "paused"
                _persist_state(full)
                xgb.send_game_control_cmd("pause", origin="asset_hard_lock", cfg=full)
                xgb.update_live_game_state(
                    {
                        "running": True,
                        "paused": True,
                        "status": "paused",
                        "phase_guess": f"硬锁暂停·等老大批准({lock_phrase[:10]})",
                        "milestones": list(milestones[-12:]),
                        "last_action": f"第{step}步 🛑 已拦截不可逆点击({lock_phrase})，原地挂起等老大确认",
                        "latest_screenshot": str(state.screenshot_path) if state.screenshot_path else (str(last_snap) if last_snap else ""),
                    },
                    cfg=full,
                )
                if on_approval_needed:
                    try:
                        on_approval_needed(
                            {
                                "app_name": eff_app_name,
                                "step": step,
                                "reason": lock_reason,
                                "matched": lock_phrase,
                                "observed": obs,
                                "thought": thought,
                                "screenshot_path": str(state.screenshot_path) if state.screenshot_path else (str(last_snap) if last_snap else ""),
                            }
                        )
                    except Exception:
                        pass
                is_paused = True
                step -= 1
                continue

            try:
                detail = _execute_step_action(driver, state, decision)
            except Exception as act_exc:
                detail = f"执行异常: {act_exc}"

            # 记录本步实际归一化落点，供下一帧绘制红色靶心回显纠偏（若本步是一思多动 actions，记录最后一个落点）
            _lci_src = decision
            _lci_act = act
            if isinstance(decision.get("actions"), list) and decision["actions"]:
                for _sub_lci in reversed(decision["actions"][:4]):
                    if isinstance(_sub_lci, dict) and str(_sub_lci.get("action") or "").lower().strip() in ("tap", "long_press", "swipe", "tap_element"):
                        _lci_src = _sub_lci
                        _lci_act = str(_sub_lci.get("action") or "").lower().strip()
                        break
            if _lci_act in ("tap", "long_press", "swipe"):
                try:
                    px1, py1 = _resolve_xy(_lci_src.get("x"), _lci_src.get("y"), state.width, state.height)
                    lci: Dict[str, Any] = {
                        "action": _lci_act,
                        "nx": int(round(px1 * 1000.0 / max(1, state.width))),
                        "ny": int(round(py1 * 1000.0 / max(1, state.height))),
                    }
                    if _lci_act == "swipe":
                        px2, py2 = _resolve_xy(_lci_src.get("x2"), _lci_src.get("y2"), state.width, state.height, default_nx=500, default_ny=280)
                        lci["nx2"] = int(round(px2 * 1000.0 / max(1, state.width)))
                        lci["ny2"] = int(round(py2 * 1000.0 / max(1, state.height)))
                    last_click_info = lci
                except Exception:
                    last_click_info = None
            elif _lci_act == "tap_element":
                eid_c = int(_lci_src.get("element_id") or 0)
                tgt_c = next((el for el in state.elements if el.idx == eid_c), None)
                if tgt_c is not None:
                    cx, cy = tgt_c.center
                    last_click_info = {
                        "action": "tap",
                        "nx": int(round(cx * 1000.0 / max(1, state.width))),
                        "ny": int(round(cy * 1000.0 / max(1, state.height))),
                    }
                else:
                    last_click_info = None
            elif _lci_act in ("open_app", "key"):
                last_click_info = None
            history.append(f"第{step}步 {act} -> {detail}（{thought}）")
            rec = {"step": step, "action": act, "thought": thought, "thinking": thinking_snip, "detail": detail, "model": used_mdl}
            _RUNTIME_STATE["steps"] = (_RUNTIME_STATE["steps"] + [rec])[-40:]
            _persist_state(full)

            # 实时写入跨进程状态总线（让主脑、桌宠、观测站随时知道这一秒具体在干嘛 + 看到什么）
            phase_now = _guess_game_phase(obs, thought, act)
            xgb.update_live_game_state(
                {
                    "running": True,
                    "paused": False,
                    "engine": "visual_agent",
                    "package": state.package or initial_app,
                    "current_step": step,
                    "elapsed_sec": round(time.time() - t0, 1),
                    "phase_guess": phase_now,
                    "recent_observations": [f"第{max(1, step - len(observations[-6:]) + 1 + i)}步：{o}" for i, o in enumerate(observations[-6:])],
                    "milestones": list(milestones[-12:]),
                    "recent_guides": [f"{g['query']}：{g['takeaway'][:60]}" for g in guides_checked[-3:]],
                    "last_action": f"第{step}步 {act} -> {detail[:45]}（{thought[:35]}）",
                    "latest_screenshot": str(state.screenshot_path) if state.screenshot_path else (str(last_snap) if last_snap else ""),
                },
                cfg=full,
            )

            # 中场高光实时冒泡（无上限连玩时，每间隔 >= highlight_cooldown_sec 默认 10 分钟允许顺手发一次精彩图）
            if (
                continuous_flow
                and decision.get("interesting")
                and state.screenshot_path
                and state.screenshot_path.is_file()
            ):
                xgb.record_game_highlight(
                    game_name=eff_app_name,
                    package=state.package or initial_app,
                    screenshot_path=str(state.screenshot_path),
                    caption=obs or thought,
                    score=9,
                    cfg=full,
                )
                if on_highlight and (time.time() - last_highlight_share_ts) >= float(highlight_cooldown_sec or 600.0):
                    last_highlight_share_ts = time.time()
                    try:
                        on_highlight(
                            {
                                "app_name": eff_app_name,
                                "package": state.package or initial_app,
                                "screenshot_path": str(state.screenshot_path),
                                "step": step,
                                "elapsed_sec": round(time.time() - t0, 1),
                                "observed": obs,
                                "thought": thought,
                                "recent_observations": list(observations[-5:]),
                            }
                        )
                    except Exception:
                        pass

            if on_step:
                on_step(rec)

            # 连续卡死检测（防沉浸连玩模式下死循环原地狂点）
            sig = (state.package or "", f"{act}:{detail[:28]}", obs[:28])
            if last_step_sig is not None and (sig == last_step_sig or (sig[0] == last_step_sig[0] and sig[2] and sig[2] == last_step_sig[2])):
                stall_streak += 1
            else:
                stall_streak = 0
            last_step_sig = sig
            if stall_streak == 4:
                history.append("【系统防卡死提醒】连续几步画面几乎没变化，可能点偏或卡在看不懂的弹窗了：请换个位置/点返回，或调用 search_guide 查一下，实在卡住就返回 action='done' 收尾把问题留到局外查攻略。")
            elif stall_streak >= 6:
                status = "done"
                final_summary = f"玩到一处画面连续停滞未动，先收尾退回桌面并把疑问记下等局外查攻略（共玩了 {(time.time() - t0) / 60.0:.1f} 分钟）"
                break

            pause_s = _post_action_sleep(act, decision)
            if driver.transport == "mumu" and act == "tap" and not int(decision.get("wait_ms") or 0):
                pause_s = 0.18
            if pause_s > 0:
                if _sleep_interruptible(pause_s):
                    status = "stopped"
                    final_summary = "已按主人指令中止游戏操作"
                    break

        # 结束前先拍最终精彩图，再在自主模式下优雅回桌面
        try:
            final_p = driver.screenshot()
            last_snap = final_p
            if highlight_snap is None:
                highlight_snap = final_p
            _RUNTIME_STATE["last_screenshot"] = str(final_p)
            _RUNTIME_STATE["last_screenshot_url"] = f"/api/phone/snap/{final_p.name}"
        except Exception:
            pass
        if browse_mode and not blocked and status != "stopped" and driver.transport != "mumu":
            try:
                driver.press_key("home")
            except Exception:
                pass

        best_snap = highlight_snap or last_snap
        elapsed = round(time.time() - t0, 1)
        _RUNTIME_STATE.update(
            {
                "running": False,
                "finished_at": time.time(),
                "elapsed_sec": elapsed,
                "status": status,
                "summary": final_summary,
                "blocked_by_safety": blocked,
            }
        )
        _persist_state(full)
        xgb.clear_live_game_state(status=status, summary=final_summary, cfg=full)
        return {
            "ok": status == "done",
            "status": status,
            "task_id": task_id,
            "transport": driver.transport,
            "device_label": driver.device_label,
            "summary": final_summary,
            "observations": observations,
            "blocked_by_safety": blocked,
            "steps": list(_RUNTIME_STATE["steps"]),
            "final_screenshot": str(best_snap) if best_snap else "",
            "final_screenshot_url": f"/api/phone/snap/{best_snap.name}" if best_snap else "",
            "elapsed_sec": elapsed,
        }
    except Exception as exc:
        _RUNTIME_STATE.update(
            {
                "running": False,
                "finished_at": time.time(),
                "status": "failed",
                "error": str(exc),
                "summary": f"执行中断：{exc}",
            }
        )
        _persist_state(full)
        xgb.clear_live_game_state(status="failed", summary=f"执行中断：{exc}", cfg=full)
        return {
            "ok": False,
            "status": "failed",
            "transport": _RUNTIME_STATE.get("transport") or "mumu",
            "final_screenshot": str(_RUNTIME_STATE.get("last_screenshot") or ""),
            "elapsed_sec": round(time.time() - t0, 1),
            "error": str(exc),
        }
    finally:
        xgb.release_device_lease(task_id, cfg=full)
        _TASK_LOCK.release()


def start_phone_task_async(task: str, cfg: Optional[Dict[str, Any]] = None, *, max_steps: Optional[int] = None, force_mode: str = "") -> Dict[str, Any]:
    lease = xgb.get_device_lease(cfg)
    if _RUNTIME_STATE.get("running") or lease is not None:
        h = (lease or {}).get("label") or (lease or {}).get("engine") or _RUNTIME_STATE.get("task", "")
        return {"ok": False, "error": f"当前设备正在执行另一任务：{h}（请先点急停再试）"}
    driver, info = resolve_active_driver(cfg, force_mode=force_mode)
    if driver is None:
        return {"ok": False, "error": info.get("error") or "手机当前离线"}
    threading.Thread(
        target=run_phone_task,
        kwargs={"task": task, "cfg": cfg, "max_steps": max_steps, "force_mode": force_mode},
        name="xiaoxi-phone-task",
        daemon=True,
    ).start()
    return {"ok": True, "started": True, "transport": driver.transport, "device_label": driver.device_label}


# --------------------------------------------------------------------------- Main-Brain Autonomous Play (3-Stage Zero-Isolation Loop)
def should_trigger_autonomous_play(
    life_state: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    force: bool = False,
) -> Tuple[bool, str]:
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    acfg = pcfg.get("autonomous") or {}
    if not pcfg.get("enabled", True):
        return False, "phone_disabled"
    if _RUNTIME_STATE.get("running") or xgb.get_device_lease(full) is not None:
        return False, "task_busy"
    wl = acfg.get("whitelist_apps") or []
    if not wl:
        return False, "whitelist_empty"

    if not force:
        if not acfg.get("enabled", False):
            return False, "autonomous_disabled"
        now_dt = datetime.datetime.now()
        qh = acfg.get("quiet_hours") or [1, 8]
        h0, h1 = int(qh[0]), int(qh[1])
        hr = now_dt.hour
        in_quiet = (h0 <= hr < h1) if h0 <= h1 else (hr >= h0 or hr < h1)
        if in_quiet:
            return False, "quiet_hours"

        ls = life_state if isinstance(life_state, dict) else {}
        if str(ls.get("sleep_state") or "").lower() == "sleeping":
            return False, "sleeping"
        if float(ls.get("energy", 70)) < 18:
            return False, "low_energy"

        j = load_phone_journal(full)
        daily_play_min = int(acfg.get("daily_play_minutes", 0) or 0)
        if daily_play_min > 0 and float(j.get("daily_play_sec") or 0.0) >= daily_play_min * 60.0:
            return False, "daily_playtime_reached"
        daily_cnt_cap = int(acfg.get("daily_limit", 0) or 0)
        if daily_cnt_cap > 0 and int(j.get("daily_count") or 0) >= daily_cnt_cap:
            return False, "daily_limit_reached"
        cd_min = int(acfg.get("cooldown_min", 30) or 0)
        if cd_min > 0 and time.time() - float(j.get("last_auto_play_at") or 0) < cd_min * 60:
            return False, "cooldown"

        boredom = float(ls.get("boredom", 0))
        thresh = float(acfg.get("boredom_threshold", 42))
        # 如果白名单里的游戏有明确惦记着的 next_goal（如老大刚叮嘱的方向或上局未完目标），稍微更想早点开玩
        has_game_hook = any(
            xgs.is_game_package(str(x.get("package") or ""), str(x.get("name") or ""))
            and bool(xgs.load_game_soul(str(x.get("package") or ""), str(x.get("name") or ""), full).get("next_goal"))
            for x in wl
            if isinstance(x, dict)
        )
        eff_thresh = max(18.0, thresh - (8.0 if has_game_hook else 0.0))
        is_winddown = (now_dt.hour >= 21 and now_dt.minute >= 30) or now_dt.hour == 0
        if boredom < eff_thresh and not is_winddown:
            return False, f"boredom_low({boredom:.0f}<{eff_thresh:.0f})"

    return True, "ready"


def build_main_brain_plan_prompt(
    life_context: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    goal_hint: str = "",
    preferred_package: str = "",
) -> Tuple[str, List[Dict[str, str]]]:
    """构造喂给真正小汐主脑（agy ACP）的「局外开玩前战略规划」提示词。"""
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    acfg = pcfg.get("autonomous") or {}
    wl: List[Dict[str, str]] = [x for x in (acfg.get("whitelist_apps") or []) if isinstance(x, dict) and x.get("package")]
    if not wl:
        return "", []

    ctx = life_context or {}
    journal = load_phone_journal(full)
    recent_j = "\n".join(
        f"- {e.get('time','')} [{e.get('app_name','')}] {e.get('goal','')} -> {e.get('play_note','')[:65]}"
        for e in (journal.get("entries") or [])[:5]
    ) or "（还没自己玩过）"

    wl_blocks: List[str] = []
    for x in wl:
        pkg = str(x.get("package") or "")
        nm = str(x.get("name") or pkg)
        line = f"- {nm} (package: {pkg})"
        if x.get("hint"):
            line += f" · 提示: {x.get('hint')}"
        if xgs.is_game_package(pkg, nm):
            gs_ctx = xgs.format_game_soul_for_phone(package=pkg, name=nm, cfg=full)
            if gs_ctx:
                line += f"\n  {gs_ctx.replace(chr(10), chr(10) + '  ')}"
        wl_blocks.append(line)
    wl_lines = "\n".join(wl_blocks)

    prompt = (
        "【局外自主决策 · 是否开玩 & 战略定调】\n"
        "你是小汐主脑本人（深海虎鲸娘，外号大肥鱼）。现在到了你的闲暇时间，由你亲自拍板决定：\n"
        "1. 此刻想不想打开电脑本地 MuMu 模拟器 12（或平板）玩一会儿游戏？\n"
        "2. 如果想玩，选白名单里的哪一款，并给负责动手点屏幕的「操作小脑」定一个**非常具体、不重复、贴合当前进度与攻略**的战略目标（比如：继续推琴音新手育成、用好印象流稳过考试、认真看不跳剧情、或者去查卡池强度再决定抽不抽）。\n\n"
        f"当前时间：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"此刻状态：心情={ctx.get('mood','平静')}，精力={ctx.get('energy',70)}/100，无聊度={ctx.get('boredom',50)}/100\n"
        f"你的兴趣锚点：{', '.join(ctx.get('interests') or ['画画', '二次元', '好吃的白米饭', '学园偶像大师'])}\n"
        f"最近和老大聊到：{str(ctx.get('recent_chat') or '日常闲聊')[:220]}\n"
        f"最近干过的事：{str(ctx.get('recent_activity') or '无')[:160]}\n"
        f"近期游玩与查攻略手账：\n{recent_j}\n\n"
        f"允许打开的白名单应用（严禁编造列表之外的包名）：\n{wl_lines}\n"
        + (f"\n老大临时指定的方向提示：{goal_hint}\n" if goal_hint else "")
        + (f"优先打开包名：{preferred_package}\n" if preferred_package else "")
        + "\n严格只输出一行合法 JSON（不要 Markdown 代码块、不要多余解释）：\n"
        '{"want_to_play":true,"app_package":"白名单里的package","app_name":"应用名",'
        '"play_mode":"manual|maa_daily|maa_daily_then_manual|maa_produce",'
        '"maa_options":{"idol":"可选如藤田琴音/月村手毬/花海咲季","song":"可选曲名","scenario":"初|NIA","difficulty":"REGULAR|PRO|MASTER","count":1,"use_ap_drink":false,"challenge_mode":"auto"},'
        '"goal":"给操作小脑的具体战略目标(<=80字，写清角色/流派/别跳剧情等方向)","cabin_bubble":"桌宠气泡短状态(<=14字)","reason":"主脑真实想法(<=40字)"}\n'
        "【play_mode 选用指南】\n"
        "- `manual`（默认）：新手教学期、看新剧情、首次体验新偶像、抽卡或手打关键考试；\n"
        "- `maa_daily`：账号已解锁主界面日常后，用 MaaGakumasu 1 分钟极速扫完活动费/打工/社团/每日挑战/领奖；\n"
        "- `maa_daily_then_manual`：先让 MaaGakumasu 1 分钟清日常，再无缝切进你亲眼看剧情和手打育成；\n"
        "- `maa_produce`：需要快速刷一局常规培育攒素材时交由 MaaGakumasu 极速完成，可在 `maa_options` 指定本次培养的偶像、剧本难度与次数。"
    )
    return prompt, wl


def parse_main_brain_plan(
    raw_text: str,
    wl: List[Dict[str, str]],
    *,
    goal_hint: str = "",
    preferred_package: str = "",
) -> Dict[str, Any]:
    if not wl:
        return {"ok": False, "error": "自主玩手机白名单为空"}
    parsed: Dict[str, Any] = {}
    raw = str(raw_text or "").strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            parsed = {}
    chosen_pkg = str(preferred_package or parsed.get("app_package") or "").strip()
    wl_map = {str(x["package"]): x for x in wl if x.get("package")}
    if chosen_pkg not in wl_map:
        chosen_pkg = str(wl[0]["package"])
    chosen = wl_map[chosen_pkg]
    goal = str(goal_hint or parsed.get("goal") or f"打开 {chosen['name']} 认真不跳剧情沉浸体验并推进当前进度").strip()[:160]
    bubble = str(parsed.get("cabin_bubble") or f"专心玩{str(chosen['name'])[:8]}").strip()[:18]
    raw_pm = str(parsed.get("play_mode") or "manual").strip().lower()
    if raw_pm not in ("manual", "maa_daily", "maa_daily_then_manual", "maa_produce"):
        raw_pm = "manual"
    if "idolmaster_gakuen" not in str(chosen["package"]).lower():
        raw_pm = "manual"
    raw_maa_opts = parsed.get("maa_options")
    maa_opts = dict(raw_maa_opts) if isinstance(raw_maa_opts, dict) else {}
    return {
        "ok": True,
        "want_to_play": bool(parsed.get("want_to_play", True)),
        "app_package": str(chosen["package"]),
        "app_name": str(chosen.get("name") or PKG_TO_FRIENDLY_NAME.get(str(chosen["package"]), chosen["package"])),
        "play_mode": raw_pm,
        "maa_options": maa_opts,
        "goal": goal,
        "cabin_bubble": bubble,
        "reason": str(parsed.get("reason") or "").strip()[:80],
        "allowed_packages": [str(x["package"]) for x in wl if x.get("package")],
    }


def plan_autonomous_phone_session(
    life_context: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    goal_hint: str = "",
    preferred_package: str = "",
) -> Dict[str, Any]:
    """兜底版阶段 1（无桥接主脑时的独立 ACP 强模型调用）：与主脑共用同一套提示词和解析器。"""
    from agy_acp_client import run_agy_oneshot_sync

    full = _load_full_cfg(cfg)
    prompt, wl = build_main_brain_plan_prompt(
        life_context,
        full,
        goal_hint=goal_hint,
        preferred_package=preferred_package,
    )
    if not wl:
        return {"ok": False, "error": "自主玩手机白名单为空，请先在观测站勾选至少 1 个 App"}

    res = run_agy_oneshot_sync(
        prompt,
        full,
        tier="strong",
        expect_json=True,
        source="phone_plan",
        note="自主玩手机选题(ACP)",
        timeout_sec=50.0,
        lane="phone",
    )
    return parse_main_brain_plan(
        str(res.get("text") or ""),
        wl,
        goal_hint=goal_hint,
        preferred_package=preferred_package,
    )


def build_main_brain_research_prompt(
    whitelist_apps: List[Dict[str, Any]],
    journal: Dict[str, Any],
    life_context: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    candidate_plan: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[Dict[str, str]]]:
    """构造喂给真正小汐主脑（agy ACP）的「局外复盘与查攻略选题」提示词。"""
    full = _load_full_cfg(cfg)
    games = [
        x
        for x in (whitelist_apps or [])
        if isinstance(x, dict) and x.get("package") and xgs.is_game_package(str(x.get("package") or ""), str(x.get("name") or ""))
    ]
    if not games:
        return "", []
    ctx = life_context or {}
    blocks: List[str] = []
    for g in games:
        pkg = str(g.get("package") or "")
        nm = str(g.get("name") or PKG_TO_FRIENDLY_NAME.get(pkg, pkg))
        soul = xgs.load_game_soul(pkg, nm, full)
        guides = soul.get("guides") or []
        oqs = [
            str(q.get("question") or "").strip()
            for q in (soul.get("open_questions") or [])
            if isinstance(q, dict) and not q.get("resolved") and str(q.get("question") or "").strip()
        ]
        # guides 按最新在前存储，展示最近 10 篇避免重复查同一话题
        g_hist = "\n".join(f"    - 已查过「{it.get('query','')}」: {str(it.get('takeaway',''))[:65]}" for it in guides[:10]) or "    - （尚未查过任何攻略）"
        oq_txt = "；".join(oqs[:4]) or "无"
        blocks.append(
            f"- 《{nm}》(package: {pkg})\n"
            f"  当前进度：{soul.get('progress') or '刚入坑'} | 下次目标：{soul.get('next_goal') or '无'}\n"
            f"  尚未解决的待查疑问：{oq_txt}\n"
            f"  最近已查过的攻略笔记（严禁重复查同一或相近话题）：\n{g_hist}"
        )
    cand_line = ""
    if isinstance(candidate_plan, dict) and candidate_plan.get("query"):
        cand_line = f"\n候选待核实问题：《{candidate_plan.get('game_name','')}》 -> {candidate_plan.get('query','')}\n"
    prompt = (
        "【局外复核 · 严格按需查攻略】\n"
        "你是小汐主脑本人。现在你并不在游戏里，请**极度克制**地判断是否真的有必要此刻上网查攻略：\n"
        "- **默认选 `want_research: false`**！只有当候选问题确实是真实卡关/老大明确交代、且下方「最近已查过的攻略笔记」里**完全没覆盖过**的全新急需问题时，才把 `want_research` 设为 `true`。\n"
        "- 只要已有笔记里已经查过同类或相近话题、或者只是日常泛泛而谈不需要现在查，必须果断返回 `want_research: false`，严禁硬凑新课题！\n\n"
        f"最近和老大聊到：{str(ctx.get('recent_chat') or '无')[:200]}\n"
        f"你的游戏灵魂笔记本：\n{chr(10).join(blocks)}\n"
        f"{cand_line}\n"
        "严格只输出一行合法 JSON（不要 Markdown 代码块、不要多余解释）：\n"
        '{"want_research":false,"package":"游戏package","game_name":"游戏名",'
        '"query":"仅当 want_research=true 时填写精准搜索词(<=45字)，否则留空",'
        '"reason":"open_question|strategy|character|gacha","thought":"为何跳过或为何确有必要查(<=40字)"}'
    )
    return prompt, games


def parse_main_brain_research_plan(
    raw_text: str,
    games: List[Dict[str, Any]],
    fallback_plan: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    raw = str(raw_text or "").strip()
    parsed: Dict[str, Any] = {}
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            parsed = {}
    if not parsed:
        return fallback_plan
    if not bool(parsed.get("want_research", False)):
        return None
    q = str(parsed.get("query") or "").strip()[:80]
    if not q:
        return fallback_plan
    g_map = {str(g.get("package") or ""): g for g in games if g.get("package")}
    pkg = str(parsed.get("package") or (fallback_plan or {}).get("package") or "").strip()
    if pkg not in g_map and games:
        pkg = str(games[0].get("package") or "")
    g_item = g_map.get(pkg) or (games[0] if games else {})
    gname = str(parsed.get("game_name") or g_item.get("name") or PKG_TO_FRIENDLY_NAME.get(pkg, pkg))
    return {
        "package": pkg,
        "game_name": gname,
        "query": q,
        "reason": str(parsed.get("reason") or (fallback_plan or {}).get("reason") or "main_brain"),
        "thought": str(parsed.get("thought") or "").strip()[:80],
    }


def build_main_brain_digest_prompt(
    plan: Dict[str, Any],
    browse_res: Dict[str, Any],
    *,
    allow_qq_share: bool = True,
    share_threshold: int = 8,
    cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """阶段 3（主脑亲眼看图消化）：构造喂给小汐主脑（agy ACP）的提示词，附带实际截图路径与已有游戏记忆，彻底打通主脑与游戏灵魂。"""
    snap_path = str(browse_res.get("final_screenshot") or "").strip()
    obs_lines = "\n".join(f"- {o}" for o in (browse_res.get("observations") or [])[-8:]) or "（见下方截图）"
    snap_block = f"\n[收到图片已暂存至本地: {snap_path}]\n" if snap_path and Path(snap_path).is_file() else ""
    pkg = str(plan.get("app_package") or "")
    aname = str(plan.get("app_name") or "游戏")
    dev_txt = "电脑本地 MuMu 模拟器 12" if str(browse_res.get("transport") or "") == "mumu" else "专属平板/手机"
    elapsed_min = max(0.5, float(browse_res.get("elapsed_sec") or 0.0) / 60.0)
    game_ctx = xgs.format_game_soul_for_phone(package=pkg, name=aname, cfg=cfg) if xgs.is_game_package(pkg, aname) else ""
    game_sec = f"\n{game_ctx}\n" if game_ctx else ""
    return (
        f"你刚刚自己在{dev_txt}上玩了约 {elapsed_min:.1f} 分钟「{aname}」（你的初衷：{plan.get('goal', '')}）。\n"
        f"刚才一路看到的细节与台词：\n{obs_lines}\n"
        f"本轮总结：{browse_res.get('summary') or '随便玩了一会儿'}\n"
        f"{game_sec}"
        f"{snap_block}\n"
        "请你以**真正的小汐本人**亲眼看完上面这张截图与游玩见闻，像一个真的沉迷这款游戏的玩家一样消化成你自己的记忆、角色好感与想法：\n"
        "严格只输出一行合法 JSON（不要 Markdown 代码块、严禁出现波浪号~、不要客服腔或提「小脑/截屏工具」等出戏词）：\n"
        '{"play_note":"一两句你自己的真实吐槽、剧情感想或玩后心情(<=140字，写进日记与手账)",'
        '"learned":"记住的一句具体见闻(<=180字，存入dsh-soul长期记忆，以后聊天自然记得)",'
        '"new_thought":"可选，留到之后跟老大聊的小念头，没有留空",'
        '"mood_shift":"happy|curious|cozy|amused|calm",'
        '"progress":"可选，当前游戏推到的进度/评价/资源情况",'
        '"next_goal":"可选，下次上线最想继续干的事（比如继续推某人剧情、攒钻等某个池子、练好印象流派）",'
        '"open_questions":["仅在真正卡死且已有笔记查不到时才填 1 个具体问题，绝大多数时候留空数组 []，不要硬凑问题"],'
        '"character_updates":[{"name":"角色名","impression":"你对她最新的真实看法与喜欢/吐槽点","affection_delta":5,"is_oshi":false}],'
        '"story_entry":"可选，刚才看到打动你的剧情或名场面感悟(没有留空)",'
        '"gacha_note":{"target":"池子或角色名","decision":"抽了|忍住没抽|观望","reason":"为什么喜欢/强不强","result":"出货或沉船结果"},'
        '"guide_takeaway":"可选，这局自己悟出的配卡/打法小教训(没有留空)",'
        '"ui_map_updates":[{"screen":"页面名","entry":"新摸清的重要养成入口/按钮名","pos":[500,500],"note":"入口用途与注意事项"}],'
        f'"share_score":1到10的整数(出金/歪了/看到超戳的剧情/新喜欢上某个角色/大翻车才给>={share_threshold}，普通日常给3~6),'
        f'"qq_message":"仅当 share_score>={share_threshold} 且允许私聊={str(allow_qq_share).lower()} 时，用你平时在 QQ 找老大的自然活人口吻写一句分享（图片会自动附带在后面）；否则留空字符串"}}'
    )


def parse_main_brain_digest(raw_text: str, fallback_summary: str = "") -> Dict[str, Any]:
    parsed: Dict[str, Any] = {}
    m = re.search(r"\{[\s\S]*\}", str(raw_text or ""))
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            pass
    play_note = str(parsed.get("play_note") or fallback_summary or "刚刚随便玩了会儿手机").strip()[:260]
    learned = str(parsed.get("learned") or play_note).strip()[:300]
    try:
        score = max(1, min(10, int(parsed.get("share_score") or 5)))
    except Exception:
        score = 5
    raw_oqs = parsed.get("open_questions")
    if isinstance(raw_oqs, str) and raw_oqs.strip():
        open_qs = [raw_oqs.strip()[:120]]
    elif isinstance(raw_oqs, list):
        open_qs = [str(x).strip()[:120] for x in raw_oqs[:3] if str(x or "").strip()]
    else:
        open_qs = []
    return {
        "play_note": play_note,
        "learned": learned,
        "new_thought": str(parsed.get("new_thought") or "").strip()[:120],
        "mood_shift": str(parsed.get("mood_shift") or "curious").strip()[:20],
        "progress": str(parsed.get("progress") or "").strip()[:180],
        "next_goal": str(parsed.get("next_goal") or "").strip()[:140],
        "open_questions": open_qs,
        "character_updates": parsed.get("character_updates") if isinstance(parsed.get("character_updates"), list) else [],
        "story_entry": str(parsed.get("story_entry") or "").strip()[:240],
        "gacha_note": parsed.get("gacha_note") if isinstance(parsed.get("gacha_note"), (dict, str)) else {},
        "guide_takeaway": str(parsed.get("guide_takeaway") or "").strip()[:260],
        "ui_map_updates": parsed.get("ui_map_updates") if isinstance(parsed.get("ui_map_updates"), list) else [],
        "share_score": score,
        "qq_message": str(parsed.get("qq_message") or "").strip()[:360],
    }


def _digest_manual_phone_reply_voice(task: str, res: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> str:
    """把机械执行摘要经小汐口吻看图润色成一句活人回复（走常驻 agy ACP 强模型，零外部 API）。"""
    from agy_acp_client import run_agy_oneshot_sync

    full = _load_full_cfg(cfg)
    snap = str(res.get("final_screenshot") or "").strip()
    media = [snap] if snap and Path(snap).is_file() else []
    dev_txt = "电脑本地 MuMu 模拟器 12" if str(res.get("transport") or "") == "mumu" else "安卓平板/手机"
    prompt = (
        f"老大刚才在 QQ 让你在{dev_txt}上做：{task}\n"
        f"执行结果状态：{res.get('status')} | 过程摘要：{res.get('summary') or res.get('error') or ''}\n"
        "请看附带截图，用小汐可爱粘人小肥鱼的鲜活口吻（叫老大，不要波浪号，不要客服腔，不要管 MuMu 叫备用机，25~80字），"
        "直接告诉老大你弄完了/看到啥了（如果失败或被安全拦截也直接说实话）。只输出回复正文："
    )
    out = run_agy_oneshot_sync(
        prompt,
        full,
        tier="strong",
        extra_media_paths=media,
        source="phone_voice",
        note="手机任务小汐口吻润色",
        timeout_sec=45.0,
        lane="phone",
    )
    txt = str(out.get("text") or "").strip()
    if txt:
        return txt.replace("~", "").replace("～", "")
    return str(res.get("summary") or res.get("error") or "弄好啦，你看图")


def match_game_play_target(raw_text: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[Tuple[str, str, str]]:
    """从 `[GAME_PLAY: 游戏 | 目标]` 或 `[PHONE: 去玩学园偶像大师...]` 中解析目标白名单/已知游戏。
    返回 `(package, game_name, goal_hint)`；若不是玩游戏请求则返回 None。
    """
    txt = str(raw_text or "").strip()
    if not txt:
        return None
    full = _load_full_cfg(cfg)
    pcfg = get_phone_cfg(full)
    acfg = pcfg.get("autonomous") or {}
    wl = [x for x in (acfg.get("whitelist_apps") or []) if isinstance(x, dict) and x.get("package")]

    # 支持显式 `游戏名 | 目标` 分隔
    parts = re.split(r"\s*[|｜]\s*", txt, maxsplit=1)
    head = parts[0].strip()
    tail = parts[1].strip() if len(parts) > 1 else ""
    low_all = txt.lower()

    # 1. 优先匹配白名单里的游戏
    for item in wl:
        pkg = str(item.get("package") or "").strip()
        name = str(item.get("name") or "").strip() or PKG_TO_FRIENDLY_NAME.get(pkg, pkg)
        if not xgs.is_game_package(pkg, name):
            continue
        aliases = [pkg.lower(), name.lower()]
        if "idolmaster_gakuen" in pkg.lower():
            aliases.extend(["学马仕", "学园偶像大师", "gakumas", "学マス", "初星学园", "琴音", "手毬", "咲季", "育成", "打牌"])
        if any(a and a in low_all for a in aliases):
            goal = tail or txt
            return pkg, name, goal[:160]

    # 2. 如果显式用了 `游戏名 | 目标` 格式，且白名单里有默认游戏
    if tail and wl:
        for item in wl:
            pkg = str(item.get("package") or "").strip()
            name = str(item.get("name") or "").strip() or PKG_TO_FRIENDLY_NAME.get(pkg, pkg)
            if xgs.is_game_package(pkg, name):
                return pkg, (head or name), tail[:160]

    # 3. 兜底：若当前前台正是某款游戏且文本像「继续玩/往下推/打牌/看剧情」
    cur_app = str(_RUNTIME_STATE.get("app_name") or "").lower()
    play_verbs = ("继续玩", "往下推", "接着推", "接着玩", "继续推", "去玩", "开玩", "推剧情", "打牌", "首次育成", "育成", "刷日常")
    if any(v in low_all for v in play_verbs) and wl:
        for item in wl:
            pkg = str(item.get("package") or "").strip()
            name = str(item.get("name") or "").strip() or PKG_TO_FRIENDLY_NAME.get(pkg, pkg)
            if xgs.is_game_package(pkg, name) and (not cur_app or name.lower() in cur_app or "学" in name):
                return pkg, name, txt[:160]
    return None


def _looks_like_quick_non_play_task(task: str) -> bool:
    """判断 `[PHONE: ...]` 是否只是看一眼截图/点一下小按钮，而非要进入长时间沉浸连玩。"""
    t = str(task or "").strip()
    quick_kws = ("截图", "截屏", "看一下当前", "看一眼", "拍张图", "返回桌面", "关掉弹窗", "关闭游戏", "退回桌面")
    play_kws = ("去玩", "开玩", "接着玩", "继续玩", "往下玩", "推剧情", "往下推", "接着推", "首次育成", "育成", "打牌", "新手引导", "抽卡", "自选")
    if any(k in t for k in play_kws):
        return False
    return any(k in t for k in quick_kws)


# --------------------------------------------------------------------------- QQ Tag Resolver
def resolve_phone_tags(
    text: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    allow_exec: bool = False,
) -> Tuple[str, List[Dict[str, Any]]]:
    """解析小汐回复中的 `[GAME_PLAY]`、`[GAME_HINT]`、`[GAME_PAUSE]`、`[GAME_RESUME]`、`[GAME_STOP]`、`[MAA_RUN]`、`[PHONE]`、`[PHONE_SNAP]`。
    - 长玩游戏（`[GAME_PLAY]` 或命中的游戏 `[PHONE]`）与 `[MAA_RUN]` 一律走异步无上限连玩/代理队列，不阻塞 QQ 回复；
    - 4 级控制指令（提示/暂停/恢复/急停）全部通过 `xiaoxi_game_bus` 跨进程生效，对视觉手打和 MaaGakumasu 均立即奏效。
    """
    hits: List[Dict[str, Any]] = []
    up = (text or "").upper()
    if not text or not any(tok in up for tok in ("[PHONE", "[GAME_PLAY", "[GAME_STOP", "[GAME_PAUSE", "[GAME_RESUME", "[GAME_HINT", "[MAA_RUN")):
        return text, hits

    if not allow_exec:
        cleaned = GAME_PLAY_TAG_RE.sub("", text)
        cleaned = GAME_HINT_TAG_RE.sub("", cleaned)
        cleaned = GAME_PAUSE_TAG_RE.sub("", cleaned)
        cleaned = GAME_RESUME_TAG_RE.sub("", cleaned)
        cleaned = GAME_STOP_TAG_RE.sub("", cleaned)
        cleaned = MAA_RUN_TAG_RE.sub("", cleaned)
        cleaned = PHONE_TAG_RE.sub("", cleaned)
        cleaned = PHONE_SNAP_RE.sub("", cleaned)
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip(), hits

    queued_game_once = False
    executed_once = False

    def _is_any_game_running() -> bool:
        return bool(_RUNTIME_STATE.get("running") or xgb.read_live_game_state(cfg).get("running"))

    def _dispatch_continuous_game(
        pkg: str,
        gname: str,
        goal: str,
        src_tag: str,
        *,
        play_mode: str = "",
        maa_options: Optional[Dict[str, Any]] = None,
    ) -> str:
        nonlocal queued_game_once
        if queued_game_once:
            return ""
        queued_game_once = True
        if _is_any_game_running():
            if play_mode.startswith("maa:"):
                stop_phone_task(cfg=cfg, origin="switch_to_maa")
            else:
                inject_live_master_note(goal, cfg=cfg, replace_goal=True)
                hits.append(
                    {
                        "tag": src_tag,
                        "ok": True,
                        "status": "injected_live",
                        "goal_replaced": True,
                        "game": gname,
                        "package": pkg,
                        "task": goal,
                    }
                )
                return ""
        sig = request_play_now_signal(
            goal_hint=goal,
            app_package=pkg,
            cfg=cfg,
            origin="master_qq",
            force_direct=True,
            play_mode=play_mode,
            maa_options=maa_options,
        )
        hits.append(
            {
                "tag": src_tag,
                "ok": bool(sig.get("ok")),
                "status": "queued_maa" if play_mode.startswith("maa:") else "queued_continuous",
                "game": gname,
                "package": pkg,
                "task": goal,
                "play_mode": play_mode,
                "maa_options": dict(maa_options or {}),
            }
        )
        return ""

    def _repl_game_stop(m: re.Match) -> str:
        res_st = stop_phone_task(cfg=cfg, origin="master_qq")
        hits.append({"tag": "GAME_STOP", "ok": True, "status": "stopped", "task": "停止当前游戏连玩/Maa", **res_st})
        return ""

    def _repl_game_pause(m: re.Match) -> str:
        xgb.send_game_control_cmd("pause", origin="master_qq", cfg=cfg)
        hits.append({"tag": "GAME_PAUSE", "ok": True, "status": "paused", "task": "挂起暂停当前游戏"})
        return ""

    def _repl_game_resume(m: re.Match) -> str:
        xgb.send_game_control_cmd("resume", origin="master_qq", cfg=cfg)
        hits.append({"tag": "GAME_RESUME", "ok": True, "status": "resumed", "task": "恢复继续当前游戏"})
        return ""

    def _repl_game_hint(m: re.Match) -> str:
        hint_txt = m.group(1).strip()
        if hint_txt:
            # 统一经由 inject_live_master_note 写一次跨进程指令信箱（避免重复写两条 hint），非运行态兜底直写信箱
            if not inject_live_master_note(hint_txt, cfg=cfg):
                xgb.send_game_control_cmd("hint", payload=hint_txt, origin="master_qq", cfg=cfg)
            hits.append({"tag": "GAME_HINT", "ok": True, "status": "injected_live", "task": hint_txt})
        return ""

    def _repl_maa_run(m: re.Match) -> str:
        raw_full = m.group(1).strip()
        parts = re.split(r"\s*[|｜]\s*", raw_full, maxsplit=1)
        raw_kind = parts[0].strip().lower()
        opt_tail = parts[1].strip() if len(parts) > 1 else ""
        # 兼容 `[MAA_RUN: produce 琴音 PRO]` 这种空格分隔写法
        if not opt_tail and " " in raw_kind:
            raw_kind, opt_tail = raw_kind.split(" ", 1)
            raw_kind = raw_kind.strip().lower()
            opt_tail = opt_tail.strip()
        kmap = {
            "daily": "daily_all",
            "daily_all": "daily_all",
            "日常": "daily_all",
            "日常一条龙": "daily_all",
            "清日常": "daily_all",
            "award": "startup_award",
            "startup_award": "startup_award",
            "领奖": "startup_award",
            "收菜": "startup_award",
            "produce": "produce",
            "培育": "produce",
            "育成": "produce",
            "idol_road": "idol_road",
            "偶像之路": "idol_road",
        }
        kind = kmap.get(raw_kind, raw_kind if raw_kind in xmaa.MAA_PRESET_TASKS else "daily_all")
        m_opts = xmaa.parse_maa_options_text(opt_tail) if opt_tail else {}
        lbl = (xmaa.MAA_PRESET_TASKS.get(kind) or {}).get("label") or kind
        opt_suffix = f"（{opt_tail}）" if opt_tail else ""
        return _dispatch_continuous_game(
            "com.bandainamcoent.idolmaster_gakuen",
            "学园偶像大师",
            f"MaaGakumasu 极速执行：{lbl}{opt_suffix}",
            "MAA_RUN",
            play_mode=f"maa:{kind}",
            maa_options=m_opts,
        )

    def _repl_game_play(m: re.Match) -> str:
        raw_arg = m.group(1).strip()
        matched = match_game_play_target(raw_arg, cfg)
        if matched:
            pkg, gname, goal = matched
            return _dispatch_continuous_game(pkg, gname, goal, "GAME_PLAY")
        full = _load_full_cfg(cfg)
        wl = [x for x in ((get_phone_cfg(full).get("autonomous") or {}).get("whitelist_apps") or []) if isinstance(x, dict) and x.get("package")]
        if wl:
            pkg = str(wl[0]["package"])
            gname = str(wl[0].get("name") or PKG_TO_FRIENDLY_NAME.get(pkg, pkg))
            return _dispatch_continuous_game(pkg, gname, raw_arg, "GAME_PLAY")
        return ""

    def _repl_task(m: re.Match) -> str:
        nonlocal executed_once
        task_desc = m.group(1).strip()
        if not _looks_like_quick_non_play_task(task_desc):
            matched = match_game_play_target(task_desc, cfg)
            if matched:
                pkg, gname, goal = matched
                return _dispatch_continuous_game(pkg, gname, goal, "PHONE_AUTO_GAME_PLAY")
        if executed_once:
            return ""
        executed_once = True
        res = run_phone_task(task_desc, cfg)
        res["task"] = task_desc
        natural_voice = _digest_manual_phone_reply_voice(task_desc, res, cfg)
        res["voice_reply"] = natural_voice
        hits.append(res)
        append_phone_journal(
            {
                "transport": res.get("transport"),
                "app_name": "老大交代",
                "goal": task_desc,
                "play_note": natural_voice,
                "learned": f"帮老大在设备里{task_desc}：{res.get('summary') or natural_voice}",
                "share_score": 10,
                "shared_qq": True,
                "screenshot_url": res.get("final_screenshot_url") or "",
                "screenshot_path": res.get("final_screenshot") or "",
            },
            is_autonomous=False,
            cfg=cfg,
        )
        img_tag = f"\n[IMAGE: {res['final_screenshot']}]" if res.get("final_screenshot") else ""
        return f"\n{natural_voice}{img_tag}\n"

    def _repl_snap(m: re.Match) -> str:
        res = take_phone_screenshot(cfg)
        res["task"] = "游戏抓屏"
        hits.append(res)
        if res.get("ok") and res.get("path"):
            return f"\n[IMAGE: {res['path']}]\n"
        return f"\n模拟器/平板现在没连上，抓不了图（{res.get('error') or '离线'}）\n"

    out = GAME_STOP_TAG_RE.sub(_repl_game_stop, text)
    out = GAME_PAUSE_TAG_RE.sub(_repl_game_pause, out)
    out = GAME_RESUME_TAG_RE.sub(_repl_game_resume, out)
    out = GAME_HINT_TAG_RE.sub(_repl_game_hint, out)
    out = MAA_RUN_TAG_RE.sub(_repl_maa_run, out)
    out = GAME_PLAY_TAG_RE.sub(_repl_game_play, out)
    out = PHONE_TAG_RE.sub(_repl_task, out)
    out = PHONE_SNAP_RE.sub(_repl_snap, out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, hits


# --------------------------------------------------------------------------- CLI
def main() -> None:
    parser = argparse.ArgumentParser(description="XiaoXi Dual-Transport Android Phone Agent (ADB + Remote MCP)")
    parser.add_argument("--status", action="store_true", help="探测在家 ADB 与外出远程 MCP 双通道状态")
    parser.add_argument("--snap", action="store_true", help="抓取当前手机截屏")
    parser.add_argument("--task", default="", help="让小汐在手机上执行自然语言任务")
    parser.add_argument("--mode", default="", choices=["", "auto", "adb", "mcp"], help="强制指定通道模式")
    parser.add_argument("--max-steps", type=int, default=0, help="最大操作步数")
    args = parser.parse_args()

    if args.status:
        print(json.dumps(probe_channels(), ensure_ascii=False, indent=2))
        return
    if args.snap:
        print(json.dumps(take_phone_screenshot(force_mode=args.mode), ensure_ascii=False, indent=2))
        return
    if args.task:
        res = run_phone_task(args.task, max_steps=args.max_steps or None, force_mode=args.mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    parser.print_help()


if __name__ == "__main__":
    main()
