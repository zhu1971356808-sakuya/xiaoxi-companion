/* =====================================================================
   小汐观察舱 · Coopanion (Cortico) & AstrBot 官方插件库实时镜像
   特性：毫秒级服务端筛选分页、本地磁盘缓存图文 README、工具/评论/日志全量详情、
        一键「交给 AGY 看」待研清单 + 本地免费 AGY 深度架构评估。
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

  const proxyImgUrl = (u, thumb = false) => {
    const clean = safeHttpUrl(u);
    if (clean === "#") return "";
    if (clean.startsWith("/api/plugin-mirror/media")) return clean;
    return `/api/plugin-mirror/media?${thumb ? "thumb=1&" : ""}u=${encodeURIComponent(clean)}`;
  };

  const toast = (msg) => (window._xiaoxiToast ? window._xiaoxiToast(msg) : console.log(msg));

  async function api(url, payload, method) {
    const opt =
      payload !== undefined || method === "POST"
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}) }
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

  function fmtNum(n) {
    const v = Number(n || 0);
    if (v >= 10000) return `${(v / 10000).toFixed(1)}w`;
    if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
    return String(v);
  }

  function fmtDate(iso) {
    const s = String(iso || "").trim();
    if (!s) return "--";
    return s.slice(0, 10);
  }

  async function copyToClipboard(text) {
    try {
      await navigator.clipboard.writeText(String(text || ""));
      return true;
    } catch {
      try {
        const ta = document.createElement("textarea");
        ta.value = String(text || "");
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        return true;
      } catch {
        return false;
      }
    }
  }

  /* -------------------------------------------------------------------
     XSS-Safe Markdown 渲染器（支持图文混排、本地镜像图片代理、表格、代码块）
     ------------------------------------------------------------------- */
  function renderSafeMarkdown(mdRaw) {
    if (!mdRaw || !String(mdRaw).trim()) {
      return `<div class="empty-mini">暂无 README 正文</div>`;
    }
    const text = String(mdRaw).replace(/\r\n/g, "\n");
    const tokens = [];
    const putTok = (html) => {
      const idx = tokens.length;
      tokens.push(html);
      return `\u0000TOK${idx}\u0000`;
    };

    // 1. 提取围栏代码块
    let work = text.replace(/```([a-zA-Z0-9_+\-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      return putTok(
        `<pre class="pm-code-block"><code data-lang="${esc(lang || "")}">${esc(code.replace(/\n$/, ""))}</code></pre>`
      );
    });

    // 2. 提取 HTML <img>（常见居中截图）并安全转代理图
    work = work.replace(/<img\b[^>]*>/gi, (tag) => {
      const mSrc = tag.match(/\bsrc\s*=\s*["']([^"']+)["']/i);
      const mAlt = tag.match(/\balt\s*=\s*["']([^"']*)["']/i);
      if (!mSrc) return "";
      const rawU = mSrc[1].trim();
      if (!/^https?:\/\//i.test(rawU)) return "";
      const isBadge = /(shields\.io|badgen\.net|badge\.fury\.io|codecov\.io|komarev\.com|star-history)/i.test(rawU) || /\.svg(\?|$)/i.test(rawU);
      if (isBadge) {
        return putTok(`<span class="pm-md-badge-skip" title="${esc(mAlt ? mAlt[1] : rawU)}">🏷️ ${esc((mAlt && mAlt[1]) || "badge")}</span>`);
      }
      const pUrl = proxyImgUrl(rawU, false);
      const alt = mAlt ? mAlt[1] : "";
      return putTok(
        `<a class="pm-md-img-wrap" href="${esc(pUrl)}" target="_blank" rel="noopener noreferrer"><img src="${esc(pUrl)}" alt="${esc(alt)}" loading="lazy" /></a>`
      );
    });

    // 3. 提取 Markdown 图片 ![alt](url)
    work = work.replace(/!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+["'][^"']*["'])?\s*\)/g, (_, alt, rawU) => {
      if (!/^https?:\/\//i.test(rawU)) return "";
      const isBadge = /(shields\.io|badgen\.net|badge\.fury\.io|codecov\.io|komarev\.com|star-history)/i.test(rawU) || /\.svg(\?|$)/i.test(rawU);
      if (isBadge) {
        return putTok(`<span class="pm-md-badge-skip" title="${esc(alt || rawU)}">🏷️ ${esc(alt || "badge")}</span>`);
      }
      const pUrl = proxyImgUrl(rawU, false);
      return putTok(
        `<a class="pm-md-img-wrap" href="${esc(pUrl)}" target="_blank" rel="noopener noreferrer"><img src="${esc(pUrl)}" alt="${esc(alt)}" loading="lazy" /></a>`
      );
    });

    // 4. 清理残余 HTML 排版标签（如 <p align="center">、<details>、<br> 等）避免满屏尖括号
    work = work
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/<\/?(?:p|div|center|details|summary|section|article|header|footer|span|kbd|sub|sup|hr)\b[^>]*>/gi, "\n");

    // 5. 逐行渲染块级结构（先全局转义再做行内格式）
    const inlineFmt = (line) => {
      let s = esc(line);
      // 行内代码
      s = s.replace(/`([^`]+)`/g, (_, c) => `<code class="pm-inline-code">${c}</code>`);
      // 链接 [text](url)
      s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
        const clean = safeHttpUrl(url.replace(/&amp;/g, "&"));
        if (clean === "#") return label;
        return `<a href="${esc(clean)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
      });
      // 粗体 / 斜体 / 删除线
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");
      s = s.replace(/(^|[\s(（])\*([^*\n]+)\*(?=[\s)）.,，。!?]|$)/g, "$1<em>$2</em>");
      // 还原 token
      s = s.replace(/\u0000TOK(\d+)\u0000/g, (_, i) => tokens[Number(i)] || "");
      return s;
    };

    const lines = work.split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const ln = lines[i];
      const trimmed = ln.trim();
      if (!trimmed) {
        i += 1;
        continue;
      }
      // 独立代码块或图片 token
      if (/^\u0000TOK\d+\u0000$/.test(trimmed)) {
        out.push(trimmed.replace(/\u0000TOK(\d+)\u0000/g, (_, idx) => tokens[Number(idx)] || ""));
        i += 1;
        continue;
      }
      // 标题
      const mh = trimmed.match(/^(#{1,6})\s+(.+)$/);
      if (mh) {
        const lv = Math.min(6, mh[1].length);
        out.push(`<h${lv}>${inlineFmt(mh[2])}</h${lv}>`);
        i += 1;
        continue;
      }
      // 分隔线
      if (/^([-*_])\1{2,}$/.test(trimmed)) {
        out.push("<hr />");
        i += 1;
        continue;
      }
      // 引用块
      if (trimmed.startsWith(">")) {
        const bq = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          bq.push(inlineFmt(lines[i].trim().replace(/^>\s?/, "")));
          i += 1;
        }
        out.push(`<blockquote>${bq.join("<br />")}</blockquote>`);
        continue;
      }
      // Markdown 表格
      if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
        const splitRow = (r) =>
          r
            .trim()
            .replace(/^\|/, "")
            .replace(/\|$/, "")
            .split("|")
            .map((c) => c.trim());
        const head = splitRow(trimmed);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          bodyRows.push(splitRow(lines[i]));
          i += 1;
        }
        const ths = head.map((c) => `<th>${inlineFmt(c)}</th>`).join("");
        const trs = bodyRows
          .map((row) => `<tr>${head.map((_, ci) => `<td>${inlineFmt(row[ci] || "")}</td>`).join("")}</tr>`)
          .join("");
        out.push(`<div class="pm-table-wrap"><table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`);
        continue;
      }
      // 无序/有序列表
      if (/^[-*+]\s+/.test(trimmed) || /^\d+\.\s+/.test(trimmed)) {
        const ordered = /^\d+\.\s+/.test(trimmed);
        const tag = ordered ? "ol" : "ul";
        const lis = [];
        while (
          i < lines.length &&
          (ordered ? /^\d+\.\s+/.test(lines[i].trim()) : /^[-*+]\s+/.test(lines[i].trim()))
        ) {
          const content = lines[i].trim().replace(ordered ? /^\d+\.\s+/ : /^[-*+]\s+/, "");
          lis.push(`<li>${inlineFmt(content)}</li>`);
          i += 1;
        }
        out.push(`<${tag}>${lis.join("")}</${tag}>`);
        continue;
      }
      // 普通段落
      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(#{1,6}\s|>\s?|[-*+]\s|\d+\.\s|([-*_])\2{2,}$|\u0000TOK\d+\u0000$)/.test(lines[i].trim())
      ) {
        para.push(inlineFmt(lines[i].trim()));
        i += 1;
      }
      if (para.length) out.push(`<p>${para.join("<br />")}</p>`);
    }
    return out.join("\n");
  }

  /* -------------------------------------------------------------------
     PluginMirror 主控制器
     ------------------------------------------------------------------- */
  const PluginMirror = {
    status: null,
    state: {
      source: "all",
      q: "",
      category: "",
      tag: "",
      sort: "updated",
      onlyNew: false,
      hasImage: false,
      onlyHandoff: false,
      onlyFavorite: false,
      page: 1,
      pageSize: 36,
    },
    listData: null,
    favorites: [],
    handoffs: [],
    currentDetail: null,
    currentDetailTab: "readme",
    syncPollTimer: null,
    reviewPollTimer: null,
    searchTimer: null,
    initialized: false,

    async refreshBadge() {
      const st = await api("/api/plugin-mirror/status");
      if (!st || !st.ok) return;
      this.status = st;
      const b = $("navPluginsBadge");
      if (b) b.textContent = String((st.counts && st.counts.total) || 0);
    },

    async enter() {
      await this.loadStatus();
      await Promise.all([this.loadList(), this.loadFavorites(), this.loadHandoffs()]);
      this.initialized = true;
    },

    leave() {
      if (this.syncPollTimer) {
        clearInterval(this.syncPollTimer);
        this.syncPollTimer = null;
      }
      if (this.reviewPollTimer) {
        clearInterval(this.reviewPollTimer);
        this.reviewPollTimer = null;
      }
    },

    async loadStatus() {
      const st = await api("/api/plugin-mirror/status");
      if (!st || !st.ok) return;
      this.status = st;
      const counts = st.counts || {};
      if ($("navPluginsBadge")) $("navPluginsBadge").textContent = String(counts.total || 0);
      if ($("pmChipTotal")) $("pmChipTotal").textContent = `📦 总镜像：${counts.total || 0}`;
      if ($("pmChipCoop")) $("pmChipCoop").textContent = `🐾 Coopanion：${counts.coopanion || 0}`;
      if ($("pmChipAstr")) $("pmChipAstr").textContent = `✨ AstrBot：${counts.astrbot || 0}`;
      if ($("pmChipSync")) {
        const ts = st.lastSyncAt ? st.lastSyncAt.replace("T", " ").slice(5, 16) : "尚未同步";
        $("pmChipSync").textContent = st.syncing ? "🔄 正在同步上游…" : `⏱️ 同步：${ts}`;
      }
      if ($("pmChipFav")) {
        $("pmChipFav").textContent = `⭐ 收藏：${st.favoriteCount || 0}`;
      }
      if ($("pmChipHandoff")) {
        $("pmChipHandoff").textContent = `📌 交给 AGY：${st.handoffPending || 0} 待看 / ${st.handoffTotal || 0}`;
      }
      if ($("pmAutoSyncChk")) $("pmAutoSyncChk").checked = st.autoSync !== false;
      this.populateCategoryFilter();
    },

    populateCategoryFilter() {
      const sel = $("pmCategorySel");
      if (!sel || !this.status) return;
      const cur = this.state.category;
      const opts = [`<option value="">全部分类</option>`];
      const src = this.state.source;
      if (src === "all" || src === "coopanion") {
        const kinds = this.status.corticoKinds || {};
        Object.keys(kinds).forEach((k) => {
          opts.push(`<option value="${esc(k)}">🐾 ${esc(kinds[k])}</option>`);
        });
      }
      if (src === "all" || src === "astrbot") {
        const cats = this.status.astrbotCategories || {};
        Object.keys(cats).forEach((k) => {
          opts.push(`<option value="${esc(k)}">✨ ${esc(cats[k])}</option>`);
        });
      }
      sel.innerHTML = opts.join("");
      if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
      else {
        sel.value = "";
        this.state.category = "";
      }
    },

    async loadList() {
      const grid = $("pmGrid");
      if (grid) grid.classList.add("loading");
      const s = this.state;
      const qs = new URLSearchParams({
        source: s.source,
        q: s.q,
        category: s.category,
        tag: s.tag,
        sort: s.sort,
        only_new: s.onlyNew ? "1" : "0",
        has_image: s.hasImage ? "1" : "0",
        only_handoff: s.onlyHandoff ? "1" : "0",
        only_favorite: s.onlyFavorite ? "1" : "0",
        page: String(s.page),
        page_size: String(s.pageSize),
      });
      const r = await api(`/api/plugin-mirror/list?${qs.toString()}`);
      if (grid) grid.classList.remove("loading");
      if (!r || !r.ok) {
        if (grid) grid.innerHTML = `<div class="empty-mini">加载插件列表失败：${esc((r && r.error) || "未知错误")}</div>`;
        return;
      }
      this.listData = r;
      this.renderHotTags(r.topTags || []);
      this.renderGrid(r);
    },

    renderHotTags(tags) {
      const box = $("pmHotTags");
      if (!box) return;
      if (!tags.length) {
        box.innerHTML = "";
        return;
      }
      const cur = this.state.tag;
      const resetChip = cur
        ? `<button type="button" class="pm-tag-chip active" data-pm-tag="">✕ 清除标签「${esc(cur)}」</button>`
        : "";
      box.innerHTML =
        resetChip +
        tags
          .slice(0, 18)
          .map(
            (t) =>
              `<button type="button" class="pm-tag-chip${cur === t.id ? " active" : ""}" data-pm-tag="${esc(t.id)}">${esc(
                t.label
              )} <small>${t.count}</small></button>`
          )
          .join("");
    },

    renderGrid(r) {
      const grid = $("pmGrid");
      const meta = $("pmResultMeta");
      const pager = $("pmPager");
      if (meta) {
        meta.textContent = `共匹配 ${r.total || 0} 个插件 · 第 ${r.page || 1} / ${r.totalPages || 1} 页`;
      }
      if (!grid) return;
      const items = r.items || [];
      if (!items.length) {
        const emptyHint =
          this.status && (this.status.counts?.total || 0) === 0
            ? "镜像尚未同步完成，请点上方「🔄 立即同步」或稍等几秒刷新"
            : "当前筛选条件下没有匹配的插件，试试清空搜索词或切换来源";
        grid.innerHTML = `<div class="empty-mini">${esc(emptyHint)}</div>`;
        if (pager) pager.innerHTML = "";
        return;
      }

      const tagDefs = (this.status && this.status.corticoTagDefs) || {};
      grid.innerHTML = items
        .map((it) => {
          const isCoop = it.source === "coopanion";
          const initial = (it.displayName || it.name || "?").replace(/^@/, "").slice(0, 2).toUpperCase();
          const logoHtml = it.logoProxy
            ? `<img class="pm-card-logo" src="${esc(it.logoProxy)}" alt="" loading="lazy" />`
            : `<div class="pm-card-logo-fallback ${isCoop ? "coop" : "astr"}">${esc(initial)}</div>`;

          const coverUrl = (it.screenshotProxies && it.screenshotProxies[0]) || "";
          const coverHtml = coverUrl
            ? `<div class="pm-card-cover" data-pm-open="${esc(it.id)}"><img src="${esc(coverUrl)}" alt="${esc(it.displayName)}" loading="lazy" /></div>`
            : "";

          const badges = [
            `<span class="pm-src-badge ${isCoop ? "coop" : "astr"}">${isCoop ? "🐾 Coopanion" : "✨ AstrBot"}</span>`,
            it.official ? `<span class="pm-mini-badge official">官方</span>` : "",
            it.isNew ? `<span class="pm-mini-badge new">NEW</span>` : "",
            it.deprecated ? `<span class="pm-mini-badge warn">已弃用</span>` : "",
            it.favorited ? `<span class="pm-mini-badge fav">⭐ 已收藏</span>` : "",
            it.handoff ? `<span class="pm-mini-badge handoff">📌 已交给AGY</span>` : "",
          ]
            .filter(Boolean)
            .join("");

          const tagPills = (it.tags || [])
            .slice(0, 4)
            .map((t, idx) => {
              const lbl = (it.tagLabels && it.tagLabels[idx]) || t;
              const hint = tagDefs[t] ? tagDefs[t].hint : "";
              return `<span class="pm-card-tag" title="${esc(hint || lbl)}">${esc(lbl)}</span>`;
            })
            .join("");

          const sm = it.summary || {};
          const extraStat =
            isCoop && (sm.tools || sm.events)
              ? `<span>🛠 ${sm.tools || 0}工具${sm.toolTokens ? `/${sm.toolTokens}tok` : ""}</span>`
              : "";
          const linkUrl = safeHttpUrl(it.repo || it.npm || it.homepage || "");

          return `
            <article class="card v2 pm-card${it.favorited ? " favorited" : ""}${it.handoff ? " handed" : ""}">
              ${coverHtml}
              <div class="pm-card-top" data-pm-open="${esc(it.id)}">
                ${logoHtml}
                <div class="pm-card-head">
                  <div class="pm-card-title" title="${esc(it.displayName)}">${esc(it.displayName)}</div>
                  <div class="pm-card-pkg" title="${esc(it.name)}">${esc(it.name)}</div>
                </div>
              </div>
              <div class="pm-card-badges">${badges}<span class="pm-cat-pill">${esc(it.categoryLabel || it.category)}</span></div>
              <div class="pm-card-desc" title="${esc(it.desc || "")}">${esc(it.desc || "（暂无简介）")}</div>
              ${tagPills ? `<div class="pm-card-tags">${tagPills}</div>` : ""}
              <div class="pm-card-stats">
                ${it.stars ? `<span>⭐ ${esc(fmtNum(it.stars))}</span>` : ""}
                ${it.downloads ? `<span>⬇️ ${esc(fmtNum(it.downloads))}</span>` : ""}
                ${extraStat}
                ${it.version ? `<span>v${esc(it.version)}</span>` : ""}
                <span class="pm-stat-right">${esc(it.author || "--")} · ${esc(fmtDate(it.updatedAt))}</span>
              </div>
              <div class="pm-card-actions">
                <button type="button" class="btn-v2 primary sm" data-pm-open="${esc(it.id)}">📖 详情</button>
                <button type="button" class="btn-v2 ghost sm pm-fav-btn${it.favorited ? " active" : ""}" data-pm-fav="${esc(it.id)}">${it.favorited ? "⭐ 已收藏" : "☆ 收藏"}</button>
                <button type="button" class="btn-v2 ghost sm" data-pm-handoff="${esc(it.id)}">${it.handoff ? "📌 已标星" : "🤖 交给 AGY"}</button>
                ${linkUrl !== "#" ? `<a class="btn-v2 ghost sm" href="${esc(linkUrl)}" target="_blank" rel="noopener noreferrer">🔗 原站</a>` : ""}
              </div>
            </article>
          `;
        })
        .join("");

      if (pager) {
        const cur = r.page || 1;
        const tot = r.totalPages || 1;
        pager.innerHTML = `
          <button type="button" class="btn-v2 ghost sm" data-pm-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>← 上一页</button>
          <span class="muted small">第 ${cur} / ${tot} 页（共 ${r.total || 0} 项）</span>
          <button type="button" class="btn-v2 ghost sm" data-pm-page="${cur + 1}" ${cur >= tot ? "disabled" : ""}>下一页 →</button>
        `;
      }
    },

    /* ---------------- 实时同步 ---------------- */
    async triggerSync(sources) {
      const btn = $("btnPmSyncNow");
      const ban = $("pmSyncBanner");
      if (btn) btn.disabled = true;
      if (ban) {
        ban.hidden = false;
        ban.textContent = "⏳ 正在实时同步 Coopanion (Cortico) 与 AstrBot 官方插件市场…";
      }
      const r = await api("/api/plugin-mirror/sync", sources ? { sources } : {});
      if (!r || !r.ok || !r.job) {
        if (btn) btn.disabled = false;
        if (ban) ban.textContent = `❌ 启动同步失败：${(r && r.error) || "未知错误"}`;
        return;
      }
      const jid = r.job.id;
      if (this.syncPollTimer) clearInterval(this.syncPollTimer);
      let polls = 0;
      this.syncPollTimer = setInterval(async () => {
        polls += 1;
        if (polls > 120) {
          clearInterval(this.syncPollTimer);
          this.syncPollTimer = null;
          if (btn) btn.disabled = false;
          if (ban) ban.textContent = "⚠️ 同步轮询超时，请手动刷新状态";
          return;
        }
        const jr = await api("/api/plugin-mirror/jobs");
        if (!jr || !jr.ok) return;
        const job = (jr.jobs || []).find((x) => x.id === jid);
        if (!job) return;
        const sec = Math.max(1, Math.round(Date.now() / 1000 - Number(job.startedAt || 0)));
        if (job.status === "running") {
          if (ban) ban.textContent = `⏳ 正在拉取上游全量插件清单…（已耗时 ${sec} 秒）`;
          return;
        }
        clearInterval(this.syncPollTimer);
        this.syncPollTimer = null;
        if (btn) btn.disabled = false;
        if (job.status === "done" && job.result) {
          const res = job.result;
          const c = res.counts || {};
          if (ban) {
            ban.textContent = `✅ 同步完成（${res.elapsedSec || sec}s）：共 ${c.total || 0} 个插件（Coopanion ${c.coopanion || 0} / AstrBot ${c.astrbot || 0}，新增 ${res.addedCount || 0}，更新 ${res.updatedCount || 0}）`;
          }
          toast(`插件库镜像已更新：共 ${c.total || 0} 个插件`);
          await this.loadStatus();
          await this.loadList();
        } else {
          if (ban) ban.textContent = `❌ 同步失败：${job.error || "未知异常"}`;
          toast(`同步失败：${job.error || "未知异常"}`);
        }
      }, 1200);
    },

    /* ---------------- 全量图文详情抽屉 ---------------- */
    async openDetail(pluginId, force = false) {
      const modal = $("pmDetailModal");
      if (!modal) return;
      modal.hidden = false;
      document.body.classList.add("pm-modal-open");
      $("pmDetBody").innerHTML = `<div class="empty-mini" style="padding:40px 0">⏳ 正在拉取完整图文 README、工具定义、更新日志与社区评论…</div>`;
      $("pmDetTitle").textContent = "加载详情中…";
      $("pmDetSub").textContent = pluginId;
      $("pmDetLinks").innerHTML = "";
      $("pmDetMetaGrid").innerHTML = "";
      $("pmDetGallery").innerHTML = "";
      $("pmDetGallery").hidden = true;
      $("pmDetReviewBanner").hidden = true;

      const r = await api(`/api/plugin-mirror/detail?id=${encodeURIComponent(pluginId)}&force=${force ? "1" : "0"}`);
      if (!r || !r.ok || !r.plugin) {
        $("pmDetBody").innerHTML = `<div class="empty-mini">加载失败：${esc((r && r.error) || "未知错误")}</div>`;
        return;
      }
      this.currentDetail = r;
      this.currentDetailTab = "readme";
      this.renderDetailHeader(r);
      this.renderDetailTab("readme");
    },

    closeDetail() {
      const modal = $("pmDetailModal");
      if (modal) modal.hidden = true;
      document.body.classList.remove("pm-modal-open");
      if (this.reviewPollTimer) {
        clearInterval(this.reviewPollTimer);
        this.reviewPollTimer = null;
      }
    },

    renderDetailHeader(r) {
      const p = r.plugin;
      const gh = r.githubInfo || {};
      const isCoop = p.source === "coopanion";
      const logoUrl = p.logo ? proxyImgUrl(p.logo, true) : "";
      if ($("pmDetLogoWrap")) {
        $("pmDetLogoWrap").innerHTML = logoUrl
          ? `<img src="${esc(logoUrl)}" alt="" />`
          : `<div class="pm-card-logo-fallback lg ${isCoop ? "coop" : "astr"}">${esc((p.displayName || "?").slice(0, 2).toUpperCase())}</div>`;
      }
      $("pmDetTitle").textContent = p.displayName || p.name;
      $("pmDetSub").textContent = `${isCoop ? "Coopanion (Cortico)" : "AstrBot"} · ${p.name} · v${p.version || "--"} · ${r.fromCache ? "本地缓存" : "刚刚实时抓取"}`;

      const noteEl = $("pmHandoffNote");
      if (noteEl) {
        noteEl.value = (r.handoff && r.handoff.note) || "";
      }
      const detFavBtn = $("btnPmDetFav");
      if (detFavBtn) {
        const isFav = Boolean(r.favorited);
        detFavBtn.classList.toggle("active", isFav);
        detFavBtn.textContent = isFav ? "⭐ 已收藏" : "☆ 收藏";
      }

      // 外链与安装提示
      const links = [];
      const addLink = (url, label) => {
        const clean = safeHttpUrl(url);
        if (clean !== "#") {
          links.push(`<a class="btn-v2 ghost sm" href="${esc(clean)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`);
        }
      };
      addLink(p.repo, "GitHub 仓库 ↗");
      addLink(p.npm, "NPM 包 ↗");
      if (p.homepage && p.homepage !== p.repo && p.homepage !== p.npm) addLink(p.homepage, "项目主页 ↗");
      addLink(p.discussionUrl, `社区讨论 (${p.discussionComments || 0}) ↗`);
      addLink(p.downloadUrl, "直链包下载 ↗");
      links.push(`<button type="button" class="btn-v2 ghost sm" id="btnPmCopyInstall">📋 复制安装方式</button>`);
      $("pmDetLinks").innerHTML = links.join("");
      if ($("btnPmCopyInstall")) {
        $("btnPmCopyInstall").addEventListener("click", async () => {
          await copyToClipboard(p.installHint || p.repo || p.name);
          toast("已复制安装方式到剪贴板");
        });
      }

      // 全量结构化元数据表
      const sm = p.summary || {};
      const metaCells = [
        ["作者 / 维护者", [p.author, ...(p.maintainers || [])].filter((x, i, a) => x && a.indexOf(x) === i).join(", ") || "--"],
        ["分类 / 类型", `${p.categoryLabel || p.category} (${p.kind || "plugin"})`],
        ["版本", `v${p.version || "--"}${p.versionCount > 1 ? `（共 ${p.versionCount} 版）` : ""}`],
        ["许可证", p.license || gh.license || "--"],
        ["Star / Fork", `⭐ ${p.stars || gh.stars || 0}${gh.forks ? ` · 🍴 ${gh.forks}` : ""}${gh.openIssues ? ` · 🐞 ${gh.openIssues}` : ""}`],
        ["下载量", p.downloads ? `${fmtNum(p.downloads)} 总${p.downloadsMonth ? ` / ${fmtNum(p.downloadsMonth)} 月` : ""}${p.downloadsWeek ? ` / ${fmtNum(p.downloadsWeek)} 周` : ""}` : "--"],
        ["更新时间", fmtDate(p.updatedAt || gh.pushedAt)],
        ["平台 / 兼容", [...(p.supportPlatforms || []), p.compatVersion].filter(Boolean).join(" · ") || "通用"],
      ];
      if (isCoop && (sm.tools !== undefined || sm.protocols)) {
        const cap = sm.protocols
          ? `协议: ${(sm.protocols || []).join(", ")}`
          : `工具 ${sm.tools || 0} · 事件 ${sm.events || 0} · Token ${sm.toolTokens || 0}+${sm.envPromptTokens || 0}`;
        metaCells.push(["扩展能力统计", cap]);
      }
      if (p.tagLabels && p.tagLabels.length) {
        metaCells.push(["标签", p.tagLabels.join("、")]);
      }
      $("pmDetMetaGrid").innerHTML = metaCells
        .map(([k, v]) => `<div class="pm-meta-cell"><span>${esc(k)}</span><b>${esc(v)}</b></div>`)
        .join("");

      // 截图 & README 实拍画廊
      const gal = $("pmDetGallery");
      const imgs = r.galleryProxies || [];
      if (imgs.length) {
        gal.hidden = false;
        gal.innerHTML = imgs
          .map(
            (u) =>
              `<a class="pm-gal-item" href="${esc(u)}" target="_blank" rel="noopener noreferrer"><img src="${esc(u)}" alt="截图预览" loading="lazy" /></a>`
          )
          .join("");
      } else {
        gal.hidden = true;
        gal.innerHTML = "";
      }

      // 更新详情子标签计数
      const toolsCount = ((r.describe && r.describe.tools) || []).length;
      const eventsCount = ((r.describe && r.describe.events) || []).length;
      const commCount = (r.comments || []).length;
      qsa("#pmDetTabBar button[data-dtab]").forEach((b) => {
        const t = b.dataset.dtab;
        b.classList.toggle("active", t === this.currentDetailTab);
        if (t === "tools") {
          b.hidden = !isCoop && toolsCount === 0 && eventsCount === 0;
          b.textContent = `🛠️ 工具与事件 (${toolsCount + eventsCount})`;
        } else if (t === "comments") {
          b.hidden = commCount === 0;
          b.textContent = `💬 社区评论 (${commCount})`;
        } else if (t === "review") {
          b.textContent = r.aiReview ? "🧠 AGY 评估 ✓" : "🧠 AGY 评估";
        }
      });
    },

    renderDetailTab(tab) {
      const r = this.currentDetail;
      if (!r) return;
      this.currentDetailTab = tab;
      qsa("#pmDetTabBar button[data-dtab]").forEach((b) => b.classList.toggle("active", b.dataset.dtab === tab));
      const body = $("pmDetBody");
      if (!body) return;

      if (tab === "readme") {
        const p = r.plugin || {};
        const intro = p.desc
          ? `<div class="pm-det-summary-box"><b>官方简介：</b>${esc(p.desc)}${p.descEn ? `<div class="muted small" style="margin-top:4px">${esc(p.descEn)}</div>` : ""}</div>`
          : "";
        const srcNote = r.readmeSource ? `<div class="muted small" style="margin-bottom:8px">文档来源：${esc(r.readmeSource)}</div>` : "";
        body.innerHTML = `${intro}${srcNote}<div class="pm-md-content">${renderSafeMarkdown(r.readme || "")}</div>`;
        return;
      }

      if (tab === "tools") {
        const d = r.describe || {};
        const tools = d.tools || [];
        const events = d.events || [];
        const prompts = d.prompts || [];
        if (!tools.length && !events.length && !prompts.length) {
          body.innerHTML = `<div class="empty-mini">该插件未声明结构化工具或事件 Schema</div>`;
          return;
        }
        const toolsHtml = tools
          .map((t) => {
            const sum = (t.summary && (t.summary.zh || t.summary.en)) || t.description || "";
            const props = (t.parameters && t.parameters.properties) || {};
            const reqs = new Set((t.parameters && t.parameters.required) || []);
            const pRows = Object.keys(props)
              .map((pk) => {
                const pv = props[pk] || {};
                return `<tr><td><code>${esc(pk)}</code>${reqs.has(pk) ? " <b>*</b>" : ""}</td><td>${esc(pv.type || "")}</td><td>${esc(pv.description || "")}</td></tr>`;
              })
              .join("");
            return `
              <div class="pm-tool-card">
                <div class="pm-tool-head"><code>${esc(t.name)}</code><span class="muted small">${esc((t.tags || []).join(" · "))}</span></div>
                <div class="pm-tool-desc">${esc(sum)}</div>
                ${pRows ? `<div class="pm-table-wrap"><table><thead><tr><th>参数</th><th>类型</th><th>说明</th></tr></thead><tbody>${pRows}</tbody></table></div>` : ""}
              </div>
            `;
          })
          .join("");
        const evHtml = events.length
          ? `<h4>触发事件 (${events.length})</h4>` +
            events
              .map((ev) => `<div class="pm-tool-card"><code>${esc(ev.name || ev.type || "")}</code> — ${esc((ev.summary && ev.summary.zh) || ev.description || "")}</div>`)
              .join("")
          : "";
        body.innerHTML = `<div class="pm-tools-list">${toolsHtml}${evHtml}</div>`;
        return;
      }

      if (tab === "comments") {
        const list = r.comments || [];
        if (!list.length) {
          body.innerHTML = `<div class="empty-mini">暂无社区讨论评论</div>`;
          return;
        }
        body.innerHTML = list
          .map((c) => {
            const replies = (c.replies || [])
              .map(
                (rp) => `
                  <div class="pm-comment-reply">
                    <div class="pm-comment-head"><b>@${esc(rp.author || "")}</b><span class="muted small">${esc(fmtDate(rp.createdAt))}</span></div>
                    <div class="pm-md-content">${renderSafeMarkdown(rp.body || "")}</div>
                  </div>
                `
              )
              .join("");
            return `
              <div class="pm-comment-card">
                <div class="pm-comment-head"><b>@${esc(c.author || "")}</b><span class="muted small">${esc(fmtDate(c.createdAt))}</span></div>
                <div class="pm-md-content">${renderSafeMarkdown(c.body || "")}</div>
                ${replies}
              </div>
            `;
          })
          .join("");
        return;
      }

      if (tab === "changelog") {
        const vers = r.changelogVersions || {};
        const vKeys = Object.keys(vers);
        if (vKeys.length) {
          body.innerHTML = vKeys
            .map(
              (vk) =>
                `<div class="pm-tool-card"><div class="pm-tool-head"><b>v${esc(vk)}</b></div><div class="pm-md-content">${renderSafeMarkdown(vers[vk])}</div></div>`
            )
            .join("");
          return;
        }
        if (r.changelogMd) {
          body.innerHTML = `<div class="pm-md-content">${renderSafeMarkdown(r.changelogMd)}</div>`;
          return;
        }
        body.innerHTML = `<div class="empty-mini">暂无更新日志</div>`;
        return;
      }

      if (tab === "review") {
        if (r.aiReview && r.aiReview.markdown) {
          const rv = r.aiReview;
          body.innerHTML = `
            <div class="pm-det-summary-box">
              <b>本地 AGY 深度评估</b> · 生成于 ${esc(rv.at || "")}（耗时 ${esc(rv.elapsedSec || "--")}s）
              ${rv.question ? `<div class="muted small">关注问题：${esc(rv.question)}</div>` : ""}
            </div>
            <div class="pm-md-content">${renderSafeMarkdown(rv.markdown)}</div>
          `;
        } else {
          body.innerHTML = `<div class="empty-mini">还没有生成深度评估，点上方「🧠 让本地 AGY 立即深度评估」即可免费生成（约 15~25 秒）</div>`;
        }
      }
    },

    /* ---------------- 我的收藏 ---------------- */
    async toggleFavorite(pluginId) {
      const r = await api("/api/plugin-mirror/favorite/toggle", { pluginId });
      if (!r || !r.ok) {
        toast((r && r.error) || "收藏操作失败");
        return;
      }
      const isFav = Boolean(r.favorited);
      toast(isFav ? "⭐ 已加入我的收藏" : "已取消收藏");
      if (this.currentDetail && this.currentDetail.pluginId === pluginId) {
        this.currentDetail.favorited = isFav;
        this.currentDetail.favorite = r.favorite || null;
        const detFavBtn = $("btnPmDetFav");
        if (detFavBtn) {
          detFavBtn.classList.toggle("active", isFav);
          detFavBtn.textContent = isFav ? "⭐ 已收藏" : "☆ 收藏";
        }
      }
      await Promise.all([this.loadStatus(), this.loadFavorites(), this.loadList()]);
    },

    async loadFavorites() {
      const r = await api("/api/plugin-mirror/favorites");
      if (!r || !r.ok) return;
      this.favorites = r.items || [];
      this.renderFavorites();
    },

    renderFavorites() {
      const box = $("pmFavList");
      if (!box) return;
      if (!this.favorites.length) {
        box.innerHTML = `<div class="empty-mini">还没有收藏任何插件。逛镜像列表时点卡片或详情页右上角的「☆ 收藏」，喜欢的插件就会收在这里。</div>`;
        return;
      }
      box.innerHTML = this.favorites
        .map((f) => {
          const isCoop = f.source === "coopanion";
          const linkUrl = safeHttpUrl(f.repo || f.npm || f.homepage || "");
          const initial = (f.displayName || f.name || "?").replace(/^@/, "").slice(0, 2).toUpperCase();
          const logoHtml = f.logoProxy
            ? `<img class="pm-card-logo" src="${esc(f.logoProxy)}" alt="" loading="lazy" />`
            : `<div class="pm-card-logo-fallback ${isCoop ? "coop" : "astr"}">${esc(initial)}</div>`;
          return `
            <article class="card v2 pm-handoff-card">
              <div class="pm-ho-head">
                <div class="pm-fav-card-top">
                  ${logoHtml}
                  <div>
                    <span class="pm-src-badge ${isCoop ? "coop" : "astr"}">${isCoop ? "🐾 Coopanion" : "✨ AstrBot"}</span>
                    <b>${esc(f.displayName || f.name)}</b>
                    <span class="muted small">${esc(f.name)} · v${esc(f.version || "--")} · ${esc(f.author || "--")}</span>
                  </div>
                </div>
                <div class="pm-ho-tools">
                  <button type="button" class="btn-v2 primary sm" data-pm-open="${esc(f.pluginId)}">📖 详情</button>
                  <button type="button" class="btn-v2 ghost sm" data-fav-note="${esc(f.pluginId)}">✏️ 备注</button>
                  <button type="button" class="btn-v2 ghost sm" data-fav-handoff="${esc(f.pluginId)}">🤖 交给 AGY</button>
                  ${linkUrl !== "#" ? `<a class="btn-v2 ghost sm" href="${esc(linkUrl)}" target="_blank" rel="noopener noreferrer">🔗 原站</a>` : ""}
                  <button type="button" class="btn-v2 ghost sm pm-fav-btn active" data-fav-remove="${esc(f.pluginId)}">⭐ 取消收藏</button>
                </div>
              </div>
              <div class="muted small">${esc(f.desc || "（暂无简介）")}</div>
              ${f.note ? `<div class="pm-fav-note">📝 个人备注：${esc(f.note)}</div>` : ""}
              <div class="muted small">⭐ ${esc(fmtNum(f.stars || 0))} · ⬇️ ${esc(fmtNum(f.downloads || 0))} · 收藏于 ${esc(fmtDate(f.favoritedAt))}</div>
            </article>
          `;
        })
        .join("");
    },

    /* ---------------- 交给 AGY 看（待研清单 + 免费本地深度评估） ---------------- */
    async sendHandoff(pluginId, customNote) {
      const r = await api("/api/plugin-mirror/handoff", {
        pluginId,
        note: customNote || "",
        status: "pending",
        notifyAgyChat: true,
      });
      if (!r || !r.ok) {
        toast((r && r.error) || "提交失败");
        return;
      }
      if (r.promptText) await copyToClipboard(r.promptText);
      toast("已加入「交给 AGY 看」清单并同步到专线，交付指令已复制！");
      if (this.currentDetail && this.currentDetail.pluginId === pluginId) {
        this.currentDetail.handoff = r.handoff;
      }
      await Promise.all([this.loadStatus(), this.loadHandoffs(), this.loadList()]);
    },

    async triggerAgyReview() {
      if (!this.currentDetail) return;
      const pid = this.currentDetail.pluginId;
      const q = ($("pmHandoffNote") ? $("pmHandoffNote").value : "").trim();
      const btn = $("btnPmRunAgyReview");
      const ban = $("pmDetReviewBanner");
      if (btn) btn.disabled = true;
      if (ban) {
        ban.hidden = false;
        ban.textContent = "⏳ 正在喂给本地免费 AGY 模型深度拆解（含完整 README、工具清单与社区评论，约 15~25 秒）…";
      }
      const r = await api("/api/plugin-mirror/review", { pluginId: pid, question: q });
      if (!r || !r.ok || !r.job) {
        if (btn) btn.disabled = false;
        if (ban) ban.textContent = `❌ 启动评估失败：${(r && r.error) || "未知错误"}`;
        return;
      }
      const jid = r.job.id;
      if (this.reviewPollTimer) clearInterval(this.reviewPollTimer);
      let polls = 0;
      this.reviewPollTimer = setInterval(async () => {
        polls += 1;
        if (polls > 90) {
          clearInterval(this.reviewPollTimer);
          this.reviewPollTimer = null;
          if (btn) btn.disabled = false;
          if (ban) ban.textContent = "⚠️ 评估超时，请稍后重试";
          return;
        }
        const jr = await api("/api/plugin-mirror/jobs");
        if (!jr || !jr.ok) return;
        const job = (jr.jobs || []).find((x) => x.id === jid);
        if (!job) return;
        const sec = Math.max(1, Math.round(Date.now() / 1000 - Number(job.startedAt || 0)));
        if (job.status === "running") {
          if (ban) ban.textContent = `⏳ 本地 AGY 正在深度拆解源码文档与坑点…（已耗时 ${sec} 秒）`;
          return;
        }
        clearInterval(this.reviewPollTimer);
        this.reviewPollTimer = null;
        if (btn) btn.disabled = false;
        if (job.status === "done" && job.result && job.result.review) {
          if (this.currentDetail && this.currentDetail.pluginId === pid) {
            this.currentDetail.aiReview = job.result.review;
            this.renderDetailHeader(this.currentDetail);
            this.renderDetailTab("review");
          }
          if (ban) ban.textContent = `✅ 深度评估已完成（${job.result.review.elapsedSec || sec}s）并永久缓存在本地`;
          toast("AGY 深度评估已生成！");
          this.loadHandoffs();
        } else {
          if (ban) ban.textContent = `❌ 评估失败：${job.error || "未知异常"}`;
        }
      }, 1500);
    },

    async loadHandoffs() {
      const r = await api("/api/plugin-mirror/handoffs");
      if (!r || !r.ok) return;
      this.handoffs = r.items || [];
      this.renderHandoffs();
    },

    renderHandoffs() {
      const box = $("pmHandoffList");
      if (!box) return;
      if (!this.handoffs.length) {
        box.innerHTML = `<div class="empty-mini">还没有标记任何插件。浏览时点「🤖 交给 AGY」或详情页点「📌 加入待研清单」，就会统一收在这里，在聊天里直接叫我看即可。</div>`;
        return;
      }
      const stLabels = { pending: "待 AGY 看", reviewed: "已评估", adopted: "决定借鉴", archived: "已归档" };
      box.innerHTML = this.handoffs
        .map((h) => {
          const isCoop = h.source === "coopanion";
          const linkUrl = safeHttpUrl(h.repo || h.npm || h.homepage || "");
          return `
            <article class="card v2 pm-handoff-card">
              <div class="pm-ho-head">
                <div>
                  <span class="pm-src-badge ${isCoop ? "coop" : "astr"}">${isCoop ? "🐾 Coopanion" : "✨ AstrBot"}</span>
                  <b>${esc(h.displayName || h.name)}</b>
                  <span class="muted small">${esc(h.name)} · v${esc(h.version || "--")}</span>
                </div>
                <div class="pm-ho-tools">
                  <select class="pm-ho-status" data-ho-status="${esc(h.id)}">
                    ${Object.keys(stLabels)
                      .map((sk) => `<option value="${sk}" ${h.status === sk ? "selected" : ""}>${stLabels[sk]}</option>`)
                      .join("")}
                  </select>
                  <button type="button" class="btn-v2 primary sm" data-pm-open="${esc(h.pluginId)}">📖 详情</button>
                  <button type="button" class="btn-v2 ghost sm" data-ho-copy="${esc(h.id)}">📋 复制给我</button>
                  ${linkUrl !== "#" ? `<a class="btn-v2 ghost sm" href="${esc(linkUrl)}" target="_blank" rel="noopener noreferrer">🔗 原站</a>` : ""}
                  <button type="button" class="btn-v2 ghost sm" data-ho-del="${esc(h.id)}">🗑️</button>
                </div>
              </div>
              <div class="pm-ho-note"><b>备注：</b>${esc(h.note || "（无备注）")}</div>
              <div class="muted small">${esc(h.desc || "")} · 标记于 ${esc(fmtDate(h.createdAt))}</div>
              ${
                h.aiReview && h.aiReview.markdown
                  ? `<details class="pm-ho-review"><summary>🧠 查看已生成的 AGY 深度评估（${esc(h.aiReview.at || "")}）</summary><div class="pm-md-content">${renderSafeMarkdown(h.aiReview.markdown)}</div></details>`
                  : ""
              }
            </article>
          `;
        })
        .join("");
    },

    bindEvents() {
      if (!$("tab-plugins")) return;

      // 来源切换
      $("pmSourceSeg").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-src]");
        if (!b) return;
        this.state.source = b.dataset.src;
        this.state.category = "";
        this.state.tag = "";
        this.state.page = 1;
        qsa("button", $("pmSourceSeg")).forEach((x) => x.classList.toggle("active", x === b));
        this.populateCategoryFilter();
        this.loadList();
      });

      // 搜索防抖
      $("pmSearchInput").addEventListener("input", (e) => {
        this.state.q = (e.target.value || "").trim();
        this.state.page = 1;
        if (this.searchTimer) clearTimeout(this.searchTimer);
        this.searchTimer = setTimeout(() => this.loadList(), 220);
      });

      $("pmCategorySel").addEventListener("change", (e) => {
        this.state.category = e.target.value;
        this.state.page = 1;
        this.loadList();
      });

      $("pmSortSel").addEventListener("change", (e) => {
        this.state.sort = e.target.value;
        this.state.page = 1;
        this.loadList();
      });

      $("pmChkHasImg").addEventListener("change", (e) => {
        this.state.hasImage = e.target.checked;
        this.state.page = 1;
        this.loadList();
      });
      if ($("pmChkOnlyFav")) {
        $("pmChkOnlyFav").addEventListener("change", (e) => {
          this.state.onlyFavorite = e.target.checked;
          this.state.page = 1;
          this.loadList();
        });
      }
      $("pmChkOnlyNew").addEventListener("change", (e) => {
        this.state.onlyNew = e.target.checked;
        this.state.page = 1;
        this.loadList();
      });
      $("pmChkOnlyHandoff").addEventListener("change", (e) => {
        this.state.onlyHandoff = e.target.checked;
        this.state.page = 1;
        this.loadList();
      });

      $("pmHotTags").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-pm-tag]");
        if (!b) return;
        this.state.tag = b.dataset.pmTag === this.state.tag ? "" : b.dataset.pmTag;
        this.state.page = 1;
        this.loadList();
      });

      $("btnPmSyncNow").addEventListener("click", () => this.triggerSync(null));
      $("pmAutoSyncChk").addEventListener("change", async (e) => {
        const r = await api("/api/plugin-mirror/config", { autoSync: e.target.checked });
        if (r && r.ok) toast(e.target.checked ? "已开启每 30 分钟后台自动同步" : "已关闭自动同步");
      });

      // 卡片区点击（收藏 / 打开详情 / 一键交给 AGY）
      $("pmGrid").addEventListener("click", (e) => {
        const fv = e.target.closest("button[data-pm-fav]");
        if (fv) {
          this.toggleFavorite(fv.dataset.pmFav);
          return;
        }
        const ho = e.target.closest("button[data-pm-handoff]");
        if (ho) {
          const pid = ho.dataset.pmHandoff;
          const note = prompt("可选：给 AGY 留一句备注（直接确定使用默认研究提示）", "看看这个插件的设计和坑点，评估哪些能借鉴到小汐项目");
          if (note === null) return;
          this.sendHandoff(pid, note);
          return;
        }
        const op = e.target.closest("[data-pm-open]");
        if (op) {
          this.openDetail(op.dataset.pmOpen, false);
        }
      });

      // 分页
      $("pmPager").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-pm-page]");
        if (!b || b.disabled) return;
        this.state.page = Number(b.dataset.pmPage) || 1;
        this.loadList();
        const tab = $("tab-plugins");
        if (tab) tab.scrollIntoView({ behavior: "smooth", block: "start" });
      });

      // 详情弹窗交互
      $("btnPmCloseDetail").addEventListener("click", () => this.closeDetail());
      $("pmDetailModal").addEventListener("click", (e) => {
        if (e.target === $("pmDetailModal")) this.closeDetail();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && $("pmDetailModal") && !$("pmDetailModal").hidden) {
          this.closeDetail();
        }
      });
      if ($("btnPmDetFav")) {
        $("btnPmDetFav").addEventListener("click", () => {
          if (this.currentDetail) this.toggleFavorite(this.currentDetail.pluginId);
        });
      }
      $("btnPmRefreshDetail").addEventListener("click", () => {
        if (this.currentDetail) this.openDetail(this.currentDetail.pluginId, true);
      });
      $("btnPmDetHandoff").addEventListener("click", () => {
        if (!this.currentDetail) return;
        const note = ($("pmHandoffNote") ? $("pmHandoffNote").value : "").trim();
        this.sendHandoff(this.currentDetail.pluginId, note);
      });
      $("btnPmRunAgyReview").addEventListener("click", () => this.triggerAgyReview());
      $("pmDetTabBar").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-dtab]");
        if (b) this.renderDetailTab(b.dataset.dtab);
      });

      // 我的收藏交互
      if ($("pmFavList")) {
        $("pmFavList").addEventListener("click", async (e) => {
          const op = e.target.closest("button[data-pm-open]");
          if (op) {
            this.openDetail(op.dataset.pmOpen, false);
            return;
          }
          const rm = e.target.closest("button[data-fav-remove]");
          if (rm) {
            this.toggleFavorite(rm.dataset.favRemove);
            return;
          }
          const ho = e.target.closest("button[data-fav-handoff]");
          if (ho) {
            const pid = ho.dataset.favHandoff;
            const fav = this.favorites.find((x) => x.pluginId === pid);
            const note = prompt("给 AGY 留一句备注", (fav && fav.note) || "帮我分析这个收藏的插件，看看有哪些值得借鉴");
            if (note === null) return;
            this.sendHandoff(pid, note);
            return;
          }
          const nt = e.target.closest("button[data-fav-note]");
          if (nt) {
            const pid = nt.dataset.favNote;
            const fav = this.favorites.find((x) => x.pluginId === pid);
            const val = prompt("修改这条收藏的个人备注（留空可清除）", (fav && fav.note) || "");
            if (val === null) return;
            const r = await api("/api/plugin-mirror/favorite/note", { pluginId: pid, note: val });
            if (r && r.ok) {
              toast("已更新收藏备注");
              this.loadFavorites();
            }
          }
        });
      }

      // 待研清单交互
      $("pmHandoffList").addEventListener("click", async (e) => {
        const op = e.target.closest("button[data-pm-open]");
        if (op) {
          this.openDetail(op.dataset.pmOpen, false);
          return;
        }
        const cp = e.target.closest("button[data-ho-copy]");
        if (cp) {
          const item = this.handoffs.find((x) => x.id === cp.dataset.hoCopy);
          if (item) {
            const txt = `帮我研究一下我插件镜像清单里的 [${item.source}] 插件「${item.displayName}」（${item.name}），链接：${item.repo || item.npm || item.homepage || ""}，备注：${item.note || ""}`;
            await copyToClipboard(txt);
            toast("已复制交付指令，可直接粘贴给 AGY");
          }
          return;
        }
        const dl = e.target.closest("button[data-ho-del]");
        if (dl) {
          if (!confirm("确认从「交给 AGY 看」清单中移除？")) return;
          const r = await api("/api/plugin-mirror/handoff/delete", { id: dl.dataset.hoDel });
          if (r && r.ok) {
            toast("已移除");
            await Promise.all([this.loadStatus(), this.loadHandoffs(), this.loadList()]);
          }
        }
      });
      $("pmHandoffList").addEventListener("change", async (e) => {
        const sel = e.target.closest("select[data-ho-status]");
        if (!sel) return;
        const r = await api("/api/plugin-mirror/handoff/update", { id: sel.dataset.hoStatus, status: sel.value });
        if (r && r.ok) {
          toast("已更新状态");
          this.loadStatus();
        }
      });
    },
  };

  window.PluginMirror = PluginMirror;
  PluginMirror.bindEvents();
  PluginMirror.refreshBadge();
})();
