import {
  esc, apiGet, apiPost, showToast, openLightbox,
  renderHomePanel, renderOverviewPanel, renderCabinPanel, renderSanctuaryPanel, renderPhonePanel,
} from './native_panels_core.js';
import {
  renderGalleryPanel, renderVideoPanel, renderComfyPanel, renderStudioPanel,
  renderBiliPanel, renderQzonePanel, renderGithubPanel, renderMindPanel,
  renderMemoryPanel, renderPrefsPanel, renderLabPanel,
} from './native_panels_studio.js';

export { showToast, openLightbox, apiGet, apiPost, esc };

const PANEL_RENDERERS = {
  home: renderHomePanel,
  overview: renderOverviewPanel,
  cabin: renderCabinPanel,
  sanctuary: renderSanctuaryPanel,
  phone: renderPhonePanel,
  gallery: renderGalleryPanel,
  video: renderVideoPanel,
  comfy: renderComfyPanel,
  studio: renderStudioPanel,
  bili: renderBiliPanel,
  qzone: renderQzonePanel,
  github: renderGithubPanel,
  mind: renderMindPanel,
  memory: renderMemoryPanel,
  prefs: renderPrefsPanel,
  lab: renderLabPanel,
};

export const TAB_LABELS = {
  home: '🏠 星象总览',
  overview: '✨ 内心剧场',
  cabin: '🏡 鱼鱼窝 · 桌宠',
  sanctuary: '📔 独处手账',
  phone: '📱 小汐的手机 / 游戏实况',
  gallery: '🖼️ 画廊 · 现场作画',
  video: '🎞️ 影像 · 生视频',
  comfy: '🎛️ ComfyUI 工作台',
  studio: '☁️ 云端算力 GPU',
  bili: '📺 B站观影',
  qzone: '📮 QQ 空间',
  github: '🐙 GitHub 收集',
  mind: '🧠 思维与日志',
  memory: '🌌 记忆图谱',
  prefs: '🎚️ 节律调参',
  lab: '💬 试聊 · 表情',
};

export async function renderNativeTab(tabId, container, app) {
  const fn = PANEL_RENDERERS[tabId] || renderHomePanel;
  const ctx = {
    app,
    tabId,
    refresh: () => renderNativeTab(tabId, container, app),
    openTab: (nextTabId) => app.openNativeTab(nextTabId),
  };
  try {
    await fn(container, ctx);
  } catch (err) {
    container.innerHTML = `<div class="np-card"><div class="np-h3">⚠️ 加载异常</div><div class="np-sub">${esc(err.message)}</div></div>`;
  }
}

/**
 * Galgame / Visual-Novel Bottom Dialogue Bar (悬崖灯塔与海风下的实时试聊!)
 */
export class GalgameChatController {
  constructor(app) {
    this.app = app;
    this.wrap = document.getElementById('vnDialogWrap');
    this.histEl = document.getElementById('vnHistory');
    this.inpEl = document.getElementById('vnInput');
    this.sendBtn = document.getElementById('vnSendBtn');
    this.busy = false;
    this._bind();
  }

  _bind() {
    document.getElementById('vnCloseBtn')?.addEventListener('click', () => this.close());
    document.getElementById('vnResetBtn')?.addEventListener('click', async () => {
      await apiPost('/api/control/reset_session', { target: 'web' });
      this.histEl.innerHTML = '<div class="vn-msg bot">✦ 海风拂过灯塔，我们的对话重新开始啦～</div>';
      showToast('已重置试聊会话');
    });
    this.sendBtn?.addEventListener('click', () => this._send());
    this.inpEl?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        this._send();
      }
    });
  }

  async open() {
    this.wrap?.classList.remove('hidden');
    this.inpEl?.focus();
    const h = await apiGet('/api/test_history', 6000);
    const list = (h && h.history) || [];
    if (list.length) {
      const bubbles = [];
      for (const m of list.slice(-10)) {
        if (m.user) bubbles.push(`<div class="vn-msg user">${esc(m.user)}</div>`);
        if (m.reply) bubbles.push(`<div class="vn-msg bot">${esc(m.reply)}</div>`);
        else if (!m.user && (m.text || m.content)) {
          bubbles.push(`<div class="vn-msg ${m.role === 'user' ? 'user' : 'bot'}">${esc(m.text || m.content)}</div>`);
        }
      }
      this.histEl.innerHTML = bubbles.length
        ? bubbles.join('')
        : '<div class="vn-msg bot">🌊 晚上好老大～悬崖灯塔今晚的星光特别亮，想跟我聊点什么呀？</div>';
    } else {
      this.histEl.innerHTML = '<div class="vn-msg bot">🌊 晚上好老大～悬崖灯塔今晚的星光特别亮，想跟我聊点什么呀？</div>';
    }
    this.histEl.scrollTop = this.histEl.scrollHeight;
  }

  close() {
    this.wrap?.classList.add('hidden');
  }

  isOpen() {
    return this.wrap && !this.wrap.classList.contains('hidden');
  }

  async _send() {
    if (this.busy) return;
    const text = (this.inpEl?.value || '').trim();
    if (!text) return;
    this.inpEl.value = '';
    this.busy = true;
    this.sendBtn.disabled = true;

    const uDiv = document.createElement('div');
    uDiv.className = 'vn-msg user';
    uDiv.textContent = text;
    this.histEl.appendChild(uDiv);

    const bDiv = document.createElement('div');
    bDiv.className = 'vn-msg bot';
    bDiv.textContent = '🐟 大肥鱼晃着尾巴思考中...';
    this.histEl.appendChild(bDiv);
    this.histEl.scrollTop = this.histEl.scrollHeight;

    this.app.xiaoxi.setAnimation('think');
    const r = await apiPost('/api/control/test_chat', { message: text, text }, 45000);
    const reply = r.reply || r.text || r.response || (r.ok ? '（开心地转了个圈）' : `⚠️ ${r.error || '暂时没连上对话服务'}`);
    bDiv.textContent = reply;
    this.histEl.scrollTop = this.histEl.scrollHeight;

    this.app.xiaoxi.setAnimation('happy');
    this.app.xiaoxi.triggerJump();
    this.app.showTransientBubble(reply.slice(0, 38));
    this.busy = false;
    this.sendBtn.disabled = false;
    this.inpEl?.focus();
  }
}
