"""小汐的多源真实刺激引擎（全部只读安全抓取，0 LLM Token）：
1. dsh-soul 记忆随机漫步（从 evolve.sqlite 只读抽老回忆触发联想）
2. B站双通道刷新（按兴趣词主动搜索 + B站全站热榜，合并去重每次最多 5 条）
3. GitHub 实用雷达（大肥鱼生态 / 与小汐自身能力相关 / AI Agent 前沿，按实用度评分筛选 + 只读 README）
4. 本地城市天气与温差/降雨微感知（Open-Meteo 公开接口）
"""
from __future__ import annotations

import base64
import json
import os
import random
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


def _build_opener() -> urllib.request.OpenerDirector:
    proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or ""
    if not proxy_url and os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled or 0) == 1 and str(server or "").strip():
                s = str(server).strip()
                proxy_url = s if "://" in s else f"http://{s}"
        except Exception:
            pass
    if proxy_url:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    return urllib.request.build_opener()


def _http_get_json(url: str, headers: Dict[str, str], timeout_sec: float = 8.0) -> Any:
    opener = _build_opener()
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


_DRY_TECH_REPLAY_KW = (
    "127.0.0.1",
    "netstat",
    "curl",
    "windowstyle",
    "shims",
    "pnpm",
    "sqlite",
    "config.json",
    "bubblespeed",
    "workbuddy",
    "codebuddy",
    "cortico-world",
    "breezeblue",
    "xi-api-key",
    "ip.net.coffee",
    "clash verge",
    "虚拟网卡",
    "高位端口",
    "动态端口",
    "插件市场",
    "技能根目录",
    "中转代理",
    "44.7.0",
    "pid ",
    "ssl",
    "danbooru",
    "auth.openai.com",
    "订单号",
    "client.js",
    "ungh.cc",
    "codeload",
    "哈基米执行",
    ".dsh 目录",
    "qq 桥在内存中",
    "历史会话会被自动归档",
)

_EMBEDDED_EVENT_DATE_RE = re.compile(
    r"^[^\d]{0,10}(202\d)[-/\u5e74](\d{1,2})[-/\u6708](\d{1,2})[\u65e5\u53f7]?(?:\s+(\d{1,2}):(\d{2}))?"
)


def format_memory_time_anchor(rec_ts: Any, claim_txt: str = "", now_ts: Optional[float] = None) -> str:
    """将记忆时间戳与文本中显式历史日期统一转成精确中文时间锚点（避免午夜跨日与导入日期错位）。"""
    import datetime
    import time

    now = float(now_ts if now_ts is not None else time.time())
    dt_now = datetime.datetime.fromtimestamp(now)

    # 1. 若记忆正文开头自带明确历史日期（如从 DSH 迁移的「2026-11-16 03:22 ...」），优先采用事件真实发生日而非导入日
    ev_dt: Optional[datetime.datetime] = None
    has_clock = True
    m = _EMBEDDED_EVENT_DATE_RE.search(str(claim_txt or "").strip())
    if m:
        try:
            yr, mo, da = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if m.group(4) is not None and m.group(5) is not None:
                ev_dt = datetime.datetime(yr, mo, da, int(m.group(4)), int(m.group(5)))
            else:
                ev_dt = datetime.datetime(yr, mo, da, 12, 0)
                has_clock = False
        except Exception:
            ev_dt = None

    if ev_dt is None:
        try:
            ts_val = float(rec_ts or 0)
            if ts_val > 1e12:
                ts_val /= 1000.0
            if ts_val > 1e9:
                ev_dt = datetime.datetime.fromtimestamp(ts_val)
        except Exception:
            ev_dt = None

    if ev_dt is None:
        return ""

    ev_ts = ev_dt.timestamp()
    raw_delta = now - ev_ts
    day_diff = (dt_now.date() - ev_dt.date()).days
    md_str = ev_dt.strftime("%m-%d")
    hm_str = ev_dt.strftime("%H:%M")

    def _period(h: int) -> str:
        if h < 6:
            return "凌晨"
        if h < 9:
            return "早上"
        if h < 12:
            return "上午"
        if h < 14:
            return "中午"
        if h < 18:
            return "下午"
        if h < 20:
            return "傍晚"
        return "晚上"

    if raw_delta < 0:
        if day_diff == 0:
            return f"[记忆时间：今天{_period(ev_dt.hour)} {md_str} {hm_str}] " if has_clock else f"[记忆时间：今天 {md_str}] "
        if day_diff == -1:
            return f"[记忆时间：明天{_period(ev_dt.hour)} {md_str} {hm_str}] " if has_clock else f"[记忆时间：明天 {md_str}] "
        if day_diff == -2:
            return f"[记忆时间：后天{_period(ev_dt.hour)} {md_str} {hm_str}] " if has_clock else f"[记忆时间：后天 {md_str}] "
        ymd_str = ev_dt.strftime("%Y-%m-%d")
        return f"[记忆时间：{ymd_str} {hm_str}] " if has_clock else f"[记忆时间：{ymd_str}] "

    delta_sec = max(0.0, raw_delta)
    if delta_sec < 3600 and has_clock:
        mins = max(1, int(delta_sec // 60))
        return f"[记忆时间：约{mins}分钟前 {md_str} {hm_str}] "
    if day_diff <= 0:
        hrs = max(1, int(round(delta_sec / 3600.0)))
        return f"[记忆时间：今天{_period(ev_dt.hour)} {md_str} {hm_str}（约{hrs}小时前）] " if has_clock else f"[记忆时间：今天 {md_str}] "
    if day_diff == 1:
        if has_clock and delta_sec < 10 * 3600 and ev_dt.hour >= 18:
            hrs = max(1, int(round(delta_sec / 3600.0)))
            return f"[记忆时间：昨晚 {md_str} {hm_str}（约{hrs}小时前）] "
        return f"[记忆时间：昨天{_period(ev_dt.hour)} {md_str} {hm_str}] " if has_clock else f"[记忆时间：昨天 {md_str}] "
    if day_diff == 2:
        return f"[记忆时间：前天{_period(ev_dt.hour)} {md_str} {hm_str}] " if has_clock else f"[记忆时间：前天 {md_str}] "
    return f"[记忆时间：{day_diff}天前 {md_str}] "


def sample_soul_memory(
    db_path: str,
    scope: str,
    recent_ids: List[str],
) -> Optional[Dict[str, str]]:
    """从 dsh-soul 只读库随机抽取一条有意思的活跃记忆节点，用于发呆联想（过滤枯燥排障与刚说过的话，附精确相对时间锚点）。"""
    if not db_path or not os.path.isfile(db_path):
        return None
    uri = f"file:{db_path.replace(os.sep, '/')}?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    try:
        import time

        now_ts = time.time()
        conn = sqlite3.connect(uri, uri=True, timeout=1.5)
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT id, kind, claim, created, recorded_at FROM node WHERE scope=? AND state='active' "
            "AND length(claim) >= 12 "
            "AND claim NOT LIKE '%[来源：%' AND claim NOT LIKE '%[本窗口%' AND claim NOT LIKE '%[跨场景%' "
            "AND claim NOT LIKE '【当前%' AND claim NOT LIKE '纠正（针对%' "
            "ORDER BY seen DESC, weight DESC, salience DESC LIMIT 160",
            (scope,),
        ).fetchall()
        recent_set = set(recent_ids or [])

        def _is_dry_tech(txt: str) -> bool:
            low = (txt or "").lower()
            return any(k in low for k in _DRY_TECH_REPLAY_KW)

        def _node_age_sec(r: Tuple[Any, ...]) -> float:
            raw = r[3] or r[4] or 0
            try:
                v = float(raw)
                if v > 1e12:
                    v /= 1000.0
                return max(0.0, now_ts - v) if v > 1e9 else 99999.0
            except Exception:
                return 99999.0

        # 过滤掉枯燥排障项以及 45 分钟内刚发生的记忆（刚聊过不算“记忆闪回”）
        filtered = [r for r in rows if not _is_dry_tech(str(r[2] or "")) and _node_age_sec(r) >= 2700]
        if not filtered:
            filtered = [r for r in rows if not _is_dry_tech(str(r[2] or ""))]
        if not filtered:
            filtered = rows
        candidates = [r for r in filtered if r[0] not in recent_set]
        if not candidates:
            candidates = filtered
        if not candidates:
            return None
        chosen = random.choice(candidates[:50])
        claim_txt = str(chosen[2] or "")[:200]
        rec_ts = chosen[3] or chosen[4]
        date_prefix = format_memory_time_anchor(rec_ts, claim_txt, now_ts=now_ts)
        return {"id": str(chosen[0]), "kind": str(chosen[1]), "claim": f"{date_prefix}{claim_txt}"}
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def fetch_bilibili_delta(
    interest_anchors: List[str],
    seen_bvids: List[str],
    max_items: int = 4,
    timeout_sec: float = 7.0,
    master_likes: Optional[List[str]] = None,
    master_dislikes: Optional[List[str]] = None,
    memory_home: str = "",
) -> Tuple[List[Dict[str, str]], List[str]]:
    """随缘双通道逛 B 站：B 站热榜 + 小汐自己的兴趣随缘搜（绝不刻意按老大喜好挑片；仅过滤避雷杂讯，刚好命中老大喜好时自动打标）。"""
    seen_set = set(seen_bvids or [])
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.bilibili.com/",
    }
    fresh: List[Dict[str, str]] = []
    new_bvids: List[str] = []

    try:
        from master_taste import (
            matches_dislike as _taste_matches_dislike,
            matches_likes as _taste_matches_likes,
            was_recently_recommended as _was_rec,
        )
    except Exception:
        _taste_matches_dislike = None
        _taste_matches_likes = None
        _was_rec = None

    kw_pool = [
        str(k).strip()
        for k in (interest_anchors or [])
        if str(k).strip()
        and len(str(k).strip()) >= 2
        and not (
            _taste_matches_dislike
            and _taste_matches_dislike(str(k), memory_home=memory_home, extra_dislikes=master_dislikes)
        )
    ]
    own_pool = list(dict.fromkeys(kw_pool + ["大肥鱼", "鲸鱼娘", "游戏", "动漫", "科技"]))
    chosen_kw = random.choice(own_pool) if own_pool else "大肥鱼"
    order_mode = random.choice(["totalrank", "pubdate", "click"])

    # 小汐自己自然逛 B 站：一半刷热门广场，一半按自己的兴趣随便搜（完全不按老大喜好刻意定向找）
    channels: List[Tuple[str, str, int]] = [
        (
            "B站热榜",
            "https://api.bilibili.com/x/web-interface/popular?ps=18&pn=1",
            2,
        ),
        (
            f"小汐随缘搜「{chosen_kw}」",
            f"https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={urllib.parse.quote(chosen_kw)}&order={order_mode}&page=1&page_size=10",
            2,
        ),
    ]
    if random.random() < 0.5:
        channels.reverse()

    for ch_idx, (src_label, url, quota) in enumerate(channels):
        if ch_idx > 0:
            time.sleep(0.35)
        got_in_channel = 0
        try:
            obj = _http_get_json(url, headers=headers, timeout_sec=timeout_sec)
            if obj.get("code") != 0:
                continue
            data = obj.get("data") or {}
            items = data.get("result") if "search/type" in url else data.get("list")
            if not isinstance(items, list):
                continue
            if "popular" in url:
                random.shuffle(items)
            for it in items:
                if not isinstance(it, dict):
                    continue
                bvid = str(it.get("bvid") or "").strip()
                title = str(it.get("title") or "").replace('<em class="keyword">', "").replace("</em>", "").strip()
                owner = (
                    (it.get("owner") or {}).get("name")
                    if isinstance(it.get("owner"), dict)
                    else it.get("author")
                ) or ""
                if not bvid or not title or bvid in seen_set or bvid in new_bvids:
                    continue
                filter_text = f"{title} {owner}"
                if _taste_matches_dislike is not None and _taste_matches_dislike(
                    filter_text, memory_home=memory_home, extra_dislikes=master_dislikes
                ):
                    continue
                if _was_rec is not None and memory_home and _was_rec(memory_home, key=bvid, title=title):
                    continue
                hit_likes = (
                    _taste_matches_likes(filter_text, memory_home)
                    if (_taste_matches_likes is not None and memory_home)
                    else []
                )
                dur = it.get("duration") or ""
                view_cnt = (it.get("stat") or {}).get("view") if isinstance(it.get("stat"), dict) else it.get("play")
                fresh.append(
                    {
                        "bvid": bvid,
                        "title": title[:80],
                        "owner": str(owner)[:30],
                        "duration": str(dur)[:16],
                        "views": str(view_cnt or "")[:16],
                        "source": src_label,
                        "matchedLikes": "、".join(hit_likes),
                    }
                )
                new_bvids.append(bvid)
                got_in_channel += 1
                if got_in_channel >= quota or len(fresh) >= max_items:
                    break
        except Exception:
            continue
        if len(fresh) >= max_items:
            break

    return fresh[:max_items], new_bvids[:max_items]


_USEFUL_GH_KW = (
    "memory",
    "agent",
    "plugin",
    "autonomy",
    "emotion",
    "onebot",
    "qq",
    "mcp",
    "sqlite",
    "skill",
    "companion",
    "pet",
    "tts",
    "voice",
    "记忆",
    "自主",
    "插件",
    "情绪",
    "桌宠",
    "数字生命",
    "大肥鱼",
    "伴侣",
)


def _score_github_repo(it: Dict[str, Any]) -> float:
    desc = str(it.get("description") or "").strip()
    if len(desc) < 10:
        return -1.0
    name = str(it.get("full_name") or "").lower()
    topics = " ".join(str(t).lower() for t in (it.get("topics") or []))
    blob = f"{name} {desc.lower()} {topics}"
    stars = int(it.get("stargazers_count") or 0)
    kw_hits = sum(1 for k in _USEFUL_GH_KW if k in blob)
    score = min(4.0, stars * 0.08) + kw_hits * 1.4
    if not it.get("fork", False):
        score += 1.0
    if "大肥鱼" in blob or "surfcore" in blob or "dsh" in blob:
        score += 1.5
    return round(score, 2)


def fetch_github_delta(
    interest_anchors: List[str],
    seen_repos: List[str],
    max_items: int = 4,
    timeout_sec: float = 9.0,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """逛 GitHub：兼顾大肥鱼生态、与小汐自身能力相关的实用工具、AI Agent 前沿，优先按实用度筛选。"""
    seen_set = set(seen_repos or [])
    headers = {"User-Agent": "XiaoXi-Companion/1.0", "Accept": "application/vnd.github+json"}

    # 三大主题桶轮流巡逻
    eco_queries = ["大肥鱼", "surfcore", "dsh-plugin", "数字生命"]
    self_queries = ["onebot qq bot memory", "sqlite agent memory", "desktop pet ai companion"]
    ai_queries = ["mcp server tool", "deepseek agent framework", "autonomous ai agent memory"]

    chosen_queries = [
        ("大肥鱼生态", random.choice(eco_queries), "updated"),
        ("自身实用工具", random.choice(self_queries), "stars"),
        ("AI前沿框架", random.choice(ai_queries), "updated"),
    ]
    random.shuffle(chosen_queries)

    candidates: List[Dict[str, Any]] = []
    for bucket, q, sort_by in chosen_queries[:2]:
        try:
            url = f"https://api.github.com/search/repositories?q={urllib.parse.quote(q)}&sort={sort_by}&per_page=8"
            data = _http_get_json(url, headers=headers, timeout_sec=timeout_sec)
            for it in (data.get("items") or []):
                if not isinstance(it, dict):
                    continue
                fn = str(it.get("full_name") or "").strip()
                if not fn or fn in seen_set or any(c["full_name"] == fn for c in candidates):
                    continue
                u_score = _score_github_repo(it)
                if u_score < 1.5:
                    continue
                candidates.append(
                    {
                        "full_name": fn,
                        "stars": int(it.get("stargazers_count") or 0),
                        "desc": str(it.get("description") or "").strip()[:180],
                        "url": str(it.get("html_url") or f"https://github.com/{fn}"),
                        "language": str(it.get("language") or ""),
                        "bucket": bucket,
                        "query": q,
                        "usefulness": u_score,
                    }
                )
        except Exception:
            continue

    candidates.sort(key=lambda x: x["usefulness"], reverse=True)
    picked = candidates[:max_items]
    return picked, [c["full_name"] for c in picked]


def normalize_github_repo(raw: str) -> str:
    """将 GitHub 链接或 owner/repo 字符串规整为标准 `owner/repo`，无效返回空字符串。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.search(r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", s, re.IGNORECASE)
    if m:
        repo = m.group(1)
    else:
        m2 = re.match(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", s)
        if not m2:
            return ""
        repo = m2.group(1)
    repo = repo.rstrip("/")
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    parts = repo.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return ""
    if parts[0] in (".", "..") or parts[1] in (".", ".."):
        return ""
    return f"{parts[0]}/{parts[1]}"


def fetch_github_repo_meta(full_name: str, timeout_sec: float = 7.0) -> Dict[str, Any]:
    """只读拉取 GitHub 仓库轻量元信息（Stars / 语言 / Topics / 简介 / 更新时间）。"""
    repo = normalize_github_repo(full_name)
    if not repo:
        return {"ok": False, "full_name": full_name, "error": "无效的 GitHub 仓库名或链接"}
    headers = {"User-Agent": "XiaoXi-Companion/1.0", "Accept": "application/vnd.github+json"}
    try:
        repo_meta = _http_get_json(f"https://api.github.com/repos/{repo}", headers=headers, timeout_sec=timeout_sec)
        owner_obj = repo_meta.get("owner") if isinstance(repo_meta.get("owner"), dict) else {}
        topics = [str(t).strip()[:30] for t in (repo_meta.get("topics") or []) if str(t).strip()][:6]
        pushed = str(repo_meta.get("pushed_at") or repo_meta.get("updated_at") or "")[:10]
        return {
            "ok": True,
            "full_name": str(repo_meta.get("full_name") or repo),
            "stars": int(repo_meta.get("stargazers_count") or 0),
            "forks": int(repo_meta.get("forks_count") or 0),
            "language": str(repo_meta.get("language") or "").strip(),
            "topics": topics,
            "desc": str(repo_meta.get("description") or "").strip(),
            "url": str(repo_meta.get("html_url") or f"https://github.com/{repo}"),
            "homepage": str(repo_meta.get("homepage") or "").strip(),
            "owner_avatar": str(owner_obj.get("avatar_url") or "").strip(),
            "pushed_at": pushed,
        }
    except Exception as exc:
        return {"ok": False, "full_name": repo, "error": str(exc)}


def fetch_github_readme(full_name: str, max_chars: int = 3600) -> Dict[str, Any]:
    """只读拉取 GitHub 仓库 README 文本与元信息，严禁下载或执行代码。"""
    repo = normalize_github_repo(full_name)
    if not repo:
        return {"ok": False, "full_name": full_name, "error": "无效的 GitHub 仓库名或链接"}
    headers = {"User-Agent": "XiaoXi-Companion/1.0", "Accept": "application/vnd.github+json"}
    try:
        meta = fetch_github_repo_meta(repo, timeout_sec=8.0)
        if not meta.get("ok"):
            return meta
        text = ""
        try:
            readme_obj = _http_get_json(f"https://api.github.com/repos/{repo}/readme", headers=headers, timeout_sec=8.0)
            raw_b64 = str(readme_obj.get("content") or "")
            text = base64.b64decode(raw_b64).decode("utf-8", errors="replace").strip() if raw_b64 else ""
        except Exception:
            text = ""
        return {
            **meta,
            "ok": True,
            "readme": text[:max_chars],
        }
    except Exception as exc:
        return {"ok": False, "full_name": repo, "error": str(exc)}


_WMO_ZH = {
    0: "晴朗",
    1: "大部晴",
    2: "多云",
    3: "阴天",
    45: "有雾",
    48: "冻雾",
    51: "毛毛雨",
    53: "细雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    80: "阵雨",
    95: "雷阵雨",
}


def fetch_nanjing_weather(timeout_sec: float = 7.0) -> Dict[str, Any]:
    """获取配置城市实时天气与今明温度变化（默认上海，可在 config.json 配置 weather_city / weather_lat / weather_lon）。"""
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={os.environ.get('XIAOXI_WEATHER_LAT', '31.2304')}&longitude={os.environ.get('XIAOXI_WEATHER_LON', '121.4737')}"
        "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,weather_code"
        "&timezone=Asia%2FShanghai&forecast_days=2"
    )
    try:
        obj = _http_get_json(url, headers={"User-Agent": "XiaoXi-Companion/1.0"}, timeout_sec=timeout_sec)
        cur = obj.get("current") or {}
        daily = obj.get("daily") or {}
        temp_c = float(cur.get("temperature_2m", 0.0))
        app_c = float(cur.get("apparent_temperature", temp_c))
        wcode = int(cur.get("weather_code", 0))
        t_max = (daily.get("temperature_2m_max") or [temp_c, temp_c])
        t_min = (daily.get("temperature_2m_min") or [temp_c, temp_c])
        precip = (daily.get("precipitation_sum") or [0.0, 0.0])
        today_min, tmw_min = float(t_min[0]), float(t_min[1] if len(t_min) > 1 else t_min[0])
        today_max, tmw_max = float(t_max[0]), float(t_max[1] if len(t_max) > 1 else t_max[0])
        today_rain = float(precip[0])
        tmw_rain = float(precip[1] if len(precip) > 1 else 0.0)
        cond_zh = _WMO_ZH.get(wcode, "多云")

        alerts = []
        if today_rain >= 1.0 or tmw_rain >= 1.5 or wcode >= 51:
            alerts.append("有雨")
        if today_min <= 4.0 or tmw_min <= 3.5 or (today_min - tmw_min) >= 3.5:
            alerts.append("明显偏冷/降温")
        return {
            "ok": True,
            "city": os.environ.get("XIAOXI_WEATHER_CITY", "上海"),
            "temp_c": round(temp_c, 1),
            "apparent_c": round(app_c, 1),
            "feels_c": round(app_c, 1),
            "cond_zh": cond_zh,
            "weather": cond_zh,
            "summary": f"{os.environ.get('XIAOXI_WEATHER_CITY', '上海')} {cond_zh} {round(temp_c, 1)}°C",
            "today_min": round(today_min, 1),
            "today_max": round(today_max, 1),
            "tmw_min": round(tmw_min, 1),
            "tmw_max": round(tmw_max, 1),
            "precip_mm": round(max(today_rain, tmw_rain), 1),
            "alert": "、".join(alerts),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
