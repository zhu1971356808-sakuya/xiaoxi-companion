#!/usr/bin/env python3
"""小汐本地 MuMu 模拟器 12 极速后台操控引擎（15ms 共享内存抓屏 + 真后台零抢鼠触控 + 本地 RapidOCR 标框 + 0 Token 反射层）。

核心提速设计（相对 ADB 方案提速 5~15 倍）：
1. 共享内存抓屏 (`external_renderer_ipc.dll` -> `nemu_capture_display`)：
   直接从 MuMu 12 显存共享缓冲区读帧，单帧仅 ~15ms（传统 `adb screencap` 需 680ms+），且支持最小化/遮挡真后台抓屏。
2. 真后台触控 (`nemu_input_event_touch_down/up`)：
   不抢电脑前台鼠标键盘焦点，延迟 < 5ms；自动兼容本地 MuMu ADB (`127.0.0.1:16384`) 回退。
3. 本地 RapidOCR Set-of-Mark（~50ms）：
   在本地直接识别 Unity 游戏画面里的所有日/中/英文字按钮与精确坐标框，自动生成可点击编号 `[1] [2] [3]` 并在发给视觉模型的缩略图上画框标注，彻底消除 Unity 无控件树和点偏问题。
4. 0-Token 本地反射层（可选）：
   对纯机械过场/领奖/非敏感确认画面（绝不碰抽卡确认与氪金字样），直接毫秒级本地点击，不消耗云端 LLM 往返时间。
5. 快慢双脑自动切档：
   普通导航/菜单自动用无思考极速视觉（~0.6s），遇到打牌策略/剧情对话/抽卡/角色选择自动切回深度思考。
"""
from __future__ import annotations

import ctypes
import datetime
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

log = logging.getLogger("xiaoxi-mumu-fast")

# MuMu 12 常见安装路径（兼容新版 MuMu 12 v5 `Netease\MuMu` 与旧版 `MuMuPlayer-12.0`）
MUMU_SEARCH_ROOTS: Tuple[str, ...] = (
    r"C:\Program Files\Netease\MuMu",
    r"D:\Program Files\Netease\MuMu",
    r"D:\Program Files\Netease\MuMuPlayer-12.0",
    r"D:\Program Files\Netease\MuMuPlayerGlobal-12.0",
    r"D:\Program Files\Netease\MuMu Player 12",
    r"D:\MuMuPlayer-12.0",
    r"D:\Netease\MuMuPlayer-12.0",
    r"C:\Program Files\Netease\MuMuPlayer-12.0",
    r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0",
    r"C:\Program Files\Netease\MuMu Player 12",
    r"E:\Program Files\Netease\MuMu",
    r"E:\Program Files\Netease\MuMuPlayer-12.0",
)

# 绝对不可由 0-Token 反射层自动点的危险/重要决策关键词（一律交给大模型慎重决策）
REFLEX_FORBIDDEN_KEYWORDS: Tuple[str, ...] = (
    "課金",
    "購入",
    "ジュエル",
    "有償",
    "支払",
    "決済",
    "充值",
    "付款",
    "支付",
    "ガシャ",
    "ガチャ",
    "10回",
    "1回引く",
    "抽卡",
    "招募",
    "自选",
    "获取确认",
    "获得确认",
    "獲得確認",
    "一旦获得",
    "一旦獲得",
    "兑换",
    "交換",
    "消耗宝石",
    "消耗钻",
    "SSR",
    "削除",
    "解除",
    "退会",
    "データ連携",
    "引き継ぎ",
    "アンインストール",
    "卸载",
    "重置",
)

# 剧情对话 HUD 关键词：只要屏幕出现任意一个，绝不触发 0-Token 反射，确保小汐主脑亲自看每一句剧情
REFLEX_STORY_HUD_KEYWORDS: Tuple[str, ...] = (
    "SKIP",
    "スキップ",
    "オート",
    "AUTO",
    "ログ",
    "LOG",
    "早送り",
    "快进",
    "自动播放",
    "回顾",
    "履歴",
)

# 纯加载界面关键词（画面只有加载提示时本地直接 0-Token 等待，不白白叫醒主脑等 10 秒）
REFLEX_LOADING_KEYWORDS: Tuple[str, ...] = (
    "NOW LOADING",
    "LOADING",
    "通信中",
    "読み込み中",
    "加载中",
    "数据加载",
    "接続中",
)

# 安全且确定性的纯机械过场/一键领奖文字（只有在不命中禁用词且非剧情/打牌时才触发 0-Token 秒点）
REFLEX_SAFE_BUTTONS: Tuple[str, ...] = (
    "TAP TO START",
    "TOUCH TO START",
    "タップしてスタート",
    "すべて受け取る",
    "一括受取",
    "全部领取",
    "一键领取",
)

# 纯非剧情奖励领取完成弹窗提示词 + 对应确认/关闭按钮
REFLEX_REWARD_POPUP_HINTS: Tuple[str, ...] = (
    "獲得しました",
    "報酬を獲得",
    "アイテムを獲得",
    "已获得",
    "获得奖励",
    "领取成功",
    "ログインボーナス",
    "登录奖励",
)
REFLEX_POPUP_CLOSE_EXACT: Tuple[str, ...] = ("OK", "閉じる", "关闭", "确认", "確認")

# 触发「深度思考」的高价值灵魂画面关键词（打牌 / 育成 / 抽卡 / 选偶像 / 剧情）
DEEP_THINK_SCREEN_HINTS: Tuple[str, ...] = (
    "ガシャ",
    "ガチャ",
    "抽卡",
    "卡池",
    "プロデュース",
    "育成",
    "培育",
    "好印象",
    "干劲",
    "やる気",
    "好調",
    "好调",
    "集中",
    "体力",
    "残りターン",
    "剩余回合",
    "中間試験",
    "期中考试",
    "最終試験",
    "期末考试",
    "オーディション",
    "スキルカード",
    "技能卡",
    "ドリンク",
    "サポートカード",
    "支援卡",
    "レッスン",
    "课程",
    "相談",
    "おでかけ",
    "授業",
    "アイドル選択",
    "偶像选择",
    "亲密度",
    "歌唱力",
    "表现力",
    "コミュ",
    "エピソード",
    "第1话",
    "咲季",
    "手毬",
    "ことね",
    "琴音",
    "麻央",
    "リーリヤ",
    "莉莉娅",
    "千奈",
    "清夏",
    "広",
    "佑芽",
    "美鈴",
    "星南",
)

_OCR_LOCK = threading.Lock()
_OCR_ENGINE: Any = None
_OCR_CACHE_SIG: Optional[bytes] = None
_OCR_CACHE_SHAPE: Tuple[int, int] = (0, 0)
_OCR_CACHE_BOXES: List[Dict[str, Any]] = []
_OCR_CACHE_TS: float = 0.0


def _get_ocr_engine() -> Any:
    global _OCR_ENGINE
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    with _OCR_LOCK:
        if _OCR_ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR

            # 限制 ONNXRuntime 线程数为 2/1，根治全核打满导致的 Python 高 CPU 占用
            _OCR_ENGINE = RapidOCR(use_cls=False, intra_op_num_threads=2, inter_op_num_threads=1)
    return _OCR_ENGINE


def _ocr_frame_sig(bgr: np.ndarray) -> bytes:
    """超轻量 16x16 灰度量化指纹（<0.3ms），画面未变时直接复用上一帧 OCR，0ms 0% CPU。"""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    small = cv2.resize(gray, (16, 16), interpolation=cv2.INTER_AREA)
    return (small >> 4).tobytes()


# --------------------------------------------------------------------------- MuMu 12 安装与实例自动探测
def _find_ipc_dll_in_root(root: Path) -> Optional[Path]:
    candidates = [
        root / "nx_main" / "sdk" / "external_renderer_ipc.dll",
        root / "nx_device" / "12.0" / "shell" / "sdk" / "external_renderer_ipc.dll",
        root / "nx_device" / "15.0" / "shell" / "sdk" / "external_renderer_ipc.dll",
        root / "shell" / "sdk" / "external_renderer_ipc.dll",
    ]
    for p in candidates:
        if p.is_file():
            return p
    # 兜底通配一层 nx_device
    nx = root / "nx_device"
    if nx.is_dir():
        for p in nx.glob("*/shell/sdk/external_renderer_ipc.dll"):
            if p.is_file():
                return p
    return None


def _find_mumu_manager_in_root(root: Path) -> Optional[Path]:
    for rel in (
        Path("shell") / "MuMuManager.exe",
        Path("nx_main") / "MuMuManager.exe",
        Path("MuMuManager.exe"),
    ):
        p = root / rel
        if p.is_file():
            return p
    return None


def _find_mumu_adb_in_root(root: Path) -> Optional[Path]:
    for rel in (
        Path("shell") / "adb.exe",
        Path("nx_main") / "adb.exe",
        Path("vmonitor") / "bin" / "adb_server.exe",
    ):
        p = root / rel
        if p.is_file():
            return p
    return None


def find_mumu_installation(configured_path: str = "") -> Dict[str, Any]:
    """自动发现本机安装的 MuMu 模拟器 12 根目录、MuMuManager、IPC DLL 与 ADB。"""
    roots: List[Path] = []
    if configured_path and Path(configured_path).exists():
        roots.append(Path(configured_path))
    for s in MUMU_SEARCH_ROOTS:
        p = Path(s)
        if p.exists() and p not in roots:
            roots.append(p)
    # 读 Windows 注册表补充自定义安装目录
    if os.name == "nt":
        try:
            import winreg

            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for sub in (
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayerGlobal-12.0",
                    r"SOFTWARE\Netease\MuMuPlayer-12.0",
                ):
                    try:
                        with winreg.OpenKey(hive, sub) as k:
                            for vn in ("InstallLocation", "UninstallString", "DisplayIcon"):
                                try:
                                    val, _ = winreg.QueryValueEx(k, vn)
                                    val = str(val or "").strip().strip('"')
                                    if not val:
                                        continue
                                    cand = Path(val)
                                    if cand.is_file():
                                        cand = cand.parent
                                    if cand.name.lower() in ("shell", "nx_main"):
                                        cand = cand.parent
                                    if cand.is_dir() and cand not in roots:
                                        roots.append(cand)
                                except OSError:
                                    pass
                    except OSError:
                        pass
        except Exception:
            pass

    for root in roots:
        dll = _find_ipc_dll_in_root(root)
        mgr = _find_mumu_manager_in_root(root)
        adb = _find_mumu_adb_in_root(root)
        if dll or mgr or adb:
            return {
                "installed": True,
                "install_dir": str(root),
                "ipc_dll": str(dll) if dll else "",
                "manager_exe": str(mgr) if mgr else "",
                "adb_exe": str(adb) if adb else "",
            }
    return {"installed": False, "install_dir": "", "ipc_dll": "", "manager_exe": "", "adb_exe": ""}


_PROXY_REVERSE_TS: Dict[str, float] = {}


def _host_tun_active() -> bool:
    """检测宿主机是否开启了 Clash/Mihomo/Wintun 虚拟网卡 TUN 模式。"""
    if os.name != "nt":
        return False
    try:
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-NetAdapter | Where-Object { $_.Status -eq 'Up' -and ($_.Name -match 'Meta|Clash|Mihomo|Tun|Wintun' -or $_.InterfaceDescription -match 'Meta|Clash|Wintun|TUN') } | Measure-Object).Count"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=2.5,
            creationflags=cflags,
        )
        return p.returncode == 0 and int((p.stdout.decode("utf-8", errors="ignore").strip() or "0")) > 0
    except Exception:
        return False


def ensure_mumu_proxy_reverse(adb_exe: str, adb_addr: str, proxy_port: int = 7897) -> bool:
    """自动确保 MuMu 安卓网络畅通：
    - 若宿主机已开启 Clash/Mihomo TUN 虚拟网卡，则自动清除 Android 内残留的死 `http_proxy`，让模拟器直接经 TUN 按规则分流；
    - 否则通过 `adb reverse` 将本地代理端口（默认 7897）透传到宿主机 Clash。
    带 15s 节流缓存避免频繁调用。
    """
    if not adb_exe or not Path(adb_exe).is_file() or not adb_addr:
        return False
    now = time.time()
    cache_key = f"{adb_addr}:{proxy_port}"
    if (now - float(_PROXY_REVERSE_TS.get(cache_key) or 0.0)) < 15.0:
        return True
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if _host_tun_active():
        try:
            for args in (
                [adb_exe, "-s", adb_addr, "shell", "settings", "put", "global", "http_proxy", ":0"],
                [adb_exe, "-s", adb_addr, "shell", "settings", "delete", "global", "http_proxy"],
            ):
                subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.5, creationflags=cflags)
            _PROXY_REVERSE_TS[cache_key] = now
            return True
        except Exception as exc:
            log.debug("TUN 模式下清理 Android http_proxy 异常 (%s): %s", adb_addr, exc)
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.18)
    try:
        if s.connect_ex(("127.0.0.1", int(proxy_port))) != 0:
            return False
    except Exception:
        return False
    finally:
        s.close()

    try:
        proc = subprocess.run(
            [adb_exe, "-s", adb_addr, "reverse", f"tcp:{proxy_port}", f"tcp:{proxy_port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=3.0,
            creationflags=cflags,
        )
        if proc.returncode == 0:
            _PROXY_REVERSE_TS[cache_key] = now
            return True
    except Exception as exc:
        log.debug("adb reverse 自愈失败 (%s): %s", adb_addr, exc)
    return False


def query_mumu_instance(install_info: Dict[str, Any], instance_id: int = 0) -> Dict[str, Any]:
    """调用 MuMuManager.exe 查询指定多开实例是否已启动、ADB 端口与分辨率；
    若 MuMuManager RPC 偶发误报未启动，自动用 ADB `sys.boot_completed` 活体复核，并在就绪时自动自愈 7897 代理隧道。
    """
    mgr = str(install_info.get("manager_exe") or "")
    adb_exe = str(install_info.get("adb_exe") or "")
    out_info: Dict[str, Any] = {
        "instance_id": instance_id,
        "running": False,
        "android_ready": False,
        "has_visible_window": False,
        "main_wnd": "",
        "adb_address": f"127.0.0.1:{16384 + instance_id * 32}",
        "name": f"MuMu 12 #{instance_id}",
    }
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if mgr and Path(mgr).is_file():
        try:
            proc = subprocess.run(
                [mgr, "info", "-v", str(instance_id)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=4.0,
                creationflags=cflags,
            )
            raw = proc.stdout.decode("utf-8", errors="replace").strip()
            if raw.startswith("{"):
                data = json.loads(raw)
                err_code = int(data.get("launch_err_code") or 0)
                p_state = str(data.get("player_state") or "").lower()
                main_wnd = str(data.get("main_wnd") or "").strip()
                out_info["running"] = bool(data.get("is_process_started") or data.get("is_android_started"))
                out_info["has_visible_window"] = bool(data.get("is_process_started") and main_wnd and main_wnd != "0")
                out_info["main_wnd"] = main_wnd
                out_info["android_ready"] = bool(
                    data.get("is_android_started")
                    or (out_info["running"] and p_state == "start_finished" and err_code == 0)
                )
                out_info["player_state"] = p_state
                out_info["launch_err_msg"] = str(data.get("launch_err_msg") or "")
                host = str(data.get("adb_host_ip") or "127.0.0.1")
                port = int(data.get("adb_port") or (16384 + instance_id * 32))
                out_info["adb_address"] = f"{host}:{port}"
                if data.get("name"):
                    out_info["name"] = str(data["name"])
        except Exception as exc:
            log.debug("MuMuManager info query note: %s", exc)

    # 兜底活体复核：MuMu 12 v5 偶发 MuMuManager RPC 1722 报 false，但 headless VM 与 ADB 端口实际存活
    if not out_info["android_ready"] and adb_exe and Path(adb_exe).is_file():
        addr = str(out_info["adb_address"])
        try:
            p_boot = subprocess.run(
                [adb_exe, "-s", addr, "shell", "getprop", "sys.boot_completed"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=2.2,
                creationflags=cflags,
            )
            if p_boot.returncode != 0:
                subprocess.run(
                    [adb_exe, "connect", addr],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.8,
                    creationflags=cflags,
                )
                p_boot = subprocess.run(
                    [adb_exe, "-s", addr, "shell", "getprop", "sys.boot_completed"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=2.2,
                    creationflags=cflags,
                )
            if p_boot.returncode == 0 and p_boot.stdout.decode("utf-8", errors="replace").strip() == "1":
                out_info["running"] = True
                out_info["android_ready"] = True
                out_info["player_state"] = out_info.get("player_state") or "adb_verified"
        except Exception as exc:
            log.debug("MuMu ADB 活体兜底探测跳过: %s", exc)

    if out_info["android_ready"] and adb_exe:
        out_info["proxy_reversed"] = ensure_mumu_proxy_reverse(adb_exe, str(out_info["adb_address"]))
    return out_info


def ensure_mumu_window_visible(install_info: Dict[str, Any], instance_id: int = 0) -> bool:
    """尝试唤出 MuMu 12 播放器前台窗口（防止缩小到托盘或隐藏导致主人后台看不到模拟器画面）。"""
    mgr = str(install_info.get("manager_exe") or "")
    if not mgr or not Path(mgr).is_file():
        return False
    try:
        proc = subprocess.run(
            [mgr, "control", "-v", str(instance_id), "show_window"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5.0,
        )
        return proc.returncode == 0
    except Exception:
        return False


def launch_mumu_instance(install_info: Dict[str, Any], instance_id: int = 0) -> Dict[str, Any]:
    root = Path(str(install_info.get("install_dir") or ""))
    mgr = str(install_info.get("manager_exe") or "")
    nx_main = root / "nx_main" / "MuMuNxMain.exe"
    nx_device = root / "nx_device" / "12.0" / "shell" / "MuMuNxDevice.exe"
    try:
        # 优先通过 explorer.exe 在真实交互桌面 (winsta0\default) 弹出可见窗体，避免落入隐藏桌面/服务会话导致主人看不到模拟器
        if int(instance_id) == 0 and nx_device.is_file():
            if nx_main.is_file():
                subprocess.Popen(["explorer.exe", str(nx_main)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1.2)
            subprocess.Popen(["explorer.exe", str(nx_device)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "launched": True, "instance_id": instance_id, "launcher": str(nx_device)}
        if nx_main.is_file():
            subprocess.Popen(["explorer.exe", str(nx_main)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.5)
        if mgr and Path(mgr).is_file():
            subprocess.Popen(
                [mgr, "control", "-v", str(instance_id), "launch"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"ok": True, "launched": True, "instance_id": instance_id, "launcher": mgr}
        return {"ok": False, "error": "未找到 MuMu 启动器，请确认已安装 MuMu 模拟器 12"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# --------------------------------------------------------------------------- MuMu IPC Native Wrapper (15ms 抓屏 + 5ms 真后台触控)
class NemuIpcClient:
    """直接加载 MuMu 12 `external_renderer_ipc.dll` 实现 15ms 共享内存抓屏与真后台零抢鼠触控。"""

    def __init__(self, install_dir: str, dll_path: str, instance_id: int = 0, display_id: int = 0) -> None:
        self.install_dir = install_dir
        self.dll_path = dll_path
        self.instance_id = int(instance_id)
        self.display_id = int(display_id)
        self._dll: Any = None
        self._handle: int = 0
        self._width: int = 0
        self._height: int = 0
        self._buf: Any = None
        self._buf_len: int = 0
        self._lock = threading.Lock()

    def _load_dll(self) -> None:
        if self._dll is not None:
            return
        if not self.dll_path or not Path(self.dll_path).is_file():
            raise RuntimeError(f"未找到 MuMu IPC DLL: {self.dll_path}")
        dll_dir = str(Path(self.dll_path).parent)
        try:
            os.add_dll_directory(dll_dir)
        except Exception:
            pass
        dll = ctypes.CDLL(self.dll_path)
        dll.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        dll.nemu_connect.restype = ctypes.c_int
        dll.nemu_disconnect.argtypes = [ctypes.c_int]
        dll.nemu_disconnect.restype = None
        dll.nemu_capture_display.argtypes = [
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_void_p,
        ]
        dll.nemu_capture_display.restype = ctypes.c_int
        dll.nemu_input_event_touch_down.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        dll.nemu_input_event_touch_down.restype = ctypes.c_int
        dll.nemu_input_event_touch_up.argtypes = [ctypes.c_int, ctypes.c_int]
        dll.nemu_input_event_touch_up.restype = ctypes.c_int
        self._dll = dll

    def connect(self) -> bool:
        with self._lock:
            if self._handle > 0:
                return True
            self._load_dll()
            # MuMu 12 新老版本：优先根目录（v5 实测 C:\Program Files\Netease\MuMu 一次命中 h=1）
            root_p = Path(self.install_dir)
            candidates = [
                str(root_p),
                str(root_p / "nx_device" / "12.0"),
                str(root_p / "nx_main"),
            ]
            for root_str in candidates:
                if not Path(root_str).exists():
                    continue
                h = int(self._dll.nemu_connect(root_str, self.instance_id))
                if h > 0:
                    self._handle = h
                    return True
            return False

    def disconnect(self) -> None:
        with self._lock:
            if self._dll is not None and self._handle > 0:
                try:
                    self._dll.nemu_disconnect(self._handle)
                except Exception:
                    pass
            self._handle = 0

    def capture_bgr(self) -> np.ndarray:
        """从 MuMu 显存共享缓冲区抓取一帧 BGR 图像（实测 ~10-20ms，支持后台遮挡与最小化）。"""
        if not self.connect():
            raise RuntimeError("nemu_connect 失败（请确认 MuMu 模拟器 12 已启动）")
        with self._lock:
            w = ctypes.c_int(0)
            h = ctypes.c_int(0)
            # 先探一次当前分辨率（传入 null buffer）
            ret0 = int(self._dll.nemu_capture_display(self._handle, self.display_id, 0, ctypes.byref(w), ctypes.byref(h), None))
            if ret0 != 0 or w.value <= 0 or h.value <= 0:
                old_h = self._handle
                self._handle = 0
                if old_h > 0:
                    try:
                        self._dll.nemu_disconnect(old_h)
                    except Exception:
                        pass
                raise RuntimeError(f"nemu_capture_display 探测尺寸失败 (rc={ret0}, size={w.value}x{h.value})")
            need = w.value * h.value * 4
            if self._buf is None or self._buf_len < need:
                self._buf = (ctypes.c_ubyte * need)()
                self._buf_len = need
            ret1 = int(
                self._dll.nemu_capture_display(
                    self._handle,
                    self.display_id,
                    need,
                    ctypes.byref(w),
                    ctypes.byref(h),
                    ctypes.byref(self._buf),
                )
            )
            if ret1 != 0:
                old_h = self._handle
                self._handle = 0
                if old_h > 0:
                    try:
                        self._dll.nemu_disconnect(old_h)
                    except Exception:
                        pass
                raise RuntimeError(f"nemu_capture_display 读帧失败 (rc={ret1})")
            self._width, self._height = w.value, h.value
            arr = np.ctypeslib.as_array(self._buf)[:need].reshape((self._height, self._width, 4))
            # MuMu 共享内存缓冲区为 bottom-up RGBA，翻转并转 BGR
            bgr = cv2.cvtColor(arr[::-1, :, :], cv2.COLOR_RGBA2BGR)
            return bgr

    def tap(self, x: int, y: int, hold_ms: int = 40) -> None:
        if not self.connect():
            raise RuntimeError("nemu_connect 失败")
        pressed = False
        try:
            with self._lock:
                self._dll.nemu_input_event_touch_down(self._handle, self.display_id, int(x), int(y))
                pressed = True
            time.sleep(max(0.02, hold_ms / 1000.0))
        finally:
            if pressed:
                with self._lock:
                    if self._handle > 0:
                        try:
                            self._dll.nemu_input_event_touch_up(self._handle, self.display_id)
                        except Exception:
                            pass

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 280) -> None:
        if not self.connect():
            raise RuntimeError("nemu_connect 失败")
        steps = max(6, min(24, int(duration_ms / 18)))
        dt = max(0.01, (duration_ms / 1000.0) / steps)
        pressed = False
        try:
            for i in range(steps + 1):
                t = i / steps
                cx = int(round(x1 + (x2 - x1) * t))
                cy = int(round(y1 + (y2 - y1) * t))
                with self._lock:
                    self._dll.nemu_input_event_touch_down(self._handle, self.display_id, cx, cy)
                    pressed = True
                time.sleep(dt)
        finally:
            if pressed:
                with self._lock:
                    if self._handle > 0:
                        try:
                            self._dll.nemu_input_event_touch_up(self._handle, self.display_id)
                        except Exception:
                            pass


# --------------------------------------------------------------------------- Local RapidOCR Set-of-Mark + 0-Token Reflex
def run_local_ocr_boxes(bgr: np.ndarray, *, max_side: int = 640, use_cache: bool = True) -> List[Dict[str, Any]]:
    """本地 RapidOCR 低 CPU 识字（线程上限 2/1 + 静止帧零耗时缓存），返回画面内日/中/英按钮文字与精确原屏坐标框。"""
    global _OCR_CACHE_SIG, _OCR_CACHE_SHAPE, _OCR_CACHE_BOXES, _OCR_CACHE_TS
    h0, w0 = bgr.shape[:2]
    sig: Optional[bytes] = None
    if use_cache:
        try:
            sig = _ocr_frame_sig(bgr)
            with _OCR_LOCK:
                if (
                    sig == _OCR_CACHE_SIG
                    and (h0, w0) == _OCR_CACHE_SHAPE
                    and (time.monotonic() - _OCR_CACHE_TS) < 25.0
                ):
                    return [dict(b) for b in _OCR_CACHE_BOXES]
        except Exception:
            sig = None

    scale = 1.0
    img = bgr
    if max(h0, w0) > max_side:
        scale = max_side / float(max(h0, w0))
        img = cv2.resize(bgr, (int(w0 * scale), int(h0 * scale)), interpolation=cv2.INTER_LINEAR)
    eng = _get_ocr_engine()
    with _OCR_LOCK:
        res, _elapse = eng(img)
    out: List[Dict[str, Any]] = []
    if res:
        idx = 1
        for item in res:
            if not item or len(item) < 3:
                continue
            box, txt, score = item[0], str(item[1] or "").strip(), float(item[2] or 0.0)
            if not txt or score < 0.45:
                continue
            xs = [float(pt[0]) / scale for pt in box]
            ys = [float(pt[1]) / scale for pt in box]
            x1, y1 = max(0, int(round(min(xs)))), max(0, int(round(min(ys))))
            x2, y2 = min(w0, int(round(max(xs)))), min(h0, int(round(max(ys))))
            if x2 <= x1 or y2 <= y1:
                continue
            out.append(
                {
                    "idx": idx,
                    "text": txt,
                    "score": round(score, 3),
                    "bounds": (x1, y1, x2, y2),
                    "center": ((x1 + x2) // 2, (y1 + y2) // 2),
                }
            )
            idx += 1
    if use_cache and sig is not None:
        with _OCR_LOCK:
            _OCR_CACHE_SIG = sig
            _OCR_CACHE_SHAPE = (h0, w0)
            _OCR_CACHE_BOXES = [dict(b) for b in out]
            _OCR_CACHE_TS = time.monotonic()
    return out


def render_som_ai_jpeg(bgr: np.ndarray, boxes: List[Dict[str, Any]], out_jpg: Path, *, max_width: int = 720) -> Path:
    """在发给视觉模型的 720px JPEG 上叠画清晰轻量的 Set-of-Mark 编号框 `[1][2][3]`，根治 Unity 点偏。"""
    h0, w0 = bgr.shape[:2]
    if w0 > max_width:
        scale = max_width / float(w0)
        vis = cv2.resize(bgr, (max_width, max(1, int(h0 * scale))), interpolation=cv2.INTER_LINEAR)
    else:
        scale = 1.0
        vis = bgr.copy()
    for b in boxes[:45]:
        x1, y1, x2, y2 = [int(round(v * scale)) for v in b["bounds"]]
        cv2.rectangle(vis, (x1, y1), (x2, y2), (40, 120, 255), 1)
        tag = str(b["idx"])
        ty = max(12, y1 - 2)
        cv2.rectangle(vis, (x1, ty - 11), (x1 + 8 + len(tag) * 7, ty + 2), (40, 120, 255), -1)
        cv2.putText(vis, tag, (x1 + 2, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imwrite(str(out_jpg), vis, [int(cv2.IMWRITE_JPEG_QUALITY), 76])
    return out_jpg


def try_local_reflex_decision(
    ocr_boxes: List[Dict[str, Any]],
    *,
    width: int = 900,
    height: int = 1600,
    task: str = "",
    browse_mode: bool = False,
) -> Optional[Dict[str, Any]]:
    """0-Token 本地极速反射层（严格保护剧情）：
    - 绝不跳过任何剧情对话、角色界面、打牌/育成、抽卡或不可逆资产确认界面；
    - 仅在 100% 确定且无风险的纯机械画面（纯 LOADING 等待 / TAP TO START / 一键领取 / 纯非剧情领奖完成弹窗）毫秒级处理，
      统一输出 0~1000 归一化坐标，避免像素/归一化混淆。
    """
    if not ocr_boxes:
        return None
    w_eff = max(1, int(width or 900))
    h_eff = max(1, int(height or 1600))
    all_text = " ".join(str(b.get("text") or "") for b in ocr_boxes)
    all_upper = all_text.upper()

    # 1) 资产/高危关键词硬禁止
    if any(k.upper() in all_upper for k in REFLEX_FORBIDDEN_KEYWORDS):
        return None

    # 2) 严格剧情保护：屏幕出现任何剧情 HUD（SKIP/AUTO/LOG/回顾等）一律交给小汐主脑亲自看剧情（英文词使用词边界防 LOGIN/DIALOG 误伤）
    for kw in REFLEX_STORY_HUD_KEYWORDS:
        ku = kw.upper()
        if ku.isascii():
            if re.search(rf"\b{re.escape(ku)}\b", all_upper):
                return None
        elif ku in all_upper:
            return None

    def _to_norm(cx: int, cy: int) -> Tuple[int, int]:
        nx = max(1, min(999, int(round(cx * 1000.0 / w_eff))))
        ny = max(1, min(999, int(round(cy * 1000.0 / h_eff))))
        return nx, ny

    # 3) 标题页 TAP TO START / TOUCH TO START（无故事长句，直接进游戏）
    for b in ocr_boxes:
        t = str(b.get("text") or "").strip()
        t_up = t.upper()
        if any(k in t_up for k in ("TAP TO START", "TOUCH TO START", "タップしてスタート")):
            nx, ny = _to_norm(int(b["center"][0]), int(b["center"][1]))
            return {
                "action": "tap",
                "x": nx,
                "y": ny,
                "thought": f"本地极速反射秒点标题页「{t[:18]}」",
                "observed": all_text[:110],
                "_used_model": "local_ocr_reflex",
                "_used_backend": "local_rapidocr",
                "_thinking": "",
                "_is_reflex": True,
            }

    # 4) 纯 LOADING / 通信中画面（文字框极少且无长剧情台词）：0-Token 等待 1.3s，不白等主脑 10 秒
    has_long_line = any(
        len(str(b.get("text") or "").strip()) >= 14
        and not any(lk.upper() in str(b.get("text") or "").upper() for lk in REFLEX_LOADING_KEYWORDS)
        for b in ocr_boxes
    )
    if len(ocr_boxes) <= 6 and not has_long_line and any(k.upper() in all_upper for k in REFLEX_LOADING_KEYWORDS):
        return {
            "action": "wait",
            "wait_ms": 1300,
            "thought": "本地极速反射：画面正在加载/通信中，0-Token 等待 1.3s",
            "observed": all_text[:110],
            "_used_model": "local_ocr_reflex",
            "_used_backend": "local_rapidocr",
            "_thinking": "",
            "_is_reflex": True,
        }

    # 5) 任何打牌/育成/选偶像/剧情关键词画面一律不抢拍，交给小汐主脑
    if any(k in all_text for k in DEEP_THINK_SCREEN_HINTS):
        return None
    if has_long_line:
        # 例外：仅纯领奖完成弹窗允许放行下方关闭判断，其他带长句画面一律不抢拍
        if not any(h in all_text for h in REFLEX_REWARD_POPUP_HINTS):
            return None

    # 6) 一键领取 / 全部领取
    for b in ocr_boxes:
        t = str(b.get("text") or "").strip()
        t_up = t.upper()
        for safe_kw in REFLEX_SAFE_BUTTONS:
            if safe_kw.upper() in t_up:
                nx, ny = _to_norm(int(b["center"][0]), int(b["center"][1]))
                return {
                    "action": "tap",
                    "x": nx,
                    "y": ny,
                    "thought": f"本地极速反射秒点「{t[:18]}」",
                    "observed": all_text[:110],
                    "_used_model": "local_ocr_reflex",
                    "_used_backend": "local_rapidocr",
                    "_thinking": "",
                    "_is_reflex": True,
                }

    # 7) 纯非剧情奖励领取完成弹窗（如「獲得しました」+ OK/关闭按钮）
    if any(h in all_text for h in REFLEX_REWARD_POPUP_HINTS):
        for b in ocr_boxes:
            t = str(b.get("text") or "").strip()
            if t.upper() in ("OK",) or t in REFLEX_POPUP_CLOSE_EXACT:
                nx, ny = _to_norm(int(b["center"][0]), int(b["center"][1]))
                return {
                    "action": "tap",
                    "x": nx,
                    "y": ny,
                    "thought": f"本地极速反射关闭纯领奖弹窗「{t[:12]}」",
                    "observed": all_text[:110],
                    "_used_model": "local_ocr_reflex",
                    "_used_backend": "local_rapidocr",
                    "_thinking": "",
                    "_is_reflex": True,
                }

    return None


def should_use_deep_thinking_for_screen(ocr_boxes: List[Dict[str, Any]], *, browse_mode: bool, default_deep: bool) -> bool:
    """快慢双脑路由：简单导航/菜单用快脑（~0.6s），打牌/剧情/抽卡/角色界面自动开深度思考。"""
    if not default_deep:
        return False
    if not ocr_boxes:
        return True
    all_text = " ".join(str(b.get("text") or "") for b in ocr_boxes)
    if any(k in all_text for k in DEEP_THINK_SCREEN_HINTS):
        return True
    # 长台词/剧情对话框（有单条 >= 18 字的日/中文句子）自动开深度思考细读
    if browse_mode and any(len(str(b.get("text") or "")) >= 18 for b in ocr_boxes):
        return True
    return False
