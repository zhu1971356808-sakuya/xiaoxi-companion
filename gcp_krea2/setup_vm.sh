#!/usr/bin/env bash
set -euo pipefail

# Prevent auto-shutdown during initial provisioning (always cleaned up on exit)
sudo touch /run/xiaoxi_keepalive
trap 'sudo rm -f /run/xiaoxi_keepalive' EXIT

echo "=== [1/6] Checking GPU & System Packages ==="
nvidia-smi
sudo apt-get update -y
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  git python3-venv python3-pip curl aria2 libgl1 libglib2.0-0 iproute2

echo "=== [2/6] Cloning ComfyUI + Comfyui-K2-Editorial ==="
sudo mkdir -p /opt/ComfyUI
sudo chown -R "$USER":"$USER" /opt/ComfyUI
if [ ! -d /opt/ComfyUI/.git ]; then
  git clone --depth 1 https://github.com/Comfy-Org/ComfyUI.git /opt/ComfyUI
fi
mkdir -p /opt/ComfyUI/custom_nodes
if [ ! -d /opt/ComfyUI/custom_nodes/Comfyui-K2-Editorial/.git ]; then
  git clone --depth 1 https://github.com/lingdongbudong/Comfyui-K2-Editorial.git \
    /opt/ComfyUI/custom_nodes/Comfyui-K2-Editorial || true
fi

echo "=== [3/6] Creating Python venv & Installing PyTorch + Dependencies ==="
if [ ! -d /opt/ComfyUI/venv ]; then
  python3 -m venv /opt/ComfyUI/venv
fi
source /opt/ComfyUI/venv/bin/activate
pip install --upgrade pip wheel
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu126
pip install -r /opt/ComfyUI/requirements.txt
pip install "huggingface_hub[hf_transfer]"

echo "=== [4/6] Downloading Krea-2 Turbo FP8 + Qwen3-VL FP8 + VAE ==="
mkdir -p /opt/ComfyUI/models/diffusion_models \
         /opt/ComfyUI/models/text_encoders \
         /opt/ComfyUI/models/vae \
         /opt/ComfyUI/models/loras

HF_HUB_ENABLE_HF_TRANSFER=1 python3 - <<'PY'
import os, shutil
from huggingface_hub import hf_hub_download

REPO = "Comfy-Org/Krea-2"
FILES = [
    ("diffusion_models/krea2_turbo_fp8_scaled.safetensors", "/opt/ComfyUI/models/diffusion_models/krea2_turbo_fp8_scaled.safetensors"),
    ("text_encoders/qwen3vl_4b_fp8_scaled.safetensors", "/opt/ComfyUI/models/text_encoders/qwen3vl_4b_fp8_scaled.safetensors"),
    ("vae/qwen_image_vae.safetensors", "/opt/ComfyUI/models/vae/qwen_image_vae.safetensors"),
    ("loras/krea2_retroanime.safetensors", "/opt/ComfyUI/models/loras/krea2_retroanime.safetensors"),
]
for remote, dest in FILES:
    if os.path.isfile(dest) and os.path.getsize(dest) > 100_000_000:
        print(f"[SKIP] {dest} already exists ({os.path.getsize(dest)/1e9:.2f} GB)")
        continue
    print(f"[DL] {REPO}/{remote} -> {dest}")
    cached = hf_hub_download(repo_id=REPO, filename=remote, local_dir="/tmp/hf_krea2_dl")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(cached, dest)
    print(f"[OK] {dest} ({os.path.getsize(dest)/1e9:.2f} GB)")
shutil.rmtree("/tmp/hf_krea2_dl", ignore_errors=True)
PY

echo "=== [5/6] Installing ComfyUI systemd service (loopback 127.0.0.1:8188) ==="
RUN_USER="$USER"
sudo tee /etc/systemd/system/comfyui.service >/dev/null <<EOF
[Unit]
Description=ComfyUI Krea-2 Server (Loopback Only)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=/opt/ComfyUI
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/ComfyUI/venv/bin/python /opt/ComfyUI/main.py --listen 127.0.0.1 --port 8188
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

echo "=== [6/6] Installing Auto-Idle-Shutdown Guardrail (default 8 min) ==="
echo "8" | sudo tee /etc/xiaoxi-idle-minutes >/dev/null

sudo tee /usr/local/bin/xiaoxi-idle-watch.py >/dev/null <<'PY'
#!/usr/bin/env python3
"""Auto-poweroff Spot L4 VM after N minutes of ComfyUI + SSH-tunnel inactivity."""
import json
import os
import subprocess
import time
import urllib.request

COMFY_QUEUE_URL = "http://127.0.0.1:8188/queue"
KEEPALIVE_FILE = "/run/xiaoxi_keepalive"
KEEPALIVE_MAX_AGE_SEC = 60 * 60.0
MAX_EMPTY_QUEUE_SEC = 45 * 60.0
ACTIVITY_FILE = "/tmp/xiaoxi_last_activity"
IDLE_CONF_FILE = "/etc/xiaoxi-idle-minutes"
CHECK_INTERVAL = 30


def get_idle_minutes() -> float:
    try:
        v = float(open(IDLE_CONF_FILE, encoding="utf-8").read().strip())
        return max(3.0, min(120.0, v))
    except Exception:
        return 8.0


def comfy_busy() -> bool:
    try:
        with urllib.request.urlopen(COMFY_QUEUE_URL, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("queue_running") or data.get("queue_pending"):
            return True
    except Exception:
        pass
    return False


def has_active_webui_client() -> bool:
    """If user has an active WebSocket/HTTP connection on :8188 (e.g. WebUI open), stay awake."""
    try:
        out = subprocess.check_output(
            ["ss", "-tn", "state", "established", "( sport = :8188 )"],
            text=True,
            timeout=3,
        )
        lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("Recv-Q")]
        return len(lines) > 0
    except Exception:
        return False


def main() -> None:
    boot_ts = time.time()
    last_active = boot_ts
    last_queue_busy = boot_ts
    while True:
        time.sleep(CHECK_INTERVAL)
        now = time.time()
        limit_sec = get_idle_minutes() * 60.0

        if os.path.exists(KEEPALIVE_FILE):
            try:
                ka_age = now - os.path.getmtime(KEEPALIVE_FILE)
            except OSError:
                ka_age = 0.0
            if ka_age > KEEPALIVE_MAX_AGE_SEC:
                print(f"[xiaoxi-idle] Stale keepalive ({ka_age:.0f}s > {KEEPALIVE_MAX_AGE_SEC:.0f}s), unlinking {KEEPALIVE_FILE}.", flush=True)
                try:
                    os.unlink(KEEPALIVE_FILE)
                except OSError:
                    pass
            else:
                last_active = now
                last_queue_busy = now
                continue

        if os.path.exists(ACTIVITY_FILE):
            try:
                mt = os.path.getmtime(ACTIVITY_FILE)
                if mt > last_active:
                    last_active = mt
                if mt > last_queue_busy:
                    last_queue_busy = mt
            except Exception:
                pass

        if comfy_busy():
            last_active = now
            last_queue_busy = now
            continue

        if has_active_webui_client():
            empty_q_sec = now - last_queue_busy
            if empty_q_sec >= MAX_EMPTY_QUEUE_SEC:
                print(
                    f"[xiaoxi-idle] Hard cap reached: /queue empty for {empty_q_sec:.0f}s (>= {MAX_EMPTY_QUEUE_SEC:.0f}s) "
                    "despite idle WebUI socket. Powering off VM to prevent runaway billing.",
                    flush=True,
                )
                subprocess.run(["/sbin/poweroff"], check=False)
                return
            last_active = now
            continue

        idle_sec = now - last_active
        up_sec = now - boot_ts
        if up_sec >= limit_sec and idle_sec >= limit_sec:
            print(f"[xiaoxi-idle] Idle for {idle_sec:.0f}s (>= {limit_sec:.0f}s). Powering off VM to save credits.", flush=True)
            subprocess.run(["/sbin/poweroff"], check=False)
            return


if __name__ == "__main__":
    main()
PY
sudo chmod +x /usr/local/bin/xiaoxi-idle-watch.py

sudo tee /etc/systemd/system/xiaoxi-idle-shutdown.service >/dev/null <<'EOF'
[Unit]
Description=XiaoXi Auto-Idle-Shutdown Watchdog
After=comfyui.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/xiaoxi-idle-watch.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now comfyui.service
sudo systemctl enable --now xiaoxi-idle-shutdown.service

# Wait for ComfyUI HTTP ready
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8188/system_stats >/dev/null 2>&1; then
    echo "=== ComfyUI READY on 127.0.0.1:8188 ==="
    curl -fsS http://127.0.0.1:8188/system_stats | head -c 500
    echo ""
    break
  fi
  sleep 2
done

echo "=== SETUP COMPLETE (/run/xiaoxi_keepalive auto-cleaned on exit) ==="
