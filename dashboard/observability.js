/* 小汐观察站扩展面板：门控诊断时间线 + 只读主动诊断 + 轻酸抓包/小约定/次日计划 + 热梗审核 + 30天回收站 + 双宠同居 Hub + MC 背包网格 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function apiGet(url) {
    const r = await fetch(url, { credentials: "same-origin" });
    return await r.json();
  }

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body || {}),
    });
    return await r.json();
  }

  function toast(msg) {
    if (typeof window.showToast === "function") {
      window.showToast(msg);
    } else {
      console.log("[ObsUI]", msg);
    }
  }

  // =========================================================================
  // 1) 轻酸抓包 + 小约定 + 睡前次日计划 + 只读主动诊断
  // =========================================================================
  async function loadProactiveAndEmotion() {
    try {
      const data = await apiGet("/api/proactive/diagnose");
      if (!data || !data.ok) return;

      // Doubt badge
      const d = data.doubt || {};
      const doubtEl = $("obsDoubtBadge");
      if (doubtEl) {
        const sc = Number(d.score || 0).toFixed(1);
        doubtEl.innerHTML = d.active
          ? `🫧 <strong>轻酸/抓包激活</strong>（${esc(d.kind)} · 分值 ${sc}）：${esc(d.reason || "")}`
          : `✨ 当前情绪反差分值：${sc}（平静无抓包，对老大稳稳信赖中）`;
      }

      // Promises
      const pEl = $("obsPromisesList");
      if (pEl) {
        const proms = Array.isArray(data.promises) ? data.promises : [];
        pEl.innerHTML = proms.length
          ? proms
              .map(
                (p) =>
                  `<div class="item-row" style="padding:6px 8px;font-size:12px"><span>📌 ${esc(p.text)}</span><span style="opacity:.65">${esc(p.created_date || "")}</span></div>`
              )
              .join("")
          : `<div class="sub-hint" style="padding:6px">暂无挂起的小约定</div>`;
      }

      // Next-day Plans
      const plEl = $("obsPlansList");
      if (plEl) {
        const plans = Array.isArray(data.plans) ? data.plans : [];
        plEl.innerHTML = plans.length
          ? plans
              .map(
                (p) =>
                  `<div class="item-row" style="padding:6px 8px;font-size:12px;display:flex;justify-content:space-between;gap:8px;align-items:center">
                    <span><b>${esc(p.fire_at_hhmm || "--:--")}</b> · ${esc(p.title || "")} <small style="opacity:.65">[${esc(p.status || "pending")}]</small></span>
                    ${
                      p.status === "pending"
                        ? `<button class="btn-chip tiny" data-cancel-plan="${esc(p.id)}">取消</button>`
                        : ""
                    }
                  </div>`
              )
              .join("")
          : `<div class="sub-hint" style="padding:6px">暂无睡前规划的次日计划卡</div>`;
        plEl.querySelectorAll("[data-cancel-plan]").forEach((btn) => {
          btn.onclick = async () => {
            const pid = btn.getAttribute("data-cancel-plan");
            await apiPost("/api/plans/cancel", { plan_id: pid });
            toast("已取消计划卡");
            loadProactiveAndEmotion();
          };
        });
      }

      // Read-only Proactive Diagnosis
      const diagEl = $("obsProactiveDiag");
      if (diagEl) {
        const pr = data.proactive || {};
        const qh = pr.quiet_hours || {};
        const nw = pr.estimated_next_proactive_window || {};
        const sf = pr.sleep_and_focus || {};
        const qqs = sf.qq_online_status || {};
        const b412 = data.bili412 || {};
        const lines = [
          `北京时间：${pr.beijing_time || "-"} | 免打扰静默窗：${qh.active ? "是（积攒至早安合批）" : "否"}（${qh.start_hour ?? 0}:00–${qh.end_hour ?? 8}:00）`,
          `阻断原因：${(pr.blocking_reasons || []).length ? pr.blocking_reasons.join("、") : "无（允许主动）"}`,
          `预计下次机会：${nw.next_beijing_time || "-"}（${nw.reason || "随时可触发"}）`,
          `QQ 在线态映射：${qqs.label || "-"} · ${qqs.diy_text || "-"}`,
          `夜间静默积攒：${pr.quiet_digest_queue_count || 0} 条 | 待触发计划卡：${pr.pending_next_day_plans_count || 0} 张`,
          `B站 412 熔断：${b412.open ? "⚠️ 熔断冷却中（剩余 " + Math.round(b412.remainingSec || 0) + "s）" : "✅ 正常"}`,
        ];
        diagEl.textContent = lines.join("\n");
      }
    } catch (e) {
      console.debug("loadProactiveAndEmotion err:", e);
    }
  }

  // =========================================================================
  // 2) 门控诊断时间线 (gate_trace.db)
  // =========================================================================
  async function loadGateTrace() {
    try {
      const data = await apiGet("/api/gate/trace?limit=50");
      if (!data || !data.ok) return;
      const st = data.stats || {};
      const stEl = $("obsTraceStats");
      if (stEl) {
        const bd = st.by_decision || {};
        stEl.textContent = `近3天共 ${st.total || 0} 条 | act=${bd.act || 0} · wait=${bd.wait || 0} · silence=${bd.silence || 0} · strip_quote=${bd.strip_quote || 0} · drop=${bd.drop || 0}`;
      }
      const listEl = $("obsTraceList");
      if (listEl) {
        const rows = Array.isArray(data.traces) ? data.traces : [];
        listEl.innerHTML = rows.length
          ? rows
              .map((r) => {
                const dt = r.ts ? new Date(r.ts * 1000).toLocaleTimeString() : "-";
                return `<div class="item-row" style="padding:5px 8px;font-size:11px;display:flex;justify-content:space-between;gap:8px">
                  <span><code>${esc(dt)}</code> [${esc(r.stage)}] <b>${esc(r.decision)}</b> (score=${Number(r.score || 0).toFixed(2)}) · ${esc(r.reason || "-")}</span>
                  <span style="opacity:.6">群${esc(r.group_id)} · ${esc(r.content_len || 0)}字 · #${esc((r.content_hash || "").slice(0, 6))}</span>
                </div>`;
              })
              .join("")
          : `<div class="sub-hint" style="padding:8px">暂无门控追踪记录（群聊运行后自动脱敏落库）</div>`;
      }
    } catch (e) {
      console.debug("loadGateTrace err:", e);
    }
  }

  // =========================================================================
  // 3) 热梗词典 & 群黑话审核队列
  // =========================================================================
  async function loadSlang() {
    try {
      const data = await apiGet("/api/slang/overview");
      if (!data || !data.ok) return;
      const revWrap = $("obsSlangReviewWrap");
      const q = Array.isArray(data.reviewQueue) ? data.reviewQueue : [];
      if (revWrap) {
        revWrap.innerHTML = q.length
          ? `<div style="font-size:12px;margin-bottom:4px"><strong>⚠️ 冲突待审（${q.length}）</strong></div>` +
            q
              .map(
                (item) => `<div class="item-row" style="padding:6px 8px;font-size:11px;border-left:2px solid #f59e0b">
                  <div><b>${esc(item.term)}</b> [${esc(item.scope)}]</div>
                  <div style="opacity:.75">旧：${esc((item.existing_definition || "").slice(0, 60))}</div>
                  <div>新：${esc((item.proposed_definition || "").slice(0, 80))}</div>
                  <div style="margin-top:4px;display:flex;gap:6px">
                    <button class="btn-primary tiny" data-rev-act="approve" data-rev-id="${item.id}">采用新释义</button>
                    <button class="btn-chip tiny" data-rev-act="reject" data-rev-id="${item.id}">保留旧释义</button>
                  </div>
                </div>`
              )
              .join("")
          : "";
        revWrap.querySelectorAll("[data-rev-id]").forEach((btn) => {
          btn.onclick = async () => {
            await apiPost("/api/slang/review", {
              review_id: Number(btn.getAttribute("data-rev-id")),
              action: btn.getAttribute("data-rev-act"),
            });
            toast("审核已处理");
            loadSlang();
          };
        });
      }
      const listEl = $("obsSlangList");
      if (listEl) {
        const terms = Array.isArray(data.terms) ? data.terms : [];
        listEl.innerHTML = terms.length
          ? terms
              .slice(0, 30)
              .map(
                (t) => `<div class="item-row" style="padding:5px 8px;font-size:12px">
                  <b>${esc(t.term)}</b> <small style="opacity:.6">[${esc(t.scope)}]</small>：${esc((t.definition || "").slice(0, 90))}
                </div>`
              )
              .join("")
          : `<div class="sub-hint" style="padding:8px">词库为空，可手动录入群黑话或输入萌娘百科词条自动采录</div>`;
      }
    } catch (e) {
      console.debug("loadSlang err:", e);
    }
  }

  // =========================================================================
  // 4) 30 天软删除回收站
  // =========================================================================
  async function loadTrash() {
    try {
      const data = await apiGet("/api/trash/list");
      const el = $("obsTrashList");
      if (!el || !data || !data.ok) return;
      const items = Array.isArray(data.trash) ? data.trash : [];
      el.innerHTML = items.length
        ? items
            .map(
              (it) => `<div class="item-row" style="padding:5px 8px;font-size:12px;display:flex;justify-content:space-between;align-items:center;gap:8px">
                <span>[${esc(it.namespace)}] ${esc(it.title || it.item_id)} <small style="opacity:.6">${esc(it.deleted_at || "")}</small></span>
                <button class="btn-chip tiny" data-restore-trash="${esc(it.trash_id)}">恢复</button>
              </div>`
            )
            .join("")
        : `<div class="sub-hint" style="padding:6px">回收站为空</div>`;
      el.querySelectorAll("[data-restore-trash]").forEach((btn) => {
        btn.onclick = async () => {
          const r = await apiPost("/api/trash/restore", { trash_id: btn.getAttribute("data-restore-trash") });
          toast(r.ok ? "已从回收站恢复" : "恢复失败");
          loadTrash();
        };
      });
    } catch (e) {
      console.debug("loadTrash err:", e);
    }
  }

  // =========================================================================
  // 5) 小汐 × 提亚双宠同居控制板
  // =========================================================================
  async function loadDuoHub(pollPets) {
    try {
      const data = await apiGet("/api/duo/overview" + (pollPets ? "?poll=1" : ""));
      if (!data || !data.ok) return;
      const wm = data.wake_mode && typeof data.wake_mode === "object" ? data.wake_mode : { configured: data.wake_mode || "digest", effective: data.wake_mode || "digest" };
      const sel = $("duoWakeModeSelect");
      if (sel && wm.configured) sel.value = wm.configured;

      const badge = $("duoStatusBadge");
      if (badge) {
        const fuse = data.fuse_status || data.fuse || {};
        const lease = data.lease_status || data.lease || {};
        badge.textContent = `生效档位：${wm.effective || wm.configured}（${wm.delivery_mode || "piggyback"}）| 熔断：${
          fuse.any_tripped ? "⚠️冷却中" : "正常"
        } | 发言租约：${lease.active ? (lease.holder_pet_id || "占用中") : "空闲"}`;
      }

      const projEl = $("duoProjectionsBox");
      if (projEl) {
        const projs = data.projections || {};
        const keys = Object.keys(projs);
        projEl.innerHTML = keys.length
          ? keys
              .map((k) => {
                const p = projs[k] || {};
                return `<div class="item-row" style="padding:6px 8px;font-size:12px">
                  <b>${esc(p.name || k)}</b> · 心情:${esc(p.mood || "-")} · 状态:${esc(p.activity || "-")} ${
                  p.is_sleeping ? "💤" : ""
                } ${p.is_gaming ? "🎮" : ""}
                </div>`;
              })
              .join("")
          : `<div class="sub-hint" style="padding:6px">尚无室友投影上报（点击「同步投影」读取本机 17895/17894 桌宠状态）</div>`;
      }

      const frEl = $("duoFridgeList");
      if (frEl) {
        const notes = Array.isArray(data.fridge_notes) ? data.fridge_notes : [];
        frEl.innerHTML = notes.length
          ? notes
              .map(
                (n) => `<div class="item-row" style="padding:4px 8px;font-size:12px">🧲 <b>${esc(n.author_pet)}</b>：${esc(n.text)}</div>`
              )
              .join("")
          : `<div class="sub-hint" style="padding:4px">冰箱上空空的，贴张小纸条吧~</div>`;
      }

      const tripEl = $("duoTripBox");
      if (tripEl) {
        const tr = data.active_trip;
        if (tr) {
          const awaiting = tr.state === "DRAFTING" && tr.awaiting_master_approval;
          tripEl.innerHTML = `<div>🧳 <b>周末出行</b>：${esc(tr.destination)}（状态：<code>${esc(tr.state)}</code>）· ${esc(tr.plan || "")}</div>` +
            (awaiting
              ? `<div style="margin-top:6px;display:flex;gap:8px">
                  <button class="btn-primary tiny" id="btnDuoApproveTrip">✅ 点头准许出发</button>
                  <button class="btn-chip tiny" id="btnDuoRejectTrip">❌ 下次再去</button>
                </div>`
              : "");
          const okBtn = $("btnDuoApproveTrip");
          if (okBtn) okBtn.onclick = async () => { await apiPost("/api/duo/trip/approve", { trip_id: tr.trip_id, approved: true }); toast("已点头准许出发"); loadDuoHub(false); };
          const noBtn = $("btnDuoRejectTrip");
          if (noBtn) noBtn.onclick = async () => { await apiPost("/api/duo/trip/approve", { trip_id: tr.trip_id, approved: false }); toast("已取消本次出行"); loadDuoHub(false); };
        } else {
          tripEl.innerHTML = `<div style="display:flex;gap:6px;align-items:center">
            <span>🧳 周末短途出行：暂无计划</span>
            <input type="text" id="duoTripDest" placeholder="目的地（如：成都/杭州）" style="width:140px" />
            <button class="btn-chip tiny" id="btnDuoProposeTrip">发起提案</button>
          </div>`;
          const pBtn = $("btnDuoProposeTrip");
          if (pBtn) {
            pBtn.onclick = async () => {
              const dest = ($("duoTripDest") || {}).value || "";
              if (!dest.trim()) return;
              await apiPost("/api/duo/trip/propose", { destination: dest.trim() });
              toast("已发起周末出行提案");
              loadDuoHub(false);
            };
          }
        }
      }
    } catch (e) {
      console.debug("loadDuoHub err:", e);
    }
  }

  // =========================================================================
  // 6) MC 原生风格背包槽位网格 (盔甲4 + 副手1 + 主背包27 + 快捷栏9)
  // =========================================================================
  function renderMcSlot(slot, labelPrefix) {
    const has = slot && (slot.name || slot.id);
    const title = has ? `${slot.name || slot.id} x${slot.count || 1}` : `${labelPrefix} 空`;
    const shortTxt = has ? String(slot.name || slot.id).slice(0, 6) : "";
    const cnt = has && Number(slot.count || 1) > 1 ? `<span style="position:absolute;right:2px;bottom:1px;font-size:9px;color:#ffd166">${esc(slot.count)}</span>` : "";
    return `<div title="${esc(title)}" style="position:relative;height:36px;border:1px solid rgba(255,255,255,0.16);background:${
      has ? "rgba(99,179,237,0.14)" : "rgba(0,0,0,0.22)"
    };border-radius:4px;display:flex;align-items:center;justify-content:center;font-size:10px;padding:2px;overflow:hidden;text-align:center">${esc(shortTxt)}${cnt}</div>`;
  }

  async function loadMcInventory() {
    try {
      const data = await apiGet("/api/numen_mc/inventory");
      if (!data || !data.ok) return;
      const inv = data.inventory || {};
      const meta = $("mcInvMeta");
      if (meta) {
        const pos = inv.pos ? `(${inv.pos.x ?? "?"}, ${inv.pos.y ?? "?"}, ${inv.pos.z ?? "?"})` : "未知坐标";
        meta.textContent = `维度：${inv.dimension || "-"} | 群系：${inv.biome || "-"} | 坐标：${pos} | ❤️ ${inv.hp ?? "-"}/${inv.maxHp ?? 20} | 🍗 ${inv.food ?? "-"} | Lv.${inv.xpLevel ?? 0}`;
      }
      const grid = $("mcInvGrid");
      if (grid) {
        const armor = Array.isArray(inv.armor) ? inv.armor : [null, null, null, null];
        const main = Array.isArray(inv.main) ? inv.main : new Array(27).fill(null);
        const hotbar = Array.isArray(inv.hotbar) ? inv.hotbar : new Array(9).fill(null);
        grid.innerHTML = `
          <div style="margin-bottom:6px;font-size:11px;opacity:.75">护甲 &amp; 副手</div>
          <div style="display:grid;grid-template-columns:repeat(5,1fr);gap:4px;margin-bottom:8px;max-width:260px">
            ${armor.slice(0, 4).map((s, i) => renderMcSlot(s, "护甲" + (i + 1))).join("")}
            ${renderMcSlot(inv.offhand, "副手")}
          </div>
          <div style="margin-bottom:4px;font-size:11px;opacity:.75">主背包（27格）</div>
          <div style="display:grid;grid-template-columns:repeat(9,1fr);gap:4px;margin-bottom:8px">
            ${main.slice(0, 27).map((s, i) => renderMcSlot(s, "背包" + (i + 1))).join("")}
          </div>
          <div style="margin-bottom:4px;font-size:11px;opacity:.75">快捷栏（9格）</div>
          <div style="display:grid;grid-template-columns:repeat(9,1fr);gap:4px">
            ${hotbar.slice(0, 9).map((s, i) => renderMcSlot(s, "快捷" + (i + 1))).join("")}
          </div>
        `;
      }
    } catch (e) {
      console.debug("loadMcInventory err:", e);
    }
  }

  // =========================================================================
  // Bind events & tab auto-refresh
  // =========================================================================
  function bindEvents() {
    const bOv = $("btnObsRefreshOverview");
    if (bOv) bOv.onclick = loadProactiveAndEmotion;
    const bSl = $("btnObsRefreshSlang");
    if (bSl) bSl.onclick = loadSlang;
    const bAddSl = $("btnObsAddSlang");
    if (bAddSl) {
      bAddSl.onclick = async () => {
        const term = ($("obsSlangTerm") || {}).value || "";
        const defn = ($("obsSlangDef") || {}).value || "";
        if (!term.trim() || !defn.trim()) return toast("请填写词条与释义");
        const r = await apiPost("/api/slang/add", { term: term.trim(), definition: defn.trim() });
        if (r.ok) {
          $("obsSlangTerm").value = "";
          $("obsSlangDef").value = "";
          toast("词条已保存");
          loadSlang();
        }
      };
    }
    const bHarv = $("btnObsHarvestMoegirl");
    if (bHarv) {
      bHarv.onclick = async () => {
        const title = ($("obsMoegirlTitle") || {}).value || "";
        if (!title.trim()) return;
        toast("正在从萌娘百科采录…");
        const r = await apiPost("/api/slang/harvest", { title: title.trim() });
        toast(r.ok ? `已采录：${r.term || title}` : `采录失败：${r.error || ""}`);
        loadSlang();
      };
    }
    const bTr = $("btnObsRefreshTrace");
    if (bTr) bTr.onclick = loadGateTrace;
    const bDg = $("btnObsRefreshDiag");
    if (bDg) bDg.onclick = () => { loadProactiveAndEmotion(); loadTrash(); };
    const bPg = $("btnObsPurgeTrash");
    if (bPg) bPg.onclick = async () => { const r = await apiPost("/api/trash/purge", { days: 30 }); toast(`已清理 ${r.purged || 0} 条过期回收项`); loadTrash(); };

    const bDuoR = $("btnDuoRefresh");
    if (bDuoR) bDuoR.onclick = () => loadDuoHub(true);
    const bDuoF = $("btnDuoResetFuse");
    if (bDuoF) bDuoF.onclick = async () => { await apiPost("/api/duo/reset_fuse", {}); toast("已重置双宠连麦熔断"); loadDuoHub(false); };
    const selWake = $("duoWakeModeSelect");
    if (selWake) selWake.onchange = async () => { await apiPost("/api/duo/wake_mode", { mode: selWake.value }); toast(`双宠唤醒档位已切为 ${selWake.value}`); loadDuoHub(false); };
    const bNote = $("btnDuoAddNote");
    if (bNote) {
      bNote.onclick = async () => {
        const inp = $("duoFridgeInput");
        if (!inp || !inp.value.trim()) return;
        await apiPost("/api/duo/fridge_note", { text: inp.value.trim(), author: "master" });
        inp.value = "";
        toast("冰箱贴已贴上");
        loadDuoHub(false);
      };
    }
    const bMcInv = $("btnMcInvRefresh");
    if (bMcInv) bMcInv.onclick = loadMcInventory;

    // Tab switch hooks
    document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.getAttribute("data-tab");
        if (tab === "overview") { loadProactiveAndEmotion(); loadSlang(); }
        else if (tab === "mind") { loadGateTrace(); loadProactiveAndEmotion(); loadTrash(); }
        else if (tab === "cabin") { loadDuoHub(false); loadMcInventory(); }
      });
    });

    // Initial passive load
    loadProactiveAndEmotion();
    loadSlang();
    loadGateTrace();
    loadTrash();
    loadDuoHub(false);
    loadMcInventory();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindEvents);
  } else {
    bindEvents();
  }
})();
