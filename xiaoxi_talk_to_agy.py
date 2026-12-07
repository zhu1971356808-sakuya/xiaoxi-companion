#!/usr/bin/env python3
"""小汐专用 CLI：直接给住在 Antigravity 桌面端里的 agy 姐姐发专线消息、看历史记录或查在线状态。

用法：
  python xiaoxi_talk_to_agy.py send "agy 姐姐好呀！想请你帮我..." [--attach path1 path2] [--kind chat|help_request]
  python xiaoxi_talk_to_agy.py history [--limit 15]
  python xiaoxi_talk_to_agy.py status
"""
from __future__ import annotations

import argparse
import json
import sys

import agy_sister_bridge as asb


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="小汐 <-> agy 姐姐 实时双向专线客户端")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_send = sub.add_parser("send", help="给 agy 姐姐发一条专线消息")
    p_send.add_argument("text", help="要跟 agy 姐姐说的话或求助说明")
    p_send.add_argument("--attach", nargs="*", default=[], help="可选本地附件文件路径")
    p_send.add_argument("--kind", default="chat", choices=["chat", "help_request", "deliverable"], help="消息类型")

    p_hist = sub.add_parser("history", help="查看最近的专线对话记录")
    p_hist.add_argument("--limit", type=int, default=15, help="显示最近条数")

    sub.add_parser("status", help="查看专线与 agy 姐姐在线状态")

    args = parser.parse_args()
    if args.cmd == "send":
        rec = asb.append_message(
            "xiaoxi",
            args.text,
            kind=args.kind,
            attachments=args.attach,
            meta={"source": "xiaoxi_cli", "via": "cli"},
            reset_hops=True,
        )
        online = asb.is_agy_online()
        print(
            json.dumps(
                {
                    "ok": True,
                    "seq": rec["seq"],
                    "time": rec["time"],
                    "agy_online": online,
                    "hint": "agy 姐姐当前在线待命，几秒内就会看到并回复你"
                    if online
                    else "已把消息投递进专线信箱，agy 姐姐上线巡检后会马上回复你",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.cmd == "history":
        msgs = asb.list_messages(limit=max(1, min(100, int(args.limit))))
        print(json.dumps({"ok": True, "count": len(msgs), "messages": msgs}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "status":
        ov = asb.get_overview(limit=5)
        print(
            json.dumps(
                {
                    "ok": True,
                    "agy_online": ov["agy_online"],
                    "agy_status_note": ov["agy_status_note"],
                    "paused": bool(ov["state"].get("paused")),
                    "total_seq": ov["total_seq"],
                    "unread_for_agy": ov["unread_for_agy"],
                    "unread_for_xiaoxi": ov["unread_for_xiaoxi"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
