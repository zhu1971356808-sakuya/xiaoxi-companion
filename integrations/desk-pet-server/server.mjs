// 小汐（大肥鱼）桌宠服务：
// 1. 复用 Coopanion --pet-host 透明置顶引擎（端口 17895，独立 host-profile，与哈基米 17893 / 缇娅 17894 100% 隔离）；
// 2. 原生支持三形态热切：wardrobe-whale（60fps骨骼换装+大盆白饭/铁盆+爬窗沿）、shenshen-actions（105动作高清库）、deepseek-q（5套皮肤Q版）；
// 3. 接通原生 /dress 换装页、滚轮衣柜（Look Wheel）与桌面直接打字/贴图聊天（直连小汐主脑与 dsh-soul）；
// 4. 双源状态联动：内心小剧场嘀咕飘气泡显示内容、QQ 发消息仅提示「正在发 QQ」、真睡眠同步 Zzz、干饭/投喂触发大盆白饭彩蛋。
import { createServer, request as httpRequest } from 'node:http';
import { createRequire } from 'node:module';
import { spawn } from 'node:child_process';
import {
  existsSync,
  readFileSync,
  writeFileSync,
  renameSync,
  mkdirSync,
  openSync,
  readSync,
  closeSync,
  statSync,
  unlinkSync,
  readdirSync,
} from 'node:fs';
import { readFile, stat as statAsync } from 'node:fs/promises';
import { homedir } from 'node:os';
import { dirname, extname, join, normalize, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createShenshenManager } from './shenshen_manager.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const CONFIG = JSON.parse(readFileSync(join(HERE, 'config.json'), 'utf8'));
const PORT = Number(CONFIG.port || 17895);
const RUNTIME_DIR = CONFIG.petRuntimeDir || join(HERE, '..', 'desk-pet-runtime');
const HOST_CTRL_PORT = Number(CONFIG.hostControlPort || 17899);
const WEB_DIR = join(RUNTIME_DIR, 'web');
const PACKS_DIR = join(HERE, 'pack');
const QQ_DIR = CONFIG.qqBridgeDir;
const QQ_STATUS = join(QQ_DIR, 'qq_status.json');
const MEMES_DIR = join(QQ_DIR, 'memes');
const MEMORY_HOME = CONFIG.memoryHome || join(homedir(), '.xiaoxi-memory');
const LIFE_STATE_FILE = join(MEMORY_HOME, 'life_state.json');
const SELF_PREFS_FILE = join(MEMORY_HOME, 'self_prefs.json');
const PET_SENSE_FILE = join(MEMORY_HOME, 'pet_sense.json');
const DASHBOARD_URL = String(CONFIG.dashboardUrl || 'http://127.0.0.1:3018').replace(/\/+$/, '');
const CLI_BRAIN = join(homedir(), '.gemini', 'antigravity-cli', 'brain');
const DATA_DIR = join(HERE, 'data');
const STATE_FILE = join(DATA_DIR, 'state.json');
const LOOKS_FILE = join(DATA_DIR, 'looks.json');
const LOG_FILE = join(DATA_DIR, 'server.log');
mkdirSync(DATA_DIR, { recursive: true });

const require = createRequire(join(RUNTIME_DIR, 'package.json'));
const { WebSocketServer } = require('ws');

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    writeFileSync(LOG_FILE, line, { flag: 'a' });
  } catch {
    /* ignore */
  }
}

const shenshenMgr = createShenshenManager({
  packDir: join(PACKS_DIR, 'shenshen-actions'),
  libraryDir: join(DATA_DIR, 'shenshen-library'),
  catalogPath: join(DATA_DIR, 'shenshen-catalog.json'),
  log,
});

// ---------- persisted state & looks ----------
const DEFAULT_FIGURE_SCALES = {
  'wardrobe-whale': 1.85,
  'shenshen-actions': 1.15,
  'deepseek-q': 1.1,
  ...(CONFIG.figureScales || {}),
};

let state = {
  startX: 0.58,
  startY: null,
  skin: CONFIG.defaultSkin || {
    figure: 'wardrobe-whale',
    scheme: 'deepseek-knit-knit-sweater-sweater-beret-inherit-inherit-inherit-back',
  },
  scale: Number(CONFIG.scale ?? 1.85),
  figureScales: { ...DEFAULT_FIGURE_SCALES },
  roam: CONFIG.roam || 'calm',
  sound: CONFIG.sound ?? true,
  theme: 'dark',
  mindBubbleEnabled: CONFIG.mindBubbleEnabled ?? true,
  sisterAwarenessEnabled: CONFIG.sisterAwarenessEnabled ?? true,
  dressLocked: false,
  lastAutoDressAt: 0,
  lastAutoActAt: 0,
};
try {
  const saved = JSON.parse(readFileSync(STATE_FILE, 'utf8'));
  state = {
    ...state,
    ...saved,
    skin: { ...state.skin, ...(saved.skin || {}) },
    figureScales: { ...DEFAULT_FIGURE_SCALES, ...(saved.figureScales || {}) },
  };
} catch {
  /* first run */
}
function writeJsonAtomic(filePath, obj) {
  const payload = JSON.stringify(obj, null, 2);
  const tmp = `${filePath}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2, 8)}.tmp`;
  try {
    writeFileSync(tmp, payload, 'utf8');
    let renamed = false;
    for (let i = 0; i < 4; i++) {
      try {
        renameSync(tmp, filePath);
        renamed = true;
        break;
      } catch (e) {
        if (i === 3) throw e;
      }
    }
    if (!renamed) throw new Error('rename failed');
  } catch (e) {
    try { unlinkSync(tmp); } catch { /* ignore */ }
    log(`writeJsonAtomic failed (${filePath}): ${e?.message || e}`);
  }
}

const saveState = () => {
  writeJsonAtomic(STATE_FILE, state);
};

const DEFAULT_LOOKS = [
  {
    id: 'look-xiaoxi-knit',
    name: '针织贝雷帽',
    skin: { figure: 'wardrobe-whale', scheme: 'deepseek-knit-knit-sweater-sweater-beret-inherit-inherit-inherit-back' },
  },
  {
    id: 'look-xiaoxi-maid',
    name: '经典女仆装',
    skin: { figure: 'wardrobe-whale', scheme: 'deepseek-maid-inherit-inherit-inherit-inherit-default-long-none-front' },
  },
  {
    id: 'look-xiaoxi-cape',
    name: '冬装斗篷',
    skin: { figure: 'wardrobe-whale', scheme: 'deepseek-cape-inherit-inherit-inherit-inherit-default-long-none-front' },
  },
  {
    id: 'look-xiaoxi-hoodie',
    name: '休闲卫衣',
    skin: { figure: 'wardrobe-whale', scheme: 'deepseek-hoodie-inherit-inherit-inherit-inherit-default-long-none-front' },
  },
  {
    id: 'look-shenshen',
    name: '深深105动作',
    skin: { figure: 'shenshen-actions', scheme: 'teal' },
  },
  {
    id: 'look-q-default',
    name: 'Q版大肥鱼',
    skin: { figure: 'deepseek-q', scheme: 'default' },
  },
];

let looks = DEFAULT_LOOKS;
try {
  const loaded = JSON.parse(readFileSync(LOOKS_FILE, 'utf8'));
  if (Array.isArray(loaded) && loaded.length) looks = loaded;
} catch {
  try {
    writeFileSync(LOOKS_FILE, JSON.stringify(looks, null, 2));
  } catch {
    /* ignore */
  }
}
const saveLooks = () => {
  writeJsonAtomic(LOOKS_FILE, looks);
};

// ---------- figure packs ----------
const PACK_ORDER = ['wardrobe-whale', 'shenshen-actions', 'deepseek-q'];

function validPackIds() {
  const out = [];
  for (const id of PACK_ORDER) {
    if (existsSync(join(PACKS_DIR, id, 'figure.json'))) out.push(id);
  }
  try {
    for (const ent of readdirSync(PACKS_DIR, { withFileTypes: true })) {
      if (ent.isDirectory() && !out.includes(ent.name) && existsSync(join(PACKS_DIR, ent.name, 'figure.json'))) {
        out.push(ent.name);
      }
    }
  } catch {
    /* ignore */
  }
  return out;
}

function packList() {
  const out = [];
  for (const id of validPackIds()) {
    try {
      const m = JSON.parse(readFileSync(join(PACKS_DIR, id, 'figure.json'), 'utf8'));
      out.push({
        id: m.id || id,
        base: `/packs/${id}/`,
        name: m.name || { zh: id, en: id },
        about: m.about || null,
        author: m.author || '',
        thumb: m.thumb ?? null,
        entry: m.entry,
        export: m.export,
        model: m.model ?? null,
        axes: Array.isArray(m.axes) ? m.axes : [],
        presets: Array.isArray(m.presets) ? m.presets : [],
        vocab: Array.isArray(m.vocab) ? m.vocab : [],
        sounds: m.sounds && typeof m.sounds === 'object' ? m.sounds : {},
        can: m.can && typeof m.can === 'object' ? m.can : { walk: true },
        needs: Array.isArray(m.needs) ? m.needs : [],
        moves: Array.isArray(m.moves) ? m.moves : [],
        voice: { pitch: 1.08 },
        effects: { reach: 0 },
        bubble: null,
        removable: false,
      });
    } catch (e) {
      log(`failed to load pack ${id}: ${e?.message}`);
    }
  }
  return out;
}

function activeScale() {
  const fig = state.skin?.figure || 'wardrobe-whale';
  return Number(state.figureScales?.[fig] ?? state.scale ?? 1.6);
}

let currentStatus = null;
let lastMindBubble = { ts: 0, text: '', source: '' };
let lastKnownLife = null;
let petSleepingEnforced = false;

// ---------- Embodied Body Sense & Semantic Wardrobe Engine ----------
const WHALE_AXES = ['scheme', 'set', 'headwear', 'top', 'bottom', 'shoe', 'bangs', 'back', 'style', 'ahoge'];
const DEFAULT_Q_SKIN_LABELS = { default: '经典女仆', hoodie: '休闲卫衣', knit: '居家针织', pajamas: '软萌睡衣', winter: '暖冬外套' };
// 动态读取 pack/deepseek-q/figure.json，使生图工作室同步上桌的新皮肤热插拔自动生效
function getQSkinEntries() {
  const entries = [];
  const seen = new Set();
  try {
    const fj = JSON.parse(readFileSync(join(PACKS_DIR, 'deepseek-q', 'figure.json'), 'utf8'));
    const opts = fj?.axes?.[0]?.options;
    if (Array.isArray(opts)) {
      for (const opt of opts) {
        const id = String(opt?.id || '').trim();
        if (!id || seen.has(id)) continue;
        seen.add(id);
        const label = String(opt?.name?.zh || opt?.name?.en || DEFAULT_Q_SKIN_LABELS[id] || id).trim();
        const aliases = Array.isArray(opt?.aliases) ? opt.aliases.map((x) => String(x || '').trim()).filter(Boolean) : [];
        entries.push({ id, label, aliases, studioOutfit: String(opt?.studioOutfit || '').trim() });
      }
    }
  } catch {
    /* fallback below */
  }
  if (!entries.length) {
    for (const [id, label] of Object.entries(DEFAULT_Q_SKIN_LABELS)) {
      entries.push({ id, label, aliases: [], studioOutfit: '' });
    }
  }
  return entries;
}
function getQSkinLabels() {
  const out = {};
  for (const e of getQSkinEntries()) out[e.id] = e.label;
  return out;
}
function resolveQSkinId(rawKey) {
  const raw = String(rawKey || '').trim();
  const low = raw.toLowerCase();
  if (!raw) return 'default';
  const entries = getQSkinEntries();
  // 1) exact id
  for (const e of entries) {
    if (e.id.toLowerCase() === low) return e.id;
  }
  // 2) exact label / studioOutfit / alias
  for (const e of entries) {
    if (e.label.toLowerCase() === low || (e.studioOutfit && e.studioOutfit.toLowerCase() === low)) return e.id;
    if (e.aliases.some((a) => a.toLowerCase() === low)) return e.id;
  }
  // 3) fuzzy substring match for Chinese outfit names (e.g. 水手服 / 白斗篷 / 船锚)
  if (raw.length >= 2) {
    for (const e of entries) {
      if (e.label.includes(raw) || raw.includes(e.label)) return e.id;
      if (e.aliases.some((a) => a.length >= 2 && (a.includes(raw) || raw.includes(a)))) return e.id;
    }
  }
  // 4) cross-figure whale->Q fallback
  return WHALE_TO_Q_SKIN[low] || 'default';
}
// 跨形态换装自动翻译：当小汐下发第一套衣服名（如 cape/beret/maid）而当前在 Q 版时自动落到对应 Q 版穿搭
const WHALE_TO_Q_SKIN = {
  default: 'default', maid: 'default', shell: 'default', idol: 'default', flower: 'default', lawson: 'default',
  hoodie: 'hoodie', crew: 'hoodie',
  knit: 'knit', sweater: 'knit',
  pajamas: 'pajamas', ghost: 'pajamas',
  winter: 'winter', cape: 'winter', beret: 'winter', autumn: 'winter', christmas: 'winter',
  witch: 'winter', gothicbat: 'winter', yellowplush: 'winter',
};
const Q_NATIVE_ACTIONS = new Set([
  'eat', 'feast', 'drink', 'drawing', 'slack', 'swim', 'running', 'stretch',
  'pout', 'annoyed', 'coaxed', 'forgiven', 'pat', 'proud', 'oops', 'deepthink',
  'bye', 'roll_call', 'happy', 'love', 'shy', 'surprised', 'angry', 'sad',
  'sleepy', 'dizzy', 'wink', 'smug', 'nod', 'shake', 'spin', 'wave', 'bow',
  'dance', 'jump', 'hop', 'walk', 'run', 'stand', 'sleep', 'sit', 'look', 'turn',
]);
const HEAVY_AUTO_ACTS = new Set([
  'windowtop', 'swim', 'swimhold', 'soarauto', 'soarfast', 'feast', 'dance', 'flap',
  'fireworks', 'whale', 'maid-dance', 'otaku-dance', 'swing-dance', 'lion-dance',
]);
let activityStatus = null;

let _whaleSpecCache = null;
function getWhaleSpec() {
  if (_whaleSpecCache) return _whaleSpecCache;
  const spec = {};
  try {
    const fj = JSON.parse(readFileSync(join(PACKS_DIR, 'wardrobe-whale', 'figure.json'), 'utf8'));
    for (const ax of fj.axes || []) {
      const map = {};
      for (const opt of ax.options || []) {
        map[opt.id] = opt.name?.zh || opt.id;
      }
      spec[ax.id] = map;
    }
  } catch {
    /* ignore */
  }
  _whaleSpecCache = spec;
  return spec;
}

function parseWhaleScheme(schemeStr) {
  const parts = String(schemeStr || '').split('-');
  const defaults = ['deepseek', 'maid', 'inherit', 'inherit', 'inherit', 'inherit', 'inherit', 'inherit', 'inherit', 'back'];
  const out = {};
  for (let i = 0; i < WHALE_AXES.length; i++) {
    out[WHALE_AXES[i]] = parts[i] || defaults[i];
  }
  return out;
}

function describeCurrentOutfit() {
  const fig = state.skin?.figure || 'wardrobe-whale';
  const sc = String(state.skin?.scheme || '');
  if (fig === 'shenshen-actions') {
    const ss = shenshenMgr.getCatalogState(false);
    return `深深105动作表演版（已启${ss.enabledCount}段动作）`;
  }
  if (fig === 'deepseek-q') {
    const qLabels = getQSkinLabels();
    return `Q版大肥鱼 · ${qLabels[sc] || '经典女仆'}`;
  }
  const spec = getWhaleSpec();
  const p = parseWhaleScheme(sc);
  const label = (ax, id) => (spec[ax] && spec[ax][id]) || id;
  const bits = [];
  if (p.set && p.set !== 'none') bits.push(label('set', p.set));
  else if (p.top && p.top !== 'inherit' && p.top !== 'off') bits.push(label('top', p.top));
  if (p.headwear && p.headwear !== 'inherit' && p.headwear !== 'off' && p.headwear !== p.set) {
    bits.push(label('headwear', p.headwear));
  }
  if (p.style && p.style !== 'inherit' && p.style !== 'none') bits.push(label('style', p.style));
  if (p.ahoge && p.ahoge !== 'back' && p.ahoge !== 'front' && p.ahoge !== 'off') {
    bits.push(`${label('ahoge', p.ahoge)}呆毛`);
  }
  if (p.scheme && p.scheme !== 'deepseek') bits.push(`${label('scheme', p.scheme)}配色`);
  return bits.length ? bits.join('·') : '经典女仆装';
}

function buildSemanticDress(patch = {}) {
  const actor = String(patch.actor || 'xiaoxi').toLowerCase();
  const force = Boolean(patch.force);
  const now = Date.now();

  if (actor === 'auto') {
    if (state.dressLocked) {
      return { ok: false, blocked: 'locked', message: '老大已锁定当前穿搭，暂不自动换装' };
    }
    if (!force && now - Number(state.lastAutoDressAt || 0) < 2 * 3600 * 1000) {
      const remMin = Math.ceil((2 * 3600 * 1000 - (now - Number(state.lastAutoDressAt || 0))) / 60000);
      return { ok: false, blocked: 'cooldown', message: `自主换装冷静期中（还剩 ${remMin} 分钟）` };
    }
  } else if (actor === 'xiaoxi' && state.dressLocked && !force) {
    return { ok: false, blocked: 'locked', message: '老大锁定了当前穿搭，先不自己换掉啦' };
  }

  let targetFig = patch.figure && validPackIds().includes(String(patch.figure)) ? String(patch.figure) : (state.skin?.figure || 'wardrobe-whale');
  let nextScheme = state.skin?.scheme || '';

  if (targetFig === 'deepseek-q') {
    const rawKey = String(patch.set || patch.scheme || nextScheme || 'default').trim();
    nextScheme = resolveQSkinId(rawKey);
  } else if (targetFig === 'shenshen-actions') {
    // 若未切形态且在深深版下收到换装指令，演一段换装试色/旋转展示动画，不破坏当前形态
    if (!patch.figure && state.skin?.figure === 'shenshen-actions' && (patch.set || patch.headwear || patch.ahoge)) {
      const showAct = shenshenMgr.pickPreferredAction(['try-outfit', 'spin-show', 'mirror'], ['daily', 'core']);
      if (showAct) sendPet({ t: 'act', actions: [showAct] });
      return { ok: true, skin: state.skin, scale: activeScale(), outfitSummary: describeCurrentOutfit(), note: '深深版不支持分部位换装，已触发试装展示动作' };
    }
    nextScheme = 'teal';
  } else {
    // wardrobe-whale 10-axis builder
    const spec = getWhaleSpec();
    const cur = parseWhaleScheme(targetFig === state.skin?.figure ? state.skin.scheme : CONFIG.defaultSkin?.scheme);
    if (patch.set && spec.set && spec.set[patch.set]) {
      cur.set = patch.set;
      // Reset slot overrides to inherit so one-piece sets (idol/witch/autumn/flower) never break
      cur.headwear = 'inherit';
      cur.top = 'inherit';
      cur.bottom = 'inherit';
      cur.shoe = 'inherit';
    }
    for (const ax of ['scheme', 'headwear', 'top', 'bottom', 'shoe', 'bangs', 'back', 'style', 'ahoge']) {
      const val = patch[ax];
      if (typeof val === 'string' && val && spec[ax] && spec[ax][val]) {
        cur[ax] = val;
      }
    }
    nextScheme = WHALE_AXES.map((ax) => cur[ax]).join('-');
  }

  const resSkin = applySkin({ figure: targetFig, scheme: nextScheme });
  if (actor === 'auto') {
    state.lastAutoDressAt = now;
    saveState();
  }
  const outfitSummary = describeCurrentOutfit();
  recordBodyEvent('dress', `${actor === 'master' ? '老大帮忙' : '自己'}换上了「${outfitSummary}」${patch.reason ? `（${clip(patch.reason, 28)}）` : ''}`);
  if (patch.announce !== false && pet && pet.readyState === 1 && !isLifeAsleep(lastKnownLife)) {
    const msg = patch.announceText || `👗 换上「${outfitSummary}」啦`;
    sendPet({ t: 'say', id: `dress-${Date.now()}`, beats: [{ text: clip(msg, 60), actions: ['spin', 'happy'] }] });
  }
  flushPetSense(true);
  return { ok: true, ...resSkin, outfitSummary };
}

const bodyEvents = [];
let latestTactileStimulus = null;
let _senseFlushTimer = null;

function formatBodyEventText(kind, count, extra = '') {
  if (extra) return extra;
  const times = count > 1 ? `连续 ${count} 次` : '';
  if (kind === 'pet') return `被老大${times}摸了头`;
  if (kind === 'poke') return `被老大${times}戳了一下`;
  if (kind === 'grab') return `被老大${times}拎了起来`;
  if (kind === 'throw') return `被老大${times}拎起来甩飞了`;
  if (kind === 'crash') return `被老大甩出去摔晕了`;
  if (kind === 'drop') return `被老大放回了桌面`;
  return `触发体感 ${kind}`;
}

function recordBodyEvent(kind, customText = '') {
  const now = Date.now();
  const tStr = new Date(now).toTimeString().slice(0, 8);
  const last = bodyEvents[bodyEvents.length - 1];
  // 15 秒聚合防抖，防止连摸 20 下刷屏
  if (!customText && last && last.kind === kind && now - last.ts <= 15000) {
    last.count = (last.count || 1) + 1;
    last.ts = now;
    last.time = tStr;
    last.text = formatBodyEventText(kind, last.count);
  } else {
    bodyEvents.push({
      id: `be_${now}_${Math.floor(Math.random() * 999)}`,
      ts: now,
      time: tStr,
      kind,
      count: 1,
      text: formatBodyEventText(kind, 1, customText),
    });
    if (bodyEvents.length > 8) bodyEvents.splice(0, bodyEvents.length - 8);
  }
  // 突发剧烈体感（被甩飞/摔晕，或连续狂摸 >= 4 次）可生成一条一次性刺激供小脑吐槽
  const cur = bodyEvents[bodyEvents.length - 1];
  if (kind === 'throw' || kind === 'crash' || (kind === 'pet' && cur.count === 4)) {
    latestTactileStimulus = {
      id: cur.id,
      ts: Math.floor(now / 1000),
      kind,
      count: cur.count,
      summary: cur.text,
    };
  }
  flushPetSense(false);
}

function getFormCapabilities(fig) {
  if (fig === 'shenshen-actions') {
    const enabled = shenshenMgr.getEnabledSet();
    const featured = [
      'cheer-wave', 'cheer-hop', 'tickle-giggle', 'shy-startle', 'tsun-pout',
      'eat-rice', 'eat-token', 'eat-dumplings', 'hotpot', 'snack-big',
      'maid-dance', 'otaku-dance', 'swing-dance', 'hum', 'violin',
      'whale', 'whale-tail', 'bubbles', 'flowers', 'fireworks',
      'swing', 'pet-cat', 'rubik', 'write-code', 'work-thinking', 'big-stretch', 'nap',
    ].filter((id) => enabled.has(id));
    return {
      actions: featured.length ? featured : [...enabled].slice(0, 20),
      outfits: [],
    };
  }
  if (fig === 'deepseek-q') {
    return {
      actions: ['feast', 'eat', 'drink', 'drawing', 'slack', 'swim', 'running', 'pout', 'annoyed', 'coaxed', 'forgiven', 'pat', 'proud', 'happy', 'stretch', 'bye'],
      outfits: getQSkinEntries().map((e) => `${e.id}(${e.label})`),
    };
  }
  return {
    actions: ['dance', 'flap', 'windowtop', 'feast', 'eat', 'take', 'kick', 'wear', 'stow', 'pout', 'happy', 'love'],
    outfits: ['cape(冬装)', 'knit(针织)', 'maid(女仆)', 'hoodie(卫衣)', 'idol(偶像)', 'beret(贝雷帽大衣)', 'autumn(拾秋)', 'shell(贝壳裙)'],
  };
}

function getBodySensePayload() {
  const fig = state.skin?.figure || 'wardrobe-whale';
  const x = Number(state.startX ?? 0.58);
  const posLabel = x < 0.33 ? '屏幕左侧' : x > 0.67 ? '屏幕右侧' : '屏幕中下';
  const perched = typeof state.startY === 'number' && state.startY < 0.72;
  const asleepNow = isLifeAsleep(lastKnownLife);
  const posture = asleepNow ? '趴着睡觉Zzz' : (perched ? '蹲在窗口顶沿看屏幕' : `${posLabel}${state.roam === 'off' ? '安静待着' : '溜达'}`);
  const caps = getFormCapabilities(fig);
  return {
    updatedAt: Math.floor(Date.now() / 1000),
    connected: Boolean(pet && pet.readyState === 1),
    figure: fig,
    scheme: state.skin?.scheme || '',
    outfitSummary: describeCurrentOutfit(),
    dressLocked: Boolean(state.dressLocked),
    roam: asleepNow ? 'off' : state.roam,
    asleep: asleepNow,
    perched,
    posture,
    availableActions: caps.actions,
    availableOutfits: caps.outfits,
    recentEvents: bodyEvents.slice(-5),
    latestTactileStimulus,
    lastAutoDressAt: Number(state.lastAutoDressAt || 0),
    lastAutoActAt: Number(state.lastAutoActAt || 0),
  };
}

function flushPetSense(immediate = false) {
  const writeNow = () => {
    _senseFlushTimer = null;
    try {
      const payload = getBodySensePayload();
      writeJsonAtomic(PET_SENSE_FILE, payload);
      // Clean up any legacy fixed .tmp file left from older builds
      const legacyTmp = `${PET_SENSE_FILE}.tmp`;
      if (existsSync(legacyTmp)) {
        try { unlinkSync(legacyTmp); } catch { /* ignore */ }
      }
    } catch (e) {
      log(`flushPetSense err: ${e?.message || e}`);
    }
  };
  if (immediate) {
    if (_senseFlushTimer) { clearTimeout(_senseFlushTimer); _senseFlushTimer = null; }
    writeNow();
  } else if (!_senseFlushTimer) {
    _senseFlushTimer = setTimeout(writeNow, 800);
  }
}

function readQuietHours() {
  try {
    const p = JSON.parse(readFileSync(SELF_PREFS_FILE, 'utf8'));
    const qs = Number.isFinite(Number(p.quiet_start_hour)) ? Number(p.quiet_start_hour) : 3;
    const qe = Number.isFinite(Number(p.quiet_end_hour)) ? Number(p.quiet_end_hour) : 8;
    return { qs, qe };
  } catch {
    return { qs: 3, qe: 8 };
  }
}

function isQuietHourNow() {
  const { qs, qe } = readQuietHours();
  const h = new Date().getHours();
  return qs <= qe ? (h >= qs && h < qe) : (h >= qs || h < qe);
}

function isLifeAsleep(ls) {
  if (ls && ls.sleep_state === 'sleeping') {
    const until = Number(ls.sleep_until || 0);
    if (until <= 0 || Date.now() / 1000 < until) return true;
  }
  return isQuietHourNow();
}

function snapshot() {
  const asleepNow = isLifeAsleep(lastKnownLife);
  const { qs, qe } = readQuietHours();
  return {
    skin: state.skin,
    scale: activeScale(),
    roam: asleepNow ? 'off' : state.roam,
    tune: { nightFrom: qs, nightTo: qe, sleepMax: 0 },
    sound: state.sound,
    theme: state.theme || 'dark',
    glow: 7,
    statusBubble: true,
    saidBubbles: true,
    rememberPosition: true,
    doubleClickChat: true,
    hoverButtons: ['chat', 'roam', 'size', 'dress'],
    bot: { buttons: { dress: true } },
    clickThrough: false,
    hideWhenFullscreen: true,
    passWhenFullscreen: false,
    overTaskbar: true,
    language: 'zh',
    user: '主人',
    startX: state.startX,
    ...(typeof state.startY === 'number' ? { startY: state.startY } : {}),
    status: currentStatus,
  };
}

// ---------- HTTP helpers ----------
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.json': 'application/json; charset=utf-8',
  '.ogg': 'audio/ogg',
  '.mp3': 'audio/mpeg',
  '.wav': 'audio/wav',
};
const PAGE_CSP =
  "default-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' ws://127.0.0.1:* ws://localhost:* http://127.0.0.1:* http://localhost:*; img-src 'self' data: blob:; media-src 'self' blob:; worker-src 'self' blob:; frame-ancestors 'self' http://127.0.0.1:* http://localhost:*";
const PACK_CSP = "sandbox allow-scripts; default-src 'none'";

const ALLOWED_HTTP_ORIGINS = new Set([
  `http://127.0.0.1:${PORT}`,
  `http://localhost:${PORT}`,
  DASHBOARD_URL,
  DASHBOARD_URL.replace('127.0.0.1', 'localhost'),
]);

function isAllowedPostOrigin(req) {
  const fetchSite = String(req.headers['sec-fetch-site'] || '').toLowerCase();
  if (fetchSite && fetchSite !== 'none' && fetchSite !== 'same-origin' && fetchSite !== 'same-site') {
    return false;
  }
  const origin = String(req.headers.origin || '').trim();
  if (origin && !ALLOWED_HTTP_ORIGINS.has(origin)) return false;
  const ctype = String(req.headers['content-type'] || '').toLowerCase();
  if (ctype && !ctype.startsWith('application/json')) return false;
  if (origin && !ctype.startsWith('application/json')) return false;
  return true;
}

function corsHeaders(req) {
  const origin = req.headers.origin || '';
  if (origin === 'null') return { 'access-control-allow-origin': 'null' };
  if (ALLOWED_HTTP_ORIGINS.has(origin)) {
    return {
      'access-control-allow-origin': origin,
      'access-control-allow-methods': 'GET, POST, OPTIONS',
      'access-control-allow-headers': 'content-type',
    };
  }
  return {};
}

async function readJsonBody(req) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > 12 * 1024 * 1024) break;
    chunks.push(chunk);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
  } catch {
    return {};
  }
}

const STATIC_CACHE_EXTS = new Set(['.webp', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.ogg', '.mp3', '.wav']);

async function sendFile(res, full, csp, req, allowCorsAny = false) {
  try {
    const ext = extname(full).toLowerCase();
    const st = await statAsync(full);
    const etag = `W/"${st.size.toString(16)}-${Math.floor(st.mtimeMs).toString(16)}"`;
    const lastMod = st.mtime.toUTCString();
    const opaque = req.headers.origin === 'null';
    const cors = opaque
      ? { 'access-control-allow-origin': 'null' }
      : allowCorsAny
        ? { 'access-control-allow-origin': '*' }
        : corsHeaders(req);
    const cacheCtrl = STATIC_CACHE_EXTS.has(ext) ? 'public, max-age=3600' : 'no-cache';
    if (req.headers['if-none-match'] === etag) {
      res.writeHead(304, { etag, 'last-modified': lastMod, 'cache-control': cacheCtrl, ...cors });
      res.end();
      return;
    }
    const bytes = await readFile(full);
    res.writeHead(200, {
      'content-type': MIME[ext] ?? 'application/octet-stream',
      'cache-control': cacheCtrl,
      etag,
      'last-modified': lastMod,
      'content-security-policy': csp ?? PAGE_CSP,
      'x-content-type-options': 'nosniff',
      ...cors,
    });
    res.end(bytes);
  } catch {
    res.writeHead(404).end();
  }
}

function sendJson(res, req, code, body) {
  res.writeHead(code, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-cache',
    ...corsHeaders(req),
  });
  res.end(JSON.stringify(body));
}

const inside = (root, rel) => {
  const r = normalize(root).replace(/[\\/]+$/, '') + sep;
  const f = normalize(join(r, rel));
  return f.startsWith(r) ? f : null;
};

function openUrlInBrowser(urlStr) {
  try {
    const parsed = new URL(String(urlStr || ''));
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return;
    if (parsed.hostname !== '127.0.0.1' && parsed.hostname !== 'localhost') return;
    spawn('rundll32.exe', ['url.dll,FileProtocolHandler', parsed.href], { windowsHide: true, detached: true, stdio: 'ignore' }).unref();
  } catch (e) {
    log(`openUrlInBrowser err: ${e?.message}`);
  }
}

// ---------- WebSocket & pet control ----------
const wss = new WebSocketServer({ noServer: true });
let pet = null;
const dressClients = new Set();
let petConnectedAt = 0;
let petReportedWords = [];
const broadcastDress = (msg) => {
  if (!dressClients.size) return;
  const raw = JSON.stringify(msg);
  for (const ws of dressClients) {
    if (ws.readyState === 1) {
      try { ws.send(raw); } catch { /* ignore */ }
    }
  }
};
const sendPet = (msg) => {
  if (msg?.t === 'prefs') broadcastDress(msg);
  if (pet && pet.readyState === 1) {
    pet.send(JSON.stringify(msg));
    return true;
  }
  return false;
};

function setStatus(s) {
  const a = JSON.stringify(currentStatus);
  const b = JSON.stringify(s);
  if (a === b) return;
  currentStatus = s;
  sendPet({ t: 'status', status: s });
}

function applySkin(nextSkin, optScale = null) {
  const ids = validPackIds();
  const fig = ids.includes(nextSkin?.figure) ? nextSkin.figure : state.skin.figure;
  const scheme = typeof nextSkin?.scheme === 'string' ? nextSkin.scheme : (fig === state.skin.figure ? state.skin.scheme : '');
  state.skin = { figure: fig, scheme };
  if (typeof optScale === 'number' && optScale >= 0.4 && optScale <= 3.5) {
    state.scale = optScale;
    state.figureScales[fig] = optScale;
  }
  saveState();
  const sc = activeScale();
  sendPet({ t: 'prefs', skin: state.skin, scale: sc });
  return { skin: state.skin, scale: sc };
}

function reloadActivePack() {
  if (!pet) return false;
  sendPet({ t: 'reload-figure' });
  broadcastDress({ t: 'prefs', skin: { ...state.skin } });
  return true;
}

function resolveSingleActionForFigure(rawAct, fig = state.skin?.figure || 'wardrobe-whale') {
  const a = String(rawAct || '').trim().toLowerCase();
  if (!a) return [];
  const hr = new Date().getHours();

  if (fig === 'shenshen-actions') {
    const enabled = shenshenMgr.getEnabledSet();
    if (enabled.has(a)) return [a];
    if (a === 'sleep') return ['sleep'];
    if (a === 'wake' || a === 'stand') {
      const wakeClip = hr >= 6 && hr <= 10
        ? shenshenMgr.pickPreferredAction(['big-stretch', 'brush-teeth'], ['daily'])
        : shenshenMgr.pickPreferredAction(['big-stretch', 'cheer-wave'], ['daily', 'core']);
      return wakeClip ? ['stand', wakeClip] : ['stand'];
    }
    if (a === 'feast' || a === 'eat' || a === 'feed') {
      const mealPref = hr >= 6 && hr <= 10
        ? ['eat-breakfast', 'eat-rice', 'eat-dumplings']
        : hr >= 11 && hr <= 14
          ? ['eat-lunch', 'eat-rice', 'hotpot', 'eat-dumplings']
          : hr >= 17 && hr <= 21
            ? ['eat-dinner', 'hotpot', 'eat-rice', 'eat-dumplings']
            : ['eat-rice', 'eat-token', 'snack-big', 'eat-dumplings'];
      const w = shenshenMgr.pickPreferredAction(mealPref, ['eat', 'core']);
      return w ? [w] : ['happy'];
    }
    if (a === 'drink') {
      const w = shenshenMgr.pickPreferredAction(['eat-icecream', 'eat-watermelon', 'snack-big'], ['eat']);
      return w ? [w] : ['happy'];
    }
    if (a === 'dance') {
      const w = shenshenMgr.pickPreferredAction(['maid-dance', 'otaku-dance', 'swing-dance', 'spin-show'], ['perf', 'core']);
      return w ? [w] : ['dance'];
    }
    if (a === 'flap' || a === 'jump' || a === 'hop' || a === 'windowtop' || a === 'swim') {
      const w = shenshenMgr.pickPreferredAction(['cheer-hop', 'jump-grab', 'whale', 'bubbles'], ['fx', 'core']);
      return w ? [w] : ['hop'];
    }
    if (a === 'happy' || a === 'excited' || a === 'celebrate') {
      const w = shenshenMgr.pickPreferredAction(['cheer-wave', 'cheer-hop', 'work-cheer', 'flowers', 'hum'], ['core', 'festival']);
      return w ? [w] : ['happy'];
    }
    if (a === 'love' || a === 'pat' || a === 'coaxed') {
      const w = shenshenMgr.pickPreferredAction(['tickle-giggle', 'shy-startle', 'curtsy', 'flowers', 'cheer-wave'], ['core']);
      return w ? [w] : ['love'];
    }
    if (a === 'shy') {
      const w = shenshenMgr.pickPreferredAction(['shy-startle', 'tickle-giggle'], ['core']);
      return w ? [w] : ['shy'];
    }
    if (a === 'pout' || a === 'angry' || a === 'annoyed' || a === 'kick') {
      const w = shenshenMgr.pickPreferredAction(['tsun-pout', 'whale-tail', 'rage-quit'], ['core', 'fx']);
      return w ? [w] : ['pout'];
    }
    if (a === 'surprised' || a === 'dizzy' || a === 'oops') {
      const w = shenshenMgr.pickPreferredAction(['startle', 'doze-startle', 'shy-startle'], ['fx', 'daily']);
      return w ? [w] : ['dizzy'];
    }
    if (a === 'tired' || a === 'yawn' || a === 'sleepy' || a === 'sad') {
      const w = shenshenMgr.pickPreferredAction(['yawn', 'work-sigh', 'doze-startle'], ['daily', 'work']);
      return w ? [w] : ['sleepy'];
    }
    if (a === 'stretch') {
      const w = shenshenMgr.pickPreferredAction(['big-stretch', 'yawn'], ['daily']);
      return w ? [w] : ['happy'];
    }
    if (a === 'look' || a === 'mutter' || a === 'search') {
      const w = shenshenMgr.pickPreferredAction(['look-around', 'mutter-screen', 'mutter-idle', 'desk-tap'], ['mutter', 'daily', 'core']);
      return w ? [w] : ['look'];
    }
    if (a === 'think' || a === 'deepthink') {
      const w = shenshenMgr.pickPreferredAction(['work-thinking', 'deep-think'], ['work', 'mutter']);
      return w ? [w] : ['look'];
    }
    if (a === 'write' || a === 'code') {
      const w = shenshenMgr.pickPreferredAction(['write-code', 'work-typing', 'quick-note'], ['mutter', 'work']);
      return w ? [w] : ['nod'];
    }
    if (a === 'drawing' || a === 'paint') {
      const w = shenshenMgr.pickPreferredAction(['flowers', 'quick-note', 'bubbles'], ['fx', 'daily']);
      return w ? [w] : ['happy'];
    }
    if (a === 'wear' || a === 'take' || a === 'stow' || a === 'proud' || a === 'spin') {
      const w = shenshenMgr.pickPreferredAction(['spin-show', 'try-outfit', 'mirror', 'curtsy'], ['daily', 'perf']);
      return w ? [w] : ['spin'];
    }
    if (a === 'bored' || a === 'slack') {
      const w = shenshenMgr.pickPreferredAction(['swing', 'pet-cat', 'rubik', 'kite', 'jianzi', 'balloon', 'hum', 'toy-car', 'mutter-idle'], ['play', 'perf', 'daily']);
      return w ? [w] : ['look'];
    }
    if (a === 'nod' || a === 'wave' || a === 'bye') {
      const w = shenshenMgr.pickPreferredAction(['cheer-wave', 'curtsy'], ['core', 'perf']);
      return w ? [w] : ['nod'];
    }
    const fallback = shenshenMgr.pickActionForCategory(['core', 'daily']);
    return fallback ? [fallback] : [a];
  }

  if (fig === 'deepseek-q') {
    if (Q_NATIVE_ACTIONS.has(a)) return [a];
    if (a === 'flap' || a === 'windowtop' || a === 'whale' || a === 'bubbles') return ['jump', 'swim'];
    if (a === 'feed' || a === 'eat-rice' || a === 'eat-dumplings' || a === 'hotpot') return ['feast'];
    if (a === 'kick' || a === 'whale-tail' || a === 'tsun-pout' || a === 'rage-quit') return ['pout'];
    if (a === 'wear' || a === 'spin-show' || a === 'curtsy' || a === 'fireworks') return ['proud'];
    if (a === 'take' || a === 'stow') return ['eat'];
    if (a === 'bored') return ['slack'];
    if (a === 'mutter' || a === 'mutter-idle' || a === 'mutter-screen') return ['slack'];
    if (a === 'paint') return ['drawing'];
    if (a === 'wake') return ['stand', 'stretch'];
    if (a === 'cheer-wave' || a === 'cheer-hop' || a === 'maid-dance' || a === 'otaku-dance') return ['dance', 'happy'];
    if (a === 'tickle-giggle' || a === 'shy-startle') return ['coaxed'];
    if (a === 'nap') return ['sleep'];
    if (a === 'big-stretch') return ['stretch'];
    return ['happy'];
  }

  // wardrobe-whale（第一套骨骼换装版）：兼容从深深/Q版词汇回流
  if (a === 'slack' || a === 'bored') return ['sit'];
  if (a === 'drink' || a === 'eat-rice' || a === 'eat-dumplings' || a === 'hotpot' || a === 'feed') return ['feast'];
  if (a === 'coaxed' || a === 'forgiven' || a === 'tickle-giggle') return ['love'];
  if (a === 'annoyed' || a === 'tsun-pout' || a === 'rage-quit') return ['pout'];
  if (a === 'maid-dance' || a === 'otaku-dance' || a === 'swing-dance') return ['dance'];
  if (a === 'cheer-wave' || a === 'cheer-hop' || a === 'fireworks' || a === 'whale') return ['flap'];
  if (a === 'nap') return ['sleep'];
  if (a === 'big-stretch') return ['stretch'];
  if (a === 'oops') return ['dizzy'];
  if (a === 'drawing' || a === 'paint') return ['nod'];
  return [a];
}

function resolveActionsForFigure(rawActions, fig = state.skin?.figure || 'wardrobe-whale') {
  const out = [];
  for (const act of rawActions || []) {
    for (const mapped of resolveSingleActionForFigure(act, fig)) {
      if (mapped && !out.includes(mapped)) out.push(mapped);
    }
  }
  return out.slice(0, 3);
}

// ---------- Fish Audio Real-Voice TTS via XiaoXi :3018 Gateway ----------
const TTS_CLIPS = new Map();
const TTS_CLIP_TTL_MS = 120 * 1000;
let ttsClipSeq = 0;

function pruneTtsClips() {
  const now = Date.now();
  for (const [k, v] of TTS_CLIPS.entries()) {
    if (now - v.ts > TTS_CLIP_TTL_MS) TTS_CLIPS.delete(k);
  }
}

function readNumenBridgeToken() {
  try {
    const raw = JSON.parse(readFileSync(join(MEMORY_HOME, 'mc_numen_config.json'), 'utf8'));
    const tok = String(raw?.bridge_token || '').trim();
    return tok ? `sk-${tok}` : '';
  } catch {
    return '';
  }
}

function cleanTextForPetTts(raw) {
  let s = String(raw || '');
  s = s.replace(/\[表情包:[^\]]*\]/g, ' ');
  s = s.replace(/\[(?:MEME|IMAGE|PET|ROOM|MOOD|VOICE|MC_DO|DRAW|QZONE)[^\]]*\]/gi, ' ');
  s = s.replace(/https?:\/\/\S+/gi, ' ');
  s = s.replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, ' ');
  s = s.replace(/[（(][^）)]{0,24}表情包[^）)]*[）)]/g, ' ');
  s = s.replace(/\s+/g, ' ').trim();
  return s.slice(0, 180);
}

async function synthesizePetVoiceUrl(rawText) {
  const clean = cleanTextForPetTts(rawText);
  if (!clean || clean.length < 2) return null;
  const tok = readNumenBridgeToken();
  const headers = { 'content-type': 'application/json' };
  if (tok) headers.authorization = `Bearer ${tok}`;
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), 7000);
  try {
    const resp = await fetch(`${DASHBOARD_URL}/v1/audio/speech`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ model: 'xiaoxi-tts', input: clean, voice: 'zh-CN-XiaoyiNeural' }),
      signal: ac.signal,
    });
    if (!resp.ok) return null;
    const buf = Buffer.from(await resp.arrayBuffer());
    if (buf.length < 256) return null;
    pruneTtsClips();
    const id = `v${Date.now()}_${++ttsClipSeq}`;
    TTS_CLIPS.set(id, { buf, ts: Date.now() });
    return `/api/tts/clip/${id}.wav`;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function sendPetSayWithVoice(id, beats, { speak = true } = {}) {
  const list = Array.isArray(beats) ? beats : [];
  if (!list.length) return false;
  if (!speak || !state.sound || isLifeAsleep(lastKnownLife)) {
    return sendPet({ t: 'say', id, beats: list });
  }
  const enriched = await Promise.all(
    list.map(async (b) => {
      if (!b || !b.text) return b;
      const audioUrl = await synthesizePetVoiceUrl(b.text);
      return audioUrl ? { ...b, audioUrl } : b;
    }),
  );
  return sendPet({ t: 'say', id, beats: enriched });
}

function syncSleepPosture(asleep, announceWake = false) {
  if (!pet || pet.readyState !== 1) return;
  const fig = state.skin?.figure || 'wardrobe-whale';
  if (asleep) {
    petSleepingEnforced = true;
    activityStatus = null;
    setStatus(null);
    sendPet({ t: 'prefs', roam: 'off' });
    sendPet({ t: 'act', actions: ['sleep'] });
  } else {
    petSleepingEnforced = false;
    sendPet({ t: 'prefs', roam: state.roam });
    const wakeActs = resolveActionsForFigure(['wake'], fig);
    sendPet({ t: 'act', actions: wakeActs.length ? wakeActs : ['stand', 'stretch'] });
    if (announceWake) {
      void sendPetSayWithVoice(`wake-${Date.now()}`, [{ text: '睡饱醒来啦，伸个懒腰！', actions: resolveActionsForFigure(['happy'], fig) }]);
    }
  }
}

function triggerSmartAction(intent) {
  const fig = state.skin?.figure || 'wardrobe-whale';
  if (intent === 'sleep') {
    syncSleepPosture(true, false);
    return Boolean(pet && pet.readyState === 1);
  }
  if (intent === 'wake') {
    syncSleepPosture(false, false);
    return Boolean(pet && pet.readyState === 1);
  }
  if (intent === 'bored' && fig === 'wardrobe-whale') {
    return sendPet({ t: 'move', move: { to: 'windowtop' }, id: `wt-${Date.now()}` });
  }
  const acts = resolveActionsForFigure([intent], fig);
  return sendPet({ t: 'act', actions: acts.length ? acts : ['happy'] });
}

// ---------- Desktop direct chat -> XiaoXi Dashboard /api/pet/chat ----------
let desktopChatBusy = false;
const clip = (s, n) => {
  const clean = String(s || '').replace(/\s+/g, ' ').trim();
  return clean.length > n ? `${clean.slice(0, n)}…` : clean;
};

async function handleDesktopChat(text, images = []) {
  const userTxt = String(text || '').trim();
  const imgs = Array.isArray(images) ? images : [];
  if (!userTxt && !imgs.length) return;
  if (desktopChatBusy) {
    sendPet({ t: 'say', id: `busy-${Date.now()}`, beats: [{ text: '等我先把上一句想完啦', actions: ['pout'] }] });
    return;
  }
  desktopChatBusy = true;
  const shownUser = userTxt ? clip(userTxt, 80) : `[发了 ${imgs.length} 张图]`;
  sendPet({ t: 'said', text: `主人：${shownUser}` });
  setStatus({ kind: 'think', text: '小汐正在想...' });

  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 65000);
    let resp;
    try {
      resp = await fetch(`${DASHBOARD_URL}/api/pet/chat`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ text: userTxt, images: imgs }),
        signal: ctrl.signal,
      });
    } finally {
      clearTimeout(timer);
    }
    const data = await resp.json();
    setStatus(null);
    if (!data?.ok) {
      sendPet({
        t: 'say',
        id: `err-${Date.now()}`,
        beats: [{ text: clip(data?.error || '刚刚脑子卡壳了，再戳我一次试试', 100), actions: ['dizzy'] }],
      });
      return;
    }
    const rawReply = String(data.reply || '').trim();
    const lines = rawReply
      .split(/\r?\n+/)
      .map((l) => l.trim())
      .filter((l) => l && !/^\[IMAGE:/i.test(l));
    const memeName = data.memeLabel ? ` [表情包:${data.memeLabel}]` : '';
    const finalLines = lines.length ? lines : [data.memeLabel ? `（甩出一张${data.memeLabel}表情包）` : '嗯嗯'];
    const moodAction = data.action || 'happy';
    const figNow = state.skin?.figure || 'wardrobe-whale';
    const mappedReplyActs = resolveActionsForFigure([moodAction], figNow);
    const beats = finalLines.slice(0, 4).map((line, idx) => ({
      text: clip(idx === finalLines.length - 1 ? `${line}${memeName}` : line, 120),
      actions: idx === 0 ? mappedReplyActs : [],
    }));
    await sendPetSayWithVoice(`desk-${Date.now()}`, beats, { speak: true });
    if (data.triggeredFeed) {
      setTimeout(() => triggerSmartAction('feast'), 800);
    }
  } catch (e) {
    log(`desktop chat error: ${e?.message}`);
    setStatus(null);
    sendPet({
      t: 'say',
      id: `err-${Date.now()}`,
      beats: [{ text: '观察舱服务没连上，等它缓两秒再找我', actions: ['surprised'] }],
    });
  } finally {
    desktopChatBusy = false;
  }
}

async function notifyDashboardInteract(kind, payload = {}) {
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 8000);
    try {
      await fetch(`${DASHBOARD_URL}/api/pet/interact`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ kind, ...payload }),
        signal: ctrl.signal,
      });
    } finally {
      clearTimeout(t);
    }
  } catch {
    /* non-blocking */
  }
}

// ---------- HTTP server ----------
const server = createServer(async (req, res) => {
  if (!/^(127\.0\.0\.1|localhost)(:\d+)?$/i.test(req.headers.host || '')) {
    res.writeHead(421).end();
    return;
  }
  if (req.method === 'OPTIONS') {
    res.writeHead(204, corsHeaders(req)).end();
    return;
  }

  let url;
  try {
    url = new URL(req.url || '/', 'http://x');
  } catch {
    res.writeHead(400).end();
    return;
  }
  const path = url.pathname;

  if (path === '/') {
    res.writeHead(302, { location: '/pet' }).end();
    return;
  }
  if (path === '/api/figures') return sendJson(res, req, 200, packList());
  if (path === '/api/figures/status') {
    return sendJson(res, req, 200, { importable: false, large: 0, depth: 3, problems: [] });
  }
  if (path === '/api/state') return sendJson(res, req, 200, snapshot());
  if (path === '/api/looks' && req.method === 'GET') return sendJson(res, req, 200, looks);
  if (path.startsWith('/api/tts/clip/') && req.method === 'GET') {
    const id = path.slice('/api/tts/clip/'.length).replace(/\.wav$/i, '');
    const hit = TTS_CLIPS.get(id);
    if (!hit) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, {
      'content-type': 'audio/wav',
      'content-length': String(hit.buf.length),
      'cache-control': 'no-store',
    });
    res.end(hit.buf);
    return;
  }

  // Dashboard / Remote Pet Control APIs
  if (path === '/api/pet/info' && req.method === 'GET') {
    const ss = shenshenMgr.getCatalogState(false);
    return sendJson(res, req, 200, {
      ok: true,
      port: PORT,
      connected: Boolean(pet && pet.readyState === 1),
      connectedAt: petConnectedAt,
      skin: state.skin,
      scale: activeScale(),
      roam: state.roam,
      sound: state.sound,
      theme: state.theme,
      mindBubbleEnabled: state.mindBubbleEnabled,
      sisterAwarenessEnabled: state.sisterAwarenessEnabled,
      dressLocked: Boolean(state.dressLocked),
      outfitSummary: describeCurrentOutfit(),
      sense: getBodySensePayload(),
      desktopChatBusy,
      dressUrl: `http://127.0.0.1:${PORT}/dress`,
      figures: packList().map((p) => ({
        id: p.id,
        name: p.name?.zh || p.id,
        thumb: p.thumb ? `http://127.0.0.1:${PORT}${p.base}${p.thumb}` : null,
        vocabCount: (p.vocab || []).length,
        hasWindowTop: (p.moves || []).some((m) => m.id === 'windowtop'),
      })),
      reportedWords: petReportedWords,
      lastMindBubble,
      shenshen: {
        total: ss.total,
        inLibraryCount: ss.inLibraryCount,
        enabledCount: ss.enabledCount,
        enabledIds: ss.enabledIds,
        download: ss.download,
      },
    });
  }

  if (path === '/api/pet/sense' && req.method === 'GET') {
    const spec = getWhaleSpec();
    return sendJson(res, req, 200, {
      ok: true,
      sense: getBodySensePayload(),
      wardrobe: {
        figures: validPackIds(),
        whaleAxes: spec,
        qSkins: getQSkinLabels(),
        shenshenEnabled: shenshenMgr.getCatalogState(false).enabledIds,
      },
    });
  }

  if (path === '/api/shenshen/catalog' && req.method === 'GET') {
    const thumbs = url.searchParams.get('thumbs') !== '0';
    return sendJson(res, req, 200, shenshenMgr.getCatalogState(thumbs));
  }

  if (path === '/api/shenshen/status' && req.method === 'GET') {
    return sendJson(res, req, 200, { ok: true, download: shenshenMgr.getDownloadState() });
  }

  if (req.method === 'POST') {
    if (!isAllowedPostOrigin(req)) {
      return sendJson(res, req, 403, { ok: false, error: 'forbidden origin or content-type' });
    }
    const body = await readJsonBody(req);

    if (path === '/api/skin') {
      const nextSkin = body.skin && typeof body.skin === 'object' ? body.skin : body;
      const result = applySkin(nextSkin, typeof body.scale === 'number' ? body.scale : null);
      recordBodyEvent('dress', `老大在换装页切成了「${describeCurrentOutfit()}」`);
      flushPetSense(true);
      return sendJson(res, req, 200, { ok: true, ...result, outfitSummary: describeCurrentOutfit() });
    }
    if (path === '/api/pet/dress') {
      const resDress = buildSemanticDress(body);
      return sendJson(res, req, 200, resDress);
    }
    if (path === '/api/prefs') {
      const patch = {};
      if (typeof body.scale === 'number' && body.scale >= 0.4 && body.scale <= 3.5) {
        patch.scale = state.scale = body.scale;
        state.figureScales[state.skin.figure] = body.scale;
      }
      if (['off', 'calm', 'free'].includes(body.roam)) patch.roam = state.roam = body.roam;
      if (typeof body.sound === 'boolean') patch.sound = state.sound = body.sound;
      if (['dark', 'light', 'auto'].includes(body.theme)) patch.theme = state.theme = body.theme;
      if (typeof body.mindBubbleEnabled === 'boolean') state.mindBubbleEnabled = body.mindBubbleEnabled;
      if (typeof body.sisterAwarenessEnabled === 'boolean') state.sisterAwarenessEnabled = body.sisterAwarenessEnabled;
      if (typeof body.dressLocked === 'boolean') {
        state.dressLocked = body.dressLocked;
        recordBodyEvent('lock', body.dressLocked ? '老大锁定了当前穿搭' : '老大解除了穿搭锁定，可以自己挑衣服了');
      }
      saveState();
      if (Object.keys(patch).length) {
        const sendPatch = isLifeAsleep(lastKnownLife) ? { ...patch, roam: undefined } : patch;
        delete sendPatch.roam;
        if (!isLifeAsleep(lastKnownLife) && patch.roam) sendPatch.roam = patch.roam;
        if (Object.keys(sendPatch).length) sendPet({ t: 'prefs', ...sendPatch });
      }
      flushPetSense(true);
      return sendJson(res, req, 200, {
        ok: true,
        state: snapshot(),
        mindBubbleEnabled: state.mindBubbleEnabled,
        dressLocked: Boolean(state.dressLocked),
      });
    }
    if (path === '/api/looks') {
      if (Array.isArray(body.looks)) {
        looks = body.looks.slice(0, 24);
        saveLooks();
      }
      return sendJson(res, req, 200, looks);
    }
    if (path === '/api/looks/reload') {
      try {
        const loaded = JSON.parse(readFileSync(LOOKS_FILE, 'utf8'));
        if (Array.isArray(loaded) && loaded.length) looks = loaded;
      } catch { /* ignore */ }
      flushPetSense(true);
      return sendJson(res, req, 200, { ok: true, looks, qSkins: getQSkinLabels() });
    }
    if (path === '/api/pet/switch') {
      const fig = String(body.figure || state.skin.figure);
      let scheme = typeof body.scheme === 'string' ? body.scheme : '';
      if (!scheme) {
        if (fig === 'wardrobe-whale') scheme = CONFIG.defaultSkin?.scheme || 'deepseek-knit-knit-sweater-sweater-beret-inherit-inherit-inherit-back';
        else if (fig === 'shenshen-actions') scheme = 'teal';
        else if (fig === 'deepseek-q') scheme = 'default';
      }
      const resSkin = applySkin({ figure: fig, scheme });
      recordBodyEvent('dress', `老大把桌面形态切成了「${describeCurrentOutfit()}」`);
      flushPetSense(true);
      return sendJson(res, req, 200, { ok: true, ...resSkin, outfitSummary: describeCurrentOutfit() });
    }
    if (path === '/api/pet/act') {
      const actor = String(body.actor || 'master').toLowerCase();
      const now = Date.now();
      const requestedList = [
        ...(body.move ? [String(body.move)] : []),
        ...(body.smart ? [String(body.smart)] : []),
        ...(Array.isArray(body.actions) ? body.actions.map(String) : []),
      ];
      if (actor === 'auto') {
        if (isLifeAsleep(lastKnownLife)) {
          return sendJson(res, req, 200, { ok: false, blocked: 'asleep', sent: false });
        }
        const isHeavy = requestedList.some((x) => HEAVY_AUTO_ACTS.has(x));
        if (isHeavy && now - Number(state.lastAutoActAt || 0) < 15 * 60 * 1000) {
          return sendJson(res, req, 200, { ok: false, blocked: 'cooldown', sent: false });
        }
        if (isHeavy) {
          state.lastAutoActAt = now;
          saveState();
        }
      }
      let sent = false;
      const figNow = state.skin?.figure || 'wardrobe-whale';
      const resolvedActs = Array.isArray(body.actions) && body.actions.length
        ? resolveActionsForFigure(body.actions, figNow)
        : [];
      if (body.move) {
        const mv = String(body.move);
        if (mv === 'windowtop' && figNow !== 'wardrobe-whale') {
          // 非骨骼形态无爬窗沿能力，自动转译为本形态的腾空/跃起动作
          const altActs = resolveActionsForFigure(['windowtop'], figNow);
          sent = sendPet({ t: 'act', actions: altActs.length ? altActs : ['jump'] });
        } else {
          sent = sendPet({ t: 'move', move: { to: mv, run: Boolean(body.run), params: body.params || {} }, id: `mv-${Date.now()}` });
        }
      } else if (body.smart) {
        sent = triggerSmartAction(String(body.smart));
      } else if (resolvedActs.length) {
        sent = sendPet({ t: 'act', actions: resolvedActs });
      }
      if (body.say) {
        const wantSpeak = body.speak !== false;
        sent = await sendPetSayWithVoice(
          `remote-${Date.now()}`,
          [{ text: clip(body.say, 120), actions: resolvedActs }],
          { speak: wantSpeak },
        );
      }
      if (requestedList.length && actor !== 'master') {
        recordBodyEvent('act', `自己做了动作：${requestedList.join('+')}`);
      }
      return sendJson(res, req, 200, { ok: true, sent, resolvedActions: resolvedActs, figure: figNow });
    }
    if (path === '/api/pet/open_dress') {
      openUrlInBrowser(`http://127.0.0.1:${PORT}/dress`);
      return sendJson(res, req, 200, { ok: true });
    }
    if (path === '/api/pet/reload') {
      const ok = reloadActivePack();
      return sendJson(res, req, 200, { ok });
    }
    if (path === '/api/shenshen/save') {
      const resSave = shenshenMgr.saveEnabledActions(body.ids || []);
      const reloaded = state.skin?.figure === 'shenshen-actions' ? reloadActivePack() : false;
      return sendJson(res, req, 200, { ...resSave, reloaded });
    }
    if (path === '/api/shenshen/download') {
      const parts = Array.isArray(body.parts) ? body.parts.map(Number) : null;
      const resDl = shenshenMgr.startDownload(parts, () => {
        if (state.skin?.figure === 'shenshen-actions') reloadActivePack();
      });
      return sendJson(res, req, resDl.ok ? 200 : 409, resDl);
    }
    return sendJson(res, req, 200, { ok: true });
  }

  // Static pages & assets
  if (path === '/pet') {
    try {
      const html = readFileSync(join(WEB_DIR, 'pet.html'), 'utf8').replace(/<html lang="[^"]*"/, '<html lang="zh-CN"');
      res.writeHead(200, {
        'content-type': MIME['.html'],
        'cache-control': 'no-cache',
        'content-security-policy': PAGE_CSP,
      });
      res.end(html);
    } catch {
      res.writeHead(404).end();
    }
    return;
  }

  if (path === '/dress') {
    try {
      const html = readFileSync(join(WEB_DIR, 'dress.html'), 'utf8')
        .replace(/<html lang="[^"]*"/, '<html lang="zh-CN"')
        .replace(/<title>[^<]*<\/title>/, '<title>小汐 · 大肥鱼换装衣柜</title>');
      res.writeHead(200, {
        'content-type': MIME['.html'],
        'cache-control': 'no-cache',
        'content-security-policy': PAGE_CSP,
      });
      res.end(html);
    } catch {
      res.writeHead(404).end();
    }
    return;
  }

  if (path === '/figure-frame') {
    const self = `http://${req.headers.host}`;
    const reqPack = url.searchParams.get('pack') || '';
    const valid = validPackIds().includes(reqPack);
    const own = valid ? `${self}/packs/${reqPack}/` : "'none'";
    return sendFile(
      res,
      join(WEB_DIR, 'figure-frame.html'),
      [
        'sandbox allow-scripts',
        "default-src 'none'",
        `script-src ${self}`,
        `img-src ${self} data: blob:`,
        "style-src 'unsafe-inline'",
        `connect-src ${own}`,
        `frame-ancestors ${self} http://127.0.0.1:* http://localhost:*`,
      ].join('; '),
      req,
    );
  }

  if (path.startsWith('/packs/')) {
    let rel;
    try { rel = decodeURIComponent(path.slice('/packs/'.length)); } catch { res.writeHead(400).end(); return; }
    const full = inside(PACKS_DIR, rel);
    if (!full || !existsSync(full)) {
      res.writeHead(404).end();
      return;
    }
    return sendFile(res, full, PACK_CSP, req, true);
  }

  if (path.startsWith('/web/')) {
    let rel;
    try { rel = decodeURIComponent(path.slice(5)); } catch { res.writeHead(400).end(); return; }
    const full = inside(WEB_DIR, rel);
    if (!full) {
      res.writeHead(403).end();
      return;
    }
    return sendFile(res, full, null, req, true);
  }

  if (path.startsWith('/memes/')) {
    let rel;
    try { rel = decodeURIComponent(path.slice('/memes/'.length)); } catch { res.writeHead(400).end(); return; }
    const full = inside(MEMES_DIR, rel);
    if (!full || !existsSync(full)) {
      res.writeHead(404).end();
      return;
    }
    return sendFile(res, full, null, req, true);
  }

  res.writeHead(404).end();
});

// ---------- WebSocket upgrade ----------
server.on('upgrade', (req, socket, head) => {
  const hostHdr = String(req.headers.host || '').toLowerCase();
  if (hostHdr !== `127.0.0.1:${PORT}` && hostHdr !== `localhost:${PORT}`) {
    socket.destroy();
    return;
  }
  const wsOrigin = String(req.headers.origin || '').trim();
  if (wsOrigin && wsOrigin !== `http://127.0.0.1:${PORT}` && wsOrigin !== `http://localhost:${PORT}`) {
    socket.destroy();
    return;
  }
  let url;
  try {
    url = new URL(req.url || '/', 'http://x');
  } catch {
    socket.destroy();
    return;
  }
  if (url.pathname !== '/socket') {
    socket.destroy();
    return;
  }
  const role = url.searchParams.get('role');
  if (role !== 'pet' && role !== 'dress') {
    socket.destroy();
    return;
  }
  wss.handleUpgrade(req, socket, head, (ws) => {
    ws.send(JSON.stringify({ t: 'init', ...snapshot() }));
    if (role === 'dress') {
      dressClients.add(ws);
      ws.on('close', () => dressClients.delete(ws));
      ws.on('error', () => dressClients.delete(ws));
      return;
    }
    if (pet && pet !== ws) {
      try {
        pet.close(4000, 'replaced');
      } catch {
        /* gone */
      }
    }
    pet = ws;
    petConnectedAt = Date.now();
    log(`pet connected (${url.searchParams.get('host')})`);

    // If XiaoXi is already sleeping on connect, sync sleep posture after figure initializes
    setTimeout(() => {
      if (isLifeAsleep(lastKnownLife) && !desktopChatBusy) {
        syncSleepPosture(true, false);
      }
    }, 1200);

    ws.on('message', (data, isBinary) => {
      if (isBinary) return;
      let m;
      try {
        m = JSON.parse(String(data));
      } catch {
        return;
      }
      if (m.t === 'position' && typeof m.x === 'number') {
        state.startX = m.x;
        state.startY = typeof m.y === 'number' ? m.y : null;
        saveState();
        flushPetSense(false);
      } else if (m.t === 'prefs') {
        const patch = {};
        if (typeof m.scale === 'number' && m.scale >= 0.4 && m.scale <= 3.5) {
          patch.scale = state.scale = m.scale;
          state.figureScales[state.skin.figure] = m.scale;
        }
        if (['off', 'calm', 'free'].includes(m.roam)) patch.roam = state.roam = m.roam;
        if (typeof m.sound === 'boolean') patch.sound = state.sound = m.sound;
        if (['dark', 'light', 'auto'].includes(m.theme)) patch.theme = state.theme = m.theme;
        if (Object.keys(patch).length) {
          saveState();
          const sendPatch = { ...patch };
          if (isLifeAsleep(lastKnownLife)) delete sendPatch.roam;
          if (Object.keys(sendPatch).length) sendPet({ t: 'prefs', ...sendPatch });
          flushPetSense(false);
        }
      } else if (m.t === 'touch') {
        const tKind = String(m.kind || 'poke');
        recordBodyEvent(tKind);
        if (tKind === 'pet') {
          if (!m.asleep) triggerSmartAction('love');
          void notifyDashboardInteract('pat', { asleep: Boolean(m.asleep) });
        } else if (tKind === 'poke') {
          if (!m.asleep) triggerSmartAction('happy');
          void notifyDashboardInteract('poke', { asleep: Boolean(m.asleep) });
        } else if (tKind === 'throw' || tKind === 'crash') {
          if (!m.asleep) {
            const dizzyActs = resolveActionsForFigure(['dizzy'], state.skin?.figure || 'wardrobe-whale');
            void sendPetSayWithVoice(`toss-${Date.now()}`, [{ text: tKind === 'crash' ? '哎哟！老大把我摔晕了！' : '哇啊！别乱甩大肥鱼啊！', actions: dizzyActs }]);
          }
        }
      } else if (m.t === 'text') {
        void handleDesktopChat(m.text || '', m.images || []);
      } else if (m.t === 'control' && m.action === 'dress') {
        openUrlInBrowser(`http://127.0.0.1:${PORT}/dress`);
      } else if (m.t === 'figure') {
        if (m.ok === false) log(`figure failed (${m.id}): ${m.reason}`);
        else {
          if (Array.isArray(m.words)) petReportedWords = m.words;
          log(`figure ready: ${m.id} scheme=${m.scheme || ''} (${petReportedWords.length} words)`);
          if (isLifeAsleep(lastKnownLife) && !desktopChatBusy) {
            setTimeout(() => syncSleepPosture(true, false), 250);
          }
        }
      }
    });
    ws.on('close', () => {
      if (pet === ws) pet = null;
    });
  });
});

// ---------- Source A: QQ bridge status (concise: "正在发 QQ", never duplicate QQ body!) ----------
const TOOL_STATUS = {
  read_file: { kind: 'read', text: '翻文件/看视频' },
  list_dir: { kind: 'read', text: '翻目录' },
  write_file: { kind: 'write', text: '写文件' },
  edit_file: { kind: 'write', text: '改代码' },
  run_command: { kind: 'work', text: '跑命令' },
  manage_task: { kind: 'wait', text: '等任务' },
  search_web: { kind: 'search', text: '上网搜' },
  read_url_content: { kind: 'browse', text: '看网页' },
  call_mcp_tool: { kind: 'save', text: '翻记忆' },
  invoke_subagent: { kind: 'work', text: '摇分身' },
  generate_image: { kind: 'write', text: '画涂鸦' },
};

function tailTool(cid, sinceMs) {
  if (!cid) return null;
  const file = join(CLI_BRAIN, cid, '.system_generated', 'logs', 'transcript.jsonl');
  try {
    const size = statSync(file).size;
    const len = Math.min(size, 96 * 1024);
    const buf = Buffer.alloc(len);
    const fd = openSync(file, 'r');
    try {
      readSync(fd, buf, 0, len, size - len);
    } finally {
      closeSync(fd);
    }
    const lines = buf.toString('utf8').split('\n').reverse();
    for (const line of lines) {
      if (!line.includes('"PLANNER_RESPONSE"')) continue;
      let step;
      try {
        step = JSON.parse(line);
      } catch {
        continue;
      }
      if (Date.parse(step.created_at) < sinceMs - 2000) return null;
      const call = step.tool_calls?.[step.tool_calls.length - 1];
      if (!call) return null;
      const base = TOOL_STATUS[call.name] || { kind: 'work', text: call.name };
      let detail = '';
      try {
        const args = call.args || {};
        const raw = args.Path || args.AbsolutePath || args.CommandLine || args.query || args.ToolName || '';
        detail = String(raw).replace(/^"|"$/g, '').split(/[\\/]/).pop().slice(0, 22);
      } catch {
        /* ignore */
      }
      return { ...base, ...(detail ? { detail } : {}), count: step.tool_calls.length };
    }
  } catch {
    /* ignore */
  }
  return null;
}

let lastPhase = '';
let thinkingSince = 0;
let qqSendingUntil = 0;

function pollQq() {
  if (desktopChatBusy) return;
  let q;
  try {
    q = JSON.parse(readFileSync(QQ_STATUS, 'utf8'));
  } catch {
    return;
  }
  const now = Date.now();
  const online = q.online && now - (q.heartbeat_at || 0) < 25000;
  if (!online) {
    lastPhase = 'offline';
    setStatus({ kind: 'alarm', text: 'QQ 桥接离线' });
    return;
  }
  const phase = q.phase || 'idle';

  if (phase === 'batching') {
    setStatus({ kind: 'wait', text: '收到 QQ 消息...' });
  } else if (phase === 'thinking') {
    if (lastPhase !== 'thinking') thinkingSince = now;
    const tool = tailTool(q.conversation_id, thinkingSince);
    setStatus(tool || { kind: 'think', text: '正在想 QQ 回复...' });
  } else if (phase === 'sending') {
    // 严格按主人要求：QQ 发消息时只冒简洁「正在发 QQ」状态气泡，不重复显示正文
    qqSendingUntil = now + 2800;
    setStatus({ kind: 'write', text: '正在发 QQ...' });
    if (lastPhase !== 'sending') {
      sendPet({ t: 'act', actions: resolveActionsForFigure(['nod'], state.skin?.figure || 'wardrobe-whale') });
    }
  } else {
    if (now < qqSendingUntil) {
      setStatus({ kind: 'write', text: '正在发 QQ...' });
    } else if (isLifeAsleep(lastKnownLife)) {
      setStatus(null);
    } else {
      setStatus(activityStatus);
    }
  }
  lastPhase = phase;
}
setInterval(pollQq, 600);

// ---------- Source B: XiaoXi continuous life_state sync ----------
let lifeInitialized = false;
let lastSleepState = '';
let lastQuietKey = '';
let lastMindNoteId = '';
let lastMealTag = '';
let lastBoostAt = 0;
let lastAmbientAt = Date.now();

const SOURCE_PREFIX = {
  bili_watch: '🎬 ',
  bili_delta: '📺 ',
  group_lurk: '👀 ',
  soul_replay: '🐚 ',
  weather: '🌤️ ',
  doodle: '🎨 ',
  diary: '📔 ',
  bedtime_diary: '📔 ',
  meal_boost: '🍚 ',
  github_delta: '🐙 ',
  github_read: '🐙 ',
  ponder: '🧩 ',
  morning_wakeup: '☀️ ',
  weekly_reflection: '🪞 ',
};

function pollLifeState() {
  let ls;
  try {
    ls = JSON.parse(readFileSync(LIFE_STATE_FILE, 'utf8'));
  } catch {
    return;
  }
  if (!ls || typeof ls !== 'object') return;
  lastKnownLife = ls;

  const sleepNow = isLifeAsleep(ls) ? 'sleeping' : 'awake';
  const { qs, qe } = readQuietHours();
  const quietKey = `${qs}-${qe}`;
  if (quietKey !== lastQuietKey) {
    lastQuietKey = quietKey;
    if (pet && pet.readyState === 1) {
      sendPet({ t: 'prefs', tune: { nightFrom: qs, nightTo: qe, sleepMax: 0 } });
    }
  }
  const notes = Array.isArray(ls.mind_notes) ? ls.mind_notes : [];
  const latestNote = notes.length ? notes[notes.length - 1] : null;
  const mealTag = String(ls.last_meal_tag || '');
  const boostAt = Number(ls.last_boost_at || 0);

  if (!lifeInitialized) {
    lifeInitialized = true;
    lastSleepState = sleepNow;
    lastMindNoteId = latestNote?.id || '';
    lastMealTag = mealTag;
    lastBoostAt = boostAt;
    if (sleepNow === 'sleeping' && pet) {
      syncSleepPosture(true, false);
    }
    return;
  }

  // 1. Sleep / Wake posture sync (including re-enforcing if pet connected/reloaded mid-sleep)
  if (sleepNow !== lastSleepState) {
    lastSleepState = sleepNow;
    if (!desktopChatBusy) {
      syncSleepPosture(sleepNow === 'sleeping', sleepNow === 'awake');
    }
  } else if (sleepNow === 'sleeping' && !petSleepingEnforced && pet && !desktopChatBusy) {
    syncSleepPosture(true, false);
  }

  // 1b. Sync recent background activity (B站/GitHub/涂鸦/手账/琢磨) to pet live status for Q版 & 深深版
  const recAct = ls.recent_activity_brief;
  if (sleepNow !== 'sleeping' && recAct && typeof recAct === 'object') {
    const recAge = (Date.now() / 1000) - Number(recAct.ts || 0);
    if (recAge >= 0 && recAge <= 95) {
      const k = String(recAct.kind || '');
      const lbl = clip(recAct.label || '', 24);
      if (k === 'bili_watch' || k === 'bili_delta') activityStatus = { kind: 'read', text: lbl || '正在刷 B 站...' };
      else if (k === 'github_read' || k === 'github_delta') activityStatus = { kind: 'search', text: lbl || '正在逛 GitHub...' };
      else if (k === 'doodle' || k === 'paint') activityStatus = { kind: 'write', text: lbl || '正在画涂鸦...' };
      else if (k === 'diary' || k === 'bedtime_diary') activityStatus = { kind: 'write', text: lbl || '正在写手账...' };
      else if (k === 'ponder' || k === 'curiosity') activityStatus = { kind: 'think', text: lbl || '正在琢磨点子...' };
      else activityStatus = null;
    } else {
      activityStatus = null;
    }
  } else {
    activityStatus = null;
  }

  // 2. Meal boost or master QQ feeding -> feast / rice basin!
  const mealChanged = mealTag && mealTag !== lastMealTag;
  const boostChanged = boostAt > lastBoostAt + 1;
  if (mealChanged || boostChanged) {
    lastMealTag = mealTag;
    lastBoostAt = boostAt;
    if (sleepNow !== 'sleeping' && !desktopChatBusy) {
      triggerSmartAction('feast');
      if (boostChanged && !mealChanged) {
        const loveActs = resolveActionsForFigure(['love'], state.skin?.figure || 'wardrobe-whale');
        void sendPetSayWithVoice(`feed-${Date.now()}`, [{ text: '干饭回血！谢谢老大投喂', actions: loveActs }]);
      }
    }
  }

  // 3. Inner Mind Theater bubble sync (Rule 3: show inner mutters directly above pet!)
  if (latestNote && latestNote.id && latestNote.id !== lastMindNoteId) {
    lastMindNoteId = latestNote.id;
    const text = String(latestNote.inner_note || '').trim();
    const src = String(latestNote.source_type || '');
    if (text && state.mindBubbleEnabled && sleepNow !== 'sleeping' && !desktopChatBusy && lastPhase === 'idle') {
      const prefix = SOURCE_PREFIX[src] || '💭 ';
      const shown = `${prefix}${clip(text, 92)}`;
      lastMindBubble = { ts: Date.now(), text: shown, source: src };
      const rawIntent = src === 'meal_boost'
        ? 'feast'
        : src === 'doodle'
          ? 'drawing'
          : src === 'github_read' || src === 'bili_watch'
            ? 'look'
            : (latestNote.mood_shift === 'happy' || latestNote.mood_shift === 'amused')
              ? 'happy'
              : latestNote.mood_shift === 'annoyed'
                ? 'pout'
                : latestNote.mood_shift === 'tired'
                  ? 'yawn'
                  : 'mutter';
      const figNow = state.skin?.figure || 'wardrobe-whale';
      const moodActs = resolveActionsForFigure([rawIntent], figNow);
      sendPet({
        t: 'say',
        id: `mind-${latestNote.id}`,
        beats: [{ text: shown, actions: moodActs }],
      });
    }
  }

  // 4. Boredom ambient behavior (perch on window top / fun clip)
  const now = Date.now();
  const boredom = Number(ls.boredom || 0);
  if (
    sleepNow !== 'sleeping' &&
    !desktopChatBusy &&
    lastPhase === 'idle' &&
    boredom >= 68 &&
    now - lastAmbientAt >= 14 * 60 * 1000
  ) {
    lastAmbientAt = now;
    triggerSmartAction('bored');
  }
}
pollLifeState();
setInterval(pollLifeState, 2000);
// 睡眠态看门狗：睡着期间每 90 秒轻度重申一次 sleep + roam:off，防止任何异常晃醒
setInterval(() => {
  if (isLifeAsleep(lastKnownLife) && !desktopChatBusy && pet && pet.readyState === 1) {
    sendPet({ t: 'prefs', roam: 'off' });
    sendPet({ t: 'act', actions: ['sleep'] });
  }
}, 90 * 1000);

// ---------- Source C: Read-only sister awareness (never writes or touches 哈基米/缇娅) ----------
let lastSisterBanterAt = Date.now() - 10 * 60 * 1000;
async function pollSistersReadOnly() {
  if (!state.sisterAwarenessEnabled || !state.mindBubbleEnabled || desktopChatBusy || lastPhase !== 'idle') return;
  if (isLifeAsleep(lastKnownLife)) return;
  if (Date.now() - lastSisterBanterAt < 25 * 60 * 1000) return;

  for (const sis of CONFIG.sisterPorts || []) {
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 500);
      const r = await fetch(`http://127.0.0.1:${sis.port}/api/state`, { signal: ctrl.signal });
      clearTimeout(t);
      if (!r.ok) continue;
      const st = await r.json();
      const k = st?.status?.kind;
      if (k === 'work' || k === 'write' || k === 'search') {
        lastSisterBanterAt = Date.now();
        const msg = `👀 隔壁${sis.name}好像正在忙着干活呢`;
        lastMindBubble = { ts: Date.now(), text: msg, source: 'sister_glance' };
        sendPet({ t: 'say', id: `sis-${Date.now()}`, beats: [{ text: msg, actions: ['look'] }] });
        break;
      }
    } catch {
      /* sister offline - ignore */
    }
  }
}
setInterval(pollSistersReadOnly, 3 * 60 * 1000);

// ---------- Transparent Always-On-Top Window via Standalone Shared Electron Host ----------
const PET_KEY = 'xiaoxi';
const PET_URL = `http://127.0.0.1:${PORT}/pet#key=${PET_KEY}`;
let exiting = false;
let hostStartingUntil = 0;

function readHostControlToken() {
  try {
    return readFileSync(join(RUNTIME_DIR, 'data', 'control-token.txt'), 'utf8').trim();
  } catch {
    return '';
  }
}

function hostControl(method, path, payload = null) {
  return new Promise((resolve) => {
    const body = payload ? JSON.stringify(payload) : null;
    const tok = readHostControlToken();
    const headers = {
      ...(body ? { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body) } : {}),
      ...(tok ? { authorization: `Bearer ${tok}` } : {}),
    };
    const req = httpRequest(
      {
        hostname: '127.0.0.1',
        port: HOST_CTRL_PORT,
        path,
        method,
        timeout: 2000,
        headers,
      },
      (res) => {
        let raw = '';
        res.on('data', (c) => { raw += c; });
        res.on('end', () => {
          try { resolve(JSON.parse(raw)); } catch { resolve({ ok: res.statusCode === 200 }); }
        });
      },
    );
    req.on('error', () => resolve(null));
    req.on('timeout', () => { req.destroy(); resolve(null); });
    if (body) req.write(body);
    req.end();
  });
}

async function launchHost() {
  if (exiting) return;
  const health = await hostControl('GET', '/health');
  if (health && health.ok) {
    if (Array.isArray(health.pets) && health.pets.includes(PET_KEY)) return;
    const attached = await hostControl('POST', '/attach', { key: PET_KEY, url: PET_URL, parentPid: process.pid });
    if (attached && attached.ok) {
      log(`attached to shared DeskPetHost (pid=${attached.pid})`);
      return;
    }
  }
  if (Date.now() < hostStartingUntil) return;
  const electronExe = join(RUNTIME_DIR, 'node_modules', 'electron', 'dist', 'electron.exe');
  const mainScript = join(RUNTIME_DIR, 'main.cjs');
  if (!existsSync(electronExe) || !existsSync(mainScript)) {
    log(`standalone electron runtime missing: ${electronExe}`);
    return;
  }
  const lockPath = join(RUNTIME_DIR, 'data', 'launch.lock');
  try {
    mkdirSync(join(RUNTIME_DIR, 'data'), { recursive: true });
    if (existsSync(lockPath)) {
      const age = Date.now() - statSync(lockPath).mtimeMs;
      if (age < 9000) return;
      try { unlinkSync(lockPath); } catch { /* ignore */ }
    }
    writeFileSync(lockPath, `${PET_KEY}:${process.pid}:${Date.now()}`, { flag: 'wx' });
  } catch {
    return;
  }
  hostStartingUntil = Date.now() + 9000;
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  const child = spawn(
    electronExe,
    [mainScript, `--control-port=${HOST_CTRL_PORT}`, `--pet-key=${PET_KEY}`, `--pet-url=${PET_URL}`, `--parent-pid=${process.pid}`],
    { cwd: RUNTIME_DIR, env, stdio: 'ignore', windowsHide: false, detached: true },
  );
  child.unref();
  log(`shared DeskPetHost launched (pid=${child.pid})`);
}

setInterval(() => { void launchHost(); }, 8000).unref();

async function shutdown() {
  exiting = true;
  try { await hostControl('POST', '/detach', { key: PET_KEY }); } catch { /* ignore */ }
  process.exit(0);
}
process.on('SIGINT', () => { void shutdown(); });
process.on('SIGTERM', () => { void shutdown(); });

process.on('uncaughtException', (err) => log(`uncaughtException: ${err?.stack || err}`));
process.on('unhandledRejection', (err) => log(`unhandledRejection: ${err?.stack || err}`));

server.on('error', (err) => {
  log(`server error: ${err?.code || ''} ${err?.message || err}`);
  if (err?.code === 'EADDRINUSE') process.exit(0);
});

server.listen(PORT, '127.0.0.1', () => {
  log(`XiaoXi Desk Pet listening on http://127.0.0.1:${PORT} (packs: ${validPackIds().join(', ')})`);
  flushPetSense(true);
  void launchHost();
});
