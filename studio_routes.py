#!/usr/bin/env python3
"""观察舱 v2 新增 API 路由：统一作品库 / 云端画室控制 / 创作任务队列。

由 dashboard_server.XiaoXiDashboardHandler 在 do_GET / do_POST 开头调用：
    if studio_routes.handle_get(self, path, qs): return
    if studio_routes.handle_post(self, path, body): return
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List

import media_library as ml
import studio_control as sc
import xiaoxi_qzone as qz
import xiaoxi_phone as xp
import xiaoxi_game_soul as xgs
import bili_account as ba
import bili_creator as bc
import bili_life_daemon as bld
import agy_sister_bridge as asb
import image_studio as ist
import plugin_mirror as pm
import studio_to_pet_skin as s2p
import base64
import time as _time
import uuid as _uuid

_IMG_STUDIO_JOBS: Dict[str, Dict[str, Any]] = {}
_IMG_STUDIO_JOBS_LOCK = threading.Lock()
_PM_JOBS: Dict[str, Dict[str, Any]] = {}
_PM_JOBS_LOCK = threading.Lock()


def _submit_pm_job(kind: str, label: str, fn: Any) -> Dict[str, Any]:
    jid = f"pmj_{_uuid.uuid4().hex[:8]}"
    rec: Dict[str, Any] = {
        "id": jid,
        "kind": kind,
        "label": label[:80],
        "status": "running",
        "startedAt": round(_time.time(), 2),
        "finishedAt": 0.0,
        "result": None,
        "error": "",
    }
    with _PM_JOBS_LOCK:
        _PM_JOBS[jid] = rec
        if len(_PM_JOBS) > 24:
            old_keys = sorted(_PM_JOBS.keys(), key=lambda k: _PM_JOBS[k]["startedAt"])[:-24]
            for ok in old_keys:
                _PM_JOBS.pop(ok, None)

    def _run() -> None:
        try:
            res = fn()
            with _PM_JOBS_LOCK:
                rec["result"] = res
                rec["status"] = "done" if (isinstance(res, dict) and res.get("ok")) else "failed"
                rec["error"] = "" if rec["status"] == "done" else str((res or {}).get("error") or "任务失败")
                rec["finishedAt"] = round(_time.time(), 2)
        except Exception as exc:
            with _PM_JOBS_LOCK:
                rec["status"] = "failed"
                rec["error"] = str(exc)[:240]
                rec["finishedAt"] = round(_time.time(), 2)

    threading.Thread(target=_run, daemon=True, name=f"pm-{jid}").start()
    return dict(rec)


def _submit_img_studio_job(kind: str, label: str, fn: Any, *, job_id: str = "") -> Dict[str, Any]:
    jid = str(job_id or "").strip() or f"isj_{_uuid.uuid4().hex[:8]}"
    rec: Dict[str, Any] = {
        "id": jid,
        "kind": kind,
        "label": label[:80],
        "status": "running",
        "startedAt": round(_time.time(), 2),
        "finishedAt": 0.0,
        "result": None,
        "error": "",
    }
    with _IMG_STUDIO_JOBS_LOCK:
        _IMG_STUDIO_JOBS[jid] = rec
        # 仅保留最近 20 个任务
        if len(_IMG_STUDIO_JOBS) > 20:
            old_keys = sorted(_IMG_STUDIO_JOBS.keys(), key=lambda k: _IMG_STUDIO_JOBS[k]["startedAt"])[:-20]
            for ok in old_keys:
                _IMG_STUDIO_JOBS.pop(ok, None)

    def _run() -> None:
        try:
            res = fn()
            with _IMG_STUDIO_JOBS_LOCK:
                rec["result"] = res
                if isinstance(res, dict) and res.get("cancelled"):
                    rec["status"] = "cancelled"
                    rec["error"] = str(res.get("error") or "任务已取消")
                elif isinstance(res, dict) and res.get("ok"):
                    rec["status"] = "done"
                    rec["error"] = ""
                else:
                    rec["status"] = "failed"
                    rec["error"] = str((res or {}).get("error") or "任务失败")
                rec["finishedAt"] = round(_time.time(), 2)
        except Exception as exc:
            with _IMG_STUDIO_JOBS_LOCK:
                rec["status"] = "failed"
                rec["error"] = str(exc)[:240]
                rec["finishedAt"] = round(_time.time(), 2)

    threading.Thread(target=_run, daemon=True, name=f"img-studio-{jid}").start()
    return dict(rec)

HERE = Path(__file__).resolve().parent
_LEGACY_IMPORT_DONE = threading.Event()


def _json(h: Any, status: int, obj: Any) -> None:
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    h.send_response(status)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(raw)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    if getattr(h, "command", "GET") != "HEAD":
        h.wfile.write(raw)


def _send_file(
    h: Any,
    path: Path,
    *,
    mime: str = "",
    download_name: str = "",
    cache: str = "public, max-age=604800",
    etag: bool = False,
) -> None:
    st = path.stat()
    size = st.st_size
    etag_val = f'W/"{size}-{st.st_mtime_ns}"' if etag else ""
    if etag_val:
        inm = str(h.headers.get("If-None-Match") or "").strip()
        if inm and (inm == etag_val or inm == "*" or etag_val in [x.strip() for x in inm.split(",")]):
            h.send_response(304)
            h.send_header("ETag", etag_val)
            h.send_header("Cache-Control", cache)
            h.send_header("X-Content-Type-Options", "nosniff")
            h.end_headers()
            return
    ctype = mime or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    base_ctype = ctype.split(";", 1)[0].strip().lower()
    rng = h.headers.get("Range") or ""
    m = re.match(r"bytes=(\d*)-(\d*)", rng)
    start, end = 0, size - 1
    partial = False
    if m and (m.group(1) or m.group(2)):
        partial = True
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else size - 1
        else:
            start = max(0, size - int(m.group(2)))
        end = min(end, size - 1)
        if start > end:
            h.send_response(416)
            h.send_header("Content-Range", f"bytes */{size}")
            h.send_header("X-Content-Type-Options", "nosniff")
            h.end_headers()
            return
    length = end - start + 1
    h.send_response(206 if partial else 200)
    h.send_header("Content-Type", ctype)
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Accept-Ranges", "bytes")
    h.send_header("Content-Length", str(length))
    h.send_header("Cache-Control", cache)
    if etag_val:
        h.send_header("ETag", etag_val)
    if partial:
        h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    is_safe_inline_media = (
        base_ctype.startswith(("image/", "audio/", "video/")) and base_ctype != "image/svg+xml"
    )
    if download_name:
        quoted = urllib.parse.quote(download_name)
        h.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
    elif not is_safe_inline_media:
        quoted = urllib.parse.quote(path.name)
        h.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
    h.end_headers()
    if getattr(h, "command", "GET") == "HEAD":
        return
    try:
        with path.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                h.wfile.write(chunk)
                remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass


def _lora_catalog() -> List[Dict[str, Any]]:
    try:
        from civitai_market import load_lora_catalog

        cat = load_lora_catalog()
    except Exception:
        cat = {}
    rows = []
    for fname, ent in (cat or {}).items():
        if not isinstance(ent, dict):
            continue
        rows.append(
            {
                "file": fname,
                "name": ent.get("name") or fname,
                "category": ent.get("category") or "",
                "triggers": ent.get("triggers") or [],
                "strength": ent.get("recommended_strength"),
                "notes": ent.get("notes") or "",
                "url": ent.get("url") or "",
                "size_mb": ent.get("size_mb"),
            }
        )
    rows.sort(key=lambda r: ({"character": 0, "style": 1, "quality": 2}.get(r["category"], 3), r["name"]))
    return rows


def _first(qs: Dict[str, List[str]], key: str, default: str = "") -> str:
    return (qs.get(key) or [default])[0]


def _safe_int(val: Any, default: int, *, lo: Any = None, hi: Any = None) -> int:
    if val in (None, ""):
        n = default
    else:
        try:
            n = int(val)
        except (TypeError, ValueError):
            n = default
    if lo is not None:
        n = max(int(lo), n)
    if hi is not None:
        n = min(int(hi), n)
    return n


def _parse_optional_int(val: Any) -> Any:
    """Return (ok, parsed_int_or_None). Empty/None returns (True, None)."""
    if val is None or str(val).strip() == "":
        return True, None
    try:
        return True, int(val)
    except (TypeError, ValueError):
        return False, None


def _url_origin(raw: str) -> Any:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        u = urllib.parse.urlsplit(s)
        scheme = (u.scheme or "").lower()
        host = (u.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            return None
        port = u.port or (443 if scheme == "https" else 80)
        return (scheme, host, port)
    except Exception:
        return None


def _is_safe_qzone_media_path(raw_path: str) -> bool:
    s = str(raw_path or "").strip()
    if not s or "\x00" in s or s.lower().startswith("file://"):
        return False
    try:
        cand = Path(s).resolve()
    except Exception:
        return False
    mh = qz._memory_home()
    allowed_roots = [
        (mh / sub).resolve()
        for sub in ("qzone_media", "image_studio", "gallery", "paintings", "memes_pack", "tmp_imgs")
    ] + [(HERE / "tmp_imgs").resolve()]
    for root in allowed_roots:
        try:
            cand.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def handle_get(h: Any, path: str, qs: Dict[str, List[str]]) -> bool:
    # 界面美术：若 Krea 2 生成的正式素材尚未就绪，自动回退到 fallback 素材（避免 404）
    m_ui = re.fullmatch(r"/assets/ui/([a-z_]+)\.png", path)
    if m_ui:
        ui_dir = HERE / "dashboard" / "assets" / "ui"
        name = m_ui.group(1)
        target = ui_dir / f"{name}.png"
        if not target.is_file():
            alias = {"state_sleep": "hero_comfy", "state_empty": "hero_gallery"}.get(name, name)
            target = ui_dir / "fallback" / f"{alias}.png"
        if target.is_file():
            _send_file(h, target, mime="image/png", cache="no-cache")
            return True
        return False

    if path in ("/ui.css", "/studio.js", "/plugin_mirror.js"):
        target = HERE / "dashboard" / path.lstrip("/")
        if target.is_file():
            ctype = "text/css; charset=utf-8" if path.endswith(".css") else "application/javascript; charset=utf-8"
            data = target.read_bytes()
            h.send_response(200)
            h.send_header("Content-Type", ctype)
            h.send_header("Content-Length", str(len(data)))
            h.send_header("Cache-Control", "no-store")
            h.end_headers()
            if getattr(h, "command", "GET") != "HEAD":
                h.wfile.write(data)
            return True
        return False

    if path == "/api/media/list":
        try:
            limit = int(_first(qs, "limit", "60"))
            offset = int(_first(qs, "offset", "0"))
        except ValueError:
            limit, offset = 60, 0
        res = ml.list_media(kind=_first(qs, "kind"), q=_first(qs, "q"), source=_first(qs, "source"), limit=limit, offset=offset)
        _json(h, 200, res)
        return True

    if path.startswith("/api/media/item/"):
        mid = urllib.parse.unquote(path[len("/api/media/item/"):])
        m = ml.get_media(mid)
        _json(h, 200 if m else 404, {"ok": bool(m), "item": m} if m else {"ok": False, "error": "作品不存在"})
        return True

    for prefix, mode in (("/api/media/file/", "file"), ("/api/media/download/", "download"), ("/api/media/thumb/", "thumb")):
        if path.startswith(prefix):
            mid = os.path.basename(urllib.parse.unquote(path[len(prefix):]))
            if mode == "thumb":
                p = ml.thumb_path(mid) or ml.media_file_path(mid)
                if not p:
                    h.send_error(404)
                    return True
                _send_file(h, p, cache="public, max-age=2592000")
                return True
            meta = ml.get_media(mid, full=False)
            p = ml.media_file_path(mid)
            if not p or not meta:
                h.send_error(404)
                return True
            dl_name = ""
            if mode == "download":
                title = re.sub(r"[\\/:*?\"<>|\s]+", "_", str(meta.get("title") or ""))[:40].strip("_")
                dl_name = f"{mid}{('_' + title) if title else ''}{p.suffix}"
            _send_file(h, p, mime=str(meta.get("mime") or ""), download_name=dl_name)
            return True

    if path.startswith("/api/painting/img-"):
        mid = Path(os.path.basename(urllib.parse.unquote(path[len("/api/painting/"):]))).stem
        p = ml.media_file_path(mid)
        if p:
            _send_file(h, p)
        else:
            h.send_error(404)
        return True

    if path == "/api/studio/status":
        st = sc.get_status(force=_first(qs, "force") == "1")
        _json(h, 200, st)
        return True

    if path == "/api/studio/jobs":
        _json(h, 200, {"ok": True, "jobs": sc.JOBS.list(limit=_safe_int(_first(qs, "limit", "20"), 20, lo=1, hi=200))})
        return True

    if path.startswith("/api/studio/job/"):
        jid = os.path.basename(path)
        j = sc.JOBS.get(jid)
        _json(h, 200 if j else 404, {"ok": bool(j), "job": j})
        return True

    if path == "/api/studio/loras":
        _json(h, 200, {"ok": True, "loras": _lora_catalog()})
        return True

    if path == "/api/qzone/overview":
        inc = _first(qs, "remote", "1") != "0"
        _json(h, 200, qz.get_qzone_overview(include_remote=inc))
        return True

    if path == "/api/qzone/detail":
        tid = _first(qs, "tid", "")
        res = qz.get_post_detail(tid)
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path.startswith("/api/qzone/media/"):
        fn = os.path.basename(urllib.parse.unquote(path[len("/api/qzone/media/"):]))
        p = qz._media_cache_dir() / fn
        if p.is_file():
            _send_file(h, p, cache="no-cache")
            return True
        h.send_error(404)
        return True

    if path == "/api/bili_life/overview":
        ref = _first(qs, "refresh", "0") in ("1", "true", "yes")
        act = _first(qs, "action", "")
        _json(h, 200, bld.get_bili_life_overview(refresh_account=ref, action_filter=act))
        return True

    if path.startswith("/api/bili_life/media/"):
        rel = urllib.parse.unquote(path[len("/api/bili_life/media/"):]).strip("/")
        parts = rel.split("/")
        if len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9_\-]{4,48}", parts[0]) and re.fullmatch(r"[A-Za-z0-9_\-.]{3,64}", parts[1]):
            root = bc._videos_output_dir().resolve()
            p = (root / parts[0] / parts[1]).resolve()
            if p.is_file() and root in p.parents:
                _send_file(h, p, cache="no-cache")
                return True
        h.send_error(404)
        return True

    if path == "/api/image-studio/overview":
        _json(h, 200, ist.get_overview())
        return True
    if path == "/api/image-studio/diagnose":
        _json(h, 200, ist.diagnose_studio())
        return True
    if path == "/api/image-studio/jobs":
        with _IMG_STUDIO_JOBS_LOCK:
            jobs = sorted(_IMG_STUDIO_JOBS.values(), key=lambda x: x["startedAt"], reverse=True)
        _json(h, 200, {"ok": True, "jobs": jobs})
        return True
    if path.startswith("/api/image-studio/cache/"):
        fname = urllib.parse.unquote(path[len("/api/image-studio/cache/"):])
        p = ist.resolve_cache_file(fname)
        if p is not None:
            _send_file(h, p, cache="public, max-age=3600", etag=True)
            return True
        h.send_error(404)
        return True
    if path.startswith("/api/image-studio/cos/"):
        rel = urllib.parse.unquote(path[len("/api/image-studio/cos/"):])
        p = ist.resolve_cos_file(rel)
        if p is not None:
            _send_file(h, p, cache="public, max-age=3600", etag=True)
            return True
        h.send_error(404)
        return True
    if path.startswith("/api/image-studio/asset/"):
        rel = urllib.parse.unquote(path[len("/api/image-studio/asset/"):])
        parts = [p for p in rel.split("/") if p]
        if len(parts) == 3:
            p = ist.resolve_asset_file(parts[0], parts[1], parts[2])
            if p is not None:
                _send_file(h, p, cache="no-cache", etag=True)
                return True
        h.send_error(404)
        return True
    if path.startswith("/api/image-studio/thumb/"):
        rel = urllib.parse.unquote(path[len("/api/image-studio/thumb/"):])
        parts = [p for p in rel.split("/") if p]
        if len(parts) == 3:
            p = ist.resolve_asset_thumb(parts[0], parts[1], parts[2])
            if p is not None:
                mime_s = "image/webp" if p.suffix.lower() == ".webp" else ""
                _send_file(h, p, mime=mime_s, cache="public, max-age=3600", etag=True)
                return True
        h.send_error(404)
        return True
    if path.startswith("/api/image-studio/output/"):
        rel = urllib.parse.unquote(path[len("/api/image-studio/output/"):])
        p = ist.resolve_output_file(rel)
        if p is not None:
            _send_file(h, p, cache="public, max-age=86400")
            return True
        h.send_error(404)
        return True

    if path == "/api/plugin-mirror/status":
        _json(h, 200, pm.get_status())
        return True
    if path == "/api/plugin-mirror/jobs":
        with _PM_JOBS_LOCK:
            jobs = sorted(_PM_JOBS.values(), key=lambda x: x["startedAt"], reverse=True)
        _json(h, 200, {"ok": True, "jobs": jobs})
        return True
    if path == "/api/plugin-mirror/list":
        res = pm.query_plugins(
            source=_first(qs, "source", "all"),
            q=_first(qs, "q", ""),
            category=_first(qs, "category", ""),
            tag=_first(qs, "tag", ""),
            sort=_first(qs, "sort", "updated"),
            only_new=_first(qs, "only_new", "0") in ("1", "true", "yes"),
            has_image=_first(qs, "has_image", "0") in ("1", "true", "yes"),
            only_handoff=_first(qs, "only_handoff", "0") in ("1", "true", "yes"),
            only_favorite=_first(qs, "only_favorite", "0") in ("1", "true", "yes"),
            page=_safe_int(_first(qs, "page", "1"), 1, lo=1, hi=5000),
            page_size=_safe_int(_first(qs, "page_size", "36"), 36, lo=12, hi=80),
        )
        _json(h, 200, res)
        return True
    if path == "/api/plugin-mirror/detail":
        pid = _first(qs, "id", "").strip()
        if not pid:
            _json(h, 400, {"ok": False, "error": "缺少插件 id"})
            return True
        force = _first(qs, "force", "0") in ("1", "true", "yes")
        res = pm.get_plugin_detail(pid, force=force)
        _json(h, 200 if res.get("ok") else 404, res)
        return True
    if path == "/api/plugin-mirror/media":
        raw_u = _first(qs, "u", "").strip()
        thumb = _first(qs, "thumb", "0") in ("1", "true", "yes")
        p = pm.resolve_cached_media(raw_u, thumb=thumb) if raw_u else None
        if p is not None and p.is_file():
            mime_s = "image/webp" if p.suffix.lower() == ".webp" else ""
            _send_file(h, p, mime=mime_s, cache="public, max-age=86400", etag=True)
            return True
        h.send_error(404)
        return True
    if path == "/api/plugin-mirror/favorites":
        _json(h, 200, {"ok": True, "items": pm.list_favorites()})
        return True
    if path == "/api/plugin-mirror/handoffs":
        _json(h, 200, {"ok": True, "items": pm.list_handoffs()})
        return True

    if path == "/api/agy_chat/overview":
        try:
            lim = max(10, min(200, int(_first(qs, "limit", "80"))))
        except ValueError:
            lim = 80
        _json(h, 200, asb.get_overview(limit=lim))
        return True

    if path == "/api/agy_chat/file":
        raw_p = _first(qs, "path", "")
        safe_p = asb.resolve_safe_attachment(raw_p)
        if safe_p is not None:
            _send_file(h, safe_p, cache="no-cache")
            return True
        h.send_error(404)
        return True

    if path == "/api/phone/status":
        do_probe = _first(qs, "probe", "1") not in ("0", "false", "no")
        _json(h, 200, xp.get_runtime_status(probe=do_probe))
        return True
    if path == "/api/phone/apps":
        res = xp.list_installed_apps()
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/phone/journal":
        _json(h, 200, {"ok": True, "journal": xp.load_phone_journal()})
        return True
    if path == "/api/phone/game_souls":
        _json(h, 200, {"ok": True, "games": xgs.list_game_souls()})
        return True
    if path.startswith("/api/phone/snap/"):
        fname = os.path.basename(urllib.parse.unquote(path[len("/api/phone/snap/"):]))
        p = xp.get_snaps_dir() / fname
        if fname and p.is_file():
            _send_file(h, p, cache="no-cache")
            return True
        h.send_error(404)
        return True

    return False


def handle_post(h: Any, path: str, body: Dict[str, Any]) -> bool:
    if path == "/api/media/reveal":
        res = ml.reveal_in_explorer(str(body.get("id") or ""), kind=str(body.get("kind") or ""))
        _json(h, 200 if res.get("ok") else 404, res)
        return True
    if path == "/api/media/delete":
        res = ml.delete_media(str(body.get("id") or ""))
        _json(h, 200 if res.get("ok") else 404, res)
        return True
    if path == "/api/media/sync_comfy":
        res = sc.sync_comfy_outputs(max_files=_safe_int(body.get("max"), 60, lo=1, hi=400))
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/studio/start":
        res = sc.start_async(
            prefer=str(body.get("prefer") or "auto"),
            with_tunnel=bool(body.get("tunnel", True)),
            gpu=str(body.get("gpu") or ""),
            with_video=bool(body.get("with_video", False)),
            backend=str(body.get("backend") or ""),
        )
        _json(h, 200 if res.get("ok") else 409, res)
        return True
    if path == "/api/studio/load_video":
        res = sc.load_video_async()
        _json(h, 200 if res.get("ok") else 409, res)
        return True
    if path == "/api/studio/config":
        res = sc.set_config(backend=str(body.get("backend") or ""), gpu=str(body.get("gpu") or ""))
        _json(h, 200, res)
        return True
    if path == "/api/studio/stop":
        res = sc.stop_async()
        _json(h, 200 if res.get("ok") else 409, res)
        return True
    if path == "/api/studio/tunnel":
        res = sc.connect_tunnel_async()
        _json(h, 200 if res.get("ok") else 409, res)
        return True
    if path == "/api/studio/idle":
        ok_m, mins = _parse_optional_int(body.get("minutes"))
        if not ok_m:
            _json(h, 400, {"ok": False, "error": "minutes 必须是整数"})
            return True
        res = sc.set_idle_minutes(mins if mins is not None else 8)
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/studio/seed_workflows":
        st = sc.get_status(force=True)
        if st["vm"].get("status") != "RUNNING":
            _json(h, 400, {"ok": False, "error": "实例未运行"})
        else:
            _json(h, 200, sc.seed_workflows(str(st["vm"].get("nat_ip") or "")))
        return True

    if path == "/api/create/image":
        prompt = str(body.get("prompt") or "").strip()
        if not prompt and not str(body.get("editorial_motif") or "").strip():
            _json(h, 400, {"ok": False, "error": "请先写下画面描述"})
            return True
        res = sc.JOBS.submit("image", body, label="生图")
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/create/video":
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            _json(h, 400, {"ok": False, "error": "请先写下视频动作与镜头描述"})
            return True
        res = sc.JOBS.submit("video", body, label="生视频")
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/qzone/settings":
        _json(h, 200, qz.update_settings(body))
        return True
    if path == "/api/qzone/prepare_image":
        res = qz.prepare_image_asset(
            str(body.get("source") or "gallery"),
            media_id=str(body.get("media_id") or ""),
            draw_prompt=str(body.get("draw_prompt") or ""),
            draw_mode=str(body.get("draw_mode") or "self"),
            draw_backend=str(body.get("draw_backend") or "auto"),
            meme_query=str(body.get("meme_query") or ""),
            meme_tpl=str(body.get("meme_tpl") or "举牌"),
            meme_text=str(body.get("meme_text") or ""),
        )
        if res.get("ok") and res.get("path"):
            p = Path(str(res["path"]))
            if res.get("media_id"):
                res["preview_url"] = f"/api/media/file/{res['media_id']}"
            elif p.parent.resolve() == qz._media_cache_dir().resolve():
                res["preview_url"] = f"/api/qzone/media/{p.name}"
            else:
                try:
                    dest = qz._media_cache_dir() / f"prev_{p.name}"
                    if not dest.is_file():
                        dest.write_bytes(p.read_bytes())
                    res["preview_url"] = f"/api/qzone/media/{dest.name}"
                except Exception:
                    res["preview_url"] = ""
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/compose_caption":
        img_p = str(body.get("image_path") or "").strip()
        mid = str(body.get("media_id") or "").strip()
        if img_p and not _is_safe_qzone_media_path(img_p):
            _json(h, 400, {"ok": False, "error": "非法配图路径：仅允许使用安全媒体目录或 media_id"})
            return True
        if not img_p and mid:
            mp = ml.media_file_path(mid)
            if mp:
                img_p = str(mp)
        res = qz.compose_caption_for_image(
            img_p,
            user_hint=str(body.get("hint") or ""),
            topic_hint=str(body.get("topic_hint") or ""),
        )
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/auto_compose":
        pub_now = bool(body.get("publish", False))
        src = str(body.get("source") or "auto")
        hint = str(body.get("hint") or "")
        if pub_now:
            res = qz.maybe_auto_post(force=True, preferred_source=src, user_hint=hint)
        else:
            res = qz.compose_autonomous_post(preferred_source=src, user_hint=hint)
            if res.get("ok") and res.get("images"):
                p = Path(str(res["images"][0]))
                if res.get("media_id"):
                    res["preview_url"] = f"/api/media/file/{res['media_id']}"
                elif p.is_file():
                    if p.parent.resolve() == qz._media_cache_dir().resolve():
                        res["preview_url"] = f"/api/qzone/media/{p.name}"
                    else:
                        try:
                            dest = qz._media_cache_dir() / f"prev_{p.name}"
                            if not dest.is_file():
                                dest.write_bytes(p.read_bytes())
                            res["preview_url"] = f"/api/qzone/media/{dest.name}"
                        except Exception:
                            res["preview_url"] = ""
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/publish":
        content = str(body.get("content") or "").strip()
        imgs = body.get("images") if isinstance(body.get("images"), list) else []
        for raw_img in imgs:
            if not _is_safe_qzone_media_path(str(raw_img or "")):
                _json(h, 400, {"ok": False, "error": "非法配图路径：仅允许使用安全媒体目录或 media_id"})
                return True
        mid = str(body.get("media_id") or "").strip()
        if mid and not imgs:
            mp = ml.media_file_path(mid)
            if mp:
                imgs = [str(mp)]
        as_draft = bool(body.get("as_draft", False))
        if as_draft:
            res = qz.create_draft(
                content,
                images=imgs,
                image_source=str(body.get("image_source") or ""),
                image_label=str(body.get("image_label") or ""),
                media_id=mid,
                topic=str(body.get("topic") or ""),
                trigger="dashboard_draft",
            )
        else:
            ok_r, right_int = _parse_optional_int(body.get("ugc_right"))
            if not ok_r:
                _json(h, 400, {"ok": False, "error": "ugc_right 必须是整数"})
                return True
            res = qz.publish_post(
                content,
                images=imgs,
                ugc_right=right_int,
                mode=str(body.get("mode") or ""),
                image_source=str(body.get("image_source") or ""),
                media_id=mid,
                topic=str(body.get("topic") or ""),
                trigger="dashboard",
            )
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/draft/approve":
        ok_r, right_int = _parse_optional_int(body.get("ugc_right"))
        if not ok_r:
            _json(h, 400, {"ok": False, "error": "ugc_right 必须是整数"})
            return True
        res = qz.approve_draft(
            str(body.get("id") or ""),
            content_override=str(body.get("content") or ""),
            ugc_right=right_int,
            mode=str(body.get("mode") or ""),
        )
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/draft/discard":
        res = qz.discard_draft(str(body.get("id") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/post/right":
        ok_r, right_int = _parse_optional_int(body.get("ugc_right"))
        if not ok_r:
            _json(h, 400, {"ok": False, "error": "ugc_right 必须是整数"})
            return True
        res = qz.update_post_right(str(body.get("tid") or ""), right_int if right_int is not None else 16)
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/post/delete":
        res = qz.delete_post(str(body.get("tid") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/post/comment":
        res = qz.comment_post(str(body.get("tid") or ""), str(body.get("content") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/qzone/poll_comments":
        res = qz.poll_and_reply_master_comments()
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/bili_life/qr/start":
        res = ba.start_qr_login()
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/bili_life/qr/poll":
        res = ba.poll_qr_login(str(body.get("session_id") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/bili_life/logout":
        _json(h, 200, ba.logout_account())
        return True
    if path == "/api/bili_life/settings":
        _json(h, 200, ba.update_settings(body if isinstance(body, dict) else {}))
        return True
    if path == "/api/bili_life/clear_risk":
        _json(h, 200, ba.clear_risk_pause())
        return True
    if path == "/api/bili_life/trigger":
        act = str(body.get("action") or "").strip().lower()
        hint = str(body.get("hint") or "").strip()
        if act not in ("browse", "reply_poll", "dynamic", "create_video"):
            _json(h, 400, {"ok": False, "error": f"不支持的动作: {act}"})
            return True
        busy_now = bld._get_busy()
        if busy_now:
            _json(h, 409, {"ok": False, "error": f"小汐正在忙（{busy_now}），请稍候"})
            return True
        if act in ("browse", "reply_poll", "dynamic") and ba.get_credential(auto_refresh=False) is None:
            _json(h, 400, {"ok": False, "error": "请先扫码登录小汐的 B 站小号"})
            return True
        if bool(body.get("sync", False)):
            if act == "browse":
                res = bld.run_browse_cycle(force=True)
            elif act == "reply_poll":
                res = bld.run_reply_poll_cycle(force=True)
            elif act == "dynamic":
                res = bld.run_dynamic_cycle(force=True, hint=hint)
            else:
                res = bld.run_video_create_cycle(force=True, topic_hint=hint)
            _json(h, 200 if res.get("ok") else 400, res)
            return True

        def _bg_bili_trigger(action_name: str = act, hint_txt: str = hint) -> None:
            try:
                if action_name == "browse":
                    bld.run_browse_cycle(force=True)
                elif action_name == "reply_poll":
                    bld.run_reply_poll_cycle(force=True)
                elif action_name == "dynamic":
                    bld.run_dynamic_cycle(force=True, hint=hint_txt)
                elif action_name == "create_video":
                    bld.run_video_create_cycle(force=True, topic_hint=hint_txt)
            except Exception as exc:
                ba.record_shadow_event("error", title=f"手动触发 {action_name} 异常", detail=str(exc)[:220], ok=False)

        threading.Thread(target=_bg_bili_trigger, daemon=True, name=f"bili-life-{act}").start()
        _json(h, 200, {"ok": True, "started": True, "action": act})
        return True
    if path == "/api/bili_life/video/approve":
        raw_tags = body.get("tags")
        if isinstance(raw_tags, str):
            tags_list = [t.strip() for t in re.split(r"[,，、\s]+", raw_tags) if t.strip()]
        elif isinstance(raw_tags, list):
            tags_list = [str(t).strip() for t in raw_tags if str(t).strip()]
        else:
            tags_list = None
        ok_tid, tid_int = _parse_optional_int(body.get("tid"))
        if not ok_tid:
            _json(h, 400, {"ok": False, "error": "tid 必须是整数"})
            return True
        res = bc.approve_and_upload_shadow_video(
            str(body.get("id") or ""),
            title=str(body.get("title") or ""),
            desc=str(body.get("desc") or ""),
            tags=tags_list,
            tid=tid_int,
        )
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/bili_life/video/reject":
        res = bc.reject_shadow_video(
            str(body.get("id") or ""),
            reason=str(body.get("reason") or "B站审核退回：部分画面或字幕规范有待微调"),
        )
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/bili_life/video/delete":
        res = bc.delete_shadow_video(str(body.get("id") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/agy_chat/send":
        txt = str(body.get("text") or "").strip()
        if not txt:
            _json(h, 400, {"ok": False, "error": "消息内容不能为空"})
            return True
        target = str(body.get("target") or "both").strip().lower()
        if target not in ("both", "xiaoxi", "agy"):
            target = "both"
        rec = asb.append_message(
            "master",
            txt,
            kind="chat",
            meta={"source": "dashboard", "target": target},
            reset_hops=True,
            mark_sender_read=False,
        )
        _json(h, 200, {"ok": True, "message": rec})
        return True

    if path == "/api/agy_chat/settings":
        st = asb.update_settings(body if isinstance(body, dict) else {})
        _json(h, 200, {"ok": True, "state": st})
        return True

    if path == "/api/phone/screenshot":
        res = xp.take_phone_screenshot(force_mode=str(body.get("mode") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/phone/action":
        res = xp.run_manual_action(str(body.get("action") or ""), body)
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/phone/task":
        task_txt = str(body.get("task") or "").strip()
        if not task_txt:
            _json(h, 400, {"ok": False, "error": "请先输入手机任务说明"})
            return True
        ok_ms, ms_val = _parse_optional_int(body.get("max_steps"))
        if not ok_ms:
            _json(h, 400, {"ok": False, "error": "max_steps 必须是整数"})
            return True
        ms = ms_val if (ms_val and ms_val > 0) else None
        res = xp.start_phone_task_async(task_txt, max_steps=ms, force_mode=str(body.get("mode") or ""))
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/phone/stop":
        _json(h, 200, xp.stop_phone_task(origin="dashboard"))
        return True
    if path == "/api/phone/pause":
        import xiaoxi_game_bus as xgb

        _json(h, 200, xgb.send_game_control_cmd("pause", origin="dashboard"))
        return True
    if path == "/api/phone/resume":
        import xiaoxi_game_bus as xgb

        _json(h, 200, xgb.send_game_control_cmd("resume", origin="dashboard"))
        return True
    if path == "/api/phone/config":
        xp.save_phone_cfg(body if isinstance(body, dict) else {})
        _json(h, 200, xp.get_runtime_status(probe=True))
        return True
    if path == "/api/phone/autonomous/play_now":
        pcfg = xp.get_phone_cfg()
        wl = (pcfg.get("autonomous") or {}).get("whitelist_apps") or []
        if not wl:
            _json(h, 400, {"ok": False, "error": "自主玩手机白名单为空，请先扫描或添加一个允许她打开的 App"})
            return True
        drv, info = xp.resolve_active_driver()
        if drv is None:
            _json(h, 400, {"ok": False, "error": info.get("error") or "手机当前离线"})
            return True
        res = xp.request_play_now_signal(
            goal_hint=str(body.get("goal_hint") or ""),
            app_package=str(body.get("app_package") or ""),
        )
        res["transport"] = drv.transport
        res["device_label"] = drv.device_label
        _json(h, 200, res)
        return True
    if path == "/api/phone/game_research":
        gname = str(body.get("game_name") or "学园偶像大师").strip()
        q = str(body.get("query") or "").strip()
        pkg = str(body.get("package") or "").strip()
        res = xgs.research_game_guide(gname, q, package=pkg)
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/phone/mumu/launch":
        import xiaoxi_mumu_fast as xmf

        pcfg = xp.get_phone_cfg()
        ok_inst, inst_val = _parse_optional_int(body.get("instance_id", pcfg.get("mumu_instance_id", 0)))
        if not ok_inst:
            _json(h, 400, {"ok": False, "error": "instance_id 必须是整数"})
            return True
        inst_id = max(0, inst_val or 0)
        info = xmf.find_mumu_installation(str(pcfg.get("mumu_path") or ""))
        res = xmf.launch_mumu_instance(info, inst_id)
        _json(h, 200 if res.get("ok") else 400, res)
        return True
    if path == "/api/phone/maa/run":
        import xiaoxi_game_bus as xgb
        import xiaoxi_maa_bridge as xmaa

        kind = str(body.get("task_kind") or "daily_all").strip()
        lease = xgb.get_device_lease()
        if xmaa._MAA_STATE.get("running") or lease is not None:
            holder = str((lease or {}).get("label") or (lease or {}).get("engine") or xmaa._MAA_STATE.get("label", ""))
            _json(h, 400, {"ok": False, "error": f"MuMu 12 当前正被占用中：{holder}（请先点急停再启动 MaaGakumasu）"})
            return True
        raw_mopts = body.get("maa_options")
        if isinstance(raw_mopts, str):
            raw_mopts = xmaa.parse_maa_options_text(raw_mopts)
        elif not isinstance(raw_mopts, dict):
            raw_mopts = None
        threading.Thread(
            target=xmaa.run_maa_preset,
            kwargs={
                "task_kind": kind,
                "resource_sub": str(body.get("resource_sub") or "zh_CN"),
                "maa_options": raw_mopts,
                "use_agent": bool(body.get("use_agent", True)),
            },
            daemon=True,
            name="xiaoxi-maa-run",
        ).start()
        _json(h, 200, {"ok": True, "started": True, "task_kind": kind})
        return True
    if path == "/api/image-studio/preview":
        prompt_s = str(body.get("prompt") or "").strip() or "小汐日常随手自拍"
        plan = ist.compose_shot(
            prompt_s,
            characters=body.get("characters") or None,
            outfit=str(body.get("outfit") or ""),
            hair=str(body.get("hair") or ""),
            shoe=str(body.get("shoe") or ""),
            pose_asset=str(body.get("pose_asset") or body.get("poseAsset") or ""),
            scene=str(body.get("scene") or ""),
            props=body.get("props") or None,
            situation=str(body.get("situation") or ""),
            expression=str(body.get("expression") or ""),
            pose=str(body.get("pose") or ""),
            shot=str(body.get("shot") or ""),
            light=str(body.get("light") or ""),
            aspect=str(body.get("aspect") or ""),
            style_profile=str(body.get("style_profile") or ""),
            follow_pet_dress=body.get("follow_pet_dress") if "follow_pet_dress" in body else None,
            use_continuity=body.get("use_continuity") if "use_continuity" in body else None,
            scene_only=bool(body.get("scene_only") or body.get("sceneOnly")),
            head_only=body.get("head_only") if "head_only" in body else (body.get("headOnly") if "headOnly" in body else None),
            duo_collage=body.get("duo_collage") if "duo_collage" in body else (body.get("duoCollage") if "duoCollage" in body else None),
            remove_hat=bool(body.get("remove_hat") or body.get("removeHat")),
            remove_outer=bool(body.get("remove_outer") or body.get("removeOuter")),
            resolution=str(body.get("resolution") or ""),
            input_fidelity=str(body.get("input_fidelity") or body.get("inputFidelity") or ""),
            background=str(body.get("background") or ""),
            output_format=str(body.get("output_format") or body.get("outputFormat") or ""),
            source="ui",
        )
        pf = ist.preflight_check(
            prompt_s,
            plan=plan,
            source="ui",
            enforce_policy=False,
            pose_asset=str(body.get("pose_asset") or body.get("poseAsset") or ""),
            scene_only=bool(plan.get("sceneOnly")),
        )
        for r in plan.get("refs") or []:
            k = r.get("kind")
            if k == "entry":
                r["url"] = f"/api/image-studio/asset/{r['category']}/{r['id']}/{r['file']}"
                r["thumbUrl"] = f"/api/image-studio/thumb/{r['category']}/{r['id']}/{r['file']}"
            elif k in ("collage", "headcrop"):
                r["url"] = f"/api/image-studio/cache/{urllib.parse.quote(str(r.get('file') or ''))}"
                r["thumbUrl"] = r["url"]
            r.pop("path", None)
        plan.pop("duoCollagePair", None)
        _json(h, 200, {"ok": True, "preflight": pf, **plan})
        return True

    if path == "/api/image-studio/generate":
        prompt_s = str(body.get("prompt") or "").strip()
        if not prompt_s:
            _json(h, 400, {"ok": False, "error": "请先输入画面描述"})
            return True
        gen_kwargs = dict(
            characters=body.get("characters") or None,
            outfit=str(body.get("outfit") or ""),
            hair=str(body.get("hair") or ""),
            shoe=str(body.get("shoe") or ""),
            pose_asset=str(body.get("pose_asset") or body.get("poseAsset") or ""),
            scene=str(body.get("scene") or ""),
            props=body.get("props") or None,
            situation=str(body.get("situation") or ""),
            expression=str(body.get("expression") or ""),
            pose=str(body.get("pose") or ""),
            shot=str(body.get("shot") or ""),
            light=str(body.get("light") or ""),
            aspect=str(body.get("aspect") or ""),
            style_profile=str(body.get("style_profile") or ""),
            caption=str(body.get("caption") or ""),
            follow_pet_dress=body.get("follow_pet_dress") if "follow_pet_dress" in body else None,
            use_continuity=body.get("use_continuity") if "use_continuity" in body else None,
            scene_only=bool(body.get("scene_only") or body.get("sceneOnly")),
            head_only=body.get("head_only") if "head_only" in body else (body.get("headOnly") if "headOnly" in body else None),
            duo_collage=body.get("duo_collage") if "duo_collage" in body else (body.get("duoCollage") if "duoCollage" in body else None),
            remove_hat=bool(body.get("remove_hat") or body.get("removeHat")),
            remove_outer=bool(body.get("remove_outer") or body.get("removeOuter")),
            resolution=str(body.get("resolution") or ""),
            input_fidelity=str(body.get("input_fidelity") or body.get("inputFidelity") or ""),
            background=str(body.get("background") or ""),
            output_format=str(body.get("output_format") or body.get("outputFormat") or ""),
            allow_duplicate=bool(body.get("allow_duplicate") or body.get("allowDuplicate")),
            source="ui",
            enforce_policy=False,
        )
        plan_pf = ist.compose_shot(
            prompt_s,
            **{k: v for k, v in gen_kwargs.items() if k not in ("caption", "allow_duplicate", "enforce_policy", "source")},
        )
        pf = ist.preflight_check(
            prompt_s,
            plan=plan_pf,
            source="ui",
            enforce_policy=False,
            pose_asset=gen_kwargs["pose_asset"],
            scene_only=bool(plan_pf.get("sceneOnly")),
        )
        if not pf.get("ok"):
            _json(h, 400, {"ok": False, "error": pf.get("error") or "预检未通过", "preflight": pf})
            return True
        jid = ist._rand_id("img")
        cancel_ev = ist.register_cancel_event(jid)
        job = _submit_img_studio_job(
            "generate",
            prompt_s[:36],
            lambda: ist.generate_image(prompt_s, job_id=jid, cancel_event=cancel_ev, **gen_kwargs),
            job_id=jid,
        )
        _json(h, 200, {"ok": True, "job": job, "preflight": pf})
        return True

    if path == "/api/image-studio/cancel":
        jid = str(body.get("jobId") or body.get("id") or "").strip()
        res = ist.cancel_generation(jid)
        _json(h, 200, res)
        return True

    if path == "/api/image-studio/resend":
        jid = str(body.get("jobId") or body.get("id") or "").strip()
        target_uin = body.get("targetUin") or body.get("userId")
        group_id = body.get("groupId")
        note_s = str(body.get("note") or "").strip()[:120]
        res = ist.resend_history_image(
            jid,
            target_uin=int(target_uin) if str(target_uin or "").isdigit() else None,
            group_id=int(group_id) if str(group_id or "").isdigit() else None,
            note_text=note_s,
        )
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/image-studio/visual-state/reset":
        _json(h, 200, ist.reset_visual_state())
        return True

    if path == "/api/image-studio/cosplay/search":
        q = str(body.get("query") or "").strip()
        if not q:
            _json(h, 400, {"ok": False, "error": "请输入想 Cosplay 的角色名"})
            return True
        extra_desc = str(body.get("extraDesc") or "").strip()
        style_p = str(body.get("styleProfile") or body.get("style_profile") or "").strip()
        chars = body.get("characters") or None

        def _do_cos_search() -> Dict[str, Any]:
            r = ist.start_cosplay_session("ui_studio", q, extra_desc=extra_desc, style_profile=style_p, characters=chars, limit=5)
            if r.get("ok") and isinstance(r.get("session"), dict):
                sid = r["session"].get("sessionId") or ""
                for c in r["session"].get("candidates") or []:
                    c["url"] = f"/api/image-studio/cos/{urllib.parse.quote(sid)}/{urllib.parse.quote(str(c.get('file') or ''))}"
                    c.pop("path", None)
            return r

        job = _submit_img_studio_job("cosplay_search", f"搜Cos参考·{q[:24]}", _do_cos_search)
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/cosplay/shoot":
        cidx = _safe_int(body.get("candidateIndex"), 0, lo=0, hi=7)
        extra_desc = str(body.get("extraDesc") or "").strip()
        jid = ist._rand_id("img")
        cancel_ev = ist.register_cancel_event(jid)
        job = _submit_img_studio_job(
            "generate",
            f"Cosplay自拍·候选#{cidx + 1}",
            lambda: ist.confirm_cosplay_session(
                "ui_studio",
                candidate_index=cidx,
                extra_desc=extra_desc,
                job_id=jid,
                cancel_event=cancel_ev,
                source="ui",
                enforce_policy=False,
            ),
            job_id=jid,
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/analyze-assets":
        imgs = body.get("images") or []
        if isinstance(imgs, str):
            imgs = [imgs]
        elif not isinstance(imgs, list):
            imgs = []
        if not imgs:
            _json(h, 400, {"ok": False, "error": "请至少上传 1 张参考图（最多 4 张）"})
            return True
        clean_imgs: List[str] = []
        for raw_src in imgs[:4]:
            src_s = str(raw_src or "").strip()
            src_low = src_s.lower()
            if not (src_low.startswith("data:image/") or src_low.startswith("https://")):
                _json(h, 400, {"ok": False, "error": "仅允许上传图片（data:image/...）或 https:// 网图链接，禁止本地文件路径"})
                return True
            clean_imgs.append(src_s)
        raw_types = body.get("types") or ["outfits"]
        if isinstance(raw_types, str):
            raw_types = [x.strip() for x in raw_types.split(",") if x.strip()]
        types_clean = [t for t in raw_types if t in ist.ANALYZABLE_CATEGORIES] or ["outfits"]
        p_idx = _safe_int(body.get("primaryIndex"), 0, lo=0, hi=max(0, len(clean_imgs) - 1))
        user_hint = str(body.get("userHint") or body.get("hint") or "").strip()[:400]
        job = _submit_img_studio_job(
            "analyze_assets",
            f"免费解析·{','.join(ist.CATEGORY_LABELS.get(t, t) for t in types_clean)}",
            lambda: ist.analyze_reference_assets(
                clean_imgs,
                types=types_clean,
                primary_index=p_idx,
                user_hint=user_hint,
                allow_local=False,
            ),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/commit-assets":
        staging_id = str(body.get("stagingId") or "").strip()
        if not re.fullmatch(r"stg-[0-9]{8}-[0-9]{6}-[a-z0-9]{4}", staging_id):
            _json(h, 400, {"ok": False, "error": "无效的暂存解析编号 (stagingId)"})
            return True
        selected_assets = body.get("selectedAssets")
        if not isinstance(selected_assets, dict) or not selected_assets:
            _json(h, 400, {"ok": False, "error": "请至少勾选一个要入库的素材类别"})
            return True
        gen_imgs = bool(body.get("generateImages", True))
        enabled_labels = [
            ist.CATEGORY_LABELS.get(k, k)
            for k in ist.ANALYZABLE_CATEGORIES
            if isinstance(selected_assets.get(k), dict) and selected_assets[k].get("enabled", True) is not False
        ]
        if not enabled_labels:
            _json(h, 400, {"ok": False, "error": "请至少勾选一个要入库的素材类别"})
            return True
        job = _submit_img_studio_job(
            "commit_assets",
            f"{'生成入库' if gen_imgs else '保存档案'}·{'+'.join(enabled_labels)}",
            lambda: ist.commit_analyzed_assets(
                staging_id,
                selected_assets,
                generate_images=gen_imgs,
                keep_source_backup=True,
            ),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/import-outfit":
        imgs = body.get("images") or []
        if isinstance(imgs, str):
            imgs = [imgs]
        elif not isinstance(imgs, list):
            imgs = []
        img_url = str(body.get("imageUrl") or "").strip()
        data_url = str(body.get("dataUrl") or "").strip()
        if data_url:
            imgs = list(imgs) + [data_url]
        if img_url:
            imgs = list(imgs) + [img_url]
        if not imgs:
            _json(h, 400, {"ok": False, "error": "请上传一张衣服图片或粘贴网图链接"})
            return True
        clean_imgs: List[str] = []
        for raw_src in imgs:
            src_s = str(raw_src or "").strip()
            src_low = src_s.lower()
            if not (src_low.startswith("data:image/") or src_low.startswith("https://")):
                _json(h, 400, {"ok": False, "error": "仅允许上传图片（data:image/...）或 https:// 网图链接，禁止本地文件路径"})
                return True
            clean_imgs.append(src_s)
        o_name = str(body.get("name") or "").strip()
        o_desc = str(body.get("description") or "").strip()
        o_aliases = body.get("aliases") or ""
        o_tags = body.get("tags") or ""
        auto_desc = bool(body.get("autoDescribe", True))
        job = _submit_img_studio_job(
            "sheet",
            f"传图入柜·{o_name or '自动识别'}",
            lambda: ist.import_outfit_from_image(
                clean_imgs,
                name=o_name,
                description=o_desc,
                aliases=o_aliases or None,
                tags=o_tags or None,
                auto_describe=auto_desc,
            ),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/sheet":
        cat = str(body.get("category") or "").strip()
        eid = str(body.get("id") or "").strip()
        src_img = str(body.get("sourceImage") or "").strip()
        if cat not in ist.SHEET_CATEGORIES or not eid:
            _json(h, 400, {"ok": False, "error": "请选择角色、服饰、发型、鞋履或姿势条目后再生成规范素材图"})
            return True
        cat_zh = ist.CATEGORY_LABELS.get(cat, cat)
        job = _submit_img_studio_job(
            "sheet",
            f"{cat_zh}规范图·{eid}",
            lambda: ist.generate_turnaround_sheet(cat, eid, source_image=src_img),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/sync-to-pet":
        outfit_name = str(body.get("outfit") or body.get("id") or "").strip()
        tier = str(body.get("tier") or "full").strip().lower()
        if tier not in ("lite", "standard", "full"):
            tier = "full"
        activate = bool(body.get("activate", True))
        anchor_only = bool(body.get("anchorOnly", False))
        if not outfit_name:
            _json(h, 400, {"ok": False, "error": "请指定要同步到桌宠的服装名"})
            return True
        if ".." in outfit_name or "/" in outfit_name or "\\" in outfit_name or "\x00" in outfit_name:
            _json(h, 400, {"ok": False, "error": "非法服装名（禁止包含路径穿越字符）"})
            return True
        job = _submit_img_studio_job(
            "sync_to_pet",
            f"桌宠换装包·{outfit_name}({tier})",
            lambda: s2p.sync_outfit_to_pet(
                outfit_name,
                tier=tier,
                anchor_only=anchor_only,
                workers=3,
                register=True,
                activate=activate,
            ),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/image-studio/config":
        saved = ist.save_config(body if isinstance(body, dict) else {})
        _json(h, 200, {"ok": True, "config": ist.mask_config_for_ui(saved)})
        return True

    if path == "/api/image-studio/entry/save":
        cat = str(body.get("category") or "").strip()
        res = ist.upsert_entry(cat, body if isinstance(body, dict) else {})
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/image-studio/entry/delete":
        cat = str(body.get("category") or "").strip()
        eid = str(body.get("id") or "").strip()
        res = ist.delete_entry(cat, eid)
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/image-studio/entry/upload":
        cat = str(body.get("category") or "").strip()
        eid = str(body.get("id") or "").strip()
        fname = str(body.get("filename") or "ref.png").strip()
        data_url = str(body.get("dataUrl") or "").strip()
        set_cover = bool(body.get("setCover", False))
        if not data_url:
            _json(h, 400, {"ok": False, "error": "缺少图片数据"})
            return True
        b64_part = data_url.split(",", 1)[1] if "," in data_url else data_url
        try:
            raw_b = base64.b64decode(b64_part)
        except Exception as exc:
            _json(h, 400, {"ok": False, "error": f"图片 base64 解析失败: {exc}"})
            return True
        if len(raw_b) > 15 * 1024 * 1024:
            _json(h, 400, {"ok": False, "error": "单张参考图不能超过 15MB"})
            return True
        res = ist.save_entry_image(cat, eid, fname, raw_b, set_cover=set_cover)
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/image-studio/entry/delete_image":
        cat = str(body.get("category") or "").strip()
        eid = str(body.get("id") or "").strip()
        fname = str(body.get("filename") or "").strip()
        res = ist.delete_entry_image(cat, eid, fname)
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/plugin-mirror/sync":
        srcs = body.get("sources")
        if isinstance(srcs, str):
            srcs = [srcs]
        elif not isinstance(srcs, list):
            srcs = None
        if srcs is not None:
            srcs = [s for s in srcs if s in ("coopanion", "astrbot")] or None
        job = _submit_pm_job(
            "sync",
            f"同步插件库·{'+'.join(srcs) if srcs else '全量'}",
            lambda: pm.sync_all(sources=srcs),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/plugin-mirror/config":
        st = pm.update_sync_config(body if isinstance(body, dict) else {})
        _json(h, 200, st)
        return True

    if path == "/api/plugin-mirror/favorite/toggle":
        pid = str(body.get("pluginId") or body.get("id") or "").strip()
        if not pid:
            _json(h, 400, {"ok": False, "error": "缺少插件 pluginId"})
            return True
        fav_arg = bool(body["favorited"]) if "favorited" in body and body["favorited"] is not None else None
        note_arg = str(body.get("note")) if "note" in body and body["note"] is not None else None
        res = pm.toggle_favorite(pid, favorited=fav_arg, note=note_arg)
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/plugin-mirror/favorite/note":
        pid = str(body.get("pluginId") or body.get("id") or "").strip()
        note_s = str(body.get("note") or "")
        res = pm.update_favorite_note(pid, note_s)
        _json(h, 200 if res.get("ok") else 404, res)
        return True

    if path == "/api/plugin-mirror/handoff":
        pid = str(body.get("pluginId") or body.get("id") or "").strip()
        note = str(body.get("note") or "").strip()
        status_s = str(body.get("status") or "pending").strip()
        notify_chat = bool(body.get("notifyAgyChat", True))
        if not pid:
            _json(h, 400, {"ok": False, "error": "缺少插件 pluginId"})
            return True
        res = pm.add_or_update_handoff(pid, note=note, status=status_s, notify_agy_chat=notify_chat)
        _json(h, 200 if res.get("ok") else 400, res)
        return True

    if path == "/api/plugin-mirror/handoff/update":
        hid = str(body.get("id") or body.get("pluginId") or "").strip()
        res = pm.update_handoff_status(
            hid,
            status=body.get("status") if "status" in body else None,
            note=body.get("note") if "note" in body else None,
        )
        _json(h, 200 if res.get("ok") else 404, res)
        return True

    if path == "/api/plugin-mirror/handoff/delete":
        hid = str(body.get("id") or body.get("pluginId") or "").strip()
        res = pm.delete_handoff(hid)
        _json(h, 200 if res.get("ok") else 404, res)
        return True

    if path == "/api/plugin-mirror/review":
        pid = str(body.get("pluginId") or body.get("id") or "").strip()
        question = str(body.get("question") or "").strip()[:500]
        if not pid:
            _json(h, 400, {"ok": False, "error": "缺少插件 pluginId"})
            return True
        job = _submit_pm_job(
            "review",
            f"AGY 深度评测·{pid[:40]}",
            lambda: pm.run_agy_review(pid, user_question=question),
        )
        _json(h, 200, {"ok": True, "job": job})
        return True

    if path == "/api/phone/test_mcp":
        pcfg = dict(xp.get_phone_cfg() or {})
        saved_url = str(pcfg.get("remote_mcp_url") or "").strip()
        req_url = str(body.get("remote_mcp_url") or "").strip()
        tok = str(body.get("remote_mcp_token") or "").strip()
        has_new_tok = bool(tok) and tok not in ("***", "••••••") and not (set(tok) <= {"*", "•", "."})
        if req_url:
            if _url_origin(req_url) != _url_origin(saved_url) and not has_new_tok:
                pcfg["remote_mcp_token"] = ""
            pcfg["remote_mcp_url"] = req_url
        if has_new_tok:
            pcfg["remote_mcp_token"] = tok
        if "remote_mcp_use_proxy" in body:
            pcfg["remote_mcp_use_proxy"] = bool(body["remote_mcp_use_proxy"])
        drv = xp.RemoteMcpPhoneDriver(pcfg)
        res = drv.probe()
        res["ok"] = bool(res.get("online"))
        _json(h, 200 if res["ok"] else 400, res)
        return True
    return False


# --------------------------------------------------------------------------- startup helpers
_ART_DIR = Path.home() / ".xiaoxi-memory" / "studio_artifacts"


def _legacy_extra_files() -> List[Dict[str, Any]]:
    km = dict(ml.KREA2_MODEL)
    items: List[Dict[str, Any]] = []
    known = {
        "krea2_cloud_test1.png": "Krea 2 FP8 云端首测（裸模型）",
        "krea2_lora_milk.png": "大肥鱼 LoRA · 热牛奶",
        "krea2_lora_rice.png": "大肥鱼 LoRA · 女仆白米饭",
        "krea2_v2_auto_expand.png": "Qwen3-VL 自动扩写测试",
        "krea2_v2_editorial_sharp.png": "editorial_sharp 奶茶咖啡馆",
        "krea2_chalklight_star_atlas.png": "白垩光 · 星图长卷",
        "krea2_v3_refine_seaside.png": "二段精修 · 海边草帽",
        "g4_chalklight_poster_verify.png": "白垩光 · 未来音节（G4 验证）",
    }
    for fname, title in known.items():
        p = _ART_DIR / fname
        if p.is_file():
            items.append({"path": str(p), "meta": {"source": "legacy", "title": title, "model": km, "params": {"cfg": 1.0, "steps": 8}, "note": "历史测试作品（未记录完整参数）"}})
    pier = _ART_DIR / "g4_krea2_sunset_pier.png"
    if pier.is_file():
        items.append(
            {
                "path": str(pier),
                "meta": {
                    "source": "legacy",
                    "title": "海边栈桥日落（G4 首测）",
                    "prompt": "Medium wide cinematic shot, cute anime girl XiaoXi standing on a sunlit wooden coastal pier at golden hour, turning gently toward the camera with a warm lively smile and sparkling ocean-blue eyes, one hand holding her straw sunhat against the sea breeze. She wears a breezy cream white linen sundress with a navy blue ribbon at the collar, her signature curved ahoge strand, navy whale-fin ears with a small blue bow, long sleek navy-blue hair flowing in the wind, and her starry navy whale tail swaying gently behind her. Foreground wooden railing and warm golden sunlight rays, midground shimmering turquoise ocean waves, background pastel orange-pink sunset sky with soft drifting clouds and distant lighthouse. Warm amber rim lighting, deep ocean blue and creamy white palette, crisp clean Japanese anime film illustration.",
                    "model": km,
                    "loras": [
                        {"name": "deepseek_whale_girl_outfits_krea2_character_r32_clean.safetensors", "strength": 0.85},
                        {"name": "kazutake-hazano_k2_v1.safetensors", "strength": 0.3},
                        {"name": "krea2-masterpieces-v51.safetensors", "strength": 0.45},
                    ],
                    "params": {"preset": "balanced", "sampler": "euler", "scheduler": "beta", "shift": 4.0, "steps": 8, "cfg": 1.0, "seed": 334240272783088, "width": 1344, "height": 768, "outfit": "casual", "aspect": "16:9"},
                    "timing": {"wake_sec": 8.35, "gen_sec": 13.37, "elapsed_sec": 21.72},
                },
            }
        )
    vid = _ART_DIR / "g4_minimax_h3_i2v_test.mp4"
    if vid.is_file():
        vmeta: Dict[str, Any] = {}
        try:
            vmeta = json.loads(vid.with_suffix(".json").read_text(encoding="utf-8"))
        except Exception:
            pass
        items.append(
            {
                "path": str(vid),
                "poster": str(pier) if pier.is_file() else None,
                "first_frame_from": str(pier) if pier.is_file() else None,
                "meta": {
                    "source": "legacy",
                    "title": "海边栈桥 · 图生视频（G4 首测）",
                    "prompt": vmeta.get("prompt", ""),
                    "final_prompt": vmeta.get("prompt", ""),
                    "model": dict(ml.MINIMAX_H3_MODEL),
                    "loras": [{"name": "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", "strength": 1.0, "trigger": "8 步 Turbo 蒸馏"}],
                    "params": {"mode": "i2v", "mode_zh": "图生视频", "steps": 8, "cfg": 1.0, "sampler": "res_multistep", "scheduler": "simple", "seed": vmeta.get("seed"), "width": vmeta.get("width"), "height": vmeta.get("height"), "frames": vmeta.get("frames"), "fps": vmeta.get("fps"), "duration_sec": vmeta.get("duration_sec"), "turbo_steps": 8, "native_audio": True},
                    "timing": {"wake_sec": vmeta.get("wake_sec"), "gen_sec": vmeta.get("gen_sec"), "elapsed_sec": vmeta.get("elapsed_sec")},
                },
            }
        )
    ui_meta_path = HERE / "dashboard" / "assets" / "ui" / "ui_assets_meta.json"
    try:
        ui_meta = json.loads(ui_meta_path.read_text(encoding="utf-8"))
    except Exception:
        ui_meta = {}
    for key, res in (ui_meta or {}).items():
        p = Path(str(res.get("saved_path") or ""))
        if p.is_file():
            meta = ml.meta_from_krea2_result(res, scene=str(res.get("scene_prompt") or ""), source="ui_art")
            meta["title"] = f"界面美术 · {key}"
            items.append({"path": str(p), "meta": meta})
    return items


def run_startup_tasks() -> None:
    def _bg() -> None:
        try:
            extra = _legacy_extra_files()
            ml.import_legacy(extra_files=extra)
            ml.dedupe_library()
        except Exception as exc:  # pragma: no cover
            print(f"[studio] legacy import failed: {exc}", flush=True)
        finally:
            _LEGACY_IMPORT_DONE.set()
        sc.ensure_background_loop()
        pm.ensure_background_sync()

    threading.Thread(target=_bg, daemon=True, name="studio-startup").start()
