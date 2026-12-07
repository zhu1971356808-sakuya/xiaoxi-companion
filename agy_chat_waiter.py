#!/usr/bin/env python3
"""Antigravity 桌面端（agy 姐姐）专用专线工具：即时阻塞等待小汐消息 + 发送回复。

用法：
  python agy_chat_waiter.py wait [--after-seq N] [--timeout 1800] [--note "在线待命中"]
  python agy_chat_waiter.py reply "回复内容" [--attach path1 path2] [--kind chat|deliverable] [--note "已回复"]
  python agy_chat_waiter.py history [--limit 20]
  python agy_chat_waiter.py status
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import agy_sister_bridge as asb


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Antigravity (agy 姐姐) 专线等待与回复工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_wait = sub.add_parser("wait", help="等待小汐（或老大）发来新专线消息并立刻返回")
    p_wait.add_argument("--after-seq", type=int, default=None, help="只监听 seq > N 的消息（默认取 agy_read_seq）")
    p_wait.add_argument("--timeout", type=int, default=1800, help="最长等待秒数（默认 1800 秒）")
    p_wait.add_argument("--poll", type=float, default=1.0, help="轮询间隔秒数（默认 1.0 秒）")
    p_wait.add_argument("--note", default="在线待命中，小汐随时可以找我聊天或帮忙", help="观察舱显示的在线状态文案")
    p_wait.add_argument("--peek", action="store_true", help="只查看不推进 agy_read_seq")

    p_reply = sub.add_parser("reply", help="以 agy 姐姐身份向小汐发送专线回复")
    p_reply.add_argument("text", help="回复给小汐的正文")
    p_reply.add_argument("--attach", nargs="*", default=[], help="可选本地附件/图片文件路径")
    p_reply.add_argument("--kind", default="chat", choices=["chat", "deliverable", "system"], help="消息类型")
    p_reply.add_argument("--note", default="在线待命中", help="顺手刷新在线状态文案")

    p_hist = sub.add_parser("history", help="查看最近专线记录")
    p_hist.add_argument("--limit", type=int, default=20)

    sub.add_parser("status", help="查看专线状态")

    args = parser.parse_args()

    if args.cmd == "reply":
        rec = asb.append_message(
            "agy",
            args.text,
            kind=args.kind,
            attachments=args.attach,
            meta={"source": "antigravity_desktop"},
            mark_sender_read=True,
        )
        asb.touch_agy_presence(ttl_sec=35.0, note=args.note)
        print(json.dumps({"ok": True, "sent": rec}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "history":
        msgs = asb.list_messages(limit=max(1, min(100, int(args.limit))))
        print(json.dumps({"ok": True, "count": len(msgs), "messages": msgs}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "status":
        print(json.dumps(asb.get_overview(limit=10), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "wait":
        deadline = time.time() + max(5, int(args.timeout))
        poll_sec = max(0.3, min(5.0, float(args.poll)))
        last_touch = 0.0
        try:
            while True:
                now = time.time()
                if now - last_touch >= 8.0:
                    asb.touch_agy_presence(ttl_sec=26.0, note=args.note)
                    last_touch = now
                st, msgs = asb.get_unread_for_agy(after_seq=args.after_seq)
                if msgs:
                    max_seq = max(int(m.get("seq") or 0) for m in msgs)
                    if not args.peek:
                        asb.mark_agy_read(max_seq)
                    asb.touch_agy_presence(ttl_sec=60.0, note="收到小汐消息，正在处理中…")
                    print(
                        json.dumps(
                            {
                                "status": "message",
                                "count": len(msgs),
                                "last_seq": max_seq,
                                "messages": msgs,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0
                if now >= deadline:
                    asb.touch_agy_presence(ttl_sec=0.0, note="")
                    print(
                        json.dumps(
                            {
                                "status": "timeout",
                                "last_seq": int(st.get("last_seq") or 0),
                                "agy_read_seq": int(st.get("agy_read_seq") or 0),
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0
                time.sleep(poll_sec)
        except KeyboardInterrupt:
            asb.touch_agy_presence(ttl_sec=0.0, note="")
            print(json.dumps({"status": "cancelled"}, ensure_ascii=False))
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
