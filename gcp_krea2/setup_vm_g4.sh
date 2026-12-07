#!/usr/bin/env bash
set -euo pipefail

# Prevent auto-shutdown during initial provisioning (always cleaned up on exit)
sudo touch /run/xiaoxi_keepalive
trap 'sudo rm -f /run/xiaoxi_keepalive' EXIT

echo "=== [1/7] Checking GPU Driver & System Packages ==="
sudo apt-get update -y
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  git python3-venv python3-pip curl aria2 ffmpeg libgl1 libglib2.0-0 iproute2 build-essential

if ! nvidia-smi >/dev/null 2>&1; then
  echo "[GPU] Installing official GCP G4 fractional vGPU driver (580.159.03-grid-gcp)"
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    "linux-headers-$(uname -r)" gcc g++ make dkms pciutils bison flex || true
  TOKEN=$(curl -fsS -H "Metadata-Flavor: Google" http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
  curl -fsSL -H "Authorization: Bearer ${TOKEN}" \
    -o /tmp/NVIDIA-Linux-x86_64-580.159.03-grid-gcp.run \
    "https://storage.googleapis.com/storage/v1/b/gce-nvidia-vgpu-drivers/o/G4_VGPU%2FNVIDIA-Linux-x86_64-580.159.03-grid-gcp.run?alt=media"
  chmod +x /tmp/NVIDIA-Linux-x86_64-580.159.03-grid-gcp.run
  sudo /tmp/NVIDIA-Linux-x86_64-580.159.03-grid-gcp.run -s --dkms
  rm -f /tmp/NVIDIA-Linux-x86_64-580.159.03-grid-gcp.run
fi
nvidia-smi

echo "=== [2/7] Cloning ComfyUI + Custom Nodes ==="
sudo mkdir -p /opt/ComfyUI
sudo chown -R "$USER":"$USER" /opt/ComfyUI
if [ ! -d /opt/ComfyUI/.git ]; then
  git clone --depth 1 https://github.com/Comfy-Org/ComfyUI.git /opt/ComfyUI
fi
mkdir -p /opt/ComfyUI/custom_nodes

clone_node() {
  local url="$1"
  local dir="$2"
  if [ ! -d "/opt/ComfyUI/custom_nodes/${dir}/.git" ]; then
    git clone --depth 1 "$url" "/opt/ComfyUI/custom_nodes/${dir}" || true
  fi
}

clone_node "https://github.com/lingdongbudong/Comfyui-K2-Editorial.git" "Comfyui-K2-Editorial"
clone_node "https://github.com/ltdrdata/ComfyUI-Manager.git" "ComfyUI-Manager"
clone_node "https://github.com/willmiao/ComfyUI-Lora-Manager.git" "ComfyUI-Lora-Manager"
clone_node "https://github.com/ClownsharkBatwing/RES4LYF.git" "RES4LYF"

echo "=== [3/7] Creating Python venv & Installing PyTorch cu130 (Blackwell sm_120) ==="
if [ ! -d /opt/ComfyUI/venv ]; then
  python3 -m venv /opt/ComfyUI/venv
fi
source /opt/ComfyUI/venv/bin/activate
pip install --upgrade pip wheel setuptools
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu130
pip install -r /opt/ComfyUI/requirements.txt
pip install "huggingface_hub[hf_transfer]"

for req in \
  /opt/ComfyUI/custom_nodes/ComfyUI-Manager/requirements.txt \
  /opt/ComfyUI/custom_nodes/ComfyUI-Lora-Manager/requirements.txt \
  /opt/ComfyUI/custom_nodes/RES4LYF/requirements.txt; do
  if [ -f "$req" ]; then
    pip install -r "$req" || true
  fi
done

echo "=== [4/7] Registering XiaoXi Character in Comfyui-K2-Editorial ==="
python3 - <<'PY'
import json, pathlib
p = pathlib.Path("/opt/ComfyUI/custom_nodes/Comfyui-K2-Editorial/presets/characters.json")
if p.is_file():
    data = json.loads(p.read_text(encoding="utf-8"))
    xiaoxi_entry = {
        "name": "XiaoXi (DeepSeek Whale Girl)",
        "feature_clause": "featuring deepseek_whale_girl XiaoXi as the only physical character",
        "short": "XiaoXi",
        "identity": (
            "Preserve her unmistakable canonical identity as deepseek_whale_girl (XiaoXi): luminous ocean-blue anime eyes, "
            "long wavy gradient navy-to-azure blue hair with signature curved ahoge strand on top, adorable navy-blue whale-fin ears "
            "on the sides of her head adorned with small light-blue hair bows, youthful anime facial structure, slim graceful proportions, "
            "and a starry deep-navy blue whale tail visible behind her. Keep her face, eyes, whale-fin ears, ribbons, and starry whale tail "
            "immediately readable even inside this dense editorial structure."
        ),
        "hair_desc": "long wavy gradient navy-to-azure blue hair with a curved ahoge strand",
        "design_language": "her recognizable deep-sea whale-girl anime design language",
        "accent": "ocean-blue",
        "palette": [
            ["pure white, pearl white and pale silver", 58],
            ["deep ocean navy and midnight indigo", 18],
            ["luminous azure and aqua cyan", 10],
            ["starlit sapphire and cobalt", 6],
            ["mirror silver and glass contrast", 5],
            ["champagne gold", 2],
            ["soft seafoam shimmer", 1],
        ],
        "ink": "cobalt",
        "block": "navy",
        "stain": "aqua",
        "metal": "champagne-gold",
        "minor": "seafoam",
        "guard": "no duplicate XiaoXi, no generic girl, no missing whale-fin ears or starry navy whale tail",
        "zh": "大肥鱼小汐",
        "work": "XiaoXi",
        "thumb": "xiaoxi",
        "curated": True,
    }
    if isinstance(data, dict):
        if "characters" in data and isinstance(data["characters"], dict):
            data["characters"]["xiaoxi"] = xiaoxi_entry
        else:
            data["xiaoxi"] = xiaoxi_entry
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print("[OK] Registered xiaoxi in", p)
PY

echo "=== [5/7] Downloading Krea-2 Turbo FP8 + MiniMax H3 (33B) Weights ==="
mkdir -p /opt/ComfyUI/models/diffusion_models \
         /opt/ComfyUI/models/text_encoders \
         /opt/ComfyUI/models/vae \
         /opt/ComfyUI/models/loras \
         /opt/ComfyUI/models/embeddings

HF_HUB_ENABLE_HF_TRANSFER=1 python3 - <<'PY'
import os, shutil
from huggingface_hub import hf_hub_download

DOWNLOADS = [
    # --- Krea 2 Turbo FP8 (~19.1 GB) ---
    ("Comfy-Org/Krea-2", "diffusion_models/krea2_turbo_fp8_scaled.safetensors", "/opt/ComfyUI/models/diffusion_models/krea2_turbo_fp8_scaled.safetensors", 1_000_000_000),
    ("Comfy-Org/Krea-2", "text_encoders/qwen3vl_4b_fp8_scaled.safetensors", "/opt/ComfyUI/models/text_encoders/qwen3vl_4b_fp8_scaled.safetensors", 1_000_000_000),
    ("Comfy-Org/Krea-2", "vae/qwen_image_vae.safetensors", "/opt/ComfyUI/models/vae/qwen_image_vae.safetensors", 100_000_000),
    ("Comfy-Org/Krea-2", "loras/krea2_retroanime.safetensors", "/opt/ComfyUI/models/loras/krea2_retroanime.safetensors", 100_000_000),
    # --- MiniMax H3 (33B) FL2VA + Audio + Turbo LoRAs (~44.0 GB) ---
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", "/opt/ComfyUI/models/diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", 1_000_000_000),
    ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "/opt/ComfyUI/models/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", 1_000_000_000),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_int8_convrot.safetensors", "/opt/ComfyUI/models/vae/minimax_h3_video_vae_int8_convrot.safetensors", 1_000_000_000),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors", "/opt/ComfyUI/models/vae/minimax_h3_audio_vae_fp32.safetensors", 100_000_000),
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", "/opt/ComfyUI/models/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", 500_000_000),
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors", "/opt/ComfyUI/models/loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors", 500_000_000),
]

for repo, remote, dest, min_bytes in DOWNLOADS:
    if os.path.isfile(dest) and os.path.getsize(dest) >= min_bytes:
        print(f"[SKIP] {dest} ({os.path.getsize(dest)/1e9:.2f} GB)", flush=True)
        continue
    print(f"[DL] {repo}/{remote} -> {dest}", flush=True)
    cached = hf_hub_download(repo_id=repo, filename=remote, local_dir="/tmp/hf_studio_dl")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(cached, dest)
    print(f"[OK] {dest} ({os.path.getsize(dest)/1e9:.2f} GB)", flush=True)

shutil.rmtree("/tmp/hf_studio_dl", ignore_errors=True)
PY

echo "=== [6/7] Installing ComfyUI systemd service (loopback 127.0.0.1:8188) ==="
RUN_USER="$USER"
sudo tee /etc/systemd/system/comfyui.service >/dev/null <<EOF
[Unit]
Description=ComfyUI Studio Server (Krea-2 + MiniMax-H3, Loopback Only)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=/opt/ComfyUI
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/ComfyUI/venv/bin/python /opt/ComfyUI/main.py --listen 127.0.0.1 --port 8188 --disable-cuda-malloc --disable-dynamic-vram
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

echo "=== [7/7] Installing Auto-Idle-Shutdown Guardrail (default 8 min) ==="
echo "8" | sudo tee /etc/xiaoxi-idle-minutes >/dev/null

sudo tee /usr/local/bin/xiaoxi-idle-watch.py >/dev/null <<'PY'
#!/usr/bin/env python3
"""Auto-poweroff Cloud GPU VM after N minutes of ComfyUI + SSH-tunnel inactivity."""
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

for i in $(seq 1 40); do
  if curl -fsS http://127.0.0.1:8188/system_stats >/dev/null 2>&1; then
    echo "=== ComfyUI READY on 127.0.0.1:8188 ==="
    curl -fsS http://127.0.0.1:8188/system_stats | head -c 500
    echo ""
    break
  fi
  sleep 2
done

df -h /
echo "=== G4 STUDIO SETUP COMPLETE ==="
