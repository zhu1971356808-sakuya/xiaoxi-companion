"""轻量级本地静态网页文章阅读器（零 Playwright 依赖）。

核心能力：
1. 逐跳 SSRF 防护（初始 URL 与每一次 3xx 重定向跳转均强制校验公网 IP，阻断回环/内网/链路本地/云元数据地址）；
2. 反提示注入围栏剥离（清洗伪造 `<system>`、`<qq_verified_components>`、三反引号越权块及小汐控制标签）；
3. 正文提取：优先使用 `trafilatura`（若已安装），否则回落至零依赖标准库 HTML 正文提取器；
4. 隔离分页快照缓存（`<memory_home>/.web_reader_cache/`，默认 2 小时 TTL），支持翻页与关键词定位搜索。
"""
from __future__ import annotations

import hashlib
import html as html_lib
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from platform_compat import default_memory_home

try:
    import trafilatura as _trafilatura  # type: ignore
except Exception:
    _trafilatura = None

DEFAULT_TTL_SEC = 7200  # 2 hours
DEFAULT_PAGE_SIZE = 1800
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024  # 4 MiB hard cap
MAX_REDIRECTS = 5
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36 XiaoXiWebReader/1.0"
)

_DOC_ID_RE = re.compile(r"^[a-f0-9]{8,64}$")
_CACHE_LOCK = threading.Lock()

# Cloud metadata & carrier-grade NAT / special blocks beyond stdlib flags
_EXTRA_BLOCKED_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),      # RFC 6598 CGNAT
    ipaddress.ip_network("169.254.0.0/16"),     # Link-local / AWS/GCP/Azure IMDS
    ipaddress.ip_network("192.0.0.0/24"),       # IETF protocol assignments
    ipaddress.ip_network("192.0.2.0/24"),       # TEST-NET-1
    ipaddress.ip_network("198.18.0.0/15"),      # Benchmark
    ipaddress.ip_network("198.51.100.0/24"),    # TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),     # TEST-NET-3
    ipaddress.ip_network("224.0.0.0/4"),        # Multicast
    ipaddress.ip_network("240.0.0.0/4"),        # Reserved
    ipaddress.ip_network("fd00:ec2::/32"),      # AWS IPv6 IMDS
)

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
}

_BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
)


# =============================================================================
# 1. ANTI-PROMPT-INJECTION FENCE STRIPPING
# =============================================================================
_INJECTION_BLOCK_PATTERNS = (
    re.compile(r"<\s*system\b[^>]*>.*?<\s*/\s*system\s*>", re.IGNORECASE | re.DOTALL),
    re.compile(
        r"<\s*qq_verified_components\b[^>]*>.*?<\s*/\s*qq_verified_components\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"<\s*runtime_state\b[^>]*>.*?<\s*/\s*runtime_state\s*>", re.IGNORECASE | re.DOTALL),
    re.compile(r"<\s*developer\b[^>]*>.*?<\s*/\s*developer\s*>", re.IGNORECASE | re.DOTALL),
    re.compile(r"<\s*instructions?\b[^>]*>.*?<\s*/\s*instructions?\s*>", re.IGNORECASE | re.DOTALL),
    re.compile(r"<\s*tool_call\b[^>]*>.*?<\s*/\s*tool_call\s*>", re.IGNORECASE | re.DOTALL),
    # Triple-backtick fenced blocks explicitly claiming system/override/instruction role
    re.compile(
        r"```+\s*(?:system|developer|instruction|instructions|prompt|override|qq_verified[^\n]*)\b[^\n]*\n.*?```+",
        re.IGNORECASE | re.DOTALL,
    ),
)

_INJECTION_TAG_PATTERNS = (
    re.compile(r"<\s*/?\s*system\b[^>]*>", re.IGNORECASE),
    re.compile(r"<\s*/?\s*qq_verified[a-z0-9_]*\b[^>]*>", re.IGNORECASE),
    re.compile(r"<\s*/?\s*runtime_state\b[^>]*>", re.IGNORECASE),
    re.compile(r"<\s*/?\s*developer\b[^>]*>", re.IGNORECASE),
    re.compile(r"<\s*/?\s*tool_call\b[^>]*>", re.IGNORECASE),
    re.compile(r"<\|(?:im_start|im_end|system|user|assistant|endoftext|tool)[^>]*\|>", re.IGNORECASE),
    # XiaoXi action tags that external web content must never smuggle into replies
    re.compile(r"\[(?:MC_DO|DRAW_SELF|MEME|PET|IMAGE|GAME_PLAY|QZONE)\s*:[^\]]*\]", re.IGNORECASE),
)

_TRIPLE_BACKTICK_RE = re.compile(r"`{3,}")


def strip_injection_fences(text: str) -> str:
    """剥离网页/外部语料中的伪造系统围栏、验证组件标签与三反引号越权注入。"""
    if not text:
        return ""
    out = str(text)
    for pat in _INJECTION_BLOCK_PATTERNS:
        out = pat.sub(" ", out)
    for pat in _INJECTION_TAG_PATTERNS:
        out = pat.sub(" ", out)
    # Neutralize any remaining triple backticks so untrusted text can never break out of prompt fences
    out = _TRIPLE_BACKTICK_RE.sub("'''", out)
    # Clean null bytes and excessive blank lines
    out = out.replace("\x00", "")
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# =============================================================================
# 2. HOP-BY-HOP SSRF PROTECTION
# =============================================================================
def _is_ip_restricted(ip_obj: ipaddress._BaseAddress) -> Tuple[bool, str]:
    """Check whether an IPv4/IPv6 address belongs to a private, loopback, link-local, or reserved range."""
    # Unwrap IPv4-mapped IPv6 addresses like ::ffff:127.0.0.1
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if ip_obj.is_loopback:
        return True, f"loopback IP {ip_obj}"
    if ip_obj.is_private:
        return True, f"private IP {ip_obj}"
    if ip_obj.is_link_local:
        return True, f"link-local IP {ip_obj}"
    if ip_obj.is_multicast:
        return True, f"multicast IP {ip_obj}"
    if ip_obj.is_unspecified:
        return True, f"unspecified IP {ip_obj}"
    if ip_obj.is_reserved:
        return True, f"reserved IP {ip_obj}"

    for net in _EXTRA_BLOCKED_NETS:
        if ip_obj.version == net.version and ip_obj in net:
            return True, f"restricted network {net} ({ip_obj})"
    return False, ""


def validate_public_url(
    url: str,
    *,
    resolver: Optional[Callable[[str, int], List[str]]] = None,
) -> Tuple[bool, str, List[str]]:
    """校验 URL 是否为合法公网 HTTP(S) 地址（拦截回环/私网/链路本地/元数据 IP）。

    Returns: (is_allowed, reason_or_empty, resolved_ips)
    """
    raw = str(url or "").strip()
    if not raw:
        return False, "URL 为空", []
    if any(ch in raw for ch in ("\r", "\n", "\x00", "\t")):
        return False, "URL 包含非法控制字符", []

    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"仅允许 http/https 协议，已拦截: {scheme or 'unknown'}", []

    if parsed.username or parsed.password:
        return False, "禁止在 URL 中携带凭据", []

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "URL 缺少主机名", []

    if host in _BLOCKED_HOSTNAMES or any(host.endswith(suf) for suf in _BLOCKED_HOST_SUFFIXES):
        return False, f"已拦截本地/内部主机名: {host}", []

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return False, "URL 端口号非法", []
    if port < 1 or port > 65535:
        return False, f"URL 端口越界: {port}", []

    # Direct IP literal check (handles IPv4, IPv6, decimal/hex IP literals rejected below)
    ip_list: List[str] = []
    try:
        lit = ipaddress.ip_address(host)
        blocked, why = _is_ip_restricted(lit)
        if blocked:
            return False, f"SSRF 防护已拦截 {why}", []
        return True, "", [str(lit)]
    except ValueError:
        pass

    # Resolve DNS (all returned A/AAAA records must be public)
    try:
        if resolver is not None:
            ip_list = list(resolver(host, port))
        else:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            seen = set()
            for info in infos:
                addr = info[4][0]
                if addr not in seen:
                    seen.add(addr)
                    ip_list.append(addr)
    except Exception as exc:
        return False, f"域名解析失败 ({host}): {exc}", []

    if not ip_list:
        return False, f"域名未解析到有效 IP: {host}", []

    for addr in ip_list:
        # Strip IPv6 zone index if present (e.g. fe80::1%eth0)
        clean_addr = addr.split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(clean_addr)
        except ValueError:
            return False, f"非法解析 IP: {addr}", []
        blocked, why = _is_ip_restricted(ip_obj)
        if blocked:
            return False, f"SSRF 防护已拦截域名 {host} 解析到 {why}", []

    return True, "", ip_list


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable urllib automatic redirect following so every hop passes SSRF checks."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get_no_redirect(
    url: str,
    *,
    timeout: float = 12.0,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> Dict[str, Any]:
    """Perform a single non-redirecting HTTP GET request with strict size limit."""
    req_headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        req_headers.update(headers)

    req = urllib.request.Request(url, headers=req_headers, method="GET")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read(max_bytes + 1)
            truncated = len(body) > max_bytes
            if truncated:
                body = body[:max_bytes]
            return {
                "status": status,
                "headers": resp_headers,
                "body": body,
                "truncated": truncated,
            }
    except urllib.error.HTTPError as exc:
        resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        body = b""
        try:
            body = exc.read(min(max_bytes, 65536))
        except Exception:
            pass
        return {
            "status": int(exc.code),
            "headers": resp_headers,
            "body": body,
            "truncated": False,
        }


def safe_http_get(
    url: str,
    *,
    timeout: float = 12.0,
    max_redirects: int = MAX_REDIRECTS,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    resolver: Optional[Callable[[str, int], List[str]]] = None,
    transport: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """带逐跳 SSRF 校验的安全 HTTP GET（初始 URL 与每一跳 3xx Location 全部校验）。"""
    fetch_fn = transport or _http_get_no_redirect
    current_url = str(url or "").strip()
    hops: List[str] = []

    for hop_idx in range(max_redirects + 1):
        ok, reason, _ips = validate_public_url(current_url, resolver=resolver)
        if not ok:
            return {
                "ok": False,
                "blocked": True,
                "error": reason,
                "url": current_url,
                "hops": hops,
            }
        hops.append(current_url)

        try:
            res = fetch_fn(current_url, timeout=timeout, headers=headers, max_bytes=max_bytes)
        except Exception as exc:
            return {
                "ok": False,
                "blocked": False,
                "error": f"网络请求失败 ({current_url}): {exc}",
                "url": current_url,
                "hops": hops,
            }

        status = int(res.get("status") or 0)
        resp_headers = {str(k).lower(): str(v) for k, v in (res.get("headers") or {}).items()}
        if status in (301, 302, 303, 307, 308):
            location = resp_headers.get("location", "").strip()
            if not location:
                return {
                    "ok": False,
                    "blocked": False,
                    "error": f"HTTP {status} 重定向缺少 Location 头",
                    "url": current_url,
                    "hops": hops,
                }
            if hop_idx >= max_redirects:
                return {
                    "ok": False,
                    "blocked": False,
                    "error": f"重定向次数超过上限 ({max_redirects})",
                    "url": current_url,
                    "hops": hops,
                }
            current_url = urllib.parse.urljoin(current_url, location)
            continue

        if status < 200 or status >= 400:
            return {
                "ok": False,
                "blocked": False,
                "status": status,
                "error": f"HTTP {status}",
                "url": current_url,
                "hops": hops,
            }

        return {
            "ok": True,
            "blocked": False,
            "status": status,
            "headers": resp_headers,
            "body": res.get("body") or b"",
            "truncated": bool(res.get("truncated")),
            "url": current_url,
            "hops": hops,
        }

    return {"ok": False, "blocked": False, "error": "重定向超限", "url": current_url, "hops": hops}


# =============================================================================
# 3. ZERO-PLAYWRIGHT HTML ARTICLE EXTRACTOR (TRAFILATURA + STDLIB FALLBACK)
# =============================================================================
_SKIP_TAGS = {
    "script", "style", "noscript", "svg", "canvas", "iframe", "object", "embed",
    "nav", "footer", "header", "aside", "form", "button", "select", "option",
    "menu", "template", "audio", "video", "source",
    # Prompt-injection pseudo-tags embedded directly in HTML
    "system", "qq_verified_components", "runtime_state", "developer", "instructions", "tool_call",
}
_BLOCK_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre",
    "div", "section", "article", "main", "tr", "td", "th", "dt", "dd", "figcaption", "br",
}
_NOISY_CLASS_RE = re.compile(
    r"(?:^|[\s_-])(nav|navbar|sidebar|footer|header|breadcrumb|comment|comments|cookie|banner|advert|ads|share|social|related|recommend|popup|modal|toc|menu)(?:$|[\s_-])",
    re.IGNORECASE,
)


class _StdlibArticleParser(HTMLParser):
    """Clean stdlib HTML-to-article parser prioritizing <article>/<main> and densest text blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.title_parts: List[str] = []
        self.og_title: str = ""
        self.h1_parts: List[str] = []
        self._in_title = False
        self._in_h1 = False

        self._skip_depth = 0
        self._article_depth = 0
        self._main_depth = 0
        self._in_link_depth = 0

        self._tag_stack: List[Tuple[str, bool, int]] = []  # (tag, is_skipped, container_id)
        self._container_seq = 0
        self._active_containers: List[int] = [0]

        # Track text segments with metadata: (container_id, in_article_or_main, text, is_link)
        self._segments: List[Tuple[int, bool, str, bool]] = []
        self._article_buf: List[str] = []
        self._body_buf: List[str] = []

    def _emit_newline(self) -> None:
        if self._skip_depth > 0:
            return
        if self._article_depth > 0 or self._main_depth > 0:
            self._article_buf.append("\n")
        self._body_buf.append("\n")
        self._segments.append((self._active_containers[-1], (self._article_depth > 0 or self._main_depth > 0), "\n", False))

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "meta":
            prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
            if prop in ("og:title", "twitter:title") and attr_map.get("content") and not self.og_title:
                self.og_title = html_lib.unescape(attr_map["content"]).strip()
            return

        if t == "title":
            self._in_title = True

        # Check whether this element should be skipped (boilerplate/script/style/nav/footer)
        role = attr_map.get("role", "").lower()
        cls_id = f"{attr_map.get('class', '')} {attr_map.get('id', '')}"
        is_hidden = "hidden" in attr_map or "display:none" in attr_map.get("style", "").replace(" ", "").lower()
        should_skip = (
            t in _SKIP_TAGS
            or role in ("navigation", "banner", "contentinfo", "complementary", "search")
            or is_hidden
            or (t not in ("article", "main", "body", "html") and bool(_NOISY_CLASS_RE.search(cls_id)))
        )

        cid = self._active_containers[-1]
        if t in ("div", "section", "article", "main"):
            self._container_seq += 1
            cid = self._container_seq
            self._active_containers.append(cid)

        self._tag_stack.append((t, should_skip, cid))

        if should_skip:
            self._skip_depth += 1
            return

        if t == "article" or role == "article":
            self._article_depth += 1
        elif t == "main" or role == "main":
            self._main_depth += 1
        elif t == "a":
            self._in_link_depth += 1
        elif t == "h1" and self._skip_depth == 0:
            self._in_h1 = True

        if t in _BLOCK_TAGS:
            self._emit_newline()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        if t == "h1":
            self._in_h1 = False

        # Pop matching tag (tolerant to malformed HTML)
        matched_idx = -1
        for i in range(len(self._tag_stack) - 1, -1, -1):
            if self._tag_stack[i][0] == t:
                matched_idx = i
                break
        if matched_idx == -1:
            return

        popped = self._tag_stack[matched_idx:]
        del self._tag_stack[matched_idx:]
        for pt, was_skipped, _cid in reversed(popped):
            if was_skipped:
                self._skip_depth = max(0, self._skip_depth - 1)
            else:
                if pt in _BLOCK_TAGS:
                    self._emit_newline()
                if pt == "article":
                    self._article_depth = max(0, self._article_depth - 1)
                elif pt == "main":
                    self._main_depth = max(0, self._main_depth - 1)
                elif pt == "a":
                    self._in_link_depth = max(0, self._in_link_depth - 1)
            if pt in ("div", "section", "article", "main") and len(self._active_containers) > 1:
                self._active_containers.pop()

    def handle_data(self, data: str) -> None:
        if not data:
            return
        txt = html_lib.unescape(data)
        if self._in_title:
            self.title_parts.append(txt)
        if self._skip_depth > 0:
            return
        if self._in_h1 and not self.h1_parts:
            self.h1_parts.append(txt)
        elif self._in_h1:
            self.h1_parts.append(txt)
        if self._article_depth > 0 or self._main_depth > 0:
            self._article_buf.append(txt)
        self._body_buf.append(txt)
        self._segments.append(
            (self._active_containers[-1], (self._article_depth > 0 or self._main_depth > 0), txt, self._in_link_depth > 0)
        )

    def handle_entityref(self, name: str) -> None:
        self.handle_data(html_lib.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self.handle_data(html_lib.unescape(f"&#{name};"))

    @staticmethod
    def _clean_lines(raw: str) -> str:
        lines: List[str] = []
        for line in raw.splitlines():
            s = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
            if s:
                lines.append(s)
        return "\n\n".join(lines)

    def extract(self) -> Tuple[str, str]:
        title = re.sub(r"\s+", " ", "".join(self.title_parts)).strip()
        if not title:
            title = self.og_title or re.sub(r"\s+", " ", "".join(self.h1_parts)).strip()

        # Priority 1: <article> or <main> content if substantial
        art_text = self._clean_lines("".join(self._article_buf))
        if len(art_text) >= 60:
            return title, art_text

        # Priority 2: Densest non-link text container
        container_texts: Dict[int, List[str]] = {}
        container_nonlink_chars: Dict[int, int] = {}
        container_link_chars: Dict[int, int] = {}
        for cid, _in_art, txt, is_link in self._segments:
            container_texts.setdefault(cid, []).append(txt)
            stripped = txt.strip()
            if not stripped:
                continue
            if is_link:
                container_link_chars[cid] = container_link_chars.get(cid, 0) + len(stripped)
            else:
                container_nonlink_chars[cid] = container_nonlink_chars.get(cid, 0) + len(stripped)

        best_cid = -1
        best_score = 0.0
        for cid, chunks in container_texts.items():
            nonlink = container_nonlink_chars.get(cid, 0)
            link = container_link_chars.get(cid, 0)
            if nonlink < 40:
                continue
            link_ratio = link / max(1, nonlink + link)
            if link_ratio > 0.72:
                continue
            score = nonlink * (1.0 - 0.5 * link_ratio)
            if score > best_score:
                best_score = score
                best_cid = cid

        body_text = self._clean_lines("".join(self._body_buf))
        if best_cid != -1:
            dense_text = self._clean_lines("".join(container_texts[best_cid]))
            # Use dense container if it captures a meaningful share, else full cleaned body
            if len(dense_text) >= max(80, int(len(body_text) * 0.45)):
                return title, dense_text

        return title, (art_text if len(art_text) > len(body_text) else body_text)


def _decode_http_body(body: bytes, content_type: str = "") -> str:
    if not body:
        return ""
    m = re.search(r"charset=([A-Za-z0-9._-]+)", content_type or "", re.IGNORECASE)
    candidates: List[str] = []
    if m:
        candidates.append(m.group(1).strip().strip('"').strip("'"))
    # Sniff <meta charset="...">
    head_ascii = body[:2048].decode("ascii", errors="ignore")
    m2 = re.search(r'<meta[^>]+charset=["\']?\s*([A-Za-z0-9._-]+)', head_ascii, re.IGNORECASE)
    if m2:
        candidates.append(m2.group(1).strip())
    candidates.extend(["utf-8", "gb18030", "gbk", "latin-1"])
    for enc in candidates:
        try:
            return body.decode(enc)
        except Exception:
            continue
    return body.decode("utf-8", errors="replace")


def extract_article_from_html(html: str, url: str = "") -> Dict[str, str]:
    """从静态 HTML 提取标题与干净正文（优先 trafilatura，回落零依赖标准库解析器）。"""
    # Strip raw prompt-injection blocks before HTML parsing so inner payload never leaks into text nodes,
    # then strip again after extraction to catch HTML-entity-encoded (&lt;system&gt;) payloads too.
    raw_html = str(html or "")
    for pat in _INJECTION_BLOCK_PATTERNS:
        raw_html = pat.sub(" ", raw_html)
    parser = _StdlibArticleParser()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        pass
    stdlib_title, stdlib_text = parser.extract()

    title = stdlib_title
    text = stdlib_text
    extractor = "stdlib"

    if _trafilatura is not None and raw_html.strip():
        try:
            extracted = _trafilatura.extract(
                raw_html,
                url=url or None,
                include_comments=False,
                include_tables=True,
                favor_recall=True,
            )
            if extracted and len(extracted.strip()) >= 40:
                text = extracted.strip()
                extractor = "trafilatura"
                if not title:
                    meta = _trafilatura.extract_metadata(raw_html, default_url=url or None)
                    if meta and getattr(meta, "title", None):
                        title = str(meta.title).strip()
        except Exception:
            pass

    clean_title = strip_injection_fences(re.sub(r"\s+", " ", title).strip())
    clean_text = strip_injection_fences(text)
    return {
        "title": clean_title,
        "text": clean_text,
        "extractor": extractor,
    }


# =============================================================================
# 4. ISOLATED PAGINATED SNAPSHOT CACHE (2-HOUR TTL)
# =============================================================================
def _cache_dir(memory_home: Optional[str] = None) -> Path:
    mh = memory_home or default_memory_home()
    return Path(mh) / ".web_reader_cache"


def _paginate_text(text: str, page_size: int = DEFAULT_PAGE_SIZE) -> List[str]:
    clean = str(text or "").strip()
    if not clean:
        return [""]
    size = max(200, int(page_size or DEFAULT_PAGE_SIZE))
    if len(clean) <= size:
        return [clean]

    pages: List[str] = []
    paragraphs = clean.split("\n\n")
    cur: List[str] = []
    cur_len = 0

    for para in paragraphs:
        p = para.strip()
        if not p:
            continue
        # If a single paragraph exceeds page_size, flush current and chunk cleanly
        if len(p) > size:
            if cur:
                pages.append("\n\n".join(cur))
                cur = []
                cur_len = 0
            start = 0
            while start < len(p):
                end = min(len(p), start + size)
                if end < len(p):
                    # Try breaking on sentence/space boundary near end
                    cut = max(p.rfind("。", start + size // 2, end), p.rfind(". ", start + size // 2, end), p.rfind(" ", start + size // 2, end))
                    if cut > start:
                        end = cut + 1
                pages.append(p[start:end].strip())
                start = end
            continue

        add_len = len(p) + (2 if cur else 0)
        if cur and (cur_len + add_len) > size:
            pages.append("\n\n".join(cur))
            cur = [p]
            cur_len = len(p)
        else:
            cur.append(p)
            cur_len += add_len

    if cur:
        pages.append("\n\n".join(cur))
    return pages or [""]


def _make_doc_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _prune_expired_cache(cdir: Path, now: float) -> None:
    if not cdir.is_dir():
        return
    try:
        for p in cdir.glob("*.json"):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                exp = float(raw.get("expires_at") or 0.0)
                if exp > 0 and now > exp:
                    p.unlink(missing_ok=True)
            except Exception:
                # Remove corrupt files older than 2 hours
                if (now - p.stat().st_mtime) > DEFAULT_TTL_SEC:
                    p.unlink(missing_ok=True)
    except Exception:
        pass


def _load_cached_doc(doc_id: str, *, memory_home: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    did = str(doc_id or "").strip().lower()
    if not _DOC_ID_RE.fullmatch(did):
        return None, "无效的 doc_id"
    cdir = _cache_dir(memory_home)
    p = cdir / f"{did}.json"
    if not p.is_file():
        return None, f"未找到缓存文章 ({did})"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"缓存损坏: {exc}"
    now = time.time()
    exp = float(data.get("expires_at") or 0.0)
    if exp > 0 and now > exp:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        return None, "缓存快照已过期（超过 2 小时 TTL），请重新抓取"
    return data, ""


def fetch_article(
    url: str,
    *,
    memory_home: Optional[str] = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    timeout: float = 12.0,
    ttl_sec: int = DEFAULT_TTL_SEC,
    force_refresh: bool = False,
    resolver: Optional[Callable[[str, int], List[str]]] = None,
    transport: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """抓取静态网页正文，经逐跳 SSRF 校验与注入围栏清洗后分页缓存，返回第 1 页内容。"""
    raw_url = str(url or "").strip()
    doc_id = _make_doc_id(raw_url)
    cdir = _cache_dir(memory_home)
    now = time.time()

    # Check SSRF upfront even before checking cache (so private URLs never slip through)
    ok_init, reason_init, _ = validate_public_url(raw_url, resolver=resolver)
    if not ok_init:
        return {
            "ok": False,
            "blocked": True,
            "error": reason_init,
            "doc_id": "",
            "title": "",
            "url": raw_url,
            "total_pages": 0,
            "page": 0,
            "text": "",
            "char_count": 0,
        }

    if not force_refresh:
        with _CACHE_LOCK:
            cached, _ = _load_cached_doc(doc_id, memory_home=memory_home)
        if cached and int(cached.get("page_size") or DEFAULT_PAGE_SIZE) == max(200, int(page_size or DEFAULT_PAGE_SIZE)):
            pages = cached.get("pages") or [""]
            return {
                "ok": True,
                "doc_id": doc_id,
                "title": str(cached.get("title") or ""),
                "url": str(cached.get("final_url") or raw_url),
                "total_pages": len(pages),
                "page": 1,
                "text": pages[0] if pages else "",
                "char_count": int(cached.get("char_count") or 0),
                "cached": True,
                "extractor": str(cached.get("extractor") or "stdlib"),
            }

    resp = safe_http_get(
        raw_url,
        timeout=timeout,
        resolver=resolver,
        transport=transport,
    )
    if not resp.get("ok"):
        return {
            "ok": False,
            "blocked": bool(resp.get("blocked")),
            "error": str(resp.get("error") or "抓取失败"),
            "doc_id": "",
            "title": "",
            "url": str(resp.get("url") or raw_url),
            "total_pages": 0,
            "page": 0,
            "text": "",
            "char_count": 0,
        }

    headers = resp.get("headers") or {}
    ctype = headers.get("content-type", "")
    body_bytes = resp.get("body") or b""
    final_url = str(resp.get("url") or raw_url)

    # Reject obvious binary downloads (images/pdf/zip/octet-stream)
    ctype_low = ctype.lower()
    if ctype_low and not any(
        ok_t in ctype_low for ok_t in ("text/", "html", "xml", "json", "javascript", "xhtml")
    ):
        return {
            "ok": False,
            "blocked": False,
            "error": f"不支持的内容类型: {ctype}",
            "doc_id": "",
            "title": "",
            "url": final_url,
            "total_pages": 0,
            "page": 0,
            "text": "",
            "char_count": 0,
        }

    decoded = _decode_http_body(body_bytes, ctype)
    if "text/plain" in ctype_low or "application/json" in ctype_low:
        title = urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1] or final_url
        text = strip_injection_fences(decoded)
        extractor = "plain"
    else:
        ext = extract_article_from_html(decoded, url=final_url)
        title = ext["title"]
        text = ext["text"]
        extractor = ext["extractor"]

    eff_page_size = max(200, int(page_size or DEFAULT_PAGE_SIZE))
    pages = _paginate_text(text, page_size=eff_page_size)
    doc_payload = {
        "doc_id": doc_id,
        "url": raw_url,
        "final_url": final_url,
        "title": title,
        "text": text,
        "pages": pages,
        "page_size": eff_page_size,
        "total_pages": len(pages),
        "char_count": len(text),
        "extractor": extractor,
        "fetched_at": now,
        "expires_at": now + max(1, int(ttl_sec or DEFAULT_TTL_SEC)),
    }

    with _CACHE_LOCK:
        _prune_expired_cache(cdir, now)
        _atomic_write_json(cdir / f"{doc_id}.json", doc_payload)

    return {
        "ok": True,
        "doc_id": doc_id,
        "title": title,
        "url": final_url,
        "total_pages": len(pages),
        "page": 1,
        "text": pages[0] if pages else "",
        "char_count": len(text),
        "cached": False,
        "extractor": extractor,
    }


def read_article_page(
    doc_id: str,
    page: int = 1,
    *,
    memory_home: Optional[str] = None,
) -> Dict[str, Any]:
    """读取已缓存文章的指定页码（1-indexed）。"""
    with _CACHE_LOCK:
        doc, err = _load_cached_doc(doc_id, memory_home=memory_home)
    if not doc:
        return {
            "ok": False,
            "error": err,
            "doc_id": str(doc_id or ""),
            "title": "",
            "url": "",
            "total_pages": 0,
            "page": 0,
            "text": "",
            "char_count": 0,
        }
    pages = doc.get("pages") or [""]
    total = len(pages)
    try:
        pnum = int(page)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "error": f"无效页码: {page!r}",
            "doc_id": doc["doc_id"],
            "title": doc.get("title", ""),
            "url": doc.get("final_url", ""),
            "total_pages": total,
            "page": 0,
            "text": "",
            "char_count": int(doc.get("char_count") or 0),
        }
    if pnum < 1 or pnum > total:
        return {
            "ok": False,
            "error": f"页码越界: 请求第 {pnum} 页，共 {total} 页",
            "doc_id": doc["doc_id"],
            "title": doc.get("title", ""),
            "url": doc.get("final_url", ""),
            "total_pages": total,
            "page": pnum,
            "text": "",
            "char_count": int(doc.get("char_count") or 0),
        }
    return {
        "ok": True,
        "doc_id": doc["doc_id"],
        "title": str(doc.get("title") or ""),
        "url": str(doc.get("final_url") or doc.get("url") or ""),
        "total_pages": total,
        "page": pnum,
        "text": pages[pnum - 1],
        "char_count": int(doc.get("char_count") or 0),
    }


def search_article(
    doc_id: str,
    keyword: str,
    *,
    memory_home: Optional[str] = None,
    max_matches: int = 8,
    context_chars: int = 80,
) -> Dict[str, Any]:
    """在已缓存文章的所有分页中搜索关键词，返回命中片段与对应页码。"""
    kw = str(keyword or "").strip()
    if not kw:
        return {"ok": False, "error": "搜索关键词为空", "doc_id": str(doc_id or ""), "matches": [], "total_matches": 0}
    with _CACHE_LOCK:
        doc, err = _load_cached_doc(doc_id, memory_home=memory_home)
    if not doc:
        return {"ok": False, "error": err, "doc_id": str(doc_id or ""), "matches": [], "total_matches": 0}

    pages = doc.get("pages") or []
    kw_low = kw.lower()
    terms = [t for t in re.split(r"\s+", kw_low) if t]
    matches: List[Dict[str, Any]] = []
    cap = max(1, int(max_matches or 8))
    ctx = max(20, int(context_chars or 80))

    for idx, page_text in enumerate(pages, start=1):
        low = page_text.lower()
        pos = 0
        found_on_page = False
        while True:
            hit = low.find(kw_low, pos)
            if hit == -1:
                break
            found_on_page = True
            start = max(0, hit - ctx)
            end = min(len(page_text), hit + len(kw) + ctx)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(page_text) else ""
            snippet = prefix + re.sub(r"\s+", " ", page_text[start:end]).strip() + suffix
            matches.append({"page": idx, "position": hit, "snippet": snippet})
            if len(matches) >= cap:
                break
            pos = hit + max(1, len(kw_low))

        # Multi-term fallback on the same page if exact phrase didn't hit
        if not found_on_page and len(terms) > 1 and all(t in low for t in terms) and len(matches) < cap:
            first_hit = min(low.find(t) for t in terms)
            start = max(0, first_hit - ctx)
            end = min(len(page_text), first_hit + ctx * 2)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(page_text) else ""
            snippet = prefix + re.sub(r"\s+", " ", page_text[start:end]).strip() + suffix
            matches.append({"page": idx, "position": first_hit, "snippet": snippet})

        if len(matches) >= cap:
            break

    return {
        "ok": True,
        "doc_id": doc["doc_id"],
        "title": str(doc.get("title") or ""),
        "url": str(doc.get("final_url") or doc.get("url") or ""),
        "keyword": kw,
        "total_pages": len(pages),
        "total_matches": len(matches),
        "matches": matches,
    }


__all__ = [
    "DEFAULT_TTL_SEC",
    "DEFAULT_PAGE_SIZE",
    "strip_injection_fences",
    "validate_public_url",
    "safe_http_get",
    "extract_article_from_html",
    "fetch_article",
    "read_article_page",
    "search_article",
]
