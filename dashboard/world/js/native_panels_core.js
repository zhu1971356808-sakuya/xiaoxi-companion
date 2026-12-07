/**
 * Native Dark-Gothic Starlight Observatory Panels — Part 1 (Core & Daily Life)
 * Replaces classic white-background iframe pages with 100% native diegetic components:
 *   - home (星象怀表总览)
 *   - overview (内心剧场 + 想法/待办/口味)
 *   - cabin (鱼鱼窝 · 桌宠直控)
 *   - sanctuary (羊皮纸 · 独处手账)
 *   - phone (霓虹电玩亭 · MuMu 12 实时游戏与操控)
 */

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export async function apiGet(url, timeoutMs = 12000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { signal: ctrl.signal });
    return await r.json();
  } catch (e) {
    return { ok: false, error: e.message || '请求超时' };
  } finally {
    clearTimeout(t);
  }
}

export async function apiPost(url, body = {}, timeoutMs = 20000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    return await r.json();
  } catch (e) {
    return { ok: false, error: e.message || '请求失败' };
  } finally {
    clearTimeout(t);
  }
}

export function showToast(msg, kind = 'info') {
  const stack = document.getElementById('worldToastStack');
  if (!stack) return;
  const el = document.createElement('div');
  el.className = `world-toast ${kind}`;
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 0.25s';
    setTimeout(() => el.remove(), 260);
  }, 3000);
}

export function openLightbox({ title = '', imgUrl = '', videoUrl = '', metaHtml = '', actions = [] }) {
  const lb = document.getElementById('worldLightbox');
  if (!lb) return;
  const mediaHtml = videoUrl
    ? `<video class="lightbox-img" src="${esc(videoUrl)}" controls autoplay loop playsinline></video>`
    : (imgUrl ? `<img class="lightbox-img" src="${esc(imgUrl)}" alt="${esc(title)}" />` : '');
  lb.innerHTML = `
    <div class="lightbox-card">
      <div class="np-between" style="margin-bottom:10px">
        <div class="np-h3" style="margin:0">✦ ${esc(title || '预览')}</div>
        <button class="icon-close" id="lbCloseBtn">✕</button>
      </div>
      ${mediaHtml}
      ${metaHtml ? `<div class="np-sub" style="margin-bottom:10px">${metaHtml}</div>` : ''}
      <div class="np-row" id="lbActions"></div>
    </div>
  `;
  const actBar = lb.querySelector('#lbActions');
  for (const a of actions) {
    const b = document.createElement('button');
    b.className = `np-btn ${a.cls || ''}`;
    b.textContent = a.label;
    b.addEventListener('click', () => a.onClick(b));
    actBar.appendChild(b);
  }
  lb.querySelector('#lbCloseBtn').addEventListener('click', () => lb.classList.add('hidden'));
  lb.onclick = (e) => { if (e.target === lb) lb.classList.add('hidden'); };
  lb.classList.remove('hidden');
}

// --------------------------------------------------------------------------- 1. HOME (星象怀表总览)
export async function renderHomePanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">✦ 正在校准星象怀表与小汐实时生命体征...</div>';
  const [ov, usage, media, st] = await Promise.all([
    apiGet('/api/overview', 6000),
    apiGet('/api/usage/stats', 6000),
    apiGet('/api/media/list?limit=6', 6000),
    apiGet('/api/studio/status', 10000),
  ]);
  const life = ov.lifeState || {};
  const qq = ov.qqStatus || {};
  const budget = ov.apiBudget || usage.apiBudget || {};
  const energy = Math.round(life.energy ?? 0);
  const social = Math.round(life.social_battery ?? 0);
  const valence = Math.round((life.valence ?? 0.5) * 100);
  const aff = Math.round(life.affection_to_master ?? 100);
  const asleep = life.sleep_state === 'sleeping';
  const cu = st.cu_balance != null ? `${Number(st.cu_balance).toFixed(1)} CU` : '--';
  const gpuOn = Boolean(st.image_ready || st.video_ready || st.tunnel_ok || (st.vm && st.vm.status === 'RUNNING'));

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-between">
          <div>
            <div class="np-h3">🌊 此刻的小汐 · ${asleep ? '💤 熟睡中' : (qq.online ? '🟢 在线活跃' : '✨ 独处漫游')}</div>
            <div class="np-sub">${esc(qq.preview || life.inner_monologue || '正在汐光长街散步听海风...')}</div>
          </div>
          <div class="np-row">
            <button class="np-btn primary sm" id="btnHomePet">🐟 摸头互动</button>
            <button class="np-btn gold sm" id="btnHomeSleep">${asleep ? '☀️ 轻轻叫醒' : '🌙 哄去睡觉'}</button>
            <button class="np-btn sm" id="btnHomeChat">💬 悬崖试聊</button>
          </div>
        </div>
        <div class="np-grid-4" style="margin-top:12px">
          <div class="np-list-item">
            <div class="np-stat-val">${energy}</div>
            <div class="np-stat-lbl">⚡ 精力值</div>
            <div class="np-bar-track"><div class="np-bar-fill green" style="width:${energy}%"></div></div>
          </div>
          <div class="np-list-item">
            <div class="np-stat-val">${social}</div>
            <div class="np-stat-lbl">🔋 社交电量</div>
            <div class="np-bar-track"><div class="np-bar-fill" style="width:${social}%"></div></div>
          </div>
          <div class="np-list-item">
            <div class="np-stat-val">${valence}%</div>
            <div class="np-stat-lbl">✨ 心情效价</div>
            <div class="np-bar-track"><div class="np-bar-fill gold" style="width:${valence}%"></div></div>
          </div>
          <div class="np-list-item">
            <div class="np-stat-val">${aff}</div>
            <div class="np-stat-lbl">💗 亲密度</div>
            <div class="np-bar-track"><div class="np-bar-fill pink" style="width:${Math.min(100, aff)}%"></div></div>
          </div>
        </div>
      </div>

      <div class="np-grid-3">
        <div class="np-card">
          <div class="np-h3">☁️ 云端画室算力</div>
          <div class="np-stat-val">${gpuOn ? '🟢 运行中' : '休眠中'}</div>
          <div class="np-sub">余额 ${esc(cu)} · ${esc(st.gpu || 'L4')}</div>
          <div class="np-row" style="margin-top:10px">
            <button class="np-btn ${gpuOn ? 'danger' : 'primary'} sm" id="btnHomeGpu">${gpuOn ? '休眠停费' : '一键开机'}</button>
            <button class="np-btn sm" id="btnHomeJumpStudio">水车控制台 →</button>
          </div>
        </div>
        <div class="np-card">
          <div class="np-h3">🎨 创作与知识档案</div>
          <div class="np-stat-val">${(media.counts && media.counts.image) || 0} 画 / ${(media.counts && media.counts.video) || 0} 影</div>
          <div class="np-sub">B站已看 ${ov.biliWatchedCount || 0} 部 · GitHub ${ov.githubCount || 0} 项</div>
          <div class="np-row" style="margin-top:10px">
            <button class="np-btn primary sm" id="btnHomeDraw">去画一张 →</button>
            <button class="np-btn sm" id="btnHomeBili">B站片单</button>
          </div>
        </div>
        <div class="np-card">
          <div class="np-h3">📊 今日 API 预算</div>
          <div class="np-stat-val">\$${Number(budget.todayUsd || 0).toFixed(3)}</div>
          <div class="np-sub">今日 ${budget.todayCalls || 0} 次调用 · 本月 \$${Number(budget.monthUsd || 0).toFixed(2)}</div>
          <div class="np-bar-track" style="margin-top:10px"><div class="np-bar-fill gold" style="width:${Math.min(100, budget.todayPct || 0)}%"></div></div>
        </div>
      </div>

      <div class="np-card">
        <div class="np-between" style="margin-bottom:10px">
          <div class="np-h3" style="margin:0">🖼️ 最近画作与影像（点击全屏赏析）</div>
          <button class="np-btn sm" id="btnHomeAllGallery">打开画廊 →</button>
        </div>
        <div class="np-media-grid">
          ${((media.items || []).slice(0, 6)).map((it) => `
            <div class="np-media-card" data-mid="${esc(it.id)}">
              <img class="np-media-thumb" src="${esc(it.thumb_url || `/api/media/thumb/${it.id}`)}" loading="lazy" />
              <div class="np-media-meta">
                <div class="np-media-title">${esc(it.title || it.id)}</div>
                <div class="np-media-sub">${esc(it.time || '')}</div>
              </div>
            </div>
          `).join('') || '<div class="np-sub">暂无作品</div>'}
        </div>
      </div>
    </div>
  `;

  container.querySelector('#btnHomePet')?.addEventListener('click', async () => {
    ctx.app.petXiaoXi();
  });
  container.querySelector('#btnHomeSleep')?.addEventListener('click', async () => {
    const r = await apiPost('/api/control/sleep_toggle', {});
    showToast(r.ok ? (r.asleep ? '🌙 小汐回小屋睡觉啦' : '☀️ 已轻轻叫醒小汐') : (r.error || '切换失败'));
    ctx.refresh();
  });
  container.querySelector('#btnHomeChat')?.addEventListener('click', () => {
    ctx.app.closeDrawer();
    ctx.app.openGalgameChat();
  });
  container.querySelector('#btnHomeGpu')?.addEventListener('click', async () => {
    const r = await apiPost(gpuOn ? '/api/studio/stop' : '/api/studio/start', {});
    showToast(r.ok ? (gpuOn ? '已发起云端休眠停费' : '🚀 正在唤醒云端画室 GPU...') : (r.error || '操作失败'));
    ctx.refresh();
  });
  container.querySelector('#btnHomeJumpStudio')?.addEventListener('click', () => ctx.openTab('studio'));
  container.querySelector('#btnHomeDraw')?.addEventListener('click', () => ctx.openTab('gallery'));
  container.querySelector('#btnHomeBili')?.addEventListener('click', () => ctx.openTab('bili'));
  container.querySelector('#btnHomeAllGallery')?.addEventListener('click', () => ctx.openTab('gallery'));
  container.querySelectorAll('.np-media-card').forEach((card) => {
    const item = (media.items || []).find((x) => x.id === card.dataset.mid);
    if (!item) return;
    card.addEventListener('click', () => openLightbox({
      title: item.title || item.id,
      imgUrl: item.kind === 'video' ? '' : (item.url || `/api/media/file/${item.id}`),
      videoUrl: item.kind === 'video' ? (item.url || `/api/media/file/${item.id}`) : '',
      metaHtml: esc(item.prompt || item.note || ''),
    }));
  });
}

// --------------------------------------------------------------------------- 2. OVERVIEW (内心剧场 · 念头/待办/微调)
export async function renderOverviewPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">✨ 正在读取小汐的内心剧场与灵感清单...</div>';
  const [ov, sanc, taste] = await Promise.all([
    apiGet('/api/overview', 6000),
    apiGet('/api/sanctuary', 6000),
    apiGet('/api/taste', 6000),
  ]);
  const st = ov.stateDb || {};
  const thoughts = st.thoughts || [];
  const todos = st.todos || [];
  const ponders = sanc.ponderQueue || [];
  const tasteText = typeof taste.taste === 'string' ? taste.taste : JSON.stringify(taste.taste || ov.masterTaste || {}, null, 2);

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-gold">
        <div class="np-h3">⚡ 生命体征微调 & 即时激励</div>
        <div class="np-row">
          <button class="np-btn primary sm" data-act="energy">⚡ 补满精力</button>
          <button class="np-btn gold sm" data-act="happy">💗 夸夸大肥鱼</button>
          <button class="np-btn sm" data-act="bili">📺 推她刷个 B 站</button>
          <button class="np-btn sm" data-act="draw">🎨 激发作画冲动</button>
          <button class="np-btn sm" data-act="gate">🔎 检测主动聊天门控</button>
        </div>
        <div id="ovGateMsg" class="np-sub" style="margin-top:8px"></div>
      </div>

      <div class="np-grid-2">
        <div class="np-card">
          <div class="np-h3">💭 脑海里的念头 (${thoughts.length})</div>
          <div class="np-row" style="margin-bottom:8px">
            <input id="inpThought" class="np-input" style="flex:1" placeholder="塞一个念头给小汐琢磨..." />
            <button class="np-btn primary sm" id="btnAddThought">塞入</button>
          </div>
          <div class="np-stack" style="max-height:240px;overflow-y:auto">
            ${thoughts.slice(0, 12).map((th) => `
              <div class="np-list-item np-between">
                <span class="np-sub" style="color:#eef6ff">${esc(th.text || th.content || th.topic || '')}</span>
                <button class="np-btn sm" data-done-thought="${esc(th.id)}">✓</button>
              </div>
            `).join('') || '<div class="np-sub">脑海里空空如也，正在发呆～</div>'}
          </div>
        </div>

        <div class="np-card">
          <div class="np-h3">📝 小汐的待办 (${todos.length})</div>
          <div class="np-row" style="margin-bottom:8px">
            <input id="inpTodo" class="np-input" style="flex:1" placeholder="记一条小汐待办..." />
            <button class="np-btn primary sm" id="btnAddTodo">添加</button>
          </div>
          <div class="np-stack" style="max-height:240px;overflow-y:auto">
            ${todos.slice(0, 12).map((td) => `
              <div class="np-list-item np-between">
                <span class="np-sub" style="color:#eef6ff">${esc(td.text || td.title || '')}</span>
                <button class="np-btn sm" data-done-todo="${esc(td.id)}">完成</button>
              </div>
            `).join('') || '<div class="np-sub">目前没有未完成待办</div>'}
          </div>
        </div>
      </div>

      <div class="np-card">
        <div class="np-h3">🌙 最近反复琢磨的事 (${ponders.length})</div>
        <div class="np-stack" style="max-height:200px;overflow-y:auto">
          ${ponders.slice(0, 8).map((p) => `
            <div class="np-list-item">
              <div style="font-size:12.5px;font-weight:600;color:#ffe6b2">${esc(p.topic || '')}</div>
              <div class="np-sub">${esc((p.context || '').slice(0, 150))}</div>
            </div>
          `).join('') || '<div class="np-sub">暂无琢磨队列</div>'}
        </div>
      </div>

      <div class="np-card">
        <div class="np-h3">💖 她对主人的印象与口味档案</div>
        <div class="np-log-box" style="max-height:170px">${esc(tasteText.slice(0, 1200))}</div>
      </div>
    </div>
  `;

  container.querySelectorAll('[data-act]').forEach((b) => {
    b.addEventListener('click', async () => {
      const a = b.dataset.act;
      if (a === 'energy') {
        await apiPost('/api/control/vitals_adjust', { energy: 100, social_battery: 100 });
        showToast('⚡ 已为小汐补满精力与社交电量！');
      } else if (a === 'happy') {
        await apiPost('/api/control/vitals_adjust', { valence: 0.96, boredom: 0.0 });
        ctx.app.petXiaoXi();
      } else if (a === 'bili') {
        const r = await apiPost('/api/control/trigger_activity', { activity: 'bili' });
        showToast(r.ok ? '📺 已触发小汐去刷 B 站！' : (r.error || '触发失败'));
      } else if (a === 'draw') {
        const r = await apiPost('/api/control/trigger_activity', { activity: 'draw' });
        showToast(r.ok ? '🎨 已触发小汐自主作画冲动！' : (r.error || '触发失败'));
      } else if (a === 'gate') {
        const r = await apiPost('/api/control/check_proactive_gate', {});
        const box = container.querySelector('#ovGateMsg');
        if (box) box.textContent = JSON.stringify(r, null, 0).slice(0, 260);
      }
    });
  });

  container.querySelector('#btnAddThought')?.addEventListener('click', async () => {
    const val = container.querySelector('#inpThought').value.trim();
    if (!val) return;
    await apiPost('/api/thoughts/add', { text: val });
    showToast('💭 已悄悄塞进小汐脑海里');
    ctx.refresh();
  });
  container.querySelector('#btnAddTodo')?.addEventListener('click', async () => {
    const val = container.querySelector('#inpTodo').value.trim();
    if (!val) return;
    await apiPost('/api/todos/add', { text: val });
    showToast('📝 待办已记下');
    ctx.refresh();
  });
  container.querySelectorAll('[data-done-thought]').forEach((b) => {
    b.addEventListener('click', async () => {
      await apiPost('/api/thoughts/mark', { id: b.dataset.doneThought, status: 'done' });
      ctx.refresh();
    });
  });
  container.querySelectorAll('[data-done-todo]').forEach((b) => {
    b.addEventListener('click', async () => {
      await apiPost('/api/todos/mark', { id: b.dataset.doneTodo, status: 'done' });
      ctx.refresh();
    });
  });
}

// --------------------------------------------------------------------------- 3. CABIN (鱼鱼窝 · 桌宠控制)
export async function renderCabinPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🏡 正在连接鱼鱼小屋与桌面宠物进程...</div>';
  const [cab, fh] = await Promise.all([
    apiGet('/api/cabin/state', 6000),
    apiGet('/api/fish_home/status', 6000),
  ]);

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-between">
          <div>
            <div class="np-h3">🏡 鱼鱼窝状态 · ${cab.asleep ? '💤 盖被子熟睡' : esc(cab.moodLabel || '悠闲')}</div>
            <div class="np-sub">当前位置：${esc(cab.spot || cab.autoSpot || '小屋')} · 活动：${esc(cab.activity || '发呆')} · 精力 ${Math.round(cab.energy || 0)}</div>
          </div>
          <span class="np-chip ${fh.running ? 'green' : 'gold'}">${fh.running ? '桌宠窝运行中' : '桌宠窝待机'}</span>
        </div>
        <div class="np-row" style="margin-top:12px">
          <button class="np-btn primary sm" id="btnCabPet">🐟 摸摸大肥鱼</button>
          <button class="np-btn gold sm" id="btnCabFeed">🍚 端上一大盆白饭</button>
          <button class="np-btn sm" id="btnCabPlay">✨ 一起玩耍</button>
          <button class="np-btn sm" id="btnCabStart">${fh.running ? '🔄 刷新鱼鱼窝' : '▶️ 启动鱼鱼窝'}</button>
          ${fh.running ? '<button class="np-btn danger sm" id="btnCabStop">停止鱼鱼窝</button>' : ''}
        </div>
      </div>

      <div class="np-card">
        <div class="np-h3">💬 直接和桌宠小汐说悄悄话</div>
        <div class="np-row">
          <input id="inpPetChat" class="np-input" style="flex:1" placeholder="对小屋里的大肥鱼说点什么..." />
          <button class="np-btn primary" id="btnSendPetChat">发送</button>
        </div>
        <div id="petChatReply" class="np-sub" style="margin-top:10px;color:#dff3ff"></div>
      </div>

      <div class="np-card">
        <div class="np-h3">🎭 动作指令台</div>
        <div class="np-row">
          ${['happy', 'wave', 'sleep', 'eat', 'study', 'dance'].map((act) => `<button class="np-btn sm" data-fh-act="${act}">${act}</button>`).join('')}
        </div>
      </div>
    </div>
  `;

  container.querySelector('#btnCabPet')?.addEventListener('click', async () => {
    ctx.app.petXiaoXi();
    await apiPost('/api/pet/interact', { action: 'pet' });
  });
  container.querySelector('#btnCabFeed')?.addEventListener('click', async () => {
    ctx.app.feedXiaoXiRice();
    await apiPost('/api/pet/interact', { action: 'feed', item: '大盆白饭' });
  });
  container.querySelector('#btnCabPlay')?.addEventListener('click', async () => {
    ctx.app.xiaoxi.triggerJump();
    await apiPost('/api/pet/interact', { action: 'play' });
    showToast('✨ 大肥鱼开心地原地转了一圈！');
  });
  container.querySelector('#btnCabStart')?.addEventListener('click', async () => {
    const r = await apiPost('/api/fish_home/start', {});
    showToast(r.ok ? '🏡 鱼鱼窝已就绪' : (r.error || '启动提示'));
    ctx.refresh();
  });
  container.querySelector('#btnCabStop')?.addEventListener('click', async () => {
    await apiPost('/api/fish_home/stop', {});
    showToast('已停止鱼鱼窝');
    ctx.refresh();
  });
  container.querySelector('#btnSendPetChat')?.addEventListener('click', async () => {
    const txt = container.querySelector('#inpPetChat').value.trim();
    if (!txt) return;
    const out = container.querySelector('#petChatReply');
    out.textContent = '小汐歪着脑袋想了一下...';
    const r = await apiPost('/api/pet/chat', { text: txt, message: txt });
    out.textContent = r.reply || r.text || r.message || (r.ok ? '（小汐开心地晃了晃鲸鱼尾巴）' : (r.error || '未收到回复'));
    ctx.app.showTransientBubble(out.textContent.slice(0, 36));
  });
  container.querySelectorAll('[data-fh-act]').forEach((b) => {
    b.addEventListener('click', async () => {
      await apiPost('/api/fish_home/action', { action: b.dataset.fhAct });
      showToast(`已发送动作：${b.dataset.fhAct}`);
    });
  });
}

// --------------------------------------------------------------------------- 4. SANCTUARY (羊皮纸 · 独处手账)
export async function renderSanctuaryPanel(container) {
  container.innerHTML = '<div class="np-sub">📔 正在翻开小汐书桌上的羊皮纸独处手账...</div>';
  const s = await apiGet('/api/sanctuary', 6000);
  const diaries = s.diaries || [];
  const refs = s.reflections || [];
  const w = s.latestWeather || {};

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card parchment">
        <div class="np-between">
          <div>
            <div class="np-h3" style="color:#ffe4a8">📜 小屋门牌</div>
            <div style="font-size:14px;font-weight:600;color:#fff4dc">${esc(s.cabinSign || '安全无害只爱大白饭的小肥鱼！')}</div>
          </div>
          <span class="np-chip gold">🌤️ ${esc(w.summary || '今日晴朗')}</span>
        </div>
      </div>

      <div class="np-h3">📖 手账日记 (${diaries.length} 篇)</div>
      ${diaries.map((d) => `
        <div class="np-card parchment">
          <div class="np-between" style="margin-bottom:6px">
            <strong style="color:#ffe6ad;font-size:14px">${esc(d.title || '无题手账')}</strong>
            <span class="np-chip gold">${esc(d.date || '')}</span>
          </div>
          <div style="font-size:13px;line-height:1.7;color:#f3e6cf;white-space:pre-wrap">${esc(d.content || '')}</div>
          ${d.photo ? `<img src="/api/diary_photo/${encodeURIComponent(d.photo)}" style="margin-top:10px;max-width:100%;border-radius:10px" />` : ''}
        </div>
      `).join('') || '<div class="np-sub">手账本还没写新日记哦</div>'}

      ${refs.length ? `
        <div class="np-h3">🌌 独处感悟 (${refs.length})</div>
        ${refs.slice(0, 6).map((r) => `
          <div class="np-card">
            <div class="np-sub" style="color:#e6f0ff;line-height:1.6">${esc(r.text || r.content || JSON.stringify(r))}</div>
          </div>
        `).join('')}
      ` : ''}
    </div>
  `;
}

// --------------------------------------------------------------------------- 5. PHONE (霓虹电玩亭 · 实况大屏与 MuMu 12 操控)
export async function renderPhonePanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🎮 正在连接 MuMu 12 实况屏与游戏灵魂引擎...</div>';
  const [ph, journal, souls] = await Promise.all([
    apiGet('/api/phone/status?probe=0', 8000),
    apiGet('/api/phone/journal', 6000),
    apiGet('/api/phone/game_souls', 6000),
  ]);
  const rt = ph.runtime || {};
  const live = ph.live || {};
  const snap = rt.last_screenshot_url ? `${rt.last_screenshot_url}?t=${Date.now()}` : '';
  const jRaw = journal.journal || {};
  const jList = Array.isArray(jRaw)
    ? jRaw
    : (Array.isArray(jRaw.entries) ? jRaw.entries : (Array.isArray(journal.entries) ? journal.entries : []));
  const gList = Array.isArray(souls.games) ? souls.games : (Array.isArray(souls.items) ? souls.items : []);

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-between" style="margin-bottom:10px">
          <div>
            <div class="np-h3" style="margin:0">🎮 霓虹电玩亭 · ${rt.running || live.running ? '🔴 实时游玩中' : '🟢 实况待机'}</div>
            <div class="np-sub">设备：${esc(rt.device_label || 'MuMu 12')} · 最近动作：${esc(live.last_action || '等待指令')}</div>
          </div>
          <div class="np-row">
            <button class="np-btn primary sm" id="btnPhSnap">📸 实时截屏</button>
            <button class="np-btn gold sm" id="btnPhLaunch">🚀 启动 MuMu</button>
            <button class="np-btn sm" id="btnPhPlayNow">✨ 自主玩一下</button>
            <button class="np-btn sm" id="btnPhPause">⏸ 暂停</button>
            <button class="np-btn danger sm" id="btnPhStop">⏹ 急停</button>
          </div>
        </div>
        ${snap ? `<img id="phLiveImg" src="${esc(snap)}" style="width:100%;max-height:360px;object-fit:contain;border-radius:12px;background:#040816;cursor:zoom-in" />` : '<div class="np-sub">暂无实时画面，点击上方「实时截屏」拉取当前手机屏</div>'}
      </div>

      <div class="np-card">
        <div class="np-h3">🕹️ 下发 AI 玩手机 / 游戏任务</div>
        <div class="np-row">
          <input id="inpPhTask" class="np-input" style="flex:1" placeholder="例如：打开学园偶像大师收一下日常礼物..." />
          <button class="np-btn primary" id="btnPhTask">派发任务</button>
        </div>
        <div class="np-row" style="margin-top:10px">
          <span class="np-sub">MaaGakumasu 托管：</span>
          <button class="np-btn gold sm" data-maa="daily_all">🌟 一键日常</button>
          <button class="np-btn sm" data-maa="produce">🎤 培育周目</button>
        </div>
      </div>

      <div class="np-grid-2">
        <div class="np-card">
          <div class="np-h3">📚 游戏攻略记忆 (${gList.length})</div>
          <div class="np-stack" style="max-height:190px;overflow-y:auto">
            ${gList.map((g) => `<div class="np-list-item"><div style="font-size:12.5px;font-weight:600">${esc(g.name || g.game_name || g.id)}</div><div class="np-sub">${esc(g.summary || '')}</div></div>`).join('') || '<div class="np-sub">暂无游戏档案</div>'}
          </div>
        </div>
        <div class="np-card">
          <div class="np-h3">🗒️ 游玩日志 (${jList.length})</div>
          <div class="np-stack" style="max-height:190px;overflow-y:auto">
            ${jList.slice(0, 10).map((j) => `<div class="np-list-item"><div style="font-size:12px;font-weight:600;color:#ffe6b2">${esc(j.app_name || j.kind || '游玩记录')} <span class="np-sub">${esc(j.time || '')}</span></div><div class="np-sub" style="color:#e6f2ff;margin-top:2px">${esc((j.summary || j.note || j.task || j.query || '').slice(0, 140))}</div></div>`).join('') || '<div class="np-sub">暂无游玩记录</div>'}
          </div>
        </div>
      </div>
    </div>
  `;

  container.querySelector('#phLiveImg')?.addEventListener('click', () => {
    openLightbox({ title: 'MuMu 12 实时画面', imgUrl: snap });
  });
  container.querySelector('#btnPhSnap')?.addEventListener('click', async () => {
    showToast('📸 正在截取手机画面...');
    const r = await apiPost('/api/phone/screenshot', {});
    showToast(r.ok ? '截图成功，电玩亭大屏已同步！' : (r.error || '截屏失败'), r.ok ? 'info' : 'warn');
    if (r.ok) { ctx.app._pollLiveObservatory(); ctx.refresh(); }
  });
  container.querySelector('#btnPhLaunch')?.addEventListener('click', async () => {
    const r = await apiPost('/api/phone/mumu/launch', {});
    showToast(r.ok ? '🚀 正在唤醒 MuMu 12...' : (r.error || '启动失败'));
  });
  container.querySelector('#btnPhPlayNow')?.addEventListener('click', async () => {
    const r = await apiPost('/api/phone/autonomous/play_now', {});
    showToast(r.ok ? '🎮 已唤醒小汐自主玩手机！' : (r.error || '触发失败'), r.ok ? 'info' : 'warn');
  });
  container.querySelector('#btnPhPause')?.addEventListener('click', async () => {
    await apiPost('/api/phone/pause', {});
    showToast('⏸ 已发送暂停信号');
  });
  container.querySelector('#btnPhStop')?.addEventListener('click', async () => {
    await apiPost('/api/phone/stop', {});
    showToast('⏹ 已紧急停止当前手机任务', 'warn');
  });
  container.querySelector('#btnPhTask')?.addEventListener('click', async () => {
    const task = container.querySelector('#inpPhTask').value.trim();
    if (!task) return;
    const r = await apiPost('/api/phone/task', { task });
    showToast(r.ok ? '🕹️ 任务已派发给小汐！' : (r.error || '派发失败'), r.ok ? 'info' : 'err');
  });
  container.querySelectorAll('[data-maa]').forEach((b) => {
    b.addEventListener('click', async () => {
      const r = await apiPost('/api/phone/maa/run', { task_kind: b.dataset.maa });
      showToast(r.ok ? `🌟 已启动 MaaGakumasu (${b.dataset.maa})` : (r.error || '启动失败'), r.ok ? 'info' : 'warn');
    });
  });
}
