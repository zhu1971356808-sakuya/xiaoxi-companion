#!/usr/bin/env python3
"""云端 GPU 画室（默认 Google Colab CLI G4 96GB / L4 24GB 按需懒加载，保留 GCP 备用）观察舱控制层。

- 实例状态 / 手动开关机 / 切换 GPU 档位 / 打通加密 SSH 压缩隧道（内嵌 ComfyUI 画布）；
- 按需懒加载视频模型：默认开机只拉 Krea 2 生图模型省时间，生视频或手动点「加载视频模型」才热拉 MiniMax H3；
- 空闲自动关机分钟数读写（Colab 模式随时可改，闲置达标自动同步作品并执行 `colab stop` 停烧 CU）；
- 同步云端 ComfyUI output 手动出图 → 统一作品库（不经过 :8188，不阻挡自动关机）；
- 串行 GPU 任务队列（观察舱发起的生图 / 生视频任务）。
"""
from __future__ import annotations

import base64
import datetime
import json
import logging
import os
import queue
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import colab_studio as cs
import gcp_krea2_client as gcp
import media_library as ml

log = logging.getLogger("studio-control")
HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
WORKFLOW_SEED_DIR = HERE / "gcp_krea2" / "workflows"

PRICE_TABLE = {
    "g4-standard-24": {"spot": "≈ $0.7–1.1 / 小时", "standard": "≈ $2.6 / 小时", "gpu": "RTX PRO 6000 Blackwell ½（48 GB）", "vcpu": 24, "ram_gb": 90},
    "g4-standard-48": {"spot": "≈ $1.6–2.2 / 小时", "standard": "≈ $4.5 / 小时", "gpu": "RTX PRO 6000 Blackwell（96 GB）", "vcpu": 48, "ram_gb": 180},
    "g2-standard-4": {"spot": "≈ $0.30 / 小时", "standard": "≈ $0.85 / 小时", "gpu": "NVIDIA L4（24 GB）", "vcpu": 4, "ram_gb": 16},
    "g2-standard-8": {"spot": "≈ $0.35 / 小时", "standard": "≈ $1.00 / 小时", "gpu": "NVIDIA L4（24 GB）", "vcpu": 8, "ram_gb": 32},
}

_STATE_LOCK = threading.RLock()
_CONFIG_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {
    "phase": "idle",          # idle | starting | stopping | loading_video | error
    "message": "",
    "log": [],
    "phase_started": 0.0,
    "last_error": "",
    "status_cache": None,
    "status_ts": 0.0,
    "usage_cache": None,
    "usage_ts": 0.0,
    "idle_minutes": None,
    "idle_ts": 0.0,
    "last_sync": 0.0,
    "last_sync_result": None,
    "seeded_boot": "",
    "loop_started": False,
    "last_active_ts": 0.0,
}


def _push_log(msg: str) -> None:
    with _STATE_LOCK:
        _STATE["message"] = msg
        logs = _STATE["log"]
        logs.append({"t": datetime.datetime.now().strftime("%H:%M:%S"), "msg": msg})
        del logs[:-40]


gcp.set_progress_callback(_push_log)
cs.set_progress_callback(_push_log)


def get_backend() -> str:
    return gcp.get_studio_backend()


def set_config(*, backend: str = "", gpu: str = "") -> Dict[str, Any]:
    """持久化云端算力引擎（colab / gcp）与 Colab 默认 GPU 档位（G4 / L4 / A100）。"""
    changed = False
    with _CONFIG_LOCK:
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        if backend and backend.lower() in ("colab", "gcp"):
            cfg["studio_backend"] = backend.lower()
            changed = True
        if gpu and gpu.upper() in ("G4", "L4", "A100", "H100", "AUTO"):
            cfg["colab_gpu"] = gpu.upper()
            changed = True
        if changed:
            tmp = CONFIG_PATH.parent / f"{CONFIG_PATH.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
            try:
                tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                for attempt in range(5):
                    try:
                        os.replace(tmp, CONFIG_PATH)
                        break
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
    if changed:
        with _STATE_LOCK:
            _STATE["status_cache"] = None
            _STATE["status_ts"] = 0.0
    return {"ok": True, "backend": get_backend(), "gpu": cs.get_colab_params().get("gpu", "G4")}


# --------------------------------------------------------------------------- gcp ssh helpers (fallback)
def _ssh_base(nat_ip: str) -> List[str]:
    p = gcp._gcp_params()
    return [
        "ssh",
        "-i",
        p["ssh_key"],
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=NUL" if os.name == "nt" else "UserKnownHostsFile=/dev/null",
        "-o",
        "ConnectTimeout=20",
        "-o",
        "LogLevel=ERROR",
    ] + gcp._ssh_proxy_command_arg() + [f"{p['ssh_user']}@{nat_ip}"]


def _ssh_run(nat_ip: str, cmd: str, *, timeout: float = 60.0, binary: bool = False, input_bytes: Optional[bytes] = None) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if binary:
        return subprocess.run(_ssh_base(nat_ip) + [cmd], capture_output=True, timeout=timeout, input=input_bytes, creationflags=flags)
    return subprocess.run(
        _ssh_base(nat_ip) + [cmd],
        capture_output=True,
        timeout=timeout,
        text=True,
        encoding="utf-8",
        errors="replace",
        input=(input_bytes.decode("utf-8") if input_bytes else None),
        creationflags=flags,
    )


def _remote_py(nat_ip: str, code: str, *, timeout: float = 60.0) -> subprocess.CompletedProcess:
    b64 = base64.b64encode(code.encode("utf-8")).decode("ascii")
    return _ssh_run(nat_ip, f"python3 -c \"import base64;exec(base64.b64decode('{b64}'))\"", timeout=timeout)


# --------------------------------------------------------------------------- status
def _parse_ts(s: str) -> float:
    if not s:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _fetch_raw_gcp_instance() -> Dict[str, Any]:
    p = gcp._gcp_params()
    return gcp._compute_api("GET", f"projects/{p['project']}/zones/{p['zone']}/instances/{p['instance']}", p["project"])


def _get_colab_status(force: bool = False) -> Dict[str, Any]:
    with _STATE_LOCK:
        cached = _STATE["status_cache"]
        fresh = cached and cached.get("_backend") == "colab" and (time.time() - _STATE["status_ts"] < 12.0)
        u_cached = _STATE["usage_cache"]
        u_fresh = u_cached and (time.time() - _STATE["usage_ts"] < 30.0)

    if not fresh or force:
        try:
            cst = cs.get_session_status()
        except Exception as exc:
            cst = {"ok": False, "running": False, "status": "UNKNOWN", "gpu": cs.get_colab_params()["gpu"], "error": str(exc)[:300]}
        cst["_backend"] = "colab"
        with _STATE_LOCK:
            _STATE["status_cache"] = cst
            _STATE["status_ts"] = time.time()
            cached = cst

    if not u_fresh or force:
        usage = cs.get_usage()
        with _STATE_LOCK:
            _STATE["usage_cache"] = usage
            _STATE["usage_ts"] = time.time()
            u_cached = usage

    cst = dict(cached or {})
    usage = dict(u_cached or {})
    p = cs.get_colab_params()
    port = p["local_port"]
    running = bool(cst.get("running"))
    tunnel_ok = False
    if running:
        with _STATE_LOCK:
            t_cached = _STATE.get("tunnel_cache")
            t_ts = _STATE.get("tunnel_ts", 0.0)
        if t_cached is not None and not force and time.time() - t_ts < 15.0:
            tunnel_ok = bool(t_cached)
        else:
            tunnel_ok = gcp._is_comfy_healthy(port)
            with _STATE_LOCK:
                _STATE["tunnel_cache"] = tunnel_ok
                _STATE["tunnel_ts"] = time.time()

    gpu = str(cst.get("gpu") or p["gpu"] or "G4").upper() if running else str(p["gpu"] or "G4").upper()
    spec = dict(cs.GPU_SPECS.get(gpu, cs.GPU_SPECS["G4"]))
    started = float(cst.get("started_at") or 0.0) if running else 0.0
    rate = usage.get("rate")
    bal = usage.get("balance")
    price = f"{rate:.2f} CU/h" if (running and rate is not None) else spec.get("rate_hint", "")
    idle_min = cs.get_idle_minutes()

    vm = {
        "ok": bool(cst.get("ok", True)),
        "name": f"colab-{p['session']}",
        "status": "RUNNING" if running else ("UNKNOWN" if not cst.get("ok", True) else "TERMINATED"),
        "machine_type": f"Colab {gpu}",
        "zone": "Google Colab",
        "provisioning_model": "COLAB",
        "nat_ip": cst.get("endpoint") or "",
        "last_start": datetime.datetime.fromtimestamp(started).isoformat() if started else "",
        "last_stop": cst.get("last_stop") or "",
        "disk_gb": spec.get("disk_gb", 236),
        "error": cst.get("error") or "",
    }
    with _STATE_LOCK:
        return {
            "ok": True,
            "backend": "colab",
            "gpu": gpu,
            "gpu_pref": p["gpu"],
            "cu_balance": bal,
            "cu_rate": rate,
            "image_ready": bool(cst.get("image_ready")) if running else False,
            "video_ready": bool(cst.get("video_ready")) if running else False,
            "video_capable": bool(spec.get("video_capable", False)),
            "vm": vm,
            "phase": _STATE["phase"],
            "message": _STATE["message"],
            "log": list(_STATE["log"][-16:]),
            "last_error": _STATE["last_error"],
            "tunnel_ok": tunnel_ok,
            "comfy_url": f"http://127.0.0.1:{port}/" if tunnel_ok else "",
            "local_port": port,
            "uptime_sec": int(time.time() - started) if started else 0,
            "idle_minutes": idle_min,
            "spec": spec,
            "price": price,
            "last_sync": _STATE["last_sync"],
            "last_sync_result": _STATE["last_sync_result"],
            "jobs": JOBS.summary(),
        }


def get_status(force: bool = False) -> Dict[str, Any]:
    if get_backend() == "colab":
        return _get_colab_status(force=force)

    with _STATE_LOCK:
        cached = _STATE["status_cache"]
        fresh = cached and cached.get("_backend") == "gcp" and (time.time() - _STATE["status_ts"] < 8.0)
    if not fresh or force:
        try:
            raw = _fetch_raw_gcp_instance()
            nat_ip = ""
            for nic in raw.get("networkInterfaces") or []:
                for ac in nic.get("accessConfigs") or []:
                    if ac.get("natIP"):
                        nat_ip = ac["natIP"]
            sched = raw.get("scheduling") or {}
            mt = str(raw.get("machineType") or "").split("/")[-1]
            disk_gb = 0
            for d in raw.get("disks") or []:
                try:
                    disk_gb += int(d.get("diskSizeGb") or 0)
                except Exception:
                    pass
            vm = {
                "_backend": "gcp",
                "name": raw.get("name"),
                "status": str(raw.get("status") or "UNKNOWN"),
                "machine_type": mt,
                "zone": str(raw.get("zone") or "").split("/")[-1],
                "provisioning_model": str(sched.get("provisioningModel") or "STANDARD"),
                "nat_ip": nat_ip,
                "last_start": raw.get("lastStartTimestamp") or "",
                "last_stop": raw.get("lastStopTimestamp") or "",
                "disk_gb": disk_gb,
                "ok": True,
            }
        except Exception as exc:
            vm = {"_backend": "gcp", "ok": False, "status": "UNKNOWN", "error": str(exc)[:300]}
        with _STATE_LOCK:
            _STATE["status_cache"] = vm
            _STATE["status_ts"] = time.time()
            cached = vm
    vm = dict(cached or {})
    p = gcp._gcp_params()
    port = p["local_port"]
    tunnel_ok = False
    if vm.get("status") == "RUNNING":
        with _STATE_LOCK:
            t_cached = _STATE.get("tunnel_cache")
            t_ts = _STATE.get("tunnel_ts", 0.0)
        if t_cached is not None and not force and time.time() - t_ts < 20.0:
            tunnel_ok = bool(t_cached)
        else:
            tunnel_ok = gcp._is_comfy_healthy(port)
            with _STATE_LOCK:
                _STATE["tunnel_cache"] = tunnel_ok
                _STATE["tunnel_ts"] = time.time()
    started = _parse_ts(vm.get("last_start", "")) if vm.get("status") == "RUNNING" else 0.0
    mt = str(vm.get("machine_type") or "")
    is_l4_only = mt.lower().startswith("g2-")
    spec = PRICE_TABLE.get(mt, {})
    with _STATE_LOCK:
        return {
            "ok": True,
            "backend": "gcp",
            "gpu": "L4" if is_l4_only else "GCP",
            "gpu_pref": cs.get_colab_params()["gpu"],
            "cu_balance": None,
            "cu_rate": None,
            "image_ready": vm.get("status") == "RUNNING",
            "video_ready": False if is_l4_only else (vm.get("status") == "RUNNING"),
            "video_capable": not is_l4_only,
            "vm": vm,
            "phase": _STATE["phase"],
            "message": _STATE["message"],
            "log": list(_STATE["log"][-16:]),
            "last_error": _STATE["last_error"],
            "tunnel_ok": tunnel_ok,
            "comfy_url": f"http://127.0.0.1:{port}/" if tunnel_ok else "",
            "local_port": port,
            "uptime_sec": int(time.time() - started) if started else 0,
            "idle_minutes": _STATE["idle_minutes"] or 8,
            "spec": spec,
            "price": spec.get("spot" if vm.get("provisioning_model") == "SPOT" else "standard", ""),
            "last_sync": _STATE["last_sync"],
            "last_sync_result": _STATE["last_sync_result"],
            "jobs": JOBS.summary(),
        }


# --------------------------------------------------------------------------- power control
def _set_phase(phase: str, msg: str = "") -> None:
    with _STATE_LOCK:
        _STATE["phase"] = phase
        _STATE["phase_started"] = time.time()
        if phase != "error":
            _STATE["last_error"] = ""
    if msg:
        _push_log(msg)


def start_async(
    prefer: str = "auto",
    with_tunnel: bool = True,
    *,
    gpu: str = "",
    with_video: bool = False,
    backend: str = "",
) -> Dict[str, Any]:
    with _STATE_LOCK:
        if _STATE["phase"] in ("starting", "stopping", "loading_video"):
            return {"ok": False, "error": "云端正在执行状态切换或模型加载，请稍候"}
        _STATE["phase"] = "starting"
        _STATE["phase_started"] = time.time()
        _STATE["last_error"] = ""
    try:
        if backend or gpu:
            set_config(backend=backend, gpu=gpu)
        cur_backend = get_backend()
        if cur_backend == "colab":
            eff_gpu = (gpu or cs.get_colab_params()["gpu"] or "G4").upper()
            tag = f"Colab {eff_gpu}" + ("（含视频模型）" if with_video else "（仅生图模型，省启动时间）")
            _push_log(f"收到开机指令：{tag}…")
        else:
            _push_log("收到 GCP 开机指令…")
    except Exception:
        _set_phase("idle")
        raise

    def _run() -> None:
        try:
            if cur_backend == "colab":
                port, info, wake = cs.ensure_tunnel_and_comfy(
                    gpu_mode=gpu,
                    need_video=bool(with_video),
                )
                with _STATE_LOCK:
                    _STATE["last_active_ts"] = time.time()
                _push_log(f"🔗 Colab {info.get('gpu', '')} ComfyUI 画布已连通 http://127.0.0.1:{port}（耗时 {wake:.0f}s）")
                _set_phase("idle")
            else:
                if with_tunnel:
                    port, info, wake = gcp.ensure_tunnel_and_comfy(timeout_sec=300, prefer=prefer)
                    _push_log(f"🔗 GCP ComfyUI 画布已连通 http://127.0.0.1:{port}（唤醒 {wake:.0f}s）")
                else:
                    gcp.ensure_vm_running(timeout_sec=300, prefer=prefer)
                    _push_log("✅ GCP 实例已运行")
                _set_phase("idle")
                threading.Thread(target=_post_boot_tasks, daemon=True).start()
        except Exception as exc:
            with _STATE_LOCK:
                _STATE["phase"] = "error"
                _STATE["last_error"] = str(exc)[:500]
            _push_log(f"❌ 开机失败：{str(exc)[:220]}")
        finally:
            get_status(force=True)

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True}


def load_video_async() -> Dict[str, Any]:
    """按需热加载 MiniMax H3 视频模型（仅 Colab 模式需要）。"""
    if get_backend() != "colab":
        st = get_status(force=False)
        if not st.get("video_capable"):
            return {"ok": False, "error": "当前 GCP L4（24GB）专用于 Krea 2 生图；生视频时会自动路由到 Colab 大显存，或可手动切到 Colab G4 开机"}
        return {"ok": True, "already_ready": True, "message": "GCP 磁盘已内置视频模型"}
    with _STATE_LOCK:
        if _STATE["phase"] in ("starting", "stopping", "loading_video"):
            return {"ok": False, "error": "云端正在忙碌，请稍候"}
        _set_phase("loading_video", "准备按需加载 MiniMax H3 33B 视频模型…")

    def _run() -> None:
        try:
            st = cs.ensure_video_models_ready()
            cs.ensure_tunnel(st["endpoint"])
            with _STATE_LOCK:
                _STATE["last_active_ts"] = time.time()
            _set_phase("idle")
        except Exception as exc:
            with _STATE_LOCK:
                _STATE["phase"] = "error"
                _STATE["last_error"] = str(exc)[:500]
            _push_log(f"❌ 加载视频模型失败：{str(exc)[:220]}")
        finally:
            get_status(force=True)

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True}


def stop_async() -> Dict[str, Any]:
    with _STATE_LOCK:
        if _STATE["phase"] == "stopping":
            return {"ok": False, "error": "正在关机中"}
        _set_phase("stopping", "收到关机指令，先同步云端手动作品到画廊…")
    cur_backend = get_backend()

    def _run() -> None:
        try:
            try:
                sync_comfy_outputs(max_files=60)
            except Exception as sexc:
                _push_log(f"同步跳过：{str(sexc)[:120]}")
            if cur_backend == "colab":
                cs.stop_session()
                _push_log("🌙 Colab 实例已终止，CU 消耗已归零（0.00 CU/h）")
            else:
                gcp.stop_vm()
                for _ in range(60):
                    st = get_status(force=True)
                    if st["vm"].get("status") in ("TERMINATED", "STOPPED"):
                        break
                    time.sleep(3)
                _push_log("🌙 GCP 实例已关机，停止算力计费")
            _set_phase("idle")
        except Exception as exc:
            with _STATE_LOCK:
                _STATE["phase"] = "error"
                _STATE["last_error"] = str(exc)[:500]
            _push_log(f"❌ 关机失败：{str(exc)[:200]}")
        finally:
            get_status(force=True)

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True}


def connect_tunnel_async() -> Dict[str, Any]:
    st = get_status(force=True)
    if st["vm"].get("status") != "RUNNING":
        return {"ok": False, "error": "实例未运行，请先开机"}
    if st["tunnel_ok"]:
        return {"ok": True, "comfy_url": st["comfy_url"]}
    return start_async(with_tunnel=True)


def set_idle_minutes(minutes: int) -> Dict[str, Any]:
    minutes = max(3, min(120, int(minutes)))
    if get_backend() == "colab":
        v = cs.set_idle_minutes(minutes)
        with _STATE_LOCK:
            _STATE["idle_minutes"] = v
            _STATE["idle_ts"] = time.time()
        _push_log(f"⏱️ Colab 空闲自动关机已设为 {v} 分钟（随时生效）")
        return {"ok": True, "idle_minutes": v}

    st = get_status(force=True)
    ip = st["vm"].get("nat_ip")
    if st["vm"].get("status") != "RUNNING" or not ip:
        return {"ok": False, "error": "GCP 实例未运行，开机后才能修改云端空闲关机时间"}
    r = _ssh_run(ip, f"echo {minutes} | sudo tee /etc/xiaoxi-idle-minutes >/dev/null && cat /etc/xiaoxi-idle-minutes", timeout=40)
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or "ssh 失败")[:200]}
    with _STATE_LOCK:
        _STATE["idle_minutes"] = minutes
        _STATE["idle_ts"] = time.time()
    _push_log(f"⏱️ GCP 空闲自动关机已设为 {minutes} 分钟")
    return {"ok": True, "idle_minutes": minutes}


def _refresh_idle_minutes(ip: str) -> None:
    try:
        r = _ssh_run(ip, "cat /etc/xiaoxi-idle-minutes 2>/dev/null || echo 8", timeout=30)
        v = int(float((r.stdout or "8").strip().splitlines()[-1]))
        with _STATE_LOCK:
            _STATE["idle_minutes"] = v
            _STATE["idle_ts"] = time.time()
    except Exception:
        pass


# --------------------------------------------------------------------------- workflows seeding
def _post_boot_tasks() -> None:
    if get_backend() == "colab":
        return
    st = get_status(force=True)
    ip = st["vm"].get("nat_ip")
    if not ip:
        return
    _refresh_idle_minutes(ip)
    boot_key = f"{ip}|{st['vm'].get('last_start')}"
    with _STATE_LOCK:
        if _STATE["seeded_boot"] == boot_key:
            return
    try:
        seed_workflows(ip)
        with _STATE_LOCK:
            _STATE["seeded_boot"] = boot_key
    except Exception as exc:
        log.warning("预置工作流失败: %s", exc)


def seed_workflows(ip: str = "") -> Dict[str, Any]:
    if get_backend() == "colab":
        res = cs.seed_workflows()
        if res.get("ok") and res.get("pushed"):
            _push_log(f"🧩 已预置 ComfyUI 工作流：{', '.join(res['pushed'])}")
        return res
    if not WORKFLOW_SEED_DIR.is_dir():
        return {"ok": False, "error": "本地无预置工作流"}
    files = sorted(WORKFLOW_SEED_DIR.glob("*.json"))
    pushed = []
    for f in files:
        data = f.read_bytes()
        remote_name = f.name.replace("'", "")
        cmd = (
            "mkdir -p /opt/ComfyUI/user/default/workflows && "
            f"cat > '/opt/ComfyUI/user/default/workflows/{remote_name}'"
        )
        r = _ssh_run(ip, cmd, timeout=40, binary=True, input_bytes=data)
        if r.returncode == 0:
            pushed.append(remote_name)
    if pushed:
        _push_log(f"🧩 已预置 ComfyUI 工作流：{', '.join(pushed)}")
    return {"ok": True, "pushed": pushed}


# --------------------------------------------------------------------------- comfy output sync
_SYNC_LOCK = threading.Lock()

_LIST_REMOTE = r'''
import os, json
root = "/opt/ComfyUI/output"
exts = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov")
out = []
for dp, dn, fn in os.walk(root):
    for f in fn:
        p = os.path.join(dp, f)
        rel = os.path.relpath(p, root)
        if not f.lower().endswith(exts):
            continue
        if f.startswith("xiaoxi_krea2") or f.startswith("xiaoxi_h3") or f.startswith("ComfyUI_temp"):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append({"rel": rel, "size": st.st_size, "mtime": st.st_mtime})
out.sort(key=lambda x: -x["mtime"])
print(json.dumps(out[:400]))
'''


def sync_comfy_outputs(max_files: int = 40) -> Dict[str, Any]:
    """同步云端 ComfyUI 手动出图到统一作品库（不经过 :8188，不影响自动关机）。"""
    if not _SYNC_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "同步进行中"}
    try:
        st = get_status(force=False)
        if st["vm"].get("status") != "RUNNING":
            return {"ok": False, "error": "实例未运行"}

        is_colab = st.get("backend") == "colab"
        if is_colab:
            remote = cs.list_remote_outputs()
        else:
            ip = st["vm"].get("nat_ip")
            if not ip:
                return {"ok": False, "error": "实例无 IP"}
            r = _remote_py(ip, _LIST_REMOTE, timeout=60)
            if r.returncode != 0:
                return {"ok": False, "error": (r.stderr or "列目录失败")[:200]}
            try:
                remote = json.loads((r.stdout or "[]").strip().splitlines()[-1])
            except Exception:
                remote = []

        state = ml.load_sync_state()
        new_items = [x for x in remote if f"{x['rel']}|{x['size']}" not in state]
        imported: List[str] = []
        errors: List[str] = []
        for item in new_items[:max_files]:
            rel = item["rel"]
            data = b""
            if is_colab:
                remote_path = f"{cs.REMOTE_COMFY_DIR}/output/{rel.replace(os.sep, '/')}"
                with tempfile.NamedTemporaryFile(suffix=Path(rel).suffix, delete=False) as tf:
                    tmp_dl = Path(tf.name)
                try:
                    if cs.download_remote_file(remote_path, tmp_dl, timeout=180.0):
                        data = tmp_dl.read_bytes()
                finally:
                    try:
                        tmp_dl.unlink(missing_ok=True)
                    except Exception:
                        pass
            else:
                safe_rel = rel.replace("'", "'\"'\"'")
                rr = _ssh_run(st["vm"]["nat_ip"], f"cat '/opt/ComfyUI/output/{safe_rel}'", timeout=180, binary=True)
                data = rr.stdout or b""
                if rr.returncode != 0:
                    data = b""

            if len(data) < 1000 or len(data) != int(item["size"]):
                errors.append(rel)
                continue
            tags: Dict[str, Any] = {}
            if Path(rel).suffix.lower() in ml.VIDEO_EXTS:
                with tempfile.NamedTemporaryFile(suffix=Path(rel).suffix, delete=False) as tf:
                    tf.write(data)
                    tmp_name = tf.name
                try:
                    tags = ml._probe_video(Path(tmp_name)).get("tags") or {}
                finally:
                    try:
                        os.unlink(tmp_name)
                    except Exception:
                        pass
            ent = ml.import_comfy_file(data, rel, remote_mtime=float(item.get("mtime") or 0), probe_tags=tags)
            if ent:
                state[f"{rel}|{item['size']}"] = ent["id"]
                imported.append(ent["id"])
            else:
                state[f"{rel}|{item['size']}"] = "skipped"
        ml.save_sync_state(state)
        res = {"ok": True, "imported": len(imported), "ids": imported, "pending": max(0, len(new_items) - max_files), "errors": errors, "remote_total": len(remote)}
        with _STATE_LOCK:
            _STATE["last_sync"] = time.time()
            _STATE["last_sync_result"] = {k: res[k] for k in ("imported", "pending", "remote_total")}
        if imported:
            _push_log(f"🖼️ 已从云端 ComfyUI 同步 {len(imported)} 个手动作品到作品库")
        return res
    finally:
        _SYNC_LOCK.release()


# --------------------------------------------------------------------------- job queue
class JobManager:
    def __init__(self) -> None:
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._q: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.RLock()
        self._worker: Optional[threading.Thread] = None
        self._runners: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}

    def register(self, kind: str, fn: Callable[[Dict[str, Any]], Dict[str, Any]]) -> None:
        self._runners[kind] = fn

    def submit(self, kind: str, payload: Dict[str, Any], label: str = "") -> Dict[str, Any]:
        if kind not in self._runners:
            return {"ok": False, "error": f"未知任务类型 {kind}"}
        jid = uuid.uuid4().hex[:10]
        job = {
            "id": jid,
            "kind": kind,
            "label": label or kind,
            "status": "queued",
            "created": time.time(),
            "started": 0.0,
            "finished": 0.0,
            "payload": payload,
            "result": None,
            "error": "",
        }
        with self._lock:
            self._jobs[jid] = job
            if len(self._jobs) > 80:
                for old in sorted(self._jobs.values(), key=lambda j: j["created"])[: len(self._jobs) - 80]:
                    if old["status"] in ("done", "error"):
                        self._jobs.pop(old["id"], None)
        cs.touch_activity()
        self._q.put(jid)
        self._ensure_worker()
        return {"ok": True, "job": self.public(job)}

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._loop, daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while True:
            jid = self._q.get()
            with self._lock:
                job = self._jobs.get(jid)
                if not job:
                    continue
                job["status"] = "running"
                job["started"] = time.time()
                runner = self._runners[job["kind"]]
                payload = job["payload"]
            cs.touch_activity()
            new_status = "error"
            new_result = None
            new_error = ""
            try:
                res = runner(payload)
                if res.get("ok"):
                    new_status = "done"
                    new_result = res
                else:
                    new_status = "error"
                    new_error = str(res.get("error") or "失败")[:500]
            except Exception as exc:
                new_status = "error"
                new_error = str(exc)[:500]
                log.warning("任务 %s 异常: %s", jid, traceback.format_exc()[-800:])
            with self._lock:
                job["status"] = new_status
                if new_result is not None:
                    job["result"] = new_result
                if new_error:
                    job["error"] = new_error
                job["finished"] = time.time()
            cs.touch_activity()

    @staticmethod
    def public(job: Dict[str, Any]) -> Dict[str, Any]:
        d = {k: v for k, v in job.items() if k != "payload"}
        res = d.get("result") or {}
        if isinstance(res, dict):
            d["result"] = {k: res.get(k) for k in ("media_id", "keyframe_media_id", "elapsed_sec", "gen_sec", "wake_sec") if k in res}
        now = time.time()
        d["elapsed"] = round((job["finished"] or now) - (job["started"] or now), 1) if job["started"] else 0
        d["prompt"] = str((job.get("payload") or {}).get("prompt") or "")[:80]
        return d

    def get(self, jid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            j = self._jobs.get(jid)
            return self.public(j) if j else None

    def list(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j["created"], reverse=True)[:limit]
            return [self.public(j) for j in jobs]

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            running = [j for j in self._jobs.values() if j["status"] == "running"]
            queued = [j for j in self._jobs.values() if j["status"] == "queued"]
        return {"running": len(running), "queued": len(queued)}


JOBS = JobManager()


def _run_image_job(payload: Dict[str, Any]) -> Dict[str, Any]:
    from xiaoxi_painter import generate_painting

    def _num(key: str, cast=float):
        v = payload.get(key)
        if v in (None, ""):
            return None
        try:
            return cast(v)
        except Exception:
            return None

    return generate_painting(
        str(payload.get("prompt") or ""),
        mode=str(payload.get("mode") or "self"),
        style=str(payload.get("style") or "anime"),
        outfit=str(payload.get("outfit") or "auto"),
        aspect_ratio=str(payload.get("aspect") or "1:1"),
        preset=str(payload.get("preset") or ""),
        sampler=str(payload.get("sampler") or ""),
        scheduler=str(payload.get("scheduler") or ""),
        shift=_num("shift"),
        steps=_num("steps", int),
        char_strength=_num("char_strength"),
        loras=str(payload.get("loras") or ""),
        expand=str(payload.get("expand") or ""),
        editorial_motif=str(payload.get("editorial_motif") or ""),
        editorial_text=str(payload.get("editorial_text") or ""),
        refine_denoise=float(payload.get("refine") or 0.0),
        seed=_num("seed", int),
        source="dashboard",
        enforce_daily_limit=False,
    )


def _run_video_job(payload: Dict[str, Any]) -> Dict[str, Any]:
    import xiaoxi_video as xv

    first_path = ""
    last_path = ""
    first_id = str(payload.get("first_frame_id") or "")
    last_id = str(payload.get("last_frame_id") or "")
    kf_id = ""
    if first_id:
        p = ml.media_file_path(first_id)
        if not p:
            return {"ok": False, "error": "首帧图片不存在"}
        first_path = str(p)
    if last_id:
        p = ml.media_file_path(last_id)
        if p:
            last_path = str(p)
    ar = str(payload.get("aspect") or "16:9")
    if payload.get("draw_first") and not first_path:
        draw_res = _run_image_job(
            {
                "prompt": payload.get("draw_prompt") or payload.get("prompt"),
                "mode": payload.get("draw_mode") or "self",
                "aspect": ar,
                "outfit": payload.get("outfit") or "auto",
                "preset": payload.get("preset") or "",
            }
        )
        if not draw_res.get("ok"):
            return {"ok": False, "error": f"首帧绘制失败：{draw_res.get('error')}"}
        first_path = str(draw_res.get("path"))
        kf_id = str(draw_res.get("media_id") or "")
        first_id = kf_id
    res = xv.generate_minimax_h3_video(
        str(payload.get("prompt") or ""),
        aspect_ratio=ar,
        quality=str(payload.get("quality") or "std"),
        duration_sec=float(payload.get("duration") or 5.0),
        turbo_steps=int(payload.get("turbo") if payload.get("turbo") not in (None, "") else 8),
        first_frame=first_path,
        last_frame=last_path,
        seed=int(payload["seed"]) if str(payload.get("seed") or "").strip().isdigit() else None,
        source="dashboard",
        first_frame_media_id=first_id,
        last_frame_media_id=last_id,
    )
    if kf_id:
        res["keyframe_media_id"] = kf_id
    return res


JOBS.register("image", _run_image_job)
JOBS.register("video", _run_video_job)


# --------------------------------------------------------------------------- background loop + Colab idle watchdog
def _bg_loop() -> None:
    while True:
        try:
            st = get_status(force=True)
            vm = st["vm"]
            running = vm.get("status") == "RUNNING"
            if running:
                if st.get("backend") == "colab":
                    with _STATE_LOCK:
                        phase = _STATE["phase"]
                    if phase not in ("starting", "stopping", "loading_video"):
                        # 1) 检查远程队列与 ComfyUI WebUI 活跃度
                        probe = cs.probe_remote_activity()
                        probe_ok = probe.get("probe_ok", True) is not False
                        jsum = JOBS.summary()
                        now = time.time()
                        busy = bool(
                            (not probe_ok)
                            or probe.get("queue_busy")
                            or probe.get("webui_clients", 0) > 0
                            or jsum["running"]
                            or jsum["queued"]
                        )
                        if busy:
                            if probe_ok:
                                cs.touch_activity()
                                with _STATE_LOCK:
                                    _STATE["last_active_ts"] = now
                            else:
                                log.warning("Colab 远端活跃探针失败（probe_ok=False），本轮跳过空闲关机判断")
                        # 2) 每 2 分钟自动同步 ComfyUI 手动作品
                        if now - _STATE["last_sync"] > 120:
                            try:
                                sync_comfy_outputs(max_files=30)
                            except Exception as exc:
                                log.warning("Colab 自动同步输出失败: %s", exc)
                        # 3) 本地 8 分钟空闲自动关机看门狗（避免白烧 CU）
                        limit_sec = cs.get_idle_minutes() * 60.0
                        last_act = max(
                            float(st.get("uptime_sec") and (now - st["uptime_sec"]) or 0.0),
                            cs.get_last_activity(),
                            float(_STATE.get("last_active_ts") or 0.0),
                        )
                        if probe_ok and not busy and last_act > 0 and (now - last_act) >= limit_sec:
                            _push_log(f"🌙 已连续空闲 {int((now - last_act) // 60)} 分钟（阈值 {cs.get_idle_minutes()} 分钟），自动同步并关闭 Colab 停烧 CU…")
                            stop_async()
                elif vm.get("nat_ip"):
                    if time.time() - _STATE["idle_ts"] > 300:
                        _refresh_idle_minutes(vm["nat_ip"])
                        if not _STATE["seeded_boot"]:
                            _post_boot_tasks()
                    if time.time() - _STATE["last_sync"] > 120:
                        try:
                            sync_comfy_outputs(max_files=30)
                        except Exception as exc:
                            log.warning("GCP 自动同步输出失败: %s", exc)
            time.sleep(30 if running else 45)
        except Exception as exc:
            log.warning("studio 后台循环异常: %s", exc)
            time.sleep(60)


def ensure_background_loop() -> None:
    with _STATE_LOCK:
        if _STATE["loop_started"]:
            return
        _STATE["loop_started"] = True
    threading.Thread(target=_bg_loop, daemon=True, name="studio-bg").start()
