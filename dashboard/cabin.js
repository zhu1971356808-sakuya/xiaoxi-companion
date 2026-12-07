/**
 * 观察舱「桌宠与鱼鱼窝」页控制器：
 * - 按需加载「鱼鱼窝（Yuuyuko-uu/dsh-fish-home v0.1.5，端口 5178）」实时 3D 室内与大院子
 * - 零显存生命周期：默认展示轻量封面（0 显存），点进入才拉起 iframe；切走观察舱页签自动卸载归零显存
 * - 完整保留桌面桌宠遥控台（17895 三形态热切、互动动作、穿搭锁、体感状态）与深深 105 动作拓展库管理器
 */
const $ = (id) => document.getElementById(id);

let ssCatalog = null;
let ssSelected = new Set();
let ssCatFilter = 'all';
let dlPollTimer = null;
let fishFrameActive = false;
let fishAutoUnloadTimer = null;
let fishNightBright = true;
let mcFrameActive = false;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
}

function toast(msg) {
  if (typeof window._xiaoxiToast === 'function') {
    window._xiaoxiToast(msg);
    return;
  }
  const el = $('toastBox');
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.hidden = true; }, 3400);
}

async function apiGet(url) {
  const r = await fetch(url, { cache: 'no-store' });
  return r.json();
}

async function apiPost(url, body) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  return r.json();
}

function unloadFishFrame(silent = false) {
  const fr = $('fishHomeFrame');
  const cov = $('fishHomeCover');
  const unloadBtn = $('btnFishUnload');
  if (!fr || !cov) return;
  const wasActive = fishFrameActive || (fr.getAttribute('src') && fr.getAttribute('src') !== 'about:blank');
  fishFrameActive = false;
  fr.src = 'about:blank';
  fr.hidden = true;
  cov.hidden = false;
  if (unloadBtn) unloadBtn.hidden = true;
  if (wasActive && !silent) {
    toast('🛌 已休眠鱼鱼窝 3D 画面并释放全部显存');
  }
}

async function ensureFishRoomStarted() {
  const res = await apiPost('/api/fish_home/start', {});
  if (!res || !res.ok) {
    toast(res?.error || '启动鱼鱼窝失败，请检查 Node 与房间本体');
    return null;
  }
  return res;
}

async function enterFishHomeInline() {
  const btn = $('btnFishEnter');
  const brief = $('fishCoverBrief');
  if (btn) btn.disabled = true;
  if (brief) brief.textContent = '⏳ 正在拉起鱼鱼窝服务（5178）并连接小汐大脑……';
  try {
    const res = await ensureFishRoomStarted();
    if (!res) return;
    const fr = $('fishHomeFrame');
    const cov = $('fishHomeCover');
    const unloadBtn = $('btnFishUnload');
    if (fr && cov) {
      fr.src = res.url || 'http://127.0.0.1:5178/';
      fr.hidden = false;
      cov.hidden = true;
      fishFrameActive = true;
      if (unloadBtn) unloadBtn.hidden = false;
    }
    toast('🏡 鱼鱼窝已开启！切走页签会自动休眠释放显存');
    await refreshCabin();
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function openFishHomePopout() {
  const res = await ensureFishRoomStarted();
  if (!res) return;
  // 若页内正在渲染，优先卸载页内避免双份显存占用
  if (fishFrameActive) unloadFishFrame(true);
  window.open(res.url || 'http://127.0.0.1:5178/', 'xiaoxi_fish_home', 'width=1360,height=840,menubar=no,toolbar=no,location=no,status=no');
  toast('🪟 已在独立大窗打开鱼鱼窝（页内已自动休眠避免双倍显存）');
  await refreshCabin();
}

function watchTabVisibility() {
  const tab = $('tab-cabin');
  if (!tab) return;
  const check = () => {
    const visible = tab.classList.contains('active') && !tab.hidden;
    if (!visible && fishFrameActive) {
      clearTimeout(fishAutoUnloadTimer);
      fishAutoUnloadTimer = setTimeout(() => {
        const stillHidden = !tab.classList.contains('active') || tab.hidden;
        if (stillHidden && fishFrameActive) unloadFishFrame(true);
      }, 1500);
    } else if (visible) {
      clearTimeout(fishAutoUnloadTimer);
      refreshCabin();
    }
  };
  new MutationObserver(check).observe(tab, { attributes: true, attributeFilter: ['class', 'hidden', 'style'] });
}

function renderFishHomeStatus(fh) {
  const badge = $('fishHomeBadge');
  const stopBtn = $('btnFishStopSrv');
  const brief = $('fishCoverBrief');
  if (!fh) return;
  if (badge) {
    if (!fh.installed) {
      badge.textContent = '鱼鱼窝未安装';
      badge.className = 'badge offline';
    } else if (fh.running) {
      badge.textContent = fh.bridgeConnected ? '鱼鱼窝运行中 · 100% 同源在线' : '鱼鱼窝运行中 (5178)';
      badge.className = 'badge online';
    } else {
      badge.textContent = '鱼鱼窝已休眠 · 0显存';
      badge.className = 'badge phase';
    }
  }
  if (stopBtn) stopBtn.hidden = !fh.running;
  const nbBtn = $('btnFishNightBright');
  if (typeof fh.nightBright === 'boolean') fishNightBright = fh.nightBright;
  if (nbBtn) {
    nbBtn.textContent = fishNightBright ? '💡 夜间灯光：明亮' : '🌙 夜间灯光：原版';
    nbBtn.classList.toggle('active', fishNightBright);
  }

  // 同源实时遥测条（0 显存待机时也能一眼看清屋里动态、心情源、菜地池塘、今日菜谱、书桌壁纸）
  const pAct = $('fishPillAct');
  const pMood = $('fishPillMood');
  const pFarm = $('fishPillFarm');
  const pDish = $('fishPillDish');
  const pDesk = $('fishPillDesk');
  const pDays = $('fishPillDays');
  if (fh.running) {
    const la = fh.liveActivity || {};
    const actLbl = la.activity?.label || '悠闲待着';
    if (pAct) pAct.textContent = `🏡 ${actLbl}`;
    if (pMood) {
      const mVal = la.mood != null ? Math.round(la.mood) : '--';
      const mSrc = la.mood来源 === 'feiyu-mood' ? '大脑同源' : (la.mood来源 || '同步中');
      pMood.textContent = `💗 心情 ${mVal}/100 (${mSrc})`;
    }
    if (pFarm) {
      const fm = fh.farm || {};
      const pd = fh.pond || {};
      pFarm.textContent = `🌱 菜地 ${fm.planted ?? 0}格(熟${fm.ready ?? 0}) · 🐟 池塘 ${pd.count ?? 0}/${pd.capacity ?? 8} · 💰 ${fm.coins ?? '--'}`;
    }
    if (pDish) pDish.textContent = `🍳 今日菜谱：${fh.todayDish?.name || '翻阅中'}`;
    if (pDesk) pDesk.textContent = fh.deskWallpaper?.url ? '💻 书桌 B站壁纸已同步' : '💻 书桌壁纸待同步';
    if (pDays && fh.days?.days) pDays.textContent = `📅 相伴第 ${fh.days.days} 天`;
  } else {
    if (pAct) pAct.textContent = fh.brief || '🏡 后台休眠中（0 显存）';
    if (pMood) pMood.textContent = '💗 真实心情镜像就绪';
    if (pFarm) pFarm.textContent = '🌱 菜地/池塘休眠保活（下次启动自动补算）';
    if (pDish) pDish.textContent = '🍳 373 道菜谱就绪';
    if (pDesk) pDesk.textContent = '💻 B站书桌报告已镜像';
    if (pDays) pDays.textContent = '📅 dsh-soul 回忆簿就绪';
  }

  if (brief && !fishFrameActive) {
    const parts = [];
    if (fh.running) {
      parts.push('后台运行中（未渲染 3D 画面，当前 0 显存）');
      if (fh.brief) parts.push(fh.brief);
      if (fh.todayDish?.name) parts.push(`今日菜谱「${fh.todayDish.name}」`);
    } else {
      parts.push('当前彻底零显存待机 · 点击下方按钮按需启动 3D 室内与种菜养鱼大院子');
    }
    brief.textContent = parts.join(' · ');
  }
}

function renderPetRemote(pet) {
  const badge = $('petOnlineBadge');
  if (!badge) return;
  if (!pet || pet.offline || !pet.ok) {
    badge.textContent = '桌宠离线';
    badge.className = 'badge offline';
    return;
  }
  badge.textContent = pet.connected ? '桌宠在线 · 桌面显示中' : '服务在线 · 等待窗口';
  badge.className = `badge ${pet.connected ? 'online' : 'phase'}`;

  const curFig = pet.skin?.figure || 'wardrobe-whale';
  document.querySelectorAll('.pet-fig-card').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.figure === curFig);
  });

  const swLock = $('chkPetDressLock');
  if (swLock) swLock.checked = Boolean(pet.dressLocked);
  const swMind = $('chkPetMindBubble');
  if (swMind) swMind.checked = Boolean(pet.mindBubbleEnabled);
  const swSis = $('chkPetSister');
  if (swSis) swSis.checked = Boolean(pet.sisterAwarenessEnabled);
  const selRoam = $('selPetRoam');
  if (selRoam && document.activeElement !== selRoam) selRoam.value = pet.roam || 'calm';

  const senseEl = $('petSenseLiveLine');
  if (senseEl && pet.sense) {
    const s = pet.sense;
    const evts = s.recentEvents || [];
    const lastE = evts.length ? ` · 最近：${evts[evts.length - 1].time} ${evts[evts.length - 1].text}` : '';
    senseEl.textContent = `🤚 实时体感：穿「${s.outfitSummary || '默认'}」${s.dressLocked ? ' 🔒' : ''} · ${s.posture || ''}${lastE}`;
  }

  const ssSummary = $('shenshenLibSummary');
  if (ssSummary && pet.shenshen) {
    const dl = pet.shenshen.download || {};
    const dlTxt = dl.running ? ` · 正在下载 ${dl.doneParts}/${dl.totalParts} (${dl.currentPart})` : (dl.error ? ` · 下载报错：${dl.error}` : '');
    ssSummary.textContent = `本地已就绪 ${pet.shenshen.inLibraryCount} / ${pet.shenshen.total} 段 · 已勾选启用 ${pet.shenshen.enabledCount} 段${dlTxt}`;
  }
}

async function loadShenshenCatalog() {
  const grid = $('shenshenGrid');
  if (!grid) return;
  const res = await apiGet('/api/pet/proxy/api/shenshen/catalog?thumbs=1');
  if (!res || !res.ok) {
    grid.innerHTML = `<div class="inspector-empty">桌宠服务未启动，启动后可勾选 105 段深深高清动作。</div>`;
    return;
  }
  ssCatalog = res;
  ssSelected = new Set(res.enabledIds || []);

  const pills = $('shenshenCatPills');
  if (pills) {
    const cats = [{ id: 'all', zh: `全部 ${res.total}` }, ...(res.categories || []).map((c) => ({ id: c.id, zh: `${c.zh} ${c.count}` }))];
    pills.innerHTML = cats
      .map((c) => `<button class="filter-pill ${ssCatFilter === c.id ? 'active' : ''}" data-sscat="${esc(c.id)}">${esc(c.zh)}</button>`)
      .join('');
    pills.querySelectorAll('.filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        ssCatFilter = b.dataset.sscat;
        pills.querySelectorAll('.filter-pill').forEach((x) => x.classList.remove('active'));
        b.classList.add('active');
        renderShenshenGrid();
      });
    });
  }
  renderShenshenGrid();
}

function renderShenshenGrid() {
  const grid = $('shenshenGrid');
  if (!grid || !ssCatalog) return;
  const q = ($('shenshenSearch')?.value || '').trim().toLowerCase();
  const list = (ssCatalog.actions || []).filter((a) => {
    if (ssCatFilter !== 'all' && a.category !== ssCatFilter) return false;
    if (q && !`${a.zh} ${a.id} ${a.catZh}`.toLowerCase().includes(q)) return false;
    return true;
  });
  list.sort((a, b) => Number(b.inLibrary) - Number(a.inLibrary) || Number(b.enabled) - Number(a.enabled));
  grid.innerHTML = list.map((a) => {
    const checked = ssSelected.has(a.id);
    return `
      <div class="ss-card ${a.inLibrary ? 'ready' : 'missing'} ${checked ? 'selected' : ''}" data-aid="${esc(a.id)}">
        <div class="ss-thumb-wrap">
          ${a.thumb ? `<img src="${esc(a.thumb)}" alt="${esc(a.zh)}" loading="lazy" />` : `<div class="ss-no-thumb">🎬</div>`}
          <span class="ss-cat-tag">${esc(a.catZh)}</span>
        </div>
        <div class="ss-info">
          <div class="ss-name" title="${esc(a.id)}">${esc(a.zh)}</div>
          <div class="ss-meta">${a.inLibrary ? `${a.seconds}s · 就绪` : '未下载'}</div>
        </div>
        <div class="ss-ops">
          ${a.inLibrary ? `<input type="checkbox" class="ss-chk" data-aid="${esc(a.id)}" ${checked ? 'checked' : ''} />` : ''}
          ${a.inLibrary && checked ? `<button class="btn-chip tiny ss-play" data-aid="${esc(a.id)}" title="立刻试播">▶</button>` : ''}
        </div>
      </div>
    `;
  }).join('');

  grid.querySelectorAll('.ss-chk').forEach((chk) => {
    chk.addEventListener('change', () => {
      if (chk.checked) ssSelected.add(chk.dataset.aid);
      else ssSelected.delete(chk.dataset.aid);
      chk.closest('.ss-card')?.classList.toggle('selected', chk.checked);
    });
  });
  grid.querySelectorAll('.ss-play').forEach((btn) => {
    btn.addEventListener('click', async () => {
      await apiPost('/api/pet/proxy/api/pet/act', { actions: [btn.dataset.aid] });
      toast(`已让桌宠试播动作：${btn.dataset.aid}`);
    });
  });
}

let numenStreamActive = false;
let numenStreamUrl = 'http://127.0.0.1:8889/xiaoxi-mc/';
let numenCfgPopulated = false;

async function refreshNumenMc() {
  try {
    const ov = await apiGet('/api/numen_mc/status');
    if (!ov || !ov.ok) return;
    const cfg = ov.config || {};
    const usage = ov.usage || {};
    const live = ov.live || {};
    if (cfg.stream_webrtc_url) numenStreamUrl = cfg.stream_webrtc_url;

    const badge = $('numenStatusBadge');
    const ageSec = live.updated_at ? Math.max(0, Math.round(Date.now() / 1000 - live.updated_at)) : 999999;
    const isFresh = ageSec < 900;
    if (badge) {
      if (ov.budgetExceeded) {
        badge.textContent = '今日预算已触发熔断';
        badge.className = 'badge offline';
      } else if (isFresh) {
        badge.textContent = `Numen 活跃 (${Math.floor(ageSec / 60)}m前)`;
        badge.className = 'badge online';
      } else if (cfg.provider_api_key_set) {
        badge.textContent = '网关就绪 · 等待 MC 连接';
        badge.className = 'badge phase';
      } else {
        badge.textContent = '请先填 DeepSeek API Key';
        badge.className = 'badge offline';
      }
    }

    const pLive = $('numenPillLive');
    const pCoords = $('numenPillCoords');
    const pCache = $('numenPillCache');
    const pCost = $('numenPillCost');
    const pPeriod = $('numenPillPeriod');
    if (pLive) pLive.textContent = live.last_xiaoxi_reply ? `🧱 ${live.last_xiaoxi_reply.slice(0, 26)}` : '🧱 等待 M4 Numen 上线';
    if (pCoords) pCoords.textContent = `📍 坐标：${live.last_coords || '--'}`;
    if (pCache) pCache.textContent = `⚡ 缓存命中：${usage.cache_hit_rate ?? 0}% (${usage.calls ?? 0}轮)`;
    if (pCost) pCost.textContent = `💰 今日花费：¥${Number(usage.cost_rmb || 0).toFixed(3)} / ¥${Number(cfg.daily_budget_rmb || 5).toFixed(2)}`;
    if (pPeriod) pPeriod.textContent = ov.isPeakHour ? '🕒 高峰时段 (原价)' : '🌙 空闲时段 (5折)';

    if (!numenCfgPopulated) {
      numenCfgPopulated = true;
      const gwOrigin = `${window.location.origin}/v1`;
      if ($('cfgNumenGwUrl')) $('cfgNumenGwUrl').value = gwOrigin;
      if ($('cfgNumenToken')) $('cfgNumenToken').value = cfg.bridge_token || '';
      if ($('cfgNumenModel')) $('cfgNumenModel').value = cfg.default_model || 'deepseek-flash';
      if ($('cfgNumenBudget')) $('cfgNumenBudget').value = cfg.daily_budget_rmb ?? 5.0;
      if ($('cfgNumenWebrtc')) $('cfgNumenWebrtc').value = cfg.stream_webrtc_url || '';
      if ($('cfgNumenRtsp')) $('cfgNumenRtsp').value = cfg.stream_rtsp_url || '';
      if ($('cfgNumenHint')) {
        $('cfgNumenHint').textContent = cfg.provider_api_key_set
          ? '✅ 上游 API Key 已配置 · ' + (ov.rconConfigured ? '✅ RCON 远程唤醒已就绪' : '⏳ RCON 密码待填写')
          : '⚠️ 尚未填写上游 DeepSeek API Key';
      }
    }
  } catch {
    /* ignore */
  }
}

function unloadNumenStream(silent = false) {
  const fr = $('numenStreamFrame');
  const cov = $('numenStreamCover');
  const btn = $('btnNumenUnload');
  if (!fr || !cov) return;
  numenStreamActive = false;
  fr.src = 'about:blank';
  fr.hidden = true;
  cov.hidden = false;
  if (btn) btn.hidden = true;
  if (!silent) toast('🛌 已暂停 MC 实景直播画面');
}

function watchNumenStreamInline() {
  const fr = $('numenStreamFrame');
  const cov = $('numenStreamCover');
  const btn = $('btnNumenUnload');
  const url = ($('cfgNumenWebrtc')?.value || numenStreamUrl || '').trim();
  if (!url) {
    toast('请先在下方配置 M4 MediaMTX WebRTC 推流地址');
    return;
  }
  if (fr && cov) {
    fr.src = url;
    fr.hidden = false;
    cov.hidden = true;
    numenStreamActive = true;
    if (btn) btn.hidden = false;
    toast('▶️ 正在连接 M4 MC 实景 WebRTC 直播流…');
  }
}

async function refreshCabin() {
  refreshNumenMc();
  try {
    const data = await apiGet('/api/cabin/state');
    if (!data || !data.ok) return;
    renderPetRemote(data.pet);
    if (data.pet?.shenshen?.download?.running && !dlPollTimer) {
      dlPollTimer = setInterval(async () => {
        let st = null;
        try {
          st = await apiGet('/api/pet/proxy/api/shenshen/status');
        } catch {
          st = null;
        }
        if (!st || st.offline || !st.download) {
          clearInterval(dlPollTimer);
          dlPollTimer = null;
          return;
        }
        const el = $('shenshenLibSummary');
        if (el) el.textContent = st.download.running
          ? `⬇️ 正在从 Gitee 拉取动作库分片：${st.download.doneParts}/${st.download.totalParts} (${st.download.currentPart})`
          : (st.download.error ? `❌ 下载失败：${st.download.error}` : '✅ 105 段动作库已全部下载完成！');
        if (!st.download.running) {
          clearInterval(dlPollTimer);
          dlPollTimer = null;
          await loadShenshenCatalog();
          await refreshCabin();
        }
      }, 2000);
    } else if (!data.pet?.shenshen?.download?.running && dlPollTimer) {
      clearInterval(dlPollTimer);
      dlPollTimer = null;
    }
  } catch {
    /* ignore */
  }
}

function bindControls() {
  $('btnNumenWatch')?.addEventListener('click', watchNumenStreamInline);
  $('btnNumenUnload')?.addEventListener('click', () => unloadNumenStream(false));
  const openStreamPop = () => {
    const url = ($('cfgNumenWebrtc')?.value || numenStreamUrl || '').trim();
    if (!url) { toast('请先配置 WebRTC 推流地址'); return; }
    window.open(url, '_blank', 'noopener');
  };
  $('btnNumenPopout')?.addEventListener('click', openStreamPop);
  $('btnNumenPopoutCover')?.addEventListener('click', openStreamPop);
  $('btnNumenSnap')?.addEventListener('click', async () => {
    toast('📸 正在从 M4 实景直播流抽帧…');
    const r = await apiPost('/api/numen_mc/snap', { rtsp: $('cfgNumenRtsp')?.value || '' });
    toast(r?.ok ? `✅ 实景图已保存：${r.path}` : (r?.error || '抽帧失败（请确认 M4 直播流已开）'));
    await refreshNumenMc();
  });
  $('btnNumenTell')?.addEventListener('click', async () => {
    const inp = $('numenTellInput');
    const text = (inp?.value || '').trim();
    if (!text) return;
    const r = await apiPost('/api/numen_mc/tell', { instruction: text });
    if (r?.ok) {
      if (inp) inp.value = '';
      toast(`🗣️ 已唤醒 MC 里的小汐：${text.slice(0, 24)}`);
    } else {
      toast(r?.error || '唤醒失败（请检查 MC RCON 配置）');
    }
    await refreshNumenMc();
  });
  $('numenTellInput')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') $('btnNumenTell')?.click();
  });
  $('btnNumenSaveCfg')?.addEventListener('click', async () => {
    const body = {
      default_model: $('cfgNumenModel')?.value?.trim() || 'deepseek-flash',
      daily_budget_rmb: parseFloat($('cfgNumenBudget')?.value || '5'),
      stream_webrtc_url: $('cfgNumenWebrtc')?.value?.trim() || '',
      stream_rtsp_url: $('cfgNumenRtsp')?.value?.trim() || '',
    };
    if ($('cfgNumenApiKey')?.value?.trim()) body.provider_api_key = $('cfgNumenApiKey').value.trim();
    if ($('cfgNumenRconPwd')?.value?.trim()) body.rcon_password = $('cfgNumenRconPwd').value.trim();
    const r = await apiPost('/api/numen_mc/config', body);
    if (r?.ok) {
      if ($('cfgNumenApiKey')) $('cfgNumenApiKey').value = '';
      if ($('cfgNumenRconPwd')) $('cfgNumenRconPwd').value = '';
      numenCfgPopulated = false;
      toast('✅ Numen 网关与预算配置已保存');
      await refreshNumenMc();
    } else {
      toast(r?.error || '保存失败');
    }
  });

  document.querySelectorAll('.pet-fig-card').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const fig = btn.dataset.figure;
      const r = await apiPost('/api/pet/proxy/api/pet/switch', { figure: fig });
      if (r?.ok) {
        toast(`已将桌面小汐切换为：${btn.dataset.label || fig}`);
        await refreshCabin();
      } else {
        toast(r?.error || '桌宠未在线');
      }
    });
  });

  document.querySelectorAll('[data-pet-act]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const act = btn.dataset.petAct;
      if (act === 'feed') {
        const r = await apiPost('/api/pet/interact', { kind: 'feed' });
        toast(r.message || '已投喂大盆白饭');
      } else if (act === 'windowtop') {
        await apiPost('/api/pet/proxy/api/pet/act', { move: 'windowtop' });
        toast('已让小汐跳到最前窗口顶沿蹲着啦（仅骨骼换装形态支持）');
      } else if (act === 'sleep') {
        await apiPost('/api/pet/interact', { kind: 'sleep_bed', hours: 2 });
        toast('小汐已进入真睡眠回血模式（已同步鱼鱼窝躺下睡觉）');
      } else if (act === 'wake') {
        await apiPost('/api/pet/interact', { kind: 'wake_bed' });
        toast('已叫醒小汐（已同步鱼鱼窝起床）');
      } else if (act === 'open_dress') {
        window.open('http://127.0.0.1:17895/dress', '_blank');
      } else {
        await apiPost('/api/pet/proxy/api/pet/act', { actions: [act] });
        toast(`已发送动作：${btn.textContent.trim()}`);
      }
      await refreshCabin();
    });
  });

  $('chkPetDressLock')?.addEventListener('change', async (e) => {
    await apiPost('/api/pet/proxy/api/prefs', { dressLocked: e.target.checked });
    toast(e.target.checked ? '🔒 已锁定当前穿搭，小汐不会自己换掉啦' : '🔓 已解除穿搭锁定，小汐可以按天气/心情自己挑衣服啦');
    await refreshCabin();
  });
  $('chkPetMindBubble')?.addEventListener('change', async (e) => {
    await apiPost('/api/pet/proxy/api/prefs', { mindBubbleEnabled: e.target.checked });
    toast(e.target.checked ? '已开启内心嘀咕桌面冒泡' : '已关闭内心嘀咕桌面冒泡');
  });
  $('chkPetSister')?.addEventListener('change', async (e) => {
    await apiPost('/api/pet/proxy/api/prefs', { sisterAwarenessEnabled: e.target.checked });
    toast(e.target.checked ? '已开启姐妹邻里感知' : '已关闭姐妹邻里感知');
  });
  $('selPetRoam')?.addEventListener('change', async (e) => {
    await apiPost('/api/pet/proxy/api/prefs', { roam: e.target.value });
    toast(`漫步模式已切为 ${e.target.value}`);
  });

  $('shenshenSearch')?.addEventListener('input', renderShenshenGrid);
  $('btnShenshenSave')?.addEventListener('click', async () => {
    const ids = [...ssSelected];
    const r = await apiPost('/api/pet/proxy/api/shenshen/save', { ids });
    if (r?.ok) {
      toast(`已保存 ${r.enabledCount} 段动作${r.reloaded ? '并已自动热重载桌宠！' : '（切到深深形态即可生效）'}`);
      await loadShenshenCatalog();
      await refreshCabin();
    } else {
      toast(r?.error || '保存失败');
    }
  });
  $('btnShenshenDownloadAll')?.addEventListener('click', async () => {
    if (!confirm('将从 Gitee 拉取完整的 105 段 640×360 深深动作库（共 8 个分片，约 370 MB），后台异步下载解压不卡页面。现在开始吗？')) return;
    const r = await apiPost('/api/pet/proxy/api/shenshen/download', {});
    if (r?.ok) {
      toast('已开始后台拉取 105 段高清动作库，进度会实时刷新！');
      await refreshCabin();
    } else {
      toast(r?.error || '启动下载失败');
    }
  });
  $('btnShenshenSelectReady')?.addEventListener('click', () => {
    if (!ssCatalog) return;
    for (const a of ssCatalog.actions || []) {
      if (a.inLibrary) ssSelected.add(a.id);
    }
    renderShenshenGrid();
    toast(`已勾选本地全部 ${ssSelected.size} 段就绪动作，点「保存并热重载」生效`);
  });
}

let inited = false;
window.XiaoXiCabin = {
  init() {
    if (inited) return;
    inited = true;
    bindControls();
    watchTabVisibility();
    refreshCabin();
    loadShenshenCatalog();
    setInterval(() => {
      if (document.hidden) return;
      const tab = $('tab-cabin');
      if (tab && (!tab.classList.contains('active') || tab.hidden)) return;
      refreshCabin();
    }, 6000);
  },
  refresh: refreshCabin,
  loadShenshenCatalog,
};

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => window.XiaoXiCabin.init());
} else {
  window.XiaoXiCabin.init();
}
