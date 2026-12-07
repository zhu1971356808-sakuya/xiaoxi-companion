#!/usr/bin/env python3
"""小汐统一创作资产库（图片 + 视频）。

固定存放位置：~/.xiaoxi-memory\\gallery\\
    images/YYYY-MM/<id>.png  + <id>.json（完整参数侧车）
    videos/YYYY-MM/<id>.mp4  + <id>.json
    thumbs/<id>.webp         （网格缩略图 / 视频封面）
    trash/                   （删除时移入，可手动恢复）

所有生成链路（小汐 QQ 自画、观察舱创作、命令行、云端 ComfyUI 手动出图同步）统一调用本模块落盘，
侧车 JSON 记录：完整提示词（用户原始描述 + 实际送入编码器的最终提示词）、模型文件、LoRA 与权重、
采样参数、尺寸、种子、耗时、来源与 API 工作流图谱。
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_MEMORY_HOME = Path.home() / ".xiaoxi-memory"
FFMPEG_DIR = Path.home() / ".dsh" / "tools" / "ffmpeg" / "bin"

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv"}

SOURCE_LABELS = {
    "xiaoxi_auto": "小汐自主创作",
    "draw_image": "小汐 QQ 画图",
    "qq_draw": "小汐 QQ 画图",
    "dashboard": "观察舱创作",
    "cli": "命令行",
    "comfyui_manual": "ComfyUI 手动",
    "video_keyframe": "视频首帧",
    "ui_art": "界面美术",
    "legacy": "历史导入",
}

_LOCK = threading.RLock()
_META_CACHE: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
_META_CACHE_MAX = 512
_MEDIA_ID_RE = re.compile(r"(img|vid)-\d{8}-\d{6}-[0-9a-f]{4}")


def _norm_ts_sec(ts_val: Any) -> float:
    try:
        v = float(ts_val)
        if v > 1e11:
            v /= 1000.0
        return v
    except Exception:
        return 0.0


# --------------------------------------------------------------------------- paths
def gallery_root(memory_home: Optional[str] = None) -> Path:
    root = Path(memory_home or DEFAULT_MEMORY_HOME) / "gallery"
    for sub in ("images", "videos", "thumbs", "trash"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _ffmpeg_bin(name: str) -> Optional[str]:
    cand = FFMPEG_DIR / f"{name}.exe"
    if cand.is_file():
        return str(cand)
    found = shutil.which(name)
    return found or None


def _new_id(kind: str, now: Optional[datetime.datetime] = None) -> str:
    now = now or datetime.datetime.now()
    prefix = "img" if kind == "image" else "vid"
    return f"{prefix}-{now.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"


def _month_dir(root: Path, kind: str, now: datetime.datetime) -> Path:
    d = root / ("images" if kind == "image" else "videos") / now.strftime("%Y-%m")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _mime_for(ext: str) -> str:
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mkv": "video/x-matroska",
    }.get(ext.lower(), "application/octet-stream")


# --------------------------------------------------------------------------- thumbnails
def _make_image_thumb(src_bytes: bytes, dest: Path, max_side: int = 640) -> Tuple[int, int]:
    from PIL import Image

    im = Image.open(io.BytesIO(src_bytes))
    w, h = im.size
    im = im.convert("RGB")
    im.thumbnail((max_side, max_side))
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest, "WEBP", quality=82, method=4)
    return int(w), int(h)


def _probe_video(path: Path) -> Dict[str, Any]:
    ffprobe = _ffmpeg_bin("ffprobe")
    if not ffprobe:
        return {}
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True,
            text=True,
            timeout=25,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(out.stdout or "{}")
    except Exception:
        return {}
    info: Dict[str, Any] = {"tags": (data.get("format") or {}).get("tags") or {}}
    try:
        info["duration_sec"] = round(float((data.get("format") or {}).get("duration") or 0.0), 2)
    except Exception:
        pass
    for st in data.get("streams") or []:
        if st.get("codec_type") == "video" and "width" not in info:
            info["width"] = int(st.get("width") or 0)
            info["height"] = int(st.get("height") or 0)
            fr = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "0/1")
            try:
                a, b = fr.split("/")
                info["fps"] = round(float(a) / float(b or 1), 2) if float(b or 1) else 0
            except Exception:
                pass
            try:
                info["frames"] = int(st.get("nb_frames") or 0)
            except Exception:
                pass
            info["video_codec"] = st.get("codec_name")
        elif st.get("codec_type") == "audio":
            info["has_audio"] = True
            info["audio_codec"] = st.get("codec_name")
            info["audio_channels"] = st.get("channels")
    return info


def _make_video_thumb(video_path: Path, dest: Path, fallback_image: Optional[Path] = None) -> bool:
    ffmpeg = _ffmpeg_bin("ffmpeg")
    if ffmpeg:
        tmp_png = dest.with_suffix(".tmp.png")
        try:
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-ss", "0.6", "-i", str(video_path), "-frames:v", "1", str(tmp_png)],
                capture_output=True,
                timeout=40,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if tmp_png.is_file() and tmp_png.stat().st_size > 1000:
                _make_image_thumb(tmp_png.read_bytes(), dest)
                tmp_png.unlink(missing_ok=True)
                return True
        except Exception:
            pass
        finally:
            try:
                tmp_png.unlink(missing_ok=True)
            except Exception:
                pass
    if fallback_image and fallback_image.is_file():
        try:
            _make_image_thumb(fallback_image.read_bytes(), dest)
            return True
        except Exception:
            pass
    return False


# --------------------------------------------------------------------------- ComfyUI graph param extraction
def _resolve_link_value(graph: Dict[str, Any], val: Any, depth: int = 0) -> Any:
    """若输入是 [node_id, idx] 链接，尽量追溯到字符串/数字原值（用于 Primitive/文本节点）。"""
    if depth > 6:
        return None
    if isinstance(val, list) and len(val) == 2 and isinstance(val[0], (str, int)):
        node = graph.get(str(val[0])) or {}
        inputs = node.get("inputs") or {}
        for key in ("text", "string", "value", "prompt", "String", "Text", "int", "seed", "noise_seed"):
            if key in inputs:
                return _resolve_link_value(graph, inputs[key], depth + 1)
        return None
    return val


def _trace_text(graph: Dict[str, Any], link: Any, depth: int = 0) -> str:
    """从 KSampler positive/negative 等链接追溯 CLIPTextEncode 文本。"""
    if depth > 8 or not (isinstance(link, list) and len(link) == 2):
        return ""
    node = graph.get(str(link[0])) or {}
    ct = str(node.get("class_type") or "")
    inputs = node.get("inputs") or {}
    for key in ("text", "prompt", "text_g", "t5xxl"):
        if key in inputs:
            v = _resolve_link_value(graph, inputs[key])
            if isinstance(v, str) and v.strip():
                return v
    for key in ("conditioning", "positive", "conditioning_1", "conditioning_to"):
        if key in inputs and isinstance(inputs[key], list):
            t = _trace_text(graph, inputs[key], depth + 1)
            if t:
                return t
    if "Encode" in ct or "Conditioning" in ct:
        for v in inputs.values():
            if isinstance(v, list):
                t = _trace_text(graph, v, depth + 1)
                if t:
                    return t
    return ""


def extract_params_from_api_graph(graph: Any) -> Dict[str, Any]:
    """从 ComfyUI API 格式工作流（prompt 图）中提取模型 / LoRA / 采样参数 / 提示词。"""
    out: Dict[str, Any] = {"model": {}, "loras": [], "params": {}, "prompt": "", "negative_prompt": ""}
    if not isinstance(graph, dict):
        return out
    model = out["model"]
    params = out["params"]
    texts: List[str] = []

    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        inp = node.get("inputs") or {}

        if "unet_name" in inp and isinstance(inp["unet_name"], str):
            model["checkpoint"] = inp["unet_name"]
        if "ckpt_name" in inp and isinstance(inp["ckpt_name"], str):
            model["checkpoint"] = inp["ckpt_name"]
        for ck in ("clip_name", "clip_name1", "clip_name2"):
            if isinstance(inp.get(ck), str):
                model.setdefault("text_encoder", inp[ck])
        if isinstance(inp.get("vae_name"), str):
            vn = inp["vae_name"]
            if "audio" in vn.lower():
                model["audio_vae"] = vn
            else:
                model.setdefault("vae", vn)

        if isinstance(inp.get("lora_name"), str):
            st = inp.get("strength_model", inp.get("strength", 1.0))
            st = _resolve_link_value(graph, st)
            try:
                st = round(float(st), 3)
            except Exception:
                st = 1.0
            out["loras"].append({"name": inp["lora_name"], "strength": st})

        if ct in ("KSampler", "KSamplerAdvanced") or ("sampler_name" in inp and "steps" in inp):
            for k_src, k_dst in (("steps", "steps"), ("cfg", "cfg"), ("sampler_name", "sampler"), ("scheduler", "scheduler"), ("denoise", "denoise")):
                v = _resolve_link_value(graph, inp.get(k_src))
                if v is not None and not isinstance(v, list):
                    params.setdefault(k_dst, v)
            sd = _resolve_link_value(graph, inp.get("seed", inp.get("noise_seed")))
            if isinstance(sd, (int, float)):
                params.setdefault("seed", int(sd))
            pos = _trace_text(graph, inp.get("positive"))
            neg = _trace_text(graph, inp.get("negative"))
            if pos and not out["prompt"]:
                out["prompt"] = pos
            if neg and not out["negative_prompt"]:
                out["negative_prompt"] = neg
        if ct == "KSamplerSelect" and isinstance(inp.get("sampler_name"), str):
            params.setdefault("sampler", inp["sampler_name"])
        if ct == "BasicScheduler":
            if isinstance(inp.get("scheduler"), str):
                params.setdefault("scheduler", inp["scheduler"])
            stv = _resolve_link_value(graph, inp.get("steps"))
            if isinstance(stv, (int, float)):
                params.setdefault("steps", int(stv))
        if ct in ("RandomNoise",):
            sd = _resolve_link_value(graph, inp.get("noise_seed"))
            if isinstance(sd, (int, float)):
                params.setdefault("seed", int(sd))
        if ct in ("CFGGuider",) and isinstance(inp.get("cfg"), (int, float)):
            params.setdefault("cfg", inp["cfg"])
        if ct.startswith("ModelSampling") and isinstance(inp.get("shift"), (int, float)):
            params.setdefault("shift", inp["shift"])
        if ("Latent" in ct and "width" in inp) or ct.startswith("Empty"):
            w = _resolve_link_value(graph, inp.get("width"))
            h = _resolve_link_value(graph, inp.get("height"))
            if isinstance(w, (int, float)) and isinstance(h, (int, float)):
                params.setdefault("width", int(w))
                params.setdefault("height", int(h))
        if ct == "MiniMaxH3ImageToVideo":
            p = _resolve_link_value(graph, inp.get("prompt"))
            if isinstance(p, str) and p.strip():
                out["prompt"] = p
            for k in ("width", "height", "length"):
                v = _resolve_link_value(graph, inp.get(k))
                if isinstance(v, (int, float)):
                    params[("frames" if k == "length" else k)] = int(v)
        if ct == "CreateVideo":
            fps = _resolve_link_value(graph, inp.get("fps"))
            if isinstance(fps, (int, float)):
                params["fps"] = fps
        if ct == "TextGenerate":
            params["expanded"] = True
        if ct == "K2EditorialBuilder":
            params["editorial"] = True
            for k, v in inp.items():
                if isinstance(v, str) and k not in ("角色",):
                    params.setdefault("editorial_motif", v) if k == "母题" else None
        if ct == "CLIPTextEncode":
            t = _resolve_link_value(graph, inp.get("text"))
            if isinstance(t, str) and t.strip():
                texts.append(t)

    if not out["prompt"] and texts:
        out["prompt"] = max(texts, key=len)
    return out


def _parse_png_comfy_meta(img_bytes: bytes) -> Dict[str, Any]:
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(img_bytes))
        info = dict(getattr(im, "info", {}) or {})
        res: Dict[str, Any] = {}
        if info.get("prompt"):
            try:
                res["workflow_api"] = json.loads(info["prompt"])
            except Exception:
                pass
        if info.get("workflow"):
            try:
                res["workflow_ui"] = json.loads(info["workflow"])
            except Exception:
                pass
        res["width"], res["height"] = im.size
        return res
    except Exception:
        return {}


# --------------------------------------------------------------------------- meta normalization
def _normalize_meta(meta: Dict[str, Any], kind: str) -> Dict[str, Any]:
    m = dict(meta or {})
    m.setdefault("model", {})
    m.setdefault("loras", [])
    m.setdefault("params", {})
    m.setdefault("timing", {})
    m.setdefault("links", {})
    m["kind"] = kind
    src = str(m.get("source") or "cli")
    m["source"] = src
    m["source_label"] = SOURCE_LABELS.get(src, src)
    # LoRA 去重 + 注入触发词
    seen = set()
    loras: List[Dict[str, Any]] = []
    try:
        from civitai_market import load_lora_catalog  # type: ignore

        catalog = load_lora_catalog()
    except Exception:
        catalog = {}
    for item in m.get("loras") or []:
        if isinstance(item, str):
            item = {"name": item, "strength": 1.0}
        if not isinstance(item, dict) or not item.get("name"):
            continue
        nm = str(item["name"])
        if nm in seen:
            continue
        seen.add(nm)
        ent = dict(item)
        cat = catalog.get(nm) if isinstance(catalog, dict) else None
        if isinstance(cat, dict):
            ent.setdefault("display_name", cat.get("name"))
            trig = cat.get("triggers") or []
            if trig and not ent.get("trigger"):
                ent["trigger"] = ", ".join(str(t) for t in trig[:3])
            ent.setdefault("category", cat.get("category"))
            ent.setdefault("url", cat.get("url"))
        loras.append(ent)
    m["loras"] = loras
    if not m.get("title"):
        base = str(m.get("prompt") or m.get("final_prompt") or "").strip().replace("\n", " ")
        m["title"] = (base[:28] + ("…" if len(base) > 28 else "")) if base else ("未命名视频" if kind == "video" else "未命名画作")
    return m


def _write_entry(
    kind: str,
    data: bytes,
    meta: Dict[str, Any],
    *,
    ext: str,
    memory_home: Optional[str] = None,
    created: Optional[datetime.datetime] = None,
    fallback_thumb: Optional[Path] = None,
) -> Dict[str, Any]:
    root = gallery_root(memory_home)
    now = created or datetime.datetime.now()
    media_id = _new_id(kind, now)
    ext = str(ext or "").strip().lower()
    ext = ext if ext.startswith(".") else f".{ext}"
    if ext not in (IMAGE_EXTS | VIDEO_EXTS):
        raise ValueError(f"不支持的媒体扩展名: {ext!r}")
    folder = _month_dir(root, kind, now)
    fpath = folder / f"{media_id}{ext}"
    fpath.write_bytes(data)
    thumb = root / "thumbs" / f"{media_id}.webp"

    m = _normalize_meta(meta, kind)
    m.update(
        {
            "id": media_id,
            "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "ts": int(now.timestamp()),
            "file": fpath.name,
            "path": str(fpath),
            "folder": str(folder),
            "ext": ext.lower(),
            "mime": _mime_for(ext),
            "size_bytes": len(data),
            "sha1": hashlib.sha1(data).hexdigest(),
        }
    )
    if kind == "image":
        try:
            w, h = _make_image_thumb(data, thumb)
            m.setdefault("width", w)
            m.setdefault("height", h)
            m["width"], m["height"] = w, h
        except Exception:
            pass
    else:
        probe = _probe_video(fpath)
        for k in ("width", "height", "fps", "duration_sec", "frames", "has_audio", "video_codec", "audio_codec", "audio_channels"):
            if probe.get(k) not in (None, 0, ""):
                m[k] = probe[k]
        _make_video_thumb(fpath, thumb, fallback_image=fallback_thumb)
    m["thumb"] = thumb.name if thumb.is_file() else ""
    _atomic_write_json(fpath.with_suffix(".json"), m)
    return m


def save_image(
    img_bytes: bytes,
    meta: Dict[str, Any],
    *,
    ext: str = ".png",
    memory_home: Optional[str] = None,
    created: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    with _LOCK:
        return _write_entry("image", img_bytes, meta, ext=ext, memory_home=memory_home, created=created)


def save_video(
    video_bytes: bytes,
    meta: Dict[str, Any],
    *,
    ext: str = ".mp4",
    memory_home: Optional[str] = None,
    poster_from: Optional[str] = None,
    created: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    with _LOCK:
        fb = Path(poster_from) if poster_from else None
        return _write_entry("video", video_bytes, meta, ext=ext, memory_home=memory_home, created=created, fallback_thumb=fb)


# --------------------------------------------------------------------------- query
def _iter_sidecars(root: Path) -> Iterable[Path]:
    for sub in ("images", "videos"):
        base = root / sub
        if base.is_dir():
            yield from base.glob("*/*.json")


def _load_sidecar(p: Path) -> Optional[Dict[str, Any]]:
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    key = str(p)
    with _LOCK:
        cached = _META_CACHE.get(key)
        if cached and cached[0] == mt:
            _META_CACHE.move_to_end(key)
            return dict(cached[1])
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(meta, dict) or not meta.get("id"):
        return None
    media_file = p.with_suffix(meta.get("ext") or "")
    if not media_file.is_file():
        return None
    if meta.get("ts") is not None:
        norm_ts = _norm_ts_sec(meta.get("ts"))
        if norm_ts > 0:
            meta["ts"] = int(norm_ts)
    meta["path"] = str(media_file)
    meta["folder"] = str(p.parent)
    with _LOCK:
        _META_CACHE[key] = (mt, meta)
        _META_CACHE.move_to_end(key)
        while len(_META_CACHE) > _META_CACHE_MAX:
            _META_CACHE.popitem(last=False)
        return dict(meta)


def _public(meta: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    d = dict(meta)
    mid = d.get("id")
    d["url"] = f"/api/media/file/{mid}"
    d["thumb_url"] = f"/api/media/thumb/{mid}" if d.get("thumb") else d["url"]
    d["download_url"] = f"/api/media/download/{mid}"
    if not full:
        for k in ("workflow_api", "workflow_ui", "final_prompt"):
            d.pop(k, None)
        p = str(d.get("prompt") or "")
        if len(p) > 300:
            d["prompt"] = p[:300] + "…"
    return d


def list_media(
    *,
    kind: str = "",
    q: str = "",
    source: str = "",
    limit: int = 60,
    offset: int = 0,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    root = gallery_root(memory_home)
    items: List[Dict[str, Any]] = []
    for sc in _iter_sidecars(root):
        m = _load_sidecar(sc)
        if m:
            items.append(m)
    items.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)
    counts = {
        "all": len(items),
        "image": sum(1 for x in items if x.get("kind") == "image"),
        "video": sum(1 for x in items if x.get("kind") == "video"),
    }
    src_counts: Dict[str, int] = {}
    if kind:
        items = [x for x in items if x.get("kind") == kind]
    for x in items:
        s = str(x.get("source") or "")
        src_counts[s] = src_counts.get(s, 0) + 1
    if source:
        items = [x for x in items if str(x.get("source") or "") == source]
    ql = q.strip().lower()
    if ql:

        def _hay(x: Dict[str, Any]) -> str:
            parts = [
                str(x.get("title") or ""),
                str(x.get("prompt") or ""),
                str(x.get("final_prompt") or ""),
                json.dumps(x.get("loras") or [], ensure_ascii=False),
                json.dumps(x.get("model") or {}, ensure_ascii=False),
                str(x.get("id") or ""),
            ]
            return " ".join(parts).lower()

        items = [x for x in items if ql in _hay(x)]
    total = len(items)
    page = items[max(0, offset): max(0, offset) + max(1, min(500, limit))]
    today = datetime.date.today().strftime("%Y-%m-%d")
    return {
        "ok": True,
        "total": total,
        "counts": counts,
        "source_counts": src_counts,
        "source_labels": SOURCE_LABELS,
        "today": sum(1 for x in items if str(x.get("created_at") or "").startswith(today)),
        "root": str(root),
        "items": [_public(x) for x in page],
    }


def get_media(media_id: str, memory_home: Optional[str] = None, *, full: bool = True) -> Optional[Dict[str, Any]]:
    mid = os.path.basename(str(media_id or "")).strip()
    if not _MEDIA_ID_RE.fullmatch(mid):
        return None
    root = gallery_root(memory_home)
    kind_dir = "images" if mid.startswith("img") else "videos"
    month = f"{mid[4:8]}-{mid[8:10]}"
    sc = root / kind_dir / month / f"{mid}.json"
    if not sc.is_file():
        hits = list((root / kind_dir).glob(f"*/{mid}.json"))
        if not hits:
            return None
        sc = hits[0]
    m = _load_sidecar(sc)
    if not m:
        return None
    return _public(m, full=True) if full else m


def media_file_path(media_id: str, memory_home: Optional[str] = None) -> Optional[Path]:
    m = get_media(media_id, memory_home, full=False)
    if not m:
        return None
    p = Path(str(m.get("path") or ""))
    return p if p.is_file() else None


def thumb_path(media_id: str, memory_home: Optional[str] = None) -> Optional[Path]:
    mid = os.path.basename(str(media_id or "")).strip()
    if not _MEDIA_ID_RE.fullmatch(mid):
        return None
    p = gallery_root(memory_home) / "thumbs" / f"{mid}.webp"
    return p if p.is_file() else None


def delete_media(media_id: str, memory_home: Optional[str] = None) -> Dict[str, Any]:
    with _LOCK:
        m = get_media(media_id, memory_home, full=False)
        if not m:
            return {"ok": False, "error": "作品不存在"}
        root = gallery_root(memory_home)
        trash = root / "trash" / datetime.date.today().strftime("%Y-%m-%d")
        trash.mkdir(parents=True, exist_ok=True)
        fp = Path(str(m["path"]))
        moved = []
        for p in (fp, fp.with_suffix(".json"), root / "thumbs" / f"{m['id']}.webp"):
            if p.is_file():
                shutil.move(str(p), str(trash / p.name))
                moved.append(p.name)
        _META_CACHE.pop(str(fp.with_suffix(".json")), None)
        return {"ok": True, "moved_to": str(trash), "files": moved}


def reveal_in_explorer(media_id: str = "", memory_home: Optional[str] = None, *, kind: str = "") -> Dict[str, Any]:
    root = gallery_root(memory_home)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if media_id:
        p = media_file_path(media_id, memory_home)
        if not p:
            return {"ok": False, "error": "作品文件不存在"}
        subprocess.Popen(["explorer.exe", "/select,", str(p)], creationflags=flags)
        return {"ok": True, "path": str(p)}
    target = root / ("images" if kind == "image" else "videos" if kind == "video" else "")
    subprocess.Popen(["explorer.exe", str(target)], creationflags=flags)
    return {"ok": True, "path": str(target)}


# --------------------------------------------------------------------------- builders for our own pipelines
KREA2_MODEL = {
    "family": "Krea 2 Turbo (FP8)",
    "checkpoint": "krea2_turbo_fp8_scaled.safetensors",
    "text_encoder": "qwen3vl_4b_fp8_scaled.safetensors",
    "vae": "qwen_image_vae.safetensors",
    "backend": "GCP G4 · ComfyUI",
}

MINIMAX_H3_MODEL = {
    "family": "MiniMax H3 33B (FL2VA)",
    "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    "text_encoder": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "vae": "minimax_h3_video_vae_int8_convrot.safetensors",
    "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
    "backend": "GCP G4 · ComfyUI",
}


def meta_from_krea2_result(res: Dict[str, Any], *, scene: str, source: str, extra_params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    wf = res.get("workflow_api") if isinstance(res.get("workflow_api"), dict) else None
    graph_info = extract_params_from_api_graph(wf) if wf else {}
    params = dict(graph_info.get("params") or {})
    for k in ("preset", "sampler", "scheduler", "shift", "steps", "seed", "outfit", "expanded", "refine_denoise", "width", "height"):
        if res.get(k) not in (None, ""):
            params[k] = res.get(k)
    params.setdefault("cfg", res.get("cfg", 1.0))
    if res.get("editorial_motif"):
        params["editorial_motif"] = res.get("editorial_motif")
        params["editorial_motif_zh"] = res.get("editorial_motif_zh", "")
    if extra_params:
        for k, v in extra_params.items():
            if v not in (None, ""):
                params.setdefault(k, v)
    model = dict(KREA2_MODEL)
    model.update({k: v for k, v in (graph_info.get("model") or {}).items() if v})
    return {
        "source": source,
        "prompt": scene or "",
        "final_prompt": res.get("prompt_text") or graph_info.get("prompt") or scene,
        "model": model,
        "loras": res.get("loras_used") or graph_info.get("loras") or [],
        "params": params,
        "timing": {
            "wake_sec": res.get("wake_sec"),
            "gen_sec": res.get("gen_sec"),
            "elapsed_sec": res.get("elapsed_sec"),
        },
        "width": res.get("width"),
        "height": res.get("height"),
        "workflow_api": wf,
    }


# --------------------------------------------------------------------------- ComfyUI manual output import
def import_comfy_file(
    data: bytes,
    remote_rel: str,
    *,
    remote_mtime: float = 0.0,
    probe_tags: Optional[Dict[str, Any]] = None,
    memory_home: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    ext = Path(remote_rel).suffix.lower()
    norm_mt = _norm_ts_sec(remote_mtime) if remote_mtime else 0.0
    created = datetime.datetime.fromtimestamp(norm_mt) if norm_mt > 0 else None
    if ext in IMAGE_EXTS:
        pm = _parse_png_comfy_meta(data)
        graph = pm.get("workflow_api")
        gi = extract_params_from_api_graph(graph) if graph else {}
        meta = {
            "source": "comfyui_manual",
            "prompt": gi.get("prompt", ""),
            "final_prompt": gi.get("prompt", ""),
            "negative_prompt": gi.get("negative_prompt", ""),
            "model": dict(gi.get("model") or {}, backend="GCP G4 · ComfyUI 手动"),
            "loras": gi.get("loras") or [],
            "params": gi.get("params") or {},
            "workflow_api": graph,
            "remote_file": remote_rel,
        }
        return save_image(data, meta, ext=ext, memory_home=memory_home, created=created)
    if ext in VIDEO_EXTS:
        graph = None
        tags = probe_tags or {}
        for key in ("prompt", "PROMPT", "comment"):
            raw = tags.get(key)
            if raw:
                try:
                    obj = json.loads(raw)
                    if isinstance(obj, dict) and "prompt" in obj and isinstance(obj["prompt"], (dict, str)):
                        obj = obj["prompt"] if isinstance(obj["prompt"], dict) else json.loads(obj["prompt"])
                    if isinstance(obj, dict):
                        graph = obj
                        break
                except Exception:
                    continue
        gi = extract_params_from_api_graph(graph) if graph else {}
        meta = {
            "source": "comfyui_manual",
            "prompt": gi.get("prompt", ""),
            "final_prompt": gi.get("prompt", ""),
            "model": dict(gi.get("model") or {}, backend="GCP G4 · ComfyUI 手动"),
            "loras": gi.get("loras") or [],
            "params": gi.get("params") or {},
            "workflow_api": graph,
            "remote_file": remote_rel,
        }
        return save_video(data, meta, ext=ext, memory_home=memory_home, created=created)
    return None


def load_sync_state(memory_home: Optional[str] = None) -> Dict[str, Any]:
    p = gallery_root(memory_home) / ".comfy_synced.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_sync_state(state: Dict[str, Any], memory_home: Optional[str] = None) -> None:
    _atomic_write_json(gallery_root(memory_home) / ".comfy_synced.json", state)


# --------------------------------------------------------------------------- legacy import
def _ensure_sha1(meta: Dict[str, Any]) -> str:
    h = str(meta.get("sha1") or "")
    if h:
        return h
    p = Path(str(meta.get("path") or ""))
    if not p.is_file():
        return ""
    h = hashlib.sha1(p.read_bytes()).hexdigest()
    try:
        sc = p.with_suffix(".json")
        raw = json.loads(sc.read_text(encoding="utf-8"))
        raw["sha1"] = h
        _atomic_write_json(sc, raw)
    except Exception:
        pass
    meta["sha1"] = h
    return h


def find_by_sha1(sha1: str, memory_home: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not sha1:
        return None
    root = gallery_root(memory_home)
    for sc in _iter_sidecars(root):
        m = _load_sidecar(sc)
        if m and _ensure_sha1(m) == sha1:
            return m
    return None


def dedupe_library(memory_home: Optional[str] = None) -> Dict[str, Any]:
    """按内容哈希去重：同一文件保留参数最完整的一条（非 legacy 优先），其余移入回收站。"""
    root = gallery_root(memory_home)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for sc in _iter_sidecars(root):
        m = _load_sidecar(sc)
        if m:
            groups.setdefault(_ensure_sha1(m), []).append(m)
    removed: List[str] = []
    for h, items in groups.items():
        if not h or len(items) < 2:
            continue

        def score(x: Dict[str, Any]) -> Tuple[int, int, int]:
            return (0 if x.get("source") == "legacy" else 1, len(x.get("loras") or []), len(str(x.get("final_prompt") or x.get("prompt") or "")))

        items.sort(key=score, reverse=True)
        keep = items[0]
        for dup in items[1:]:
            if dup.get("title") and keep.get("source") != "legacy" and not keep.get("alt_title"):
                try:
                    sc_keep = Path(str(keep["path"])).with_suffix(".json")
                    raw = json.loads(sc_keep.read_text(encoding="utf-8"))
                    raw["alt_title"] = dup.get("title")
                    _atomic_write_json(sc_keep, raw)
                except Exception:
                    pass
            delete_media(str(dup["id"]), memory_home)
            removed.append(str(dup["id"]))
    return {"ok": True, "removed": removed}

def import_legacy(memory_home: Optional[str] = None, extra_files: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """一次性导入历史画作（paintings/index.json）与指定散落文件，按源路径去重可重复执行。"""
    mh = memory_home or str(DEFAULT_MEMORY_HOME)
    root = gallery_root(mh)
    marker = root / ".legacy_imported.json"
    try:
        done = set(json.loads(marker.read_text(encoding="utf-8")))
    except Exception:
        done = set()
    imported: List[str] = []

    idx = Path(mh) / "paintings" / "index.json"
    rows: List[Dict[str, Any]] = []
    if idx.is_file():
        try:
            loaded = json.loads(idx.read_text(encoding="utf-8"))
            rows = loaded if isinstance(loaded, list) else []
        except Exception:
            rows = []
    for r in rows:
        src = str(r.get("path") or "")
        if not src or src in done or not os.path.isfile(src):
            continue
        if "\\gallery\\" in src.lower() or "/gallery/" in src.lower():
            done.add(src)
            continue
        is_krea = "krea" in str(r.get("model") or "").lower()
        meta = {
            "source": str(r.get("source") or "legacy"),
            "prompt": r.get("prompt") or "",
            "final_prompt": r.get("prompt") or "",
            "model": dict(KREA2_MODEL) if is_krea else {"family": str(r.get("model") or "unknown"), "backend": "Gemini Image API"},
            "loras": r.get("loras_used") or [],
            "params": {
                k: r.get(k)
                for k in ("preset", "sampler", "scheduler", "shift", "steps", "seed", "outfit", "mode", "style", "expanded", "refine_denoise", "editorial_motif")
                if r.get(k) not in (None, "")
            },
            "timing": {"wake_sec": r.get("wake_sec"), "gen_sec": r.get("gen_sec"), "elapsed_sec": r.get("elapsed_sec")},
            "note": "由旧版 paintings 归档迁移（旧版仅记录前 240 字提示词）",
        }
        if is_krea:
            meta["params"].setdefault("cfg", 1.0)
        raw_ts = _norm_ts_sec(r.get("ts") or os.path.getmtime(src))
        created = datetime.datetime.fromtimestamp(raw_ts) if raw_ts > 0 else datetime.datetime.now()
        ext = Path(src).suffix.lower() or ".png"
        save_image(Path(src).read_bytes(), meta, ext=ext, memory_home=mh, created=created)
        done.add(src)
        imported.append(src)

    for item in extra_files or []:
        src = str(item.get("path") or "")
        if not src or src in done or not os.path.isfile(src):
            continue
        src_bytes = Path(src).read_bytes()
        dup = find_by_sha1(hashlib.sha1(src_bytes).hexdigest(), mh)
        if dup:
            item["_new_id"] = dup.get("id")
            done.add(src)
            continue
        meta = dict(item.get("meta") or {})
        meta.setdefault("source", "legacy")
        links = meta.get("links") or {}
        for lk in ("first_frame_from", "last_frame_from"):
            ref = item.get(lk)
            if ref:
                ref_item = next((x for x in (extra_files or []) if x.get("path") == ref and x.get("_new_id")), None)
                if ref_item:
                    links[lk.replace("_from", "_id")] = ref_item["_new_id"]
        meta["links"] = links
        created = datetime.datetime.fromtimestamp(os.path.getmtime(src))
        ext = Path(src).suffix.lower()
        if ext in VIDEO_EXTS:
            ent = save_video(src_bytes, meta, ext=ext, memory_home=mh, created=created, poster_from=item.get("poster"))
        else:
            ent = save_image(src_bytes, meta, ext=ext, memory_home=mh, created=created)
        item["_new_id"] = ent.get("id")
        done.add(src)
        imported.append(src)

    _atomic_write_json(marker, sorted(done))
    return {"ok": True, "imported": len(imported), "files": imported}


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "list":
        print(json.dumps(list_media(limit=20), ensure_ascii=False, indent=2)[:4000])
    elif len(sys.argv) > 1 and sys.argv[1] == "import-legacy":
        print(json.dumps(import_legacy(), ensure_ascii=False, indent=2))
    else:
        print("usage: media_library.py list | import-legacy")
