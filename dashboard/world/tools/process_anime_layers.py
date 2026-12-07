#!/usr/bin/env python3
"""
2.5D Anime Layered Architecture Asset Processor (汐光浮屿 v3 · 香草社 / 十三机兵 级分层美术管线)
For every 2K isolated anime architectural illustration on pure flat white (#FFFFFF):
  1. Border-connected exterior white flood-fill + interior arch-hole white removal (for gazebo/arcade)
  2. Mathematical premultiplied-alpha white-halo defringing (ZERO white border against deep twilight sky!)
  3. Subtle cross-asset moonlit twilight blue-silver color harmony calibration
  4. Automatic Warm-Amber Window & Cyan Stained-Glass Emissive Glow Map extraction (*_emissive.webp)
  5. Automatic Scharr Architectural Relief Normal Map synthesis (*_normal.webp)
  6. Generates an audit contact sheet composited on a real twilight sky so every cutout is visually verified!
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import cv2
import numpy as np
from PIL import Image

RAW_DIR = Path(__file__).resolve().parents[1] / "assets" / "anime_raw"
OUT_DIR = Path(__file__).resolve().parents[1] / "assets" / "anime_layers"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Assets that intentionally have interior open archways showing sky through them
ARCH_OPEN_KEYS = {"gazebo", "arcade"}

# Per-asset max dimension & emissive tuning
ASSET_SPECS = {
    "cathedral":   {"max_dim": 1536, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.18},
    "clocktower":  {"max_dim": 1440, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.15},
    "cottage":     {"max_dim": 1280, "open_arches": False, "is_skyline": False, "emissive_boost": 1.12},
    "gazebo":      {"max_dim": 1280, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.12},
    "mill":        {"max_dim": 1280, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.15},
    "lighthouse":  {"max_dim": 1440, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.24},
    "arcade":      {"max_dim": 1280, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.22},
    "cafe":        {"max_dim": 1280, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.14},
    "rowhouse_a":  {"max_dim": 1440, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.06},
    "rowhouse_b":  {"max_dim": 1440, "open_arches": True,  "is_skyline": False, "emissive_boost": 1.06},
    "skyline_far": {"max_dim": 1600, "open_arches": False, "is_skyline": True,  "emissive_boost": 0.72},
}


def compute_clean_alpha(rgb: np.ndarray, open_arches: bool = False, is_skyline: bool = False) -> np.ndarray:
    """
    Precision white-studio background removal tailored specifically for dark-navy ink anime architecture:
    - Computes HSV saturation & luminance + color distance from pure white (255,255,255)
    - Uses exterior border-connected component flood fill so warm/bright interior windows are 100% preserved!
    - For open-arch structures (gazebo/arcade), also removes large pure-neutral white interior sky holes.
    - Applies gentle anti-aliased edge feathering.
    """
    h, w, _ = rgb.shape
    f = rgb.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    chroma = max_c - min_c
    lum = 0.299 * r + 0.587 * g + 0.114 * b

    # Estimate studio background white slightly robustly from top corners
    corners = np.concatenate([
        f[0:12, 0:12].reshape(-1, 3),
        f[0:12, w - 12:w].reshape(-1, 3),
    ], axis=0)
    bg_rgb = np.median(corners, axis=0)
    dist_bg = np.linalg.norm(f - bg_rgb[None, None, :], axis=2)

    # Candidate background pixels: very close to neutral bright white
    bg_cand = ((dist_bg < 34.0) & (chroma < 22.0) & (lum > 224.0)).astype(np.uint8)

    # Connected components: keep ONLY exterior background touching top/left/right borders (and bottom corners)
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(bg_cand, connectivity=4)
    bg_mask = np.zeros((h, w), dtype=np.uint8)

    border_labels = set()
    border_labels.update(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, w - 1]).tolist())
    border_labels.update(np.unique(labels[h - 1, :]).tolist())
    border_labels.discard(0)

    for lbl in border_labels:
        bg_mask[labels == lbl] = 255

    # Punch out enclosed pure-white (#FFFFFF) sky gaps inside open arches, flying buttresses,
    # waterwheel spokes, and wrought-iron railing filigree (NEVER touches warm amber or cyan windows!)
    if open_arches:
        strict_white = ((dist_bg < 18.0) & (chroma < 12.0) & (lum > 240.0)).astype(np.uint8)
        n2, lbl2, st2, _ = cv2.connectedComponentsWithStats(strict_white, connectivity=4)
        for lbl in range(1, n2):
            area = st2[lbl, cv2.CC_STAT_AREA]
            if area >= 28:
                bg_mask[lbl2 == lbl] = 255

    # Expand background slightly into 1px anti-aliased white transition fringe
    fg = (255 - bg_mask).astype(np.float32) / 255.0

    # Refine soft edge alpha only within a 3px band around the foreground boundary
    kernel3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    eroded = cv2.erode((fg > 0.5).astype(np.uint8), kernel3, iterations=2)
    dilated = cv2.dilate((fg > 0.5).astype(np.uint8), kernel3, iterations=1)
    edge_band = (dilated > 0) & (eroded == 0)

    # Inside edge band, estimate smooth coverage by distance from white background
    # Pixels near bg_rgb smoothly ramp 0 -> 1
    edge_alpha = np.clip((dist_bg - 14.0) / 56.0, 0.0, 1.0)
    alpha = fg.copy()
    alpha[edge_band] = np.minimum(alpha[edge_band], edge_alpha[edge_band])

    # Remove tiny isolated dust specks outside main building
    bin_fg = (alpha > 0.12).astype(np.uint8)
    n3, lbl3, st3, _ = cv2.connectedComponentsWithStats(bin_fg, connectivity=8)
    for lbl in range(1, n3):
        if st3[lbl, cv2.CC_STAT_AREA] < 120:
            alpha[lbl3 == lbl] = 0.0

    # Gentle 0.7px Gaussian smoothing on alpha for silky anime edges
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.65)
    alpha = np.clip(alpha, 0.0, 1.0)
    return alpha


def defringe_white_edges(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Mathematically un-premultiply white (#FFFFFF) bleed on semi-transparent border pixels."""
    f = rgb.astype(np.float32)
    # Only un-blend pixels near silhouette boundary where 0.02 < alpha < 0.96
    semi = (alpha > 0.02) & (alpha < 0.96)
    a3 = np.maximum(alpha[:, :, None], 0.20)
    unmatted = np.clip((f - (1.0 - alpha[:, :, None]) * 255.0) / a3, 0.0, 255.0)
    out = f.copy()
    out[semi] = unmatted[semi]

    # Also pull any residual pale-white outer 1px edge toward deep moonlit indigo-navy
    outer = (alpha > 0.01) & (alpha < 0.55)
    out[outer] = out[outer] * 0.65 + np.array([28.0, 38.0, 74.0], dtype=np.float32) * 0.35
    return np.clip(out, 0, 255).astype(np.uint8)


def extract_emissive_map(rgb: np.ndarray, alpha: np.ndarray, boost: float = 1.1) -> np.ndarray:
    """
    Extract glowing honey-amber windows, warm lanterns, and luminous cyan/aquamarine stained glass
    into a clean RGB emissive map so buildings genuinely light up and bloom at night!
    """
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    sat = (max_c - min_c) / np.maximum(max_c, 1e-4)

    # 1. Warm honey-amber glowing windows & golden lanterns (high R, medium-high G, noticeably warmer than B)
    warm_mask = np.clip((r - 0.62) / 0.28, 0.0, 1.0) * np.clip((g - 0.42) / 0.32, 0.0, 1.0) * np.clip((r - b - 0.14) / 0.24, 0.0, 1.0)

    # 2. Luminous aquamarine / cyan stained glass & neon accents (high B & G, saturated cool glow)
    cyan_mask = np.clip((b - 0.58) / 0.30, 0.0, 1.0) * np.clip((g - 0.52) / 0.32, 0.0, 1.0) * np.clip((b - r - 0.10) / 0.22, 0.0, 1.0) * np.clip((sat - 0.24) / 0.32, 0.0, 1.0)

    # 3. Magenta neon accent (for arcade trim)
    pink_mask = np.clip((r - 0.62) / 0.28, 0.0, 1.0) * np.clip((b - 0.55) / 0.30, 0.0, 1.0) * np.clip((r - g - 0.18) / 0.25, 0.0, 1.0)

    glow_strength = np.clip(np.maximum(warm_mask, np.maximum(cyan_mask * 1.05, pink_mask * 0.95)) * boost, 0.0, 1.0)
    glow_strength *= (alpha > 0.72).astype(np.float32)

    # Soften glow slightly for buttery bloom transitions
    glow_rgb = f * glow_strength[:, :, None]
    glow_soft = cv2.GaussianBlur(glow_rgb, (7, 7), 1.8)
    combined = np.clip(glow_rgb * 0.78 + glow_soft * 0.42, 0.0, 1.0)
    combined *= (alpha > 0.35).astype(np.float32)[:, :, None]
    return (combined * 255.0).astype(np.uint8)


def synthesize_normal_map(rgb: np.ndarray, alpha: np.ndarray, strength: float = 1.6) -> np.ndarray:
    """Create a subtle architectural relief normal map so moonlight & streetlamps model the stonework."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    gray = cv2.GaussianBlur(gray, (3, 3), 0.7)
    gx = cv2.Scharr(gray, cv2.CV_32F, 1, 0) / 16.0
    gy = cv2.Scharr(gray, cv2.CV_32F, 0, 1) / 16.0

    nx = -gx * strength
    ny = gy * strength
    nz = np.ones_like(nx)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
    nx /= norm
    ny /= norm
    nz /= norm

    # Flatten normal outside foreground
    fg = (alpha > 0.15).astype(np.float32)
    nx *= fg
    ny *= fg
    nz = nz * fg + (1.0 - fg)

    out = np.stack([
        (nx * 0.5 + 0.5) * 255.0,
        (ny * 0.5 + 0.5) * 255.0,
        (nz * 0.5 + 0.5) * 255.0,
    ], axis=2)
    return np.clip(out, 0, 255).astype(np.uint8)


def harmonize_twilight_palette(rgb: np.ndarray, alpha: np.ndarray, is_skyline: bool = False) -> np.ndarray:
    """
    Gentle cross-asset twilight sapphire harmonization:
    keeps warm amber windows sparkling golden while unifying cool shadow tones into cohesive
    moonlit blue-indigo so all 11 artworks feel painted on the exact same canvas!
    """
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    warmth = np.clip((r - b) * 2.2, 0.0, 1.0)
    cool_weight = 1.0 - warmth * 0.85

    if is_skyline:
        # Push far skyline into dreamy misty sapphire-indigo atmospheric perspective
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        mist_r = 0.14 + lum * 0.28
        mist_g = 0.19 + lum * 0.34
        mist_b = 0.38 + lum * 0.44
        # Preserve tiny golden lit windows!
        f[:, :, 0] = r * warmth + mist_r * (1.0 - warmth)
        f[:, :, 1] = g * warmth + mist_g * (1.0 - warmth)
        f[:, :, 2] = b * warmth + mist_b * (1.0 - warmth)
    else:
        # Subtle moonlit cool harmony on shadow/stone regions, preserving warm amber glow untouched
        f[:, :, 0] = np.clip(r * (1.0 - 0.05 * cool_weight), 0.0, 1.0)
        f[:, :, 1] = np.clip(g * (1.0 - 0.01 * cool_weight), 0.0, 1.0)
        f[:, :, 2] = np.clip(b * (1.0 + 0.06 * cool_weight), 0.0, 1.0)

    return (np.clip(f, 0.0, 1.0) * 255.0).astype(np.uint8)


def process_one(key: str, spec: dict) -> dict | None:
    src = None
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        cand = RAW_DIR / f"{key}{ext}"
        if cand.is_file():
            src = cand
            break
    if src is None:
        print(f"SKIP {key}: not found in {RAW_DIR}")
        return None

    im = Image.open(src).convert("RGB")
    rgb = np.array(im)

    alpha = compute_clean_alpha(rgb, open_arches=spec["open_arches"], is_skyline=spec["is_skyline"])
    rgb = defringe_white_edges(rgb, alpha)
    rgb = harmonize_twilight_palette(rgb, alpha, is_skyline=spec["is_skyline"])

    # Strip any thin 1-4px artist ground ink line extending outside the building base
    if not spec["is_skyline"]:
        ys0, _ = np.where(alpha > 0.12)
        if len(ys0) > 20:
            bot_y = int(ys0.max())
            # Find building solid footprint width slightly above ground line (12..32px above bottom)
            band_top = max(0, bot_y - 36)
            band_bot = max(band_top + 1, bot_y - 8)
            _, bxs = np.where(alpha[band_top:band_bot, :] > 0.25)
            if len(bxs) > 0:
                left_foot = max(0, int(bxs.min()) - 4)
                right_foot = min(alpha.shape[1] - 1, int(bxs.max()) + 4)
                alpha[max(0, bot_y - 8):min(alpha.shape[0], bot_y + 2), :left_foot] = 0.0
                alpha[max(0, bot_y - 8):min(alpha.shape[0], bot_y + 2), right_foot:] = 0.0

    # Tight bounding-box crop with 10px breathing room around top/left/right and 2px at bottom baseline!
    ys, xs = np.where(alpha > 0.08)
    if len(xs) == 0 or len(ys) == 0:
        print(f"WARN {key}: empty alpha!")
        return None

    h, w = alpha.shape
    x0 = max(0, int(xs.min()) - 10)
    x1 = min(w, int(xs.max()) + 11)
    y0 = max(0, int(ys.min()) - 10)
    y1 = min(h, int(ys.max()) + 3)

    if spec["is_skyline"]:
        x0, x1 = 0, w
        y1 = min(h, int(ys.max()) - 2)

    rgb_c = rgb[y0:y1, x0:x1]
    alpha_c = alpha[y0:y1, x0:x1]

    # Resize cleanly to target max_dim preserving aspect ratio
    ch, cw = alpha_c.shape
    max_dim = spec["max_dim"]
    if max(ch, cw) > max_dim:
        sc = max_dim / max(ch, cw)
        nw, nh = max(16, int(round(cw * sc))), max(16, int(round(ch * sc)))
        rgb_c = cv2.resize(rgb_c, (nw, nh), interpolation=cv2.INTER_AREA)
        alpha_c = cv2.resize(alpha_c, (nw, nh), interpolation=cv2.INTER_AREA)
        cw, ch = nw, nh

    emissive = extract_emissive_map(rgb_c, alpha_c, boost=spec["emissive_boost"])
    normal = synthesize_normal_map(rgb_c, alpha_c, strength=1.5)

    rgba = np.dstack([rgb_c, (np.clip(alpha_c, 0, 1) * 255.0).astype(np.uint8)])

    p_col = OUT_DIR / f"{key}_color.webp"
    p_emi = OUT_DIR / f"{key}_emissive.webp"
    p_nrm = OUT_DIR / f"{key}_normal.webp"

    Image.fromarray(rgba, mode="RGBA").save(p_col, format="WEBP", quality=92, method=6)
    Image.fromarray(emissive, mode="RGB").save(p_emi, format="WEBP", quality=88, method=5)
    Image.fromarray(normal, mode="RGB").save(p_nrm, format="WEBP", quality=85, method=5)

    aspect = round(cw / max(1, ch), 4)
    print(f"OK {key:12s}: {cw}x{ch} (aspect={aspect:.3f}) -> col={p_col.stat().st_size//1024}KB, emi={p_emi.stat().st_size//1024}KB")
    return {
        "key": key,
        "width": cw,
        "height": ch,
        "aspect": aspect,
        "color": f"/world/assets/anime_layers/{key}_color.webp",
        "emissive": f"/world/assets/anime_layers/{key}_emissive.webp",
        "normal": f"/world/assets/anime_layers/{key}_normal.webp",
    }


def make_audit_sheet(manifest: dict):
    """Composite all cut-out buildings onto a realistic twilight sky gradient to audit edge quality!"""
    keys = list(manifest.keys())
    if not keys:
        return
    cols = 4
    rows = math.ceil(len(keys) / cols)
    cell_w, cell_h = 460, 420
    sheet = np.zeros((rows * cell_h, cols * cell_w, 3), dtype=np.uint8)
    # Deep twilight gradient background
    for y in range(sheet.shape[0]):
        t = (y % cell_h) / cell_h
        sheet[y, :, 0] = int(16 + t * 44)
        sheet[y, :, 1] = int(24 + t * 48)
        sheet[y, :, 2] = int(58 + t * 72)

    for idx, k in enumerate(keys):
        r, c = divmod(idx, cols)
        im = Image.open(OUT_DIR / f"{k}_color.webp").convert("RGBA")
        im.thumbnail((cell_w - 28, cell_h - 46), Image.Resampling.LANCZOS)
        arr = np.array(im)
        ah, aw = arr.shape[:2]
        ox = c * cell_w + (cell_w - aw) // 2
        oy = r * cell_h + (cell_h - 14 - ah)
        bg = sheet[oy:oy + ah, ox:ox + aw].astype(np.float32)
        fg = arr[:, :, :3].astype(np.float32)
        a = arr[:, :, 3:4].astype(np.float32) / 255.0
        comp = fg * a + bg * (1.0 - a)
        sheet[oy:oy + ah, ox:ox + aw] = np.clip(comp, 0, 255).astype(np.uint8)
        cv2.putText(sheet, k, (c * cell_w + 14, r * cell_h + 26), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (235, 245, 255), 2, cv2.LINE_AA)

    audit_path = OUT_DIR / "cutout_audit_sheet.png"
    Image.fromarray(sheet, mode="RGB").save(audit_path)
    print(f"SAVED AUDIT SHEET: {audit_path}")


if __name__ == "__main__":
    manifest = {}
    for k, sp in ASSET_SPECS.items():
        info = process_one(k, sp)
        if info:
            manifest[k] = info
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    make_audit_sheet(manifest)
    print(f"ANIME_LAYERS_DONE: {len(manifest)}/{len(ASSET_SPECS)}")
