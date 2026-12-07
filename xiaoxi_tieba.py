#!/usr/bin/env python3
"""小汐贴吧主脑直操命令行入口（xiaoxi_tieba.py）。

与 `xiaoxi_qzone.py` / `xiaoxi_talk_to_agy.py` 同级，让小汐自己在特权私聊中能直接伸手看帖、查回复、回帖、发帖与逛吧。
硬护栏全部内置（绝不绕过）：
- 严格白名单吧（reply <tid> 前必先拉原帖核对真实吧名）；
- 严守 dry_run 开关（dry_run=True 时仅出预览草稿并记日记，绝不偷发）；
- 出站隐私/控制标签/高危词硬拦截（clean_and_check_outgoing）；
- 四道频控 + 撞验证码立刻熔断；
- 绝不在 stdout 打印 BDUSS / STOKEN 等敏感凭据；
- 所有互动自动回写 diary.jsonl、state.json 与 cross_channel_turns（QQ↔贴吧记忆同步）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import life_state as ls  # noqa: E402
import tieba_agent as tba  # noqa: E402
import tieba_client as tc  # noqa: E402

DEFAULT_MEMORY_HOME = str(Path.home() / ".xiaoxi-memory")


def _load_bridge_cfg() -> Dict[str, Any]:
    p = HERE / "config.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    return {}


def _sync_action_to_main_brain(
    *,
    bar: str,
    tid: str,
    title: str,
    summary: str,
    reply_text: str,
    inner_thought: str = "",
    status: str = "",
    sent: bool = False,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> None:
    tba._append_diary(
        {
            "bar": bar,
            "tid": tid,
            "title": title[:80],
            "summary": summary[:180],
            "reply": reply_text[:240],
            "inner_thought": inner_thought[:180],
            "status": status[:80],
            "sent": bool(sent),
        },
        memory_home=memory_home,
    )
    try:
        ls.record_master_cross_turn(
            memory_home,
            "tieba",
            summary[:220],
            (reply_text or inner_thought or summary)[:240],
        )
    except Exception:
        pass


def cmd_status(args: argparse.Namespace) -> int:
    mh = args.memory_home
    s = tba.get_status_summary(mh)
    login_desc = "未绑定 BDUSS"
    if s["has_cookie"]:
        try:
            info = tc.verify_login(mh)
            if info.get("logged_in"):
                uname = info.get("name_show") or info.get("name") or "已验证"
                login_desc = f"已登录：{uname} (uid={info.get('uid') or '-'})"
            else:
                login_desc = f"已配置 BDUSS（校验异常：{info.get('error') or '未知'}）"
        except Exception as exc:
            login_desc = f"已配置 BDUSS（实时校验失败：{exc}）"
    br = s["breaker"]
    print("🐟 小汐贴吧通道实时状态")
    print(f"- 登录态：{login_desc}")
    print(
        f"- 模式：{'🧪 试跑模式 (dry_run=True，只出草稿不实发)' if s['dry_run'] else '🚀 实发模式 (dry_run=False)'}"
        f" | 后台自动逛吧：{'开' if s['auto_browse'] else '关'}"
        f" | 后台自动开新帖：{'开' if s.get('auto_thread') else '关'}"
        f" | 发图：{'开' if s.get('allow_images', True) else '关'}"
    )
    print(
        f"- 水贴积极性：{s.get('activity_label', '正常')} ({s.get('activity_level', 'normal')})"
        f" | 巡检节奏：逛吧每 {s.get('browse_interval_min', 45)} 分 / 查回复每 {s.get('reply_poll_interval_min', 12)} 分 / 最小间隔 {s.get('min_post_interval_sec', 180)}s"
    )
    print(f"- 贴吧说话风格：{s.get('voice_style') or '完全随性（无固定限制）'}")
    print(f"- 白名单吧：{', '.join(s['whitelist_bars'])}")
    print(f"- 今日额度：回帖 {s['daily_replies']} | 发新帖 {s['daily_threads']}")
    print(
        f"- 熔断状态：{'🛑 冷却中 剩 ' + str(max(1, br['remaining_sec'] // 60)) + ' 分 (' + br['reason'] + ')' if br['tripped'] else '正常'}"
    )
    recent = s.get("recent_actions") or []
    if recent:
        print("- 最近贴吧足迹：")
        for x in recent[-5:]:
            print(f"  * [{x.get('time', '')}] {x.get('bar', '')}吧 p/{x.get('tid', '')} 《{x.get('title', '')}》 -> {x.get('status', '')}")
            if x.get("draft"):
                print(f"    草稿/内容：{x['draft']}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    mh = args.memory_home
    tb_cfg = tba.load_tieba_config(mh)
    bars = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
    bar = (args.bar or bars[0]).strip().rstrip("吧")
    if bar not in bars:
        print(f"❌ 拒绝访问：「{bar}吧」不在白名单（当前白名单：{', '.join(bars)}）")
        return 2
    res = tc.list_bar(bar, pn=max(1, int(args.page)), rn=max(5, min(30, int(args.limit))), memory_home=mh)
    threads = res.get("threads") or []
    print(f"📋 「{bar}吧」首页帖子（第 {args.page} 页，共 {len(threads)} 条）：")
    for t in threads[: int(args.limit)]:
        top_tag = "[置顶] " if t.get("is_top") else ""
        abs_s = str(t.get("abstract") or "").replace("\n", " ").strip()[:60]
        print(f"- p/{t['tid']} | 回={t.get('reply_num', 0)} | {top_tag}{t.get('title', '')}")
        if abs_s:
            print(f"  摘要：{abs_s}")
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    mh = args.memory_home
    tb_cfg = tba.load_tieba_config(mh)
    bars = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
    tid = "".join(ch for ch in str(args.tid) if ch.isdigit())
    if not tid:
        print("❌ 无效帖子 ID")
        return 2
    td = tc.read_thread(tid, pn=max(1, int(args.page)), rn=15, sort_hot=False, with_floor=True, floor_rn=5, memory_home=mh)
    bar = str(td.get("kw") or "").strip().rstrip("吧")
    if bar and bar not in bars:
        print(f"❌ 拒绝读取：该帖属于「{bar}吧」，不在白名单（{', '.join(bars)}）")
        return 2
    try:
        hot_td = tc.read_thread(tid, pn=1, rn=8, sort_hot=True, with_floor=False, memory_home=mh)
        hot_floors = list(hot_td.get("floors") or [])
    except Exception:
        hot_floors = []

    img_paths: List[str] = []
    if args.images:
        img_urls = list(td.get("floor1_images") or [])
        for hf in hot_floors[:3]:
            for u in (hf.get("images") or []):
                if u not in img_urls:
                    img_urls.append(u)
        if img_urls:
            img_paths = tc.download_thread_images(img_urls, max_images=3, memory_home=mh)

    print(f"📖 {bar or '?'}吧 | p/{tid} | 总回复 {td.get('reply_num', 0)}")
    print(f"标题：{td.get('title', '')}")
    print(f"链接：{td.get('url', '')}")
    print(f"\n【1楼完整正文】\n{td.get('floor1_text') or '（纯标题/纯图帖）'}")
    if img_paths:
        print("\n【已下载原图（可用 read_file 亲眼看图）】")
        for p in img_paths:
            print(f"- {p}")
    elif td.get("floor1_images"):
        print(f"\n（本帖含 {len(td['floor1_images'])} 张配图，可加 `--images` 下载到本地看图）")

    seen_pids = set()
    if hot_floors:
        print("\n【高赞热楼】")
        for hf in hot_floors[:6]:
            if int(hf.get("floor") or 0) <= 1:
                continue
            pid = str(hf.get("pid") or "")
            seen_pids.add(pid)
            print(f"- #{hf.get('floor')}楼 [pid={pid}] {hf.get('author_name')} (👍{hf.get('likes', 0)}): {str(hf.get('text') or '')[:220]}")
    print("\n【前排楼层】")
    for fl in (td.get("floors") or [])[:12]:
        if int(fl.get("floor") or 0) <= 1:
            continue
        pid = str(fl.get("pid") or "")
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        print(f"- #{fl.get('floor')}楼 [pid={pid}] {fl.get('author_name')} (👍{fl.get('likes', 0)}): {str(fl.get('text') or '')[:200]}")
        for sp in (fl.get("subs") or [])[:3]:
            print(f"    ↳ {sp.get('author_name')}: {str(sp.get('text') or '')[:140]}")
    return 0


def cmd_replies(args: argparse.Namespace) -> int:
    mh = args.memory_home
    if not tc.has_credentials(mh):
        print("❌ 尚未绑定贴吧 BDUSS，无法拉取「回复我的」通知。")
        return 2
    tb_cfg = tba.load_tieba_config(mh)
    wl = set(tb_cfg.get("whitelist_bars") or [])
    notices = tc.get_replyme(1, mh)
    matched = [n for n in notices if (not wl) or (str(n.get("fname") or "").strip().rstrip("吧") in wl)]
    if not matched:
        print(f"📬 共拉取 {len(notices)} 条通知，白名单吧（{', '.join(wl)}）暂无未处理回复。")
        return 0
    print(f"📬 白名单吧「回复我的」通知（显示前 {min(len(matched), 8)} 条）：")
    for n in matched[:8]:
        print(
            f"- [{n.get('fname')}吧] p/{n.get('tid')} (pid={n.get('pid')}, quote_pid={n.get('quote_pid') or '-'})\n"
            f"  原帖：《{n.get('title', '')}》\n"
            f"  {n.get('replyer_name', '吧友')} 回复：{n.get('content', '')}"
        )
    return 0


def _collect_safe_images(
    raw_images: Optional[List[str]],
    meme_query: str,
    *,
    bridge_cfg: Dict[str, Any],
    memory_home: str,
) -> Tuple[List[str], List[str]]:
    safe: List[str] = []
    warns: List[str] = []
    for p in list(raw_images or [])[:3]:
        ok, res = tba.is_safe_tieba_upload_path(p, memory_home=memory_home)
        if ok:
            if res not in safe:
                safe.append(res)
        else:
            warns.append(f"跳过图片({res})")
    if meme_query and len(safe) < 3:
        mp = tba.resolve_meme_for_tieba(meme_query, bridge_cfg=bridge_cfg, memory_home=memory_home, min_score=0.62)
        if mp and mp not in safe:
            safe.append(mp)
        elif not mp:
            warns.append(f"未匹配到贴合「{meme_query}」的表情包")
    return safe[:3], warns


def cmd_mood(args: argparse.Namespace) -> int:
    mh = args.memory_home
    if not args.level:
        s = tba.get_status_summary(mh)
        print(
            f"当前水贴积极性：{s['activity_label']} ({s['activity_level']})\n"
            f"- 逛吧频率：每 {s['browse_interval_min']} 分钟 | 查回复：每 {s['reply_poll_interval_min']} 分钟 | 最小发帖间隔：{s['min_post_interval_sec']}s\n"
            f"- 今日上限：回帖 {s['daily_replies']} | 发新帖 {s['daily_threads']}\n"
            "可选档位：潜水(quiet) | 正常(normal) | 爱水(active) | 话痨(hyper)"
        )
        return 0
    try:
        res = tba.set_activity_level(args.level, mh)
    except ValueError as exc:
        print(f"❌ {exc}")
        return 2
    p = res["preset"]
    print(
        f"✅ 贴吧水贴积极性已切到【{res['label']} ({res['level']})】\n"
        f"- 逛吧每 {p['browse_interval_min']} 分 | 查回复每 {p['reply_poll_interval_min']} 分 | 每轮深看 {p['max_inspect']} 帖\n"
        f"- 每日上限：回帖 {p['max_replies_per_day']} / 发新帖 {p['max_threads_per_day']} | 最小发帖间隔 {p['min_post_interval_sec']}s"
    )
    return 0


def cmd_style(args: argparse.Namespace) -> int:
    mh = args.memory_home
    if args.clear:
        tba.set_voice_style("", mh)
        print("✅ 已清空贴吧固定风格限制，接下来完全按小汐自己此刻心情随性发挥。")
        return 0
    if not args.text:
        cur = str(tba.load_tieba_config(mh).get("voice_style") or "").strip()
        print(f"🎭 当前贴吧说话风格：{cur or '完全随性（无固定限制）'}")
        print('用法：`xiaoxi_tieba.py style "你想要的风格描述"` 或 `xiaoxi_tieba.py style --clear`')
        return 0
    res = tba.set_voice_style(args.text, mh)
    st = res.get("voice_style") or ""
    print(f"✅ 贴吧说话风格已更新为：{st}" if st else "✅ 已清空贴吧固定风格限制（完全随性）。")
    return 0


def cmd_custom(args: argparse.Namespace) -> int:
    mh = args.memory_home
    params = {
        "browse_interval_min": args.browse,
        "reply_poll_interval_min": args.reply,
        "autothread_interval_min": args.autothread,
        "max_inspect": args.max_inspect,
        "max_replies_per_round": args.per_round,
        "max_replies_per_day": args.daily,
        "max_threads_per_day": args.daily_threads,
        "min_post_interval_sec": args.gap,
        "max_turns_per_thread": args.max_turns,
        "quiet_start_hour": args.quiet_start,
        "quiet_end_hour": args.quiet_end,
        "custom_judge_eagerness": args.eagerness,
    }
    res = tba.set_custom_schedule(params, mh)
    c = res["config"]
    print(
        "✅ 已切换到高自由度自定义模式 (custom)\n"
        f"- 逛吧每 {c['browse_interval_min']} 分 | 查回复每 {c['reply_poll_interval_min']} 分 | 自主开帖每 {c['autothread_interval_min']} 分\n"
        f"- 每轮看 {c['max_inspect']} 帖 / 回 {c['max_replies_per_round']} 条 | 日上限：回帖 {c['max_replies_per_day']} / 发帖 {c['max_threads_per_day']}\n"
        f"- 最小间隔 {c['min_post_interval_sec']}s | 单帖轮数 {c['max_turns_per_thread']} | 休眠 {c['quiet_start_hour']}~{c['quiet_end_hour']}点 | 判官倾向 {c.get('custom_judge_eagerness', 'active')}"
    )
    return 0


def cmd_reply(args: argparse.Namespace) -> int:
    mh = args.memory_home
    bridge_cfg = _load_bridge_cfg()
    tb_cfg = tba.load_tieba_config(mh)
    tb_st = tba.load_tieba_state(mh)

    br = tc.read_breaker(mh)
    if br["tripped"]:
        print(f"🛑 贴吧风控熔断冷却中（剩 {max(1, br['remaining_sec'] // 60)} 分钟：{br['reason']}），禁止发帖。")
        return 3

    tid = "".join(ch for ch in str(args.tid) if ch.isdigit())
    if not tid:
        print("❌ 无效帖子 ID")
        return 2

    td = tc.read_thread(tid, pn=1, rn=5, sort_hot=False, with_floor=False, memory_home=mh)
    bar = str(td.get("kw") or "").strip().rstrip("吧")
    if bar not in (tb_cfg.get("whitelist_bars") or []):
        print(f"❌ 拒绝回帖：该帖属于「{bar or '未知'}吧」，不在白名单（{tb_cfg.get('whitelist_bars')}）。")
        return 2

    ok_priv, clean_txt, priv_why = tba.clean_and_check_outgoing(args.text, bridge_cfg, max_len=280)
    if not ok_priv:
        print(f"🛡️ 出站安全拦截：{priv_why}")
        return 2

    pid = "".join(ch for ch in str(args.pid or "") if ch.isdigit())
    safe_imgs, img_warns = _collect_safe_images(
        args.image,
        str(args.meme or ""),
        bridge_cfg=bridge_cfg,
        memory_home=mh,
    )
    if pid and safe_imgs:
        img_warns.append("贴吧楼中楼本身不支持发图，已自动改为纯文字（可使用 #(滑稽) 黄豆表情或 emoji）")
        safe_imgs = []
    for w in img_warns:
        print(f"⚠️ {w}")

    dry_run = bool(tb_cfg.get("dry_run", True))
    if dry_run:
        _sync_action_to_main_brain(
            bar=bar,
            tid=tid,
            title=str(td.get("title") or ""),
            summary=f"小汐主动在贴吧「{bar}吧」《{td.get('title', '')}》(p/{tid}) 拟了试跑回帖草稿",
            reply_text=clean_txt,
            memory_home=mh,
        )
        tb_st["recent_actions"].append({
            "time": tba._bj_now_str(),
            "bar": bar,
            "tid": tid,
            "title": str(td.get("title") or "")[:45],
            "status": "dry_run_ready(cli)",
            "draft": clean_txt[:80],
        })
        tba.save_tieba_state(tb_st, mh)
        print("🧪 当前处于试跑模式 (dry_run=True)，未实发到贴吧（需老大 `/tieba dryrun off` 开启实发）。")
        print(f"目标：{bar}吧 p/{tid} 《{td.get('title', '')}》" + (f" [楼中楼 pid={pid}]" if pid else " [主楼回帖]"))
        print(f"草稿（{len(clean_txt)}字）：{clean_txt}")
        if safe_imgs:
            print(f"附带图片（{len(safe_imgs)}张，实发时自动上传）：{', '.join(Path(x).name for x in safe_imgs)}")
        return 0

    if not tc.has_credentials(mh):
        print("❌ 尚未绑定贴吧 BDUSS，无法实发。")
        return 2

    ok_lim, lim_why = tba._check_write_limits(tb_cfg, tb_st, bar=bar, kind="reply", round_written=0, ignore_interval=False)
    if not ok_lim:
        print(f"⏳ 频控跳过：{lim_why}")
        return 3

    if pid:
        wr = tc.reply_sub(
            kw=bar,
            tid=tid,
            quote_id=pid,
            sub_post_id="".join(ch for ch in str(args.spid or "") if ch.isdigit()) or "0",
            reply_uid=int(args.reply_uid or 0),
            reply_name=str(args.reply_name or ""),
            content=clean_txt,
            fid=str(td.get("fid") or ""),
            memory_home=mh,
        )
    else:
        wr = tc.reply_floor(
            kw=bar,
            tid=tid,
            content=clean_txt,
            fid=str(td.get("fid") or ""),
            images=safe_imgs,
            memory_home=mh,
        )

    tb_st["daily_replies"] = int(tb_st.get("daily_replies", 0)) + 1
    tb_st["last_write_ts"] = time.time()
    if tid not in tb_st["replied_tids"]:
        tb_st["replied_tids"].append(tid)
    tkey = f"tid:{tid}"
    tb_st["thread_turns"][tkey] = int(tb_st["thread_turns"].get(tkey, 0)) + 1
    tb_st["recent_actions"].append({
        "time": tba._bj_now_str(),
        "bar": bar,
        "tid": tid,
        "title": str(td.get("title") or "")[:45],
        "status": f"sent(cli, pid={wr.get('pid') or '-'})",
        "draft": clean_txt[:80],
    })
    tba.save_tieba_state(tb_st, mh)
    _sync_action_to_main_brain(
        bar=bar,
        tid=tid,
        title=str(td.get("title") or ""),
        summary=f"小汐亲自在贴吧「{bar}吧」《{td.get('title', '')}》(p/{tid}) 发了回复",
        reply_text=clean_txt,
        status=f"sent(cli, pid={wr.get('pid') or '-'})",
        sent=True,
        memory_home=mh,
    )
    img_note = f" | 带图 {len(wr.get('uploaded_images') or [])} 张" if safe_imgs else ""
    print(f"🚀 回帖成功！{bar}吧 p/{tid} ({wr.get('channel')}, pid={wr.get('pid') or '-'}{img_note})")
    print(f"内容：{clean_txt}")
    return 0


def cmd_post(args: argparse.Namespace) -> int:
    mh = args.memory_home
    bridge_cfg = _load_bridge_cfg()
    tb_cfg = tba.load_tieba_config(mh)
    tb_st = tba.load_tieba_state(mh)

    br = tc.read_breaker(mh)
    if br["tripped"]:
        print(f"🛑 贴吧风控熔断冷却中（剩 {max(1, br['remaining_sec'] // 60)} 分钟：{br['reason']}），禁止发帖。")
        return 3

    bars = tb_cfg.get("whitelist_bars") or ["大肥鱼"]
    bar = (args.bar or bars[0]).strip().rstrip("吧")
    if bar not in bars:
        print(f"❌ 拒绝发帖：「{bar}吧」不在白名单（{', '.join(bars)}）。")
        return 2

    safe_imgs, img_warns = _collect_safe_images(
        args.image,
        str(args.meme or ""),
        bridge_cfg=bridge_cfg,
        memory_home=mh,
    )
    for w in img_warns:
        print(f"⚠️ {w}")

    ok_t, clean_t, why_t = tba.clean_and_check_outgoing(args.title, bridge_cfg, max_len=30)
    ok_c, clean_c, why_c = tba.clean_and_check_outgoing(args.text, bridge_cfg, max_len=1500)
    if not ok_t or len(clean_t) < 4:
        print(f"🛡️ 标题未通过校验：{why_t or '标题不足4字'}")
        return 2
    min_c = 4 if safe_imgs else 8
    if not ok_c or len(clean_c) < min_c:
        print(f"🛡️ 正文未通过校验：{why_c or f'正文不足{min_c}字'}")
        return 2

    dry_run = bool(tb_cfg.get("dry_run", True))
    if dry_run:
        _sync_action_to_main_brain(
            bar=bar,
            tid="",
            title=clean_t,
            summary=f"小汐主动在贴吧「{bar}吧」拟了新主贴试跑草稿《{clean_t}》",
            reply_text=clean_c,
            memory_home=mh,
        )
        print("🧪 当前处于试跑模式 (dry_run=True)，未实发新帖（需老大 `/tieba dryrun off` 开启实发）。")
        print(f"目标：{bar}吧\n标题：{clean_t}\n正文：{clean_c}")
        if safe_imgs:
            print(f"附带图片（{len(safe_imgs)}张，实发时自动上传）：{', '.join(Path(x).name for x in safe_imgs)}")
        return 0

    if not tc.has_credentials(mh):
        print("❌ 尚未绑定贴吧 BDUSS，无法实发。")
        return 2

    ok_lim, lim_why = tba._check_write_limits(tb_cfg, tb_st, bar=bar, kind="thread", ignore_interval=False)
    if not ok_lim:
        print(f"⏳ 频控跳过：{lim_why}")
        return 3

    wr = tc.create_thread(kw=bar, title=clean_t, content=clean_c, images=safe_imgs, memory_home=mh)
    tb_st["daily_threads"] = int(tb_st.get("daily_threads", 0)) + 1
    tb_st["last_write_ts"] = time.time()
    tb_st["recent_actions"].append({
        "time": tba._bj_now_str(),
        "bar": bar,
        "tid": str(wr.get("tid") or ""),
        "title": clean_t[:45],
        "status": "sent_thread(cli)",
        "draft": clean_c[:80],
    })
    tba.save_tieba_state(tb_st, mh)
    _sync_action_to_main_brain(
        bar=bar,
        tid=str(wr.get("tid") or ""),
        title=clean_t,
        summary=f"小汐亲自在贴吧「{bar}吧」发了新主贴《{clean_t}》({wr.get('url') or ''})",
        reply_text=clean_c,
        status="sent_thread(cli)",
        sent=True,
        memory_home=mh,
    )
    img_note = f" | 带图 {len(wr.get('uploaded_images') or [])} 张" if safe_imgs else ""
    print(f"🚀 发新主贴成功！{bar}吧 《{clean_t}》 -> {wr.get('url') or wr.get('tid')}{img_note}")
    return 0


def cmd_browse(args: argparse.Namespace) -> int:
    mh = args.memory_home
    bridge_cfg = _load_bridge_cfg()
    from agy_acp_client import run_agy_oneshot_sync

    soul_p = HERE / "XIAOXI_SOUL.md"
    raw_soul = soul_p.read_text(encoding="utf-8", errors="replace").strip() if soul_p.is_file() else ""
    pub_soul = tba.sanitize_for_public_tieba(raw_soul, bridge_cfg, max_len=6000)

    async def _cli_brain(p_txt: str, *, soul_query: str = "", inline_images: Optional[List[str]] = None) -> str:
        res = await asyncio.to_thread(
            run_agy_oneshot_sync,
            p_txt,
            bridge_cfg,
            tier="strong",
            system_instruction=pub_soul,
            expect_json=False,
            extra_media_paths=(inline_images or None),
            source="tieba_cli_browse",
            note=(soul_query or "browse")[:40],
            timeout_sec=75.0,
            lane="oneshot",
            allow_web_search=False,
        )
        return str(res.get("text") or "").strip()

    def _cli_sync(ev: Dict[str, Any]) -> None:
        try:
            ls.record_master_cross_turn(
                mh,
                "tieba",
                str(ev.get("user_summary") or ""),
                str(ev.get("bot_reply") or ""),
            )
        except Exception:
            pass

    res = asyncio.run(
        tba.run_browse_round(
            brain_chat_fn=_cli_brain,
            bar_override=(args.bar or "").strip().rstrip("吧"),
            max_inspect=(max(1, min(6, int(args.max))) if args.max is not None else None),
            manual=True,
            bridge_cfg=bridge_cfg,
            sync_memory_fn=_cli_sync,
            memory_home=mh,
        )
    )
    if not res.get("ok"):
        print(f"⚠️ 逛吧中止：{res.get('error')}")
        return 3
    mode_s = "🧪 试跑" if res.get("dry_run") else "🚀 实发"
    items = res.get("inspected") or []
    print(f"🐟 逛完「{res.get('bar')}吧」({mode_s}，看了 {len(items)} 帖)：")
    for it in items:
        print(f"- p/{it.get('tid')} 《{it.get('title')}》 [{it.get('status')}]")
        if it.get("angle"):
            print(f"  槽点：{it['angle']}")
        if it.get("draft"):
            print(f"  回复({len(it['draft'])}字)：{it['draft']}")
        if it.get("images"):
            print(f"  配图：{', '.join(Path(x).name for x in it['images'])}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="小汐贴吧主脑直操工具（内置白名单/试跑/隐私/熔断硬护栏）")
    p.add_argument("--memory-home", default=DEFAULT_MEMORY_HOME)
    sub = p.add_subparsers(dest="subcmd", required=True)

    sub.add_parser("status", help="查看登录态、模式、水贴积极性、白名单、今日额度与最近足迹")

    pm = sub.add_parser("mood", help="查看或调节水贴积极性档位（潜水/正常/爱水/话痨/自定义）")
    pm.add_argument("level", nargs="?", default="", help="潜水(quiet) | 正常(normal) | 爱水(active) | 话痨(hyper) | 自定义(custom)")

    ps = sub.add_parser("style", help="查看、修改或清空小汐的贴吧说话风格（完全由小汐与老大自由决定）")
    ps.add_argument("text", nargs="?", default="", help="新的贴吧说话风格描述（写 clear 清空为完全随性）")
    ps.add_argument("--clear", action="store_true", help="清空固定风格限制，完全随性发挥")

    pc = sub.add_parser("custom", help="高自由度自定义逛吧频率、每轮/每日上限与发帖间隔")
    pc.add_argument("--browse", type=int, default=None, help="逛吧间隔（分钟，2~720）")
    pc.add_argument("--reply", type=int, default=None, help="查回复间隔（分钟，1~240）")
    pc.add_argument("--autothread", type=int, default=None, help="自动开新帖间隔（分钟，30~1440）")
    pc.add_argument("--max-inspect", type=int, default=None, help="每轮看帖数（1~6）")
    pc.add_argument("--per-round", type=int, default=None, help="每轮最多回帖数（1~6）")
    pc.add_argument("--daily", type=int, default=None, help="每日回帖上限（1~120）")
    pc.add_argument("--daily-threads", type=int, default=None, help="每日发新帖上限（0~15）")
    pc.add_argument("--gap", type=int, default=None, help="两次发帖最小间隔（秒，15~3600）")
    pc.add_argument("--max-turns", type=int, default=None, help="单帖最多互动轮数（1~20）")
    pc.add_argument("--quiet-start", type=int, default=None, help="休眠开始小时（0~23，与结束相等即全天候）")
    pc.add_argument("--quiet-end", type=int, default=None, help="休眠结束小时（0~23）")
    pc.add_argument("--eagerness", default=None, help="判官出手倾向（quiet/normal/active/hyper）")

    pl = sub.add_parser("list", help="拉取白名单吧最新首页帖子")
    pl.add_argument("bar", nargs="?", default="", help="吧名（默认白名单首吧）")
    pl.add_argument("--page", type=int, default=1)
    pl.add_argument("--limit", type=int, default=12)

    pr = sub.add_parser("read", help="拉取单帖 1 楼完整正文、热楼与前排楼层")
    pr.add_argument("tid", help="帖子数字 ID")
    pr.add_argument("--page", type=int, default=1)
    pr.add_argument("--images", action="store_true", help="下载帖子高清原图到本地供 read_file 看图")

    sub.add_parser("replies", help="拉取白名单吧「回复我的」通知")

    pre = sub.add_parser("reply", help="对白名单吧帖子发回复或楼中楼回复（主楼支持附带图片/表情包）")
    pre.add_argument("tid", help="帖子数字 ID")
    pre.add_argument("--text", required=True, help="回复正文（支持 emoji 与贴吧原生黄豆表情如 #(滑稽)）")
    pre.add_argument("--pid", default="", help="回复指定楼层的数字 pid（楼中楼，楼中楼不支持发图）")
    pre.add_argument("--spid", default="", help="回复指定楼中楼 spid（可选）")
    pre.add_argument("--reply-uid", type=int, default=0)
    pre.add_argument("--reply-name", default="")
    pre.add_argument("--image", action="append", default=[], help="附带本地图片路径（可重复最多 3 张，限安全目录）")
    pre.add_argument("--meme", default="", help="从小汐表情包库自动匹配 1 张表情包附带（如“翻白眼无语”）")

    pp = sub.add_parser("post", help="在白名单吧发新主贴（支持附带图片/表情包）")
    pp.add_argument("bar", help="吧名（须在白名单）")
    pp.add_argument("--title", required=True, help="主贴标题（4~30字）")
    pp.add_argument("--text", required=True, help="主贴 1 楼正文")
    pp.add_argument("--image", action="append", default=[], help="附带本地图片路径（可重复最多 3 张，限安全目录）")
    pp.add_argument("--meme", default="", help="从小汐表情包库自动匹配 1 张表情包附带")

    pb = sub.add_parser("browse", help="自动逛白名单吧并走两步解耦流水线看帖/拟稿/回复")
    pb.add_argument("bar", nargs="?", default="", help="吧名（默认白名单随机/首吧）")
    pb.add_argument("--max", type=int, default=None, help="本轮看几条帖（默认跟随当前积极性档位）")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    fn = {
        "status": cmd_status,
        "mood": cmd_mood,
        "style": cmd_style,
        "custom": cmd_custom,
        "list": cmd_list,
        "read": cmd_read,
        "replies": cmd_replies,
        "reply": cmd_reply,
        "post": cmd_post,
        "browse": cmd_browse,
    }[args.subcmd]
    try:
        return fn(args)
    except tc.TiebaError as exc:
        print(f"⚠️ 贴吧接口异常 [{exc.code}]: {exc}")
        return 3
    except Exception as exc:
        print(f"⚠️ 执行异常: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
