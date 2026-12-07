#!/usr/bin/env python3
"""Google Colab CLI (G4 96GB / L4 24GB / A100) 云端画室引擎（按需懒加载视频模型）。

核心特性：
1. 调用官方 `google-colab-cli`（默认 ADC 认证，原生 Windows 无需 WSL2）全自动开关机与选卡；
2. 「按需懒加载」：
   - 默认开机只拉取 Krea 2 生图底模（~19 GB，走 HF→GCP 内网并发 aria2c 约 40–60 秒）与小汐全部 LoRA；
   - 彻底跳过 44 GB 的 MiniMax H3 视频模型，极致缩短生图开机耗时；
   - 仅当提交生视频任务或前端手动点击「加载视频模型」时，才在当前 G4/A100 实例热拉取 MiniMax H3 权重（若当前是 L4 24GB 则自动切 G4/A100）；
3. 原生 OpenSSH 压缩隧道（`ssh -C -N -L 127.0.0.1:18188:127.0.0.1:8188` + `colab ssh --proxy-mode`），安全零公网暴露；
4. 所有管理、模型拉取、LoRA 安装与 ComfyUI 手动出图同步走 `colab exec / download`，不占额外 SSH 名额，且不碰 :8188 以配合 8 分钟闲置自动 `colab stop` 停费；
5. 实时解析 `colab usage` 返回本月剩余 CU 与当前耗速。
"""
from __future__ import annotations

import atexit
import base64
import collections
import datetime
import json
import logging
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("colab-studio")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
WORKFLOW_SEED_DIR = HERE / "gcp_krea2" / "workflows"

MEMORY_HOME = Path.home() / ".xiaoxi-memory"
ACTIVITY_FILE = MEMORY_HOME / "studio_last_activity.txt"
IDLE_MINUTES_FILE = MEMORY_HOME / "studio_idle_minutes.txt"
STATE_FILE = MEMORY_HOME / "colab_studio_state.json"

DEFAULT_COLAB_BIN = Path(os.path.expanduser(r"~\.local\share\google-colab-cli\Scripts\colab.exe"))
DEFAULT_SSH_KEY = Path(os.path.expanduser(r"~\.ssh\id_ed25519"))
DEFAULT_SESSION = "xiaoxi"
DEFAULT_LOCAL_PORT = 18188
DEFAULT_GCS_BUCKET = "your-gcs-models-bucket"
REMOTE_COMFY_DIR = "/content/ComfyUI"

GPU_SPECS: Dict[str, Dict[str, Any]] = {
    "G4": {
        "gpu": "RTX PRO 6000 Blackwell（96 GB）",
        "vram_gb": 96,
        "vcpu": 48,
        "ram_gb": 176,
        "disk_gb": 236,
        "rate_hint": "≈ 11.2 CU/h（约 89h/月）",
        "video_capable": True,
    },
    "L4": {
        "gpu": "NVIDIA L4（24 GB）",
        "vram_gb": 24,
        "vcpu": 12,
        "ram_gb": 53,
        "disk_gb": 236,
        "rate_hint": "≈ 2.33 CU/h（约 429h/月）",
        "video_capable": False,
    },
    "A100": {
        "gpu": "NVIDIA A100（40/80 GB）",
        "vram_gb": 80,
        "vcpu": 12,
        "ram_gb": 84,
        "disk_gb": 236,
        "rate_hint": "≈ 6.1–10.7 CU/h（约 94–165h/月）",
        "video_capable": True,
    },
    "H100": {
        "gpu": "NVIDIA H100（80 GB）",
        "vram_gb": 80,
        "vcpu": 26,
        "ram_gb": 167,
        "disk_gb": 236,
        "rate_hint": "≈ 18.0 CU/h（约 55h/月）",
        "video_capable": True,
    },
    "T4": {
        "gpu": "NVIDIA T4（16 GB）",
        "vram_gb": 16,
        "vcpu": 2,
        "ram_gb": 13,
        "disk_gb": 112,
        "rate_hint": "≈ 1.1–1.7 CU/h",
        "video_capable": False,
    },
}

IMAGE_HF_FILES: List[Tuple[str, str, int]] = [
    (
        "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/diffusion_models/krea2_turbo_fp8_scaled.safetensors",
        f"{REMOTE_COMFY_DIR}/models/diffusion_models/krea2_turbo_fp8_scaled.safetensors",
        1_000_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/text_encoders/qwen3vl_4b_fp8_scaled.safetensors",
        f"{REMOTE_COMFY_DIR}/models/text_encoders/qwen3vl_4b_fp8_scaled.safetensors",
        1_000_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/vae/qwen_image_vae.safetensors",
        f"{REMOTE_COMFY_DIR}/models/vae/qwen_image_vae.safetensors",
        100_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/loras/krea2_retroanime.safetensors",
        f"{REMOTE_COMFY_DIR}/models/loras/krea2_retroanime.safetensors",
        100_000_000,
    ),
]

VIDEO_HF_FILES: List[Tuple[str, str, int]] = [
    (
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        f"{REMOTE_COMFY_DIR}/models/diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        1_000_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        f"{REMOTE_COMFY_DIR}/models/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        1_000_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/vae/minimax_h3_video_vae_int8_convrot.safetensors",
        f"{REMOTE_COMFY_DIR}/models/vae/minimax_h3_video_vae_int8_convrot.safetensors",
        1_000_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/vae/minimax_h3_audio_vae_fp32.safetensors",
        f"{REMOTE_COMFY_DIR}/models/vae/minimax_h3_audio_vae_fp32.safetensors",
        100_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
        f"{REMOTE_COMFY_DIR}/models/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
        500_000_000,
    ),
    (
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors",
        f"{REMOTE_COMFY_DIR}/models/loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors",
        500_000_000,
    ),
]

_OP_LOCK = threading.RLock()
_TUNNEL_LOCK = threading.Lock()
_TUNNEL_PROC: Optional[subprocess.Popen] = None
_TUNNEL_ENDPOINT: str = ""
_TUNNEL_PORT: int = 0
_TUNNEL_STDERR_BUF: "collections.deque[str]" = collections.deque(maxlen=40)
_PROGRESS_CB: Optional[Callable[[str], None]] = None
_SAFE_LORA_FN_RE = re.compile(r"^[A-Za-z0-9._\-\u4e00-\u9fff]{1,180}$")
_TOKEN_SCRUB_RE = re.compile(r"(?i)([?&]token=)[^&\s'\"\\]+")


def _scrub_tokens(text: str, extra_secrets: Tuple[str, ...] = ()) -> str:
    s = _TOKEN_SCRUB_RE.sub(r"\1***", str(text or ""))
    for sec in extra_secrets:
        if sec:
            s = s.replace(sec, "***")
    return s


def set_progress_callback(cb: Optional[Callable[[str], None]]) -> None:
    global _PROGRESS_CB
    _PROGRESS_CB = cb


def _progress(msg: str) -> None:
    log.info(msg)
    cb = _PROGRESS_CB
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def _load_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get_colab_params(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    c = _load_cfg(cfg)
    return {
        "colab_bin": str(c.get("colab_cli_bin") or DEFAULT_COLAB_BIN),
        "auth": str(c.get("colab_auth") or "adc").strip().lower(),
        "session": str(c.get("colab_session") or DEFAULT_SESSION).strip(),
        "gpu": str(c.get("colab_gpu") or "L4").strip().upper(),
        "ssh_key": str(c.get("colab_ssh_key") or DEFAULT_SSH_KEY),
        "local_port": int(c.get("gcp_krea2_local_port") or DEFAULT_LOCAL_PORT),
        "gcs_bucket": str(c.get("colab_gcs_bucket") or DEFAULT_GCS_BUCKET).strip(),
    }


def _mint_gcs_read_token_and_inventory(cfg: Optional[Dict[str, Any]] = None) -> Tuple[str, str, Dict[str, int]]:
    """签发仅限单桶只读（roles/storage.objectViewer）的短效 Downscoped Token，并列出桶内已有对象及大小。"""
    p = get_colab_params(cfg)
    bucket = p.get("gcs_bucket") or ""
    if not bucket:
        return "", "", {}
    try:
        import gcp_krea2_client as gcp
        import google.auth
        from google.auth import downscoped
        from google.auth.transport.requests import Request as GReq

        gcp._get_gcp_token(gcp._gcp_params(cfg)["project"])  # 确保本机代理环境变量就位
        src_creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not src_creds.valid:
            src_creds.refresh(GReq())
        cab = downscoped.CredentialAccessBoundary(
            rules=[
                downscoped.AccessBoundaryRule(
                    available_resource=f"//storage.googleapis.com/projects/_/buckets/{bucket}",
                    available_permissions=["inRole:roles/storage.objectViewer"],
                )
            ]
        )
        ds = downscoped.Credentials(source_credentials=src_creds, credential_access_boundary=cab)
        ds.refresh(GReq())
        tok = str(ds.token or "")
        if not tok:
            return "", "", {}

        req = urllib.request.Request(
            f"https://storage.googleapis.com/storage/v1/b/{bucket}/o?fields=items(name,size)",
            headers={"Authorization": f"Bearer {tok}"},
        )
        with gcp._gcp_opener().open(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        inv = {str(it["name"]): int(it.get("size") or 0) for it in (data.get("items") or []) if it.get("name")}
        return bucket, tok, inv
    except Exception as exc:
        log.warning("获取 GCS 只读加速令牌失败，将自动回退 Hugging Face 直拉: %s", str(exc)[:180])
        return "", "", {}


def touch_activity() -> None:
    """跨进程记录最近 GPU 活动时间（bridge.py / dashboard_server.py 共用）。"""
    try:
        MEMORY_HOME.mkdir(parents=True, exist_ok=True)
        ACTIVITY_FILE.write_text(str(time.time()), encoding="utf-8")
    except Exception:
        pass


def get_last_activity() -> float:
    try:
        return float(ACTIVITY_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return 0.0


def get_idle_minutes() -> int:
    try:
        v = int(float(IDLE_MINUTES_FILE.read_text(encoding="utf-8").strip()))
        return max(3, min(120, v))
    except Exception:
        return 8


def set_idle_minutes(minutes: int) -> int:
    v = max(3, min(120, int(minutes)))
    MEMORY_HOME.mkdir(parents=True, exist_ok=True)
    IDLE_MINUTES_FILE.write_text(str(v), encoding="utf-8")
    return v


def _load_state() -> Dict[str, Any]:
    try:
        from state_store import safe_read_json

        d = safe_read_json(STATE_FILE, default=None, backup_corrupt=True)
        if isinstance(d, dict):
            return d
        return {}
    except Exception:
        pass
    try:
        if STATE_FILE.is_file():
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _save_state(**updates: Any) -> Dict[str, Any]:
    st = _load_state()
    st.update(updates)
    tmp: Optional[Path] = None
    try:
        MEMORY_HOME.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.parent / f".{STATE_FILE.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(8):
            try:
                os.replace(tmp, STATE_FILE)
                tmp = None
                break
            except (PermissionError, OSError):
                time.sleep(0.03 * (attempt + 1))
    except Exception:
        pass
    finally:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return st


def _colab_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    import gcp_krea2_client as gcp

    env = os.environ.copy()
    hp = gcp.get_windows_proxy_host_port()
    if hp:
        purl = f"http://{hp[0]}:{hp[1]}"
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[k] = purl
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    env.setdefault("COLAB_CLI_ASSIGN_RETRIES", "1")
    env.setdefault("COLAB_CLI_RETRY_BACKOFF", "3")
    if extra:
        env.update(extra)
    return env


def _run_colab(
    args: List[str],
    *,
    cfg: Optional[Dict[str, Any]] = None,
    timeout: float = 90.0,
    input_text: Optional[str] = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    p = get_colab_params(cfg)
    cmd = [p["colab_bin"], f"--auth={p['auth']}"] + args
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        cmd,
        input=input_text,
        stdin=None if input_text is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_colab_env(extra_env),
        creationflags=flags,
    )


def _strip_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", s or "")


# --------------------------------------------------------------------------- status & usage
def get_usage(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    try:
        r = _run_colab(["usage"], cfg=cfg, timeout=25.0)
        txt = _strip_ansi((r.stdout or "") + "\n" + (r.stderr or ""))
        bal = None
        rate = None
        active = 0
        m_bal = re.search(r"Current balance:\s*([0-9.]+)", txt, re.I)
        if m_bal:
            bal = round(float(m_bal.group(1)), 2)
        m_rate = re.search(r"Usage rate:\s*([0-9.]+)", txt, re.I)
        if m_rate:
            rate = round(float(m_rate.group(1)), 2)
        m_act = re.search(r"Active assignments:\s*(\d+)", txt, re.I)
        if m_act:
            active = int(m_act.group(1))
        return {
            "ok": r.returncode == 0 and bal is not None,
            "balance": bal,
            "rate": rate,
            "active_assignments": active,
            "raw": txt.strip()[:300],
        }
    except Exception as exc:
        return {"ok": False, "balance": None, "rate": None, "active_assignments": 0, "error": str(exc)[:200]}


def get_session_status(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """查询 Colab 当前 `xiaoxi` 会话硬件与在线状态（纯 CLI 查询，不碰 :8188）。"""
    p = get_colab_params(cfg)
    sess = p["session"]
    r = _run_colab(["sessions"], cfg=cfg, timeout=30.0)
    txt = _strip_ansi((r.stdout or "") + "\n" + (r.stderr or ""))
    # 示例: [xiaoxi] gpu-l4-s-xxx | Hardware: L4 | Shape: Standard | Variant: GPU | Status: IDLE
    # 或 sessions 列表中的表格/行
    found = False
    endpoint = ""
    hardware = ""
    shape = ""
    status_word = "TERMINATED"

    for line in txt.splitlines():
        if f"[{sess}]" in line or re.search(rf"\b{re.escape(sess)}\b", line):
            found = True
            m_ep = re.search(r"\b((?:gpu|tpu|cpu)-[a-z0-9-]+)\b", line, re.I)
            if m_ep:
                endpoint = m_ep.group(1)
            m_hw = re.search(r"Hardware:\s*([A-Za-z0-9_+-]+)", line)
            if m_hw:
                hardware = m_hw.group(1).upper()
            m_sh = re.search(r"Shape:\s*([A-Za-z0-9_ -]+?)(?:\s*\||$)", line)
            if m_sh:
                shape = m_sh.group(1).strip()
            break

    if found and not hardware:
        r2 = _run_colab(["status", "-s", sess], cfg=cfg, timeout=25.0)
        t2 = _strip_ansi((r2.stdout or "") + "\n" + (r2.stderr or ""))
        if r2.returncode == 0:
            m_ep = re.search(r"\b((?:gpu|tpu|cpu)-[a-z0-9-]+)\b", t2, re.I)
            if m_ep:
                endpoint = m_ep.group(1)
            m_hw = re.search(r"Hardware:\s*([A-Za-z0-9_+-]+)", t2)
            if m_hw:
                hardware = m_hw.group(1).upper()
            m_sh = re.search(r"Shape:\s*([A-Za-z0-9_ -]+?)(?:\s*\||$)", t2)
            if m_sh:
                shape = m_sh.group(1).strip()
        else:
            found = False

    if found:
        status_word = "RUNNING"
        if not hardware and endpoint:
            for g in ("G4", "H100", "A100", "L4", "T4"):
                if f"-{g.lower()}-" in endpoint.lower():
                    hardware = g
                    break
        st_saved = _load_state()
        if st_saved.get("endpoint") != endpoint:
            _save_state(
                endpoint=endpoint,
                gpu=hardware or st_saved.get("gpu") or p["gpu"],
                started_at=time.time(),
                image_ready=False,
                video_ready=False,
            )
    else:
        st_saved = _load_state()
        if st_saved.get("endpoint"):
            _save_state(
                endpoint="",
                last_stop=datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                image_ready=False,
                video_ready=False,
            )

    st_saved = _load_state()
    gpu_eff = (hardware or st_saved.get("gpu") or p["gpu"] or "G4").upper() if found else (p["gpu"] or "G4").upper()
    return {
        "ok": True,
        "running": found,
        "status": status_word,
        "session": sess,
        "endpoint": endpoint,
        "gpu": gpu_eff,
        "shape": shape or "Standard",
        "started_at": float(st_saved.get("started_at") or 0.0) if found else 0.0,
        "last_stop": str(st_saved.get("last_stop") or ""),
        "image_ready": bool(st_saved.get("image_ready")) if found else False,
        "video_ready": bool(st_saved.get("video_ready")) if found else False,
        "spec": GPU_SPECS.get(gpu_eff, GPU_SPECS["G4"]),
    }


# --------------------------------------------------------------------------- remote exec & download
def exec_python(
    code: str,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    timeout: float = 300.0,
    env_vars: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    p = get_colab_params(cfg)
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        tf.write(code)
        tmp_py = tf.name
    try:
        args = ["exec", "-s", p["session"], "-f", tmp_py]
        for k, v in (env_vars or {}).items():
            args.extend(["--env", f"{k}={v}"])
        return _run_colab(args, cfg=cfg, timeout=timeout)
    finally:
        try:
            os.unlink(tmp_py)
        except Exception:
            pass


def exec_python_stream(
    code: str,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    timeout: float = 600.0,
    env_vars: Optional[Dict[str, str]] = None,
    on_line: Optional[Callable[[str], None]] = None,
) -> Tuple[int, str]:
    """经 `colab ssh -s <session> -- python3 -u -` 流式执行长耗时部署脚本。
    调用前先释放本地 SSH 隧道并稍等 1.5s，彻底避免 Colab 并发 SSH HTTP 429 与 Jupyter 60s 静默超时。
    """
    was_open = _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is None
    if was_open:
        close_tunnel()
        time.sleep(2.0)

    p = get_colab_params(cfg)
    pre = ""
    if env_vars:
        lines = ["import os"]
        for k, v in env_vars.items():
            lines.append(f"os.environ[{k!r}] = {v!r}")
        pre = "\n".join(lines) + "\n"
    full_code = pre + code
    cmd = [p["colab_bin"], f"--auth={p['auth']}", "ssh", "-s", p["session"], "-i", p["ssh_key"], "--", "python3", "-u", "-"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_colab_env(),
        creationflags=flags,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def _feed() -> None:
        try:
            proc.stdin.write(full_code)
            proc.stdin.close()
        except Exception:
            pass

    threading.Thread(target=_feed, daemon=True).start()
    buf: List[str] = []
    t0 = time.time()
    timed_out = [False]

    def _kill_on_timeout() -> None:
        timed_out[0] = True
        try:
            proc.kill()
        except Exception:
            pass

    watchdog = threading.Timer(float(timeout), _kill_on_timeout)
    watchdog.daemon = True
    watchdog.start()
    try:
        for raw_ln in proc.stdout:
            ln = _strip_ansi(raw_ln).rstrip("\r\n")
            if ln and ln != "[PING]":
                buf.append(ln)
                if on_line:
                    on_line(ln)
            if timed_out[0] or (time.time() - t0 > timeout):
                proc.kill()
                raise TimeoutError(f"远程部署超时 ({timeout:.0f}s)")
        if timed_out[0]:
            raise TimeoutError(f"远程部署超时 ({timeout:.0f}s)")
        rc = proc.wait(timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        raise
    finally:
        watchdog.cancel()
    time.sleep(3.5)
    return rc, "\n".join(buf)


def download_remote_file(remote_path: str, local_path: Path, *, cfg: Optional[Dict[str, Any]] = None, timeout: float = 180.0) -> bool:
    p = get_colab_params(cfg)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    r = _run_colab(["download", "-s", p["session"], remote_path, str(local_path)], cfg=cfg, timeout=timeout)
    return r.returncode == 0 and local_path.is_file() and local_path.stat().st_size > 0


# --------------------------------------------------------------------------- tunnel
def _is_comfy_healthy(local_port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{local_port}/system_stats", timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return isinstance(data, dict) and "system" in data
    except Exception:
        return False


def _pick_free_local_port(preferred: int) -> int:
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


def close_tunnel() -> None:
    global _TUNNEL_PROC, _TUNNEL_ENDPOINT, _TUNNEL_PORT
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
            _TUNNEL_ENDPOINT = ""
            _TUNNEL_PORT = 0


atexit.register(close_tunnel)


def _drain_tunnel_stderr(proc: subprocess.Popen) -> None:
    stream = proc.stderr
    if stream is None:
        return
    try:
        for raw in iter(stream.readline, b""):
            if not raw:
                break
            txt = raw.decode("utf-8", errors="replace").strip()
            if txt:
                _TUNNEL_STDERR_BUF.append(txt[:240])
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def ensure_tunnel(endpoint: str, cfg: Optional[Dict[str, Any]] = None, *, timeout_sec: float = 60.0) -> int:
    """建立加密且带压缩的 OpenSSH 本地转发隧道（127.0.0.1:18188 -> Colab 127.0.0.1:8188）。
    自动处理 Colab 刚释放上一次 `colab ssh` 后的瞬时 HTTP 429（重试最多 5 次）。
    """
    global _TUNNEL_PROC, _TUNNEL_ENDPOINT, _TUNNEL_PORT
    p = get_colab_params(cfg)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", str(p["auth"] or "")):
        raise ValueError(f"非法的 colab_auth 参数: {p['auth']!r}")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", str(p["session"] or "")):
        raise ValueError(f"非法的 colab_session 参数: {p['session']!r}")

    local_port = _TUNNEL_PORT or p["local_port"]
    if _is_comfy_healthy(local_port) and _TUNNEL_ENDPOINT == endpoint:
        return local_port

    last_err = ""
    for attempt in range(1, 6):
        with _TUNNEL_LOCK:
            if _TUNNEL_PROC is not None and (_TUNNEL_PROC.poll() is not None or _TUNNEL_ENDPOINT != endpoint):
                try:
                    _TUNNEL_PROC.terminate()
                    _TUNNEL_PROC.wait(timeout=2)
                except Exception:
                    pass
                _TUNNEL_PROC = None
                _TUNNEL_ENDPOINT = ""
                _TUNNEL_PORT = 0

            if _TUNNEL_PROC is None:
                local_port = _pick_free_local_port(p["local_port"])
                colab_exe = str(Path(p["colab_bin"]).resolve()).replace("\\", "/")
                ssh_key = str(Path(p["ssh_key"]).resolve()).replace("\\", "/")
                proxy_cmd = f'"{colab_exe}" --auth={p["auth"]} ssh --proxy-mode -s {p["session"]} -i "{ssh_key}"'
                ssh_cmd = [
                    "ssh",
                    "-C",
                    "-N",
                    "-L",
                    f"127.0.0.1:{local_port}:127.0.0.1:8188",
                    "-i",
                    ssh_key,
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
                    "ConnectTimeout=20",
                    "-o",
                    f"ProxyCommand={proxy_cmd}",
                    "root@colab-runtime",
                ]
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                _TUNNEL_STDERR_BUF.clear()
                _TUNNEL_PROC = subprocess.Popen(
                    ssh_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=_colab_env(),
                    creationflags=flags,
                )
                _TUNNEL_ENDPOINT = endpoint
                _TUNNEL_PORT = local_port
                threading.Thread(target=_drain_tunnel_stderr, args=(_TUNNEL_PROC,), daemon=True).start()

        t0 = time.time()
        per_try = max(25.0, min(timeout_sec, 35.0))
        retryable_429 = False
        while time.time() - t0 < per_try:
            if _is_comfy_healthy(local_port):
                return local_port
            if _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is not None:
                time.sleep(0.1)
                err = "\n".join(list(_TUNNEL_STDERR_BUF))[-350:]
                last_err = err.strip() or "exit"
                close_tunnel()
                low = last_err.lower()
                if any(k in low for k in ("429", "already-active ssh", "connection closed", "kex_exchange", "banner exchange")):
                    retryable_429 = True
                    break
                raise RuntimeError(f"Colab SSH 隧道异常退出: {last_err}")
            time.sleep(1.5)

        if retryable_429 and attempt < 5:
            wait_s = 3.0 + attempt * 2.0
            _progress(f"⏳ Colab SSH 代理仍在释放旧会话（429），{wait_s:.0f}s 后重试建链（第 {attempt+1}/5 次）…")
            time.sleep(wait_s)
            continue
        if _is_comfy_healthy(local_port):
            return local_port
        close_tunnel()
        if attempt < 5:
            time.sleep(3.0)
            continue
        raise RuntimeError(f"Colab SSH 隧道异常退出: {last_err or '等待 :8188 就绪超时'}")
    raise TimeoutError("等待 Colab SSH 隧道与 ComfyUI :8188 就绪超时")


# --------------------------------------------------------------------------- remote provisioning
def _collect_civitai_lora_downloads() -> Tuple[List[Dict[str, Any]], str]:
    """从本地 krea2_lora_catalog.json 整理需要在 Colab 启动时同步的 Civitai LoRA 清单。"""
    import civitai_market as cm

    cat = cm.load_lora_catalog()
    token = cm._get_civitai_token()
    items: List[Dict[str, Any]] = []
    for fname, ent in (cat or {}).items():
        if not isinstance(ent, dict):
            continue
        vid = int(ent.get("version_id") or 0)
        if vid <= 0:
            continue
        items.append(
            {
                "filename": os.path.basename(fname),
                "version_id": vid,
                "min_bytes": 500_000,
            }
        )
    return items, token


def _build_bootstrap_script(
    *,
    hf_downloads: List[Tuple[str, str, int]],
    civitai_loras: List[Dict[str, Any]],
    workflows: Dict[str, str],
    disable_dynamic_vram: bool,
    marker_path: str,
    gcs_bucket: str = "",
    gcs_objects: Optional[Dict[str, int]] = None,
) -> str:
    """生成超高速全并行部署脚本：
    - 车道 A（T=0 起）：从 US-GCS 2 秒解压 ComfyUI 预打包快照（无则回退 git clone）→ uv 6 秒装缺失依赖 → 不等模型下完立即提前拉起 ComfyUI :8188；
    - 车道 B（T=0 同步起）：优先走 US-GCS 内网 16 路并发 HTTP Range + os.pwrite 零合并直写（500MB/s–1.2GB/s）；不在桶内的文件（如按需视频模型或新装 Civitai LoRA）自动走 Rust hf_transfer / curl 并发拉取。
    """
    payload = {
        "comfy_dir": REMOTE_COMFY_DIR,
        "hf_downloads": hf_downloads,
        "civitai_loras": civitai_loras,
        "workflows": workflows,
        "disable_dynamic_vram": disable_dynamic_vram,
        "marker_path": marker_path,
        "gcs_bucket": gcs_bucket,
        "gcs_objects": gcs_objects or {},
    }
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return f'''
import base64, concurrent.futures, json, os, pathlib, re as _re, shutil, subprocess, sys, threading, time, urllib.parse, urllib.request
import requests

CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
COMFY = CFG["comfy_dir"]
BUCKET = CFG.get("gcs_bucket") or ""
GCS_OBJS = CFG.get("gcs_objects") or {{}}
GCS_TOKEN = os.environ.get("XIAOXI_GCS_RO_TOKEN", "").strip()
CIVITAI_TOKEN = os.environ.get("XIAOXI_CIVITAI_TOKEN", "").strip()
t_all = time.time()

def run(cmd, check=True, quiet=True):
    r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=quiet, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"cmd failed ({{r.returncode}}): {{cmd}}\\n{{(r.stderr or r.stdout or '')[-500:]}}")
    return r

def comfy_alive():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False

# 预建模型目录，确保车道 B 可以在 T=0 立即开始写入
for sub in ("diffusion_models", "text_encoders", "vae", "loras", "embeddings"):
    os.makedirs(f"{{COMFY}}/models/{{sub}}", exist_ok=True)

_GCS_SESS = requests.Session()
_adapter = requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=3)
_GCS_SESS.mount("https://", _adapter)
_UV_LOCK = threading.Lock()

def gcs_download_parallel(obj_name, dest, total_size, label):
    """US-GCS 16 路并发纯 C libcurl + 独立 fd lseek 零合并直写（彻底绕开 Python GIL 瓶颈，满跑 GCP 内网 10Gbps+）。"""
    t0 = time.time()
    url = f"https://storage.googleapis.com/storage/v1/b/{{BUCKET}}/o/{{urllib.parse.quote(obj_name, safe='')}}?alt=media"
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    curl_bin = shutil.which("curl")
    if curl_bin and total_size >= 64 * 1024 * 1024:
        fd0 = os.open(part, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o644)
        try:
            os.ftruncate(fd0, total_size)
        finally:
            os.close(fd0)
        stripes = 16 if total_size > 2_000_000_000 else (8 if total_size > 500_000_000 else 4)
        step = (total_size + stripes - 1) // stripes
        ranges = [(off, min(off + step - 1, total_size - 1)) for off in range(0, total_size, step)]
        def fetch_stripe(start, end):
            expected = end - start + 1
            cfg_bytes = f'header = "Authorization: Bearer {{GCS_TOKEN}}"\\nheader = "Accept-Encoding: identity"\\nrange = "{{start}}-{{end}}"\\n'.encode("utf-8")
            for attempt in range(4):
                wfd = os.open(part, os.O_WRONLY)
                try:
                    os.lseek(wfd, start, os.SEEK_SET)
                    r = subprocess.run(
                        [curl_bin, "-fsS", "--connect-timeout", "15", "--max-time", "180", "-K", "-", url],
                        input=cfg_bytes,
                        stdout=wfd,
                        stderr=subprocess.PIPE,
                    )
                    written = os.lseek(wfd, 0, os.SEEK_CUR) - start
                    if r.returncode == 0 and written == expected:
                        return
                    err = (r.stderr or b"").decode("utf-8", errors="ignore").strip()[:160]
                    raise RuntimeError(f"curl rc={{r.returncode}} wrote={{written}}/{{expected}} {{err}}")
                except Exception:
                    if attempt == 3:
                        raise
                    time.sleep(0.5 * (attempt + 1))
                finally:
                    os.close(wfd)
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(ranges)) as ex:
            futs = [ex.submit(fetch_stripe, s, e) for (s, e) in ranges]
            for f in futs:
                f.result()
    elif total_size < 128 * 1024 * 1024:
        headers_base = {{"Authorization": f"Bearer {{GCS_TOKEN}}", "Accept-Encoding": "identity"}}
        with _GCS_SESS.get(url, headers=headers_base, stream=True, timeout=180) as r:
            r.raise_for_status()
            with open(part, "wb") as fh:
                for chunk in r.iter_content(chunk_size=4 * 1024 * 1024):
                    if chunk:
                        fh.write(chunk)
    else:
        fd = os.open(part, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o644)
        try:
            os.ftruncate(fd, total_size)
            slice_sz = 32 * 1024 * 1024
            ranges = [(off, min(off + slice_sz - 1, total_size - 1)) for off in range(0, total_size, slice_sz)]
            workers = 16 if total_size > 2_000_000_000 else 8
            def fetch_range(start, end):
                for attempt in range(4):
                    try:
                        h = {{"Authorization": f"Bearer {{GCS_TOKEN}}", "Accept-Encoding": "identity", "Range": f"bytes={{start}}-{{end}}"}}
                        with _GCS_SESS.get(url, headers=h, stream=True, timeout=120) as resp:
                            if resp.status_code not in (200, 206):
                                raise RuntimeError(f"HTTP {{resp.status_code}}")
                            pos = start
                            for chunk in resp.iter_content(chunk_size=4 * 1024 * 1024):
                                if chunk:
                                    os.pwrite(fd, chunk, pos)
                                    pos += len(chunk)
                            if pos - start != (end - start + 1):
                                raise RuntimeError("short read")
                        return
                    except Exception:
                        if attempt == 3:
                            raise
                        time.sleep(0.5 * (attempt + 1))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(fetch_range, s, e) for (s, e) in ranges]
                for f in futs:
                    f.result()
        finally:
            os.close(fd)
    os.replace(part, dest)
    dt = max(0.1, time.time() - t0)
    mbps = (total_size / 1048576.0) / dt
    print(f"[DL_OK] {{label}} [GCS] ({{total_size/1e9:.2f}} GB, {{dt:.1f}}s, {{mbps:.0f}} MB/s)", flush=True)

# ------------------------------------------------------------------ 车道 A: ComfyUI 代码 + uv 依赖 + 提前拉起 8188
def lane_comfy_and_start():
    # A1) 优先 2 秒解压 GCS 预打包瘦身快照（无则回退 git clone）
    need_code = not os.path.isfile(f"{{COMFY}}/main.py")
    if need_code:
        bundle_zst = "bundles/comfyui_xiaoxi.tar.zst"
        bundle_gz = "bundles/comfyui_xiaoxi.tar.gz"
        used_bundle = False
        if BUCKET and GCS_TOKEN and (bundle_zst in GCS_OBJS or bundle_gz in GCS_OBJS):
            try:
                is_zst = bundle_zst in GCS_OBJS
                obj = bundle_zst if is_zst else bundle_gz
                local_tar = "/tmp/comfy_bundle.tar.zst" if is_zst else "/tmp/comfy_bundle.tar.gz"
                print("[STEP] 极速拉取并解压 ComfyUI 预打包快照…", flush=True)
                gcs_download_parallel(obj, local_tar, GCS_OBJS[obj], os.path.basename(obj))
                if is_zst and not shutil.which("zstd"):
                    with _UV_LOCK:
                        subprocess.run(["uv", "pip", "install", "--system", "--quiet", "zstandard"], check=False)
                    import zstandard, tarfile
                    with open(local_tar, "rb") as fh, zstandard.ZstdDecompressor().stream_reader(fh) as reader, tarfile.open(fileobj=reader, mode="r|") as tf:
                        if sys.version_info >= (3, 12):
                            tf.extractall(COMFY, filter="data")
                        else:
                            base_real = os.path.realpath(COMFY)
                            for member in tf:
                                dest_real = os.path.realpath(os.path.join(base_real, member.name))
                                if not (dest_real == base_real or dest_real.startswith(base_real + os.sep)):
                                    raise RuntimeError(f"Unsafe tar member path: {{member.name}}")
                                if member.issym() or member.islnk():
                                    link_real = os.path.realpath(os.path.join(os.path.dirname(dest_real), member.linkname))
                                    if not (link_real == base_real or link_real.startswith(base_real + os.sep)):
                                        raise RuntimeError(f"Unsafe tar link: {{member.name}}")
                                tf.extract(member, COMFY)
                elif is_zst:
                    run(["tar", "-I", "zstd -T0", "-xf", local_tar, "-C", COMFY])
                else:
                    run(["tar", "-xzf", local_tar, "-C", COMFY])
                os.remove(local_tar)
                used_bundle = os.path.isfile(f"{{COMFY}}/main.py")
                print(f"[STEP] ComfyUI 快照解压完成（累计 {{time.time()-t_all:.1f}}s）", flush=True)
            except Exception as e:
                print("[WARN] GCS 快照解压失败，回退 git clone:", e, flush=True)
        if not used_bundle:
            print("[STEP] 克隆 ComfyUI 与核心节点…", flush=True)
            tmp_clone = "/tmp/ComfyUI_clone"
            shutil.rmtree(tmp_clone, ignore_errors=True)
            run(["git", "clone", "--depth", "1", "https://github.com/Comfy-Org/ComfyUI.git", tmp_clone])
            for item in os.listdir(tmp_clone):
                src = os.path.join(tmp_clone, item)
                dst = os.path.join(COMFY, item)
                if item == "models":
                    continue
                if os.path.exists(dst):
                    shutil.rmtree(dst, ignore_errors=True) if os.path.isdir(dst) else os.remove(dst)
                shutil.move(src, dst)
            shutil.rmtree(tmp_clone, ignore_errors=True)
            os.makedirs(f"{{COMFY}}/custom_nodes", exist_ok=True)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                futs = [
                    ex.submit(run, ["git", "clone", "--depth", "1", "https://github.com/lingdongbudong/Comfyui-K2-Editorial.git", f"{{COMFY}}/custom_nodes/Comfyui-K2-Editorial"], False),
                    ex.submit(run, ["git", "clone", "--depth", "1", "https://github.com/ClownsharkBatwing/RES4LYF.git", f"{{COMFY}}/custom_nodes/RES4LYF"], False),
                ]
                for f in futs:
                    f.result()

    # A2) 刷新预置工作流（确保总是最新）
    wf_dir = pathlib.Path(f"{{COMFY}}/user/default/workflows")
    wf_dir.mkdir(parents=True, exist_ok=True)
    for wname, wbody in (CFG.get("workflows") or {{}}).items():
        (wf_dir / wname).write_text(wbody, encoding="utf-8")

    # A3) 复用原生 PyTorch cu130，uv 秒装缺失依赖
    deps_marker = "/tmp/xiaoxi_deps_ready"
    if not os.path.isfile(deps_marker):
        print("[STEP] 复用原生 PyTorch cu130，uv 秒装 ComfyUI 缺失依赖…", flush=True)
        skip_re = _re.compile(r"^\\s*(torch|torchvision|torchaudio|xformers|triton)\\b", _re.I)
        merged = []
        for rf in (f"{{COMFY}}/requirements.txt", f"{{COMFY}}/custom_nodes/RES4LYF/requirements.txt"):
            if os.path.isfile(rf):
                for ln in pathlib.Path(rf).read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = ln.strip()
                    if not s or s.startswith("#") or skip_re.match(s):
                        continue
                    merged.append(s)
        filt_req = "/tmp/xiaoxi_comfy_req.txt"
        pathlib.Path(filt_req).write_text("\\n".join(merged) + "\\n", encoding="utf-8")
        uv = shutil.which("uv")
        with _UV_LOCK:
            if uv:
                r_uv = subprocess.run([uv, "pip", "install", "--system", "--quiet", "-r", filt_req], capture_output=True, text=True)
                if r_uv.returncode != 0:
                    core = ["comfyui-frontend-package", "comfyui-workflow-templates", "comfyui-embedded-docs", "torchsde", "einops", "kornia", "spandrel", "av", "safetensors", "aiohttp", "pyyaml", "sentencepiece", "protobuf", "pycryptodome", "blake3", "comfy-kitchen", "comfy-aimdo"]
                    subprocess.run([uv, "pip", "install", "--system", "--quiet"] + core, check=False)
            else:
                subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", filt_req], check=False)
        pathlib.Path(deps_marker).write_text("ok")
        print(f"[STEP] Python 依赖就绪（累计 {{time.time()-t_all:.1f}}s）", flush=True)

    # A4) 不等模型下完，立刻提前拉起 ComfyUI（让 23s 启动耗时与模型下载完全重叠！）
    if not comfy_alive():
        print(f"[STEP] 提前拉起 ComfyUI 服务与模型拉取并行（T={{time.time()-t_all:.1f}}s）…", flush=True)
        args = [sys.executable, f"{{COMFY}}/main.py", "--listen", "127.0.0.1", "--port", "8188", "--disable-cuda-malloc"]
        if CFG.get("disable_dynamic_vram"):
            args.append("--disable-dynamic-vram")
        log_f = open("/tmp/comfyui.log", "ab")
        comfy_env = {{k: v for k, v in os.environ.items() if k not in ("XIAOXI_CIVITAI_TOKEN", "XIAOXI_GCS_RO_TOKEN")}}
        subprocess.Popen(args, cwd=COMFY, env=comfy_env, stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f, start_new_session=True, close_fds=True)
        log_f.close()
        for _ in range(75):
            if comfy_alive():
                print(f"[STEP] ComfyUI :8188 已就绪（累计 {{time.time()-t_all:.1f}}s）", flush=True)
                return
            time.sleep(1.5)
        tail = pathlib.Path("/tmp/comfyui.log").read_text(encoding="utf-8", errors="replace")[-1200:] if os.path.isfile("/tmp/comfyui.log") else ""
        raise RuntimeError("ComfyUI 启动超时:\\n" + tail)

# ------------------------------------------------------------------ 车道 B: 模型与 LoRA 高速并行拉取
def lane_download_models():
    def rel_obj(dest):
        prefix = f"{{COMFY}}/"
        return dest[len(prefix):] if dest.startswith(prefix) else ""

    hf_fallback_needed = []
    gcs_tasks = []
    civitai_fallback = []

    for url, dest, min_b in (CFG.get("hf_downloads") or []):
        if os.path.isfile(dest) and os.path.getsize(dest) >= min_b:
            continue
        obj = rel_obj(dest)
        if BUCKET and GCS_TOKEN and obj in GCS_OBJS and GCS_OBJS[obj] >= min_b:
            gcs_tasks.append((obj, dest, GCS_OBJS[obj], os.path.basename(dest)))
        else:
            hf_fallback_needed.append((url, dest, min_b, os.path.basename(dest)))

    for ent in (CFG.get("civitai_loras") or []):
        fn = ent["filename"]
        vid = ent["version_id"]
        min_b = ent.get("min_bytes", 500_000)
        dest = f"{{COMFY}}/models/loras/{{fn}}"
        if os.path.isfile(dest) and os.path.getsize(dest) >= min_b:
            continue
        obj = f"models/loras/{{fn}}"
        if BUCKET and GCS_TOKEN and obj in GCS_OBJS and GCS_OBJS[obj] >= min_b:
            gcs_tasks.append((obj, dest, GCS_OBJS[obj], fn))
        else:
            url = f"https://civitai.com/api/download/models/{{vid}}" + (f"?token={{CIVITAI_TOKEN}}" if CIVITAI_TOKEN else "")
            civitai_fallback.append((url, dest, min_b, fn))

    total_n = len(gcs_tasks) + len(hf_fallback_needed) + len(civitai_fallback)
    if total_n == 0:
        return

    print(f"[STEP] T=0 同步并发拉取 {{total_n}} 个模型（US-GCS 内网 {{len(gcs_tasks)}} 个 · HF/Civitai {{len(hf_fallback_needed)+len(civitai_fallback)}} 个）…", flush=True)

    # 若有 HF 回退项（如按需视频模型），启用 Xet / hf_transfer 高速通道
    if hf_fallback_needed:
        uv = shutil.which("uv")
        if uv:
            with _UV_LOCK:
                subprocess.run([uv, "pip", "install", "--system", "--quiet", "hf-transfer", "hf-xet", "huggingface_hub"], check=False)
        os.environ["HF_XET_HIGH_PERFORMANCE"] = "1"
        os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"

    def dl_hf(url, dest, min_b, label):
        t0 = time.time()
        m = _re.match(r"https://huggingface\\.co/([^/]+/[^/]+)/resolve/main/(.+)", url)
        if m:
            from huggingface_hub import hf_hub_download
            local = hf_hub_download(repo_id=m.group(1), filename=m.group(2), local_dir="/tmp/hf_dl_tmp")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(local, dest)
        else:
            subprocess.run(["curl", "-fsSL", "-L", "-o", dest + ".part", url], check=True)
            os.replace(dest + ".part", dest)
        sz = os.path.getsize(dest)
        if sz < min_b:
            os.remove(dest)
            raise RuntimeError(f"HF 下载体积异常: {{label}} ({{sz}}B)")
        dt = max(0.1, time.time() - t0)
        print(f"[DL_OK] {{label}} [HF] ({{sz/1e9:.2f}} GB, {{dt:.1f}}s, {{(sz/1048576)/dt:.0f}} MB/s)", flush=True)

    def dl_civ(url, dest, min_b, label):
        t0 = time.time()
        part = dest + ".part"
        rc_dl = subprocess.run(["curl", "-fsSL", "-L", "-o", part, url], capture_output=True, text=True)
        if rc_dl.returncode != 0:
            err_s = _re.sub(r"(?i)([?&]token=)[^&\\s\\x22\\x27]+", r"\\1***", (rc_dl.stderr or "").strip())[:200]
            if CIVITAI_TOKEN:
                err_s = err_s.replace(CIVITAI_TOKEN, "***")
            raise RuntimeError(f"Civitai curl failed ({{rc_dl.returncode}}): {{label}} {{err_s}}")
        sz = os.path.getsize(part)
        with open(part, "rb") as fh:
            head = fh.read(64)
        if sz < min_b or head.lstrip().startswith((b"<", b"{{")):
            os.remove(part)
            raise RuntimeError(f"Civitai 下载无效: {{label}}")
        os.replace(part, dest)
        dt = max(0.1, time.time() - t0)
        print(f"[DL_OK] {{label}} [Civitai] ({{sz/1e9:.2f}} GB, {{dt:.1f}}s, {{(sz/1048576)/dt:.0f}} MB/s)", flush=True)

    # 先按体积从大到小排，让最大文件（krea2_turbo / minimax_h3）第一时间独占开头高带宽
    gcs_tasks.sort(key=lambda x: -x[2])
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(gcs_download_parallel, *t) for t in gcs_tasks]
        futs += [ex.submit(dl_hf, *t) for t in hf_fallback_needed]
        futs += [ex.submit(dl_civ, *t) for t in civitai_fallback]
        for f in concurrent.futures.as_completed(futs):
            f.result()

# ------------------------------------------------------------------ 两条车道彻底并发执行！
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as top_ex:
    f_a = top_ex.submit(lane_comfy_and_start)
    f_b = top_ex.submit(lane_download_models)
    f_a.result()
    f_b.result()

if CFG.get("marker_path"):
    pathlib.Path(CFG["marker_path"]).write_text(str(time.time()))

print(f"XIAOXI_PROVISION_OK elapsed={{time.time()-t_all:.1f}}s", flush=True)
'''


def _read_seed_workflows() -> Dict[str, str]:
    out: Dict[str, str] = {}
    if WORKFLOW_SEED_DIR.is_dir():
        for f in sorted(WORKFLOW_SEED_DIR.glob("*.json")):
            try:
                out[f.name] = f.read_text(encoding="utf-8")
            except Exception:
                pass
    return out


def _allocate_session(
    gpu_mode: str,
    *,
    need_video: bool = False,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按需分配 Colab GPU 会话，遇 503 快速回退备选卡型（绝不串行干等）。"""
    p = get_colab_params(cfg)
    sess = p["session"]
    mode = (gpu_mode or p["gpu"] or "L4").upper()

    if need_video:
        if mode == "A100":
            candidates = [("A100", True), ("A100", False), ("G4", False), ("H100", False)]
        elif mode == "H100":
            candidates = [("H100", False), ("G4", False), ("A100", True)]
        else:
            # 生视频需 ≥40GB 显存：优先 G4，不中则快切 H100（高峰反而常有空卡）与 A100
            candidates = [("G4", False), ("H100", False), ("A100", True), ("A100", False)]
    else:
        c_raw = _load_cfg(cfg)
        has_gcp_fb = bool(c_raw.get("gcp_fallback_on_colab_fail", True)) and bool(c_raw.get("gcp_krea2_instance"))
        if mode == "L4":
            # 若启用了 GCP L4 兜底，Colab 快速试 L4 + G4（约 66s 上限），全 503 立即无缝移交 GCP 东京 L4，避免干等 3 分钟
            candidates = [("L4", False), ("G4", False)] if has_gcp_fb else [("L4", False), ("G4", False), ("A100", False), ("H100", False)]
        elif mode == "A100":
            candidates = [("A100", False), ("L4", False), ("G4", False)]
        elif mode == "H100":
            candidates = [("H100", False), ("L4", False), ("G4", False)]
        elif mode == "G4":
            candidates = [("G4", False), ("L4", False)] if has_gcp_fb else [("G4", False), ("L4", False), ("A100", False), ("H100", False)]
        else:  # auto
            candidates = [("L4", False), ("G4", False)] if has_gcp_fb else [("L4", False), ("G4", False), ("A100", False), ("H100", False)]

    errors: List[str] = []
    c_raw = _load_cfg(cfg)
    has_gcp_fb = (not need_video) and bool(c_raw.get("gcp_fallback_on_colab_fail", True)) and bool(c_raw.get("gcp_krea2_instance"))
    for idx, (gpu_name, high_mem) in enumerate(candidates):
        label = f"{gpu_name} (High-RAM)" if high_mem else gpu_name
        # 有 GCP 兜底时首卡试 1 次（失败快速切 G4，再失败秒切 GCP L4）；无兜底时 L4 试 3 个独立分片
        if gpu_name == "L4" and idx == 0:
            tries = 1 if has_gcp_fb else 3
        elif need_video and idx == 0:
            tries = 2
        else:
            tries = 1
        last_err = ""
        for t in range(1, tries + 1):
            _progress(f"🚀 正在申请 Colab {label} 显卡" + (f"（第 {t}/{tries} 次换分片）…" if tries > 1 else "…"))
            args = ["new", "-s", sess, "--gpu", gpu_name]
            if high_mem:
                args.append("--high-mem")
            r = _run_colab(
                args,
                cfg=cfg,
                timeout=75.0,
                extra_env={"COLAB_CLI_ASSIGN_RETRIES": "0"},
            )
            if r.returncode == 0:
                st = get_session_status(cfg)
                if st["running"]:
                    _progress(f"✅ Colab {st['gpu']} 已分配就绪（{st['endpoint']}）")
                    return st
            err_txt = _strip_ansi((r.stderr or "") + "\n" + (r.stdout or "")).strip()
            err_lines = [ln.strip() for ln in _strip_ansi(r.stderr or "").splitlines() if ln.strip()]
            last_err = err_lines[-1] if err_lines else (err_txt.splitlines()[-1] if err_txt else f"exit {r.returncode}")
            if "service unavailable" in err_txt.lower() or "503" in err_txt:
                last_err = "HTTP 503 (Colab 后端 30s 分配超时/池子暂满)"
            elif "412" in err_txt or "allocation refused" in err_txt.lower():
                last_err = "HTTP 412 (Colab 并发数或临时配额受限)"
            if "rejected accelerator" in err_txt.lower() or "400" in last_err:
                break
            if t < tries:
                time.sleep(4.0)
        errors.append(f"{label}: {last_err[:120]}")
        _progress(f"⚠️ Colab {label} 暂时不可用，尝试下一备选卡型…")
    raise RuntimeError("Colab GPU 分配失败：" + " | ".join(errors))


def stop_session(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = get_colab_params(cfg)
    old_ep = str(_load_state().get("endpoint") or "").strip()
    close_tunnel()
    r = _run_colab(["stop", "-s", p["session"]], cfg=cfg, timeout=60.0)
    if old_ep:
        try:
            remove_pending_comfy_job(endpoint=old_ep, cfg=cfg)
        except Exception:
            pass
    _save_state(
        endpoint="",
        last_stop=datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        image_ready=False,
        video_ready=False,
    )
    txt = _strip_ansi((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    return {"ok": r.returncode == 0 or "not found" in txt.lower(), "output": txt[:200]}


def ensure_video_models_ready(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    gpu_mode: str = "",
) -> Dict[str, Any]:
    """懒加载 MiniMax H3 (33B) 视频模型：
    - 若当前实例是 L4/T4（显存不足 40GB），自动平滑切换至 G4 / A100；
    - 若当前 G4/A100 已有视频模型则 0 秒返回；否则仅热拉取 MiniMax H3 权重（不重启实例）。
    """
    with _OP_LOCK:
        touch_activity()
        st = get_session_status(cfg)
        if not st["running"]:
            return ensure_ready(cfg, gpu_mode=gpu_mode or "G4", need_video=True)
        cur_gpu = st["gpu"]
        spec = GPU_SPECS.get(cur_gpu, {})
        if not spec.get("video_capable", False):
            _progress(f"⚠️ 当前运行的是 {cur_gpu}（{spec.get('vram_gb', 24)}GB），MiniMax H3 33B 需 ≥40GB 显存，正在自动切换至 G4 / A100…")
            stop_session(cfg)
            return ensure_ready(cfg, gpu_mode=gpu_mode or "G4", need_video=True)

        if st.get("video_ready"):
            return st

        gcs_bucket, gcs_tok, gcs_inv = _mint_gcs_read_token_and_inventory(cfg)
        ep_str = str(st.get("endpoint") or "")
        is_us_cell = bool(re.search(r"-us[a-z0-9]", ep_str, re.I))
        if gcs_inv and not is_us_cell:
            gcs_inv = {k: v for k, v in gcs_inv.items() if k.startswith("bundles/")}
            _progress("🎬 非美区机房：跳过 US-GCS 以防 44GB 跨洲流量费，改走 Hugging Face 零流量并发拉取 MiniMax H3…")
        else:
            _progress("🎬 按需热加载 MiniMax H3 33B 视频+音频模型（约 44GB，高速并发拉取）…")
        script = _build_bootstrap_script(
            hf_downloads=VIDEO_HF_FILES,
            civitai_loras=[],
            workflows=_read_seed_workflows(),
            disable_dynamic_vram=True,
            marker_path="/tmp/xiaoxi_video_ready",
            gcs_bucket=gcs_bucket,
            gcs_objects=gcs_inv,
        )
        env_vars: Dict[str, str] = {}
        if gcs_tok:
            env_vars["XIAOXI_GCS_RO_TOKEN"] = gcs_tok

        def _on_ln(ln: str) -> None:
            if ln.startswith("[STEP]"):
                _progress(ln.replace("[STEP] ", ""))
            elif ln.startswith("[DL_OK]"):
                _progress("📥 " + ln.replace("[DL_OK] ", ""))

        rc, out = exec_python_stream(script, cfg=cfg, timeout=600.0, env_vars=env_vars, on_line=_on_ln)
        if rc != 0 or "XIAOXI_PROVISION_OK" not in out:
            raise RuntimeError(f"MiniMax H3 视频模型加载失败: {out[-500:]}")
        _save_state(video_ready=True)
        touch_activity()
        _progress("✅ MiniMax H3 33B 视频模型已热加载就绪！")
        return get_session_status(cfg)


def ensure_ready(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    gpu_mode: str = "",
    need_video: bool = False,
) -> Dict[str, Any]:
    """确保 Colab GPU 会话运行 + ComfyUI & 所需模型就绪（默认只拉生图模型，省开机时间）。"""
    with _OP_LOCK:
        touch_activity()
        st = get_session_status(cfg)

        # 若当前是 L4 但任务需要生视频，自动切到 G4/A100
        if st["running"] and need_video and not GPU_SPECS.get(st["gpu"], {}).get("video_capable", False):
            _progress(f"⚠️ 当前 {st['gpu']} 显存不足以运行 MiniMax H3，正在切换至 G4 / A100…")
            stop_session(cfg)
            st = get_session_status(cfg)

        # 若用户显式请求更换 GPU（例如从 L4 切 G4 或反之）
        req_gpu = (gpu_mode or "").upper()
        if st["running"] and req_gpu in ("G4", "L4", "A100", "H100") and st["gpu"] != req_gpu and not need_video:
            # 只有显式手动切换且卡型不同才不动（由调用方决定是否先关机）；此处保持现有运行卡避免误杀任务
            pass

        # 提前在后台并发签发短效 GCS 只读令牌与桶清单，把 4s 鉴权耗时完全重叠进 GPU 分配等待期
        gcs_box: List[Any] = []
        gcs_thread: Optional[threading.Thread] = None
        if not st["running"] or not st.get("image_ready"):
            def _prefetch_gcs() -> None:
                gcs_box.append(_mint_gcs_read_token_and_inventory(cfg))
            gcs_thread = threading.Thread(target=_prefetch_gcs, daemon=True)
            gcs_thread.start()

        newly_allocated = False
        if not st["running"]:
            st = _allocate_session(gpu_mode or get_colab_params(cfg)["gpu"], need_video=need_video, cfg=cfg)
            newly_allocated = True

        try:
            cur_gpu = st["gpu"]
            spec = GPU_SPECS.get(cur_gpu, GPU_SPECS["G4"])
            disable_dvram = bool(spec.get("vram_gb", 24) >= 40)

            # 确认生图栈 + ComfyUI 就绪
            if not st.get("image_ready"):
                if gcs_thread is not None:
                    gcs_thread.join(timeout=20.0)
                gcs_bucket, gcs_tok, gcs_inv = gcs_box[0] if gcs_box else _mint_gcs_read_token_and_inventory(cfg)
                # 跨洲流量防护：仅当 Colab 实例位于美国区（-usw/-use/-usc）时走 US-GCS 拉 19GB 大底模（$0 流量）；
                # 若 Colab 分配到了亚洲/欧洲机房（如 ass1b0），仅从 GCS 拉 0.26GB ComfyUI 快照（约 $0.02），大底模走 HF、LoRA 走 Civitai 零跨洲流量费！
                ep_str = str(st.get("endpoint") or "")
                is_us_cell = bool(re.search(r"-us[a-z0-9]", ep_str, re.I))
                if gcs_inv and not is_us_cell:
                    gcs_inv = {k: v for k, v in gcs_inv.items() if k.startswith("bundles/")}
                    src_note = "非美区机房·HF+Civitai 零流量直拉 + GCS 轻快照"
                else:
                    src_note = "US-GCS 内网极速直拉 + 全并行流水线" if gcs_tok and gcs_inv else "Hugging Face 并发拉取"
                vid_note = "含视频模型" if need_video else "跳过视频模型"
                _progress(f"📦 在 Colab {cur_gpu} 上部署 ComfyUI + Krea 2 生图模型（{src_note}，{vid_note}）…")
                loras, civ_token = _collect_civitai_lora_downloads()
                hf_list = list(IMAGE_HF_FILES) + (list(VIDEO_HF_FILES) if need_video else [])
                if need_video:
                    _progress("🎬 本次开机同时拉取 MiniMax H3 视频模型（+44GB）…")
                script = _build_bootstrap_script(
                    hf_downloads=hf_list,
                    civitai_loras=loras,
                    workflows=_read_seed_workflows(),
                    disable_dynamic_vram=disable_dvram,
                    marker_path="/tmp/xiaoxi_image_ready",
                    gcs_bucket=gcs_bucket,
                    gcs_objects=gcs_inv,
                )
                env_vars: Dict[str, str] = {}
                if civ_token:
                    env_vars["XIAOXI_CIVITAI_TOKEN"] = civ_token
                if gcs_tok:
                    env_vars["XIAOXI_GCS_RO_TOKEN"] = gcs_tok

                def _on_ln(ln: str) -> None:
                    if ln.startswith("[STEP]"):
                        _progress(ln.replace("[STEP] ", ""))
                    elif ln.startswith("[DL_OK]"):
                        _progress("📥 " + ln.replace("[DL_OK] ", ""))

                rc, out = exec_python_stream(
                    script,
                    cfg=cfg,
                    timeout=720.0 if need_video else 480.0,
                    env_vars=env_vars,
                    on_line=_on_ln,
                )
                if rc != 0 or "XIAOXI_PROVISION_OK" not in out:
                    raise RuntimeError(f"Colab ComfyUI 初始化失败: {_scrub_tokens(out[-600:], (civ_token, gcs_tok))}")
                _save_state(image_ready=True, video_ready=bool(need_video))
                if need_video:
                    exec_python_stream("import pathlib, time; pathlib.Path('/tmp/xiaoxi_video_ready').write_text(str(time.time()))", cfg=cfg, timeout=30.0)
            elif need_video and not st.get("video_ready"):
                ensure_video_models_ready(cfg, gpu_mode=gpu_mode)

            touch_activity()
            return get_session_status(cfg)
        except Exception:
            if newly_allocated:
                log.warning("Colab 新分配会话部署失败/超时，立即自动 stop_session 止损防止持续计费")
                try:
                    stop_session(cfg)
                except Exception as stop_exc:
                    log.warning("自动回收 Colab 会话失败: %s", stop_exc)
            raise


def ensure_tunnel_and_comfy(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    timeout_sec: int = 480,
    gpu_mode: str = "",
    need_video: bool = False,
) -> Tuple[int, Dict[str, Any], float]:
    """统一入口（与 gcp_krea2_client.ensure_tunnel_and_comfy 签名兼容）：
    返回 (local_port, vm_info, wake_sec)。
    """
    t0 = time.time()
    p = get_colab_params(cfg)
    local_port = _TUNNEL_PORT or p["local_port"]
    touch_activity()

    # 热机快速通道
    if _is_comfy_healthy(local_port):
        st = _load_state()
        if st.get("endpoint") and st.get("image_ready"):
            if not need_video or st.get("video_ready"):
                return local_port, {"status": "RUNNING", "gpu": st.get("gpu", "G4"), "endpoint": st["endpoint"], "backend": "colab"}, 0.0

    st = ensure_ready(cfg, gpu_mode=gpu_mode, need_video=need_video)
    _progress("🔗 正在建立加密 SSH 压缩隧道（127.0.0.1:18188）…")
    port = ensure_tunnel(st["endpoint"], cfg, timeout_sec=min(60.0, float(timeout_sec)))
    touch_activity()
    return port, {
        "status": "RUNNING",
        "gpu": st["gpu"],
        "endpoint": st["endpoint"],
        "backend": "colab",
        "image_ready": st["image_ready"],
        "video_ready": st["video_ready"],
    }, round(time.time() - t0, 2)


# --------------------------------------------------------------------------- ComfyUI prompt_id persistence & recovery
def _eff_memory_home(memory_home: str = "", cfg: Optional[Dict[str, Any]] = None) -> str:
    if str(memory_home or "").strip():
        return str(memory_home).strip()
    if isinstance(cfg, dict) and str(cfg.get("memory_home") or "").strip():
        return str(cfg["memory_home"]).strip()
    return str(MEMORY_HOME)


def compute_comfy_fingerprint(
    workflow: Any,
    *,
    prompt_text: str = "",
    seed: Optional[int] = None,
    endpoint: str = "",
) -> str:
    import gcp_krea2_client as gcp

    return gcp.compute_comfy_fingerprint(workflow, prompt_text=prompt_text, seed=seed, endpoint=endpoint)


def load_pending_comfy_jobs(
    *,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    prune_expired: bool = True,
) -> List[Dict[str, Any]]:
    import gcp_krea2_client as gcp

    return gcp.load_pending_comfy_jobs(
        memory_home=_eff_memory_home(memory_home, cfg),
        cfg=cfg,
        prune_expired=prune_expired,
    )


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
    import gcp_krea2_client as gcp

    return gcp.record_pending_comfy_job(
        prompt_id,
        fingerprint=fingerprint,
        comfy_url=comfy_url,
        meta=meta,
        submitted_at=submitted_at,
        memory_home=_eff_memory_home(memory_home, cfg),
        cfg=cfg,
    )


def remove_pending_comfy_job(
    prompt_id: str = "",
    *,
    fingerprint: str = "",
    comfy_url: str = "",
    endpoint: str = "",
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    import gcp_krea2_client as gcp

    return gcp.remove_pending_comfy_job(
        prompt_id,
        fingerprint=fingerprint,
        comfy_url=comfy_url,
        endpoint=endpoint,
        memory_home=_eff_memory_home(memory_home, cfg),
        cfg=cfg,
    )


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
    """检查同 comfy_url 是否已有未过期（<30min）的挂起 ComfyUI 任务，已完成则直接拉取并返回成品图片。"""
    import gcp_krea2_client as gcp

    return gcp.recover_pending_comfy_job(
        fingerprint=fingerprint,
        prompt_id=prompt_id,
        comfy_url=comfy_url,
        local_port=local_port,
        memory_home=_eff_memory_home(memory_home, cfg),
        cfg=cfg,
        wait_if_running_sec=wait_if_running_sec,
        min_image_bytes=min_image_bytes,
    )


def submit_comfy_prompt(
    local_port: int,
    workflow: Dict[str, Any],
    *,
    client_id: str = "",
    prompt_text: str = "",
    seed: Optional[int] = None,
    endpoint: str = "",
    meta: Optional[Dict[str, Any]] = None,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
    wait_if_running_sec: float = 0.0,
    min_image_bytes: int = 1,
) -> Dict[str, Any]:
    """经本地隧道向 Colab ComfyUI 提交 /prompt（先尝试恢复同指纹未过期挂起任务，避免重复提交）。"""
    import gcp_krea2_client as gcp

    eff_mh = _eff_memory_home(memory_home, cfg)
    eff_ep = str(endpoint or _load_state().get("endpoint") or "").strip()
    comfy_url = f"http://127.0.0.1:{int(local_port)}"
    fp = compute_comfy_fingerprint(workflow, prompt_text=prompt_text, seed=seed, endpoint=eff_ep)

    recovered = recover_pending_comfy_job(
        fingerprint=fp,
        comfy_url=comfy_url,
        memory_home=eff_mh,
        cfg=cfg,
        wait_if_running_sec=wait_if_running_sec,
        min_image_bytes=min_image_bytes,
    )
    if recovered and recovered.get("ok"):
        return recovered

    touch_activity()
    cid = str(client_id or uuid.uuid4().hex[:12])
    job_meta = dict(meta or {})
    if eff_ep and "endpoint" not in job_meta:
        job_meta["endpoint"] = eff_ep
    if seed is not None and "seed" not in job_meta:
        job_meta["seed"] = seed

    resp = gcp._comfy_http_post_json(
        int(local_port),
        "/prompt",
        {"prompt": workflow, "client_id": cid},
        timeout=timeout,
        fingerprint=fp,
        meta=job_meta,
        memory_home=eff_mh,
        cfg=cfg,
        persist_pending=True,
    )
    pid = str(resp.get("prompt_id") or "").strip()
    if not pid:
        raise RuntimeError(f"ComfyUI 拒绝提交工作流: {resp}")
    return {
        "ok": True,
        "recovered": False,
        "prompt_id": pid,
        "fingerprint": fp,
        "comfy_url": comfy_url,
        "response": resp,
    }


def poll_comfy_history(
    local_port: int,
    prompt_id: str,
    *,
    timeout_sec: float = 240.0,
    poll_interval_sec: float = 1.5,
    memory_home: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    min_image_bytes: int = 1,
) -> Dict[str, Any]:
    """轮询 Colab ComfyUI /history/{prompt_id} 直至出图完成并下载，同时自动清理 comfy_pending.json 记录。"""
    import urllib.parse
    import gcp_krea2_client as gcp

    eff_mh = _eff_memory_home(memory_home, cfg)
    comfy_url = f"http://127.0.0.1:{int(local_port)}"
    t0 = time.time()
    while time.time() - t0 < float(timeout_sec):
        hist = gcp._comfy_url_get(comfy_url, f"/history/{prompt_id}", timeout=15.0)
        if isinstance(hist, dict) and prompt_id in hist:
            rec = hist[prompt_id] or {}
            status = rec.get("status") or {}
            if status.get("status_str") == "error":
                remove_pending_comfy_job(prompt_id, memory_home=eff_mh, cfg=cfg)
                raise RuntimeError(f"ComfyUI 执行出错: {json.dumps(status, ensure_ascii=False)[:300]}")
            img_meta = gcp._extract_first_comfy_image(rec)
            if img_meta:
                q = urllib.parse.urlencode(
                    {
                        "filename": img_meta.get("filename", ""),
                        "subfolder": img_meta.get("subfolder", ""),
                        "type": img_meta.get("type", "output"),
                    }
                )
                img_bytes = gcp._comfy_url_get(comfy_url, f"/view?{q}", timeout=30.0)
                if not isinstance(img_bytes, (bytes, bytearray)) or len(img_bytes) < max(1, int(min_image_bytes)):
                    remove_pending_comfy_job(prompt_id, memory_home=eff_mh, cfg=cfg)
                    raise RuntimeError("从 ComfyUI 下载图片字节失败或为空")
                remove_pending_comfy_job(prompt_id, memory_home=eff_mh, cfg=cfg)
                touch_activity()
                return {
                    "ok": True,
                    "prompt_id": prompt_id,
                    "image_bytes": bytes(img_bytes),
                    "image_meta": img_meta,
                    "elapsed_sec": round(time.time() - t0, 2),
                }
        time.sleep(max(0.1, float(poll_interval_sec)))
    raise TimeoutError(f"等待 ComfyUI 任务 {prompt_id} 超时 ({timeout_sec}s)")


# --------------------------------------------------------------------------- remote inspection & sync
def probe_remote_activity(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """经 `colab exec` 查询远程 ComfyUI 队列、:8188 活跃连接数与模型就绪标记（不触发 :8188 活跃）。"""
    code = f'''
import json, os, subprocess, urllib.request
res = {{"queue_busy": False, "webui_clients": 0, "image_ready": os.path.isfile("/tmp/xiaoxi_image_ready"), "video_ready": os.path.isfile("/tmp/xiaoxi_video_ready")}}
try:
    with urllib.request.urlopen("http://127.0.0.1:8188/queue", timeout=3) as r:
        q = json.loads(r.read().decode("utf-8"))
    res["queue_busy"] = bool(q.get("queue_running") or q.get("queue_pending"))
except Exception:
    pass
try:
    out = subprocess.check_output(["ss", "-tn", "state", "established", "( sport = :8188 )"], text=True, timeout=3)
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("Recv-Q")]
    res["webui_clients"] = len(lines)
except Exception:
    pass
print("PROBE_JSON:" + json.dumps(res))
'''
    try:
        r = exec_python(code, cfg=cfg, timeout=35.0)
        for ln in _strip_ansi(r.stdout or "").splitlines():
            if ln.startswith("PROBE_JSON:"):
                d = json.loads(ln[len("PROBE_JSON:"):])
                d["probe_ok"] = True
                _save_state(image_ready=bool(d.get("image_ready")), video_ready=bool(d.get("video_ready")))
                return d
    except Exception as exc:
        log.debug("probe_remote_activity err: %s", exc)
    return {"probe_ok": False, "queue_busy": False, "webui_clients": 0, "image_ready": False, "video_ready": False}


def list_remote_outputs(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    code = f'''
import json, os
root = "{REMOTE_COMFY_DIR}/output"
exts = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov")
out = []
if os.path.isdir(root):
    for dp, dn, fn in os.walk(root):
        for f in fn:
            if not f.lower().endswith(exts):
                continue
            if f.startswith(("xiaoxi_krea2", "xiaoxi_h3", "ComfyUI_temp")):
                continue
            p = os.path.join(dp, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append({{"rel": os.path.relpath(p, root), "size": st.st_size, "mtime": st.st_mtime}})
out.sort(key=lambda x: -x["mtime"])
print("OUTPUTS_JSON:" + json.dumps(out[:400]))
'''
    r = exec_python(code, cfg=cfg, timeout=45.0)
    for ln in _strip_ansi(r.stdout or "").splitlines():
        if ln.startswith("OUTPUTS_JSON:"):
            return json.loads(ln[len("OUTPUTS_JSON:"):])
    return []


def seed_workflows(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    wfs = _read_seed_workflows()
    if not wfs:
        return {"ok": False, "error": "本地无预置工作流"}
    b64 = base64.b64encode(json.dumps(wfs, ensure_ascii=False).encode("utf-8")).decode("ascii")
    code = f'''
import base64, json, pathlib
wfs = json.loads(base64.b64decode("{b64}").decode("utf-8"))
d = pathlib.Path("{REMOTE_COMFY_DIR}/user/default/workflows")
d.mkdir(parents=True, exist_ok=True)
for k, v in wfs.items():
    (d / k).write_text(v, encoding="utf-8")
print("SEEDED_OK:" + str(len(wfs)))
'''
    r = exec_python(code, cfg=cfg, timeout=40.0)
    ok = r.returncode == 0 and "SEEDED_OK:" in (r.stdout or "")
    return {"ok": ok, "pushed": list(wfs.keys()) if ok else []}


def install_lora_on_colab(download_url: str, filename: str, *, token: str = "", cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """在当前运行的 Colab 会话里直接安装一个 Civitai LoRA（不回显 Token）。"""
    raw_fn = str(filename or "").strip()
    safe_fn = os.path.basename(raw_fn)
    if (
        not safe_fn
        or safe_fn != raw_fn
        or safe_fn in (".", "..")
        or not _SAFE_LORA_FN_RE.fullmatch(safe_fn)
    ):
        return {"ok": False, "error": f"非法的 LoRA 文件名: {filename!r}"}
    code = f'''
import json, os, re, shutil, subprocess
dest = os.path.join({json.dumps(REMOTE_COMFY_DIR)}, "models", "loras", {json.dumps(safe_fn)})
tok = os.environ.get("XIAOXI_CIVITAI_TOKEN", "").strip()
url = {json.dumps(download_url)}
if tok and "token=" not in url:
    url += ("&" if "?" in url else "?") + "token=" + tok
os.makedirs(os.path.dirname(dest), exist_ok=True)
def _scrub(s):
    s = re.sub(r"(?i)([?&]token=)[^&\\s\\x22\\x27]+", r"\\1***", str(s or ""))
    return s.replace(tok, "***") if tok else s
aria = shutil.which("aria2c")
dl_ok = False
dl_err = ""
if aria:
    r = subprocess.run([aria, "-x", "8", "-s", "8", "--file-allocation=none", "--allow-overwrite=true", "-d", os.path.dirname(dest), "-o", os.path.basename(dest), url], capture_output=True, text=True)
    if r.returncode == 0:
        dl_ok = True
    else:
        dl_err = _scrub((r.stderr or r.stdout or "")[-200:])
if not dl_ok:
    r2 = subprocess.run(["curl", "-fsSL", "-L", "-o", dest, url], capture_output=True, text=True)
    if r2.returncode == 0:
        dl_ok = True
    else:
        dl_err = _scrub((r2.stderr or r2.stdout or f"curl exit {{r2.returncode}}")[-200:])
if not dl_ok:
    if os.path.isfile(dest):
        os.remove(dest)
    print("LORA_RES:" + json.dumps({{"ok": False, "error": dl_err or "download failed"}}))
else:
    sz = os.path.getsize(dest) if os.path.isfile(dest) else 0
    with open(dest, "rb") as fh:
        head = fh.read(64)
    if sz < 100_000 or head.lstrip().startswith((b"<", b"{{")):
        if os.path.isfile(dest):
            os.remove(dest)
        print("LORA_RES:" + json.dumps({{"ok": False, "error": "下载校验失败（非有效 safetensors）"}}))
    else:
        print("LORA_RES:" + json.dumps({{"ok": True, "size_mb": round(sz / 1048576.0, 2)}}))
'''
    r = exec_python(code, cfg=cfg, timeout=240.0, env_vars={"XIAOXI_CIVITAI_TOKEN": token} if token else None)
    for ln in _strip_ansi(r.stdout or "").splitlines():
        if ln.startswith("LORA_RES:"):
            return json.loads(ln[len("LORA_RES:"):])
    raw_err = _strip_ansi(r.stderr or r.stdout or "exec failed")
    return {"ok": False, "error": _scrub_tokens(raw_err, (token,))[-240:]}


def remove_lora_on_colab(filename: str, *, cfg: Optional[Dict[str, Any]] = None) -> bool:
    raw_fn = str(filename or "").strip()
    safe_fn = os.path.basename(raw_fn)
    if (
        not safe_fn
        or safe_fn != raw_fn
        or safe_fn in (".", "..")
        or not _SAFE_LORA_FN_RE.fullmatch(safe_fn)
    ):
        return False
    code = (
        f"import os; "
        f"p=os.path.join({json.dumps(REMOTE_COMFY_DIR)}, 'models', 'loras', {json.dumps(safe_fn)}); "
        f"os.path.exists(p) and os.remove(p); print('RM_OK')"
    )
    r = exec_python(code, cfg=cfg, timeout=30.0)
    return r.returncode == 0 and "RM_OK" in (r.stdout or "")
