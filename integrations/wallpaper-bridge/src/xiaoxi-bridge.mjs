// Loopback-only bidirectional bridge between the Wallpaper Engine frontend and
// XiaoXi's local dashboard server (http://127.0.0.1:3018).

export const DEFAULT_ENDPOINT = 'http://127.0.0.1:3018';
const POLL_MIN_MS = 3000;
const POLL_MAX_MS = 60000;
const OFFLINE_BACKOFF_MS = 12000;
const REQUEST_TIMEOUT_MS = 3500;

export function isLoopbackEndpoint(raw) {
  try {
    const u = new URL(String(raw || '').trim());
    if (u.protocol !== 'http:') return false;
    return u.hostname === '127.0.0.1' || u.hostname === 'localhost';
  } catch {
    return false;
  }
}

export function normalizeEndpoint(raw) {
  const s = String(raw || '').trim().replace(/\/+$/, '');
  return isLoopbackEndpoint(s) ? s : DEFAULT_ENDPOINT;
}

export function mapTransitionToInteract(reason, snapshot, extra = {}) {
  switch (reason) {
    case 'touch.head.release':
    case 'emotion.comforted':
    case 'emotion.reassured':
    case 'study.reassured':
      return { kind: 'pat' };
    case 'touch.cheek.release':
    case 'emotion.cry':
      return {
        kind: 'pinch',
        count: Math.max(1, Number(snapshot?.pinchCount) || 1),
        side: extra.side === 'right' ? 'right' : 'left',
      };
    case 'emotion.hug':
      return { kind: 'hug' };
    case 'meal.start':
      return { kind: 'feed' };
    case 'study.start':
      return {
        kind: 'study_start',
        minutes: Math.max(1, Math.round((Number(snapshot?.studyCycleMs) || 600000) / 60000)),
      };
    case 'study.attention':
      return { kind: 'study_tired' };
    case 'study.rest':
      return { kind: 'study_end' };
    default:
      return null;
  }
}

export class XiaoXiBridge {
  constructor({
    endpoint = DEFAULT_ENDPOINT,
    token = '',
    fetchImpl = (...args) => globalThis.fetch(...args),
    onState = () => {},
    onEvent = () => {},
    onWhisper = () => {},
    onStatus = () => {},
    onAck = () => {},
  } = {}) {
    this.endpoint = normalizeEndpoint(endpoint);
    this.token = String(token || '').trim();
    this.fetchImpl = fetchImpl;
    this.onState = onState;
    this.onEvent = onEvent;
    this.onWhisper = onWhisper;
    this.onStatus = onStatus;
    this.onAck = onAck;

    this.enabled = true;
    this.paused = false;
    this.intervalMs = 5000;
    this.connected = false;
    this.lastError = '';
    this.state = null;
    this.inFlight = false;
    this.timer = null;
    this.seenEventIds = new Set();
    this.primedEvents = false;
    this.lastWhisperId = '';
  }

  configure({ enabled, endpoint, token, intervalSec } = {}) {
    if (typeof enabled === 'boolean') this.enabled = enabled;
    if (endpoint !== undefined) this.endpoint = normalizeEndpoint(endpoint);
    if (token !== undefined && String(token).trim()) this.token = String(token).trim();
    if (Number.isFinite(Number(intervalSec))) {
      this.intervalMs = Math.min(POLL_MAX_MS, Math.max(POLL_MIN_MS, Number(intervalSec) * 1000));
    }
    if (!this.enabled) {
      this.stopTimer();
      this.setConnected(false, 'disabled');
      this.state = null;
      return;
    }
    if (!this.paused && !this.timer) this.schedule(300);
  }

  setPaused(paused) {
    this.paused = !!paused;
    if (this.paused) {
      this.stopTimer();
    } else if (this.enabled) {
      this.schedule(400);
    }
  }

  start() {
    if (!this.enabled || this.paused) return;
    this.schedule(250);
  }

  stopTimer() {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }

  schedule(delayMs) {
    this.stopTimer();
    if (!this.enabled || this.paused) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.poll();
    }, delayMs);
  }

  setConnected(next, reason = '') {
    if (this.connected === next && this.lastError === reason) return;
    const changed = this.connected !== next;
    this.connected = next;
    this.lastError = reason;
    if (changed) this.onStatus({ connected: next, reason });
  }

  headers(withJson = false) {
    const h = {};
    if (this.token) h['X-XiaoXi-Wallpaper-Token'] = this.token;
    if (withJson) h['Content-Type'] = 'application/json';
    return h;
  }

  async request(path, options = {}) {
    if (!this.enabled || !this.token || !isLoopbackEndpoint(this.endpoint)) return null;
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    const timeout = ctrl ? setTimeout(() => ctrl.abort(), REQUEST_TIMEOUT_MS) : null;
    try {
      const resp = await this.fetchImpl(`${this.endpoint}${path}`, {
        ...options,
        signal: ctrl?.signal,
        cache: 'no-store',
      });
      if (!resp || !resp.ok) {
        const code = resp ? resp.status : 0;
        throw new Error(`HTTP ${code}`);
      }
      return await resp.json();
    } finally {
      if (timeout !== null) clearTimeout(timeout);
    }
  }

  async poll() {
    if (!this.enabled || this.paused || this.inFlight) return null;
    if (!this.token) {
      this.setConnected(false, 'missing_token');
      return null;
    }
    this.inFlight = true;
    try {
      const data = await this.request('/api/wallpaper/state', {
        method: 'GET',
        headers: this.headers(false),
      });
      if (!data || !data.ok) throw new Error('invalid_payload');
      this.state = data;
      this.setConnected(true, '');
      this.ingestEvents(data);
      this.onState(data);
      return data;
    } catch (err) {
      this.setConnected(false, String(err?.message || 'offline'));
      return null;
    } finally {
      this.inFlight = false;
      if (this.enabled && !this.paused) {
        this.schedule(this.connected ? this.intervalMs : OFFLINE_BACKOFF_MS);
      }
    }
  }

  ingestEvents(data) {
    const events = Array.isArray(data.events) ? data.events : [];
    if (!this.primedEvents) {
      // On first sync, emit only the latest 2 events so the console starts alive without flooding.
      const tail = events.slice(-2);
      for (const ev of events) {
        if (ev?.id) this.seenEventIds.add(ev.id);
      }
      for (const ev of tail) this.onEvent(ev);
      if (data.latestWhisper?.id) this.lastWhisperId = data.latestWhisper.id;
      this.primedEvents = true;
      return;
    }
    for (const ev of events) {
      if (!ev?.id || this.seenEventIds.has(ev.id)) continue;
      this.seenEventIds.add(ev.id);
      if (this.seenEventIds.size > 120) {
        const first = this.seenEventIds.values().next().value;
        this.seenEventIds.delete(first);
      }
      this.onEvent(ev);
    }
    const w = data.latestWhisper;
    if (w?.id && w.id !== this.lastWhisperId && w.text) {
      this.lastWhisperId = w.id;
      this.onWhisper(w);
    }
  }

  async sendInteract(payload) {
    if (!this.enabled || !this.token || !payload || !payload.kind) return null;
    try {
      const data = await this.request('/api/wallpaper/interact', {
        method: 'POST',
        headers: this.headers(true),
        body: JSON.stringify(payload),
      });
      if (data?.ok) {
        this.setConnected(true, '');
        this.onAck(payload, data);
        // Refresh state quickly so Energy/Emotion HUD updates right away.
        if (!this.paused) this.schedule(350);
      }
      return data;
    } catch (err) {
      this.setConnected(false, String(err?.message || 'offline'));
      return null;
    }
  }

  get snapshot() {
    return {
      enabled: this.enabled,
      connected: this.connected,
      endpoint: this.endpoint,
      hasToken: !!this.token,
      lastError: this.lastError,
      state: this.state,
    };
  }
}
