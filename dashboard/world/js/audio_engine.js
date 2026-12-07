/**
 * Procedural Dynamic BGM & Web Audio Ambience Engine
 * - Smoothly crossfades between code-composed bgm_dawn.ogg / bgm_dusk.ogg / bgm_night.ogg
 * - Synthesizes real-time filtered rain, gentle ocean surf, crystalline portal chimes & soft footsteps
 */
export class WorldAudioEngine {
  constructor() {
    this.enabled = false;
    this.ctx = null;
    this.masterGain = null;
    this.tracks = {};
    this.currentPeriod = 'night';
    this.weather = 'meteor_leaves';
    this.rainGain = null;
    this.seaGain = null;
    this.inited = false;
  }

  async enable(on) {
    this.enabled = !!on;
    if (!this.enabled) {
      if (this.masterGain && this.ctx) {
        this.masterGain.gain.setTargetAtTime(0.0, this.ctx.currentTime, 0.25);
      }
      return false;
    }
    if (!this.inited) {
      await this._init();
    }
    if (this.ctx && this.ctx.state === 'suspended') {
      await this.ctx.resume().catch(() => {});
    }
    if (this.masterGain && this.ctx) {
      this.masterGain.gain.setTargetAtTime(0.55, this.ctx.currentTime, 0.35);
    }
    this.setPeriod(this.currentPeriod);
    this.setWeather(this.weather);
    return true;
  }

  async _init() {
    this.inited = true;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    this.ctx = new AudioCtx();
    this.masterGain = this.ctx.createGain();
    this.masterGain.gain.value = 0.0;
    this.masterGain.connect(this.ctx.destination);

    // Load 3 procedural stereo .ogg BGM tracks as HTMLAudioElements routed through WebAudio for silky crossfades
    for (const p of ['dawn', 'dusk', 'night']) {
      const el = new Audio(`/world/assets/audio/bgm_${p}.ogg`);
      el.loop = true;
      el.crossOrigin = 'anonymous';
      const src = this.ctx.createMediaElementSource(el);
      const gain = this.ctx.createGain();
      gain.gain.value = 0.0;
      src.connect(gain).connect(this.masterGain);
      this.tracks[p] = { el, gain };
    }

    // Real-time filtered pink-noise rain & ocean ambience
    const noiseLen = this.ctx.sampleRate * 3;
    const noiseBuf = this.ctx.createBuffer(2, noiseLen, this.ctx.sampleRate);
    for (let ch = 0; ch < 2; ch++) {
      const data = noiseBuf.getChannelData(ch);
      let b0 = 0, b1 = 0, b2 = 0;
      for (let i = 0; i < noiseLen; i++) {
        const w = Math.random() * 2 - 1;
        b0 = 0.997 * b0 + w * 0.029;
        b1 = 0.985 * b1 + w * 0.032;
        b2 = 0.950 * b2 + w * 0.048;
        data[i] = (b0 + b1 + b2 + w * 0.02) * 0.35;
      }
    }
    // Rain channel (bandpass high drizzle)
    const rainSrc = this.ctx.createBufferSource();
    rainSrc.buffer = noiseBuf;
    rainSrc.loop = true;
    const rainFilter = this.ctx.createBiquadFilter();
    rainFilter.type = 'bandpass';
    rainFilter.frequency.value = 1850;
    rainFilter.Q.value = 0.65;
    this.rainGain = this.ctx.createGain();
    this.rainGain.gain.value = 0.0;
    rainSrc.connect(rainFilter).connect(this.rainGain).connect(this.masterGain);
    rainSrc.start();

    // Soft ocean waves channel (lowpass surf)
    const seaSrc = this.ctx.createBufferSource();
    seaSrc.buffer = noiseBuf;
    seaSrc.loop = true;
    const seaFilter = this.ctx.createBiquadFilter();
    seaFilter.type = 'lowpass';
    seaFilter.frequency.value = 340;
    this.seaGain = this.ctx.createGain();
    this.seaGain.gain.value = 0.08;
    seaSrc.connect(seaFilter).connect(this.seaGain).connect(this.masterGain);
    seaSrc.start();
  }

  setPeriod(period) {
    const p = ['dawn', 'dusk', 'night'].includes(period) ? period : 'night';
    this.currentPeriod = p;
    if (!this.enabled || !this.ctx) return;
    const now = this.ctx.currentTime;
    for (const [k, tr] of Object.entries(this.tracks)) {
      if (k === p) {
        if (tr.el.paused) tr.el.play().catch(() => {});
        tr.gain.gain.setTargetAtTime(0.85, now, 0.9);
      } else {
        tr.gain.gain.setTargetAtTime(0.0, now, 0.9);
      }
    }
  }

  setWeather(weather) {
    this.weather = weather;
    if (!this.enabled || !this.ctx || !this.rainGain) return;
    const targetRain = weather === 'rain_puddles' ? 0.32 : (weather === 'snow_heavy' ? 0.06 : 0.0);
    this.rainGain.gain.setTargetAtTime(targetRain, this.ctx.currentTime, 0.6);
  }

  setOceanProximity(factor01) {
    if (!this.enabled || !this.ctx || !this.seaGain) return;
    const g = 0.06 + Math.max(0, Math.min(1, factor01)) * 0.24;
    this.seaGain.gain.setTargetAtTime(g, this.ctx.currentTime, 0.4);
  }

  playChime(kind = 'warp') {
    if (!this.enabled || !this.ctx || !this.masterGain) return;
    const now = this.ctx.currentTime;
    const notes = kind === 'door' ? [523.25, 659.25, 783.99] : [659.25, 987.77];
    notes.forEach((freq, idx) => {
      const osc = this.ctx.createOscillator();
      const g = this.ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(freq, now + idx * 0.075);
      g.gain.setValueAtTime(0.0001, now + idx * 0.075);
      g.gain.exponentialRampToValueAtTime(0.12, now + idx * 0.075 + 0.015);
      g.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.075 + 0.65);
      osc.connect(g).connect(this.masterGain);
      osc.start(now + idx * 0.075);
      osc.stop(now + idx * 0.075 + 0.7);
    });
  }
}
