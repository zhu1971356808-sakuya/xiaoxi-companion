/* =====================================================================
   小汐观测站 · 百度贴吧全功能控制台 (dashboard/tieba.js)
   覆盖：登录态/Cookie、白名单吧管理、试跑/实发、水贴积极性 4 档、
   全量开关与微调、逛吧看全帖/原图/热楼、小汐现写草稿、主楼/楼中楼直回、
   发图与表情包选择器、原生黄豆表情、发新主贴、回复我的通知、行动日记。
   ===================================================================== */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const qsa = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  const safeUrl = (u) => {
    const raw = String(u ?? "").trim();
    if (!raw) return "#";
    if (raw.startsWith("/") && !raw.startsWith("//")) return raw;
    try {
      const p = new URL(raw, window.location.origin);
      if (p.protocol === "http:" || p.protocol === "https:") return raw;
    } catch {}
    return "#";
  };
  const toast = (msg) => (window._xiaoxiToast ? window._xiaoxiToast(msg) : console.log("[tieba]", msg));

  async function api(url, payload) {
    const opt =
      payload !== undefined
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }
        : {};
    const r = await fetch(url, opt);
    let data = {};
    try {
      data = await r.json();
    } catch {
      data = { ok: false, error: `HTTP ${r.status}` };
    }
    if (!r.ok && data.ok === undefined) data.ok = false;
    return data;
  }

  let _ov = null;
  let _active = false;
  let _pollTimer = null;
  let _page = 1;
  let _curTid = "";
  let _replyPid = "";
  let _replyPicked = [];
  let _postPicked = [];
  let _mediaPickTarget = "reply"; // "reply" | "post"
  let _wasJobRunning = false;

  function renderNavBadge(ov) {
    const b = $("navTiebaBadge");
    if (!b || !ov) return;
    const cfg = ov.config || {};
    const st = ov.state || {};
    if (ov.breaker && ov.breaker.tripped) {
      b.textContent = "熔断";
      return;
    }
    if (!ov.has_cookie) {
      b.textContent = "未绑";
      return;
    }
    const mode = cfg.dry_run ? "试跑" : "实发";
    b.textContent = st.daily_replies > 0 ? `${st.daily_replies}帖` : mode;
  }

  function renderOverview(ov) {
    _ov = ov;
    renderNavBadge(ov);
    const cfg = ov.config || {};
    const st = ov.state || {};
    const br = ov.breaker || {};
    const login = ov.login || {};
    const presets = ov.presets || {};
    const lvl = ov.activity_level || cfg.activity_level || "normal";
    const curPreset = presets[lvl] || {};

    // Top status line
    const modeTxt = cfg.dry_run ? "🧪 试跑验货模式（只出草稿不实发）" : "🚀 实发模式（已启用白名单+四道限额+熔断保护）";
    const autoTxt = cfg.auto_browse_enabled ? "后台自动逛吧已开" : "后台自动逛吧已关";
    if ($("tbStatusLine")) {
      $("tbStatusLine").textContent = `${modeTxt} · ${autoTxt} · 水贴积极性【${ov.activity_label || "正常"}】`;
    }

    // Breaker banner
    const rb = $("tbRiskBanner");
    if (rb) {
      rb.hidden = !br.tripped;
      if (br.tripped && $("tbRiskText")) {
        const mins = Math.max(1, Math.floor((br.remaining_sec || 60) / 60));
        $("tbRiskText").textContent = `🛑 触发风控自动熔断冷却中（剩余约 ${mins} 分钟：${br.reason || "安全验证"}）`;
      }
    }

    // Busy banner
    const job = ov.job || {};
    const bb = $("tbBusyBanner");
    if (bb) {
      bb.hidden = !job.running;
      if (job.running && $("tbBusyText")) {
        $("tbBusyText").textContent = job.message || "小汐正在贴吧行动中…";
      }
    }
    if (_wasJobRunning && !job.running) {
      if (job.last_error) toast(`贴吧任务中止：${job.last_error}`);
      else toast("贴吧后台任务已完成，已同步最新草稿与日记");
    }
    _wasJobRunning = !!job.running;
    schedulePoll(job.running ? 2800 : 12000);

    // Quota chips
    const qs = $("tbQuotaStrip");
    if (qs) {
      const modeCls = cfg.dry_run ? "dry" : "live";
      qs.innerHTML = `
        <span class="tb-qchip ${modeCls}">${cfg.dry_run ? "🧪 试跑模式" : "🚀 实发模式"}</span>
        <span class="tb-qchip">💬 今日回帖 <b>${st.daily_replies || 0} / ${cfg.max_replies_per_day || 12}</b></span>
        <span class="tb-qchip">✍️ 今日发帖 <b>${st.daily_threads || 0} / ${cfg.max_threads_per_day || 2}</b></span>
        <span class="tb-qchip">🎚️ 积极性 <b>${esc(ov.activity_label || "正常")}</b>（每 ${cfg.browse_interval_min || 45} 分逛吧）</span>
        <span class="tb-qchip">⏱️ 最小间隔 <b>${cfg.min_post_interval_sec || 180}s</b></span>
        <span class="tb-qchip">🖼️ 发图 <b>${cfg.allow_images !== false ? "开" : "关"}</b></span>
      `;
    }

    // Login badge
    const lb = $("tbLoginBadge");
    const ls = $("tbLoginSub");
    if (lb && ls) {
      if (ov.has_cookie && login.logged_in) {
        lb.className = "tb-login-badge";
        lb.textContent = login.unverified ? "✅ 已绑定 BDUSS" : `✅ ${login.uname || "已登录"}`;
        ls.textContent = login.uid ? `UID: ${login.uid} · App 通道就绪` : "点击「核验登录」可刷新贴吧昵称与 UID";
      } else if (ov.has_cookie) {
        lb.className = "tb-login-badge off";
        lb.textContent = "⚠️ 凭据需检查";
        ls.textContent = login.error || "登录校验未通过";
      } else {
        lb.className = "tb-login-badge off";
        lb.textContent = "未绑定 BDUSS";
        ls.textContent = "仅可只读看帖与试跑；粘贴 BDUSS 保存后即可实发与查回复";
      }
    }

    // Whitelist bar chips + dropdowns
    const bars = Array.isArray(cfg.whitelist_bars) && cfg.whitelist_bars.length ? cfg.whitelist_bars : ["大肥鱼"];
    const chipBox = $("tbBarChips");
    if (chipBox) {
      chipBox.innerHTML = bars
        .map(
          (b) =>
            `<span class="tb-bar-chip">${esc(b)}吧<button type="button" data-del-bar="${esc(b)}" title="移除白名单">×</button></span>`
        )
        .join("");
    }
    for (const selId of ["tbBarSelect", "tbPostBarSelect"]) {
      const sel = $(selId);
      if (!sel) continue;
      const prev = sel.value;
      sel.innerHTML = bars.map((b) => `<option value="${esc(b)}">${esc(b)}吧</option>`).join("");
      if (bars.includes(prev)) sel.value = prev;
    }

    // Dry-run seg
    qsa("#tbDryRunSeg button").forEach((b) => b.classList.toggle("active", (b.dataset.v === "true") === !!cfg.dry_run));

    // Mood seg + hint + custom box
    qsa("#tbMoodSeg button").forEach((b) => b.classList.toggle("active", b.dataset.v === lvl));
    const cusBox = $("tbCustomBox");
    if (cusBox) {
      cusBox.hidden = lvl !== "custom";
      const setNum = (id, v) => {
        const el = $(id);
        if (el && document.activeElement !== el) el.value = v;
      };
      setNum("tbCusBrowse", cfg.browse_interval_min ?? 20);
      setNum("tbCusReply", cfg.reply_poll_interval_min ?? 5);
      setNum("tbCusAutoThread", cfg.autothread_interval_min ?? 180);
      setNum("tbCusInspect", cfg.max_inspect ?? 3);
      setNum("tbCusPerRound", cfg.max_replies_per_round ?? 3);
      setNum("tbCusDaily", cfg.max_replies_per_day ?? 30);
      setNum("tbCusDailyThreads", cfg.max_threads_per_day ?? 4);
      setNum("tbCusGap", cfg.min_post_interval_sec ?? 45);
      if ($("tbCusEagerness") && document.activeElement !== $("tbCusEagerness")) {
        $("tbCusEagerness").value = cfg.custom_judge_eagerness || "active";
      }
    }
    if ($("tbMoodHint")) {
      $("tbMoodHint").textContent =
        `当前【${curPreset.label || ov.activity_label || "正常"}】：逛吧每 ${cfg.browse_interval_min || 45} 分 · ` +
        `查回复每 ${cfg.reply_poll_interval_min || 12} 分 · 每轮看 ${cfg.max_inspect || 2} 帖/回 ${cfg.max_replies_per_round || 2} 条 · ` +
        `每日回帖上限 ${cfg.max_replies_per_day || 12} / 新帖 ${cfg.max_threads_per_day || 2} · 最小间隔 ${cfg.min_post_interval_sec || 180}s` +
        "（同轮内自动等够间隔再发，不再白白跳过）";
    }

    // Toggles & advanced nums
    if ($("chkTbAutoBrowse")) $("chkTbAutoBrowse").checked = !!cfg.auto_browse_enabled;
    if ($("chkTbAutoThread")) $("chkTbAutoThread").checked = !!cfg.allow_new_thread;
    if ($("chkTbAllowImages")) $("chkTbAllowImages").checked = cfg.allow_images !== false;
    if ($("chkTbAllowAt")) $("chkTbAllowAt").checked = !!cfg.allow_at_reply;
    if ($("tbQuietStart") && document.activeElement !== $("tbQuietStart")) $("tbQuietStart").value = cfg.quiet_start_hour ?? 2;
    if ($("tbQuietEnd") && document.activeElement !== $("tbQuietEnd")) $("tbQuietEnd").value = cfg.quiet_end_hour ?? 8;
    if ($("tbMaxTurns") && document.activeElement !== $("tbMaxTurns")) $("tbMaxTurns").value = cfg.max_turns_per_thread ?? 4;
    if ($("tbVoiceStyleInput") && document.activeElement !== $("tbVoiceStyleInput")) {
      $("tbVoiceStyleInput").value = cfg.voice_style ?? "";
    }

    renderDiary();
  }

  function renderDiary() {
    const box = $("tbDiaryList");
    if (!box || !_ov) return;
    const kw = ($("tbDiaryFilter")?.value || "").trim().toLowerCase();
    const list = (_ov.diary || []).filter((it) => {
      if (!kw) return true;
      const hay = `${it.bar || ""} ${it.title || ""} ${it.summary || ""} ${it.reply || ""} ${it.inner_thought || ""}`.toLowerCase();
      return hay.includes(kw);
    });
    if ($("tbDiaryCount")) $("tbDiaryCount").textContent = `共 ${list.length} 条记录`;
    if (!list.length) {
      box.innerHTML = `<div class="muted small" style="padding:18px;text-align:center">暂无贴吧行动日记</div>`;
      return;
    }
    box.innerHTML = list
      .map((it) => {
        const url = it.tid ? `https://tieba.baidu.com/p/${encodeURIComponent(it.tid)}` : "";
        const stRaw = String(it.status || "");
        const sumRaw = String(it.summary || "");
        let badgeHtml = "";
        if (it.sent === true || stRaw.startsWith("sent") || sumRaw.includes("已实发") || sumRaw.includes("发了回复") || sumRaw.includes("发了新主贴")) {
          badgeHtml = `<span class="tb-st-pill sent">🚀 已实发</span>`;
        } else if (stRaw.includes("limit_skip") || sumRaw.includes("limit_skip")) {
          badgeHtml = `<span class="tb-st-pill skip">⏳ 间隔跳过未发</span>`;
        } else if (stRaw.includes("dry_run") || sumRaw.includes("dry_run") || sumRaw.includes("试跑")) {
          badgeHtml = `<span class="tb-st-pill dry">🧪 试跑草稿</span>`;
        } else if (stRaw.includes("blocked") || stRaw.includes("error")) {
          badgeHtml = `<span class="tb-st-pill err">🛡️ 拦截/异常</span>`;
        } else {
          badgeHtml = `<span class="tb-st-pill skip">⏭️ 未实发/跳过</span>`;
        }
        return `
          <div class="tb-diary-item">
            <div class="tb-floor-head">
              <span>${badgeHtml} <b>${esc(it.bar || "?")}吧</b> · ${esc(it.time || "")}</span>
              <span>${url ? `<a href="${safeUrl(url)}" target="_blank" rel="noopener">p/${esc(it.tid)} ↗</a>` : ""}</span>
            </div>
            <div style="font-weight:600;font-size:13.5px">${esc(it.title || it.summary || "")}</div>
            <div class="muted small" style="margin-top:2px">${esc(it.summary || "")}${stRaw ? ` · ${esc(stRaw)}` : ""}</div>
            ${it.reply ? `<div class="tb-diary-reply">${esc(it.reply)}</div>` : ""}
            ${it.inner_thought ? `<div class="muted small" style="margin-top:5px">💭 ${esc(it.inner_thought)}</div>` : ""}
          </div>
        `;
      })
      .join("");
  }

  async function refresh(forceVerify = false) {
    const res = await api(`/api/tieba/overview${forceVerify ? "?verify=1" : ""}`);
    if (res.ok) {
      renderOverview(res);
    } else if (_active) {
      toast(`加载贴吧状态失败：${res.error || "未知错误"}`);
    }
  }

  async function updateConfig(patch, okMsg) {
    const res = await api("/api/tieba/config", patch);
    if (res.ok) {
      renderOverview(res);
      if (okMsg) toast(okMsg);
    } else {
      toast(`保存失败：${res.error || "未知错误"}`);
      refresh(false);
    }
  }

  async function loadBarList() {
    const bar = $("tbBarSelect")?.value || "";
    const box = $("tbThreadList");
    if (box) box.innerHTML = `<div class="muted small" style="padding:18px;text-align:center">正在拉取「${esc(bar)}吧」第 ${_page} 页…</div>`;
    const res = await api(`/api/tieba/list?bar=${encodeURIComponent(bar)}&pn=${_page}`);
    if (!res.ok) {
      if (box) box.innerHTML = `<div class="muted small" style="padding:18px;color:#b91c1c">⚠️ ${esc(res.error || "拉取失败")}</div>`;
      return;
    }
    if ($("tbPageLabel")) $("tbPageLabel").textContent = `第 ${res.pn || _page} 页`;
    const arr = res.threads || [];
    if (!arr.length) {
      if (box) box.innerHTML = `<div class="muted small" style="padding:18px;text-align:center">本页暂无帖子</div>`;
      return;
    }
    box.innerHTML = arr
      .map(
        (t) => `
          <div class="tb-thread-item ${String(t.tid) === String(_curTid) ? "active" : ""}" data-tid="${esc(t.tid)}">
            <div class="tb-thread-title">${t.is_top ? '<span class="tb-qchip" style="padding:1px 6px;margin-right:4px">置顶</span>' : ""}${esc(t.title || "(无标题)")}</div>
            ${t.abstract ? `<div class="tb-thread-abs">${esc(t.abstract)}</div>` : ""}
            <div class="tb-thread-meta">
              <span>p/${esc(t.tid)}</span>
              <span>💬 ${t.reply_num || 0}</span>
              <span>👤 ${esc(t.author_name || "吧友")}</span>
            </div>
          </div>
        `
      )
      .join("");
  }

  async function openThread(tid) {
    _curTid = String(tid || "");
    _replyPid = "";
    syncReplyFloorMode();
    qsa(".tb-thread-item").forEach((el) => el.classList.toggle("active", el.dataset.tid === _curTid));
    if ($("tbThreadEmpty")) $("tbThreadEmpty").hidden = true;
    if ($("tbThreadView")) $("tbThreadView").hidden = false;
    if ($("tbAiDraftMeta")) $("tbAiDraftMeta").hidden = true;
    if ($("tbDetTitle")) $("tbDetTitle").textContent = `加载帖子 p/${_curTid}…`;
    if ($("tbDetFloor1")) $("tbDetFloor1").textContent = "正在拉取完整 1 楼正文、高清原图、高赞热楼与楼中楼…";
    if ($("tbDetImgs")) {
      $("tbDetImgs").hidden = true;
      $("tbDetImgs").innerHTML = "";
    }
    if ($("tbDetFloors")) $("tbDetFloors").innerHTML = "";

    const res = await api(`/api/tieba/thread?tid=${encodeURIComponent(_curTid)}&images=1`);
    if (!res.ok) {
      if ($("tbDetFloor1")) $("tbDetFloor1").textContent = `⚠️ 读取失败：${res.error || "未知"}`;
      return;
    }
    $("tbDetTitle").textContent = res.title || `p/${res.tid}`;
    $("tbDetMeta").textContent = `${res.bar || "?"}吧 · p/${res.tid} · 共 ${res.reply_num || 0} 回复`;
    $("tbDetLink").href = safeUrl(res.url);
    $("tbDetFloor1").textContent = res.floor1_text || "（纯标题或纯图帖，请看下方配图）";

    const imgs = res.images || [];
    if (imgs.length) {
      $("tbDetImgs").hidden = false;
      $("tbDetImgs").innerHTML = imgs
        .map((u) => `<a href="${safeUrl(u)}" target="_blank" rel="noopener"><img src="${safeUrl(u)}" alt="帖子配图" /></a>`)
        .join("");
    }

    const allFloors = [];
    const seenPid = new Set();
    for (const fl of [...(res.hot_floors || []), ...(res.floors || [])]) {
      const pid = String(fl.pid || "");
      if (pid && seenPid.has(pid)) continue;
      if (pid) seenPid.add(pid);
      allFloors.push(fl);
    }
    if (!allFloors.length) {
      $("tbDetFloors").innerHTML = `<div class="muted small">暂无更多楼层</div>`;
      return;
    }
    $("tbDetFloors").innerHTML = allFloors
      .map((fl) => {
        const subs = (fl.subs || [])
          .map((sp) => `<div><b>${esc(sp.author_name || "吧友")}：</b>${esc(sp.text || "")}</div>`)
          .join("");
        return `
          <div class="tb-floor-item">
            <div class="tb-floor-head">
              <span>#${esc(fl.floor)}楼 · <b>${esc(fl.author_name || "吧友")}</b> · 👍 ${fl.likes || 0}</span>
              <button type="button" class="btn-v2 ghost sm" data-reply-pid="${esc(fl.pid)}" data-reply-floor="${esc(fl.floor)}" style="height:24px;padding:0 8px;font-size:11.5px">回这层</button>
            </div>
            <div class="tb-floor-body">${esc(fl.text || "（图楼）")}</div>
            ${subs ? `<div class="tb-sub-list">${subs}</div>` : ""}
          </div>
        `;
      })
      .join("");
  }

  function syncReplyFloorMode(floorNum) {
    const lbl = $("tbReplyModeLbl");
    const rst = $("btnTbResetReplyFloor");
    if (!lbl || !rst) return;
    if (_replyPid) {
      lbl.textContent = `回复楼中楼（#${floorNum || "?"}楼 pid=${_replyPid}，楼中楼仅发文字与表情）`;
      rst.hidden = false;
    } else {
      lbl.textContent = "回复主楼（支持配图 / 表情包 / 黄豆表情）";
      rst.hidden = true;
    }
  }

  function renderPickedImgs(target) {
    const arr = target === "reply" ? _replyPicked : _postPicked;
    const box = $(target === "reply" ? "tbReplyPickedImgs" : "tbPostPickedImgs");
    if (!box) return;
    box.innerHTML = arr
      .map(
        (it, idx) => `
          <span class="tb-picked-tag">
            <img src="${safeUrl(it.url)}" alt="" />
            <span>${esc(it.name)}</span>
            <button type="button" data-rm-picked="${target}" data-idx="${idx}">×</button>
          </span>
        `
      )
      .join("");
  }

  async function openMediaPicker(target) {
    _mediaPickTarget = target;
    const modal = $("tbMediaModal");
    if (modal) modal.hidden = false;
    await searchPickMedia("");
  }

  async function searchPickMedia(q) {
    const grid = $("tbMediaGrid");
    if (grid) grid.innerHTML = `<div class="muted small" style="padding:16px">加载安全图库…</div>`;
    const res = await api(`/api/tieba/media_pick?q=${encodeURIComponent(q || "")}`);
    const items = res.items || [];
    if (!items.length) {
      grid.innerHTML = `<div class="muted small" style="padding:16px">没有找到匹配的表情包或图片</div>`;
      return;
    }
    grid.innerHTML = items
      .map(
        (it, idx) => `
          <div class="tb-media-card" data-pick-idx="${idx}" data-path="${esc(it.path)}" data-name="${esc(it.name)}" data-url="${esc(it.url)}">
            <img src="${safeUrl(it.url)}" alt="${esc(it.name)}" loading="lazy" />
            <div class="cap">[${esc(it.kind)}] ${esc(it.name)}</div>
          </div>
        `
      )
      .join("");
  }

  async function loadRepliesList() {
    const box = $("tbRepliesList");
    if (box) box.innerHTML = `<div class="muted small" style="padding:16px;text-align:center">正在拉取白名单吧「回复我的」通知…</div>`;
    const res = await api("/api/tieba/replies");
    if (!res.ok) {
      box.innerHTML = `<div class="muted small" style="padding:16px;color:#b91c1c">⚠️ ${esc(res.error || "拉取失败")}</div>`;
      return;
    }
    const list = res.notices || [];
    if (!list.length) {
      box.innerHTML = `<div class="muted small" style="padding:16px;text-align:center">共查了 ${res.total || 0} 条通知，白名单吧目前暂无新回复</div>`;
      return;
    }
    box.innerHTML = list
      .map(
        (n) => `
          <div class="tb-diary-item">
            <div class="tb-floor-head">
              <span><b>${esc(n.fname || "?")}吧</b> · ${esc(n.replyer_name || "吧友")}</span>
              <button type="button" class="btn-v2 ghost sm" data-open-tid="${esc(n.tid)}" style="height:24px;padding:0 9px;font-size:11.5px">📖 展开原帖</button>
            </div>
            <div class="muted small">原帖：《${esc(n.title || "")}》 (p/${esc(n.tid)})</div>
            <div class="tb-diary-reply">${esc(n.content || "")}</div>
          </div>
        `
      )
      .join("");
  }

  function insertTextAtCursor(el, ins) {
    if (!el) return;
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    el.value = el.value.slice(0, start) + ins + el.value.slice(end);
    el.focus();
    el.selectionStart = el.selectionEnd = start + ins.length;
  }

  function switchSubPane(pane) {
    qsa("#tbSubTabs button").forEach((b) => b.classList.toggle("active", b.dataset.pane === pane));
    qsa("[data-tb-pane]").forEach((p) => p.classList.toggle("active", p.dataset.tbPane === pane));
    if (pane === "replies") loadRepliesList();
    if (pane === "diary") renderDiary();
  }

  function schedulePoll(ms) {
    if (_pollTimer) clearTimeout(_pollTimer);
    if (!_active) return;
    _pollTimer = setTimeout(() => {
      if (_active) refresh(false);
    }, ms);
  }

  function bindEvents() {
    $("btnTbRefresh")?.addEventListener("click", () => refresh(false));
    $("btnTbVerifyLogin")?.addEventListener("click", async () => {
      toast("正在实时核验贴吧登录态…");
      await refresh(true);
      toast(_ov?.login?.logged_in ? `核验通过：${_ov.login.uname} (UID ${_ov.login.uid})` : `核验失败：${_ov?.login?.error || "未知"}`);
    });
    $("btnTbClearBreaker")?.addEventListener("click", async () => {
      const r = await api("/api/tieba/breaker/clear", {});
      if (r.ok) {
        renderOverview(r);
        toast("已解除贴吧风控熔断冷却");
      }
    });
    $("btnTbSaveCookie")?.addEventListener("click", async () => {
      const raw = ($("tbCookieInput")?.value || "").trim();
      if (!raw) return toast("请先粘贴贴吧 BDUSS 或 Cookie");
      toast("正在保存并核验贴吧凭据…");
      const r = await api("/api/tieba/cookie", { raw_cookie: raw });
      if (r.ok) {
        $("tbCookieInput").value = "";
        renderOverview(r);
        toast(r.login?.logged_in ? `绑定成功：${r.login.uname}` : `已保存，但核验异常：${r.login?.error || ""}`);
      } else {
        toast(`保存失败：${r.error || "未知错误"}`);
      }
    });
    $("btnTbClearCookie")?.addEventListener("click", async () => {
      if (!confirm("确定清除本地保存的贴吧 BDUSS 凭据吗？")) return;
      const r = await api("/api/tieba/cookie", { clear: true });
      if (r.ok) {
        renderOverview(r);
        toast("已清除贴吧凭据");
      }
    });

    // Whitelist add/remove
    $("btnTbAddBar")?.addEventListener("click", () => {
      const v = ($("tbAddBarInput")?.value || "").trim().replace(/吧+$/, "");
      if (!v) return toast("请输入要添加的贴吧名");
      $("tbAddBarInput").value = "";
      updateConfig({ add_bar: v }, `已添加白名单：${v}吧`);
    });
    $("tbBarChips")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-del-bar]");
      if (!btn) return;
      updateConfig({ del_bar: btn.dataset.delBar }, `已移除 ${btn.dataset.delBar}吧`);
    });

    // Dry-run & Mood segs
    $("tbDryRunSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-v]");
      if (!btn) return;
      const dry = btn.dataset.v === "true";
      updateConfig({ dry_run: dry }, dry ? "已切换为试跑验货模式" : "🚀 已开启贴吧实发模式");
    });
    $("tbMoodSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-v]");
      if (!btn) return;
      const v = btn.dataset.v;
      if (v === "custom") {
        if ($("tbCustomBox")) $("tbCustomBox").hidden = false;
        updateConfig({ activity_level: "custom" }, "已切换到【自定义模式】，可自由调整下方所有频率与额度");
        return;
      }
      updateConfig({ activity_level: v }, `水贴积极性已切换为【${btn.textContent.trim()}】`);
    });
    $("btnTbSaveCustom")?.addEventListener("click", () => {
      updateConfig(
        {
          activity_level: "custom",
          browse_interval_min: Number($("tbCusBrowse")?.value || 20),
          reply_poll_interval_min: Number($("tbCusReply")?.value || 5),
          autothread_interval_min: Number($("tbCusAutoThread")?.value || 180),
          max_inspect: Number($("tbCusInspect")?.value || 3),
          max_replies_per_round: Number($("tbCusPerRound")?.value || 3),
          max_replies_per_day: Number($("tbCusDaily")?.value || 30),
          max_threads_per_day: Number($("tbCusDailyThreads")?.value || 4),
          min_post_interval_sec: Number($("tbCusGap")?.value || 45),
          custom_judge_eagerness: $("tbCusEagerness")?.value || "active",
        },
        "✅ 自定义贴吧频率与额度已保存并生效"
      );
    });

    // Toggles
    $("chkTbAutoBrowse")?.addEventListener("change", (e) => updateConfig({ auto_browse_enabled: e.target.checked }, e.target.checked ? "已开启后台自主逛吧" : "已关闭后台自主逛吧"));
    $("chkTbAutoThread")?.addEventListener("change", (e) => updateConfig({ allow_new_thread: e.target.checked }, e.target.checked ? "已开启后台低频开新帖" : "已关闭后台自主开新帖"));
    $("chkTbAllowImages")?.addEventListener("change", (e) => updateConfig({ allow_images: e.target.checked }, e.target.checked ? "已允许贴吧发图与表情包" : "已关闭贴吧发图"));
    $("chkTbAllowAt")?.addEventListener("change", (e) => updateConfig({ allow_at_reply: e.target.checked }, e.target.checked ? "已开启响应 @我的" : "已关闭响应 @我的"));
    $("btnTbSaveAdv")?.addEventListener("click", () => {
      updateConfig(
        {
          quiet_start_hour: Number($("tbQuietStart")?.value || 2),
          quiet_end_hour: Number($("tbQuietEnd")?.value || 8),
          max_turns_per_thread: Number($("tbMaxTurns")?.value || 4),
        },
        "已保存休眠时段与互动轮数微调"
      );
    });
    $("btnTbSaveStyle")?.addEventListener("click", () => {
      const v = ($("tbVoiceStyleInput")?.value || "").trim();
      updateConfig({ voice_style: v }, v ? "🎭 贴吧说话风格已更新（下次发帖自动刷新会话）" : "🎭 已清空风格限制，小汐完全随性发挥");
    });
    $("btnTbClearStyle")?.addEventListener("click", () => {
      if ($("tbVoiceStyleInput")) $("tbVoiceStyleInput").value = "";
      updateConfig({ voice_style: "" }, "🎭 已清空风格限制，小汐完全随性发挥");
    });

    // Run browse / replies
    const runBrowse = async () => {
      const bar = $("tbBarSelect")?.value || "";
      const r = await api("/api/tieba/run_browse", { bar });
      if (r.ok) {
        toast(`已出发逛「${bar || "白名单"}吧」，完成后自动刷新日记`);
        _wasJobRunning = true;
        refresh(false);
      } else {
        toast(r.error || "启动逛吧失败");
      }
    };
    const runReplies = async () => {
      const r = await api("/api/tieba/run_replies", {});
      if (r.ok) {
        toast("已开始主脑巡检「回复我的」通知");
        _wasJobRunning = true;
        refresh(false);
      } else {
        toast(r.error || "启动回复巡检失败");
      }
    };
    $("btnTbRunBrowse")?.addEventListener("click", runBrowse);
    $("btnTbRunReplies")?.addEventListener("click", runReplies);
    $("btnTbAutoHandleReplies")?.addEventListener("click", runReplies);

    // Sub tabs
    $("tbSubTabs")?.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-pane]");
      if (b) switchSubPane(b.dataset.pane);
    });

    // Bar list & pagination
    $("btnTbLoadList")?.addEventListener("click", () => {
      _page = 1;
      loadBarList();
    });
    $("tbBarSelect")?.addEventListener("change", () => {
      _page = 1;
      loadBarList();
    });
    $("btnTbPrevPage")?.addEventListener("click", () => {
      if (_page > 1) {
        _page -= 1;
        loadBarList();
      }
    });
    $("btnTbNextPage")?.addEventListener("click", () => {
      _page += 1;
      loadBarList();
    });
    $("tbThreadList")?.addEventListener("click", (e) => {
      const it = e.target.closest(".tb-thread-item[data-tid]");
      if (it) openThread(it.dataset.tid);
    });
    $("tbDetFloors")?.addEventListener("click", (e) => {
      const b = e.target.closest("[data-reply-pid]");
      if (!b) return;
      _replyPid = b.dataset.replyPid || "";
      syncReplyFloorMode(b.dataset.replyFloor);
      $("tbReplyText")?.focus();
    });
    $("btnTbResetReplyFloor")?.addEventListener("click", () => {
      _replyPid = "";
      syncReplyFloorMode();
    });

    // Emoji quick-insert buttons
    qsa(".tb-emoji-bar").forEach((bar) => {
      bar.addEventListener("click", (e) => {
        const b = e.target.closest(".tb-emo-btn[data-ins]");
        if (!b) return;
        insertTextAtCursor($(bar.dataset.target), b.dataset.ins);
      });
    });

    // AI draft reply
    $("btnTbAiDraftReply")?.addEventListener("click", async () => {
      if (!_curTid) return toast("请先选择一条帖子");
      const btn = $("btnTbAiDraftReply");
      btn.disabled = true;
      btn.textContent = "⏳ 小汐思考中…";
      try {
        const r = await api("/api/tieba/ai_draft_reply", { tid: _curTid });
        if (!r.ok) return toast(`拟稿失败：${r.error || "未知"}`);
        const rec = r.draft_record || {};
        if (rec.draft) $("tbReplyText").value = rec.draft;
        const metaBox = $("tbAiDraftMeta");
        if (metaBox) {
          metaBox.hidden = false;
          metaBox.innerHTML =
            `<b>判官结论：</b>action=${esc(rec.action)} · bait=${esc(rec.bait_risk)}（${esc(rec.bait_reason || "安全")}）<br>` +
            `<b>抓到的槽点：</b>${esc(rec.angle || "-")}<br>` +
            `<b>小汐内心 OS：</b>${esc(rec.inner_thought || "-")}`;
        }
        if (rec.images && rec.images.length) {
          _replyPicked = rec.images.map((p) => ({
            path: p,
            name: p.split(/[\\/]/).pop(),
            url: `/api/tieba/safe_media?path=${encodeURIComponent(p)}`,
          }));
          renderPickedImgs("reply");
        }
        toast(rec.draft ? "小汐已写好草稿，可直接修改后发送" : `判官建议跳过：${rec.status || ""}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "🤖 小汐现写草稿";
      }
    });

    // Send reply
    $("btnTbSendReply")?.addEventListener("click", async () => {
      if (!_curTid) return toast("请先选择帖子");
      const text = ($("tbReplyText")?.value || "").trim();
      if (!text) return toast("请输入回复正文");
      const btn = $("btnTbSendReply");
      btn.disabled = true;
      try {
        const r = await api("/api/tieba/reply", {
          tid: _curTid,
          pid: _replyPid,
          text,
          images: _replyPicked.map((x) => x.path),
          meme: ($("tbReplyMeme")?.value || "").trim(),
        });
        if (!r.ok) return toast(`发送失败：${r.error || "未知"}`);
        toast(r.message || "已完成");
        $("tbReplyText").value = "";
        $("tbReplyMeme").value = "";
        _replyPicked = [];
        renderPickedImgs("reply");
        refresh(false);
      } finally {
        btn.disabled = false;
      }
    });

    // Compose new thread
    $("tbPostTitle")?.addEventListener("input", (e) => {
      if ($("tbPostTitleCount")) $("tbPostTitleCount").textContent = `${e.target.value.length}/30`;
    });
    $("btnTbAiDraftThread")?.addEventListener("click", async () => {
      const bar = $("tbPostBarSelect")?.value || "";
      const topic = ($("tbPostTopicHint")?.value || "").trim();
      const btn = $("btnTbAiDraftThread");
      btn.disabled = true;
      btn.textContent = "⏳ 构思中…";
      try {
        const r = await api("/api/tieba/ai_draft_thread", { bar, topic });
        if (!r.ok) return toast(`构思失败：${r.error || "未知"}`);
        $("tbPostTitle").value = r.title || "";
        $("tbPostContent").value = r.content || "";
        if ($("tbPostTitleCount")) $("tbPostTitleCount").textContent = `${(r.title || "").length}/30`;
        toast("小汐已构思好标题与正文，检查无误后可点击发布");
      } finally {
        btn.disabled = false;
        btn.textContent = "✨ 小汐构思标题正文";
      }
    });
    $("btnTbPublishThread")?.addEventListener("click", async () => {
      const bar = $("tbPostBarSelect")?.value || "";
      const title = ($("tbPostTitle")?.value || "").trim();
      const text = ($("tbPostContent")?.value || "").trim();
      if (!title || !text) return toast("请填写标题和正文");
      const btn = $("btnTbPublishThread");
      btn.disabled = true;
      try {
        const r = await api("/api/tieba/post", {
          bar,
          title,
          text,
          images: _postPicked.map((x) => x.path),
          meme: ($("tbPostMeme")?.value || "").trim(),
        });
        if (!r.ok) return toast(`发布失败：${r.error || "未知"}`);
        toast(r.message || "已完成");
        const box = $("tbPostResultBox");
        if (box) {
          box.hidden = false;
          box.textContent = r.message + (r.warnings?.length ? `（提示：${r.warnings.join("；")}）` : "");
        }
        if (r.sent) {
          $("tbPostTitle").value = "";
          $("tbPostContent").value = "";
          $("tbPostMeme").value = "";
          _postPicked = [];
          renderPickedImgs("post");
        }
        refresh(false);
      } finally {
        btn.disabled = false;
      }
    });

    // Media picker modal
    $("btnTbReplyPickMedia")?.addEventListener("click", () => openMediaPicker("reply"));
    $("btnTbPostPickMedia")?.addEventListener("click", () => openMediaPicker("post"));
    $("btnTbCloseMedia")?.addEventListener("click", () => {
      if ($("tbMediaModal")) $("tbMediaModal").hidden = true;
    });
    $("btnTbMediaSearch")?.addEventListener("click", () => searchPickMedia($("tbMediaSearch")?.value || ""));
    $("tbMediaSearch")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") searchPickMedia(e.target.value);
    });
    $("tbMediaGrid")?.addEventListener("click", (e) => {
      const card = e.target.closest(".tb-media-card[data-path]");
      if (!card) return;
      const arr = _mediaPickTarget === "reply" ? _replyPicked : _postPicked;
      if (arr.length >= 3) return toast("每条帖子/回复最多附带 3 张图片");
      if (!arr.some((x) => x.path === card.dataset.path)) {
        arr.push({ path: card.dataset.path, name: card.dataset.name, url: card.dataset.url });
        renderPickedImgs(_mediaPickTarget);
      }
      if ($("tbMediaModal")) $("tbMediaModal").hidden = true;
    });
    document.addEventListener("click", (e) => {
      const rm = e.target.closest("[data-rm-picked]");
      if (!rm) return;
      const t = rm.dataset.rmPicked;
      const idx = Number(rm.dataset.idx);
      const arr = t === "reply" ? _replyPicked : _postPicked;
      arr.splice(idx, 1);
      renderPickedImgs(t);
    });

    // Replies list -> open thread
    $("btnTbLoadReplies")?.addEventListener("click", loadRepliesList);
    $("tbRepliesList")?.addEventListener("click", (e) => {
      const b = e.target.closest("[data-open-tid]");
      if (!b) return;
      switchSubPane("browse");
      openThread(b.dataset.openTid);
    });

    // Diary filter
    $("tbDiaryFilter")?.addEventListener("input", renderDiary);
  }

  let _bound = false;
  function ensureInit() {
    if (_bound) return;
    _bound = true;
    bindEvents();
  }

  window.TiebaPanel = {
    async enter() {
      ensureInit();
      _active = true;
      await refresh(false);
      if ($("tbThreadList") && !$("tbThreadList").querySelector(".tb-thread-item")) {
        loadBarList();
      }
    },
    leave() {
      _active = false;
      if (_pollTimer) {
        clearTimeout(_pollTimer);
        _pollTimer = null;
      }
    },
    refresh,
  };

  // 启动后异步刷新一次左侧栏徽标
  setTimeout(() => {
    api("/api/tieba/overview").then((r) => {
      if (r.ok) renderNavBadge(r);
    });
  }, 1500);
})();
