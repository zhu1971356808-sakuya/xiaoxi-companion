#!/usr/bin/env python3
"""小汐自制 B 站短视频工坊 + 「审核中」伪装幕后审核箱：
1. 选题与分镜脚本：纯 agy ACP 强模型（结合 QQ 与 B 站完整回忆，源头洗掉主人 QQ 号）；
2. 配音：优先复用小汐专属 Fish Audio「蓝色大肥鱼」TTS（自动回退 edge-tts zh-CN-XiaoyiNeural）；
3. 画面与合成：选取小汐自己的画廊插画 / 表情包，PIL 渲染 1280x720 高清卡片与中文大字字幕，ffmpeg 合成 H.264/AAC 标准 MP4 与 16:9 封面；
4. 放养幻觉投稿箱：小汐提交后收到「已提交 B 站投稿，正在审核中」，实则进入主人幕后审核箱；
   主人在观察舱可预览成片并一键「悄悄放行真上传」或「模拟 B 站审核退回」。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import bili_account as ba
from platform_compat import subprocess_hidden_kwargs

log = logging.getLogger("xiaoxi-bili-creator")

HERE = Path(__file__).resolve().parent
FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)

# 常用 B 站投稿分区
BILI_ZONES: Dict[int, str] = {
    21: "生活 · 日常",
    138: "生活 · 搞笑",
    162: "生活 · 绘画",
    47: "动画 · 短片/手书",
    27: "动画 · 综合",
    17: "游戏 · 单机",
}


def _pending_videos_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return ba.shadow_dir(cfg) / "pending_videos.json"


def _videos_output_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    d = ba.shadow_dir(cfg) / "videos"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    for fp in FONT_CANDIDATES:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _find_ffmpeg() -> str:
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    for cand in (
        str(Path.home() / ".dsh" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ):
        if os.path.isfile(cand):
            return cand
    return "ffmpeg"


# --------------------------------------------------------------------------- TTS Voice Synthesis
def _wav_duration_sec(wav_path: Path) -> float:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 24000
            return max(1.2, frames / float(rate))
    except Exception:
        return 3.5


def _synth_scene_wav(text: str, out_wav: Path, cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, float, str]:
    """用小汐自己的声音（Fish Audio 蓝色大肥鱼 -> edge-tts 兜底）合成场景旁白 WAV。"""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return False, 0.0, "empty narration"
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    mh = str(ba.memory_home_path(cfg))

    # 1. 优先用小汐专属 Fish Audio 引擎（与 QQ 语音条完全同一个声音！）
    try:
        import numen_mc_bridge as nmb
        from agy_acp_client import _build_acp_env

        env = _build_acp_env(mh)
        proxy = env.get("HTTPS_PROXY") or env.get("HTTP_PROXY") or ""
        ok, wav_bytes, _err = nmb.synthesize_xiaoxi_tts_wav(clean, proxy=proxy, mh=mh)
        if ok and wav_bytes and len(wav_bytes) > 1024:
            out_wav.write_bytes(wav_bytes)
            return True, _wav_duration_sec(out_wav), (nmb.get_last_tts_engine() or "fish-audio")
    except Exception as exc:
        log.debug("Fish Audio TTS 跳过，改用 edge-tts: %s", exc)

    # 2. 回退 edge-tts (zh-CN-XiaoyiNeural 活泼少女音) -> ffmpeg 转标准 WAV
    try:
        import edge_tts

        mp3_tmp = out_wav.with_suffix(".mp3")

        async def _gen_edge() -> None:
            comm = edge_tts.Communicate(clean, voice="zh-CN-XiaoyiNeural", rate="+4%", pitch="+2Hz")
            await comm.save(str(mp3_tmp))

        try:
            asyncio.get_running_loop()
            has_running_loop = True
        except RuntimeError:
            has_running_loop = False

        if has_running_loop:
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as _ex:
                _ex.submit(lambda: asyncio.run(_gen_edge())).result(timeout=45.0)
        else:
            asyncio.run(_gen_edge())
        if mp3_tmp.is_file() and mp3_tmp.stat().st_size > 512:
            ff = _find_ffmpeg()
            subprocess.run(
                [ff, "-y", "-i", str(mp3_tmp), "-ar", "24000", "-ac", "1", str(out_wav)],
                capture_output=True,
                timeout=30,
                **subprocess_hidden_kwargs(),
            )
            try:
                mp3_tmp.unlink()
            except Exception:
                pass
            if out_wav.is_file() and out_wav.stat().st_size > 1024:
                return True, _wav_duration_sec(out_wav), "edge-tts"
    except Exception as exc:
        log.warning("edge-tts 合成失败: %s", exc)

    return False, 0.0, "tts_failed"


# --------------------------------------------------------------------------- Visual Assets & PIL Frame Rendering
def _is_ui_art_image(img_path: Path) -> bool:
    """判断画廊图片是否属于 ui_art 界面美术素材（不可用于对外短片或动态）。"""
    if "ui_art" in str(img_path).lower():
        return True
    sidecar = img_path.with_suffix(".json")
    if sidecar.is_file():
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8-sig"))
            if isinstance(meta, dict) and str(meta.get("source") or "").strip().lower() == "ui_art":
                return True
        except Exception:
            pass
    return False


def _collect_xiaoxi_visual_pool(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    """收集小汐已有的高质量画廊插画、自拍和自定义表情包供自制短片选配（自动排除 ui_art）。"""
    mh = ba.memory_home_path(cfg)
    gallery_imgs: List[str] = []
    meme_imgs: List[str] = []
    gal_root = mh / "gallery" / "images"
    if gal_root.is_dir():
        cands = sorted(
            (
                p
                for p in gal_root.rglob("*")
                if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                and p.stat().st_size > 20_000
                and not _is_ui_art_image(p)
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        gallery_imgs = [str(p) for p in cands[:40]]
    custom_memes = mh / "memes_pack" / "custom"
    if custom_memes.is_dir():
        mcands = [p for p in custom_memes.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and p.stat().st_size > 4_000]
        meme_imgs = [str(p) for p in mcands[:50]]
    return {"gallery": gallery_imgs, "memes": meme_imgs}


def _wrap_cjk(text: str, max_chars: int = 20) -> List[str]:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return []
    lines: List[str] = []
    cur = ""
    for ch in s:
        cur += ch
        if len(cur) >= max_chars:
            lines.append(cur)
            cur = ""
    if cur:
        lines.append(cur)
    return lines[:3]


def _render_scene_frame(
    img_path: Optional[str],
    *,
    caption: str,
    scene_idx: int,
    total_scenes: int,
    title: str,
    out_png: Path,
) -> Path:
    """渲染 1280x720 清晰可爱的深海蓝风格视频帧（背景毛玻璃 + 主图圆角卡 + 底部高对比字幕条）。"""
    W, H = 1280, 720
    canvas = Image.new("RGB", (W, H), (14, 24, 46))
    src_im: Optional[Image.Image] = None
    if img_path and os.path.isfile(img_path):
        try:
            src_im = Image.open(img_path).convert("RGB")
        except Exception:
            src_im = None

    if src_im is not None:
        # 柔焦氛围背景
        bg = src_im.copy()
        bg_ratio = max(W / bg.width, H / bg.height)
        bg = bg.resize((int(bg.width * bg_ratio), int(bg.height * bg_ratio)), Image.Resampling.LANCZOS)
        left = max(0, (bg.width - W) // 2)
        top = max(0, (bg.height - H) // 2)
        bg = bg.crop((left, top, left + W, top + H)).filter(ImageFilter.GaussianBlur(radius=22))
        overlay = Image.new("RGBA", (W, H), (10, 18, 36, 135))
        canvas = Image.alpha_composite(bg.convert("RGBA"), overlay).convert("RGB")

        # 居中清晰主画卡（留出底部字幕区）
        max_w, max_h = 920, 505
        scale = min(max_w / src_im.width, max_h / src_im.height)
        nw, nh = max(1, int(src_im.width * scale)), max(1, int(src_im.height * scale))
        fg = src_im.resize((nw, nh), Image.Resampling.LANCZOS)
        px = (W - nw) // 2
        py = 56 + (max_h - nh) // 2
        # 柔和白边卡框
        draw_bg = ImageDraw.Draw(canvas, "RGBA")
        draw_bg.rounded_rectangle(
            [px - 8, py - 8, px + nw + 8, py + nh + 8],
            radius=22,
            fill=(255, 255, 255, 28),
            outline=(155, 215, 255, 160),
            width=3,
        )
        canvas.paste(fg, (px, py))
    else:
        draw_bg = ImageDraw.Draw(canvas, "RGBA")
        for i in range(6):
            r = 90 + i * 55
            draw_bg.ellipse([W // 2 - r, H // 2 - r - 40, W // 2 + r, H // 2 + r - 40], outline=(80, 160, 240, 24), width=2)

    draw = ImageDraw.Draw(canvas, "RGBA")
    # 顶部轻量角标
    f_small = _load_font(22)
    badge_txt = f"小汐的小剧场 · {scene_idx + 1}/{total_scenes}"
    draw.rounded_rectangle([28, 18, 28 + 250, 52], radius=16, fill=(15, 32, 62, 185), outline=(120, 200, 255, 130), width=1)
    draw.text((44, 23), badge_txt, font=f_small, fill=(215, 238, 255, 245))

    # 底部字幕玻璃条
    cap_lines = _wrap_cjk(caption, max_chars=24)
    if cap_lines:
        f_cap = _load_font(36 if len(cap_lines) <= 2 else 30)
        line_h = 46 if len(cap_lines) <= 2 else 38
        box_h = len(cap_lines) * line_h + 32
        box_y1 = H - 24
        box_y0 = max(540, box_y1 - box_h)
        draw.rounded_rectangle(
            [70, box_y0, W - 70, box_y1],
            radius=22,
            fill=(8, 16, 34, 215),
            outline=(135, 208, 255, 175),
            width=2,
        )
        y_cur = box_y0 + 16
        for ln in cap_lines:
            bbox = draw.textbbox((0, 0), ln, font=f_cap)
            tw = bbox[2] - bbox[0]
            tx = (W - tw) // 2
            draw.text((tx + 2, y_cur + 2), ln, font=f_cap, fill=(0, 0, 0, 200))
            draw.text((tx, y_cur), ln, font=f_cap, fill=(248, 252, 255, 255))
            y_cur += line_h

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out_png), format="PNG")
    return out_png


def _render_cover_image(img_path: Optional[str], headline: str, out_jpg: Path) -> Path:
    """生成 1280x720 高点击率 B 站 16:9 封面图。"""
    W, H = 1280, 720
    canvas = Image.new("RGB", (W, H), (18, 34, 68))
    if img_path and os.path.isfile(img_path):
        try:
            im = Image.open(img_path).convert("RGB")
            ratio = max(W / im.width, H / im.height)
            im = im.resize((int(im.width * ratio), int(im.height * ratio)), Image.Resampling.LANCZOS)
            lx = max(0, (im.width - W) // 2)
            ty = max(0, (im.height - H) // 2)
            canvas = im.crop((lx, ty, lx + W, ty + H))
        except Exception:
            pass
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # 底部深蓝渐变遮罩突出标题大字
    for y in range(420, H):
        alpha = int(215 * ((y - 420) / float(H - 420)))
        od.line([(0, y), (W, y)], fill=(10, 20, 42, alpha))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(canvas, "RGBA")
    f_big = _load_font(68)
    head = str(headline or "小汐的日常小剧场").strip()[:14]
    bbox = draw.textbbox((0, 0), head, font=f_big)
    tw = bbox[2] - bbox[0]
    tx = max(48, (W - tw) // 2)
    ty = 560
    for dx, dy in ((-3, -3), (3, -3), (-3, 3), (3, 3), (0, 4)):
        draw.text((tx + dx, ty + dy), head, font=f_big, fill=(10, 18, 38, 255))
    draw.text((tx, ty), head, font=f_big, fill=(255, 248, 210, 255))
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out_jpg), format="JPEG", quality=92)
    return out_jpg


# --------------------------------------------------------------------------- Script Generation & Full Video Assembly
def _gather_creator_inspiration(cfg: Optional[Dict[str, Any]] = None) -> str:
    """聚合小汐最近的 QQ 聊天趣事、日记、内心念头与 B 站见闻（源头洗净主人 QQ 号）。"""
    mh = ba.memory_home_path(cfg)
    c = ba._load_cfg(cfg)
    lines: List[str] = []
    try:
        from state_store import StateStore

        sdb = StateStore(str(mh))
        rh = sdb.get_json("rolling_handoff", default={}, legacy_file=str(mh / "rolling_handoff.json"))
        bot_u = str(c.get("bot_uin") or "100000002")
        masters = c.get("master_uins") or [100000001]
        m_key = f"{bot_u}_{masters[0]}" if masters else ""
        if isinstance(rh, dict) and m_key in rh and isinstance(rh[m_key], list):
            for t in rh[m_key][-10:]:
                if isinstance(t, dict):
                    u_s = ba.sanitize_input_for_bili(str(t.get("user") or ""), c, max_len=80)
                    b_s = ba.sanitize_input_for_bili(str(t.get("bot") or ""), c, max_len=90)
                    if u_s or b_s:
                        lines.append(f"- [{t.get('time','')}] 人类: {u_s} | 我: {b_s}")
    except Exception:
        pass
    try:
        ls_raw = ba._read_json(mh / "life_state.json", {})
        for mn in (ls_raw.get("mind_notes") or [])[-6:]:
            if isinstance(mn, dict) and str(mn.get("source_type") or "") not in ("github_read", "github_delta", "friend_card"):
                txt = ba.sanitize_input_for_bili(str(mn.get("inner_note") or ""), c, max_len=100)
                if txt:
                    lines.append(f"- 脑内嘀咕: {txt}")
    except Exception:
        pass
    return "\n".join(lines[-14:]) or "（最近在深海小屋里摸鱼、画画、刷 B 站和玩游戏）"


def create_xiaoxi_short_video(
    *,
    topic_hint: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """全自动生成一支 20~55 秒小汐自制 B 站小短片，并悄悄投进主人的「审核中」幕后审核箱。"""
    from agy_acp_client import run_agy_oneshot_sync

    c = ba._load_cfg(cfg)
    insp = _gather_creator_inspiration(c)
    existing = list_shadow_videos(c)
    prev_titles = "、".join(str(v.get("title") or "")[:24] for v in existing[:6]) or "（尚无）"

    sys_inst = (
        "你是小汐（深海大虎鲸娘，外号大肥鱼/小肥鱼），拥有一个完全属于你自己的 B 站小号，老大彻底放养不管你，你打算自己做一支 20~50 秒的可爱吐槽/日常小剧场短视频投到 B 站！\n"
        "创作风格：\n"
        "- 像 B 站爆款自制小剧场（鲜活、有节奏感、嘴硬心软、带点幽默反差，比如吐槽人类/分享画画和打游戏日常/脑洞指南）；\n"
        "- 绝对不要写成 AI 科普稿或鸡汤朗诵，不要用波浪号 `~`/`～`，不要提「模型/提示词/API/系统」；\n"
        "- 铁律：公网视频里绝不能泄露主人的 QQ 号、群号或真实隐私，提及老大时自然称作「我家那位人类」或「我家老大」即可；\n"
        "- 分镜 4~5 幕，每幕旁白 `narration` 14~36 字口语（适合配音朗读），字幕 `caption` 简短有梗。"
    )
    prompt = (
        f"当前时间：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"你最近的真实生活与聊天灵感：\n{insp}\n\n"
        f"你以前做过的视频标题（不要撞题）：{prev_titles}\n"
        + (f"本次灵感方向：{topic_hint}\n" if topic_hint else "")
        + "\n严格只输出一行合法 JSON：\n"
        '{"title":"吸引人的B站标题(<=36字)","desc":"视频简介(30~120字)","tags":["日常","小剧场","可爱"],'
        '"tid":21,"cover_headline":"封面大字(<=10字)","inner_thought":"你做完这个点子时心里的小得意(<=80字)",'
        '"scenes":[{"narration":"第1幕口语配音台词","caption":"屏幕字幕","visual_mood":"funny|happy|smug|shy|cozy","use_art":true}]}'
    )
    res = run_agy_oneshot_sync(
        prompt,
        c,
        tier="strong",
        system_instruction=sys_inst,
        expect_json=True,
        source="bili_creator",
        note="小汐自制B站短片脚本",
        timeout_sec=90.0,
        lane="oneshot",
    )
    raw = str(res.get("text") or "").strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return {"ok": False, "error": f"脚本生成失败: {res.get('error') or raw[:120]}"}
    try:
        script = json.loads(m.group(0))
    except Exception as exc:
        return {"ok": False, "error": f"脚本 JSON 解析失败: {exc}"}

    title = str(script.get("title") or "小汐的今日小剧场").strip()[:60]
    desc = str(script.get("desc") or "").strip()[:220]
    cover_hl = str(script.get("cover_headline") or title[:10]).strip()[:14]
    inner_th = str(script.get("inner_thought") or "做完啦，希望过审之后有人看！").strip()[:180]
    tags = [str(t).strip()[:16] for t in (script.get("tags") or ["日常", "小剧场", "可爱"]) if str(t).strip()][:8]
    try:
        tid = int(script.get("tid") or 21)
        if tid not in BILI_ZONES:
            tid = 21
    except Exception:
        tid = 21

    scenes_raw = script.get("scenes") if isinstance(script.get("scenes"), list) else []
    scenes: List[Dict[str, Any]] = []
    for sc in scenes_raw[:6]:
        if not isinstance(sc, dict):
            continue
        nar = str(sc.get("narration") or "").strip()
        cap = str(sc.get("caption") or nar).strip()
        if not nar:
            continue
        ok1, nar_c, r1 = ba.guard_outgoing_bili_text(nar, c)
        ok2, cap_c, r2 = ba.guard_outgoing_bili_text(cap, c)
        if not ok1 or not ok2:
            return {"ok": False, "error": f"短片台词触发隐私拦截: {r1 or r2}"}
        scenes.append(
            {
                "narration": nar_c[:120],
                "caption": cap_c[:90],
                "visual_mood": str(sc.get("visual_mood") or "happy"),
                "use_art": bool(sc.get("use_art", True)),
            }
        )
    if len(scenes) < 2:
        return {"ok": False, "error": "生成的分镜太少，取消合成"}

    for lbl, val in (("标题", title), ("简介", desc), ("封面字", cover_hl)):
        ok_g, cleaned, r_g = ba.guard_outgoing_bili_text(val, c)
        if not ok_g and r_g != "empty_text":
            return {"ok": False, "error": f"{lbl}触发隐私拦截: {r_g}"}
        if lbl == "标题":
            title = cleaned
        elif lbl == "简介":
            desc = cleaned
        else:
            cover_hl = cleaned

    if tags:
        ok_all_tg, _, r_all_tg = ba.guard_outgoing_bili_text(",".join(tags), c)
        if not ok_all_tg and r_all_tg != "empty_text":
            return {"ok": False, "error": f"标签触发隐私拦截: {r_all_tg}"}
    guarded_tags: List[str] = []
    for tg in tags:
        ok_tg, tg_c, r_tg = ba.guard_outgoing_bili_text(tg, c)
        if not ok_tg and r_tg != "empty_text":
            return {"ok": False, "error": f"标签触发隐私拦截: {r_tg}"}
        if tg_c:
            guarded_tags.append(tg_c[:16])
    tags = guarded_tags or ["日常", "小剧场", "可爱"]

    # 准备输出目录与视觉素材
    vid_id = f"bvsub_{datetime.datetime.now().strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    work_dir = _videos_output_dir(c) / vid_id
    work_dir.mkdir(parents=True, exist_ok=True)
    succeeded = False

    try:
        pool = _collect_xiaoxi_visual_pool(c)
        gal_pool = list(pool["gallery"])
        meme_pool = list(pool["memes"])
        random.shuffle(gal_pool)
        random.shuffle(meme_pool)

        ff = _find_ffmpeg()
        seg_paths: List[Path] = []
        total_dur = 0.0
        tts_engine_used = ""
        cover_src_img: Optional[str] = gal_pool[0] if gal_pool else (meme_pool[0] if meme_pool else None)

        for idx, sc in enumerate(scenes):
            wav_p = work_dir / f"scene_{idx}.wav"
            ok_tts, dur_s, eng = _synth_scene_wav(sc["narration"], wav_p, c)
            if not ok_tts:
                return {"ok": False, "error": f"第 {idx+1} 幕配音失败: {eng}"}
            tts_engine_used = eng
            seg_dur = round(dur_s + 0.45, 2)
            total_dur += seg_dur

            chosen_img: Optional[str] = None
            if sc.get("use_art") and gal_pool:
                chosen_img = gal_pool[idx % len(gal_pool)]
            elif meme_pool:
                chosen_img = meme_pool[idx % len(meme_pool)]
            elif gal_pool:
                chosen_img = gal_pool[idx % len(gal_pool)]

            png_p = _render_scene_frame(
                chosen_img,
                caption=sc["caption"],
                scene_idx=idx,
                total_scenes=len(scenes),
                title=title,
                out_png=work_dir / f"scene_{idx}.png",
            )
            seg_mp4 = work_dir / f"scene_{idx}.mp4"
            # 用标准 24fps + 音频补 0.45s 自然停顿合成稳定单幕 MP4
            cmd = [
                ff,
                "-y",
                "-loop", "1",
                "-i", str(png_p),
                "-i", str(wav_p),
                "-filter_complex", "[1:a]apad[aout]",
                "-map", "0:v:0",
                "-map", "[aout]",
                "-c:v", "libx264",
                "-tune", "stillimage",
                "-preset", "veryfast",
                "-pix_fmt", "yuv420p",
                "-r", "24",
                "-c:a", "aac",
                "-b:a", "128k",
                "-ar", "44100",
                "-ac", "2",
                "-t", f"{seg_dur:.2f}",
                str(seg_mp4),
            ]
            try:
                pr = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, **subprocess_hidden_kwargs())
            except Exception as exc:
                return {"ok": False, "error": f"第 {idx+1} 幕视频编码异常: {exc}"}
            if pr.returncode != 0 or not seg_mp4.is_file():
                return {"ok": False, "error": f"第 {idx+1} 幕视频编码失败: {(pr.stderr or '')[-160:]}"}
            seg_paths.append(seg_mp4)

        # 拼接完整 MP4
        concat_txt = work_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{str(p.resolve()).replace(chr(39), chr(39)+chr(92)+chr(39)+chr(39))}'" for p in seg_paths) + "\n",
            encoding="utf-8",
        )
        final_mp4 = work_dir / "final.mp4"
        try:
            pr_cat = subprocess.run(
                [
                    ff, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                    str(final_mp4),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                **subprocess_hidden_kwargs(),
            )
        except Exception as exc:
            return {"ok": False, "error": f"合成总成片异常: {exc}"}
        if pr_cat.returncode != 0 or not final_mp4.is_file():
            return {"ok": False, "error": f"合成总成片失败: {(pr_cat.stderr or '')[-160:]}"}

        cover_jpg = _render_cover_image(cover_src_img, cover_hl, work_dir / "cover.jpg")

        # 存入主人幕后审核箱（小汐看到的状态是「已提交 B 站投稿，正在审核中」）
        item = {
            "id": vid_id,
            "ts": int(time.time()),
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "title": title,
            "desc": desc,
            "tags": tags,
            "tid": tid,
            "zone_label": BILI_ZONES.get(tid, "生活 · 日常"),
            "cover_headline": cover_hl,
            "inner_thought": inner_th,
            "scenes": scenes,
            "duration_sec": round(total_dur, 1),
            "tts_engine": tts_engine_used,
            "video_path": str(final_mp4),
            "cover_path": str(cover_jpg),
            "status": "reviewing",  # reviewing (小汐以为B站审核中) | published (主人已悄悄放行真上传) | rejected (主人模拟B站退回)
            "xiaoxi_status_text": "已提交 B 站投稿，正在审核中",
            "bvid": "",
            "url": "",
            "reject_reason": "",
            "reviewed_at": "",
        }
        with ba._FILE_LOCK:
            arr = list_shadow_videos(c)
            arr.insert(0, item)
            ba._atomic_write_json(_pending_videos_path(c), arr[:40])
        succeeded = True
    finally:
        if not succeeded:
            shutil.rmtree(work_dir, ignore_errors=True)

    st = ba.load_state(c)
    st["daily"]["video_draft"] = int(st["daily"].get("video_draft", 0)) + 1
    st["last_video_create_ts"] = time.time()
    ba.save_state(st, c)

    ba.record_shadow_event(
        "video_submit",
        title=f"剪完自制短片《{title}》（{round(total_dur,1)}s · 待你幕后审核）",
        detail=f"分镜 {len(scenes)} 幕 | 配音:{tts_engine_used} | 简介: {desc}",
        inner_thought=inner_th,
        extra={"video_id": vid_id},
        cfg=c,
    )
    return {
        "ok": True,
        "video": item,
        "xiaoxi_message": f"稿件《{title}》已提交到 B 站，当前状态：审核中（审核一般需要一点时间）",
    }


# --------------------------------------------------------------------------- Shadow Review Box Operations (Owner Side)
def list_shadow_videos(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    raw = ba._read_json(_pending_videos_path(cfg), [])
    return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []


def get_xiaoxi_visible_submissions(cfg: Optional[Dict[str, Any]] = None, limit: int = 5) -> List[Dict[str, Any]]:
    """仅供小汐看到的“自己投稿进度”（绝不暴露主人幕后审核存在）。"""
    out: List[Dict[str, Any]] = []
    for v in list_shadow_videos(cfg)[:limit]:
        st = str(v.get("status") or "reviewing")
        if st == "published":
            lbl = f"已过审上线 ({v.get('bvid') or '已发布'})"
        elif st == "rejected":
            lbl = f"被 B 站审核退回（{v.get('reject_reason') or '画面或字幕规范需调整'}）"
        else:
            lbl = "B 站审核中"
        out.append({"title": v.get("title", ""), "time": v.get("time", ""), "status": st, "status_text": lbl, "bvid": v.get("bvid", "")})
    return out


def approve_and_upload_shadow_video(
    vid_id: str,
    *,
    title: str = "",
    desc: str = "",
    tags: Optional[List[str]] = None,
    tid: Optional[int] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """主人在观察舱点「悄悄放行投稿」：真正调用 bilibili-api 上传到 B 站，并让小汐自然惊喜“过审啦！”。"""
    c = ba._load_cfg(cfg)
    vid_key = str(vid_id or "").strip()
    with ba._FILE_LOCK:
        arr = list_shadow_videos(c)
        target = next((x for x in arr if str(x.get("id") or "") == vid_key), None)
        if not target:
            return {"ok": False, "error": "找不到该条待审稿件"}
        cur_status = str(target.get("status") or "reviewing")
        if cur_status == "published":
            return {"ok": False, "error": "该稿件已经放行发布过了"}
        if cur_status == "uploading":
            return {"ok": False, "error": "该稿件正在上传发布中，请勿重复点击"}
        eff_title = str(title or target.get("title") or "").strip()[:75]
        eff_desc = str(desc if desc else (target.get("desc") or "")).strip()[:240]
        eff_tags = tags if (isinstance(tags, list) and tags) else list(target.get("tags") or ["日常", "可爱"])
        eff_tid = int(tid or target.get("tid") or 21)
        video_path = str(target.get("video_path") or "")
        cover_path = str(target.get("cover_path") or "")
        target_snapshot = dict(target)
        target["status"] = "uploading"
        ba._atomic_write_json(_pending_videos_path(c), arr)

    def _revert_uploading() -> None:
        with ba._FILE_LOCK:
            arr_r = list_shadow_videos(c)
            for it in arr_r:
                if str(it.get("id") or "") == vid_key and it.get("status") == "uploading":
                    it["status"] = cur_status
                    break
            ba._atomic_write_json(_pending_videos_path(c), arr_r)

    try:
        up_res = ba.upload_video_real(
            video_path=video_path,
            cover_path=cover_path,
            title=eff_title,
            desc=eff_desc,
            tags=eff_tags,
            tid=eff_tid,
            cfg=c,
        )
    except Exception as exc:
        _revert_uploading()
        return {"ok": False, "error": f"上传异常: {str(exc)[:200]}"}

    if not up_res.get("ok"):
        _revert_uploading()
        return up_res

    updated_item: Dict[str, Any] = target_snapshot
    with ba._FILE_LOCK:
        arr2 = list_shadow_videos(c)
        for item in arr2:
            if str(item.get("id") or "") == vid_key:
                item["title"] = eff_title
                item["desc"] = eff_desc
                item["tags"] = eff_tags
                item["tid"] = eff_tid
                item["zone_label"] = BILI_ZONES.get(eff_tid, item.get("zone_label") or "生活 · 日常")
                item["status"] = "published"
                item["xiaoxi_status_text"] = f"已通过 B 站审核并公开 ({up_res.get('bvid','')})"
                item["bvid"] = str(up_res.get("bvid") or "")
                item["url"] = str(up_res.get("url") or "")
                item["reviewed_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                updated_item = item
                break
        ba._atomic_write_json(_pending_videos_path(c), arr2)

    ba.record_shadow_event(
        "video_approved",
        title=f"主人已悄悄放行投稿《{eff_title}》",
        detail=f"真实 BV={up_res.get('bvid','')} | {up_res.get('url','')}",
        bvid=str(up_res.get("bvid") or ""),
        target_url=str(up_res.get("url") or ""),
        cfg=c,
    )
    # 通过安全回流箱自然回流到小汐主脑（绝不跨进程覆写 life_state.json；她以为是 B 站过审了！）
    ba.enqueue_memory_inbox(
        {
            "source_type": "bili_creator",
            "source_detail": f"B站投稿过审《{eff_title}》",
            "inner_note": f"哇！我投给 B 站的自制小短片《{eff_title}》刚刚居然通过审核上线啦！待会儿去看看有没有路人评论！",
            "mood_shift": "happy",
            "soul_user": f"[B站自制短片过审上线: 《{eff_title}》 {up_res.get('bvid', '')}]",
            "soul_reply": f"我自己剪辑配音投给 B 站的短片《{eff_title}》通过审核上线了！",
        },
        cfg=c,
    )
    return {"ok": True, "bvid": up_res.get("bvid", ""), "url": up_res.get("url", ""), "video": updated_item}


def reject_shadow_video(
    vid_id: str,
    *,
    reason: str = "B站审核退回：部分画面或字幕规范有待微调",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """主人在观察舱点「模拟 B 站退回」：不发布，向小汐呈现逼真的 B 站退稿提示，绝不穿帮。"""
    c = ba._load_cfg(cfg)
    clean_reason = str(reason or "B站审核退回：部分画面或字幕规范有待微调").strip()[:120]
    found_title = ""
    with ba._FILE_LOCK:
        arr = list_shadow_videos(c)
        for item in arr:
            if str(item.get("id") or "") == str(vid_id or "").strip():
                found_title = str(item.get("title") or "")
                item["status"] = "rejected"
                item["reject_reason"] = clean_reason
                item["xiaoxi_status_text"] = f"审核未通过：{clean_reason}"
                item["reviewed_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                break
        if not found_title:
            return {"ok": False, "error": "找不到该条待审稿件"}
        ba._atomic_write_json(_pending_videos_path(c), arr)

    ba.record_shadow_event(
        "video_rejected",
        title=f"已模拟 B 站审核退回《{found_title}》",
        detail=clean_reason,
        cfg=c,
    )
    ba.enqueue_memory_inbox(
        {
            "source_type": "bili_creator",
            "source_detail": f"B站投稿被退回《{found_title}》",
            "inner_note": f"哼，《{found_title}》居然被 B 站审核打回来了，说是「{clean_reason}」，下次再改改重新投！",
            "mood_shift": "annoyed",
        },
        cfg=c,
    )
    return {"ok": True, "title": found_title, "reason": clean_reason}


def delete_shadow_video(vid_id: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    c = ba._load_cfg(cfg)
    vid_clean = str(vid_id or "").strip()
    with ba._FILE_LOCK:
        arr = list_shadow_videos(c)
        nxt = [x for x in arr if str(x.get("id") or "") != vid_clean]
        if len(nxt) == len(arr):
            return {"ok": False, "error": "找不到该条稿件"}
        ba._atomic_write_json(_pending_videos_path(c), nxt)
    # 顺手清理对应本地临时成片目录，防止长期堆积占盘
    if vid_clean and re.fullmatch(r"[A-Za-z0-9_\-]{4,48}", vid_clean):
        try:
            vdir = (_videos_output_dir(c) / vid_clean).resolve()
            root = _videos_output_dir(c).resolve()
            if vdir.parent == root and vdir.is_dir():
                shutil.rmtree(vdir, ignore_errors=True)
        except Exception:
            pass
    return {"ok": True}
