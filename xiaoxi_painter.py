#!/usr/bin/env python3
"""小汐原创画图引擎（默认 GCP Spot L4 云端 ComfyUI · Krea 2 Turbo FP8 + 大肥鱼 LoRA + 零 Gemini 生图费）
------------------------------------------------------------------------------------
特性：
1. 默认走 `gcp_krea2`（GCP Spot L4 24GB 云端 ComfyUI：Krea 2 Turbo FP8 + Qwen3-VL 4B FP8 + 大肥鱼 LoRA），
   自动唤醒虚机 + 加密 SSH 隧道出图，云端闲置 8 分钟自动关机，不消耗付费 Gemini Image API 额度；
2. 保留 `gemini_api` 作为可选备用通道（需显式指定 `backend="gemini_api"` 或改 config.json）；
3. `self` 模式自动挂载小汐大肥鱼角色 LoRA + 触发词与外观描述，确保自拍/日常/QQ空间配图角色一致；
4. 自动归档至 ~/.xiaoxi-memory/paintings/，接入 usage_telemetry 遥测记录与每日次数上限；
5. 提供桥接 `[DRAW_SELF: ...]` / `[DRAW: ...]` 标签解析与 CLI 调用。
"""
from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from usage_telemetry import (
    DEFAULT_MEMORY_HOME,
    estimate_call_cost_usd,
    get_api_spend_status,
    record_usage,
)

log = logging.getLogger("xiaoxi-painter")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"

DEFAULT_XIAOXI_SOURCE_REF = Path(
    str(Path.home() / ".xiaoxi-memory" / "reference" / "idle.webp")
)
DRAW_TAG_RE = re.compile(r"\[(DRAW_SELF|DRAW)[:：]\s*([^\]]+)\]", re.IGNORECASE)
SELF_MENTION_RE = re.compile(r"(小汐|汐汐|大肥鱼|小肥鱼|虎鲸娘|你自己|自拍|画一张你|画你)", re.IGNORECASE)

XIAOXI_CHARACTER_ANCHOR = (
    "Refer strictly to the character design in the attached image: "
    "cute anime girl XiaoXi (大肥鱼小汐) with soft navy-blue long wavy hair, "
    "signature curved ahoge strand on top, cute navy-blue whale-fin ears on the sides of her head with a small blue ribbon, "
    "bright sparkling ocean-blue anime eyes, and a cute navy-blue whale tail. "
    "Default outfits: cozy dark-blue knit sweater with whale details, or dark navy frilly maid dress with white whale apron, or casual blue hoodie."
)

STYLE_PROMPTS: Dict[str, str] = {
    "anime": (
        "High-quality warm Japanese anime daily-life illustration, soft atmospheric lighting, "
        "expressive anime face, rich cozy background details, crisp clean lineart, no watermark, no messy text."
    ),
    "chibi": (
        "Ultra-cute 2-head-tall rounded chibi anime illustration matching the reference art style, "
        "soft cel-shading, thick clean dark outlines, adorable cozy scene, no watermark."
    ),
    "sketch": (
        "Warm hand-drawn anime watercolor and colored-pencil diary illustration, cozy sketchbook feel, "
        "gentle pastel light, charming personal journal aesthetic, no watermark."
    ),
}


def _load_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _apply_live_windows_proxy() -> None:
    if os.name != "nt":
        return
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if int(enabled or 0) == 1 and str(server or "").strip():
            raw_srv = str(server).strip()
            per_proto: Dict[str, str] = {}
            if "=" in raw_srv:
                for seg in raw_srv.split(";"):
                    if "=" not in seg:
                        continue
                    k, v = seg.split("=", 1)
                    kl, vl = k.strip().lower(), v.strip()
                    if kl and vl:
                        per_proto[kl] = vl if "://" in vl else f"http://{vl}"
                http_p = per_proto.get("http") or per_proto.get("https") or ""
                https_p = per_proto.get("https") or per_proto.get("http") or ""
            else:
                pu = raw_srv if "://" in raw_srv else f"http://{raw_srv}"
                http_p = https_p = pu
            if http_p:
                os.environ["HTTP_PROXY"] = http_p
                os.environ["http_proxy"] = http_p
            if https_p:
                os.environ["HTTPS_PROXY"] = https_p
                os.environ["https_proxy"] = https_p
            if http_p or https_p:
                for nk in ("NO_PROXY", "no_proxy"):
                    cur_np = os.environ.get(nk, "")
                    parts = [x.strip() for x in cur_np.split(",") if x.strip()]
                    for lp in ("127.0.0.1", "localhost", "::1"):
                        if lp not in parts:
                            parts.append(lp)
                    os.environ[nk] = ",".join(parts)
    except Exception:
        pass


def get_paintings_dir(memory_home: str) -> Path:
    d = Path(memory_home) / "paintings"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure_xiaoxi_ref_image(memory_home: str) -> Optional[Path]:
    ref_dir = Path(memory_home) / "painter_refs"
    ref_dir.mkdir(parents=True, exist_ok=True)
    out = ref_dir / "xiaoxi_ref.png"
    if out.is_file() and out.stat().st_size > 5000:
        return out
    if DEFAULT_XIAOXI_SOURCE_REF.is_file():
        try:
            im = Image.open(DEFAULT_XIAOXI_SOURCE_REF).convert("RGBA")
            bg = Image.new("RGB", (680, 680), (255, 255, 255))
            bg.paste(im, ((680 - im.width) // 2, 680 - im.height - 20), im)
            bg.save(out, "PNG")
            return out
        except Exception as exc:
            log.warning("生成小汐基准参考图失败: %s", exc)
    return None


def list_paintings(memory_home: str, limit: int = 40) -> List[Dict[str, Any]]:
    idx_path = get_paintings_dir(memory_home) / "index.json"
    if not idx_path.is_file():
        return []
    try:
        rows = json.loads(idx_path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            return []
        valid = [r for r in rows if isinstance(r, dict) and r.get("path") and os.path.isfile(str(r.get("path")))]
        return valid[-limit:][::-1]
    except Exception:
        return []


def _count_today_paintings(memory_home: str) -> int:
    today = datetime.date.today().strftime("%Y-%m-%d")
    return sum(1 for r in list_paintings(memory_home, limit=100) if str(r.get("date") or "") == today)


def _record_painting(memory_home: str, entry: Dict[str, Any]) -> None:
    idx_path = get_paintings_dir(memory_home) / "index.json"
    rows: List[Dict[str, Any]] = []
    if idx_path.is_file() and idx_path.stat().st_size > 0:
        try:
            loaded = json.loads(idx_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, list):
                log.warning("paintings/index.json 格式不是数组，拒绝覆盖以防画作索引丢失")
                return
            rows = loaded
        except Exception as exc:
            log.warning("读取 paintings/index.json 失败，拒绝覆盖以防画作索引丢失: %s", exc)
            return
    rows.append(entry)
    rows = rows[-120:]
    tmp = idx_path.parent / f".{idx_path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        last_exc: Optional[BaseException] = None
        for attempt in range(8):
            try:
                os.replace(tmp, idx_path)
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


def generate_painting(
    prompt: str,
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
    char_strength: Optional[float] = None,
    loras: str = "",
    expand: str = "",
    editorial_motif: str = "",
    editorial_branch: str = "",
    editorial_text: str = "",
    editorial_no_text: bool = False,
    refine_denoise: float = 0.0,
    seed: Optional[int] = None,
    source: str = "draw_image",
    extra_ref_path: str = "",
    backend: str = "",
    enforce_daily_limit: bool = True,
) -> Dict[str, Any]:
    """根据配置的画图引擎（默认 gcp_krea2 云端 GPU）画一张图，并统一落盘到 ~/.xiaoxi-memory/gallery/ 作品库。"""
    eff_cfg = _load_cfg(cfg)
    mh = str(eff_cfg.get("memory_home") or DEFAULT_MEMORY_HOME)
    scene = str(prompt or "").strip()
    if not scene and not str(editorial_motif or "").strip():
        return {"ok": False, "error": "画面描述或白垩光母题不能同时为空"}

    daily_limit = max(1, int(eff_cfg.get("image_gen_daily_limit", 30) or 30))
    if enforce_daily_limit and _count_today_paintings(mh) >= daily_limit:
        return {"ok": False, "error": f"今日画图次数已达上限 ({daily_limit} 张)，明天再画吧"}

    eff_mode = str(mode or "self").strip().lower()
    if eff_mode == "auto":
        eff_mode = "self" if (editorial_motif or SELF_MENTION_RE.search(scene)) else "free"
    elif eff_mode == "free" and SELF_MENTION_RE.search(scene):
        eff_mode = "self"

    eff_backend = str(backend or eff_cfg.get("image_gen_backend") or "gcp_krea2").strip().lower()
    if eff_backend in ("gcp_krea2", "krea2", "comfyui_gcp"):
        return _generate_via_gcp_krea2(
            scene,
            eff_cfg,
            mh=mh,
            eff_mode=eff_mode,
            style=style,
            outfit=outfit,
            aspect_ratio=aspect_ratio,
            preset=preset,
            sampler=sampler,
            scheduler=scheduler,
            shift=shift,
            steps=steps,
            char_strength=char_strength,
            loras=loras,
            expand=expand,
            editorial_motif=editorial_motif,
            editorial_branch=editorial_branch,
            editorial_text=editorial_text,
            editorial_no_text=editorial_no_text,
            refine_denoise=refine_denoise,
            seed=seed,
            source=source,
        )

    # ---- 可选通道：官方付费 Gemini Image API（默认已关闭，仅显式切换时启用）----
    d_lim = float(eff_cfg.get("api_daily_budget_usd", 2.0) or 0.0)
    m_lim = float(eff_cfg.get("api_monthly_budget_usd", 35.0) or 0.0)
    spend = get_api_spend_status(mh, daily_limit_usd=d_lim, monthly_limit_usd=m_lim)
    if spend.get("blocked"):
        return {"ok": False, "error": f"已触发 API 预算硬熔断：{spend.get('reason') or '超额'}"}

    api_key = str(eff_cfg.get("gemini_api_key") or "").strip()
    if not api_key:
        return {"ok": False, "error": "未配置官方 Gemini Paid API Key"}

    eff_style = style if style in STYLE_PROMPTS else "anime"
    style_desc = STYLE_PROMPTS[eff_style]
    ar_note = f" Aspect ratio: {aspect_ratio}." if aspect_ratio and aspect_ratio != "1:1" else ""

    contents: List[Any] = []
    used_ref = ""
    if extra_ref_path and os.path.isfile(extra_ref_path):
        contents.append(Image.open(extra_ref_path).convert("RGB"))
        used_ref = extra_ref_path
    elif eff_mode == "self":
        ref_p = ensure_xiaoxi_ref_image(mh)
        if ref_p and ref_p.is_file():
            contents.append(Image.open(ref_p).convert("RGB"))
            used_ref = str(ref_p)

    if eff_mode == "self":
        full_prompt = (
            f"{XIAOXI_CHARACTER_ANCHOR}\n"
            f"Scene to illustrate: {scene}\n"
            f"Style: {style_desc}{ar_note}"
        )
    else:
        full_prompt = f"Illustrate this scene vividly: {scene}\nStyle: {style_desc}{ar_note}"
    contents.append(full_prompt)

    primary_model = str(eff_cfg.get("image_gen_model") or "gemini-3.1-flash-image").strip()
    fallback_model = str(eff_cfg.get("image_gen_fallback_model") or "gemini-3.1-flash-lite-image").strip()
    models_to_try = [primary_model]
    if fallback_model and fallback_model not in models_to_try:
        models_to_try.append(fallback_model)

    _apply_live_windows_proxy()
    from google import genai
    from google.genai import types

    last_err = ""
    for mdl in models_to_try:
        t0 = time.time()
        try:
            client = genai.Client(api_key=api_key, http_options={"timeout": 75000})
            resp = client.models.generate_content(
                model=mdl,
                contents=contents,
                config=types.GenerateContentConfig(response_modalities=["IMAGE", "TEXT"]),
            )
            dt = time.time() - t0
            img_bytes: Optional[bytes] = None
            mime = "image/jpeg"
            for cand in (getattr(resp, "candidates", None) or []):
                content = getattr(cand, "content", None)
                for part in (getattr(content, "parts", None) or []):
                    inl = getattr(part, "inline_data", None)
                    if inl and getattr(inl, "data", None):
                        img_bytes = bytes(inl.data)
                        mime = str(getattr(inl, "mime_type", "image/jpeg") or "image/jpeg")
                        break
                if img_bytes:
                    break

            um = getattr(resp, "usage_metadata", None)
            in_tok = int(getattr(um, "prompt_token_count", 0) or 0)
            out_tok = int(getattr(um, "candidates_token_count", 0) or 0)
            cost_usd = estimate_call_cost_usd(mdl, in_tok, 0, out_tok, backend="gemini_api")
            record_usage(
                source=source,
                model=mdl,
                backend="gemini_api_paid",
                usage={
                    "inputTokens": in_tok,
                    "cachedReadTokens": 0,
                    "outputTokens": out_tok,
                    "thoughtTokens": 0,
                    "totalTokens": in_tok + out_tok,
                },
                latency_ms=dt * 1000.0,
                ok=bool(img_bytes),
                note=f"draw:{eff_mode}:{scene[:36]}",
                memory_home=mh,
            )

            if not img_bytes:
                last_err = "模型未返回图片字节"
                continue

            ext = ".png" if "png" in mime.lower() else ".jpg"
            now_dt = datetime.datetime.now()
            import media_library as ml

            lib_ent = ml.save_image(
                img_bytes,
                {
                    "source": source,
                    "prompt": scene,
                    "final_prompt": full_prompt,
                    "model": {"family": mdl, "backend": "Gemini Image API（付费）"},
                    "params": {"mode": eff_mode, "style": eff_style, "aspect": aspect_ratio, "used_ref": bool(used_ref)},
                    "timing": {"gen_sec": round(dt, 2), "elapsed_sec": round(dt, 2)},
                    "cost_usd": round(cost_usd, 4),
                },
                ext=ext,
                memory_home=mh,
            )
            fname = lib_ent["file"]
            out_path = Path(lib_ent["path"])

            entry = {
                "id": uuid.uuid4().hex[:10],
                "media_id": lib_ent["id"],
                "date": now_dt.strftime("%Y-%m-%d"),
                "time": now_dt.strftime("%m-%d %H:%M"),
                "ts": int(time.time()),
                "mode": eff_mode,
                "style": eff_style,
                "prompt": scene[:240],
                "model": mdl,
                "elapsed_sec": round(dt, 2),
                "cost_usd": round(cost_usd, 4),
                "filename": fname,
                "path": str(out_path),
                "url": f"/api/media/file/{lib_ent['id']}",
                "source": source,
                "used_ref": bool(used_ref),
            }
            if source != "dashboard":
                _record_painting(mh, entry)
            log.info(
                "🎨 原创画图完成 [%s | %s | %.1fs | $%.4f]: %s -> %s",
                mdl,
                eff_mode,
                dt,
                cost_usd,
                scene[:32],
                fname,
            )
            return {"ok": True, **entry}
        except Exception as exc:
            dt = time.time() - t0
            last_err = str(exc)
            log.warning("画图模型 [%s] 异常 (%.1fs): %s", mdl, dt, last_err[:180])
            record_usage(
                source=source,
                model=mdl,
                backend="gemini_api_paid",
                usage={"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
                latency_ms=dt * 1000.0,
                ok=False,
                note=f"draw_err:{last_err[:50]}",
                memory_home=mh,
            )

    return {"ok": False, "error": f"画图失败：{last_err[:160]}"}


def _generate_via_gcp_krea2(
    scene: str,
    eff_cfg: Dict[str, Any],
    *,
    mh: str,
    eff_mode: str,
    style: str,
    outfit: str = "auto",
    aspect_ratio: str = "1:1",
    preset: str = "",
    sampler: str = "",
    scheduler: str = "",
    shift: Optional[float] = None,
    steps: Optional[int] = None,
    char_strength: Optional[float] = None,
    loras: str = "",
    expand: str = "",
    editorial_motif: str = "",
    editorial_branch: str = "",
    editorial_text: str = "",
    editorial_no_text: bool = False,
    refine_denoise: float = 0.0,
    seed: Optional[int] = None,
    source: str = "draw_image",
) -> Dict[str, Any]:
    """调用 GCP Spot L4 云端 ComfyUI (Krea 2 Turbo FP8 + LoRA + AuraFlow Shift + 白垩光 K2-Editorial / GPU TextGenerate) 出图并归档。"""
    from gcp_krea2_client import generate_krea2_image

    eff_style = style if style in ("anime", "chibi", "sketch", "editorial", "retro") else "anime"
    t0 = time.time()
    try:
        res = generate_krea2_image(
            scene,
            eff_cfg,
            mode=eff_mode,
            style=eff_style,
            outfit=outfit,
            aspect_ratio=aspect_ratio,
            preset=preset,
            sampler=sampler,
            scheduler=scheduler,
            shift=shift,
            steps=steps,
            char_strength=char_strength,
            loras_override=loras,
            expand=expand,
            editorial_motif=editorial_motif,
            editorial_branch=editorial_branch,
            editorial_text=editorial_text,
            editorial_no_text=editorial_no_text,
            refine_denoise=refine_denoise,
            seed=seed,
        )
        dt = time.time() - t0
        img_bytes = res.get("image_bytes") or b""
        if not img_bytes:
            raise RuntimeError("Krea 2 未返回图片字节")

        now_dt = datetime.datetime.now()
        import media_library as ml

        lib_meta = ml.meta_from_krea2_result(
            res,
            scene=scene,
            source=source,
            extra_params={"mode": eff_mode, "style": eff_style, "aspect": aspect_ratio, "char_strength": char_strength},
        )
        lib_ent = ml.save_image(img_bytes, lib_meta, ext=".png", memory_home=mh)
        fname = lib_ent["file"]
        out_path = Path(lib_ent["path"])

        record_usage(
            source=source,
            model="krea2-turbo-fp8",
            backend="gcp_spot_l4",
            usage={"inputTokens": 0, "cachedReadTokens": 0, "outputTokens": 0, "thoughtTokens": 0, "totalTokens": 0},
            latency_ms=dt * 1000.0,
            ok=True,
            note=f"krea2:{eff_mode}:{res.get('preset')}:{scene[:30]}",
            memory_home=mh,
        )

        entry = {
            "id": uuid.uuid4().hex[:10],
            "date": now_dt.strftime("%Y-%m-%d"),
            "time": now_dt.strftime("%m-%d %H:%M"),
            "ts": int(time.time()),
            "mode": eff_mode,
            "style": eff_style,
            "outfit": res.get("outfit", outfit),
            "preset": res.get("preset", "balanced"),
            "sampler": res.get("sampler", "euler"),
            "scheduler": res.get("scheduler", "beta"),
            "shift": res.get("shift", 4.0),
            "steps": res.get("steps", 8),
            "expanded": bool(res.get("expanded")),
            "editorial_motif": res.get("editorial_motif", ""),
            "editorial_motif_zh": res.get("editorial_motif_zh", ""),
            "refine_denoise": res.get("refine_denoise", 0.0),
            "prompt": (scene or f"白垩光:{res.get('editorial_motif_zh') or res.get('editorial_motif')}")[:240],
            "model": "krea2-turbo-fp8",
            "backend": "gcp_krea2",
            "seed": res.get("seed"),
            "width": res.get("width", 1024),
            "height": res.get("height", 1024),
            "wake_sec": res.get("wake_sec", 0.0),
            "gen_sec": res.get("gen_sec", round(dt, 2)),
            "elapsed_sec": round(dt, 2),
            "cost_usd": 0.0,
            "filename": fname,
            "path": str(out_path),
            "url": f"/api/media/file/{lib_ent['id']}",
            "media_id": lib_ent["id"],
            "source": source,
            "used_ref": bool(res.get("has_char_lora")),
            "loras_used": res.get("loras_used") or [],
        }
        if source != "dashboard":
            _record_painting(mh, entry)
        log.info(
            "🎨 [GCP Krea-2] 画图完成 [%s | %s | %s/%s s=%.1f | wake %.1fs + gen %.1fs | LoRAs=%d]: %s -> %s",
            eff_mode,
            entry["preset"],
            entry["sampler"],
            entry["scheduler"],
            float(entry["shift"]),
            float(res.get("wake_sec") or 0.0),
            float(res.get("gen_sec") or dt),
            len(entry["loras_used"]),
            scene[:32],
            fname,
        )
        return {"ok": True, **entry}
    except Exception as exc:
        dt = time.time() - t0
        err = str(exc)
        log.warning("GCP Krea-2 画图异常 (%.1fs): %s", dt, err[:220])
        record_usage(
            source=source,
            model="krea2-turbo-fp8",
            backend="gcp_spot_l4",
            usage={"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
            latency_ms=dt * 1000.0,
            ok=False,
            note=f"krea2_err:{err[:50]}",
            memory_home=mh,
        )
        return {"ok": False, "error": f"云端 Krea 2 画图失败：{err[:180]}"}


def _parse_draw_kv_head(head: str) -> Dict[str, Any]:
    opts: Dict[str, Any] = {}
    for seg in re.split(r"[,，;；\s]+", head.strip()):
        if "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        kl = k.strip().lower()
        vl = v.strip()
        if kl in ("ar", "aspect", "ratio"):
            opts["aspect_ratio"] = vl
        elif kl == "outfit":
            opts["outfit"] = vl.lower()
        elif kl == "style":
            opts["style"] = vl.lower()
        elif kl == "preset":
            opts["preset"] = vl.lower()
        elif kl == "sampler":
            opts["sampler"] = vl
        elif kl == "scheduler":
            opts["scheduler"] = vl
        elif kl == "shift":
            try:
                opts["shift"] = float(vl)
            except Exception:
                pass
        elif kl == "steps":
            try:
                opts["steps"] = int(vl)
            except Exception:
                pass
        elif kl == "expand":
            opts["expand"] = vl.lower()
        elif kl in ("motif", "editorial", "k2ed"):
            opts["editorial_motif"] = vl
        elif kl == "branch":
            opts["editorial_branch"] = vl.lower()
        elif kl in ("text", "title"):
            opts["editorial_text"] = vl
        elif kl in ("notext", "no_text"):
            opts["editorial_no_text"] = vl.lower() in ("1", "true", "yes", "on")
        elif kl == "refine":
            try:
                opts["refine_denoise"] = float(vl)
            except Exception:
                pass
        elif kl == "loras":
            opts["loras"] = vl
    return opts


def _parse_draw_tag_payload(raw_desc: str) -> Tuple[Dict[str, Any], str]:
    """解析可选内联参数 `[DRAW_SELF: ar=3:4, outfit=maid, preset=kazutake_soft | 完整场景描述]`（含仅写 `motif=...` 时允许空 tail）。"""
    opts: Dict[str, Any] = {}
    body = raw_desc.strip()
    if "|" in body:
        head, tail = body.split("|", 1)
        if "=" in head:
            parsed = _parse_draw_kv_head(head)
            if parsed and (tail.strip() or parsed.get("editorial_motif")):
                opts = parsed
                body = tail.strip()
    elif "=" in body:
        segs = [s for s in re.split(r"[,，;；\s]+", body) if s]
        if segs and all("=" in s for s in segs):
            parsed = _parse_draw_kv_head(body)
            if parsed.get("editorial_motif"):
                opts = parsed
                body = ""
    return opts, body


def resolve_draw_tags(
    text: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    allow_exec: bool = True,
    max_draws: int = 1,
    source: str = "draw_image",
) -> Tuple[str, List[Dict[str, Any]]]:
    """解析回复里的 [DRAW_SELF: 场景] 与 [DRAW: 画面] 标签（支持 `ar=..., motif=... | 场景` 进阶参数），画完后自动替换为 [IMAGE: 路径]。"""
    if not text or "[DRAW" not in text.upper():
        return text, []

    hits: List[Dict[str, Any]] = []

    def _repl(match: re.Match[str]) -> str:
        tag_kind = match.group(1).upper()
        raw_desc = match.group(2).strip()
        if not allow_exec or not raw_desc or len(hits) >= max_draws:
            return ""
        opts, desc = _parse_draw_tag_payload(raw_desc)
        if not desc and not opts.get("editorial_motif"):
            return ""
        mode = "self" if tag_kind == "DRAW_SELF" else "auto"
        res = generate_painting(
            desc,
            cfg,
            mode=mode,
            style=opts.get("style", "anime"),
            outfit=opts.get("outfit", "auto"),
            aspect_ratio=opts.get("aspect_ratio", "auto" if opts.get("editorial_motif") else "1:1"),
            preset=opts.get("preset", ""),
            sampler=opts.get("sampler", ""),
            scheduler=opts.get("scheduler", ""),
            shift=opts.get("shift"),
            steps=opts.get("steps"),
            expand=opts.get("expand", ""),
            editorial_motif=opts.get("editorial_motif", ""),
            editorial_branch=opts.get("editorial_branch", ""),
            editorial_text=opts.get("editorial_text", ""),
            editorial_no_text=bool(opts.get("editorial_no_text", False)),
            refine_denoise=float(opts.get("refine_denoise", 0.0) or 0.0),
            loras=opts.get("loras", ""),
            source=source,
        )
        if res.get("ok") and res.get("path"):
            hits.append(res)
            return f"\n[IMAGE: {res['path']}]\n"
        return f"\n（画图小翻车：{res.get('error', '未知异常')}）\n"

    out = DRAW_TAG_RE.sub(_repl, text)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, hits


def main() -> None:
    parser = argparse.ArgumentParser(description="XiaoXi AI Painter CLI (GCP Krea 2 Pro Studio + K2-Editorial)")
    parser.add_argument("--prompt", default="", help="Scene description to draw")
    parser.add_argument("--list-loras", action="store_true", help="List currently installed LoRAs on cloud GPU")
    parser.add_argument("--list-motifs", nargs="?", const="*", default=None, help="Search 553 K2-Editorial Chalk-Light motifs locally (0s, no GPU wake)")
    parser.add_argument("--branch", default="", help="Filter motif branch: scene|poster|short|portrait-pose|night")
    parser.add_argument("--editorial-motif", default="", help="Use K2-Editorial Chalk-Light motif ID, Chinese keyword, or 'random'")
    parser.add_argument("--editorial-text", default="", help="Optional custom English headline for Chalk-Light poster/scene")
    parser.add_argument("--no-editorial-text", action="store_true", help="Hide English lettering in K2-Editorial output")
    parser.add_argument("--mode", default="self", choices=["self", "free", "auto"])
    parser.add_argument("--style", default="anime", choices=["anime", "chibi", "sketch", "editorial", "retro"])
    parser.add_argument("--outfit", default="auto", choices=["auto", "casual", "maid", "original"])
    parser.add_argument("--aspect", default="", help="1:1|3:4|4:3|4:5|9:16|16:9|2:3|3:2 (empty=auto follow motif or 1:1)")
    parser.add_argument("--preset", default="", help="balanced|clean_char|kazutake_soft|retro_cel|editorial_sharp")
    parser.add_argument("--sampler", default="", help="euler|er_sde|res_multistep|res_2s")
    parser.add_argument("--scheduler", default="", help="beta|simple|beta57|bong_tangent")
    parser.add_argument("--shift", type=float, default=None, help="AuraFlow shift (4.0 illustration / 1.15 dense)")
    parser.add_argument("--steps", type=int, default=None, help="Sampling steps (8 recommended for Turbo)")
    parser.add_argument("--char-strength", type=float, default=None, help="Character LoRA strength (0.70-0.95)")
    parser.add_argument("--loras", default="", help="Override style LoRAs e.g. 'kazutake:0.35,masterpiece:0.45' or 'none'")
    parser.add_argument("--expand", default="", choices=["", "auto", "on", "off"], help="On-GPU Qwen3-VL prompt expansion")
    parser.add_argument("--refine", type=float, default=0.0, help="2nd-pass RES4LYF latent refine denoise (0.22-0.32 recommended)")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--source", default="draw_image")
    parser.add_argument("--backend", default="", help="gcp_krea2 (default) or gemini_api")
    args = parser.parse_args()

    if args.list_motifs is not None:
        from gcp_krea2_client import search_editorial_motifs
        rows = search_editorial_motifs(args.list_motifs, branch=args.branch, limit=30)
        print(json.dumps({"ok": True, "count": len(rows), "motifs": rows}, ensure_ascii=False, indent=2))
        sys.exit(0)

    if args.list_loras:
        from gcp_krea2_client import ensure_tunnel_and_comfy, list_remote_loras, _close_tunnel
        port, info, wake = ensure_tunnel_and_comfy()
        loras = list_remote_loras(port)
        _close_tunnel()
        print(json.dumps({"ok": True, "wake_sec": wake, "vm": info, "loras": loras}, ensure_ascii=False, indent=2))
        sys.exit(0)

    if not args.prompt.strip() and not args.editorial_motif.strip():
        print(json.dumps({"ok": False, "error": "请提供 --prompt 画面描述 或 --editorial-motif 白垩光母题"}, ensure_ascii=False))
        sys.exit(1)

    eff_aspect = args.aspect.strip() or ("auto" if args.editorial_motif.strip() else "1:1")
    res = generate_painting(
        args.prompt,
        mode=args.mode,
        style=args.style,
        outfit=args.outfit,
        aspect_ratio=eff_aspect,
        preset=args.preset,
        sampler=args.sampler,
        scheduler=args.scheduler,
        shift=args.shift,
        steps=args.steps,
        char_strength=args.char_strength,
        loras=args.loras,
        expand=args.expand,
        editorial_motif=args.editorial_motif,
        editorial_branch=args.branch,
        editorial_text=args.editorial_text,
        editorial_no_text=args.no_editorial_text,
        refine_denoise=args.refine,
        seed=args.seed,
        source=args.source,
        backend=args.backend,
    )
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
