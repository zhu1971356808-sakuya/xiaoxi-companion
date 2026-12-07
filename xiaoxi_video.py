#!/usr/bin/env python3
"""小汐云端 MiniMax H3 (33B) 视频生成引擎（T2V / I2V / 首尾帧 / 原生立体声音频）。

运行在 GCP G4 (NVIDIA RTX PRO 6000 Blackwell 48 GB VRAM) 云端 ComfyUI 上：
- 自动复用 gcp_krea2_client 的智能开机 + 加密 SSH 隧道 + 8 分钟空闲自动关机；
- 支持：
  1. 文生视频 (T2V) + 原生立体声同步配音；
  2. 图生视频 (I2V)（可直接把 Krea 2 画好的小汐插画变成带音效的动态视频 / Live Photo）；
  3. 首尾帧插值视频 (FLF2V)（同时指定 --first-frame 与 --last-frame）；
  4. 一键串联（--draw-and-animate：先 Krea 2 出图，再 MiniMax H3 动画化）；
  5. 三档采样速度：--turbo 4 (4步极速) / --turbo 8 (8步推荐) / --turbo 0 (20步原版旗舰)。
"""
from __future__ import annotations

import argparse
import datetime
import json
import logging
import mimetypes
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import gcp_krea2_client as gcp

log = logging.getLogger("xiaoxi-video")

HERE = Path(__file__).resolve().parent
DEFAULT_VIDEOS_DIR = Path.home() / ".xiaoxi-memory" / "videos"

DEFAULT_H3_UNET = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
DEFAULT_H3_CLIP = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
DEFAULT_H3_VIDEO_VAE = "minimax_h3_video_vae_int8_convrot.safetensors"
DEFAULT_H3_AUDIO_VAE = "minimax_h3_audio_vae_fp32.safetensors"
TURBO_LORAS = {
    4: "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors",
    8: "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
}

VIDEO_DIMS_STD: Dict[str, Tuple[int, int]] = {
    "16:9": (832, 480),
    "9:16": (480, 832),
    "1:1": (640, 640),
    "4:3": (736, 544),
    "3:4": (544, 736),
}

VIDEO_DIMS_HD: Dict[str, Tuple[int, int]] = {
    "16:9": (1280, 736),
    "9:16": (736, 1280),
    "1:1": (960, 960),
    "4:3": (1024, 768),
    "3:4": (768, 1024),
}


def compute_h3_frame_count(duration_sec: float, fps: int = 24) -> int:
    """MiniMax H3 官方帧数对齐公式: max(5, round(sec*24)) + (5 - (max(5, round(sec*24)) % 17)) % 17。"""
    dur = max(1.0, min(15.0, float(duration_sec)))
    base = max(5, int(round(dur * fps)))
    return base + (5 - (base % 17)) % 17


def round_to_32(v: int) -> int:
    return max(256, int(round(v / 32.0)) * 32)


def upload_image_to_comfy(local_port: int, image_path: Path) -> str:
    """上传本地图片到 ComfyUI /upload/image，返回云端可用的文件名。"""
    if not image_path.is_file():
        raise FileNotFoundError(f"找不到参考图片: {image_path}")
    boundary = f"----XiaoXiBoundary{uuid.uuid4().hex}"
    ctype = re.sub(r"[\r\n]+", "", mimetypes.guess_type(str(image_path))[0] or "image/png")
    safe_base = re.sub(r"[^A-Za-z0-9._-]+", "_", image_path.name).strip(".")
    if not safe_base:
        safe_base = "frame.png"
    fname = f"h3_in_{int(time.time())}_{safe_base[:80]}"
    raw_img = image_path.read_bytes()

    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{fname}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode("utf-8") + raw_img + (
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="overwrite"\r\n\r\n'
        f"true\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")

    url = f"http://127.0.0.1:{local_port}/upload/image"
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with gcp._local_opener().open(req, timeout=45.0) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    uploaded_name = str(data.get("name") or "").strip()
    if not uploaded_name:
        raise RuntimeError(f"ComfyUI /upload/image 返回异常: {data}")
    return uploaded_name


def build_minimax_h3_workflow(
    prompt: str,
    *,
    width: int = 832,
    height: int = 480,
    duration_sec: float = 5.0,
    fps: int = 24,
    turbo_steps: int = 8,
    steps_override: Optional[int] = None,
    first_frame_name: str = "",
    last_frame_name: str = "",
    seed: Optional[int] = None,
    unet_name: str = DEFAULT_H3_UNET,
    clip_name: str = DEFAULT_H3_CLIP,
    video_vae_name: str = DEFAULT_H3_VIDEO_VAE,
    audio_vae_name: str = DEFAULT_H3_AUDIO_VAE,
) -> Tuple[Dict[str, Any], int, int]:
    """构建官方 Comfy-Org MiniMax H3 (FL2VA + 原生音频) 工作流图谱。"""
    used_seed = int(seed) if seed is not None else random.randint(1, 2**50 - 1)
    frame_len = compute_h3_frame_count(duration_sec, fps=fps)

    wf: Dict[str, Any] = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {
                "unet_name": unet_name,
                "weight_dtype": "default",
            },
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": clip_name,
                "type": "minimax",
                "device": "default",
            },
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": video_vae_name},
        },
        "4": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": audio_vae_name},
        },
    }

    model_ref = ["1", 0]
    if turbo_steps in TURBO_LORAS:
        wf["5"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": model_ref,
                "lora_name": TURBO_LORAS[turbo_steps],
                "strength_model": 1.0,
            },
        }
        model_ref = ["5", 0]
        eff_steps = int(steps_override or turbo_steps)
    else:
        eff_steps = int(steps_override or 20)

    h3_inputs: Dict[str, Any] = {
        "clip": ["2", 0],
        "vae": ["3", 0],
        "prompt": prompt,
        "width": round_to_32(width),
        "height": round_to_32(height),
        "length": frame_len,
    }
    if first_frame_name:
        wf["6"] = {"class_type": "LoadImage", "inputs": {"image": first_frame_name}}
        h3_inputs["first_frame"] = ["6", 0]
    if last_frame_name:
        wf["7"] = {"class_type": "LoadImage", "inputs": {"image": last_frame_name}}
        h3_inputs["last_frame"] = ["7", 0]

    wf["10"] = {"class_type": "MiniMaxH3ImageToVideo", "inputs": h3_inputs}
    wf["11"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": used_seed}}
    wf["12"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}}
    wf["13"] = {
        "class_type": "BasicScheduler",
        "inputs": {
            "model": model_ref,
            "scheduler": "simple",
            "steps": eff_steps,
            "denoise": 1.0,
        },
    }
    wf["14"] = {
        "class_type": "BasicGuider",
        "inputs": {
            "model": model_ref,
            "conditioning": ["10", 0],
        },
    }
    wf["15"] = {
        "class_type": "SamplerCustomAdvanced",
        "inputs": {
            "noise": ["11", 0],
            "guider": ["14", 0],
            "sampler": ["12", 0],
            "sigmas": ["13", 0],
            "latent_image": ["10", 1],
        },
    }
    wf["16"] = {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["15", 0], "vae": ["3", 0]},
    }
    wf["17"] = {
        "class_type": "VAEDecodeAudio",
        "inputs": {"samples": ["15", 0], "vae": ["4", 0]},
    }
    wf["18"] = {
        "class_type": "CreateVideo",
        "inputs": {
            "fps": fps,
            "bit_depth": 8,
            "color_space": "sRGB",
            "codec": "none",
            "images": ["16", 0],
            "audio": ["17", 0],
        },
    }
    wf["19"] = {
        "class_type": "SaveVideo",
        "inputs": {
            "video": ["18", 0],
            "filename_prefix": "video/xiaoxi_h3",
            "format": "auto",
            "codec": "auto",
        },
    }
    return wf, used_seed, frame_len


def _extract_video_meta(outputs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for node_out in (outputs or {}).values():
        if not isinstance(node_out, dict):
            continue
        for key in ("videos", "images", "gifs"):
            items = node_out.get(key) or []
            for it in items:
                if isinstance(it, dict) and it.get("filename"):
                    return it
    return None


def generate_minimax_h3_video(
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    aspect_ratio: str = "16:9",
    quality: str = "std",
    width: Optional[int] = None,
    height: Optional[int] = None,
    duration_sec: float = 5.0,
    fps: int = 24,
    turbo_steps: int = 8,
    steps_override: Optional[int] = None,
    first_frame: str = "",
    last_frame: str = "",
    seed: Optional[int] = None,
    out_path: str = "",
    gen_timeout_sec: int = 900,
    source: str = "cli",
    first_frame_media_id: str = "",
    last_frame_media_id: str = "",
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """端到端唤醒云端 G4 -> 提交 MiniMax H3 视频+音频工作流 -> 下载 MP4 并存入统一作品库。"""
    dims_map = VIDEO_DIMS_HD if quality == "hd" else VIDEO_DIMS_STD
    dw, dh = dims_map.get(aspect_ratio, (832, 480))
    eff_w = round_to_32(width or dw)
    eff_h = round_to_32(height or dh)

    local_port, vm_info, wake_sec = gcp.ensure_tunnel_and_comfy(cfg, timeout_sec=600, need_video=True)
    try:
        import colab_studio as cs
        cs.touch_activity()
    except Exception:
        pass

    ff_remote = upload_image_to_comfy(local_port, Path(first_frame).expanduser().resolve()) if first_frame else ""
    lf_remote = upload_image_to_comfy(local_port, Path(last_frame).expanduser().resolve()) if last_frame else ""

    wf, used_seed, frame_len = build_minimax_h3_workflow(
        prompt,
        width=eff_w,
        height=eff_h,
        duration_sec=duration_sec,
        fps=fps,
        turbo_steps=turbo_steps,
        steps_override=steps_override,
        first_frame_name=ff_remote,
        last_frame_name=lf_remote,
        seed=seed,
    )

    t_gen = time.time()
    client_id = uuid.uuid4().hex[:12]
    try:
        resp = gcp._comfy_http_post_json(local_port, "/prompt", {"prompt": wf, "client_id": client_id}, timeout=30.0)
    except urllib.error.HTTPError as he:
        err_body = he.read().decode("utf-8", errors="replace")[:600]
        raise RuntimeError(f"ComfyUI /prompt HTTP {he.code}: {err_body}") from he

    prompt_id = str(resp.get("prompt_id") or "").strip()
    if not prompt_id:
        raise RuntimeError(f"ComfyUI 拒绝提交 MiniMax H3 工作流: {resp}")

    vid_meta: Optional[Dict[str, Any]] = None
    poll_errors = 0
    last_queue_touch = time.time()

    def _is_prompt_in_queue(port: int, pid: str) -> bool:
        try:
            q_state = gcp._comfy_http_get(port, "/queue", timeout=10.0) or {}
            if isinstance(q_state, dict):
                for bucket in ("queue_running", "queue_pending"):
                    for item in (q_state.get(bucket) or []):
                        if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1]) == pid:
                            return True
                        if pid in str(item):
                            return True
        except Exception:
            return False
        return False

    while time.time() - t_gen < gen_timeout_sec:
        try:
            hist = gcp._comfy_http_get(local_port, f"/history/{prompt_id}", timeout=20.0)
            poll_errors = 0
        except Exception as poll_exc:
            poll_errors += 1
            log.warning("轮询 MiniMax H3 历史临时波动 (#%d): %s", poll_errors, str(poll_exc)[:120])
            if poll_errors >= 3:
                try:
                    gcp._close_tunnel()
                    local_port, _, _ = gcp.ensure_tunnel_and_comfy(cfg, timeout_sec=240, need_video=True)
                    poll_errors = 0
                    # 重连后核对 /queue 与 /history，若云端重启导致原任务消失则立即退出僵尸轮询
                    h_chk = gcp._comfy_http_get(local_port, f"/history/{prompt_id}", timeout=10.0) or {}
                    if not (isinstance(h_chk, dict) and prompt_id in h_chk) and not _is_prompt_in_queue(local_port, prompt_id):
                        raise RuntimeError(f"隧道重连后未在云端 /queue 或 /history 找到任务 {prompt_id}（实例可能已重启），已停止僵尸轮询")
                except RuntimeError:
                    raise
                except Exception as rec_exc:
                    log.warning("重连隧道未就绪: %s", str(rec_exc)[:120])
            time.sleep(3.0)
            continue

        if isinstance(hist, dict) and prompt_id in hist:
            rec = hist[prompt_id] or {}
            status = rec.get("status") or {}
            if status.get("status_str") == "error":
                raise RuntimeError(f"MiniMax H3 执行出错: {json.dumps(status, ensure_ascii=False)[:500]}")
            vid_meta = _extract_video_meta(rec.get("outputs") or {})
            if vid_meta:
                break
        elif time.time() - last_queue_touch >= 45.0:
            last_queue_touch = time.time()
            if _is_prompt_in_queue(local_port, prompt_id):
                try:
                    import colab_studio as cs
                    cs.touch_activity()
                except Exception:
                    pass
        time.sleep(2.5)

    if not vid_meta:
        raise TimeoutError(f"MiniMax H3 视频生成超时 ({gen_timeout_sec}s)")

    q = urllib.parse.urlencode(
        {
            "filename": vid_meta.get("filename", ""),
            "subfolder": vid_meta.get("subfolder", ""),
            "type": vid_meta.get("type", "output"),
        }
    )
    vid_bytes = gcp._comfy_http_get(local_port, f"/view?{q}", timeout=120.0)
    if not isinstance(vid_bytes, (bytes, bytearray)) or len(vid_bytes) < 10_000:
        raise RuntimeError("从 ComfyUI 下载视频字节失败或为空")

    ext = Path(str(vid_meta.get("filename") or "out.mp4")).suffix or ".mp4"
    gen_sec = round(time.time() - t_gen, 2)
    mode_tag = "flf2v" if (first_frame and last_frame) else ("i2v" if first_frame else "t2v")
    mode_zh = {"flf2v": "首尾帧视频", "i2v": "图生视频", "t2v": "文生视频"}[mode_tag]

    import media_library as ml

    graph_info = ml.extract_params_from_api_graph(wf)
    lora_list = []
    if turbo_steps in TURBO_LORAS:
        lora_list.append({"name": TURBO_LORAS[turbo_steps], "strength": 1.0, "trigger": f"{turbo_steps} 步 Turbo 蒸馏"})
    lib_meta = {
        "source": source,
        "prompt": prompt,
        "final_prompt": prompt,
        "model": {
            **dict(ml.MINIMAX_H3_MODEL),
            "backend": (f"Colab {vm_info.get('gpu', 'G4')} · ComfyUI" if (vm_info or {}).get("backend") == "colab" else ml.MINIMAX_H3_MODEL.get("backend", "GCP G4 · ComfyUI")),
        },
        "loras": lora_list,
        "params": {
            "mode": mode_tag,
            "mode_zh": mode_zh,
            "steps": graph_info.get("params", {}).get("steps"),
            "cfg": 1.0,
            "sampler": "res_multistep",
            "scheduler": "simple",
            "seed": used_seed,
            "width": eff_w,
            "height": eff_h,
            "frames": frame_len,
            "fps": fps,
            "duration_sec": duration_sec,
            "turbo_steps": turbo_steps,
            "quality": quality,
            "aspect": aspect_ratio,
            "native_audio": True,
        },
        "timing": {"wake_sec": wake_sec, "gen_sec": gen_sec, "elapsed_sec": round(wake_sec + gen_sec, 2)},
        "links": {
            "first_frame_id": first_frame_media_id or "",
            "last_frame_id": last_frame_media_id or "",
            "first_frame_path": first_frame,
            "last_frame_path": last_frame,
        },
        "workflow_api": wf,
    }
    eff_mh = memory_home or ((cfg or {}).get("memory_home") if isinstance(cfg, dict) else None)
    lib_ent = ml.save_video(
        bytes(vid_bytes),
        lib_meta,
        ext=ext,
        memory_home=str(eff_mh) if eff_mh else None,
        poster_from=first_frame or None,
    )
    dest = Path(lib_ent["path"])
    if out_path:
        extra_dest = Path(out_path).expanduser().resolve()
        extra_dest.parent.mkdir(parents=True, exist_ok=True)
        extra_dest.write_bytes(bytes(vid_bytes))

    meta = {
        "ok": True,
        "media_id": lib_ent["id"],
        "saved_path": str(dest),
        "copy_path": str(Path(out_path).expanduser().resolve()) if out_path else "",
        "size_mb": round(len(vid_bytes) / 1e6, 2),
        "model": "minimax-h3-33b-fl2va",
        "mode": mode_tag,
        "turbo_steps": turbo_steps,
        "width": eff_w,
        "height": eff_h,
        "duration_sec": duration_sec,
        "frames": frame_len,
        "fps": fps,
        "seed": used_seed,
        "wake_sec": wake_sec,
        "gen_sec": gen_sec,
        "elapsed_sec": round(wake_sec + gen_sec, 2),
        "prompt": prompt,
        "first_frame": first_frame,
        "last_frame": last_frame,
    }
    return meta


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="小汐云端 MiniMax H3 (33B) 视频生成工具")
    ap.add_argument("prompt", help="视频分镜/动作与音效描述（建议包含镜头动作与 Audio: 音效描述）")
    ap.add_argument("--ar", default="16:9", choices=list(VIDEO_DIMS_STD.keys()), help="视频画幅")
    ap.add_argument("--quality", default="std", choices=["std", "hd"], help="std=480p级快出 / hd=720p级高清")
    ap.add_argument("--width", type=int, default=0, help="手动宽度（自动对齐32倍数）")
    ap.add_argument("--height", type=int, default=0, help="手动高度（自动对齐32倍数）")
    ap.add_argument("--duration", type=float, default=5.0, help="目标时长（秒，1~15）")
    ap.add_argument("--turbo", type=int, default=8, choices=[0, 4, 8], help="4=4步极速 / 8=8步推荐 / 0=20步原版")
    ap.add_argument("--steps", type=int, default=0, help="手动步数覆盖")
    ap.add_argument("--first-frame", default="", help="图生视频首帧图片路径")
    ap.add_argument("--last-frame", default="", help="首尾帧模式的尾帧图片路径")
    ap.add_argument("--draw-and-animate", action="store_true", help="先用 Krea 2 画一张小汐图，再用 MiniMax H3 动画化")
    ap.add_argument("--draw-prompt", default="", help="搭配 --draw-and-animate 时的静态画图描述（默认复用主 prompt）")
    ap.add_argument("--seed", type=int, default=None, help="随机种子")
    ap.add_argument("--out", default="", help="输出 MP4 路径")
    args = ap.parse_args()

    first_frame = args.first_frame
    drawn_path = ""
    drawn_id = ""
    if args.draw_and_animate and not first_frame:
        img_res = gcp.generate_krea2_image(
            args.draw_prompt or args.prompt,
            mode="self",
            aspect_ratio=args.ar,
        )
        import media_library as ml

        kf = ml.save_image(
            img_res.pop("image_bytes"),
            ml.meta_from_krea2_result(img_res, scene=args.draw_prompt or args.prompt, source="video_keyframe"),
        )
        first_frame = kf["path"]
        drawn_path = first_frame
        drawn_id = kf["id"]
        log.info("🎨 Krea 2 首帧已出图 (%ss): %s", img_res.get("gen_sec"), first_frame)

    res = generate_minimax_h3_video(
        args.prompt,
        aspect_ratio=args.ar,
        quality=args.quality,
        width=args.width or None,
        height=args.height or None,
        duration_sec=args.duration,
        turbo_steps=args.turbo,
        steps_override=args.steps or None,
        first_frame=first_frame,
        last_frame=args.last_frame,
        seed=args.seed,
        out_path=args.out,
        first_frame_media_id=drawn_id,
    )
    if drawn_path:
        res["keyframe_image"] = drawn_path
        res["keyframe_media_id"] = drawn_id
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
