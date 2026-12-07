#!/usr/bin/env python3
"""小汐独立生图工作室引擎（多参考图角色/服饰/场景锁脸自拍 + 三视图工坊 + 桌宠穿搭与时间光线联动）
------------------------------------------------------------------------------------------------
数据目录完全物理隔离于 ~/.xiaoxi-memory/image_studio/，绝不读写 DSH 目录。

核心特性：
1. 四类结构化资产库（characters / outfits / scenes / props）+ 五维预设矩阵（情境/神态/动作/镜头/光线）
2. 角色比例与画风解耦（大肥鱼Q版 -> 二头身赛璐璐；大肥鱼 -> 七头半身二次元），杜绝提示词自相矛盾
3. 实时联动小汐当前桌宠穿搭（pet_sense.json）、北京时间昼夜光线、本地天气与 2 小时内视觉连续性（Pawtrait 模式）
4. Clawra 双模式自拍路由（手机直拍 vs 全身对镜 OOTD 自拍）+ DSH 多参考图顺序编号防拼贴协议
5. 支持 OpenAI-Images 多图编辑接口（/v1/images/edits multipart）与 Gemini Image API 备用通道
6. 一键生成纯白底角色三视图 & 无脸素体服装三视图并自动入库
7. 可选轻量 VLM 自审门（默认关闭，面板可随时开关），翻车（拼贴/崩脸）自动重拍 1 次
8. 全链路归档至 image_studio/history.jsonl + media_library 统一作品库，供私聊/空间/B站动态/观察舱共用
"""
from __future__ import annotations

import argparse
import base64
import datetime
import errno
import hashlib
import io
import ipaddress
import json
import logging
import math
import mimetypes
import os
import random
import re
import shutil
import socket
import ssl
import string
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageOps

from usage_telemetry import DEFAULT_MEMORY_HOME

log = logging.getLogger("xiaoxi-image-studio")

HERE = Path(__file__).resolve().parent
BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))

CATEGORIES: Tuple[str, ...] = ("characters", "outfits", "hairs", "shoes", "poses", "scenes", "props")
SHEET_CATEGORIES: Tuple[str, ...] = ("characters", "outfits", "hairs", "shoes", "poses")
ANALYZABLE_CATEGORIES: Tuple[str, ...] = ("outfits", "hairs", "shoes", "poses")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
THUMB_MAX_EDGE = 460
THUMB_QUALITY = 82

CATEGORY_LABELS: Dict[str, str] = {
    "characters": "角色",
    "outfits": "服饰",
    "hairs": "发型",
    "shoes": "鞋履",
    "poses": "姿势",
    "scenes": "场景",
    "props": "道具",
}

ASSET_FIELD_DEFS: Dict[str, List[Dict[str, Any]]] = {
    "outfits": [
        {"key": "silhouette", "label": "廓形", "multi": False},
        {"key": "pieces", "label": "单品", "multi": True},
        {"key": "layers", "label": "层次", "multi": True},
        {"key": "fabrics", "label": "面料", "multi": True},
        {"key": "details", "label": "细节", "multi": True},
        {"key": "palette", "label": "配色", "multi": True},
    ],
    "hairs": [
        {"key": "length", "label": "长度", "multi": False},
        {"key": "bangs", "label": "刘海", "multi": False},
        {"key": "texture", "label": "质感", "multi": False},
        {"key": "color", "label": "发色", "multi": False},
        {"key": "styling", "label": "造型", "multi": False},
    ],
    "shoes": [
        {"key": "style", "label": "鞋型", "multi": False},
        {"key": "toe", "label": "鞋头", "multi": False},
        {"key": "heel", "label": "鞋跟", "multi": False},
        {"key": "material", "label": "材质", "multi": False},
        {"key": "color", "label": "颜色", "multi": False},
        {"key": "details", "label": "细节", "multi": True},
    ],
    "poses": [
        {"key": "pose", "label": "姿势", "multi": False},
        {"key": "camera", "label": "机位", "multi": False},
        {"key": "framing", "label": "构图", "multi": False},
        {"key": "mood", "label": "情绪", "multi": False},
    ],
}

CANONICAL_SHEET_FILENAMES: Dict[str, str] = {
    "characters": "三视图.png",
    "outfits": "隐形人台图.png",
    "hairs": "发型素材图.png",
    "shoes": "鞋履素材图.png",
    "poses": "姿势人偶图.png",
}

SHEET_NAME_TOKENS: Tuple[str, ...] = ("三视图", "sheet", "隐形人台", "素材图", "人偶图", "展示图")
_ANTI_CLUTTER_CHECK = (
    "最终检查：绝对不要出现工牌、挂绳、工作牌、平板、书本、手机、水杯、包包或任何手持杂物；"
    "即使参考图或文字资料里提到，也绝不要画出来。"
)

SELFIE_TAG_RE = re.compile(r"\[SELFIE[:：]\s*([^\]]+)\]", re.IGNORECASE)
SAVE_OUTFIT_TAG_RE = re.compile(r"\[SAVE_OUTFIT[:：]\s*([^\]]+)\]", re.IGNORECASE)

ASPECT_TO_SIZE: Dict[str, str] = {
    "1:1": "1024x1024",
    "3:4": "1024x1536",
    "2:3": "1024x1536",
    "4:5": "1024x1536",
    "9:16": "1024x1536",
    "4:3": "1536x1024",
    "3:2": "1536x1024",
    "5:4": "1536x1024",
    "16:9": "1536x1024",
    "21:9": "1536x1024",
}

ASPECT_RATIO_PAIR: Dict[str, Tuple[int, int]] = {
    "1:1": (1, 1),
    "3:4": (3, 4),
    "2:3": (2, 3),
    "4:5": (4, 5),
    "9:16": (9, 16),
    "4:3": (4, 3),
    "3:2": (3, 2),
    "5:4": (5, 4),
    "16:9": (16, 9),
    "21:9": (21, 9),
}


def standard_fallback_size(aspect: str) -> str:
    return ASPECT_TO_SIZE.get(str(aspect or "").strip(), "1024x1024")


def compute_image_size(model: str, aspect: str, resolution: str = "standard") -> str:
    """按模型能力与分辨率档位换算合法 WIDTHxHEIGHT（gpt-image-2.x 原生支持 16 倍数最高 3840x2160）。"""
    eff_aspect = str(aspect or "1:1").strip()
    if eff_aspect not in ASPECT_RATIO_PAIR:
        eff_aspect = "1:1"
    aw, ah = ASPECT_RATIO_PAIR[eff_aspect]
    mdl = str(model or "").strip().lower()
    res = str(resolution or "standard").strip().lower()

    if mdl == "dall-e-2":
        return "1024x1024"
    if mdl == "dall-e-3":
        if aw == ah:
            return "1024x1024"
        return "1792x1024" if aw > ah else "1024x1792"

    is_gpt2 = mdl.startswith("gpt-image-2")
    if not is_gpt2 or res in ("", "standard", "std", "1k"):
        return standard_fallback_size(eff_aspect)

    # gpt-image-2.x: 16 的倍数、宽高比 1:3~3:1、像素数 <= 3840*2160 且最长边 <= 3840
    ratio = max(1.0 / 3.0, min(3.0, aw / float(ah)))
    if res == "4k":
        max_pixels = 3840 * 2160
        max_side = 3840
        if ratio >= 1.0:
            w = min(max_side, int(math.sqrt(max_pixels * ratio)))
            h = int(w / ratio)
        else:
            h = min(max_side, int(math.sqrt(max_pixels / ratio)))
            w = int(h * ratio)
    else:
        # 2k 档：最长边 2048，按比例算出另一边并对齐 16 的倍数
        max_side = 2048
        if ratio >= 1.0:
            w = max_side
            h = int(round(w / ratio))
        else:
            h = max_side
            w = int(round(h * ratio))

    w = max(256, (w // 16) * 16)
    h = max(256, (h // 16) * 16)
    while w * h > 3840 * 2160 and max(w, h) > 256:
        w = max(256, ((w - 16) // 16) * 16)
        h = max(256, ((h - 16) // 16) * 16)
    return f"{w}x{h}"


PET_OUTFIT_KEYWORDS: List[Tuple[Tuple[str, ...], str]] = [
    (("猫咪奶昔", "斗篷", "cape", "冬装", "羽绒", "棉服", "毛绒外套"), "猫咪奶昔冬装"),
    (("针织", "knit", "毛衣", "开衫", "居家"), "居家针织服"),
    (("睡衣", "pajama", "连体睡衣"), "睡衣"),
    (("风衣", "大衣", "贝雷帽", "beret", "autumn", "拾秋", "外套"), "外出风衣"),
    (("卫衣", "hoodie", "运动"), "运动卫衣"),
    (("夏日", "便装", "连衣裙", "shell", "贝壳", "短袖", "夏装"), "夏日便装"),
    (("浴衣", "和服", "yukata"), "浴衣"),
    (("女仆", "maid", "围裙"), "女仆装"),
]

MIRROR_HINT_RE = re.compile(r"(对镜|镜子|落地镜|全身穿搭|OOTD|换装|新衣服|试穿|全身照|出门前照镜子)", re.IGNORECASE)
SEVEN_HEAD_HINT_RE = re.compile(r"(七头身|正常比例|成人比例|大美少女|修长比例|美少女比例|真人比例)", re.IGNORECASE)
OUTDOOR_HINT_RE = re.compile(r"(街|公园|江边|樱花|老街|户外|出门|逛街|散步|海边|沙滩|咖啡馆|便利店|外拍|雪地|广场)", re.IGNORECASE)
RAIN_HINT_RE = re.compile(r"(下雨|雨天|小雨|大雨|暴雨|淋雨|打伞|雨滴)", re.IGNORECASE)
WINTER_HINT_RE = re.compile(r"(下雪|雪天|冬天|冷死|冻人|围巾|羽绒)", re.IGNORECASE)
SLEEP_ROOM_HINT_RE = re.compile(r"(卧室|被窝|床上|床边|睡前|刚睡醒|睡衣|准备睡|熄灯|旅店|酒店床|青旅|熬夜躺)", re.IGNORECASE)
NON_SLEEP_ROOM_RE = re.compile(r"(网吧|包厢|洗浴|汗蒸|KTV|ktv|商场|咖啡馆|街角|公园|教室|办公室|漫展|海边)", re.IGNORECASE)
DAYTIME_OVERRIDE_RE = re.compile(r"(大白天|正午|烈日|蓝天白云|日光|阳光明媚|晴天午后|清晨阳光|黄昏日落|网吧|霓虹街)", re.IGNORECASE)
STRONG_ACTIVITY_RE = re.compile(
    r"(做饭|炒菜|下厨|切菜|吃饭|干饭|吃面|吃火锅|吃蛋糕|喝奶茶|睡觉|睡着|躺床|打游戏|打副本|画画|画图|看书|写作业|敲代码|弹琴|洗澡|泡澡|吹头发|刷牙|收拾屋子)",
    re.IGNORECASE,
)
REMOVE_HAT_RE = re.compile(r"(摘掉帽子|摘帽|不戴帽子|不要戴帽|脱帽)", re.IGNORECASE)
REMOVE_OUTER_RE = re.compile(r"(脱掉外套|脱外套|不穿外套|脱下大衣|脱掉披肩)", re.IGNORECASE)
HEAD_IMG_HINT_RE = re.compile(r"(head|face|portrait|closeup|头像|头图|大头|脸部|特写)", re.IGNORECASE)
BARE_FACE_IMG_HINT_RE = re.compile(r"(suyan|bare|nomakeup|素颜|卸妆)", re.IGNORECASE)

_STUDIO_LOCK = threading.RLock()
_UPSTREAM_GAP_LOCK = threading.Lock()
_LAST_UPSTREAM_TS: float = 0.0
_CANCEL_LOCK = threading.Lock()
_CANCEL_EVENTS: Dict[str, threading.Event] = {}
_DEDUP_LOCK = threading.Lock()
_INFLIGHT_DEDUP: Dict[str, Dict[str, Any]] = {}
_RECENT_DEDUP: Dict[str, Dict[str, Any]] = {}
_MAX_EXT_IMAGE_BYTES = 18 * 1024 * 1024
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


# ==============================================================================
# 1. 基础工具与路径安全
# ==============================================================================

def _bj_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).astimezone(BJ_TZ)


def _bj_iso() -> str:
    return _bj_now().strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _bj_date() -> str:
    return _bj_now().strftime("%Y-%m-%d")


def _rand_id(prefix: str = "img") -> str:
    stamp = _bj_now().strftime("%Y%m%d-%H%M%S")
    suf = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f"{prefix}-{stamp}-{suf}"


def _safe_name(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    s = s.strip(". ")
    if not s or s in (".", ".."):
        return ""
    base_stem = s.split(".", 1)[0].strip().upper()
    if base_stem in _WIN_RESERVED_NAMES:
        return ""
    return s[:64]


def get_studio_home(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    root = Path(memory_home or DEFAULT_MEMORY_HOME) / "image_studio"
    for cat in CATEGORIES:
        (root / "library" / cat).mkdir(parents=True, exist_ok=True)
    (root / "outputs").mkdir(parents=True, exist_ok=True)
    return root


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(payload, encoding="utf-8")
        last_exc: Optional[BaseException] = None
        for attempt in range(8):
            try:
                os.replace(tmp, path)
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


def _default_config() -> Dict[str, Any]:
    return {
        "enabled": True,
        "defaultCharacter": "大肥鱼Q版",
        "api": {
            "provider": "openai-images",
            "baseUrl": "https://api.openai.com/v1",
            "apiKey": "",
            "model": "gpt-image-2.6-flare",
            "modelFallback": [],
            "resolution": "standard",
            "quality": "",
            "inputFidelity": "",
            "outputFormat": "",
            "background": "",
            "multipartField": "auto",
            "refMaxSide": 1536,
            "refMaxKB": 3500,
            "minGapSec": 2.0,
            "allowTextOnlyFallback": False,
            "backupBaseUrl": "",
            "backupApiKey": "",
            "backupModel": "",
            "backupMaxRefs": 1,
            "backupMultipartField": "auto",
            "backupRefMaxSide": 1024,
            "backupRefMaxKB": 600,
            "defaultAspect": "1:1",
            "timeoutSec": 240,
        },
        "policy": {
            "mode": "balanced",
            "cooldownMin": 5,
            "proactiveCooldownMin": 45,
            "dailyLimit": 24,
            "allowChatAuto": True,
            "allowQzone": True,
            "allowBiliDynamic": True,
            "allowProactive": True,
        },
        "compose": {
            "maxRefs": 8,
            "refsPerCharacter": 2,
            "refsPerOther": 1,
            "autoMatch": True,
            "useDefaultOutfit": True,
            "followPetDress": False,
            "visualContinuityHours": 2.0,
            "poseTtlMin": 30,
            "sceneTtlMin": 240,
            "identityOnly": True,
            "headOnlyOnOutfitChange": True,
            "headOnlyAutoCrop": False,
            "bareFaceNight": True,
            "nightLightGuard": True,
            "actionOverridePose": True,
            "autoDuoCollage": True,
            "conditionRules": [],
            "styleProfiles": {
                "chibi": "Q版萌系风格，二头身，头大身小，圆脸，大眼睛，简化的五官与四肢，赛璐璐平涂上色，线条干净通透，无水印",
                "anime": "精致细腻的日系二次元日常插画风格，正常七头半身比例，通透自然的光影与柔和氛围，线条干净，无水印",
            },
        },
        "output": {
            "showToModel": False,
            "selfCheck": False,
            "naturalChat": True,
            "shutterMark": False,
            "staleProactiveMin": 15,
            "silentPhotoMemory": True,
        },
    }


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    root = get_studio_home(memory_home)
    raw = _read_json(root / "config.json", {})
    if not isinstance(raw, dict):
        raw = {}
    return _deep_merge(_default_config(), raw)


def _mask_secret(raw_key: str) -> Tuple[bool, str]:
    s = str(raw_key or "").strip()
    if len(s) >= 10:
        return True, f"{s[:4]}…{s[-4:]}"
    if s:
        return True, "***"
    return False, ""


def mask_config_for_ui(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """脱敏后返回给前端展示，绝不泄露完整 API Key（主站与副站同步脱敏）。"""
    out = json.loads(json.dumps(cfg, ensure_ascii=False))
    api = out.setdefault("api", {})
    api["apiKeySet"], api["apiKeyMasked"] = _mask_secret(str(api.get("apiKey") or ""))
    api["apiKey"] = ""
    api["backupApiKeySet"], api["backupApiKeyMasked"] = _mask_secret(str(api.get("backupApiKey") or ""))
    api["backupApiKey"] = ""
    return out


def _normalize_condition_rules(raw_rules: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_rules, list):
        return []
    out: List[Dict[str, Any]] = []
    for idx, r in enumerate(raw_rules[:20]):
        if not isinstance(r, dict):
            continue
        kind = str(r.get("kind") or "").strip().lower()
        if kind not in ("temp_below", "temp_above", "date_range"):
            continue
        outfit = str(r.get("outfit") or "").strip()[:64]
        if not outfit:
            continue
        item: Dict[str, Any] = {
            "id": str(r.get("id") or f"cond_{idx + 1}")[:32],
            "enabled": bool(r.get("enabled", True)),
            "kind": kind,
            "outfit": outfit,
            "note": str(r.get("note") or "").strip()[:80],
        }
        if kind in ("temp_below", "temp_above"):
            try:
                item["value"] = float(r.get("value"))
            except (TypeError, ValueError):
                continue
        else:
            v1 = str(r.get("value") or "").strip()
            v2 = str(r.get("valueEnd") or "").strip()
            if not (re.fullmatch(r"\d{2}-\d{2}", v1) and re.fullmatch(r"\d{2}-\d{2}", v2)):
                continue
            item["value"] = v1
            item["valueEnd"] = v2
        out.append(item)
    return out


def _url_origin_tuple(url: str) -> Tuple[str, str, int]:
    p = urllib.parse.urlsplit(str(url or "").strip())
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    try:
        port = p.port or (443 if scheme == "https" else 80 if scheme == "http" else 0)
    except ValueError:
        port = 0
    return (scheme, host, port)


def save_config(patch: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    with _STUDIO_LOCK:
        cfg_path = get_studio_home(memory_home) / "config.json"
        if cfg_path.is_file() and cfg_path.stat().st_size > 0:
            try:
                raw_existing = json.loads(cfg_path.read_text(encoding="utf-8"))
                if not isinstance(raw_existing, dict):
                    raise ValueError("config.json root is not a JSON object")
            except Exception as exc:
                raise RuntimeError(f"读取现有 config.json 失败，拒绝覆盖以防配置与密钥丢失: {exc}") from exc
            cur = _deep_merge(_default_config(), raw_existing)
        else:
            cur = _default_config()

        clean_patch = json.loads(json.dumps(patch or {}, ensure_ascii=False))
        # 若前端未填写新 apiKey（留空或掩码），保留原有真实 key；
        # 但如果修改了 baseUrl 的 scheme/host/port 且未提供新 apiKey，必须清空旧 apiKey 防止密钥外泄
        p_api = clean_patch.get("api")
        if isinstance(p_api, dict):
            for drop_k in ("apiKeySet", "apiKeyMasked", "backupApiKeySet", "backupApiKeyMasked"):
                p_api.pop(drop_k, None)
            if "modelFallback" in p_api:
                mf = p_api.get("modelFallback")
                if isinstance(mf, str):
                    p_api["modelFallback"] = [x.strip() for x in re.split(r"[,，、\n\s]+", mf) if x.strip()]
                elif isinstance(mf, list):
                    p_api["modelFallback"] = [str(x).strip() for x in mf if str(x).strip()]
                else:
                    p_api["modelFallback"] = []
            for key_f, url_f in (("apiKey", "baseUrl"), ("backupApiKey", "backupBaseUrl")):
                new_key = str(p_api.get(key_f) or "").strip()
                supplied_new_key = bool(new_key and "…" not in new_key and new_key != "***")
                if not supplied_new_key:
                    p_api.pop(key_f, None)
                    if url_f in p_api:
                        old_base = str((cur.get("api") or {}).get(url_f) or "").strip()
                        new_base = str(p_api.get(url_f) or "").strip()
                        if new_base and _url_origin_tuple(new_base) != _url_origin_tuple(old_base):
                            p_api[key_f] = ""
                        elif url_f == "backupBaseUrl" and not new_base:
                            p_api[key_f] = ""
        p_comp = clean_patch.get("compose")
        if isinstance(p_comp, dict) and "conditionRules" in p_comp:
            p_comp["conditionRules"] = _normalize_condition_rules(p_comp.get("conditionRules"))
        merged = _deep_merge(cur, clean_patch)
        _write_json_atomic(cfg_path, merged)
        return merged


def load_presets(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, List[Dict[str, Any]]]:
    root = get_studio_home(memory_home)
    data = _read_json(root / "presets.json", {})
    if not isinstance(data, dict):
        data = {}
    for k in ("situation", "expression", "pose", "shot", "light"):
        if not isinstance(data.get(k), list):
            data[k] = []
    return data


def save_presets(presets: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    with _STUDIO_LOCK:
        _write_json_atomic(get_studio_home(memory_home) / "presets.json", presets)
        return presets


# ==============================================================================
# 2. 资产库 CRUD（characters / outfits / hairs / shoes / poses / scenes / props）
#    + 结构化双语字段 + 460px WebP 缩略图缓存
# ==============================================================================

def _parse_str_list(val: Any) -> List[str]:
    if isinstance(val, list):
        items = [str(x).strip() for x in val if str(x).strip()]
    elif isinstance(val, str):
        items = [x.strip() for x in re.split(r"[,，、;；\n]+", val) if x.strip()]
    else:
        items = []
    out: List[str] = []
    for x in items:
        if x not in out:
            out.append(x)
    return out


def _sanitize_fields(category: str, raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    defs = ASSET_FIELD_DEFS.get(category)
    if not defs:
        out: Dict[str, Any] = {}
        for k, v in raw.items():
            ks = str(k or "").strip()[:40]
            if not ks:
                continue
            if isinstance(v, list):
                cleaned = _parse_str_list(v)
                if cleaned:
                    out[ks] = cleaned
            else:
                vs = str(v or "").strip()
                if vs:
                    out[ks] = vs
        return out
    out_typed: Dict[str, Any] = {}
    for d in defs:
        key = d["key"]
        if key not in raw:
            continue
        val = raw.get(key)
        if d.get("multi"):
            cleaned = _parse_str_list(val)
            if cleaned:
                out_typed[key] = cleaned
        else:
            if isinstance(val, list):
                vs = "、".join(_parse_str_list(val))
            else:
                vs = str(val or "").strip()
            if vs:
                out_typed[key] = vs
    return out_typed


def _format_field_lines(category: str, fields: Any) -> List[str]:
    if not isinstance(fields, dict) or not fields:
        return []
    defs = ASSET_FIELD_DEFS.get(category) or []
    lines: List[str] = []
    seen = set()
    for d in defs:
        k = d["key"]
        seen.add(k)
        v = fields.get(k)
        if isinstance(v, list):
            txt = "、".join(str(x).strip() for x in v if str(x).strip())
        else:
            txt = str(v or "").strip()
        if txt:
            lines.append(f"{d['label']}：{txt}")
    for k, v in fields.items():
        if k in seen:
            continue
        txt = "、".join(str(x).strip() for x in v if str(x).strip()) if isinstance(v, list) else str(v or "").strip()
        if txt:
            lines.append(f"{k}：{txt}")
    return lines


def _is_sheet_filename(fname: str) -> bool:
    low = str(fname or "").lower()
    return any(tok in low for tok in SHEET_NAME_TOKENS)


def _thumb_path_for(src_path: Path) -> Path:
    return src_path.parent / ".thumbs" / f"{src_path.stem}.webp"


def _ensure_thumbnail(src_path: Path, max_edge: int = THUMB_MAX_EDGE) -> Optional[Path]:
    """懒生成 / 即时生成最大边 <= 460px 的 WebP 缩略图，原子落盘到 <entry_dir>/.thumbs/<stem>.webp。"""
    if not src_path.is_file():
        return None
    dst = _thumb_path_for(src_path)
    try:
        src_mtime = src_path.stat().st_mtime
        if dst.is_file() and dst.stat().st_size > 0 and dst.stat().st_mtime >= src_mtime:
            return dst
    except OSError:
        pass

    tmp: Optional[Path] = None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src_path) as im_raw:
            im = ImageOps.exif_transpose(im_raw)
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            im = im.convert("RGBA" if has_alpha else "RGB")
            if max(im.size) > max_edge:
                im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            tmp = dst.parent / f".{dst.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp.webp"
            im.save(tmp, format="WEBP", quality=THUMB_QUALITY, method=4)
        last_exc: Optional[BaseException] = None
        for attempt in range(6):
            try:
                os.replace(tmp, dst)
                tmp = None
                return dst
            except (PermissionError, OSError) as exc:
                last_exc = exc
                time.sleep(0.025 * (attempt + 1))
        if last_exc is not None:
            log.debug("缩略图原子替换失败 (%s): %s", src_path.name, last_exc)
            return dst if dst.is_file() else None
        return dst
    except Exception as exc:
        log.debug("生成缩略图失败 (%s): %s", src_path.name, exc)
        return None
    finally:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _remove_thumbnail(src_path: Path) -> None:
    try:
        dst = _thumb_path_for(src_path)
        if dst.is_file():
            dst.unlink()
    except OSError:
        pass


def _list_entry_images(entry_dir: Path, cover: str = "") -> List[str]:
    imgs = [
        f.name
        for f in sorted(entry_dir.iterdir(), key=lambda x: x.name.lower())
        if f.is_file()
        and f.suffix.lower() in IMAGE_EXTS
        and not f.name.startswith((".", "_source"))
    ]
    if cover and cover in imgs:
        imgs.remove(cover)
        imgs.insert(0, cover)
    return imgs


def _read_entry(category: str, entry_dir: Path) -> Optional[Dict[str, Any]]:
    if not entry_dir.is_dir():
        return None
    ent = _read_json(entry_dir / "entry.json", {})
    if not isinstance(ent, dict):
        ent = {}
    eid = entry_dir.name
    cover = str(ent.get("cover") or "").strip()
    imgs = _list_entry_images(entry_dir, cover=cover)
    if cover not in imgs:
        cover = imgs[0] if imgs else ""
    has_sheet = any(_is_sheet_filename(im) for im in imgs)
    raw_fields = ent.get("fields")
    fields = _sanitize_fields(category, raw_fields) if isinstance(raw_fields, dict) else {}
    head_img = str(ent.get("headImage") or "").strip()
    if head_img not in imgs:
        head_img = next((im for im in imgs if HEAD_IMG_HINT_RE.search(im)), "")
    bare_img = str(ent.get("bareFaceImage") or "").strip()
    if bare_img not in imgs:
        bare_img = next((im for im in imgs if BARE_FACE_IMG_HINT_RE.search(im)), "")
    single_img = str(ent.get("singleRefImage") or "").strip()
    if single_img not in imgs:
        single_img = ""
    return {
        "id": eid,
        "category": category,
        "name": str(ent.get("name") or eid),
        "nameEn": str(ent.get("nameEn") or ""),
        "aliases": list(ent.get("aliases") or []),
        "tags": list(ent.get("tags") or []),
        "description": str(ent.get("description") or ""),
        "promptEn": str(ent.get("promptEn") or ""),
        "fields": fields,
        "persona": str(ent.get("persona") or ""),
        "traits": str(ent.get("traits") or ""),
        "styleProfile": str(ent.get("styleProfile") or ("chibi" if "Q版" in eid else "anime")),
        "defaultOutfit": str(ent.get("defaultOutfit") or ""),
        "situationOutfits": dict(ent.get("situationOutfits") or {}),
        "headImage": head_img,
        "bareFaceImage": bare_img,
        "singleRefImage": single_img,
        "removableHat": bool(ent.get("removableHat", False)),
        "removableOuter": bool(ent.get("removableOuter", False)),
        "cover": cover,
        "images": imgs,
        "hasSheet": has_sheet,
        "coverUrl": f"/api/image-studio/asset/{category}/{eid}/{cover}" if cover else "",
        "coverThumbUrl": f"/api/image-studio/thumb/{category}/{eid}/{cover}" if cover else "",
        "imageUrls": [f"/api/image-studio/asset/{category}/{eid}/{im}" for im in imgs],
        "thumbUrls": [f"/api/image-studio/thumb/{category}/{eid}/{im}" for im in imgs],
        "createdAt": str(ent.get("createdAt") or ""),
        "updatedAt": str(ent.get("updatedAt") or ""),
    }


def list_library(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, List[Dict[str, Any]]]:
    root = get_studio_home(memory_home) / "library"
    out: Dict[str, List[Dict[str, Any]]] = {}
    for cat in CATEGORIES:
        cdir = root / cat
        rows: List[Dict[str, Any]] = []
        if cdir.is_dir():
            for d in sorted(cdir.iterdir(), key=lambda x: x.name):
                ent = _read_entry(cat, d)
                if ent:
                    rows.append(ent)
        out[cat] = rows
    return out


def get_entry(category: str, entry_id: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Dict[str, Any]]:
    if category not in CATEGORIES:
        return None
    safe_id = _safe_name(entry_id)
    if not safe_id:
        return None
    edir = get_studio_home(memory_home) / "library" / category / safe_id
    return _read_entry(category, edir)


def upsert_entry(category: str, data: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    if category not in CATEGORIES:
        return {"ok": False, "error": f"未知资产类别: {category}"}
    name = _safe_name(str(data.get("name") or data.get("id") or ""))
    if not name:
        return {"ok": False, "error": "名称不能为空"}
    orig_id = _safe_name(str(data.get("id") or name))
    with _STUDIO_LOCK:
        lib_cat = get_studio_home(memory_home) / "library" / category
        edir = lib_cat / (orig_id or name)
        # 若修改了名称且目标不存在，平滑重命名目录
        if orig_id and orig_id != name and edir.is_dir() and not (lib_cat / name).exists():
            edir.rename(lib_cat / name)
            edir = lib_cat / name
        edir.mkdir(parents=True, exist_ok=True)
        prev = _read_json(edir / "entry.json", {})
        if not isinstance(prev, dict):
            prev = {}
        now_s = _bj_iso()

        ent: Dict[str, Any] = {
            "name": name,
            "nameEn": str(data.get("nameEn") if "nameEn" in data else prev.get("nameEn") or "").strip(),
            "aliases": _parse_str_list(data.get("aliases")) if "aliases" in data else list(prev.get("aliases") or []),
            "tags": _parse_str_list(data.get("tags")) if "tags" in data else list(prev.get("tags") or []),
            "description": str(data.get("description") if "description" in data else prev.get("description") or "").strip(),
            "promptEn": str(data.get("promptEn") if "promptEn" in data else prev.get("promptEn") or "").strip(),
            "fields": _sanitize_fields(
                category,
                data.get("fields") if "fields" in data else prev.get("fields") or {},
            ),
            "cover": str(data.get("cover") if "cover" in data else prev.get("cover") or "").strip(),
            "createdAt": str(prev.get("createdAt") or now_s),
            "updatedAt": now_s,
        }
        if category == "characters":
            ent["persona"] = str(data.get("persona") if "persona" in data else prev.get("persona") or "").strip()
            ent["traits"] = str(data.get("traits") if "traits" in data else prev.get("traits") or "").strip()
            ent["styleProfile"] = str(
                data.get("styleProfile") if "styleProfile" in data else prev.get("styleProfile") or ("chibi" if "Q版" in name else "anime")
            ).strip()
            ent["defaultOutfit"] = str(data.get("defaultOutfit") if "defaultOutfit" in data else prev.get("defaultOutfit") or "").strip()
            ent["headImage"] = str(data.get("headImage") if "headImage" in data else prev.get("headImage") or "").strip()
            ent["bareFaceImage"] = str(data.get("bareFaceImage") if "bareFaceImage" in data else prev.get("bareFaceImage") or "").strip()
            ent["singleRefImage"] = str(data.get("singleRefImage") if "singleRefImage" in data else prev.get("singleRefImage") or "").strip()
            so = data.get("situationOutfits") if "situationOutfits" in data else prev.get("situationOutfits")
            ent["situationOutfits"] = dict(so) if isinstance(so, dict) else {}
        elif category == "outfits":
            ent["removableHat"] = bool(data.get("removableHat") if "removableHat" in data else prev.get("removableHat", False))
            ent["removableOuter"] = bool(data.get("removableOuter") if "removableOuter" in data else prev.get("removableOuter", False))
        _write_json_atomic(edir / "entry.json", ent)
        return {"ok": True, "entry": _read_entry(category, edir)}


def delete_entry(category: str, entry_id: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    if category not in CATEGORIES:
        return {"ok": False, "error": f"未知资产类别: {category}"}
    safe_id = _safe_name(entry_id)
    if not safe_id:
        return {"ok": False, "error": "条目 ID 无效"}
    with _STUDIO_LOCK:
        root = get_studio_home(memory_home)
        edir = root / "library" / category / safe_id
        if not edir.is_dir():
            return {"ok": False, "error": f"未找到条目：{safe_id}"}
        trash = root / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        stamp = _bj_now().strftime("%Y%m%d-%H%M%S")
        shutil.move(str(edir), str(trash / f"{stamp}-{category}-{safe_id}"))
        return {"ok": True, "deleted": safe_id}


def save_entry_image(
    category: str,
    entry_id: str,
    filename: str,
    raw_bytes: bytes,
    *,
    set_cover: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    if category not in CATEGORIES:
        return {"ok": False, "error": f"未知资产类别: {category}"}
    safe_id = _safe_name(entry_id)
    safe_fn = _safe_name(filename)
    if not safe_id or not safe_fn:
        return {"ok": False, "error": "条目名或文件名无效"}
    ext = Path(safe_fn).suffix.lower()
    if ext not in IMAGE_EXTS:
        safe_fn = Path(safe_fn).stem + ".png"
    with _STUDIO_LOCK:
        edir = get_studio_home(memory_home) / "library" / category / safe_id
        if not edir.is_dir():
            return {"ok": False, "error": f"条目不存在: {safe_id}"}
        # 验证图片合法性
        try:
            im = Image.open(io.BytesIO(raw_bytes))
            im.verify()
        except Exception as exc:
            return {"ok": False, "error": f"图片文件损坏或格式不受支持: {exc}"}
        out_p = edir / safe_fn
        out_p.write_bytes(raw_bytes)
        _ensure_thumbnail(out_p)
        ep = edir / "entry.json"
        ent = _read_json(ep, {"name": safe_id})
        if set_cover or not str(ent.get("cover") or "").strip():
            ent["cover"] = safe_fn
        ent["updatedAt"] = _bj_iso()
        _write_json_atomic(ep, ent)
        return {"ok": True, "file": safe_fn, "entry": _read_entry(category, edir)}


def delete_entry_image(
    category: str,
    entry_id: str,
    filename: str,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    if category not in CATEGORIES:
        return {"ok": False, "error": f"未知资产类别: {category}"}
    safe_id = _safe_name(entry_id)
    safe_fn = _safe_name(filename)
    if not safe_id or not safe_fn:
        return {"ok": False, "error": "参数无效"}
    with _STUDIO_LOCK:
        root = get_studio_home(memory_home)
        fp = root / "library" / category / safe_id / safe_fn
        if not fp.is_file():
            return {"ok": False, "error": "参考图不存在"}
        trash = root / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        stamp = _bj_now().strftime("%Y%m%d-%H%M%S")
        _remove_thumbnail(fp)
        shutil.move(str(fp), str(trash / f"{stamp}-{category}-{safe_id}-{safe_fn}"))
        edir = root / "library" / category / safe_id
        ep = edir / "entry.json"
        ent = _read_json(ep, {"name": safe_id})
        if ent.get("cover") == safe_fn:
            rem = _list_entry_images(edir)
            ent["cover"] = rem[0] if rem else ""
            ent["updatedAt"] = _bj_iso()
            _write_json_atomic(ep, ent)
        return {"ok": True, "entry": _read_entry(category, edir)}


def resolve_asset_file(
    category: str,
    entry_id: str,
    filename: str,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Optional[Path]:
    if category not in CATEGORIES:
        return None
    safe_id = _safe_name(entry_id)
    safe_fn = _safe_name(filename)
    if not safe_id or not safe_fn:
        return None
    root = (get_studio_home(memory_home) / "library" / category / safe_id).resolve()
    target = (root / safe_fn).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_file() else None


def resolve_asset_thumb(
    category: str,
    entry_id: str,
    filename: str,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Optional[Path]:
    src = resolve_asset_file(category, entry_id, filename, memory_home=memory_home)
    if src is None:
        return None
    thumb = _ensure_thumbnail(src)
    return thumb if (thumb is not None and thumb.is_file()) else src


def resolve_output_file(rel_path: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Path]:
    clean = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not clean or ".." in clean.split("/"):
        return None
    root = (get_studio_home(memory_home) / "outputs").resolve()
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_file() else None


def resolve_cache_file(fname: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Path]:
    clean = _safe_name(fname)
    if not clean or Path(clean).suffix.lower() not in IMAGE_EXTS:
        return None
    root = (get_studio_home(memory_home) / ".cache").resolve()
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_file() else None


def resolve_cos_file(rel_path: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Path]:
    clean = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not clean or ".." in clean.split("/"):
        return None
    root = (get_studio_home(memory_home) / "cos_cache").resolve()
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if (target.is_file() and target.suffix.lower() in IMAGE_EXTS) else None


# ==============================================================================
# 3. 历史记录与冷却策略
# ==============================================================================

def _append_history(record: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> None:
    hp = get_studio_home(memory_home) / "history.jsonl"
    with _STUDIO_LOCK:
        with hp.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def list_history(limit: int = 40, memory_home: str = DEFAULT_MEMORY_HOME) -> List[Dict[str, Any]]:
    hp = get_studio_home(memory_home) / "history.jsonl"
    if not hp.is_file():
        return []
    by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    try:
        for ln in hp.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            rid = str(o.get("id") or "")
            if not rid:
                continue
            if rid not in by_id:
                order.append(rid)
                by_id[rid] = dict(o)
            else:
                by_id[rid].update(o)
    except Exception:
        return []
    rows = [by_id[rid] for rid in reversed(order)]
    out: List[Dict[str, Any]] = []
    for r in rows[: max(1, int(limit))]:
        files = list(r.get("files") or [])
        r_copy = dict(r)
        r_copy["fileUrls"] = [f"/api/image-studio/output/{f}" for f in files]
        out.append(r_copy)
    return out


def _get_recent_done_selfie(memory_home: str, max_age_hours: float = 2.0) -> Optional[Dict[str, Any]]:
    """Pawtrait 视觉连续性：读取最近 N 小时内最近一张成功自拍的穿搭/场景/文件。"""
    if max_age_hours <= 0:
        return None
    now_ts = time.time()
    for rec in list_history(limit=12, memory_home=memory_home):
        if rec.get("status") != "done":
            continue
        if rec.get("source") == "sheet":
            continue
        rec_ts = float(rec.get("ts") or 0)
        if rec_ts <= 0 or (now_ts - rec_ts) > max_age_hours * 3600.0:
            continue
        return rec
    return None


def check_policy_budget(
    source: str,
    cfg: Optional[Dict[str, Any]] = None,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Tuple[bool, str]:
    """检查冷却时间与每日限额（UI 手动拍、主人显式 /selfie、三视图不卡冷却）。"""
    c = cfg or load_config(memory_home)
    if not c.get("enabled", True):
        return False, "生图工作室当前已关闭"
    if source in ("ui", "sheet", "master_cmd", "cli"):
        return True, ""
    pol = c.get("policy") or {}
    if source == "chat_auto" and not pol.get("allowChatAuto", True):
        return False, "私聊自动自拍开关已关闭"
    if source == "qzone" and not pol.get("allowQzone", True):
        return False, "QQ 空间自拍配图开关已关闭"
    if source == "bili_dynamic" and not pol.get("allowBiliDynamic", True):
        return False, "B 站动态自拍配图开关已关闭"
    if source == "proactive" and not pol.get("allowProactive", True):
        return False, "主动分享自拍开关已关闭"

    hist = list_history(limit=80, memory_home=memory_home)
    today = _bj_date()
    daily_limit = max(1, int(pol.get("dailyLimit", 24) or 24))
    today_done = [
        h for h in hist
        if h.get("status") == "done" and h.get("source") != "sheet" and str(h.get("at") or "").startswith(today)
    ]
    if len(today_done) >= daily_limit:
        return False, f"今日自拍已达上限 ({daily_limit} 张)"

    now_ts = time.time()
    if source == "proactive":
        raw_cd = pol.get("proactiveCooldownMin", 45)
        cd_min = float(raw_cd if raw_cd not in (None, "") else 45)
    else:
        raw_cd = pol.get("cooldownMin", 5)
        cd_min = float(raw_cd if raw_cd not in (None, "") else 5)
    if cd_min > 0:
        for h in hist:
            if h.get("status") == "done" and h.get("source") not in ("sheet", "ui", "cli", "master_cmd"):
                h_ts = float(h.get("ts") or 0)
                if h_ts > 0 and (now_ts - h_ts) < cd_min * 60.0:
                    left = int(cd_min * 60.0 - (now_ts - h_ts))
                    return False, f"自拍冷却中（还剩约 {max(1, left // 60)} 分钟）"
                break
    return True, ""


# ==============================================================================
# 4. 智能编排器：资产匹配 + 桌宠穿搭/北京时间光线联动 + 多图编号合成
# ==============================================================================

def _read_live_xiaoxi_context(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    """读取小汐实时桌宠穿搭、本地天气与气温、北京时间时段，让日常自拍天然贴合此刻真实生活。"""
    mh = Path(memory_home or DEFAULT_MEMORY_HOME)
    now_dt = _bj_now()
    ctx: Dict[str, Any] = {
        "bj_hour": now_dt.hour,
        "bj_month": now_dt.month,
        "bj_day": now_dt.day,
        "bj_date": now_dt.strftime("%Y-%m-%d"),
        "pet_outfit_raw": "",
        "pet_outfit_mapped": "",
        "pet_dress_locked": False,
        "weather": "",
        "temp_c": None,
        "mood": "",
    }
    # 1) 实时桌宠穿搭 (pet_sense.json)
    ps = _read_json(mh / "pet_sense.json", {})
    if isinstance(ps, dict) and ps.get("connected"):
        raw_outfit = str(ps.get("outfitSummary") or ps.get("activeSet") or "").strip()
        ctx["pet_outfit_raw"] = raw_outfit
        ctx["pet_dress_locked"] = bool(ps.get("dressLocked"))
        low = raw_outfit.lower()
        for kws, mapped in PET_OUTFIT_KEYWORDS:
            if any(k.lower() in low for k in kws):
                ctx["pet_outfit_mapped"] = mapped
                break
    # 2) 生活状态里的天气、气温与心情 (life_state.json)
    ls = _read_json(mh / "life_state.json", {})
    if isinstance(ls, dict):
        ctx["mood"] = str(ls.get("mood") or "").strip()
        wc = ls.get("weather_cache") or {}
        if isinstance(wc, dict):
            summary = str(wc.get("summary") or "").strip()
            ctx["weather"] = summary
            temp_val = wc.get("temp_c")
            if temp_val is None:
                temp_val = wc.get("temp")
            if temp_val is not None:
                try:
                    ctx["temp_c"] = float(temp_val)
                except (TypeError, ValueError):
                    ctx["temp_c"] = None
            if ctx["temp_c"] is None and summary:
                # 若 summary 形如 "晴 5~14°C" 取均值；单值 "8℃" 取该值
                m_rng = re.search(r"(-?\d+(?:\.\d+)?)\s*[~～\-—]\s*(-?\d+(?:\.\d+)?)\s*(?:°C|℃)", summary)
                if m_rng:
                    ctx["temp_c"] = round((float(m_rng.group(1)) + float(m_rng.group(2))) / 2.0, 1)
                else:
                    m_one = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:°C|℃)", summary)
                    if m_one:
                        ctx["temp_c"] = float(m_one.group(1))
    return ctx


# ==============================================================================
# 4.1 视觉状态 TTL / 条件参考图 / 深夜光线守卫 / 动作覆写 / 本地双人拼图
# ==============================================================================

def _visual_state_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return get_studio_home(memory_home) / "visual_state.json"


def _load_visual_state(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    raw = _read_json(_visual_state_path(memory_home), {})
    return raw if isinstance(raw, dict) else {}


def _update_visual_state(
    resolved: Dict[str, Any],
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """更新视觉连续状态（服装/姿势/表情/场景分别记时间戳，各自按 TTL 过期）。"""
    ts = float(now_ts if now_ts is not None else time.time())
    with _STUDIO_LOCK:
        st = _load_visual_state(memory_home)
        for key in ("outfit", "pose", "expression", "scene"):
            val = str((resolved or {}).get(key) or "").strip()
            if val:
                st[key] = {"value": val, "ts": round(ts, 3)}
        st["updatedAt"] = _bj_iso()
        _write_json_atomic(_visual_state_path(memory_home), st)
        return st


def get_active_visual_state(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """按 TTL 读取当前仍有效的视觉状态（默认姿势/表情 30 分钟、场景 4 小时、服装沿用连拍时长）。"""
    c = cfg or load_config(memory_home)
    comp = c.get("compose") or {}
    outfit_sec = max(0.0, float(comp.get("visualContinuityHours", 2.0) or 0.0)) * 3600.0
    pose_sec = max(0.0, float(comp.get("poseTtlMin", 30) or 0.0)) * 60.0
    scene_sec = max(0.0, float(comp.get("sceneTtlMin", 240) or 0.0)) * 60.0
    ttl_map = {"outfit": outfit_sec, "pose": pose_sec, "expression": pose_sec, "scene": scene_sec}
    ts = float(now_ts if now_ts is not None else time.time())
    st = _load_visual_state(memory_home)
    active: Dict[str, Any] = {}
    for key, ttl in ttl_map.items():
        slot = st.get(key)
        if not isinstance(slot, dict) or not slot.get("value"):
            continue
        age = max(0.0, ts - float(slot.get("ts") or 0.0))
        if ttl <= 0 or age <= ttl:
            active[key] = {
                "value": str(slot["value"]),
                "ageMin": round(age / 60.0, 1),
                "ttlMin": round(ttl / 60.0, 1),
            }
    return active


def reset_visual_state(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    with _STUDIO_LOCK:
        _write_json_atomic(_visual_state_path(memory_home), {"updatedAt": _bj_iso()})
    return {"ok": True}


def is_bare_face_active(
    bj_hour: int,
    situation_name: str,
    scene_name: str,
    prompt: str,
    *,
    is_outdoor: bool = False,
    is_cosplay: bool = False,
) -> bool:
    """22:00–次日 07:00 且处于室内睡觉房间（明确排除网吧/洗浴/户外/Cosplay）时激活素颜参考图。"""
    if is_outdoor or is_cosplay:
        return False
    if not (bj_hour >= 22 or bj_hour < 7):
        return False
    hay = f"{situation_name} {scene_name} {prompt}"
    if NON_SLEEP_ROOM_RE.search(hay):
        return False
    if situation_name in ("睡前", "刚睡醒"):
        return True
    return bool(SLEEP_ROOM_HINT_RE.search(hay))


def is_night_light_guard_active(
    bj_hour: int,
    prompt: str,
    *,
    light_explicit: bool = False,
    is_outdoor: bool = False,
) -> bool:
    """22:00–05:00 自动启用深夜光线强守卫，防止窗外出现大白天穿帮。"""
    if light_explicit:
        return False
    if not (bj_hour >= 22 or bj_hour < 5):
        return False
    if DAYTIME_OVERRIDE_RE.search(prompt or ""):
        return False
    return True


def has_strong_activity_action(prompt: str, situation_name: str = "") -> bool:
    """识别强行为动作（做饭/吃饭/睡觉/打游戏等），用于覆写默认自拍手势防动作冲突。"""
    if situation_name in ("睡前", "刚睡醒"):
        return True
    return bool(STRONG_ACTIVITY_RE.search(prompt or ""))


def evaluate_condition_rules(
    rules: Sequence[Dict[str, Any]],
    *,
    temp_c: Optional[float],
    bj_month: int,
    bj_day: int,
) -> Tuple[str, str]:
    """评估条件参考/穿搭规则（气温阈值 / 日期区间），返回命中的 (outfit_name, reason)。"""
    mmdd = bj_month * 100 + bj_day
    for r in rules or []:
        if not isinstance(r, dict) or not r.get("enabled", True):
            continue
        kind = str(r.get("kind") or "").lower()
        outfit = str(r.get("outfit") or "").strip()
        if not outfit:
            continue
        note = str(r.get("note") or "").strip()
        if kind == "temp_below" and temp_c is not None:
            try:
                thr = float(r.get("value"))
            except (TypeError, ValueError):
                continue
            if temp_c < thr:
                return outfit, note or f"低温条件规则（当前 {temp_c}℃ < {thr}℃）"
        elif kind == "temp_above" and temp_c is not None:
            try:
                thr = float(r.get("value"))
            except (TypeError, ValueError):
                continue
            if temp_c >= thr:
                return outfit, note or f"高温条件规则（当前 {temp_c}℃ >= {thr}℃）"
        elif kind == "date_range":
            v1 = str(r.get("value") or "")
            v2 = str(r.get("valueEnd") or "")
            m1 = re.fullmatch(r"(\d{2})-(\d{2})", v1)
            m2 = re.fullmatch(r"(\d{2})-(\d{2})", v2)
            if not (m1 and m2):
                continue
            k1 = int(m1.group(1)) * 100 + int(m1.group(2))
            k2 = int(m2.group(1)) * 100 + int(m2.group(2))
            matched = (k1 <= mmdd <= k2) if k1 <= k2 else (mmdd >= k1 or mmdd <= k2)
            if matched:
                return outfit, note or f"日期条件规则（{v1}~{v2}）"
    return "", ""


def _prune_temp_cache(cache_dir: Path, max_age_sec: float = 48 * 3600.0) -> None:
    if not cache_dir.is_dir():
        return
    now = time.time()
    for p in cache_dir.iterdir():
        try:
            if p.is_file() and (now - p.stat().st_mtime) > max_age_sec:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def make_duo_collage(
    path1: Path,
    path2: Path,
    *,
    max_side: int = 1536,
    max_bytes: int = 2_000_000,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Path:
    """将两位角色的参考图按原比例无损上下拼合为单张 JPEG（节省图槽并兼容单图备用中转站）。"""
    p1 = Path(path1)
    p2 = Path(path2)
    if not p1.is_file() or not p2.is_file():
        raise FileNotFoundError("双人拼图参考文件不存在")

    cache_dir = get_studio_home(memory_home) / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    _prune_temp_cache(cache_dir)

    key_src = f"{p1.resolve()}|{p1.stat().st_mtime_ns}|{p2.resolve()}|{p2.stat().st_mtime_ns}|{max_side}|{max_bytes}"
    out_path = cache_dir / f"duo_{hashlib.sha1(key_src.encode('utf-8')).hexdigest()[:14]}.jpg"
    if out_path.is_file() and out_path.stat().st_size > 1024:
        return out_path

    def _load_panel(fp: Path, w_lim: int, h_lim: int) -> Image.Image:
        with Image.open(fp) as src:
            oriented = ImageOps.exif_transpose(src)
            has_alpha = "A" in oriented.getbands() or "transparency" in oriented.info
            panel = oriented.convert("RGBA" if has_alpha else "RGB")
            panel.thumbnail((w_lim, h_lim), Image.Resampling.LANCZOS)
            rgb = Image.new("RGB", panel.size, (255, 255, 255))
            if has_alpha:
                rgb.paste(panel, mask=panel.getchannel("A"))
            else:
                rgb.paste(panel)
            return rgb

    side = max(256, min(2048, int(max_side)))
    byte_cap = max(32_000, min(4_000_000, int(max_bytes)))
    upper = _load_panel(p1, side, side // 2)
    lower = _load_panel(p2, side, side - side // 2)
    gap = 8
    total_w = max(upper.width, lower.width)
    total_h = upper.height + lower.height + gap
    longest = max(total_w, total_h)
    target = longest

    while target >= 128:
        scale = target / float(longest)
        u_sz = (max(1, int(upper.width * scale)), max(1, int(upper.height * scale)))
        l_sz = (max(1, int(lower.width * scale)), max(1, int(lower.height * scale)))
        cw = max(u_sz[0], l_sz[0])
        ch = u_sz[1] + l_sz[1] + gap
        canvas = Image.new("RGB", (cw, ch), (255, 255, 255))
        canvas.paste(upper.resize(u_sz, Image.Resampling.LANCZOS), ((cw - u_sz[0]) // 2, 0))
        canvas.paste(lower.resize(l_sz, Image.Resampling.LANCZOS), ((cw - l_sz[0]) // 2, u_sz[1] + gap))
        for q in (90, 80, 68, 56, 44):
            buf = io.BytesIO()
            canvas.save(buf, format="JPEG", quality=q, optimize=True)
            if buf.tell() <= byte_cap:
                out_path.write_bytes(buf.getvalue())
                return out_path
        target = int(target * 0.78)
    raise ValueError("双人拼图无法压缩至目标体积以内")


def _make_head_crop(src_path: Path, memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    """当角色未单独上传头部特写但启用自动裁头时，安全裁剪上半部头像区域防换装串色。"""
    p = Path(src_path)
    cache_dir = get_studio_home(memory_home) / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key_src = f"headcrop|{p.resolve()}|{p.stat().st_mtime_ns}"
    out_path = cache_dir / f"head_{hashlib.sha1(key_src.encode('utf-8')).hexdigest()[:14]}.png"
    if out_path.is_file() and out_path.stat().st_size > 1024:
        return out_path
    with Image.open(p) as im:
        im = ImageOps.exif_transpose(im)
        w, h = im.size
        crop_h = max(128, int(h * 0.48))
        # 若是横版三视图（宽明显大于高），取最左主视图上部
        crop_w = int(w * 0.38) if (w > h * 1.35) else w
        cropped = im.crop((0, 0, crop_w, crop_h))
        cropped.save(out_path, format="PNG", optimize=True)
    return out_path


def _day_part_bucket(bj_hour: int) -> str:
    if 5 <= bj_hour <= 9:
        return "morning"
    if 10 <= bj_hour <= 13:
        return "noon"
    if 14 <= bj_hour <= 17:
        return "afternoon"
    if 18 <= bj_hour <= 21:
        return "evening"
    return "night"


def _photo_memory_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return get_studio_home(memory_home) / "photo_memory.jsonl"


def _record_photo_memory(record: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> None:
    """静默记录小汐刚拍过的照片事实，供后续聊天自然回忆（绝不刷尴尬说明文进聊天）。"""
    p = _photo_memory_path(memory_home)
    p.parent.mkdir(parents=True, exist_ok=True)
    with _STUDIO_LOCK:
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def get_recent_photo_memory(limit: int = 5, memory_home: str = DEFAULT_MEMORY_HOME) -> List[Dict[str, Any]]:
    p = _photo_memory_path(memory_home)
    if not p.is_file():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                rows.append(json.loads(ln))
            except Exception:
                continue
    except Exception:
        return []
    return list(reversed(rows[-max(1, limit):]))


def _match_entry_by_name_or_alias(
    entries: List[Dict[str, Any]],
    query: str,
    *,
    substring_in_text: bool = False,
) -> Optional[Dict[str, Any]]:
    q = str(query or "").strip()
    if not q:
        return None
    ql = q.lower()
    if not substring_in_text:
        for e in entries:
            if e["name"].lower() == ql or e["id"].lower() == ql:
                return e
        for e in entries:
            for al in e.get("aliases") or []:
                if str(al).lower() == ql:
                    return e
        for e in entries:
            if ql in e["name"].lower() or e["name"].lower() in ql:
                return e
        return None
    # 从自然语言 prompt 中匹配最长的条目名或别名
    best: Tuple[int, Optional[Dict[str, Any]]] = (0, None)
    for e in entries:
        cands = [e["name"]] + list(e.get("aliases") or [])
        for cand in cands:
            cs = str(cand or "").strip()
            if len(cs) >= 2 and cs.lower() in ql:
                if len(cs) > best[0]:
                    best = (len(cs), e)
    return best[1]


def _match_preset(
    preset_list: List[Dict[str, Any]],
    explicit: str,
    prompt_text: str,
    *,
    auto_match: bool = True,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """返回 (命中的预设对象, 自由文字覆盖)。"""
    exp = str(explicit or "").strip()
    if exp:
        el = exp.lower()
        for p in preset_list:
            if p.get("name", "").lower() == el or any(str(a).lower() == el for a in (p.get("aliases") or [])):
                return p, ""
        # 用户写了自由神态/动作短语（如"困倦带点撒娇"），原样透传
        return None, exp
    if not auto_match or not prompt_text:
        return None, ""
    pl = prompt_text.lower()
    best: Tuple[int, Optional[Dict[str, Any]]] = (0, None)
    for p in preset_list:
        for cand in [p.get("name", "")] + list(p.get("aliases") or []):
            cs = str(cand or "").strip()
            if len(cs) >= 2 and cs.lower() in pl:
                if len(cs) > best[0]:
                    best = (len(cs), p)
    return best[1], ""


def _pick_time_light(presets: Dict[str, List[Dict[str, Any]]], bj_hour: int, weather: str, is_outdoor: bool) -> Optional[Dict[str, Any]]:
    lights = presets.get("light") or []
    target_name = ""
    if RAIN_HINT_RE.search(weather or ""):
        target_name = "阴雨天"
    elif 6 <= bj_hour <= 9:
        target_name = "清晨柔光"
    elif 10 <= bj_hour <= 15:
        target_name = "午后暖阳"
    elif 16 <= bj_hour <= 18:
        target_name = "黄昏逆光"
    else:
        target_name = "霓虹夜景" if is_outdoor else "夜晚台灯"
    for p in lights:
        if p.get("name") == target_name:
            return p
    return None


def _append_bilingual_detail_lines(out_lines: List[str], ent: Dict[str, Any], cat: str, label: str = "外观") -> None:
    desc = str(ent.get("description") or "").strip()
    prompt_en = str(ent.get("promptEn") or "").strip()
    flines = _format_field_lines(cat, ent.get("fields") or {})
    if desc:
        out_lines.append(f"  {label}：{desc}")
    if prompt_en:
        out_lines.append(f"  英文视觉词：{prompt_en}")
    if flines:
        out_lines.append("  结构细节：" + "；".join(flines))


def compose_shot(
    prompt: str,
    *,
    characters: Optional[Sequence[str] | str] = None,
    outfit: str = "",
    hair: str = "",
    shoe: str = "",
    pose_asset: str = "",
    scene: str = "",
    props: Optional[Sequence[str] | str] = None,
    situation: str = "",
    expression: str = "",
    pose: str = "",
    shot: str = "",
    light: str = "",
    aspect: str = "",
    style_profile: str = "",
    extra_refs: Optional[Sequence[str]] = None,
    follow_pet_dress: Optional[bool] = None,
    use_continuity: Optional[bool] = None,
    scene_only: bool = False,
    head_only: Optional[bool] = None,
    duo_collage: Optional[bool] = None,
    remove_hat: bool = False,
    remove_outer: bool = False,
    cosplay_ref: str = "",
    cosplay_name: str = "",
    resolution: str = "",
    input_fidelity: str = "",
    background: str = "",
    output_format: str = "",
    source: str = "chat_auto",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """根据文字描述 + 预设 + 小汐实时状态 + 条件参考图引擎，智能拼装编号多参考图与最终结构化 Prompt（无网络请求，支持前端实时预览）。"""
    cfg = load_config(memory_home)
    presets = load_presets(memory_home)
    lib = list_library(memory_home)
    api_cfg = cfg.get("api") or {}
    comp = cfg.get("compose") or {}
    auto_match = bool(comp.get("autoMatch", True))
    max_refs = max(1, int(comp.get("maxRefs", 8) or 8))
    refs_per_char = max(1, int(comp.get("refsPerCharacter", 2) or 2))
    refs_per_other = max(1, int(comp.get("refsPerOther", 1) or 1))
    do_follow_pet = bool(comp.get("followPetDress", False)) if follow_pet_dress is None else bool(follow_pet_dress)
    cont_hours = float(comp.get("visualContinuityHours", 2.0) or 0.0)
    do_continuity = (cont_hours > 0) if use_continuity is None else bool(use_continuity)

    live = _read_live_xiaoxi_context(memory_home)
    clean_prompt = str(prompt or "").strip()
    notes: List[str] = []

    # 1) 角色解析（支持 scene_only 纯风景/非主角模式，不强塞小汐形象）
    char_list: List[Dict[str, Any]] = []
    if isinstance(characters, str):
        req_chars = [x.strip() for x in re.split(r"[,，、;；]+", characters) if x.strip()]
    elif isinstance(characters, (list, tuple)):
        req_chars = [str(x).strip() for x in characters if str(x).strip()]
    else:
        req_chars = []

    is_scene_only = bool(scene_only) or (
        len(req_chars) == 1 and req_chars[0].lower() in ("none", "scene", "无", "无角色", "空镜")
    )
    if is_scene_only:
        notes.append("纯场景/非主角绘图模式（scene）：不强塞小汐角色参考图")
    else:
        for rc in req_chars:
            found = _match_entry_by_name_or_alias(lib["characters"], rc)
            if found and all(c["id"] != found["id"] for c in char_list):
                char_list.append(found)

        if not char_list:
            if SEVEN_HEAD_HINT_RE.search(clean_prompt):
                c7 = _match_entry_by_name_or_alias(lib["characters"], "大肥鱼")
                if c7:
                    char_list.append(c7)
                    notes.append("按语境自动切换：大肥鱼（七头身正常比例）")
            if not char_list:
                def_c = _match_entry_by_name_or_alias(lib["characters"], str(cfg.get("defaultCharacter") or "大肥鱼Q版"))
                if def_c:
                    char_list.append(def_c)
                elif lib["characters"]:
                    char_list.append(lib["characters"][0])
            if "缇娅" in clean_prompt or "提亚" in clean_prompt:
                tia = _match_entry_by_name_or_alias(lib["characters"], "缇娅")
                if tia and all(c["id"] != tia["id"] for c in char_list):
                    char_list.append(tia)
                    notes.append("检测到合照对象：缇娅")

    primary_char = char_list[0] if char_list else None

    # 2) 五维预设匹配 + 姿势素材优先解析
    sit_p, sit_free = _match_preset(presets["situation"], situation, clean_prompt, auto_match=auto_match)
    exp_p, exp_free = _match_preset(presets["expression"], expression, clean_prompt, auto_match=auto_match)
    pose_ent = _match_entry_by_name_or_alias(lib["poses"], pose_asset) if pose_asset else None
    if not pose_ent and pose:
        pose_ent = _match_entry_by_name_or_alias(lib["poses"], pose)
    pose_p, pose_free = (None, "") if pose_ent else _match_preset(presets["pose"], pose, clean_prompt, auto_match=auto_match)
    shot_p, shot_free = _match_preset(presets["shot"], shot, clean_prompt, auto_match=auto_match)
    light_p, light_free = _match_preset(presets["light"], light, clean_prompt, auto_match=auto_match)

    # 动作优先级覆写：做饭/吃饭/睡觉/打游戏等强行为自动顶替默认自拍手势，防止手势叠加穿帮
    sit_name_now = str(sit_p.get("name") or "") if sit_p else str(sit_free or "")
    strong_activity = (
        bool(comp.get("actionOverridePose", True))
        and not pose_ent
        and not str(pose or "").strip()
        and has_strong_activity_action(clean_prompt, sit_name_now)
    )
    if strong_activity and pose_p:
        notes.append(f"动作优先级覆写：画面活动动作顶替默认姿势「{pose_p['name']}」")
        pose_p = None

    hair_ent = _match_entry_by_name_or_alias(lib["hairs"], hair) if hair else None
    shoe_ent = _match_entry_by_name_or_alias(lib["shoes"], shoe) if shoe else None

    # Clawra 双模式自拍路由（纯场景模式不套自拍镜头）
    if not is_scene_only and not shot_p and not shot_free:
        if MIRROR_HINT_RE.search(clean_prompt):
            shot_p, _ = _match_preset(presets["shot"], "对镜自拍", "", auto_match=False)
            if shot_p:
                notes.append("Clawra 镜头路由：对镜自拍（展示穿搭）")
        elif source in ("chat_auto", "proactive", "qzone", "bili_dynamic", "master_cmd") or "自拍" in clean_prompt:
            shot_p, _ = _match_preset(presets["shot"], "自拍", "", auto_match=False)

    # 3) 场景解析 + 视觉状态 TTL 衔接（场景 4 小时 TTL，姿势/表情 30 分钟 TTL 不跨久污染）
    ttl_state = get_active_visual_state(cfg, memory_home=memory_home) if do_continuity else {}
    scene_ent = _match_entry_by_name_or_alias(lib["scenes"], scene) if scene else None
    if not scene_ent and auto_match:
        scene_ent = _match_entry_by_name_or_alias(lib["scenes"], clean_prompt, substring_in_text=True)
    if not scene_ent and sit_p and sit_p.get("scene"):
        scene_ent = _match_entry_by_name_or_alias(lib["scenes"], str(sit_p.get("scene")))
    is_outdoor = bool(
        OUTDOOR_HINT_RE.search(clean_prompt)
        or (scene_ent and any(t in ("户外", "街景", "公园") for t in scene_ent.get("tags") or []))
        or (sit_p and sit_p.get("name") == "外出")
    )
    if not scene_ent and not is_outdoor and any(w in clean_prompt for w in ("电脑", "屏幕", "小屋", "书桌", "打游戏", "写代码", "熬夜")):
        scene_ent = _match_entry_by_name_or_alias(lib["scenes"], "深海小屋")
    if not scene_ent and not is_outdoor and not scene and ttl_state.get("scene"):
        prev_sc = _match_entry_by_name_or_alias(lib["scenes"], str(ttl_state["scene"]["value"]))
        if prev_sc and not any(t in ("户外", "街景", "公园") for t in prev_sc.get("tags") or []):
            scene_ent = prev_sc
            notes.append(f"视觉状态 TTL（{ttl_state['scene']['ageMin']}m/{int(ttl_state['scene']['ttlMin'])}m）：沿用场景「{prev_sc['name']}」")

    # 4) 光线兜底 + 深夜光线强守卫（22:00–05:00 防止深夜自拍窗外大白天穿帮）
    if not light_p and not light_free:
        if sit_p and sit_p.get("light"):
            light_p, _ = _match_preset(presets["light"], str(sit_p.get("light")), "", auto_match=False)
        if not light_p:
            light_p = _pick_time_light(presets, live["bj_hour"], f"{live['weather']} {clean_prompt}", is_outdoor)
            if light_p:
                notes.append(f"按北京时间 {live['bj_hour']:02d} 时匹配光线：{light_p['name']}")
    night_guard_on = bool(comp.get("nightLightGuard", True)) and is_night_light_guard_active(
        live["bj_hour"], clean_prompt, light_explicit=bool(light), is_outdoor=is_outdoor
    )
    if night_guard_on:
        notes.append(f"深夜光线强守卫生效（{live['bj_hour']:02d} 时：锁定夜色与暖光）")

    # 5) 服装解析（显式 > 文案提及 > 2h 连拍 > 条件规则(气温/日期) > 情境穿搭 > 桌宠穿搭 > 角色默认）
    outfit_ent = None
    outfit_reason = ""
    has_cosplay = bool(str(cosplay_ref or "").strip() and Path(str(cosplay_ref)).is_file())
    if not is_scene_only and not has_cosplay:
        outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], outfit) if outfit else None
        outfit_reason = "显式指定" if outfit_ent else ""
        if not outfit_ent and auto_match:
            outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], clean_prompt, substring_in_text=True)
            if outfit_ent:
                outfit_reason = "文案提及"

        recent_rec = _get_recent_done_selfie(memory_home, max_age_hours=cont_hours) if do_continuity else None
        if not outfit_ent and recent_rec and not (sit_p and sit_p.get("name") in ("睡前", "刚睡醒")):
            prev_out = str((recent_rec.get("resolved") or {}).get("outfit") or "").strip()
            if prev_out:
                outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], prev_out)
                if outfit_ent:
                    outfit_reason = "沿用近2小时连拍穿搭"
                    notes.append(f"Pawtrait 连续性：沿用刚拍过的穿搭「{outfit_ent['name']}」")

        if not outfit_ent and comp.get("conditionRules"):
            cond_out, cond_reason = evaluate_condition_rules(
                comp.get("conditionRules") or [],
                temp_c=live.get("temp_c"),
                bj_month=int(live["bj_month"]),
                bj_day=int(live["bj_day"]),
            )
            if cond_out:
                outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], cond_out)
                if outfit_ent:
                    outfit_reason = cond_reason
                    notes.append(f"条件参考图命中：{outfit_ent['name']}（{cond_reason}）")

        if not outfit_ent and sit_p:
            sit_name = str(sit_p.get("name") or "")
            if sit_name == "外出" and (live["bj_month"] in (11, 12, 1, 2) or WINTER_HINT_RE.search(clean_prompt)):
                outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], "猫咪奶昔冬装")
                if outfit_ent:
                    outfit_reason = "冬季外出默认"
            if not outfit_ent and primary_char:
                so_map = primary_char.get("situationOutfits") or {}
                if so_map.get(sit_name):
                    outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], str(so_map[sit_name]))
                    if outfit_ent:
                        outfit_reason = f"角色情境穿搭({sit_name})"
            if not outfit_ent and sit_p.get("outfit"):
                outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], str(sit_p.get("outfit")))
                if outfit_ent:
                    outfit_reason = f"情境默认({sit_name})"

        if not outfit_ent and do_follow_pet and live["pet_outfit_mapped"]:
            outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], live["pet_outfit_mapped"])
            if outfit_ent:
                outfit_reason = f"跟随桌宠穿搭({live['pet_outfit_raw']})"
                notes.append(f"按开关同步桌宠穿搭：{outfit_ent['name']}")

        if not outfit_ent and comp.get("useDefaultOutfit", True) and primary_char and primary_char.get("defaultOutfit"):
            outfit_ent = _match_entry_by_name_or_alias(lib["outfits"], str(primary_char["defaultOutfit"]))
            if outfit_ent:
                outfit_reason = "角色默认服装"

    # 可摘帽 / 可脱外套指令检测
    eff_remove_hat = bool(remove_hat or REMOVE_HAT_RE.search(clean_prompt))
    eff_remove_outer = bool(remove_outer or REMOVE_OUTER_RE.search(clean_prompt))

    # 6) 道具解析
    prop_list: List[Dict[str, Any]] = []
    if isinstance(props, str):
        req_props = [x.strip() for x in re.split(r"[,，、;；]+", props) if x.strip()]
    elif isinstance(props, (list, tuple)):
        req_props = [str(x).strip() for x in props if str(x).strip()]
    else:
        req_props = []
    for rp in req_props:
        pe = _match_entry_by_name_or_alias(lib["props"], rp)
        if pe and all(x["id"] != pe["id"] for x in prop_list):
            prop_list.append(pe)
    if not prop_list and auto_match:
        for pe in lib["props"]:
            if _match_entry_by_name_or_alias([pe], clean_prompt, substring_in_text=True):
                prop_list.append(pe)

    # 7) 画风解耦
    eff_profile = str(style_profile or "").strip().lower()
    if eff_profile not in ("chibi", "anime"):
        eff_profile = str(primary_char.get("styleProfile") if primary_char else "anime").lower()
        if eff_profile not in ("chibi", "anime"):
            eff_profile = "chibi" if not is_scene_only else "anime"
    style_profiles = comp.get("styleProfiles") or {}
    style_prompt = str(style_profiles.get(eff_profile) or style_profiles.get("chibi") or "").strip()

    # 8) 条件切换判定：夜间睡房素颜 + 换装仅传头部参考图防串色 + 双人本地拼图
    scene_name_for_rule = scene_ent["name"] if scene_ent else str(scene or "")
    bare_face_wanted = (
        not is_scene_only
        and bool(comp.get("bareFaceNight", True))
        and is_bare_face_active(
            live["bj_hour"], sit_name_now, scene_name_for_rule, clean_prompt,
            is_outdoor=is_outdoor, is_cosplay=has_cosplay,
        )
    )
    outfit_changing = bool(
        has_cosplay
        or outfit
        or (outfit_ent and outfit_reason in ("显式指定", "文案提及", "冬季外出默认", "沿用近2小时连拍穿搭") or (outfit_ent and primary_char and outfit_ent["name"] != primary_char.get("defaultOutfit")))
    )
    eff_head_only = (
        False if is_scene_only else (
            bool(head_only)
            if head_only is not None
            else bool(comp.get("headOnlyOnOutfitChange", True) and (outfit_changing or has_cosplay))
        )
    )

    # 9) 收集有序参考图清单（硬排位：姿势素材图紧随主角色身份之后，绝不被服装挤掉）
    ref_items: List[Dict[str, Any]] = []
    text_only_blocks: List[str] = []
    ref_desc_lines: List[str] = []
    char_names_str = "、".join(f"「{c['name']}」" for c in char_list) or "主角"
    bare_face_applied = False
    head_only_applied = False
    duo_collage_used = False
    duo_collage_pair: Optional[Tuple[str, str]] = None

    def _pick_char_primary_path(c_ent: Dict[str, Any]) -> Tuple[Optional[Path], str]:
        """挑选角色最合适的单张主参考图（按素颜/头图防串色/标准封面优先级）。"""
        nonlocal bare_face_applied, head_only_applied
        if bare_face_wanted and c_ent.get("bareFaceImage"):
            bp = resolve_asset_file("characters", c_ent["id"], c_ent["bareFaceImage"], memory_home=memory_home)
            if bp:
                bare_face_applied = True
                return bp, "素颜参考图"
        if eff_head_only:
            if c_ent.get("headImage"):
                hp = resolve_asset_file("characters", c_ent["id"], c_ent["headImage"], memory_home=memory_home)
                if hp:
                    head_only_applied = True
                    return hp, "头部特写参考图"
            elif comp.get("headOnlyAutoCrop", False):
                imgs = list(c_ent.get("images") or [])
                if imgs:
                    fp = resolve_asset_file("characters", c_ent["id"], imgs[0], memory_home=memory_home)
                    if fp:
                        try:
                            cp = _make_head_crop(fp, memory_home=memory_home)
                            head_only_applied = True
                            return cp, "自动裁剪头部参考图"
                        except Exception:
                            pass
        imgs = list(c_ent.get("images") or [])
        for im_name in imgs:
            fp = resolve_asset_file("characters", c_ent["id"], im_name, memory_home=memory_home)
            if fp:
                return fp, "身份参考图"
        return None, ""

    def _add_entry_refs(ent: Dict[str, Any], cat: str, max_n: int, *, prefer_files: Optional[Sequence[str]] = None) -> Tuple[int, int]:
        """返回 (起始1-based编号, 结束1-based编号)，0 表示无参考图。"""
        imgs = list(prefer_files) if prefer_files else list(ent.get("images") or [])
        if cat != "characters" and imgs and not prefer_files:
            sheet_imgs = [im for im in imgs if _is_sheet_filename(im)]
            if sheet_imgs:
                imgs = sheet_imgs + [im for im in imgs if im not in sheet_imgs]
        picked: List[Path] = []
        for im_name in imgs:
            if len(picked) >= max_n or (len(ref_items) + len(picked)) >= max_refs:
                break
            p = resolve_asset_file(cat, ent["id"], im_name, memory_home=memory_home)
            if p:
                picked.append(p)
        if not picked:
            return 0, 0
        start_idx = len(ref_items) + 1
        for p in picked:
            ref_items.append({
                "kind": "entry",
                "category": cat,
                "id": ent["id"],
                "name": ent["name"],
                "file": p.name,
                "path": str(p),
            })
        return start_idx, len(ref_items)

    # 9.1 角色参考图（含双人本地拼图单槽模式 + 夜间素颜 + 换装仅传头图）
    if not is_scene_only and char_list:
        if len(char_list) == 2:
            p1, _ = _pick_char_primary_path(char_list[0])
            p2, _ = _pick_char_primary_path(char_list[1])
            if p1 and p2:
                duo_collage_pair = (str(p1), str(p2))
            want_collage = (
                duo_collage is True
                or (
                    duo_collage is None
                    and bool(comp.get("autoDuoCollage", True))
                    and (max_refs <= 3 or (len(char_list) * refs_per_char + (1 if outfit_ent else 0) + (1 if pose_ent else 0) + (1 if scene_ent else 0) > max_refs))
                )
            )
            if want_collage and p1 and p2:
                try:
                    cpath = make_duo_collage(p1, p2, memory_home=memory_home)
                    duo_collage_used = True
                    ref_items.append({
                        "kind": "collage",
                        "category": "characters",
                        "id": f"{char_list[0]['id']}+{char_list[1]['id']}",
                        "name": f"双人拼图({char_list[0]['name']}+{char_list[1]['name']})",
                        "file": cpath.name,
                        "path": str(cpath),
                    })
                    idx_now = len(ref_items)
                    ref_desc_lines.append(
                        f"图{idx_now}：上下拼合的双人身份参考图——上方为「{char_list[0]['name']}」、下方为「{char_list[1]['name']}」。"
                        "请在同一自然画面中画出两人同框互动，严格保持两人各自独立的脸型、发色、发型与特征，绝不互换或融合，绝不画成上下分格拼图。"
                    )
                    notes.append(f"本地双人上下拼图生效（省出参考图槽位）：{char_list[0]['name']} + {char_list[1]['name']}")
                except Exception as exc:
                    log.warning("生成双人拼图失败，回退分开上传: %s", exc)

        if not duo_collage_used:
            # 若存在姿势素材图且 max_refs 紧张，限制每位角色最多 1 张以保住姿势图位于图 2
            eff_char_slots = 1 if (pose_ent and max_refs <= 3) else refs_per_char
            for c in char_list:
                # 优先检查夜间素颜 / 换装仅传头图
                if bare_face_wanted and c.get("bareFaceImage"):
                    s_i, e_i = _add_entry_refs(c, "characters", 1, prefer_files=[c["bareFaceImage"]])
                    if s_i:
                        bare_face_applied = True
                        notes.append(f"夜间睡房自动切换素颜参考图：{c['name']} ({c['bareFaceImage']})")
                        ref_desc_lines.append(
                            f"图{s_i}：人物「{c['name']}」夜间素颜参考图——只用来确定素颜五官与自然发型，完全忽略原图姿势与背景。"
                        )
                        _append_bilingual_detail_lines(ref_desc_lines, c, "characters", "外观")
                        continue

                if eff_head_only:
                    if c.get("headImage"):
                        s_i, e_i = _add_entry_refs(c, "characters", 1, prefer_files=[c["headImage"]])
                        if s_i:
                            head_only_applied = True
                            notes.append(f"换装防串色：人物「{c['name']}」仅传头部特写参考图 ({c['headImage']})")
                            ref_desc_lines.append(
                                f"图{s_i}：人物「{c['name']}」头部特写参考图——仅用来锁脸、瞳色与标志特征，绝不沿用其原图衣物，衣服严格按下方新服饰生成。"
                            )
                            _append_bilingual_detail_lines(ref_desc_lines, c, "characters", "外观")
                            continue
                    elif (head_only is True or comp.get("headOnlyAutoCrop", False)) and c.get("images"):
                        cand_fn = c.get("singleRefImage") or next(
                            (fn for fn in c.get("images") or [] if "front" in fn.lower() or "正面" in fn),
                            c["images"][0],
                        )
                        fp = resolve_asset_file("characters", c["id"], cand_fn, memory_home=memory_home)
                        if fp and len(ref_items) < max_refs:
                            try:
                                cp = _make_head_crop(fp, memory_home=memory_home)
                                head_only_applied = True
                                ref_items.append({
                                    "kind": "headcrop",
                                    "category": "characters",
                                    "id": c["id"],
                                    "name": f"{c['name']}(头图裁剪)",
                                    "file": cp.name,
                                    "path": str(cp),
                                })
                                idx_now = len(ref_items)
                                notes.append(f"换装防串色：人物「{c['name']}」自动裁剪头部参考图")
                                ref_desc_lines.append(
                                    f"图{idx_now}：人物「{c['name']}」头部裁剪参考图——仅用来锁脸与标志特征，绝不串用原图旧衣服。"
                                )
                                _append_bilingual_detail_lines(ref_desc_lines, c, "characters", "外观")
                                continue
                            except Exception:
                                pass

                s_i, e_i = _add_entry_refs(c, "characters", eff_char_slots)
                hair_clause = (
                    "脸型五官、瞳色、体型比例和标志性特征（发型改用下方指定的发型素材）"
                    if hair_ent
                    else "脸型五官、发型发色、瞳色、体型比例和标志性特征"
                )
                anti_bleed_clause = (
                    "严格忽略人物参考图原本穿着的旧衣服、领口与配色，完全换穿下方指定新服装；"
                    if (outfit_changing or has_cosplay)
                    else ""
                )
                if s_i:
                    idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
                    ref_desc_lines.append(
                        f"{idx_lbl}：人物「{c['name']}」——只用来确定长相：{hair_clause}。"
                        f"{anti_bleed_clause}参考图里的姿势、表情、视角和背景都不要照搬。"
                    )
                    _append_bilingual_detail_lines(ref_desc_lines, c, "characters", "外观")
                else:
                    text_only_blocks.append(f"人物「{c['name']}」：{c.get('description') or ''}")

    # 9.2 姿势素材图硬排位（紧跟角色身份图之后，确保永远不被低槽位站点截断）
    if pose_ent:
        s_i, e_i = _add_entry_refs(pose_ent, "poses", refs_per_other)
        if s_i:
            idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
            ref_desc_lines.append(
                f"{idx_lbl}：姿势素材「{pose_ent['name']}」——严格参考该人偶/线稿图的身体姿态、重心、四肢角度与机位构图，但必须画成{char_names_str}本人，绝不要画成灰色人偶或纯线稿，也不要添加人偶之外的手持杂物。"
            )
            _append_bilingual_detail_lines(ref_desc_lines, pose_ent, "poses", "姿势")
            notes.append(f"姿势硬排位锁定：图{s_i} ({pose_ent['name']})")
        else:
            extra_en = f"；{pose_ent['promptEn']}" if pose_ent.get("promptEn") else ""
            text_only_blocks.append(f"姿势素材「{pose_ent['name']}」：{pose_ent.get('description') or ''}{extra_en}")

    # 9.3 Cosplay 服装参考图（若有）
    if has_cosplay and len(ref_items) < max_refs:
        cp = Path(str(cosplay_ref))
        ref_items.append({
            "kind": "cosplay",
            "category": "cosplay",
            "id": _safe_name(cosplay_name or cp.stem) or "cosplay",
            "name": f"Cos参考({cosplay_name or cp.stem})",
            "file": cp.name,
            "path": str(cp),
        })
        idx_now = len(ref_items)
        ref_desc_lines.append(
            f"图{idx_now}：Cosplay 角色「{cosplay_name or cp.stem}」服装与造型参考图——请让{char_names_str}穿着图中角色的服装、配饰与细节进行 Cosplay，"
            "但脸型、瞳色、呆毛/鲸鱼耳鳍等核心身份特征仍严格保持为角色本人，不要替换成别人。"
        )
        notes.append(f"Cosplay 服装参考图已绑定：图{idx_now} ({cosplay_name or cp.name})")

    # 9.4 发型 / 服饰 / 鞋履 / 场景 / 道具 / 附加图
    if hair_ent:
        s_i, e_i = _add_entry_refs(hair_ent, "hairs", refs_per_other)
        if s_i:
            idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
            ref_desc_lines.append(
                f"{idx_lbl}：发型「{hair_ent['name']}」——按此发型素材为{char_names_str}造型（长度、刘海、分缝、层次与发色质感），忽略人台头本身。"
            )
            _append_bilingual_detail_lines(ref_desc_lines, hair_ent, "hairs", "发型")
        else:
            extra_en = f"；{hair_ent['promptEn']}" if hair_ent.get("promptEn") else ""
            text_only_blocks.append(f"发型「{hair_ent['name']}」：{hair_ent.get('description') or ''}{extra_en}")

    if outfit_ent:
        s_i, e_i = _add_entry_refs(outfit_ent, "outfits", refs_per_other)
        shoe_note = (
            "；鞋履按下方【鞋履替换】更换，服装本体款式、颜色和细节保持不变"
            if shoe_ent
            else "；若图内含配套鞋袜则一并保留"
        )
        if s_i:
            idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
            ref_desc_lines.append(
                f"{idx_lbl}：服饰「{outfit_ent['name']}」——只参考服装设计（廓形、层次、面料、配色与细节），穿在{char_names_str}身上并随动作自然起褶变形{shoe_note}。忽略隐形/素体人台。"
            )
            _append_bilingual_detail_lines(ref_desc_lines, outfit_ent, "outfits", "外观")
        else:
            extra_en = f"；{outfit_ent['promptEn']}" if outfit_ent.get("promptEn") else ""
            text_only_blocks.append(f"服饰「{outfit_ent['name']}」：{outfit_ent.get('description') or ''}{extra_en}")

    if shoe_ent:
        s_i, e_i = _add_entry_refs(shoe_ent, "shoes", refs_per_other)
        if s_i:
            idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
            ref_desc_lines.append(
                f"{idx_lbl}：鞋履替换「{shoe_ent['name']}」——严格用这双鞋替换服装自带的鞋子，服装本体保持完全不变。"
            )
            _append_bilingual_detail_lines(ref_desc_lines, shoe_ent, "shoes", "鞋履")
        else:
            extra_en = f"；{shoe_ent['promptEn']}" if shoe_ent.get("promptEn") else ""
            text_only_blocks.append(f"鞋履替换「{shoe_ent['name']}」：用这双鞋替换服装自带的鞋——{shoe_ent.get('description') or ''}{extra_en}；服装本体不变。")

    if scene_ent:
        s_i, e_i = _add_entry_refs(scene_ent, "scenes", refs_per_other)
        if s_i:
            idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
            ref_desc_lines.append(f"{idx_lbl}：场景「{scene_ent['name']}」——参考环境布局、家具风格与色彩氛围。")
            _append_bilingual_detail_lines(ref_desc_lines, scene_ent, "scenes", "描述")
        else:
            text_only_blocks.append(f"场景「{scene_ent['name']}」：{scene_ent.get('description') or ''}")

    for pe in prop_list:
        s_i, e_i = _add_entry_refs(pe, "props", refs_per_other)
        if s_i:
            idx_lbl = f"图{s_i}" if s_i == e_i else f"图{s_i}–{e_i}"
            ref_desc_lines.append(f"{idx_lbl}：道具「{pe['name']}」——自然融入画面互动。")
            _append_bilingual_detail_lines(ref_desc_lines, pe, "props", "描述")
        else:
            text_only_blocks.append(f"道具「{pe['name']}」：{pe.get('description') or ''}")

    for idx_ex, ex_path in enumerate(extra_refs or [], 1):
        if len(ref_items) >= max_refs:
            break
        ep = Path(str(ex_path))
        if ep.is_file():
            ref_items.append({
                "kind": "extra",
                "category": "extra",
                "id": f"extra_{idx_ex}",
                "name": ep.name,
                "file": ep.name,
                "path": str(ep),
            })
            ref_desc_lines.append(f"图{len(ref_items)}：附加参考图（{ep.name}）——按画面描述自然参考。")

    # 10) 组装结构化 finalPrompt
    blocks: List[str] = []
    if style_prompt:
        blocks.append(f"【画风】{style_prompt}")
    blocks.append(f"【画面】{clean_prompt}")
    if sit_p:
        blocks.append(f"【情境】{sit_p['name']}：{sit_p.get('prompt') or ''}")
    elif sit_free:
        blocks.append(f"【情境】{sit_free}")
    if exp_p:
        blocks.append(f"【神态】{exp_p.get('prompt') or exp_p['name']}")
    elif exp_free:
        blocks.append(f"【神态】{exp_free}")
    if pose_ent:
        pose_parts = [p for p in (pose_ent.get("description"), pose_ent.get("promptEn")) if p]
        blocks.append(f"【动作与机位】{pose_ent['name']}" + (f"：{'；'.join(pose_parts)}" if pose_parts else ""))
    elif strong_activity:
        blocks.append("【动作优先】画面中正在进行的核心日常活动动作优先于默认自拍手势，请自然呈现该动作状态，不要强行叠加比耶/剪刀手等冲突摆拍手势。")
    elif pose_p:
        blocks.append(f"【动作】{pose_p.get('prompt') or pose_p['name']}")
    elif pose_free:
        blocks.append(f"【动作】{pose_free}")
    if shot_p:
        blocks.append(f"【镜头】{shot_p.get('prompt') or shot_p['name']}")
    elif shot_free:
        blocks.append(f"【镜头】{shot_free}")
    if light_p:
        blocks.append(f"【光线氛围】{light_p.get('prompt') or light_p['name']}")
    elif light_free:
        blocks.append(f"【光线氛围】{light_free}")

    if night_guard_on:
        if is_outdoor:
            blocks.append("【深夜光线硬约束】当前为真实夜晚时段，天空必须为深色夜空与夜灯/霓虹照明，绝对不能出现白天日光或蓝天白云。")
        else:
            blocks.append("【深夜光线硬约束】当前为深夜时段，窗外必须是真实夜色（绝不能出现白天的日光或蓝天），室内仅以柔和暖色台灯/床头灯/屏幕微光照明。")

    if not is_scene_only:
        adj_lines: List[str] = []
        if eff_remove_hat:
            adj_lines.append("摘掉帽子，不戴任何头帽，保持角色原本发型完整自然")
            notes.append("着装微调：摘掉帽子")
        if eff_remove_outer:
            adj_lines.append("脱掉外套/披肩/大衣，自然露出里面完整得体的内搭服装")
            notes.append("着装微调：脱掉外套")
        if adj_lines:
            blocks.append("【着装微调】" + "；".join(adj_lines) + "。")

        is_cozy_indoor = bool(sit_p and sit_p.get("name") in ("睡前", "刚睡醒")) or any(
            w in clean_prompt for w in ("被窝", "床上", "睡衣", "赤脚", "光脚", "拖鞋")
        )
        if shoe_ent:
            shoe_parts = [p for p in (shoe_ent.get("description"), shoe_ent.get("promptEn")) if p]
            blocks.append(
                f"【鞋履替换】用「{shoe_ent['name']}」替换服装自带的鞋子（{'；'.join(shoe_parts) or shoe_ent['name']}）；"
                "服装本体的款式、版型、颜色和细节保持完全不变。"
            )
        elif outfit_ent:
            if not is_cozy_indoor:
                blocks.append(
                    "【鞋履】如果服装素材自带鞋履，保留它；如果服装素材未露出鞋子，则搭配与整套服装协调的简洁日常鞋；不要无故赤足或只画袜子。"
                )
        elif not has_cosplay:
            if not is_cozy_indoor:
                blocks.append(
                    "【着装兜底】保持服装完整得体（绝不穿内衣或裸露），并搭配与造型协调的简洁日常鞋，不要赤足。"
                )

        trait_lines = [f"{c['name']}：{c['traits']}" for c in char_list if c.get("traits")]
        if trait_lines:
            blocks.append("【人物神态特点】\n" + "\n".join(trait_lines))

    if ref_desc_lines:
        blocks.append("【参考图说明（按上传顺序编号）】\n" + "\n".join(ref_desc_lines))
    if text_only_blocks:
        blocks.append("【没有参考图、只按文字描述的元素】\n" + "\n".join(text_only_blocks))

    if is_scene_only:
        blocks.append(
            "要求：画一张全新的单幅完整插画/场景画面，不强行加入小汐角色，严格按【画面】描述构图、光影与细节，无水印无拼贴。"
        )
    else:
        pose_rule = (
            "姿势、动作与机位严格按上面的姿势素材图与【动作与机位】执行；"
            if pose_ent
            else "姿势、动作、手势、朝向一律按上面的【画面】【情境】【神态】【动作】【镜头】【光线氛围】重新安排，不要沿用人物参考图里的站姿或白底；"
        )
        blocks.append(
            "要求：画一张全新的单幅完整画面，绝不要把参考图拼贴、并排、分格或作为画中画放进去。"
            "人物参考图只负责「长得像」：脸、呆毛、鲸鱼耳鳍与尾巴、体型比例必须一致；服装款式与配色按服饰参考图还原。"
            f"{pose_rule}背景与光线按设定重新绘制，两者冲突时以文字为准。"
        )

    eff_aspect = str(aspect or "").strip()
    if eff_aspect not in ASPECT_RATIO_PAIR:
        eff_aspect = "3:4" if (shot_p and shot_p.get("name") in ("对镜自拍", "全身")) else str(api_cfg.get("defaultAspect") or "1:1")
    if eff_aspect not in ASPECT_RATIO_PAIR:
        eff_aspect = "1:1"

    eff_model = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()
    eff_res = str(resolution or api_cfg.get("resolution") or "standard").strip().lower()
    eff_size = compute_image_size(eff_model, eff_aspect, eff_res)
    eff_fidelity = str(input_fidelity or api_cfg.get("inputFidelity") or "").strip().lower()
    eff_bg = str(background or api_cfg.get("background") or "").strip().lower()
    eff_fmt = str(output_format or api_cfg.get("outputFormat") or "").strip().lower()

    return {
        "finalPrompt": "\n\n".join(blocks),
        "aspect": eff_aspect,
        "resolution": eff_res,
        "size": eff_size,
        "styleProfile": eff_profile,
        "refs": ref_items,
        "notes": notes,
        "sceneOnly": is_scene_only,
        "headOnly": head_only_applied,
        "bareFace": bare_face_applied,
        "duoCollageUsed": duo_collage_used,
        "duoCollagePair": list(duo_collage_pair) if duo_collage_pair else [],
        "nativeOptions": {
            "inputFidelity": eff_fidelity,
            "background": eff_bg,
            "outputFormat": eff_fmt,
            "resolution": eff_res,
        },
        "resolved": {
            "characters": [c["name"] for c in char_list],
            "outfit": outfit_ent["name"] if outfit_ent else (f"Cos:{cosplay_name}" if has_cosplay else ""),
            "outfitReason": outfit_reason or ("Cosplay 确认参考" if has_cosplay else ""),
            "hair": hair_ent["name"] if hair_ent else "",
            "shoe": shoe_ent["name"] if shoe_ent else "",
            "poseAsset": pose_ent["name"] if pose_ent else "",
            "scene": scene_ent["name"] if scene_ent else "",
            "props": [p["name"] for p in prop_list],
            "situation": sit_p["name"] if sit_p else sit_free,
            "expression": exp_p["name"] if exp_p else exp_free,
            "pose": pose_ent["name"] if pose_ent else (pose_p["name"] if pose_p else pose_free),
            "shot": shot_p["name"] if shot_p else shot_free,
            "light": light_p["name"] if light_p else light_free,
            "bjHour": live["bj_hour"],
            "tempC": live.get("temp_c"),
            "petOutfitRaw": live["pet_outfit_raw"],
            "sceneOnly": is_scene_only,
            "headOnly": head_only_applied,
            "bareFace": bare_face_applied,
            "nightLightGuard": night_guard_on,
            "duoCollage": duo_collage_used,
            "removeHat": eff_remove_hat,
            "removeOuter": eff_remove_outer,
        },
    }


# ==============================================================================
# 5. HTTP 多图上传生图客户端（OpenAI-Images + Gemini 备用）
# ==============================================================================

def _build_multipart(
    fields: List[Tuple[str, str]],
    files: List[Tuple[str, str, bytes, str]],
) -> Tuple[bytes, str]:
    boundary = "----XiaoXiImageStudio" + "".join(random.choices(string.ascii_letters + string.digits, k=16))
    buf = io.BytesIO()
    for name, val in fields:
        buf.write(f"--{boundary}\r\n".encode("utf-8"))
        buf.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        buf.write(str(val).encode("utf-8"))
        buf.write(b"\r\n")
    for field_name, fname, data, ctype in files:
        safe_fn = fname.replace('"', "_")
        buf.write(f"--{boundary}\r\n".encode("utf-8"))
        buf.write(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'.encode("utf-8")
        )
        buf.write(f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"))
        buf.write(data)
        buf.write(b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode("utf-8"))
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def _prepare_ref_upload_bytes(
    path: Path,
    max_side: int = 1536,
    max_kb: int = 3500,
) -> Tuple[str, bytes, str]:
    """按目标站点体积与边长上限压缩参考图（PNG/JPEG），避免中转站超时、拒收或转存转义失败。"""
    raw = path.read_bytes()
    ext = path.suffix.lower()
    byte_limit = max(32 * 1024, int(max_kb or 3500) * 1024)
    side_limit = max(256, int(max_side or 1536))

    with Image.open(io.BytesIO(raw)) as probe:
        orig_max_edge = max(probe.size)
    if len(raw) <= byte_limit and orig_max_edge <= side_limit and ext in (".png", ".jpg", ".jpeg"):
        ctype = "image/png" if ext == ".png" else "image/jpeg"
        return path.name, raw, ctype

    with Image.open(io.BytesIO(raw)) as src:
        im = ImageOps.exif_transpose(src)
        if max(im.size) > side_limit:
            im.thumbnail((side_limit, side_limit), Image.Resampling.LANCZOS)
        # 若原图带透明通道且目标体积充裕（>= 800KB），先尝试 PNG
        if im.mode in ("RGBA", "LA") and byte_limit >= 800 * 1024:
            out_png = io.BytesIO()
            im.save(out_png, format="PNG", optimize=True)
            if out_png.tell() <= byte_limit:
                return path.stem + ".png", out_png.getvalue(), "image/png"

        # 展平为白底 RGB，按质量与边长阶梯压到 byte_limit 以内
        if im.mode in ("RGBA", "LA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, (255, 255, 255))
            rgb.paste(rgba, mask=rgba.getchannel("A"))
        else:
            rgb = im.convert("RGB")

        cur = rgb
        for _step in range(5):
            for q in (92, 82, 72, 60, 48):
                out_jpg = io.BytesIO()
                cur.save(out_jpg, format="JPEG", quality=q, optimize=True)
                if out_jpg.tell() <= byte_limit:
                    return path.stem + ".jpg", out_jpg.getvalue(), "image/jpeg"
            nw = max(256, int(cur.width * 0.78))
            nh = max(256, int(cur.height * 0.78))
            if (nw, nh) == cur.size:
                break
            cur = cur.resize((nw, nh), Image.Resampling.LANCZOS)
        out_last = io.BytesIO()
        cur.save(out_last, format="JPEG", quality=44, optimize=True)
        return path.stem + ".jpg", out_last.getvalue(), "image/jpeg"


def _get_live_proxy_url() -> str:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled or 0) == 1 and str(server or "").strip():
                pu = str(server).strip()
                return pu if "://" in pu else f"http://{pu}"
        except Exception:
            pass
    return str(os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or "").strip()


def _is_ip_public(ip_obj: Any) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return not (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _is_public_http_url(url: str) -> Tuple[bool, str]:
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except Exception as exc:
        return False, f"URL 解析失败: {exc}"
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"仅允许 http/https 协议: {scheme!r}"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "URL 缺少主机名"
    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith((".localhost", ".local", ".internal")):
        return False, f"禁止访问内网/本机主机: {host}"
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return False, "URL 端口非法"
    try:
        ip_lit = ipaddress.ip_address(host.strip("[]"))
        if not _is_ip_public(ip_lit):
            return False, f"禁止访问非公网 IP: {host}"
        return True, ""
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception as exc:
        return False, f"DNS 解析失败 ({host}): {exc}"
    if not infos:
        return False, f"DNS 无解析结果: {host}"
    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            return False, f"无效解析地址: {addr}"
        if not _is_ip_public(ip_obj):
            return False, f"禁止访问解析到内网/环回的域名 ({host} -> {addr})"
    return True, ""


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, str(newurl or ""))
        ok, reason = _is_public_http_url(resolved)
        if not ok:
            raise urllib.error.URLError(f"重定向目标被 SSRF 防护拦截: {reason}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _should_fallback_to_proxy(exc: BaseException, *, is_post: bool) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return False
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return False
    if "timed out" in str(exc).lower() or "timed out" in str(reason).lower():
        return False
    if isinstance(reason, (ConnectionRefusedError, socket.gaierror, ssl.SSLError)):
        return True
    connect_errnos = (errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH, 10061, 10065, 10051, 11001, 11002, 11004)
    err_no = getattr(reason, "errno", None)
    win_err = getattr(reason, "winerror", None)
    if err_no in connect_errnos or win_err in connect_errnos:
        return True
    if not is_post and isinstance(reason, ConnectionError):
        return True
    return False


def _http_open(req: urllib.request.Request, timeout: float) -> Tuple[int, bytes]:
    """优先直连（多数国内中转站直连最快）；仅在握手/连接/DNS 阶段失败时回退代理，绝不在 POST 读超时后重发。"""
    is_post = (req.get_method() or "GET").upper() == "POST"
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with direct.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as he:
        return int(he.code), he.read()
    except Exception as direct_exc:
        if not _should_fallback_to_proxy(direct_exc, is_post=is_post):
            raise direct_exc
        proxy_url = _get_live_proxy_url()
        if not proxy_url:
            raise direct_exc
        proxied = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        try:
            with proxied.open(req, timeout=timeout) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as he:
            return int(he.code), he.read()


def _http_open_public_image(
    req: urllib.request.Request,
    timeout: float,
    max_bytes: int = _MAX_EXT_IMAGE_BYTES,
) -> Tuple[int, bytes]:
    """带公网 SSRF 校验（含重定向每一跳）与体积上限的外部图片下载。"""
    ok, reason = _is_public_http_url(req.full_url)
    if not ok:
        raise ValueError(f"SSRF 防护拦截: {reason}")
    is_post = (req.get_method() or "GET").upper() == "POST"

    def _read_capped(resp: Any) -> Tuple[int, bytes]:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f"图片体积超过 {max_bytes // (1024 * 1024)}MB 限制")
        return int(resp.status), data

    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafePublicRedirectHandler())
    try:
        with direct.open(req, timeout=timeout) as resp:
            return _read_capped(resp)
    except urllib.error.HTTPError as he:
        return int(he.code), he.read(65536)
    except ValueError:
        raise
    except Exception as direct_exc:
        if "SSRF" in str(direct_exc) or not _should_fallback_to_proxy(direct_exc, is_post=is_post):
            raise direct_exc
        proxy_url = _get_live_proxy_url()
        if not proxy_url:
            raise direct_exc
        proxied = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
            _SafePublicRedirectHandler(),
        )
        try:
            with proxied.open(req, timeout=timeout) as resp:
                return _read_capped(resp)
        except urllib.error.HTTPError as he:
            return int(he.code), he.read(65536)


def _extract_image_from_openai_response(obj: Dict[str, Any], timeout: float) -> Tuple[Optional[bytes], str]:
    data_arr = obj.get("data")
    if not isinstance(data_arr, list) or not data_arr:
        return None, "接口未返回图片数据"
    first = data_arr[0] if isinstance(data_arr[0], dict) else {}
    b64 = first.get("b64_json") or first.get("b64")
    if b64:
        try:
            return base64.b64decode(b64), ""
        except Exception as exc:
            return None, f"base64 解码失败: {exc}"
    url = str(first.get("url") or "").strip()
    if url:
        req = urllib.request.Request(url, headers={"User-Agent": "XiaoXiImageStudio/1.0"})
        try:
            status, raw = _http_open_public_image(req, timeout=min(90.0, timeout), max_bytes=_MAX_EXT_IMAGE_BYTES)
        except Exception as exc:
            return None, f"下载返回图片 URL 失败: {exc}"
        if 200 <= status < 300 and len(raw) > 512:
            return raw, ""
        return None, f"下载返回图片 URL 失败 (HTTP {status})"
    return None, "响应中既无 b64_json 也无 url"


def _sleep_cancelable(seconds: float, cancel_event: Optional[threading.Event] = None) -> bool:
    """可随时被取消打断的休眠；返回 True 表示被取消。"""
    if seconds <= 0:
        return bool(cancel_event and cancel_event.is_set())
    if cancel_event is None:
        time.sleep(seconds)
        return False
    return bool(cancel_event.wait(timeout=seconds))


def _wait_min_gap(min_gap_sec: float, cancel_event: Optional[threading.Event] = None) -> bool:
    """跨请求最小间隔保护，避免短时间连轰触发中转站限流；返回 True 表示等待期间被取消。"""
    global _LAST_UPSTREAM_TS
    gap = max(0.0, min(30.0, float(min_gap_sec or 0.0)))
    if gap <= 0:
        return bool(cancel_event and cancel_event.is_set())
    with _UPSTREAM_GAP_LOCK:
        now = time.monotonic()
        wait = gap - (now - _LAST_UPSTREAM_TS) if _LAST_UPSTREAM_TS > 0 else 0.0
        if wait > 0:
            if _sleep_cancelable(wait, cancel_event):
                return True
        _LAST_UPSTREAM_TS = time.monotonic()
    return bool(cancel_event and cancel_event.is_set())


def _is_quota_error(status: int, err_msg: str) -> bool:
    s = str(err_msg or "").lower()
    if status == 402:
        return True
    for kw in ("balance_insufficient", "insufficient", "quota", "余额", "no credit", "credit_grants", "billing", "out of credit"):
        if kw in s:
            return True
    return False


def _is_auth_error(status: int, err_msg: str) -> bool:
    s = str(err_msg or "").lower()
    return status == 401 or "invalid_api_key" in s or "incorrect api key" in s or "unauthorized" in s


def _is_rate_limit_error(status: int, err_msg: str) -> bool:
    s = str(err_msg or "").lower()
    if status == 429:
        return True
    for kw in ("rate limit", "rate_limit", "too many requests", "temporarily unavailable", "rpm", "qps"):
        if kw in s:
            return True
    return False


def _is_size_error(status: int, err_msg: str) -> bool:
    if status != 400:
        return False
    s = str(err_msg or "").lower()
    return any(kw in s for kw in ("invalid size", "unsupported size", "size", "dimension", "resolution", "1024x1024"))


def _is_multipart_field_error(status: int, err_msg: str) -> bool:
    if status != 400:
        return False
    s = str(err_msg or "").lower()
    return "image[]" in s or ("unexpected field" in s and "image" in s) or ("missing" in s and "'image'" in s)


def _is_hard_param_or_policy_error(status: int, err_msg: str) -> bool:
    if status not in (400, 403):
        return False
    s = str(err_msg or "").lower()
    # 中转站常见的伪 400/403 偶发抽风必须允许重试，绝不当成硬错
    if any(kw in s for kw in ("upstream_request_rejected", "upstream", "try again", "overloaded", "busy", "timeout", "gateway")):
        return False
    return any(kw in s for kw in ("safety", "content_policy", "moderation", "invalid_request_error", "model_not_found", "does not exist"))


def _is_transient_relay_error(status: int, err_msg: str) -> bool:
    if status in (0, 408, 425, 500, 502, 503, 504):
        return True
    if status in (400, 403):
        if _is_quota_error(status, err_msg) or _is_auth_error(status, err_msg):
            return False
        if _is_hard_param_or_policy_error(status, err_msg):
            return False
        return True
    return False


def _parse_api_error_message(raw: bytes) -> str:
    err_msg = raw.decode("utf-8", errors="replace")[:320]
    try:
        ej = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(ej.get("error"), dict):
            err_msg = str(ej["error"].get("message") or ej["error"].get("code") or err_msg)
        elif ej.get("message"):
            err_msg = str(ej["message"])
    except Exception:
        pass
    return err_msg[:260]


def _build_openai_site_plan(api_cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成 OpenAI 兼容站点 × 模型降级链：主站（模型链）→ 副站（单次/独立 maxRefs）。"""
    plan: List[Dict[str, Any]] = []
    base1 = str(api_cfg.get("baseUrl") or "").strip().rstrip("/")
    key1 = str(api_cfg.get("apiKey") or "").strip()
    mdl1 = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()
    raw_fb = api_cfg.get("modelFallback") or []
    if isinstance(raw_fb, str):
        fb_list = [x.strip() for x in re.split(r"[,，、\n\s]+", raw_fb) if x.strip()]
    elif isinstance(raw_fb, list):
        fb_list = [str(x).strip() for x in raw_fb if str(x).strip()]
    else:
        fb_list = []

    models1 = [mdl1] + [m for m in fb_list if m and m != mdl1]
    if base1 and key1:
        for idx, m in enumerate(models1):
            plan.append({
                "kind": "primary",
                "baseUrl": base1,
                "apiKey": key1,
                "model": m,
                "maxRefs": max(1, int(api_cfg.get("primaryMaxRefs") or 16)),
                "multipartField": str(api_cfg.get("multipartField") or "auto").strip().lower(),
                "refMaxSide": int(api_cfg.get("refMaxSide") or 1536),
                "refMaxKB": int(api_cfg.get("refMaxKB") or 3500),
                "maxAttempts": 3 if idx == 0 else 2,
            })

    base2 = str(api_cfg.get("backupBaseUrl") or "").strip().rstrip("/")
    key2 = str(api_cfg.get("backupApiKey") or "").strip()
    mdl2 = str(api_cfg.get("backupModel") or "").strip() or mdl1
    if api_cfg.get("backupEnabled", True) and base2 and key2:
        plan.append({
            "kind": "backup",
            "baseUrl": base2,
            "apiKey": key2,
            "model": mdl2,
            "maxRefs": max(1, int(api_cfg.get("backupMaxRefs") or 1)),
            "multipartField": str(api_cfg.get("backupMultipartField") or "auto").strip().lower(),
            "refMaxSide": int(api_cfg.get("backupRefMaxSide") or 1024),
            "refMaxKB": int(api_cfg.get("backupRefMaxKB") or 600),
            "maxAttempts": 2,
        })
    return plan


def _call_openai_images(
    final_prompt: str,
    ref_paths: List[Path],
    api_cfg: Dict[str, Any],
    *,
    size: str = "1024x1024",
    aspect: str = "1:1",
    scene_only: bool = False,
    duo_collage_pair: Optional[Sequence[str]] = None,
    input_fidelity: str = "",
    background: str = "",
    output_format: str = "",
    cancel_event: Optional[threading.Event] = None,
    meta_out: Optional[Dict[str, Any]] = None,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Tuple[Optional[bytes], str]:
    """OpenAI 兼容付费多图编辑/生成客户端（主副站容灾 + 模型降级链 + 400/403 抽风重试 + 402 余额精准识别 + gpt-image-2 原生参数）。"""
    plan = _build_openai_site_plan(api_cfg)
    if not plan:
        if not str(api_cfg.get("baseUrl") or "").strip():
            return None, "未配置生图 API baseUrl"
        return None, "未配置生图 API Key，请在观察舱「自拍工作室 -> 设置」中填写"

    quality = str(api_cfg.get("quality") or "").strip()
    timeout = float(api_cfg.get("timeoutSec", 240) or 240)
    min_gap_sec = float(api_cfg.get("minGapSec", 2.0) or 0.0)
    allow_text_fallback = bool(api_cfg.get("allowTextOnlyFallback", False))
    eff_fidelity = str(input_fidelity or api_cfg.get("inputFidelity") or "").strip().lower()
    eff_bg = str(background or api_cfg.get("background") or "").strip().lower()
    eff_fmt = str(output_format or api_cfg.get("outputFormat") or "").strip().lower()
    std_size = standard_fallback_size(aspect)

    dead_sites = set()
    quota_hits = 0
    tried_targets = 0
    last_err = ""
    backoff_seq = (3.0, 7.0, 14.0)

    for target in plan:
        if cancel_event and cancel_event.is_set():
            if meta_out is not None:
                meta_out["cancelled"] = True
            return None, "任务已取消"

        base_url = target["baseUrl"]
        if base_url in dead_sites:
            continue

        api_key = target["apiKey"]
        model = target["model"]
        site_max_refs = int(target["maxRefs"])
        site_field_mode = target["multipartField"]
        ref_max_side = int(target["refMaxSide"])
        ref_max_kb = int(target["refMaxKB"])
        max_attempts = int(target["maxAttempts"])
        is_gpt_image = model.lower().startswith(("gpt-image", "chatgpt-image"))

        # 为当前站点适配参考图张数（例如单图副站自动拼双人合照或保留主身份图）
        site_refs = list(ref_paths or [])
        if len(site_refs) > site_max_refs:
            if site_max_refs == 1 and duo_collage_pair and len(duo_collage_pair) == 2:
                try:
                    cpath = make_duo_collage(
                        Path(duo_collage_pair[0]),
                        Path(duo_collage_pair[1]),
                        max_side=ref_max_side,
                        max_bytes=ref_max_kb * 1024,
                        memory_home=memory_home,
                    )
                    site_refs = [cpath]
                except Exception:
                    site_refs = site_refs[:1]
            else:
                site_refs = site_refs[:site_max_refs]

        headers_base = {
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "XiaoXiImageStudio/2.0",
        }
        cur_size = size
        size_degraded = False
        field_flipped = False
        use_text_only = (not site_refs)

        # 铁律：非纯场景且本来有角色参考图，若参考图不可用绝不静默降级纯文生图
        if not site_refs and not scene_only and not allow_text_fallback and ref_paths:
            return None, "角色参考图不可用，已禁止降级为纯文生图（防止画成陌生人）"

        tried_targets += 1
        attempt = 0
        while attempt < max_attempts:
            attempt += 1
            if cancel_event and cancel_event.is_set():
                if meta_out is not None:
                    meta_out["cancelled"] = True
                return None, "任务已取消"

            if _wait_min_gap(min_gap_sec, cancel_event):
                if meta_out is not None:
                    meta_out["cancelled"] = True
                return None, "任务已取消"

            if site_refs and not use_text_only:
                endpoint = f"{base_url}/images/edits"
                fields: List[Tuple[str, str]] = [
                    ("model", model),
                    ("prompt", final_prompt),
                    ("size", cur_size),
                    ("n", "1"),
                ]
                if quality:
                    fields.append(("quality", quality))
                if is_gpt_image:
                    if eff_fidelity in ("high", "low"):
                        fields.append(("input_fidelity", eff_fidelity))
                    if eff_bg in ("auto", "transparent", "opaque"):
                        fields.append(("background", eff_bg))
                    if eff_fmt in ("png", "jpeg", "webp"):
                        fields.append(("output_format", eff_fmt))

                if site_field_mode == "image":
                    field_name = "image"
                elif site_field_mode == "image[]":
                    field_name = "image[]"
                else:
                    field_name = "image[]" if len(site_refs) > 1 else "image"
                if field_flipped:
                    field_name = "image" if field_name == "image[]" else "image[]"

                files: List[Tuple[str, str, bytes, str]] = []
                for idx_r, rp in enumerate(site_refs, 1):
                    try:
                        fname, fbytes, ctype = _prepare_ref_upload_bytes(rp, max_side=ref_max_side, max_kb=ref_max_kb)
                        files.append((field_name, f"ref_{idx_r}_{fname}", fbytes, ctype))
                    except Exception as exc:
                        if idx_r == 1 and not scene_only:
                            return None, f"主身份参考图读取失败（{rp.name}），禁止仅用附属图生成: {exc}"
                        log.warning("📸 可选参考图读取失败，已跳过 %s: %s", rp.name, exc)
                if not files:
                    return None, "所有参考图均不可读，已中止生图"
                body, content_type = _build_multipart(fields, files)
                req = urllib.request.Request(
                    endpoint,
                    data=body,
                    headers={**headers_base, "Content-Type": content_type},
                    method="POST",
                )
            else:
                endpoint = f"{base_url}/images/generations"
                payload: Dict[str, Any] = {
                    "model": model,
                    "prompt": final_prompt,
                    "size": cur_size,
                    "n": 1,
                }
                if quality:
                    payload["quality"] = quality
                if is_gpt_image:
                    if eff_bg in ("auto", "transparent", "opaque"):
                        payload["background"] = eff_bg
                    if eff_fmt in ("png", "jpeg", "webp"):
                        payload["output_format"] = eff_fmt
                else:
                    payload["response_format"] = "b64_json"
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={**headers_base, "Content-Type": "application/json"},
                    method="POST",
                )

            try:
                status, raw = _http_open(req, timeout=timeout)
            except Exception as exc:
                last_err = f"请求失败：{exc}"
                if attempt < max_attempts:
                    if _sleep_cancelable(backoff_seq[min(attempt - 1, len(backoff_seq) - 1)], cancel_event):
                        if meta_out is not None:
                            meta_out["cancelled"] = True
                        return None, "任务已取消"
                    continue
                break

            if 200 <= status < 300:
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception as exc:
                    last_err = f"接口返回非 JSON ({exc})"
                    break
                img_bytes, ext_err = _extract_image_from_openai_response(obj, timeout)
                if img_bytes:
                    if meta_out is not None:
                        meta_out.update({
                            "site": target["kind"],
                            "baseUrl": base_url,
                            "model": model,
                            "sizeUsed": cur_size,
                            "refCountSent": len(site_refs) if not use_text_only else 0,
                            "sizeDegraded": size_degraded,
                            "attempts": attempt,
                        })
                    return img_bytes, ""
                last_err = ext_err
                break

            err_msg = _parse_api_error_message(raw)
            last_err = f"HTTP {status}：{err_msg[:220]}"

            # 1) 真余额不足：立刻放弃当前站点，不再无效重试（有副站则切副站）
            if _is_quota_error(status, err_msg):
                quota_hits += 1
                dead_sites.add(base_url)
                log.warning("📸 生图站点额度/余额不足 [%s | %s]: %s", target["kind"], model, err_msg[:120])
                break

            # 2) API Key 失效：跳过当前站点
            if _is_auth_error(status, err_msg):
                dead_sites.add(base_url)
                log.warning("📸 生图站点鉴权失败 [%s | %s]: %s", target["kind"], model, err_msg[:120])
                break

            # 3) 站点限流 429：标记死站直接切备用站，防止猛打被封
            if _is_rate_limit_error(status, err_msg):
                dead_sites.add(base_url)
                log.warning("📸 生图站点限流，跳过本站 [%s | %s]: %s", target["kind"], model, err_msg[:120])
                break

            # 4) 高分 2K/4K 尺寸被中转站拒收：自动降回标准尺寸重试一次
            if not size_degraded and cur_size != std_size and _is_size_error(status, err_msg):
                log.info("📸 站点不支持 %s，自动降级标准尺寸 %s 重试 (%s)", cur_size, std_size, model)
                cur_size = std_size
                size_degraded = True
                attempt -= 1
                continue

            # 5) 多图字段名 image[] vs image 兼容自动切换重试一次
            if not field_flipped and site_refs and not use_text_only and len(site_refs) > 1 and _is_multipart_field_error(status, err_msg):
                log.info("📸 站点拒收当前多图字段名，自动切换 image[]/image 重试 (%s)", model)
                field_flipped = True
                attempt -= 1
                continue

            # 6) 编辑端点不支持（404/405/422）：默认严禁退回纯文生图，除非显式允许
            if status in (404, 405, 422) and site_refs and not use_text_only:
                if allow_text_fallback or scene_only:
                    log.warning("📸 /images/edits 返回 HTTP %d，已允许退回 /images/generations", status)
                    use_text_only = True
                    attempt -= 1
                    continue
                log.warning("📸 /images/edits 返回 HTTP %d，严格禁止丢参考图退回纯文生图", status)
                break

            # 7) 中转站偶发 400/403 (upstream_request_rejected) 或 5xx 退避重试
            if _is_transient_relay_error(status, err_msg) and attempt < max_attempts:
                wait_s = backoff_seq[min(attempt - 1, len(backoff_seq) - 1)]
                log.warning("📸 生图偶发异常 [%s/%s 第%d次 HTTP %d]，%.0fs 后重试: %s", target["kind"], model, attempt, status, wait_s, err_msg[:100])
                if _sleep_cancelable(wait_s, cancel_event):
                    if meta_out is not None:
                        meta_out["cancelled"] = True
                    return None, "任务已取消"
                continue
            break

    if meta_out is not None and quota_hits > 0 and quota_hits >= len({t["baseUrl"] for t in plan}):
        meta_out["quota_exceeded"] = True
    return None, last_err or "所有生图站点与备选模型均调用失败"


def _call_gemini_image(
    final_prompt: str,
    ref_paths: List[Path],
    api_cfg: Dict[str, Any],
) -> Tuple[Optional[bytes], str]:
    """备用通道：官方 Google Gemini Image 多图参考生图。"""
    api_key = str(api_cfg.get("apiKey") or "").strip()
    if not api_key:
        try:
            main_cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
            api_key = str(main_cfg.get("gemini_api_key") or "").strip()
        except Exception:
            pass
    if not api_key:
        return None, "未配置 Gemini API Key"
    model = str(api_cfg.get("model") or "gemini-3.1-flash-image").strip()
    proxy_url = _get_live_proxy_url()
    if proxy_url:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ[k] = proxy_url
    try:
        from google import genai
        from google.genai import types

        contents: List[Any] = []
        for rp in ref_paths:
            contents.append(Image.open(rp).convert("RGB"))
        contents.append(final_prompt)
        client = genai.Client(api_key=api_key, http_options={"timeout": 90000})
        resp = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(response_modalities=["IMAGE", "TEXT"]),
        )
        for cand in (getattr(resp, "candidates", None) or []):
            for part in (getattr(getattr(cand, "content", None), "parts", None) or []):
                inl = getattr(part, "inline_data", None)
                if inl and getattr(inl, "data", None):
                    return bytes(inl.data), ""
        return None, "Gemini 未返回图片数据"
    except Exception as exc:
        return None, f"Gemini 生图异常：{exc}"


def _vlm_self_check(image_path: Path, prompt: str, resolved: Dict[str, Any]) -> Tuple[bool, str]:
    """可选轻量 VLM 自审门（走本地免费 agy ACP 小模型，默认关闭）：检查是否把参考图拼贴成多格或严重崩坏。"""
    try:
        from agy_acp_client import run_agy_oneshot_sync
        from gemini_api_client import load_local_config

        lcfg = load_local_config()
        check_prompt = (
            "请快速质检这张刚生成的二次元自拍/日常插画。\n"
            f"目标角色：{', '.join(resolved.get('characters') or ['小汐'])}；目标服饰：{resolved.get('outfit') or '默认'}；目标画面：{prompt[:160]}\n"
            "只检查硬伤：\n"
            "1) 是否把参考图错误拼贴成了多宫格、画中画或三视图白底站桩？\n"
            "2) 人物五官、肢体或发色/虎鲸耳鳍是否严重崩坏缺失？\n"
            '严格只输出一行 JSON：{"pass": true或false, "reason": "若不通过写一句简短修正提示(<=40字)，通过留空"}'
        )
        res = run_agy_oneshot_sync(
            check_prompt,
            lcfg,
            tier="small",
            expect_json=True,
            extra_media_paths=[str(image_path)],
            source="image_studio_check",
            note="自拍工作室质检",
            timeout_sec=35.0,
            lane="oneshot",
        )
        m = re.search(r"\{[\s\S]*\}", str(res.get("text") or ""))
        if not m:
            return True, ""
        obj = json.loads(m.group(0))
        ok = bool(obj.get("pass", True))
        return ok, str(obj.get("reason") or "").strip()
    except Exception as exc:
        log.debug("VLM 自审跳过: %s", exc)
        return True, ""


# ==============================================================================
# 6. 主入口：预检 / 去重 / 取消 / 补发 / 诊断 / Cosplay 会话 / 生成主流程
# ==============================================================================

def register_cancel_event(job_id: str) -> threading.Event:
    ev = threading.Event()
    with _CANCEL_LOCK:
        _CANCEL_EVENTS[str(job_id)] = ev
        if len(_CANCEL_EVENTS) > 64:
            for k in list(_CANCEL_EVENTS.keys())[:-64]:
                _CANCEL_EVENTS.pop(k, None)
    return ev


def cancel_generation(job_id: str = "") -> Dict[str, Any]:
    """取消指定或全部进行中的生图任务（阻止重试/备用站/质检重拍与聊天发送）。"""
    cancelled: List[str] = []
    with _CANCEL_LOCK:
        if job_id:
            ev = _CANCEL_EVENTS.get(str(job_id))
            if ev is not None:
                ev.set()
                cancelled.append(str(job_id))
        else:
            for jid, ev in list(_CANCEL_EVENTS.items()):
                if not ev.is_set():
                    ev.set()
                    cancelled.append(jid)
    return {"ok": True, "cancelled": cancelled, "count": len(cancelled)}


def is_job_cancelled(job_id: str) -> bool:
    with _CANCEL_LOCK:
        ev = _CANCEL_EVENTS.get(str(job_id))
        return bool(ev and ev.is_set())


def _release_cancel_event(job_id: str) -> None:
    with _CANCEL_LOCK:
        _CANCEL_EVENTS.pop(str(job_id), None)


def _request_fingerprint(plan: Dict[str, Any], prompt: str, extra_refs: Optional[Sequence[str]] = None) -> str:
    rv = plan.get("resolved") or {}
    key_obj = {
        "p": re.sub(r"\s+", " ", str(prompt or "").strip().lower()),
        "chars": rv.get("characters") or [],
        "outfit": rv.get("outfit") or "",
        "hair": rv.get("hair") or "",
        "shoe": rv.get("shoe") or "",
        "pose": rv.get("poseAsset") or rv.get("pose") or "",
        "scene": rv.get("scene") or "",
        "aspect": plan.get("aspect") or "",
        "size": plan.get("size") or "",
        "sceneOnly": bool(plan.get("sceneOnly")),
        "headOnly": bool(plan.get("headOnly")),
        "extra": [str(x) for x in (extra_refs or [])],
    }
    return hashlib.sha1(json.dumps(key_obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:20]


def preflight_check(
    prompt: str,
    *,
    plan: Optional[Dict[str, Any]] = None,
    source: str = "ui",
    enforce_policy: bool = True,
    pose_asset: str = "",
    scene_only: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """付费生图同步前置预检：校验策略、站点凭证、参考图可读性与槽位约束，绝不先答应后失败。"""
    cfg = load_config(memory_home)
    errors: List[str] = []
    warnings: List[str] = []

    if enforce_policy:
        ok_pol, pol_err = check_policy_budget(source, cfg=cfg, memory_home=memory_home)
        if not ok_pol:
            return {
                "ok": False,
                "blocked_by_policy": True,
                "errors": [pol_err],
                "error": pol_err,
                "warnings": [],
            }

    if not str(prompt or "").strip():
        errors.append("画面描述不能为空")

    api_cfg = cfg.get("api") or {}
    provider = str(api_cfg.get("provider") or "openai-images").strip().lower()
    active_sites: List[Dict[str, Any]] = []
    if provider == "gemini-image":
        if not str(api_cfg.get("apiKey") or "").strip():
            errors.append("未配置 Gemini Image API Key")
    else:
        active_sites = _build_openai_site_plan(api_cfg)
        if not active_sites:
            errors.append("未配置可用的 OpenAI 兼容生图站点（请填写 Base URL 与 API Key）")

    ref_paths: List[Path] = []
    if plan is not None:
        is_scene = bool(plan.get("sceneOnly") or scene_only)
        for r in plan.get("refs") or []:
            rp = Path(str(r.get("path") or ""))
            if not rp.is_file() or rp.stat().st_size < 64:
                errors.append(f"参考图文件缺失或损坏：{r.get('name') or rp.name}")
            else:
                ref_paths.append(rp)
        if not is_scene and not ref_paths and not bool(api_cfg.get("allowTextOnlyFallback", False)):
            errors.append("当前角色缺少可用身份参考图，且已开启「禁止退回纯文生图」保护")
        if pose_asset and active_sites:
            max_supported = max(int(s.get("maxRefs") or 1) for s in active_sites)
            if max_supported < 2:
                errors.append("使用姿势参考图需要生图站点支持至少 2 张参考图")
        if not is_scene and len(ref_paths) > 1 and active_sites and all(int(s.get("maxRefs") or 1) < len(ref_paths) for s in active_sites):
            warnings.append(f"当前已选 {len(ref_paths)} 张参考图，超出单站上限时将自动截断或拼图")

    return {
        "ok": len(errors) == 0,
        "blocked_by_policy": False,
        "errors": errors,
        "error": "；".join(errors),
        "warnings": warnings,
        "provider": provider,
        "activeSiteCount": len({s["baseUrl"] for s in active_sites}) if active_sites else (1 if provider == "gemini-image" else 0),
        "model": str(api_cfg.get("model") or "gpt-image-2.6-flare"),
        "size": str((plan or {}).get("size") or ""),
        "refCount": len(ref_paths),
    }


def generate_image(
    prompt: str,
    *,
    characters: Optional[Sequence[str] | str] = None,
    outfit: str = "",
    hair: str = "",
    shoe: str = "",
    pose_asset: str = "",
    scene: str = "",
    props: Optional[Sequence[str] | str] = None,
    situation: str = "",
    expression: str = "",
    pose: str = "",
    shot: str = "",
    light: str = "",
    aspect: str = "",
    style_profile: str = "",
    caption: str = "",
    extra_refs: Optional[Sequence[str]] = None,
    follow_pet_dress: Optional[bool] = None,
    use_continuity: Optional[bool] = None,
    scene_only: bool = False,
    head_only: Optional[bool] = None,
    duo_collage: Optional[bool] = None,
    remove_hat: bool = False,
    remove_outer: bool = False,
    cosplay_ref: str = "",
    cosplay_name: str = "",
    resolution: str = "",
    input_fidelity: str = "",
    background: str = "",
    output_format: str = "",
    allow_duplicate: bool = False,
    job_id: str = "",
    cancel_event: Optional[threading.Event] = None,
    source: str = "ui",
    enforce_policy: bool = True,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """完整出图主流程：预检 -> 智能编排 -> 原子去重 -> 多站容灾生图 -> 可选 VLM 自审 -> 时效复核 -> 落盘 + 视觉 TTL + 静默记忆。"""
    cfg = load_config(memory_home)
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        return {"ok": False, "error": "画面描述不能为空"}

    plan = compose_shot(
        clean_prompt,
        characters=characters,
        outfit=outfit,
        hair=hair,
        shoe=shoe,
        pose_asset=pose_asset,
        scene=scene,
        props=props,
        situation=situation,
        expression=expression,
        pose=pose,
        shot=shot,
        light=light,
        aspect=aspect,
        style_profile=style_profile,
        extra_refs=extra_refs,
        follow_pet_dress=follow_pet_dress,
        use_continuity=use_continuity,
        scene_only=scene_only,
        head_only=head_only,
        duo_collage=duo_collage,
        remove_hat=remove_hat,
        remove_outer=remove_outer,
        cosplay_ref=cosplay_ref,
        cosplay_name=cosplay_name,
        resolution=resolution,
        input_fidelity=input_fidelity,
        background=background,
        output_format=output_format,
        source=source,
        memory_home=memory_home,
    )

    pf = preflight_check(
        clean_prompt,
        plan=plan,
        source=source,
        enforce_policy=enforce_policy,
        pose_asset=pose_asset,
        scene_only=bool(plan.get("sceneOnly")),
        memory_home=memory_home,
    )
    if not pf.get("ok"):
        return {
            "ok": False,
            "error": pf.get("error") or "生图预检未通过",
            "blocked_by_policy": bool(pf.get("blocked_by_policy")),
            "preflight": pf,
        }

    # 原子去重防手抖双扣（允许同款重拍显式传 allow_duplicate=True）
    fp = _request_fingerprint(plan, clean_prompt, extra_refs)
    inflight_entry: Optional[Dict[str, Any]] = None
    wait_existing: Optional[Dict[str, Any]] = None
    now_mono = time.monotonic()
    if not allow_duplicate:
        with _DEDUP_LOCK:
            for rk, rv in list(_RECENT_DEDUP.items()):
                if now_mono - float(rv.get("ts") or 0) > 12.0:
                    _RECENT_DEDUP.pop(rk, None)
            recent_hit = _RECENT_DEDUP.get(fp)
            if recent_hit and isinstance(recent_hit.get("result"), dict):
                dup_res = dict(recent_hit["result"])
                dup_res["deduplicated"] = True
                log.info("📸 命中 12s 去重防双扣，复用刚生成的原图: %s", dup_res.get("id"))
                return dup_res
            if fp in _INFLIGHT_DEDUP:
                wait_existing = _INFLIGHT_DEDUP[fp]
            else:
                inflight_entry = {"event": threading.Event(), "result": None, "job_id": job_id or ""}
                _INFLIGHT_DEDUP[fp] = inflight_entry

    if wait_existing is not None:
        log.info("📸 检测到相同生图请求正在执行，合并等待防扣双份钱…")
        wait_existing["event"].wait(timeout=float((cfg.get("api") or {}).get("timeoutSec", 240) or 240) + 15.0)
        res_ex = wait_existing.get("result")
        if isinstance(res_ex, dict):
            dup_res = dict(res_ex)
            dup_res["deduplicated"] = True
            return dup_res
        return {"ok": False, "error": "合并等待的同款生图任务未返回结果"}

    api_cfg = cfg.get("api") or {}
    out_cfg = cfg.get("output") or {}
    provider = str(api_cfg.get("provider") or "openai-images").strip().lower()
    model = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()
    ref_paths = [Path(r["path"]) for r in plan["refs"] if r.get("path") and Path(r["path"]).is_file()]
    job_id = str(job_id or "").strip() or _rand_id("img")
    cancel_ev = cancel_event or register_cancel_event(job_id)
    if inflight_entry is not None:
        inflight_entry["job_id"] = job_id

    now_dt = _bj_now()
    start_day_part = _day_part_bucket(now_dt.hour)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    now_ts = time.time()

    _append_history(
        {
            "id": job_id,
            "at": now_iso,
            "ts": round(now_ts, 3),
            "source": source,
            "status": "running",
            "prompt": clean_prompt,
            "caption": str(caption or "").strip(),
            "finalPrompt": plan["finalPrompt"],
            "aspect": plan["aspect"],
            "resolution": plan.get("resolution") or "standard",
            "size": plan["size"],
            "styleProfile": plan["styleProfile"],
            "provider": provider,
            "model": model,
            "refs": [{k: v for k, v in r.items() if k != "path"} for r in plan["refs"]],
            "resolved": plan["resolved"],
            "notes": plan["notes"],
        },
        memory_home=memory_home,
    )

    final_ret: Dict[str, Any] = {"ok": False, "id": job_id, "error": "未知异常"}
    try:
        t0 = time.time()
        self_check_on = bool(out_cfg.get("selfCheck", False))
        cur_prompt = plan["finalPrompt"]
        img_bytes: Optional[bytes] = None
        first_img_bytes: Optional[bytes] = None
        err = ""
        retried_by_check = False
        transport_meta: Dict[str, Any] = {}
        native_opts = plan.get("nativeOptions") or {}

        for check_round in range(2 if self_check_on else 1):
            if cancel_ev.is_set():
                err = "任务已取消"
                transport_meta["cancelled"] = True
                break
            if provider == "gemini-image":
                cand_bytes, err = _call_gemini_image(cur_prompt, ref_paths, api_cfg)
            else:
                round_meta: Dict[str, Any] = {}
                cand_bytes, err = _call_openai_images(
                    cur_prompt,
                    ref_paths,
                    api_cfg,
                    size=plan["size"],
                    aspect=plan["aspect"],
                    scene_only=bool(plan.get("sceneOnly")),
                    duo_collage_pair=plan.get("duoCollagePair") or None,
                    input_fidelity=str(native_opts.get("inputFidelity") or ""),
                    background=str(native_opts.get("background") or ""),
                    output_format=str(native_opts.get("outputFormat") or ""),
                    cancel_event=cancel_ev,
                    meta_out=round_meta,
                    memory_home=memory_home,
                )
                transport_meta.update(round_meta)

            if not cand_bytes:
                if check_round == 1 and first_img_bytes:
                    log.warning("📸 自拍质检重拍失败，保留首张已付费成品 (%s): %s", job_id, err[:160])
                    img_bytes = first_img_bytes
                    err = ""
                break

            img_bytes = cand_bytes
            if check_round == 0:
                first_img_bytes = cand_bytes

            if self_check_on and check_round == 0 and not cancel_ev.is_set():
                tmp_p = get_studio_home(memory_home) / "outputs" / f".check_{job_id}.png"
                try:
                    tmp_p.write_bytes(img_bytes)
                    passed, reason = _vlm_self_check(tmp_p, clean_prompt, plan["resolved"])
                    tmp_p.unlink(missing_ok=True)
                    if not passed and reason and not cancel_ev.is_set():
                        log.info("🔍 自拍质检触发重拍 (%s): %s", job_id, reason)
                        cur_prompt = plan["finalPrompt"] + f"\n\n【重拍修正】{reason}，务必输出单幅自然完整画面。"
                        retried_by_check = True
                        continue
                except Exception:
                    tmp_p.unlink(missing_ok=True)
            break

        elapsed_ms = int((time.time() - t0) * 1000)
        used_model = str(transport_meta.get("model") or model)
        used_site = str(transport_meta.get("site") or ("gemini" if provider == "gemini-image" else "primary"))

        if not img_bytes:
            st_fail = "cancelled" if transport_meta.get("cancelled") else "failed"
            _append_history(
                {
                    "id": job_id,
                    "status": st_fail,
                    "error": err[:300],
                    "ms": elapsed_ms,
                    "quotaExceeded": bool(transport_meta.get("quota_exceeded")),
                },
                memory_home=memory_home,
            )
            log.warning("📸 生图工作室%s [%s | %.1fs]: %s", "取消" if st_fail == "cancelled" else "失败", used_model, elapsed_ms / 1000.0, err[:160])
            final_ret = {
                "ok": False,
                "id": job_id,
                "error": err,
                "ms": elapsed_ms,
                "cancelled": bool(transport_meta.get("cancelled")),
                "quota_exceeded": bool(transport_meta.get("quota_exceeded")),
            }
            return final_ret

        def _verify_image_bytes(raw_b: bytes) -> Tuple[str, str]:
            with Image.open(io.BytesIO(raw_b)) as im_v:
                im_v.verify()
            with Image.open(io.BytesIO(raw_b)) as im_meta:
                sz = f"{im_meta.width}x{im_meta.height}"
                fmt = (im_meta.format or "PNG").upper()
                if fmt == "WEBP":
                    return sz, ".webp"
                return sz, (".jpg" if fmt in ("JPEG", "JPG") else ".png")

        try:
            actual_size, ext = _verify_image_bytes(img_bytes)
        except Exception as exc:
            if first_img_bytes and first_img_bytes is not img_bytes:
                try:
                    actual_size, ext = _verify_image_bytes(first_img_bytes)
                    img_bytes = first_img_bytes
                    log.warning("📸 重拍图片损坏，回退首张已验证图片 (%s): %s", job_id, exc)
                except Exception as exc2:
                    err_msg = f"返回数据不是合法图片: {exc2}"
                    _append_history({"id": job_id, "status": "failed", "error": err_msg[:300], "ms": elapsed_ms}, memory_home=memory_home)
                    final_ret = {"ok": False, "id": job_id, "error": err_msg, "ms": elapsed_ms}
                    return final_ret
            else:
                err_msg = f"返回数据不是合法图片: {exc}"
                _append_history({"id": job_id, "status": "failed", "error": err_msg[:300], "ms": elapsed_ms}, memory_home=memory_home)
                final_ret = {"ok": False, "id": job_id, "error": err_msg, "ms": elapsed_ms}
                return final_ret

        ym = _bj_now().strftime("%Y-%m")
        out_dir = get_studio_home(memory_home) / "outputs" / ym
        out_dir.mkdir(parents=True, exist_ok=True)
        rel_file = f"{ym}/{job_id}{ext}"
        out_path = out_dir / f"{job_id}{ext}"
        out_path.write_bytes(img_bytes)

        media_id = ""
        media_url = f"/api/image-studio/output/{rel_file}"
        try:
            import media_library as ml

            lib_ent = ml.save_image(
                img_bytes,
                {
                    "source": f"selfie_studio:{source}",
                    "prompt": clean_prompt,
                    "final_prompt": cur_prompt,
                    "caption": str(caption or "").strip(),
                    "model": {"family": used_model, "backend": f"生图工作室 ({provider}/{used_site})"},
                    "params": {
                        "aspect": plan["aspect"],
                        "resolution": plan.get("resolution") or "standard",
                        "styleProfile": plan["styleProfile"],
                        "characters": plan["resolved"].get("characters"),
                        "outfit": plan["resolved"].get("outfit"),
                        "scene": plan["resolved"].get("scene"),
                        "shot": plan["resolved"].get("shot"),
                        "light": plan["resolved"].get("light"),
                        "refCount": len(ref_paths),
                    },
                    "timing": {"gen_sec": round(elapsed_ms / 1000.0, 2), "elapsed_sec": round(elapsed_ms / 1000.0, 2)},
                },
                ext=ext,
                memory_home=memory_home,
            )
            media_id = str(lib_ent.get("id") or "")
        except Exception as exc:
            log.debug("同步 media_library 跳过: %s", exc)

        # 主动图文发送前时效保护：跨时段或耗时超过 staleProactiveMin 仅留相册不发错时段尴尬图
        stale_skipped = False
        stale_reason = ""
        if source in ("proactive", "qzone"):
            stale_lim = max(3.0, float(out_cfg.get("staleProactiveMin", 15) or 15))
            end_day_part = _day_part_bucket(_bj_now().hour)
            if (elapsed_ms / 60000.0) > stale_lim:
                stale_skipped = True
                stale_reason = f"生图耗时 {elapsed_ms / 60000.0:.1f} 分钟超过 {stale_lim:.0f} 分钟时效上限，已保留原图至相册但不主动发送"
            elif end_day_part != start_day_part:
                stale_skipped = True
                stale_reason = f"生图期间跨越时段（{start_day_part} -> {end_day_part}），已保留原图至相册避免错时发送"

        cancelled_after = bool(cancel_ev.is_set())
        hist_status = "cancelled_after_gen" if cancelled_after else "done"
        _append_history(
            {
                "id": job_id,
                "status": hist_status,
                "files": [rel_file],
                "mediaId": media_id,
                "model": used_model,
                "site": used_site,
                "size": actual_size,
                "ms": elapsed_ms,
                "retriedByCheck": retried_by_check,
                "staleSkipped": stale_skipped,
                "staleReason": stale_reason,
                "deliveryStatus": "skipped_stale" if stale_skipped else ("cancelled" if cancelled_after else "local_saved"),
            },
            memory_home=memory_home,
        )

        # 更新视觉状态 TTL 与静默照片记忆
        if not plan.get("sceneOnly") and not cancelled_after:
            try:
                _update_visual_state(plan["resolved"], memory_home=memory_home)
            except Exception:
                pass
        if bool(out_cfg.get("silentPhotoMemory", True)) and not cancelled_after:
            try:
                _record_photo_memory(
                    {
                        "id": job_id,
                        "at": _bj_iso(),
                        "source": source,
                        "prompt": clean_prompt[:140],
                        "outfit": plan["resolved"].get("outfit") or "",
                        "scene": plan["resolved"].get("scene") or "",
                        "characters": plan["resolved"].get("characters") or [],
                        "relFile": rel_file,
                    },
                    memory_home=memory_home,
                )
            except Exception:
                pass

        log.info(
            "📸 生图工作室完成 [%s/%s | %s | refs=%d | %.1fs]: %s -> %s",
            used_site,
            used_model,
            plan["resolved"].get("outfit") or "-",
            len(ref_paths),
            elapsed_ms / 1000.0,
            clean_prompt[:32],
            rel_file,
        )
        final_ret = {
            "ok": not cancelled_after,
            "id": job_id,
            "path": str(out_path),
            "relFile": rel_file,
            "url": media_url,
            "media_id": media_id,
            "model": used_model,
            "site": used_site,
            "size": actual_size,
            "aspect": plan["aspect"],
            "resolution": plan.get("resolution") or "standard",
            "elapsed_sec": round(elapsed_ms / 1000.0, 1),
            "ms": elapsed_ms,
            "resolved": plan["resolved"],
            "notes": plan["notes"],
            "refCount": len(ref_paths),
            "retriedByCheck": retried_by_check,
            "cancelled": cancelled_after,
            "stale_skipped": stale_skipped,
            "stale_reason": stale_reason,
            "error": "任务已在出图期间取消（成品已保留在历史画册）" if cancelled_after else "",
        }
        return final_ret
    finally:
        _release_cancel_event(job_id)
        if inflight_entry is not None:
            inflight_entry["result"] = final_ret
            inflight_entry["event"].set()
            with _DEDUP_LOCK:
                _INFLIGHT_DEDUP.pop(fp, None)
                if final_ret.get("ok") and not final_ret.get("cancelled"):
                    _RECENT_DEDUP[fp] = {"ts": time.monotonic(), "result": final_ret}


def find_history_record(job_id: str = "", memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Dict[str, Any]]:
    """查找指定 job_id 或最近一张带本地原图的成功历史记录。"""
    hist = list_history(limit=80, memory_home=memory_home)
    jid = str(job_id or "").strip()
    if jid:
        for h in hist:
            if str(h.get("id") or "") == jid:
                return h
        return None
    for h in hist:
        if h.get("files") and h.get("status") in ("done", "cancelled_after_gen"):
            return h
    return None


def mark_history_delivery(
    job_id: str,
    status: str,
    target: str = "",
    *,
    error: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> None:
    if not job_id:
        return
    _append_history(
        {
            "id": str(job_id),
            "deliveryStatus": str(status),
            "deliveryTarget": str(target),
            "deliveryAt": _bj_iso(),
            "deliveryError": str(error)[:200],
        },
        memory_home=memory_home,
    )


def resend_history_image(
    job_id: str = "",
    *,
    target_uin: Optional[int] = None,
    group_id: Optional[int] = None,
    note_text: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """0 费用复用本地已付费原图补发至 QQ（经本机 SnowLuma OneBot v11），绝不重新调生图 API。"""
    rec = find_history_record(job_id, memory_home=memory_home)
    if not rec:
        return {"ok": False, "error": f"未找到可补发的生图记录：{job_id or '最近一张'}"}
    files = rec.get("files") or []
    if not files:
        return {"ok": False, "error": "该记录没有本地成图文件"}
    img_path = resolve_output_file(str(files[0]), memory_home=memory_home)
    if not img_path or not img_path.is_file():
        return {"ok": False, "error": f"本地原图已不存在：{files[0]}"}

    # 读取 bridge config 获取 SnowLuma OneBot HTTP 地址与主人 QQ
    b_cfg = _read_json(HERE / "config.json", {})
    if not isinstance(b_cfg, dict):
        b_cfg = {}
    ob_http_port = int(b_cfg.get("http_port") or 3010)
    ob_base = str(b_cfg.get("onebot_http_url") or b_cfg.get("onebot_api_url") or f"http://127.0.0.1:{ob_http_port}").strip().rstrip("/")
    ob_token = str(b_cfg.get("access_token") or b_cfg.get("onebot_token") or b_cfg.get("onebot_access_token") or "").strip()

    if group_id:
        action = "send_group_msg"
        target_label = f"group:{int(group_id)}"
        target_payload: Dict[str, Any] = {"group_id": int(group_id)}
    else:
        uin = int(target_uin or 0)
        if uin <= 0:
            masters = b_cfg.get("master_qq_list") or b_cfg.get("master_qq") or b_cfg.get("master_uins") or []
            if isinstance(masters, (int, str)) and str(masters).strip().isdigit():
                uin = int(str(masters).strip())
            elif isinstance(masters, list):
                for m in masters:
                    if str(m).strip().isdigit():
                        uin = int(str(m).strip())
                        break
        if uin <= 0:
            return {"ok": False, "error": "未配置目标 QQ 号，无法补发"}
        action = "send_private_msg"
        target_label = f"private:{uin}"
        target_payload = {"user_id": uin}

    b64_img = base64.b64encode(img_path.read_bytes()).decode("ascii")
    msg_chain: List[Dict[str, Any]] = []
    if note_text:
        msg_chain.append({"type": "text", "data": {"text": str(note_text)}})
    msg_chain.append({"type": "image", "data": {"file": f"base64://{b64_img}"}})
    target_payload["message"] = msg_chain

    headers = {"Content-Type": "application/json"}
    if ob_token:
        headers["Authorization"] = f"Bearer {ob_token}"
    req = urllib.request.Request(
        f"{ob_base}/{action}",
        data=json.dumps(target_payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=25.0) as resp:
            raw = resp.read()
        obj = json.loads(raw.decode("utf-8", errors="replace"))
        ok = (str(obj.get("status") or "").lower() == "ok") or int(obj.get("retcode", -1)) == 0
        if not ok:
            err_s = str(obj.get("wording") or obj.get("message") or obj)[:180]
            mark_history_delivery(str(rec["id"]), "failed", target_label, error=err_s, memory_home=memory_home)
            return {"ok": False, "error": f"OneBot 补发失败：{err_s}"}
        msg_id = str((obj.get("data") or {}).get("message_id") or "")
        mark_history_delivery(str(rec["id"]), "resent", target_label, memory_home=memory_home)
        return {
            "ok": True,
            "id": str(rec["id"]),
            "relFile": str(files[0]),
            "target": target_label,
            "messageId": msg_id,
        }
    except Exception as exc:
        mark_history_delivery(str(rec["id"]), "failed", target_label, error=str(exc), memory_home=memory_home)
        return {"ok": False, "error": f"连接 SnowLuma 补发失败：{exc}"}


def diagnose_studio(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    """只读诊断「为什么现在不主动 / 当前策略与条件规则状态」（0 模型调用、0 生图、0 副作用）。"""
    cfg = load_config(memory_home)
    live = _read_live_xiaoxi_context(memory_home)
    api_cfg = cfg.get("api") or {}
    comp = cfg.get("compose") or {}
    pol = cfg.get("policy") or {}
    hist = list_history(limit=80, memory_home=memory_home)
    today = _bj_date()
    today_done = [
        h for h in hist
        if h.get("status") == "done" and h.get("source") != "sheet" and str(h.get("at") or "").startswith(today)
    ]

    checks: Dict[str, Dict[str, Any]] = {}
    for src in ("chat_auto", "proactive", "qzone", "bili_dynamic"):
        ok_s, err_s = check_policy_budget(src, cfg=cfg, memory_home=memory_home)
        checks[src] = {"allowed": ok_s, "reason": err_s or "可触发"}

    sites = _build_openai_site_plan(api_cfg)
    cond_out, cond_reason = evaluate_condition_rules(
        comp.get("conditionRules") or [],
        temp_c=live.get("temp_c"),
        bj_month=int(live["bj_month"]),
        bj_day=int(live["bj_day"]),
    )
    bare_now = is_bare_face_active(int(live["bj_hour"]), "睡前", "卧室", "窝在被窝里")
    night_guard_now = is_night_light_guard_active(int(live["bj_hour"]), "自拍")
    ttl_state = get_active_visual_state(cfg, memory_home=memory_home)

    with _DEDUP_LOCK:
        inflight_ids = [v.get("job_id") for v in _INFLIGHT_DEDUP.values() if v.get("job_id")]

    return {
        "ok": True,
        "at": _bj_iso(),
        "enabled": bool(cfg.get("enabled", True)),
        "todayCount": len(today_done),
        "dailyLimit": int(pol.get("dailyLimit", 24) or 24),
        "sourceChecks": checks,
        "api": {
            "provider": str(api_cfg.get("provider") or "openai-images"),
            "primaryReady": bool(api_cfg.get("baseUrl") and api_cfg.get("apiKey")),
            "backupReady": bool(api_cfg.get("backupBaseUrl") and api_cfg.get("backupApiKey")),
            "siteTargets": [
                {"kind": s["kind"], "model": s["model"], "maxRefs": s["maxRefs"], "refMaxKB": s["refMaxKB"]}
                for s in sites
            ],
            "resolution": str(api_cfg.get("resolution") or "standard"),
            "computedDefaultSize": compute_image_size(
                str(api_cfg.get("model") or "gpt-image-2.6-flare"),
                str(api_cfg.get("defaultAspect") or "1:1"),
                str(api_cfg.get("resolution") or "standard"),
            ),
            "allowTextOnlyFallback": bool(api_cfg.get("allowTextOnlyFallback", False)),
        },
        "liveContext": live,
        "rulesPreview": {
            "conditionMatchedOutfit": cond_out,
            "conditionReason": cond_reason,
            "bareFaceNightWindowNow": bare_now,
            "nightLightGuardNow": night_guard_now,
            "headOnlyOnOutfitChange": bool(comp.get("headOnlyOnOutfitChange", True)),
            "autoDuoCollage": bool(comp.get("autoDuoCollage", True)),
        },
        "visualStateTtl": ttl_state,
        "inflightJobs": inflight_ids,
        "recentPhotoMemory": get_recent_photo_memory(limit=3, memory_home=memory_home),
    }


# ==============================================================================
# 6.5 Cosplay 5 候选图确认会话管理器（萌娘百科 -> 360 -> 必应，确认后再扣生图额度）
# ==============================================================================

def _cos_sessions_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return get_studio_home(memory_home) / "cos_sessions.json"


def _load_cos_sessions(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    raw = _read_json(_cos_sessions_path(memory_home), {})
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    # 清理超过 2 小时的过期会话
    cleaned = {k: v for k, v in raw.items() if isinstance(v, dict) and (now - float(v.get("ts") or 0)) < 7200.0}
    return cleaned


def _save_cos_sessions(data: Dict[str, Any], memory_home: str = DEFAULT_MEMORY_HOME) -> None:
    _write_json_atomic(_cos_sessions_path(memory_home), data)


def start_cosplay_session(
    session_key: str,
    query: str,
    *,
    extra_desc: str = "",
    style_profile: str = "",
    characters: Optional[Sequence[str] | str] = None,
    limit: int = 5,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """拉取最多 5 张 Cosplay 角色参考候选图并创建确认会话（0 生图费用）。"""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "请告诉我你想让我 Cos 哪个角色"}
    import xiaoxi_img_finder as xif

    sid = _rand_id("cos")
    save_dir = get_studio_home(memory_home) / "cos_cache" / sid
    cands = xif.search_cosplay_candidates(q, limit=max(1, min(5, int(limit or 5))), save_dir=save_dir)
    if not cands:
        return {"ok": False, "error": f"没搜到「{q}」的清晰参考图，可以加上作品名或服装名再试试"}

    sess = {
        "sessionId": sid,
        "query": q,
        "extraDesc": str(extra_desc or "").strip(),
        "styleProfile": str(style_profile or "").strip(),
        "characters": characters if isinstance(characters, list) else ([characters] if characters else []),
        "candidates": cands,
        "currentIndex": 0,
        "msgMap": {},
        "ts": round(time.time(), 3),
    }
    with _STUDIO_LOCK:
        all_s = _load_cos_sessions(memory_home)
        all_s[str(session_key)] = sess
        _save_cos_sessions(all_s, memory_home)
    return {"ok": True, "session": sess, "candidate": cands[0], "total": len(cands)}


def get_cosplay_session(session_key: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Optional[Dict[str, Any]]:
    return _load_cos_sessions(memory_home).get(str(session_key))


def bind_cosplay_message_id(
    session_key: str,
    message_id: str,
    candidate_index: int,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> None:
    if not message_id:
        return
    with _STUDIO_LOCK:
        all_s = _load_cos_sessions(memory_home)
        sess = all_s.get(str(session_key))
        if isinstance(sess, dict):
            mmap = sess.setdefault("msgMap", {})
            mmap[str(message_id)] = int(candidate_index)
            sess["ts"] = round(time.time(), 3)
            _save_cos_sessions(all_s, memory_home)


def advance_cosplay_session(session_key: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    """切换下一张候选参考图（"换一张"）。"""
    with _STUDIO_LOCK:
        all_s = _load_cos_sessions(memory_home)
        sess = all_s.get(str(session_key))
        if not isinstance(sess, dict):
            return {"ok": False, "error": "当前没有待确认的 Cosplay 候选"}
        cands = sess.get("candidates") or []
        nxt = int(sess.get("currentIndex") or 0) + 1
        if nxt >= len(cands):
            return {
                "ok": False,
                "exhausted": True,
                "total": len(cands),
                "query": sess.get("query") or "",
                "error": f"这 {len(cands)} 张候选都看完啦！都不是的话请回「不是，她应该是……（作品名/服装特征）」让我重新搜",
            }
        sess["currentIndex"] = nxt
        sess["ts"] = round(time.time(), 3)
        _save_cos_sessions(all_s, memory_home)
        return {"ok": True, "session": sess, "candidate": cands[nxt], "index": nxt, "total": len(cands)}


def cancel_cosplay_session(session_key: str, memory_home: str = DEFAULT_MEMORY_HOME) -> bool:
    with _STUDIO_LOCK:
        all_s = _load_cos_sessions(memory_home)
        existed = str(session_key) in all_s
        all_s.pop(str(session_key), None)
        _save_cos_sessions(all_s, memory_home)
        return existed


def confirm_cosplay_session(
    session_key: str,
    *,
    candidate_index: Optional[int] = None,
    reply_to_msg_id: str = "",
    extra_desc: str = "",
    job_id: str = "",
    cancel_event: Optional[threading.Event] = None,
    source: str = "master_cmd",
    enforce_policy: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """确认当前（或被引用/指定序号的）候选参考图，正式调用 OpenAI 兼容口拍 Cosplay 自拍（默认 head_only 防串色）。"""
    sess = get_cosplay_session(session_key, memory_home=memory_home)
    if not isinstance(sess, dict):
        return {"ok": False, "error": "当前没有待确认的 Cosplay 候选"}
    cands = sess.get("candidates") or []
    if not cands:
        return {"ok": False, "error": "候选列表为空"}

    idx = int(sess.get("currentIndex") or 0)
    if reply_to_msg_id and str(reply_to_msg_id) in (sess.get("msgMap") or {}):
        idx = int(sess["msgMap"][str(reply_to_msg_id)])
    elif candidate_index is not None:
        idx = max(0, min(len(cands) - 1, int(candidate_index)))
    if idx < 0 or idx >= len(cands):
        idx = 0

    chosen = cands[idx]
    cand_path = str(chosen.get("path") or "")
    if not cand_path or not Path(cand_path).is_file():
        return {"ok": False, "error": "该候选参考图缓存已过期，请重新搜索"}

    q = str(sess.get("query") or "动漫角色").strip()
    desc = str(extra_desc or sess.get("extraDesc") or "").strip()
    prompt_txt = desc or f"穿上「{q}」的同款角色服装进行 Cosplay 自拍，神情俏皮开心，展示完整服装细节"
    res = generate_image(
        prompt_txt,
        characters=sess.get("characters") or None,
        style_profile=str(sess.get("styleProfile") or ""),
        head_only=True,
        cosplay_ref=cand_path,
        cosplay_name=q,
        job_id=job_id,
        cancel_event=cancel_event,
        source=source,
        enforce_policy=enforce_policy,
        memory_home=memory_home,
    )
    res["cosplayQuery"] = q
    res["candidateIndex"] = idx
    return res


def build_asset_sheet_prompt(
    category: str,
    entry: Dict[str, Any],
    *,
    extra_notes: str = "",
) -> Tuple[str, str, str]:
    """为 5 类视觉素材构造纯白/暖白底规范展示图提示词，返回 (prompt, aspect, size)。"""
    desc = str(entry.get("description") or "").strip()
    prompt_en = str(entry.get("promptEn") or "").strip()
    flines = _format_field_lines(category, entry.get("fields") or {})
    notes = str(extra_notes or "").strip()

    tail_label = {
        "characters": "角色外观描述：",
        "outfits": "服装细节设定：",
        "hairs": "发型资料：",
        "shoes": "鞋履资料：",
        "poses": "姿势资料：",
    }.get(category, "素材资料：")
    tail_parts: List[str] = []
    if desc:
        tail_parts.append(f"{tail_label}{desc}")
    if prompt_en:
        tail_parts.append(f"英文视觉词（promptEn）：{prompt_en}")
    tail_parts.extend(flines)
    if notes:
        tail_parts.append(f"用户的补充要求（必须满足）：{notes}")
    tail_block = ("\n" + "\n".join(tail_parts)) if tail_parts else ""

    if category == "characters":
        prompt = (
            "根据参考图与外观描述，画一张标准的角色设定三视图（character turnaround sheet）。\n"
            "· 同一个角色的正面、侧面（面朝右）、背面三个全身像，从左到右横向等距排列；三个视图大小一致，头顶和脚底对齐，全身完整入画、不被裁切。\n"
            "· 姿势统一为自然站立的 A 字站姿：双臂自然下垂、微微离开身体；表情平静自然，目视前方。\n"
            "· 严格还原角色的脸型五官、发型发色、呆毛、瞳色、体型比例和所有标志性特征（如鲸鱼耳鳍、蝴蝶结、尾巴）以及默认服装配色；背面与侧面按同一设计合理补全，三视图完全一致。\n"
            "· 纯白背景；不要场景、道具、文字、标注、尺寸线或分格框线；均匀柔和的平光。\n"
            "· 保持参考图原本的画风与上色方式。"
            + tail_block
        )
        return prompt, "16:9", "1536x1024"

    if category == "outfits":
        prompt = (
            "生成一张 3:4 竖版、暖白无缝背景的服装素材库展示图（ghost mannequin outfit sheet）。\n"
            "· 综合附件中的服装参考图，把其中整套服装穿在「隐形人台（ghost mannequin）」上展示：正面全身完整入画、主体居中、不被裁切，完整呈现立体穿着廓形、层次、面料质感、配色与结构细节（领口、袖口、腰线、裙摆、褶裥、纽扣拉链、花边、蝴蝶结等）。\n"
            "· 彻底无人体：绝对不要画任何人头、脸、五官、头发、皮肤、脖子、手臂、手掌、双腿或脚部，也不要画灰色人形素体或兽耳尾巴！只让整套服装自身保持自然立体的穿着形态悬浮展示。\n"
            "· 如果参考图或资料包含配套鞋袜或属于服装的配饰（腰带、胸针、领结、发饰等），一并完整展示在对应位置；没有资料的部位不要编造。\n"
            "· 严格只参考服装本身；忽略参考图里模特的脸、身材比例、发型、姿势、背景、文字、身高尺、水印或排版。\n"
            "· 画风：干净精致的二次元服装设计图，线条利落、色块与材质清晰，柔和均匀的棚拍平光。\n"
            "· 不要任何文字、水印、logo、品牌标志、尺寸线、分格框线或签名。\n"
            + _ANTI_CLUTTER_CHECK
            + tail_block
        )
        return prompt, "3:4", "1024x1536"

    if category == "hairs":
        prompt = (
            "生成一张 3:4 竖版、暖白无缝背景的发型素材库展示图（hairstyle reference sheet）。\n"
            "· 综合附件中的参考图，把其中的发型复刻到一具光滑、无五官的米白色素体人台头与肩颈上。\n"
            "· 四分之三正面视角，主体居中，完整展示发长、分缝、刘海、鬓角、层次、卷度、发色渐变、呆毛/挑染与发饰结构。\n"
            "· 人台没有任何眼睛、鼻子、嘴、眉毛、皮肤纹理或真实身体；绝不要出现真人、衣服、手掌或背景。\n"
            "· 只参考发型本身；忽略参考图的人物长相、服饰、姿势、背景、文字、水印或排版。\n"
            "· 画风：干净精致的二次元设定展示图，发丝分组与高光清晰，柔和均匀的棚拍平光。\n"
            "· 不要任何文字、水印、logo、品牌标志或额外道具。\n"
            + _ANTI_CLUTTER_CHECK
            + tail_block
        )
        return prompt, "3:4", "1024x1536"

    if category == "shoes":
        prompt = (
            "生成一张 3:4 竖版、暖白无缝背景的独立鞋履产品素材图（standalone footwear product sheet）。\n"
            "· 综合附件中的参考图，把其中的鞋子复刻成一对独立的鞋履产品展示图：两只鞋并排或前后微错落，四分之三侧面视角，完整展示鞋型、鞋头、鞋跟、鞋底、鞋口、内里、系带/扣饰、材质与配色。\n"
            "· 若是靴子保留靴筒高度与廓形；若是运动鞋保留鞋底、鞋带与鞋面拼接；若是小皮鞋/高跟鞋保留鞋头、绑带与跟型。\n"
            "· 绝对只展示鞋子本身：严禁出现任何腿部、脚踝、脚掌、脚趾、皮肤、袜子、服装、人物、头发或背景；鞋口内部干净空置。\n"
            "· 画风：干净精致的二次元产品设定图，结构与材质细节清晰，柔和均匀的棚拍平光，主体居中。\n"
            "· 不要任何文字、水印、logo、品牌标志或额外道具。\n"
            + _ANTI_CLUTTER_CHECK
            + tail_block
        )
        return prompt, "3:4", "1024x1536"

    # poses
    prompt = (
        "生成一张 3:4 竖版、暖白无缝背景的姿势素材库展示图（articulated mannequin pose sheet）。\n"
        "· 以附件第一张（主参考）的姿势、机位和构图为唯一姿势依据；其他参考图只用来交叉确认细节。用一具中性、哑光浅灰、无五官的简洁关节人偶精确复刻主参考的姿势，全身入画、主体居中。\n"
        "· 清晰呈现重心落点、头颈偏转、肩线倾斜、四肢角度、手部姿态、身体朝向与镜头俯仰视角。\n"
        "· 人偶没有头发、五官、皮肤、服装或性别特征，肩胸腰胯保持简洁平滑；人偶双手必须完全空置，绝不拿任何物体。\n"
        "· 严禁复制参考图的人物长相、衣服、背景、文字、边框或水印。\n"
        "· 暖白无缝背景，柔和均匀棚拍光，关节结构与轮廓清晰。\n"
        "· 不要任何文字、水印、logo 或额外道具。\n"
        + _ANTI_CLUTTER_CHECK
        + tail_block
    )
    return prompt, "3:4", "1024x1536"


def generate_turnaround_sheet(
    category: str,
    entry_id: str,
    *,
    source_image: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """一键生成规范白底素材展示图：角色三视图 / 服饰隐形人台图 / 发型头模图 / 鞋履产品图 / 姿势人偶图。"""
    if category not in SHEET_CATEGORIES:
        return {"ok": False, "error": f"规范素材图仅支持：{' / '.join(SHEET_CATEGORIES)}"}
    ent = get_entry(category, entry_id, memory_home=memory_home)
    if not ent:
        return {"ok": False, "error": f"未找到条目：{entry_id}"}

    cfg = load_config(memory_home)
    api_cfg = cfg.get("api") or {}
    provider = str(api_cfg.get("provider") or "openai-images").strip().lower()
    model = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()

    ref_paths: List[Path] = []
    if source_image:
        p = resolve_asset_file(category, ent["id"], source_image, memory_home=memory_home)
        if p:
            ref_paths.append(p)
    if not ref_paths and ent.get("cover"):
        p = resolve_asset_file(category, ent["id"], ent["cover"], memory_home=memory_home)
        if p:
            ref_paths.append(p)

    desc = str(ent.get("description") or "").strip()
    prompt_en = str(ent.get("promptEn") or "").strip()
    if not ref_paths and not desc and not prompt_en:
        return {"ok": False, "error": f"请先给「{ent['name']}」上传参考图或填写描述"}

    sheet_prompt, sheet_aspect, sheet_size = build_asset_sheet_prompt(category, ent)
    out_fname = CANONICAL_SHEET_FILENAMES.get(category, "素材图.png")
    cat_zh = CATEGORY_LABELS.get(category, category)

    job_id = _rand_id("sheet")
    t0 = time.time()
    _append_history(
        {
            "id": job_id,
            "at": _bj_iso(),
            "ts": round(t0, 3),
            "source": "sheet",
            "status": "running",
            "prompt": f"{cat_zh}规范素材图「{ent['name']}」",
            "finalPrompt": sheet_prompt,
            "aspect": sheet_aspect,
            "size": sheet_size,
            "provider": provider,
            "model": model,
            "refs": [{"kind": "entry", "category": category, "id": ent["id"], "file": p.name} for p in ref_paths],
        },
        memory_home=memory_home,
    )

    if provider == "gemini-image":
        img_bytes, err = _call_gemini_image(sheet_prompt, ref_paths, api_cfg)
    else:
        img_bytes, err = _call_openai_images(sheet_prompt, ref_paths, api_cfg, size=sheet_size)

    elapsed_ms = int((time.time() - t0) * 1000)
    if not img_bytes:
        _append_history({"id": job_id, "status": "failed", "error": err[:300], "ms": elapsed_ms}, memory_home=memory_home)
        return {"ok": False, "id": job_id, "error": err, "ms": elapsed_ms}

    ym = _bj_now().strftime("%Y-%m")
    out_dir = get_studio_home(memory_home) / "outputs" / ym
    out_dir.mkdir(parents=True, exist_ok=True)
    rel_file = f"{ym}/{job_id}.png"
    (out_dir / f"{job_id}.png").write_bytes(img_bytes)

    save_res = save_entry_image(
        category,
        ent["id"],
        out_fname,
        img_bytes,
        set_cover=(category != "characters" or not ent.get("cover")),
        memory_home=memory_home,
    )
    _append_history(
        {"id": job_id, "status": "done", "files": [rel_file], "model": model, "size": sheet_size, "ms": elapsed_ms},
        memory_home=memory_home,
    )
    return {
        "ok": True,
        "id": job_id,
        "file": out_fname,
        "relFile": rel_file,
        "sheetPath": str(get_studio_home(memory_home) / "library" / category / ent["id"] / out_fname),
        "url": f"/api/image-studio/output/{rel_file}",
        "entry": save_res.get("entry"),
        "elapsed_sec": round(elapsed_ms / 1000.0, 1),
    }


def _allowed_local_image_roots(memory_home: str = DEFAULT_MEMORY_HOME) -> List[Path]:
    mh = Path(memory_home or DEFAULT_MEMORY_HOME)
    roots = [
        HERE / "tmp_imgs",
        mh / "tmp_imgs",
        mh / "image_studio",
        mh / "media_library",
        mh / "paintings",
        mh / "img_finder",
        mh / "media",
    ]
    out: List[Path] = []
    for r in roots:
        try:
            out.append(r.resolve())
        except OSError:
            pass
    return out


def _load_external_image_bytes(
    src: str,
    *,
    allow_local: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Tuple[Optional[bytes], str, str]:
    """支持 base64 dataUrl、公网 HTTP(S) 网图 URL，以及在 allow_local=True 时受限目录内的本地路径，返回 (bytes, ext, err)。"""
    s = str(src or "").strip().strip('"').strip("'")
    if not s:
        return None, "", "图片来源为空"
    raw: Optional[bytes] = None
    if s.startswith("data:image/"):
        b64_part = s.split(",", 1)[1] if "," in s else ""
        if len(b64_part) > int(_MAX_EXT_IMAGE_BYTES * 1.4):
            return None, "", "base64 图片超过 18MB 限制"
        try:
            raw = base64.b64decode(b64_part)
        except Exception as exc:
            return None, "", f"base64 图片解析失败: {exc}"
    elif s.lower().startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(s)
        origin = f"{parsed.scheme}://{parsed.netloc}/"
        req = urllib.request.Request(
            s,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                "Referer": origin,
            },
        )
        try:
            status, body = _http_open_public_image(req, timeout=35.0, max_bytes=_MAX_EXT_IMAGE_BYTES)
            if not (200 <= status < 300) or len(body) < 256:
                return None, "", f"下载网图失败 (HTTP {status})"
            raw = body
        except Exception as exc:
            return None, "", f"下载网图异常: {exc}"
    else:
        if not allow_local:
            return None, "", "当前接口禁止读取本地文件路径（请上传图片或提供公网 HTTP(S) 链接）"
        if s.lower().startswith("file:///"):
            s = urllib.parse.unquote(s[8:])
            if os.name == "nt":
                s = s.replace("/", "\\")
        try:
            p = Path(s).resolve()
        except Exception as exc:
            return None, "", f"本地路径解析失败: {exc}"
        allowed_roots = _allowed_local_image_roots(memory_home)
        in_allowed = False
        for ar in allowed_roots:
            try:
                p.relative_to(ar)
                in_allowed = True
                break
            except ValueError:
                continue
        if not in_allowed:
            return None, "", "禁止读取 tmp_imgs 或记忆媒体目录之外的本地文件"
        if not p.is_file():
            return None, "", f"本地图片不存在: {p.name}"
        try:
            fsize = p.stat().st_size
        except OSError as exc:
            return None, "", f"无法读取文件信息: {exc}"
        if fsize <= 0 or fsize > _MAX_EXT_IMAGE_BYTES:
            return None, "", "图片为空或超过 18MB 限制"
        raw = p.read_bytes()

    if not raw or len(raw) > _MAX_EXT_IMAGE_BYTES:
        return None, "", "图片为空或超过 18MB 限制"
    try:
        im = Image.open(io.BytesIO(raw))
        fmt = (im.format or "PNG").upper()
        im.verify()
        ext = ".jpg" if fmt in ("JPEG", "JPG") else ".png"
        return raw, ext, ""
    except Exception as exc:
        return None, "", f"文件不是合法图片: {exc}"


def _analyze_outfit_with_vlm(
    img_paths: List[Path],
    user_name: str = "",
    user_desc: str = "",
) -> Dict[str, Any]:
    """用本地免费 agy ACP 小模型看衣服参考图，剥离原模特长相/发型与手持杂物，提取双语结构化服装设定。"""
    try:
        from agy_acp_client import run_agy_oneshot_sync
        from gemini_api_client import load_local_config

        lcfg = load_local_config()
        hint_name = f"用户已指定服装名：{user_name}\n" if user_name else "用户未指定服装名，请起一个 3~8 字好记贴切的中文穿搭名（如「海军蓝水手服」「奶油格纹大衣」）。\n"
        hint_desc = f"用户补充要求（必须融合进设定）：{user_desc}\n" if user_desc else ""
        prompt = (
            "你是二次元服装设定师，正在把参考图里的衣服收录进小汐的电子衣柜并制作纯白底「隐形人台（ghost mannequin）」展示图。\n"
            f"{hint_name}{hint_desc}"
            "请仔细看图，**彻底忽略原图模特的长相、五官、发型发色、身材姿势、背景、文字水印，以及人物身上的工牌、挂绳、手机、水杯、包包、书本、平板等一切手持杂物**，只精确拆解整套服装、配套鞋袜与服装本体配饰：\n"
            "- silhouette（廓形）、pieces（单品列表）、layers（穿搭层次列表）、fabrics（面料质感列表）、details（结构细节列表）、palette（配色列表）；\n"
            "- promptEn：纯视觉英文短语（逗号分隔，不含人物身份/背景/画质词/手持杂物）。\n"
            '严格只输出一行合法 JSON：{"name":"服装名","nameEn":"Short English Name","aliases":["简称1","简称2"],"tags":["标签1","标签2","标签3"],'
            '"description":"100~220字精细中文服装设定（绝不写原模特脸、头发或手持杂物）",'
            '"promptEn":"pure visual English outfit description...",'
            '"fields":{"silhouette":"...","pieces":["..."],"layers":["..."],"fabrics":["..."],"details":["..."],"palette":["..."]}}'
        )
        res = run_agy_oneshot_sync(
            prompt,
            lcfg,
            tier="small",
            expect_json=True,
            extra_media_paths=[str(p) for p in img_paths[:4]],
            source="image_studio_outfit_analyze",
            note="衣服参考图双语结构化拆解",
            timeout_sec=50.0,
            lane="oneshot",
        )
        m = re.search(r"\{[\s\S]*\}", str(res.get("text") or ""))
        if not m:
            return {}
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception as exc:
        log.debug("服装图 VLM 自动解析跳过: %s", exc)
        return {}


def _prune_old_staging(root: Path, max_age_sec: float = 7200.0) -> None:
    st_root = root / "staging"
    if not st_root.is_dir():
        return
    now = time.time()
    for d in st_root.iterdir():
        if not d.is_dir():
            continue
        try:
            age = now - d.stat().st_mtime
            if age > max_age_sec:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def _blank_analyzed_asset(category: str) -> Dict[str, Any]:
    defs = ASSET_FIELD_DEFS.get(category) or []
    fields = {d["key"]: ([] if d.get("multi") else "") for d in defs}
    return {
        "detected": True,
        "name": "",
        "nameEn": "",
        "aliases": [],
        "tags": [],
        "description": "",
        "promptEn": "",
        "fields": fields,
    }


def _analyze_multi_assets_with_vlm(
    img_paths: List[Path],
    types: Sequence[str],
    user_hint: str = "",
) -> Tuple[Dict[str, Dict[str, Any]], bool, str]:
    """用本地免费 agy ACP 小模型一次看 1~4 张参考图，按结构化 Schema 拆解多类素材（0 生图成本）。"""
    clean_types = [t for t in types if t in ANALYZABLE_CATEGORIES]
    if not clean_types:
        clean_types = ["outfits"]

    schema_hints: List[str] = []
    for cat in clean_types:
        defs = ASSET_FIELD_DEFS.get(cat) or []
        f_schema = ", ".join(
            f'"{d["key"]}":["..."]' if d.get("multi") else f'"{d["key"]}":"..."'
            for d in defs
        )
        schema_hints.append(
            f'"{cat}":{{"detected":true,"name":"3~10字中文名","nameEn":"Short English Name","aliases":["简称1"],"tags":["标签1","标签2"],'
            f'"description":"80~200字精细中文视觉描述","promptEn":"comma-separated pure English visual tags","fields":{{{f_schema}}}}}'
        )

    hint_line = f"用户补充提示（优先遵循）：{user_hint.strip()}\n" if str(user_hint or "").strip() else ""
    prompt = (
        "你是二次元角色与服装设计库的专业视觉分析助手。请仔细分析附件里的 1~4 张参考图，提取指定类别的结构化素材档案。\n"
        f"{hint_line}"
        "严格遵循以下规则：\n"
        "1. 忽略图上的身高尺、文字、边框、水印、UI 排版；若有多人，只分析画面主体人物。\n"
        "2. 只描述画面里能确认的真实细节，绝不编造看不见的品牌标志、文字或徽章。\n"
        "3. 彻底忽略人物身上的工牌、挂绳、工作牌、平板、书本、手机、水杯、包包和一切手持杂物；绝不要把它们写进任何字段。\n"
        "4. 服装（outfits）与鞋履（shoes）解耦规则：outfits 的 description/promptEn/fields 可以连带描述整套造型里的配套鞋袜；shoes 仅描述鞋子本身（鞋型/鞋头/鞋跟/材质/颜色/细节），如果参考图没有露出鞋子，则把 shoes.detected 设为 false 且 description 写「未露出鞋履」，绝不编造款式。\n"
        "5. 第一张附件是「主参考」：poses（姿势）的姿势、机位和构图必须严格以第一张附件为准；其余附件仅用于交叉确认发型、服装和鞋履细节。poses 只描述身体姿态与机位构图，绝不写手里拿着什么。\n"
        "6. 每个类别必须输出纯视觉英文 promptEn（逗号分隔短语；outfits/hairs/shoes 绝不带入人物长相身份、背景或画质词；poses 可保留机位/构图词）。\n"
        "7. 严格只输出一个合法 JSON 对象，顶层键仅包含："
        + ", ".join(clean_types)
        + "。结构模板：\n{"
        + ",".join(schema_hints)
        + "}"
    )

    fallback = {cat: _blank_analyzed_asset(cat) for cat in clean_types}
    try:
        from agy_acp_client import run_agy_oneshot_sync
        from gemini_api_client import load_local_config

        lcfg = load_local_config()
        res = run_agy_oneshot_sync(
            prompt,
            lcfg,
            tier="small",
            expect_json=True,
            extra_media_paths=[str(p) for p in img_paths[:4]],
            source="image_studio_multi_asset_analyze",
            note=f"两步入库免费解析({','.join(clean_types)})",
            timeout_sec=55.0,
            lane="oneshot",
        )
        raw_txt = str(res.get("text") or "")
        m = re.search(r"\{[\s\S]*\}", raw_txt)
        if not m:
            return fallback, False, "视觉模型未返回合法 JSON，已提供空白表单供手动填写"
        obj = json.loads(m.group(0))
        if not isinstance(obj, dict):
            return fallback, False, "视觉模型返回格式非对象，已提供空白表单供手动填写"

        # 兼容单数/复数键名（outfit -> outfits 等）
        alias_map = {"outfit": "outfits", "hair": "hairs", "shoe": "shoes", "pose": "poses"}
        norm_obj: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k or "").strip().lower()
            norm_obj[alias_map.get(kl, kl)] = v

        out: Dict[str, Dict[str, Any]] = {}
        for cat in clean_types:
            raw_cat = norm_obj.get(cat)
            if not isinstance(raw_cat, dict):
                out[cat] = _blank_analyzed_asset(cat)
                continue
            desc_s = str(raw_cat.get("description") or raw_cat.get("desc") or "").strip()
            detected = bool(raw_cat.get("detected", True))
            if cat == "shoes" and ("未露出鞋" in desc_s or "没有露出鞋" in desc_s or "未见鞋" in desc_s):
                detected = False
            defs = ASSET_FIELD_DEFS.get(cat) or []
            san_fields = _sanitize_fields(cat, raw_cat.get("fields") or {})
            full_fields = {
                d["key"]: san_fields.get(d["key"], [] if d.get("multi") else "")
                for d in defs
            }
            out[cat] = {
                "detected": detected,
                "name": _safe_name(str(raw_cat.get("name") or "")),
                "nameEn": str(raw_cat.get("nameEn") or "").strip()[:80],
                "aliases": _parse_str_list(raw_cat.get("aliases")),
                "tags": _parse_str_list(raw_cat.get("tags")),
                "description": desc_s,
                "promptEn": str(raw_cat.get("promptEn") or raw_cat.get("prompt") or "").strip(),
                "fields": full_fields,
            }
        return out, True, ""
    except Exception as exc:
        log.warning("两步入库 VLM 解析异常: %s", exc)
        return fallback, False, f"本地视觉解析暂不可用（{str(exc)[:100]}），你仍可手动填写并确认入库"


def analyze_reference_assets(
    images: Sequence[str] | str,
    *,
    types: Sequence[str] = ("outfits",),
    primary_index: int = 0,
    user_hint: str = "",
    allow_local: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """
    两步入库 · 第一步（完全免费）：
    接收 1~4 张参考图（自动将 primary_index 置为主参考 ref_1） -> 暂存到 staging/<stg-id>/ ->
    调用本地免费小 VLM 拆解选中的素材类型（outfits/hairs/shoes/poses）并返回结构化预览供人工 10 秒校对。
    """
    img_list = [images] if isinstance(images, str) else [str(x).strip() for x in (images or []) if str(x).strip()]
    if not img_list:
        return {"ok": False, "error": "请提供至少 1 张参考图（最多 4 张）"}
    img_list = img_list[:4]

    clean_types: List[str] = []
    for t in (types or ("outfits",)):
        ts = str(t or "").strip().lower()
        if ts in ANALYZABLE_CATEGORIES and ts not in clean_types:
            clean_types.append(ts)
    if not clean_types:
        clean_types = ["outfits"]

    p_idx = max(0, min(len(img_list) - 1, int(primary_index or 0)))
    ordered_imgs = [img_list[p_idx]] + [img_list[i] for i in range(len(img_list)) if i != p_idx]

    root = get_studio_home(memory_home)
    _prune_old_staging(root)
    staging_id = _rand_id("stg")
    staging_dir = root / "staging" / staging_id
    staging_dir.mkdir(parents=True, exist_ok=True)

    staged_paths: List[Path] = []
    staged_files: List[str] = []
    try:
        for idx, src in enumerate(ordered_imgs, 1):
            raw_b, ext, load_err = _load_external_image_bytes(
                src,
                allow_local=allow_local,
                memory_home=memory_home,
            )
            if not raw_b:
                shutil.rmtree(staging_dir, ignore_errors=True)
                return {"ok": False, "error": f"第 {idx} 张参考图读取失败：{load_err}"}
            fname = f"ref_{idx}{ext}"
            sp = staging_dir / fname
            sp.write_bytes(raw_b)
            staged_paths.append(sp)
            staged_files.append(fname)

        t0 = time.time()
        analyzed, vlm_ok, warning = _analyze_multi_assets_with_vlm(staged_paths, clean_types, user_hint=user_hint)
        elapsed_sec = round(time.time() - t0, 1)

        meta = {
            "stagingId": staging_id,
            "createdAt": _bj_iso(),
            "primaryIndex": p_idx,
            "files": staged_files,
            "types": clean_types,
            "userHint": str(user_hint or "").strip(),
        }
        _write_json_atomic(staging_dir / "meta.json", meta)

        return {
            "ok": True,
            "stagingId": staging_id,
            "imageCount": len(staged_files),
            "primaryIndex": p_idx,
            "types": clean_types,
            "analyzed": analyzed,
            "vlmOk": vlm_ok,
            "warning": warning,
            "elapsed_sec": elapsed_sec,
        }
    except Exception as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {"ok": False, "error": f"参考图解析失败: {exc}"}


def commit_analyzed_assets(
    staging_id: str,
    selected_assets: Dict[str, Any],
    *,
    generate_images: bool = True,
    keep_source_backup: bool = True,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """
    两步入库 · 第二步（用户校对确认后落盘 + 按需扣费生成白底规范素材图）：
    从 staging/<staging_id>/ 读取已排序参考图，批量写入用户校对后的双语结构化条目，
    并在 generate_images=True 时依次生成隐形人台/发型头模/独立鞋履/姿势人偶白底图并自动生成 460px WebP 缩略图。
    """
    sid = str(staging_id or "").strip()
    if not re.fullmatch(r"stg-[0-9]{8}-[0-9]{6}-[a-z0-9]{4}", sid):
        return {"ok": False, "error": "无效的暂存解析编号 (stagingId)"}

    root = get_studio_home(memory_home)
    st_root = (root / "staging").resolve()
    staging_dir = (st_root / sid).resolve()
    try:
        staging_dir.relative_to(st_root)
    except ValueError:
        return {"ok": False, "error": "非法的暂存目录路径"}
    if not staging_dir.is_dir():
        return {"ok": False, "error": "暂存解析记录已过期或不存在，请重新点击第一步解析"}

    meta = _read_json(staging_dir / "meta.json", {})
    files = list(meta.get("files") or [])
    staged_paths = [staging_dir / fn for fn in files if (staging_dir / fn).is_file()]
    if not staged_paths:
        return {"ok": False, "error": "暂存目录中没有有效参考图，请重新解析"}

    if not isinstance(selected_assets, dict) or not selected_assets:
        return {"ok": False, "error": "请至少勾选一个要入库的素材类别"}

    todo: List[Tuple[str, Dict[str, Any]]] = []
    for cat in ANALYZABLE_CATEGORIES:
        item = selected_assets.get(cat)
        if not isinstance(item, dict):
            continue
        if item.get("enabled", True) is False:
            continue
        todo.append((cat, item))
    if not todo:
        return {"ok": False, "error": "请至少勾选一个要入库的素材类别"}

    cfg = load_config(memory_home)
    api_cfg = cfg.get("api") or {}
    provider = str(api_cfg.get("provider") or "openai-images").strip().lower()
    model = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()

    t_all = time.time()
    results: List[Dict[str, Any]] = []
    all_ok = True
    any_ok = False

    for cat, item in todo:
        cat_zh = CATEGORY_LABELS.get(cat, cat)
        clean_name = _safe_name(str(item.get("name") or ""))
        if not clean_name:
            clean_name = f"新{cat_zh}-{_bj_now().strftime('%m%d-%H%M')}"
        name_en = str(item.get("nameEn") or "").strip()[:80]
        eff_aliases = _parse_str_list(item.get("aliases"))
        eff_tags = _parse_str_list(item.get("tags"))
        clean_desc = str(item.get("description") or "").strip()
        prompt_en = str(item.get("promptEn") or "").strip()
        clean_fields = _sanitize_fields(cat, item.get("fields") or {})
        out_fname = CANONICAL_SHEET_FILENAMES.get(cat, "素材图.png")

        up_res = upsert_entry(
            cat,
            {
                "id": clean_name,
                "name": clean_name,
                "nameEn": name_en,
                "aliases": eff_aliases,
                "tags": eff_tags,
                "description": clean_desc or f"从参考图解析入库的{cat_zh}「{clean_name}」",
                "promptEn": prompt_en,
                "fields": clean_fields,
            },
            memory_home=memory_home,
        )
        if not up_res.get("ok"):
            all_ok = False
            results.append({"ok": False, "category": cat, "name": clean_name, "error": up_res.get("error") or "保存条目失败"})
            continue

        if keep_source_backup:
            src_bak = root / "library" / cat / clean_name / "_source_refs"
            src_bak.mkdir(parents=True, exist_ok=True)
            for sp in staged_paths:
                try:
                    (src_bak / sp.name).write_bytes(sp.read_bytes())
                except OSError:
                    pass

        if not generate_images:
            any_ok = True
            results.append({
                "ok": True,
                "category": cat,
                "name": clean_name,
                "generated": False,
                "entry": up_res.get("entry"),
            })
            continue

        sheet_prompt, sheet_aspect, sheet_size = build_asset_sheet_prompt(
            cat,
            {
                "name": clean_name,
                "description": clean_desc,
                "promptEn": prompt_en,
                "fields": clean_fields,
            },
            extra_notes=str(meta.get("userHint") or ""),
        )
        job_id = _rand_id("sheet")
        t0 = time.time()
        _append_history(
            {
                "id": job_id,
                "at": _bj_iso(),
                "ts": round(t0, 3),
                "source": "sheet",
                "status": "running",
                "prompt": f"两步入库{cat_zh}白底图「{clean_name}」",
                "finalPrompt": sheet_prompt,
                "aspect": sheet_aspect,
                "size": sheet_size,
                "provider": provider,
                "model": model,
                "refs": [{"kind": "staging", "file": sp.name} for sp in staged_paths],
            },
            memory_home=memory_home,
        )
        if provider == "gemini-image":
            img_bytes, err = _call_gemini_image(sheet_prompt, staged_paths, api_cfg)
        else:
            img_bytes, err = _call_openai_images(sheet_prompt, staged_paths, api_cfg, size=sheet_size)

        elapsed_ms = int((time.time() - t0) * 1000)
        if not img_bytes:
            all_ok = False
            _append_history({"id": job_id, "status": "failed", "error": err[:300], "ms": elapsed_ms}, memory_home=memory_home)
            results.append({
                "ok": False,
                "category": cat,
                "name": clean_name,
                "generated": False,
                "entry": up_res.get("entry"),
                "error": f"文字档案已保存，但生图失败：{err}",
            })
            continue

        save_res = save_entry_image(
            cat,
            clean_name,
            out_fname,
            img_bytes,
            set_cover=True,
            memory_home=memory_home,
        )
        if not save_res.get("ok"):
            all_ok = False
            _append_history({"id": job_id, "status": "failed", "error": str(save_res.get("error") or "")[:300], "ms": elapsed_ms}, memory_home=memory_home)
            results.append({"ok": False, "category": cat, "name": clean_name, "error": save_res.get("error") or "保存生成图失败"})
            continue

        ym = _bj_now().strftime("%Y-%m")
        out_dir = root / "outputs" / ym
        out_dir.mkdir(parents=True, exist_ok=True)
        rel_file = f"{ym}/{job_id}.png"
        (out_dir / f"{job_id}.png").write_bytes(img_bytes)

        media_id = ""
        try:
            import media_library as ml

            lib_ent = ml.save_image(
                img_bytes,
                {
                    "source": f"selfie_studio:{cat}_sheet",
                    "prompt": f"{cat_zh}规范素材图：{clean_name}",
                    "final_prompt": sheet_prompt,
                    "model": {"family": model, "backend": f"生图工作室 ({provider})"},
                    "params": {"category": cat, "name": clean_name, "size": sheet_size},
                    "timing": {"gen_sec": round(elapsed_ms / 1000.0, 2), "elapsed_sec": round(elapsed_ms / 1000.0, 2)},
                },
                ext=".png",
                memory_home=memory_home,
            )
            media_id = str(lib_ent.get("id") or "")
        except Exception:
            pass

        _append_history(
            {
                "id": job_id,
                "status": "done",
                "files": [rel_file],
                "mediaId": media_id,
                "model": model,
                "size": sheet_size,
                "ms": elapsed_ms,
                "resolved": {cat: clean_name},
            },
            memory_home=memory_home,
        )
        any_ok = True
        results.append({
            "ok": True,
            "id": job_id,
            "category": cat,
            "name": clean_name,
            "generated": True,
            "file": out_fname,
            "relFile": rel_file,
            "url": f"/api/image-studio/output/{rel_file}",
            "entry": save_res.get("entry"),
            "elapsed_sec": round(elapsed_ms / 1000.0, 1),
        })

    if all_ok:
        shutil.rmtree(staging_dir, ignore_errors=True)

    succeeded_count = sum(1 for r in results if r.get("ok"))
    first_err = next((str(r.get("error") or "") for r in results if not r.get("ok")), "")
    return {
        "ok": bool(any_ok and all_ok),
        "partial": bool(any_ok and not all_ok),
        "stagingId": sid,
        "stagingKept": not all_ok,
        "results": results,
        "succeededCount": succeeded_count,
        "totalCount": len(results),
        "error": first_err if not all_ok else "",
        "elapsed_sec": round(time.time() - t_all, 1),
    }


def import_outfit_from_image(
    images: Sequence[str] | str,
    *,
    name: str = "",
    description: str = "",
    aliases: Optional[Sequence[str] | str] = None,
    tags: Optional[Sequence[str] | str] = None,
    auto_describe: bool = True,
    keep_source_backup: bool = True,
    allow_local: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """
    核心衣柜导入流水线：传入 1~4 张衣服网图 URL / base64 dataUrl（或内部 allow_local=True 的受限本地路径） ->
    可选 VLM 自动拆解服装细节 -> 生成纯白底无脸素体服装三视图 -> 自动入库 library/outfits/<name>/。
    原始含模特的照片仅归档于隐藏子目录 _source_refs/，绝不作为未来自拍参考图上传（杜绝人脸串台）。
    """
    if isinstance(images, str):
        img_list = [images]
    else:
        img_list = [str(x).strip() for x in (images or []) if str(x).strip()]
    if not img_list:
        return {"ok": False, "error": "请提供至少一张衣服图片（本地路径、网图 URL 或上传图片）"}

    root = get_studio_home(memory_home)
    staging_dir = root / "staging" / _rand_id("imp")
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged_paths: List[Path] = []
    staged_bytes: List[Tuple[str, bytes]] = []

    try:
        for idx, src in enumerate(img_list[:4], 1):
            raw_b, ext, load_err = _load_external_image_bytes(
                src,
                allow_local=allow_local,
                memory_home=memory_home,
            )
            if not raw_b:
                return {"ok": False, "error": f"第 {idx} 张图片读取失败：{load_err}"}
            fname = f"src_{idx}{ext}"
            sp = staging_dir / fname
            sp.write_bytes(raw_b)
            staged_paths.append(sp)
            staged_bytes.append((fname, raw_b))

        clean_name = _safe_name(name)
        clean_desc = str(description or "").strip()
        vlm_info: Dict[str, Any] = {}
        if auto_describe and (not clean_name or len(clean_desc) < 25):
            vlm_info = _analyze_outfit_with_vlm(staged_paths, user_name=clean_name, user_desc=clean_desc)
            if not clean_name:
                clean_name = _safe_name(str(vlm_info.get("name") or ""))
            if vlm_info.get("description"):
                vlm_desc = str(vlm_info.get("description") or "").strip()
                clean_desc = f"{vlm_desc}\n补充要求：{clean_desc}" if clean_desc else vlm_desc

        if not clean_name:
            clean_name = f"新穿搭-{_bj_now().strftime('%m%d-%H%M')}"

        def _merge_list(user_val: Any, vlm_val: Any) -> List[str]:
            out_l: List[str] = []
            for src_v in (user_val, vlm_val):
                if isinstance(src_v, list):
                    cand = [str(x).strip() for x in src_v if str(x).strip()]
                elif isinstance(src_v, str):
                    cand = [x.strip() for x in re.split(r"[,，、;；\n]+", src_v) if x.strip()]
                else:
                    cand = []
                for item in cand:
                    if item not in out_l:
                        out_l.append(item)
            return out_l

        eff_aliases = _merge_list(aliases, vlm_info.get("aliases"))
        eff_tags = _merge_list(tags, vlm_info.get("tags"))
        eff_name_en = str(vlm_info.get("nameEn") or "").strip()[:80]
        eff_prompt_en = str(vlm_info.get("promptEn") or vlm_info.get("prompt") or "").strip()
        eff_fields = _sanitize_fields("outfits", vlm_info.get("fields") or {})

        # 生成 3:4 暖白底「隐形人台（ghost mannequin）」服装规范展示图（彻底杜绝素体拉长腿污染）
        cfg = load_config(memory_home)
        api_cfg = cfg.get("api") or {}
        provider = str(api_cfg.get("provider") or "openai-images").strip().lower()
        model = str(api_cfg.get("model") or "gpt-image-2.6-flare").strip()
        out_fname = CANONICAL_SHEET_FILENAMES["outfits"]

        sheet_prompt, sheet_aspect, sheet_size = build_asset_sheet_prompt(
            "outfits",
            {
                "name": clean_name,
                "description": clean_desc,
                "promptEn": eff_prompt_en,
                "fields": eff_fields,
            },
            extra_notes=(description.strip() if description and description.strip() else ""),
        )

        job_id = _rand_id("sheet")
        t0 = time.time()
        _append_history(
            {
                "id": job_id,
                "at": _bj_iso(),
                "ts": round(t0, 3),
                "source": "sheet",
                "status": "running",
                "prompt": f"传图入柜隐形人台服装图「{clean_name}」",
                "finalPrompt": sheet_prompt,
                "aspect": sheet_aspect,
                "size": sheet_size,
                "provider": provider,
                "model": model,
                "refs": [{"kind": "import", "file": fn} for fn, _ in staged_bytes],
            },
            memory_home=memory_home,
        )

        if provider == "gemini-image":
            img_bytes, err = _call_gemini_image(sheet_prompt, staged_paths, api_cfg)
        else:
            img_bytes, err = _call_openai_images(sheet_prompt, staged_paths, api_cfg, size=sheet_size)

        elapsed_ms = int((time.time() - t0) * 1000)
        if not img_bytes:
            _append_history({"id": job_id, "status": "failed", "error": err[:300], "ms": elapsed_ms}, memory_home=memory_home)
            return {"ok": False, "id": job_id, "name": clean_name, "error": err, "ms": elapsed_ms}

        # 建条目并写入隐形人台展示图（设为封面），原始图备份到隐藏子目录 _source_refs/ 避免人脸污染
        up_res = upsert_entry(
            "outfits",
            {
                "id": clean_name,
                "name": clean_name,
                "nameEn": eff_name_en,
                "aliases": eff_aliases,
                "tags": eff_tags,
                "description": clean_desc or f"根据参考图提取并生成隐形人台图的服装「{clean_name}」",
                "promptEn": eff_prompt_en,
                "fields": eff_fields,
                "cover": out_fname,
            },
            memory_home=memory_home,
        )
        if not up_res.get("ok"):
            return {"ok": False, "error": up_res.get("error") or "创建服装条目失败"}

        if keep_source_backup:
            src_bak = root / "library" / "outfits" / clean_name / "_source_refs"
            src_bak.mkdir(parents=True, exist_ok=True)
            for fn, raw_b in staged_bytes:
                (src_bak / fn).write_bytes(raw_b)

        save_res = save_entry_image(
            "outfits",
            clean_name,
            out_fname,
            img_bytes,
            set_cover=True,
            memory_home=memory_home,
        )

        ym = _bj_now().strftime("%Y-%m")
        out_dir = root / "outputs" / ym
        out_dir.mkdir(parents=True, exist_ok=True)
        rel_file = f"{ym}/{job_id}.png"
        (out_dir / f"{job_id}.png").write_bytes(img_bytes)
        sheet_path = root / "library" / "outfits" / clean_name / out_fname

        # 同步入统一作品库
        media_id = ""
        try:
            import media_library as ml

            lib_ent = ml.save_image(
                img_bytes,
                {
                    "source": "selfie_studio:outfit_sheet",
                    "prompt": f"服装隐形人台图：{clean_name}",
                    "final_prompt": sheet_prompt,
                    "model": {"family": model, "backend": f"生图工作室 ({provider})"},
                    "params": {"category": "outfits", "outfit": clean_name, "size": sheet_size},
                    "timing": {"gen_sec": round(elapsed_ms / 1000.0, 2), "elapsed_sec": round(elapsed_ms / 1000.0, 2)},
                },
                ext=".png",
                memory_home=memory_home,
            )
            media_id = str(lib_ent.get("id") or "")
        except Exception:
            pass

        _append_history(
            {
                "id": job_id,
                "status": "done",
                "files": [rel_file],
                "mediaId": media_id,
                "model": model,
                "size": sheet_size,
                "ms": elapsed_ms,
                "resolved": {"outfit": clean_name},
            },
            memory_home=memory_home,
        )
        log.info("👗 传图生成隐形人台服装图并入柜完成 [%s | %.1fs]: %s", model, elapsed_ms / 1000.0, clean_name)
        return {
            "ok": True,
            "id": job_id,
            "name": clean_name,
            "nameEn": eff_name_en,
            "path": str(sheet_path),
            "sheetPath": str(sheet_path),
            "relFile": rel_file,
            "url": f"/api/image-studio/output/{rel_file}",
            "media_id": media_id,
            "entry": save_res.get("entry"),
            "autoExtracted": bool(vlm_info),
            "description": clean_desc,
            "promptEn": eff_prompt_en,
            "fields": eff_fields,
            "aliases": eff_aliases,
            "tags": eff_tags,
            "elapsed_sec": round(elapsed_ms / 1000.0, 1),
        }
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


# ==============================================================================
# 7. 标签解析器：[SELFIE: ...]（供 QQ 私聊 / 自主主动分享顺手发图）
# ==============================================================================

def _parse_selfie_tag_payload(raw: str) -> Tuple[Dict[str, str], str]:
    opts: Dict[str, str] = {}
    body = str(raw or "").strip()
    if "|" in body:
        head, tail = body.split("|", 1)
        if "=" in head:
            for seg in re.split(r"[,，;；]+", head):
                seg = seg.strip()
                if "=" not in seg:
                    continue
                k, v = seg.split("=", 1)
                kl = k.strip().lower()
                vl = v.strip()
                if not vl:
                    continue
                if kl in ("char", "character", "chars", "角色"):
                    opts["characters"] = vl
                elif kl in ("outfit", "cloth", "dress", "服装", "穿搭"):
                    opts["outfit"] = vl
                elif kl in ("hair", "hairstyle", "发型"):
                    opts["hair"] = vl
                elif kl in ("shoe", "shoes", "footwear", "鞋", "鞋履"):
                    opts["shoe"] = vl
                elif kl in ("scene", "bg", "场景"):
                    opts["scene"] = vl
                elif kl in ("prop", "props", "道具"):
                    opts["props"] = vl
                elif kl in ("situation", "sit", "情境"):
                    opts["situation"] = vl
                elif kl in ("expression", "exp", "表情", "神态"):
                    opts["expression"] = vl
                elif kl in ("pose", "动作"):
                    opts["pose"] = vl
                elif kl in ("shot", "camera", "镜头"):
                    opts["shot"] = vl
                elif kl in ("light", "lighting", "光线"):
                    opts["light"] = vl
                elif kl in ("ar", "aspect", "比例"):
                    opts["aspect"] = vl
                elif kl in ("style", "profile", "画风"):
                    opts["style_profile"] = vl
                elif kl in ("mode", "模式"):
                    opts["mode"] = vl.lower()
                elif kl in ("res", "resolution", "分辨率"):
                    opts["resolution"] = vl.lower()
                elif kl in ("fidelity", "input_fidelity", "保真"):
                    opts["input_fidelity"] = vl.lower()
                elif kl in ("bg", "background", "背景底"):
                    opts["background"] = vl.lower()
                elif kl in ("head_only", "headonly", "仅头图"):
                    opts["head_only"] = vl.lower()
                elif kl in ("collage", "duo_collage", "拼图"):
                    opts["duo_collage"] = vl.lower()
                elif kl in ("no_hat", "remove_hat", "摘帽"):
                    opts["remove_hat"] = vl.lower()
                elif kl in ("no_outer", "remove_outer", "脱外套"):
                    opts["remove_outer"] = vl.lower()
            body = tail.strip()
    return opts, body


def _parse_bool_opt(val: str) -> Optional[bool]:
    s = str(val or "").strip().lower()
    if s in ("1", "true", "yes", "on", "是", "开"):
        return True
    if s in ("0", "false", "no", "off", "否", "关"):
        return False
    return None


def has_selfie_tag(text: str) -> bool:
    return bool(text and "[SELFIE" in text.upper())


def resolve_selfie_tags(
    text: str,
    *,
    allow_exec: bool = True,
    max_selfies: int = 1,
    source: str = "chat_auto",
    enforce_policy: bool = True,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Tuple[str, List[Dict[str, Any]]]:
    """解析回复里的 [SELFIE: ...] 标签，拍好后原地替换为 [IMAGE: 路径]（含余额友好话术与主动时效保护）。"""
    if not has_selfie_tag(text):
        return text, []

    hits: List[Dict[str, Any]] = []

    def _repl(match: re.Match[str]) -> str:
        raw_desc = match.group(1).strip()
        if not allow_exec or not raw_desc or len(hits) >= max_selfies:
            return ""
        opts, desc = _parse_selfie_tag_payload(raw_desc)
        if not desc:
            return ""
        res = generate_image(
            desc,
            characters=opts.get("characters") or None,
            outfit=opts.get("outfit", ""),
            hair=opts.get("hair", ""),
            shoe=opts.get("shoe", ""),
            scene=opts.get("scene", ""),
            props=opts.get("props") or None,
            situation=opts.get("situation", ""),
            expression=opts.get("expression", ""),
            pose=opts.get("pose", ""),
            shot=opts.get("shot", ""),
            light=opts.get("light", ""),
            aspect=opts.get("aspect", ""),
            style_profile=opts.get("style_profile", ""),
            scene_only=(opts.get("mode") in ("scene", "scenery", "空镜")),
            head_only=_parse_bool_opt(opts.get("head_only", "")),
            duo_collage=_parse_bool_opt(opts.get("duo_collage", "")),
            remove_hat=bool(_parse_bool_opt(opts.get("remove_hat", ""))),
            remove_outer=bool(_parse_bool_opt(opts.get("remove_outer", ""))),
            resolution=opts.get("resolution", ""),
            input_fidelity=opts.get("input_fidelity", ""),
            background=opts.get("background", ""),
            source=source,
            enforce_policy=enforce_policy,
            memory_home=memory_home,
        )
        if res.get("stale_skipped"):
            log.info("📸 主动自拍因跨时段/超时跳过发送（原图已留相册）: %s", res.get("stale_reason"))
            return ""
        if res.get("ok") and res.get("path"):
            hits.append(res)
            return f"\n[IMAGE: {res['path']}]\n"
        if res.get("blocked_by_policy") or res.get("cancelled"):
            log.info("📸 自拍标签跳过 (%s): %s", source, res.get("error"))
            return ""
        if res.get("quota_exceeded"):
            return "\n（手机好像没电、生图余额用完啦，充完再拍给你看~）\n"
        return f"\n（自拍小翻车：{res.get('error', '未知异常')}）\n"

    out = SELFIE_TAG_RE.sub(_repl, text)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, hits


def has_save_outfit_tag(text: str) -> bool:
    return bool(text and "[SAVE_OUTFIT" in text.upper())


def resolve_save_outfit_tags(
    text: str,
    *,
    allow_exec: bool = True,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    解析 [SAVE_OUTFIT: ...] 标签，将本地图/网图一键生成无脸素体服装三视图并入衣柜，返回结果附带三视图 [IMAGE: 路径]。
    支持格式：
      - [SAVE_OUTFIT: name=衣服名 | 本地路径或URL | 可选补充说明]
      - [SAVE_OUTFIT: 衣服名 | 本地路径或URL | 可选补充说明]
      - [SAVE_OUTFIT: 本地路径或URL]
    """
    if not has_save_outfit_tag(text):
        return text, []

    hits: List[Dict[str, Any]] = []

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1).strip()
        if not allow_exec or not raw or len(hits) >= 1:
            return ""
        parts = [p.strip() for p in raw.split("|") if p.strip()]
        name, desc, aliases, tags = "", "", "", ""
        imgs: List[str] = []

        def _looks_like_img(s: str) -> bool:
            sl = s.lower()
            return (
                sl.startswith(("http://", "https://", "file:///"))
                or bool(re.match(r"^[a-zA-Z]:[\\/]", s))
                or any(sl.endswith(ext) for ext in IMAGE_EXTS)
            )

        for seg in parts:
            if "=" in seg and not _looks_like_img(seg):
                for kv in re.split(r"[,，;；]+", seg):
                    if "=" not in kv:
                        continue
                    k, v = kv.split("=", 1)
                    kl, vl = k.strip().lower(), v.strip()
                    if kl in ("name", "outfit", "衣服", "名称"):
                        name = vl
                    elif kl in ("img", "image", "src", "url", "path", "图"):
                        imgs.append(vl)
                    elif kl in ("desc", "note", "说明", "描述"):
                        desc = vl
                    elif kl in ("aliases", "alias", "别名"):
                        aliases = vl
                    elif kl in ("tags", "tag", "标签"):
                        tags = vl
            elif _looks_like_img(seg):
                imgs.append(seg)
            elif not name:
                name = seg
            else:
                desc = f"{desc} {seg}".strip() if desc else seg

        if not imgs:
            return "\n（入柜失败：未检测到有效衣服图片路径或链接）\n"
        res = import_outfit_from_image(
            imgs,
            name=name,
            description=desc,
            aliases=aliases or None,
            tags=tags or None,
            auto_describe=True,
            allow_local=True,
            memory_home=memory_home,
        )
        if res.get("ok") and res.get("sheetPath"):
            hits.append(res)
            return f"\n（已生成隐形人台展示图并收录进衣柜「{res['name']}」，耗时 {res.get('elapsed_sec')}s）\n[IMAGE: {res['sheetPath']}]\n"
        return f"\n（服装入柜失败：{res.get('error', '未知异常')}）\n"

    out = SAVE_OUTFIT_TAG_RE.sub(_repl, text)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, hits


def get_overview(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    cfg = load_config(memory_home)
    lib = list_library(memory_home)
    presets = load_presets(memory_home)
    hist = list_history(limit=36, memory_home=memory_home)
    live = _read_live_xiaoxi_context(memory_home)
    today = _bj_date()
    today_cnt = sum(
        1 for h in hist
        if h.get("status") == "done" and h.get("source") != "sheet" and str(h.get("at") or "").startswith(today)
    )
    return {
        "ok": True,
        "config": mask_config_for_ui(cfg),
        "library": lib,
        "presets": presets,
        "history": hist,
        "live": live,
        "visualStateTtl": get_active_visual_state(cfg, memory_home=memory_home),
        "assetFieldDefs": ASSET_FIELD_DEFS,
        "categoryLabels": CATEGORY_LABELS,
        "sheetCategories": list(SHEET_CATEGORIES),
        "stats": {
            "todayCount": today_cnt,
            "dailyLimit": int((cfg.get("policy") or {}).get("dailyLimit", 24) or 24),
            "characters": len(lib["characters"]),
            "outfits": len(lib["outfits"]),
            "hairs": len(lib["hairs"]),
            "shoes": len(lib["shoes"]),
            "poses": len(lib["poses"]),
            "scenes": len(lib["scenes"]),
            "props": len(lib["props"]),
            "historyTotal": len(hist),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="XiaoXi Image Studio CLI (multi-ref character-consistent selfie studio)")
    parser.add_argument("--prompt", default="", help="Scene/selfie description")
    parser.add_argument("--char", default="", help="Character name/alias (default: 大肥鱼Q版)")
    parser.add_argument("--outfit", default="", help="Outfit name/alias")
    parser.add_argument("--hair", default="", help="Hairstyle asset name/alias")
    parser.add_argument("--shoe", default="", help="Footwear replacement asset name/alias")
    parser.add_argument("--pose-asset", default="", help="Pose mannequin asset name/alias")
    parser.add_argument("--scene", default="", help="Scene name/alias")
    parser.add_argument("--props", default="", help="Comma-separated prop names")
    parser.add_argument("--situation", default="")
    parser.add_argument("--expression", default="")
    parser.add_argument("--pose", default="")
    parser.add_argument("--shot", default="")
    parser.add_argument("--light", default="")
    parser.add_argument("--aspect", default="", help="1:1|3:4|4:3|2:3|3:2|16:9")
    parser.add_argument("--style", default="", choices=["", "chibi", "anime"])
    parser.add_argument("--source", default="cli")
    parser.add_argument("--preview", action="store_true", help="Only preview composed prompt & refs without calling API")
    parser.add_argument("--sheet", nargs=2, metavar=("CATEGORY", "ID"), help="Generate turnaround sheet for characters/outfits")
    parser.add_argument("--import-outfit", nargs="+", metavar="IMG_OR_URL", help="Import 1-4 local images or web URLs, auto-generate faceless 3-view outfit sheet, and save into wardrobe")
    parser.add_argument("--name", default="", help="Outfit name for --import-outfit (auto-named by vision model if omitted)")
    parser.add_argument("--desc", default="", help="Optional extra clothing description/notes for --import-outfit")
    parser.add_argument("--aliases", default="", help="Comma-separated aliases for --import-outfit")
    parser.add_argument("--tags", default="", help="Comma-separated tags for --import-outfit")
    parser.add_argument("--no-auto-describe", action="store_true", help="Skip vision auto-description when importing outfit")
    parser.add_argument("--list-outfits", action="store_true", help="List all outfits currently in XiaoXi's wardrobe")
    args = parser.parse_args()

    if args.list_outfits:
        lib = list_library()
        rows = [
            {
                "name": o["name"],
                "aliases": o["aliases"],
                "tags": o["tags"],
                "hasSheet": o["hasSheet"],
                "images": o["images"],
            }
            for o in lib["outfits"]
        ]
        print(json.dumps({"ok": True, "count": len(rows), "outfits": rows}, ensure_ascii=False, indent=2))
        sys.exit(0)

    if args.import_outfit:
        res = import_outfit_from_image(
            args.import_outfit,
            name=args.name,
            description=args.desc,
            aliases=args.aliases or None,
            tags=args.tags or None,
            auto_describe=not args.no_auto_describe,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res.get("ok") else 1)

    if args.sheet:
        res = generate_turnaround_sheet(args.sheet[0], args.sheet[1])
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res.get("ok") else 1)

    if not args.prompt.strip():
        print(json.dumps({"ok": False, "error": "请提供 --prompt 画面描述"}, ensure_ascii=False))
        sys.exit(1)

    if args.preview:
        plan = compose_shot(
            args.prompt,
            characters=args.char or None,
            outfit=args.outfit,
            hair=args.hair,
            shoe=args.shoe,
            pose_asset=args.pose_asset,
            scene=args.scene,
            props=args.props or None,
            situation=args.situation,
            expression=args.expression,
            pose=args.pose,
            shot=args.shot,
            light=args.light,
            aspect=args.aspect,
            style_profile=args.style,
            source=args.source,
        )
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        sys.exit(0)

    res = generate_image(
        args.prompt,
        characters=args.char or None,
        outfit=args.outfit,
        hair=args.hair,
        shoe=args.shoe,
        pose_asset=args.pose_asset,
        scene=args.scene,
        props=args.props or None,
        situation=args.situation,
        expression=args.expression,
        pose=args.pose,
        shot=args.shot,
        light=args.light,
        aspect=args.aspect,
        style_profile=args.style,
        source=args.source,
        enforce_policy=False,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
