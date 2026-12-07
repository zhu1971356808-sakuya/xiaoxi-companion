"""小汐专用极速找图工具（社区拼图审图 + Safebooru 角色标签 + 官网扒图融合版）。

工作流（把原本 3~4 分钟的串行找图+逐张审图压缩到 ~15~25 秒）：
1. search / from-url：并发拉取 12~16 张轻量缩略图（~1~2 秒），合成 1 张带大号编号的拼图 sheet.jpg；
2. 小汐只调 1 次 read_file 看这张编号拼图，肉眼确认哪几张对人、构图最好；
3. pick <job_id> <编号...>：仅并发下载选中的 1~4 张高清原图到 tmp_imgs/，直接输出 [IMAGE: 路径]。

用法：
  python xiaoxi_img_finder.py search "棕色尘埃2 爱丽洁 官图" [--source auto|bing|booru] [--booru-tag "elise_(brown_dust)"] [--limit 16]
  python xiaoxi_img_finder.py from-url "https://www.browndust2.com/..." [--limit 16]
  python xiaoxi_img_finder.py booru-tags "justia"
  python xiaoxi_img_finder.py pick <job_id> 1 4 7
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html as html_lib
import io
import ipaddress
import json
import math
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
WORKSPACE_TMP = Path.home() / ".xiaoxi-workspace" / "tmp_imgs"
FALLBACK_TMP = HERE / "tmp_imgs"
TMP_IMGS_DIR = WORKSPACE_TMP if WORKSPACE_TMP.parent.is_dir() else FALLBACK_TMP
CACHE_DIR = TMP_IMGS_DIR / "_finder_cache"

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
BOORU_UA = "XiaoXiImgFinder/1.0 (SFW Character Image Lookup)"

MAX_PICK_IMAGES = 4
MAX_RAW_BYTES = 12 * 1024 * 1024
QQ_SAFE_MAX_BYTES = 5 * 1024 * 1024


def _normalize_proxy_url(raw: str) -> Optional[str]:
    s = str(raw or "").strip()
    if not s:
        return None
    if "=" in s and ";" in s:
        parts = dict(p.split("=", 1) for p in s.split(";") if "=" in p)
        s = parts.get("https") or parts.get("http") or ""
    if not s:
        return None
    if "://" not in s:
        s = f"http://{s}"
    return s


def _detect_proxy_url() -> Optional[str]:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled or 0) == 1 and str(server or "").strip():
                u = _normalize_proxy_url(str(server))
                if u:
                    return u
        except Exception:
            pass
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        u = _normalize_proxy_url(os.environ.get(k, ""))
        if u:
            return u
    return None


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    """在每一次 HTTP 重定向发出请求前校验目标 URL 是否为公网地址，阻断 SSRF 重定向绕过。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, str(newurl or ""))
        if not is_public_http_url(target):
            raise urllib.error.URLError(f"Blocked non-public redirect target: {target}")
        return super().redirect_request(req, fp, code, msg, headers, target)


def _build_opener() -> urllib.request.OpenerDirector:
    px = _detect_proxy_url()
    redir = _SafePublicRedirectHandler()
    if px:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px}), redir)
    return urllib.request.build_opener(redir)


def _is_global_ip(ip_obj: Any) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(ip_obj.is_global) and not (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def is_public_http_url(url: str) -> bool:
    """严格 SSRF 防护：仅允许公网 http(s) URL，拒绝任何本机/内网/保留段 IP。"""
    try:
        u = urllib.parse.urlparse(str(url or "").strip())
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        host = u.hostname.strip().lower()
        if (
            host in ("localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback")
            or host.endswith((".local", ".localhost", ".internal"))
        ):
            return False
        try:
            return _is_global_ip(ipaddress.ip_address(host.strip("[]")))
        except ValueError:
            pass
        infos = socket.getaddrinfo(host, u.port or (443 if u.scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for fam, _, _, _, sockaddr in infos:
            if fam in (socket.AF_INET, socket.AF_INET6):
                addr = str(sockaddr[0]).split("%", 1)[0]
                if not _is_global_ip(ipaddress.ip_address(addr)):
                    return False
        return True
    except Exception:
        return False


def _detect_image_ext(data: bytes, content_type: str = "") -> str:
    if len(data) < 12:
        return ""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    ct = (content_type or "").lower()
    if "image/png" in ct:
        return ".png"
    if "image/jpeg" in ct or "image/jpg" in ct:
        return ".jpg"
    if "image/webp" in ct:
        return ".webp"
    if "image/gif" in ct:
        return ".gif"
    return ""


def _fetch_bytes(
    url: str,
    *,
    timeout: float = 6.0,
    max_bytes: int = MAX_RAW_BYTES,
    headers: Optional[Dict[str, str]] = None,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> Tuple[bytes, str]:
    u_str = str(url or "").strip()
    if not is_public_http_url(u_str):
        return b"", ""
    parsed = urllib.parse.urlparse(u_str)
    hdrs = {
        "User-Agent": BROWSER_UA,
        "Referer": f"{parsed.scheme}://{parsed.netloc}/",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    if headers:
        hdrs.update(headers)
    op = opener or _build_opener()
    req = urllib.request.Request(u_str, headers=hdrs)
    with op.open(req, timeout=timeout) as resp:
        final_u = resp.geturl()
        if final_u and final_u != u_str and not is_public_http_url(final_u):
            return b"", ""
        ctype = str(resp.headers.get("Content-Type") or "")
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        return b"", ""
    return data, ctype


# ---------------------------------------------------------------------------
# Source 1: Safebooru (100% SFW anime/game character tag database)
# ---------------------------------------------------------------------------
def query_safebooru_tags(keyword: str, limit: int = 8) -> List[Dict[str, str]]:
    kw = re.sub(r"\s+", "_", str(keyword or "").strip().lower())
    if len(kw) < 2:
        return []
    op = _build_opener()
    url = "https://safebooru.org/autocomplete.php?" + urllib.parse.urlencode({"q": kw})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BOORU_UA})
        with op.open(req, timeout=5.0) as r:
            arr = json.loads(r.read(128 * 1024).decode("utf-8", errors="replace"))
        if not isinstance(arr, list):
            return []
        return [
            {"tag": str(it.get("value") or ""), "label": str(it.get("label") or "")}
            for it in arr[:limit]
            if isinstance(it, dict) and it.get("value")
        ]
    except Exception:
        return []


def search_safebooru_posts(tag_expr: str, limit: int = 8) -> List[Dict[str, Any]]:
    tags = str(tag_expr or "").strip()
    if not tags:
        return []
    op = _build_opener()
    url = "https://safebooru.org/index.php?" + urllib.parse.urlencode(
        {"page": "dapi", "s": "post", "q": "index", "json": "1", "tags": tags, "limit": max(1, min(20, limit))}
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BOORU_UA})
        with op.open(req, timeout=6.0) as r:
            raw = r.read(512 * 1024).decode("utf-8", errors="replace").strip()
        if not raw or raw == "[]":
            return []
        posts = json.loads(raw)
        if not isinstance(posts, list):
            return []
    except Exception:
        return []

    out: List[Dict[str, Any]] = []
    for p in posts:
        if not isinstance(p, dict):
            continue
        thumb = str(p.get("preview_url") or "").strip()
        sample = str(p.get("sample_url") or "").strip()
        full = str(p.get("file_url") or sample or thumb).strip()
        if not thumb or not full:
            continue
        w = int(p.get("width") or 0)
        h = int(p.get("height") or 0)
        title_tags = " ".join(str(p.get("tags") or "").split()[:6])
        out.append(
            {
                "source": "SB",
                "title": f"{tags} ({w}x{h}) {title_tags}".strip()[:88],
                "page_url": f"https://safebooru.org/index.php?page=post&s=view&id={p.get('id', '')}",
                "thumb_url": thumb,
                "full_url": full,
                "fallback_url": sample or thumb,
            }
        )
    return out


def _auto_detect_booru_tag(query: str) -> str:
    """仅当查询包含明确英文/拼音角色名且与作品名匹配时自动探测 Safebooru 标签，避免误命中。"""
    ascii_words = [w.lower() for w in re.findall(r"[A-Za-z]{3,20}", query or "")]
    stop = {"official", "art", "image", "images", "pic", "pics", "wallpaper", "png", "jpg", "christmas", "santa", "anniversary", "pure", "sacred", "new", "skin", "costume", "brown", "dust", "game", "wiki", "com"}
    char_words = [w for w in ascii_words if w not in stop]
    if not char_words:
        return ""
    low_q = (query or "").lower()
    series_hints: List[str] = []
    if "棕色尘埃" in query or "browndust" in low_q or ("brown" in low_q and "dust" in low_q):
        series_hints.append("brown_dust")
    if "明日方舟" in query or "arknights" in low_q or "终末地" in query or "endfield" in low_q:
        series_hints.extend(["arknights", "endfield"])
    if "蔚蓝档案" in query or "blue archive" in low_q:
        series_hints.append("blue_archive")
    if "原神" in query or "genshin" in low_q:
        series_hints.append("genshin")
    if "崩坏" in query or "星穹铁道" in query or "star rail" in low_q:
        series_hints.append("honkai")

    for cw in char_words[:2]:
        tags = query_safebooru_tags(cw, limit=10)
        if not tags:
            continue
        if series_hints:
            for t in tags:
                tv = t["tag"].lower()
                if any(sh in tv for sh in series_hints):
                    return t["tag"]
        elif len(char_words) == 1 and len(tags) > 0:
            tv = tags[0]["tag"].lower()
            if tv == cw or tv.startswith(f"{cw}_("):
                return tags[0]["tag"]
    return ""


# ---------------------------------------------------------------------------
# Source 2: Bing Images Async (fast mm.bing.net thumbnails + full murl + title)
# ---------------------------------------------------------------------------
def search_bing_images(query: str, limit: int = 16) -> List[Dict[str, Any]]:
    q = str(query or "").strip()
    if not q:
        return []
    op = _build_opener()
    url = "https://www.bing.com/images/async?" + urllib.parse.urlencode(
        {"q": q, "first": 0, "count": max(12, min(35, limit + 8)), "mmasync": 1}
    )
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": BROWSER_UA,
                "Cookie": "SRCHHPGUSR=SRCHLANG=en; _EDGE_S=mkt=en-us",
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
            },
        )
        with op.open(req, timeout=8.0) as r:
            body = r.read(600 * 1024).decode("utf-8", errors="replace")
    except Exception:
        return []

    seen = set()
    items: List[Dict[str, Any]] = []
    # Each Bing tile embeds an HTML-escaped JSON object in m="{...}"
    for m in re.finditer(r'\bm="(\{[^"]+?\})"', body):
        raw_json = html_lib.unescape(m.group(1))
        try:
            obj = json.loads(raw_json)
        except Exception:
            continue
        murl = str(obj.get("murl") or "").strip()
        turl = str(obj.get("turl") or "").strip()
        if not murl or not murl.startswith(("http://", "https://")) or murl in seen:
            continue
        seen.add(murl)
        purl = str(obj.get("purl") or "").strip()
        title = str(obj.get("t") or obj.get("desc") or "").strip()
        host = urllib.parse.urlparse(purl or murl).netloc
        items.append(
            {
                "source": "BING",
                "title": f"{title[:60]} ({host})".strip() if title else host,
                "page_url": purl,
                "thumb_url": turl or murl,
                "full_url": murl,
                "fallback_url": turl,
            }
        )
        if len(items) >= limit + 6:
            break

    # Light keyword relevance boost so tiles whose title/URL mentions the query rise to the top
    tokens = [tok.lower() for tok in re.findall(r"[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2,}", q)]
    if tokens:
        def _score(it: Dict[str, Any]) -> int:
            hay = f"{it['title']} {it['full_url']} {it['page_url']}".lower()
            sc = sum(2 for tk in tokens if tk in hay)
            if any(k in hay for k in ("official", "browndust2.com", "wiki", "dotgg", "zerochan", "danbooru", "pbs.twimg", "prts")):
                sc += 2
            return sc

        items.sort(key=_score, reverse=True)
    return items[:limit]


# ---------------------------------------------------------------------------
# Source 2.5: Cosplay 候选图采集（萌娘百科 -> 360 图片 -> 必应中国 -> Safebooru）
# ---------------------------------------------------------------------------
def search_moegirl_images(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """通过萌娘百科 MediaWiki API 获取角色立绘/服装参考图（直连优先）。"""
    q = str(query or "").strip()
    if not q:
        return []
    op = _build_opener()
    items: List[Dict[str, Any]] = []
    seen = set()
    try:
        # 1) 搜索最匹配词条标题
        search_u = "https://zh.moegirl.org.cn/api.php?" + urllib.parse.urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": q,
                "srlimit": 3,
                "format": "json",
            }
        )
        req = urllib.request.Request(
            search_u,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        )
        with op.open(req, timeout=6.0) as r:
            sdata = json.loads(r.read(256 * 1024).decode("utf-8", errors="replace"))
        titles = [str(x.get("title") or "").strip() for x in ((sdata.get("query") or {}).get("search") or [])]
        titles = [t for t in titles if t]
        if not titles:
            titles = [q]

        # 2) 拉取页面图片列表与真实 imageinfo URL
        img_u = "https://zh.moegirl.org.cn/api.php?" + urllib.parse.urlencode(
            {
                "action": "query",
                "titles": "|".join(titles[:2]),
                "generator": "images",
                "gimlimit": 16,
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "iiurlwidth": 1200,
                "format": "json",
            }
        )
        req2 = urllib.request.Request(
            img_u,
            headers={"User-Agent": BROWSER_UA, "Referer": "https://zh.moegirl.org.cn/"},
        )
        with op.open(req2, timeout=7.0) as r2:
            idata = json.loads(r2.read(512 * 1024).decode("utf-8", errors="replace"))
        pages = ((idata.get("query") or {}).get("pages") or {}).values()
        for pg in pages:
            title = str(pg.get("title") or "")
            if _BAD_IMG_URL_RE.search(title):
                continue
            infos = pg.get("imageinfo") or []
            if not infos:
                continue
            ii = infos[0] or {}
            mime = str(ii.get("mime") or "").lower()
            if mime and not mime.startswith("image/"):
                continue
            if "svg" in mime or "gif" in mime:
                continue
            w = int(ii.get("width") or 0)
            h = int(ii.get("height") or 0)
            if (w and w < 260) or (h and h < 260):
                continue
            u = str(ii.get("thumburl") or ii.get("url") or "").strip()
            full_u = str(ii.get("url") or u).strip()
            if not u or u in seen or not is_public_http_url(u):
                continue
            seen.add(u)
            items.append(
                {
                    "source": "MOEGIRL",
                    "title": title.replace("File:", "").replace("文件:", "")[:60],
                    "page_url": f"https://zh.moegirl.org.cn/{urllib.parse.quote(titles[0])}",
                    "thumb_url": u,
                    "full_url": full_u,
                    "fallback_url": u,
                    "referer": "https://zh.moegirl.org.cn/",
                }
            )
            if len(items) >= limit:
                break
    except Exception:
        return items
    return items[:limit]


def search_360_images(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """360 图片搜索（国内直连免代理兜底）。"""
    q = str(query or "").strip()
    if not q:
        return []
    op = _build_opener()
    items: List[Dict[str, Any]] = []
    seen = set()
    try:
        u = "https://image.so.com/j?" + urllib.parse.urlencode({"q": q, "sn": 0, "pn": max(8, limit + 4)})
        req = urllib.request.Request(
            u,
            headers={
                "User-Agent": BROWSER_UA,
                "Referer": "https://image.so.com/",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
        )
        with op.open(req, timeout=6.0) as r:
            obj = json.loads(r.read(512 * 1024).decode("utf-8", errors="replace"))
        for row in (obj.get("list") or []):
            img_u = str(row.get("img") or "").strip()
            thumb_u = str(row.get("thumb") or row.get("thumb_bak") or img_u).strip()
            if not img_u or img_u in seen or _BAD_IMG_URL_RE.search(img_u):
                continue
            if not is_public_http_url(img_u):
                continue
            try:
                w = int(row.get("width") or 0)
                h = int(row.get("height") or 0)
                if (w and w < 260) or (h and h < 260):
                    continue
            except Exception:
                pass
            seen.add(img_u)
            items.append(
                {
                    "source": "360",
                    "title": str(row.get("title") or "")[:60],
                    "page_url": str(row.get("link") or ""),
                    "thumb_url": thumb_u,
                    "full_url": img_u,
                    "fallback_url": thumb_u,
                    "referer": "https://image.so.com/",
                }
            )
            if len(items) >= limit:
                break
    except Exception:
        return items
    return items[:limit]


def search_bing_cn_images(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """必应中国图片搜索（优先匹配中文二次元角色立绘/服装）。"""
    q = str(query or "").strip()
    if not q:
        return []
    op = _build_opener()
    url = "https://cn.bing.com/images/async?" + urllib.parse.urlencode(
        {"q": q, "first": 0, "count": max(10, limit + 6), "mmasync": 1}
    )
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": BROWSER_UA,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            },
        )
        with op.open(req, timeout=7.0) as r:
            body = r.read(600 * 1024).decode("utf-8", errors="replace")
    except Exception:
        return []

    seen = set()
    items: List[Dict[str, Any]] = []
    for m in re.finditer(r'\bm="(\{[^"]+?\})"', body):
        raw_json = html_lib.unescape(m.group(1))
        try:
            obj = json.loads(raw_json)
        except Exception:
            continue
        murl = str(obj.get("murl") or "").strip()
        turl = str(obj.get("turl") or "").strip()
        if not murl or not murl.startswith(("http://", "https://")) or murl in seen:
            continue
        if _BAD_IMG_URL_RE.search(murl):
            continue
        seen.add(murl)
        purl = str(obj.get("purl") or "").strip()
        title = str(obj.get("t") or obj.get("desc") or "").strip()
        items.append(
            {
                "source": "BING_CN",
                "title": title[:60],
                "page_url": purl,
                "thumb_url": turl or murl,
                "full_url": murl,
                "fallback_url": turl,
            }
        )
        if len(items) >= limit:
            break
    return items[:limit]


def search_cosplay_candidates(
    query: str,
    *,
    limit: int = 5,
    save_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """按 萌娘百科 -> 360 图片 -> 必应中国 -> Safebooru 顺序采集最多 limit 张 Cosplay 角色参考图并落盘。"""
    q = str(query or "").strip()
    if not q:
        return []
    limit = max(1, min(8, int(limit or 5)))
    raw_cands: List[Dict[str, Any]] = []
    seen_urls = set()

    def _extend(rows: List[Dict[str, Any]]) -> None:
        for row in rows or []:
            u = str(row.get("full_url") or row.get("thumb_url") or "").strip()
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            raw_cands.append(row)

    _extend(search_moegirl_images(q, limit=limit))
    if len(raw_cands) < limit + 3:
        _extend(search_360_images(f"{q} 立绘 角色 官方", limit=limit + 3))
    if len(raw_cands) < limit + 5:
        _extend(search_bing_cn_images(f"{q} 立绘 动漫 角色", limit=limit + 4))
    if len(raw_cands) < limit + 2:
        _extend(search_bing_images(f"{q} character official art", limit=limit + 3))

    out_dir = Path(save_dir) if save_dir else (Path.home() / ".xiaoxi-memory" / "image_studio" / "cos_cache" / f"cos-{int(time.time())}")
    out_dir.mkdir(parents=True, exist_ok=True)
    op = _build_opener()
    saved: List[Dict[str, Any]] = []
    seen_hashes = set()

    for cand in raw_cands:
        if len(saved) >= limit:
            break
        ref_hdr = str(cand.get("referer") or cand.get("page_url") or "")
        data = None
        ct = ""
        used_url = ""
        for u in (cand.get("full_url"), cand.get("fallback_url"), cand.get("thumb_url")):
            u_s = str(u or "").strip()
            if not u_s or not is_public_http_url(u_s):
                continue
            try:
                data, ct = _fetch_bytes(
                    u_s,
                    timeout=7.0,
                    max_bytes=12 * 1024 * 1024,
                    headers=({"Referer": ref_hdr} if ref_hdr else None),
                    opener=op,
                )
            except Exception:
                data, ct = b"", ""
            if data and len(data) > 2048:
                used_url = u_s
                break
        if not data:
            continue
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.verify()
            with Image.open(io.BytesIO(data)) as im2:
                w, h = im2.size
                if min(w, h) < 220:
                    continue
                if max(w, h) / max(1, min(w, h)) > 3.5:
                    continue
        except Exception:
            continue
        h_digest = hashlib.sha1(data).hexdigest()[:16]
        if h_digest in seen_hashes:
            continue
        seen_hashes.add(h_digest)
        ext = _detect_image_ext(data, ct) or ".jpg"
        idx = len(saved) + 1
        fpath = out_dir / f"cand_{idx}{ext}"
        fpath.write_bytes(data)
        saved.append(
            {
                "index": idx,
                "source": str(cand.get("source") or "WEB"),
                "title": str(cand.get("title") or q)[:80],
                "url": used_url,
                "pageUrl": str(cand.get("page_url") or ""),
                "path": str(fpath),
                "file": fpath.name,
                "width": w,
                "height": h,
            }
        )
    return saved


# ---------------------------------------------------------------------------
# Source 3: Direct webpage image extractor (official news / wiki gallery pages)
# ---------------------------------------------------------------------------
_BAD_IMG_URL_RE = re.compile(
    r"(?:favicon|logo|icon|avatar|emoji|spinner|loading|banner_ad|badge|sprite|\.svg(?:\?|$))",
    re.IGNORECASE,
)


def extract_images_from_url(page_url: str, limit: int = 16) -> List[Dict[str, Any]]:
    u_str = str(page_url or "").strip()
    if not is_public_http_url(u_str):
        return []
    op = _build_opener()
    try:
        req = urllib.request.Request(
            u_str,
            headers={
                "User-Agent": BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        with op.open(req, timeout=10.0) as r:
            final_u = r.geturl()
            if not is_public_http_url(final_u):
                return []
            body = r.read(1200 * 1024).decode("utf-8", errors="replace")
    except Exception:
        return []

    raw_urls: List[str] = []
    # og:image / twitter:image first
    for m in re.finditer(r'<meta[^>]+(?:og:image|twitter:image)[^>]+content=["\']([^"\']+)["\']', body, re.I):
        raw_urls.append(html_lib.unescape(m.group(1)))
    # img src / data-src / data-original
    for m in re.finditer(r'(?:src|data-src|data-original|data-lazy-src)=["\']([^"\']+)["\']', body, re.I):
        raw_urls.append(html_lib.unescape(m.group(1)))
    # JSON / inline absolute image URLs (works for Next.js / SPA pages like browndust2.com!)
    for m in re.finditer(r'https?://[^\s"\'<>\\]+?\.(?:png|jpg|jpeg|webp)(?:\?[^\s"\'<>\\]*)?', body, re.I):
        raw_urls.append(m.group(0).replace("\\u002F", "/").replace("\\/", "/"))

    seen = set()
    items: List[Dict[str, Any]] = []
    for cand in raw_urls:
        c = cand.strip()
        if not c or c.startswith("data:"):
            continue
        abs_u = urllib.parse.urljoin(final_u, c)
        if not abs_u.startswith(("http://", "https://")) or abs_u in seen:
            continue
        if _BAD_IMG_URL_RE.search(abs_u):
            continue
        seen.add(abs_u)
        fname = os.path.basename(urllib.parse.urlparse(abs_u).path)[:48]
        items.append(
            {
                "source": "PAGE",
                "title": fname or urllib.parse.urlparse(abs_u).netloc,
                "page_url": final_u,
                "thumb_url": abs_u,
                "full_url": abs_u,
                "fallback_url": "",
            }
        )
        if len(items) >= limit + 8:
            break
    return items[: limit + 4]


# ---------------------------------------------------------------------------
# Collage composition & cache management
# ---------------------------------------------------------------------------
def _load_bold_font(size: int) -> ImageFont.ImageFont:
    for fp in (
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\msyhbd.ttc",
    ):
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _prune_old_jobs(keep: int = 24) -> None:
    if not CACHE_DIR.is_dir():
        return
    try:
        jobs = sorted(CACHE_DIR.glob("job_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in jobs[keep:]:
            jid = old.stem.replace("job_", "")
            old.unlink(missing_ok=True)
            (CACHE_DIR / f"sheet_{jid}.jpg").unlink(missing_ok=True)
    except Exception:
        pass


def build_numbered_sheet(candidates: List[Dict[str, Any]], *, max_cells: int = 16) -> Tuple[str, Path, List[Dict[str, Any]]]:
    """并发拉取候选缩略图并合成一张带清晰大号编号的拼图，返回 (job_id, sheet_path, kept_candidates)。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _prune_old_jobs(24)

    op = _build_opener()

    def _fetch_thumb(idx_item: Tuple[int, Dict[str, Any]]) -> Tuple[int, Optional[Image.Image], Dict[str, Any]]:
        idx, it = idx_item
        for try_u in (it.get("thumb_url"), it.get("fallback_url"), it.get("full_url")):
            if not try_u:
                continue
            try:
                raw, _ = _fetch_bytes(try_u, timeout=4.5, max_bytes=4 * 1024 * 1024, opener=op)
                if len(raw) < 2048:
                    continue
                im = Image.open(io.BytesIO(raw))
                im.load()
                if im.width < 60 or im.height < 60:
                    continue
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                elif im.mode == "RGBA":
                    bg = Image.new("RGB", im.size, (26, 32, 48))
                    bg.paste(im, mask=im.split()[3])
                    im = bg
                return idx, im, it
            except Exception:
                continue
        return idx, None, it

    fetched: List[Tuple[int, Image.Image, Dict[str, Any]]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for idx, im, it in ex.map(_fetch_thumb, list(enumerate(candidates[: max_cells + 6]))):
            if im is not None:
                fetched.append((idx, im, it))

    fetched.sort(key=lambda x: x[0])
    fetched = fetched[:max_cells]
    if not fetched:
        raise RuntimeError("未能下载到任何有效候选缩略图，请换个关键词或检查网络代理。")

    n = len(fetched)
    cols = min(4, max(2, math.ceil(math.sqrt(n))))
    rows = math.ceil(n / cols)
    cell_w, cell_h = 320, 240
    pad = 8

    sheet = Image.new("RGB", (cols * cell_w + (cols + 1) * pad, rows * cell_h + (rows + 1) * pad), (15, 20, 32))
    draw = ImageDraw.Draw(sheet)
    font_num = _load_bold_font(26)
    font_tag = _load_bold_font(14)

    kept: List[Dict[str, Any]] = []
    for pos, (_, im, it) in enumerate(fetched):
        num = pos + 1
        r_i, c_i = divmod(pos, cols)
        x0 = pad + c_i * (cell_w + pad)
        y0 = pad + r_i * (cell_h + pad)

        # Draw cell backdrop
        draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], fill=(24, 31, 48), outline=(56, 72, 102), width=1)

        # Aspect-preserving fit inside cell so full character body/face stays visible
        im_copy = im.copy()
        im_copy.thumbnail((cell_w - 4, cell_h - 4), Image.Resampling.LANCZOS)
        ox = x0 + (cell_w - im_copy.width) // 2
        oy = y0 + (cell_h - im_copy.height) // 2
        sheet.paste(im_copy, (ox, oy))

        # High-contrast number badge top-left
        badge_w = 42 if num < 10 else 54
        badge_h = 34
        draw.rounded_rectangle([x0 + 6, y0 + 6, x0 + 6 + badge_w, y0 + 6 + badge_h], radius=8, fill=(225, 45, 57), outline=(255, 255, 255), width=2)
        draw.text((x0 + 16, y0 + 8), str(num), fill=(255, 255, 255), font=font_num)

        # Tiny source badge top-right
        src_lbl = str(it.get("source") or "WEB")[:4]
        draw.rounded_rectangle([x0 + cell_w - 50, y0 + 6, x0 + cell_w - 6, y0 + 28], radius=6, fill=(15, 23, 42))
        draw.text((x0 + cell_w - 44, y0 + 9), src_lbl, fill=(125, 211, 252), font=font_tag)

        entry = dict(it)
        entry["index"] = num
        kept.append(entry)

    job_id = "f_" + hashlib.sha1(f"{time.time()}:{n}:{kept[0]['full_url']}".encode("utf-8", errors="ignore")).hexdigest()[:8]
    sheet_path = CACHE_DIR / f"sheet_{job_id}.jpg"
    job_path = CACHE_DIR / f"job_{job_id}.json"

    sheet.save(sheet_path, format="JPEG", quality=86, optimize=True)
    job_path.write_text(
        json.dumps({"job_id": job_id, "created_at": int(time.time()), "sheet": str(sheet_path), "items": kept}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return job_id, sheet_path, kept


def pick_and_download(job_id: str, indices: List[int]) -> List[Dict[str, Any]]:
    """根据拼图编号并发下载高清原图至 tmp_imgs/（超 5MB 自动无损感压缩转 JPEG 防 QQ 拒发）。"""
    jid = str(job_id or "").strip()
    if not re.fullmatch(r"f_[0-9a-f]{8}", jid):
        raise ValueError(f"非法的 job_id 格式: {job_id!r}")
    job_path = CACHE_DIR / f"job_{jid}.json"
    if not job_path.is_file():
        raise FileNotFoundError(f"找不到找图任务 {jid}（可能已过期，请重新 search）")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    by_idx = {int(it["index"]): it for it in (job.get("items") or [])}

    wanted: List[Dict[str, Any]] = []
    seen_i = set()
    for i in indices:
        if i in by_idx and i not in seen_i:
            seen_i.add(i)
            wanted.append(by_idx[i])
        if len(wanted) >= MAX_PICK_IMAGES:
            break
    if not wanted:
        raise ValueError(f"无效编号 {indices}，可选范围 1..{len(by_idx)}")

    TMP_IMGS_DIR.mkdir(parents=True, exist_ok=True)
    op = _build_opener()

    def _dl_one(it: Dict[str, Any]) -> Dict[str, Any]:
        idx = int(it["index"])
        tried = []
        for u in (it.get("full_url"), it.get("fallback_url"), it.get("thumb_url")):
            if not u or u in tried:
                continue
            tried.append(u)
            try:
                raw, ctype = _fetch_bytes(u, timeout=10.0, max_bytes=MAX_RAW_BYTES, opener=op)
                if len(raw) < 6000:
                    continue
                ext = _detect_image_ext(raw, ctype)
                if not ext:
                    continue
                # 校验图片完整性，拒绝保存损坏/伪造文件
                with Image.open(io.BytesIO(raw)) as im_chk:
                    im_chk.verify()
                # Compress oversized (>5MB) static images to crisp JPEG so QQ/OneBot never drops them
                if len(raw) > QQ_SAFE_MAX_BYTES and ext != ".gif":
                    with Image.open(io.BytesIO(raw)) as im:
                        im.load()
                        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                            rgba = im.convert("RGBA")
                            bg = Image.new("RGB", rgba.size, (255, 255, 255))
                            bg.paste(rgba, mask=rgba.split()[3])
                            im_rgb = bg
                        elif im.mode != "RGB":
                            im_rgb = im.convert("RGB")
                        else:
                            im_rgb = im.copy()
                        if max(im_rgb.width, im_rgb.height) > 2560:
                            im_rgb.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        im_rgb.save(buf, format="JPEG", quality=92, optimize=True)
                        raw = buf.getvalue()
                        ext = ".jpg"
                out_path = TMP_IMGS_DIR / f"picked_{jid}_{idx}{ext}"
                out_path.write_bytes(raw)
                return {
                    "ok": True,
                    "index": idx,
                    "path": str(out_path),
                    "bytes": len(raw),
                    "source_url": u,
                    "title": it.get("title", ""),
                }
            except Exception:
                continue
        return {"ok": False, "index": idx, "error": "原图与备选链接均下载失败", "title": it.get("title", "")}

    results: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(wanted))) as ex:
        for res in ex.map(_dl_one, wanted):
            results.append(res)
    return results


# ---------------------------------------------------------------------------
# CLI Entry
# ---------------------------------------------------------------------------
def _print_search_output(job_id: str, sheet_path: Path, kept: List[Dict[str, Any]], elapsed: float) -> None:
    print(f"JOB_ID: {job_id} ({len(kept)} 张候选，耗时 {elapsed:.1f}s)")
    print(f"SHEET: {sheet_path}")
    print("CANDIDATES:")
    for it in kept:
        print(f"  [{it['index']}] ({it['source']}) {it['title']}")
    print("NEXT_STEP:")
    print(f'  1. 用 read_file 查看 1 次上面的 SHEET 拼图确认哪几张对人；')
    print(f'  2. 运行：python "{Path(__file__).resolve()}" pick {job_id} <编号1> [编号2] [编号3]')


def main() -> int:
    parser = argparse.ArgumentParser(description="小汐极速找图工具（多源拼图审图 + 原图按需下载）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_search = sub.add_parser("search", help="按关键词搜索并生成编号拼图")
    p_search.add_argument("query", help="搜索关键词（中英文皆可）")
    p_search.add_argument("--source", choices=["auto", "bing", "booru"], default="auto")
    p_search.add_argument("--booru-tag", default="", help="可选：显式指定 Safebooru 角色标签")
    p_search.add_argument("--limit", type=int, default=16, help="拼图最大候选数 (4~16)")

    p_url = sub.add_parser("from-url", help="从官网公告/图鉴网页直接扒图并生成编号拼图")
    p_url.add_argument("url", help="公网网页 URL")
    p_url.add_argument("--limit", type=int, default=16)

    p_tags = sub.add_parser("booru-tags", help="查询 Safebooru 精准角色标签")
    p_tags.add_argument("keyword", help="角色英文名片段，如 justia / elise / darian")

    p_pick = sub.add_parser("pick", help="下载选定编号的高清原图")
    p_pick.add_argument("job_id", help="search/from-url 返回的 JOB_ID")
    p_pick.add_argument("indices", nargs="+", type=int, help="选中的拼图编号（最多 4 张）")

    args = parser.parse_args()
    t0 = time.time()

    if args.cmd == "booru-tags":
        tags = query_safebooru_tags(args.keyword, limit=12)
        if not tags:
            print("NO_TAGS_FOUND")
            return 0
        for t in tags:
            print(f"  {t['tag']}  |  {t['label']}")
        return 0

    if args.cmd == "search":
        lim = max(4, min(16, int(args.limit or 16)))
        candidates: List[Dict[str, Any]] = []
        booru_tag = str(args.booru_tag or "").strip()

        if args.source == "booru":
            tag_to_use = booru_tag or _auto_detect_booru_tag(args.query) or args.query.replace(" ", "_")
            candidates = search_safebooru_posts(tag_to_use, limit=lim)
        elif args.source == "bing":
            candidates = search_bing_images(args.query, limit=lim)
        else:
            # auto: run Bing + Safebooru (if tag explicit or auto-detected) in parallel
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                f_bing = ex.submit(search_bing_images, args.query, lim)
                f_booru = ex.submit(
                    lambda: search_safebooru_posts(booru_tag or _auto_detect_booru_tag(args.query), limit=6)
                )
                sb_hits = f_booru.result()
                bing_hits = f_bing.result()
            # Put up to 6 exact Safebooru hits first, fill remaining slots with Bing
            seen_u = set()
            for it in sb_hits[:6] + bing_hits:
                u = it.get("full_url") or ""
                if u and u not in seen_u:
                    seen_u.add(u)
                    candidates.append(it)

        if not candidates:
            print("ERROR: 未找到候选图片，请换关键词重试。")
            return 1
        job_id, sheet_path, kept = build_numbered_sheet(candidates, max_cells=lim)
        _print_search_output(job_id, sheet_path, kept, time.time() - t0)
        return 0

    if args.cmd == "from-url":
        lim = max(4, min(16, int(args.limit or 16)))
        candidates = extract_images_from_url(args.url, limit=lim)
        if not candidates:
            print("ERROR: 未能从该网页提取到有效图片（可能是动态前端渲染页，改用 search 即可）。")
            return 1
        job_id, sheet_path, kept = build_numbered_sheet(candidates, max_cells=lim)
        _print_search_output(job_id, sheet_path, kept, time.time() - t0)
        return 0

    if args.cmd == "pick":
        res = pick_and_download(args.job_id, args.indices)
        ok_cnt = 0
        for r in res:
            if r.get("ok"):
                ok_cnt += 1
                print(f"[IMAGE: {r['path']}]  # #{r['index']} ({r['bytes'] // 1024} KB)")
            else:
                print(f"# FAILED #{r['index']}: {r.get('error')}")
        print(f"PICK_DONE: {ok_cnt}/{len(res)} 张原图下载完成（耗时 {time.time() - t0:.1f}s）")
        return 0 if ok_cnt > 0 else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
