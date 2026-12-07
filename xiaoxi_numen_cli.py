"""小汐主脑专用 Minecraft 1.21.1 (Numen 言出法随) 实时双向 CLI。

用法：
  python xiaoxi_numen_cli.py status
  python xiaoxi_numen_cli.py tell "去把炉子里的铁收了，再去海边钓会儿鱼"
  python xiaoxi_numen_cli.py snap
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import numen_mc_bridge as nmb  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="XiaoXi Numen MC 1.21.1 Bidirectional CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查看 MC 实时感知状态、今日缓存命中率与开销")

    p_tell = sub.add_parser("tell", help="实时唤醒 MC 里的 Numen 身体执行指定任务")
    p_tell.add_argument("instruction", nargs="+", help="要执行的自然语言任务")

    p_snap = sub.add_parser("snap", help="从 M4 实景直播流抓取实时游戏照片")
    p_snap.add_argument("--rtsp", default="", help="可选覆盖 RTSP 地址")

    args = parser.parse_args()

    if args.cmd == "status":
        ov = nmb.get_numen_overview()
        banner = nmb.format_numen_context_for_brain()
        if banner:
            print(banner)
            print("")
        print(json.dumps(ov, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "tell":
        msg = " ".join(args.instruction).strip()
        res = nmb.wake_numen_in_mc(msg)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.cmd == "snap":
        res = nmb.capture_stream_snapshot(rtsp_url=args.rtsp)
        if res.get("ok"):
            print(f"SNAP_PATH={res['path']}")
            print(f"[IMAGE: {res['path']}]")
            print(json.dumps(res, ensure_ascii=False))
            return 0
        print(json.dumps(res, ensure_ascii=False), file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
