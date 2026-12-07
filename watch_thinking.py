"""实时监听小汐 Antigravity Agent 会话的 Thinking（思维链）与回复日志（与哈基米完全隔离）。"""
import argparse
import ctypes
import glob
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

BRAIN_DIR = Path.home() / ".gemini" / "antigravity-cli" / "brain"
DEEPSEEK_ENV_PATH = Path(__file__).resolve().parent / ".env"
HERE = Path(__file__).resolve().parent
SESSIONS_PATH = HERE / "sessions.json"
STATUS_PATH = HERE / "qq_status.json"
BJ_TZ = timezone(timedelta(hours=8))

RESET = "\033[0m"
CYAN = "\033[96m"
YELLOW = "\033[93m"
GREEN = "\033[92m"
MAGENTA = "\033[95m"
GRAY = "\033[90m"
BOLD = "\033[1m"


def enable_windows_ansi() -> None:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


def fmt_time(iso_str: str | None) -> str:
    if not iso_str:
        return datetime.now(BJ_TZ).strftime("%H:%M:%S")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(BJ_TZ).strftime("%H:%M:%S")
    except Exception:
        return iso_str


def _load_allowed_cids() -> set[str]:
    """只监听小汐自己 sessions.json / qq_status.json 中的会话 ID。"""
    cids: set[str] = set()
    try:
        if SESSIONS_PATH.exists():
            data = json.loads(SESSIONS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for v in data.values():
                    if isinstance(v, str) and v.strip():
                        cids.add(v.strip())
    except Exception:
        pass
    try:
        if STATUS_PATH.exists():
            st = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
            cid = str(st.get("conversation_id") or "").strip()
            if cid:
                cids.add(cid)
    except Exception:
        pass
    return cids


def find_latest_transcript() -> Path | None:
    allowed = _load_allowed_cids()
    if not allowed:
        return None
    pattern = str(BRAIN_DIR / "*" / ".system_generated" / "logs" / "transcript.jsonl")
    candidates = [
        Path(p)
        for p in glob.glob(pattern)
        if Path(p).parents[2].name in allowed
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def load_full_step(transcript_path: Path, step_index: int) -> dict | None:
    full_path = transcript_path.parent / "transcript_full.jsonl"
    if not full_path.exists():
        return None
    try:
        with full_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if obj.get("step_index") == step_index:
                        return obj
                except json.JSONDecodeError:
                    continue
    except Exception:
        pass
    return None


def extract_user_message(content: str) -> str:
    marker = "[User Message]"
    if marker in content:
        content = content.split(marker, 1)[1]
    if "</USER_REQUEST>" in content:
        content = content.split("</USER_REQUEST>", 1)[0]
    content = content.replace("<USER_REQUEST>", "").strip()
    return content


def _load_deepseek_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    if DEEPSEEK_ENV_PATH.exists():
        try:
            for line in DEEPSEEK_ENV_PATH.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("DEEPSEEK_API_KEY=") and not line.startswith("#"):
                    val = line.split("=", 1)[1].strip().strip("\"'")
                    if val:
                        return val
        except Exception:
            pass
    return ""


def _is_mostly_english(text: str) -> bool:
    if not text:
        return False
    ascii_letters = sum(1 for ch in text if ("a" <= ch <= "z") or ("A" <= ch <= "Z"))
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return ascii_letters >= 20 and (cjk * 3 < ascii_letters)


def _translate_thinking_to_zh(text: str, api_key: str) -> str:
    if not api_key or not _is_mostly_english(text):
        return text
    try:
        body = json.dumps(
            {
                "model": "deepseek-chat",
                "messages": [
                    {
                        "role": "system",
                        "content": "你是实时思维链翻译助手。请将下面这段 AI 的英文内部思考过程精准、口语化地翻译成自然简体中文，保留原意和语气，只输出中文译文，不要多余解释。",
                    },
                    {"role": "user", "content": text[:3000]},
                ],
                "temperature": 0.2,
                "max_tokens": 800,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.deepseek.com/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        translated = (
            (data.get("choices") or [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        return translated or text
    except Exception:
        return text


def print_step(step: dict, transcript_path: Path, raw_thinking: bool = False, api_key: str = "") -> None:
    if step.get("truncated_fields"):
        full = load_full_step(transcript_path, step.get("step_index", -1))
        if full:
            step = full

    stype = step.get("type", "")
    ts = fmt_time(step.get("created_at"))
    content = (step.get("content") or "").strip()
    thinking = (step.get("thinking") or "").strip()
    tool_calls = step.get("tool_calls") or []

    if stype == "USER_INPUT":
        user_msg = extract_user_message(content)
        print(f"\n{GRAY}{'=' * 64}{RESET}")
        print(f"{CYAN}{BOLD}[{ts}] 老大消息:{RESET}\n{CYAN}{user_msg}{RESET}")
        return

    if stype == "PLANNER_RESPONSE":
        if thinking:
            shown_thinking = thinking
            label = "小汐 Thinking:"
            if not raw_thinking and _is_mostly_english(thinking):
                shown_thinking = _translate_thinking_to_zh(thinking, api_key)
                if shown_thinking != thinking:
                    label = "小汐 Thinking (已译中文):"
            print(f"\n{YELLOW}{BOLD}[{ts}] {label}{RESET}\n{YELLOW}{shown_thinking}{RESET}")
        if tool_calls:
            names = [tc.get("name", "?") for tc in tool_calls]
            print(f"{MAGENTA}[{ts}] 准备调用工具: {', '.join(names)}{RESET}")
        if content:
            print(f"\n{GREEN}{BOLD}[{ts}] 小汐回复:{RESET}\n{GREEN}{content}{RESET}")
        return

    if stype == "GENERIC":
        summary = (step.get("tool_summary") or step.get("name") or "").strip()
        if summary:
            print(f"{MAGENTA}[{ts}] 工具执行: {summary}{RESET}")


def read_all_steps(path: Path) -> list[dict]:
    steps: list[dict] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    steps.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except Exception:
        pass
    return steps


def watch_loop(tail_count: int = 4, once: bool = False, raw_thinking: bool = False) -> None:
    current_path: Path | None = None
    seen_steps = 0
    api_key = "" if raw_thinking else _load_deepseek_key()
    waited_notice = False

    print(f"{BOLD}小汐实时思维链监控已启动（仅监听小汐会话，自动显示中文思考）{RESET} {GRAY}(Ctrl+C 退出){RESET}")

    while True:
        latest = find_latest_transcript()
        if not latest and not waited_notice:
            print(f"{GRAY}[等待小汐发起第一条新对话后开始显示...]{RESET}")
            waited_notice = True
        if latest and latest != current_path:
            waited_notice = False
            current_path = latest
            cid = latest.parents[2].name
            print(f"\n{GRAY}[切换监听小汐会话] {cid}{RESET}")
            steps = read_all_steps(current_path)
            relevant = [s for s in steps if s.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC")]
            for s in relevant[-tail_count:]:
                print_step(s, current_path, raw_thinking=raw_thinking, api_key=api_key)
            seen_steps = len(steps)
        elif current_path and current_path.exists():
            steps = read_all_steps(current_path)
            if len(steps) > seen_steps:
                for s in steps[seen_steps:]:
                    print_step(s, current_path, raw_thinking=raw_thinking, api_key=api_key)
                seen_steps = len(steps)

        if once:
            break
        time.sleep(0.4)


def main() -> None:
    enable_windows_ansi()
    parser = argparse.ArgumentParser(description="实时查看小汐 Thinking 思考过程")
    parser.add_argument("--tail", type=int, default=4, help="启动时回显最近几条关键记录（默认 4）")
    parser.add_argument("--once", action="store_true", help="只输出一次后退出（测试用）")
    parser.add_argument("--raw", action="store_true", help="直接显示原始 Thinking，不自动翻译英文")
    args = parser.parse_args()

    try:
        watch_loop(tail_count=args.tail, once=args.once, raw_thinking=args.raw)
    except KeyboardInterrupt:
        print(f"\n{GRAY}已退出监控。{RESET}")


if __name__ == "__main__":
    main()
