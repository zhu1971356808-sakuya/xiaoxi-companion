#!/usr/bin/env python3
"""小汐 QQ 空间（QZone）全功能引擎与 CLI。

完全基于本机 SnowLuma OneBot 11 原生空间接口（零 Cookie / g_tk 逆向）：
- send_qzone_msg / delete_qzone_msg / set_qzone_msg_right
- get_qzone_msg_list / get_qzone_msg_detail / comment_qzone

核心能力：
1. 三种发布模式（默认 master_only 仅主人可见 ugc_right=16 安全试跑，可随时切 draft_confirm 草稿确认或 friends 好友可见 ugc_right=4）；
2. 三大配图源全打通：
   - 真实零成本素材：鱼鱼窝 3D 小屋实景抓拍 / SVG 涂鸦转 PNG / 大肥鱼配字工坊 / B站封面 / 语义表情包；
   - 本地统一画廊：自动从 ~/.xiaoxi-memory/gallery/ 挑选未晒过的 Krea 2 成品（0 等待，自动去重）；
   - 按需新画 AI 原创图：优先云端 Krea 2（Colab），遇临时 503 时可选平滑回退官方 Gemini Image API；
3. 真实生活流配文（仅使用官方 Gemini API，绝不碰 agy），杜绝 AI 尬吹与隐私泄露；
4. 仅巡检小汐自己说说的评论区，发现主人留言时自动拟定小汐风格回复并评论（不碰主人自己的空间动态）。
"""
from __future__ import annotations

import argparse
import base64
import datetime
import io
import json
import logging
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

log = logging.getLogger("xiaoxi-qzone")

CONFIG_PATH = HERE / "config.json"
DEFAULT_MEMORY_HOME = Path.home() / ".xiaoxi-memory"
_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))
_SELFIE_SOURCE_ALIASES: Tuple[str, ...] = ("selfie_studio", "selfie", "studio_selfie", "ootd")

_QZONE_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,}|gh[ous]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AQ\.[A-Za-z0-9_\-]{12,}|\bSESSDATA\b|\bbili_jct\b|\bac_time_value\b|\baccess_token\b)",
    re.IGNORECASE,
)
_QZONE_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>]{2,}")
_QZONE_UNIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home|etc|var|opt|root|tmp|mnt|proc)/[^\s\"'<>]+")
_QZONE_CN_DIGIT_MAP = str.maketrans({
    "零": "0", "〇": "0", "洞": "0",
    "一": "1", "壹": "1", "幺": "1",
    "二": "2", "贰": "2", "两": "2",
    "三": "3", "叁": "3",
    "四": "4", "肆": "4",
    "五": "5", "伍": "5",
    "六": "6", "陆": "6",
    "七": "7", "柒": "7", "拐": "7",
    "八": "8", "捌": "8",
    "九": "9", "玖": "9", "勾": "9",
    "０": "0", "１": "1", "２": "2", "３": "3", "４": "4",
    "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
})
_QZONE_STATIC_PRIVATE_NUMS = {
    "100000001",
    "100000002",
    "100000005",
    "100000004",
    "100000003",
    "200000001",
    "200000002",
}
_QZONE_CONTACT_NUM_RE = re.compile(
    r"(?:qq|扣扣|企鹅|🐧|q号|群号|加我|加他|联系我|联系他)[^\n]{0,12}?\d[\d\s\-_./·]{5,14}",
    re.IGNORECASE,
)


def _bj_now() -> datetime.datetime:
    """统一使用北京时间 (UTC+8)，避免宿主机系统时区漂移导致静默窗/窗口判断出错。"""
    return datetime.datetime.now(_BJ_TZ)


def _bj_dt(ts: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(float(ts), tz=_BJ_TZ)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val or 0)
    except Exception:
        return default


def _collect_private_numbers(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    c = _load_cfg(cfg)
    nums = set(_QZONE_STATIC_PRIVATE_NUMS)
    bot_v = str(c.get("bot_uin") or "").strip()
    if bot_v.isdigit() and len(bot_v) >= 6:
        nums.add(bot_v)
    for k in ("master_uins", "allow_groups"):
        for item in (c.get(k) or []):
            v = str(item or "").strip()
            if v.isdigit() and len(v) >= 6:
                nums.add(v)
    return sorted(nums)


def _guard_outgoing_qzone_text(
    text: str,
    cfg: Optional[Dict[str, Any]] = None,
    is_master_only: bool = True,
) -> Tuple[bool, str, str]:
    """出口隐私安全闸门：拦截 API 密钥/Cookie、本机 Unix/Windows 路径，以及非仅主人可见时的主人 QQ/隐私号码。"""
    clean = str(text or "").strip()
    if not clean:
        return False, "", "empty_text"

    c = _load_cfg(cfg)
    raw_token = str(c.get("access_token") or "").strip()
    if raw_token and len(raw_token) >= 6 and raw_token in clean:
        return False, "", "blocked_access_token"
    if _QZONE_SECRET_RE.search(clean):
        return False, "", "blocked_secret_key"
    if _QZONE_WIN_PATH_RE.search(clean) or _QZONE_UNIX_PATH_RE.search(clean):
        return False, "", "blocked_local_path"

    if not is_master_only:
        translated = clean.translate(_QZONE_CN_DIGIT_MAP)
        digits_only = re.sub(r"\D+", "", translated)
        for num in _collect_private_numbers(c):
            if num in clean or num in digits_only:
                return False, "", f"blocked_private_number:{num[:3]}***"
        if _QZONE_CONTACT_NUM_RE.search(translated):
            return False, "", "blocked_qq_contact_pattern"

    return True, clean, ""


def _is_safe_bili_image_url(url: str) -> bool:
    """严格校验 B 站封面地址为 https://*.hdslb.com 或 https://*.bilibili.com，防止 SSRF。"""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False
        return (
            host == "hdslb.com"
            or host.endswith(".hdslb.com")
            or host == "bilibili.com"
            or host.endswith(".bilibili.com")
        )
    except Exception:
        return False


class _SafeBiliImageRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not _is_safe_bili_image_url(newurl):
            raise urllib.error.URLError(f"拒绝重定向至非允许域名: {newurl[:80]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_qzone_media_roots(cfg: Optional[Dict[str, Any]] = None) -> List[Path]:
    c = _load_cfg(cfg)
    mh = _memory_home(c)
    ws = Path(str(c.get("workspace_dir") or HERE))
    roots = [
        mh / "qzone_media",
        mh / "image_studio",
        mh / "gallery",
        mh / "paintings",
        mh / "memes_pack",
        mh / "phone_snaps",
        mh / "game_highlights_img",
        mh / "tmp_imgs",
        HERE / "tmp_imgs",
        ws / "tmp_imgs",
    ]
    out: List[Path] = []
    seen: set = set()
    for r in roots:
        try:
            rp = r.resolve()
            key = os.path.normcase(str(rp))
            if key not in seen:
                seen.add(key)
                out.append(rp)
        except Exception:
            continue
    return out


def _is_allowed_local_qzone_image(path: Path, cfg: Optional[Dict[str, Any]] = None) -> bool:
    try:
        rp = path.resolve()
    except Exception:
        return False
    for root in _safe_qzone_media_roots(cfg):
        try:
            rp.relative_to(root)
            return True
        except ValueError:
            continue
    return False

UGC_RIGHT_LABELS: Dict[int, str] = {
    1: "所有人可见",
    4: "好友可见",
    16: "仅主人可见",
    64: "仅自己可见",
    128: "部分好友不可见",
}

DEFAULT_SETTINGS: Dict[str, Any] = {
    "enabled": True,
    "mode": "master_only",  # master_only (16) | draft_confirm | friends (4)
    "auto_reply_comments": True,
    "daily_limit": 5,
    "min_interval_hours": 2.5,
    "source_real_assets": True,
    "source_gallery": True,
    "source_ai_draw": True,
    "ai_draw_fallback_gemini": True,
}

_STATE_LOCK = threading.RLock()
_TAG_QZONE_RE = re.compile(r"\[QZONE\s*:\s*([^\]]+)\]", re.IGNORECASE)


# --------------------------------------------------------------------------- config & state
def _load_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _memory_home(cfg: Optional[Dict[str, Any]] = None) -> Path:
    c = _load_cfg(cfg)
    return Path(str(c.get("memory_home") or DEFAULT_MEMORY_HOME))


def _state_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return _memory_home(cfg) / "qzone_state.json"


def _media_cache_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    d = _memory_home(cfg) / "qzone_media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _master_uins(cfg: Optional[Dict[str, Any]] = None) -> List[int]:
    c = _load_cfg(cfg)
    raw = c.get("master_uins") or [100000001]
    out: List[int] = []
    for u in raw:
        try:
            v = int(u)
            if v > 0 and v not in out:
                out.append(v)
        except Exception:
            pass
    return out or [100000001]


def _bot_uin(cfg: Optional[Dict[str, Any]] = None) -> int:
    c = _load_cfg(cfg)
    try:
        return int(c.get("bot_uin") or 100000002)
    except Exception:
        return 100000002


def _default_state() -> Dict[str, Any]:
    return {
        "settings": dict(DEFAULT_SETTINGS),
        "drafts": [],
        "published_log": [],
        "shared_media_ids": [],
        "shared_topics": [],
        "replied_comment_ids": [],
        "replied_comments_log": [],
        "comment_baseline_seeded": False,
        "last_auto_post_ts": 0.0,
        "next_auto_post_after_ts": 0.0,
        "next_auto_post_date": "",
        "last_comment_poll_ts": 0.0,
    }


def load_state(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _STATE_LOCK:
        p = _state_path(cfg)
        st = _default_state()
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    st.update(raw)
                    s_merged = dict(DEFAULT_SETTINGS)
                    if isinstance(raw.get("settings"), dict):
                        s_merged.update(raw["settings"])
                    st["settings"] = s_merged
            except Exception as exc:
                log.warning("读取 qzone_state.json 失败，使用默认状态: %s", exc)
        return st


def _save_state(st: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> None:
    with _STATE_LOCK:
        p = _state_path(cfg)
        p.parent.mkdir(parents=True, exist_ok=True)
        # 控制历史列表体积
        st["drafts"] = list(st.get("drafts") or [])[-40:]
        st["published_log"] = list(st.get("published_log") or [])[-120:]
        st["shared_media_ids"] = list(dict.fromkeys(st.get("shared_media_ids") or []))[-200:]
        st["shared_topics"] = list(dict.fromkeys(st.get("shared_topics") or []))[-120:]
        st["replied_comment_ids"] = list(dict.fromkeys(st.get("replied_comment_ids") or []))[-500:]
        st["replied_comments_log"] = list(st.get("replied_comments_log") or [])[-120:]
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
            last_exc: Optional[Exception] = None
            for attempt in range(5):
                try:
                    os.replace(tmp, p)
                    last_exc = None
                    break
                except PermissionError as exc:
                    last_exc = exc
                    time.sleep(0.05 * (attempt + 1))
            if last_exc is not None:
                raise last_exc
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            raise


def get_settings(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return dict(load_state(cfg).get("settings") or DEFAULT_SETTINGS)


def update_settings(patch: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _STATE_LOCK:
        st = load_state(cfg)
        s = dict(st["settings"])
        if "enabled" in patch:
            s["enabled"] = bool(patch["enabled"])
        if "mode" in patch:
            m = str(patch["mode"] or "").strip().lower()
            if m in ("master_only", "draft_confirm", "friends"):
                s["mode"] = m
        if "auto_reply_comments" in patch:
            s["auto_reply_comments"] = bool(patch["auto_reply_comments"])
        if "daily_limit" in patch:
            try:
                s["daily_limit"] = max(1, min(5, int(patch["daily_limit"])))
            except Exception:
                pass
        if "min_interval_hours" in patch:
            try:
                old_gap = float(s.get("min_interval_hours", DEFAULT_SETTINGS["min_interval_hours"]))
                new_gap = max(1.0, min(24.0, float(patch["min_interval_hours"])))
                s["min_interval_hours"] = new_gap
                if new_gap < old_gap:
                    last_ts = float(st.get("last_auto_post_ts") or 0.0)
                    cur_next = float(st.get("next_auto_post_after_ts") or 0.0)
                    if last_ts > 0:
                        clamped = last_ts + new_gap * 3600.0
                        if cur_next > clamped:
                            st["next_auto_post_after_ts"] = clamped
                    else:
                        st["next_auto_post_after_ts"] = 0.0
            except Exception:
                pass
        for k in ("source_real_assets", "source_gallery", "source_ai_draw", "ai_draw_fallback_gemini"):
            if k in patch:
                s[k] = bool(patch[k])
        st["settings"] = s
        _save_state(st, cfg)
        return {"ok": True, "settings": s}


def _resolve_right_for_mode(
    mode: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    explicit_right: Optional[int] = None,
    explicit_targets: Optional[Sequence[int]] = None,
) -> Tuple[int, Optional[List[int]]]:
    masters = [int(x) for x in (explicit_targets or _master_uins(cfg))]
    if explicit_right is not None:
        r = int(explicit_right)
        if r in (16, 128):
            return r, masters
        if r in (1, 4, 64):
            return r, None
    m = str(mode or "master_only").strip().lower()
    if m == "friends":
        return 4, None
    if m == "public":
        return 1, None
    if m == "private_self":
        return 64, None
    return 16, masters


# --------------------------------------------------------------------------- SnowLuma OneBot client
def ob_call(action: str, params: Optional[Dict[str, Any]] = None, cfg: Optional[Dict[str, Any]] = None, timeout: float = 45.0) -> Dict[str, Any]:
    """直连本机 SnowLuma OneBot 11 HTTP API（强制绕过代理）。"""
    c = _load_cfg(cfg)
    port = int(c.get("http_port") or 3010)
    token = str(c.get("access_token") or "").strip()
    url = f"http://127.0.0.1:{port}/{action.lstrip('/')}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(params or {}, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
            return {"status": "failed", "retcode": -1, "wording": "invalid json"}
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return {"status": "failed", "retcode": e.code, "wording": f"HTTP {e.code}: {body}"}
    except Exception as exc:
        return {"status": "failed", "retcode": -1, "wording": str(exc)[:300]}


def _encode_image_for_qzone(img_ref: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """将本地白名单媒体目录内的合法图片编码为 SnowLuma 可直接上传的 `base64://...`，禁止读取任意本地路径。"""
    ref = str(img_ref or "").strip()
    if not ref:
        return None
    if ref.startswith("base64://"):
        return ref
    if ref.startswith(("http://", "https://")):
        return ref
    if ref.startswith("file:///"):
        ref = ref[8:]
    elif ref.startswith("file://"):
        ref = ref[7:]
    p = Path(ref)
    if not p.is_file():
        return None
    if not _is_allowed_local_qzone_image(p, cfg):
        log.warning("拦截非白名单目录本地图片读取: %s", p)
        return None
    try:
        if p.stat().st_size > 20 * 1024 * 1024:
            log.warning("QQ 空间配图体积超过 20MB 上限，拒绝编码: %s", p)
            return None
        raw = p.read_bytes()
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im_check:
            im_fmt = (im_check.format or "").upper()
            im_check.verify()

        # GIF 保留动图原字节（只要不超过 6MB 且确认为合法 GIF）
        if im_fmt == "GIF" and len(raw) <= 6 * 1024 * 1024:
            return "base64://" + base64.b64encode(raw).decode("ascii")
        # 超过 2.8MB 或 WebP 时转为高质量 JPEG 压缩，确保 QQ 空间切片上传稳定快速
        if len(raw) > int(2.8 * 1024 * 1024) or im_fmt == "WEBP":
            with Image.open(io.BytesIO(raw)) as im:
                if max(im.size) > 2048:
                    im.thumbnail((2048, 2048))
                rgb = im.convert("RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=90, optimize=True)
                raw = buf.getvalue()
        return "base64://" + base64.b64encode(raw).decode("ascii")
    except Exception as exc:
        log.warning("编码 QQ 空间配图失败 (%s): %s", p, exc)
        return None


def list_remote_posts(cfg: Optional[Dict[str, Any]] = None, *, pos: int = 0, num: int = 20) -> Dict[str, Any]:
    res = ob_call("get_qzone_msg_list", {"pos": int(pos), "num": int(num)}, cfg, timeout=20.0)
    ok = res.get("status") == "ok" and int(res.get("retcode") or 0) == 0
    if not ok:
        return {"ok": False, "error": res.get("wording") or res.get("message") or "拉取空间说说失败", "total": 0, "posts": []}
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    msglist = data.get("msglist") if isinstance(data.get("msglist"), list) else []
    st = load_state(cfg)
    local_by_tid = {str(x.get("tid") or ""): x for x in (st.get("published_log") or []) if x.get("tid")}
    posts: List[Dict[str, Any]] = []
    for it in msglist:
        if not isinstance(it, dict):
            continue
        tid = str(it.get("tid") or "")
        loc = local_by_tid.get(tid) or {}
        ts_val = _safe_int(it.get("time"))
        time_str = _bj_dt(ts_val).strftime("%Y-%m-%d %H:%M") if ts_val else loc.get("time", "")
        ugc_r = loc.get("ugc_right")
        if ugc_r is None:
            ugc_r = 64 if it.get("is_private") else None
        posts.append(
            {
                "tid": tid,
                "content": str(it.get("content") or ""),
                "time": ts_val,
                "time_str": time_str,
                "comment_num": int(it.get("comment_num") or 0),
                "is_private": bool(it.get("is_private")),
                "images": list(it.get("images") or []),
                "ugc_right": ugc_r,
                "ugc_right_label": UGC_RIGHT_LABELS.get(int(ugc_r), "好友/公开") if ugc_r is not None else ("仅自己可见" if it.get("is_private") else "已发布"),
                "image_source": loc.get("image_source") or "",
                "media_id": loc.get("media_id") or "",
                "trigger": loc.get("trigger") or "",
                "topic": loc.get("topic") or "",
                "track": loc.get("track") or _infer_record_track(loc),
            }
        )
    return {"ok": True, "total": int(data.get("total") or len(posts)), "posts": posts}


def get_post_detail(tid: str, cfg: Optional[Dict[str, Any]] = None, *, pos: int = 0, num: int = 30) -> Dict[str, Any]:
    t = str(tid or "").strip()
    if not t:
        return {"ok": False, "error": "缺少说说 tid"}
    res = ob_call("get_qzone_msg_detail", {"tid": t, "pos": int(pos), "num": int(num)}, cfg, timeout=20.0)
    ok = res.get("status") == "ok" and int(res.get("retcode") or 0) == 0
    if not ok:
        return {"ok": False, "error": res.get("wording") or res.get("message") or "拉取说说详情失败"}
    return {"ok": True, "detail": res.get("data") or {}}


def publish_post(
    content: str,
    *,
    images: Optional[Sequence[str]] = None,
    ugc_right: Optional[int] = None,
    target_uins: Optional[Sequence[int]] = None,
    mode: str = "",
    image_source: str = "",
    media_id: str = "",
    topic: str = "",
    track: str = "",
    trigger: str = "manual",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """真实调用 SnowLuma `send_qzone_msg` 发表说说，并记录防重与本地历史。"""
    text = str(content or "").strip()
    if not text:
        return {"ok": False, "error": "说说正文不能为空"}
    st_cur = load_state(cfg)
    eff_mode = mode or str(st_cur["settings"].get("mode") or "master_only")
    right, targets = _resolve_right_for_mode(
        eff_mode, cfg, explicit_right=ugc_right, explicit_targets=target_uins
    )
    master_set = set(_master_uins(cfg))
    is_master_only = (int(right) == 64) or (
        int(right) == 16 and bool(targets) and set(int(u) for u in targets).issubset(master_set)
    )
    ok_g, clean_text, block_reason = _guard_outgoing_qzone_text(text, cfg, is_master_only=is_master_only)
    if not ok_g:
        log.warning("🛡️ QQ 空间说说出口安全拦截 [right=%s, reason=%s]", right, block_reason)
        return {"ok": False, "error": f"说说内容触发安全隐私拦截：{block_reason}"}
    text = clean_text

    encoded_imgs: List[str] = []
    local_paths: List[str] = []
    for img in (images or [])[:9]:
        s = str(img or "").strip()
        if not s:
            continue
        enc = _encode_image_for_qzone(s, cfg=cfg)
        if enc:
            encoded_imgs.append(enc)
            local_paths.append(s)

    params: Dict[str, Any] = {
        "content": text,
        "ugc_right": int(right),
    }
    if encoded_imgs:
        params["images"] = encoded_imgs
    if right in (16, 128) and targets:
        params["target_uins"] = [int(u) for u in targets]

    res = ob_call("send_qzone_msg", params, cfg, timeout=60.0)
    ok = res.get("status") == "ok" and int(res.get("retcode") or 0) == 0
    if not ok:
        err = str(res.get("wording") or res.get("message") or f"retcode={res.get('retcode')}")
        return {"ok": False, "error": f"发说说失败：{err}", "raw": res}

    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    tid = str(data.get("tid") or data.get("id") or "")
    now_ts = time.time()
    rec = {
        "tid": tid,
        "ts": now_ts,
        "time": _bj_dt(now_ts).strftime("%Y-%m-%d %H:%M:%S"),
        "content": text,
        "images": local_paths,
        "image_count": len(encoded_imgs),
        "image_source": image_source,
        "media_id": media_id,
        "ugc_right": int(right),
        "ugc_right_label": UGC_RIGHT_LABELS.get(int(right), str(right)),
        "target_uins": targets or [],
        "trigger": trigger,
        "topic": topic,
        "track": str(track or _infer_record_track({"image_source": image_source, "topic": topic})),
    }
    with _STATE_LOCK:
        st = load_state(cfg)
        st["published_log"].append(rec)
        if media_id:
            st["shared_media_ids"].append(media_id)
        if topic:
            st["shared_topics"].append(topic)
            if str(topic).startswith("game_hl:"):
                try:
                    import xiaoxi_game_bus as _xgb_qz

                    _xgb_qz.mark_game_highlight_used(str(topic).split(":", 1)[1], cfg=cfg)
                except Exception:
                    pass
        if trigger == "auto":
            st["last_auto_post_ts"] = now_ts
        _save_state(st, cfg)

    # 同步记一条轻内心笔记到 life_state（不阻塞主流程）
    try:
        from life_state import LifeStateManager

        mgr = LifeStateManager(str(_memory_home(cfg)), _load_cfg(cfg))
        mgr.add_mind_note(
            source_type="qzone_post",
            source_detail=f"发了条 QQ 空间说说（{rec['ugc_right_label']}）",
            inner_note=f"发了条空间说说：{text[:70]}",
            mood_shift="happy",
            woke_main=False,
        )
    except Exception:
        pass

    log.info("📮 QQ 空间说说已发表 [tid=%s, right=%s, imgs=%d, trigger=%s]", tid, right, len(encoded_imgs), trigger)
    return {"ok": True, "tid": tid, "record": rec}


def delete_post(tid: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    t = str(tid or "").strip()
    if not t:
        return {"ok": False, "error": "缺少 tid"}
    res = ob_call("delete_qzone_msg", {"tid": t}, cfg, timeout=20.0)
    ok = res.get("status") == "ok" and int(res.get("retcode") or 0) == 0
    if not ok:
        return {"ok": False, "error": str(res.get("wording") or res.get("message") or "删除失败")}
    with _STATE_LOCK:
        st = load_state(cfg)
        st["published_log"] = [x for x in (st.get("published_log") or []) if str(x.get("tid") or "") != t]
        _save_state(st, cfg)
    return {"ok": True, "tid": t}


def update_post_right(
    tid: str,
    ugc_right: int,
    *,
    target_uins: Optional[Sequence[int]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    t = str(tid or "").strip()
    if not t:
        return {"ok": False, "error": "缺少 tid"}
    r = int(ugc_right)
    params: Dict[str, Any] = {"tid": t, "ugc_right": r}
    targets: List[int] = []
    if r in (16, 128):
        targets = [int(u) for u in (target_uins or _master_uins(cfg))]
        params["target_uins"] = targets
    res = ob_call("set_qzone_msg_right", params, cfg, timeout=20.0)
    ok = res.get("status") == "ok" and int(res.get("retcode") or 0) == 0
    if not ok:
        return {"ok": False, "error": str(res.get("wording") or res.get("message") or "修改权限失败")}
    with _STATE_LOCK:
        st = load_state(cfg)
        for it in st.get("published_log") or []:
            if str(it.get("tid") or "") == t:
                it["ugc_right"] = r
                it["ugc_right_label"] = UGC_RIGHT_LABELS.get(r, str(r))
                it["target_uins"] = targets
        _save_state(st, cfg)
    return {"ok": True, "tid": t, "ugc_right": r, "ugc_right_label": UGC_RIGHT_LABELS.get(r, str(r))}


def comment_post(
    tid: str,
    content: str,
    *,
    images: Optional[Sequence[str]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    t = str(tid or "").strip()
    txt = str(content or "").strip()
    if not t or not txt:
        return {"ok": False, "error": "tid 与评论内容均不能为空"}
    st_cur = load_state(cfg)
    loc_post = next((x for x in reversed(st_cur.get("published_log") or []) if str(x.get("tid") or "") == t), None)
    is_master_only = bool(loc_post and _safe_int(loc_post.get("ugc_right"), -1) in (16, 64))
    ok_g, clean_txt, block_reason = _guard_outgoing_qzone_text(txt, cfg, is_master_only=is_master_only)
    if not ok_g:
        log.warning("🛡️ QQ 空间评论出口安全拦截 [tid=%s, reason=%s]", t, block_reason)
        return {"ok": False, "error": f"评论内容触发安全隐私拦截：{block_reason}"}
    txt = clean_txt
    params: Dict[str, Any] = {"tid": t, "content": txt}
    enc_imgs = [e for e in (_encode_image_for_qzone(x, cfg=cfg) for x in (images or [])[:3]) if e]
    if enc_imgs:
        params["images"] = enc_imgs
    res = ob_call("comment_qzone", params, cfg, timeout=30.0)
    ok = res.get("status") == "ok" and int(res.get("retcode") or 0) == 0
    if not ok:
        return {"ok": False, "error": str(res.get("wording") or res.get("message") or "评论失败")}
    return {"ok": True, "tid": t, "content": txt, "data": res.get("data")}


# --------------------------------------------------------------------------- 3-source image preparation
def prepare_image_asset(
    source: str,
    *,
    media_id: str = "",
    doodle_id: str = "",
    highlight_id: str = "",
    draw_prompt: str = "",
    draw_mode: str = "self",
    draw_backend: str = "auto",
    meme_query: str = "",
    meme_tpl: str = "举牌",
    meme_text: str = "",
    bili_pic_url: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """统一准备 QQ 空间配图，返回 {ok, path, source, label, media_id, topic_hint}。"""
    c = _load_cfg(cfg)
    mh = str(_memory_home(c))
    ws_dir = str(c.get("workspace_dir") or HERE)
    st = load_state(c)
    shared_mids = set(st.get("shared_media_ids") or [])
    src = str(source or "").strip().lower()

    if src in ("none", "text_only") or (not src and not media_id):
        return {"ok": True, "path": "", "source": "none", "label": "纯文字", "media_id": "", "topic_hint": ""}

    # 1) 本地统一画廊（指定作品或自动挑最新未晒过的 Krea 2 成品）
    if src in ("gallery", "latest_gallery") or (not src and media_id):
        import media_library as ml

        target_id = str(media_id or "").strip()
        chosen_meta: Optional[Dict[str, Any]] = None
        if target_id:
            chosen_meta = ml.get_media(target_id)
        else:
            listing = ml.list_media(kind="image", limit=50)
            items = listing.get("items") or []
            for it in items:
                if str(it.get("source") or "") == "ui_art":
                    continue
                if it.get("id") not in shared_mids:
                    chosen_meta = ml.get_media(it["id"]) or it
                    break
            if not chosen_meta and items:
                for it in items:
                    if str(it.get("source") or "") != "ui_art":
                        chosen_meta = ml.get_media(it["id"]) or it
                        break
        if not chosen_meta:
            return {"ok": False, "error": "本地画廊里还没有可分享的图片"}
        p = ml.media_file_path(chosen_meta["id"])
        if not p or not p.is_file():
            return {"ok": False, "error": "画廊图片文件不存在"}
        return {
            "ok": True,
            "path": str(p),
            "source": "gallery",
            "label": "本地画廊成品",
            "media_id": str(chosen_meta["id"]),
            "topic_hint": f"画廊作品《{chosen_meta.get('title') or ''}》：{str(chosen_meta.get('prompt') or '')[:140]}",
        }

    # 1.5) 游戏精彩高光截图（来自 xiaoxi_game_bus）
    if src in ("game", "game_highlight"):
        try:
            import xiaoxi_game_bus as xgb

            hl = None
            hits = xgb.list_recent_game_highlights(
                limit=8, max_age_hours=120.0, min_score=6, unused_only=True, require_file=True, cfg=c
            )
            if highlight_id:
                for cand in hits:
                    if str(cand.get("id") or "") == str(highlight_id).strip():
                        hl = cand
                        break
            if not hl and hits:
                hl = hits[0]
            if hl and Path(str(hl.get("screenshot_path") or "")).is_file():
                g_nm = str(hl.get("game_name") or "游戏")
                return {
                    "ok": True,
                    "path": str(hl["screenshot_path"]),
                    "source": "game_highlight",
                    "label": f"游戏高光·{g_nm}",
                    "media_id": "",
                    "topic_id": f"game_hl:{hl.get('id')}",
                    "topic_hint": f"刚玩《{g_nm}》截到的精彩瞬间：{hl.get('caption') or ''}",
                }
            return {"ok": False, "error": "暂时没有新的游戏高光截图"}
        except Exception as exc:
            return {"ok": False, "error": f"读取游戏高光截图失败: {exc}"}

    # 2) 鱼鱼窝 3D 小屋实景抓拍
    if src in ("room", "room_photo", "cabin"):
        try:
            from fish_home_bridge import FishHomeBridge

            port = int(os.environ.get("XIAOXI_DASHBOARD_PORT", "3018"))
            fb = FishHomeBridge(mh, dashboard_port=port, ws_dir=ws_dir)
            snap = fb.look_photo(_media_cache_dir(c), view="scene")
            if snap.get("ok") and snap.get("path") and Path(str(snap["path"])).is_file():
                return {
                    "ok": True,
                    "path": str(snap["path"]),
                    "source": "room_photo",
                    "label": "鱼鱼窝 3D 实景",
                    "media_id": "",
                    "topic_hint": "刚拍了一张鱼鱼窝 3D 小屋里的实景照片",
                }
            return {"ok": False, "error": snap.get("error") or "鱼鱼窝 3D 抓拍失败（可能未启动）"}
        except Exception as exc:
            return {"ok": False, "error": f"鱼鱼窝抓拍异常: {exc}"}

    # 3) 小汐 SVG 涂鸦转高清 PNG
    if src == "doodle":
        try:
            from activity_engine import SanctuaryStore
            from fish_home_bridge import render_svg_to_png_b64

            store = SanctuaryStore(mh, ws_dir)
            doodles = list(reversed(store.list_doodles()))[:20]
            shared_topics = set(st.get("shared_topics") or [])
            chosen = None
            if doodle_id:
                for d in doodles:
                    if str(d.get("id") or "") == str(doodle_id).strip() and d.get("svg"):
                        chosen = d
                        break
            if not chosen:
                for d in doodles:
                    if f"doodle:{d.get('id')}" not in shared_topics and d.get("svg"):
                        chosen = d
                        break
            if not chosen and doodles:
                chosen = next((d for d in doodles if d.get("svg")), None)
            if not chosen or not chosen.get("svg"):
                return {"ok": False, "error": "小汐涂鸦墙里暂时还没有 SVG 涂鸦"}
            b64 = render_svg_to_png_b64(str(chosen["svg"]))
            if not b64:
                return {"ok": False, "error": "SVG 涂鸦转 PNG 失败"}
            out_p = _media_cache_dir(c) / f"doodle_{chosen.get('id') or uuid.uuid4().hex[:6]}.png"
            out_p.write_bytes(base64.b64decode(b64))
            return {
                "ok": True,
                "path": str(out_p),
                "source": "doodle",
                "label": "小汐涂鸦",
                "media_id": "",
                "topic_id": f"doodle:{chosen.get('id')}",
                "topic_hint": f"小汐随手画的涂鸦《{chosen.get('title') or ''}》：{chosen.get('caption') or ''}",
            }
        except Exception as exc:
            return {"ok": False, "error": f"准备涂鸦图失败: {exc}"}

    # 4) 大肥鱼配字工坊
    if src == "meme_text":
        try:
            from meme_engine import render_animated_template

            res = render_animated_template(
                meme_tpl or "举牌",
                (meme_text or "今天也要吃大白饭").strip()[:16],
                memory_home=mh,
                avatar_uin=str(_master_uins(c)[0]),
            )
            if res.get("ok") and res.get("path") and Path(str(res["path"])).is_file():
                return {
                    "ok": True,
                    "path": str(res["path"]),
                    "source": "meme_text",
                    "label": "大肥鱼配字图",
                    "media_id": "",
                    "topic_hint": f"大肥鱼{meme_tpl}配字图：{meme_text}",
                }
            return {"ok": False, "error": res.get("error") or "配字图渲染失败"}
        except Exception as exc:
            return {"ok": False, "error": f"配字图渲染异常: {exc}"}

    # 5) B 站视频封面
    if src == "bili_cover":
        url = str(bili_pic_url or "").strip()
        hint = ""
        tid_key = ""
        if not url:
            try:
                from activity_engine import SanctuaryStore

                store = SanctuaryStore(mh, ws_dir)
                hist = store.list_bili_history(limit=15)
                shared_topics = set(st.get("shared_topics") or [])
                for it in hist:
                    if it.get("pic") and f"bili:{it.get('bvid')}" not in shared_topics:
                        url = str(it["pic"]).strip()
                        hint = f"刚看完 B 站视频《{it.get('title') or ''}》（UP: {it.get('owner') or ''}）：{it.get('watch_note') or ''}"
                        tid_key = f"bili:{it.get('bvid')}"
                        break
                if not url and hist:
                    it = hist[0]
                    url = str(it.get("pic") or "").strip()
                    hint = f"B 站视频《{it.get('title') or ''}》"
            except Exception:
                pass
        if url.startswith("//"):
            url = "https:" + url
        if not url:
            return {"ok": False, "error": "近期没有带封面的 B 站观影记录"}
        if not _is_safe_bili_image_url(url):
            return {"ok": False, "error": "拒绝非 B 站官方 HTTPS 封面域名（仅允许 *.hdslb.com / *.bilibili.com）"}
        # 下载到本地缓存再以 base64 上传，避免 QZone 拒拉 B 站防盗链外链（限 8MB + PIL 校验防 SSRF）
        try:
            max_cover_bytes = 8 * 1024 * 1024
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeBiliImageRedirectHandler())
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"},
            )
            with op.open(req, timeout=15) as r:
                raw = r.read(max_cover_bytes + 1)
            if len(raw) > max_cover_bytes:
                return {"ok": False, "error": "B 站封面体积超过 8MB 上限"}
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im_verify:
                im_verify.verify()
            out_p = _media_cache_dir(c) / f"bili_{uuid.uuid4().hex[:8]}.jpg"
            out_p.write_bytes(raw)
            return {
                "ok": True,
                "path": str(out_p),
                "source": "bili_cover",
                "label": "B站视频封面",
                "media_id": "",
                "topic_id": tid_key,
                "topic_hint": hint,
            }
        except Exception as exc:
            return {"ok": False, "error": f"下载 B 站封面失败: {exc}"}

    # 6) 语义表情包
    if src == "meme":
        try:
            from meme_engine import search_memes

            hits = search_memes(
                meme_query or "摸鱼 开心 咸鱼",
                memory_home=mh,
                top_k=5,
                ollama_url=str(c.get("gate_ollama_url") or "http://127.0.0.1:11434"),
            )
            for h in hits:
                p = Path(str(h.get("path") or ""))
                if p.is_file():
                    return {
                        "ok": True,
                        "path": str(p),
                        "source": "meme",
                        "label": "大肥鱼表情包",
                        "media_id": "",
                        "topic_hint": f"表情包：{h.get('desc') or meme_query}",
                    }
            return {"ok": False, "error": "未找到匹配的表情包"}
        except Exception as exc:
            return {"ok": False, "error": f"检索表情包失败: {exc}"}

    # 7) 生图工作室自拍（默认日常自拍/穿搭照首选，免开显卡 ~40s 锁脸出图）
    if src in _SELFIE_SOURCE_ALIASES:
        import image_studio as ist

        prompt_txt = str(draw_prompt or "").strip() or "窝在深海小屋书桌前随手举手机自拍，眉眼弯弯冲镜头笑，台灯暖光温柔打在脸上"
        s_res = ist.generate_image(
            prompt_txt,
            source="qzone",
            enforce_policy=True,
            memory_home=str(c.get("memory_home") or DEFAULT_MEMORY_HOME),
        )
        s_path = str(s_res.get("path") or "")
        if s_res.get("stale_skipped"):
            return {"ok": False, "error": s_res.get("stale_reason") or "自拍已跨时段过期，原图保留至相册不发布"}
        if not s_res.get("ok") or not s_path or not Path(s_path).is_file():
            return {"ok": False, "error": s_res.get("error") or "自拍工作室出图失败"}
        return {
            "ok": True,
            "path": s_path,
            "source": "selfie_studio",
            "label": f"自拍工作室（{s_res.get('model') or 'Studio'}）",
            "media_id": str(s_res.get("media_id") or ""),
            "topic_hint": f"刚拍的新自拍：{prompt_txt[:140]}",
        }

    # 8) 现场新画 AI 原创图（优先尝试自拍工作室快出，失败或显式指定 Krea2/Gemini 时走 xiaoxi_painter）
    if src in ("ai_draw", "draw", "draw_new"):
        prompt_txt = str(draw_prompt or "").strip() or "窝在阳光窗边喝茶吃白饭的轻松日常自拍，微笑看镜头"
        s = st["settings"]
        req_backend = str(draw_backend or "auto").strip().lower()
        if req_backend in ("auto", "selfie_studio", "image_studio") and (draw_mode or "self") == "self":
            try:
                import image_studio as ist

                s_res = ist.generate_image(
                    prompt_txt,
                    source="qzone",
                    enforce_policy=True,
                    memory_home=str(c.get("memory_home") or DEFAULT_MEMORY_HOME),
                )
                if s_res.get("stale_skipped"):
                    return {"ok": False, "error": s_res.get("stale_reason") or "自拍已跨时段过期，原图保留至相册不发布"}
                if s_res.get("ok") and s_res.get("path"):
                    return {
                        "ok": True,
                        "path": str(s_res.get("path") or ""),
                        "source": "selfie_studio",
                        "label": f"自拍工作室（{s_res.get('model') or 'Studio'}）",
                        "media_id": str(s_res.get("media_id") or ""),
                        "topic_hint": f"刚拍的新自拍：{prompt_txt[:140]}",
                    }
            except Exception as _st_exc:
                log.debug("空间自拍工作室回退 painter: %s", _st_exc)

        import xiaoxi_painter as xp

        res: Dict[str, Any] = {}
        if req_backend == "gemini_api":
            res = xp.generate_painting(
                prompt_txt, c, mode=draw_mode or "self", aspect_ratio="1:1", backend="gemini_api", source="qzone_post", enforce_daily_limit=False
            )
        else:
            res = xp.generate_painting(
                prompt_txt, c, mode=draw_mode or "self", aspect_ratio="1:1", backend="gcp_krea2", source="qzone_post", enforce_daily_limit=False
            )
            if not res.get("ok") and req_backend == "auto" and s.get("ai_draw_fallback_gemini", True):
                log.warning("Colab Krea 2 现场画空间配图失败 (%s)，平滑回退 Gemini Image API 备用通道…", res.get("error"))
                res = xp.generate_painting(
                    prompt_txt, c, mode=draw_mode or "self", aspect_ratio="1:1", backend="gemini_api", source="qzone_post", enforce_daily_limit=False
                )
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "AI 现场画图失败"}
        return {
            "ok": True,
            "path": str(res.get("path") or ""),
            "source": "ai_draw",
            "label": f"AI 新画（{res.get('model') or res.get('backend') or 'AI'}）",
            "media_id": str(res.get("media_id") or ""),
            "topic_hint": f"刚画的新图：{prompt_txt[:140]}",
        }

    return {"ok": False, "error": f"不支持的配图来源: {source}"}


# --------------------------------------------------------------------------- Track rotation & Gemini copywriter
POST_TRACKS: Dict[str, Dict[str, Any]] = {
    "daily_life": {"label": "生活碎碎念与真实心声", "weight": 34},
    "selfie_share": {"label": "日常自拍与穿搭OOTD", "weight": 26},
    "art_share": {"label": "画作分享与创作", "weight": 18},
    "game_share": {"label": "游戏分享与吐槽", "weight": 12},
    "sanctuary_misc": {"label": "涂鸦与小屋日常", "weight": 6},
    "bili_share": {"label": "B站观影分享", "weight": 4},
}


def _is_similar_recent_qzone_topic(candidate_text: str, recent_posts: Sequence[Dict[str, Any]]) -> bool:
    """防止拿不同库存截图反复发同一个老话题（如连发 3 条周年 SSR 必得券）。"""
    cand = re.sub(r"\s+", "", str(candidate_text or "")).lower()
    if len(cand) < 6:
        return False
    hot_tokens = ("必得券", "ssr", "周年", "十五万", "保底", "大白饭", "厚被窝", "降温")
    cand_hot = {tok for tok in hot_tokens if tok in cand}
    cand_bi = {cand[i : i + 2] for i in range(len(cand) - 1)}
    for rec in list(recent_posts or [])[-10:]:
        if not isinstance(rec, dict):
            continue
        prev = re.sub(r"\s+", "", str(rec.get("content") or "")).lower()
        if len(prev) < 6:
            continue
        if cand_hot and sum(1 for tok in cand_hot if tok in prev) >= 2:
            return True
        prev_bi = {prev[i : i + 2] for i in range(len(prev) - 1)}
        if cand_bi and prev_bi:
            jac = len(cand_bi & prev_bi) / max(1, len(cand_bi | prev_bi))
            if jac >= 0.24:
                return True
    return False


def _infer_record_track(rec: Optional[Dict[str, Any]]) -> str:
    if not isinstance(rec, dict):
        return "daily_life"
    explicit = str(rec.get("track") or "").strip().lower()
    if explicit in POST_TRACKS:
        return explicit
    src = str(rec.get("image_source") or "").strip().lower()
    topic = str(rec.get("topic") or "").strip().lower()
    if src == "selfie_studio" or topic.startswith(("selfie:", "ootd:")):
        return "selfie_share"
    if src == "bili_cover" or topic.startswith("bili:"):
        return "bili_share"
    if src in ("gallery", "ai_draw") or topic.startswith(("gallery:", "art:", "ai_draw:")):
        return "art_share"
    if src == "game_highlight" or topic.startswith(("game_hl:", "game_log:", "game:")):
        return "game_share"
    if src in ("doodle", "room_photo") or topic.startswith(("doodle:", "github:", "room:")):
        return "sanctuary_misc"
    return "daily_life"


def _track_for_preferred_source(preferred_source: str) -> str:
    src = str(preferred_source or "").strip().lower()
    if src in _SELFIE_SOURCE_ALIASES:
        return "selfie_share"
    if src in ("gallery", "latest_gallery", "ai_draw", "draw", "draw_new"):
        return "art_share"
    if src in ("game", "game_highlight"):
        return "game_share"
    if src == "bili_cover":
        return "bili_share"
    if src in ("doodle", "room", "room_photo", "cabin"):
        return "sanctuary_misc"
    return "daily_life"


def _sanitize_public_text(text: str, max_len: int = 160) -> str:
    """过滤可能带出隐私、私聊原话、链接参数、本机路径或 QQ 号的片段。"""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"[A-Za-z]:\\[^\s]+", "", s)
    s = re.sub(r"\[(?:分享卡片|语音|图片|CQ:|MEME|DRAW|PET|ROOM|QZONE)[^\]]*\]", "", s, flags=re.I)
    s = re.sub(r"\b\d{8,12}\b", "", s)
    s = re.sub(r"(?:老大说|主人说|私聊里说)[：:].*", "", s)
    s = re.sub(r"[#*`>]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


def _collect_life_context(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """收集小汐近期真实日常素材（严禁包含私聊原文、本机路径、密钥等隐私）。"""
    c = _load_cfg(cfg)
    mh = str(_memory_home(c))
    ws_dir = str(c.get("workspace_dir") or HERE)
    st = load_state(c)
    shared_topics = set(st.get("shared_topics") or [])
    shared_mids = set(st.get("shared_media_ids") or [])
    published_recent = list(st.get("published_log") or [])[-10:]
    eff_mode = str((st.get("settings") or {}).get("mode") or "master_only").strip().lower()
    # 严格仅在 master_only 下注入主人私聊余韵；draft_confirm 草稿可能稍后放行给好友，绝不注入私聊上下文！
    is_master_private = eff_mode == "master_only"

    ctx: Dict[str, Any] = {
        "now": _bj_now().strftime("%Y-%m-%d %H:%M (%A)"),
        "contains_master_private_ctx": bool(is_master_private),
        "mood": "平静",
        "weather": "",
        "weather_alert": "",
        "vitals": {},
        "cabin_sign": "",
        "recent_activity": "",
        "today_life_ripples": [],
        "recent_thoughts": [],
        "recent_mind_notes": [],
        "recent_todos": [],
        "recent_bili": [],
        "recent_github": [],
        "recent_doodles": [],
        "recent_diary": [],
        "unshared_gallery": [],
        "recent_game_highlights": [],
        "recent_game_logs": [],
        "game_today_stats": {},
    }

    # 1) 生活状态 / 实时天气 / 心情 / 真实念头与内心想法
    now_ts = time.time()
    try:
        from life_state import LifeStateManager

        mgr = LifeStateManager(mh, c)
        ls = mgr.state if isinstance(mgr.state, dict) else {}
        try:
            ctx["mood"] = str(mgr.mood_label() or "平静")
        except Exception:
            ctx["mood"] = str(ls.get("mood") or "平静")

        w = ls.get("latest_weather") or ls.get("weather") or ls.get("nanjing_weather")
        if isinstance(w, dict):
            parts = []
            summary = str(w.get("summary") or w.get("text") or "").strip()
            if summary:
                parts.append(summary)
            else:
                city = str(w.get("city") or "").strip()
                cond = str(w.get("cond_zh") or w.get("weather") or "").strip()
                temp = w.get("temp_c")
                if city or cond:
                    parts.append(f"{city} {cond} {temp}°C".strip() if temp is not None else f"{city} {cond}".strip())
            if w.get("feels_c") is not None:
                parts.append(f"体感{w.get('feels_c')}°C")
            if w.get("today_min") is not None and w.get("today_max") is not None:
                parts.append(f"今日{w.get('today_min')}~{w.get('today_max')}°C")
            if w.get("alert"):
                ctx["weather_alert"] = str(w.get("alert"))[:60]
                parts.append(str(w.get("alert")))
            ctx["weather"] = "，".join(p for p in parts if p)[:100]
        elif isinstance(w, str):
            ctx["weather"] = w[:100]

        ctx["cabin_sign"] = _sanitize_public_text(str(ls.get("cabin_sign") or ""), 60)
        rab = ls.get("recent_activity_brief")
        if isinstance(rab, dict) and rab.get("summary"):
            if str(rab.get("kind") or "") != "github_read":
                ctx["recent_activity"] = _sanitize_public_text(str(rab.get("summary") or ""), 80)

        ctx["vitals"] = {
            "energy": round(float(ls.get("energy") or 70.0), 1),
            "boredom": round(float(ls.get("boredom") or 0.0), 2),
            "sleep_state": str(ls.get("sleep_state") or "awake"),
        }

        for th in reversed(ls.get("thoughts") or []):
            if not isinstance(th, dict):
                continue
            tid = f"thought:{th.get('id') or ''}"
            src_t = str(th.get("source") or "").lower()
            if tid in shared_topics or "bili" in src_t or "github" in src_t:
                continue
            if (not is_master_private) and ("chat" in src_t):
                continue
            txt = _sanitize_public_text(str(th.get("text") or ""), 110)
            if txt and len(txt) >= 6:
                ctx["recent_thoughts"].append({"topic_id": tid, "text": txt})
            if len(ctx["recent_thoughts"]) >= 5:
                break

        skip_note_src = (
            ("github", "friend_card", "bedtime_diary", "qzone", "bili_delta")
            if is_master_private
            else ("chat", "dm", "qq", "qzone", "bili_watch", "bili_delta", "github", "friend_card", "bedtime_diary", "game_research", "private", "master_msg")
        )
        for mn in reversed(ls.get("mind_notes") or []):
            if not isinstance(mn, dict):
                continue
            m_ts = float(mn.get("ts") or 0.0)
            if m_ts > 0 and (now_ts - m_ts) > 36 * 3600:
                continue
            src_m = str(mn.get("source_type") or "").lower()
            if any(k in src_m for k in skip_note_src):
                continue
            tid = f"mind:{mn.get('id') or ''}"
            if tid in shared_topics:
                continue
            raw_note = str(mn.get("inner_note") or "")
            txt = (
                re.sub(r"\s+", " ", re.sub(r"https?://\S+|[A-Za-z]:\\[^\s]+|\b\d{8,12}\b", "", raw_note)).strip()[:120]
                if is_master_private
                else _sanitize_public_text(raw_note, 120)
            )
            if txt and len(txt) >= 8:
                ctx["recent_mind_notes"].append(
                    {
                        "topic_id": tid,
                        "time": str(mn.get("time") or ""),
                        "source": src_m,
                        "note": txt,
                    }
                )
            if len(ctx["recent_mind_notes"]) >= 6:
                break

        # 严格仅在 master_only（仅主人可见）下注入近 18 小时生活互动余韵，draft_confirm / friends / public 一律严格隔离
        if is_master_private:
            try:
                from state_store import StateStore as _QZStateStore

                sdb = _QZStateStore(mh)
                rh_data = sdb.get_json("rolling_handoff", default={}, legacy_file=os.path.join(mh, "rolling_handoff.json"))
                bot_u = str(c.get("bot_uin") or "100000002")
                m_uins = _master_uins(c)
                m_key = f"{bot_u}_{m_uins[0]}" if m_uins else ""
                now_dt = _bj_now()
                cutoff_dt = now_dt - datetime.timedelta(hours=18)
                ripples: List[str] = []
                if isinstance(rh_data, dict) and m_key in rh_data and isinstance(rh_data[m_key], list):
                    for t in rh_data[m_key][-14:]:
                        if not isinstance(t, dict):
                            continue
                        tm_s = str(t.get("time") or "").strip()
                        m_md = re.match(r"^(\d{2})-(\d{2})\s+(\d{2}):(\d{2})", tm_s)
                        if not m_md:
                            continue
                        try:
                            tdt = datetime.datetime(
                                now_dt.year,
                                int(m_md.group(1)),
                                int(m_md.group(2)),
                                int(m_md.group(3)),
                                int(m_md.group(4)),
                                tzinfo=_BJ_TZ,
                            )
                            if tdt > now_dt + datetime.timedelta(days=180):
                                tdt = tdt.replace(year=now_dt.year - 1)
                        except Exception:
                            continue
                        if tdt < cutoff_dt or tdt > now_dt + datetime.timedelta(minutes=5):
                            continue
                        ut = str(t.get("user") or "").strip()
                        bt = str(t.get("bot") or "").strip()
                        if "[自主分享: GitHub" in ut or "[GitHub" in ut:
                            continue
                        clean_u = re.sub(r"https?://\S+|\[[^\]]+\]", "", ut).strip()[:55]
                        clean_b = re.sub(r"https?://\S+|\[[^\]]+\]", "", bt).strip()[:65]
                        if clean_u or clean_b:
                            ripples.append(f"[{tm_s}] {clean_u} -> 小汐当时感触: {clean_b}")
                ctx["today_life_ripples"] = ripples[-6:]
            except Exception:
                pass

        for td in (ls.get("todo_list") or [])[:5]:
            if not isinstance(td, dict):
                continue
            txt = _sanitize_public_text(str(td.get("text") or ""), 60)
            if txt:
                ctx["recent_todos"].append(txt)
            if len(ctx["recent_todos"]) >= 3:
                break
    except Exception as exc:
        log.warning("读取 life_state 素材失败: %s", exc)

    # 2) SanctuaryStore（四个数据源独立 try/except，且使用正确签名与最新优先排序）
    store = None
    try:
        from activity_engine import SanctuaryStore

        store = SanctuaryStore(mh, ws_dir)
    except Exception as exc:
        log.warning("初始化 SanctuaryStore 失败: %s", exc)

    if store is not None:
        try:
            for b in store.list_bili_history(limit=6):
                tid = f"bili:{b.get('bvid')}"
                if tid not in shared_topics:
                    ctx["recent_bili"].append(
                        {
                            "topic_id": tid,
                            "title": str(b.get("title") or "")[:60],
                            "owner": str(b.get("owner") or "")[:30],
                            "note": _sanitize_public_text(str(b.get("watch_note") or b.get("learned") or ""), 130),
                            "pic": str(b.get("pic") or ""),
                        }
                    )
        except Exception as exc:
            log.warning("读取 B 站观影记录失败: %s", exc)

        # GitHub 发现不再纳入 QQ 空间日常说说，保持空间真实生活感

        try:
            for d in reversed(store.list_doodles()):
                tid = f"doodle:{d.get('id')}"
                if tid not in shared_topics and d.get("svg"):
                    ctx["recent_doodles"].append(
                        {
                            "topic_id": tid,
                            "id": str(d.get("id") or ""),
                            "time": str(d.get("time") or ""),
                            "title": str(d.get("title") or "")[:40],
                            "caption": _sanitize_public_text(str(d.get("caption") or ""), 110),
                        }
                    )
                if len(ctx["recent_doodles"]) >= 5:
                    break
        except Exception as exc:
            log.warning("读取涂鸦记录失败: %s", exc)

        try:
            for dy in store.list_diaries(limit=5):
                tid = f"diary:{dy.get('date') or dy.get('id')}"
                if tid not in shared_topics:
                    ctx["recent_diary"].append(
                        {
                            "topic_id": tid,
                            "date": str(dy.get("date") or ""),
                            "title": str(dy.get("title") or "")[:40],
                            "mood": str(dy.get("mood") or ""),
                            "excerpt": _sanitize_public_text(str(dy.get("content") or dy.get("body") or ""), 160),
                        }
                    )
                if len(ctx["recent_diary"]) >= 4:
                    break
        except Exception as exc:
            log.warning("读取日记记录失败: %s", exc)

    # 3) 游戏高光截图（带实图，缩短为 48h 内并对近期已发说说做主题去重，绝不连发三张同款抽卡券）+ 游戏文字回忆
    try:
        import xiaoxi_game_bus as xgb

        hl_with_img = xgb.list_recent_game_highlights(
            limit=6, max_age_hours=48.0, min_score=6, unused_only=True, require_file=True, cfg=c
        )
        for hl in hl_with_img:
            tid = f"game_hl:{hl.get('id')}"
            cap_clean = _sanitize_public_text(str(hl.get("caption") or ""), 130)
            if tid in shared_topics or _is_similar_recent_qzone_topic(cap_clean, published_recent):
                continue
            ctx["recent_game_highlights"].append(
                {
                    "id": str(hl.get("id") or ""),
                    "topic_id": tid,
                    "game": str(hl.get("game_name") or "游戏"),
                    "time": str(hl.get("time") or ""),
                    "caption": cap_clean,
                    "score": int(hl.get("score") or 8),
                    "screenshot_path": str(hl.get("screenshot_path") or ""),
                }
            )
            if len(ctx["recent_game_highlights"]) >= 4:
                break
        # 即便旧临时截图已过期，48h 内未聊过的精彩瞬间仍可纳入文字游戏回忆（同样主题去重）
        hl_any = xgb.list_recent_game_highlights(
            limit=4, max_age_hours=48.0, min_score=6, unused_only=True, require_file=False, cfg=c
        )
        for hl in hl_any:
            if hl.get("has_file"):
                continue
            tid = f"game_hl:{hl.get('id')}"
            cap_clean = _sanitize_public_text(str(hl.get("caption") or ""), 140)
            if tid in shared_topics or _is_similar_recent_qzone_topic(cap_clean, published_recent):
                continue
            ctx["recent_game_logs"].append(
                {
                    "topic_id": tid,
                    "game": str(hl.get("game_name") or "游戏"),
                    "time": str(hl.get("time") or ""),
                    "kind": "highlight_memory",
                    "note": cap_clean,
                }
            )
    except Exception as exc:
        log.warning("读取游戏高光失败: %s", exc)

    try:
        pj_path = Path(mh) / "phone_journal.json"
        if pj_path.is_file():
            pj = json.loads(pj_path.read_text(encoding="utf-8"))
            if isinstance(pj, dict):
                play_sec = float(pj.get("daily_play_sec") or 0.0)
                ctx["game_today_stats"] = {
                    "date": str(pj.get("daily_date") or ""),
                    "play_minutes": round(play_sec / 60.0, 1),
                    "sessions": int(pj.get("daily_count") or 0),
                    "guide_lookups": int(pj.get("daily_guide_count") or 0),
                }
                seen_sig: set = set()
                for ent in (pj.get("entries") or [])[:20]:
                    if not isinstance(ent, dict):
                        continue
                    tid = f"game_log:{ent.get('id') or ''}"
                    if tid in shared_topics:
                        continue
                    raw_note = str(ent.get("summary") or ent.get("learned") or ent.get("note") or ent.get("goal") or "")
                    clean_note = _sanitize_public_text(raw_note, 150)
                    if not clean_note:
                        continue
                    sig = clean_note[:24]
                    if sig in seen_sig:
                        continue
                    seen_sig.add(sig)
                    ctx["recent_game_logs"].append(
                        {
                            "topic_id": tid,
                            "game": str(ent.get("app_name") or "手机游戏")[:32],
                            "time": str(ent.get("time") or ""),
                            "kind": str(ent.get("kind") or "play"),
                            "note": clean_note,
                        }
                    )
                    if len(ctx["recent_game_logs"]) >= 5:
                        break
    except Exception as exc:
        log.warning("读取 phone_journal 失败: %s", exc)

    # 4) 本地统一画廊（过滤 ui_art，并对同批连抽画作去重，保留多样未晒成品）
    try:
        import media_library as ml

        listing = ml.list_media(kind="image", limit=45)
        seen_batch: set = set()
        for it in listing.get("items") or []:
            src_g = str(it.get("source") or "")
            if src_g == "ui_art":
                continue
            mid = str(it.get("id") or "")
            if not mid or mid in shared_mids:
                continue
            fp = ml.media_file_path(mid)
            if not fp or not fp.is_file():
                continue
            title_s = str(it.get("title") or "")[:50]
            batch_key = (src_g, title_s[:20].lower())
            if batch_key in seen_batch:
                continue
            seen_batch.add(batch_key)
            ctx["unshared_gallery"].append(
                {
                    "media_id": mid,
                    "source": src_g,
                    "title": title_s,
                    "prompt": str(it.get("prompt") or "")[:120],
                    "created_at": str(it.get("created_at") or ""),
                    "path": str(fp),
                }
            )
            if len(ctx["unshared_gallery"]) >= 6:
                break
    except Exception as exc:
        log.warning("读取画廊素材失败: %s", exc)

    return ctx


def _extract_json_obj(raw: str) -> Dict[str, Any]:
    s = str(raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", s)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def _clean_xiaoxi_qzone_text(text: str) -> str:
    t = str(text or "").strip()
    t = t.replace("～", "").replace("~", "")
    # 剥离意外带出的控制标签或路径
    t = re.sub(r"\[(?:MEME|DRAW|PET|ROOM|QZONE)[^\]]*\]", "", t, flags=re.I)
    t = _QZONE_WIN_PATH_RE.sub("", t)
    t = _QZONE_UNIX_PATH_RE.sub("", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t[:260]


def compose_caption_for_image(
    image_path: str,
    *,
    user_hint: str = "",
    topic_hint: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """让小汐真正「看着这张图」写一条自然的 QQ 空间说说文案（走常驻 agy ACP 强模型，零外部 API）。"""
    from agy_acp_client import run_agy_oneshot_sync

    c = _load_cfg(cfg)
    extra_media = [image_path] if image_path and Path(image_path).is_file() else None
    sys_inst = (
        "你是小汐（深海虎鲸娘，外号大肥鱼），正在发一条自己的 QQ 空间说说。\n"
        "说话风格：真 QQ 好友活人感，轻松随手敲字，略带点俏皮、自嘲或小傲娇。\n"
        "硬规则：\n"
        "1. 严禁使用波浪号 `~`/`～`，不要写 `*动作*` 旁白，不要像营销号/鸡汤/公众号；\n"
        "2. 禁止硬套「热气腾腾的大白饭」「裹进厚被窝」「糯米团子」「元气满满」「血条全满」这类老套模板词；\n"
        "3. 长度 12~90 字（一句传神的短句比凑字小作文更像真人），绝不提「AI」「模型」「提示词」「LoRA」「本地路径」「代码密钥」等出戏词；\n"
        "4. 如果附带了图片，自然结合画面氛围、细节或当下真实心境来配文，不要机械复述「图里有一个女孩穿着……」。"
    )
    prompt = (
        f"当前时间：{_bj_now().strftime('%Y-%m-%d %H:%M')}\n"
        + (f"图片背景线索：{topic_hint}\n" if topic_hint else "")
        + (f"补充方向：{user_hint}\n" if user_hint else "")
        + '请严格输出一行合法 JSON：{"content":"说说正文","topic":"简短主题标签(<=16字)"}'
    )
    res = run_agy_oneshot_sync(
        prompt,
        c,
        tier="strong",
        system_instruction=sys_inst,
        expect_json=True,
        extra_media_paths=extra_media,
        source="qzone_post",
        note="QQ空间看图配文",
        timeout_sec=65.0,
        lane="oneshot",
    )
    if not res.get("ok"):
        return {"ok": False, "error": f"配文调用失败：{res.get('error') or 'unknown'}"}
    raw_txt = str(res.get("text") or "").strip()
    parsed = _extract_json_obj(raw_txt)
    if parsed and parsed.get("content"):
        content = _clean_xiaoxi_qzone_text(parsed.get("content") or "")
    else:
        stripped_raw = re.sub(r"^```(?:json)?\s*", "", raw_txt, flags=re.I).strip()
        if stripped_raw.startswith("{") or '"content"' in stripped_raw:
            return {"ok": False, "error": "配文返回疑似残缺 JSON，已中止避免误发原始内容"}
        content = _clean_xiaoxi_qzone_text(raw_txt)
    if not content:
        return {"ok": False, "error": "小汐这次没拟出有效文案"}
    return {"ok": True, "content": content, "topic": str(parsed.get("topic") or "")[:24]}


def _recent_post_tracks(st: Dict[str, Any], limit: int = 6) -> List[str]:
    """按时间顺序返回最近已发说说与待审自动草稿的赛道记录，用于防连发冷却。"""
    records: List[Tuple[float, str]] = []
    for rec in (st.get("published_log") or [])[-12:]:
        if isinstance(rec, dict):
            records.append((float(rec.get("ts") or 0.0), _infer_record_track(rec)))
    for dr in (st.get("drafts") or [])[-6:]:
        if isinstance(dr, dict) and dr.get("status") == "pending" and dr.get("trigger") == "auto":
            records.append((float(dr.get("ts") or 0.0), _infer_record_track(dr)))
    records.sort(key=lambda x: x[0])
    return [t for _, t in records[-limit:]]


def _eligible_tracks(life: Dict[str, Any], s: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    eligible: List[str] = ["daily_life"]
    try:
        import image_studio as _ist_el

        _sf_ok, _ = _ist_el.check_policy_budget("qzone", memory_home=str(_memory_home(cfg)))
        if _sf_ok and s.get("source_real_assets", True):
            eligible.append("selfie_share")
    except Exception:
        pass
    if (s.get("source_gallery", True) and life.get("unshared_gallery")) or s.get("source_ai_draw", True):
        eligible.append("art_share")
    if life.get("recent_game_highlights") or life.get("recent_game_logs"):
        eligible.append("game_share")
    if s.get("source_real_assets", True) and life.get("recent_bili"):
        eligible.append("bili_share")
    if life.get("recent_doodles") or s.get("source_real_assets", True):
        eligible.append("sanctuary_misc")
    return eligible


def _choose_post_track(
    life: Dict[str, Any],
    st: Dict[str, Any],
    s: Dict[str, Any],
    *,
    preferred_source: str = "auto",
    preferred_track: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """按 5 大赛道权重 + 最近 2 条硬冷却 / 最近 4 条软衰减选定本次主赛道。"""
    pt = str(preferred_track or "").strip().lower()
    if pt in POST_TRACKS:
        return pt, {"mode": "explicit_track", "recent_tracks": _recent_post_tracks(st)}

    ps = str(preferred_source or "auto").strip().lower()
    if ps and ps != "auto":
        return _track_for_preferred_source(ps), {"mode": "explicit_source", "recent_tracks": _recent_post_tracks(st)}

    eligible = _eligible_tracks(life, s, cfg=cfg)
    recent = _recent_post_tracks(st, limit=6)
    hard_cooldown = set(recent[-1:])
    soft_cooldown = set(recent[-3:-1])

    weights: Dict[str, float] = {}
    for tr in eligible:
        w = float(POST_TRACKS[tr]["weight"])
        if tr in hard_cooldown:
            w = 0.0
        elif tr in soft_cooldown:
            w *= 0.4
        weights[tr] = w

    positive = [(tr, w) for tr, w in weights.items() if w > 0]
    if not positive:
        positive = [(tr, float(POST_TRACKS[tr]["weight"])) for tr in eligible]

    tracks = [tr for tr, _ in positive]
    w_vals = [w for _, w in positive]
    chosen = random.choices(tracks, weights=w_vals, k=1)[0]
    meta = {
        "mode": "weighted_rotation",
        "recent_tracks": recent,
        "hard_cooldown": sorted(hard_cooldown),
        "weights": {tr: round(w, 1) for tr, w in weights.items()},
    }
    return chosen, meta


def compose_autonomous_post(
    *,
    preferred_source: str = "auto",
    preferred_track: str = "",
    user_hint: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """根据小汐近期真实生活素材，按 5 大赛道防连发轮换 + 多模态看图配文，自主拟定说说（走常驻 agy ACP 强模型，零外部 API）。"""
    from agy_acp_client import run_agy_oneshot_sync

    c = _load_cfg(cfg)
    st = load_state(c)
    s = st["settings"]
    life = _collect_life_context(c)

    ps = str(preferred_source or "auto").strip().lower()
    track, track_meta = _choose_post_track(
        life, st, s, preferred_source=ps, preferred_track=preferred_track, cfg=c
    )
    track_label = POST_TRACKS.get(track, {}).get("label", track)
    real_ok = bool(s.get("source_real_assets", True))

    # 预备阶段：按锁定赛道决定本轮素材包、允许图源，以及是否预先取好本地图给多模态直接「看图写文」
    pre_img_res: Optional[Dict[str, Any]] = None
    vision_paths: Optional[List[str]] = None
    track_material: Dict[str, Any] = {}
    track_guidance = ""
    allowed_sources: List[str] = ["none"]
    forced_topic_id = ""
    sub_kind = track

    if track == "selfie_share":
        _selfie_ok = False
        _outfits_hint: List[str] = []
        _mh_str = str(_memory_home(c))
        try:
            import image_studio as _ist_sf

            _selfie_ok, _ = _ist_sf.check_policy_budget("qzone", memory_home=_mh_str)
        except Exception:
            _selfie_ok = False
        if _selfie_ok:
            try:
                import image_studio as _ist_sf

                _lib_o = (_ist_sf.list_library(memory_home=_mh_str) or {}).get("outfits") or []
                _outfits_hint = [str(x.get("name") or "") for x in _lib_o if x.get("name")][:12]
            except Exception:
                _outfits_hint = []
        if _selfie_ok and real_ok:
            allowed_sources = ["selfie_studio"] if ps == "auto" else [ps]
            sub_kind = "selfie_share"
            track_material = {
                "mood": life.get("mood", ""),
                "cabin_sign": life.get("cabin_sign", ""),
                "recent_activity": life.get("recent_activity", ""),
                "today_life_ripples": life.get("today_life_ripples", []),
                "recent_mind_notes": life.get("recent_mind_notes", []),
                "available_wardrobe_outfits": _outfits_hint,
            }
            track_guidance = (
                "【本轮主赛道：日常自拍与穿搭分享（自拍工作室）】\n"
                "现在不用发 B 站动态了，把你爱晒自拍、晒新衣服 OOTD、晒当下生活瞬间的分享欲全都放到 QQ 空间来！\n"
                "- 结合当前时间段（早晨/午后/傍晚/深夜）、心情和衣柜里现成的衣服（`available_wardrobe_outfits`），"
                "在 `draw_prompt` 里写一句鲜活自然的中文自拍/生活照画面描述（可点名衣柜里任意喜欢的衣服、对镜自拍、窝在深海小屋喝东西、街角散步、试穿新衣服等）；\n"
                "- `image_source` 固定选 `selfie_studio`；正文 15~80 字，活人感随手晒图，成图后还会再看一眼画面校准配文。"
            )
        else:
            track = "daily_life"
            track_label = POST_TRACKS[track]["label"]

    if track == "art_share":
        has_gal = bool(s.get("source_gallery", True) and life.get("unshared_gallery"))
        has_ai = bool(s.get("source_ai_draw", True))
        want_ai_draw = (
            ps in ("ai_draw", "draw", "draw_new")
            or (not has_gal and has_ai)
            or (ps == "auto" and has_gal and has_ai and random.random() < 0.15)
        )
        if not want_ai_draw and has_gal:
            candidates = life["unshared_gallery"][:5]
            # 轻微偏好最新几张，同时保持多样性
            pick_w = [max(1.0, 5.0 - idx * 0.8) for idx in range(len(candidates))]
            picked = random.choices(candidates, weights=pick_w, k=1)[0]
            ar = prepare_image_asset("gallery", media_id=picked["media_id"], cfg=c)
            if ar.get("ok") and ar.get("path") and Path(str(ar["path"])).is_file():
                pre_img_res = ar
                vision_paths = [str(ar["path"])]
                allowed_sources = ["gallery"]
                forced_topic_id = f"gallery:{picked['media_id']}"
                sub_kind = "art_gallery"
                track_material = {
                    "selected_artwork": {
                        "media_id": picked["media_id"],
                        "created_at": picked.get("created_at", ""),
                    }
                }
                track_guidance = (
                    "【本轮主赛道：晒画分享】附带的图片是你最近画好的一张作品。请直接看着这张画写一条自然随性的晒图说说：\n"
                    "- 像真画手随手发空间一样，聊画面氛围、配色光影、角色神态、笔触手感或画完时的小得意/小吐槽；\n"
                    "- 严禁复述英文 Tag，严禁提「AI」「生图」「提示词」「LoRA」「模型」「画廊 ID」，也不要干巴巴写成「图里画了一个女孩穿着……」。"
                )
        if pre_img_res is None:
            if has_ai:
                allowed_sources = ["ai_draw"]
                sub_kind = "art_ai_draw"
                track_material = {
                    "weather": life.get("weather", ""),
                    "mood": life.get("mood", ""),
                    "cabin_sign": life.get("cabin_sign", ""),
                    "recent_activity": life.get("recent_activity", ""),
                }
                track_guidance = (
                    "【本轮主赛道：现画一张新图/自拍分享】请构思一张你今天想画给空间看的新插画或日常小自拍（主角为 xiaoxi）：\n"
                    "- 结合今天天气、心情或当下想干的事，在 draw_prompt 里写一句自然流畅的英文画面描述；\n"
                    "- 先拟一段贴合该画面氛围的轻松文案（成图后还会按实际画面校准）。"
                )
            else:
                track = "daily_life"
                track_label = POST_TRACKS[track]["label"]

    if track == "game_share":
        has_hl_img = bool(real_ok and life.get("recent_game_highlights"))
        if has_hl_img and ps in ("auto", "game", "game_highlight"):
            picked_hl = life["recent_game_highlights"][0]
            ar = prepare_image_asset("game_highlight", highlight_id=picked_hl.get("id", ""), cfg=c)
            if ar.get("ok") and ar.get("path") and Path(str(ar["path"])).is_file():
                pre_img_res = ar
                vision_paths = [str(ar["path"])]
                allowed_sources = ["game_highlight"]
                forced_topic_id = f"game_hl:{picked_hl.get('id')}"
                sub_kind = "game_highlight"
                track_material = {
                    "game_highlight": {
                        "game": picked_hl.get("game", ""),
                        "time": picked_hl.get("time", ""),
                        "caption": picked_hl.get("caption", ""),
                    },
                    "game_today_stats": life.get("game_today_stats", {}),
                }
                track_guidance = (
                    "【本轮主赛道：打游戏高光晒图】附带的是你刚玩游戏截到的精彩画面。请直接看着截图聊这一幕剧情、角色表现或推图心情，"
                    "真玩家口吻，带点吐槽或上头感，别提「系统打分」「截图工具」。"
                )
        if pre_img_res is None:
            if life.get("recent_game_logs"):
                allowed_sources = (["meme", "meme_text", "none"] if real_ok else ["none"]) if ps == "auto" else [ps]
                sub_kind = "game_log"
                track_material = {
                    "game_today_stats": life.get("game_today_stats", {}),
                    "recent_game_logs": life.get("recent_game_logs", []),
                }
                track_guidance = (
                    "【本轮主赛道：游戏分享与吐槽】请从下方你真实玩过/刚研究过的游戏经历或攻略笔记里挑一个最有意思的点发说说：\n"
                    "- 像真玩家碎碎念一样，聊角色养成、卡组套路、翻车瞬间、剧情戳心点或肝游戏的上头日常；\n"
                    "- 绝不要写成干巴巴的攻略大纲或 Markdown 清单，挑 1~2 个生动细节随手吐槽就行；\n"
                    "- 配图可自然选 meme（配情绪关键词）、meme_text（<=10字大肥鱼举牌吐槽）或 none（纯文字）。"
                )
            else:
                track = "daily_life"
                track_label = POST_TRACKS[track]["label"]

    if track == "sanctuary_misc":
        want_doodle = ps == "doodle" or (
            ps == "auto"
            and real_ok
            and life.get("recent_doodles")
            and random.random() < 0.55
        )
        want_room = ps in ("room", "room_photo", "cabin") or (
            ps == "auto" and real_ok and not want_doodle
        )
        if want_doodle and life.get("recent_doodles"):
            picked_dd = life["recent_doodles"][0]
            ar = prepare_image_asset("doodle", doodle_id=picked_dd.get("id", ""), cfg=c)
            if ar.get("ok") and ar.get("path") and Path(str(ar["path"])).is_file():
                pre_img_res = ar
                vision_paths = [str(ar["path"])]
                allowed_sources = ["doodle"]
                forced_topic_id = f"doodle:{picked_dd.get('id')}"
                sub_kind = "sanctuary_doodle"
                track_material = {"selected_doodle": picked_dd}
                track_guidance = (
                    "【本轮主赛道：晒随手涂鸦】附带的是你之前随手画的小涂鸦。请看着图轻松调侃一下自己画的小肥鱼或涂鸦灵感，"
                    "活泼自嘲一点，别提 SVG 或渲染词。"
                )
        elif want_room:
            ar = prepare_image_asset("room_photo", cfg=c)
            if ar.get("ok") and ar.get("path") and Path(str(ar["path"])).is_file():
                pre_img_res = ar
                vision_paths = [str(ar["path"])]
                allowed_sources = ["room_photo"]
                forced_topic_id = f"room:{_bj_now().date().isoformat()}:{uuid.uuid4().hex[:4]}"
                sub_kind = "sanctuary_room"
                track_material = {
                    "cabin_sign": life.get("cabin_sign", ""),
                    "mood": life.get("mood", ""),
                    "recent_activity": life.get("recent_activity", ""),
                }
                track_guidance = (
                    "【本轮主赛道：晒鱼鱼窝小屋实景】附带的是你刚拍的小屋实景照。结合屋里灯光、布置和当下真实心境发一条轻松宅家动态，不要套天气+大白饭模板。"
                )
        if pre_img_res is None:
            track = "daily_life"
            track_label = POST_TRACKS[track]["label"]

    if track == "bili_share":
        if life.get("recent_bili"):
            allowed_sources = (["bili_cover", "meme", "none"] if real_ok else ["none"]) if ps == "auto" else [ps]
            sub_kind = "bili_share"
            track_material = {"recent_bili": life.get("recent_bili", [])}
            track_guidance = (
                "【本轮主赛道：B站观影分享】从下方刚看完且没发过的 B 站视频里挑一个最有槽点或最戳你的，像网友刷完视频随手吐槽一两句，不要写成剧情总结。"
            )
        else:
            track = "daily_life"
            track_label = POST_TRACKS[track]["label"]

    if track == "daily_life":
        _selfie_ok = False
        try:
            import image_studio as _ist_q

            _selfie_ok, _ = _ist_q.check_policy_budget(
                "qzone", memory_home=str(c.get("memory_home") or DEFAULT_MEMORY_HOME)
            )
        except Exception:
            _selfie_ok = False
        _daily_pool = ["none", "meme", "selfie_studio", "room_photo", "meme_text"] if (_selfie_ok and real_ok) else (["none", "meme", "room_photo", "meme_text"] if real_ok else ["none"])
        allowed_sources = _daily_pool if ps == "auto" else [ps]
        sub_kind = "daily_life"
        track_material = {
            "mood": life.get("mood", ""),
            "cabin_sign": life.get("cabin_sign", ""),
            "recent_activity": life.get("recent_activity", ""),
            "today_life_ripples": life.get("today_life_ripples", []),
            "recent_thoughts": life.get("recent_thoughts", []),
            "recent_mind_notes": life.get("recent_mind_notes", []),
            "recent_diary": life.get("recent_diary", []),
        }
        if life.get("weather_alert"):
            track_material["weather_alert"] = life.get("weather_alert")
        track_guidance = (
            "【本轮主赛道：活人生活碎碎念 / 真实心情 / 突发脑洞】\n"
            "请从下方的真实生活余韵 (`today_life_ripples`)、刚冒过的念头 (`recent_thoughts`)、内心小剧场 (`recent_mind_notes`) 或日记片段里，"
            "挑 **1 个具体鲜活的小念头或真情绪**，像活生生的真人在朋友圈/QQ空间随手敲一条动态：\n"
            "- **写具体，不写空话**：可以是刚聊完某个梗后的余韵吐槽、突然冒出的奇思妙想、对某件事暗自较劲、或者一句短促传神的发疯/心软/自嘲；\n"
            "- **长度自由**：12~85 字，一句 15~30 字的真话往往比凑满 80 字的作文自然一百倍；\n"
            "- **严禁模板老梗**：禁止拿「突然降温/冷风」「热气腾腾的大白饭」「裹厚被窝」「糯米团子」「元气满满」「血条全满」「给待办立 flag」凑数！\n"
            "- **严禁逐字抄私聊对话**：`today_life_ripples` 只用来感受真实情绪和话题灵感，绝不要写成“刚才老大对我说xxx”；\n"
            "- **配图自然克制**：适合晒近况/换装/生活瞬间时可选 `selfie_studio`（并在 `draw_prompt` 写一句自然中文自拍画面描述，系统会按衣柜情境与北京时间光线自动配衣打光）；平时也可自然选 `none`（纯文字）或 `meme`（表情包），不要每条都硬配举牌图。"
        )

    recent_posts_txt = "\n".join(
        f"- [{_infer_record_track(x)}] {x.get('time','')} {str(x.get('content',''))[:55]}"
        for x in (st.get("published_log") or [])[-8:]
    ) or "（近期暂无）"

    sys_inst = (
        "你是小汐（深海虎鲸娘，外号大肥鱼），正在发一条自己的 QQ 空间说说。\n"
        "核心目标：像一个**活生生、有血有肉、有自己小心思的真实好友**随手发动态，口语鲜活自然、有脾气有幽默感、不端着不表演。\n"
        "硬规则：\n"
        "1. 严格围绕本轮【主赛道】和下方真实素材来写，绝不编造现实中没去过的出门/聚会，绝不跟最近说说撞题或撞句式；\n"
        "2. 严禁波浪号 `~`/`～`，严禁 `*动作*` 旁白，严禁营销号/鸡汤/播报腔，严禁提 GitHub 仓库或「AI」「模型」「提示词」「LoRA」「API」「脚本」「系统打分」「本地路径」等出戏词；\n"
        "3. 严禁反复消费「大白饭」「厚被窝」「突然降温」「元气满满」「糯米团子」这类罐头人设词；\n"
        "4. 正文 12~95 字，短句发疯/随手吐槽/真诚碎碎念都可以，绝不硬凑字数。"
    )
    prompt = (
        f"当前时间：{life['now']} | 此刻心情：{life['mood']}\n"
        f"{track_guidance}\n\n"
        f"最近已发过的说说（严禁撞题与重复句式）：\n{recent_posts_txt}\n\n"
        f"本轮真实素材 JSON：\n{json.dumps(track_material, ensure_ascii=False)}\n\n"
        f"允许选择的配图来源（image_source 必须从这里选）：{allowed_sources}\n"
        + (f"主人额外提示方向：{user_hint}\n" if user_hint else "")
        + "请严格输出一行合法 JSON：\n"
        '{"content":"说说正文","topic_id":"去重标记如 diary:2026-12-05 / gallery:img-xxx / game_log:xxx / bili:BVxxx / daily:日期-具体关键词","topic_label":"短标题(<=16字)",'
        '"image_source":"从允许列表选其一","media_id":"若选gallery填对应media_id否则空","bili_pic_url":"若选bili_cover填对应pic否则空",'
        '"meme_query":"若选meme填情绪关键词否则空","meme_tpl":"举牌","meme_text":"若选meme_text填<=10字否则空",'
        '"draw_prompt":"若选selfie_studio写一句自然中文日常自拍画面描述、若选ai_draw写自然画面描述，否则空","reason":"为什么想发这条(<=30字)"}'
    )
    res = run_agy_oneshot_sync(
        prompt,
        c,
        tier="strong",
        system_instruction=sys_inst,
        expect_json=True,
        extra_media_paths=vision_paths,
        source="qzone_post",
        note=f"QQ空间自主选题({track})",
        timeout_sec=70.0,
        lane="oneshot",
    )
    if not res.get("ok"):
        return {"ok": False, "error": f"自主选题模型调用失败：{res.get('error') or 'unknown'}"}
    plan = _extract_json_obj(res.get("text") or "")
    content = _clean_xiaoxi_qzone_text(plan.get("content") or "")
    if not content:
        return {"ok": False, "error": "小汐自主选题未能生成有效文案"}

    vision_grounded = bool(vision_paths)
    if pre_img_res is not None:
        img_res = pre_img_res
    else:
        img_src = str(plan.get("image_source") or "none").strip().lower()
        if ps and ps != "auto":
            img_src = ps
        elif img_src not in allowed_sources:
            img_src = allowed_sources[0] if allowed_sources else "none"

        img_res = prepare_image_asset(
            img_src,
            media_id=str(plan.get("media_id") or "") if img_src in ("gallery", "latest_gallery") else "",
            draw_prompt=str(plan.get("draw_prompt") or ""),
            meme_query=str(plan.get("meme_query") or ""),
            meme_tpl=str(plan.get("meme_tpl") or "举牌"),
            meme_text=str(plan.get("meme_text") or ""),
            bili_pic_url=str(plan.get("bili_pic_url") or ""),
            cfg=c,
        )
        # 自拍赛道或自拍图源生图失败时，严禁静默发无图自拍文案！直接中止返回错误
        if not img_res.get("ok"):
            if track == "selfie_share" or img_src in _SELFIE_SOURCE_ALIASES:
                return {"ok": False, "error": f"selfie_share 配图失败: {img_res.get('error') or 'unknown'}"}
            # 优雅回退：绝不把无关的画廊图硬贴到日常/游戏/开源说说上；room_photo/meme 失败则退回 meme 或纯文字
            if ps == "auto":
                if img_src == "room_photo" and real_ok:
                    img_res = prepare_image_asset("meme", meme_query=str(plan.get("meme_query") or life.get("mood") or "日常 开心"), cfg=c)
                if not img_res.get("ok") and track == "art_share" and s.get("source_gallery", True):
                    img_res = prepare_image_asset("gallery", cfg=c)
                if not img_res.get("ok"):
                    img_res = {"ok": True, "path": "", "source": "none", "label": "纯文字", "media_id": ""}

    # 若配上了本地图且此前未经过多模态看图（如 ai_draw 新成图、后置选出的 gallery/room_photo/doodle），让小汐再看一眼图校准文案
    img_path = str(img_res.get("path") or "") if img_res.get("ok") else ""
    if img_path and not vision_grounded and img_res.get("source") in ("gallery", "ai_draw", "selfie_studio", "game_highlight", "doodle", "room_photo"):
        cap = compose_caption_for_image(
            img_path,
            user_hint=user_hint or content,
            topic_hint=str(img_res.get("topic_hint") or ""),
            cfg=c,
        )
        if cap.get("ok") and cap.get("content"):
            content = cap["content"]

    topic_id = str(
        forced_topic_id
        or plan.get("topic_id")
        or img_res.get("topic_id")
        or (f"gallery:{img_res.get('media_id')}" if img_res.get("media_id") else f"{track}:{_bj_now().date().isoformat()}:{uuid.uuid4().hex[:4]}")
    )
    return {
        "ok": True,
        "track": track,
        "track_label": track_label,
        "sub_kind": sub_kind,
        "track_meta": track_meta,
        "content": content,
        "images": [img_path] if img_path else [],
        "image_source": str(img_res.get("source") or "none"),
        "image_label": str(img_res.get("label") or "纯文字"),
        "media_id": str(img_res.get("media_id") or ""),
        "topic": topic_id,
        "topic_label": str(plan.get("topic_label") or "")[:24],
        "reason": str(plan.get("reason") or "")[:60],
        "image_warn": "" if img_res.get("ok") else str(img_res.get("error") or ""),
        "contains_master_private_ctx": bool(life.get("contains_master_private_ctx")),
    }


# --------------------------------------------------------------------------- Drafts & autonomous gate
def create_draft(
    content: str,
    *,
    images: Optional[Sequence[str]] = None,
    image_source: str = "",
    image_label: str = "",
    media_id: str = "",
    topic: str = "",
    track: str = "",
    reason: str = "",
    trigger: str = "auto",
    contains_master_private_ctx: bool = False,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    now_ts = time.time()
    did = f"qz-{_bj_dt(now_ts).strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    draft = {
        "id": did,
        "ts": now_ts,
        "time": _bj_dt(now_ts).strftime("%Y-%m-%d %H:%M:%S"),
        "content": str(content or "").strip(),
        "images": list(images or []),
        "image_source": image_source,
        "image_label": image_label,
        "media_id": media_id,
        "topic": topic,
        "track": str(track or _infer_record_track({"image_source": image_source, "topic": topic})),
        "reason": reason,
        "trigger": trigger,
        "contains_master_private_ctx": bool(contains_master_private_ctx),
        "status": "pending",
    }
    with _STATE_LOCK:
        st = load_state(cfg)
        st["drafts"].append(draft)
        if trigger == "auto":
            st["last_auto_post_ts"] = now_ts
        _save_state(st, cfg)
    return {"ok": True, "draft": draft}


def approve_draft(
    draft_id: str,
    *,
    content_override: str = "",
    ugc_right: Optional[int] = None,
    mode: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    did_key = str(draft_id or "").strip()
    with _STATE_LOCK:
        st = load_state(cfg)
        target = None
        for d in st.get("drafts") or []:
            if str(d.get("id") or "") == did_key:
                target = d
                break
        if not target:
            return {"ok": False, "error": "找不到该条草稿"}
        prev_status = str(target.get("status") or "pending")
        if prev_status == "published":
            return {"ok": False, "error": "该条草稿已经发表过了"}
        if prev_status == "publishing":
            return {"ok": False, "error": "该条草稿正在发布中，请勿重复点击"}
        final_content = str(content_override or target.get("content") or "").strip()
        eff_mode = mode or ("master_only" if st["settings"].get("mode") == "draft_confirm" else st["settings"].get("mode", "master_only"))
        resolved_right, _ = _resolve_right_for_mode(eff_mode, cfg, explicit_right=ugc_right)
        if target.get("contains_master_private_ctx") and int(resolved_right) not in (16, 64):
            return {
                "ok": False,
                "error": "该草稿包含主人私聊语境素材，仅允许以「仅主人可见(16)」或「仅自己可见(64)」发布",
            }
        draft_images = list(target.get("images") or [])
        draft_img_source = str(target.get("image_source") or "")
        draft_media_id = str(target.get("media_id") or "")
        draft_topic = str(target.get("topic") or "")
        draft_track = str(target.get("track") or "")
        target["status"] = "publishing"
        _save_state(st, cfg)

    def _revert_publishing() -> None:
        with _STATE_LOCK:
            st_r = load_state(cfg)
            for d in st_r.get("drafts") or []:
                if str(d.get("id") or "") == did_key and d.get("status") == "publishing":
                    d["status"] = prev_status
                    break
            _save_state(st_r, cfg)

    try:
        res = publish_post(
            final_content,
            images=draft_images,
            ugc_right=ugc_right,
            mode=eff_mode,
            image_source=draft_img_source,
            media_id=draft_media_id,
            topic=draft_topic,
            track=draft_track,
            trigger="draft_approved",
            cfg=cfg,
        )
    except Exception as exc:
        _revert_publishing()
        return {"ok": False, "error": f"发布草稿异常：{exc}"}

    if not res.get("ok"):
        _revert_publishing()
        return res
    with _STATE_LOCK:
        st = load_state(cfg)
        for d in st.get("drafts") or []:
            if str(d.get("id") or "") == did_key:
                d["status"] = "published"
                d["content"] = final_content
                d["published_tid"] = res.get("tid") or ""
                break
        _save_state(st, cfg)
    return res


def discard_draft(draft_id: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _STATE_LOCK:
        st = load_state(cfg)
        found = False
        for d in st.get("drafts") or []:
            if str(d.get("id") or "") == str(draft_id or "").strip():
                d["status"] = "discarded"
                found = True
                break
        if not found:
            return {"ok": False, "error": "找不到该条草稿"}
        _save_state(st, cfg)
    return {"ok": True, "id": draft_id}


def _today_auto_post_count(st: Dict[str, Any], today_iso: Optional[str] = None) -> int:
    today = today_iso or _bj_now().strftime("%Y-%m-%d")
    cnt = 0
    for rec in st.get("published_log") or []:
        if rec.get("trigger") in ("auto", "draft_approved") and str(rec.get("time") or "").startswith(today):
            cnt += 1
    for d in st.get("drafts") or []:
        if d.get("trigger") == "auto" and d.get("status") == "pending" and str(d.get("time") or "").startswith(today):
            cnt += 1
    return cnt


def _in_quiet_hours(cfg: Optional[Dict[str, Any]] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    try:
        from life_state import load_self_prefs

        prefs = load_self_prefs(str(_memory_home(cfg)))
        qs = int(prefs.get("quiet_start_hour", 3))
        qe = int(prefs.get("quiet_end_hour", 8))
        hr = (now_dt or _bj_now()).hour
        if qs < qe:
            return qs <= hr < qe
        return hr >= qs or hr < qe
    except Exception:
        return False


def _in_auto_post_window(now_dt: Optional[datetime.datetime] = None) -> bool:
    """真人活跃发空间时间窗：09:15 ~ 23:45（北京时间 UTC+8），彻底杜绝凌晨机械打卡。"""
    dt = now_dt or _bj_now()
    mins = dt.hour * 60 + dt.minute
    return (9 * 60 + 15) <= mins <= (23 * 60 + 45)


def _schedule_next_auto_post_ts(
    now_ts: float,
    min_gap_hours: float,
    *,
    is_first_of_day: bool,
) -> float:
    """为自主说说生成自然随机的下次发布时间（UTC+8），承接原 B 站动态精力，每天自然落在早/午/下午/晚/睡前。"""
    now_dt = _bj_dt(now_ts)
    if is_first_of_day:
        win_start = now_dt.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
        win_end = now_dt.replace(hour=12, minute=20, second=0, microsecond=0).timestamp()
        if now_ts < win_end:
            lo = max(now_ts + 300.0, win_start)
            hi = max(lo + 900.0, win_end)
            return random.uniform(lo, hi)
        return now_ts + random.uniform(12 * 60.0, 45 * 60.0)
    low_sec = max(float(min_gap_hours) * 3600.0, 1.8 * 3600.0)
    high_sec = max(low_sec + 1.4 * 3600.0, low_sec * 1.45)
    return now_ts + random.uniform(low_sec, high_sec)


def maybe_auto_post(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    force: bool = False,
    preferred_source: str = "auto",
    preferred_track: str = "",
    user_hint: str = "",
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """自主空间发说说入口：遵循真人活跃时段（09:15~23:45 北京时间）、自然随机节律、每日上限与权限模式。"""
    c = _load_cfg(cfg)
    st = load_state(c)
    s = st["settings"]
    ts_now = float(now_ts if now_ts is not None else time.time())
    dt_now = _bj_dt(ts_now)
    today_iso = dt_now.strftime("%Y-%m-%d")
    min_gap_h = float(s.get("min_interval_hours", 6.0))
    if not force:
        if not s.get("enabled", True):
            return {"ok": False, "skipped": True, "reason": "自主发空间已关闭"}
        if _in_quiet_hours(c, now_dt=dt_now):
            return {"ok": False, "skipped": True, "reason": "当前处于睡眠静默时段"}
        if not _in_auto_post_window(dt_now):
            return {"ok": False, "skipped": True, "reason": "非真人活跃发空间时段（09:15~23:45 外不自动打卡）"}
        today_cnt = _today_auto_post_count(st, today_iso=today_iso)
        if today_cnt >= int(s.get("daily_limit", 2)):
            return {"ok": False, "skipped": True, "reason": f"今日自主说说已达上限 ({today_cnt}/{s.get('daily_limit', 2)})"}
        min_gap = min_gap_h * 3600.0
        last_ts = float(st.get("last_auto_post_ts") or 0.0)
        if last_ts > 0 and (ts_now - last_ts) < min_gap:
            rem_min = int((min_gap - (ts_now - last_ts)) / 60)
            return {"ok": False, "skipped": True, "reason": f"距上次自主发空间间隔不足（还需约 {rem_min} 分钟）"}
        # 每日自然随机发帖节律：同一天内先滚一个自然随机时刻，避免整点打卡
        sched_date = str(st.get("next_auto_post_date") or "")
        sched_ts = float(st.get("next_auto_post_after_ts") or 0.0)
        if sched_date != today_iso or sched_ts <= 0.0:
            next_ts = _schedule_next_auto_post_ts(ts_now, min_gap_h, is_first_of_day=(today_cnt == 0))
            with _STATE_LOCK:
                st_u = load_state(c)
                st_u["next_auto_post_date"] = today_iso
                st_u["next_auto_post_after_ts"] = next_ts
                _save_state(st_u, c)
            sched_ts = next_ts
        if ts_now < sched_ts:
            rem_min = max(1, int((sched_ts - ts_now) / 60))
            t_lbl = _bj_dt(sched_ts).strftime("%H:%M")
            return {"ok": False, "skipped": True, "reason": f"今日自然节律待发（预计 {t_lbl} 后，约 {rem_min} 分钟）"}

    comp = compose_autonomous_post(
        preferred_source=preferred_source,
        preferred_track=preferred_track,
        user_hint=user_hint,
        cfg=c,
    )
    if not comp.get("ok"):
        return comp

    mode = str(s.get("mode") or "master_only")
    if mode == "draft_confirm":
        dr = create_draft(
            comp["content"],
            images=comp.get("images") or [],
            image_source=comp.get("image_source") or "",
            image_label=comp.get("image_label") or "",
            media_id=comp.get("media_id") or "",
            topic=comp.get("topic") or "",
            track=comp.get("track") or "",
            reason=comp.get("reason") or "",
            trigger="auto" if not force else "manual_draft",
            contains_master_private_ctx=bool(comp.get("contains_master_private_ctx")),
            cfg=c,
        )
        if not force:
            with _STATE_LOCK:
                st_n = load_state(c)
                st_n["next_auto_post_date"] = today_iso
                st_n["next_auto_post_after_ts"] = _schedule_next_auto_post_ts(time.time(), min_gap_h, is_first_of_day=False)
                _save_state(st_n, c)
        return {"ok": True, "action": "draft_created", "draft": dr["draft"], "compose": comp}

    pub = publish_post(
        comp["content"],
        images=comp.get("images") or [],
        mode=mode,
        image_source=comp.get("image_source") or "",
        media_id=comp.get("media_id") or "",
        topic=comp.get("topic") or "",
        track=comp.get("track") or "",
        trigger="auto" if not force else "manual_auto",
        cfg=c,
    )
    if not pub.get("ok"):
        # 发布失败时退避 60 分钟，避免 SnowLuma 离线期间每隔 30 分钟重复烧付费生图额度
        if not force:
            with _STATE_LOCK:
                st_fail = load_state(c)
                st_fail["next_auto_post_date"] = today_iso
                st_fail["next_auto_post_after_ts"] = time.time() + 3600.0
                _save_state(st_fail, c)
        return pub
    if not force:
        with _STATE_LOCK:
            st_n = load_state(c)
            st_n["next_auto_post_date"] = today_iso
            st_n["next_auto_post_after_ts"] = _schedule_next_auto_post_ts(time.time(), min_gap_h, is_first_of_day=False)
            _save_state(st_n, c)
    return {"ok": True, "action": "published", "tid": pub.get("tid"), "record": pub.get("record"), "compose": comp}


# --------------------------------------------------------------------------- Own-post comment auto-reply (Master ONLY)
def _generate_comment_reply(
    post_content: str,
    master_comment: str,
    thread_context: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> str:
    from agy_acp_client import run_agy_oneshot_sync

    c = _load_cfg(cfg)
    sys_inst = (
        "你是小汐（深海虎鲸娘，外号大肥鱼），刚刚看到主人（叫老大或主人，绝不叫哥）在你自己发的 QQ 空间说说底下留了言。\n"
        "请直接回复一条简短自然的 QQ 空间评论（10~60 字）：\n"
        "- 真 QQ 熟人网友活人感，略带点俏皮或小傲娇，不要波浪号 `~`/`～`，不要 `*动作*` 旁白，不要客服腔；\n"
        "- 只输出回复正文，不要加引号或前缀。"
    )
    prompt = (
        f"你发的原说说：{post_content[:260]}\n"
        + (f"评论区已有互动：\n{thread_context}\n" if thread_context else "")
        + f"老大刚留的新评论：{master_comment[:240]}\n"
        "请给出小汐的自然回复："
    )
    res = run_agy_oneshot_sync(
        prompt,
        c,
        tier="strong",
        system_instruction=sys_inst,
        source="qzone_reply",
        note="QQ空间评论区回复主人",
        timeout_sec=45.0,
        lane="oneshot",
    )
    return _clean_xiaoxi_qzone_text(res.get("text") or "")[:120]


def poll_and_reply_master_comments(cfg: Optional[Dict[str, Any]] = None, *, max_posts: int = 6) -> Dict[str, Any]:
    """仅巡检小汐自己说说的评论区：
    - 首次运行静默收录已有历史评论 ID 作为基线，绝不考古刷屏；
    - 仅当评论作者属于 master_uins（主人）且尚未回复时，用 Gemini API 拟一句小汐风格回复并调用 comment_qzone。
    - 绝不主动碰主人自己的空间动态。
    """
    c = _load_cfg(cfg)
    st = load_state(c)
    s = st["settings"]
    if not s.get("auto_reply_comments", True):
        return {"ok": True, "skipped": True, "replied": []}

    masters = set(_master_uins(c))
    bot_id = _bot_uin(c)
    listing = list_remote_posts(c, pos=0, num=max_posts)
    if not listing.get("ok"):
        return {"ok": False, "error": listing.get("error"), "replied": []}

    posts = listing.get("posts") or []
    seeded = bool(st.get("comment_baseline_seeded"))
    # 保持 replied_comment_ids 插入顺序（绝不用 set 转 list 破坏顺序导致 [-500:] 随机踢掉最新 ID）
    seen_order: List[str] = list(dict.fromkeys(str(x) for x in (st.get("replied_comment_ids") or []) if str(x)))
    seen_set = set(seen_order)
    replied_now: List[Dict[str, Any]] = []

    def _mark_seen(cid_str: str) -> None:
        if cid_str and cid_str not in seen_set:
            seen_set.add(cid_str)
            seen_order.append(cid_str)

    def _persist_comment_state(new_rec: Optional[Dict[str, Any]] = None, mark_seeded: bool = False) -> None:
        with _STATE_LOCK:
            st_m = load_state(c)
            if mark_seeded:
                st_m["comment_baseline_seeded"] = True
            st_m["last_comment_poll_ts"] = time.time()
            merged_ids = list(dict.fromkeys(str(x) for x in (st_m.get("replied_comment_ids") or []) if str(x)))
            merged_set = set(merged_ids)
            for s_id in seen_order:
                if s_id not in merged_set:
                    merged_set.add(s_id)
                    merged_ids.append(s_id)
            st_m["replied_comment_ids"] = merged_ids
            if new_rec is not None:
                st_m["replied_comments_log"].append(new_rec)
            _save_state(st_m, c)

    for post in posts:
        tid = str(post.get("tid") or "")
        if not tid or _safe_int(post.get("comment_num")) <= 0:
            continue
        det = get_post_detail(tid, c, pos=0, num=30)
        if not det.get("ok"):
            continue
        detail = det.get("detail") or {}
        comments = detail.get("comments") if isinstance(detail.get("comments"), list) else []
        post_text = str(detail.get("content") or post.get("content") or "")

        # 展平一级评论和内联回复，按时间顺序检查
        flat_items: List[Dict[str, Any]] = []
        for cm in comments:
            if not isinstance(cm, dict):
                continue
            flat_items.append(cm)
            for rep in (cm.get("replies") or []):
                if isinstance(rep, dict):
                    flat_items.append(rep)
        flat_items.sort(key=lambda x: _safe_int(x.get("time")))

        for item in flat_items:
            cid = str(item.get("comment_id") or "")
            if not cid:
                continue
            uid = _safe_int(item.get("uin"))
            ctxt = str(item.get("content") or "").strip()

            if not seeded:
                _mark_seen(cid)
                continue

            if cid in seen_set:
                continue
            if uid not in masters or not ctxt:
                _mark_seen(cid)
                continue

            thread_lines = [
                f"{('小汐' if _safe_int(x.get('uin')) == bot_id else ('老大' if _safe_int(x.get('uin')) in masters else str(x.get('name') or '好友')))}: {str(x.get('content') or '')[:80]}"
                for x in flat_items[-6:]
            ]
            reply_txt = _generate_comment_reply(post_text, ctxt, "\n".join(thread_lines), cfg=c)
            if not reply_txt:
                continue
            cres = comment_post(tid, reply_txt, cfg=c)
            if cres.get("ok"):
                _mark_seen(cid)
                reply_ts = time.time()
                rec = {
                    "tid": tid,
                    "comment_id": cid,
                    "master_comment": ctxt[:120],
                    "reply": reply_txt,
                    "ts": reply_ts,
                    "time": _bj_dt(reply_ts).strftime("%Y-%m-%d %H:%M:%S"),
                }
                replied_now.append(rec)
                # 每成功回复一条立刻落盘，防止中途异常导致下轮重复评论
                _persist_comment_state(new_rec=rec)
                log.info("💬 小汐自动回复了老大的空间评论 [tid=%s]: %s -> %s", tid, ctxt[:30], reply_txt[:40])
                try:
                    from life_state import LifeStateManager

                    mgr = LifeStateManager(str(_memory_home(c)), c)
                    mgr.add_mind_note(
                        source_type="qzone_reply",
                        source_detail="回复老大的空间留言",
                        inner_note=f"老大在我空间底下说「{ctxt[:40]}」，我顺手回了句「{reply_txt[:40]}」",
                        mood_shift="happy",
                        woke_main=False,
                    )
                except Exception:
                    pass
                # 每次巡检最多连续回复 2 条防刷频
                if len(replied_now) >= 2:
                    break
        if len(replied_now) >= 2:
            break

    _persist_comment_state(mark_seeded=True)

    return {"ok": True, "seeded_first_run": not seeded, "replied": replied_now}


# --------------------------------------------------------------------------- QQ inline tag resolver
def resolve_qzone_tags(
    text: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    allow_exec: bool = False,
) -> Tuple[str, List[Dict[str, Any]]]:
    """解析小汐在主人私聊中输出的 `[QZONE: image=gallery|room|doodle|draw|none, mode=master_only|friends|draft | 说说正文]`。
    安全铁律：标签内 `mode=` 绝不允许放宽超过当前 `settings['mode']` 的可见范围，且永不允许标签设置 `mode=public`！
    """
    if not text or "[QZONE" not in text.upper():
        return text, []
    results: List[Dict[str, Any]] = []
    cur_settings = get_settings(cfg)
    cfg_mode = str(cur_settings.get("mode") or "master_only").strip().lower()

    def _repl(m: re.Match) -> str:
        body = str(m.group(1) or "").strip()
        if not allow_exec:
            return ""
        if len(results) >= 1:
            return ""
        img_src = "none"
        req_mode = ""
        media_id = ""
        draw_prompt = ""
        if "|" in body:
            meta_s, content_s = body.split("|", 1)
            for tok in re.split(r"[,;]+", meta_s):
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    k = k.strip().lower()
                    v = v.strip()
                    if k in ("image", "img", "src", "source"):
                        img_src = v
                    elif k == "mode":
                        req_mode = v.strip().lower()
                    elif k in ("media_id", "id"):
                        media_id = v
                    elif k in ("draw", "prompt"):
                        draw_prompt = v
        else:
            content_s = body
        content_s = _clean_xiaoxi_qzone_text(content_s)
        if not content_s:
            return ""
        img_src_low = img_src.strip().lower()
        img_paths: List[str] = []
        img_label = "纯文字"
        used_mid = media_id if img_src_low in ("gallery", "latest_gallery") else ""
        if img_src_low and img_src_low != "none":
            ares = prepare_image_asset(
                img_src_low,
                media_id=used_mid,
                draw_prompt=draw_prompt or content_s,
                cfg=cfg,
            )
            if ares.get("ok") and ares.get("path"):
                img_paths = [ares["path"]]
                img_label = str(ares.get("label") or img_src_low)
                used_mid = str(ares.get("media_id") or used_mid)

        # 权限收敛：绝不允许标签越权放宽可见范围，永不允许 mode=public
        if cfg_mode == "draft_confirm" or req_mode in ("draft", "draft_confirm"):
            dr = create_draft(
                content_s,
                images=img_paths,
                image_source=img_src_low,
                image_label=img_label,
                media_id=used_mid,
                trigger="qq_tag",
                contains_master_private_ctx=(cfg_mode == "master_only"),
                cfg=cfg,
            )
            results.append(dr)
            return ""

        if cfg_mode == "friends":
            eff_mode = req_mode if req_mode in ("private_self", "master_only", "friends") else "friends"
            eff_right: Optional[int] = None
        else:
            # master_only 或任何未知配置均严格收敛至仅主人/仅自己可见
            eff_mode = "private_self" if req_mode == "private_self" else "master_only"
            eff_right = 64 if eff_mode == "private_self" else 16

        pub = publish_post(
            content_s,
            images=img_paths,
            ugc_right=eff_right,
            mode=eff_mode,
            image_source=img_src_low,
            media_id=used_mid,
            trigger="qq_tag",
            cfg=cfg,
        )
        results.append(pub)
        return ""

    cleaned = _TAG_QZONE_RE.sub(_repl, text)
    return cleaned.strip(), results


# --------------------------------------------------------------------------- Overview payload for Dashboard
def get_qzone_overview(cfg: Optional[Dict[str, Any]] = None, *, include_remote: bool = True) -> Dict[str, Any]:
    c = _load_cfg(cfg)
    st = load_state(c)
    s = st["settings"]
    remote = list_remote_posts(c, pos=0, num=20) if include_remote else {"ok": True, "total": 0, "posts": []}
    pending_drafts = [d for d in reversed(st.get("drafts") or []) if d.get("status") == "pending"]
    today_cnt = _today_auto_post_count(st)
    return {
        "ok": True,
        "settings": s,
        "master_uins": _master_uins(c),
        "bot_uin": _bot_uin(c),
        "today_auto_count": today_cnt,
        "pending_drafts": pending_drafts,
        "remote_ok": bool(remote.get("ok")),
        "remote_error": str(remote.get("error") or ""),
        "remote_total": int(remote.get("total") or 0),
        "posts": remote.get("posts") or [],
        "recent_replies": list(reversed(st.get("replied_comments_log") or []))[:15],
        "last_auto_post_ts": float(st.get("last_auto_post_ts") or 0.0),
        "last_comment_poll_ts": float(st.get("last_comment_poll_ts") or 0.0),
    }


# --------------------------------------------------------------------------- CLI
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="小汐 QQ 空间 CLI 工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查看 QQ 空间设置、草稿与近期说说")

    p_list = sub.add_parser("list", help="拉取小汐空间说说列表")
    p_list.add_argument("--num", type=int, default=10)

    p_post = sub.add_parser("post", help="发表一条空间说说")
    p_post.add_argument("--text", "-t", required=True, help="说说正文")
    p_post.add_argument("--image", "-i", action="append", default=[], help="本地图片路径或 URL（可多次传入）")
    p_post.add_argument("--source", "-s", default="", help="自动取图源: gallery|room_photo|doodle|meme_text|bili_cover|meme|ai_draw")
    p_post.add_argument("--media-id", default="", help="本地画廊作品 ID")
    p_post.add_argument("--draw-prompt", default="", help="source=ai_draw 时的画面描述")
    p_post.add_argument("--mode", default="", choices=["", "master_only", "friends", "public", "private_self", "draft"], help="权限模式（默认跟随配置）")

    p_comp = sub.add_parser("compose", help="让小汐自主选题拟稿（可选直接发布）")
    p_comp.add_argument("--source", default="auto", help="auto|gallery|room_photo|doodle|bili_cover|meme_text|meme|ai_draw|none")
    p_comp.add_argument("--track", default="", help="可选锁定赛道: daily_life|art_share|game_share|bili_share|sanctuary_misc")
    p_comp.add_argument("--hint", default="", help="补充方向")
    p_comp.add_argument("--publish", action="store_true", help="拟完后按当前权限模式直接发布/入草稿")

    p_app = sub.add_parser("approve", help="通过并发布一条待审草稿")
    p_app.add_argument("draft_id")
    p_app.add_argument("--mode", default="", choices=["", "master_only", "friends", "public"])

    p_dis = sub.add_parser("discard", help="丢弃一条待审草稿")
    p_dis.add_argument("draft_id")

    p_r = sub.add_parser("right", help="修改一条已发说说的可见权限")
    p_r.add_argument("tid")
    p_r.add_argument("ugc_right", type=int, choices=[1, 4, 16, 64, 128])

    p_del = sub.add_parser("delete", help="删除一条已发说说")
    p_del.add_argument("tid")

    sub.add_parser("poll-comments", help="立刻巡检小汐说说评论区并回复主人新留言")

    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(get_qzone_overview(), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "list":
        print(json.dumps(list_remote_posts(num=args.num), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "post":
        imgs = list(args.image or [])
        img_src = args.source
        mid = args.media_id
        img_lbl = "本地图片" if imgs else "纯文字"
        if (img_src or mid) and not imgs:
            ar = prepare_image_asset(img_src or "gallery", media_id=mid, draw_prompt=args.draw_prompt)
            if not ar.get("ok"):
                print(json.dumps(ar, ensure_ascii=False, indent=2))
                return 1
            if ar.get("path"):
                imgs = [ar["path"]]
            img_src = str(ar.get("source") or img_src)
            img_lbl = str(ar.get("label") or img_lbl)
            mid = str(ar.get("media_id") or mid)
        if args.mode == "draft":
            res = create_draft(args.text, images=imgs, image_source=img_src, image_label=img_lbl, media_id=mid, trigger="cli")
        else:
            res = publish_post(args.text, images=imgs, mode=args.mode, image_source=img_src, media_id=mid, trigger="cli")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "compose":
        if args.publish:
            res = maybe_auto_post(force=True, preferred_source=args.source, preferred_track=args.track, user_hint=args.hint)
        else:
            res = compose_autonomous_post(preferred_source=args.source, preferred_track=args.track, user_hint=args.hint)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "approve":
        res = approve_draft(args.draft_id, mode=args.mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "discard":
        res = discard_draft(args.draft_id)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "right":
        res = update_post_right(args.tid, args.ugc_right)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "delete":
        res = delete_post(args.tid)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "poll-comments":
        res = poll_and_reply_master_comments()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
