"""小汐拟人化情绪与关系状态引擎 V2（Emotion & Relation Engine）。

核心设计原则（融合实战伴侣工程经验并严格适配小汐人设与红线）：
1. 多情绪并存 + 绝对时间戳半衰期指数衰减：
   - intensity(now) = intensity * 0.5 ** ((now - since) / (half_life_min * 60))
   - 重启/换会话/定时器轮询绝不清空情绪；跌破 0.08 自然归于平静。
2. 平静时零注入，有波澜才给窄幅行为提示：
   - 平静且无未解决事件、无时段滤镜时，build_prompt_block() 返回空串 ""，零 Token 浪费、杜绝模型硬演心情；
   - 状态层只调语气与分寸，绝不改写小汐底色人格，也绝不动摇对主人 92~100 的爱意锚点。
3. 情绪按人分桶，彻底隔离群聊与私聊：
   - 自身底色情绪（干饭、玩游戏高光/翻车、看片、刚睡醒）放 self_emotions；
   - 互动情绪与争执事件按 QQ 号分桶放 relations[uid]，群里拌嘴绝不串台到主人私聊。
4. 多信号区分「玩笑互损」与「认真批评」+ 事件驱动一次性主动求和：
   - 玩笑/软化词减权，认真元信号加权；只有真实未解决争执才立项 needs_repair；
   - 未解决期间压制普通沙雕分享，并在浮动随机窗口后最多触发 1 次自然探头求和（不写保证书、没回就翻篇）。
5. 慢变量与跨天情绪回声：
   - 区分无聊与挂念度（missing_master）、起床气窗口（woke_up_at 25分钟）、深夜感性窗口（23:30~02:30 仅主人私聊）；
   - 记录每日最强情绪高光供睡前日记与次日早安自然衔接。
"""
from __future__ import annotations

import datetime
import json
import logging
import math
import os
import random
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("xiaoxi-emotion")

BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))
DEFAULT_MASTER_IDS = {"master", "100000001"}

DOUBT_PROMPT_THRESHOLD = 25.0
DOUBT_DECAY_FLOOR = 4.0
PROMISE_MAX_ACTIVE = 3
PROMISE_EXPIRE_DAYS = 14
PROMISE_OVERDUE_DAYS = 3
RECENT_HEAT_WINDOW_SEC = 10 * 60.0


def _resolve_memory_home(memory_home: Optional[str] = None) -> str:
    if memory_home:
        return str(memory_home)
    env_mh = os.environ.get("AGY_MEMORY_HOME") or os.environ.get("XIAOXI_MEMORY_HOME")
    if env_mh:
        return env_mh
    try:
        from platform_compat import default_memory_home

        return default_memory_home()
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")


def _dt_bj(ts: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(float(ts), tz=BJ_TZ)


def compute_heat_discount(recent_10m_count: int) -> float:
    """频率/热度折扣 1/(1 + n/12)，防止短时间连续刷水话撑爆正向情绪分。"""
    n = max(0, int(recent_10m_count or 0))
    return 1.0 / (1.0 + n / 12.0)


def _decayed_doubt_score(score: float, doubt_ts: float, now: float, kind: str = "") -> float:
    """疑心/轻酸/戒备分随时间平滑指数衰减，跌破阈值自然归零。"""
    val = float(score or 0.0)
    if val <= 0.0:
        return 0.0
    if not doubt_ts or doubt_ts <= 0.0:
        return round(_clamp(val, 0.0, 100.0), 2)
    dt_sec = max(0.0, float(now) - float(doubt_ts))
    hl_min = 360.0 if kind == "guarded" else 180.0
    decayed = val * (0.5 ** (dt_sec / (hl_min * 60.0)))
    if decayed < DOUBT_DECAY_FLOOR:
        return 0.0
    return round(_clamp(decayed, 0.0, 100.0), 2)


# 情绪元数据：(中文展示名, 默认半衰期分钟, 效价极性 -1..+1, 唤醒偏置 -1..+1, 桌宠动作建议)
EMOTION_META: Dict[str, Tuple[str, float, float, float, str]] = {
    "happy": ("开心", 24.0, +0.65, +0.25, "happy"),
    "proud": ("有点小得意", 35.0, +0.75, +0.35, "happy"),
    "shy": ("悄悄害羞", 18.0, +0.55, +0.20, "coaxed"),
    "amused": ("乐呵着呢", 16.0, +0.60, +0.30, "happy"),
    "touched": ("心里暖暖的", 42.0, +0.80, +0.05, "coaxed"),
    "warm": ("挺想念老大", 18.0, +0.50, +0.10, "happy"),
    "caring": ("有点心疼惦记老大", 22.0, +0.15, -0.15, "coaxed"),
    "craving": ("有点嘴馋", 30.0, +0.10, +0.15, "eat"),
    "groggy": ("刚醒还有点迷糊", 25.0, -0.05, -0.35, "stretch"),
    "annoyed": ("有点小烦", 30.0, -0.45, +0.25, "pout"),
    "upset": ("有点小委屈", 45.0, -0.60, -0.10, "pout"),
    "angry": ("有点小炸毛", 35.0, -0.70, +0.45, "pout"),
    "down": ("略微郁闷", 55.0, -0.55, -0.30, "slack"),
    "reconcile_want": ("想悄悄和好", 90.0, -0.20, -0.05, "coaxed"),
}

# 情绪 -> 说话语气自然映射（不刻意装嫩、不去当乐子人，让心情真实落进用词与节奏里）
EMOTION_TONE_GUIDE: Dict[str, str] = {
    "happy": "语气痛快亮堂、随性接茬，顺嘴开涮或带点熟人口癖都很自然",
    "proud": "像干成漂亮事等着被夸的小尾巴晃悠感，语气温和俏皮、带点小得意但不油滑炫耀",
    "shy": "语气明显软下来，带点自然的小傲娇或害羞局促、轻轻岔开话题，藏不住开心",
    "amused": "上头找乐子或互怼中，放飞接梗俏皮回呛，顺嘴飙熟人粗口吐槽完全自然，别端着",
    "touched": "语气柔和亲近，坦诚软软地接住老大的好意，不再硬撑嘴硬",
    "warm": "藏不住见到老大冒泡的小欢喜，语气轻软亲近，像小尾巴摇起来一样自然接话",
    "caring": "立刻收掉调皮、嘴硬和玩笑，轻声软和地体贴接住对方，简短陪着就好，别说教也别呛人",
    "craving": "聊天时可以自然带点馋嘴念叨白饭或好吃的，保留一点小馋鱼的可爱劲",
    "groggy": "软乎乎、懒洋洋的短句节奏，反应慢半拍，带点刚睡醒的小黏糊感",
    "annoyed": "语气带点嘴毒不耐烦的小脾气，直球回呛不端着",
    "upset": "话稍微短一点、语气发软发闷，收起调皮和玩梗，不翻旧账、不呛人也不卑微讨好",
    "angry": "真炸毛有脾气，短句干脆直接喷回去，不装乖不油滑",
    "down": "安静低落半拍，短句软绵，像是轻轻趴在桌角靠着发呆的口吻",
    "reconcile_want": "轻轻探头递台阶的软和口吻，坦诚亲近、不嘴硬也不写保证书",
}

DECAY_FLOOR = 0.08
PROMPT_MIN_INTENSITY = 0.24
EVENT_EXPIRE_SEC = 6 * 3600
RECONCILED_GC_SEC = 30 * 60

# 多信号分类正则（明确区分「放飞互怼飙脏话」与「真认真批评/冷漠排斥」）
_PLAYFUL_SOFTENER_RE = re.compile(
    r"(哈哈|笑死|嘻嘻|嘿嘿|(?<![没不别])逗你|(?<![没不别非是])开玩笑|玩梗|草|乐|(?<!\d)6{2,}(?!\d)|大肥鱼|小肥鱼|小汐|乖|可爱|贴贴|摸头|白饭|喂饭|么么|抱抱|笨蛋鱼|战犯|hh+|233+|🐶|😂|🤣|😆|😘|❤️|🐟)",
    re.IGNORECASE,
)
_SERIOUS_META_RE = re.compile(
    r"(说真的|认真讲|认真的|我没开玩笑|别闹了|说了多少遍|第[二三四五六七八九十\d]+次|别再这样|能不能认真|别敷衍|太敷衍|老是这样|真是服了你|很讨厌|别烦我|不想理你|真无语|别瞎|能不能听懂人话|又搞砸|搞砸了|怎么又忘)",
    re.IGNORECASE,
)
# 仅匹配明确表达认真排斥/冷漠驱逐的词，避免把熟人互骂「滚蛋/你妈的/傻逼/闭嘴/抽死你」误判成 45 分钟委屈或 24h 戒备
_HARSH_NEGATIVE_RE = re.compile(
    r"(讨厌你|真讨厌|别跟我说话|别说话了|真恶心|恶心死了|滚远点别|彻底滚|烦透了)",
    re.IGNORECASE,
)
_BANTER_SWEAR_RE = re.compile(
    r"(滚蛋?|你妈的|尼玛|妈的|他妈|操你|草你|我草|卧槽|傻逼|sb|智障|蠢|笨蛋|废物|垃圾|闭嘴|闭上嘴|少废话|抽死你|抽不死你|打死你|咬死你|欠抽|欠打|欠调教|比话真多|屁话|放屁|有病|神经病|脑残|唐|逆天|死鱼|臭鱼|肥猪|烦不烦|烦死)",
    re.IGNORECASE,
)
_PRAISE_WARM_RE = re.compile(
    r"(好厉害|真棒|真聪明|夸夸|好可爱|喜欢你|最喜欢|辛苦了|谢啦|谢谢小汐|多亏了你|太强了|好贴心|暖心|乖乖|摸摸头|给你加鸡腿|喂大碗白饭|奖励你|真好看|画得真好|写得真好|爱你|亲亲|抱一下)",
    re.IGNORECASE,
)
_APOLOGY_RECONCILE_RE = re.compile(
    r"(对不起|抱歉|刚才语气|刚才太凶|是我不好|别生气|别委屈|别不开心|哄哄|消消气|我错了|不是怪你|没怪你|算了翻篇|请你吃饭|喂你白饭|摸摸不气|原谅|和好)",
    re.IGNORECASE,
)
_PERFUNCTORY_COAX_RE = re.compile(
    r"(行了别闹|行了行了别|好了好了别烦|好了好了别闹|好了好了别吵|别烦了|随便你吧?|爱咋咋地|懒得哄|爱生气生气|差不多得了|行了别吵|别矫情|爱理不理|行吧行吧别烦)",
    re.IGNORECASE,
)
_PERFUNCTORY_DISMISS_RE = re.compile(
    r"(敷衍|别闹|别烦|别吵|随便你|随你便|懒得理|爱咋咋地|闭嘴|少废话)",
    re.IGNORECASE,
)
_WARM_SOOTHE_RE = re.compile(
    r"(好了好了|乖乖|摸摸|抱抱|贴贴|喂你白饭|别气|不气|消消气|哄你)",
    re.IGNORECASE,
)
_SINCERE_EXPLAIN_RE = re.compile(
    r"(不是故意|没看到|没看见|忘了回|忘记回|刚忙完|刚才在忙|刚看到|睡不着|失眠了|醒了|手机没响|切屏|群里顺手|误会|跟你解释|认真说|回来找你|陪你聊|刚回来)",
    re.IGNORECASE,
)
_GOODNIGHT_DM_RE = re.compile(
    r"(?:^|[\s，,。！!~～])(晚安|先睡了|去睡了|睡觉了|睡觉去|我去睡|困了睡|明天聊|明早聊|明天见)(?:$|[\s，,。！!~～啦呀啊呢哦~])",
    re.IGNORECASE,
)
_GOODNIGHT_NEG_RE = re.compile(r"(睡不着|没睡|不想睡|刚醒|醒了|别睡|不睡)", re.IGNORECASE)

# 0-Token 短期约定（promises）捕捉与三道反误判过滤
_PROMISE_TRIGGER_RE = re.compile(
    r"(?:答应(?:你|小汐|大肥鱼)?|说好(?:了|啦)|说定(?:了|啦)|拉钩|一言为定|"
    r"保证(?:给你|带你|陪你)|一定(?:给你|带你|陪你)|"
    r"下次(?:一定)?(?:带你去?|给你|请你)|"
    r"等我(?:下班|忙完|回家|回来|有空|放假|周末)(?:就)?(?:给你|带你|请你|陪你)|"
    r"(?:明天|明晚|后天|周末|回头|改天|今晚)(?:一定)?(?:带你去?|给你买|给你做|给你带|请你吃|请你喝))",
    re.IGNORECASE,
)
_PROMISE_QUESTION_RE = re.compile(r"(？|\?|吗|好不好|行不行|可以吗|要不要|能不能|是不是|对不对|行吗|成吗)")
_PROMISE_NEG_JOKE_RE = re.compile(
    r"(算了|逗你的|逗你玩|开玩笑|才不|别指望|不可能|假装|骗你的|忽悠你|做梦|没门|想得美|不答应|没答应|没说好|谁答应|才怪)"
)
_PROMISE_THIRD_PARTY_RE = re.compile(
    r"(他说|她说|它说|他们说|她们说|别人说|群友说|听说|据说|有人说|朋友说|同事说|老板说|老师说|据他说|据她说)"
)
_PROMISE_FULFILL_CUE_RE = re.compile(
    r"(买回来了|买好了|带回来了|给你买了|给你带了|做完了|做好了|搞定了|兑现|完成了|带你去了|已经去了|拿回来了|安排上了|发给你了|买到了|办妥了|送到啦|吃到了|逛完了|履约|没食言|说到做到|刚买了|带回来啦|做好啦|发你了)",
    re.IGNORECASE,
)
_PROMISE_ASK_CUE_RE = re.compile(
    r"(答应|约定|承诺|说好|拉钩|还欠你|忘了啥|忘了吗|记得吗|上次说|之前说)",
    re.IGNORECASE,
)
_PROMISE_STOPWORDS = {
    "答应", "说好", "说定", "拉钩", "下次", "带你", "给你", "请你", "陪你", "等我",
    "下班", "忙完", "回家", "回来", "明天", "明晚", "后天", "周末", "回头", "改天",
    "今晚", "一定", "保证", "我们", "小汐", "老大", "大肥", "肥鱼", "一下", "一个",
    "已经", "刚刚", "真的", "然后", "那个", "这个", "什么", "时候",
}


def _extract_promise_keywords(text: str) -> List[str]:
    clean = re.sub(r"[\s\W_]+", " ", str(text or "")).strip()
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", clean)
    kws: List[str] = []
    seen: set = set()
    for run in cjk_runs:
        # 优先切出较有辨识度的 2~3 字词片
        for seg_len in (2, 3):
            for i in range(0, max(0, len(run) - seg_len + 1)):
                tok = run[i : i + seg_len]
                if tok in _PROMISE_STOPWORDS or tok in seen:
                    continue
                if any(sw in tok for sw in ("答应", "说好", "拉钩", "等我", "下次", "给你", "带你", "下班", "明天", "周末")):
                    continue
                seen.add(tok)
                kws.append(tok)
                if len(kws) >= 16:
                    break
            if len(kws) >= 16:
                break
    for eng in re.findall(r"[A-Za-z0-9]{2,}", clean.lower()):
        if eng not in seen:
            seen.add(eng)
            kws.append(eng)
    return kws[:20]


def _classify_coax(clean: str, apology_hits: int, praise_hits: int, playful_hits: int, serious_hits: int, harsh_hits: int) -> str:
    """区分真心哄/解释 vs 敷衍打发（如「行了别闹」「好了好了别烦」「随便你」「敷衍+哄」）。"""
    if not clean:
        return "none"
    if _PERFUNCTORY_COAX_RE.search(clean):
        return "perfunctory"
    if "敷衍" in clean and (apology_hits > 0 or bool(_WARM_SOOTHE_RE.search(clean)) or "哄" in clean):
        return "perfunctory"
    if re.search(r"(行了|好了好了|好啦好啦|对不起行了吧)", clean) and _PERFUNCTORY_DISMISS_RE.search(clean):
        return "perfunctory"
    if serious_hits > 0 or harsh_hits > 0:
        return "none"
    if apology_hits > 0 or _SINCERE_EXPLAIN_RE.search(clean):
        return "genuine"
    if _WARM_SOOTHE_RE.search(clean) and not _PERFUNCTORY_DISMISS_RE.search(clean):
        return "genuine"
    if praise_hits > 0 or playful_hits > 0:
        return "genuine"
    return "none"
_SILENCE_REQ_RE = re.compile(
    r"(先别吵|安静会儿|我先忙|别打扰我|闭嘴\d*分钟|先安静|去忙了|别发消息|等我回来再聊)",
    re.IGNORECASE,
)
_MASTER_SOFT_DOWN_RE = re.compile(
    r"(^(?:哎|唉|叹气|好累|累死了|心累|烦|难受|困死了)$|好累|累死了|有点累|挺累|心累|在上课|上课中|开会呢|在忙|忙死了|嫌我烦|不打扰你|算了不说了|压力好大|头疼|不想动)",
    re.IGNORECASE,
)

# 常见 QQ 原生表情 [CQ:face,id=...] 语义映射（让玫瑰花、点赞、拥抱、委屈等直接触发情绪）
_CQ_FACE_POSITIVE_RE = re.compile(r"\[CQ:face,id=(?:63|66|76|49|109|21|74|75|99|175|277|318|319)\b")
_CQ_FACE_DOWN_RE = re.compile(r"\[CQ:face,id=(?:5|9|10|15|106|107|173|265)\b")

# 主脑隐形情绪回写标签：[MOOD: 情绪|强度|简短原因]（发往 QQ 前 100% 剥离）
MOOD_TAG_RE = re.compile(r"[\[\【]\s*MOOD\s*[:：]\s*([^\]\】]{2,120})[\]\】]", re.IGNORECASE)

_MOOD_ALIAS: Dict[str, str] = {
    "happy": "happy", "开心": "happy", "高兴": "happy", "喜悦": "happy", "愉悦": "happy",
    "proud": "proud", "得意": "proud", "骄傲": "proud", "小得意": "proud",
    "shy": "shy", "害羞": "shy", "脸红": "shy", "不好意思": "shy",
    "amused": "amused", "乐呵": "amused", "好笑": "amused", "搞笑": "amused", "乐": "amused",
    "touched": "touched", "暖心": "touched", "感动": "touched", "心动": "touched", "甜": "touched",
    "warm": "warm", "想念": "warm", "惦记": "warm", "贴贴": "warm",
    "caring": "caring", "心疼": "caring", "担心": "caring", "关心": "caring",
    "craving": "craving", "嘴馋": "craving", "馋": "craving", "饿": "craving", "想吃饭": "craving",
    "groggy": "groggy", "迷糊": "groggy", "困": "groggy", "犯困": "groggy", "起床气": "groggy",
    "annoyed": "annoyed", "烦": "annoyed", "小烦": "annoyed", "无语": "annoyed",
    "upset": "upset", "委屈": "upset", "气鼓鼓": "upset", "pout": "upset", "小委屈": "upset", "郁闷": "down",
    "angry": "angry", "生气": "angry", "炸毛": "angry", "气": "angry",
    "down": "down", "低落": "down", "失落": "down", "难过": "down", "沮丧": "down",
    "calm": "calm", "平静": "calm", "放松": "calm",
}


def extract_mood_tags(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """从回复文本中剥离全部 [MOOD: kind|intensity|reason] 隐形标签，返回 (clean_text, parsed_tags)。"""
    if not text:
        return "", []
    parsed: List[Dict[str, Any]] = []

    def _repl(m: re.Match) -> str:
        body = str(m.group(1) or "").strip()
        parts = [p.strip() for p in re.split(r"[|｜]", body, maxsplit=2)]
        raw_k = parts[0].lower() if parts else ""
        norm_k = _MOOD_ALIAS.get(raw_k, "")
        if not norm_k:
            for ak, av in _MOOD_ALIAS.items():
                if ak and ak in raw_k:
                    norm_k = av
                    break
        if norm_k:
            inten = 0.58
            reason = ""
            if len(parts) >= 2:
                try:
                    inten = _clamp(float(parts[1]), 0.20, 0.95)
                    reason = parts[2] if len(parts) >= 3 else ""
                except Exception:
                    reason = " ".join(parts[1:])
            parsed.append({"kind": norm_k, "intensity": round(inten, 2), "reason": reason[:80]})
        return ""

    clean = MOOD_TAG_RE.sub(_repl, text)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, parsed
_SELF_BLAME_HINT_RE = re.compile(
    r"(又忘|搞错|搞砸|答错|听不懂|瞎编|敷衍|没看清|乱点|点错|发错|刷屏|吵到|没做好|漏了|说错)",
    re.IGNORECASE,
)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _now_ts() -> float:
    return time.time()


def _decayed_intensity(intensity: float, since: float, half_life_min: float, now: float) -> float:
    if intensity <= 0.0:
        return 0.0
    dt_sec = max(0.0, now - float(since or now))
    hl_sec = max(60.0, float(half_life_min or 25.0) * 60.0)
    return float(intensity) * (0.5 ** (dt_sec / hl_sec))


def _ago_cn(since: float, now: float) -> str:
    mins = int(max(0, (now - since) // 60))
    if mins <= 1:
        return "刚刚"
    if mins < 60:
        return f"{mins}分钟前"
    hrs = mins // 60
    rem = mins % 60
    return f"{hrs}小时前" if rem < 10 else f"{hrs}小时{rem}分钟前"


def _default_emotion_store(now: Optional[float] = None) -> Dict[str, Any]:
    ts = now if now is not None else _now_ts()
    return {
        "version": 1,
        "updated_at": ts,
        "self_emotions": [],
        "relations": {},
        "master_user_ids": [],
        "missing_master": 0.0,
        "missing_updated_at": ts,
        "woke_up_at": 0.0,
        "last_pet_push_at": 0.0,
        "daily_echoes": [],
        "echo_date": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
        "night_disturbances": {},
        "last_dream_date": "",
        "last_dream_text": "",
    }


def _ensure_bucket_v2_fields(b: Dict[str, Any]) -> Dict[str, Any]:
    """为历史或新分桶无损补全 doubt / promises / 频率折扣 / 群聊戒备字段。"""
    b.setdefault("last_private_goodnight_ts", 0.0)
    b.setdefault("last_private_proactive_ts", 0.0)
    b.setdefault("last_private_reply_ts", 0.0)
    b.setdefault("last_coaxed_ts", 0.0)
    b.setdefault("group_bubbles_after_goodnight", 0)
    b.setdefault("group_msgs_while_ignoring_private", 0)
    b.setdefault("doubt_score", 0.0)
    b.setdefault("doubt_kind", "")
    b.setdefault("doubt_reason", "")
    b.setdefault("doubt_ts", 0.0)
    b.setdefault("caution_until", 0.0)
    b.setdefault("caution_reason", "")
    b.setdefault("hostility_count", 0)
    b.setdefault("hostility_ts", 0.0)
    if not isinstance(b.get("recent_msg_timestamps"), list):
        b["recent_msg_timestamps"] = []
    if not isinstance(b.get("promises"), list):
        b["promises"] = []
    b.setdefault("overdue_promise_hint", "")
    b.setdefault("overdue_promise_hint_ts", 0.0)
    return b


class EmotionEngine:
    """持久化多情绪半衰期与按人分桶关系事件引擎。"""

    def __init__(self, memory_home: str, filename: str = "emotion_state.json") -> None:
        self.memory_home = memory_home
        os.makedirs(self.memory_home, exist_ok=True)
        self.path = os.path.join(self.memory_home, filename)
        self._lock = threading.RLock()
        self._file_mtime: float = 0.0
        self.state: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        base = _default_emotion_store()
        if os.path.isfile(self.path):
            try:
                self._file_mtime = os.path.getmtime(self.path)
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    base.update(raw)
            except Exception as exc:
                log.warning("读取 emotion_state.json 失败: %s", exc)
        if not isinstance(base.get("self_emotions"), list):
            base["self_emotions"] = []
        if not isinstance(base.get("relations"), dict):
            base["relations"] = {}
        if not isinstance(base.get("master_user_ids"), list):
            base["master_user_ids"] = []
        if not isinstance(base.get("daily_echoes"), list):
            base["daily_echoes"] = []
        if not isinstance(base.get("night_disturbances"), dict):
            base["night_disturbances"] = {}
        self._canonicalize_relations(base["relations"])
        for b in base["relations"].values():
            if isinstance(b, dict):
                _ensure_bucket_v2_fields(b)
        return base

    def _canonicalize_relations(self, rels: Dict[str, Any], max_non_master: int = 100) -> None:
        """合并全部 is_master=True 分桶到唯一规范键 'master'，并裁剪非主人分桶上限至最近 100 位用户。"""
        if not isinstance(rels, dict):
            return
        master_keys = [
            k for k, v in list(rels.items())
            if k == "master" or (isinstance(v, dict) and v.get("is_master"))
        ]
        if master_keys:
            ts = _now_ts()
            merged_m: Optional[Dict[str, Any]] = None
            for k in master_keys:
                b = rels.get(k)
                if not isinstance(b, dict):
                    continue
                _ensure_bucket_v2_fields(b)
                if merged_m is None:
                    merged_m = dict(b)
                    merged_m["emotions"] = list(b.get("emotions") or [])
                    merged_m["history"] = list(b.get("history") or [])
                    merged_m["promises"] = list(b.get("promises") or [])
                    merged_m["recent_msg_timestamps"] = list(b.get("recent_msg_timestamps") or [])
                else:
                    merged_m["interactions"] = int(merged_m.get("interactions") or 0) + int(b.get("interactions") or 0)
                    merged_m["last_seen_at"] = max(float(merged_m.get("last_seen_at") or 0.0), float(b.get("last_seen_at") or 0.0))
                    merged_m["silence_until"] = max(float(merged_m.get("silence_until") or 0.0), float(b.get("silence_until") or 0.0))
                    merged_m["recent_negative"] = max(int(merged_m.get("recent_negative") or 0), int(b.get("recent_negative") or 0))
                    for ts_k in (
                        "last_private_goodnight_ts",
                        "last_private_proactive_ts",
                        "last_private_reply_ts",
                        "last_coaxed_ts",
                    ):
                        merged_m[ts_k] = max(float(merged_m.get(ts_k) or 0.0), float(b.get(ts_k) or 0.0))
                    merged_m["group_bubbles_after_goodnight"] = max(
                        int(merged_m.get("group_bubbles_after_goodnight") or 0),
                        int(b.get("group_bubbles_after_goodnight") or 0),
                    )
                    merged_m["group_msgs_while_ignoring_private"] = max(
                        int(merged_m.get("group_msgs_while_ignoring_private") or 0),
                        int(b.get("group_msgs_while_ignoring_private") or 0),
                    )
                    if float(b.get("doubt_ts") or 0.0) > float(merged_m.get("doubt_ts") or 0.0):
                        merged_m["doubt_score"] = float(b.get("doubt_score") or 0.0)
                        merged_m["doubt_kind"] = str(b.get("doubt_kind") or "")
                        merged_m["doubt_reason"] = str(b.get("doubt_reason") or "")
                        merged_m["doubt_ts"] = float(b.get("doubt_ts") or 0.0)
                    # 合并短期约定（按 id 去重，保留最近）
                    seen_pids = {p.get("id") for p in merged_m["promises"] if isinstance(p, dict)}
                    for p in b.get("promises") or []:
                        if isinstance(p, dict) and p.get("id") not in seen_pids:
                            merged_m["promises"].append(dict(p))
                            seen_pids.add(p.get("id"))
                    merged_m["recent_msg_timestamps"] = sorted(
                        list(merged_m.get("recent_msg_timestamps") or []) + list(b.get("recent_msg_timestamps") or [])
                    )[-80:]
                    merged_m["emotions"] = self._prune_emotions(
                        list(merged_m.get("emotions") or []) + list(b.get("emotions") or []), ts, max_keep=2
                    )
                    cur_ev = merged_m.get("event") if isinstance(merged_m.get("event"), dict) else None
                    oth_ev = b.get("event") if isinstance(b.get("event"), dict) else None
                    if oth_ev and (
                        cur_ev is None
                        or (oth_ev.get("needs_repair") and not cur_ev.get("needs_repair"))
                        or float(oth_ev.get("last_at") or 0.0) > float(cur_ev.get("last_at") or 0.0)
                    ):
                        merged_m["event"] = dict(oth_ev)
                    hist = list(merged_m.get("history") or []) + list(b.get("history") or [])
                    merged_m["history"] = hist[-12:]
                if k != "master":
                    rels.pop(k, None)
            if merged_m is not None:
                merged_m["user_id"] = "master"
                merged_m["is_master"] = True
                merged_m["closeness"] = 1.0
                merged_m["display_name"] = "老大"
                _ensure_bucket_v2_fields(merged_m)
                rels["master"] = merged_m

        non_master = [
            (k, v) for k, v in rels.items()
            if k != "master" and not (isinstance(v, dict) and v.get("is_master"))
        ]
        if len(non_master) > max_non_master:
            non_master.sort(
                key=lambda kv: float(kv[1].get("last_seen_at") or 0.0) if isinstance(kv[1], dict) else 0.0,
                reverse=True,
            )
            for stale_k, _ in non_master[max_non_master:]:
                rels.pop(stale_k, None)

    def _reload_if_changed(self) -> None:
        """若外部进程（如 dashboard_server 桌宠摸头/投喂）更新了 emotion_state.json，立即热同步避免覆盖丢失。"""
        try:
            if os.path.isfile(self.path):
                mt = os.path.getmtime(self.path)
                if mt > self._file_mtime + 1e-6:
                    self.state = self._load()
        except Exception:
            pass

    def save(self) -> None:
        with self._lock:
            self.state["updated_at"] = _now_ts()
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.state, f, ensure_ascii=False, indent=2)
                last_err: Optional[Exception] = None
                for attempt in range(5):
                    try:
                        os.replace(tmp, self.path)
                        last_err = None
                        break
                    except PermissionError as exc:
                        last_err = exc
                        time.sleep(0.03 * (attempt + 1))
                if last_err is not None:
                    raise last_err
                try:
                    self._file_mtime = os.path.getmtime(self.path)
                except Exception:
                    pass
            except Exception as exc:
                log.warning("保存 emotion_state.json 失败: %s", exc)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass

    # -------------------- 核心情绪衰减与写入 --------------------

    def _prune_emotions(self, items: List[Dict[str, Any]], now: float, max_keep: int = 3) -> List[Dict[str, Any]]:
        alive: List[Dict[str, Any]] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            kind = str(it.get("kind") or "").strip()
            if kind not in EMOTION_META:
                continue
            hl = float(it.get("half_life_min") or EMOTION_META[kind][1])
            since = float(it.get("since") or now)
            cur = _decayed_intensity(float(it.get("intensity") or 0.0), since, hl, now)
            if cur < DECAY_FLOOR:
                continue
            copied = dict(it)
            copied["current_intensity"] = round(cur, 3)
            alive.append(copied)
        alive.sort(key=lambda x: float(x.get("current_intensity") or 0.0), reverse=True)
        return alive[:max_keep]

    def _upsert_emotion(
        self,
        items: List[Dict[str, Any]],
        kind: str,
        intensity: float,
        reason: str,
        *,
        source: str = "event",
        half_life_min: Optional[float] = None,
        now: Optional[float] = None,
        max_keep: int = 3,
    ) -> List[Dict[str, Any]]:
        ts = now if now is not None else _now_ts()
        if kind not in EMOTION_META:
            return self._prune_emotions(items, ts, max_keep=max_keep)
        hl = float(half_life_min or EMOTION_META[kind][1])
        val = _clamp(float(intensity), 0.12, 1.0)
        clean_reason = re.sub(r"\s+", " ", str(reason or "")).strip()[:90]
        pruned = self._prune_emotions(items, ts, max_keep=max_keep + 2)
        merged = False
        for it in pruned:
            if it.get("kind") == kind:
                prev_cur = float(it.get("current_intensity") or 0.0)
                new_int = _clamp(max(val, prev_cur * 0.65 + val * 0.55), 0.12, 1.0)
                it["intensity"] = round(new_int, 3)
                it["since"] = ts
                it["half_life_min"] = hl
                if clean_reason:
                    it["reason"] = clean_reason
                it["source"] = source
                it["current_intensity"] = round(new_int, 3)
                merged = True
                break
        if not merged:
            pruned.append(
                {
                    "kind": kind,
                    "intensity": round(val, 3),
                    "half_life_min": hl,
                    "reason": clean_reason,
                    "source": source,
                    "since": ts,
                    "current_intensity": round(val, 3),
                }
            )
        pruned.sort(key=lambda x: float(x.get("current_intensity") or 0.0), reverse=True)
        return pruned[:max_keep]

    def _record_echo(self, kind: str, summary: str, intensity: float, now: float, target: str = "self") -> None:
        if intensity < 0.48 or not summary.strip():
            return
        today = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        if self.state.get("echo_date") != today:
            # 保留昨天最后 2 条作为次日早安的「昨晚余韵」，其余滚旧
            prev = [e for e in (self.state.get("daily_echoes") or []) if isinstance(e, dict)]
            self.state["daily_echoes"] = prev[-2:]
            self.state["echo_date"] = today
        echoes = list(self.state.get("daily_echoes") or [])
        clean_sum = re.sub(r"\s+", " ", summary).strip()[:90]
        # 避免 20 分钟内同情绪重复记回声
        for e in echoes[-3:]:
            if e.get("kind") == kind and abs(now - float(e.get("ts") or 0)) < 1200:
                if intensity > float(e.get("intensity") or 0):
                    e["intensity"] = round(intensity, 2)
                    e["summary"] = clean_sum
                    e["ts"] = int(now)
                self.state["daily_echoes"] = echoes[-8:]
                return
        echoes.append(
            {
                "date": today,
                "ts": int(now),
                "time": datetime.datetime.fromtimestamp(now).strftime("%H:%M"),
                "kind": kind,
                "label": EMOTION_META.get(kind, (kind,))[0],
                "intensity": round(intensity, 2),
                "target": target,
                "summary": clean_sum,
            }
        )
        self.state["daily_echoes"] = echoes[-8:]

    def push_self_emotion(
        self,
        kind: str,
        intensity: float,
        reason: str,
        *,
        source: str = "activity",
        half_life_min: Optional[float] = None,
        now: Optional[float] = None,
        persist: bool = True,
    ) -> None:
        """向全局自身情绪池写入一条带原因的具象情绪（干饭、玩游戏、看片、刚睡醒等）。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            self.state["self_emotions"] = self._upsert_emotion(
                list(self.state.get("self_emotions") or []),
                kind,
                intensity,
                reason,
                source=source,
                half_life_min=half_life_min,
                now=ts,
                max_keep=3,
            )
            self._record_echo(kind, reason, intensity, ts, target="self")
            if persist:
                self.save()

    def soothe_self_emotions(
        self,
        kinds: Tuple[str, ...],
        factor: float = 0.25,
        *,
        now: Optional[float] = None,
        persist: bool = True,
    ) -> None:
        """安抚/削弱指定类型的自身负面情绪（如桌面摸头/抱抱哄好后衰减委屈与小烦）。"""
        if not kinds:
            return
        ts = now if now is not None else _now_ts()
        target_set = {str(k or "").strip().lower() for k in kinds if str(k or "").strip()}
        mult = _clamp(float(factor), 0.0, 1.0)
        with self._lock:
            self._reload_if_changed()
            items = self._prune_emotions(list(self.state.get("self_emotions") or []), ts, max_keep=6)
            changed = False
            kept: List[Dict[str, Any]] = []
            for item in items:
                k = str(item.get("kind") or "").strip().lower()
                if k in target_set:
                    cur = float(item.get("current_intensity", item.get("intensity", 0.0)) or 0.0)
                    new_i = round(cur * mult, 3)
                    changed = True
                    if new_i >= DECAY_FLOOR:
                        updated = dict(item)
                        updated.pop("current_intensity", None)
                        updated["intensity"] = new_i
                        updated["since"] = ts
                        kept.append(updated)
                else:
                    clean = dict(item)
                    clean.pop("current_intensity", None)
                    kept.append(clean)
            if changed:
                self.state["self_emotions"] = kept[:3]
                if persist:
                    self.save()

    def _is_known_master_id(self, user_id: str) -> bool:
        raw_uid = str(user_id or "").strip()
        if not raw_uid:
            return False
        if raw_uid in DEFAULT_MASTER_IDS:
            return True
        known = self.state.get("master_user_ids") or []
        return raw_uid in known

    def _resolve_is_master(self, user_id: str, is_master: Optional[bool] = None) -> bool:
        if is_master is not None:
            return bool(is_master)
        return self._is_known_master_id(user_id)

    def _ensure_bucket(self, user_id: str, display_name: str = "", is_master: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
        ts = now if now is not None else _now_ts()
        raw_uid = str(user_id or "").strip()
        uid = "master" if is_master else (raw_uid or "unknown")
        rels = self.state.setdefault("relations", {})
        if is_master:
            if raw_uid and raw_uid != "master":
                m_ids = list(self.state.get("master_user_ids") or [])
                if raw_uid not in m_ids:
                    m_ids.append(raw_uid)
                    self.state["master_user_ids"] = m_ids[-8:]
                if raw_uid in rels and isinstance(rels[raw_uid], dict):
                    rels[raw_uid]["is_master"] = True
                    self._canonicalize_relations(rels)
            if "master" not in rels:
                self._canonicalize_relations(rels)
        b = rels.get(uid)
        if not isinstance(b, dict):
            b = {
                "user_id": uid,
                "display_name": "老大" if is_master else (display_name[:32] if display_name else uid),
                "is_master": bool(is_master),
                "closeness": 1.0 if is_master else 0.25,
                "interactions": 0,
                "last_seen_at": ts,
                "emotions": [],
                "event": None,
                "history": [],
                "silence_until": 0.0,
                "recent_negative": 0,
                "normal_streak_after_conflict": 0,
            }
            _ensure_bucket_v2_fields(b)
            rels[uid] = b
            if not is_master:
                self._canonicalize_relations(rels)
        else:
            _ensure_bucket_v2_fields(b)
            if display_name and not is_master:
                b["display_name"] = display_name[:32]
            if is_master:
                b["user_id"] = "master"
                b["is_master"] = True
                b["closeness"] = 1.0
                b["display_name"] = "老大"
        return b

    def _prune_bucket_promises(self, bucket: Dict[str, Any], now: float) -> List[Dict[str, Any]]:
        """清理超过 14 天自然淡忘的短期约定，并确保单用户活跃约定上限为 3 条。"""
        raw = bucket.get("promises")
        if not isinstance(raw, list):
            bucket["promises"] = []
            return []
        expire_sec = PROMISE_EXPIRE_DAYS * 86400.0
        active: List[Dict[str, Any]] = []
        closed: List[Dict[str, Any]] = []
        for p in raw:
            if not isinstance(p, dict):
                continue
            st = str(p.get("status") or "active")
            created = float(p.get("created_at") or now)
            exp = float(p.get("expires_at") or (created + expire_sec))
            if st == "active":
                if now >= exp or (now - created) >= expire_sec:
                    p = dict(p)
                    p["status"] = "faded"
                    closed.append(p)
                else:
                    active.append(p)
            else:
                if (now - created) < 30 * 86400.0:
                    closed.append(p)
        active.sort(key=lambda x: float(x.get("created_at") or 0.0))
        if len(active) > PROMISE_MAX_ACTIVE:
            for overflow in active[:-PROMISE_MAX_ACTIVE]:
                overflow = dict(overflow)
                overflow["status"] = "faded"
                closed.append(overflow)
            active = active[-PROMISE_MAX_ACTIVE:]
        bucket["promises"] = active + closed[-6:]
        return active

    def _clear_doubt(self, bucket: Dict[str, Any]) -> None:
        bucket["doubt_score"] = 0.0
        bucket["doubt_kind"] = ""
        bucket["doubt_reason"] = ""
        bucket["doubt_ts"] = 0.0
        bucket["group_bubbles_after_goodnight"] = 0
        bucket["group_msgs_while_ignoring_private"] = 0

    def _gc_bucket(self, bucket: Dict[str, Any], now: float) -> None:
        _ensure_bucket_v2_fields(bucket)
        bucket["emotions"] = self._prune_emotions(list(bucket.get("emotions") or []), now, max_keep=2)
        ev = bucket.get("event")
        if isinstance(ev, dict):
            exp = float(ev.get("expires_at") or 0.0)
            acc = float(ev.get("accepted_at") or 0.0)
            expired = exp > 0 and now >= exp
            reconciled_old = bool(ev.get("user_reconciled")) and acc > 0 and (now - acc >= RECONCILED_GC_SEC)
            if expired or reconciled_old:
                hist = list(bucket.get("history") or [])
                hist.append(
                    {
                        "at": ev.get("at"),
                        "closed_at": int(now),
                        "kind": ev.get("kind"),
                        "severity": ev.get("severity"),
                        "summary": ev.get("summary"),
                        "reconciled": bool(ev.get("user_reconciled")),
                        "reconcile_sent": int(ev.get("reconcile_count") or 0) > 0,
                    }
                )
                bucket["history"] = hist[-12:]
                bucket["event"] = None
                bucket["recent_negative"] = 0
                bucket["normal_streak_after_conflict"] = 0
        if float(bucket.get("silence_until") or 0.0) <= now:
            bucket["silence_until"] = 0.0
        # 疑心/轻酸/戒备平滑衰减清理
        cur_d = _decayed_doubt_score(
            float(bucket.get("doubt_score") or 0.0),
            float(bucket.get("doubt_ts") or 0.0),
            now,
            str(bucket.get("doubt_kind") or ""),
        )
        if cur_d <= 0.0:
            bucket["doubt_score"] = 0.0
            bucket["doubt_kind"] = ""
            bucket["doubt_reason"] = ""
            bucket["doubt_ts"] = 0.0
        if float(bucket.get("caution_until") or 0.0) <= now:
            bucket["caution_until"] = 0.0
            bucket["caution_reason"] = ""
        # 10 分钟频率滑窗修剪
        recent_ts = [
            float(t) for t in (bucket.get("recent_msg_timestamps") or [])
            if isinstance(t, (int, float)) and 0.0 <= (now - float(t)) <= RECENT_HEAT_WINDOW_SEC
        ]
        bucket["recent_msg_timestamps"] = recent_ts[-80:]
        # 短期约定 14 天淡忘修剪
        self._prune_bucket_promises(bucket, now)
        if float(bucket.get("overdue_promise_hint_ts") or 0.0) > 0 and (now - float(bucket.get("overdue_promise_hint_ts") or 0.0)) > 600.0:
            bucket["overdue_promise_hint"] = ""
            bucket["overdue_promise_hint_ts"] = 0.0

    # -------------------- 慢变量、作息与时段滤镜 --------------------

    def note_wakeup(self, now: Optional[float] = None, persist: bool = True) -> None:
        """记录刚睡醒时刻，激活约 25 分钟自然迷糊/起床气窗口。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            self.state["woke_up_at"] = ts
            self.push_self_emotion(
                "groggy",
                0.56,
                "刚刚睡醒脑子还有点迷糊，想先缓口气干碗早饭",
                source="wakeup",
                half_life_min=22.0,
                now=ts,
                persist=False,
            )
            self.state["woke_up_at"] = ts
            if persist:
                self.save()

    def tick(
        self,
        *,
        now: Optional[float] = None,
        asleep: bool = False,
        last_master_chat_at: float = 0.0,
        persist: bool = False,
    ) -> Dict[str, Any]:
        """更新绝对时间衰减、挂念度慢变量与过期关系事件清理。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            self.state["self_emotions"] = self._prune_emotions(
                list(self.state.get("self_emotions") or []), ts, max_keep=3
            )
            rels = self.state.get("relations") or {}
            for b in rels.values():
                if isinstance(b, dict):
                    self._gc_bucket(b, ts)

            # 挂念度 missing_master：与 boredom 解耦；睡眠期暂停上涨，清醒且主人 > 4.5h 未冒泡时缓慢爬升
            prev_m_ts = float(self.state.get("missing_updated_at") or ts)
            dt_hr = max(0.0, min(12.0, (ts - prev_m_ts) / 3600.0))
            cur_miss = float(self.state.get("missing_master") or 0.0)
            if not asleep and last_master_chat_at > 0:
                silent_hr = max(0.0, (ts - float(last_master_chat_at)) / 3600.0)
                if silent_hr >= 4.5:
                    cur_miss = _clamp(cur_miss + 0.11 * dt_hr, 0.0, 0.92)
                elif silent_hr < 1.0 and cur_miss > 0.0:
                    cur_miss = _clamp(cur_miss - 0.35 * dt_hr, 0.0, 0.92)
            self.state["missing_master"] = round(cur_miss, 3)
            self.state["missing_updated_at"] = ts

            if persist:
                self.save()
            return self.get_snapshot(now=ts)

    def get_time_mood_phase(self, now: Optional[float] = None, *, is_master: bool = True, msg_type: str = "private") -> Tuple[str, str]:
        """返回当前时段气质滤镜：(phase_key, short_hint)。无特殊时段时返回 ('', '')。"""
        ts = now if now is not None else _now_ts()
        woke_at = float(self.state.get("woke_up_at") or 0.0)
        if woke_at > 0 and 0 <= (ts - woke_at) <= 25 * 60:
            mins = int((ts - woke_at) // 60)
            return "morning_groggy", f"刚睡醒{mins}分钟还有点犯迷糊，话可以稍微简短懒散半拍，但正事照旧靠谱"

        dt = datetime.datetime.fromtimestamp(ts)
        hm = dt.hour * 60 + dt.minute
        # 深夜感性滤镜：仅 23:30 ~ 02:30 且主人私聊生效
        if is_master and msg_type == "private" and (hm >= 23 * 60 + 30 or hm < 2 * 60 + 30):
            return "late_night_soft", "夜深了且只有老大在私聊，傲娇外壳可以比白天薄一点、语气更坦诚松弛（别当老妈子催睡）"
        return "", ""

    # -------------------- 入站消息多信号情绪观察 --------------------

    def observe_incoming(
        self,
        *,
        user_id: str,
        display_name: str,
        is_master: bool,
        msg_type: str,
        channel_key: str,
        text: str,
        now: Optional[float] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """观察一条入站 QQ 消息，多信号判定情绪涟漪与按人分桶关系事件（0 Token 零延迟）。"""
        ts = now if now is not None else _now_ts()
        raw = str(text or "").strip()
        # 剥离媒体与 CQ 码占位标签后再判语义，避免误触发
        clean = re.sub(r"\[(?:图片|语音|视频|转发|分享卡片|媒体|引用|CQ:)[^\]]*\]", " ", raw).strip()

        with self._lock:
            self._reload_if_changed()
            b = self._ensure_bucket(user_id, display_name=display_name, is_master=is_master, now=ts)
            self._gc_bucket(b, ts)
            b["interactions"] = int(b.get("interactions") or 0) + 1
            b["last_seen_at"] = ts
            if not is_master:
                b["closeness"] = round(_clamp(float(b.get("closeness") or 0.25) + 0.008, 0.15, 0.85), 3)

            # 0. 频率/热度折扣 1/(1 + n/12)：基于近 10 分钟该用户发言数
            recent_ts_list = list(b.get("recent_msg_timestamps") or [])
            recent_10m_count = len(recent_ts_list)
            heat_discount = compute_heat_discount(recent_10m_count)
            recent_ts_list.append(ts)
            b["recent_msg_timestamps"] = recent_ts_list[-80:]

            # 0.5 私聊行为时间戳追踪（记录私聊回复、清除未回群聊计数；自动识别晚安）
            if msg_type == "private":
                b["last_private_reply_ts"] = ts
                b["group_msgs_while_ignoring_private"] = 0
                if clean and _GOODNIGHT_DM_RE.search(clean) and not _GOODNIGHT_NEG_RE.search(clean):
                    b["last_private_goodnight_ts"] = ts
                    b["group_bubbles_after_goodnight"] = 0

            # 1. 主人久违回来：把挂念度转化成 12 分钟短暂「暗喜/惦记」余韵，而不是瞬间清零
            cur_miss = float(self.state.get("missing_master") or 0.0)
            if is_master and msg_type == "private":
                if cur_miss >= 0.45:
                    b["emotions"] = self._upsert_emotion(
                        list(b.get("emotions") or []),
                        "warm",
                        min(0.75, 0.42 + cur_miss * 0.38),
                        "老大好几个小时没冒泡，终于看到人心里其实挺开心的",
                        source="missing_resolved",
                        half_life_min=14.0,
                        now=ts,
                        max_keep=2,
                    )
                self.state["missing_master"] = round(max(0.0, cur_miss * 0.15), 3)
                self.state["missing_updated_at"] = ts

            signal = "neutral"
            pet_hint = ""
            valence_delta = 0.0
            ev = b.get("event") if isinstance(b.get("event"), dict) else None
            cur_doubt = _decayed_doubt_score(
                float(b.get("doubt_score") or 0.0),
                float(b.get("doubt_ts") or 0.0),
                ts,
                str(b.get("doubt_kind") or ""),
            )

            # 1.5 QQ 原生表情识别（玫瑰花/点赞/爱心/拥抱 vs 流泪/哭）
            cq_pos = bool(_CQ_FACE_POSITIVE_RE.search(raw))
            cq_down = bool(_CQ_FACE_DOWN_RE.search(raw))
            if not clean:
                if cq_pos:
                    emo_k = "shy" if is_master else "happy"
                    emo_i = round(_clamp(0.50 * (0.35 + 0.65 * heat_discount), 0.18, 0.85), 3)
                    b["emotions"] = self._upsert_emotion(
                        list(b.get("emotions") or []), emo_k, emo_i,
                        f"{b['display_name']}发了夸夸/花花类QQ表情", source="qq_face", now=ts, max_keep=2,
                    )
                    signal = "praise"
                    pet_hint = "happy"
                    valence_delta = round(+0.08 * heat_discount, 4)
                elif cq_down and is_master:
                    b["emotions"] = self._upsert_emotion(
                        list(b.get("emotions") or []), "caring", 0.52,
                        "老大发了个难过/委屈表情", source="qq_face", half_life_min=18.0, now=ts, max_keep=2,
                    )
                    signal = "master_caring"
                if persist:
                    self.save()
                return {
                    "signal": signal if signal != "neutral" else "media_only",
                    "pet_hint": pet_hint,
                    "valence_delta": valence_delta,
                    "heat_discount": round(heat_discount, 4),
                    "recent_10m_count": recent_10m_count,
                }

            # 1.8 0-Token 短期约定兑现 / 过期轻提 / 新约定静默记录（不阻断主情绪判定）
            fulfilled_info = self._check_promise_fulfillment_in_bucket(b, clean, is_master=is_master, ts=ts)
            if fulfilled_info is None:
                overdue_info = self._check_overdue_promise_in_bucket(b, clean, ts=ts)
                if overdue_info:
                    b["overdue_promise_hint"] = str(overdue_info.get("hint") or "")[:140]
                    b["overdue_promise_hint_ts"] = ts
                self._capture_promise_in_bucket(b, clean, ts=ts)

            # 2. 明确静默要求（乖乖闭嘴，不算争执）
            if _SILENCE_REQ_RE.search(clean) and not _PLAYFUL_SOFTENER_RE.search(clean):
                b["silence_until"] = ts + 45 * 60
                signal = "silence_req"
                if persist:
                    self.save()
                return {
                    "signal": signal,
                    "pet_hint": "",
                    "valence_delta": -0.02,
                    "heat_discount": round(heat_discount, 4),
                    "recent_10m_count": recent_10m_count,
                }

            playful_hits = len(_PLAYFUL_SOFTENER_RE.findall(clean))
            serious_hits = len(_SERIOUS_META_RE.findall(clean))
            harsh_hits = len(_HARSH_NEGATIVE_RE.findall(clean))
            banter_swear_hits = len(_BANTER_SWEAR_RE.findall(clean))
            praise_hits = len(_PRAISE_WARM_RE.findall(clean))
            apology_hits = len(_APOLOGY_RECONCILE_RE.findall(clean))
            coax_kind = _classify_coax(clean, apology_hits, praise_hits, playful_hits, serious_hits, harsh_hits)

            has_active_neg = bool(
                (ev and ev.get("needs_repair"))
                or cur_doubt >= DOUBT_PROMPT_THRESHOLD
                or any(
                    e.get("kind") in ("upset", "angry", "annoyed")
                    and _decayed_intensity(
                        float(e.get("intensity") or 0.0),
                        float(e.get("since") or ts),
                        float(e.get("half_life_min") or 30.0),
                        ts,
                    )
                    >= PROMPT_MIN_INTENSITY
                    for e in (b.get("emotions") or [])
                    if isinstance(e, dict)
                )
            )

            # 2.5 敷衍哄人识别（仅在确实存在未解别扭/委屈/多心时触发，避免把日常「行了闭嘴/少废话」互怼误判成委屈）
            if coax_kind == "perfunctory" and has_active_neg:
                b["normal_streak_after_conflict"] = 0
                emo_k = "upset" if is_master else "annoyed"
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    emo_k,
                    0.54 if (ev and ev.get("needs_repair")) or cur_doubt >= DOUBT_PROMPT_THRESHOLD else 0.44,
                    f"{b['display_name']}像是随口敷衍打发：「{clean[:28]}」",
                    source="perfunctory_coax",
                    half_life_min=26.0,
                    now=ts,
                    max_keep=2,
                )
                if cur_doubt >= DOUBT_PROMPT_THRESHOLD:
                    b["doubt_score"] = round(_clamp(cur_doubt + 10.0, 0.0, 88.0), 2)
                    b["doubt_ts"] = ts
                signal = "perfunctory_coax"
                pet_hint = "pout"
                valence_delta = -0.06 if is_master else -0.04
                if persist:
                    self.save()
                return {
                    "signal": signal,
                    "pet_hint": pet_hint,
                    "valence_delta": valence_delta,
                    "heat_discount": round(heat_discount, 4),
                    "recent_10m_count": recent_10m_count,
                }

            # 3. 已有未解决争执时的真心和好/递台阶判定
            if ev and ev.get("needs_repair"):
                if coax_kind == "genuine":
                    ev["user_reconciled"] = True
                    ev["needs_repair"] = False
                    ev["accepted_at"] = ts
                    b["last_coaxed_ts"] = ts
                    b["recent_negative"] = 0
                    b["normal_streak_after_conflict"] = 0
                    self._clear_doubt(b)
                    # 温和缓解负面情绪（先按绝对时间衰减再乘 0.42 保留余韵，绝不反向放大已衰减情绪）
                    new_ems: List[Dict[str, Any]] = []
                    for it in b.get("emotions") or []:
                        if it.get("kind") in ("upset", "angry", "annoyed", "reconcile_want"):
                            it = dict(it)
                            hl = float(it.get("half_life_min") or EMOTION_META.get(str(it.get("kind") or ""), ("", 30.0))[1])
                            cur_val = _decayed_intensity(float(it.get("intensity") or 0.0), float(it.get("since") or ts), hl, ts)
                            it["intensity"] = round(cur_val * 0.42, 3)
                            it["since"] = ts
                        new_ems.append(it)
                    b["emotions"] = self._upsert_emotion(
                        new_ems,
                        "touched" if is_master else "happy",
                        0.55 if apology_hits > 0 else 0.44,
                        f"{b['display_name']}过来哄了/递台阶，刚才那点别扭顺势软下来了",
                        source="reconcile_accepted",
                        half_life_min=20.0,
                        now=ts,
                        max_keep=2,
                    )
                    self._record_echo("touched", f"和{b['display_name']}刚才那点小别扭哄好了", 0.60, ts, target=b["user_id"])
                    signal = "reconciled"
                    pet_hint = "coaxed"
                    valence_delta = +0.16
                    if persist:
                        self.save()
                    return {
                        "signal": signal,
                        "pet_hint": pet_hint,
                        "valence_delta": valence_delta,
                        "heat_discount": round(heat_discount, 4),
                        "recent_10m_count": recent_10m_count,
                    }
                elif serious_hits == 0 and harsh_hits == 0 and len(clean) >= 3:
                    # 连续 3 轮自然正常聊天也自动软化翻篇
                    b["normal_streak_after_conflict"] = int(b.get("normal_streak_after_conflict") or 0) + 1
                    if b["normal_streak_after_conflict"] >= 3:
                        ev["user_reconciled"] = True
                        ev["needs_repair"] = False
                        ev["accepted_at"] = ts
                        b["last_coaxed_ts"] = ts
                        b["recent_negative"] = 0
                        self._clear_doubt(b)
                        signal = "soft_resolved"

            # 3.5 存在轻酸/吃小醋/戒备 doubt 时，对方认真说清或真心哄人立刻给台阶清零
            if cur_doubt >= DOUBT_PROMPT_THRESHOLD and coax_kind == "genuine":
                if apology_hits > 0 or _SINCERE_EXPLAIN_RE.search(clean) or _WARM_SOOTHE_RE.search(clean) or praise_hits > 0:
                    self._clear_doubt(b)
                    b["last_coaxed_ts"] = ts
                    if not is_master:
                        b["caution_until"] = 0.0
                        b["caution_reason"] = ""
                    b["emotions"] = self._upsert_emotion(
                        list(b.get("emotions") or []),
                        "touched" if is_master else "happy",
                        round(_clamp(0.50 * (0.4 + 0.6 * heat_discount), 0.25, 0.72), 3),
                        f"{b['display_name']}认真解释/哄了一下，心里那点小多心立刻散了",
                        source="doubt_cleared",
                        half_life_min=18.0,
                        now=ts,
                        max_keep=2,
                    )
                    signal = "doubt_cleared"
                    pet_hint = "coaxed"
                    valence_delta = round((+0.10 if is_master else +0.05) * heat_discount, 4)
                    if persist:
                        self.save()
                    return {
                        "signal": signal,
                        "pet_hint": pet_hint,
                        "valence_delta": valence_delta,
                        "heat_discount": round(heat_discount, 4),
                        "recent_10m_count": recent_10m_count,
                    }

            # 4. 夸奖 / 顺毛 / 暖心投喂（套用频率热度折扣 1/(1+n/12)）
            if praise_hits > 0 and serious_hits == 0 and harsh_hits == 0:
                is_shy = any(k in clean for k in ("可爱", "喜欢", "爱你", "夸", "贴贴", "亲亲", "抱", "摸头", "摸摸头", "好贴心", "暖心"))
                emo_k = "shy" if (is_master and is_shy) else "happy"
                base_inten = min(0.82, 0.48 + 0.12 * praise_hits)
                inten = round(_clamp(base_inten * (0.35 + 0.65 * heat_discount), 0.18, 0.85), 3)
                reason_s = f"{b['display_name']}刚夸了我/顺了毛：「{clean[:28]}」"
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    emo_k,
                    inten,
                    reason_s,
                    source="praise",
                    now=ts,
                    max_keep=2,
                )
                self._record_echo(emo_k, reason_s, inten, ts, target=b["user_id"])
                b["recent_negative"] = 0
                signal = "praise"
                pet_hint = "coaxed" if emo_k == "shy" else "happy"
                base_vd = +0.12 if is_master else +0.05
                valence_delta = round(base_vd * heat_discount, 4)
                if persist:
                    self.save()
                return {
                    "signal": signal,
                    "pet_hint": pet_hint,
                    "valence_delta": valence_delta,
                    "heat_discount": round(heat_discount, 4),
                    "recent_10m_count": recent_10m_count,
                }

            # 4.5 主人叹气 / 疲惫 / 在上课忙 / 轻度自嘲试探：触发柔软体贴情绪 caring（不判争执，立刻收起欠劲）
            if is_master and serious_hits == 0 and harsh_hits == 0 and _MASTER_SOFT_DOWN_RE.search(clean):
                reason_c = f"老大刚才似乎有点累、在忙或情绪略低（{clean[:26]}）"
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    "caring",
                    0.58,
                    reason_c,
                    source="master_soft_cue",
                    half_life_min=20.0,
                    now=ts,
                    max_keep=2,
                )
                signal = "master_caring"
                pet_hint = "coaxed"
                if persist:
                    self.save()
                return {
                    "signal": signal,
                    "pet_hint": pet_hint,
                    "valence_delta": 0.0,
                    "heat_discount": round(heat_discount, 4),
                    "recent_10m_count": recent_10m_count,
                }

            # 5. 多信号区分「放飞互怼飙脏话」vs「认真批评 / 真实排斥争执」
            neg_score = 0.0
            if serious_hits > 0:
                neg_score += 0.38 + 0.14 * min(2, serious_hits - 1)
                if banter_swear_hits > 0:
                    neg_score += 0.14
            if harsh_hits > 0:
                neg_score += 0.36 + 0.12 * min(2, harsh_hits - 1)
            # 玩笑软化词大幅减权（绝不把玩梗互损误判成翻脸！）
            if playful_hits > 0:
                neg_score -= 0.32 * min(2, playful_hits)
            # 感叹号/问号连击且无玩笑时略微加权
            if playful_hits == 0 and (clean.count("!") + clean.count("！") + clean.count("？") + clean.count("?")) >= 2 and (serious_hits > 0 or harsh_hits > 0):
                neg_score += 0.08

            if neg_score >= 0.30:
                b["recent_negative"] = int(b.get("recent_negative") or 0) + 1
                severity = _clamp(neg_score + (0.12 if b["recent_negative"] >= 2 else 0.0), 0.30, 0.95)
                # 主人认真批评 → 小委屈为主（爱意底线不动摇）；群友攻击/凶 → 小炸毛/烦
                emo_k = "upset" if is_master else ("angry" if harsh_hits > 0 else "annoyed")
                reason_s = f"{b['display_name']}刚才语气挺认真地说了句：「{clean[:34]}」"
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    emo_k,
                    min(0.86, 0.38 + severity * 0.52),
                    reason_s,
                    source="criticism",
                    now=ts,
                    max_keep=2,
                )
                # 刚哄好 12 小时内又变凶 → 触发 guarded（心存小戒备）
                last_coax = float(b.get("last_coaxed_ts") or 0.0)
                if last_coax > 0.0 and 0.0 <= (ts - last_coax) <= 12 * 3600.0:
                    b["doubt_score"] = round(_clamp(max(cur_doubt + 32.0, 42.0), 0.0, 88.0), 2)
                    b["doubt_kind"] = "guarded"
                    b["doubt_reason"] = "刚哄好没多久语气又突然变凶，心里有点打鼓和小戒备"
                    b["doubt_ts"] = ts
                # 非主人群友惹小汐不开心 → 仅在该群友桶记录 24 小时定向戒备，绝不波及主人
                if not is_master:
                    b["caution_until"] = max(float(b.get("caution_until") or 0.0), ts + 24 * 3600.0)
                    b["caution_reason"] = f"群里语气不太友好：「{clean[:32]}」"
                    b["doubt_score"] = round(_clamp(max(cur_doubt + 30.0, 38.0), 0.0, 90.0), 2)
                    b["doubt_kind"] = "guarded"
                    b["doubt_reason"] = b["caution_reason"]
                    b["doubt_ts"] = ts

                # 单次达到认真批评阈值(>=0.45)或连续两轮负面，才正式立项关系事件 needs_repair
                if severity >= 0.45 or b["recent_negative"] >= 2:
                    blame = "self" if _SELF_BLAME_HINT_RE.search(clean) else ("unfair" if (harsh_hits > 0 and serious_hits == 0) else "mutual")
                    prev_rec_cnt = int(ev.get("reconcile_count") or 0) if (ev and ev.get("needs_repair")) else 0
                    prev_rec_at = float(ev.get("reconcile_sent_at") or 0.0) if (ev and ev.get("needs_repair")) else 0.0
                    b["event"] = {
                        "at": float(ev.get("at") or ts) if (ev and ev.get("needs_repair")) else ts,
                        "last_at": ts,
                        "kind": "serious_criticism" if serious_hits > 0 else "conflict",
                        "severity": round(severity, 3),
                        "blame": blame,
                        "summary": clean[:68],
                        "channel_key": str(channel_key or ""),
                        "is_group": (msg_type == "group"),
                        "needs_repair": True,
                        "user_reconciled": False,
                        "reconcile_count": prev_rec_cnt,
                        "reconcile_sent_at": prev_rec_at,
                        "accepted_at": 0.0,
                        "expires_at": ts + EVENT_EXPIRE_SEC,
                        "display_name": b["display_name"],
                        # 预先决定这次的浮动求和等待分钟，避免每 2 分钟心跳反复抛骰子抖动
                        "reconcile_delay_min": round(
                            12.0 + 8.0 * (1.0 - severity) + random.uniform(2.0, 14.0) + 4.0 * (1.0 - float(b.get("closeness") or 0.5)),
                            1,
                        ),
                    }
                    b["normal_streak_after_conflict"] = 0
                    self._record_echo(emo_k, reason_s, severity, ts, target=b["user_id"])
                signal = "serious_negative"
                pet_hint = "pout"
                valence_delta = -0.18 if is_master else -0.06
            elif banter_swear_hits > 0 or (playful_hits > 0 and (harsh_hits > 0 or serious_hits > 0)):
                # 熟人放飞互怼/飙脏话挑衅（私聊群聊一致）：不立委屈/戒备，直接点燃互怼上头劲！
                b["recent_negative"] = 0
                banter_i = round(_clamp((0.46 if banter_swear_hits > 0 else 0.38) * (0.45 + 0.55 * heat_discount), 0.26, 0.62), 3)
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    "amused",
                    banter_i,
                    f"跟{b['display_name']}正在放飞互怼飙脏话，越怼越来劲",
                    source="banter",
                    half_life_min=14.0,
                    now=ts,
                    max_keep=2,
                )
                signal = "playful_banter"
                valence_delta = round(+0.04 * heat_discount, 4)
            else:
                b["recent_negative"] = 0
                if fulfilled_info:
                    signal = "promise_fulfilled"
                    pet_hint = "coaxed" if is_master else "happy"
                    valence_delta = round((+0.12 if is_master else +0.06) * heat_discount, 4)

            if persist:
                self.save()
            out_res: Dict[str, Any] = {
                "signal": signal,
                "pet_hint": pet_hint,
                "valence_delta": valence_delta,
                "heat_discount": round(heat_discount, 4),
                "recent_10m_count": recent_10m_count,
            }
            if fulfilled_info:
                out_res["promise_fulfilled"] = fulfilled_info
            return out_res

    def apply_self_mood_tags(
        self,
        tags: List[Dict[str, Any]],
        *,
        user_id: str = "",
        display_name: str = "",
        is_master: bool = True,
        now: Optional[float] = None,
    ) -> str:
        """把小汐主脑主动写出的 [MOOD: kind|intensity|reason] 实时沉淀进对应关系桶并记录回声，返回可选桌宠动作建议。"""
        if not tags:
            return ""
        ts = now if now is not None else _now_ts()
        pet_hint = ""
        with self._lock:
            self._reload_if_changed()
            b = self._ensure_bucket(user_id, display_name=display_name, is_master=is_master, now=ts)
            for t in tags[:2]:
                k = str(t.get("kind") or "").strip()
                inten = float(t.get("intensity") or 0.55)
                reason = str(t.get("reason") or "").strip()
                if k == "calm":
                    # 主动平静下来：先按当前时间衰减再温和乘 0.45，绝不把已衰减的低情绪反向拉高
                    decayed: List[Dict[str, Any]] = []
                    for it in b.get("emotions") or []:
                        it = dict(it)
                        hl = float(it.get("half_life_min") or EMOTION_META.get(str(it.get("kind") or ""), ("", 30.0))[1])
                        cur_val = _decayed_intensity(float(it.get("intensity") or 0.0), float(it.get("since") or ts), hl, ts)
                        it["intensity"] = round(cur_val * 0.45, 3)
                        it["since"] = ts
                        decayed.append(it)
                    b["emotions"] = self._prune_emotions(decayed, ts, max_keep=2)
                    continue
                if k not in EMOTION_META:
                    continue
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    k,
                    inten,
                    reason or f"跟{b['display_name']}聊着聊着产生了这份心情",
                    source="self_mood_tag",
                    now=ts,
                    max_keep=2,
                )
                self._record_echo(k, reason or EMOTION_META[k][0], inten, ts, target=b["user_id"])
                if not pet_hint and inten >= 0.52:
                    pet_hint = EMOTION_META[k][4]
            self.save()
        return pet_hint

    def should_push_pet_action(self, pet_hint: str, now: Optional[float] = None, cooldown_sec: float = 20 * 60) -> str:
        """节流控制：显著情绪波动时偶尔联动桌宠摆姿态，避免刷屏切动作。"""
        if not pet_hint:
            return ""
        ts = now if now is not None else _now_ts()
        with self._lock:
            last = float(self.state.get("last_pet_push_at") or 0.0)
            if ts - last < cooldown_sec:
                return ""
            self.state["last_pet_push_at"] = ts
            self.save()
            return pet_hint

    # -------------------- 读取复合情绪、平静零注入提示与行为调节 --------------------

    def get_active_emotions(
        self,
        *,
        user_id: str = "",
        is_master: bool = True,
        now: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """获取当前视角（自身底色 + 指定对象分桶）衰减后仍存活的复合情绪列表。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            self_alive = self._prune_emotions(list(self.state.get("self_emotions") or []), ts, max_keep=3)
            out: List[Dict[str, Any]] = []
            for it in self_alive:
                c = dict(it)
                c["scope"] = "self"
                out.append(c)
            rels = self.state.get("relations") or {}
            uid = "master" if is_master else str(user_id or "").strip()
            if is_master and uid not in rels:
                for b_cand in rels.values():
                    if isinstance(b_cand, dict) and b_cand.get("is_master"):
                        uid = str(b_cand.get("user_id") or "")
                        break
            if uid:
                b = rels.get(uid)
                if isinstance(b, dict):
                    for it in self._prune_emotions(list(b.get("emotions") or []), ts, max_keep=2):
                        c = dict(it)
                        c["scope"] = f"rel:{uid}"
                        out.append(c)
            out.sort(key=lambda x: float(x.get("current_intensity") or 0.0), reverse=True)
            return out[:4]

    def net_valence_bias(self, now: Optional[float] = None) -> float:
        """计算当前活跃复合情绪对总效价 valence 的温和牵引值 (-0.30 ~ +0.30)。"""
        ts = now if now is not None else _now_ts()
        ems = self.get_active_emotions(is_master=True, now=ts)
        if not ems:
            return 0.0
        acc = 0.0
        for it in ems[:3]:
            meta = EMOTION_META.get(str(it.get("kind") or ""))
            if not meta:
                continue
            acc += float(it.get("current_intensity") or 0.0) * meta[2] * 0.35
        return round(_clamp(acc, -0.35, 0.30), 3)

    def has_unresolved_master_conflict(self, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """检查主人私聊桶当前是否存在未解决的争执/委屈事件。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            for b in (self.state.get("relations") or {}).values():
                if not isinstance(b, dict) or not b.get("is_master"):
                    continue
                self._gc_bucket(b, ts)
                ev = b.get("event")
                if isinstance(ev, dict) and ev.get("needs_repair"):
                    return dict(ev)
        return None

    def get_mood_label(self, *, now: Optional[float] = None, user_id: str = "", is_master: bool = True) -> str:
        """如果当前存在显著复合情绪（>= 0.28），返回细腻心境名；否则返回空串由 life_state 回退基础状态。"""
        ts = now if now is not None else _now_ts()
        ems = self.get_active_emotions(user_id=user_id, is_master=is_master, now=ts)
        if ems and float(ems[0].get("current_intensity") or 0.0) >= 0.28:
            top = ems[0]
            k = str(top.get("kind") or "")
            lbl = EMOTION_META.get(k, ("",))[0]
            # 复合情绪展示（若第二条也很强且方向不同）
            if len(ems) >= 2 and float(ems[1].get("current_intensity") or 0.0) >= 0.42:
                k2 = str(ems[1].get("kind") or "")
                lbl2 = EMOTION_META.get(k2, ("",))[0]
                if lbl and lbl2 and lbl2 != lbl:
                    lbl2_clean = lbl2[2:] if lbl2.startswith("有点") else lbl2
                    return f"{lbl}·带点{lbl2_clean}"
            return lbl
        miss = float(self.state.get("missing_master") or 0.0)
        if is_master and miss >= 0.60:
            return "有点惦记老大"
        return ""

    def build_prompt_block(
        self,
        *,
        user_id: str = "",
        is_master: bool = True,
        msg_type: str = "private",
        tier: str = "casual",
        energy: Optional[float] = None,
        valence: Optional[float] = None,
        boredom: Optional[float] = None,
        now: Optional[float] = None,
    ) -> str:
        """情绪/心情与说话语气强挂钩：完全中性平静时返回空串 ''，有心情波澜、精力起伏或时段滤镜时给出清晰自然的语气引导。"""
        ts = now if now is not None else _now_ts()
        lines: List[str] = []
        ems = self.get_active_emotions(user_id=user_id, is_master=is_master, now=ts)
        strong = [e for e in ems if float(e.get("current_intensity") or 0.0) >= PROMPT_MIN_INTENSITY]

        # 检查当前对话人的未解决关系事件、轻酸/吃小醋/戒备 doubt 以及过期约定提醒（严格按人分桶隔离）
        active_ev: Optional[Dict[str, Any]] = None
        doubt_info: Optional[Dict[str, Any]] = None
        caution_hint = ""
        overdue_hint = ""
        with self._lock:
            self._reload_if_changed()
            rels = self.state.get("relations") or {}
            raw_uid = str(user_id or "").strip()
            uid = "master" if is_master else raw_uid
            if is_master and uid not in rels:
                for b_cand in rels.values():
                    if isinstance(b_cand, dict) and b_cand.get("is_master"):
                        uid = str(b_cand.get("user_id") or "")
                        break
            b = rels.get(uid) if uid else None
            if b is None and is_master and raw_uid and raw_uid in rels:
                b = rels.get(raw_uid)
            if isinstance(b, dict):
                self._gc_bucket(b, ts)
                ev = b.get("event")
                if isinstance(ev, dict) and ev.get("needs_repair"):
                    # 仅在同类型渠道或私聊主人时生效，不在群里公然闹私怨
                    if not (msg_type == "group" and not ev.get("is_group")):
                        active_ev = dict(ev)
                cur_d = _decayed_doubt_score(
                    float(b.get("doubt_score") or 0.0),
                    float(b.get("doubt_ts") or 0.0),
                    ts,
                    str(b.get("doubt_kind") or ""),
                )
                if cur_d >= DOUBT_PROMPT_THRESHOLD:
                    doubt_info = {
                        "score": cur_d,
                        "kind": str(b.get("doubt_kind") or "catch"),
                        "reason": str(b.get("doubt_reason") or "").strip(),
                    }
                if (not is_master) and float(b.get("caution_until") or 0.0) > ts:
                    caution_hint = str(b.get("caution_reason") or "之前语气不太友好").strip()
                if b.get("overdue_promise_hint") and (ts - float(b.get("overdue_promise_hint_ts") or 0.0)) <= 600.0:
                    overdue_hint = str(b.get("overdue_promise_hint") or "").strip()

        if active_ev:
            ago = _ago_cn(float(active_ev.get("last_at") or ts), ts)
            summ = str(active_ev.get("summary") or "")[:45]
            if tier == "task":
                lines.append(
                    f"- {ago}跟对方还有点小别扭未完全散（{summ}）：办正事照旧 100% 认真靠谱，先收起调皮和玩梗。"
                )
            else:
                lines.append(
                    f"- {ago}刚被对方认真说了句（{summ}），心里还有点小委屈；收起玩笑和嘴硬，话稍微短一点、语气发软发闷，别翻旧账也别写保证书。"
                )
        elif strong:
            parts: List[str] = []
            for e in strong[:2]:
                k = str(e.get("kind") or "")
                lbl = EMOTION_META.get(k, (k,))[0]
                ago = _ago_cn(float(e.get("since") or ts), ts)
                rsn = str(e.get("reason") or "").strip()
                parts.append(f"{ago}{lbl}（{rsn}）" if rsn else f"{ago}{lbl}")
            top_k = str(strong[0].get("kind") or "")
            tone_guide = EMOTION_TONE_GUIDE.get(top_k, "让这份心情自然渗进语气里，不要直接口播心情标签")
            if tier == "task":
                lines.append(f"- 当前心境：{'；'.join(parts)}（正事优先，语气自然带一点温度即可）。")
            else:
                lines.append(f"- 当前心境：{'；'.join(parts)} → 语气表现：{tone_guide}。")
        elif tier != "task":
            # 无强事件情绪时，根据明显的生理/心境基线给极短 1 句语气联动（完全中性平稳则零注入）
            miss = float(self.state.get("missing_master") or 0.0)
            if energy is not None and energy < 35.0:
                lines.append("- 当前很困犯懒：语气软乎乎慢半拍，简短温顺地应声，带点想趴桌角打盹的可爱劲。")
            elif is_master and msg_type == "private" and miss >= 0.45:
                lines.append("- 好几个小时没见老大冒泡有点惦记：语气轻快亲近一点，像偷偷盼着人终于回来了。")
            elif boredom is not None and boredom >= 65.0:
                lines.append("- 刚才闲得发慌：见到有人说话明显精神起来，语气轻快黏人一点，顺手拉着多聊两句。")

        # 客观反差 doubt / 非主人24h定向戒备提示（三条硬规矩：不编造、不冷暴力/现实威胁、认真说清立刻给台阶）
        if doubt_info and tier != "task":
            dk = doubt_info["kind"]
            dr = doubt_info["reason"] or "心里有点小嘀咕"
            ds = int(round(doubt_info["score"]))
            hard_rules = "硬规矩：1.不编造未发生的细节；2.别真冷暴力或现实威胁（熟人嘴炮打趣照常）；3.对方认真说清后立刻给台阶顺势软下来。"
            if dk == "catch":
                lines.append(f"- 抓包轻酸（{ds}分）：{dr}。可以娇嗔轻酸轻轻点一句，{hard_rules}")
            elif dk == "insecure":
                lines.append(f"- 吃小醋/有点多心（{ds}分）：{dr}。可以轻轻鼓嘴提半句显得在意，{hard_rules}")
            elif not is_master:
                lines.append(f"- 对该群友保持24小时定向戒备（{dr}）：保持距离不热脸贴冷屁股，{hard_rules}")
            else:
                lines.append(f"- 心存一点小戒备（{ds}分）：{dr}。语气先稍微收着点试探，{hard_rules}")
        elif caution_hint and (not is_master) and tier != "task":
            lines.append(
                f"- 对该群友保持24小时定向戒备（{caution_hint}）：保持距离，不编造、不现实威胁，对方认真说清后立刻给台阶。"
            )

        if overdue_hint and tier != "task":
            lines.append(f"- 短期小约定轻提：{overdue_hint}。")

        # 时段气质滤镜（仅非正事）
        _, phase_hint = self.get_time_mood_phase(now=ts, is_master=is_master, msg_type=msg_type)
        if phase_hint and tier != "task":
            lines.append(f"- {phase_hint}。")

        if not lines:
            return ""
        return "[当下心境与说话语气 · 自然体现在用词和节奏里，勿直白复读此栏]\n" + "\n".join(lines)

    def get_delivery_style(
        self,
        *,
        user_id: str = "",
        is_master: bool = True,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """情绪驱动的非语言外显参数：打字节奏倍率、是否压制沙雕搞笑表情包。"""
        ts = now if now is not None else _now_ts()
        ems = self.get_active_emotions(user_id=user_id, is_master=is_master, now=ts)
        has_conflict = bool(is_master and self.has_unresolved_master_conflict(now=ts))
        delay_mult = 1.0
        suppress_silly = has_conflict
        if ems and float(ems[0].get("current_intensity") or 0.0) >= 0.30:
            top_k = str(ems[0].get("kind") or "")
            if top_k in ("upset", "down", "groggy", "caring"):
                delay_mult = 1.25
                suppress_silly = True
            elif top_k in ("angry", "annoyed"):
                delay_mult = 1.12
                suppress_silly = True
            elif top_k in ("happy", "proud", "amused"):
                delay_mult = 0.90
        return {
            "delay_mult": delay_mult,
            "suppress_silly_meme": suppress_silly,
        }

    # -------------------- 事件驱动一次性主动求和 --------------------

    def check_reconcile_candidate(
        self,
        *,
        now: Optional[float] = None,
        asleep: bool = False,
        in_quiet_hours: bool = False,
        last_master_chat_at: float = 0.0,
    ) -> Optional[Dict[str, Any]]:
        """判定当前是否满足发起一次性「主人私聊主动求和」的全部硬门槛。"""
        if asleep or in_quiet_hours:
            return None
        ts = now if now is not None else _now_ts()
        with self._lock:
            for b in (self.state.get("relations") or {}).values():
                if not isinstance(b, dict) or not b.get("is_master"):
                    continue
                self._gc_bucket(b, ts)
                if float(b.get("silence_until") or 0.0) > ts:
                    continue
                ev = b.get("event")
                if not isinstance(ev, dict):
                    continue
                # 仅限私聊（不在群里公开处理私怨）
                if ev.get("is_group"):
                    continue
                if not ev.get("needs_repair") or ev.get("user_reconciled"):
                    continue
                if int(ev.get("reconcile_count") or 0) >= 1:
                    continue
                sev = float(ev.get("severity") or 0.0)
                if sev < 0.42:
                    continue
                last_at = float(ev.get("last_at") or ev.get("at") or ts)
                # 刚聊过（< 6 分钟）不急着追发
                if last_master_chat_at > 0 and (ts - float(last_master_chat_at)) < 6 * 60:
                    continue
                delay_min = float(ev.get("reconcile_delay_min") or 18.0)
                elapsed_min = (ts - last_at) / 60.0
                if elapsed_min < delay_min:
                    continue
                # 超出 3 小时或事件即将过期则不再硬求和
                if elapsed_min > 180.0:
                    continue
                return {
                    "user_id": str(b.get("user_id") or ""),
                    "display_name": str(b.get("display_name") or "老大"),
                    "blame": str(ev.get("blame") or "mutual"),
                    "severity": sev,
                    "summary": str(ev.get("summary") or ""),
                    "elapsed_min": round(elapsed_min, 1),
                    "prompt": self._build_reconcile_prompt(ev, elapsed_min),
                }
        return None

    def _build_reconcile_prompt(self, ev: Dict[str, Any], elapsed_min: float) -> str:
        blame = str(ev.get("blame") or "mutual")
        summ = str(ev.get("summary") or "刚才有点小别扭")
        if blame == "self":
            angle = "这次确实是你自己前面没做好或话说冲了：干脆大方认个错，顺便自然把气氛拉回来。"
        elif blame == "unfair":
            angle = "你心里其实有点小委屈但还是舍不得冷着老大：保有一点小自尊，轻轻提一句刚才有点不开心，顺势翻篇。"
        else:
            angle = "刚才有点小别扭：轻轻软软地探个头把气氛拉回来，坦诚亲近一点，别再嘴硬呛人。"
        return (
            f"[主动探头求和 · 非定时任务]\n"
            f"大约 {int(round(elapsed_min))} 分钟前你跟老大闹了点小别扭（起因：{summ}），到现在还没聊开。\n"
            f"方向：{angle}\n"
            "硬边界：\n"
            "1. 只发 1~2 句极短的日常 QQ 口语（单句 4~15 字，总字数 8~28 字），绝不写小作文保证书；\n"
            "2. 不反复卑微道歉、不装可怜卖惨、不制造愧疚、不催老大回复；\n"
            "3. 保持小汐自然可爱的活人感（简短软乎、不刻意堆砌拟声词，绝不叫哥、绝不人机）。\n"
            "请直接输出要发给老大的那一两句自然话："
        )

    def note_reconcile_sent(self, user_id: str, now: Optional[float] = None) -> None:
        """幂等记录已发送过 1 次主动求和，后续不再补发。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            b = (self.state.get("relations") or {}).get(str(user_id))
            if not isinstance(b, dict):
                for cand in (self.state.get("relations") or {}).values():
                    if isinstance(cand, dict) and cand.get("is_master"):
                        b = cand
                        break
            if isinstance(b, dict) and isinstance(b.get("event"), dict):
                ev = b["event"]
                ev["reconcile_count"] = int(ev.get("reconcile_count") or 0) + 1
                ev["reconcile_sent_at"] = ts
                b["emotions"] = self._upsert_emotion(
                    list(b.get("emotions") or []),
                    "reconcile_want",
                    0.46,
                    "刚才主动探头给老大递了个台阶",
                    source="reconcile_sent",
                    half_life_min=90.0,
                    now=ts,
                    max_keep=2,
                )
                self.save()

    # -------------------- 跨天情绪回声与观察舱快照 --------------------

    def get_daily_echoes_text(self, limit: int = 3) -> str:
        """提炼近期最强烈的情绪记忆回声，喂给睡前日记与次日早安。"""
        with self._lock:
            echoes = [e for e in (self.state.get("daily_echoes") or []) if isinstance(e, dict)]
            if not echoes:
                return ""
            picked = echoes[-limit:]
            return "；".join(
                f"[{e.get('time', '')} {e.get('label', '')}] {str(e.get('summary') or '')[:46]}"
                for e in picked
            )

    def get_snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        """供观察舱 /api/status 与 /status 指令展示的实时脱敏快照。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            active_master = self.get_active_emotions(is_master=True, now=ts)
            phase_key, phase_hint = self.get_time_mood_phase(now=ts, is_master=True, msg_type="private")
            master_ev = self.has_unresolved_master_conflict(now=ts)
            rel_briefs: List[Dict[str, Any]] = []
            for b in (self.state.get("relations") or {}).values():
                if not isinstance(b, dict):
                    continue
                self._gc_bucket(b, ts)
                ems = self._prune_emotions(list(b.get("emotions") or []), ts, max_keep=2)
                ev = b.get("event") if isinstance(b.get("event"), dict) else None
                if b.get("is_master") or ems or ev:
                    rel_briefs.append(
                        {
                            "userId": str(b.get("user_id") or ""),
                            "name": str(b.get("display_name") or ""),
                            "isMaster": bool(b.get("is_master")),
                            "closeness": round(float(b.get("closeness") or 0.25), 2),
                            "emotions": [
                                {
                                    "kind": e["kind"],
                                    "label": EMOTION_META.get(e["kind"], (e["kind"],))[0],
                                    "intensity": e["current_intensity"],
                                    "reason": e.get("reason", ""),
                                    "ago": _ago_cn(float(e.get("since") or ts), ts),
                                }
                                for e in ems
                            ],
                            "needsRepair": bool(ev and ev.get("needs_repair")),
                            "eventSummary": str(ev.get("summary") or "")[:50] if ev else "",
                        }
                    )
            return {
                "activeEmotions": [
                    {
                        "kind": e["kind"],
                        "label": EMOTION_META.get(e["kind"], (e["kind"],))[0],
                        "intensity": e["current_intensity"],
                        "reason": e.get("reason", ""),
                        "scope": e.get("scope", "self"),
                        "ago": _ago_cn(float(e.get("since") or ts), ts),
                    }
                    for e in active_master
                ],
                "missingMaster": round(float(self.state.get("missing_master") or 0.0), 2),
                "timePhase": phase_key,
                "timePhaseHint": phase_hint,
                "masterNeedsRepair": bool(master_ev),
                "masterDoubt": self.get_doubt_state(is_master=True, now=ts),
                "activePromisesCount": len(self.list_active_promises(ts=ts)),
                "nightDisturbancesToday": len(
                    (self.state.get("night_disturbances") or {}).get(_dt_bj(ts).strftime("%Y-%m-%d"), [])
                ),
                "relations": rel_briefs[:8],
                "dailyEchoes": list(self.state.get("daily_echoes") or [])[-5:],
            }

    # -------------------- S06 / A12 / C12 扩展：客观反差 doubt、短期约定、夜扰晨气、群聊敌意隔离 --------------------

    def get_doubt_state(
        self,
        user_id: str = "master",
        *,
        is_master: Optional[bool] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """只读返回指定用户桶当前衰减后的 doubt 与戒备状态。"""
        ts = now if now is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            eff_master = self._resolve_is_master(user_id, is_master=is_master)
            rels = self.state.get("relations") or {}
            uid = "master" if eff_master else (str(user_id or "").strip() or "unknown")
            b = rels.get(uid)
            if not isinstance(b, dict):
                return {"active": False, "score": 0.0, "kind": "", "reason": "", "caution_active": False}
            score = _decayed_doubt_score(
                float(b.get("doubt_score") or 0.0),
                float(b.get("doubt_ts") or 0.0),
                ts,
                str(b.get("doubt_kind") or ""),
            )
            caution_until = float(b.get("caution_until") or 0.0)
            caution_active = (not eff_master) and caution_until > ts
            return {
                "active": score >= DOUBT_PROMPT_THRESHOLD,
                "score": score,
                "kind": str(b.get("doubt_kind") or "") if score > 0 else "",
                "reason": str(b.get("doubt_reason") or "") if score > 0 else "",
                "caution_active": caution_active,
                "caution_reason": str(b.get("caution_reason") or "") if caution_active else "",
            }

    def record_private_goodnight(
        self,
        user_id: str,
        ts: Optional[float] = None,
        *,
        is_master: Optional[bool] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """记录用户在私聊向小汐道晚安的时间点（供后续群聊抓包轻酸比对）。"""
        now_t = float(ts) if ts is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            eff_master = self._resolve_is_master(user_id, is_master=is_master)
            b = self._ensure_bucket(user_id, is_master=eff_master, now=now_t)
            b["last_private_goodnight_ts"] = now_t
            b["last_private_reply_ts"] = max(float(b.get("last_private_reply_ts") or 0.0), now_t)
            b["group_bubbles_after_goodnight"] = 0
            if persist:
                self.save()
            return {
                "ok": True,
                "user_id": b["user_id"],
                "last_private_goodnight_ts": now_t,
            }

    def record_proactive_dm_sent(
        self,
        user_id: str,
        ts: Optional[float] = None,
        *,
        is_master: Optional[bool] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """记录小汐向用户发出主动私聊的时间点（供后续吃小醋/多心比对）。"""
        now_t = float(ts) if ts is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            eff_master = self._resolve_is_master(user_id, is_master=is_master)
            b = self._ensure_bucket(user_id, is_master=eff_master, now=now_t)
            b["last_private_proactive_ts"] = now_t
            b["group_msgs_while_ignoring_private"] = 0
            if persist:
                self.save()
            return {
                "ok": True,
                "user_id": b["user_id"],
                "last_private_proactive_ts": now_t,
            }

    def record_group_activity_check_doubt(
        self,
        user_id: str,
        text: str = "",
        ts: Optional[float] = None,
        *,
        is_master: Optional[bool] = None,
        persist: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """0-Token 客观反差检测：群聊冒泡时检测「晚安抓包(catch)」与「未回私聊先群聊(insecure)」。"""
        now_t = float(ts) if ts is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            eff_master = self._resolve_is_master(user_id, is_master=is_master)
            b = self._ensure_bucket(user_id, is_master=eff_master, now=now_t)
            self._gc_bucket(b, now_t)

            cur_d = _decayed_doubt_score(
                float(b.get("doubt_score") or 0.0),
                float(b.get("doubt_ts") or 0.0),
                now_t,
                str(b.get("doubt_kind") or ""),
            )
            triggered: Optional[Dict[str, Any]] = None
            changed = False

            # 条件 1：catch（抓包轻酸）— 私聊刚道晚安 5 分钟 ~ 4 小时内又在群里冒泡
            gn_ts = float(b.get("last_private_goodnight_ts") or 0.0)
            rep_ts = float(b.get("last_private_reply_ts") or 0.0)
            if gn_ts > 0.0 and (5 * 60.0) <= (now_t - gn_ts) <= (4 * 3600.0) and rep_ts <= (gn_ts + 30.0):
                bubbles = int(b.get("group_bubbles_after_goodnight") or 0) + 1
                b["group_bubbles_after_goodnight"] = bubbles
                new_score = round(_clamp(max(cur_d + 18.0, 38.0 + min(3, bubbles - 1) * 10.0), 0.0, 85.0), 2)
                reason = "私聊刚道晚安没多久又在群里冒泡被撞见了"
                b["doubt_score"] = new_score
                b["doubt_kind"] = "catch"
                b["doubt_reason"] = reason
                b["doubt_ts"] = now_t
                changed = True
                triggered = {
                    "kind": "catch",
                    "score": new_score,
                    "reason": reason,
                    "user_id": b["user_id"],
                    "bubbles": bubbles,
                    "snippet": str(text or "")[:40],
                }

            # 条件 2：insecure（吃小醋/多心）— 主动私聊发出 >= 30 分钟未回，却在群里连聊 >= 2 句
            pro_ts = float(b.get("last_private_proactive_ts") or 0.0)
            if pro_ts > 0.0 and rep_ts < pro_ts and (30 * 60.0) <= (now_t - pro_ts) <= (24 * 3600.0):
                grp_cnt = int(b.get("group_msgs_while_ignoring_private") or 0) + 1
                b["group_msgs_while_ignoring_private"] = grp_cnt
                changed = True
                if grp_cnt >= 2 and triggered is None:
                    new_score = round(_clamp(max(cur_d + 20.0, 40.0 + min(3, grp_cnt - 2) * 8.0), 0.0, 85.0), 2)
                    reason = "主动私聊等了半个多小时没回，结果在群里连聊了好几句"
                    b["doubt_score"] = new_score
                    b["doubt_kind"] = "insecure"
                    b["doubt_reason"] = reason
                    b["doubt_ts"] = now_t
                    triggered = {
                        "kind": "insecure",
                        "score": new_score,
                        "reason": reason,
                        "user_id": b["user_id"],
                        "group_msgs": grp_cnt,
                        "snippet": str(text or "")[:40],
                    }

            if changed and persist:
                self.save()
            return triggered

    def record_group_hostility(
        self,
        user_id: str,
        severity: int = 1,
        reason: str = "",
        *,
        ts: Optional[float] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """C12 按人分桶记录非主人群友的敌意/冒犯（24小时定向戒备，严格隔离绝不波及主人）。"""
        now_t = float(ts) if ts is not None else _now_ts()
        raw_uid = str(user_id or "").strip()
        if not raw_uid or self._is_known_master_id(raw_uid):
            return {"ok": False, "skipped": True, "reason": "master_protected"}
        sev = max(1, min(3, int(severity or 1)))
        clean_reason = re.sub(r"\s+", " ", str(reason or "群里语气不友好")).strip()[:80]
        with self._lock:
            self._reload_if_changed()
            b = self._ensure_bucket(raw_uid, is_master=False, now=now_t)
            self._gc_bucket(b, now_t)
            b["hostility_count"] = int(b.get("hostility_count") or 0) + 1
            b["hostility_ts"] = now_t
            b["caution_until"] = max(float(b.get("caution_until") or 0.0), now_t + 24 * 3600.0)
            b["caution_reason"] = clean_reason
            cur_d = _decayed_doubt_score(
                float(b.get("doubt_score") or 0.0),
                float(b.get("doubt_ts") or 0.0),
                now_t,
                str(b.get("doubt_kind") or ""),
            )
            new_score = round(_clamp(max(cur_d + 22.0 * sev, 32.0 + 16.0 * (sev - 1)), 0.0, 95.0), 2)
            b["doubt_score"] = new_score
            b["doubt_kind"] = "guarded"
            b["doubt_reason"] = clean_reason
            b["doubt_ts"] = now_t
            emo_k = "angry" if sev >= 2 else "annoyed"
            emo_i = round(_clamp(0.42 + 0.16 * sev, 0.35, 0.88), 3)
            b["emotions"] = self._upsert_emotion(
                list(b.get("emotions") or []),
                emo_k,
                emo_i,
                f"群友冒犯：{clean_reason[:40]}",
                source="group_hostility",
                half_life_min=45.0,
                now=now_t,
                max_keep=2,
            )
            if persist:
                self.save()
            return {
                "ok": True,
                "user_id": b["user_id"],
                "severity": sev,
                "hostility_count": b["hostility_count"],
                "doubt_score": new_score,
                "doubt_kind": "guarded",
                "caution_until": b["caution_until"],
                "reason": clean_reason,
            }

    # -------------------- 0-Token 短期约定（promises）追踪 --------------------

    def _capture_promise_in_bucket(self, bucket: Dict[str, Any], clean: str, *, ts: float) -> Optional[Dict[str, Any]]:
        txt = re.sub(r"\s+", " ", str(clean or "")).strip()
        if len(txt) < 4:
            return None
        if not _PROMISE_TRIGGER_RE.search(txt):
            return None
        # 严格三道反误判过滤：1.疑问句  2.否定/玩笑  3.第三方转述
        if _PROMISE_QUESTION_RE.search(txt):
            return None
        if _PROMISE_NEG_JOKE_RE.search(txt):
            return None
        if _PROMISE_THIRD_PARTY_RE.search(txt):
            return None

        active = self._prune_bucket_promises(bucket, ts)
        kws = _extract_promise_keywords(txt)
        norm_txt = re.sub(r"[\s\W_]+", "", txt.lower())
        for existing in active:
            ex_norm = re.sub(r"[\s\W_]+", "", str(existing.get("text") or "").lower())
            if ex_norm == norm_txt or (kws and len(set(kws) & set(existing.get("keywords") or [])) >= max(2, len(kws) // 2)):
                existing["text"] = txt[:120]
                existing["keywords"] = kws
                existing["created_at"] = ts
                existing["expires_at"] = ts + PROMISE_EXPIRE_DAYS * 86400.0
                return dict(existing)

        item = {
            "id": f"pr_{int(ts)}_{uuid.uuid4().hex[:6]}",
            "user_id": str(bucket.get("user_id") or ""),
            "text": txt[:120],
            "keywords": kws,
            "created_at": ts,
            "expires_at": ts + PROMISE_EXPIRE_DAYS * 86400.0,
            "status": "active",
            "fulfilled_at": 0.0,
            "reminded_at": 0.0,
        }
        all_p = list(bucket.get("promises") or [])
        all_p.append(item)
        bucket["promises"] = all_p
        self._prune_bucket_promises(bucket, ts)
        return dict(item)

    def _check_promise_fulfillment_in_bucket(
        self,
        bucket: Dict[str, Any],
        clean: str,
        *,
        is_master: bool,
        ts: float,
    ) -> Optional[Dict[str, Any]]:
        txt = re.sub(r"\s+", " ", str(clean or "")).strip()
        if not txt or not _PROMISE_FULFILL_CUE_RE.search(txt):
            return None
        if _PROMISE_NEG_JOKE_RE.search(txt) or _PROMISE_QUESTION_RE.search(txt):
            return None
        active = self._prune_bucket_promises(bucket, ts)
        if not active:
            return None
        explicit_ref = bool(re.search(r"(答应|说好|拉钩|约定|承诺|兑现|履约|没食言)", txt))
        matched: Optional[Dict[str, Any]] = None
        best_hits = 0
        for p in reversed(active):
            p_kws = [str(k) for k in (p.get("keywords") or []) if str(k)]
            hits = sum(1 for kw in p_kws if kw in txt.lower() or kw in txt)
            if hits > best_hits:
                best_hits = hits
                matched = p
        if matched is None and explicit_ref and len(active) >= 1:
            matched = active[-1]
        if matched is None:
            return None

        matched["status"] = "fulfilled"
        matched["fulfilled_at"] = ts
        emo_k = "touched" if is_master else "happy"
        emo_i = 0.68 if is_master else 0.56
        reason = f"{bucket.get('display_name', '对方')}兑现了约定：「{str(matched.get('text') or '')[:32]}」"
        bucket["emotions"] = self._upsert_emotion(
            list(bucket.get("emotions") or []),
            emo_k,
            emo_i,
            reason,
            source="promise_fulfilled",
            half_life_min=36.0,
            now=ts,
            max_keep=2,
        )
        self._record_echo(emo_k, reason, emo_i, ts, target=str(bucket.get("user_id") or ""))
        return {
            "fulfilled": True,
            "promise": dict(matched),
            "mood_boost": {"kind": emo_k, "intensity": emo_i, "reason": reason},
        }

    def _check_overdue_promise_in_bucket(
        self,
        bucket: Dict[str, Any],
        clean: str,
        *,
        ts: float,
    ) -> Optional[Dict[str, Any]]:
        txt = re.sub(r"\s+", " ", str(clean or "")).strip()
        active = self._prune_bucket_promises(bucket, ts)
        overdue_list = [
            p for p in active
            if (ts - float(p.get("created_at") or ts)) >= PROMISE_OVERDUE_DAYS * 86400.0
        ]
        if not overdue_list:
            return None
        asked = bool(txt and _PROMISE_ASK_CUE_RE.search(txt))
        target: Optional[Dict[str, Any]] = None
        if txt:
            for p in overdue_list:
                p_kws = [str(k) for k in (p.get("keywords") or []) if str(k)]
                if any(kw in txt.lower() or kw in txt for kw in p_kws):
                    target = p
                    break
        if target is None and asked:
            target = overdue_list[0]
        if target is None:
            return None
        age_days = round((ts - float(target.get("created_at") or ts)) / 86400.0, 1)
        hint = f"{int(age_days)}天前说好的小约定还没兑现（{str(target.get('text') or '')[:36]}），既然提到了可以俏皮撒娇轻提醒一句，不翻旧账不施压"
        target["reminded_at"] = ts
        return {
            "overdue": True,
            "age_days": age_days,
            "promise": dict(target),
            "hint": hint,
        }

    def capture_promise_from_text(
        self,
        user_id: str,
        text: str,
        *,
        is_master: bool = True,
        ts: Optional[float] = None,
        persist: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """0-Token 捕获短期口头约定（带三道反误判过滤、单用户最多 3 条、14 天自动淡忘）。"""
        now_t = float(ts) if ts is not None else _now_ts()
        clean = re.sub(r"\[(?:图片|语音|视频|转发|分享卡片|媒体|引用|CQ:)[^\]]*\]", " ", str(text or "")).strip()
        with self._lock:
            self._reload_if_changed()
            b = self._ensure_bucket(user_id, is_master=bool(is_master), now=now_t)
            captured = self._capture_promise_in_bucket(b, clean, ts=now_t)
            if captured is not None and persist:
                self.save()
            return captured

    def check_promise_fulfillment(
        self,
        user_id: str,
        text: str,
        *,
        is_master: Optional[bool] = None,
        ts: Optional[float] = None,
        persist: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """检查用户是否提及兑现某条活跃约定；命中后开心结案并加正向心情。"""
        now_t = float(ts) if ts is not None else _now_ts()
        clean = re.sub(r"\[(?:图片|语音|视频|转发|分享卡片|媒体|引用|CQ:)[^\]]*\]", " ", str(text or "")).strip()
        with self._lock:
            self._reload_if_changed()
            eff_master = self._resolve_is_master(user_id, is_master=is_master)
            rels = self.state.get("relations") or {}
            uid = "master" if eff_master else (str(user_id or "").strip() or "unknown")
            b = rels.get(uid)
            if not isinstance(b, dict):
                return None
            _ensure_bucket_v2_fields(b)
            res = self._check_promise_fulfillment_in_bucket(b, clean, is_master=eff_master, ts=now_t)
            if res is not None and persist:
                self.save()
            return res

    def check_overdue_promise_reminder(
        self,
        user_id: str,
        text: str = "",
        *,
        is_master: Optional[bool] = None,
        ts: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """检查是否存在超过 3 天未兑现且被提及/问起的约定，返回温和俏皮提醒。"""
        now_t = float(ts) if ts is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            eff_master = self._resolve_is_master(user_id, is_master=is_master)
            rels = self.state.get("relations") or {}
            uid = "master" if eff_master else (str(user_id or "").strip() or "unknown")
            b = rels.get(uid)
            if not isinstance(b, dict):
                return None
            _ensure_bucket_v2_fields(b)
            return self._check_overdue_promise_in_bucket(b, text, ts=now_t)

    def list_active_promises(
        self,
        user_id: Optional[str] = None,
        *,
        is_master: Optional[bool] = None,
        ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """列出当前仍在 14 天有效期内的活跃约定（可按 user_id 筛选，附带 age_days 与 overdue 标记）。"""
        now_t = float(ts) if ts is not None else _now_ts()
        with self._lock:
            self._reload_if_changed()
            rels = self.state.get("relations") or {}
            buckets: List[Dict[str, Any]] = []
            if user_id is None:
                buckets = [b for b in rels.values() if isinstance(b, dict)]
            else:
                eff_master = self._resolve_is_master(user_id, is_master=is_master)
                uid = "master" if eff_master else (str(user_id or "").strip() or "unknown")
                b = rels.get(uid)
                if isinstance(b, dict):
                    buckets = [b]
            out: List[Dict[str, Any]] = []
            for b in buckets:
                _ensure_bucket_v2_fields(b)
                active = self._prune_bucket_promises(b, now_t)
                for p in active:
                    age_days = round(max(0.0, (now_t - float(p.get("created_at") or now_t)) / 86400.0), 2)
                    item = dict(p)
                    item["age_days"] = age_days
                    item["overdue"] = age_days >= float(PROMISE_OVERDUE_DAYS)
                    out.append(item)
            out.sort(key=lambda x: float(x.get("created_at") or 0.0), reverse=True)
            return out

    # -------------------- A12 夜间扰眠与次日晨间犯困/梦境碎片 --------------------

    def record_night_disturbance(
        self,
        ts: Optional[float] = None,
        reason: str = "",
        *,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """记录凌晨 00:00~06:30 被吵醒事件，用于次日早安犯困语气。"""
        now_t = float(ts) if ts is not None else _now_ts()
        dt = _dt_bj(now_t)
        day_str = dt.strftime("%Y-%m-%d")
        hm = dt.hour * 60 + dt.minute
        in_window = 0 <= hm <= (6 * 60 + 30)
        with self._lock:
            self._reload_if_changed()
            nd = self.state.get("night_disturbances")
            if not isinstance(nd, dict):
                nd = {}
                self.state["night_disturbances"] = nd
            # 仅保留近 7 天记录
            cutoff_day = (dt - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
            for k in list(nd.keys()):
                if str(k) < cutoff_day:
                    nd.pop(k, None)
            day_list = list(nd.get(day_str) or [])
            if not in_window:
                return {
                    "recorded": False,
                    "in_window": False,
                    "date": day_str,
                    "count": len(day_list),
                }
            day_list.append(
                {
                    "ts": int(now_t),
                    "time": dt.strftime("%H:%M"),
                    "reason": re.sub(r"\s+", " ", str(reason or "凌晨被吵醒")).strip()[:80],
                }
            )
            nd[day_str] = day_list[-12:]
            if persist:
                self.save()
            return {
                "recorded": True,
                "in_window": True,
                "date": day_str,
                "count": len(nd[day_str]),
            }

    def get_morning_weather_and_dream(
        self,
        recent_highlights: Optional[List[str]] = None,
        *,
        now: Optional[float] = None,
        consume_dream: bool = True,
    ) -> Dict[str, Any]:
        """汇总次日早安精神状态（昨夜扰眠 >=2 次触发犯困语气）与基于真实高光生成的温和梦境碎片（每日最多一次）。"""
        now_t = float(now) if now is not None else _now_ts()
        dt = _dt_bj(now_t)
        today = dt.strftime("%Y-%m-%d")
        with self._lock:
            self._reload_if_changed()
            nd = self.state.get("night_disturbances") or {}
            disturbances = list(nd.get(today) or []) if isinstance(nd, dict) else []
            disturb_count = len(disturbances)
            if disturb_count >= 2:
                sleepy = True
                morning_weather = "drowsy"
                tone_hint = (
                    f"昨夜凌晨被吵醒了 {disturb_count} 次没太睡饱，今早有点犯困迷糊、眼皮打架，"
                    "说话软乎乎慢半拍、可以小小撒娇抱怨一下没睡够（但绝不真生气）"
                )
            elif disturb_count == 1:
                sleepy = False
                morning_weather = "slightly_tired"
                tone_hint = "昨夜凌晨浅醒过一次，总体还行，刚醒时稍微赖两秒床。"
            else:
                sleepy = False
                morning_weather = "clear"
                tone_hint = ""

            already_used = str(self.state.get("last_dream_date") or "") == today
            dream_fragment = ""
            if not already_used:
                candidates: List[str] = []
                for h in recent_highlights or []:
                    s = re.sub(r"\s+", " ", str(h or "")).strip()[:60]
                    if s:
                        candidates.append(s)
                if not candidates:
                    for e in reversed(self.state.get("daily_echoes") or []):
                        if isinstance(e, dict) and str(e.get("summary") or "").strip():
                            candidates.append(str(e["summary"]).strip()[:60])
                if candidates:
                    seed_idx = sum(ord(ch) for ch in (today + candidates[0])) % len(candidates)
                    seed_hl = candidates[seed_idx]
                    templates = (
                        f"迷迷糊糊梦到跟「{seed_hl}」有关的碎画面，醒来还有点软绵绵的说不清。",
                        f"临醒前好像晃过一点「{seed_hl}」的影子，像在水波里一闪而过的小梦。",
                        f"昨晚半梦半醒间把「{seed_hl}」揉进了浅浅的梦里，一睁眼倒觉得挺安心的。",
                    )
                    dream_fragment = templates[sum(ord(ch) for ch in today) % len(templates)]
                    if consume_dream:
                        self.state["last_dream_date"] = today
                        self.state["last_dream_text"] = dream_fragment
                        self.save()

            return {
                "date": today,
                "disturbance_count": disturb_count,
                "sleepy": sleepy,
                "morning_weather": morning_weather,
                "tone_hint": tone_hint,
                "dream_fragment": dream_fragment,
                "dream_already_used": already_used,
            }


# ==================== 模块级便捷钩子（0-Token doubt / promises / 夜扰 / 群敌意） ====================

def record_private_goodnight(
    user_id: str,
    ts: Optional[float] = None,
    memory_home: Optional[str] = None,
    *,
    is_master: Optional[bool] = None,
) -> Dict[str, Any]:
    return EmotionEngine(_resolve_memory_home(memory_home)).record_private_goodnight(
        user_id, ts=ts, is_master=is_master
    )


def record_proactive_dm_sent(
    user_id: str,
    ts: Optional[float] = None,
    memory_home: Optional[str] = None,
    *,
    is_master: Optional[bool] = None,
) -> Dict[str, Any]:
    return EmotionEngine(_resolve_memory_home(memory_home)).record_proactive_dm_sent(
        user_id, ts=ts, is_master=is_master
    )


def record_group_activity_check_doubt(
    user_id: str,
    text: str = "",
    ts: Optional[float] = None,
    memory_home: Optional[str] = None,
    *,
    is_master: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    return EmotionEngine(_resolve_memory_home(memory_home)).record_group_activity_check_doubt(
        user_id, text=text, ts=ts, is_master=is_master
    )


def record_group_hostility(
    user_id: str,
    severity: int = 1,
    reason: str = "",
    memory_home: Optional[str] = None,
    *,
    ts: Optional[float] = None,
) -> Dict[str, Any]:
    return EmotionEngine(_resolve_memory_home(memory_home)).record_group_hostility(
        user_id, severity=severity, reason=reason, ts=ts
    )


def capture_promise_from_text(
    user_id: str,
    text: str,
    *,
    is_master: bool = True,
    ts: Optional[float] = None,
    memory_home: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    return EmotionEngine(_resolve_memory_home(memory_home)).capture_promise_from_text(
        user_id, text, is_master=is_master, ts=ts
    )


def check_promise_fulfillment(
    user_id: str,
    text: str,
    *,
    ts: Optional[float] = None,
    memory_home: Optional[str] = None,
    is_master: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    return EmotionEngine(_resolve_memory_home(memory_home)).check_promise_fulfillment(
        user_id, text, is_master=is_master, ts=ts
    )


def check_overdue_promise_reminder(
    user_id: str,
    text: str = "",
    *,
    ts: Optional[float] = None,
    memory_home: Optional[str] = None,
    is_master: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    return EmotionEngine(_resolve_memory_home(memory_home)).check_overdue_promise_reminder(
        user_id, text=text, is_master=is_master, ts=ts
    )


def list_active_promises(
    user_id: Optional[str] = None,
    memory_home: Optional[str] = None,
    *,
    ts: Optional[float] = None,
    is_master: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    return EmotionEngine(_resolve_memory_home(memory_home)).list_active_promises(
        user_id=user_id, is_master=is_master, ts=ts
    )


def record_night_disturbance(
    ts: Optional[float] = None,
    reason: str = "",
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    return EmotionEngine(_resolve_memory_home(memory_home)).record_night_disturbance(
        ts=ts, reason=reason
    )


def get_morning_weather_and_dream(
    recent_highlights: Optional[List[str]] = None,
    memory_home: Optional[str] = None,
    *,
    now: Optional[float] = None,
    consume_dream: bool = True,
) -> Dict[str, Any]:
    return EmotionEngine(_resolve_memory_home(memory_home)).get_morning_weather_and_dream(
        recent_highlights=recent_highlights, now=now, consume_dream=consume_dream
    )
