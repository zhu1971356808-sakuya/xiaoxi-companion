"""零登录《明日方舟：终末地》zmdlogs.com 公开数据客户端。

核心特性：
1. 零账号 / 零凭据：仅访问 `https://zmdlogs.com` 公开榜单页与公开角色配装接口（默认 10s 超时、60s 响应缓存、可配置 base_url 与结构变更优雅降级）；
2. 中文 + 拼音全拼 + 首字母模糊匹配（支持 `ld`/`luodan`/`罗丹`、`fb4`/`丰碑4`、`plk`/`佩丽卡` 等，无 pypinyin 时自动走内置音节表 + GBK 声母回落）；
3. 增量「顶屁股通告」差分引擎：`diff_leaderboard` 精确计算名次变动（`old_rank -> new_rank`、新进前 N、被挤出前 N、新榜一、被顶目标）；
4. 15 分钟窗口合批：`batch_rank_diffs(diffs, window_sec=900)` 将同一时间窗内多榜更新与同榜连刷合并为一条干净摘要；
5. `format_zmd_reply` 输出精简 QQ 可直接发送的战报文本。
"""
from __future__ import annotations

import difflib
import html as html_lib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from pypinyin import Style as _PY_STYLE, lazy_pinyin as _lazy_pinyin  # type: ignore
except Exception:
    _lazy_pinyin = None
    _PY_STYLE = None

DEFAULT_BASE_URL = "https://zmdlogs.com"
DEFAULT_TIMEOUT = 10.0
DEFAULT_CACHE_TTL = 60.0
DEFAULT_USER_AGENT = "XiaoXi-ZmdLog-Client/1.0 (+public-readonly)"

_CACHE_LOCK = threading.Lock()
_RESPONSE_CACHE: Dict[str, Tuple[float, Any]] = {}


# =============================================================================
# 1. BUILT-IN ENDFIELD CATALOG & PINYIN / INITIAL FUZZY MATCHER
# =============================================================================
# Curated syllable table covering Endfield boss / dungeon / operator names (zero external dep)
_CHAR_PINYIN: Dict[str, str] = {
    "危": "wei", "境": "jing", "再": "zai", "现": "xian", "碎": "sui", "片": "pian",
    "机": "ji", "合": "he", "约": "yue", "战": "zhan", "争": "zheng", "回": "hui", "响": "xiang",
    "影": "ying", "拓": "tuo", "丰": "feng", "碑": "bei", "期": "qi", "苦": "ku", "难": "nan",
    "残": "can", "酷": "ku", "暴": "bao", "君": "jun", "武": "wu", "装": "zhuang",
    "罗": "luo", "丹": "dan", "三": "san", "位": "wei", "一": "yi", "体": "ti",
    "白": "bai", "垩": "e", "界": "jie", "卫": "wei", "阮": "ruan",
    "聂": "nie", "菲": "fei", "斯": "si", "阿": "a", "莱": "lai", "克": "ke", "琉": "liu",
    "巨": "ju", "山": "shan", "犼": "hou", "兽": "shou", "蚀": "shi", "噪": "zao", "雷": "lei",
    "幽": "you", "林": "lin", "之": "zhi", "怒": "nu", "撼": "han", "雾": "wu", "火": "huo",
    "群": "qun", "把": "ba", "戏": "xi", "王": "wang", "清": "qing", "波": "bo", "访": "fang", "客": "ke",
    "中": "zhong", "见": "jian", "灼": "zhuo", "痛": "tong", "疤": "ba", "痕": "hen",
    "怨": "yuan", "憎": "zeng", "海": "hai", "血": "xue", "肉": "rou", "熔": "rong", "点": "dian",
    "呼": "hu", "吼": "hou", "炽": "chi", "焰": "yan", "无": "wu", "造": "zao", "物": "wu",
    "矢": "shi", "环": "huan", "伺": "si", "狂": "kuang", "冲": "chong", "盾": "dun", "止": "zhi",
    "安": "an", "于": "yu", "磐": "pan", "石": "shi", "浊": "zhuo", "流": "liu", "具": "ju",
    "沉": "chen", "寂": "ji", "视": "shi", "枯": "ku", "竭": "jie", "退": "tui", "潮": "chao",
    "涌": "yong", "遗": "yi", "恨": "hen", "污": "wu", "脉": "mai", "死": "si", "鸣": "ming",
    "仪": "yi", "式": "shi", "旋": "xuan", "表": "biao", "象": "xiang", "忿": "fen", "鼓": "gu",
    "咆": "pao", "声": "sheng", "刺": "ci", "阵": "zhen", "刻": "ke", "形": "xing", "生": "sheng",
    "杀": "sha", "暗": "an", "曜": "yao", "霆": "ting", "沛": "pei", "然": "ran", "轰": "hong",
    "角": "jiao", "定": "ding", "深": "shen", "呓": "yi", "语": "yu", "受": "shou", "缚": "fu",
    "相": "xiang", "引": "yin", "骸": "hai", "延": "yan", "展": "zhan", "虫": "chong", "傀": "kui",
    "应": "ying", "凶": "xiong", "行": "xing", "揭": "jie", "明": "ming", "刃": "ren", "穿": "chuan",
    "水": "shui", "野": "ye", "性": "xing", "旧": "jiu", "事": "shi", "弓": "gong", "弩": "nu",
    "斧": "fu", "柄": "bing", "纪": "ji", "年": "nian", "毒": "du", "求": "qiu", "旁": "pang",
    "门": "men", "外": "wai", "道": "dao", "大": "da", "地": "di", "的": "de", "弃": "qi", "子": "zi",
    # Characters
    "佩": "pei", "丽": "li", "卡": "ka", "陈": "chen", "千": "qian", "狼": "lang",
    "赛": "sai", "希": "xi", "艾": "ai", "维": "wei", "文": "wen", "娜": "na",
    "洁": "jie", "尔": "er", "塔": "ta", "黎": "li", "风": "feng", "万": "wan", "汀": "ting",
    "伊": "yi", "冯": "feng", "潘": "pan", "埃": "ai", "特": "te", "拉": "la",
    "鳍": "qi", "黛": "dai", "别": "bie", "礼": "li", "汤": "tang", "洛": "luo", "茜": "xi",
    "骏": "jun", "庄": "zhuang", "方": "fang", "宜": "yi", "弭": "mi", "弗": "fu",
    "诀": "jue", "祀": "si", "提": "ti", "梨": "li", "诺": "nuo", "河": "he",
    "管": "guan", "理": "li", "员": "yuan", "甜": "tian", "派": "pai", "余": "yu", "烬": "jin",
}

# GB2312 level-1 Hanzi alphabetical boundary codes for automatic initial extraction
_GBK_INITIAL_BOUNDS: Tuple[Tuple[int, str], ...] = (
    (0xB0A1, "a"), (0xB0C5, "b"), (0xB2C1, "c"), (0xB4EE, "d"),
    (0xB6EA, "e"), (0xB7A2, "f"), (0xB8C1, "g"), (0xB9FE, "h"),
    (0xBBF7, "j"), (0xBFA6, "k"), (0xC0AC, "l"), (0xC2E8, "m"),
    (0xC4C3, "n"), (0xC5B6, "o"), (0xC5BE, "p"), (0xC6DA, "q"),
    (0xC8BB, "r"), (0xC8F6, "s"), (0xCBFA, "t"), (0xCDDA, "w"),
    (0xCEF4, "x"), (0xD1B9, "y"), (0xD4D1, "z"),
)

KNOWN_BOSSES: List[Dict[str, Any]] = [
    {"slug": "dung01_group_bossrush01", "name": "危境再现·罗丹", "dungeon": "危境再现", "aliases": ["罗丹", "ld", "luodan", "危境罗丹", "bossrush01"]},
    {"slug": "dung01_group_bossrush02", "name": "危境再现·三位一体", "dungeon": "危境再现", "aliases": ["三位一体", "swyt", "sanweiyiti", "bossrush02"]},
    {"slug": "dung01_group_bossrush03", "name": "危境再现·白垩界卫", "dungeon": "危境再现", "aliases": ["白垩界卫", "bejw", "baiejiewei", "界卫", "bossrush03"]},
    {"slug": "dung02_group_bossrush01", "name": "危境再现·阮一", "dungeon": "危境再现", "aliases": ["阮一", "ry", "ruanyi"]},
    {"slug": "dung02_group_bossrush02", "name": "危境再现·聂菲斯", "dungeon": "危境再现", "aliases": ["聂菲斯", "nfs", "niefeisi"]},
    {"slug": "dung02_group_bossrush03", "name": "危境再现·阿莱克琉斯", "dungeon": "危境再现", "aliases": ["阿莱克琉斯", "alkls", "alaikeliusi"]},
    {"slug": "dung02_group_minibossrush01", "name": "巨山犼兽", "dungeon": "危境碎片", "aliases": ["巨山犼兽", "jshs", "jushanhoushou", "犼兽"]},
    {"slug": "dung02_group_minibossrush02", "name": "蚀影噪雷", "dungeon": "危境碎片", "aliases": ["蚀影噪雷", "syzl", "shiyingzaolei"]},
    {"slug": "dung02_group_minibossrush03", "name": "幽林之怒", "dungeon": "危境碎片", "aliases": ["幽林之怒", "ylzn", "youlinzhinu"]},
    {"slug": "indie_contract002", "name": "危机合约", "dungeon": "危机合约", "aliases": ["危机合约", "wjhy", "weijiheyue", "合约"]},
    {"slug": "indie_battletower001_ex", "name": "白刃穿水·残酷", "dungeon": "战争回响", "aliases": ["战争回响", "zzhx", "brcs", "爬塔", "白刃穿水"]},
    {"slug": "indie_battletower007_ex", "name": "死兽鸣吼·残酷", "dungeon": "战争回响", "aliases": ["死兽鸣吼", "ssmh"]},
    {"slug": "indie_hard008_s", "name": "怨憎雾海·苦难", "dungeon": "影拓丰碑1期 · 灼痛疤痕", "aliases": ["丰碑1", "fb1", "fengbei1", "怨憎雾海"]},
    {"slug": "indie_hard013_s", "name": "沉寂视界·苦难", "dungeon": "影拓丰碑2期 · 浊流具现", "aliases": ["丰碑2", "fb2", "fengbei2", "沉寂视界"]},
    {"slug": "indie_hard016_s", "name": "仪式旋流·苦难", "dungeon": "影拓丰碑3期 · 死寂争鸣", "aliases": ["丰碑3", "fb3", "fengbei3", "仪式旋流"]},
    {"slug": "indie_hard022_s", "name": "撼山雾火·苦难", "dungeon": "影拓丰碑4期 · 山中见犼", "aliases": ["丰碑4", "fb4", "fengbei4", "影拓丰碑4", "影拓丰碑4期", "山中见犼", "撼山雾火", "hswh"]},
    {"slug": "indie_hard023_s", "name": "兽群把戏·苦难", "dungeon": "影拓丰碑4期 · 山中见犼", "aliases": ["丰碑4-2", "fb4-2", "兽群把戏", "sqbx"]},
    {"slug": "indie_hard024_s", "name": "山犼争王·苦难", "dungeon": "影拓丰碑4期 · 山中见犼", "aliases": ["丰碑4-3", "fb4-3", "山犼争王", "shzw"]},
    {"slug": "indie_hard025_s", "name": "清波访客·苦难", "dungeon": "影拓丰碑4期 · 山中见犼", "aliases": ["丰碑4-4", "fb4-4", "清波访客", "qbfk"]},
    {"slug": "indie_hard026_s", "name": "兽影生杀·苦难", "dungeon": "影拓丰碑5期 · 幽影刻形", "aliases": ["丰碑5", "fb5", "fengbei5", "兽影生杀"]},
    {"slug": "indie_hard030_s", "name": "受缚之影·苦难", "dungeon": "影拓丰碑6期 · 深林呓语", "aliases": ["丰碑6", "fb6", "fengbei6", "受缚之影"]},
    {"slug": "indie_hard034_n8", "name": "凶行揭明·三位一体Ⅷ", "dungeon": "影拓丰碑 · 暴君武装", "aliases": ["暴君武装", "bjwz", "凶行揭明"]},
]

KNOWN_CHARACTERS: List[Dict[str, Any]] = [
    {"key": "chr_0004_pelica", "name": "佩丽卡", "aliases": ["plk", "peilika", "pelica"]},
    {"key": "chr_0005_chen", "name": "陈千语", "aliases": ["cqy", "chenqianyu", "chen", "小陈"]},
    {"key": "chr_0006_wolfgd", "name": "狼卫", "aliases": ["lw", "langwei", "wolfgd"]},
    {"key": "chr_0011_seraph", "name": "赛希", "aliases": ["sx", "saixi", "seraph"]},
    {"key": "chr_0012_avywen", "name": "艾维文娜", "aliases": ["awwn", "aiweiwenna", "avywen"]},
    {"key": "chr_0013_aglina", "name": "洁尔佩塔", "aliases": ["jept", "jieerpeita", "aglina", "安洁"]},
    {"key": "chr_0015_lifeng", "name": "黎风", "aliases": ["lf", "lifeng"]},
    {"key": "chr_0016_laevat", "name": "莱万汀", "aliases": ["lwt", "laiwanting", "laevat", "42"]},
    {"key": "chr_0017_yvonne", "name": "伊冯", "aliases": ["yf", "yifeng", "yvonne"]},
    {"key": "chr_0018_dapan", "name": "大潘", "aliases": ["dp", "dapan"]},
    {"key": "chr_0021_whiten", "name": "埃特拉", "aliases": ["atl", "aitela", "whiten"]},
    {"key": "chr_0024_deepfin", "name": "深鳍", "aliases": ["sq", "shenqi", "deepfin"]},
    {"key": "chr_0025_ardelia", "name": "艾尔黛拉", "aliases": ["aedl", "aierdaila", "ardelia"]},
    {"key": "chr_0026_lastrite", "name": "别礼", "aliases": ["bl", "bieli", "lastrite"]},
    {"key": "chr_0027_tangtang", "name": "汤汤", "aliases": ["tt", "tangtang"]},
    {"key": "chr_0028_wulfa", "name": "洛茜", "aliases": ["lx", "luoxi", "wulfa"]},
    {"key": "chr_0029_pograni", "name": "骏卫", "aliases": ["jw", "junwei", "pograni"]},
    {"key": "chr_0030_zhuangfy", "name": "庄方宜", "aliases": ["zfy", "zhuangfangyi", "zhuangfy"]},
    {"key": "chr_0031_mifu", "name": "弭弗", "aliases": ["mf", "mifu"]},
    {"key": "chr_0032_lizhiyan", "name": "诀", "aliases": ["jue", "lizhiyan"]},
    {"key": "chr_0034_typhoea", "name": "提弗洛斯", "aliases": ["tfls", "tifuluosi", "typhoea"]},
    {"key": "chr_0035_liino", "name": "梨诺", "aliases": ["ln", "linuo", "liino"]},
    {"key": "chr_0037_minghe", "name": "明河", "aliases": ["mh", "minghe"]},
    {"key": "chr_9000_endmin", "name": "管理员", "aliases": ["gly", "guanliyuan", "endmin"]},
]


def _gbk_initial(ch: str) -> str:
    try:
        b = ch.encode("gbk")
    except Exception:
        return ""
    if len(b) != 2:
        return ""
    code = (b[0] << 8) + b[1]
    if code < 0xB0A1 or code > 0xD7F9:
        return ""
    last = ""
    for bound, letter in _GBK_INITIAL_BOUNDS:
        if code >= bound:
            last = letter
        else:
            break
    return last


def to_pinyin_forms(text: str) -> Tuple[str, str]:
    """将中文/混排词转换为 (全拼, 声母首字母)，自动兼容 pypinyin 与纯标准库回落。"""
    raw = str(text or "").strip().lower()
    if not raw:
        return "", ""

    if _lazy_pinyin is not None and _PY_STYLE is not None:
        try:
            full = "".join(_lazy_pinyin(raw, style=_PY_STYLE.NORMAL, errors="default"))
            init = "".join(_lazy_pinyin(raw, style=_PY_STYLE.FIRST_LETTER, errors="default"))
            full = re.sub(r"[^a-z0-9]+", "", full.lower())
            init = re.sub(r"[^a-z0-9]+", "", init.lower())
            return full, init
        except Exception:
            pass

    full_parts: List[str] = []
    init_parts: List[str] = []
    for ch in raw:
        if "a" <= ch <= "z" or "0" <= ch <= "9":
            full_parts.append(ch)
            init_parts.append(ch)
        elif "\u4e00" <= ch <= "\u9fff":
            syl = _CHAR_PINYIN.get(ch)
            if syl:
                full_parts.append(syl)
                init_parts.append(syl[0])
            else:
                g = _gbk_initial(ch)
                if g:
                    full_parts.append(g)
                    init_parts.append(g)
    return "".join(full_parts), "".join(init_parts)


def _norm_query(q: str) -> str:
    return re.sub(r"[\s·•\-_/：:()（）]+", "", str(q or "").strip().lower())


def fuzzy_match_entity(
    query: str,
    catalog: Sequence[Dict[str, Any]],
    *,
    limit: int = 5,
) -> List[Tuple[float, Dict[str, Any]]]:
    """中文 + 拼音全拼 + 首字母缩写 + 别名多维模糊匹配，按相关度降序返回 [(score, item), ...]。"""
    q_raw = str(query or "").strip()
    q_norm = _norm_query(q_raw)
    if not q_norm:
        return []
    q_full, q_init = to_pinyin_forms(q_raw)

    scored: List[Tuple[float, Dict[str, Any]]] = []
    for item in catalog:
        slug = str(item.get("slug") or item.get("key") or "").strip()
        name = str(item.get("name") or "").strip()
        dungeon = str(item.get("dungeon") or "").strip()
        aliases = [str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()]

        # Build candidate matching tokens (name, sub-parts after ·, dungeon, aliases, slug)
        tokens: List[Tuple[str, float]] = []
        if slug:
            tokens.append((_norm_query(slug), 1.0))
        if name:
            tokens.append((_norm_query(name), 1.0))
            for part in re.split(r"[·•/\s-]+", name):
                pn = _norm_query(part)
                if pn and pn != _norm_query(name):
                    tokens.append((pn, 0.98))
        for al in aliases:
            tokens.append((_norm_query(al), 0.99))
        if dungeon:
            tokens.append((_norm_query(dungeon), 0.88))
            for part in re.split(r"[·•/\s-]+", dungeon):
                pn = _norm_query(part)
                if pn:
                    tokens.append((pn, 0.85))
                    # Auto-recognize "影拓丰碑4期" -> "丰碑4" / "fb4"
                    m_fb = re.search(r"丰碑(\d+)", pn)
                    if m_fb:
                        n = m_fb.group(1)
                        tokens.append((f"丰碑{n}", 0.97))
                        tokens.append((f"fb{n}", 0.97))
                        tokens.append((f"fengbei{n}", 0.96))

        best = 0.0
        for tok, weight in tokens:
            if not tok:
                continue
            if q_norm == tok:
                best = max(best, 100.0 * weight)
                continue
            t_full, t_init = to_pinyin_forms(tok)
            if q_norm == t_init and len(q_norm) >= 2:
                best = max(best, 96.0 * weight)
            elif q_norm == t_full and len(q_norm) >= 2:
                best = max(best, 95.0 * weight)
            elif q_full and t_full and q_full == t_full and len(q_full) >= 2:
                best = max(best, 94.0 * weight)
            elif q_norm in tok:
                cov = len(q_norm) / max(1, len(tok))
                best = max(best, (75.0 + 18.0 * cov) * weight)
            elif tok in q_norm and len(tok) >= 2:
                cov = len(tok) / max(1, len(q_norm))
                best = max(best, (70.0 + 16.0 * cov) * weight)
            elif t_full and q_norm in t_full and len(q_norm) >= 3:
                cov = len(q_norm) / max(1, len(t_full))
                best = max(best, (68.0 + 15.0 * cov) * weight)
            elif t_init and q_norm in t_init and len(q_norm) >= 2:
                cov = len(q_norm) / max(1, len(t_init))
                best = max(best, (65.0 + 15.0 * cov) * weight)
            else:
                # Sequence ratio fallback for typos
                ratio = max(
                    difflib.SequenceMatcher(None, q_norm, tok).ratio(),
                    difflib.SequenceMatcher(None, q_norm, t_full).ratio() if t_full else 0.0,
                )
                if ratio >= 0.62:
                    best = max(best, ratio * 62.0 * weight)

        if best >= 40.0:
            scored.append((round(best, 2), item))

    scored.sort(key=lambda x: (-x[0], str(x[1].get("slug") or x[1].get("key") or "")))
    return scored[: max(1, int(limit or 5))]


def match_boss(query: str, *, catalog: Optional[Sequence[Dict[str, Any]]] = None, limit: int = 5) -> List[Tuple[float, Dict[str, Any]]]:
    return fuzzy_match_entity(query, catalog if catalog is not None else KNOWN_BOSSES, limit=limit)


def match_character(query: str, *, catalog: Optional[Sequence[Dict[str, Any]]] = None, limit: int = 5) -> List[Tuple[float, Dict[str, Any]]]:
    return fuzzy_match_entity(query, catalog if catalog is not None else KNOWN_CHARACTERS, limit=limit)


# =============================================================================
# 2. HTTP CLIENT WITH 60S RESPONSE CACHE & GRACEFUL HTML/JSON PARSING
# =============================================================================
def _parse_duration_to_ms(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        # Heuristic: values < 1000 with decimals might be seconds; integer >= 1000 is ms
        return int(round(v)) if v >= 1000 or isinstance(val, int) else int(round(v * 1000))
    s = str(val).strip()
    m = re.match(r"^(\d+):(\d+(?:\.\d+)?)$", s)
    if m:
        mins = int(m.group(1))
        secs = float(m.group(2))
        return int(round((mins * 60.0 + secs) * 1000.0))
    m2 = re.match(r"^(\d+(?:\.\d+)?)\s*(ms|s|秒)?$", s, re.IGNORECASE)
    if m2:
        num = float(m2.group(1))
        unit = (m2.group(2) or "").lower()
        if unit == "ms":
            return int(round(num))
        if unit in ("s", "秒") or "." in m2.group(1):
            return int(round(num * 1000.0))
        return int(round(num))
    return None


def format_duration_ms(ms: Optional[int]) -> str:
    if ms is None or ms < 0:
        return "--"
    secs = ms / 1000.0
    if secs >= 60.0:
        mins = int(secs // 60)
        rem = secs - mins * 60
        return f"{mins}:{rem:06.3f}"
    return f"{secs:.3f}s"


def _parse_int_commas(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return int(round(val))
    m = re.search(r"(\d[\d,]*)", str(val))
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


class _LeaderboardTableParser(HTMLParser):
    """Stdlib HTML parser extracting the first ranking <table> from a zmdlogs.com boss page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._in_table = False
        self._table_done = False
        self._in_row = False
        self._in_cell = False
        self._cur_cell: List[str] = []
        self._cur_href: str = ""
        self._cur_row: List[Tuple[str, str]] = []
        self.rows: List[List[Tuple[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
        elif t == "table" and not self._table_done:
            self._in_table = True
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cur_cell = []
            self._cur_href = ""
        elif self._in_cell:
            self._cur_cell.append(" ")
            if t == "a" and amap.get("href") and not self._cur_href:
                self._cur_href = amap["href"].strip()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = re.sub(r"\s+", " ", "".join(self._cur_cell)).strip()
            self._cur_row.append((txt, self._cur_href))
        elif self._in_cell:
            self._cur_cell.append(" ")
        elif t == "tr" and self._in_row:
            self._in_row = False
            if self._cur_row:
                self.rows.append(self._cur_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self.rows:
                self._table_done = True

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._in_cell:
            self._cur_cell.append(data)


def _normalize_row(raw: Dict[str, Any], fallback_rank: int) -> Dict[str, Any]:
    rank_val = raw.get("rank")
    if rank_val is None:
        rank = fallback_rank
    else:
        m = re.search(r"\d+", str(rank_val))
        rank = int(m.group(0)) if m else fallback_rank

    player = str(
        raw.get("player")
        or raw.get("accountDisplayName")
        or raw.get("account_name")
        or raw.get("nickname")
        or raw.get("name")
        or ""
    ).strip()
    account_id = str(
        raw.get("account_id")
        or raw.get("accountId")
        or raw.get("player_id")
        or raw.get("uid")
        or ""
    ).strip()
    dur_ms = _parse_duration_to_ms(
        raw.get("duration_ms") if raw.get("duration_ms") is not None else (
            raw.get("durationMs") if raw.get("durationMs") is not None else raw.get("duration_str") or raw.get("clear_time") or raw.get("time")
        )
    )
    dur_str = str(raw.get("duration_str") or raw.get("clear_time") or "").strip() or format_duration_ms(dur_ms)
    dps = _parse_int_commas(raw.get("dps") if raw.get("dps") is not None else raw.get("total_dps"))
    team_raw = raw.get("team") or raw.get("members") or raw.get("party") or ""
    if isinstance(team_raw, list):
        team = " / ".join(str(x).strip() for x in team_raw if str(x).strip())
    else:
        team = str(team_raw).strip()

    return {
        "rank": rank,
        "player": player or account_id or f"Player#{rank}",
        "account_id": account_id,
        "main_carry": str(raw.get("main_carry") or raw.get("mainCarry") or raw.get("carry") or "").strip(),
        "duration_ms": dur_ms,
        "duration_str": dur_str,
        "dps": dps,
        "team": team,
        "recorded_at": str(raw.get("recorded_at") or raw.get("battleEndAt") or raw.get("time_str") or "").strip(),
        "report_url": str(raw.get("report_url") or raw.get("reportUrl") or raw.get("battleId") or "").strip(),
    }


def _parse_html_leaderboard(html_text: str, base_url: str, limit: int = 20) -> Tuple[str, List[Dict[str, Any]]]:
    parser = _LeaderboardTableParser()
    parser.feed(html_text)
    parser.close()
    if not parser.rows:
        return parser.title.strip(), []

    # Detect header row
    start_idx = 0
    header_texts = [c[0] for c in parser.rows[0]]
    if any(h in " ".join(header_texts) for h in ("排名", "Rank", "账号", "击杀时间", "DPS")):
        start_idx = 1

    out: List[Dict[str, Any]] = []
    for idx, cells in enumerate(parser.rows[start_idx:], start=1):
        if len(out) >= limit:
            break
        texts = [html_lib.unescape(c[0]).strip() for c in cells]
        hrefs = [c[1] for c in cells]
        if len(texts) < 3:
            continue
        # Standard zmdlogs.com columns: [排名, 主C, 账号, 击杀时间, 总 DPS, 成员构成, 时间, 报告]
        rank_m = re.match(r"^\s*(\d+)", texts[0])
        rank_num = int(rank_m.group(1)) if rank_m else idx
        main_carry = texts[1] if len(texts) > 1 else ""
        player = texts[2] if len(texts) > 2 else ""
        dur_str = texts[3] if len(texts) > 3 else ""
        dps_val = _parse_int_commas(texts[4]) if len(texts) > 4 else None
        team_str = texts[5] if len(texts) > 5 else ""
        rec_at = texts[6] if len(texts) > 6 else ""
        rep_href = next((h for h in reversed(hrefs) if h), "")
        if rep_href and rep_href.startswith("/"):
            rep_href = base_url.rstrip("/") + rep_href

        out.append(
            {
                "rank": rank_num,
                "player": player or f"Player#{rank_num}",
                "account_id": "",
                "main_carry": main_carry,
                "duration_ms": _parse_duration_to_ms(dur_str),
                "duration_str": dur_str or "--",
                "dps": dps_val,
                "team": team_str,
                "recorded_at": rec_at,
                "report_url": rep_href,
            }
        )
    return html_lib.unescape(parser.title).strip(), out


def _parse_json_leaderboard(data: Any, limit: int = 20) -> Tuple[str, List[Dict[str, Any]]]:
    title = ""
    raw_list: List[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        title = str(data.get("bossName") or data.get("boss_name") or data.get("title") or data.get("name") or "").strip()
        for key in ("rows", "entries", "records", "rankings", "leaderboard", "items", "data"):
            val = data.get(key)
            if isinstance(val, list):
                raw_list = val
                break
    rows = [
        _normalize_row(r, idx)
        for idx, r in enumerate(raw_list[:limit], start=1)
        if isinstance(r, dict)
    ]
    return title, rows


def clear_zmd_cache() -> None:
    with _CACHE_LOCK:
        _RESPONSE_CACHE.clear()


class ZmdLogClient:
    """无登录态 zmdlogs.com 公开数据客户端（内置 60s TTL 响应缓存与动态目录合并）。"""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        cache_ttl: float = DEFAULT_CACHE_TTL,
    ) -> None:
        self.base_url = str(base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.timeout = max(1.0, float(timeout or DEFAULT_TIMEOUT))
        self.cache_ttl = max(0.0, float(cache_ttl if cache_ttl is not None else DEFAULT_CACHE_TTL))
        self._boss_catalog: List[Dict[str, Any]] = [dict(b) for b in KNOWN_BOSSES]
        self._char_catalog: List[Dict[str, Any]] = [dict(c) for c in KNOWN_CHARACTERS]

    def _cached_get(self, url: str) -> Tuple[bool, int, str, bytes, bool, str]:
        """Return (ok, status, content_type, body, from_cache, error)."""
        now = time.time()
        cache_key = f"GET:{url}"
        if self.cache_ttl > 0:
            with _CACHE_LOCK:
                hit = _RESPONSE_CACHE.get(cache_key)
                if hit and (now - hit[0]) < self.cache_ttl:
                    status, ctype, body = hit[1]
                    return True, status, ctype, body, True, ""

        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept": "application/json, text/html;q=0.9, */*;q=0.5",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                ctype = str(resp.headers.get("Content-Type") or "")
                body = resp.read(6 * 1024 * 1024)
            if 200 <= status < 300 and self.cache_ttl > 0:
                with _CACHE_LOCK:
                    _RESPONSE_CACHE[cache_key] = (now, (status, ctype, body))
                    if len(_RESPONSE_CACHE) > 128:
                        oldest = sorted(_RESPONSE_CACHE.items(), key=lambda kv: kv[1][0])[:32]
                        for k, _ in oldest:
                            _RESPONSE_CACHE.pop(k, None)
            return True, status, ctype, body, False, ""
        except urllib.error.HTTPError as exc:
            return False, int(exc.code), str(exc.headers.get("Content-Type") or "") if exc.headers else "", b"", False, f"HTTP {exc.code}"
        except Exception as exc:
            return False, 0, "", b"", False, f"网络不可达或超时: {exc}"

    def _merge_boss_options(self, boss_options: Sequence[Dict[str, Any]]) -> None:
        existing = {b["slug"] for b in self._boss_catalog}
        for opt in boss_options:
            if not isinstance(opt, dict):
                continue
            slug = str(opt.get("bossSlug") or opt.get("slug") or "").strip()
            name = str(opt.get("bossName") or opt.get("name") or "").strip()
            dungeon = str(opt.get("dungeonName") or opt.get("dungeon") or "").strip()
            if slug and slug not in existing:
                existing.add(slug)
                self._boss_catalog.append({"slug": slug, "name": name or slug, "dungeon": dungeon, "aliases": []})

    def fetch_boss_leaderboard(self, boss_query: str, *, limit: int = 20) -> Dict[str, Any]:
        """按中文/拼音/首字母或 slug 查询指定 Boss 竞速榜（自动兼容 HTML 表格与 JSON 接口）。"""
        matches = match_boss(boss_query, catalog=self._boss_catalog, limit=5)
        if matches:
            boss = matches[0][1]
            slug = str(boss["slug"])
            boss_name = str(boss.get("name") or slug)
            dungeon = str(boss.get("dungeon") or "")
        elif re.fullmatch(r"[A-Za-z0-9_-]{4,64}", str(boss_query or "").strip()):
            slug = str(boss_query).strip()
            boss_name = slug
            dungeon = ""
        else:
            return {
                "ok": False,
                "kind": "leaderboard",
                "error": f"未匹配到 Boss「{boss_query}」，可尝试如 罗丹 / ld / 丰碑4 / fb4 / 危机合约",
                "suggestions": [b["name"] for b in self._boss_catalog[:6]],
            }

        cap = max(1, int(limit or 20))
        candidate_urls = [
            f"{self.base_url}/boss/{urllib.parse.quote(slug)}",
            f"{self.base_url}/api/bosses/{urllib.parse.quote(slug)}",
            f"{self.base_url}/api/leaderboards/{urllib.parse.quote(slug)}",
        ]
        last_err = ""
        for url in candidate_urls:
            ok, status, ctype, body, from_cache, err = self._cached_get(url)
            if not ok:
                last_err = err
                # Network unreachable -> don't hammer fallback URLs
                if status == 0:
                    break
                continue

            text = body.decode("utf-8", errors="replace")
            is_json = "application/json" in ctype.lower() or text.lstrip().startswith(("{", "["))
            if is_json:
                try:
                    parsed_json = json.loads(text)
                except Exception as exc:
                    last_err = f"JSON 解析失败: {exc}"
                    continue
                parsed_title, rows = _parse_json_leaderboard(parsed_json, limit=cap)
            else:
                parsed_title, rows = _parse_html_leaderboard(text, self.base_url, limit=cap)

            if not rows:
                last_err = "站点结构可能已变动或该榜单暂无公开记录"
                continue

            return {
                "ok": True,
                "kind": "leaderboard",
                "boss_slug": slug,
                "boss_name": parsed_title if (boss_name == slug and parsed_title) else boss_name,
                "dungeon_name": dungeon,
                "rows": rows,
                "total_rows": len(rows),
                "cached": from_cache,
                "fetched_at": time.time(),
                "url": url,
            }

        return {
            "ok": False,
            "kind": "leaderboard",
            "boss_slug": slug,
            "boss_name": boss_name,
            "error": f"获取「{boss_name}」榜单失败: {last_err or '未知错误'}",
            "url": candidate_urls[0],
        }

    def fetch_character_build(
        self,
        char_query: str,
        *,
        boss_query: str = "",
        range_key: str = "all",
    ) -> Dict[str, Any]:
        """查询角色配装与竞速统计（`/api/characters/{characterKey}/profile`）。"""
        c_matches = match_character(char_query, catalog=self._char_catalog, limit=5)
        if c_matches:
            ch = c_matches[0][1]
            char_key = str(ch["key"])
            char_name = str(ch.get("name") or char_key)
        elif re.fullmatch(r"chr_[A-Za-z0-9_]+", str(char_query or "").strip()):
            char_key = str(char_query).strip()
            char_name = char_key
        else:
            return {
                "ok": False,
                "kind": "character_build",
                "error": f"未匹配到角色「{char_query}」，可尝试如 佩丽卡 / plk / 莱万汀 / lwt / 伊冯",
                "suggestions": [c["name"] for c in self._char_catalog[:8]],
            }

        qs_params: Dict[str, str] = {"range": str(range_key or "all")}
        boss_slug = ""
        if boss_query:
            bm = match_boss(boss_query, catalog=self._boss_catalog, limit=1)
            if bm:
                boss_slug = str(bm[0][1]["slug"])
                qs_params["boss"] = boss_slug

        url = f"{self.base_url}/api/characters/{urllib.parse.quote(char_key)}/profile?{urllib.parse.urlencode(qs_params)}"
        ok, status, _ctype, body, from_cache, err = self._cached_get(url)
        if not ok:
            return {
                "ok": False,
                "kind": "character_build",
                "character_key": char_key,
                "character_name": char_name,
                "error": f"获取「{char_name}」配装数据失败: {err}",
                "url": url,
            }

        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except Exception as exc:
            return {
                "ok": False,
                "kind": "character_build",
                "character_key": char_key,
                "character_name": char_name,
                "error": f"接口结构变动或返回非 JSON: {exc}",
                "url": url,
            }

        if not isinstance(data, dict):
            return {
                "ok": False,
                "kind": "character_build",
                "character_key": char_key,
                "character_name": char_name,
                "error": "接口返回格式异常",
                "url": url,
            }

        if isinstance(data.get("bossOptions"), list):
            self._merge_boss_options(data["bossOptions"])

        def _top_items(key: str, n: int = 5) -> List[Dict[str, Any]]:
            arr = data.get(key)
            if not isinstance(arr, list):
                return []
            out = []
            for it in arr[:n]:
                if isinstance(it, dict) and it.get("name"):
                    out.append(
                        {
                            "key": str(it.get("key") or ""),
                            "name": str(it.get("name") or ""),
                            "count": int(it.get("count") or 0),
                            "percent": round(float(it.get("percent") or 0.0), 2),
                        }
                    )
            return out

        bosses_summary: List[Dict[str, Any]] = []
        for b in (data.get("bosses") or [])[:8]:
            if not isinstance(b, dict):
                continue
            bosses_summary.append(
                {
                    "boss_slug": str(b.get("bossSlug") or ""),
                    "boss_name": str(b.get("bossName") or ""),
                    "dungeon_name": str(b.get("dungeonName") or ""),
                    "character_rank": b.get("characterRank"),
                    "ranked_character_count": b.get("rankedCharacterCount"),
                    "best_duration_ms": b.get("bestDurationMs"),
                    "best_duration_str": format_duration_ms(b.get("bestDurationMs")),
                    "sample_count": int(b.get("sampleCount") or 0),
                }
            )

        return {
            "ok": True,
            "kind": "character_build",
            "character_key": char_key,
            "character_name": char_name,
            "boss_slug": boss_slug or data.get("bossSlug") or "",
            "range": str(data.get("range") or range_key),
            "sample_count": int(data.get("sampleCount") or 0),
            "account_count": int(data.get("accountCount") or 0),
            "boss_count": int(data.get("bossCount") or 0),
            "latest_battle_at": str(data.get("latestBattleAt") or ""),
            "weapons": _top_items("weapons", 5),
            "equipment": _top_items("equipment", 6),
            "teammates": _top_items("teammates", 5),
            "potentials": _top_items("potentials", 6),
            "bosses": bosses_summary,
            "cached": from_cache,
            "fetched_at": time.time(),
            "url": url,
        }


def fetch_boss_leaderboard(
    boss_query: str,
    *,
    limit: int = 20,
    base_url: str = DEFAULT_BASE_URL,
    cache_ttl: float = DEFAULT_CACHE_TTL,
    timeout: float = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    return ZmdLogClient(base_url=base_url, timeout=timeout, cache_ttl=cache_ttl).fetch_boss_leaderboard(
        boss_query, limit=limit
    )


def fetch_character_build(
    char_query: str,
    *,
    boss_query: str = "",
    range_key: str = "all",
    base_url: str = DEFAULT_BASE_URL,
    cache_ttl: float = DEFAULT_CACHE_TTL,
    timeout: float = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    return ZmdLogClient(base_url=base_url, timeout=timeout, cache_ttl=cache_ttl).fetch_character_build(
        char_query, boss_query=boss_query, range_key=range_key
    )


def query_zmd(
    query: str,
    *,
    limit: int = 10,
    base_url: str = DEFAULT_BASE_URL,
    cache_ttl: float = DEFAULT_CACHE_TTL,
    timeout: float = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    """智能路由单句查询（支持 Boss 榜、角色配装、角色+Boss 组合），并附带 QQ 可读摘要。"""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "查询内容为空", "reply": "请告诉我想查哪个 Boss 榜或角色配装哦~"}

    client = ZmdLogClient(base_url=base_url, timeout=timeout, cache_ttl=cache_ttl)
    wants_build = any(k in q for k in ("配装", "武器", "装备", "队友", "配队", "build"))
    clean_q = re.sub(r"(配装|武器|装备|队友|配队|榜单|排行|竞速|榜|build)", " ", q, flags=re.IGNORECASE).strip()
    parts = [p for p in re.split(r"[\s,，]+", clean_q) if p]

    # Check multi-part "角色 + Boss" query
    if len(parts) >= 2:
        c0 = match_character(parts[0], limit=1)
        b1 = match_boss(" ".join(parts[1:]), limit=1)
        if c0 and b1 and c0[0] >= 70.0 and b1[0] >= 70.0:
            res = client.fetch_character_build(parts[0], boss_query=" ".join(parts[1:]))
            res["reply"] = format_zmd_reply(res)
            return res

    c_hits = match_character(clean_q or q, limit=1)
    b_hits = match_boss(clean_q or q, limit=1)
    c_score = c_hits[0][0] if c_hits else 0.0
    b_score = b_hits[0][0] if b_hits else 0.0

    if wants_build or (c_score > b_score and c_score >= 60.0):
        res = client.fetch_character_build(clean_q or q)
    elif b_score >= 55.0:
        res = client.fetch_boss_leaderboard(clean_q or q, limit=limit)
    elif c_score >= 50.0:
        res = client.fetch_character_build(clean_q or q)
    else:
        res = client.fetch_boss_leaderboard(clean_q or q, limit=limit)

    res["reply"] = format_zmd_reply(res)
    return res


# =============================================================================
# 3. INCREMENTAL RANK-BUMP DIFF ("顶屁股通告") & 15-MIN WINDOW BATCHING
# =============================================================================
def _player_identity(row: Dict[str, Any]) -> Tuple[str, str]:
    """Return (stable_key, display_name) for leaderboard row diffing."""
    acc = str(row.get("account_id") or row.get("accountId") or row.get("player_id") or "").strip()
    name = str(row.get("player") or row.get("accountDisplayName") or row.get("name") or "").strip()
    disp = name or acc or "Unknown"
    key = (acc or disp).lower()
    return key, disp


def _extract_rank(row: Dict[str, Any], default_rank: int) -> int:
    rv = row.get("rank")
    if rv is None:
        return default_rank
    m = re.search(r"\d+", str(rv))
    return int(m.group(0)) if m else default_rank


def diff_leaderboard(
    old_rows: Sequence[Dict[str, Any]],
    new_rows: Sequence[Dict[str, Any]],
    top_n: int = 10,
    *,
    board_id: str = "",
    board_name: str = "",
    timestamp: Optional[float] = None,
) -> Dict[str, Any]:
    """增量榜单差分（「顶屁股通告」）：精确计算名次变化、新进前 N、掉出前 N 与新榜一。"""
    n = max(1, int(top_n or 10))
    ts = float(timestamp if timestamp is not None else time.time())

    old_all: Dict[str, Dict[str, Any]] = {}
    old_rank_to_player: Dict[int, str] = {}
    for idx, r in enumerate(old_rows or [], start=1):
        if not isinstance(r, dict):
            continue
        key, disp = _player_identity(r)
        rk = _extract_rank(r, idx)
        if key not in old_all:
            dur_ms = _parse_duration_to_ms(r.get("duration_ms") or r.get("durationMs") or r.get("duration_str"))
            old_all[key] = {
                "player_key": key,
                "player": disp,
                "rank": rk,
                "duration_ms": dur_ms,
                "duration_str": str(r.get("duration_str") or format_duration_ms(dur_ms)),
            }
            old_rank_to_player[rk] = disp

    new_all: Dict[str, Dict[str, Any]] = {}
    new_ordered: List[Dict[str, Any]] = []
    for idx, r in enumerate(new_rows or [], start=1):
        if not isinstance(r, dict):
            continue
        key, disp = _player_identity(r)
        rk = _extract_rank(r, idx)
        if key not in new_all:
            dur_ms = _parse_duration_to_ms(r.get("duration_ms") or r.get("durationMs") or r.get("duration_str"))
            item = {
                "player_key": key,
                "player": disp,
                "rank": rk,
                "duration_ms": dur_ms,
                "duration_str": str(r.get("duration_str") or format_duration_ms(dur_ms)),
            }
            new_all[key] = item
            new_ordered.append(item)

    new_ordered.sort(key=lambda x: x["rank"])
    old_top_keys = {k for k, v in old_all.items() if v["rank"] <= n}
    new_top_list = [x for x in new_ordered if x["rank"] <= n][:n]
    new_top_keys = {x["player_key"] for x in new_top_list}

    movements: List[Dict[str, Any]] = []
    entered_top_n: List[Dict[str, Any]] = []
    bumped_out: List[Dict[str, Any]] = []

    for cur in new_top_list:
        key = cur["player_key"]
        prev = old_all.get(key)
        old_rk = prev["rank"] if prev else None
        new_rk = cur["rank"]
        is_new_entry = key not in old_top_keys

        # Identify who got overtaken ("被顶屁股") when climbing or entering
        bumped_targets: List[str] = []
        if old_rk is None or new_rk < old_rk:
            upper_bound = (old_rk - 1) if (old_rk is not None and old_rk <= n) else n
            for r_slot in range(new_rk, upper_bound + 1):
                victim = old_rank_to_player.get(r_slot)
                if victim and victim.lower() != cur["player"].lower():
                    bumped_targets.append(victim)

        if old_rk != new_rk or is_new_entry:
            delta = (old_rk - new_rk) if old_rk is not None else None
            mv = {
                "player_key": key,
                "player": cur["player"],
                "old_rank": old_rk,
                "new_rank": new_rk,
                "delta": delta,  # positive = climbed up, negative = dropped down, None = brand new
                "direction": "new" if old_rk is None else ("up" if new_rk < old_rk else "down"),
                "is_new_entry": is_new_entry,
                "bumped_players": bumped_targets[:3],
                "duration_ms": cur["duration_ms"],
                "duration_str": cur["duration_str"],
            }
            movements.append(mv)
            if is_new_entry:
                entered_top_n.append(mv)

    # Players who were in old top-N and are now outside top-N
    for key in sorted(old_top_keys - new_top_keys, key=lambda k: old_all[k]["rank"]):
        prev = old_all[key]
        now_item = new_all.get(key)
        bumped_out.append(
            {
                "player_key": key,
                "player": prev["player"],
                "old_rank": prev["rank"],
                "new_rank": now_item["rank"] if now_item else None,
            }
        )

    # New #1 champion detection
    old_champ = next((v for v in old_all.values() if v["rank"] == 1), None)
    new_champ = next((x for x in new_top_list if x["rank"] == 1), None)
    champion_changed = False
    new_champion: Optional[Dict[str, Any]] = None
    if new_champ is not None:
        if old_champ is None or old_champ["player_key"] != new_champ["player_key"]:
            champion_changed = True
            prev_self = old_all.get(new_champ["player_key"])
            new_champion = {
                "player_key": new_champ["player_key"],
                "player": new_champ["player"],
                "old_rank": prev_self["rank"] if prev_self else None,
                "new_rank": 1,
                "previous_champion": old_champ["player"] if old_champ else None,
                "duration_ms": new_champ["duration_ms"],
                "duration_str": new_champ["duration_str"],
            }

    has_changes = bool(movements or entered_top_n or bumped_out or champion_changed)
    return {
        "ok": True,
        "kind": "rank_diff",
        "board_id": board_id,
        "board_name": board_name or board_id or "榜单",
        "top_n": n,
        "timestamp": ts,
        "has_changes": has_changes,
        "champion_changed": champion_changed,
        "new_champion": new_champion,
        "movements": movements,
        "entered_top_n": entered_top_n,
        "bumped_out": bumped_out,
    }


def _merge_same_board_diffs(board_diffs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Collapse sequential diffs of the same board within one time window into net movements."""
    ordered = sorted(board_diffs, key=lambda d: float(d.get("timestamp") or 0.0))
    first = ordered[0]
    last = ordered[-1]
    top_n = int(last.get("top_n") or first.get("top_n") or 10)

    # Track earliest known old_rank and latest known new_rank per player
    first_old_rank: Dict[str, Optional[int]] = {}
    latest_mv: Dict[str, Dict[str, Any]] = {}
    ever_entered: Dict[str, bool] = {}
    ever_bumped_targets: Dict[str, List[str]] = {}
    latest_bumped_out: Dict[str, Dict[str, Any]] = {}

    for d in ordered:
        for mv in d.get("movements") or []:
            pk = str(mv.get("player_key") or mv.get("player") or "").lower()
            if not pk:
                continue
            if pk not in first_old_rank:
                first_old_rank[pk] = mv.get("old_rank")
            latest_mv[pk] = dict(mv)
            if mv.get("is_new_entry"):
                ever_entered[pk] = True
            for bp in mv.get("bumped_players") or []:
                lst = ever_bumped_targets.setdefault(pk, [])
                if bp not in lst:
                    lst.append(bp)
            # If player returned into top-N, remove from bumped_out
            latest_bumped_out.pop(pk, None)

        for bo in d.get("bumped_out") or []:
            pk = str(bo.get("player_key") or bo.get("player") or "").lower()
            if not pk:
                continue
            if pk not in first_old_rank:
                first_old_rank[pk] = bo.get("old_rank")
            latest_mv.pop(pk, None)
            latest_bumped_out[pk] = {
                "player_key": pk,
                "player": bo.get("player"),
                "old_rank": first_old_rank[pk],
                "new_rank": bo.get("new_rank"),
            }

    merged_movements: List[Dict[str, Any]] = []
    merged_entered: List[Dict[str, Any]] = []
    for pk, mv in latest_mv.items():
        orig_old = first_old_rank.get(pk)
        final_new = mv.get("new_rank")
        if orig_old == final_new:
            continue  # Net zero change within the window!
        is_new = (orig_old is None) or (orig_old > top_n)
        delta = (orig_old - final_new) if (orig_old is not None and final_new is not None) else None
        net_mv = dict(mv)
        net_mv["old_rank"] = orig_old
        net_mv["delta"] = delta
        net_mv["direction"] = "new" if orig_old is None else ("up" if (final_new or 999) < orig_old else "down")
        net_mv["is_new_entry"] = is_new
        net_mv["bumped_players"] = ever_bumped_targets.get(pk, [])[:3]
        merged_movements.append(net_mv)
        if is_new:
            merged_entered.append(net_mv)

    merged_movements.sort(key=lambda x: int(x.get("new_rank") or 999))
    merged_entered.sort(key=lambda x: int(x.get("new_rank") or 999))
    merged_bumped_out = sorted(latest_bumped_out.values(), key=lambda x: int(x.get("old_rank") or 999))

    # Determine net champion change across window
    earliest_prev_champ = None
    final_champ = None
    for d in ordered:
        if d.get("champion_changed") and isinstance(d.get("new_champion"), dict):
            if earliest_prev_champ is None:
                earliest_prev_champ = d["new_champion"].get("previous_champion")
            final_champ = dict(d["new_champion"])
    champion_changed = False
    if final_champ is not None:
        if earliest_prev_champ is None or final_champ.get("player") != earliest_prev_champ:
            champion_changed = True
            pk = str(final_champ.get("player_key") or final_champ.get("player") or "").lower()
            if pk in first_old_rank:
                final_champ["old_rank"] = first_old_rank[pk]
            final_champ["previous_champion"] = earliest_prev_champ
        else:
            final_champ = None

    return {
        "ok": True,
        "kind": "rank_diff",
        "board_id": last.get("board_id") or first.get("board_id") or "",
        "board_name": last.get("board_name") or first.get("board_name") or "榜单",
        "top_n": top_n,
        "timestamp": float(last.get("timestamp") or 0.0),
        "merged_updates": len(ordered),
        "has_changes": bool(merged_movements or merged_entered or merged_bumped_out or champion_changed),
        "champion_changed": champion_changed,
        "new_champion": final_champ,
        "movements": merged_movements,
        "entered_top_n": merged_entered,
        "bumped_out": merged_bumped_out,
    }


def batch_rank_diffs(
    diffs: Sequence[Dict[str, Any]],
    window_sec: float = 900.0,
) -> List[Dict[str, Any]]:
    """将时间间隔在 `window_sec`（默认 900 秒 = 15 分钟）内的多条榜单差分合并为单条汇总通告。"""
    valid = [d for d in (diffs or []) if isinstance(d, dict) and d.get("has_changes", True)]
    if not valid:
        return []

    win = max(1.0, float(window_sec or 900.0))
    ordered = sorted(valid, key=lambda d: float(d.get("timestamp") or 0.0))

    buckets: List[List[Dict[str, Any]]] = []
    for d in ordered:
        ts = float(d.get("timestamp") or 0.0)
        if not buckets:
            buckets.append([d])
            continue
        bucket_start = float(buckets[-1][0].get("timestamp") or 0.0)
        if (ts - bucket_start) <= win:
            buckets[-1].append(d)
        else:
            buckets.append([d])

    digests: List[Dict[str, Any]] = []
    for bucket in buckets:
        by_board: Dict[str, List[Dict[str, Any]]] = {}
        board_order: List[str] = []
        for d in bucket:
            bid = str(d.get("board_id") or d.get("board_name") or "default").strip()
            if bid not in by_board:
                by_board[bid] = []
                board_order.append(bid)
            by_board[bid].append(d)

        merged_boards: List[Dict[str, Any]] = []
        for bid in board_order:
            md = _merge_same_board_diffs(by_board[bid])
            if md.get("has_changes"):
                merged_boards.append(md)

        if not merged_boards:
            continue

        start_ts = float(bucket[0].get("timestamp") or 0.0)
        end_ts = float(bucket[-1].get("timestamp") or start_ts)
        digest: Dict[str, Any] = {
            "ok": True,
            "kind": "rank_digest",
            "window_sec": win,
            "window_start": start_ts,
            "window_end": end_ts,
            "raw_diff_count": len(bucket),
            "board_count": len(merged_boards),
            "boards": merged_boards,
        }
        digest["summary_text"] = format_zmd_reply(digest)
        digests.append(digest)

    return digests


# =============================================================================
# 4. CONCISE QQ-READY REPLY FORMATTER
# =============================================================================
def _format_single_diff_lines(diff: Dict[str, Any]) -> List[str]:
    bname = str(diff.get("board_name") or diff.get("board_id") or "榜单")
    top_n = int(diff.get("top_n") or 10)
    if not diff.get("has_changes"):
        return [f"【{bname}】前 {top_n} 暂无名次变动"]

    lines: List[str] = []
    nc = diff.get("new_champion")
    if diff.get("champion_changed") and isinstance(nc, dict):
        prev_c = nc.get("previous_champion")
        old_r = f"#{nc['old_rank']}" if nc.get("old_rank") else "榜外"
        t_str = f" ({nc['duration_str']})" if nc.get("duration_str") and nc["duration_str"] != "--" else ""
        beat = f"，顶下原榜一 {prev_c}" if prev_c else ""
        lines.append(f"👑 新榜一：{nc['player']} ({old_r}→#1{t_str}{beat})")

    climbers = [
        m for m in (diff.get("movements") or [])
        if m.get("direction") in ("up", "new")
        and not (diff.get("champion_changed") and isinstance(nc, dict) and m.get("new_rank") == 1)
    ]
    for m in climbers[:5]:
        old_s = f"#{m['old_rank']}" if m.get("old_rank") else "新进"
        t_str = f" {m['duration_str']}" if m.get("duration_str") and m["duration_str"] != "--" else ""
        bumped = m.get("bumped_players") or []
        bump_s = f"（顶掉 {', '.join(bumped[:2])}）" if bumped else ""
        lines.append(f"↑ {m['player']}：{old_s}→#{m['new_rank']}{t_str}{bump_s}")

    bumped_out = diff.get("bumped_out") or []
    if bumped_out:
        out_bits = [
            f"{b['player']}(原#{b['old_rank']}" + (f"→#{b['new_rank']})" if b.get("new_rank") else "→出榜)")
            for b in bumped_out[:4]
        ]
        lines.append(f"💨 挤出前 {top_n}：" + "、".join(out_bits))

    header = f"【顶屁股通告 · {bname}】"
    return [header] + lines


def format_zmd_reply(data: Dict[str, Any], *, max_rows: int = 5) -> str:
    """将榜单、角色配装、单榜差分或合批战报格式化为简洁的 QQ 聊天回复。"""
    if not isinstance(data, dict):
        return "没有查到有效的终末地日志数据。"
    if data.get("ok") is False:
        return str(data.get("error") or "查询 zmdlogs 失败")

    kind = str(data.get("kind") or "")

    # 1. Batched rank digest
    if kind == "rank_digest" or "boards" in data:
        boards = data.get("boards") or []
        if not boards:
            return "本时段暂无榜单名次变动。"
        header = f"📢 终末地竞速播报（{len(boards)} 个榜单变动）"
        parts = [header]
        for b in boards[:6]:
            parts.append("\n".join(_format_single_diff_lines(b)))
        return "\n\n".join(parts)

    # 2. Single rank diff
    if kind == "rank_diff" or ("movements" in data and "bumped_out" in data):
        return "\n".join(_format_single_diff_lines(data))

    # 3. Character build summary
    if kind == "character_build" or "weapons" in data:
        cname = str(data.get("character_name") or data.get("character_key") or "角色")
        samples = int(data.get("sample_count") or 0)
        lines = [f"【终末地配装 · {cname}】（样本 {samples} 条）"]
        weapons = data.get("weapons") or []
        if weapons:
            lines.append("武器：" + " / ".join(f"{w['name']}({w['percent']}%)" for w in weapons[:3]))
        equip = data.get("equipment") or []
        if equip:
            lines.append("装备：" + " / ".join(f"{e['name']}({e['percent']}%)" for e in equip[:4]))
        mates = data.get("teammates") or []
        if mates:
            lines.append("热门队友：" + " / ".join(f"{t['name']}({t['percent']}%)" for t in mates[:4]))
        bosses = data.get("bosses") or []
        if bosses:
            b0 = bosses[0]
            lines.append(
                f"代表竞速：{b0.get('boss_name')} 角色第 #{b0.get('character_rank') or '-'} · 最快 {b0.get('best_duration_str')}"
            )
        return "\n".join(lines)

    # 4. Boss leaderboard
    rows = data.get("rows") or []
    bname = str(data.get("boss_name") or data.get("boss_slug") or "Boss 榜")
    dname = str(data.get("dungeon_name") or "").strip()
    title_tag = f"{dname} / {bname}" if (dname and dname not in bname) else bname
    if not rows:
        return f"【{title_tag}】暂时没有公开竞速记录。"

    lines = [f"【终末地竞速榜 · {title_tag}】前 {min(len(rows), max_rows)} 名"]
    for r in rows[: max(1, int(max_rows or 5))]:
        dps_part = f" · DPS {r['dps']:,}" if r.get("dps") else ""
        carry_part = f" [{r['main_carry']}]" if r.get("main_carry") else ""
        lines.append(f"#{r['rank']} {r['player']} · {r['duration_str']}{dps_part}{carry_part}")
    return "\n".join(lines)


__all__ = [
    "DEFAULT_BASE_URL",
    "KNOWN_BOSSES",
    "KNOWN_CHARACTERS",
    "ZmdLogClient",
    "to_pinyin_forms",
    "fuzzy_match_entity",
    "match_boss",
    "match_character",
    "clear_zmd_cache",
    "fetch_boss_leaderboard",
    "fetch_character_build",
    "query_zmd",
    "diff_leaderboard",
    "batch_rank_diffs",
    "format_zmd_reply",
    "format_duration_ms",
]
