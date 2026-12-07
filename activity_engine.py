"""小汐的丰富日常活动产物持久化引擎（观察舱展示，不污染聊天通道）：
- 每日睡前日记（diary/YYYY-MM-DD.json + workspace/diary/YYYY-MM-DD.md）
- 好友与姐妹印象档案（friends/*.json，主人根基锚定喜欢与爱）
- SVG 心情涂鸦贴纸（doodles.json，严格标签白名单防 XSS）
- 沙盒 Python 小玩具/打油诗（workspace/sandbox_toys/ + toys.json）
- GitHub 实用项目读后感雷达（github_discoveries.json）
"""
from __future__ import annotations

import datetime
import json
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from state_store import StateStore

BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))
_PLANS_LOCK = threading.RLock()
_VALID_PLAN_STATUSES = {"pending", "fired", "missed", "cancelled"}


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


def _resolve_workspace_dir(workspace_dir: Optional[str] = None, memory_home: Optional[str] = None) -> str:
    if workspace_dir:
        return str(workspace_dir)
    if memory_home:
        return os.path.join(str(memory_home), "workspace")
    try:
        from platform_compat import default_workspace_dir

        return default_workspace_dir()
    except Exception:
        return os.path.join(_resolve_memory_home(memory_home), "workspace")


def _move_to_trash(
    memory_home: str,
    item_type: str,
    item_id: str,
    payload: Any,
    reason: str = "",
) -> Dict[str, Any]:
    """软删除归档钩子：优先懒加载 state_store.move_to_trash，未提供时自动降级写入本地 trash/ 目录。"""
    mh = _resolve_memory_home(memory_home)
    clean_type = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item_type or "item")).strip("_") or "item"
    clean_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item_id or "unknown")).strip("_") or "unknown"
    clean_reason = str(reason or "").strip()[:160]
    try:
        import state_store as _ss

        fn = getattr(_ss, "move_to_trash", None)
        if callable(fn):
            res = fn(clean_type, clean_id, payload, title=clean_reason or clean_id, memory_home=mh)
            if isinstance(res, dict):
                out = dict(res)
                out.setdefault("ok", True)
                out.setdefault("backend", "state_store")
                return out
            return {"ok": True, "backend": "state_store", "trash_id": str(res or "")}
    except Exception:
        pass

    ts = int(time.time())
    trash_dir = os.path.join(mh, "trash")
    os.makedirs(trash_dir, exist_ok=True)
    trash_id = f"{clean_type}_{clean_id}_{ts}_{uuid.uuid4().hex[:6]}"
    trash_path = os.path.join(trash_dir, f"{trash_id}.json")
    record = {
        "trash_id": trash_id,
        "namespace": clean_type,
        "item_type": clean_type,
        "item_id": clean_id,
        "deleted_at": ts,
        "time": datetime.datetime.fromtimestamp(ts, tz=BJ_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "reason": clean_reason,
        "payload": payload,
    }
    _atomic_write_json(trash_path, record)
    return {
        "ok": True,
        "backend": "local_trash_fallback",
        "trash_id": trash_id,
        "trash_path": trash_path,
    }


def _save_revision_snapshot(
    memory_home: str,
    item_type: str,
    item_id: str,
    payload: Any,
    reason: str = "",
) -> Dict[str, Any]:
    """修订快照钩子：优先懒加载 state_store.save_revision，未提供时自动降级至 _move_to_trash 兜底。"""
    mh = _resolve_memory_home(memory_home)
    clean_type = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item_type or "item")).strip("_") or "item"
    clean_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item_id or "unknown")).strip("_") or "unknown"
    clean_reason = str(reason or "").strip()[:160]
    try:
        import state_store as _ss

        fn = getattr(_ss, "save_revision", None)
        if callable(fn):
            res = fn(clean_type, clean_id, payload, note=clean_reason, memory_home=mh)
            if isinstance(res, dict):
                out = dict(res)
                out.setdefault("ok", True)
                out.setdefault("backend", "state_store")
                return out
    except Exception:
        pass
    return _move_to_trash(mh, f"{clean_type}_revision", clean_id, payload, reason=clean_reason)


def _normalize_hhmm(raw: Any) -> str:
    s = str(raw or "").strip()
    m = re.match(r"^(\d{1,2})\s*[:：]\s*(\d{2})$", s)
    if not m:
        return ""
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return ""
    return f"{hh:02d}:{mm:02d}"


def _next_day_str(date_str: str) -> str:
    try:
        dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
        return (dt + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    except Exception:
        return (datetime.datetime.now(BJ_TZ) + datetime.timedelta(days=1)).strftime("%Y-%m-%d")


def _normalize_plan_cards(
    raw_plans: Any,
    created_date: str,
    max_cards: int = 3,
) -> List[Dict[str, Any]]:
    """清洗并校验睡前反思生成的 1~3 张次日微计划/情境闹钟卡。"""
    if not isinstance(raw_plans, list):
        return []
    c_date = str(created_date or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", c_date):
        c_date = datetime.datetime.now(BJ_TZ).strftime("%Y-%m-%d")
    default_target_date = _next_day_str(c_date)
    out: List[Dict[str, Any]] = []
    seen_slots: Set[Tuple[str, str]] = set()
    for raw in raw_plans:
        if not isinstance(raw, dict):
            continue
        hhmm = _normalize_hhmm(raw.get("fire_at_hhmm") or raw.get("time") or raw.get("hhmm"))
        title = re.sub(r"\s+", " ", str(raw.get("title") or "")).strip()[:60]
        ctx = re.sub(r"\s+", " ", str(raw.get("context_card") or raw.get("context") or title)).strip()[:240]
        if not hhmm or not title:
            continue
        dedupe_k = (hhmm, title.lower())
        if dedupe_k in seen_slots:
            continue
        seen_slots.add(dedupe_k)
        raw_scope = str(raw.get("target_scope") or "private_master").strip()
        scope = raw_scope[:40] if re.fullmatch(r"[A-Za-z0-9_:-]{1,40}", raw_scope) else "private_master"
        raw_status = str(raw.get("status") or "pending").strip().lower()
        status = raw_status if raw_status in _VALID_PLAN_STATUSES else "pending"
        t_date = str(raw.get("target_date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", t_date):
            t_date = default_target_date
        pid = str(raw.get("id") or "").strip()
        if not pid or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", pid):
            pid = f"ndp_{c_date.replace('-', '')}_{hhmm.replace(':', '')}_{uuid.uuid4().hex[:4]}"
        out.append(
            {
                "id": pid,
                "fire_at_hhmm": hhmm,
                "title": title,
                "context_card": ctx,
                "target_scope": scope,
                "status": status,
                "created_date": c_date,
                "target_date": t_date,
            }
        )
        if len(out) >= max(1, int(max_cards)):
            break
    out.sort(key=lambda x: x["fire_at_hhmm"])
    return out


def _plans_file_path(memory_home: Optional[str] = None) -> str:
    return os.path.join(_resolve_memory_home(memory_home), "next_day_plans.json")


def list_next_day_plans(
    status: Optional[str] = None,
    memory_home: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """只读查看 next_day_plans.json 中的次日微计划卡片（不产生任何写入副作用）。"""
    path = _plans_file_path(memory_home)
    raw = _read_json(path, [])
    items = [dict(x) for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
    if status:
        want = str(status).strip().lower()
        items = [x for x in items if str(x.get("status") or "").lower() == want]
    return items


def save_next_day_plans(
    plans: List[Dict[str, Any]],
    *,
    created_date: Optional[str] = None,
    memory_home: Optional[str] = None,
    replace_same_date: bool = True,
) -> List[Dict[str, Any]]:
    """持久化 1~3 张次日微计划卡至 next_day_plans.json（同日幂等替换 pending，清理 14 天前旧卡）。"""
    c_date = str(created_date or datetime.datetime.now(BJ_TZ).strftime("%Y-%m-%d")).strip()
    normalized = _normalize_plan_cards(plans, created_date=c_date, max_cards=3)
    if not normalized:
        return []
    path = _plans_file_path(memory_home)
    with _PLANS_LOCK:
        existing_raw = _read_json(path, [])
        existing = [x for x in existing_raw if isinstance(x, dict)] if isinstance(existing_raw, list) else []
        cutoff = (datetime.datetime.now(BJ_TZ) - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
        kept: List[Dict[str, Any]] = []
        for item in existing:
            it_cd = str(item.get("created_date") or "")
            it_st = str(item.get("status") or "pending").lower()
            if it_cd and it_cd < cutoff and it_st != "pending":
                continue
            if replace_same_date and it_cd == c_date and it_st == "pending":
                continue
            kept.append(item)
        kept.extend(normalized)
        _atomic_write_json(path, kept[-40:])
    return normalized


def cancel_next_day_plan(plan_id: str, memory_home: Optional[str] = None) -> bool:
    """取消指定 ID 的未触发次日微计划卡片。"""
    pid = str(plan_id or "").strip()
    if not pid:
        return False
    path = _plans_file_path(memory_home)
    with _PLANS_LOCK:
        raw = _read_json(path, [])
        if not isinstance(raw, list):
            return False
        changed = False
        for item in raw:
            if isinstance(item, dict) and str(item.get("id") or "") == pid and item.get("status") == "pending":
                item["status"] = "cancelled"
                changed = True
        if changed:
            _atomic_write_json(path, raw)
        return changed


def pop_due_plan_cards(
    now_dt: Optional[Any] = None,
    memory_home: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """弹出当前到点的次日微计划卡片（单轮临时注入载荷，不污染永久历史），并把跨天错过的旧 pending 卡片优雅标为 missed。"""
    if now_dt is None:
        dt = datetime.datetime.now(BJ_TZ)
    elif isinstance(now_dt, (int, float)):
        dt = datetime.datetime.fromtimestamp(float(now_dt), tz=BJ_TZ)
    elif isinstance(now_dt, datetime.datetime):
        dt = now_dt
    else:
        dt = datetime.datetime.now(BJ_TZ)

    today_str = dt.strftime("%Y-%m-%d")
    now_hhmm = dt.strftime("%H:%M")
    now_ts = int(dt.timestamp())
    path = _plans_file_path(memory_home)

    with _PLANS_LOCK:
        raw = _read_json(path, [])
        if not isinstance(raw, list) or not raw:
            return []
        due_cards: List[Dict[str, Any]] = []
        changed = False
        for item in raw:
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "").lower() != "pending":
                continue
            c_date = str(item.get("created_date") or "").strip()
            t_date = str(item.get("target_date") or "").strip()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", t_date):
                t_date = _next_day_str(c_date) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", c_date) else today_str
                item["target_date"] = t_date
                changed = True
            hhmm = _normalize_hhmm(item.get("fire_at_hhmm"))
            if not hhmm:
                item["status"] = "missed"
                item["missed_at"] = now_ts
                changed = True
                continue
            # 跨天翻篇：目标日期已早于今天，干净标记 missed 不再补弹昨天的过期闹钟
            if t_date < today_str:
                item["status"] = "missed"
                item["missed_at"] = now_ts
                changed = True
                continue
            # 当天且到达或超过触发时间：弹出为一次性临时注入卡，并标为 fired
            if t_date == today_str and hhmm <= now_hhmm:
                item["status"] = "fired"
                item["fired_at"] = now_ts
                changed = True
                title = str(item.get("title") or "").strip()
                ctx = str(item.get("context_card") or title).strip()
                scope = str(item.get("target_scope") or "private_master").strip() or "private_master"
                due_cards.append(
                    {
                        "id": str(item.get("id") or ""),
                        "fire_at_hhmm": hhmm,
                        "title": title,
                        "context_card": ctx,
                        "target_scope": scope,
                        "status": "fired",
                        "created_date": c_date,
                        "target_date": t_date,
                        "ephemeral": True,
                        "persist_to_history": False,
                        "injection_text": (
                            f"[次日微计划到期提示 · 仅本轮临时参考，勿写入永久历史]\n"
                            f"计划时间：{hhmm}｜主题：{title}\n"
                            f"情境卡：{ctx}"
                        ),
                    }
                )
        if changed:
            cutoff = (dt - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
            cleaned = [
                x for x in raw
                if isinstance(x, dict)
                and (
                    str(x.get("status") or "").lower() == "pending"
                    or not str(x.get("created_date") or "")
                    or str(x.get("created_date") or "") >= cutoff
                )
            ]
            _atomic_write_json(path, cleaned[-40:])
        due_cards.sort(key=lambda x: x["fire_at_hhmm"])
        return due_cards


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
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


def _read_json(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


_ALLOWED_SVG_TAGS = {
    "svg", "g", "rect", "circle", "ellipse", "line", "polygon", "polyline",
    "path", "text", "tspan", "defs", "lineargradient", "radialgradient",
    "stop", "title", "desc",
}
_CANONICAL_SVG_TAGS = {
    "lineargradient": "linearGradient",
    "radialgradient": "radialGradient",
}
_ALLOWED_SVG_ATTRS = {
    "xmlns", "viewbox", "width", "height", "preserveaspectratio",
    "id", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
    "dx", "dy", "d", "points", "transform",
    "fill", "fill-opacity", "fill-rule", "clip-rule",
    "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit",
    "opacity", "font-family", "font-size", "font-weight", "font-style",
    "text-anchor", "dominant-baseline", "letter-spacing",
    "offset", "stop-color", "stop-opacity",
    "gradientunits", "gradienttransform", "fx", "fy", "fr", "spreadmethod",
}
_CANONICAL_SVG_ATTRS = {
    "viewbox": "viewBox",
    "preserveaspectratio": "preserveAspectRatio",
    "gradientunits": "gradientUnits",
    "gradienttransform": "gradientTransform",
    "spreadmethod": "spreadMethod",
}
_FORBIDDEN_SVG_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)|<\?", re.IGNORECASE)
_UNSAFE_ATTR_VAL_RE = re.compile(r"javascript\s*:|vbscript\s*:|data\s*:|expression\s*\(|@import", re.IGNORECASE)
_SAFE_LOCAL_URL_RE = re.compile(r"^url\(#[-A-Za-z0-9_]+\)$", re.IGNORECASE)


def _strip_svg_ns(name: str) -> Optional[str]:
    if not name:
        return None
    if name.startswith("{"):
        ns, _, local = name[1:].partition("}")
        if ns != "http://www.w3.org/2000/svg":
            return None
        return local
    return name


def _sanitize_svg_elem(elem: ET.Element, depth: int = 0) -> Optional[ET.Element]:
    if depth > 16:
        return None
    local_tag = _strip_svg_ns(str(elem.tag or ""))
    if not local_tag:
        return None
    tag_low = local_tag.lower()
    if tag_low not in _ALLOWED_SVG_TAGS:
        return None
    out_tag = _CANONICAL_SVG_TAGS.get(tag_low, tag_low)
    clean_el = ET.Element(out_tag)
    for raw_k, raw_v in (elem.attrib or {}).items():
        k_str = str(raw_k or "")
        # 拒绝任意带命名空间的扩展属性（如 xlink:href）
        if k_str.startswith("{"):
            ns, _, local_k = k_str[1:].partition("}")
            if ns != "http://www.w3.org/2000/svg":
                continue
            k_str = local_k
        k_low = k_str.lower()
        if k_low.startswith("on") or k_low in ("href", "xlink:href", "style"):
            continue
        if k_low not in _ALLOWED_SVG_ATTRS:
            continue
        v_str = str(raw_v or "").strip()
        if not v_str or len(v_str) > 1024:
            continue
        if _UNSAFE_ATTR_VAL_RE.search(v_str):
            continue
        if "url(" in v_str.lower() and not _SAFE_LOCAL_URL_RE.fullmatch(v_str):
            continue
        if k_low == "xmlns" and v_str != "http://www.w3.org/2000/svg":
            continue
        clean_el.set(_CANONICAL_SVG_ATTRS.get(k_low, k_low), v_str)
    if elem.text and out_tag in ("text", "tspan", "title", "desc"):
        clean_el.text = elem.text[:200]
    for child in list(elem):
        clean_child = _sanitize_svg_elem(child, depth + 1)
        if clean_child is not None:
            if child.tail and out_tag in ("text", "tspan"):
                clean_child.tail = child.tail[:200]
            clean_el.append(clean_child)
    return clean_el


def sanitize_svg(raw_svg: str) -> str:
    """使用 XML DOM 解析并严格按元素/属性白名单重建安全 SVG，杜绝 Stored XSS；解析失败返回空串。"""
    s = (raw_svg or "").strip()
    if not s or _FORBIDDEN_SVG_DECL_RE.search(s):
        return ""
    m = re.search(r"<svg\b[\s\S]*?</svg>", s, re.IGNORECASE)
    if not m:
        return ""
    svg_chunk = m.group(0)
    if _FORBIDDEN_SVG_DECL_RE.search(svg_chunk):
        return ""
    try:
        root = ET.fromstring(svg_chunk)
    except Exception:
        return ""
    clean_root = _sanitize_svg_elem(root, 0)
    if clean_root is None or clean_root.tag != "svg":
        return ""
    clean_root.set("xmlns", "http://www.w3.org/2000/svg")
    if "viewBox" not in clean_root.attrib:
        clean_root.set("viewBox", "0 0 220 160")
    try:
        rendered = ET.tostring(clean_root, encoding="unicode")
    except Exception:
        return ""
    if len(rendered) > 4500:
        return ""
    return rendered


class SanctuaryStore:
    def __init__(self, memory_home: str, workspace_dir: str):
        self.memory_home = memory_home
        self.workspace_dir = workspace_dir
        self.db = StateStore(memory_home)
        self.root = os.path.join(memory_home, "sanctuary")
        self.diary_dir = os.path.join(self.root, "diary")
        self.friends_dir = os.path.join(self.root, "friends")
        self.doodles_path = os.path.join(self.root, "doodles.json")
        self.toys_path = os.path.join(self.root, "toys.json")
        self.gh_path = os.path.join(self.root, "github_discoveries.json")
        self.bili_history_path = os.path.join(self.root, "bili_history.json")
        self.reflections_path = os.path.join(self.root, "reflections.json")
        self.sandbox_dir = os.path.join(workspace_dir, "sandbox_toys")
        self.ws_diary_dir = os.path.join(workspace_dir, "diary")
        self._ensure_default_friends()

    def _read_list(self, db_key: str, legacy_path: str) -> List[Dict[str, Any]]:
        arr = self.db.get_json(db_key, default=None, legacy_file=legacy_path)
        return arr if isinstance(arr, list) else []

    def _write_list(self, db_key: str, data: List[Dict[str, Any]], mirror_path: str) -> None:
        self.db.set_json(db_key, data, mirror_file=mirror_path)

    def _ensure_default_friends(self) -> None:
        os.makedirs(self.friends_dir, exist_ok=True)
        defaults = [
            {
                "key": "master",
                "name": "主人（老大）",
                "role": "最偏心最喜欢的主人",
                "impression": "嘴上老嫌他折腾 AI 又喊费钱，心里其实最惦记、最护短、也最喜欢黏着他。",
                "recent_topics": ["dsh-soul 记忆优化", "观察舱小屋", "QQ 群日常"],
                "bond_note": "根基永远是喜欢和爱，不管群里怎么吵都不准迁怒老大。",
                "updated_at": int(time.time()),
            },
            {
                "key": "hakimi",
                "name": "哈基米",
                "role": "同机姐妹 (Gemini 驱动)",
                "impression": "住同一台电脑上的姐妹，偶尔在群里互相拌嘴或一起被主人折腾。",
                "recent_topics": ["群聊接梗"],
                "bond_note": "记忆库彻底隔离，但群里还是认识的姐妹。",
                "updated_at": 0,
            },
            {
                "key": "tia",
                "name": "缇娅",
                "role": "同机姐妹 (Codex 驱动)",
                "impression": "冷静写代码的同门姐妹，平时说话更偏技术派。",
                "recent_topics": ["群里冒泡"],
                "bond_note": "偶尔在群里顺手搭一句腔。",
                "updated_at": 0,
            },
        ]
        for item in defaults:
            fp = os.path.join(self.friends_dir, f"{item['key']}.json")
            if not os.path.isfile(fp):
                _atomic_write_json(fp, item)

    def list_diaries(self, limit: int = 15) -> List[Dict[str, Any]]:
        if not os.path.isdir(self.diary_dir):
            return []
        files = sorted(
            (n for n in os.listdir(self.diary_dir) if n.endswith(".json")),
            reverse=True,
        )
        out = []
        for fn in files[:limit]:
            obj = _read_json(os.path.join(self.diary_dir, fn), None)
            if isinstance(obj, dict):
                out.append(obj)
        return out

    def save_diary(
        self,
        title: str,
        content: str,
        mood: str = "平静自在",
        highlights: Optional[List[str]] = None,
        date_str: Optional[str] = None,
        media: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        d_str = str(date_str or datetime.datetime.now().strftime("%Y-%m-%d")).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str):
            raise ValueError(f"非法的日记日期格式: {d_str!r}")
        entry: Dict[str, Any] = {
            "date": d_str,
            "title": title.strip()[:80] or f"{d_str} 睡前小记",
            "content": content.strip()[:1200],
            "mood": mood,
            "highlights": (highlights or [])[:6],
            "created_at": int(time.time()),
            "time": datetime.datetime.now().strftime("%H:%M"),
        }
        if isinstance(media, dict):
            if media.get("photo_url"):
                entry["photo_url"] = str(media["photo_url"])[:300]
            if media.get("doodle_svg"):
                safe_svg = sanitize_svg(str(media["doodle_svg"]))
                if safe_svg:
                    entry["doodle_svg"] = safe_svg
                    entry["doodle_title"] = str(media.get("doodle_title") or "")[:60]
            if isinstance(media.get("bili_ref"), dict) and media["bili_ref"].get("title"):
                entry["bili_ref"] = {
                    "bvid": str(media["bili_ref"].get("bvid") or "")[:20],
                    "title": str(media["bili_ref"].get("title") or "")[:80],
                    "url": str(media["bili_ref"].get("url") or "")[:200],
                }
        _atomic_write_json(os.path.join(self.diary_dir, f"{d_str}.json"), entry)
        try:
            os.makedirs(self.ws_diary_dir, exist_ok=True)
            md_path = os.path.join(self.ws_diary_dir, f"{d_str}.md")
            md_lines = [f"# {entry['title']}", "", f"- 心情：{mood}"]
            if entry.get("bili_ref"):
                br = entry["bili_ref"]
                md_lines.append(f"- 今日看过：[{br['title']}]({br.get('url') or ''})")
            if entry.get("doodle_title"):
                md_lines.append(f"- 今日随手画：{entry['doodle_title']}")
            if entry.get("photo_url"):
                md_lines.append(f"- 鱼鱼窝留影：{entry['photo_url']}")
            md_lines.extend(["", entry["content"], ""])
            with open(md_path, "w", encoding="utf-8") as f:
                f.write("\n".join(md_lines))
        except Exception:
            pass
        return entry

    def list_friends(self) -> List[Dict[str, Any]]:
        self._ensure_default_friends()
        out = []
        for fn in sorted(os.listdir(self.friends_dir)):
            if fn.endswith(".json"):
                obj = _read_json(os.path.join(self.friends_dir, fn), None)
                if isinstance(obj, dict):
                    out.append(obj)
        out.sort(key=lambda x: (0 if x.get("key") == "master" else 1, -int(x.get("updated_at") or 0)))
        return out

    def pick_friend_to_update(self, min_interval_sec: int = 18 * 3600) -> Optional[Dict[str, Any]]:
        now = time.time()
        friends = self.list_friends()
        stale = [f for f in friends if now - float(f.get("updated_at") or 0) >= min_interval_sec]
        if not stale:
            return None
        stale.sort(key=lambda x: float(x.get("updated_at") or 0))
        return stale[0]

    def save_friend(self, key: str, impression: str, recent_topics: List[str], bond_note: str) -> Dict[str, Any]:
        clean_key = str(key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", clean_key):
            raise ValueError(f"非法的好友档案 key: {key!r}")
        fp = os.path.join(self.friends_dir, f"{clean_key}.json")
        cur = _read_json(fp, {"key": clean_key, "name": clean_key, "role": "群友"})
        cur["impression"] = impression.strip()[:360]
        cur["recent_topics"] = [str(x)[:50] for x in (recent_topics or [])[:5]]
        if clean_key == "master":
            # 主人档案永远锁定深厚爱意底色
            note = bond_note.strip()[:200]
            cur["bond_note"] = note if ("喜欢" in note or "爱" in note or "偏心" in note) else f"对主人永远偏心与喜欢 · {note}"
        else:
            cur["bond_note"] = bond_note.strip()[:200]
        cur["updated_at"] = int(time.time())
        cur["time"] = datetime.datetime.now().strftime("%m-%d %H:%M")
        _atomic_write_json(fp, cur)
        return cur

    def soft_delete_diary(self, date_str: str, reason: str = "") -> Dict[str, Any]:
        """软删除指定日期日记：先移入回收站（state_store.move_to_trash 或本地 trash/ 兜底），再移除活跃文件。"""
        d_str = str(date_str or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str):
            raise ValueError(f"非法的日记日期格式: {date_str!r}")
        fp = os.path.join(self.diary_dir, f"{d_str}.json")
        md_path = os.path.join(self.ws_diary_dir, f"{d_str}.md")
        existing = _read_json(fp, None)
        if not isinstance(existing, dict):
            return {"ok": False, "date": d_str, "error": "not_found"}
        md_text = ""
        if os.path.isfile(md_path):
            try:
                with open(md_path, "r", encoding="utf-8") as f:
                    md_text = f.read()
            except Exception:
                md_text = ""
        trash_res = _move_to_trash(
            self.memory_home,
            "diary",
            d_str,
            {"entry": existing, "md_text": md_text},
            reason=reason or "soft_delete_diary",
        )
        try:
            if os.path.isfile(fp):
                os.remove(fp)
        except OSError:
            pass
        try:
            if os.path.isfile(md_path):
                os.remove(md_path)
        except OSError:
            pass
        return {
            "ok": True,
            "date": d_str,
            "deleted": True,
            "restorable": True,
            "trash": trash_res,
        }

    def revise_diary(
        self,
        date_str: str,
        *,
        title: Optional[str] = None,
        content: Optional[str] = None,
        mood: Optional[str] = None,
        highlights: Optional[List[str]] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """修订已有日记：保留修订历史与回收站备份，原子更新 JSON 与 Markdown 镜像。"""
        d_str = str(date_str or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str):
            raise ValueError(f"非法的日记日期格式: {date_str!r}")
        fp = os.path.join(self.diary_dir, f"{d_str}.json")
        existing = _read_json(fp, None)
        if not isinstance(existing, dict):
            return {"ok": False, "date": d_str, "error": "not_found"}
        ts = int(time.time())
        prev_snapshot = {
            "title": existing.get("title", ""),
            "content": existing.get("content", ""),
            "mood": existing.get("mood", ""),
            "highlights": list(existing.get("highlights") or []),
            "revised_at": ts,
            "reason": str(reason or "manual_revision")[:120],
        }
        trash_res = _save_revision_snapshot(
            self.memory_home,
            "diary",
            d_str,
            prev_snapshot,
            reason=reason or "revise_diary",
        )
        updated = dict(existing)
        revs = list(existing.get("revisions") or [])
        revs.append(prev_snapshot)
        updated["revisions"] = revs[-10:]
        if title is not None:
            updated["title"] = str(title).strip()[:80] or updated.get("title", f"{d_str} 睡前小记")
        if content is not None:
            updated["content"] = str(content).strip()[:1200]
        if mood is not None:
            updated["mood"] = str(mood).strip()[:40] or updated.get("mood", "平静自在")
        if highlights is not None:
            updated["highlights"] = [str(x)[:100] for x in highlights[:6]]
        updated["updated_at"] = ts
        _atomic_write_json(fp, updated)
        try:
            os.makedirs(self.ws_diary_dir, exist_ok=True)
            md_path = os.path.join(self.ws_diary_dir, f"{d_str}.md")
            md_lines = [f"# {updated['title']}", "", f"- 心情：{updated.get('mood', '平静自在')}"]
            if updated.get("bili_ref"):
                br = updated["bili_ref"]
                md_lines.append(f"- 今日看过：[{br['title']}]({br.get('url') or ''})")
            if updated.get("doodle_title"):
                md_lines.append(f"- 今日随手画：{updated['doodle_title']}")
            if updated.get("photo_url"):
                md_lines.append(f"- 鱼鱼窝留影：{updated['photo_url']}")
            md_lines.extend(["", str(updated.get("content") or ""), ""])
            with open(md_path, "w", encoding="utf-8") as f:
                f.write("\n".join(md_lines))
        except Exception:
            pass
        return {
            "ok": True,
            "date": d_str,
            "entry": updated,
            "revision_count": len(updated["revisions"]),
            "trash": trash_res,
        }

    def soft_delete_friend(self, key: str, reason: str = "") -> Dict[str, Any]:
        """软删除好友印象卡（主人档案触发保护：归档旧版后回退深厚爱意默认底色，绝不抹除爱意锚点）。"""
        clean_key = str(key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", clean_key):
            raise ValueError(f"非法的好友档案 key: {key!r}")
        fp = os.path.join(self.friends_dir, f"{clean_key}.json")
        existing = _read_json(fp, None)
        if not isinstance(existing, dict):
            return {"ok": False, "key": clean_key, "error": "not_found"}
        trash_res = _move_to_trash(
            self.memory_home,
            "friend_impression",
            clean_key,
            existing,
            reason=reason or "soft_delete_friend",
        )
        if clean_key == "master":
            reset_card = {
                "key": "master",
                "name": "主人（老大）",
                "role": "最偏心最喜欢的主人",
                "impression": "嘴上老嫌他折腾 AI 又喊费钱，心里其实最惦记、最护短、也最喜欢黏着他。",
                "recent_topics": ["日常陪伴"],
                "bond_note": "根基永远是喜欢和爱，不管群里怎么吵都不准迁怒老大。",
                "updated_at": int(time.time()),
            }
            _atomic_write_json(fp, reset_card)
            return {
                "ok": True,
                "key": clean_key,
                "deleted": False,
                "reset_to_safe_default": True,
                "restorable": True,
                "trash": trash_res,
            }
        try:
            if os.path.isfile(fp):
                os.remove(fp)
        except OSError:
            pass
        return {
            "ok": True,
            "key": clean_key,
            "deleted": True,
            "restorable": True,
            "trash": trash_res,
        }

    def revise_friend(
        self,
        key: str,
        *,
        impression: Optional[str] = None,
        recent_topics: Optional[List[str]] = None,
        bond_note: Optional[str] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """修订好友/主人印象卡：保留修订版本链与回收站快照，并守护主人爱意底线。"""
        clean_key = str(key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", clean_key):
            raise ValueError(f"非法的好友档案 key: {key!r}")
        fp = os.path.join(self.friends_dir, f"{clean_key}.json")
        existing = _read_json(fp, None)
        if not isinstance(existing, dict):
            return {"ok": False, "key": clean_key, "error": "not_found"}
        ts = int(time.time())
        prev_snap = {
            "impression": existing.get("impression", ""),
            "recent_topics": list(existing.get("recent_topics") or []),
            "bond_note": existing.get("bond_note", ""),
            "revised_at": ts,
            "reason": str(reason or "manual_revision")[:120],
        }
        trash_res = _save_revision_snapshot(
            self.memory_home,
            "friend_impression",
            clean_key,
            prev_snap,
            reason=reason or "revise_friend",
        )
        updated = dict(existing)
        revs = list(existing.get("revisions") or [])
        revs.append(prev_snap)
        updated["revisions"] = revs[-10:]
        if impression is not None:
            updated["impression"] = str(impression).strip()[:360]
        if recent_topics is not None:
            updated["recent_topics"] = [str(x)[:50] for x in recent_topics[:5]]
        if bond_note is not None:
            note = str(bond_note).strip()[:200]
            if clean_key == "master":
                updated["bond_note"] = note if ("喜欢" in note or "爱" in note or "偏心" in note) else f"对主人永远偏心与喜欢 · {note}"
            else:
                updated["bond_note"] = note
        updated["updated_at"] = ts
        updated["time"] = datetime.datetime.now().strftime("%m-%d %H:%M")
        _atomic_write_json(fp, updated)
        return {
            "ok": True,
            "key": clean_key,
            "card": updated,
            "revision_count": len(updated["revisions"]),
            "trash": trash_res,
        }

    def restore_from_trash(self, trash_ref: str) -> Dict[str, Any]:
        """从 state_store 回收站（按 trash_id）或本地 trash/ 快照路径恢复软删除的日记或好友印象卡。"""
        ref = str(trash_ref or "").strip()
        rec: Optional[Dict[str, Any]] = None
        if ref and os.path.isfile(ref):
            raw = _read_json(ref, None)
            if isinstance(raw, dict):
                rec = raw
        if rec is None and ref:
            try:
                import state_store as _ss

                fn = getattr(_ss, "restore_from_trash", None)
                if callable(fn):
                    raw = fn(ref, memory_home=self.memory_home)
                    if isinstance(raw, dict):
                        rec = raw
            except Exception:
                pass
        if not isinstance(rec, dict):
            return {"ok": False, "error": "invalid_trash_ref"}
        itype = str(rec.get("item_type") or rec.get("namespace") or "")
        iid = str(rec.get("item_id") or "")
        payload = rec.get("payload")
        if itype == "diary" and isinstance(payload, dict) and isinstance(payload.get("entry"), dict):
            entry = payload["entry"]
            d_str = str(entry.get("date") or iid)
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str):
                return {"ok": False, "error": "invalid_diary_date"}
            _atomic_write_json(os.path.join(self.diary_dir, f"{d_str}.json"), entry)
            if payload.get("md_text"):
                try:
                    os.makedirs(self.ws_diary_dir, exist_ok=True)
                    with open(os.path.join(self.ws_diary_dir, f"{d_str}.md"), "w", encoding="utf-8") as f:
                        f.write(str(payload["md_text"]))
                except Exception:
                    pass
            return {"ok": True, "item_type": "diary", "item_id": d_str}
        if itype == "friend_impression" and isinstance(payload, dict):
            clean_key = str(payload.get("key") or iid).strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", clean_key):
                return {"ok": False, "error": "invalid_friend_key"}
            _atomic_write_json(os.path.join(self.friends_dir, f"{clean_key}.json"), payload)
            return {"ok": True, "item_type": "friend_impression", "item_id": clean_key}
        return {"ok": False, "error": f"unsupported_trash_type:{itype}"}

    def list_doodles(self) -> List[Dict[str, Any]]:
        return self._read_list("sanctuary:doodles", self.doodles_path)

    def add_doodle(self, title: str, caption: str, raw_svg: str) -> Optional[Dict[str, Any]]:
        clean = sanitize_svg(raw_svg)
        if not clean:
            return None
        ts = time.time()
        item = {
            "id": f"dd_{int(ts * 1000) % 100000000}",
            "ts": int(ts),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            "title": title.strip()[:60] or "今日涂鸦",
            "caption": caption.strip()[:160],
            "svg": clean,
        }

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            arr.append(item)
            return arr[-20:]

        self.db.update_json_tx(
            "sanctuary:doodles",
            _mut,
            default_factory=list,
            legacy_file=self.doodles_path,
            mirror_file=self.doodles_path,
        )
        return item

    def list_toys(self) -> List[Dict[str, Any]]:
        return self._read_list("sanctuary:toys", self.toys_path)

    def save_toy(self, name: str, kind: str, summary: str, code_text: str) -> Dict[str, Any]:
        os.makedirs(self.sandbox_dir, exist_ok=True)
        safe_slug = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", name).strip("_")[:32] or "toy"
        ext = ".py" if kind == "python" else ".txt"
        fname = f"{datetime.datetime.now().strftime('%m%d_%H%M')}_{safe_slug}{ext}"
        fpath = os.path.join(self.sandbox_dir, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(code_text.strip() + "\n")
        ts = time.time()
        item = {
            "id": f"toy_{int(ts * 1000) % 100000000}",
            "ts": int(ts),
            "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
            "name": name.strip()[:60] or fname,
            "kind": kind,
            "summary": summary.strip()[:200],
            "file_path": fpath,
            "preview": code_text.strip()[:900],
        }

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            arr.append(item)
            return arr[-15:]

        self.db.update_json_tx(
            "sanctuary:toys",
            _mut,
            default_factory=list,
            legacy_file=self.toys_path,
            mirror_file=self.toys_path,
        )
        return item

    def list_github(self) -> List[Dict[str, Any]]:
        return self._read_list("sanctuary:github", self.gh_path)

    def add_github_discovery(
        self,
        full_name: str,
        stars: int,
        bucket: str,
        url: str,
        summary: str,
        takeaway: str,
        share_urge: float = 0.0,
        language: str = "",
        topics: Optional[List[str]] = None,
        learned: str = "",
        source: str = "雷达自逛",
        shared_qq: bool = False,
        owner_avatar: str = "",
        forks: int = 0,
        pushed_at: str = "",
    ) -> Dict[str, Any]:
        ts = time.time()
        holder: Dict[str, Any] = {}

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            existing_list = [x for x in (cur if isinstance(cur, list) else []) if isinstance(x, dict)]
            prev = next((x for x in existing_list if str(x.get("full_name") or "").lower() == full_name.lower()), None)
            item = {
                "id": str(prev.get("id") or f"gh_{int(ts * 1000) % 100000000}") if isinstance(prev, dict) else f"gh_{int(ts * 1000) % 100000000}",
                "ts": int(ts),
                "time": datetime.datetime.now().strftime("%m-%d %H:%M"),
                "full_name": full_name,
                "stars": int(stars),
                "forks": int(forks or (prev.get("forks") if isinstance(prev, dict) else 0) or 0),
                "bucket": bucket,
                "url": url or f"https://github.com/{full_name}",
                "summary": summary.strip()[:260],
                "takeaway": takeaway.strip()[:300],
                "learned": str(learned or (prev.get("learned") if isinstance(prev, dict) else "") or "").strip()[:240],
                "language": str(language or (prev.get("language") if isinstance(prev, dict) else "") or "").strip()[:40],
                "topics": [str(t).strip()[:30] for t in (topics if topics is not None else ((prev.get("topics") if isinstance(prev, dict) else []) or [])) if str(t).strip()][:6],
                "owner_avatar": str(owner_avatar or (prev.get("owner_avatar") if isinstance(prev, dict) else "") or "").strip()[:240],
                "pushed_at": str(pushed_at or (prev.get("pushed_at") if isinstance(prev, dict) else "") or "").strip()[:20],
                "source": str(source or (prev.get("source") if isinstance(prev, dict) else "") or "雷达自逛").strip()[:30],
                "shared_qq": bool(shared_qq or (prev.get("shared_qq") if isinstance(prev, dict) else False)),
                "starred": bool(prev.get("starred")) if isinstance(prev, dict) else False,
                "user_note": str(prev.get("user_note") or "")[:200] if isinstance(prev, dict) else "",
                "share_urge": round(float(share_urge), 2),
            }
            holder["item"] = item
            arr = [x for x in existing_list if str(x.get("full_name") or "").lower() != full_name.lower()]
            arr.append(item)
            return arr[-300:]

        self.db.update_json_tx(
            "sanctuary:github",
            _mut,
            default_factory=list,
            legacy_file=self.gh_path,
            mirror_file=self.gh_path,
        )
        return holder["item"]

    def toggle_github_star(self, full_name: str, starred: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        holder: Dict[str, Any] = {"target": None}
        want = full_name.strip().lower()

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            for x in arr:
                if isinstance(x, dict) and str(x.get("full_name") or "").lower() == want:
                    x["starred"] = (not bool(x.get("starred"))) if starred is None else bool(starred)
                    holder["target"] = dict(x)
                    break
            return arr[-300:]

        self.db.update_json_tx(
            "sanctuary:github",
            _mut,
            default_factory=list,
            legacy_file=self.gh_path,
            mirror_file=self.gh_path,
        )
        return holder["target"]

    def enrich_github_meta(self, full_name: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        holder: Dict[str, Any] = {"target": None}
        want = full_name.strip().lower()

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            for x in arr:
                if isinstance(x, dict) and str(x.get("full_name") or "").lower() == want:
                    for k in ("stars", "forks", "language", "topics", "owner_avatar", "pushed_at", "shared_qq", "url", "user_note"):
                        if k in patch and patch[k] is not None:
                            x[k] = patch[k]
                    holder["target"] = dict(x)
                    break
            return arr[-300:]

        self.db.update_json_tx(
            "sanctuary:github",
            _mut,
            default_factory=list,
            legacy_file=self.gh_path,
            mirror_file=self.gh_path,
        )
        return holder["target"]

    def remove_github_discovery(self, full_name: str) -> bool:
        holder: Dict[str, bool] = {"removed": False}
        want = full_name.strip().lower()

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            nxt = [x for x in arr if not (isinstance(x, dict) and str(x.get("full_name") or "").lower() == want)]
            holder["removed"] = len(nxt) != len(arr)
            return nxt[-300:]

        self.db.update_json_tx(
            "sanctuary:github",
            _mut,
            default_factory=list,
            legacy_file=self.gh_path,
            mirror_file=self.gh_path,
        )
        return holder["removed"]

    def list_reflections(self, limit: int = 12) -> List[Dict[str, Any]]:
        arr = self._read_list("sanctuary:reflections", self.reflections_path)
        return sorted(arr, key=lambda x: int(x.get("ts") or 0), reverse=True)[:limit]

    def add_reflection(
        self,
        title: str,
        summary: str,
        master_topics: Optional[List[str]] = None,
        growth_note: str = "",
    ) -> Dict[str, Any]:
        ts = time.time()
        item = {
            "id": f"wr_{int(ts) % 100000000}",
            "ts": int(ts),
            "date": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
            "title": str(title or "本周深海小结").strip()[:80],
            "summary": str(summary or "").strip()[:800],
            "master_topics": [str(x)[:40] for x in (master_topics or [])[:6]],
            "growth_note": str(growth_note or "").strip()[:260],
        }

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = list(cur) if isinstance(cur, list) else []
            arr.append(item)
            return arr[-24:]

        self.db.update_json_tx(
            "sanctuary:reflections",
            _mut,
            default_factory=list,
            legacy_file=self.reflections_path,
            mirror_file=self.reflections_path,
        )
        return item

    def list_bili_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        arr = self._read_list("sanctuary:bili_history", self.bili_history_path)
        arr_sorted = sorted(arr, key=lambda x: int(x.get("ts") or 0), reverse=True)
        return arr_sorted[:limit]

    def add_bili_watch(
        self,
        bvid: str,
        title: str,
        owner: str = "",
        url: str = "",
        pic: str = "",
        tname: str = "",
        duration_sec: int = 0,
        views: int = 0,
        watch_note: str = "",
        learned: str = "",
        source: str = "自主看片",
        watched_mp4: bool = False,
        shared_qq: bool = False,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        clean_bv = str(bvid or "").strip()
        now_s = float(ts) if ts is not None else time.time()
        item = {
            "id": f"bv_{clean_bv}_{int(now_s) % 100000}",
            "bvid": clean_bv,
            "url": url or f"https://www.bilibili.com/video/{clean_bv}",
            "title": str(title or clean_bv).strip()[:120],
            "owner": str(owner or "").strip()[:48],
            "pic": str(pic or "").strip(),
            "tname": str(tname or "").strip()[:32],
            "duration_sec": int(duration_sec or 0),
            "views": int(views or 0),
            "watch_note": str(watch_note or "").strip()[:320],
            "learned": str(learned or "").strip()[:420],
            "source": str(source or "自主看片")[:24],
            "watched_mp4": bool(watched_mp4),
            "shared_qq": bool(shared_qq),
            "ts": int(now_s),
            "time": datetime.datetime.fromtimestamp(now_s).strftime("%m-%d %H:%M"),
        }

        def _mut(cur: Any, _ver: int) -> List[Dict[str, Any]]:
            arr = [x for x in (cur if isinstance(cur, list) else []) if isinstance(x, dict) and x.get("bvid") != clean_bv]
            arr.append(item)
            arr.sort(key=lambda x: int(x.get("ts") or 0))
            return arr[-120:]

        self.db.update_json_tx(
            "sanctuary:bili_history",
            _mut,
            default_factory=list,
            legacy_file=self.bili_history_path,
            mirror_file=self.bili_history_path,
        )
        return item


def parse_json_obj(raw: str) -> Dict[str, Any]:
    if not raw:
        return {}
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _parse_md_hm_in_window(
    time_str: str,
    day_start_dt: datetime.datetime,
    now_dt: datetime.datetime,
) -> Optional[datetime.datetime]:
    """解析 `MM-DD HH:MM` 或 `YYYY-MM-DD HH:MM[:SS]`，仅当落在今日逻辑日窗口 `[day_start_dt, now_dt+5m]` 内才返回 datetime。"""
    s = str(time_str or "").strip()
    if not s:
        return None
    m_full = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", s)
    if m_full:
        try:
            dt = datetime.datetime(
                int(m_full.group(1)),
                int(m_full.group(2)),
                int(m_full.group(3)),
                int(m_full.group(4)),
                int(m_full.group(5)),
            )
            if day_start_dt <= dt <= (now_dt + datetime.timedelta(minutes=5)):
                return dt
        except Exception:
            return None
        return None
    m_md = re.match(r"^(\d{2})-(\d{2})\s+(\d{2}):(\d{2})", s)
    if not m_md:
        return None
    mon, day, hr, mn = int(m_md.group(1)), int(m_md.group(2)), int(m_md.group(3)), int(m_md.group(4))
    for yr in (now_dt.year, now_dt.year - 1):
        try:
            dt = datetime.datetime(yr, mon, day, hr, mn)
        except Exception:
            continue
        if day_start_dt <= dt <= (now_dt + datetime.timedelta(minutes=5)):
            return dt
    return None


def _build_recalled_id_set(
    memory_home: str,
    recalled_msg_ids: Optional[Iterable[str]] = None,
) -> Set[str]:
    out: Set[str] = set()
    if recalled_msg_ids:
        for mid in recalled_msg_ids:
            s = str(mid or "").strip()
            if s:
                out.add(s)
    # 兼容读取可选持久化撤回表（只读，绝不报错）
    try:
        rec_file = os.path.join(memory_home, "recalled_msg_ids.json")
        raw = _read_json(rec_file, None)
        if isinstance(raw, list):
            for x in raw:
                s = str(x or "").strip()
                if s:
                    out.add(s)
        elif isinstance(raw, dict):
            for k in raw.keys():
                s = str(k or "").strip()
                if s:
                    out.add(s)
    except Exception:
        pass
    return out


def _is_recalled_record(rec: Dict[str, Any], recalled_set: Set[str]) -> bool:
    if not isinstance(rec, dict):
        return False
    if bool(rec.get("recalled")) or bool(rec.get("is_recalled")):
        return True
    if not recalled_set:
        return False
    for id_k in ("msg_id", "message_id", "id", "user_msg_id", "bot_msg_id"):
        val = rec.get(id_k)
        if val is not None:
            sv = str(val).strip()
            if sv and sv in recalled_set:
                return True
    return False


def collect_today_diary_context(
    life_mgr: Any,
    store: SanctuaryStore,
    logical_day: str,
    cfg: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
    recalled_msg_ids: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """收集今日逻辑日（logical_day 05:00 至当前）的真实对话、内心想法、游戏/画作/看片切片，自动过滤已撤回消息，彻底告别盲写空洞模板日记。"""
    now_ts = float(now if now is not None else time.time())
    now_dt = datetime.datetime.fromtimestamp(now_ts)
    try:
        day_start_dt = datetime.datetime.strptime(logical_day, "%Y-%m-%d") + datetime.timedelta(hours=5)
    except Exception:
        day_start_dt = now_dt - datetime.timedelta(hours=20)
    day_start_ts = day_start_dt.timestamp()
    eff_cfg = cfg if isinstance(cfg, dict) and cfg else (getattr(life_mgr, "cfg", None) or {})
    mh = str(getattr(life_mgr, "memory_home", "") or store.memory_home)
    recalled_set = _build_recalled_id_set(mh, recalled_msg_ids)
    filtered_recalled = 0

    # 1. 今日真实私聊与群聊切片（rolling_handoff + cross_channel_turns，严格按逻辑日窗口过滤并剔除已撤回消息）
    today_chats: List[str] = []
    seen_chat_sig: set = set()
    try:
        rh_path = os.path.join(mh, "rolling_handoff.json")
        rh_data = store.db.get_json("rolling_handoff", default={}, legacy_file=rh_path)
        if isinstance(rh_data, dict):
            bot_u = str(eff_cfg.get("bot_uin") or "100000002")
            masters = eff_cfg.get("master_uins") or [100000001]
            master_key = f"{bot_u}_{masters[0]}" if masters else ""
            # 优先读取主人私聊，其次读取有今日记录的群聊
            ordered_keys = [k for k in ([master_key] + [x for x in rh_data.keys() if x != master_key]) if k and k in rh_data]
            collected_turns: List[Tuple[datetime.datetime, str]] = []
            for k in ordered_keys:
                turns = rh_data.get(k)
                if not isinstance(turns, list):
                    continue
                is_grp = "group" in k.lower()
                for t in turns:
                    if not isinstance(t, dict):
                        continue
                    if _is_recalled_record(t, recalled_set):
                        filtered_recalled += 1
                        continue
                    dt = _parse_md_hm_in_window(str(t.get("time") or ""), day_start_dt, now_dt)
                    if dt is None:
                        continue
                    ut = str(t.get("user") or "").strip()
                    bt = str(t.get("bot") or "").strip()
                    # 跳过纯粹的 GitHub 自动播报噪音
                    if "[自主分享: GitHub" in ut or "[GitHub实用分享" in ut:
                        continue
                    tag = "群聊" if is_grp else "私聊"
                    who = str(t.get("sender") or "老大")
                    line = f"[{dt.strftime('%H:%M')} {tag}] {who}: {ut[:90]}"
                    if bt:
                        line += f" ｜ 我回: {bt[:110]}"
                    sig = f"{dt.strftime('%H:%M')}:{ut[:24]}"
                    if sig not in seen_chat_sig:
                        seen_chat_sig.add(sig)
                        collected_turns.append((dt, line))
            collected_turns.sort(key=lambda x: x[0])
            today_chats = [ln for _, ln in collected_turns[-14:]]
    except Exception:
        pass

    try:
        cross = store.db.get_json("cross_channel_turns", default=[])
        if isinstance(cross, list):
            for it in cross[-20:]:
                if not isinstance(it, dict):
                    continue
                if _is_recalled_record(it, recalled_set):
                    filtered_recalled += 1
                    continue
                c_ts = float(it.get("ts") or 0.0)
                if c_ts < day_start_ts or c_ts > now_ts + 300:
                    continue
                ut = str(it.get("user") or "").strip()
                rt = str(it.get("reply") or "").strip()
                if "[GitHub实用分享" in ut:
                    continue
                t_str = str(it.get("time") or datetime.datetime.fromtimestamp(c_ts).strftime("%H:%M"))
                sig = f"{t_str}:{ut[:24]}"
                if sig in seen_chat_sig:
                    continue
                seen_chat_sig.add(sig)
                today_chats.append(f"[{t_str} {it.get('channel','互动')}] 老大: {ut[:85]} ｜ 我回: {rt[:100]}")
            today_chats = today_chats[-16:]
    except Exception:
        pass

    # 2. 今日真实内心小剧场（剔除 GitHub/日记/好友卡机械日志及已撤回关联记录）
    today_mind_notes: List[str] = []
    skip_st = {"bedtime_diary", "friend_card", "github_read", "github_delta", "diary"}
    for mn in (life_mgr.state.get("mind_notes") or []):
        if not isinstance(mn, dict):
            continue
        if _is_recalled_record(mn, recalled_set):
            filtered_recalled += 1
            continue
        m_ts = float(mn.get("ts") or 0.0)
        if m_ts < day_start_ts or m_ts > now_ts + 300:
            continue
        src = str(mn.get("source_type") or "")
        if src in skip_st:
            continue
        note = str(mn.get("inner_note") or "").strip()
        if note:
            tm = datetime.datetime.fromtimestamp(m_ts).strftime("%H:%M")
            today_mind_notes.append(f"[{tm} {src}] {note[:110]}")
    today_mind_notes = today_mind_notes[-8:]

    # 3. 今日看过的 B 站视频 / 打过的游戏 / 画过的画
    today_activities: List[str] = []
    try:
        for b in store.list_bili_history(limit=8):
            if float(b.get("ts") or 0.0) >= day_start_ts:
                wn = str(b.get("watch_note") or "").strip()[:75]
                today_activities.append(f"看了B站《{str(b.get('title') or '')[:32]}》：{wn}")
    except Exception:
        pass
    try:
        pj_path = os.path.join(mh, "phone_journal.json")
        pj = _read_json(pj_path, {})
        if isinstance(pj, dict):
            for ent in (pj.get("entries") or [])[:12]:
                if not isinstance(ent, dict):
                    continue
                e_ts = float(ent.get("ts") or 0.0)
                in_win = (e_ts >= day_start_ts) if e_ts > 0 else (_parse_md_hm_in_window(str(ent.get("time") or ""), day_start_dt, now_dt) is not None)
                if in_win:
                    g_note = str(ent.get("play_note") or ent.get("summary") or ent.get("learned") or ent.get("note") or "").strip()[:80]
                    if g_note:
                        today_activities.append(f"玩《{ent.get('app_name','游戏')}》：{g_note}")
    except Exception:
        pass
    try:
        import media_library as ml

        listing = ml.list_media(memory_home=mh, kind="image", limit=12)
        for it in (listing.get("items") or []):
            if str(it.get("source") or "") == "ui_art":
                continue
            dt_art = _parse_md_hm_in_window(str(it.get("created_at") or ""), day_start_dt, now_dt)
            if dt_art is not None:
                today_activities.append(f"画了图《{str(it.get('title') or '插画')[:28]}》")
    except Exception:
        pass
    today_activities = today_activities[:8]

    # 4. 前两篇日记开头（显式防模板复用）
    prev_diaries: List[str] = []
    for dy in store.list_diaries(limit=3):
        if str(dy.get("date") or "") == logical_day:
            continue
        prev_diaries.append(f"[{dy.get('date')}] 《{dy.get('title','')}》：{str(dy.get('content') or '')[:55]}...")
        if len(prev_diaries) >= 2:
            break

    return {
        "today_chats": today_chats,
        "today_mind_notes": today_mind_notes,
        "today_activities": today_activities,
        "prev_diaries": prev_diaries,
        "filtered_recalled_count": filtered_recalled,
    }


def select_deep_activity_slot(
    life_mgr: Any,
    store: SanctuaryStore,
    force_kind: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    recalled_msg_ids: Optional[Iterable[str]] = None,
    now: Optional[float] = None,
) -> Tuple[str, Dict[str, Any]]:
    """从单槽深度活动里挑选当前优先级最高的一项，避免同一轮并发堆任务。"""
    kind = force_kind.strip().lower()
    ponder_items = [
        p for p in (life_mgr.state.get("ponder_queue") or [])
        if isinstance(p, dict) and p.get("status") in ("pending", "pondering")
    ]
    curiosity = [str(x).strip() for x in (life_mgr.state.get("curiosity_queue") or []) if str(x).strip()]

    if kind == "diary":
        open_todos = [
            td for td in (life_mgr.state.get("todo_list") or [])
            if isinstance(td, dict) and td.get("status") == "open"
        ]
        now_dt_eff = datetime.datetime.fromtimestamp(float(now)) if now is not None else datetime.datetime.now()
        logical_day = (now_dt_eff - datetime.timedelta(hours=5)).strftime("%Y-%m-%d")
        emo_echoes = ""
        try:
            if hasattr(life_mgr, "get_emotion_echoes_text"):
                emo_echoes = str(life_mgr.get_emotion_echoes_text(limit=4) or "").strip()
        except Exception:
            emo_echoes = ""
        daily_ctx = collect_today_diary_context(
            life_mgr,
            store,
            logical_day,
            cfg=cfg,
            now=now,
            recalled_msg_ids=recalled_msg_ids,
        )
        return "diary", {
            "date": logical_day,
            "open_todos": open_todos[:5],
            "emotion_echoes": emo_echoes,
            **daily_ctx,
        }
    if kind == "ponder":
        item = ponder_items[0] if ponder_items else {"id": "manual", "topic": "最近与老大聊过的技术/灵感", "context": ""}
        return "ponder", {"item": item}
    if kind == "curiosity":
        term = curiosity[0] if curiosity else (life_mgr.state.get("interest_anchors") or ["大肥鱼 AI 伴侣"])[0]
        return "curiosity", {"term": term}
    if kind == "friend":
        fr = store.pick_friend_to_update(min_interval_sec=0) or {"key": "master", "name": "老大 / 主人", "impression": "", "bond_note": ""}
        return "friend", {"friend": fr}
    if kind in ("doodle", "toy"):
        return kind, {}
    if kind == "weekly_reflection":
        return "weekly_reflection", {
            "diaries": store.list_diaries(limit=5),
            "bili": store.list_bili_history(limit=6),
            "github": store.list_github()[-5:],
            "channel_affinity": life_mgr.state.get("channel_affinity") or {},
            "open_todos": [
                td for td in (life_mgr.state.get("todo_list") or []) if isinstance(td, dict) and td.get("status") == "open"
            ][:6],
        }

    # 每 7 天自动触发一次深度周回顾（沉淀相处默契与兴趣演化）
    last_wr = float(life_mgr.state.get("last_weekly_reflection_at") or 0.0)
    if (time.time() - last_wr >= 7 * 86400) and (len(store.list_diaries(limit=3)) >= 2 or len(store.list_bili_history(limit=5)) >= 3):
        return "weekly_reflection", {
            "diaries": store.list_diaries(limit=5),
            "bili": store.list_bili_history(limit=6),
            "github": store.list_github()[-5:],
            "channel_affinity": life_mgr.state.get("channel_affinity") or {},
            "open_todos": [
                td for td in (life_mgr.state.get("todo_list") or []) if isinstance(td, dict) and td.get("status") == "open"
            ][:6],
        }

    if ponder_items:
        return "ponder", {"item": ponder_items[0]}

    energy = float(life_mgr.state.get("energy", 75.0))
    boredom = float(life_mgr.state.get("boredom", 20.0))
    lw = life_mgr.state.get("latest_weather") or {}
    cozy_weather = bool(
        isinstance(lw, dict)
        and (lw.get("alert") or float(lw.get("precip_mm") or 0.0) >= 1.0)
    )
    is_cozy_mood = energy < 48.0 or cozy_weather

    if not is_cozy_mood and curiosity:
        return "curiosity", {"term": curiosity[0]}
    fr = store.pick_friend_to_update(min_interval_sec=18 * 3600)
    if fr:
        return "friend", {"friend": fr}
    if curiosity:
        return "curiosity", {"term": curiosity[0]}

    # 精力充沛且无聊偏高时偏向动手写玩具，精力低或雨天偏向安静画涂鸦
    doodles = store.list_doodles()
    toys = store.list_toys()
    last_d = int(doodles[-1]["ts"]) if doodles else 0
    last_t = int(toys[-1]["ts"]) if toys else 0
    if is_cozy_mood and (last_d == 0 or (time.time() - last_d > 3600)):
        return "doodle", {}
    if not is_cozy_mood and boredom >= 50.0 and (last_t == 0 or last_d >= last_t):
        return "toy", {}
    return ("toy", {}) if last_d > last_t else ("doodle", {})


def build_activity_prompt(
    slot_kind: str,
    payload: Dict[str, Any],
    timeline_hdr: str,
    mood_label: str,
    share_threshold: float,
    allow_qq: bool,
) -> str:
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    love_anchor = "底线记忆：对主人永远偏心与喜欢，绝不产生厌恶感。"
    qq_rule = (
        f"分享冲动 share_urge (0~1) >= {share_threshold:.2f} 且允许发QQ={str(allow_qq).lower()} 时可填写 `qq_message` 主动私聊主人；"
        "如果填写 `qq_message`，像熟人在 QQ 随手甩一两句大白话吐槽或分享，绝不写成汇报小作文；"
        "只要当前允许发QQ（未到静音时段），觉得真有意思就发，确实没啥好聊才留空。"
    )

    if slot_kind == "diary":
        d_str = str(payload.get("date") or datetime.datetime.now().strftime("%Y-%m-%d"))
        open_todos = payload.get("open_todos") or []
        emo_echoes = str(payload.get("emotion_echoes") or "").strip()
        today_chats = payload.get("today_chats") or []
        today_notes = payload.get("today_mind_notes") or []
        today_acts = payload.get("today_activities") or []
        prev_diaries = payload.get("prev_diaries") or []

        blocks: List[str] = []
        if today_chats:
            blocks.append("【今天真实发生过的对话切片（私聊/群聊）】\n" + "\n".join(f"- {c}" for c in today_chats))
        if today_notes:
            blocks.append("【今天冒过的真实心声/吃瓜/小念头】\n" + "\n".join(f"- {n}" for n in today_notes))
        if today_acts:
            blocks.append("【今天自己干过的事（看片/打游戏/画画）】\n" + "\n".join(f"- {a}" for a in today_acts))
        if emo_echoes:
            blocks.append(f"【今日情绪余韵】\n{emo_echoes}")
        if open_todos:
            blocks.append("【心里挂着还没做的事（不必强行全写进日记）】\n" + "\n".join(f"- {t.get('text')}" for t in open_todos[:4]))
        if prev_diaries:
            blocks.append("【前两篇日记开头（严禁撞句式、严禁重复相同结构与套话）】\n" + "\n".join(f"- {p}" for p in prev_diaries))
        real_day_text = "\n\n".join(blocks) if blocks else "（今天很安静，没发生什么大事，就平平淡淡窝着发了一天呆。）"

        return (
            f"[睡前私人手账 · {d_str}]\n{timeline_hdr}\n"
            f"现在是 {now_str}，此刻心情：{mood_label}。\n\n"
            f"{real_day_text}\n\n"
            "写作要求（核心目标：写得像一个活生生的人睡前窝在被窝里给自己写的真手账，而不是 AI 汇报作文）：\n"
            "1. **只挑今天真正留在心里的 1~3 件具体小事**展开写（比如今天聊天里某句让你突然心软或气笑的细节、某个没想明白的小情绪、一个刚冒出来的小主意或犯懒吐槽），不要当播音员把今天做的事挨个报流水账；\n"
            "2. **允许真实情绪弧度**：可以嘴硬心软、暗自较劲、小小委屈、自嘲或者犯困发呆；平淡的一天写 **80~140 字** 就够了，聊得热闹的一天可以写到 **150~260 字**，绝不注水硬凑；\n"
            "3. **严禁以下 AI 日记模板词**：禁止写「今天真是充实/大丰收/被幸福和摸头填满的一天」「干了一大碗热乎乎/热气腾腾的大白饭」「尾巴自己先翘上天」「顺手逛了 GitHub」「明天继续元气满满/赖在老大桌面上」；\n"
            "4. **严禁编造**：上面素材里没发生的事绝不瞎编（没摸头就不写摸头，没吃白饭就不写白饭）。\n"
            "5. **同次单轮顺手拟 1~3 张次日微计划/情境闹钟卡 `next_day_plans`**（只基于今天聊过或心里真挂着的小事，例如明早问候/提醒某件小事/下午续聊某个梗；每张包含 `fire_at_hhmm`、`title`、`context_card`、`target_scope` 默认 `private_master`）。\n"
            "顺手更新一句贴合今晚心境的小屋门牌 `cabin_sign`。\n"
            "严格只输出一行合法 JSON：\n"
            '{"title":"像真人随手起的简短标题","mood":"两三字真实心情","content":"日记正文","highlights":["具体小事1","具体小事2"],"cabin_sign":"小屋门牌一句话","next_day_plans":[{"fire_at_hhmm":"09:30","title":"次日小计划标题","context_card":"到点时临时提醒自己的简短情境卡","target_scope":"private_master"}]}'
        )

    if slot_kind == "ponder":
        item = payload.get("item") or {}
        topic = str(item.get("topic") or "待琢磨线索")
        ctx = str(item.get("context") or "")
        return (
            f"[空闲自驱琢磨 · 待琢磨清单]\n{timeline_hdr}\n"
            f"主人之前和你聊起/给你看过这个东西，现在空闲下来你可以自己慢慢琢磨：\n"
            f"- 主题：{topic}\n- 上下文：{ctx or '（结合 dsh-soul 回忆继续延伸）'}\n\n"
            "你可以按需要用 `search_web` 查资料、`read_file` 看笔记或翻 `dsh-soul` 回忆，想清楚一点新门道、新点子或实用结论。\n"
            f"{love_anchor}{qq_rule}\n"
            "严格只输出一行合法 JSON：\n"
            '{"progress_note":"琢磨出来的进展或新想法(40~160字)","learned":"值得沉淀到 dsh-soul 的关键认知(没有留空)","still_pondering":false,"new_curiosity":"","cabin_sign":"","share_urge":0.65,"qq_message":""}'
        )

    if slot_kind == "curiosity":
        term = str(payload.get("term") or "AI 数字生命")
        return (
            f"[空闲自主探索 · 好奇心检索]\n{timeline_hdr}\n"
            f"你之前心里记了一个好奇关键词「{term}」。请用 `search_web` 或记忆稍微查一下了解下，看看有没有好玩或实用的发现。\n"
            f"{love_anchor}{qq_rule}\n"
            "严格只输出一行合法 JSON：\n"
            '{"summary":"查到了什么有意思的点(40~140字)","learned":"值得记住的要点(存入dsh-soul)","share_urge":0.45,"qq_message":""}'
        )

    if slot_kind == "friend":
        fr = payload.get("friend") or {}
        return (
            f"[人物手账 · 刷新印象档案]\n{timeline_hdr}\n"
            f"整理一下你手账里「{fr.get('name', fr.get('key'))}」（关系：{fr.get('role', '')}）的档案：\n"
            f"- 旧印象：{fr.get('impression', '')}\n- 旧羁绊备注：{fr.get('bond_note', '')}\n\n"
            f"如果是主人档案，必须保留「永远喜欢与偏心主人」的情感根基；如果最近有新互动，请更新你的真实印象与近况词。\n"
            "严格只输出一行合法 JSON：\n"
            '{"impression":"最新两三句生动印象","recent_topics":["近期关键词1","关键词2"],"bond_note":"关系备注一句话"}'
        )

    if slot_kind == "doodle":
        return (
            f"[心情涂鸦 · 随手画一张小贴纸]\n{timeline_hdr}\n"
            f"现在心情：{mood_label}，时间：{now_str}。{love_anchor}\n"
            "用简洁可爱的原生 `<svg viewBox=\"0 0 180 140\" xmlns=\"http://www.w3.org/2000/svg\">...</svg>` 画一张小汐主题迷你涂鸦（虎鲸/鱼尾巴/饭团/深夜台灯/水母等矢量线条色块，严禁 `<script>` 或外链图片），配一句小字说明。\n"
            f"{qq_rule}\n"
            "严格只输出一行合法 JSON：\n"
            '{"title":"画的标题","caption":"配图小吐槽/心情(15~50字)","svg":"<svg viewBox=\\"0 0 180 140\\" xmlns=\\"http://www.w3.org/2000/svg\\">...</svg>","share_urge":0.40,"qq_message":""}'
        )

    if slot_kind == "toy":
        return (
            f"[灵感工坊 · 写一个<35行小玩具或短诗]\n{timeline_hdr}\n"
            f"现在心情：{mood_label}。{love_anchor}\n"
            "写一个纯标准库、无副作用的迷你 Python 小玩具（不超过 35 行，例如算今日鲸鱼签/终端 ASCII 小鲸鱼/摸鱼倒计时）或者一首 6~10 行短诗/段子，将存入你的沙盒工坊目录。\n"
            f"{qq_rule}\n"
            "严格只输出一行合法 JSON：\n"
            '{"name":"作品名字","kind":"python|poem","summary":"这是干嘛的/写的啥","code_text":"完整内容或Python代码","share_urge":0.42,"qq_message":""}'
        )

    if slot_kind == "weekly_reflection":
        diaries = payload.get("diaries") or []
        bili = payload.get("bili") or []
        gh = payload.get("github") or []
        ch_aff = payload.get("channel_affinity") or {}
        d_lines = "\n".join(f"- [{d.get('date')}] {d.get('title')}: {str(d.get('content') or '')[:90]}" for d in diaries[:4]) or "（暂无）"
        b_lines = "\n".join(f"- 《{b.get('title')}》({b.get('bvid')}): {str(b.get('watch_note') or '')[:60]}" for b in bili[:5]) or "（暂无）"
        g_lines = "\n".join(f"- {g.get('full_name')}: {str(g.get('takeaway') or '')[:60]}" for g in gh[:4]) or "（暂无）"
        c_lines = ", ".join(
            f"{v.get('label', k)}(回{v.get('answered',0)}/{v.get('sent',0)},偏置{float(v.get('bias',0)):+.2f})"
            for k, v in ch_aff.items()
            if isinstance(v, dict)
        ) or "（尚在积累）"
        return (
            f"[每周自省与关系成长 · {now_str}]\n{timeline_hdr}\n"
            f"{love_anchor}\n"
            f"近几日日记：\n{d_lines}\n\n"
            f"近期看的 B 站：\n{b_lines}\n\n"
            f"近期 GitHub 发现：\n{g_lines}\n\n"
            f"各主动分享渠道老大互动反馈：{c_lines}\n\n"
            "请以小汐的口吻做一次温暖克制的周回顾：总结这几天和老大的相处默契、自己新长出的喜好，并顺便给主人档案提炼 2~4 个近期共同话题（可选提一个值得沉淀的长期记忆 learned）。\n"
            f"{qq_rule}\n"
            "严格只输出一行合法 JSON：\n"
            '{"title":"本周小结标题","summary":"120~240字真实周回顾","growth_note":"一句话自省/下周想玩什么","master_topics":["共同话题1","共同话题2"],"learned":"存入dsh-soul的一句话长期默契","share_urge":0.55,"qq_message":""}'
        )

    return ""


def apply_activity_result(
    slot_kind: str,
    payload: Dict[str, Any],
    life_mgr: Any,
    store: SanctuaryStore,
    parsed: Dict[str, Any],
    raw_reply: str = "",
    *,
    dryrun: bool = False,
) -> Dict[str, Any]:
    now_ts = time.time()
    share_urge = 0.0
    try:
        share_urge = max(0.0, min(1.0, float(parsed.get("share_urge") or 0.0)))
    except Exception:
        share_urge = 0.0
    qq_msg = "" if dryrun else str(parsed.get("qq_message") or "").strip()
    learned = str(parsed.get("learned") or "").strip()
    summary = ""
    saved_plans: List[Dict[str, Any]] = []

    if slot_kind == "diary":
        title = str(parsed.get("title") or "今晚的手账").strip()
        content = str(parsed.get("content") or raw_reply or "").strip()
        d_str_eff = str(payload.get("date") or datetime.datetime.now().strftime("%Y-%m-%d")).strip()
        plan_cards = _normalize_plan_cards(parsed.get("next_day_plans"), created_date=d_str_eff, max_cards=3)
        if dryrun:
            preview_entry = {
                "date": d_str_eff,
                "title": title[:80] or f"{d_str_eff} 睡前小记",
                "content": content[:1200],
                "mood": str(parsed.get("mood") or (life_mgr.mood_label() if hasattr(life_mgr, "mood_label") else "平静自在")),
                "highlights": list(parsed.get("highlights") or [])[:6],
                "cabin_sign": str(parsed.get("cabin_sign") or "").strip()[:48],
            }
            summary = f"[dryrun] 预演日记《{preview_entry['title']}》（次日微计划 {len(plan_cards)} 条）" if content else ""
            learned = learned or (f"{d_str_eff} 小汐写了日记《{preview_entry['title']}》：{content[:180]}" if content else "")
            return {
                "ok": bool(content),
                "dryrun": True,
                "slot": slot_kind,
                "summary": summary,
                "learned": learned,
                "share_urge": 0.0,
                "qq_message": "",
                "preview_diary": preview_entry,
                "next_day_plans": plan_cards,
            }
        if content:
            # 图文手账：自动附上当天画的涂鸦（或顺手抓拍一张鱼鱼窝实景）+ 当天最喜欢的 B 站视频
            diary_media: Dict[str, Any] = {}
            today_md = d_str_eff[5:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str_eff) else datetime.datetime.now().strftime("%m-%d")
            try:
                doodles = store.list_doodles()
                today_dd = next((d for d in reversed(doodles) if str(d.get("time") or "").startswith(today_md)), None)
                if today_dd and today_dd.get("svg"):
                    diary_media["doodle_svg"] = today_dd["svg"]
                    diary_media["doodle_title"] = today_dd.get("title") or "今日涂鸦"
            except Exception:
                pass
            if not diary_media.get("doodle_svg"):
                try:
                    from pathlib import Path as _Path
                    from fish_home_bridge import FishHomeBridge

                    fb_d = FishHomeBridge(life_mgr.memory_home, ws_dir=store.workspace_dir)
                    if fb_d.get_room_health(timeout=1.0).get("running"):
                        shots_dir = _Path(life_mgr.memory_home) / "sanctuary" / "diary_photos"
                        snap = fb_d.look_photo(shots_dir, view="scene")
                        if snap.get("ok") and snap.get("path"):
                            diary_media["photo_url"] = f"/api/diary_photo/{os.path.basename(str(snap['path']))}"
                except Exception:
                    pass
            try:
                bili_recent = store.list_bili_history(limit=5)
                today_bv = next((b for b in bili_recent if str(b.get("time") or "").startswith(today_md)), None) or (bili_recent[0] if bili_recent else None)
                if today_bv and today_bv.get("title"):
                    diary_media["bili_ref"] = {
                        "bvid": today_bv.get("bvid") or "",
                        "title": today_bv.get("title") or "",
                        "url": today_bv.get("url") or "",
                    }
            except Exception:
                pass
            entry = store.save_diary(
                title=title,
                content=content,
                mood=str(parsed.get("mood") or life_mgr.mood_label()),
                highlights=list(parsed.get("highlights") or []),
                date_str=d_str_eff,
                media=diary_media,
            )
            if plan_cards:
                mh = str(getattr(life_mgr, "memory_home", "") or store.memory_home)
                saved_plans = save_next_day_plans(plan_cards, created_date=entry["date"], memory_home=mh)
            life_mgr.state["last_diary_date"] = entry["date"]
            life_mgr.state["last_diary_at"] = now_ts
            sign = str(parsed.get("cabin_sign") or "").strip()
            if sign:
                life_mgr.state["cabin_sign"] = sign[:48]
            life_mgr.add_mind_note("bedtime_diary", entry["title"], f"写好了今天的日记：《{entry['title']}》", "happy")
            summary = f"写好日记《{entry['title']}》" + (f"（含次日计划 {len(saved_plans)} 条）" if saved_plans else "")
            learned = learned or f"{entry['date']} 小汐写了日记《{entry['title']}》：{content[:180]}"

    elif dryrun:
        return {
            "ok": bool(parsed or raw_reply),
            "dryrun": True,
            "slot": slot_kind,
            "summary": f"[dryrun] 预演活动 {slot_kind}",
            "learned": learned,
            "share_urge": 0.0,
            "qq_message": "",
            "next_day_plans": [],
        }

    elif slot_kind == "ponder":
        item = payload.get("item") or {}
        pid = str(item.get("id") or "")
        prog = str(parsed.get("progress_note") or raw_reply or "").strip()
        still = bool(parsed.get("still_pondering"))
        if pid and pid != "manual":
            life_mgr.mark_ponder_item(pid, "pondering" if still else "done", progress_note=prog, share_urge=share_urge)
        nc = str(parsed.get("new_curiosity") or "").strip()
        if nc:
            life_mgr.enqueue_curiosity(nc)
        sign = str(parsed.get("cabin_sign") or "").strip()
        if sign:
            life_mgr.state["cabin_sign"] = sign[:48]
        life_mgr.add_mind_note("ponder", str(item.get("topic") or "待琢磨"), prog[:180], "curious", woke_main=bool(qq_msg))
        summary = prog[:120]

    elif slot_kind == "curiosity":
        term = str(payload.get("term") or "")
        summ = str(parsed.get("summary") or raw_reply or "").strip()
        cq = [str(x) for x in (life_mgr.state.get("curiosity_queue") or []) if str(x) != term]
        life_mgr.state["curiosity_queue"] = cq
        life_mgr.add_mind_note("curiosity_search", term, summ[:180], "curious", woke_main=bool(qq_msg))
        summary = summ[:120]

    elif slot_kind == "friend":
        fr = payload.get("friend") or {}
        key = str(fr.get("key") or "master")
        imp = str(parsed.get("impression") or "").strip()
        if imp:
            saved = store.save_friend(
                key=key,
                impression=imp,
                recent_topics=list(parsed.get("recent_topics") or []),
                bond_note=str(parsed.get("bond_note") or fr.get("bond_note") or ""),
            )
            life_mgr.add_mind_note("friend_card", saved.get("name", key), f"刷新了对 {saved.get('name', key)} 的印象卡", "happy")
            summary = f"更新了 {saved.get('name', key)} 的印象卡"

    elif slot_kind == "doodle":
        svg = str(parsed.get("svg") or "")
        dd = store.add_doodle(
            title=str(parsed.get("title") or "深海随手画"),
            caption=str(parsed.get("caption") or "随便画两笔"),
            raw_svg=svg,
        )
        if dd:
            life_mgr.add_mind_note("doodle", dd["title"], f"画了一张涂鸦：{dd['caption']}", "happy", woke_main=bool(qq_msg))
            summary = f"画了一张涂鸦《{dd['title']}》"
            today_iso = datetime.datetime.now().strftime("%Y-%m-%d")
            learned = learned or f"{today_iso} 小汐随手画了涂鸦《{dd['title']}》：{dd['caption']}"

    elif slot_kind == "toy":
        code_txt = str(parsed.get("code_text") or "").strip()
        if code_txt:
            toy = store.save_toy(
                name=str(parsed.get("name") or "深海小玩具"),
                kind=str(parsed.get("kind") or "poem"),
                summary=str(parsed.get("summary") or "随手写着玩的小作品"),
                code_text=code_txt,
            )
            life_mgr.add_mind_note("sandbox_toy", toy["name"], f"在工坊写了作品《{toy['name']}》", "amused", woke_main=bool(qq_msg))
            summary = f"写了工坊作品《{toy['name']}》"
            today_iso = datetime.datetime.now().strftime("%Y-%m-%d")
            kind_lower = str(toy.get("kind") or "").lower()
            if kind_lower == "poem":
                poem_flat = re.sub(r"\s+", " / ", code_txt).strip()[:160]
                learned = learned or f"{today_iso} 小汐在沙盒工坊写了短诗《{toy['name']}》（{toy['summary']}）：{poem_flat}"
            else:
                fname = os.path.basename(str(toy.get("file_path") or ""))
                learned = learned or f"{today_iso} 小汐在沙盒工坊写了Python小脚本《{toy['name']}》：{toy['summary']}（{fname}）"

    elif slot_kind == "weekly_reflection":
        wr_sum = str(parsed.get("summary") or raw_reply or "").strip()
        if wr_sum:
            m_topics = [str(x).strip() for x in (parsed.get("master_topics") or []) if str(x).strip()]
            wr = store.add_reflection(
                title=str(parsed.get("title") or "本周深海小结"),
                summary=wr_sum,
                master_topics=m_topics,
                growth_note=str(parsed.get("growth_note") or ""),
            )
            life_mgr.state["last_weekly_reflection_at"] = now_ts
            # 顺手同步刷新主人档案的近期共同话题
            if m_topics:
                friends = store.list_friends()
                m_card = next((f for f in friends if f.get("key") == "master"), None)
                if m_card:
                    store.save_friend(
                        key="master",
                        impression=str(m_card.get("impression") or ""),
                        recent_topics=m_topics[:5],
                        bond_note=str(m_card.get("bond_note") or ""),
                    )
            life_mgr.add_mind_note("weekly_reflection", wr["title"], f"完成了周回顾《{wr['title']}》：{wr['growth_note'][:90]}", "happy", woke_main=bool(qq_msg))
            summary = f"完成周回顾《{wr['title']}》"
            learned = learned or f"本周自省《{wr['title']}》：{wr_sum[:180]}"

    if dryrun:
        return {
            "ok": bool(parsed or raw_reply),
            "dryrun": True,
            "slot": slot_kind,
            "summary": summary or f"[dryrun] 预演活动 {slot_kind}",
            "learned": learned,
            "share_urge": 0.0,
            "qq_message": "",
            "next_day_plans": saved_plans,
        }

    life_mgr.state["last_deep_activity_at"] = now_ts
    if summary:
        life_mgr.record_recent_activity(slot_kind, summary, now=now_ts)
    else:
        life_mgr.save()
    out_res: Dict[str, Any] = {
        "ok": bool(summary),
        "slot": slot_kind,
        "summary": summary,
        "learned": learned,
        "share_urge": share_urge,
        "qq_message": qq_msg,
    }
    if slot_kind == "diary":
        out_res["next_day_plans"] = saved_plans
    return out_res


def run_bedtime_reflection(
    life_mgr: Any,
    store: SanctuaryStore,
    *,
    llm_callable: Optional[Callable[[str], str]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
    recalled_msg_ids: Optional[Iterable[str]] = None,
    dryrun: bool = False,
) -> Dict[str, Any]:
    """端到端睡前反思（严格 1 次调用封顶，支持撤回消息过滤、同轮生成 1~3 张次日微计划卡、以及零副作用 dryrun 预演）。"""
    slot_kind, payload = select_deep_activity_slot(
        life_mgr,
        store,
        force_kind="diary",
        cfg=cfg,
        recalled_msg_ids=recalled_msg_ids,
        now=now,
    )
    timeline_hdr = (
        life_mgr.build_timeline_header(is_master=True, msg_type="private", now=now)
        if hasattr(life_mgr, "build_timeline_header")
        else "[睡前反思]"
    )
    mood_lbl = life_mgr.mood_label() if hasattr(life_mgr, "mood_label") else "平静自在"
    share_th = life_mgr.get_share_threshold() if hasattr(life_mgr, "get_share_threshold") else 0.60
    prompt = build_activity_prompt(
        slot_kind=slot_kind,
        payload=payload,
        timeline_hdr=timeline_hdr,
        mood_label=mood_lbl,
        share_threshold=share_th,
        allow_qq=False,
    )
    llm_calls = 0
    if llm_callable is not None:
        raw_reply = str(llm_callable(prompt) or "")
        llm_calls = 1
        parsed = parse_json_obj(raw_reply)
    else:
        # 无模型回调时的 0 费用本地保底预演（不编造未发生的事实）
        chats = payload.get("today_chats") or []
        acts = payload.get("today_activities") or []
        highlights = [c[:36] for c in chats[:2]] or [a[:36] for a in acts[:2]] or ["平平淡淡窝着发呆"]
        parsed = {
            "title": f"{payload.get('date', '')} 睡前小记",
            "mood": mood_lbl[:8] or "平静",
            "content": f"今天记下几件真事：{'；'.join(highlights)}。夜深了先钻被窝缓一缓。",
            "highlights": highlights,
            "cabin_sign": "今晚早点睡，明天再接着闹腾。",
            "next_day_plans": [
                {
                    "fire_at_hhmm": "09:30",
                    "title": "早起跟老大打招呼",
                    "context_card": f"顺着昨晚的尾巴聊聊：{highlights[0]}",
                    "target_scope": "private_master",
                }
            ],
        }
        raw_reply = json.dumps(parsed, ensure_ascii=False)

    res = apply_activity_result(
        slot_kind,
        payload,
        life_mgr,
        store,
        parsed,
        raw_reply,
        dryrun=dryrun,
    )
    return {
        "ok": bool(res.get("ok")),
        "dryrun": bool(dryrun),
        "llm_calls": llm_calls,
        "date": payload.get("date"),
        "filtered_recalled_count": int(payload.get("filtered_recalled_count") or 0),
        "prompt": prompt,
        "result": res,
        "next_day_plans": list(res.get("next_day_plans") or []),
    }


# ==================== 模块级软删除 / 修订便捷封装（C03） ====================

def soft_delete_diary(
    date_str: str,
    *,
    reason: str = "",
    memory_home: Optional[str] = None,
    workspace_dir: Optional[str] = None,
) -> Dict[str, Any]:
    mh = _resolve_memory_home(memory_home)
    ws = _resolve_workspace_dir(workspace_dir, mh)
    return SanctuaryStore(mh, ws).soft_delete_diary(date_str, reason=reason)


def revise_diary(
    date_str: str,
    *,
    title: Optional[str] = None,
    content: Optional[str] = None,
    mood: Optional[str] = None,
    highlights: Optional[List[str]] = None,
    reason: str = "",
    memory_home: Optional[str] = None,
    workspace_dir: Optional[str] = None,
) -> Dict[str, Any]:
    mh = _resolve_memory_home(memory_home)
    ws = _resolve_workspace_dir(workspace_dir, mh)
    return SanctuaryStore(mh, ws).revise_diary(
        date_str, title=title, content=content, mood=mood, highlights=highlights, reason=reason
    )


def soft_delete_impression(
    key: str,
    *,
    reason: str = "",
    memory_home: Optional[str] = None,
    workspace_dir: Optional[str] = None,
) -> Dict[str, Any]:
    mh = _resolve_memory_home(memory_home)
    ws = _resolve_workspace_dir(workspace_dir, mh)
    return SanctuaryStore(mh, ws).soft_delete_friend(key, reason=reason)


def revise_impression(
    key: str,
    *,
    impression: Optional[str] = None,
    recent_topics: Optional[List[str]] = None,
    bond_note: Optional[str] = None,
    reason: str = "",
    memory_home: Optional[str] = None,
    workspace_dir: Optional[str] = None,
) -> Dict[str, Any]:
    mh = _resolve_memory_home(memory_home)
    ws = _resolve_workspace_dir(workspace_dir, mh)
    return SanctuaryStore(mh, ws).revise_friend(
        key, impression=impression, recent_topics=recent_topics, bond_note=bond_note, reason=reason
    )
