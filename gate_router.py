"""小汐小脑轻量推理路由器（支持直连 OpenAI 兼容 HTTP / 本机 Ollama / 自动回退 agy CLI）。

设计目标：
1. 优先尝试极速无启动开销的轻模型通道（延迟 0.3~1.5s，不消耗 Antigravity 云端额度）：
   - 通道 A：OpenAI 兼容直连 HTTP API（config.json 的 `gate_api_url` / `gate_api_key` / `gate_api_model`，或环境变量 `XIAOXI_GATE_API_URL` / `XIAOXI_GATE_API_KEY`）；
   - 通道 B：本机 Ollama（config.json 的 `gate_ollama_model`，默认 `http://127.0.0.1:11434/api/chat`，内置快速熔断：离线时 0ms 跳过绝不卡顿）。
2. 若上述均未配置或不可用，无缝自动回退到 `agy -p --model <gate_model>`，并通过全局并发信号量（最多 2 路并发）+ 抖动退避避免同时冷启导致 `empty conversation id`。
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from typing import Any, Dict, Optional, Tuple

_OLLAMA_DEAD_UNTIL: float = 0.0
_HTTP_API_DEAD_UNTIL: float = 0.0
_AGY_GATE_SEMS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()
_ACP_GATE_RUNNER: Any = None
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEFAULT_OPENER = urllib.request.build_opener()


def register_acp_gate_runner(runner_fn: Any) -> None:
    """注册桥接层的常驻 ACP 极速门卫协程（(prompt, model, env, timeout_sec) -> dict）。"""
    global _ACP_GATE_RUNNER
    _ACP_GATE_RUNNER = runner_fn


def _get_agy_sem() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _AGY_GATE_SEMS.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(2)
        _AGY_GATE_SEMS[loop] = sem
    return sem


def _post_json_sync(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout_sec: float) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    opener = _DIRECT_OPENER if host in ("127.0.0.1", "localhost", "::1") else _DEFAULT_OPENER
    with opener.open(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw) if raw.strip() else {}


async def _try_http_api(
    cfg: Dict[str, Any],
    prompt: str,
    timeout_sec: float,
    expect_json: bool = False,
) -> Tuple[Optional[str], str]:
    global _HTTP_API_DEAD_UNTIL
    now = time.time()
    url = str(cfg.get("gate_api_url") or os.environ.get("XIAOXI_GATE_API_URL") or "").strip()
    model = str(cfg.get("gate_api_model") or os.environ.get("XIAOXI_GATE_API_MODEL") or "").strip()
    key = str(cfg.get("gate_api_key") or os.environ.get("XIAOXI_GATE_API_KEY") or "").strip()
    if not url or not model or now < _HTTP_API_DEAD_UNTIL:
        return None, ""

    endpoint = url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    headers = {"User-Agent": "XiaoXi-GateRouter/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.35 if expect_json else 0.1,
        "max_tokens": 512 if expect_json else 48,
        "stream": False,
    }
    if expect_json and bool(cfg.get("gate_api_json_mode", False)):
        body["response_format"] = {"type": "json_object"}
    try:
        obj = await asyncio.to_thread(_post_json_sync, endpoint, body, headers, min(timeout_sec, 18.0))
        choices = obj.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            txt = str(msg.get("content") or "").strip()
            if txt:
                return txt, ""
        return None, "http_api empty choices"
    except Exception as exc:
        _HTTP_API_DEAD_UNTIL = now + 90.0
        return None, f"http_api: {str(exc)[:100]}"


async def _try_ollama(
    cfg: Dict[str, Any],
    prompt: str,
    timeout_sec: float,
    expect_json: bool = False,
) -> Tuple[Optional[str], str]:
    global _OLLAMA_DEAD_UNTIL
    now = time.time()
    model = str(cfg.get("gate_ollama_model") or os.environ.get("XIAOXI_GATE_OLLAMA_MODEL") or "").strip()
    if not model or now < _OLLAMA_DEAD_UNTIL:
        return None, ""
    base = str(cfg.get("gate_ollama_url") or "http://127.0.0.1:11434").rstrip("/")
    endpoint = f"{base}/api/chat"
    body: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.3 if expect_json else 0.1, "num_predict": 420 if expect_json else 32},
    }
    if expect_json:
        body["format"] = "json"
    try:
        obj = await asyncio.to_thread(_post_json_sync, endpoint, body, {}, min(timeout_sec, 15.0))
        msg = obj.get("message") or {}
        txt = str(msg.get("content") or "").strip()
        if txt:
            return txt, ""
        return None, "ollama empty response"
    except Exception as exc:
        _OLLAMA_DEAD_UNTIL = now + 180.0
        return None, f"ollama: {str(exc)[:100]}"


async def _run_agy_cli_fallback(
    agy_bin: str,
    model: str,
    prompt: str,
    cwd: str,
    timeout_sec: float,
    proc_env: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    if not agy_bin:
        agy_bin = os.path.join(os.path.expanduser("~"), "AppData", "Local", "agy", "bin", "agy.EXE")
    cmd = [agy_bin, "-p", prompt, "--output-format", "json", "--disable-slash-commands", "--model", model]
    kwargs: Dict[str, Any] = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kwargs["startupinfo"] = si

    last_err = ""
    async with _get_agy_sem():
        for attempt in range(2):
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=cwd or os.getcwd(),
                    env=proc_env,
                    **kwargs,
                )
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
                s = out_b.decode("utf-8", errors="replace").strip()
                err_s = err_b.decode("utf-8", errors="replace").strip()
                had_err = False
                for line in reversed(s.splitlines()):
                    line = line.strip()
                    if line.startswith("{") and line.endswith("}"):
                        try:
                            obj = json.loads(line)
                            if str(obj.get("status", "")).upper() == "ERROR":
                                last_err = str(obj.get("error") or "status=ERROR")[:120]
                                had_err = True
                                break
                            resp_txt = str(obj.get("response", "")).strip()
                            if resp_txt:
                                return resp_txt, ""
                        except Exception:
                            pass
                if had_err:
                    if attempt == 0:
                        await asyncio.sleep(1.8)
                        continue
                    return "", last_err
                if not s and err_s:
                    last_err = err_s[:120]
                if not s and attempt == 0:
                    await asyncio.sleep(1.8)
                    continue
                return s, ("" if s else last_err or "empty stdout")
            except asyncio.TimeoutError:
                last_err = f"timeout>{int(timeout_sec)}s"
                if proc is not None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=5.0)
                    except Exception:
                        pass
                if attempt == 0:
                    await asyncio.sleep(1.2)
                    continue
                return "", last_err
            except Exception as exc:
                return "", str(exc)[:120]
    return "", last_err


async def run_fast_gate(
    prompt: str,
    cfg: Optional[Dict[str, Any]] = None,
    agy_bin: str = "",
    agy_model: str = "gemini-3.8-flash-low",
    cwd: str = "",
    timeout_sec: float = 28.0,
    proc_env: Optional[Dict[str, str]] = None,
    expect_json: bool = False,
    source: str = "gate_subconscious",
) -> Dict[str, Any]:
    """统一小脑调用入口：HTTP 直连 → 本机 Ollama → 限流保护的 agy CLI 回退。"""
    c = cfg or {}
    t0 = time.time()

    # 1. 直连 OpenAI 兼容 HTTP API（最快、0 Antigravity 额度）
    txt, err_http = await _try_http_api(c, prompt, timeout_sec, expect_json=expect_json)
    if txt:
        return {
            "ok": True,
            "text": txt,
            "backend": "http_api",
            "latency_ms": round((time.time() - t0) * 1000.0, 1),
            "error": "",
        }

    # 2. 本机 Ollama Chat 模型（0 联网费用、0.3~1.5s）
    txt, err_ol = await _try_ollama(c, prompt, timeout_sec, expect_json=expect_json)
    if txt:
        return {
            "ok": True,
            "text": txt,
            "backend": "ollama",
            "latency_ms": round((time.time() - t0) * 1000.0, 1),
            "error": "",
        }

    # 2.5 纯官方 Gemini API 模式：直接走 google.genai（绝不回退任何 agy ACP / CLI！）
    if str(c.get("backend") or "").strip().lower() in ("gemini_api", "gemini", "api"):
        from gemini_api_client import call_gemini_gate_async

        g_res = await call_gemini_gate_async(
            prompt=prompt,
            cfg=c,
            model=str(c.get("gate_model") or agy_model or "gemini-3.5-flash-lite"),
            thinking_level=str(c.get("gate_thinking_level") or "minimal"),
            source=source or "gate_subconscious",
            expect_json=expect_json,
            timeout_sec=min(float(timeout_sec or 22.0), 30.0),
        )
        return {
            "ok": bool(g_res.get("ok")),
            "text": str(g_res.get("text") or "").strip(),
            "backend": str(g_res.get("backend") or "gemini_api:lite"),
            "model": str(g_res.get("model") or agy_model or "gemini-3.5-flash-lite"),
            "latency_ms": float(g_res.get("latency_ms") or round((time.time() - t0) * 1000.0, 1)),
            "usage": g_res.get("usage") if isinstance(g_res.get("usage"), dict) else None,
            "error": str(g_res.get("error") or ""),
            "budget_blocked": bool(g_res.get("budget_blocked")),
        }

    # 3. 优先使用常驻轻量 ACP 门卫轨（零冷启、绝不碰外部 API，机械任务固定走 agy 小模型）
    from agy_acp_client import DEFAULT_AGY_SMALL_MODEL, normalize_agy_model_id

    eff_agy_model = normalize_agy_model_id(
        agy_model or str(c.get("agy_small_model") or c.get("gate_model") or DEFAULT_AGY_SMALL_MODEL),
        default=DEFAULT_AGY_SMALL_MODEL,
    )
    err_acp = ""
    if _ACP_GATE_RUNNER is not None and bool(c.get("use_acp", True)):
        try:
            acp_res = await _ACP_GATE_RUNNER(
                prompt=prompt,
                model=eff_agy_model,
                env=proc_env or dict(os.environ),
                timeout_sec=min(float(timeout_sec or 24.0), 30.0),
            )
            if isinstance(acp_res, dict) and acp_res.get("ok") and str(acp_res.get("reply") or "").strip():
                return {
                    "ok": True,
                    "text": str(acp_res["reply"]).strip(),
                    "backend": "acp:gate",
                    "model": eff_agy_model,
                    "latency_ms": round((time.time() - t0) * 1000.0, 1),
                    "usage": acp_res.get("usage") if isinstance(acp_res.get("usage"), dict) else None,
                    "error": "",
                }
            err_acp = str((acp_res or {}).get("error") or "acp gate empty")
        except Exception as exc:
            err_acp = f"acp_gate: {str(exc)[:100]}"

    # 4. 兜底回退到限流保护的 agy CLI（纯 agy，绝不退回外部 API）
    txt, err_agy = await _run_agy_cli_fallback(
        agy_bin=agy_bin,
        model=eff_agy_model,
        prompt=prompt,
        cwd=cwd,
        timeout_sec=timeout_sec,
        proc_env=proc_env,
    )
    return {
        "ok": bool(txt),
        "text": txt,
        "backend": "agy_cli",
        "model": eff_agy_model,
        "latency_ms": round((time.time() - t0) * 1000.0, 1),
        "error": err_agy or err_acp or err_ol or err_http,
    }


# ---------------------------------------------------------------------------
# 零成本注意力门控与发送前 Precheck 便捷委托入口（attention_gate.py）
# ---------------------------------------------------------------------------

from attention_gate import (  # noqa: E402
    DEFAULT_BOT_NAMES,
    GateTraceStore,
    GroupAttentionGovernor,
    OllamaSemanticFunnel,
    SlotToken,
    compute_breath_debounce_sec,
    evaluate_group_batch,
    extract_local_signals,
    fuzzy_match_candidates,
    get_group_policy,
    get_trace_stats,
    parse_chinese_duration,
    pick_trigger_message_id,
    precheck_before_send,
    query_traces,
    record_trace,
    resolve_target_user,
    set_group_policy,
)


def evaluate_group_attention(batch_msgs: Any, **kwargs: Any) -> Dict[str, Any]:
    """委托 `attention_gate.evaluate_group_batch` 执行 0-LLM 群聊注意力门控评估。"""
    return evaluate_group_batch(batch_msgs, **kwargs)


def extract_group_signals(
    batch_msgs: Any,
    recent_msgs: Any = None,
    bot_names: Any = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
    **kwargs: Any,
) -> Dict[str, Any]:
    """委托 `attention_gate.extract_local_signals` 提取零成本本地群聊信号。"""
    return extract_local_signals(
        batch_msgs,
        recent_msgs=recent_msgs,
        bot_names=bot_names,
        bot_uin=bot_uin,
        **kwargs,
    )


def precheck_outgoing_reply(reply_text: str, **kwargs: Any) -> Dict[str, Any]:
    """委托 `attention_gate.precheck_before_send` 执行发送前撤回/抢答/收尾体检。"""
    return precheck_before_send(reply_text, **kwargs)


def pick_batch_trigger_id(
    batch_msgs: Any,
    bot_names: Any = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
) -> str:
    """委托 `attention_gate.pick_trigger_message_id` 选择合批内的真实触发引用消息 ID。"""
    return pick_trigger_message_id(batch_msgs, bot_names=bot_names, bot_uin=bot_uin)


def compute_group_debounce(
    base_min: float = 3.0,
    base_max: float = 8.0,
    incomplete: bool = False,
    **kwargs: Any,
) -> float:
    """委托 `attention_gate.compute_breath_debounce_sec` 计算拟人呼吸防抖延迟。"""
    return compute_breath_debounce_sec(base_min=base_min, base_max=base_max, incomplete=incomplete, **kwargs)


def get_group_attention_policy(
    group_id: Any,
    global_defaults: Optional[Dict[str, Any]] = None,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """委托 `attention_gate.get_group_policy` 读取并合并群级策略覆盖。"""
    return get_group_policy(group_id, global_defaults=global_defaults, memory_home=memory_home)


def set_group_attention_policy(
    group_id: Any,
    patch: Dict[str, Any],
    memory_home: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """委托 `attention_gate.set_group_policy` 更新群级策略覆盖。"""
    return set_group_policy(group_id, patch, memory_home=memory_home, **kwargs)


def record_gate_trace(**kwargs: Any) -> bool:
    """委托 `attention_gate.record_trace` 写入匿名门控决策追踪记录。"""
    return record_trace(**kwargs)


def query_gate_traces(
    limit: int = 100,
    group_id: Any = "",
    stage: str = "",
    **kwargs: Any,
) -> Any:
    """委托 `attention_gate.query_traces` 查询匿名门控决策追踪记录。"""
    return query_traces(limit=limit, group_id=group_id, stage=stage, **kwargs)


def get_gate_trace_stats(**kwargs: Any) -> Dict[str, Any]:
    """委托 `attention_gate.get_trace_stats` 统计匿名门控决策分布与延迟。"""
    return get_trace_stats(**kwargs)


async def run_two_stage_group_gate(
    batch_msgs: Any,
    *,
    recent_msgs: Any = None,
    bot_names: Any = DEFAULT_BOT_NAMES,
    bot_uin: str = "",
    group_id: Any = "",
    governor: Optional[GroupAttentionGovernor] = None,
    policy: Optional[Dict[str, Any]] = None,
    shadow_mode: Optional[bool] = None,
    in_active_followup: bool = False,
    enable_semantic_funnel: bool = False,
    semantic_funnel: Optional[OllamaSemanticFunnel] = None,
    trace_store: Optional[GateTraceStore] = None,
    fallback_to_llm: bool = False,
    llm_prompt: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    agy_bin: str = "",
    agy_model: str = "gemini-3.8-flash-low",
    cwd: str = "",
    timeout_sec: float = 20.0,
    proc_env: Optional[Dict[str, str]] = None,
    ambiguous_band: Tuple[float, float] = (0.38, 0.54),
) -> Dict[str, Any]:
    """两级群聊门控路由：先走 0-LLM 本地评估（+ 可选 Ollama bge-m3），仅灰区且显式开启时回退小脑 LLM。"""
    local_res = evaluate_group_batch(
        batch_msgs,
        recent_msgs=recent_msgs,
        bot_names=bot_names,
        bot_uin=bot_uin,
        group_id=group_id,
        governor=governor,
        policy=policy,
        shadow_mode=shadow_mode,
        in_active_followup=in_active_followup,
        enable_semantic_funnel=enable_semantic_funnel,
        semantic_funnel=semantic_funnel,
        trace_store=trace_store,
    )
    local_res["llm_used"] = False
    local_res["llm_backend"] = ""

    lo, hi = float(ambiguous_band[0]), float(ambiguous_band[1])
    score = float(local_res.get("score") or 0.0)
    if (
        fallback_to_llm
        and llm_prompt
        and not local_res.get("shadow_only")
        and local_res.get("decision") == "silence"
        and (lo <= score <= hi)
    ):
        llm_res = await run_fast_gate(
            prompt=llm_prompt,
            cfg=cfg,
            agy_bin=agy_bin,
            agy_model=agy_model,
            cwd=cwd,
            timeout_sec=timeout_sec,
            proc_env=proc_env,
            expect_json=False,
            source="gate_group",
        )
        ans = str(llm_res.get("text") or "").strip().upper()
        passed = bool(ans.startswith("YES") or ("YES" in ans and "NO" not in ans)) if ans else False
        local_res["llm_used"] = True
        local_res["llm_backend"] = str(llm_res.get("backend") or "")
        if passed:
            local_res["decision"] = "act"
            local_res["reason"] = "llm_gate_yes"
        if trace_store is not None:
            trace_store.record_trace(
                group_id=group_id,
                user_id=(local_res.get("signals") or {}).get("primary_user_id", ""),
                content=str(llm_prompt)[:120],
                stage="llm_gate",
                decision=local_res["decision"],
                score=score,
                reason="llm_yes" if passed else "llm_no",
                latency_ms=float(llm_res.get("latency_ms") or 0.0),
                shadow_mode=bool(local_res.get("shadow_only")),
            )
    return local_res
