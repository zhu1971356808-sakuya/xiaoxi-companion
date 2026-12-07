#!/usr/bin/env python3
"""观测站（dashboard_server.py）百度贴吧全功能后端路由模块（tieba_dashboard_api.py）。

职责：
- 提供 `/api/tieba/*` 全套 GET / POST 接口，与 QQ 端 `/tieba`、小汐直操 `xiaoxi_tieba.py`、后台巡检 100% 共享同一套状态文件、硬护栏与 `cross_channel_turns` 双向记忆；
- 绝不在任何响应中返回明文 BDUSS / STOKEN / tbs；
- 所有耗时 AI 动作（逛吧、查回复巡检、拟回帖、构思主贴）跑独立后台线程或独立 oneshot，绝不阻塞观测站 HTTP 服务，也不与 bridge.py ACP 进程抢锁。
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import life_state as ls
import tieba_agent as tba
import tieba_client as tc

HERE = Path(__file__).resolve().parent

_JOB_LOCK = threading.Lock()
_JOB_STATE: Dict[str, Any] = {
    "running": False,
    "kind": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "message": "",
    "last_result": None,
    "last_error": "",
}
_LOGIN_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}


def _read_diary(memory_home: str, limit: int = 40) -> List[Dict[str, Any]]:
    p = tc.tieba_dir(memory_home) / "diary.jsonl"
    if not p.is_file():
        return []
    items: List[Dict[str, Any]] = []
    try:
        for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines()[-max(1, limit):]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    items.append(obj)
            except Exception:
                continue
    except Exception:
        return []
    items.reverse()
    return items


def _safe_login_info(memory_home: str, *, force: bool = False) -> Dict[str, Any]:
    if not tc.has_credentials(memory_home):
        _LOGIN_CACHE["data"] = None
        return {"logged_in": False, "has_cookie": False, "uname": "", "uid": 0, "error": "未配置 BDUSS"}
    now = time.time()
    if (not force) and _LOGIN_CACHE.get("data") and (now - float(_LOGIN_CACHE.get("at") or 0.0) < 300.0):
        return dict(_LOGIN_CACHE["data"])
    if not force:
        # 默认概览不强行发外部网络，优先读 tieba_client 内存缓存；未命中时返回已配置等待核验
        with tc._REQ_LOCK:
            if tc._TBS_CACHE.get("value") and tc._TBS_CACHE.get("uid"):
                d = {
                    "logged_in": True,
                    "has_cookie": True,
                    "uname": str(tc._TBS_CACHE.get("name_show") or tc._TBS_CACHE.get("name") or "已验证"),
                    "uid": int(tc._TBS_CACHE.get("uid") or 0),
                    "error": "",
                }
                _LOGIN_CACHE.update({"at": now, "data": d})
                return d
        return {"logged_in": True, "has_cookie": True, "uname": "已配置（点核验查昵称）", "uid": 0, "error": "", "unverified": True}
    try:
        vi = tc.verify_login(memory_home, force=True)
        d = {
            "logged_in": bool(vi.get("logged_in")),
            "has_cookie": True,
            "uname": str(vi.get("name_show") or vi.get("name") or ("已验证" if vi.get("logged_in") else "")),
            "uid": int(vi.get("uid") or 0),
            "error": str(vi.get("error") or ""),
        }
        _LOGIN_CACHE.update({"at": now, "data": d})
        return d
    except Exception as exc:
        return {"logged_in": False, "has_cookie": True, "uname": "", "uid": 0, "error": str(exc)}


def _build_overview(memory_home: str, *, force_verify: bool = False) -> Dict[str, Any]:
    tb_cfg = tba.load_tieba_config(memory_home)
    tb_st = tba.load_tieba_state(memory_home)
    br = tc.read_breaker(memory_home)
    lvl, preset = tba.get_activity_preset(tb_cfg)
    with _JOB_LOCK:
        job_snap = dict(_JOB_STATE)
    return {
        "ok": True,
        "has_cookie": tc.has_credentials(memory_home),
        "login": _safe_login_info(memory_home, force=force_verify),
        "config": tb_cfg,
        "state": {
            "daily_date": tb_st.get("daily_date", ""),
            "daily_replies": int(tb_st.get("daily_replies", 0)),
            "daily_threads": int(tb_st.get("daily_threads", 0)),
            "last_browse_ts": float(tb_st.get("last_browse_ts") or 0.0),
            "last_reply_poll_ts": float(tb_st.get("last_reply_poll_ts") or 0.0),
            "last_autothread_ts": float(tb_st.get("last_autothread_ts") or 0.0),
            "last_write_ts": float(tb_st.get("last_write_ts") or 0.0),
            "replied_count": len(tb_st.get("replied_tids") or []),
            "recent_actions": list(tb_st.get("recent_actions") or [])[-12:],
        },
        "activity_level": lvl,
        "activity_label": preset["label"],
        "presets": {
            k: {
                "label": v["label"],
                "browse_interval_min": v["browse_interval_min"],
                "reply_poll_interval_min": v["reply_poll_interval_min"],
                "max_inspect": v["max_inspect"],
                "max_replies_per_day": v["max_replies_per_day"],
                "max_threads_per_day": v["max_threads_per_day"],
                "min_post_interval_sec": v["min_post_interval_sec"],
            }
            for k, v in tba.ACTIVITY_PRESETS.items()
        },
        "breaker": br,
        "diary": _read_diary(memory_home, limit=40),
        "job": job_snap,
    }


def _make_dashboard_brain(bridge_cfg: Dict[str, Any]):
    from agy_acp_client import run_agy_oneshot_sync

    soul_p = HERE / "XIAOXI_SOUL.md"
    raw_soul = soul_p.read_text(encoding="utf-8", errors="replace").strip() if soul_p.is_file() else ""
    pub_soul = tba.sanitize_for_public_tieba(raw_soul, bridge_cfg, max_len=6000)

    async def _dash_brain(
        p_txt: str,
        *,
        soul_query: str = "",
        inline_images: Optional[List[str]] = None,
    ) -> str:
        res = await asyncio.to_thread(
            run_agy_oneshot_sync,
            p_txt,
            bridge_cfg,
            tier="strong",
            system_instruction=pub_soul,
            expect_json=False,
            extra_media_paths=(inline_images or None),
            source="tieba_dashboard",
            note=(soul_query or "tieba_dash")[:40],
            timeout_sec=75.0,
            lane="oneshot",
            allow_web_search=False,
        )
        return str(res.get("text") or "").strip()

    return _dash_brain


def _make_dashboard_sync(memory_home: str):
    def _sync(ev: Dict[str, Any]) -> None:
        try:
            ls.record_master_cross_turn(
                memory_home,
                "tieba",
                str(ev.get("user_summary") or ""),
                str(ev.get("bot_reply") or ""),
            )
        except Exception:
            pass

    return _sync


def _collect_safe_images(
    raw_images: Any,
    meme_query: str,
    *,
    bridge_cfg: Dict[str, Any],
    memory_home: str,
) -> Tuple[List[str], List[str]]:
    if isinstance(raw_images, str):
        raw_list = [raw_images] if raw_images.strip() else []
    elif isinstance(raw_images, list):
        raw_list = [str(x).strip() for x in raw_images if str(x).strip()]
    else:
        raw_list = []

    safe: List[str] = []
    warns: List[str] = []
    for p in raw_list[:3]:
        ok, res = tba.is_safe_tieba_upload_path(p, memory_home=memory_home)
        if ok:
            if res not in safe:
                safe.append(res)
        else:
            warns.append(f"跳过图片({res})")
    q = str(meme_query or "").strip()
    if q and len(safe) < 3:
        mp = tba.resolve_meme_for_tieba(q, bridge_cfg=bridge_cfg, memory_home=memory_home, min_score=0.58)
        if mp and mp not in safe:
            safe.append(mp)
        elif not mp:
            warns.append(f"未匹配到贴合「{q}」的表情包")
    return safe[:3], warns


def _start_bg_job(kind: str, message: str, runner) -> Tuple[bool, Dict[str, Any]]:
    with _JOB_LOCK:
        if _JOB_STATE["running"]:
            return False, dict(_JOB_STATE)
        _JOB_STATE.update({
            "running": True,
            "kind": kind,
            "started_at": time.time(),
            "finished_at": 0.0,
            "message": message,
            "last_error": "",
        })
        snap = dict(_JOB_STATE)

    def _worker() -> None:
        try:
            res = runner()
            with _JOB_LOCK:
                _JOB_STATE.update({
                    "running": False,
                    "finished_at": time.time(),
                    "message": "已完成",
                    "last_result": res,
                    "last_error": "" if (isinstance(res, dict) and res.get("ok", True)) else str((res or {}).get("error") or ""),
                })
        except Exception as exc:
            with _JOB_LOCK:
                _JOB_STATE.update({
                    "running": False,
                    "finished_at": time.time(),
                    "message": f"执行异常：{exc}",
                    "last_result": {"ok": False, "error": str(exc)},
                    "last_error": str(exc),
                })

    threading.Thread(target=_worker, daemon=True, name=f"tieba-dash-{kind}").start()
    return True, snap


def _list_pickable_media(memory_home: str, query: str = "", bridge_cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    seen = set()
    q = str(query or "").strip()
    mh = Path(memory_home)

    if q:
        try:
            import meme_engine as me
            ol_url = str((bridge_cfg or {}).get("gate_ollama_url") or "http://127.0.0.1:11434")
            hits = me.search_memes(q, memory_home=memory_home, top_k=12, ollama_url=ol_url)
            for h in hits:
                fp = me.materialize_meme_file(h, memory_home=memory_home)
                if not fp:
                    continue
                ok, resolved = tba.is_safe_tieba_upload_path(fp, memory_home=memory_home)
                if not ok or resolved in seen:
                    continue
                seen.add(resolved)
                items.append({
                    "name": str(h.get("desc") or Path(resolved).name)[:32],
                    "kind": "表情包",
                    "path": resolved,
                    "url": "/api/tieba/safe_media?path=" + urllib.parse.quote(resolved, safe=""),
                })
        except Exception:
            pass
    else:
        # 默认列出最近自定义表情包 + 最近画廊成品，方便一键挑选配图
        for sub, label, lim in (("memes_pack/custom", "表情包", 10), ("paintings", "画作", 8), ("gallery", "自拍", 6)):
            d = mh / sub
            if not d.is_dir():
                continue
            try:
                files = sorted(
                    [f for f in d.iterdir() if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp")],
                    key=lambda x: x.stat().st_mtime,
                    reverse=True,
                )[:lim]
            except Exception:
                files = []
            for f in files:
                ok, resolved = tba.is_safe_tieba_upload_path(str(f), memory_home=memory_home)
                if not ok or resolved in seen:
                    continue
                seen.add(resolved)
                items.append({
                    "name": f.name[:32],
                    "kind": label,
                    "path": resolved,
                    "url": "/api/tieba/safe_media?path=" + urllib.parse.quote(resolved, safe=""),
                })
    return items[:20]


def handle_get(handler: Any, path: str, qs: Dict[str, List[str]], cfg: Dict[str, Any], mh: str) -> bool:
    if not path.startswith("/api/tieba/"):
        return False

    if path == "/api/tieba/overview":
        force_v = (qs.get("verify") or [""])[0] in ("1", "true", "yes")
        handler._send_json(200, _build_overview(mh, force_verify=force_v))
        return True

    if path == "/api/tieba/list":
        tb_cfg = tba.load_tieba_config(mh)
        wl = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
        bar = ((qs.get("bar") or [""])[0] or wl[0]).strip().rstrip("吧")
        pn = max(1, min(20, int((qs.get("pn") or ["1"])[0] or 1)))
        if bar not in wl:
            handler._send_json(403, {"ok": False, "error": f"「{bar}吧」不在白名单内"})
            return True
        try:
            res = tc.list_bar(bar, pn=pn, rn=25, memory_home=mh)
            handler._send_json(200, {"ok": True, "bar": bar, "pn": pn, "fid": res.get("fid") or "", "threads": res.get("threads") or []})
        except tc.TiebaError as exc:
            handler._send_json(400, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/thread":
        tid = "".join(ch for ch in str((qs.get("tid") or [""])[0]) if ch.isdigit())
        if not tid:
            handler._send_json(400, {"ok": False, "error": "缺少有效帖子 tid"})
            return True
        want_imgs = (qs.get("images") or ["1"])[0] not in ("0", "false", "no")
        tb_cfg = tba.load_tieba_config(mh)
        wl = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
        try:
            td = tc.read_thread(tid, pn=1, rn=15, sort_hot=False, with_floor=True, floor_rn=5, memory_home=mh)
            bar = str(td.get("kw") or "").strip().rstrip("吧")
            if bar and bar not in wl:
                handler._send_json(403, {"ok": False, "error": f"该帖属于「{bar}吧」，不在白名单内"})
                return True
            try:
                hot_td = tc.read_thread(tid, pn=1, rn=8, sort_hot=True, with_floor=False, memory_home=mh)
                hot_floors = [f for f in (hot_td.get("floors") or []) if int(f.get("floor") or 0) > 1][:6]
            except Exception:
                hot_floors = []
            local_img_urls: List[str] = []
            if want_imgs:
                img_urls = list(td.get("floor1_images") or [])
                for hf in hot_floors[:3]:
                    for u in (hf.get("images") or []):
                        if u not in img_urls:
                            img_urls.append(u)
                if img_urls:
                    staged = tc.download_thread_images(img_urls, max_images=4, memory_home=mh)
                    local_img_urls = [f"/api/tieba/img/{urllib.parse.quote(Path(p).name)}" for p in staged]
            handler._send_json(200, {
                "ok": True,
                "tid": tid,
                "bar": bar,
                "fid": td.get("fid") or "",
                "title": td.get("title") or "",
                "url": td.get("url") or f"https://tieba.baidu.com/p/{tid}",
                "reply_num": td.get("reply_num") or 0,
                "floor1_text": td.get("floor1_text") or "",
                "images": local_img_urls,
                "hot_floors": hot_floors,
                "floors": [f for f in (td.get("floors") or []) if int(f.get("floor") or 0) > 1][:12],
            })
        except tc.TiebaError as exc:
            handler._send_json(400, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/replies":
        if not tc.has_credentials(mh):
            handler._send_json(400, {"ok": False, "error": "尚未绑定贴吧 BDUSS"})
            return True
        tb_cfg = tba.load_tieba_config(mh)
        wl = set(tb_cfg.get("whitelist_bars") or [])
        try:
            notices = tc.get_replyme(1, mh)
            matched = [n for n in notices if (not wl) or (str(n.get("fname") or "").strip().rstrip("吧") in wl)]
            handler._send_json(200, {"ok": True, "total": len(notices), "notices": matched[:20]})
        except tc.TiebaError as exc:
            handler._send_json(400, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    if path.startswith("/api/tieba/img/"):
        fname = os.path.basename(urllib.parse.unquote(path[len("/api/tieba/img/"):]))
        root = tc.tmp_img_dir(mh).resolve()
        target = (root / fname).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            handler.send_error(403)
            return True
        if fname and target.is_file():
            ctype = mimetypes.guess_type(str(target))[0] or "image/jpeg"
            handler._send_bytes(200, ctype, target.read_bytes(), cache_control="public, max-age=3600")
            return True
        handler.send_error(404)
        return True

    if path == "/api/tieba/media_pick":
        q = (qs.get("q") or [""])[0].strip()
        handler._send_json(200, {"ok": True, "items": _list_pickable_media(mh, query=q, bridge_cfg=cfg)})
        return True

    if path == "/api/tieba/safe_media":
        raw_p = (qs.get("path") or [""])[0].strip()
        ok, resolved = tba.is_safe_tieba_upload_path(raw_p, memory_home=mh)
        if not ok:
            handler.send_error(403)
            return True
        target = Path(resolved)
        ctype = mimetypes.guess_type(str(target))[0] or "image/jpeg"
        handler._send_bytes(200, ctype, target.read_bytes(), cache_control="public, max-age=3600")
        return True

    return False


def handle_post(handler: Any, path: str, body: Dict[str, Any], cfg: Dict[str, Any], mh: str) -> bool:
    if not path.startswith("/api/tieba/"):
        return False

    if path == "/api/tieba/config":
        try:
            custom_keys = (
                "browse_interval_min",
                "reply_poll_interval_min",
                "autothread_interval_min",
                "max_inspect",
                "max_replies_per_round",
                "max_replies_per_day",
                "max_threads_per_day",
                "min_post_interval_sec",
                "custom_judge_eagerness",
            )
            has_custom_knobs = any(k in body for k in custom_keys)
            req_lvl = str(body.get("activity_level") or "").strip().lower()
            if req_lvl and req_lvl != "custom" and not has_custom_knobs:
                tba.set_activity_level(req_lvl, mh)
            elif req_lvl == "custom" or has_custom_knobs:
                tba.set_custom_schedule(body, mh)
            if "voice_style" in body:
                tba.set_voice_style(str(body.get("voice_style") or ""), mh)
            patch: Dict[str, Any] = {}
            for bk in ("enabled", "dry_run", "auto_browse_enabled", "allow_new_thread", "allow_images", "allow_at_reply"):
                if bk in body:
                    patch[bk] = bool(body[bk])
            if "quiet_start_hour" in body:
                patch["quiet_start_hour"] = max(0, min(23, int(body["quiet_start_hour"])))
            if "quiet_end_hour" in body:
                patch["quiet_end_hour"] = max(0, min(23, int(body["quiet_end_hour"])))
            if "max_turns_per_thread" in body:
                patch["max_turns_per_thread"] = max(1, min(20, int(body["max_turns_per_thread"])))
            if "whitelist_bars" in body and isinstance(body["whitelist_bars"], list):
                bars = [str(x).strip().rstrip("吧") for x in body["whitelist_bars"] if str(x).strip().rstrip("吧")]
                if bars:
                    patch["whitelist_bars"] = list(dict.fromkeys(bars))
            if "add_bar" in body:
                nb = str(body["add_bar"] or "").strip().rstrip("吧")
                if nb:
                    cur = list(tba.load_tieba_config(mh).get("whitelist_bars") or [])
                    if nb not in cur:
                        cur.append(nb)
                    patch["whitelist_bars"] = cur
            if "del_bar" in body:
                db = str(body["del_bar"] or "").strip().rstrip("吧")
                cur = [x for x in (tba.load_tieba_config(mh).get("whitelist_bars") or []) if x != db]
                if not cur:
                    handler._send_json(400, {"ok": False, "error": "至少需保留 1 个白名单贴吧"})
                    return True
                patch["whitelist_bars"] = cur
            if patch:
                tba.save_tieba_config(patch, mh)
            handler._send_json(200, _build_overview(mh, force_verify=False))
        except Exception as exc:
            handler._send_json(400, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/cookie":
        if body.get("clear"):
            tc.clear_credentials(mh)
            _LOGIN_CACHE.update({"at": 0.0, "data": None})
            handler._send_json(200, _build_overview(mh, force_verify=False))
            return True
        raw_ck = str(body.get("raw_cookie") or "").strip()
        if not raw_ck:
            handler._send_json(400, {"ok": False, "error": "请粘贴贴吧 BDUSS 或完整 Cookie 串"})
            return True
        try:
            tc.save_credentials(raw_ck, mh)
            ov = _build_overview(mh, force_verify=True)
            handler._send_json(200, ov)
        except Exception as exc:
            handler._send_json(400, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/breaker/clear":
        tc.clear_breaker(mh)
        handler._send_json(200, _build_overview(mh, force_verify=False))
        return True

    if path == "/api/tieba/run_browse":
        bar = str(body.get("bar") or "").strip().rstrip("吧")
        brain_fn = _make_dashboard_brain(cfg)
        sync_fn = _make_dashboard_sync(mh)

        def _runner() -> Dict[str, Any]:
            return asyncio.run(
                tba.run_browse_round(
                    brain_chat_fn=brain_fn,
                    bar_override=bar,
                    manual=True,
                    bridge_cfg=cfg,
                    sync_memory_fn=sync_fn,
                    memory_home=mh,
                )
            )

        started, job = _start_bg_job("browse", f"小汐正在用主脑逛「{bar or '白名单'}吧」（看全帖+原图+热楼风向）…", _runner)
        if not started:
            handler._send_json(409, {"ok": False, "error": "已有贴吧任务正在执行中，请稍候", "job": job})
            return True
        handler._send_json(200, {"ok": True, "job": job})
        return True

    if path == "/api/tieba/run_replies":
        if not tc.has_credentials(mh):
            handler._send_json(400, {"ok": False, "error": "尚未绑定贴吧 BDUSS"})
            return True
        brain_fn = _make_dashboard_brain(cfg)
        sync_fn = _make_dashboard_sync(mh)

        def _runner() -> Dict[str, Any]:
            return asyncio.run(
                tba.run_reply_poll_round(
                    brain_chat_fn=brain_fn,
                    manual=True,
                    bridge_cfg=cfg,
                    sync_memory_fn=sync_fn,
                    memory_home=mh,
                )
            )

        started, job = _start_bg_job("replies", "小汐正在拉取并审看「回复我的」通知（含原帖与完整楼中楼）…", _runner)
        if not started:
            handler._send_json(409, {"ok": False, "error": "已有贴吧任务正在执行中，请稍候", "job": job})
            return True
        handler._send_json(200, {"ok": True, "job": job})
        return True

    if path == "/api/tieba/ai_draft_reply":
        tid = "".join(ch for ch in str(body.get("tid") or "") if ch.isdigit())
        if not tid:
            handler._send_json(400, {"ok": False, "error": "缺少有效帖子 tid"})
            return True
        brain_fn = _make_dashboard_brain(cfg)
        try:
            rec = asyncio.run(
                tba.inspect_and_reply_thread(
                    tid,
                    bar_fallback=(tba.load_tieba_config(mh).get("whitelist_bars") or ["大肥鱼"])[0],
                    brain_chat_fn=brain_fn,
                    dry_run=True,
                    manual=True,
                    bridge_cfg=cfg,
                    sync_memory_fn=None,
                    memory_home=mh,
                )
            )
            if not rec:
                handler._send_json(404, {"ok": False, "error": "未读取到该帖内容"})
                return True
            handler._send_json(200, {"ok": True, "draft_record": rec})
        except tc.TiebaError as exc:
            handler._send_json(400, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/ai_draft_thread":
        tb_cfg = tba.load_tieba_config(mh)
        wl = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
        bar = str(body.get("bar") or wl[0]).strip().rstrip("吧")
        topic = str(body.get("topic") or "").strip()
        if bar not in wl:
            handler._send_json(403, {"ok": False, "error": f"「{bar}吧」不在白名单内"})
            return True
        brain_fn = _make_dashboard_brain(cfg)
        try:
            res = asyncio.run(
                tba.run_create_thread(
                    brain_chat_fn=brain_fn,
                    bar_kw=bar,
                    topic_hint=topic,
                    dry_run_override=True,
                    bridge_cfg=cfg,
                    sync_memory_fn=None,
                    memory_home=mh,
                )
            )
            handler._send_json(200 if res.get("ok") else 400, res)
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/reply":
        tid = "".join(ch for ch in str(body.get("tid") or "") if ch.isdigit())
        pid = "".join(ch for ch in str(body.get("pid") or "") if ch.isdigit())
        raw_txt = str(body.get("text") or "").strip()
        if not tid or not raw_txt:
            handler._send_json(400, {"ok": False, "error": "缺少帖子 tid 或回复内容"})
            return True
        tb_cfg = tba.load_tieba_config(mh)
        tb_st = tba.load_tieba_state(mh)
        br = tc.read_breaker(mh)
        if br["tripped"]:
            handler._send_json(429, {"ok": False, "code": "COOLDOWN", "error": f"风控熔断冷却中（剩 {max(1, br['remaining_sec'] // 60)} 分）"})
            return True
        try:
            td = tc.read_thread(tid, pn=1, rn=5, sort_hot=False, with_floor=False, memory_home=mh)
            bar = str(td.get("kw") or "").strip().rstrip("吧")
            if bar not in (tb_cfg.get("whitelist_bars") or []):
                handler._send_json(403, {"ok": False, "error": f"拒绝回帖：p/{tid} 属于「{bar}吧」，不在白名单内"})
                return True
            ok_p, clean_txt, why_p = tba.clean_and_check_outgoing(raw_txt, cfg, max_len=280)
            if not ok_p:
                handler._send_json(400, {"ok": False, "error": f"安全拦截：{why_p}"})
                return True
            safe_imgs, warns = _collect_safe_images(body.get("images") or body.get("image"), str(body.get("meme") or ""), bridge_cfg=cfg, memory_home=mh)
            if pid and safe_imgs:
                warns.append("楼中楼不支持发图，已自动改为纯文字")
                safe_imgs = []
            dry_run = bool(tb_cfg.get("dry_run", True))
            if dry_run:
                tba._append_diary({
                    "bar": bar, "tid": tid, "title": str(td.get("title") or "")[:80],
                    "summary": f"观测站试跑回帖 {bar}吧 p/{tid}", "reply": clean_txt[:240], "inner_thought": "观测站手动试跑",
                    "status": "dry_run_ready(obs)", "sent": False,
                }, memory_home=mh)
                tb_st["recent_actions"].append({
                    "time": tba._bj_now_str(), "bar": bar, "tid": tid,
                    "title": str(td.get("title") or "")[:45], "status": "dry_run_ready(obs)", "draft": clean_txt[:80],
                })
                tba.save_tieba_state(tb_st, mh)
                handler._send_json(200, {
                    "ok": True, "dry_run": True, "sent": False, "bar": bar, "tid": tid,
                    "draft": clean_txt, "images": [Path(x).name for x in safe_imgs], "warnings": warns,
                    "message": "当前为试跑模式 (dry_run=True)，已记录试跑草稿未实发",
                })
                return True
            if not tc.has_credentials(mh):
                handler._send_json(400, {"ok": False, "error": "尚未绑定贴吧 BDUSS"})
                return True
            ok_l, why_l = tba._check_write_limits(tb_cfg, tb_st, bar=bar, kind="reply", round_written=0, ignore_interval=False)
            if not ok_l:
                handler._send_json(429, {"ok": False, "error": why_l})
                return True
            if pid:
                wr = tc.reply_sub(kw=bar, tid=tid, quote_id=pid, content=clean_txt, fid=str(td.get("fid") or ""), memory_home=mh)
            else:
                wr = tc.reply_floor(kw=bar, tid=tid, content=clean_txt, fid=str(td.get("fid") or ""), images=safe_imgs, memory_home=mh)
            tb_st["daily_replies"] = int(tb_st.get("daily_replies", 0)) + 1
            tb_st["last_write_ts"] = time.time()
            if tid not in tb_st["replied_tids"]:
                tb_st["replied_tids"].append(tid)
            tb_st["recent_actions"].append({
                "time": tba._bj_now_str(), "bar": bar, "tid": tid,
                "title": str(td.get("title") or "")[:45], "status": f"sent(obs, pid={wr.get('pid') or '-'})", "draft": clean_txt[:80],
            })
            tba.save_tieba_state(tb_st, mh)
            tba._append_diary({
                "bar": bar, "tid": tid, "title": str(td.get("title") or "")[:80],
                "summary": f"通过观测站在「{bar}吧」p/{tid} 实发回帖", "reply": clean_txt[:240], "inner_thought": "观测站直发",
                "status": f"sent(obs, pid={wr.get('pid') or '-'})", "sent": True,
            }, memory_home=mh)
            _make_dashboard_sync(mh)({"user_summary": f"在贴吧「{bar}吧」《{td.get('title', '')}》(p/{tid}) 发了回复", "bot_reply": clean_txt})
            handler._send_json(200, {
                "ok": True, "dry_run": False, "sent": True, "result": wr, "warnings": warns,
                "message": f"🚀 回帖已实发到 {bar}吧 p/{tid} (pid={wr.get('pid') or '-'})",
            })
        except tc.TiebaError as exc:
            handler._send_json(400, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/tieba/post":
        tb_cfg = tba.load_tieba_config(mh)
        tb_st = tba.load_tieba_state(mh)
        wl = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
        bar = str(body.get("bar") or wl[0]).strip().rstrip("吧")
        title = str(body.get("title") or "").strip()
        text = str(body.get("text") or "").strip()
        if bar not in wl:
            handler._send_json(403, {"ok": False, "error": f"「{bar}吧」不在白名单内"})
            return True
        br = tc.read_breaker(mh)
        if br["tripped"]:
            handler._send_json(429, {"ok": False, "code": "COOLDOWN", "error": f"风控熔断冷却中（剩 {max(1, br['remaining_sec'] // 60)} 分）"})
            return True
        safe_imgs, warns = _collect_safe_images(body.get("images") or body.get("image"), str(body.get("meme") or ""), bridge_cfg=cfg, memory_home=mh)
        ok_t, clean_t, why_t = tba.clean_and_check_outgoing(title, cfg, max_len=30)
        ok_c, clean_c, why_c = tba.clean_and_check_outgoing(text, cfg, max_len=1500)
        if not ok_t or len(clean_t) < 4:
            handler._send_json(400, {"ok": False, "error": f"标题未通过校验：{why_t or '至少 4 字'}"})
            return True
        min_c = 4 if safe_imgs else 8
        if not ok_c or len(clean_c) < min_c:
            handler._send_json(400, {"ok": False, "error": f"正文未通过校验：{why_c or f'至少 {min_c} 字'}"})
            return True
        dry_run = bool(tb_cfg.get("dry_run", True))
        if dry_run:
            tba._append_diary({
                "bar": bar, "tid": "", "title": clean_t[:80],
                "summary": f"观测站试跑新主贴 {bar}吧《{clean_t}》", "reply": clean_c[:240], "inner_thought": "观测站试跑发帖",
                "status": "dry_run_ready(obs)", "sent": False,
            }, memory_home=mh)
            handler._send_json(200, {
                "ok": True, "dry_run": True, "sent": False, "bar": bar, "title": clean_t, "content": clean_c,
                "images": [Path(x).name for x in safe_imgs], "warnings": warns,
                "message": "当前为试跑模式 (dry_run=True)，已存草稿未实发主贴",
            })
            return True
        if not tc.has_credentials(mh):
            handler._send_json(400, {"ok": False, "error": "尚未绑定贴吧 BDUSS"})
            return True
        ok_l, why_l = tba._check_write_limits(tb_cfg, tb_st, bar=bar, kind="thread", round_written=0, ignore_interval=False)
        if not ok_l:
            handler._send_json(429, {"ok": False, "error": why_l})
            return True
        try:
            wr = tc.create_thread(kw=bar, title=clean_t, content=clean_c, images=safe_imgs, memory_home=mh)
            tb_st["daily_threads"] = int(tb_st.get("daily_threads", 0)) + 1
            tb_st["last_write_ts"] = time.time()
            tb_st["recent_actions"].append({
                "time": tba._bj_now_str(), "bar": bar, "tid": str(wr.get("tid") or ""),
                "title": clean_t[:45], "status": "sent_thread(obs)", "draft": clean_c[:80],
            })
            tba.save_tieba_state(tb_st, mh)
            tba._append_diary({
                "bar": bar, "tid": str(wr.get("tid") or ""), "title": clean_t[:80],
                "summary": f"通过观测站在「{bar}吧」发了新主贴《{clean_t}》", "reply": clean_c[:240], "inner_thought": "观测站发新帖",
                "status": "sent_thread(obs)", "sent": True,
            }, memory_home=mh)
            _make_dashboard_sync(mh)({"user_summary": f"在贴吧「{bar}吧」发了新主贴《{clean_t}》", "bot_reply": clean_c})
            handler._send_json(200, {
                "ok": True, "dry_run": False, "sent": True, "result": wr, "warnings": warns,
                "message": f"🚀 新主贴已发布！{wr.get('url') or wr.get('tid')}",
            })
        except tc.TiebaError as exc:
            handler._send_json(400, {"ok": False, "code": exc.code, "error": str(exc)})
        except Exception as exc:
            handler._send_json(500, {"ok": False, "error": str(exc)})
        return True

    return False
