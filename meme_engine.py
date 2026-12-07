#!/usr/bin/env python3
"""
小汐表情包引擎 V2（语义选图 + 大肥鱼扩库 + 动画现场配字 GIF 渲染器）
----------------------------------------------------------------------
1. 统一图库（329+ 张纯大肥鱼动图）：
   - 保留原有 43 张小汐专属表情包（memes/index.json）
   - 接入 Loping151/dsh-nekowhale-stickers 全部 286 张纯「大肥鱼」人工标注 GIF（kiriyuki.com / 可以叫我云大人）
   - 支持单张启停、编辑描述/场景、发送热度统计
2. 后置语义选图（[MEME: 情绪或动作意图]）：
   - 利用本机 Ollama bge-m3（1024 维，~45ms）+ SQLite 向量索引（meme_vectors.sqlite）做毫秒级语义匹配
   - 结合情绪词加权与最近 6 张防连发冷却；Ollama 离线自动降级至中文双字/场景词匹配
3. 现场动画 GIF 二创配字（[MEME_TEXT: 模板 | 台词]）：
   - 纯 Python Pillow 完整实现 6 套大肥鱼官方动画模板：
     举牌(sign)、在想(think)、卷轴(scroll)、上联(couplet_top)、下联(couplet_bottom)、抱头像(hug)
   - 透视逐帧变形 + 角色前景蒙版遮罩，~80ms 现做一张带自定义文字/头像的大肥鱼动图！
"""

from __future__ import annotations

import hashlib
import html as _html
import io
import ipaddress
import json
import math
import os
import random
import re
import socket
import sqlite3
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageSequence

try:
    import numpy as _np  # type: ignore
except Exception:
    _np = None

HERE = Path(__file__).resolve().parent
DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")
HAKIMI_MEMES_DIR = Path.home() / ".xiaoxi-memory" / "memes_pack"
BUILTIN_INDEX_PATH = HAKIMI_MEMES_DIR / "index.json"
OLLAMA_URL_DEFAULT = "http://127.0.0.1:11434"
EMBED_MODEL = "bge-m3"

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_OLLAMA_DEAD_UNTIL = 0.0
_CATALOG_LOCK = threading.Lock()
_LOCK = threading.RLock()
_RECENT_BY_USER: "OrderedDict[str, List[str]]" = OrderedDict()
_GLOBAL_RECENT: List[str] = []
_MAX_MEME_FILE_BYTES = 10 * 1024 * 1024
_MAX_MEME_ANIM_FRAMES = 120


def _is_safe_public_http_url(url: str) -> bool:
    """校验远程表情包 URL：仅允许 http/https 且解析出的全部 IP 均为公网地址，防内网/回环 SSRF。"""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "localhost.localdomain"):
            return False
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr)
            if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return False
        return True
    except Exception:
        return False


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_safe_public_http_url(newurl):
            raise urllib.error.URLError("blocked non-public redirect url")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_PUBLIC_HTTP_OPENER = urllib.request.build_opener(_SafePublicRedirectHandler())

TEMPLATE_SPECS: List[Dict[str, Any]] = [
    {
        "key": "sign",
        "label": "举牌",
        "aliases": ["举牌", "牌子", "牌", "sign", "看板"],
        "input": "text",
        "defaultText": "老大快去睡觉",
        "maxLen": 32,
        "hint": "大肥鱼摇晃举牌写字（适合喊话、吐槽、催睡）",
    },
    {
        "key": "think",
        "label": "想",
        "aliases": ["想", "在想", "想着", "气泡", "脑补", "think"],
        "input": "text",
        "defaultText": "大白饭",
        "maxLen": 18,
        "hint": "大肥鱼头上冒气泡想着某样东西（适合犯馋、惦记、吐槽）",
    },
    {
        "key": "scroll",
        "label": "卷轴",
        "aliases": ["卷轴", "葱卷", "圣旨", "公告", "scroll"],
        "input": "text",
        "defaultText": "今天必须早睡",
        "maxLen": 36,
        "hint": "大肥鱼捧着展开的卷轴写字（适合下通牒、写长吐槽）",
    },
    {
        "key": "couplet_top",
        "label": "上联",
        "aliases": ["上联", "左联", "couplet_top", "条幅"],
        "input": "text",
        "defaultText": "大肥鱼干饭",
        "maxLen": 10,
        "hint": "大肥鱼举竖排春联/条幅（适合 4~8 字整活祝福或吐槽）",
    },
    {
        "key": "couplet_bottom",
        "label": "下联",
        "aliases": ["下联", "右联", "couplet_bottom"],
        "input": "text",
        "defaultText": "越吃越圆润",
        "maxLen": 10,
        "hint": "大肥鱼举竖排下联（适合接梗对对子）",
    },
    {
        "key": "hug",
        "label": "抱",
        "aliases": ["抱", "抱抱", "贴贴", "举高高", "hug"],
        "input": "image",
        "defaultText": "主人",
        "maxLen": 16,
        "hint": "大肥鱼怀里抱着主人的 QQ 头像贴贴动图",
    },
]

_ALIAS_TO_TPL: Dict[str, str] = {}
for _sp in TEMPLATE_SPECS:
    _ALIAS_TO_TPL[_sp["key"]] = _sp["key"]
    for _al in _sp["aliases"]:
        _ALIAS_TO_TPL[_al.lower()] = _sp["key"]


def _pack_dir(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return Path(memory_home or DEFAULT_MEMORY_HOME) / "memes_pack"


def _catalog_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return Path(memory_home or DEFAULT_MEMORY_HOME) / "memes_catalog.json"


def _vec_db_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return Path(memory_home or DEFAULT_MEMORY_HOME) / "meme_vectors.sqlite"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(payload, encoding="utf-8")
        last_err: Optional[Exception] = None
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.03 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


# ==============================================================================
# 1. 统一大肥鱼表情包目录构建与管理（原版 44 + nekowhale 286 动图 + 梗鲸 2000+ 梗图）
# ==============================================================================

_AG_LINK_RE = re.compile(r'<a\s+class="ar-thumblink"([^>]+)>', re.IGNORECASE)
_AG_ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')
_AG_PAGES_RE = re.compile(r"第\s*\d+\s*/\s*(\d+)\s*页")
_AG_CAPTION_RE = re.compile(r"[『「]([^』」]{1,40})[』」]")
_AG_EMOTION_KEYWORDS: List[Tuple[str, Tuple[str, ...]]] = [
    ("开心", ("开心", "眉开眼笑", "哈哈", "好耶", "元气", "大笑", "庆祝", "乐", "喜", "点赞", "夸赞", "认可")),
    ("委屈", ("委屈", "落泪", "哭", "瘪嘴", "难过", "崩溃", "可怜", "呜呜", "破防", "心碎")),
    ("生气", ("暴怒", "生气", "气鼓鼓", "骂", "滚", "炸毛", "怒", "打人", "揍", "刀")),
    ("无语", ("无语", "吐槽", "白眼", "疑惑", "不解", "问号", "汗", "懵", "离谱", "敷衍", "心虚", "瞎编")),
    ("害羞", ("害羞", "羞涩", "脸红", "紧张", "娇羞", "贴贴", "抱抱", "撒娇", "卖萌", "可爱")),
    ("犯困", ("困", "睡觉", "熬夜", "躺平", "摆烂", "摸鱼", "累", "加班", "下班", "死掉")),
    ("干饭", ("白饭", "吃", "饿", "馋", "饭", "奶茶", "烧烤", "干饭")),
    ("得意", ("得意", "傲娇", "叉腰", "自恋", "赢", "嘲讽", "坏笑", "吃瓜", "窥屏", "搞怪")),
]


def _infer_aigengtu_emotion(text: str) -> str:
    s = str(text or "")
    for emo, kws in _AG_EMOTION_KEYWORDS:
        if any(k in s for k in kws):
            return emo
    return "梗图"


def sync_aigengtu_index(
    memory_home: str = DEFAULT_MEMORY_HOME,
    *,
    delay_sec: float = 0.22,
    max_pages: int = 120,
) -> Dict[str, Any]:
    """礼貌抓取梗鲸(aigengtu.com/archive)公开 SSR 目录页，严格过滤 DeepSeek娘 + 梗图，仅存元数据不刷原图。"""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    collected: Dict[str, Dict[str, Any]] = {}
    total_pages = 1
    pages_fetched = 0
    errors: List[str] = []

    p = 1
    while p <= min(total_pages, max_pages):
        url = "https://aigengtu.com/archive" if p == 1 else f"https://aigengtu.com/archive?p={p}"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=18.0) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            errors.append(f"p={p}: {str(exc)[:80]}")
            if p == 1:
                return {"ok": False, "error": f"无法访问梗鲸档案馆: {exc}"}
            break

        pages_fetched += 1
        if p == 1:
            pm = _AG_PAGES_RE.search(body)
            if pm:
                total_pages = max(1, min(max_pages, int(pm.group(1))))

        for m in _AG_LINK_RE.finditer(body):
            attrs = {k: _html.unescape(v).strip() for k, v in _AG_ATTR_RE.findall(m.group(1))}
            cat = attrs.get("data-cat", "")
            kind = attrs.get("data-kind", "")
            stem = attrs.get("data-stem", "")
            orig = attrs.get("data-orig", "")
            if cat != "DeepSeek娘" or kind != "梗图" or not stem or not orig:
                continue
            alt = attrs.get("data-alt") or attrs.get("title") or f"大肥鱼梗图 #{stem}"
            cap_m = _AG_CAPTION_RE.search(alt)
            caption = cap_m.group(1).strip() if cap_m else ""
            collected[stem] = {
                "stem": stem,
                "cat": cat,
                "kind": kind,
                "orig": orig,
                "preview": attrs.get("data-preview") or orig,
                "href": attrs.get("href") or f"/zh/meme/{stem}",
                "alt": alt,
                "caption": caption,
            }

        p += 1
        if p <= min(total_pages, max_pages) and delay_sec > 0:
            time.sleep(delay_sec)

    items = list(collected.values())
    meta_doc = {
        "source": "aigengtu.com",
        "attribution": "蓝色大肥鱼档案馆 / 梗鲸 (https://aigengtu.com/archive)",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pages_fetched": pages_fetched,
        "total_pages": total_pages,
        "count": len(items),
        "items": items,
    }
    out_p = _pack_dir(memory_home) / "aigengtu_meta.json"
    _atomic_write_json(out_p, meta_doc)
    return {
        "ok": True,
        "pages_fetched": pages_fetched,
        "total_pages": total_pages,
        "count": len(items),
        "errors": errors[:5],
    }


def _norm_caption_key(s: str) -> str:
    return re.sub(r"[\s，。！？!?,、…~～「」『』\"'（）()]+", "", str(s or "")).lower()


def sync_unified_catalog(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    """合并原版 44 张 + nekowhale 286 张纯大肥鱼动图 + 梗鲸纯 DeepSeek娘梗图索引，保留启停/编辑/热度统计。"""
    with _CATALOG_LOCK:
        cat_path = _catalog_path(memory_home)
        existing_doc = _read_json(cat_path, {})
        old_by_id: Dict[str, Dict[str, Any]] = {}
        if isinstance(existing_doc, dict) and isinstance(existing_doc.get("memes"), list):
            for it in existing_doc["memes"]:
                if isinstance(it, dict) and it.get("id"):
                    old_by_id[str(it["id"])] = it

        merged: List[Dict[str, Any]] = []
        seen_ids = set()
        builtin_blob_parts: List[str] = []

        # A. 共享哈基米精选表情包库（兼容相对路径与远程 URL）
        builtin_doc = _read_json(BUILTIN_INDEX_PATH, {})
        for raw in (builtin_doc.get("memes") or []):
            if not isinstance(raw, dict):
                continue
            mid = str(raw.get("id") or "").strip()
            fpath = str(raw.get("file") or "").strip()
            if not mid or not fpath:
                continue
            is_remote = fpath.startswith(("http://", "https://"))
            if not is_remote:
                if not os.path.isabs(fpath):
                    fpath = str((HAKIMI_MEMES_DIR / fpath).resolve())
                if not os.path.isfile(fpath):
                    continue
            prev = old_by_id.get(mid) or {}
            scenarios = [str(x) for x in (prev.get("scenarios") or raw.get("scenarios") or []) if str(x).strip()]
            desc = str(prev.get("desc") or raw.get("desc") or "").strip()
            builtin_blob_parts.append(_norm_caption_key(desc + " " + " ".join(scenarios)))
            merged.append(
                {
                    "id": mid,
                    "file": fpath,
                    "filename": mid if is_remote else os.path.basename(fpath),
                    "source": "builtin",
                    "emotion": str(prev.get("emotion") or (scenarios[0] if scenarios else "日常")),
                    "desc": desc,
                    "use": str(prev.get("use") or desc),
                    "scenarios": scenarios,
                    "enabled": bool(prev.get("enabled", True)),
                    "sent_count": int(prev.get("sent_count") or 0),
                }
            )
            seen_ids.add(mid)
        dedup_skipped = 0

        # B. 保留用户手动收藏/入库的自定义条目（source == 'custom'）
        for oid, prev in old_by_id.items():
            if oid not in seen_ids and prev.get("source") == "custom" and os.path.isfile(str(prev.get("file") or "")):
                merged.append(prev)
                seen_ids.add(oid)

        doc = {
            "version": 4,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "attribution": "共享哈基米精选表情包库（已全面移除旧大肥鱼素材）",
            "dedup_skipped": dedup_skipped,
            "total": len(merged),
            "memes": merged,
        }
        _atomic_write_json(cat_path, doc)
        return doc


def materialize_meme_file(meme: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[str]:
    """确保表情包已落盘为 QQ 100% 兼容的本地文件：本地图直接返回，远程 WebP 按需下载并自动转 PNG/透明GIF 缓存。"""
    f_val = str(meme.get("file") or "").strip()
    if f_val and not f_val.startswith(("http://", "https://")) and os.path.isfile(f_val):
        return f_val
    remote_url = str(meme.get("remote_url") or f_val).strip()
    if not remote_url.startswith(("http://", "https://")):
        return None
    # 原版远程 QQ 表情直链（非 webp）直接透传
    if meme.get("source") == "builtin" and "qpic.cn" in remote_url.lower():
        return remote_url

    mid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(meme.get("id") or hashlib.sha1(remote_url.encode("utf-8")).hexdigest()[:12]))
    cache_dir = _pack_dir(memory_home) / "aigengtu_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    for ext in (".gif", ".png", ".jpg"):
        cp = cache_dir / f"{mid}{ext}"
        if cp.is_file() and cp.stat().st_size > 500:
            try:
                os.utime(cp, None)
            except Exception:
                pass
            return str(cp)

    if not _is_safe_public_http_url(remote_url):
        return None

    try:
        req = urllib.request.Request(
            remote_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://aigengtu.com/",
            },
        )
        with _PUBLIC_HTTP_OPENER.open(req, timeout=12.0) as resp:
            raw = resp.read(_MAX_MEME_FILE_BYTES + 1)
        if not raw or len(raw) < 200 or len(raw) > _MAX_MEME_FILE_BYTES:
            return None
        with Image.open(io.BytesIO(raw)) as im:
            n_frames = int(getattr(im, "n_frames", 1) or 1)
            if n_frames > 1:
                frames: List[Image.Image] = []
                delays: List[int] = []
                for idx, fr in enumerate(ImageSequence.Iterator(im)):
                    if idx >= _MAX_MEME_ANIM_FRAMES:
                        break
                    rgba = fr.convert("RGBA")
                    if max(rgba.size) > 480:
                        rgba.thumbnail((480, 480), Image.Resampling.LANCZOS)
                    frames.append(rgba)
                    delays.append(max(20, int(fr.info.get("duration") or 60)))
                if not frames:
                    return None
                dst = cache_dir / f"{mid}.gif"
                out_path = _save_animated_gif(frames, delays, dst)
            else:
                rgba = im.convert("RGBA")
                if max(rgba.size) > 800:
                    rgba.thumbnail((800, 800), Image.Resampling.LANCZOS)
                dst = cache_dir / f"{mid}.png"
                rgba.save(dst, format="PNG", optimize=True)
                out_path = str(dst)
        # 控制本地懒缓存上限（保留最近使用 400 张）
        try:
            files = sorted(cache_dir.glob("*.*"), key=lambda x: x.stat().st_mtime)
            for old in files[:-400]:
                old.unlink(missing_ok=True)
        except Exception:
            pass
        return out_path
    except Exception:
        return None


def load_catalog(memory_home: str = DEFAULT_MEMORY_HOME) -> List[Dict[str, Any]]:
    cat_path = _catalog_path(memory_home)
    if not cat_path.is_file():
        doc = sync_unified_catalog(memory_home)
        return list(doc.get("memes") or [])
    doc = _read_json(cat_path, {})
    arr = doc.get("memes") if isinstance(doc, dict) else None
    if not isinstance(arr, list) or not arr:
        doc = sync_unified_catalog(memory_home)
        return list(doc.get("memes") or [])
    return arr


def add_custom_meme(
    src_path: str,
    *,
    desc: str,
    emotion: str = "日常",
    use: str = "",
    scenarios: Optional[List[str]] = None,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """将新表情包安全入库到小汐专属自定义目录（~/.xiaoxi-memory/memes_pack/custom），绝不触碰兄弟目录。"""
    src = Path(str(src_path or "").strip())
    if not src.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}
    try:
        fsize = src.stat().st_size
    except OSError as exc:
        return {"ok": False, "error": f"无法读取文件信息: {exc}"}
    if fsize <= 0 or fsize > _MAX_MEME_FILE_BYTES:
        return {"ok": False, "error": "图片文件为空或超过 10MB 限制"}
    raw_bytes = src.read_bytes()
    if len(raw_bytes) > _MAX_MEME_FILE_BYTES:
        return {"ok": False, "error": "图片文件超过 10MB 限制"}
    try:
        with Image.open(io.BytesIO(raw_bytes)) as _verify_im:
            img_fmt = str(_verify_im.format or "").upper()
            _verify_im.verify()
    except Exception as exc:
        return {"ok": False, "error": f"非合法图片文件: {exc}"}
    md5_hex = hashlib.md5(raw_bytes).hexdigest()
    ext = src.suffix.lower()
    if ext not in (".gif", ".png", ".jpg", ".jpeg", ".webp"):
        ext = {
            "GIF": ".gif",
            "PNG": ".png",
            "WEBP": ".webp",
            "JPEG": ".jpg",
            "JPG": ".jpg",
        }.get(img_fmt, ".png")

    custom_dir = _pack_dir(memory_home) / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)
    mid = f"custom_{md5_hex[:12]}"
    dst = custom_dir / f"{mid}{ext}"
    if not dst.is_file():
        dst.write_bytes(raw_bytes)

    clean_desc = str(desc or "").strip()[:240] or "主人投喂的自定义表情包"
    clean_use = str(use or clean_desc).strip()[:200]
    clean_emotion = str(emotion or "日常").strip()[:32]
    clean_scenarios = [str(s).strip() for s in (scenarios or []) if str(s).strip()][:16]
    if not clean_scenarios:
        clean_scenarios = [clean_emotion]

    with _CATALOG_LOCK:
        cat_path = _catalog_path(memory_home)
        doc = _read_json(cat_path, None)
        if not isinstance(doc, dict) or not isinstance(doc.get("memes"), list):
            doc = sync_unified_catalog(memory_home)
        memes = doc["memes"]
        existing = next((m for m in memes if m.get("id") == mid), None)
        entry = {
            "id": mid,
            "file": str(dst.resolve()),
            "filename": dst.name,
            "source": "custom",
            "emotion": clean_emotion,
            "desc": clean_desc,
            "use": clean_use,
            "scenarios": clean_scenarios,
            "enabled": True,
            "sent_count": int((existing or {}).get("sent_count") or 0),
        }
        created = existing is None
        if existing is not None:
            existing.update(entry)
        else:
            memes.append(entry)
        doc["total"] = len(memes)
        doc["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _atomic_write_json(cat_path, doc)
    return {"ok": True, "created": created, "id": mid, "file": str(dst.resolve()), "entry": entry}


def update_meme_entry(
    meme_id: str,
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    enabled: Optional[bool] = None,
    desc: Optional[str] = None,
    use: Optional[str] = None,
    scenarios: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    with _CATALOG_LOCK:
        cat_path = _catalog_path(memory_home)
        doc = _read_json(cat_path, None)
        if not isinstance(doc, dict) or not isinstance(doc.get("memes"), list):
            doc = sync_unified_catalog(memory_home)
        target = None
        for m in doc["memes"]:
            if m.get("id") == meme_id:
                if enabled is not None:
                    m["enabled"] = bool(enabled)
                if desc is not None and str(desc).strip():
                    m["desc"] = str(desc).strip()[:240]
                if use is not None:
                    m["use"] = str(use).strip()[:200]
                if scenarios is not None:
                    m["scenarios"] = [str(s).strip() for s in scenarios if str(s).strip()][:16]
                target = m
                break
        if target:
            doc["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _atomic_write_json(cat_path, doc)
        return target


def increment_meme_sent(meme_id: str, memory_home: str = DEFAULT_MEMORY_HOME) -> None:
    try:
        with _CATALOG_LOCK:
            cat_path = _catalog_path(memory_home)
            doc = _read_json(cat_path, None)
            if not isinstance(doc, dict) or not isinstance(doc.get("memes"), list):
                return
            for m in doc["memes"]:
                if m.get("id") == meme_id:
                    m["sent_count"] = int(m.get("sent_count") or 0) + 1
                    _atomic_write_json(cat_path, doc)
                    return
    except Exception:
        pass


# ==============================================================================
# 2. 本机 Ollama bge-m3 表情包向量索引与毫秒级语义选图
# ==============================================================================

def _meme_embed_text(m: Dict[str, Any]) -> str:
    sc = " ".join(str(x) for x in (m.get("scenarios") or []))
    return f"{m.get('emotion') or ''} | {m.get('use') or ''} | {m.get('desc') or ''} | {sc}".strip()


def _text_hash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def _pack_vec(vec: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vec(blob: bytes) -> Tuple[float, ...]:
    return struct.unpack(f"<{len(blob) // 4}f", blob)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def _embed_bge_m3_batch(
    texts: List[str],
    *,
    ollama_url: str = OLLAMA_URL_DEFAULT,
    timeout: float = 35.0,
) -> Optional[List[List[float]]]:
    global _OLLAMA_DEAD_UNTIL
    if time.time() < _OLLAMA_DEAD_UNTIL:
        return None
    clean = [re.sub(r"\s+", " ", str(t or "")).strip()[:600] or " " for t in texts]
    if not clean:
        return []
    base = str(ollama_url or OLLAMA_URL_DEFAULT).rstrip("/")
    req = urllib.request.Request(
        f"{base}/api/embed",
        data=json.dumps({"model": EMBED_MODEL, "input": clean}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            embs = obj.get("embeddings")
            if isinstance(embs, list) and len(embs) == len(clean):
                out: List[List[float]] = []
                for vec in embs:
                    fl = [float(x) for x in vec]
                    n = math.sqrt(sum(x * x for x in fl))
                    out.append([x / n for x in fl] if n > 1e-9 else fl)
                return out
    except Exception:
        _OLLAMA_DEAD_UNTIL = time.time() + 15.0
    return None


def _ensure_vec_db(memory_home: str = DEFAULT_MEMORY_HOME) -> sqlite3.Connection:
    p = _vec_db_path(memory_home)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meme_vec (
            meme_id TEXT PRIMARY KEY,
            text_hash TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vec BLOB NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    return conn


def backfill_meme_vectors(
    memory_home: str = DEFAULT_MEMORY_HOME,
    *,
    ollama_url: str = OLLAMA_URL_DEFAULT,
) -> Dict[str, Any]:
    """为所有表情包批量建立 bge-m3 1024维本地向量索引（329张约需 10 秒）。"""
    global _OLLAMA_DEAD_UNTIL
    _OLLAMA_DEAD_UNTIL = 0.0
    memes = load_catalog(memory_home)
    conn = _ensure_vec_db(memory_home)
    try:
        existing = {r[0]: r[1] for r in conn.execute("SELECT meme_id, text_hash FROM meme_vec").fetchall()}
        todo = []
        for m in memes:
            mid = str(m.get("id") or "")
            txt = _meme_embed_text(m)
            th = _text_hash(txt)
            if existing.get(mid) != th:
                todo.append((mid, txt, th))
        embedded = 0
        now_ms = int(time.time() * 1000)
        for i in range(0, len(todo), 48):
            chunk = todo[i : i + 48]
            vecs = _embed_bge_m3_batch([c[1] for c in chunk], ollama_url=ollama_url, timeout=45.0 if i == 0 else 30.0)
            if not vecs:
                break
            for (mid, _txt, th), vec in zip(chunk, vecs):
                conn.execute(
                    "INSERT OR REPLACE INTO meme_vec (meme_id, text_hash, dim, vec, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (mid, th, len(vec), _pack_vec(vec), now_ms),
                )
                embedded += 1
            conn.commit()
        total_vec = conn.execute("SELECT COUNT(*) FROM meme_vec").fetchone()[0]
        with _LOCK:
            _VEC_CACHE["mtime"] = -1.0
        return {"ok": True, "total_memes": len(memes), "needed": len(todo), "embedded": embedded, "total_vectors": total_vec}
    finally:
        conn.close()


_VEC_CACHE: Dict[str, Any] = {"path": "", "mtime": -1.0, "vecs": {}, "ids": [], "matrix": None}


def _load_vec_cache(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    p = _vec_db_path(memory_home)
    if not p.is_file():
        return {"vecs": {}, "ids": [], "matrix": None}
    try:
        wal_p = Path(str(p) + "-wal")
        mt = max(p.stat().st_mtime, wal_p.stat().st_mtime if wal_p.is_file() else 0.0)
        p_str = str(p)
        with _LOCK:
            if _VEC_CACHE.get("path") == p_str and mt == _VEC_CACHE["mtime"] and _VEC_CACHE["vecs"]:
                return dict(_VEC_CACHE)
        conn = sqlite3.connect(f"file:{p_str.replace(os.sep, '/')}?mode=ro", uri=True, timeout=3.0)
        try:
            rows = conn.execute("SELECT meme_id, vec FROM meme_vec").fetchall()
        finally:
            conn.close()
        vecs: Dict[str, Any] = {}
        ids: List[str] = []
        mat = None
        if _np is not None and rows:
            arrs = []
            for r_id, blob in rows:
                if not blob:
                    continue
                v = _np.frombuffer(blob, dtype="<f4")
                if v.size == 1024:
                    ids.append(r_id)
                    arrs.append(v)
                    vecs[r_id] = v
            if arrs:
                mat = _np.vstack(arrs)
        else:
            for r_id, blob in rows:
                if blob:
                    ids.append(r_id)
                    vecs[r_id] = _unpack_vec(blob)
        with _LOCK:
            _VEC_CACHE["path"] = p_str
            _VEC_CACHE["mtime"] = mt
            _VEC_CACHE["vecs"] = vecs
            _VEC_CACHE["ids"] = ids
            _VEC_CACHE["matrix"] = mat
            return dict(_VEC_CACHE)
    except Exception:
        return {"vecs": {}, "ids": [], "matrix": None}


def _lexical_score(query: str, m: Dict[str, Any]) -> Tuple[float, bool]:
    """返回 (词法加分, 是否精准命中台词)。"""
    q = str(query or "").strip().lower()
    if not q:
        return 0.0, False
    score = 0.0
    caption_hit = False
    cap = str(m.get("caption") or "").strip().lower()
    if cap:
        q_norm = _norm_caption_key(q)
        c_norm = _norm_caption_key(cap)
        if len(q_norm) >= 2 and (q_norm in c_norm or (len(c_norm) >= 2 and c_norm in q_norm)):
            score += 0.24
            caption_hit = True
        else:
            q_cjk = re.findall(r"[\u4e00-\u9fff]", q_norm)
            if len(q_cjk) >= 2:
                bgs = {q_cjk[i] + q_cjk[i + 1] for i in range(len(q_cjk) - 1)}
                chits = sum(1 for bg in bgs if bg in c_norm)
                if chits >= 2 or (len(bgs) <= 2 and chits >= 1):
                    score += min(0.22, chits * 0.09)
                    caption_hit = True
    emo = str(m.get("emotion") or "").lower()
    if emo and emo in q:
        score += 0.16
    for sc in m.get("scenarios") or []:
        s = str(sc).lower()
        if s and (s in q or (len(s) >= 2 and q in s)):
            score += 0.14
    use_desc = (str(m.get("use") or "") + " " + str(m.get("desc") or "")).lower()
    cjk = re.findall(r"[\u4e00-\u9fff]", q)
    if len(cjk) >= 2:
        bigrams = {cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)}
        hits = sum(1 for bg in bigrams if bg in use_desc)
        score += min(0.26, hits * 0.07)
    elif len(cjk) == 1 and cjk[0] in use_desc:
        score += 0.07
    return min(0.45, score), caption_hit


def search_memes(
    query: str,
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    top_k: int = 8,
    recent_ids: Optional[Sequence[str]] = None,
    include_disabled: bool = False,
    source_filter: str = "all",
    ollama_url: str = OLLAMA_URL_DEFAULT,
) -> List[Dict[str, Any]]:
    """混合 bge-m3 向量语义（numpy <1ms）+ 台词命中 + 萌动图/梗图平衡加权 + 防连发冷却。"""
    memes = load_catalog(memory_home)
    if not memes:
        return []
    q = str(query or "").strip()
    recent_set = set(recent_ids or ())

    vcache = _load_vec_cache(memory_home)
    vec_map = vcache.get("vecs") or {}
    sim_by_id: Dict[str, float] = {}
    if q and vec_map:
        res = _embed_bge_m3_batch([q], ollama_url=ollama_url, timeout=3.5)
        if res and res[0]:
            q_vec = res[0]
            mat = vcache.get("matrix")
            ids = vcache.get("ids") or []
            if _np is not None and mat is not None and len(ids) == mat.shape[0]:
                q_arr = _np.asarray(q_vec, dtype="<f4")
                sims = mat @ q_arr
                sim_by_id = dict(zip(ids, sims.tolist()))
            else:
                for mid_k, v_k in vec_map.items():
                    sim_by_id[mid_k] = _dot(q_vec, v_k)

    scored: List[Tuple[float, Dict[str, Any]]] = []
    for m in memes:
        if not include_disabled and not m.get("enabled", True):
            continue
        src = str(m.get("source") or "builtin")
        if source_filter != "all" and src != source_filter:
            continue
        f_val = str(m.get("file") or "")
        if not f_val.startswith(("http://", "https://")) and not os.path.isfile(f_val):
            continue
        mid = str(m.get("id") or "")
        sim = float(sim_by_id.get(mid, 0.0))
        lex, cap_hit = _lexical_score(q, m)
        # 双层智能配比：主人亲自投喂的 custom 表情包最高优先；纯情绪意图适当偏好 Q 版萌动图，精准台词则让台词梗图胜出
        balance_bonus = 0.0
        if src == "custom":
            balance_bonus = 0.075
        elif src in ("builtin", "nekowhale") and not cap_hit:
            balance_bonus = 0.055
        elif src == "aigengtu" and cap_hit:
            balance_bonus = 0.04
        total = sim + lex + balance_bonus
        if mid in recent_set or os.path.basename(f_val).lower() in recent_set:
            total -= 0.16
        scored.append((total, {**m, "score": round(total, 4), "vecScore": round(sim, 4)}))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:top_k]]


# ==============================================================================
# 3. 动画大肥鱼 GIF 现场配字 / 抱头像渲染器（纯 Python Pillow，完整复刻 6 套模板）
# ==============================================================================

def _pick_font_path(style: str = "bold") -> str:
    fonts_dir = Path(r"C:\Windows\Fonts")
    if style == "kai":
        cands = ["simkai.ttf", "STKAITI.TTF", "STZHONGS.TTF", "SIMYOU.TTF", "msyhbd.ttc", "msyh.ttc"]
    else:
        cands = ["msyhbd.ttc", "simhei.ttf", "SIMYOU.TTF", "msyh.ttc"]
    for name in cands:
        p = fonts_dir / name
        if p.is_file():
            return str(p)
    return str(fonts_dir / "msyh.ttc")


def _solve_perspective_coeffs(dst_quad: List[Tuple[float, float]], src_rect: List[Tuple[float, float]]) -> Tuple[float, ...]:
    """解 8 元线性方程组，返回 Pillow Image.Transform.PERSPECTIVE 所需 (a,b,c,d,e,f,g,h)。"""
    A: List[List[float]] = []
    for (x, y), (u, v) in zip(dst_quad, src_rect):
        A.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y, u])
        A.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y, v])
    n = 8
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(A[r][c]))
        A[c], A[piv] = A[piv], A[c]
        d = A[c][c]
        if abs(d) < 1e-12:
            continue
        for k in range(c, n + 1):
            A[c][k] /= d
        for r in range(n):
            if r == c:
                continue
            f = A[r][c]
            if f:
                for k in range(c, n + 1):
                    A[r][k] -= f * A[c][k]
    return tuple(A[i][n] for i in range(n))


def _wrap_text_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> List[str]:
    lines: List[str] = []
    for para in text.split("\n"):
        para = para.strip()
        if not para:
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            bbox = draw.textbbox((0, 0), cand, font=font)
            if (bbox[2] - bbox[0]) <= max_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
    return lines or [text[:12]]


def _render_text_block_img(
    w: int,
    h: int,
    text: str,
    *,
    color: Tuple[int, int, int, int] = (24, 22, 26, 255),
    font_style: str = "bold",
    max_px: int = 76,
    min_px: int = 12,
    stroke_ratio: float = 0.0,
    pad_x_ratio: float = 0.06,
    pad_y_ratio: float = 0.06,
) -> Image.Image:
    """把文字自适应字号居中排进 (w, h) 透明图层。"""
    img = Image.new("RGBA", (max(4, w), max(4, h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    fpath = _pick_font_path(font_style)
    pad_x = max(4, int(w * pad_x_ratio))
    pad_y = max(4, int(h * pad_y_ratio))
    avail_w = max(8, w - pad_x * 2)
    avail_h = max(8, h - pad_y * 2)

    best_font = ImageFont.truetype(fpath, min_px)
    best_lines = [text]
    best_lh = min_px + 4

    for sz in range(min(max_px, max(min_px, avail_h)), min_px - 1, -2):
        font = ImageFont.truetype(fpath, sz)
        lines = _wrap_text_lines(draw, text, font, avail_w)
        lh = int(sz * 1.18)
        total_h = lh * len(lines)
        max_lw = max((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) for ln in lines)
        if total_h <= avail_h and max_lw <= avail_w:
            best_font = font
            best_lines = lines
            best_lh = lh
            break

    total_h = best_lh * len(best_lines)
    y = (h - total_h) // 2
    sw = max(0, int(round(best_font.size * stroke_ratio))) if stroke_ratio > 0 else 0
    for ln in best_lines:
        bb = draw.textbbox((0, 0), ln, font=best_font)
        lw = bb[2] - bb[0]
        x = (w - lw) // 2 - bb[0]
        draw.text((x, y - bb[1] // 2), ln, font=best_font, fill=color, stroke_width=sw, stroke_fill=color)
        y += best_lh
    return img


def _render_vertical_strip_img(
    w: int,
    h: int,
    text: str,
    *,
    color: Tuple[int, int, int, int] = (28, 22, 22, 255),
) -> Image.Image:
    """竖排春联文字条（用于上联/下联模板）。"""
    img = Image.new("RGBA", (max(4, w), max(4, h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    chars = [c for c in re.sub(r"\s+", "", text) if c][:12] or ["好"]
    fpath = _pick_font_path("kai")
    pad_y = max(4, int(h * 0.08))
    avail_h = max(8, h - pad_y * 2)
    cell_h = avail_h / len(chars)
    sz = max(10, min(int(w * 0.78), int(cell_h * 0.86)))
    font = ImageFont.truetype(fpath, sz)
    start_y = (h - cell_h * len(chars)) / 2
    for idx, ch in enumerate(chars):
        bb = draw.textbbox((0, 0), ch, font=font)
        cw = bb[2] - bb[0]
        ch_h = bb[3] - bb[1]
        cx = (w - cw) / 2 - bb[0]
        cy = start_y + idx * cell_h + (cell_h - ch_h) / 2 - bb[1]
        draw.text((cx, cy), ch, font=font, fill=color, stroke_width=1, stroke_fill=color)
    return img


def _decode_gif_frames(gif_path: Path) -> Tuple[List[Image.Image], List[int]]:
    frames: List[Image.Image] = []
    delays: List[int] = []
    with Image.open(gif_path) as im:
        for fr in ImageSequence.Iterator(im):
            frames.append(fr.convert("RGBA"))
            delays.append(max(20, int(fr.info.get("duration") or 60)))
    return frames, delays


def _load_mask_sheet(mask_path: Path, w: int, h: int, n_frames: int) -> List[Image.Image]:
    if not mask_path.is_file():
        return []
    with Image.open(mask_path) as sheet:
        g = sheet.convert("L")
        out: List[Image.Image] = []
        for i in range(n_frames):
            y0 = i * h
            if y0 + h <= g.height:
                out.append(g.crop((0, y0, w, y0 + h)))
        return out


def _save_animated_gif(frames: List[Image.Image], delays: List[int], dst_path: Path) -> str:
    """保留透明背景的高质量动态 GIF 编码（预扫描全帧透明度，统一保留索引 255 透明色）。"""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    has_trans = any(fr.getchannel("A").getextrema()[0] < 128 for fr in frames)
    pal_frames: List[Image.Image] = []
    for fr in frames:
        alpha = fr.getchannel("A")
        bg = Image.new("RGBA", fr.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(bg, fr).convert("RGB")
        q = rgb.quantize(colors=255 if has_trans else 256, method=Image.Quantize.MEDIANCUT)
        if has_trans:
            trans_mask = alpha.point(lambda a: 255 if a < 128 else 0, mode="L")
            q.paste(255, mask=trans_mask)
        pal_frames.append(q)
    save_kw: Dict[str, Any] = {
        "format": "GIF",
        "save_all": True,
        "append_images": pal_frames[1:],
        "duration": delays,
        "loop": 0,
        "disposal": 2,
        "optimize": True,
    }
    if has_trans:
        save_kw["transparency"] = 255
    pal_frames[0].save(dst_path, **save_kw)
    return str(dst_path)


def _fetch_qq_avatar_image(uin: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Image.Image]:
    clean_uin = re.sub(r"\D+", "", str(uin or "")) or "100000001"
    cache_p = _pack_dir(memory_home) / "avatars" / f"qq_{clean_uin}.jpg"
    cache_p.parent.mkdir(parents=True, exist_ok=True)
    if not cache_p.is_file() or (time.time() - cache_p.stat().st_mtime) > 7 * 86400:
        try:
            url = f"https://q1.qlogo.cn/g?b=qq&nk={clean_uin}&s=640"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                b = resp.read()
            if len(b) > 500:
                cache_p.write_bytes(b)
        except Exception:
            pass
    if cache_p.is_file():
        try:
            return Image.open(cache_p).convert("RGBA")
        except Exception:
            pass
    # 兜底用小汐自己的可爱头像
    for fallback in (HAKIMI_MEMES_DIR / "04.gif", HERE / "memes" / "04.gif"):
        if fallback.is_file():
            return Image.open(fallback).convert("RGBA")
    return None


def _circular_avatar(im: Image.Image, dia: int) -> Image.Image:
    s = min(im.width, im.height)
    left = (im.width - s) // 2
    top = (im.height - s) // 2
    sq = im.crop((left, top, left + s, top + s)).resize((dia, dia), Image.Resampling.LANCZOS)
    mask = Image.new("L", (dia, dia), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, dia - 1, dia - 1), fill=255)
    out = Image.new("RGBA", (dia, dia), (0, 0, 0, 0))
    out.paste(sq, (0, 0), mask)
    return out


def render_animated_template(
    tpl_name: str,
    text: str = "",
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    avatar_uin: str = "100000001",
    avatar_path: str = "",
) -> Dict[str, Any]:
    """现场渲染 6 套大肥鱼官方动画 GIF 模板（支持缓存命中 0ms）。"""
    tpl_key = _ALIAS_TO_TPL.get(str(tpl_name or "").strip().lower(), "sign")
    tdir = _pack_dir(memory_home) / "templates"
    meta_path = tdir / f"{tpl_key}.json"
    if not meta_path.is_file():
        return {"ok": False, "error": f"模板素材缺失: {tpl_key}"}

    meta = _read_json(meta_path, {})
    spec = next((s for s in TEMPLATE_SPECS if s["key"] == tpl_key), TEMPLATE_SPECS[0])
    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean_text:
        clean_text = str(spec["defaultText"])
    if spec["maxLen"] > 0:
        clean_text = clean_text[: spec["maxLen"]]

    # 哈希缓存：同一模板 + 同文案直接复用（v2: 透明底 + 防裁切安全盒）
    cache_key = f"v2|{tpl_key}|{clean_text}|{avatar_uin if tpl_key == 'hug' else ''}|{avatar_path if tpl_key == 'hug' else ''}"
    digest = hashlib.sha1(cache_key.encode("utf-8")).hexdigest()[:14]
    out_path = _pack_dir(memory_home) / "renders" / f"{tpl_key}_{digest}.gif"
    if out_path.is_file() and out_path.stat().st_size > 1000:
        return {"ok": True, "template": tpl_key, "label": spec["label"], "text": clean_text, "path": str(out_path), "cached": True}

    t0 = time.monotonic()
    base_gif_path = tdir / f"{tpl_key}.gif"
    base_frames, base_delays = _decode_gif_frames(base_gif_path)
    if not base_frames:
        return {"ok": False, "error": f"无法解码底图: {base_gif_path}"}
    w, h = base_frames[0].size
    delays = [max(20, int(d)) for d in (meta.get("durations") or base_delays)]
    if len(delays) < len(base_frames):
        delays = (delays + [60] * len(base_frames))[: len(base_frames)]

    out_frames: List[Image.Image] = []
    meta_frames = meta.get("frames") or []

    if tpl_key == "sign":
        sw, sh = int(meta.get("W") or 180), int(meta.get("H") or 120)
        flat = _render_text_block_img(sw, sh, clean_text, color=(38, 34, 40, 255), font_style="kai", max_px=82, stroke_ratio=0.02)
        src_rect = [(0.0, 0.0), (float(sw), 0.0), (float(sw), float(sh)), (0.0, float(sh))]
        for i, fr in enumerate(base_frames):
            fm = meta_frames[min(i, len(meta_frames) - 1)]
            quad = [(float(p[0]), float(p[1])) for p in fm["quad"]]  # TL, TR, BR, BL
            coeffs = _solve_perspective_coeffs(quad, src_rect)
            warped = flat.transform((w, h), Image.Transform.PERSPECTIVE, coeffs, resample=Image.Resampling.BICUBIC)
            out_frames.append(Image.alpha_composite(fr, warped))

    elif tpl_key in ("couplet_top", "couplet_bottom"):
        sw, sl = int(meta.get("W") or 60), int(meta.get("L") or 200)
        strip = _render_vertical_strip_img(sw, sl, clean_text, color=(28, 22, 22, 255))
        src_rect = [(0.0, 0.0), (float(sw), 0.0), (float(sw), float(sl)), (0.0, float(sl))]
        for i, fr in enumerate(base_frames):
            fm = meta_frames[min(i, len(meta_frames) - 1)]
            q = fm["quad"]  # TL, BL, BR, TR -> reorder to TL, TR, BR, BL
            quad = [
                (float(q[0][0]), float(q[0][1])),
                (float(q[3][0]), float(q[3][1])),
                (float(q[2][0]), float(q[2][1])),
                (float(q[1][0]), float(q[1][1])),
            ]
            coeffs = _solve_perspective_coeffs(quad, src_rect)
            warped = strip.transform((w, h), Image.Transform.PERSPECTIVE, coeffs, resample=Image.Resampling.BICUBIC)
            out_frames.append(Image.alpha_composite(fr, warped))

    elif tpl_key == "think":
        x0, y0, x1, y1 = [int(v) for v in meta["box"]]
        # 气泡左侧贴近大肥鱼蕾丝头饰，留足边距防止左边缘被蒙版切字
        flat = _render_text_block_img(
            x1 - x0 + 1,
            y1 - y0 + 1,
            clean_text,
            color=(22, 22, 26, 255),
            font_style="bold",
            max_px=56,
            pad_x_ratio=0.14,
            pad_y_ratio=0.14,
        )
        masks = _load_mask_sheet(tdir / "think-mask.png", w, h, len(meta_frames))
        for i, fr in enumerate(base_frames):
            dy = int(meta_frames[min(i, len(meta_frames) - 1)].get("dy") or 0)
            layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            layer.paste(flat, (x0, y0 + dy), flat)
            if masks:
                m = masks[min(i, len(masks) - 1)]
                r, g, b, a = layer.split()
                a = ImageChops.multiply(a, m)
                layer = Image.merge("RGBA", (r, g, b, a))
            out_frames.append(Image.alpha_composite(fr, layer))

    elif tpl_key == "scroll":
        # 优先采用 shortBox（避开左侧女仆头饰蒙版，保证任意长度文字都不被遮挡裁切）
        box = meta.get("shortBox") or meta.get("wideBox") or [172, 75, 277, 234]
        x0, y0, x1, y1 = [int(v) for v in box]
        flat = _render_text_block_img(
            x1 - x0 + 1,
            y1 - y0 + 1,
            clean_text,
            color=(22, 22, 26, 255),
            font_style="bold",
            max_px=64,
            min_px=13,
            pad_x_ratio=0.06,
            pad_y_ratio=0.07,
        )
        masks = _load_mask_sheet(tdir / "scroll-mask.png", w, h, len(meta_frames))
        for i, fr in enumerate(base_frames):
            fm = meta_frames[min(i, len(meta_frames) - 1)]
            if fm.get("mask") and masks:
                dy = int(fm.get("dy") or 0)
                layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                layer.paste(flat, (x0, y0 + dy), flat)
                m = masks[min(i, len(masks) - 1)]
                r, g, b, a = layer.split()
                a = ImageChops.multiply(a, m)
                layer = Image.merge("RGBA", (r, g, b, a))
                out_frames.append(Image.alpha_composite(fr, layer))
            else:
                out_frames.append(fr)

    elif tpl_key == "hug":
        dia = int(meta.get("dia") or 120)
        paw_frames, _ = _decode_gif_frames(tdir / "hug-paw.gif")
        av_im = None
        if avatar_path and os.path.isfile(avatar_path):
            try:
                av_im = Image.open(avatar_path).convert("RGBA")
            except Exception:
                av_im = None
        if av_im is None:
            uin_match = re.search(r"\d{5,12}", clean_text)
            target_uin = uin_match.group(0) if uin_match else avatar_uin
            av_im = _fetch_qq_avatar_image(target_uin, memory_home)
        if av_im is None:
            return {"ok": False, "error": "未能获取抱抱头像"}
        circ = _circular_avatar(av_im, dia)
        for i, fr in enumerate(base_frames):
            fm = meta_frames[min(i, len(meta_frames) - 1)]
            cx, cy = int(round(fm["cx"])), int(round(fm["cy"]))
            comp = fr.copy()
            av_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            av_layer.paste(circ, (cx - dia // 2, cy - dia // 2), circ)
            comp = Image.alpha_composite(comp, av_layer)
            if paw_frames:
                comp = Image.alpha_composite(comp, paw_frames[min(i, len(paw_frames) - 1)])
            out_frames.append(comp)

    saved = _save_animated_gif(out_frames, delays, out_path)
    # 清理过旧渲染缓存，保留最近 80 张
    try:
        renders = sorted((_pack_dir(memory_home) / "renders").glob("*.gif"), key=lambda x: x.stat().st_mtime)
        for old in renders[:-80]:
            old.unlink(missing_ok=True)
    except Exception:
        pass
    return {
        "ok": True,
        "template": tpl_key,
        "label": spec["label"],
        "text": clean_text,
        "path": saved,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        "cached": False,
    }


# ==============================================================================
# 4. 极简 Prompt 节奏指令 + 回复标签解析（[MEME: ...] 与 [MEME_TEXT: ...]）
# ==============================================================================

_MEME_INTENT_RE = re.compile(r"\[MEME[:：]\s*([^\]\n]{1,60})\]", re.IGNORECASE)
_MEME_TEXT_RE = re.compile(r"\[MEME_TEXT[:：]\s*([^\]\n]{2,80})\]", re.IGNORECASE)


def build_meme_prompt_hint(
    *,
    rounds_without_meme: int = 1,
    tier: str = "casual",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> str:
    """极简表情包节律提示：XIAOXI_SOUL.md 已有用法说明，仅在连着 2+ 轮纯文字时轻提醒 1 行，平时 0 注入。"""
    if tier == "task" or rounds_without_meme < 2:
        return ""
    return "[表情包：已连着几轮纯文字，这轮气氛对味可另起一行附 1 张 `[MEME: 贴合当下的鲜活画面]`]"


def resolve_meme_tags(
    reply_text: str,
    *,
    user_key: str = "default",
    memory_home: str = DEFAULT_MEMORY_HOME,
    master_uin: str = "100000001",
    ollama_url: str = OLLAMA_URL_DEFAULT,
) -> Tuple[str, List[Dict[str, Any]]]:
    """把模型输出的 [MEME: ...] 替换为真实的 [IMAGE: 路径]，最多生效 1 张防刷屏；已下线的旧 [MEME_TEXT: ...] 标签直接静默剥离。"""
    if not reply_text:
        return reply_text, []
    resolved: List[Dict[str, Any]] = []
    used_one = False

    def _replace_text_tpl(_m: re.Match) -> str:
        return ""

    def _replace_intent(m: re.Match) -> str:
        nonlocal used_one
        if used_one:
            return ""
        intent = m.group(1).strip()
        if not intent:
            return ""
        with _LOCK:
            recent = list(_RECENT_BY_USER.get(user_key) or [])[-6:] + list(_GLOBAL_RECENT[-4:])
        hits = search_memes(intent, memory_home=memory_home, top_k=5, recent_ids=recent, ollama_url=ollama_url)
        if not hits:
            return ""
        min_score = 0.46
        if float(hits[0].get("score") or 0.0) < min_score:
            return ""
        candidates = [c for c in hits if float(c.get("score") or 0.0) >= min_score]
        if not candidates:
            return ""
        # 若前 2 名语义分非常接近，做轻微随机增加鲜活感
        if len(candidates) >= 2 and (candidates[0]["score"] - candidates[1]["score"]) <= 0.03:
            if random.random() < 0.45:
                candidates[0], candidates[1] = candidates[1], candidates[0]
        pick = None
        local_target = None
        for cand in candidates:
            mat = materialize_meme_file(cand, memory_home=memory_home)
            if mat:
                pick = cand
                local_target = mat
                break
        if not pick or not local_target:
            return ""
        used_one = True
        mid = str(pick.get("id") or "")
        with _LOCK:
            arr = _RECENT_BY_USER.setdefault(user_key, [])
            arr.append(mid)
            if len(arr) > 12:
                del arr[:-12]
            _RECENT_BY_USER.move_to_end(user_key)
            while len(_RECENT_BY_USER) > 120:
                _RECENT_BY_USER.popitem(last=False)
            _GLOBAL_RECENT.append(mid)
            if len(_GLOBAL_RECENT) > 12:
                del _GLOBAL_RECENT[:-12]
        increment_meme_sent(mid, memory_home)
        resolved.append(
            {
                "kind": "semantic",
                "source": pick.get("source"),
                "intent": intent,
                "id": mid,
                "score": pick.get("score"),
                "path": local_target,
            }
        )
        return f"[IMAGE: {local_target}]"

    out = _MEME_TEXT_RE.sub(_replace_text_tpl, reply_text)
    out = _MEME_INTENT_RE.sub(_replace_intent, out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, resolved


_SAVE_MEME_RE = re.compile(r"[\[【]\s*SAVE_MEME\s*[:：]\s*([^\]】]+?)\s*[\]】]", re.IGNORECASE)


def resolve_save_meme_tags(
    reply_text: str,
    candidate_paths: Sequence[str],
    *,
    allow_exec: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
    ollama_url: str = OLLAMA_URL_DEFAULT,
) -> Tuple[str, List[Dict[str, Any]]]:
    """解析回复中的 [SAVE_MEME: 情绪 | 画面简述 | 场景词1, 场景词2] 标签，自动把刚收到的图存入专属自定义库并建向量索引。"""
    if not reply_text or ("SAVE_MEME" not in reply_text.upper()):
        return reply_text, []

    matches = list(_SAVE_MEME_RE.finditer(reply_text))
    cleaned = _SAVE_MEME_RE.sub("", reply_text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not allow_exec or not matches:
        return cleaned, []

    valid_candidates: List[str] = []
    valid_cand_resolved: set[Path] = set()
    for p in candidate_paths or ():
        sp = str(p or "").strip()
        if sp and os.path.isfile(sp) and sp not in valid_candidates:
            try:
                rp = Path(sp).resolve()
                if rp.stat().st_size <= _MAX_MEME_FILE_BYTES:
                    valid_candidates.append(str(rp))
                    valid_cand_resolved.add(rp)
            except OSError:
                continue

    mh_path = Path(memory_home or DEFAULT_MEMORY_HOME).resolve()
    safe_media_roots: List[Path] = [
        (HERE / "tmp_imgs").resolve(),
        (mh_path / "tmp_imgs").resolve(),
        (mh_path / "memes_pack").resolve(),
        (mh_path / "gallery").resolve(),
        (mh_path / "media").resolve(),
    ]

    def _is_allowed_explicit_path(raw_path: str) -> Optional[str]:
        cand_s = raw_path.removeprefix("file:///").replace("/", os.sep).strip()
        if not cand_s:
            return None
        try:
            rp = Path(cand_s).resolve()
        except OSError:
            return None
        if not rp.is_file():
            return None
        if "snowluma-antigravity-qq" in str(rp).lower():
            return None
        try:
            if rp.stat().st_size <= 0 or rp.stat().st_size > _MAX_MEME_FILE_BYTES:
                return None
        except OSError:
            return None
        if rp in valid_cand_resolved:
            return str(rp)
        for root in safe_media_roots:
            try:
                if rp.is_relative_to(root):
                    return str(rp)
            except Exception:
                continue
        return None

    parsed_tags: List[Dict[str, Any]] = []
    for m in matches:
        body = m.group(1).strip()
        parts = [x.strip() for x in re.split(r"[|｜]", body) if x.strip()]
        if not parts:
            continue
        explicit_path = ""
        if len(parts) >= 2 and (parts[0].lower().startswith("file:///") or os.path.isabs(parts[0]) or os.path.isfile(parts[0])):
            allowed_p = _is_allowed_explicit_path(parts[0])
            if allowed_p:
                explicit_path = allowed_p
            parts = parts[1:]
        if len(parts) == 1:
            emotion, desc, sc_raw = "日常", parts[0], ""
        elif len(parts) == 2:
            emotion, desc, sc_raw = parts[0][:24], parts[1], ""
        else:
            emotion, desc, sc_raw = parts[0][:24], parts[1], " ".join(parts[2:])
        scenarios = [
            s.strip()
            for s in re.split(r"[,，、/;\s]+", sc_raw)
            if s.strip()
        ][:12]
        if emotion and emotion not in scenarios:
            scenarios.insert(0, emotion)
        parsed_tags.append(
            {
                "explicit_path": explicit_path,
                "emotion": emotion or "日常",
                "desc": desc or "主人投喂的自定义表情包",
                "scenarios": scenarios,
            }
        )

    saved: List[Dict[str, Any]] = []
    used_paths = set()
    for idx, tag in enumerate(parsed_tags):
        targets: List[str] = []
        if tag["explicit_path"]:
            targets = [tag["explicit_path"]]
        elif len(parsed_tags) == 1 and valid_candidates:
            targets = list(valid_candidates)
        elif idx < len(valid_candidates):
            targets = [valid_candidates[idx]]
        elif valid_candidates:
            rem = [p for p in valid_candidates if p not in used_paths]
            targets = [rem[0]] if rem else [valid_candidates[-1]]
        for tp in targets:
            if tp in used_paths:
                continue
            res = add_custom_meme(
                tp,
                desc=tag["desc"],
                emotion=tag["emotion"],
                use="、".join(tag["scenarios"][:3]) or tag["desc"],
                scenarios=tag["scenarios"],
                memory_home=memory_home,
            )
            if res.get("ok"):
                used_paths.add(tp)
                saved.append(res)

    if saved:
        def _bg_backfill() -> None:
            try:
                backfill_meme_vectors(memory_home=memory_home, ollama_url=ollama_url)
            except Exception:
                pass
        threading.Thread(target=_bg_backfill, daemon=True, name="meme-vec-backfill").start()
    return cleaned, saved


def get_meme_stats(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    memes = load_catalog(memory_home)
    vcache = _load_vec_cache(memory_home)
    cache_dir = _pack_dir(memory_home) / "aigengtu_cache"
    cached_ag = len(list(cache_dir.glob("*.*"))) if cache_dir.is_dir() else 0
    return {
        "total": len(memes),
        "enabled": sum(1 for m in memes if m.get("enabled", True)),
        "disabled": sum(1 for m in memes if not m.get("enabled", True)),
        "builtin": sum(1 for m in memes if m.get("source") == "builtin"),
        "nekowhale": sum(1 for m in memes if m.get("source") == "nekowhale"),
        "aigengtu": sum(1 for m in memes if m.get("source") == "aigengtu"),
        "cachedAigengtu": cached_ag,
        "custom": sum(1 for m in memes if m.get("source") == "custom"),
        "vectors": len(vcache.get("vecs") or {}),
        "templates": len(TEMPLATE_SPECS),
    }
