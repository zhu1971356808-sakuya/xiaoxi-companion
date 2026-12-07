#!/usr/bin/env python3
"""小汐主脑 ↔ MaaGakumasu (C++ MaaFramework + AgentServer 自定义识别/YOLO) 满血极速桥接器。

完整闭环特性：
1. 挂载 `D:\\MaaGakumasu\\agent\\main.py` 自定义 `AgentServer`（经 `AgentClient` 绑定 `Resource`），
   让 `Produce` 智能打牌、YOLO 卡牌识别与全部自定义节点 100% 正常工作（同时兼容无 Agent 的基础日常流水线）；
2. 接入跨进程独占租约 (`xiaoxi_game_bus.acquire_device_lease`)，杜绝与小汐视觉手打同时抢 MuMu 12；
3. `Popen` 流式监控 + 跨进程秒级急停 (`stop_maa_task`)：无论是 QQ `[GAME_STOP]` 还是观测站急停，
   都能在 1 秒内干净终止 Maa 主进程及其 AgentServer 子进程；
4. 每完成一个子任务实时写入 `game_live_state.json`，让主脑与桌宠随时知道 Maa 正在扫哪一步；
5. 收尾自动用 MuMu 18ms 共享内存抓一张高清结果图回传给小汐 agy 主脑复盘并记入记忆库。
"""
from __future__ import annotations

import copy
import datetime
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import xiaoxi_game_bus as xgb
import xiaoxi_mumu_fast as xmf

log = logging.getLogger("xiaoxi-maa-bridge")

DEFAULT_MAA_DIR = Path(r"D:\MaaGakumasu")

MAA_ENTRY_LABELS: Dict[str, str] = {
    "StartUp": "启动并进主界面",
    "ActivityFee": "收取活动费",
    "Work": "安排打工",
    "Society": "社团签到/捐赠",
    "Challenge": "每日挑战",
    "ShoppingPack": "领免费礼包",
    "Award": "一键领奖",
    "Produce": "智能培育打牌",
    "IdolRoad": "推进偶像之路",
}

# 小汐可调度的高层任务组合（直接对应 D:\MaaGakumasu\interface.json 里的入口）
MAA_PRESET_TASKS: Dict[str, Dict[str, Any]] = {
    "daily_all": {
        "label": "日常一条龙（活动费/工作/社团/挑战/领奖）",
        "entries": ["StartUp", "ActivityFee", "Work", "Society", "Challenge", "ShoppingPack", "Award"],
    },
    "startup_award": {
        "label": "启动并一键收菜领奖",
        "entries": ["StartUp", "ActivityFee", "Award"],
    },
    "produce": {
        "label": "自动培育一局（含 YOLO 识别与智能打牌）",
        "entries": ["StartUp", "Produce"],
    },
    "idol_road": {
        "label": "推进偶像之路",
        "entries": ["StartUp", "IdolRoad"],
    },
}

_MAA_LOCK = threading.Lock()
_ACTIVE_PROC_LOCK = threading.Lock()
_ACTIVE_PROC: Optional[subprocess.Popen] = None
_MAA_STOP_EVENT = threading.Event()
_MAA_STATE: Dict[str, Any] = {
    "running": False,
    "task_id": "",
    "task_kind": "",
    "label": "",
    "current_entry": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "status": "idle",
    "summary": "",
    "error": "",
    "logs": [],
}


def get_maa_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    if isinstance(cfg, dict):
        p = str(((cfg.get("phone_control") or {}).get("maa_gakumasu_dir")) or "").strip()
        if p and Path(p).is_dir():
            return Path(p)
    return DEFAULT_MAA_DIR


def _terminate_pid_tree(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return
        except Exception:
            pass
    try:
        os.kill(pid, 9)
    except Exception:
        pass


def stop_maa_task(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """跨进程秒级终止正在运行的 MaaGakumasu 及其 AgentServer 子进程树。"""
    _MAA_STOP_EVENT.set()
    killed_pids: List[int] = []
    with _ACTIVE_PROC_LOCK:
        proc = _ACTIVE_PROC
        if proc is not None and proc.poll() is None:
            killed_pids.append(proc.pid)
            try:
                _terminate_pid_tree(proc.pid)
            except Exception:
                pass
    # 跨进程兜底：如果 Maa 跑在另一个进程（如 dashboard_server.py），按租约里的 child_pid 强杀！
    lease = xgb.get_device_lease(cfg)
    if isinstance(lease, dict) and str(lease.get("engine") or "") == "maa_gakumasu":
        cpid = int(lease.get("child_pid") or 0)
        if cpid > 0 and cpid not in killed_pids and xgb.is_pid_alive(cpid):
            _terminate_pid_tree(cpid)
            killed_pids.append(cpid)
    return {"ok": True, "stopped": bool(killed_pids), "killed_pids": killed_pids}


def get_maa_status(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    mdir = get_maa_dir(cfg)
    py_exe = mdir / "python" / "python.exe"
    iface = mdir / "interface.json"
    gui_exe = mdir / "MaaGakumasu.exe"
    agent_py = mdir / "agent" / "main.py"
    mumu = xmf.find_mumu_installation()
    inst = xmf.query_mumu_instance(mumu, 0) if mumu.get("installed") else {}
    rt = dict(_MAA_STATE)
    # 合并跨进程实时状态，确保观测站能看到 bridge 启动的 Maa 进度
    live = xgb.read_live_game_state(cfg)
    if live.get("running") and str(live.get("engine") or "") == "maa_gakumasu" and not rt.get("running"):
        rt.update(
            {
                "running": True,
                "task_id": str(live.get("task_id") or ""),
                "label": str(live.get("goal") or "MaaGakumasu 运行中"),
                "current_entry": str(live.get("phase_guess") or ""),
                "started_at": float(live.get("started_at") or 0.0),
                "status": "running",
                "summary": str(live.get("last_action") or ""),
            }
        )
    return {
        "ok": True,
        "installed": bool(mdir.is_dir() and iface.is_file()),
        "agent_ready": bool(agent_py.is_file()),
        "maa_dir": str(mdir),
        "gui_exe": str(gui_exe) if gui_exe.is_file() else "",
        "python_ready": bool(py_exe.is_file()),
        "mumu": {**mumu, **inst},
        "presets": {k: v["label"] for k, v in MAA_PRESET_TASKS.items()},
        "runtime": rt,
    }


def _capture_mumu_snap(cfg: Optional[Dict[str, Any]] = None) -> str:
    """用 MuMu 18ms 共享内存抓一张收尾图存入 phone_snaps，供主脑复盘与 QQ 分享。"""
    cli = None
    try:
        import cv2

        info = xmf.find_mumu_installation()
        if not info.get("ipc_dll"):
            return ""
        cli = xmf.NemuIpcClient(info["install_dir"], info["ipc_dll"], 0)
        bgr = cli.capture_bgr()
        sdir = xgb._memory_dir(cfg) / "phone_snaps"
        sdir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out = sdir / f"snap_maa_{ts}_{uuid.uuid4().hex[:6]}.png"
        cv2.imwrite(str(out), bgr)
        return str(out)
    except Exception:
        return ""
    finally:
        if cli is not None:
            try:
                cli.disconnect()
            except Exception:
                pass


_IDOL_ALIAS_MAP: Dict[str, str] = {
    "咲季": "花海咲季",
    "花海咲季": "花海咲季",
    "saki": "花海咲季",
    "手毬": "月村手毬",
    "月村手毬": "月村手毬",
    "temari": "月村手毬",
    "琴音": "藤田琴音",
    "藤田琴音": "藤田琴音",
    "kotone": "藤田琴音",
    "麻央": "有村麻央",
    "有村麻央": "有村麻央",
    "mao": "有村麻央",
    "莉莉娅": "葛城莉莉娅",
    "葛城莉莉娅": "葛城莉莉娅",
    "lilja": "葛城莉莉娅",
    "千奈": "仓本千奈",
    "仓本千奈": "仓本千奈",
    "china": "仓本千奈",
    "清夏": "紫云清夏",
    "紫云清夏": "紫云清夏",
    "sumika": "紫云清夏",
    "筱泽广": "筱泽广",
    "广": "筱泽广",
    "hiro": "筱泽广",
    "莉波": "姬崎莉波",
    "姬崎莉波": "姬崎莉波",
    "rinami": "姬崎莉波",
    "佑芽": "花海佑芽",
    "花海佑芽": "花海佑芽",
    "ume": "花海佑芽",
    "美铃": "秦谷美铃",
    "秦谷美铃": "秦谷美铃",
    "misuzu": "秦谷美铃",
    "星南": "十王星南",
    "十王星南": "十王星南",
    "sena": "十王星南",
    "雨夜燕": "雨夜燕",
    "燕": "雨夜燕",
    "tsubame": "雨夜燕",
    "香名江": "冰渡香名江",
    "冰渡香名江": "冰渡香名江",
}

_CATALOG_CACHE: Dict[str, Any] = {"dir": "", "mtime": 0.0, "options": {}}


def _deep_merge_dict(dst: Dict[str, Any], src: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge_dict(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)
    return dst


def _load_maa_options_catalog(mdir: Path) -> Dict[str, Any]:
    """动态加载 D:\\MaaGakumasu\\interface.json 与 tasks/produce*.json 中的全部官方 option 定义。"""
    iface = mdir / "interface.json"
    if not iface.is_file():
        return {}
    mt = iface.stat().st_mtime
    if _CATALOG_CACHE.get("dir") == str(mdir) and _CATALOG_CACHE.get("mtime") == mt and _CATALOG_CACHE.get("options"):
        return _CATALOG_CACHE["options"]
    merged_opts: Dict[str, Any] = {}
    files = [iface, mdir / "tasks" / "produce.json", mdir / "tasks" / "produce_cn.json"]
    for fp in files:
        if not fp.is_file():
            continue
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
            opts = obj.get("option")
            if isinstance(opts, dict):
                merged_opts.update(opts)
        except Exception:
            pass
    _CATALOG_CACHE.update({"dir": str(mdir), "mtime": mt, "options": merged_opts})
    return merged_opts


def _pick_case_override(catalog: Dict[str, Any], opt_name: str, case_name: str = "") -> Tuple[Optional[Dict[str, Any]], str]:
    opt = catalog.get(opt_name)
    if not isinstance(opt, dict):
        return None, ""
    cases = opt.get("cases") or []
    target = str(case_name or opt.get("default_case") or "").strip()
    chosen = None
    if target:
        for c in cases:
            if isinstance(c, dict) and str(c.get("name") or "").strip().lower() == target.lower():
                chosen = c
                break
        if chosen is None:
            for c in cases:
                if isinstance(c, dict) and target.lower() in str(c.get("name") or "").strip().lower():
                    chosen = c
                    break
    if chosen is None and cases and isinstance(cases[0], dict):
        chosen = cases[0]
    if isinstance(chosen, dict) and isinstance(chosen.get("pipeline_override"), dict):
        return copy.deepcopy(chosen["pipeline_override"]), str(chosen.get("name") or "")
    return None, str((chosen or {}).get("name") or "")


def resolve_canonical_idol_name(raw_idol: str) -> str:
    txt = str(raw_idol or "").strip()
    if not txt:
        return ""
    low = txt.lower()
    if low in _IDOL_ALIAS_MAP:
        return _IDOL_ALIAS_MAP[low]
    # 长别名优先匹配，避免单字误命中
    for alias in sorted(_IDOL_ALIAS_MAP.keys(), key=len, reverse=True):
        if len(alias) >= 2 and alias in low:
            return _IDOL_ALIAS_MAP[alias]
    for alias, canon in _IDOL_ALIAS_MAP.items():
        if len(alias) == 1 and alias == txt:
            return canon
    return txt


def parse_maa_options_text(raw_text: str) -> Dict[str, Any]:
    """把自然中文/英文短参数（如 `琴音 PRO 2次` / `手毬 NIA MASTER 用体力药`）解析为结构化 maa_options。"""
    txt = str(raw_text or "").strip()
    if not txt:
        return {}
    out: Dict[str, Any] = {}
    idol = resolve_canonical_idol_name(txt)
    if idol in _IDOL_ALIAS_MAP.values():
        out["idol"] = idol
    up = txt.upper()
    if "NIA" in up:
        out["scenario"] = "NIA"
    elif "初" in txt or "HAJIME" in up:
        out["scenario"] = "初"
    for diff in ("MASTER", "PRO", "REGULAR"):
        if diff in up:
            out["difficulty"] = diff
            break
    m_cnt = re.search(r"([1-6])\s*(?:次|局|把|轮)", txt)
    if m_cnt:
        out["count"] = int(m_cnt.group(1))
    if any(k in txt for k in ("不用体力药", "不喝体力药", "别喝体力", "不吃体力药")):
        out["use_ap_drink"] = False
    elif any(k in txt for k in ("喝体力药", "用体力药", "吃体力药", "补体力")):
        out["use_ap_drink"] = True
    if "最大" in txt:
        out["challenge_mode"] = "最大值"
    elif "最小" in txt:
        out["challenge_mode"] = "最小值"
    # 支持显式 `曲名=xxx` 或括号内曲名
    m_song = re.search(r"[（(]([^）)]{1,24})[）)]", txt)
    if m_song:
        out["song"] = m_song.group(1).strip()
    return out


def build_maa_pipeline_override(
    maa_options: Optional[Dict[str, Any]] = None,
    *,
    task_kind: str = "daily_all",
    resource_sub: str = "zh_CN",
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """根据小汐主脑/老大下发的高层策略字典，自动从 MaaGakumasu 官方 interface/tasks 构建真实 pipeline_override。"""
    opts = maa_options if isinstance(maa_options, dict) else {}
    mdir = get_maa_dir(cfg)
    catalog = _load_maa_options_catalog(mdir)
    override: Dict[str, Any] = {}
    notes: List[str] = []
    if not catalog:
        return override, notes

    raw_idol = str(opts.get("idol") or opts.get("work_idol") or "").strip()
    canon_idol = resolve_canonical_idol_name(raw_idol) if raw_idol else ""
    song = str(opts.get("song") or "").strip()

    if task_kind == "produce":
        # 1) 剧本与难度（「初」REGULAR/PRO/MASTER 或 「NIA」PRO/MASTER）
        scen = str(opts.get("scenario") or "初").strip().upper()
        scen_key = "「NIA」难度" if scen == "NIA" else "「初」难度"
        diff = str(opts.get("difficulty") or ("PRO" if scen == "NIA" else "REGULAR")).strip().upper()
        ov, nm = _pick_case_override(catalog, scen_key, diff)
        if ov:
            _deep_merge_dict(override, ov)
            notes.append(f"{'NIA' if scen == 'NIA' else '初'}·{nm}")
        # 2) 偶像与歌曲卡（优先使用插件汉化版卡片定义）
        if canon_idol:
            card_opt = f"{canon_idol}卡片-zh_CN" if (resource_sub == "zh_CN" and f"{canon_idol}卡片-zh_CN" in catalog) else f"{canon_idol}卡片"
            ov, nm = _pick_case_override(catalog, card_opt, song)
            if ov:
                _deep_merge_dict(override, ov)
                notes.append(f"偶像:{nm or canon_idol}")
        # 3) 培育次数（默认 1 局防无限循环）
        cnt = max(1, min(6, int(opts.get("count") or 1)))
        ov, nm = _pick_case_override(catalog, "培育次数", str(cnt))
        if ov:
            _deep_merge_dict(override, ov)
            notes.append(f"{cnt}局")
        # 4) 体力药安全开关（默认不消耗体力药，除非主脑/老大明确开启）
        ap_flag = "Yes" if bool(opts.get("use_ap_drink", False)) else "No"
        ov, _ = _pick_case_override(catalog, "使用体力药", ap_flag)
        if ov:
            _deep_merge_dict(override, ov)
            if ap_flag == "No":
                notes.append("不喝体力药")
        # 5) 自动支援卡 & 自动回忆（默认开启，避免新手卡在编成界面）
        for opt_k, flag_k in (("启用自动支援卡", "auto_support"), ("启用自动回忆", "auto_memory")):
            sw = "Yes" if bool(opts.get(flag_k, True)) else "No"
            ov, _ = _pick_case_override(catalog, opt_k, sw)
            if ov:
                _deep_merge_dict(override, ov)
    else:
        # 日常一条龙：支持指定打工偶像与每日挑战模式
        if canon_idol:
            for wk in ("迷你演唱会Idol", "直播活动Idol"):
                ov, nm = _pick_case_override(catalog, wk, canon_idol)
                if ov:
                    _deep_merge_dict(override, ov)
            notes.append(f"打工偶像:{canon_idol}")
        cm = str(opts.get("challenge_mode") or "").strip()
        if cm:
            cmap = {"auto": "自动", "max": "最大值", "min": "最小值", "random": "随机"}
            ov, nm = _pick_case_override(catalog, "挑战模式", cmap.get(cm.lower(), cm))
            if ov:
                _deep_merge_dict(override, ov)
                notes.append(f"挑战:{nm}")

    return override, notes


def _build_runner_code() -> str:
    return r'''
import json, os, subprocess, sys, time, uuid
from pathlib import Path

maa_dir = Path(sys.argv[1])
adb_exe = sys.argv[2]
adb_addr = sys.argv[3]
resource_sub = sys.argv[4]
entries = json.loads(sys.argv[5])
pipeline_override = json.loads(sys.argv[6])
use_agent = sys.argv[7] == "1"

os.chdir(maa_dir)

def emit(obj):
    print("MAA_EVENT:" + json.dumps(obj, ensure_ascii=False), flush=True)

from maa.toolkit import Toolkit
from maa.resource import Resource
from maa.controller import AdbController
from maa.tasker import Tasker

Toolkit.init_option(str(maa_dir))
res = Resource()
res_paths = [maa_dir / "resource" / "base"]
if resource_sub and (maa_dir / "resource" / resource_sub).is_dir():
    res_paths.append(maa_dir / "resource" / resource_sub)
for rp in res_paths:
    res.post_bundle(str(rp)).wait()
emit({"type": "resources_loaded", "paths": [str(p.name) for p in res_paths]})

# 按 interface.json 启动并挂载自定义 AgentServer（支持 Produce / YOLO 自定义识别器）
agent_proc = None
agent_client = None
agent_main = maa_dir / "agent" / "main.py"
if use_agent and agent_main.is_file():
    try:
        from maa.agent_client import AgentClient
        agent_client = AgentClient.create_tcp(0)
        agent_client.set_timeout(15000)
        sock_id = agent_client.identifier
        # 确保 pip_config 标记当前版本，避免每次启动 agent/main.py 跑 pip 升级阻塞
        cfg_dir = maa_dir / "config"
        cfg_dir.mkdir(exist_ok=True)
        pip_cfg = cfg_dir / "pip_config.json"
        if not pip_cfg.is_file():
            iface_ver = "v1.5.4"
            try:
                iface_ver = json.loads((maa_dir / "interface.json").read_text(encoding="utf-8")).get("version", "v1.5.4")
            except Exception:
                pass
            pip_cfg.write_text(json.dumps({
                "enable_pip_update": False,
                "enable_pip_install": False,
                "last_version": iface_ver,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        agent_proc = subprocess.Popen(
            [sys.executable, "-u", str(agent_main), str(sock_id)],
            cwd=str(maa_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=cflags,
        )
        agent_client.bind(res)
        connected = bool(agent_client.connect())
        recos = list(agent_client.custom_recognition_list) if connected else []
        acts = list(agent_client.custom_action_list) if connected else []
        emit({
            "type": "agent_status",
            "connected": connected,
            "agent_pid": agent_proc.pid,
            "custom_recognitions": len(recos),
            "custom_actions": len(acts),
        })
    except Exception as exc:
        emit({"type": "agent_status", "connected": False, "note": str(exc)[:180]})

devs = Toolkit.find_adb_devices()
chosen_cfg = {}
for dv in devs:
    if dv.address == adb_addr or "mumu" in str(dv.name).lower():
        adb_exe = str(dv.adb_path)
        adb_addr = str(dv.address)
        chosen_cfg = dv.config or {}
        break

ctrl = AdbController(adb_path=adb_exe, address=adb_addr, config=chosen_cfg)
conn = ctrl.post_connection().wait()
if not conn.succeeded:
    if agent_proc is not None and agent_proc.poll() is None:
        agent_proc.terminate()
    emit({"type": "final", "ok": False, "error": f"MaaFramework 连接模拟器 {adb_addr} 失败"})
    sys.exit(2)

tasker = Tasker()
tasker.bind(res, ctrl)
if not tasker.inited:
    if agent_proc is not None and agent_proc.poll() is None:
        agent_proc.terminate()
    emit({"type": "final", "ok": False, "error": "MaaFramework Tasker 初始化失败"})
    sys.exit(3)

results = []
try:
    total = len(entries)
    for idx, entry in enumerate(entries, 1):
        emit({"type": "entry_start", "index": idx, "total": total, "entry": entry})
        t_e = time.time()
        job = tasker.post_task(entry, pipeline_override).wait()
        ok_e = bool(job.succeeded)
        el_e = round(time.time() - t_e, 1)
        results.append({"entry": entry, "ok": ok_e, "elapsed_sec": el_e})
        emit({"type": "entry_done", "index": idx, "total": total, "entry": entry, "ok": ok_e, "elapsed_sec": el_e})
finally:
    if agent_client is not None:
        try:
            agent_client.disconnect()
        except Exception:
            pass
    if agent_proc is not None and agent_proc.poll() is None:
        try:
            agent_proc.terminate()
            agent_proc.wait(timeout=3)
        except Exception:
            try:
                agent_proc.kill()
            except Exception:
                pass

emit({"type": "final", "ok": all(r["ok"] for r in results) and bool(results), "results": results})
'''


def run_maa_preset(
    task_kind: str = "daily_all",
    *,
    resource_sub: str = "zh_CN",
    pipeline_override: Optional[Dict[str, Any]] = None,
    maa_options: Optional[Dict[str, Any]] = None,
    adb_address: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    timeout_sec: int = 900,
    use_agent: bool = True,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """以可中断、带 AgentServer、支持主脑策略覆写与实时共享状态总线的高速模式执行 MaaGakumasu 预设。"""
    global _ACTIVE_PROC

    mdir = get_maa_dir(cfg)
    py_exe = mdir / "python" / "python.exe"
    if not py_exe.is_file():
        return {"ok": False, "error": f"未找到 MaaGakumasu 内置 Python ({py_exe})"}
    preset = MAA_PRESET_TASKS.get(task_kind)
    if not preset:
        return {"ok": False, "error": f"未知 MaaGakumasu 预设任务: {task_kind}"}

    auto_ov, strategy_notes = build_maa_pipeline_override(
        maa_options,
        task_kind=task_kind,
        resource_sub=resource_sub,
        cfg=cfg,
    )
    merged_override = _deep_merge_dict(copy.deepcopy(auto_ov), copy.deepcopy(pipeline_override or {}))
    run_label = preset["label"] + (f" [{' / '.join(strategy_notes)}]" if strategy_notes else "")

    mumu = xmf.find_mumu_installation()
    if not mumu.get("installed"):
        return {"ok": False, "error": "尚未检测到 MuMu 模拟器 12，请先启动 MuMu 12"}
    inst = xmf.query_mumu_instance(mumu, 0)
    if not inst.get("android_ready"):
        return {"ok": False, "error": "MuMu 模拟器 12 尚未启动就绪，请先从桌面启动 MuMu 12"}
    addr = adb_address or str(inst.get("adb_address") or "127.0.0.1:16384")
    adb_exe = str(mumu.get("adb_exe") or r"C:\DevTools\android-sdk\platform-tools\adb.exe")

    if not _MAA_LOCK.acquire(blocking=False):
        return {"ok": False, "error": f"MaaGakumasu 正在执行中：{_MAA_STATE.get('label', '')}"}

    t0 = time.time()
    task_id = f"maa_{datetime.datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:4]}"
    lease_ok, lease_info = xgb.acquire_device_lease(
        "maa_gakumasu",
        task_id=task_id,
        engine="maa_gakumasu",
        app_name="学园偶像大师",
        label=run_label[:60],
        cfg=cfg,
    )
    if not lease_ok:
        _MAA_LOCK.release()
        holder = str(lease_info.get("engine") or lease_info.get("holder") or "另一任务")
        h_lbl = str(lease_info.get("label") or lease_info.get("app_name") or "")
        return {"ok": False, "error": f"MuMu 12 当前正被 {holder} 占用中（{h_lbl}），请先停止后再启动 MaaGakumasu"}

    _MAA_STOP_EVENT.clear()
    xgb.reset_game_control_state(cfg)
    _MAA_STATE.update(
        {
            "running": True,
            "task_id": task_id,
            "task_kind": task_kind,
            "label": run_label,
            "current_entry": "初始化中",
            "started_at": t0,
            "finished_at": 0.0,
            "status": "running",
            "summary": "",
            "error": "",
            "logs": [],
        }
    )
    xgb.update_live_game_state(
        {
            "running": True,
            "paused": False,
            "engine": "maa_gakumasu",
            "task_id": task_id,
            "app_name": "学园偶像大师",
            "package": "com.bandainamcoent.idolmaster_gakuen",
            "transport": "mumu",
            "device_label": "MuMu 12 (MaaGakumasu 极速代理)",
            "continuous_flow": True,
            "goal": run_label[:120],
            "started_at": t0,
            "current_step": 0,
            "elapsed_sec": 0.0,
            "phase_guess": "Maa 启动初始化",
            "recent_observations": [],
            "recent_guides": [],
            "last_action": f"启动 MaaGakumasu：{run_label[:60]}",
            "latest_screenshot": "",
            "status": "running",
        },
        cfg=cfg,
    )

    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    observations: List[str] = []
    parsed_final: Dict[str, Any] = {}
    all_lines: List[str] = []
    stopped_by_user = False
    agent_connected = False
    proc: Optional[subprocess.Popen] = None
    stop_watch_done = threading.Event()

    try:
        proc = subprocess.Popen(
            [
                str(py_exe),
                "-u",
                "-c",
                _build_runner_code(),
                str(mdir),
                adb_exe,
                addr,
                resource_sub,
                json.dumps(preset["entries"], ensure_ascii=False),
                json.dumps(merged_override, ensure_ascii=False),
                "1" if use_agent else "0",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(mdir),
            creationflags=cflags,
        )
        with _ACTIVE_PROC_LOCK:
            _ACTIVE_PROC = proc
        xgb.renew_device_lease(task_id, child_pid=proc.pid, cfg=cfg)

        # 独立看门狗线程：每 0.4s 检查跨进程 stop 信号与超时，并持续续期租约
        def _watchdog() -> None:
            nonlocal stopped_by_user
            while not stop_watch_done.is_set() and proc.poll() is None:
                xgb.renew_device_lease(task_id, child_pid=proc.pid, cfg=cfg)
                _, stop_req, _ = xgb.poll_game_control_cmds(t0, seen_ids=None, cfg=cfg)
                if _MAA_STOP_EVENT.is_set() or stop_req:
                    stopped_by_user = True
                    _terminate_pid_tree(proc.pid)
                    break
                if (time.time() - t0) > float(timeout_sec):
                    _terminate_pid_tree(proc.pid)
                    break
                stop_watch_done.wait(timeout=0.4)

        wd_thread = threading.Thread(target=_watchdog, daemon=True, name="xiaoxi-maa-watchdog")
        wd_thread.start()

        assert proc.stdout is not None
        for raw_b in proc.stdout:
            line = raw_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            all_lines.append(line)
            if len(all_lines) > 80:
                all_lines = all_lines[-80:]
            _MAA_STATE["logs"] = list(all_lines[-20:])
            if line.startswith("MAA_EVENT:"):
                try:
                    ev = json.loads(line[len("MAA_EVENT:") :])
                except Exception:
                    continue
                etype = str(ev.get("type") or "")
                if etype == "agent_status":
                    agent_connected = bool(ev.get("connected"))
                elif etype == "entry_start":
                    ent = str(ev.get("entry") or "")
                    idx = int(ev.get("index") or 0)
                    tot = int(ev.get("total") or 1)
                    ent_zh = MAA_ENTRY_LABELS.get(ent, ent)
                    phase_txt = f"Maa ({idx}/{tot})：{ent_zh}"
                    _MAA_STATE["current_entry"] = phase_txt
                    xgb.update_live_game_state(
                        {
                            "current_step": idx,
                            "elapsed_sec": round(time.time() - t0, 1),
                            "phase_guess": phase_txt,
                            "last_action": f"正在执行 {ent_zh} ({idx}/{tot})",
                            "recent_observations": list(observations[-6:]),
                        },
                        cfg=cfg,
                    )
                    if on_progress:
                        try:
                            on_progress({"phase": phase_txt, "entry": ent, "index": idx, "total": tot})
                        except Exception:
                            pass
                elif etype == "entry_done":
                    ent = str(ev.get("entry") or "")
                    ent_zh = MAA_ENTRY_LABELS.get(ent, ent)
                    ok_e = bool(ev.get("ok"))
                    el_e = ev.get("elapsed_sec", 0)
                    note_line = f"{ent_zh}{'✅' if ok_e else '⚠️'} ({el_e}s)"
                    observations.append(note_line)
                    snap_mid = _capture_mumu_snap(cfg)
                    xgb.update_live_game_state(
                        {
                            "elapsed_sec": round(time.time() - t0, 1),
                            "last_action": note_line,
                            "recent_observations": list(observations[-6:]),
                            "latest_screenshot": snap_mid,
                        },
                        cfg=cfg,
                    )
                elif etype == "final":
                    parsed_final = ev

        proc.wait(timeout=5)
        stop_watch_done.set()

        snap_final = _capture_mumu_snap(cfg)
        elapsed = round(time.time() - t0, 1)
        if stopped_by_user or _MAA_STOP_EVENT.is_set():
            status = "stopped"
            ok = False
            summary = f"已按老大指令中止 MaaGakumasu（已运行 {elapsed}s）：{' / '.join(observations) or '刚启动'}"
        else:
            ok = bool(parsed_final.get("ok")) and proc.returncode == 0
            status = "done" if ok else "failed"
            obs_join = " / ".join(observations)
            if ok:
                summary = f"MaaGakumasu 完成「{run_label}」（耗时 {elapsed}s）：{obs_join}"
            else:
                err_hint = parsed_final.get("error") or (all_lines[-1] if all_lines else f"rc={proc.returncode}")
                summary = f"MaaGakumasu 未完全通过「{run_label}」（{elapsed}s，{obs_join or err_hint}）"

        _MAA_STATE.update(
            {
                "running": False,
                "finished_at": time.time(),
                "status": status,
                "summary": summary,
                "error": "" if ok or status == "stopped" else summary,
                "logs": all_lines[-20:],
            }
        )
        xgb.clear_live_game_state(status=status, summary=summary, cfg=cfg)
        return {
            "ok": ok,
            "status": status,
            "task_id": task_id,
            "task_kind": task_kind,
            "label": run_label,
            "strategy_notes": strategy_notes,
            "transport": "mumu",
            "agent_connected": agent_connected,
            "summary": summary,
            "observations": observations,
            "final_screenshot": snap_final,
            "final_screenshot_url": f"/api/phone/snap/{Path(snap_final).name}" if snap_final else "",
            "elapsed_sec": elapsed,
            "details": parsed_final,
        }
    except Exception as exc:
        summary = f"MaaGakumasu 执行异常：{exc}"
        _MAA_STATE.update(
            {
                "running": False,
                "finished_at": time.time(),
                "status": "failed",
                "error": str(exc),
                "summary": summary,
            }
        )
        xgb.clear_live_game_state(status="failed", summary=summary, cfg=cfg)
        return {"ok": False, "status": "failed", "error": str(exc), "summary": summary}
    finally:
        stop_watch_done.set()
        if proc is not None and proc.poll() is None:
            try:
                _terminate_pid_tree(proc.pid)
            except Exception:
                pass
        with _ACTIVE_PROC_LOCK:
            _ACTIVE_PROC = None
        xgb.release_device_lease(task_id, cfg=cfg)
        _MAA_LOCK.release()
