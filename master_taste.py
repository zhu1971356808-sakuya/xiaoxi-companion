#!/usr/bin/env python3
"""
小汐「主人喜好与避雷雷达」（Master Taste Profile）
---------------------------------------------------
持久化文件：~/.xiaoxi-memory/master_taste.json（线程安全原子写入）
功能：
1. 维护主人明确的喜好清单（likes，含权重与来源）与不感兴趣/避雷黑名单（dislikes）；
2. 为 B 站抓取层提供定向高权搜索词 + 0 Token 硬过滤黑名单；
3. 为小脑内心小剧场与自主看片提供紧凑的「老大喜好雷达」提示块；
4. 聊天正/负反馈自动进化：规则秒抓显式指令 + 命中反馈词时异步走免费小脑 ($0.00) 提炼新喜好/新雷区。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import random
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

log = logging.getLogger("xiaoxi-master-taste")
DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")
_LOCK = threading.RLock()

DEFAULT_LIKES_SEED: List[Dict[str, Any]] = [
    {"term": "大肥鱼", "aliases": ["大肥鱼", "DeepSeek娘", "深海虎鲸娘", "鲸鱼娘"], "weight": 0.96, "source": "master_seed"},
    {"term": "AI", "aliases": ["AI", "大模型", "LLM", "AI Agent", "AI工具", "Gemini", "DeepSeek", "Claude", "开源AI"], "weight": 0.95, "source": "master_seed"},
    {"term": "王者荣耀", "aliases": ["王者荣耀", "王者", "KPL"], "weight": 0.94, "source": "master_seed"},
    {"term": "宝可梦", "aliases": ["宝可梦", "口袋妖怪", "Pokemon", "精灵宝可梦", "朱紫", "ZA"], "weight": 0.94, "source": "master_seed"},
    {"term": "明日方舟", "aliases": ["明日方舟", "方舟", "鹰角"], "weight": 0.88, "source": "l0_seed"},
    {"term": "明日方舟终末地", "aliases": ["终末地", "明日方舟终末地"], "weight": 0.88, "source": "l0_seed"},
    {"term": "FGO", "aliases": ["FGO", "Fate", "型月"], "weight": 0.84, "source": "l0_seed"},
    {"term": "Galgame", "aliases": ["Galgame", "视觉小说", "美少女游戏"], "weight": 0.82, "source": "l0_seed"},
    {"term": "新番动漫", "aliases": ["新番", "番剧", "动漫", "二次元", "动画"], "weight": 0.82, "source": "l0_seed"},
]

DEFAULT_DISLIKES_SEED: List[Dict[str, Any]] = [
    {"term": "足球", "aliases": ["足球", "英超", "欧冠", "西甲", "中超", "国足", "男足", "赫尔城", "梅西", "C罗"], "source": "chat_feedback"},
    {"term": "时政引战", "aliases": ["靖国神社", "台海", "关税战", "地缘政治", "时政", "键政"], "source": "chat_feedback"},
    {"term": "职场整活", "aliases": ["上班", "职场", "打工人", "考公", "相亲", "彩礼", "婆媳"], "source": "chat_feedback"},
    {"term": "非遗手艺", "aliases": ["非遗", "传统手艺"], "source": "auto_clean"},
]

# 全局低质/引战/无关硬过滤词（即使不在 dislikes 也默认拦掉）
HARD_NOISE_PATTERNS = re.compile(
    r"(?:靖国神社|参拜|日本鬼子|台海|关税|房产|楼市|股市|A股|相亲|彩礼|婆媳|育儿|考研政治|考公|国足|男足|英超|欧冠|西甲|中超)",
    re.IGNORECASE,
)

# 触发轻量免费小脑提炼喜好的信号词（平时普通闲聊 0 触发、0 消耗）
_FEEDBACK_SIGNAL_RE = re.compile(
    r"(?:喜欢|爱看|爱玩|超爱|最近在玩|最近在看|入坑|沉迷|推点|推荐点|安利|给我找|"
    r"不感兴趣|没兴趣|不想看|别推|少看|少推|无感|我不懂|看不懂|不玩|不看|讨厌|烦死了|好无聊|真不错|挺好玩|发来看看|链接发我)",
    re.IGNORECASE,
)

_EXPLICIT_LIKE_RE = re.compile(
    r"(?:记住|记着)?(?:我|老大)?(?:挺|很|比较|最近)?(?:喜欢|爱看|爱玩|在玩|在看|入坑了?)\s*([^\n，。！？,!?]{2,16})"
)
_EXPLICIT_DISLIKE_RE = re.compile(
    r"(?:我不懂|我不看|我不玩|别推|少推|少看|不想看|不喜欢|对)\s*([^\n，。！？,!?]{2,14})(?:不感兴趣|没兴趣|无感)?"
)


def _taste_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    p = Path(memory_home or DEFAULT_MEMORY_HOME) / "master_taste.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _default_doc() -> Dict[str, Any]:
    now = _now_str()
    return {
        "version": 1,
        "updated_at": now,
        "likes": [
            {
                "term": x["term"],
                "aliases": list(x.get("aliases") or [x["term"]]),
                "weight": float(x.get("weight", 0.85)),
                "source": str(x.get("source", "seed")),
                "hits": 0,
                "updated_at": now,
            }
            for x in DEFAULT_LIKES_SEED
        ],
        "dislikes": [
            {
                "term": x["term"],
                "aliases": list(x.get("aliases") or [x["term"]]),
                "source": str(x.get("source", "seed")),
                "updated_at": now,
            }
            for x in DEFAULT_DISLIKES_SEED
        ],
        "recent_recs": [],
    }


def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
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


def _load_taste_locked(memory_home: str = DEFAULT_MEMORY_HOME, *, allow_fallback: bool = True) -> Dict[str, Any]:
    p = _taste_path(memory_home)
    if not p.exists():
        doc = _default_doc()
        _atomic_write(p, doc)
        return doc
    try:
        fsize = p.stat().st_size
    except OSError:
        fsize = -1
    if fsize == 0:
        doc = _default_doc()
        _atomic_write(p, doc)
        return doc
    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            doc = json.loads(p.read_text(encoding="utf-8-sig"))
            if not isinstance(doc, dict):
                raise ValueError("not dict")
            doc.setdefault("likes", [])
            doc.setdefault("dislikes", [])
            doc.setdefault("recent_recs", [])
            return doc
        except Exception as exc:
            last_err = exc
            time.sleep(0.03 * (attempt + 1))
    log.warning("读取已有非空 master_taste.json 失败（拒绝覆盖原文件）: %s", last_err)
    if allow_fallback:
        return _default_doc()
    raise RuntimeError(f"无法读取已有非空 master_taste.json（已拒绝覆盖）: {p}: {last_err}")


def load_taste(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    with _LOCK:
        return _load_taste_locked(memory_home, allow_fallback=True)


def save_taste(memory_home: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    p = _taste_path(memory_home)
    with _LOCK:
        doc["updated_at"] = _now_str()
        _atomic_write(p, doc)
        return doc


def _prune_term_and_aliases(items: List[Dict[str, Any]], targets_lower: set[str]) -> Tuple[List[Dict[str, Any]], bool]:
    """从条目列表移除 term 命中的项，并同步剔除其余条目中命中的别名（别名清空则一并移除）。"""
    kept: List[Dict[str, Any]] = []
    changed = False
    for it in items or []:
        if not isinstance(it, dict):
            continue
        t_low = str(it.get("term") or "").strip().lower()
        if t_low in targets_lower:
            changed = True
            continue
        orig_aliases = list(it.get("aliases") or [])
        if orig_aliases:
            new_aliases = [a for a in orig_aliases if str(a or "").strip().lower() not in targets_lower]
            if len(new_aliases) != len(orig_aliases):
                changed = True
                if not new_aliases:
                    continue
                it = dict(it)
                it["aliases"] = new_aliases
        kept.append(it)
    return kept, changed


def _clean_term(raw: str) -> str:
    s = re.sub(r"[\s\[\]【】「」『』\"'`，。！？,.!?]+", "", str(raw or "")).strip()
    s = re.sub(r"^(?:相关的?|类的?|视频|内容|东西|游戏|番剧)+", "", s)
    s = re.sub(r"(?:相关的?|类的?|之类的?|啥的|啊|呀|吧|呢|了)$", "", s)
    return s.strip()[:16]


def upsert_like(
    memory_home: str,
    term: str,
    *,
    weight: float = 0.85,
    source: str = "chat",
    aliases: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    t = _clean_term(term)
    if len(t) < 2:
        return None
    with _LOCK:
        doc = _load_taste_locked(memory_home, allow_fallback=False)
        now = _now_str()
        low = t.lower()
        prune_set = {low} | {str(a).strip().lower() for a in (aliases or []) if str(a).strip()}
        # 从避雷表移除冲突项与冲突别名
        doc["dislikes"], _ = _prune_term_and_aliases(doc.get("dislikes") or [], prune_set)
        found = None
        for item in doc.get("likes") or []:
            al = [str(a).lower() for a in (item.get("aliases") or [item.get("term")])]
            if str(item.get("term") or "").lower() == low or low in al:
                found = item
                break
        if found is not None:
            found["weight"] = round(min(1.0, max(float(found.get("weight") or 0.7), float(weight)) + 0.04), 2)
            found["hits"] = int(found.get("hits") or 0) + 1
            found["updated_at"] = now
            cur_al = found.setdefault("aliases", [found["term"]])
            for cand in [t] + [str(a).strip() for a in (aliases or []) if str(a).strip()]:
                if cand not in cur_al and len(cur_al) < 10:
                    cur_al.append(cand)
        else:
            al_list = list(dict.fromkeys([t] + [str(a).strip() for a in (aliases or []) if str(a).strip()]))
            found = {
                "term": t,
                "aliases": al_list[:10],
                "weight": round(min(1.0, max(0.3, float(weight))), 2),
                "source": source,
                "hits": 1,
                "updated_at": now,
            }
            doc.setdefault("likes", []).append(found)
        doc["likes"] = sorted(doc["likes"], key=lambda x: float(x.get("weight") or 0.5), reverse=True)[:28]
        save_taste(memory_home, doc)
        return found


def upsert_dislike(
    memory_home: str,
    term: str,
    *,
    source: str = "chat",
    aliases: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    t = _clean_term(term)
    if len(t) < 2:
        return None
    with _LOCK:
        doc = _load_taste_locked(memory_home, allow_fallback=False)
        now = _now_str()
        low = t.lower()
        prune_set = {low} | {str(a).strip().lower() for a in (aliases or []) if str(a).strip()}
        doc["likes"], _ = _prune_term_and_aliases(doc.get("likes") or [], prune_set)
        found = None
        for item in doc.get("dislikes") or []:
            al = [str(a).lower() for a in (item.get("aliases") or [item.get("term")])]
            if str(item.get("term") or "").lower() == low or low in al:
                found = item
                break
        if found is not None:
            found["updated_at"] = now
            cur_al = found.setdefault("aliases", [found["term"]])
            for cand in [t] + [str(a).strip() for a in (aliases or []) if str(a).strip()]:
                if cand not in cur_al and len(cur_al) < 10:
                    cur_al.append(cand)
        else:
            al_list = list(dict.fromkeys([t] + [str(a).strip() for a in (aliases or []) if str(a).strip()]))
            found = {
                "term": t,
                "aliases": al_list[:10],
                "source": source,
                "updated_at": now,
            }
            doc.setdefault("dislikes", []).append(found)
        doc["dislikes"] = doc["dislikes"][-30:]
        save_taste(memory_home, doc)
        return found


def remove_taste(memory_home: str, term: str) -> bool:
    t = _clean_term(term)
    if not t:
        return False
    low = t.lower()
    with _LOCK:
        doc = _load_taste_locked(memory_home, allow_fallback=False)
        doc["likes"], ch_l = _prune_term_and_aliases(doc.get("likes") or [], {low})
        doc["dislikes"], ch_d = _prune_term_and_aliases(doc.get("dislikes") or [], {low})
        if ch_l or ch_d:
            save_taste(memory_home, doc)
            return True
        return False


def get_like_terms(memory_home: str = DEFAULT_MEMORY_HOME) -> List[Tuple[str, float]]:
    doc = load_taste(memory_home)
    out: List[Tuple[str, float]] = []
    for x in doc.get("likes") or []:
        t = str(x.get("term") or "").strip()
        if t:
            out.append((t, max(0.1, float(x.get("weight") or 0.7))))
    return out


def get_dislike_keywords(memory_home: str = DEFAULT_MEMORY_HOME) -> List[str]:
    doc = load_taste(memory_home)
    kws: List[str] = []
    for x in doc.get("dislikes") or []:
        for a in (x.get("aliases") or [x.get("term")]):
            s = str(a or "").strip()
            if len(s) >= 2:
                kws.append(s)
    return list(dict.fromkeys(kws))


def matches_dislike(text: str, memory_home: str = DEFAULT_MEMORY_HOME, extra_dislikes: Optional[Sequence[str]] = None) -> Optional[str]:
    s = str(text or "")
    if not s:
        return None
    m = HARD_NOISE_PATTERNS.search(s)
    if m:
        return m.group(0)
    low = s.lower()
    kws = get_dislike_keywords(memory_home)
    if extra_dislikes:
        kws = list(dict.fromkeys(kws + [str(x) for x in extra_dislikes if str(x or "").strip()]))
    for k in kws:
        kl = str(k or "").strip().lower()
        if len(kl) >= 2 and kl in low:
            return k
    return None


def matches_likes(text: str, memory_home: str = DEFAULT_MEMORY_HOME) -> List[str]:
    low = str(text or "").lower()
    if not low:
        return []
    doc = load_taste(memory_home)
    hits: List[str] = []
    for item in doc.get("likes") or []:
        term = str(item.get("term") or "").strip()
        aliases = [str(a).strip() for a in (item.get("aliases") or [term]) if str(a).strip()]
        if any(a.lower() in low for a in aliases):
            hits.append(term)
    return hits


def pick_weighted_master_keywords(memory_home: str = DEFAULT_MEMORY_HOME, count: int = 2) -> List[str]:
    pairs = get_like_terms(memory_home)
    if not pairs:
        return ["大肥鱼", "AI"][:count]
    chosen: List[str] = []
    pool = list(pairs)
    for _ in range(min(count, len(pool))):
        weights = [w for _, w in pool]
        pick = random.choices(pool, weights=weights, k=1)[0]
        chosen.append(pick[0])
        pool = [p for p in pool if p[0] != pick[0]]
    return chosen


def record_recommendation(
    memory_home: str,
    *,
    key: str,
    title: str = "",
    kind: str = "bili",
    url: str = "",
    matched_likes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """记录一次已主动推荐给老大的内容，用于去重与反馈归因。"""
    k = str(key or "").strip()
    t = str(title or "").strip()[:80]
    if not k and not t:
        return {}
    with _LOCK:
        doc = _load_taste_locked(memory_home, allow_fallback=False)
        recs = list(doc.get("recent_recs") or [])
        entry = {
            "key": k,
            "title": t,
            "kind": str(kind or "bili"),
            "url": str(url or "").strip()[:160],
            "matched_likes": [str(x) for x in (matched_likes or []) if str(x).strip()][:5],
            "time": _now_str(),
            "ts": int(time.time()),
        }
        recs = [r for r in recs if not (k and str(r.get("key") or "") == k)]
        recs.append(entry)
        doc["recent_recs"] = recs[-60:]
        save_taste(memory_home, doc)
        return entry


def was_recently_recommended(
    memory_home: str,
    key: str = "",
    title: str = "",
    within_days: int = 14,
) -> bool:
    doc = load_taste(memory_home)
    now_ts = time.time()
    cutoff = now_ts - max(1, int(within_days)) * 86400
    k_low = str(key or "").strip().lower()
    t_norm = re.sub(r"[\s\[\]【】「」《》()（）,.，。！？!?]+", "", str(title or "")).lower()
    for r in doc.get("recent_recs") or []:
        if not isinstance(r, dict):
            continue
        if float(r.get("ts") or 0) < cutoff:
            continue
        rk = str(r.get("key") or "").strip().lower()
        if k_low and rk and rk == k_low:
            return True
        rt = re.sub(r"[\s\[\]【】「」《》()（）,.，。！？!?]+", "", str(r.get("title") or "")).lower()
        if len(t_norm) >= 8 and len(rt) >= 8 and (t_norm in rt or rt in t_norm):
            return True
    return False


def format_taste_prompt_block(memory_home: str = DEFAULT_MEMORY_HOME) -> str:
    doc = load_taste(memory_home)
    likes = [str(x.get("term") or "") for x in (doc.get("likes") or []) if x.get("term")][:16]
    dislikes = [str(x.get("term") or "") for x in (doc.get("dislikes") or []) if x.get("term")][:16]
    recent_titles = [
        str(r.get("title") or r.get("key") or "")[:36]
        for r in (doc.get("recent_recs") or [])[-5:]
        if isinstance(r, dict) and (r.get("title") or r.get("key"))
    ]
    lines = ["【老大喜好参考（随缘刷到刚好对胃口的才推，不必刻意讨好）】"]
    lines.append(f"- 老大平时喜欢：{'、'.join(likes) if likes else '（待积累）'}")
    if dislikes:
        lines.append(f"- 老大无感/避雷（严禁主动推荐）：{'、'.join(dislikes)}")
    if recent_titles:
        lines.append(f"- 最近已推过（勿重复安利）：{'｜'.join(recent_titles)}")
    lines.append("- 平时按你自己的兴趣随缘逛就行；只有刚好刷到命中老大喜好、又新鲜好玩或有干货的内容再顺手安利，并带上清晰标题与链接；不合老大口味的自己看一乐，绝不硬推。")
    return "\n".join(lines)


def format_taste_qq_summary(memory_home: str = DEFAULT_MEMORY_HOME) -> str:
    doc = load_taste(memory_home)
    likes = [f"{x['term']}({int(round(float(x.get('weight', 0.8)) * 100))}%)" for x in (doc.get("likes") or []) if x.get("term")]
    dislikes = [str(x.get("term") or "") for x in (doc.get("dislikes") or []) if x.get("term")]
    return (
        "🎯 小汐记住的老大喜好雷达：\n"
        f"• 喜欢：{'、'.join(likes) if likes else '暂无'}\n"
        f"• 避雷/不推：{'、'.join(dislikes) if dislikes else '暂无'}\n"
        "💡 平时聊天直接说喜欢/不想看什么我会自动记，也可以发 `/taste +关键词`、`/taste -关键词`、`/taste del 关键词` 手动改。"
    )


async def learn_taste_from_turn_async(
    user_text: str,
    prev_bot_reply: str,
    memory_home: str,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """从主人私聊自动捕捉正/负喜好反馈（无信号 0 Token 跳过；有信号走免费小脑 $0 精准提取）。"""
    u = str(user_text or "").strip()
    if len(u) < 2 or len(u) > 300 or not _FEEDBACK_SIGNAL_RE.search(u):
        return {"updated": False, "likes": [], "dislikes": []}

    # 机械性喜好关键词提取：统一走 gate_router（纯 agy 模式直连常驻 acp:gate 小模型，绝不直调外部 API）
    from agy_acp_client import resolve_agy_model
    from gate_router import run_fast_gate

    cur_doc = load_taste(memory_home)
    cur_likes = [x.get("term") for x in (cur_doc.get("likes") or [])[:12]]
    cur_dislikes = [x.get("term") for x in (cur_doc.get("dislikes") or [])[:12]]

    prompt = (
        "你是喜好提取器。根据【小汐上一句】和【老大刚说的话】，判断老大是否明确表达了对某类内容/游戏/话题的「喜欢」或「不感兴趣/避雷」。\n"
        f"当前已知喜欢：{cur_likes}\n"
        f"当前已知避雷：{cur_dislikes}\n\n"
        f"【小汐上一句】{str(prev_bot_reply or '(无)')[:240]}\n"
        f"【老大刚说的话】{u}\n\n"
        "规则：\n"
        "1. 只提取明确的长期品类/游戏/作品/领域短词（2~8字，如「宝可梦」「王者荣耀」「明日方舟」「足球」「恐怖片」），严禁塞入整句话或无意义词（如「这个」「那个」「东西」）。\n"
        "2. 如果老大针对小汐上一句推的话题说「不感兴趣」「我不懂」「少看这些」，请从【小汐上一句】提取对应的话题品类放进 `dislikes`。\n"
        "3. 如果没有明确喜好变化，两个数组都返回空 `[]`。\n"
        '严格只输出一行 JSON：{"likes":[],"dislikes":[]}'
    )
    try:
        res = await run_fast_gate(
            prompt=prompt,
            cfg=cfg,
            agy_model=resolve_agy_model(cfg, tier="small"),
            timeout_sec=22.0,
            expect_json=True,
            source="gate_subconscious",
        )
        raw = str(res.get("text") or "").strip()
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return {"updated": False, "likes": [], "dislikes": []}
        obj = json.loads(m.group(0))
        added_l: List[str] = []
        added_d: List[str] = []
        for term in (obj.get("likes") or [])[:3]:
            it = upsert_like(memory_home, str(term), weight=0.86, source="chat_auto")
            if it:
                added_l.append(it["term"])
        for term in (obj.get("dislikes") or [])[:3]:
            it = upsert_dislike(memory_home, str(term), source="chat_auto")
            if it:
                added_d.append(it["term"])
        return {"updated": bool(added_l or added_d), "likes": added_l, "dislikes": added_d}
    except Exception:
        return {"updated": False, "likes": [], "dislikes": []}
