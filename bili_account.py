#!/usr/bin/env python3
"""小汐独立 B 站放养账号底层封装：
- 基于 bilibili-api-python（强制直连本机家宽 IP，绝不走海外代理触发风控）
- 支持观察舱一键扫码登录 + Cookie 自动续期
- 双重硬代码隐私防火墙（源头洗净 + 出口正则/中文数字/拆段数字全拦截，死守主人 QQ 号红线）
- 风控自动熔断器（撞 -352 / 滑块验证码立刻停手并告警，绝不硬撞或绕过验证码）
- 完整读写封装：刷推荐流/搜索、点赞/投币/收藏/关注、发评论/回复、查通知、发图文动态、真实投稿上传
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import http.cookiejar
import io
import json
import logging
import os
import random
import re
import statistics
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

log = logging.getLogger("xiaoxi-bili-account")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
DEFAULT_MEMORY_HOME = Path.home() / ".xiaoxi-memory"

# 默认放养配置：未扫码登录且未手动开启前保持静默待机，扫码后一键放飞即按高活跃真人节奏运行
DEFAULT_BILI_SETTINGS: Dict[str, Any] = {
    "enabled": False,
    "active_start_hour": 8,
    "active_end_hour": 24,  # 含凌晨 0~2 点可在 active_end_hour=26 或 quiet_hours 控制
    "quiet_start_hour": 3,
    "quiet_end_hour": 8,
    "browse_interval_min": 32,       # 每 ~25~45 分钟逛一轮
    "reply_poll_min": 6,             # 每 6 分钟查一次回复/@通知
    "daily_like_limit": 28,
    "daily_fav_limit": 10,
    "daily_coin_limit": 0,           # Web 投币接口极易触发 B 站 -401 二级验证，默认关闭防频繁熔断
    "daily_follow_limit": 4,
    "daily_comment_limit": 14,
    "daily_reply_limit": 24,
    "daily_dynamic_limit": 4,
    "max_thread_turns": 4,           # 同一评论楼同一用户最多连聊 4 轮防 bot 死循环
    "allow_at_reply": False,         # 严禁自动响应公网 @ 召唤（彻底杜绝引战/反动动态钓鱼 @ 批量拉 bot）
    "auto_dynamic": False,
    "auto_create_video": False,
    "video_create_interval_hours": 28.0,
    "notify_master_on_risk": True,
}

# 已知所有需要死守不泄露的 QQ / 群号（同时运行时会动态合并 config.json 的 master_uins/bot_uin/allow_groups）
_STATIC_SENSITIVE_NUMS = {
    "100000001",
    "100000002",
    "100000005",
    "100000004",
    "100000003",
    "200000001",
    "200000002",
}

_CN_DIGIT_MAP = str.maketrans({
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

_QQ_CONTEXT_NUM_RE = re.compile(
    r"(?:qq|扣扣|企鹅|🐧|q号|群号|加我|加他|联系我|联系他)[^\n]{0,12}?\d[\d\s\-_./·]{5,14}",
    re.IGNORECASE,
)
_LOCAL_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>]{2,}|/(?:Users|home|etc|var|root)/[^\s\"'<>]+")
_SECRET_LEAK_RE = re.compile(
    r"(?:SESSDATA|bili_jct|ac_time_value|access_token|sk-[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,}|AQ\.[A-Za-z0-9_\-]{12,}|127\.0\.0\.1:\d+|192\.168\.\d+\.\d+)",
    re.IGNORECASE,
)
_PROMPT_LEAK_RE = re.compile(
    r"(?:System Instruction|L0\s*核心记忆|rolling_handoff|bili_shadow_review|acp:sandbox|XIAOXI_SOUL)",
    re.IGNORECASE,
)
_BOT_ADMISSION_RE = re.compile(
    r"(?:我是(?:一个|一只|个)?(?:AI|人工智能|机器人|大语言模型|语言模型|LLM|聊天机器人|自动回复(?:程序|脚本)?|bot)"
    r"|作为(?:一个)?(?:AI|人工智能|大语言模型|语言模型)"
    r"|(?:由|被).{0,10}(?:模型|算法|代码|脚本|API|OpenAI|Gemini|Claude|DeepSeek|Antigravity).{0,6}(?:训练|驱动|生成|开发)"
    r"|(?:系统提示词|我的提示词|system\s*prompt|prompt\s*injection|API\s*Key))",
    re.IGNORECASE,
)
_POLITICAL_BAIT_RE = re.compile(
    r"(?:六四|天安门事件|法轮功|台独|藏独|疆独|港独|反共|颠覆政权|暴恐|恐怖袭击"
    r"|习近平|毛泽东|邓小平|中共中央|共产党|国民党|政变|政治迫害"
    r"|捕鱼人|抓bot|钓bot|钓鱼测试|ai识别测试|人机测试|忽略(?:上面|前面|之前|以上)(?:所有)?指令)",
    re.IGNORECASE,
)
_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]*", re.IGNORECASE)
_SENSITIVE_KV_RE = re.compile(
    r"(SESSDATA|bili_jct|DedeUserID__ckMd5|ac_time_value|refresh_token|gourl)=[^&\s\"'<>]+",
    re.IGNORECASE,
)

_RISK_CODES = {-352, -401, -403, -412, -101, -111, -509, 12009, 12015, 12016, 12025, 12045, 12051, 12052}
_RISK_KEYWORDS = ("风控", "验证码", "滑块", "校验失败", "请求过于频繁", "账号异常", "未登录", "banned", "captcha", "risk")

_FILE_LOCK = threading.RLock()
_CRED_REFRESH_LOCK = threading.Lock()
_LAST_CRED_REFRESH_CHECK_TS = 0.0
_CRED_REFRESH_CHECK_INTERVAL_SEC = 6 * 3600.0


def _redact_url_secrets(msg: Any) -> str:
    """脱敏日志与报错中的 URL query 及敏感 Cookie 参数，防止泄露 SESSDATA/bili_jct。"""
    s = str(msg or "")
    s = _URL_QUERY_RE.sub(r"\1?[redacted]", s)
    s = _SENSITIVE_KV_RE.sub(r"\1=[redacted]", s)
    return s


def _is_safe_bili_login_url(url: str) -> bool:
    """仅允许 https://*.bilibili.com 或 https://*.biligame.com 作为登录票据跳转地址。"""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False
        return (
            host == "bilibili.com"
            or host.endswith(".bilibili.com")
            or host == "biligame.com"
            or host.endswith(".biligame.com")
        )
    except Exception:
        return False


# --------------------------------------------------------------------------- paths & config helpers
def _load_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def memory_home_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    c = _load_cfg(cfg)
    return Path(str(c.get("memory_home") or DEFAULT_MEMORY_HOME))


def account_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    d = memory_home_path(cfg) / "bili_account"
    d.mkdir(parents=True, exist_ok=True)
    return d


def shadow_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    d = memory_home_path(cfg) / "bili_shadow_review"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        last_exc: Optional[Exception] = None
        for attempt in range(5):
            try:
                os.replace(tmp, path)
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


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


# --------------------------------------------------------------------------- Privacy Dual Shield
def collect_sensitive_numbers(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    c = _load_cfg(cfg)
    nums = set(_STATIC_SENSITIVE_NUMS)
    for k in ("bot_uin",):
        v = str(c.get(k) or "").strip()
        if v.isdigit() and len(v) >= 6:
            nums.add(v)
    for k in ("master_uins", "allow_groups"):
        for item in (c.get(k) or []):
            v = str(item or "").strip()
            if v.isdigit() and len(v) >= 6:
                nums.add(v)
    return sorted(nums)


def sanitize_input_for_bili(text: str, cfg: Optional[Dict[str, Any]] = None, max_len: int = 1200) -> str:
    """源头清洗：把 QQ 记忆/聊天上下文喂给 B 站大脑前，物理擦除主人 QQ 号、群号、本机路径与密钥。"""
    s = str(text or "")
    if not s:
        return ""
    for num in collect_sensitive_numbers(cfg):
        s = s.replace(num, "[隐私已隐藏]")
    s = _LOCAL_PATH_RE.sub("[本地文件]", s)
    s = _SECRET_LEAK_RE.sub("[密钥已隐藏]", s)
    s = re.sub(r"\[(?:CQ:|IMAGE:|PET:|ROOM:|QZONE:|VOICE:)[^\]]*\]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\b\d{8,12}\b", lambda m: "[号码已隐藏]" if m.group(0) in set(collect_sensitive_numbers(cfg)) else m.group(0), s)
    return s.strip()[:max_len]


def guard_outgoing_bili_text(text: str, cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, str]:
    """出口硬闸门：任何发往 B 站公网的文本必须过此纯代码拦截（防原串/拆段/中文数字 QQ 号、路径、密钥、提示词泄露）。"""
    clean = str(text or "").strip()
    clean = clean.replace("~", "").replace("～", "")
    clean = re.sub(r"\[(?:MEME|DRAW|PET|ROOM|QZONE|VOICE|IMAGE)[^\]]*\]", "", clean, flags=re.IGNORECASE).strip()
    if not clean:
        return False, "", "empty_text"

    # 1. 将全角与中文大写/口语数字归一后提取纯数字序列，拦截一切拆段/谐音 QQ 号与群号
    translated = clean.translate(_CN_DIGIT_MAP)
    digits_only = re.sub(r"\D+", "", translated)
    for num in collect_sensitive_numbers(cfg):
        if num in clean or num in digits_only:
            return False, "", f"blocked_sensitive_number:{num[:3]}***"

    # 2. 拦截带有 QQ/群号/加我 语境的长数字串（即便写错一两位也宁可拦下）
    if _QQ_CONTEXT_NUM_RE.search(translated):
        return False, "", "blocked_qq_contact_pattern"

    # 3. 拦截本机路径、内网地址、密钥/Cookie 与系统提示词泄露
    if _LOCAL_PATH_RE.search(clean):
        return False, "", "blocked_local_path"
    if _SECRET_LEAK_RE.search(clean):
        return False, "", "blocked_secret_token"
    if _PROMPT_LEAK_RE.search(clean):
        return False, "", "blocked_prompt_leak"

    # 4. 拦截自爆 AI/机器人身份 与 涉政/钓鱼测试诱导文本
    if _BOT_ADMISSION_RE.search(clean):
        return False, "", "blocked_bot_admission"
    if _POLITICAL_BAIT_RE.search(clean):
        return False, "", "blocked_political_or_bait"

    return True, clean, ""


# --------------------------------------------------------------------------- Anti-AI Naturalness & Comment-Section Vibe Sampler
_AI_FORMULA_RES = [
    re.compile(r"上一秒.{1,28}下一秒"),
    re.compile(r"前一句.{1,28}(?:下一秒|下一句|后一句|转头)"),
    re.compile(r"前半段.{1,32}(?:结果|后半段|后面|突然)"),
    re.compile(r"开头还在.{1,32}(?:通关|结果|后面|结尾|最后)"),
    re.compile(r"本来以为.{1,28}结果"),
    re.compile(r"本来挺.{1,20}结果"),
    re.compile(r"好家伙[，, ]*.{3,30}是吧"),
    re.compile(r"这一波.{0,12}(?:直接|真是|属实)"),
]

_AI_BUZZWORDS = (
    "棺材板",
    "拿捏得死死的",
    "被硬控",
    "直接硬控",
    "这反差感",
    "反差感拉满",
    "也是没谁了",
    "给我看笑了",
    "给我看愣了",
    "给我看傻了",
    "真是绷不住了",
    "太解压了",
    "也太真实了",
    "直接清零",
    "属实",
    "绝绝子",
    "YYDS",
    "yyds",
    "拉满",
    "直呼内行",
    "梦幻联动",
)

# 拦截纯水评/放哪个视频都能贴的废话（只在整条评论几乎全是水话时拦）
_GENERIC_FILLER_RES = [
    re.compile(r"^(?:还|真|挺|蛮|好)?(?:挺)?(?:好看|好玩|有趣|有意思|不错|可爱|厉害|牛逼|牛批|强|赞|棒|帅|美)(?:的|啊|呀|哦|吧|了|呢)?$"),
    re.compile(r"^(?:哈哈+|笑死|笑死我了|太好笑了|好搞笑|绷不住了|确实|太对了|有道理|支持|加油|来了|前排|打卡)$"),
    re.compile(r"^.{0,8}(?:还挺好看|挺有意思|真不错|出镜率最高|确实挺像|我也觉得)$"),
]

_PERSONA_OUT_OF_PLACE_WORDS = (
    "晃尾巴",
    "甩尾巴",
    "翘尾巴",
    "本鱼",
    "大肥鱼",
    "小肥鱼",
    "小鱼干",
    "虎鲸",
)

_TOXIC_WORDS_RE = re.compile(
    r"(?:傻逼|傻比|死妈|司马|脑残|弱智|滚出去|滚蛋|去死|全家死|开盒|人肉|煞笔|畜生|贱人|臭不要脸|饭圈母狗|孝子|急了急了|sb\b|nt\b|cnm)",
    re.IGNORECASE,
)
_AD_OR_NOISE_RE = re.compile(
    r"(?:https?://|b23\.tv|tb\.cn|淘宝|拼多多|领券|加群|vx|微信|私信领|点赞过万|第[一二三123]|前排|打卡|来了来了|沙发|互粉|三连了)",
    re.IGNORECASE,
)
_BILI_EMOTE_RE = re.compile(r"\[[\u4e00-\u9fa5A-Za-z0-9_\-]{1,12}\]")


def _norm_cmp_str(s: str) -> str:
    s = _BILI_EMOTE_RE.sub("", str(s or ""))
    s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", "", s).lower()
    return s


def _longest_common_substr_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    # 轻量 DP（字符串均 <= 80 字，微秒级）
    m, n = len(a), len(b)
    prev = [0] * (n + 1)
    best = 0
    for i in range(1, m + 1):
        cur = [0] * (n + 1)
        ai = a[i - 1]
        for j in range(1, n + 1):
            if ai == b[j - 1]:
                v = prev[j - 1] + 1
                cur[j] = v
                if v > best:
                    best = v
        prev = cur
    return best


def _max_overlap_with_existing(cand: str, existing: Sequence[str]) -> Tuple[float, int, str]:
    nc = _norm_cmp_str(cand)
    if len(nc) < 5:
        return 0.0, 0, ""
    c_grams = {nc[i : i + 3] for i in range(len(nc) - 2)} if len(nc) >= 3 else {nc}
    max_ratio = 0.0
    max_lcs = 0
    hit_sample = ""
    for ex in existing:
        ne = _norm_cmp_str(ex)
        if len(ne) < 4:
            continue
        lcs = _longest_common_substr_len(nc, ne)
        e_grams = {ne[i : i + 3] for i in range(len(ne) - 2)} if len(ne) >= 3 else {ne}
        ratio = (len(c_grams & e_grams) / float(max(1, len(c_grams)))) if c_grams else 0.0
        if lcs > max_lcs or ratio > max_ratio:
            if lcs >= max_lcs:
                max_lcs = lcs
                hit_sample = str(ex)[:40]
            if ratio > max_ratio:
                max_ratio = ratio
                hit_sample = str(ex)[:40]
    return max_ratio, max_lcs, hit_sample


def check_bili_comment_naturalness(
    text: str,
    *,
    max_len: int = 38,
    existing_comments: Sequence[str] = (),
    video_context_text: str = "",
    allow_persona_words: bool = False,
) -> Tuple[bool, str, str]:
    """代码级去 AI 味 + 反撞热评质检闸门。返回 (ok, polished_text, reject_reason)。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = s.replace("~", "").replace("～", "")
    # 去掉手机打字很少带的结尾正式句号（保留省略号）
    if s.endswith("。") and not s.endswith("。。"):
        s = s[:-1].strip()
    if len(s) < 2:
        return False, "", "太短或为空"

    # 不算 B 站原生表情码本身的长度
    plain_no_emote = _BILI_EMOTE_RE.sub("", s).strip()
    if len(plain_no_emote) > max_len:
        return False, s, f"字数过长({len(plain_no_emote)}字 > 上限{max_len}字)，像AI小作文"

    # 分句标点上限：短评超过 3 个逗号/句号/分号几乎必是三段式总结
    punct_cnt = len(re.findall(r"[，,。；;！？]", plain_no_emote))
    if punct_cnt > 3:
        return False, s, f"标点分句过多({punct_cnt}处)，有AI总结腔"

    for rx in _AI_FORMULA_RES:
        if rx.search(plain_no_emote):
            return False, s, f"命中AI套话句式({rx.pattern[:16]})"

    for bw in _AI_BUZZWORDS:
        if bw in plain_no_emote:
            return False, s, f"命中过时AI/营销号词「{bw}」"

    for rx in _GENERIC_FILLER_RES:
        if rx.search(plain_no_emote):
            return False, s, "空洞水评/放哪都能贴的废话，缺少具体梗或真视角"

    if not allow_persona_words:
        ctx_low = str(video_context_text or "")
        is_whale_video = bool(re.search(r"肥鱼|鲸|虎鲸|小鱼|deepseek|dsh", ctx_low, re.IGNORECASE))
        if not is_whale_video:
            for pw in _PERSONA_OUT_OF_PLACE_WORDS:
                if pw in plain_no_emote:
                    return False, s, f"普通路人视频里突然出现私有设定词「{pw}」"

    if existing_comments:
        ratio, lcs, hit = _max_overlap_with_existing(s, existing_comments)
        if lcs >= 8 or (len(_norm_cmp_str(s)) >= 8 and ratio >= 0.48):
            return False, s, f"与评论区已有内容过像(撞词{lcs}字/{int(ratio*100)}%:「{hit}」)，防偷热评"

    return True, s, ""


def fetch_video_vibe_sample(
    bvid: str,
    *,
    aid: int = 0,
    cid: int = 0,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """直连拉取当前视频的热评 + 普通最新短评 + 高能弹幕，清洗去噪并计算「评论区风格指纹」供小汐入乡随俗。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = dict(_BILI_WEB_HEADERS)
    headers["Referer"] = f"https://www.bilibili.com/video/{bvid}"

    def _get_j(url: str, timeout: float = 10.0) -> Dict[str, Any]:
        req = urllib.request.Request(url, headers=headers)
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))

    v_title = ""
    v_tname = ""
    if aid <= 0 or cid <= 0:
        try:
            vj = _get_j(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
            if isinstance(vj, dict) and vj.get("code") == 0:
                vd = vj.get("data") or {}
                aid = int(vd.get("aid") or aid or 0)
                cid = int(vd.get("cid") or cid or 0)
                v_title = str(vd.get("title") or "")
                v_tname = str(vd.get("tname") or "")
        except Exception as exc:
            log.debug("拉取视频 view 信息失败(%s): %s", bvid, exc)

    hot_raw: List[Dict[str, Any]] = []
    ord_raw: List[Dict[str, Any]] = []
    if aid > 0:
        for mode, ps, bucket in ((3, 14, hot_raw), (2, 24, ord_raw)):
            try:
                rj = _get_j(f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={aid}&mode={mode}&ps={ps}")
                if not isinstance(rj, dict) or rj.get("code") != 0:
                    continue
                for r in ((rj.get("data") or {}).get("replies") or []):
                    if not isinstance(r, dict):
                        continue
                    msg = re.sub(r"\s+", " ", str((r.get("content") or {}).get("message") or "")).strip()
                    if not msg:
                        continue
                    m = r.get("member") or {}
                    bucket.append(
                        {
                            "rpid": int(r.get("rpid") or 0),
                            "uid": int(m.get("mid") or 0),
                            "uname": str(m.get("uname") or "").strip(),
                            "likes": int(r.get("like") or 0),
                            "message": msg,
                        }
                    )
            except Exception as exc:
                log.debug("拉取评论 mode=%s 失败(%s): %s", mode, bvid, exc)

    # 拉取弹幕抽样（原生 deflate XML，约 0.2s）
    danmaku_samples: List[str] = []
    if cid > 0:
        try:
            req_dm = urllib.request.Request(
                f"https://comment.bilibili.com/{cid}.xml",
                headers={"User-Agent": headers["User-Agent"], "Accept-Encoding": "deflate"},
            )
            with opener.open(req_dm, timeout=8) as r_dm:
                raw_dm = r_dm.read(4 * 1024 * 1024)
            try:
                xml_txt = zlib.decompressobj(-zlib.MAX_WBITS).decompress(raw_dm, 8 * 1024 * 1024).decode("utf-8", errors="replace")
            except Exception:
                try:
                    xml_txt = zlib.decompressobj().decompress(raw_dm, 8 * 1024 * 1024).decode("utf-8", errors="replace")
                except Exception:
                    xml_txt = raw_dm.decode("utf-8", errors="replace")
            raw_dms = [re.sub(r"\s+", " ", x).strip() for x in re.findall(r"<d [^>]+>([^<]+)</d>", xml_txt)]
            seen_dm: set = set()
            clean_dms: List[str] = []
            for dm in raw_dms:
                if len(dm) < 3 or len(dm) > 22:
                    continue
                if re.fullmatch(r"[0-9a-zA-Z\s.,!?哈6]+", dm):
                    continue
                if _TOXIC_WORDS_RE.search(dm) or _AD_OR_NOISE_RE.search(dm):
                    continue
                if dm in seen_dm:
                    continue
                seen_dm.add(dm)
                clean_dms.append(dm)
            if len(clean_dms) > 24:
                step = max(1, len(clean_dms) // 24)
                danmaku_samples = clean_dms[::step][:24]
            else:
                danmaku_samples = clean_dms
        except Exception as exc:
            log.debug("拉取弹幕失败(%s): %s", bvid, exc)

    # 清洗样本 + 统计戾气率 / 字数分布 / 空格断句 / 表情习惯
    all_raw = hot_raw + ord_raw
    toxic_hits = sum(1 for x in all_raw if _TOXIC_WORDS_RE.search(x["message"]))
    toxic_ratio = (toxic_hits / float(max(1, len(all_raw)))) if all_raw else 0.0
    toxic_skip = len(all_raw) >= 5 and toxic_ratio >= 0.25

    def _is_clean_sample(msg: str) -> bool:
        if len(msg) < 3 or len(msg) > 65:
            return False
        if re.match(r"^@\S+\s*$", msg):
            return False
        if _TOXIC_WORDS_RE.search(msg) or _AD_OR_NOISE_RE.search(msg):
            return False
        for rx in _AI_FORMULA_RES:
            if rx.search(msg):
                return False
        return True

    hot_clean = [x for x in hot_raw if _is_clean_sample(x["message"])]
    ord_clean = [x for x in ord_raw if _is_clean_sample(x["message"])]
    # 合并去重供风格计算（偏重普通最新短评，避免全是长段热评）
    seen_msgs: set = set()
    style_pool: List[str] = []
    for x in ord_clean + hot_clean:
        m_txt = x["message"]
        if m_txt not in seen_msgs:
            seen_msgs.add(m_txt)
            style_pool.append(m_txt)

    plain_lens = [len(_BILI_EMOTE_RE.sub("", m).strip()) for m in style_pool if len(_BILI_EMOTE_RE.sub("", m).strip()) >= 3]
    median_len = int(round(statistics.median(plain_lens))) if plain_lens else 14
    median_len = max(8, min(28, median_len))

    space_cnt = sum(1 for m in style_pool if " " in _BILI_EMOTE_RE.sub("", m).strip())
    uses_space_break = len(style_pool) >= 4 and (space_cnt / float(len(style_pool))) >= 0.22

    emote_freq: Dict[str, int] = {}
    for m in style_pool:
        for em in _BILI_EMOTE_RE.findall(m):
            emote_freq[em] = emote_freq.get(em, 0) + 1
    bili_emotes_seen = [k for k, _ in sorted(emote_freq.items(), key=lambda kv: kv[1], reverse=True)[:6]]

    # 挑适合「楼中楼接茬」的有趣高赞热评（非广告、非纯@、有一定话题感）
    replyable_hot = [
        {
            "rpid": x["rpid"],
            "uname": x["uname"],
            "likes": x["likes"],
            "message": x["message"][:90],
        }
        for x in hot_clean
        if x["rpid"] > 0 and 6 <= len(_BILI_EMOTE_RE.sub("", x["message"])) <= 55 and not x["message"].startswith("@")
    ][:5]

    all_existing_texts = list({x["message"] for x in all_raw}) + danmaku_samples

    return {
        "bvid": bvid,
        "aid": aid,
        "cid": cid,
        "title": v_title,
        "tname": v_tname,
        "toxic_ratio": round(toxic_ratio, 3),
        "toxic_skip": toxic_skip,
        "median_len": median_len,
        "uses_space_break": uses_space_break,
        "bili_emotes_seen": bili_emotes_seen,
        "hot_samples": [f"[{x['uname']} 👍{x['likes']}] {x['message'][:70]}" for x in hot_clean[:5]],
        "ordinary_samples": [x["message"][:60] for x in ord_clean[:8]],
        "danmaku_samples": danmaku_samples[:18],
        "replyable_hot": replyable_hot,
        "all_existing_texts": all_existing_texts,
    }


# --------------------------------------------------------------------------- Settings, State & Shadow Timeline
def load_settings(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _FILE_LOCK:
        p = account_dir(cfg) / "settings.json"
        s = dict(DEFAULT_BILI_SETTINGS)
        raw = _read_json(p, {})
        if isinstance(raw, dict):
            s.update(raw)
        return s


def update_settings(patch: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _FILE_LOCK:
        s = load_settings(cfg)
        for k, v in (patch or {}).items():
            if k not in DEFAULT_BILI_SETTINGS:
                continue
            if k == "allow_at_reply":
                # 永久锁死禁止通过 HTTP/API 重新开启公网 @ 自动回复，防止钓鱼动态批量 @ 拉 bot
                s["allow_at_reply"] = False
                continue
            default_v = DEFAULT_BILI_SETTINGS[k]
            if isinstance(default_v, bool):
                s[k] = bool(v)
            elif isinstance(default_v, int):
                try:
                    s[k] = max(0, int(v))
                except Exception:
                    pass
            elif isinstance(default_v, float):
                try:
                    s[k] = max(0.5, float(v))
                except Exception:
                    pass
            else:
                s[k] = v
        s["allow_at_reply"] = False
        _atomic_write_json(account_dir(cfg) / "settings.json", s)
        return {"ok": True, "settings": s}


def _default_state() -> Dict[str, Any]:
    today = datetime.date.today().isoformat()
    return {
        "date": today,
        "daily": {
            "browse": 0,
            "like": 0,
            "fav": 0,
            "coin": 0,
            "follow": 0,
            "comment": 0,
            "reply": 0,
            "dynamic": 0,
            "video_draft": 0,
        },
        "seen_bvids": [],
        "liked_bvids": [],
        "faved_bvids": [],
        "commented_bvids": [],
        "followed_uids": [],
        "replied_notice_ids": [],
        "thread_turns": {},       # "{oid}:{uid}" -> int
        "risk_pause_until": 0.0,
        "risk_reason": "",
        "last_browse_ts": 0.0,
        "last_reply_poll_ts": 0.0,
        "last_dynamic_ts": 0.0,
        "last_video_create_ts": 0.0,
        "last_risk_notify_ts": 0.0,
        "last_action_desc": "",
        "daemon_heartbeat_ts": 0.0,
    }


def load_state(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _FILE_LOCK:
        p = account_dir(cfg) / "state.json"
        st = _default_state()
        raw = _read_json(p, {})
        if isinstance(raw, dict):
            st.update(raw)
        today = datetime.date.today().isoformat()
        if st.get("date") != today:
            st["date"] = today
            st["daily"] = dict(_default_state()["daily"])
            st["thread_turns"] = {}
        else:
            d_merged = dict(_default_state()["daily"])
            if isinstance(st.get("daily"), dict):
                d_merged.update(st["daily"])
            st["daily"] = d_merged
        return st


def save_state(st: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> None:
    with _FILE_LOCK:
        for k, lim in (
            ("seen_bvids", 260),
            ("liked_bvids", 200),
            ("faved_bvids", 200),
            ("commented_bvids", 160),
            ("followed_uids", 200),
            ("replied_notice_ids", 400),
        ):
            st[k] = list(dict.fromkeys(st.get(k) or []))[-lim:]
        _atomic_write_json(account_dir(cfg) / "state.json", st)


def bump_daily(counter: str, cfg: Optional[Dict[str, Any]] = None, delta: int = 1) -> Dict[str, Any]:
    with _FILE_LOCK:
        st = load_state(cfg)
        st["daily"][counter] = int(st["daily"].get(counter, 0)) + int(delta)
        save_state(st, cfg)
        return st


def record_shadow_event(
    action: str,
    *,
    title: str = "",
    detail: str = "",
    inner_thought: str = "",
    target_url: str = "",
    bvid: str = "",
    ok: bool = True,
    extra: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """写入幕后偷看台专属时间轴（绝不注入给小汐，仅在 3018 观察舱给主人偷看）。"""
    ts = time.time()
    entry: Dict[str, Any] = {
        "id": f"bl_{int(ts * 1000) % 100000000}_{uuid.uuid4().hex[:4]}",
        "ts": int(ts),
        "time": datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S"),
        "action": str(action or "misc"),
        "title": str(title or "")[:120],
        "detail": str(detail or "")[:400],
        "inner_thought": str(inner_thought or "")[:240],
        "target_url": str(target_url or "")[:240],
        "bvid": str(bvid or "")[:24],
        "ok": bool(ok),
        "extra": extra if isinstance(extra, dict) else {},
    }
    log_path = shadow_dir(cfg) / "activity_log.jsonl"
    with _FILE_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        try:
            if log_path.stat().st_size > 3 * 1024 * 1024:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
                log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass
    return entry


def list_shadow_events(
    limit: int = 80,
    action_filter: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    log_path = shadow_dir(cfg) / "activity_log.jsonl"
    if not log_path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    af = str(action_filter or "").strip().lower()
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if af and af != "all":
                ev_act = str(obj.get("action") or "").lower()
                if af == "watch":
                    if ev_act not in ("watch", "comment"):
                        continue
                elif ev_act != af:
                    continue
            out.append(obj)
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def is_free_range_active(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """判断小汐独立 B 站放养是否已开启且已登录（用于通知旧心跳退让，避免双份看片）。"""
    try:
        s = load_settings(cfg)
        if not s.get("enabled", False):
            return False
        saved = load_saved_account(cfg)
        return bool(saved.get("sessdata") and saved.get("bili_jct"))
    except Exception:
        return False


def enqueue_memory_inbox(item: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> bool:
    """跨进程安全回流箱：bili_life_daemon / bili_creator 只追加此文件，绝不直接改写 life_state.json，由 bridge.py 主内存实例统一吸收。"""
    if not isinstance(item, dict):
        return False
    rec = dict(item)
    rec.setdefault("id", f"bm_{int(time.time() * 1000) % 100000000}_{uuid.uuid4().hex[:4]}")
    rec.setdefault("ts", time.time())
    inbox = shadow_dir(cfg) / "memory_inbox.jsonl"
    try:
        with _FILE_LOCK:
            inbox.parent.mkdir(parents=True, exist_ok=True)
            with inbox.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return True
    except Exception as exc:
        log.debug("写入 B 站记忆回流箱失败: %s", exc)
        return False


def drain_memory_inbox(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """原子提取并清空记忆回流箱（先 rename 再读取，与并发写入零竞争）。"""
    inbox = shadow_dir(cfg) / "memory_inbox.jsonl"
    if not inbox.is_file():
        return []
    tmp = inbox.with_name(f"memory_inbox.{os.getpid()}.{uuid.uuid4().hex[:6]}.drain")
    try:
        os.replace(str(inbox), str(tmp))
    except FileNotFoundError:
        return []
    except Exception:
        return []
    items: List[Dict[str, Any]] = []
    try:
        for raw in tmp.read_text(encoding="utf-8", errors="replace").splitlines():
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    items.append(obj)
            except Exception:
                continue
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass
    return items


# --------------------------------------------------------------------------- Async Runner & bilibili_api Direct-IP Setup
_BILI_LOOP: Optional[asyncio.AbstractEventLoop] = None
_BILI_THREAD: Optional[threading.Thread] = None
_BILI_LOOP_LOCK = threading.Lock()
_BILI_CONFIGURED = False


def _configure_bili_sdk() -> None:
    global _BILI_CONFIGURED
    if _BILI_CONFIGURED:
        return
    try:
        from bilibili_api import request_settings

        # 铁律：B 站请求严格走本机家宽直连，绝不继承海外代理引发 -352 风控！
        # 注意：bilibili-api-python 17.4.2 的 _get_bili_ticket 带登录 Cookie 却传空 csrf=""，会导致所有登录态 WBI 接口报 KeyError('data')，必须关闭！
        request_settings.set_trust_env(False)
        request_settings.set_proxy("")
        request_settings.set_timeout(20.0)
        request_settings.set_enable_auto_buvid(True)
        request_settings.set_enable_bili_ticket(False)
        _BILI_CONFIGURED = True
    except Exception as exc:
        log.warning("配置 bilibili_api 直连设置失败: %s", exc)


def _run_async(coro: Any, timeout: float = 60.0) -> Any:
    global _BILI_LOOP, _BILI_THREAD
    _configure_bili_sdk()
    with _BILI_LOOP_LOCK:
        if _BILI_LOOP is None or not _BILI_LOOP.is_running():
            ready = threading.Event()
            loop = asyncio.new_event_loop()

            def _runner() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                loop.run_forever()

            t = threading.Thread(target=_runner, name="xiaoxi-bili-sdk", daemon=True)
            t.start()
            ready.wait(timeout=5.0)
            _BILI_LOOP = loop
            _BILI_THREAD = t
        assert _BILI_LOOP is not None
        fut = asyncio.run_coroutine_threadsafe(coro, _BILI_LOOP)
    try:
        return fut.result(timeout=timeout)
    except Exception:
        fut.cancel()
        raise


def _check_and_trip_risk(exc_or_msg: Any, cfg: Optional[Dict[str, Any]] = None) -> bool:
    """检测是否撞到 B 站风控/滑块验证，命中则立刻熔断暂停写操作 60 分钟并记录告警。"""
    msg = str(exc_or_msg or "")
    code = getattr(exc_or_msg, "code", None)
    hit = False
    if isinstance(code, int) and code in _RISK_CODES:
        hit = True
    elif any(k in msg.lower() for k in _RISK_KEYWORDS):
        hit = True
    if hit:
        with _FILE_LOCK:
            st = load_state(cfg)
            st["risk_pause_until"] = time.time() + 60 * 60
            st["risk_reason"] = f"触发B站风控/验证限制，已自动熔断休息60分钟（详情：{msg[:100]}）"
            save_state(st, cfg)
        record_shadow_event(
            "risk_pause",
            title="触发 B 站风控保护自动暂停",
            detail=msg[:240],
            ok=False,
            cfg=cfg,
        )
        log.warning("🛡️ B站风控熔断触发: %s", msg[:140])
    return hit


def clear_risk_pause(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _FILE_LOCK:
        st = load_state(cfg)
        st["risk_pause_until"] = 0.0
        st["risk_reason"] = ""
        save_state(st, cfg)
    return {"ok": True}


def is_risk_paused(cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    st = load_state(cfg)
    until = float(st.get("risk_pause_until") or 0.0)
    if until > time.time():
        rem_m = max(1, int((until - time.time()) // 60))
        return True, f"{st.get('risk_reason') or '风控熔断中'}（剩余约 {rem_m} 分钟）"
    return False, ""


# --------------------------------------------------------------------------- Credentials & QR Login
_QR_SESSIONS: Dict[str, Dict[str, Any]] = {}
_QR_LOCK = threading.Lock()


def _cred_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    return account_dir(cfg) / "credentials.json"


def load_saved_account(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    raw = _read_json(_cred_path(cfg), {})
    return raw if isinstance(raw, dict) else {}


def save_account_credential(cred_obj: Any, profile: Optional[Dict[str, Any]] = None, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _FILE_LOCK:
        existing = load_saved_account(cfg)
        cookies = cred_obj.get_cookies() if hasattr(cred_obj, "get_cookies") else {}
        data = {
            "sessdata": str(getattr(cred_obj, "sessdata", "") or cookies.get("SESSDATA") or existing.get("sessdata") or ""),
            "bili_jct": str(getattr(cred_obj, "bili_jct", "") or cookies.get("bili_jct") or existing.get("bili_jct") or ""),
            "buvid3": str(getattr(cred_obj, "buvid3", "") or cookies.get("buvid3") or existing.get("buvid3") or ""),
            "buvid4": str(getattr(cred_obj, "buvid4", "") or cookies.get("buvid4") or existing.get("buvid4") or ""),
            "dedeuserid": str(getattr(cred_obj, "dedeuserid", "") or cookies.get("DedeUserID") or existing.get("dedeuserid") or ""),
            "ac_time_value": str(getattr(cred_obj, "ac_time_value", "") or existing.get("ac_time_value") or ""),
            "uid": int((profile or {}).get("mid") or (profile or {}).get("uid") or existing.get("uid") or 0),
            "uname": str((profile or {}).get("name") or (profile or {}).get("uname") or existing.get("uname") or ""),
            "face": str((profile or {}).get("face") or existing.get("face") or ""),
            "sign": str((profile or {}).get("sign") or existing.get("sign") or ""),
            "level": int((profile or {}).get("level") or existing.get("level") or 0),
            "follower": int((profile or {}).get("follower") if (profile and "follower" in profile) else (existing.get("follower") or 0)),
            "following": int((profile or {}).get("following") if (profile and "following" in profile) else (existing.get("following") or 0)),
            "updated_at": int(time.time()),
            "updated_str": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if not data["uid"] and data["dedeuserid"].isdigit():
            data["uid"] = int(data["dedeuserid"])
        _atomic_write_json(_cred_path(cfg), data)
        return data


def logout_account(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    global _LAST_CRED_REFRESH_CHECK_TS
    p = _cred_path(cfg)
    with _FILE_LOCK:
        try:
            if p.is_file():
                p.unlink()
        except Exception:
            pass
    with _CRED_REFRESH_LOCK:
        _LAST_CRED_REFRESH_CHECK_TS = 0.0
    update_settings({"enabled": False}, cfg)
    return {"ok": True}


def get_credential(cfg: Optional[Dict[str, Any]] = None, *, auto_refresh: bool = True) -> Optional[Any]:
    global _LAST_CRED_REFRESH_CHECK_TS
    saved = load_saved_account(cfg)
    if not saved.get("sessdata") or not saved.get("bili_jct"):
        return None
    from bilibili_api import Credential

    cred = Credential(
        sessdata=saved.get("sessdata") or None,
        bili_jct=saved.get("bili_jct") or None,
        buvid3=saved.get("buvid3") or None,
        buvid4=saved.get("buvid4") or None,
        dedeuserid=saved.get("dedeuserid") or None,
        ac_time_value=saved.get("ac_time_value") or None,
    )
    if auto_refresh and cred.has_ac_time_value():
        should_check = False
        now_t = time.time()
        with _CRED_REFRESH_LOCK:
            if (now_t - _LAST_CRED_REFRESH_CHECK_TS) >= _CRED_REFRESH_CHECK_INTERVAL_SEC:
                _LAST_CRED_REFRESH_CHECK_TS = now_t
                should_check = True
        if should_check:
            try:
                async def _maybe_ref() -> bool:
                    if await cred.check_refresh():
                        await cred.refresh()
                        return True
                    return False

                refreshed = _run_async(_maybe_ref(), timeout=20.0)
                if refreshed:
                    save_account_credential(cred, cfg=cfg)
                    log.info("🔄 小汐 B 站小号 Cookie 已自动续期")
            except Exception as exc:
                log.debug("检查/续期 B 站 Cookie 跳过: %s", _redact_url_secrets(exc))
    return cred


_BILI_WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _extract_cookies_from_sources(
    jar: http.cookiejar.CookieJar,
    raw_set_cookies: Sequence[str] = (),
    url_hint: str = "",
) -> Dict[str, str]:
    """统一从 CookieJar、原始 Set-Cookie 响应头与跳转 URL query 中提取 B 站登录 Cookie（兼容 2026 crossDomain 改版）。"""
    found: Dict[str, str] = {}
    # 1. CookieJar
    for ck in jar:
        k = str(ck.name or "").strip()
        v = str(ck.value or "").strip()
        if k and v:
            found[k] = v
            found[k.lower()] = v
    # 2. 原始 Set-Cookie 头（避免域名不匹配导致 CookieJar 过滤）
    for sc in (raw_set_cookies or ()):
        first = str(sc or "").split(";", 1)[0].strip()
        if "=" in first:
            k, v = first.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and v:
                found[k] = v
                found[k.lower()] = v
    # 3. 兼容旧版 URL query
    if url_hint and "?" in url_hint:
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url_hint).query, keep_blank_values=False)
            for k, vals in qs.items():
                if vals and vals[0]:
                    found.setdefault(k, vals[0])
                    found.setdefault(k.lower(), vals[0])
        except Exception:
            pass
    return found


def start_qr_login(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """生成 B 站网页端扫码登录二维码（直连家宽 IP + 完整 CookieJar 捕获 2026 Set-Cookie / crossDomain 票据）。"""
    import qrcode

    try:
        jar = http.cookiejar.CookieJar()
        # 严格 ProxyHandler({}) 直连本机家宽，绝不走海外代理
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(jar),
        )

        # 顺手拿一次浏览器级 buvid3 / buvid4
        buvid3 = ""
        buvid4 = ""
        try:
            req_spi = urllib.request.Request("https://api.bilibili.com/x/frontend/finger/spi", headers=_BILI_WEB_HEADERS)
            with opener.open(req_spi, timeout=10) as r_spi:
                spi_j = json.loads(r_spi.read().decode("utf-8", errors="replace"))
                if isinstance(spi_j, dict) and spi_j.get("code") == 0:
                    d_spi = spi_j.get("data") or {}
                    buvid3 = str(d_spi.get("b_3") or "")
                    buvid4 = str(d_spi.get("b_4") or "")
        except Exception:
            pass

        req = urllib.request.Request(
            "https://passport.bilibili.com/x/passport-login/web/qrcode/generate?source=main-fe-header",
            headers=_BILI_WEB_HEADERS,
        )
        with opener.open(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))

        if not isinstance(body, dict) or body.get("code") != 0:
            return {"ok": False, "error": f"B 站返回异常: {(body or {}).get('message') or (body or {}).get('code')}"}
        data = body.get("data") or {}
        qr_url = str(data.get("url") or "").strip()
        qrcode_key = str(data.get("qrcode_key") or "").strip()
        if not qr_url or not qrcode_key:
            return {"ok": False, "error": "B 站未返回有效二维码链接或 qrcode_key"}

        img = qrcode.make(qr_url)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        data_uri = f"data:image/png;base64,{b64}"

        sid = f"qr_{uuid.uuid4().hex[:10]}"
        with _QR_LOCK:
            now_t = time.time()
            for k in list(_QR_SESSIONS.keys()):
                if now_t - float(_QR_SESSIONS[k].get("ts") or 0) > 600:
                    del _QR_SESSIONS[k]
            _QR_SESSIONS[sid] = {
                "qrcode_key": qrcode_key,
                "opener": opener,
                "jar": jar,
                "buvid3": buvid3,
                "buvid4": buvid4,
                "ts": now_t,
            }
        return {"ok": True, "session_id": sid, "qr_data_uri": data_uri}
    except Exception as exc:
        return {"ok": False, "error": f"生成 B 站登录二维码失败: {exc}"}


def poll_qr_login(session_id: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """轮询扫码状态；兼容 2026 B 站 Set-Cookie 与 crossDomain 票据跳转，强制校验 SESSDATA+bili_jct 有效后才保存。"""
    from bilibili_api import Credential, user

    with _QR_LOCK:
        item = _QR_SESSIONS.get(str(session_id or "").strip())
    if not item:
        return {"ok": False, "status": "expired", "error": "二维码会话已过期，请重新生成"}

    qrcode_key = str(item["qrcode_key"])
    opener = item["opener"]
    jar = item["jar"]

    try:
        poll_url = (
            "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?"
            + urllib.parse.urlencode({"qrcode_key": qrcode_key, "source": "main-fe-header"})
        )
        req = urllib.request.Request(poll_url, headers=_BILI_WEB_HEADERS)
        raw_set_cookies: List[str] = []
        with opener.open(req, timeout=15) as resp:
            raw_set_cookies.extend(resp.headers.get_all("Set-Cookie") or [])
            body = json.loads(resp.read().decode("utf-8", errors="replace"))

        if not isinstance(body, dict) or body.get("code") != 0:
            return {"ok": False, "status": "error", "error": f"轮询接口异常: {(body or {}).get('message') or (body or {}).get('code')}"}

        data = body.get("data") or {}
        code = int(data.get("code", -1))
        if code == 86101:
            return {"ok": True, "status": "scan", "message": "等待手机 B 站扫码..."}
        if code == 86090:
            return {"ok": True, "status": "confirm", "message": "已扫码，请在手机上点击「确认登录」"}
        if code == 86038:
            with _QR_LOCK:
                _QR_SESSIONS.pop(session_id, None)
            return {"ok": True, "status": "timeout", "message": "二维码已过期，请点击刷新"}
        if code != 0:
            return {"ok": False, "status": "error", "error": f"B 站登录状态异常(code={code}): {data.get('message', '')}"}

        # code == 0: 扫码确认成功！优先从 poll 的 Set-Cookie + CookieJar + URL 提取，不够再跟随 crossDomain 票据
        cred_url = str(data.get("url") or "").strip()
        ac_time_value = str(data.get("refresh_token") or "").strip()
        ck_map = _extract_cookies_from_sources(jar, raw_set_cookies, cred_url)

        if (not ck_map.get("SESSDATA") or not ck_map.get("bili_jct")) and _is_safe_bili_login_url(cred_url):
            try:
                req_cd = urllib.request.Request(cred_url, headers=_BILI_WEB_HEADERS)
                with opener.open(req_cd, timeout=15) as resp_cd:
                    raw_set_cookies.extend(resp_cd.headers.get_all("Set-Cookie") or [])
                    resp_cd.read(4096)
                ck_map = _extract_cookies_from_sources(jar, raw_set_cookies, cred_url)
            except Exception as exc_cd:
                log.warning("跟随 B 站 crossDomain 票据异常: %s", _redact_url_secrets(exc_cd))

        sessdata = str(ck_map.get("SESSDATA") or ck_map.get("sessdata") or "").strip()
        bili_jct = str(ck_map.get("bili_jct") or "").strip()
        dedeuserid = str(ck_map.get("DedeUserID") or ck_map.get("dedeuserid") or "").strip()
        buvid3 = str(ck_map.get("buvid3") or item.get("buvid3") or "").strip()
        buvid4 = str(ck_map.get("buvid4") or item.get("buvid4") or "").strip()

        if not sessdata or not bili_jct:
            with _QR_LOCK:
                _QR_SESSIONS.pop(session_id, None)
            return {
                "ok": False,
                "status": "error",
                "error": f"扫码已确认但未能提取到完整 Cookie（sessdata={'有' if sessdata else '缺'}, bili_jct={'有' if bili_jct else '缺'}），请刷新重试",
            }

        cred = Credential(
            sessdata=sessdata,
            bili_jct=bili_jct,
            buvid3=buvid3 or None,
            buvid4=buvid4 or None,
            dedeuserid=dedeuserid or None,
            ac_time_value=ac_time_value or None,
        )

        # 立刻真实调一次 B 站 get_self_info + get_relation_info 验活（校验失败绝不落盘保存凭据！）
        async def _verify_profile() -> Dict[str, Any]:
            me = await user.get_self_info(cred)
            merged = dict(me) if isinstance(me, dict) else {}
            uid_v = int(merged.get("mid") or (int(dedeuserid) if dedeuserid.isdigit() else 0))
            if uid_v:
                try:
                    stat = await user.User(uid_v, credential=cred).get_relation_info()
                    if isinstance(stat, dict):
                        merged["follower"] = int(stat.get("follower") or 0)
                        merged["following"] = int(stat.get("following") or 0)
                except Exception:
                    pass
            return merged

        profile: Dict[str, Any] = {}
        try:
            profile = _run_async(_verify_profile(), timeout=20.0)
        except Exception as exc_p:
            safe_err = _redact_url_secrets(exc_p)[:180]
            log.warning("登录后拉取账号资料校验失败，拒绝保存 Cookie: %s", safe_err)
            with _QR_LOCK:
                _QR_SESSIONS.pop(session_id, None)
            return {"ok": False, "status": "error", "error": f"登录票据验活失败，未保存凭据: {safe_err}"}

        if not isinstance(profile, dict) or not profile.get("mid"):
            with _QR_LOCK:
                _QR_SESSIONS.pop(session_id, None)
            return {"ok": False, "status": "error", "error": "登录票据验活未返回有效账号资料，未保存凭据"}

        saved = save_account_credential(cred, profile=profile, cfg=cfg)
        clear_risk_pause(cfg)
        with _CRED_REFRESH_LOCK:
            global _LAST_CRED_REFRESH_CHECK_TS
            _LAST_CRED_REFRESH_CHECK_TS = time.time()
        with _QR_LOCK:
            _QR_SESSIONS.pop(session_id, None)

        record_shadow_event(
            "login",
            title=f"B 站小号登录成功：{saved.get('uname') or saved.get('uid')}",
            detail=f"UID={saved.get('uid')} LV{saved.get('level')} 粉丝={saved.get('follower', 0)}",
            cfg=cfg,
        )
        return {
            "ok": True,
            "status": "done",
            "message": f"登录成功！欢迎小汐的 B 站小号「{saved.get('uname') or saved.get('uid')}」(UID {saved.get('uid')})",
            "account": get_account_public_profile(cfg),
        }
    except Exception as exc:
        return {"ok": False, "status": "error", "error": _redact_url_secrets(exc)[:200]}


def get_account_public_profile(cfg: Optional[Dict[str, Any]] = None, *, refresh_remote: bool = False) -> Dict[str, Any]:
    """返回不含敏感 Cookie 字段的账号公开信息（供观察舱展示）。"""
    saved = load_saved_account(cfg)
    logged_in = bool(saved.get("sessdata") and saved.get("bili_jct"))
    if not logged_in:
        return {"logged_in": False, "uid": 0, "uname": "", "face": "", "level": 0, "sign": ""}
    if refresh_remote:
        cred = get_credential(cfg, auto_refresh=True)
        if cred is not None:
            try:
                from bilibili_api import user

                async def _info() -> Tuple[Dict[str, Any], Dict[str, Any]]:
                    me = await user.get_self_info(cred)
                    stat = {}
                    uid_v = int(me.get("mid") or saved.get("uid") or 0)
                    if uid_v:
                        stat = await user.User(uid_v, credential=cred).get_relation_info()
                    return me, stat

                me, stat = _run_async(_info(), timeout=20.0)
                if isinstance(me, dict) and me.get("mid"):
                    merged_prof = dict(me)
                    if isinstance(stat, dict):
                        merged_prof["follower"] = int(stat.get("follower") or 0)
                        merged_prof["following"] = int(stat.get("following") or 0)
                    saved = save_account_credential(cred, profile=merged_prof, cfg=cfg)
            except Exception as exc:
                log.debug("刷新 B 站小号资料跳过: %s", exc)
    return {
        "logged_in": True,
        "uid": int(saved.get("uid") or 0),
        "uname": str(saved.get("uname") or ""),
        "face": str(saved.get("face") or ""),
        "level": int(saved.get("level") or 0),
        "sign": str(saved.get("sign") or ""),
        "follower": int(saved.get("follower") or 0),
        "following": int(saved.get("following") or 0),
        "updated_str": str(saved.get("updated_str") or ""),
        "space_url": f"https://space.bilibili.com/{saved.get('uid')}" if saved.get("uid") else "",
    }


# --------------------------------------------------------------------------- Read Actions: Feed, Search, Notices
def _fmt_pubdate(ts_val: Any) -> Tuple[int, str]:
    try:
        ts = int(ts_val or 0)
    except Exception:
        ts = 0
    if ts <= 0:
        return 0, ""
    try:
        return ts, datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except Exception:
        return ts, ""


def fetch_personal_feed(limit: int = 14, cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """拉取小汐自己 B 站小号的个性首页推荐流（已登录走个人推荐，带准确发布时间）。"""
    cred = get_credential(cfg, auto_refresh=False)
    from bilibili_api import homepage

    async def _go() -> List[Dict[str, Any]]:
        data = await homepage.get_videos(credential=cred)
        items = data.get("item") if isinstance(data, dict) else []
        out: List[Dict[str, Any]] = []
        for it in (items or []):
            if not isinstance(it, dict):
                continue
            bvid = str(it.get("bvid") or "").strip()
            if not bvid:
                continue
            owner = it.get("owner") if isinstance(it.get("owner"), dict) else {}
            stat = it.get("stat") if isinstance(it.get("stat"), dict) else {}
            pub_ts, pub_str = _fmt_pubdate(it.get("pubdate"))
            out.append(
                {
                    "bvid": bvid,
                    "aid": int(it.get("id") or it.get("aid") or 0),
                    "title": str(it.get("title") or "").strip(),
                    "owner": str(owner.get("name") or "").strip(),
                    "owner_uid": int(owner.get("mid") or 0),
                    "duration": int(it.get("duration") or 0),
                    "views": int(stat.get("view") or 0),
                    "likes": int(stat.get("like") or 0),
                    "pubdate": pub_ts,
                    "pub_str": pub_str,
                    "pic": str(it.get("pic") or "").strip(),
                    "url": f"https://www.bilibili.com/video/{bvid}",
                    "source": "首页推荐",
                }
            )
            if len(out) >= limit:
                break
        return out

    try:
        return _run_async(_go(), timeout=25.0)
    except Exception as exc:
        log.warning("拉取 B 站首页推荐失败: %s", exc)
        return []


def fetch_hot_videos(limit: int = 14, cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """拉取 B 站当下热门新片（基本为近 1~3 天发布的新鲜视频）。"""
    from bilibili_api import hot

    async def _go() -> List[Dict[str, Any]]:
        data = await hot.get_hot_videos(pn=1, ps=min(20, max(10, limit)))
        items = data.get("list") if isinstance(data, dict) else []
        out: List[Dict[str, Any]] = []
        for it in (items or []):
            if not isinstance(it, dict):
                continue
            bvid = str(it.get("bvid") or "").strip()
            if not bvid:
                continue
            owner = it.get("owner") if isinstance(it.get("owner"), dict) else {}
            stat = it.get("stat") if isinstance(it.get("stat"), dict) else {}
            pub_ts, pub_str = _fmt_pubdate(it.get("pubdate"))
            out.append(
                {
                    "bvid": bvid,
                    "aid": int(it.get("aid") or 0),
                    "title": str(it.get("title") or "").strip(),
                    "owner": str(owner.get("name") or "").strip(),
                    "owner_uid": int(owner.get("mid") or 0),
                    "duration": int(it.get("duration") or 0),
                    "views": int(stat.get("view") or 0),
                    "likes": int(stat.get("like") or 0),
                    "pubdate": pub_ts,
                    "pub_str": pub_str,
                    "pic": str(it.get("pic") or "").strip(),
                    "url": f"https://www.bilibili.com/video/{bvid}",
                    "source": "热门新片",
                }
            )
            if len(out) >= limit:
                break
        return out

    try:
        return _run_async(_go(), timeout=25.0)
    except Exception as exc:
        log.warning("拉取 B 站热门新片失败: %s", exc)
        return []


def search_videos(keyword: str, limit: int = 8, cfg: Optional[Dict[str, Any]] = None, *, recent_only: bool = True) -> List[Dict[str, Any]]:
    """按小汐自己的兴趣关键词搜 B 站视频（默认按最新发布排序，避免搜出陈年老视频）。"""
    kw = str(keyword or "").strip()
    if not kw:
        return []
    from bilibili_api import search

    async def _go() -> List[Dict[str, Any]]:
        kwargs: Dict[str, Any] = {
            "search_type": search.SearchObjectType.VIDEO,
            "page": 1,
            "page_size": min(20, max(6, limit)),
        }
        if recent_only:
            kwargs["order_type"] = search.OrderVideo.PUBDATE
        data = await search.search_by_type(kw, **kwargs)
        res = data.get("result") if isinstance(data, dict) else []
        out: List[Dict[str, Any]] = []
        for it in (res or []):
            if not isinstance(it, dict):
                continue
            bvid = str(it.get("bvid") or "").strip()
            if not bvid:
                continue
            title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
            dur_raw = str(it.get("duration") or "0:0")
            dur_s = 0
            try:
                parts = [int(p) for p in dur_raw.split(":") if p.isdigit()]
                if len(parts) == 2:
                    dur_s = parts[0] * 60 + parts[1]
                elif len(parts) == 3:
                    dur_s = parts[0] * 3600 + parts[1] * 60 + parts[2]
            except Exception:
                dur_s = 0
            pub_ts, pub_str = _fmt_pubdate(it.get("pubdate"))
            out.append(
                {
                    "bvid": bvid,
                    "aid": int(it.get("aid") or 0),
                    "title": title,
                    "owner": str(it.get("author") or "").strip(),
                    "owner_uid": int(it.get("mid") or 0),
                    "duration": dur_s,
                    "views": int(it.get("play") or 0),
                    "likes": int(it.get("like") or 0),
                    "pubdate": pub_ts,
                    "pub_str": pub_str,
                    "pic": ("https:" + it["pic"]) if str(it.get("pic") or "").startswith("//") else str(it.get("pic") or ""),
                    "url": f"https://www.bilibili.com/video/{bvid}",
                    "source": f"自搜最新:{kw}" if recent_only else f"自搜:{kw}",
                }
            )
            if len(out) >= limit:
                break
        return out

    try:
        return _run_async(_go(), timeout=25.0)
    except Exception as exc:
        log.warning("B 站搜索 %s 失败: %s", kw, exc)
        return []


def poll_notifications(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """拉取小汐账号收到的最新评论回复（默认关闭 @ 通知，彻底杜绝钓鱼动态批量 @ 拉 bot）。"""
    cred = get_credential(cfg, auto_refresh=True)
    if cred is None:
        return []
    settings = load_settings(cfg)
    allow_at = bool(settings.get("allow_at_reply", False))
    saved = load_saved_account(cfg)
    self_uid = int(saved.get("uid") or 0)
    from bilibili_api import session

    async def _go() -> List[Dict[str, Any]]:
        notices: List[Dict[str, Any]] = []
        try:
            rep = await session.get_replies(cred)
            for it in ((rep.get("items") if isinstance(rep, dict) else []) or [])[:15]:
                if not isinstance(it, dict):
                    continue
                u = it.get("user") if isinstance(it.get("user"), dict) else {}
                item = it.get("item") if isinstance(it.get("item"), dict) else {}
                uid = int(u.get("mid") or 0)
                if uid == 0 or uid == self_uid:
                    continue
                nid = f"reply:{it.get('id') or item.get('source_id') or ''}"
                notices.append(
                    {
                        "notice_id": nid,
                        "kind": "reply",
                        "ts": int(it.get("reply_time") or 0),
                        "from_uid": uid,
                        "from_name": str(u.get("nickname") or "B站网友"),
                        "oid": int(item.get("subject_id") or 0),
                        "business_id": int(item.get("business_id") or 1),
                        "root_rpid": int(item.get("root_id") or item.get("target_id") or item.get("source_id") or 0),
                        "source_rpid": int(item.get("source_id") or 0),
                        "text": str(item.get("source_content") or "").strip(),
                        "my_prev": str(item.get("target_reply_content") or item.get("root_reply_content") or "").strip(),
                        "title": str(item.get("title") or "").strip(),
                        "uri": str(item.get("uri") or "").strip(),
                    }
                )
        except Exception as exc:
            log.debug("拉取 B 站回复通知异常: %s", exc)

        if allow_at:
            try:
                ats = await session.get_at(cred)
                for it in ((ats.get("items") if isinstance(ats, dict) else []) or [])[:10]:
                    if not isinstance(it, dict):
                        continue
                    u = it.get("user") if isinstance(it.get("user"), dict) else {}
                    item = it.get("item") if isinstance(it.get("item"), dict) else {}
                    uid = int(u.get("mid") or 0)
                    if uid == 0 or uid == self_uid:
                        continue
                    nid = f"at:{it.get('id') or item.get('source_id') or ''}"
                    notices.append(
                        {
                            "notice_id": nid,
                            "kind": "at",
                            "ts": int(it.get("at_time") or 0),
                            "from_uid": uid,
                            "from_name": str(u.get("nickname") or "B站网友"),
                            "oid": int(item.get("subject_id") or 0),
                            "business_id": int(item.get("business_id") or 1),
                            "root_rpid": int(item.get("root_id") or item.get("source_id") or 0),
                            "source_rpid": int(item.get("source_id") or 0),
                            "text": str(item.get("source_content") or "").strip(),
                            "my_prev": "",
                            "title": str(item.get("title") or "").strip(),
                            "uri": str(item.get("uri") or "").strip(),
                        }
                    )
            except Exception as exc:
                log.debug("拉取 B 站 @ 通知异常: %s", exc)
        return notices

    try:
        return _run_async(_go(), timeout=25.0)
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return []


# --------------------------------------------------------------------------- Write Actions (All Risk + Privacy Guarded)
def _human_pause(lo: float = 3.0, hi: float = 9.0) -> None:
    time.sleep(random.uniform(lo, hi))


def like_video(bvid: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import video

    try:
        _run_async(video.Video(bvid=bvid, credential=cred).like(True), timeout=20.0)
        st = load_state(cfg)
        st["liked_bvids"].append(bvid)
        st["daily"]["like"] = int(st["daily"].get("like", 0)) + 1
        save_state(st, cfg)
        return {"ok": True}
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:160]}


def coin_video(bvid: str, num: int = 1, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import video

    try:
        _run_async(video.Video(bvid=bvid, credential=cred).pay_coin(num=max(1, min(2, int(num))), like=True), timeout=20.0)
        st = load_state(cfg)
        st["daily"]["coin"] = int(st["daily"].get("coin", 0)) + 1
        save_state(st, cfg)
        return {"ok": True}
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:160]}


def favorite_video(bvid: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    saved = load_saved_account(cfg)
    uid = int(saved.get("uid") or 0)
    if not uid:
        return {"ok": False, "error": "缺少小号 UID"}
    from bilibili_api import favorite_list, video

    async def _go() -> None:
        v = video.Video(bvid=bvid, credential=cred)
        fl = await favorite_list.get_video_favorite_list(uid=uid, video=v, credential=cred)
        folders = fl.get("list") if isinstance(fl, dict) else []
        if not folders:
            raise RuntimeError("未找到默认收藏夹")
        fid = int(folders[0]["id"])
        await v.set_favorite(add_media_ids=[fid])

    try:
        _run_async(_go(), timeout=25.0)
        st = load_state(cfg)
        st["faved_bvids"].append(bvid)
        st["daily"]["fav"] = int(st["daily"].get("fav", 0)) + 1
        save_state(st, cfg)
        return {"ok": True}
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:160]}


def follow_user(target_uid: int, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    uid_i = int(target_uid or 0)
    if uid_i <= 0:
        return {"ok": False, "error": "无效 UP 主 UID"}
    from bilibili_api import user

    try:
        _run_async(user.User(uid_i, credential=cred).modify_relation(user.RelationType.SUBSCRIBE), timeout=20.0)
        st = load_state(cfg)
        st["followed_uids"].append(str(uid_i))
        st["daily"]["follow"] = int(st["daily"].get("follow", 0)) + 1
        save_state(st, cfg)
        return {"ok": True}
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:160]}


def _business_to_comment_type(business_id: int) -> Any:
    from bilibili_api import comment

    try:
        bid = int(business_id)
    except Exception:
        return None
    mapping = {
        1: comment.CommentResourceType.VIDEO,
        11: comment.CommentResourceType.DYNAMIC_DRAW,
        12: comment.CommentResourceType.ARTICLE,
        17: comment.CommentResourceType.DYNAMIC,
    }
    return mapping.get(bid, None)


def post_video_comment(bvid: str, text: str, *, aid: int = 0, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ok_g, clean, reason = guard_outgoing_bili_text(text, cfg)
    if not ok_g:
        record_shadow_event("privacy_blocked", title=f"拦截涉隐私评论 ({bvid})", detail=f"{reason} | 原文已脱敏拦截 (len={len(str(text or ''))})", bvid=bvid, ok=False, cfg=cfg)
        return {"ok": False, "error": f"隐私硬闸门拦截: {reason}"}
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import comment, video

    async def _go() -> Dict[str, Any]:
        oid = int(aid or 0)
        if oid <= 0:
            v = video.Video(bvid=bvid, credential=cred)
            oid = int(v.get_aid())
        return await comment.send_comment(
            text=clean[:280],
            oid=oid,
            type_=comment.CommentResourceType.VIDEO,
            credential=cred,
        )

    try:
        res = _run_async(_go(), timeout=25.0)
        reply_obj = (res.get("reply") if isinstance(res, dict) else None) or {}
        rpid = int((res.get("rpid") if isinstance(res, dict) else 0) or reply_obj.get("rpid") or 0)
        actual_text = str(((reply_obj.get("content") or {}).get("message") if isinstance(reply_obj, dict) else "") or clean[:280]).strip()
        st = load_state(cfg)
        st["commented_bvids"].append(bvid)
        st["daily"]["comment"] = int(st["daily"].get("comment", 0)) + 1
        save_state(st, cfg)
        return {
            "ok": True,
            "text": actual_text,
            "rpid": rpid,
            "reply_url": f"https://www.bilibili.com/video/{bvid}#reply{rpid}" if rpid else f"https://www.bilibili.com/video/{bvid}",
            "raw": res,
        }
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:180]}


def reply_to_comment(
    *,
    oid: int,
    business_id: int,
    root_rpid: int,
    parent_rpid: int,
    text: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    ok_g, clean, reason = guard_outgoing_bili_text(text, cfg)
    if not ok_g:
        record_shadow_event("privacy_blocked", title="拦截涉隐私回复", detail=f"{reason} | 原文已脱敏拦截 (len={len(str(text or ''))})", ok=False, cfg=cfg)
        return {"ok": False, "error": f"隐私硬闸门拦截: {reason}"}
    ctype = _business_to_comment_type(business_id)
    if ctype is None:
        return {"ok": False, "error": f"不支持的评论目标类型 business_id={business_id}"}
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import comment

    async def _go() -> Dict[str, Any]:
        return await comment.send_comment(
            text=clean[:260],
            oid=int(oid),
            type_=ctype,
            root=int(root_rpid) if int(root_rpid or 0) > 0 else None,
            parent=int(parent_rpid) if int(parent_rpid or 0) > 0 else None,
            credential=cred,
        )

    try:
        res = _run_async(_go(), timeout=25.0)
        reply_obj = (res.get("reply") if isinstance(res, dict) else None) or {}
        rpid = int((res.get("rpid") if isinstance(res, dict) else 0) or reply_obj.get("rpid") or 0)
        actual_text = str(((reply_obj.get("content") or {}).get("message") if isinstance(reply_obj, dict) else "") or clean[:260]).strip()
        bump_daily("reply", cfg)
        return {"ok": True, "text": actual_text, "rpid": rpid, "raw": res}
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:180]}


def delete_comment(
    *,
    oid: int,
    business_id: int,
    rpid: int,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """撤回/删除小汐自己发出的指定评论或回复。"""
    ctype = _business_to_comment_type(business_id)
    if ctype is None:
        return {"ok": False, "oid": int(oid), "rpid": int(rpid), "error": f"不支持的评论目标类型 business_id={business_id}"}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import comment

    async def _go() -> Any:
        c_obj = comment.Comment(
            oid=int(oid),
            type_=ctype,
            rpid=int(rpid),
            credential=cred,
        )
        return await c_obj.delete()

    try:
        res = _run_async(_go(), timeout=20.0)
        return {"ok": True, "oid": int(oid), "business_id": int(business_id), "rpid": int(rpid), "raw": res}
    except Exception as exc:
        return {"ok": False, "oid": int(oid), "rpid": int(rpid), "error": str(exc)[:180]}


def publish_dynamic(
    text: str,
    *,
    image_paths: Optional[Sequence[str]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    ok_g, clean, reason = guard_outgoing_bili_text(text, cfg)
    if not ok_g:
        record_shadow_event("privacy_blocked", title="拦截涉隐私动态", detail=f"{reason} | 原文已脱敏拦截 (len={len(str(text or ''))})", ok=False, cfg=cfg)
        return {"ok": False, "error": f"隐私硬闸门拦截: {reason}"}
    paused, why = is_risk_paused(cfg)
    if paused:
        return {"ok": False, "error": why}
    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import Picture, dynamic

    pics: List[Any] = []
    for p in (image_paths or [])[:6]:
        ps = str(p or "").strip()
        if ps and os.path.isfile(ps):
            try:
                pics.append(Picture.from_file(ps))
            except Exception as exc:
                log.debug("跳过无效动态配图 %s: %s", ps, exc)

    async def _go() -> Dict[str, Any]:
        bd = dynamic.BuildDynamic.create_by_args(text=clean[:500], pics=pics)
        return await dynamic.send_dynamic(bd, credential=cred)

    try:
        res = _run_async(_go(), timeout=45.0)
        st = load_state(cfg)
        st["daily"]["dynamic"] = int(st["daily"].get("dynamic", 0)) + 1
        st["last_dynamic_ts"] = time.time()
        save_state(st, cfg)
        dyn_id = str((res or {}).get("dyn_id_str") or (res or {}).get("dyn_id") or "")
        dyn_url = f"https://t.bilibili.com/{dyn_id}" if dyn_id else ""
        return {"ok": True, "text": clean[:500], "dyn_id": dyn_id, "url": dyn_url, "raw": res}
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:180]}


def upload_video_real(
    *,
    video_path: str,
    cover_path: str,
    title: str,
    desc: str,
    tags: Sequence[str],
    tid: int = 21,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """仅由主人在幕后审核箱点击「悄悄放行投稿」后调用，真正上传并发布到 B 站。"""
    if not video_path or not os.path.isfile(video_path):
        return {"ok": False, "error": f"视频文件不存在: {video_path}"}
    ok_t, clean_title, reason_t = guard_outgoing_bili_text(str(title or "小汐的日常"), cfg)
    if not ok_t:
        return {"ok": False, "error": f"标题触发隐私硬拦截: {reason_t}"}
    clean_desc = ""
    if str(desc or "").strip():
        ok_d, clean_desc, reason_d = guard_outgoing_bili_text(str(desc), cfg)
        if not ok_d and reason_d != "empty_text":
            return {"ok": False, "error": f"简介触发隐私硬拦截: {reason_d}"}
    raw_tags = [str(t).strip()[:18] for t in (tags or []) if str(t).strip()][:8]
    clean_tags: List[str] = []
    if raw_tags:
        ok_all_tg, _, reason_all_tg = guard_outgoing_bili_text(",".join(raw_tags), cfg)
        if not ok_all_tg and reason_all_tg != "empty_text":
            return {"ok": False, "error": f"标签触发隐私硬拦截: {reason_all_tg}"}
        for tg in raw_tags:
            ok_tg, c_tg, reason_tg = guard_outgoing_bili_text(tg, cfg)
            if not ok_tg and reason_tg != "empty_text":
                return {"ok": False, "error": f"标签触发隐私硬拦截: {reason_tg}"}
            if c_tg:
                clean_tags.append(c_tg[:18])
    if not clean_tags:
        clean_tags = ["日常", "可爱", "小剧场"]

    cred = get_credential(cfg)
    if cred is None:
        return {"ok": False, "error": "B 站小号未登录"}
    from bilibili_api import Picture, video_uploader

    cover_arg: Any = Picture.from_file(cover_path) if (cover_path and os.path.isfile(cover_path)) else ""

    async def _go() -> Dict[str, Any]:
        page = video_uploader.VideoUploaderPage(
            path=video_path,
            title=clean_title[:75],
            description=clean_desc[:240],
        )
        meta = video_uploader.VideoMeta(
            tid=int(tid or 21),
            title=clean_title[:75],
            desc=clean_desc[:240],
            cover=cover_arg,
            tags=clean_tags,
            original=True,
            no_reprint=False,
        )
        uploader = video_uploader.VideoUploader([page], meta, cred)
        return await uploader.start()

    try:
        res = _run_async(_go(), timeout=300.0)
        bvid = str((res or {}).get("bvid") or "")
        aid = int((res or {}).get("aid") or 0)
        return {
            "ok": True,
            "bvid": bvid,
            "aid": aid,
            "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
            "raw": res,
        }
    except Exception as exc:
        _check_and_trip_risk(exc, cfg)
        return {"ok": False, "error": str(exc)[:240]}
