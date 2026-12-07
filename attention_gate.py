"""小汐群聊注意力门控、前置校验、节流回滚、匿名追踪与通用群管辅助工具集。

模块组成（100% 独立原创实现，0 第三方硬依赖）：
1. 0-LLM-Token 两级注意力漏斗与防重复激活（S05）：
   - 显式区分第三人称提及（third_person_markers）vs 直接呼唤（direct_address_markers）vs @他人；
   - 可选本机 Ollama bge-m3 语义漏斗（0.8s 严格超时、内存模板向量缓存、无跨群全局阻塞锁、离线自动降级）；
   - 仅基于当前合批消息触发激活，杜绝历史提及反复误触。
2. 均衡软评分 + act / wait / silence + 零成本本地信号提取（A13 + C12）：
   - already_answered / conversation_closed / others_talking / repetition / spam_sticker_fingerprint
     / incomplete_utterance（纯 Python 毫秒启发式 + 可选 ONNX 钩子）/ hostility_to_bot。
3. 拟人呼吸防抖 + 触发引用锚点 + 冷却槽位回滚 + 15 分钟主动密度上限（S05）：
   - compute_breath_debounce_sec / pick_trigger_message_id / GroupAttentionGovernor（reserve_slot + rollback_slot）。
4. 发送前 Precheck 校验层（S04）：
   - 目标撤回 -> strip_quote；已被抢答纯复读/短回声 -> drop；话题已收尾 -> drop；同目标刚主动发过 -> drop。
5. 匿名 SQLite 决策追踪库 gate_trace.db + Shadow Mode（A10）：
   - 仅存哈希与元数据，严禁落盘明文聊天内容；WAL 模式 + 自动清理 3 天前记录。
6. 通用解析与策略覆盖辅助（C08 + C09）：
   - parse_chinese_duration / resolve_target_user / fuzzy_match_candidates（含内置 GBK 拼音首字母兜底）
     / get_group_policy & set_group_policy（显式 False/0/[] 精准覆盖全局默认）。
"""
from __future__ import annotations

import contextlib
import copy
import difflib
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Collection, Dict, List, Optional, Sequence, Tuple, Union

try:
    from platform_compat import default_memory_home as _default_memory_home
except Exception:
    def _default_memory_home() -> str:
        return str(Path.home() / ".xiaoxi-memory")


# ---------------------------------------------------------------------------
# 常量与词表
# ---------------------------------------------------------------------------

DEFAULT_BOT_NAMES: Tuple[str, ...] = (
    "小汐",
    "小汐",
    "汐汐",
    "小肥鱼",
    "大肥鱼",
    "小鲸鱼",
    "小鱼",
    "肥鱼",
)

DEFAULT_OTHER_BOT_NAMES: Tuple[str, ...] = (
    "哈基米",
    "小gem",
    "gemini",
    "缇娅",
    "示例姐妹机器人",
    "小狐",
    "codex",
    "橘幼鲸",
    "幼鲸",
    "橘鲸",
    "小橘鲸",
    "假小克",
    "鲸鱼宝宝",
    "grok娘",
)

THIRD_PERSON_MARKERS: Tuple[str, ...] = (
    "刚才说的小汐",
    "刚才说的",
    "之前提过",
    "以前提过",
    "之前说过",
    "说过",
    "提过",
    "提到过",
    "她上次",
    "她平时",
    "她刚才",
    "她之前",
    "她好像",
    "她应该",
    "她总是",
    "她老是",
    "她以前",
    "她那个",
    "那只鲸鱼",
    "那条鲸鱼",
    "那条鱼",
    "那个bot",
    "这只bot",
    "这个bot",
    "这bot",
    "小汐上次",
    "小汐平时",
    "小汐以前",
    "大肥鱼上次",
    "大肥鱼平时",
    "小肥鱼上次",
    "听说小汐",
    "说到小汐",
    "聊到小汐",
    "聊小汐",
    "我记得小汐",
    "刚才聊的",
)

# 强直接呼唤/第二人称指令（优先级高于第三人称叙事词）
STRONG_DIRECT_ADDRESS_MARKERS: Tuple[str, ...] = (
    "你觉得",
    "你在吗",
    "在吗",
    "在不在",
    "帮我",
    "帮忙",
    "帮个忙",
    "你看看",
    "看看",
    "帮我看",
    "给我看",
    "说说",
    "你说说",
    "干嘛呢",
    "在干嘛",
    "干啥呢",
    "吃了吗",
    "睡了吗",
    "醒了吗",
    "你怎么看",
    "你猜",
    "告诉我",
    "给我",
    "陪我",
    "快出来",
    "出来玩",
    "出来冒泡",
    "出来一下",
    "叫你呢",
    "喊你呢",
    "问你",
    "问一下你",
    "你怎么",
    "你能不能",
    "你可以吗",
    "你会吗",
    "来一下",
    "快看",
    "你快看",
)

DIRECT_ADDRESS_MARKERS: Tuple[str, ...] = STRONG_DIRECT_ADDRESS_MARKERS + ("?", "？")

CONVERSATION_CLOSED_PATTERNS: Tuple[str, ...] = (
    "好的谢谢",
    "好的，谢谢",
    "好的 谢谢",
    "好滴谢谢",
    "好嘞谢谢",
    "行那先这样",
    "那先这样",
    "先这样吧",
    "先这样了",
    "晚安",
    "安啦",
    "没事了",
    "没啥事了",
    "散了",
    "散会",
    "先撤了",
    "我撤了",
    "先走了",
    "拜拜",
    "白白",
    "886",
    "不聊了",
    "睡了睡了",
    "去睡了",
    "懂了谢谢",
    "明白了谢谢",
    "解决了谢谢",
    "搞定了谢谢",
    "收到谢谢",
    "ok谢谢",
    "thx先这样",
    "谢谢大家没事了",
    "不用了谢谢",
)

INCOMPLETE_TRAILING_CONJUNCTIONS: Tuple[str, ...] = (
    "我刚想说",
    "我本来想说",
    "我想说的是",
    "我想说",
    "怎么说呢",
    "也就是说",
    "顺便一提",
    "对了还有",
    "然后就是",
    "不过话说",
    "但是吧",
    "其实吧",
    "主要是",
    "关键是",
    "问题是",
    "就是说",
    "然后",
    "但是",
    "不过",
    "而且",
    "并且",
    "或者",
    "就是",
    "所以",
    "因为",
    "如果",
    "要是",
    "比如",
    "另外",
    "还有",
    "以及",
    "接着",
    "紧接着",
    "顺便",
    "顺带",
)

INCOMPLETE_SHORT_OPENERS: Tuple[str, ...] = (
    "对了",
    "话说",
    "等等",
    "等下",
    "等一下",
    "等会",
    "稍等",
    "先别急",
    "那个啥",
    "那个",
    "我刚想说",
    "我想问个事",
    "问个事",
    "有个事",
    "有个问题",
    "听我说",
    "先说一下",
    "顺便问下",
    "顺便问一下",
    "顺便说下",
    "等我打完",
)

# C12: 面向机器人的明显恶意挑衅/辱骂词（仅当指向 bot 时才记为 hostility_to_bot）
HOSTILITY_STRONG_MARKERS: Tuple[str, ...] = (
    "人工智障",
    "智障",
    "弱智",
    "脑瘫",
    "傻逼",
    "煞笔",
    "沙雕bot",
    "垃圾bot",
    "破bot",
    "废物",
    "蠢货",
    "滚一边去",
    "滚出去",
    "给我滚",
    "闭嘴吧",
    "快闭嘴",
    "闭嘴",
    "nmsl",
    "cnm",
    "草泥马",
    "去死",
    "真蠢",
    "真垃圾",
    "太垃圾",
    "纯垃圾",
    "烦死了",
    "真烦人",
    "好烦啊滚",
    "别逼逼",
    "别bb",
    "爬吧",
    "给爷爬",
    "有病吧",
)

HOSTILITY_MILD_MARKERS: Tuple[str, ...] = (
    "垃圾",
    "好烦",
    "讨厌你",
    "别说话",
    "少插嘴",
    "滚",
    "sb",
)

_NON_SUBSTANTIVE_ANSWERS: Tuple[str, ...] = (
    "不知道",
    "不清楚",
    "不懂",
    "同问",
    "蹲一个",
    "蹲",
    "+1",
    "哈哈",
    "哈哈哈",
    "哈哈哈哈",
    "草",
    "乐",
    "确实",
    "嗯",
    "哦",
    "啊",
    "好",
    "行",
    "？",
    "?",
    "6",
    "666",
)

# 语义漏斗模板（用于可选本机 Ollama bge-m3 阶段二评分）
_SEMANTIC_POSITIVE_TEMPLATES: Tuple[str, ...] = (
    "小汐在吗，帮我看看这个问题怎么解决",
    "大肥鱼你觉得这个方案怎么样呀",
    "小汐出来聊聊天吧，你在干嘛呢",
    "帮我查一下或者说说你的看法",
)

_SEMANTIC_NEGATIVE_TEMPLATES: Tuple[str, ...] = (
    "刚才说的小汐上次挺搞笑的，她平时就那样",
    "之前提过的那个机器人好像挺有意思的",
    "大家中午吃什么，下午一起打游戏吗",
    "好的谢谢各位，问题解决了先这样散了",
)

ONEBOT_MAX_BAN_SECONDS: int = 29 * 86400 + 23 * 3600 + 59 * 60  # 2591940s (29d 23h 59m)

_CQ_AT_RE = re.compile(r"\[CQ:at,[^\]]*?qq=([0-9]+|all)[^\]]*\]", re.IGNORECASE)
_CQ_MEDIA_RE = re.compile(
    r"\[CQ:(image|face|mface|marketface|record|video),([^\]]+)\]",
    re.IGNORECASE,
)
_CQ_ANY_RE = re.compile(r"\[CQ:[^\]]+\]", re.IGNORECASE)
_AT_TEXT_RE = re.compile(r"@([^\s@，。！？,!?：:；;（）()\[\]【】]{1,24})")
_REPLY_TAG_RE = re.compile(r"\[reply\s*[:：]\s*[^\]]+\]", re.IGNORECASE)
_RECENT_LINE_PREFIX_RE = re.compile(
    r"^(?:#(?P<mid>\S+)\s+)?(?P<nick>[^:：\n(（]{1,36}?)(?:\((?P<uid>\d{4,14}|自己)\))?\s*[:：]\s*(?P<body>.*)$"
)
_QQ_NUM_RE = re.compile(r"(?:^|(?<!\d))([1-9]\d{4,11})(?!\d)")
_PUNCT_STRIP_RE = re.compile(r"[\s`~!@#$%^&*()_+\-=\[\]{};:'\",.<>/?\\|·~！@#￥%……&*（）—+【】｛｝；：‘’“”，。《》、？]+")
_TRAILING_INCOMPLETE_PUNCT_RE = re.compile(r"(?:[，,、：:]|\.{3,}|…{1,}|——|--)\s*$")
_PLACEHOLDER_TOKEN_RE = re.compile(r"\[(?:图片(?:\s*[:：][^\]]*)?|表情|动画表情|语音|视频|转发|回复|CQ:[^\]]+)\]", re.IGNORECASE)

_DIRECT_HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEFAULT_HTTP_OPENER = urllib.request.build_opener()


# ---------------------------------------------------------------------------
# 消息规范化与基础辅助
# ---------------------------------------------------------------------------

def _resolve_memory_home(memory_home: Optional[str] = None) -> str:
    if memory_home and str(memory_home).strip():
        return str(memory_home).strip()
    env_mh = str(os.environ.get("AGY_MEMORY_HOME") or "").strip()
    if env_mh:
        return env_mh
    return _default_memory_home()


def _clean_text_for_match(text: str) -> str:
    s = str(text or "")
    s = _REPLY_TAG_RE.sub(" ", s)
    s = _CQ_ANY_RE.sub(" ", s)
    s = s.replace("（@了你）", " ").replace("(@了你)", " ")
    return re.sub(r"\s+", " ", s).strip()


def _normalize_for_similarity(text: str) -> str:
    s = _clean_text_for_match(text).lower()
    s = _PUNCT_STRIP_RE.sub("", s)
    return s


def _normalize_msg(
    raw: Any,
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
) -> Dict[str, Any]:
    """将 dict 或纯字符串消息统一标准化为内部字典。"""
    bot_uin_s = str(bot_uin or "").strip()
    names_low = tuple(str(n).strip().lower() for n in (bot_names or ()) if str(n).strip())

    if isinstance(raw, dict):
        text = str(raw.get("text") if raw.get("text") is not None else (raw.get("raw_message") or raw.get("content") or ""))
        uid = str(raw.get("user_id") if raw.get("user_id") is not None else (raw.get("sender_id") or "")).strip()
        nick = str(raw.get("nickname") or raw.get("sender_nick") or raw.get("card") or "").strip()
        mid = str(raw.get("msg_id") if raw.get("msg_id") is not None else (raw.get("message_id") if raw.get("message_id") is not None else (raw.get("id") or ""))).strip()
        if not uid and not nick:
            m_pref = _RECENT_LINE_PREFIX_RE.match(text.strip())
            if m_pref:
                mid = mid or str(m_pref.group("mid") or "").strip()
                nick = str(m_pref.group("nick") or "").strip()
                uid = str(m_pref.group("uid") or "").strip()
                text = str(m_pref.group("body") or "").strip()
        ts_val = raw.get("ts") if raw.get("ts") is not None else raw.get("time")
        ts = float(ts_val) if ts_val is not None else 0.0
        segments = raw.get("segments") if isinstance(raw.get("segments"), list) else (
            raw.get("message") if isinstance(raw.get("message"), list) else []
        )
        is_master = bool(raw.get("is_master", False))
        is_bot = bool(raw.get("is_bot", False)) or (uid == "自己") or (bool(bot_uin_s) and uid == bot_uin_s)
        explicit_at_bot = bool(raw.get("at_bot") or raw.get("direct_at_bot") or raw.get("reply_to_bot") or raw.get("quoted_bot"))
        explicit_at_other = bool(raw.get("at_other"))
        direct_hit = bool(raw.get("direct_hit", False))
        extra_hashes: List[str] = []
        for hk in ("sticker_hash", "image_hash", "media_hash", "file_hash", "md5"):
            hv = str(raw.get(hk) or "").strip()
            if hv:
                extra_hashes.append(hv)
        for hk in ("media_hashes", "sticker_hashes", "image_hashes"):
            hlist = raw.get(hk)
            if isinstance(hlist, (list, tuple, set)):
                for item in hlist:
                    hv = str(item or "").strip()
                    if hv:
                        extra_hashes.append(hv)
    else:
        raw_s = str(raw or "").strip()
        uid = ""
        nick = ""
        mid = ""
        text = raw_s
        m = _RECENT_LINE_PREFIX_RE.match(raw_s)
        if m:
            mid = str(m.group("mid") or "").strip()
            nick = str(m.group("nick") or "").strip()
            uid = str(m.group("uid") or "").strip()
            text = str(m.group("body") or "").strip()
        ts = 0.0
        segments = []
        is_master = False
        is_bot = (uid == "自己") or (bool(bot_uin_s) and uid == bot_uin_s)
        explicit_at_bot = False
        explicit_at_other = False
        direct_hit = False
        extra_hashes = []

    # 从 segments 与 CQ 码中解析 @ 与媒体指纹（区分真正表情包 sticker vs 普通照片/截图 image）
    at_qqs: List[str] = []
    media_fps: List[str] = list(extra_hashes)
    has_sticker_seg = bool(extra_hashes)
    has_photo_seg = False

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        stype = str(seg.get("type") or "").strip().lower()
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if stype == "at":
            qq = str(data.get("qq") or "").strip()
            if qq:
                at_qqs.append(qq)
        elif stype in ("image", "mface", "face", "marketface", "sticker"):
            if stype == "image" and str(data.get("subType") or data.get("sub_type") or "0") == "0":
                has_photo_seg = True
            else:
                has_sticker_seg = True
            fp = (
                str(data.get("md5") or "").strip()
                or str(data.get("file_unique") or "").strip()
                or str(data.get("emoji_id") or "").strip()
                or str(data.get("id") or "").strip()
                or str(data.get("file") or "").strip()
                or str(data.get("url") or "").strip()
            )
            if fp:
                media_fps.append(f"{stype}:{fp}")

    for qq in _CQ_AT_RE.findall(text):
        if qq and qq not in at_qqs:
            at_qqs.append(qq)

    for mtype, mparams in _CQ_MEDIA_RE.findall(text):
        ml = mtype.lower()
        if ml == "image":
            has_photo_seg = True
        else:
            has_sticker_seg = True
        fp = ""
        for kv in mparams.split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                if k.strip().lower() in ("md5", "file", "id", "emoji_id", "url") and v.strip():
                    fp = v.strip()
                    break
        media_fps.append(f"{ml}:{fp or mparams[:32]}")

    low_text = text.lower()
    at_bot_by_marker = ("（@了你）" in text) or ("(@了你)" in text)
    at_bot_by_qq = bool(bot_uin_s) and any(q == bot_uin_s for q in at_qqs)
    at_mentions_text = [m.strip() for m in _AT_TEXT_RE.findall(_CQ_ANY_RE.sub(" ", text)) if m.strip()]

    at_bot_by_text = False
    at_other_by_text = False
    for tok in at_mentions_text:
        tlow = tok.lower()
        if tlow in ("all", "全体成员", "所有人"):
            continue
        if (bot_uin_s and tlow == bot_uin_s) or any(nm == tlow or (len(nm) >= 2 and nm in tlow) for nm in names_low):
            at_bot_by_text = True
        else:
            at_other_by_text = True

    at_other_by_qq = any(q != "all" and (not bot_uin_s or q != bot_uin_s) for q in at_qqs)

    at_bot = bool(explicit_at_bot or at_bot_by_marker or at_bot_by_qq or at_bot_by_text)
    at_other = bool((explicit_at_other or at_other_by_qq or at_other_by_text) and not at_bot)

    clean_text = _clean_text_for_match(text)
    clean_no_at = _AT_TEXT_RE.sub(" ", clean_text)
    clean_no_at = re.sub(r"\s+", " ", clean_no_at).strip()
    _stripped_ph = _PLACEHOLDER_TOKEN_RE.sub("", clean_no_at).strip()
    is_photo_only = bool(
        (has_photo_seg or bool(re.fullmatch(r"(?:\[图片(?:\s*[:：][^\]]*)?\]\s*)+", clean_text)))
        and not _stripped_ph
    )
    is_sticker_only = bool(
        (has_sticker_seg or bool(re.fullmatch(r"(?:\[(?:表情|动画表情)\]\s*)+", clean_text)))
        and not is_photo_only
        and not _stripped_ph
    )

    return {
        "user_id": uid,
        "nickname": nick,
        "text": text,
        "clean_text": clean_text,
        "clean_no_at": clean_no_at,
        "low_text": clean_text.lower(),
        "msg_id": mid,
        "ts": ts,
        "is_master": is_master,
        "is_bot": is_bot,
        "at_bot": at_bot,
        "at_other": at_other,
        "at_qqs": at_qqs,
        "at_mentions_text": at_mentions_text,
        "direct_hit": direct_hit,
        "media_fps": media_fps,
        "is_sticker_only": is_sticker_only,
        "is_photo_only": is_photo_only,
        "raw": raw,
    }


def _strip_bot_names(text: str, bot_names: Sequence[str]) -> str:
    s = str(text or "")
    for nm in sorted((str(n) for n in bot_names if str(n).strip()), key=len, reverse=True):
        s = re.sub(re.escape(nm), " ", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# 1. 可选本机 Ollama bge-m3 语义漏斗（严格 0.8s 超时，无跨群阻塞锁）
# ---------------------------------------------------------------------------

def _cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        dot += fa * fb
        na += fa * fa
        nb += fb * fb
    denom = math.sqrt(na) * math.sqrt(nb)
    return (dot / denom) if denom > 1e-12 else 0.0


def _http_post_json_fast(url: str, payload: Dict[str, Any], timeout_sec: float) -> Dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "XiaoXi-AttentionGate/1.0"},
        method="POST",
    )
    host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    opener = _DIRECT_HTTP_OPENER if host in ("127.0.0.1", "localhost", "::1") else _DEFAULT_HTTP_OPENER
    with opener.open(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw) if raw.strip() else {}


class OllamaSemanticFunnel:
    """本机 Ollama bge-m3 语义二级漏斗。

    - 严格 0.8s 超时保护；
    - 正/负向模板向量常驻内存缓存；
    - 绝不在网络 I/O 期间持有全局锁（杜绝跨群阻塞）；
    - 离线或超时自动熔断并无缝降级为纯本地规则。
    """

    def __init__(
        self,
        ollama_url: str = "http://127.0.0.1:11434",
        model: str = "bge-m3",
        timeout_sec: float = 0.8,
        cooldown_sec: float = 120.0,
        positive_templates: Sequence[str] = _SEMANTIC_POSITIVE_TEMPLATES,
        negative_templates: Sequence[str] = _SEMANTIC_NEGATIVE_TEMPLATES,
        embed_fn: Optional[Callable[[str], Optional[Sequence[float]]]] = None,
    ) -> None:
        self.ollama_url = str(ollama_url or "http://127.0.0.1:11434").rstrip("/")
        self.model = str(model or "bge-m3").strip()
        self.timeout_sec = max(0.05, min(float(timeout_sec), 0.8))
        self.cooldown_sec = max(1.0, float(cooldown_sec))
        self.positive_templates = tuple(positive_templates)
        self.negative_templates = tuple(negative_templates)
        self._embed_fn = embed_fn

        self._lock = threading.Lock()
        self._dead_until: float = 0.0
        self._prefer_legacy_endpoint: bool = False
        self._template_vectors: Optional[Tuple[List[List[float]], List[List[float]]]] = None

    def _is_circuit_open(self, now: float) -> bool:
        with self._lock:
            return now < self._dead_until

    def _trip_circuit(self, now: float) -> None:
        with self._lock:
            self._dead_until = max(self._dead_until, now + self.cooldown_sec)

    def reset_circuit(self) -> None:
        with self._lock:
            self._dead_until = 0.0

    def _embed_single(self, text: str) -> Optional[List[float]]:
        if self._embed_fn is not None:
            vec = self._embed_fn(text)
            return [float(x) for x in vec] if vec else None

        now = time.monotonic()
        if self._is_circuit_open(now):
            return None

        with self._lock:
            prefer_legacy = self._prefer_legacy_endpoint

        endpoints = (
            [("/api/embeddings", {"model": self.model, "prompt": text}),
             ("/api/embed", {"model": self.model, "input": text})]
            if prefer_legacy
            else [("/api/embed", {"model": self.model, "input": text}),
                  ("/api/embeddings", {"model": self.model, "prompt": text})]
        )

        deadline = time.monotonic() + self.timeout_sec
        for path, body in endpoints:
            remaining = deadline - time.monotonic()
            if remaining <= 0.02:
                self._trip_circuit(time.monotonic())
                return None
            try:
                obj = _http_post_json_fast(f"{self.ollama_url}{path}", body, timeout_sec=remaining)
                if isinstance(obj.get("embeddings"), list) and obj["embeddings"]:
                    first = obj["embeddings"][0]
                    if isinstance(first, list) and first:
                        return [float(x) for x in first]
                if isinstance(obj.get("embedding"), list) and obj["embedding"]:
                    if path == "/api/embeddings":
                        with self._lock:
                            self._prefer_legacy_endpoint = True
                    return [float(x) for x in obj["embedding"]]
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    continue
                self._trip_circuit(time.monotonic())
                return None
            except Exception:
                self._trip_circuit(time.monotonic())
                return None
        self._trip_circuit(time.monotonic())
        return None

    def _embed_batch(self, texts: Sequence[str], deadline: float) -> Optional[List[List[float]]]:
        """优先尝试 /api/embed 单次批量请求，失败再在总截止时间内逐条回退。"""
        if self._embed_fn is not None:
            out: List[List[float]] = []
            for t in texts:
                v = self._embed_fn(t)
                if not v:
                    return None
                out.append([float(x) for x in v])
            return out

        now = time.monotonic()
        if self._is_circuit_open(now):
            return None

        with self._lock:
            prefer_legacy = self._prefer_legacy_endpoint

        if not prefer_legacy:
            remaining = deadline - time.monotonic()
            if remaining <= 0.02:
                self._trip_circuit(time.monotonic())
                return None
            try:
                obj = _http_post_json_fast(
                    f"{self.ollama_url}/api/embed",
                    {"model": self.model, "input": list(texts)},
                    timeout_sec=remaining,
                )
                embs = obj.get("embeddings")
                if isinstance(embs, list) and len(embs) == len(texts) and all(isinstance(v, list) and v for v in embs):
                    return [[float(x) for x in v] for v in embs]
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    with self._lock:
                        self._prefer_legacy_endpoint = True
                else:
                    self._trip_circuit(time.monotonic())
                    return None
            except Exception:
                self._trip_circuit(time.monotonic())
                return None

        out_vecs: List[List[float]] = []
        for t in texts:
            if time.monotonic() >= deadline - 0.02:
                self._trip_circuit(time.monotonic())
                return None
            v = self._embed_single(t)
            if not v:
                return None
            out_vecs.append(v)
        return out_vecs

    def _ensure_templates(self) -> Optional[Tuple[List[List[float]], List[List[float]]]]:
        with self._lock:
            cached = self._template_vectors
        if cached is not None:
            return cached

        # 不持锁执行向量计算，且严格受 timeout_sec 总预算约束，彻底避免跨群阻塞
        deadline = time.monotonic() + self.timeout_sec
        all_templates = list(self.positive_templates) + list(self.negative_templates)
        all_vecs = self._embed_batch(all_templates, deadline=deadline)
        if not all_vecs or len(all_vecs) != len(all_templates):
            return None

        pos_n = len(self.positive_templates)
        pair = (all_vecs[:pos_n], all_vecs[pos_n:])
        with self._lock:
            if self._template_vectors is None:
                self._template_vectors = pair
            return self._template_vectors

    def score_text(self, text: str) -> Dict[str, Any]:
        t0 = time.monotonic()
        clean = _clean_text_for_match(text)
        if not clean:
            return {"ok": False, "direct_sim": 0.0, "third_person_sim": 0.0, "delta": 0.0, "latency_ms": 0.0, "error": "empty"}
        if self._embed_fn is None and self._is_circuit_open(t0):
            return {"ok": False, "direct_sim": 0.0, "third_person_sim": 0.0, "delta": 0.0, "latency_ms": 0.0, "error": "circuit_open"}

        templates = self._ensure_templates()
        if not templates:
            return {
                "ok": False,
                "direct_sim": 0.0,
                "third_person_sim": 0.0,
                "delta": 0.0,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
                "error": "ollama_unavailable",
            }
        vec = self._embed_single(clean)
        if not vec:
            return {
                "ok": False,
                "direct_sim": 0.0,
                "third_person_sim": 0.0,
                "delta": 0.0,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
                "error": "embed_failed",
            }

        pos_vecs, neg_vecs = templates
        pos_sim = max(_cosine_similarity(vec, pv) for pv in pos_vecs)
        neg_sim = max(_cosine_similarity(vec, nv) for nv in neg_vecs)
        delta = pos_sim - neg_sim
        return {
            "ok": True,
            "direct_sim": round(pos_sim, 4),
            "third_person_sim": round(neg_sim, 4),
            "delta": round(delta, 4),
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "error": "",
        }


_DEFAULT_SEMANTIC_FUNNEL = OllamaSemanticFunnel()


# ---------------------------------------------------------------------------
# 2. 零成本本地信号提取（A13 + C12 + S05）
# ---------------------------------------------------------------------------

class LocalOnnxIncompleteDetector:
    """可选本地 ONNX 未说完话句检测钩子；未提供模型或未安装 onnxruntime 时返回 None 无缝回退纯 Python 规则。"""

    def __init__(self, model_path: str = "") -> None:
        self.model_path = str(model_path or "").strip()
        self._session: Any = None
        self._load_failed: bool = False
        self._lock = threading.Lock()

    def _ensure_session(self) -> Any:
        if not self.model_path or self._load_failed:
            return None
        with self._lock:
            if self._session is not None or self._load_failed:
                return self._session
            if not os.path.isfile(self.model_path):
                self._load_failed = True
                return None
            try:
                import onnxruntime as ort  # type: ignore
                self._session = ort.InferenceSession(self.model_path, providers=["CPUExecutionProvider"])
            except Exception:
                self._load_failed = True
                self._session = None
            return self._session

    def __call__(self, text: str) -> Optional[bool]:
        sess = self._ensure_session()
        if sess is None:
            return None
        try:
            inp = sess.get_inputs()[0]
            out = sess.run(None, {inp.name: [[str(text or "")]]})
            if out and len(out[0]) > 0:
                val = out[0][0]
                if isinstance(val, (list, tuple)):
                    return float(val[-1]) >= 0.5
                return bool(float(val) >= 0.5)
        except Exception:
            return None
        return None


def detect_conversation_closed(text: str) -> Tuple[bool, List[str]]:
    """检测文本是否明确表示话题已结束/收尾。"""
    clean = _clean_text_for_match(text)
    if not clean:
        return False, []
    # 如果包含实质性问号/疑问追问，通常不是收尾
    if any(q in clean for q in ("?", "？", "怎么", "为什么", "啥意思", "帮我")):
        return False, []
    low = clean.lower()
    compact = _PUNCT_STRIP_RE.sub("", low)
    hits: List[str] = []
    for pat in CONVERSATION_CLOSED_PATTERNS:
        p_low = pat.lower()
        p_compact = _PUNCT_STRIP_RE.sub("", p_low)
        if p_low in low or (p_compact and p_compact in compact):
            hits.append(pat)
    if not hits:
        return False, []
    # 避免把很长的故事段落里的某个词误判为收尾：要么整句较短，要么收尾词出现在后半句
    if len(compact) <= 24:
        return True, hits
    tail = compact[-14:]
    if any(_PUNCT_STRIP_RE.sub("", h.lower()) in tail for h in hits):
        return True, hits
    return False, []


def detect_incomplete_utterance(
    text: str,
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
    *,
    incomplete_detector: Optional[Callable[[str], Optional[bool]]] = None,
) -> Tuple[bool, str]:
    """毫秒级判断语句是否“话说一半没打完”（支持可选 ONNX/自定义钩子覆盖）。"""
    clean = _clean_text_for_match(text)
    if not clean:
        return False, ""

    if incomplete_detector is not None:
        try:
            hook_res = incomplete_detector(clean)
            if hook_res is not None:
                return bool(hook_res), ("onnx_hook" if hook_res else "")
        except Exception:
            pass

    # 1. 未闭合括号/引号（先去掉 [图片]/[表情] 这类合法占位符）
    without_placeholders = _PLACEHOLDER_TOKEN_RE.sub("", clean)
    for opener, closer in (("（", "）"), ("(", ")"), ("「", "」"), ("【", "】"), ("《", "》"), ("“", "”")):
        if without_placeholders.count(opener) > without_placeholders.count(closer):
            return True, f"unclosed_{opener}"
    if without_placeholders.count('"') % 2 == 1 and len(without_placeholders) >= 2:
        return True, "unclosed_quote"

    # 2. 末尾逗号、顿号、冒号、省略号、破折号（注意：波浪号 ~ 属于可爱语气词，不算未说完）
    if _TRAILING_INCOMPLETE_PUNCT_RE.search(clean):
        return True, "trailing_punctuation"

    # 剥离末尾空白及非句末标点后检查连接词与短起手词
    no_at = _AT_TEXT_RE.sub(" ", clean)
    no_at = re.sub(r"\s+", " ", no_at).strip()
    no_name = _strip_bot_names(no_at, bot_names).strip(" ，,、：:。.!！?？~～")
    core_for_conj = no_at.strip(" ")

    # 3. 极短纯起手开场白（如“对了”“话说”“等等”“小汐等等”）
    if no_name in INCOMPLETE_SHORT_OPENERS or no_at.strip(" ，,、：:~～") in INCOMPLETE_SHORT_OPENERS:
        return True, "short_opener"

    # 4. 末尾拖尾连接词 / 转折词（如“但是”“然后”“而且”“就是”“我刚想说”）
    if not core_for_conj.endswith(("？", "?", "！", "!", "。", "~", "～")):
        for conj in INCOMPLETE_TRAILING_CONJUNCTIONS:
            if core_for_conj.endswith(conj):
                return True, f"trailing_conjunction:{conj}"

    return False, ""


def _is_substantive_reply_text(text: str) -> bool:
    norm = _normalize_for_similarity(text)
    if not norm:
        return False
    if norm in _NON_SUBSTANTIVE_ANSWERS:
        return False
    return len(norm) >= 6


def _looks_like_question(text: str) -> bool:
    clean = _clean_text_for_match(text)
    if not clean:
        return False
    if "?" in clean or "？" in clean:
        return True
    return any(
        kw in clean
        for kw in ("怎么", "咋办", "咋弄", "为什么", "为啥", "哪里", "哪个", "多少", "谁知道", "请问", "能不能", "行不行", "可以吗", "有没有", "帮我")
    )


def detect_hostility_to_bot(
    norm_batch: Sequence[Dict[str, Any]],
    *,
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
    in_active_followup: bool = False,
) -> Dict[str, Any]:
    """C12: 0-LLM 轻量化检测针对机器人的明显挑衅/辱骂，供情绪引擎按成员隔离。"""
    names_low = tuple(str(n).strip().lower() for n in (bot_names or ()) if str(n).strip())
    bot_generic_refs = ("bot", "机器人", "人机", "ai")

    best_score = 0.0
    hits: List[str] = []
    target_uid = ""

    for msg in norm_batch:
        if msg["is_bot"]:
            continue
        low = msg["low_text"]
        if not low:
            continue

        msg_hits_strong = [w for w in HOSTILITY_STRONG_MARKERS if w in low]
        msg_hits_mild = [w for w in HOSTILITY_MILD_MARKERS if w in low and not any(w in s for s in msg_hits_strong)]
        if not msg_hits_strong and not msg_hits_mild:
            continue

        mentions_bot = msg["at_bot"] or any(nm in low for nm in names_low) or any(r in low for r in bot_generic_refs)
        addressed_second_person = ("你" in low) and (msg["at_bot"] or mentions_bot or in_active_followup) and not msg["at_other"]
        directed_at_bot = bool((mentions_bot or addressed_second_person) and not msg["at_other"])
        if not directed_at_bot:
            continue

        score = min(1.0, 0.55 * len(msg_hits_strong) + 0.30 * len(msg_hits_mild))
        if msg["at_bot"]:
            score = min(1.0, score + 0.2)
        if score > best_score:
            best_score = score
            target_uid = msg["user_id"]
        for w in msg_hits_strong + msg_hits_mild:
            if w not in hits:
                hits.append(w)

    return {
        "hostility_to_bot": bool(best_score >= 0.45),
        "hostility_score": round(best_score, 3),
        "hostility_hits": hits,
        "hostility_user_id": target_uid,
    }


def extract_local_signals(
    batch_msgs: Sequence[Any],
    recent_msgs: Optional[Sequence[Any]] = None,
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
    *,
    other_bot_names: Sequence[str] = DEFAULT_OTHER_BOT_NAMES,
    in_active_followup: bool = False,
    incomplete_detector: Optional[Callable[[str], Optional[bool]]] = None,
) -> Dict[str, Any]:
    """零 LLM 成本本地信号提取器（严格只对 batch_msgs 做激活触发，recent_msgs 仅作背景抑制）。"""
    norm_batch = [_normalize_msg(m, bot_names=bot_names, bot_uin=bot_uin) for m in (batch_msgs or ())]
    norm_recent = [_normalize_msg(m, bot_names=bot_names, bot_uin=bot_uin) for m in (recent_msgs or ())]
    names_low = tuple(str(n).strip().lower() for n in (bot_names or ()) if str(n).strip())
    other_low = tuple(str(n).strip().lower() for n in (other_bot_names or ()) if str(n).strip())

    # --- 1. 仅针对当前 batch_msgs 的激活与称呼检测（防历史提及重复激活） ---
    direct_at_bot = any(m["at_bot"] for m in norm_batch)
    at_someone_else = any(m["at_other"] for m in norm_batch) and not direct_at_bot

    bot_name_mentioned = False
    other_bot_mentioned = False
    third_person_hits: List[str] = []
    strong_direct_hits: List[str] = []
    direct_address_hits: List[str] = []

    for m in norm_batch:
        low = m["low_text"]
        if any(nm in low for nm in names_low):
            bot_name_mentioned = True
        if any(ob in low for ob in other_low):
            other_bot_mentioned = True
        for tp in THIRD_PERSON_MARKERS:
            if tp.lower() in low and tp not in third_person_hits:
                third_person_hits.append(tp)
        for dm in STRONG_DIRECT_ADDRESS_MARKERS:
            if dm.lower() in low:
                if dm not in strong_direct_hits:
                    strong_direct_hits.append(dm)
                if dm not in direct_address_hits:
                    direct_address_hits.append(dm)
        for qm in ("?", "？"):
            if qm in m["clean_text"] and qm not in direct_address_hits:
                direct_address_hits.append(qm)

    # 第三人称叙事 vs 直接呼唤判定：
    # 若出现第三人称标记，只有明确 @bot 或出现明确第二人称直接呼唤（含“你”或无“她”的直呼词）才覆盖第三人称判定
    unambiguous_second_person = False
    for m in norm_batch:
        low = m["low_text"]
        if m["at_bot"]:
            unambiguous_second_person = True
            break
        has_you = "你" in low
        has_she = ("她" in low) or ("那只" in low) or ("那条" in low) or ("那个bot" in low)
        if has_you and any(dm.lower() in low for dm in STRONG_DIRECT_ADDRESS_MARKERS):
            unambiguous_second_person = True
            break
        if (not has_she) and any(
            kw in low for kw in ("在吗", "在不在", "帮我", "帮忙", "帮个忙", "快出来", "出来玩", "出来冒泡", "吃了吗", "睡了吗", "醒了吗", "叫你呢")
        ):
            unambiguous_second_person = True
            break

    third_person_mention = bool(third_person_hits and not direct_at_bot and not unambiguous_second_person)
    direct_address = bool(
        (not third_person_mention)
        and (
            strong_direct_hits
            or (direct_address_hits and (direct_at_bot or bot_name_mentioned))
        )
    )

    # 群友叫了姐妹 bot 且没有叫小汐
    talking_to_other_bot = bool(other_bot_mentioned and not direct_at_bot and not bot_name_mentioned)

    # --- 2. already_answered：有人已在提问后给出实质性回复 ---
    already_answered = False
    # 情况 A：当前合批中前有提问，后有其他群友/姐妹 Bot 给出实质回复
    question_idx = -1
    question_uid = ""
    for idx, m in enumerate(norm_batch):
        if _looks_like_question(m["clean_text"]):
            question_idx = idx
            question_uid = m["user_id"]
            break
    if question_idx >= 0 and question_idx < len(norm_batch) - 1:
        for later in norm_batch[question_idx + 1:]:
            if later["is_bot"]:
                continue
            diff_speaker = (not question_uid) or (later["user_id"] != question_uid)
            if diff_speaker and _is_substantive_reply_text(later["clean_text"]):
                already_answered = True
                break
    # 情况 B：历史记录最近几条里有人提问，而当前合批里已有非本 bot 的其他人给出了实质回复（避免对旧历史/同人连发/主人追问误判）
    if not already_answered and norm_recent and norm_batch:
        recent_tail_q = norm_recent[-4:]
        q_uid = ""
        q_nick = ""
        has_unanswered_recent_q = False
        for m in recent_tail_q:
            if m["is_bot"]:
                # 若小汐自己刚刚已回过话，之前的旧问句自动清零，避免把后续跟小汐的对话误杀成 already_answered
                has_unanswered_recent_q = False
                q_uid = ""
                q_nick = ""
            elif _looks_like_question(m["clean_text"]):
                q_uid = m["user_id"]
                q_nick = m["nickname"]
                has_unanswered_recent_q = True
        if has_unanswered_recent_q and (q_uid or q_nick):
            for cur_m in norm_batch:
                if cur_m["is_bot"] or cur_m["at_bot"] or cur_m["is_master"] or _looks_like_question(cur_m["clean_text"]):
                    continue
                same_speaker = (
                    (bool(q_uid) and bool(cur_m["user_id"]) and cur_m["user_id"] == q_uid)
                    or (bool(q_nick) and bool(cur_m["nickname"]) and cur_m["nickname"] == q_nick)
                )
                if (not same_speaker) and _is_substantive_reply_text(cur_m["clean_text"]):
                    already_answered = True
                    break

    # --- 3. conversation_closed：最新消息出现明确收尾 ---
    closed_markers: List[str] = []
    conversation_closed = False
    if norm_batch:
        tail_closed, tail_hits = detect_conversation_closed(norm_batch[-1]["clean_text"])
        if tail_closed:
            conversation_closed = True
            closed_markers = tail_hits

    # --- 4. others_talking：>=2 名人类在未点名小汐的情况下活跃互聊 ---
    others_talking = False
    if not direct_at_bot and not (bot_name_mentioned and direct_address):
        window_msgs = [m for m in (norm_recent[-8:] + norm_batch) if not m["is_bot"]]
        speakers = [m["user_id"] or m["nickname"] for m in window_msgs if (m["user_id"] or m["nickname"])]
        distinct_humans = set(speakers)
        alternations = sum(1 for i in range(1, len(speakers)) if speakers[i] != speakers[i - 1])
        # 最近 4 条内没有任何一条提到小汐
        recent_tail = window_msgs[-4:]
        tail_mentions_bot = any(
            m["at_bot"] or any(nm in m["low_text"] for nm in names_low)
            for m in recent_tail
        )
        if len(distinct_humans) >= 2 and len(window_msgs) >= 3 and alternations >= 2 and not tail_mentions_bot:
            others_talking = True

    # --- 5. repetition / spam_sticker_fingerprint：重复表情包哈希或复读刷屏 ---
    all_window = norm_recent[-10:] + norm_batch
    fp_counts: Dict[str, int] = {}
    for m in all_window:
        for fp in m["media_fps"]:
            fp_counts[fp] = fp_counts.get(fp, 0) + 1
    spam_fps = [fp for fp, cnt in fp_counts.items() if cnt >= 2]
    all_batch_stickers = bool(norm_batch) and all(m["is_sticker_only"] for m in norm_batch) and not direct_at_bot
    recent_sticker_streak = 0
    for m in reversed(all_window):
        if m["is_sticker_only"]:
            recent_sticker_streak += 1
        else:
            break
    spam_sticker_fingerprint = bool(spam_fps or (all_batch_stickers and recent_sticker_streak >= 2))

    # 文本复读检测
    norm_texts_window = [_normalize_for_similarity(m["clean_text"]) for m in all_window if _normalize_for_similarity(m["clean_text"])]
    batch_norm_texts = [_normalize_for_similarity(m["clean_text"]) for m in norm_batch if _normalize_for_similarity(m["clean_text"])]
    text_counts: Dict[str, int] = {}
    for nt in norm_texts_window:
        text_counts[nt] = text_counts.get(nt, 0) + 1
    repeated_text_hit = any(text_counts.get(bt, 0) >= 2 for bt in batch_norm_texts) and not direct_at_bot
    repetition = bool(repeated_text_hit or spam_sticker_fingerprint)

    # --- 6. incomplete_utterance：检查合批末尾是否话没说完 ---
    incomplete_utterance = False
    incomplete_reason = ""
    if norm_batch:
        last_msg = norm_batch[-1]
        if not last_msg["is_sticker_only"]:
            incomplete_utterance, incomplete_reason = detect_incomplete_utterance(
                last_msg["clean_text"],
                bot_names=bot_names,
                incomplete_detector=incomplete_detector,
            )

    # --- 7. C12 hostility_to_bot ---
    hostility_info = detect_hostility_to_bot(
        norm_batch,
        bot_names=bot_names,
        in_active_followup=in_active_followup,
    )

    is_master_present = any(m["is_master"] for m in norm_batch)
    primary_uid = next((m["user_id"] for m in reversed(norm_batch) if m["user_id"]), "")

    return {
        "direct_at_bot": direct_at_bot,
        "at_someone_else": at_someone_else,
        "bot_name_mentioned": bot_name_mentioned,
        "talking_to_other_bot": talking_to_other_bot,
        "direct_address": direct_address,
        "direct_address_hits": direct_address_hits,
        "strong_direct_hits": strong_direct_hits,
        "third_person_mention": third_person_mention,
        "third_person_hits": third_person_hits,
        "already_answered": already_answered,
        "conversation_closed": conversation_closed,
        "closed_markers": closed_markers,
        "others_talking": others_talking,
        "repetition": repetition,
        "spam_sticker_fingerprint": spam_sticker_fingerprint,
        "spam_fingerprints": spam_fps,
        "all_batch_stickers": all_batch_stickers,
        "incomplete_utterance": incomplete_utterance,
        "incomplete_reason": incomplete_reason,
        "hostility_to_bot": hostility_info["hostility_to_bot"],
        "hostility_score": hostility_info["hostility_score"],
        "hostility_hits": hostility_info["hostility_hits"],
        "hostility_user_id": hostility_info["hostility_user_id"],
        "is_master_in_batch": is_master_present,
        "primary_user_id": primary_uid,
        "batch_size": len(norm_batch),
    }


# ---------------------------------------------------------------------------
# 3. 拟人呼吸防抖 + 触发引用锚点 + 群级节流/回滚控制器（S05）
# ---------------------------------------------------------------------------

def compute_breath_debounce_sec(
    base_min: float = 3.0,
    base_max: float = 8.0,
    incomplete: bool = False,
    *,
    extend_min: float = 3.0,
    extend_max: float = 5.5,
    max_cap: float = 14.0,
    rng: Optional[random.Random] = None,
) -> float:
    """拟人呼吸感随机防抖延迟（未说完话时平滑延长合批窗口并有安全上限）。"""
    lo = max(0.2, float(base_min))
    hi = max(lo, float(base_max))
    gen = rng if rng is not None else random
    # 使用 triangular 分布让大多数停顿落在中间舒适区，同时保留自然抖动
    mode = lo + (hi - lo) * 0.42
    base_delay = gen.triangular(lo, hi, mode)
    if not incomplete:
        return round(min(base_delay, max(hi, max_cap)), 3)
    ext_lo = max(0.5, float(extend_min))
    ext_hi = max(ext_lo, float(extend_max))
    ext = gen.triangular(ext_lo, ext_hi, (ext_lo + ext_hi) * 0.5)
    cap = max(hi + ext_lo, float(max_cap))
    return round(min(cap, base_delay + ext), 3)


def pick_trigger_message_id(
    batch_msgs: Sequence[Any],
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
) -> str:
    """合批后挑选真正触发小汐的消息 ID 作为引用锚点（拒绝盲目引用最后一条灌水）。

    优先级：
    1. 明确 @小汐 / 引用回复小汐 的消息（若多条则优先有实质文字的那条）；
    2. 含小汐称呼且直接搭话的消息（排除第三人称提及）；
    3. 含小汐称呼的消息；
    4. 合批中第一条有实质内容的消息；
    5. 兜底返回第一条带有效 msg_id 的消息。
    """
    norm_batch = [_normalize_msg(m, bot_names=bot_names, bot_uin=bot_uin) for m in (batch_msgs or ())]
    with_id = [m for m in norm_batch if m["msg_id"]]
    if not with_id:
        return ""

    names_low = tuple(str(n).strip().lower() for n in (bot_names or ()) if str(n).strip())

    # Tier 1: 直接 @bot / 引用回复 bot
    at_hits = [m for m in with_id if m["at_bot"]]
    if at_hits:
        substantive_at = [m for m in at_hits if len(_normalize_for_similarity(m["clean_no_at"])) >= 2]
        return (substantive_at[0] if substantive_at else at_hits[0])["msg_id"]

    # Tier 2: 喊小汐名字 + 直接搭话（排除第三人称）
    direct_name_hits: List[Dict[str, Any]] = []
    any_name_hits: List[Dict[str, Any]] = []
    for m in with_id:
        low = m["low_text"]
        if any(nm in low for nm in names_low) and not m["at_other"]:
            any_name_hits.append(m)
            has_tp = any(tp.lower() in low for tp in THIRD_PERSON_MARKERS)
            has_direct = any(dm.lower() in low for dm in DIRECT_ADDRESS_MARKERS)
            if has_direct and not has_tp:
                direct_name_hits.append(m)
    if direct_name_hits:
        return direct_name_hits[0]["msg_id"]

    # Tier 3: 含小汐称呼（非 @他人）
    if any_name_hits:
        return any_name_hits[0]["msg_id"]

    # Tier 4: 第一条有实质文本内容的消息
    for m in with_id:
        if not m["is_sticker_only"] and len(_normalize_for_similarity(m["clean_text"])) >= 2:
            return m["msg_id"]

    return with_id[0]["msg_id"]


@dataclass
class SlotToken:
    """冷却与主动预算预占令牌；若生成取消/超时/被 precheck 拦截可完整回滚。"""

    token_id: str
    group_id: str
    user_id: str
    is_proactive: bool
    ts: float
    allowed: bool
    reason: str = "ok"
    prev_last_reply_ts: float = 0.0
    committed: bool = False
    rolled_back: bool = False


class GroupAttentionGovernor:
    """按群隔离的注意力节流器：15 分钟主动密度上限 + 发言后疲劳阈值抬升 + 单用户防垄断 + 槽位回滚。"""

    def __init__(
        self,
        *,
        proactive_window_sec: float = 900.0,
        proactive_max_per_window: int = 2,
        fatigue_window_sec: float = 120.0,
        fatigue_bump: float = 0.16,
        min_reply_cooldown_sec: float = 6.0,
        user_monopoly_window_sec: float = 300.0,
        user_monopoly_max_replies: int = 3,
        user_monopoly_bump: float = 0.22,
        exempt_master_monopoly: bool = True,
    ) -> None:
        self.proactive_window_sec = max(10.0, float(proactive_window_sec))
        self.proactive_max_per_window = max(0, int(proactive_max_per_window))
        self.fatigue_window_sec = max(5.0, float(fatigue_window_sec))
        self.fatigue_bump = max(0.0, float(fatigue_bump))
        self.min_reply_cooldown_sec = max(0.0, float(min_reply_cooldown_sec))
        self.user_monopoly_window_sec = max(10.0, float(user_monopoly_window_sec))
        self.user_monopoly_max_replies = max(1, int(user_monopoly_max_replies))
        self.user_monopoly_bump = max(0.0, float(user_monopoly_bump))
        self.exempt_master_monopoly = bool(exempt_master_monopoly)

        self._lock = threading.RLock()
        self._groups: Dict[str, Dict[str, Any]] = {}
        self._tokens: Dict[str, SlotToken] = {}

    def _get_group_locked(self, gid: str) -> Dict[str, Any]:
        st = self._groups.get(gid)
        if st is None:
            st = {
                "last_reply_ts": 0.0,
                "proactive_records": [],  # List[Tuple[float, str]]  (ts, token_id)
                "user_records": [],       # List[Tuple[float, str, str]]  (ts, user_id, token_id)
            }
            self._groups[gid] = st
        return st

    def _prune_locked(self, st: Dict[str, Any], now: float) -> None:
        p_cut = now - self.proactive_window_sec
        u_cut = now - self.user_monopoly_window_sec
        st["proactive_records"] = [r for r in st["proactive_records"] if r[0] >= p_cut]
        st["user_records"] = [r for r in st["user_records"] if r[0] >= u_cut]

    def can_proactive_reply(
        self,
        group_id: Union[int, str],
        *,
        max_per_window: Optional[int] = None,
        now: Optional[float] = None,
    ) -> Tuple[bool, str]:
        ts = float(now if now is not None else time.time())
        gid = str(group_id)
        cap = self.proactive_max_per_window if max_per_window is None else max(0, int(max_per_window))
        with self._lock:
            st = self._get_group_locked(gid)
            self._prune_locked(st, ts)
            if len(st["proactive_records"]) >= cap:
                return False, f"proactive_density_cap:{len(st['proactive_records'])}/{cap}"
            if self.min_reply_cooldown_sec > 0 and st["last_reply_ts"] > 0:
                if (ts - st["last_reply_ts"]) < self.min_reply_cooldown_sec:
                    return False, "group_min_cooldown"
            return True, "ok"

    def get_threshold_adjustment(
        self,
        group_id: Union[int, str],
        *,
        user_id: str = "",
        is_master: bool = False,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        ts = float(now if now is not None else time.time())
        gid = str(group_id)
        uid = str(user_id or "").strip()
        with self._lock:
            st = self._get_group_locked(gid)
            self._prune_locked(st, ts)
            # 1. 发言后疲劳阈值抬升（线性衰减）
            fatigue = 0.0
            if st["last_reply_ts"] > 0:
                elapsed = max(0.0, ts - st["last_reply_ts"])
                if elapsed < self.fatigue_window_sec:
                    fatigue = self.fatigue_bump * (1.0 - elapsed / self.fatigue_window_sec)
            # 2. 单用户注意力防垄断惩罚
            user_penalty = 0.0
            user_recent_count = 0
            if uid and not (is_master and self.exempt_master_monopoly):
                user_recent_count = sum(1 for _, u, _ in st["user_records"] if u == uid)
                if user_recent_count >= self.user_monopoly_max_replies:
                    overflow = user_recent_count - self.user_monopoly_max_replies + 1
                    user_penalty = min(0.40, self.user_monopoly_bump * overflow)
            return {
                "fatigue_bump": round(fatigue, 4),
                "user_monopoly_bump": round(user_penalty, 4),
                "total_bump": round(fatigue + user_penalty, 4),
                "proactive_used": len(st["proactive_records"]),
                "proactive_cap": self.proactive_max_per_window,
                "user_recent_replies": user_recent_count,
                "last_reply_ts": st["last_reply_ts"],
            }

    def reserve_slot(
        self,
        group_id: Union[int, str],
        *,
        user_id: str = "",
        is_proactive: bool = False,
        max_per_window: Optional[int] = None,
        now: Optional[float] = None,
    ) -> SlotToken:
        """预占一次发言槽位，返回可用于 rollback_slot 的令牌。"""
        ts = float(now if now is not None else time.time())
        gid = str(group_id)
        uid = str(user_id or "").strip()
        cap = self.proactive_max_per_window if max_per_window is None else max(0, int(max_per_window))

        with self._lock:
            st = self._get_group_locked(gid)
            self._prune_locked(st, ts)
            prev_last = float(st["last_reply_ts"])

            if is_proactive and len(st["proactive_records"]) >= cap:
                return SlotToken(
                    token_id="",
                    group_id=gid,
                    user_id=uid,
                    is_proactive=True,
                    ts=ts,
                    allowed=False,
                    reason=f"proactive_density_cap:{len(st['proactive_records'])}/{cap}",
                    prev_last_reply_ts=prev_last,
                )

            tid = uuid.uuid4().hex[:16]
            st["last_reply_ts"] = max(prev_last, ts)
            if is_proactive:
                st["proactive_records"].append((ts, tid))
            if uid:
                st["user_records"].append((ts, uid, tid))

            tok = SlotToken(
                token_id=tid,
                group_id=gid,
                user_id=uid,
                is_proactive=bool(is_proactive),
                ts=ts,
                allowed=True,
                reason="reserved",
                prev_last_reply_ts=prev_last,
            )
            self._tokens[tid] = tok
            # 控制令牌表体积，防长时间运行内存增长
            if len(self._tokens) > 2048:
                cutoff = ts - max(self.proactive_window_sec, 1800.0)
                stale = [k for k, v in self._tokens.items() if v.ts < cutoff]
                for k in stale:
                    self._tokens.pop(k, None)
            return tok

    def commit_slot(self, token: Union[SlotToken, str]) -> bool:
        tid = token.token_id if isinstance(token, SlotToken) else str(token or "")
        if not tid:
            return False
        with self._lock:
            tok = self._tokens.get(tid)
            if tok is None or tok.rolled_back:
                return False
            tok.committed = True
            return True

    def rollback_slot(self, token: Union[SlotToken, str]) -> bool:
        """回滚一次预占槽位（生成取消/超时/precheck drop 时恢复入场前的冷却与主动预算）。"""
        tid = token.token_id if isinstance(token, SlotToken) else str(token or "")
        if not tid:
            return False
        with self._lock:
            tok = self._tokens.get(tid)
            if tok is None or tok.rolled_back or tok.committed or not tok.allowed:
                return False
            st = self._get_group_locked(tok.group_id)
            st["proactive_records"] = [r for r in st["proactive_records"] if r[1] != tid]
            st["user_records"] = [r for r in st["user_records"] if r[2] != tid]
            # 仅当当前 last_reply_ts 仍对应本次预占时，才恢复为入场前的时间戳
            if abs(float(st["last_reply_ts"]) - tok.ts) < 1e-6:
                other_ts = [r[0] for r in st["proactive_records"]] + [r[0] for r in st["user_records"]]
                st["last_reply_ts"] = max([tok.prev_last_reply_ts] + other_ts)
            tok.rolled_back = True
            return True

    def get_group_state(self, group_id: Union[int, str], now: Optional[float] = None) -> Dict[str, Any]:
        ts = float(now if now is not None else time.time())
        gid = str(group_id)
        with self._lock:
            st = self._get_group_locked(gid)
            self._prune_locked(st, ts)
            return {
                "group_id": gid,
                "last_reply_ts": st["last_reply_ts"],
                "proactive_used": len(st["proactive_records"]),
                "proactive_cap": self.proactive_max_per_window,
                "user_recent_total": len(st["user_records"]),
            }


# ---------------------------------------------------------------------------
# 5. 匿名 SQLite 决策追踪库 gate_trace.db（A10）
# ---------------------------------------------------------------------------

def anonymize_id(raw: Any, salt: str = "xiaoxi-gate-v1") -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    return hashlib.sha256(f"{salt}:u:{s}".encode("utf-8")).hexdigest()[:16]


def anonymize_content(text: str, salt: str = "xiaoxi-gate-v1") -> Tuple[str, int]:
    s = str(text or "")
    h = hashlib.sha256(f"{salt}:c:{s}".encode("utf-8")).hexdigest()[:16] if s else ""
    return h, len(s)


def _sanitize_trace_reason(reason: str) -> str:
    """只保留简洁 ASCII/短中文分类标签，避免意外带入任何用户原话。"""
    s = re.sub(r"\s+", "_", str(reason or "").strip())
    return s[:64]


class GateTraceStore:
    """匿名化门控决策追踪存储（SQLite WAL + 自动清理 >3 天过期数据，严禁落盘明文）。"""

    _SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS gate_traces (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        group_id TEXT NOT NULL,
        user_hash TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        content_len INTEGER NOT NULL,
        stage TEXT NOT NULL,
        decision TEXT NOT NULL,
        score REAL NOT NULL,
        reason TEXT NOT NULL,
        latency_ms REAL NOT NULL,
        shadow_mode INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_gate_traces_ts ON gate_traces(ts);
    CREATE INDEX IF NOT EXISTS idx_gate_traces_group_ts ON gate_traces(group_id, ts);
    CREATE INDEX IF NOT EXISTS idx_gate_traces_stage ON gate_traces(stage, ts);
    """

    def __init__(
        self,
        db_path: Optional[str] = None,
        *,
        memory_home: Optional[str] = None,
        retention_days: float = 3.0,
        salt: str = "xiaoxi-gate-v1",
    ) -> None:
        if db_path and str(db_path).strip():
            self.db_path = str(db_path).strip()
        else:
            mh = _resolve_memory_home(memory_home)
            self.db_path = os.path.join(mh, "gate_trace.db")
        self.retention_days = max(0.01, float(retention_days))
        self.salt = str(salt or "xiaoxi-gate-v1")
        self._lock = threading.RLock()
        self._last_prune_ts: float = 0.0
        self._writes_since_prune: int = 0
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=3.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=3000;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with contextlib.closing(self._connect()) as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.executescript(self._SCHEMA_SQL)
                conn.commit()
            self.prune_old_traces()

    def prune_old_traces(self, max_age_days: Optional[float] = None, now: Optional[float] = None) -> int:
        days = self.retention_days if max_age_days is None else max(0.0, float(max_age_days))
        ts_now = float(now if now is not None else time.time())
        cutoff = ts_now - days * 86400.0
        with self._lock:
            with contextlib.closing(self._connect()) as conn:
                cur = conn.execute("DELETE FROM gate_traces WHERE ts < ?", (cutoff,))
                conn.commit()
                self._last_prune_ts = ts_now
                self._writes_since_prune = 0
                return int(cur.rowcount or 0)

    def record_trace(
        self,
        *,
        group_id: Union[int, str],
        user_id: Any = "",
        content: str = "",
        stage: str = "stage1_rules",
        decision: str = "silence",
        score: float = 0.0,
        reason: str = "",
        latency_ms: float = 0.0,
        shadow_mode: bool = False,
        ts: Optional[float] = None,
        user_hash: Optional[str] = None,
        content_hash: Optional[str] = None,
        content_len: Optional[int] = None,
    ) -> bool:
        now_ts = float(ts if ts is not None else time.time())
        u_hash = str(user_hash) if user_hash is not None else anonymize_id(user_id, salt=self.salt)
        if content_hash is not None and content_len is not None:
            c_hash, c_len = str(content_hash), int(content_len)
        else:
            c_hash, c_len = anonymize_content(content, salt=self.salt)
        safe_reason = _sanitize_trace_reason(reason)

        try:
            with self._lock:
                with contextlib.closing(self._connect()) as conn:
                    conn.execute(
                        """
                        INSERT INTO gate_traces
                        (ts, group_id, user_hash, content_hash, content_len, stage, decision, score, reason, latency_ms, shadow_mode)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            now_ts,
                            str(group_id or ""),
                            u_hash,
                            c_hash,
                            int(c_len),
                            str(stage or "stage1_rules")[:32],
                            str(decision or "silence")[:24],
                            round(float(score), 4),
                            safe_reason,
                            round(float(latency_ms), 2),
                            1 if shadow_mode else 0,
                        ),
                    )
                    conn.commit()
                self._writes_since_prune += 1
                if self._writes_since_prune >= 64 or (now_ts - self._last_prune_ts) >= 600.0:
                    self.prune_old_traces(now=now_ts)
            return True
        except Exception:
            return False

    def query_traces(
        self,
        *,
        limit: int = 100,
        group_id: Union[int, str] = "",
        stage: str = "",
    ) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 100), 2000))
        clauses: List[str] = []
        params: List[Any] = []
        if str(group_id or "").strip():
            clauses.append("group_id = ?")
            params.append(str(group_id).strip())
        if str(stage or "").strip():
            clauses.append("stage = ?")
            params.append(str(stage).strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT ts, group_id, user_hash, content_hash, content_len,
                   stage, decision, score, reason, latency_ms, shadow_mode
            FROM gate_traces
            {where_sql}
            ORDER BY ts DESC, id DESC
            LIMIT ?
        """
        params.append(lim)
        with self._lock:
            with contextlib.closing(self._connect()) as conn:
                rows = conn.execute(sql, params).fetchall()
        return [
            {
                "ts": float(r["ts"]),
                "group_id": str(r["group_id"]),
                "user_hash": str(r["user_hash"]),
                "content_hash": str(r["content_hash"]),
                "content_len": int(r["content_len"]),
                "stage": str(r["stage"]),
                "decision": str(r["decision"]),
                "score": float(r["score"]),
                "reason": str(r["reason"]),
                "latency_ms": float(r["latency_ms"]),
                "shadow_mode": bool(r["shadow_mode"]),
            }
            for r in rows
        ]

    def get_trace_stats(self, group_id: Union[int, str] = "") -> Dict[str, Any]:
        gid = str(group_id or "").strip()
        where_sql = "WHERE group_id = ?" if gid else ""
        params = [gid] if gid else []
        with self._lock:
            with contextlib.closing(self._connect()) as conn:
                summary = conn.execute(
                    f"""
                    SELECT COUNT(*) AS total,
                           AVG(latency_ms) AS avg_latency_ms,
                           SUM(CASE WHEN shadow_mode = 1 THEN 1 ELSE 0 END) AS shadow_count,
                           MIN(ts) AS oldest_ts,
                           MAX(ts) AS newest_ts
                    FROM gate_traces {where_sql}
                    """,
                    params,
                ).fetchone()
                dec_rows = conn.execute(
                    f"SELECT decision, COUNT(*) AS cnt FROM gate_traces {where_sql} GROUP BY decision",
                    params,
                ).fetchall()
                stg_rows = conn.execute(
                    f"SELECT stage, COUNT(*) AS cnt FROM gate_traces {where_sql} GROUP BY stage",
                    params,
                ).fetchall()
                jmode = conn.execute("PRAGMA journal_mode;").fetchone()
        return {
            "db_path": self.db_path,
            "journal_mode": str(jmode[0]).lower() if jmode else "",
            "total": int(summary["total"] or 0) if summary else 0,
            "shadow_count": int(summary["shadow_count"] or 0) if summary else 0,
            "avg_latency_ms": round(float(summary["avg_latency_ms"] or 0.0), 2) if summary else 0.0,
            "oldest_ts": float(summary["oldest_ts"]) if (summary and summary["oldest_ts"] is not None) else None,
            "newest_ts": float(summary["newest_ts"]) if (summary and summary["newest_ts"] is not None) else None,
            "by_decision": {str(r["decision"]): int(r["cnt"]) for r in dec_rows},
            "by_stage": {str(r["stage"]): int(r["cnt"]) for r in stg_rows},
        }


_TRACE_STORE_CACHE: Dict[str, GateTraceStore] = {}
_TRACE_CACHE_LOCK = threading.Lock()


def _get_trace_store(db_path: Optional[str] = None, memory_home: Optional[str] = None) -> GateTraceStore:
    target = str(db_path).strip() if (db_path and str(db_path).strip()) else os.path.join(_resolve_memory_home(memory_home), "gate_trace.db")
    abs_path = os.path.abspath(target)
    with _TRACE_CACHE_LOCK:
        st = _TRACE_STORE_CACHE.get(abs_path)
        if st is None:
            st = GateTraceStore(db_path=abs_path)
            _TRACE_STORE_CACHE[abs_path] = st
        return st


def record_trace(
    *,
    group_id: Union[int, str],
    user_id: Any = "",
    content: str = "",
    stage: str = "stage1_rules",
    decision: str = "silence",
    score: float = 0.0,
    reason: str = "",
    latency_ms: float = 0.0,
    shadow_mode: bool = False,
    ts: Optional[float] = None,
    db_path: Optional[str] = None,
    memory_home: Optional[str] = None,
) -> bool:
    return _get_trace_store(db_path=db_path, memory_home=memory_home).record_trace(
        group_id=group_id,
        user_id=user_id,
        content=content,
        stage=stage,
        decision=decision,
        score=score,
        reason=reason,
        latency_ms=latency_ms,
        shadow_mode=shadow_mode,
        ts=ts,
    )


def query_traces(
    limit: int = 100,
    group_id: Union[int, str] = "",
    stage: str = "",
    *,
    db_path: Optional[str] = None,
    memory_home: Optional[str] = None,
) -> List[Dict[str, Any]]:
    return _get_trace_store(db_path=db_path, memory_home=memory_home).query_traces(
        limit=limit,
        group_id=group_id,
        stage=stage,
    )


def get_trace_stats(
    *,
    group_id: Union[int, str] = "",
    db_path: Optional[str] = None,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    return _get_trace_store(db_path=db_path, memory_home=memory_home).get_trace_stats(group_id=group_id)


def prune_traces(
    max_age_days: float = 3.0,
    now: Optional[float] = None,
    *,
    db_path: Optional[str] = None,
    memory_home: Optional[str] = None,
) -> int:
    return _get_trace_store(db_path=db_path, memory_home=memory_home).prune_old_traces(
        max_age_days=max_age_days,
        now=now,
    )


# ---------------------------------------------------------------------------
# 核心均衡软评分评估入口（整合两级漏斗 + 信号 + 节流 + 追踪）
# ---------------------------------------------------------------------------

def evaluate_group_batch(
    batch_msgs: Sequence[Any],
    *,
    recent_msgs: Optional[Sequence[Any]] = None,
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
    other_bot_names: Sequence[str] = DEFAULT_OTHER_BOT_NAMES,
    group_id: Union[int, str] = "",
    governor: Optional[GroupAttentionGovernor] = None,
    policy: Optional[Dict[str, Any]] = None,
    shadow_mode: Optional[bool] = None,
    in_active_followup: bool = False,
    enable_semantic_funnel: bool = False,
    semantic_funnel: Optional[OllamaSemanticFunnel] = None,
    incomplete_detector: Optional[Callable[[str], Optional[bool]]] = None,
    trace_store: Optional[GateTraceStore] = None,
    base_wait_min: float = 3.0,
    base_wait_max: float = 8.0,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """均衡软评分评估当前合批消息，返回 {decision, score, reason, signals, trigger_msg_id, wait_extend_sec, shadow_only}。"""
    t0 = time.monotonic()
    pol = dict(policy or {})
    eff_shadow = bool(pol.get("shadow_mode", False)) if shadow_mode is None else bool(shadow_mode)
    eff_bot_names = pol["bot_names"] if "bot_names" in pol and isinstance(pol["bot_names"], (list, tuple)) else bot_names
    eff_enable_sem = bool(pol.get("enable_semantic_funnel", enable_semantic_funnel))
    act_threshold = float(pol.get("act_threshold", 0.55))

    trigger_msg_id = pick_trigger_message_id(batch_msgs, bot_names=eff_bot_names, bot_uin=bot_uin)
    signals = extract_local_signals(
        batch_msgs,
        recent_msgs=recent_msgs,
        bot_names=eff_bot_names,
        bot_uin=bot_uin,
        other_bot_names=other_bot_names,
        in_active_followup=in_active_followup,
        incomplete_detector=incomplete_detector,
    )

    if not batch_msgs or signals["batch_size"] == 0:
        return {
            "decision": "silence",
            "score": 0.0,
            "reason": "empty_batch",
            "signals": signals,
            "trigger_msg_id": "",
            "wait_extend_sec": 0.0,
            "shadow_only": eff_shadow,
        }

    # --- 均衡软评分（正向意图 vs 负向抑制） ---
    score = 0.05
    reasons: List[str] = []

    if signals["direct_at_bot"]:
        score += 0.85
        reasons.append("direct_at_bot")
    elif signals["bot_name_mentioned"]:
        score += 0.52
        reasons.append("bot_name_mentioned")

    if signals["direct_address"]:
        score += 0.30 if signals["strong_direct_hits"] else 0.18
        reasons.append("direct_address")

    if in_active_followup and not signals["at_someone_else"] and not signals["talking_to_other_bot"]:
        score += 0.44
        reasons.append("in_active_followup")

    if signals["is_master_in_batch"] and (signals["direct_at_bot"] or signals["bot_name_mentioned"] or in_active_followup):
        score += 0.15
        reasons.append("master_boost")

    # 负向抑制项
    if signals["at_someone_else"]:
        score -= 0.78
        reasons.append("at_someone_else")

    if signals["talking_to_other_bot"]:
        score -= 0.60
        reasons.append("talking_to_other_bot")

    if signals["third_person_mention"]:
        score -= 0.62
        reasons.append("third_person_mention")

    if signals["conversation_closed"]:
        score -= 0.65
        reasons.append("conversation_closed")

    if signals["already_answered"]:
        # 直接 @bot 仍保留一定回复权（除非下游 precheck 判纯重复），非 @ 软触发则果断退让
        score -= 0.30 if signals["direct_at_bot"] else 0.50
        reasons.append("already_answered")

    if signals["spam_sticker_fingerprint"] or signals["all_batch_stickers"]:
        score -= 0.60
        reasons.append("spam_sticker_fingerprint")
    elif signals["repetition"] and not (signals["is_master_in_batch"] and in_active_followup):
        score -= 0.45
        reasons.append("repetition")

    if signals["others_talking"] and not (signals["is_master_in_batch"] and in_active_followup):
        score -= 0.38
        reasons.append("others_talking")

    # --- 阶段二：可选本机 Ollama bge-m3 语义漏斗（仅灰区触发，0.8s 超时） ---
    stage = "stage1_rules"
    joined_batch_text = " ".join(
        _normalize_msg(m, bot_names=eff_bot_names, bot_uin=bot_uin)["clean_text"]
        for m in batch_msgs
    ).strip()

    raw_clamped = max(0.0, min(1.0, score))
    if eff_enable_sem and (0.25 <= raw_clamped <= 0.78) and not signals["direct_at_bot"] and not signals["at_someone_else"]:
        funnel = semantic_funnel if semantic_funnel is not None else _DEFAULT_SEMANTIC_FUNNEL
        sem_res = funnel.score_text(joined_batch_text)
        signals["semantic_funnel"] = sem_res
        if sem_res.get("ok"):
            stage = "stage2_embed"
            delta = float(sem_res.get("delta") or 0.0)
            # delta > 0 偏向直接对话，< 0 偏向第三人称/闲聊
            score += max(-0.28, min(0.28, delta * 0.9))
            reasons.append("semantic_pos" if delta >= 0 else "semantic_neg")

    # --- 群级节流/疲劳/单用户注意力平衡 ---
    eff_threshold = act_threshold
    proactive_blocked_reason = ""
    is_proactive_reply = not signals["direct_at_bot"]

    if governor is not None and str(group_id or "").strip():
        adj = governor.get_threshold_adjustment(
            group_id,
            user_id=signals["primary_user_id"],
            is_master=signals["is_master_in_batch"],
            now=now,
        )
        signals["governor"] = adj
        if is_proactive_reply:
            # 正在活跃续聊（in_active_followup）时不加“刚发言疲劳惩罚”，否则刚回完话就立刻把对方回话挡死！
            if in_active_followup:
                eff_threshold += float(adj["user_monopoly_bump"])
            else:
                eff_threshold += float(adj["total_bump"])
            if not signals["is_master_in_batch"]:
                cap_override = pol.get("proactive_max_per_window") if "proactive_max_per_window" in pol else None
                can_pro, cap_reason = governor.can_proactive_reply(group_id, max_per_window=cap_override, now=now)
                if not can_pro:
                    proactive_blocked_reason = cap_reason
        else:
            # 即使被直接 @，也保留轻度单用户防刷屏保护
            eff_threshold += float(adj["user_monopoly_bump"]) * 0.5

    final_score = round(max(0.0, min(1.0, score)), 4)

    # --- 决策生成：act / wait / silence ---
    hard_suppress = (
        signals["at_someone_else"]
        or signals["talking_to_other_bot"]
        or signals["third_person_mention"]
        or signals["conversation_closed"]
        or signals["spam_sticker_fingerprint"]
        or signals["all_batch_stickers"]
    )

    decision = "silence"
    wait_extend_sec = 0.0
    primary_reason = reasons[0] if reasons else "low_score"

    # 未说完话：若没有明确硬抑制且不是群友互聊背景噪音，进入 wait 延长合批窗口
    if signals["incomplete_utterance"] and not hard_suppress and not signals["others_talking"]:
        decision = "wait"
        wait_extend_sec = compute_breath_debounce_sec(
            base_min=base_wait_min,
            base_max=base_wait_max,
            incomplete=True,
        )
        primary_reason = f"incomplete_utterance:{signals['incomplete_reason']}"
    elif pol.get("enabled") is False:
        decision = "silence"
        primary_reason = "group_policy_disabled"
    elif proactive_blocked_reason and is_proactive_reply and final_score >= act_threshold:
        decision = "silence"
        primary_reason = proactive_blocked_reason
    elif not hard_suppress and final_score >= eff_threshold:
        decision = "act"
        primary_reason = reasons[0] if reasons else "score_pass"
    else:
        decision = "silence"
        if signals["at_someone_else"]:
            primary_reason = "at_someone_else"
        elif signals["talking_to_other_bot"]:
            primary_reason = "talking_to_other_bot"
        elif signals["third_person_mention"]:
            primary_reason = "third_person_mention"
        elif signals["conversation_closed"]:
            primary_reason = "conversation_closed"
        elif signals["spam_sticker_fingerprint"] or signals["all_batch_stickers"]:
            primary_reason = "spam_sticker_fingerprint"
        elif signals["already_answered"]:
            primary_reason = "already_answered"
        elif signals["others_talking"]:
            primary_reason = "others_talking"
        elif signals["repetition"]:
            primary_reason = "repetition"
        else:
            primary_reason = "below_threshold"

    latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
    if trace_store is not None:
        trace_store.record_trace(
            group_id=group_id,
            user_id=signals["primary_user_id"],
            content=joined_batch_text,
            stage=stage,
            decision=decision,
            score=final_score,
            reason=primary_reason,
            latency_ms=latency_ms,
            shadow_mode=eff_shadow,
            ts=now,
        )

    return {
        "decision": decision,
        "score": final_score,
        "reason": primary_reason,
        "signals": signals,
        "trigger_msg_id": trigger_msg_id,
        "wait_extend_sec": wait_extend_sec,
        "shadow_only": eff_shadow,
    }


# ---------------------------------------------------------------------------
# 4. 发送前 Precheck 校验层（S04）
# ---------------------------------------------------------------------------

def _char_bigram_jaccard(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if len(a) < 2 or len(b) < 2:
        sa, sb = set(a), set(b)
        union = sa | sb
        return len(sa & sb) / len(union) if union else 0.0
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    union = ga | gb
    return len(ga & gb) / len(union) if union else 0.0


def compute_reply_similarity(text_a: str, text_b: str) -> float:
    """字符 2-gram Jaccard 与 SequenceMatcher 的均衡融合相似度 [0.0, 1.0]。"""
    na = _normalize_for_similarity(text_a)
    nb = _normalize_for_similarity(text_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    jacc = _char_bigram_jaccard(na, nb)
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    return round(0.5 * jacc + 0.5 * seq, 4)


def precheck_before_send(
    reply_text: str,
    *,
    target_msg_id: str = "",
    recalled_ids: Optional[Collection[Any]] = None,
    recent_group_msgs: Optional[Sequence[Any]] = None,
    recent_proactive_targets: Optional[Collection[Any]] = None,
    is_proactive: bool = False,
    target_key: str = "",
    trigger_ts: Optional[float] = None,
    bot_uin: str = "",
    duplicate_sim_threshold: float = 0.62,
    short_echo_max_len: int = 12,
    short_echo_sim_threshold: float = 0.45,
) -> Dict[str, Any]:
    """发送前最终体检，返回 {action: 'send'|'strip_quote'|'drop', reason, similarity}。"""
    norm_reply = _normalize_for_similarity(reply_text)
    if not norm_reply:
        return {"action": "drop", "reason": "empty_reply", "similarity": 0.0}

    t_mid = str(target_msg_id or "").strip()
    t_key = str(target_key or t_mid).strip()

    # 1. 主动发言防重复骚扰同一目标
    if is_proactive and recent_proactive_targets is not None:
        if isinstance(recent_proactive_targets, dict):
            target_set = {str(k).strip() for k in recent_proactive_targets.keys() if str(k).strip()}
        else:
            target_set = {str(x).strip() for x in recent_proactive_targets if str(x).strip()}
        if t_key and t_key in target_set:
            return {"action": "drop", "reason": "proactive_target_recent", "similarity": 0.0}

    # 收集触发之后的新群消息（过滤掉 bot 自己以及触发消息本身）
    norm_recent = [_normalize_msg(m, bot_uin=bot_uin) for m in (recent_group_msgs or ())]
    after_msgs: List[Dict[str, Any]] = []
    for m in norm_recent:
        if m["is_bot"]:
            continue
        if t_mid and m["msg_id"] and m["msg_id"] == t_mid:
            continue
        if trigger_ts is not None and m["ts"] > 0 and m["ts"] < float(trigger_ts):
            continue
        after_msgs.append(m)

    # 2. 话题在思考期间被明确收尾 -> drop
    for m in after_msgs[-3:]:
        closed, _ = detect_conversation_closed(m["clean_text"])
        if closed:
            return {"action": "drop", "reason": "conversation_closed", "similarity": 0.0}

    # 3. 检查是否已被其他人抢答：仅丢弃纯复读（sim >= 0.62）或极短回声（len <= 12 且 sim >= 0.45）
    max_sim = 0.0
    for m in after_msgs:
        sim = compute_reply_similarity(reply_text, m["clean_text"])
        if sim > max_sim:
            max_sim = sim
    if max_sim >= float(duplicate_sim_threshold):
        return {"action": "drop", "reason": "duplicate_already_answered", "similarity": round(max_sim, 4)}
    if len(norm_reply) <= int(short_echo_max_len) and max_sim >= float(short_echo_sim_threshold):
        return {"action": "drop", "reason": "short_echo_already_answered", "similarity": round(max_sim, 4)}

    # 4. 目标消息已被撤回 -> strip_quote（保留吐槽/回复文本，仅剥离引用锚点避免 OneBot 报错）
    if t_mid and recalled_ids is not None:
        rec_set = {str(x).strip() for x in recalled_ids if str(x).strip()}
        if t_mid in rec_set:
            return {"action": "strip_quote", "reason": "target_recalled", "similarity": round(max_sim, 4)}

    return {"action": "send", "reason": "ok", "similarity": round(max_sim, 4)}


# ---------------------------------------------------------------------------
# 6. 通用解析与群级策略覆盖辅助（C08 + C09）
# ---------------------------------------------------------------------------

_CN_DIGITS: Dict[str, int] = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "两": 2, "俩": 2, "贰": 2,
    "三": 3, "叁": 3, "四": 4, "肆": 4, "五": 5, "伍": 5,
    "六": 6, "陆": 6, "七": 7, "柒": 7, "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_UNITS: Dict[str, int] = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}


def _parse_cn_or_arabic_num(token: str) -> Optional[float]:
    s = str(token or "").strip()
    if not s:
        return None
    if s == "半":
        return 0.5
    try:
        return float(s)
    except ValueError:
        pass
    total = 0
    current = 0
    seen = False
    for ch in s:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
            seen = True
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return float(total + current)


_NUM_TOKEN_PAT = r"(?:\d+(?:\.\d+)?|[零〇一壹二两俩贰三叁四肆五伍六陆七柒八捌九玖十拾百佰千仟]+|半)"
_UNIT_SECONDS: Tuple[Tuple[str, int], ...] = (
    ("个月", 30 * 86400),
    ("星期", 7 * 86400),
    ("礼拜", 7 * 86400),
    ("周", 7 * 86400),
    ("天", 86400),
    ("日", 86400),
    ("d", 86400),
    ("day", 86400),
    ("days", 86400),
    ("个小时", 3600),
    ("小时", 3600),
    ("钟头", 3600),
    ("时", 3600),
    ("hr", 3600),
    ("hrs", 3600),
    ("hour", 3600),
    ("hours", 3600),
    ("h", 3600),
    ("刻钟", 900),
    ("刻", 900),
    ("分钟", 60),
    ("分", 60),
    ("mins", 60),
    ("min", 60),
    ("m", 60),
    ("秒钟", 1),
    ("秒", 1),
    ("secs", 1),
    ("sec", 1),
    ("s", 1),
)
_UNIT_MAP: Dict[str, int] = dict(_UNIT_SECONDS)
_UNIT_ALT_PAT = "|".join(re.escape(u) for u, _ in sorted(_UNIT_SECONDS, key=lambda kv: len(kv[0]), reverse=True))

# 支持：半小时 / 一个半小时 / 两个半天 / 三天两小时 / 两天半小时 / 1小时半 / 15分钟 / 2d3h
_DURATION_PART_RE = re.compile(
    rf"(?P<num>{_NUM_TOKEN_PAT})\s*(?P<ge_ban>个半)?\s*(?P<unit>{_UNIT_ALT_PAT})"
    r"(?P<tail_ban>半(?!(?:\s*(?:个)?(?:小时|钟头|分钟|分|天|日|周|星期|礼拜|秒钟|秒|月))))?",
    re.IGNORECASE,
)
_PERMANENT_RE = re.compile(r"(?:永久|永远|无限期|无限|一直封|拉黑禁言)")


def parse_chinese_duration(text: str, *, cap_onebot: bool = True) -> Optional[int]:
    """解析中文及混合时长表达式并返回秒数（支持永久上限 29d23h59m）。"""
    s = str(text or "").strip()
    if not s:
        return None
    if _PERMANENT_RE.search(s):
        return ONEBOT_MAX_BAN_SECONDS

    total_sec = 0.0
    matched = False
    for m in _DURATION_PART_RE.finditer(s):
        num_raw = m.group("num")
        unit_raw = m.group("unit").lower()
        # 避免匹配英文单词中间的单字母单位（例如 "time" 里的 m 或 "this" 里的 s）
        if unit_raw.isascii() and m.end("unit") < len(s) and s[m.end("unit")].isascii() and s[m.end("unit")].isalpha():
            continue
        val = _parse_cn_or_arabic_num(num_raw)
        if val is None:
            continue
        unit_sec = _UNIT_MAP.get(unit_raw)
        if unit_sec is None:
            continue
        if m.group("ge_ban") or m.group("tail_ban"):
            val += 0.5
        total_sec += val * unit_sec
        matched = True

    if not matched:
        return None
    secs = int(round(total_sec))
    if secs < 0:
        return None
    if cap_onebot and secs > ONEBOT_MAX_BAN_SECONDS:
        secs = ONEBOT_MAX_BAN_SECONDS
    return secs


# 内置中文拼音/首字母映射（优先用 pypinyin，未安装时使用 GB2312 一级字库边界 + 常用字表，0 硬依赖崩溃）
try:
    from pypinyin import lazy_pinyin as _pypinyin_lazy  # type: ignore
except Exception:
    _pypinyin_lazy = None

_GBK_INITIAL_BOUNDS: Tuple[Tuple[int, str], ...] = (
    (0xB0A1, "a"), (0xB0C5, "b"), (0xB2C1, "c"), (0xB4EE, "d"),
    (0xB6EA, "e"), (0xB7A2, "f"), (0xB8C1, "g"), (0xB9FE, "h"),
    (0xBBF7, "j"), (0xBFA6, "k"), (0xC0AC, "l"), (0xC2E8, "m"),
    (0xC4C3, "n"), (0xC5B6, "o"), (0xC5BE, "p"), (0xC6DA, "q"),
    (0xC8BB, "r"), (0xC8F6, "s"), (0xCBFA, "t"), (0xCDDA, "w"),
    (0xCEF4, "x"), (0xD1B9, "y"), (0xD4D1, "z"),
)

# 常用字与二级字全拼表（保证无 pypinyin 时全拼与首字母均精准可用）
_BUILTIN_PINYIN_MAP: Dict[str, str] = {
    "小": "xiao", "汐": "xi", "宵": "xiao", "夜": "ye", "大": "da", "肥": "fei",
    "鱼": "yu", "鲸": "jing", "咲": "xiao", "桑": "sang", "主": "zhu", "人": "ren",
    "哈": "ha", "基": "ji", "米": "mi", "缇": "ti", "娅": "ya", "雪": "xue",
    "狐": "hu", "橘": "ju", "幼": "you", "宝": "bao", "猫": "mao", "喵": "miao",
    "张": "zhang", "三": "san", "李": "li", "四": "si", "王": "wang", "五": "wu",
    "赵": "zhao", "钱": "qian", "孙": "sun", "周": "zhou", "吴": "wu", "郑": "zheng",
    "陈": "chen", "林": "lin", "黄": "huang", "刘": "liu", "杨": "yang", "徐": "xu",
    "明": "ming", "红": "hong", "华": "hua", "强": "qiang", "伟": "wei", "芳": "fang",
    "老": "lao", "阿": "a", "哥": "ge", "姐": "jie", "妹": "mei", "弟": "di",
    "琪": "qi", "凛": "lin", "璃": "li", "玥": "yue", "梓": "zi", "轩": "xuan",
    "烨": "ye", "煜": "yu", "熙": "xi", "霖": "lin", "涵": "han", "萌": "meng",
    "白": "bai", "黑": "hei", "蓝": "lan", "青": "qing", "金": "jin", "银": "yin",
    "冰": "bing", "火": "huo", "风": "feng", "花": "hua", "月": "yue", "星": "xing",
    "云": "yun", "梦": "meng", "天": "tian", "海": "hai", "水": "shui", "山": "shan",
    "甜": "tian", "软": "ruan", "糯": "nuo", "糖": "tang", "奶": "nai", "茶": "cha",
    "团": "tuan", "子": "zi", "酱": "jiang", "君": "jun", "可": "ke", "爱": "ai",
    "快": "kuai", "乐": "le", "好": "hao", "新": "xin", "旧": "jiu", "早": "zao",
    "晚": "wan", "安": "an", "游": "you", "戏": "xi", "音": "yin", "歌": "ge",
    "画": "hua", "影": "ying", "光": "guang", "神": "shen", "魔": "mo", "龙": "long",
    "凤": "feng", "兔": "tu", "熊": "xiong", "狗": "gou", "狼": "lang", "鹿": "lu",
    "长": "chang", "门": "men", "舰": "jian", "船": "chuan", "群": "qun", "管": "guan",
}


def _hanzi_initial_gbk(ch: str) -> str:
    if ch in _BUILTIN_PINYIN_MAP:
        return _BUILTIN_PINYIN_MAP[ch][0]
    try:
        b = ch.encode("gbk")
    except Exception:
        return ""
    if len(b) != 2:
        return ""
    code = (b[0] << 8) + b[1]
    if code < 0xB0A1 or code > 0xD7F9:
        return ""
    letter = ""
    for bound, alpha in _GBK_INITIAL_BOUNDS:
        if code >= bound:
            letter = alpha
        else:
            break
    return letter


def text_to_pinyin_and_initials(text: str) -> Tuple[str, str]:
    """返回 (全拼串, 首字母串)，自动优先使用 pypinyin，无则无缝降级 GBK+内置表。"""
    s = str(text or "").strip()
    if not s:
        return "", ""
    if _pypinyin_lazy is not None:
        try:
            parts = _pypinyin_lazy(s)
            full_parts: List[str] = []
            init_parts: List[str] = []
            for p in parts:
                clean_p = re.sub(r"[^a-z0-9]", "", str(p).lower())
                if clean_p:
                    full_parts.append(clean_p)
                    init_parts.append(clean_p[0])
            return "".join(full_parts), "".join(init_parts)
        except Exception:
            pass

    full_parts = []
    init_parts = []
    for ch in s:
        if ch.isascii():
            if ch.isalnum():
                low_ch = ch.lower()
                full_parts.append(low_ch)
                init_parts.append(low_ch)
        else:
            py = _BUILTIN_PINYIN_MAP.get(ch)
            if py:
                full_parts.append(py)
                init_parts.append(py[0])
            else:
                ini = _hanzi_initial_gbk(ch)
                if ini:
                    full_parts.append(ini)
                    init_parts.append(ini)
    return "".join(full_parts), "".join(init_parts)


def fuzzy_match_candidates(
    query: str,
    items: Sequence[Dict[str, Any]],
    *,
    name_key: str = "name",
    alias_key: str = "aliases",
    limit: int = 5,
    min_score: float = 0.38,
    include_score: bool = False,
) -> List[Dict[str, Any]]:
    """精准/子串 + 中文全拼与首字母模糊匹配候选列表（0 外部硬依赖）。"""
    q_raw = str(query or "").strip()
    if not q_raw or not items:
        return []
    q_low = q_raw.lower()
    q_compact = re.sub(r"\s+", "", q_low)
    q_full_py, q_init_py = text_to_pinyin_and_initials(q_raw)
    q_ascii = re.sub(r"[^a-z0-9]", "", q_low)

    scored: List[Tuple[float, int, Dict[str, Any]]] = []

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        names: List[str] = []
        primary = str(item.get(name_key) or "").strip()
        if primary:
            names.append(primary)
        raw_aliases = item.get(alias_key)
        if isinstance(raw_aliases, str) and raw_aliases.strip():
            names.append(raw_aliases.strip())
        elif isinstance(raw_aliases, (list, tuple, set)):
            for al in raw_aliases:
                al_s = str(al or "").strip()
                if al_s and al_s not in names:
                    names.append(al_s)
        if not names:
            continue

        best = 0.0
        for n_idx, cand in enumerate(names):
            c_low = cand.lower()
            c_compact = re.sub(r"\s+", "", c_low)
            alias_penalty = 0.0 if n_idx == 0 else 0.02

            # 1. 精确命中
            if q_compact == c_compact:
                best = max(best, 1.0 - alias_penalty)
                continue
            # 2. 前缀 / 子串命中
            if c_compact.startswith(q_compact):
                ratio = 0.90 + 0.06 * (len(q_compact) / max(1, len(c_compact)))
                best = max(best, ratio - alias_penalty)
            elif q_compact in c_compact:
                ratio = 0.80 + 0.08 * (len(q_compact) / max(1, len(c_compact)))
                best = max(best, ratio - alias_penalty)
            elif c_compact in q_compact and len(c_compact) >= 2:
                ratio = 0.72 + 0.08 * (len(c_compact) / max(1, len(q_compact)))
                best = max(best, ratio - alias_penalty)

            # 3. 拼音全拼与首字母匹配
            c_full_py, c_init_py = text_to_pinyin_and_initials(cand)
            if q_ascii:
                if c_full_py and q_ascii == c_full_py:
                    best = max(best, 0.94 - alias_penalty)
                elif c_init_py and q_ascii == c_init_py and len(q_ascii) >= 2:
                    best = max(best, 0.88 - alias_penalty)
                elif c_full_py and c_full_py.startswith(q_ascii) and len(q_ascii) >= 2:
                    best = max(best, 0.82 - alias_penalty)
                elif c_init_py and c_init_py.startswith(q_ascii) and len(q_ascii) >= 2:
                    best = max(best, 0.78 - alias_penalty)
                elif c_full_py and q_ascii in c_full_py and len(q_ascii) >= 3:
                    best = max(best, 0.72 - alias_penalty)
                elif c_init_py and q_ascii in c_init_py and len(q_ascii) >= 2:
                    best = max(best, 0.68 - alias_penalty)
            elif q_full_py and c_full_py and q_full_py == c_full_py:
                best = max(best, 0.86 - alias_penalty)

            # 4. 字符级 SequenceMatcher 容错兜底
            seq_raw = difflib.SequenceMatcher(None, q_compact, c_compact).ratio()
            seq_py = (
                difflib.SequenceMatcher(None, q_ascii or q_full_py, c_full_py).ratio()
                if (q_ascii or q_full_py) and c_full_py
                else 0.0
            )
            fuzzy_sc = max(seq_raw * 0.78, seq_py * 0.74)
            best = max(best, fuzzy_sc - alias_penalty)

        if best >= float(min_score):
            scored.append((round(best, 4), idx, item))

    scored.sort(key=lambda tup: (-tup[0], tup[1]))
    top = scored[:max(1, int(limit or 5))]
    if include_score:
        out: List[Dict[str, Any]] = []
        for sc, _, it in top:
            cp = dict(it)
            cp["_score"] = sc
            out.append(cp)
        return out
    return [it for _, _, it in top]


def _normalize_member_items(member_map: Any) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if not member_map:
        return items
    if isinstance(member_map, dict):
        for k, v in member_map.items():
            ks = str(k or "").strip()
            if isinstance(v, dict):
                uid = str(v.get("user_id") or v.get("qq") or v.get("uin") or ks).strip()
                name = str(v.get("card") or v.get("nickname") or v.get("name") or "").strip()
                aliases: List[str] = []
                for ak in ("nickname", "card", "name"):
                    av = str(v.get(ak) or "").strip()
                    if av and av != name and av not in aliases:
                        aliases.append(av)
                if isinstance(v.get("aliases"), (list, tuple, set)):
                    for al in v["aliases"]:
                        als = str(al or "").strip()
                        if als and als != name and als not in aliases:
                            aliases.append(als)
                if uid and (name or aliases):
                    items.append({"user_id": uid, "name": name or aliases[0], "aliases": aliases})
            else:
                vs = str(v or "").strip()
                if re.fullmatch(r"[1-9]\d{4,11}", ks) and vs:
                    items.append({"user_id": ks, "name": vs, "aliases": []})
                elif re.fullmatch(r"[1-9]\d{4,11}", vs) and ks:
                    items.append({"user_id": vs, "name": ks, "aliases": []})
    elif isinstance(member_map, (list, tuple)):
        for entry in member_map:
            if not isinstance(entry, dict):
                continue
            uid = str(entry.get("user_id") or entry.get("qq") or entry.get("uin") or "").strip()
            name = str(entry.get("card") or entry.get("nickname") or entry.get("name") or "").strip()
            aliases = []
            for ak in ("nickname", "card", "name"):
                av = str(entry.get(ak) or "").strip()
                if av and av != name and av not in aliases:
                    aliases.append(av)
            if isinstance(entry.get("aliases"), (list, tuple, set)):
                for al in entry["aliases"]:
                    als = str(al or "").strip()
                    if als and als != name and als not in aliases:
                        aliases.append(als)
            if uid and (name or aliases):
                items.append({"user_id": uid, "name": name or aliases[0], "aliases": aliases})
    return items


def resolve_target_user(
    text: str,
    segments: Optional[Sequence[Dict[str, Any]]] = None,
    reply_sender_id: Optional[Union[int, str]] = None,
    member_map: Optional[Any] = None,
    *,
    bot_uin: str = "",
    bot_names: Sequence[str] = DEFAULT_BOT_NAMES,
) -> Optional[str]:
    """4 级目标用户解析链：@ segment -> reply_sender_id -> 5~12 位 QQ 号 -> @昵称模糊匹配。"""
    bot_s = str(bot_uin or "").strip()
    s = str(text or "")
    names_low = {str(n).strip().lower() for n in (bot_names or ()) if str(n).strip()}

    # Level 1: OneBot @ segment 或文本内 [CQ:at,qq=...]
    at_candidates: List[str] = []
    if segments:
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            if str(seg.get("type") or "").strip().lower() == "at":
                data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
                qq = str(data.get("qq") or "").strip()
                if qq and qq.lower() != "all" and qq.isdigit():
                    at_candidates.append(qq)
    for qq in _CQ_AT_RE.findall(s):
        if qq and qq.lower() != "all" and qq.isdigit() and qq not in at_candidates:
            at_candidates.append(qq)

    for qq in at_candidates:
        if bot_s and qq == bot_s:
            continue
        return qq

    # Level 2: 被引用消息的发送者 ID
    if reply_sender_id is not None:
        rep_s = str(reply_sender_id).strip()
        if rep_s and rep_s.isdigit() and (not bot_s or rep_s != bot_s):
            return rep_s

    # Level 3: 文本中的 5~12 位 QQ 号（先去掉 CQ 码避免误匹配）
    stripped_cq = _CQ_ANY_RE.sub(" ", s)
    for m in _QQ_NUM_RE.finditer(stripped_cq):
        qq = m.group(1)
        if bot_s and qq == bot_s:
            continue
        return qq

    # Level 4: @昵称（支持 member_map 精确 + 拼音首字母模糊匹配）
    if member_map:
        member_items = _normalize_member_items(member_map)
        if member_items:
            at_nicks = [tok.strip() for tok in _AT_TEXT_RE.findall(stripped_cq) if tok.strip()]
            for nick in at_nicks:
                nlow = nick.lower()
                if nlow in ("all", "全体成员", "所有人") or nlow in names_low:
                    continue
                hits = fuzzy_match_candidates(nick, member_items, name_key="name", alias_key="aliases", limit=1, min_score=0.50)
                if hits:
                    uid = str(hits[0].get("user_id") or "").strip()
                    if uid and (not bot_s or uid != bot_s):
                        return uid

    return None


# ---------------------------------------------------------------------------
# 群级策略覆盖存储（显式 False / 0 / [] 精准覆盖全局默认值）
# ---------------------------------------------------------------------------

_POLICY_FILE_LOCK = threading.RLock()


def _policy_file_path(memory_home: Optional[str] = None) -> str:
    return os.path.join(_resolve_memory_home(memory_home), "group_policies.json")


def _load_all_group_policies(memory_home: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    path = _policy_file_path(memory_home)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _save_all_group_policies(data: Dict[str, Dict[str, Any]], memory_home: Optional[str] = None) -> None:
    path = _policy_file_path(memory_home)
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".group_policies_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def get_group_policy(
    group_id: Union[int, str],
    global_defaults: Optional[Dict[str, Any]] = None,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """读取并合并指定群的策略配置；群内显式设置的 False / 0 / "" / [] 严格覆盖全局默认值。"""
    merged: Dict[str, Any] = copy.deepcopy(dict(global_defaults or {}))
    gid = str(group_id or "").strip()
    if not gid:
        return merged
    with _POLICY_FILE_LOCK:
        all_pols = _load_all_group_policies(memory_home)
        override = all_pols.get(gid)
    if isinstance(override, dict):
        for k, v in override.items():
            # 显式 False / 0 / 0.0 / "" / [] / {} 全部按原值覆盖，绝不使用 `or` 回落
            merged[k] = copy.deepcopy(v)
    return merged


def set_group_policy(
    group_id: Union[int, str],
    patch: Dict[str, Any],
    memory_home: Optional[str] = None,
    *,
    unset_none: bool = False,
) -> Dict[str, Any]:
    """写入/增量更新指定群的覆盖配置，返回该群当前已持久化的覆盖字典。"""
    gid = str(group_id or "").strip()
    if not gid:
        raise ValueError("group_id must be non-empty")
    if not isinstance(patch, dict):
        raise TypeError("patch must be a dict")
    with _POLICY_FILE_LOCK:
        all_pols = _load_all_group_policies(memory_home)
        cur = dict(all_pols.get(gid) or {})
        for k, v in patch.items():
            if unset_none and v is None:
                cur.pop(k, None)
            else:
                cur[k] = copy.deepcopy(v)
        all_pols[gid] = cur
        _save_all_group_policies(all_pols, memory_home)
        return copy.deepcopy(cur)


def delete_group_policy_keys(
    group_id: Union[int, str],
    keys: Sequence[str],
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """删除指定群覆盖中的部分键以恢复继承全局默认。"""
    gid = str(group_id or "").strip()
    if not gid:
        return {}
    with _POLICY_FILE_LOCK:
        all_pols = _load_all_group_policies(memory_home)
        cur = dict(all_pols.get(gid) or {})
        for k in keys:
            cur.pop(k, None)
        if cur:
            all_pols[gid] = cur
        else:
            all_pols.pop(gid, None)
        _save_all_group_policies(all_pols, memory_home)
        return copy.deepcopy(cur)


__all__ = [
    "DEFAULT_BOT_NAMES",
    "DEFAULT_OTHER_BOT_NAMES",
    "THIRD_PERSON_MARKERS",
    "STRONG_DIRECT_ADDRESS_MARKERS",
    "DIRECT_ADDRESS_MARKERS",
    "CONVERSATION_CLOSED_PATTERNS",
    "ONEBOT_MAX_BAN_SECONDS",
    "OllamaSemanticFunnel",
    "LocalOnnxIncompleteDetector",
    "SlotToken",
    "GroupAttentionGovernor",
    "GateTraceStore",
    "detect_conversation_closed",
    "detect_incomplete_utterance",
    "detect_hostility_to_bot",
    "extract_local_signals",
    "evaluate_group_batch",
    "compute_breath_debounce_sec",
    "pick_trigger_message_id",
    "compute_reply_similarity",
    "precheck_before_send",
    "anonymize_id",
    "anonymize_content",
    "record_trace",
    "query_traces",
    "get_trace_stats",
    "prune_traces",
    "parse_chinese_duration",
    "text_to_pinyin_and_initials",
    "fuzzy_match_candidates",
    "resolve_target_user",
    "get_group_policy",
    "set_group_policy",
    "delete_group_policy_keys",
]
