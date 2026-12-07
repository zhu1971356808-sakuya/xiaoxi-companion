/* =====================================================================
   汐光工作室 v2 — 外壳交互 / 作品库 / 灯箱 / 创作 / ComfyUI / 云端算力
   与 app.js（旧页面逻辑）并存：app.js 负责旧面板数据，本文件负责新页面与外壳。
   ===================================================================== */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const qsa = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  const safeHttpUrl = (u) => {
    const raw = String(u ?? "").trim();
    if (!raw) return "#";
    if (raw.startsWith("/") && !raw.startsWith("//")) return raw;
    try {
      const parsed = new URL(raw, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return raw;
    } catch {}
    return "#";
  };
  const toast = (msg) => (window._xiaoxiToast ? window._xiaoxiToast(msg) : console.log(msg));
  const LS = {
    get: (k, d) => { try { const v = localStorage.getItem("xx2." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set: (k, v) => { try { localStorage.setItem("xx2." + k, JSON.stringify(v)); } catch {} },
  };
  async function api(url, payload, method) {
    const opt = payload !== undefined || method === "POST"
      ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}) }
      : {};
    const r = await fetch(url, opt);
    let data = {};
    try { data = await r.json(); } catch { data = { ok: false, error: `HTTP ${r.status}` }; }
    if (r.status === 401 && data.auth_required) {
      setTimeout(() => location.reload(), 120);
    }
    if (!r.ok && data.ok === undefined) data.ok = false;
    return data;
  }
  const fmtBytes = (n) => { n = Number(n || 0); if (n > 1e9) return (n / 1e9).toFixed(2) + " GB"; if (n > 1e6) return (n / 1e6).toFixed(1) + " MB"; if (n > 1e3) return (n / 1e3).toFixed(0) + " KB"; return n + " B"; };
  const fmtSec = (s) => { s = Number(s || 0); if (!s) return "--"; if (s < 60) return s.toFixed(1).replace(/\.0$/, "") + " 秒"; const m = Math.floor(s / 60); return `${m} 分 ${Math.round(s % 60)} 秒`; };
  const fmtUptime = (s) => { s = Number(s || 0); if (!s) return "--"; const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h ? `${h} 小时 ${m} 分` : `${m} 分钟`; };
  const fmtClock = (s) => { s = Math.max(0, Math.round(Number(s || 0))); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

  async function copyText(text, btn) {
    try {
      await navigator.clipboard.writeText(String(text ?? ""));
    } catch {
      const ta = document.createElement("textarea");
      ta.value = String(text ?? ""); document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch {}
      ta.remove();
    }
    if (btn) {
      const old = btn.innerHTML;
      btn.classList.add("done");
      btn.innerHTML = "✓ 已复制";
      setTimeout(() => { btn.classList.remove("done"); btn.innerHTML = old; }, 1400);
    } else {
      toast("已复制到剪贴板");
    }
  }

  /* =================================================================== 外壳 */
  const CRUMBS = {
    home: ["总览", "首页"], world: ["漫游", "汐光小镇 · 2D长卷"],
    overview: ["小汐的日常", "内心剧场"], cabin: ["小汐的日常", "鱼鱼窝 · 桌宠"],
    phone: ["小汐的日常", "小汐的手机"],
    sanctuary: ["小汐的日常", "独处手账"], qzone: ["小汐的日常", "QQ 空间"], tieba: ["小汐的日常", "百度贴吧 · 主脑互通"], bili: ["小汐的日常", "B站观影"], bililife: ["小汐的日常", "B站放养 · 偷看台"], agychat: ["小汐的日常", "小汐 ↔ agy 姐姐专线"], github: ["小汐的日常", "GitHub 收集"], plugins: ["小汐的日常", "插件库实时镜像"],
    gallery: ["创作工坊", "画廊 · 生图"], selfiestudio: ["创作工坊", "自拍工作室"], video: ["创作工坊", "影像 · 生视频"], comfy: ["创作工坊", "ComfyUI 工作台"],
    studio: ["创作工坊", "云端算力"], mind: ["心智", "思维与日志"], memory: ["心智", "记忆图谱"],
    prefs: ["调校", "节律调参"], lab: ["调校", "试聊 · 表情"],
  };
  let currentTab = "home";
  const shell = $("appShell");

  function setDrawerOpen(open) {
    shell.classList.toggle("rail-open", !!open);
    document.body.classList.toggle("drawer-open", !!open);
    const moreBtn = $("btnMobileMore");
    if (moreBtn) moreBtn.classList.toggle("active", !!open);
  }

  function syncMobileTabbar(tab) {
    const bar = $("mobileTabbar");
    if (!bar) return;
    let matched = false;
    qsa(".mt-btn[data-goto]", bar).forEach((b) => {
      const on = b.dataset.goto === tab;
      b.classList.toggle("active", on);
      if (on) matched = true;
    });
    const moreBtn = $("btnMobileMore");
    if (moreBtn) moreBtn.classList.toggle("active", !matched || shell.classList.contains("rail-open"));
  }

  function goto(tab) {
    if (!CRUMBS[tab]) return;
    if (typeof window._xiaoxiSwitchTab === "function") window._xiaoxiSwitchTab(tab);
    else {
      qsa(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
      qsa(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    }
    setDrawerOpen(false);
  }
  window._xx2goto = goto;

  const WorldTab = {
    enter() {
      const f = $("worldStageFrame");
      if (!f) return;
      const target = f.dataset.src || "/world?in_shell=1";
      if (!f.getAttribute("src")) {
        f.src = target;
      } else {
        try { f.contentWindow && f.contentWindow.postMessage({ type: "tidelight-active", active: true }, window.location.origin); } catch {}
      }
    },
    leave() {
      const f = $("worldStageFrame");
      if (!f || !f.getAttribute("src")) return;
      try { f.contentWindow && f.contentWindow.postMessage({ type: "tidelight-active", active: false }, window.location.origin); } catch {}
    },
  };
  window.addEventListener("message", (e) => {
    if (e.origin !== window.location.origin) return;
    const d = e && e.data;
    if (!d || typeof d !== "object") return;
    if (d.type === "tidelight-goto-tab" && d.tab && CRUMBS[d.tab]) {
      goto(d.tab);
    }
  });

  function onTabChanged(tab) {
    if (tab === currentTab) { syncMobileTabbar(tab); return; }
    const prev = currentTab;
    currentTab = tab;
    const [g, p] = CRUMBS[tab] || ["", tab];
    $("crumbGroup").textContent = g;
    $("crumbPage").textContent = p;
    document.title = `${p} · 汐光工作室`;
    syncMobileTabbar(tab);
    setDrawerOpen(false);
    try { history.replaceState(null, "", `#${tab}`); } catch {}
    window.scrollTo({ top: 0, behavior: "instant" in window ? "instant" : "auto" });
    if (prev === "comfy") Comfy.leave();
    if (prev === "world") WorldTab.leave();
    if (prev === "bililife") BiliLife.leave();
    if (prev === "agychat") AgyChat.leave();
    if (prev === "selfiestudio") SelfieStudio.leave();
    if (prev === "plugins" && window.PluginMirror) window.PluginMirror.leave();
    if (prev === "tieba" && window.TiebaPanel) window.TiebaPanel.leave();
    if (tab === "world") WorldTab.enter();
    if (tab === "home") Home.refresh();
    if (tab === "phone") Phone.refresh(true);
    if (tab === "qzone") QZone.refresh(true);
    if (tab === "tieba" && window.TiebaPanel) window.TiebaPanel.enter();
    if (tab === "bililife") BiliLife.enter();
    if (tab === "agychat") AgyChat.enter();
    if (tab === "selfiestudio") SelfieStudio.enter();
    if (tab === "plugins" && window.PluginMirror) window.PluginMirror.enter();
    if (tab === "gallery") { Lib.ensure("image"); setTimeout(() => Lib.layout(), 60); }
    if (tab === "video") Lib.ensure("video");
    if (tab === "comfy") Comfy.enter();
    if (tab === "studio") Studio.render(true);
  }

  // 侦测任意来源的切页（app.js 内部按钮也会切页）
  const panelObserver = new MutationObserver(() => {
    const act = document.querySelector(".tab-panel.active");
    if (act) onTabChanged(act.id.replace(/^tab-/, ""));
  });
  qsa(".tab-panel").forEach((p) => panelObserver.observe(p, { attributes: true, attributeFilter: ["class"] }));

  document.addEventListener("click", (e) => {
    const g = e.target.closest("[data-goto]");
    if (g) { e.preventDefault(); goto(g.dataset.goto); return; }
    const rv = e.target.closest("[data-reveal]");
    if (rv) { e.preventDefault(); api("/api/media/reveal", { kind: rv.dataset.reveal }).then((r) => toast(r.ok ? "已在资源管理器中打开作品库" : r.error || "打开失败")); }
  });

  // 侧栏收起
  if (LS.get("railCollapsed", false)) shell.classList.add("rail-collapsed");
  $("btnRailToggle").addEventListener("click", () => {
    if (window.innerWidth <= 1100 && window.innerWidth > 820) { shell.classList.toggle("rail-expanded"); return; }
    shell.classList.toggle("rail-collapsed");
    LS.set("railCollapsed", shell.classList.contains("rail-collapsed"));
  });
  $("btnRailMobile").addEventListener("click", () => setDrawerOpen(!shell.classList.contains("rail-open")));
  if ($("railBackdrop")) $("railBackdrop").addEventListener("click", () => setDrawerOpen(false));
  if ($("btnMobileMore")) $("btnMobileMore").addEventListener("click", () => setDrawerOpen(!shell.classList.contains("rail-open")));
  $("railStudioCard").addEventListener("click", () => goto("studio"));

  // 二级页签（降低信息密度）
  qsa(".pane-nav").forEach((nav) => {
    const group = nav.dataset.paneGroup;
    const section = nav.closest(".tab-panel");
    const activate = (name, silent) => {
      qsa("button", nav).forEach((b) => b.classList.toggle("active", b.dataset.pane === name));
      qsa(":scope > .pane", section).forEach((p) => p.classList.toggle("active", p.dataset.pane === name));
      if (!silent) LS.set("pane." + group, name);
      setTimeout(() => {
        window.dispatchEvent(new Event("resize"));
        const pane = section.querySelector(`:scope > .pane[data-pane="${name}"]`);
        if (pane && pane.querySelector("#soulGraphCanvas")) { const fit = $("btnFitGraph"); if (fit) fit.click(); }
      }, 60);
    };
    nav.addEventListener("click", (e) => { const b = e.target.closest("button[data-pane]"); if (b) activate(b.dataset.pane); });
    const saved = LS.get("pane." + group, null);
    if (saved && nav.querySelector(`button[data-pane="${saved}"]`)) activate(saved, true);
  });

  // 气泡粒子
  (function bubbles() {
    const box = $("tideBubbles");
    if (!box) return;
    for (let i = 0; i < 16; i++) {
      const s = document.createElement("span");
      const size = 6 + Math.random() * 20;
      s.style.width = s.style.height = `${size}px`;
      s.style.left = `${Math.random() * 100}%`;
      s.style.animationDuration = `${18 + Math.random() * 22}s`;
      s.style.animationDelay = `${-Math.random() * 30}s`;
      box.appendChild(s);
    }
  })();

  // Hero 轻微视差
  document.addEventListener("mousemove", (e) => {
    const hero = e.target.closest && e.target.closest(".hero");
    if (!hero) return;
    const r = hero.getBoundingClientRect();
    const dx = (e.clientX - r.left) / r.width - 0.5, dy = (e.clientY - r.top) / r.height - 0.5;
    const art = hero.querySelector(".hero-art");
    if (art) art.style.translate = `${dx * -12}px ${dy * -8}px`;
  });

  /* =================================================================== 云端算力状态 */
  const Studio = {
    st: null,
    timer: null,
    mode: LS.get("gpuMode", "gcp"), // gcp | L4 | G4 | A100
    async poll() {
      try {
        const st = await api("/api/studio/status" + (currentTab === "comfy" ? "?probe=1" : ""));
        if (st && st.ok) {
          this.st = st;
          const srvMode = st.backend === "gcp" ? "gcp" : (st.gpu_pref || "L4");
          if (["gcp", "L4", "G4", "A100", "H100"].includes(srvMode)) this.mode = srvMode;
          this.render();
          Comfy.onStatus(st);
        }
      } catch {}
      clearTimeout(this.timer);
      const busy = this.st && ["starting", "stopping", "loading_video"].includes(this.st.phase);
      this.timer = setTimeout(() => this.poll(), busy ? 2000 : currentTab === "studio" || currentTab === "comfy" ? 4000 : 9000);
    },
    state() {
      const st = this.st;
      if (!st) return { key: "unknown", label: "检测中", cls: "" };
      if (st.phase === "starting") return { key: "starting", label: "开机中", cls: "busy" };
      if (st.phase === "stopping") return { key: "stopping", label: "关机中", cls: "busy" };
      if (st.phase === "loading_video") return { key: "loading_video", label: "拉取视频模型", cls: "busy" };
      const s = (st.vm || {}).status;
      if (s === "RUNNING") return { key: "running", label: "运行中", cls: "on" };
      if (["STAGING", "PROVISIONING"].includes(s)) return { key: "starting", label: "启动中", cls: "busy" };
      if (["STOPPING", "SUSPENDING"].includes(s)) return { key: "stopping", label: "关机中", cls: "busy" };
      if (st.phase === "error") return { key: "error", label: "开机失败", cls: "err" };
      if (s === "UNKNOWN" || !(st.vm || {}).ok) return { key: "unknown", label: "状态未知", cls: "err" };
      return { key: "off", label: "已休眠", cls: "" };
    },
    isOn() { const k = this.state().key; return k === "running" || k === "loading_video"; },
    isBusy() { const k = this.state().key; return ["starting", "stopping", "loading_video"].includes(k); },
    async power(forceOn) {
      const on = this.isOn();
      if (this.isBusy()) { toast("正在执行中，请稍候…"); return; }
      if (on && forceOn !== true) {
        const jobs = (this.st && this.st.jobs) || {};
        const warn = jobs.running || jobs.queued ? `还有 ${jobs.running + jobs.queued} 个创作任务未完成，` : "";
        if (!confirm(`${warn}确定关闭云端 GPU 实例吗？\n关机前会先把 ComfyUI 手动作品同步进画廊，并立即停止计费。`)) return;
        const r = await api("/api/studio/stop", {});
        toast(r.ok ? "已发送关机指令" : r.error || "关机失败");
      } else if (!on) {
        const isGcp = this.mode === "gcp";
        const withVideo = !isGcp && Boolean($("chkBootVideo") && $("chkBootVideo").checked);
        const payload = isGcp
          ? { backend: "gcp", prefer: "auto", tunnel: true }
          : { backend: "colab", gpu: this.mode, with_video: withVideo, tunnel: true };
        const r = await api("/api/studio/start", payload);
        toast(r.ok ? (isGcp ? "正在唤醒 GCP 东京 L4（约 45 秒）…" : `正在开启 Colab ${this.mode}${withVideo ? "（含视频模型）" : "（仅拉生图，约 1.5 分钟）"}…`) : r.error || "开机失败");
      }
      setTimeout(() => this.poll(), 600);
    },
    async loadVideo() {
      if (this.isBusy()) { toast("正在忙碌，请稍候…"); return; }
      const r = await api("/api/studio/load_video", {});
      toast(r.ok ? (r.already_ready ? "视频模型已就绪" : "开始按需热加载 MiniMax H3 33B 视频模型（约 2 分钟）…") : r.error || "加载失败");
      setTimeout(() => this.poll(), 600);
    },
    render(force) {
      const st = this.st;
      const s = this.state();
      const vm = (st && st.vm) || {};
      const isColab = !st || st.backend !== "gcp";
      const cuTxt = isColab && st && st.cu_balance != null ? `${Number(st.cu_balance).toFixed(1)} CU` : "";
      const pill = $("studioPill");
      pill.className = `studio-pill ${s.cls}`;
      const engShort = isColab ? (st ? st.gpu || "" : "") : `GCP ${st && st.gpu ? st.gpu : "L4"}`;
      const upTxt = s.key === "running" && st.uptime_sec ? ` · ${engShort} · ${fmtUptime(st.uptime_sec)}` : (cuTxt ? ` · ${cuTxt}` : (!isColab && st ? " · GCP L4" : ""));
      $("studioPillText").textContent = `云端画室 · ${s.label}${upTxt}`;
      $("railStudioDot").className = `rs-dot ${s.cls}`;
      $("navStudioDot").className = `nav-dot ${s.cls === "on" ? "on" : s.cls === "busy" ? "busy" : ""}`;
      $("railStudioSub").textContent = s.key === "running"
        ? `${isColab ? `Colab ${st.gpu}` : `GCP ${st.gpu || "L4"}`} · ${st.price || ""}`
        : (cuTxt ? `余 ${cuTxt} · ${s.label}` : (!isColab && st ? `GCP L4 · ${s.label}` : s.label));
      // popover
      $("studioPopState").innerHTML = `<span class="state-tag ${s.cls}">${s.label}</span>`;
      const jobs = (st && st.jobs) || {};
      $("studioPopBody").innerHTML = st ? `
        <div>${esc((st.spec || {}).gpu || vm.machine_type || "GPU")} · ${esc(vm.zone || "")}</div>
        <div>${isColab ? `Colab 算力池：余 ${st.cu_balance != null ? st.cu_balance.toFixed(2) + " CU" : "--"} · ${esc(st.price || "")}` : `GCP 按需（月赠金）：${esc(st.price || "")}`}</div>
        <div>${s.key === "running" ? `已运行 ${fmtUptime(st.uptime_sec)} · 生图 ${st.image_ready ? "✓" : "…"} · 视频 ${st.video_ready ? "✓" : (isColab ? "按需" : "Colab路由")}` : (isColab ? "关机状态 0.00 消耗，用时一键开机" : "关机停算力计费，模型常驻磁盘 ~45 秒即起")}</div>
        <div>任务：运行 ${jobs.running || 0} · 排队 ${jobs.queued || 0}</div>
        ${st.message ? `<div class="muted small">${esc(st.message)}</div>` : ""}` : "检测中…";
      const powerLabel = s.key === "running" ? "关机" : s.key === "starting" ? "开机中…" : s.key === "loading_video" ? "拉模型…" : s.key === "stopping" ? "关机中…" : "开机";
      [["studioPopPower", "primary"], ["homeStudioPower", "primary"], ["btnComfyPower", "primary"]].forEach(([id]) => {
        const b = $(id);
        if (!b) return;
        b.querySelector("span").textContent = powerLabel;
        b.classList.toggle("danger", s.key === "running");
        b.classList.toggle("primary", s.key !== "running");
        b.classList.toggle("busy", this.isBusy());
        b.disabled = this.isBusy();
      });
      // home card
      const tag = $("homeStudioTag");
      tag.className = `state-tag ${s.cls}`; tag.textContent = s.label;
      const engLabel = isColab ? `Colab ${st ? st.gpu || "" : ""}` : `GCP ${st && st.gpu ? st.gpu : "L4"} 按需`;
      $("homeStudioBig").textContent = s.key === "running"
        ? `${engLabel} · ${fmtUptime(st.uptime_sec)}`
        : s.key === "off"
          ? (isColab ? (cuTxt ? `休眠中 · 余 ${cuTxt}` : "休眠中 · 不计费") : "休眠中 · GCP L4 就绪")
          : s.label;
      $("homeStudioSub").textContent = s.key === "running"
        ? `${(st.spec || {}).gpu || ""} · ${st.price || ""} · 生图${st.image_ready ? "✓" : "…"} 视频${st.video_ready ? "✓" : (isColab ? "按需" : "Colab路由")} · 闲置 ${st.idle_minutes || 8} 分自动关`
        : st && st.last_error && s.key === "error"
          ? st.last_error.slice(0, 120)
          : (isColab ? "Google Colab 算力池 · US-GCS 极速拉模" : "GCP 东京 L4 按需常驻磁盘（免抢卡 ~45 秒开机）· 闲置 8 分钟自动关机");
      // video page model chip & comfy hot-load button
      const vchip = $("vidModelChip");
      if (vchip && st) {
        vchip.textContent = st.video_ready
          ? "✅ MiniMax H3 视频模型已就绪"
          : (s.key === "loading_video" ? "⏳ 正在拉取 MiniMax H3…" : (isColab ? "🎬 视频模型：按需加载（生视频自动拉）" : "🎬 视频任务：自动路由 Colab 大显存"));
      }
      const clv = $("btnComfyLoadVideo");
      if (clv && st) {
        clv.hidden = !(isColab && s.key === "running" && !st.video_ready);
      }
      if (currentTab === "studio" || force) this.renderPage();
    },
    renderPage() {
      const st = this.st;
      if (!st) return;
      const s = this.state();
      const vm = st.vm || {};
      const isColab = st.backend !== "gcp";
      $("studioHeroKicker").textContent = isColab ? `Google Colab CLI · ${st.gpu || "L4"} · Ultra 算力池` : `GCP 按需 · ${vm.zone || "asia-northeast1-c"} · ${vm.name || "xiaoxi-krea2-l4"}`;
      if ($("studioHeroSub")) {
        $("studioHeroSub").textContent = isColab
          ? "当前使用 Google Colab Ultra 算力池（$0 额外费用）：开机仅拉生图模型省时间，生视频时按需热加载"
          : "主力走 GCP 东京 L4 按需（月赠金覆盖、模型常驻磁盘 ~45 秒冷启）；生视频自动路由 Colab 大显存，闲置 8 分钟自动关机";
      }
      $("studioCuChip").textContent = isColab ? `💎 算力余额：${st.cu_balance != null ? st.cu_balance.toFixed(2) + " CU" : "--"}` : "💎 GCP 月赠金 · 东京 L4 按需免抢卡";
      $("studioRateChip").textContent = isColab ? `⚡ 实时耗速：${st.cu_rate != null ? st.cu_rate.toFixed(2) + " CU/h" : "0.00 CU/h"}` : `⚡ ${st.price || "≈ $0.85 / 小时"}`;
      $("powerRing").className = `power-ring ${s.cls}`;
      $("pcState").textContent = s.key === "running" ? `运行中 · ${isColab ? st.gpu : `GCP ${st.gpu || "L4"}`}` : s.key === "off" ? "已休眠" : s.label;
      $("pcSub").textContent = s.key === "running"
        ? `画布 ${st.tunnel_ok ? "已连接 · " + st.comfy_url : "连接中…"}`
        : s.key === "error" ? (st.last_error || "").slice(0, 220) : s.key === "off" ? (isColab ? "点电源一键开启 Colab（默认仅拉生图模型省时间）；关机 0.00 CU 消耗" : "点击电源约 45 秒唤醒 GCP 东京 L4（模型常驻磁盘，免抢卡不重下），关机停算力计费") : st.message || "";
      $("pcUptime").textContent = s.key === "running" ? `⏱ 已运行 ${fmtUptime(st.uptime_sec)}` : `上次关机 ${vm.last_stop ? new Date(vm.last_stop).toLocaleString("zh-CN", { hour12: false }) : "--"}`;
      $("pcPrice").textContent = `💰 ${st.price || "--"}`;
      const spec = st.spec || {};
      $("specZone").textContent = `${vm.zone || ""} · ${vm.machine_type || ""}`;
      $("specGrid").innerHTML = (isColab ? [
        ["GPU", spec.gpu || "--"], ["vCPU", spec.vcpu ? `${spec.vcpu} 核` : "--"], ["内存", spec.ram_gb ? `${spec.ram_gb} GB` : "--"],
        ["临时 SSD", spec.disk_gb ? `${spec.disk_gb} GB 本地盘` : "236 GB"], ["计费引擎", "Google Colab Ultra CU"],
        ["剩余余额", st.cu_balance != null ? `${st.cu_balance.toFixed(2)} CU` : "--"], ["PyTorch / CUDA", "PyTorch 2.14 · CUDA 13"], ["模型策略", "生图默认 · 视频按需懒加载"],
      ] : [
        ["GPU", spec.gpu || "--"], ["vCPU", spec.vcpu ? `${spec.vcpu} 核` : "--"], ["内存", spec.ram_gb ? `${spec.ram_gb} GB` : "--"],
        ["系统盘", vm.disk_gb ? `${vm.disk_gb} GB Balanced PD` : "--"], ["计费模式", vm.provisioning_model === "SPOT" ? "Spot 抢占式" : "按需（免抢卡）"],
        ["公网 IP", vm.nat_ip || "关机无 IP"], ["驱动 / CUDA", "NVIDIA 580 · CUDA 13.0"], ["框架", "ComfyUI · PyTorch cu130"],
      ]).map(([k, v]) => `<div class="kv"><span>${esc(k)}</span><b title="${esc(v)}">${esc(v)}</b></div>`).join("");
      qsa("#idleSeg button").forEach((b) => b.classList.toggle("active", Number(b.dataset.v) === Number(st.idle_minutes || 8)));
      $("idleNote").textContent = isColab
        ? `当前：闲置 ${st.idle_minutes || 8} 分钟自动同步作品并终止 Colab（随时可改，打开 ComfyUI 画布期间不会关机）`
        : (s.key === "running" ? `当前：闲置 ${st.idle_minutes || 8} 分钟后自动关机` : "GCP 实例运行时才能修改（默认 8 分钟）");
      const mri = $("mrImage"), mrv = $("mrVideo"), blv = $("btnLoadVideo");
      if (mri) {
        mri.className = `mr-pill ${st.image_ready ? "ready" : ""}`;
        mri.textContent = `🎨 Krea 2 生图：${st.image_ready ? "已就绪" : (isColab ? "开机默认拉取" : "磁盘常驻（开机即用）")}`;
      }
      if (mrv) {
        mrv.className = `mr-pill ${st.video_ready ? "ready" : "lazy"}`;
        mrv.textContent = `🎬 MiniMax H3 视频：${st.video_ready ? "已就绪" : (s.key === "loading_video" ? "拉取中…" : (isColab ? "按需未拉（省 ~2 分）" : "生视频自动切 Colab 大显存"))}`;
      }
      if (blv) {
        blv.hidden = !isColab || st.video_ready || this.isBusy();
        blv.textContent = s.key === "running" ? (st.video_capable ? "热加载视频模型" : "切 G4 并加载视频") : "直接带视频模型开机";
      }
      if ($("bootVideoWrap")) $("bootVideoWrap").hidden = !isColab;
      const ls = st.last_sync_result;
      $("syncNote").textContent = st.last_sync
        ? `上次同步 ${new Date(st.last_sync * 1000).toLocaleTimeString("zh-CN", { hour12: false })} · 新增 ${ls ? ls.imported : 0} · 云端共 ${ls ? ls.remote_total : "--"} 个手动作品`
        : "每 2 分钟自动同步 ComfyUI 手动出图（不影响自动关机）";
      const logs = st.log || [];
      $("studioLog").innerHTML = logs.length ? logs.slice().reverse().map((l) => `<div><span class="t">${esc(l.t)}</span>${esc(l.msg)}</div>`).join("") : `<div class="empty-mini">暂无日志</div>`;
      qsa("#preferSeg button").forEach((b) => b.classList.toggle("active", b.dataset.v === this.mode));
    },
  };
  ["studioPopPower", "homeStudioPower", "btnComfyPower", "btnPowerMain"].forEach((id) => $(id) && $(id).addEventListener("click", () => Studio.power()));
  $("btnComfyEmptyStart").addEventListener("click", () => Studio.power(true));
  $("btnLoadVideo") && $("btnLoadVideo").addEventListener("click", () => Studio.loadVideo());
  $("btnComfyLoadVideo") && $("btnComfyLoadVideo").addEventListener("click", () => Studio.loadVideo());
  $("studioPill").addEventListener("click", (e) => { e.stopPropagation(); $("studioPop").hidden = !$("studioPop").hidden; });
  document.addEventListener("click", (e) => { if (!e.target.closest("#studioPop") && !e.target.closest("#studioPill")) $("studioPop").hidden = true; });
  $("idleSeg").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-v]"); if (!b) return;
    const r = await api("/api/studio/idle", { minutes: Number(b.dataset.v) });
    toast(r.ok ? `空闲自动关机已设为 ${r.idle_minutes} 分钟` : r.error || "设置失败");
    Studio.poll();
  });
  $("preferSeg").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-v]"); if (!b) return;
    Studio.mode = b.dataset.v;
    LS.set("gpuMode", Studio.mode);
    const body = Studio.mode === "gcp" ? { backend: "gcp" } : { backend: "colab", gpu: Studio.mode };
    await api("/api/studio/config", body);
    toast(Studio.mode === "gcp" ? "已切换为 GCP 东京 L4 按需引擎（免抢卡）" : `已选 Colab ${Studio.mode}（下次开机生效）`);
    Studio.poll();
  });
  $("btnStudioSync").addEventListener("click", () => Comfy.sync());

  /* =================================================================== 作品库 */
  const Lib = {
    data: {
      image: { items: [], total: 0, offset: 0, source: "", q: "", loaded: false, counts: {}, srcCounts: {}, labels: {} },
      video: { items: [], total: 0, offset: 0, source: "", q: "", loaded: false, counts: {}, srcCounts: {}, labels: {} },
    },
    fresh: new Set(),
    async load(kind, append) {
      const d = this.data[kind];
      const limit = kind === "image" ? 48 : 24;
      const off = append ? d.items.length : 0;
      const url = `/api/media/list?kind=${kind}&limit=${limit}&offset=${off}&source=${encodeURIComponent(d.source)}&q=${encodeURIComponent(d.q)}`;
      const res = await api(url);
      if (!res.ok) { toast(res.error || "读取作品库失败"); return; }
      d.items = append ? d.items.concat(res.items) : res.items;
      d.total = res.total; d.loaded = true; d.counts = res.counts || {}; d.srcCounts = res.source_counts || {}; d.labels = res.source_labels || {};
      this.renderStats(res);
      if (kind === "image") { this.renderChips("image"); this.renderImages(append); }
      else { this.renderChips("video"); this.renderVideos(); }
    },
    ensure(kind) { if (!this.data[kind].loaded) this.load(kind); },
    renderStats(res) {
      const c = res.counts || {};
      $("navGalleryBadge").textContent = c.image ?? 0;
      $("navVideoBadge").textContent = c.video ?? 0;
      $("galStatTotal").textContent = c.image ?? 0;
      $("vidStatTotal").textContent = c.video ?? 0;
      $("homeStatImages").textContent = c.image ?? 0;
      $("homeStatVideos").textContent = c.video ?? 0;
    },
    renderChips(kind) {
      const d = this.data[kind];
      const box = $(kind === "image" ? "galSourceChips" : "vidSourceChips");
      const allCount = kind === "image" ? d.counts.image : d.counts.video;
      const entries = Object.entries(d.srcCounts).sort((a, b) => b[1] - a[1]);
      const chips = [`<button data-src="" class="${d.source ? "" : "active"}">全部<span>${allCount ?? 0}</span></button>`]
        .concat(entries.map(([s, n]) => `<button data-src="${esc(s)}" class="${d.source === s ? "active" : ""}">${esc(d.labels[s] || s)}<span>${n}</span></button>`));
      box.innerHTML = chips.join("");
    },
    cardMeta(it) {
      const p = it.params || {};
      const bits = [];
      if (it.width && it.height) bits.push(`${it.width}×${it.height}`);
      if ((it.model || {}).family) bits.push(String(it.model.family).split(" (")[0]);
      if ((it.loras || []).length) bits.push(`${it.loras.length} LoRA`);
      if (p.steps) bits.push(`${p.steps} 步`);
      return bits;
    },
    renderImages(append) {
      const grid = $("galGrid");
      const d = this.data.image;
      if (!d.items.length) {
        grid.innerHTML = `<div class="lib-empty"><img src="/assets/ui/state_empty.png" onerror="this.onerror=null;this.src='/assets/ui/fallback/hero_gallery.png'" alt="" /><b>${d.q || d.source ? "没有找到匹配的作品" : "画廊还空着"}</b><span>${d.q || d.source ? "换个关键词试试" : "在上方写下第一句画面描述吧"}</span></div>`;
        $("btnGalMore").hidden = true;
        return;
      }
      const start = append ? grid.querySelectorAll(".m-card").length : 0;
      if (!append) grid.innerHTML = "";
      const frag = document.createDocumentFragment();
      d.items.slice(start).forEach((it, i) => {
        const el = document.createElement("div");
        el.className = "m-card" + (this.fresh.has(it.id) ? " fresh" : "");
        el.dataset.id = it.id;
        el.dataset.ar = it.width && it.height ? it.height / it.width : 1;
        el.style.animationDelay = `${Math.min(i, 18) * 30}ms`;
        el.innerHTML = `
          <img loading="lazy" src="${esc(it.thumb_url)}" alt="" />
          <span class="m-badge">${esc(it.source_label || "")}</span>
          <div class="m-quick">
            <a href="${esc(it.download_url)}" title="下载原图" onclick="event.stopPropagation()"><svg class="ic sm"><use href="#i-download"/></svg></a>
            <button data-act="reveal" title="打开所在位置"><svg class="ic sm"><use href="#i-folder"/></svg></button>
          </div>
          <div class="m-overlay"><div class="m-title">${esc(it.title || "")}</div><div class="m-meta">${this.cardMeta(it).map((b) => `<span>${esc(b)}</span>`).join("")}</div></div>`;
        frag.appendChild(el);
      });
      grid.appendChild(frag);
      this.layout();
      $("btnGalMore").hidden = d.items.length >= d.total;
    },
    layout() {
      const grid = $("galGrid");
      const cards = qsa(".m-card", grid);
      if (!cards.length) return;
      const w = cards[0].getBoundingClientRect().width || 240;
      const narrow = w < 190;
      const minH = narrow ? 96 : 120;
      const gapY = narrow ? 10 : 16;
      cards.forEach((c) => {
        const h = Math.max(minH, Math.min(w * 2.1, w * Number(c.dataset.ar || 1)));
        c.style.height = `${h}px`;
        c.style.gridRowEnd = `span ${Math.ceil((h + gapY) / 6)}`;
      });
    },
    renderVideos() {
      const grid = $("vidGrid");
      const d = this.data.video;
      if (!d.items.length) {
        grid.innerHTML = `<div class="lib-empty"><img src="/assets/ui/state_empty.png" onerror="this.onerror=null;this.src='/assets/ui/fallback/hero_video.png'" alt="" /><b>还没有视频</b><span>选一张画作当首帧，让她动起来吧</span></div>`;
        return;
      }
      grid.innerHTML = d.items.map((it, i) => {
        const p = it.params || {};
        const ar = it.width && it.height ? `${it.width} / ${it.height}` : "16 / 9";
        return `<div class="v-card ${this.fresh.has(it.id) ? "fresh" : ""}" data-id="${esc(it.id)}" style="animation-delay:${Math.min(i, 12) * 40}ms">
          <div class="v-thumb" style="aspect-ratio:${ar}">
            <img loading="lazy" src="${esc(it.thumb_url)}" alt="" />
            <div class="v-play"><span><svg class="ic"><use href="#i-play"/></svg></span></div>
            ${it.has_audio || p.native_audio ? `<span class="v-audio">♪ 原生音频</span>` : ""}
            <span class="v-dur">${fmtClock(it.duration_sec || p.duration_sec)}</span>
          </div>
          <div class="v-info"><b>${esc(it.title || "")}</b><span>${esc(p.mode_zh || it.source_label || "")} · ${esc(it.created_at || "")}</span></div>
        </div>`;
      }).join("");
    },
    findItem(id) {
      for (const k of ["image", "video"]) { const it = this.data[k].items.find((x) => x.id === id); if (it) return { kind: k, it }; }
      return null;
    },
    async refreshAfterJob(mediaIds) {
      (mediaIds || []).forEach((id) => id && this.fresh.add(id));
      await Promise.all([this.load("image"), this.data.video.loaded || (mediaIds || []).some((x) => String(x).startsWith("vid")) ? this.load("video") : null]);
      Home.refresh();
      setTimeout(() => { (mediaIds || []).forEach((id) => this.fresh.delete(id)); }, 8000);
    },
  };

  // 画廊交互
  $("galSourceChips").addEventListener("click", (e) => { const b = e.target.closest("button[data-src]"); if (!b) return; Lib.data.image.source = b.dataset.src; Lib.load("image"); });
  $("vidSourceChips").addEventListener("click", (e) => { const b = e.target.closest("button[data-src]"); if (!b) return; Lib.data.video.source = b.dataset.src; Lib.load("video"); });
  let searchT = null;
  $("galSearch").addEventListener("input", (e) => { clearTimeout(searchT); searchT = setTimeout(() => { Lib.data.image.q = e.target.value.trim(); Lib.load("image"); }, 280); });
  $("vidSearch").addEventListener("input", (e) => { clearTimeout(searchT); searchT = setTimeout(() => { Lib.data.video.q = e.target.value.trim(); Lib.load("video"); }, 280); });
  $("btnGalMore").addEventListener("click", () => Lib.load("image", true));
  $("btnGalRefresh").addEventListener("click", () => Lib.load("image"));
  $("btnVidRefresh").addEventListener("click", () => Lib.load("video"));
  $("btnGalSync").addEventListener("click", () => Comfy.sync());
  $("galGrid").addEventListener("click", (e) => {
    const card = e.target.closest(".m-card"); if (!card) return;
    if (e.target.closest("[data-act='reveal']")) { e.stopPropagation(); api("/api/media/reveal", { id: card.dataset.id }).then((r) => toast(r.ok ? "已打开所在文件夹" : r.error)); return; }
    LB.open(Lib.data.image.items, Lib.data.image.items.findIndex((x) => x.id === card.dataset.id));
  });
  $("vidGrid").addEventListener("click", (e) => {
    const card = e.target.closest(".v-card"); if (!card) return;
    LB.open(Lib.data.video.items, Lib.data.video.items.findIndex((x) => x.id === card.dataset.id));
  });
  // 视频悬停预览（触屏手机禁用悬停预载，避免点击前重复拉流卡顿）
  const isTouchDevice = () => Boolean(window.matchMedia && window.matchMedia("(hover: none)").matches);
  $("vidGrid").addEventListener("mouseover", (e) => {
    if (isTouchDevice()) return;
    const card = e.target.closest(".v-card"); if (!card || card._v) return;
    const thumb = card.querySelector(".v-thumb");
    const v = document.createElement("video");
    v.src = `/api/media/file/${card.dataset.id}`; v.muted = true; v.loop = true; v.playsInline = true; v.setAttribute("webkit-playsinline", "true"); v.preload = "auto";
    thumb.appendChild(v); card._v = v; v.play().catch(() => {});
  });
  $("vidGrid").addEventListener("mouseout", (e) => {
    const card = e.target.closest(".v-card"); if (!card || !card._v) return;
    if (e.relatedTarget && card.contains(e.relatedTarget)) return;
    card._v.pause(); card._v.remove(); card._v = null;
  });
  let layoutT = null;
  const relayoutGallery = () => { clearTimeout(layoutT); layoutT = setTimeout(() => Lib.layout(), 120); };
  window.addEventListener("resize", relayoutGallery);
  window.addEventListener("orientationchange", relayoutGallery);

  /* =================================================================== 灯箱 */
  const LB = {
    list: [], idx: 0, full: null, promptMode: "final",
    async open(list, idx) {
      if (!list || idx < 0) return;
      this.list = list; this.idx = idx;
      $("lightbox").hidden = false;
      document.body.style.overflow = "hidden";
      await this.show();
    },
    close() {
      $("lightbox").hidden = true; document.body.style.overflow = "";
      const v = $("lbMedia").querySelector("video"); if (v) v.pause();
      $("lbMedia").innerHTML = ""; $("lbMoreMenu").hidden = true;
    },
    async show() {
      const it = this.list[this.idx];
      if (!it) return;
      $("lbCounter").textContent = `${this.idx + 1} / ${this.list.length}`;
      $("lbPrev").style.visibility = this.idx > 0 ? "visible" : "hidden";
      $("lbNext").style.visibility = this.idx < this.list.length - 1 ? "visible" : "hidden";
      const media = $("lbMedia");
      media.classList.remove("zoomed");
      if (it.kind === "video") {
        media.innerHTML = `<video src="${esc(it.url)}" controls autoplay loop playsinline webkit-playsinline="true" preload="metadata" poster="${esc(it.thumb_url)}"></video>`;
        $("lbZoomHint").textContent = isTouchDevice() ? "轻点控制栏播放 · 左右滑切换" : "空格 播放 / 暂停";
      } else {
        media.innerHTML = `<img src="${esc(it.thumb_url)}" alt="" />`;
        const img = media.querySelector("img");
        const hi = new Image();
        hi.onload = () => { if (this.list[this.idx] === it) img.src = it.url; };
        hi.src = it.url;
        $("lbZoomHint").textContent = isTouchDevice() ? "左右滑动切换 · 下滑看参数" : "单击放大到原尺寸 · 拖动平移";
      }
      $("lbDownload").href = it.download_url;
      $("lbDownload").querySelector("span").textContent = it.kind === "video" ? "下载视频" : "下载原图";
      $("lbAnimate").hidden = it.kind === "video";
      $("lbReuse").hidden = it.kind === "video";
      if ($("lbQzone")) $("lbQzone").hidden = it.kind === "video";
      this.renderSide(it, true);
      const res = await api(`/api/media/item/${it.id}`);
      if (res.ok && this.list[this.idx] === it) { this.full = res.item; this.renderSide(res.item, false); }
    },
    renderSide(m, partial) {
      $("lbSource").textContent = m.source_label || m.source || "";
      $("lbTitle").textContent = m.title || "未命名";
      $("lbTime").textContent = `${m.created_at || ""} · ${fmtBytes(m.size_bytes)}${m.width ? ` · ${m.width}×${m.height}` : ""}${m.duration_sec ? ` · ${m.duration_sec}s` : ""}`;
      const p = m.params || {}, mdl = m.model || {}, t = m.timing || {};
      const scene = m.prompt || "";
      const final = m.final_prompt || scene;
      const showFinal = this.promptMode === "final" && final;
      const promptText = showFinal ? final : scene || final;
      const sec = [];
      sec.push(`<div class="lb-sec"><h4><span>提示词</span><span style="display:flex;gap:6px;align-items:center">
        ${scene && final && scene !== final ? `<span class="prompt-tabs"><button data-pm="final" class="${showFinal ? "active" : ""}">最终送入</button><button data-pm="scene" class="${!showFinal ? "active" : ""}">原始描述</button></span>` : ""}
        <button class="copy-btn" data-copy="prompt"><svg class="ic sm"><use href="#i-copy"/></svg>复制</button></span></h4>
        <div class="prompt-box" id="lbPromptBox">${promptText ? esc(promptText) : "<span class='muted'>（该作品没有记录提示词）</span>"}</div>
        ${m.negative_prompt ? `<h4 style="margin-top:10px"><span>反向提示词</span><button class="copy-btn" data-copy="neg"><svg class="ic sm"><use href="#i-copy"/></svg>复制</button></h4><div class="prompt-box">${esc(m.negative_prompt)}</div>` : ""}
        ${partial ? `<div class="muted small" style="margin-top:6px">正在读取完整参数…</div>` : ""}</div>`);
      const kv = [];
      const add = (k, v, cls = "", copy = "") => { if (v !== undefined && v !== null && v !== "") kv.push(`<div class="kv ${cls} ${copy ? "copyable" : ""}" ${copy ? `data-copyval="${esc(copy)}" title="点击复制"` : ""}><span>${esc(k)}</span><b title="${esc(v)}">${esc(v)}</b></div>`); };
      const w = m.width || p.width, h = m.height || p.height;
      if (w && h) add("尺寸", `${w} × ${h}`);
      add("画幅", p.aspect);
      add("步数", p.steps);
      add("CFG", p.cfg);
      add("采样器", p.sampler);
      add("调度器", p.scheduler);
      add("Shift", p.shift);
      add("预设", p.preset);
      add("服装", p.outfit && p.outfit !== "auto" ? p.outfit : "");
      add("模式", p.mode_zh || (p.mode === "self" ? "小汐本人" : p.mode === "free" ? "自由创作" : p.mode));
      add("扩写", p.expanded === true ? "Qwen3-VL 自动扩写" : p.expanded === false ? "关闭" : "");
      add("二段精修", p.refine_denoise ? `denoise ${p.refine_denoise}` : "");
      add("角色强度", p.char_strength);
      add("白垩光母题", p.editorial_motif_zh || p.editorial_motif || "", "full");
      add("帧数 / 帧率", p.frames ? `${p.frames} 帧 · ${p.fps || m.fps || 24} fps` : "");
      add("时长", p.duration_sec ? `${p.duration_sec} 秒` : "");
      add("Turbo", p.turbo_steps !== undefined ? (p.turbo_steps ? `${p.turbo_steps} 步蒸馏` : "关闭（20 步）") : "");
      add("音频", p.native_audio ? `原生立体声${m.audio_codec ? " · " + m.audio_codec : ""}` : "");
      add("种子", p.seed, "full", p.seed ? String(p.seed) : "");
      sec.push(`<div class="lb-sec"><h4><span>生成参数</span></h4><div class="kv-grid">${kv.join("") || "<span class='muted'>无记录</span>"}</div></div>`);
      const ml = [["系列", mdl.family], ["底模", mdl.checkpoint], ["文本编码器", mdl.text_encoder], ["VAE", mdl.vae], ["音频 VAE", mdl.audio_vae], ["运行环境", mdl.backend]].filter(([, v]) => v);
      sec.push(`<div class="lb-sec"><h4><span>模型</span></h4><div class="model-list">${ml.map(([k, v]) => `<div class="model-line"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("") || "<span class='muted'>无记录</span>"}</div></div>`);
      const loras = m.loras || [];
      sec.push(`<div class="lb-sec"><h4><span>LoRA（${loras.length}）</span>${loras.length ? `<button class="copy-btn" data-copy="loras"><svg class="ic sm"><use href="#i-copy"/></svg>复制配方</button>` : ""}</h4>
        <div class="lora-list">${loras.map((l) => {
          const st = Number(l.strength ?? 1);
          return `<div class="lora-item"><div class="li-top"><span class="li-name">${esc(l.display_name || l.name)}</span><span class="li-w">${st.toFixed(2)}</span></div>
            <div class="li-bar"><i style="width:${Math.min(100, Math.max(4, st / 1.2 * 100))}%"></i></div>
            <div class="li-sub">${esc(l.name)}${l.trigger ? ` · 触发词：${esc(l.trigger)}` : ""}</div></div>`;
        }).join("") || "<span class='muted'>未使用 LoRA</span>"}</div></div>`);
      const tl = [];
      if (t.gen_sec) tl.push(`<div class="kv"><span>生成耗时</span><b>${fmtSec(t.gen_sec)}</b></div>`);
      if (t.wake_sec) tl.push(`<div class="kv"><span>唤醒耗时</span><b>${fmtSec(t.wake_sec)}</b></div>`);
      tl.push(`<div class="kv full copyable" data-copyval="${esc(m.path || "")}" title="点击复制路径"><span>文件位置</span><b>${esc(m.path || "")}</b></div>`);
      tl.push(`<div class="kv full copyable" data-copyval="${esc(m.id)}"><span>作品 ID</span><b>${esc(m.id)}</b></div>`);
      sec.push(`<div class="lb-sec"><h4><span>生成信息</span></h4><div class="kv-grid">${tl.join("")}</div></div>`);
      if (m.links && (m.links.first_frame_id || m.links.last_frame_id)) {
        sec.push(`<div class="lb-sec"><h4><span>关联画作</span></h4><div style="display:flex;gap:8px">${[m.links.first_frame_id, m.links.last_frame_id].filter(Boolean).map((id) => `<img src="/api/media/thumb/${esc(id)}" style="width:96px;height:96px;object-fit:cover;border-radius:12px;cursor:pointer" data-open-id="${esc(id)}" title="首/尾帧" />`).join("")}</div></div>`);
      }
      if (m.note) sec.push(`<div class="lb-note">${esc(m.note)}</div>`);
      $("lbDetail").innerHTML = sec.join("");
      $("lbCopyWorkflow").hidden = !m.workflow_api && !partial;
    },
    async step(d) { const n = this.idx + d; if (n < 0 || n >= this.list.length) return; this.idx = n; this.full = null; await this.show(); },
  };
  $("lightbox").addEventListener("click", async (e) => {
    if (e.target.closest("[data-lb-close]")) { LB.close(); return; }
    const pm = e.target.closest("[data-pm]");
    if (pm) { LB.promptMode = pm.dataset.pm; LB.renderSide(LB.full || LB.list[LB.idx], !LB.full); return; }
    const cp = e.target.closest("[data-copy]");
    if (cp) {
      const m = LB.full || LB.list[LB.idx];
      if (cp.dataset.copy === "prompt") copyText($("lbPromptBox").innerText, cp);
      else if (cp.dataset.copy === "neg") copyText(m.negative_prompt || "", cp);
      else if (cp.dataset.copy === "loras") copyText((m.loras || []).map((l) => `${l.name}:${Number(l.strength ?? 1).toFixed(2)}`).join(", "), cp);
      return;
    }
    const kv = e.target.closest("[data-copyval]");
    if (kv) { copyText(kv.dataset.copyval); return; }
    const oi = e.target.closest("[data-open-id]");
    if (oi) {
      const res = await api(`/api/media/item/${oi.dataset.openId}`);
      if (res.ok) LB.open([res.item], 0);
    }
  });
  $("lbPrev").addEventListener("click", () => LB.step(-1));
  $("lbNext").addEventListener("click", () => LB.step(1));
  $("lbReveal").addEventListener("click", async () => { const m = LB.list[LB.idx]; const r = await api("/api/media/reveal", { id: m.id }); toast(r.ok ? "已在资源管理器中选中该文件" : r.error); });
  $("lbMore").addEventListener("click", (e) => { e.stopPropagation(); $("lbMoreMenu").hidden = !$("lbMoreMenu").hidden; });
  $("lbSide").addEventListener("click", (e) => { if (!e.target.closest("#lbMore") && !e.target.closest("#lbMoreMenu")) $("lbMoreMenu").hidden = true; });
  $("lbCopyPath").addEventListener("click", () => { const m = LB.full || LB.list[LB.idx]; copyText(m.path); $("lbMoreMenu").hidden = true; });
  $("lbCopyWorkflow").addEventListener("click", async () => {
    const m = LB.full || (await api(`/api/media/item/${LB.list[LB.idx].id}`)).item;
    if (!m || !m.workflow_api) { toast("该作品没有记录工作流"); return; }
    copyText(JSON.stringify(m.workflow_api, null, 2)); $("lbMoreMenu").hidden = true;
  });
  $("lbReuse").addEventListener("click", () => { const m = LB.full || LB.list[LB.idx]; LB.close(); Composer.fill(m); goto("gallery"); });
  $("lbAnimate").addEventListener("click", () => { const m = LB.list[LB.idx]; LB.close(); VideoComposer.setFrame("first", m); goto("video"); });
  if ($("lbQzone")) $("lbQzone").addEventListener("click", () => { const m = LB.full || LB.list[LB.idx]; LB.close(); QZone.setGalleryItem(m); goto("qzone"); });
  $("lbDelete").addEventListener("click", async () => {
    const m = LB.list[LB.idx];
    if (!confirm("把这件作品移到回收站？（文件会移到作品库 trash 文件夹，可手动恢复）")) return;
    const r = await api("/api/media/delete", { id: m.id });
    if (!r.ok) { toast(r.error || "删除失败"); return; }
    toast("已移到回收站");
    LB.list.splice(LB.idx, 1);
    const k = m.kind === "video" ? "video" : "image";
    Lib.data[k].items = Lib.data[k].items.filter((x) => x.id !== m.id);
    k === "image" ? Lib.renderImages(false) : Lib.renderVideos();
    if (!LB.list.length) LB.close(); else { LB.idx = Math.min(LB.idx, LB.list.length - 1); LB.show(); }
    Home.refresh();
  });
  document.addEventListener("keydown", (e) => {
    if ($("lightbox").hidden) {
      if (e.key === "Escape" && !$("framePicker").hidden) Picker.close();
      return;
    }
    if (["INPUT", "TEXTAREA"].includes(document.activeElement && document.activeElement.tagName)) return;
    if (e.key === "Escape") LB.close();
    else if (e.key === "ArrowLeft") LB.step(-1);
    else if (e.key === "ArrowRight") LB.step(1);
    else if (e.key === " ") { const v = $("lbMedia").querySelector("video"); if (v) { e.preventDefault(); v.paused ? v.play() : v.pause(); } }
  });
  // 灯箱图片缩放 + 拖拽平移
  (function zoomPan() {
    const media = $("lbMedia");
    let drag = null, moved = false;
    media.addEventListener("mousedown", (e) => {
      if (!media.classList.contains("zoomed")) return;
      drag = { x: e.clientX, y: e.clientY, sl: media.scrollLeft, st: media.scrollTop }; moved = false; e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
      media.scrollLeft = drag.sl - dx; media.scrollTop = drag.st - dy;
    });
    window.addEventListener("mouseup", () => { drag = null; });
    media.addEventListener("click", (e) => {
      const img = e.target.closest("img"); if (!img) return;
      if (moved) { moved = false; return; }
      const r = img.getBoundingClientRect();
      const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
      media.classList.toggle("zoomed");
      if (media.classList.contains("zoomed")) {
        requestAnimationFrame(() => { media.scrollLeft = img.naturalWidth * fx - media.clientWidth / 2; media.scrollTop = img.naturalHeight * fy - media.clientHeight / 2; });
      }
    });
  })();

  /* =================================================================== 生图 Composer */
  function segValue(root, field) { const b = root.querySelector(`.seg[data-field="${field}"] button.active`); return b ? b.dataset.v : ""; }
  function segSet(root, field, v) { qsa(`.seg[data-field="${field}"] button`, root).forEach((b) => b.classList.toggle("active", b.dataset.v === String(v))); }
  document.addEventListener("click", (e) => {
    const b = e.target.closest(".seg button[data-v]");
    if (!b || b.closest("#idleSeg") || b.closest("#preferSeg")) return;
    qsa("button", b.parentElement).forEach((x) => x.classList.toggle("active", x === b));
    b.parentElement.dispatchEvent(new CustomEvent("segchange", { bubbles: true, detail: { field: b.parentElement.dataset.field, value: b.dataset.v } }));
  });
  function autoGrow(ta) { ta.style.height = "auto"; ta.style.height = Math.min(320, ta.scrollHeight + 2) + "px"; }
  qsa(".composer textarea").forEach((ta) => ta.addEventListener("input", () => autoGrow(ta)));

  const Composer = {
    root: $("imgComposer"),
    async loadLoras() {
      const res = await api("/api/studio/loras");
      if (!res.ok) return;
      this.loras = res.loras || [];
      $("imgLoraChips").innerHTML = this.loras.filter((l) => l.category !== "character").map((l) => {
        const key = l.file.replace(/\.safetensors$/i, "");
        return `<button type="button" data-lora="${esc(key)}" data-w="${esc(l.strength ?? 0.4)}" title="${esc((l.notes || "") + (l.triggers && l.triggers.length ? " · 触发词 " + l.triggers.join(", ") : ""))}">＋ ${esc(l.name.split("|")[0].replace(/\[.*?\]/g, "").trim().slice(0, 26))}</button>`;
      }).join("");
      Studio.renderLoraTable(this.loras);
    },
    payload() {
      const v = (id) => ($(id).value || "").trim();
      return {
        prompt: v("imgPrompt"),
        mode: segValue(this.root, "mode") || "self",
        aspect: segValue(this.root, "aspect") || "1:1",
        preset: v("imgPreset"), outfit: v("imgOutfit") || "auto", expand: v("imgExpand"),
        refine: Number($("imgRefine").value || 0) || 0, steps: v("imgSteps"), seed: v("imgSeed"),
        char_strength: v("imgCharStrength"), loras: v("imgLoras"), editorial_motif: v("imgMotif"), editorial_text: v("imgMotifText"),
      };
    },
    fill(m) {
      const p = m.params || {};
      $("imgPrompt").value = m.prompt || m.final_prompt || ""; autoGrow($("imgPrompt"));
      if (p.mode === "self" || p.mode === "free") segSet(this.root, "mode", p.mode);
      if (p.aspect) segSet(this.root, "aspect", p.aspect);
      $("imgPreset").value = ["clean_char", "kazutake_soft", "retro_cel", "editorial_sharp"].includes(p.preset) ? p.preset : "";
      $("imgOutfit").value = ["casual", "maid", "original"].includes(p.outfit) ? p.outfit : "auto";
      $("imgSteps").value = p.steps || ""; $("imgSeed").value = p.seed || "";
      $("imgRefine").value = p.refine_denoise || 0; $("imgRefine").dispatchEvent(new Event("input"));
      const styleLoras = (m.loras || []).filter((l) => !/whale_girl|deepseek/i.test(l.name));
      $("imgLoras").value = styleLoras.map((l) => `${l.name.replace(/\.safetensors$/i, "")}:${Number(l.strength ?? 0.4).toFixed(2)}`).join(", ");
      $("imgExpand").value = "off";
      $("imgAdvanced").hidden = false;
      toast("已载入这组参数（种子已锁定，可只改一个变量对比）");
      setTimeout(() => $("imgPrompt").focus(), 200);
    },
    async submit() {
      const p = this.payload();
      if (!p.prompt && !p.editorial_motif) { toast("先写下画面描述吧"); $("imgPrompt").focus(); return; }
      const btn = $("btnImgGenerate"); btn.disabled = true;
      const r = await api("/api/create/image", p);
      btn.disabled = false;
      if (!r.ok) { toast(r.error || "提交失败"); return; }
      Jobs.track(r.job);
      toast(Studio.isOn() ? "已提交，热机约 15 秒出图" : "已提交，正在唤醒云端 GPU（约 1–3 分钟）");
      Studio.poll();
    },
  };
  $("btnImgGenerate").addEventListener("click", () => Composer.submit());
  $("imgPrompt").addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") Composer.submit(); });
  $("btnImgAdvanced").addEventListener("click", () => { $("imgAdvanced").hidden = !$("imgAdvanced").hidden; });
  $("imgRefine").addEventListener("input", (e) => { const v = Number(e.target.value); $("imgRefineVal").textContent = v ? v.toFixed(2) : "关"; });
  $("imgLoraChips").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-lora]"); if (!b) return;
    const cur = $("imgLoras").value.split(",").map((s) => s.trim()).filter(Boolean).filter((s) => s.toLowerCase() !== "none");
    if (cur.some((s) => s.split(":")[0] === b.dataset.lora)) { toast("已经加过这个 LoRA 了"); return; }
    cur.push(`${b.dataset.lora}:${Number(b.dataset.w || 0.4).toFixed(2)}`);
    $("imgLoras").value = cur.join(", ");
  });

  /* =================================================================== 生视频 Composer */
  const VideoComposer = {
    root: $("vidComposer"), first: null, last: null,
    mode() { return segValue(this.root, "vmode") || "i2v"; },
    applyMode() {
      const m = this.mode();
      $("vcFrames").hidden = m !== "i2v";
      $("vcDrawPrompt").hidden = m !== "draw";
      $("vcPrompt").placeholder = m === "t2v"
        ? "完整描述画面、动作、镜头与声音（可写分镜时间轴）：例如「黄昏海边，小汐赤脚踩浪奔跑回头笑…[0-2s] 侧跟拍…Audio: 海浪与笑声」"
        : "描述动作、镜头与声音：例如「镜头缓缓推近，她眨眼微笑，海风吹起长发与裙摆。Audio: 轻柔海浪声与钢琴」";
    },
    setFrame(slot, m) {
      this[slot] = m;
      const el = $(slot === "first" ? "vcFirstSlot" : "vcLastSlot");
      if (m) {
        el.innerHTML = `<img src="${esc(m.thumb_url || `/api/media/thumb/${m.id}`)}" alt="" /><span class="fs-clear" data-clear="${slot}">×</span>`;
        if (slot === "first" && m.width && m.height) {
          const r = m.width / m.height;
          const best = [["16:9", 16 / 9], ["9:16", 9 / 16], ["1:1", 1], ["4:3", 4 / 3], ["3:4", 3 / 4]].sort((a, b) => Math.abs(a[1] - r) - Math.abs(b[1] - r))[0][0];
          segSet(this.root, "vaspect", best);
        }
        segSet(this.root, "vmode", "i2v"); this.applyMode();
      } else {
        el.innerHTML = `<span class="fs-empty"><svg class="ic"><use href="#i-plus"/></svg>${slot === "first" ? "选择首帧" : "尾帧（可选）"}</span>`;
      }
    },
    async submit() {
      const m = this.mode();
      const prompt = $("vcPrompt").value.trim();
      if (!prompt) { toast("写下动作、镜头与声音描述吧"); $("vcPrompt").focus(); return; }
      if (m === "i2v" && !this.first) { toast("图生视频需要先选一张首帧"); Picker.open("first"); return; }
      if (m === "draw" && !$("vcDrawPrompt").value.trim()) { toast("先描述要画的静态首帧"); $("vcDrawPrompt").focus(); return; }
      const body = {
        prompt, aspect: segValue(this.root, "vaspect") || "16:9", duration: Number($("vcDuration").value || 5),
        turbo: Number(segValue(this.root, "turbo") || 8), quality: segValue(this.root, "quality") || "std", seed: $("vcSeed").value.trim(),
      };
      if (m === "i2v") { body.first_frame_id = this.first.id; if (this.last) body.last_frame_id = this.last.id; }
      if (m === "draw") { body.draw_first = true; body.draw_prompt = $("vcDrawPrompt").value.trim(); }
      const btn = $("btnVidGenerate"); btn.disabled = true;
      const r = await api("/api/create/video", body);
      btn.disabled = false;
      if (!r.ok) { toast(r.error || "提交失败"); return; }
      Jobs.track(r.job);
      toast("视频任务已提交，完成后会出现在影像页");
      Studio.poll();
    },
  };
  $("vidComposer").addEventListener("segchange", (e) => { if (e.detail.field === "vmode") VideoComposer.applyMode(); });
  $("vcDuration").addEventListener("input", (e) => { $("vcDurVal").textContent = `${e.target.value}s`; });
  $("vcFrames").addEventListener("click", (e) => {
    const clr = e.target.closest("[data-clear]");
    if (clr) { e.stopPropagation(); VideoComposer.setFrame(clr.dataset.clear, null); return; }
    const slot = e.target.closest(".frame-slot"); if (slot) Picker.open(slot.dataset.slot);
  });
  $("vcHelperChips").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-add]"); if (!b) return;
    const ta = $("vcPrompt"); ta.value = (ta.value + b.dataset.add).replace(/^\s+/, ""); autoGrow(ta); ta.focus();
  });
  $("btnVidGenerate").addEventListener("click", () => VideoComposer.submit());

  const Picker = {
    slot: "first", items: [],
    async open(slot) {
      this.slot = slot; $("framePicker").hidden = false; $("pickerSearch").value = "";
      await this.load("");
    },
    close() { $("framePicker").hidden = true; },
    async load(q) {
      const res = await api(`/api/media/list?kind=image&limit=120&q=${encodeURIComponent(q)}`);
      this.items = res.items || [];
      $("pickerGrid").innerHTML = this.items.length
        ? this.items.map((it) => `<button data-id="${esc(it.id)}" title="${esc(it.title)}"><img loading="lazy" src="${esc(it.thumb_url)}" alt="" /></button>`).join("")
        : `<div class="empty-mini">画廊里还没有图片，先去画一张吧</div>`;
    },
  };
  $("framePicker").addEventListener("click", (e) => {
    if (e.target.closest("[data-picker-close]")) { Picker.close(); return; }
    const b = e.target.closest("button[data-id]"); if (!b) return;
    const it = Picker.items.find((x) => x.id === b.dataset.id);
    if (Picker.slot === "qzone") QZone.setGalleryItem(it);
    else VideoComposer.setFrame(Picker.slot, it);
    Picker.close();
  });
  let pickT = null;
  $("pickerSearch").addEventListener("input", (e) => { clearTimeout(pickT); pickT = setTimeout(() => Picker.load(e.target.value.trim()), 260); });

  /* =================================================================== 任务托盘 */
  const Jobs = {
    known: new Map(), dismissed: new Set(LS.get("dismissedJobs", [])), timer: null,
    track(job) { if (job) { this.known.set(job.id, job); this.render(); this.poll(); } },
    async poll() {
      clearTimeout(this.timer);
      const res = await api("/api/studio/jobs?limit=12");
      if (res.ok) {
        for (const j of res.jobs) {
          const prev = this.known.get(j.id);
          if (prev && prev.status !== j.status && (j.status === "done" || j.status === "error")) this.finished(j);
          this.known.set(j.id, j);
        }
        this.render();
        Studio.renderJobs(res.jobs);
      }
      const active = [...this.known.values()].some((j) => j.status === "queued" || j.status === "running");
      this.timer = setTimeout(() => this.poll(), active ? 2000 : 15000);
    },
    finished(j) {
      if (j.status === "done") {
        const ids = [j.result && j.result.media_id, j.result && j.result.keyframe_media_id].filter(Boolean);
        toast(`${j.label}完成 · 用时 ${fmtSec(j.elapsed)}`);
        Lib.refreshAfterJob(ids);
        setTimeout(() => { this.dismissed.add(j.id); this.render(); }, 15000);
      } else {
        toast(`${j.label}失败：${(j.error || "").slice(0, 80)}`);
      }
    },
    render() {
      const tray = $("jobTray");
      const list = [...this.known.values()].filter((j) => !this.dismissed.has(j.id) && (j.status !== "done" || Date.now() / 1000 - (j.finished || 0) < 20)).slice(0, 4);
      tray.innerHTML = list.map((j) => {
        const icon = j.status === "done" ? "#i-image" : j.status === "error" ? "#i-x" : j.kind === "video" ? "#i-film" : "#i-wand";
        const sub = j.status === "queued" ? "排队中…" : j.status === "running" ? `生成中 · ${fmtClock(j.elapsed)}${!Studio.isOn() ? " · 唤醒云端中" : ""}` : j.status === "done" ? "完成，点击查看" : (j.error || "失败").slice(0, 60);
        return `<div class="job-card ${j.status}" data-job="${esc(j.id)}">
          <div class="jc-ring"><svg class="ic"><use href="${icon}"/></svg></div>
          <div class="jc-body"><b>${esc(j.label)}${j.prompt ? ` · ${esc(j.prompt.slice(0, 16))}` : ""}</b><span>${esc(sub)}</span></div>
          <button class="jc-x" data-dismiss="${esc(j.id)}" title="收起">×</button></div>`;
      }).join("");
    },
  };
  $("jobTray").addEventListener("click", async (e) => {
    const x = e.target.closest("[data-dismiss]");
    if (x) { e.stopPropagation(); Jobs.dismissed.add(x.dataset.dismiss); LS.set("dismissedJobs", [...Jobs.dismissed].slice(-60)); Jobs.render(); return; }
    const card = e.target.closest("[data-job]"); if (!card) return;
    const j = Jobs.known.get(card.dataset.job);
    if (j && j.status === "done" && j.result && j.result.media_id) {
      const res = await api(`/api/media/item/${j.result.media_id}`);
      if (res.ok) LB.open([res.item], 0);
    } else goto(j && j.kind === "video" ? "video" : "gallery");
  });

  Studio.renderJobs = function (jobs) {
    const run = jobs.filter((j) => j.status === "running").length, q = jobs.filter((j) => j.status === "queued").length;
    $("jobSummary").textContent = `运行 ${run} · 排队 ${q}`;
    $("studioJobs").innerHTML = jobs.length ? jobs.map((j) => `<div class="job-row"><b>${esc(j.label)}</b><span>${esc(j.prompt || "")}</span><em class="${esc(j.status)}">${{ queued: "排队", running: "生成中", done: "完成", error: "失败" }[j.status] || j.status}</em></div>`).join("") : `<div class="empty-mini">暂无任务</div>`;
  };
  Studio.renderLoraTable = function (loras) {
    const cat = { character: "角色", style: "画风", quality: "画质", concept: "概念" };
    $("loraTable").innerHTML = (loras || []).map((l) => `<div class="lora-row"><div class="lr-top"><b>${esc(l.name)}</b><span class="lr-cat">${esc(cat[l.category] || l.category || "LoRA")}</span></div>
      ${l.triggers && l.triggers.length ? `<div class="lr-trig">${esc(l.triggers.join(", "))}</div>` : ""}
      <div class="lr-note">${esc(l.notes || "")}${l.strength ? ` · 推荐 ${l.strength}` : ""}</div></div>`).join("") || `<div class="empty-mini">LoRA 目录为空</div>`;
  };

  /* =================================================================== ComfyUI 工作台 */
  const Comfy = {
    loadedUrl: "", hiddenAt: 0, tunnelAsked: 0,
    enter() { this.onStatus(Studio.st); Studio.poll(); },
    leave() {
      const f = $("comfyFrame");
      if (this.loadedUrl) { f.src = "about:blank"; f.hidden = true; this.loadedUrl = ""; }
    },
    onStatus(st) {
      if (currentTab !== "comfy" || !st) return;
      const s = Studio.state();
      const tag = $("comfyStateTag"); tag.className = `state-tag ${s.cls}`; tag.textContent = s.label;
      $("comfyStateSub").textContent = s.key === "running" ? `${fmtUptime(st.uptime_sec)} · ${st.price || ""}` : "";
      const f = $("comfyFrame"), empty = $("comfyEmpty");
      if (s.key === "running" && st.tunnel_ok && st.comfy_url) {
        if (this.loadedUrl !== st.comfy_url) { f.src = st.comfy_url; this.loadedUrl = st.comfy_url; }
        f.hidden = false; empty.hidden = true;
        return;
      }
      f.hidden = true; empty.hidden = false;
      if (this.loadedUrl && !(s.key === "running")) { f.src = "about:blank"; this.loadedUrl = ""; }
      const title = $("comfyEmptyTitle"), sub = $("comfyEmptySub"), btn = $("btnComfyEmptyStart");
      if (s.key === "running") {
        title.textContent = "正在连接画布…";
        sub.textContent = "实例已运行，正在建立加密 SSH 隧道并等待 ComfyUI 就绪。";
        btn.hidden = true;
        if (Date.now() - this.tunnelAsked > 20000 && st.phase !== "starting") { this.tunnelAsked = Date.now(); api("/api/studio/tunnel", {}); }
      } else if (s.key === "starting") {
        title.textContent = "云端画室正在醒来…"; sub.textContent = "正在开机并加载 ComfyUI（冷启动通常 1–3 分钟），好了会自动打开画布。"; btn.hidden = true;
      } else if (s.key === "stopping") {
        title.textContent = "正在关机…"; sub.textContent = "关机前会先同步 ComfyUI 手动作品到画廊。"; btn.hidden = true;
      } else if (s.key === "error") {
        title.textContent = "这次没能开机"; sub.textContent = (st.last_error || "").slice(0, 260) || "Spot 容量紧张，可稍后重试，或在「云端算力」切换计费方式。"; btn.hidden = false;
      } else {
        title.textContent = "云端画室正在休眠";
        sub.textContent = "开机后会在这里直接打开 ComfyUI 节点画布（生图 / 生视频都在这一个画布里，左侧 Workflows 面板已预置小汐的三个工作流）。离开本页会自动断开画布，闲置后云端自动关机停费。";
        btn.hidden = false;
      }
      $("comfyBootLog").innerHTML = (st.log || []).slice(-6).map((l) => `<div>${esc(l.t)} · ${esc(l.msg)}</div>`).join("");
    },
    async sync() {
      toast("正在从云端同步 ComfyUI 手动作品…");
      const r = await api("/api/media/sync_comfy", { max: 80 });
      if (!r.ok) { toast(r.error || "同步失败"); return; }
      toast(r.imported ? `已同步 ${r.imported} 个新作品到画廊` : "没有新的手动作品");
      if (r.imported) Lib.refreshAfterJob(r.ids || []);
    },
  };
  $("btnComfySync").addEventListener("click", () => Comfy.sync());
  $("btnComfyPopout").addEventListener("click", () => {
    const st = Studio.st;
    if (st && st.comfy_url) window.open(st.comfy_url, "_blank", "noopener");
    else toast("画布尚未连接，请先开机");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) Comfy.hiddenAt = Date.now();
    else if (Comfy.hiddenAt && Date.now() - Comfy.hiddenAt > 10 * 60 * 1000 && currentTab === "comfy") { Comfy.leave(); Comfy.onStatus(Studio.st); }
  });
  setInterval(() => { if (document.hidden && Comfy.loadedUrl && Date.now() - Comfy.hiddenAt > 10 * 60 * 1000) Comfy.leave(); }, 60000);

  /* =================================================================== 首页 */
  const Home = {
    greet() {
      const h = new Date().getHours();
      const g = h < 5 ? "夜深了，老大" : h < 9 ? "早上好，老大" : h < 12 ? "上午好，老大" : h < 14 ? "中午好，老大" : h < 18 ? "下午好，老大" : h < 23 ? "晚上好，老大" : "夜深了，老大";
      $("homeGreeting").textContent = g;
      $("homeKicker").textContent = new Date().toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" });
    },
    async refresh() {
      this.greet();
      const res = await api("/api/media/list?limit=14");
      if (!res.ok) return;
      Lib.renderStats(res);
      $("homeStatToday").textContent = res.today || 0;
      $("galStatToday").textContent = res.today || 0;
      const strip = $("homeRecentStrip");
      strip.innerHTML = res.items.length ? res.items.map((it) => `<div class="recent-item" data-id="${esc(it.id)}" title="${esc(it.title)}">
          <img loading="lazy" src="${esc(it.thumb_url)}" alt="" />
          ${it.kind === "video" ? `<span class="m-badge ri-badge">▶ 视频</span>` : ""}</div>`).join("")
        : `<div class="empty-mini">还没有作品，去画廊画第一张吧</div>`;
      this.items = res.items;
    },
  };
  $("homeRecentStrip").addEventListener("click", (e) => {
    const c = e.target.closest(".recent-item"); if (!c || !Home.items) return;
    LB.open(Home.items, Home.items.findIndex((x) => x.id === c.dataset.id));
  });
  // 首页文案跟随小汐心情气泡
  const bubble = $("heroBubbleText");
  new MutationObserver(() => {
    const t = bubble.textContent.trim();
    if (t && !/正在连线/.test(t)) $("homeSub").textContent = t;
  }).observe(bubble, { childList: true, characterData: true, subtree: true });

  /* =================================================================== QQ 空间 */
  const QZone = {
    st: null,
    curImg: null, // { path, preview_url, source, label, media_id, topic_hint }
    pendingSrc: "",
    setImage(info) {
      this.curImg = info || null;
      const box = $("qzPreviewBox"), img = $("qzPreviewImg"), tag = $("qzImgTag");
      if (this.curImg && (this.curImg.preview_url || this.curImg.path)) {
        img.src = this.curImg.preview_url || `/api/media/file/${this.curImg.media_id}`;
        box.hidden = false;
        tag.textContent = `已选配图：${this.curImg.label || this.curImg.source || "本地图片"}`;
      } else {
        box.hidden = true; img.src = "";
        tag.textContent = "未配图（纯文字）";
      }
    },
    setGalleryItem(m) {
      if (!m) return;
      this.setImage({
        path: m.path || "",
        preview_url: m.url || m.thumb_url || `/api/media/file/${m.id}`,
        source: "gallery",
        label: `画廊 · ${m.title || m.id}`,
        media_id: m.id,
        topic_hint: `画廊作品《${m.title || ""}》：${(m.prompt || "").slice(0, 120)}`,
      });
      toast("已将画廊作品带入 QQ 空间发文台，可点「小汐看图配文」");
    },
    async refresh(includeRemote = true) {
      const res = await api(`/api/qzone/overview?remote=${includeRemote ? "1" : "0"}`);
      if (!res.ok) return;
      this.st = res;
      const s = res.settings || {};
      const drafts = res.pending_drafts || [];
      const badge = $("navQzoneBadge");
      if (badge) badge.textContent = drafts.length ? `审${drafts.length}` : String(res.remote_total || (res.posts || []).length || 0);
      if (!$("tab-qzone")) return;
      // 同步设置
      qsa("#qzModeSeg button").forEach((b) => b.classList.toggle("active", b.dataset.v === (s.mode || "master_only")));
      $("chkQzEnabled").checked = s.enabled !== false;
      $("chkQzAutoReply").checked = s.auto_reply_comments !== false;
      $("chkQzSrcReal").checked = s.source_real_assets !== false;
      $("chkQzSrcGallery").checked = s.source_gallery !== false;
      $("chkQzSrcAi").checked = s.source_ai_draw !== false;
      $("qzDailyVal").textContent = s.daily_limit || 2;
      const defRight = s.mode === "friends" ? "4" : "16";
      if ($("qzPostRight") && !this._rightTouched) $("qzPostRight").value = defRight;
      const modeZh = s.mode === "friends" ? "好友可见 (4)" : s.mode === "draft_confirm" ? "草稿先审核" : "仅主人可见 (16)";
      $("qzStatusLine").textContent = `当前模式：${modeZh} · 今日自主配额 ${res.today_auto_count || 0}/${s.daily_limit || 2} · 评论巡检仅回复主人 (${(res.master_uins || []).join(",")})`;
      if (!includeRemote) return;
      // 渲染待审核草稿
      const dCard = $("qzDraftsCard");
      if (drafts.length) {
        dCard.hidden = false;
        $("qzDraftCount").textContent = `${drafts.length} 条待审`;
        $("qzDraftsList").innerHTML = drafts.map((d) => {
          const prev = d.media_id ? `/api/media/thumb/${encodeURIComponent(d.media_id)}` : (d.images && d.images[0] ? `/api/qzone/media/${encodeURIComponent(d.images[0].split(/[\\/]/).pop())}` : "");
          return `<div class="qz-draft-card" data-did="${esc(d.id)}">
            <div class="qz-post-head"><span>📝 草稿 ${esc(d.id)} · ${esc(d.time || "")}</span><span class="qz-badge">${esc(d.image_label || d.image_source || "纯文字")}</span></div>
            ${prev ? `<div class="qz-post-imgs"><img src="${esc(prev)}" alt="" /></div>` : ""}
            <textarea class="qz-draft-ta" rows="3">${esc(d.content || "")}</textarea>
            ${d.reason ? `<div class="muted small">💡 小汐念头：${esc(d.reason)}</div>` : ""}
            <div class="qz-post-foot">
              <button class="btn-chip tiny" data-qz-act="discard" data-did="${esc(d.id)}">丢弃</button>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button class="btn-v2 ghost" data-qz-act="approve-master" data-did="${esc(d.id)}" style="height:32px;padding:0 12px">🔒 仅主人发</button>
                <button class="btn-v2 primary" data-qz-act="approve-friends" data-did="${esc(d.id)}" style="height:32px;padding:0 12px">👥 好友可见发</button>
              </div>
            </div>
          </div>`;
        }).join("");
      } else {
        dCard.hidden = true;
      }
      // 渲染空间说说时间线
      const posts = res.posts || [];
      $("qzFeedMeta").textContent = res.remote_ok ? `共 ${res.remote_total || posts.length} 条说说` : `拉取异常：${res.remote_error || "未知"}`;
      $("qzFeedList").innerHTML = posts.length ? posts.map((p) => {
        const rightCls = p.ugc_right === 16 || p.ugc_right === 64 || p.is_private ? "priv" : (p.ugc_right === 4 ? "friends" : "");
        const toggleTo = (p.ugc_right === 16 || p.ugc_right === 64 || p.is_private) ? 4 : 16;
        const toggleTxt = toggleTo === 4 ? "改为好友可见" : "改为仅主人可见";
        return `<div class="qz-post-card" data-tid="${esc(p.tid)}">
          <div class="qz-post-head">
            <span>🕒 ${esc(p.time_str || "")}${p.image_source ? ` · ${esc(p.image_source)}` : ""}</span>
            <span class="qz-badge ${rightCls}">${esc(p.ugc_right_label || "已发布")}</span>
          </div>
          <div class="qz-post-body">${esc(p.content || "(纯图说说)")}</div>
          ${(p.images && p.images.length) ? `<div class="qz-post-imgs">${p.images.map((u) => `<img src="${esc(u)}" alt="" loading="lazy" onclick="window.open(this.src,'_blank')" />`).join("")}</div>` : ""}
          <div class="qz-post-foot">
            <button class="btn-chip tiny" data-qz-act="comments" data-tid="${esc(p.tid)}">💬 评论 (${p.comment_num || 0})</button>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button class="btn-chip tiny" data-qz-act="right" data-tid="${esc(p.tid)}" data-right="${toggleTo}">${toggleTxt}</button>
              <button class="btn-chip tiny danger" data-qz-act="delete" data-tid="${esc(p.tid)}">删除</button>
            </div>
          </div>
          <div class="qz-comments-box" id="qzc-${esc(p.tid)}" hidden></div>
        </div>`;
      }).join("") : `<div class="empty-mini">${res.remote_ok ? "空间里暂时还没有说说" : "SnowLuma 空间列表加载失败"}</div>`;
      // 渲染自动评论回复记录
      const reps = res.recent_replies || [];
      if (reps.length) {
        $("qzRepliesCard").hidden = false;
        $("qzReplyLog").innerHTML = reps.map((r) => `<div class="qz-c-item"><b>${esc(r.time || "")}</b> 老大：「${esc(r.master_comment || "")}」 → 小汐：「${esc(r.reply || "")}」</div>`).join("");
      } else {
        $("qzRepliesCard").hidden = true;
      }
    },
    async saveSettings(patch) {
      const r = await api("/api/qzone/settings", patch);
      if (!r.ok) { toast(r.error || "保存失败"); return; }
      toast("QQ 空间设置已保存");
      this.refresh(false);
    },
    async prepareSource(src) {
      if (src === "ai_draw" || src === "meme_text") {
        this.pendingSrc = src;
        $("qzDrawExtra").hidden = false;
        $("qzDrawBackend").hidden = src !== "ai_draw";
        $("qzDrawPrompt").placeholder = src === "meme_text" ? "输入举牌配字（≤10字，如：干饭第一名）…" : "输入新画画面描述（中英文皆可，留空小汐自由发挥）…";
        $("qzDrawPrompt").focus();
        return;
      }
      $("qzDrawExtra").hidden = true;
      toast("正在准备配图…");
      const r = await api("/api/qzone/prepare_image", { source: src });
      if (!r.ok) { toast(r.error || "取图失败"); return; }
      this.setImage(r);
      toast(`已准备好配图：${r.label || src}`);
    },
    async runPendingSrc() {
      const src = this.pendingSrc || "ai_draw";
      const val = $("qzDrawPrompt").value.trim();
      const btn = $("btnQzRunSrc"); btn.disabled = true; btn.textContent = "生成中…";
      toast(src === "ai_draw" ? "正在画空间配图（Colab 优先 / 503 自动回退 Gemini）…" : "正在生成大肥鱼举牌图…");
      const body = src === "meme_text"
        ? { source: "meme_text", meme_tpl: "举牌", meme_text: val || "今天也要吃大白饭" }
        : { source: "ai_draw", draw_prompt: val, draw_backend: $("qzDrawBackend").value };
      const r = await api("/api/qzone/prepare_image", body);
      btn.disabled = false; btn.textContent = "生成配图";
      if (!r.ok) { toast(r.error || "生成配图失败"); return; }
      this.setImage(r);
      $("qzDrawExtra").hidden = true;
      toast(`配图已就绪：${r.label || src}`);
    },
    async composeCaption() {
      const btn = $("btnQzCaption"); btn.disabled = true;
      toast("小汐正在看图想文案…");
      const r = await api("/api/qzone/compose_caption", {
        image_path: this.curImg ? this.curImg.path : "",
        media_id: this.curImg ? this.curImg.media_id : "",
        hint: $("qzTextInput").value.trim(),
        topic_hint: this.curImg ? this.curImg.topic_hint : "",
      });
      btn.disabled = false;
      if (!r.ok) { toast(r.error || "配文失败"); return; }
      $("qzTextInput").value = r.content || "";
      toast("小汐已写好配文，可微调后发布");
    },
    async autoCompose() {
      const btn = $("btnQzAutoDraft"); btn.disabled = true;
      toast("小汐正在翻今天的真实经历拟一条说说…");
      const r = await api("/api/qzone/auto_compose", { publish: false, source: "auto" });
      btn.disabled = false;
      if (!r.ok) { toast(r.error || "自主拟稿失败"); return; }
      $("qzTextInput").value = r.content || "";
      if (r.images && r.images.length) {
        this.setImage({ path: r.images[0], preview_url: r.preview_url || "", source: r.image_source, label: r.image_label, media_id: r.media_id, topic_hint: r.topic_label || "" });
      } else {
        this.setImage(null);
      }
      toast(r.reason ? `小汐拟好了（${r.reason}），检查下就能点发布` : "小汐已拟好一条说说，检查下就能发布");
    },
    async publish(asDraft = false) {
      const content = $("qzTextInput").value.trim();
      if (!content) { toast("先写点正文，或者点「小汐看图配文」吧"); $("qzTextInput").focus(); return; }
      const btn = asDraft ? $("btnQzSaveDraft") : $("btnQzPublish"); btn.disabled = true;
      const body = {
        content,
        images: this.curImg && this.curImg.path ? [this.curImg.path] : [],
        media_id: this.curImg ? (this.curImg.media_id || "") : "",
        image_source: this.curImg ? (this.curImg.source || "") : "none",
        image_label: this.curImg ? (this.curImg.label || "") : "纯文字",
        ugc_right: Number($("qzPostRight").value || 16),
        as_draft: asDraft,
      };
      const r = await api("/api/qzone/publish", body);
      btn.disabled = false;
      if (!r.ok) { toast(r.error || "操作失败"); return; }
      $("qzTextInput").value = "";
      this.setImage(null);
      toast(asDraft ? "已存入待审核草稿" : "QQ 空间说说发表成功！");
      this.refresh(true);
    },
    async loadComments(tid) {
      const box = $(`qzc-${tid}`); if (!box) return;
      if (!box.hidden) { box.hidden = true; return; }
      box.hidden = false; box.innerHTML = `<div class="muted small">正在读取评论区…</div>`;
      const r = await api(`/api/qzone/detail?tid=${encodeURIComponent(tid)}`);
      if (!r.ok) { box.innerHTML = `<div class="muted small">读取失败：${esc(r.error || "")}</div>`; return; }
      const comments = (r.detail && r.detail.comments) || [];
      const rows = comments.length ? comments.map((c) => {
        const sub = (c.replies || []).map((rp) => `<div class="qz-c-item" style="padding-left:14px">↳ <b>${esc(rp.name || rp.uin)}</b>：${esc(rp.content || "")}</div>`).join("");
        return `<div class="qz-c-item"><b>${esc(c.name || c.uin)}</b>：${esc(c.content || "")}</div>${sub}`;
      }).join("") : `<div class="muted small">暂时还没有评论</div>`;
      box.innerHTML = `${rows}<div class="qz-c-reply-form"><input type="text" placeholder="以小汐身份留一条评论…" /><button class="btn-chip tiny" data-qz-act="send-comment" data-tid="${esc(tid)}">发送</button></div>`;
    },
  };

  if ($("tab-qzone")) {
    $("qzModeSeg").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-v]"); if (!b) return;
      QZone.saveSettings({ mode: b.dataset.v });
    });
    $("chkQzEnabled").addEventListener("change", (e) => QZone.saveSettings({ enabled: e.target.checked }));
    $("chkQzAutoReply").addEventListener("change", (e) => QZone.saveSettings({ auto_reply_comments: e.target.checked }));
    $("chkQzSrcReal").addEventListener("change", (e) => QZone.saveSettings({ source_real_assets: e.target.checked }));
    $("chkQzSrcGallery").addEventListener("change", (e) => QZone.saveSettings({ source_gallery: e.target.checked }));
    $("chkQzSrcAi").addEventListener("change", (e) => QZone.saveSettings({ source_ai_draw: e.target.checked }));
    $("qzPostRight").addEventListener("change", () => { QZone._rightTouched = true; });
    $("btnQzClearImg").addEventListener("click", () => QZone.setImage(null));
    $("btnQzRunSrc").addEventListener("click", () => QZone.runPendingSrc());
    $("btnQzCaption").addEventListener("click", () => QZone.composeCaption());
    $("btnQzAutoDraft").addEventListener("click", () => QZone.autoCompose());
    $("btnQzPublish").addEventListener("click", () => QZone.publish(false));
    $("btnQzSaveDraft").addEventListener("click", () => QZone.publish(true));
    $("btnQzRefresh").addEventListener("click", () => QZone.refresh(true));
    $("btnQzPollComments").addEventListener("click", async () => {
      toast("正在巡检小汐空间评论区…");
      const r = await api("/api/qzone/poll_comments", {});
      if (!r.ok) { toast(r.error || "巡检失败"); return; }
      const n = (r.replied || []).length;
      toast(n ? `已自动回复老大 ${n} 条空间评论！` : (r.seeded_first_run ? "已完成历史评论基线收录，后续新留言将自动回复" : "暂无需要回复的新留言"));
      QZone.refresh(true);
    });
    $("tab-qzone").addEventListener("click", async (e) => {
      const pick = e.target.closest("[data-qz-pick]");
      if (pick) { Picker.open("qzone"); return; }
      const srcBtn = e.target.closest("[data-qz-src]");
      if (srcBtn) { QZone.prepareSource(srcBtn.dataset.qzSrc); return; }
      const actBtn = e.target.closest("[data-qz-act]");
      if (!actBtn) return;
      const act = actBtn.dataset.qzAct;
      if (act === "comments") { QZone.loadComments(actBtn.dataset.tid); return; }
      if (act === "send-comment") {
        const inp = actBtn.parentElement.querySelector("input");
        const txt = (inp && inp.value || "").trim();
        if (!txt) return;
        actBtn.disabled = true;
        const r = await api("/api/qzone/post/comment", { tid: actBtn.dataset.tid, content: txt });
        actBtn.disabled = false;
        if (!r.ok) { toast(r.error || "评论失败"); return; }
        toast("评论已发送");
        $(`qzc-${actBtn.dataset.tid}`).hidden = true;
        QZone.loadComments(actBtn.dataset.tid);
        return;
      }
      if (act === "right") {
        const r = await api("/api/qzone/post/right", { tid: actBtn.dataset.tid, ugc_right: Number(actBtn.dataset.right) });
        if (!r.ok) { toast(r.error || "修改权限失败"); return; }
        toast(`已改为：${r.ugc_right_label || r.ugc_right}`);
        QZone.refresh(true);
        return;
      }
      if (act === "delete") {
        if (!confirm("确定要从 QQ 空间删除这条说说吗？")) return;
        const r = await api("/api/qzone/post/delete", { tid: actBtn.dataset.tid });
        if (!r.ok) { toast(r.error || "删除失败"); return; }
        toast("说说已删除");
        QZone.refresh(true);
        return;
      }
      if (act === "discard") {
        const r = await api("/api/qzone/draft/discard", { id: actBtn.dataset.did });
        if (r.ok) { toast("草稿已丢弃"); QZone.refresh(true); }
        return;
      }
      if (act === "approve-master" || act === "approve-friends") {
        const card = actBtn.closest(".qz-draft-card");
        const ta = card && card.querySelector(".qz-draft-ta");
        actBtn.disabled = true;
        const r = await api("/api/qzone/draft/approve", {
          id: actBtn.dataset.did,
          content: ta ? ta.value.trim() : "",
          mode: act === "approve-friends" ? "friends" : "master_only",
        });
        actBtn.disabled = false;
        if (!r.ok) { toast(r.error || "发表失败"); return; }
        toast("草稿已正式发表到 QQ 空间！");
        QZone.refresh(true);
      }
    });
  }

  // 灯箱触屏左右滑动切换
  (function lbTouchSwipe() {
    const stage = $("lbStage");
    if (!stage) return;
    let sx = 0, sy = 0, tracking = false;
    stage.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1 || $("lbMedia").classList.contains("zoomed")) { tracking = false; return; }
      sx = e.touches[0].clientX; sy = e.touches[0].clientY; tracking = true;
    }, { passive: true });
    stage.addEventListener("touchend", (e) => {
      if (!tracking || !e.changedTouches.length) return;
      tracking = false;
      const dx = e.changedTouches[0].clientX - sx;
      const dy = e.changedTouches[0].clientY - sy;
      if (Math.abs(dx) > 54 && Math.abs(dx) > Math.abs(dy) * 1.4) {
        LB.step(dx < 0 ? 1 : -1);
      }
    }, { passive: true });
  })();

  /* =================================================================== 小汐的手机（双通道 + 自主闭环） */
  const Phone = {
    pollT: null,
    loadedCfg: false,
    whitelist: [],
    async refresh(probe = false) {
      if (!$("tab-phone")) return;
      const r = await api(`/api/phone/status?probe=${probe ? 1 : 0}`);
      if (!r.ok) return;
      this.render(r);
      const running = Boolean(r.runtime && r.runtime.running);
      clearTimeout(this.pollT);
      if (running || currentTab === "phone") {
        this.pollT = setTimeout(() => this.refresh(false), running ? 2000 : 10000);
      }
    },
    renderWhitelist() {
      const box = $("phoneWlTags");
      if (!box) return;
      if (!this.whitelist.length) {
        box.innerHTML = `<span class="muted small">暂未添加白名单 App · 连上手机点上方「扫描」勾选或手动添加</span>`;
        return;
      }
      box.innerHTML = this.whitelist.map((x, idx) => `
        <span class="phone-wl-chip" title="${esc(x.package)}${x.hint ? " · " + esc(x.hint) : ""}">
          <b>${esc(x.name || x.package)}</b>
          <small>${esc(x.package)}</small>
          <button type="button" data-wl-del="${idx}" aria-label="移除">×</button>
        </span>`).join("");
    },
    renderGameSouls(games) {
      const box = $("phoneGameSoulsList");
      if (!box) return;
      const arr = Array.isArray(games) ? games : [];
      if ($("phoneGameSoulCount")) $("phoneGameSoulCount").textContent = `${arr.length} 款游戏`;
      if (!arr.length) {
        box.innerHTML = `<div class="empty-mini">还没有游戏档案 · 玩过一次游戏或点上面「查攻略」后，这里会自动长出她的角色心动档案和攻略笔记本</div>`;
        return;
      }
      box.innerHTML = arr.map((g) => {
        const chars = (g.characters || []).slice(0, 6);
        const guides = (g.guides || []).slice(0, 4);
        const stories = (g.story_log || []).slice(0, 3);
        const gachas = (g.gacha_log || []).slice(0, 3);
        const oqs = (g.open_questions || []).filter((q) => q && !q.resolved && q.question).slice(0, 4);
        return `<div class="pgs-card">
          <div class="pgs-head">
            <b>${esc(g.name || g.slug)}</b>
            <span class="pj-tag">已玩 ${esc(g.sessions_count || 0)} 次</span>
            <span class="muted small">${esc(g.updated_time || "")}</span>
          </div>
          ${g.next_goal ? `<div class="pgs-line">🎯 <b>下次想干：</b>${esc(g.next_goal)}</div>` : ""}
          ${oqs.length ? `<div class="pgs-sec"><div class="pgs-sub">❓ 待局外查攻略 (${oqs.length})</div>${oqs.map((q) => `<div class="pgs-note">· ${esc(q.question)}</div>`).join("")}</div>` : ""}
          ${chars.length ? `<div class="pgs-sec"><div class="pgs-sub">💗 认识与喜欢的角色</div><div class="pgs-chips">${chars.map((c) => `<span class="pgs-char ${c.is_oshi ? "oshi" : ""}" title="${esc(c.impression || "")}">${c.is_oshi ? "★ " : ""}${esc(c.name)} · ${esc(c.affection ?? 55)}</span>`).join("")}</div></div>` : ""}
          ${guides.length ? `<div class="pgs-sec"><div class="pgs-sub">📚 自己查到的攻略笔记 (${guides.length})</div>${guides.map((x) => `<div class="pgs-note"><b>[${esc(x.query || "笔记")}]</b> ${esc((x.takeaway || "").slice(0, 140))}${(x.takeaway || "").length > 140 ? "…" : ""}</div>`).join("")}</div>` : ""}
          ${gachas.length ? `<div class="pgs-sec"><div class="pgs-sub">✨ 抽卡自主决定与战绩</div>${gachas.map((x) => `<div class="pgs-note">${esc(x.time || "")} ${esc(x.target || "")} ${x.decision ? `(${esc(x.decision)})` : ""} ${esc(x.reason || "")} ${esc(x.result || "")}</div>`).join("")}</div>` : ""}
          ${stories.length ? `<div class="pgs-sec"><div class="pgs-sub">📖 剧情感悟</div>${stories.map((x) => `<div class="pgs-note">${esc(x.time || "")} ${esc(x.note || "")}</div>`).join("")}</div>` : ""}
        </div>`;
      }).join("");
    },
    renderJournal(j) {
      const list = $("phoneJournalList");
      if (!list) return;
      const entries = (j && j.entries) || [];
      if ($("phoneJournalCount")) $("phoneJournalCount").textContent = `${entries.length} 条`;
      if (!entries.length) {
        list.innerHTML = `<div class="empty-mini">还没有刷手机记录 · 玩完后小汐主脑会亲眼看图写下吐槽并记入长期记忆</div>`;
        return;
      }
      list.innerHTML = entries.slice(0, 10).map((e) => {
        const kindTag = e.kind === "off_game_guide" ? "局外查攻略" : (e.autonomous ? "自主玩耍" : "老大交代");
        const durTag = Number(e.duration_sec || 0) >= 30 ? `<span class="pj-tag">玩了 ${(Number(e.duration_sec) / 60).toFixed(1)} 分</span>` : "";
        return `
        <div class="phone-j-item">
          ${e.screenshot_url ? `<img class="pj-thumb" src="${esc(e.screenshot_url)}" alt="" loading="lazy" />` : ""}
          <div class="pj-body">
            <div class="pj-head">
              <b>${esc(e.app_name || "手机")}</b>
              <span class="pj-tag">${kindTag}</span>
              ${durTag}
              ${e.shared_qq ? `<span class="pj-tag shared">已发 QQ</span>` : ""}
              <span class="muted small">${esc(e.time || "")}</span>
            </div>
            <div class="pj-note">${esc(e.play_note || e.goal || "")}</div>
            ${e.learned && e.learned !== e.play_note ? `<div class="pj-learned">🧠 记住：${esc(e.learned)}</div>` : ""}
          </div>
        </div>`;
      }).join("");
    },
    render(data) {
      const rt = data.runtime || {};
      const pr = data.probe || null;
      const cfg = data.config || {};
      const navDot = $("navPhoneDot");
      const activeDot = $("phoneActiveDot");

      if (pr) {
        const online = Boolean(pr.online);
        const tr = pr.active_transport || "";
        if (navDot) navDot.className = "nav-dot" + (rt.running ? " busy" : online ? " on" : "");
        if (activeDot) activeDot.className = "phone-dot" + (rt.running ? " busy" : online ? " on" : "");
        $("phoneActiveTitle").textContent = online
          ? (tr === "mumu" ? `⚡ 电脑极速后台 · ${pr.active_label}` : tr === "adb" ? `🏠 在家模式 · ${pr.active_label}` : `🌐 外出模式 · ${pr.active_label}`)
          : "📱 本地 MuMu 与手机通道暂未连接";
        $("phoneActiveSub").textContent = online
          ? (tr === "mumu" ? "已走电脑 MuMu 12 共享内存 15ms 后台通道 + 本地 RapidOCR 标框，零抢鼠极速运行" : tr === "adb" ? "已走本机 USB/Wi-Fi ADB 通道" : "已自动切至远程 MCP 加密隧道")
          : "电脑端请启动 MuMu 模拟器 12；平板/手机请插 USB 或开启远程 MCP 隧道";

        const mumu = (pr.channels && pr.channels.mumu) || {};
        const adb = (pr.channels && pr.channels.adb) || {};
        const mcp = (pr.channels && pr.channels.mcp) || {};
        if ($("phoneChMumu")) $("phoneChMumu").classList.toggle("active", tr === "mumu");
        $("phoneChAdb").classList.toggle("active", tr === "adb");
        $("phoneChMcp").classList.toggle("active", tr === "mcp");
        if ($("phoneMumuState")) {
          $("phoneMumuState").textContent = mumu.online ? `在线 · ${mumu.ipc_ready ? "15ms IPC 极速后台" : "本地 ADB"}` : (mumu.installed ? "已安装 · 未启动" : "未安装");
        }
        if ($("phoneMumuDetail")) {
          $("phoneMumuDetail").textContent = mumu.online
            ? `${mumu.adb_address || ""} · 零抢鼠 + 本地 OCR 标框`
            : (mumu.reason || "安装 MuMu 12 到 D 盘后自动接入");
        }
        $("phoneAdbState").textContent = adb.online ? `在线 · ${adb.device_label || adb.serial}` : "未连接";
        $("phoneAdbDetail").textContent = adb.online
          ? (adb.portal_installed ? "已检测到 Portal 无障碍组件（支持高速 UI 树与中文）" : "原生 ADB 就绪（装 Portal / ADBKeyboard 后支持中文输入）")
          : (adb.reason || "未发现 USB/Wi-Fi 设备");
        $("phoneMcpState").textContent = mcp.online === true
          ? `在线 · ${mcp.tool_count || 0} 个 MCP 工具`
          : (mcp.configured ? (mcp.online === null ? "待命备份中" : "离线 / 不可达") : "未配置");
        $("phoneMcpDetail").textContent = mcp.reason || mcp.url || "在下方配置卡粘贴 HTTPS /mcp 链接即可启用";

        qsa("#phoneModeSeg button").forEach((b) => b.classList.toggle("active", b.dataset.pmode === (pr.mode || cfg.mode || "auto")));
      }
      if (data.maa && $("phoneMaaStatusLine")) {
        const ms = data.maa;
        const mrt = ms.runtime || {};
        $("phoneMaaStatusLine").textContent = mrt.running
          ? `⚡ MaaGakumasu 执行中：${mrt.label || mrt.task_kind}`
          : (ms.installed ? `✅ MaaGakumasu 就绪 (${ms.maa_dir})${mrt.summary ? " · " + mrt.summary : ""}` : "未检测到 MaaGakumasu");
      }

      // 截图画面
      const img = $("phoneSnapImg"), empty = $("phoneStageEmpty");
      if (rt.last_screenshot_url) {
        const src = `${rt.last_screenshot_url}${rt.last_screenshot_url.includes("?") ? "&" : "?"}t=${Math.floor(rt.finished_at || rt.started_at || Date.now())}`;
        if (img.dataset.rawUrl !== rt.last_screenshot_url) {
          img.src = src;
          img.dataset.rawUrl = rt.last_screenshot_url;
        }
        img.hidden = false;
        empty.hidden = true;
        $("phoneSnapMeta").textContent = `${rt.transport === "adb" ? "在家 ADB" : rt.transport === "mcp" ? "外出 MCP" : "最近画面"}${rt.device_label ? " · " + rt.device_label : ""}`;
      }

      // 任务状态与步骤轨迹
      const running = Boolean(rt.running);
      const badge = $("phoneTaskBadge");
      const runLabel = rt.continuous_flow
        ? `沉浸连玩 ${((Number(rt.elapsed_sec || 0)) / 60).toFixed(1)}m · 第${rt.current_step || 0}步`
        : `执行中 ${rt.current_step || 0}/${rt.max_steps || 14}`;
      const mapZh = { idle: "待命", running: runLabel, done: "已完成", failed: "未完成", stopped: "已中止", blocked: "安全拦截" };
      badge.textContent = mapZh[rt.status || "idle"] || rt.status || "待命";
      $("btnPhoneRun").disabled = running;
      $("btnPhoneStop").hidden = !running;

      const sumBox = $("phoneSummaryBox");
      if (rt.summary) {
        sumBox.hidden = false;
        sumBox.className = "phone-summary " + (rt.blocked_by_safety ? "warn" : rt.status === "done" ? "ok" : "");
        sumBox.textContent = (rt.blocked_by_safety ? "🛡️ " : rt.status === "done" ? "✅ " : "ℹ️ ") + rt.summary;
      } else {
        sumBox.hidden = true;
      }

      const steps = rt.steps || [];
      if (steps.length) {
        $("phoneStepsList").innerHTML = steps.map((s) => `
          <div class="phone-step-item">
            <span class="ps-num">#${esc(s.step)}</span>
            <div class="ps-body">
              <div class="ps-top"><b>${esc(s.action)}</b><span>${esc(s.thought || "")}</span>${s.model ? `<small class="muted">${esc(s.model)}</small>` : ""}</div>
              ${s.thinking ? `<div class="ps-think">🧠 ${esc(s.thinking)}</div>` : ""}
              ${s.detail ? `<div class="ps-detail">${esc(s.detail)}</div>` : ""}
            </div>
          </div>`).join("");
      }

      const j = data.journal || {};
      const acfg = (cfg && cfg.autonomous) || {};
      if ($("phoneAutoQuotaBadge")) {
        const playedMin = Math.round(Number(j.daily_play_sec || 0) / 60);
        const dailyMinCap = Number(acfg.daily_play_minutes ?? 0);
        const gCnt = Number(j.daily_guide_count || 0);
        const gCap = Number(acfg.daily_guide_limit ?? 0);
        const playPart = dailyMinCap > 0 ? `今日已玩 ${playedMin}/${dailyMinCap} 分` : `今日已玩 ${playedMin} 分（不限时）`;
        const guidePart = gCap > 0 ? `攻略 ${gCnt}/${gCap} 篇` : `攻略 ${gCnt} 篇（不限量）`;
        $("phoneAutoQuotaBadge").textContent = (running && rt.continuous_flow ? "🎮 连玩中 · " : "") + `${playPart} · ${guidePart}`;
      }
      this.renderJournal(j);
      if (data.game_souls) this.renderGameSouls(data.game_souls);

      if (!this.loadedCfg && cfg) {
        this.loadedCfg = true;
        if ($("cfgPhoneModel")) $("cfgPhoneModel").value = cfg.model || "deepseek-flash";
        if ($("cfgPhoneWifiAdb")) $("cfgPhoneWifiAdb").value = cfg.adb_wifi_host || "";
        if ($("cfgPhoneMcpUrl")) $("cfgPhoneMcpUrl").value = cfg.remote_mcp_url || "";
        if ($("cfgPhoneMcpToken")) $("cfgPhoneMcpToken").placeholder = cfg.remote_mcp_token_set ? "已保存 Token（留空保持不变）" : "粘贴手机 App 里的 Bearer Token";
        if ($("cfgPhoneMaxSteps")) $("cfgPhoneMaxSteps").value = cfg.max_steps || 14;
        if ($("cfgPhoneDeepThink")) $("cfgPhoneDeepThink").checked = cfg.deep_thinking !== false;
        if ($("cfgPhoneMcpProxy")) $("cfgPhoneMcpProxy").checked = cfg.remote_mcp_use_proxy !== false;
        if ($("cfgAutoEnabled")) $("cfgAutoEnabled").checked = Boolean(acfg.enabled);
        if ($("cfgAutoContinuous")) $("cfgAutoContinuous").checked = acfg.continuous_play !== false;
        if ($("cfgAutoOffGuide")) $("cfgAutoOffGuide").checked = acfg.off_game_guide_enabled !== false;
        if ($("cfgAutoShare")) $("cfgAutoShare").checked = acfg.allow_qq_share !== false;
        if ($("cfgAutoDailyMin")) $("cfgAutoDailyMin").value = Number(acfg.daily_play_minutes ?? 0);
        if ($("cfgAutoSessMin")) $("cfgAutoSessMin").value = Number(acfg.max_session_minutes ?? 0);
        if ($("cfgAutoCooldown")) $("cfgAutoCooldown").value = Number(acfg.cooldown_min ?? 30);
        if ($("cfgAutoGuideLimit")) $("cfgAutoGuideLimit").value = Number(acfg.daily_guide_limit ?? 0);
        if ($("cfgAutoShareThresh")) $("cfgAutoShareThresh").value = Number(acfg.share_threshold ?? 8);
        this.whitelist = Array.isArray(acfg.whitelist_apps) ? acfg.whitelist_apps.map((x) => ({ ...x })) : [];
        this.renderWhitelist();
      }
    },
    async snap() {
      toast("正在抓手机画面…");
      const r = await api("/api/phone/screenshot", {});
      if (!r.ok) { toast(r.error || "截屏失败"); return; }
      const img = $("phoneSnapImg");
      img.src = `${r.url}?t=${Date.now()}`;
      img.dataset.rawUrl = r.url;
      img.hidden = false;
      $("phoneStageEmpty").hidden = true;
      $("phoneSnapMeta").textContent = `${r.transport === "adb" ? "在家 ADB" : "外出 MCP"} · 刚刚刷新`;
      toast("已刷新手机画面");
    },
    async runTask() {
      const txt = ($("phoneTaskInput").value || "").trim();
      if (!txt) { toast("请先写下想让小汐在手机上做什么"); return; }
      const r = await api("/api/phone/task", { task: txt });
      if (!r.ok) { toast(r.error || "启动任务失败"); return; }
      toast(`小汐已接管手机（${r.transport === "adb" ? "在家 ADB" : "外出远程 MCP"}）`);
      this.refresh(false);
    },
    async stopTask() {
      await api("/api/phone/stop", {});
      toast("已发送紧急停止信号");
      this.refresh(false);
    },
  };

  if ($("tab-phone")) {
    $("btnPhoneRefresh").addEventListener("click", () => { Phone.refresh(true); toast("正在重新探测双通道…"); });
    $("btnPhoneSnapTop").addEventListener("click", () => Phone.snap());
    $("btnPhoneSnap").addEventListener("click", () => Phone.snap());
    $("btnPhoneRun").addEventListener("click", () => Phone.runTask());
    $("btnPhoneStop").addEventListener("click", () => Phone.stopTask());
    $("phoneModeSeg").addEventListener("click", async (e) => {
      const b = e.target.closest("button[data-pmode]"); if (!b) return;
      const r = await api("/api/phone/config", { mode: b.dataset.pmode });
      if (r.ok) { Phone.render(r); toast(`已切换通道模式：${b.textContent}`); }
    });
    $("phoneQuickChips").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-ptask]"); if (!b) return;
      $("phoneTaskInput").value = b.dataset.ptask;
      $("phoneTaskInput").focus();
    });
    $("tab-phone").addEventListener("click", async (e) => {
      const kb = e.target.closest("button[data-pkey]");
      if (!kb) return;
      kb.disabled = true;
      const r = await api("/api/phone/action", { action: kb.dataset.pkey });
      kb.disabled = false;
      if (!r.ok) { toast(r.error || "操作失败"); return; }
      if (r.screenshot && r.screenshot.url) {
        const img = $("phoneSnapImg");
        img.src = `${r.screenshot.url}?t=${Date.now()}`;
        img.dataset.rawUrl = r.screenshot.url;
        img.hidden = false;
        $("phoneStageEmpty").hidden = true;
      }
    });
    $("btnPhoneSaveCfg").addEventListener("click", async () => {
      const payload = {
        model: ($("cfgPhoneModel") && $("cfgPhoneModel").value) || "deepseek-flash",
        adb_wifi_host: ($("cfgPhoneWifiAdb").value || "").trim(),
        remote_mcp_url: ($("cfgPhoneMcpUrl").value || "").trim(),
        max_steps: Number($("cfgPhoneMaxSteps").value || 14),
        deep_thinking: Boolean($("cfgPhoneDeepThink") && $("cfgPhoneDeepThink").checked),
        remote_mcp_use_proxy: Boolean($("cfgPhoneMcpProxy").checked),
      };
      const tok = ($("cfgPhoneMcpToken").value || "").trim();
      if (tok) payload.remote_mcp_token = tok;
      const r = await api("/api/phone/config", payload);
      if (r.ok) {
        $("cfgPhoneMcpToken").value = "";
        Phone.loadedCfg = false;
        Phone.render(r);
        toast("双通道配置已保存并生效");
      } else {
        toast(r.error || "保存失败");
      }
    });
    $("btnPhoneTestMcp").addEventListener("click", async () => {
      const out = $("phoneMcpTestOut");
      out.textContent = "正在连接远程 MCP 并探测工具列表…";
      const r = await api("/api/phone/test_mcp", {
        remote_mcp_url: ($("cfgPhoneMcpUrl").value || "").trim(),
        remote_mcp_token: ($("cfgPhoneMcpToken").value || "").trim(),
        remote_mcp_use_proxy: Boolean($("cfgPhoneMcpProxy").checked),
      });
      if (r.ok) {
        out.textContent = `✅ 连接成功：${r.device_label || "MCP"}，发现 ${r.tool_count || 0} 个工具 (${(r.tools || []).slice(0, 6).join(", ")}…)`;
      } else {
        out.textContent = `❌ 连接失败：${r.reason || r.error || "无法连接"}`;
      }
    });
    if ($("phoneWlTags")) {
      $("phoneWlTags").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-wl-del]");
        if (!b) return;
        Phone.whitelist.splice(Number(b.dataset.wlDel), 1);
        Phone.renderWhitelist();
      });
    }
    if ($("btnPhoneAddWl")) {
      $("btnPhoneAddWl").addEventListener("click", () => {
        const name = ($("wlAddName").value || "").trim();
        const pkg = ($("wlAddPkg").value || "").trim();
        const hint = ($("wlAddHint").value || "").trim();
        if (!pkg) { toast("请填写应用包名（或先连手机点扫描）"); return; }
        if (!Phone.whitelist.some((x) => x.package === pkg)) {
          Phone.whitelist.push({ package: pkg, name: name || pkg.split(".").pop(), hint });
          Phone.renderWhitelist();
        }
        $("wlAddName").value = ""; $("wlAddPkg").value = ""; $("wlAddHint").value = "";
      });
    }
    if ($("btnPhoneScanApps")) {
      $("btnPhoneScanApps").addEventListener("click", async () => {
        const box = $("phoneScanBox");
        box.hidden = false;
        box.innerHTML = `<span class="muted small">正在扫描手机已安装的第三方 App…</span>`;
        const r = await api("/api/phone/apps");
        if (!r.ok || !(r.apps || []).length) {
          box.innerHTML = `<span class="muted small">⚠️ ${esc(r.error || "未扫到第三方 App（请先连上备用机）")}</span>`;
          return;
        }
        box.innerHTML = `<div class="pscan-grid">${r.apps.map((a) => {
          const checked = Phone.whitelist.some((x) => x.package === a.package);
          return `<label class="pscan-item"><input type="checkbox" data-scan-pkg="${esc(a.package)}" data-scan-name="${esc(a.name)}" ${checked ? "checked" : ""} /><span><b>${esc(a.name)}</b><small>${esc(a.package)}</small></span></label>`;
        }).join("")}</div>`;
      });
    }
    if ($("phoneScanBox")) {
      $("phoneScanBox").addEventListener("change", (e) => {
        const chk = e.target.closest("input[data-scan-pkg]");
        if (!chk) return;
        const pkg = chk.dataset.scanPkg, name = chk.dataset.scanName;
        if (chk.checked) {
          if (!Phone.whitelist.some((x) => x.package === pkg)) Phone.whitelist.push({ package: pkg, name, hint: "" });
        } else {
          Phone.whitelist = Phone.whitelist.filter((x) => x.package !== pkg);
        }
        Phone.renderWhitelist();
      });
    }
    if ($("btnPhoneSaveAuto")) {
      $("btnPhoneSaveAuto").addEventListener("click", async () => {
        const r = await api("/api/phone/config", {
          autonomous: {
            enabled: Boolean($("cfgAutoEnabled").checked),
            continuous_play: Boolean($("cfgAutoContinuous") ? $("cfgAutoContinuous").checked : true),
            off_game_guide_enabled: Boolean($("cfgAutoOffGuide") ? $("cfgAutoOffGuide").checked : true),
            allow_qq_share: Boolean($("cfgAutoShare").checked),
            daily_play_minutes: Number($("cfgAutoDailyMin") ? ($("cfgAutoDailyMin").value === "" ? 0 : $("cfgAutoDailyMin").value) : 0),
            max_session_minutes: Number($("cfgAutoSessMin") ? ($("cfgAutoSessMin").value === "" ? 0 : $("cfgAutoSessMin").value) : 0),
            cooldown_min: Number($("cfgAutoCooldown").value === "" ? 30 : $("cfgAutoCooldown").value),
            daily_guide_limit: Number($("cfgAutoGuideLimit") ? ($("cfgAutoGuideLimit").value === "" ? 0 : $("cfgAutoGuideLimit").value) : 0),
            share_threshold: Number($("cfgAutoShareThresh").value || 8),
            whitelist_apps: Phone.whitelist,
          },
        });
        if (r.ok) { Phone.loadedCfg = false; Phone.render(r); toast("自主玩手机与连玩设置已保存"); }
        else toast(r.error || "保存失败");
      });
    }
    if ($("btnPhonePlayNow")) {
      $("btnPhonePlayNow").addEventListener("click", async () => {
        const r = await api("/api/phone/autonomous/play_now", {});
        if (!r.ok) { toast(r.error || "触发失败"); return; }
        toast(`已通知小汐主脑去玩手机（${r.transport === "adb" ? "在家 ADB" : "外出 MCP"}），几秒内开始`);
        setTimeout(() => Phone.refresh(false), 3000);
      });
    }
    if ($("btnMumuLaunch")) {
      $("btnMumuLaunch").addEventListener("click", async () => {
        const r = await api("/api/phone/mumu/launch", {});
        if (!r.ok) { toast(r.error || "启动 MuMu 12 失败"); return; }
        toast("正在后台唤醒 MuMu 模拟器 12，约 10 秒后自动连上");
        setTimeout(() => Phone.refresh(true), 6000);
      });
    }
    if ($("phoneMumuBar")) {
      $("phoneMumuBar").addEventListener("click", async (e) => {
        const mb = e.target.closest("button[data-maa-run]");
        if (!mb) return;
        const r = await api("/api/phone/maa/run", { task_kind: mb.dataset.maaRun });
        if (!r.ok) { toast(r.error || "启动 MaaGakumasu 失败"); return; }
        toast(`已启动 MaaGakumasu 极速任务 (${mb.dataset.maaRun})！`);
        setTimeout(() => Phone.refresh(false), 2000);
      });
    }
    if ($("btnPhoneResearchGuide")) {
      $("btnPhoneResearchGuide").addEventListener("click", async () => {
        const gname = ($("guideGameName").value || "学园偶像大师").trim();
        const q = ($("guideQueryInput").value || "").trim();
        if (!q) { toast("请先写想让小汐查什么攻略或评测"); return; }
        const btn = $("btnPhoneResearchGuide");
        btn.disabled = true; btn.textContent = "查攻略中…";
        const r = await api("/api/phone/game_research", { game_name: gname, query: q });
        btn.disabled = false; btn.textContent = "🔍 查攻略记笔记";
        if (!r.ok) { toast(r.error || "查攻略失败"); return; }
        $("guideQueryInput").value = "";
        toast(`小汐已查完《${r.game}》攻略并记进笔记本！`);
        Phone.refresh(false);
      });
    }
  }

  /* =================================================================== B站放养 · 幕后偷看台 */
  const BiliLife = {
    filter: "",
    qrSessionId: "",
    qrTimer: null,
    pollTimer: null,
    loadedSettings: false,
    lastVideoSig: "",
    zones: {},
    ACTION_META: {
      watch: { label: "看片互动", cls: "sea" },
      comment: { label: "发了评论", cls: "pink" },
      reply: { label: "回复网友", cls: "indigo" },
      reply_skip: { label: "跳过回复", cls: "muted" },
      dynamic: { label: "发了动态", cls: "amber" },
      video_submit: { label: "新投稿待审", cls: "pink" },
      video_approved: { label: "已悄悄放行", cls: "green" },
      video_rejected: { label: "已模拟退回", cls: "muted" },
      privacy_blocked: { label: "隐私硬拦截", cls: "danger" },
      risk_pause: { label: "风控熔断", cls: "danger" },
      login: { label: "账号登录", cls: "green" },
      error: { label: "运行异常", cls: "danger" },
    },
    enter() {
      this.refresh(true, true);
      this.schedulePoll(6000);
    },
    leave() {
      this.stopQr();
      if (this.pollTimer) { clearTimeout(this.pollTimer); this.pollTimer = null; }
    },
    schedulePoll(ms) {
      if (this.pollTimer) clearTimeout(this.pollTimer);
      if (currentTab !== "bililife") return;
      this.pollTimer = setTimeout(() => this.refresh(false, false), ms);
    },
    stopQr() {
      if (this.qrTimer) { clearInterval(this.qrTimer); this.qrTimer = null; }
      this.qrSessionId = "";
    },
    async refresh(refreshAccount = false, forceVideoRebuild = false) {
      const url = `/api/bili_life/overview?refresh=${refreshAccount ? "1" : "0"}&action=${encodeURIComponent(this.filter || "")}`;
      const data = await api(url);
      if (!data || !data.ok) return;
      this.zones = data.zones || {};
      this.render(data, forceVideoRebuild);
      if (currentTab === "bililife") {
        this.schedulePoll(data.busy ? 2800 : 12000);
      }
    },
    render(data, forceVideoRebuild = false) {
      const badge = $("navBiliLifeBadge");
      const pendCnt = Number(data.pending_video_count || 0);
      if (badge) {
        badge.textContent = pendCnt > 0 ? `${pendCnt}待审` : (data.settings && data.settings.enabled ? "放养" : "待机");
      }
      if (!$("tab-bililife")) return;

      const acct = data.account || {};
      const st = data.state || {};
      const daily = st.daily || {};
      const sets = data.settings || {};

      // 顶部状态文案
      const statusParts = [];
      statusParts.push(acct.logged_in ? `已绑定小号「${acct.uname || acct.uid}」` : "尚未绑定 B 站小号");
      statusParts.push(sets.enabled ? (data.quiet_now ? `放养中（暂歇：${data.pause_reason || "休眠时段"}）` : "放养活跃中") : "放养暂停中");
      if (st.last_action_desc) statusParts.push(`最近：${st.last_action_desc}`);
      $("blStatusLine").textContent = statusParts.join(" · ");

      // 风险与忙碌横幅
      const riskEl = $("blRiskBanner");
      if (riskEl) {
        riskEl.hidden = !data.risk_paused;
        if (data.risk_paused) $("blRiskText").textContent = `⚠️ ${data.risk_reason || "触发 B 站风控暂停中"}`;
      }
      const busyEl = $("blBusyBanner");
      if (busyEl) {
        busyEl.hidden = !data.busy;
        if (data.busy) $("blBusyText").textContent = `小汐正在：${data.busy}…`;
      }

      // 账号信息区
      const faceImg = $("blAcctFace");
      const faceFb = $("blAcctFallback");
      if (acct.logged_in) {
        if (acct.face) {
          faceImg.src = acct.face;
          faceImg.hidden = false;
          faceFb.hidden = true;
        } else {
          faceImg.hidden = true;
          faceFb.hidden = false;
        }
        $("blAcctName").textContent = `${acct.uname || "B站小号"} (LV${acct.level || 0})`;
        $("blAcctSub").textContent = `UID ${acct.uid || "--"} · 粉丝 ${acct.follower || 0} · 关注 ${acct.following || 0}${acct.sign ? " · " + acct.sign : ""}`;
        $("btnBlLogout").hidden = false;
        const sp = $("btnBlOpenSpace");
        if (acct.space_url) { sp.href = acct.space_url; sp.hidden = false; } else { sp.hidden = true; }
      } else {
        faceImg.hidden = true;
        faceFb.hidden = false;
        $("blAcctName").textContent = "尚未登录 B 站小号";
        $("blAcctSub").textContent = "点下方按钮生成二维码，用手机 B 站登录小汐的小号扫一下即可直连家宽登录";
        $("btnBlLogout").hidden = true;
        $("btnBlOpenSpace").hidden = true;
      }

      // 守护进程心跳 + 总控开关
      const dp = $("blDaemonPill");
      if (dp) {
        dp.textContent = data.daemon_alive ? "● 放养守护进程在线" : "○ 守护进程未运行";
        dp.classList.toggle("alive", !!data.daemon_alive);
      }
      $("chkBlEnabled").checked = Boolean(sets.enabled);
      $("chkBlAutoDyn").checked = Boolean(sets.auto_dynamic !== false);
      $("chkBlAutoVid").checked = Boolean(sets.auto_create_video !== false);
      $("chkBlNotifyRisk").checked = Boolean(sets.notify_master_on_risk !== false);
      if (!this.loadedSettings || forceVideoRebuild) {
        $("inBlBrowseMin").value = sets.browse_interval_min ?? 32;
        $("inBlReplyMin").value = sets.reply_poll_min ?? 6;
        $("inBlCommentLim").value = sets.daily_comment_limit ?? 14;
        $("inBlDynLim").value = sets.daily_dynamic_limit ?? 4;
        $("inBlQuietS").value = sets.quiet_start_hour ?? 3;
        $("inBlQuietE").value = sets.quiet_end_hour ?? 8;
        this.loadedSettings = true;
      }

      // 今日统计 KPI 条
      const kpis = [
        ["逛站", daily.browse || 0],
        ["点赞", `${daily.like || 0}/${sets.daily_like_limit || 28}`],
        ["收藏", `${daily.fav || 0}/${sets.daily_fav_limit || 10}`],
        ["投币", `${daily.coin || 0}/${sets.daily_coin_limit || 4}`],
        ["关注", `${daily.follow || 0}/${sets.daily_follow_limit || 4}`],
        ["评论", `${daily.comment || 0}/${sets.daily_comment_limit || 14}`],
        ["回复", `${daily.reply || 0}/${sets.daily_reply_limit || 24}`],
        ["动态", `${daily.dynamic || 0}/${sets.daily_dynamic_limit || 4}`],
        ["短片", daily.video_draft || 0],
      ];
      $("blKpiRow").innerHTML = kpis.map(([k, v]) => `<span class="bl-kpi-chip"><span>${esc(k)}</span><b>${esc(v)}</b></span>`).join("");

      // 幕后待审投稿视频箱（防打断正在播放的视频和编辑中的输入框）
      $("blPendingPill").textContent = `${pendCnt} 待审`;
      const vids = Array.isArray(data.videos) ? data.videos : [];
      const sig = vids.map((v) => `${v.id}:${v.status}:${v.bvid || ""}:${v.reviewed_at || ""}`).join("|");
      if (forceVideoRebuild || sig !== this.lastVideoSig) {
        this.lastVideoSig = sig;
        this.renderVideos(vids);
      }

      // 幕后偷看实时时间轴
      const evs = Array.isArray(data.events) ? data.events : [];
      $("blEventsMeta").textContent = `最近 ${evs.length} 条记录`;
      this.renderEvents(evs);
    },
    renderVideos(vids) {
      const box = $("blVideosList");
      if (!box) return;
      if (!vids.length) {
        box.innerHTML = `<div class="empty-mini">还没有待审视频，点右上角「立刻做短片」或输入灵感方向，小汐就会自己写本子配音剪一支过来～</div>`;
        return;
      }
      const zoneEntries = Object.entries(this.zones || { 21: "生活 · 日常", 138: "生活 · 搞笑", 162: "生活 · 绘画", 47: "动画 · 短片/手书", 27: "动画 · 综合", 17: "游戏 · 单机" });
      box.innerHTML = vids.map((v) => {
        const st = v.status || "reviewing";
        const stMeta = st === "published"
          ? { text: `已悄悄放行上线 (${v.bvid || "已发布"})`, cls: "green" }
          : (st === "rejected"
            ? { text: `已模拟退回：${v.reject_reason || ""}`, cls: "muted" }
            : { text: "小汐以为 B 站审核中 · 等你拍板", cls: "pink" });
        const tagsStr = Array.isArray(v.tags) ? v.tags.join(", ") : String(v.tags || "");
        const zoneOpts = zoneEntries.map(([zid, zlbl]) => `<option value="${esc(zid)}"${Number(v.tid || 21) === Number(zid) ? " selected" : ""}>${esc(zlbl)}</option>`).join("");
        const scenesHtml = Array.isArray(v.scenes) && v.scenes.length
          ? `<details class="bl-scenes-details"><summary>查看分镜脚本（${v.scenes.length} 幕 · 配音 ${esc(v.tts_engine || "TTS")}）</summary><div class="bl-scenes-body">${v.scenes.map((s, i) => `<div><b>第 ${i + 1} 幕：</b>${esc(s.narration || "")}<span class="muted">（字幕：${esc(s.caption || "")}）</span></div>`).join("")}</div></details>`
          : "";
        return `
          <div class="bl-vid-card ${esc(st)}" data-vid-id="${esc(v.id)}">
            <div class="bl-vid-head">
              <span class="bl-tag ${stMeta.cls}">${esc(stMeta.text)}</span>
              <span class="muted small">${esc(v.time || "")} · ${esc(v.duration_sec || 0)}s</span>
            </div>
            <div class="bl-vid-player">
              <video controls preload="metadata" poster="${esc(v.cover_url || "")}" src="${esc(v.video_url || "")}"></video>
            </div>
            ${v.inner_thought ? `<div class="bl-thought">💭 小汐内心 OS：${esc(v.inner_thought)}</div>` : ""}
            ${scenesHtml}
            ${st === "reviewing" ? `
              <div class="bl-vid-form">
                <input type="text" class="bl-v-title" value="${esc(v.title || "")}" placeholder="视频标题" />
                <div class="bl-vid-row2">
                  <select class="bl-v-tid">${zoneOpts}</select>
                  <input type="text" class="bl-v-tags" value="${esc(tagsStr)}" placeholder="标签（逗号分隔）" />
                </div>
                <textarea class="bl-v-desc" rows="2" placeholder="视频简介">${esc(v.desc || "")}</textarea>
                <div class="bl-vid-actions">
                  <button class="btn-v2 primary" data-bl-approve="${esc(v.id)}">✅ 悄悄放行投稿（真上传 B 站）</button>
                  <button class="btn-v2 ghost" data-bl-reject="${esc(v.id)}">↩️ 模拟 B 站退回</button>
                  <button class="btn-v2 ghost" data-bl-delete="${esc(v.id)}" title="删除草稿">🗑️</button>
                </div>
              </div>
            ` : `
              <div class="bl-vid-readonly">
                <div><b>${esc(v.title || "")}</b> <span class="muted small">[${esc(v.zone_label || "")}]</span></div>
                <div class="muted small">${esc(v.desc || "")}</div>
                <div class="bl-vid-actions">
                  ${v.url && safeHttpUrl(v.url) !== "#" ? `<a class="btn-v2 primary" href="${esc(safeHttpUrl(v.url))}" target="_blank" rel="noopener noreferrer" style="text-decoration:none">打开 B 站视频 ↗</a>` : ""}
                  ${st === "rejected" ? `<button class="btn-v2 ghost" data-bl-approve="${esc(v.id)}">还是放行上传</button>` : ""}
                  <button class="btn-v2 ghost" data-bl-delete="${esc(v.id)}">删除记录</button>
                </div>
              </div>
            `}
          </div>
        `;
      }).join("");
    },
    renderEvents(evs) {
      const box = $("blEventsList");
      if (!box) return;
      if (!evs.length) {
        box.innerHTML = `<div class="empty-mini">还没有偷看记录，扫码登录并打开「放她去玩」后这里就会实时滚出小汐的一举一动～</div>`;
        return;
      }
      // 兼容旧日志：同一秒同一视频同时记录了 watch + comment 时自动合并去重，只留一条不刷屏
      const seenPair = new Set();
      const deduped = [];
      for (const e of evs) {
        if (e.action === "comment" && e.bvid) seenPair.add(`${e.bvid}:${e.ts}`);
      }
      for (const e of evs) {
        if (e.action === "watch" && e.bvid && seenPair.has(`${e.bvid}:${e.ts}`)) continue;
        deduped.push(e);
      }
      box.innerHTML = deduped.map((e) => {
        const m = this.ACTION_META[e.action] || { label: e.action || "动态", cls: "muted" };
        const ex = e.extra || {};
        const actualComment = String(ex.actual_comment || (e.action === "comment" ? (e.detail || "") : "")).trim();
        const isPublicDynOrRep = e.action === "reply" || e.action === "dynamic";
        const metaParts = [];
        if (ex.pub_str) metaParts.push(`发布 ${ex.pub_str}`);
        if (ex.owner) metaParts.push(`UP: ${ex.owner}`);
        if (ex.watch_mode) metaParts.push(ex.watch_mode);
        const metaRow = metaParts.length ? `<div class="muted small">${esc(metaParts.join(" · "))}</div>` : "";
        let mainHtml = "";
        if (actualComment) {
          mainHtml = `<div class="bl-public-box"><span class="bl-public-lbl">💬 实际发到 B 站评论区</span><div>${esc(actualComment)}</div></div>`;
        } else if (isPublicDynOrRep && e.detail) {
          const lbl = e.action === "dynamic" ? "📢 实际发到 B 站动态" : "💬 实际发出的 B 站回复";
          mainHtml = `<div class="bl-public-box"><span class="bl-public-lbl">${lbl}</span><div>${esc(e.detail)}</div></div>`;
        } else if (e.detail) {
          mainHtml = `<div class="bl-ev-detail">${esc(e.detail)}</div>`;
        }
        return `
          <div class="bl-ev-item${e.ok === false ? " fail" : ""}">
            <div class="bl-ev-top">
              <span class="bl-tag ${m.cls}">${esc(m.label)}</span>
              <span class="bl-ev-title">${esc(e.title || "")}</span>
              <span class="muted small bl-ev-time">${esc(e.time || "")}</span>
            </div>
            ${metaRow}
            ${mainHtml}
            ${e.inner_thought ? `<div class="bl-thought-sub">🔒 未发到 B 站 · 内心 OS：${esc(e.inner_thought)}</div>` : ""}
            ${e.target_url && safeHttpUrl(e.target_url) !== "#" ? `<div class="bl-ev-foot"><a href="${esc(safeHttpUrl(e.target_url))}" target="_blank" rel="noopener noreferrer">查看 B 站原页面（直达评论）↗</a></div>` : ""}
          </div>
        `;
      }).join("");
    },
    async startQr() {
      this.stopQr();
      const box = $("blQrBox");
      const statusEl = $("blQrStatus");
      box.hidden = false;
      $("blQrImg").src = "";
      statusEl.textContent = "正在直连 B 站生成扫码登录二维码…";
      const r = await api("/api/bili_life/qr/start", {});
      if (!r.ok) {
        statusEl.textContent = r.error || "生成失败";
        toast(r.error || "生成二维码失败");
        return;
      }
      this.qrSessionId = r.session_id;
      $("blQrImg").src = r.qr_data_uri;
      statusEl.textContent = "请打开手机 B 站（登录小汐的独立小号）扫描上方二维码";
      let ticks = 0;
      this.qrTimer = setInterval(async () => {
        ticks += 1;
        if (!this.qrSessionId || ticks > 75) {
          this.stopQr();
          statusEl.textContent = "二维码已超时，请重新点击生成";
          return;
        }
        const pr = await api("/api/bili_life/qr/poll", { session_id: this.qrSessionId });
        if (!pr.ok) {
          statusEl.textContent = pr.error || "轮询失败";
          this.stopQr();
          return;
        }
        statusEl.textContent = pr.message || pr.status || "检查中…";
        if (pr.status === "done") {
          this.stopQr();
          toast(pr.message || "B 站小号登录成功！");
          setTimeout(() => { box.hidden = true; }, 1800);
          this.refresh(true, false);
        } else if (pr.status === "timeout" || pr.status === "expired") {
          this.stopQr();
        }
      }, 2200);
    },
    async saveSettings(patch) {
      const r = await api("/api/bili_life/settings", patch);
      if (r.ok) {
        toast("B 站放养设置已保存");
        this.refresh(false, false);
      } else {
        toast(r.error || "保存失败");
      }
    },
    async trigger(action, hint = "") {
      const r = await api("/api/bili_life/trigger", { action, hint });
      if (!r.ok) {
        toast(r.error || "触发失败");
        return;
      }
      const names = { browse: "逛一轮 B 站并看片互动", reply_poll: "查消息并回复网友", dynamic: "构思并发布动态", create_video: "写本子配音剪辑小短片" };
      toast(`已通知小汐去${names[action] || action}，稍等片刻就会出现在下方偷看台`);
      this.schedulePoll(1800);
    },
  };

  if ($("tab-bililife")) {
    $("btnBlStartQr").addEventListener("click", () => BiliLife.startQr());
    $("btnBlRefresh").addEventListener("click", () => BiliLife.refresh(true, true));
    $("btnBlLogout").addEventListener("click", async () => {
      if (!confirm("确认退出小汐当前登录的 B 站小号并暂停放养？")) return;
      const r = await api("/api/bili_life/logout", {});
      if (r.ok) { toast("已退出 B 站小号"); BiliLife.refresh(false, false); }
    });
    $("btnBlClearRisk").addEventListener("click", async () => {
      const r = await api("/api/bili_life/clear_risk", {});
      if (r.ok) { toast("已解除风控暂停"); BiliLife.refresh(false, false); }
    });
    $("chkBlEnabled").addEventListener("change", (e) => BiliLife.saveSettings({ enabled: e.target.checked }));
    $("chkBlAutoDyn").addEventListener("change", (e) => BiliLife.saveSettings({ auto_dynamic: e.target.checked }));
    $("chkBlAutoVid").addEventListener("change", (e) => BiliLife.saveSettings({ auto_create_video: e.target.checked }));
    $("chkBlNotifyRisk").addEventListener("change", (e) => BiliLife.saveSettings({ notify_master_on_risk: e.target.checked }));
    $("btnBlSaveSettings").addEventListener("click", () => {
      BiliLife.saveSettings({
        browse_interval_min: Number($("inBlBrowseMin").value || 32),
        reply_poll_min: Number($("inBlReplyMin").value || 6),
        daily_comment_limit: Number($("inBlCommentLim").value || 14),
        daily_dynamic_limit: Number($("inBlDynLim").value || 4),
        quiet_start_hour: Number($("inBlQuietS").value || 3),
        quiet_end_hour: Number($("inBlQuietE").value || 8),
      });
    });
    $("btnBlBrowse").addEventListener("click", () => BiliLife.trigger("browse"));
    $("btnBlReply").addEventListener("click", () => BiliLife.trigger("reply_poll"));
    $("btnBlDynamic").addEventListener("click", () => BiliLife.trigger("dynamic"));
    $("btnBlCreateVideo").addEventListener("click", () => BiliLife.trigger("create_video"));
    $("btnBlCreateVideoHint").addEventListener("click", () => {
      const h = ($("inBlVideoHint").value || "").trim();
      $("inBlVideoHint").value = "";
      BiliLife.trigger("create_video", h);
    });
    $("blFilterBar").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-bl-filter]");
      if (!b) return;
      qsa("button[data-bl-filter]", $("blFilterBar")).forEach((x) => x.classList.toggle("active", x === b));
      BiliLife.filter = b.dataset.blFilter || "";
      BiliLife.refresh(false, false);
    });
    $("blVideosList").addEventListener("click", async (e) => {
      const btnApp = e.target.closest("button[data-bl-approve]");
      if (btnApp) {
        const vidId = btnApp.dataset.blApprove;
        const card = btnApp.closest(".bl-vid-card");
        const payload = { id: vidId };
        if (card) {
          const tEl = card.querySelector(".bl-v-title");
          const dEl = card.querySelector(".bl-v-desc");
          const tgEl = card.querySelector(".bl-v-tags");
          const zEl = card.querySelector(".bl-v-tid");
          if (tEl) payload.title = tEl.value.trim();
          if (dEl) payload.desc = dEl.value.trim();
          if (tgEl) payload.tags = tgEl.value.trim();
          if (zEl) payload.tid = Number(zEl.value || 21);
        }
        if (!confirm("确认悄悄放行这支视频，真正上传公开发布到小汐的 B 站账号？")) return;
        const oldTxt = btnApp.textContent;
        btnApp.disabled = true;
        btnApp.textContent = "正在真实上传 B 站…";
        const r = await api("/api/bili_life/video/approve", payload);
        btnApp.disabled = false;
        btnApp.textContent = oldTxt;
        if (r.ok) {
          toast(`已悄悄放行上传成功！BV=${r.bvid || ""}`);
          BiliLife.refresh(false, true);
        } else {
          toast(r.error || "上传 B 站失败");
        }
        return;
      }
      const btnRej = e.target.closest("button[data-bl-reject]");
      if (btnRej) {
        const vidId = btnRej.dataset.blReject;
        const reason = prompt("输入模拟 B 站审核退回理由（小汐会看到这条理由，不会知道是你退的）：", "B站审核退回：部分画面或字幕规范有待微调");
        if (reason === null) return;
        const r = await api("/api/bili_life/video/reject", { id: vidId, reason: reason.trim() });
        if (r.ok) {
          toast("已模拟 B 站审核退回，小汐以为被审稿打回了");
          BiliLife.refresh(false, true);
        } else {
          toast(r.error || "退回失败");
        }
        return;
      }
      const btnDel = e.target.closest("button[data-bl-delete]");
      if (btnDel) {
        if (!confirm("删除这条待审记录及本地临时视频文件？")) return;
        const r = await api("/api/bili_life/video/delete", { id: btnDel.dataset.blDelete });
        if (r.ok) { toast("已删除"); BiliLife.refresh(false, true); }
        else toast(r.error || "删除失败");
      }
    });
  }

  /* =================================================================== 小汐 <-> agy 姐姐专线 */
  const AgyChat = {
    pollTimer: null,
    lastSeq: -1,
    paused: false,
    enter() {
      this.refresh(true);
      this.schedulePoll(2500);
    },
    leave() {
      if (this.pollTimer) { clearTimeout(this.pollTimer); this.pollTimer = null; }
    },
    schedulePoll(ms = 2500) {
      if (this.pollTimer) clearTimeout(this.pollTimer);
      if (currentTab !== "agychat") return;
      this.pollTimer = setTimeout(() => this.refresh(false).then(() => this.schedulePoll(2500)), ms);
    },
    async refresh(forceScroll = false) {
      const r = await api("/api/agy_chat/overview?limit=80");
      if (!r || !r.ok) return;
      const st = r.state || {};
      this.paused = !!st.paused;
      const online = !!r.agy_online;
      const badge = $("navAgyChatBadge");
      if (badge) {
        badge.textContent = online ? `● ${r.total_seq || 0}` : String(r.total_seq || 0);
      }
      if (!$("tab-agychat")) return;
      const dot = $("acOnlineDot");
      if (dot) {
        dot.classList.toggle("online", online && !this.paused);
        dot.classList.toggle("paused", this.paused);
      }
      if ($("acOnlineTitle")) {
        if (this.paused) $("acOnlineTitle").textContent = "专线已暂停自动唤醒";
        else if (online) $("acOnlineTitle").textContent = "agy 姐姐在线待命中（实时 1~2 秒响应）";
        else $("acOnlineTitle").textContent = "agy 姐姐当前离线（留言会安全留在信箱，上线即处理）";
      }
      if ($("acOnlineSub")) {
        $("acOnlineSub").textContent = r.agy_status_note || "小汐在 QQ 私聊或自主活动里写 [ASK_AGY: ...] 即可随时敲门";
      }
      if ($("acHopsChip")) $("acHopsChip").textContent = `自动轮次 ${st.auto_hops || 0} / ${st.max_auto_hops || 5}`;
      if ($("acUnreadChip")) $("acUnreadChip").textContent = `待处理 ${(r.unread_for_agy || 0) + (r.unread_for_xiaoxi || 0)}`;
      if ($("acTotalChip")) $("acTotalChip").textContent = `共 ${r.total_seq || 0} 条`;
      if ($("btnAcTogglePause")) {
        $("btnAcTogglePause").textContent = this.paused ? "▶ 恢复自动回复" : "⏸ 暂停自动回复";
      }

      const stream = $("acStream");
      if (!stream) return;
      const msgs = Array.isArray(r.messages) ? r.messages : [];
      const curSeq = msgs.length ? Number(msgs[msgs.length - 1].seq || 0) : 0;
      if (!forceScroll && curSeq === this.lastSeq && stream.children.length) return;
      const nearBottom = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 90;
      this.lastSeq = curSeq;
      if (!msgs.length) {
        stream.innerHTML = `<div class="empty-mini">专线已就绪，等小汐来跟 agy 姐姐打第一声招呼吧～</div>`;
        return;
      }
      const whoMap = { xiaoxi: "🐋 小汐", agy: "✨ agy 姐姐", master: "👑 老大" };
      const isImgPath = (p) => /\.(png|jpe?g|webp|gif)$/i.test(String(p || ""));
      stream.innerHTML = msgs.map((m) => {
        const snd = m.sender || "xiaoxi";
        const atts = Array.isArray(m.attachments) ? m.attachments : [];
        const attHtml = atts.length ? `<div class="ac-atts">${atts.map((p) => {
          const url = `/api/agy_chat/file?path=${encodeURIComponent(p)}`;
          const fname = String(p).split(/[\\/]/).pop() || p;
          if (isImgPath(p)) {
            return `<a href="${url}" target="_blank" rel="noopener"><img class="ac-att-img" src="${url}" alt="${esc(fname)}" title="${esc(p)}" /></a>`;
          }
          return `<a class="ac-att-chip" href="${url}" target="_blank" rel="noopener" title="${esc(p)}">📎 ${esc(fname)}</a>`;
        }).join("")}</div>` : "";
        return `
          <div class="ac-msg ${esc(snd)}">
            <div class="ac-msg-meta">
              <span class="ac-msg-who">${esc(whoMap[snd] || snd)}</span>
              <span>#${esc(m.seq || "")}</span>
              <span>${esc(m.time || "")}</span>
            </div>
            <div class="ac-bubble">${esc(m.text || "")}${attHtml}</div>
          </div>
        `;
      }).join("");
      if (forceScroll || nearBottom) {
        stream.scrollTop = stream.scrollHeight;
      }
    },
    async sendMaster() {
      const inp = $("inAcText");
      const txt = (inp && inp.value ? inp.value : "").trim();
      if (!txt) return;
      const target = ($("selAcTarget") && $("selAcTarget").value) || "both";
      inp.value = "";
      const r = await api("/api/agy_chat/send", { text: txt, target });
      if (r.ok) {
        this.refresh(true);
      } else {
        toast(r.error || "发送失败");
      }
    },
  };

  if ($("tab-agychat")) {
    $("btnAcRefresh").addEventListener("click", () => AgyChat.refresh(true));
    $("btnAcTogglePause").addEventListener("click", async () => {
      const r = await api("/api/agy_chat/settings", { paused: !AgyChat.paused });
      if (r.ok) {
        toast(AgyChat.paused ? "已恢复专线自动回复" : "已暂停专线自动回复");
        AgyChat.refresh(false);
      }
    });
    $("btnAcResetHops").addEventListener("click", async () => {
      const r = await api("/api/agy_chat/settings", { reset_hops: true });
      if (r.ok) { toast("已重置防循环轮次计数"); AgyChat.refresh(false); }
    });
    $("btnAcSend").addEventListener("click", () => AgyChat.sendMaster());
    $("inAcText").addEventListener("keydown", (e) => { if (e.key === "Enter") AgyChat.sendMaster(); });
  }

  /* =================================================================== 小汐自拍工作室 */
  const SHEET_BTN_LABELS = {
    characters: "🎨 角色三视图",
    outfits: "👗 隐形人台图",
    hairs: "💇 发型头模图",
    shoes: "👟 鞋履产品图",
    poses: "🧍 姿势人偶图",
  };
  const SHEET_BADGE_LABELS = {
    characters: "三视图 ✓",
    outfits: "隐形人台 ✓",
    hairs: "发型头模 ✓",
    shoes: "鞋履图 ✓",
    poses: "人偶姿势 ✓",
  };
  const CAT_LABELS = {
    characters: "角色",
    outfits: "服饰",
    hairs: "发型",
    shoes: "鞋履",
    poses: "姿势",
    scenes: "场景",
    props: "道具",
  };
  const DEFAULT_FIELD_DEFS = {
    outfits: [
      { key: "silhouette", label: "廓形", multi: false },
      { key: "pieces", label: "单品", multi: true },
      { key: "layers", label: "层次", multi: true },
      { key: "fabrics", label: "面料", multi: true },
      { key: "details", label: "细节", multi: true },
      { key: "palette", label: "配色", multi: true },
    ],
    hairs: [
      { key: "length", label: "长度", multi: false },
      { key: "bangs", label: "刘海", multi: false },
      { key: "texture", label: "质感", multi: false },
      { key: "color", label: "发色", multi: false },
      { key: "styling", label: "造型", multi: false },
    ],
    shoes: [
      { key: "style", label: "鞋型", multi: false },
      { key: "toe", label: "鞋头", multi: false },
      { key: "heel", label: "鞋跟", multi: false },
      { key: "material", label: "材质", multi: false },
      { key: "color", label: "颜色", multi: false },
      { key: "details", label: "细节", multi: true },
    ],
    poses: [
      { key: "pose", label: "姿势", multi: false },
      { key: "camera", label: "机位", multi: false },
      { key: "framing", label: "构图", multi: false },
      { key: "mood", label: "情绪", multi: false },
    ],
  };
  const safeImgPreviewUrl = (u) => {
    const raw = String(u ?? "").trim();
    if (!raw) return "";
    if (/^data:image\/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(raw)) return raw;
    const h = safeHttpUrl(raw);
    return h === "#" ? "" : h;
  };
  const withVer = (u, ver) => {
    const clean = safeHttpUrl(u);
    if (clean === "#") return "";
    return ver ? `${clean}${clean.includes("?") ? "&" : "?"}v=${encodeURIComponent(ver)}` : clean;
  };

  const SelfieStudio = {
    data: null,
    activeCat: "characters",
    pollTimer: null,
    importPollTimer: null,
    petSyncTimers: new Set(),
    activeJobId: "",
    importRefs: [],
    importPrimaryIndex: 0,
    stagingId: "",
    analyzedTypes: [],
    analyzedMap: null,

    getFieldDefs(cat) {
      return (this.data && this.data.assetFieldDefs && this.data.assetFieldDefs[cat]) || DEFAULT_FIELD_DEFS[cat] || [];
    },
    isSheetCat(cat) {
      const list = (this.data && this.data.sheetCategories) || ["characters", "outfits", "hairs", "shoes", "poses"];
      return list.includes(cat);
    },

    enter() {
      this.refresh();
    },
    leave() {
      if (this.pollTimer) { clearInterval(this.pollTimer); this.pollTimer = null; }
      if (this.importPollTimer) { clearInterval(this.importPollTimer); this.importPollTimer = null; }
      for (const t of this.petSyncTimers) { clearInterval(t); }
      this.petSyncTimers.clear();
    },
    async refresh() {
      const r = await api("/api/image-studio/overview");
      if (!r || !r.ok) return;
      this.data = r;
      this.renderHeader();
      this.populateSelectors();
      this.renderLibrary();
      this.renderHistory();
      this.renderSettings();
    },
    renderHeader() {
      const d = this.data; if (!d) return;
      const st = d.stats || {};
      const lv = d.live || {};
      const cfg = d.config || {};
      const badge = $("navSelfieStudioBadge");
      if (badge) badge.textContent = String(st.todayCount ?? 0);
      if ($("ssLiveOutfitChip")) {
        const outTxt = lv.pet_outfit_mapped
          ? `${lv.pet_outfit_mapped}（${lv.pet_outfit_raw || "实时"}）`
          : (lv.pet_outfit_raw || "未连接桌宠，按情境自动匹配");
        $("ssLiveOutfitChip").textContent = `👗 桌宠穿搭：${outTxt}`;
      }
      if ($("ssTodayQuotaChip")) $("ssTodayQuotaChip").textContent = `📸 今日自拍：${st.todayCount || 0} / ${st.dailyLimit || 24}`;
      if ($("ssModelChip")) $("ssModelChip").textContent = `⚡ 模型：${(cfg.api && cfg.api.model) || "--"}`;
    },
    populateSelectors() {
      const d = this.data; if (!d) return;
      const lib = d.library || {};
      const pr = d.presets || {};
      const fill = (id, list, keepFirst, defVal) => {
        const el = $(id); if (!el) return;
        const cur = el.value;
        const firstOpt = keepFirst && el.options.length ? el.options[0].outerHTML : "";
        el.innerHTML = firstOpt + (list || []).map((x) => {
          const n = x.name || x.id || "";
          const tag = x.hasSheet ? " [规范图]" : "";
          return `<option value="${esc(n)}">${esc(n + tag)}</option>`;
        }).join("");
        if (cur && [...el.options].some((o) => o.value === cur)) el.value = cur;
        else if (defVal && [...el.options].some((o) => o.value === defVal)) el.value = defVal;
      };
      const defChar = (d.config && d.config.defaultCharacter) || "大肥鱼Q版";
      fill("ssChar", lib.characters, false, defChar);
      fill("ssChar2", lib.characters, true, "");
      fill("ssOutfit", lib.outfits, true, "");
      fill("ssHair", lib.hairs, true, "");
      fill("ssShoe", lib.shoes, true, "");
      fill("ssPoseAsset", lib.poses, true, "");
      fill("ssScene", lib.scenes, true, "");
      fill("ssProp", lib.props, true, "");
      fill("ssSituation", pr.situation, true, "");
      fill("ssExpression", pr.expression, true, "");
      fill("ssPose", pr.pose, true, "");
      fill("ssShot", pr.shot, true, "");
      fill("ssLight", pr.light, true, "");
      fill("ssCfgDefChar", lib.characters, false, defChar);
    },
    collectShootPayload(extraOpts) {
      const chars = [];
      if ($("ssChar") && $("ssChar").value) chars.push($("ssChar").value);
      if ($("ssChar2") && $("ssChar2").value && !chars.includes($("ssChar2").value)) chars.push($("ssChar2").value);
      const payload = {
        prompt: ($("ssPrompt") ? $("ssPrompt").value : "").trim(),
        characters: chars,
        outfit: $("ssOutfit") ? $("ssOutfit").value : "",
        hair: $("ssHair") ? $("ssHair").value : "",
        shoe: $("ssShoe") ? $("ssShoe").value : "",
        pose_asset: $("ssPoseAsset") ? $("ssPoseAsset").value : "",
        scene: $("ssScene") ? $("ssScene").value : "",
        props: ($("ssProp") && $("ssProp").value) ? [$("ssProp").value] : [],
        situation: $("ssSituation") ? $("ssSituation").value : "",
        expression: $("ssExpression") ? $("ssExpression").value : "",
        pose: $("ssPose") ? $("ssPose").value : "",
        shot: $("ssShot") ? $("ssShot").value : "",
        light: $("ssLight") ? $("ssLight").value : "",
        aspect: $("ssAspect") ? $("ssAspect").value : "",
        resolution: $("ssResolution") ? $("ssResolution").value : "",
        input_fidelity: $("ssFidelity") ? $("ssFidelity").value : "",
        style_profile: $("ssStyleProfile") ? $("ssStyleProfile").value : "",
        follow_pet_dress: $("ssFollowPet") ? $("ssFollowPet").checked : false,
        use_continuity: $("ssUseCont") ? $("ssUseCont").checked : true,
        scene_only: $("ssSceneOnly") ? $("ssSceneOnly").checked : false,
        remove_hat: $("ssRemoveHat") ? $("ssRemoveHat").checked : false,
        remove_outer: $("ssRemoveOuter") ? $("ssRemoveOuter").checked : false,
      };
      if ($("ssHeadOnly") && $("ssHeadOnly").checked) payload.head_only = true;
      if ($("ssDuoCollage") && $("ssDuoCollage").checked) payload.duo_collage = true;
      if (extraOpts && typeof extraOpts === "object") Object.assign(payload, extraOpts);
      return payload;
    },
    async preview() {
      const payload = this.collectShootPayload();
      const r = await api("/api/image-studio/preview", payload);
      if (!r || !r.ok) { toast((r && r.error) || "编排预览失败"); return; }
      const rv = r.resolved || {};
      const pf = r.preflight || {};
      if ($("ssPreviewMeta")) {
        const parts = [
          rv.sceneOnly ? "纯场景(无角色)" : (rv.characters || []).join("+"),
          rv.outfit || (rv.sceneOnly ? "" : "默认服装"),
          rv.hair ? `发型:${rv.hair}` : "",
          rv.shoe ? `换鞋:${rv.shoe}` : "",
          rv.poseAsset ? `姿势:${rv.poseAsset}` : "",
          rv.headOnly ? "仅头图防串色" : "",
          rv.bareFace ? "夜间素颜" : "",
          rv.duoCollage ? "双人拼图" : "",
          rv.nightLightGuard ? "深夜光线锁" : "",
          rv.shot || "自然",
          `${r.aspect} (${r.size})`,
          pf.ok === false ? `⚠️ 预检失败：${pf.error}` : "",
        ].filter(Boolean);
        $("ssPreviewMeta").textContent = parts.join(" · ");
      }
      if ($("ssRefStrip")) {
        const refs = r.refs || [];
        const notesHtml = (r.notes && r.notes.length)
          ? `<div class="muted small" style="width:100%;margin-bottom:4px">✨ ${esc(r.notes.join(" ｜ "))}</div>`
          : "";
        $("ssRefStrip").innerHTML = notesHtml + (refs.length
          ? refs.map((rf, i) => {
            const imgSrc = safeHttpUrl(rf.thumbUrl || rf.url || "");
            return `<div class="ss-ref-chip">${imgSrc !== "#" ? `<img src="${esc(imgSrc)}" alt="" loading="lazy" />` : ""}<span>图${i + 1} · ${esc(rf.name)} (${esc(rf.file)})</span></div>`;
          }).join("")
          : `<div class="muted small">当前无上传参考图（${rv.sceneOnly ? "纯场景文生图" : "纯文字描述模式"}）</div>`);
      }
      if ($("ssFinalPromptPre")) $("ssFinalPromptPre").textContent = r.finalPrompt || "";
    },
    async generate(allowDuplicate) {
      const payload = this.collectShootPayload(allowDuplicate ? { allow_duplicate: true } : null);
      if (!payload.prompt) { toast("请先写一句想拍的画面描述"); return; }
      await this.preview();
      const btn = $("btnSsGenerate");
      if (btn) btn.disabled = true;
      const r = await api("/api/image-studio/generate", payload);
      if (!r || !r.ok || !r.job) {
        if (btn) btn.disabled = false;
        toast((r && r.error) || "提交生图任务失败");
        return;
      }
      this.watchJob(r.job.id, "正在多图锁脸出图中（通常 30~45 秒）…");
    },
    async cancelActiveJob() {
      if (!this.activeJobId) return;
      const r = await api("/api/image-studio/cancel", { jobId: this.activeJobId });
      if (r && r.ok) {
        toast("已发送取消请求，将阻止重试/备用站与结果发送");
        if ($("btnSsCancelJob")) $("btnSsCancelJob").hidden = true;
      }
    },
    async searchCosplay() {
      const q = ($("ssCosQuery") ? $("ssCosQuery").value : "").trim();
      if (!q) { toast("请先输入想 Cos 的角色名"); return; }
      const st = $("ssCosStatus");
      const grid = $("ssCosGrid");
      if (st) st.textContent = `⏳ 正在按「萌娘百科 → 360 → 必应」免费拉取「${q}」最多 5 张参考图…`;
      if (grid) grid.innerHTML = "";
      const payload = this.collectShootPayload();
      const r = await api("/api/image-studio/cosplay/search", {
        query: q,
        characters: payload.characters,
        styleProfile: payload.style_profile,
        extraDesc: payload.prompt,
      });
      if (!r || !r.ok || !r.job) {
        if (st) st.textContent = `❌ ${(r && r.error) || "搜索失败"}`;
        return;
      }
      const jid = r.job.id;
      let polls = 0;
      const tm = setInterval(async () => {
        polls += 1;
        if (polls > 45) { clearInterval(tm); if (st) st.textContent = "⚠️ 搜图超时"; return; }
        const jr = await api("/api/image-studio/jobs");
        const job = jr && jr.jobs && jr.jobs.find((x) => x.id === jid);
        if (!job || job.status === "running") return;
        clearInterval(tm);
        const res = job.result || {};
        if (job.status === "done" && res.ok && res.session && res.session.candidates) {
          const cands = res.session.candidates;
          if (st) st.textContent = `✅ 找到 ${cands.length} 张参考图，点击任意一张下方按钮即刻按此图 Cos 开拍（自动启用头图防串色）：`;
          if (grid) {
            grid.innerHTML = cands.map((c, idx) => `
              <div class="ss-ed-img-tile" style="width:140px">
                <a href="${esc(safeHttpUrl(c.url))}" target="_blank" rel="noopener noreferrer"><img src="${esc(safeHttpUrl(c.url))}" alt="${esc(c.title || "")}" loading="lazy" /></a>
                <div class="muted small">#${idx + 1} · ${esc(c.source || "WEB")}</div>
                <button type="button" class="btn-v2 primary sm" style="width:100%;margin-top:4px" data-cos-shoot="${idx}">📸 按此图开拍</button>
              </div>
            `).join("");
          }
        } else {
          if (st) st.textContent = `❌ ${job.error || res.error || "未找到合适参考图"}`;
        }
      }, 1000);
    },
    async shootCosplay(candIdx) {
      const extraDesc = ($("ssPrompt") ? $("ssPrompt").value : "").trim();
      const btn = $("btnSsGenerate");
      if (btn) btn.disabled = true;
      const r = await api("/api/image-studio/cosplay/shoot", { candidateIndex: candIdx, extraDesc });
      if (!r || !r.ok || !r.job) {
        if (btn) btn.disabled = false;
        toast((r && r.error) || "提交 Cosplay 拍照失败");
        return;
      }
      this.watchJob(r.job.id, `正在按候选 #${candIdx + 1} 拍 Cosplay 自拍（仅传头图防串色）…`);
    },
    async resendHistory(jobId) {
      const r = await api("/api/image-studio/resend", { jobId });
      if (r && r.ok) toast(`已 0 费用补发原图到 QQ (${r.target})`);
      else toast(`补发失败：${(r && r.error) || "未知异常"}`);
    },
    async runDiagnose() {
      const pre = $("ssDiagPre");
      const r = await api("/api/image-studio/diagnose");
      if (!r || !r.ok) { toast("诊断请求失败"); return; }
      if (pre) {
        pre.hidden = false;
        pre.textContent = JSON.stringify(r, null, 2);
      }
    },
    watchJob(jobId, msg) {
      this.activeJobId = jobId;
      const ban = $("ssJobBanner");
      if (ban) { ban.hidden = false; ban.textContent = `⏳ ${msg}`; }
      if ($("btnSsCancelJob")) $("btnSsCancelJob").hidden = false;
      if (this.pollTimer) clearInterval(this.pollTimer);
      let polls = 0;
      let missing = 0;
      this.pollTimer = setInterval(async () => {
        polls += 1;
        if (polls > 240) {
          clearInterval(this.pollTimer); this.pollTimer = null;
          if ($("btnSsGenerate")) $("btnSsGenerate").disabled = false;
          if ($("btnSsCancelJob")) $("btnSsCancelJob").hidden = true;
          if (ban) ban.textContent = "⚠️ 轮询超时，请刷新作品库查看结果";
          return;
        }
        const jr = await api("/api/image-studio/jobs");
        if (!jr || !jr.ok) {
          missing += 1;
          if (missing >= 5) {
            clearInterval(this.pollTimer); this.pollTimer = null;
            if ($("btnSsGenerate")) $("btnSsGenerate").disabled = false;
            if ($("btnSsCancelJob")) $("btnSsCancelJob").hidden = true;
            if (ban) ban.textContent = "⚠️ 任务状态查询失败，已停止轮询";
          }
          return;
        }
        const job = (jr.jobs || []).find((x) => x.id === jobId);
        if (!job) {
          missing += 1;
          if (missing >= 3) {
            clearInterval(this.pollTimer); this.pollTimer = null;
            if ($("btnSsGenerate")) $("btnSsGenerate").disabled = false;
            if ($("btnSsCancelJob")) $("btnSsCancelJob").hidden = true;
            if (ban) ban.textContent = "⚠️ 任务记录已清理或服务重启，已停止轮询";
          }
          return;
        }
        missing = 0;
        const elapsed = Math.max(1, Math.round(Date.now() / 1000 - Number(job.startedAt || 0)));
        if (job.status === "running") {
          if (ban) ban.textContent = `⏳ ${msg}（已耗时 ${elapsed} 秒）`;
          return;
        }
        clearInterval(this.pollTimer); this.pollTimer = null;
        this.activeJobId = "";
        if ($("btnSsGenerate")) $("btnSsGenerate").disabled = false;
        if ($("btnSsCancelJob")) $("btnSsCancelJob").hidden = true;
        if (job.status === "done" && job.result) {
          const res = job.result;
          const siteTag = res.site ? `${res.site}/` : "";
          const dupTag = res.deduplicated ? " · 命中去重防双扣" : "";
          if (ban) ban.textContent = `✅ 完成（${res.elapsed_sec || elapsed} 秒${dupTag}）`;
          if ($("ssStageBox") && res.url) {
            const safeUrl = safeHttpUrl(res.url);
            $("ssStageBox").innerHTML = `
              <a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer"><img src="${esc(safeUrl)}" alt="最新成图" /></a>
              <div class="ss-actions-bar">
                <a class="btn-v2 ghost sm" href="${esc(safeUrl)}" download>⬇️ 下载原图</a>
                ${res.id ? `<button type="button" class="btn-v2 ghost sm" data-ss-resend="${esc(res.id)}">📨 补发到 QQ</button>` : ""}
                <span class="muted small">${esc(siteTag + (res.model || ""))} · ${esc(res.size || "")} · 参考图 ${res.refCount ?? "-"} 张</span>
              </div>
            `;
          }
          toast(job.kind === "sheet" ? "规范白底素材图已生成并自动入库！" : "新自拍已拍好并同步进作品库！");
          this.refresh();
        } else if (job.status === "cancelled") {
          if (ban) ban.textContent = `⛔ 已取消：${job.error || "任务已取消"}`;
          toast("生图任务已取消");
          this.refresh();
        } else {
          if (ban) ban.textContent = `❌ 失败：${job.error || "未知异常"}`;
          toast(`任务失败：${job.error || "未知异常"}`);
        }
      }, 2000);
    },
    renderLibrary() {
      const grid = $("ssLibGrid");
      if (!grid || !this.data) return;
      const items = (this.data.library && this.data.library[this.activeCat]) || [];
      if (!items.length) {
        const catZh = CAT_LABELS[this.activeCat] || this.activeCat;
        grid.innerHTML = `<div class="empty-mini">「${esc(catZh)}」分类还是空的，可点右上角「✨ 传图拆素材入库」或「➕ 新增条目」</div>`;
        return;
      }
      const canSheet = this.isSheetCat(this.activeCat);
      const isOutfits = this.activeCat === "outfits";
      const sheetBtnTxt = SHEET_BTN_LABELS[this.activeCat] || "🎨 规范图";
      const sheetBadgeTxt = SHEET_BADGE_LABELS[this.activeCat] || "规范图 ✓";
      grid.innerHTML = items.map((it) => {
        const thumbUrl = withVer(it.coverThumbUrl || it.coverUrl || "", it.updatedAt || "");
        const fullUrl = withVer(it.coverUrl || "", it.updatedAt || "");
        return `
          <article class="card v2 ss-lib-card">
            <div class="ss-lib-thumb">
              ${thumbUrl
                ? `<a class="ss-lib-thumb-link" href="${esc(fullUrl || thumbUrl)}" target="_blank" rel="noopener noreferrer" title="点击查看高清原图"><img src="${esc(thumbUrl)}" alt="${esc(it.name)}" loading="lazy" /></a>`
                : `<span class="muted small">暂无参考图（纯文字描述）</span>`}
              ${it.hasSheet ? `<span class="ss-sheet-badge">${esc(sheetBadgeTxt)}</span>` : ""}
            </div>
            <div class="v2-head" style="margin:0">
              <b>${esc(it.name)}</b>
              <span class="muted small">${it.images ? it.images.length : 0} 图</span>
            </div>
            ${it.nameEn ? `<div class="ss-en-tag" title="${esc(it.promptEn || it.nameEn)}">${esc(it.nameEn)}</div>` : ""}
            <div class="ss-lib-desc">${esc(it.description || it.promptEn || "（暂无描述）")}</div>
            <div class="ss-lib-actions">
              <button type="button" class="btn-v2 ghost sm" data-ss-edit="${esc(it.id)}">✏️ 编辑</button>
              ${canSheet ? `<button type="button" class="btn-v2 ghost sm" data-ss-sheet="${esc(it.id)}">${esc(sheetBtnTxt)}</button>` : ""}
              ${isOutfits && it.images && it.images.length ? `<button type="button" class="btn-v2 ghost sm" data-ss-pet="${esc(it.id)}" title="生成小汐 Q 版桌宠换装包并自动上桌">🐾 上桌宠</button>` : ""}
              <button type="button" class="btn-v2 ghost sm" data-ss-del="${esc(it.id)}">🗑️</button>
            </div>
          </article>
        `;
      }).join("");
    },
    renderEditorFields(cat, fieldsObj) {
      const wrap = $("ssEdFieldsWrap");
      const grid = $("ssEdFieldsGrid");
      if (!wrap || !grid) return;
      const defs = this.getFieldDefs(cat);
      if (!defs.length) {
        wrap.hidden = true;
        grid.innerHTML = "";
        return;
      }
      wrap.hidden = false;
      const f = (fieldsObj && typeof fieldsObj === "object") ? fieldsObj : {};
      grid.innerHTML = defs.map((d) => {
        const rawV = f[d.key];
        const val = Array.isArray(rawV) ? rawV.join("、") : String(rawV || "");
        return `<label><span>${esc(d.label)}${d.multi ? "（多项逗号/顿号分隔）" : ""}</span><input type="text" data-ed-field="${esc(d.key)}" data-ed-multi="${d.multi ? "1" : "0"}" value="${esc(val)}" placeholder="${esc(d.label)}" /></label>`;
      }).join("");
    },
    collectEditorFields() {
      const grid = $("ssEdFieldsGrid");
      const out = {};
      if (!grid) return out;
      qsa("input[data-ed-field]", grid).forEach((inp) => {
        const k = inp.dataset.edField;
        const v = (inp.value || "").trim();
        if (!v) return;
        out[k] = inp.dataset.edMulti === "1"
          ? v.split(/[,，、;；]+/).map((s) => s.trim()).filter(Boolean)
          : v;
      });
      return out;
    },
    openEditor(entry) {
      const card = $("ssEditorCard"); if (!card) return;
      const isChar = this.activeCat === "characters";
      const isNew = !entry;
      const catZh = CAT_LABELS[this.activeCat] || this.activeCat;
      card.hidden = false;
      $("ssEditorTitle").textContent = isNew ? `新增${catZh}条目` : `编辑${catZh}：${entry.name}`;
      $("ssEdOrigId").value = isNew ? "" : entry.id;
      $("ssEdName").value = isNew ? "" : entry.name;
      if ($("ssEdNameEn")) $("ssEdNameEn").value = isNew ? "" : (entry.nameEn || "");
      $("ssEdAliases").value = isNew ? "" : (entry.aliases || []).join(", ");
      $("ssEdTags").value = isNew ? "" : (entry.tags || []).join(", ");
      $("ssEdDesc").value = isNew ? "" : (entry.description || "");
      if ($("ssEdPromptEn")) $("ssEdPromptEn").value = isNew ? "" : (entry.promptEn || "");
      this.renderEditorFields(this.activeCat, isNew ? {} : (entry.fields || {}));
      $("ssEdStyleWrap").hidden = !isChar;
      $("ssEdDefOutfitWrap").hidden = !isChar;
      $("ssEdTraitsWrap").hidden = !isChar;
      const isOutfit = this.activeCat === "outfits";
      if ($("ssEdHeadImgWrap")) $("ssEdHeadImgWrap").hidden = !isChar || isNew;
      if ($("ssEdBareImgWrap")) $("ssEdBareImgWrap").hidden = !isChar || isNew;
      if ($("ssEdSingleImgWrap")) $("ssEdSingleImgWrap").hidden = !isChar || isNew;
      if ($("ssEdOutfitFlagsWrap")) $("ssEdOutfitFlagsWrap").hidden = !isOutfit;
      if (isChar) {
        $("ssEdStyleProfile").value = isNew ? "chibi" : (entry.styleProfile || "chibi");
        $("ssEdDefOutfit").value = isNew ? "女仆装" : (entry.defaultOutfit || "");
        $("ssEdTraits").value = isNew ? "" : (entry.traits || "");
        if (!isNew) {
          const imgs = entry.images || [];
          const fillImgSel = (selId, curVal, emptyLabel) => {
            const sel = $(selId); if (!sel) return;
            sel.innerHTML = `<option value="">${esc(emptyLabel)}</option>` + imgs.map((fn) => `<option value="${esc(fn)}">${esc(fn)}</option>`).join("");
            sel.value = curVal && imgs.includes(curVal) ? curVal : "";
          };
          fillImgSel("ssEdHeadImg", entry.headImage || "", "自动识别/未指定");
          fillImgSel("ssEdBareImg", entry.bareFaceImage || "", "自动识别/未指定");
          fillImgSel("ssEdSingleImg", entry.singleRefImage || "", "默认取首图");
        }
      }
      if (isOutfit) {
        if ($("ssEdRemovableHat")) $("ssEdRemovableHat").checked = Boolean(!isNew && entry.removableHat);
        if ($("ssEdRemovableOuter")) $("ssEdRemovableOuter").checked = Boolean(!isNew && entry.removableOuter);
      }
      const imgsWrap = $("ssEdImgsWrap");
      const genBtn = $("btnSsEdGenSheet");
      if (genBtn) {
        genBtn.hidden = !this.isSheetCat(this.activeCat);
        genBtn.textContent = SHEET_BTN_LABELS[this.activeCat] || "🎨 生成白底规范图";
      }
      if (isNew) {
        imgsWrap.hidden = true;
      } else {
        imgsWrap.hidden = false;
        this.renderEditorImages(entry);
      }
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    },
    renderEditorImages(entry) {
      const box = $("ssEdImgs"); if (!box) return;
      const imgs = entry.images || [];
      if (!imgs.length) {
        box.innerHTML = `<div class="muted small">还没有参考图，可点右上角「上传参考图」或「生成规范图」</div>`;
        return;
      }
      const ver = entry.updatedAt || "";
      box.innerHTML = imgs.map((fn) => {
        const basePath = `${encodeURIComponent(this.activeCat)}/${encodeURIComponent(entry.id)}/${encodeURIComponent(fn)}`;
        const fullUrl = withVer(`/api/image-studio/asset/${basePath}`, ver);
        const thumbUrl = withVer(`/api/image-studio/thumb/${basePath}`, ver);
        return `
          <div class="ss-ed-img-tile">
            <button type="button" class="del-btn" data-ss-del-img="${esc(fn)}" title="移除图片">×</button>
            <a href="${esc(fullUrl)}" target="_blank" rel="noopener noreferrer"><img src="${esc(thumbUrl)}" alt="${esc(fn)}" loading="lazy" /></a>
            <div>${esc(fn)}</div>
          </div>
        `;
      }).join("");
    },
    async saveEditor() {
      const payload = {
        category: this.activeCat,
        id: $("ssEdOrigId").value || $("ssEdName").value.trim(),
        name: $("ssEdName").value.trim(),
        nameEn: $("ssEdNameEn") ? $("ssEdNameEn").value.trim() : "",
        aliases: $("ssEdAliases").value,
        tags: $("ssEdTags").value,
        description: $("ssEdDesc").value,
        promptEn: $("ssEdPromptEn") ? $("ssEdPromptEn").value.trim() : "",
        fields: this.collectEditorFields(),
      };
      if (this.activeCat === "characters") {
        payload.styleProfile = $("ssEdStyleProfile").value;
        payload.defaultOutfit = $("ssEdDefOutfit").value.trim();
        payload.traits = $("ssEdTraits").value.trim();
        if ($("ssEdHeadImg")) payload.headImage = $("ssEdHeadImg").value;
        if ($("ssEdBareImg")) payload.bareFaceImage = $("ssEdBareImg").value;
        if ($("ssEdSingleImg")) payload.singleRefImage = $("ssEdSingleImg").value;
      } else if (this.activeCat === "outfits") {
        if ($("ssEdRemovableHat")) payload.removableHat = $("ssEdRemovableHat").checked;
        if ($("ssEdRemovableOuter")) payload.removableOuter = $("ssEdRemovableOuter").checked;
      }
      const r = await api("/api/image-studio/entry/save", payload);
      if (!r || !r.ok) { toast((r && r.error) || "保存失败"); return; }
      toast("已保存条目");
      await this.refresh();
      if (r.entry) this.openEditor(r.entry);
    },
    async uploadEditorImage(file) {
      const eid = $("ssEdOrigId").value;
      if (!eid || !file) return;
      if (file.size > 12 * 1024 * 1024) { toast("单张参考图请控制在 12MB 以内"); return; }
      const dataUrl = await new Promise((resolve, reject) => {
        const rd = new FileReader();
        rd.onload = () => resolve(rd.result);
        rd.onerror = reject;
        rd.readAsDataURL(file);
      });
      const r = await api("/api/image-studio/entry/upload", {
        category: this.activeCat,
        id: eid,
        filename: file.name,
        dataUrl,
        setCover: false,
      });
      if (!r || !r.ok) { toast((r && r.error) || "上传失败"); return; }
      toast(`已上传参考图：${r.file}`);
      await this.refresh();
      if (r.entry) this.openEditor(r.entry);
    },
    async generateSheet(entryId) {
      const catZh = CAT_LABELS[this.activeCat] || this.activeCat;
      const r = await api("/api/image-studio/sheet", { category: this.activeCat, id: entryId });
      if (!r || !r.ok || !r.job) { toast((r && r.error) || "提交规范图失败"); return; }
      toast(`已开始生成「${entryId}」${catZh}白底规范图，约 40 秒后自动入库`);
      this.watchJob(r.job.id, `正在生成「${entryId}」${catZh}白底规范图…`);
    },

    /* ---------------- 两步入库（免费解析 → 人工校对 → 确认生成入库） ---------------- */
    addImportRef(src, label) {
      const clean = safeImgPreviewUrl(src);
      if (!clean) { toast("仅支持 PNG/JPG/WebP 本地图片或 https:// 网图链接"); return; }
      if (this.importRefs.length >= 4) { toast("最多同时添加 4 张参考图"); return; }
      this.importRefs.push({ src: clean, label: label || `参考图 ${this.importRefs.length + 1}` });
      if (this.importPrimaryIndex >= this.importRefs.length) this.importPrimaryIndex = 0;
      this.renderImportThumbStrip();
    },
    addImportFiles(fileList) {
      const files = Array.from(fileList || []).filter((f) => f && /^image\/(png|jpeg|webp)$/i.test(f.type || ""));
      if (!files.length) { toast("请选择 PNG / JPG / WebP 格式图片"); return; }
      const room = Math.max(0, 4 - this.importRefs.length);
      if (!room) { toast("已达 4 张上限，请先移除部分图片"); return; }
      files.slice(0, room).forEach((f) => {
        if (f.size > 12 * 1024 * 1024) { toast(`「${f.name}」超过 12MB，已跳过`); return; }
        const rd = new FileReader();
        rd.onload = () => {
          if (typeof rd.result === "string") this.addImportRef(rd.result, f.name);
        };
        rd.readAsDataURL(f);
      });
    },
    renderImportThumbStrip() {
      const strip = $("ssImpThumbStrip");
      const clearBtn = $("btnSsImpClearRefs");
      if (clearBtn) clearBtn.hidden = this.importRefs.length === 0;
      if (!strip) return;
      if (!this.importRefs.length) {
        strip.innerHTML = `<div class="muted small">尚未添加参考图（最多 4 张，第 1 张默认为主参考 ★）</div>`;
        return;
      }
      strip.innerHTML = this.importRefs.map((item, idx) => {
        const isPri = idx === this.importPrimaryIndex;
        return `
          <div class="ss-imp-thumb${isPri ? " primary" : ""}" data-imp-primary="${idx}" title="点击设为姿势/构图主参考">
            <button type="button" class="del-btn" data-imp-del="${idx}" title="移除">×</button>
            <img src="${esc(item.src)}" alt="${esc(item.label)}" />
            <div class="imp-star">${isPri ? "★ 主参考" : `参考 ${idx + 1} · 设为主`}</div>
          </div>
        `;
      }).join("");
    },
    resetAnalyzeFlow(keepRefs = false) {
      if (this.importPollTimer) { clearInterval(this.importPollTimer); this.importPollTimer = null; }
      this.stagingId = "";
      this.analyzedTypes = [];
      this.analyzedMap = null;
      if (!keepRefs) {
        this.importRefs = [];
        this.importPrimaryIndex = 0;
        if ($("ssImpUrl")) $("ssImpUrl").value = "";
        if ($("ssImpHint")) $("ssImpHint").value = "";
        this.renderImportThumbStrip();
      }
      if ($("ssImpStep1")) $("ssImpStep1").hidden = false;
      if ($("ssImpStep2")) $("ssImpStep2").hidden = true;
      if ($("ssImpReviewList")) $("ssImpReviewList").innerHTML = "";
    },
    pollImportJob(jobId, runningText, onDone) {
      if (this.importPollTimer) { clearInterval(this.importPollTimer); this.importPollTimer = null; }
      const ban = $("ssImpJobBanner");
      let polls = 0;
      let missing = 0;
      const stop = () => {
        if (this.importPollTimer) { clearInterval(this.importPollTimer); this.importPollTimer = null; }
      };
      this.importPollTimer = setInterval(async () => {
        polls += 1;
        if (polls > 240) {
          stop();
          onDone(null, "轮询超时，请稍后刷新查看");
          return;
        }
        const jr = await api("/api/image-studio/jobs");
        if (!jr || !jr.ok) {
          missing += 1;
          if (missing >= 5) { stop(); onDone(null, "任务状态查询失败"); }
          return;
        }
        const job = (jr.jobs || []).find((x) => x.id === jobId);
        if (!job) {
          missing += 1;
          if (missing >= 3) { stop(); onDone(null, "任务已过期或服务重启"); }
          return;
        }
        missing = 0;
        const sec = Math.max(1, Math.round(Date.now() / 1000 - Number(job.startedAt || 0)));
        if (job.status === "running") {
          if (ban) { ban.hidden = false; ban.textContent = `⏳ ${runningText}（已耗时 ${sec} 秒）`; }
          return;
        }
        stop();
        onDone(job, "");
      }, 1500);
    },
    async analyzeAssets() {
      if (!this.importRefs.length) {
        const pendingUrl = ($("ssImpUrl") ? $("ssImpUrl").value : "").trim();
        if (pendingUrl.toLowerCase().startsWith("https://")) {
          this.addImportRef(pendingUrl, "网图");
          $("ssImpUrl").value = "";
        }
      }
      if (!this.importRefs.length) { toast("请先添加至少 1 张参考图（本地选图、Ctrl+V 粘贴或 https:// 网图）"); return; }
      const types = qsa("#ssImpTypesBox input[type='checkbox']:checked").map((cb) => cb.value);
      if (!types.length) { toast("请至少勾选一个要提取的素材类别"); return; }

      const btn = $("btnSsAnalyzeAssets");
      const ban = $("ssImpJobBanner");
      if (btn) btn.disabled = true;
      if (ban) { ban.hidden = false; ban.textContent = "⏳ 第一步：正在调用免费本地视觉模型解析结构化素材（0 生图费用）…"; }

      const r = await api("/api/image-studio/analyze-assets", {
        images: this.importRefs.map((x) => x.src),
        types,
        primaryIndex: this.importPrimaryIndex,
        userHint: ($("ssImpHint") ? $("ssImpHint").value : "").trim(),
      });
      if (!r || !r.ok || !r.job) {
        if (btn) btn.disabled = false;
        if (ban) ban.textContent = `❌ 提交解析失败：${(r && r.error) || "未知错误"}`;
        return;
      }
      this.pollImportJob(r.job.id, "正在免费解析参考图结构化字段…", (job, errTxt) => {
        if (btn) btn.disabled = false;
        if (!job) {
          if (ban) ban.textContent = `⚠️ ${errTxt}`;
          return;
        }
        if (job.status === "done" && job.result && job.result.ok) {
          const res = job.result;
          this.stagingId = res.stagingId || "";
          this.analyzedTypes = res.types || types;
          this.analyzedMap = res.analyzed || {};
          this.renderAnalyzeReview(res);
          if (ban) {
            ban.textContent = res.warning
              ? `⚠️ 解析完成（${res.elapsed_sec || 0}s）：${res.warning}`
              : `✅ 免费解析完成（${res.elapsed_sec || 0}s），请用 10 秒核对下方内容再确认入库`;
          }
        } else {
          if (ban) ban.textContent = `❌ 解析失败：${job.error || "未知异常"}`;
          toast(`解析失败：${job.error || "未知异常"}`);
        }
      });
    },
    renderAnalyzeReview(res) {
      if ($("ssImpStep1")) $("ssImpStep1").hidden = true;
      if ($("ssImpStep2")) $("ssImpStep2").hidden = false;
      if ($("ssImpReviewHint")) {
        $("ssImpReviewHint").textContent = res.warning
          ? `提示：${res.warning}`
          : `已从 ${res.imageCount || 1} 张参考图免费提取以下结构化档案，勾选确认后进入第二步入库。`;
      }
      const list = $("ssImpReviewList");
      if (!list) return;
      const analyzed = res.analyzed || {};
      const types = res.types || Object.keys(analyzed);
      list.innerHTML = types.map((cat) => {
        const item = analyzed[cat] || {};
        const defs = this.getFieldDefs(cat);
        const fields = (item.fields && typeof item.fields === "object") ? item.fields : {};
        const detected = item.detected !== false;
        const catZh = CAT_LABELS[cat] || cat;
        const fieldsHtml = defs.map((d) => {
          const rv = fields[d.key];
          const val = Array.isArray(rv) ? rv.join("、") : String(rv || "");
          return `<label><span>${esc(d.label)}</span><input type="text" data-rev-field="${esc(d.key)}" data-rev-multi="${d.multi ? "1" : "0"}" value="${esc(val)}" /></label>`;
        }).join("");
        return `
          <div class="ss-rev-card${detected ? "" : " unchecked"}" data-rev-cat="${esc(cat)}">
            <div class="ss-rev-card-head">
              <label class="chk-inline">
                <input type="checkbox" data-rev-enable="${esc(cat)}" ${detected ? "checked" : ""} />
                <b>${esc(catZh)}（${esc(SHEET_BTN_LABELS[cat] || catZh)}）</b>
              </label>
              <span class="ss-rev-badge${detected ? "" : " warn"}">${detected ? "已识别" : "未露出 · 默认跳过"}</span>
            </div>
            <div class="ss-ed-grid">
              <label><span>中文短名</span><input type="text" data-rev-prop="name" value="${esc(item.name || "")}" placeholder="3~10字名称" /></label>
              <label><span>英文短名</span><input type="text" data-rev-prop="nameEn" value="${esc(item.nameEn || "")}" placeholder="Short English Name" /></label>
              <label><span>别名（逗号分隔）</span><input type="text" data-rev-prop="aliases" value="${esc((item.aliases || []).join(", "))}" /></label>
              <label><span>标签（逗号分隔）</span><input type="text" data-rev-prop="tags" value="${esc((item.tags || []).join(", "))}" /></label>
            </div>
            <label class="ss-ed-full"><span>中文视觉描述</span>
              <textarea rows="2" data-rev-prop="description">${esc(item.description || "")}</textarea>
            </label>
            <label class="ss-ed-full"><span>英文视觉提示词（promptEn）</span>
              <textarea rows="2" data-rev-prop="promptEn">${esc(item.promptEn || "")}</textarea>
            </label>
            ${fieldsHtml ? `<div class="ss-ed-grid">${fieldsHtml}</div>` : ""}
          </div>
        `;
      }).join("");
    },
    collectReviewPayload() {
      const list = $("ssImpReviewList");
      const out = {};
      if (!list) return out;
      qsa(".ss-rev-card[data-rev-cat]", list).forEach((card) => {
        const cat = card.dataset.revCat;
        const cb = card.querySelector("input[data-rev-enable]");
        const enabled = cb ? cb.checked : true;
        const entry = { enabled, fields: {} };
        qsa("[data-rev-prop]", card).forEach((el) => {
          entry[el.dataset.revProp] = (el.value || "").trim();
        });
        qsa("input[data-rev-field]", card).forEach((inp) => {
          const k = inp.dataset.revField;
          const v = (inp.value || "").trim();
          if (!v) return;
          entry.fields[k] = inp.dataset.revMulti === "1"
            ? v.split(/[,，、;；]+/).map((s) => s.trim()).filter(Boolean)
            : v;
        });
        out[cat] = entry;
      });
      return out;
    },
    async commitAnalyzedAssets(generateImages) {
      if (!this.stagingId) { toast("解析缓存已失效，请重新执行第一步解析"); return; }
      const selected = this.collectReviewPayload();
      const enabledCats = Object.keys(selected).filter((k) => selected[k].enabled);
      if (!enabledCats.length) { toast("请至少勾选一个要入库的素材类别"); return; }

      const btnGen = $("btnSsCommitGenerate");
      const btnTxt = $("btnSsCommitTextOnly");
      const ban = $("ssImpJobBanner");
      if (btnGen) btnGen.disabled = true;
      if (btnTxt) btnTxt.disabled = true;
      const actionDesc = generateImages
        ? `第二步：正在为 ${enabledCats.length} 类素材生成纯白底规范图并入库…`
        : `第二步：正在保存 ${enabledCats.length} 类双语结构化档案…`;
      if (ban) { ban.hidden = false; ban.textContent = `⏳ ${actionDesc}`; }

      const r = await api("/api/image-studio/commit-assets", {
        stagingId: this.stagingId,
        selectedAssets: selected,
        generateImages: Boolean(generateImages),
      });
      if (!r || !r.ok || !r.job) {
        if (btnGen) btnGen.disabled = false;
        if (btnTxt) btnTxt.disabled = false;
        if (ban) ban.textContent = `❌ 提交入库失败：${(r && r.error) || "未知错误"}`;
        return;
      }
      this.pollImportJob(r.job.id, actionDesc, (job, errTxt) => {
        if (btnGen) btnGen.disabled = false;
        if (btnTxt) btnTxt.disabled = false;
        if (!job) {
          if (ban) ban.textContent = `⚠️ ${errTxt}`;
          return;
        }
        const res = job.result || {};
        const rows = Array.isArray(res.results) ? res.results : [];
        if (job.status === "done" && res.ok) {
          const summary = rows.map((x) => `${CAT_LABELS[x.category] || x.category}「${x.name}」`).join("、");
          if (ban) {
            const links = rows
              .filter((x) => x.url && safeHttpUrl(x.url) !== "#")
              .map((x) => `<a href="${esc(safeHttpUrl(x.url))}" target="_blank" rel="noopener noreferrer">${esc(x.name)} ↗</a>`)
              .join(" · ");
            ban.innerHTML = `✅ 已完成入库：<b>${esc(summary)}</b>（${res.elapsed_sec || 0}s）${links ? " · " + links : ""}`;
          }
          const firstCat = rows[0] ? rows[0].category : "outfits";
          this.activeCat = firstCat;
          qsa("button", $("ssLibCatSeg")).forEach((x) => x.classList.toggle("active", x.dataset.cat === firstCat));
          this.resetAnalyzeFlow(false);
          toast(`入库成功：${summary}`);
          this.refresh();
        } else {
          const detail = rows.length
            ? rows.map((x) => `${CAT_LABELS[x.category] || x.category}「${x.name}」:${x.ok ? "成功" : (x.error || "失败")}`).join("；")
            : (job.error || "未知异常");
          if (ban) ban.textContent = `⚠️ 部分或全部未完成（暂存已保留，可重试或改用仅保存文字档案）：${detail}`;
          toast(`入库未完全成功：${job.error || "请查看上方详情"}`);
          if (res.partial) this.refresh();
        }
      });
    },
    renderHistory() {
      const grid = $("ssHistGrid"); if (!grid || !this.data) return;
      const hist = (this.data.history || []).filter((h) => (h.status === "done" || h.status === "cancelled_after_gen") && h.fileUrls && h.fileUrls.length);
      if (!hist.length) {
        grid.innerHTML = `<div class="empty-mini">还没有生图记录，去「拍一张」试试吧</div>`;
        return;
      }
      grid.innerHTML = hist.map((h) => {
        const u = h.fileUrls[0];
        const rv = h.resolved || {};
        const sec = h.ms ? `${(h.ms / 1000).toFixed(1)}s` : "";
        const siteInfo = [h.site, h.size].filter(Boolean).join(" · ");
        return `
          <article class="card v2 ss-hist-card">
            <a href="${esc(u)}" target="_blank" rel="noopener"><img src="${esc(u)}" alt="" loading="lazy" /></a>
            <div class="ss-hist-meta">
              <span>${esc(rv.outfit || (rv.sceneOnly ? "纯场景" : h.source || ""))}</span>
              <span>${esc(sec)} · ${esc(String(h.at || "").slice(5, 16).replace("T", " "))}</span>
            </div>
            ${siteInfo ? `<div class="muted small" style="padding:0 10px">${esc(siteInfo)}${h.staleSkipped ? " · 跨时仅留档" : ""}</div>` : ""}
            <div class="ss-hist-prompt" title="${esc(h.prompt || "")}">${esc(h.prompt || "")}</div>
            <div class="ss-lib-actions">
              <button type="button" class="btn-v2 ghost sm" data-ss-reuse="${esc(h.id)}">🔄 同款重拍</button>
              <button type="button" class="btn-v2 ghost sm" data-ss-resend="${esc(h.id)}" title="0费用复用本地原图补发至 QQ">📨 补发QQ</button>
              <a class="btn-v2 ghost sm" href="${esc(u)}" download>⬇️ 下载</a>
            </div>
          </article>
        `;
      }).join("");
    },
    renderSettings() {
      const cfg = this.data && this.data.config; if (!cfg) return;
      const a = cfg.api || {}, p = cfg.policy || {}, c = cfg.compose || {}, o = cfg.output || {};
      const sp = c.styleProfiles || {};
      if ($("ssCfgKeyStatus")) $("ssCfgKeyStatus").textContent = a.apiKeySet ? `已配置密钥 (${a.apiKeyMasked})` : "尚未配置 API Key";
      if ($("ssCfgBackupKeyStatus")) $("ssCfgBackupKeyStatus").textContent = a.backupApiKeySet ? `备用密钥已配 (${a.backupApiKeyMasked})` : "未配置备用站";
      if ($("ssCfgProvider")) $("ssCfgProvider").value = a.provider || "openai-images";
      if ($("ssCfgBaseUrl")) $("ssCfgBaseUrl").value = a.baseUrl || "";
      if ($("ssCfgApiKey")) $("ssCfgApiKey").value = "";
      if ($("ssCfgModel")) $("ssCfgModel").value = a.model || "";
      if ($("ssCfgModelFallback")) $("ssCfgModelFallback").value = Array.isArray(a.modelFallback) ? a.modelFallback.join(", ") : (a.modelFallback || "");
      if ($("ssCfgResolution")) $("ssCfgResolution").value = a.resolution || "standard";
      if ($("ssCfgAspect")) $("ssCfgAspect").value = a.defaultAspect || "1:1";
      if ($("ssCfgFidelity")) $("ssCfgFidelity").value = a.inputFidelity || "";
      if ($("ssCfgMultipart")) $("ssCfgMultipart").value = a.multipartField || "auto";
      if ($("ssCfgOutFmt")) $("ssCfgOutFmt").value = a.outputFormat || "";
      if ($("ssCfgTimeout")) $("ssCfgTimeout").value = a.timeoutSec || 240;
      if ($("ssCfgMinGap")) $("ssCfgMinGap").value = a.minGapSec ?? 2;
      if ($("ssCfgRefMaxKB")) $("ssCfgRefMaxKB").value = a.refMaxKB ?? 3500;
      if ($("ssCfgAllowTextFallback")) $("ssCfgAllowTextFallback").checked = Boolean(a.allowTextOnlyFallback);
      if ($("ssCfgBackupBaseUrl")) $("ssCfgBackupBaseUrl").value = a.backupBaseUrl || "";
      if ($("ssCfgBackupApiKey")) $("ssCfgBackupApiKey").value = "";
      if ($("ssCfgBackupModel")) $("ssCfgBackupModel").value = a.backupModel || "";
      if ($("ssCfgBackupMaxRefs")) $("ssCfgBackupMaxRefs").value = a.backupMaxRefs ?? 1;
      if ($("ssCfgBackupMultipart")) $("ssCfgBackupMultipart").value = a.backupMultipartField || "auto";
      if ($("ssCfgBackupRefMaxKB")) $("ssCfgBackupRefMaxKB").value = a.backupRefMaxKB ?? 600;

      if ($("ssCfgDefChar")) $("ssCfgDefChar").value = cfg.defaultCharacter || "大肥鱼Q版";
      if ($("ssCfgCdMin")) $("ssCfgCdMin").value = p.cooldownMin ?? 5;
      if ($("ssCfgProCdMin")) $("ssCfgProCdMin").value = p.proactiveCooldownMin ?? 45;
      if ($("ssCfgDailyLim")) $("ssCfgDailyLim").value = p.dailyLimit ?? 24;
      if ($("ssCfgContH")) $("ssCfgContH").value = c.visualContinuityHours ?? 2;
      if ($("ssCfgPoseTtl")) $("ssCfgPoseTtl").value = c.poseTtlMin ?? 30;
      if ($("ssCfgSceneTtl")) $("ssCfgSceneTtl").value = c.sceneTtlMin ?? 240;
      if ($("ssCfgStaleMin")) $("ssCfgStaleMin").value = o.staleProactiveMin ?? 15;
      if ($("ssCfgEnabled")) $("ssCfgEnabled").checked = cfg.enabled !== false;
      if ($("ssCfgAllowChat")) $("ssCfgAllowChat").checked = p.allowChatAuto !== false;
      if ($("ssCfgAllowProactive")) $("ssCfgAllowProactive").checked = p.allowProactive !== false;
      if ($("ssCfgAllowQzone")) $("ssCfgAllowQzone").checked = p.allowQzone !== false;
      if ($("ssCfgAllowBili")) $("ssCfgAllowBili").checked = p.allowBiliDynamic !== false;
      if ($("ssCfgFollowPet")) $("ssCfgFollowPet").checked = Boolean(c.followPetDress);
      if ($("ssFollowPet")) $("ssFollowPet").checked = Boolean(c.followPetDress);
      if ($("ssCfgHeadOnly")) $("ssCfgHeadOnly").checked = c.headOnlyOnOutfitChange !== false;
      if ($("ssCfgHeadCrop")) $("ssCfgHeadCrop").checked = Boolean(c.headOnlyAutoCrop);
      if ($("ssCfgBareFace")) $("ssCfgBareFace").checked = c.bareFaceNight !== false;
      if ($("ssCfgNightLight")) $("ssCfgNightLight").checked = c.nightLightGuard !== false;
      if ($("ssCfgActOverride")) $("ssCfgActOverride").checked = c.actionOverridePose !== false;
      if ($("ssCfgAutoCollage")) $("ssCfgAutoCollage").checked = c.autoDuoCollage !== false;
      if ($("ssCfgSilentMem")) $("ssCfgSilentMem").checked = o.silentPhotoMemory !== false;
      if ($("ssCfgSelfCheck")) $("ssCfgSelfCheck").checked = Boolean(o.selfCheck);
      if ($("ssCfgCondRules")) $("ssCfgCondRules").value = (c.conditionRules && c.conditionRules.length) ? JSON.stringify(c.conditionRules, null, 2) : "[]";
      if ($("ssCfgStyleChibi")) $("ssCfgStyleChibi").value = sp.chibi || "";
      if ($("ssCfgStyleAnime")) $("ssCfgStyleAnime").value = sp.anime || "";
    },
    async saveSettings() {
      let condRules = [];
      if ($("ssCfgCondRules")) {
        const rawCr = ($("ssCfgCondRules").value || "").trim();
        if (rawCr) {
          try {
            const parsed = JSON.parse(rawCr);
            if (!Array.isArray(parsed)) throw new Error("条件规则必须是 JSON 数组");
            condRules = parsed;
          } catch (err) {
            toast(`条件穿搭规则 JSON 格式错误：${err.message || err}`);
            return;
          }
        }
      }
      const patch = {
        enabled: $("ssCfgEnabled").checked,
        defaultCharacter: $("ssCfgDefChar").value,
        api: {
          provider: $("ssCfgProvider").value,
          baseUrl: $("ssCfgBaseUrl").value.trim(),
          apiKey: $("ssCfgApiKey").value.trim(),
          model: $("ssCfgModel").value.trim(),
          modelFallback: $("ssCfgModelFallback") ? $("ssCfgModelFallback").value.trim() : "",
          resolution: $("ssCfgResolution") ? $("ssCfgResolution").value : "standard",
          defaultAspect: $("ssCfgAspect").value,
          inputFidelity: $("ssCfgFidelity") ? $("ssCfgFidelity").value : "",
          multipartField: $("ssCfgMultipart") ? $("ssCfgMultipart").value : "auto",
          outputFormat: $("ssCfgOutFmt") ? $("ssCfgOutFmt").value : "",
          timeoutSec: Number($("ssCfgTimeout").value || 240),
          minGapSec: Number($("ssCfgMinGap") ? $("ssCfgMinGap").value : 2),
          refMaxKB: Number($("ssCfgRefMaxKB") ? $("ssCfgRefMaxKB").value : 3500),
          allowTextOnlyFallback: Boolean($("ssCfgAllowTextFallback") && $("ssCfgAllowTextFallback").checked),
          backupBaseUrl: $("ssCfgBackupBaseUrl") ? $("ssCfgBackupBaseUrl").value.trim() : "",
          backupApiKey: $("ssCfgBackupApiKey") ? $("ssCfgBackupApiKey").value.trim() : "",
          backupModel: $("ssCfgBackupModel") ? $("ssCfgBackupModel").value.trim() : "",
          backupMaxRefs: Number($("ssCfgBackupMaxRefs") ? $("ssCfgBackupMaxRefs").value : 1),
          backupMultipartField: $("ssCfgBackupMultipart") ? $("ssCfgBackupMultipart").value : "auto",
          backupRefMaxKB: Number($("ssCfgBackupRefMaxKB") ? $("ssCfgBackupRefMaxKB").value : 600),
        },
        policy: {
          cooldownMin: Number($("ssCfgCdMin").value || 0),
          proactiveCooldownMin: Number($("ssCfgProCdMin").value || 45),
          dailyLimit: Number($("ssCfgDailyLim").value || 24),
          allowChatAuto: $("ssCfgAllowChat").checked,
          allowProactive: $("ssCfgAllowProactive").checked,
          allowQzone: $("ssCfgAllowQzone").checked,
          allowBiliDynamic: $("ssCfgAllowBili").checked,
        },
        compose: {
          followPetDress: $("ssCfgFollowPet").checked,
          visualContinuityHours: Number($("ssCfgContH").value || 0),
          poseTtlMin: Number($("ssCfgPoseTtl") ? $("ssCfgPoseTtl").value : 30),
          sceneTtlMin: Number($("ssCfgSceneTtl") ? $("ssCfgSceneTtl").value : 240),
          headOnlyOnOutfitChange: Boolean(!$("ssCfgHeadOnly") || $("ssCfgHeadOnly").checked),
          headOnlyAutoCrop: Boolean($("ssCfgHeadCrop") && $("ssCfgHeadCrop").checked),
          bareFaceNight: Boolean(!$("ssCfgBareFace") || $("ssCfgBareFace").checked),
          nightLightGuard: Boolean(!$("ssCfgNightLight") || $("ssCfgNightLight").checked),
          actionOverridePose: Boolean(!$("ssCfgActOverride") || $("ssCfgActOverride").checked),
          autoDuoCollage: Boolean(!$("ssCfgAutoCollage") || $("ssCfgAutoCollage").checked),
          conditionRules: condRules,
          styleProfiles: {
            chibi: $("ssCfgStyleChibi").value.trim(),
            anime: $("ssCfgStyleAnime").value.trim(),
          },
        },
        output: {
          selfCheck: $("ssCfgSelfCheck").checked,
          staleProactiveMin: Number($("ssCfgStaleMin") ? $("ssCfgStaleMin").value : 15),
          silentPhotoMemory: Boolean(!$("ssCfgSilentMem") || $("ssCfgSilentMem").checked),
        },
      };
      const r = await api("/api/image-studio/config", patch);
      if (r && r.ok) {
        toast("自拍工作室配置已保存");
        this.refresh();
      } else {
        toast((r && r.error) || "保存失败");
      }
    },
  };

  if ($("tab-selfiestudio")) {
    $("btnSsPreview").addEventListener("click", () => SelfieStudio.preview());
    $("btnSsGenerate").addEventListener("click", () => SelfieStudio.generate(false));
    if ($("btnSsCancelJob")) $("btnSsCancelJob").addEventListener("click", () => SelfieStudio.cancelActiveJob());
    if ($("btnSsToggleCos")) $("btnSsToggleCos").addEventListener("click", () => { if ($("ssCosplayBox")) $("ssCosplayBox").hidden = !$("ssCosplayBox").hidden; });
    if ($("btnSsCloseCos")) $("btnSsCloseCos").addEventListener("click", () => { if ($("ssCosplayBox")) $("ssCosplayBox").hidden = true; });
    if ($("btnSsCosSearch")) $("btnSsCosSearch").addEventListener("click", () => SelfieStudio.searchCosplay());
    if ($("ssCosGrid")) {
      $("ssCosGrid").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-cos-shoot]");
        if (b) SelfieStudio.shootCosplay(Number(b.dataset.cosShoot || 0));
      });
    }
    if ($("ssStageBox")) {
      $("ssStageBox").addEventListener("click", (e) => {
        const rb = e.target.closest("button[data-ss-resend]");
        if (rb) SelfieStudio.resendHistory(rb.dataset.ssResend);
      });
    }
    if ($("btnSsDiagnose")) $("btnSsDiagnose").addEventListener("click", () => SelfieStudio.runDiagnose());
    if ($("btnSsResetTtl")) {
      $("btnSsResetTtl").addEventListener("click", async () => {
        const r = await api("/api/image-studio/visual-state/reset", {});
        if (r && r.ok) toast("已重置视觉状态 TTL（服装/姿势/表情/场景恢复默认）");
      });
    }
    $("btnSsResetForm").addEventListener("click", () => {
      if ($("ssPrompt")) $("ssPrompt").value = "";
      ["ssChar2", "ssOutfit", "ssHair", "ssShoe", "ssPoseAsset", "ssScene", "ssProp", "ssSituation", "ssExpression", "ssPose", "ssShot", "ssLight", "ssAspect", "ssResolution", "ssFidelity", "ssStyleProfile"].forEach((id) => { if ($(id)) $(id).value = ""; });
      ["ssSceneOnly", "ssHeadOnly", "ssDuoCollage", "ssRemoveHat", "ssRemoveOuter"].forEach((id) => { if ($(id)) $(id).checked = false; });
    });
    $("ssQuickChips").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-p]");
      if (!b) return;
      $("ssPrompt").value = b.dataset.p || "";
      SelfieStudio.preview();
    });
    $("ssLibCatSeg").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-cat]");
      if (!b) return;
      SelfieStudio.activeCat = b.dataset.cat;
      qsa("button", $("ssLibCatSeg")).forEach((x) => x.classList.toggle("active", x === b));
      $("ssEditorCard").hidden = true;
      SelfieStudio.renderLibrary();
    });
    $("btnSsNewEntry").addEventListener("click", () => SelfieStudio.openEditor(null));
    if ($("btnSsToggleImportOutfit")) {
      $("btnSsToggleImportOutfit").addEventListener("click", () => {
        const c = $("ssImportOutfitCard");
        if (c) c.hidden = !c.hidden;
      });
    }
    if ($("btnSsCloseImportOutfit")) {
      $("btnSsCloseImportOutfit").addEventListener("click", () => { $("ssImportOutfitCard").hidden = true; });
    }
    if ($("ssImpFile")) {
      $("ssImpFile").addEventListener("change", (e) => {
        if (e.target.files && e.target.files.length) SelfieStudio.addImportFiles(e.target.files);
        e.target.value = "";
      });
    }
    if ($("btnSsImpAddUrl")) {
      $("btnSsImpAddUrl").addEventListener("click", () => {
        const u = ($("ssImpUrl") ? $("ssImpUrl").value : "").trim();
        if (!u) { toast("请先输入 https:// 图片链接"); return; }
        if (!u.toLowerCase().startsWith("https://")) { toast("仅支持 https:// 网图链接"); return; }
        SelfieStudio.addImportRef(u, "网图");
        $("ssImpUrl").value = "";
      });
    }
    if ($("btnSsImpClearRefs")) {
      $("btnSsImpClearRefs").addEventListener("click", () => SelfieStudio.resetAnalyzeFlow(false));
    }
    if ($("ssImpThumbStrip")) {
      $("ssImpThumbStrip").addEventListener("click", (e) => {
        const del = e.target.closest("button[data-imp-del]");
        if (del) {
          const idx = Number(del.dataset.impDel);
          if (Number.isInteger(idx) && idx >= 0 && idx < SelfieStudio.importRefs.length) {
            SelfieStudio.importRefs.splice(idx, 1);
            if (SelfieStudio.importPrimaryIndex === idx) SelfieStudio.importPrimaryIndex = 0;
            else if (SelfieStudio.importPrimaryIndex > idx) SelfieStudio.importPrimaryIndex -= 1;
            SelfieStudio.renderImportThumbStrip();
          }
          return;
        }
        const tile = e.target.closest("[data-imp-primary]");
        if (tile) {
          const idx = Number(tile.dataset.impPrimary);
          if (Number.isInteger(idx) && idx >= 0 && idx < SelfieStudio.importRefs.length) {
            SelfieStudio.importPrimaryIndex = idx;
            SelfieStudio.renderImportThumbStrip();
          }
        }
      });
    }
    if ($("ssImpReviewList")) {
      $("ssImpReviewList").addEventListener("change", (e) => {
        const cb = e.target.closest("input[data-rev-enable]");
        if (!cb) return;
        const card = cb.closest(".ss-rev-card");
        if (card) card.classList.toggle("unchecked", !cb.checked);
      });
    }
    if ($("btnSsAnalyzeAssets")) {
      $("btnSsAnalyzeAssets").addEventListener("click", () => SelfieStudio.analyzeAssets());
    }
    if ($("btnSsCommitGenerate")) {
      $("btnSsCommitGenerate").addEventListener("click", () => SelfieStudio.commitAnalyzedAssets(true));
    }
    if ($("btnSsCommitTextOnly")) {
      $("btnSsCommitTextOnly").addEventListener("click", () => SelfieStudio.commitAnalyzedAssets(false));
    }
    if ($("btnSsResetAnalyze")) {
      $("btnSsResetAnalyze").addEventListener("click", () => SelfieStudio.resetAnalyzeFlow(true));
    }
    document.addEventListener("paste", (e) => {
      const card = $("ssImportOutfitCard");
      if (!card || card.hidden || ($("ssImpStep1") && $("ssImpStep1").hidden)) return;
      const items = (e.clipboardData && e.clipboardData.items) || [];
      const imgs = [];
      for (const it of items) {
        if (it.kind === "file" && /^image\/(png|jpeg|webp)$/i.test(it.type || "")) {
          const f = it.getAsFile();
          if (f) imgs.push(f);
        }
      }
      if (imgs.length) {
        e.preventDefault();
        SelfieStudio.addImportFiles(imgs);
        toast(`已粘贴 ${imgs.length} 张参考图`);
      }
    });
    $("btnSsCloseEditor").addEventListener("click", () => { $("ssEditorCard").hidden = true; });
    $("btnSsCancelEntry").addEventListener("click", () => { $("ssEditorCard").hidden = true; });
    $("btnSsSaveEntry").addEventListener("click", () => SelfieStudio.saveEditor());
    $("ssEdFileInput").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) SelfieStudio.uploadEditorImage(f);
      e.target.value = "";
    });
    $("btnSsEdGenSheet").addEventListener("click", () => {
      const eid = $("ssEdOrigId").value;
      if (eid) SelfieStudio.generateSheet(eid);
    });
    $("ssEdImgs").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-ss-del-img]");
      if (!btn) return;
      const eid = $("ssEdOrigId").value;
      const fn = btn.dataset.ssDelImg;
      const r = await api("/api/image-studio/entry/delete_image", { category: SelfieStudio.activeCat, id: eid, filename: fn });
      if (r && r.ok) {
        toast("已移除参考图");
        await SelfieStudio.refresh();
        if (r.entry) SelfieStudio.openEditor(r.entry);
      }
    });
    $("ssLibGrid").addEventListener("click", async (e) => {
      const ed = e.target.closest("button[data-ss-edit]");
      if (ed && SelfieStudio.data) {
        const list = (SelfieStudio.data.library && SelfieStudio.data.library[SelfieStudio.activeCat]) || [];
        const found = list.find((x) => x.id === ed.dataset.ssEdit);
        if (found) SelfieStudio.openEditor(found);
        return;
      }
      const sh = e.target.closest("button[data-ss-sheet]");
      if (sh) { SelfieStudio.generateSheet(sh.dataset.ssSheet); return; }
      const petBtn = e.target.closest("button[data-ss-pet]");
      if (petBtn) {
        const eid = petBtn.dataset.ssPet;
        const pick = prompt(`把「${eid}」做成 Q 版桌宠换装包并上桌：\n输入档位：full（39姿全量） / standard（22姿标准） / lite（8姿轻量）`, "full");
        if (!pick) return;
        const tier = ["lite", "standard", "full"].includes(pick.trim().toLowerCase()) ? pick.trim().toLowerCase() : "full";
        toast(`已提交「${eid}」桌宠换装包生成任务（${tier} 档），后台并发生成中…`);
        const r = await api("/api/image-studio/sync-to-pet", { outfit: eid, tier, activate: true });
        if (!r || !r.ok || !r.job) {
          toast(`提交失败：${(r && r.error) || "未知错误"}`);
          return;
        }
        const jid = r.job.id;
        let polls = 0;
        let missing = 0;
        const timer = setInterval(async () => {
          polls += 1;
          if (polls > 300) {
            clearInterval(timer);
            SelfieStudio.petSyncTimers.delete(timer);
            toast(`「${eid}」桌宠换装包轮询超时，请稍后查看桌宠衣柜`);
            return;
          }
          const jr = await api("/api/image-studio/jobs");
          if (!jr || !jr.ok) {
            missing += 1;
            if (missing >= 5) {
              clearInterval(timer);
              SelfieStudio.petSyncTimers.delete(timer);
            }
            return;
          }
          const job = (jr.jobs || []).find((x) => x.id === jid);
          if (!job) {
            missing += 1;
            if (missing >= 3) {
              clearInterval(timer);
              SelfieStudio.petSyncTimers.delete(timer);
            }
            return;
          }
          missing = 0;
          if (job.status === "running") return;
          clearInterval(timer);
          SelfieStudio.petSyncTimers.delete(timer);
          if (job.status === "done" && job.result) {
            toast(`「${eid}」桌宠换装包已生成（${job.result.succeeded}/${job.result.total} 帧）并自动上桌！`);
          } else {
            toast(`桌宠换装包生成失败：${job.error || "未知异常"}`);
          }
        }, 4000);
        SelfieStudio.petSyncTimers.add(timer);
        return;
      }
      const dl = e.target.closest("button[data-ss-del]");
      if (dl) {
        const eid = dl.dataset.ssDel;
        if (!confirm(`确定将「${eid}」移到回收站？`)) return;
        const r = await api("/api/image-studio/entry/delete", { category: SelfieStudio.activeCat, id: eid });
        if (r && r.ok) { toast("已移至回收站"); SelfieStudio.refresh(); }
      }
    });
    $("btnSsRefreshHist").addEventListener("click", () => SelfieStudio.refresh());
    $("ssHistGrid").addEventListener("click", (e) => {
      const rb = e.target.closest("button[data-ss-resend]");
      if (rb) { SelfieStudio.resendHistory(rb.dataset.ssResend); return; }
      const b = e.target.closest("button[data-ss-reuse]");
      if (!b || !SelfieStudio.data) return;
      const rec = (SelfieStudio.data.history || []).find((x) => x.id === b.dataset.ssReuse);
      if (!rec) return;
      $("ssPrompt").value = rec.prompt || "";
      const rv = rec.resolved || {};
      if (rv.characters && rv.characters[0] && $("ssChar")) $("ssChar").value = rv.characters[0];
      if ($("ssOutfit")) $("ssOutfit").value = rv.outfit || "";
      if ($("ssHair")) $("ssHair").value = rv.hair || "";
      if ($("ssShoe")) $("ssShoe").value = rv.shoe || "";
      if ($("ssPoseAsset")) $("ssPoseAsset").value = rv.poseAsset || "";
      if ($("ssSceneOnly")) $("ssSceneOnly").checked = Boolean(rv.sceneOnly);
      if ($("ssHeadOnly")) $("ssHeadOnly").checked = Boolean(rv.headOnly);
      if ($("ssDuoCollage")) $("ssDuoCollage").checked = Boolean(rv.duoCollage);
      if ($("ssScene")) $("ssScene").value = rv.scene || "";
      if ($("ssShot")) $("ssShot").value = rv.shot || "";
      if ($("ssLight")) $("ssLight").value = rv.light || "";
      if ($("ssAspect")) $("ssAspect").value = rec.aspect || "";
      // 切回拍一张子页
      const shootBtn = document.querySelector('#tab-selfiestudio .pane-nav button[data-pane="shoot"]');
      if (shootBtn) shootBtn.click();
      SelfieStudio.preview();
      toast("已载入同款参数，可微调后直接拍");
    });
    $("btnSsSaveCfg").addEventListener("click", () => SelfieStudio.saveSettings());
  }

  /* =================================================================== 启动 */
  VideoComposer.applyMode();
  Composer.loadLoras();
  Home.refresh();
  QZone.refresh(false);
  BiliLife.refresh(false);
  AgyChat.refresh(false);
  SelfieStudio.refresh();
  Phone.refresh(true);
  Studio.poll();
  Jobs.poll();
  api("/api/remote_auth/status").then((st) => {
    const btn = $("btnRemoteLogout");
    if (btn && st && st.remote) {
      btn.hidden = false;
      btn.addEventListener("click", async () => {
        await api("/api/remote_auth/logout", {});
        location.reload();
      });
    }
  }).catch(() => {});
  const _spInit = new URLSearchParams(location.search);
  const initial = _spInit.get("embed") || _spInit.get("tab") || (location.hash || "").replace("#", "");
  if (initial && CRUMBS[initial] && initial !== "home") {
    setTimeout(() => { currentTab = ""; goto(initial); onTabChanged(initial); }, 30);
  } else {
    $("crumbGroup").textContent = "总览"; $("crumbPage").textContent = "首页"; syncMobileTabbar("home");
  }
})();
