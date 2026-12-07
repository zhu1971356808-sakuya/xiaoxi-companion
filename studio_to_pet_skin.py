#!/usr/bin/env python3
"""小汐「生图工作室衣柜 -> Q版桌宠 (deepseek-q) 换装包」全自动同步与批量生成管线。

功能特性：
1. 读取 ~/.xiaoxi-memory/image_studio/library/outfits/<衣服名>/ 的 entry.json 与三视图（三视图.png）；
2. 两段式锁衣防跑版生成：
   - 第 1 阶段：以 deepseek-q/art/default/idle.webp（锁角色比例/发型/鲸耳/鲸尾/画风）+ 衣服三视图（锁服装）
     生成新皮肤定妆锚点 idle.webp；
   - 第 2 阶段：以新皮肤 idle.webp（锁服装与人设）+ art/default/<pose>.webp（锁动作/表情/道具构图）+
     CrossPet 官方姿态规范（art/姿态/<pose>.md & deepseek.md）并发批量生成全部 39 姿（或 lite/standard 档）；
3. 零 scipy 依赖的工业级抠图归一管线（OpenCV + NumPy + PIL + ONNX isnet-anime）：
   - 优先向接口请求原生 transparent 背景（若中转站拒收参数自动退回纯白底）；
   - 白底图支持白衣保护模式（纯白服饰高阈值防啃边 + 断边自动切 isnet-anime 整人分割）与发丝闭缝清理；
   - 去飘浮碎片/地面扁平阴影 -> 道具/小帮手落地对齐 -> 1px 边缘柔化 -> 紧裁 -> 统一 640px 高 RGBA WebP；
   - idle-blink 自动执行局部眼部无抖动合成（复刻 CrossPet fix_blink 逻辑）；
4. 断点续传 + 自动注册到 xiaoxi-desk-pet/pack/deepseek-q/figure.json 与 data/looks.json，并热通知桌宠服务。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import image_studio as studio  # noqa: E402

PET_ROOT = Path(os.environ.get("XIAOXI_PET_ROOT", str(Path.home() / "xiaoxi-desk-pet")))
PACK_DIR = PET_ROOT / "pack" / "deepseek-q"
ART_DIR = PACK_DIR / "art"
DEFAULT_ART_DIR = ART_DIR / "default"
FIGURE_JSON = PACK_DIR / "figure.json"
LOOKS_JSON = PET_ROOT / "data" / "looks.json"
PET_API_BASE = "http://127.0.0.1:17895"

CROSSPET_ART = Path(os.environ.get("XIAOXI_CROSSPET_ART", str(Path.home() / ".xiaoxi-memory" / "crosspet_art")))
ISNET_MODEL = Path.home() / ".u2net" / "isnet-anime.onnx"

TARGET_H = 640

COMMON_POSES: List[str] = [
    "idle", "idle-blink", "thinking", "deepthink", "reading", "writing", "searching",
    "busy_right", "busy_left", "listening", "happy", "surprised", "puffed", "sleeping",
    "yawn", "dizzy", "pat", "proud", "asking", "tired", "sulk", "pout", "annoyed",
    "coaxed", "forgiven", "drawing", "delegating", "oops", "redhot", "hum", "stretch",
    "eat", "feast", "drink", "swim", "running", "slack", "bye", "roll_call",
]

LITE_POSES: List[str] = [
    "idle", "idle-blink", "happy", "surprised", "thinking", "running", "swim", "sleeping",
]

STANDARD_POSES: List[str] = [
    "idle", "idle-blink", "happy", "pat", "coaxed", "proud", "surprised", "pout",
    "puffed", "thinking", "deepthink", "reading", "writing", "searching",
    "running", "swim", "eat", "feast", "sleeping", "yawn", "stretch", "dizzy",
]

TIER_MAP: Dict[str, List[str]] = {
    "lite": LITE_POSES,
    "standard": STANDARD_POSES,
    "full": COMMON_POSES,
}

# 常用中文服装名 -> 纯字母数字 skin id（不含 _ 和 -，100% 兼容 Coopanion normalizeSkin 与 body-host 多轴拆分）
KNOWN_SKIN_SLUGS: Dict[str, str] = {
    "深蓝船锚学院制服": "sailoranchor",
    "纯白冬日毛领披肩裙": "whitewintercape",
    "深蓝白条纹运动风泳装": "navyswimsuit",
    "经典黑色漆皮兔女郎": "blackbunny",
    "猫咪奶昔冬装": "catmilkshake",
    "夏日便装": "summercasual",
    "外出风衣": "trenchcoat",
    "浴衣": "yukata",
}

_ISNET_LOCK = threading.Lock()
_ISNET_SESSION = None
_BG_TRANSPARENT_SUPPORTED: Optional[bool] = None
_BG_FLAG_LOCK = threading.Lock()

VALID_POSES = frozenset(COMMON_POSES)
RESERVED_SKIN_IDS = frozenset(
    {"default", "hoodie", "maid", "knit", "pajama", "winter", "sailor", "summer", "raincoat", "sleep"}
)


class FatalBillingAuthError(RuntimeError):
    """致命鉴权/余额错误（401/402/403、insufficient balance 等），禁止重试并立刻中止整批任务。"""


def _is_fatal_billing_or_auth(status: int, text: str) -> bool:
    if status in (401, 402, 403):
        return True
    low = str(text or "").lower()
    return any(
        tok in low
        for tok in (
            "insufficient balance",
            "insufficient_quota",
            "billing_error",
            "invalid_api_key",
            "account_deactivated",
            "quota exceeded",
            "余额不足",
            "额度不足",
        )
    )


def _atomic_replace_win(src: Path, dst: Path) -> None:
    last_exc: Optional[BaseException] = None
    for attempt in range(8):
        try:
            os.replace(src, dst)
            return
        except (PermissionError, OSError) as exc:
            last_exc = exc
            time.sleep(0.03 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


@contextlib.contextmanager
def _cross_process_file_lock(lock_path: Path, timeout: float = 15.0, stale_sec: float = 60.0) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    fd: Optional[int] = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}:{time.time():.3f}\n".encode("ascii", errors="ignore"))
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            try:
                st = lock_path.stat()
                if (time.time() - st.st_mtime) > stale_sec:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"等待文件锁超时: {lock_path}")
            time.sleep(0.05)
        except Exception:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise
    try:
        yield
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


# ==============================================================================
# 1. CrossPet 姿态规范读取
# ==============================================================================

def _load_crosspet_pose_specs() -> Tuple[Dict[str, str], Dict[str, str]]:
    """读取 CrossPet 官方姿态描述与 DeepSeek 专属动作覆盖。"""
    default_actions: Dict[str, str] = {}
    deepseek_overrides: Dict[str, str] = {}

    pose_dir = CROSSPET_ART / "姿态"
    if pose_dir.is_dir():
        for p in pose_dir.glob("*.md"):
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
                m = re.search(r"^默认动作:\s*(.+)$", txt, re.M)
                if m:
                    default_actions[p.stem] = m.group(1).strip()
            except Exception:
                pass

    ds_md = CROSSPET_ART / "角色" / "deepseek.md"
    if ds_md.is_file():
        try:
            txt = ds_md.read_text(encoding="utf-8", errors="replace")
            if "## 动作" in txt:
                body = txt.split("## 动作", 1)[1]
                for pose, desc in re.findall(r"^- ([a-z0-9_-]+):\s*(.+)$", body, re.M):
                    deepseek_overrides[pose.strip()] = desc.strip()
        except Exception:
            pass

    return default_actions, deepseek_overrides


_POSE_DEFAULTS, _POSE_OVERRIDES = _load_crosspet_pose_specs()


def get_pose_action_text(pose: str) -> str:
    if pose in _POSE_OVERRIDES:
        return _POSE_OVERRIDES[pose]
    if pose in _POSE_DEFAULTS:
        return _POSE_DEFAULTS[pose]
    return f"Match the exact chibi pose, facial expression, and small props shown in Reference 2 ({pose})."


# ==============================================================================
# 2. 工作室服装解析
# ==============================================================================

def load_studio_outfit(outfit_name: str, memory_home: str = studio.DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    raw_name = str(outfit_name or "").strip()
    if (
        not raw_name
        or raw_name in (".", "..")
        or ".." in raw_name
        or "/" in raw_name
        or "\\" in raw_name
        or ":" in raw_name
        or "\x00" in raw_name
    ):
        raise ValueError(f"非法的服装名（禁止路径遍历或分隔符）：{outfit_name!r}")

    root = studio.get_studio_home(memory_home) / "library" / "outfits"
    root_resolved = root.resolve()
    target_dir = root / raw_name
    try:
        target_dir.resolve().relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"非法的服装路径（越界）：{outfit_name!r}") from exc

    if not target_dir.is_dir():
        # 按别名/模糊查找
        low = raw_name.lower()
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            try:
                d.resolve().relative_to(root_resolved)
            except ValueError:
                continue
            ent = studio._read_json(d / "entry.json", {})
            names = [d.name, str(ent.get("name") or "")] + list(ent.get("aliases") or [])
            if any(str(n).strip().lower() == low for n in names if n):
                target_dir = d
                break
    try:
        target_resolved = target_dir.resolve()
        target_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"非法的服装目录（越界）：{outfit_name!r}") from exc
    if not target_dir.is_dir():
        raise FileNotFoundError(f"生图工作室衣柜中找不到服装：{outfit_name}（目录：{root}）")

    ent = studio._read_json(target_dir / "entry.json", {})
    imgs: List[Path] = []
    cover = str(ent.get("cover") or "").strip()
    if cover and ".." not in cover and ":" not in cover and "\x00" not in cover and not Path(cover).is_absolute():
        cover_fp = target_dir / cover
        try:
            cover_fp.resolve().relative_to(target_resolved)
            if cover_fp.is_file():
                imgs.append(cover_fp)
        except ValueError:
            pass
    for fn in ("隐形人台图.png", "隐形人台图.webp", "三视图.png", "三视图.jpg", "三视图.webp"):
        fp = target_dir / fn
        if fp.is_file() and fp not in imgs:
            imgs.append(fp)
    for fp in sorted(target_dir.iterdir()):
        if fp.is_file() and fp.suffix.lower() in studio.IMAGE_EXTS and not fp.name.startswith((".", "_")) and fp not in imgs:
            imgs.append(fp)

    if not imgs:
        raise FileNotFoundError(f"服装「{target_dir.name}」目录下没有参考图（需要隐形人台图.png / 三视图.png 或穿搭图）")

    name = str(ent.get("name") or target_dir.name).strip()
    desc = str(ent.get("description") or "").strip()
    prompt_en = str(ent.get("promptEn") or "").strip()
    aliases = [str(x).strip() for x in (ent.get("aliases") or []) if str(x).strip()]
    tags = [str(x).strip() for x in (ent.get("tags") or []) if str(x).strip()]
    is_white = any(k in (name + " " + desc + " " + prompt_en + " " + " ".join(tags)) for k in ("纯白", "全白", "白色", "白裙", "白斗篷", "白毛"))
    return {
        "name": name,
        "dir": target_dir,
        "description": desc,
        "prompt_en": prompt_en,
        "aliases": aliases,
        "tags": tags,
        "images": imgs,
        "primary_image": imgs[0],
        "is_white_outfit": is_white,
    }


def make_skin_id(outfit_name: str, explicit_id: str = "") -> str:
    if explicit_id:
        s = re.sub(r"[^a-zA-Z0-9]+", "", explicit_id.strip()).lower()
        if not s or not re.match(r"^[a-z0-9]{1,64}$", s):
            raise ValueError(f"非法的 skin_id: {explicit_id}")
        if s in RESERVED_SKIN_IDS:
            s = f"studio{s}"
        return s[:64]
    if outfit_name in KNOWN_SKIN_SLUGS:
        return KNOWN_SKIN_SLUGS[outfit_name]
    has_non_ascii = any(ord(ch) > 127 for ch in outfit_name)
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "", outfit_name).lower()
    digest = hashlib.sha1(outfit_name.encode("utf-8")).hexdigest()
    if ascii_part and len(ascii_part) >= 3:
        if has_non_ascii:
            cand = f"studio{ascii_part[:28]}{digest[:4]}"
        else:
            cand = f"studio{ascii_part[:32]}"
    else:
        cand = f"studio{digest[:8]}"
    if cand in RESERVED_SKIN_IDS:
        cand = f"studio{cand}"
    return cand


def _prepare_garment_crop(src_img: Path, out_dir: Path) -> Path:
    """仅对文件名提示为三视图/turnaround/sheet 且宽高比 >= 1.25 的图裁出正面服装主体，防止普通横构图被误裁。"""
    fname_low = src_img.name.lower()
    if not any(tok in fname_low for tok in ("三视图", "sheet", "turnaround")):
        return src_img
    try:
        im = Image.open(src_img).convert("RGBA")
        w, h = im.size
        if w / float(max(1, h)) >= 1.25:
            # 3-view sheet: front view is left third (x: 4%..38%), garment bodice+skirt is y: 11%..56%
            crop = im.crop((int(w * 0.04), int(h * 0.11), int(w * 0.38), int(h * 0.56)))
            # Put neatly centered on a small white square/rect for clean reading
            out_dir.mkdir(parents=True, exist_ok=True)
            dst = out_dir / "_garment_crop_front.png"
            bg = Image.new("RGB", (crop.width + 40, crop.height + 40), (255, 255, 255))
            bg.paste(crop, (20, 20), crop)
            bg.save(dst, "PNG")
            return dst
    except Exception:
        pass
    return src_img


# ==============================================================================
# 3. 工业级抠图与 640px WebP 归一化（纯 cv2 + numpy + PIL + onnxruntime）
# ==============================================================================

def _get_isnet_session():
    global _ISNET_SESSION
    if not ISNET_MODEL.is_file():
        return None
    with _ISNET_LOCK:
        if _ISNET_SESSION is None:
            import onnxruntime as ort
            _ISNET_SESSION = ort.InferenceSession(str(ISNET_MODEL), providers=["CPUExecutionProvider"])
    return _ISNET_SESSION


def _isnet_person_prob(im: Image.Image) -> Optional[np.ndarray]:
    sess = _get_isnet_session()
    if sess is None:
        return None
    rgba = im.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    bg.alpha_composite(rgba)
    x = np.array(bg.convert("RGB").resize((1024, 1024), Image.Resampling.LANCZOS), dtype=np.float32)
    x = x / max(float(x.max()), 1e-6) - np.array([0.485, 0.456, 0.406], dtype=np.float32)
    inp = x.transpose(2, 0, 1)[None]
    out = sess.run(None, {sess.get_inputs()[0].name: inp})[0][0, 0]
    out = (out - out.min()) / (out.max() - out.min() + 1e-6)
    prob_u8 = (out * 255.0).clip(0, 255).astype(np.uint8)
    prob = np.array(Image.fromarray(prob_u8).resize(rgba.size, Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    return prob


def _edge_white_mask(im: Image.Image, bg_min: int = 225, bg_spread: int = 26, halo_iters: int = 1) -> np.ndarray:
    """从四条边缘做连通白底洪泛填充，返回 uint8 遮罩（255=前景，0=背景）。"""
    rgb = np.array(im.convert("RGB"), dtype=np.int16)
    h, w = rgb.shape[:2]
    mn = rgb.min(axis=-1)
    mx = rgb.max(axis=-1)
    is_bg_cand = (mn >= bg_min) & ((mx - mn) <= bg_spread)

    # cv2.connectedComponents 找出所有候选白底连通域，仅移除触碰图像四边的连通域
    num_labels, labels = cv2.connectedComponents(is_bg_cand.astype(np.uint8), connectivity=4)
    border_labels = set()
    border_labels.update(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[h - 1, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, w - 1]).tolist())
    border_labels.discard(0)

    bg = np.isin(labels, list(border_labels)) if border_labels else np.zeros((h, w), dtype=bool)

    if halo_iters > 0 and bg.any():
        light = (mn >= max(210, bg_min - 18)) & ((mx - mn) <= bg_spread + 10)
        kernel = np.ones((3, 3), np.uint8)
        bg_u8 = bg.astype(np.uint8)
        for _ in range(halo_iters):
            dil = cv2.dilate(bg_u8, kernel, iterations=1).astype(bool)
            bg = bg | (dil & light)
            bg_u8 = bg.astype(np.uint8)

    return np.where(bg, 0, 255).astype(np.uint8)


def _clean_hair_gaps(im: Image.Image) -> Tuple[Image.Image, int]:
    """用 isnet-anime 仅清理头发/手臂之间被围住的纯白背景缝，绝不动外轮廓和白衣服本体。"""
    prob = _isnet_person_prob(im)
    if prob is None:
        return im, 0
    rgba = im.convert("RGBA")
    arr = np.array(rgba, dtype=np.float32)
    rgb, al = arr[..., :3], arr[..., 3]
    keep = np.clip((prob - 0.25) / 0.35, 0.0, 1.0)
    mn = rgb.min(axis=-1)
    mx = rgb.max(axis=-1)
    light = ((mn >= 215) & ((mx - mn) < 35) & (al > 0)).astype(np.uint8)
    kernel3 = np.ones((3, 3), np.uint8)
    light_dil = cv2.dilate(light, kernel3, iterations=1) > 0
    w = np.where(light_dil, keep, 1.0)

    gone = cv2.dilate((w < 0.5).astype(np.uint8), kernel3, iterations=1)
    outside = cv2.dilate((al < 30).astype(np.uint8), kernel3, iterations=2)
    num_l, lbl, stats, _ = cv2.connectedComponentsWithStats(gone, connectivity=8)
    for i in range(1, num_l):
        area = int(stats[i, cv2.CC_STAT_AREA])
        touches_outside = bool(outside[lbl == i].any())
        if area < 18 or touches_outside:
            w[lbl == i] = 1.0

    # 只处理主体人物凸包/闭孔内部，避免误伤独立道具（比如浮空的碗/纸张）
    body_n, body_lbl, body_stats, _ = cv2.connectedComponentsWithStats((al > 30).astype(np.uint8), connectivity=8)
    if body_n > 2:
        main_idx = 1 + int(np.argmax(body_stats[1:, cv2.CC_STAT_AREA]))
        main_mask = (body_lbl == main_idx).astype(np.uint8)
        # 填充主体内部孔洞（外围先 pad 1px 零边框再从 (0,0) 洪泛，防止发丝触碰 (0,0) 导致反转）
        h_m, w_m = main_mask.shape
        ff = np.pad(main_mask, ((1, 1), (1, 1)), mode="constant", constant_values=0)
        pad = np.zeros((h_m + 4, w_m + 4), np.uint8)
        cv2.floodFill(ff, pad, (0, 0), 2)
        filled_main = ff[1:-1, 1:-1] != 2
        w[~filled_main] = 1.0

    new_al = al * w
    removed = int(((al > 128) & (new_al <= 128)).sum())
    if removed < 30:
        return rgba, 0
    out = np.array(rgba)
    out[..., 3] = np.clip(np.round(new_al), 0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGBA"), removed


def _drop_debris_and_ground(im: Image.Image, mask_u8: np.ndarray) -> Image.Image:
    """去掉小碎片和脚底扁平投影，把站得比主角脚底更低的独立道具抬齐到同一地面。"""
    fg = (mask_u8 > 0).astype(np.uint8)
    num_l, labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if num_l <= 1:
        out = im.convert("RGBA")
        out.putalpha(Image.fromarray(mask_u8, "L"))
        return out

    areas = stats[1:, cv2.CC_STAT_AREA]
    main_idx = 1 + int(np.argmax(areas))
    main_area = int(stats[main_idx, cv2.CC_STAT_AREA])
    main_top = int(stats[main_idx, cv2.CC_STAT_TOP])
    main_h = int(stats[main_idx, cv2.CC_STAT_HEIGHT])
    main_bottom = main_top + main_h

    keep_ids = {main_idx}
    for i in range(1, num_l):
        if i == main_idx:
            continue
        area = int(stats[i, cv2.CC_STAT_AREA])
        top = int(stats[i, cv2.CC_STAT_TOP])
        h = int(stats[i, cv2.CC_STAT_HEIGHT])
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        is_shadow = (h < main_h * 0.08) and (w > h * 3) and (top > main_top + main_h * 0.8)
        if area >= main_area * 0.004 and not is_shadow:
            keep_ids.add(i)

    clean_mask = np.where(np.isin(labels, list(keep_ids)), mask_u8, 0).astype(np.uint8)
    rgba = im.convert("RGBA")
    rgba.putalpha(Image.fromarray(clean_mask, "L"))

    # 对齐比主角脚底更低的独立小道具
    arr = np.array(rgba)
    out = arr.copy()
    for i in keep_ids:
        if i == main_idx:
            continue
        top = int(stats[i, cv2.CC_STAT_TOP])
        left = int(stats[i, cv2.CC_STAT_LEFT])
        h = int(stats[i, cv2.CC_STAT_HEIGHT])
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        bottom = top + h
        if bottom <= main_bottom + 2:
            continue
        dy = bottom - main_bottom
        if top - dy < 0:
            continue
        sel = labels[top:bottom, left:left + w] == i
        patch = arr[top:bottom, left:left + w].copy()
        out[top:bottom, left:left + w][sel] = 0
        out[top - dy:bottom - dy, left:left + w][sel] = patch[sel]

    return Image.fromarray(out, "RGBA")


def mat_and_normalize_sprite(
    raw_bytes: bytes,
    out_webp: Path,
    *,
    is_white_outfit: bool = False,
    target_h: int = TARGET_H,
) -> Dict[str, Any]:
    """把生图结果抠成干净透明底并归一化为 640px 高 RGBA WebP。"""
    im = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    alpha = np.array(im.getchannel("A"))
    native_transparent = float((alpha < 250).mean()) > 0.05
    method = "native_alpha"

    if native_transparent:
        mask_u8 = np.where(alpha >= 16, 255, 0).astype(np.uint8)
        im = _drop_debris_and_ground(im, mask_u8)
    else:
        bg_min = 246 if is_white_outfit else 225
        bg_spread = 12 if is_white_outfit else 26
        halo = 1 if is_white_outfit else 1
        mask_u8 = _edge_white_mask(im, bg_min=bg_min, bg_spread=bg_spread, halo_iters=halo)
        fg_ratio = float((mask_u8 > 0).mean())
        method = "edge_flood"

        # 断边保护：若白衣描边有缺口导致洪泛把主体冲空（前景占比 < 8%），或整图没抠动（> 94%），启用 isnet-anime 全图抠图
        if fg_ratio < 0.08 or fg_ratio > 0.94:
            prob = _isnet_person_prob(im)
            if prob is not None:
                mask_u8 = np.where(prob >= 0.45, 255, 0).astype(np.uint8)
                method = "isnet_fallback"

        im = _drop_debris_and_ground(im, mask_u8)
        im, _gap_rm = _clean_hair_gaps(im)

    # 1px 收缩+柔和抗锯齿，避免黑底桌面上出现白毛边
    a_ch = im.getchannel("A")
    a_soft = a_ch.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.8))
    im.putalpha(a_soft)

    bbox = im.getbbox()
    if not bbox:
        raise ValueError("抠图后整张图完全透明（bbox 为空）")
    im = im.crop(bbox)

    new_w = max(1, round(im.width * target_h / im.height))
    im = im.resize((new_w, target_h), Image.Resampling.LANCZOS)

    # 基本体检 + 原子落盘（不合格帧直接删临时文件，避免断点续传误跳过坏帧）
    arr_a = np.array(im.getchannel("A"))
    opaque_ratio = float((arr_a > 30).mean())
    aspect = im.width / float(im.height)
    out_webp.parent.mkdir(parents=True, exist_ok=True)
    tmp_webp = out_webp.parent / f".{out_webp.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp.webp"
    try:
        im.save(tmp_webp, "WEBP", quality=92, method=6)
        size_kb = tmp_webp.stat().st_size / 1024.0
        ok = (0.35 <= aspect <= 2.35) and (opaque_ratio >= 0.14) and (size_kb >= 5.0)
        if ok:
            _atomic_replace_win(tmp_webp, out_webp)
        else:
            tmp_webp.unlink(missing_ok=True)
    finally:
        if tmp_webp.exists():
            try:
                tmp_webp.unlink()
            except OSError:
                pass

    return {
        "ok": ok,
        "method": method,
        "native_transparent": native_transparent,
        "width": im.width,
        "height": im.height,
        "aspect": round(aspect, 3),
        "opaque_ratio": round(opaque_ratio, 3),
        "size_kb": round(size_kb, 1),
    }


def apply_fix_blink(idle_webp: Path, blink_webp: Path) -> str:
    """只把 idle-blink 的眼部差异柔和贴回 idle，实现零抖动眨眼。"""
    idle = Image.open(idle_webp).convert("RGBA")
    blink = Image.open(blink_webp).convert("RGBA")
    if blink.size != idle.size:
        blink = blink.resize(idle.size, Image.Resampling.LANCZOS)
    diff = ImageChops.difference(idle.convert("L"), blink.convert("L"))
    band = diff.crop((0, 0, idle.width, int(idle.height * 0.6))).point(lambda v: 255 if v > 60 else 0)
    box = band.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(25)).getbbox()
    if not box:
        return "no_eye_diff_kept_raw"
    x0, y0, x1, y1 = box
    area_pct = (x1 - x0) * (y1 - y0) * 100 // max(1, idle.width * idle.height)
    if area_pct > 38:
        # 差异框太大说明整图移位过多，不硬裁，保留 blink
        return f"diff_too_large({area_pct}%)_kept_raw"
    mask = Image.new("L", idle.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((x0 - 6, y0 - 6, x1 + 6, y1 + 6), radius=22, fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(5))
    tmp_b = blink_webp.parent / f".{blink_webp.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp.webp"
    try:
        Image.composite(blink, idle, mask).save(tmp_b, "WEBP", quality=92, method=6)
        _atomic_replace_win(tmp_b, blink_webp)
    finally:
        if tmp_b.exists():
            try:
                tmp_b.unlink()
            except OSError:
                pass
    return f"composited_eyes_{box}_{area_pct}%"


# ==============================================================================
# 4. 提示词构造（锚点定妆 + 38 姿态扩帧）
# ==============================================================================

def build_anchor_prompt(outfit: Dict[str, Any]) -> str:
    white_extra = (
        "\n- WHITE GARMENT OUTLINE RULE (CRITICAL): Because this outfit is pure white / cream, draw a clear, continuous, closed dark charcoal-navy outline around EVERY outer edge of the white fur collar, capelet, ruffled skirt, short socks, and shoes so nothing ever merges into the background."
        if outfit["is_white_outfit"]
        else ""
    )
    return f"""You are creating the base standing idle desktop-pet sprite for an existing anime chibi character wearing a brand-new outfit.

REFERENCE IMAGES (in exact upload order):
- Reference 1 (`default/idle.webp`): EXACT CHARACTER IDENTITY, FACE, HAIR, AND ULTRA-COMPACT BODY SILHOUETTE LOCK.
- Reference 2 (`hoodie/idle.webp`): EXACT ALTERNATE-OUTFIT CHIBI PROPORTION LOCK (showing her WITHOUT a maid headdress, and showing the exact ultra-short stubby legs & wide round chibi silhouette!).
  KEEP 100% IDENTICAL PROPORTIONS & FEATURES from Reference 1 & Reference 2:
  * **CRITICAL BODY PROPORTION — ULTRA-COMPACT 1.8-HEAD CHIBI (EXACTLY like Reference 1 & 2!)**:
    - Giant round head + big fluffy wavy hair occupies **~55% of the entire character height**.
    - Short chubby torso + wide flared skirt occupies **~32% of height**, reaching almost all the way down to her shoes.
    - **TINY STUBBY CHIBI FEET/SHOES occupy ONLY the bottom ~12–13% right underneath the skirt hem!** Just tiny short socks/cuffs and rounded chibi shoes peeking out right under the skirt — **STRICTLY NO long legs, NO exposed knees, NO slim tall calves, NO 2.5–3 head tall doll proportions!** Keep the overall character width/height compact and chunky (silhouette aspect ratio ~0.88–0.96, matching Reference 1 & 2!).
  * Face & hair from Reference 1: big round bright-blue eyes, pink blush, cheerful open smile, deep indigo/navy wavy long hair fading to bright cyan-blue at tips, ONE curled ahoge on top, dark-navy whale-fin ears on both sides of head, big dark-navy whale tail curling out on viewer's right.
  * Exact art style: crisp dark-navy/charcoal lineart, flat two-tone cel shading, soft clean palette.
  * Standing centered idle pose, facing straight toward the viewer, both tiny stubby arms tucked cheerfully at her chest/front, feet close together.
  * DO NOT KEEP Reference 1's maid headdress/dress or Reference 2's hoodie/orange clip! REMOVE the white frilly maid headdress and orange asterisk clip completely!

- Reference 3: Brand-new outfit garment design ONLY (「{outfit['name']}」).
  Outfit details: {outfit['description'] or outfit['name']}.{(' Visual keywords: ' + outfit['prompt_en'] + '.') if outfit.get('prompt_en') else ''}
  TRANSFER ALL garment details (collar, ribbons/bows, anchor emblem/pocket or fluffy fur collar/capelet/buttons, sleeves, skirt pleats/ruffles, matching short chibi socks & cute chibi shoes) faithfully onto the **ULTRA-SHORT CHUNKY 1.8-HEAD CHIBI BODY** of Reference 1 & 2! Completely ignore any invisible/ghost mannequin or grey mannequin and ignore any handheld clutter.

STRICT OUTPUT FORMAT RULES:
- Single standalone full-body chibi character ONLY (NO turnaround sheet, NO 3-view collage, NO split panels, NO text, NO watermark, NO floating icons).
- Real transparent background (or pure flat #FFFFFF white if transparent unavailable). Zero floor, zero shadow, zero glow, zero border.
- Full body standing centered, facing viewer; head near top and tiny chibi shoes near bottom, filling ~88% of canvas height, WIDE & CHUNKY like Reference 1 & 2.
- Continuous, closed dark outline around the ENTIRE outer silhouette (hair, ahoge, whale-fin ears, sleeves, skirt, shoes, whale tail).{white_extra}
"""


def build_pose_prompt(pose: str, outfit: Dict[str, Any]) -> str:
    action_text = get_pose_action_text(pose)
    white_extra = (
        "\n- Maintain a clear continuous closed dark outline around all white/cream garment edges (fur collar, cape, ruffles, short socks, shoes)."
        if outfit["is_white_outfit"]
        else ""
    )
    if pose == "idle-blink":
        return f"""You are drawing the blinking frame (`idle-blink`) for this exact desktop-pet chibi character.

REFERENCE IMAGE:
- Reference 1: The standing idle base sprite of this character in her 「{outfit['name']}」 outfit.

TASK:
- Keep the ENTIRE image pixel-faithful to Reference 1: exact same head position, hair, ahoge, whale-fin ears, whale tail, outfit, ultra-short chibi legs/feet, hands, scale, and framing.
- Change ONLY her eyes to softly, happily closed eyelids (gentle curved closed-eye lines), keeping her cheerful mouth and rosy cheeks.
- Real transparent background (or pure solid #FFFFFF white background). No floor, no shadow, no text, no floating symbols.{white_extra}
"""

    return f"""You are drawing one desktop-pet action sprite (`{pose}`) for an existing anime chibi character.

REFERENCE IMAGES (in exact upload order):
- Reference 1: CHARACTER, PROPORTION & OUTFIT LOCK (this ultra-compact 1.8-head chibi whale girl wearing 「{outfit['name']}」: {outfit['description'] or outfit['name']}).
  KEEP 100% EXACTLY from Reference 1:
  * Her ULTRA-COMPACT 1.8-head chunky chibi proportion (giant head ~55% of height, very short chubby torso & skirt, TINY stubby little legs/shoes directly below the skirt hem — NEVER stretch her legs longer!).
  * Her face, navy-to-bright-blue wavy hair, curled ahoge, dark-navy whale-fin ears, dark-navy whale tail, and exact art style (clean dark lineart, flat two-tone cel shading).
  * Her EXACT 「{outfit['name']}」 outfit (every collar, ribbon, emblem, sleeve, skirt, short sock, and shoe detail). NEVER revert to a maid headdress or maid dress!

- Reference 2: POSE, EXPRESSION, PROPORTION & PROP REFERENCE (`{pose}`).
  COPY the exact compact chibi body proportions, pose, limb positions, head tilt, facial expression, and hand-held props (e.g. rice bowl, chopsticks, pillow, papers, brush, drink) from Reference 2.
  STRICTLY IGNORE Reference 2's maid dress and white frilly maid headdress — she MUST wear Reference 1's 「{outfit['name']}」 outfit!

POSE DESCRIPTION (`{pose}`):
- {action_text}

STRICT OUTPUT FORMAT RULES:
- Single full-body ultra-compact 1.8-head chibi character, centered, filling ~85–90% of canvas height at the EXACT same chunky chibi scale and tiny leg length as Reference 1 & Reference 2.
- Real transparent background (or pure solid flat #FFFFFF white background). No floor, no cast shadow, no glow, no frame.
- No text, no letters, no speech bubbles, no floating symbols (no ?, !, hearts, music notes, Zzz, sweat drops, sparkles, speed lines).
- Continuous, closed dark outline around the entire silhouette (hair, ears, outfit, props, whale tail).{white_extra}
"""


# ==============================================================================
# 5. 生图 API 调用（复用 image_studio 配置，支持自动探测 background=transparent）
# ==============================================================================

def _call_sprite_edit_api(
    prompt: str,
    ref_paths: List[Path],
    api_cfg: Dict[str, Any],
    size: str = "1024x1024",
    *,
    abort_event: Optional[threading.Event] = None,
) -> Tuple[Optional[bytes], str]:
    global _BG_TRANSPARENT_SUPPORTED
    base_url = str(api_cfg.get("baseUrl") or "").strip().rstrip("/")
    api_key = str(api_cfg.get("apiKey") or "").strip()
    model = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()
    quality = str(api_cfg.get("quality") or "").strip()
    timeout = float(api_cfg.get("timeoutSec", 240) or 240)

    if not base_url or not api_key:
        raise FatalBillingAuthError("image_studio/config.json 缺少 api.baseUrl 或 api.apiKey")

    headers_base = {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "XiaoXiPetSkinBuilder/1.0",
    }

    with _BG_FLAG_LOCK:
        try_transparent = (_BG_TRANSPARENT_SUPPORTED is not False)

    last_err = ""
    for attempt in range(3):
        if abort_event is not None and abort_event.is_set():
            raise FatalBillingAuthError("已触发全局中止信号（上游余额/鉴权失败）")

        fields: List[Tuple[str, str]] = [
            ("model", model),
            ("prompt", prompt),
            ("size", size),
            ("n", "1"),
        ]
        if quality:
            fields.append(("quality", quality))
        if try_transparent:
            fields.append(("background", "transparent"))

        field_name = "image[]" if len(ref_paths) > 1 else "image"
        files: List[Tuple[str, str, bytes, str]] = []
        for idx_r, rp in enumerate(ref_paths, 1):
            fname, fbytes, ctype = studio._prepare_ref_upload_bytes(rp, max_side=1536)
            files.append((field_name, f"ref_{idx_r}_{fname}", fbytes, ctype))

        body, content_type = studio._build_multipart(fields, files)
        req = urllib.request.Request(
            f"{base_url}/images/edits",
            data=body,
            headers={**headers_base, "Content-Type": content_type},
            method="POST",
        )
        try:
            status, raw = studio._http_open(req, timeout=timeout)
            if 200 <= status < 300:
                if try_transparent:
                    with _BG_FLAG_LOCK:
                        _BG_TRANSPARENT_SUPPORTED = True
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception:
                    if raw[:8] == b"\x89PNG\r\n\x1a\n" or raw[:4] in (b"RIFF", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1"):
                        return raw, ""
                    last_err = f"返回非 JSON 且非图片: {raw[:200]!r}"
                    time.sleep(2.0)
                    continue

                if isinstance(obj, dict) and _is_fatal_billing_or_auth(200, json.dumps(obj, ensure_ascii=False)[:600]):
                    if abort_event is not None:
                        abort_event.set()
                    raise FatalBillingAuthError(f"HTTP 200 业务账单/鉴权错误: {str(obj)[:300]}")

                # 已成功计费并返回 JSON 响应：仅对返回 URL 的下载做独立重试，绝不再重复 POST /images/edits 扣费
                dl_err = ""
                data_arr = obj.get("data") if isinstance(obj, dict) else None
                has_url = bool(isinstance(data_arr, list) and data_arr and isinstance(data_arr[0], dict) and str(data_arr[0].get("url") or "").strip())
                dl_attempts = 3 if has_url else 1
                for dl_idx in range(dl_attempts):
                    if abort_event is not None and abort_event.is_set():
                        raise FatalBillingAuthError("已触发全局中止信号")
                    img_bytes, dl_err = studio._extract_image_from_openai_response(obj, timeout)
                    if img_bytes:
                        return img_bytes, ""
                    if dl_idx + 1 < dl_attempts:
                        time.sleep(1.5 * (dl_idx + 1))
                return None, dl_err or "解析或下载返回图片失败"
            else:
                txt = raw.decode("utf-8", errors="replace")[:400]
                last_err = f"HTTP {status}: {txt}"
                if _is_fatal_billing_or_auth(status, txt):
                    if abort_event is not None:
                        abort_event.set()
                    raise FatalBillingAuthError(last_err)
                # 若中转站不支持 background=transparent 参数，立刻降级重发
                if status == 400 and try_transparent and ("background" in txt.lower() or "unknown" in txt.lower() or "invalid" in txt.lower()):
                    with _BG_FLAG_LOCK:
                        _BG_TRANSPARENT_SUPPORTED = False
                    try_transparent = False
                    continue
                if status in (429, 500, 502, 503, 504):
                    time.sleep(3.0 * (attempt + 1))
                    continue
                break
        except FatalBillingAuthError:
            raise
        except Exception as exc:
            last_err = f"请求异常: {exc}"
            if _is_fatal_billing_or_auth(0, str(exc)):
                if abort_event is not None:
                    abort_event.set()
                raise FatalBillingAuthError(last_err) from exc
            time.sleep(2.5 * (attempt + 1))

    return None, last_err


# ==============================================================================
# 6. 单帧生成 + 整套调度 + 注册到桌宠
# ==============================================================================

def generate_single_pose(
    pose: str,
    outfit: Dict[str, Any],
    skin_id: str,
    api_cfg: Dict[str, Any],
    raw_dir: Path,
    skin_art_dir: Path,
    *,
    force: bool = False,
    abort_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    if pose not in VALID_POSES:
        raise ValueError(f"非法的姿态名称：{pose!r}")
    if abort_event is not None and abort_event.is_set():
        return {"pose": pose, "status": "error", "fatal": True, "aborted": True, "error": "已中止（上游余额/鉴权错误）"}

    out_webp = skin_art_dir / f"{pose}.webp"
    if out_webp.is_file() and not force and out_webp.stat().st_size > 4096:
        return {"pose": pose, "status": "skipped", "path": str(out_webp)}

    anchor_webp = skin_art_dir / "idle.webp"
    if pose == "idle":
        garment_ref = _prepare_garment_crop(outfit["primary_image"], raw_dir)
        hoodie_ref = ART_DIR / "hoodie" / "idle.webp"
        ref_paths = [DEFAULT_ART_DIR / "idle.webp", hoodie_ref if hoodie_ref.is_file() else DEFAULT_ART_DIR / "idle.webp", garment_ref]
        prompt = build_anchor_prompt(outfit)
    elif pose == "idle-blink":
        if not anchor_webp.is_file():
            return {"pose": pose, "status": "error", "error": "缺少 idle.webp 锚点"}
        ref_paths = [anchor_webp]
        prompt = build_pose_prompt(pose, outfit)
    else:
        if not anchor_webp.is_file():
            return {"pose": pose, "status": "error", "error": "缺少 idle.webp 锚点"}
        pose_ref = DEFAULT_ART_DIR / f"{pose}.webp"
        if not pose_ref.is_file():
            return {"pose": pose, "status": "error", "error": f"缺少默认动作参考图 {pose_ref}"}
        ref_paths = [anchor_webp, pose_ref]
        prompt = build_pose_prompt(pose, outfit)

    t0 = time.time()
    last_info: Dict[str, Any] = {}
    for try_idx in range(2):
        if abort_event is not None and abort_event.is_set():
            return {"pose": pose, "status": "error", "fatal": True, "aborted": True, "error": "已中止（上游余额/鉴权错误）"}
        try:
            raw_bytes, err = _call_sprite_edit_api(
                prompt,
                ref_paths,
                api_cfg,
                size="1024x1024",
                abort_event=abort_event,
            )
        except FatalBillingAuthError as exc:
            if abort_event is not None:
                abort_event.set()
            return {"pose": pose, "status": "error", "fatal": True, "error": str(exc)}

        if not raw_bytes:
            last_info = {"pose": pose, "status": "error", "error": err}
            continue

        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_path = raw_dir / f"{pose}_try{try_idx + 1}.png"
        try:
            Image.open(io.BytesIO(raw_bytes)).save(raw_path, "PNG")
        except Exception:
            raw_path.write_bytes(raw_bytes)

        try:
            mat_info = mat_and_normalize_sprite(
                raw_bytes,
                out_webp,
                is_white_outfit=outfit["is_white_outfit"],
                target_h=TARGET_H,
            )
        except Exception as exc:
            last_info = {"pose": pose, "status": "error", "error": f"抠图失败: {exc}"}
            continue

        blink_note = ""
        if pose == "idle-blink" and mat_info["ok"] and anchor_webp.is_file():
            try:
                blink_note = apply_fix_blink(anchor_webp, out_webp)
            except Exception as exc:
                blink_note = f"fix_blink_err:{exc}"

        last_info = {
            "pose": pose,
            "status": "ok" if mat_info["ok"] else "error",
            "elapsed": round(time.time() - t0, 1),
            "path": str(out_webp) if mat_info["ok"] else "",
            "raw": str(raw_path),
            **mat_info,
        }
        if not mat_info["ok"]:
            last_info["error"] = f"抠图体检未通过(aspect={mat_info['aspect']}, opaque={mat_info['opaque_ratio']}, size_kb={mat_info['size_kb']})"
        if blink_note:
            last_info["blink"] = blink_note
        if mat_info["ok"]:
            return last_info

    return last_info


def register_skin_to_pet(
    skin_id: str,
    outfit: Dict[str, Any],
    *,
    add_look: bool = True,
    activate: bool = False,
) -> Dict[str, Any]:
    """写入 pack/deepseek-q/figure.json 与 data/looks.json（跨进程文件锁 + 唯一临时文件原子替换），并直连通知桌宠服务热刷新。"""
    lock_path = PET_ROOT / ".pet_skin_register.lock"
    with _cross_process_file_lock(lock_path, timeout=15.0):
        fj = json.loads(FIGURE_JSON.read_text(encoding="utf-8"))
        opts: List[Dict[str, Any]] = fj["axes"][0]["options"]
        entry = {
            "id": skin_id,
            "name": {"zh": outfit["name"], "en": skin_id},
            "thumb": f"art/{skin_id}/idle.webp",
            "accent": "#4D6BFE",
            "studioOutfit": outfit["name"],
            "aliases": outfit["aliases"],
        }
        replaced = False
        for idx, o in enumerate(opts):
            if o.get("id") == skin_id:
                opts[idx] = entry
                replaced = True
                break
        if not replaced:
            opts.append(entry)

        tmp_f = FIGURE_JSON.parent / f".{FIGURE_JSON.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp_f.write_text(json.dumps(fj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _atomic_replace_win(tmp_f, FIGURE_JSON)
        finally:
            if tmp_f.exists():
                tmp_f.unlink(missing_ok=True)

        looks_updated = False
        if add_look and LOOKS_JSON.is_file():
            looks = json.loads(LOOKS_JSON.read_text(encoding="utf-8"))
            look_id = f"look-q-{skin_id}"
            look_obj = {
                "id": look_id,
                "name": f"Q版·{outfit['name']}",
                "skin": {"figure": "deepseek-q", "scheme": skin_id},
            }
            found = False
            for idx, lk in enumerate(looks):
                if lk.get("id") == look_id:
                    looks[idx] = look_obj
                    found = True
                    break
            if not found:
                looks.append(look_obj)
            tmp_l = LOOKS_JSON.parent / f".{LOOKS_JSON.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                tmp_l.write_text(json.dumps(looks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                _atomic_replace_win(tmp_l, LOOKS_JSON)
            finally:
                if tmp_l.exists():
                    tmp_l.unlink(missing_ok=True)
            looks_updated = True

    # 通知桌宠服务重新加载 looks & 可选立即穿上（绕过系统代理直连 127.0.0.1）
    api_notes: Dict[str, Any] = {}
    local_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for ep, payload in (
        ("/api/looks/reload", {}),
        *(
            [("/api/pet/switch", {"figure": "deepseek-q", "scheme": skin_id})]
            if activate
            else []
        ),
    ):
        try:
            req = urllib.request.Request(
                f"{PET_API_BASE}{ep}",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with local_opener.open(req, timeout=5) as resp:
                api_notes[ep] = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            api_notes[ep] = {"error": str(exc)}

    return {
        "registered": True,
        "replaced": replaced,
        "looks_updated": looks_updated,
        "skin_id": skin_id,
        "api": api_notes,
    }


def make_contact_sheet(skin_art_dir: Path, poses: Sequence[str], out_png: Path, cols: int = 8) -> Path:
    """把整套皮肤所有姿态拼成一张深灰棋盘格底预览总览图，方便肉眼一口气验收抠图和风格一致性。"""
    cell_w, cell_h = 200, 236
    items: List[Tuple[str, Image.Image]] = []
    for p in poses:
        fp = skin_art_dir / f"{p}.webp"
        if fp.is_file():
            try:
                items.append((p, Image.open(fp).convert("RGBA")))
            except Exception:
                pass
    if not items:
        raise ValueError("没有可拼图的 webp 文件")

    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (34, 38, 46))
    draw = ImageDraw.Draw(sheet)

    # 浅灰/深灰暗格背景，白边/未抠净白块一眼就能看出来
    for idx, (pose_name, im) in enumerate(items):
        cx = (idx % cols) * cell_w
        cy = (idx // cols) * cell_h
        for gy in range(0, cell_h - 24, 16):
            for gx in range(0, cell_w, 16):
                c = (52, 58, 68) if ((gx // 16 + gy // 16) % 2 == 0) else (42, 46, 56)
                draw.rectangle((cx + gx, cy + gy, min(cx + cell_w, cx + gx + 16), min(cy + cell_h - 24, cy + gy + 16)), fill=c)
        im_copy = im.copy()
        im_copy.thumbnail((cell_w - 14, cell_h - 34), Image.Resampling.LANCZOS)
        px = cx + (cell_w - im_copy.width) // 2
        py = cy + (cell_h - 28 - im_copy.height)
        sheet.paste(im_copy, (px, py), im_copy)
        draw.rectangle((cx, cy + cell_h - 24, cx + cell_w, cy + cell_h), fill=(24, 27, 33))
        draw.text((cx + 8, cy + cell_h - 19), pose_name, fill=(225, 232, 245))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_png, "PNG")
    return out_png


def sync_outfit_to_pet(
    outfit_name: str,
    *,
    skin_id: str = "",
    tier: str = "full",
    poses_override: Optional[List[str]] = None,
    anchor_only: bool = False,
    workers: int = 4,
    force: bool = False,
    register: bool = True,
    activate: bool = False,
    force_activate: bool = False,
    memory_home: str = studio.DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    cfg = studio.load_config(memory_home)
    api_cfg = dict(cfg.get("api") or {})
    outfit = load_studio_outfit(outfit_name, memory_home=memory_home)
    sid = make_skin_id(outfit["name"], skin_id)

    if anchor_only:
        pose_list = ["idle"]
    elif poses_override:
        cleaned = [p.strip() for p in poses_override if p and p.strip()]
        invalid_poses = [p for p in cleaned if p not in VALID_POSES]
        if invalid_poses:
            raise ValueError(f"包含未知或非法的姿态名称：{invalid_poses}")
        pose_list = cleaned
    else:
        pose_list = list(TIER_MAP.get(tier, COMMON_POSES))

    raw_dir = studio.get_studio_home(memory_home) / "pet_skin_builds" / sid / "raw"
    skin_art_dir = ART_DIR / sid
    skin_art_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"[sync] outfit={outfit['name']} -> skin_id={sid} | poses={len(pose_list)} | white_guard={outfit['is_white_outfit']} | workers={workers}",
        flush=True,
    )

    results: List[Dict[str, Any]] = []
    abort_event = threading.Event()

    # 1) 必先完成 idle 锚点
    if "idle" in pose_list:
        r_idle = generate_single_pose(
            "idle",
            outfit,
            sid,
            api_cfg,
            raw_dir,
            skin_art_dir,
            force=force,
            abort_event=abort_event,
        )
        results.append(r_idle)
        print(f"  [1/{len(pose_list)}] idle -> {r_idle.get('status')} ({r_idle.get('method', '')} {r_idle.get('size_kb', '')}KB)", flush=True)
        if r_idle.get("status") == "error":
            return {"ok": False, "skin_id": sid, "outfit": outfit["name"], "results": results, "error": r_idle.get("error")}

    rest_poses = [p for p in pose_list if p != "idle"]
    done_cnt = 1 if "idle" in pose_list else 0

    if rest_poses:
        max_w = max(1, min(int(workers or 1), 6, len(rest_poses)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = {
                pool.submit(
                    generate_single_pose,
                    p,
                    outfit,
                    sid,
                    api_cfg,
                    raw_dir,
                    skin_art_dir,
                    force=force,
                    abort_event=abort_event,
                ): p
                for p in rest_poses
            }
            for fut in concurrent.futures.as_completed(futs):
                p = futs[fut]
                try:
                    res = fut.result()
                except concurrent.futures.CancelledError:
                    res = {"pose": p, "status": "error", "fatal": True, "aborted": True, "error": "已取消（上游余额/鉴权错误）"}
                except Exception as exc:
                    res = {"pose": p, "status": "error", "error": str(exc)}
                if res.get("fatal") or abort_event.is_set():
                    abort_event.set()
                    for pending_f in futs:
                        pending_f.cancel()
                results.append(res)
                done_cnt += 1
                print(
                    f"  [{done_cnt}/{len(pose_list)}] {p} -> {res.get('status')} "
                    f"({res.get('method', '')} {res.get('size_kb', '')}KB {res.get('elapsed', '')}s"
                    f"{' ' + res.get('error', '') if res.get('error') else ''})",
                    flush=True,
                )

    ok_items = [r for r in results if r.get("status") in ("ok", "skipped")]
    ok_count = len(ok_items)
    err_items = [r for r in results if r.get("status") == "error"]

    sheet_path = ""
    if (skin_art_dir / "idle.webp").is_file() and len(pose_list) > 1:
        try:
            sp = make_contact_sheet(
                skin_art_dir,
                pose_list,
                studio.get_studio_home(memory_home) / "pet_skin_builds" / sid / "preview_sheet.png",
            )
            sheet_path = str(sp)
        except Exception as exc:
            print(f"  [warn] contact sheet failed: {exc}", flush=True)

    reg_info: Dict[str, Any] = {}
    if register and (skin_art_dir / "idle.webp").is_file():
        should_activate = bool(
            activate
            and not anchor_only
            and (force_activate or len(ok_items) >= max(1, int(len(pose_list) * 0.5)))
        )
        reg_info = register_skin_to_pet(sid, outfit, add_look=True, activate=should_activate)

    summary = {
        "ok": len(err_items) == 0,
        "outfit": outfit["name"],
        "skin_id": sid,
        "art_dir": str(skin_art_dir),
        "raw_dir": str(raw_dir),
        "preview_sheet": sheet_path,
        "total": len(pose_list),
        "succeeded": ok_count,
        "failed": len(err_items),
        "errors": err_items,
        "register": reg_info,
        "results": results,
    }
    report_path = studio.get_studio_home(memory_home) / "pet_skin_builds" / sid / "build_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="生图工作室衣柜 -> 小汐 Q版桌宠 (deepseek-q) 皮肤同步生成器")
    ap.add_argument("--outfit", required=True, help="生图工作室衣柜里的服装名（例如 深蓝船锚学院制服）")
    ap.add_argument("--skin-id", default="", help="可选自定义皮肤目录 ID（如 studio_sailor_anchor）")
    ap.add_argument("--tier", choices=("lite", "standard", "full"), default="full", help="姿态档位（默认 full=39姿）")
    ap.add_argument("--poses", default="", help="可选逗号分隔姿态列表（覆盖 --tier）")
    ap.add_argument("--anchor-only", action="store_true", help="只先生成 idle.webp 定妆锚点用于验货")
    ap.add_argument("--workers", type=int, default=4, help="并发生成线程数（默认 4）")
    ap.add_argument("--force", action="store_true", help="强制覆盖已存在的 webp 帧")
    ap.add_argument("--no-register", action="store_true", help="暂不注册进 figure.json / looks.json")
    ap.add_argument("--activate", action="store_true", help="生成注册后立刻切换桌面小汐穿上这套衣服")
    args = ap.parse_args()

    poses_ov = [x.strip() for x in args.poses.split(",") if x.strip()] if args.poses else None
    out = sync_outfit_to_pet(
        args.outfit,
        skin_id=args.skin_id,
        tier=args.tier,
        poses_override=poses_ov,
        anchor_only=args.anchor_only,
        workers=args.workers,
        force=args.force,
        register=not args.no_register,
        activate=args.activate,
    )
    print(json.dumps({k: v for k, v in out.items() if k != "results"}, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
