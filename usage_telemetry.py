#!/usr/bin/env python3
"""
小汐 Token 与调用耗时持久化统计引擎（SQLite WAL，独立库 usage_telemetry.sqlite）
--------------------------------------------------------------------------------
- 与 dsh-soul (evolve.sqlite) 物理分库，零写锁竞争；
- 精确记录每次 ACP / CLI / 门卫 / 观察舱调用的输入/缓存/输出/思考 Token 与毫秒级耗时；
- 支持按「今日 / 近24h / 近7天」聚合：KPI 总览、24h 小时趋势、按渠道/模型拆解、P50/P95 延迟与最近调用明细。
"""

from __future__ import annotations

import datetime
import logging
import math
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")
_WRITE_LOCK = threading.Lock()
_INIT_DONE: set[str] = set()
_WRITE_COUNTS: Dict[str, int] = {}
_LAST_PRUNE_TS: Dict[str, float] = {}
log = logging.getLogger("xiaoxi-usage-telemetry")

SOURCE_LABELS: Dict[str, str] = {
    "qq_private": "QQ 主人私聊",
    "qq_group": "QQ 群聊(沙箱)",
    "proactive": "主动找主人",
    "bili_watch": "B站自主看片",
    "github_read": "GitHub只读雷达",
    "activity": "深海独处活动",
    "morning": "早安苏醒仪式",
    "gate_subconscious": "小脑内心门卫",
    "gate_group": "群聊Flash守门员",
    "desk_pet": "桌宠/鱼鱼窝直聊",
    "web_lab": "观察舱网页试聊",
    "sleep_memory": "夜间记忆整理",
    "memory_distill": "记忆事实提炼",
    "doodle_easel": "鱼鱼窝画架涂鸦",
    "draw_image": "AI原创画图",
    "qzone_post": "QQ空间说说",
    "qzone_reply": "QQ空间评论回复",
    "other": "其他调用",
}

# 官方 Gemini API 单价表（USD / 1M tokens）：(uncached_input, cached_input, output_including_thought)
# 仅对 backend 以 gemini_api 开头的调用计入 API 费用；acp/agy_cli 历史订阅行按 0 计入预算。
_GEMINI_PRICING_RULES: List[tuple[str, float, float, float]] = [
    ("gemini-3.1-flash-lite-image", 0.25, 0.025, 15.00),
    ("gemini-3.1-flash-image", 0.50, 0.05, 30.00),
    ("gemini-3-pro-image", 2.00, 0.20, 60.00),
    ("gemini-2.5-flash-image", 0.30, 0.03, 30.00),
    ("gemini-4-hydrogen", 1.50, 0.15, 7.50),
    ("gemini-3.8-flash", 0.75, 0.075, 3.75),
    ("gemini-3.7-flash", 0.75, 0.075, 3.75),
    ("gemini-3.5-flash-lite", 0.30, 0.03, 2.50),
    ("gemini-3.1-flash-lite", 0.25, 0.025, 1.50),
    ("gemini-3.1-pro", 2.00, 0.20, 12.00),
    ("gemini-4-argon", 4.00, 0.40, 20.00),
    ("gemini-4-carbon", 4.00, 0.40, 20.00),
    ("gemini-4-neon", 3.00, 0.30, 15.00),
    ("gemini-2.5-pro", 1.25, 0.125, 10.00),
    ("gemini-2.5-flash-lite", 0.10, 0.01, 0.40),
    ("gemini-2.5-flash", 0.30, 0.03, 2.50),
]


def _is_deepseek_peak_utc() -> bool:
    """DeepSeek V4 高峰时段：周一至周五 01:00-04:00 UTC 与 06:00-10:00 UTC。"""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    if now_utc.weekday() >= 5:
        return False
    h = now_utc.hour
    return (1 <= h < 4) or (6 <= h < 10)


def get_model_pricing_usd_per_m(model: str) -> tuple[float, float, float]:
    """返回指定模型的 (非缓存输入单价, 缓存输入单价, 输出+思考单价)，单位 USD / 1M tokens。"""
    low = str(model or "").strip().lower()
    if low.startswith("models/"):
        low = low[7:]
    if "deepseek" in low:
        peak = _is_deepseek_peak_utc()
        if "pro" in low:
            return (1.32, 0.044, 3.96) if peak else (0.66, 0.022, 1.98)
        return (0.30, 0.006, 1.20) if peak else (0.15, 0.003, 0.60)
    # 2027-01-01 起 gemini-3.8/3.7-flash 恢复标准价 ($1.50 / $7.50)
    if ("gemini-3.8-flash" in low or "gemini-3.7-flash" in low) and datetime.date.today() >= datetime.date(2027, 1, 1):
        return (1.50, 0.15, 7.50)
    for prefix, pin, pcache, pout in _GEMINI_PRICING_RULES:
        if prefix in low:
            return (pin, pcache, pout)
    if "flash-lite" in low:
        return (0.30, 0.03, 2.50)
    if "flash" in low:
        return (0.75, 0.075, 3.75)
    if "pro" in low:
        return (2.00, 0.20, 12.00)
    return (1.50, 0.15, 7.50)


def estimate_call_cost_usd(
    model: str,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    thought_tokens: int = 0,
    *,
    backend: str = "gemini_api",
) -> float:
    """估算单次调用的官方 API 美元费用（免费层级 gemini_api:free* 与旧非 API 引擎返回 0.0）。"""
    b = str(backend or "").lower()
    is_paid_api = (b.startswith("gemini_api") and not b.startswith("gemini_api:free")) or b.startswith("deepseek_api")
    if not is_paid_api:
        return 0.0
    pin, pcache, pout = get_model_pricing_usd_per_m(model)
    in_t = max(0, int(input_tokens or 0))
    ca_t = max(0, int(cached_tokens or 0))
    out_billed = max(0, int(output_tokens or 0)) + max(0, int(thought_tokens or 0))
    cost = (in_t * pin + ca_t * pcache + out_billed * pout) / 1_000_000.0
    return round(cost, 6)


def get_api_spend_status(
    memory_home: str = DEFAULT_MEMORY_HOME,
    *,
    daily_limit_usd: float = 2.0,
    monthly_limit_usd: float = 35.0,
) -> Dict[str, Any]:
    """查询今日与当月的官方 Gemini API 累计消费与硬熔断状态（仅统计 backend LIKE 'gemini_api%'）。"""
    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    month_prefix = now.strftime("%Y-%m-")
    d_lim = float(daily_limit_usd or 0.0)
    m_lim = float(monthly_limit_usd or 0.0)

    res: Dict[str, Any] = {
        "ok": True,
        "today": today_str,
        "month": now.strftime("%Y-%m"),
        "todayUsd": 0.0,
        "monthUsd": 0.0,
        "dailyLimitUsd": d_lim,
        "monthlyLimitUsd": m_lim,
        "todayPct": 0.0,
        "monthPct": 0.0,
        "todayCalls": 0,
        "monthCalls": 0,
        "todayTokens": 0,
        "monthTokens": 0,
        "blocked": False,
        "blockReason": "",
    }
    p = _db_path(memory_home)
    if not p.is_file():
        return res

    rows = None
    has_cost_col = True
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        conn = None
        try:
            conn = _connect(memory_home, readonly=True)
            try:
                rows = conn.execute(
                    """
                    SELECT day, backend, model, input_tokens, cached_tokens, output_tokens, thought_tokens, total_tokens, cost_usd
                    FROM usage_events
                    WHERE day LIKE ? AND (
                        (backend LIKE 'gemini_api%' AND backend NOT LIKE 'gemini_api:free%')
                        OR backend LIKE 'deepseek_api%'
                    )
                    """,
                    (f"{month_prefix}%",),
                ).fetchall()
                has_cost_col = True
            except sqlite3.OperationalError as oe:
                if "no such column" in str(oe).lower() and "cost_usd" in str(oe).lower():
                    rows = conn.execute(
                        """
                        SELECT day, backend, model, input_tokens, cached_tokens, output_tokens, thought_tokens, total_tokens
                        FROM usage_events
                        WHERE day LIKE ? AND (
                            (backend LIKE 'gemini_api%' AND backend NOT LIKE 'gemini_api:free%')
                            OR backend LIKE 'deepseek_api%'
                        )
                        """,
                        (f"{month_prefix}%",),
                    ).fetchall()
                    has_cost_col = False
                else:
                    raise
            last_exc = None
            break
        except sqlite3.OperationalError as exc:
            err_l = str(exc).lower()
            if "no such table" in err_l:
                return res
            last_exc = exc
            if attempt < 2 and ("locked" in err_l or "busy" in err_l):
                time.sleep(0.08 * (attempt + 1))
                continue
            break
        except Exception as exc:
            last_exc = exc
            break
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    if last_exc is not None or rows is None:
        log.warning("API 预算查询失败 (%s): %s", p, last_exc)
        res["ok"] = False
        res["error"] = str(last_exc or "db query failed")[:160]
        if d_lim > 0 or m_lim > 0:
            res["blocked"] = True
            res["blockReason"] = f"API 预算库读取异常，保护性暂缓付费调用 ({str(last_exc)[:80]})"
        return res

    today_usd = 0.0
    month_usd = 0.0
    today_calls = 0
    month_calls = 0
    today_tok = 0
    month_tok = 0
    for row in rows:
        if has_cost_col:
            day, backend, model, in_t, ca_t, out_t, th_t, tot_t, saved_cost = row
        else:
            day, backend, model, in_t, ca_t, out_t, th_t, tot_t = row
            saved_cost = None
        if saved_cost is not None:
            c = float(saved_cost)
        else:
            c = estimate_call_cost_usd(model, in_t, ca_t, out_t, th_t, backend=backend)
        month_usd += c
        month_calls += 1
        month_tok += int(tot_t or 0)
        if day == today_str:
            today_usd += c
            today_calls += 1
            today_tok += int(tot_t or 0)

    today_usd = round(today_usd, 4)
    month_usd = round(month_usd, 4)
    res["todayUsd"] = today_usd
    res["monthUsd"] = month_usd
    res["todayCalls"] = today_calls
    res["monthCalls"] = month_calls
    res["todayTokens"] = today_tok
    res["monthTokens"] = month_tok
    res["todayPct"] = round((today_usd / d_lim) * 100.0, 1) if d_lim > 0 else 0.0
    res["monthPct"] = round((month_usd / m_lim) * 100.0, 1) if m_lim > 0 else 0.0

    if d_lim > 0 and today_usd >= d_lim:
        res["blocked"] = True
        res["blockReason"] = f"今日 API 消费已达硬上限 (${today_usd:.4f} / ${d_lim:.2f})"
    elif m_lim > 0 and month_usd >= m_lim:
        res["blocked"] = True
        res["blockReason"] = f"本月 API 消费已达硬上限 (${month_usd:.4f} / ${m_lim:.2f})"
    return res


def estimate_tokens(text: str) -> int:
    """当某些回退通道不返回精确 usage 时，按中英文字符密度给出保守估算。"""
    s = str(text or "")
    if not s:
        return 0
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    other = len(s) - cjk
    return max(1, int(round(cjk * 0.72 + other * 0.28)))


def _db_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    p = Path(memory_home or DEFAULT_MEMORY_HOME) / "usage_telemetry.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _ensure_schema_unlocked(conn: sqlite3.Connection, db_key: str, db_file: Path) -> None:
    if db_key in _INIT_DONE and db_file.is_file():
        return
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            day TEXT NOT NULL,
            hour TEXT NOT NULL,
            source TEXT NOT NULL,
            backend TEXT NOT NULL,
            model TEXT NOT NULL,
            ok INTEGER NOT NULL DEFAULT 1,
            is_silent INTEGER NOT NULL DEFAULT 0,
            sandbox_blocked INTEGER NOT NULL DEFAULT 0,
            latency_ms REAL NOT NULL DEFAULT 0,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            cached_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            thought_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            estimated INTEGER NOT NULL DEFAULT 0,
            note TEXT DEFAULT '',
            cost_usd REAL
        )
        """
    )
    cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(usage_events)").fetchall()}
    if "cost_usd" not in cols:
        conn.execute("ALTER TABLE usage_events ADD COLUMN cost_usd REAL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_events(ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_events(day)")
    conn.commit()
    _INIT_DONE.add(db_key)


def _connect(memory_home: str = DEFAULT_MEMORY_HOME, readonly: bool = False) -> sqlite3.Connection:
    p = _db_path(memory_home)
    if readonly and p.is_file():
        conn = sqlite3.connect(f"file:{str(p).replace(os.sep, '/')}?mode=ro", uri=True, timeout=4.0)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn
    conn = sqlite3.connect(str(p), timeout=8.0)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    db_key = os.path.normcase(str(p.resolve()))
    if db_key not in _INIT_DONE or not p.is_file():
        _ensure_schema_unlocked(conn, db_key, p)
    return conn


def record_usage(
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    source: str = "other",
    backend: str = "acp:privileged",
    model: str = "",
    ok: bool = True,
    is_silent: bool = False,
    sandbox_blocked: int = 0,
    latency_ms: float = 0.0,
    usage: Optional[Dict[str, Any]] = None,
    prompt_text: str = "",
    reply_text: str = "",
    note: str = "",
) -> None:
    """线程安全写入一条 Token 与耗时遥测记录（永不抛异常影响主流程）。"""
    try:
        now = time.time()
        dt = datetime.datetime.fromtimestamp(now)
        day = dt.strftime("%Y-%m-%d")
        hour = dt.strftime("%Y-%m-%d %H:00")

        u = usage if isinstance(usage, dict) else {}
        in_tok = int(u.get("inputTokens") or u.get("input_tokens") or u.get("prompt_tokens") or 0)
        cache_tok = int(u.get("cachedReadTokens") or u.get("cached_tokens") or u.get("cache_read_input_tokens") or 0)
        out_tok = int(u.get("outputTokens") or u.get("output_tokens") or u.get("completion_tokens") or 0)
        th_tok = int(u.get("thoughtTokens") or u.get("thought_tokens") or u.get("reasoning_tokens") or 0)
        tot_tok = int(u.get("totalTokens") or u.get("total_tokens") or 0)

        estimated = 0
        if tot_tok <= 0 and (in_tok + cache_tok + out_tok) <= 0:
            in_tok = estimate_tokens(prompt_text)
            out_tok = estimate_tokens(reply_text)
            tot_tok = in_tok + out_tok
            estimated = 1
        elif tot_tok <= 0:
            tot_tok = in_tok + cache_tok + out_tok

        eff_backend = str(backend or "unknown")[:32]
        eff_model = str(model or "unknown")[:64]
        cost_usd = estimate_call_cost_usd(
            eff_model,
            max(0, in_tok),
            max(0, cache_tok),
            max(0, out_tok),
            max(0, th_tok),
            backend=eff_backend,
        )

        with _WRITE_LOCK:
            db_key = os.path.normcase(str(_db_path(memory_home).resolve()))
            conn = _connect(memory_home, readonly=False)
            try:
                conn.execute(
                    """
                    INSERT INTO usage_events (
                        ts, day, hour, source, backend, model, ok, is_silent, sandbox_blocked,
                        latency_ms, input_tokens, cached_tokens, output_tokens, thought_tokens,
                        total_tokens, estimated, note, cost_usd
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now,
                        day,
                        hour,
                        str(source or "other")[:32],
                        eff_backend,
                        eff_model,
                        1 if ok else 0,
                        1 if is_silent else 0,
                        int(sandbox_blocked or 0),
                        round(max(0.0, float(latency_ms or 0.0)), 1),
                        max(0, in_tok),
                        max(0, cache_tok),
                        max(0, out_tok),
                        max(0, th_tok),
                        max(0, tot_tok),
                        estimated,
                        str(note or "")[:120],
                        cost_usd,
                    ),
                )
                w_cnt = _WRITE_COUNTS.get(db_key, 0) + 1
                _WRITE_COUNTS[db_key] = w_cnt
                last_prune = _LAST_PRUNE_TS.get(db_key, 0.0)
                if w_cnt % 50 == 1 or (now - last_prune) >= 600.0:
                    # 周期性清理超过 35 天的旧明细（保证完整自然月账单统计），保持库体极小
                    cutoff = now - 35 * 86400
                    conn.execute("DELETE FROM usage_events WHERE ts < ?", (cutoff,))
                    _LAST_PRUNE_TS[db_key] = now
                conn.commit()
            finally:
                conn.close()
    except Exception as exc:
        log.warning("usage_telemetry 写入失败 (%s/%s): %s", source, backend, exc)


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def get_usage_summary(
    memory_home: str = DEFAULT_MEMORY_HOME,
    *,
    window: str = "24h",
    recent_limit: int = 25,
    daily_limit_usd: float = 2.0,
    monthly_limit_usd: float = 35.0,
) -> Dict[str, Any]:
    """聚合指定窗口（today | 24h | 7d）的 Token、API 费用、缓存命中率、P50/P95 延迟与分项拆解。"""
    p = _db_path(memory_home)
    now = time.time()
    dt_now = datetime.datetime.fromtimestamp(now)
    today_str = dt_now.strftime("%Y-%m-%d")

    win = str(window or "24h").lower()
    if win == "today":
        start_dt = dt_now.replace(hour=0, minute=0, second=0, microsecond=0)
        since_ts = start_dt.timestamp()
        win_label = "今日"
    elif win == "7d":
        since_ts = now - 7 * 86400
        win_label = "近 7 天"
    else:
        win = "24h"
        since_ts = now - 24 * 3600
        win_label = "近 24 小时"

    api_budget = get_api_spend_status(
        memory_home,
        daily_limit_usd=daily_limit_usd,
        monthly_limit_usd=monthly_limit_usd,
    )

    empty_res = {
        "ok": True,
        "window": win,
        "windowLabel": win_label,
        "apiBudget": api_budget,
        "kpi": {
            "totalCalls": 0,
            "okCalls": 0,
            "errorCalls": 0,
            "okRate": 100.0,
            "totalTokens": 0,
            "inputTokens": 0,
            "cachedTokens": 0,
            "outputTokens": 0,
            "thoughtTokens": 0,
            "cacheHitRate": 0.0,
            "costUsd": 0.0,
            "avgLatencyMs": 0,
            "p50LatencyMs": 0,
            "p95LatencyMs": 0,
            "apiAvgMs": 0,
            "acpAvgMs": 0,
            "cliAvgMs": 0,
            "gateAvgMs": 0,
            "silentCount": 0,
            "silentRate": 0.0,
            "sandboxBlocked": 0,
            "estimatedCalls": 0,
        },
        "hourly": [],
        "bySource": [],
        "byModel": [],
        "recent": [],
    }
    if not p.is_file():
        return empty_res

    conn = _connect(memory_home, readonly=True)
    has_cost_col = True
    try:
        try:
            rows = conn.execute(
                """
                SELECT ts, day, hour, source, backend, model, ok, is_silent, sandbox_blocked,
                       latency_ms, input_tokens, cached_tokens, output_tokens, thought_tokens,
                       total_tokens, estimated, note, cost_usd
                FROM usage_events
                WHERE ts >= ?
                ORDER BY ts DESC
                """,
                (since_ts,),
            ).fetchall()
        except sqlite3.OperationalError as oe:
            if "no such column" in str(oe).lower() and "cost_usd" in str(oe).lower():
                has_cost_col = False
                rows = conn.execute(
                    """
                    SELECT ts, day, hour, source, backend, model, ok, is_silent, sandbox_blocked,
                           latency_ms, input_tokens, cached_tokens, output_tokens, thought_tokens,
                           total_tokens, estimated, note
                    FROM usage_events
                    WHERE ts >= ?
                    ORDER BY ts DESC
                    """,
                    (since_ts,),
                ).fetchall()
            else:
                raise
    except Exception as exc:
        log.warning("get_usage_summary 查询失败: %s", exc)
        return empty_res
    finally:
        conn.close()

    if not rows:
        return empty_res

    total_calls = len(rows)
    ok_calls = 0
    silent_cnt = 0
    sb_blocked = 0
    est_calls = 0
    sum_in = sum_cache = sum_out = sum_thought = sum_total = 0
    sum_cost_usd = 0.0

    all_lat: List[float] = []
    main_lat: List[float] = []
    api_lat: List[float] = []
    acp_lat: List[float] = []
    cli_lat: List[float] = []
    gate_lat: List[float] = []

    by_src: Dict[str, Dict[str, Any]] = {}
    by_mod: Dict[str, Dict[str, Any]] = {}
    by_bucket: Dict[str, Dict[str, Any]] = {}

    for r in rows:
        if has_cost_col:
            (
                ts, day, hour, source, backend, model, ok, is_silent, sb_blk,
                lat_ms, in_t, cache_t, out_t, th_t, tot_t, est, note, saved_cost
            ) = r
        else:
            (
                ts, day, hour, source, backend, model, ok, is_silent, sb_blk,
                lat_ms, in_t, cache_t, out_t, th_t, tot_t, est, note
            ) = r
            saved_cost = None
        ok_b = bool(ok)
        if ok_b:
            ok_calls += 1
        if is_silent:
            silent_cnt += 1
        sb_blocked += int(sb_blk or 0)
        if est:
            est_calls += 1

        sum_in += int(in_t or 0)
        sum_cache += int(cache_t or 0)
        sum_out += int(out_t or 0)
        sum_thought += int(th_t or 0)
        sum_total += int(tot_t or 0)
        row_cost = float(saved_cost) if saved_cost is not None else estimate_call_cost_usd(
            model, in_t, cache_t, out_t, th_t, backend=backend
        )
        sum_cost_usd += row_cost

        lat = float(lat_ms or 0.0)
        is_gate = source.startswith("gate_")
        if lat > 0:
            all_lat.append(lat)
            if is_gate:
                gate_lat.append(lat)
            else:
                main_lat.append(lat)
                if backend.startswith("gemini_api") or backend.startswith("deepseek_api"):
                    api_lat.append(lat)
                elif backend.startswith("acp"):
                    acp_lat.append(lat)
                elif "cli" in backend:
                    cli_lat.append(lat)

        # 按来源聚合
        s_acc = by_src.setdefault(
            source,
            {
                "source": source,
                "label": SOURCE_LABELS.get(source, source),
                "calls": 0,
                "errors": 0,
                "silent": 0,
                "tokens": 0,
                "cached": 0,
                "input": 0,
                "output": 0,
                "costUsd": 0.0,
                "lats": [],
            },
        )
        s_acc["calls"] += 1
        if not ok_b:
            s_acc["errors"] += 1
        if is_silent:
            s_acc["silent"] += 1
        s_acc["tokens"] += int(tot_t or 0)
        s_acc["cached"] += int(cache_t or 0)
        s_acc["input"] += int(in_t or 0)
        s_acc["output"] += int(out_t or 0)
        s_acc["costUsd"] += row_cost
        if lat > 0:
            s_acc["lats"].append(lat)

        # 按模型 + 后端聚合
        mk = f"{model}||{backend}"
        m_acc = by_mod.setdefault(
            mk,
            {
                "model": model,
                "backend": backend,
                "calls": 0,
                "errors": 0,
                "tokens": 0,
                "cached": 0,
                "input": 0,
                "output": 0,
                "thought": 0,
                "costUsd": 0.0,
                "lats": [],
            },
        )
        m_acc["calls"] += 1
        if not ok_b:
            m_acc["errors"] += 1
        m_acc["tokens"] += int(tot_t or 0)
        m_acc["cached"] += int(cache_t or 0)
        m_acc["input"] += int(in_t or 0)
        m_acc["output"] += int(out_t or 0)
        m_acc["thought"] += int(th_t or 0)
        m_acc["costUsd"] += row_cost
        if lat > 0:
            m_acc["lats"].append(lat)

        # 时间桶（7d 按天，否则按小时）
        b_key = day if win == "7d" else hour
        b_acc = by_bucket.setdefault(
            b_key,
            {"bucket": b_key, "calls": 0, "tokens": 0, "cached": 0, "fresh": 0, "costUsd": 0.0, "lat_sum": 0.0, "lat_cnt": 0},
        )
        b_acc["calls"] += 1
        b_acc["tokens"] += int(tot_t or 0)
        b_acc["cached"] += int(cache_t or 0)
        b_acc["fresh"] += max(0, int(tot_t or 0) - int(cache_t or 0))
        b_acc["costUsd"] += row_cost
        if lat > 0 and not is_gate:
            b_acc["lat_sum"] += lat
            b_acc["lat_cnt"] += 1

    # 构造完整连续的时间轴（近 24 小时 24 个槽，或 7 天 7 个槽）
    hourly_out: List[Dict[str, Any]] = []
    if win == "7d":
        for d_off in range(6, -1, -1):
            d_str = (dt_now - datetime.timedelta(days=d_off)).strftime("%Y-%m-%d")
            b = by_bucket.get(d_str) or {}
            cnt = int(b.get("lat_cnt") or 0)
            hourly_out.append(
                {
                    "label": d_str[5:],
                    "bucket": d_str,
                    "calls": int(b.get("calls") or 0),
                    "tokens": int(b.get("tokens") or 0),
                    "cached": int(b.get("cached") or 0),
                    "fresh": int(b.get("fresh") or 0),
                    "costUsd": round(float(b.get("costUsd") or 0.0), 4),
                    "avgMs": int(round(b["lat_sum"] / cnt)) if cnt > 0 else 0,
                }
            )
    else:
        n_hours = 24 if win == "24h" else (dt_now.hour + 1)
        base_hr = dt_now.replace(minute=0, second=0, microsecond=0)
        for h_off in range(n_hours - 1, -1, -1):
            h_dt = base_hr - datetime.timedelta(hours=h_off)
            h_str = h_dt.strftime("%Y-%m-%d %H:00")
            b = by_bucket.get(h_str) or {}
            cnt = int(b.get("lat_cnt") or 0)
            hourly_out.append(
                {
                    "label": h_dt.strftime("%H:00"),
                    "bucket": h_str,
                    "calls": int(b.get("calls") or 0),
                    "tokens": int(b.get("tokens") or 0),
                    "cached": int(b.get("cached") or 0),
                    "fresh": int(b.get("fresh") or 0),
                    "costUsd": round(float(b.get("costUsd") or 0.0), 4),
                    "avgMs": int(round(b["lat_sum"] / cnt)) if cnt > 0 else 0,
                }
            )

    def _finalize_group(d: Dict[str, Any]) -> Dict[str, Any]:
        ls = sorted(d.pop("lats"))
        denom = d["input"] + d["cached"]
        d["avgMs"] = int(round(sum(ls) / len(ls))) if ls else 0
        d["p95Ms"] = int(round(_percentile(ls, 0.95))) if ls else 0
        d["cacheHitRate"] = round((d["cached"] / denom) * 100.0, 1) if denom > 0 else 0.0
        d["costUsd"] = round(float(d.get("costUsd") or 0.0), 4)
        return d

    by_source_list = sorted((_finalize_group(v) for v in by_src.values()), key=lambda x: x["tokens"], reverse=True)
    by_model_list = sorted((_finalize_group(v) for v in by_mod.values()), key=lambda x: x["tokens"], reverse=True)

    main_sorted = sorted(main_lat) if main_lat else sorted(all_lat)
    cache_denom = sum_in + sum_cache

    recent_list = []
    for r in rows[: max(5, min(60, recent_limit))]:
        if has_cost_col:
            (
                ts, day, hour, source, backend, model, ok, is_silent, sb_blk,
                lat_ms, in_t, cache_t, out_t, th_t, tot_t, est, note, saved_cost
            ) = r
        else:
            (
                ts, day, hour, source, backend, model, ok, is_silent, sb_blk,
                lat_ms, in_t, cache_t, out_t, th_t, tot_t, est, note
            ) = r
            saved_cost = None
        rc = float(saved_cost) if saved_cost is not None else estimate_call_cost_usd(
            model, in_t, cache_t, out_t, th_t, backend=backend
        )
        recent_list.append(
            {
                "time": datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S"),
                "source": source,
                "sourceLabel": SOURCE_LABELS.get(source, source),
                "backend": backend,
                "model": model,
                "ok": bool(ok),
                "isSilent": bool(is_silent),
                "sandboxBlocked": int(sb_blk or 0),
                "latencyMs": int(round(float(lat_ms or 0))),
                "inputTokens": int(in_t or 0),
                "cachedTokens": int(cache_t or 0),
                "outputTokens": int(out_t or 0),
                "thoughtTokens": int(th_t or 0),
                "totalTokens": int(tot_t or 0),
                "costUsd": round(rc, 5),
                "estimated": bool(est),
                "note": note or "",
            }
        )

    return {
        "ok": True,
        "window": win,
        "windowLabel": win_label,
        "apiBudget": api_budget,
        "kpi": {
            "totalCalls": total_calls,
            "okCalls": ok_calls,
            "errorCalls": total_calls - ok_calls,
            "okRate": round((ok_calls / total_calls) * 100.0, 1) if total_calls else 100.0,
            "totalTokens": sum_total,
            "inputTokens": sum_in,
            "cachedTokens": sum_cache,
            "outputTokens": sum_out,
            "thoughtTokens": sum_thought,
            "cacheHitRate": round((sum_cache / cache_denom) * 100.0, 1) if cache_denom > 0 else 0.0,
            "costUsd": round(sum_cost_usd, 4),
            "avgLatencyMs": int(round(sum(main_sorted) / len(main_sorted))) if main_sorted else 0,
            "p50LatencyMs": int(round(_percentile(main_sorted, 0.50))) if main_sorted else 0,
            "p95LatencyMs": int(round(_percentile(main_sorted, 0.95))) if main_sorted else 0,
            "apiAvgMs": int(round(sum(api_lat) / len(api_lat))) if api_lat else 0,
            "acpAvgMs": int(round(sum(acp_lat) / len(acp_lat))) if acp_lat else 0,
            "cliAvgMs": int(round(sum(cli_lat) / len(cli_lat))) if cli_lat else 0,
            "gateAvgMs": int(round(sum(gate_lat) / len(gate_lat))) if gate_lat else 0,
            "silentCount": silent_cnt,
            "silentRate": round((silent_cnt / total_calls) * 100.0, 1) if total_calls else 0.0,
            "sandboxBlocked": sb_blocked,
            "estimatedCalls": est_calls,
        },
        "hourly": hourly_out,
        "bySource": by_source_list,
        "byModel": by_model_list,
        "recent": recent_list,
    }
