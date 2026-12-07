#!/usr/bin/env node
/**
 * dsh-soul 2.2.0 + Memory V2 混合记忆适配器（小汐专用）
 * - L0 核心记忆档案卡（l0_core_memory.json，支持面板热编辑与一键回滚，首轮高信噪比注入）
 * - L1 混合检索（dsh-soul 图谱/BM25 + 本机 Ollama bge-m3 SQLite 向量 RRF 融合，离线自动降级）
 * - L2 原话检索强制过滤 1,337+ 条工具返回值 JSON 噪音 + 私聊/群聊场景隔离加权
 * - 写入质检门（拦截引用壳/图片URL/自动看片壳/排障日志，严禁正则误 pin 永久约束）
 * - 真实主人 handoff 锁死（后台自主活动/群聊绝不覆盖主人私聊交接）
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { Store } from './dsh-soul/src/store.js';
import {
  capture,
  consolidate,
  cuesOf,
  driftContext,
  handoffFor,
  mergeDuplicates,
  noteTurnUse,
  noteUse,
  projectionText,
  promoteTurn,
  recall,
  recordHandoff,
  wireTurn,
} from './dsh-soul/src/memory.js';
import { memoryView } from './dsh-soul/src/graph-memory.js';
import { ingest, searchIndex } from './dsh-soul/src/span-index.js';
import { isCorrection } from './dsh-soul/src/observe.js';
import { turnCounter } from './dsh-soul/src/gate.js';
import { bounded, redact, terms as termSet } from './dsh-soul/src/util.js';

const HOME = process.env.AGY_MEMORY_HOME || process.env.XIAOXI_MEMORY_HOME || path.join(os.homedir(), '.xiaoxi-memory');
const DB_PATH = process.env.SOUL_DB_PATH || path.join(HOME, 'soul', 'evolve.sqlite');
const L0_PATH = path.join(HOME, 'l0_core_memory.json');
const OLLAMA_URL = (process.env.OLLAMA_URL || 'http://127.0.0.1:11434').replace(/\/+$/, '');
const EMBED_MODEL = 'bge-m3';
const DEFAULT_SCOPE =
  process.env.SOUL_SCOPE ||
  'project:0d57f43022c5cf0937c13bf405f60fd271fb166bd0e62c45a18bc0ddd365d3a5';

const L0_CATEGORIES = [
  ['master_profile', '主人画像与生活'],
  ['identity_style', '身份、称呼与说话习惯'],
  ['appearance_pet', '形象、性格与桌宠约定'],
  ['boundaries', '群聊边界与安全红线'],
];

const JUNK_CLAIM_RE =
  /\[自主看B站视频\s|\[观察舱看B站视频\s|\[引用了\s.*的消息|multimedia\.nt\.qq\.com\.cn|gchat\.qpic\.cn|c2cpicdw\.qpic\.cn|\[收到图片已暂存|\[IMAGE:|\[CQ:|\[回复档位|\[可用表情包候选|\[近期网感|\[dsh-soul|\[L0 核心记忆|PID\s*\d+|ECONNRESET|onebot\.json|qq-push\.mjs|memory-card-prompt-qq\.md|ungh\.cc|WindowStyle\s+Hidden|Win32_Process\.Create|127\.0\.0\.1:30[012]\d|DSH\s*服务重启|ws-antigravity/i;

const TOOL_JSON_SPAN_RE =
  /^\s*(?:\[\d{2}-\d{2}\s+\d{2}:\d{2}[^\]]*\]\s*[^:：]{0,20}[:：]\s*)?\{[\s"]*(?:ok|id|started|error|status|key|result|tool|stdout|stderr|pid|items|messages)"\s*:/i;

function isToolJsonSpan(text) {
  const s = String(text || '').trim();
  if (!s) return true;
  if (TOOL_JSON_SPAN_RE.test(s)) return true;
  if (s.startsWith('{') && s.endsWith('}') && (s.includes('"ok":') || s.includes('"key":') || s.includes('"started":'))) {
    return true;
  }
  return false;
}

function isJunkNodeText(text) {
  const s = String(text || '').trim();
  if (!s || s.length < 16) return true;
  if (isToolJsonSpan(s)) return true;
  if (JUNK_CLAIM_RE.test(s)) return true;
  return false;
}

let l0Cache = { mtimeMs: -1, byCat: null };

function loadL0CardText(allowedCategories = null) {
  try {
    if (!fs.existsSync(L0_PATH)) return '';
    const st = fs.statSync(L0_PATH);
    let byCat = l0Cache.byCat;
    if (st.mtimeMs !== l0Cache.mtimeMs || !byCat) {
      const raw = fs.readFileSync(L0_PATH, 'utf8').replace(/^\uFEFF/, '');
      const doc = JSON.parse(raw);
      const items = Array.isArray(doc?.items) ? doc.items : [];
      byCat = new Map(L0_CATEGORIES.map(([k]) => [k, []]));
      for (const it of items) {
        if (!it || typeof it !== 'object') continue;
        const txt = String(it.text || '').replace(/\s+/g, ' ').trim();
        if (!txt) continue;
        const cat = byCat.has(it.category) ? it.category : 'master_profile';
        byCat.get(cat).push(txt);
      }
      l0Cache = { mtimeMs: st.mtimeMs, byCat };
    }
    const allowSet = Array.isArray(allowedCategories) ? new Set(allowedCategories) : null;
    const lines = [];
    for (const [key, title] of L0_CATEGORIES) {
      if (allowSet && !allowSet.has(key)) continue;
      const arr = byCat.get(key) || [];
      if (!arr.length) continue;
      lines.push(`【${title}】`);
      for (const line of arr) lines.push(`- ${line}`);
    }
    return lines.join('\n');
  } catch {
    return '';
  }
}

function isPrivateDmNode(claim, session = '', source = '') {
  const cl = String(claim || '');
  const sess = String(session || '').toLowerCase();
  if (cl.includes('[私聊]') || cl.includes('私聊]')) return true;
  if (sess.includes('private') || sess === 'v2:distill') return true;
  return false;
}

function ensureNodeVecTable(store) {
  try {
    store.db.exec(`
      CREATE TABLE IF NOT EXISTS node_vec (
        node_id TEXT PRIMARY KEY,
        scope TEXT NOT NULL,
        model TEXT NOT NULL,
        dim INTEGER NOT NULL,
        vec BLOB NOT NULL,
        claim_hash TEXT NOT NULL,
        updated_at INTEGER NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_node_vec_scope ON node_vec(scope);
    `);
  } catch {}
}

let ollamaDeadUntil = 0;

async function embedTextBgeM3(text, timeoutMs = 1200) {
  if (Date.now() < ollamaDeadUntil) return null;
  const s = String(text || '').replace(/\s+/g, ' ').trim().slice(0, 900);
  if (!s) return null;
  try {
    const resp = await fetch(`${OLLAMA_URL}/api/embed`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: EMBED_MODEL, input: [s] }),
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const obj = await resp.json();
    const raw = Array.isArray(obj?.embeddings) ? obj.embeddings[0] : obj?.embedding;
    if (!Array.isArray(raw) || raw.length < 128) return null;
    const arr = new Float32Array(raw.length);
    let sumSq = 0;
    for (let i = 0; i < raw.length; i++) {
      const v = Number(raw[i]) || 0;
      arr[i] = v;
      sumSq += v * v;
    }
    const norm = Math.sqrt(sumSq);
    if (norm < 1e-9) return null;
    for (let i = 0; i < arr.length; i++) arr[i] /= norm;
    return arr;
  } catch {
    ollamaDeadUntil = Date.now() + 45_000;
    return null;
  }
}

function blobToFloat32(blob) {
  if (!blob) return null;
  const u8 = blob instanceof Uint8Array ? blob : new Uint8Array(blob);
  if (u8.byteLength < 16 || u8.byteLength % 4 !== 0) return null;
  const aligned = u8.byteOffset % 4 === 0
    ? u8
    : new Uint8Array(u8);
  return new Float32Array(aligned.buffer, aligned.byteOffset, aligned.byteLength / 4);
}

function dotFloat32(a, b) {
  if (!a || !b || a.length !== b.length) return 0;
  let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i] * b[i];
  return s;
}

const HIGH_TRUST_SOURCES = new Set(['v2_distill', 'sleep_consolidate', 'correction']);
const RAW_CHATTER_PREFIX_RE = /^(?:小汐|主人)提到[：:]/;
const VAGUE_REL_TIME_RE = /(?:刚刚|刚才|等会儿?|一会儿|这会儿|今天|昨天|前天|今晚|昨晚)/;
const URL_TEXT_RE = /https?:\/\/\S+/i;
const LINK_QUERY_RE = /(?:github|链接|地址|仓库|url|bv1|b站|视频|网址|项目)/i;

function charBigrams(text) {
  const s = String(text || '').toLowerCase().replace(/[\s\W_]+/gu, '');
  const set = new Set();
  if (s.length <= 2) {
    if (s) set.add(s);
    return set;
  }
  for (let i = 0; i < s.length - 1; i++) set.add(s.slice(i, i + 2));
  return set;
}

function claimOverlapRatio(a, b) {
  const sa = charBigrams(a);
  const sb = charBigrams(b);
  if (!sa.size || !sb.size) return 0;
  let inter = 0;
  for (const x of sa) if (sb.has(x)) inter += 1;
  const jacc = inter / Math.max(1, sa.size + sb.size - inter);
  const contain = inter / Math.max(1, Math.min(sa.size, sb.size));
  return Math.max(jacc, contain * 0.86);
}

function memoryQualityFactor(row, nowMs = Date.now()) {
  const src = String(row?.source || '').trim().toLowerCase();
  const kind = String(row?.kind || 'progress').trim().toLowerCase();
  const txt = String(row?.claim || '');
  let ts = Number(row?.created || 0);
  if (ts > 0 && ts < 1e12) ts *= 1000;
  const ageDays = ts > 0 ? Math.max(0, (nowMs - ts) / 86400000) : 30;

  let q = 0.94;
  if (HIGH_TRUST_SOURCES.has(src)) q = 1.28;
  else if ((kind === 'decision' || kind === 'constraint') && !RAW_CHATTER_PREFIX_RE.test(txt)) q = 1.16;
  else if (src.startsWith('activity_')) q = 1.08;
  else if (!src && RAW_CHATTER_PREFIX_RE.test(txt)) q = 0.76;

  if (!src && ageDays >= 1.0 && VAGUE_REL_TIME_RE.test(txt)) q *= 0.85;

  let rec = 0.92;
  if (ageDays <= 3) rec = 1.10;
  else if (ageDays <= 14) rec = 1.04;
  else if (ageDays <= 45) rec = 0.99;

  return q * rec;
}

function semanticRecallFromDb(store, scope, qVec, { limit = 10, minScore = 0.47 } = {}) {
  if (!qVec) return [];
  try {
    const hasTbl = store.db
      .prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='node_vec'")
      .get();
    if (!hasTbl) return [];
    const nowMs = Date.now();
    const rows = store.db
      .prepare(
        `SELECT n.id, n.kind, n.claim, n.source, n.weight, n.created, n.seen, n.session, v.vec
         FROM node_vec v
         JOIN node n ON n.id = v.node_id AND n.scope = v.scope
         WHERE v.scope = ?
           AND n.state = 'active'
           AND (n.valid_to IS NULL OR n.valid_to = 0)`
      )
      .all(scope);
    const scored = [];
    for (const r of rows) {
      const v = blobToFloat32(r.vec);
      const sim = dotFloat32(qVec, v);
      if (sim >= minScore) {
        const qFactor = memoryQualityFactor(r, nowMs);
        scored.push({
          id: r.id,
          kind: r.kind,
          source: r.source || '',
          claim: r.claim,
          weight: Number(r.weight || 1.0),
          created: Number(r.created || 0),
          seen: Number(r.seen || 0),
          session: r.session || '',
          vecScore: sim,
          rankScore: sim * qFactor,
        });
      }
    }
    scored.sort((a, b) => b.rankScore - a.rankScore);
    return scored.slice(0, limit);
  } catch {
    return [];
  }
}

async function storeNodeVector(store, scope, nodeId, claim) {
  const vec = await embedTextBgeM3(claim, 900);
  if (!vec) return false;
  try {
    ensureNodeVecTable(store);
    const chash = crypto.createHash('sha1').update(String(claim || '')).digest('hex').slice(0, 16);
    const buf = Buffer.from(vec.buffer, vec.byteOffset, vec.byteLength);
    store.db
      .prepare(
        `INSERT INTO node_vec (node_id, scope, model, dim, vec, claim_hash, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(node_id) DO UPDATE SET
           model=excluded.model, dim=excluded.dim, vec=excluded.vec,
           claim_hash=excluded.claim_hash, updated_at=excluded.updated_at`
      )
      .run(nodeId, scope, EMBED_MODEL, vec.length, buf, chash, Date.now());
    return true;
  } catch {
    return false;
  }
}

function openStore() {
  fs.mkdirSync(path.dirname(DB_PATH), { recursive: true });
  const store = new Store(DB_PATH, {
    maxNodes: 2000,
    tieredRetention: true,
    rankedRecall: true,
    adaptiveRecall: true,
  });
  try {
    store.db.exec('PRAGMA busy_timeout=5000;');
  } catch {}
  ensureNodeVecTable(store);
  return store;
}

const BJ_OFFSET_MS = 8 * 3600 * 1000;

function bjParts(ms = Date.now()) {
  const d = new Date(Number(ms) + BJ_OFFSET_MS);
  return {
    yr: d.getUTCFullYear(),
    mo: d.getUTCMonth() + 1,
    da: d.getUTCDate(),
    hh: d.getUTCHours(),
    mm: d.getUTCMinutes(),
    dayNum: Math.floor((Number(ms) + BJ_OFFSET_MS) / 86400000),
  };
}

function nowTimeStr() {
  const p = bjParts(Date.now());
  return `${String(p.mo).padStart(2, '0')}-${String(p.da).padStart(2, '0')} ${String(p.hh).padStart(2, '0')}:${String(p.mm).padStart(2, '0')}`;
}

function formatNodeTimeTag(store, nodeId, claimText) {
  const nowMs = Date.now();
  const nowBj = bjParts(nowMs);
  let evMs = 0;
  let hasClock = true;
  const m = String(claimText || '')
    .trim()
    .match(/^[^\d]{0,10}(202\d)[-/年](\d{1,2})[-/月](\d{1,2})[日号]?(?:\s+(\d{1,2}):(\d{2}))?/);
  if (m) {
    const yr = Number(m[1]),
      mo = Number(m[2]),
      da = Number(m[3]);
    if (m[4] != null && m[5] != null) {
      evMs = Date.UTC(yr, mo - 1, da, Number(m[4]), Number(m[5])) - BJ_OFFSET_MS;
    } else {
      evMs = Date.UTC(yr, mo - 1, da, 12, 0) - BJ_OFFSET_MS;
      hasClock = false;
    }
  }
  if (!evMs && nodeId && store && typeof store.nodeRow === 'function') {
    try {
      const row = store.nodeRow(nodeId);
      let raw = Number(row?.created || row?.recorded_at || 0);
      if (raw > 1e9) {
        if (raw < 1e12) raw *= 1000;
        evMs = raw;
      }
    } catch {}
  }
  if (!evMs || Number.isNaN(evMs)) return '';
  const evBj = bjParts(evMs);
  const rawDeltaSec = (nowMs - evMs) / 1000;
  const dayDiff = nowBj.dayNum - evBj.dayNum;
  const md = `${String(evBj.mo).padStart(2, '0')}-${String(evBj.da).padStart(2, '0')}`;
  const hm = `${String(evBj.hh).padStart(2, '0')}:${String(evBj.mm).padStart(2, '0')}`;
  const h = evBj.hh;
  const period =
    h < 6 ? '凌晨' : h < 9 ? '早上' : h < 12 ? '上午' : h < 14 ? '中午' : h < 18 ? '下午' : h < 20 ? '傍晚' : '晚上';
  if (evMs > nowMs) {
    if (dayDiff === 0) return hasClock ? `今天${period} ${md} ${hm}` : `今天 ${md}`;
    if (dayDiff === -1) return hasClock ? `明天${period} ${md} ${hm}` : `明天 ${md}`;
    if (dayDiff === -2) return hasClock ? `后天${period} ${md} ${hm}` : `后天 ${md}`;
    return hasClock ? `${evBj.yr}-${md} ${hm}` : `${evBj.yr}-${md}`;
  }
  const deltaSec = Math.max(0, rawDeltaSec);
  if (deltaSec < 3600 && hasClock) return `约${Math.max(1, Math.floor(deltaSec / 60))}分钟前 ${md} ${hm}`;
  if (dayDiff <= 0) return hasClock ? `今天${period} ${md} ${hm}` : `今天 ${md}`;
  if (dayDiff === 1) {
    if (hasClock && deltaSec < 10 * 3600 && h >= 18) return `昨晚 ${md} ${hm}`;
    return hasClock ? `昨天${period} ${md} ${hm}` : `昨天 ${md}`;
  }
  if (dayDiff === 2) return hasClock ? `前天${period} ${md} ${hm}` : `前天 ${md}`;
  return `${dayDiff}天前 ${md}`;
}

function cleanSnippet(text, maxBytes = 260) {
  return bounded(redact(String(text || '').replace(/\s+/g, ' ').trim()), maxBytes);
}

function stripBridgeBoilerplate(text) {
  return String(text || '')
    .replace(/\[来源：[^\]]*\]/g, '')
    .replace(/\[本窗口最近聊过的内容[\s\S]*?(?=\n[^-\s]|$)/g, '')
    .replace(/\[跨场景近期动态[\s\S]*?(?=\n[^-\s]|$)/g, '')
    .replace(/\[回复档位[\s\S]*$/m, '')
    .replace(/\[时间[:：][^\]]*\]/g, '')
    .replace(/\[引用了\s+[^\]]+?的消息：[\s\S]*?”\]/g, '')
    .replace(/\[合并转发(?:的聊天)?记录[^\]]*\][\s\S]{0,600}/g, '')
    .replace(/\[收到图片已暂存至本地[^\]]*\]/g, '')
    .replace(/\[图片:\s*https?:\/\/[^\]]+\]/g, '')
    .replace(/https?:\/\/(?:multimedia\.nt\.qq\.com\.cn|gchat\.qpic\.cn|c2cpicdw\.qpic\.cn)\S*/gi, '')
    .replace(/（@了你）/g, '')
    .replace(/\[IMAGE:\s*[^\]]+\]/g, '')
    .replace(/\[可用表情包候选[^\]]*\][\s\S]*$/m, '')
    .replace(/\[近期网感[^\]]*\][\s\S]*$/m, '')
    .replace(/\[dsh-soul[^\]]*\][\s\S]*$/m, '')
    .replace(/\[L0 核心记忆[^\]]*\][\s\S]*$/m, '')
    .trim();
}

function cleanForNode(text, actorLabel) {
  const s = stripBridgeBoilerplate(text)
    .replace(/^\[(?:\d{2}-\d{2}\s+)?(?:\d{2}:\d{2}\s+)?(?:私聊|群聊[^\]]*|自主活动[^\]]*|GitHub[^\]]*|自主分享[^\]]*)\]\s*/g, '')
    .replace(/^(?:小汐|主人|对方)[:：]\s*/g, '')
    .replace(/(?<![别老他她某主])人家/g, '小汐')
    .replace(/[～~]+/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  if (!s || s.length < 18 || /^[\[\]图片表情\W]+$/u.test(s)) return '';
  if (isJunkNodeText(s)) return '';
  return actorLabel ? `${actorLabel}提到：${s}` : s;
}

function makeTurnEvents(startSeq, ev) {
  const ts = nowTimeStr();
  const scopeTag = ev.sourceTag === 'auto'
    ? '自主见闻'
    : ev.kind === 'group'
      ? `群聊${ev.groupId || ''}`
      : '私聊';
  const sender = ev.sender || '主人';
  const events = [];

  const cleanUser = stripBridgeBoilerplate(ev.userText);
  if (cleanUser && !isToolJsonSpan(cleanUser)) {
    events.push({
      seq: startSeq + events.length,
      type: 'user/message',
      data: {
        source: { kind: ev.isOwner ? 'user' : 'peer' },
        message: { content: `[${ts} ${scopeTag}] ${sender}: ${cleanUser}` },
      },
    });
  }

  const cleanReply = stripBridgeBoilerplate(ev.botReply);
  if (cleanReply && !isToolJsonSpan(cleanReply)) {
    events.push({
      seq: startSeq + events.length,
      type: 'assistant/message',
      data: {
        message: { content: `[${ts} ${scopeTag}] 小汐: ${cleanReply}` },
      },
    });
  }

  return events;
}

function buildFirstTurnCard(store, scope, sid, cues, turn, handoff, reqKind = 'private') {
  const isGroup = reqKind === 'group';
  const l0Text = loadL0CardText(isGroup ? ['identity_style', 'boundaries'] : null);
  if (!l0Text) {
    if (isGroup) return '';
    return projectionText(store, scope, 1100, {
      sessionId: sid,
      dynamics: true,
      promote: true,
      cues,
      turn,
    });
  }

  const sections = [l0Text];

  // 真实主人私聊交接（群聊绝不注入私聊交接）
  if (!isGroup && handoff?.claim && !isToolJsonSpan(handoff.claim) && !JUNK_CLAIM_RE.test(handoff.claim)) {
    sections.push(`【上次主人对话交接】\n- ${cleanSnippet(handoff.claim, 220)}`);
  }

  // 最近 4 条高价值 L1 动态（Memory V2.5：优先精炼决定/事实，排除已失效 valid_to 节点与原始水聊；群聊严格隔离私聊节点）
  try {
    const recentRows = store.db
      .prepare(
        `SELECT id, kind, source, session, claim FROM node
         WHERE scope=? AND state='active'
           AND (valid_to IS NULL OR valid_to = 0)
           AND kind IN ('progress','decision')
         ORDER BY
           CASE
             WHEN source IN ('v2_distill','sleep_consolidate','correction') THEN 0
             WHEN kind='decision' THEN 1
             ELSE 2
           END ASC,
           created DESC
         LIMIT 30`
      )
      .all(scope);
    const recentLines = [];
    const seenRecent = [];
    for (const r of recentRows) {
      if (recentLines.length >= 4) break;
      if (isGroup && isPrivateDmNode(r.claim, r.session, r.source)) continue;
      const cl = cleanSnippet(r.claim, 165);
      if (!cl || JUNK_CLAIM_RE.test(cl)) continue;
      if (seenRecent.some((ex) => claimOverlapRatio(cl, ex) >= 0.72)) continue;
      seenRecent.push(cl);
      const tTag = formatNodeTimeTag(store, r.id, cl);
      recentLines.push(`- [${tTag || '近期'}] ${cl}`);
    }
    if (recentLines.length) {
      sections.push(`【近期重要记忆摘录】\n${recentLines.join('\n')}`);
    }
  } catch {}

  return sections.join('\n\n');
}

function sceneMatchScore(text, reqKind, reqGroupId) {
  const s = String(text || '');
  if (reqKind === 'group') {
    if (reqGroupId && s.includes(`群聊${reqGroupId}`)) return 1.18;
    if (s.includes('[私聊]') || s.includes('私聊]')) return 0.72; // 群聊尽量不泄私聊细节
    return 1.0;
  }
  // 私聊优先私聊记忆，也允许正常聊起群聊趣事
  if (s.includes('私聊]')) return 1.08;
  return 1.0;
}

async function handleContext(payload, sharedStore = null) {
  const store = sharedStore || openStore();
  try {
    const scope = String(payload.scope || DEFAULT_SCOPE);
    const sid = String(payload.sessionId || payload.conversationKey || 'qq:private:100000001');
    const reqKind = String(payload.kind || (sid.includes('group:') ? 'group' : 'private'));
    const reqGroupId = String(payload.groupId || '');
    const query = String(payload.query || '').trim();
    const isFirstTurn = Boolean(payload.isFirstTurn);
    const turn = turnCounter(store, scope).get();

    if (query) {
      try {
        noteUse(store, scope, { text: query, source: 'cue', turn });
      } catch {}
    }

    const cues = query ? cuesOf(query) : null;
    const handoff = handoffFor(store, scope);

    let card = '';
    if (isFirstTurn) {
      card = buildFirstTurnCard(store, scope, sid, cues, turn, handoff, reqKind);
    }

    const recallLines = [];
    const seenTexts = new Set();
    const qTerms = termSet(query);

    if (query && (qTerms.length >= 2 || query.length >= 4)) {
      const dynamicsView = memoryView(store, scope, {
        now: Date.now(),
        cues,
        turn,
      });
      const graph = recall(store, scope, query, {
        limit: 6,
        turn,
        dynamicsView,
      });

      // 并行可选 bge-m3 向量召回（超时 1200ms 自动跳过，通常 < 60ms）
      const qVec = await embedTextBgeM3(query, 1200);
      const vecHits = qVec ? semanticRecallFromDb(store, scope, qVec, { limit: 12, minScore: 0.47 }) : [];

      // Memory V2.5: 融合 BM25/图谱命中 与 bge-m3 语义命中，加入双时间 valid_to 过滤 + 信源质量/时效复合重排 + 分槽防刷屏
      const nowMs = Date.now();
      const wantsLinks = LINK_QUERY_RE.test(query);
      const metaStmt = store.db.prepare(
        'SELECT source, session, created, valid_to, state FROM node WHERE scope=? AND id=?'
      );
      const nodeMetaCache = new Map();
      const getNodeMeta = (id) => {
        if (nodeMetaCache.has(id)) return nodeMetaCache.get(id);
        let row = null;
        try {
          row = metaStmt.get(scope, id) || null;
        } catch {}
        nodeMetaCache.set(id, row);
        return row;
      };

      const fusedMap = new Map();
      const addCandidate = (item, rank, channel, bonus = 1.0) => {
        if (!item?.id || !item?.claim) return;
        if (JUNK_CLAIM_RE.test(item.claim)) return;
        const meta = getNodeMeta(item.id);
        if (meta && (meta.state !== 'active' || Number(meta.valid_to || 0) > 0)) return;
        const effSession = item.session != null ? item.session : (meta?.session || '');
        const effSource = item.source != null ? item.source : (meta?.source || '');
        if (reqKind === 'group' && isPrivateDmNode(item.claim, effSession, effSource)) return;
        const effRow = {
          kind: item.kind || 'progress',
          source: effSource,
          claim: item.claim,
          created: item.created || Number(meta?.created || 0),
        };
        const qFactor = memoryQualityFactor(effRow, nowMs);
        const rrf = (1 / (30 + rank)) * bonus * qFactor * sceneMatchScore(item.claim, reqKind, reqGroupId);
        const prev = fusedMap.get(item.id);
        if (prev) {
          prev.rrf += rrf;
          if (channel === 'vec') prev.vecScore = item.vecScore;
          if (!prev.channels.includes(channel)) prev.channels.push(channel);
        } else {
          fusedMap.set(item.id, {
            id: item.id,
            kind: effRow.kind,
            source: effRow.source,
            claim: item.claim,
            rrf,
            vecScore: item.vecScore || 0,
            channels: [channel],
          });
        }
      };

      (graph.hits || []).forEach((hit, idx) => addCandidate(hit, idx + 1, 'graph', 1.0));
      vecHits.forEach((vh, idx) => addCandidate(vh, idx + 1, 'vec', vh.vecScore >= 0.62 ? 1.25 : 1.0));

      const allRanked = [...fusedMap.values()].sort((a, b) => b.rrf - a.rrf);
      // Hindsight 分槽精选：先保底纳入最多 2 条高信源精炼决定/事实，再按综合分补足至 6 条；限制非链接查询的旧链接水句 ≤ 1 条
      const mergedHits = [];
      const pickedIds = new Set();
      let rawUrlCount = 0;
      const tryPick = (cand) => {
        if (pickedIds.has(cand.id)) return false;
        const isRawUrl = !cand.source && URL_TEXT_RE.test(cand.claim);
        if (isRawUrl && !wantsLinks && rawUrlCount >= 1) return false;
        if (mergedHits.some((ex) => claimOverlapRatio(cand.claim, ex.claim) >= 0.72)) return false;
        pickedIds.add(cand.id);
        if (isRawUrl) rawUrlCount += 1;
        mergedHits.push(cand);
        return true;
      };
      for (const c of allRanked) {
        if (mergedHits.length >= 2) break;
        if (HIGH_TRUST_SOURCES.has(String(c.source || '').toLowerCase()) || c.kind === 'decision') {
          tryPick(c);
        }
      }
      for (const c of allRanked) {
        if (mergedHits.length >= 6) break;
        tryPick(c);
      }

      for (const hit of mergedHits) {
        const claim = cleanSnippet(hit.claim, 185);
        if (!claim || seenTexts.has(claim)) continue;
        seenTexts.add(claim);
        const tTag = formatNodeTimeTag(store, hit.id, claim);
        const isDistilled = HIGH_TRUST_SOURCES.has(String(hit.source || '').toLowerCase());
        const modeTag = isDistilled
          ? (hit.kind === 'decision' ? '决定' : '记忆')
          : (hit.channels.includes('vec') && !hit.channels.includes('graph') ? '语义' : hit.kind);
        recallLines.push(`- [${modeTag}${tTag ? ` · ${tTag}` : ''}] ${claim}`);
      }

      for (const nb of (graph.neighbours || []).slice(0, 2)) {
        const nbMeta = getNodeMeta(nb.id);
        if (nbMeta && (nbMeta.state !== 'active' || Number(nbMeta.valid_to || 0) > 0)) continue;
        if (reqKind === 'group' && isPrivateDmNode(nb.claim, nb.session || nbMeta?.session, nb.source || nbMeta?.source)) continue;
        const claim = cleanSnippet(nb.claim, 160);
        if (!claim || seenTexts.has(claim) || JUNK_CLAIM_RE.test(claim)) continue;
        seenTexts.add(claim);
        const tTag = formatNodeTimeTag(store, nb.id, claim);
        recallLines.push(`- [关联${tTag ? ` · ${tTag}` : ''}] ${claim}`);
      }

      // L2 原话补位（强制屏蔽 1,337+ 条工具返回值 JSON，并做私聊/群聊过滤）
      if (mergedHits.length < 3) {
        const found = searchIndex(store, scope, query, {
          limit: 8,
          maxBytes: 2400,
          maxSpanBytes: 420,
          sessionId: sid,
        });
        const cleanSpans = (found.spans || [])
          .filter((sp) => sp?.text && !isToolJsonSpan(sp.text) && !JUNK_CLAIM_RE.test(sp.text))
          .filter((sp) => !(reqKind === 'group' && isPrivateDmNode(sp.text, sp.session || '')))
          .slice(0, 3);
        for (const sp of cleanSpans) {
          const snippet = cleanSnippet(sp.text, 240);
          if (!snippet || seenTexts.has(snippet)) continue;
          seenTexts.add(snippet);
          const tag = sp.current ? '本会话原话' : '历史原话';
          recallLines.push(`- [${tag}] ${snippet}`);
        }
      }
    }

    return {
      ok: true,
      scope,
      turn,
      card: card || '',
      handoff: reqKind === 'group' ? null : (handoff || null),
      recallBlock: recallLines.length ? recallLines.join('\n') : '',
      l0Active: Boolean(loadL0CardText()),
    };
  } finally {
    if (!sharedStore) store.db.close();
  }
}

async function handleRecord(payload, sharedStore = null) {
  const store = sharedStore || openStore();
  try {
    const scope = String(payload.scope || DEFAULT_SCOPE);
    const sid = String(payload.sessionId || payload.conversationKey || 'qq:private:100000001');
    const userText = String(payload.userText || '').trim();
    const botReply = String(payload.botReply || '').trim();
    const isAuto = Boolean(payload.skipHandoff) || payload.sourceTag === 'auto';
    if (!userText && !botReply) return { ok: true, skipped: true };

    const tc = turnCounter(store, scope);
    tc.bump();
    const turn = tc.get();

    const startSeq = store.spanWatermark(scope, sid) + 1;
    const events = makeTurnEvents(startSeq, payload);
    if (!events.length) return { ok: true, skipped: true };

    const sessionAdapter = {
      id: sid,
      seq: startSeq + events.length,
      eventAt: (seq) => {
        const idx = seq - startSeq;
        return idx >= 0 && idx < events.length ? events[idx] : null;
      },
    };

    const used = noteTurnUse(store, scope, events, { turn });

    // 写入质检门：剥离引用/图片/提示词壳子，拦截空水话和工具噪音
    const nodeEvents = [];
    const nodeUser = isAuto
      ? ''
      : cleanForNode(payload.userText, payload.isOwner ? '主人' : payload.sender || '群友');
    const nodeBot = cleanForNode(payload.botReply, '小汐');
    if (nodeUser) {
      nodeEvents.push({
        seq: startSeq,
        type: 'user/message',
        data: { source: { kind: payload.isOwner ? 'user' : 'peer' }, message: { content: nodeUser } },
      });
    }
    if (nodeBot) {
      nodeEvents.push({
        seq: startSeq + (nodeUser ? 1 : 0),
        type: 'assistant/message',
        data: { message: { content: nodeBot } },
      });
    }
    const captured = nodeEvents.length
      ? capture(store, scope, nodeEvents, { session: sid, turn, temporal: false })
      : { ids: [], nodes: 0, edges: 0 };

    // 关键防护：绝不允许正则抽取自动 pin=1 成为永久 constraint（长期铁律由 L0 档案统一管控）
    const createdIds = Array.isArray(captured?.ids) ? captured.ids : [];
    for (const cid of createdIds) {
      try {
        const row = store.db
          .prepare('SELECT id, kind, claim, pin FROM node WHERE scope=? AND id=?')
          .get(scope, cid);
        if (!row) continue;
        if (isJunkNodeText(row.claim)) {
          store.db.prepare("UPDATE node SET state='retired', pin=0 WHERE scope=? AND id=?").run(scope, cid);
          continue;
        }
        if (row.kind === 'constraint' || Number(row.pin) > 0) {
          store.db
            .prepare("UPDATE node SET kind='decision', pin=0 WHERE scope=? AND id=?")
            .run(scope, cid);
        }
        // 为新建干净节点补上 bge-m3 向量（若本机 Ollama 在线）
        await storeNodeVector(store, scope, cid, row.claim);
      } catch {}
    }

    const cleanCorrText = stripBridgeBoilerplate(userText);
    const correctionCount = cleanCorrText && cleanCorrText.length >= 6 && isCorrection(cleanCorrText) ? 1 : 0;
    wireTurn(store, scope, {
      used,
      created: createdIds,
      turn,
      outcome: { corrections: correctionCount, toolErrors: 0, complete: true },
    });

    const combinedText = [nodeUser, nodeBot].filter(Boolean).join('\n');
    if (combinedText) driftContext(store, scope, combinedText);
    if (nodeEvents.length && !isAuto) {
      promoteTurn(store, scope, nodeEvents, { max: 1, session: sid });
    }
    const ingested = ingest(store, scope, sessionAdapter);

    // 锁死真实主人私聊 handoff：后台自主看片/GitHub/群聊绝不覆盖主人私聊交接
    const senderStr = String(payload.sender || '');
    const allowHandoff = !isAuto && !senderStr.includes('自主') && Boolean(payload.isOwner) && payload.kind === 'private';
    if (allowHandoff) {
      const handoffParts = [];
      const cleanHandoffUser = stripBridgeBoilerplate(userText);
      const cleanHandoffBot = stripBridgeBoilerplate(botReply);
      if (cleanHandoffUser) handoffParts.push(`主人说:${cleanHandoffUser.replace(/\s+/g, ' ').slice(0, 48)}`);
      if (cleanHandoffBot) handoffParts.push(`小汐回:${cleanHandoffBot.replace(/\s+/g, ' ').slice(0, 64)}`);
      if (handoffParts.length) {
        recordHandoff(store, scope, sid, handoffParts.join(' | '));
      }
    }

    let maintenance = null;
    if (turn % 25 === 0) {
      const merged = mergeDuplicates(store, scope, { limit: 2000 });
      const graph = consolidate(store, scope);
      maintenance = { merged: merged.length, ...graph };
    }

    return {
      ok: true,
      scope,
      turn,
      nodesCreated: captured?.nodes ?? 0,
      edgesCreated: captured?.edges ?? 0,
      spansAdded: ingested?.added ?? 0,
      handoffUpdated: allowHandoff,
      maintenance,
    };
  } finally {
    if (!sharedStore) store.db.close();
  }
}

async function handleRecall(payload, sharedStore = null) {
  const store = sharedStore || openStore();
  try {
    const scope = String(payload.scope || DEFAULT_SCOPE);
    const sid = String(payload.sessionId || 'qq:private:100000001');
    const query = String(payload.query || '').trim();
    if (!query) return { ok: false, error: 'query 不能为空' };

    const turn = turnCounter(store, scope).get();
    const cues = cuesOf(query);
    const dynamicsView = memoryView(store, scope, { now: Date.now(), cues, turn });
    const graph = recall(store, scope, query, { limit: 6, turn, dynamicsView });
    const qVec = await embedTextBgeM3(query, 1200);
    const vecHits = qVec ? semanticRecallFromDb(store, scope, qVec, { limit: 6, minScore: 0.45 }) : [];

    // 合并展示图谱命中与语义命中
    const seenIds = new Set((graph.hits || []).map((h) => h.id));
    const mergedHits = [...(graph.hits || [])];
    for (const vh of vecHits) {
      if (!seenIds.has(vh.id)) {
        seenIds.add(vh.id);
        mergedHits.push({
          id: vh.id,
          kind: vh.kind,
          claim: vh.claim,
          weight: vh.weight,
          semanticScore: Number(vh.vecScore.toFixed(3)),
        });
      }
    }

    const originals = [];
    for (const hit of mergedHits.slice(0, 3)) {
      if (!hit.source) continue;
      const sp = store.spanAt(scope, hit.source.session, hit.source.seq);
      if (sp?.text && !isToolJsonSpan(sp.text)) {
        originals.push({ ...sp, excerpt: cleanSnippet(sp.text, 300) });
      }
    }

    const found = searchIndex(store, scope, query, {
      limit: Math.max(1, Math.min(10, (Number(payload.k) || 4) * 2)),
      maxBytes: 4200,
      maxSpanBytes: 800,
      sessionId: sid,
    });
    const cleanSpans = (found.spans || [])
      .filter((sp) => sp?.text && !isToolJsonSpan(sp.text))
      .slice(0, Math.max(1, Math.min(6, Number(payload.k) || 4)));

    return {
      ok: true,
      scope,
      query,
      hits: mergedHits.slice(0, 8),
      semanticHits: vecHits.length,
      neighbours: (graph.neighbours || []).slice(0, 6),
      originals,
      spans: cleanSpans,
      coverage: found.coverage,
    };
  } finally {
    if (!sharedStore) store.db.close();
  }
}

function handleStats(payload, sharedStore = null) {
  const store = sharedStore || openStore();
  try {
    const scope = String(payload.scope || DEFAULT_SCOPE);
    let vecCount = 0;
    try {
      vecCount = Number(
        store.db.prepare('SELECT COUNT(*) AS c FROM node_vec WHERE scope=?').get(scope)?.c || 0
      );
    } catch {}
    return {
      ok: true,
      dbPath: DB_PATH,
      scope,
      turn: turnCounter(store, scope).get(),
      handoff: handoffFor(store, scope),
      memory: store.memoryStats(scope),
      graph: store.graphStats(scope),
      spans: store.spanCoverage(scope),
      vectors: vecCount,
      l0Active: Boolean(loadL0CardText()),
    };
  } finally {
    if (!sharedStore) store.db.close();
  }
}

async function runServeMode() {
  const store = openStore();
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  const closeStore = () => {
    try {
      store.db.close();
    } catch {}
  };
  process.on('SIGTERM', () => {
    closeStore();
    process.exit(0);
  });
  process.on('SIGINT', () => {
    closeStore();
    process.exit(0);
  });

  for await (const rawLine of rl) {
    const line = String(rawLine || '').trim();
    if (!line) continue;
    let reqId = null;
    try {
      const msg = JSON.parse(line);
      reqId = msg.id ?? null;
      const c = String(msg.cmd || '').trim();
      const payload = msg.payload && typeof msg.payload === 'object' ? msg.payload : {};
      let result;
      if (c === 'ping') result = { ok: true, pong: true, pid: process.pid };
      else if (c === 'context') result = await handleContext(payload, store);
      else if (c === 'record') result = await handleRecord(payload, store);
      else if (c === 'recall') result = await handleRecall(payload, store);
      else if (c === 'stats') result = handleStats(payload, store);
      else throw new Error(`未知常驻命令: ${c}`);
      process.stdout.write(JSON.stringify({ id: reqId, ok: true, result }) + '\n');
    } catch (err) {
      process.stdout.write(
        JSON.stringify({ id: reqId, ok: false, error: err?.message || String(err) }) + '\n'
      );
    }
  }
  closeStore();
}

async function main() {
  const cmd = process.argv[2] || 'stats';
  if (cmd === 'serve') {
    await runServeMode();
    return;
  }
  const cliArg = process.argv[3];

  let payload = {};
  const needStdin = cmd === 'context' || cmd === 'record' || (cmd === 'recall' && !cliArg);

  if (needStdin && !process.stdin.isTTY) {
    const chunks = [];
    for await (const c of process.stdin) chunks.push(c);
    const stdinStr = Buffer.concat(chunks).toString('utf8').trim();
    if (stdinStr) {
      payload = JSON.parse(stdinStr);
    }
  }

  if (cliArg && !payload.query) {
    payload.query = cliArg;
  }

  let out;
  if (cmd === 'context') out = await handleContext(payload);
  else if (cmd === 'record') out = await handleRecord(payload);
  else if (cmd === 'recall') out = await handleRecall(payload);
  else if (cmd === 'stats') out = handleStats(payload);
  else throw new Error(`未知命令: ${cmd}`);

  process.stdout.write(JSON.stringify(out, null, 2) + '\n');
}

main().catch((err) => {
  console.error(err?.stack || String(err));
  process.exit(1);
});
