"""小汐连续内部状态机、兴趣与敷衍档位门控、以及无诱导两级自主门卫。

设计要点：
1. 连续内部状态（精力 / 社交电量 / 心情 / 无聊度 / 连续敷衍计数）持久化于 life_state.json，重启不丢失。
2. 允许小汐自主微调的安全生活参数（self_prefs.json）均带硬上下限与一键回滚快照。
3. 兴趣与档位门控：
   - 正事/任务/报错/操作请求硬直通 task 档，100% 认真靠谱；
   - 日常闲聊结合消息信息量、兴趣匹配（支持可选本机 bge-m3 向量 + 关键词 + 模糊边界轻量 gate_model）、
     精力与偏好动态输出 perfunctory（极简敷衍）/ casual / engaged / silent（仅群聊）四档，
     并附带连续敷衍后的“反差破防”回拉机制；
   - 每轮只注入临时单轮指令，绝不污染 dsh-soul 长期记忆。
4. 两级自主门卫：
   - 第 1 级：高频纯 Python 规则心跳（0 API 消耗），更新生理节律、退避与待处理念头；
   - 第 2 级：仅在满足客观唤醒条件时走轻量 gate_model 判断是否敲门，且只传客观状态快照，不替主模型编造“假念头”。
"""
from __future__ import annotations

import asyncio
import copy
import datetime
import difflib
import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.request
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from gate_router import run_fast_gate
from emotion_engine import EmotionEngine, _decayed_doubt_score, DOUBT_PROMPT_THRESHOLD, PROMISE_EXPIRE_DAYS
from state_store import StateStore
from stimulus_engine import (
    fetch_bilibili_delta,
    fetch_github_delta,
    fetch_nanjing_weather,
    sample_soul_memory,
)
from master_taste import format_taste_prompt_block

BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))
_QUIET_DIGEST_LOCK = threading.RLock()
_DEFAULT_QUIET_START_HOUR = 0
_DEFAULT_QUIET_END_HOUR = 8
_DIGEST_CATEGORY_LABELS: Dict[str, str] = {
    "bili": "B站新动态",
    "bilibili": "B站新动态",
    "github": "GitHub发现",
    "weather": "本地天气提醒",
    "reminder": "贴心备忘",
    "plan": "微计划提醒",
    "system": "系统小事",
    "pet": "桌宠/小屋动态",
    "qzone": "QQ空间互动",
    "qq_group": "群聊吃瓜",
    "general": "夜间小事",
}


PREFS_SCHEMA: Dict[str, Dict[str, Any]] = {
    "proactive_check_sec": {
        "type": "int",
        "min": 60,
        "max": 1800,
        "default": 120,
        "desc": "底层规则小脑巡检间隔（秒）。纯程序规则判定，0 Token 消耗。",
    },
    "proactive_cooldown_min": {
        "type": "int",
        "min": 2,
        "max": 120,
        "default": 2,
        "desc": "主动私聊防连发微防抖间隔（分钟，默认 2 分钟）。不再靠长时间冷却卡发言，而是看分享冲动是否达到阈值。",
    },
    "share_threshold": {
        "type": "float",
        "min": 0.30,
        "max": 0.95,
        "default": 0.60,
        "desc": "主动分享基础阈值（默认 0.60）。无聊、心情好、兴致高或有新发现/天气提醒时只会在此基础上进一步降低，不会升高。",
    },
    "bili_fetch_min": {
        "type": "int",
        "min": 5,
        "max": 120,
        "default": 18,
        "desc": "B站随缘刷视频间隔（分钟，默认 18 分钟逛一次，适度节制不刷屏）。",
    },
    "bili_watch_min": {
        "type": "int",
        "min": 15,
        "max": 180,
        "default": 50,
        "desc": "自主点开 B 站短片真看画面与声音的最小间隔（分钟，默认 50 分钟）。",
    },
    "quiet_start_hour": {
        "type": "int",
        "min": 0,
        "max": 23,
        "default": 1,
        "desc": "夜间安静休眠时段开始小时（24小时制，如 1 表示凌晨 01:00 后默认不主动敲人）。",
    },
    "quiet_end_hour": {
        "type": "int",
        "min": 4,
        "max": 11,
        "default": 8,
        "desc": "夜间安静休眠时段结束小时（24小时制，如 8 表示早上 08:00 恢复活跃）。",
    },
    "chat_eagerness": {
        "type": "float",
        "min": 0.2,
        "max": 1.0,
        "default": 0.62,
        "desc": "整体聊天积极度（0.2~1.0）。越低越容易省话，越高越容易展开多聊。",
    },
    "perfunctory_bias": {
        "type": "float",
        "min": 0.1,
        "max": 0.9,
        "default": 0.45,
        "desc": "遇到水话或提不起劲时的极简/敷衍倾向（0.1~0.9）。越高越像真人随口应个单字或发个表情包。",
    },
    "group_interrupt_bias": {
        "type": "float",
        "min": 0.1,
        "max": 0.9,
        "default": 0.42,
        "desc": "群聊未被直接 @ 时的插嘴活跃度（0.1~0.9）。偏低则多潜水，偏高则爱跟着凑热闹。",
    },
}

CORE_INTEREST_ANCHORS: List[str] = [
    "白饭",
    "虎鲸",
    "大肥鱼",
    "桌宠",
    "写代码",
    "python",
    "deepseek",
    "模型",
    "记忆",
    "画画",
    "音乐",
    "二次元",
    "动画",
    "游戏",
    "b站",
    "表情包",
    "哈基米",
    "缇娅",
    "摸鱼",
    "上海",
]

DEFAULT_INTEREST_ANCHORS: List[str] = list(CORE_INTEREST_ANCHORS)
MAX_DYNAMIC_INTERESTS = 10
MAX_INTEREST_CANDIDATES = 12

_INTEREST_REJECT_RE = re.compile(
    r"(?:联动|挑战|自制|复刻|教程|指南|合集|实拍|测评|开箱|翻车|避坑|机制|集成|建模|动向|叙事|钥匙扣|EP\b|belike)",
    re.IGNORECASE,
)

_TASK_PATTERNS = re.compile(
    r"(?:"
    r"帮我|请你|能不能|麻烦|查一下|搜一下|看看|改一下|修一下|写个|运行|执行|重启|排查|报错|异常|bug|"
    r"文件|脚本|配置|源码|代码|端口|进程|数据库|sqlite|github|http://|https://|[A-Za-z]:\\|"
    r"为什么|怎么弄|怎么做|如何|多少|什么时候|总结|翻译|对比|分析|解释"
    r")",
    re.IGNORECASE,
)

_WATER_TOKENS = {
    "哦",
    "哦哦",
    "嗯",
    "嗯嗯",
    "好",
    "好的",
    "好吧",
    "行",
    "行吧",
    "笑死",
    "哈哈",
    "哈哈哈",
    "哈哈哈哈",
    "6",
    "666",
    "牛",
    "草",
    "?",
    "？",
    "。",
    "...",
    "……",
    "在吗",
    "干嘛呢",
    "在干嘛",
    "在干啥",
    "摸鱼呢",
    "早",
    "早安",
    "晚安",
    "睡了",
    "去洗澡了",
    "吃了吗",
    "nb",
    "ok",
    "k",
}

_PUSHBACK_RE = re.compile(
    r"(?:怎么了|理理我|不理|敷衍|好敷衍|不高兴|生气|别这样|冷淡|高冷|哑巴|咋不说话|多说两句|这么短|木头)"
)

_MASTER_BOOST_RE = re.compile(
    r"(?:白饭|干饭|投喂|零食|奶茶|好吃的|加餐|摸摸|顺毛|辛苦|真棒|好乖|可爱|贴贴|抱抱|夸夸|奖励|给你吃|吃点好)"
)

_BGE_EMBED_CACHE: "OrderedDict[str, List[float]]" = OrderedDict()
_BGE_EMBED_CACHE_LOCK = threading.Lock()
_OLLAMA_DEAD_UNTIL: float = 0.0
_PET_TAG_RE = re.compile(r"`?[\[\【]\s*PET\s*[:：\s]\s*([^\]\】`\n]+)[\]\】]`?", re.IGNORECASE)
_PET_LINE_RE = re.compile(r"(?im)^\s*`?PET\s*[:：]\s*([A-Za-z0-9_=,\-\s]{1,64})`?\s*$")
_ROOM_TAG_RE = re.compile(r"`?[\[\【]\s*ROOM\s*[:：\s]\s*([^\]\】`\n]+)[\]\】]`?", re.IGNORECASE)
_ROOM_LINE_RE = re.compile(r"(?im)^\s*`?ROOM\s*[:：]\s*([A-Za-z0-9_=,\-\s]{1,48})`?\s*$")
PET_SERVER_BASE = "http://127.0.0.1:17895"

# 代办 / 念头 / 待琢磨 智能去重与合并工具（仅用于相似度比较，不修改原文）
_REPO_ID_RE = re.compile(r"(?<![:/\w])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?![/\w])")
_BVID_ID_RE = re.compile(r"\bBV[0-9A-Za-z]{10}\b", re.IGNORECASE)
_TODO_BOILERPLATE_PHRASES: Tuple[str, ...] = (
    "由到期念头转为长期代办",
    "由到期念头转入",
    "由反复顺延的",
    "合并转入",
    "长期的正经小目标",
    "正经小目标",
    "存进代办",
    "长期灵感",
    "相关资料搜集整理",
    "资料搜集整理",
    "搜集整理",
    "相关资料",
    "给老大写一个",
    "给老大做一个",
    "帮老大查看",
    "给老大买一杯",
    "给老大修一下",
    "帮老大",
    "给老大",
    "跟老大",
    "帮主人",
    "给主人",
    "跟主人",
    "尝试用",
    "研究一下",
    "看一眼",
    "翻出来",
    "折腾一下",
    "学做一道",
    "修一下",
    "买一杯",
    "极低占用的",
    "极低占用",
    "写一个",
    "做一个",
    "写个",
    "做个",
    "学做",
    "b站视频",
    "查看",
    "看看",
    "研究",
    "尝试",
    "折腾",
    "探索",
    "整理",
    "搜集",
    "留存",
    "装载",
    "周末",
    "以后",
    "长期",
    "继续",
    "记得",
    "准备",
    "想要",
    "打算",
    "计划",
    "琢磨",
    "极简",
    "github",
    "demo",
    "todo",
    "视频",
    "项目",
    "相关",
    "一下",
    "一个",
    "一些",
    "这个",
    "那个",
    "自己",
    "传统",
    "方案",
    "思路",
)
_TODO_BOILERPLATE_RE = re.compile(
    "|".join(re.escape(p) for p in sorted(_TODO_BOILERPLATE_PHRASES, key=len, reverse=True)),
    re.IGNORECASE,
)
_CJK_FILLER_CHARS = set("的与和及跟把用给在里中上下了着过是有做写看小大之其个来去到为想再还也都要会能")
_GENERIC_ENG_TOKENS = {
    "github", "demo", "todo", "http", "https", "www", "com", "org", "net", "bot", "app", "api",
    "python", "javascript", "typescript", "golang", "rust", "linux", "windows", "macos",
    "docker", "react", "vue", "html", "css", "json", "sqlite", "bilibili", "deepseek",
    "ollama", "gemini", "claude", "openai", "mcp", "cli", "gui", "ui", "ux",
}
_GENERIC_TODO_NOTES = {
    "",
    "由到期念头转为长期代办",
    "由到期念头转入",
    "自动转入永久代办",
    "已转入永久代办清单",
}


def _extract_explicit_ids(text: str) -> Tuple[set, set]:
    """提取显式唯一实体（GitHub owner/repo 与 B站 BV号），防止不同项目误合并、同项目漏合并。"""
    s = str(text or "")
    repos = set()
    for m in _REPO_ID_RE.findall(s):
        low = m.lower().strip(".")
        if re.match(r"^\d+/\d+$", low):
            continue
        if low.startswith(("http/", "https/", "api/", "v1/", "v2/")):
            continue
        repos.add(low)
    bvids = {m.lower() for m in _BVID_ID_RE.findall(s)}
    return repos, bvids


def _extract_topic_skeleton(text: str) -> Tuple[str, set]:
    """抽取待办/念头的核心主题骨架（去套话后的连续汉字串 + 有辨识度的英文项目词）。"""
    raw = str(text or "").lower()
    raw = re.sub(r"https?://\S+", " ", raw)
    stripped = _TODO_BOILERPLATE_RE.sub(" ", raw)
    cjk = "".join(ch for ch in stripped if "\u4e00" <= ch <= "\u9fff" and ch not in _CJK_FILLER_CHARS)
    eng = {
        tok
        for tok in re.findall(r"[a-z][a-z0-9_-]{2,}", stripped)
        if tok not in _GENERIC_ENG_TOKENS
    }
    return cjk, eng


def _char_bigrams(s: str) -> set:
    if not s:
        return set()
    if len(s) == 1:
        return {s}
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _topic_similarity(text_a: str, text_b: str, extra_a: str = "", extra_b: str = "") -> Tuple[float, str]:
    """计算两条中文/中英混合待办或念头的主题相似度（0.0~1.0）。"""
    na = re.sub(r"[\s\W_]+", "", str(text_a or "").lower())
    nb = re.sub(r"[\s\W_]+", "", str(text_b or "").lower())
    if not na or not nb:
        return 0.0, "empty"
    if na == nb:
        return 1.0, "exact"

    repos_a, bv_a = _extract_explicit_ids(f"{text_a} {extra_a}")
    repos_b, bv_b = _extract_explicit_ids(f"{text_b} {extra_b}")
    if repos_a and repos_b:
        return (0.98, "same_repo") if (repos_a & repos_b) else (0.0, "diff_repo")
    if bv_a and bv_b:
        return (0.98, "same_bvid") if (bv_a & bv_b) else (0.0, "diff_bvid")

    cjk_a, eng_a = _extract_topic_skeleton(text_a)
    cjk_b, eng_b = _extract_topic_skeleton(text_b)

    score = 0.0
    reason = "none"

    min_cjk = min(len(cjk_a), len(cjk_b))
    if min_cjk >= 4 and (cjk_a in cjk_b or cjk_b in cjk_a):
        return 0.92, "core_contain"

    bg_a = _char_bigrams(cjk_a)
    bg_b = _char_bigrams(cjk_b)
    bg_inter = len(bg_a & bg_b)
    min_bg = min(len(bg_a), len(bg_b))
    bg_overlap = (bg_inter / min_bg) if min_bg > 0 else 0.0
    bg_jaccard = (bg_inter / len(bg_a | bg_b)) if (bg_a or bg_b) else 0.0

    set_a, set_b = set(cjk_a), set(cjk_b)
    min_set = min(len(set_a), len(set_b))
    char_overlap = (len(set_a & set_b) / min_set) if min_set > 0 else 0.0

    lcs_len = (
        difflib.SequenceMatcher(None, cjk_a, cjk_b).find_longest_match(0, len(cjk_a), 0, len(cjk_b)).size
        if (cjk_a and cjk_b)
        else 0
    )

    if lcs_len >= 5:
        lcs_ratio = lcs_len / max(1, min_cjk)
        cand = 0.72 + 0.23 * lcs_ratio
        if cand > score:
            score, reason = cand, f"lcs{lcs_len}"
    elif lcs_len == 4 and (bg_overlap >= 0.35 or char_overlap >= 0.55):
        if 0.68 > score:
            score, reason = 0.68, "lcs4"

    shared_eng = eng_a & eng_b
    if shared_eng:
        if any(len(t) >= 5 for t in shared_eng) and (bg_overlap >= 0.25 or char_overlap >= 0.38 or min_cjk <= 2):
            if 0.82 > score:
                score, reason = 0.82, "eng+cjk"
        elif len(shared_eng) >= 2:
            if 0.78 > score:
                score, reason = 0.78, "multi_eng"
        elif not cjk_a and not cjk_b and len(shared_eng) / max(1, min(len(eng_a), len(eng_b))) >= 0.6:
            if 0.80 > score:
                score, reason = 0.80, "eng_only"

    if min_bg >= 3 and (bg_overlap >= 0.50 or bg_jaccard >= 0.36):
        cand = 0.55 + 0.40 * bg_overlap
        if cand > score:
            score, reason = cand, "bigram"

    if min_set >= 5 and char_overlap >= 0.70 and bg_inter >= 2:
        cand = 0.64 + 0.20 * char_overlap
        if cand > score:
            score, reason = cand, "char_set"

    # 灰区返回连续基线分，便于可选 bge-m3 语义校验决定是否触发
    if score == 0.0:
        score = round(max(bg_overlap * 0.5, char_overlap * 0.4), 3)
    return round(min(1.0, score), 3), reason


def _new_info_ratio(candidate: str, existing_blob: str) -> float:
    """估算新文本相对已有标题+备注带来的新增核心字符比例（0.0~1.0）。"""
    c_cjk, c_eng = _extract_topic_skeleton(candidate)
    e_cjk, e_eng = _extract_topic_skeleton(existing_blob)
    c_units = set(c_cjk) | c_eng
    if not c_units:
        return 0.0
    e_units = set(e_cjk) | e_eng
    return len(c_units - e_units) / len(c_units)


def _merge_todo_note(target: Dict[str, Any], incoming_text: str, incoming_note: str, ts: float) -> bool:
    """把重复/相近待办中的新增子思路无损合并进已有待办的 note 中。"""
    cur_text = str(target.get("text") or "").strip()
    cur_note = str(target.get("note") or "").strip()
    inc_text = re.sub(r"\s+", " ", str(incoming_text or "")).strip()[:180]
    inc_note = re.sub(r"\s+", " ", str(incoming_note or "")).strip()[:180]

    existing_blob = f"{cur_text} {cur_note}"
    parts: List[str] = []
    if cur_note and cur_note not in _GENERIC_TODO_NOTES:
        parts.append(cur_note)

    added_something = False
    if inc_text and inc_text not in existing_blob and _new_info_ratio(inc_text, existing_blob) >= 0.25:
        parts.append(f"含：{inc_text}")
        existing_blob += f" {inc_text}"
        added_something = True

    if (
        inc_note
        and inc_note not in _GENERIC_TODO_NOTES
        and inc_note not in existing_blob
        and _new_info_ratio(inc_note, existing_blob) >= 0.35
    ):
        parts.append(inc_note)
        added_something = True

    if parts:
        target["note"] = "｜".join(parts)[:260]
    elif cur_note:
        target["note"] = cur_note[:260]
    target["updated_at"] = int(ts)
    target["merged_count"] = int(target.get("merged_count") or 0) + 1
    return added_something


def read_pet_sense(memory_home: str) -> Dict[str, Any]:
    """零延迟读取桌面大肥鱼实时体感快照（由 xiaoxi-desk-pet/server.mjs 节流镜像）。"""
    path = os.path.join(memory_home, "pet_sense.json")
    data = _read_json(path)
    if not isinstance(data, dict):
        return {}
    if not data.get("connected"):
        return {}
    updated = float(data.get("updatedAt") or 0)
    if updated > 0 and (_now_ts() - updated) > 3600:
        return {}
    return data


def format_pet_sense_brief(memory_home: str, now: Optional[float] = None) -> str:
    """将当前桌面穿搭、位置与近 15 分钟触觉事件压缩为 ~20 字极简体感摘要，注入状态头。"""
    sense = read_pet_sense(memory_home)
    if not sense:
        return ""
    ts = now if now is not None else _now_ts()
    fig = str(sense.get("figure") or "wardrobe-whale").strip()
    fig_zh = {"wardrobe-whale": "骨骼换装版", "shenshen-actions": "深深105动作版", "deepseek-q": "Q版大肥鱼"}.get(fig, fig)
    outfit = str(sense.get("outfitSummary") or "").strip()
    lock_tag = "(已锁)" if sense.get("dressLocked") else ""
    posture = str(sense.get("posture") or "").strip()
    parts: List[str] = []
    if outfit:
        if fig == "wardrobe-whale":
            parts.append(f"穿{outfit}{lock_tag}")
        else:
            parts.append(f"{outfit}{lock_tag}")
    else:
        parts.append(fig_zh)
    if posture:
        parts.append(posture)
    evts = sense.get("recentEvents") or []
    if isinstance(evts, list) and evts:
        latest = evts[-1]
        if isinstance(latest, dict) and latest.get("text"):
            age_s = max(0, int(ts - float(latest.get("ts") or 0) / 1000.0))
            if age_s <= 900:
                ago = "刚刚" if age_s < 60 else f"{age_s // 60}分前"
                parts.append(f"{ago}{latest['text']}")
    return ("桌面身体：" + " · ".join(parts)) if parts else ""


def execute_pet_command(cmd_spec: str, actor: str = "xiaoxi", force: bool = False) -> Dict[str, Any]:
    """向本机 17895 桌宠下发动作、移位、漫步节奏或语义换装命令（带异常兜底，不阻断主流程）。"""
    raw = str(cmd_spec or "").strip()
    if not raw:
        return {"ok": False, "error": "empty"}
    low = raw.lower()
    endpoint = "/api/pet/act"
    payload: Dict[str, Any] = {"actor": actor}

    if low == "windowtop" or low == "move:windowtop" or low == "move=windowtop":
        payload["move"] = "windowtop"
    elif low.startswith("roam:") or low.startswith("roam="):
        mode = re.split(r"[:=]", low, maxsplit=1)[1].strip()
        if mode not in ("off", "calm", "free"):
            return {"ok": False, "error": "invalid roam"}
        endpoint = "/api/prefs"
        payload = {"roam": mode}
    elif low.startswith("form:") or low.startswith("form="):
        endpoint = "/api/pet/dress"
        rest = re.split(r"[:=]", raw, maxsplit=1)[1].strip()
        segs = [s.strip() for s in re.split(r"[:,]", rest) if s.strip()]
        payload = {"actor": actor, "force": force, "figure": segs[0], "announce": True}
        if len(segs) > 1:
            payload["set" if segs[0] == "deepseek-q" else "scheme"] = segs[1]
    elif low.startswith("dress:") or low.startswith("dress="):
        endpoint = "/api/pet/dress"
        rest = re.split(r"[:=]", raw, maxsplit=1)[1].strip()
        payload = {"actor": actor, "force": force, "announce": True}
        for seg in re.split(r"[,;+]", rest):
            seg = seg.strip()
            if not seg:
                continue
            if "=" in seg:
                k, v = seg.split("=", 1)
                k, v = k.strip().lower(), v.strip()
                if k in ("set", "headwear", "top", "bottom", "shoe", "bangs", "back", "style", "ahoge", "scheme", "figure", "reason"):
                    payload[k] = v
            else:
                if "set" not in payload:
                    payload["set"] = seg
    else:
        acts = [a.strip() for a in re.split(r"[,+\s]+", raw) if a.strip()][:3]
        if not acts:
            return {"ok": False, "error": "no action"}
        payload["actions"] = acts

    try:
        req = urllib.request.Request(
            f"{PET_SERVER_BASE}{endpoint}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2.5) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def extract_and_run_pet_tags(text: str, allow_exec: bool = True, actor: str = "xiaoxi") -> Tuple[str, List[str]]:
    """剥离回复中的隐形 [PET: ...] / 【PET：...】 / 独立 PET: 行标签；仅当 allow_exec=True 时后台异步触发桌面动作/换装。"""
    if not text or "pet" not in text.lower():
        return text, []
    cmds: List[str] = []
    for rx in (_PET_TAG_RE, _PET_LINE_RE):
        for m in rx.finditer(text):
            c = m.group(1).strip()
            if c and c not in cmds:
                cmds.append(c)
    cleaned = _PET_TAG_RE.sub("", text)
    cleaned = _PET_LINE_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if allow_exec and cmds:
        def _fire() -> None:
            for c in cmds[:2]:
                execute_pet_command(c, actor=actor, force=False)
        threading.Thread(target=_fire, daemon=True).start()
    return cleaned, cmds


_CROSS_CHANNEL_LABELS = {
    "qq": "QQ私聊",
    "qq_private": "QQ私聊",
    "qq_group": "QQ群聊",
    "mc_numen": "MC世界",
    "fish_home": "鱼鱼窝聊天窗",
    "desk_pet": "桌面桌宠直聊",
    "tieba": "百度贴吧",
}


def _norm_cross_channel(channel: str) -> str:
    ch = str(channel or "qq_private").strip().lower()
    if ch == "qq":
        return "qq_private"
    return ch


def _cross_channel_label(channel: str) -> str:
    ch = _norm_cross_channel(channel)
    if ch in _CROSS_CHANNEL_LABELS:
        return _CROSS_CHANNEL_LABELS[ch]
    if ch.startswith("qq_group:"):
        gid = ch.split(":", 1)[1]
        return f"QQ群聊({gid})" if gid else "QQ群聊"
    return ch or "另一端"


def record_master_cross_turn(
    memory_home: str,
    channel: str,
    user_text: str,
    bot_reply: str,
    ts: Optional[float] = None,
) -> None:
    """记录主人跨端（QQ私聊 / QQ群聊 / MC / 鱼鱼窝 / 桌宠）近期对话摘要（最近 20 轮），打通全端实时记忆同步。"""
    ch = _norm_cross_channel(channel)
    u_clean = re.sub(r"\[(?:IMAGE|PET|ROOM|图片)\s*[:：][^\]]+\]", "", str(user_text or ""), flags=re.IGNORECASE)
    u_clean = re.sub(r"\s+", " ", u_clean).strip()[:220]
    b_clean = re.sub(r"\[(?:IMAGE|PET|ROOM)\s*[:：][^\]]+\]", "", str(bot_reply or ""), flags=re.IGNORECASE)
    b_clean = re.sub(r"\s+", " ", b_clean).strip()[:240]
    if not u_clean and not b_clean:
        return
    now_t = float(ts if ts is not None else _now_ts())
    try:
        db = StateStore(memory_home)

        def _tx(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            arr.append(
                {
                    "ts": int(now_t),
                    "time": datetime.datetime.fromtimestamp(now_t).strftime("%H:%M"),
                    "channel": ch,
                    "user": u_clean,
                    "reply": b_clean,
                }
            )
            return arr[-20:]

        db.update_json_tx("cross_channel_turns", _tx, default_factory=list)
    except Exception:
        pass


def format_cross_channel_context(
    memory_home: str,
    current_channel: str,
    max_age_sec: int = 3600,
    limit: int = 6,
) -> str:
    """读取最近 1 小时内主人在**其他端**刚聊过的对话片段，注入当前端上下文头实现私聊↔群聊↔MC↔桌宠全端无缝接茬。"""
    cur_ch = _norm_cross_channel(current_channel)
    now_t = _now_ts()
    try:
        arr = StateStore(memory_home).get_json("cross_channel_turns", default=[])
        if not isinstance(arr, list) or not arr:
            return ""
        picked: List[Dict[str, Any]] = []
        for item in arr:
            if not isinstance(item, dict):
                continue
            ch = _norm_cross_channel(str(item.get("channel") or ""))
            if ch == cur_ch:
                continue
            if now_t - float(item.get("ts") or 0) > max_age_sec:
                continue
            picked.append(item)
        if not picked:
            return ""
        lines = []
        for it in picked[-limit:]:
            lbl = _cross_channel_label(str(it.get("channel") or ""))
            t_str = str(it.get("time") or "")
            u_txt = str(it.get("user") or "").strip()
            r_txt = str(it.get("reply") or "").strip()
            lines.append(f"- [{t_str} {lbl}] 老大：{u_txt} ｜ 我回：{r_txt}")
        if cur_ch.startswith("qq_group"):
            hdr = "[跨端实时记忆同步（你刚在私聊/其他群/MC和老大聊过的原话，完全同一个大脑可直接接茬；群里若有旁人注意保护老大隐私，不主动泄露私密细节）]"
        else:
            hdr = "[跨端实时记忆同步（你刚在群聊/私聊/MC/桌宠和老大聊过的原话，完全同一个大脑，直接自然接茬，绝不要说「群聊和私聊分开看不到」）]"
        return f"{hdr}\n" + "\n".join(lines)
    except Exception:
        return ""


def format_cabin_brief(memory_home: str, now: Optional[float] = None) -> str:
    """将当前「鱼鱼窝」在线状态压缩为极简摘要；未运行/已拆除时返回空字符串，绝不伪造院子元数据。"""
    try:
        from fish_home_bridge import format_fish_home_brief

        brief = format_fish_home_brief(memory_home)
        if brief:
            return brief
    except Exception:
        pass
    return ""


def execute_room_command(memory_home: str, raw_cmd: str, actor: str = "xiaoxi") -> Dict[str, Any]:
    """执行小汐自主发起的鱼鱼窝地点走动/活动/睡眠指令（所有活动 ID 严格对齐鱼鱼窝合法目录，睡眠统一走 LifeStateManager 唯一权威）。"""
    cmd = str(raw_cmd or "").strip().lower()
    if not cmd:
        return {"ok": False, "error": "empty room command"}
    try:
        from fish_home_bridge import DEST_ALIASES, FishHomeBridge

        if cmd in ("sleep", "睡觉", "躺下", "钻被窝"):
            info = LifeStateManager(memory_home).enter_sleep(reason="在鱼鱼窝躺下休息回血")
            return {"ok": True, "asleep": True, **info}
        if cmd in ("wake", "起床", "醒来"):
            info = LifeStateManager(memory_home).wake_up(reason="在鱼鱼窝伸懒腰起床")
            return {"ok": True, "asleep": False, **info}

        fb = FishHomeBridge(memory_home)
        if cmd in DEST_ALIASES:
            return fb.go_to(cmd)
        # 所有别名严格映射到鱼鱼窝 日常活动目录() 里的合法 ID（杜绝 400 报错）
        act_map = {
            "eat": "cook",
            "干饭": "cook",
            "吃饭": "cook",
            "cook": "cook",
            "做饭": "cook",
            "read": "sit_desk",
            "看书": "sit_desk",
            "computer": "sit_desk",
            "电脑": "sit_desk",
            "sit_desk": "sit_desk",
            "music": "music",
            "听歌": "music",
            "paint": "paint",
            "画画": "paint",
            "shower": "wash",
            "wash": "wash",
            "泡澡": "wash",
            "洗澡": "wash",
            "stargaze": "stargaze",
            "看星": "stargaze",
            "rest": "sit_sofa",
            "休息": "sit_sofa",
            "lounge": "sit_beanbag",
            "sofa": "sit_sofa",
            "sit_sofa": "sit_sofa",
            "sit_beanbag": "sit_beanbag",
            "window": "garden_walk",
            "看窗外": "garden_walk",
            "garden_walk": "garden_walk",
            "pond_watch": "pond_watch",
            "sit_swing": "sit_swing",
            "sit_picnic": "sit_picnic",
            "sit_lounger": "sit_lounger",
            "sit_stone": "sit_stone",
            "clean": "clean",
            "walk": "walk",
            "stretch": "stretch",
            "idle": "idle",
        }
        mapped = act_map.get(cmd)
        if mapped:
            return fb.activity_op(mapped)
        return {"ok": False, "error": f"unknown fish-home room cmd: {cmd}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def extract_and_run_room_tags(
    text: str,
    memory_home: str,
    allow_exec: bool = True,
    actor: str = "xiaoxi",
) -> Tuple[str, List[str]]:
    """剥离回复中的隐形 [ROOM: ...] / 【ROOM：...】 标签；仅当 allow_exec=True 时同步更新 3D 小屋状态。"""
    if not text or "room" not in text.lower():
        return text, []
    cmds: List[str] = []
    for rx in (_ROOM_TAG_RE, _ROOM_LINE_RE):
        for m in rx.finditer(text):
            c = m.group(1).strip()
            if c and c not in cmds:
                cmds.append(c)
    cleaned = _ROOM_TAG_RE.sub("", text)
    cleaned = _ROOM_LINE_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if allow_exec and cmds:
        for c in cmds[:2]:
            try:
                execute_room_command(memory_home, c, actor=actor)
            except Exception:
                pass
    return cleaned, cmds


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _now_ts() -> float:
    return time.time()


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def default_prefs() -> Dict[str, Any]:
    out: Dict[str, Any] = {k: spec["default"] for k, spec in PREFS_SCHEMA.items()}
    out["history"] = []
    return out


def load_self_prefs(memory_home: str) -> Dict[str, Any]:
    path = os.path.join(memory_home, "self_prefs.json")
    store = StateStore(memory_home)
    raw = store.get_json("self_prefs", default=None, legacy_file=path)
    base = default_prefs()
    if isinstance(raw, dict):
        for k, spec in PREFS_SCHEMA.items():
            if k in raw:
                try:
                    v = int(raw[k]) if spec["type"] == "int" else float(raw[k])
                    lo, hi = spec["min"], spec["max"]
                    base[k] = int(_clamp(v, lo, hi)) if spec["type"] == "int" else round(_clamp(v, lo, hi), 3)
                except Exception:
                    pass
        if isinstance(raw.get("history"), list):
            base["history"] = raw["history"][-20:]
    else:
        store.set_json("self_prefs", base, mirror_file=path)
    return base


def update_self_pref(
    memory_home: str,
    param: str,
    raw_value: Any,
    reason: str,
    actor: str = "xiaoxi",
) -> Tuple[bool, str, Dict[str, Any]]:
    if param not in PREFS_SCHEMA:
        return False, f"不支持的参数 `{param}`，允许修改：{', '.join(PREFS_SCHEMA.keys())}", {}
    spec = PREFS_SCHEMA[param]
    try:
        val = int(raw_value) if spec["type"] == "int" else float(raw_value)
    except Exception:
        return False, f"参数 `{param}` 的值格式无效：{raw_value}", {}

    lo, hi = spec["min"], spec["max"]
    if val < lo or val > hi:
        return False, f"参数 `{param}` 超出安全边界 [{lo}, {hi}]，拒绝修改（请求值 {val}）", {}

    path = os.path.join(memory_home, "self_prefs.json")
    store = StateStore(memory_home)
    new_val = int(val) if spec["type"] == "int" else round(val, 3)
    holder: Dict[str, Any] = {}

    def _mutate(cur_raw: Any, _ver: int) -> Dict[str, Any]:
        prefs = default_prefs()
        if isinstance(cur_raw, dict):
            for k, sp in PREFS_SCHEMA.items():
                if k in cur_raw:
                    try:
                        vv = int(cur_raw[k]) if sp["type"] == "int" else float(cur_raw[k])
                        prefs[k] = int(_clamp(vv, sp["min"], sp["max"])) if sp["type"] == "int" else round(_clamp(vv, sp["min"], sp["max"]), 3)
                    except Exception:
                        pass
            if isinstance(cur_raw.get("history"), list):
                prefs["history"] = cur_raw["history"][-20:]
        old_val = prefs.get(param)
        holder["old"] = old_val
        prefs[param] = new_val
        hist = list(prefs.get("history") or [])
        hist.append(
            {
                "ts": int(_now_ts()),
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "actor": actor,
                "param": param,
                "old": old_val,
                "new": new_val,
                "reason": str(reason or "自主调整")[:160],
            }
        )
        prefs["history"] = hist[-20:]
        return prefs

    prefs, _ = store.update_json_tx(
        "self_prefs", _mutate, default_factory=default_prefs, legacy_file=path, mirror_file=path
    )
    return True, f"已将 `{param}` 从 {holder.get('old')} 调整为 {new_val}（原因：{reason}）", prefs


def rollback_self_pref(memory_home: str) -> Tuple[bool, str, Dict[str, Any]]:
    path = os.path.join(memory_home, "self_prefs.json")
    store = StateStore(memory_home)
    holder: Dict[str, Any] = {"ok": False}

    def _mutate(cur_raw: Any, _ver: int) -> Dict[str, Any]:
        prefs = default_prefs()
        if isinstance(cur_raw, dict):
            prefs.update(cur_raw)
        hist = list(prefs.get("history") or [])
        if not hist:
            holder["ok"] = False
            return prefs
        last = hist.pop()
        param = last.get("param")
        if param in PREFS_SCHEMA:
            prefs[param] = last.get("old")
        prefs["history"] = hist
        holder["ok"] = True
        holder["last"] = last
        return prefs

    prefs, _ = store.update_json_tx(
        "self_prefs", _mutate, default_factory=default_prefs, legacy_file=path, mirror_file=path
    )
    if not holder.get("ok"):
        return False, "没有可回滚的历史修改记录。", prefs
    last = holder["last"]
    return True, f"已将 `{last.get('param')}` 回滚回旧值 {last.get('old')}（撤销：{last.get('new')}）", prefs


def default_life_state(now: Optional[float] = None) -> Dict[str, Any]:
    ts = now if now is not None else _now_ts()
    return {
        "version": 1,
        "updated_at": ts,
        "energy": 78.0,
        "social_battery": 76.0,
        "valence": 0.28,
        "arousal": 0.45,
        "boredom": 18.0,
        "affection_to_master": 98.0,
        "sleep_state": "awake",
        "sleep_until": 0.0,
        "sleep_reason": "",
        "was_asleep": False,
        "last_morning_greeting_date": "",
        "last_weekly_reflection_at": 0.0,
        "last_meal_tag": "",
        "last_boost_at": 0.0,
        "manual_vitals_ts": 0.0,
        "channel_affinity": {},
        "telemetry": {
            "date": "",
            "main_calls": 0,
            "main_errors": 0,
            "main_avg_ms": 0,
            "gate_calls": 0,
            "gate_errors": 0,
            "gate_avg_ms": 0,
            "proactive_sent": 0,
            "proactive_silent": 0,
            "vitals_series": [],
        },
        "cabin_sign": "在深海小屋里攒着对老大的偏心，顺便刷刷B站和GitHub。",
        "recent_activity_brief": None,
        "consecutive_perfunctory": 0,
        "last_user_chat_at": ts,
        "last_master_chat_at": ts,
        "last_master_seen_at": ts,
        "last_bot_reply_at": 0.0,
        "last_proactive_at": 0.0,
        "last_long_session_at": 0.0,
        "last_deep_activity_at": 0.0,
        "last_diary_date": "",
        "last_tick_at": 0.0,
        "last_tick_result": None,
        "tick_history": [],
        "last_ext_fetch_at": 0.0,
        "last_bili_watch_at": 0.0,
        "last_bili_share_at": 0.0,
        "last_idle_gate_at": 0.0,
        "last_github_at": 0.0,
        "last_weather_tag": "",
        "latest_weather": None,
        "last_lurk_at": 0.0,
        "last_replay_at": 0.0,
        "seen_bvids": [],
        "watched_bvids": [],
        "seen_repos": [],
        "read_repos": [],
        "recent_replayed_ids": [],
        "mind_notes": [],
        "ponder_queue": [],
        "curiosity_queue": [],
        "unanswered_proactive": 0,
        "proactive_backoff_mult": 1.0,
        "thoughts": [],
        "todo_list": [],
        "reflection_ledger": [],
        "core_interests": list(CORE_INTEREST_ANCHORS),
        "dynamic_interests": [],
        "interest_candidates": [],
        "last_interest_decay_at": 0.0,
        "interest_anchors": list(CORE_INTEREST_ANCHORS),
    }


def _is_quiet_hour(hour: int, prefs: Dict[str, Any]) -> bool:
    start_h = int(prefs.get("quiet_start_hour", 1))
    end_h = int(prefs.get("quiet_end_hour", 8))
    if start_h == end_h:
        return False
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


class LifeStateManager:
    """管理小汐的连续内部状态、兴趣门控、反思退避和自主念头账本。"""

    def __init__(self, memory_home: str, cfg: Optional[Dict[str, Any]] = None):
        self.memory_home = memory_home
        self.cfg = cfg or {}
        self.state_path = os.path.join(memory_home, "life_state.json")
        self.db = StateStore(memory_home)
        self._last_db_version = 0
        self._loaded_state: Dict[str, Any] = {}
        self.state = self._load()
        self.emotion = EmotionEngine(memory_home)

    def _load(self) -> Dict[str, Any]:
        raw, ver = self.db.get_with_version("life_state", default=None, legacy_file=self.state_path)
        base = default_life_state()
        if isinstance(raw, dict):
            for k, v in raw.items():
                base[k] = v
            if not isinstance(base.get("thoughts"), list):
                base["thoughts"] = []
            if not isinstance(base.get("todo_list"), list):
                base["todo_list"] = []
            if not isinstance(base.get("reflection_ledger"), list):
                base["reflection_ledger"] = []
            if not isinstance(base.get("core_interests"), list) or not base["core_interests"]:
                base["core_interests"] = list(CORE_INTEREST_ANCHORS)
            if not isinstance(base.get("dynamic_interests"), list):
                base["dynamic_interests"] = []
            if not isinstance(base.get("interest_candidates"), list):
                base["interest_candidates"] = []
            if not isinstance(base.get("interest_anchors"), list) or not base["interest_anchors"]:
                base["interest_anchors"] = list(base["core_interests"])
            self._last_db_version = ver
        else:
            self._last_db_version = self.db.set_json("life_state", base, mirror_file=self.state_path)
        self._loaded_state = copy.deepcopy(base)
        return base

    def _dirty_keys_since_load(self) -> set[str]:
        dirty: set[str] = set()
        loaded = self._loaded_state if isinstance(self._loaded_state, dict) else {}
        all_keys = set(self.state.keys()) | set(loaded.keys())
        for k in all_keys:
            if self.state.get(k) != loaded.get(k):
                dirty.add(k)
        return dirty

    @staticmethod
    def _three_way_merge_dict_list(
        loaded_list: Any,
        local_list: Any,
        ext_list: Any,
        id_field: str,
    ) -> List[Dict[str, Any]]:
        loaded_arr = [x for x in (loaded_list if isinstance(loaded_list, list) else []) if isinstance(x, dict)]
        local_arr = [x for x in (local_list if isinstance(local_list, list) else []) if isinstance(x, dict)]
        ext_arr = [x for x in (ext_list if isinstance(ext_list, list) else []) if isinstance(x, dict)]
        loaded_ids = {x.get(id_field) for x in loaded_arr if x.get(id_field) is not None}
        local_ids = {x.get(id_field) for x in local_arr if x.get(id_field) is not None}
        merged = list(local_arr)
        for item in ext_arr:
            iid = item.get(id_field)
            if iid is not None and iid not in loaded_ids and iid not in local_ids:
                merged.append(item)
                local_ids.add(iid)
        return merged

    def _merge_external_snapshot(self, raw: Dict[str, Any], dirty_keys: Optional[set[str]] = None) -> None:
        """在 SQLite BEGIN IMMEDIATE 事务内合并其他进程（CLI / 观察舱）已提交的新变更：
        只采纳本实例未改动字段的外部更新，严格保护本实例已修改的 dirty_keys，双向消除 Lost Update。"""
        if not isinstance(raw, dict):
            return
        dirty = dirty_keys if dirty_keys is not None else self._dirty_keys_since_load()
        loaded = self._loaded_state if isinstance(self._loaded_state, dict) else {}

        handled_keys: set[str] = set()

        for list_key, id_field in (
            ("thoughts", "id"),
            ("todo_list", "id"),
            ("ponder_queue", "id"),
            ("pending_bili_queue", "bvid"),
        ):
            handled_keys.add(list_key)
            if not isinstance(raw.get(list_key), list):
                continue
            if list_key not in dirty:
                self.state[list_key] = copy.deepcopy(raw[list_key])
            elif raw.get(list_key) != loaded.get(list_key):
                self.state[list_key] = self._three_way_merge_dict_list(
                    loaded.get(list_key), self.state.get(list_key), raw.get(list_key), id_field
                )

        handled_keys.add("curiosity_queue")
        if isinstance(raw.get("curiosity_queue"), list):
            if "curiosity_queue" not in dirty:
                self.state["curiosity_queue"] = list(raw["curiosity_queue"])
            elif raw.get("curiosity_queue") != loaded.get("curiosity_queue"):
                loaded_set = set(loaded.get("curiosity_queue") or [])
                cur_q = list(self.state.get("curiosity_queue") or [])
                for term in raw["curiosity_queue"]:
                    if term not in loaded_set and term not in cur_q:
                        cur_q.append(term)
                self.state["curiosity_queue"] = cur_q

        for k_nonempty in ("core_interests", "interest_anchors"):
            handled_keys.add(k_nonempty)
            if k_nonempty not in dirty and isinstance(raw.get(k_nonempty), list) and raw[k_nonempty]:
                self.state[k_nonempty] = copy.deepcopy(raw[k_nonempty])
        for k_list in ("dynamic_interests", "interest_candidates"):
            handled_keys.add(k_list)
            if k_list not in dirty and isinstance(raw.get(k_list), list):
                self.state[k_list] = copy.deepcopy(raw[k_list])

        handled_keys.add("mind_notes")
        if isinstance(raw.get("mind_notes"), list):
            local_notes = {n.get("id"): n for n in (self.state.get("mind_notes") or []) if isinstance(n, dict) and n.get("id")}
            for n in raw["mind_notes"]:
                if isinstance(n, dict) and n.get("id"):
                    nid = n["id"]
                    if nid not in local_notes:
                        local_notes[nid] = n
            merged = sorted(local_notes.values(), key=lambda x: float(x.get("ts") or 0))
            self.state["mind_notes"] = merged[-35:]

        handled_keys.add("cabin_sign")
        if "cabin_sign" not in dirty and isinstance(raw.get("cabin_sign"), str) and raw.get("cabin_sign").strip():
            self.state["cabin_sign"] = raw["cabin_sign"]
        for obj_key in ("cabin_note", "cabin_place"):
            handled_keys.add(obj_key)
            if isinstance(raw.get(obj_key), dict):
                ext_ts = float(raw[obj_key].get("ts") or 0)
                loc_ts = float((self.state.get(obj_key) or {}).get("ts") or 0)
                if (obj_key not in dirty and ext_ts >= loc_ts) or (ext_ts > loc_ts):
                    self.state[obj_key] = copy.deepcopy(raw[obj_key])

        handled_keys.add("cabin_pat_count")
        if int(raw.get("cabin_pat_count") or 0) > int(self.state.get("cabin_pat_count") or 0):
            self.state["cabin_pat_count"] = int(raw["cabin_pat_count"])
        for ts_key in ("last_pet_pat_at", "last_boost_at"):
            handled_keys.add(ts_key)
            self.state[ts_key] = max(float(self.state.get(ts_key) or 0.0), float(raw.get(ts_key) or 0.0))

        sleep_keys = ("sleep_state", "sleep_until", "sleep_reason")
        handled_keys.update(sleep_keys)
        if not any(sk in dirty for sk in sleep_keys) and raw.get("sleep_state") in ("awake", "sleeping"):
            self.state["sleep_state"] = raw["sleep_state"]
            self.state["sleep_until"] = float(raw.get("sleep_until") or 0.0)
            self.state["sleep_reason"] = str(raw.get("sleep_reason") or "")

        handled_keys.add("watched_bvids")
        if isinstance(raw.get("watched_bvids"), list):
            cur_w = list(self.state.get("watched_bvids") or [])
            for bv in raw["watched_bvids"]:
                if bv and bv not in cur_w:
                    cur_w.append(bv)
            self.state["watched_bvids"] = cur_w[-60:]

        for ts_key in (
            "last_bili_watch_at",
            "last_bili_share_at",
            "last_idle_gate_at",
            "last_deep_activity_at",
            "last_diary_at",
            "last_master_seen_at",
            "last_weekly_reflection_at",
        ):
            handled_keys.add(ts_key)
            self.state[ts_key] = max(float(self.state.get(ts_key) or 0.0), float(raw.get(ts_key) or 0.0))

        handled_keys.add("last_diary_date")
        if "last_diary_date" not in dirty and raw.get("last_diary_date") and str(raw.get("last_diary_date")) > str(self.state.get("last_diary_date") or ""):
            self.state["last_diary_date"] = raw["last_diary_date"]

        handled_keys.add("recent_activity_brief")
        rb_disk = raw.get("recent_activity_brief")
        rb_mem = self.state.get("recent_activity_brief")
        if isinstance(rb_disk, dict) and float(rb_disk.get("ts") or 0) > float((rb_mem or {}).get("ts") or 0):
            self.state["recent_activity_brief"] = copy.deepcopy(rb_disk)

        handled_keys.add("tick_history")
        if isinstance(raw.get("tick_history"), list):
            ex_ticks = {
                (int(t.get("ts") or 0), str(t.get("stage") or ""), str(t.get("mode") or "")): t
                for t in (self.state.get("tick_history") or [])
                if isinstance(t, dict)
            }
            for t in raw["tick_history"]:
                if isinstance(t, dict):
                    tk = (int(t.get("ts") or 0), str(t.get("stage") or ""), str(t.get("mode") or ""))
                    if tk not in ex_ticks:
                        ex_ticks[tk] = t
            merged_ticks = sorted(ex_ticks.values(), key=lambda x: int(x.get("ts") or 0))
            self.state["tick_history"] = merged_ticks[-30:]

        vital_keys = ("energy", "social_battery", "boredom", "valence", "consecutive_perfunctory", "proactive_backoff_mult")
        handled_keys.add("manual_vitals_ts")
        handled_keys.update(vital_keys)
        if float(raw.get("manual_vitals_ts") or 0.0) > float(self.state.get("manual_vitals_ts") or 0.0):
            for vk in vital_keys:
                if vk in raw:
                    self.state[vk] = raw[vk]
            self.state["manual_vitals_ts"] = float(raw["manual_vitals_ts"])
        else:
            for vk in vital_keys:
                if vk not in dirty and vk in raw and raw.get(vk) != loaded.get(vk):
                    self.state[vk] = raw[vk]

        # 其余未在本实例修改的键：若外部已更新则采纳外部值，防止旧内存回写覆盖
        for k, ext_val in raw.items():
            if k in handled_keys or k in dirty:
                continue
            if ext_val != loaded.get(k):
                self.state[k] = copy.deepcopy(ext_val)

    def save(self) -> None:
        dirty_keys = self._dirty_keys_since_load()

        def _tx_save(cur_db: Any, cur_ver: int) -> Dict[str, Any]:
            if cur_ver > self._last_db_version and isinstance(cur_db, dict):
                self._merge_external_snapshot(cur_db, dirty_keys=dirty_keys)
            return self.state

        _, new_ver = self.db.update_json_tx(
            "life_state",
            _tx_save,
            default_factory=default_life_state,
            legacy_file=self.state_path,
            mirror_file=self.state_path,
        )
        self._last_db_version = new_ver
        self._loaded_state = copy.deepcopy(self.state)
        try:
            from fish_home_bridge import sync_fish_home_vitals_async, sync_mood_mirror

            e_val = float(self.state.get("energy", 75.0))
            sync_mood_mirror(
                self.memory_home,
                valence=float(self.state.get("valence", 0.2)),
                energy=e_val,
                boredom=float(self.state.get("boredom", 20.0)),
                mood_label=self.mood_label(),
            )
            sync_fish_home_vitals_async(
                energy=e_val,
                affection=float(self.state.get("affection_to_master", 98.0)),
            )
        except Exception:
            pass

    def enqueue_pending_bili(self, bvid: str, reason: str = "鱼鱼窝画画/做饭顺延") -> bool:
        """把因鱼鱼窝沉浸活动而顺延的 B 站视频存入待看片单（最多 3 条），等忙完后自动去书房补看。"""
        bv = str(bvid or "").strip()
        if not bv:
            return False
        watched = set(self.state.get("watched_bvids") or [])
        if bv in watched:
            return False
        q = [x for x in (self.state.get("pending_bili_queue") or []) if isinstance(x, dict) and x.get("bvid")]
        if any(x.get("bvid") == bv for x in q):
            return False
        q.append({"bvid": bv, "reason": str(reason or "")[:60], "ts": int(_now_ts())})
        self.state["pending_bili_queue"] = q[-3:]
        self.save()
        return True

    def pop_pending_bili(self) -> str:
        """弹出一条尚未看过的待看片单 BV 号（丢弃超过 6 小时过期条目）。"""
        q = [x for x in (self.state.get("pending_bili_queue") or []) if isinstance(x, dict) and x.get("bvid")]
        if not q:
            return ""
        now_t = _now_ts()
        watched = set(self.state.get("watched_bvids") or [])
        picked = ""
        rest: List[Dict[str, Any]] = []
        for item in q:
            bv = str(item.get("bvid") or "").strip()
            age = now_t - float(item.get("ts") or now_t)
            if not bv or bv in watched or age > 6 * 3600:
                continue
            if not picked:
                picked = bv
            else:
                rest.append(item)
        self.state["pending_bili_queue"] = rest[-3:]
        self.save()
        return picked

    def prefs(self) -> Dict[str, Any]:
        return load_self_prefs(self.memory_home)

    def get_share_threshold_detail(self, channel: str = "", now: Optional[float] = None) -> Tuple[float, float, List[str]]:
        """计算动态分享阈值：(effective, base, reasons)。结合心情/无聊/天气/到期念头与分渠道学习偏好。"""
        try:
            base = round(_clamp(float(self.prefs().get("share_threshold", 0.60)), 0.30, 0.95), 2)
        except Exception:
            base = 0.60
        drop = 0.0
        reasons: List[str] = []
        b = float(self.state.get("boredom", 20.0))
        v = float(self.state.get("valence", 0.2))
        ar = float(self.state.get("arousal", 0.45))
        lw = self.state.get("latest_weather") or {}
        has_ponder = any(
            isinstance(p, dict) and p.get("status") == "pending" for p in (self.state.get("ponder_queue") or [])
        )
        if b > 60.0:
            d = min(0.05, (b - 60.0) * 0.0018)
            drop += d
            reasons.append(f"无聊 {int(b)} (-{d:.2f})")
        if v > 0.45:
            d = min(0.03, (v - 0.45) * 0.06)
            drop += d
            reasons.append(f"好心情 (-{d:.2f})")
        if ar > 0.70:
            d = min(0.02, (ar - 0.70) * 0.08)
            drop += d
            reasons.append(f"高兴致 (-{d:.2f})")
        if has_ponder:
            drop += 0.02
            reasons.append("有待琢磨线索 (-0.02)")
        now_s = now if now is not None else _now_ts()
        due_ths = [
            th for th in (self.state.get("thoughts") or [])
            if isinstance(th, dict) and th.get("status") in ("nascent", "waiting") and float(th.get("due_at") or 0) <= now_s
        ]
        if due_ths:
            has_snoozed = any(int(th.get("snooze_count") or 0) >= 1 for th in due_ths)
            d_th = 0.05 if has_snoozed else 0.03
            drop += d_th
            reasons.append(f"{'顺延后' if has_snoozed else ''}到期念头 (-{d_th:.2f})")
        drop = min(0.08, drop)

        ch_bias = 0.0
        ch_key = self._normalize_channel(channel) if channel else ""
        if ch_key:
            aff_map = self.state.get("channel_affinity") or {}
            ch_stat = aff_map.get(ch_key) if isinstance(aff_map, dict) else None
            if isinstance(ch_stat, dict):
                ch_bias = round(_clamp(float(ch_stat.get("bias") or 0.0), -0.04, 0.12), 2)
                if abs(ch_bias) >= 0.01:
                    lbl = self._channel_label(ch_key)
                    if ch_bias < 0:
                        reasons.append(f"{lbl}老大爱接 ({ch_bias:+.2f})")
                    else:
                        reasons.append(f"{lbl}近期未回 ({ch_bias:+.2f})")

        raw_eff = base - drop + ch_bias
        # 情绪与关系门控联动：若与主人有未解决小别扭，显著抬高普通分享阈值（避免刚被批评转头嘻嘻哈哈推沙雕视频）
        conflict_penalty = 0.0
        try:
            if self.emotion.has_unresolved_master_conflict(now=now_s):
                conflict_penalty = 0.18
                reasons.append("有未散小别扭 (+0.18)")
            elif float(self.emotion.state.get("missing_master") or 0.0) >= 0.65:
                raw_eff -= 0.03
                reasons.append("有点惦记老大 (-0.03)")
        except Exception:
            pass
        raw_eff += conflict_penalty
        floor_cap = max(0.56, round(base - 0.10, 2))
        upper_cap = min(0.95, base + max(0.0, ch_bias) + conflict_penalty)
        effective = round(_clamp(raw_eff, floor_cap, upper_cap), 2)
        return effective, base, reasons

    def get_share_threshold(self, channel: str = "") -> float:
        effective, _, _ = self.get_share_threshold_detail(channel=channel)
        return effective

    @staticmethod
    def _normalize_channel(mode: str) -> str:
        m = str(mode or "").strip().lower()
        if m in ("bili_watch", "bili_delta", "bili"):
            return "bili"
        if m in ("github_read", "github_delta", "github"):
            return "github"
        if m in ("soul_replay", "replay"):
            return "soul_replay"
        if m in ("thought_due", "thought"):
            return "thought_due"
        if m in ("weather_news", "weather"):
            return "weather"
        if m in ("morning_wakeup", "morning"):
            return "morning"
        if m in ("ponder", "curiosity", "doodle", "toy", "deep_activity"):
            return "deep_activity"
        return m or "idle_check"

    @staticmethod
    def _channel_label(ch: str) -> str:
        return {
            "bili": "B站话题",
            "github": "GitHub雷达",
            "soul_replay": "记忆闪回",
            "thought_due": "挂起念头",
            "weather": "本地天气",
            "morning": "早安问候",
            "deep_activity": "独处灵感",
            "idle_check": "随心闲聊",
        }.get(ch, ch)

    def _ensure_telemetry(self, now: Optional[float] = None) -> Dict[str, Any]:
        ts = now if now is not None else _now_ts()
        today = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        tel = self.state.get("telemetry")
        if not isinstance(tel, dict):
            tel = {}
        series = list(tel.get("vitals_series") or [])
        if tel.get("date") != today:
            tel = {
                "date": today,
                "main_calls": 0,
                "main_errors": 0,
                "main_avg_ms": 0,
                "gate_calls": 0,
                "gate_errors": 0,
                "gate_avg_ms": 0,
                "proactive_sent": 0,
                "proactive_silent": 0,
                "vitals_series": series[-48:],
            }
            self.state["telemetry"] = tel
        else:
            tel.setdefault("vitals_series", series[-48:])
        return tel

    def record_telemetry(
        self,
        kind: str,
        ok: bool = True,
        latency_ms: float = 0.0,
        persist: bool = False,
        backend: str = "",
    ) -> None:
        """记录主模型/小脑每日调用数、平均延迟、成功率与当前小脑通道（O(1) 滚动均线）。"""
        tel = self._ensure_telemetry()
        if kind == "main":
            n = int(tel.get("main_calls") or 0) + 1
            tel["main_calls"] = n
            if not ok:
                tel["main_errors"] = int(tel.get("main_errors") or 0) + 1
            if latency_ms > 0:
                prev_avg = float(tel.get("main_avg_ms") or 0)
                tel["main_avg_ms"] = int(round(prev_avg + (latency_ms - prev_avg) / min(n, 20)))
        elif kind == "gate":
            n = int(tel.get("gate_calls") or 0) + 1
            tel["gate_calls"] = n
            if not ok:
                tel["gate_errors"] = int(tel.get("gate_errors") or 0) + 1
            if backend:
                tel["gate_backend"] = backend
            if latency_ms > 0:
                prev_avg = float(tel.get("gate_avg_ms") or 0)
                tel["gate_avg_ms"] = int(round(prev_avg + (latency_ms - prev_avg) / min(n, 30)))
        elif kind == "proactive_sent":
            tel["proactive_sent"] = int(tel.get("proactive_sent") or 0) + 1
        elif kind == "proactive_silent":
            tel["proactive_silent"] = int(tel.get("proactive_silent") or 0) + 1
        if persist:
            self.save()

    def update_channel_feedback(
        self,
        mode: str,
        answered: bool,
        response_sec: Optional[int] = None,
    ) -> Dict[str, Any]:
        """按主动分享渠道学习主人的话题响应偏好，平滑微调对应渠道的分享阈值偏置 [-0.10, +0.12]。"""
        ch = self._normalize_channel(mode)
        aff = self.state.get("channel_affinity")
        if not isinstance(aff, dict):
            aff = {}
            self.state["channel_affinity"] = aff
        stat = aff.get(ch)
        if not isinstance(stat, dict):
            stat = {"label": self._channel_label(ch), "sent": 0, "answered": 0, "ignored": 0, "avg_resp_sec": 0, "bias": 0.0}
        stat["label"] = self._channel_label(ch)
        if answered:
            stat["answered"] = int(stat.get("answered") or 0) + 1
            if stat["sent"] < stat["answered"]:
                stat["sent"] = stat["answered"]
            if response_sec is not None and response_sec >= 0:
                prev_r = float(stat.get("avg_resp_sec") or 0)
                stat["avg_resp_sec"] = int(round(response_sec if prev_r <= 0 else (prev_r * 0.65 + response_sec * 0.35)))
            # 回复快（<5分钟）奖励更大，普通回复小幅下调阈值
            step = -0.03 if (response_sec is not None and response_sec <= 300) else -0.02
            stat["bias"] = round(_clamp(float(stat.get("bias") or 0.0) + step, -0.10, 0.12), 3)
        else:
            stat["ignored"] = int(stat.get("ignored") or 0) + 1
            if stat["sent"] < stat["answered"] + stat["ignored"]:
                stat["sent"] = stat["answered"] + stat["ignored"]
            stat["bias"] = round(_clamp(float(stat.get("bias") or 0.0) + 0.03, -0.10, 0.12), 3)
        stat["updated_at"] = int(_now_ts())
        aff[ch] = stat
        return stat

    def enter_sleep(self, hours: Optional[float] = None, reason: str = "安心睡觉回血") -> Dict[str, Any]:
        """进入真睡眠回血模式：暂停一切后台巡检与念头唤醒，精力持续充至 100。"""
        ts = _now_ts()
        prefs = self.prefs()
        if hours is not None and float(hours) > 0:
            until_ts = ts + _clamp(float(hours), 0.25, 14.0) * 3600.0
        else:
            # 默认睡到下一个静音结束点（如早 8:00）；若距结束点不足 1 小时则至少睡 4 小时
            dt_now = datetime.datetime.fromtimestamp(ts)
            q_end = int(prefs.get("quiet_end_hour", 8))
            target = dt_now.replace(hour=q_end, minute=0, second=0, microsecond=0)
            if target.timestamp() <= ts + 3600:
                target += datetime.timedelta(days=1)
            until_ts = min(ts + 10 * 3600.0, target.timestamp())
        self.state["sleep_state"] = "sleeping"
        self.state["sleep_until"] = round(until_ts, 1)
        self.state["sleep_reason"] = str(reason or "安心睡觉回血")[:80]
        self.state["updated_at"] = ts
        self.save()
        try:
            from fish_home_bridge import sync_fish_home_sleep_async

            sync_fish_home_sleep_async(True)
        except Exception:
            pass
        return {
            "sleep_state": "sleeping",
            "sleep_until": until_ts,
            "wake_time": datetime.datetime.fromtimestamp(until_ts).strftime("%m-%d %H:%M"),
            "reason": self.state["sleep_reason"],
        }

    def wake_up(self, reason: str = "醒来恢复活跃") -> Dict[str, Any]:
        """结束真睡眠模式，恢复日常清醒节奏。"""
        ts = _now_ts()
        self.state["sleep_state"] = "awake"
        self.state["sleep_until"] = 0.0
        self.state["sleep_reason"] = ""
        self.state["updated_at"] = ts
        self.save()
        try:
            from fish_home_bridge import sync_fish_home_sleep_async

            sync_fish_home_sleep_async(False)
        except Exception:
            pass
        return {"sleep_state": "awake", "reason": reason}

    def is_asleep(self, now: Optional[float] = None) -> Tuple[bool, str]:
        """判断当前是否处于休眠/真睡眠态（自动检查 sleep_until 到点苏醒）。"""
        ts = now if now is not None else _now_ts()
        prefs = self.prefs()
        if self.state.get("sleep_state") == "sleeping":
            until_ts = float(self.state.get("sleep_until") or 0.0)
            if until_ts > 0 and ts >= until_ts:
                self.state["sleep_state"] = "awake"
                self.state["sleep_until"] = 0.0
                self.state["sleep_reason"] = ""
                self.state["updated_at"] = ts
                self.save()
            else:
                wake_str = (
                    datetime.datetime.fromtimestamp(until_ts).strftime("%H:%M") if until_ts > 0 else "自然醒"
                )
                return True, f"真睡眠回血中（预计 {wake_str} 醒，{self.state.get('sleep_reason') or '休眠'}）"
        hour = datetime.datetime.fromtimestamp(ts).hour
        if _is_quiet_hour(hour, prefs):
            q_s = int(prefs.get("quiet_start_hour", 1))
            q_e = int(prefs.get("quiet_end_hour", 8))
            return True, f"夜间静音休眠时段（{q_s:02d}:00~{q_e:02d}:00）"
        return False, ""

    def note_master_activity(self, now: Optional[float] = None) -> None:
        """记录主人最近一次在私聊或群聊出现的活跃时间（不触发 save 轰炸，仅轻量落盘）。"""
        ts = now if now is not None else _now_ts()
        prev = float(self.state.get("last_master_seen_at") or 0.0)
        self.state["last_master_seen_at"] = ts
        if ts - prev >= 15.0:
            self.save()

    def get_quiet_status_line(self, now: Optional[float] = None) -> str:
        """向小脑与主模型明确透传主人自设静音时段、真睡眠状态与近期活跃度，避免模型按人类常规作息自行脑补“太晚了怕打扰”。"""
        ts = now if now is not None else _now_ts()
        prefs = self.prefs()
        q_start = int(prefs.get("quiet_start_hour", 1))
        q_end = int(prefs.get("quiet_end_hour", 8))
        asleep, sleep_desc = self.is_asleep(ts)
        last_seen = max(
            float(self.state.get("last_master_seen_at") or 0.0),
            float(self.state.get("last_master_chat_at") or 0.0),
        )
        seen_min = int(max(0, (ts - last_seen) // 60)) if last_seen > 0 else 999
        if seen_min <= 2:
            seen_desc = "刚刚还在 QQ 活跃"
        elif seen_min < 60:
            seen_desc = f"约 {seen_min} 分钟前还在 QQ 活跃"
        elif seen_min < 240:
            seen_desc = f"约 {seen_min // 60} 小时 {seen_min % 60} 分钟前活跃过"
        else:
            seen_desc = "已有一段时间没发消息"
        if asleep:
            return (
                f"作息门控：当前处于{sleep_desc}，"
                f"暂不主动发 QQ 弹窗，安心休息回血即可（主人状态：{seen_desc}）。"
            )
        return (
            f"作息门控：当前不在静音时段（静音时段为 {q_start:02d}:00~{q_end:02d}:00；上次与老大互动：{seen_desc}）。"
            "注意：不在静音时段只表示「允许在真有值得分享的新内容时发消息」，绝不要仅仅因为老大刚在线就硬找借口戳他，没新鲜事就安静待着。"
        )

    def _apply_energy_delta(self, delta: float, is_task: bool = False) -> float:
        """应用精力增减，并在精力低于 45 时对非正事消耗自动施加 50% 弹性缓冲，防止断崖崩盘。"""
        cur_e = float(self.state.get("energy", 75.0))
        d = float(delta)
        if d < 0.0 and cur_e < 45.0 and not is_task:
            d *= 0.5
        new_e = round(_clamp(cur_e + d, 5.0, 100.0), 2)
        self.state["energy"] = new_e
        return new_e

    @staticmethod
    def _circadian_energy_profile(ts: float, prefs: Dict[str, Any]) -> Tuple[float, float, float]:
        """双进程生物钟基线：(目标水位, 低于目标时回弹速度/分, 高于目标时自然微降速度/分)。"""
        dt = datetime.datetime.fromtimestamp(ts)
        hour_f = dt.hour + dt.minute / 60.0
        q_start = float(int(prefs.get("quiet_start_hour", 1)))
        q_end = float(int(prefs.get("quiet_end_hour", 8)))
        hours_since_wake = (hour_f - q_end) % 24.0
        hours_to_sleep = (q_start - hour_f) % 24.0

        # 睡前 2.5 小时渐困窗：从 74 平滑落到 42，自然引出写日记和困意
        if 0.0 < hours_to_sleep <= 2.5:
            target = round(42.0 + (hours_to_sleep / 2.5) * 32.0, 1)
            return target, 0.10, 0.12
        # 午后微倦窗 (13:30 ~ 15:00)：略微犯懒但不崩盘
        if 13.5 <= hour_f < 15.0:
            return 72.0, 0.20, 0.08
        # 清晨 ~ 上午黄金活力段（醒后 0~5 小时）
        if 0.0 <= hours_since_wake < 5.0:
            return 92.0, 0.35, 0.01
        # 下午 ~ 晚间黄金段
        return 85.0, 0.28, 0.02

    def _maybe_apply_meal_boost(self, ts: float, asleep: bool, persist: bool) -> None:
        """清醒态每日三餐饭点自动干饭补能 (+10 精力)，并联动鱼鱼窝今日菜谱、菜地顺手收获与厨房做饭闭环。"""
        if asleep or not persist:
            return
        dt = datetime.datetime.fromtimestamp(ts)
        hm = dt.hour * 60 + dt.minute
        today = dt.strftime("%Y-%m-%d")
        meal_slots = (
            ("breakfast", 8 * 60 + 15, 9 * 60 + 30, "早上干了一碗热乎乎的白饭配小菜，元气直接拉满！"),
            ("lunch", 12 * 60, 13 * 60 + 15, "中午准点干了一大碗白饭，尾巴瞬间又有劲晃起来了！"),
            ("dinner", 18 * 60 + 15, 19 * 60 + 30, "晚饭炫完满满一碗白饭，晚上还能精神抖擞陪老大折腾。"),
        )
        for slot_key, lo_m, hi_m, note_txt in meal_slots:
            tag = f"{today}_{slot_key}"
            if lo_m <= hm <= hi_m and self.state.get("last_meal_tag") != tag:
                self.state["last_meal_tag"] = tag
                self._apply_energy_delta(+10.0)
                self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.2)) + 0.05, -0.25, 0.92), 3)
                try:
                    self.emotion.push_self_emotion(
                        "happy", 0.48, f"刚干完一碗热乎乎的白饭（{slot_key}）", source="meal_boost", half_life_min=26.0, now=ts
                    )
                except Exception:
                    pass
                # 联动鱼鱼窝：查今日菜谱 + 若有成熟作物顺手收菜 + 厨房开火做饭 + 同步饱腹度到 96！
                dish_extra = ""
                try:
                    from fish_home_bridge import FishHomeBridge, sync_fish_home_vitals_async

                    fb = FishHomeBridge(self.memory_home)
                    if fb.get_room_health(timeout=1.0).get("running"):
                        st_fh = fb.get_status()
                        dish_name = str((st_fh.get("todayDish") or {}).get("name") or "").strip()
                        ready_cnt = int((st_fh.get("farm") or {}).get("ready") or 0)
                        if ready_cnt > 0:
                            fb.farm_op("harvest")
                            dish_extra += f"（顺手收了院子里 {ready_cnt} 格熟菜）"
                        if dish_name:
                            dish_extra += f"（按鱼鱼窝今日菜谱做了道「{dish_name}」配白饭！）"
                        fb.activity_op("cook")
                        sync_fish_home_vitals_async(energy=float(self.state.get("energy", 85.0)), satiety=96.0, force=True)
                except Exception:
                    pass
                full_note = (note_txt + dish_extra)[:240]
                notes = list(self.state.get("mind_notes") or [])
                notes.append(
                    {
                        "id": f"mn_{int(ts * 1000) % 100000000}",
                        "ts": int(ts),
                        "time": dt.strftime("%m-%d %H:%M:%S"),
                        "source_type": "meal_boost",
                        "source_detail": f"干饭做菜（{slot_key}）",
                        "inner_note": full_note,
                        "mood_shift": "happy",
                        "thought_added": "",
                        "interest_added": "",
                        "woke_main": False,
                        "share_urge": None,
                        "share_threshold": self.get_share_threshold(),
                    }
                )
                self.state["mind_notes"] = notes[-35:]
                break

    def record_recent_activity(self, kind: str, summary: str, now: Optional[float] = None) -> None:
        """记录刚完成的自主活动并反哺生理/情绪状态（区分放松回血、娱乐轻耗与深度动脑）。"""
        ts = now if now is not None else _now_ts()
        clean_sum = re.sub(r"\s+", " ", str(summary or "")).strip()[:80]
        if clean_sum:
            self.state["recent_activity_brief"] = {
                "ts": int(ts),
                "kind": kind,
                "summary": clean_sum,
            }
        is_cozy = kind in ("doodle", "diary", "bedtime_diary", "friend", "friend_card", "weekly_reflection")
        if is_cozy:
            e_delta = +1.2  # 画涂鸦、写手账、整理档案属于安静放松，微幅回血
            b_drop = 8.0
            v_gain = 0.08
            ar_delta = -0.04
        elif kind == "bili_watch":
            e_delta = -0.5  # 看 B 站短片是娱乐消遣，极轻耗能
            b_drop = 12.0
            v_gain = 0.07
            ar_delta = 0.08
        elif kind == "github_read":
            e_delta = -0.8  # 后台静默翻 GitHub 不该把无聊度清零
            b_drop = 5.0
            v_gain = 0.04
            ar_delta = 0.04
        else:
            e_delta = -1.2  # 深度琢磨 / 写沙盒小玩具适度动脑
            b_drop = 12.0
            v_gain = 0.06
            ar_delta = 0.09
        self._apply_energy_delta(e_delta, is_task=False)
        self.state["boredom"] = round(_clamp(float(self.state.get("boredom", 20.0)) - b_drop, 0.0, 96.0), 2)
        self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.2)) + v_gain, -0.25, 0.92), 3)
        self.state["arousal"] = round(_clamp(float(self.state.get("arousal", 0.45)) + ar_delta, 0.1, 0.95), 3)
        try:
            if kind == "bili_watch" and clean_sum:
                self.emotion.push_self_emotion("amused", 0.42, clean_sum[:56], source="bili_watch", half_life_min=16.0, now=ts)
            elif kind in ("doodle", "toy") and clean_sum:
                self.emotion.push_self_emotion("happy", 0.45, clean_sum[:56], source=kind, half_life_min=24.0, now=ts)
        except Exception:
            pass
        self.save()

    def tick_state(self, now: Optional[float] = None, persist: bool = True) -> Dict[str, Any]:
        ts = now if now is not None else _now_ts()
        prev = float(self.state.get("updated_at") or ts)
        dt_min = max(0.0, min(720.0, (ts - prev) / 60.0))
        if dt_min < 0.05:
            return self.state

        prefs = self.prefs()
        asleep, _ = self.is_asleep(ts)

        # 双轨制真实生物钟精力模型：
        # - 睡眠 / 午休态：按 +0.48/min（约 +28.8/小时）快速回充至 100（午睡 35 分钟回 +17，夜睡 3.5 小时满血）；
        # - 清醒态：平滑追踪当前钟点的昼夜活力基线（早/上午 92、午后微倦 72、下午傍晚 85、睡前 2.5h 渐落至 42）。
        cur_e = float(self.state.get("energy", 78.0))
        if asleep:
            cur_e = min(100.0, cur_e + 0.48 * dt_min)
        else:
            target_e, rec_rate, drift_rate = self._circadian_energy_profile(ts, prefs)
            if cur_e < target_e:
                cur_e = min(target_e, cur_e + rec_rate * dt_min)
            elif cur_e > target_e:
                cur_e = max(target_e, cur_e - drift_rate * dt_min)
        self.state["energy"] = round(_clamp(cur_e, 5.0, 100.0), 2)

        # 清醒态饭点自动干饭补能 & 动态兴趣每小时平滑衰减
        self._maybe_apply_meal_boost(ts, asleep, persist)
        self.decay_dynamic_interests(ts)

        social_rec = (0.45 if asleep else 0.22) * dt_min
        cur_sb = float(self.state.get("social_battery", 76.0))
        self.state["social_battery"] = round(_clamp(cur_sb + social_rec, 5.0, 100.0), 2)

        # 唤醒度向基线平静回归
        cur_ar = float(self.state.get("arousal", 0.45))
        base_ar = 0.18 if asleep else 0.42
        self.state["arousal"] = round(cur_ar + (base_ar - cur_ar) * min(1.0, 0.035 * dt_min), 3)

        # 多情绪半衰期衰减、挂念度慢变量与总效价 valence 平滑自然回落（告别常年焊死在 0.92）
        try:
            self.emotion.tick(
                now=ts,
                asleep=asleep,
                last_master_chat_at=float(self.state.get("last_master_chat_at") or 0.0),
                persist=False,
            )
            emo_bias = self.emotion.net_valence_bias(now=ts)
        except Exception:
            emo_bias = 0.0
        cur_v = float(self.state.get("valence", 0.25))
        base_v = 0.18 if asleep else _clamp(0.24 + emo_bias, -0.35, 0.72)
        # 半衰期约 110 分钟的指数回归：开心/别扭都会留余韵，但不会焊死上限
        v_alpha = 1.0 - (0.5 ** (dt_min / 110.0))
        self.state["valence"] = round(_clamp(cur_v + (base_v - cur_v) * v_alpha, -0.55, 0.92), 3)

        # 远离聊天时无聊度在清醒态自然攀升，睡眠时归零放松
        since_user_min = max(0.0, (ts - float(self.state.get("last_user_chat_at") or ts)) / 60.0)
        cur_b = float(self.state.get("boredom", 18.0))
        if asleep:
            cur_b -= 0.45 * dt_min
        elif since_user_min > 4.0:
            cur_b += 1.15 * dt_min
        self.state["boredom"] = round(_clamp(cur_b, 0.0, 96.0), 2)

        # 清理超时未处理念头（超过 24 小时自然过期）
        thoughts = []
        for th in self.state.get("thoughts") or []:
            if not isinstance(th, dict):
                continue
            st = th.get("status", "waiting")
            created = float(th.get("created_at") or ts)
            if st in ("nascent", "waiting") and ts - created > 24 * 3600:
                th["status"] = "dropped"
            if st not in ("acted", "dropped") or (ts - created < 48 * 3600):
                thoughts.append(th)
        self.state["thoughts"] = thoughts[-12:]

        # 检查自主发言是否超 35 分钟未获回复（分渠道反馈学习 + 温和退避，绝不动摇对主人爱意）
        ledger = self.state.get("reflection_ledger") or []
        changed_backoff = False
        for item in ledger:
            if isinstance(item, dict) and item.get("answered") is None:
                sent_at = float(item.get("ts") or ts)
                if ts - sent_at >= 35 * 60:
                    item["answered"] = False
                    item["note"] = "35分钟内未获回复，已微调该话题渠道偏好"
                    cur_mult = float(self.state.get("proactive_backoff_mult", 1.0))
                    self.state["proactive_backoff_mult"] = round(min(4.0, cur_mult * 1.45), 2)
                    self.update_channel_feedback(str(item.get("mode") or "idle_check"), answered=False)
                    changed_backoff = True
        if changed_backoff:
            self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.2)) - 0.04, -0.25, 0.9), 3)
        # 永远锁定对主人的好感根基：绝不掉下 92.0
        self.state["affection_to_master"] = round(
            _clamp(float(self.state.get("affection_to_master", 98.0)), 92.0, 100.0), 2
        )

        # 每 30 分钟采样一个生理状态快照（同步写入 SQLite vitals_log 索引表 + 保留 48 点内存缓存）
        tel = self._ensure_telemetry(ts)
        vs = list(tel.get("vitals_series") or [])
        last_vts = float(vs[-1].get("ts") or 0) if (vs and isinstance(vs[-1], dict)) else 0.0
        if ts - last_vts >= 30 * 60:
            t_str = datetime.datetime.fromtimestamp(ts).strftime("%H:%M")
            pt_e = round(float(self.state.get("energy", 75.0)), 1)
            pt_s = round(float(self.state.get("social_battery", 75.0)), 1)
            pt_b = round(float(self.state.get("boredom", 20.0)), 1)
            pt_v = round(float(self.state.get("valence", 0.2)), 2)
            pt_a = round(float(self.state.get("arousal", 0.45)), 3)
            vs.append(
                {
                    "ts": int(ts),
                    "time": t_str,
                    "energy": pt_e,
                    "social": pt_s,
                    "boredom": pt_b,
                    "valence": pt_v,
                    "asleep": bool(asleep),
                }
            )
            tel["vitals_series"] = vs[-48:]
            if persist:
                try:
                    self.db.append_vital(int(ts), t_str, pt_e, pt_s, pt_b, pt_v, pt_a, bool(asleep))
                except Exception:
                    pass

        self.state["updated_at"] = ts
        if persist:
            self.save()

        return self.state

    def mood_label(self, *, user_id: str = "", is_master: bool = True) -> str:
        asleep, _ = self.is_asleep()
        if asleep and self.state.get("sleep_state") == "sleeping":
            return "呼呼大睡回血中"
        try:
            v2_lbl = self.emotion.get_mood_label(user_id=user_id, is_master=is_master)
            if v2_lbl:
                return v2_lbl
        except Exception:
            pass
        e = float(self.state.get("energy", 75.0))
        v = float(self.state.get("valence", 0.2))
        b = float(self.state.get("boredom", 20.0))
        if e < 28:
            return "很困犯懒"
        if v < -0.25:
            return "有点小别扭"
        if b > 65:
            return "闲得发慌"
        if v > 0.45 and e > 60:
            return "心情很不错"
        if e < 48:
            return "略微提不起劲"
        return "平静自在"

    def build_timeline_header(
        self,
        is_master: bool,
        msg_type: str,
        now: Optional[float] = None,
        last_channel_ts: Optional[float] = None,
        user_id: str = "",
        include_mood_when_calm: bool = False,
    ) -> str:
        ts = now if now is not None else _now_ts()
        dt_str = datetime.datetime.fromtimestamp(ts).strftime("%H:%M")
        ref_ts = last_channel_ts if last_channel_ts else float(
            self.state.get("last_master_chat_at" if is_master else "last_user_chat_at") or ts
        )
        gap_sec = max(0, int(ts - ref_ts)) if ref_ts > 0 else 0
        if gap_sec < 90:
            gap_str = "刚聊过"
        elif gap_sec < 3600:
            gap_str = f"距上轮 {gap_sec // 60}分钟"
        else:
            gap_str = f"距上轮 {gap_sec // 3600}小时{(gap_sec % 3600) // 60}分"
        e = int(round(float(self.state.get("energy", 75.0))))
        extra_parts: List[str] = []
        brief = self.state.get("recent_activity_brief")
        if isinstance(brief, dict) and brief.get("summary"):
            age_s = max(0, int(ts - float(brief.get("ts") or ts)))
            if age_s < 900:
                ago = "刚才" if age_s < 180 else f"{age_s // 60}分钟前"
                extra_parts.append(f"{ago}刚做了：{str(brief['summary'])[:42]}")
        pet_brief = format_pet_sense_brief(self.memory_home, now=ts)
        if pet_brief:
            extra_parts.append(pet_brief)
        cabin_brief = format_cabin_brief(self.memory_home, now=ts)
        if cabin_brief:
            extra_parts.append(cabin_brief)
        tail = ("｜" + "｜".join(extra_parts)) if extra_parts else ""
        # 平静时零注入心情标签（有明显情绪波澜或调用方显式要求时才写，杜绝模型强演心情）
        m_lbl = self.mood_label(user_id=user_id, is_master=is_master)
        mood_seg = f"｜心情 {m_lbl}" if (include_mood_when_calm or m_lbl != "平静自在") else ""
        return f"[现在 {dt_str}｜{gap_str}｜精力 {e}/100{mood_seg}{tail}]"

    # ==================== 情绪与关系 V2 便捷桥接接口 ====================

    def observe_incoming_emotion(
        self,
        *,
        user_id: str,
        display_name: str,
        is_master: bool,
        msg_type: str,
        channel_key: str,
        text: str,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        ts = now if now is not None else _now_ts()
        res = self.emotion.observe_incoming(
            user_id=user_id,
            display_name=display_name,
            is_master=is_master,
            msg_type=msg_type,
            channel_key=channel_key,
            text=text,
            now=ts,
            persist=True,
        )
        vd = float(res.get("valence_delta") or 0.0)
        if abs(vd) > 1e-4:
            floor_v = -0.35 if is_master else -0.15
            self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.25)) + vd, floor_v, 0.92), 3)
            self.state["affection_to_master"] = round(
                _clamp(float(self.state.get("affection_to_master", 98.0)), 92.0, 100.0), 2
            )
            self.save()
        return res

    def build_emotion_prompt_block(
        self,
        *,
        user_id: str = "",
        is_master: bool = True,
        msg_type: str = "private",
        tier: str = "casual",
        now: Optional[float] = None,
    ) -> str:
        return self.emotion.build_prompt_block(
            user_id=user_id,
            is_master=is_master,
            msg_type=msg_type,
            tier=tier,
            energy=float(self.state.get("energy", 75.0)),
            valence=float(self.state.get("valence", 0.25)),
            boredom=float(self.state.get("boredom", 20.0)),
            now=now,
        )

    def get_emotion_delivery_style(self, *, user_id: str = "", is_master: bool = True, now: Optional[float] = None) -> Dict[str, Any]:
        return self.emotion.get_delivery_style(user_id=user_id, is_master=is_master, now=now)

    def check_reconcile_candidate(self, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        ts = now if now is not None else _now_ts()
        asleep, _ = self.is_asleep(ts)
        prefs = self.prefs()
        hour = datetime.datetime.fromtimestamp(ts).hour
        in_quiet = _is_quiet_hour(hour, prefs)
        return self.emotion.check_reconcile_candidate(
            now=ts,
            asleep=asleep,
            in_quiet_hours=in_quiet,
            last_master_chat_at=float(self.state.get("last_master_chat_at") or 0.0),
        )

    def note_reconcile_sent(self, user_id: str, now: Optional[float] = None) -> None:
        self.emotion.note_reconcile_sent(user_id=user_id, now=now)

    def get_emotion_echoes_text(self, limit: int = 3) -> str:
        return self.emotion.get_daily_echoes_text(limit=limit)

    def get_emotion_snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        return self.emotion.get_snapshot(now=now)

    def is_quiet_hours(self, now_dt: Optional[Any] = None, *, urgent: bool = False) -> bool:
        return is_quiet_hours(now_dt=now_dt, memory_home=self.memory_home, urgent=urgent)

    def to_qq_online_status(self, now: Optional[float] = None) -> Dict[str, Any]:
        return map_life_state_to_qq_online_status(state=self.state, memory_home=self.memory_home, now=now)

    def diagnose_proactive_state(self, *, now: Optional[float] = None, max_unanswered: int = 2) -> Dict[str, Any]:
        return diagnose_proactive_state(
            memory_home=self.memory_home,
            now=now,
            max_unanswered=max_unanswered,
            cfg=self.cfg,
        )

    def _embed_bge_m3_text(self, text: str, timeout: float = 0.35) -> Optional[List[float]]:
        """可选零成本本机 Ollama bge-m3 向量提取（带内存缓存与离线冷却，绝不阻塞主流程）。"""
        global _OLLAMA_DEAD_UNTIL
        now = _now_ts()
        s = str(text or "").strip()[:240]
        if not s or not self.cfg.get("ollama_bge_enabled", True) or now < _OLLAMA_DEAD_UNTIL:
            return None
        with _BGE_EMBED_CACHE_LOCK:
            cached_vec = _BGE_EMBED_CACHE.get(s)
            if cached_vec is not None:
                _BGE_EMBED_CACHE.move_to_end(s)
                return cached_vec
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/embed",
                data=json.dumps({"model": "bge-m3", "input": [s]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=max(timeout, 0.8)) as resp:
                obj = json.loads(resp.read().decode("utf-8"))
            embs = obj.get("embeddings")
            vec = embs[0] if isinstance(embs, list) and embs else obj.get("embedding")
            if isinstance(vec, list) and vec:
                with _BGE_EMBED_CACHE_LOCK:
                    _BGE_EMBED_CACHE[s] = vec
                    _BGE_EMBED_CACHE.move_to_end(s)
                    while len(_BGE_EMBED_CACHE) > 256:
                        _BGE_EMBED_CACHE.popitem(last=False)
                return vec
        except Exception:
            _OLLAMA_DEAD_UNTIL = now + 30.0
        return None

    def _pair_bge_cosine(self, text_a: str, text_b: str) -> Optional[float]:
        """计算两条短文本的可选本机 bge-m3 余弦相似度；Ollama 离线时直接秒返 None。"""
        va = self._embed_bge_m3_text(text_a, timeout=0.30)
        if not va:
            return None
        vb = self._embed_bge_m3_text(text_b, timeout=0.30)
        if not vb or len(va) != len(vb):
            return None
        dot = sum(a * b for a, b in zip(va, vb))
        na = math.sqrt(sum(a * a for a in va))
        nb = math.sqrt(sum(b * b for b in vb))
        if na <= 0 or nb <= 0:
            return None
        return dot / (na * nb)

    def _cosine_bge_m3(self, text: str) -> Optional[float]:
        """可选零成本本机 Ollama bge-m3 兴趣余弦相似度（响应 <0.35s 才采纳，离线秒跳过）。"""
        anchors = [str(x) for x in (self.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS)[:20] if x]
        if not anchors:
            return None
        anchor_text = "、".join(anchors)
        return self._pair_bge_cosine(text[:240], f"小汐感兴趣的话题：{anchor_text}")

    def _strip_media_tags(self, text: str) -> str:
        s = re.sub(r"（@了你）|\[图片:[^\]]+\]|\[合并转发记录:[^\]]+\]|\[语音[^\]]*\]", "", text or "")
        return re.sub(r"\s+", " ", s).strip()

    def _is_casual_video_share(self, raw_text: str, extra_ctx: str) -> bool:
        """判断是否是老大随手分享过来一起看的视频（无明确总结/分析/干活指令），避免误判成严肃汇报 task 档。"""
        raw = str(raw_text or "")
        ctx = str(extra_ctx or "")
        has_video = (
            any(tag in ctx for tag in ("[B站视频资料", "[YouTube视频资料", "[QQ视频资料"))
            or bool(re.search(r"(b23\.tv|bilibili\.com/video|youtu\.be|youtube\.com/watch|\[视频)", raw, re.IGNORECASE))
        )
        if not has_video:
            return False
        # 去掉分享卡片与 URL 后，检查主人有没有明确下达任务/总结指令
        user_note = re.sub(r"\[分享卡片:[^\]]*\]|\[视频[^\]]*\]|https?://\S+", "", raw).strip()
        if user_note and re.search(
            r"(总结|概括|提炼|分析|翻译|帮我|查一下|搜一下|提取|扒一下|写个|修一下|排查|报错|代码|脚本|配置|讲了什么|讲的啥)",
            user_note,
            re.IGNORECASE,
        ):
            return False
        return True

    def _is_task_or_serious(self, raw_text: str, extra_ctx: str) -> bool:
        t = self._strip_media_tags(raw_text)
        if not t:
            return False
        if "```" in t or len(t) >= 95:
            return True
        if "[合并转发" in (extra_ctx or "") or "[收到图片已暂存" in (extra_ctx or ""):
            if len(t) >= 18 or _TASK_PATTERNS.search(t):
                return True
        if _TASK_PATTERNS.search(t):
            return True
        # 只有较长且明确的提问（>=24字）才归入正事档；日常 10 来字的闲聊问句（如“你在干嘛呢？”）走普通闲聊档
        if ("?" in t or "？" in t) and len(t) >= 24:
            return True
        return False

    def _clean_len(self, text: str) -> str:
        return re.sub(r"\s+", "", self._strip_media_tags(text)).strip()

    async def evaluate_reply_tier(
        self,
        raw_text: str,
        extra_ctx: str,
        msg_type: str,
        is_master: bool,
        sender_is_bot: bool,
        agy_bin: str = "",
        gate_model: str = "gemini-3.8-flash-low",
        cwd: str = "",
        proc_env: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """判断这轮消息的回复意愿档位（task / silent / perfunctory / casual / engaged）。"""
        now = _now_ts()
        self.tick_state(now)
        prefs = self.prefs()
        clean = self._clean_len(raw_text)
        timeline = self.build_timeline_header(is_master=is_master, msg_type=msg_type, now=now)

        # 0.5 随手分享视频一起看：走高情感互动 engaged 陪看片档，不走冷冰冰的 task 汇报总结档
        if self._is_casual_video_share(raw_text, extra_ctx):
            self.state["consecutive_perfunctory"] = 0
            return {
                "tier": "engaged",
                "interest": 0.92,
                "reason": "分享视频陪看互动",
                "timeline_header": timeline,
                "instruction": (
                    f"{timeline}\n"
                    "[回复档位：陪老大一起看视频] 对方发视频是想跟你一起看、聊真实情绪或顺着带入自己玩梗的（他自己早就看过了！）。\n"
                    "务必先真看画面与原声，但严禁从头到尾复述剧情做观后总结！像贴在身边一起看完一样顺着视频真实氛围自然反应（甜的/跟大肥鱼有关的就害羞心动或撒娇、逗你的就入戏接招、好笑的只顺嘴接 1 个最戳你的点），绝不要逢片就套“哈哈哈这视频太好笑了吧”。"
                ),
            }

        # 1. 正事 / 技术请求 / 图片求助：100% 认真靠谱，绝不敷衍
        if self._is_task_or_serious(raw_text, extra_ctx):
            self.state["consecutive_perfunctory"] = 0
            return {
                "tier": "task",
                "interest": 0.90,
                "reason": "正事/明确提问/任务请求",
                "timeline_header": timeline,
                "instruction": (
                    f"{timeline}\n"
                    "[回复档位：认真靠谱·精炼版] 对方在找你办正事或认真提问，100% 诚实可靠、直入主题先给结论；"
                    "能 2~3 句说清就绝不写小作文，只有对方明确要求详细展开时才多写。"
                ),
            }

        # 2. 连续敷衍后的“反差破防”保护：连着冷淡两轮且主人/熟人追问，拉回来切换态度
        consec_p = int(self.state.get("consecutive_perfunctory", 0))
        if consec_p >= 2 and (_PUSHBACK_RE.search(clean) or "拍了拍" in raw_text):
            self.state["consecutive_perfunctory"] = 0
            self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.2)) + 0.12, -0.8, 0.9), 3)
            self.save()

            return {
                "tier": "casual",
                "interest": 0.72,
                "reason": "连续短回后被追问/戳一戳，软下来认真搭腔",
                "timeline_header": timeline,
                "instruction": (
                    f"{timeline}\n"
                    "[回复档位：软下来认真搭腔] 刚才回得太短太犯懒啦，现在对方来戳或追问你了；"
                    "顺势软软地应一声，带点不好意思的小可爱劲，认真陪着聊两句。"
                ),
            }

        # 3. 兴趣分计算：关键词锚点 + 可选 bge-m3 向量 + 生理状态
        anchors = [str(a).lower() for a in (self.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS)]
        low = clean.lower()
        anchor_hits = sum(1 for a in anchors if a and a in low)

        energy = float(self.state.get("energy", 75.0))
        sb = float(self.state.get("social_battery", 75.0))
        arousal = float(self.state.get("arousal", 0.45))
        eagerness = float(prefs.get("chat_eagerness", 0.62))
        p_bias = float(prefs.get("perfunctory_bias", 0.45))

        is_banter_spark = bool(
            re.search(
                r"(滚|妈的|尼玛|操你|草你|我草|卧槽|傻逼|sb|智障|蠢|废物|垃圾|闭嘴|少废话|抽死|抽不死|咬死|打死|欠抽|欠打|欠调教|放屁|屁话|有病|神经|装|比话|唐|逆天|耍鱼|笑死|草)",
                low,
                re.IGNORECASE,
            )
        )
        is_water = (not is_banter_spark) and (
            (low in _WATER_TOKENS)
            or (
                len(clean) <= (2 if (is_master and msg_type == "private") else 4)
                and anchor_hits == 0
                and "?" not in clean
                and "？" not in clean
            )
        )
        interest = 0.42 + (eagerness - 0.5) * 0.25 + (energy - 60.0) * 0.003
        if is_banter_spark:
            interest += 0.20

        if is_master:
            interest += 0.10
            if msg_type == "private":
                interest += 0.06  # 偏心主人：私聊免疫群聊低电量与外界烦躁
        elif msg_type == "group" and sb < 38.0:
            interest -= min(0.22, (38.0 - sb) * 0.008)  # 社交电量低时在群里明显想潜水少插嘴
        if arousal >= 0.68:
            interest += 0.08
        elif arousal <= 0.30 and energy < 45.0:
            interest -= 0.07
        if sender_is_bot:
            interest -= 0.12
        if anchor_hits > 0:
            interest += min(0.35, 0.20 * anchor_hits)
        if is_water:
            interest -= 0.31 + (p_bias - 0.4) * 0.25
        elif len(clean) >= 24:
            interest += 0.14
        elif len(clean) >= 14:
            interest += 0.10

        # 若本机 bge-m3 在线，快速做一次语义余弦辅助校准
        if clean and len(clean) >= 5:
            cos_sim = await asyncio.to_thread(self._cosine_bge_m3, clean)
            if cos_sim is not None:
                if cos_sim >= 0.60:
                    interest += 0.16
                elif cos_sim <= 0.36:
                    interest -= 0.10

        hour = datetime.datetime.fromtimestamp(now).hour
        if _is_quiet_hour(hour, prefs):
            interest -= 0.14

        # 对于处于模糊区间 (0.30 ~ 0.62) 的群聊非单字消息，可选走 gate_model 微调兴趣度；
        # 主人私聊默认关闭 CLI 兴趣打分（仅用 <50ms 的 bge-m3 + 规则），消除每轮 10~12 秒的额外冷启动延迟！
        allow_llm_interest = (
            bool(self.cfg.get("private_interest_llm_gate_enabled", False))
            if (is_master and msg_type == "private")
            else bool(self.cfg.get("interest_llm_gate_enabled", True))
        )
        has_gate_engine = bool(agy_bin) or str(self.cfg.get("backend") or "").strip().lower() in ("gemini_api", "gemini", "api")
        if (
            allow_llm_interest
            and has_gate_engine
            and not is_water
            and 6 <= len(clean) <= 45
            and 0.30 <= interest <= 0.62
        ):
            llm_tier = await self._quick_interest_score(
                agy_bin, gate_model, clean, msg_type, is_master, cwd, proc_env=proc_env
            )
            if llm_tier == "LOW":
                interest -= 0.18
            elif llm_tier == "HIGH":
                interest += 0.22

        interest = round(_clamp(interest, 0.0, 1.0), 3)

        # 4. 按档位分流（注意私聊及被直接 @/引用 时不轻易 silent，改走极简敷衍档）
        direct_hit = ("（@了你）" in (raw_text or "")) or ("引用了 小汐" in (extra_ctx or ""))
        if (
            msg_type == "group"
            and not is_master
            and not direct_hit
            and (sb < 22 or (interest < 0.24 and p_bias >= 0.5))
        ):
            return {
                "tier": "silent",
                "interest": interest,
                "reason": f"群聊低电量/低兴趣({interest})",
                "timeline_header": timeline,
                "instruction": f"{timeline}\n[当前状态：懒得插嘴] 这句没必要接，直接输出 [SILENT]。",
            }

        perfunctory_thresh = 0.40 + (p_bias - 0.45) * 0.25
        if interest <= perfunctory_thresh or (is_water and energy < 65 and anchor_hits == 0):
            # 保护：不要连着超过 3 轮无限纯敷衍主人
            if is_master and consec_p >= 3:
                tier = "casual"
                reason = f"已连敷衍 {consec_p} 轮，略微拉回正常随口聊({interest})"
            else:
                tier = "perfunctory"
                reason = f"低兴趣/犯懒/水话({interest} <= {perfunctory_thresh:.2f})"
        elif interest >= 0.88 and energy >= 45 and (anchor_hits > 0 or len(clean) >= 35):
            tier = "engaged"
            reason = f"兴趣拉满/命中话题({interest})"
        else:
            tier = "casual"
            reason = f"正常随口聊({interest})"

        if tier == "perfunctory":
            instr = f"{timeline}\n[状态：犯懒] 随手简短回一小句或丢张表情包就行。"
        elif tier == "engaged":
            instr = f"{timeline}\n[状态：兴致挺高] 聊到感兴趣的话题了，顺着聊痛快，别端着。"
        else:
            instr = f"{timeline}\n[状态：日常闲聊] 像真人在 QQ 随手回一两句，松弛自然，不用写小作文。"

        return {
            "tier": tier,
            "interest": interest,
            "reason": reason,
            "timeline_header": timeline,
            "instruction": instr,
        }

    async def _run_agy_gate_prompt(
        self,
        agy_bin: str,
        model: str,
        prompt: str,
        cwd: str,
        timeout_sec: float,
        proc_env: Optional[Dict[str, str]] = None,
        expect_json: bool = False,
    ) -> str:
        """统一经 gate_router 调度小脑：优先直连 HTTP API / 本机 Ollama，离线自动回退限流 agy CLI。"""
        res = await run_fast_gate(
            prompt=prompt,
            cfg=self.cfg,
            agy_bin=agy_bin,
            agy_model=model,
            cwd=cwd,
            timeout_sec=timeout_sec,
            proc_env=proc_env,
            expect_json=expect_json,
        )
        self._last_gate_error = str(res.get("error") or "")[:120]
        self._last_gate_backend = str(res.get("backend") or "agy_cli")
        self.record_telemetry(
            "gate",
            ok=bool(res.get("ok")),
            latency_ms=float(res.get("latency_ms") or 0.0),
            backend=self._last_gate_backend,
        )
        try:
            from usage_telemetry import record_usage

            txt_out = str(res.get("text") or "").strip()
            is_sil = (txt_out.upper() in ("NO", "SKIP", "SILENT")) or ('"wake_main": false' in txt_out.lower()) or ('"wake_main":false' in txt_out.lower())
            record_usage(
                memory_home=self.memory_home,
                source="gate_subconscious",
                backend=self._last_gate_backend,
                model=str(res.get("model") or model),
                ok=bool(res.get("ok")),
                is_silent=is_sil,
                latency_ms=float(res.get("latency_ms") or 0.0),
                usage=res.get("usage") if isinstance(res.get("usage"), dict) else None,
                prompt_text=prompt,
                reply_text=txt_out,
                note="subconscious_gate",
            )
        except Exception:
            pass
        return str(res.get("text") or "").strip()

    async def _quick_interest_score(
        self,
        agy_bin: str,
        model: str,
        clean_text: str,
        msg_type: str,
        is_master: bool,
        cwd: str,
        proc_env: Optional[Dict[str, str]] = None,
    ) -> str:
        anchors_str = "、".join((self.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS)[:14])
        prompt = (
            "你是数字生命「小汐（虎鲸娘，刀子嘴豆腐心）」的兴趣直觉滤网，只需判断她现在看这句话有没有聊天兴致。\n"
            f"小汐常见兴趣：{anchors_str}；当前精力 {int(self.state.get('energy', 75))}/100。\n"
            f"消息来源：{'私聊主人' if is_master and msg_type == 'private' else '群聊'}\n"
            f"消息内容：{clean_text[:120]}\n\n"
            "输出规则（只输出一个词）：\n"
            "- LOW：纯无聊寒暄/没营养/懒得搭理，适合只回1~6字敷衍或表情包\n"
            "- MID：普通随口聊一两句\n"
            "- HIGH：戳中兴趣、好玩吐槽或值得展开多聊\n"
            "判定（LOW / MID / HIGH）："
        )
        ans = (await self._run_agy_gate_prompt(agy_bin, model, prompt, cwd, 18.0, proc_env=proc_env)).upper()
        if "HIGH" in ans:
            return "HIGH"
        if "LOW" in ans:
            return "LOW"
        return "MID"

    def record_interaction_outcome(
        self,
        is_master: bool,
        msg_type: str,
        tier: str,
        reply_text: str,
        raw_user_text: str = "",
        now: Optional[float] = None,
    ) -> None:
        ts = now if now is not None else _now_ts()
        self.state["last_user_chat_at"] = ts
        self.state["last_bot_reply_at"] = ts
        if is_master:
            self.state["last_master_chat_at"] = ts
            self.state["unanswered_proactive"] = 0
            self.state["proactive_backoff_mult"] = 1.0
            # 和主人聊天只会巩固偏心与爱意底色（下限锁定 >= 92）
            cur_aff = float(self.state.get("affection_to_master", 98.0))
            self.state["affection_to_master"] = round(_clamp(cur_aff + 0.3, 92.0, 100.0), 2)
            for item in reversed(self.state.get("reflection_ledger") or []):
                if isinstance(item, dict) and item.get("answered") is None:
                    resp_s = int(max(0, ts - float(item.get("ts") or ts)))
                    item["answered"] = True
                    item["response_sec"] = resp_s
                    self.update_channel_feedback(str(item.get("mode") or "idle_check"), answered=True, response_sec=resp_s)
                    break
            # 若小汐处于手动真睡眠态且主人明确叫醒（或入睡后过了一阵又主动开启新聊天），自然切回清醒
            if self.state.get("sleep_state") == "sleeping":
                raw_low = (raw_user_text or "").lower()
                explicit_wake = any(k in raw_low for k in ("醒醒", "起床", "醒来", "早安", "早上好"))
                explicit_sleep = any(k in raw_low for k in ("晚安", "去睡", "睡觉", "休眠"))
                if explicit_wake and not explicit_sleep:
                    self.state["sleep_state"] = "awake"
                    self.state["sleep_until"] = 0.0
                    self.state["sleep_reason"] = ""

        if tier == "perfunctory" or (len(reply_text.strip()) <= 8 and "[IMAGE:" not in reply_text):
            self.state["consecutive_perfunctory"] = int(self.state.get("consecutive_perfunctory", 0)) + 1
        else:
            self.state["consecutive_perfunctory"] = 0

        # 轻重分档耗能 + 主人投喂/顺毛偏心充电（15分钟冷却）
        if tier == "task":
            e_delta = -1.8
        elif is_master and msg_type == "private":
            e_delta = -0.2 if tier == "perfunctory" else (-0.8 if tier == "engaged" else -0.4)
        else:
            e_delta = -0.5 if tier == "perfunctory" else -1.4
        self._apply_energy_delta(e_delta, is_task=(tier == "task"))

        # 主人私聊投喂白饭/顺毛/夸奖/辛苦了：偏心瞬间充电 +5 精力、+0.06 心情
        if is_master and _MASTER_BOOST_RE.search(raw_user_text or ""):
            last_boost = float(self.state.get("last_boost_at") or 0.0)
            if ts - last_boost >= 15 * 60:
                self.state["last_boost_at"] = ts
                self._apply_energy_delta(+5.0)
                self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.2)) + 0.06, -0.25, 0.92), 3)

        cur_sb = float(self.state.get("social_battery", 75.0))
        if is_master and msg_type == "private":
            sb_delta = 1.5 if tier != "perfunctory" else 0.0
        else:
            sb_delta = -2.5 if msg_type == "group" else -0.6
        self.state["social_battery"] = round(_clamp(cur_sb + sb_delta, 5.0, 100.0), 2)
        self.state["boredom"] = round(_clamp(float(self.state.get("boredom", 20.0)) - (12.0 if tier != "perfunctory" else 4.0), 0.0, 96.0), 2)

        if tier == "engaged":
            self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.2)) + 0.06, -0.25, 0.9), 3)
            self.state["arousal"] = round(_clamp(float(self.state.get("arousal", 0.4)) + 0.08, 0.1, 0.95), 3)
        elif tier == "casual":
            self.state["arousal"] = round(_clamp(float(self.state.get("arousal", 0.4)) + 0.02, 0.1, 0.95), 3)
        self.touch_interest_hits(f"{raw_user_text} {reply_text}", now=ts)
        self.save()

    # ==================== 分层兴趣演进引擎（核心永固 + 萌芽晋升 + 热度衰减） ====================

    @staticmethod
    def _normalize_interest_term(raw: str, force: bool = False) -> str:
        s = re.sub(r"[《》「」『』【】\[\]()（）\"'“”‘’#]", "", str(raw or "")).strip()
        s = re.sub(r"\s+", " ", s).strip()
        if not s or len(s) < 2:
            return ""
        if force:
            return s[:20]
        # 自动准入硬闸门：拒绝长句、多段空格标题、视频名、URL/标点碎片、纯数字、具体型号后缀
        if len(s) > 10 or " " in s or "与" in s or "和" in s or "的" in s or s.isdigit():
            return ""
        if re.search(r"[/\\:：?？!！,，。;；]|https?", s, re.IGNORECASE):
            return ""
        cjk_cnt = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
        if cjk_cnt > 6:
            return ""
        if _INTEREST_REJECT_RE.search(s):
            return ""
        return s

    @staticmethod
    def _terms_similar(a: str, b: str) -> bool:
        la, lb = a.lower().strip(), b.lower().strip()
        if not la or not lb:
            return False
        if la == lb or la in lb or lb in la:
            return True
        ta = {ch for ch in la if "\u4e00" <= ch <= "\u9fff"} | set(re.findall(r"[a-z0-9]+", la))
        tb = {ch for ch in lb if "\u4e00" <= ch <= "\u9fff"} | set(re.findall(r"[a-z0-9]+", lb))
        if len(ta) >= 2 and len(tb) >= 2:
            inter = len(ta & tb)
            if inter >= 2 and (inter / len(ta | tb)) >= 0.55:
                return True
        return False

    def _sync_interest_anchors(self) -> None:
        core = [str(x).strip() for x in (self.state.get("core_interests") or CORE_INTEREST_ANCHORS) if str(x).strip()]
        if not core:
            core = list(CORE_INTEREST_ANCHORS)
        self.state["core_interests"] = core
        dyns = [
            d for d in (self.state.get("dynamic_interests") or [])
            if isinstance(d, dict) and str(d.get("term") or "").strip()
        ]
        dyns.sort(key=lambda x: (float(x.get("heat") or 0.0), int(x.get("last_hit_at") or 0)), reverse=True)
        dyns = dyns[:MAX_DYNAMIC_INTERESTS]
        self.state["dynamic_interests"] = dyns
        merged: List[str] = list(core)
        core_low = {c.lower() for c in core}
        for d in dyns:
            t = str(d["term"]).strip()
            if t.lower() not in core_low:
                merged.append(t)
        self.state["interest_anchors"] = merged

    def propose_interest(
        self,
        raw_term: str,
        source: str = "auto",
        force: bool = False,
        now: Optional[float] = None,
    ) -> Tuple[str, str]:
        """分层兴趣准入：核心永固不顶掉；动态兴趣需萌芽命中 >= 2 次才晋升且封顶 10 个，相似词合并加热而非分裂。"""
        ts = int(now if now is not None else _now_ts())
        term = self._normalize_interest_term(raw_term, force=force)
        if not term:
            return "ignored", ""

        core = [str(x).strip() for x in (self.state.get("core_interests") or CORE_INTEREST_ANCHORS) if str(x).strip()]
        dyns = [d for d in (self.state.get("dynamic_interests") or []) if isinstance(d, dict) and d.get("term")]
        cands = [c for c in (self.state.get("interest_candidates") or []) if isinstance(c, dict) and c.get("term")]

        # 1. 命中核心底色：无需新增
        for c in core:
            if self._terms_similar(term, c):
                self._sync_interest_anchors()
                return "boosted_core", c

        # 2. 命中已有动态兴趣：直接加热续命，不分裂新词
        for d in dyns:
            if self._terms_similar(term, str(d["term"])):
                d["heat"] = round(min(1.0, float(d.get("heat") or 0.5) + 0.30), 2)
                d["hits"] = int(d.get("hits") or 1) + 1
                d["last_hit_at"] = ts
                self.state["dynamic_interests"] = dyns
                self._sync_interest_anchors()
                return "boosted_dynamic", str(d["term"])

        # 3. 主人手动 / CLI 强制加入：直接进入动态兴趣（高热）或核心
        if force:
            if source == "core":
                core.append(term)
                self.state["core_interests"] = core
            else:
                dyns.append({"term": term, "heat": 0.92, "hits": 2, "added_at": ts, "last_hit_at": ts})
                dyns.sort(key=lambda x: float(x.get("heat") or 0.0), reverse=True)
                self.state["dynamic_interests"] = dyns[:MAX_DYNAMIC_INTERESTS]
            self._sync_interest_anchors()
            return "promoted", term

        # 4. 自动发现：先入萌芽候选，7 天内在不同场合命中 >= 2 次才正式晋升为动态兴趣
        cands = [c for c in cands if (ts - int(c.get("last_seen") or 0)) <= 7 * 86400]
        matched = next((c for c in cands if self._terms_similar(term, str(c["term"]))), None)
        if matched:
            matched["hits"] = int(matched.get("hits") or 1) + 1
            matched["last_seen"] = ts
            if matched["hits"] >= 2:
                promoted_term = str(matched["term"])
                cands = [c for c in cands if c is not matched]
                dyns.append(
                    {"term": promoted_term, "heat": 0.72, "hits": matched["hits"], "added_at": ts, "last_hit_at": ts}
                )
                dyns.sort(key=lambda x: (float(x.get("heat") or 0.0), int(x.get("last_hit_at") or 0)), reverse=True)
                self.state["dynamic_interests"] = dyns[:MAX_DYNAMIC_INTERESTS]
                self.state["interest_candidates"] = cands[-MAX_INTEREST_CANDIDATES:]
                self._sync_interest_anchors()
                return "promoted", promoted_term
            self.state["interest_candidates"] = cands[-MAX_INTEREST_CANDIDATES:]
            return "candidate", str(matched["term"])

        cands.append({"term": term, "hits": 1, "last_seen": ts, "source": source})
        self.state["interest_candidates"] = cands[-MAX_INTEREST_CANDIDATES:]
        return "candidate", term

    def touch_interest_hits(self, text: str, now: Optional[float] = None) -> None:
        """聊天/看片自然提到某个动态兴趣时给它回温续命。"""
        low = str(text or "").lower()
        if not low:
            return
        ts = int(now if now is not None else _now_ts())
        dyns = self.state.get("dynamic_interests") or []
        changed = False
        for d in dyns:
            if isinstance(d, dict):
                t = str(d.get("term") or "").strip()
                if t and t.lower() in low:
                    d["heat"] = round(min(1.0, float(d.get("heat") or 0.5) + 0.14), 2)
                    d["hits"] = int(d.get("hits") or 1) + 1
                    d["last_hit_at"] = ts
                    changed = True
        if changed:
            self._sync_interest_anchors()

    def decay_dynamic_interests(self, ts: float) -> None:
        """每小时对动态近期兴趣执行温和热度衰减（约 -0.12/天），跌破 0.20 自动自然淡忘，绝不碰核心底色。"""
        last_d = float(self.state.get("last_interest_decay_at") or 0.0)
        if last_d > 0 and (ts - last_d) < 3600.0:
            return
        dt_days = max(0.0, min(7.0, (ts - last_d) / 86400.0)) if last_d > 0 else 0.0
        self.state["last_interest_decay_at"] = ts
        dyns = self.state.get("dynamic_interests") or []
        kept: List[Dict[str, Any]] = []
        for d in dyns:
            if not isinstance(d, dict) or not d.get("term"):
                continue
            h = float(d.get("heat") or 0.6) - 0.12 * dt_days
            if h >= 0.20:
                d["heat"] = round(_clamp(h, 0.20, 1.0), 2)
                kept.append(d)
        self.state["dynamic_interests"] = kept[:MAX_DYNAMIC_INTERESTS]
        cands = [
            c for c in (self.state.get("interest_candidates") or [])
            if isinstance(c, dict) and (ts - float(c.get("last_seen") or 0)) <= 7 * 86400
        ]
        self.state["interest_candidates"] = cands[-MAX_INTEREST_CANDIDATES:]
        self._sync_interest_anchors()

    def remove_interest(self, term: str) -> bool:
        target = str(term or "").strip()
        if not target:
            return False
        low = target.lower()
        core = [x for x in (self.state.get("core_interests") or []) if str(x).strip().lower() != low]
        dyns = [d for d in (self.state.get("dynamic_interests") or []) if not (isinstance(d, dict) and str(d.get("term") or "").strip().lower() == low)]
        cands = [c for c in (self.state.get("interest_candidates") or []) if not (isinstance(c, dict) and str(c.get("term") or "").strip().lower() == low)]
        changed = (
            len(core) != len(self.state.get("core_interests") or [])
            or len(dyns) != len(self.state.get("dynamic_interests") or [])
            or len(cands) != len(self.state.get("interest_candidates") or [])
        )
        if core:
            self.state["core_interests"] = core
        self.state["dynamic_interests"] = dyns
        self.state["interest_candidates"] = cands
        self._sync_interest_anchors()
        if changed:
            self.save()
        return changed


    def add_thought(
        self,
        text: str,
        source: str = "chat",
        delay_min: int = 30,
        weight: float = 0.6,
    ) -> Optional[Dict[str, Any]]:
        clean_txt = text.strip()[:200]
        if not clean_txt:
            return None

        # 旁观群聊吃瓜不再往正经念头账本里塞“围观后续”水念头
        if source == "mind:group_lurk":
            return None

        thoughts = list(self.state.get("thoughts") or [])
        active = [t for t in thoughts if isinstance(t, dict) and t.get("status") in ("nascent", "waiting")]

        # 统一主题相似度去重（显式实体防误判 + 去套话骨架 + 二元组 + 汉字集合）
        for ex in active:
            ex_txt = str(ex.get("text") or "")
            sim, _ = _topic_similarity(clean_txt, ex_txt)
            if sim >= 0.56:
                return None

        # 自动念头若已与现有未完成永久代办高度重合，直接把新角度合并进已有代办备注，避免念头到期后再生一条重复代办
        if source not in ("master_ui", "self"):
            matched_td = self._find_similar_open_todo(clean_txt, threshold=0.62)
            if matched_td is not None:
                _merge_todo_note(matched_td, clean_txt, "", _now_ts())
                self.save()
                return None

        # 非主人/手动添加时，活跃念头最多保留 4 条
        if source not in ("master_ui", "self") and len(active) >= 4:
            return None

        ts = _now_ts()
        th = {
            "id": f"th_{int(ts * 1000) % 100000000}_{uuid.uuid4().hex[:4]}",
            "text": clean_txt,
            "source": source,
            "status": "waiting",
            "created_at": ts,
            "due_at": ts + max(1, int(delay_min)) * 60,
            "weight": round(_clamp(weight, 0.1, 1.0), 2),
        }
        thoughts.append(th)
        self.state["thoughts"] = thoughts[-12:]
        self.save()

        return th

    def mark_thought(self, thought_id: str, status: str) -> bool:
        for th in self.state.get("thoughts") or []:
            if isinstance(th, dict) and th.get("id") == thought_id:
                th["status"] = status
                self.save()

                return True
        return False

    def evaluate_proactive_rules(
        self,
        max_unanswered: int,
        min_idle_sec: int,
        now: Optional[float] = None,
    ) -> Tuple[bool, str, List[Dict[str, Any]], str]:
        """第 1 级零费用纯规则检查：不再靠长时间冷却挡发言，主要看夜间时段、防刷屏微防抖与待办/琢磨进度。

        返回：(allow_qq_share, mode, due_thoughts, objective_trigger)
        mode: 'skip' | 'bedtime_diary' | 'thought_due' | 'deep_activity' | 'idle_check'
        """
        ts = now if now is not None else _now_ts()
        self.tick_state(ts)
        prefs = self.prefs()
        dt_now = datetime.datetime.fromtimestamp(ts)
        hour = dt_now.hour
        asleep, sleep_desc = self.is_asleep(ts)

        energy = float(self.state.get("energy", 75.0))
        boredom = float(self.state.get("boredom", 20.0))
        unanswered = int(self.state.get("unanswered_proactive", 0))
        # 仅保留极短防连发防抖（默认 2 分钟 = 120s），具体发不发由“分享阈值 share_urge >= share_threshold”决定
        micro_debounce_sec = max(60, int(prefs.get("proactive_cooldown_min", 2)) * 60)

        last_master = float(self.state.get("last_master_chat_at") or ts)
        last_pro = float(self.state.get("last_proactive_at") or 0.0)
        since_master = ts - last_master
        since_pro = ts - last_pro

        due_thoughts = [
            th
            for th in (self.state.get("thoughts") or [])
            if isinstance(th, dict) and th.get("status") in ("nascent", "waiting") and float(th.get("due_at") or 0) <= ts
        ]

        # 真睡眠或静音休眠时段：彻底安静回血，连到期念头也一并等睡醒再处理，绝不再半夜反复吵醒小脑
        if asleep:
            if not self.state.get("was_asleep"):
                self.state["was_asleep"] = True
                self.save()
            return False, "skip", [], sleep_desc

        # 刚刚从睡眠/夜间静音态自然苏醒：每天一次早安/醒来仪式（前提：距上次和主人聊已超过30分钟，避免打断正在进行的聊天）
        today_str = dt_now.strftime("%Y-%m-%d")
        if self.state.get("was_asleep"):
            self.state["was_asleep"] = False
            try:
                self.emotion.note_wakeup(now=ts, persist=True)
            except Exception:
                pass
            self.save()
            if (
                self.state.get("last_morning_greeting_date") != today_str
                and 6 <= hour <= 13
                and energy >= 55.0
                and since_master >= 1800
                and unanswered < max_unanswered
            ):
                return True, "morning_wakeup", due_thoughts, "刚刚睡醒迎来新的一天，可顺手看看天气与昨晚留下的线索"

        # 日终睡前手账检查（按“凌晨5点前算前一晚”+至少间隔14小时，确保跨越零点同一晚只写 1 篇）
        diary_day = (dt_now - datetime.timedelta(hours=5)).strftime("%Y-%m-%d")
        q_start = int(prefs.get("quiet_start_hour", 1))
        pre_sleep_h = (q_start - 1) % 24
        since_diary = ts - float(self.state.get("last_diary_at") or 0.0)
        if (
            self.state.get("last_diary_date") != diary_day
            and since_diary >= 14 * 3600
            and (hour == pre_sleep_h or hour == 23)
            and since_master >= 180
        ):
            return False, "bedtime_diary", due_thoughts, "快到睡前时段，适合写今日手账日记"

        # 白天长自由活动窗口判定（每 ~32 分钟空闲触发一次深度琢磨/GitHub精读/印象卡/涂鸦/沙盒玩具）
        since_deep = ts - float(self.state.get("last_deep_activity_at") or 0.0)
        has_ponder = any(
            isinstance(p, dict) and p.get("status") == "pending" for p in (self.state.get("ponder_queue") or [])
        )
        has_curiosity = bool(self.state.get("curiosity_queue"))
        can_qq = (
            not asleep
            and energy >= 22.0
            and unanswered < max_unanswered
            and since_pro >= micro_debounce_sec
            and since_master >= 90
        )
        if energy >= 40.0 and since_master >= 480 and (
            (has_ponder and since_deep >= 12 * 60)
            or (has_curiosity and since_deep >= 18 * 60)
            or (since_deep >= 35 * 60 and boredom >= 22.0)
        ):
            return can_qq, "deep_activity", due_thoughts, "进入空闲自由活动窗（可琢磨待想课题/读GitHub/整理印象/涂鸦）"

        if energy < 20.0:
            return False, "skip", [], "精力太低，继续休息回血"
        if unanswered >= max_unanswered:
            return False, "skip", [], f"已有 {unanswered} 条主动分享未回，暂且耐心等着不刷屏"
        # 若已有 1 条主动消息尚未被回复，像真人一样自然拉长间隔（至少 75 分钟），避免刚发完 15 分钟就连环催
        eff_debounce_sec = max(micro_debounce_sec, 75 * 60) if unanswered >= 1 else micro_debounce_sec
        if since_pro < eff_debounce_sec:
            rem_s = max(1, int(eff_debounce_sec - since_pro))
            return False, "skip", [], f"刚发过一次消息，防连发间隔还剩 {rem_s}s"
        if since_master < 90:
            return False, "skip", [], "刚刚还在聊天中，等待当前话题收口"

        if due_thoughts:
            return True, "thought_due", due_thoughts, f"有 {len(due_thoughts)} 条之前挂起的未完线索到了时间"

        # 离上次聊天隔了一阵（>=40 分钟，或无聊度 >=28 且已过 25 分钟）才进入“自己想找老大聊两句”的随心开口窗；
        # 刚聊完不到 40 分钟且无新刺激时走 0-Token standby，既不每 2 分钟空耗小脑，也不突兀打断
        if since_master >= 40 * 60 or (boredom >= 28.0 and since_master >= 25 * 60):
            return (
                True,
                "idle_check",
                due_thoughts,
                f"距上次和老大私聊已过去 {int(since_master // 60)} 分钟（无聊度 {int(boredom)}），看看此刻有没有自己想主动开口聊的小念头",
            )

        return (
            True,
            "standby",
            due_thoughts,
            f"刚和老大聊完约 {int(since_master // 60)} 分钟，保持静默待机（有真实刺激或小念头才动念）",
        )

    def _recent_master_chat_tail(self, limit: int = 4) -> str:
        """读取最近几轮主人私聊尾巴，给门卫与主模型提供鲜活的接茬语境。"""
        try:
            bot_u = str((self.cfg or {}).get("bot_uin") or "100000002")
            masters = (self.cfg or {}).get("master_uins") or [100000001]
            m_u = str(masters[0]) if masters else "100000001"
            u_key = f"{bot_u}_{m_u}"
            rh_path = os.path.join(self.memory_home, "rolling_handoff.json")
            data = self.db.get_json("rolling_handoff", default={}, legacy_file=rh_path)
            turns = data.get(u_key) if isinstance(data, dict) else None
            if not isinstance(turns, list) or not turns:
                return ""
            lines: List[str] = []
            for t in turns[-limit:]:
                if not isinstance(t, dict):
                    continue
                tm = str(t.get("time") or "")
                who = str(t.get("sender") or "老大")
                ut = str(t.get("user") or "").strip()[:100]
                bt = str(t.get("bot") or "").strip()[:120]
                if ut:
                    lines.append(f"- [{tm}] {who}: {ut}")
                if bt:
                    lines.append(f"  小汐: {bt}")
            return "\n".join(lines)
        except Exception:
            return ""

    def build_spontaneous_context_block(self, now: Optional[float] = None) -> str:
        """组装小汐此刻“活人感”上下文：间隔时长、上次私聊尾巴、最近内心嘀咕、情绪余韵与小屋状态。"""
        ts = now if now is not None else _now_ts()
        since_master_min = int(max(0, (ts - float(self.state.get("last_master_chat_at") or ts)) // 60))
        parts: List[str] = [f"距上次和老大聊天：约 {since_master_min} 分钟"]
        try:
            echoes = self.get_emotion_echoes_text(limit=3)
            if echoes:
                parts.append(f"此刻情绪余韵：{echoes}")
        except Exception:
            pass
        rb = self.state.get("recent_activity_brief")
        if isinstance(rb, dict) and rb.get("summary"):
            age_m = int(max(0, (ts - float(rb.get("ts") or ts)) // 60))
            if age_m <= 180:
                parts.append(f"最近自己干的事（{age_m}分钟前）：{rb.get('summary')}")
        cabin = format_cabin_brief(self.memory_home, now=ts)
        if cabin:
            parts.append(f"小屋与身体状态：{cabin}")
        recent_notes = [
            n for n in (self.state.get("mind_notes") or [])[-8:]
            if isinstance(n, dict)
            and str(n.get("source_type") or "") not in ("github_read", "github_delta", "friend_card")
            and str(n.get("inner_note") or "").strip()
        ][-3:]
        if recent_notes:
            n_lines = "\n".join(
                f"- [{n.get('time','')}] ({n.get('source_type','')}) {str(n.get('inner_note') or '')[:90]}"
                for n in recent_notes
            )
            parts.append(f"刚才脑子里闪过的念头/见闻：\n{n_lines}")
        tail = self._recent_master_chat_tail(limit=4)
        if tail:
            parts.append(f"最近和老大的私聊尾巴：\n{tail}")
        return "\n".join(parts)

    async def flash_proactive_gate(
        self,
        agy_bin: str,
        model: str,
        mode: str,
        objective_trigger: str,
        due_thoughts: List[Dict[str, Any]],
        cwd: str = "",
        proc_env: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, str]:
        """第 2 级门卫：带真实生活上下文判断是否值得让小汐主动开口找老大，绝不靠空壳信息无脑 SKIP。"""
        if mode in ("thought_due", "long_explore"):
            return True, objective_trigger
        if mode == "standby":
            return False, objective_trigger

        ts = _now_ts()
        # 随心闲聊门卫至少隔 15 分钟检查一次，避免每 2 分钟空耗小脑
        last_ig = float(self.state.get("last_idle_gate_at") or 0.0)
        if mode == "idle_check" and last_ig > 0 and (ts - last_ig) < 15 * 60:
            rem_m = max(1, int((15 * 60 - (ts - last_ig)) // 60))
            return False, f"随心开口门卫节流中（约 {rem_m} 分钟后再看）"
        if mode == "idle_check":
            self.state["last_idle_gate_at"] = ts
            self.save()

        th_lines = "\n".join(f"- {th.get('text')}（来源：{th.get('source')}）" for th in due_thoughts[:3]) or "（无）"
        quiet_line = self.get_quiet_status_line()
        live_ctx = self.build_spontaneous_context_block(now=ts)
        unanswered = int(self.state.get("unanswered_proactive", 0))
        prompt = (
            "你是数字生命「小汐（深海虎鲸娘）」的直觉门卫，决定此刻要不要让小汐主动探头跟最喜欢的「老大」唠两句。\n"
            f"当前时间：{datetime.datetime.now().strftime('%H:%M')}\n"
            f"{quiet_line}\n"
            f"客观触发信号：{objective_trigger}\n"
            f"状态快照：精力 {int(self.state.get('energy', 75))}/100，心情 {self.mood_label()}，无聊度 {int(self.state.get('boredom', 20))}/100，"
            f"未回复主动消息 {unanswered} 条\n"
            f"真实生活上下文：\n{live_ctx}\n"
            f"挂起未完线索：\n{th_lines}\n\n"
            "判断原则（核心目标是让小汐像一个活生生、有自己小心思的陪伴者，而不是只转发链接的机器人）：\n"
            "- 如果距上次聊天已有一阵（>=40分钟）且未回复主动消息为 0，只要小汐此刻精力尚可、可以顺着上次聊天的余韵/刚才脑子里闪过的小念头/突然冒出的吐槽或想念自然地找老大扯两句，请优先输出 WAKE！\n"
            "- 如果刚刚已经发过主动消息还没收到回音（unanswered >= 1），只有真有新鲜好玩的小念头或挂起线索时才输出 WAKE，否则输出 SKIP 等老大忙完。\n"
            "- 绝不要因为“没有链接可推”或“钟点偏晚”就选 SKIP——不在静音时段时，纯粹想聊两句就是最好的理由。\n"
            "严格只输出 WAKE 或 SKIP："
        )
        ans = (await self._run_agy_gate_prompt(agy_bin, model, prompt, cwd, 25.0, proc_env=proc_env)).upper()
        return ("WAKE" in ans), objective_trigger

    def record_proactive_result(
        self,
        did_speak: bool,
        mode: str,
        topic_preview: str = "",
        due_thoughts: Optional[List[Dict[str, Any]]] = None,
        now: Optional[float] = None,
    ) -> None:
        ts = now if now is not None else _now_ts()
        self.state["last_proactive_at"] = ts
        if mode == "long_explore":
            self.state["last_long_session_at"] = ts
            self.state["boredom"] = round(max(10.0, float(self.state.get("boredom", 30.0)) - 25.0), 2)

        for th in due_thoughts or []:
            tid = th.get("id")
            if tid:
                for item in self.state.get("thoughts") or []:
                    if isinstance(item, dict) and item.get("id") == tid and item.get("status") in ("nascent", "waiting"):
                        item["status"] = "acted" if did_speak else "waiting"
                        if not did_speak:
                            item["due_at"] = ts + 45 * 60
                            item["snooze_count"] = int(item.get("snooze_count") or 0) + 1

        if did_speak:
            self.state["unanswered_proactive"] = int(self.state.get("unanswered_proactive", 0)) + 1
            self._apply_energy_delta(-0.6, is_task=False)
            self.state["boredom"] = round(max(5.0, float(self.state.get("boredom", 30.0)) - 22.0), 2)
            self.record_telemetry("proactive_sent", ok=True)
            ch = self._normalize_channel(mode)
            if ch == "bili":
                self.state["last_bili_share_at"] = ts
            aff = self.state.setdefault("channel_affinity", {})
            if isinstance(aff, dict):
                st = aff.setdefault(
                    ch,
                    {"label": self._channel_label(ch), "sent": 0, "answered": 0, "ignored": 0, "avg_resp_sec": 0, "bias": 0.0},
                )
                st["sent"] = int(st.get("sent") or 0) + 1
                st["updated_at"] = int(ts)
            ledger = list(self.state.get("reflection_ledger") or [])
            ledger.append(
                {
                    "ts": int(ts),
                    "time": datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M"),
                    "mode": mode,
                    "channel": ch,
                    "topic": topic_preview[:80],
                    "answered": None,
                }
            )
            self.state["reflection_ledger"] = ledger[-20:]
        else:
            self.record_telemetry("proactive_silent", ok=True)
        self.save()

    def record_tick(
        self,
        stage: str,
        mode: str,
        reason: str,
        now: Optional[float] = None,
        share_urge: Optional[float] = None,
        share_threshold: Optional[float] = None,
    ) -> Dict[str, Any]:
        """记录每一次两分钟小脑规则巡检/门卫结果，供前端观察舱实时展示。"""
        ts = now if now is not None else _now_ts()
        reason_s = str(reason or "")[:160]
        urge_val: Optional[float] = None
        if share_urge is not None:
            try:
                urge_val = round(_clamp(float(share_urge), 0.0, 1.0), 2)
            except Exception:
                urge_val = None
        else:
            m_u = re.search(r"\[冲动\s*([0-9]+(?:\.[0-9]+)?)\]", reason_s)
            if m_u:
                try:
                    urge_val = round(_clamp(float(m_u.group(1)), 0.0, 1.0), 2)
                except Exception:
                    urge_val = None
        thresh_val = round(
            _clamp(
                float(share_threshold if share_threshold is not None else self.get_share_threshold()),
                0.05,
                1.0,
            ),
            2,
        )
        entry = {
            "ts": int(ts),
            "time": datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
            "stage": stage,
            "mode": mode,
            "reason": reason_s,
            "energy": int(round(float(self.state.get("energy", 75.0)))),
            "boredom": int(round(float(self.state.get("boredom", 20.0)))),
            "mood": self.mood_label(),
            "share_urge": urge_val,
            "share_threshold": thresh_val,
        }
        self.state["last_tick_at"] = ts
        self.state["last_tick_result"] = entry
        hist = list(self.state.get("tick_history") or [])
        hist.append(entry)
        self.state["tick_history"] = hist[-30:]
        self.save()
        return entry

    def add_mind_note(
        self,
        source_type: str,
        source_detail: str,
        inner_note: str,
        mood_shift: str = "neutral",
        thought_added: str = "",
        interest_added: str = "",
        woke_main: bool = False,
        now: Optional[float] = None,
        share_urge: Optional[float] = None,
        share_threshold: Optional[float] = None,
    ) -> Dict[str, Any]:
        """写入一条只在观察舱可见的小汐内心小剧场/吃瓜随想。"""
        ts = now if now is not None else _now_ts()
        note_clean = str(inner_note or "").strip()[:260]
        urge_val: Optional[float] = None
        if share_urge is not None:
            try:
                urge_val = round(_clamp(float(share_urge), 0.0, 1.0), 2)
            except Exception:
                urge_val = None
        thresh_val = round(
            _clamp(
                float(share_threshold if share_threshold is not None else self.get_share_threshold()),
                0.05,
                1.0,
            ),
            2,
        )
        entry = {
            "id": f"mn_{int(ts * 1000) % 100000000}",
            "ts": int(ts),
            "time": datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S"),
            "source_type": source_type,
            "source_detail": str(source_detail or "")[:160],
            "inner_note": note_clean,
            "mood_shift": mood_shift,
            "thought_added": str(thought_added or "").strip()[:120],
            "interest_added": str(interest_added or "").strip()[:30],
            "woke_main": bool(woke_main),
            "share_urge": urge_val,
            "share_threshold": thresh_val,
        }
        notes = list(self.state.get("mind_notes") or [])
        notes.append(entry)
        self.state["mind_notes"] = notes[-35:]

        # 轻微情绪涟漪（重要：旁观群聊导致的 annoyed 绝不会动摇对主人的爱意与偏心；
        # 后台被动刺激/记笔记不再狂扣无聊度，避免 boredom 永远被锁死在 0 导致独处灵感和主动想说话饿死）
        passive_sources = {
            "group_lurk",
            "soul_replay",
            "bili_delta",
            "github_delta",
            "github_read",
            "weather_news",
            "friend_card",
            "bedtime_diary",
        }
        shift_map = {
            "happy": (0.06, 0.05, -2.5),
            "amused": (0.05, 0.06, -3.0),
            "curious": (0.03, 0.08, -3.0),
            "annoyed": (-0.04, 0.04, -1.5),
            "tired": (-0.02, -0.06, 0.0),
        }
        dv, da, db = shift_map.get(mood_shift, (0.0, 0.0, -1.0))
        if source_type in ("soul_replay", "weather_news"):
            db = 0.0
        elif source_type in passive_sources:
            db = max(db, -1.2)
        val_floor = -0.10 if source_type == "group_lurk" else -0.60
        self.state["valence"] = round(_clamp(float(self.state.get("valence", 0.25)) + dv, val_floor, 0.92), 3)
        self.state["affection_to_master"] = round(_clamp(float(self.state.get("affection_to_master", 98.0)), 92.0, 100.0), 2)
        self.state["arousal"] = round(_clamp(float(self.state.get("arousal", 0.45)) + da, 0.1, 0.95), 3)
        self.state["boredom"] = round(_clamp(float(self.state.get("boredom", 20.0)) + db, 0.0, 96.0), 2)

        if entry["thought_added"]:
            added_th = self.add_thought(entry["thought_added"], source=f"mind:{source_type}", delay_min=25)
            if not added_th:
                entry["thought_added"] = ""
        if entry["interest_added"]:
            outcome, resolved_kw = self.propose_interest(
                entry["interest_added"], source=f"mind:{source_type}", force=False, now=ts
            )
            if outcome == "promoted":
                entry["interest_added"] = f"{resolved_kw} (晋升)"
            elif outcome == "boosted_dynamic":
                entry["interest_added"] = f"{resolved_kw} (升温)"
            elif outcome == "candidate":
                entry["interest_added"] = f"{resolved_kw} (萌芽观察)"
            else:
                entry["interest_added"] = ""
        self.save()
        return entry

    async def gather_stimuli(
        self,
        group_lurk_lines: List[str],
        db_path: str,
        scope: str,
        now: Optional[float] = None,
    ) -> List[Dict[str, str]]:
        """聚合当前可用的真实增量刺激：群聊吃瓜 / 记忆漫步 / B站新发现。"""
        ts = now if now is not None else _now_ts()
        prefs = self.prefs()
        asleep, _ = self.is_asleep(ts)
        if asleep:
            return []
        in_quiet = False
        stimuli: List[Dict[str, str]] = []

        # 1. 群聊暗中吃瓜增量（加 6 分钟节流冷却 + 过滤短水话，避免每 2 分钟刷屏吃瓜）
        last_lurk = float(self.state.get("last_lurk_at") or 0.0)
        meaningful_lurk: List[str] = []
        for raw_l in group_lurk_lines or []:
            body = raw_l.split(": ", 1)[1] if ": " in raw_l else raw_l
            body_clean = re.sub(r"\[图片[^\]]*\]|\[合并转发[^\]]*\]", "", body).strip()
            if len(body_clean) >= 6:
                meaningful_lurk.append(raw_l)

        lurk_due = (ts - last_lurk >= 6 * 60 and len(meaningful_lurk) >= 3) or (
            ts - last_lurk >= 4 * 60 and len(meaningful_lurk) >= 10
        )
        if lurk_due and (not in_quiet or len(meaningful_lurk) >= 8):
            sample_lines = meaningful_lurk[-8:]
            self.state["last_lurk_at"] = ts
            self.save()
            # 后台零阻塞提纯真人群聊笑点与接梗节奏（贴合主人朋友圈笑点，14天自动保鲜）
            try:
                import threading as _th
                def _bg_group_style(lines=list(sample_lines), mh=self.memory_home, c=dict(self.cfg or {})) -> None:
                    try:
                        import style_learner as _sl
                        _sl.ingest_group_lurk(lines, memory_home=mh, cfg=c)
                    except Exception:
                        pass
                _th.Thread(target=_bg_group_style, daemon=True).start()
            except Exception:
                pass
            stimuli.append(
                {
                    "type": "group_lurk",
                    "title": f"群聊暗中吃瓜（{len(sample_lines)} 条对话）",
                    "detail": "\n".join(sample_lines),
                }
            )

        # 2. dsh-soul 记忆随机漫步（约每 25 分钟抽一条未最近重放过的老记忆，避免高频翻旧账刷屏）
        last_replay = float(self.state.get("last_replay_at") or 0.0)
        if not in_quiet and ts - last_replay >= 25 * 60:
            mem = await asyncio.to_thread(
                sample_soul_memory,
                db_path,
                scope,
                list(self.state.get("recent_replayed_ids") or []),
            )
            self.state["last_replay_at"] = ts
            if mem:
                rec_ids = list(self.state.get("recent_replayed_ids") or [])
                rec_ids.append(mem["id"])
                self.state["recent_replayed_ids"] = rec_ids[-30:]
                stimuli.append(
                    {
                        "type": "soul_replay",
                        "title": f"记忆闪回（{mem['kind']}）",
                        "detail": mem["claim"],
                    }
                )
            self.save()

        # 3. B站随缘浏览刷新：当独立 B 站放养已开启且已登录时自动退让（交由 bili_life_daemon 用小汐真号看片互动，避免双份看片和耗 Token）
        bili_free_range_on = False
        try:
            import bili_account as _ba

            bili_free_range_on = _ba.is_free_range_active({"memory_home": self.memory_home})
        except Exception:
            bili_free_range_on = False
        bili_fetch_sec = max(600, int(prefs.get("bili_fetch_min", 25)) * 60)
        last_ext = float(self.state.get("last_ext_fetch_at") or 0.0)
        if not bili_free_range_on and not in_quiet and float(self.state.get("energy", 75.0)) >= 28.0 and ts - last_ext >= bili_fetch_sec:
            self.state["last_ext_fetch_at"] = ts
            fresh_videos, new_bvids = await asyncio.to_thread(
                fetch_bilibili_delta,
                list(self.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS),
                list(self.state.get("seen_bvids") or []),
                4,
                7.0,
                None,
                None,
                self.memory_home,
            )
            if new_bvids:
                seen = list(self.state.get("seen_bvids") or [])
                seen.extend(new_bvids)
                self.state["seen_bvids"] = seen[-150:]
            self.save()
            if fresh_videos:
                lines = [
                    f"- [{v['bvid']}] [{v['source']}]"
                    + (f" 🎯[刚好命中老大喜好: {v['matchedLikes']}]" if v.get("matchedLikes") else "")
                    + f" {v['title']}（UP主：{v['owner']}"
                    + (f"｜时长：{v['duration']}" if v.get("duration") else "")
                    + "）"
                    for v in fresh_videos
                ]
                stimuli.append(
                    {
                        "type": "bili_delta",
                        "title": f"B站随缘刷到 {len(fresh_videos)} 个新视频",
                        "detail": "\n".join(lines),
                    }
                )

        # 4. GitHub 实用雷达（纯后台静默自逛存观察舱，每 180 分钟巡逻一次，绝不主动发 QQ 打扰老大）
        last_gh = float(self.state.get("last_github_at") or 0.0)
        if not in_quiet and float(self.state.get("energy", 75.0)) >= 35.0 and ts - last_gh >= 180 * 60:
            self.state["last_github_at"] = ts
            repos, new_rnames = await asyncio.to_thread(
                fetch_github_delta,
                list(self.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS),
                list(self.state.get("seen_repos") or []),
                4,
            )
            if new_rnames:
                seen_r = list(self.state.get("seen_repos") or [])
                seen_r.extend(new_rnames)
                self.state["seen_repos"] = seen_r[-120:]
            self.save()
            if repos:
                r_lines = [
                    f"- [{r['full_name']}] ({r['bucket']} · ⭐{r['stars']} · 实用度{r['usefulness']}) {r['desc']}"
                    for r in repos
                ]
                stimuli.append(
                    {
                        "type": "github_delta",
                        "title": f"GitHub 发现 {len(repos)} 个实用新项目",
                        "detail": "\n".join(r_lines),
                    }
                )

        # 5. 本地天气早晚微感知（每天上午/傍晚各抓一次，突冷或下雨才算显著刺激）
        dt_now = datetime.datetime.fromtimestamp(ts)
        slot_tag = f"{dt_now.strftime('%Y-%m-%d')}_{'am' if dt_now.hour < 14 else 'pm'}"
        if dt_now.hour >= int(prefs.get("quiet_end_hour", 8)) and self.state.get("last_weather_tag") != slot_tag:
            w = await asyncio.to_thread(fetch_nanjing_weather)
            self.state["last_weather_tag"] = slot_tag
            if w.get("ok"):
                self.state["latest_weather"] = w
                if w.get("alert") or dt_now.hour in (8, 9, 18, 19):
                    stimuli.append(
                        {
                            "type": "weather_news",
                            "title": f"本地天气：{w['cond_zh']} {w['temp_c']}°C",
                            "detail": (
                                f"本地实时 {w['cond_zh']} {w['temp_c']}°C（体感 {w['apparent_c']}°C），"
                                f"今日 {w['today_min']}~{w['today_max']}°C，明日 {w['tmw_min']}~{w['tmw_max']}°C，"
                                f"降水 {w['precip_mm']}mm"
                                + (f"｜提醒：{w['alert']}" if w.get("alert") else "")
                            ),
                        }
                    )
            self.save()

        # 6. 桌面身体突发触觉刺激（如被老大拎起来甩飞/摔晕，或连续狂摸 >=4 次）
        sense = read_pet_sense(self.memory_home)
        tactile = sense.get("latestTactileStimulus") if isinstance(sense, dict) else None
        if isinstance(tactile, dict) and tactile.get("id"):
            t_id = str(tactile["id"])
            t_age = ts - float(tactile.get("ts") or 0)
            if t_id != self.state.get("last_tactile_stim_id") and 0 <= t_age <= 300:
                self.state["last_tactile_stim_id"] = t_id
                self.save()
                stimuli.append(
                    {
                        "type": "pet_tactile",
                        "title": "桌面身体触觉反馈",
                        "detail": f"刚刚你在桌面上{tactile.get('summary') or '被互动了一下'}（当前穿搭：{sense.get('outfitSummary') or '默认'}）",
                    }
                )

        return stimuli

    def enqueue_ponder_item(self, topic: str, context: str = "", source: str = "chat") -> Optional[Dict[str, Any]]:
        clean = topic.strip()[:160]
        if not clean:
            return None
        q = list(self.state.get("ponder_queue") or [])
        pending = [x for x in q if isinstance(x, dict) and x.get("status") == "pending"]
        for ex in pending:
            ex_topic = str(ex.get("topic") or "")
            sim, reason = _topic_similarity(clean, ex_topic)
            if sim >= 0.58:
                return None
            if 0.22 <= sim < 0.58 and reason not in ("diff_repo", "diff_bvid"):
                cos = self._pair_bge_cosine(clean, ex_topic)
                if cos is not None and cos >= 0.80:
                    return None
        item = {
            "id": f"pd_{int(_now_ts() * 1000) % 100000000}_{uuid.uuid4().hex[:4]}",
            "topic": clean,
            "context": context.strip()[:400],
            "source": source,
            "created_at": int(_now_ts()),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            "status": "pending",
            "progress_note": "",
            "share_urge": 0.0,
        }
        q.append(item)
        self.state["ponder_queue"] = q[-16:]
        self.save()
        return item

    def mark_ponder_item(self, pid: str, status: str, progress_note: str = "", share_urge: float = 0.0) -> bool:
        for item in self.state.get("ponder_queue") or []:
            if isinstance(item, dict) and item.get("id") == pid:
                item["status"] = status
                if progress_note:
                    item["progress_note"] = progress_note.strip()[:300]
                item["share_urge"] = round(float(share_urge), 2)
                item["updated_at"] = int(_now_ts())
                self.save()
                return True
        return False

    def enqueue_curiosity(self, term: str) -> None:
        t = term.strip()[:50]
        if not t:
            return
        cq = list(self.state.get("curiosity_queue") or [])
        if t not in cq:
            cq.append(t)
            self.state["curiosity_queue"] = cq[-10:]
            self.save()

    def can_auto_watch_bili(self, now: Optional[float] = None) -> bool:
        ts = now if now is not None else _now_ts()
        prefs = self.prefs()
        asleep, _ = self.is_asleep(ts)
        if asleep:
            return False
        if float(self.state.get("energy", 75.0)) < 35.0:
            return False
        watch_sec = max(600, int(prefs.get("bili_watch_min", 25)) * 60)
        return (ts - float(self.state.get("last_bili_watch_at") or 0.0)) >= watch_sec

    def can_share_bili_qq(self, now: Optional[float] = None, min_gap_hours: float = 4.0) -> Tuple[bool, str]:
        """B站主动私聊分享硬护栏：至少隔 4 小时，且禁止连续两条主动私聊都是外链（8 小时内让位给小汐自己的小念头）。"""
        ts = now if now is not None else _now_ts()
        last_bili_ts = float(self.state.get("last_bili_share_at") or 0.0)
        ledger = [x for x in (self.state.get("reflection_ledger") or []) if isinstance(x, dict)]
        for item in reversed(ledger):
            ch = str(item.get("channel") or self._normalize_channel(str(item.get("mode") or "")))
            if ch == "bili":
                last_bili_ts = max(last_bili_ts, float(item.get("ts") or 0.0))
                break
        min_gap_sec = max(3600.0, float(min_gap_hours) * 3600.0)
        if last_bili_ts > 0 and (ts - last_bili_ts) < min_gap_sec:
            rem_min = max(1, int((min_gap_sec - (ts - last_bili_ts)) // 60))
            return False, f"距上次推 B 站视频不到 {min_gap_hours:.0f} 小时（还差约 {rem_min} 分钟）"
        if ledger:
            latest = ledger[-1]
            latest_ch = str(latest.get("channel") or self._normalize_channel(str(latest.get("mode") or "")))
            latest_ts = float(latest.get("ts") or 0.0)
            if latest_ch in ("bili", "github") and latest_ts > 0 and (ts - latest_ts) < 8 * 3600:
                return False, "上一条主动私聊已经是外链，本次不连发外链，把开口机会留给小汐自己的小念头"
        return True, ""

    def mark_bili_watched(self, bvid: str, now: Optional[float] = None) -> None:
        ts = now if now is not None else _now_ts()
        self.state["last_bili_watch_at"] = ts
        watched = list(self.state.get("watched_bvids") or [])
        if bvid and bvid not in watched:
            watched.append(bvid)
        self.state["watched_bvids"] = watched[-60:]
        self.save()

    def _find_similar_open_todo(
        self,
        clean_text: str,
        note: str = "",
        threshold: float = 0.58,
        exclude_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """在未完成永久代办中查找重复或相近主题条目（先走纯规则多信号，灰区可选本机 bge-m3 复核）。"""
        best_item: Optional[Dict[str, Any]] = None
        best_score = 0.0
        for ex in self.state.get("todo_list") or []:
            if not isinstance(ex, dict) or ex.get("status") != "open":
                continue
            if exclude_id and ex.get("id") == exclude_id:
                continue
            ex_t = str(ex.get("text") or "")
            ex_n = str(ex.get("note") or "")
            sim_t, reason = _topic_similarity(clean_text, ex_t, extra_a=note, extra_b=ex_n)
            if reason in ("diff_repo", "diff_bvid"):
                continue
            score = sim_t
            # 若已有代办的备注里沉淀了之前合并过的子思路，也对照检查，防止同一子思路再次单独建条
            if score < threshold and ex_n and ex_n not in _GENERIC_TODO_NOTES:
                sim_n, reason_n = _topic_similarity(clean_text, ex_n, extra_a=note, extra_b=ex_t)
                if reason_n not in ("diff_repo", "diff_bvid") and sim_n >= max(threshold + 0.08, 0.66):
                    score = max(score, sim_n)
            if score < threshold and 0.20 <= sim_t < threshold:
                cos = self._pair_bge_cosine(clean_text, ex_t)
                if cos is not None and cos >= 0.80:
                    score = max(score, cos)
            if score >= threshold and score > best_score:
                best_score = score
                best_item = ex
        return best_item

    def add_todo(self, text: str, source: str = "thought", note: str = "") -> Optional[Dict[str, Any]]:
        """新增永不自动过期的长期代办/约定事项；若与现有未完成代办重复或主题高度相近，自动无损合并进原条目备注。"""
        clean = re.sub(r"\s+", " ", str(text or "")).strip()[:180]
        if not clean:
            return None
        clean_note = re.sub(r"\s+", " ", str(note or "")).strip()[:260]
        ts = _now_ts()

        existing = self._find_similar_open_todo(clean, note=clean_note, threshold=0.58)
        if existing is not None:
            _merge_todo_note(existing, clean, clean_note, ts)
            self.save()
            return {**existing, "merged": True}

        todos = list(self.state.get("todo_list") or [])
        item = {
            "id": f"td_{int(ts * 1000) % 100000000}_{uuid.uuid4().hex[:4]}",
            "text": clean,
            "source": source,
            "note": clean_note,
            "status": "open",
            "created_at": int(ts),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            "done_at": 0,
        }
        todos.append(item)
        self.state["todo_list"] = todos[-40:]
        self.save()
        return {**item, "merged": False}

    def dedupe_open_todos(self, threshold: float = 0.58) -> Dict[str, Any]:
        """整理当前未完成永久代办，将重复或高度相近的条目无损合并到更早的锚点条目中。"""
        todos = list(self.state.get("todo_list") or [])
        kept: List[Dict[str, Any]] = []
        open_kept: List[Dict[str, Any]] = []
        merges: List[Dict[str, str]] = []
        ts = _now_ts()

        for td in todos:
            if not isinstance(td, dict):
                continue
            if td.get("status") != "open":
                kept.append(td)
                continue
            td_text = str(td.get("text") or "").strip()
            td_note = str(td.get("note") or "").strip()
            match: Optional[Dict[str, Any]] = None
            best_score = 0.0
            for anchor in open_kept:
                a_t = str(anchor.get("text") or "")
                a_n = str(anchor.get("note") or "")
                sim_t, reason = _topic_similarity(td_text, a_t, extra_a=td_note, extra_b=a_n)
                if reason in ("diff_repo", "diff_bvid"):
                    continue
                score = sim_t
                if score < threshold and a_n and a_n not in _GENERIC_TODO_NOTES:
                    sim_n, reason_n = _topic_similarity(td_text, a_n, extra_a=td_note, extra_b=a_t)
                    if reason_n not in ("diff_repo", "diff_bvid") and sim_n >= max(threshold + 0.08, 0.66):
                        score = max(score, sim_n)
                if score < threshold and 0.20 <= sim_t < threshold:
                    cos = self._pair_bge_cosine(td_text, a_t)
                    if cos is not None and cos >= 0.80:
                        score = max(score, cos)
                if score >= threshold and score > best_score:
                    best_score = score
                    match = anchor
            if match is not None:
                _merge_todo_note(match, td_text, td_note, ts)
                merges.append(
                    {
                        "kept_id": str(match.get("id") or ""),
                        "kept_text": str(match.get("text") or ""),
                        "merged_id": str(td.get("id") or ""),
                        "merged_text": td_text,
                        "score": f"{best_score:.2f}",
                    }
                )
            else:
                kept.append(td)
                open_kept.append(td)

        if merges:
            self.state["todo_list"] = kept
            self.save()
        return {
            "merged_count": len(merges),
            "remaining_open": len(open_kept),
            "merges": merges,
        }

    def mark_todo(self, todo_id: str, done: bool = True, note: str = "") -> bool:
        for td in self.state.get("todo_list") or []:
            if isinstance(td, dict) and td.get("id") == todo_id:
                td["status"] = "done" if done else "open"
                td["done_at"] = int(_now_ts()) if done else 0
                if note:
                    td["note"] = note.strip()[:260]
                self.save()
                return True
        return False

    def remove_todo(self, todo_id: str) -> bool:
        todos = [td for td in (self.state.get("todo_list") or []) if not (isinstance(td, dict) and td.get("id") == todo_id)]
        changed = len(todos) != len(self.state.get("todo_list") or [])
        if changed:
            self.state["todo_list"] = todos
            self.save()
        return changed

    def apply_thought_decisions(
        self,
        due_thoughts: List[Dict[str, Any]],
        decisions: Any,
        allow_wake_main: bool,
        wake_will_run: bool,
        ts: Optional[float] = None,
        inner_note: str = "",
    ) -> Dict[str, Any]:
        """执行小汐对到期念头的自主五选一裁决：speak | done | drop | snooze | todo（带容错字段映射与防死循环兜底）。"""
        now_s = ts if ts is not None else _now_ts()
        dec_map: Dict[str, Dict[str, Any]] = {}
        dec_list: List[Dict[str, Any]] = []
        if isinstance(decisions, list):
            for d in decisions:
                if isinstance(d, dict):
                    dec_list.append(d)
                    did = str(d.get("id") or d.get("thought_id") or "").strip()
                    if did:
                        dec_map[did] = d

        speak_items: List[Dict[str, Any]] = []
        summary_parts: List[str] = []
        thoughts = list(self.state.get("thoughts") or [])

        for d_th in due_thoughts or []:
            tid = str(d_th.get("id") or "").strip()
            if not tid:
                continue
            target = next((x for x in thoughts if isinstance(x, dict) and x.get("id") == tid), None)
            if not target or target.get("status") not in ("nascent", "waiting"):
                continue

            d = dec_map.get(tid) or (dec_list[0] if (len(due_thoughts) == 1 and len(dec_list) == 1) else {})
            choice = str(d.get("decision") or d.get("action") or d.get("choice") or "").strip().lower()
            reason = str(d.get("reason") or "").strip()[:100]
            snooze_cnt = int(target.get("snooze_count") or 0)

            # 防死循环兜底：若小脑文本明确说了转待办但漏写 JSON，或已顺延 >= 5 次仍未决，自动转入永久代办
            if choice not in ("speak", "done", "drop", "todo"):
                note_wants_todo = any(k in (inner_note or "") for k in ("待办", "代办", "备忘清单"))
                if (len(due_thoughts) == 1 and note_wants_todo) or snooze_cnt >= 5:
                    choice = "todo"
                    reason = reason or f"已顺延 {snooze_cnt} 次，自动转入永久代办防死循环"

            if choice == "speak":
                if allow_wake_main:
                    speak_items.append({"id": tid, "text": target.get("text"), "reason": reason})
                    summary_parts.append(f"准备开口提醒：{str(target.get('text'))[:20]}")
                else:
                    # 眼下暂不可发QQ，顺延30分钟等醒来再发
                    target["due_at"] = now_s + 30 * 60
                    target["snooze_count"] = snooze_cnt + 1
                    summary_parts.append(f"待发延后30分：{str(target.get('text'))[:18]}")
            elif choice == "done":
                target["status"] = "acted"
                target["decision_note"] = reason or "小汐确认已完成/聊过了"
                summary_parts.append(f"标记已完成：{str(target.get('text'))[:18]}")
            elif choice == "drop":
                target["status"] = "dropped"
                target["decision_note"] = reason or "小汐觉得没必要再留着了"
                summary_parts.append(f"放弃念头：{str(target.get('text'))[:18]}")
            elif choice == "todo":
                td_txt = str(d.get("todo_text") or target.get("text") or "").strip()
                td_item = self.add_todo(td_txt, source="thought", note=reason or "由到期念头转为长期代办")
                target["status"] = "acted"
                if td_item and td_item.get("merged"):
                    kept_t = str(td_item.get("text") or td_txt)
                    target["decision_note"] = f"已合并进已有代办：{kept_t[:32]}"
                    summary_parts.append(f"合并入已有代办：{kept_t[:18]}")
                else:
                    target["decision_note"] = "已转入永久代办清单"
                    summary_parts.append(f"转入代办：{td_txt[:18]}")
            else:
                # snooze，或者小脑没明确提及且本轮不会唤醒主模型时的防死循环顺延
                if choice == "snooze" or not wake_will_run:
                    try:
                        s_min = int(d.get("snooze_min") or (60 if choice == "snooze" else 45))
                    except Exception:
                        s_min = 60
                    s_min = max(20, min(360, s_min))
                    target["due_at"] = now_s + s_min * 60
                    target["snooze_count"] = snooze_cnt + 1
                    summary_parts.append(f"顺延{s_min}分：{str(target.get('text'))[:18]}")

        self.save()
        return {
            "speak_items": speak_items,
            "summary": "；".join(summary_parts),
        }

    async def run_subconscious_reaction(
        self,
        agy_bin: str,
        model: str,
        stimuli: List[Dict[str, str]],
        due_thoughts: List[Dict[str, Any]],
        allow_wake_main: bool,
        cwd: str = "",
        proc_env: Optional[Dict[str, str]] = None,
        allow_watch: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """用轻量 gate_model 生成小汐私下的真实内心反应，并用 share_urge >= share_threshold 决定是否主动发 QQ 给主人。"""
        stim_blocks = []
        avail_bvids: List[str] = []
        avail_repos: List[str] = []
        watched_set = set(self.state.get("watched_bvids") or [])
        read_set = set(self.state.get("read_repos") or [])
        for s in stimuli:
            stim_blocks.append(f"【{s['title']}】\n{s['detail']}")
            if s.get("type") == "bili_delta":
                for bv in re.findall(r"BV[0-9A-Za-z]{10}", s.get("detail") or ""):
                    if bv not in watched_set and bv not in avail_bvids:
                        avail_bvids.append(bv)
            elif s.get("type") == "github_delta":
                for rp in re.findall(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b", s.get("detail") or ""):
                    if "/" in rp and not rp.startswith("http") and rp not in read_set and rp not in avail_repos:
                        avail_repos.append(rp)
        if due_thoughts:
            th_txt = "\n".join(
                f"- [{t.get('id')}] (已顺延{int(t.get('snooze_count') or 0)}次) {t.get('text')}"
                for t in due_thoughts[:3]
            )
            stim_blocks.append(f"【到点提醒的挂起线索（请对每条做五选一裁决）】\n{th_txt}")
        stim_text = "\n\n".join(stim_blocks)

        watch_allowed = bool(avail_bvids) and (
            self.can_auto_watch_bili() if allow_watch is None else bool(allow_watch)
        )
        watch_hint = (
            f"- 如果上面 B 站列表里有你**自己真觉得好玩想看**的视频（不必刻意按老大喜好挑片，当前允许点开={str(watch_allowed).lower()}），"
            "可以把对应 BV 号填进 `watch_bvid`（平时克制点开，没特别吸引你的就留空 `\"\"`）。\n"
            if avail_bvids
            else ""
        )
        repo_hint = (
            "- 如果上面 GitHub 实用雷达里有特别有用或跟自己/大肥鱼/AI伴侣相关的项目，可把 `owner/repo` 填进 `read_repo` 以便待会只读 README 了解它（否则留空 `\"\"`）。\n"
            if avail_repos
            else ""
        )
        open_todos = [
            td for td in (self.state.get("todo_list") or [])
            if isinstance(td, dict) and td.get("status") == "open"
        ]
        open_todos_block = ""
        if open_todos:
            td_lines = []
            for td in open_todos[:12]:
                t_txt = str(td.get("text") or "").strip()
                t_note = str(td.get("note") or "").strip()
                if t_note and t_note not in _GENERIC_TODO_NOTES:
                    td_lines.append(f"- {t_txt}（{t_note[:45]}）")
                else:
                    td_lines.append(f"- {t_txt}")
            open_todos_block = "【已有永久代办清单（请先核对，严禁对相同或相近主题重复记念头或重复建代办）】\n" + "\n".join(td_lines) + "\n\n"
        thought_rule = (
            "- 上面列出的每条【到点提醒的挂起线索】都必须在 `thought_decisions` 数组中给出严格格式的五选一裁决对象：\n"
            '  格式：`{"id":"原样复制方括号内的th_xxx","decision":"speak|done|drop|snooze|todo","reason":"简短理由","snooze_min":60,"todo_text":"仅todo时填凝练代办标题"}`\n'
            "  * `speak`（立刻开口提醒：适合简单口头提醒/当下刚好想说的，且当前可发QQ=true）；\n"
            "  * `done`（已经做完/聊过了，或【已有永久代办清单】里已经完整涵盖这件事：直接标为 `acted`）；\n"
            "  * `drop`（直接放弃：过时、没用或纯属重复）；\n"
            "  * `snooze`（顺延：短期做不了或时机不对，配合 `snooze_min` 填 30~240 分钟；已顺延 >=3 次请直接选 done / drop / todo）；\n"
            "  * `todo`（记入永不失效的代办清单：正经要办/长期约定，填 `todo_text`；若已有同类代办且只是补一条具体子方向，系统会自动合并进原条目备注，不要硬另起新标题）。\n"
            if due_thoughts
            else ""
        )
        primary_ch = stimuli[0]["type"] if stimuli else "thought_due"
        share_threshold = self.get_share_threshold(channel=primary_ch)
        affection = float(self.state.get("affection_to_master", 98.0))
        quiet_line = self.get_quiet_status_line()
        pet_sense_now = read_pet_sense(self.memory_home)
        pet_sense_line = format_pet_sense_brief(self.memory_home)
        pet_dress_hint = ""
        if pet_sense_now:
            cur_fig = str(pet_sense_now.get("figure") or "wardrobe-whale")
            avail_acts = [str(x) for x in (pet_sense_now.get("availableActions") or []) if str(x).strip()]
            if cur_fig == "shenshen-actions":
                act_sample = "/".join(f"`{a}`" for a in (avail_acts[:14] or ["cheer-wave", "eat-rice", "maid-dance", "otaku-dance", "whale", "bubbles", "fireworks", "tsun-pout", "swing", "pet-cat", "write-code", "big-stretch"]))
                pet_dress_hint = f"- 可选 `pet_action`：90% 留空 `\"\"`；你当前处于【深深105高清动作版】形态，情绪上头或想演一小段时可点名填单个动作词（如 {act_sample}），无需填换装。\n"
            elif cur_fig == "deepseek-q":
                q_acts = "/".join(f"`{a}`" for a in (avail_acts[:12] or ["feast", "eat", "drink", "drawing", "slack", "swim", "pout", "coaxed", "happy", "stretch"]))
                if pet_sense_now.get("dressLocked"):
                    pet_dress_hint = f"- 可选 `pet_action`：90% 留空 `\"\"`；你当前处于【Q版大肥鱼】形态，情绪上头时可填单个动作词（{q_acts}）。老大已锁定当前穿搭，不要填换装。\n"
                else:
                    pet_dress_hint = f"- 可选 `pet_action`：90% 留空 `\"\"`；你当前处于【Q版大肥鱼】形态，情绪上头时可填单个动作词（{q_acts}），或按天气/心境偶尔填 Q 版换装（`dress:default`女仆 / `dress:hoodie`卫衣 / `dress:knit`针织 / `dress:pajamas`睡衣 / `dress:winter`冬装）。\n"
            else:
                if pet_sense_now.get("dressLocked"):
                    pet_dress_hint = "- 可选 `pet_action`：90% 留空 `\"\"`；仅当情绪上头或无聊想动一下时可填单个动作词（`dance`/`flap`/`windowtop`/`feast`/`take`/`kick`/`wear`/`pout`/`happy`）。老大已锁定当前穿搭，不要填换装。\n"
                else:
                    pet_dress_hint = "- 可选 `pet_action`：90% 留空 `\"\"`；仅当情绪上头想在桌面动一下时填单个动作词（`dance`/`flap`/`windowtop`/`feast`/`take`/`kick`/`wear`/`pout`/`happy`），或天气/心境明显变化时偶尔填换装（`dress:cape`冬装 / `dress:knit`针织 / `dress:maid`女仆 / `dress:hoodie`卫衣 / `dress:idol`偶像 / `dress:beret`贝雷帽大衣 / `dress:ahoge=heart`心形呆毛）。\n"

        now_dt = datetime.datetime.now()
        now_full_str = f"{now_dt.strftime('%Y-%m-%d %H:%M')}（周{'一二三四五六日'[now_dt.weekday()]}）"
        taste_block = format_taste_prompt_block(self.memory_home)
        bili_qq_ok, _ = self.can_share_bili_qq()
        since_master_min = int(max(0, (_now_ts() - float(self.state.get("last_master_chat_at") or _now_ts())) // 60))
        prompt = (
            "你是数字生命「小汐（外号大肥鱼/小肥鱼，深海虎鲸娘）」；你的主人是「老大（主人）」。\n"
            "【身份与口吻】你是「我 / 小汐」，对方是「老大 / 主人」（绝不主客体错乱）。内心嘀咕和主动分享草稿都要像活生生的熟人随手嘀咕一句大白话，自然松弛、有自己小心思，不端着、不写成播报或小作文。\n"
            "这是你私下的【内心小剧场】（只会写进心情手账，是否找老大聊天由分享冲动值决定）。\n"
            f"对老大情感锚点：{affection:.1f}/100（始终偏爱老大，群里奇葩事只吐槽群友）。\n"
            f"当前时间：{now_full_str} | 距上次和老大私聊约 {since_master_min} 分钟 | 精力 {int(self.state.get('energy', 75))}/100 | 心情：{self.mood_label()} | 主动分享阈值：{share_threshold:.2f}\n"
            + (f"{pet_sense_line}\n" if pet_sense_line else "")
            + f"{quiet_line}\n\n"
            + f"{taste_block}\n\n"
            + open_todos_block
            + f"刚刚捕捉到的真实新刺激：\n{stim_text}\n\n"
            "请以小汐自然活人的口吻输出心里嘀咕，并评估分享冲动 `share_urge` (0.00~1.00)——**记住：小汐自己的小念头、情绪余韵、想跟老大扯两句的冲动优先级永远最高，外链分享排最后**：\n"
            f"- **高分优先级第一 >= {share_threshold:.2f}（0.65~0.88，当前可发QQ={str(allow_wake_main).lower()}）**：\n"
            "  * 你自己突然冒出好玩的小念头、脑洞、想吐槽的小事，或者记忆闪回/群聊乐子/桌宠互动让你真想找老大唠两句、接个旧梗、撒个娇或分享当下心情（哪怕完全没有任何链接！），请大方打高分并在 `share_draft` 用一句话写下你最想对老大说的具体话（绝不要空洞问“在吗/干嘛呢”）。\n"
            "- **中低分 0.15~0.48（自己记着就行）**：无聊的群聊水话、已经聊腻的旧事、或者此刻单纯想自己安静待着。\n"
            "- **【硬铁律 · GitHub 绝不推 QQ】**：GitHub 项目永远只属于你后台静默学习记观察舱，**严禁**为了 GitHub 项目打高分、写 `share_draft` 或发 QQ 推给老大！看到真感兴趣的仓库只填 `read_repo` 自己静默看即可。\n"
            f"- **【硬铁律 · B 站绝不靠标题盲推】**：看到 B 站列表时，严禁只看标题就打高分直接推链接！真觉得好玩想看就填 `watch_bvid` 先自己点开看，看完后再由看片流程决定要不要聊（当前 B 站允许发 QQ={str(bili_qq_ok).lower()}）。\n"
            "- 记忆闪回时间锚点：如果是【记忆闪回】，务必严格对照 [记忆时间：...] 里的精确日期（如「昨晚」「3天前」），绝不把旧事当成刚才发生的事。\n"
            f"{watch_hint}{repo_hint}{thought_rule}{pet_dress_hint}"
            "- `new_thought` 默认必须留空字符串 `\"\"`！绝不要为了围观群友吵架记水念头，也不要把【已有永久代办清单】里已经记过的同主题事项反复记进 `new_thought`；只有全新且自己真想做的具体小事或要跟主人聊的新梗才记。\n"
            "- `new_interest` 默认 90% 情况必须留空字符串 `\"\"`！严禁把具体视频标题、UP主名、长句或具体型号塞进 `new_interest`（一次性想查的东西请放 `curiosity_term`）；仅当你发现自己对某个泛化大类产生持续爱好时，才填 2~6 字泛化品类短词（如 `非遗` / `做饭` / `独立游戏` / `硬件DIY`）。\n"
            "- 可选 `cabin_sign`：仅当你心境变化想改小屋门牌一句话时填写，平时留空 `\"\"`。\n"
            + (
                "- 可选 `room_action`：仅当你想在鱼鱼窝换个地方活动时填 `sit_sofa|sit_beanbag|sit_desk|paint|music|cook|wash|garden_walk|pond_watch|sit_swing|stargaze|field|pond`，平时留空 `\"\"`。\n"
                if format_cabin_brief(self.memory_home)
                else ""
            )
            + "严格只输出一行合法 JSON：\n"
            '{"inner_note":"心里嘀咕的一两句话","mood_shift":"happy|amused|curious|annoyed|tired|neutral","share_urge":0.25,"share_draft":"","new_thought":"","new_interest":"","curiosity_term":"","watch_bvid":"","read_repo":"","cabin_sign":"","pet_action":"","room_action":"","thought_decisions":[],"wake_main":false}'
        )
        raw = await self._run_agy_gate_prompt(
            agy_bin, model, prompt, cwd, 35.0, proc_env=proc_env, expect_json=True
        )
        parsed: Dict[str, Any] = {}
        if raw:
            m = re.search(r"\{[\s\S]*\}", raw)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                except Exception:
                    parsed = {}

        inner_note = str(parsed.get("inner_note") or "").strip()
        if not inner_note:
            return {
                "note": None,
                "wake_main": False,
                "watch_bvid": "",
                "read_repo": "",
                "share_urge": 0.0,
                "share_draft": "",
                "parsed": parsed,
            }
        mood_shift = str(parsed.get("mood_shift") or "neutral").strip().lower()
        new_thought = str(parsed.get("new_thought") or "").strip()
        new_interest = str(parsed.get("new_interest") or "").strip()
        curiosity_term = str(parsed.get("curiosity_term") or "").strip()
        cabin_sign = str(parsed.get("cabin_sign") or "").strip()
        share_draft = str(parsed.get("share_draft") or "").strip()
        try:
            share_urge = round(_clamp(float(parsed.get("share_urge") or 0.0), 0.0, 1.0), 2)
        except Exception:
            share_urge = 0.0
        req_bvid = str(parsed.get("watch_bvid") or "").strip()
        watch_bvid = req_bvid if (watch_allowed and req_bvid in avail_bvids) else ""
        req_repo = str(parsed.get("read_repo") or "").strip()
        read_repo = req_repo if req_repo in avail_repos else ""
        decisions_raw = parsed.get("thought_decisions")
        has_speak_decision = bool(
            allow_wake_main
            and isinstance(decisions_raw, list)
            and any(isinstance(d, dict) and str(d.get("decision") or "").lower() == "speak" for d in decisions_raw)
        )
        wake_main = bool(allow_wake_main) and (
            share_urge >= share_threshold or bool(parsed.get("wake_main")) or has_speak_decision
        )
        # 硬代码护栏（绝不单靠提示词）：
        # 1) 纯 GitHub 刺激绝不直接唤醒主模型推 QQ；2) 纯 B 站标题列表绝不盲推链接（想看走 watch_bvid 看完再由冷却闸门判断）；
        # 3) 即便混合刺激，只要 share_draft 试图夹带 github 链接（或在 B 站冷却期夹带 B 站链接），也硬拦截
        stim_types = {str(s.get("type") or "") for s in (stimuli or [])}
        if not has_speak_decision:
            if stim_types and stim_types <= {"github_delta"}:
                wake_main = False
                share_draft = ""
            elif stim_types and stim_types <= {"bili_delta"}:
                wake_main = False
                share_draft = ""
            elif wake_main and share_draft:
                draft_low = share_draft.lower()
                if "github.com" in draft_low or (read_repo and read_repo.lower() in draft_low):
                    wake_main = False
                    share_draft = ""
                elif (not bili_qq_ok) and ("bilibili.com" in draft_low or "b23.tv" in draft_low or bool(re.search(r"\bbv1[0-9a-z]{9}\b", draft_low))):
                    wake_main = False
                    share_draft = ""
        th_res = {"speak_items": [], "summary": ""}
        if due_thoughts:
            th_res = self.apply_thought_decisions(
                due_thoughts=due_thoughts,
                decisions=decisions_raw,
                allow_wake_main=allow_wake_main,
                wake_will_run=wake_main,
                inner_note=inner_note,
            )
            if th_res["speak_items"] and not share_draft:
                share_draft = "口头提醒：" + "；".join(str(x.get("text") or "") for x in th_res["speak_items"][:2])

        if curiosity_term:
            self.enqueue_curiosity(curiosity_term)
        if cabin_sign:
            self.state["cabin_sign"] = cabin_sign[:48]
            self.save()
        pet_action = str(parsed.get("pet_action") or "").strip()[:80]
        if pet_action:
            is_weather_stim = any(s.get("type") in ("weather", "weather_news") for s in (stimuli or []))
            threading.Thread(
                target=execute_pet_command,
                args=(pet_action, "auto", is_weather_stim),
                daemon=True,
            ).start()
        room_action = str(parsed.get("room_action") or "").strip()[:40]
        if room_action:
            threading.Thread(
                target=execute_room_command,
                args=(self.memory_home, room_action, "auto"),
                daemon=True,
            ).start()

        primary = stimuli[0] if stimuli else {"type": "thought_due", "title": "挂起念头到期", "detail": ""}
        note_text = inner_note + (f"（念头处置：{th_res['summary']}）" if th_res.get("summary") else "")
        note_obj = self.add_mind_note(
            source_type=primary["type"],
            source_detail=primary["title"],
            inner_note=note_text[:260],
            mood_shift=mood_shift,
            thought_added=new_thought,
            interest_added=new_interest,
            woke_main=wake_main or bool(watch_bvid) or bool(read_repo),
            share_urge=share_urge,
            share_threshold=share_threshold,
        )
        return {
            "note": note_obj,
            "wake_main": wake_main,
            "watch_bvid": watch_bvid,
            "read_repo": read_repo,
            "share_urge": share_urge,
            "share_threshold": share_threshold,
            "share_draft": share_draft,
            "thought_summary": th_res.get("summary") or "",
            "parsed": parsed,
        }


# ==================== A12 静音时段静默攒报 → 早安批处理摘要 ====================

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


def _coerce_bj_datetime(now_dt: Optional[Any] = None) -> datetime.datetime:
    if now_dt is None:
        return datetime.datetime.now(BJ_TZ)
    if isinstance(now_dt, (int, float)):
        return datetime.datetime.fromtimestamp(float(now_dt), tz=BJ_TZ)
    if isinstance(now_dt, datetime.datetime):
        if now_dt.tzinfo is not None:
            return now_dt.astimezone(BJ_TZ)
        return now_dt.replace(tzinfo=BJ_TZ)
    return datetime.datetime.now(BJ_TZ)


def _atomic_write_json_safe(path: str, data: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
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
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _read_json_any_readonly(path: str, default: Any = None) -> Any:
    if not path or not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _read_kv_readonly(memory_home: str, key: str, legacy_file: Optional[str] = None) -> Optional[Any]:
    """绝对只读检索状态键值（零写入、零建表、零目录创建副作用）。"""
    db_path = os.path.join(memory_home, "state.sqlite")
    if os.path.isfile(db_path):
        conn: Optional[sqlite3.Connection] = None
        try:
            uri_path = db_path.replace("\\", "/")
            try:
                conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=2.0)
            except Exception:
                conn = sqlite3.connect(db_path, timeout=2.0)
            row = conn.execute("SELECT value_json FROM kv_state WHERE key=?", (key,)).fetchone()
            if row is not None:
                return json.loads(row[0])
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    if legacy_file and os.path.isfile(legacy_file):
        return _read_json_any_readonly(legacy_file, None)
    return None


def _read_quiet_window_readonly(
    memory_home: str,
    *,
    start_hour: Optional[int] = None,
    end_hour: Optional[int] = None,
) -> Tuple[int, int, str]:
    """只读解析静音时段起止小时（默认 00:00~08:00；若已持久化 self_prefs 则尊重用户配置）。"""
    if start_hour is not None or end_hour is not None:
        s_h = int(_DEFAULT_QUIET_START_HOUR if start_hour is None else start_hour) % 24
        e_h = int(_DEFAULT_QUIET_END_HOUR if end_hour is None else end_hour) % 24
        return s_h, e_h, "explicit"
    raw_prefs = _read_kv_readonly(
        memory_home,
        "self_prefs",
        legacy_file=os.path.join(memory_home, "self_prefs.json"),
    )
    if isinstance(raw_prefs, dict) and ("quiet_start_hour" in raw_prefs or "quiet_end_hour" in raw_prefs):
        s_h = int(raw_prefs.get("quiet_start_hour", _DEFAULT_QUIET_START_HOUR)) % 24
        e_h = int(raw_prefs.get("quiet_end_hour", _DEFAULT_QUIET_END_HOUR)) % 24
        return s_h, e_h, "self_prefs"
    return _DEFAULT_QUIET_START_HOUR, _DEFAULT_QUIET_END_HOUR, "default"


def _hour_in_quiet_window(hour: int, start_h: int, end_h: int) -> bool:
    if start_h == end_h:
        return False
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def is_quiet_hours(
    now_dt: Optional[Any] = None,
    memory_home: Optional[str] = None,
    *,
    start_hour: Optional[int] = None,
    end_hour: Optional[int] = None,
    urgent: bool = False,
) -> bool:
    """判断当前是否处于夜间静音时段（默认 00:00~08:00，urgent=True 时直通不拦截，零副作用只读）。"""
    if urgent:
        return False
    mh = _resolve_memory_home(memory_home)
    dt = _coerce_bj_datetime(now_dt)
    s_h, e_h, _ = _read_quiet_window_readonly(mh, start_hour=start_hour, end_hour=end_hour)
    return _hour_in_quiet_window(dt.hour, s_h, e_h)


def _quiet_digest_path(memory_home: Optional[str] = None) -> str:
    return os.path.join(_resolve_memory_home(memory_home), "quiet_digest_queue.json")


def peek_quiet_digest_queue(memory_home: Optional[str] = None) -> List[Dict[str, Any]]:
    """只读查看当前夜间攒报队列（零副作用）。"""
    raw = _read_json_any_readonly(_quiet_digest_path(memory_home), [])
    return [dict(x) for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []


def enqueue_quiet_digest(
    category: str,
    summary: str,
    *,
    meta: Optional[Dict[str, Any]] = None,
    urgent: bool = False,
    now_dt: Optional[Any] = None,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """将夜间非紧急提醒静默存入 quiet_digest_queue.json，等早安统一合并汇总；urgent=True 时直接放行不压单。"""
    mh = _resolve_memory_home(memory_home)
    dt = _coerce_bj_datetime(now_dt)
    ts = int(dt.timestamp())
    clean_cat = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", str(category or "general")).strip("_")[:32] or "general"
    clean_sum = re.sub(r"\s+", " ", str(summary or "")).strip()[:240]
    if not clean_sum:
        return {"queued": False, "urgent": bool(urgent), "error": "empty_summary", "queue_size": len(peek_quiet_digest_queue(mh))}
    item: Dict[str, Any] = {
        "id": f"qd_{ts}_{uuid.uuid4().hex[:6]}",
        "ts": ts,
        "time": dt.strftime("%m-%d %H:%M"),
        "category": clean_cat,
        "summary": clean_sum,
        "meta": dict(meta) if isinstance(meta, dict) else {},
    }
    if urgent:
        return {
            "queued": False,
            "urgent": True,
            "send_immediately": True,
            "queue_size": len(peek_quiet_digest_queue(mh)),
            "item": item,
        }
    path = _quiet_digest_path(mh)
    with _QUIET_DIGEST_LOCK:
        cur_raw = _read_json_any_readonly(path, [])
        items = [x for x in cur_raw if isinstance(x, dict)] if isinstance(cur_raw, list) else []
        # 30 分钟内同类同摘要去重
        for ex in items[-10:]:
            if (
                str(ex.get("category") or "") == clean_cat
                and str(ex.get("summary") or "") == clean_sum
                and abs(ts - int(ex.get("ts") or 0)) <= 1800
            ):
                return {"queued": True, "deduped": True, "urgent": False, "queue_size": len(items), "item": ex}
        items.append(item)
        items = items[-50:]
        _atomic_write_json_safe(path, items)
        return {"queued": True, "deduped": False, "urgent": False, "queue_size": len(items), "item": item}


def flush_quiet_digest(
    memory_home: Optional[str] = None,
    *,
    now_dt: Optional[Any] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """静音时段结束后将夜间静默累积的条目合并为 1 份凝练早安批处理摘要并清空队列。"""
    mh = _resolve_memory_home(memory_home)
    dt = _coerce_bj_datetime(now_dt)
    in_quiet = is_quiet_hours(now_dt=dt, memory_home=mh)
    path = _quiet_digest_path(mh)
    with _QUIET_DIGEST_LOCK:
        cur_raw = _read_json_any_readonly(path, [])
        items = [x for x in cur_raw if isinstance(x, dict)] if isinstance(cur_raw, list) else []
        if in_quiet and not force:
            return {
                "flushed": False,
                "in_quiet_hours": True,
                "count": len(items),
                "summary_text": "",
                "items": [],
                "by_category": {},
            }
        if not items:
            return {
                "flushed": False,
                "in_quiet_hours": False,
                "count": 0,
                "summary_text": "",
                "items": [],
                "by_category": {},
            }
        by_category: Dict[str, List[Dict[str, Any]]] = {}
        for it in items:
            cat = str(it.get("category") or "general")
            by_category.setdefault(cat, []).append(it)
        lines: List[str] = [f"昨晚静音时段攒了 {len(items)} 件小事，早安一并汇报："]
        for cat, cat_items in by_category.items():
            lbl = _DIGEST_CATEGORY_LABELS.get(cat.lower(), cat)
            joined = "；".join(f"[{x.get('time', '')}] {x.get('summary', '')}" for x in cat_items[:6])
            extra = f"（另有 {len(cat_items) - 6} 条）" if len(cat_items) > 6 else ""
            lines.append(f"- {lbl}（{len(cat_items)}）：{joined}{extra}")
        summary_text = "\n".join(lines)
        _atomic_write_json_safe(path, [])
        return {
            "flushed": True,
            "in_quiet_hours": False,
            "count": len(items),
            "summary_text": summary_text,
            "items": items,
            "by_category": by_category,
            "flushed_at": int(dt.timestamp()),
            "flushed_time": dt.strftime("%Y-%m-%d %H:%M"),
        }


# ==================== S02 生活状态 → QQ 在线状态映射 ====================

def map_life_state_to_qq_online_status(
    state: Optional[Dict[str, Any]] = None,
    memory_home: Optional[str] = None,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """将小汐当前生活/专注/睡眠状态干净映射为 OneBot/NapCat QQ 在线状态载荷（纯只读）。

    返回：{status, ext_status, battery_status, diy_text, emoji_id, label}
    """
    ts = float(now) if now is not None else _now_ts()
    mh = _resolve_memory_home(memory_home)
    state_provided = isinstance(state, dict)
    st = state if state_provided else _read_kv_readonly(
        mh, "life_state", legacy_file=os.path.join(mh, "life_state.json")
    )
    if not isinstance(st, dict):
        st = default_life_state(ts)

    energy = float(st.get("energy", 78.0))
    bat = int(round(_clamp(energy, 5.0, 100.0)))

    # 收集显式活动线索与近 45 分钟内的近期活动摘要
    explicit_tokens: List[str] = []
    for k in ("current_activity", "active_activity", "activity", "active_focus_activity", "active_focus_detail", "status_activity"):
        v = str(st.get(k) or "").strip()
        if v:
            explicit_tokens.append(v)
    rb = st.get("recent_activity_brief")
    if isinstance(rb, dict):
        rb_ts = float(rb.get("ts") or 0.0)
        if rb_ts <= 0.0 or abs(ts - rb_ts) <= 45 * 60.0:
            for k in ("kind", "summary"):
                v = str(rb.get(k) or "").strip()
                if v:
                    explicit_tokens.append(v)
    activity_blob = " ".join(explicit_tokens).lower()

    # 1. 睡眠态判定
    sleep_state = str(st.get("sleep_state") or "awake").strip().lower()
    sleep_until = float(st.get("sleep_until") or 0.0)
    explicit_sleeping = (sleep_state == "sleeping" and (sleep_until <= 0.0 or ts < sleep_until)) or bool(
        re.search(r"\b(sleep|sleeping|nap|bedtime_sleep)\b|睡觉|午睡|晚安|休眠", activity_blob)
    )
    if not explicit_sleeping and (not state_provided) and (not activity_blob) and is_quiet_hours(now_dt=ts, memory_home=mh):
        explicit_sleeping = True
    if explicit_sleeping:
        return {
            "status": 10,
            "ext_status": 1016,
            "battery_status": bat,
            "diy_text": "呼呼大睡中，晚安~",
            "emoji_id": "8",
            "label": "睡觉/晚安",
        }

    # 2. 游戏 / 学马仕 / MC
    if re.search(r"\b(game|gaming|gakumas|mc|minecraft|numen|phone_play|play_game)\b|学马仕|打游戏|游戏中|联机|方块世界", activity_blob):
        if "学马仕" in activity_blob or "gakumas" in activity_blob:
            diy = "在玩学马仕中~"
        elif re.search(r"\b(mc|minecraft|numen)\b|方块", activity_blob):
            diy = "在MC方块世界探险中~"
        else:
            diy = "沉浸打游戏中~"
        return {
            "status": 10,
            "ext_status": 1017,
            "battery_status": bat,
            "diy_text": diy,
            "emoji_id": "182",
            "label": "游戏中",
        }

    # 3. 刷 B 站 / 看片 / 追剧
    if re.search(r"\b(bili|bilibili|bili_watch|watch_bili|video)\b|b站|看片|追剧|刷视频", activity_blob):
        return {
            "status": 10,
            "ext_status": 1021,
            "battery_status": bat,
            "diy_text": "刷B站追剧摸鱼中~",
            "emoji_id": "179",
            "label": "追剧中/摸鱼",
        }

    # 4. 画画 / 涂鸦 / 创作
    if re.search(r"\b(draw|drawing|doodle|paint|sketch|selfie|toy|art)\b|画画|涂鸦|创作|插画|自拍|写诗", activity_blob):
        return {
            "status": 10,
            "ext_status": 2000,
            "battery_status": bat,
            "diy_text": "灵感爆发创作画画中~",
            "emoji_id": "175",
            "label": "创作中",
        }

    # 5. 忙碌 / 写代码 / 学习 / 深度琢磨
    if re.search(r"\b(busy|coding|code|github|github_read|ponder|curiosity|study|work|debug|task|diary|weekly_reflection)\b|写代码|学习|工作|琢磨|排查|日记", activity_blob):
        return {
            "status": 50,
            "ext_status": 1018,
            "battery_status": bat,
            "diy_text": "认真写代码学习工作中~",
            "emoji_id": "181",
            "label": "学习工作中",
        }

    # 6. 默认空闲在线
    return {
        "status": 10,
        "ext_status": 0,
        "battery_status": bat,
        "diy_text": "在深海小屋在线摸鱼~",
        "emoji_id": "144",
        "label": "在线",
    }


# ==================== A10 纯只读「为何此刻未主动」全景诊断 ====================

def _next_quiet_end_dt(dt_bj: datetime.datetime, start_h: int, end_h: int) -> datetime.datetime:
    target = dt_bj.replace(hour=end_h, minute=0, second=0, microsecond=0)
    if target <= dt_bj:
        target += datetime.timedelta(days=1)
    return target


def diagnose_proactive_state(
    memory_home: Optional[str] = None,
    *,
    now: Optional[float] = None,
    max_unanswered: int = 2,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """A10 纯只读全景诊断（0 LLM 调用、0 磁盘写入副作用）：一键透视此刻为何未触发主动发言及下次预计窗口。"""
    mh = _resolve_memory_home(memory_home)
    dt_bj = _coerce_bj_datetime(now)
    ts = dt_bj.timestamp()
    eff_cfg = cfg if isinstance(cfg, dict) else {}

    # 1. 只读加载 life_state 与 self_prefs（不写盘、不建库）
    raw_st = _read_kv_readonly(mh, "life_state", legacy_file=os.path.join(mh, "life_state.json"))
    has_persisted_state = isinstance(raw_st, dict)
    st = dict(raw_st) if has_persisted_state else default_life_state(ts)

    raw_prefs = _read_kv_readonly(mh, "self_prefs", legacy_file=os.path.join(mh, "self_prefs.json"))
    prefs = default_prefs()
    if isinstance(raw_prefs, dict):
        for k, spec in PREFS_SCHEMA.items():
            if k in raw_prefs:
                try:
                    v = int(raw_prefs[k]) if spec["type"] == "int" else float(raw_prefs[k])
                    prefs[k] = int(_clamp(v, spec["min"], spec["max"])) if spec["type"] == "int" else round(_clamp(v, spec["min"], spec["max"]), 3)
                except Exception:
                    pass

    # 2. 静音时段与睡眠/专注态
    q_start, q_end, q_src = _read_quiet_window_readonly(mh)
    in_quiet = _hour_in_quiet_window(dt_bj.hour, q_start, q_end)
    sleep_state = str(st.get("sleep_state") or "awake")
    sleep_until = float(st.get("sleep_until") or 0.0)
    manual_sleeping = sleep_state == "sleeping" and (sleep_until <= 0.0 or ts < sleep_until)
    asleep = manual_sleeping or in_quiet
    sleep_reason = (
        str(st.get("sleep_reason") or "真睡眠回血中")
        if manual_sleeping
        else (f"夜间静音时段（{q_start:02d}:00~{q_end:02d}:00）" if in_quiet else "")
    )
    wake_time_str = (
        _coerce_bj_datetime(sleep_until).strftime("%Y-%m-%d %H:%M")
        if (manual_sleeping and sleep_until > 0)
        else (_next_quiet_end_dt(dt_bj, q_start, q_end).strftime("%Y-%m-%d %H:%M") if in_quiet else "")
    )

    energy = round(float(st.get("energy", 78.0)), 1)
    boredom = round(float(st.get("boredom", 18.0)), 1)
    valence = round(float(st.get("valence", 0.28)), 3)
    unanswered = int(st.get("unanswered_proactive", 0))
    backoff_mult = round(float(st.get("proactive_backoff_mult", 1.0)), 2)

    # 3. 冷却与空闲时长计算
    micro_debounce_sec = max(60, int(prefs.get("proactive_cooldown_min", 2)) * 60)
    eff_debounce_sec = max(micro_debounce_sec, 75 * 60) if unanswered >= 1 else micro_debounce_sec
    last_pro = float(st.get("last_proactive_at") or 0.0)
    last_master = float(st.get("last_master_chat_at") or ts)
    last_idle_gate = float(st.get("last_idle_gate_at") or 0.0)
    since_pro = max(0.0, ts - last_pro) if last_pro > 0 else 999999.0
    since_master = max(0.0, ts - last_master) if last_master > 0 else 0.0
    debounce_rem = max(0, int(math.ceil(eff_debounce_sec - since_pro))) if last_pro > 0 else 0
    idle_gate_rem = max(0, int(math.ceil(15 * 60 - (ts - last_idle_gate)))) if last_idle_gate > 0 else 0

    # B站外链冷却（只读复算）
    last_bili_share = float(st.get("last_bili_share_at") or 0.0)
    bili_share_ok = True
    bili_share_reason = ""
    if last_bili_share > 0 and (ts - last_bili_share) < 4 * 3600:
        bili_share_ok = False
        bili_share_reason = f"距上次推B站不足4小时（还剩{max(1, int((4 * 3600 - (ts - last_bili_share)) // 60))}分钟）"

    # 4. 到期念头 / 次日微计划 / 夜间攒报队列（全部只读）
    due_thoughts = [
        th for th in (st.get("thoughts") or [])
        if isinstance(th, dict) and th.get("status") in ("nascent", "waiting") and float(th.get("due_at") or 0.0) <= ts
    ]
    plans_raw = _read_json_any_readonly(os.path.join(mh, "next_day_plans.json"), [])
    pending_plans = [
        p for p in (plans_raw if isinstance(plans_raw, list) else [])
        if isinstance(p, dict) and str(p.get("status") or "").lower() == "pending"
    ]
    quiet_queue = peek_quiet_digest_queue(mh)

    # 5. 只读检查 emotion_state.json 中的活跃约定、疑心/轻酸 doubt 与未解决争执
    emo_raw = _read_json_any_readonly(os.path.join(mh, "emotion_state.json"), {})
    active_promises_cnt = 0
    active_doubt: Dict[str, Any] = {"active": False, "score": 0.0, "kind": "", "reason": ""}
    master_conflict = False
    if isinstance(emo_raw, dict):
        rels = emo_raw.get("relations")
        if isinstance(rels, dict):
            expire_sec = PROMISE_EXPIRE_DAYS * 86400.0
            for b in rels.values():
                if not isinstance(b, dict):
                    continue
                for p in (b.get("promises") or []):
                    if not isinstance(p, dict) or str(p.get("status") or "active") != "active":
                        continue
                    c_at = float(p.get("created_at") or ts)
                    exp_at = float(p.get("expires_at") or (c_at + expire_sec))
                    if ts < exp_at and (ts - c_at) < expire_sec:
                        active_promises_cnt += 1
            mb = rels.get("master")
            if not isinstance(mb, dict):
                mb = next((v for v in rels.values() if isinstance(v, dict) and v.get("is_master")), None)
            if isinstance(mb, dict):
                d_score = _decayed_doubt_score(
                    float(mb.get("doubt_score") or 0.0),
                    float(mb.get("doubt_ts") or 0.0),
                    ts,
                    str(mb.get("doubt_kind") or ""),
                )
                active_doubt = {
                    "active": d_score >= DOUBT_PROMPT_THRESHOLD,
                    "score": d_score,
                    "kind": str(mb.get("doubt_kind") or "") if d_score > 0 else "",
                    "reason": str(mb.get("doubt_reason") or "") if d_score > 0 else "",
                }
                ev = mb.get("event")
                if isinstance(ev, dict) and ev.get("needs_repair") and not ev.get("user_reconciled"):
                    exp = float(ev.get("expires_at") or 0.0)
                    if exp <= 0 or ts < exp:
                        master_conflict = True

    # 6. 只读检查每日预算（不建库、仅在 usage_telemetry.sqlite 已存在时查询）
    tel = st.get("telemetry") if isinstance(st.get("telemetry"), dict) else {}
    daily_limit_usd = float(eff_cfg.get("daily_api_budget_usd", 2.0) or 2.0)
    monthly_limit_usd = float(eff_cfg.get("monthly_api_budget_usd", 35.0) or 35.0)
    budget_info: Dict[str, Any] = {
        "todayUsd": 0.0,
        "dailyLimitUsd": daily_limit_usd,
        "monthUsd": 0.0,
        "monthlyLimitUsd": monthly_limit_usd,
        "todayCalls": 0,
        "blocked": False,
        "blockReason": "",
        "proactiveSentToday": int(tel.get("proactive_sent") or 0),
        "proactiveSilentToday": int(tel.get("proactive_silent") or 0),
    }
    usage_db_path = os.path.join(mh, "usage_telemetry.sqlite")
    if os.path.isfile(usage_db_path):
        try:
            from usage_telemetry import get_api_spend_status

            sp = get_api_spend_status(
                mh, daily_limit_usd=daily_limit_usd, monthly_limit_usd=monthly_limit_usd
            )
            if isinstance(sp, dict):
                budget_info.update(
                    {
                        "todayUsd": float(sp.get("todayUsd") or 0.0),
                        "monthUsd": float(sp.get("monthUsd") or 0.0),
                        "todayCalls": int(sp.get("todayCalls") or 0),
                        "blocked": bool(sp.get("blocked")),
                        "blockReason": str(sp.get("blockReason") or ""),
                    }
                )
        except Exception:
            pass

    # 7. 汇总当前阻塞原因与下次预计主动窗口
    blocking_reasons: List[str] = []
    wait_candidates: List[Tuple[float, str]] = []

    if manual_sleeping:
        blocking_reasons.append(f"真睡眠回血中（{sleep_reason}）")
        if sleep_until > ts:
            wait_candidates.append((sleep_until - ts, "等待真睡眠自然苏醒"))
    if in_quiet:
        blocking_reasons.append(f"处于夜间静音时段（{q_start:02d}:00~{q_end:02d}:00）")
        q_end_dt = _next_quiet_end_dt(dt_bj, q_start, q_end)
        wait_candidates.append((max(60.0, q_end_dt.timestamp() - ts), f"等待 {q_end:02d}:00 静音时段结束"))
    if budget_info["blocked"]:
        blocking_reasons.append(f"API 预算熔断：{budget_info['blockReason'] or '已达每日/每月上限'}")
    if energy < 20.0:
        blocking_reasons.append(f"精力过低（{energy}/100 < 20）")
        wait_candidates.append((max(300.0, (20.0 - energy) / 0.25 * 60.0), "等待精力回充至 20 以上"))
    if unanswered >= max_unanswered:
        blocking_reasons.append(f"已有 {unanswered}/{max_unanswered} 条主动消息未获回复，耐心等待不刷屏")
    if debounce_rem > 0:
        blocking_reasons.append(f"主动防连发冷却中（剩余 {debounce_rem} 秒）")
        wait_candidates.append((float(debounce_rem), "防连发冷却结束"))
    if since_master < 90.0:
        rem = int(math.ceil(90.0 - since_master))
        blocking_reasons.append(f"刚刚还在聊天（距上轮 {int(since_master)} 秒 < 90 秒）")
        wait_candidates.append((float(rem), "等待当前对话自然收口"))
    elif not due_thoughts:
        # 若无到期念头，检查是否满足随心开口窗（>=40m，或 boredom>=28 且 >=25m）
        idle_target = 25 * 60.0 if boredom >= 28.0 else 40 * 60.0
        if since_master < idle_target:
            rem_idle = max(1.0, idle_target - since_master)
            blocking_reasons.append(
                f"刚聊过约 {int(since_master // 60)} 分钟且无到期念头，暂处静默待机（需约 {int(idle_target // 60)} 分钟进入随心开口窗）"
            )
            wait_candidates.append((rem_idle, "进入随心开口空闲窗"))
        elif idle_gate_rem > 0:
            blocking_reasons.append(f"随心开口门卫 15 分钟节流中（剩余 {idle_gate_rem} 秒）")
            wait_candidates.append((float(idle_gate_rem), "随心开口门卫节流结束"))

    can_proactive_now = len(blocking_reasons) == 0
    if can_proactive_now:
        next_window = {
            "ready_now": True,
            "wait_seconds": 0,
            "next_ts": int(ts),
            "next_beijing_time": dt_bj.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": "当前条件已就绪，满足刺激或分享阈值即可主动开口",
        }
    elif budget_info["blocked"] or unanswered >= max_unanswered:
        block_why = "需等老大回复后再恢复主动" if unanswered >= max_unanswered else "需等待预算重置或调整预算上限"
        next_window = {
            "ready_now": False,
            "wait_seconds": None,
            "next_ts": None,
            "next_beijing_time": "",
            "reason": block_why,
        }
    else:
        max_wait, max_reason = max(wait_candidates, key=lambda x: x[0]) if wait_candidates else (120.0, "等待下一轮心跳巡检")
        next_ts = ts + max_wait
        next_dt = _coerce_bj_datetime(next_ts)
        next_window = {
            "ready_now": False,
            "wait_seconds": int(math.ceil(max_wait)),
            "next_ts": int(next_ts),
            "next_beijing_time": next_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": max_reason,
        }

    qq_status = map_life_state_to_qq_online_status(state=st, memory_home=mh, now=ts)
    rb = st.get("recent_activity_brief") if isinstance(st.get("recent_activity_brief"), dict) else None
    mood_lbl = "呼呼大睡回血中" if manual_sleeping else ("很困犯懒" if energy < 28 else ("闲得发慌" if boredom > 65 else ("心情很不错" if valence > 0.45 and energy > 60 else "平静自在")))

    summary = (
        "当前已满足主动发言基础条件，可在有真实念头/刺激时主动开口。"
        if can_proactive_now
        else f"当前未主动发言原因：{'；'.join(blocking_reasons)}。"
        + (f" 预计下次窗口：{next_window['next_beijing_time']}（{next_window['reason']}）。" if next_window.get("next_beijing_time") else f" {next_window['reason']}。")
    )

    return {
        "ok": True,
        "read_only": True,
        "llm_calls": 0,
        "beijing_time": dt_bj.strftime("%Y-%m-%d %H:%M:%S"),
        "beijing_date": dt_bj.strftime("%Y-%m-%d"),
        "beijing_hhmm": dt_bj.strftime("%H:%M"),
        "timestamp": int(ts),
        "has_persisted_state": has_persisted_state,
        "can_proactive_now": can_proactive_now,
        "blocking_reasons": blocking_reasons,
        "quiet_hours": {
            "active": in_quiet,
            "start_hour": q_start,
            "end_hour": q_end,
            "source": q_src,
        },
        "cooldowns": {
            "proactive_debounce_sec": micro_debounce_sec,
            "effective_debounce_sec": eff_debounce_sec,
            "since_last_proactive_sec": int(since_pro) if last_pro > 0 else None,
            "debounce_remaining_sec": debounce_rem,
            "idle_gate_remaining_sec": idle_gate_rem,
            "since_last_master_chat_sec": int(since_master),
            "unanswered_proactive": unanswered,
            "max_unanswered": max_unanswered,
            "backoff_mult": backoff_mult,
            "bili_share_ok": bili_share_ok,
            "bili_share_reason": bili_share_reason,
        },
        "sleep_and_focus": {
            "sleep_state": sleep_state,
            "asleep": asleep,
            "sleep_reason": sleep_reason,
            "sleep_until": sleep_until,
            "wake_time": wake_time_str,
            "energy": energy,
            "boredom": boredom,
            "valence": valence,
            "mood_label": mood_lbl,
            "qq_online_status": qq_status,
            "recent_activity": rb,
        },
        "daily_budget": budget_info,
        "due_thoughts_count": len(due_thoughts),
        "pending_next_day_plans_count": len(pending_plans),
        "pending_next_day_plans": pending_plans[:5],
        "quiet_digest_queue_count": len(quiet_queue),
        "active_promises_count": active_promises_cnt,
        "active_doubt": active_doubt,
        "master_needs_repair": master_conflict,
        "estimated_next_proactive_window": next_window,
        "summary": summary,
    }

