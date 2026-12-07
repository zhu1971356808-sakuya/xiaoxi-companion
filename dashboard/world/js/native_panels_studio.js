import { esc, apiGet, apiPost, showToast, openLightbox } from './native_panels_core.js';

/**
 * Native Dark-Gothic Starlight Observatory Panels — Part 2 (Studio, Harbor, Mind, Memory, Prefs & Lab)
 * Completes ALL 16 real Observatory modules natively inside the 2.5D Gothic World (ZERO iframe!):
 *   - gallery (Krea 2 现场作画 + 画廊瀑布流 + 自动挂上 3D 画架)
 *   - video (MiniMax H3 生视频 + 影院)
 *   - comfy (ComfyUI 工作台 + LoRA 目录)
 *   - studio (以太水车 · 云端 GPU 开关与日志)
 *   - bili (B站 88 部观影档案 + 点播)
 *   - qzone (QQ 空间发动态/草稿/评论互动)
 *   - github (GitHub 77 仓库收集)
 *   - mind (思维流 & 系统日志)
 *   - memory (3D 记忆星海图谱入口 + L0 核心记忆 + 建议审批 + 夜间整理)
 *   - prefs (星盘节律调参)
 *   - lab (悬崖 Galgame 试聊入口 + 2363 张表情工坊)
 */

// --------------------------------------------------------------------------- 6. GALLERY (玻璃画室 · 现场作画 & 画廊)
export async function renderGalleryPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🎨 正在点亮玻璃画室作品库...</div>';
  const [med, jobs] = await Promise.all([
    apiGet('/api/media/list?kind=image&limit=48', 8000),
    apiGet('/api/studio/jobs?limit=6', 6000),
  ]);
  const items = med.items || [];
  const activeJobs = (jobs.jobs || []).filter((j) => j.status === 'running' || j.status === 'queued');

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-gold">
        <div class="np-h3">✨ 玻璃画室 · 现场 Krea 2 作画（画完自动挂上 3D 画架！）</div>
        <textarea id="inpDrawPrompt" class="np-textarea" placeholder="描述想让小汐画的画面，例如：月光下的哥特教堂花园，小汐提着蓝色星光灯笼微笑..."></textarea>
        <div class="np-row" style="margin-top:8px">
          <select id="selDrawMode" class="np-select" style="width:auto">
            <option value="self">大肥鱼出镜 (LoRA)</option>
            <option value="free">自由插画</option>
          </select>
          <select id="selDrawAspect" class="np-select" style="width:auto">
            <option value="16:9">16:9 宽屏</option>
            <option value="3:4">3:4 竖构图</option>
            <option value="1:1">1:1 方形</option>
            <option value="4:3">4:3 插画</option>
          </select>
          <select id="selDrawPreset" class="np-select" style="width:auto">
            <option value="editorial_sharp">✨ 白垩光精修</option>
            <option value="balanced">均衡极速</option>
          </select>
          <button class="np-btn primary" id="btnSubmitDraw">🎨 开始现场作画</button>
          <button class="np-btn sm" id="btnSyncComfy">同步云端作品</button>
        </div>
        ${activeJobs.length ? `<div class="np-chip cyan" style="margin-top:8px">⏳ 正在绘制中：${esc(activeJobs[0].label || activeJobs[0].status)}</div>` : ''}
      </div>

      <div class="np-between">
        <div class="np-h3" style="margin:0">🖼️ 全部画作 (${med.total || items.length})</div>
        <input id="inpGalSearch" class="np-input" style="width:210px" placeholder="搜索标题 / 提示词..." />
      </div>
      <div class="np-media-grid" id="galGrid"></div>
    </div>
  `;

  const renderGrid = (q = '') => {
    const grid = container.querySelector('#galGrid');
    const kw = q.trim().toLowerCase();
    const list = kw ? items.filter((x) => `${x.title || ''} ${x.prompt || ''}`.toLowerCase().includes(kw)) : items;
    grid.innerHTML = list.map((it) => `
      <div class="np-media-card" data-mid="${esc(it.id)}">
        <img class="np-media-thumb" src="${esc(it.thumb_url || `/api/media/thumb/${it.id}`)}" loading="lazy" />
        <div class="np-media-meta">
          <div class="np-media-title">${esc(it.title || it.id)}</div>
          <div class="np-media-sub">${esc(it.time || '')} · ${esc(it.source || '')}</div>
        </div>
      </div>
    `).join('') || '<div class="np-sub">没有找到匹配的画作</div>';

    grid.querySelectorAll('.np-media-card').forEach((card) => {
      const it = list.find((x) => x.id === card.dataset.mid);
      if (!it) return;
      card.addEventListener('click', () => {
        const loras = (it.loras || []).map((l) => `${l.name || l} (${l.strength ?? ''})`).join(', ');
        openLightbox({
          title: it.title || it.id,
          imgUrl: it.url || `/api/media/file/${it.id}`,
          metaHtml: `<div><b>提示词：</b>${esc(it.prompt || it.final_prompt || '无记录')}</div>${loras ? `<div style="margin-top:4px"><b>LoRA：</b>${esc(loras)}</div>` : ''}`,
          actions: [
            {
              label: '📂 在文件夹打开',
              onClick: async () => { await apiPost('/api/media/reveal', { id: it.id, kind: 'image' }); showToast('已在资源管理器定位'); },
            },
            {
              label: '🖼️ 挂上 3D 画架 #1',
              cls: 'primary',
              onClick: () => {
                ctx.app.town.updateLiveTexture('mat_easel_1', it.url || `/api/media/file/${it.id}`);
                showToast('✨ 已把这幅画挂到玻璃画室 1 号画架上！');
              },
            },
            {
              label: '🗑️ 删除作品',
              cls: 'danger',
              onClick: async () => {
                const r = await apiPost('/api/media/delete', { id: it.id });
                if (r.ok) {
                  document.getElementById('worldLightbox')?.classList.add('hidden');
                  showToast('已删除作品');
                  ctx.refresh();
                }
              },
            },
          ],
        });
      });
    });
  };
  renderGrid();

  container.querySelector('#inpGalSearch')?.addEventListener('input', (e) => renderGrid(e.target.value));
  container.querySelector('#btnSubmitDraw')?.addEventListener('click', async () => {
    const prompt = container.querySelector('#inpDrawPrompt').value.trim();
    if (!prompt) return showToast('请先写下想画的画面描述哦', 'warn');
    const r = await apiPost('/api/create/image', {
      prompt,
      mode: container.querySelector('#selDrawMode').value,
      aspect: container.querySelector('#selDrawAspect').value,
      preset: container.querySelector('#selDrawPreset').value,
    });
    showToast(r.ok ? '🎨 已提交 Krea 2 现场作画，完成后会自动挂上 3D 画架！' : (r.error || '提交失败'), r.ok ? 'info' : 'err');
    if (r.ok) setTimeout(() => ctx.app._pollLiveObservatory(), 5000);
  });
  container.querySelector('#btnSyncComfy')?.addEventListener('click', async () => {
    const r = await apiPost('/api/media/sync_comfy', { max: 40 });
    showToast(r.ok ? '✨ 同步完成！' : (r.error || '当前云端未开机'), r.ok ? 'info' : 'warn');
    if (r.ok) ctx.refresh();
  });
}

// --------------------------------------------------------------------------- 7. VIDEO (影像 · MiniMax H3 生视频)
export async function renderVideoPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🎞️ 正在加载影像档案...</div>';
  const med = await apiGet('/api/media/list?kind=video&limit=24', 8000);
  const items = med.items || [];

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-h3">🎞️ MiniMax H3 · 电影级生视频</div>
        <textarea id="inpVidPrompt" class="np-textarea" placeholder="描述镜头运动与动作，例如：海风轻轻吹起小汐的深蓝长发，背后悬崖灯塔的光束缓缓扫过星空海面..."></textarea>
        <div class="np-row" style="margin-top:8px">
          <button class="np-btn primary" id="btnSubmitVid">🎬 提交生视频任务</button>
          <button class="np-btn gold sm" id="btnLoadVidModel">☁️ 预加载视频模型 (G4/A100)</button>
        </div>
      </div>

      <div class="np-h3">📽️ 影像作品库 (${items.length})</div>
      <div class="np-media-grid">
        ${items.map((it) => `
          <div class="np-media-card" data-vid="${esc(it.id)}">
            <img class="np-media-thumb" src="${esc(it.thumb_url || `/api/media/thumb/${it.id}`)}" />
            <div class="np-media-meta">
              <div class="np-media-title">▶️ ${esc(it.title || it.id)}</div>
              <div class="np-media-sub">${esc(it.time || '')}</div>
            </div>
          </div>
        `).join('') || '<div class="np-sub">还没有视频作品，试着生成第一支吧！</div>'}
      </div>
    </div>
  `;

  container.querySelector('#btnSubmitVid')?.addEventListener('click', async () => {
    const prompt = container.querySelector('#inpVidPrompt').value.trim();
    if (!prompt) return showToast('请先写下视频动作与镜头描述', 'warn');
    const r = await apiPost('/api/create/video', { prompt });
    showToast(r.ok ? '🎬 视频任务已入队！' : (r.error || '提交失败'), r.ok ? 'info' : 'err');
  });
  container.querySelector('#btnLoadVidModel')?.addEventListener('click', async () => {
    const r = await apiPost('/api/studio/load_video', {});
    showToast(r.ok ? '☁️ 已开始在云端加载 MiniMax H3 视频模型...' : (r.error || '加载提示'), r.ok ? 'info' : 'warn');
  });
  container.querySelectorAll('[data-vid]').forEach((card) => {
    const it = items.find((x) => x.id === card.dataset.vid);
    if (!it) return;
    card.addEventListener('click', () => openLightbox({
      title: it.title || it.id,
      videoUrl: it.url || `/api/media/file/${it.id}`,
      metaHtml: esc(it.prompt || ''),
    }));
  });
}

// --------------------------------------------------------------------------- 8. COMFY (ComfyUI 工作台 & LoRA 图鉴)
export async function renderComfyPanel(container) {
  container.innerHTML = '<div class="np-sub">🎛️ 正在查询 ComfyUI 节点与 LoRA 资产...</div>';
  const [st, lr] = await Promise.all([
    apiGet('/api/studio/status', 10000),
    apiGet('/api/studio/loras', 6000),
  ]);
  const loras = lr.loras || [];
  const online = Boolean(st.tunnel_ok && st.comfy_url);

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-between">
          <div>
            <div class="np-h3">🎛️ ComfyUI 云端节点 · ${online ? '🟢 隧道已接通' : '⚪ 未启动'}</div>
            <div class="np-sub">${online ? `本地加密入口：${esc(st.comfy_url)}` : '请先在水车磨坊开启云端算力 GPU，隧道会自动接通 127.0.0.1:18188'}</div>
          </div>
          <div class="np-row">
            ${online ? `<a class="np-btn primary sm" href="${esc(st.comfy_url)}" target="_blank" rel="noopener">打开 ComfyUI ↗</a>` : ''}
            <button class="np-btn sm" id="btnSeedWf">刷新预置工作流</button>
            <button class="np-btn sm" id="btnSyncComfy2">同步手动出图</button>
          </div>
        </div>
      </div>

      <div class="np-card">
        <div class="np-h3">🧬 已收录画风与角色 LoRA 目录 (${loras.length})</div>
        <div class="np-stack" style="max-height:360px;overflow-y:auto">
          ${loras.map((l) => `
            <div class="np-list-item">
              <div class="np-between">
                <strong style="font-size:12.5px">${esc(l.name)}</strong>
                <span class="np-chip gold">${esc(l.category || 'lora')} · 推荐 ${esc(l.strength ?? '0.6')}</span>
              </div>
              <div class="np-sub">${esc(l.notes || l.file)}</div>
            </div>
          `).join('') || '<div class="np-sub">暂无 LoRA 记录</div>'}
        </div>
      </div>
    </div>
  `;

  container.querySelector('#btnSeedWf')?.addEventListener('click', async () => {
    const r = await apiPost('/api/studio/seed_workflows', {});
    showToast(r.ok ? '已刷新云端预置工作流' : (r.error || '需先开启云端算力'), r.ok ? 'info' : 'warn');
  });
  container.querySelector('#btnSyncComfy2')?.addEventListener('click', async () => {
    const r = await apiPost('/api/media/sync_comfy', { max: 60 });
    showToast(r.ok ? '同步成功！' : (r.error || '同步失败'), r.ok ? 'info' : 'warn');
  });
}

// --------------------------------------------------------------------------- 9. STUDIO (以太水车 · 云端 GPU L4/G4 算力控制台)
export async function renderStudioPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">⚙️ 正在读取以太晶石与云端算力池状态...</div>';
  const st = await apiGet('/api/studio/status', 10000);
  const running = Boolean(st.image_ready || st.video_ready || st.tunnel_ok || (st.vm && st.vm.status === 'RUNNING'));
  const logs = (st.log || []).slice(-35).join('\n');

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card ${running ? 'glow-cyan' : 'glow-gold'}">
        <div class="np-between">
          <div>
            <div class="np-h3">⚙️ 以太水车 · ${running ? '🟢 云端显卡运转中' : '🌙 休眠省电模式'}</div>
            <div class="np-sub">引擎：${esc(st.backend || 'colab')} · 规格：${esc((st.spec && st.spec.gpu) || st.gpu || 'L4 24GB')} · 费率：${esc(st.price || '--')}</div>
          </div>
          <div style="text-align:right">
            <div class="np-stat-val">${st.cu_balance != null ? Number(st.cu_balance).toFixed(1) : '--'} CU</div>
            <div class="np-stat-lbl">本月剩余算力</div>
          </div>
        </div>
        <div class="np-row" style="margin-top:12px">
          <select id="selStudioGpu" class="np-select" style="width:auto">
            <option value="L4" ${st.gpu_pref === 'L4' ? 'selected' : ''}>NVIDIA L4 (24GB · 最省 CU)</option>
            <option value="G4" ${st.gpu_pref === 'G4' ? 'selected' : ''}>RTX PRO 6000 G4 (96GB · 极速+视频)</option>
            <option value="A100" ${st.gpu_pref === 'A100' ? 'selected' : ''}>A100 (80GB)</option>
          </select>
          <button class="np-btn primary" id="btnStStart">🚀 唤醒云端开机</button>
          <button class="np-btn danger" id="btnStStop">🌙 立即休眠关机</button>
          <button class="np-btn sm" id="btnStTunnel">🔗 重连隧道</button>
        </div>
        <div class="np-row" style="margin-top:10px">
          <span class="np-sub">闲置自动停费 (分钟)：</span>
          <input id="inpIdleMin" type="number" class="np-input" style="width:76px" value="${st.idle_minutes || 8}" min="3" max="120" />
          <button class="np-btn sm" id="btnSaveIdle">保存</button>
        </div>
      </div>

      <div class="np-card">
        <div class="np-between" style="margin-bottom:6px">
          <div class="np-h3" style="margin:0">📜 实时开机与调度日志 (${esc(st.phase || 'idle')})</div>
          <button class="np-btn sm" id="btnStRefresh">刷新</button>
        </div>
        <div class="np-log-box">${esc(logs || st.message || '当前空闲待命，拉动水车晶石或点击上方按钮即可开机。')}</div>
      </div>
    </div>
  `;

  container.querySelector('#btnStStart')?.addEventListener('click', async () => {
    const gpu = container.querySelector('#selStudioGpu').value;
    const r = await apiPost('/api/studio/start', { gpu });
    showToast(r.ok ? `🚀 正在唤醒云端 ${gpu}，以太水车即将加速！` : (r.error || '开机提示'), r.ok ? 'info' : 'warn');
    ctx.refresh();
  });
  container.querySelector('#btnStStop')?.addEventListener('click', async () => {
    const r = await apiPost('/api/studio/stop', {});
    showToast(r.ok ? '🌙 已发起休眠关机，停止计费' : (r.error || '提示'));
    ctx.refresh();
  });
  container.querySelector('#btnStTunnel')?.addEventListener('click', async () => {
    const r = await apiPost('/api/studio/tunnel', {});
    showToast(r.ok ? '🔗 正在重连本地隧道...' : (r.error || '提示'));
  });
  container.querySelector('#btnSaveIdle')?.addEventListener('click', async () => {
    const m = Number(container.querySelector('#inpIdleMin').value) || 8;
    await apiPost('/api/studio/idle', { minutes: m });
    showToast(`已设闲置 ${m} 分钟自动关机`);
  });
  container.querySelector('#btnStRefresh')?.addEventListener('click', () => ctx.refresh());
}

// --------------------------------------------------------------------------- 10. BILI (海湾露天银幕 · B站观影档案)
export async function renderBiliPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">📺 正在整理海湾露天银幕的 B 站观影档案...</div>';
  const data = await apiGet('/api/bili_history', 8000);
  const items = data.items || [];
  const stats = data.stats || {};

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-grid-4">
        <div class="np-card"><div class="np-stat-val">${stats.total || items.length}</div><div class="np-stat-lbl">📺 已看视频</div></div>
        <div class="np-card"><div class="np-stat-val">${stats.withMp4 || 0}</div><div class="np-stat-lbl">🎞️ 实看 360p</div></div>
        <div class="np-card"><div class="np-stat-val">${stats.withLearned || 0}</div><div class="np-stat-lbl">🧠 沉淀记忆</div></div>
        <div class="np-card"><div class="np-stat-val">${stats.sharedQq || 0}</div><div class="np-stat-lbl">💗 分享给老大</div></div>
      </div>

      <div class="np-card glow-cyan">
        <div class="np-row">
          <input id="inpBiliSearch" class="np-input" style="flex:1" placeholder="搜索标题、UP主、BV号或小汐的吐槽..." />
          <button class="np-btn primary sm" id="btnBiliRandom">🎲 推她随机挑一片看</button>
        </div>
      </div>

      <div class="np-stack" id="biliList" style="max-height:420px;overflow-y:auto"></div>
    </div>
  `;

  const renderList = (q = '') => {
    const box = container.querySelector('#biliList');
    const kw = q.trim().toLowerCase();
    const list = kw ? items.filter((v) => `${v.title || ''} ${v.owner || ''} ${v.bvid || ''} ${v.watch_note || ''}`.toLowerCase().includes(kw)) : items;
    box.innerHTML = list.slice(0, 40).map((v) => `
      <div class="np-list-item" style="display:flex;gap:12px;align-items:flex-start">
        <img src="/api/bili_cover?url=${encodeURIComponent(v.pic || '')}" style="width:128px;height:76px;object-fit:cover;border-radius:8px;flex-shrink:0;cursor:pointer" data-proj-cov="${esc(v.pic || '')}" title="点我投映到海湾露天银幕！" />
        <div style="min-width:0;flex:1">
          <div style="font-size:13px;font-weight:600;color:#f4f9ff">${esc(v.title || v.bvid)}</div>
          <div class="np-sub" style="margin:2px 0">UP：${esc(v.owner || '')} · ${esc(v.bvid || '')} ${v.url ? `<a href="${esc(v.url)}" target="_blank" style="color:#78e0ff;margin-left:6px">去B站 ↗</a>` : ''}</div>
          ${v.watch_note ? `<div class="np-sub" style="color:#ffe4b0">💬 小汐影评：${esc(v.watch_note)}</div>` : ''}
        </div>
      </div>
    `).join('') || '<div class="np-sub">没有找到匹配的观影记录</div>';

    box.querySelectorAll('[data-proj-cov]').forEach((img) => {
      img.addEventListener('click', () => {
        const cov = img.dataset.projCov;
        if (cov) {
          ctx.app.town.updateLiveTexture('cinema', `/api/bili_cover?url=${encodeURIComponent(cov)}`);
          showToast('🎬 已将该视频封面投映到 3D 海湾露天大银幕！');
        }
      });
    });
  };
  renderList();
  container.querySelector('#inpBiliSearch')?.addEventListener('input', (e) => renderList(e.target.value));
  container.querySelector('#btnBiliRandom')?.addEventListener('click', async () => {
    const r = await apiPost('/api/control/trigger_activity', { activity: 'bili' });
    showToast(r.ok ? '📺 小汐已经搬着小板凳去看新片啦！' : (r.error || '触发失败'));
  });
}

// --------------------------------------------------------------------------- 11. QZONE (红金邮筒 · QQ 空间)
export async function renderQzonePanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">📮 正在打开海湾红金邮筒...</div>';
  const qz = await apiGet('/api/qzone/overview?remote=0', 8000);
  const drafts = qz.pending_drafts || [];
  const posts = qz.posts || [];

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-gold">
        <div class="np-between" style="margin-bottom:8px">
          <div class="np-h3" style="margin:0">📮 发一条 QQ 空间动态</div>
          <div class="np-row">
            <button class="np-btn gold sm" id="btnQzAutoDraft">✨ AI 写草稿</button>
            <button class="np-btn sm" id="btnQzPoll">💬 查老大评论</button>
          </div>
        </div>
        <textarea id="inpQzText" class="np-textarea" placeholder="写下想让小汐发到 QQ 空间的文字..."></textarea>
        <div class="np-row" style="margin-top:8px">
          <button class="np-btn primary" id="btnQzPub">📮 立即发布</button>
          <button class="np-btn sm" id="btnQzDraft">暂存草稿</button>
          <span class="np-sub">今日自动发帖：${qz.today_auto_count || 0} 条</span>
        </div>
      </div>

      ${drafts.length ? `
        <div class="np-card">
          <div class="np-h3">✉️ 待审核草稿 (${drafts.length})</div>
          <div class="np-stack">
            ${drafts.map((d) => `
              <div class="np-list-item">
                <div class="np-sub" style="color:#fff;margin-bottom:6px">${esc(d.content || '')}</div>
                <div class="np-row">
                  <button class="np-btn primary sm" data-approve="${esc(d.id)}">✓ 通过发布</button>
                  <button class="np-btn danger sm" data-discard="${esc(d.id)}">丢弃</button>
                </div>
              </div>
            `).join('')}
          </div>
        </div>
      ` : ''}

      <div class="np-card">
        <div class="np-h3">📜 历史空间动态 (${posts.length})</div>
        <div class="np-stack" style="max-height:280px;overflow-y:auto">
          ${posts.slice(0, 15).map((p) => `
            <div class="np-list-item">
              <div style="font-size:12.5px;color:#eef6ff;line-height:1.5">${esc(p.content || p.text || '')}</div>
              <div class="np-sub" style="margin-top:3px">${esc(p.time || p.created_at || '')}</div>
            </div>
          `).join('') || '<div class="np-sub">暂无本地缓存动态</div>'}
        </div>
      </div>
    </div>
  `;

  container.querySelector('#btnQzAutoDraft')?.addEventListener('click', async () => {
    showToast('✨ 正在让小汐构思空间动态...');
    const r = await apiPost('/api/qzone/auto_compose', { publish: false });
    if (r.ok && r.content) {
      container.querySelector('#inpQzText').value = r.content;
      showToast('✨ 小汐写好了草稿！');
    } else showToast(r.error || '构思失败', 'warn');
  });
  container.querySelector('#btnQzPoll')?.addEventListener('click', async () => {
    const r = await apiPost('/api/qzone/poll_comments', {});
    showToast(r.ok ? '💬 已拉取并检查新评论' : (r.error || '检查完成'));
  });
  const doPub = async (asDraft) => {
    const content = container.querySelector('#inpQzText').value.trim();
    if (!content) return showToast('请先写点内容', 'warn');
    const r = await apiPost('/api/qzone/publish', { content, as_draft: asDraft });
    showToast(r.ok ? (asDraft ? '已存为草稿' : '📮 已投递到 QQ 空间！') : (r.error || '发送失败'), r.ok ? 'info' : 'err');
    if (r.ok) ctx.refresh();
  };
  container.querySelector('#btnQzPub')?.addEventListener('click', () => doPub(false));
  container.querySelector('#btnQzDraft')?.addEventListener('click', () => doPub(true));
  container.querySelectorAll('[data-approve]').forEach((b) => b.addEventListener('click', async () => {
    await apiPost('/api/qzone/draft/approve', { id: b.dataset.approve });
    showToast('📮 草稿已审核发布！');
    ctx.refresh();
  }));
  container.querySelectorAll('[data-discard]').forEach((b) => b.addEventListener('click', async () => {
    await apiPost('/api/qzone/draft/discard', { id: b.dataset.discard });
    ctx.refresh();
  }));
}

// --------------------------------------------------------------------------- 12. GITHUB (航海手记 · GitHub 收集)
export async function renderGithubPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🐙 正在翻阅航海手记里的 GitHub 宝藏仓库...</div>';
  const data = await apiGet('/api/github_collection', 8000);
  const items = data.items || [];
  const st = data.stats || {};

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-between">
        <div class="np-h3" style="margin:0">🐙 GitHub 收集 (${st.total || items.length} 项 · 累计 ⭐ ${(st.totalStars || 0).toLocaleString()})</div>
        <input id="inpGhSearch" class="np-input" style="width:220px" placeholder="搜索仓库名 / 笔记..." />
      </div>
      <div class="np-stack" id="ghList" style="max-height:460px;overflow-y:auto"></div>
    </div>
  `;

  const renderList = (q = '') => {
    const box = container.querySelector('#ghList');
    const kw = q.trim().toLowerCase();
    const list = kw ? items.filter((r) => `${r.full_name || ''} ${r.description || ''} ${r.note || ''}`.toLowerCase().includes(kw)) : items;
    box.innerHTML = list.slice(0, 45).map((r) => `
      <div class="np-list-item">
        <div class="np-between">
          <a href="${esc(r.url || '#')}" target="_blank" rel="noopener" style="color:#86e2ff;font-weight:600;font-size:13px;text-decoration:none">${esc(r.full_name || r.id)} ↗</a>
          <div class="np-row">
            <span class="np-chip gold">⭐ ${r.stars || 0}</span>
            <button class="np-btn sm" data-gh-star="${esc(r.id)}">${r.starred ? '★ 已收藏' : '☆ 收藏'}</button>
            <button class="np-btn sm" data-gh-todo="${esc(r.id)}">→ 待办</button>
          </div>
        </div>
        <div class="np-sub" style="margin-top:4px">${esc(r.note || r.description || '')}</div>
      </div>
    `).join('') || '<div class="np-sub">没有匹配的仓库</div>';

    box.querySelectorAll('[data-gh-star]').forEach((b) => b.addEventListener('click', async () => {
      await apiPost('/api/github_collection/star', { id: b.dataset.ghStar });
      ctx.refresh();
    }));
    box.querySelectorAll('[data-gh-todo]').forEach((b) => b.addEventListener('click', async () => {
      await apiPost('/api/github_collection/to_todo', { id: b.dataset.ghTodo });
      showToast('📝 已加入小汐待办！');
    }));
  };
  renderList();
  container.querySelector('#inpGhSearch')?.addEventListener('input', (e) => renderList(e.target.value));
}

// --------------------------------------------------------------------------- 13. MIND (钟楼书架 · 思维流与系统日志)
export async function renderMindPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🧠 正在读取观星钟楼思维卷轴...</div>';
  const [th, lg] = await Promise.all([
    apiGet('/api/thinking', 6000),
    apiGet('/api/logs', 6000),
  ]);
  const items = th.items || [];
  const logs = lg.logs || [];

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-between">
        <div class="np-h3" style="margin:0">🧠 实时思考流 (${items.length})</div>
        <button class="np-btn sm" id="btnMindRef">🔄 刷新</button>
      </div>
      <div class="np-stack" style="max-height:260px;overflow-y:auto">
        ${items.slice(-20).reverse().map((it) => `
          <div class="np-list-item">
            <div class="np-between" style="margin-bottom:3px">
              <span class="np-chip ${it.type === 'thought' ? 'gold' : 'cyan'}">${esc(it.type || 'step')}</span>
              <span class="np-sub">${esc(it.time || '')}</span>
            </div>
            <div class="np-sub" style="color:#eef6ff;white-space:pre-wrap">${esc((it.text || '').slice(0, 360))}</div>
          </div>
        `).join('') || '<div class="np-sub">当前暂无活跃思考流</div>'}
      </div>

      <div class="np-h3" style="margin-top:4px">📜 后台运行日志 (${logs.length})</div>
      <div class="np-log-box">${esc(logs.slice(-60).map((l) => (typeof l === 'string' ? l : `[${l.time || ''}] ${l.level || ''} ${l.msg || l.text || JSON.stringify(l)}`)).join('\n'))}</div>
    </div>
  `;
  container.querySelector('#btnMindRef')?.addEventListener('click', () => ctx.refresh());
}

// --------------------------------------------------------------------------- 14. MEMORY (星环光球 · 3D 记忆星海图谱 & L0 核心记忆)
export async function renderMemoryPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🌌 正在唤醒 778 颗长期记忆星辰...</div>';
  const mv = await apiGet('/api/memory_v2/overview', 8000);
  const st = mv.stats || {};
  const l0 = (mv.l0 && mv.l0.items) || [];
  const pend = mv.pendingSuggestions || [];

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-between">
          <div>
            <div class="np-h3">🌌 观星记忆星海 · ${st.activeNodes || 0} 条活跃长期记忆</div>
            <div class="np-sub">向量索引 ${st.vectorNodes || 0} · L0 核心 ${l0.length} 条 · 待审建议 ${pend.length} 条</div>
          </div>
          <div class="np-row">
            <button class="np-btn primary" id="btnLaunch3dMem">✨ 展开 3D 星空图谱</button>
            <button class="np-btn gold sm" id="btnMemSleepRun">🌙 立即夜间整理</button>
          </div>
        </div>
      </div>

      ${pend.length ? `
        <div class="np-card glow-gold">
          <div class="np-h3">💡 夜间提炼建议 (${pend.length})</div>
          <div class="np-stack" style="max-height:180px;overflow-y:auto">
            ${pend.slice(0, 8).map((p) => `
              <div class="np-list-item np-between">
                <div style="flex:1;min-width:0">
                  <div style="font-size:12.5px;color:#fff">${esc(p.text || '')}</div>
                  <div class="np-sub">${esc(p.evidence || p.category || '')}</div>
                </div>
                <div class="np-row">
                  <button class="np-btn primary sm" data-sug-ok="${esc(p.id)}">采纳进 L0</button>
                  <button class="np-btn sm" data-sug-no="${esc(p.id)}">忽略</button>
                </div>
              </div>
            `).join('')}
          </div>
        </div>
      ` : ''}

      <div class="np-card">
        <div class="np-h3">⭐ L0 核心身份与铁律 (${l0.length})</div>
        <div class="np-row" style="margin-bottom:8px">
          <input id="inpNewL0" class="np-input" style="flex:1" placeholder="新增一条永久铭记的 L0 核心记忆..." />
          <button class="np-btn primary sm" id="btnAddL0">刻入星碑</button>
        </div>
        <div class="np-stack" style="max-height:240px;overflow-y:auto">
          ${l0.map((it) => `
            <div class="np-list-item np-between">
              <span class="np-sub" style="color:#eef6ff">${esc(it.text || it.content || '')}</span>
              <button class="np-btn danger sm" data-del-l0="${esc(it.id)}">删</button>
            </div>
          `).join('')}
        </div>
      </div>
    </div>
  `;

  container.querySelector('#btnLaunch3dMem')?.addEventListener('click', () => {
    ctx.app.closeDrawer();
    ctx.app.enter3DMemoryConstellation();
  });
  container.querySelector('#btnMemSleepRun')?.addEventListener('click', async () => {
    showToast('🌙 正在执行夜间记忆整理...');
    const r = await apiPost('/api/memory_v2/sleep_run', {});
    showToast(r.ok ? '✨ 记忆整理完成！' : (r.error || '整理完成'));
    ctx.refresh();
  });
  container.querySelector('#btnAddL0')?.addEventListener('click', async () => {
    const text = container.querySelector('#inpNewL0').value.trim();
    if (!text) return;
    await apiPost('/api/memory_v2/l0/add', { category: 'master_profile', text });
    showToast('⭐ 已刻入 L0 核心记忆！');
    ctx.refresh();
  });
  container.querySelectorAll('[data-del-l0]').forEach((b) => b.addEventListener('click', async () => {
    await apiPost('/api/memory_v2/l0/delete', { id: b.dataset.delL0 });
    ctx.refresh();
  }));
  container.querySelectorAll('[data-sug-ok]').forEach((b) => b.addEventListener('click', async () => {
    await apiPost('/api/memory_v2/pending/resolve', { id: b.dataset.sugOk, action: 'approve' });
    showToast('⭐ 已采纳进入 L0！');
    ctx.refresh();
  }));
  container.querySelectorAll('[data-sug-no]').forEach((b) => b.addEventListener('click', async () => {
    await apiPost('/api/memory_v2/pending/resolve', { id: b.dataset.sugNo, action: 'reject' });
    ctx.refresh();
  }));
}

// --------------------------------------------------------------------------- 15. PREFS (星盘控制台 · 节律调参)
export async function renderPrefsPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">🧭 正在同步黄铜星盘节律参数...</div>';
  const ov = await apiGet('/api/overview', 6000);
  const prefs = ov.selfPrefs || {};
  const entries = Object.entries(prefs).map(([k, raw]) => {
    if (raw && typeof raw === 'object' && 'current' in raw) {
      return {
        key: k,
        val: raw.current,
        min: raw.min,
        max: raw.max,
        def: raw.default,
        desc: raw.desc || '',
      };
    }
    if (typeof raw === 'number' || typeof raw === 'boolean' || typeof raw === 'string') {
      return { key: k, val: raw, min: undefined, max: undefined, def: undefined, desc: '' };
    }
    return null;
  }).filter(Boolean);

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-gold">
        <div class="np-between">
          <div>
            <div class="np-h3">🧭 星盘节律调参 (${entries.length} 项实时参数)</div>
            <div class="np-sub">实时调整小汐的主动聊天欲望、作息巡检与自我调节参数，拖动即生效。</div>
          </div>
          <button class="np-btn sm" id="btnPrefRollback">↩ 回滚上次调参</button>
        </div>
      </div>

      <div class="np-grid-2">
        ${entries.map((it) => {
          const v = it.val;
          const isNum = typeof v === 'number';
          const lo = typeof it.min === 'number' ? it.min : (isNum && v <= 1 && v >= 0 ? 0 : 0);
          const hi = typeof it.max === 'number' ? it.max : (isNum && v <= 1 && v >= 0 ? 1 : Math.max(100, Number(v || 10) * 2));
          const step = (hi - lo) <= 2 ? 0.05 : ((hi - lo) <= 30 ? 0.5 : 1);
          return `
            <div class="np-card">
              <div class="np-between" style="margin-bottom:4px">
                <strong style="font-size:12.5px;color:#ffe6b2">${esc(it.key)}</strong>
                <span class="np-chip" id="pv_${esc(it.key)}">${esc(v)}</span>
              </div>
              ${it.desc ? `<div class="np-sub" style="margin-bottom:8px;font-size:11px;line-height:1.45">${esc(it.desc)}</div>` : ''}
              ${isNum
                ? `<input type="range" min="${lo}" max="${hi}" step="${step}" value="${v}" data-pref-num="${esc(it.key)}" style="width:100%" /><div class="np-between np-sub" style="font-size:10px;margin-top:2px"><span>最小 ${lo}</span><span>默认 ${it.def ?? '-'}</span><span>最大 ${hi}</span></div>`
                : (typeof v === 'boolean'
                  ? `<button class="np-btn sm" data-pref-bool="${esc(it.key)}" data-val="${v}">${v ? '✅ 已开启（点击关闭）' : '⬜ 已关闭（点击开启）'}</button>`
                  : `<div class="np-row"><input class="np-input" style="flex:1" value="${esc(v)}" data-pref-str="${esc(it.key)}" /><button class="np-btn sm" data-save-str="${esc(it.key)}">存</button></div>`)
              }
            </div>
          `;
        }).join('') || '<div class="np-sub">暂无可调参数</div>'}
      </div>
    </div>
  `;

  container.querySelector('#btnPrefRollback')?.addEventListener('click', async () => {
    const r = await apiPost('/api/prefs/rollback', {});
    showToast(r.ok ? '↩ 已回滚上一版参数' : (r.error || '无可回滚版本'));
    ctx.refresh();
  });
  container.querySelectorAll('[data-pref-num]').forEach((inp) => {
    inp.addEventListener('change', async () => {
      const k = inp.dataset.prefNum;
      const val = Number(inp.value);
      const badge = container.querySelector(`#pv_${CSS.escape(k)}`);
      if (badge) badge.textContent = String(val);
      const r = await apiPost('/api/prefs/set', { key: k, value: val });
      showToast(r.ok ? `🧭 星盘已更新：${k} = ${val}` : (r.error || '保存失败'));
    });
  });
  container.querySelectorAll('[data-pref-bool]').forEach((b) => {
    b.addEventListener('click', async () => {
      const k = b.dataset.prefBool;
      const next = b.dataset.val !== 'true';
      await apiPost('/api/prefs/set', { key: k, value: next });
      showToast(`🧭 ${k} → ${next}`);
      ctx.refresh();
    });
  });
  container.querySelectorAll('[data-save-str]').forEach((b) => {
    b.addEventListener('click', async () => {
      const k = b.dataset.saveStr;
      const inp = container.querySelector(`[data-pref-str="${CSS.escape(k)}"]`);
      await apiPost('/api/prefs/set', { key: k, value: inp.value });
      showToast(`🧭 已保存 ${k}`);
    });
  });
}

// --------------------------------------------------------------------------- 16. LAB (悬崖海景凉亭 · Galgame 试聊 & 表情包工坊)
export async function renderLabPanel(container, ctx) {
  container.innerHTML = '<div class="np-sub">💬 正在加载 2,363 张表情包与举牌模板...</div>';
  const m = await apiGet('/api/memes', 8000);
  const tpls = m.templates || [];
  const memes = (m.memes || []).slice(0, 36);

  container.innerHTML = `
    <div class="np-stack">
      <div class="np-card glow-cyan">
        <div class="np-between">
          <div>
            <div class="np-h3">🗼 悬崖海景凉亭 · 沉浸式视觉小说试聊</div>
            <div class="np-sub">在星空灯塔与海风之下，直接弹出透明 Galgame 对话框和大肥鱼面对面实时试聊！</div>
          </div>
          <button class="np-btn primary" id="btnOpenGalgame">💬 开启沉浸试聊</button>
        </div>
      </div>

      <div class="np-card glow-gold">
        <div class="np-h3">🪧 大肥鱼表情模板实时生成 (${tpls.length} 款)</div>
        <div class="np-row">
          <select id="selMemeTpl" class="np-select" style="width:auto">
            ${tpls.map((t) => `<option value="${esc(t.key)}">${esc(t.label)} (${esc(t.hint || '')})</option>`).join('')}
          </select>
          <input id="inpMemeText" class="np-input" style="flex:1" value="老大快去睡觉" placeholder="输入举牌/表情文字..." />
          <button class="np-btn gold" id="btnRenderMeme">✨ 生成表情</button>
        </div>
        <div id="memeRenderOut" style="margin-top:10px"></div>
      </div>

      <div class="np-card">
        <div class="np-h3">🐟 表情包库 (${(m.stats && m.stats.total) || memes.length} 张)</div>
        <div class="np-row" style="margin-bottom:8px">
          <input id="inpMemeSearch" class="np-input" style="flex:1" placeholder="按情绪/关键词搜索表情包..." />
          <button class="np-btn sm" id="btnMemeSearch">搜索</button>
        </div>
        <div id="memeResList" class="np-row" style="max-height:220px;overflow-y:auto">
          ${memes.slice(0, 20).map((mm) => `<span class="np-chip">${esc(mm.emotion || 'meme')} · ${esc(mm.caption || mm.filename || mm.id)}</span>`).join('')}
        </div>
      </div>
    </div>
  `;

  container.querySelector('#btnOpenGalgame')?.addEventListener('click', () => {
    ctx.app.closeDrawer();
    ctx.app.openGalgameChat();
  });
  container.querySelector('#btnRenderMeme')?.addEventListener('click', async () => {
    const template = container.querySelector('#selMemeTpl').value;
    const text = container.querySelector('#inpMemeText').value.trim() || '大肥鱼';
    const r = await apiPost('/api/memes/render_template', { template, text });
    const out = container.querySelector('#memeRenderOut');
    if (r.ok && (r.url || r.data_url)) {
      out.innerHTML = `<img src="${esc(r.url || r.data_url)}" style="max-height:180px;border-radius:10px" />`;
      showToast('✨ 表情模板已生成！');
    } else showToast(r.error || '生成失败', 'warn');
  });
  container.querySelector('#btnMemeSearch')?.addEventListener('click', async () => {
    const q = container.querySelector('#inpMemeSearch').value.trim();
    const r = await apiGet(`/api/memes/search?q=${encodeURIComponent(q)}`, 6000);
    const list = r.items || r.results || r.memes || [];
    container.querySelector('#memeResList').innerHTML = list.slice(0, 24).map((mm) => `<span class="np-chip">${esc(mm.emotion || '')} ${esc(mm.caption || mm.filename || mm.id)}</span>`).join('') || '<div class="np-sub">无匹配结果</div>';
  });
}
