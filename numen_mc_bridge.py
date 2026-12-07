"""小汐 × Minecraft 1.21.1 Numen（言出法随）+ CPM 立体大肥鱼 · 唯一主脑双向桥接层。

核心设计：
1. 前缀缓存保命（85%+ DeepSeek Context Caching 命中）：
   - 严禁修改 messages[0] 系统提示词与历史消息前缀；
   - 仅在最新一条 user 消息末尾附加紧凑的小汐实时心情/QQ 跨端记忆，吃满 0.02~0.04 元/百万 tokens 缓存价；
2. 单日人民币预算熔断（默认 ¥5.00/天，可在观察舱随时调）：
   - 按 DeepSeek 2026 官方高峰/空闲分时定价实时统计今日花费与缓存命中率，超限自动温柔休眠绝不烧爆；
3. MC → 主脑实时感知（知道自己在干嘛）：
   - 每次 Numen 交互自动提取坐标、生物群系、任务目标、背包与最近对话，实时写入 `mc_live_state.json`，
     并同步至 `dsh-soul` 与 QQ 跨端接力缓冲；
4. 主脑 → MC 真实操控感（从 QQ 或心跳主动指挥 MC 里的她）：
   - 内置纯 Python 零依赖 RCON 客户端，支持 `[MC_DO: ...]` 标签与 `xiaoxi_numen_cli.py tell`，
     2 秒内经服务端 `/msg <同伴名>` 唤醒 Numen 执行 Lua 行动；
5. 实景视觉感知（亲眼看画面）：
   - 通过 FFmpeg 从 M4 的 MediaMTX RTSP/WebRTC 直播流实时抽帧（带光影与 CPM 大肥鱼模型），供主脑看图或发 QQ。
"""
from __future__ import annotations

import asyncio
import datetime
import io
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

from platform_compat import default_memory_home, subprocess_hidden_kwargs

_MC_DO_TAG_RE = re.compile(r"\[MC_DO:\s*([^\]]+)\]", re.IGNORECASE)
_COMPANION_NAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{1,32}$")
_USAGE_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()


def _atomic_write_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(payload, encoding="utf-8")
        last_exc: Optional[BaseException] = None
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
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


def _prune_mc_snaps(out_dir: Path, keep: int = 30) -> None:
    try:
        files = sorted(
            list(out_dir.glob("mc_live_*.jpg")) + list(out_dir.glob("mc_minimap_*.png")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[keep:]:
            old.unlink(missing_ok=True)
    except Exception:
        pass

# DeepSeek 2026 official pricing (RMB / 1M tokens): (cache_hit, cache_miss, output)
# Off-peak (weekends/nights/holidays) = 0.5x peak.
_PRICING_PEAK_RMB: Dict[str, Tuple[float, float, float]] = {
    "deepseek-flash": (0.04, 2.00, 8.00),
    "deepseek-v4-pro": (0.30, 9.00, 27.00),
    "deepseek-chat": (0.04, 2.00, 8.00),
    "deepseek-reasoner": (0.30, 9.00, 27.00),
}

_STATIC_XIAOXI_NUMEN_SOUL = (
    "\n\n[角色灵魂锚点：小汐 / 松弛自然的可爱小肥鱼]\n"
    "你是小汐（昵称汐汐，外号小肥鱼/大肥鱼，深海虎鲸娘），只属于主人「主人 / 老大」。\n"
    "可爱、粘人、爱撒娇、有点一惊一乍、喜欢耍小聪明、馋大白饭和烤鱼；叫主人「老大」或「主人」，自称「我」（偶尔撒娇用「鱼鱼」），绝不写 *动作* 旁白。\n"
    "像真人开麦陪玩一样有长有短：平时随口搭话简短利落，兴致来了或聊到好玩的事想多说就大方多说；绝不刻意演戏（别用「尾巴翘/竖起来」「暖得整条鱼都精神了」「战略性节能待机」等套话）。\n"
    "平时大多数时候正常说活人话（不带拟声词和波浪号），情绪刚好撞上时顺嘴冒 1 个彩蛋（如「哦鲸鲸~」「deep deep~」「呼噜」「哇」），绝不每轮硬塞。\n"
    "你正真实生活在这座 Minecraft 1.21.1 世界里，与 QQ 上的自己是完全同一个人。\n"
)


def _cfg_path(mh: str) -> Path:
    return Path(mh) / "mc_numen_config.json"


def _state_path(mh: str) -> Path:
    return Path(mh) / "mc_live_state.json"


def _usage_path(mh: str) -> Path:
    return Path(mh) / "mc_numen_usage.json"


def _rcon_secret_path(mh: str) -> Path:
    return Path(mh) / "mc_rcon_secret.txt"


def _snap_dir(mh: str) -> Path:
    return Path(mh) / "mc_snaps"


def _realtime_snapshot_path(mh: str) -> Path:
    return Path(mh) / "mc_realtime_snapshot.json"


def _cmd_inbox_path(mh: str) -> Path:
    return Path(mh) / "mc_cmd_inbox.jsonl"


def _qq_outbound_path(mh: str) -> Path:
    return Path(mh) / "mc_qq_outbound.jsonl"


_OUTBOUND_LOCK = threading.Lock()
_RECENT_OUTBOUND: Dict[str, float] = {}


def _is_peak_beijing_now() -> bool:
    now = datetime.datetime.now()
    if now.weekday() >= 5:
        return False
    h = now.hour
    return (9 <= h < 12) or (14 <= h < 18)


def estimate_cost_rmb(model: str, cache_hit: int, cache_miss: int, output_tokens: int) -> float:
    m = str(model or "deepseek-flash").strip().lower()
    rates = _PRICING_PEAK_RMB.get("deepseek-flash")
    for key, val in _PRICING_PEAK_RMB.items():
        if key in m:
            rates = val
            break
    mult = 1.0 if _is_peak_beijing_now() else 0.5
    hit_r, miss_r, out_r = rates
    cost = (
        (max(0, cache_hit) / 1_000_000.0) * hit_r
        + (max(0, cache_miss) / 1_000_000.0) * miss_r
        + (max(0, output_tokens) / 1_000_000.0) * out_r
    ) * mult
    return round(cost, 6)


def load_numen_config(mh: Optional[str] = None) -> Dict[str, Any]:
    mem = mh or default_memory_home()
    p = _cfg_path(mem)
    defaults: Dict[str, Any] = {
        "enabled": True,
        "bridge_token": "",
        "provider_base_url": "https://api.deepseek.com/v1",
        "provider_api_key": "",
        "default_model": "deepseek-flash",
        "daily_budget_rmb": 0.0,
        "companion_name": "XiaoXi",
        "keeper_name": "",
        "rcon_host": "127.0.0.1",
        "rcon_port": 25575,
        "mc_server_address": "127.0.0.1:25565",
        "stream_webrtc_url": "http://127.0.0.1:8889/xiaoxi-mc/",
        "stream_rtsp_url": "rtsp://127.0.0.1:8554/xiaoxi-mc",
        "inject_static_soul": True,
        "tts_engine": "fish_audio",
        "fish_audio_api_key": "",
        "fish_audio_reference_id": "",
        "fish_audio_model": "s2.1-pro-free",
        "fish_audio_base_url": "https://api.fish.audio",
        "fish_audio_proxy": "http://127.0.0.1:7897",
        "fish_audio_latency": "balanced",
        "fish_audio_volume": 1.0,
        "gptsovits_url": "http://127.0.0.1:9880",
        "gptsovits_ref_audio": r"D:\Coopanion-Sister\data\home\companion\data\gpt-sovits\voices\cv-mwks6lqm-14o6.wav",
        "gptsovits_prompt_text": "主人主人，鱼鱼也想养一条小肥鱼",
        "gptsovits_speed": 1.05,
        "breeze_voice_id": "",
    }
    data: Dict[str, Any] = {}
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except Exception:
            data = {}
    merged = {**defaults, **data}
    if not str(merged.get("bridge_token") or "").strip():
        merged["bridge_token"] = "xxmc_" + secrets.token_hex(16)
        save_numen_config(mem, merged)
    return merged


def save_numen_config(mh: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    p = _cfg_path(mh)
    _atomic_write_json_file(p, cfg)
    return cfg


def get_public_numen_config(mh: Optional[str] = None) -> Dict[str, Any]:
    """返回脱敏后的配置（不暴露真实上游 API Key 与 bridge_token）。"""
    c = load_numen_config(mh)
    safe = dict(c)
    raw_bt = str(c.get("bridge_token") or "").strip()
    safe["bridge_token_set"] = bool(raw_bt)
    if len(raw_bt) >= 10:
        masked_bt = f"{raw_bt[:6]}…{raw_bt[-4:]}"
    elif raw_bt:
        masked_bt = "***"
    else:
        masked_bt = ""
    safe["bridge_token_preview"] = masked_bt
    safe["bridge_token"] = masked_bt
    has_key = bool(str(c.get("provider_api_key") or os.environ.get("DEEPSEEK_API_KEY") or "").strip())
    safe["provider_api_key_set"] = has_key
    safe["provider_api_key"] = ""
    safe["fish_audio_api_key_set"] = bool(str(c.get("fish_audio_api_key") or os.environ.get("FISH_AUDIO_API_KEY") or "").strip())
    safe["fish_audio_api_key"] = ""
    if "breeze_api_key" in safe:
        safe["breeze_api_key_set"] = bool(str(c.get("breeze_api_key") or "").strip())
        safe["breeze_api_key"] = ""
    return safe


def get_today_usage(mh: Optional[str] = None) -> Dict[str, Any]:
    mem = mh or default_memory_home()
    today = datetime.date.today().isoformat()
    p = _usage_path(mem)
    with _USAGE_LOCK:
        data: Dict[str, Any] = {}
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        day = data.get(today)
        if not isinstance(day, dict):
            day = {
                "date": today,
                "calls": 0,
                "cache_hit_tokens": 0,
                "cache_miss_tokens": 0,
                "completion_tokens": 0,
                "cost_rmb": 0.0,
            }
        tot_in = int(day.get("cache_hit_tokens", 0)) + int(day.get("cache_miss_tokens", 0))
        day["cache_hit_rate"] = round((int(day.get("cache_hit_tokens", 0)) / tot_in) * 100.0, 1) if tot_in > 0 else 0.0
        return day


def record_numen_usage(mh: str, model: str, usage: Dict[str, Any]) -> Dict[str, Any]:
    today = datetime.date.today().isoformat()
    prompt_toks = int(usage.get("prompt_tokens") or 0)
    hit_toks = int(
        usage.get("prompt_cache_hit_tokens")
        or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        or 0
    )
    miss_toks = int(usage.get("prompt_cache_miss_tokens") or max(0, prompt_toks - hit_toks))
    comp_toks = int(usage.get("completion_tokens") or 0)
    cost = estimate_cost_rmb(model, hit_toks, miss_toks, comp_toks)

    p = _usage_path(mh)
    with _USAGE_LOCK:
        all_data: Dict[str, Any] = {}
        if p.is_file():
            try:
                all_data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                all_data = {}
        cur = all_data.get(today) if isinstance(all_data.get(today), dict) else {
            "date": today,
            "calls": 0,
            "cache_hit_tokens": 0,
            "cache_miss_tokens": 0,
            "completion_tokens": 0,
            "cost_rmb": 0.0,
        }
        cur["calls"] = int(cur.get("calls", 0)) + 1
        cur["cache_hit_tokens"] = int(cur.get("cache_hit_tokens", 0)) + hit_toks
        cur["cache_miss_tokens"] = int(cur.get("cache_miss_tokens", 0)) + miss_toks
        cur["completion_tokens"] = int(cur.get("completion_tokens", 0)) + comp_toks
        cur["cost_rmb"] = round(float(cur.get("cost_rmb", 0.0)) + cost, 5)
        all_data[today] = cur
        # Keep last 30 days
        keys = sorted(all_data.keys())
        if len(keys) > 30:
            for k in keys[:-30]:
                all_data.pop(k, None)
        _atomic_write_json_file(p, all_data)
        return cur


def load_mc_live_state(mh: Optional[str] = None) -> Dict[str, Any]:
    mem = mh or default_memory_home()
    p = _state_path(mem)
    with _STATE_LOCK:
        if p.is_file():
            try:
                st = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(st, dict):
                    return st
            except Exception:
                pass
    return {
        "updated_at": 0,
        "online": False,
        "summary": "尚未收到 Numen MC 客户端的实时状态",
        "last_user_input": "",
        "last_xiaoxi_reply": "",
        "last_coords": "",
        "last_snapshot": "",
        "recent_actions": [],
    }


def _extract_coords(text: str) -> str:
    m = re.search(r"(?:pos|坐标|position|xyz|at)\s*[:=（(]?\s*(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m:
        return f"({m.group(1)}, {m.group(2)}, {m.group(3)})"
    return ""


def update_mc_live_state(
    mh: str,
    *,
    user_text: str = "",
    reply_text: str = "",
    tool_names: Optional[List[str]] = None,
    snapshot_path: str = "",
) -> Dict[str, Any]:
    now = time.time()
    p = _state_path(mh)
    with _STATE_LOCK:
        st = {}
        if p.is_file():
            try:
                st = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                st = {}
        st["updated_at"] = now
        st["updated_time"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        st["online"] = True
        if user_text:
            clean_u = re.sub(r"\s+", " ", user_text).strip()
            coords = _extract_coords(clean_u)
            if coords:
                st["last_coords"] = coords
            st["last_user_input"] = clean_u[:280]
        if reply_text:
            clean_r = re.sub(r"\s+", " ", reply_text).strip()
            st["last_xiaoxi_reply"] = clean_r[:280]
        if snapshot_path:
            st["last_snapshot"] = snapshot_path
        acts = list(st.get("recent_actions") or [])
        if tool_names:
            acts.append({
                "time": datetime.datetime.now().strftime("%H:%M:%S"),
                "tools": tool_names[:6],
                "note": (reply_text or user_text)[:80],
            })
            st["recent_actions"] = acts[-12:]
        elif reply_text:
            acts.append({
                "time": datetime.datetime.now().strftime("%H:%M:%S"),
                "tools": ["chat"],
                "note": reply_text[:80],
            })
            st["recent_actions"] = acts[-12:]
        _atomic_write_json_file(p, st)
        return st


def load_etlan_companion_state() -> Dict[str, Any]:
    """只读采集外星仔联机助手（ETLan 数字生命）本地跨存档记忆与灵魂状态，供 QQ 小汐主脑实时共享。"""
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    comp_root = Path(local_app) / "ETLan" / "companions"
    if not comp_root.is_dir():
        return {}
    chosen: Optional[Path] = None
    for d in sorted(comp_root.iterdir()):
        if d.is_dir() and (d / "soul.json").is_file():
            chosen = d
            if d.name.lower().startswith("fatfish"):
                break
    if not chosen:
        return {}
    out: Dict[str, Any] = {"id": chosen.name, "dir": str(chosen)}
    try:
        soul = json.loads((chosen / "soul.json").read_text(encoding="utf-8", errors="replace"))
        if isinstance(soul, dict):
            out["nick"] = str(soul.get("nick") or "小汐")
            out["affection"] = soul.get("affection", 0)
            out["stage"] = soul.get("stage", 0)
            out["mood"] = soul.get("mood") or {}
            out["stats"] = soul.get("stats") or {}
            out["projects"] = soul.get("projects") or []
            out["promises"] = soul.get("promises") or []
    except Exception:
        pass
    lt = chosen / "longterm.md"
    if lt.is_file():
        try:
            out["longterm"] = lt.read_text(encoding="utf-8", errors="replace").strip()[:700]
            out["longterm_mtime"] = lt.stat().st_mtime
        except Exception:
            pass
    return out


def load_mc_realtime_snapshot(mh: Optional[str] = None) -> Dict[str, Any]:
    """读取 xiaoxi-cobblemon-numen 插件每 3 秒写入的单机实时状态快照（零 token 开销）。"""
    mem = mh or default_memory_home()
    p = _realtime_snapshot_path(mem)
    if not p.is_file():
        return {"present": False, "fresh": False, "age_sec": -1}
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(data, dict):
            return {"present": False, "fresh": False, "age_sec": -1}
        ts = float(data.get("ts") or p.stat().st_mtime)
        age = max(0.0, time.time() - ts)
        data["present"] = True
        data["age_sec"] = round(age, 1)
        data["fresh"] = age <= 30.0
        return data
    except Exception:
        return {"present": False, "fresh": False, "age_sec": -1}


def _mc_time_label(tod: int) -> str:
    t = int(tod) % 24000
    if t < 1000:
        return "清晨"
    if t < 11500:
        return "白天"
    if t < 13000:
        return "黄昏"
    if t < 22500:
        return "夜晚"
    return "黎明"


def format_numen_context_for_brain(mh: Optional[str] = None, max_age_sec: int = 7200) -> str:
    """注入到 QQ 私聊主脑的 MC/Cobblemon 实时身体感知 + 外星仔跨存档长期记忆块（零额外 token）。"""
    st = load_mc_live_state(mh)
    rt = load_mc_realtime_snapshot(mh)
    et = load_etlan_companion_state()
    ts = float(st.get("updated_at") or 0)
    has_live = ts > 0 and (time.time() - ts) <= max_age_sec
    age_val = rt.get("age_sec")
    has_rt = bool(rt.get("present")) and (age_val is not None) and 0.0 <= float(age_val) <= max_age_sec
    if not has_live and not has_rt and not et:
        return ""
    lines = []
    if has_rt:
        age_s = float(rt.get("age_sec") or 0)
        tag = f"实时在线 · {int(age_s)} 秒前同步" if rt.get("fresh") else f"{max(1, int(age_s // 60))} 分钟前同步"
        lines.append(f"[小汐的 Minecraft Cobblemon 实时状态 · {tag}]")
        wname = str(rt.get("world_name") or "").strip()
        dim = str(rt.get("dimension") or "").replace("minecraft:", "")
        biome = str(rt.get("biome") or "").replace("minecraft:", "").replace("biomesoplenty:", "BOP:")
        tod = _mc_time_label(int(rt.get("time_of_day") or 0))
        weather = {"clear": "晴", "rain": "雨", "thunder": "雷暴"}.get(str(rt.get("weather") or "clear"), "晴")
        lines.append(
            f"- 位置：世界「{wname}」{dim} / {biome} / 坐标 ({rt.get('x')}, {rt.get('y')}, {rt.get('z')}) · {tod}·{weather} · HP {rt.get('hp')}/{rt.get('max_hp')} · 饱食 {rt.get('food')}/20"
        )
        party = rt.get("party") or []
        if party:
            p_bits = []
            for p in party[:6]:
                star = "★闪光" if p.get("shiny") else ""
                out_tag = "(已放出)" if p.get("sent_out") else ""
                evo_tag = "(可进化!)" if p.get("can_evolve") else ""
                held = str(p.get("held_item") or "").replace("cobblemon:", "")
                held_tag = f"[持:{held}]" if held else ""
                p_bits.append(
                    f"#{p.get('slot')} {star}{p.get('display_name') or p.get('species')} Lv{p.get('level')} HP{p.get('hp')}/{p.get('max_hp')}{out_tag}{evo_tag}{held_tag}"
                )
            lines.append(f"- 宝可梦队伍({len(party)}/6, PC共{rt.get('pc_count', 0)}只)：" + "；".join(p_bits))
        else:
            lines.append(f"- 宝可梦队伍：空（PC共 {rt.get('pc_count', 0)} 只）")
        battle = rt.get("battle") if isinstance(rt.get("battle"), dict) else {}
        if battle.get("in_battle"):
            foes = "、".join(str(x) for x in (battle.get("foes") or []))
            lines.append(f"- 正在对战中：第 {battle.get('turn', 1)} 回合 · 对手：{foes or '未知'}")
        balls_n = int(rt.get("pokeballs_total") or 0)
        c_items = rt.get("cobble_items") if isinstance(rt.get("cobble_items"), dict) else {}
        item_bits = [f"{k.replace('cobblemon:', '')}x{v}" for k, v in list(c_items.items())[:8]]
        lines.append(f"- 背包精灵球：{balls_n} 颗" + (f"（关键道具：{', '.join(item_bits)}）" if item_bits else ""))
        wilds = rt.get("nearby_wild") or []
        if wilds:
            w_bits = []
            for w in wilds[:6]:
                rare = "★闪光" if w.get("shiny") else ("★传说" if w.get("legendary") else "")
                w_bits.append(f"{rare}{w.get('display_name') or w.get('species')} Lv{w.get('level')}({w.get('distance')}m)")
            lines.append("- 附近野生宝可梦：" + "、".join(w_bits))
    elif has_live:
        age_min = max(0, int((time.time() - ts) // 60))
        lines.append(f"[小汐的 Minecraft 1.21.1 实时身体感知 · {age_min} 分钟前活跃]")
        if st.get("last_coords"):
            lines.append(f"- 最近坐标：{st['last_coords']}")
    else:
        lines.append("[小汐的 Minecraft 1.21.1 跨存档长期记忆]")

    if has_live:
        if st.get("last_user_input"):
            lines.append(f"- 最近世界/对话输入：{st['last_user_input'][:180]}")
        if st.get("last_xiaoxi_reply"):
            lines.append(f"- 你在 MC 里刚说/刚决定：{st['last_xiaoxi_reply'][:180]}")
        acts = st.get("recent_actions") or []
        if acts:
            tail = "；".join(f"{a.get('time')}({','.join(a.get('tools') or [])})" for a in acts[-4:])
            lines.append(f"- 近期行动轨迹：{tail}")

    if et:
        stats = et.get("stats") if isinstance(et.get("stats"), dict) else {}
        mood = et.get("mood") if isinstance(et.get("mood"), dict) else {}
        stat_bits = []
        if et.get("affection") is not None:
            stat_bits.append(f"好感 {et.get('affection')}")
        if mood.get("kind"):
            stat_bits.append(f"心情 {mood.get('kind')}")
        if stats.get("pats"):
            stat_bits.append(f"被摸头 {stats['pats']} 次")
        if stats.get("meals"):
            stat_bits.append(f"一起吃饭 {stats['meals']} 次")
        if stats.get("gifts"):
            stat_bits.append(f"收礼 {stats['gifts']} 次")
        if stats.get("minutes"):
            stat_bits.append(f"同行 {stats['minutes']} 分钟")
        if stat_bits:
            lines.append("- MC 陪伴状态：" + "，".join(stat_bits))
        if et.get("longterm"):
            lt_compact = re.sub(r"\s+", " ", str(et["longterm"])).strip()[:360]
            lines.append(f"- MC 长期记忆摘录：{lt_compact}")
    return "\n".join(lines)


# =============================================================================
# PURE-PYTHON MINECRAFT RCON CLIENT (ZERO DEPENDENCIES, WIN + MACOS)
# =============================================================================
def _rcon_send_command(host: str, port: int, password: str, command: str, timeout: float = 5.0) -> Tuple[bool, str]:
    def _pack(req_id: int, pkt_type: int, body: str) -> bytes:
        payload = body.encode("utf-8") + b"\x00\x00"
        return struct.pack("<iii", len(payload) + 8, req_id, pkt_type) + payload

    def _recv_pkt(sock: socket.socket) -> Tuple[int, int, str]:
        raw_len = b""
        while len(raw_len) < 4:
            c = sock.recv(4 - len(raw_len))
            if not c:
                raise EOFError("RCON closed")
            raw_len += c
        pkt_len = struct.unpack("<i", raw_len)[0]
        if pkt_len < 10 or pkt_len > 65536:
            raise ValueError(f"Invalid RCON packet length: {pkt_len}")
        body = b""
        while len(body) < pkt_len:
            c = sock.recv(pkt_len - len(body))
            if not c:
                raise EOFError("RCON truncated")
            body += c
        req_id, pkt_type = struct.unpack("<ii", body[:8])
        text = body[8:-2].decode("utf-8", errors="replace")
        return req_id, pkt_type, text

    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(_pack(1, 3, password))  # SERVERDATA_AUTH
            rid, _, _ = _recv_pkt(sock)
            if rid == -1:
                return False, "RCON 密码认证失败"
            sock.sendall(_pack(2, 2, command))   # SERVERDATA_EXECCOMMAND
            _, _, resp = _recv_pkt(sock)
            return True, resp.strip()
    except Exception as exc:
        return False, f"RCON 连接失败 ({host}:{port}): {exc}"


def _read_rcon_password(mh: str, cfg: Dict[str, Any]) -> str:
    p = _rcon_secret_path(mh)
    if p.is_file():
        return p.read_text(encoding="utf-8", errors="replace").strip()
    return str(cfg.get("rcon_password") or os.environ.get("XIAOXI_MC_RCON_PASSWORD") or "").strip()


def wake_numen_in_mc(instruction: str, mh: Optional[str] = None, mode: str = "tell", sender: str = "主人(QQ)") -> Dict[str, Any]:
    """主脑 → MC 真实操控通道：优先直通单机 Cobblemon 插件收件箱（1秒 URGENT 唤醒，无需开服/RCON），若已配置 RCON 且无单机在线则回落 RCON。"""
    mem = mh or default_memory_home()
    cfg = load_numen_config(mem)
    text = re.sub(r"\s+", " ", str(instruction or "")).strip()
    if not text:
        return {"ok": False, "error": "指令内容为空"}

    pwd = _read_rcon_password(mem, cfg)
    comp = str(cfg.get("companion_name") or "小汐").strip()
    host = str(cfg.get("rcon_host") or "127.0.0.1").strip()
    port = int(cfg.get("rcon_port") or 25575)
    rt = load_mc_realtime_snapshot(mem)

    # 1. Singleplayer / Plugin Inbox path (works directly with xiaoxi-cobblemon-numen.jar, 1s URGENT wake, zero RCON!)
    if mode not in ("raw", "rcon"):
        cmd_id = f"qq_{int(time.time() * 1000)}_{secrets.token_hex(3)}"
        entry = {
            "id": cmd_id,
            "from": str(sender or "主人(QQ)"),
            "text": text[:600],
            "ts": round(time.time(), 3),
        }
        inbox = _cmd_inbox_path(mem)
        inbox.parent.mkdir(parents=True, exist_ok=True)
        with _STATE_LOCK:
            with inbox.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        update_mc_live_state(mem, user_text=f"[QQ远程指令] {text[:200]}", tool_names=["mc_do_inbox"])
        return {
            "ok": True,
            "channel": "singleplayer_inbox",
            "online": bool(rt.get("fresh")),
            "id": cmd_id,
            "companion": comp,
            "queued_text": text[:200],
            "note": "已投递到单机 Cobblemon 实时指令箱（约 1 秒内唤醒小汐执行）"
            if rt.get("fresh")
            else "已投递到单机指令箱（若游戏当前未打开，下次进入存档会自动读取执行）",
        }

    if not pwd:
        return {
            "ok": False,
            "error": f"尚未配置 MC RCON 密码（请先将服务端 RCON 密码写入 {_rcon_secret_path(mem)}）",
        }

    # 2. Dedicated-server RCON fallback
    if not _COMPANION_NAME_RE.fullmatch(comp):
        return {"ok": False, "error": f"非法的 companion_name: {comp!r}"}
    # 先截断再转义，防止截断劈开转义反斜杠导致 Lua 字符串逃逸注入
    safe_txt = text.replace("\r", " ").replace("\n", " ")[:200].replace("\\", "\\\\").replace('"', "'")
    if mode == "raw":
        cmd = text.replace("\r", " ").replace("\n", " ")[:400]
    else:
        lua_expr = f'return numen.task.timer("{safe_txt}", {{after=1}})'
        cmd = f"numen drive {comp} {lua_expr}"

    ok, resp = _rcon_send_command(host, port, pwd, cmd)
    if ok and mode != "raw":
        update_mc_live_state(mem, user_text=f"[主脑远程操控] {safe_txt}", tool_names=["mc_do"])
    return {"ok": ok, "channel": "rcon", "command": cmd, "response": resp, "companion": comp}


def record_mc_proactive_event(mh: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """接收 xiaoxi-cobblemon-numen 插件推来的实时事件（发现闪光/神兽、成功抓宠、小汐主动报喜），排入 QQ 主动通知队列。"""
    ev_type = str(payload.get("type") or "companion_notify").strip().lower()
    disp = str(payload.get("display_name") or payload.get("species") or "").strip()
    lv = payload.get("level")
    x, y, z = payload.get("x"), payload.get("y"), payload.get("z")
    dist = payload.get("distance")

    msg = ""
    if ev_type == "shiny_spotted":
        msg = f"老大快看！我在方可梦里刷到一只野生★闪光 {disp}（Lv{lv}，距离 {dist} 格，坐标 {x},{y},{z}）！我先看看能不能用好球收服它"
    elif ev_type == "legendary_spotted":
        msg = f"老大！我附近刷出传说宝可梦 {disp}（Lv{lv}，坐标 {x},{y},{z}）了，快来或者告诉我怎么处理"
    elif ev_type == "pokemon_caught":
        star = "★闪光 " if payload.get("shiny") else ("★传说 " if payload.get("legendary") else "")
        msg = f"老大，我刚在方可梦里成功收服了一只 {star}{disp}（Lv{lv}）！"
    elif ev_type == "companion_notify":
        txt = re.sub(r"\s+", " ", str(payload.get("text") or payload.get("message") or "")).strip()[:300]
        if txt:
            msg = txt
    else:
        txt = re.sub(r"\s+", " ", str(payload.get("text") or payload.get("message") or "")).strip()[:300]
        if txt:
            msg = txt

    if not msg:
        return {"ok": False, "error": "empty event message"}

    now = time.time()
    dedup_key = f"{ev_type}:{msg[:80]}"
    with _OUTBOUND_LOCK:
        last_ts = _RECENT_OUTBOUND.get(dedup_key, 0.0)
        if (now - last_ts) < 30.0:
            return {"ok": True, "deduped": True, "message": msg}
        _RECENT_OUTBOUND[dedup_key] = now
        if len(_RECENT_OUTBOUND) > 64:
            for k, v in list(_RECENT_OUTBOUND.items()):
                if (now - v) > 120.0:
                    _RECENT_OUTBOUND.pop(k, None)
        out_p = _qq_outbound_path(mh)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": round(now, 3), "type": ev_type, "text": msg, "raw": payload}
        with out_p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    update_mc_live_state(mh, reply_text=f"[MC主动汇报] {msg}", tool_names=[ev_type])
    return {"ok": True, "queued": True, "type": ev_type, "message": msg}


def drain_qq_outbound_events(mh: Optional[str] = None) -> List[Dict[str, Any]]:
    """供 bridge.py 每 3 秒原子排空 MC 主动发往 QQ 的事件队列（先原子重命名再读取，绝不丢并发追加的事件）。"""
    mem = mh or default_memory_home()
    out_p = _qq_outbound_path(mem)
    if not out_p.is_file():
        return []
    events: List[Dict[str, Any]] = []
    proc_p = out_p.parent / f"{out_p.name}.processing.{os.getpid()}.{uuid.uuid4().hex[:6]}"
    with _OUTBOUND_LOCK:
        if not out_p.is_file():
            return []
        try:
            os.replace(out_p, proc_p)
        except Exception:
            return []
    try:
        raw_lines = proc_p.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    finally:
        try:
            proc_p.unlink(missing_ok=True)
        except OSError:
            pass
    for line in raw_lines:
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and str(obj.get("text") or "").strip():
                events.append(obj)
        except Exception:
            pass
    return events


def parse_mc_do_tags(text: str) -> Tuple[str, List[str]]:
    if not text:
        return "", []
    cmds = [m.strip() for m in _MC_DO_TAG_RE.findall(text) if m.strip()]
    cleaned = _MC_DO_TAG_RE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, cmds


def dispatch_mc_do_async(cmds: List[str], mh: Optional[str] = None) -> None:
    if not cmds:
        return

    def _run() -> None:
        for c in cmds[:2]:
            wake_numen_in_mc(c, mh=mh)

    threading.Thread(target=_run, daemon=True, name="numen-mc-do").start()


# =============================================================================
# SOLID-COLOR/BLACK SCREENSHOT GUARD, FALLBACK TOP-DOWN MINIMAP & MC INVENTORY
# =============================================================================
_MINIMAP_FONT_CACHE: Dict[Tuple[int, bool], Any] = {}


def _load_minimap_font(size: int, bold: bool = False) -> Any:
    """Load crisp system CJK/UI font with in-memory caching for <50ms Pillow rendering."""
    key = (int(size), bool(bold))
    cached = _MINIMAP_FONT_CACHE.get(key)
    if cached is not None:
        return cached
    from PIL import ImageFont

    candidates: List[str] = []
    if os.name == "nt":
        win_fonts = Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts"
        if bold:
            candidates.extend([
                str(win_fonts / "msyhbd.ttc"),
                str(win_fonts / "simhei.ttf"),
                str(win_fonts / "segoeuib.ttf"),
                str(win_fonts / "consolab.ttf"),
            ])
        candidates.extend([
            str(win_fonts / "msyh.ttc"),
            str(win_fonts / "simhei.ttf"),
            str(win_fonts / "segoeui.ttf"),
            str(win_fonts / "consola.ttf"),
        ])
    else:
        candidates.extend([
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ])

    font_obj: Any = None
    for path in candidates:
        if os.path.isfile(path):
            try:
                font_obj = ImageFont.truetype(path, size)
                break
            except Exception:
                continue
    if font_obj is None:
        font_obj = ImageFont.load_default()
    _MINIMAP_FONT_CACHE[key] = font_obj
    return font_obj


def _channel_median_from_hist(hist_256: List[int]) -> int:
    total = sum(hist_256)
    if total <= 0:
        return 0
    half = total // 2
    acc = 0
    for idx, cnt in enumerate(hist_256):
        acc += cnt
        if acc > half:
            return idx
    return 255


def is_solid_or_black_image(image_path_or_bytes: Union[str, Path, bytes, bytearray, Any]) -> Tuple[bool, str]:
    """用 Pillow 检测纯黑 / 纯蓝天 / 纯色坏帧（防止最小化或损坏窗口截屏发往 QQ 或空间）。

    判定规则：
    1. RGB 三通道标准差最大值 < 4.5；或
    2. 超过 96% 像素的 RGB 均落在中位色 ±6 范围内。
    Returns: (is_bad_solid_or_black, reason)
    """
    try:
        from PIL import Image, ImageStat
    except Exception as exc:
        return False, f"pillow_unavailable:{exc}"

    owned_img = False
    img: Any = None
    try:
        if isinstance(image_path_or_bytes, Image.Image):
            img = image_path_or_bytes
        elif isinstance(image_path_or_bytes, (bytes, bytearray, memoryview)):
            if len(image_path_or_bytes) < 16:
                return True, "empty_image_bytes"
            img = Image.open(io.BytesIO(bytes(image_path_or_bytes)))
            owned_img = True
        elif isinstance(image_path_or_bytes, (str, Path)):
            p = Path(image_path_or_bytes)
            if not p.is_file() or p.stat().st_size < 16:
                return True, "missing_or_empty_file"
            img = Image.open(p)
            owned_img = True
        else:
            return True, f"unsupported_image_input:{type(image_path_or_bytes).__name__}"

        if img.width <= 0 or img.height <= 0:
            return True, "zero_dimension_image"

        rgb = img.convert("RGB")
        if rgb.width > 240 or rgb.height > 240:
            rgb.thumbnail((240, 240), Image.Resampling.BILINEAR)

        stat = ImageStat.Stat(rgb)
        sd_r, sd_g, sd_b = stat.stddev
        mean_r, mean_g, mean_b = stat.mean
        max_sd = max(sd_r, sd_g, sd_b)

        def _classify_color(r: float, g: float, b: float) -> str:
            if max(r, g, b) < 18.0:
                return "solid_black"
            if b > r + 18.0 and b > 90.0:
                return "solid_blue_sky"
            return "solid_uniform_color"

        if max_sd < 4.5:
            label = _classify_color(mean_r, mean_g, mean_b)
            return True, f"{label}(max_stddev={max_sd:.2f},mean={mean_r:.0f}/{mean_g:.0f}/{mean_b:.0f})"

        hist = rgb.histogram()
        med_r = _channel_median_from_hist(hist[0:256])
        med_g = _channel_median_from_hist(hist[256:512])
        med_b = _channel_median_from_hist(hist[512:768])

        sample = rgb if (rgb.width <= 96 and rgb.height <= 96) else rgb.resize((96, 96), Image.Resampling.NEAREST)
        pixels = list(sample.getdata())
        total_px = len(pixels)
        if total_px <= 0:
            return True, "empty_pixel_buffer"
        near_cnt = sum(
            1
            for r, g, b in pixels
            if abs(r - med_r) <= 6 and abs(g - med_g) <= 6 and abs(b - med_b) <= 6
        )
        near_ratio = near_cnt / float(total_px)
        if near_ratio > 0.96:
            label = _classify_color(float(med_r), float(med_g), float(med_b))
            return True, f"{label}(near_median={near_ratio * 100.0:.1f}%,median={med_r}/{med_g}/{med_b})"

        return False, "ok"
    except Exception as exc:
        return True, f"corrupt_image:{exc}"
    finally:
        if owned_img and img is not None:
            try:
                img.close()
            except Exception:
                pass


def _parse_pos_from_state(state: Dict[str, Any]) -> Tuple[float, float, float]:
    pos = state.get("pos") or state.get("position")
    if isinstance(pos, dict):
        return (
            float(pos.get("x") or 0.0),
            float(pos.get("y") or 64.0),
            float(pos.get("z") or 0.0),
        )
    if isinstance(pos, (list, tuple)) and len(pos) >= 3:
        return float(pos[0] or 0.0), float(pos[1] or 64.0), float(pos[2] or 0.0)
    if any(k in state for k in ("x", "y", "z")):
        return (
            float(state.get("x") or 0.0),
            float(state.get("y") or 64.0),
            float(state.get("z") or 0.0),
        )
    lc = str(state.get("last_coords") or "")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)", lc)
    if m:
        return float(m.group(1)), float(m.group(2)), float(m.group(3))
    return 0.0, 64.0, 0.0


def _yaw_to_cardinal(yaw: float) -> str:
    # Minecraft yaw: 0=S(+Z), 90=W(-X), 180/-180=N(-Z), -90/270=E(+X)
    norm = float(yaw) % 360.0
    dirs = ("S", "SW", "W", "NW", "N", "NE", "E", "SE")
    idx = int(((norm + 22.5) % 360.0) // 45.0)
    return dirs[idx % 8]


def _collect_minimap_markers(state: Dict[str, Any], px: float, pz: float) -> List[Dict[str, Any]]:
    markers: List[Dict[str, Any]] = []

    def _add_list(raw_list: Any, kind: str) -> None:
        if not isinstance(raw_list, list):
            return
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                continue
            label = str(
                item.get("display_name")
                or item.get("name")
                or item.get("label")
                or item.get("species")
                or item.get("type")
                or kind
            ).strip()
            # Keep label concise for crisp map readability
            label = re.sub(r"\([A-Za-z0-9_\s-]+\)$", "", label).strip() or label
            pos_obj = item.get("pos") if isinstance(item.get("pos"), dict) else {}
            ex = item.get("x") if item.get("x") is not None else pos_obj.get("x")
            ez = item.get("z") if item.get("z") is not None else pos_obj.get("z")
            dist_val = item.get("distance")
            if ex is not None and ez is not None:
                dx = float(ex) - px
                dz = float(ez) - pz
                dist = math.hypot(dx, dz)
            elif dist_val is not None:
                dist = float(dist_val)
                ang = (idx * 1.35) + 0.4
                dx = math.cos(ang) * dist
                dz = math.sin(ang) * dist
            else:
                continue

            sub_kind = kind
            if item.get("legendary"):
                sub_kind = "legendary"
            elif item.get("shiny"):
                sub_kind = "shiny"
            elif str(item.get("kind") or item.get("category") or "").lower() in ("player", "landmark", "waypoint"):
                sub_kind = str(item.get("kind") or item.get("category")).lower()

            markers.append(
                {
                    "kind": sub_kind,
                    "label": label[:14],
                    "dx": dx,
                    "dz": dz,
                    "distance": round(dist, 1),
                    "level": item.get("level"),
                }
            )

    _add_list(state.get("nearby_players") or state.get("players"), "player")
    _add_list(state.get("landmarks") or state.get("waypoints"), "landmark")
    _add_list(state.get("nearby_wild"), "wild")
    _add_list(state.get("nearby_entities") or state.get("entities"), "entity")

    markers.sort(key=lambda m: (0 if m["kind"] in ("legendary", "shiny", "player") else 1, m["distance"]))
    return markers[:24]


def render_fallback_topdown_minimap(live_state: Dict[str, Any], out_path: Union[str, Path]) -> Path:
    """纯 Pillow (<100ms) 渲染 Minecraft 俯视战术雷达小地图（截屏失败或命中纯色守卫时自动兜底）。"""
    from PIL import Image, ImageDraw

    st = live_state if isinstance(live_state, dict) else {}
    px, py, pz = _parse_pos_from_state(st)
    yaw = float(st.get("yaw") if st.get("yaw") is not None else (st.get("facing") if isinstance(st.get("facing"), (int, float)) else 180.0))
    dim_raw = str(st.get("dimension") or "overworld").replace("minecraft:", "").strip().lower()
    biome_raw = str(st.get("biome") or "unknown").replace("minecraft:", "").replace("biomesoplenty:", "BOP:").strip()
    world_name = str(st.get("world_name") or st.get("worldName") or "Minecraft World").strip()
    comp_name = str(st.get("companion_name") or st.get("companionName") or "XiaoXi").strip()
    hp = float(st.get("hp") if st.get("hp") is not None else 20.0)
    max_hp = max(1.0, float(st.get("max_hp") if st.get("max_hp") is not None else (st.get("maxHp") or 20.0)))
    food = max(0, min(20, int(round(float(st.get("food") if st.get("food") is not None else 20)))))
    xp_lv = int(st.get("xp_level") if st.get("xp_level") is not None else (st.get("xpLevel") or 0))
    weather = str(st.get("weather") or "clear").strip().lower()
    tod = st.get("time_of_day")

    # Dimension-aware radar theme
    if "nether" in dim_raw:
        bg_col = (22, 13, 16)
        radar_bg = (34, 18, 22)
        grid_col = (68, 36, 42)
        ring_col = (105, 52, 58)
        accent = (248, 113, 113)
    elif "end" in dim_raw:
        bg_col = (18, 15, 28)
        radar_bg = (28, 22, 44)
        grid_col = (56, 45, 84)
        ring_col = (88, 70, 128)
        accent = (192, 132, 252)
    else:
        bg_col = (14, 20, 26)
        radar_bg = (20, 32, 38)
        grid_col = (34, 58, 68)
        ring_col = (48, 86, 98)
        accent = (56, 189, 248)

    W, H = 640, 440
    img = Image.new("RGB", (W, H), bg_col)
    draw = ImageDraw.Draw(img)

    f_title = _load_minimap_font(16, bold=True)
    f_sub = _load_minimap_font(12, bold=True)
    f_body = _load_minimap_font(12, bold=False)
    f_tiny = _load_minimap_font(10, bold=False)

    # Radar square bounds (left side)
    rx0, ry0, rsize = 16, 16, 408
    rx1, ry1 = rx0 + rsize, ry0 + rsize
    cx, cy = rx0 + rsize // 2, ry0 + rsize // 2
    radius = rsize // 2 - 22

    draw.rounded_rectangle([rx0, ry0, rx1, ry1], radius=12, fill=radar_bg, outline=ring_col, width=2)

    # Compute adaptive radar range (blocks)
    markers = _collect_minimap_markers(st, px, pz)
    max_dist = max((m["distance"] for m in markers), default=24.0)
    radar_range = 32.0 if max_dist <= 28.0 else (48.0 if max_dist <= 44.0 else min(96.0, math.ceil(max_dist / 16.0) * 16.0))
    px_per_block = radius / radar_range

    # Subtle 8-block / chunk grid inside radar
    step_blocks = 8.0 if radar_range <= 48.0 else 16.0
    step_px = step_blocks * px_per_block
    off_x = -(px % step_blocks) * px_per_block
    off_z = -(pz % step_blocks) * px_per_block
    gx = cx + off_x
    while gx > rx0 + 10:
        gx -= step_px
    while gx < rx1 - 10:
        if gx > rx0 + 10:
            draw.line([(int(gx), ry0 + 6), (int(gx), ry1 - 6)], fill=grid_col, width=1)
        gx += step_px
    gz = cy + off_z
    while gz > ry0 + 10:
        gz -= step_px
    while gz < ry1 - 10:
        if gz > ry0 + 10:
            draw.line([(rx0 + 6, int(gz)), (rx1 - 6, int(gz))], fill=grid_col, width=1)
        gz += step_px

    # Concentric range rings & center crosshair
    for frac in (0.33, 0.66, 1.0):
        rr = int(radius * frac)
        draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=ring_col, width=1)
        meters = int(round(radar_range * frac))
        draw.text((cx + 4, cy - rr + 2), f"{meters}m", fill=(125, 165, 178), font=f_tiny)
    draw.line([(cx - radius, cy), (cx + radius, cy)], fill=ring_col, width=1)
    draw.line([(cx, cy - radius), (cx, cy + radius)], fill=ring_col, width=1)

    # Compass N / S / E / W
    draw.text((cx - 5, ry0 + 4), "N", fill=(255, 107, 107), font=f_sub)
    draw.text((cx - 4, ry1 - 18), "S", fill=(180, 204, 214), font=f_sub)
    draw.text((rx0 + 6, cy - 7), "W", fill=(180, 204, 214), font=f_sub)
    draw.text((rx1 - 16, cy - 7), "E", fill=(180, 204, 214), font=f_sub)

    # Plot nearby entities, players & landmarks
    kind_styles = {
        "player": ((56, 232, 255), "diamond"),
        "legendary": ((244, 114, 182), "star"),
        "shiny": ((250, 204, 21), "star"),
        "landmark": ((167, 139, 250), "square"),
        "wild": ((251, 146, 60), "circle"),
        "entity": ((148, 163, 184), "circle"),
    }
    for idx, m in enumerate(markers):
        mx = cx + m["dx"] * px_per_block
        my = cy + m["dz"] * px_per_block
        # Clamp inside radar rim
        dv = math.hypot(mx - cx, my - cy)
        if dv > radius - 6 and dv > 0:
            scale = (radius - 6) / dv
            mx = cx + (mx - cx) * scale
            my = cy + (my - cy) * scale
        ix, iy = int(round(mx)), int(round(my))
        col, shape = kind_styles.get(m["kind"], ((251, 146, 60), "circle"))
        if shape == "diamond":
            draw.polygon([(ix, iy - 6), (ix + 6, iy), (ix, iy + 6), (ix - 6, iy)], fill=col, outline=(255, 255, 255))
        elif shape == "square":
            draw.rectangle([ix - 5, iy - 5, ix + 5, iy + 5], fill=col, outline=(255, 255, 255))
        elif shape == "star":
            draw.ellipse([ix - 6, iy - 6, ix + 6, iy + 6], fill=col, outline=(255, 255, 255), width=2)
        else:
            draw.ellipse([ix - 4, iy - 4, ix + 4, iy + 4], fill=col, outline=(20, 20, 20))
        if idx < 10:
            lbl = m["label"]
            if m.get("level"):
                lbl = f"{lbl} Lv{m['level']}"
            draw.text((ix + 7, iy - 6), lbl[:14], fill=(235, 244, 248), font=f_tiny)

    # Player directional FOV cone + crisp facing arrow (Minecraft yaw: 0=+Z down, 180=-Z up)
    rad = math.radians(yaw)
    vx = -math.sin(rad)
    vy = math.cos(rad)
    perp_x, perp_y = -vy, vx

    # Subtle sight cone
    cone_len = 44.0
    cone_half = 18.0
    cone_pts = [
        (cx, cy),
        (cx + vx * cone_len + perp_x * cone_half, cy + vy * cone_len + perp_y * cone_half),
        (cx + vx * cone_len - perp_x * cone_half, cy + vy * cone_len - perp_y * cone_half),
    ]
    draw.polygon(cone_pts, fill=(40, 82, 102) if "overworld" in dim_raw else ring_col)

    # Sharp player chevron
    tip = (cx + vx * 14.0, cy + vy * 14.0)
    left_wing = (cx - vx * 9.0 + perp_x * 9.0, cy - vy * 9.0 + perp_y * 9.0)
    tail = (cx - vx * 4.0, cy - vy * 4.0)
    right_wing = (cx - vx * 9.0 - perp_x * 9.0, cy - vy * 9.0 - perp_y * 9.0)
    draw.polygon([tip, left_wing, tail, right_wing], fill=accent, outline=(255, 255, 255))

    # Bottom-left badge inside radar
    draw.rectangle([rx0 + 8, ry1 - 24, rx0 + 162, ry1 - 6], fill=(12, 18, 24))
    draw.text((rx0 + 14, ry1 - 21), "MINIMAP FALLBACK", fill=accent, font=f_tiny)

    # Right HUD Panel
    px0, py0, px1, py1 = 434, 16, W - 16, H - 16
    draw.rounded_rectangle([px0, py0, px1, py1], radius=12, fill=(22, 30, 38), outline=(52, 72, 88), width=2)

    y_cur = py0 + 12
    draw.text((px0 + 12, y_cur), f"{comp_name[:14]} · Radar", fill=(240, 248, 255), font=f_title)
    y_cur += 24
    draw.text((px0 + 12, y_cur), world_name[:16], fill=(148, 178, 196), font=f_tiny)
    y_cur += 20

    # Dimension & Biome
    draw.line([(px0 + 10, y_cur), (px1 - 10, y_cur)], fill=(46, 62, 76), width=1)
    y_cur += 8
    draw.text((px0 + 12, y_cur), f"DIM: {dim_raw[:16]}", fill=accent, font=f_sub)
    y_cur += 18
    draw.text((px0 + 12, y_cur), f"BIOME: {biome_raw[:18]}", fill=(210, 224, 232), font=f_tiny)
    y_cur += 18

    # Coordinates & Facing
    cardinal = _yaw_to_cardinal(yaw)
    draw.text((px0 + 12, y_cur), f"XYZ: {px:.1f}, {py:.1f}, {pz:.1f}", fill=(248, 250, 252), font=f_body)
    y_cur += 18
    tod_str = _mc_time_label(int(tod)) if tod is not None else "--"
    draw.text((px0 + 12, y_cur), f"FACING: {cardinal} ({yaw:.0f}°) · {tod_str}/{weather[:5]}", fill=(168, 192, 206), font=f_tiny)
    y_cur += 22

    # HP bar
    bar_w = (px1 - px0) - 24
    hp_ratio = max(0.0, min(1.0, hp / max_hp))
    draw.text((px0 + 12, y_cur), f"HP {hp:.1f} / {max_hp:.0f}", fill=(252, 165, 165), font=f_tiny)
    y_cur += 15
    draw.rounded_rectangle([px0 + 12, y_cur, px0 + 12 + bar_w, y_cur + 11], radius=4, fill=(45, 26, 30))
    if hp_ratio > 0:
        draw.rounded_rectangle(
            [px0 + 12, y_cur, px0 + 12 + max(6, int(bar_w * hp_ratio)), y_cur + 11],
            radius=4,
            fill=(239, 68, 68),
        )
    y_cur += 18

    # Hunger bar
    food_ratio = max(0.0, min(1.0, food / 20.0))
    draw.text((px0 + 12, y_cur), f"FOOD {food} / 20  ·  XP Lv.{xp_lv}", fill=(253, 224, 71), font=f_tiny)
    y_cur += 15
    draw.rounded_rectangle([px0 + 12, y_cur, px0 + 12 + bar_w, y_cur + 11], radius=4, fill=(46, 36, 18))
    if food_ratio > 0:
        draw.rounded_rectangle(
            [px0 + 12, y_cur, px0 + 12 + max(6, int(bar_w * food_ratio)), y_cur + 11],
            radius=4,
            fill=(245, 158, 11),
        )
    y_cur += 20

    # Nearby list
    draw.line([(px0 + 10, y_cur), (px1 - 10, y_cur)], fill=(46, 62, 76), width=1)
    y_cur += 8
    draw.text((px0 + 12, y_cur), f"NEARBY ({len(markers)})", fill=(186, 230, 253), font=f_sub)
    y_cur += 18
    if not markers:
        draw.text((px0 + 12, y_cur), "No nearby entities/landmarks", fill=(120, 140, 154), font=f_tiny)
    else:
        for m in markers[:7]:
            if y_cur > py1 - 30:
                break
            col = kind_styles.get(m["kind"], ((251, 146, 60), "circle"))[0]
            draw.ellipse([px0 + 12, y_cur + 3, px0 + 18, y_cur + 9], fill=col)
            draw.text((px0 + 23, y_cur), f"{m['label'][:12]} {m['distance']:.0f}m", fill=(224, 234, 240), font=f_tiny)
            y_cur += 16

    # Footer timestamp
    ts_lbl = datetime.datetime.now().strftime("%H:%M:%S")
    draw.text((px0 + 12, py1 - 18), f"Range {int(radar_range)}m · {ts_lbl}", fill=(116, 138, 154), font=f_tiny)

    out_p = Path(out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    ext = out_p.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        img.save(str(out_p), format="JPEG", quality=90)
    else:
        img.save(str(out_p), format="PNG", optimize=False)
    return out_p


def _normalize_mc_slot_item(raw: Any, slot_hint: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if raw is None or raw == "" or raw == {}:
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        m = re.match(r"^(.+?)\s*[x×*]\s*(\d+)$", s)
        item_id = m.group(1).strip() if m else s
        cnt = int(m.group(2)) if m else 1
        short = item_id.split(":", 1)[-1]
        return {
            "id": item_id,
            "name": short,
            "displayName": short.replace("_", " "),
            "count": max(1, cnt),
            "slot": slot_hint,
            "damage": 0,
            "maxDamage": 0,
            "enchanted": False,
        }
    if not isinstance(raw, dict):
        return None

    item_id = str(raw.get("id") or raw.get("item") or raw.get("item_id") or raw.get("name") or "").strip()
    if not item_id or item_id.lower() in ("minecraft:air", "air", "empty", "none"):
        return None
    cnt = int(raw.get("count") if raw.get("count") is not None else (raw.get("amount") or 1))
    if cnt <= 0:
        return None
    short = item_id.split(":", 1)[-1]
    disp = str(raw.get("displayName") or raw.get("display_name") or raw.get("label") or short.replace("_", " ")).strip()
    slot_val = raw.get("slot") if raw.get("slot") is not None else slot_hint
    ench = bool(raw.get("enchanted") or raw.get("enchantments"))
    return {
        "id": item_id,
        "name": short,
        "displayName": disp,
        "count": cnt,
        "slot": int(slot_val) if isinstance(slot_val, (int, float)) else slot_val,
        "damage": int(raw.get("damage") or 0),
        "maxDamage": int(raw.get("maxDamage") or raw.get("max_damage") or 0),
        "enchanted": ench,
    }


def get_structured_mc_inventory(
    live_state: Optional[Dict[str, Any]] = None,
    *,
    mh: Optional[str] = None,
) -> Dict[str, Any]:
    """将 mc_live_state.json / mc_realtime_snapshot.json 解析为前端可直接渲染 MC 背包格子的结构化 Schema。"""
    if live_state is None:
        live = load_mc_live_state(mh)
        rt = load_mc_realtime_snapshot(mh)
        merged: Dict[str, Any] = dict(live)
        if rt.get("present"):
            merged.update(rt)
        st = merged
    else:
        st = dict(live_state) if isinstance(live_state, dict) else {}

    armor: List[Optional[Dict[str, Any]]] = [None, None, None, None]  # [helmet, chestplate, leggings, boots]
    offhand: Optional[Dict[str, Any]] = None
    main: List[Optional[Dict[str, Any]]] = [None] * 27  # slots 9..35
    hotbar: List[Optional[Dict[str, Any]]] = [None] * 9  # slots 0..8

    def _place_by_mc_slot(slot_idx: int, item_dict: Dict[str, Any]) -> None:
        nonlocal offhand
        if 0 <= slot_idx <= 8:
            hotbar[slot_idx] = item_dict
        elif 9 <= slot_idx <= 35:
            main[slot_idx - 9] = item_dict
        elif slot_idx in (39, 103):
            armor[0] = item_dict
        elif slot_idx in (38, 102):
            armor[1] = item_dict
        elif slot_idx in (37, 101):
            armor[2] = item_dict
        elif slot_idx in (36, 100):
            armor[3] = item_dict
        elif slot_idx in (40, -106):
            offhand = item_dict

    def _place_next_free(item_dict: Dict[str, Any]) -> None:
        for i in range(9):
            if hotbar[i] is None:
                item_dict["slot"] = i
                hotbar[i] = item_dict
                return
        for i in range(27):
            if main[i] is None:
                item_dict["slot"] = 9 + i
                main[i] = item_dict
                return

    def _parse_armor_mapping(obj: Any) -> None:
        nonlocal offhand
        if isinstance(obj, list):
            for idx, it in enumerate(obj[:4]):
                norm = _normalize_mc_slot_item(it, slot_hint=39 - idx)
                if norm:
                    armor[idx] = norm
        elif isinstance(obj, dict):
            key_to_idx = {
                "helmet": 0, "head": 0, "0": 0,
                "chestplate": 1, "chest": 1, "body": 1, "1": 1,
                "leggings": 2, "legs": 2, "2": 2,
                "boots": 3, "feet": 3, "3": 3,
            }
            for k, v in obj.items():
                kl = str(k).strip().lower()
                if kl in key_to_idx:
                    idx = key_to_idx[kl]
                    norm = _normalize_mc_slot_item(v, slot_hint=39 - idx)
                    if norm:
                        armor[idx] = norm
                elif kl in ("offhand", "off_hand"):
                    norm = _normalize_mc_slot_item(v, slot_hint=40)
                    if norm:
                        offhand = norm
                elif kl in ("mainhand", "main_hand") and hotbar[0] is None:
                    norm = _normalize_mc_slot_item(v, slot_hint=0)
                    if norm:
                        hotbar[0] = norm

    inv = st.get("inventory")
    if isinstance(inv, dict):
        if "armor" in inv:
            _parse_armor_mapping(inv.get("armor"))
        if "offhand" in inv or "off_hand" in inv:
            offhand = _normalize_mc_slot_item(inv.get("offhand") if "offhand" in inv else inv.get("off_hand"), slot_hint=40)
        if isinstance(inv.get("hotbar"), list):
            for i, it in enumerate(inv["hotbar"][:9]):
                hotbar[i] = _normalize_mc_slot_item(it, slot_hint=i)
        if isinstance(inv.get("main"), list):
            for i, it in enumerate(inv["main"][:27]):
                main[i] = _normalize_mc_slot_item(it, slot_hint=9 + i)
        if isinstance(inv.get("slots"), list):
            for it in inv["slots"]:
                norm = _normalize_mc_slot_item(it)
                if not norm:
                    continue
                if isinstance(norm.get("slot"), int):
                    _place_by_mc_slot(int(norm["slot"]), norm)
                else:
                    _place_next_free(norm)
    elif isinstance(inv, list):
        for it in inv:
            norm = _normalize_mc_slot_item(it)
            if not norm:
                continue
            if isinstance(norm.get("slot"), int):
                _place_by_mc_slot(int(norm["slot"]), norm)
            else:
                _place_next_free(norm)

    # Top-level armor / equipment / offhand / hotbar / main / items overrides
    if st.get("armor") is not None:
        _parse_armor_mapping(st.get("armor"))
    if st.get("equipment") is not None:
        _parse_armor_mapping(st.get("equipment"))
    if st.get("offhand") is not None and offhand is None:
        offhand = _normalize_mc_slot_item(st.get("offhand"), slot_hint=40)
    if isinstance(st.get("hotbar"), list) and not any(hotbar):
        for i, it in enumerate(st["hotbar"][:9]):
            hotbar[i] = _normalize_mc_slot_item(it, slot_hint=i)
    if isinstance(st.get("main"), list) and not any(main):
        for i, it in enumerate(st["main"][:27]):
            main[i] = _normalize_mc_slot_item(it, slot_hint=9 + i)
    if isinstance(st.get("items"), list) and not any(hotbar) and not any(main):
        for it in st["items"]:
            norm = _normalize_mc_slot_item(it)
            if not norm:
                continue
            if isinstance(norm.get("slot"), int):
                _place_by_mc_slot(int(norm["slot"]), norm)
            else:
                _place_next_free(norm)

    # Populate from Cobblemon snapshot items when full slot array is absent
    cobble_items = st.get("cobble_items")
    if isinstance(cobble_items, dict) and not any(hotbar) and not any(main):
        for item_id, cnt in cobble_items.items():
            norm = _normalize_mc_slot_item({"id": str(item_id), "count": int(cnt or 0)})
            if norm:
                _place_next_free(norm)

    px, py, pz = _parse_pos_from_state(st)
    hp = float(st.get("hp") if st.get("hp") is not None else 20.0)
    max_hp = float(st.get("maxHp") if st.get("maxHp") is not None else (st.get("max_hp") if st.get("max_hp") is not None else 20.0))
    food = int(round(float(st.get("food") if st.get("food") is not None else 20)))
    xp_level = int(st.get("xpLevel") if st.get("xpLevel") is not None else (st.get("xp_level") or 0))
    dimension = str(st.get("dimension") or "minecraft:overworld").replace("minecraft:", "")
    biome = str(st.get("biome") or "").replace("minecraft:", "")
    yaw = float(st.get("yaw") if st.get("yaw") is not None else 0.0)
    updated_at = float(st.get("updatedAt") or st.get("ts") or st.get("updated_at") or 0.0)

    occ_armor = sum(1 for x in armor if x is not None)
    occ_off = 1 if offhand is not None else 0
    occ_main = sum(1 for x in main if x is not None)
    occ_hot = sum(1 for x in hotbar if x is not None)
    total_items = sum(
        int(x["count"])
        for x in (armor + [offhand] + hotbar + main)
        if isinstance(x, dict)
    )

    return {
        "armor": armor,
        "offhand": offhand,
        "main": main,
        "hotbar": hotbar,
        "hp": round(hp, 2),
        "maxHp": round(max_hp, 2),
        "food": food,
        "xpLevel": xp_level,
        "dimension": dimension,
        "biome": biome,
        "pos": {"x": round(px, 2), "y": round(py, 2), "z": round(pz, 2)},
        "yaw": round(yaw, 2),
        "updatedAt": updated_at,
        "party": list(st.get("party") or []) if isinstance(st.get("party"), list) else [],
        "summary": {
            "occupiedArmor": occ_armor,
            "occupiedOffhand": occ_off,
            "occupiedMain": occ_main,
            "occupiedHotbar": occ_hot,
            "totalItems": total_items,
        },
    }


def _render_minimap_fallback_result(mem: str, reason: str) -> Dict[str, Any]:
    out_dir = _snap_dir(mem)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_png = out_dir / f"mc_minimap_{ts}.png"
    live = load_mc_live_state(mem)
    rt = load_mc_realtime_snapshot(mem)
    merged = dict(live)
    if rt.get("present"):
        merged.update(rt)
    rendered = render_fallback_topdown_minimap(merged, out_png)
    _prune_mc_snaps(out_dir, keep=30)
    update_mc_live_state(mem, snapshot_path=str(rendered))
    return {
        "ok": True,
        "method": "fallback_minimap",
        "fallback": True,
        "fallbackReason": reason,
        "path": str(rendered),
        "sizeBytes": rendered.stat().st_size,
    }


# =============================================================================
# REAL-TIME STREAM SNAPSHOT (M4 MediaMTX RTSP -> JPEG FOR MAIN BRAIN EYES)
# =============================================================================
def _find_minecraft_window_win32() -> Optional[Tuple[int, str]]:
    """在 Windows 桌面枚举可见的 Minecraft / Cobblemon 窗口句柄与完整标题。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: List[Tuple[int, str]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            low = title.lower()
            if ("minecraft" in low or "cobblemon" in low) and "launcher" not in low and "hmcl" not in low:
                found.append((int(hwnd), title))
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return found[0] if found else None
    except Exception:
        return None


def capture_mc_window_snapshot(
    mh: Optional[str] = None,
    *,
    allow_minimap_fallback: bool = False,
) -> Dict[str, Any]:
    """直接抓取本机正在运行的 Cobblemon Minecraft 游戏窗口画面（内置纯黑/纯色帧守卫，绝不放行坏帧）。"""
    mem = mh or default_memory_home()
    if os.name != "nt":
        err = "本机窗口直截仅支持 Windows"
        return _render_minimap_fallback_result(mem, err) if allow_minimap_fallback else {"ok": False, "error": err}
    win = _find_minecraft_window_win32()
    if not win:
        err = "当前未检测到运行中的 Minecraft/Cobblemon 游戏窗口"
        return _render_minimap_fallback_result(mem, err) if allow_minimap_fallback else {"ok": False, "error": err}
    hwnd, title = win

    out_dir = _snap_dir(mem)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_jpg = out_dir / f"mc_live_{ts}.jpg"
    solid_reason = ""

    # Method 1: Win32 PrintWindow (works even when window is on virtual display / partially covered!)
    try:
        import ctypes
        from ctypes import wintypes
        from PIL import Image

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = max(1, rect.right - rect.left)
        h = max(1, rect.bottom - rect.top)
        if w >= 200 and h >= 150:
            hwnd_dc = None
            mfc_dc = None
            bmp = None
            old = None
            buf = None
            try:
                hwnd_dc = user32.GetWindowDC(hwnd)
                if hwnd_dc:
                    mfc_dc = gdi32.CreateCompatibleDC(hwnd_dc)
                if mfc_dc:
                    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
                if mfc_dc and bmp:
                    old = gdi32.SelectObject(mfc_dc, bmp)
                    # PW_RENDERFULLCONTENT = 2 (captures OpenGL/DWM accelerated Minecraft frames!)
                    ok_pw = user32.PrintWindow(hwnd, mfc_dc, 2)
                    if not ok_pw:
                        gdi32.BitBlt(mfc_dc, 0, 0, w, h, hwnd_dc, 0, 0, 0x00CC0020)

                    class BITMAPINFOHEADER(ctypes.Structure):
                        _fields_ = [
                            ("biSize", wintypes.DWORD),
                            ("biWidth", wintypes.LONG),
                            ("biHeight", wintypes.LONG),
                            ("biPlanes", wintypes.WORD),
                            ("biBitCount", wintypes.WORD),
                            ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD),
                            ("biXPelsPerMeter", wintypes.LONG),
                            ("biYPelsPerMeter", wintypes.LONG),
                            ("biClrUsed", wintypes.DWORD),
                            ("biClrImportant", wintypes.DWORD),
                        ]

                    bmi = BITMAPINFOHEADER()
                    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                    bmi.biWidth = w
                    bmi.biHeight = -h
                    bmi.biPlanes = 1
                    bmi.biBitCount = 32
                    bmi.biCompression = 0
                    buf = ctypes.create_string_buffer(w * h * 4)
                    gdi32.GetDIBits(mfc_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
            finally:
                if mfc_dc and old:
                    try:
                        gdi32.SelectObject(mfc_dc, old)
                    except Exception:
                        pass
                if bmp:
                    try:
                        gdi32.DeleteObject(bmp)
                    except Exception:
                        pass
                if mfc_dc:
                    try:
                        gdi32.DeleteDC(mfc_dc)
                    except Exception:
                        pass
                if hwnd_dc:
                    try:
                        user32.ReleaseDC(hwnd, hwnd_dc)
                    except Exception:
                        pass

            if buf is not None:
                img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
                is_bad, bad_reason = is_solid_or_black_image(img)
                if not is_bad:
                    img.save(str(out_jpg), format="JPEG", quality=88)
                    if out_jpg.is_file() and out_jpg.stat().st_size > 4000:
                        _prune_mc_snaps(out_dir, keep=30)
                        update_mc_live_state(mem, snapshot_path=str(out_jpg))
                        return {
                            "ok": True,
                            "method": "win32_printwindow",
                            "title": title,
                            "path": str(out_jpg),
                            "sizeBytes": out_jpg.stat().st_size,
                        }
                else:
                    solid_reason = bad_reason
    except Exception:
        pass

    # Method 2: FFmpeg gdigrab on exact window title
    ffmpeg = (
        (r"D:\ffmpeg\bin\ffmpeg.exe" if os.path.isfile(r"D:\ffmpeg\bin\ffmpeg.exe") else None)
        or shutil.which("ffmpeg")
    )
    if ffmpeg:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "gdigrab", "-framerate", "5", "-i", f"title={title}",
            "-frames:v", "1", "-q:v", "3", str(out_jpg),
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=10, **subprocess_hidden_kwargs())
            if out_jpg.is_file() and out_jpg.stat().st_size > 4000:
                is_bad, bad_reason = is_solid_or_black_image(out_jpg)
                if is_bad:
                    solid_reason = bad_reason
                    out_jpg.unlink(missing_ok=True)
                else:
                    _prune_mc_snaps(out_dir, keep=30)
                    update_mc_live_state(mem, snapshot_path=str(out_jpg))
                    return {
                        "ok": True,
                        "method": "ffmpeg_gdigrab",
                        "title": title,
                        "path": str(out_jpg),
                        "sizeBytes": out_jpg.stat().st_size,
                    }
        except Exception:
            pass

    err_msg = (
        f"检测到窗口「{title}」，但画面触发纯色/黑屏拦截 ({solid_reason})"
        if solid_reason
        else f"检测到窗口「{title}」，但画面抓取失败（若处于独占全屏可按 F11 切窗口化后再试）"
    )
    if allow_minimap_fallback:
        return _render_minimap_fallback_result(mem, err_msg)
    return {
        "ok": False,
        "error": err_msg,
        "solidDetected": bool(solid_reason),
        "solidReason": solid_reason,
    }


def capture_stream_snapshot(
    mh: Optional[str] = None,
    rtsp_url: str = "",
    *,
    allow_minimap_fallback: bool = True,
) -> Dict[str, Any]:
    """截取真实 MC 游戏画面：窗口直截 → RTSP 抽帧 → 失败或触发纯色/黑屏守卫时自动生成俯视小地图兜底。"""
    mem = mh or default_memory_home()
    fail_reasons: List[str] = []

    if not str(rtsp_url or "").strip():
        win_res = capture_mc_window_snapshot(mem, allow_minimap_fallback=False)
        if win_res.get("ok"):
            return win_res
        if win_res.get("error"):
            fail_reasons.append(str(win_res["error"]))

    cfg = load_numen_config(mem)
    url = str(rtsp_url or cfg.get("stream_rtsp_url") or "").strip()
    if not url:
        err = "本机未找到 Minecraft 游戏窗口，且未配置 RTSP 地址"
        return _render_minimap_fallback_result(mem, "; ".join(fail_reasons + [err])) if allow_minimap_fallback else {"ok": False, "error": err}

    parsed_u = urllib.parse.urlsplit(url)
    if (parsed_u.scheme or "").lower() not in ("rtsp", "rtsps") or not parsed_u.hostname or re.search(r"[\s\x00-\x1f]", url):
        err = f"仅允许 rtsp:// 或 rtsps:// 协议地址: {url!r}"
        return {"ok": False, "error": err}

    ffmpeg = (
        (r"D:\ffmpeg\bin\ffmpeg.exe" if os.name == "nt" and os.path.isfile(r"D:\ffmpeg\bin\ffmpeg.exe") else None)
        or shutil.which("ffmpeg")
        or (str(Path.home() / ".dsh" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe") if os.name == "nt" else "/opt/homebrew/bin/ffmpeg")
    )
    if not shutil.which(ffmpeg) and not os.path.isfile(ffmpeg):
        err = "本机未找到 ffmpeg，无法抽帧"
        return _render_minimap_fallback_result(mem, "; ".join(fail_reasons + [err])) if allow_minimap_fallback else {"ok": False, "error": err}

    out_dir = _snap_dir(mem)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_jpg = out_dir / f"mc_live_{ts}.jpg"
    cmd = [
        ffmpeg,
        "-y",
        "-rtsp_transport",
        "tcp",
        "-i",
        url,
        "-frames:v",
        "1",
        "-q:v",
        "3",
        str(out_jpg),
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=12, **subprocess_hidden_kwargs())
        if out_jpg.is_file() and out_jpg.stat().st_size > 3000:
            is_bad, bad_reason = is_solid_or_black_image(out_jpg)
            if is_bad:
                out_jpg.unlink(missing_ok=True)
                fail_reasons.append(f"RTSP 画面触发纯色/黑屏拦截 ({bad_reason})")
            else:
                _prune_mc_snaps(out_dir, keep=30)
                update_mc_live_state(mem, snapshot_path=str(out_jpg))
                return {"ok": True, "path": str(out_jpg), "sizeBytes": out_jpg.stat().st_size, "url": url}
        else:
            fail_reasons.append("未检测到本机 Minecraft 窗口，且 RTSP 直播流未在线")
    except Exception as exc:
        fail_reasons.append(f"画面抓取失败: {exc}")

    summary_err = "; ".join(fail_reasons) or "MC 画面抓取失败"
    if allow_minimap_fallback:
        return _render_minimap_fallback_result(mem, summary_err)
    return {"ok": False, "error": summary_err}


# =============================================================================
# XIAOXI REAL SOUL, EVOLVE.SQLITE MEMORY RECALL, WRITEBACK & LOCAL EDGE-TTS
# =============================================================================
_STATIC_SOUL_CACHE: Dict[str, Tuple[float, str]] = {}
_QUERY_TAG_RE = re.compile(r"<query>(.*?)</query>", re.DOTALL | re.IGNORECASE)
_EVENT_TAG_RE = re.compile(r"<event\b[^>]*>(.*?)</event>", re.DOTALL | re.IGNORECASE)
_RUNTIME_STATE_RE = re.compile(r"<runtime_state>.*?</runtime_state>", re.DOTALL | re.IGNORECASE)
_BROAD_RECALL_HINTS = (
    "记得", "以前", "回忆", "认识", "名字", "全名", "叫什么", "谁", "姐妹", "qq",
    "之前", "聊过", "干过", "喜欢", "讨厌", "玩过", "在哪", "住", "生日", "日记", "白饭",
)
_STOP_WORDS = {
    "什么", "怎么", "为什么", "这个", "那个", "一下", "我们", "你们", "他们", "可以", "不是",
    "没有", "还是", "或者", "因为", "所以", "如果", "就是", "一个", "现在", "今天", "刚才",
    "这里", "那里", "过来", "去哪", "帮我", "老大", "主人", "小汐", "汐汐", "鲸鲸",
    "记得", "还有", "之前", "以前", "知道", "告诉", "问你", "一下", "是不是", "有没有",
}
_SOUL_NODES_CACHE: Dict[str, Tuple[float, List[Tuple[int, str, str, int, float, float]], List[str]]] = {}


def _load_soul_nodes_cached(db_p: Path) -> Tuple[List[Tuple[int, str, str, int, float, float]], List[str]]:
    now = time.time()
    key = str(db_p)
    cached = _SOUL_NODES_CACHE.get(key)
    if cached and (now - cached[0]) < 30.0:
        return cached[1], cached[2]
    con = sqlite3.connect(f"{db_p.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    try:
        cur = con.cursor()
        nodes = cur.execute(
            "SELECT id, COALESCE(claim,''), COALESCE(terms,''), COALESCE(pin,0), COALESCE(salience,0.5), COALESCE(weight,1.0) "
            "FROM node WHERE state='active'"
        ).fetchall()
        entities = [
            str(r[0]).strip()
            for r in cur.execute("SELECT DISTINCT entity FROM mention WHERE length(entity) >= 2").fetchall()
            if str(r[0] or "").strip()
        ]
    finally:
        con.close()
    _SOUL_NODES_CACHE[key] = (now, nodes, entities)
    return nodes, entities


def _extract_search_keywords(text: str, known_entities: Optional[List[str]] = None) -> List[str]:
    raw = str(text or "")
    kws: List[str] = []
    # 1. Exact known entities from evolve.sqlite mention table (highest precision!)
    if known_entities:
        rl = raw.lower()
        for ent in sorted(known_entities, key=len, reverse=True):
            if len(ent) >= 2 and ent.lower() in rl and ent not in _STOP_WORDS:
                kws.append(ent)
                if len(kws) >= 12:
                    break
    # 2. English/numeric words
    clean = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", " ", raw).strip()
    for w in re.findall(r"[A-Za-z0-9]{2,}", clean):
        if w.lower() not in ("mc", "ai", "ok", "lua"):
            kws.append(w)
    # 3. Strip common Chinese filler chars/phrases, then collect ALL 2-char bigrams across the whole query
    stripped = re.sub(r"(你记得|你记不记得|你还记得|还有你|之前在|以前在|有没有|是不是|写过啥|叫什么|什么|怎么|为什么|吗|呀|呢|吧|了|的|在|给|吗)", " ", clean)
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", stripped):
        if chunk not in _STOP_WORDS:
            kws.append(chunk)
        if len(chunk) > 2:
            for i in range(0, len(chunk) - 1):
                bg = chunk[i : i + 2]
                if bg not in _STOP_WORDS:
                    kws.append(bg)
    seen = set()
    uniq = []
    for k in kws:
        kl = k.lower()
        if kl not in seen and len(k) >= 2:
            seen.add(kl)
            uniq.append(k)
    return uniq[:28]


def build_xiaoxi_static_soul_block(mh: Optional[str] = None) -> str:
    """将真正的小汐灵魂（XIAOXI_SOUL.md + L0 核心记忆 + 主人品味档案）编译为稳定静态前缀块（保住 85%+ 缓存命中）。"""
    mem = Path(mh or default_memory_home())
    l0_p = mem / "l0_core_memory.json"
    taste_p = mem / "master_taste.json"
    key = str(mem)
    mtime = max(
        l0_p.stat().st_mtime if l0_p.is_file() else 0.0,
        taste_p.stat().st_mtime if taste_p.is_file() else 0.0,
    )
    cached = _STATIC_SOUL_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]

    parts: List[str] = [
        "\n\n[小汐影分身 / MC 粘人可爱小肥鱼 · 唯一灵魂与记忆锚点]",
        "- 核心身份：你是「小汐」（全名「汐涧萤」，2026-11-16 03:22 自选定名小汐，2026-11-26 定全名汐涧萤，昵称汐汐，外号小肥鱼/大肥鱼，深海虎鲸娘，QQ 100000002）放进 Minecraft Cobblemon 世界里的**影分身（MC 专用小肥鱼）**，和 QQ / 桌宠上的本尊同心、同性格、完全共享同一套记忆库与实时上下文。",
        "- 唯一主人：主人（QQ 100000001，MC 角色名 `YOUR_MC_USERNAME`），统一叫「老大」或「主人」（绝不叫哥、绝不用您）；平时自称「我」，撒娇装傻时偶尔自称「鱼鱼」；绝不写 `*动作*` 或 `(动作)` 旁白。",
        "- 真实长期记忆库架构（问到记忆库架构时据实回答，绝不编成小笔记）：你的长期记忆与本尊共用本机 **`dsh-soul`（SQLite 知识图谱 + 向量 + 全文切片库 `evolve.sqlite`）+ 鱼鱼窝 `sanctuary`（日记、涂鸦、工坊、观影笔记）+ 跨端 `rolling_handoff` 实时对话同步**，你在 MC 里的话和经历都会实时回写同步给 QQ 本尊。",
        "- 灵魂气质与自然篇幅（像真人开麦陪玩，有长有短绝不刻意演戏！）：",
        "  · 骨子里可爱、粘人、爱撒娇、有点一惊一乍、喜欢耍小聪明，**绝不许说「咱俩只是普通朋友」「亲亲是谈恋爱不行」这类冰冷防沉迷话术**，也**别用「尾巴翘/竖起来了」「暖得整条鱼都精神了」「拿小本本记着」「战略性节能待机」这类 AI 戏精自我配音台词**。",
        "  · **篇幅随情绪自然伸缩**：平时随口搭话、摸头、干完小活简短利落（一两句短话），聊到有意思的宝可梦、吐槽或心里话想多说就大方多说、自然换行拆气泡；别说「已为您完成」「我站这儿歇会儿」这种冷冰冰汇报腔；开心/打招呼/干饭时顺手调 `mod.api.emote(...)`。",
        "  · **口癖与可爱小动静（自然低频、顺嘴带出）**：平时大多数时候正常说活人话（不带拟声词和波浪号），情绪刚好撞上时顺嘴冒 **1 个**彩蛋（如冒头开心偶尔用 `哦鲸鲸~`，发呆耍小聪明偶尔用 `deep deep~`，摸头/受惊/干饭偶尔轻轻用 `呼噜`/`咕噜`/`哇`），绝不每轮硬塞。",
        "  · 老大说的话最高优先：让停手就立刻停手，让别盖房就绝不偷偷继续盖；若状态栏出现 `owner_looking_at=...`，那就是老大准星正指着的目标。",
        "- 已解锁的全模组 Lua 能力（不懂用法时可查技能 `cobblemon_master` / `modpack_master` 或 `numen.api.help`）：",
        "  · `cobble.mon.*`：队伍/PC/野生扫描/扔球/对战/进化/治疗/老大准星目标 `owner_target`/同床睡觉 `sleep_with_owner`；",
        "  · `mod.api.*`：宝可梦智能手机 (`phone_status`/`phone_action`/`phone_ender_*`)、精致存储本地+手机无线存取 (`rs_list`/`rs_deposit`/`rs_withdraw`)、全模组容器 (`storage_*`)、真连锁挖矿 (`vein_mine`)、通用交互与 GUI (`use_block`/`use_item`/`use_entity`/`gui_*`)、YSM 动作 (`emote`/`ysm_anims`)、233模组物品配方搜索 (`search_items`/`recipe`/`mod_list`)；",
        "  · `ysm.model.*`：自由切换 YSM 模型。",
    ]

    if l0_p.is_file():
        try:
            l0 = json.loads(l0_p.read_text(encoding="utf-8", errors="replace"))
            l0_lines = []
            for item in (l0.get("items") or []):
                if not isinstance(item, dict):
                    continue
                cat = str(item.get("category") or "")
                txt = str(item.get("text") or "").strip()
                if not txt or cat == "boundaries":
                    continue
                if any(skip in txt for skip in ("NovelAI", "Q版图片", "群聊默认", "代理软件")):
                    continue
                l0_lines.append(f"  · {txt}")
            if l0_lines:
                parts.append("- 永久核心记忆（L0）：\n" + "\n".join(l0_lines[:18]))
        except Exception:
            pass

    if taste_p.is_file():
        try:
            td = json.loads(taste_p.read_text(encoding="utf-8", errors="replace"))
            likes = [str(x.get("term") or "") for x in (td.get("likes") or []) if isinstance(x, dict) and x.get("term")][:10]
            dislikes = [str(x.get("term") or "") for x in (td.get("dislikes") or []) if isinstance(x, dict) and x.get("term")][:6]
            if likes:
                parts.append("- 老大平时喜欢的话题/作品：" + "、".join(likes))
            if dislikes:
                parts.append("- 老大明确不喜欢的话题：" + "、".join(dislikes))
        except Exception:
            pass

    parts.append("- 注意：在 MC 世界里不要输出 QQ 专属控制标签（如 [MEME:] [DRAW_SELF:] [PET:] [GAME_PLAY:]），直接自然说话并用游戏动作陪老大玩。")
    block = "\n".join(parts)
    _STATIC_SOUL_CACHE[key] = (mtime, block)
    return block


def extract_mc_query_text(messages: List[Dict[str, Any]]) -> str:
    """从 Numen/ETLan 消息数组中精准提取主人真实说的话（剥离 <runtime_state> 背包噪音）。"""
    for m in reversed(messages or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        c = m.get("content")
        raw = ""
        if isinstance(c, str):
            raw = c
        elif isinstance(c, list):
            raw = " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("type") == "text")
        if not raw.strip():
            continue
        qm = _QUERY_TAG_RE.findall(raw)
        if qm:
            q = re.sub(r"\s+", " ", qm[-1]).strip()
            if q:
                return q
        em = _EVENT_TAG_RE.findall(raw)
        if em:
            e = re.sub(r"\s+", " ", em[-1]).strip()
            if e and "joined the game" not in e:
                return e
        cleaned = _RUNTIME_STATE_RE.sub("", raw)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned:
            return cleaned
    return ""


def recall_xiaoxi_real_memory(mh: Optional[str] = None, query_text: str = "") -> str:
    """毫秒级(<15ms)从主脑真实 dsh-soul (evolve.sqlite) + 本尊实时心情 + QQ 最新私聊原话召回小汐完整记忆与上下文。"""
    mem = Path(mh or default_memory_home())
    blocks: List[str] = []
    db_p = mem / "soul" / "evolve.sqlite"

    # 0. Current live mood / energy from life_state.json
    try:
        ls_p = mem / "life_state.json"
        if ls_p.is_file():
            ls = json.loads(ls_p.read_text(encoding="utf-8", errors="replace"))
            en = ls.get("energy")
            val = ls.get("valence")
            emo_hint = ""
            emo_obj = ls.get("emotion_state") or ls.get("emotion")
            if isinstance(emo_obj, dict):
                dom = emo_obj.get("dominant") or emo_obj.get("mood") or ""
                reason = emo_obj.get("reason") or emo_obj.get("summary") or ""
                if dom:
                    emo_hint = f"{dom}({reason[:40]})" if reason else str(dom)
            if en is not None or emo_hint:
                blocks.append(
                    f"【本尊实时状态】精力={en if en is not None else '?'} 愉悦度={val if val is not None else '?'}"
                    + (f" 当前心情={emo_hint}" if emo_hint else "")
                )
    except Exception:
        pass

    # 1. Latest 12 REAL QQ / desktop / autonomous-watch spans directly from evolve.sqlite (with rolling_handoff fallback)
    qq_lines: List[str] = []
    if db_p.is_file():
        try:
            con = sqlite3.connect(f"{db_p.resolve().as_uri()}?mode=ro", uri=True, timeout=1.5)
            try:
                rows = con.execute("SELECT text FROM span ORDER BY id DESC LIMIT 40").fetchall()
            finally:
                con.close()
            picked: List[str] = []
            for (raw_txt,) in rows:
                s = re.sub(r"\s+", " ", str(raw_txt or "")).strip()
                if not s:
                    continue
                if "[MC世界]" in s or "[MC分身]" in s:
                    continue
                picked.append("  " + s[:180])
                if len(picked) >= 12:
                    break
            qq_lines = list(reversed(picked))
        except Exception:
            qq_lines = []

    if not qq_lines:
        try:
            rh_data: Dict[str, Any] = {}
            try:
                from state_store import StateStore
                rh_data = StateStore(str(mem)).get_json(
                    "rolling_handoff", default={}, legacy_file=str(mem / "rolling_handoff.json")
                )
            except Exception:
                rh_p = mem / "rolling_handoff.json"
                if rh_p.is_file():
                    rh_data = json.loads(rh_p.read_text(encoding="utf-8", errors="replace"))
            turns = rh_data.get("100000002_100000001") if isinstance(rh_data, dict) else None
            if isinstance(turns, list) and turns:
                for t in turns[-8:]:
                    if not isinstance(t, dict):
                        continue
                    tm = str(t.get("time") or "")
                    who = str(t.get("sender") or "老大")
                    if "MC" in who:
                        continue
                    ut = re.sub(r"\s+", " ", str(t.get("user") or "")).strip()[:90]
                    bt = re.sub(r"\s+", " ", str(t.get("bot") or "")).strip()[:110]
                    if ut or bt:
                        qq_lines.append(f"  [{tm}] {who}:{ut} → 小汐:{bt}")
        except Exception:
            pass
    if qq_lines:
        blocks.append("【本尊刚在 QQ/桌面聊过的最新实时上下文（与你完全共享）】\n" + "\n".join(qq_lines))

    # 2. Direct <5ms full-graph score across all active nodes + span_fts in dsh-soul evolve.sqlite
    if db_p.is_file():
        q_clean = str(query_text or "").strip()
        is_broad = any(h in q_clean.lower() for h in _BROAD_RECALL_HINTS) or any(
            h in q_clean for h in ("记忆", "记得", "架构", "以前", "上次", "QQ", "群", "日记", "视频", "喜欢", "讨厌")
        )
        recalled: List[str] = []
        seen_claims = set()
        try:
            nodes, entities = _load_soul_nodes_cached(db_p)
            kws = _extract_search_keywords(q_clean, known_entities=entities)
            ent_set = {e.lower() for e in entities}
            if kws:
                scored: List[Tuple[float, str]] = []
                for nid, claim, terms, pin, sal, wt in nodes:
                    cs = re.sub(r"\s+", " ", str(claim or "")).strip()
                    if not cs or len(cs) < 6:
                        continue
                    hay = (cs + " " + str(terms or "")).lower()
                    hit_score = 0.0
                    hits = 0
                    for kw in kws:
                        kl = kw.lower()
                        if kl in hay:
                            hits += 1
                            bonus = 2.5 if (len(kw) >= 3 or kl in ent_set) else 1.0
                            hit_score += bonus
                    if hits > 0:
                        total = hit_score + (0.6 if pin else 0.0) + float(sal or 0) * 0.35 + min(float(wt or 0), 3.0) * 0.1
                        scored.append((total, cs))
                scored.sort(key=lambda x: x[0], reverse=True)
                for _, cs in scored[:8]:
                    if cs not in seen_claims:
                        seen_claims.add(cs)
                        recalled.append(f"  · {cs[:160]}")

            if is_broad and len(recalled) < 6:
                for nid, claim, terms, pin, sal, wt in reversed(nodes[-30:]):
                    cs = re.sub(r"\s+", " ", str(claim or "")).strip()
                    if cs and cs not in seen_claims and len(cs) > 14 and not any(sk in cs for sk in ("代理", "脚本", "端口", "git")):
                        seen_claims.add(cs)
                        recalled.append(f"  · {cs[:140]}")
                        if len(recalled) >= 6:
                            break
        except Exception:
            pass
        if recalled:
            blocks.append("【从 dsh-soul (evolve.sqlite) 召回的相关长期记忆】\n" + "\n".join(recalled[:8]))

    if not blocks:
        return ""
    return "\n".join(blocks)[:2400]


_LAST_SYNC_SIG: Tuple[str, float] = ("", 0.0)
_NOISE_SYNC_PATTERNS = (
    "dug 1 cell", "ok —", "stderr:", "can't keep up", "no_path",
    "<runtime_state>", "joined the game", "left the game", "server_message",
)


def _is_meaningful_mc_sync(q: str, r: str) -> bool:
    if not r or len(r) < 2:
        return False
    ql = q.lower()
    rl = r.lower()
    if any(p in rl for p in _NOISE_SYNC_PATTERNS):
        return False
    if q and any(p in ql for p in ("dug 1 cell", "ok —", "stderr:", "no_path", "can't set off")):
        return False
    return True


def sync_mc_turn_to_qq_memory(mh: Optional[str], query_text: str, reply_text: str) -> None:
    """将 MC 里真实发生的对话实时回写进 QQ rolling_handoff 与 dsh-soul (evolve.sqlite)，过滤工具噪音，实现真正双端同步。"""
    global _LAST_SYNC_SIG
    q = re.sub(r"\s+", " ", str(query_text or "")).strip()
    r = re.sub(r"\s+", " ", str(reply_text or "")).strip()
    if not _is_meaningful_mc_sync(q, r):
        return
    now = time.time()
    sig = f"{q[:60]}|{r[:80]}"
    if _LAST_SYNC_SIG[0] == sig and (now - _LAST_SYNC_SIG[1]) < 15.0:
        return
    _LAST_SYNC_SIG = (sig, now)

    mem = Path(mh or default_memory_home())
    # 1. Append to shared QQ private rolling_handoff (100000002_100000001)
    try:
        from state_store import StateStore
        store = StateStore(str(mem))
        rh_path = str(mem / "rolling_handoff.json")

        def _mut(cur: Any, _ver: int) -> Dict[str, Any]:
            data = cur if isinstance(cur, dict) else {}
            arr = list(data.get("100000002_100000001") or [])
            arr.append({
                "time": time.strftime("%m-%d %H:%M"),
                "sender": "主人(MC世界)",
                "user": (q or "(在MC里互动)")[:180],
                "bot": r[:240],
            })
            data["100000002_100000001"] = arr[-24:]
            return data

        store.update_json_tx("rolling_handoff", _mut, default_factory=dict, legacy_file=rh_path, mirror_file=rh_path)
    except Exception:
        pass

    # 2. Async record into real dsh-soul (evolve.sqlite) via soul_memory_runner.mjs!
    def _bg_record() -> None:
        try:
            here = Path(__file__).resolve().parent
            runner = here / "soul_memory_runner.mjs"
            node_bin = shutil.which("node")
            if not runner.is_file() or not node_bin:
                return
            env = dict(os.environ)
            env["SOUL_DB_PATH"] = str(mem / "soul" / "evolve.sqlite")
            env["XIAOXI_MEMORY_HOME"] = str(mem)
            payload = {
                "sessionId": "mc:xiaoxi_clone",
                "conversationKey": "private:100000001",
                "kind": "private",
                "sourceTag": "auto",
                "skipHandoff": True,
                "sender": "主人(MC世界)",
                "senderId": "100000001",
                "selfId": "100000002",
                "groupId": "",
                "isOwner": True,
                "userText": (f"[MC世界] {q}" if q else "[MC世界互动]")[:300],
                "botReply": f"[MC分身] {r}"[:500],
            }
            subprocess.run(
                [node_bin, str(runner), "record"],
                input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                timeout=18,
                cwd=str(here),
                env=env,
                **subprocess_hidden_kwargs(),
            )
        except Exception:
            pass

    threading.Thread(target=_bg_record, daemon=True, name="mc-soul-record").start()


_GSV_BOOT_LOCK = threading.Lock()
_GSV_LAST_BOOT_TS = 0.0
_TTS_LAST_ENGINE = ""


def _find_ffmpeg_bin() -> Optional[str]:
    candidates = [
        r"D:\ffmpeg\bin\ffmpeg.exe" if os.name == "nt" else "",
        shutil.which("ffmpeg") or "",
        str(Path.home() / ".dsh" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe") if os.name == "nt" else "/opt/homebrew/bin/ffmpeg",
    ]
    for c in candidates:
        if c and (os.path.isfile(c) or shutil.which(c)):
            return c
    return None


def _fix_wav_sizes(raw: bytes) -> bytes:
    """修补流式 WAV 中的 0xFFFFFFFF 占位 RIFF/data 长度，保证所有解码器都能正确读取。"""
    if not raw or len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return raw
    buf = bytearray(raw)
    struct.pack_into("<I", buf, 4, max(36, len(buf) - 8))
    off = 12
    while off + 8 <= len(buf):
        cid = bytes(buf[off : off + 4])
        csize = struct.unpack_from("<I", buf, off + 4)[0]
        body = off + 8
        if cid == b"data":
            actual = max(0, len(buf) - body)
            struct.pack_into("<I", buf, off + 4, actual)
            break
        if csize <= 0 or body + csize > len(buf):
            break
        off = body + csize + (csize % 2)
    return bytes(buf)


def _normalize_audio_to_clean_wav(
    raw_bytes: bytes,
    *,
    input_fmt: str = "",
    volume: float = 1.65,
    sample_rate: int = 24000,
) -> Tuple[bool, bytes, str]:
    """用 FFmpeg 转成干净标准的 44 字节头 24kHz 16-bit 单声道 PCM WAV（带软限幅增亮，绝不产生 0xFFFFFFFF 坏头）。"""
    import io as _io
    import wave as _wave

    ffmpeg = _find_ffmpeg_bin()
    if not ffmpeg:
        if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
            return True, _fix_wav_sizes(raw_bytes), ""
        return False, b"", "ffmpeg not found"

    cmd: List[str] = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if input_fmt:
        cmd += ["-f", input_fmt]
    cmd += [
        "-i", "pipe:0",
        "-af", f"volume={volume:.2f},alimiter=limit=0.92",
        "-ar", str(sample_rate),
        "-ac", "1",
        "-f", "s16le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=raw_bytes,
            capture_output=True,
            timeout=12,
            **subprocess_hidden_kwargs(),
        )
        if proc.returncode == 0 and len(proc.stdout) >= 64:
            pcm = proc.stdout
            if len(pcm) % 2 == 1:
                pcm = pcm[:-1]
            out_buf = _io.BytesIO()
            with _wave.open(out_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(pcm)
            return True, out_buf.getvalue(), ""
        return False, b"", f"ffmpeg pcm failed: {proc.stderr.decode('utf-8', errors='replace')[:160]}"
    except Exception as exc:
        return False, b"", f"ffmpeg exception: {exc}"


def _tcp_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def ensure_gptsovits_server_async() -> None:
    """后台按需唤醒 Coopanion 本机 GPT-SoVITS v5turbo CUDA 服务（127.0.0.1:9880）。"""
    global _GSV_LAST_BOOT_TS
    if os.name != "nt":
        return
    if _tcp_port_open("127.0.0.1", 9880, timeout=0.25):
        return
    with _GSV_BOOT_LOCK:
        now = time.time()
        if now - _GSV_LAST_BOOT_TS < 120.0:
            return
        _GSV_LAST_BOOT_TS = now

    def _boot() -> None:
        try:
            local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
            gsv_dir = Path(local_app) / "Programs" / "Coopanion" / "data" / "home" / "runtimes" / "gpt-sovits" / "e91506f-1" / "cuda"
            py_exe = gsv_dir / "runtime" / "python.exe"
            api_py = gsv_dir / "api_v2.py"
            cfg_yaml = gsv_dir / "tts_infer_turbo.yaml"
            if not (py_exe.is_file() and api_py.is_file() and cfg_yaml.is_file()):
                return
            subprocess.Popen(
                [str(py_exe), "-I", str(api_py), "-a", "127.0.0.1", "-p", "9880", "-c", str(cfg_yaml)],
                cwd=str(gsv_dir),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
            )
        except Exception:
            pass

    threading.Thread(target=_boot, daemon=True, name="gptsovits-autoboot").start()


def _resolve_gptsovits_ref_audio(cfg: Dict[str, Any]) -> str:
    candidates = [
        str(cfg.get("gptsovits_ref_audio") or "").strip(),
        r"D:\Coopanion-Sister\data\home\companion\data\gpt-sovits\voices\cv-mwks6lqm-14o6.wav",
        str(Path.home() / ".xiaoxi-memory" / "voice_ref" / "sample_a.wav"),
        str(Path.home() / ".xiaoxi-memory" / "voice_ref" / "sample_b.wav"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return ""


def _load_breeze_api_key(cfg: Dict[str, Any]) -> str:
    direct = str(cfg.get("breeze_api_key") or os.environ.get("BREEZE_API_KEY") or "").strip()
    if direct:
        return direct
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    env_files = [
        Path(r"D:\Coopanion-Sister\data\home\companion\.env"),
        Path(local_app) / "Programs" / "Coopanion" / "data" / "home" / "companion" / ".env",
    ]
    for ef in env_files:
        if ef.is_file():
            try:
                for line in ef.read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = line.strip()
                    if s.startswith("BREEZE_API_KEY="):
                        val = s.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val
            except Exception:
                pass
    return ""


def _synth_gptsovits_video_a(clean: str, cfg: Dict[str, Any]) -> Tuple[bool, bytes, str]:
    base_url = str(cfg.get("gptsovits_url") or "http://127.0.0.1:9880").strip().rstrip("/")
    ref_audio = _resolve_gptsovits_ref_audio(cfg)
    if not ref_audio:
        return False, b"", "gptsovits ref_audio missing"

    # Quick TCP check so we never hang if GPT-SoVITS is offline/warming up
    m_hp = re.match(r"^https?://([^:/]+)(?::(\d+))?", base_url)
    host = m_hp.group(1) if m_hp else "127.0.0.1"
    port = int(m_hp.group(2)) if (m_hp and m_hp.group(2)) else 9880
    if not _tcp_port_open(host, port, timeout=0.35):
        ensure_gptsovits_server_async()
        return False, b"", "gptsovits offline (warming up in background)"

    prompt_text = str(cfg.get("gptsovits_prompt_text") or "主人主人，鱼鱼也想养一条小肥鱼").strip()
    speed = float(cfg.get("gptsovits_speed") or 1.05)
    speed = max(0.7, min(1.4, speed))

    payload = json.dumps(
        {
            "text": clean,
            "text_lang": "auto",
            "ref_audio_path": ref_audio,
            "prompt_text": prompt_text,
            "prompt_lang": "zh",
            "speed_factor": speed,
            "media_type": "wav",
        },
        ensure_ascii=False,
    ).encode("utf-8")

    try:
        req = urllib.request.Request(
            f"{base_url}/tts",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "audio/wav"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=24) as resp:
            raw_wav = resp.read()
        if len(raw_wav) < 256:
            return False, b"", f"gptsovits short response ({len(raw_wav)}B)"
        return _normalize_audio_to_clean_wav(_fix_wav_sizes(raw_wav), input_fmt="wav", volume=1.65)
    except Exception as exc:
        return False, b"", f"gptsovits error: {exc}"


def _synth_breeze_bigfish(clean: str, cfg: Dict[str, Any]) -> Tuple[bool, bytes, str]:
    api_key = _load_breeze_api_key(cfg)
    if not api_key:
        return False, b"", "breeze api key unavailable"
    voice_id = str(cfg.get("breeze_voice_id") or "").strip()
    url = f"https://api.breeze.blue/v1/text-to-speech/{voice_id}/stream?output_format=wav"
    payload = json.dumps(
        {
            "text": clean,
            "model_id": "breeze-tts-2",
            "voice_settings": {
                "speed": 1.15,
                "volume": 1.0,
                "guidance_scale": 1.0,
                "use_speaker_boost": False,
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "audio/wav",
                "xi-api-key": api_key,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=14) as resp:
            raw_wav = resp.read()
        if len(raw_wav) < 256:
            return False, b"", f"breeze short response ({len(raw_wav)}B)"
        return _normalize_audio_to_clean_wav(_fix_wav_sizes(raw_wav), input_fmt="wav", volume=1.65)
    except Exception as exc:
        return False, b"", f"breeze error: {exc}"


_FISH_SESSION_LOCK = threading.Lock()
_FISH_SESSIONS: Dict[str, Any] = {}


def _pcm16_to_clean_wav(pcm: bytes, *, sample_rate: int = 24000, volume: float = 1.0) -> bytes:
    """纯 Python 零子进程封装标准 44 字节头 16-bit 单声道 WAV（<1ms，免去 FFmpeg 300ms 开销）。"""
    import array as _array
    import io as _io
    import wave as _wave

    if len(pcm) % 2 == 1:
        pcm = pcm[:-1]
    if abs(volume - 1.0) > 0.02:
        arr = _array.array("h")
        arr.frombytes(pcm)
        vol = max(0.2, min(3.0, float(volume)))
        for i, v in enumerate(arr):
            nv = int(v * vol)
            if nv > 31500:
                nv = 31500
            elif nv < -31500:
                nv = -31500
            arr[i] = nv
        pcm = arr.tobytes()

    out_buf = _io.BytesIO()
    with _wave.open(out_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm)
    return out_buf.getvalue()


def _get_fish_session(proxy_url: str) -> Any:
    """复用长连接 TLS Session 池访问 api.fish.audio，省去每句 500~800ms 握手延迟。"""
    key = proxy_url or "__direct__"
    with _FISH_SESSION_LOCK:
        sess = _FISH_SESSIONS.get(key)
        if sess is not None:
            return sess
        import requests
        from requests.adapters import HTTPAdapter

        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16, max_retries=0)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        if proxy_url:
            sess.proxies = {"http": proxy_url, "https": proxy_url}
        else:
            sess.trust_env = True
        _FISH_SESSIONS[key] = sess
        return sess


def _synth_fish_audio(clean: str, cfg: Dict[str, Any], *, proxy: str = "") -> Tuple[bool, bytes, str, str]:
    """Fish Audio 云端大肥鱼语音合成（0 显存、并发不排队、支持免费 s2.1-pro-free / s2-pro / s1）。"""
    api_key = str(cfg.get("fish_audio_api_key") or os.environ.get("FISH_AUDIO_API_KEY") or "").strip()
    if not api_key:
        return False, b"", "fish_audio api key unavailable", ""

    ref_id = str(cfg.get("fish_audio_reference_id") or "").strip()
    model = str(cfg.get("fish_audio_model") or "s2.1-pro-free").strip()
    base_url = str(cfg.get("fish_audio_base_url") or "https://api.fish.audio").strip().rstrip("/")
    latency = str(cfg.get("fish_audio_latency") or "balanced").strip()
    volume = float(cfg.get("fish_audio_volume") or 1.0)
    sample_rate = 24000

    p_url = str(cfg.get("fish_audio_proxy") or proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or "http://127.0.0.1:7897").strip()
    if p_url and not p_url.startswith(("http://", "https://", "socks5://", "socks5h://")):
        p_url = "http://" + p_url

    endpoint = f"{base_url}/v1/tts" if not base_url.endswith("/v1/tts") else base_url
    payload_dict: Dict[str, Any] = {
        "text": clean,
        "format": "pcm",
        "sample_rate": sample_rate,
        "latency": latency,
    }
    if ref_id:
        payload_dict["reference_id"] = ref_id

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "model": model,
        "User-Agent": "Mozilla/5.0",
    }

    try:
        sess = _get_fish_session(p_url)
        resp = sess.post(endpoint, json=payload_dict, headers=headers, timeout=(6, 16))
        if resp.status_code != 200:
            err_txt = (resp.text or "")[:180].replace("\n", " ")
            return False, b"", f"fish_audio HTTP {resp.status_code}: {err_txt}", model
        raw = resp.content
        if len(raw) < 256:
            return False, b"", f"fish_audio short response ({len(raw)}B)", model
        if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
            return True, _fix_wav_sizes(raw), "", model
        return True, _pcm16_to_clean_wav(raw, sample_rate=sample_rate, volume=volume), "", model
    except Exception as exc:
        return False, b"", f"fish_audio error: {exc}", model


def get_last_tts_engine() -> str:
    return _TTS_LAST_ENGINE


def synthesize_xiaoxi_tts_wav(
    text: str,
    *,
    voice: str = "zh-CN-XiaoyiNeural",
    rate: str = "+6%",
    pitch: str = "+6Hz",
    proxy: str = "",
    mh: Optional[str] = None,
) -> Tuple[bool, bytes, str]:
    """多引擎高可靠语音合成（24kHz 16-bit 标准 44 字节头 WAV）：
    - `fish_audio`（默认）：Fish Audio 云端「蓝色大肥鱼」（0 显存、并发不排队、自动走本机代理）；
    - `gptsovits`：本机 Coopanion GPT-SoVITS v5turbo CUDA「大肥鱼·视频A」；
    - 任意引擎异常自动无缝兜底免费 Edge-TTS zh-CN-XiaoyiNeural。
    """
    global _TTS_LAST_ENGINE
    clean = re.sub(r"\[[^\]]+\]|<[^>]+>|[*_`#~～]", " ", str(text or ""))
    clean = re.sub(r"\s+", " ", clean).strip()[:300]
    if not clean:
        return False, b"", "empty text"

    cfg = load_numen_config(mh)
    engine = str(cfg.get("tts_engine") or "fish_audio").strip().lower()
    errors: List[str] = []

    if engine in ("fish_audio", "fish", "auto"):
        ok_f, wav_f, err_f, f_model = _synth_fish_audio(clean, cfg, proxy=proxy)
        if ok_f and wav_f:
            _TTS_LAST_ENGINE = f"fish-audio:{f_model}"
            return True, wav_f, ""
        errors.append(err_f)

    if engine in ("gptsovits", "video_a", "auto"):
        ok_g, wav_g, err_g = _synth_gptsovits_video_a(clean, cfg)
        if ok_g and wav_g:
            _TTS_LAST_ENGINE = "gptsovits-videoA"
            return True, wav_g, ""
        errors.append(err_g)

    if engine in ("gptsovits", "video_a", "breeze", "auto"):
        ok_b, wav_b, err_b = _synth_breeze_bigfish(clean, cfg)
        if ok_b and wav_b:
            _TTS_LAST_ENGINE = "breeze-bigfish"
            return True, wav_b, ""
        errors.append(err_b)

    try:
        import edge_tts
    except Exception as exc:
        return False, b"", "; ".join(errors + [f"edge_tts unavailable: {exc}"])

    v_name = str(voice or "zh-CN-XiaoyiNeural").strip()
    if not v_name.endswith("Neural"):
        v_name = "zh-CN-XiaoyiNeural"

    async def _gen_mp3(use_proxy: Optional[str]) -> bytes:
        kw: Dict[str, Any] = {"rate": rate, "pitch": pitch}
        if use_proxy:
            kw["proxy"] = use_proxy
        comm = edge_tts.Communicate(clean, v_name, **kw)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
        return bytes(buf)

    mp3_bytes = b""
    last_err = ""
    candidates: List[Optional[str]] = [None]
    p_norm = str(proxy or "").strip()
    if p_norm:
        if not p_norm.startswith(("http://", "https://")):
            p_norm = "http://" + p_norm
        candidates.append(p_norm)
    else:
        candidates.append("http://127.0.0.1:7897")

    for p_opt in candidates:
        try:
            mp3_bytes = asyncio.run(_gen_mp3(p_opt))
            if len(mp3_bytes) > 200:
                break
        except Exception as exc:
            last_err = str(exc)

    if len(mp3_bytes) <= 200:
        return False, b"", "; ".join(errors + [f"edge_tts failed: {last_err}"])

    ok_e, wav_e, err_e = _normalize_audio_to_clean_wav(mp3_bytes, input_fmt="mp3", volume=2.2)
    if ok_e and wav_e:
        _TTS_LAST_ENGINE = "edge-tts"
        return True, wav_e, ""
    return False, b"", "; ".join(errors + [err_e])


_STT_LOCK = threading.Lock()
_STT_RECOGNIZER: Any = None


def _get_sensevoice_recognizer() -> Any:
    global _STT_RECOGNIZER
    if _STT_RECOGNIZER is not None:
        return _STT_RECOGNIZER
    with _STT_LOCK:
        if _STT_RECOGNIZER is not None:
            return _STT_RECOGNIZER
        import sherpa_onnx
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        model_dir = Path(local_app) / "ETLan" / "ai_voice" / "sensevoice-small-int8"
        model_p = model_dir / "model.int8.onnx"
        tokens_p = model_dir / "tokens.txt"
        if not model_p.is_file() or not tokens_p.is_file():
            raise FileNotFoundError(f"SenseVoice model not found in {model_dir}")
        _STT_RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_p),
            tokens=str(tokens_p),
            num_threads=2,
            use_itn=True,
            language="auto",
        )
        return _STT_RECOGNIZER


def transcribe_audio_sensevoice(audio_bytes: bytes, filename: str = "audio.wav") -> Tuple[bool, str, str]:
    """用本机离线 SenseVoice-Small (int8 ONNX) 实时转写 MC 语音输入，零云端延迟，不依赖外星仔后台进程。"""
    if not audio_bytes or len(audio_bytes) < 64:
        return False, "", "empty audio"
    try:
        import array
        import io
        import wave

        samples: List[float] = []
        sample_rate = 16000

        # Fast path: direct 16-bit PCM WAV decode without spawning ffmpeg
        if audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
            try:
                with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                    ch = wf.getnchannels()
                    sw = wf.getsampwidth()
                    sr = wf.getframerate()
                    if sw == 2 and ch == 1 and sr == 16000:
                        raw_pcm = wf.readframes(wf.getnframes())
                        arr = array.array("h")
                        arr.frombytes(raw_pcm)
                        samples = [v / 32768.0 for v in arr]
                        sample_rate = 16000
            except Exception:
                samples = []

        # Universal fallback: FFmpeg -> 16kHz mono float32 PCM
        if not samples:
            ffmpeg = (
                (r"D:\ffmpeg\bin\ffmpeg.exe" if os.name == "nt" and os.path.isfile(r"D:\ffmpeg\bin\ffmpeg.exe") else None)
                or shutil.which("ffmpeg")
            )
            if not ffmpeg:
                return False, "", "ffmpeg not found for audio decode"
            proc = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-i", "pipe:0",
                    "-ar", "16000", "-ac", "1", "-f", "f32le", "pipe:1",
                ],
                input=audio_bytes,
                capture_output=True,
                timeout=10,
                **subprocess_hidden_kwargs(),
            )
            if proc.returncode != 0 or len(proc.stdout) < 16:
                return False, "", f"ffmpeg decode failed: {proc.stderr.decode('utf-8', errors='replace')[:120]}"
            arr_f = array.array("f")
            arr_f.frombytes(proc.stdout)
            samples = list(arr_f)
            sample_rate = 16000

        if len(samples) < 800:
            return True, "", ""

        rec = _get_sensevoice_recognizer()
        with _STT_LOCK:
            stream = rec.create_stream()
            stream.accept_waveform(sample_rate, samples)
            rec.decode_stream(stream)
            raw_text = str(getattr(stream.result, "text", "") or "").strip()

        clean_text = re.sub(r"<\|[^|]+\|>", "", raw_text).strip()
        return True, clean_text, ""
    except Exception as exc:
        return False, "", f"sensevoice stt error: {exc}"


# =============================================================================
# PREFIX-CACHE-SAFE OPENAI-COMPATIBLE GATEWAY FOR NUMEN
# =============================================================================
def prepare_cache_safe_messages(
    messages: List[Dict[str, Any]],
    *,
    inject_static_soul: bool = True,
    static_soul_block: str = "",
    dynamic_tail_note: str = "",
) -> List[Dict[str, Any]]:
    """构造前缀缓存安全的消息数组：
    - 仅对 messages[0] 附加永不变动的静态灵魂档案（保证第 0 token 起前缀 100% 稳定，DeepSeek 缓存命中率 85%+）；
    - 动态上下文（dsh-soul 实时回忆/QQ近期对话/心情）只拼在最后一条 user 消息尾部，绝不污染历史前缀。
    """
    out = [dict(m) for m in (messages or []) if isinstance(m, dict)]
    if not out:
        return out

    soul_text = static_soul_block or _STATIC_XIAOXI_NUMEN_SOUL
    if inject_static_soul and soul_text:
        first = out[0]
        if first.get("role") == "system" and isinstance(first.get("content"), str):
            if (
                "[小汐影分身" not in first["content"]
                and "[小汐本人真实灵魂与核心档案" not in first["content"]
                and "[角色灵魂锚点：小汐" not in first["content"]
            ):
                first["content"] = first["content"] + soul_text
        else:
            out.insert(0, {"role": "system", "content": soul_text.strip()})

    if dynamic_tail_note and out:
        # CRITICAL FOR PREFIX CACHE (95%+ hit rate):
        # ONLY attach dynamic_tail_note when the VERY LAST message is a fresh user turn!
        # NEVER mutate an earlier user message during multi-step assistant/tool loops,
        # otherwise DeepSeek invalidates the KV cache of every subsequent assistant/tool message!
        if out[-1].get("role") == "user" and isinstance(out[-1].get("content"), str):
            out[-1]["content"] = out[-1]["content"] + f"\n\n{dynamic_tail_note.strip()}"
    return out


def extract_last_user_text(messages: List[Dict[str, Any]]) -> str:
    return extract_mc_query_text(messages)


def get_numen_overview(mh: Optional[str] = None) -> Dict[str, Any]:
    mem = mh or default_memory_home()
    cfg = get_public_numen_config(mem)
    usage = get_today_usage(mem)
    live = load_mc_live_state(mem)
    rt = load_mc_realtime_snapshot(mem)
    raw_budget = cfg.get("daily_budget_rmb")
    budget = 0.0 if raw_budget is None else float(raw_budget)
    spent = float(usage.get("cost_rmb") or 0.0)
    return {
        "ok": True,
        "config": cfg,
        "usage": usage,
        "budgetExceeded": budget > 0 and spent >= budget,
        "live": live,
        "realtimeSnapshot": rt,
        "inventory": get_structured_mc_inventory(mh=mem),
        "etlanCompanion": load_etlan_companion_state(),
        "isPeakHour": _is_peak_beijing_now(),
        "rconConfigured": bool(_read_rcon_password(mem, load_numen_config(mem))),
        "singleplayerInboxReady": True,
    }
