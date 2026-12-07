#!/usr/bin/env python3
"""
小汐纯官方 Gemini API 客户端（基于 google-genai SDK，零 agy 依赖）
-----------------------------------------------------------------
核心特性：
1. 彻底解耦 Antigravity 客户端/订阅：全程直连官方 Gemini API (`generativelanguage.googleapis.com`)，零反代风险。
2. 原汁原味大脑 + 极省小脑：
   - 主对话：默认 `gemini-4-hydrogen` + `ThinkingLevel.MEDIUM`（中文 Thinking 实时写入 `acp_thinking.jsonl` 供观察舱展示）；
   - 小脑/门控/记忆提炼：默认 `gemini-3.5-flash-lite` + `ThinkingLevel.MINIMAL`。
3. 隐式 Prompt 缓存友好 + 智能历史压缩：
   - 将人设 (`XIAOXI_SOUL.md` / `system_prompt`) 与稳定 L0 记忆卡放在 `system_instruction`，最大化自动 Prompt Cache 命中（90% 折扣）；
   - 持久化多轮会话于 `~/.xiaoxi-memory/gemini_sessions.json`，存入历史时自动剥离单轮临时表情包候选表与档位壳，减少 60%+ 重复输入 Token。
4. 原生多模态：
   - 自动识别 prompt 中的 QQ 暂存图片 (`tmp_imgs/*`)、桌宠贴图/截屏与 B 站缓存 MP4 (`tmp_bili/*.mp4`)；
   - 图片直接 `Part.from_bytes`（`.gif` 自动用 Pillow 转首帧 PNG 确保 100% 兼容）；
   - ≤18MB 视频直传内联字节，>18MB 自动走 `client.files.upload` 并在调用后立刻清理远端临时文件。
5. 智能 Google Search Grounding：
   - `api_google_search_mode = "smart"`（默认）：仅对需要查资料/实时信息的提问挂载 Google Search，纯日常拌嘴零额外搜索费。
6. 本地日/月费用硬熔断：
   - 每次调用前强校验 `usage_telemetry.get_api_spend_status()`，达到日限（默认 $2）或月限（默认 $35）直接物理拒调，绝不反扣银行卡。
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
from google import genai
from google.genai import types

from usage_telemetry import (
    DEFAULT_MEMORY_HOME,
    estimate_call_cost_usd,
    estimate_tokens,
    get_api_spend_status,
    record_usage,
)
try:
    from platform_compat import default_workspace_dir as _default_workspace_dir
except Exception:
    def _default_workspace_dir() -> str:
        return str(Path.home() / ".gemini" / "antigravity" / "xiaoxi-workspace")

log = logging.getLogger("xiaoxi-gemini-api")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"

_CLIENT_LOCK = threading.Lock()
_CLIENT_CACHE: Dict[Tuple[str, str, int], genai.Client] = {}
_SESS_LOCK = threading.Lock()
_THINK_LOG_LOCK = threading.Lock()
_FREE_COOL_LOCK = threading.Lock()
_FREE_COOLDOWN_UNTIL: Dict[str, float] = {}

DEFAULT_FREE_ROUTE_SOURCES: Tuple[str, ...] = (
    "gate_group",
    "gate_subconscious",
    "bili_watch",
    "github_read",
    "activity",
    "doodle_easel",
)

# 隐私敏感场景（含主人私聊/记忆原话）绝不走免费层，避免数据被用于模型训练
PAID_ONLY_PRIVACY_SOURCES = frozenset(
    {
        "qq_private",
        "qq_group",
        "desk_pet",
        "proactive",
        "morning",
        "memory_distill",
        "sleep_memory",
        "web_lab",
    }
)

# 兼容各处提示词里的媒体路径格式
_STAGED_IMG_PATTERNS = (
    re.compile(r"\[收到图片已暂存至本地[^\]]*?:\s*([^\]]+)\]"),
    re.compile(r"(?m)^\s*-\s*([A-Za-z]:[\\/][^\r\n]+?tmp_imgs[\\/][^\r\n]+?\.(?:png|jpe?g|webp|gif|bmp))\s*$", re.IGNORECASE),
    re.compile(r"([A-Za-z]:[\\/][^\r\n\]\"'（）()]+?tmp_imgs[\\/][^\r\n\]\"'（）()]+?\.(?:png|jpe?g|webp|gif|bmp))", re.IGNORECASE),
)
_STAGED_VIDEO_PATTERNS = (
    re.compile(r"已缓存(?:（[^）]*）)?[：:]\s*([A-Za-z]:[\\/][^\r\n（(]+?\.mp4)", re.IGNORECASE),
    re.compile(r"([A-Za-z]:[\\/][^\r\n\]\"'（）()]+?tmp_bili[\\/][^\r\n\]\"'（）()]+?\.mp4)", re.IGNORECASE),
)

_SEARCH_TRIGGER_RE = re.compile(
    r"(?:查一下|搜一下|搜索|帮我查|帮我搜|查查|最新|新闻|热搜|价格|多少钱|汇率|股价|股票|"
    r"天气|气温|官网|链接|攻略|评测|测评|排行|版本|更新了什么|什么时候出|发售|上映|开服|卡池|复刻|"
    r"新番|赛程|比分|为什么|怎么弄|怎么做|教程|文档|报错|github|http://|https://|\b202[5-9]\b|"
    r"今天有什么|最近有什么|谁是|是什么梗|哪家|地址|电话)",
    re.IGNORECASE,
)

_THINKING_SUFFIX_RE = re.compile(r"-(minimal|low|medium|high|xhigh)$", re.IGNORECASE)

_LEVEL_ENUM_MAP: Dict[str, types.ThinkingLevel] = {
    "minimal": types.ThinkingLevel.MINIMAL,
    "low": types.ThinkingLevel.LOW,
    "medium": types.ThinkingLevel.MEDIUM,
    "high": types.ThinkingLevel.HIGH,
    "xhigh": types.ThinkingLevel.XHIGH,
}

_MEDIA_RES_MAP: Dict[str, types.MediaResolution] = {
    "low": types.MediaResolution.MEDIA_RESOLUTION_LOW,
    "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
    "high": types.MediaResolution.MEDIA_RESOLUTION_HIGH,
}

_HYDROGEN_ALLOWED_LEVELS = {"low", "medium", "high", "xhigh"}

_TRANSIENT_PROMPT_BLOCKS_RE = [
    re.compile(r"\[表情包能力[^\n]*\][\s\S]*?(?=\n\n|\Z)"),
    re.compile(r"\[可用表情包候选[^\n]*\][\s\S]*?(?=\n\n|\Z)"),
    re.compile(r"\[回复档位：[^\n]*\][\s\S]*?(?=\n\n|\Z)"),
    re.compile(r"\[状态：[^\n]*\][^\n]*"),
    re.compile(r"\[dsh-soul 相关回忆\][\s\S]*?(?=\n\n|\Z)"),
    re.compile(r"\[当前状态：[^\n]*\][^\n]*"),
]

_DIRECT_API_ADDENDUM = (
    "[通道提示] 本轮若有图片/视频已直接附带，直接看画面听原声；不执行本机 Shell 命令，绝不编造结果。"
)


class BudgetExceededError(RuntimeError):
    """本地日/月 API 费用达到硬熔断上限时抛出。"""

    def __init__(self, message: str, budget_status: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.budget_status = budget_status or {}


class MissingApiKeyError(RuntimeError):
    """未配置官方 Gemini API Key 时抛出（严禁静默回退 agy）。"""


def is_gemini_api_backend(cfg: Optional[Dict[str, Any]] = None) -> bool:
    c = cfg if isinstance(cfg, dict) else load_local_config()
    return str(c.get("backend") or "").strip().lower() in ("gemini_api", "gemini", "api")


def load_local_config() -> Dict[str, Any]:
    if not CONFIG_PATH.is_file():
        return {}
    try:
        with CONFIG_PATH.open("r", encoding="utf-8-sig") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_memory_home(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg if isinstance(cfg, dict) else {}
    mh = str(c.get("memory_home") or "").strip()
    return mh or DEFAULT_MEMORY_HOME


def get_api_key(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg if isinstance(cfg, dict) else {}
    for candidate in (
        c.get("gemini_api_key"),
        os.environ.get("GEMINI_API_KEY"),
        os.environ.get("GOOGLE_API_KEY"),
    ):
        s = str(candidate or "").strip()
        if s:
            return s
    return ""


def get_free_api_key(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg if isinstance(cfg, dict) else {}
    for candidate in (
        c.get("gemini_free_api_key"),
        os.environ.get("GEMINI_FREE_API_KEY"),
    ):
        s = str(candidate or "").strip()
        if s:
            return s
    return ""


def get_deepseek_api_key(cfg: Optional[Dict[str, Any]] = None) -> str:
    c = cfg if isinstance(cfg, dict) else {}
    for candidate in (
        c.get("deepseek_api_key"),
        os.environ.get("DEEPSEEK_API_KEY"),
    ):
        s = str(candidate or "").strip()
        if s:
            return s
    return ""


def use_deepseek_for_chat(cfg: Optional[Dict[str, Any]] = None) -> bool:
    c = cfg if isinstance(cfg, dict) else {}
    prov = str(c.get("chat_provider") or "gemini").strip().lower()
    return prov in ("deepseek", "ds", "deepseek_hybrid") and bool(get_deepseek_api_key(c))


def _encode_image_data_url(path: str) -> Optional[str]:
    try:
        size = os.path.getsize(path)
        if size <= 0 or size > 15 * 1024 * 1024:
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext in (".gif", ".bmp"):
            from PIL import Image

            with Image.open(path) as im:
                im = im.convert("RGBA")
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                raw = buf.getvalue()
                mime = "image/png"
        else:
            raw = Path(path).read_bytes()
            mime, _ = mimetypes.guess_type(path)
            if not mime or not mime.startswith("image/"):
                mime = "image/jpeg" if ext in (".jpg", ".jpeg") else ("image/webp" if ext == ".webp" else "image/png")
        b64 = base64.b64encode(raw).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception as exc:
        log.warning("DeepSeek 图片编码失败 (%s): %s", path, exc)
        return None


def _call_deepseek_http_sync(
    *,
    api_key: str,
    base_url: str,
    model: str,
    messages: List[Dict[str, Any]],
    enable_thinking: bool = True,
    expect_json: bool = False,
    max_tokens: int = 8192,
    temperature: Optional[float] = None,
    timeout_sec: float = 120.0,
) -> Dict[str, Any]:
    """直连 DeepSeek 官方 OpenAI 兼容接口（国内直连免代理，异常时自动回退系统代理）。"""
    endpoint = f"{str(base_url or 'https://api.deepseek.com').rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "XiaoXi-DeepSeek-Client/1.0",
    }
    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max(64, int(max_tokens or 8192)),
        "stream": False,
    }
    if enable_thinking and not expect_json:
        payload["thinking"] = {"type": "enabled"}
    else:
        payload["thinking"] = {"type": "disabled"}
        if temperature is not None:
            payload["temperature"] = float(temperature)
    if expect_json:
        payload["response_format"] = {"type": "json_object"}

    def _post(use_proxy: bool) -> httpx.Response:
        kw: Dict[str, Any] = {"timeout": float(timeout_sec or 120.0), "trust_env": False}
        if use_proxy:
            p = get_windows_proxy_url()
            if p:
                kw["proxy"] = p
        with httpx.Client(**kw) as cli:
            return cli.post(endpoint, headers=headers, json=payload)

    try:
        resp = _post(use_proxy=False)
    except Exception:
        resp = _post(use_proxy=True)

    # 若当前型号或参数不支持 thinking 字段，自动剥离 thinking 重试一次
    if resp.status_code == 400 and "thinking" in (resp.text or "").lower():
        payload.pop("thinking", None)
        try:
            resp = _post(use_proxy=False)
        except Exception:
            resp = _post(use_proxy=True)

    if resp.status_code >= 400:
        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {(resp.text or '')[:240]}")

    data = resp.json()
    choices = data.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
    reply = str(msg.get("content") or "").strip()
    thinking = str(msg.get("reasoning_content") or "").strip()

    raw_u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    hit_tok = int(raw_u.get("prompt_cache_hit_tokens") or 0)
    miss_tok = int(raw_u.get("prompt_cache_miss_tokens") or 0)
    prompt_tot = int(raw_u.get("prompt_tokens") or (hit_tok + miss_tok))
    if miss_tok == 0 and prompt_tot > hit_tok:
        miss_tok = max(0, prompt_tot - hit_tok)
    comp_tot = int(raw_u.get("completion_tokens") or 0)
    comp_det = raw_u.get("completion_tokens_details") if isinstance(raw_u.get("completion_tokens_details"), dict) else {}
    reason_tok = int(comp_det.get("reasoning_tokens") or 0)
    out_only = max(0, comp_tot - reason_tok)
    tot_tok = int(raw_u.get("total_tokens") or (prompt_tot + comp_tot))

    usage = {
        "inputTokens": miss_tok,
        "cachedReadTokens": hit_tok,
        "outputTokens": out_only,
        "thoughtTokens": reason_tok,
        "totalTokens": tot_tok,
        "promptTokens": prompt_tot,
    }
    return {"reply": reply, "thinking": thinking, "usage": usage}


def get_free_route_sources(cfg: Optional[Dict[str, Any]] = None) -> set[str]:
    c = cfg if isinstance(cfg, dict) else {}
    raw = c.get("free_route_sources")
    if isinstance(raw, list):
        allowed = {str(x).strip() for x in raw if str(x).strip()}
    else:
        allowed = set(DEFAULT_FREE_ROUTE_SOURCES)
    # 硬保护：私聊与记忆提炼默认不走免费池（除非用户显式允许）
    if not bool(c.get("allow_free_for_private", False)):
        allowed -= PAID_ONLY_PRIVACY_SOURCES
    return allowed


def _is_free_fallback_error(err_str: str) -> bool:
    low = str(err_str or "").lower()
    return any(
        k in low
        for k in (
            "429",
            "resource_exhausted",
            "quota",
            "rate limit",
            "503",
            "504",
            "gateway timeout",
            "deadline",
            "timeout",
            "timed out",
            "unavailable",
            "high demand",
            "overloaded",
            "404",
            "not_found",
        )
    )


def _mark_free_cooldown(model: str, err_str: str) -> None:
    low = str(err_str or "").lower()
    if "404" in low or "not_found" in low:
        sec = 1800.0
    elif any(k in low for k in ("503", "504", "unavailable", "overloaded", "high demand", "gateway timeout", "quota", "per day", "rpd")):
        sec = 600.0
    else:
        sec = 120.0
    with _FREE_COOL_LOCK:
        _FREE_COOLDOWN_UNTIL[str(model or "").lower()] = time.time() + sec


def _free_in_cooldown(model: str) -> bool:
    with _FREE_COOL_LOCK:
        return time.time() < float(_FREE_COOLDOWN_UNTIL.get(str(model or "").lower(), 0.0))


def _build_attempt_plan(
    cfg: Dict[str, Any],
    *,
    source: str,
    requested_model: str,
    requested_level: str,
    is_gate: bool,
    has_video: bool = False,
    has_images: bool = False,
) -> List[Tuple[str, str, str, str, str]]:
    """构造按优先级排序的调用计划：[(tier, api_key, model, thinking_level, backend_tag), ...]。
    tier 取值：'free'（免费 Gemini）、'deepseek'（DeepSeek 官方 V4）、'paid'（付费 Gemini 赠金）。
    """
    paid_key = get_api_key(cfg)
    free_key = get_free_api_key(cfg)
    ds_key = get_deepseek_api_key(cfg)
    ds_enabled = use_deepseek_for_chat(cfg)
    free_sources = get_free_route_sources(cfg)
    # 含 .mp4 原视频流的场景强制走 Gemini 多模态（优先免费 Gemini）
    want_free = bool(free_key) and (has_video or (source in free_sources))

    plan: List[Tuple[str, str, str, str, str]] = []
    req_low = str(requested_model or "").strip().lower()

    # 显式指定 DeepSeek 模型（如手机视觉操控 `deepseek-flash`）：不受全局 DS 聊天开关限制，异常自动回退 Gemini
    if req_low.startswith("deepseek") and ds_key and not has_video:
        ds_vis_mdl = str(cfg.get("deepseek_vision_model") or "deepseek-flash").strip()
        ds_mdl = ds_vis_mdl if (has_images and "pro" in req_low) else str(requested_model).strip()
        ds_lvl = "enabled" if str(requested_level or "").lower() in ("enabled", "medium", "high", "xhigh") else "disabled"
        ds_tag = "deepseek_api:phone" if source == "phone_agent" else "deepseek_api"
        plan.append(("deepseek", ds_key, ds_mdl, ds_lvl, ds_tag))
        if paid_key:
            fb_mdl = str(cfg.get("gate_model") or "gemini-3.8-flash").strip()
            p_mdl, p_lvl = normalize_model_and_thinking(fb_mdl, "low", default_model="gemini-3.8-flash", default_level="low")
            plan.append(("paid", paid_key, p_mdl, p_lvl, "gemini_api:fallback"))
        return plan

    # 显式指定走免费 Gemini 层（如手机操控选择 `gemini-free`）
    if req_low == "gemini-free" and free_key:
        want_free = True
        requested_model = str(cfg.get("free_heavy_model") or "gemini-3.8-flash").strip()

    if want_free:
        free_gate_mdl = str(cfg.get("free_gate_model") or "gemini-3.5-flash-lite").strip()
        free_heavy_mdl = str(cfg.get("free_heavy_model") or "gemini-3.8-flash").strip()
        f_mdl_raw = free_gate_mdl if is_gate else free_heavy_mdl
        f_lvl_raw = str(cfg.get("gate_thinking_level") or "minimal") if is_gate else "low"
        f_mdl, f_lvl = normalize_model_and_thinking(
            f_mdl_raw,
            f_lvl_raw,
            default_model=free_gate_mdl,
            default_level=f_lvl_raw,
        )
        f_tag = "gemini_api:free_lite" if is_gate else "gemini_api:free"
        if not _free_in_cooldown(f_mdl):
            plan.append(("free", free_key, f_mdl, f_lvl, f_tag))
        # 若重任务免费模型（如 3.8-flash）暂遇高峰/限流/冷却，一律优先降级到轻量免费模型（3.5-flash-lite，$0）
        fg_mdl, fg_lvl = normalize_model_and_thinking(
            free_gate_mdl,
            "low",
            default_model=free_gate_mdl,
            default_level="low",
        )
        if not is_gate and f_mdl != fg_mdl and not _free_in_cooldown(fg_mdl):
            plan.append(("free", free_key, fg_mdl, fg_lvl, "gemini_api:free_lite"))

    # 方案 A（DS 混搭模式）：非视频对话与记忆提炼走 DeepSeek 官方 API，彻底省下 Gemini 付费赠金
    if ds_enabled and ds_key and not has_video:
        ds_base_mdl = str(cfg.get("deepseek_model") or "deepseek-flash").strip()
        ds_vis_mdl = str(cfg.get("deepseek_vision_model") or "deepseek-flash").strip()
        if is_gate:
            ds_mdl = ds_vis_mdl or "deepseek-flash"
            ds_lvl = "disabled"
            ds_tag = "deepseek_api:lite"
        else:
            # deepseek-v4-pro 不支持图片，带图轮次自动无缝切到 deepseek-flash (Vision)
            ds_mdl = ds_vis_mdl if (has_images and "pro" in ds_base_mdl.lower()) else ds_base_mdl
            ds_lvl = "enabled" if bool(cfg.get("deepseek_thinking_enabled", True)) else "disabled"
            ds_tag = "deepseek_api:group" if source == "qq_group" else "deepseek_api"
        plan.append(("deepseek", ds_key, ds_mdl, ds_lvl, ds_tag))

    # 付费 Gemini 通道：在纯 Gemini 模式为主通道；后台非私聊重任务（看片/独处/GitHub）回退走 3.8-flash 避免误烧 4-hydrogen
    if paid_key and (not ds_enabled or has_video or source in free_sources):
        is_bg_heavy = source in ("bili_watch", "github_read", "activity", "doodle_easel")
        if is_gate:
            p_def_mdl = str(cfg.get("gate_model") or "gemini-3.8-flash")
            p_def_lvl = str(cfg.get("gate_thinking_level") or "low")
            eff_req_mdl = requested_model or p_def_mdl
        elif is_bg_heavy:
            p_def_mdl = str(cfg.get("free_heavy_model") or cfg.get("gate_model") or "gemini-3.8-flash")
            p_def_lvl = "low"
            eff_req_mdl = p_def_mdl
        else:
            p_def_mdl = str(cfg.get("model") or "gemini-4-hydrogen")
            p_def_lvl = str(cfg.get("thinking_level") or "medium")
            eff_req_mdl = requested_model or p_def_mdl
        p_mdl, p_lvl = normalize_model_and_thinking(
            eff_req_mdl,
            requested_level if not is_bg_heavy else "low",
            default_model=p_def_mdl,
            default_level=p_def_lvl,
        )
        p_tag = "gemini_api:lite" if (is_gate or is_bg_heavy) else ("gemini_api:group" if source == "qq_group" else "gemini_api")
        plan.append(("paid", paid_key, p_mdl, p_lvl, p_tag))

    return plan


def mask_api_key(key: str) -> str:
    s = str(key or "").strip()
    if not s:
        return ""
    if len(s) <= 10:
        return "*" * len(s)
    return f"{s[:6]}...{s[-4:]}"


def get_windows_proxy_url() -> str:
    """实时读取 Windows 系统代理（Clash 开/关热生效），未开启则回退环境 HTTPS_PROXY。"""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled or 0) == 1 and str(server or "").strip():
                raw = str(server).strip()
                # 处理类似 "http=127.0.0.1:7890;https=127.0.0.1:7890" 的分协议写法
                if "=" in raw and ";" in raw:
                    kv = {}
                    for seg in raw.split(";"):
                        if "=" in seg:
                            k, v = seg.split("=", 1)
                            kv[k.strip().lower()] = v.strip()
                    raw = kv.get("https") or kv.get("http") or next(iter(kv.values()), "")
                elif "=" in raw:
                    raw = raw.split("=", 1)[1].strip()
                if raw:
                    if "://" not in raw:
                        raw = f"http://{raw}"
                    return raw
        except Exception:
            pass
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = str(os.environ.get(k) or "").strip()
        if v:
            return v
    return ""


def normalize_model_and_thinking(
    raw_model: str,
    explicit_level: str = "",
    *,
    default_model: str = "gemini-4-hydrogen",
    default_level: str = "medium",
) -> Tuple[str, str]:
    """规范化模型 ID 与思考档位，自动剥离旧 agy 风格后缀（如 -medium / -low）。"""
    m = str(raw_model or "").strip() or default_model
    if m.lower().startswith("models/"):
        m = m[7:]
    inferred_level = ""
    suf = _THINKING_SUFFIX_RE.search(m)
    if suf:
        inferred_level = suf.group(1).lower()
        m = m[: suf.start()]
    lvl = str(explicit_level or inferred_level or default_level or "medium").strip().lower()
    if lvl not in _LEVEL_ENUM_MAP:
        lvl = default_level if default_level in _LEVEL_ENUM_MAP else "medium"
    # gemini-4-hydrogen 最低思考档为 low，不支持 minimal
    if "gemini-4-hydrogen" in m.lower() and lvl not in _HYDROGEN_ALLOWED_LEVELS:
        lvl = "low"
    return m, lvl


def _get_genai_client(api_key: str, timeout_sec: float = 120.0, *, no_retry: bool = False) -> genai.Client:
    proxy_url = get_windows_proxy_url()
    timeout_ms = max(8_000, int(round(float(timeout_sec or 120.0) * 1000)))
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    cache_key = (key_hash, proxy_url, timeout_ms, bool(no_retry))
    with _CLIENT_LOCK:
        cached = _CLIENT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        http_kwargs: Dict[str, Any] = {"timeout": timeout_ms}
        if proxy_url:
            http_kwargs["client_args"] = {"proxy": proxy_url}
        if no_retry:
            http_kwargs["retry_options"] = types.HttpRetryOptions(attempts=1)
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(**http_kwargs),
        )
        # 防止代理反复切换导致缓存膨胀
        if len(_CLIENT_CACHE) > 12:
            _CLIENT_CACHE.clear()
        _CLIENT_CACHE[cache_key] = client
        return client


def check_budget_or_raise(cfg: Dict[str, Any]) -> Dict[str, Any]:
    mh = resolve_memory_home(cfg)
    d_lim = float(cfg.get("api_daily_budget_usd", 2.0) or 0.0)
    m_lim = float(cfg.get("api_monthly_budget_usd", 35.0) or 0.0)
    st = get_api_spend_status(mh, daily_limit_usd=d_lim, monthly_limit_usd=m_lim)
    if st.get("blocked"):
        raise BudgetExceededError(str(st.get("blockReason") or "API 预算已达硬上限"), st)
    return st


def _safe_media_roots(memory_home: str = "") -> List[Path]:
    mh = Path(memory_home or DEFAULT_MEMORY_HOME)
    ws = Path(_default_workspace_dir())
    cands = [
        HERE / "tmp_imgs",
        HERE / "tmp_bili",
        ws / "tmp_imgs",
        ws / "tmp_bili",
        mh / "tmp_imgs",
        mh / "tmp_bili",
        mh / "phone_snaps",
        mh / "image_studio",
        mh / "gallery",
        mh / "paintings",
        mh / "qzone_media",
        mh / "memes_pack",
        mh / "game_highlights_img",
    ]
    roots: List[Path] = []
    seen_r: set[str] = set()
    for r in cands:
        try:
            rr = r.resolve()
            k = os.path.normcase(str(rr))
            if k not in seen_r:
                seen_r.add(k)
                roots.append(rr)
        except Exception:
            continue
    return roots


def _is_safe_media_file(path_str: str, allowed_roots: Sequence[Path]) -> Optional[Path]:
    try:
        rp = Path(path_str).resolve()
    except Exception:
        return None
    if not rp.is_file():
        return None
    for root in allowed_roots:
        try:
            if rp.is_relative_to(root):
                return rp
        except Exception:
            continue
    return None


def extract_media_paths_from_prompt(
    prompt: str,
    extra_paths: Optional[Sequence[str]] = None,
    memory_home: str = "",
) -> Tuple[List[str], List[str]]:
    """从 prompt 与显式附件列表中安全提取暂存图片与 B 站视频路径（严格限定在安全媒体白名单目录内）。"""
    imgs: List[str] = []
    vids: List[str] = []
    seen: set[str] = set()
    allowed_roots = _safe_media_roots(memory_home)

    def _add(raw_p: str) -> None:
        s = str(raw_p or "").strip().strip('"').strip("'").rstrip(".,;。，；）)")
        if not s:
            return
        safe_p = _is_safe_media_file(s, allowed_roots)
        if safe_p is None:
            return
        norm = os.path.normcase(str(safe_p))
        if norm in seen:
            return
        ext = safe_p.suffix.lower()
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            seen.add(norm)
            imgs.append(str(safe_p))
        elif ext in (".mp4", ".mov", ".webm"):
            seen.add(norm)
            vids.append(str(safe_p))

    for p in (extra_paths or []):
        _add(p)

    text = str(prompt or "")
    for pat in _STAGED_IMG_PATTERNS:
        for m in pat.finditer(text):
            _add(m.group(1))
    for pat in _STAGED_VIDEO_PATTERNS:
        for m in pat.finditer(text):
            _add(m.group(1))

    return imgs[:6], vids[:1]


def _load_image_part(path: str) -> Optional[types.Part]:
    try:
        size = os.path.getsize(path)
        if size <= 0 or size > 15 * 1024 * 1024:
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext in (".gif", ".bmp"):
            from PIL import Image

            with Image.open(path) as im:
                im = im.convert("RGBA")
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                return types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")
        raw = Path(path).read_bytes()
        mime, _ = mimetypes.guess_type(path)
        if not mime or not mime.startswith("image/"):
            mime = "image/jpeg" if ext in (".jpg", ".jpeg") else ("image/webp" if ext == ".webp" else "image/png")
        return types.Part.from_bytes(data=raw, mime_type=mime)
    except Exception as exc:
        log.warning("加载图片附件失败 (%s): %s", path, exc)
        return None


def _prepare_video_part(
    client: genai.Client,
    path: str,
) -> Tuple[Optional[Any], Optional[str]]:
    """加载 MP4 视频附件：≤18MB 走内联字节，>18MB 走 File API 上传并返回需清理的 file.name。"""
    try:
        size = os.path.getsize(path)
        if size <= 0 or size > 150 * 1024 * 1024:
            return None, None
        if size <= 18 * 1024 * 1024:
            raw = Path(path).read_bytes()
            return types.Part.from_bytes(data=raw, mime_type="video/mp4"), None
        uploaded = client.files.upload(file=path, config={"mime_type": "video/mp4"})
        fname = str(getattr(uploaded, "name", "") or "")
        if not fname:
            return uploaded, None
        t0 = time.monotonic()
        cur = uploaded
        while time.monotonic() - t0 < 55.0:
            state = str(getattr(cur, "state", "") or "").upper()
            if "ACTIVE" in state or state == "":
                return cur, fname
            if "FAILED" in state:
                try:
                    client.files.delete(name=fname)
                except Exception:
                    pass
                return None, None
            time.sleep(1.5)
            cur = client.files.get(name=fname)
        return cur, fname
    except Exception as exc:
        log.warning("加载视频附件失败 (%s): %s", path, exc)
        return None, None


def _should_enable_search(cfg: Dict[str, Any], text: str, *, allow_search: bool, expect_json: bool) -> bool:
    if not allow_search or expect_json:
        return False
    mode = str(cfg.get("api_google_search_mode") or "smart").strip().lower()
    if mode in ("off", "false", "0", "none"):
        return False
    if mode in ("always", "on", "true", "1"):
        return True
    s = str(text or "").strip()
    if not s:
        return False
    return bool(_SEARCH_TRIGGER_RE.search(s))


def _extract_response_parts(resp: Any) -> Tuple[str, str, bool]:
    """从 GenerateContentResponse 中干净拆出 (最终文本, 思考过程, 是否命中搜索)。"""
    text_chunks: List[str] = []
    thought_chunks: List[str] = []
    grounded = False
    try:
        cands = getattr(resp, "candidates", None) or []
        if cands:
            c0 = cands[0]
            gm = getattr(c0, "grounding_metadata", None)
            if gm is not None:
                queries = getattr(gm, "web_search_queries", None) or []
                chunks = getattr(gm, "grounding_chunks", None) or []
                if queries or chunks:
                    grounded = True
            content = getattr(c0, "content", None)
            parts = getattr(content, "parts", None) or []
            for p in parts:
                ptxt = getattr(p, "text", None)
                if not ptxt:
                    continue
                if bool(getattr(p, "thought", False)):
                    thought_chunks.append(str(ptxt))
                else:
                    text_chunks.append(str(ptxt))
    except Exception:
        pass
    reply = "".join(text_chunks).strip()
    if not reply:
        try:
            reply = str(getattr(resp, "text", "") or "").strip()
        except Exception:
            reply = ""
    thinking = "\n".join(t.strip() for t in thought_chunks if t.strip()).strip()
    return reply, thinking, grounded


def _extract_usage_dict(resp: Any) -> Dict[str, int]:
    um = getattr(resp, "usage_metadata", None)
    if um is None:
        return {}
    prompt_total = int(getattr(um, "prompt_token_count", 0) or 0)
    cached = int(getattr(um, "cached_content_token_count", 0) or 0)
    uncached_in = max(0, prompt_total - cached)
    out_tok = int(getattr(um, "candidates_token_count", 0) or 0)
    thought_tok = int(getattr(um, "thoughts_token_count", 0) or 0)
    total_tok = int(getattr(um, "total_token_count", 0) or 0)
    if total_tok <= 0:
        total_tok = prompt_total + out_tok + thought_tok
    return {
        "inputTokens": uncached_in,
        "cachedReadTokens": cached,
        "outputTokens": out_tok,
        "thoughtTokens": thought_tok,
        "totalTokens": total_tok,
        "promptTokens": prompt_total,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.03 * (attempt + 1))
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def _append_thinking_log(
    memory_home: str,
    *,
    session_id: str,
    model: str,
    user_preview: str,
    thinking: str,
    reply: str,
    elapsed_sec: float,
    usage: Dict[str, int],
    cost_usd: float,
    tools: Optional[List[str]] = None,
) -> None:
    """写入统一思考流日志（兼容观察舱「内心思考流」面板，零盘扫延迟）。"""
    try:
        log_path = Path(memory_home or DEFAULT_MEMORY_HOME) / "acp_thinking.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "time": datetime.datetime.now().strftime("%m-%d %H:%M:%S"),
            "lane": f"gemini_api:{model}",
            "session_id": session_id,
            "user": str(user_preview or "")[:240],
            "thinking": str(thinking or "")[:4000],
            "text": str(reply or "")[:1200],
            "tools": list(tools or []),
            "blocked": [],
            "elapsed_sec": round(float(elapsed_sec or 0.0), 2),
            "usage": usage,
            "cost_usd": round(float(cost_usd or 0.0), 5),
        }
        line = json.dumps(rec, ensure_ascii=False)
        with _THINK_LOG_LOCK:
            lines: List[str] = []
            if log_path.is_file():
                try:
                    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-199:]
                except Exception:
                    lines = []
            lines.append(line)
            _atomic_write_text(log_path, "\n".join(lines) + "\n")
    except Exception:
        pass


def load_persona_system_prompt(cfg: Dict[str, Any]) -> str:
    """读取精简单一主信源（优先 XIAOXI_SOUL.md，去重不叠床架屋），构造高命中缓存前缀。"""
    sp_file = str(cfg.get("system_prompt_file") or "").strip()
    soul_doc = ""
    if sp_file and os.path.isfile(sp_file):
        try:
            soul_doc = Path(sp_file).read_text(encoding="utf-8", errors="replace").strip()[:6000]
        except Exception:
            soul_doc = ""
    if soul_doc:
        return f"{soul_doc}\n\n{_DIRECT_API_ADDENDUM.strip()}"
    base = str(cfg.get("system_prompt") or "").strip()
    if base:
        return f"{base}\n\n{_DIRECT_API_ADDENDUM.strip()}"
    return _DIRECT_API_ADDENDUM.strip()


def compact_user_turn_for_history(prompt: str, media_names: Sequence[str] = ()) -> str:
    """将当前轮发送给模型的富 prompt 瘦身为干净历史轮文本（剥离大块一次性表情包候选表与档位壳）。"""
    s = str(prompt or "").strip()
    for pat in _TRANSIENT_PROMPT_BLOCKS_RE:
        s = pat.sub("", s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    if media_names:
        tag = "、".join(os.path.basename(m) for m in media_names)
        if tag not in s:
            s = f"{s}\n[该轮曾附带媒体：{tag}]".strip()
    if len(s) > 1600:
        s = s[:1400] + "\n…（前文已精简）"
    return s or "(空消息)"


class GeminiSessionStore:
    """线程安全的多轮会话历史存储（持久化在 ~/.xiaoxi-memory/gemini_sessions.json）。"""

    def __init__(self, memory_home: str = DEFAULT_MEMORY_HOME):
        self.memory_home = memory_home or DEFAULT_MEMORY_HOME
        self.path = Path(self.memory_home) / "gemini_sessions.json"

    def _load_all(self) -> Dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_all(self, data: Dict[str, Any]) -> None:
        _atomic_write_text(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    def get_session(self, user_key: str) -> Dict[str, Any]:
        with _SESS_LOCK:
            all_s = self._load_all()
            s = all_s.get(user_key)
            if isinstance(s, dict) and s.get("session_id"):
                return dict(s)
            return {}

    def list_session_ids(self) -> Dict[str, str]:
        with _SESS_LOCK:
            all_s = self._load_all()
            return {
                k: str(v.get("session_id") or "")
                for k, v in all_s.items()
                if isinstance(v, dict) and v.get("session_id")
            }

    def reset_session(self, user_key: str) -> None:
        with _SESS_LOCK:
            all_s = self._load_all()
            if user_key in all_s:
                del all_s[user_key]
                self._save_all(all_s)

    def append_turn(
        self,
        user_key: str,
        *,
        session_id: str,
        user_text: str,
        model_text: str,
        soul_card: str = "",
        max_history_turns: int = 24,
        max_context_tokens: int = 45000,
    ) -> Tuple[str, int]:
        with _SESS_LOCK:
            all_s = self._load_all()
            rec = all_s.get(user_key)
            now = time.time()
            if not isinstance(rec, dict) or rec.get("session_id") != session_id:
                rec = {
                    "session_id": session_id,
                    "created_at": now,
                    "updated_at": now,
                    "soul_card": soul_card or "",
                    "turns": [],
                }
            if soul_card and not rec.get("soul_card"):
                rec["soul_card"] = soul_card
            turns = list(rec.get("turns") or [])
            turns.append({"role": "user", "text": user_text, "ts": now})
            turns.append({"role": "model", "text": model_text, "ts": now})

            # 1) 按轮数裁剪（成对删除，保证始终以 user 开头）
            max_msgs = max(4, int(max_history_turns or 24) * 2)
            if len(turns) > max_msgs:
                turns = turns[-max_msgs:]
            while turns and turns[0].get("role") != "user":
                turns.pop(0)

            # 2) 按估算 Token 上限裁剪（预留 35% 给系统指令、当前消息与输出）
            budget_tok = max(8000, int((max_context_tokens or 45000) * 0.65))
            while len(turns) > 4:
                est = sum(estimate_tokens(str(t.get("text") or "")) for t in turns)
                if est <= budget_tok:
                    break
                turns = turns[2:]
            while turns and turns[0].get("role") != "user":
                turns.pop(0)

            rec["turns"] = turns
            rec["updated_at"] = now
            all_s[user_key] = rec
            self._save_all(all_s)
            return session_id, len(turns) // 2


def call_gemini_oneshot_sync(
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    model: str = "",
    thinking_level: str = "",
    system_instruction: str = "",
    expect_json: bool = False,
    enable_search: bool = False,
    include_thoughts: bool = False,
    extra_media_paths: Optional[Sequence[str]] = None,
    extra_video_urls: Optional[Sequence[str]] = None,
    media_resolution: str = "",
    source: str = "other",
    note: str = "",
    timeout_sec: float = 90.0,
    max_output_tokens: int = 2048,
    temperature: Optional[float] = None,
    record_telemetry: bool = True,
) -> Dict[str, Any]:
    """单轮官方 Gemini API 调用（支持免费/付费双 Key 自动分流、视频低分辨率模式、YouTube URL 直读与 429/503 平滑回退）。"""
    c = cfg if isinstance(cfg, dict) else load_local_config()
    mh = resolve_memory_home(c)
    t0 = time.monotonic()

    is_gate = source.startswith("gate_") or source in ("memory_distill", "sleep_memory")
    default_mdl = str(c.get("gate_model") or "gemini-3.5-flash-lite") if is_gate else str(c.get("model") or "gemini-4-hydrogen")
    default_lvl = str(c.get("gate_thinking_level") or "minimal") if is_gate else str(c.get("thinking_level") or "medium")
    fallback_norm_mdl, _ = normalize_model_and_thinking(
        model or default_mdl,
        thinking_level,
        default_model=default_mdl,
        default_level=default_lvl,
    )
    default_tag = "gemini_api:lite" if is_gate else "gemini_api"

    img_paths, vid_paths = extract_media_paths_from_prompt(prompt, extra_paths=extra_media_paths, memory_home=mh)
    vid_urls = [str(u).strip() for u in (extra_video_urls or ()) if str(u).strip().startswith(("http://", "https://"))]
    plan = _build_attempt_plan(
        c,
        source=source,
        requested_model=model,
        requested_level=thinking_level,
        is_gate=is_gate,
        has_video=bool(vid_paths or vid_urls),
        has_images=bool(img_paths),
    )
    if not plan:
        return {
            "ok": False,
            "text": "",
            "thinking": "",
            "model": fallback_norm_mdl,
            "backend": default_tag,
            "latency_ms": 0.0,
            "usage": {},
            "cost_usd": 0.0,
            "grounded": False,
            "error": "未配置可用 API Key（请在本机 config.json 填入 deepseek_api_key 或 gemini_api_key）",
            "budget_blocked": False,
        }

    last_err = ""
    last_model = fallback_norm_mdl
    last_level = default_lvl
    last_tag = default_tag
    budget_err: Optional[BudgetExceededError] = None

    for idx, (tier, api_key, norm_model, norm_level, backend_tag) in enumerate(plan):
        last_model, last_level, last_tag = norm_model, norm_level, backend_tag
        if tier in ("paid", "deepseek"):
            try:
                check_budget_or_raise(c)
            except BudgetExceededError as be:
                budget_err = be
                last_err = str(be)
                continue

        if tier == "deepseek":
            try:
                eff_prompt = str(prompt or "")
                ds_msgs: List[Dict[str, Any]] = []
                if system_instruction:
                    ds_msgs.append({"role": "system", "content": system_instruction})
                if img_paths:
                    content_blocks: List[Dict[str, Any]] = []
                    for ip in img_paths:
                        durl = _encode_image_data_url(ip)
                        if durl:
                            content_blocks.append({"type": "image_url", "image_url": {"url": durl}})
                    if content_blocks:
                        eff_prompt += "\n\n[系统提示：上述图片已原生附带在本轮消息中，请直接看图，无需调用外部 read_file 工具]"
                        content_blocks.append({"type": "text", "text": eff_prompt})
                        ds_msgs.append({"role": "user", "content": content_blocks})
                    else:
                        ds_msgs.append({"role": "user", "content": eff_prompt})
                else:
                    ds_msgs.append({"role": "user", "content": eff_prompt})

                ds_out = _call_deepseek_http_sync(
                    api_key=api_key,
                    base_url=str(c.get("deepseek_base_url") or "https://api.deepseek.com"),
                    model=norm_model,
                    messages=ds_msgs,
                    enable_thinking=(norm_level == "enabled" and bool(include_thoughts)),
                    expect_json=expect_json,
                    max_tokens=max(64, int(max_output_tokens or 2048)),
                    temperature=temperature,
                    timeout_sec=timeout_sec,
                )
                lat_ms = (time.monotonic() - t0) * 1000.0
                reply = ds_out["reply"]
                thinking = ds_out["thinking"]
                usage = ds_out["usage"]
                cost_usd = estimate_call_cost_usd(
                    norm_model,
                    usage.get("inputTokens", 0),
                    usage.get("cachedReadTokens", 0),
                    usage.get("outputTokens", 0),
                    usage.get("thoughtTokens", 0),
                    backend=backend_tag,
                )
                if record_telemetry:
                    is_sil = (reply.upper() in ("NO", "SKIP", "SILENT", "[SILENT]"))
                    record_usage(
                        memory_home=mh,
                        source=source,
                        backend=backend_tag,
                        model=norm_model,
                        ok=bool(reply),
                        is_silent=is_sil,
                        latency_ms=lat_ms,
                        usage=usage,
                        prompt_text=eff_prompt,
                        reply_text=reply,
                        note=note or eff_prompt[:40],
                    )
                if not reply and idx < len(plan) - 1:
                    last_err = "empty response"
                    log.warning("🐋 DeepSeek [%s] 返回空回复，继续回退下一候选通道...", norm_model)
                    continue
                return {
                    "ok": bool(reply),
                    "text": reply,
                    "thinking": thinking,
                    "model": norm_model,
                    "thinking_level": norm_level,
                    "backend": backend_tag,
                    "latency_ms": round(lat_ms, 1),
                    "usage": usage,
                    "cost_usd": cost_usd,
                    "grounded": False,
                    "error": "" if reply else "empty response",
                    "budget_blocked": False,
                }
            except Exception as exc:
                last_err = str(exc)[:240]
                if idx < len(plan) - 1:
                    continue
                break

        eff_timeout = (min(float(timeout_sec or 60.0), 95.0 if (vid_paths or vid_urls) else (12.0 if is_gate else 18.0))) if tier == "free" else timeout_sec
        client = _get_genai_client(api_key, timeout_sec=eff_timeout, no_retry=(tier == "free"))
        user_parts: List[Any] = []
        uploaded_file_names: List[str] = []
        try:
            for ip in img_paths:
                pt = _load_image_part(ip)
                if pt is not None:
                    user_parts.append(pt)
            for vp in vid_paths:
                vpart, fname = _prepare_video_part(client, vp)
                if fname:
                    uploaded_file_names.append(fname)
                if vpart is not None:
                    user_parts.append(vpart)
            for vu in vid_urls:
                try:
                    user_parts.append(types.Part.from_uri(file_uri=vu, mime_type="video/mp4"))
                except Exception as exc:
                    log.warning("挂载视频 URI 失败 (%s): %s", vu, exc)

            eff_prompt = str(prompt or "")
            if user_parts:
                eff_prompt = (
                    eff_prompt
                    + "\n\n[系统提示：上述图片/视频已原生附带在本轮消息中，请直接看画面与听原声，无需调用外部 read_file 工具]"
                )
            user_parts.append(eff_prompt)

            use_search = _should_enable_search(c, eff_prompt, allow_search=enable_search, expect_json=expect_json)

            cfg_kwargs: Dict[str, Any] = {
                "max_output_tokens": max(64, int(max_output_tokens or 2048)),
                "thinking_config": types.ThinkingConfig(
                    thinking_level=_LEVEL_ENUM_MAP[norm_level],
                    include_thoughts=bool(include_thoughts),
                ),
            }
            mr_key = str(media_resolution or "").strip().lower()
            if mr_key in _MEDIA_RES_MAP:
                cfg_kwargs["media_resolution"] = _MEDIA_RES_MAP[mr_key]
            if system_instruction:
                cfg_kwargs["system_instruction"] = system_instruction
            if temperature is not None:
                cfg_kwargs["temperature"] = float(temperature)
            if expect_json:
                cfg_kwargs["response_mime_type"] = "application/json"
            if use_search:
                cfg_kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]

            gen_cfg = types.GenerateContentConfig(**cfg_kwargs)
            try:
                resp = client.models.generate_content(
                    model=norm_model,
                    contents=user_parts,
                    config=gen_cfg,
                )
            except Exception as exc:
                if use_search and ("tool" in str(exc).lower() or "search" in str(exc).lower() or "grounding" in str(exc).lower()):
                    log.warning("Google Search 挂载降级重试 (%s): %s", norm_model, exc)
                    cfg_kwargs.pop("tools", None)
                    resp = client.models.generate_content(
                        model=norm_model,
                        contents=user_parts,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                else:
                    raise

            lat_ms = (time.monotonic() - t0) * 1000.0
            reply, thinking, grounded = _extract_response_parts(resp)
            usage = _extract_usage_dict(resp)
            cost_usd = estimate_call_cost_usd(
                norm_model,
                usage.get("inputTokens", 0),
                usage.get("cachedReadTokens", 0),
                usage.get("outputTokens", 0),
                usage.get("thoughtTokens", 0),
                backend=backend_tag,
            )

            if record_telemetry:
                is_sil = (reply.upper() in ("NO", "SKIP", "SILENT", "[SILENT]"))
                record_usage(
                    memory_home=mh,
                    source=source,
                    backend=backend_tag,
                    model=norm_model,
                    ok=bool(reply),
                    is_silent=is_sil,
                    latency_ms=lat_ms,
                    usage=usage,
                    prompt_text=eff_prompt,
                    reply_text=reply,
                    note=note or eff_prompt[:40],
                )

            if not reply and idx < len(plan) - 1:
                last_err = "empty response"
                log.warning("Gemini [%s] 返回空回复，继续回退下一候选通道...", norm_model)
                continue

            return {
                "ok": bool(reply),
                "text": reply,
                "thinking": thinking,
                "model": norm_model,
                "thinking_level": norm_level,
                "backend": backend_tag,
                "latency_ms": round(lat_ms, 1),
                "usage": usage,
                "cost_usd": cost_usd,
                "grounded": grounded,
                "error": "" if reply else "empty response",
                "budget_blocked": False,
            }
        except Exception as exc:
            err_s = str(exc)[:240]
            last_err = err_s
            if tier == "free" and _is_free_fallback_error(err_s):
                _mark_free_cooldown(norm_model, err_s)
                if idx < len(plan) - 1:
                    log.info("🆓 免费层 [%s] 暂忙/限流 (%s)，自动回退下一候选通道...", norm_model, err_s[:80])
                    continue
            elif idx < len(plan) - 1:
                continue
        finally:
            for fn in uploaded_file_names:
                try:
                    client.files.delete(name=fn)
                except Exception:
                    pass

    lat_ms = (time.monotonic() - t0) * 1000.0
    if budget_err is not None:
        return {
            "ok": False,
            "text": "",
            "thinking": "",
            "model": last_model,
            "thinking_level": last_level,
            "backend": last_tag,
            "latency_ms": round(lat_ms, 1),
            "usage": {},
            "cost_usd": 0.0,
            "grounded": False,
            "error": str(budget_err),
            "budget_blocked": True,
            "budget_status": budget_err.budget_status,
        }
    if record_telemetry:
        record_usage(
            memory_home=mh,
            source=source,
            backend=last_tag,
            model=last_model,
            ok=False,
            latency_ms=lat_ms,
            prompt_text=str(prompt or ""),
            reply_text="",
            note=f"err:{last_err[:80]}",
        )
    return {
        "ok": False,
        "text": "",
        "thinking": "",
        "model": last_model,
        "thinking_level": last_level,
        "backend": last_tag,
        "latency_ms": round(lat_ms, 1),
        "usage": {},
        "cost_usd": 0.0,
        "grounded": False,
        "error": last_err,
        "budget_blocked": False,
    }


def generate_json_sync(
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    model: str = "",
    thinking_level: str = "",
    source: str = "memory_distill",
    timeout_sec: float = 35.0,
) -> Dict[str, Any]:
    """轻量 JSON 生成封装（替代 memory_v2 中的 _run_agy_light_json，零 agy 调用）。"""
    res = call_gemini_oneshot_sync(
        prompt,
        cfg,
        model=model,
        thinking_level=thinking_level,
        expect_json=True,
        enable_search=False,
        include_thoughts=False,
        source=source,
        timeout_sec=timeout_sec,
        max_output_tokens=2048,
        temperature=0.25,
    )
    raw = str(res.get("text") or "").strip()
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


async def call_gemini_gate_async(
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    model: str = "",
    thinking_level: str = "",
    source: str = "gate_subconscious",
    expect_json: bool = False,
    timeout_sec: float = 22.0,
) -> Dict[str, Any]:
    """异步小脑门控入口（优先走免费 Key + gemini-3.5-flash-lite，429/503 自动回退付费 Key）。"""
    c = cfg if isinstance(cfg, dict) else load_local_config()
    eff_model = model or str(c.get("gate_model") or "gemini-3.5-flash-lite")
    eff_level = thinking_level or str(c.get("gate_thinking_level") or "minimal")
    return await asyncio.to_thread(
        call_gemini_oneshot_sync,
        prompt,
        c,
        model=eff_model,
        thinking_level=eff_level,
        expect_json=expect_json,
        enable_search=False,
        include_thoughts=False,
        source=source or "gate_subconscious",
        timeout_sec=timeout_sec,
        max_output_tokens=2048 if expect_json else 512,
        temperature=0.35 if expect_json else 0.1,
        record_telemetry=False,
    )


def run_gemini_session_turn_sync(
    *,
    user_key: str,
    prompt: str,
    cfg: Dict[str, Any],
    soul_card: str = "",
    soul_recall: str = "",
    rolling_handoff: str = "",
    extra_media_paths: Optional[Sequence[str]] = None,
    model_override: str = "",
    thinking_level_override: str = "",
    source: str = "qq_private",
    note: str = "",
    user_preview: str = "",
    allow_search: bool = True,
    expect_json: bool = False,
    reply_tier: str = "",
    timeout_sec: float = 120.0,
    record_telemetry: bool = True,
) -> Dict[str, Any]:
    """多轮持久化会话单轮执行（支持公开杂活自动走免费 Key，私聊/群聊主脑走付费 Key）。"""
    mh = resolve_memory_home(cfg)
    store = GeminiSessionStore(mh)
    t0 = time.monotonic()

    raw_model = str(model_override or cfg.get("model") or "gemini-4-hydrogen").strip()
    raw_level = str(thinking_level_override or cfg.get("thinking_level") or "medium").strip()

    sess = store.get_session(user_key)
    is_new = not bool(sess.get("session_id"))
    sid = str(sess.get("session_id") or f"gapi-{uuid.uuid4().hex[:12]}")
    persisted_card = str(sess.get("soul_card") or "").strip()
    eff_card = persisted_card or str(soul_card or "").strip()

    # 1) 构造稳定 system_instruction（人设 + L0 核心记忆卡），高命中自动 Prompt Cache
    sys_parts = [load_persona_system_prompt(cfg)]
    if eff_card:
        sys_parts.append(f"[L0 核心记忆档案与交接]\n{eff_card}")
    sys_instruction = "\n\n".join(p for p in sys_parts if p.strip())

    # 2) 组装历史多轮 contents
    base_contents: List[Any] = []
    hist_turns = list(sess.get("turns") or [])
    for turn in hist_turns:
        role = str(turn.get("role") or "")
        txt = str(turn.get("text") or "").strip()
        if role in ("user", "model") and txt:
            base_contents.append(types.Content(role=role, parts=[types.Part.from_text(text=txt)]))

    # 3) 构造当前轮文本与媒体清单
    cur_text_blocks: List[str] = []
    if is_new and rolling_handoff.strip():
        cur_text_blocks.append(f"[上段会话临别衔接（最近几轮对话，帮助你自然续上刚聊的话题）]\n{rolling_handoff.strip()}")
    if soul_recall.strip():
        cur_text_blocks.append(f"[dsh-soul 相关回忆]\n{soul_recall.strip()}")
    cur_text_blocks.append(str(prompt or "").strip())
    raw_cur_prompt_text = "\n\n".join(b for b in cur_text_blocks if b)
    img_paths, vid_paths = extract_media_paths_from_prompt(raw_cur_prompt_text, extra_paths=extra_media_paths, memory_home=mh)
    search_probe_text = user_preview or prompt

    plan = _build_attempt_plan(
        cfg,
        source=source,
        requested_model=raw_model,
        requested_level=raw_level,
        is_gate=False,
        has_video=bool(vid_paths),
        has_images=bool(img_paths),
    )
    if not plan:
        raise MissingApiKeyError("未配置可用 API Key，请在本机 config.json 中填入 deepseek_api_key 或 gemini_api_key。")

    last_exc: Optional[Exception] = None
    for idx, (tier, api_key, norm_model, norm_level, backend_tag) in enumerate(plan):
        if tier in ("paid", "deepseek"):
            check_budget_or_raise(cfg)

        if tier == "deepseek":
            try:
                ds_msgs: List[Dict[str, Any]] = [{"role": "system", "content": sys_instruction}]
                for turn in hist_turns:
                    role = str(turn.get("role") or "")
                    txt = str(turn.get("text") or "").strip()
                    if role == "user" and txt:
                        ds_msgs.append({"role": "user", "content": txt})
                    elif role == "model" and txt:
                        ds_msgs.append({"role": "assistant", "content": txt})

                cur_prompt_text = raw_cur_prompt_text
                if img_paths:
                    blocks: List[Dict[str, Any]] = []
                    for ip in img_paths:
                        durl = _encode_image_data_url(ip)
                        if durl:
                            blocks.append({"type": "image_url", "image_url": {"url": durl}})
                    if blocks:
                        cur_prompt_text += "\n\n[系统提示：上述图片已原生附带在本轮消息中，请直接看图，无需调用外部 read_file 工具]"
                        blocks.append({"type": "text", "text": cur_prompt_text})
                        ds_msgs.append({"role": "user", "content": blocks})
                    else:
                        ds_msgs.append({"role": "user", "content": cur_prompt_text})
                else:
                    ds_msgs.append({"role": "user", "content": cur_prompt_text})

                # DeepSeek 分轨直觉模式：日常闲聊关 Thinking + 高 temperature(1.3) 更鲜活松弛；正事/task 档自动开 Thinking
                ds_tmode = str(cfg.get("deepseek_chat_thinking_mode") or "task_only").strip().lower()
                is_task_turn = (str(reply_tier or "").lower() == "task") or (source in ("bili_watch", "activity", "github_read"))
                if ds_tmode == "always":
                    ds_use_thinking = (norm_level == "enabled")
                elif ds_tmode == "off":
                    ds_use_thinking = False
                else:
                    ds_use_thinking = (norm_level == "enabled") and is_task_turn
                ds_temp = None if ds_use_thinking else float(cfg.get("deepseek_chat_temperature", 1.3) or 1.3)

                ds_out = _call_deepseek_http_sync(
                    api_key=api_key,
                    base_url=str(cfg.get("deepseek_base_url") or "https://api.deepseek.com"),
                    model=norm_model,
                    messages=ds_msgs,
                    enable_thinking=ds_use_thinking,
                    expect_json=expect_json,
                    max_tokens=int(cfg.get("api_max_output_tokens", 8192) or 8192),
                    temperature=ds_temp,
                    timeout_sec=timeout_sec,
                )
                elapsed_sec = time.monotonic() - t0
                reply = ds_out["reply"]
                thinking = ds_out["thinking"]
                usage = ds_out["usage"]
                cost_usd = estimate_call_cost_usd(
                    norm_model,
                    usage.get("inputTokens", 0),
                    usage.get("cachedReadTokens", 0),
                    usage.get("outputTokens", 0),
                    usage.get("thoughtTokens", 0),
                    backend=backend_tag,
                )
                num_turns = len(hist_turns) // 2
                if reply:
                    compact_u = compact_user_turn_for_history(prompt, media_names=img_paths + vid_paths)
                    sid, num_turns = store.append_turn(
                        user_key,
                        session_id=sid,
                        user_text=compact_u,
                        model_text=reply,
                        soul_card=eff_card,
                        max_history_turns=int(cfg.get("max_history_turns", 24) or 24),
                        max_context_tokens=int(cfg.get("max_context_tokens", 45000) or 45000),
                    )
                    tools_used = [f"vision({len(img_paths)}img)"] if img_paths else []
                    _append_thinking_log(
                        mh,
                        session_id=sid,
                        model=f"ds:{norm_model}",
                        user_preview=user_preview or prompt[:200],
                        thinking=thinking,
                        reply=reply,
                        elapsed_sec=elapsed_sec,
                        usage=usage,
                        cost_usd=cost_usd,
                        tools=tools_used,
                    )
                if record_telemetry:
                    is_sil = (reply.upper() in ("NO", "SKIP", "SILENT", "[SILENT]") or "[SILENT]" in reply.upper())
                    record_usage(
                        memory_home=mh,
                        source=source,
                        backend=backend_tag,
                        model=norm_model,
                        ok=bool(reply),
                        is_silent=is_sil,
                        latency_ms=elapsed_sec * 1000.0,
                        usage=usage,
                        prompt_text=cur_prompt_text,
                        reply_text=reply,
                        note=note or (user_preview or prompt)[:40],
                    )
                if not reply and idx < len(plan) - 1:
                    last_exc = RuntimeError("empty response")
                    log.warning("🐋 DeepSeek 会话通道 [%s] 返回空回复，继续回退下一候选通道...", norm_model)
                    continue
                return {
                    "ok": bool(reply),
                    "reply": reply,
                    "thinking": thinking,
                    "session_id": sid,
                    "num_turns": num_turns,
                    "model": norm_model,
                    "thinking_level": norm_level,
                    "backend": backend_tag,
                    "elapsed_sec": round(elapsed_sec, 2),
                    "latency_ms": round(elapsed_sec * 1000.0, 1),
                    "usage": usage,
                    "cost_usd": cost_usd,
                    "grounded": False,
                    "media_count": len(img_paths),
                    "telemetry_recorded": bool(record_telemetry),
                    "error": "" if reply else "empty response",
                }
            except Exception as exc:
                last_exc = exc
                if idx < len(plan) - 1:
                    log.warning("🐋 DeepSeek 通道异常 (%s)，尝试下一候选通道...", str(exc)[:100])
                    continue
                raise

        eff_timeout = (min(float(timeout_sec or 60.0), 45.0 if vid_paths else 18.0)) if tier == "free" else timeout_sec
        client = _get_genai_client(api_key, timeout_sec=eff_timeout, no_retry=(tier == "free"))
        cur_parts: List[Any] = []
        uploaded_file_names: List[str] = []
        try:
            for ip in img_paths:
                pt = _load_image_part(ip)
                if pt is not None:
                    cur_parts.append(pt)
            for vp in vid_paths:
                vpart, fname = _prepare_video_part(client, vp)
                if fname:
                    uploaded_file_names.append(fname)
                if vpart is not None:
                    cur_parts.append(vpart)

            cur_prompt_text = raw_cur_prompt_text
            if cur_parts:
                cur_prompt_text += "\n\n[系统提示：上述图片/视频已原生附带在本轮消息中，请直接看画面与听原声，无需调用外部 read_file 工具]"
            cur_parts.append(types.Part.from_text(text=cur_prompt_text))
            contents = list(base_contents)
            contents.append(types.Content(role="user", parts=cur_parts))

            use_search = _should_enable_search(cfg, search_probe_text, allow_search=allow_search, expect_json=expect_json)
            cfg_kwargs: Dict[str, Any] = {
                "system_instruction": sys_instruction,
                "max_output_tokens": int(cfg.get("api_max_output_tokens", 8192) or 8192),
                "thinking_config": types.ThinkingConfig(
                    thinking_level=_LEVEL_ENUM_MAP[norm_level],
                    include_thoughts=(tier == "paid"),
                ),
            }
            if expect_json:
                cfg_kwargs["response_mime_type"] = "application/json"
            if use_search:
                cfg_kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]

            try:
                resp = client.models.generate_content(
                    model=norm_model,
                    contents=contents,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
            except Exception as exc:
                if use_search and ("tool" in str(exc).lower() or "search" in str(exc).lower() or "grounding" in str(exc).lower()):
                    log.warning("主对话 Google Search 降级重试 (%s): %s", norm_model, exc)
                    cfg_kwargs.pop("tools", None)
                    resp = client.models.generate_content(
                        model=norm_model,
                        contents=contents,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                else:
                    raise

            elapsed_sec = time.monotonic() - t0
            reply, thinking, grounded = _extract_response_parts(resp)
            usage = _extract_usage_dict(resp)
            cost_usd = estimate_call_cost_usd(
                norm_model,
                usage.get("inputTokens", 0),
                usage.get("cachedReadTokens", 0),
                usage.get("outputTokens", 0),
                usage.get("thoughtTokens", 0),
                backend=backend_tag,
            )

            num_turns = len(hist_turns) // 2
            if reply:
                compact_u = compact_user_turn_for_history(prompt, media_names=img_paths + vid_paths)
                sid, num_turns = store.append_turn(
                    user_key,
                    session_id=sid,
                    user_text=compact_u,
                    model_text=reply,
                    soul_card=eff_card,
                    max_history_turns=int(cfg.get("max_history_turns", 24) or 24),
                    max_context_tokens=int(cfg.get("max_context_tokens", 45000) or 45000),
                )
                tools_used = ["google_search"] if grounded else []
                if img_paths:
                    tools_used.append(f"vision({len(img_paths)}img)")
                if vid_paths:
                    tools_used.append("video(mp4)")
                if tier == "free":
                    tools_used.append("free_tier")
                _append_thinking_log(
                    mh,
                    session_id=sid,
                    model=norm_model,
                    user_preview=user_preview or prompt[:200],
                    thinking=thinking,
                    reply=reply,
                    elapsed_sec=elapsed_sec,
                    usage=usage,
                    cost_usd=cost_usd,
                    tools=tools_used,
                )

            if record_telemetry:
                is_sil = (reply.upper() in ("NO", "SKIP", "SILENT", "[SILENT]") or "[SILENT]" in reply.upper())
                record_usage(
                    memory_home=mh,
                    source=source,
                    backend=backend_tag,
                    model=norm_model,
                    ok=bool(reply),
                    is_silent=is_sil,
                    latency_ms=elapsed_sec * 1000.0,
                    usage=usage,
                    prompt_text=cur_prompt_text,
                    reply_text=reply,
                    note=note or (user_preview or prompt)[:40],
                )

            if not reply and idx < len(plan) - 1:
                last_exc = RuntimeError("empty response")
                log.warning("Gemini 会话通道 [%s] 返回空回复，继续回退下一候选通道...", norm_model)
                continue

            return {
                "ok": bool(reply),
                "reply": reply,
                "thinking": thinking,
                "session_id": sid,
                "num_turns": num_turns,
                "model": norm_model,
                "thinking_level": norm_level,
                "backend": backend_tag,
                "elapsed_sec": round(elapsed_sec, 2),
                "latency_ms": round(elapsed_sec * 1000.0, 1),
                "usage": usage,
                "cost_usd": cost_usd,
                "grounded": grounded,
                "media_count": len(img_paths) + len(vid_paths),
                "telemetry_recorded": bool(record_telemetry),
                "error": "" if reply else "empty response",
            }
        except Exception as exc:
            last_exc = exc
            if tier == "free" and _is_free_fallback_error(str(exc)):
                _mark_free_cooldown(norm_model, str(exc))
                if idx < len(plan) - 1:
                    log.info("🆓 免费会话通道 [%s] 暂忙/限流，自动回退下一通道: %s", norm_model, str(exc)[:80])
                    continue
            if idx < len(plan) - 1:
                continue
            raise
        finally:
            for fn in uploaded_file_names:
                try:
                    client.files.delete(name=fn)
                except Exception:
                    pass

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Gemini API 无可用调用通道")
