#!/usr/bin/env python3
"""GCP Spot L4 (xiaoxi-krea2) 自动化调度与 ComfyUI Krea 2 生图客户端。

特性：
1. 通过本地 ADC (google.auth) 直连 Compute Engine REST API，免弹黑框、亚秒级查询/开机/关机；
2. 自动建立加密 SSH 端口转发隧道（127.0.0.1:18188 -> VM 127.0.0.1:8188），零公网端口暴露；
3. 内置 _proxy_connect 模式：自动检测 Windows 系统代理（如 127.0.0.1:7897），通过 HTTP CONNECT 隧道稳连美中区 SSH，彻底规避直连重置；
4. 自动探测云端 /opt/ComfyUI/models/loras/ 里的角色与画风 LoRA，并按官方 Krea-2 Turbo 图谱组装工作流；
5. 云端配合 xiaoxi-idle-shutdown 守护进程（默认 8 分钟无生图/无 WebUI 连接自动关机），绝不过夜烧赠金。
"""
from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import logging
import os
import random
import re
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("gcp-krea2")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"

DEFAULT_GCP_PROJECT = "your-gcp-project-id"
DEFAULT_GCP_ZONE = "asia-northeast1-c"
DEFAULT_GCP_INSTANCE = "xiaoxi-krea2-l4"
DEFAULT_SSH_USER = "ubuntu"
DEFAULT_SSH_KEY = str(Path.home() / ".ssh" / "google_compute_engine")
DEFAULT_LOCAL_PORT = 18188

ASPECT_DIMENSIONS: Dict[str, Tuple[int, int]] = {
    "1:1": (1024, 1024),
    "3:4": (896, 1152),
    "4:3": (1152, 896),
    "4:5": (912, 1136),
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "2:3": (832, 1216),
    "3:2": (1216, 832),
    "21:9": (1536, 640),
    "2:1": (1408, 704),
}

MOTIFS_INDEX_PATH = HERE / "gcp_krea2" / "k2_motifs_index.json"

_TUNNEL_LOCK = threading.Lock()
_TUNNEL_PROC: Optional[subprocess.Popen] = None
_TUNNEL_IP: str = ""
_TUNNEL_PORT: int = 0

DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")
COMFY_PENDING_TTL_SEC = 30 * 60.0  # 30 分钟内挂起任务可断点恢复
_COMFY_PENDING_LOCK = threading.RLock()


def _load_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get_windows_proxy_host_port() -> Optional[Tuple[str, int]]:
    """读取当前 Windows 有效代理（环境变量 / 系统代理 / 常用本地端口兜底）。"""
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        env_p = os.environ.get(k) or ""
        if env_p:
            u = urllib.parse.urlparse(env_p if "://" in env_p else f"http://{env_p}")
            if u.hostname and u.port:
                return (u.hostname, int(u.port))
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled or 0) == 1 and str(server or "").strip():
                s = str(server).strip()
                if "=" in s:
                    for part in s.split(";"):
                        if part.lower().startswith(("https=", "http=")):
                            s = part.split("=", 1)[1].strip()
                            break
                u = urllib.parse.urlparse(s if "://" in s else f"http://{s}")
                if u.hostname and u.port:
                    return (u.hostname, int(u.port))
        except Exception:
            pass
        for port in (7897, 7890, 10809):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.15)
            try:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    return ("127.0.0.1", port)
            except Exception:
                pass
            finally:
                try:
                    s.close()
                except Exception:
                    pass
    return None


def _gcp_opener() -> urllib.request.OpenerDirector:
    hp = get_windows_proxy_host_port()
    if hp:
        purl = f"http://{hp[0]}:{hp[1]}"
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": purl, "https": purl}))
    return urllib.request.build_opener()


def _local_opener() -> urllib.request.OpenerDirector:
    """直连 127.0.0.1，严禁走系统代理。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get_gcp_token(project: str) -> str:
    """通过本地 ADC 刷新 OAuth2 Access Token（走当前代理）。"""
    hp = get_windows_proxy_host_port()
    if hp:
        purl = f"http://{hp[0]}:{hp[1]}"
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ[k] = purl
        for nk in ("NO_PROXY", "no_proxy"):
            cur_np = os.environ.get(nk, "")
            parts = [x.strip() for x in cur_np.split(",") if x.strip()]
            for lp in ("127.0.0.1", "localhost", "::1"):
                if lp not in parts:
                    parts.append(lp)
            os.environ[nk] = ",".join(parts)

    import google.auth
    from google.auth.transport.requests import Request as GoogleAuthRequest

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not creds.valid:
        creds.refresh(GoogleAuthRequest())
    return str(creds.token)


def get_studio_backend(cfg: Optional[Dict[str, Any]] = None) -> str:
    """返回当前启用的云端算力引擎：'colab'（默认，免费吃 Ultra CU）或 'gcp'（原 GCP 虚拟机备用）。"""
    c = _load_cfg(cfg)
    b = str(c.get("studio_backend") or "colab").strip().lower()
    return "gcp" if b == "gcp" else "colab"


def _gcp_params(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    c = _load_cfg(cfg)
    raw_self_st = c.get("gcp_krea2_self_lora_strength")
    raw_shift = c.get("gcp_krea2_shift")
    raw_cfg = c.get("gcp_krea2_cfg")
    return {
        "project": str(c.get("gcp_krea2_project") or DEFAULT_GCP_PROJECT).strip(),
        "zone": str(c.get("gcp_krea2_zone") or DEFAULT_GCP_ZONE).strip(),
        "instance": str(c.get("gcp_krea2_instance") or DEFAULT_GCP_INSTANCE).strip(),
        "ssh_user": str(c.get("gcp_krea2_ssh_user") or DEFAULT_SSH_USER).strip(),
        "ssh_key": str(c.get("gcp_krea2_ssh_key") or DEFAULT_SSH_KEY).strip(),
        "local_port": int(c.get("gcp_krea2_local_port") or DEFAULT_LOCAL_PORT),
        "self_lora": str(c.get("gcp_krea2_self_lora") or "").strip(),
        "self_lora_strength": float(raw_self_st if raw_self_st not in (None, "") else 0.85),
        "self_trigger": str(c.get("gcp_krea2_self_trigger") or "deepseek_whale_girl").strip(),
        "style_loras": c.get("gcp_krea2_style_loras") if isinstance(c.get("gcp_krea2_style_loras"), list) else [],
        "preset": str(c.get("gcp_krea2_preset") or "balanced").strip().lower(),
        "sampler": str(c.get("gcp_krea2_sampler") or "euler").strip(),
        "scheduler": str(c.get("gcp_krea2_scheduler") or "beta").strip(),
        "shift": float(raw_shift if raw_shift not in (None, "") else 4.0),
        "expand": str(c.get("gcp_krea2_expand") or "auto").strip().lower(),
        "steps": int(c.get("gcp_krea2_steps") or 8),
        "cfg_scale": float(raw_cfg if raw_cfg not in (None, "") else 1.0),
    }


def _compute_api(
    method: str,
    path: str,
    project: str,
    *,
    body: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    token = _get_gcp_token(project)
    url = f"https://compute.googleapis.com/compute/v1/{path.lstrip('/')}"
    if body is not None:
        data: Optional[bytes] = json.dumps(body).encode("utf-8")
    else:
        data = b"" if method.upper() == "POST" else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method.upper(),
        headers={
            "Authorization": f"Bearer {token}",
            "x-goog-user-project": project,
            "Content-Type": "application/json",
            "User-Agent": "xiaoxi-gcp-krea2/1.0",
        },
    )
    try:
        with _gcp_opener().open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body_txt = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"GCP Compute API HTTP {e.code}: {body_txt}") from e


def _wait_zone_op(op: Dict[str, Any], project: str, zone: str, timeout_sec: float = 120.0) -> Tuple[bool, str]:
    """轮询 GCP Zone Operation 直至 DONE，返回 (ok, error_summary)。"""
    op_name = str(op.get("name") or "").strip()
    if not op_name:
        return True, ""
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        st = _compute_api("GET", f"projects/{project}/zones/{zone}/operations/{op_name}", project)
        if st.get("status") == "DONE":
            err = st.get("error")
            if err:
                return False, json.dumps(err, ensure_ascii=False)[:400]
            return True, ""
        time.sleep(2.0)
    return False, f"Operation {op_name} timeout"


def set_vm_scheduling(provisioning_model: str, cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """在关机状态下无损切换 SPOT <-> STANDARD 计费模式（不丢磁盘）。"""
    p = _gcp_params(cfg)
    pm = provisioning_model.upper()
    if pm == "SPOT":
        body: Dict[str, Any] = {
            "provisioningModel": "SPOT",
            "preemptible": True,
            "instanceTerminationAction": "STOP",
            "onHostMaintenance": "TERMINATE",
            "automaticRestart": False,
        }
    else:
        body = {
            "provisioningModel": "STANDARD",
            "preemptible": False,
            "instanceTerminationAction": None,
            "onHostMaintenance": "TERMINATE",
            "automaticRestart": False,
        }
    op = _compute_api(
        "POST",
        f"projects/{p['project']}/zones/{p['zone']}/instances/{p['instance']}/setScheduling",
        p["project"],
        body=body,
    )
    return _wait_zone_op(op, p["project"], p["zone"], timeout_sec=60.0)


def get_instance_info(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = _gcp_params(cfg)
    d = _compute_api(
        "GET",
        f"projects/{p['project']}/zones/{p['zone']}/instances/{p['instance']}",
        p["project"],
    )
    nat_ip = ""
    for nic in (d.get("networkInterfaces") or []):
        for ac in (nic.get("accessConfigs") or []):
            if ac.get("natIP"):
                nat_ip = str(ac["natIP"])
                break
        if nat_ip:
            break
    sched = d.get("scheduling") or {}
    return {
        "name": d.get("name") or p["instance"],
        "zone": p["zone"],
        "project": p["project"],
        "status": str(d.get("status") or "UNKNOWN").upper(),
        "nat_ip": nat_ip,
        "machine_type": str(d.get("machineType") or "").split("/")[-1],
        "provisioning_model": str(sched.get("provisioningModel") or "STANDARD").upper(),
    }


def start_vm(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = _gcp_params(cfg)
    return _compute_api(
        "POST",
        f"projects/{p['project']}/zones/{p['zone']}/instances/{p['instance']}/start",
        p["project"],
    )


def stop_vm(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if get_studio_backend(cfg) == "colab":
        import colab_studio as cs
        return cs.stop_session(cfg)
    p = _gcp_params(cfg)
    _close_tunnel()
    return _compute_api(
        "POST",
        f"projects/{p['project']}/zones/{p['zone']}/instances/{p['instance']}/stop",
        p["project"],
    )


_PROGRESS_CB: Optional[Any] = None


def set_progress_callback(cb: Optional[Any]) -> None:
    """可选：注册开机进度回调（观察舱前端展示实时阶段）。"""
    global _PROGRESS_CB
    _PROGRESS_CB = cb
    try:
        import colab_studio as cs
        cs.set_progress_callback(cb)
    except Exception:
        pass


def _progress(msg: str) -> None:
    log.info(msg)
    cb = _PROGRESS_CB
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def _is_capacity_error(err_txt: str) -> bool:
    low = (err_txt or "").lower()
    return "zone_resource_pool_exhausted" in low or "stockout" in low or "resource_availability" in low


def _start_and_confirm(cfg: Optional[Dict[str, Any]], p: Dict[str, Any], *, settle_sec: float = 12.0, timeout_sec: float = 150.0) -> Tuple[str, str]:
    """发起开机并确认稳定 RUNNING。返回 (result, detail)：result ∈ ok / capacity / preempted / error。"""
    op = start_vm(cfg)
    ok, err_txt = _wait_zone_op(op, p["project"], p["zone"], timeout_sec=90.0)
    if not ok:
        return ("capacity" if _is_capacity_error(err_txt) else "error"), err_txt
    t0 = time.time()
    running_since = 0.0
    while time.time() - t0 < timeout_sec:
        info = get_instance_info(cfg)
        st = info["status"]
        if st == "RUNNING" and info["nat_ip"]:
            if not running_since:
                running_since = time.time()
            elif time.time() - running_since >= settle_sec:
                return "ok", info["nat_ip"]
        elif st in ("TERMINATED", "STOPPED", "SUSPENDED") and time.time() - t0 > 2.0:
            return "preempted", st
        time.sleep(2.0)
    return "error", "开机确认超时"


def _hourly_price_hint(machine_type: str, standard: bool = True) -> str:
    mt = (machine_type or "").lower()
    if mt.startswith("g2-standard-4"):
        return "约 $0.85/小时" if standard else "约 $0.30/小时"
    if mt.startswith("g2-standard-8"):
        return "约 $1.00/小时" if standard else "约 $0.35/小时"
    if mt.startswith("g4-standard-48"):
        return "约 $4.5/小时" if standard else "约 $1.8/小时"
    if mt.startswith("g4-"):
        return "约 $2.6/小时" if standard else "约 $0.9/小时"
    return "按需计费" if standard else "Spot 低价"


def ensure_vm_running(cfg: Optional[Dict[str, Any]] = None, timeout_sec: int = 180, prefer: str = "auto") -> Dict[str, Any]:
    """智能唤醒虚机：
    - prefer=auto：尊重虚机当前计费模式（若已是 STANDARD 按需如 xiaoxi-krea2-l4，直接稳定按需开机，绝不擅自切回 Spot；
      若当前是 SPOT，则先 Spot 最多 3 次，失败再自动切 STANDARD）；
    - prefer=spot：只用 Spot；prefer=standard：直接按需稳定开机。
    无论哪种模式都受云端 8 分钟空闲自动关机保护。"""
    t0 = time.time()
    p = _gcp_params(cfg)
    info = get_instance_info(cfg)
    if info["status"] == "RUNNING" and info["nat_ip"]:
        return info

    while info["status"] in ("STOPPING", "STAGING", "PROVISIONING", "SUSPENDING") and (time.time() - t0 < max(timeout_sec, 240)):
        _progress(f"云端实例正处于 {info['status']}，等待状态稳定…")
        time.sleep(3.0)
        info = get_instance_info(cfg)
        if info["status"] == "RUNNING" and info["nat_ip"]:
            return info

    if info["status"] in ("TERMINATED", "STOPPED", "SUSPENDED"):
        mt_label = info.get("machine_type") or "GPU"
        orig_pm = str(info.get("provisioning_model") or "STANDARD").upper()
        pref = (prefer or "auto").lower()
        errors: List[str] = []

        # 仅在明确指定 spot，或 auto 且原实例本身配置为 SPOT 时走 Spot 流程；原实例已是 STANDARD 按需时直接按需开机
        try_spot = (pref == "spot") or (pref == "auto" and orig_pm == "SPOT")
        if try_spot:
            if orig_pm != "SPOT":
                set_vm_scheduling("SPOT", cfg)
            for attempt in range(1, 4):
                _progress(f"🚀 第 {attempt}/3 次尝试以 Spot 低价唤醒 {mt_label}…")
                res, detail = _start_and_confirm(cfg, p)
                if res == "ok":
                    _progress("✅ Spot 实例已稳定运行")
                    return get_instance_info(cfg)
                errors.append(f"Spot#{attempt}: {res} {str(detail)[:120]}")
                if res == "error":
                    break
                _progress("⚠️ Spot 暂时无容量或刚开机即被回收，稍后重试…" if res != "capacity" else "⚠️ Spot 当前缺货…")
                time.sleep(4.0 if res == "preempted" else 2.0)
            if pref == "spot":
                raise RuntimeError("Spot 实例暂时无法稳定开机：" + " | ".join(errors))

        price_hint = _hourly_price_hint(mt_label, standard=True)
        cur = get_instance_info(cfg)
        if cur.get("provisioning_model") != "STANDARD":
            _progress(f"🔁 切换为 STANDARD 按需模式开机（{mt_label}，{price_hint}，闲置自动关机）…")
            ok_sw, err_sw = set_vm_scheduling("STANDARD", cfg)
            if not ok_sw:
                raise RuntimeError(f"切换 STANDARD 模式失败: {err_sw}")

        max_std_attempts = 5
        res, detail = "error", ""
        for attempt in range(1, max_std_attempts + 1):
            if time.time() - t0 >= max(timeout_sec, 180):
                break
            tag = f"（第 {attempt}/{max_std_attempts} 次）" if attempt > 1 else ""
            _progress(f"🚀 正在按需唤醒 {p['instance']}{tag}（{mt_label} · {p['zone']}，{price_hint}，闲置自动关机）…")
            res, detail = _start_and_confirm(cfg, p, settle_sec=6.0)
            if res == "ok":
                _progress(f"✅ {p['instance']}（按需）已稳定运行")
                return get_instance_info(cfg)
            if res != "capacity":
                break
            errors.append(f"STANDARD#{attempt}: capacity")
            if attempt < max_std_attempts:
                _progress(f"⏳ {p['zone']} 高峰期短暂紧张，6 秒后自动重试（{attempt}/{max_std_attempts}）…")
                time.sleep(6.0)

        if orig_pm == "SPOT":
            try:
                set_vm_scheduling("SPOT", cfg)
            except Exception:
                pass
        if "QUOTA_EXCEEDED" in str(detail) or "GPUS_PER_GPU_FAMILY" in str(detail):
            errors.append(f"STANDARD: 该区域按需 GPU 配额不足（{str(detail)[:160]}）")
        else:
            errors.append(f"STANDARD: {res} {str(detail)[:200]}")
        raise RuntimeError(f"{mt_label} 开机失败：" + " | ".join(errors))

    while time.time() - t0 < timeout_sec:
        info = get_instance_info(cfg)
        if info["status"] == "RUNNING" and info["nat_ip"]:
            return info
        time.sleep(2.0)

    raise TimeoutError(f"等待 GCP 虚机开机超时 (当前状态: {info.get('status')})")


def _resolve_memory_home(cfg: Optional[Dict[str, Any]] = None, memory_home: str = "") -> Path:
    if str(memory_home or "").strip():
        return Path(str(memory_home).strip())
    c = _load_cfg(cfg)
    mh = str(c.get("memory_home") or "").strip()
    return Path(mh) if mh else Path(DEFAULT_MEMORY_HOME)


def _comfy_pending_path(*, memory_home: str = "", cfg: Optional[Dict[str, Any]] = None) -> Path:
    return _resolve_memory_home(cfg=cfg, memory_home=memory_home) / "image_studio" / "comfy_pending.json"


def _normalize_comfy_url(comfy_url: str = "", local_port: Optional[int] = None) -> str:
    raw = str(comfy_url or "").strip().rstrip("/")
    if raw:
        return raw
    if local_port:
        return f"http://127.0.0.1:{int(local_port)}"
    return ""


def compute_comfy_fingerprint(
    workflow: Any,
    *,
    prompt_text: str = "",
    seed: Optional[int] = None,
    endpoint: str = "",
) -> str:
    """计算 ComfyUI 任务指纹（SHA-256 of workflow + prompt + seed + endpoint），用于重连后免重复提交。"""
    payload = {
        "workflow": workflow,
        "prompt": str(prompt_text or ""),
        "seed": seed,
        "endpoint": str(endpoint or ""),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _read_pending_jobs_file(path: Path) -> List[Dict[str, Any]]:
    data: Any = None
    try:
        from state_store import safe_read_json

        data = safe_read_json(path, default=None, backup_corrupt=True)
    except Exception:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                data = None
    if isinstance(data, dict) and isinstance(data.get("jobs"), list):
        return [j for j in data["jobs"] if isinstance(j, dict) and j.get("prompt_id")]
    if isinstance(data, list):
        return [j for j in data if isinstance(j, dict) and j.get("prompt_id")]
    return []


def _write_pending_jobs_file(path: Path, jobs: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    payload = {"schema": 1, "updated_at": round(time.time(), 3), "jobs": jobs}
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except (PermissionError, OSError):
                if attempt == 5:
                    raise
                time.sleep(0.025 * (attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def load_pending_comfy_jobs(
    *,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    prune_expired: bool = True,
) -> List[Dict[str, Any]]:
    """读取 <memory_home>/image_studio/comfy_pending.json 中的挂起任务，默认自动清理过期（>=30min）条目。"""
    p = _comfy_pending_path(memory_home=memory_home, cfg=cfg)
    now = time.time()
    with _COMFY_PENDING_LOCK:
        jobs = _read_pending_jobs_file(p)
        if not prune_expired:
            return jobs
        kept = [j for j in jobs if (now - float(j.get("submitted_at") or 0.0)) < COMFY_PENDING_TTL_SEC]
        if len(kept) != len(jobs) and p.is_file():
            try:
                _write_pending_jobs_file(p, kept)
            except Exception as exc:
                log.debug("清理过期 comfy_pending.json 失败: %s", exc)
        return kept


def record_pending_comfy_job(
    prompt_id: str,
    *,
    fingerprint: str = "",
    comfy_url: str = "",
    meta: Optional[Dict[str, Any]] = None,
    submitted_at: Optional[float] = None,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """收到 /prompt 返回的 prompt_id 后立即持久化到 comfy_pending.json，防止中途断连重复扣费/重算。"""
    pid = str(prompt_id or "").strip()
    if not pid:
        raise ValueError("prompt_id must be non-empty")
    now = float(submitted_at) if submitted_at is not None else time.time()
    rec: Dict[str, Any] = {
        "prompt_id": pid,
        "fingerprint": str(fingerprint or "").strip(),
        "comfy_url": _normalize_comfy_url(comfy_url),
        "submitted_at": round(now, 3),
        "meta": dict(meta) if isinstance(meta, dict) else {},
    }
    p = _comfy_pending_path(memory_home=memory_home, cfg=cfg)
    with _COMFY_PENDING_LOCK:
        cur_now = time.time()
        jobs = [
            j
            for j in _read_pending_jobs_file(p)
            if str(j.get("prompt_id") or "") != pid
            and (cur_now - float(j.get("submitted_at") or 0.0)) < COMFY_PENDING_TTL_SEC
        ]
        jobs.insert(0, rec)
        _write_pending_jobs_file(p, jobs[:100])
    return rec


def remove_pending_comfy_job(
    prompt_id: str = "",
    *,
    fingerprint: str = "",
    comfy_url: str = "",
    endpoint: str = "",
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    """按 prompt_id / fingerprint / comfy_url / endpoint 移除已完成、失败或过期的挂起 ComfyUI 任务。"""
    pid = str(prompt_id or "").strip()
    fp = str(fingerprint or "").strip()
    curl = _normalize_comfy_url(comfy_url)
    ep = str(endpoint or "").strip()
    if not (pid or fp or curl or ep):
        return 0
    p = _comfy_pending_path(memory_home=memory_home, cfg=cfg)
    with _COMFY_PENDING_LOCK:
        if not p.is_file():
            return 0
        jobs = _read_pending_jobs_file(p)
        kept: List[Dict[str, Any]] = []
        removed = 0
        for j in jobs:
            match = True
            if pid and str(j.get("prompt_id") or "") != pid:
                match = False
            if fp and str(j.get("fingerprint") or "") != fp:
                match = False
            if curl and _normalize_comfy_url(str(j.get("comfy_url") or "")) != curl:
                match = False
            if ep and str((j.get("meta") or {}).get("endpoint") or "") != ep:
                match = False
            if match:
                removed += 1
            else:
                kept.append(j)
        if removed:
            _write_pending_jobs_file(p, kept)
        return removed


def _comfy_url_get(comfy_url: str, path: str, timeout: float = 15.0) -> Any:
    base = _normalize_comfy_url(comfy_url)
    url = f"{base}/{path.lstrip('/')}"
    parsed = urllib.parse.urlsplit(base)
    host = (parsed.hostname or "").lower()
    opener = _local_opener() if host in ("127.0.0.1", "localhost", "::1") else urllib.request.build_opener()
    with opener.open(url, timeout=timeout) as resp:
        raw = resp.read()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "json" in ctype or (
            path.lstrip("/").startswith(("history", "queue", "system_stats", "object_info"))
            and raw.lstrip().startswith((b"{", b"["))
        ):
            return json.loads(raw.decode("utf-8", errors="replace"))
        return raw


def _extract_first_comfy_image(rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    outputs = rec.get("outputs") if isinstance(rec, dict) else None
    if not isinstance(outputs, dict):
        return None
    for node_out in outputs.values():
        if not isinstance(node_out, dict):
            continue
        imgs = node_out.get("images") or []
        if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
            return imgs[0]
    return None


def _is_prompt_in_comfy_queue(comfy_url: str, prompt_id: str) -> bool:
    try:
        q_state = _comfy_url_get(comfy_url, "/queue", timeout=8.0)
        if not isinstance(q_state, dict):
            return False
        for bucket in ("queue_running", "queue_pending"):
            for item in (q_state.get(bucket) or []):
                if isinstance(item, list) and len(item) >= 2 and str(item[1]) == prompt_id:
                    return True
                if isinstance(item, dict) and str(item.get("prompt_id") or "") == prompt_id:
                    return True
    except Exception:
        pass
    return False


def recover_pending_comfy_job(
    fingerprint: str = "",
    prompt_id: str = "",
    *,
    comfy_url: str = "",
    local_port: Optional[int] = None,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    wait_if_running_sec: float = 0.0,
    min_image_bytes: int = 1,
) -> Optional[Dict[str, Any]]:
    """重连/重试恢复：若同 comfy_url 存在未过期（<30min）的匹配挂起 prompt_id，先查 /history/{prompt_id}。
    若云端已完成则直接下载返回成品图片并移除持久化记录，避免重复提交 ComfyUI 任务。
    """
    fp = str(fingerprint or "").strip()
    pid_req = str(prompt_id or "").strip()
    target_url = _normalize_comfy_url(comfy_url, local_port)
    if not fp and not pid_req:
        return None

    jobs = load_pending_comfy_jobs(memory_home=memory_home, cfg=cfg, prune_expired=True)
    now = time.time()
    matched: Optional[Dict[str, Any]] = None
    for j in jobs:
        if (now - float(j.get("submitted_at") or 0.0)) >= COMFY_PENDING_TTL_SEC:
            continue
        if pid_req and str(j.get("prompt_id") or "") != pid_req:
            continue
        if fp and str(j.get("fingerprint") or "") != fp:
            continue
        j_url = _normalize_comfy_url(str(j.get("comfy_url") or ""))
        if target_url and j_url and j_url != target_url:
            continue
        matched = j
        break

    if matched is None:
        return None

    pid = str(matched["prompt_id"])
    job_url = _normalize_comfy_url(str(matched.get("comfy_url") or target_url))
    if not job_url:
        return None

    def _try_fetch_from_history() -> Tuple[str, Optional[Dict[str, Any]]]:
        """返回 (state, result): state ∈ completed / error / pending / unreachable。"""
        try:
            hist = _comfy_url_get(job_url, f"/history/{pid}", timeout=12.0)
        except Exception as exc:
            log.debug("查询 ComfyUI 挂起任务 /history/%s 失败: %s", pid, exc)
            return "unreachable", None
        if not isinstance(hist, dict) or pid not in hist:
            return "pending", None
        rec = hist[pid] or {}
        status = rec.get("status") or {}
        if status.get("status_str") == "error":
            log.warning("挂起 ComfyUI 任务 %s 已在云端执行报错，清理持久化记录", pid)
            remove_pending_comfy_job(pid, memory_home=memory_home, cfg=cfg)
            return "error", None
        img_meta = _extract_first_comfy_image(rec)
        if not img_meta:
            return "pending", None
        q = urllib.parse.urlencode(
            {
                "filename": img_meta.get("filename", ""),
                "subfolder": img_meta.get("subfolder", ""),
                "type": img_meta.get("type", "output"),
            }
        )
        try:
            img_bytes = _comfy_url_get(job_url, f"/view?{q}", timeout=30.0)
        except Exception as exc:
            log.warning("拉取已完成的挂起任务图片 /view 失败 (%s): %s", pid, exc)
            return "unreachable", None
        if not isinstance(img_bytes, (bytes, bytearray)) or len(img_bytes) < max(1, int(min_image_bytes)):
            log.warning("挂起任务 %s 返回图片为空或过小，清理记录", pid)
            remove_pending_comfy_job(pid, memory_home=memory_home, cfg=cfg)
            return "error", None
        remove_pending_comfy_job(pid, memory_home=memory_home, cfg=cfg)
        return "completed", {
            "ok": True,
            "recovered": True,
            "prompt_id": pid,
            "fingerprint": str(matched.get("fingerprint") or ""),
            "comfy_url": job_url,
            "image_bytes": bytes(img_bytes),
            "image_meta": img_meta,
            "meta": dict(matched.get("meta") or {}) if isinstance(matched.get("meta"), dict) else {},
            "submitted_at": float(matched.get("submitted_at") or 0.0),
        }

    state, res = _try_fetch_from_history()
    if state == "completed":
        return res
    if state in ("error", "unreachable"):
        return None

    # 未在 /history 出现：核对 /queue 是否仍在执行；若既不在 history 也不在 queue，说明云端已丢失，移除陈旧记录
    if not _is_prompt_in_comfy_queue(job_url, pid):
        remove_pending_comfy_job(pid, memory_home=memory_home, cfg=cfg)
        return None

    deadline = time.time() + max(0.0, float(wait_if_running_sec or 0.0))
    while time.time() < deadline:
        time.sleep(1.2)
        state, res = _try_fetch_from_history()
        if state == "completed":
            return res
        if state in ("error", "unreachable"):
            return None
        if not _is_prompt_in_comfy_queue(job_url, pid):
            remove_pending_comfy_job(pid, memory_home=memory_home, cfg=cfg)
            return None
    return None


def _comfy_http_get(local_port: int, path: str, timeout: float = 5.0) -> Any:
    url = f"http://127.0.0.1:{local_port}/{path.lstrip('/')}"
    with _local_opener().open(url, timeout=timeout) as resp:
        raw = resp.read()
        ctype = resp.headers.get("Content-Type") or ""
        if "json" in ctype.lower():
            return json.loads(raw.decode("utf-8", errors="replace"))
        return raw


def _comfy_http_post_json(
    local_port: int,
    path: str,
    payload: Dict[str, Any],
    timeout: float = 20.0,
    *,
    fingerprint: str = "",
    meta: Optional[Dict[str, Any]] = None,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    persist_pending: bool = True,
) -> Dict[str, Any]:
    is_prompt_call = path.lstrip("/").startswith("prompt")
    if is_prompt_call:
        try:
            import colab_studio as cs
            cs.touch_activity()
        except Exception:
            pass
    comfy_url = f"http://127.0.0.1:{local_port}"
    url = f"{comfy_url}/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with _local_opener().open(req, timeout=timeout) as resp:
        result = json.loads(resp.read().decode("utf-8", errors="replace"))
    if is_prompt_call and persist_pending and isinstance(result, dict):
        pid = str(result.get("prompt_id") or "").strip()
        if pid:
            try:
                fp = fingerprint or compute_comfy_fingerprint(
                    payload.get("prompt") if isinstance(payload, dict) else payload,
                    endpoint=comfy_url,
                )
                record_pending_comfy_job(
                    pid,
                    fingerprint=fp,
                    comfy_url=comfy_url,
                    meta=meta,
                    memory_home=memory_home,
                    cfg=cfg,
                )
            except Exception as exc:
                log.debug("持久化 comfy_pending.json 跳过: %s", exc)
    return result


def _is_comfy_healthy(local_port: int) -> bool:
    try:
        data = _comfy_http_get(local_port, "/system_stats", timeout=3.0)
        return isinstance(data, dict) and "system" in data
    except Exception:
        return False


def _close_tunnel() -> None:
    global _TUNNEL_PROC, _TUNNEL_IP, _TUNNEL_PORT
    try:
        import colab_studio as cs
        cs.close_tunnel()
    except Exception:
        pass
    with _TUNNEL_LOCK:
        if _TUNNEL_PROC is not None:
            try:
                _TUNNEL_PROC.terminate()
                _TUNNEL_PROC.wait(timeout=3)
            except Exception:
                try:
                    _TUNNEL_PROC.kill()
                except Exception:
                    pass
            _TUNNEL_PROC = None
            _TUNNEL_IP = ""
            _TUNNEL_PORT = 0


atexit.register(_close_tunnel)


def _ssh_proxy_command_arg() -> List[str]:
    """若本机有 HTTP 代理（如 127.0.0.1:7897），让 ssh 经由内置 CONNECT 桥接，抗丢包不重置。"""
    hp = get_windows_proxy_host_port()
    if not hp:
        return []
    py = sys.executable.replace("\\", "/")
    me = str(Path(__file__).resolve()).replace("\\", "/")
    cmd = f'"{py}" "{me}" _proxy_connect %h %p'
    return ["-o", f"ProxyCommand={cmd}"]


def _pick_free_local_port(preferred: int) -> int:
    """若 preferred 端口已被其他进程占用，自动分配一个本机空闲端口避免隧道冲突。"""
    for port in (preferred, 0):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return int(s.getsockname()[1])
        except OSError:
            continue
        finally:
            s.close()
    return preferred


def ensure_tunnel_and_comfy(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    timeout_sec: int = 180,
    prefer: str = "auto",
    need_video: bool = False,
    gpu_mode: str = "",
) -> Tuple[int, Dict[str, Any], float]:
    """确保云端 GPU（Colab CLI 或 GCP 按需 L4）已开机 + 加密 SSH 隧道就绪 + ComfyUI 健康。
    双向智能兜底：
    - 后端为 colab 且 need_video=False：优先试 Colab（白嫖 CU）；若本进程已有热机 GCP 兜底隧道直接 0 秒复用；
      若 Colab 遇到 503/配额缺卡失败，自动无缝唤醒 GCP 东京按需 L4 (xiaoxi-krea2-l4) 完成出图（8 分钟闲置自动关机）；
    - 后端为 gcp (L4 24GB 专用于生图) 且 need_video=True：自动路由到 Colab 大显存运行 MiniMax H3。"""
    global _TUNNEL_PROC, _TUNNEL_IP, _TUNNEL_PORT
    p = _gcp_params(cfg)
    backend = get_studio_backend(cfg)

    if backend == "colab":
        # 若此前因 Colab 缺卡已自动回退到 GCP L4 且隧道仍热机在线，连续出图直接 0 秒复用，避免重复空等 Colab
        cached_port = _TUNNEL_PORT or p["local_port"]
        if not need_video and _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is None and _is_comfy_healthy(cached_port):
            return cached_port, {"status": "RUNNING", "nat_ip": _TUNNEL_IP or "cached", "backend": "gcp_fallback"}, 0.0

        import colab_studio as cs

        try:
            return cs.ensure_tunnel_and_comfy(
                cfg,
                timeout_sec=max(int(timeout_sec), 480),
                gpu_mode=gpu_mode,
                need_video=need_video,
            )
        except Exception as colab_exc:
            c_raw = _load_cfg(cfg)
            allow_fb = bool(c_raw.get("gcp_fallback_on_colab_fail", True))
            err_l = str(colab_exc).lower()
            is_alloc_err = any(
                k in err_l
                for k in ("503", "412", "分配失败", "service unavailable", "allocation", "timeout", "超时", "unavailable")
            )
            vid_inst = str(c_raw.get("gcp_video_instance") or "").strip()
            vid_zone = str(c_raw.get("gcp_video_zone") or "").strip()
            if need_video:
                if not allow_fb or not vid_inst or not is_alloc_err:
                    raise
                _progress(f"⚠️ Colab 暂缺大显存卡（{str(colab_exc)[:90]}），自动无缝切换至 GCP G4（{vid_inst} · {vid_zone or p['zone']}）兜底…")
                log.warning("Colab 视频分配失败，自动回退 GCP G4 %s (%s): %s", vid_inst, vid_zone, colab_exc)
                cfg = {**c_raw, "gcp_krea2_instance": vid_inst, **({"gcp_krea2_zone": vid_zone} if vid_zone else {})}
                p = _gcp_params(cfg)
            else:
                if not allow_fb or not p.get("instance") or not is_alloc_err:
                    raise
                _progress(f"⚠️ Colab 暂缺卡（{str(colab_exc)[:90]}），自动无缝切换至 GCP 东京按需 L4（{p['instance']}）兜底…")
                log.warning("Colab 分配失败，自动回退 GCP %s: %s", p["instance"], colab_exc)
            # 防双计费：切付费 GCP 虚机前必须先停掉可能已分配成功的 Colab 会话
            try:
                cs.stop_session(cfg)
            except Exception:
                try:
                    cs.close_tunnel()
                except Exception:
                    pass
            # 落入下方 GCP 唤醒 + 隧道逻辑

    if need_video:
        # 检查当前 GCP 实例是否为 L4 (24GB，磁盘仅存 Krea 2 生图模型，无 MiniMax H3)
        is_l4_only = "-l4" in p["instance"].lower()
        if not is_l4_only:
            try:
                is_l4_only = get_instance_info(cfg).get("machine_type", "").lower().startswith("g2-")
            except Exception:
                pass
        if is_l4_only:
            c_raw = _load_cfg(cfg)
            vid_inst = str(c_raw.get("gcp_video_instance") or "").strip()
            vid_zone = str(c_raw.get("gcp_video_zone") or "").strip()
            if vid_inst and vid_inst != p["instance"]:
                _progress(f"🎬 当前 GCP L4 专用于生图，自动切换至 GCP G4（{vid_inst} · {vid_zone or p['zone']}）运行 MiniMax H3…")
                _close_tunnel()
                cfg = {**c_raw, "gcp_krea2_instance": vid_inst, **({"gcp_krea2_zone": vid_zone} if vid_zone else {})}
                p = _gcp_params(cfg)
            else:
                _progress("🎬 当前 GCP L4（24GB）专用于 Krea 2 生图，自动路由 MiniMax H3 视频任务到 Colab 大显存…")
                _close_tunnel()
                import colab_studio as cs

                return cs.ensure_tunnel_and_comfy(
                    cfg,
                    timeout_sec=max(int(timeout_sec), 480),
                    gpu_mode=gpu_mode,
                    need_video=True,
                )

    t0 = time.time()
    local_port = _TUNNEL_PORT or p["local_port"]

    if _is_comfy_healthy(local_port):
        return local_port, {"status": "RUNNING", "nat_ip": _TUNNEL_IP or "cached"}, 0.0

    info = ensure_vm_running(cfg, timeout_sec=timeout_sec, prefer=prefer)
    nat_ip = info["nat_ip"]

    with _TUNNEL_LOCK:
        # 清理本进程内失效或指向旧 IP 的隧道
        if _TUNNEL_PROC is not None and (_TUNNEL_PROC.poll() is not None or _TUNNEL_IP != nat_ip):
            try:
                _TUNNEL_PROC.terminate()
                _TUNNEL_PROC.wait(timeout=2)
            except Exception:
                pass
            _TUNNEL_PROC = None
            _TUNNEL_IP = ""
            _TUNNEL_PORT = 0

        if _TUNNEL_PROC is None:
            local_port = _pick_free_local_port(p["local_port"])
            ssh_cmd = [
                "ssh",
                "-i",
                p["ssh_key"],
                "-N",
                "-L",
                f"127.0.0.1:{local_port}:127.0.0.1:8188",
                "-o",
                "BatchMode=yes",
                "-o",
                "ExitOnForwardFailure=yes",
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                "UserKnownHostsFile=NUL" if os.name == "nt" else "UserKnownHostsFile=/dev/null",
                "-o",
                "ServerAliveInterval=15",
                "-o",
                "ServerAliveCountMax=3",
                "-o",
                "ConnectTimeout=15",
            ] + _ssh_proxy_command_arg() + [f"{p['ssh_user']}@{nat_ip}"]

            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            _TUNNEL_PROC = subprocess.Popen(
                ssh_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            _TUNNEL_IP = nat_ip
            _TUNNEL_PORT = local_port
            log.info("🔐 已建立加密 SSH 隧道 127.0.0.1:%d -> %s:8188", local_port, nat_ip)

    # 等待 SSH 握手 + ComfyUI systemd 服务就绪
    while time.time() - t0 < timeout_sec:
        if _is_comfy_healthy(local_port):
            return local_port, info, round(time.time() - t0, 2)
        with _TUNNEL_LOCK:
            if _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is not None:
                # 虚机刚开机 sshd 可能还没起完，重试拉起隧道
                _TUNNEL_PROC = None
                _TUNNEL_IP = ""
                _TUNNEL_PORT = 0
                break
        time.sleep(2.0)

    # 最多再重连 2 次（处理刚开机 sshd 启动延迟）
    for attempt in range(2):
        if time.time() - t0 >= timeout_sec:
            break
        time.sleep(4.0)
        with _TUNNEL_LOCK:
            if _TUNNEL_PROC is None or _TUNNEL_PROC.poll() is not None:
                local_port = _pick_free_local_port(p["local_port"])
                ssh_cmd = [
                    "ssh",
                    "-i",
                    p["ssh_key"],
                    "-N",
                    "-L",
                    f"127.0.0.1:{local_port}:127.0.0.1:8188",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-o",
                    "StrictHostKeyChecking=no",
                    "-o",
                    "UserKnownHostsFile=NUL" if os.name == "nt" else "UserKnownHostsFile=/dev/null",
                    "-o",
                    "ServerAliveInterval=15",
                    "-o",
                    "ServerAliveCountMax=3",
                    "-o",
                    "ConnectTimeout=15",
                ] + _ssh_proxy_command_arg() + [f"{p['ssh_user']}@{nat_ip}"]
                creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                _TUNNEL_PROC = subprocess.Popen(
                    ssh_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                )
                _TUNNEL_IP = nat_ip
                _TUNNEL_PORT = local_port
        sub_deadline = min(t0 + timeout_sec, time.time() + 45.0)
        while time.time() < sub_deadline:
            if _is_comfy_healthy(local_port):
                return local_port, info, round(time.time() - t0, 2)
            with _TUNNEL_LOCK:
                if _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is not None:
                    _TUNNEL_PROC = None
                    _TUNNEL_PORT = 0
                    break
            time.sleep(2.5)

    raise TimeoutError(f"等待云端 ComfyUI 就绪超时，请检查 {p['instance']} 服务日志")


def list_remote_loras(local_port: int) -> List[str]:
    try:
        info = _comfy_http_get(local_port, "/object_info/LoraLoaderModelOnly", timeout=8.0)
        node = info.get("LoraLoaderModelOnly") or {}
        req = (node.get("input") or {}).get("required") or {}
        ln = req.get("lora_name")
        if isinstance(ln, list) and ln and isinstance(ln[0], list):
            return [str(x) for x in ln[0]]
    except Exception:
        pass
    return []


KREA2_PRESETS: Dict[str, Dict[str, Any]] = {
    "balanced": {
        "sampler": "euler",
        "scheduler": "beta",
        "shift": 4.0,
        "steps": 8,
        "cfg": 1.0,
        "char_strength": 0.85,
        "styles": None,  # 使用 config.json 中的 style_loras
    },
    "clean_char": {
        "sampler": "euler",
        "scheduler": "beta",
        "shift": 4.0,
        "steps": 8,
        "cfg": 1.0,
        "char_strength": 0.90,
        "styles": [{"match": "masterpiece", "strength": 0.35, "trigger": "masterpiece, very aesthetic"}],
    },
    "kazutake_soft": {
        "sampler": "er_sde",
        "scheduler": "beta",
        "shift": 4.0,
        "steps": 9,
        "cfg": 1.0,
        "char_strength": 0.85,
        "styles": [
            {"match": "kazutake", "strength": 0.45, "trigger": "4x0style"},
            {"match": "masterpiece", "strength": 0.40, "trigger": "masterpiece, very aesthetic"},
        ],
    },
    "retro_cel": {
        "sampler": "euler",
        "scheduler": "beta",
        "shift": 2.5,
        "steps": 8,
        "cfg": 1.0,
        "char_strength": 0.82,
        "styles": [{"match": "retroanime", "strength": 0.65, "trigger": ""}],
    },
    "editorial_sharp": {
        "sampler": "res_multistep",
        "scheduler": "beta",
        "shift": 4.0,
        "steps": 9,
        "cfg": 1.0,
        "char_strength": 0.85,
        "styles": [
            {"match": "kazutake", "strength": 0.25, "trigger": "4x0style"},
            {"match": "masterpiece", "strength": 0.50, "trigger": "masterpiece, very aesthetic"},
        ],
    },
}

KNOWN_STYLE_TRIGGERS: Dict[str, str] = {
    "in_real": "Kani2reR",
    "anime_in_real": "Kani2reR",
    "nijisis": "NijiSIS",
    "kazutake": "4x0style",
    "masterpiece": "masterpiece, very aesthetic",
}

TEXTGEN_SYSTEM_PROMPT = (
    "You are a master prompt writer for Krea 2 Turbo anime illustrations. "
    "Expand the user's brief scene into ONE rich, coherent natural-language paragraph (90 to 160 words) "
    "following this exact order: subject pose and expression, concrete outfit and props, framing and camera angle, "
    "foreground/midground/background spatial depth, directional lighting with 2-3 specific palette colors, "
    "and fine surface textures. "
    "Rules: preserve all original subjects, clothes, and actions faithfully; state only what IS visible "
    "(never write negative phrases like 'no watermark' or 'no blur'); avoid generic buzzword piles like '8k, ultra detailed'; "
    "if visible text is requested, wrap it in double quotes and count it ('exactly one'). "
    "Output ONLY the final expanded paragraph with no markdown, bullets, or commentary.\n\nScene brief:\n"
)


def _match_remote_lora(keyword_or_name: str, remote_loras: List[str]) -> Optional[str]:
    q = keyword_or_name.strip()
    if not q:
        return None
    if q in remote_loras:
        return q
    ql = q.lower()
    for nm in remote_loras:
        if ql in nm.lower():
            return nm
    return None


def _infer_trigger(lora_filename: str) -> str:
    # 1) 优先查本地 Civitai 资产目录里登记的官方触发词（小汐从 Civitai 新装的任何 LoRA 都能自动命中！）
    try:
        from civitai_market import load_lora_catalog

        cat = load_lora_catalog()
        entry = cat.get(lora_filename)
        if isinstance(entry, dict):
            trigs = entry.get("triggers") or []
            if isinstance(trigs, list) and trigs:
                return ", ".join(str(x).strip() for x in trigs[:3] if str(x).strip())
    except Exception:
        pass
    low = lora_filename.lower()
    for kw, trig in KNOWN_STYLE_TRIGGERS.items():
        if kw in low:
            return trig
    return ""


def _select_loras(
    remote_loras: List[str],
    *,
    mode: str,
    style: str,
    p: Dict[str, Any],
    preset_cfg: Optional[Dict[str, Any]] = None,
    char_strength: Optional[float] = None,
    loras_override: str = "",
) -> Tuple[List[Tuple[str, float]], List[str]]:
    """根据 mode/style/preset/手动覆盖自动选择云端真实存在的 LoRA 链路，并返回附加画风触发词。"""
    avail_set = set(remote_loras)
    selected: List[Tuple[str, float]] = []
    extra_triggers: List[str] = []

    eff_char_st = float(
        char_strength
        if char_strength is not None
        else (preset_cfg or {}).get("char_strength", p["self_lora_strength"])
    )

    if mode == "self" and eff_char_st > 0.0:
        char_lora = p["self_lora"]
        if char_lora and char_lora in avail_set:
            selected.append((char_lora, eff_char_st))
        else:
            for name in remote_loras:
                low = name.lower()
                if any(k in low for k in ("deepseek", "whale", "dafeiyu", "xiaoxi", "大肥鱼", "鲸")):
                    selected.append((name, eff_char_st))
                    break

    # 若显式传入 --loras "kazutake:0.35,masterpiece:0.45" 或 "none"，优先遵从
    ov = str(loras_override or "").strip()
    if ov:
        if ov.lower() in ("none", "off", "0"):
            return selected, extra_triggers
        for chunk in ov.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if ":" in chunk:
                k, v = chunk.rsplit(":", 1)
                try:
                    st = float(v.strip())
                except Exception:
                    st = 0.40
            else:
                k, st = chunk, 0.40
            matched = _match_remote_lora(k, remote_loras)
            if matched and all(matched != s[0] for s in selected):
                selected.append((matched, st))
                tr = _infer_trigger(matched)
                if tr:
                    extra_triggers.append(tr)
        return selected, extra_triggers

    # 若预设显式定义了画风 LoRA 配方，优先按预设挂载
    preset_styles = (preset_cfg or {}).get("styles")
    if isinstance(preset_styles, list):
        for item in preset_styles:
            matched = _match_remote_lora(str(item.get("match") or item.get("name") or ""), remote_loras)
            if matched and all(matched != s[0] for s in selected):
                selected.append((matched, float(item.get("strength", 0.40))))
                tr = str(item.get("trigger") or _infer_trigger(matched)).strip()
                if tr:
                    extra_triggers.append(tr)
        return selected, extra_triggers

    # 否则使用 config.json 中的 style_loras
    cfg_styles = p.get("style_loras") or []
    for item in cfg_styles:
        if isinstance(item, str) and item in avail_set:
            selected.append((item, 0.45))
        elif isinstance(item, dict):
            nm = str(item.get("name") or "").strip()
            raw_st = item.get("strength")
            st = float(raw_st if raw_st not in (None, "") else 0.45)
            tr = str(item.get("trigger") or "").strip()
            if nm and nm in avail_set and all(nm != s[0] for s in selected):
                selected.append((nm, st))
                if tr:
                    extra_triggers.append(tr)

    if not cfg_styles:
        auto_style_rules = [
            (("anime_in_real", "anime-in-real", "animeinreal", "in_real"), 0.40, "Kani2reR"),
            (("nijisis",), 0.35, "NijiSIS"),
            (("kazutake",), 0.30, "4x0style"),
            (("masterpiece", "aesthetic"), 0.45, "masterpiece, very aesthetic"),
        ]
        matched_auto = False
        for keywords, strength, trig in auto_style_rules:
            for name in remote_loras:
                low = name.lower()
                if any(k in low for k in keywords) and all(name != s[0] for s in selected):
                    selected.append((name, strength))
                    if trig:
                        extra_triggers.append(trig)
                    matched_auto = True
                    break
        if not matched_auto and style == "retro" and "krea2_retroanime.safetensors" in avail_set:
            selected.append(("krea2_retroanime.safetensors", 0.65))

    return selected, extra_triggers


def build_krea2_prompt_parts(
    scene: str,
    *,
    mode: str,
    style: str,
    outfit: str,
    self_trigger: str,
    has_char_lora: bool,
    extra_triggers: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """拆分返回 (trigger_prefix, body_prose)，严格遵循 Krea 2 实测正向描写规律（无否定词污染）。"""
    style_map = {
        "anime": (
            "高精细日系二次元插画风格（Japanese anime illustration），精致干净的线条与通透赛璐璐厚涂结合，"
            "柔和立体的自然光影与细腻发丝高光，浅景深电影感构图，材质细节丰富清晰。"
        ),
        "chibi": (
            "超可爱的二头身 Q 版二次元插画风格（cute chibi anime illustration），圆润软萌比例，"
            "清新明亮的赛璐璐上色与干净轮廓线，温馨可爱的场景细节。"
        ),
        "sketch": (
            "温暖手绘水彩与彩铅插画手账风格（warm anime watercolor sketchbook illustration），"
            "轻盈通透的笔触、细腻纸纹与淡雅日光氛围。"
        ),
        "editorial": (
            "高端时尚编辑主视觉二次元插画风格（editorial anime key visual），精致白垩光与体积光影，"
            "鲜明的前景中景背景五层空间层次与服饰材质对比，克制高级的配色。"
        ),
        "retro": (
            "90 年代经典日本赛璐璐动画电影风格（1990s retro cel anime illustration），"
            "手绘水彩背景、细腻胶片颗粒与温暖怀旧色温。"
        ),
    }
    style_desc = style_map.get(style, style_map["anime"])
    trig_parts: List[str] = []

    eff_outfit = str(outfit or "auto").strip().lower()
    if eff_outfit == "auto":
        if any(k in scene for k in ("女仆", "围裙", "maid")):
            eff_outfit = "maid"
        elif any(k in scene for k in ("原版", "白裙", "礼服", "连衣裙")):
            eff_outfit = "original"
        else:
            eff_outfit = "casual"

    if mode == "self":
        if has_char_lora and self_trigger:
            trig_parts.append(self_trigger)
            if eff_outfit == "maid":
                trig_parts.append("deepseek_maid_outfit")
            elif eff_outfit == "original":
                trig_parts.append("deepseek_original_outfit")
        for t in (extra_triggers or []):
            if t:
                trig_parts.append(t)

        outfit_hint = ""
        if eff_outfit == "maid":
            outfit_hint = "身穿深蓝色精致女仆裙与白色荷叶边围裙（带蓝色小鲸鱼徽章）。"
        elif eff_outfit == "original":
            outfit_hint = "身穿蓝白蕾丝露肩连衣裙与蓝色丝带配饰。"

        char_desc = (
            "画面主角是一位可爱的蓝发二次元少女（大肥鱼小汐）：柔顺的渐变深海蓝长卷发、头顶一根俏皮的弧形呆毛、"
            "头侧一对深蓝色带星云点缀的鲸鱼鳍耳朵并别着精致小蓝蝴蝶结、明亮灵动的海洋蓝大眼睛，身后可见一条深蓝色带星光纹路的鲸鱼尾巴。"
            f"{outfit_hint}"
        )
        body = f"{char_desc}\n画面场景：{scene}\n画风与光影：{style_desc}"
    else:
        for t in (extra_triggers or []):
            if t:
                trig_parts.append(t)
        body = f"{scene}\n画风与光影：{style_desc}"

    prefix = ", ".join(trig_parts).strip()
    return prefix, body


def load_editorial_motifs() -> List[Dict[str, Any]]:
    """读取本地缓存的 553 套 Comfyui-K2-Editorial 白垩光母题索引（零延迟、免唤醒 GPU）。"""
    if not MOTIFS_INDEX_PATH.is_file():
        return []
    try:
        data = json.loads(MOTIFS_INDEX_PATH.read_text(encoding="utf-8"))
        rows = data.get("motifs") if isinstance(data, dict) else []
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def search_editorial_motifs(query: str = "", *, branch: str = "", limit: int = 24) -> List[Dict[str, Any]]:
    """按中文名/英文 ID/标签/分类检索白垩光母题库。"""
    motifs = load_editorial_motifs()
    br = str(branch or "").strip().lower()
    if br:
        motifs = [m for m in motifs if str(m.get("branch") or "").lower() == br]
    q = str(query or "").strip().lower()
    if q and q not in ("*", "all", "random", "随机"):
        hits: List[Dict[str, Any]] = []
        for m in motifs:
            hay = " ".join(
                [
                    str(m.get("id") or ""),
                    str(m.get("zh") or ""),
                    str(m.get("branch") or ""),
                    str(m.get("genre") or ""),
                    " ".join(str(t) for t in (m.get("tags") or [])),
                ]
            ).lower()
            if q in hay:
                hits.append(m)
        motifs = hits
    return motifs[: max(1, int(limit))]


def resolve_editorial_motif(motif_spec: str, *, branch: str = "") -> Optional[Dict[str, Any]]:
    """将母题 ID、中文名关键词或 'random' 解析为精确的白垩光母题条目。"""
    spec = str(motif_spec or "").strip()
    if not spec:
        return None
    motifs = load_editorial_motifs()
    if not motifs:
        return {"id": spec, "zh": spec, "branch": branch or "scene", "aspect": "16:9"}

    br = str(branch or "").strip().lower()
    pool = [m for m in motifs if (not br or str(m.get("branch") or "").lower() == br)] or motifs
    sl = spec.lower()

    if sl in ("random", "随机", "any"):
        return random.choice(pool)
    # 1) 精确匹配 id 或中文名
    for m in pool:
        if str(m.get("id") or "").lower() == sl or str(m.get("zh") or "").lower() == sl:
            return m
    # 2) 模糊子串匹配（id/zh/genre/tags）
    matched = search_editorial_motifs(spec, branch=br, limit=10)
    if matched:
        return matched[0]
    if br:
        matched = search_editorial_motifs(spec, branch="", limit=10)
        if matched:
            return matched[0]
    return random.choice(pool)


def build_krea2_workflow(
    trigger_prefix: str,
    body_prose: str,
    *,
    width: int,
    height: int,
    loras: List[Tuple[str, float]],
    steps: int = 8,
    cfg_scale: float = 1.0,
    sampler_name: str = "euler",
    scheduler: str = "beta",
    shift: float = 4.0,
    use_text_generate: bool = False,
    editorial_motif: str = "",
    editorial_char: str = "xiaoxi",
    editorial_aspect: str = "16:9",
    editorial_text: str = "",
    editorial_no_text: bool = False,
    refine_denoise: float = 0.0,
    seed: Optional[int] = None,
) -> Tuple[Dict[str, Any], int]:
    """组装进阶 ComfyUI Krea-2 Turbo API 工作流（含 AuraFlow Shift + 可选 K2-Editorial 553 白垩光母题节点 / GPU 免费 TextGenerate）。"""
    used_seed = int(seed) if seed is not None else random.randint(1, 2**50)
    wf: Dict[str, Any] = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {
                "unet_name": "krea2_turbo_fp8_scaled.safetensors",
                "weight_dtype": "default",
            },
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "qwen3vl_4b_fp8_scaled.safetensors",
                "type": "krea2",
                "device": "default",
            },
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {
                "vae_name": "qwen_image_vae.safetensors",
            },
        },
    }

    model_ref: List[Any] = ["1", 0]
    next_id = 10
    for lora_name, strength in loras:
        nid = str(next_id)
        next_id += 1
        wf[nid] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": model_ref,
                "lora_name": lora_name,
                "strength_model": round(float(strength), 3),
            },
        }
        model_ref = [nid, 0]

    # AuraFlow Shift 旋钮：4.0 二次元最细腻流畅；1.15 浓墨紧凑/写实
    if shift and float(shift) > 0.0:
        wf["30"] = {
            "class_type": "ModelSamplingAuraFlow",
            "inputs": {
                "model": model_ref,
                "shift": round(float(shift), 2),
            },
        }
        model_ref = ["30", 0]

    # 路径 A：白垩光官方节点 K2EditorialBuilder（553 母题长文装配 + 自动前置大肥鱼/画风触发词）
    if editorial_motif:
        k2_aspect = editorial_aspect if editorial_aspect in ("16:9", "3:2", "4:3", "1:1", "4:5", "3:4", "2:3", "9:16") else "16:9"
        wf["50"] = {
            "class_type": "K2EditorialBuilder",
            "inputs": {
                "随机种子": int(used_seed % 0xFFFFFFFF),
                "每次重随机": False,
                "角色": str(editorial_char or "xiaoxi"),
                "母题": str(editorial_motif),
                "画幅": k2_aspect,
                "服装": "自动（跟随母题）",
                "单品": "",
                "覆盖提示词": "",
                "画面英文文字": str(editorial_text or ""),
                "画面不显示英文": bool(editorial_no_text),
                "画面文字模式": "只留主标题" if str(editorial_text or "").strip() else "全部替换",
                "角色随机池": "关闭",
                "角色随机作品": "",
                "场景随机池": "关闭",
            },
        }
        if trigger_prefix:
            wf["51"] = {
                "class_type": "StringConcatenate",
                "inputs": {
                    "string_a": trigger_prefix,
                    "string_b": ["50", 0],
                    "delimiter": ", ",
                },
            }
            prompt_ref: Any = ["51", 0]
        else:
            prompt_ref = ["50", 0]
    # 路径 B：显存内 Qwen3-VL 4B 免费自动扩写简短描述，并保留触发词前缀
    elif use_text_generate:
        wf["40"] = {
            "class_type": "TextGenerate",
            "inputs": {
                "clip": ["2", 0],
                "prompt": TEXTGEN_SYSTEM_PROMPT + body_prose,
                "max_length": 360,
                "sampling_mode": "on",
                "sampling_mode.temperature": 0.65,
                "sampling_mode.top_k": 64,
                "sampling_mode.top_p": 0.95,
                "sampling_mode.min_p": 0.05,
                "sampling_mode.repetition_penalty": 1.05,
                "sampling_mode.seed": used_seed,
                "sampling_mode.presence_penalty": 0.0,
                "thinking": False,
                "use_default_template": True,
            },
        }
        if trigger_prefix:
            wf["41"] = {
                "class_type": "StringConcatenate",
                "inputs": {
                    "string_a": trigger_prefix,
                    "string_b": ["40", 0],
                    "delimiter": ", ",
                },
            }
            prompt_ref = ["41", 0]
        else:
            prompt_ref = ["40", 0]
    else:
        prompt_ref = f"{trigger_prefix}, {body_prose}" if trigger_prefix else body_prose

    wf["4"] = {
        "class_type": "CLIPTextEncode",
        "inputs": {
            "clip": ["2", 0],
            "text": prompt_ref,
        },
    }
    wf["5"] = {
        "class_type": "ConditioningZeroOut",
        "inputs": {
            "conditioning": ["4", 0],
        },
    }
    wf["6"] = {
        "class_type": "EmptyLatentImage",
        "inputs": {
            "width": int(width),
            "height": int(height),
            "batch_size": 1,
        },
    }
    wf["7"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": model_ref,
            "positive": ["4", 0],
            "negative": ["5", 0],
            "latent_image": ["6", 0],
            "seed": used_seed,
            "steps": max(4, min(20, int(steps))),
            "cfg": float(cfg_scale),
            "sampler_name": str(sampler_name or "euler"),
            "scheduler": str(scheduler or "beta"),
            "denoise": 1.0,
        },
    }
    latent_out: List[Any] = ["7", 0]
    # 焚诀二：可选二段低重绘潜空间精修（RES4LYF res_multistep / 4步 / denoise 0.22-0.35 拉满发丝与材质锐度）
    ref_d = float(refine_denoise or 0.0)
    if 0.10 <= ref_d <= 0.50:
        wf["70"] = {
            "class_type": "KSampler",
            "inputs": {
                "model": model_ref,
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["7", 0],
                "seed": used_seed + 1,
                "steps": 4,
                "cfg": 1.0,
                "sampler_name": "res_multistep",
                "scheduler": "beta",
                "denoise": round(ref_d, 2),
            },
        }
        latent_out = ["70", 0]
    wf["8"] = {
        "class_type": "VAEDecode",
        "inputs": {
            "samples": latent_out,
            "vae": ["3", 0],
        },
    }
    wf["9"] = {
        "class_type": "SaveImage",
        "inputs": {
            "images": ["8", 0],
            "filename_prefix": "xiaoxi_krea2",
        },
    }
    return wf, used_seed


def generate_krea2_image(
    scene: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    mode: str = "self",
    style: str = "anime",
    outfit: str = "auto",
    aspect_ratio: str = "1:1",
    preset: str = "",
    sampler: str = "",
    scheduler: str = "",
    shift: Optional[float] = None,
    steps: Optional[int] = None,
    cfg_scale: Optional[float] = None,
    char_strength: Optional[float] = None,
    loras_override: str = "",
    expand: str = "",
    editorial_motif: str = "",
    editorial_branch: str = "",
    editorial_text: str = "",
    editorial_no_text: bool = False,
    refine_denoise: float = 0.0,
    seed: Optional[int] = None,
    gen_timeout_sec: int = 240,
    memory_home: str = "",
) -> Dict[str, Any]:
    """端到端唤醒 Spot/Standard L4 -> 提交进阶 Krea 2 Turbo 工作流（含白垩光 553 母题引擎）-> 下载 PNG 字节。"""
    p = _gcp_params(cfg)
    motif_obj = resolve_editorial_motif(editorial_motif, branch=editorial_branch) if str(editorial_motif or "").strip() else None

    eff_preset_name = str(preset or p["preset"] or "balanced").strip().lower()
    if motif_obj and not preset:
        eff_preset_name = "editorial_sharp"
    elif style == "retro" and not preset:
        eff_preset_name = "retro_cel"
    elif style == "editorial" and not preset:
        eff_preset_name = "editorial_sharp"
    preset_cfg = KREA2_PRESETS.get(eff_preset_name) or KREA2_PRESETS["balanced"]

    eff_sampler = str(sampler or preset_cfg.get("sampler") or p["sampler"] or "euler").strip()
    eff_scheduler = str(scheduler or preset_cfg.get("scheduler") or p["scheduler"] or "beta").strip()
    eff_shift = float(shift if shift is not None else preset_cfg.get("shift", p["shift"]))
    eff_steps = int(steps if steps is not None else preset_cfg.get("steps", p["steps"]))
    eff_cfg = float(cfg_scale if cfg_scale is not None else preset_cfg.get("cfg", p["cfg_scale"]))
    eff_expand_mode = str(expand or p["expand"] or "auto").strip().lower()
    use_text_gen = (not motif_obj) and ((eff_expand_mode == "on") or (eff_expand_mode == "auto" and len(scene.strip()) < 85))

    local_port, vm_info, wake_sec = ensure_tunnel_and_comfy(cfg, timeout_sec=180)
    remote_loras = list_remote_loras(local_port)
    selected_loras, extra_triggers = _select_loras(
        remote_loras,
        mode=mode,
        style=style,
        p=p,
        preset_cfg=preset_cfg,
        char_strength=char_strength,
        loras_override=loras_override,
    )
    has_char_lora = mode == "self" and any(
        any(k in nm.lower() for k in ("deepseek", "whale", "dafeiyu", "xiaoxi", "大肥鱼", "鲸"))
        or (p["self_lora"] and nm == p["self_lora"])
        for nm, _ in selected_loras
    )

    # 若走白垩光母题且调用方没指定特殊画幅，优先自动对齐母题推荐画幅（含 landscape/portrait/square 别名映射）
    ar_alias = {"landscape": "16:9", "portrait": "2:3", "square": "1:1", "wide": "16:9", "tall": "9:16"}
    eff_ar = str(aspect_ratio or "").strip().lower()
    if motif_obj and (not eff_ar or eff_ar == "auto"):
        raw_m_ar = str(motif_obj.get("aspect") or "16:9").strip().lower()
        eff_ar = ar_alias.get(raw_m_ar, raw_m_ar)
    else:
        eff_ar = ar_alias.get(eff_ar, eff_ar)
    if not eff_ar or eff_ar == "auto":
        eff_ar = "1:1"
    width, height = ASPECT_DIMENSIONS.get(eff_ar, (1024, 1024))

    trigger_prefix, body_prose = build_krea2_prompt_parts(
        scene,
        mode=mode,
        style=style,
        outfit=outfit,
        self_trigger=p["self_trigger"],
        has_char_lora=has_char_lora,
        extra_triggers=extra_triggers,
    )
    wf, used_seed = build_krea2_workflow(
        trigger_prefix,
        body_prose,
        width=width,
        height=height,
        loras=selected_loras,
        steps=eff_steps,
        cfg_scale=eff_cfg,
        sampler_name=eff_sampler,
        scheduler=eff_scheduler,
        shift=eff_shift,
        use_text_generate=use_text_gen,
        editorial_motif=motif_obj["id"] if motif_obj else "",
        editorial_char="xiaoxi" if mode == "self" else "miku",
        editorial_aspect=eff_ar,
        editorial_text=editorial_text,
        editorial_no_text=editorial_no_text,
        refine_denoise=refine_denoise,
        seed=seed,
    )

    t_gen = time.time()
    client_id = uuid.uuid4().hex[:12]
    prompt_text_full = f"{trigger_prefix}, {body_prose}" if trigger_prefix else body_prose
    comfy_url = f"http://127.0.0.1:{local_port}"
    endpoint_id = str(vm_info.get("endpoint") or vm_info.get("nat_ip") or "")
    job_fingerprint = compute_comfy_fingerprint(
        wf,
        prompt_text=prompt_text_full,
        seed=used_seed,
        endpoint=endpoint_id,
    )
    job_meta: Dict[str, Any] = {
        "endpoint": endpoint_id,
        "seed": used_seed,
        "model": "krea2-turbo-fp8",
        "preset": eff_preset_name,
        "scene": str(scene or "")[:160],
    }

    # 提交前先检查是否存在未过期（<30min）的同指纹挂起任务，若已完成直接拉取结果避免重复生图
    recovered = recover_pending_comfy_job(
        fingerprint=job_fingerprint,
        comfy_url=comfy_url,
        memory_home=memory_home,
        cfg=cfg,
        wait_if_running_sec=min(float(gen_timeout_sec), 60.0),
        min_image_bytes=5000,
    )
    if recovered and recovered.get("ok") and recovered.get("image_bytes"):
        log.info("♻️ 命中未过期 ComfyUI 挂起任务 %s，已直接拉取完成图片免重复提交", recovered["prompt_id"])
        gen_sec = round(time.time() - t_gen, 2)
        return {
            "ok": True,
            "recovered": True,
            "prompt_id": recovered["prompt_id"],
            "image_bytes": bytes(recovered["image_bytes"]),
            "mime": "image/png",
            "model": "krea2-turbo-fp8",
            "preset": eff_preset_name,
            "sampler": eff_sampler,
            "scheduler": eff_scheduler,
            "shift": eff_shift,
            "steps": eff_steps,
            "cfg": eff_cfg,
            "outfit": outfit,
            "expanded": use_text_gen,
            "editorial_motif": motif_obj["id"] if motif_obj else "",
            "editorial_motif_zh": motif_obj["zh"] if motif_obj else "",
            "refine_denoise": round(float(refine_denoise or 0.0), 2),
            "seed": used_seed,
            "width": width,
            "height": height,
            "wake_sec": wake_sec,
            "gen_sec": gen_sec,
            "elapsed_sec": round(wake_sec + gen_sec, 2),
            "loras_used": [{"name": n, "strength": s} for n, s in selected_loras],
            "has_char_lora": has_char_lora,
            "nat_ip": vm_info.get("nat_ip", ""),
            "prompt_text": prompt_text_full,
            "workflow_api": wf,
        }

    try:
        resp = _comfy_http_post_json(
            local_port,
            "/prompt",
            {"prompt": wf, "client_id": client_id},
            timeout=20.0,
            fingerprint=job_fingerprint,
            meta=job_meta,
            memory_home=memory_home,
            cfg=cfg,
        )
    except urllib.error.HTTPError as he:
        # 若 TextGenerate V3 参数不兼容或采样器不存在，自动降级为直出提示词重试，保证永不翻车
        err_body = he.read().decode("utf-8", errors="replace")[:400]
        if use_text_gen:
            log.warning("TextGenerate 节点提交异常，自动降级为直出提示词重试: %s", err_body[:160])
            use_text_gen = False
            wf, used_seed = build_krea2_workflow(
                trigger_prefix,
                body_prose,
                width=width,
                height=height,
                loras=selected_loras,
                steps=eff_steps,
                cfg_scale=eff_cfg,
                sampler_name=eff_sampler,
                scheduler=eff_scheduler,
                shift=eff_shift,
                use_text_generate=False,
                refine_denoise=refine_denoise,
                seed=used_seed,
            )
            job_fingerprint = compute_comfy_fingerprint(
                wf,
                prompt_text=prompt_text_full,
                seed=used_seed,
                endpoint=endpoint_id,
            )
            resp = _comfy_http_post_json(
                local_port,
                "/prompt",
                {"prompt": wf, "client_id": client_id},
                timeout=20.0,
                fingerprint=job_fingerprint,
                meta=job_meta,
                memory_home=memory_home,
                cfg=cfg,
            )
        else:
            raise RuntimeError(f"ComfyUI /prompt HTTP {he.code}: {err_body}") from he
    prompt_id = str(resp.get("prompt_id") or "").strip()
    if not prompt_id:
        raise RuntimeError(f"ComfyUI 拒绝提交工作流: {resp}")

    img_meta: Optional[Dict[str, Any]] = None
    poll_errors = 0
    resubmitted = False
    cur_nat_ip = str(vm_info.get("nat_ip") or "")
    while time.time() - t_gen < gen_timeout_sec:
        try:
            hist = _comfy_http_get(local_port, f"/history/{prompt_id}", timeout=15.0)
            poll_errors = 0
        except Exception as poll_exc:
            poll_errors += 1
            log.warning("轮询 ComfyUI /history 临时波动 (#%d): %s", poll_errors, str(poll_exc)[:120])
            if poll_errors >= 3:
                try:
                    _close_tunnel()
                    local_port, new_vm_info, _ = ensure_tunnel_and_comfy(cfg, timeout_sec=150)
                    poll_errors = 0
                    new_ip = str(new_vm_info.get("nat_ip") or "")
                    # 若 Spot 虚机中途被抢占并重启换了新 IP，自动重交一次工作流
                    if not resubmitted and ((new_ip and cur_nat_ip and new_ip != cur_nat_ip) or True):
                        q_state = _comfy_http_get(local_port, "/queue", timeout=8.0) or {}
                        h_chk = _comfy_http_get(local_port, f"/history/{prompt_id}", timeout=8.0) or {}
                        in_q = prompt_id in json.dumps(q_state)
                        if not in_q and prompt_id not in h_chk:
                            remove_pending_comfy_job(prompt_id, memory_home=memory_home, cfg=cfg)
                            log.warning("🔄 检测到云端重启丢失旧队列，自动重新提交 Krea 2 任务...")
                            new_ep = str(new_vm_info.get("endpoint") or new_ip or endpoint_id)
                            job_meta["endpoint"] = new_ep
                            job_fingerprint = compute_comfy_fingerprint(
                                wf,
                                prompt_text=prompt_text_full,
                                seed=used_seed,
                                endpoint=new_ep,
                            )
                            r2 = _comfy_http_post_json(
                                local_port,
                                "/prompt",
                                {"prompt": wf, "client_id": client_id},
                                timeout=20.0,
                                fingerprint=job_fingerprint,
                                meta=job_meta,
                                memory_home=memory_home,
                                cfg=cfg,
                            )
                            new_pid = str(r2.get("prompt_id") or "").strip()
                            if new_pid:
                                prompt_id = new_pid
                                cur_nat_ip = new_ip or cur_nat_ip
                                resubmitted = True
                                t_gen = time.time()
                except Exception as rec_exc:
                    log.warning("隧道/虚机重连尝试未就绪: %s", str(rec_exc)[:140])
            time.sleep(2.5)
            continue
        if isinstance(hist, dict) and prompt_id in hist:
            rec = hist[prompt_id] or {}
            status = rec.get("status") or {}
            if status.get("status_str") == "error":
                remove_pending_comfy_job(prompt_id, memory_home=memory_home, cfg=cfg)
                raise RuntimeError(f"ComfyUI 执行出错: {json.dumps(status, ensure_ascii=False)[:300]}")
            outputs = rec.get("outputs") or {}
            for node_out in outputs.values():
                imgs = node_out.get("images") or []
                if imgs:
                    img_meta = imgs[0]
                    break
            if img_meta:
                break
        time.sleep(1.5)

    if not img_meta:
        raise TimeoutError(f"Krea 2 出图等待超时 ({gen_timeout_sec}s)")

    q = urllib.parse.urlencode(
        {
            "filename": img_meta.get("filename", ""),
            "subfolder": img_meta.get("subfolder", ""),
            "type": img_meta.get("type", "output"),
        }
    )
    img_bytes = _comfy_http_get(local_port, f"/view?{q}", timeout=30.0)
    if not isinstance(img_bytes, (bytes, bytearray)) or len(img_bytes) < 5000:
        remove_pending_comfy_job(prompt_id, memory_home=memory_home, cfg=cfg)
        raise RuntimeError("从 ComfyUI 下载图片字节失败或为空")

    remove_pending_comfy_job(prompt_id, memory_home=memory_home, cfg=cfg)
    gen_sec = round(time.time() - t_gen, 2)
    return {
        "ok": True,
        "recovered": False,
        "prompt_id": prompt_id,
        "image_bytes": bytes(img_bytes),
        "mime": "image/png",
        "model": "krea2-turbo-fp8",
        "preset": eff_preset_name,
        "sampler": eff_sampler,
        "scheduler": eff_scheduler,
        "shift": eff_shift,
        "steps": eff_steps,
        "cfg": eff_cfg,
        "outfit": outfit,
        "expanded": use_text_gen,
        "editorial_motif": motif_obj["id"] if motif_obj else "",
        "editorial_motif_zh": motif_obj["zh"] if motif_obj else "",
        "refine_denoise": round(float(refine_denoise or 0.0), 2),
        "seed": used_seed,
        "width": width,
        "height": height,
        "wake_sec": wake_sec,
        "gen_sec": gen_sec,
        "elapsed_sec": round(wake_sec + gen_sec, 2),
        "loras_used": [{"name": n, "strength": s} for n, s in selected_loras],
        "has_char_lora": has_char_lora,
        "nat_ip": vm_info.get("nat_ip", ""),
        "prompt_text": prompt_text_full,
        "workflow_api": wf,
    }


def upload_lora_to_vm(local_file: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """一键把本地 .safetensors LoRA 上传到云端 /opt/ComfyUI/models/loras/。"""
    src = Path(local_file).expanduser().resolve()
    if not src.is_file():
        return {"ok": False, "error": f"找不到本地文件: {src}"}
    if src.suffix.lower() != ".safetensors":
        return {"ok": False, "error": f"仅允许上传 .safetensors LoRA 文件: {src.name}"}
    safe_name = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", src.name).strip(".")
    if not safe_name.lower().endswith(".safetensors"):
        safe_name += ".safetensors"
    if not re.fullmatch(r"[A-Za-z0-9._\-\u4e00-\u9fff]{1,180}", safe_name) or safe_name in (".", ".."):
        return {"ok": False, "error": f"非法的 LoRA 文件名: {src.name}"}
    p = _gcp_params(cfg)
    info = ensure_vm_running(cfg, timeout_sec=180)
    nat_ip = info["nat_ip"]
    remote_path = f"/opt/ComfyUI/models/loras/{safe_name}"
    cmd = [
        "scp",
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
    ] + _ssh_proxy_command_arg() + [str(src), f"{p['ssh_user']}@{nat_ip}:{remote_path}"]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if res.returncode != 0:
        return {"ok": False, "error": (res.stderr or res.stdout or "scp failed").strip()[:300]}
    return {
        "ok": True,
        "filename": safe_name,
        "size_mb": round(src.stat().st_size / 1e6, 2),
        "remote_path": remote_path,
        "nat_ip": nat_ip,
    }


def _run_proxy_connect(target_host: str, target_port: int) -> int:
    """供 OpenSSH ProxyCommand 调用的极简 HTTP CONNECT 隧道中继。"""
    if (
        not target_host
        or re.search(r"[\r\n\s\x00-\x1f]", target_host)
        or not (1 <= int(target_port) <= 65535)
    ):
        sys.stderr.write("Invalid proxy CONNECT target\n")
        return 1
    hp = get_windows_proxy_host_port()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(20.0)
    if hp:
        sock.connect(hp)
        req = (
            f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
            f"Host: {target_host}:{target_port}\r\n"
            f"Proxy-Connection: Keep-Alive\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                return 1
            buf += chunk
            if len(buf) > 16384:
                sys.stderr.write("Proxy CONNECT response header exceeded 16KB limit\n")
                return 1
        first_line = buf.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        if " 200 " not in first_line:
            sys.stderr.write(f"Proxy CONNECT failed: {first_line}\n")
            return 1
        rest = buf.split(b"\r\n\r\n", 1)[1]
        if rest:
            sys.stdout.buffer.write(rest)
            sys.stdout.buffer.flush()
    else:
        sock.connect((target_host, int(target_port)))

    sock.settimeout(None)
    stop = threading.Event()

    def stdin_to_sock() -> None:
        try:
            while not stop.is_set():
                data = sys.stdin.buffer.read1(16384)
                if not data:
                    break
                sock.sendall(data)
        except Exception:
            pass
        finally:
            stop.set()
            try:
                sock.shutdown(socket.SHUT_WR)
            except Exception:
                pass

    def sock_to_stdout() -> None:
        try:
            while not stop.is_set():
                data = sock.recv(16384)
                if not data:
                    break
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
        except Exception:
            pass
        finally:
            stop.set()

    t1 = threading.Thread(target=stdin_to_sock, daemon=True)
    t2 = threading.Thread(target=sock_to_stdout, daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    sock.close()
    return 0


def main() -> int:
    if len(sys.argv) >= 4 and sys.argv[1] == "_proxy_connect":
        return _run_proxy_connect(sys.argv[2], int(sys.argv[3]))

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="GCP Spot L4 ComfyUI Krea-2 控制工具")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="查看虚机状态与隧道健康")
    sub.add_parser("start", help="唤醒虚机并打通本地 18188 隧道（供浏览器打开 WebUI）")
    sub.add_parser("stop", help="立刻关机停费")
    up = sub.add_parser("upload-lora", help="上传本地 LoRA (.safetensors) 到云端")
    up.add_argument("path")
    ts = sub.add_parser("test", help="实测 Krea-2 出图并保存")
    ts.add_argument("prompt")
    ts.add_argument("--mode", default="self", choices=["self", "free"])
    ts.add_argument("--style", default="anime")
    ts.add_argument("--ar", default="1:1")
    ts.add_argument("--out", default="")

    args = ap.parse_args()
    if args.cmd == "status":
        info = get_instance_info()
        p = _gcp_params()
        healthy = _is_comfy_healthy(p["local_port"])
        loras = list_remote_loras(p["local_port"]) if healthy else []
        print(json.dumps({**info, "tunnel_port": p["local_port"], "comfy_healthy": healthy, "loras": loras}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "start":
        port, info, wake_sec = ensure_tunnel_and_comfy()
        loras = list_remote_loras(port)
        print(json.dumps({"ok": True, "webui_url": f"http://127.0.0.1:{port}", "wake_sec": wake_sec, "vm": info, "loras": loras}, ensure_ascii=False, indent=2))
        print(f"\nComfyUI WebUI 已就绪: http://127.0.0.1:{port} (按 Ctrl+C 关闭本地隧道，云端闲置 8 分钟自动关机)")
        try:
            while True:
                time.sleep(5)
        except KeyboardInterrupt:
            _close_tunnel()
        return 0
    if args.cmd == "stop":
        stop_vm()
        print("已发送关机指令。")
        return 0
    if args.cmd == "upload-lora":
        print(json.dumps(upload_lora_to_vm(args.path), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "test":
        res = generate_krea2_image(args.prompt, mode=args.mode, style=args.style, aspect_ratio=args.ar)
        img_bytes = res.pop("image_bytes")
        try:
            import media_library as ml

            ent = ml.save_image(img_bytes, ml.meta_from_krea2_result(res, scene=args.prompt, source="cli"))
            res["media_id"] = ent.get("id")
            res["library_path"] = ent.get("path")
        except Exception as lib_exc:
            log.warning("写入统一作品库失败: %s", lib_exc)
        out = Path(args.out) if args.out else None
        if out:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(img_bytes)
            res["saved_path"] = str(out)
        res.pop("workflow_api", None)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
