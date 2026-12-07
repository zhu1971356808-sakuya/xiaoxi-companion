// Pure state -> scene router for XiaoXi's 2K Daily Life ("落雨无声") Wallpaper.

export const SCENES = Object.freeze({
  coding: {
    id: 'coding',
    file: 'assets/scenes/coding.webm',
    label: '敲代码冲浪',
    hotspot: { left: 64, top: 14, width: 22, height: 42 },
  },
  eating: {
    id: 'eating',
    file: 'assets/scenes/eating.webm',
    label: '捧碗干白饭',
    hotspot: { left: 37, top: 18, width: 26, height: 44 },
  },
  sleeping: {
    id: 'sleeping',
    file: 'assets/scenes/sleeping.webm',
    label: '抱鲸鱼睡觉',
    hotspot: { left: 8, top: 24, width: 26, height: 28 },
  },
  staring: {
    id: 'staring',
    file: 'assets/scenes/staring.webm',
    label: '望窗晃尾巴',
    hotspot: { left: 39, top: 38, width: 22, height: 36 },
  },
  peeking: {
    id: 'peeking',
    file: 'assets/scenes/peeking.webm',
    label: '贴屏打招呼',
    hotspot: { left: 22, top: 12, width: 56, height: 78 },
  },
  full: {
    id: 'full',
    file: 'assets/scenes/full.webm',
    label: '原版完整循环',
    hotspot: { left: 24, top: 18, width: 52, height: 58 },
  },
});

const ACTIVE_EVENT_RE = /(github|bili|game|lurk|study|chat|reply|draw|code|sandbox|phone|qzone)/i;
const MEAL_EVENT_RE = /(meal|feed|rice|boost)/i;

export function isLoopbackEndpoint(raw) {
  try {
    const u = new URL(String(raw || '').trim());
    return u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost');
  } catch {
    return false;
  }
}

export function chooseAutoScene(liveState, nowSec = Math.floor(Date.now() / 1000)) {
  if (!liveState || !liveState.ok) return 'staring';

  const vitals = liveState.vitals || {};
  const emo = liveState.emotion || {};
  const bot = liveState.bot || {};
  const events = Array.isArray(liveState.events) ? liveState.events : [];
  const latestEv = events.length ? events[events.length - 1] : null;
  const evAgeSec = latestEv && latestEv.ts ? Math.max(0, nowSec - Number(latestEv.ts)) : Infinity;

  const primary = String(emo.primaryKind || 'calm').toLowerCase();
  const intensity = Number(emo.intensity || 0);
  const missingMaster = Number(emo.missingMaster || 0);

  // 1. Sleeping / groggy always takes priority
  if (vitals.isAsleep || (primary === 'groggy' && intensity >= 0.35)) {
    return 'sleeping';
  }

  // 2. Eating / craving white rice
  if (
    (primary === 'craving' && intensity >= 0.30) ||
    (latestEv && evAgeSec <= 8 * 60 && MEAL_EVENT_RE.test(String(latestEv.kind || '')))
  ) {
    return 'eating';
  }

  // 3. Shy / touched / warm / wants reconciliation / missing master -> peek & wave!
  if (
    (['shy', 'touched', 'warm', 'reconcile_want'].includes(primary) && intensity >= 0.36) ||
    missingMaster >= 0.65
  ) {
    return 'peeking';
  }

  // 4. Sad / annoyed / upset -> calm staring out the starry window
  if (['upset', 'annoyed', 'angry', 'down'].includes(primary) && intensity >= 0.30) {
    return 'staring';
  }

  // 5. Active computer/QQ/browsing/happy energy -> coding at her gaming chair
  const qqPhase = String(bot.qqPhase || 'idle').toLowerCase();
  const busyPhase = qqPhase !== 'idle' && qqPhase !== 'sleeping';
  const recentActive = latestEv && evAgeSec <= 15 * 60 && ACTIVE_EVENT_RE.test(String(latestEv.kind || ''));
  if (busyPhase || recentActive || (['happy', 'proud', 'amused'].includes(primary) && intensity >= 0.32)) {
    return 'coding';
  }

  // 6. Calm default: peaceful window staring
  return 'staring';
}

export function resolveTargetScene({
  playMode = 'smart',
  manualScene = 'auto',
  override = null,
  liveState = null,
  nowMs = Date.now(),
} = {}) {
  if (override && override.scene && SCENES[override.scene] && nowMs < Number(override.until || 0)) {
    return { scene: override.scene, reason: override.reason || 'interact' };
  }
  if (manualScene && manualScene !== 'auto' && SCENES[manualScene]) {
    return { scene: manualScene, reason: 'manual' };
  }
  if (playMode === 'full') {
    return { scene: 'full', reason: 'full' };
  }
  return { scene: chooseAutoScene(liveState, Math.floor(nowMs / 1000)), reason: 'auto' };
}
