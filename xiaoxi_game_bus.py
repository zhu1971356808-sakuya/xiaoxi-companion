#!/usr/bin/env python3
"""小汐游戏系统跨进程共享总线（独占设备租约 + 实时运行态快照 + 跨进程指令信箱 + 高光图库）。

彻底解决 `bridge.py`（QQ / 自主连玩）、`dashboard_server.py`（观测站 / 桌宠）与
`xiaoxi_maa_bridge.py`（MaaGakumasu 子进程）三方进程隔离造成的：
1. 双进程同时抢占 MuMu 12 屏幕；
2. 观测站点「急停」停不了 `bridge.py` 连玩、QQ `[GAME_STOP]` 停不了观测站/Maa；
3. 主脑/桌宠不知道此刻具体打到哪一幕、看不到最新截图、不知道 Maa 正在跑。

全部状态文件原子写入 `~/.xiaoxi-memory\\`（遵循 `config.json["memory_home"]`）。
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")

_LOCAL_LOCK = threading.Lock()
LEASE_STALE_SEC = 95.0


def _memory_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    mh = ""
    if isinstance(cfg, dict) and cfg.get("memory_home"):
        mh = str(cfg.get("memory_home") or "").strip()
    elif CONFIG_PATH.is_file():
        try:
            d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            mh = str(d.get("memory_home") or "").strip()
        except Exception:
            pass
    p = Path(mh or DEFAULT_MEMORY_HOME)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    raw = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(raw, encoding="utf-8")
        last_exc: Optional[BaseException] = None
        for attempt in range(8):
            try:
                os.replace(str(tmp), str(path))
                return
            except (PermissionError, OSError) as exc:
                last_exc = exc
                time.sleep(0.03 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


@contextlib.contextmanager
def _cross_process_lock(target_file: Path, *, timeout: float = 8.0, stale_sec: float = 30.0) -> Iterator[None]:
    """跨进程原子锁文件（O_CREAT|O_EXCL + 过期死锁回收 + 指数退避）。"""
    lock_path = target_file.parent / f".{target_file.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    delay = 0.015
    acquired = False
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, f"{os.getpid()}:{time.time():.3f}\n".encode("ascii", errors="ignore"))
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                st = lock_path.stat()
                age = time.time() - st.st_mtime
                stale = age > stale_sec
                if not stale and age > 2.0:
                    try:
                        txt = lock_path.read_text(encoding="ascii", errors="ignore").strip()
                        owner_pid = int(txt.split(":", 1)[0]) if txt else 0
                        if owner_pid > 0 and not is_pid_alive(owner_pid):
                            stale = True
                    except Exception:
                        pass
                if stale:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"等待跨进程文件锁超时: {lock_path}")
            time.sleep(delay)
            delay = min(0.15, delay * 1.4)
    try:
        yield
    finally:
        if acquired:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass


def _safe_read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def is_pid_alive(pid: int) -> bool:
    """跨平台精准探测指定 PID 是否存活（Windows 用 OpenProcess 避免误杀/误判）。"""
    try:
        pid = int(pid or 0)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
            if not handle:
                # ERROR_ACCESS_DENIED (5) 表示目标进程存在且存活，只是当前权限无法打开句柄
                if ctypes.get_last_error() == 5:
                    return True
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                if not ok:
                    return False
                # STILL_ACTIVE == 259
                return exit_code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- 1. 跨进程独占设备租约 (device_lease.json)
def _lease_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return _memory_dir(cfg) / "device_lease.json"


def get_device_lease(cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """返回当前有效设备租约；若持有人进程已死或心跳超时（>95s）自动视为失效并返回 None。"""
    fp = _lease_file(cfg)
    data = _safe_read_json(fp, None)
    if not isinstance(data, dict) or not data.get("holder"):
        return None
    hb = float(data.get("heartbeat_ts") or data.get("started_at") or 0.0)
    pid = int(data.get("pid") or 0)
    if (time.time() - hb) > LEASE_STALE_SEC:
        return None
    if pid > 0 and not is_pid_alive(pid):
        return None
    return data


def acquire_device_lease(
    holder: str,
    *,
    task_id: str = "",
    engine: str = "visual_agent",
    app_name: str = "",
    label: str = "",
    child_pid: int = 0,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """尝试跨进程独占抢占 MuMu 12 / 手机操控权。返回 `(ok, lease_or_conflict)`。"""
    fp = _lease_file(cfg)
    with _LOCAL_LOCK, _cross_process_lock(fp):
        cur = get_device_lease(cfg)
        if cur is not None:
            # 同一 task_id 重复续租放行
            if not (task_id and cur.get("task_id") == task_id and int(cur.get("pid") or 0) == os.getpid()):
                return False, cur
        now = time.time()
        lease = {
            "holder": str(holder),
            "engine": str(engine),
            "task_id": str(task_id or f"lease_{int(now * 1000) % 100000000}"),
            "app_name": str(app_name or ""),
            "label": str(label or ""),
            "pid": os.getpid(),
            "child_pid": int(child_pid or 0),
            "started_at": now,
            "heartbeat_ts": now,
        }
        try:
            _atomic_write_json(fp, lease)
        except Exception as exc:
            return False, {"error": str(exc)}
        return True, lease


def renew_device_lease(
    task_id: str,
    *,
    child_pid: Optional[int] = None,
    label: Optional[str] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> None:
    fp = _lease_file(cfg)
    with _LOCAL_LOCK, _cross_process_lock(fp):
        cur = _safe_read_json(fp, None)
        if not isinstance(cur, dict):
            return
        if task_id and cur.get("task_id") != task_id:
            return
        cur["heartbeat_ts"] = time.time()
        if child_pid is not None:
            cur["child_pid"] = int(child_pid or 0)
        if label is not None:
            cur["label"] = str(label)
        try:
            _atomic_write_json(fp, cur)
        except Exception:
            pass


def release_device_lease(task_id: str = "", cfg: Optional[Dict[str, Any]] = None) -> None:
    fp = _lease_file(cfg)
    with _LOCAL_LOCK, _cross_process_lock(fp):
        cur = _safe_read_json(fp, None)
        if isinstance(cur, dict) and task_id and cur.get("task_id") != task_id:
            return
        try:
            fp.unlink(missing_ok=True)
        except Exception:
            pass


# --------------------------------------------------------------------------- 2. 跨进程实时游戏快照 (game_live_state.json)
def _live_state_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return _memory_dir(cfg) / "game_live_state.json"


def update_live_game_state(patch: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """原子更新跨进程共享的实时游戏运行状态（视觉操作手与 MaaGakumasu 共用）。"""
    fp = _live_state_file(cfg)
    with _LOCAL_LOCK, _cross_process_lock(fp):
        cur = _safe_read_json(fp, {})
        if not isinstance(cur, dict):
            cur = {}
        p_dict = patch or {}
        cur.update(p_dict)
        if p_dict.get("running"):
            cur["holder_pid"] = int(p_dict["holder_pid"]) if "holder_pid" in p_dict else os.getpid()
        elif "holder_pid" in p_dict:
            cur["holder_pid"] = int(p_dict["holder_pid"] or os.getpid())
        else:
            cur["holder_pid"] = int(cur.get("holder_pid") or os.getpid())
        cur["updated_at"] = time.time()
        try:
            _atomic_write_json(fp, cur)
        except Exception:
            pass
        return cur


def read_live_game_state(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """读取跨进程实时游戏快照；若标记 running=True 但持有人进程已死或超过 120s 无心跳，自动判为未运行。"""
    fp = _live_state_file(cfg)
    data = _safe_read_json(fp, {})
    if not isinstance(data, dict):
        return {"running": False}
    if data.get("running"):
        pid = int(data.get("holder_pid") or 0)
        upd = float(data.get("updated_at") or 0.0)
        if (pid > 0 and not is_pid_alive(pid)) or (upd > 0 and (time.time() - upd) > 150.0):
            data = dict(data)
            data["running"] = False
            data["paused"] = False
            data["status"] = "stale"
    return data


def clear_live_game_state(
    *,
    status: str = "done",
    summary: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> None:
    update_live_game_state(
        {
            "running": False,
            "paused": False,
            "status": status,
            "summary": str(summary or "")[:300],
            "finished_at": time.time(),
        },
        cfg=cfg,
    )


# --------------------------------------------------------------------------- 3. 跨进程实时控制指令信箱 (game_control_cmds.json)
def _cmd_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return _memory_dir(cfg) / "game_control_cmds.json"


def send_game_control_cmd(
    cmd: str,
    *,
    payload: str = "",
    origin: str = "master_qq",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """跨进程下发实时游戏控制指令：cmd in ('stop', 'pause', 'resume', 'hint', 'goal')。"""
    c = str(cmd or "").strip().lower()
    if c not in ("stop", "pause", "resume", "hint", "goal"):
        return {"ok": False, "error": f"不支持的指令: {cmd}"}
    fp = _cmd_file(cfg)
    now = time.time()
    item = {
        "id": f"cmd_{int(now * 1000) % 100000000}_{uuid.uuid4().hex[:4]}",
        "ts": now,
        "cmd": c,
        "payload": str(payload or "").strip()[:240],
        "origin": str(origin or "master_qq"),
        "sender_pid": os.getpid(),
    }
    with _LOCAL_LOCK, _cross_process_lock(fp):
        data = _safe_read_json(fp, {"cmds": [], "stop_ts": 0.0, "paused": False})
        if not isinstance(data, dict):
            data = {"cmds": [], "stop_ts": 0.0, "paused": False}
        cmds = data.get("cmds") if isinstance(data.get("cmds"), list) else []
        # 仅保留近 10 分钟内的最近 40 条指令
        cmds = [x for x in cmds if isinstance(x, dict) and (now - float(x.get("ts") or 0)) < 600][-39:]
        cmds.append(item)
        data["cmds"] = cmds
        if c == "stop":
            data["stop_ts"] = now
            data["paused"] = False
        elif c == "pause":
            data["paused"] = True
        elif c in ("resume", "goal"):
            data["paused"] = False
        try:
            _atomic_write_json(fp, data)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    return {"ok": True, **item}


def poll_game_control_cmds(
    since_ts: float,
    *,
    seen_ids: Optional[set] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], bool, bool]:
    """轮询自 `since_ts` 以来未处理的跨进程控制指令。
    返回 `(new_cmds, stop_requested, is_paused)`。
    """
    fp = _cmd_file(cfg)
    data = _safe_read_json(fp, None)
    if not isinstance(data, dict):
        return [], False, False
    stop_ts = float(data.get("stop_ts") or 0.0)
    stop_req = stop_ts > float(since_ts or 0.0)
    paused = bool(data.get("paused", False))
    cmds = data.get("cmds") if isinstance(data.get("cmds"), list) else []
    out: List[Dict[str, Any]] = []
    for it in cmds:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("id") or "")
        cts = float(it.get("ts") or 0.0)
        if cts <= float(since_ts or 0.0):
            continue
        if seen_ids is not None and cid in seen_ids:
            continue
        if seen_ids is not None and cid:
            seen_ids.add(cid)
        out.append(it)
    return out, stop_req, paused


def reset_game_control_state(cfg: Optional[Dict[str, Any]] = None) -> None:
    """新任务开始前清理历史 pause 标记（不抹除之前已过期指令）。"""
    fp = _cmd_file(cfg)
    with _LOCAL_LOCK, _cross_process_lock(fp):
        data = _safe_read_json(fp, {"cmds": [], "stop_ts": 0.0, "paused": False})
        if not isinstance(data, dict):
            data = {"cmds": [], "stop_ts": 0.0, "paused": False}
        data["paused"] = False
        try:
            _atomic_write_json(fp, data)
        except Exception:
            pass


# --------------------------------------------------------------------------- 4. 游戏高光图库 (game_highlights.json，供 QQ 空间与回看联动)
def _highlights_file(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return _memory_dir(cfg) / "game_highlights.json"


def _highlights_img_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    d = _memory_dir(cfg) / "game_highlights_img"
    d.mkdir(parents=True, exist_ok=True)
    return d


def record_game_highlight(
    *,
    game_name: str,
    package: str = "",
    screenshot_path: str,
    caption: str = "",
    score: int = 8,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    sp = str(screenshot_path or "").strip()
    src_p = Path(sp) if sp else None
    if not src_p or not src_p.is_file():
        return None
    fp = _highlights_file(cfg)
    now = time.time()
    hid = f"gh_{int(now * 1000) % 100000000}_{uuid.uuid4().hex[:4]}"
    # 持久化复制一份高光截图，避免 phone_snaps 滚动清理把精彩瞬间删掉
    saved_sp = sp
    try:
        ext = (src_p.suffix or ".png").lower()
        if ext not in (".png", ".jpg", ".jpeg", ".webp"):
            ext = ".png"
        dst_p = _highlights_img_dir(cfg) / f"{hid}{ext}"
        shutil.copy2(str(src_p), str(dst_p))
        if dst_p.is_file():
            saved_sp = str(dst_p)
    except Exception:
        saved_sp = sp

    entry = {
        "id": hid,
        "ts": now,
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "game_name": str(game_name or "游戏")[:40],
        "package": str(package or ""),
        "screenshot_path": saved_sp,
        "caption": str(caption or "")[:200],
        "score": int(score or 8),
        "used_in_qzone": False,
    }
    with _LOCAL_LOCK:
        arr = _safe_read_json(fp, [])
        if not isinstance(arr, list):
            arr = []
        arr.insert(0, entry)
        kept: List[Dict[str, Any]] = []
        for x in arr:
            if not isinstance(x, dict):
                continue
            xp = str(x.get("screenshot_path") or "")
            # 保留有实体图或近 72h 内的高光记录（即便旧临时图已被清理仍可作文字回忆）
            if (xp and Path(xp).is_file()) or (now - float(x.get("ts") or 0.0)) < 72 * 3600.0:
                kept.append(x)
            if len(kept) >= 40:
                break
        try:
            _atomic_write_json(fp, kept)
        except Exception:
            pass
        # 清理不再被索引引用的过期持久化高光图，控制磁盘占用
        try:
            img_dir = _highlights_img_dir(cfg)
            active_paths = {str(Path(str(x.get("screenshot_path") or "")).resolve()) for x in kept if x.get("screenshot_path")}
            for f in img_dir.iterdir():
                if f.is_file() and str(f.resolve()) not in active_paths:
                    f.unlink(missing_ok=True)
        except Exception:
            pass
    return entry


def list_recent_game_highlights(
    *,
    limit: int = 5,
    max_age_hours: float = 120.0,
    min_score: int = 6,
    unused_only: bool = True,
    require_file: bool = True,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    fp = _highlights_file(cfg)
    arr = _safe_read_json(fp, [])
    if not isinstance(arr, list):
        return []
    now = time.time()
    out: List[Dict[str, Any]] = []
    for it in arr:
        if not isinstance(it, dict):
            continue
        if unused_only and it.get("used_in_qzone"):
            continue
        if int(it.get("score") or 0) < int(min_score):
            continue
        if max_age_hours > 0 and (now - float(it.get("ts") or 0.0)) > max_age_hours * 3600.0:
            continue
        sp = str(it.get("screenshot_path") or "")
        has_file = bool(sp and Path(sp).is_file())
        if require_file and not has_file:
            continue
        item = dict(it)
        item["has_file"] = has_file
        out.append(item)
        if len(out) >= max(1, int(limit)):
            break
    return out


def get_latest_unused_game_highlight(
    *,
    max_age_hours: float = 48.0,
    min_score: int = 8,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    hits = list_recent_game_highlights(
        limit=1,
        max_age_hours=max_age_hours,
        min_score=min_score,
        unused_only=True,
        require_file=True,
        cfg=cfg,
    )
    return hits[0] if hits else None


def mark_game_highlight_used(highlight_id: str, cfg: Optional[Dict[str, Any]] = None) -> None:
    if not highlight_id:
        return
    fp = _highlights_file(cfg)
    with _LOCAL_LOCK:
        arr = _safe_read_json(fp, [])
        if not isinstance(arr, list):
            return
        changed = False
        for it in arr:
            if isinstance(it, dict) and it.get("id") == highlight_id:
                it["used_in_qzone"] = True
                changed = True
        if changed:
            try:
                _atomic_write_json(fp, arr)
            except Exception:
                pass
