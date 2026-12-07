"""小汐全家桶一键启动 & 轻量化健康守护管家（严格物理隔离，绝不触碰哈基米 17893 / 缇娅 17894）。

管理范围（仅小汐专属 3 大服务；原 5178 鱼鱼 3D 小窝已退场）：
1. 小汐观察舱后台 (`dashboard_server.py`, 端口 3018)
2. 小汐 QQ 桥接主脑 (`bridge.py`)
3. 小汐桌面大肥鱼 (`xiaoxi-desk-pet/server.mjs`, 端口 17895)

用法：
- python xiaoxi_guardian.py --status           # 查看 3 大服务实时状态
- python xiaoxi_guardian.py --once             # 一键补拉所有未运行的小汐服务
- python xiaoxi_guardian.py --watch            # 后台 30 秒周期健康巡检守护（异常自动拉起）
- python xiaoxi_guardian.py --install-startup  # 写入 Windows 开机自启（无黑窗静默自愈）
- python xiaoxi_guardian.py --remove-startup   # 移除 Windows 开机自启
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent
DESK_PET_SCRIPT = HERE.parent / "xiaoxi-desk-pet" / "server.mjs"
MEMORY_HOME = Path.home() / ".xiaoxi-memory"
LOCK_FILE = MEMORY_HOME / "guardian.lock"
_APPDATA = os.environ.get("APPDATA", "").strip()
STARTUP_VBS: Optional[Path] = (
    Path(_APPDATA) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "XiaoXi_FullStack.vbs"
    if _APPDATA
    else None
)


def _find_python() -> str:
    cand = Path(sys.executable)
    return str(cand) if cand.is_file() else sys.executable


def _find_node() -> str:
    return shutil.which("node") or r"C:\Program Files\nodejs\node.exe"


def _http_ok(url: str, timeout: float = 1.8) -> Tuple[bool, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status == 200, json.loads(raw) if raw.strip() else {}
            except Exception:
                return resp.status == 200, raw
    except Exception:
        return False, None


def _http_post_json(url: str, body: Dict[str, Any], timeout: float = 22.0) -> Tuple[bool, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status == 200, json.loads(raw) if raw.strip() else {}
    except Exception as e:
        return False, {"error": str(e)}


def _list_xiaoxi_procs() -> List[Dict[str, Any]]:
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "(($_.Name -like 'python*') -and $_.CommandLine -like '*snowluma-xiaoxi-qq*') -or "
        "(($_.Name -like 'node*') -and $_.CommandLine -like '*xiaoxi-desk-pet*server.mjs*') "
        "} | Select-Object ProcessId, Name, CommandLine | ConvertTo-Json -Compress"
    )
    kw: Dict[str, Any] = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, **kw)
        raw = (p.stdout or "").strip()
        if not raw:
            return []
        data = json.loads(raw)
        return data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    except Exception:
        return []


def _spawn_detached(cmdline: str, cwd: str) -> int:
    """使用 WMI Win32_Process.Create 在 Windows 上彻底脱离父会话启动，避免窗口关闭连带杀进程。"""
    ps = (
        f"$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ "
        f"CommandLine = '{cmdline.replace(chr(39), chr(39)*2)}'; "
        f"CurrentDirectory = '{cwd.replace(chr(39), chr(39)*2)}' }}; "
        f"Write-Output $r.ProcessId"
    )
    kw: Dict[str, Any] = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, encoding="utf-8", timeout=10, **kw)
        lines = (p.stdout or "").strip().splitlines()
        return int(lines[-1]) if lines else 0
    except Exception:
        return 0


def check_status() -> Dict[str, Dict[str, Any]]:
    procs = _list_xiaoxi_procs()

    def _find_pid(needle: str) -> int:
        nl = needle.lower()
        use_boundary = nl.endswith((".py", ".js", ".mjs"))
        rx = re.compile(rf'(?:^|[\s\\/"\']){re.escape(nl)}(?:$|[\s"\'])') if use_boundary else None
        for pr in procs:
            cmd = str(pr.get("CommandLine") or "").lower()
            if rx is not None:
                if rx.search(cmd):
                    return int(pr.get("ProcessId") or 0)
            elif nl in cmd:
                return int(pr.get("ProcessId") or 0)
        return 0

    dash_ok, dash_data = _http_ok("http://127.0.0.1:3018/api/fish_home/status")
    pet_ok, pet_data = _http_ok("http://127.0.0.1:17895/api/pet/info")
    bridge_pid = _find_pid("bridge.py")

    # 检查 bridge 心跳新鲜度
    qq_status_file = HERE / "qq_status.json"
    bridge_hb_ok = False
    if bridge_pid and qq_status_file.is_file():
        try:
            qs = json.loads(qq_status_file.read_text(encoding="utf-8"))
            hb = int(qs.get("heartbeat_at") or 0)
            bridge_hb_ok = bool(qs.get("online")) and (time.time() - hb / 1000.0) < 35.0
        except Exception:
            pass

    return {
        "dashboard_3018": {
            "label": "观察舱后台 (3018)",
            "ok": dash_ok,
            "pid": _find_pid("dashboard_server.py"),
            "detail": f"bridgeConnected={dash_data.get('bridgeConnected')}" if isinstance(dash_data, dict) else "离线",
        },
        "bridge_qq": {
            "label": "QQ 桥接主脑 (bridge.py)",
            "ok": bridge_pid > 0,
            "pid": bridge_pid,
            "detail": "OneBot在线" if bridge_hb_ok else ("进程运行中" if bridge_pid else "离线"),
        },
        "desk_pet_17895": {
            "label": "小汐桌宠 (17895)",
            "ok": pet_ok,
            "pid": _find_pid("xiaoxi-desk-pet"),
            "detail": f"穿搭:{(pet_data or {}).get('outfitSummary', '默认')}" if isinstance(pet_data, dict) and pet_ok else ("未安装" if not DESK_PET_SCRIPT.is_file() else "离线"),
        },
    }


def ensure_all_running(quiet: bool = False) -> Dict[str, Any]:
    py = _find_python()
    node = _find_node()
    st = check_status()
    actions: List[str] = []

    if not st["dashboard_3018"]["ok"] and int(st["dashboard_3018"].get("pid") or 0) == 0:
        pid = _spawn_detached(f'"{py}" "{HERE / "dashboard_server.py"}"', str(HERE))
        actions.append(f"已拉起观察舱后台 (PID {pid})")
        for _ in range(20):
            time.sleep(0.4)
            if _http_ok("http://127.0.0.1:3018/api/fish_home/status")[0]:
                break

    if not st["bridge_qq"]["ok"]:
        pid = _spawn_detached(f'"{py}" "{HERE / "bridge.py"}"', str(HERE))
        actions.append(f"已拉起 QQ 桥接主脑 (PID {pid})")

    if DESK_PET_SCRIPT.is_file() and not st["desk_pet_17895"]["ok"] and int(st["desk_pet_17895"].get("pid") or 0) == 0:
        pid = _spawn_detached(f'"{node}" "{DESK_PET_SCRIPT}"', str(DESK_PET_SCRIPT.parent))
        actions.append(f"已拉起小汐桌宠 17895 (PID {pid})")

    final_st = check_status()
    if not quiet:
        for a in actions:
            print(" ->", a)
        print_status(final_st)
    return {"actions": actions, "status": final_st}


def print_status(st: Dict[str, Dict[str, Any]]) -> None:
    print("=== 小汐全家桶实时状态 ===")
    for _, info in st.items():
        icon = "🟢" if info["ok"] else "🔴"
        pid_s = f"PID={info['pid']}" if info["pid"] else "PID=-"
        print(f"  {icon} {info['label']:<24} | {pid_s:<10} | {info['detail']}")


def install_startup() -> None:
    if STARTUP_VBS is None:
        print("❌ 未检测到 APPDATA 环境变量，无法写入 Windows 开机自启目录。")
        return
    py = _find_python()
    pyw = str(Path(py).with_name("pythonw.exe"))
    runner = pyw if os.path.isfile(pyw) else py
    vbs = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.Run """{runner}"" ""{HERE / "xiaoxi_guardian.py"}"" --watch", 0, False\n'
    )
    STARTUP_VBS.parent.mkdir(parents=True, exist_ok=True)
    STARTUP_VBS.write_text(vbs, encoding="utf-8")
    print(f"✅ 已写入 Windows 开机自启守护：{STARTUP_VBS}")


def remove_startup() -> None:
    if STARTUP_VBS is None:
        print("❌ 未检测到 APPDATA 环境变量。")
        return
    if STARTUP_VBS.is_file():
        STARTUP_VBS.unlink()
        print(f"🗑️ 已移除 Windows 开机自启：{STARTUP_VBS}")
    else:
        print("当前未安装开机自启项。")


def run_watch_loop(interval_sec: int = 30) -> None:
    MEMORY_HOME.mkdir(parents=True, exist_ok=True)
    # 防重复守护进程
    if LOCK_FILE.is_file():
        try:
            old = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
            old_pid = int(old.get("pid") or 0)
            if old_pid and old_pid != os.getpid():
                procs = _list_xiaoxi_procs()
                if any(int(p.get("ProcessId") or 0) == old_pid and "xiaoxi_guardian" in str(p.get("CommandLine") or "").lower() for p in procs):
                    print(f"守护进程已在运行 (PID {old_pid})，本次退出。")
                    return
        except Exception:
            pass
    LOCK_FILE.write_text(json.dumps({"pid": os.getpid(), "startedAt": int(time.time())}), encoding="utf-8")
    try:
        while True:
            try:
                ensure_all_running(quiet=True)
            except Exception:
                pass
            time.sleep(max(15, int(interval_sec)))
    finally:
        LOCK_FILE.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="小汐全家桶一键启动与守护管家")
    parser.add_argument("--status", action="store_true", help="查看 3 大服务状态")
    parser.add_argument("--once", action="store_true", help="一键补拉离线服务后退出")
    parser.add_argument("--watch", action="store_true", help="持续守护模式（每 30 秒巡检自愈）")
    parser.add_argument("--install-startup", action="store_true", help="安装 Windows 开机自启")
    parser.add_argument("--remove-startup", action="store_true", help="移除 Windows 开机自启")
    args = parser.parse_args()

    if args.install_startup:
        install_startup()
        return 0
    if args.remove_startup:
        remove_startup()
        return 0
    if args.watch:
        run_watch_loop(30)
        return 0
    if args.once:
        ensure_all_running(quiet=False)
        return 0
    print_status(check_status())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
