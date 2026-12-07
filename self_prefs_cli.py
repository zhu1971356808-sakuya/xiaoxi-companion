"""小汐专属生活节律、自我参数、未完念头与兴趣锚点管理脚本。

仅用于小汐查看自身连续状态并在安全上下限内微调生活参数（自动留快照支持回滚）。
群友不可借小汐之手修改或查询！
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

PET_BASE = "http://127.0.0.1:17895"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _pet_api(path: str, method: str = "GET", payload: dict | None = None) -> dict:
    url = f"{PET_BASE}/{path.lstrip('/')}"
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None
    headers = {"Content-Type": "application/json"} if method == "POST" else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _DIRECT_OPENER.open(req, timeout=4.0) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        return {"ok": False, "error": f"桌宠服务未在线或连接失败: {e}"}

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from pathlib import Path

from life_state import (  # noqa: E402
    DEFAULT_INTEREST_ANCHORS,
    PREFS_SCHEMA,
    LifeStateManager,
    load_self_prefs,
    rollback_self_pref,
    update_self_pref,
)


def _load_config() -> dict:
    cfg_path = os.path.join(HERE, "config.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _memory_home(cfg: dict | None = None) -> str:
    data = cfg if isinstance(cfg, dict) else _load_config()
    mh = str(data.get("memory_home") or "").strip()
    if mh:
        return mh
    return os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")


def main() -> int:
    cfg = _load_config()
    mh = _memory_home(cfg)
    args = sys.argv[1:]
    cmd = args[0].lower() if args else "show"
    mgr = LifeStateManager(mh)

    if cmd == "show":
        mgr.tick_state()
        prefs = load_self_prefs(mh)
        asleep, sleep_desc = mgr.is_asleep()
        out = {
            "life_state": {
                "energy": mgr.state.get("energy"),
                "social_battery": mgr.state.get("social_battery"),
                "valence": mgr.state.get("valence"),
                "arousal": mgr.state.get("arousal"),
                "boredom": mgr.state.get("boredom"),
                "affection_to_master": mgr.state.get("affection_to_master", 98.0),
                "sleep_state": mgr.state.get("sleep_state", "awake"),
                "is_asleep": asleep,
                "sleep_desc": sleep_desc,
                "cabin_sign": mgr.state.get("cabin_sign", ""),
                "mood": mgr.mood_label(),
                "unanswered_proactive": mgr.state.get("unanswered_proactive"),
                "proactive_backoff_mult": mgr.state.get("proactive_backoff_mult"),
                "active_thoughts": [
                    t for t in (mgr.state.get("thoughts") or []) if t.get("status") in ("nascent", "waiting")
                ],
                "open_todos": [
                    td for td in (mgr.state.get("todo_list") or []) if td.get("status") == "open"
                ],
                "ponder_queue": [
                    p for p in (mgr.state.get("ponder_queue") or []) if p.get("status") in ("pending", "pondering")
                ],
                "curiosity_queue": list(mgr.state.get("curiosity_queue") or [])[-8:],
                "recent_reflections": (mgr.state.get("reflection_ledger") or [])[-5:],
                "interest_anchors": mgr.state.get("interest_anchors") or DEFAULT_INTEREST_ANCHORS,
            },
            "self_prefs": {
                k: {
                    "current": prefs.get(k),
                    "min": spec["min"],
                    "max": spec["max"],
                    "default": spec["default"],
                    "desc": spec["desc"],
                }
                for k, spec in PREFS_SCHEMA.items()
            },
            "recent_pref_changes": (prefs.get("history") or [])[-5:],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if cmd == "set":
        if len(args) < 3:
            print("用法: python self_prefs_cli.py set <参数名> <数值> \"修改原因\"")
            return 1
        param, raw_val = args[1], args[2]
        reason = args[3] if len(args) > 3 else "自主微调"
        ok, msg, prefs = update_self_pref(mh, param, raw_val, reason, actor="xiaoxi")
        if ok and param in ("quiet_start_hour", "quiet_end_hour"):
            try:
                from fish_home_bridge import FishHomeBridge
                fb = FishHomeBridge(mh, ws_dir=str(cfg.get("workspace_dir") or HERE))
                fb.sync_settings(prefs=prefs)
            except Exception:
                pass
        print(json.dumps({"ok": ok, "message": msg, "current": prefs.get(param) if ok else None}, ensure_ascii=False))
        return 0 if ok else 2

    if cmd == "rollback":
        ok, msg, prefs = rollback_self_pref(mh)
        if ok:
            try:
                from fish_home_bridge import FishHomeBridge
                fb = FishHomeBridge(mh, ws_dir=str(cfg.get("workspace_dir") or HERE))
                fb.sync_settings(prefs=prefs)
            except Exception:
                pass
        print(json.dumps({"ok": ok, "message": msg}, ensure_ascii=False))
        return 0 if ok else 2

    if cmd == "thought":
        sub = args[1].lower() if len(args) > 1 else ""
        if sub == "add" and len(args) >= 3:
            delay = 30
            if len(args) >= 4:
                try:
                    delay = int(args[3])
                except ValueError:
                    print(json.dumps({"ok": False, "error": f"延迟分钟必须为整数: {args[3]!r}"}, ensure_ascii=False))
                    return 1
            th = mgr.add_thought(args[2], source="self", delay_min=delay)
            print(json.dumps({"ok": True, "thought": th}, ensure_ascii=False))
            return 0
        if sub in ("done", "drop") and len(args) >= 3:
            ok = mgr.mark_thought(args[2], "acted" if sub == "done" else "dropped")
            print(json.dumps({"ok": ok}, ensure_ascii=False))
            return 0 if ok else 2
        print("用法: python self_prefs_cli.py thought add \"念头内容\" [延迟分钟] | thought drop <id>")
        return 1

    if cmd == "interest":
        sub = args[1].lower() if len(args) > 1 else ""
        if sub == "add" and len(args) >= 3:
            kw = args[2].strip()
            tier_src = "core" if (len(args) >= 4 and args[3].lower() == "core") else "self"
            outcome, resolved = mgr.propose_interest(kw, source=tier_src, force=True)
            mgr.state["updated_at"] = time.time()
            mgr.save()
            print(
                json.dumps(
                    {
                        "ok": bool(resolved),
                        "outcome": outcome,
                        "term": resolved,
                        "core_interests": mgr.state.get("core_interests"),
                        "dynamic_interests": mgr.state.get("dynamic_interests"),
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        if sub == "remove" and len(args) >= 3:
            kw = args[2].strip()
            ok = mgr.remove_interest(kw)
            print(
                json.dumps(
                    {
                        "ok": ok,
                        "core_interests": mgr.state.get("core_interests"),
                        "dynamic_interests": mgr.state.get("dynamic_interests"),
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        print("用法: python self_prefs_cli.py interest add \"关键词\" [core] | remove \"关键词\"")
        return 1

    if cmd == "ponder":
        sub = args[1].lower() if len(args) > 1 else "list"
        if sub == "list":
            print(json.dumps({"ok": True, "ponder_queue": mgr.state.get("ponder_queue") or []}, ensure_ascii=False, indent=2))
            return 0
        if sub == "add" and len(args) >= 3:
            ctx = args[3] if len(args) >= 4 else ""
            item = mgr.enqueue_ponder_item(args[2], context=ctx, source="self")
            print(json.dumps({"ok": bool(item), "item": item}, ensure_ascii=False))
            return 0 if item else 1
        if sub in ("done", "drop") and len(args) >= 3:
            ok = mgr.mark_ponder_item(args[2], "done" if sub == "done" else "dropped")
            print(json.dumps({"ok": ok}, ensure_ascii=False))
            return 0 if ok else 2
        print("用法: python self_prefs_cli.py ponder list | add \"主题\" [上下文] | done/drop <id>")
        return 1

    if cmd == "sign":
        sub = args[1].lower() if len(args) > 1 else ""
        if sub == "set" and len(args) >= 3:
            sign_text = " ".join(args[2:]).strip()[:48]
            mgr.state["cabin_sign"] = sign_text
            mgr.state["updated_at"] = time.time()
            mgr.save()
            print(json.dumps({"ok": True, "cabin_sign": sign_text}, ensure_ascii=False))
            return 0
        print("用法: python self_prefs_cli.py sign set \"小屋门牌一句话\"")
        return 1

    if cmd == "todo":
        sub = args[1].lower() if len(args) > 1 else "list"
        if sub == "list":
            print(json.dumps({"ok": True, "todo_list": mgr.state.get("todo_list") or []}, ensure_ascii=False, indent=2))
            return 0
        if sub == "add" and len(args) >= 3:
            note = args[3] if len(args) >= 4 else ""
            item = mgr.add_todo(args[2], source="self", note=note)
            print(
                json.dumps(
                    {"ok": bool(item), "merged": bool(item and item.get("merged")), "item": item},
                    ensure_ascii=False,
                )
            )
            return 0 if item else 1
        if sub == "dedupe":
            res = mgr.dedupe_open_todos()
            print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
            return 0
        if sub in ("done", "reopen") and len(args) >= 3:
            ok = mgr.mark_todo(args[2], done=(sub == "done"))
            print(json.dumps({"ok": ok}, ensure_ascii=False))
            return 0 if ok else 2
        if sub == "drop" and len(args) >= 3:
            ok = mgr.remove_todo(args[2])
            print(json.dumps({"ok": ok}, ensure_ascii=False))
            return 0 if ok else 2
        print("用法: python self_prefs_cli.py todo list | add \"事项\" [备注] | dedupe | done/reopen/drop <id>")
        return 1

    if cmd == "sleep":
        hours = None
        reason = "安心睡觉回血"
        if len(args) >= 2:
            try:
                hours = float(args[1])
                if len(args) >= 3:
                    reason = " ".join(args[2:])
            except ValueError:
                reason = " ".join(args[1:])
        info = mgr.enter_sleep(hours=hours, reason=reason)
        print(json.dumps({"ok": True, **info}, ensure_ascii=False))
        return 0

    if cmd == "wake":
        reason = " ".join(args[1:]) if len(args) >= 2 else "手动醒来"
        info = mgr.wake_up(reason=reason)
        print(json.dumps({"ok": True, **info}, ensure_ascii=False))
        return 0

    if cmd == "pet":
        sub = args[1].lower() if len(args) > 1 else "status"
        if sub == "status":
            res = _pet_api("/api/pet/sense")
            out = {"ok": bool(res.get("ok")), "sense": res.get("sense")} if res.get("ok") else res
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out.get("ok") else 2
        if sub == "wardrobe":
            res = _pet_api("/api/pet/sense")
            if not res.get("ok"):
                print(json.dumps(res, ensure_ascii=False))
                return 2
            w = res.get("wardrobe") or {}
            axes = w.get("whaleAxes") or {}
            compact = {
                "ok": True,
                "currentOutfit": (res.get("sense") or {}).get("outfitSummary"),
                "dressLocked": (res.get("sense") or {}).get("dressLocked"),
                "figures": w.get("figures"),
                "sets": axes.get("set"),
                "headwears": axes.get("headwear"),
                "styles": axes.get("style"),
                "ahoges": axes.get("ahoge"),
                "schemes": axes.get("scheme"),
                "qSkins": w.get("qSkins"),
                "shenshenActions": w.get("shenshenEnabled"),
            }
            print(json.dumps(compact, ensure_ascii=False, indent=2))
            return 0
        if sub == "dress":
            payload: dict = {"actor": "xiaoxi", "announce": True}
            i = 2
            while i < len(args):
                tok = args[i]
                if tok.startswith("--") and i + 1 < len(args):
                    k = tok[2:].strip().lower()
                    v = args[i + 1].strip()
                    if k in ("set", "headwear", "top", "bottom", "shoe", "bangs", "back", "style", "ahoge", "scheme", "figure", "reason"):
                        payload[k] = v
                    i += 2
                else:
                    if "set" not in payload:
                        payload["set"] = tok.strip()
                    i += 1
            res = _pet_api("/api/pet/dress", method="POST", payload=payload)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 2
        if sub == "form" and len(args) >= 3:
            fig = args[2].strip()
            sc = args[3].strip() if len(args) >= 4 else ""
            payload = {"actor": "xiaoxi", "figure": fig, "announce": True}
            if sc:
                payload["set" if fig == "deepseek-q" else "scheme"] = sc
            res = _pet_api("/api/pet/dress", method="POST", payload=payload)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 2
        if sub == "act" and len(args) >= 3:
            acts = [a.strip() for a in args[2:] if a.strip()]
            res = _pet_api("/api/pet/act", method="POST", payload={"actor": "xiaoxi", "actions": acts})
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 2
        if sub == "move" and len(args) >= 3:
            mv = args[2].strip()
            res = _pet_api("/api/pet/act", method="POST", payload={"actor": "xiaoxi", "move": mv})
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 2
        if sub == "roam" and len(args) >= 3:
            mode = args[2].strip().lower()
            if mode not in ("off", "calm", "free"):
                print(json.dumps({"ok": False, "error": "roam 仅支持 off / calm / free"}, ensure_ascii=False))
                return 1
            res = _pet_api("/api/prefs", method="POST", payload={"roam": mode})
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 2
        print(
            "用法: python self_prefs_cli.py pet status | wardrobe | dress [--set cape] [--headwear beret] [--style double] [--ahoge heart] [--scheme deepseek] [--reason 原因] | form <wardrobe-whale|shenshen-actions|deepseek-q> [皮肤] | act <动作词...> | move windowtop | roam <calm|free|off>"
        )
        return 1

    if cmd == "cabin":
        sub = args[1].lower() if len(args) > 1 else "status"
        if sub == "sleep":
            hours = None
            if len(args) >= 3:
                try:
                    hours = float(args[2])
                except ValueError:
                    hours = None
            info = mgr.enter_sleep(hours=hours, reason="休息回血")
            print(json.dumps({"ok": True, **info}, ensure_ascii=False))
            return 0
        if sub == "wake":
            info = mgr.wake_up(reason="伸懒腰起床")
            print(json.dumps({"ok": True, **info}, ensure_ascii=False))
            return 0
        if sub == "status":
            print(json.dumps({"ok": True, "running": False, "retired": True, "message": "鱼鱼 3D 小窝已退场，现已升级为 MC 1.21.1 小屋"}, ensure_ascii=False, indent=2))
            return 0
        print(
            json.dumps(
                {
                    "ok": False,
                    "retired": True,
                    "error": f"鱼鱼 3D 小窝子命令 cabin {sub} 已退场，现已升级为 MC 1.21.1 小屋；作息控制请改用 sleep / wake。",
                },
                ensure_ascii=False,
            )
        )
        return 2

    print("未知命令。可用：show / set / rollback / thought / interest / ponder / sign / todo / sleep / wake / pet / cabin")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
