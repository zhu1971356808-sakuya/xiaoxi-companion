#!/usr/bin/env python3
"""小汐纯官方 Gemini API（付费+免费双 Key 分流）连通性与预算自检脚本（零 agy 调用）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gemini_api_client import (
    call_gemini_oneshot_sync,
    get_api_key,
    get_deepseek_api_key,
    get_free_api_key,
    get_windows_proxy_url,
    load_local_config,
    mask_api_key,
    resolve_memory_home,
    use_deepseek_for_chat,
)
from usage_telemetry import get_api_spend_status


def main() -> int:
    cfg = load_local_config()
    paid_key = get_api_key(cfg)
    free_key = get_free_api_key(cfg)
    ds_key = get_deepseek_api_key(cfg)
    proxy = get_windows_proxy_url()
    mh = resolve_memory_home(cfg)
    b_st = get_api_spend_status(
        mh,
        daily_limit_usd=float(cfg.get("api_daily_budget_usd", 2.0) or 0.0),
        monthly_limit_usd=float(cfg.get("api_monthly_budget_usd", 35.0) or 0.0),
    )
    print(f"Backend      : {cfg.get('backend')} | chat_provider={cfg.get('chat_provider', 'gemini')} (DS active={use_deepseek_for_chat(cfg)})")
    print(f"DS Model     : {cfg.get('deepseek_model', 'deepseek-flash')} (thinking={cfg.get('deepseek_thinking_enabled', True)})")
    print(f"Gemini Model : {cfg.get('model')} (thinking={cfg.get('thinking_level', 'medium')})")
    print(f"Free Gate    : {cfg.get('free_gate_model', 'gemini-3.5-flash-lite')} | Free Heavy: {cfg.get('free_heavy_model', 'gemini-3.8-flash')}")
    print(f"Proxy        : {proxy or '(直连)'}")
    print(f"DeepSeek Key : {mask_api_key(ds_key) or '(未配置)'}")
    print(f"Paid Gemini  : {mask_api_key(paid_key) or '(未配置)'}")
    print(f"Free Gemini  : {mask_api_key(free_key) or '(未配置)'}")
    print(
        f"Budget       : 今日 ${b_st['todayUsd']:.4f}/${b_st['dailyLimitUsd']:.2f} | "
        f"本月 ${b_st['monthUsd']:.4f}/${b_st['monthlyLimitUsd']:.2f} | blocked={b_st['blocked']}"
    )

    ok_gate = True
    ok_main = True

    if free_key or paid_key:
        print("\n1) 测试小脑门控路由（优先走免费 Key，费用应为 $0.00）...")
        r_gate = call_gemini_oneshot_sync(
            "只回复 YES",
            cfg,
            source="gate_group",
            note="self_test_gate",
            timeout_sec=25.0,
            max_output_tokens=32,
            record_telemetry=False,
        )
        ok_gate = bool(r_gate.get("ok"))
        print(
            "   Gate结果 :",
            json.dumps(
                {k: r_gate.get(k) for k in ("ok", "backend", "model", "text", "latency_ms", "cost_usd", "error")},
                ensure_ascii=False,
            ),
        )
    else:
        ok_gate = False
        print("\n❌ 付费 Key 和免费 Key 均未配置！")

    if ds_key or paid_key:
        label = f"DeepSeek ({cfg.get('deepseek_model', 'deepseek-flash')})" if use_deepseek_for_chat(cfg) else f"Gemini ({cfg.get('model')})"
        print(f"\n2) 测试主对话通道 [{label}]...")
        r_main = call_gemini_oneshot_sync(
            "用小汐的口吻跟老大打个简短招呼，不超过20字，证明你现在在线啦。",
            cfg,
            include_thoughts=True,
            source="web_lab",
            note="self_test_main",
            timeout_sec=45.0,
            max_output_tokens=2048,
            record_telemetry=False,
        )
        ok_main = bool(r_main.get("ok"))
        print(
            "   Main结果 :",
            json.dumps(
                {
                    "ok": r_main.get("ok"),
                    "backend": r_main.get("backend"),
                    "model": r_main.get("model"),
                    "text": r_main.get("text"),
                    "has_thinking": bool(r_main.get("thinking")),
                    "latency_ms": r_main.get("latency_ms"),
                    "usage": r_main.get("usage"),
                    "cost_usd": r_main.get("cost_usd"),
                    "error": r_main.get("error"),
                },
                ensure_ascii=False,
            ),
        )
    else:
        print("\n2) 主对话付费 Key (`gemini_api_key`) 尚未填入，跳过付费主模型测试。")

    return 0 if (ok_gate and ok_main) else 2


if __name__ == "__main__":
    raise SystemExit(main())
