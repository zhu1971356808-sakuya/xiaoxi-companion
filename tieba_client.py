#!/usr/bin/env python3
"""百度贴吧 App+Web 双通道客户端（tieba_client.py）。

设计要点（针对 2026 百度贴吧实盘风控）：
1. 读取优先走 App 签名接口（tiebac.baidu.com/c/f/frs/page, /c/f/pb/page, /c/f/pb/floor, /c/s/login, /c/u/feed/replyme），
   实测零网页滑块拦截、直接返回完整 1 楼正文、高清配图 URL、真实点赞数 agree_num、楼中楼上下文与作者头像 portrait；
2. 底层用 Windows 自带 curl.exe（--noproxy * + CREATE_NO_WINDOW），避开 Python TLS 指纹被判未登录，且 cookie 仅落私密文件不进命令行参数；
3. 写操作（发主贴 / 主楼回帖 / 回复楼中楼）优先 App Protobuf/签名接口，失败按需降级网页表单；
4. 风控硬熔断：一旦命中「百度安全验证」或验证码错误码，立即熔断冷却并向上层报错（绝不绕过验证码）；
5. 外部文本防注入清洗：剥离零宽/双向控制字符、转义定界符与围栏，确保楼层内容绝不能劫持沙箱主脑。
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import logging
import os
import random
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

log = logging.getLogger("xiaoxi-tieba-client")

DEFAULT_MEMORY_HOME = str(Path.home() / ".xiaoxi-memory")
MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; V2425A) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
)
APP_UA = "bdtb for Android 12.64.1.1"
PB_UA = "aiotieba/4.8.1"
WEB_BASE = "https://tieba.baidu.com"
APP_BASE = "https://tiebac.baidu.com"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_REQ_LOCK = threading.RLock()
_LAST_REQ_AT = 0.0
_MIN_REQ_GAP_SEC = 1.25
_FID_CACHE: Dict[str, str] = {}
_TBS_CACHE: Dict[str, Any] = {"value": "", "at": 0.0, "uid": 0, "name": "", "name_show": "", "portrait": ""}

# 验证码 / 严重风控错误码（一旦命中立刻熔断，绝不重试绕过）
_CAPTCHA_ERRNOS = {
    110001, 110002, 110003, 110004,
    220034, 220035, 220036,
    230308, 250004, 300003, 300004,
}
_CAPTCHA_TEXT_RE = re.compile(
    r"(百度安全验证|验证码|滑块|安全中心|操作过于频繁|异常行为|vcode|captcha|verify\s*code)",
    re.IGNORECASE,
)

# 外部不可信文本清洗（防控制符/标签逃逸/链接注入/广告词触发上游拒答）
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u2028\u2029\u202a-\u202e]")
_LINK_RE = re.compile(
    r"\bhttps?://\S+|\bwww\.[^\s，。！？、]+|\b(?:[A-Za-z0-9-]+\.)+(?:com|net|org|cn|xyz|top|cc|vip|info|io|me|tv|club|site|shop|online|live|pro|link|app|pw|ru|us|biz|fun|space|store|icu|wang|lol)(?:/[^\s，。！？、]*)?",
    re.IGNORECASE,
)
_MAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SMUT_RE = re.compile(
    r"色情|成人网|约炮|裸聊|黄网|黄片|招嫖|卖淫|博彩|赌场|时时彩|六合彩|\b(?:porn|onlyfans|viagra)\b",
    re.IGNORECASE,
)


class TiebaError(RuntimeError):
    def __init__(self, message: str, *, code: str = "ERROR", errno: int = 0, cooldown_until: float = 0.0):
        super().__init__(message)
        self.code = code
        self.errno = errno
        self.cooldown_until = cooldown_until


def tieba_dir(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    d = Path(memory_home) / "tieba"
    d.mkdir(parents=True, exist_ok=True)
    return d


def tmp_img_dir(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    d = tieba_dir(memory_home) / "tmp_imgs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(str(tmp), str(path))
                return
            except PermissionError:
                time.sleep(0.03 * (attempt + 1))
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def sanitize_remote(text: Any, max_len: int = 1600) -> str:
    s = str(text or "")
    s = _CTRL_RE.sub("", s)
    s = re.sub(r"```+", "'''", s)
    s = re.sub(r"</?\s*untrusted_tieba_data\s*>", "[tag]", s, flags=re.IGNORECASE)
    s = re.sub(r"</?\s*stranger_comment\s*>", "[tag]", s, flags=re.IGNORECASE)
    s = _MAIL_RE.sub("[邮箱]", s)
    s = _LINK_RE.sub("[链接]", s)
    s = _SMUT_RE.sub("[已过滤]", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()[:max_len]


# ---------------------------------------------------------------------------
# 凭据管理（仅存本地 .xiaoxi-memory/tieba/credentials.json，绝不入日志与仓库）
# ---------------------------------------------------------------------------

def _cred_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return tieba_dir(memory_home) / "credentials.json"


def _jar_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return tieba_dir(memory_home) / "jar.txt"


def parse_cookie_input(raw: str) -> Dict[str, str]:
    s = str(raw or "").strip()
    if not s:
        raise ValueError("Cookie / BDUSS 为空")
    if re.match(r"^(?:ssh-|-----BEGIN)", s, re.IGNORECASE):
        raise ValueError("这看起来像密钥文件，不是贴吧 BDUSS")
    kv: Dict[str, str] = {}
    if "=" in s:
        for seg in re.split(r"[;\n]+", s):
            seg = seg.strip()
            if "=" not in seg:
                continue
            k, v = seg.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v:
                kv[k] = v
    else:
        val = re.sub(r"\s+", "", s)
        kv["BDUSS"] = val
    bduss = kv.get("BDUSS") or kv.get("bduss") or ""
    stoken = kv.get("STOKEN") or kv.get("stoken") or ""
    if not bduss or len(bduss) < 40 or any(ch.isspace() for ch in bduss):
        raise ValueError(f"未识别到有效 BDUSS（当前长度 {len(bduss)}），请粘贴完整的 BDUSS 值或整串 Cookie")
    out = {"BDUSS": bduss}
    if stoken:
        out["STOKEN"] = stoken
    return out


def save_credentials(raw_cookie: str, memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    parsed = parse_cookie_input(raw_cookie)
    data = {
        "BDUSS": parsed["BDUSS"],
        "STOKEN": parsed.get("STOKEN", ""),
        "updated_at": time.time(),
    }
    _atomic_write_json(_cred_path(memory_home), data)
    _sync_cookie_jar(memory_home, data)
    # 失效内存 TBS 缓存，强制重新核验
    with _REQ_LOCK:
        _TBS_CACHE["value"] = ""
        _TBS_CACHE["at"] = 0.0
    return {"ok": True, "has_bduss": True, "has_stoken": bool(data["STOKEN"])}


def load_credentials(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, str]:
    d = _read_json(_cred_path(memory_home), {})
    if not isinstance(d, dict):
        return {"BDUSS": "", "STOKEN": ""}
    return {
        "BDUSS": str(d.get("BDUSS") or "").strip(),
        "STOKEN": str(d.get("STOKEN") or "").strip(),
    }


def has_credentials(memory_home: str = DEFAULT_MEMORY_HOME) -> bool:
    return bool(load_credentials(memory_home).get("BDUSS"))


def clear_credentials(memory_home: str = DEFAULT_MEMORY_HOME) -> None:
    for p in (_cred_path(memory_home), _jar_path(memory_home)):
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass
    with _REQ_LOCK:
        _TBS_CACHE["value"] = ""
        _TBS_CACHE["at"] = 0.0


def _sync_cookie_jar(memory_home: str, creds: Optional[Dict[str, str]] = None) -> Path:
    jp = _jar_path(memory_home)
    c = creds if creds is not None else load_credentials(memory_home)
    lines: List[str] = []
    if jp.is_file():
        try:
            lines = [ln for ln in jp.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        except Exception:
            lines = []
    # 重写 BDUSS / STOKEN 行，保留百度种下的其他会话 cookie
    filtered = []
    for ln in lines:
        parts = ln.split("\t")
        if len(parts) >= 7 and parts[5] in ("BDUSS", "STOKEN"):
            continue
        filtered.append(ln)
    if c.get("BDUSS"):
        filtered.append(f".baidu.com\tTRUE\t/\tFALSE\t4102444800\tBDUSS\t{c['BDUSS']}")
    if c.get("STOKEN"):
        filtered.append(f".baidu.com\tTRUE\t/\tFALSE\t4102444800\tSTOKEN\t{c['STOKEN']}")
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text("\n".join(filtered) + ("\n" if filtered else ""), encoding="utf-8")
    return jp


# ---------------------------------------------------------------------------
# 验证码 / 风控熔断器（撞验证立刻停手，绝不绕过）
# ---------------------------------------------------------------------------

def _breaker_path(memory_home: str = DEFAULT_MEMORY_HOME) -> Path:
    return tieba_dir(memory_home) / "breaker.json"


def read_breaker(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    d = _read_json(_breaker_path(memory_home), {})
    if not isinstance(d, dict):
        return {"tripped": False, "until": 0.0, "remaining_sec": 0, "reason": ""}
    until = float(d.get("until") or 0.0)
    rem = max(0, int(until - time.time()))
    return {
        "tripped": rem > 0,
        "until": until,
        "remaining_sec": rem,
        "reason": str(d.get("reason") or "") if rem > 0 else "",
    }


def trip_breaker(reason: str, minutes: int = 90, memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    until = time.time() + max(5, int(minutes)) * 60
    data = {"until": until, "reason": str(reason or "触发贴吧风控/验证码")[:160], "tripped_at": time.time()}
    _atomic_write_json(_breaker_path(memory_home), data)
    log.warning("🛑 贴吧风控熔断触发 (%d 分钟): %s", minutes, data["reason"])
    return read_breaker(memory_home)


def clear_breaker(memory_home: str = DEFAULT_MEMORY_HOME) -> None:
    p = _breaker_path(memory_home)
    if p.is_file():
        try:
            p.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 底层 curl.exe 传输（零黑窗、直连不走代理、限频间隔、敏感参数不进日志）
# ---------------------------------------------------------------------------

def _wait_rate_gap() -> None:
    global _LAST_REQ_AT
    with _REQ_LOCK:
        now = time.monotonic()
        gap = now - _LAST_REQ_AT
        if gap < _MIN_REQ_GAP_SEC:
            time.sleep(_MIN_REQ_GAP_SEC - gap)
        _LAST_REQ_AT = time.monotonic()


def _curl_run(args: Sequence[str], *, timeout: float = 22.0) -> Tuple[int, bytes, bytes]:
    clean = [str(a).replace("\x00", "") for a in args]
    proc = subprocess.run(
        ["curl.exe", *clean],
        capture_output=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    return proc.returncode, proc.stdout or b"", proc.stderr or b""


def _app_sign(params: Dict[str, str]) -> str:
    raw = "".join(f"{k}={params[k]}" for k in sorted(params.keys())) + "tiebaclient!!!"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _app_post_json(
    path: str,
    params: Dict[str, Any],
    *,
    memory_home: str = DEFAULT_MEMORY_HOME,
    check_breaker: bool = True,
) -> Dict[str, Any]:
    if check_breaker:
        br = read_breaker(memory_home)
        if br["tripped"]:
            raise TiebaError(
                f"贴吧风控熔断中（剩余 {max(1, br['remaining_sec'] // 60)} 分钟：{br['reason']}）",
                code="COOLDOWN",
                cooldown_until=br["until"],
            )
    _wait_rate_gap()
    p = {str(k): str(v) for k, v in params.items() if v is not None}
    p.setdefault("_client_version", "12.64.1.1")
    p["sign"] = _app_sign(p)
    # 通过临时文件传表单体（--data-binary @file），彻底避免 BDUSS 出现在进程 argv 里
    encoded = urllib.parse.urlencode(p).encode("utf-8")
    tmp_f = tieba_dir(memory_home) / f".req-{os.getpid()}-{uuid.uuid4().hex[:8]}.form"
    try:
        tmp_f.write_bytes(encoded)
        rc, out_b, err_b = _curl_run(
            [
                "-s", "-S", "--noproxy", "*", "--compressed", "--max-time", "20",
                "-X", "POST",
                "-A", APP_UA,
                "-H", "Content-Type: application/x-www-form-urlencoded",
                "--data-binary", f"@{tmp_f}",
                f"{APP_BASE}{path}",
            ],
            timeout=25.0,
        )
    finally:
        try:
            tmp_f.unlink()
        except OSError:
            pass
    if rc != 0:
        raise TiebaError(f"贴吧 App 请求失败 (curl={rc}): {err_b.decode('utf-8', errors='ignore')[:100]}", code="NET")
    txt = out_b.decode("utf-8", errors="replace")
    if _CAPTCHA_TEXT_RE.search(txt[:400]) and "{" not in txt[:40]:
        br = trip_breaker("App 接口返回安全验证页面", memory_home=memory_home)
        raise TiebaError("触发贴吧安全验证，已自动熔断暂停", code="CAPTCHA", cooldown_until=br["until"])
    try:
        j = json.loads(txt)
    except Exception as exc:
        raise TiebaError(f"贴吧 App 返回非 JSON: {txt[:120]}", code="PARSE") from exc
    return j if isinstance(j, dict) else {}


def _web_request(
    url: str,
    *,
    method: str = "GET",
    form: Optional[Dict[str, Any]] = None,
    referer: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> str:
    br = read_breaker(memory_home)
    if br["tripped"]:
        raise TiebaError(
            f"贴吧风控熔断中（剩余 {max(1, br['remaining_sec'] // 60)} 分钟：{br['reason']}）",
            code="COOLDOWN",
            cooldown_until=br["until"],
        )
    _wait_rate_gap()
    jp = _sync_cookie_jar(memory_home)
    args = [
        "-s", "-S", "-L", "--noproxy", "*", "--compressed", "--max-time", "22",
        "-A", MOBILE_UA,
        "-b", str(jp), "-c", str(jp),
        "-H", "Accept-Language: zh-CN,zh;q=0.9",
        "-H", f"Referer: {referer or WEB_BASE + '/'}",
    ]
    tmp_f: Optional[Path] = None
    try:
        if form is not None:
            encoded = urllib.parse.urlencode({str(k): str(v) for k, v in form.items()}).encode("utf-8")
            tmp_f = tieba_dir(memory_home) / f".web-{os.getpid()}-{uuid.uuid4().hex[:8]}.form"
            tmp_f.write_bytes(encoded)
            args.extend(["-X", method or "POST", "--data-binary", f"@{tmp_f}"])
        elif method and method.upper() != "GET":
            args.extend(["-X", method.upper()])
        args.append(url)
        rc, out_b, err_b = _curl_run(args, timeout=26.0)
    finally:
        if tmp_f is not None:
            try:
                tmp_f.unlink()
            except OSError:
                pass
    if rc != 0:
        raise TiebaError(f"贴吧网页请求失败 (curl={rc}): {err_b.decode('utf-8', errors='ignore')[:100]}", code="NET")
    txt = out_b.decode("utf-8", errors="replace")
    if "百度安全验证" in txt:
        br2 = trip_breaker("网页接口命中百度安全验证", memory_home=memory_home)
        raise TiebaError("触发百度安全验证，已自动熔断暂停", code="CAPTCHA", cooldown_until=br2["until"])
    return txt


# ---------------------------------------------------------------------------
# 最小手写 Protobuf（用于 App 发帖/回帖/楼中楼 /c/c/post/add?cmd=309731）
# ---------------------------------------------------------------------------

def _pb_varint(n: int) -> bytes:
    out = bytearray()
    v = int(n)
    if v < 0:
        v &= (1 << 64) - 1
    while v > 127:
        out.append((v & 127) | 128)
        v >>= 7
    out.append(v)
    return bytes(out)


def _pb_tag(no: int, wire: int) -> bytes:
    return _pb_varint((no << 3) | wire)


def _pb_int(no: int, n: int) -> bytes:
    return _pb_tag(no, 0) + _pb_varint(n)


def _pb_str(no: int, s: str) -> bytes:
    b = str(s).encode("utf-8")
    return _pb_tag(no, 2) + _pb_varint(len(b)) + b


def _pb_msg(no: int, b: bytes) -> bytes:
    return _pb_tag(no, 2) + _pb_varint(len(b)) + b


def _pb_read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    v = 0
    shift = 0
    p = pos
    n = len(buf)
    while p < n:
        b = buf[p]
        p += 1
        v |= (b & 127) << shift
        if not (b & 128):
            return v, p
        shift += 7
        if shift > 63:
            break
    return 0, p


def _pb_fields(buf: bytes) -> List[Tuple[int, int, Any]]:
    out: List[Tuple[int, int, Any]] = []
    p = 0
    n = len(buf)
    while p < n:
        tv, np = _pb_read_varint(buf, p)
        if np == p:
            break
        no, wire = tv >> 3, tv & 7
        p = np
        if wire == 0:
            v, p = _pb_read_varint(buf, p)
            out.append((no, wire, v))
        elif wire == 2:
            ln, p = _pb_read_varint(buf, p)
            out.append((no, wire, buf[p : p + ln]))
            p += ln
        elif wire == 1:
            p += 8
        elif wire == 5:
            p += 4
        else:
            break
    return out


def _encode_add_floor(
    *,
    tid: int,
    fid: int,
    kw: str,
    content: str,
    tbs: str,
    bduss: str,
    name_show: str = "",
) -> bytes:
    common = b"".join([
        _pb_int(1, 2),
        _pb_str(2, "22.12.1.0"),
        _pb_str(10, bduss),
        _pb_str(11, tbs),
    ])
    parts = [
        _pb_msg(1, common),
        _pb_str(4, tbs),
        _pb_str(19, content),
        _pb_str(26, str(fid)),
        _pb_str(30, kw),
        _pb_str(45, str(tid)),
        _pb_str(48, "0"),
        _pb_str(6, "1"),
        _pb_str(18, "1"),
        _pb_str(16, "12"),
        _pb_str(55, "13"),
    ]
    if name_show:
        parts.append(_pb_str(58, name_show))
    return _pb_msg(1, b"".join(parts))


def _encode_add_sub_post(
    *,
    tid: int,
    fid: int,
    kw: str,
    content: str,
    tbs: str,
    bduss: str,
    quote_id: int,
    sub_post_id: int = 0,
    reply_uid: int = 0,
    name_show: str = "",
) -> bytes:
    common = b"".join([
        _pb_int(1, 2),
        _pb_str(2, "22.12.1.0"),
        _pb_str(10, bduss),
        _pb_str(11, tbs),
    ])
    parts = [
        _pb_msg(1, common),
        _pb_str(4, tbs),
        _pb_str(19, content),
        _pb_str(26, str(fid)),
        _pb_str(30, kw),
        _pb_str(45, str(tid)),
        _pb_str(46, str(quote_id)),
        _pb_str(49, str(quote_id)),
        _pb_str(50, str(sub_post_id)),
        _pb_str(20, str(reply_uid)),
        _pb_str(48, "0"),
        _pb_str(6, "1"),
        _pb_str(18, "1"),
        _pb_str(16, "12"),
    ]
    if name_show:
        parts.append(_pb_str(58, name_show))
    return _pb_msg(1, b"".join(parts))


def _parse_add_post_pb(buf: bytes) -> Dict[str, Any]:
    errno = 0
    errmsg = ""
    pid = ""
    for no, wire, val in _pb_fields(buf):
        if no == 1 and wire == 2:
            for eno, ewire, eval_ in _pb_fields(val):
                if eno == 1 and ewire == 0:
                    errno = int(eval_)
                elif eno == 2 and ewire == 2:
                    errmsg = eval_.decode("utf-8", errors="replace")
        elif no == 2 and wire == 2:
            for dno, dwire, dval in _pb_fields(val):
                if dno == 3 and dwire == 2:
                    pid = dval.decode("utf-8", errors="replace")
    return {"errno": errno, "errmsg": errmsg, "pid": pid}


def _pb_post(path: str, payload: bytes, *, memory_home: str = DEFAULT_MEMORY_HOME) -> bytes:
    br = read_breaker(memory_home)
    if br["tripped"]:
        raise TiebaError(
            f"贴吧风控熔断中（剩余 {max(1, br['remaining_sec'] // 60)} 分钟：{br['reason']}）",
            code="COOLDOWN",
            cooldown_until=br["until"],
        )
    _wait_rate_gap()
    tmp_f = tieba_dir(memory_home) / f".pb-{os.getpid()}-{uuid.uuid4().hex[:8]}.bin"
    try:
        tmp_f.write_bytes(payload)
        rc, out_b, err_b = _curl_run(
            [
                "-s", "-S", "--noproxy", "*", "--compressed", "--max-time", "22",
                "-X", "POST",
                "-A", PB_UA,
                "-H", "x_bd_data_type: protobuf",
                "-H", "Host: tiebac.baidu.com",
                "-F", f"data=@{tmp_f};filename=file",
                f"{APP_BASE}{path}",
            ],
            timeout=26.0,
        )
    finally:
        try:
            tmp_f.unlink()
        except OSError:
            pass
    if rc != 0:
        raise TiebaError(f"贴吧 Protobuf 请求失败 (curl={rc}): {err_b.decode('utf-8', errors='ignore')[:100]}", code="NET")
    return out_b


# ---------------------------------------------------------------------------
# 登录校验与 TBS 获取
# ---------------------------------------------------------------------------

def verify_login(memory_home: str = DEFAULT_MEMORY_HOME, *, force: bool = False) -> Dict[str, Any]:
    creds = load_credentials(memory_home)
    bduss = creds.get("BDUSS", "")
    if not bduss:
        return {"logged_in": False, "error": "尚未配置贴吧 BDUSS（用 `/tieba cookie <BDUSS>` 私聊配置）"}
    with _REQ_LOCK:
        if (not force) and _TBS_CACHE.get("value") and (time.time() - float(_TBS_CACHE.get("at") or 0.0) < 480.0):
            return {
                "logged_in": True,
                "tbs": _TBS_CACHE["value"],
                "uid": _TBS_CACHE["uid"],
                "name": _TBS_CACHE["name"],
                "name_show": _TBS_CACHE["name_show"],
                "portrait": _TBS_CACHE["portrait"],
            }

    # 优先走 App /c/s/login（不吃网页端 IP 滑块）
    try:
        j = _app_post_json("/c/s/login", {"bdusstoken": bduss}, memory_home=memory_home)
        err_c = int(j.get("error_code") or 0)
        if err_c == 0 and isinstance(j.get("user"), dict):
            u = j["user"]
            anti = j.get("anti") if isinstance(j.get("anti"), dict) else {}
            tbs_val = str(anti.get("tbs") or "").strip()
            uid = int(u.get("id") or 0)
            name = str(u.get("name") or "")
            name_show = str(u.get("name_show") or name or "")
            portrait = str(u.get("portrait") or "")
            if tbs_val and uid:
                with _REQ_LOCK:
                    _TBS_CACHE.update({
                        "value": tbs_val,
                        "at": time.time(),
                        "uid": uid,
                        "name": name,
                        "name_show": name_show,
                        "portrait": portrait,
                    })
                return {
                    "logged_in": True,
                    "tbs": tbs_val,
                    "uid": uid,
                    "name": name,
                    "name_show": name_show,
                    "portrait": portrait,
                }
        err_msg = str(j.get("error_msg") or f"error_code={err_c}")
        if err_c in _CAPTCHA_ERRNOS or _CAPTCHA_TEXT_RE.search(err_msg):
            br = trip_breaker(f"登录核验触发风控: {err_msg}", memory_home=memory_home)
            raise TiebaError(err_msg, code="CAPTCHA", errno=err_c, cooldown_until=br["until"])
        return {"logged_in": False, "error": f"贴吧登录态失效 ({err_c}: {err_msg})"}
    except TiebaError:
        raise
    except Exception as exc:
        log.debug("App /c/s/login 失败，回退 dc/common/tbs: %s", exc)

    # 兜底网页 /dc/common/tbs
    txt = _web_request(f"{WEB_BASE}/dc/common/tbs", memory_home=memory_home)
    try:
        jw = json.loads(txt)
    except Exception:
        return {"logged_in": False, "error": "dc/common/tbs 未返回 JSON"}
    if str(jw.get("is_login") or "0") != "1" or not jw.get("tbs"):
        return {"logged_in": False, "error": "BDUSS 未通过登录态验证 (is_login=0)"}
    tbs_val = str(jw["tbs"])
    with _REQ_LOCK:
        _TBS_CACHE.update({"value": tbs_val, "at": time.time()})
    return {"logged_in": True, "tbs": tbs_val, "uid": int(_TBS_CACHE.get("uid") or 0), "name": "", "name_show": "", "portrait": ""}


def _require_tbs(memory_home: str = DEFAULT_MEMORY_HOME) -> Dict[str, Any]:
    info = verify_login(memory_home)
    if not info.get("logged_in") or not info.get("tbs"):
        raise TiebaError(str(info.get("error") or "贴吧未登录"), code="NOT_LOGIN")
    return info


# ---------------------------------------------------------------------------
# 只读读取：吧帖子列表 / 完整贴文（含 1 楼全文+全图+热评+楼中楼）/ 楼中楼 / 回复通知
# ---------------------------------------------------------------------------

def _extract_content_and_images(content_arr: Any) -> Tuple[str, List[str]]:
    texts: List[str] = []
    imgs: List[str] = []
    if not isinstance(content_arr, list):
        return "", []
    for seg in content_arr:
        if not isinstance(seg, dict):
            continue
        t = str(seg.get("type") or "")
        if t == "3":
            u = str(seg.get("origin_src") or seg.get("big_cdn_src") or seg.get("cdn_src") or seg.get("src") or "").strip()
            if u.startswith("//"):
                u = "https:" + u
            if u.startswith(("http://", "https://")) and "image_emoticon" not in u and "/editor/images/" not in u:
                if u not in imgs:
                    imgs.append(u)
        elif t == "2":
            emo = str(seg.get("c") or seg.get("text") or "").strip()
            if emo:
                texts.append(f"[{emo}]")
        elif t == "4":
            at_txt = str(seg.get("text") or "").strip()
            if at_txt:
                texts.append(at_txt)
        else:
            tx = str(seg.get("text") or "")
            if tx:
                texts.append(tx)
    return sanitize_remote("".join(texts), max_len=1600), imgs


def list_bar(
    kw: str,
    *,
    pn: int = 1,
    rn: int = 25,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    bar_name = str(kw or "").strip().rstrip("吧")
    if not bar_name:
        raise TiebaError("吧名不能为空", code="BAD_ARG")
    creds = load_credentials(memory_home)
    params: Dict[str, Any] = {
        "kw": bar_name,
        "pn": str(max(1, int(pn))),
        "rn": str(max(5, min(50, int(rn)))),
    }
    if creds.get("BDUSS"):
        params["BDUSS"] = creds["BDUSS"]
    j = _app_post_json("/c/f/frs/page", params, memory_home=memory_home)
    err_c = int(j.get("error_code") or 0)
    if err_c != 0:
        raise TiebaError(f"读取「{bar_name}吧」列表失败 ({err_c}): {j.get('error_msg') or ''}", code="API", errno=err_c)
    forum = j.get("forum") if isinstance(j.get("forum"), dict) else {}
    fid = str(forum.get("id") or "")
    real_kw = str(forum.get("name") or bar_name)
    if fid:
        _FID_CACHE[bar_name] = fid
        _FID_CACHE[real_kw] = fid

    user_map: Dict[str, Dict[str, Any]] = {}
    for u in (j.get("user_list") or []):
        if isinstance(u, dict) and u.get("id"):
            user_map[str(u["id"])] = u

    threads: List[Dict[str, Any]] = []
    for it in (j.get("thread_list") or []):
        if not isinstance(it, dict):
            continue
        tid = str(it.get("id") or it.get("tid") or "").strip()
        if not tid or not tid.isdigit():
            continue
        is_top = str(it.get("is_top") or "0") == "1"
        is_live = str(it.get("is_livepost") or "0") == "1"
        if is_live:
            continue
        title = sanitize_remote(it.get("title") or "", max_len=120)
        abs_txt, abs_imgs = _extract_content_and_images(it.get("abstract") or [])
        if not title and not abs_txt:
            continue
        au = it.get("author") if isinstance(it.get("author"), dict) else user_map.get(str(it.get("author_id") or ""), {})
        threads.append({
            "tid": tid,
            "title": title or abs_txt[:40],
            "abstract": abs_txt[:200],
            "reply_num": int(it.get("reply_num") or 0),
            "view_num": int(it.get("view_num") or 0),
            "agree_num": int((it.get("agree") or {}).get("agree_num") or 0) if isinstance(it.get("agree"), dict) else 0,
            "is_top": is_top,
            "last_time": int(it.get("last_time_int") or 0),
            "author_id": int(au.get("id") or it.get("author_id") or 0),
            "author_name": sanitize_remote(au.get("name_show") or au.get("name") or "吧友", max_len=36),
            "has_image": bool(abs_imgs or (it.get("media") or [])),
            "url": f"{WEB_BASE}/p/{tid}",
        })
    return {"kw": real_kw, "fid": fid, "threads": threads}


def read_thread(
    tid: str,
    *,
    pn: int = 1,
    rn: int = 20,
    sort_hot: bool = False,
    with_floor: bool = True,
    floor_rn: int = 6,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    tid_s = str(tid or "").strip()
    if not tid_s.isdigit():
        raise TiebaError(f"无效帖子 ID: {tid_s}", code="BAD_ARG")
    creds = load_credentials(memory_home)
    params: Dict[str, Any] = {
        "kz": tid_s,
        "pn": str(max(1, int(pn))),
        "rn": str(max(5, min(30, int(rn)))),
        "r": "1" if sort_hot else "0",
        "with_floor": "1" if with_floor else "0",
        "floor_rn": str(max(0, min(10, int(floor_rn)))),
    }
    if creds.get("BDUSS"):
        params["BDUSS"] = creds["BDUSS"]
    j = _app_post_json("/c/f/pb/page", params, memory_home=memory_home)
    err_c = int(j.get("error_code") or 0)
    if err_c != 0:
        raise TiebaError(f"读取帖子 p/{tid_s} 失败 ({err_c}): {j.get('error_msg') or ''}", code="API", errno=err_c)

    forum = j.get("forum") if isinstance(j.get("forum"), dict) else {}
    thread = j.get("thread") if isinstance(j.get("thread"), dict) else {}
    page_info = j.get("page") if isinstance(j.get("page"), dict) else {}
    kw = sanitize_remote(forum.get("name") or "", max_len=40)
    fid = str(forum.get("id") or "")
    if kw and fid:
        _FID_CACHE[kw] = fid

    user_map: Dict[str, Dict[str, Any]] = {}
    for u in (j.get("user_list") or []):
        if isinstance(u, dict) and u.get("id"):
            user_map[str(u["id"])] = u

    floors: List[Dict[str, Any]] = []
    floor1_text = ""
    floor1_images: List[str] = []
    all_images: List[str] = []

    for post in (j.get("post_list") or []):
        if not isinstance(post, dict):
            continue
        fl_no = int(post.get("floor") or 0)
        pid = str(post.get("id") or "")
        au = post.get("author") if isinstance(post.get("author"), dict) else user_map.get(str(post.get("author_id") or ""), {})
        au_id = int(au.get("id") or post.get("author_id") or 0)
        au_name = sanitize_remote(au.get("name_show") or au.get("name") or f"吧友{au_id}", max_len=36)
        au_port = str(au.get("portrait") or "")
        likes = int((post.get("agree") or {}).get("agree_num") or 0) if isinstance(post.get("agree"), dict) else 0
        sub_cnt = int(post.get("sub_post_number") or 0)
        txt, imgs = _extract_content_and_images(post.get("content") or [])

        subs_out: List[Dict[str, Any]] = []
        raw_sub_box = post.get("sub_post_list")
        raw_subs = raw_sub_box.get("sub_post_list") if isinstance(raw_sub_box, dict) else []
        for sp in (raw_subs or []):
            if not isinstance(sp, dict):
                continue
            sp_au = sp.get("author") if isinstance(sp.get("author"), dict) else user_map.get(str(sp.get("author_id") or ""), {})
            sp_txt, _ = _extract_content_and_images(sp.get("content") or [])
            if not sp_txt:
                continue
            subs_out.append({
                "spid": str(sp.get("id") or ""),
                "author_id": int(sp_au.get("id") or sp.get("author_id") or 0),
                "author_name": sanitize_remote(sp_au.get("name_show") or sp_au.get("name") or "吧友", max_len=36),
                "author_portrait": str(sp_au.get("portrait") or ""),
                "text": sp_txt[:400],
                "time": int(sp.get("time") or 0),
            })

        if fl_no == 1:
            floor1_text = txt
            floor1_images = list(imgs)
        for im in imgs:
            if im not in all_images:
                all_images.append(im)

        floors.append({
            "pid": pid,
            "floor": fl_no,
            "author_id": au_id,
            "author_name": au_name,
            "author_portrait": au_port,
            "likes": likes,
            "sub_count": sub_cnt,
            "text": txt,
            "images": imgs,
            "subs": subs_out,
            "time": int(post.get("time") or 0),
        })

    return {
        "tid": tid_s,
        "kw": kw,
        "fid": fid,
        "title": sanitize_remote(thread.get("title") or "", max_len=140),
        "reply_num": int(thread.get("reply_num") or 0),
        "page": int(page_info.get("current_page") or pn),
        "total_page": int(page_info.get("total_page") or 1),
        "floor1_text": floor1_text,
        "floor1_images": floor1_images,
        "all_images": all_images[:12],
        "floors": floors,
        "url": f"{WEB_BASE}/p/{tid_s}",
    }


def get_sub_replies(
    tid: str,
    pid: str,
    *,
    pn: int = 1,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    creds = load_credentials(memory_home)
    params: Dict[str, Any] = {"kz": str(tid), "pid": str(pid), "pn": str(max(1, int(pn)))}
    if creds.get("BDUSS"):
        params["BDUSS"] = creds["BDUSS"]
    j = _app_post_json("/c/f/pb/floor", params, memory_home=memory_home)
    err_c = int(j.get("error_code") or 0)
    if err_c != 0:
        raise TiebaError(f"读取楼中楼失败 ({err_c}): {j.get('error_msg') or ''}", code="API", errno=err_c)
    parent_post = j.get("post") if isinstance(j.get("post"), dict) else {}
    p_txt, p_imgs = _extract_content_and_images(parent_post.get("content") or [])
    p_au = parent_post.get("author") if isinstance(parent_post.get("author"), dict) else {}
    subs: List[Dict[str, Any]] = []
    for sp in (j.get("subpost_list") or []):
        if not isinstance(sp, dict):
            continue
        au = sp.get("author") if isinstance(sp.get("author"), dict) else {}
        txt, _ = _extract_content_and_images(sp.get("content") or [])
        subs.append({
            "spid": str(sp.get("id") or ""),
            "author_id": int(au.get("id") or sp.get("author_id") or 0),
            "author_name": sanitize_remote(au.get("name_show") or au.get("name") or "吧友", max_len=36),
            "author_portrait": str(au.get("portrait") or ""),
            "text": txt[:500],
            "time": int(sp.get("time") or 0),
        })
    return {
        "tid": str(tid),
        "pid": str(parent_post.get("id") or pid),
        "floor": int(parent_post.get("floor") or 0),
        "parent_author": sanitize_remote(p_au.get("name_show") or p_au.get("name") or "吧友", max_len=36),
        "parent_author_id": int(p_au.get("id") or 0),
        "parent_portrait": str(p_au.get("portrait") or ""),
        "parent_text": p_txt,
        "parent_images": p_imgs,
        "subs": subs,
    }


def get_replyme(pn: int = 1, memory_home: str = DEFAULT_MEMORY_HOME) -> List[Dict[str, Any]]:
    creds = load_credentials(memory_home)
    if not creds.get("BDUSS"):
        return []
    j = _app_post_json(
        "/c/u/feed/replyme",
        {"BDUSS": creds["BDUSS"], "pn": str(max(1, int(pn)))},
        memory_home=memory_home,
    )
    err_c = int(j.get("error_code") or 0)
    if err_c != 0:
        raise TiebaError(f"拉取回复我的失败 ({err_c}): {j.get('error_msg') or ''}", code="API", errno=err_c)
    out: List[Dict[str, Any]] = []
    for it in (j.get("reply_list") or []):
        if not isinstance(it, dict):
            continue
        rep = it.get("replyer") if isinstance(it.get("replyer"), dict) else {}
        out.append({
            "kind": "reply",
            "fname": sanitize_remote(it.get("fname") or "", max_len=40),
            "tid": str(it.get("thread_id") or ""),
            "pid": str(it.get("post_id") or ""),
            "quote_pid": str(it.get("quote_pid") or ""),
            "is_floor": str(it.get("is_floor") or "0") == "1",
            "time": int(it.get("time") or 0),
            "title": sanitize_remote(it.get("title") or "", max_len=120),
            "content": sanitize_remote(it.get("content") or "", max_len=500),
            "quote_content": sanitize_remote(it.get("quote_content") or "", max_len=300),
            "replyer_id": int(rep.get("id") or 0),
            "replyer_name": sanitize_remote(rep.get("name_show") or rep.get("name") or "吧友", max_len=36),
            "replyer_portrait": str(rep.get("portrait") or ""),
        })
    return out


def get_atme(pn: int = 1, memory_home: str = DEFAULT_MEMORY_HOME) -> List[Dict[str, Any]]:
    creds = load_credentials(memory_home)
    if not creds.get("BDUSS"):
        return []
    j = _app_post_json(
        "/c/u/feed/atme",
        {"BDUSS": creds["BDUSS"], "pn": str(max(1, int(pn)))},
        memory_home=memory_home,
    )
    err_c = int(j.get("error_code") or 0)
    if err_c != 0:
        raise TiebaError(f"拉取 @我的 失败 ({err_c}): {j.get('error_msg') or ''}", code="API", errno=err_c)
    out: List[Dict[str, Any]] = []
    for it in (j.get("at_list") or []):
        if not isinstance(it, dict):
            continue
        rep = it.get("replyer") if isinstance(it.get("replyer"), dict) else {}
        out.append({
            "kind": "at",
            "fname": sanitize_remote(it.get("fname") or "", max_len=40),
            "tid": str(it.get("thread_id") or ""),
            "pid": str(it.get("post_id") or ""),
            "quote_pid": str(it.get("quote_pid") or ""),
            "is_floor": str(it.get("is_floor") or "0") == "1",
            "time": int(it.get("time") or 0),
            "title": sanitize_remote(it.get("title") or "", max_len=120),
            "content": sanitize_remote(it.get("content") or "", max_len=500),
            "quote_content": "",
            "replyer_id": int(rep.get("id") or 0),
            "replyer_name": sanitize_remote(rep.get("name_show") or rep.get("name") or "吧友", max_len=36),
            "replyer_portrait": str(rep.get("portrait") or ""),
        })
    return out


# ---------------------------------------------------------------------------
# 帖子配图下载（让主脑多模态真正亲眼看到贴吧图片，治盲回被钓鱼）
# ---------------------------------------------------------------------------

def _detect_img_ext(data: bytes) -> str:
    if len(data) < 12:
        return ""
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ""


def _gc_old_tmp_imgs(folder: Path, max_age_sec: float = 24 * 3600) -> None:
    now = time.time()
    try:
        for p in folder.iterdir():
            if p.is_file() and (now - p.stat().st_mtime) > max_age_sec:
                try:
                    p.unlink()
                except OSError:
                    pass
    except Exception:
        pass


def download_thread_images(
    urls: Sequence[str],
    *,
    max_images: int = 3,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> List[str]:
    folder = tmp_img_dir(memory_home)
    _gc_old_tmp_imgs(folder)
    saved: List[str] = []
    for raw_u in (urls or []):
        if len(saved) >= max_images:
            break
        u = str(raw_u or "").strip()
        if not u.startswith(("http://", "https://")):
            continue
        # 仅允许贴吧/百度合法图片域，防止 SSRF 到内网或奇怪域名
        host = (urllib.parse.urlparse(u).hostname or "").lower()
        if not (host.endswith(".baidu.com") or host.endswith(".bdstatic.com") or host.endswith(".bdimg.com")):
            continue
        h = hashlib.sha1(u.encode("utf-8")).hexdigest()[:14]
        existing = list(folder.glob(f"tb_{h}.*"))
        if existing and existing[0].is_file() and existing[0].stat().st_size > 200:
            saved.append(str(existing[0]))
            continue
        try:
            rc, out_b, _ = _curl_run(
                [
                    "-s", "-S", "-L", "--noproxy", "*", "--max-time", "12",
                    "--max-filesize", "6291456",
                    "-A", MOBILE_UA,
                    "-H", f"Referer: {WEB_BASE}/",
                    u,
                ],
                timeout=15.0,
            )
            if rc != 0 or not out_b or len(out_b) > 6 * 1024 * 1024:
                continue
            ext = _detect_img_ext(out_b)
            if not ext:
                continue
            dest = folder / f"tb_{h}{ext}"
            dest.write_bytes(out_b)
            saved.append(str(dest))
        except Exception as exc:
            log.debug("下载贴吧配图跳过 (%s): %s", u[:60], exc)
    return saved


# ---------------------------------------------------------------------------
# 有限写操作：主楼回帖 / 楼中楼回复 / 发新主贴（严格按返回码触发验证码熔断）
# ---------------------------------------------------------------------------

def _resolve_fid(kw: str, fid: str = "", memory_home: str = DEFAULT_MEMORY_HOME) -> str:
    if fid and str(fid).isdigit():
        return str(fid)
    bar = str(kw or "").strip().rstrip("吧")
    if bar in _FID_CACHE:
        return _FID_CACHE[bar]
    info = list_bar(bar, pn=1, rn=5, memory_home=memory_home)
    if not info.get("fid"):
        raise TiebaError(f"拿不到「{bar}吧」的 fid（吧名是否正确？）", code="NO_FID")
    return str(info["fid"])


def _check_write_errno(errno: int, errmsg: str, *, memory_home: str) -> None:
    if errno == 0:
        return
    if errno in _CAPTCHA_ERRNOS or _CAPTCHA_TEXT_RE.search(errmsg):
        br = trip_breaker(f"发帖/回帖命中风控 ({errno}: {errmsg})", memory_home=memory_home)
        raise TiebaError(f"贴吧风控拦截 ({errno}: {errmsg})，已自动熔断暂停", code="CAPTCHA", errno=errno, cooldown_until=br["until"])
    raise TiebaError(f"贴吧拒绝写入 ({errno}): {errmsg}", code="REJECTED", errno=errno)


def _prepare_upload_image_bytes(file_path: str) -> Tuple[bytes, int, int]:
    """准备待上传至贴吧 `/c/s/uploadPicture` 的标准 JPEG 字节与宽高（实测该接口拒收原生 GIF 报 210008，透明图自动白底合成转 JPEG）。"""
    p = Path(file_path)
    if not p.is_file():
        raise TiebaError(f"图片文件不存在: {file_path}", code="BAD_ARG")
    raw = p.read_bytes()
    if not raw:
        raise TiebaError("图片文件为空", code="BAD_ARG")
    ext = _detect_img_ext(raw) or p.suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
        raise TiebaError(f"不支持的图片格式: {ext or '未知'}", code="BAD_ARG")

    from PIL import Image
    import io

    with Image.open(io.BytesIO(raw)) as im:
        w, h = im.size
        if w <= 0 or h <= 0:
            raise TiebaError("图片尺寸无效", code="BAD_ARG")
        # 已是 <=4.5MB 的常规非渐进 JPEG 直接原样上传
        if ext in (".jpg", ".jpeg") and im.mode == "RGB" and len(raw) <= 4_500_000:
            return raw, int(w), int(h)
        # GIF / PNG / WebP / 超大图统一白底合成后转高质量 JPEG（超限时自动缩放到 1600px 内）
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            rgb = bg
        else:
            rgb = im.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=92, optimize=True)
        out = buf.getvalue()
        if len(out) > 4_500_000:
            scale = min(1600.0 / max(w, h), 0.85)
            nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
            rgb = rgb.resize((nw, nh), Image.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=86, optimize=True)
            out = buf.getvalue()
            w, h = nw, nh
        if len(out) > 5_000_000:
            raise TiebaError(f"图片压缩后仍超 5MB ({len(out)} bytes)", code="BAD_ARG")
        return out, int(w), int(h)


def upload_image(
    file_path: str,
    kw: str = "大肥鱼",
    *,
    save_origin: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    """通过贴吧 App 分片接口 `/c/s/uploadPicture` 上传本地图片，返回 `pic_id`/`width`/`height`/`url`/`tag`。"""
    br = read_breaker(memory_home)
    if br["tripped"]:
        raise TiebaError(
            f"贴吧风控熔断中（剩 {max(1, br['remaining_sec'] // 60)} 分钟：{br['reason']}）",
            code="COOLDOWN",
            cooldown_until=br["until"],
        )
    bduss = load_credentials(memory_home).get("BDUSS", "")
    if not bduss:
        raise TiebaError("尚未配置贴吧 BDUSS，无法上传图片", code="NOT_LOGIN")

    bar = str(kw or "大肥鱼").strip().rstrip("吧")
    data, w, h = _prepare_upload_image_bytes(file_path)
    chunk_size = 512000
    file_md5 = hashlib.md5(data).hexdigest()
    total_chunks = max(1, (len(data) + chunk_size - 1) // chunk_size)
    last_json: Dict[str, Any] = {}

    for idx in range(total_chunks):
        chunk_bytes = data[idx * chunk_size : (idx + 1) * chunk_size]
        is_fin = "1" if idx == total_chunks - 1 else "0"
        fields = {
            "BDUSS": bduss,
            "_client_type": "2",
            "_client_version": "12.64.1.1",
            "alt": "json",
            "chunkNo": str(idx + 1),
            "forum_name": bar,
            "groupId": "1",
            "height": str(h),
            "isFinish": is_fin,
            "is_bjh": "0",
            "pic_water_type": "0",
            "resourceId": f"{file_md5}{chunk_size}",
            "saveOrigin": "1" if save_origin else "0",
            "size": str(len(data)),
            "small_flow_fname": bar,
            "width": str(w),
        }
        fields["sign"] = _app_sign(fields)
        boundary = f"----XiaoXiTiebaPic{uuid.uuid4().hex[:14]}"
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{fields[k]}\r\n'.encode("utf-8")
            for k in sorted(fields.keys())
        ]
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="chunk"; filename="file"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
            + chunk_bytes
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)

        tmp_f = tempfile.NamedTemporaryFile(delete=False)
        try:
            tmp_f.write(body)
            tmp_f.close()
            _wait_rate_gap()
            rc, out, err = _curl_run(
                [
                    "-X", "POST",
                    "-A", APP_UA,
                    "-H", f"Content-Type: multipart/form-data; boundary={boundary}",
                    "--data-binary", f"@{tmp_f.name}",
                    f"{APP_BASE}/c/s/uploadPicture",
                ],
                timeout=30.0,
            )
        finally:
            try:
                os.unlink(tmp_f.name)
            except Exception:
                pass

        if rc != 0:
            raise TiebaError(f"贴吧传图网络失败 (curl={rc}): {err.decode('utf-8', 'replace')[:100]}", code="NET")
        txt = out.decode("utf-8", errors="replace").strip()
        if _CAPTCHA_TEXT_RE.search(txt):
            br_new = trip_breaker("贴吧传图命中安全验证", memory_home=memory_home)
            raise TiebaError("贴吧传图命中安全验证，已自动熔断暂停", code="CAPTCHA", cooldown_until=br_new["until"])
        try:
            last_json = json.loads(txt)
        except Exception:
            raise TiebaError(f"贴吧传图返回非 JSON: {txt[:120]}", code="PARSE")
        err_c = int(last_json.get("error_code") or 0)
        err_m = str(last_json.get("error_msg") or "")
        _check_write_errno(err_c, err_m, memory_home=memory_home)

    pic_id = str(last_json.get("picId") or "").strip()
    pic_info = last_json.get("picInfo") if isinstance(last_json.get("picInfo"), dict) else {}
    origin = pic_info.get("originPic") if isinstance(pic_info.get("originPic"), dict) else {}
    rw = str(origin.get("width") or w)
    rh = str(origin.get("height") or h)
    pic_url = str(origin.get("picUrl") or "")
    if not pic_id:
        raise TiebaError(f"贴吧传图未返回 picId: {str(last_json)[:160]}", code="API")
    return {
        "ok": True,
        "pic_id": pic_id,
        "width": rw,
        "height": rh,
        "url": pic_url,
        "tag": f"#(pic,{pic_id},{rw},{rh})",
    }


def _upload_and_append_images(
    text: str,
    images: Optional[Sequence[str]],
    *,
    kw: str,
    memory_home: str = DEFAULT_MEMORY_HOME,
    max_images: int = 3,
) -> Tuple[str, List[Dict[str, Any]]]:
    uploaded: List[Dict[str, Any]] = []
    tags: List[str] = []
    for raw_p in list(images or [])[:max_images]:
        sp = str(raw_p or "").strip()
        if not sp:
            continue
        info = upload_image(sp, kw=kw, memory_home=memory_home)
        uploaded.append(info)
        tags.append(info["tag"])
    if not tags:
        return text, uploaded
    merged = (f"{text}\n" if text else "") + "\n".join(tags)
    return merged, uploaded


def reply_floor(
    *,
    kw: str,
    tid: str,
    content: str,
    fid: str = "",
    images: Optional[Sequence[str]] = None,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    text = str(content or "").strip()
    img_list = [str(x).strip() for x in (images or []) if str(x).strip()][:3]
    min_len = 1 if img_list else 2
    if len(text) < min_len or len(text) > 500:
        raise TiebaError(f"回帖字数不合法 ({len(text)})", code="BAD_ARG")
    bar = str(kw or "").strip().rstrip("吧")
    fid_s = _resolve_fid(bar, fid, memory_home=memory_home)
    auth = _require_tbs(memory_home)
    bduss = load_credentials(memory_home)["BDUSS"]
    final_text, uploaded_imgs = _upload_and_append_images(text, img_list, kw=bar, memory_home=memory_home)

    # 1. 优先 App Protobuf（不吃网页滑块，原生支持 #(pic,id,w,h) 与 #(滑稽) 黄豆表情）
    try:
        pb_body = _encode_add_floor(
            tid=int(tid),
            fid=int(fid_s),
            kw=bar,
            content=final_text,
            tbs=auth["tbs"],
            bduss=bduss,
            name_show=auth.get("name_show", ""),
        )
        raw_resp = _pb_post("/c/c/post/add?cmd=309731&format=protobuf", pb_body, memory_home=memory_home)
        parsed = _parse_add_post_pb(raw_resp)
        _check_write_errno(int(parsed["errno"]), str(parsed["errmsg"]), memory_home=memory_home)
        return {
            "ok": True,
            "channel": "app_pb",
            "kw": bar,
            "tid": str(tid),
            "pid": str(parsed.get("pid") or ""),
            "uploaded_images": [u.get("url") or u.get("pic_id") for u in uploaded_imgs],
        }
    except TiebaError as exc:
        if exc.code in ("CAPTCHA", "COOLDOWN", "NOT_LOGIN"):
            raise
        log.warning("App Protobuf 回帖失败 (%s)，尝试网页表单兜底", exc)

    # 2. 兜底网页表单（纯文字）
    body_txt = _web_request(
        f"{WEB_BASE}/f/commit/post/add",
        method="POST",
        form={
            "ie": "utf-8",
            "kw": bar,
            "fid": fid_s,
            "tid": str(tid),
            "tbs": auth["tbs"],
            "files": "[]",
            "content": text,
        },
        referer=f"{WEB_BASE}/p/{tid}",
        memory_home=memory_home,
    )
    try:
        j = json.loads(body_txt)
    except Exception:
        raise TiebaError(f"网页回帖返回异常: {body_txt[:120]}", code="PARSE")
    no = int(j.get("no") if j.get("no") is not None else -1)
    errmsg = str(j.get("error") or j.get("err_code") or "")
    _check_write_errno(no, errmsg, memory_home=memory_home)
    data = j.get("data") if isinstance(j.get("data"), dict) else {}
    return {"ok": True, "channel": "web", "kw": bar, "tid": str(tid), "pid": str(data.get("pid") or ""), "visible": data.get("is_post_visible", 1) != 0}


def reply_sub(
    *,
    kw: str,
    tid: str,
    quote_id: str,
    content: str,
    sub_post_id: str = "0",
    reply_uid: int = 0,
    reply_name: str = "",
    reply_portrait: str = "",
    fid: str = "",
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    text = str(content or "").strip()
    if len(text) < 2 or len(text) > 300:
        raise TiebaError(f"楼中楼字数不合法 ({len(text)})", code="BAD_ARG")
    bar = str(kw or "").strip().rstrip("吧")
    fid_s = _resolve_fid(bar, fid, memory_home=memory_home)
    auth = _require_tbs(memory_home)
    bduss = load_credentials(memory_home)["BDUSS"]

    spid_int = int(sub_post_id) if str(sub_post_id or "0").isdigit() else 0
    if spid_int > 0 and reply_name and reply_portrait:
        clean_nm = re.sub(r"[()（）]", "", str(reply_name)).strip()
        text = f"回复 #(reply, {reply_portrait}, {clean_nm}) :{text}"

    pb_body = _encode_add_sub_post(
        tid=int(tid),
        fid=int(fid_s),
        kw=bar,
        content=text,
        tbs=auth["tbs"],
        bduss=bduss,
        quote_id=int(quote_id),
        sub_post_id=spid_int,
        reply_uid=int(reply_uid or 0),
        name_show=auth.get("name_show", ""),
    )
    raw_resp = _pb_post("/c/c/post/add?cmd=309731&format=protobuf", pb_body, memory_home=memory_home)
    parsed = _parse_add_post_pb(raw_resp)
    _check_write_errno(int(parsed["errno"]), str(parsed["errmsg"]), memory_home=memory_home)
    return {
        "ok": True,
        "channel": "app_pb",
        "kw": bar,
        "tid": str(tid),
        "quote_id": str(quote_id),
        "pid": str(parsed.get("pid") or ""),
    }


def create_thread(
    *,
    kw: str,
    title: str,
    content: str,
    fid: str = "",
    images: Optional[Sequence[str]] = None,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    t = str(title or "").strip()
    c = str(content or "").strip()
    img_list = [str(x).strip() for x in (images or []) if str(x).strip()][:3]
    if len(t) < 4 or len(t) > 31:
        raise TiebaError(f"主贴标题需在 4~31 字（当前 {len(t)} 字）", code="BAD_ARG")
    min_c = 4 if img_list else 8
    if len(c) < min_c or len(c) > 2000:
        raise TiebaError(f"主贴正文需在 {min_c}~2000 字（当前 {len(c)} 字）", code="BAD_ARG")
    bar = str(kw or "").strip().rstrip("吧")
    fid_s = _resolve_fid(bar, fid, memory_home=memory_home)
    auth = _require_tbs(memory_home)
    bduss = load_credentials(memory_home)["BDUSS"]
    final_c, uploaded_imgs = _upload_and_append_images(c, img_list, kw=bar, memory_home=memory_home)

    # 1. 优先 App /c/c/thread/add（支持带图 #(pic,id,w,h) 与贴吧原生黄豆表情）
    try:
        j = _app_post_json(
            "/c/c/thread/add",
            {
                "BDUSS": bduss,
                "_client_type": "2",
                "_client_version": "12.64.1.1",
                "anonymous": "1",
                "content": final_c,
                "fid": fid_s,
                "is_ntitle": "0",
                "kw": bar,
                "tbs": auth["tbs"],
                "title": t,
                "vcode_tag": "12",
            },
            memory_home=memory_home,
        )
        err_c = int(j.get("error_code") or 0)
        err_m = str(j.get("error_msg") or "")
        _check_write_errno(err_c, err_m, memory_home=memory_home)
        tid_new = str(j.get("tid") or (j.get("thread") or {}).get("id") or "")
        pid_new = str(j.get("pid") or "")
        return {
            "ok": True,
            "channel": "app",
            "kw": bar,
            "fid": fid_s,
            "tid": tid_new,
            "pid": pid_new,
            "url": f"{WEB_BASE}/p/{tid_new}" if tid_new else "",
            "uploaded_images": [u.get("url") or u.get("pic_id") for u in uploaded_imgs],
        }
    except TiebaError as exc:
        if exc.code in ("CAPTCHA", "COOLDOWN", "NOT_LOGIN"):
            raise
        log.warning("App 发新帖失败 (%s)，尝试网页表单兜底", exc)

    # 2. 兜底网页表单 /f/commit/thread/add
    body_txt = _web_request(
        f"{WEB_BASE}/f/commit/thread/add",
        method="POST",
        form={
            "ie": "utf-8",
            "kw": bar,
            "fid": fid_s,
            "tbs": auth["tbs"],
            "title": t,
            "content": c,
            "rich_text": "1",
            "__type__": "thread",
        },
        referer=f"{WEB_BASE}/f?kw={urllib.parse.quote(bar)}",
        memory_home=memory_home,
    )
    try:
        jw = json.loads(body_txt)
    except Exception:
        raise TiebaError(f"网页发帖返回异常: {body_txt[:120]}", code="PARSE")
    no = int(jw.get("no") if jw.get("no") is not None else -1)
    errmsg = str(jw.get("error") or jw.get("err_code") or "")
    _check_write_errno(no, errmsg, memory_home=memory_home)
    data = jw.get("data") if isinstance(jw.get("data"), dict) else {}
    tid_new = str(data.get("tid") or "")
    return {
        "ok": True,
        "channel": "web",
        "kw": bar,
        "fid": fid_s,
        "tid": tid_new,
        "pid": str(data.get("pid") or ""),
        "url": f"{WEB_BASE}/p/{tid_new}" if tid_new else "",
    }
