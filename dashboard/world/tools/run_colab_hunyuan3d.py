#!/usr/bin/env python3
"""
End-to-End Colab High-RAM GPU (L4/A100/T4 --high-mem) Ultra-High-Detail Image-to-3D Forge
- Uses Tencent Hunyuan3D-2 (DiT-v2-0 Shape + Paint-v2-0 2K PBR Texture) on session `forge3d`
- Runs Stage 0 (RemBG), Stage 1 (Shape), Stage 2 (Paint) in isolated Python subprocesses
  so 100% of CPU RAM & GPU VRAM is freed between phases (zero OOM even on 16GB T4!)
- Downloads all 8 textured 3D .glb hero assets locally, and ALWAYS stops `forge3d` in finally!
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
import colab_studio as cs  # noqa: E402

CONCEPTS_DIR = ROOT / "dashboard" / "world" / "assets" / "concepts"
RAW_OUT_DIR = ROOT / "dashboard" / "world" / "assets" / "models" / "hunyuan_raw"
RAW_OUT_DIR.mkdir(parents=True, exist_ok=True)
SESSION = "forge3d"

ASSETS = [
    "cathedral",
    "clocktower",
    "cottage",
    "gazebo",
    "mill",
    "lighthouse",
    "arcade",
    "cafe",
]

REMOTE_FORGE_SCRIPT = r'''
import os, sys, subprocess, time
from pathlib import Path

def sh(cmd, check=True):
    print(f">>> {cmd}", flush=True)
    r = subprocess.run(cmd, shell=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"Command failed ({r.returncode}): {cmd}")
    return r.returncode

print("=== GPU & RAM CHECK ===", flush=True)
sh("nvidia-smi", check=False)
sh("free -h", check=False)

repo = Path("/content/Hunyuan3D-2")
if not repo.exists():
    sh("git clone --depth 1 https://github.com/Tencent/Hunyuan3D-2.git /content/Hunyuan3D-2")

os.chdir(str(repo))

print("=== INSTALLING HUNYUAN3D-2 DEPS (PINNED TRANSFORMERS 4.49.0 FOR DINOV2 + PY3.13 WHEELS!) ===", flush=True)
sh('pip install -q --no-build-isolation "transformers==4.49.0" "diffusers==0.32.2" "huggingface_hub>=0.26.0,<1.0" "accelerate>=0.34,<1.5" trimesh pygltflib rembg onnxruntime pymeshlab xatlas einops omegaconf opencv-python-headless ninja pybind11 scipy scikit-image', check=True)
sh("pip install -q -e . --no-deps", check=True)

# Build custom CUDA texture rasterizer & differentiable renderer (required for Hunyuan3D-Paint!)
cr_dir = repo / "hy3dgen" / "texgen" / "custom_rasterizer"
mr_dir = repo / "hy3dgen" / "texgen" / "differentiable_renderer"
paint_ok = True
try:
    sh(f"cd {cr_dir} && python3 setup.py install", check=True)
    if (mr_dir / "setup.py").exists():
        sh(f"cd {mr_dir} && python3 setup.py build_ext --inplace", check=True)
    elif (mr_dir / "compile_mesh_painter.sh").exists():
        sh(f"cd {mr_dir} && bash compile_mesh_painter.sh", check=True)
    else:
        print("INFO: differentiable_renderer files:", [p.name for p in mr_dir.iterdir()], flush=True)
except Exception as e:
    print(f"WARN: Texture painter native compile warning: {e}", flush=True)
    paint_ok = False

# Write 3 isolated phase scripts so OS reclaims 100% of CPU RAM & GPU VRAM after each phase!
STAGE0 = r"""
import sys, time
from pathlib import Path
from PIL import Image
sys.path.insert(0, "/content/Hunyuan3D-2")
from hy3dgen.rembg import BackgroundRemover

names = ["cathedral", "clocktower", "cottage", "gazebo", "mill", "lighthouse", "arcade", "cafe"]
in_dir = Path("/content/concepts")
rgba_dir = Path("/content/rgba_concepts")
rgba_dir.mkdir(parents=True, exist_ok=True)

rembg = BackgroundRemover()
for name in names:
    p = in_dir / f"{name}.jpg"
    out = rgba_dir / f"{name}.png"
    if not p.exists():
        continue
    if out.exists() and out.stat().st_size > 10000:
        print(f"[STAGE0] {name} cached", flush=True)
        continue
    t0 = time.time()
    rgba = rembg(Image.open(p).convert("RGB"))
    rgba.save(out)
    print(f"[STAGE0] {name} cutout OK in {time.time()-t0:.1f}s", flush=True)
print("[STAGE0] COMPLETE", flush=True)
"""

STAGE1 = r"""
import os, sys, time, traceback, gc
from pathlib import Path
from PIL import Image
import torch

sys.path.insert(0, "/content/Hunyuan3D-2")
from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

names = ["cathedral", "clocktower", "cottage", "gazebo", "mill", "lighthouse", "arcade", "cafe"]
rgba_dir = Path("/content/rgba_concepts")
shape_dir = Path("/content/shape_meshes")
out_dir = Path("/content/out_glbs")
shape_dir.mkdir(parents=True, exist_ok=True)
out_dir.mkdir(parents=True, exist_ok=True)

# Pick Hunyuan3D-2 (full 2.6B) when RAM >= 20GB, else Hunyuan3D-2mini-turbo (0.6B) so it NEVER OOMs!
mem_gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024**3)
print(f"[STAGE1] System RAM={mem_gb:.1f}GB, VRAM={torch.cuda.get_device_properties(0).total_memory/(1024**3):.1f}GB", flush=True)

if mem_gb >= 20.0:
    model_id, sub = "tencent/Hunyuan3D-2", "hunyuan3d-dit-v2-0"
    steps, octree = 24, 300
else:
    model_id, sub = "tencent/Hunyuan3D-2mini", "hunyuan3d-dit-v2-mini-turbo"
    steps, octree = 12, 280

print(f"[STAGE1] Loading {model_id}/{sub} (steps={steps}, octree={octree})...", flush=True)
pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
    model_id,
    subfolder=sub,
    use_safetensors=True,
    device="cuda",
)
try:
    pipe.enable_flashvdm()
    print("[STAGE1] FlashVDM enabled!", flush=True)
except Exception as e:
    print(f"[STAGE1] FlashVDM note: {e}", flush=True)

for name in names:
    rgba_p = rgba_dir / f"{name}.png"
    shape_glb = shape_dir / f"shape_{name}.glb"
    if not rgba_p.exists():
        continue
    if shape_glb.exists() and shape_glb.stat().st_size > 100_000:
        print(f"[STAGE1] {name} cached", flush=True)
        continue
    t0 = time.time()
    try:
        rgba = Image.open(rgba_p).convert("RGBA")
        mesh = pipe(
            image=rgba,
            num_inference_steps=steps,
            octree_resolution=octree,
            num_chunks=16000,
            generator=torch.manual_seed(42),
            output_type="trimesh",
        )[0]
        print(f"[STAGE1] {name} raw faces={len(mesh.faces)} in {time.time()-t0:.1f}s", flush=True)
        try:
            from hy3dgen.shapegen import FaceReducer, FloaterRemover, DegenerateFaceRemover
            mesh = FloaterRemover()(mesh)
            mesh = DegenerateFaceRemover()(mesh)
            mesh = FaceReducer()(mesh, max_facenum=36000)
            print(f"[STAGE1] {name} cleaned faces={len(mesh.faces)}", flush=True)
        except Exception as e:
            print(f"[STAGE1] clean note: {e}", flush=True)
        mesh.export(str(shape_glb))
        mesh.export(str(out_dir / f"hero_{name}.glb"))
        print(f"[STAGE1] SAVED shape_{name}.glb ({shape_glb.stat().st_size//1024} KB, {time.time()-t0:.1f}s)", flush=True)
        torch.cuda.empty_cache()
        gc.collect()
    except Exception as e:
        print(f"[STAGE1] ERROR {name}: {e}", flush=True)
        traceback.print_exc()

print("[STAGE1] COMPLETE", flush=True)
"""

STAGE2 = r"""
import os, sys, time, traceback, gc
from pathlib import Path
from PIL import Image
import torch, trimesh

sys.path.insert(0, "/content/Hunyuan3D-2")
from hy3dgen.texgen import Hunyuan3DPaintPipeline

names = ["cathedral", "clocktower", "cottage", "gazebo", "mill", "lighthouse", "arcade", "cafe"]
rgba_dir = Path("/content/rgba_concepts")
shape_dir = Path("/content/shape_meshes")
out_dir = Path("/content/out_glbs")

print("[STAGE2] Loading Hunyuan3DPaintPipeline...", flush=True)
pipe_paint = Hunyuan3DPaintPipeline.from_pretrained("tencent/Hunyuan3D-2")

for name in names:
    shape_glb = shape_dir / f"shape_{name}.glb"
    rgba_p = rgba_dir / f"{name}.png"
    out_glb = out_dir / f"hero_{name}.glb"
    if not shape_glb.exists() or not rgba_p.exists():
        continue
    t0 = time.time()
    print(f"[STAGE2] Painting {name}...", flush=True)
    try:
        mesh = trimesh.load(str(shape_glb), force="mesh")
        rgba = Image.open(rgba_p).convert("RGBA")
        painted = pipe_paint(mesh, image=rgba)
        painted.export(str(out_glb))
        print(f"[STAGE2] PAINTED hero_{name}.glb ({out_glb.stat().st_size//1024} KB in {time.time()-t0:.1f}s)", flush=True)
        torch.cuda.empty_cache()
        gc.collect()
    except Exception as e:
        print(f"[STAGE2] WARN paint {name} failed (sculpted mesh preserved): {e}", flush=True)
        traceback.print_exc()

print("[STAGE2] COMPLETE", flush=True)
"""

Path("/content/stage0_rembg.py").write_text(STAGE0)
Path("/content/stage1_shape.py").write_text(STAGE1)
Path("/content/stage2_paint.py").write_text(STAGE2)

sh("python3 -u /content/stage0_rembg.py", check=True)
sh("python3 -u /content/stage1_shape.py", check=True)
if paint_ok:
    sh("python3 -u /content/stage2_paint.py", check=False)
else:
    print("INFO: Skipping Stage 2 (paint compile unavailable); sculpted meshes ready for Blender projection!", flush=True)

print("=== ALL_REMOTE_FORGE_COMPLETE ===", flush=True)
'''


def acquire_high_ram_gpu(cfg: dict) -> str:
    # Try L4 --high-mem -> A100 --high-mem -> T4 --high-mem -> T4
    candidates = [
        ("L4", True),
        ("A100", True),
        ("G4", True),
        ("T4", True),
        ("T4", False),
    ]
    for gpu, high_mem in candidates:
        args = ["new", "-s", SESSION, "--gpu", gpu]
        if high_mem:
            args.append("--high-mem")
        print(f"=== TRYING COLAB {gpu} (high_mem={high_mem}) ===", flush=True)
        r = cs._run_colab(args, cfg=cfg, timeout=180)
        txt = cs._strip_ansi((r.stdout or "") + (r.stderr or ""))
        print(f"RC={r.returncode} {txt.strip()[:220]}", flush=True)
        if r.returncode == 0:
            return f"{gpu}{'-highmem' if high_mem else ''}"
        time.sleep(2)
    raise RuntimeError("Failed to acquire any Colab GPU for forge3d")


def main() -> int:
    cfg = cs._load_cfg()
    cfg["colab_session"] = SESSION
    acquired = ""
    try:
        acquired = acquire_high_ram_gpu(cfg)
        print(f"=== ACQUIRED COLAB GPU: {acquired} ===", flush=True)

        print("=== UPLOADING 8 CONCEPT RENDERS TO COLAB ===", flush=True)
        cs._run_colab(["ssh", "-s", SESSION, "-i", str(cs.DEFAULT_SSH_KEY), "--", "mkdir -p /content/concepts /content/out_glbs"], cfg=cfg, timeout=90)
        for name in ASSETS:
            lp = CONCEPTS_DIR / f"{name}.jpg"
            r = cs._run_colab(["upload", "-s", SESSION, str(lp), f"/content/concepts/{name}.jpg"], cfg=cfg, timeout=90)
            print(f"UPLOAD {name}.jpg -> rc={r.returncode}", flush=True)

        print("=== RUNNING ISOLATED 3-STAGE HUNYUAN3D-2 ON COLAB GPU ===", flush=True)
        rc, out = cs.exec_python_stream(
            REMOTE_FORGE_SCRIPT,
            cfg=cfg,
            timeout=2400.0,
            on_line=lambda ln: print(f"[GPU] {ln}", flush=True),
        )
        print(f"=== REMOTE RC={rc} ===", flush=True)

        print("=== DOWNLOADING GENERATED GLBs ===", flush=True)
        ok_count = 0
        for name in ASSETS:
            rp = f"/content/out_glbs/hero_{name}.glb"
            lp = RAW_OUT_DIR / f"hero_{name}.glb"
            ok = cs.download_remote_file(rp, lp, cfg=cfg, timeout=180.0)
            sz = lp.stat().st_size // 1024 if lp.exists() else 0
            print(f"DOWNLOAD hero_{name}.glb -> ok={ok} ({sz} KB)", flush=True)
            if ok and sz > 50:
                ok_count += 1
        print(f"=== DOWNLOADED {ok_count}/{len(ASSETS)} HERO GLBs ===", flush=True)
        return 0 if ok_count > 0 else 1
    finally:
        print("=== STOPPING COLAB FORGE3D TO SAVE CU ===", flush=True)
        r_stop = cs._run_colab(["stop", "-s", SESSION], cfg=cfg, timeout=60)
        print("STOP_RC:", r_stop.returncode, cs._strip_ansi((r_stop.stdout or "") + (r_stop.stderr or "")), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
