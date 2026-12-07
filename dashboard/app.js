(() => {
  const $ = (id) => document.getElementById(id);

  let currentOverview = null;
  let allMemes = [];
  let allBiliItems = [];
  let biliFilter = "all";
  let allGhItems = [];
  let ghFilter = "all";
  let ghSort = "time";
  let activeTab = "overview";
  let liveNextTickSec = 0;
  let liveTickIntervalSec = 120;

  // Render caches to eliminate DOM flicker & preserve selection/scroll
  const cacheHashes = {
    mindNotes: "",
    ticks: "",
    urgeChart: "",
    thoughts: "",
    todos: "",
    ponder: "",
    refl: "",
    soulSummary: "",
    prefs: "",
    prefHist: "",
    interests: "",
    masterTaste: "",
    thinking: "",
    logs: "",
    sanctuary: "",
    bili: "",
    github: "",
  };

  function showToast(msg) {
    const box = $("toastBox");
    box.textContent = msg;
    box.hidden = false;
    clearTimeout(box._t);
    box._t = setTimeout(() => { box.hidden = true; }, 3200);
  }

  function fmtDur(sec) {
    if (sec == null || sec < 0) return "--";
    if (sec < 60) return `${sec}秒`;
    if (sec < 3600) return `${Math.floor(sec / 60)}分${sec % 60}秒`;
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    return `${h}小时${m}分`;
  }

  function fmtVideoDur(sec) {
    const s = Math.max(0, Math.round(Number(sec || 0)));
    if (!s) return "--:--";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const mm = String(m).padStart(2, "0");
    const rr = String(r).padStart(2, "0");
    return h > 0 ? `${h}:${mm}:${rr}` : `${mm}:${rr}`;
  }

  function fmtViews(v) {
    const n = Number(v || 0);
    if (!n) return "";
    if (n >= 100000000) return `${(n / 100000000).toFixed(1)}亿播放`;
    if (n >= 10000) return `${(n / 10000).toFixed(1)}万播放`;
    return `${n}播放`;
  }

  function fmtTs(ts) {
    if (!ts) return "--";
    return new Date(ts * 1000).toLocaleTimeString("zh-CN", { hour12: false });
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function escapeJsStr(s) {
    return String(s ?? "")
      .replace(/\\/g, "\\\\")
      .replace(/'/g, "\\'")
      .replace(/"/g, '\\"')
      .replace(/\r/g, "\\r")
      .replace(/\n/g, "\\n");
  }

  function safeHttpUrl(u) {
    const raw = String(u ?? "").trim();
    if (!raw) return "#";
    if (raw.startsWith("/") && !raw.startsWith("//")) return raw;
    try {
      const parsed = new URL(raw, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return raw;
    } catch {
      /* ignore invalid URL */
    }
    return "#";
  }

  function svgToBase64(svg) {
    try {
      const s = String(svg || "").trim();
      if (!s) return "";
      return btoa(unescape(encodeURIComponent(s)));
    } catch {
      return "";
    }
  }

  function renderDoodleSvgImg(svg, altText = "涂鸦") {
    const b64 = svgToBase64(svg);
    if (!b64) return "";
    return `<img class="doodle-svg-img" src="data:image/svg+xml;base64,${b64}" alt="${escapeHtml(altText)}" loading="lazy" />`;
  }

  async function apiGet(url) {
    const r = await fetch(url);
    return r.json();
  }

  async function apiPost(url, payload) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    return r.json();
  }

  function updateCountdownUi() {
    const pct = liveTickIntervalSec > 0
      ? Math.max(0, Math.min(100, ((liveTickIntervalSec - liveNextTickSec) / liveTickIntervalSec) * 100))
      : 0;
    const pctStr = `${pct.toFixed(1)}%`;

    $("tickCountdownBadge").textContent = `每${liveTickIntervalSec}s · 距下轮 ${liveNextTickSec}s`;
    $("tickProgressBar").style.width = pctStr;
    $("sidebarCountdownText").textContent = `⏱️ 距下轮小脑 ${liveNextTickSec}s`;
    $("sidebarTickInterval").textContent = `${liveTickIntervalSec}s`;
    $("sidebarTickBar").style.width = pctStr;

    const lastTick = currentOverview && (currentOverview.lifeState.last_tick_result || currentOverview.lifeState.lastTickResult);
    $("syncIndicator").textContent = lastTick
      ? `上次小脑 ${lastTick.time} (${lastTick.stage})`
      : `自动刷新 1.8s`;
  }

  setInterval(() => {
    if (liveNextTickSec > 0) {
      liveNextTickSec -= 1;
      updateCountdownUi();
    }
  }, 1000);

  // Main Navigation Tabs
  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
    activeTab = tabName;
    if (activeTab === "cabin" && window.XiaoXiCabin) { window.XiaoXiCabin.refresh(); window.XiaoXiCabin.loadShenshenCatalog(); }
    if (activeTab === "bili") loadBiliHistory();
    if (activeTab === "github") loadGithubCollection();
    if (activeTab === "sanctuary") loadSanctuary();
    if (activeTab === "mind") { loadUsageStats(); loadThinking(); loadLogs(); }
    if (activeTab === "memory") { loadMemoryV2(); if (!graphLoadedOnce) loadSoulGraph(); else drawGraph(); }
    if (activeTab === "lab") { if (!allMemes.length) loadMemes(); }
  }
  window._xiaoxiSwitchTab = switchTab;
  window._xiaoxiToast = showToast;

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btnGotoLogs").addEventListener("click", () => switchTab("mind"));
  $("btnGotoThresholdPref").addEventListener("click", () => {
    switchTab("prefs");
    setTimeout(() => {
      const rng = document.getElementById("rng_share_threshold");
      if (rng) rng.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 80);
  });

  function extractTickUrge(tk) {
    if (tk && tk.share_urge != null && !Number.isNaN(Number(tk.share_urge))) {
      return Number(tk.share_urge);
    }
    const m = String(tk?.reason || "").match(/\[冲动\s*([0-9]+(?:\.[0-9]+)?)\]/);
    return m ? Number(m[1]) : null;
  }

  function stripUrgePrefix(reason) {
    return String(reason || "").replace(/^\[冲动\s*[0-9]+(?:\.[0-9]+)?\]\s*/, "");
  }

  function renderUrgeTelemetry(lifeState, mindNotesAsc, ticksAsc) {
    const basePct = Math.round(Number(lifeState.baseShareThreshold ?? 0.6) * 100);
    const effPct = Math.round(Number(lifeState.shareThreshold ?? 0.6) * 100);
    const reasons = lifeState.shareThresholdReasons || [];

    // Build chronological impulse points from mind_notes & tick_history (deduped by ~6s window)
    const points = [];
    for (const tk of ticksAsc) {
      const u = extractTickUrge(tk);
      if (u == null) continue;
      const tPct = Math.round(Number(tk.share_threshold ?? (effPct / 100)) * 100);
      points.push({
        ts: Number(tk.ts || 0),
        time: String(tk.time || "").slice(0, 5),
        fullTime: String(tk.time || ""),
        urgePct: Math.round(u * 100),
        threshPct: tPct,
        source: tk.mode || tk.stage || "巡检",
        summary: stripUrgePrefix(tk.reason || "").slice(0, 80),
      });
    }
    for (const mn of mindNotesAsc) {
      if (mn.share_urge == null || Number.isNaN(Number(mn.share_urge))) continue;
      const mnTs = Number(mn.ts || 0);
      const dup = points.find((p) => Math.abs(p.ts - mnTs) <= 6);
      const uPct = Math.round(Number(mn.share_urge) * 100);
      const tPct = Math.round(Number(mn.share_threshold ?? (effPct / 100)) * 100);
      if (dup) {
        dup.urgePct = uPct;
        dup.threshPct = tPct;
        if (mn.inner_note) dup.summary = mn.inner_note.slice(0, 80);
      } else {
        const hhmm = String(mn.time || "").split(" ").pop().slice(0, 5);
        points.push({
          ts: mnTs,
          time: hhmm,
          fullTime: String(mn.time || ""),
          urgePct: uPct,
          threshPct: tPct,
          source: mn.source_type || "小剧场",
          summary: String(mn.inner_note || "").slice(0, 80),
        });
      }
    }
    points.sort((a, b) => a.ts - b.ts);
    const recent = points.slice(-14);
    const latest = recent.length ? recent[recent.length - 1] : null;

    // Sidebar pills
    $("sidebarThreshPill").textContent = `🎯 阈值 ${effPct}%`;
    const sbUrge = $("sidebarUrgePill");
    if (latest) {
      sbUrge.textContent = `⚡ 冲动 ${latest.urgePct}%`;
      sbUrge.classList.toggle("hot", latest.urgePct >= effPct);
    } else {
      sbUrge.textContent = "⚡ 冲动 --%";
      sbUrge.classList.remove("hot");
    }

    // Left Gauge Panel
    $("urgeThreshBig").textContent = `${effPct}%`;
    $("urgeBasePill").textContent = effPct < basePct ? `基础 ${basePct}% · 动态下调 ${basePct - effPct}%` : `基础 ${basePct}%`;
    $("urgeThreshPin").style.left = `${Math.max(4, Math.min(96, effPct))}%`;
    $("urgePinTag").textContent = `触发线 ${effPct}%`;
    const basePin = $("urgeBasePin");
    basePin.style.left = `${Math.max(2, Math.min(98, basePct))}%`;
    basePin.style.display = effPct < basePct ? "block" : "none";
    basePin.title = `基础阈值 ${basePct}%`;

    const latestBig = $("urgeLatestBig");
    const gapPill = $("urgeGapPill");
    const fill = $("urgeGaugeFill");
    if (latest) {
      const hit = latest.urgePct >= effPct;
      latestBig.textContent = `${latest.urgePct}%`;
      latestBig.classList.toggle("hot", hit);
      fill.style.width = `${Math.max(2, Math.min(100, latest.urgePct))}%`;
      fill.classList.toggle("hot", hit);
      if (hit) {
        gapPill.textContent = `🔥 已达阈值 (+${latest.urgePct - effPct}%)`;
        gapPill.style.background = "#ffe4e6";
        gapPill.style.color = "#be123c";
      } else {
        gapPill.textContent = `距触发还差 ${effPct - latest.urgePct}% (${latest.time})`;
        gapPill.style.background = "#e0f2fe";
        gapPill.style.color = "#0369a1";
      }
    } else {
      latestBig.textContent = "--%";
      latestBig.classList.remove("hot");
      fill.style.width = "0%";
      fill.classList.remove("hot");
      gapPill.textContent = "等待小脑下次评估";
      gapPill.style.background = "";
      gapPill.style.color = "";
    }

    $("urgeReasonsRow").innerHTML = reasons.length
      ? reasons.map((r) => `<span class="urge-reason-chip">✨ ${escapeHtml(r)}</span>`).join("")
      : `<span class="muted">当前无额外情绪/天气下调加成，按基础阈值 ${basePct}% 执行。</span>`;

    // Right Spark-Bar Chart (diff checked, auto-scaled Y-axis for clear headroom)
    const chartHash = JSON.stringify({ effPct, recent });
    if (chartHash !== cacheHashes.urgeChart) {
      cacheHashes.urgeChart = chartHash;
      const maxBarVal = recent.reduce((m, p) => Math.max(m, p.urgePct), 0);
      const yMax = Math.max(55, Math.min(100, Math.ceil((Math.max(effPct, maxBarVal) + 15) / 10) * 10));
      const plotH = 102;
      const linePx = Math.max(12, Math.min(plotH, Math.round((effPct / yMax) * plotH)));
      $("urgeChartThreshLine").style.bottom = `${22 + linePx}px`;
      $("urgeChartLineLabel").textContent = `阈值 ${effPct}% (顶 ${yMax}%)`;
      $("urgeBarsRow").innerHTML = recent.length
        ? recent.map((p) => {
            const isHit = p.urgePct >= effPct;
            const barH = Math.max(6, Math.min(plotH, Math.round((p.urgePct / yMax) * plotH)));
            const tip = `${p.fullTime} [${p.source}] 冲动 ${p.urgePct}% / 阈值 ${p.threshPct}%\n${p.summary}`;
            return `
              <div class="urge-bar-col ${isHit ? "hit" : ""}" title="${escapeHtml(tip)}">
                <span class="urge-bar-val">${p.urgePct}</span>
                <div class="urge-bar-stick" style="height:${barH}px"></div>
                <span class="urge-bar-time">${escapeHtml(p.time)}</span>
              </div>`;
          }).join("")
        : `<div class="inspector-empty" style="width:100%">暂无带冲动评分的巡检记录</div>`;
    }
  }

  // Overview Segmented Action Hub Tabs
  document.querySelectorAll("#overviewHubTabs .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sub = btn.dataset.sub;
      document.querySelectorAll("#overviewHubTabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.sub === sub));
      document.querySelectorAll(".hub-pane").forEach((p) => p.classList.toggle("active", p.id === `sub-${sub}`));
    });
  });

  function applyMoodAura(state, phase) {
    const frame = $("avatarFrame");
    frame.classList.remove("mood-happy", "mood-sleepy", "mood-annoyed", "mood-curious");
    if (phase === "thinking" || phase === "batching") {
      frame.classList.add("mood-curious");
    } else if ((state.energy || 75) < 35) {
      frame.classList.add("mood-sleepy");
    } else if ((state.valence || 0) < -0.2) {
      frame.classList.add("mood-annoyed");
    } else if ((state.valence || 0) > 0.35) {
      frame.classList.add("mood-happy");
    }
  }

  function renderOverview(data) {
    currentOverview = data;
    const { bot, qqStatus, lifeState, moodMeme, selfPrefs, prefHistory, soulSummary } = data;

    const badge = $("bridgeBadge");
    badge.textContent = bot.bridgeAlive ? "在线" : `离线 ${bot.heartbeatAgeSec}s`;
    badge.className = `badge ${bot.bridgeAlive ? "online" : "offline"}`;

    const phase = qqStatus.phase || "idle";
    $("phaseBadge").textContent = phase;
    const ring = $("phaseRing");
    ring.className = `phase-ring ${!bot.bridgeAlive ? "offline" : (phase === "thinking" || phase === "batching" ? "thinking" : "")}`;

    $("moodBadge").textContent = lifeState.moodLabel || "平静";
    const aff = Number(lifeState.affectionToMaster ?? lifeState.affection_to_master ?? 98.0);
    $("affectionBadge").textContent = `💗 ${aff.toFixed(1)}%`;
    const lw = lifeState.latest_weather || {};
    $("weatherBadge").textContent = lw.temp_c != null ? `🌤️ 天气 ${lw.weather || ""} ${lw.temp_c}°C` : "🌤️ 天气 --";
    if (bot.hybridAcp) {
      const grpTag = bot.groupMasterOnly ? " · 群仅主人" : "";
      $("botSubRow").textContent = `QQ ${bot.uin}${grpTag}\n私聊ACP: ${bot.acpModel || bot.model}\n后台API: ${bot.gateModel}`;
    } else {
      $("botSubRow").textContent = `QQ ${bot.uin}\n主模型: ${bot.model}\n门卫: ${bot.gateModel}`;
    }
    const fullTimeline = lifeState.timelineHeader || "";
    const shortTimeline = fullTimeline.replace(/^\[|\]$/g, "").split("｜").slice(0, 2).join(" · ") || "--";
    $("timelineChip").textContent = shortTimeline;
    $("timelineChip").title = fullTimeline;
    $("cabinSignChip").textContent = `🪵 门牌：${lifeState.cabin_sign || "蹲在主人的桌面上等消息，偶尔去 B 站与 GitHub 捡好东西"}`;
    applyMoodAura(lifeState, phase);

    if (moodMeme && $("moodAvatar").dataset.file !== moodMeme.filename) {
      $("moodAvatar").src = moodMeme.url;
      $("moodAvatar").dataset.file = moodMeme.filename;
    }

    liveTickIntervalSec = Number(lifeState.tickIntervalSec || 120);
    liveNextTickSec = Number(lifeState.nextTickSec ?? 0);
    updateCountdownUi();

    const activeThoughts = (lifeState.thoughts || []).filter((t) => t.status === "nascent" || t.status === "waiting");
    const openTodos = (lifeState.todo_list || []).filter((td) => td.status === "open");
    const activePonders = (lifeState.ponder_queue || []).filter((p) => p.status === "pending" || p.status === "pondering");
    const mindNotes = (lifeState.mind_notes || []).slice().reverse();

    // Update Sidebar Nav Badges
    $("navOverviewBadge").textContent = String(activeThoughts.length + openTodos.length);
    if (data.biliWatchedCount != null) {
      $("navBiliBadge").textContent = String(data.biliWatchedCount);
    }
    if (data.githubCount != null && $("navGithubBadge")) {
      $("navGithubBadge").textContent = String(data.githubCount);
    }
    if (soulSummary && soulSummary.ok) {
      $("navSoulBadge").textContent = String(soulSummary.activeNodes || 0);
    }

    const bubbleText = qqStatus.preview && phase !== "idle"
      ? qqStatus.preview
      : (mindNotes[0] ? `内心嘀咕：${mindNotes[0].inner_note}` : (qqStatus.preview || (activeThoughts[0] ? `挂起念头：${activeThoughts[0].text}` : "安静待机中...")));
    $("heroBubbleText").textContent = bubbleText;

    const e = Math.round(lifeState.energy || 0);
    const sb = Math.round(lifeState.social_battery || 0);
    const val = Number(lifeState.valence || 0);
    const valPct = Math.round(((val + 0.8) / 1.7) * 100);
    const bored = Math.round(lifeState.boredom || 0);

    $("vEnergyText").textContent = `${e}`;
    $("vEnergyBar").style.width = `${e}%`;
    $("vSocialText").textContent = `${sb}`;
    $("vSocialBar").style.width = `${sb}%`;
    $("vValenceText").textContent = val.toFixed(2);
    $("vValenceBar").style.width = `${Math.max(5, Math.min(100, valPct))}%`;
    $("vBoredomText").textContent = `${bored}`;
    $("vBoredomBar").style.width = `${bored}%`;

    const mindNotesAsc = (lifeState.mind_notes || []).slice();
    const ticksAsc = (lifeState.tick_history || []).slice();
    renderUrgeTelemetry(lifeState, mindNotesAsc, ticksAsc);

    const effThreshPct = Math.round(Number(lifeState.shareThreshold ?? 0.6) * 100);

    // Inner Mind Theater (diff checked)
    const mnHash = JSON.stringify({ mindNotes, effThreshPct });
    if (mnHash !== cacheHashes.mindNotes) {
      cacheHashes.mindNotes = mnHash;
      const srcBadgeMap = {
        group_lurk: "👀 群聊吃瓜",
        soul_replay: "🐚 记忆闪回",
        bili_delta: "📺 B站动态",
        bili_watch: "🎬 B站看片学习",
        github_delta: "🐙 GitHub雷达",
        github_read: "🐙 只读GitHub",
        weather: "🌤️ 本地天气",
        ponder: "🧩 琢磨进展",
        curiosity_search: "🔍 好奇探索",
        bedtime_diary: "📔 睡前日记",
        meal_boost: "🍚 干饭补能",
        pet_tactile: "🤚 桌面体感",
        morning_wakeup: "☀️ 早安苏醒",
        weekly_reflection: "🪞 每周自省",
        doodle: "🎨 随手涂鸦",
        sandbox_toy: "🧰 灵感作品",
        friend_card: "💌 伙伴档案",
        thought_due: "💭 念头到期",
      };
      $("mindNotesList").innerHTML = mindNotes.length
        ? mindNotes.map((mn) => {
            let urgeVal = mn.share_urge != null ? Number(mn.share_urge) : null;
            if (urgeVal == null && mn.ts) {
              const nearTk = ticksAsc.find((t) => Math.abs(Number(t.ts || 0) - Number(mn.ts || 0)) <= 5 && extractTickUrge(t) != null);
              if (nearTk) urgeVal = extractTickUrge(nearTk);
            }
            const tPct = Math.round(Number(mn.share_threshold ?? (effThreshPct / 100)) * 100);
            const uPct = urgeVal != null ? Math.round(urgeVal * 100) : null;
            const isHit = uPct != null && uPct >= tPct;
            const urgePillHtml = uPct != null
              ? `<span class="urge-pill ${isHit ? "hit" : ""}">${isHit ? "🔥" : "⚡"} 冲动 ${uPct}% / 阈值 ${tPct}%</span>`
              : "";
            const urgeBarHtml = uPct != null
              ? `<div class="urge-mini-bar" title="冲动 ${uPct}% vs 阈值 ${tPct}%"><div class="urge-mini-fill ${isHit ? "hit" : ""}" style="width:${Math.max(2, Math.min(100, uPct))}%"></div><div class="urge-mini-notch" style="left:${Math.max(2, Math.min(98, tPct))}%"></div></div>`
              : "";
            return `
              <div class="item-card ${mn.source_type === "bili_watch" ? "watch-card" : "theater-card"}">
                <div class="item-top">
                  <span><b>${escapeHtml(srcBadgeMap[mn.source_type] || mn.source_type)}</b> · ${escapeHtml(mn.time)}</span>
                  <span class="pill-group">
                    ${urgePillHtml}
                    <span class="pill">${escapeHtml(mn.mood_shift || "neutral")}${mn.woke_main ? " · 🔔唤醒" : ""}</span>
                  </span>
                </div>
                <div class="sub-row">${escapeHtml(mn.source_detail)}</div>
                <div class="item-body">💭 ${escapeHtml(mn.inner_note)}</div>
                ${urgeBarHtml}
                ${mn.thought_added ? `<div class="sub-row">➕ 记念头：${escapeHtml(mn.thought_added)}</div>` : ""}
                ${mn.interest_added ? `<div class="sub-row">🏷️ 新兴趣：${escapeHtml(mn.interest_added)}</div>` : ""}
              </div>`;
          }).join("")
        : `<div class="inspector-empty">暂无内心小剧场记录（群友闲聊、回忆闪回、刷B站或点右上角按钮体验）。</div>`;
    }

    // 2-min Cortex ticks (diff checked)
    const ticks = ticksAsc.slice().reverse();
    const tkHash = JSON.stringify({ ticks, effThreshPct });
    if (tkHash !== cacheHashes.ticks) {
      cacheHashes.ticks = tkHash;
      const tickStageMap = {
        rule_skip: ["0-Token 规则跳过", "#eef2f7", "#475569"],
        mind_note: ["内心小剧场思考", "#f3e8ff", "#6d28d9"],
        bili_watch: ["看B站视频学习", "#ffe4ec", "#be185d"],
        github_read: ["GitHub 只读学习", "#e0f2fe", "#0369a1"],
        activity: ["深海自主独处活动", "#ccfbf1", "#0f766e"],
        activity_err: ["自主活动异常", "#fee2e2", "#b91c1c"],
        gate_skip: ["门卫判断跳过", "#fef3c7", "#b45309"],
        gate_wake: ["门卫敲门唤醒", "#e0f2fe", "#0369a1"],
        wake_silent: ["主模型决定继续休息", "#ede9fe", "#5b21b6"],
        wake_spoke: ["自主主动发消息", "#dcfce7", "#047857"],
        collision: ["防撞车让路", "#ffe4e6", "#be123c"],
        busy: ["聊天中顺延", "#f1f5f9", "#475569"],
      };
      $("cortexTicksList").innerHTML = ticks.length
        ? ticks.map((tk) => {
            const meta = tickStageMap[tk.stage] || [tk.stage, "#e0f2fe", "#0369a1"];
            const uVal = extractTickUrge(tk);
            const tPct = Math.round(Number(tk.share_threshold ?? (effThreshPct / 100)) * 100);
            const uPct = uVal != null ? Math.round(uVal * 100) : null;
            const isHit = uPct != null && uPct >= tPct;
            const uPill = uPct != null
              ? `<span class="urge-pill ${isHit ? "hit" : ""}">${isHit ? "🔥" : "⚡"} 冲动 ${uPct}%/${tPct}%</span>`
              : "";
            return `
              <div class="item-card">
                <div class="item-top">
                  <span><b>${escapeHtml(tk.time)}</b> · 精力${tk.energy} 无聊${tk.boredom}</span>
                  <span class="pill-group">
                    ${uPill}
                    <span class="pill" style="background:${meta[1]};color:${meta[2]};border-color:transparent">${escapeHtml(meta[0])}</span>
                  </span>
                </div>
                <div class="item-body">${escapeHtml(stripUrgePrefix(tk.reason))}</div>
              </div>`;
          }).join("")
        : `<div class="inspector-empty">等待首次 2 分钟小脑巡检写入。</div>`;
    }

    $("perfunctoryBadge").textContent = `敷衍: ${lifeState.consecutive_perfunctory || 0} 轮`;
    $("backoffBadge").textContent = `退避 x${Number(lifeState.proactive_backoff_mult || 1).toFixed(2)}`;

    const basePct = Math.round(Number(lifeState.baseShareThreshold || 0.6) * 100);
    const effPct = Math.round(Number(lifeState.shareThreshold ?? 0.6) * 100);
    const shReasons = (lifeState.shareThresholdReasons || []).join(" · ");
    const shLabel = effPct < basePct ? `${effPct}% (基础${basePct}%${shReasons ? "：" + shReasons : ""})` : `${effPct}% (基础${basePct}%)`;

    $("overviewStatGrid").innerHTML = [
      ["距离主人上轮发言", fmtDur(lifeState.sinceMasterSec)],
      ["动态分享触发阈值", shLabel],
      ["作息与睡眠状态", lifeState.isAsleep ? `🌙 ${lifeState.sleepDesc || "休眠回血中"}` : "☀️ 清醒活跃"],
      ["兴奋/清醒度 Arousal", Number(lifeState.arousal || 0).toFixed(2)],
      ["最近活跃来源", qqStatus.source || "--"],
      ["最近互动对象", qqStatus.sender || "--"],
    ].map(([k, v]) => `<div class="stat-cell"><div class="lbl">${k}</div><div class="val">${escapeHtml(v)}</div></div>`).join("");

    // Sleep toggle button state
    const btnSleep = $("btnToggleSleep");
    if (btnSleep) {
      const manualSleeping = lifeState.sleepState === "sleeping";
      btnSleep.textContent = manualSleeping ? "☀️ 叫醒小汐" : "🌙 真睡眠";
      btnSleep.classList.toggle("btn-sleep-active", manualSleeping);
    }

    // Today's Telemetry Health Strip & 24h Vitals Curve
    const tel = lifeState.telemetry || {};
    const mCalls = Number(tel.main_calls || 0);
    const mErr = Number(tel.main_errors || 0);
    const mAvg = mCalls > 0 ? `${(Number(tel.main_avg_ms || 0) / 1000).toFixed(1)}s` : "--";
    const mOkPct = mCalls > 0 ? `${Math.round(((mCalls - mErr) / mCalls) * 100)}%` : "100%";
    const gCalls = Number(tel.gate_calls || 0);
    const gErr = Number(tel.gate_errors || 0);
    const gAvg = gCalls > 0 ? `${(Number(tel.gate_avg_ms || 0) / 1000).toFixed(1)}s` : "--";
    const gBackend = String(tel.gate_backend || "agy_cli");
    const pSent = Number(tel.proactive_sent || 0);
    const pSilent = Number(tel.proactive_silent || 0);
    const tu = data.todayUsage || {};
    const tuTok = Number(tu.totalTokens || 0);
    const tuCache = Number(tu.cacheHitRate || 0);
    const tuApiMs = Number(tu.apiAvgMs || 0);
    const tuAcpMs = Number(tu.acpAvgMs || 0);
    const tuSb = Number(tu.sandboxBlocked || 0);
    const ab = data.apiBudget || null;
    const fmtTokShort = (n) => n >= 1000000 ? `${(n / 1000000).toFixed(2)}M` : (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
    const healthStrip = $("healthTelemetryStrip");
    if (healthStrip) {
      const apiChip = ab
        ? `<span class="health-chip" style="cursor:pointer${ab.blocked ? ";border-color:#ef4444;color:#b91c1c" : ""}" onclick="window._xiaoxiSwitchTab && window._xiaoxiSwitchTab('mind')" title="本地 API 日/月费用硬熔断">💳 今日 <b>$${Number(ab.todayUsd || 0).toFixed(3)}</b>/$${Number(ab.dailyLimitUsd || 2).toFixed(0)} · 本月 <b>$${Number(ab.monthUsd || 0).toFixed(2)}</b>/$${Number(ab.monthlyLimitUsd || 35).toFixed(0)}${ab.blocked ? " 🛑熔断" : ""}</span>`
        : "";
      const latSub = tuApiMs > 0 ? ` (API <b>${(tuApiMs / 1000).toFixed(1)}s</b>)` : (tuAcpMs > 0 ? ` (ACP <b>${(tuAcpMs / 1000).toFixed(1)}s</b>)` : "");
      healthStrip.innerHTML = `
        <span class="health-chip">🐋 主脑今日 <b>${mCalls}</b>次 · 均 <b>${mAvg}</b>${latSub} · 稳 <b>${mOkPct}</b></span>
        ${apiChip}
        <span class="health-chip" style="cursor:pointer" onclick="window._xiaoxiSwitchTab && window._xiaoxiSwitchTab('mind')" title="点击查看完整 Token 与耗时统计">🪙 今日 Token <b>${fmtTokShort(tuTok)}</b>${tuCache > 0 ? ` · 缓存 <b>${tuCache}%</b>` : ""}${tuSb > 0 ? ` · 🛡️拦截<b>${tuSb}</b>` : ""}</span>
        <span class="health-chip">🧠 小脑[${escapeHtml(gBackend)}] <b>${gCalls}</b>次 · 均 <b>${gAvg}</b>${gErr > 0 ? ` · 错${gErr}` : ""}</span>
        <span class="health-chip">💌 主动发声 <b>${pSent}</b> / 静默 <b>${pSilent}</b></span>
      `;
    }
    const sparkBox = $("vitalsSparkBox");
    if (sparkBox) {
      const vs = Array.isArray(tel.vitals_series) ? tel.vitals_series.slice(-24) : [];
      if (vs.length >= 2) {
        const w = 320, h = 68, pad = 6;
        const dx = (w - pad * 2) / Math.max(1, vs.length - 1);
        const pt = (arrKey) => vs.map((p, i) => `${(pad + i * dx).toFixed(1)},${(h - pad - (Math.max(0, Math.min(100, Number(p[arrKey] || 0))) / 100) * (h - pad * 2)).toFixed(1)}`).join(" ");
        const sleepRects = vs.map((p, i) => p.asleep
          ? `<rect x="${(pad + i * dx - dx * 0.5).toFixed(1)}" y="${pad}" width="${Math.max(4, dx).toFixed(1)}" height="${h - pad * 2}" fill="rgba(99,102,241,0.10)" />`
          : "").join("");
        sparkBox.innerHTML = `
          <div class="spark-head">
            <span>📈 近期生理走势 (${escapeHtml(vs[0].time)} ~ ${escapeHtml(vs[vs.length - 1].time)})</span>
            <span class="spark-legend"><i style="background:#0ea5e9"></i>精力 <i style="background:#f59e0b"></i>无聊 <i style="background:rgba(99,102,241,0.35)"></i>睡眠</span>
          </div>
          <svg viewBox="0 0 ${w} ${h}" class="vitals-spark-svg" preserveAspectRatio="none">
            ${sleepRects}
            <line x1="${pad}" y1="${h / 2}" x2="${w - pad}" y2="${h / 2}" stroke="#e2e8f0" stroke-dasharray="3 3" stroke-width="1" />
            <polyline fill="none" stroke="#f59e0b" stroke-width="1.6" stroke-opacity="0.75" points="${pt("boredom")}" />
            <polyline fill="none" stroke="#0ea5e9" stroke-width="2.2" points="${pt("energy")}" />
          </svg>
        `;
      } else {
        sparkBox.innerHTML = `<div class="spark-empty">📈 24h 精力/无聊曲线每 30 分钟自动采样积累（当前 ${vs.length} 点）</div>`;
      }
    }

    if (!document.activeElement || document.activeElement.tagName !== "INPUT") {
      $("adjEnergy").value = e;
      $("adjSocial").value = sb;
      $("adjBoredom").value = bored;
      $("adjValence").value = val.toFixed(2);
    }

    // Segmented Hub: Thoughts
    $("thoughtCountBadge").textContent = String(activeThoughts.length);
    const allTh = (lifeState.thoughts || []).slice().reverse();
    const thHash = JSON.stringify(allTh);
    if (thHash !== cacheHashes.thoughts) {
      cacheHashes.thoughts = thHash;
      $("thoughtsList").innerHTML = allTh.length
        ? allTh.map((t) => `
          <div class="item-card">
            <div class="item-top">
              <span><b>[${escapeHtml(t.status)}]</b> ${escapeHtml(t.source)} · 到期 ${fmtTs(t.due_at)}${Number(t.snooze_count || 0) > 0 ? ` · 顺延${t.snooze_count}次` : ""}</span>
              ${t.status === "waiting" || t.status === "nascent" ? `
                <span class="btn-group">
                  <button class="btn-chip tiny" onclick="window._markThought('${escapeHtml(escapeJsStr(t.id))}','acted')">完成</button>
                  <button class="btn-ghost tiny" onclick="window._markThought('${escapeHtml(escapeJsStr(t.id))}','dropped')">放弃</button>
                </span>` : ""}
            </div>
            <div class="item-body">${escapeHtml(t.text)}</div>
            ${t.decision_note ? `<div class="sub-row">📝 ${escapeHtml(t.decision_note)}</div>` : ""}
          </div>`).join("")
        : `<div class="inspector-empty">暂无挂起的未完念头，随时可以在上方记一条。</div>`;
    }

    // Segmented Hub: Permanent Todos
    const todos = (lifeState.todo_list || []).slice().reverse();
    $("todoCountBadge").textContent = String(openTodos.length);
    const tdHash = JSON.stringify(todos);
    if (tdHash !== cacheHashes.todos) {
      cacheHashes.todos = tdHash;
      $("todoList").innerHTML = todos.length
        ? todos.map((td) => {
            const isDone = td.status === "done";
            return `
              <div class="item-card" style="${isDone ? "opacity:0.58" : ""}">
                <div class="item-top">
                  <label class="toggle-lbl" style="gap:7px;color:var(--text-main);font-weight:${isDone ? 400 : 600};text-decoration:${isDone ? "line-through" : "none"}">
                    <input type="checkbox" ${isDone ? "checked" : ""} onchange="window._toggleTodo('${escapeHtml(escapeJsStr(td.id))}', this.checked)" />
                    <span>${escapeHtml(td.text)}</span>
                  </label>
                  <span class="btn-group">
                    <span class="pill">${escapeHtml(td.time || "")}</span>
                    <button class="btn-ghost tiny" onclick="window._removeTodo('${escapeHtml(escapeJsStr(td.id))}')" title="移除">✕</button>
                  </span>
                </div>
                ${td.note ? `<div class="sub-row">${escapeHtml(td.note)}</div>` : ""}
              </div>`;
          }).join("")
        : `<div class="inspector-empty">暂无永久代办；到点念头由小汐转入或在此手动添加后永不过期。</div>`;
    }

    // Segmented Hub: Ponder Queue
    const ponders = (lifeState.ponder_queue || []).slice().reverse();
    $("ponderCountBadge").textContent = String(activePonders.length);
    const pHash = JSON.stringify(ponders);
    if (pHash !== cacheHashes.ponder) {
      cacheHashes.ponder = pHash;
      $("ponderQueueList").innerHTML = ponders.length
        ? ponders.map((p) => `
          <div class="item-card">
            <div class="item-top">
              <span><b>${escapeHtml(p.status === "done" ? "✅" : (p.status === "pondering" ? "🤔" : "🧩"))} ${escapeHtml(p.topic)}</b></span>
              ${p.status === "pending" || p.status === "pondering" ? `
                <span class="btn-group">
                  <button class="btn-chip tiny" onclick="window._markPonder('${escapeHtml(escapeJsStr(p.id))}','done')">已琢磨</button>
                  <button class="btn-ghost tiny" onclick="window._markPonder('${escapeHtml(escapeJsStr(p.id))}','dropped')">移除</button>
                </span>` : `<span class="pill">${escapeHtml(p.status)}</span>`}
            </div>
            ${p.progress_note ? `<div class="item-body">💡 ${escapeHtml(p.progress_note)}</div>` : (p.context ? `<div class="sub-row">${escapeHtml(p.context)}</div>` : "")}
          </div>`).join("")
        : `<div class="inspector-empty">聊完正事或发链接给小汐后，她还想自己研究的东西会列在这里。</div>`;
    }

    // Segmented Hub: Reflection Ledger + Per-Channel Affinity Learning
    const refl = (lifeState.reflection_ledger || []).slice().reverse();
    const chAff = lifeState.channelAffinity || lifeState.channel_affinity || {};
    $("reflCountBadge").textContent = String(refl.length);
    const chBar = $("channelAffinityBar");
    if (chBar) {
      const entries = Object.entries(chAff).filter(([, v]) => v && typeof v === "object");
      chBar.innerHTML = entries.length
        ? entries.map(([k, st]) => {
            const biasPct = Math.round(Number(st.bias || 0) * 100);
            const cls = biasPct < 0 ? "fav" : (biasPct > 0 ? "cool" : "");
            const sign = biasPct > 0 ? `+${biasPct}%` : `${biasPct}%`;
            return `<span class="ch-aff-chip ${cls}" title="已发 ${st.sent || 0} / 主人回复 ${st.answered || 0} / 平均响应 ${st.avg_resp_sec || 0}s">${escapeHtml(st.label || k)} <b>${st.answered || 0}/${st.sent || 0}</b> · 阈值 ${sign}</span>`;
          }).join("")
        : `<span class="muted" style="font-size:11.5px">尚未积累渠道互动数据，小汐主动分享后会自动学习你最爱接哪类话题。</span>`;
    }
    const rHash = JSON.stringify(refl);
    if (rHash !== cacheHashes.refl) {
      cacheHashes.refl = rHash;
      $("reflectionList").innerHTML = refl.length
        ? refl.map((r) => `
          <div class="item-card">
            <div class="item-top">
              <span>${escapeHtml(r.time || fmtTs(r.ts))} · ${escapeHtml(r.mode || "-")}</span>
              <span>${r.answered === true ? `✅ 已回(${r.response_sec || 0}s)` : (r.answered === false ? "❌ 超时未回" : "⏳ 等待中")}</span>
            </div>
            <div class="item-body">${escapeHtml(r.topic || r.note || "")}</div>
          </div>`).join("")
        : `<div class="inspector-empty">暂无主动出击记录。</div>`;
    }

    // Soul Summary Snapshot
    const sHash = JSON.stringify(soulSummary);
    if (soulSummary && soulSummary.ok && sHash !== cacheHashes.soulSummary) {
      cacheHashes.soulSummary = sHash;
      $("soulNodeBadge").textContent = `${soulSummary.activeNodes} 节点`;
      const kinds = soulSummary.byKind || {};
      $("soulSummaryBox").innerHTML = `
        <div class="stat-grid">
          <div class="stat-cell"><div class="lbl">活跃节点 / 置顶约束</div><div class="val">${soulSummary.activeNodes} / ${soulSummary.pinnedNodes}</div></div>
          <div class="stat-cell"><div class="lbl">关系连边 Edges</div><div class="val">${soulSummary.edges}</div></div>
          <div class="stat-cell"><div class="lbl">对话片段 / 会话数</div><div class="val">${soulSummary.spans} / ${soulSummary.sessions}</div></div>
          <div class="stat-cell"><div class="lbl">类别分布</div><div class="val" style="font-size:12px">约束${kinds.constraint||0} · 决定${kinds.decision||0} · 经历${kinds.progress||0}</div></div>
        </div>
        ${soulSummary.latestMemory ? `<div class="item-card" style="margin-top:8px"><div class="item-top"><span>最新记忆沉淀</span></div><div class="item-body">${escapeHtml(soulSummary.latestMemory.claim)}</div></div>` : ""}
      `;
    }

    renderPrefsForm(selfPrefs, prefHistory);
    renderMasterTaste(data.masterTaste || {});
    renderInterests(
      lifeState.interest_anchors || [],
      lifeState.coreInterests || lifeState.core_interests || [],
      lifeState.dynamicInterests || lifeState.dynamic_interests || [],
      lifeState.interestCandidates || lifeState.interest_candidates || []
    );
  }

  // ================= BILIBILI WATCH HISTORY =================
  async function loadBiliHistory(force = false) {
    const res = await apiGet("/api/bili_history?limit=150");
    if (!res || !res.ok) return;
    const hash = JSON.stringify(res);
    if (!force && hash === cacheHashes.bili) return;
    cacheHashes.bili = hash;

    allBiliItems = res.items || [];
    const st = res.stats || {};
    $("biliStatTotal").textContent = String(st.total ?? allBiliItems.length);
    $("biliStatMp4").textContent = String(st.withMp4 ?? 0);
    $("biliStatLearned").textContent = String(st.withLearned ?? 0);
    $("biliStatShared").textContent = String(st.sharedQq ?? 0);
    $("navBiliBadge").textContent = String(st.total ?? allBiliItems.length);

    renderBiliGrid();
  }

  function renderBiliGrid() {
    const q = ($("biliSearchInput").value || "").trim().toLowerCase();
    const list = allBiliItems.filter((it) => {
      if (biliFilter === "mp4" && !it.watched_mp4) return false;
      if (biliFilter === "auto" && !String(it.source || "").includes("自主")) return false;
      if (biliFilter === "manual" && !String(it.source || "").includes("点播")) return false;
      if (biliFilter === "shared" && !(it.shared_qq || it.shared_to_qq)) return false;
      if (!q) return true;
      const hay = `${it.title} ${it.owner} ${it.bvid} ${it.tname} ${it.watch_note} ${it.learned} ${it.source}`.toLowerCase();
      return hay.includes(q);
    });

    if (!list.length) {
      $("biliHistoryGrid").innerHTML = `<div class="inspector-empty" style="grid-column:1/-1">没有符合条件的 B 站观看记录，可以在上方贴 BV 号或点「🎲 随机挑片」让小汐看一部！</div>`;
      return;
    }

    $("biliHistoryGrid").innerHTML = list.map((it) => {
      const url = safeHttpUrl(it.url || `https://www.bilibili.com/video/${encodeURIComponent(it.bvid || "")}`);
      const picUrl = it.pic ? safeHttpUrl(it.pic) : "";
      const hasPic = Boolean(picUrl && picUrl !== "#");
      const viewsStr = fmtViews(it.views);
      const durStr = fmtVideoDur(it.duration_sec);
      const sourceLabel = it.source || "自主看片";
      return `
        <article class="bili-card">
          <a class="bili-thumb-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="在 B 站打开：${escapeHtml(it.title)}">
            ${hasPic
              ? `<img class="bili-thumb-img" src="${escapeHtml(picUrl)}" alt="${escapeHtml(it.title)}" referrerpolicy="no-referrer" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='flex';" />
                 <div class="bili-thumb-fallback" style="display:none"><span style="font-size:28px">📺</span><span>${escapeHtml(it.bvid)}</span></div>`
              : `<div class="bili-thumb-fallback"><span style="font-size:28px">📺</span><span>${escapeHtml(it.bvid)}</span></div>`}
            <div class="bili-thumb-overlay-top">
              <span class="bili-badge ${it.watched_mp4 ? "mp4" : "meta"}">${it.watched_mp4 ? "🎞️ 360p实看" : "📄 字幕/速览"}</span>
              <div style="display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end">
                <span class="bili-badge source">${escapeHtml(sourceLabel)}</span>
                ${it.shared_to_qq ? `<span class="bili-badge shared">💌 已分享QQ</span>` : ""}
              </div>
            </div>
            <div class="bili-thumb-overlay-bottom">
              <span>${it.tname ? `# ${escapeHtml(it.tname)}` : "Bilibili"}</span>
              <span class="bili-dur-tag">${durStr}</span>
            </div>
          </a>

          <div class="bili-card-body">
            <a class="bili-title" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.title || it.bvid)}</a>
            <div class="bili-meta-row">
              <span class="bili-up">UP · ${escapeHtml(it.owner || "未知UP")}</span>
              ${viewsStr ? `<span>▶ ${viewsStr}</span>` : ""}
              <span>🕒 ${escapeHtml(it.time || "")}</span>
              <a class="bili-bvid" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.bvid)}</a>
            </div>
            ${(it.source === "B站放养" && it.learned && String(it.learned).startsWith("评论：")) ? `
              <div class="bili-learned-box" style="border-left:3px solid #f472b6;background:rgba(244,114,182,0.10)">
                <span class="bili-box-lbl">💬 B 站实际发出的评论</span>
                ${escapeHtml(String(it.learned).replace(/^评论：/, ""))}
              </div>
              ${it.watch_note ? `
                <div class="bili-note-box" style="opacity:0.78">
                  <span class="bili-box-lbl">🔒 未发出的内心观后感</span>
                  ${escapeHtml(it.watch_note)}
                </div>` : ""}
            ` : `
              ${it.watch_note ? `
                <div class="bili-note-box">
                  <span class="bili-box-lbl">💭 小汐观后感</span>
                  ${escapeHtml(it.watch_note)}
                </div>` : ""}
              ${it.learned ? `
                <div class="bili-learned-box">
                  <span class="bili-box-lbl">🧠 存入 dsh-soul 长期记忆</span>
                  ${escapeHtml(it.learned)}
                </div>` : ""}
            `}
          </div>
        </article>`;
    }).join("");
  }

  $("biliSearchInput").addEventListener("input", renderBiliGrid);
  document.querySelectorAll("#biliFilterPills .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#biliFilterPills .filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      biliFilter = pill.dataset.bfilter;
      renderBiliGrid();
    });
  });

  async function watchBiliFromHistory(bvid) {
    const btn = bvid ? $("btnBiliHistoryWatch") : $("btnBiliHistoryPick");
    const res = await triggerStimulusBtn("bili_watch", btn, bvid ? "正在看片..." : "挑片看学...", bvid ? { bvid } : {});
    if (res && res.ok) {
      if (bvid) $("biliHistoryWatchInput").value = "";
      cacheHashes.bili = "";
      await loadBiliHistory(true);
    }
  }
  $("btnBiliHistoryWatch").addEventListener("click", () => {
    const bv = $("biliHistoryWatchInput").value.trim();
    if (!bv) { showToast("请先输入 B 站 BV 号或视频链接"); return; }
    watchBiliFromHistory(bv);
  });
  $("biliHistoryWatchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("btnBiliHistoryWatch").click();
  });
  $("btnBiliHistoryPick").addEventListener("click", () => watchBiliFromHistory(""));

  // ================= GITHUB COLLECTION GALLERY =================
  const GH_LANG_COLORS = {
    Python: "#3572A5",
    JavaScript: "#f1e05a",
    TypeScript: "#3178c6",
    Go: "#00ADD8",
    Rust: "#dea584",
    Java: "#b07219",
    Kotlin: "#A97BFF",
    "C++": "#f34b7d",
    C: "#555555",
    "C#": "#178600",
    Vue: "#41b883",
    HTML: "#e34c26",
    CSS: "#563d7c",
    Shell: "#89e051",
    Swift: "#F05138",
    Dart: "#00B4AB",
    Jupyter: "#DA5B0B",
  };

  function fmtStars(n) {
    const v = Number(n || 0);
    if (v >= 10000) return `${(v / 1000).toFixed(1)}k`;
    if (v >= 1000) return `${(v / 1000).toFixed(2)}k`;
    return String(v);
  }

  async function loadGithubCollection(force = false) {
    const res = await apiGet("/api/github_collection");
    if (!res || !res.ok) return;
    const hash = JSON.stringify(res);
    if (!force && hash === cacheHashes.github) return;
    cacheHashes.github = hash;

    allGhItems = res.items || [];
    const st = res.stats || {};
    if ($("ghStatTotal")) $("ghStatTotal").textContent = String(st.total ?? allGhItems.length);
    if ($("ghStatStarred")) $("ghStatStarred").textContent = String(st.starred ?? 0);
    if ($("ghStatEco")) $("ghStatEco").textContent = String(st.ecoCount ?? 0);
    if ($("ghStatHighStar")) $("ghStatHighStar").textContent = String(st.highStar ?? 0);
    if ($("navGithubBadge")) $("navGithubBadge").textContent = String(st.total ?? allGhItems.length);

    renderGithubGrid();
  }

  function renderGithubGrid() {
    const grid = $("ghCollectionGrid");
    if (!grid) return;
    const q = ($("ghSearchInput") ? $("ghSearchInput").value : "").trim().toLowerCase();
    let list = allGhItems.filter((it) => {
      if (ghFilter === "starred" && !it.starred) return false;
      if (ghFilter === "highstar" && Number(it.stars || 0) < 50) return false;
      if (ghFilter === "大肥鱼生态" && it.bucket !== "大肥鱼生态") return false;
      if (ghFilter === "小汐相关" && it.bucket !== "小汐相关" && it.bucket !== "自身实用工具") return false;
      if (ghFilter === "AI前沿" && it.bucket !== "AI前沿") return false;
      if (!q) return true;
      const hay = `${it.full_name} ${it.bucket} ${it.language} ${(it.topics || []).join(" ")} ${it.summary} ${it.takeaway} ${it.learned || ""}`.toLowerCase();
      return hay.includes(q);
    });

    if (ghSort === "stars") {
      list = list.slice().sort((a, b) => Number(b.stars || 0) - Number(a.stars || 0));
    } else if (ghSort === "urge") {
      list = list.slice().sort((a, b) => Number(b.share_urge || 0) - Number(a.share_urge || 0));
    } else if (ghSort === "starred") {
      list = list.slice().sort((a, b) => (Number(Boolean(b.starred)) - Number(Boolean(a.starred))) || (Number(b.ts || 0) - Number(a.ts || 0)));
    }

    if (!list.length) {
      grid.innerHTML = `<div class="inspector-empty" style="grid-column:1/-1">没有符合条件的 GitHub 项目，可以在上方贴仓库链接或点「🎲 雷达随机逛」让小汐帮你淘一个！</div>`;
      return;
    }

    grid.innerHTML = list.map((it) => {
      const fn = it.full_name || "";
      const safeFnAttr = escapeHtml(escapeJsStr(fn));
      const url = safeHttpUrl(it.url || `https://github.com/${fn}`);
      const safeUrlAttr = escapeHtml(escapeJsStr(url));
      const avatarUrl = it.owner_avatar ? safeHttpUrl(it.owner_avatar) : "";
      const owner = it.owner || (fn.includes("/") ? fn.split("/")[0] : "");
      const repo = it.repo || (fn.includes("/") ? fn.split("/").slice(1).join("/") : fn);
      const bucket = it.bucket || "AI前沿";
      const bucketCls = bucket === "大肥鱼生态" ? "eco" : (bucket === "AI前沿" ? "ai" : "self");
      const urgePct = Math.round(Number(it.share_urge || 0) * 100);
      const lang = it.language && it.language !== "Other" ? it.language : "";
      const langColor = GH_LANG_COLORS[lang] || "#64748b";
      const topics = Array.isArray(it.topics) ? it.topics.slice(0, 5) : [];

      return `
        <article class="gh-card ${it.starred ? "starred" : ""}">
          <div class="gh-card-head">
            <a class="gh-avatar-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="在 GitHub 打开 ${escapeHtml(fn)}">
              ${avatarUrl && avatarUrl !== "#"
                ? `<img src="${escapeHtml(avatarUrl)}" alt="${escapeHtml(owner)}" loading="lazy" onerror="this.style.display='none';this.parentElement.textContent='🐙';" />`
                : "🐙"}
            </a>
            <div class="gh-title-col">
              <a class="gh-repo-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="点击访问 ${escapeHtml(url)}">
                ${owner ? `<span class="gh-owner-name">${escapeHtml(owner)} /</span>` : ""}
                <span class="gh-repo-name">${escapeHtml(repo)}</span>
                <span class="gh-ext-arrow">↗</span>
              </a>
              <div class="gh-badges-row">
                <span class="gh-star-pill" title="GitHub Stars">★ ${fmtStars(it.stars)}</span>
                <span class="gh-bucket-pill ${bucketCls}">${escapeHtml(bucket)}</span>
                ${lang ? `<span class="gh-lang-pill"><i class="gh-lang-dot" style="background:${langColor}"></i>${escapeHtml(lang)}</span>` : ""}
                <span class="gh-urge-pill ${urgePct >= 58 ? "hot" : ""}">推荐 ${urgePct}%</span>
                ${it.shared_qq ? `<span class="gh-bucket-pill self">💌 已发QQ</span>` : ""}
              </div>
            </div>
          </div>

          ${it.summary ? `<div class="gh-summary">${escapeHtml(it.summary)}</div>` : ""}

          ${it.takeaway ? `
            <div class="gh-takeaway-box">
              <span class="bili-box-lbl">💡 小汐读后启发</span>
              ${escapeHtml(it.takeaway)}
            </div>` : ""}

          ${topics.length ? `
            <div class="gh-topics-row">
              ${topics.map((tp) => `<span class="gh-topic-chip">#${escapeHtml(tp)}</span>`).join("")}
            </div>` : ""}

          <div class="gh-card-footer">
            <div class="gh-footer-meta">
              <span>🕒 ${escapeHtml(it.time || "")}</span>
              ${it.pushed_at ? `<span>更新 ${escapeHtml(it.pushed_at)}</span>` : ""}
            </div>
            <div class="gh-actions">
              <a class="gh-visit-btn" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">🌐 访问 ↗</a>
              <button class="btn-ghost tiny gh-star-btn ${it.starred ? "is-starred" : ""}" onclick="window._toggleGhStar('${safeFnAttr}')" title="星标收藏">${it.starred ? "★ 已藏" : "☆ 收藏"}</button>
              <button class="btn-ghost tiny" onclick="window._copyGhUrl('${safeUrlAttr}')" title="复制 GitHub 链接">📋</button>
              <button class="btn-ghost tiny" onclick="window._ghToTodo('${safeFnAttr}')" title="加入小汐永久代办">📌 代办</button>
              <button class="btn-ghost tiny" onclick="window._deleteGhItem('${safeFnAttr}')" title="移出收集库">✕</button>
            </div>
          </div>
        </article>`;
    }).join("");
  }

  window._toggleGhStar = async (fullName) => {
    const res = await apiPost("/api/github_collection/star", { fullName });
    if (res && res.ok) {
      cacheHashes.github = "";
      await loadGithubCollection(true);
      showToast(res.item && res.item.starred ? `⭐ 已星标收藏 ${fullName}` : `已取消收藏 ${fullName}`);
    }
  };

  window._copyGhUrl = async (url) => {
    try {
      await navigator.clipboard.writeText(url);
      showToast(`已复制链接：${url}`);
    } catch (e) {
      showToast(url);
    }
  };

  window._ghToTodo = async (fullName) => {
    const res = await apiPost("/api/github_collection/to_todo", { fullName });
    if (res && res.ok) {
      cacheHashes.todos = "";
      refreshAll();
      showToast(res.merged ? `已在代办清单中（已自动合并）：${fullName}` : `📌 已加入永久代办：${fullName}`);
    } else {
      showToast((res && res.error) || "加入代办失败");
    }
  };

  window._deleteGhItem = async (fullName) => {
    if (!confirm(`确定将 ${fullName} 移出小汐的 GitHub 收集库吗？`)) return;
    const res = await apiPost("/api/github_collection/delete", { fullName });
    if (res && res.ok) {
      cacheHashes.github = "";
      cacheHashes.sanctuary = "";
      await loadGithubCollection(true);
      showToast(`已移除 ${fullName}`);
    }
  };

  if ($("ghSearchInput")) $("ghSearchInput").addEventListener("input", renderGithubGrid);
  if ($("ghSortSelect")) {
    $("ghSortSelect").addEventListener("change", (e) => {
      ghSort = e.target.value || "time";
      renderGithubGrid();
    });
  }
  document.querySelectorAll("#ghFilterPills .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#ghFilterPills .filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      ghFilter = pill.dataset.gfilter;
      renderGithubGrid();
    });
  });

  async function inspectGithubRepo(repoInput, btn, loadingTxt) {
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = loadingTxt;
    try {
      const payload = repoInput ? { kind: "github_read", repo: repoInput } : { kind: "github_read" };
      const res = await apiPost("/api/control/trigger_activity", payload);
      cacheHashes.github = "";
      cacheHashes.sanctuary = "";
      cacheHashes.mindNotes = "";
      if (res && res.ok) {
        if (repoInput && $("ghInspectRepoInput")) $("ghInspectRepoInput").value = "";
        await loadGithubCollection(true);
        await refreshAll();
        const fn = (res.discovery && res.discovery.full_name) || repoInput || "新项目";
        showToast(`🐙 小汐已读完并收录：${fn}`);
      } else {
        showToast((res && res.error) || "拉取或阅读失败");
      }
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  if ($("btnGhInspectRepo")) {
    $("btnGhInspectRepo").addEventListener("click", () => {
      const val = ($("ghInspectRepoInput").value || "").trim();
      if (!val) { showToast("请先输入 owner/repo 或完整 GitHub 链接"); return; }
      inspectGithubRepo(val, $("btnGhInspectRepo"), "正在读 README...");
    });
  }
  if ($("ghInspectRepoInput")) {
    $("ghInspectRepoInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && $("btnGhInspectRepo")) $("btnGhInspectRepo").click();
    });
  }
  if ($("btnGhRandomRead")) {
    $("btnGhRandomRead").addEventListener("click", () => inspectGithubRepo("", $("btnGhRandomRead"), "雷达淘项目中..."));
  }
  if ($("btnGhRefreshMeta")) {
    $("btnGhRefreshMeta").addEventListener("click", async () => {
      const btn = $("btnGhRefreshMeta");
      const old = btn.textContent;
      btn.disabled = true;
      btn.textContent = "补全中...";
      try {
        const res = await apiPost("/api/github_collection/refresh_meta", {});
        cacheHashes.github = "";
        await loadGithubCollection(true);
        showToast(res && res.ok ? `已更新 ${res.updated || 0} 个项目的语言 / Star / Topics` : "更新失败");
      } finally {
        btn.disabled = false;
        btn.textContent = old;
      }
    });
  }
  if ($("btnGotoGithubTab")) {
    $("btnGotoGithubTab").addEventListener("click", () => switchTab("github"));
  }

  // ================= PREFS & INTERESTS =================
  function renderPrefsForm(selfPrefs, history) {
    const hash = JSON.stringify(selfPrefs);
    if (hash !== cacheHashes.prefs) {
      cacheHashes.prefs = hash;
      $("prefsFormList").innerHTML = Object.entries(selfPrefs).map(([k, spec]) => {
        const step = (k === "proactive_cooldown_min" || k === "bili_fetch_min") ? 1 : (k.includes("sec") ? 10 : (k.includes("min") ? 5 : (k.includes("hour") ? 1 : 0.05)));
        return `
          <div class="pref-item">
            <div class="pref-head">
              <b>${escapeHtml(k)}</b>
              <span class="pill">安全范围 [${spec.min} ~ ${spec.max}] · 默认 ${spec.default}</span>
            </div>
            <div class="pref-desc">${escapeHtml(spec.desc)}</div>
            <div class="pref-ctrl">
              <input type="range" id="rng_${escapeHtml(k)}" min="${spec.min}" max="${spec.max}" step="${step}" value="${spec.current}"
                     oninput="document.getElementById('val_${escapeHtml(escapeJsStr(k))}').textContent = this.value" />
              <span class="pref-val" id="val_${escapeHtml(k)}">${spec.current}</span>
              <button class="btn-primary tiny" onclick="window._savePref('${escapeHtml(escapeJsStr(k))}')">保存</button>
            </div>
          </div>`;
      }).join("");
    }

    const hist = (history || []).slice().reverse();
    const hHash = JSON.stringify(hist);
    if (hHash !== cacheHashes.prefHist) {
      cacheHashes.prefHist = hHash;
      $("prefHistoryList").innerHTML = hist.length
        ? hist.map((h) => `
          <div class="item-card">
            <div class="item-top"><span>${escapeHtml(h.time)} · ${escapeHtml(h.actor)}</span><span>${escapeHtml(h.param)}: ${h.old} → <b>${h.new}</b></span></div>
            <div class="item-body">原因：${escapeHtml(h.reason)}</div>
          </div>`).join("")
        : `<div class="inspector-empty">尚未修改过默认节律参数。</div>`;
    }
  }

  function renderInterests(anchors, coreList = [], dynList = [], candList = []) {
    const aHash = JSON.stringify({ anchors, coreList, dynList, candList });
    if (aHash === cacheHashes.interests) return;
    cacheHashes.interests = aHash;
    const core = coreList.length ? coreList : anchors;
    const coreHtml = core.map((kw) => `
      <span class="tag-chip tag-core" title="永久核心底色（不会被自动顶掉）">🔒 ${escapeHtml(kw)} <button title="移除" onclick="window._removeInterest('${escapeHtml(escapeJsStr(kw))}')">×</button></span>
    `).join("");
    const dynHtml = (dynList || []).map((d) => {
      const kw = String(d.term || "");
      const heatPct = Math.round(Number(d.heat || 0.5) * 100);
      return `<span class="tag-chip tag-dyn" title="近期动态热忱（随时间自然衰减，命中续命）">🔥 ${escapeHtml(kw)} <small>${heatPct}%</small> <button title="移除" onclick="window._removeInterest('${escapeHtml(escapeJsStr(kw))}')">×</button></span>`;
    }).join("");
    const candHint = (candList || []).length
      ? `<div class="sub-row" style="width:100%;margin-top:4px">🌱 萌芽观察中（需再命中 1 次才晋升）：${candList.slice(0, 6).map((c) => escapeHtml(c.term)).join(" · ")}</div>`
      : "";
    $("interestTagWall").innerHTML = coreHtml + dynHtml + candHint;
  }

  function renderMasterTaste(taste) {
    if (!$("masterLikesWall")) return;
    const tHash = JSON.stringify(taste || {});
    if (tHash === cacheHashes.masterTaste) return;
    cacheHashes.masterTaste = tHash;

    const likes = Array.isArray(taste && taste.likes) ? taste.likes : [];
    const dislikes = Array.isArray(taste && taste.dislikes) ? taste.dislikes : [];
    const recs = Array.isArray(taste && taste.recent_recs) ? taste.recent_recs : [];
    if ($("masterTasteBadge")) {
      $("masterTasteBadge").textContent = `${likes.length} 喜好 · ${dislikes.length} 避雷`;
    }
    const safeJs = (s) => escapeHtml(escapeJsStr(s));
    $("masterLikesWall").innerHTML = likes.length
      ? likes.map((it) => {
          const term = typeof it === "string" ? it : String((it && it.term) || "");
          const hits = Number((it && it.hits) || 0);
          const src = (it && it.source) ? `来源: ${it.source}` : "";
          const tip = [src, hits ? `近期命中 ${hits} 次` : ""].filter(Boolean).join(" · ");
          return `<span class="tag-chip tag-core" title="${escapeHtml(tip || "老大喜好（随缘命中才推）")}">💗 ${escapeHtml(term)}${hits > 0 ? ` <small>×${hits}</small>` : ""} <button title="移除" onclick="window._delMasterTaste('${safeJs(term)}')">×</button></span>`;
        }).join("")
      : `<span class="sub-row">暂未设置喜好词</span>`;

    if ($("masterDislikesWall")) {
      $("masterDislikesWall").innerHTML = dislikes.length
        ? dislikes.map((it) => {
            const term = typeof it === "string" ? it : String((it && it.term) || "");
            return `<span class="tag-chip" style="border-color:rgba(239,68,68,.35);background:rgba(239,68,68,.08);color:#dc2626" title="0 Token 硬过滤，不刷也不推">🚫 ${escapeHtml(term)} <button title="移除" onclick="window._delMasterTaste('${safeJs(term)}')">×</button></span>`;
          }).join("")
        : `<span class="sub-row">暂未设置避雷词</span>`;
    }

    if ($("masterRecsPreview")) {
      if (recs.length) {
        const recentHtml = recs.slice(-5).reverse().map((r) => {
          const title = String(r.title || r.key || "").slice(0, 26);
          const url = safeHttpUrl(r.url || "");
          const icon = r.kind === "github" ? "🐙" : "📺";
          const link = (r.url && url !== "#")
            ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${icon} ${escapeHtml(title)}</a>`
            : `${icon} ${escapeHtml(title)}`;
          return `<span style="margin-right:10px">${link}</span>`;
        }).join("");
        $("masterRecsPreview").innerHTML = `🗂️ 近期已推去重账本（${recs.length} 条）：${recentHtml}`;
      } else {
        $("masterRecsPreview").innerHTML = `🗂️ 近期已推去重账本：暂无记录（随缘刷到命中老大喜好并安利后会自动记入，避免重复推）`;
      }
    }
  }

  window._markThought = async (id, status) => {
    await apiPost("/api/thoughts/mark", { id, status });
    cacheHashes.thoughts = "";
    refreshAll();
    showToast("已更新念头状态");
  };

  window._markPonder = async (id, status) => {
    await apiPost("/api/ponder/mark", { id, status });
    cacheHashes.ponder = "";
    refreshAll();
    showToast("已更新待琢磨状态");
  };

  window._toggleTodo = async (id, checked) => {
    await apiPost("/api/todos/mark", { id, action: checked ? "done" : "open" });
    cacheHashes.todos = "";
    refreshAll();
    showToast(checked ? "代办已打钩完成" : "已重新打开代办");
  };

  window._removeTodo = async (id) => {
    await apiPost("/api/todos/mark", { id, action: "remove" });
    cacheHashes.todos = "";
    refreshAll();
    showToast("已移除代办条目");
  };

  $("btnAddTodo").addEventListener("click", async () => {
    const inp = $("newTodoText");
    const text = inp.value.trim();
    if (!text) return;
    const res = await apiPost("/api/todos/add", { text });
    if (res.ok) {
      inp.value = "";
      cacheHashes.todos = "";
      refreshAll();
      if (res.merged) {
        const kept = (res.item && res.item.text) ? `：${res.item.text.slice(0, 18)}` : "";
        showToast(`已自动合并进相近代办${kept}`);
      } else {
        showToast("已加入永久代办清单");
      }
    } else {
      showToast(res.error || "添加失败");
    }
  });
  $("newTodoText").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnAddTodo").click(); });
  if ($("btnDedupeTodos")) {
    $("btnDedupeTodos").addEventListener("click", async () => {
      const res = await apiPost("/api/todos/dedupe", {});
      if (res.ok) {
        cacheHashes.todos = "";
        refreshAll();
        showToast(res.mergedCount > 0 ? `已合并 ${res.mergedCount} 条重复/相近代办` : "当前没有重复或相近代办");
      } else {
        showToast(res.error || "去重失败");
      }
    });
  }

  $("btnAddPonder").addEventListener("click", async () => {
    const inp = $("newPonderTopic");
    const topic = inp.value.trim();
    if (!topic) return;
    const res = await apiPost("/api/ponder/add", { topic });
    if (res.ok) {
      inp.value = "";
      cacheHashes.ponder = "";
      refreshAll();
      showToast("已加入小汐的空闲琢磨清单");
    } else {
      showToast(res.error || "添加失败");
    }
  });
  $("newPonderTopic").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnAddPonder").click(); });

  window._savePref = async (param) => {
    const val = document.getElementById(`rng_${param}`).value;
    const reason = $("prefChangeReason").value.trim() || "观察舱手动微调";
    const res = await apiPost("/api/prefs/set", { param, value: val, reason });
    showToast(res.message || (res.ok ? "保存成功" : "修改失败"));
    if (res.ok) { cacheHashes.prefs = ""; refreshAll(); }
  };

  window._removeInterest = async (keyword) => {
    await apiPost("/api/interests/update", { action: "remove", keyword });
    refreshAll();
    showToast(`已移除兴趣词：${keyword}`);
  };

  window._delMasterTaste = async (term) => {
    const res = await apiPost("/api/taste", { action: "remove", term });
    if (res && res.ok) {
      cacheHashes.masterTaste = "";
      refreshAll();
      showToast(`已从老大喜好/避雷雷达移除：${term}`);
    } else {
      showToast((res && res.error) || "移除失败");
    }
  };

  async function submitMasterTaste(action) {
    const inp = $("newTasteTerm");
    if (!inp) return;
    const term = inp.value.trim();
    if (!term) return;
    const res = await apiPost("/api/taste", { action, term });
    if (res && res.ok) {
      inp.value = "";
      cacheHashes.masterTaste = "";
      refreshAll();
      showToast(action === "dislike" ? `已加入避雷过滤：${term}` : `已加入老大喜好：${term}`);
    } else {
      showToast((res && res.error) || "更新失败");
    }
  }
  if ($("btnAddTasteLike")) {
    $("btnAddTasteLike").addEventListener("click", () => submitMasterTaste("like"));
  }
  if ($("btnAddTasteDislike")) {
    $("btnAddTasteDislike").addEventListener("click", () => submitMasterTaste("dislike"));
  }
  if ($("newTasteTerm")) {
    $("newTasteTerm").addEventListener("keydown", (e) => { if (e.key === "Enter") submitMasterTaste("like"); });
  }

  // Stimulus quick triggers
  async function triggerStimulusBtn(kind, btn, loadingTxt, payload = {}) {
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = loadingTxt;
    try {
      const res = await apiPost("/api/control/trigger_stimulus", { kind, ...payload });
      cacheHashes.mindNotes = "";
      cacheHashes.ticks = "";
      if (kind === "bili_watch") cacheHashes.bili = "";
      await refreshAll();
      if (res.ok && res.result && res.result.note) {
        showToast(`小汐：${res.result.note.inner_note}`);
      } else {
        showToast(res.error || "暂未抓到新刺激");
      }
      return res;
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }
  $("btnStimReplay").addEventListener("click", () => triggerStimulusBtn("soul_replay", $("btnStimReplay"), "翻记忆..."));
  $("btnStimBili").addEventListener("click", () => triggerStimulusBtn("bili_delta", $("btnStimBili"), "刷B站..."));
  $("btnStimGithub").addEventListener("click", () => triggerStimulusBtn("github_delta", $("btnStimGithub"), "逛GitHub..."));
  $("btnStimWatch").addEventListener("click", () => triggerStimulusBtn("bili_watch", $("btnStimWatch"), "看片中..."));

  $("btnManualTickProbe").addEventListener("click", async () => {
    const btn = $("btnManualTickProbe");
    btn.disabled = true;
    btn.textContent = "巡检中...";
    try {
      const res = await apiPost("/api/control/check_proactive_gate", { runGateModel: true, recordTick: true });
      cacheHashes.ticks = "";
      await refreshAll();
      showToast(res.shouldCheckGate ? (res.gateModelWake ? "门卫判定：建议唤醒" : "门卫判定：暂不打扰") : `规则跳过：${res.objectiveTrigger}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "立即巡检";
    }
  });

  // Sleep / Wake 1-Click Toggle
  if ($("btnToggleSleep")) {
    $("btnToggleSleep").addEventListener("click", async () => {
      const btn = $("btnToggleSleep");
      btn.disabled = true;
      try {
        const res = await apiPost("/api/control/sleep_toggle", {});
        if (res.ok) {
          showToast(res.sleep_state === "sleeping" ? `小汐已进入真睡眠回血（预计 ${res.wake_time || "自然醒"} 醒）` : "已叫醒小汐恢复清醒");
          await refreshAll();
        }
      } finally {
        btn.disabled = false;
      }
    });
  }

  // Overview Buttons
  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const map = {
        tired: { energy: 22, social_battery: 30, boredom: 15, valence: -0.05 },
        bored: { energy: 70, social_battery: 68, boredom: 76, valence: 0.1 },
        happy: { energy: 90, social_battery: 88, boredom: 10, valence: 0.58, consecutive_perfunctory: 0 },
      };
      await apiPost("/api/control/vitals_adjust", map[btn.dataset.preset]);
      refreshAll();
      showToast("已切换试验状态");
    });
  });

  $("btnApplyVitals").addEventListener("click", async () => {
    await apiPost("/api/control/vitals_adjust", {
      energy: Number($("adjEnergy").value),
      social_battery: Number($("adjSocial").value),
      boredom: Number($("adjBoredom").value),
      valence: Number($("adjValence").value),
    });
    refreshAll();
    showToast("已更新生理状态");
  });

  $("btnAddThought").addEventListener("click", async () => {
    const text = $("newThoughtText").value.trim();
    const delayMin = Number($("newThoughtDelay").value || 30);
    if (!text) return;
    await apiPost("/api/thoughts/add", { text, delayMin });
    $("newThoughtText").value = "";
    cacheHashes.thoughts = "";
    refreshAll();
    showToast("已挂起未完念头");
  });
  $("newThoughtText").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnAddThought").click(); });

  $("btnRollbackPref").addEventListener("click", async () => {
    const res = await apiPost("/api/prefs/rollback", {});
    showToast(res.message || "回滚完毕");
    cacheHashes.prefs = "";
    refreshAll();
  });

  $("btnAddInterest").addEventListener("click", async () => {
    const keyword = $("newInterestKw").value.trim();
    if (!keyword) return;
    await apiPost("/api/interests/update", { action: "add", keyword });
    $("newInterestKw").value = "";
    refreshAll();
    showToast(`已添加兴趣：${keyword}`);
  });
  $("newInterestKw").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnAddInterest").click(); });

  $("btnDryGate").addEventListener("click", async () => {
    $("gateProbeResult").textContent = "正在跑纯规则检查...";
    const res = await apiPost("/api/control/check_proactive_gate", { runGateModel: false });
    $("gateProbeResult").textContent = JSON.stringify(res, null, 2);
  });

  $("btnRunGateModel").addEventListener("click", async () => {
    $("gateProbeResult").textContent = "正在跑两级门卫 + gate_model 实测...";
    const res = await apiPost("/api/control/check_proactive_gate", { runGateModel: true });
    $("gateProbeResult").textContent = JSON.stringify(res, null, 2);
  });

  $("btnResetQQSession").addEventListener("click", async () => {
    if (!confirm("确定要重置 QQ 主会话吗？（dsh-soul 长期记忆完整保留，仅开启新对话窗口）")) return;
    const res = await apiPost("/api/control/reset_session", { target: "qq" });
    showToast(res.message || "已重置 QQ 会话");
    refreshAll();
  });

  // Smart Thinking feed (diff checked + non-intrusive scroll)
  const thinkingFeed = $("thinkingFeed");
  thinkingFeed.addEventListener("scroll", () => {
    const nearBottom = (thinkingFeed.scrollHeight - thinkingFeed.scrollTop - thinkingFeed.clientHeight) < 60;
    if (nearBottom) $("btnJumpBottom").hidden = true;
  });
  $("btnJumpBottom").addEventListener("click", () => {
    thinkingFeed.scrollTop = thinkingFeed.scrollHeight;
    $("btnJumpBottom").hidden = true;
  });

  async function loadThinking() {
    const res = await apiGet("/api/thinking?limit=50");
    const items = res.items || [];
    const hash = JSON.stringify({ cid: res.conversation_id, items });
    if (hash === cacheHashes.thinking) return;
    const wasNearBottom = (thinkingFeed.scrollHeight - thinkingFeed.scrollTop - thinkingFeed.clientHeight) < 75;
    cacheHashes.thinking = hash;

    $("thinkingCid").textContent = `会话: ${(res.conversation_id || "--").slice(0, 14)}`;
    thinkingFeed.innerHTML = items.length ? items.map((it) => {
      if (it.type === "user") {
        return `<div class="step-card user"><div class="item-top"><b>👤 输入消息</b><span>${escapeHtml(it.time)}</span></div><div class="reply-box">${escapeHtml(it.text)}</div></div>`;
      }
      if (it.type === "tool") {
        return `<div class="step-card tool">🔧 [${escapeHtml(it.time)}] ${escapeHtml(it.text)}</div>`;
      }
      const toolsStr = (it.tools || []).length ? `<div class="sub-row" style="margin-top:4px">🛠️ 工具调用: ${escapeHtml(it.tools.join(", "))}</div>` : "";
      const thinkBlock = it.thinking ? `<div class="thinking-box">💭 Thinking:\n${escapeHtml(it.thinking)}</div>` : "";
      const repBlock = it.text ? `<div class="reply-box">🐋 回复：\n${escapeHtml(it.text)}</div>` : "";
      return `<div class="step-card assistant"><div class="item-top"><b>🐋 小汐思考与输出</b><span>${escapeHtml(it.time)}</span></div>${thinkBlock}${toolsStr}${repBlock}</div>`;
    }).join("") : `<div class="inspector-empty">暂无小汐会话 Thinking 记录，QQ 发消息或网页试聊后会自动呈现。</div>`;

    if ($("chkAutoThinking").checked && wasNearBottom) {
      thinkingFeed.scrollTop = thinkingFeed.scrollHeight;
      $("btnJumpBottom").hidden = true;
    } else if (items.length && !wasNearBottom) {
      $("btnJumpBottom").hidden = false;
    }
  }

  async function loadLogs() {
    const tag = $("logTagFilter").value;
    const kw = ($("logKeywordFilter").value || "").trim().toLowerCase();
    const res = await apiGet(`/api/logs?limit=120&tag=${encodeURIComponent(tag)}`);
    const logs = (res.logs || []).filter((l) => !kw || l.message.toLowerCase().includes(kw) || l.time.includes(kw));
    const hash = JSON.stringify(logs);
    if (hash !== cacheHashes.logs) {
      cacheHashes.logs = hash;
      $("logFeed").innerHTML = logs.map((l) => `<div class="log-row ${l.tag}">[${escapeHtml(l.time)}] ${escapeHtml(l.message)}</div>`).join("");
    }
    const miniLogs = tag === "all" && !kw ? logs : ((await apiGet("/api/logs?limit=12&tag=all")).logs || []);
    $("miniLogList").innerHTML = miniLogs.slice(0, 8).map((l) => `<div class="log-row ${l.tag}">[${escapeHtml(l.time)}] ${escapeHtml(l.message)}</div>`).join("");
  }

  $("btnReloadThinking").addEventListener("click", () => { cacheHashes.thinking = ""; cacheHashes.logs = ""; loadUsageStats(); loadThinking(); loadLogs(); });
  $("logTagFilter").addEventListener("change", () => { cacheHashes.logs = ""; loadLogs(); });
  $("logKeywordFilter").addEventListener("input", () => { cacheHashes.logs = ""; loadLogs(); });

  // ==================== TOKEN & LATENCY ANALYTICS ====================
  let usageWindow = "24h";
  let lastUsageHash = "";

  function fmtTok(n) {
    const v = Number(n || 0);
    if (v >= 1000000) return `${(v / 1000000).toFixed(2)}M`;
    if (v >= 10000) return `${(v / 1000).toFixed(1)}k`;
    if (v >= 1000) return `${(v / 1000).toFixed(2)}k`;
    return String(v);
  }

  function fmtSec(ms) {
    const v = Number(ms || 0);
    if (!v) return "--";
    if (v < 1000) return `${Math.round(v)}ms`;
    return `${(v / 1000).toFixed(1)}s`;
  }

  function engineBadgeHtml(backend) {
    const b = String(backend || "");
    if (b === "deepseek_api") return `<span class="engine-badge acp">🐋 DeepSeek</span>`;
    if (b === "deepseek_api:group") return `<span class="engine-badge sandbox">🐋 DS 群聊</span>`;
    if (b === "deepseek_api:lite") return `<span class="engine-badge gate">🐋 DS 记忆</span>`;
    if (b === "gemini_api") return `<span class="engine-badge acp">⚡ Gemini 付费</span>`;
    if (b === "gemini_api:group") return `<span class="engine-badge sandbox">🛡️ Gemini 群聊</span>`;
    if (b === "gemini_api:lite") return `<span class="engine-badge gate">🧠 付费小脑</span>`;
    if (b === "gemini_api:free") return `<span class="engine-badge gate">🆓 Gemini 免费</span>`;
    if (b === "gemini_api:free_lite") return `<span class="engine-badge gate">🆓 免费小脑</span>`;
    if (b === "acp:privileged") return `<span class="engine-badge acp">⚡ ACP特权</span>`;
    if (b === "acp:sandbox") return `<span class="engine-badge sandbox">🛡️ ACP沙箱</span>`;
    if (b.startsWith("acp")) return `<span class="engine-badge acp">⚡ ${escapeHtml(b)}</span>`;
    if (b === "http_api" || b === "ollama") return `<span class="engine-badge gate">🧠 ${escapeHtml(b)}</span>`;
    return `<span class="engine-badge">${escapeHtml(b || "cli")}</span>`;
  }

  function renderUsageStats(data) {
    if (!data || !data.ok) return;
    const h = JSON.stringify(data);
    if (h === lastUsageHash) return;
    lastUsageHash = h;

    const k = data.kpi || {};
    const ab = data.apiBudget || null;
    if ($("uKpiTotalTok")) $("uKpiTotalTok").textContent = fmtTok(k.totalTokens || 0);
    if ($("uKpiTokBreak")) {
      const cPart = Number(k.costUsd || 0) > 0 ? ` · 约 $${Number(k.costUsd).toFixed(4)}` : "";
      $("uKpiTokBreak").textContent = `输入 ${fmtTok(k.inputTokens)} · 输出 ${fmtTok(k.outputTokens)} · 思考 ${fmtTok(k.thoughtTokens)}${cPart}${k.estimatedCalls ? ` (含${k.estimatedCalls}次估算)` : ""}`;
    }
    if ($("uKpiCachePct")) $("uKpiCachePct").textContent = `${Number(k.cacheHitRate || 0).toFixed(1)}%`;
    if ($("uKpiCacheSub")) $("uKpiCacheSub").textContent = `缓存命中 ${fmtTok(k.cachedTokens)} tokens`;
    if ($("uKpiLatency")) $("uKpiLatency").textContent = `${fmtSec(k.avgLatencyMs)} / ${fmtSec(k.p95LatencyMs)}`;
    if ($("uKpiLatSub")) {
      $("uKpiLatSub").textContent = `API ${fmtSec(k.apiAvgMs)} · 小脑 ${fmtSec(k.gateAvgMs)}${k.acpAvgMs ? ` · 旧ACP ${fmtSec(k.acpAvgMs)}` : ""}`;
    }
    if ($("uKpiCalls")) $("uKpiCalls").textContent = `${k.totalCalls || 0} 次`;
    if ($("uKpiGuardSub")) $("uKpiGuardSub").textContent = `成功 ${k.okRate ?? 100}% · 静默 ${k.silentCount || 0} (${k.silentRate || 0}%) · 沙箱拦截 ${k.sandboxBlocked || 0}`;

    const budgetBar = $("usageBudgetBar");
    if (budgetBar && ab) {
      const dPct = Math.min(100, Math.max(0, Number(ab.todayPct || 0)));
      const mPct = Math.min(100, Math.max(0, Number(ab.monthPct || 0)));
      const dCol = dPct >= 95 ? "#ef4444" : (dPct >= 75 ? "#f59e0b" : "#10b981");
      const mCol = mPct >= 95 ? "#ef4444" : (mPct >= 75 ? "#f59e0b" : "#0ea5e9");
      budgetBar.innerHTML = `
        <div style="display:flex;flex-wrap:wrap;gap:14px;align-items:center;padding:10px 14px;margin:10px 0 4px;border-radius:12px;background:rgba(14,165,233,0.06);border:1px solid ${ab.blocked ? "rgba(239,68,68,0.45)" : "rgba(14,165,233,0.18)"};font-size:12.5px">
          <div style="flex:1;min-width:210px">
            <div style="display:flex;justify-content:space-between;margin-bottom:4px">
              <span>🛡️ 今日 API 硬熔断（${ab.todayCalls || 0} 次）</span>
              <b>$${Number(ab.todayUsd || 0).toFixed(4)} / $${Number(ab.dailyLimitUsd || 2).toFixed(2)} (${Number(ab.todayPct || 0).toFixed(1)}%)</b>
            </div>
            <div style="height:6px;border-radius:99px;background:rgba(148,163,184,0.22);overflow:hidden"><div style="height:100%;width:${dPct}%;background:${dCol};border-radius:99px"></div></div>
          </div>
          <div style="flex:1;min-width:210px">
            <div style="display:flex;justify-content:space-between;margin-bottom:4px">
              <span>📅 本月 API 累计（${escapeHtml(ab.month || "")} · ${ab.monthCalls || 0} 次）</span>
              <b>$${Number(ab.monthUsd || 0).toFixed(4)} / $${Number(ab.monthlyLimitUsd || 35).toFixed(2)} (${Number(ab.monthPct || 0).toFixed(1)}%)</b>
            </div>
            <div style="height:6px;border-radius:99px;background:rgba(148,163,184,0.22);overflow:hidden"><div style="height:100%;width:${mPct}%;background:${mCol};border-radius:99px"></div></div>
          </div>
          ${ab.blocked ? `<span style="color:#dc2626;font-weight:700">🛑 ${escapeHtml(ab.blockReason || "已触发预算硬熔断")}</span>` : `<span style="color:#0d9488;font-weight:600">✅ 预算安全 · 0 agy 连接</span>`}
        </div>`;
    }

    // Hourly / Daily SVG dual chart (Stacked Fresh + Cached Token Bars + Avg Latency Line)
    const chartBox = $("usageChartBox");
    const buckets = data.hourly || [];
    if (chartBox) {
      if (!buckets.length || !k.totalCalls) {
        chartBox.innerHTML = `<div class="inspector-empty" style="padding:14px">当前统计窗口（${escapeHtml(data.windowLabel || "")}）暂无调用记录，给小汐发一条消息或触发一次巡检就会实时绘出曲线。</div>`;
      } else {
        const W = 720, H = 118, padL = 12, padR = 12, padT = 16, padB = 22;
        const innerW = W - padL - padR;
        const innerH = H - padT - padB;
        const maxTok = Math.max(100, ...buckets.map((b) => Number(b.tokens || 0)));
        const maxMs = Math.max(1000, ...buckets.map((b) => Number(b.avgMs || 0)));
        const step = innerW / Math.max(1, buckets.length);
        const barW = Math.max(6, Math.min(26, step * 0.62));

        const bars = buckets.map((b, i) => {
          const cx = padL + i * step + step / 2;
          const x = cx - barW / 2;
          const totH = (Number(b.tokens || 0) / maxTok) * innerH;
          const cacheH = (Number(b.cached || 0) / maxTok) * innerH;
          const freshH = Math.max(0, totH - cacheH);
          const yFresh = padT + innerH - totH;
          const yCache = padT + innerH - cacheH;
          const showLbl = buckets.length <= 10 || i % Math.ceil(buckets.length / 8) === 0 || i === buckets.length - 1;
          return `
            <g>
              <title>${escapeHtml(b.label)} | ${b.calls}次 · 总Token ${fmtTok(b.tokens)} (缓存 ${fmtTok(b.cached)}) · 主脑均耗时 ${fmtSec(b.avgMs)}</title>
              ${freshH > 0 ? `<rect x="${x.toFixed(1)}" y="${yFresh.toFixed(1)}" width="${barW.toFixed(1)}" height="${freshH.toFixed(1)}" rx="2" fill="#0ea5e9" opacity="0.82" />` : ""}
              ${cacheH > 0 ? `<rect x="${x.toFixed(1)}" y="${yCache.toFixed(1)}" width="${barW.toFixed(1)}" height="${cacheH.toFixed(1)}" rx="2" fill="#10b981" opacity="0.72" />` : ""}
              ${showLbl ? `<text x="${cx.toFixed(1)}" y="${H - 5}" text-anchor="middle" font-size="9.5" fill="#64748b">${escapeHtml(b.label)}</text>` : ""}
            </g>`;
        }).join("");

        const latPts = buckets
          .map((b, i) => ({ x: padL + i * step + step / 2, ms: Number(b.avgMs || 0) }))
          .filter((p) => p.ms > 0)
          .map((p) => `${p.x.toFixed(1)},${(padT + innerH - (p.ms / maxMs) * innerH).toFixed(1)}`)
          .join(" ");

        chartBox.innerHTML = `
          <div class="spark-head" style="margin-bottom:4px">
            <span>📈 ${escapeHtml(data.windowLabel || "")} Token 与主脑耗时走势（峰值 ${fmtTok(maxTok)} tok / ${fmtSec(maxMs)}）</span>
            <span class="spark-legend"><i style="background:#0ea5e9"></i>新输入/输出 <i style="background:#10b981"></i>缓存读取 <i style="background:#f59e0b"></i>均耗时</span>
          </div>
          <svg viewBox="0 0 ${W} ${H}" class="usage-chart-svg" preserveAspectRatio="none">
            <line x1="${padL}" y1="${padT + innerH}" x2="${W - padR}" y2="${padT + innerH}" stroke="#cbd5e1" stroke-width="1" />
            ${bars}
            ${latPts ? `<polyline fill="none" stroke="#f59e0b" stroke-width="2" points="${latPts}" />` : ""}
          </svg>`;
      }
    }

    // By Source table
    const srcBox = $("usageBySourceBox");
    const srcs = data.bySource || [];
    if (srcBox) {
      srcBox.innerHTML = srcs.length
        ? `<table class="usage-tbl"><thead><tr><th>场景</th><th class="num">次数</th><th class="num">均耗时</th><th class="num">P95</th><th class="num">总 Token</th><th class="num">缓存率</th></tr></thead><tbody>` +
          srcs.map((s) => `<tr><td>${escapeHtml(s.label)}</td><td class="num">${s.calls}${s.silent ? ` <span class="muted">(${s.silent}静)</span>` : ""}</td><td class="num">${fmtSec(s.avgMs)}</td><td class="num">${fmtSec(s.p95Ms)}</td><td class="num"><b>${fmtTok(s.tokens)}</b></td><td class="num">${s.cacheHitRate}%</td></tr>`).join("") +
          `</tbody></table>`
        : `<div class="muted" style="font-size:12px">暂无数据</div>`;
    }

    // By Model & Engine table
    const modBox = $("usageByModelBox");
    const mods = data.byModel || [];
    if (modBox) {
      modBox.innerHTML = mods.length
        ? `<table class="usage-tbl"><thead><tr><th>模型</th><th>引擎</th><th class="num">次数</th><th class="num">均耗时</th><th class="num">总 Token</th><th class="num">费用</th></tr></thead><tbody>` +
          mods.map((m) => `<tr><td class="mono-dim">${escapeHtml(m.model)}</td><td>${engineBadgeHtml(m.backend)}</td><td class="num">${m.calls}</td><td class="num"><b>${fmtSec(m.avgMs)}</b></td><td class="num">${fmtTok(m.tokens)}</td><td class="num">${Number(m.costUsd || 0) > 0 ? `$${Number(m.costUsd).toFixed(4)}` : "--"}</td></tr>`).join("") +
          `</tbody></table>`
        : `<div class="muted" style="font-size:12px">暂无数据</div>`;
    }

    // Recent calls table
    const recBox = $("usageRecentBox");
    const recs = data.recent || [];
    if (recBox) {
      recBox.innerHTML = recs.length
        ? `<table class="usage-tbl"><thead><tr><th>时间</th><th>场景</th><th>引擎</th><th>模型</th><th class="num">耗时</th><th class="num">输入 / 缓存 / 输出</th><th class="num">费用</th><th>状态</th></tr></thead><tbody>` +
          recs.map((r) => `<tr><td class="mono-dim">${escapeHtml(r.time)}</td><td>${escapeHtml(r.sourceLabel)}</td><td>${engineBadgeHtml(r.backend)}</td><td class="mono-dim">${escapeHtml(r.model)}</td><td class="num"><b>${fmtSec(r.latencyMs)}</b></td><td class="num">${fmtTok(r.inputTokens)} / <span style="color:#0d9488">${fmtTok(r.cachedTokens)}</span> / ${fmtTok(r.outputTokens)}${r.estimated ? " *" : ""}</td><td class="num">${Number(r.costUsd || 0) > 0 ? `$${Number(r.costUsd).toFixed(4)}` : "--"}</td><td>${r.sandboxBlocked ? "🛡️拦截" : (r.isSilent ? "🤫静默" : (r.ok ? "✅" : "❌"))}</td></tr>`).join("") +
          `</tbody></table>`
        : `<div class="muted" style="font-size:12px">暂无调用明细</div>`;
    }
  }

  async function loadUsageStats(force = false) {
    try {
      if (force) lastUsageHash = "";
      const res = await apiGet(`/api/usage/stats?window=${encodeURIComponent(usageWindow)}&limit=25`);
      renderUsageStats(res);
    } catch {}
  }

  document.querySelectorAll(".usage-win-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      usageWindow = btn.dataset.uwin || "24h";
      document.querySelectorAll(".usage-win-pill").forEach((b) => b.classList.toggle("active", b === btn));
      loadUsageStats(true);
    });
  });
  if ($("btnReloadUsage")) {
    $("btnReloadUsage").addEventListener("click", () => loadUsageStats(true));
  }

  // Enhanced Interactive Knowledge Graph
  let graphLoadedOnce = false;
  let gNodes = [];
  let gEdges = [];
  let gPan = { x: 0, y: 0, scale: 1 };
  let gDraggingNode = null;
  let gPanStart = null;
  let gHoveredNode = null;
  let gSelectedId = null;
  let gKindFilter = "all";
  let gAnimId = null;

  const KIND_COLORS = {
    constraint: "#d97706",
    decision: "#0284c7",
    progress: "#0d9488",
    reference: "#7c3aed",
  };

  function isNodeVisible(n) {
    if (gKindFilter !== "all" && n.kind !== gKindFilter) return false;
    if ($("chkSubgraphOnly").checked && gSelectedId) {
      if (n.id === gSelectedId) return true;
      return gEdges.some((e) => (e.source === gSelectedId && e.target === n.id) || (e.target === gSelectedId && e.source === n.id));
    }
    return true;
  }

  function fitGraphView() {
    const visible = gNodes.filter(isNodeVisible);
    const canvas = $("soulGraphCanvas");
    const w = canvas.clientWidth || 720;
    const h = canvas.clientHeight || 560;
    if (!visible.length) { gPan = { x: w / 2, y: h / 2, scale: 1 }; drawGraph(); return; }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of visible) {
      minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
      minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
    }
    const bw = Math.max(80, maxX - minX + 80);
    const bh = Math.max(80, maxY - minY + 80);
    const scale = Math.max(0.45, Math.min(1.6, Math.min(w / bw, h / bh) * 0.88));
    gPan = {
      x: w / 2 - ((minX + maxX) / 2) * scale,
      y: h / 2 - ((minY + maxY) / 2) * scale,
      scale,
    };
    drawGraph();
  }

  async function loadSoulGraph() {
    graphLoadedOnce = true;
    const q = $("soulSearchInput").value.trim();
    const limit = $("graphLimitSelect").value;
    const pinned = $("chkPinnedOnly").checked ? "1" : "0";
    const data = await apiGet(`/api/soul/graph?q=${encodeURIComponent(q)}&limit=${limit}&pinned=${pinned}`);

    const canvas = $("soulGraphCanvas");
    const w = canvas.clientWidth || 720;
    const h = canvas.clientHeight || 560;
    gPan = { x: w / 2, y: h / 2, scale: 1 };

    const rawNodes = data.nodes || [];
    const idxMap = new Map();
    gNodes = rawNodes.map((n, idx) => {
      const ang = (idx / Math.max(1, rawNodes.length)) * Math.PI * 2;
      const rad = 70 + (idx % 6) * 36;
      const obj = {
        ...n,
        x: Math.cos(ang) * rad + (Math.random() - 0.5) * 18,
        y: Math.sin(ang) * rad + (Math.random() - 0.5) * 18,
        vx: 0, vy: 0,
        r: Math.min(18, Math.max(6, 6 + (n.pin ? 4 : 0) + Math.sqrt(n.weight || 1) * 1.5)),
      };
      idxMap.set(n.id, obj);
      return obj;
    });
    gEdges = (data.edges || []).filter((e) => idxMap.has(e.source) && idxMap.has(e.target)).map((e) => ({
      ...e, srcNode: idxMap.get(e.source), dstNode: idxMap.get(e.target),
    }));

    const spansHtml = [];
    if (data.recall && data.recall.hits) {
      data.recall.hits.forEach((hit) => {
        spansHtml.push(`<div class="item-card"><div class="item-top"><span>[图谱命中 · ${escapeHtml(hit.kind)}]</span><span>权重 ${hit.weight}</span></div><div class="item-body">${escapeHtml(hit.claim)}</div></div>`);
      });
    }
    (data.spans || []).forEach((sp) => {
      spansHtml.push(`<div class="item-card"><div class="item-top"><span>📜 对话原话 #${sp.seq}</span><span class="mono-dim">${escapeHtml(String(sp.session || "").slice(-12))}</span></div><div class="item-body">${escapeHtml(sp.text)}</div></div>`);
    });
    $("soulSpansList").innerHTML = spansHtml.length ? spansHtml.join("") : `<div class="inspector-empty">输入关键词可联动检索 dsh-soul 图谱与历史原话。</div>`;

    startForceAnim(140);
  }

  function startForceAnim(maxFrames = 120) {
    if (gAnimId) cancelAnimationFrame(gAnimId);
    let frames = 0;
    function step() {
      const nLen = gNodes.length;
      let energy = 0;
      for (let i = 0; i < nLen; i++) {
        const a = gNodes[i];
        a.vx += -a.x * 0.0045;
        a.vy += -a.y * 0.0045;
        for (let j = i + 1; j < nLen; j++) {
          const b = gNodes[j];
          const dx = a.x - b.x;
          const dy = a.y - b.y;
          const d2 = dx * dx + dy * dy + 0.1;
          if (d2 < 22000) {
            const f = 155 / d2;
            const fx = dx * f, fy = dy * f;
            a.vx += fx; a.vy += fy;
            b.vx -= fx; b.vy -= fy;
          }
        }
      }
      for (const e of gEdges) {
        const a = e.srcNode, b = e.dstNode;
        const dx = b.x - a.x, dy = b.y - a.y;
        const dist = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = (dist - 68) * 0.018;
        const fx = (dx / dist) * f, fy = (dy / dist) * f;
        a.vx += fx; a.vy += fy;
        b.vx -= fx; b.vy -= fy;
      }
      for (const n of gNodes) {
        if (n === gDraggingNode) { n.vx = 0; n.vy = 0; continue; }
        n.vx *= 0.82; n.vy *= 0.82;
        n.x += n.vx; n.y += n.vy;
        energy += Math.abs(n.vx) + Math.abs(n.vy);
      }
      drawGraph();
      frames += 1;
      if (frames < maxFrames && (energy > 0.6 || gDraggingNode)) {
        gAnimId = requestAnimationFrame(step);
      } else {
        gAnimId = null;
      }
    }
    gAnimId = requestAnimationFrame(step);
  }

  function drawGraph() {
    const canvas = $("soulGraphCanvas");
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 720;
    const h = canvas.clientHeight || 560;
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const focusId = gHoveredNode ? gHoveredNode.id : gSelectedId;
    const neighborIds = new Set();
    if (focusId) {
      neighborIds.add(focusId);
      for (const e of gEdges) {
        if (e.source === focusId) neighborIds.add(e.target);
        if (e.target === focusId) neighborIds.add(e.source);
      }
    }

    ctx.save();
    ctx.translate(gPan.x, gPan.y);
    ctx.scale(gPan.scale, gPan.scale);

    for (const e of gEdges) {
      if (!isNodeVisible(e.srcNode) || !isNodeVisible(e.dstNode)) continue;
      const hi = focusId && (e.source === focusId || e.target === focusId);
      ctx.beginPath();
      ctx.moveTo(e.srcNode.x, e.srcNode.y);
      ctx.lineTo(e.dstNode.x, e.dstNode.y);
      ctx.strokeStyle = hi ? "rgba(2, 132, 199, 0.85)" : (focusId ? "rgba(100, 116, 139, 0.08)" : "rgba(100, 116, 139, 0.24)");
      ctx.lineWidth = hi ? 1.8 : 0.9;
      ctx.stroke();

      if (hi && gPan.scale > 0.7) {
        const mx = (e.srcNode.x + e.dstNode.x) / 2;
        const my = (e.srcNode.y + e.dstNode.y) / 2;
        ctx.font = "10px Consolas, monospace";
        ctx.fillStyle = "#0369a1";
        ctx.fillText(e.rel, mx + 3, my - 3);
      }
    }

    for (const n of gNodes) {
      if (!isNodeVisible(n)) continue;
      const col = KIND_COLORS[n.kind] || "#64748b";
      const isFocus = n.id === focusId;
      const dimmed = focusId && !neighborIds.has(n.id);
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fillStyle = col;
      ctx.globalAlpha = dimmed ? 0.22 : (isFocus ? 1 : 0.88);
      ctx.fill();
      ctx.globalAlpha = 1;
      if (isFocus || (n.pin && !dimmed)) {
        ctx.lineWidth = isFocus ? 2.6 : 1.4;
        ctx.strokeStyle = isFocus ? "#0f172a" : "rgba(15, 23, 42, 0.36)";
        ctx.stroke();
      }
      if (!dimmed && (n.r >= 10 || isFocus || neighborIds.has(n.id) || gPan.scale > 1.25)) {
        ctx.font = "11px Segoe UI, Microsoft YaHei";
        ctx.fillStyle = isFocus ? "#0f172a" : "#1e293b";
        ctx.fillText(n.claim.slice(0, 15), n.x + n.r + 4, n.y + 4);
      }
    }
    ctx.restore();
  }

  function screenToWorld(cx, cy) {
    return { x: (cx - gPan.x) / gPan.scale, y: (cy - gPan.y) / gPan.scale };
  }

  function pickNodeAt(cx, cy) {
    const pt = screenToWorld(cx, cy);
    for (let i = gNodes.length - 1; i >= 0; i--) {
      const n = gNodes[i];
      if (!isNodeVisible(n)) continue;
      const dx = pt.x - n.x, dy = pt.y - n.y;
      if (dx * dx + dy * dy <= (n.r + 5) * (n.r + 5)) return n;
    }
    return null;
  }

  function initGraphEvents() {
    const canvas = $("soulGraphCanvas");
    const tip = $("graphTooltip");
    canvas.addEventListener("mousedown", (e) => {
      const rect = canvas.getBoundingClientRect();
      const hit = pickNodeAt(e.clientX - rect.left, e.clientY - rect.top);
      if (hit) {
        gDraggingNode = hit;
        gSelectedId = hit.id;
        showNodeInspector(hit);
        startForceAnim(35);
      } else {
        gPanStart = { x: e.clientX - gPan.x, y: e.clientY - gPan.y };
      }
    });
    canvas.addEventListener("mousemove", (e) => {
      const rect = canvas.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      if (gDraggingNode) {
        const pt = screenToWorld(cx, cy);
        gDraggingNode.x = pt.x; gDraggingNode.y = pt.y;
        tip.hidden = true;
        drawGraph();
        return;
      }
      if (gPanStart) {
        gPan.x = e.clientX - gPanStart.x;
        gPan.y = e.clientY - gPanStart.y;
        tip.hidden = true;
        drawGraph();
        return;
      }
      const hit = pickNodeAt(cx, cy);
      if (hit !== gHoveredNode) {
        gHoveredNode = hit;
        canvas.style.cursor = hit ? "pointer" : "grab";
        drawGraph();
      }
      if (hit) {
        tip.innerHTML = `<b>[${escapeHtml(hit.kind)}]</b> 权重 ${hit.weight} · 命中 ${hit.hits}<br/>${escapeHtml(hit.claim.slice(0, 120))}`;
        tip.style.left = `${Math.min(rect.width - 280, Math.max(12, cx + 14))}px`;
        tip.style.top = `${Math.max(12, cy - 12)}px`;
        tip.hidden = false;
      } else {
        tip.hidden = true;
      }
    });
    canvas.addEventListener("mouseleave", () => { gHoveredNode = null; tip.hidden = true; drawGraph(); });
    window.addEventListener("mouseup", () => { gDraggingNode = null; gPanStart = null; });
    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      const nextScale = Math.max(0.35, Math.min(3.5, gPan.scale * factor));
      gPan.x = cx - (cx - gPan.x) * (nextScale / gPan.scale);
      gPan.y = cy - (cy - gPan.y) * (nextScale / gPan.scale);
      gPan.scale = nextScale;
      drawGraph();
    }, { passive: false });
  }

  function showNodeInspector(node) {
    const related = gEdges.filter((e) => e.source === node.id || e.target === node.id);
    const linksHtml = related.slice(0, 8).map((e) => {
      const other = e.source === node.id ? e.dstNode : e.srcNode;
      return `<div class="item-card"><div class="item-top"><span>关系：${escapeHtml(e.rel)} (w=${e.w})</span></div><div class="item-body">${escapeHtml(other.claim)}</div></div>`;
    }).join("");
    $("nodeInspector").innerHTML = `
      <div class="item-card">
        <div class="item-top">
          <span><b>${escapeHtml(node.kind)}</b> ${node.pin ? "📌 已置顶" : ""}</span>
          <span>权重 ${node.weight} · 命中 ${node.hits} · 显著度 ${node.salience}</span>
        </div>
        <div class="item-body" style="font-size:13.5px">${escapeHtml(node.claim)}</div>
        <div class="sub-row">ID: ${escapeHtml(node.id)} · Session: ${escapeHtml(node.session || "-")}</div>
        <div class="btn-group wrap" style="margin-top:8px">
          <button class="btn-chip tiny" id="btnInspPromoteL0">⬆️ 提炼进 L0</button>
          <button class="btn-danger tiny" id="btnInspRetireNode">🗂️ 软归档此节点</button>
        </div>
      </div>
      <div style="margin-top:8px; display:flex; flex-direction:column; gap:6px">${linksHtml}</div>
    `;
    const btnProm = $("btnInspPromoteL0");
    if (btnProm) {
      btnProm.addEventListener("click", async () => {
        const edited = prompt("确认提炼进 L0 核心记忆档案的文本（可微调）：", node.claim);
        if (!edited || !edited.trim()) return;
        const cat = $("mv2AddCategory") ? $("mv2AddCategory").value : "master_profile";
        const res = await apiPost("/api/memory_v2/node/promote_l0", { id: node.id, category: cat, text: edited.trim() });
        showToast(res.ok ? "已提炼进 L0 核心记忆并自动创建快照！" : (res.error || "提炼失败"));
        if (res.ok) loadMemoryV2();
      });
    }
    const btnRet = $("btnInspRetireNode");
    if (btnRet) {
      btnRet.addEventListener("click", async () => {
        if (!confirm(`确定将这条记忆移入软归档回收箱吗？（随时可恢复）\n\n${node.claim.slice(0, 120)}`)) return;
        const res = await apiPost("/api/memory_v2/node/retire", { id: node.id, reason: "inspector_manual" });
        showToast(res.ok ? "已软归档该节点（可在归档箱随时恢复）" : (res.error || "归档失败"));
        if (res.ok) {
          gSelectedId = null;
          $("nodeInspector").innerHTML = `<div class="inspector-empty">该节点已移入归档箱。</div>`;
          loadSoulGraph();
          loadMemoryV2();
        }
      });
    }
  }

  // ==================== MEMORY V2: L0 CORE CARD + SLEEP + ARCHIVE ====================
  let mv2Data = null;

  function renderMemoryV2(ov) {
    if (!ov || !ov.ok) return;
    mv2Data = ov;
    const l0 = ov.l0 || {};
    const items = l0.items || [];
    const cats = ov.categories || [];
    const st = ov.stats || {};
    const lastSl = ov.lastSleep;
    const sleepText = lastSl
      ? `上次整理 ${lastSl.at}（清理 ${lastSl.junk_retired || 0} · 合并 ${lastSl.semantic_merged || 0}）`
      : "尚未执行 Sleep 整理";
    if ($("mv2HealthMeta")) {
      $("mv2HealthMeta").textContent = `L0 核心 ${items.length} 条 (v${l0.version || 1}) · L1 活跃 ${st.activeNodes || 0} 条 · bge-m3 向量 ${st.vectorNodes || 0}/${st.activeNodes || 0} · ${sleepText}`;
    }
    if ($("mv2RetiredCount")) {
      $("mv2RetiredCount").textContent = String(st.retiredNodes || 0);
    }

    // Snapshots dropdown
    const snapSel = $("mv2SnapshotSelect");
    if (snapSel) {
      const snaps = ov.snapshots || [];
      snapSel.innerHTML = snaps.length
        ? snaps.map((s) => `<option value="${escapeHtml(s.snapshot_id)}">v${s.version} · ${escapeHtml(s.saved_at.slice(5, 16))} (${s.item_count}条) ${escapeHtml((s.reason || "").slice(0, 14))}</option>`).join("")
        : `<option value="">暂无快照</option>`;
    }

    // Pending Sleep L0 suggestions
    const pendBox = $("mv2PendingBox");
    const pendList = ov.pendingSuggestions || [];
    if (pendBox) {
      if (!pendList.length) {
        pendBox.hidden = true;
        pendBox.innerHTML = "";
      } else {
        pendBox.hidden = false;
        const catMap = Object.fromEntries(cats.map((c) => [c.key, c.label]));
        pendBox.innerHTML = `<div style="font-weight:700;font-size:12.5px;color:#92400e">✨ 待审 L0 核心记忆建议（${pendList.length} 条，确认后才会写入）</div>` +
          pendList.map((p) => `
            <div class="mv2-pending-row">
              <div>
                <span class="pill" style="margin-right:6px">${escapeHtml(catMap[p.category] || p.category)}</span>
                <span>${escapeHtml(p.text)}</span>
                <span class="muted" style="margin-left:6px;font-size:11px">${escapeHtml(p.evidence || "")}</span>
              </div>
              <div class="btn-group" style="flex-shrink:0">
                <button class="btn-primary tiny mv2-pend-ok" data-id="${escapeHtml(p.id)}">✓ 采纳进 L0</button>
                <button class="btn-ghost tiny mv2-pend-no" data-id="${escapeHtml(p.id)}">忽略</button>
              </div>
            </div>`).join("");
        pendBox.querySelectorAll(".mv2-pend-ok").forEach((b) => {
          b.addEventListener("click", async () => {
            const res = await apiPost("/api/memory_v2/pending/resolve", { id: b.dataset.id, accept: true });
            showToast(res.ok ? "已采纳写入 L0 核心记忆！" : (res.error || "操作失败"));
            loadMemoryV2();
          });
        });
        pendBox.querySelectorAll(".mv2-pend-no").forEach((b) => {
          b.addEventListener("click", async () => {
            await apiPost("/api/memory_v2/pending/resolve", { id: b.dataset.id, accept: false });
            showToast("已忽略该建议");
            loadMemoryV2();
          });
        });
      }
    }

    // 4-category L0 cards
    const grid = $("mv2L0Grid");
    if (grid) {
      grid.innerHTML = cats.map((c) => {
        const list = items.filter((it) => it.category === c.key);
        const rowsHtml = list.length
          ? list.map((it) => `
              <div class="mv2-l0-item">
                <div class="mv2-l0-text">${escapeHtml(it.text)}</div>
                <div class="mv2-l0-actions">
                  <button class="mv2-icon-btn mv2-edit-btn" data-id="${escapeHtml(it.id)}" title="编辑">✏️</button>
                  <button class="mv2-icon-btn danger mv2-del-btn" data-id="${escapeHtml(it.id)}" title="删除">🗑️</button>
                </div>
              </div>`).join("")
          : `<div class="muted" style="font-size:12px;padding:4px 2px">暂无条目</div>`;
        return `
          <div class="mv2-cat-box">
            <div class="mv2-cat-title"><span>${escapeHtml(c.label)}</span><span class="pill">${list.length}</span></div>
            ${rowsHtml}
          </div>`;
      }).join("");

      grid.querySelectorAll(".mv2-edit-btn").forEach((b) => {
        b.addEventListener("click", async () => {
          const cur = items.find((x) => x.id === b.dataset.id);
          if (!cur) return;
          const next = prompt("编辑这条 L0 核心记忆（保存前自动生成回滚快照）：", cur.text);
          if (next == null || !next.trim() || next.trim() === cur.text) return;
          const res = await apiPost("/api/memory_v2/l0/update", { id: cur.id, text: next.trim() });
          showToast(res.ok ? "已更新 L0 核心记忆并实时生效" : (res.error || "更新失败"));
          if (res.ok) loadMemoryV2();
        });
      });
      grid.querySelectorAll(".mv2-del-btn").forEach((b) => {
        b.addEventListener("click", async () => {
          const cur = items.find((x) => x.id === b.dataset.id);
          if (!cur) return;
          if (!confirm(`确定删除这条 L0 核心记忆吗？（会自动保留快照随时可回滚）\n\n${cur.text}`)) return;
          const res = await apiPost("/api/memory_v2/l0/delete", { id: cur.id });
          showToast(res.ok ? "已删除并生成回滚快照" : (res.error || "删除失败"));
          if (res.ok) loadMemoryV2();
        });
      });
    }
  }

  async function loadMemoryV2() {
    try {
      const ov = await apiGet("/api/memory_v2/overview");
      renderMemoryV2(ov);
    } catch (e) {
      if ($("mv2HealthMeta")) $("mv2HealthMeta").textContent = "加载 Memory V2 失败";
    }
  }

  async function loadRetiredArchive() {
    const box = $("mv2ArchiveList");
    if (!box) return;
    box.innerHTML = `<div class="inspector-empty">正在读取软归档列表...</div>`;
    const res = await apiGet("/api/memory_v2/retired?limit=150");
    const items = (res && res.items) || [];
    if (!items.length) {
      box.innerHTML = `<div class="inspector-empty">归档箱为空。</div>`;
      return;
    }
    box.innerHTML = items.map((it) => `
      <div class="item-card" style="display:flex;align-items:center;justify-content:space-between;gap:10px">
        <div style="flex:1;min-width:0">
          <div class="item-top"><span><b>[${escapeHtml(it.kind)}]</b> <span class="mono-dim">${escapeHtml(it.id.slice(0, 12))}</span></span><span>原命中 ${it.hits}</span></div>
          <div class="item-body">${escapeHtml(it.claim)}</div>
        </div>
        <button class="btn-chip tiny mv2-restore-btn" data-id="${escapeHtml(it.id)}" style="flex-shrink:0">↩ 恢复</button>
      </div>`).join("");
    box.querySelectorAll(".mv2-restore-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        const r = await apiPost("/api/memory_v2/node/restore", { id: b.dataset.id });
        showToast(r.ok ? "已从归档箱恢复回 L1 记忆库！" : (r.error || "恢复失败"));
        if (r.ok) {
          loadRetiredArchive();
          loadMemoryV2();
          loadSoulGraph();
        }
      });
    });
  }

  if ($("btnMv2Add")) {
    $("btnMv2Add").addEventListener("click", async () => {
      const txt = ($("mv2AddInput").value || "").trim();
      const cat = $("mv2AddCategory").value;
      if (!txt) { showToast("请先输入 L0 核心记忆内容"); return; }
      const res = await apiPost("/api/memory_v2/l0/add", { category: cat, text: txt });
      if (res.ok) {
        $("mv2AddInput").value = "";
        showToast("已写入 L0 核心记忆档案（自动保存回滚快照，立即可用）");
        loadMemoryV2();
      } else {
        showToast(res.error || "写入失败");
      }
    });
    $("mv2AddInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnMv2Add").click(); });
  }

  if ($("btnMv2Rollback")) {
    $("btnMv2Rollback").addEventListener("click", async () => {
      const sid = $("mv2SnapshotSelect") ? $("mv2SnapshotSelect").value : "";
      if (!sid) { showToast("没有可回滚的快照"); return; }
      if (!confirm(`确定一键回滚 L0 核心记忆档案至快照「${sid}」吗？（当前版本也会自动备份）`)) return;
      const res = await apiPost("/api/memory_v2/l0/rollback", { snapshot_id: sid });
      showToast(res.ok ? `已回滚至 ${sid}！` : (res.error || "回滚失败"));
      if (res.ok) loadMemoryV2();
    });
  }

  if ($("btnMv2ToggleArchive")) {
    $("btnMv2ToggleArchive").addEventListener("click", () => {
      const dr = $("mv2ArchiveDrawer");
      if (!dr) return;
      dr.hidden = !dr.hidden;
      if (!dr.hidden) loadRetiredArchive();
    });
  }
  if ($("btnMv2CloseArchive")) {
    $("btnMv2CloseArchive").addEventListener("click", () => { $("mv2ArchiveDrawer").hidden = true; });
  }

  async function triggerSleepConsolidation(useLlm, btnEl) {
    const old = btnEl.textContent;
    btnEl.disabled = true;
    btnEl.textContent = useLlm ? "深度整理中..." : "整理中...";
    try {
      const res = await apiPost("/api/memory_v2/sleep_run", { use_llm: useLlm });
      if (res && res.ok) {
        const rep = res.report || {};
        if (res.overview) renderMemoryV2(res.overview);
        else loadMemoryV2();
        loadSoulGraph();
        showToast(`Sleep 整理完成 (${rep.elapsed_sec || 0}s)：归档脏节点 ${rep.junk_retired || 0} · 语义合并 ${rep.semantic_merged || 0} · 向量 ${rep.vectors_total || 0}/${rep.active_total || 0}`);
      } else {
        showToast((res && res.error) || "Sleep 整理失败");
      }
    } finally {
      btnEl.disabled = false;
      btnEl.textContent = old;
    }
  }
  if ($("btnMv2SleepFast")) {
    $("btnMv2SleepFast").addEventListener("click", () => triggerSleepConsolidation(false, $("btnMv2SleepFast")));
  }
  if ($("btnMv2SleepLlm")) {
    $("btnMv2SleepLlm").addEventListener("click", () => triggerSleepConsolidation(true, $("btnMv2SleepLlm")));
  }

  document.querySelectorAll("[data-kind]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-kind]").forEach((b) => b.classList.remove("active-filter"));
      btn.classList.add("active-filter");
      gKindFilter = btn.dataset.kind;
      drawGraph();
    });
  });
  $("chkSubgraphOnly").addEventListener("change", () => { fitGraphView(); });
  $("btnFitGraph").addEventListener("click", fitGraphView);
  $("btnSearchSoul").addEventListener("click", loadSoulGraph);
  $("soulSearchInput").addEventListener("keydown", (e) => { if (e.key === "Enter") loadSoulGraph(); });
  $("btnResetSoulGraph").addEventListener("click", () => {
    $("soulSearchInput").value = "";
    $("chkPinnedOnly").checked = false;
    $("chkSubgraphOnly").checked = false;
    gSelectedId = null;
    gKindFilter = "all";
    document.querySelectorAll("[data-kind]").forEach((b) => b.classList.toggle("active-filter", b.dataset.kind === "all"));
    loadSoulGraph();
  });

  // Lab Watch Bilibili & Test Chat
  $("btnLabWatchBili").addEventListener("click", async () => {
    const bv = $("labBiliInput").value.trim();
    if (!bv) { showToast("请先输入 B 站 BV 号或链接"); return; }
    const res = await triggerStimulusBtn("bili_watch", $("btnLabWatchBili"), "看片学习中...", { bvid: bv });
    if (res && res.ok) {
      const v = res.video || {};
      const el = document.createElement("div");
      el.className = "item-card watch-card";
      el.innerHTML = `
        <div class="item-top">
          <span><b>🎬 B站看片学习：${escapeHtml(v.title || bv)}</b></span>
          <span class="pill">${escapeHtml(v.bvid || "")} · UP: ${escapeHtml(v.owner || "-")}</span>
        </div>
        <div class="item-body">💭 观后感：${escapeHtml(res.result?.note?.inner_note || "")}</div>
        <div class="sub-row">🧠 已存入 dsh-soul 记忆：${escapeHtml(res.learned || "")}</div>
      `;
      $("labResultsFeed").prepend(el);
    }
  });

  async function sendLabTest(dryRun) {
    const text = $("labInputText").value.trim();
    if (!text) return;
    const modeVal = $("labMsgType").value;
    const payload = {
      text,
      dryRun,
      msgType: modeVal === "private" ? "private" : "group",
      isMaster: modeVal === "private" || modeVal === "group_master",
      isBot: modeVal === "group_bot",
    };
    const btn = dryRun ? $("btnLabDryRun") : $("btnLabSend");
    const oldTxt = btn.textContent;
    btn.disabled = true;
    btn.textContent = dryRun ? "评分中..." : "思考生成中...";
    try {
      const res = await apiPost("/api/control/test_chat", payload);
      renderLabEntry(res, text);
    } finally {
      btn.disabled = false;
      btn.textContent = oldTxt;
    }
  }

  function renderLabEntry(res, userTxt) {
    const t = res.tier || {};
    const memesHtml = (res.memeUrls || []).map((u) => `<img src="${escapeHtml(safeHttpUrl(u))}" style="max-height:90px;border-radius:8px;margin-top:6px" />`).join(" ");
    const el = document.createElement("div");
    el.className = "item-card";
    el.innerHTML = `
      <div class="item-top">
        <span><b>输入：</b>${escapeHtml(userTxt)}</span>
        <span class="pill">档位: ${escapeHtml(t.tier || "-")} · 兴趣 ${Number(t.interest || 0).toFixed(2)} ${res.elapsed ? `· ${res.elapsed}s` : ""}</span>
      </div>
      <div class="sub-row">原因：${escapeHtml(t.reason || "")}</div>
      ${t.instruction ? `<div class="thinking-box" style="margin-top:4px;font-size:11.5px">注入档位指令：\n${escapeHtml(t.instruction)}</div>` : ""}
      ${res.thinking ? `<div class="thinking-box">💭 Thinking：\n${escapeHtml(res.thinking)}</div>` : ""}
      ${res.reply || memesHtml ? `<div class="reply-box">🐋 小汐回复：${escapeHtml(res.reply || "")}</div>${memesHtml}` : ""}
    `;
    $("labResultsFeed").prepend(el);
  }

  $("btnLabDryRun").addEventListener("click", () => sendLabTest(true));
  $("btnLabSend").addEventListener("click", () => sendLabTest(false));
  $("labInputText").addEventListener("keydown", (e) => { if (e.key === "Enter") sendLabTest(false); });
  document.querySelectorAll(".lab-preset").forEach((b) => {
    b.addEventListener("click", () => { $("labInputText").value = b.dataset.msg; sendLabTest(true); });
  });
  $("btnResetWebChat").addEventListener("click", async () => {
    await apiPost("/api/control/reset_session", { target: "web" });
    $("labResultsFeed").innerHTML = "";
    showToast("已重置网页试聊会话");
  });

  // ==================== MEMES V2 + LIVE ANIMATED STUDIO ====================
  let memeSourceFilter = "all";
  let memeShowLimit = 60;
  let memeSemanticHits = null;
  let memeEditingId = null;
  let studioTplKey = "sign";
  const STUDIO_DEFAULTS = {
    sign: { text: "老大快去睡觉", placeholder: "输入举牌台词（≤32字，如：老大快去睡觉）..." },
    think: { text: "大白饭", placeholder: "输入在想的内容（≤18字，如：大白饭、抽卡欧气）..." },
    scroll: { text: "今天不许熬夜摸鱼", placeholder: "输入卷轴文字（≤36字，支持长吐槽）..." },
    couplet_top: { text: "大肥鱼干饭", placeholder: "输入竖排上联（4~8字效果最好）..." },
    couplet_bottom: { text: "越吃越圆润", placeholder: "输入竖排下联（4~8字效果最好）..." },
    hug: { text: "100000001", placeholder: "输入要抱的 QQ 号（默认抱主人头像 100000001）..." },
  };
  const STUDIO_LABELS = {
    sign: "举牌", think: "想", scroll: "卷轴", couplet_top: "上联", couplet_bottom: "下联", hug: "抱",
  };

  function updateMemeStatsUI(stats) {
    if (!stats) return;
    if ($("memeCenterMeta")) {
      $("memeCenterMeta").textContent = `共 ${stats.total} 张纯大肥鱼（原版 ${stats.builtin} + 萌动图 ${stats.nekowhale} + 梗鲸 ${stats.aigengtu || 0}[已缓存${stats.cachedAigengtu || 0}]）· bge-m3 向量 ${stats.vectors}/${stats.total} · ${stats.templates || 6} 套配字动画`;
    }
    if ($("mCntAll")) $("mCntAll").textContent = String(stats.total || 0);
    if ($("mCntBuiltin")) $("mCntBuiltin").textContent = String(stats.builtin || 0);
    if ($("mCntNeko")) $("mCntNeko").textContent = String(stats.nekowhale || 0);
    if ($("mCntAigengtu")) $("mCntAigengtu").textContent = String(stats.aigengtu || 0);
    if ($("mCntDis")) $("mCntDis").textContent = String(stats.disabled || 0);
  }

  async function loadMemes() {
    const res = await apiGet("/api/memes");
    allMemes = res.memes || [];
    updateMemeStatsUI(res.stats);
    renderMemesGrid();
  }

  function renderMemesGrid() {
    const q = ($("memeFilterInput") ? $("memeFilterInput").value : "").trim().toLowerCase();
    let list;
    if (memeSemanticHits) {
      list = memeSemanticHits;
    } else {
      list = allMemes.filter((m) => {
        if (memeSourceFilter === "builtin" && m.source !== "builtin") return false;
        if (memeSourceFilter === "nekowhale" && m.source !== "nekowhale") return false;
        if (memeSourceFilter === "aigengtu" && m.source !== "aigengtu") return false;
        if (memeSourceFilter === "disabled" && m.enabled !== false) return false;
        if (!q) return true;
        return (
          String(m.desc || "").toLowerCase().includes(q) ||
          String(m.use || "").toLowerCase().includes(q) ||
          String(m.caption || "").toLowerCase().includes(q) ||
          String(m.emotion || "").toLowerCase().includes(q) ||
          (m.scenarios || []).join(" ").toLowerCase().includes(q) ||
          String(m.filename || "").toLowerCase().includes(q)
        );
      });
    }
    const visible = memeSemanticHits ? list : list.slice(0, memeShowLimit);
    $("memesGrid").innerHTML = visible.length
      ? visible.map((m) => {
          const isDis = m.enabled === false;
          const badge = m.score != null
            ? `<span class="meme-badge score">${Number(m.score).toFixed(2)}</span>`
            : (isDis ? `<span class="meme-badge off">已禁用</span>` : (m.sent_count > 0 ? `<span class="meme-badge heat">×${m.sent_count}</span>` : ""));
          const imgSrc = safeHttpUrl(m.thumbUrl || m.url);
          return `
            <div class="meme-card ${isDis ? "is-disabled" : ""}" onclick="window._openMeme('${escapeHtml(escapeJsStr(m.id))}')">
              ${badge}
              <img src="${escapeHtml(imgSrc)}" alt="${escapeHtml(m.filename)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='/memes/04.gif';" />
              <div class="m-desc" title="${escapeHtml(m.desc)}">${escapeHtml(m.desc)}</div>
            </div>`;
        }).join("")
      : `<div class="inspector-empty" style="grid-column:1/-1">没有匹配的大肥鱼表情包，试试换个词或点「🧠 语义试搜」。</div>`;

    const moreWrap = $("memeLoadMoreWrap");
    if (moreWrap) {
      const rem = list.length - visible.length;
      moreWrap.hidden = Boolean(memeSemanticHits) || rem <= 0;
      if ($("btnMemeLoadMore") && rem > 0) {
        $("btnMemeLoadMore").textContent = `加载更多（还剩 ${rem} 张）`;
      }
    }
  }

  async function runMemeSemanticSearch() {
    const q = ($("memeFilterInput") ? $("memeFilterInput").value : "").trim();
    if (!q) {
      memeSemanticHits = null;
      if ($("memeSearchNotice")) $("memeSearchNotice").hidden = true;
      renderMemesGrid();
      return;
    }
    const btn = $("btnMemeSemanticSearch");
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = "检索中...";
    try {
      const res = await apiGet(`/api/memes/search?q=${encodeURIComponent(q)}&top_k=18`);
      if (res && res.ok) {
        memeSemanticHits = res.hits || [];
        if ($("memeSearchNotice")) {
          $("memeSearchNotice").hidden = false;
          $("memeSearchNotice").textContent = `🧠 bge-m3 语义检索「${q}」命中 ${memeSemanticHits.length} 张（耗时 ${res.elapsed_ms}ms，右上角为语义融合得分）`;
        }
        renderMemesGrid();
      }
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  if ($("btnMemeSemanticSearch")) {
    $("btnMemeSemanticSearch").addEventListener("click", runMemeSemanticSearch);
  }
  if ($("btnMemeClearSearch")) {
    $("btnMemeClearSearch").addEventListener("click", () => {
      if ($("memeFilterInput")) $("memeFilterInput").value = "";
      memeSemanticHits = null;
      memeShowLimit = 60;
      if ($("memeSearchNotice")) $("memeSearchNotice").hidden = true;
      renderMemesGrid();
    });
  }
  if ($("btnMemeLoadMore")) {
    $("btnMemeLoadMore").addEventListener("click", () => {
      memeShowLimit += 80;
      renderMemesGrid();
    });
  }
  document.querySelectorAll(".meme-src-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      memeSourceFilter = btn.dataset.msrc || "all";
      memeSemanticHits = null;
      memeShowLimit = 60;
      if ($("memeSearchNotice")) $("memeSearchNotice").hidden = true;
      document.querySelectorAll(".meme-src-pill").forEach((b) => b.classList.toggle("active", b === btn));
      renderMemesGrid();
    });
  });

  // Live Animated GIF Studio
  document.querySelectorAll(".studio-tpl-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      studioTplKey = btn.dataset.tpl || "sign";
      document.querySelectorAll(".studio-tpl-pill").forEach((b) => b.classList.toggle("active", b === btn));
      const spec = STUDIO_DEFAULTS[studioTplKey] || STUDIO_DEFAULTS.sign;
      if ($("studioTextInput")) {
        $("studioTextInput").placeholder = spec.placeholder;
        $("studioTextInput").value = spec.text;
      }
    });
  });

  async function renderStudioGif() {
    const btn = $("btnStudioRender");
    const txt = ($("studioTextInput") ? $("studioTextInput").value : "").trim();
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = "渲染GIF中...";
    try {
      const payload = { template: studioTplKey, text: txt };
      if (studioTplKey === "hug") {
        const uin = txt.replace(/\D+/g, "");
        if (uin.length >= 5) payload.avatar_uin = uin;
      }
      const res = await apiPost("/api/memes/render_template", payload);
      if (res && res.ok && res.url) {
        $("studioPreviewBox").hidden = false;
        $("studioPreviewImg").src = `${res.url}?t=${Date.now()}`;
        const lbl = STUDIO_LABELS[res.template] || res.label || res.template;
        $("studioPreviewHint").textContent = `✅ ${lbl}动图已生成${res.cached ? "（缓存命中）" : `（耗时 ${res.elapsed_ms}ms）`}`;
        $("studioPreviewTag").textContent = `[MEME_TEXT: ${lbl}|${res.text}]`;
        if ($("studioElapsedBadge")) {
          $("studioElapsedBadge").textContent = res.cached ? "缓存 0ms" : `${res.elapsed_ms}ms`;
        }
      } else {
        showToast((res && res.error) || "动图渲染失败");
      }
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }
  if ($("btnStudioRender")) $("btnStudioRender").addEventListener("click", renderStudioGif);
  if ($("studioTextInput")) $("studioTextInput").addEventListener("keydown", (e) => { if (e.key === "Enter") renderStudioGif(); });

  if ($("btnSyncAigengtu")) {
    $("btnSyncAigengtu").addEventListener("click", async () => {
      const btn = $("btnSyncAigengtu");
      const old = btn.textContent;
      btn.disabled = true;
      btn.textContent = "礼貌同步中...";
      try {
        const res = await apiPost("/api/memes/sync_aigengtu", {});
        if (res && res.ok) {
          await loadMemes();
          showToast(`已同步梗鲸纯大肥鱼梗图 ${res.sync?.count || 0} 张，总曲库 ${res.total || 0} 张（新增向量 ${res.vectors?.embedded || 0}）`);
        } else {
          showToast((res && res.error) || "同步梗鲸索引失败");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = old;
      }
    });
  }

  window._openMeme = (id) => {
    const m = allMemes.find((x) => x.id === id) || (memeSemanticHits || []).find((x) => x.id === id);
    if (!m) return;
    memeEditingId = m.id;
    $("modalImg").referrerPolicy = "no-referrer";
    $("modalImg").src = m.url;
    $("modalTitle").textContent = `${m.id} (${m.filename})`;
    if ($("modalMetaLine")) {
      const srcTxt = m.source === "builtin" ? "原版专属" : (m.source === "nekowhale" ? "云大人萌动图" : (m.source === "aigengtu" ? "梗鲸大肥鱼梗图" : "自定义"));
      const safePageUrl = m.pageUrl ? safeHttpUrl(m.pageUrl) : "";
      const pageLink = (safePageUrl && safePageUrl !== "#") ? ` · <a href="${escapeHtml(safePageUrl)}" target="_blank" rel="noopener noreferrer">梗鲸原页 ↗</a>` : "";
      $("modalMetaLine").innerHTML = `来源：${escapeHtml(srcTxt)} · 情绪：${escapeHtml(m.emotion || "日常")} · 累计发送 ${m.sent_count || 0} 次${pageLink}`;
    }
    if ($("modalEnabledChk")) $("modalEnabledChk").checked = m.enabled !== false;
    if ($("modalDescInput")) $("modalDescInput").value = m.desc || "";
    if ($("modalTagsInput")) $("modalTagsInput").value = (m.scenarios || []).join(", ");
    $("modalTags").innerHTML = (m.scenarios || []).map((s) => `<span class="tag-chip">${escapeHtml(s)}</span>`).join("");
    $("memeModal").hidden = false;
  };
  if ($("btnSaveMemeEdit")) {
    $("btnSaveMemeEdit").addEventListener("click", async () => {
      if (!memeEditingId) return;
      const res = await apiPost("/api/memes/update", {
        id: memeEditingId,
        enabled: $("modalEnabledChk").checked,
        desc: $("modalDescInput").value.trim(),
        scenarios: $("modalTagsInput").value.trim(),
      });
      if (res && res.ok && res.meme) {
        const idx = allMemes.findIndex((x) => x.id === memeEditingId);
        if (idx >= 0) allMemes[idx] = res.meme;
        updateMemeStatsUI(res.stats);
        renderMemesGrid();
        $("memeModal").hidden = true;
        showToast(res.meme.enabled ? "已保存表情包设置" : "已禁用该表情包，小汐不会再选用");
      } else {
        showToast((res && res.error) || "保存失败");
      }
    });
  }
  $("btnCloseModal").addEventListener("click", () => { $("memeModal").hidden = true; });
  $("memeModal").addEventListener("click", (e) => { if (e.target.id === "memeModal") $("memeModal").hidden = true; });
  $("memeFilterInput").addEventListener("input", () => {
    memeSemanticHits = null;
    memeShowLimit = 60;
    if ($("memeSearchNotice")) $("memeSearchNotice").hidden = true;
    renderMemesGrid();
  });
  $("memeFilterInput").addEventListener("keydown", (e) => { if (e.key === "Enter") runMemeSemanticSearch(); });

  // Sanctuary
  async function loadSanctuary() {
    const res = await apiGet("/api/sanctuary");
    if (!res || !res.ok) return;
    const hash = JSON.stringify(res);
    if (hash === cacheHashes.sanctuary) return;
    cacheHashes.sanctuary = hash;

    const diaries = res.diaries || [];
    const reflections = res.reflections || [];
    const doodles = res.doodles || [];
    const gh = res.github || [];
    const toys = res.toys || [];
    $("navSanctuaryBadge").textContent = String(diaries.length + reflections.length + doodles.length + toys.length);

    $("diaryCountBadge").textContent = `${diaries.length} 篇${reflections.length ? ` · ${reflections.length} 周报` : ""}`;
    const wrHtml = reflections.map((wr) => `
      <div class="item-card" style="border-left:3px solid var(--purple)">
        <div class="item-top">
          <span><b>🪞 ${escapeHtml(wr.title || "本周自省")}</b> · ${escapeHtml(wr.date || "")}</span>
          <span class="pill" style="background:#f3e8ff;color:#6d28d9">周回顾</span>
        </div>
        <div class="item-body" style="white-space:pre-wrap">${escapeHtml(wr.summary || "")}</div>
        ${wr.growth_note ? `<div class="sub-row">🌱 ${escapeHtml(wr.growth_note)}</div>` : ""}
        ${(wr.master_topics || []).length ? `<div class="sub-row">💬 共同话题：${wr.master_topics.map((t) => escapeHtml(t)).join(" · ")}</div>` : ""}
      </div>`).join("");
    const diaryHtml = diaries.map((d) => `
      <div class="item-card">
        <div class="item-top">
          <span><b>📖 ${escapeHtml(d.title || d.date)}</b> · ${escapeHtml(d.date || "")}</span>
          <span class="pill">${escapeHtml(d.mood || "平静")}</span>
        </div>
        ${d.doodle_svg ? `<div class="diary-media-box"><div class="diary-doodle-thumb">${renderDoodleSvgImg(d.doodle_svg, d.doodle_title || "涂鸦")}</div><span class="sub-row">🎨 ${escapeHtml(d.doodle_title || "今日随手画")}</span></div>` : ""}
        ${!d.doodle_svg && d.photo_url ? `<div class="diary-media-box"><img class="diary-photo-img" src="${escapeHtml(safeHttpUrl(d.photo_url))}" alt="鱼鱼窝今日留影" loading="lazy" /></div>` : ""}
        <div class="item-body" style="white-space:pre-wrap">${escapeHtml(d.content || "")}</div>
        ${d.bili_ref && d.bili_ref.title ? `<div class="sub-row">📺 今日看过：<a href="${escapeHtml(safeHttpUrl(d.bili_ref.url || ""))}" target="_blank" rel="noopener noreferrer">${escapeHtml(d.bili_ref.title)}</a></div>` : ""}
        ${(d.highlights || []).length ? `<div class="sub-row">✨ ${(d.highlights || []).map((h) => escapeHtml(h)).join(" · ")}</div>` : ""}
      </div>`).join("");
    $("diaryList").innerHTML = (wrHtml || diaryHtml)
      ? (wrHtml + diaryHtml)
      : `<div class="inspector-empty">还没有写睡前日记或周回顾，可点上方按钮体验。</div>`;

    $("ghCountBadge").textContent = `${gh.length} 个项目`;
    $("githubRadarList").innerHTML = gh.length
      ? gh.map((g) => {
          const gUrl = safeHttpUrl(g.url || `https://github.com/${g.full_name || ""}`);
          return `
        <div class="item-card">
          <div class="item-top">
            <span><a class="gh-inline-link" href="${escapeHtml(gUrl)}" target="_blank" rel="noopener noreferrer"><b>🐙 ${escapeHtml(g.full_name)} ↗</b></a> · ★${g.stars || 0}</span>
            <span class="pill">${escapeHtml(g.bucket || "AI前沿")} · 冲动 ${Math.round((g.share_urge || 0) * 100)}%</span>
          </div>
          <div class="sub-row">${escapeHtml(g.summary || "")}</div>
          <div class="item-body">💡 ${escapeHtml(g.takeaway || "")}</div>
        </div>`;
        }).join("")
      : `<div class="inspector-empty">暂无 GitHub 只读浏览记录，可点上方「只读逛GitHub」测试。</div>`;

    $("doodleCountBadge").textContent = `${doodles.length} 张`;
    $("doodleGrid").innerHTML = doodles.length
      ? doodles.map((d) => `
        <div class="doodle-card">
          <div class="doodle-svg-box">${renderDoodleSvgImg(d.svg, d.title || "涂鸦")}</div>
          <div style="font-size:12px;font-weight:700">${escapeHtml(d.title)} <span style="font-weight:400;color:var(--text-dim)">${escapeHtml(d.time)}</span></div>
          <div class="sub-row">${escapeHtml(d.caption)}</div>
        </div>`).join("")
      : `<div class="inspector-empty" style="grid-column:1/-1">涂鸦墙还是空的，点击上方「画随手涂鸦」让小汐画一张。</div>`;

    const friends = res.friends || [];
    $("friendCardsList").innerHTML = friends.map((f) => `
      <div class="item-card">
        <div class="item-top">
          <span><b>${f.key === "master" ? "💗" : "🐟"} ${escapeHtml(f.name || f.key)}</b> · ${escapeHtml(f.role || "")}</span>
          <span class="pill">${escapeHtml(f.time || "常驻")}</span>
        </div>
        <div class="item-body">${escapeHtml(f.impression || "")}</div>
        <div class="sub-row">${escapeHtml(f.bond_note || "")}</div>
      </div>`).join("");

    $("toyCountBadge").textContent = `${toys.length} 件`;
    $("toysList").innerHTML = toys.length
      ? toys.map((t) => `
        <div class="item-card">
          <div class="item-top">
            <span><b>🧰 ${escapeHtml(t.name)}</b> (${escapeHtml(t.kind)})</span>
            <span class="pill">${escapeHtml(t.time)}</span>
          </div>
          <div class="sub-row">${escapeHtml(t.summary || "")}</div>
          <pre class="code-preview">${escapeHtml(t.preview || "")}</pre>
        </div>`).join("")
      : `<div class="inspector-empty">灵感工坊暂无作品，点上方「写沙盒作品」试着写一个小玩具。</div>`;
  }

  document.querySelectorAll(".btn-act").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.dataset.act;
      const old = btn.textContent;
      btn.disabled = true;
      btn.textContent = "执行中...";
      try {
        const res = await apiPost("/api/control/trigger_activity", { kind: act });
        cacheHashes.sanctuary = "";
        cacheHashes.mindNotes = "";
        cacheHashes.ticks = "";
        await loadSanctuary();
        await refreshAll();
        showToast(res.ok ? `完成：${res.summary || (res.discovery && res.discovery.full_name) || act}` : (res.error || "执行未产出结果"));
      } finally {
        btn.disabled = false;
        btn.textContent = old;
      }
    });
  });

  let refreshInFlight = false;
  async function refreshAll(force = false) {
    if (!force && document.hidden) return;
    if (refreshInFlight) return;
    refreshInFlight = true;
    try {
      const ov = await apiGet("/api/overview");
      if (ov && ov.ok) renderOverview(ov);
      if (activeTab === "overview") await loadLogs();
      if (activeTab === "bili") await loadBiliHistory();
      if (activeTab === "github") await loadGithubCollection();
      if (activeTab === "sanctuary") await loadSanctuary();
      if (activeTab === "mind") { await loadUsageStats(); await loadThinking(); await loadLogs(); }
    } catch (e) {
      $("syncIndicator").textContent = "等待后端连接...";
    } finally {
      refreshInFlight = false;
    }
  }

  $("btnRefreshNow").addEventListener("click", () => {
    cacheHashes.bili = "";
    cacheHashes.github = "";
    cacheHashes.sanctuary = "";
    refreshAll(true);
  });

  initGraphEvents();
  if (window.XiaoXiCabin) window.XiaoXiCabin.init();
  try {
    const _qp = new URLSearchParams(window.location.search);
    const _emb = _qp.get("embed");
    const _tab = _emb || _qp.get("tab");
    if (_emb) document.body.classList.add("embed-mode");
    if (_tab && document.getElementById(`tab-${_tab}`)) {
      switchTab(_tab);
    }
  } catch { /* ignore */ }
  refreshAll(true);
  loadSanctuary();
  loadMemes();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshAll(false);
  });
  setInterval(() => refreshAll(false), 1800);
})();
