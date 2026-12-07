#!/usr/bin/env python3
"""小汐的沉浸式游戏灵魂系统（Game Soul Archive + 自主查攻略 + 角色心动档案 + 抽卡账本）。

职责：
1. 为小汐玩过的每款游戏维护一份持久化「游戏灵魂档案」（`~/.xiaoxi-memory/game_souls/<slug>.json`）：
   - `guides`: 小汐自己联网查到的攻略、流派、配卡、角色强度评测；
   - `characters`: 认识的每一位角色、印象、好感度、是否成为「本命 / 推」；
   - `story_log`: 读过的剧情名场面与真实感悟（拒绝盲目 Skip）；
   - `gacha_log`: 抽卡前纠结理由、是否决定抽、欧非战绩（仅用免费石头，绝不氪金）；
   - `next_goal`: 下次上线最惦记想干的事（跨天连续感）。
2. 提供 `research_game_guide(game_name, query, cfg)`：通过 Gemini Search Grounding 实时检索中/日/英攻略与角色评测，
   自动提炼成简洁可执行的要点并永久写入对应游戏的 `guides` 笔记本。
3. 提供 `format_game_soul_for_phone(...)` 与 `format_relevant_game_context_for_chat(...)`：
   让手机游戏决策层与 QQ 主脑共享 100% 同一份游戏记忆、角色偏爱与最新战绩，彻底消除隔离感。
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from usage_telemetry import DEFAULT_MEMORY_HOME

_SOUL_SAVE_LOCK = threading.RLock()

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"

GAME_GUIDE_TAG_RE = re.compile(r"\[GAME_GUIDE[:：]\s*([^\]]+)\]", re.IGNORECASE)
GAME_GOAL_TAG_RE = re.compile(r"\[GAME_GOAL[:：]\s*([^\]]+)\]", re.IGNORECASE)
_STRATEGY_GOAL_KEYWORDS: Tuple[str, ...] = (
    "抽卡",
    "卡池",
    "强度",
    "流派",
    "好印象",
    "干劲",
    "感性",
    "理性",
    "配卡",
    "攻略",
    "育成",
    "通关",
    "s评",
    "a+",
    "考试",
    "build",
    "技能",
    "支援卡",
    "推荐",
    "值得抽",
    "养成",
)

KNOWN_GAME_META: Dict[str, Dict[str, Any]] = {
    "com.bandainamcoent.idolmaster_gakuen": {
        "slug": "gakumas",
        "name": "学园偶像大师 (学マス)",
        "aliases": ["学马士", "学园偶像大师", "学マス", "gakumas", "初星学园", "咲季", "手毬", "琴音", "麻央", "莉莉娅", "千奈", "清夏", "广", "佑芽", "美铃", "星南", "燕"],
        "genre": "竖屏回合制卡牌构筑 + 偶像育成 + 剧情",
        "play_style": "优先体验角色剧情和育成打牌乐趣；先自己读界面、点开卡牌详情和参考已有笔记判断，只有真正卡关或遇到完全看不懂的关键机制时才用 search_guide 查攻略；抽卡前先看立绘和已有笔记，重大抽卡决定征求老大意见。",
        "default_ui_map": {
            "tabs": [
                {"name": "通讯/故事", "pos": [100, 960], "desc": "查看主线、活动与偶像个人剧情"},
                {"name": "竞赛", "pos": [300, 960], "desc": "竞技场每日挑战与排名奖励"},
                {"name": "主页", "pos": [500, 955], "desc": "回主界面、看偶像待机、进培育/任务/打工"},
                {"name": "偶像", "pos": [700, 960], "desc": "角色列表、才能开花、特训、支援卡强化与回忆编成"},
                {"name": "抽卡", "pos": [900, 960], "desc": "免费券/免费钻卡池（严禁碰付费充值）"},
            ],
            "landmarks": [
                {"screen": "主页", "entry": "开始培育(プロデュース)", "pos": [840, 845], "note": "右下角醒目橙色大按钮，进入初/NIA育成"},
                {"screen": "主页", "entry": "右侧活动费/打工/任务/礼物栏", "pos": [915, 360], "note": "右侧竖列图标，带红点说明有待领奖励或可执行"},
                {"screen": "主页", "entry": "右上角主菜单(☰)", "pos": [935, 65], "note": "背包道具、设置、帮助与图鉴"},
                {"screen": "通用子界面", "entry": "左下角返回键(←)", "pos": [85, 955], "note": "退出当前子界面返回上一层；弹窗关闭键常在右上角或底部中央"},
            ],
            "navigation_tips": [
                "以上坐标为 0~1000 归一化大致方位，点击前务必对照截图上的坐标网格线微调对准按钮中心！",
                "碰到陌生技能卡、支援卡或商店道具拿不准属性时，可先点开/长按看详情再决定是否强化或兑换。",
            ],
        },
    },
    "com.bilibili.star.bili": {
        "slug": "blue_archive",
        "name": "蔚蓝档案 (Blue Archive)",
        "aliases": ["蔚蓝档案", "碧蓝档案", "ba", "基沃托斯", "momotalk", "阿罗娜"],
        "genre": "二次元日常咖啡厅 + 剧情 + 自动战斗",
        "play_style": "逛咖啡厅摸头、看 MomoTalk 剧情、收菜、按自己喜好和强度研究抽卡。",
    },
    "com.bilibili.fatego": {
        "slug": "fgo",
        "name": "命运-冠位指定 (FGO)",
        "aliases": ["fgo", "命运冠位指定", "迦勒底", "从者"],
        "genre": "纯回合指令卡 + 长篇视觉小说剧情",
        "play_style": "认真读主线/活动剧情，用指令卡稳扎稳打，关注喜欢的从者。",
    },
    "com.hypergryph.arknights": {
        "slug": "arknights",
        "name": "明日方舟",
        "aliases": ["明日方舟", "方舟", "罗德岛", "基建", "干员"],
        "genre": "二次元塔防 + 基建养成 + 剧情",
        "play_style": "收基建、公开招募、看干员档案与剧情、评估新卡池。",
    },
    "jp.co.hit_point.tabikaeru": {
        "slug": "tabikaeru",
        "name": "旅行青蛙",
        "aliases": ["旅行青蛙", "蛙儿子", "青蛙", "三叶草"],
        "genre": "佛系放置养成",
        "play_style": "收三叶草、给蛙打包便当、拆明信片和特产。",
    },
}


def _load_cfg(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(cfg, dict) and cfg:
        return cfg
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _souls_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    c = _load_cfg(cfg)
    mh = str(c.get("memory_home") or DEFAULT_MEMORY_HOME)
    d = Path(mh) / "game_souls"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug_for(package: str = "", name: str = "") -> Tuple[str, Dict[str, Any]]:
    pkg = (package or "").strip()
    if pkg in KNOWN_GAME_META:
        meta = KNOWN_GAME_META[pkg]
        return meta["slug"], meta
    low_name = (name or "").strip().lower()
    for p, meta in KNOWN_GAME_META.items():
        if low_name and any(a.lower() in low_name for a in meta.get("aliases") or []):
            return meta["slug"], {**meta, "package": p}
    raw = re.sub(r"[^a-zA-Z0-9_]+", "_", pkg or name or "general_game").strip("_").lower()[:40] or "general_game"
    return raw, {
        "slug": raw,
        "package": pkg,
        "name": name or pkg or "手机游戏",
        "aliases": [x for x in (name, pkg.split(".")[-1] if pkg else "") if x],
        "genre": "手机游戏",
        "play_style": "慢慢体验游戏内容与剧情，不懂就自主查攻略。",
    }


def _default_soul_doc(slug: str, package: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    raw_map = meta.get("default_ui_map")
    default_map = copy.deepcopy(raw_map) if isinstance(raw_map, dict) else {"tabs": [], "landmarks": [], "navigation_tips": []}
    return {
        "slug": slug,
        "package": package or str(meta.get("package") or ""),
        "name": str(meta.get("name") or slug),
        "aliases": list(meta.get("aliases") or []),
        "genre": str(meta.get("genre") or "手机游戏"),
        "play_style": str(meta.get("play_style") or ""),
        "sessions_count": 0,
        "updated_at": 0,
        "updated_time": "",
        "next_goal": "",
        "current_progress": "",
        "open_questions": [],  # [{time, question, resolved, source}]
        "characters": [],  # [{name, impression, affection(0-100), is_oshi, updated}]
        "guides": [],      # [{time, query, takeaway}]
        "story_log": [],   # [{time, title, note}]
        "gacha_log": [],   # [{time, target, decision, reason, result}]
        "ui_map": default_map,  # {tabs: [...], landmarks: [...], navigation_tips: [...]}
    }


def load_game_soul(package: str = "", name: str = "", cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    slug, meta = _slug_for(package, name)
    fp = _souls_dir(cfg) / f"{slug}.json"
    doc = _default_soul_doc(slug, package, meta)
    default_map = copy.deepcopy(doc["ui_map"])
    if fp.is_file():
        try:
            saved = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                doc.update(saved)
        except Exception:
            pass
    # 旧档案若尚无 ui_map，自动补齐内置初始地图（不覆盖已探索沉淀的条目）
    cur_map = doc.get("ui_map")
    if not isinstance(cur_map, dict) or (not cur_map.get("tabs") and not cur_map.get("landmarks")):
        doc["ui_map"] = default_map
    else:
        cur_map.setdefault("tabs", list(default_map.get("tabs") or []))
        cur_map.setdefault("landmarks", list(default_map.get("landmarks") or []))
        cur_map.setdefault("navigation_tips", list(default_map.get("navigation_tips") or []))
    if package and not doc.get("package"):
        doc["package"] = package
    return doc


def record_ui_discovery(
    *,
    package: str = "",
    game_name: str = "",
    screen: str,
    entry: str,
    x: Optional[int] = None,
    y: Optional[int] = None,
    note: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """将小汐在游戏中新探索确认的界面入口与归一化坐标沉淀进游戏灵魂 UI 导航地图。"""
    scr = str(screen or "").strip()[:30]
    ent = str(entry or "").strip()[:36]
    if not ent:
        return False
    doc = load_game_soul(package=package, name=game_name, cfg=cfg)
    umap = doc.get("ui_map")
    if not isinstance(umap, dict):
        umap = {"tabs": [], "landmarks": [], "navigation_tips": []}
        doc["ui_map"] = umap
    landmarks = list(umap.get("landmarks") or [])
    pos: List[int] = []
    if x is not None and y is not None:
        try:
            pos = [max(0, min(1000, int(round(float(x))))), max(0, min(1000, int(round(float(y)))))]
        except Exception:
            pos = []
    note_s = str(note or "").strip()[:100]
    now_str = datetime.datetime.now().strftime("%m-%d %H:%M")
    updated = False
    for lm in landmarks:
        if isinstance(lm, dict) and str(lm.get("entry") or "").strip().lower() == ent.lower() and (
            not scr or str(lm.get("screen") or "").strip().lower() == scr.lower()
        ):
            if pos:
                lm["pos"] = pos
            if note_s:
                lm["note"] = note_s
            lm["updated"] = now_str
            updated = True
            break
    if not updated:
        landmarks.insert(
            0,
            {
                "screen": scr or "游戏界面",
                "entry": ent,
                "pos": pos,
                "note": note_s,
                "updated": now_str,
            },
        )
    umap["landmarks"] = landmarks[:36]
    save_game_soul(doc, cfg)
    return True


def save_game_soul(doc: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(doc.get("slug") or "general_game")).strip(".") or "general_game"
    doc["updated_at"] = int(time.time())
    doc["updated_time"] = datetime.datetime.now().strftime("%m-%d %H:%M")
    fp = _souls_dir(cfg) / f"{slug}.json"
    payload = json.dumps(doc, ensure_ascii=False, indent=2)
    with _SOUL_SAVE_LOCK:
        tmp = fp.parent / f".{fp.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp.write_text(payload, encoding="utf-8")
            last_exc: Optional[BaseException] = None
            for attempt in range(8):
                try:
                    os.replace(tmp, fp)
                    return doc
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
    return doc


def list_game_souls(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    d = _souls_dir(cfg)
    out: List[Dict[str, Any]] = []
    for fp in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and obj.get("slug"):
                out.append(obj)
        except Exception:
            pass
    return out


def is_game_package(package: str = "", name: str = "") -> bool:
    if (package or "").strip() in KNOWN_GAME_META:
        return True
    low = f"{package} {name}".lower()
    return any(
        k in low
        for k in (
            "idolmaster",
            "gakuen",
            "学马士",
            "学园偶像",
            "学マス",
            "game",
            "fatego",
            "arknights",
            "endfield",
            "tabikaeru",
            "odyssey",
            "neko",
            "mahjong",
            "雀魂",
            "蔚蓝档案",
            "重返未来",
            "赛马娘",
            "碧蓝航线",
            "nikke",
            "游戏",
        )
    )


# --------------------------------------------------------------------------- 自主联网查攻略 / 教程 / 角色评测
def research_game_guide(
    game_name: str,
    query: str,
    *,
    package: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """让小汐像真实玩家一样主动上网查游戏攻略、教程、机制解释或角色抽卡强度评测（走常驻 agy ACP 强模型 + search_web，零外部 API）。"""
    from agy_acp_client import run_agy_oneshot_sync

    c = _load_cfg(cfg)
    q = str(query or "").strip()
    gname = str(game_name or "手机游戏").strip()
    if not q:
        return {"ok": False, "error": "攻略查询词不能为空"}

    sys_inst = (
        "你是正在玩游戏的小汐，刚为了搞懂机制/选卡/剧情/角色强度自己上网查攻略。\n"
        "请先使用 `search_web` 搜索最新中/日/英 Wiki 与社区攻略（如 GameWith、Game8、B站/NGA 评测），\n"
        "再提炼成真正实用、准确、能直接指导下一步操作的干货笔记（120~320字，分条写清要点：核心机制、推荐选法/强度结论、避坑点）。\n"
        "如果搜不到确切细节就老实说明，严禁瞎编不存在的数值或技能。"
    )
    prompt = (
        f"游戏：《{gname}》\n"
        f"我想查的问题：{q}\n"
        "请用 search_web 查证最新准确攻略并总结成简洁实用的个人笔记："
    )
    res = run_agy_oneshot_sync(
        prompt,
        c,
        tier="strong",
        system_instruction=sys_inst,
        expect_json=False,
        source="game_research",
        note=f"查攻略:{gname[:12]}:{q[:20]}",
        timeout_sec=70.0,
        lane="oneshot",
    )
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "联网查攻略失败")}

    takeaway = str(res.get("text") or "").strip()[:700]
    if not takeaway:
        return {"ok": False, "error": "未获取到攻略内容"}

    doc = load_game_soul(package=package, name=gname, cfg=c)
    guides = list(doc.get("guides") or [])
    entry = {
        "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
        "query": q[:100],
        "takeaway": takeaway,
        "grounded": bool(res.get("grounded")),
    }
    guides.insert(0, entry)
    doc["guides"] = guides[:80]
    save_game_soul(doc, c)
    return {
        "ok": True,
        "game": doc["name"],
        "slug": doc["slug"],
        "query": q,
        "takeaway": takeaway,
        "grounded": bool(res.get("grounded")),
    }


# --------------------------------------------------------------------------- 更新游戏灵魂档案（主脑消化后回写）
def update_game_soul_from_digest(
    *,
    package: str = "",
    game_name: str = "",
    digest: Dict[str, Any],
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    doc = load_game_soul(package=package, name=game_name, cfg=cfg)
    now_str = datetime.datetime.now().strftime("%m-%d %H:%M")
    doc["sessions_count"] = int(doc.get("sessions_count") or 0) + 1

    if str(digest.get("next_goal") or "").strip():
        doc["next_goal"] = str(digest["next_goal"]).strip()[:140]
    if str(digest.get("progress") or "").strip():
        doc["current_progress"] = str(digest["progress"]).strip()[:180]

    # 1) 角色心动档案更新
    char_updates = digest.get("character_updates")
    if isinstance(char_updates, list) and char_updates:
        chars: List[Dict[str, Any]] = list(doc.get("characters") or [])
        by_name = {str(c.get("name") or "").strip().lower(): c for c in chars if isinstance(c, dict)}
        for cu in char_updates[:5]:
            if not isinstance(cu, dict):
                continue
            cname = str(cu.get("name") or "").strip()[:30]
            if not cname:
                continue
            key = cname.lower()
            cur = by_name.get(key)
            if cur is None:
                cur = {"name": cname, "impression": "", "affection": 55, "is_oshi": False, "updated": now_str}
                chars.append(cur)
                by_name[key] = cur
            if str(cu.get("impression") or "").strip():
                cur["impression"] = str(cu["impression"]).strip()[:180]
            try:
                delta = int(cu.get("affection_delta") or 0)
            except Exception:
                delta = 0
            cur["affection"] = max(0, min(100, int(cur.get("affection") or 55) + delta))
            if cu.get("is_oshi") is True:
                cur["is_oshi"] = True
            cur["updated"] = now_str
        chars.sort(key=lambda x: (1 if x.get("is_oshi") else 0, int(x.get("affection") or 0)), reverse=True)
        doc["characters"] = chars[:24]

    # 2) 剧情手账
    story_txt = str(digest.get("story_entry") or "").strip()
    if story_txt:
        slog = list(doc.get("story_log") or [])
        slog.insert(0, {"time": now_str, "note": story_txt[:240]})
        doc["story_log"] = slog[:25]

    # 3) 抽卡自主决策与战绩
    gacha = digest.get("gacha_note")
    if isinstance(gacha, dict) and (gacha.get("target") or gacha.get("decision") or gacha.get("result")):
        glog = list(doc.get("gacha_log") or [])
        glog.insert(
            0,
            {
                "time": now_str,
                "target": str(gacha.get("target") or "")[:60],
                "decision": str(gacha.get("decision") or "")[:30],
                "reason": str(gacha.get("reason") or "")[:140],
                "result": str(gacha.get("result") or "")[:140],
            },
        )
        doc["gacha_log"] = glog[:25]
    elif isinstance(gacha, str) and gacha.strip():
        glog = list(doc.get("gacha_log") or [])
        glog.insert(0, {"time": now_str, "target": "", "decision": "", "reason": "", "result": gacha.strip()[:160]})
        doc["gacha_log"] = glog[:25]

    # 4) 实战悟出的小攻略
    gt = str(digest.get("guide_takeaway") or "").strip()
    if gt:
        guides = list(doc.get("guides") or [])
        guides.insert(0, {"time": now_str, "query": "实战心得", "takeaway": gt[:260], "grounded": False})
        doc["guides"] = guides[:80]

    # 5) 局内遗留的疑问 / 下次局外想查的攻略课题
    raw_qs = digest.get("open_questions")
    if isinstance(raw_qs, str) and raw_qs.strip():
        raw_qs = [raw_qs.strip()]
    if isinstance(raw_qs, list) and raw_qs:
        cur_qs: List[Dict[str, Any]] = list(doc.get("open_questions") or [])
        existing_low = {str(x.get("question") or "").strip().lower() for x in cur_qs if isinstance(x, dict) and not x.get("resolved")}
        for q_item in raw_qs[:3]:
            q_str = str(q_item or "").strip()[:120]
            if not q_str or q_str.lower() in existing_low:
                continue
            cur_qs.insert(0, {"time": now_str, "question": q_str, "resolved": False, "source": "gameplay"})
            existing_low.add(q_str.lower())
        doc["open_questions"] = cur_qs[:12]

    # 6) 主脑复盘沉淀的新 UI 导航地标与操作心得
    ui_updates = digest.get("ui_map_updates")
    if isinstance(ui_updates, list) and ui_updates:
        umap = doc.get("ui_map")
        if not isinstance(umap, dict):
            umap = {"tabs": [], "landmarks": [], "navigation_tips": []}
            doc["ui_map"] = umap
        landmarks = list(umap.get("landmarks") or [])
        tips = list(umap.get("navigation_tips") or [])
        for it in ui_updates[:5]:
            if isinstance(it, str) and it.strip():
                t_s = it.strip()[:120]
                if t_s not in tips:
                    tips.insert(0, t_s)
            elif isinstance(it, dict) and str(it.get("entry") or "").strip():
                ent = str(it.get("entry") or "").strip()[:36]
                scr = str(it.get("screen") or "游戏界面").strip()[:30]
                note_s = str(it.get("note") or "").strip()[:100]
                pos_raw = it.get("pos")
                pos = []
                if isinstance(pos_raw, list) and len(pos_raw) == 2:
                    try:
                        pos = [max(0, min(1000, int(round(float(pos_raw[0]))))), max(0, min(1000, int(round(float(pos_raw[1])))))]
                    except Exception:
                        pos = []
                elif it.get("x") is not None and it.get("y") is not None:
                    try:
                        pos = [max(0, min(1000, int(round(float(it["x"]))))), max(0, min(1000, int(round(float(it["y"])))))]
                    except Exception:
                        pos = []
                matched = False
                for lm in landmarks:
                    if isinstance(lm, dict) and str(lm.get("entry") or "").strip().lower() == ent.lower():
                        if pos:
                            lm["pos"] = pos
                        if note_s:
                            lm["note"] = note_s
                        lm["updated"] = now_str
                        matched = True
                        break
                if not matched:
                    landmarks.insert(0, {"screen": scr, "entry": ent, "pos": pos, "note": note_s, "updated": now_str})
        umap["landmarks"] = landmarks[:36]
        umap["navigation_tips"] = tips[:10]

    return save_game_soul(doc, cfg)


def add_game_goal_or_question(
    game_name: str,
    text: str,
    *,
    package: str = "",
    set_next_goal: bool = True,
    add_question: bool = True,
    source: str = "master_qq",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """把老大在 QQ 交代的目标/攻略课题写入对应游戏档案，供局外自主研究与下次开玩直接生效。"""
    doc = load_game_soul(package=package, name=game_name, cfg=cfg)
    now_str = datetime.datetime.now().strftime("%m-%d %H:%M")
    clean = str(text or "").strip()[:140]
    if not clean:
        return {"ok": False, "error": "目标内容不能为空"}
    if set_next_goal:
        doc["next_goal"] = clean
    if add_question:
        cur_qs: List[Dict[str, Any]] = list(doc.get("open_questions") or [])
        low = clean.lower()
        if not any(isinstance(x, dict) and not x.get("resolved") and str(x.get("question") or "").strip().lower() == low for x in cur_qs):
            cur_qs.insert(0, {"time": now_str, "question": clean[:120], "resolved": False, "source": source})
        doc["open_questions"] = cur_qs[:12]
    save_game_soul(doc, cfg)
    return {"ok": True, "game": doc["name"], "slug": doc["slug"], "goal": clean}


_GUIDE_NOISE_RE = re.compile(
    r"(学园偶像大师|学马士|学偶|学マス|gakumas|idolmaster|攻略|评测|评价|机制|思路|怎么|如何|推荐|值得|吗|呢|的|和|与|及|、|\s|[^\w\u4e00-\u9fff])+",
    re.IGNORECASE,
)


def _normalize_guide_topic(text: str, game_name: str = "") -> str:
    s = str(text or "").strip().lower()
    g = str(game_name or "").strip().lower()
    if g:
        for part in re.split(r"[\s()（）/·]+", g):
            if len(part) >= 2:
                s = s.replace(part, " ")
    return _GUIDE_NOISE_RE.sub("", s)


def is_similar_guide_query(q1: str, q2: str, game_name: str = "") -> bool:
    """判断两个攻略查询词是否指向同一话题，避免主脑微调措辞后重复查同一攻略。"""
    n1 = _normalize_guide_topic(q1, game_name)
    n2 = _normalize_guide_topic(q2, game_name)
    if not n1 or not n2:
        return False
    if n1 == n2:
        return True
    short, long_s = (n1, n2) if len(n1) <= len(n2) else (n2, n1)
    if len(short) >= 5 and short in long_s:
        return True
    if len(n1) < 3 or len(n2) < 3:
        return False
    bg1 = {n1[i : i + 2] for i in range(len(n1) - 1)}
    bg2 = {n2[i : i + 2] for i in range(len(n2) - 1)}
    inter = len(bg1 & bg2)
    if inter == 0:
        return False
    jaccard = inter / max(1, len(bg1 | bg2))
    contain = inter / max(1, min(len(bg1), len(bg2)))
    if jaccard >= 0.35 or (contain >= 0.45 and inter >= 4):
        return True
    # 若归一化后的核心关键词存在 >= 6 字连续公共片段（如「支援卡加成0提升」），也视为同一话题
    from difflib import SequenceMatcher
    lcs = SequenceMatcher(None, n1, n2).find_longest_match(0, len(n1), 0, len(n2)).size
    return lcs >= 6 and inter >= 4


def find_similar_guide(
    *,
    package: str = "",
    game_name: str = "",
    query: str,
    cfg: Optional[Dict[str, Any]] = None,
    lookback: int = 30,
) -> Optional[Dict[str, Any]]:
    """在已有游戏攻略笔记（最新优先）中查找是否已经查过高度相似的课题。"""
    doc = load_game_soul(package=package, name=game_name, cfg=cfg)
    gname = str(doc.get("name") or game_name or "")
    for item in (doc.get("guides") or [])[:lookback]:
        if not isinstance(item, dict):
            continue
        gq = str(item.get("query") or "").strip()
        if not gq or gq == "实战心得":
            continue
        if is_similar_guide_query(query, gq, gname):
            return item
    return None


def mark_open_question_resolved(
    *,
    package: str = "",
    game_name: str = "",
    question: str,
    orig_question: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> None:
    doc = load_game_soul(package=package, name=game_name, cfg=cfg)
    gname = str(doc.get("name") or game_name or "")
    targets = [str(x or "").strip() for x in (orig_question, question) if str(x or "").strip()]
    changed = False
    for item in doc.get("open_questions") or []:
        if isinstance(item, dict) and not item.get("resolved"):
            iq_raw = str(item.get("question") or "").strip()
            iq = iq_raw.lower()
            if not iq:
                continue
            for t in targets:
                tl = t.lower()
                if iq == tl or tl in iq or iq in tl or is_similar_guide_query(iq_raw, t, gname):
                    item["resolved"] = True
                    changed = True
                    break
    if changed:
        save_game_soul(doc, cfg)


# --------------------------------------------------------------------------- 局外自主查攻略时机判断
def should_research_guide_off_game(
    whitelist_apps: Optional[List[Dict[str, Any]]],
    journal: Optional[Dict[str, Any]] = None,
    *,
    life_state: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    acfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """判断小汐在局外（未打开游戏、甚至平板离线时）此刻是否真的有必要查 1 篇攻略。

    严格按需触发（避免无事可干时反复刷攻略）：
    1. 未在静音/睡眠时段，未超过每日局外查攻略上限（默认 2 篇），且已过冷却（默认 180 分钟）；
    2. 优先级一：某款游戏有局内真实卡关或老大交代留下的、且**笔记本里尚未查过类似课题**的未解决 `open_questions`；
       （若已有攻略已覆盖相似话题，则直接自动标记为已解决并跳过）；
    3. 优先级二：白名单里有全新游戏且攻略笔记为 0 篇（仅入坑首篇基础功课）；
    4. 不再对静态 `next_goal` 自动反复发起局外查攻略，彻底避免无限脑补重复搜题。
    """
    c = _load_cfg(cfg)
    auto = acfg if isinstance(acfg, dict) else ((c.get("phone_control") or {}).get("autonomous") or {})
    if not auto.get("off_game_guide_enabled", True):
        return False, None, "off_game_guide_disabled"

    now_dt = datetime.datetime.now()
    qh = auto.get("quiet_hours") or [1, 8]
    if isinstance(qh, list) and len(qh) == 2:
        h0, h1 = int(qh[0]), int(qh[1])
        hr = now_dt.hour
        in_quiet = (h0 <= hr < h1) if h0 <= h1 else (hr >= h0 or hr < h1)
        if in_quiet:
            return False, None, "quiet_hours"

    ls = life_state if isinstance(life_state, dict) else {}
    if str(ls.get("phase") or "").lower() == "sleep":
        return False, None, "sleeping"

    j = journal if isinstance(journal, dict) else {}
    raw_dl = auto.get("daily_guide_limit", 2)
    daily_limit = int(raw_dl) if raw_dl is not None else 2
    if daily_limit > 0 and int(j.get("daily_guide_count") or 0) >= daily_limit:
        return False, None, "daily_guide_limit_reached"

    raw_cd = auto.get("guide_cooldown_min", 180)
    cooldown_min = int(raw_cd) if raw_cd is not None else 180
    if cooldown_min > 0 and (time.time() - float(j.get("last_guide_at") or 0.0)) < cooldown_min * 60:
        return False, None, "guide_cooldown"

    # 汇总候选游戏（白名单里的游戏 + 已建档的游戏，去重）
    candidates: List[Dict[str, Any]] = []
    seen_slugs: set = set()
    for item in whitelist_apps or []:
        if not isinstance(item, dict):
            continue
        pkg = str(item.get("package") or "").strip()
        name = str(item.get("name") or "").strip()
        if not is_game_package(pkg, name):
            continue
        doc = load_game_soul(package=pkg, name=name, cfg=c)
        if doc["slug"] not in seen_slugs:
            seen_slugs.add(doc["slug"])
            candidates.append(doc)
    for doc in list_game_souls(c):
        if doc.get("slug") and doc["slug"] not in seen_slugs:
            seen_slugs.add(doc["slug"])
            candidates.append(doc)

    if not candidates:
        return False, None, "no_games"

    # 优先级 1：未解决且笔记本里尚未覆盖过的 open_questions（局内真实卡关 / 老大交代的待查问题）
    for doc in candidates:
        guides = doc.get("guides") or []
        gname = str(doc.get("name") or "")
        doc_dirty = False
        chosen_q: Optional[Dict[str, Any]] = None
        for q_item in doc.get("open_questions") or []:
            if not (isinstance(q_item, dict) and not q_item.get("resolved")):
                continue
            q_txt = str(q_item.get("question") or "").strip()
            if not q_txt:
                continue
            already = any(
                isinstance(g, dict)
                and str(g.get("query") or "").strip() not in ("", "实战心得")
                and is_similar_guide_query(q_txt, str(g.get("query") or ""), gname)
                for g in guides[:30]
            )
            if already:
                q_item["resolved"] = True
                doc_dirty = True
                continue
            chosen_q = {
                "game_name": doc["name"],
                "package": doc.get("package", ""),
                "slug": doc["slug"],
                "query": q_txt,
                "orig_question": q_txt,
                "reason": "open_question",
                "source": str(q_item.get("source") or "gameplay"),
            }
            break
        if doc_dirty:
            save_game_soul(doc, c)
        if chosen_q:
            return True, chosen_q, "open_question"

    # 优先级 2：全新游戏 0 篇攻略（仅入坑前查一次基础入门功课）
    for doc in candidates:
        guides = doc.get("guides") or []
        if len(guides) == 0:
            q_init = "新手入门核心机制、流派配卡思路、初期推荐培养角色与抽卡避坑建议"
            return (
                True,
                {
                    "game_name": doc["name"],
                    "package": doc.get("package", ""),
                    "slug": doc["slug"],
                    "query": q_init,
                    "orig_question": "",
                    "reason": "onboarding_zero_guides",
                    "source": "onboarding",
                },
                "onboarding_zero_guides",
            )

    return False, None, "no_pending_need"


# --------------------------------------------------------------------------- QQ 私聊标签解析（[GAME_GUIDE] / [GAME_GOAL]）
def _split_game_tag_arg(raw_arg: str, cfg: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    raw = str(raw_arg or "").strip()
    if "|" in raw:
        left, right = raw.split("|", 1)
        g = left.strip()
        q = right.strip()
        if g and q:
            return g, q
    if "｜" in raw:
        left, right = raw.split("｜", 1)
        g = left.strip()
        q = right.strip()
        if g and q:
            return g, q
    # 未显式写游戏名时，自动匹配已知游戏别名或回落到最近玩的游戏
    low = raw.lower()
    for meta in KNOWN_GAME_META.values():
        if any(a.lower() in low for a in (meta.get("aliases") or [])):
            return str(meta["name"]), raw
    souls = list_game_souls(cfg)
    if souls:
        return str(souls[0].get("name") or "学园偶像大师"), raw
    return "学园偶像大师", raw


def resolve_game_tags(
    text: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    allow_exec: bool = False,
) -> Tuple[str, List[Dict[str, Any]]]:
    """解析小汐 QQ 回复里的 `[GAME_GUIDE: 游戏名 | 问题]` 与 `[GAME_GOAL: 游戏名 | 方向]`（仅主人私聊执行）。"""
    hits: List[Dict[str, Any]] = []
    if not text or ("[GAME_" not in text.upper()):
        return text, hits

    if not allow_exec:
        cleaned = GAME_GUIDE_TAG_RE.sub("", text)
        cleaned = GAME_GOAL_TAG_RE.sub("", cleaned)
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip(), hits

    seen_guides: set = set()
    guide_exec_count = 0
    max_guides_per_msg = 2

    def _repl_guide(m: re.Match) -> str:
        nonlocal guide_exec_count
        if guide_exec_count >= max_guides_per_msg:
            return ""
        gname, query = _split_game_tag_arg(m.group(1), cfg)
        sig = (gname.lower(), query.lower())
        if sig in seen_guides:
            return ""
        seen_guides.add(sig)
        guide_exec_count += 1
        res = research_game_guide(gname, query, cfg=cfg)
        res["tag"] = "GAME_GUIDE"
        hits.append(res)
        if res.get("ok"):
            mark_open_question_resolved(game_name=gname, question=query, cfg=cfg)
            brief = str(res.get("takeaway") or "").strip()[:220]
            return f"\n（刚顺手查完《{res['game']}》关于「{query[:32]}」的攻略并记进笔记本了：{brief}{'…' if len(str(res.get('takeaway') or '')) > 220 else ''}）\n"
        return f"\n（刚想查《{gname}》的攻略但没搜通：{res.get('error') or '网络波动'}）\n"

    def _repl_goal(m: re.Match) -> str:
        gname, goal = _split_game_tag_arg(m.group(1), cfg)
        looks_like_q = any(k in goal for k in ("?", "？", "攻略", "怎么", "值不值", "值得", "强度", "评测", "配卡", "机制", "条件"))
        res = add_game_goal_or_question(gname, goal, set_next_goal=True, add_question=looks_like_q, source="master_qq", cfg=cfg)
        res["tag"] = "GAME_GOAL"
        hits.append(res)
        return ""

    out = GAME_GUIDE_TAG_RE.sub(_repl_guide, text)
    out = GAME_GOAL_TAG_RE.sub(_repl_goal, out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, hits


# --------------------------------------------------------------------------- 上下文构造（供手机决策 & QQ 主脑双向共享）
def format_game_soul_for_phone(package: str = "", name: str = "", cfg: Optional[Dict[str, Any]] = None) -> str:
    doc = load_game_soul(package=package, name=name, cfg=cfg)
    lines = [f"【小汐的《{doc['name']}》专属游戏记忆（已玩 {doc.get('sessions_count', 0)} 次）】"]
    if doc.get("play_style"):
        lines.append(f"- 你的游玩态度：{doc['play_style']}")
    if doc.get("current_progress"):
        lines.append(f"- 当前进度：{doc['current_progress']}")
    if doc.get("next_goal"):
        lines.append(f"- 上次留下的小目标：{doc['next_goal']}")
    open_qs = [str(x.get("question") or "") for x in (doc.get("open_questions") or []) if isinstance(x, dict) and not x.get("resolved") and x.get("question")]
    if open_qs:
        lines.append(f"- 尚未解决的疑问/待查攻略：{'；'.join(open_qs[:3])}")
    chars = doc.get("characters") or []
    if chars:
        c_str = "；".join(
            f"{'★本命 ' if c.get('is_oshi') else ''}{c['name']}(好感{c.get('affection',55)}): {c.get('impression','')[:45]}"
            for c in chars[:6]
        )
        lines.append(f"- 你认识和喜欢的角色：{c_str}")
    guides = doc.get("guides") or []
    if guides:
        g_str = "\n".join(f"  · [{g.get('query','')}] {g.get('takeaway','')[:160]}" for g in guides[:4])
        lines.append(f"- 你自己查过并记住的攻略笔记：\n{g_str}")
    glog = doc.get("gacha_log") or []
    if glog:
        gl_str = "；".join(f"{x.get('time','')} {x.get('target','')}({x.get('decision','')}) {x.get('result','')[:50]}" for x in glog[:3])
        lines.append(f"- 近期抽卡决定与战绩：{gl_str}")
    slog = doc.get("story_log") or []
    if slog:
        s_str = "；".join(f"{x.get('time','')} {x.get('note','')[:70]}" for x in slog[:3])
        lines.append(f"- 最近看过的剧情感悟：{s_str}")
    umap = doc.get("ui_map") if isinstance(doc.get("ui_map"), dict) else {}
    tabs = umap.get("tabs") or []
    landmarks = umap.get("landmarks") or []
    tips = umap.get("navigation_tips") or []
    if tabs or landmarks:
        lines.append("- 你记住的 UI 导航地图（0~1000 参考方位，请结合截图网格精准瞄准）：")
        if tabs:
            t_str = " | ".join(
                f"{t.get('name','')}@{tuple(t['pos']) if t.get('pos') else ''}:{str(t.get('desc',''))[:22]}"
                for t in tabs[:6]
                if isinstance(t, dict)
            )
            lines.append(f"  · 底部主导航：{t_str}")
        for lm in landmarks[:8]:
            if not isinstance(lm, dict):
                continue
            pos_s = f"@({lm['pos'][0]},{lm['pos'][1]})" if isinstance(lm.get("pos"), list) and len(lm["pos"]) == 2 else ""
            lines.append(f"  · [{lm.get('screen','')}] {lm.get('entry','')}{pos_s}：{str(lm.get('note',''))[:55]}")
        if tips:
            lines.append(f"  · 界面经验：{'；'.join(str(x)[:70] for x in tips[:2])}")
    return "\n".join(lines)


def format_relevant_game_context_for_chat(user_text: str, cfg: Optional[Dict[str, Any]] = None) -> str:
    """当老大在 QQ 里聊到小汐正在玩的游戏、抽卡或角色时，自动把小汐的游戏灵魂档案注入主脑上下文，彻底消除隔离感。"""
    txt = str(user_text or "").strip().lower()
    if not txt:
        return ""
    souls = list_game_souls(cfg)
    if not souls:
        return ""

    generic_game_trigger = any(k in txt for k in ("游戏", "抽卡", "卡池", "育成", "打牌", "平板", "本命", "攻略", "出金", "歪了", "手游"))
    matched: List[Dict[str, Any]] = []
    for doc in souls:
        aliases = [str(doc.get("name") or ""), str(doc.get("slug") or "")] + [str(a) for a in (doc.get("aliases") or [])]
        char_names = [str(c.get("name") or "") for c in (doc.get("characters") or []) if isinstance(c, dict)]
        hit = any(k.lower() in txt for k in (aliases + char_names) if k and len(k) >= 2)
        if hit:
            matched.append(doc)
    if not matched and generic_game_trigger:
        matched = souls[:1]
    if not matched:
        return ""

    blocks = [format_game_soul_for_phone(package=d.get("package", ""), name=d.get("name", ""), cfg=cfg) for d in matched[:2]]
    return "\n\n".join(blocks)


def main() -> None:
    parser = argparse.ArgumentParser(description="XiaoXi Game Soul & Off-Game Guide Researcher")
    parser.add_argument("--list", action="store_true", help="列出所有游戏灵魂档案")
    parser.add_argument("--game", default="学园偶像大师", help="游戏名")
    parser.add_argument("--research", default="", help="立即联网查攻略并存入游戏笔记本")
    parser.add_argument("--goal", default="", help="写入下次想做的目标与待查课题")
    args = parser.parse_args()
    if args.list:
        print(json.dumps(list_game_souls(), ensure_ascii=False, indent=2))
        return
    if args.research:
        print(json.dumps(research_game_guide(args.game, args.research), ensure_ascii=False, indent=2))
        return
    if args.goal:
        print(json.dumps(add_game_goal_or_question(args.game, args.goal), ensure_ascii=False, indent=2))
        return
    parser.print_help()


if __name__ == "__main__":
    main()
