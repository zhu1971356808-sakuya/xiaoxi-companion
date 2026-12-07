import { SCENES, isLoopbackEndpoint, resolveTargetScene } from './scene-router.mjs';

const $ = (id) => document.getElementById(id);

const SETTINGS_KEY = 'xiaoxi.rain.daily.settings.v1';
const DEFAULT_ENDPOINT = 'http://127.0.0.1:3018';
const POLL_OK_MS = 5000;
const POLL_OFFLINE_MS = 12000;
const REQUEST_TIMEOUT_MS = 3500;

const bootCfg = window.__XIAOXI_BRIDGE_CONFIG || {};
const ENDPOINT = isLoopbackEndpoint(bootCfg.endpoint)
  ? String(bootCfg.endpoint).replace(/\/+$/, '')
  : DEFAULT_ENDPOINT;
const TOKEN = String(bootCfg.token || '').trim();

const settings = {
  playMode: 'smart',
  xiaoxiLink: true,
  showHud: true,
  showWhisper: true,
  showDock: true,
  ambientAudio: true,
  ambientVolume: 45,
  avoidTaskbar: true,
  manualScene: 'auto',
};

try {
  const saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}');
  if (saved && typeof saved === 'object') {
    if (saved.manualScene && (saved.manualScene === 'auto' || SCENES[saved.manualScene])) {
      settings.manualScene = saved.manualScene;
    }
    if (typeof saved.ambientAudio === 'boolean') settings.ambientAudio = saved.ambientAudio;
  }
} catch {}

function persistLocalPrefs() {
  try {
    localStorage.setItem(
      SETTINGS_KEY,
      JSON.stringify({
        manualScene: settings.manualScene,
        ambientAudio: settings.ambientAudio,
      }),
    );
  } catch {}
}

// Dual-video crossfader state
const videos = [$('videoA'), $('videoB')];
let activeIdx = 0;
let currentSceneId = '';
let switchSeq = 0;
let pauseTimer = null;

// Live bridge & interaction state
let liveState = null;
let connected = false;
let hostPaused = false;
let paused = false;
let pollTimer = null;
let overrideTimer = null;
let whisperTimer = null;
let sceneOverride = null;
let lastWhisperId = '';
let primedWhisper = false;
let inFlight = false;

const ambient = $('ambientAudio');

function applyHotspot(sceneId) {
  const meta = SCENES[sceneId] || SCENES.staring;
  const h = meta.hotspot;
  const btn = $('petHotspot');
  btn.style.left = `${h.left}%`;
  btn.style.top = `${h.top}%`;
  btn.style.width = `${h.width}%`;
  btn.style.height = `${h.height}%`;
  btn.title =
    sceneId === 'sleeping'
      ? '轻点摸摸熟睡的小汐'
      : sceneId === 'eating'
        ? '小汐正炫大白饭呢，点一下摸摸头'
        : '点一下摸摸小汐的头';
}

function updateSceneChips() {
  const labelMap = {
    auto: '自动',
    coding: '敲代码',
    eating: '干白饭',
    sleeping: '睡觉',
    staring: '望窗',
    peeking: '贴屏',
    full: '完整',
  };
  const modeKey = settings.manualScene !== 'auto' ? settings.manualScene : settings.playMode === 'full' ? 'full' : 'auto';
  $('sceneToggleBtn').textContent = `分镜 · ${labelMap[modeKey] || '自动'}`;
  for (const chip of document.querySelectorAll('.scene-chip')) {
    chip.classList.toggle('selected', chip.dataset.scene === settings.manualScene);
  }
}

function switchScene(sceneId) {
  const meta = SCENES[sceneId];
  if (!meta || sceneId === currentSceneId) return;

  const seq = ++switchSeq;
  const prevIdx = activeIdx;
  const nextIdx = activeIdx ^ 1;
  const prevVideo = videos[prevIdx];
  const nextVideo = videos[nextIdx];

  currentSceneId = sceneId;
  applyHotspot(sceneId);
  $('hudScene').textContent = meta.label;

  const startTransition = () => {
    if (seq !== switchSeq) return;
    nextVideo.currentTime = 0;
    const playPromise = nextVideo.play();
    const reveal = () => {
      if (seq !== switchSeq) return;
      activeIdx = nextIdx;
      nextVideo.classList.add('active');
      prevVideo.classList.remove('active');
      clearTimeout(pauseTimer);
      pauseTimer = setTimeout(() => {
        if (activeIdx !== prevIdx) {
          prevVideo.pause();
        }
      }, 720);
    };
    if (playPromise && typeof playPromise.then === 'function') {
      playPromise.then(reveal).catch(reveal);
    } else {
      reveal();
    }
  };

  if (nextVideo.dataset.scene === sceneId && nextVideo.readyState >= 2) {
    startTransition();
    return;
  }

  nextVideo.dataset.scene = sceneId;
  nextVideo.onerror = () => {
    $('hudReason').textContent = `视频解码异常: ${meta.file}`;
  };
  let started = false;
  const triggerOnce = () => {
    if (started || seq !== switchSeq) return;
    started = true;
    nextVideo.onloadeddata = null;
    nextVideo.oncanplay = null;
    startTransition();
  };
  nextVideo.onloadeddata = triggerOnce;
  nextVideo.oncanplay = triggerOnce;
  nextVideo.src = meta.file;
  nextVideo.load();
  if (nextVideo.readyState >= 2) triggerOnce();
}

function evaluateScene() {
  const { scene } = resolveTargetScene({
    playMode: settings.playMode,
    manualScene: settings.manualScene,
    override: sceneOverride,
    liveState,
    nowMs: Date.now(),
  });
  switchScene(scene);
}

function setSceneOverride(sceneId, durationMs, reason = 'interact') {
  if (!SCENES[sceneId]) return;
  sceneOverride = { scene: sceneId, until: Date.now() + durationMs, reason };
  clearTimeout(overrideTimer);
  overrideTimer = setTimeout(() => {
    sceneOverride = null;
    evaluateScene();
  }, durationMs + 50);
  evaluateScene();
}

function showWhisper(tag, text, durationMs = 7500) {
  if (!settings.showWhisper || !text) return;
  $('whisperTag').textContent = tag || '小汐';
  $('whisperText').textContent = text;
  const toast = $('whisperToast');
  toast.classList.add('visible');
  clearTimeout(whisperTimer);
  whisperTimer = setTimeout(() => {
    toast.classList.remove('visible');
  }, durationMs);
}

function spawnParticles(x, y, symbols, warm = false) {
  const layer = $('fxLayer');
  for (let i = 0; i < symbols.length; i++) {
    const el = document.createElement('span');
    el.className = warm ? 'fx-particle warm' : 'fx-particle';
    el.textContent = symbols[i];
    const jitterX = (Math.random() - 0.5) * 64;
    const jitterY = (Math.random() - 0.5) * 24;
    el.style.left = `${x + jitterX}px`;
    el.style.top = `${y + jitterY}px`;
    el.style.setProperty('--dx', `${(Math.random() - 0.5) * 44}px`);
    el.style.setProperty('--rot', `${(Math.random() - 0.5) * 32}deg`);
    el.style.animationDelay = `${i * 55}ms`;
    layer.appendChild(el);
    setTimeout(() => el.remove(), 1450);
  }
}

function renderHud() {
  $('hudPill').hidden = !settings.showHud;
  $('actionDock').hidden = !settings.showDock;
  $('stage').dataset.avoidTaskbar = String(settings.avoidTaskbar);
  $('audioToggleBtn').textContent = settings.ambientAudio && settings.ambientVolume > 0 ? '🔊' : '🔇';
  $('audioToggleBtn').classList.toggle('active', settings.ambientAudio && settings.ambientVolume > 0);
  updateSceneChips();

  const dot = $('statusDot');
  if (connected && liveState?.ok) {
    const qqOn = Boolean(liveState.bot?.bridgeAlive);
    dot.className = qqOn ? 'status-dot live' : 'status-dot local';
    const emo = liveState.emotion || {};
    const vit = liveState.vitals || {};
    const env = liveState.environment || {};
    const moodText =
      vit.isAsleep
        ? '呼呼大睡中'
        : emo.primaryLabel || emo.visual?.label || '安静陪伴';
    $('hudMood').textContent = moodText;
    const energy = Math.max(0, Math.min(100, Number(vit.energy ?? 85)));
    $('energyFill').style.width = `${energy}%`;
    $('energyVal').textContent = `${energy.toFixed(0)}%`;
    const hasSat = typeof vit.satiety === 'number' && Number.isFinite(vit.satiety);
    $('secondaryVal').textContent = hasSat
      ? `饱腹 ${vit.satiety.toFixed(0)}%`
      : `羁绊 ${Number(vit.affection ?? 98).toFixed(0)}%`;
    $('hudReason').textContent = emo.reason || env.recentBrief || (qqOn ? 'QQ 在线陪伴中' : '本地观察舱同步中');
  } else {
    dot.className = 'status-dot';
    $('hudMood').textContent = settings.xiaoxiLink ? '离线陪伴' : '独立模式';
    $('energyFill').style.width = '88%';
    $('energyVal').textContent = '--%';
    $('secondaryVal').textContent = '3018 待连接';
    $('hudReason').textContent = '';
  }
}

function syncAudio() {
  const shouldPlay = !paused && settings.ambientAudio && settings.ambientVolume > 0;
  ambient.volume = Math.max(0, Math.min(1, settings.ambientVolume / 100));
  if (shouldPlay) {
    ambient.play().catch(() => {});
  } else {
    ambient.pause();
  }
}

function setPausedState(nextPaused) {
  paused = !!nextPaused;
  if (paused) {
    clearTimeout(pollTimer);
    pollTimer = null;
    videos[0].pause();
    videos[1].pause();
    ambient.pause();
  } else {
    const cur = videos[activeIdx];
    if (cur.src) cur.play().catch(() => {});
    syncAudio();
    if (settings.xiaoxiLink && TOKEN) schedulePoll(350);
  }
}

function syncEffectivePaused() {
  setPausedState(hostPaused || Boolean(document.hidden));
}

function setHostPaused(nextHostPaused) {
  hostPaused = Boolean(nextHostPaused);
  syncEffectivePaused();
}

async function apiRequest(path, method = 'GET', body = null) {
  if (!settings.xiaoxiLink || !TOKEN || !isLoopbackEndpoint(ENDPOINT)) return null;
  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), REQUEST_TIMEOUT_MS) : null;
  try {
    const headers = { 'X-XiaoXi-Wallpaper-Token': TOKEN };
    if (body !== null) headers['Content-Type'] = 'application/json';
    const resp = await fetch(`${ENDPOINT}${path}`, {
      method,
      headers,
      body: body !== null ? JSON.stringify(body) : undefined,
      signal: ctrl?.signal,
      cache: 'no-store',
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return await resp.json();
  } finally {
    if (timer !== null) clearTimeout(timer);
  }
}

function schedulePoll(ms) {
  clearTimeout(pollTimer);
  pollTimer = null;
  if (paused || !settings.xiaoxiLink || !TOKEN) return;
  pollTimer = setTimeout(pollXiaoXi, ms);
}

async function pollXiaoXi() {
  if (paused || !settings.xiaoxiLink || !TOKEN || inFlight) return;
  inFlight = true;
  try {
    const data = await apiRequest('/api/wallpaper/state', 'GET');
    if (data && data.ok) {
      liveState = data;
      connected = true;
      const w = data.latestWhisper;
      if (!primedWhisper) {
        primedWhisper = true;
        if (w?.id) lastWhisperId = w.id;
      } else if (w?.id && w.id !== lastWhisperId && w.text) {
        lastWhisperId = w.id;
        showWhisper(w.tag || '小汐心声', w.text, 8500);
      }
      renderHud();
      evaluateScene();
    } else {
      connected = false;
      renderHud();
    }
  } catch {
    connected = false;
    renderHud();
  } finally {
    inFlight = false;
    if (!paused && settings.xiaoxiLink && TOKEN) {
      schedulePoll(connected ? POLL_OK_MS : POLL_OFFLINE_MS);
    }
  }
}

async function triggerPat(clientX, clientY) {
  syncAudio();
  const x = clientX ?? window.innerWidth * 0.5;
  const y = clientY ?? window.innerHeight * 0.45;
  spawnParticles(x, y, ['♡', '✦', '♡', '✧', '♡'], false);
  setSceneOverride('peeking', 12000, 'pat');
  try {
    const res = await apiRequest('/api/wallpaper/interact', 'POST', { kind: 'pat' });
    if (res?.ok) {
      showWhisper('摸摸头', res.message || '嘿嘿，被老大摸头顺毛啦～', 5200);
      schedulePoll(300);
      return;
    }
  } catch {}
  showWhisper('摸摸头', '探头——嘿嘿，老大又来摸我啦 (｡･ω･｡)ﾉ', 4800);
}

async function triggerFeed(clientX, clientY) {
  syncAudio();
  const x = clientX ?? window.innerWidth * 0.5;
  const y = clientY ?? window.innerHeight * 0.5;
  spawnParticles(x, y, ['🍚', '✦', '♡', '✨', '♡'], true);
  setSceneOverride('eating', 18000, 'feed');
  try {
    const res = await apiRequest('/api/wallpaper/interact', 'POST', { kind: 'feed' });
    if (res?.ok) {
      showWhisper('投喂大白饭', res.message || '干饭补能 +5 精力！', 5500);
      schedulePoll(300);
      return;
    }
  } catch {}
  showWhisper('投喂大白饭', '哇——热乎乎的大白饭来啦！(๑´ڡ`๑)', 4800);
}

function applyWallpaperProps(props) {
  if (!props || typeof props !== 'object') return;
  if (props.playmode && Object.hasOwn(props.playmode, 'value')) {
    settings.playMode = props.playmode.value === 'full' ? 'full' : 'smart';
  }
  if (props.xiaoxilink && Object.hasOwn(props.xiaoxilink, 'value')) {
    settings.xiaoxiLink = Boolean(props.xiaoxilink.value);
    if (!settings.xiaoxiLink) {
      clearTimeout(pollTimer);
      connected = false;
      liveState = null;
    } else if (!paused && TOKEN) {
      schedulePoll(200);
    }
  }
  if (props.showhud && Object.hasOwn(props.showhud, 'value')) {
    settings.showHud = Boolean(props.showhud.value);
  }
  if (props.showwhisper && Object.hasOwn(props.showwhisper, 'value')) {
    settings.showWhisper = Boolean(props.showwhisper.value);
  }
  if (props.showdock && Object.hasOwn(props.showdock, 'value')) {
    settings.showDock = Boolean(props.showdock.value);
  }
  if (props.ambientaudio && Object.hasOwn(props.ambientaudio, 'value')) {
    settings.ambientAudio = Boolean(props.ambientaudio.value);
  }
  if (props.ambientvolume && Object.hasOwn(props.ambientvolume, 'value')) {
    const v = Number(props.ambientvolume.value);
    if (Number.isFinite(v)) settings.ambientVolume = Math.max(0, Math.min(100, v));
  }
  if (props.avoidtaskbar && Object.hasOwn(props.avoidtaskbar, 'value')) {
    settings.avoidTaskbar = Boolean(props.avoidtaskbar.value);
  }
  renderHud();
  syncAudio();
  evaluateScene();
}

// Wire Wallpaper Engine host listener & replay early queue
const queued = Array.isArray(window.__weQueue) ? window.__weQueue.slice() : [];
window.wallpaperPropertyListener = {
  applyUserProperties: applyWallpaperProps,
  setPaused: (p) => setHostPaused(p),
};
for (const [kind, payload] of queued) {
  if (kind === 'user') applyWallpaperProps(payload);
  if (kind === 'paused') setHostPaused(payload);
}
document.addEventListener('visibilitychange', () => syncEffectivePaused());

// Wire interactive controls
$('petHotspot').addEventListener('click', (e) => triggerPat(e.clientX, e.clientY));
$('patBtn').addEventListener('click', (e) => triggerPat(e.clientX, e.clientY));
$('feedBtn').addEventListener('click', (e) => triggerFeed(e.clientX, e.clientY));

$('sceneToggleBtn').addEventListener('click', () => {
  const menu = $('sceneMenu');
  menu.hidden = !menu.hidden;
  $('actionDock').classList.toggle('pinned', !menu.hidden);
});

for (const chip of document.querySelectorAll('.scene-chip')) {
  chip.addEventListener('click', () => {
    const target = chip.dataset.scene || 'auto';
    settings.manualScene = target;
    sceneOverride = null;
    clearTimeout(overrideTimer);
    persistLocalPrefs();
    $('sceneMenu').hidden = true;
    $('actionDock').classList.remove('pinned');
    renderHud();
    evaluateScene();
  });
}

$('audioToggleBtn').addEventListener('click', () => {
  settings.ambientAudio = !settings.ambientAudio;
  persistLocalPrefs();
  renderHud();
  syncAudio();
});

document.addEventListener('pointerdown', (e) => {
  syncAudio();
  if (!$('sceneMenu').hidden && !$('actionDock').contains(e.target)) {
    $('sceneMenu').hidden = true;
    $('actionDock').classList.remove('pinned');
  }
});

// Boot initial state
renderHud();
evaluateScene();
syncAudio();
if (settings.xiaoxiLink && TOKEN) schedulePoll(250);
