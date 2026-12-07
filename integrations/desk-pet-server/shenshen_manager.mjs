// 深深 105 动作库管理器：读取 catalog、勾选同步至 pack/shenshen-actions/额外动作拓展、按需从 Gitee 分片拉取动作包
import { existsSync, mkdirSync, readFileSync, writeFileSync, copyFileSync, readdirSync, rmSync, createWriteStream } from 'node:fs';
import { createHash } from 'node:crypto';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';

export const SHENSHEN_LIB_PARTS = [
  { idx: 1, name: 'lib-1', modules: 13, mb: 47.4, bytes: 49678723, sha256: 'd7a9df29f08fe4b4e9e2d8c497dac4c6b1ec0fcb0d7ca0caafbd31baf2009bbb', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-1.tgz' },
  { idx: 2, name: 'lib-2', modules: 13, mb: 45.9, bytes: 48084515, sha256: '0fae5cc019abfed16141cbb04b5f53336ef18061550c064d837f67e72550920f', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-2.tgz' },
  { idx: 3, name: 'lib-3', modules: 13, mb: 45.8, bytes: 48050776, sha256: '4879caacca4834bd7aff4eb9a114f67f7f038e8d81dc82f64a5a36964ab6a6a5', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-3.tgz' },
  { idx: 4, name: 'lib-4', modules: 13, mb: 46.0, bytes: 48248312, sha256: 'd8b95e7ad16a028371c8315de54d9e27c4ce9793ed570d1074ec4d1f140a90aa', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-4.tgz' },
  { idx: 5, name: 'lib-5', modules: 13, mb: 45.9, bytes: 48134343, sha256: 'e1502cec9b2474c919b60f32510d0b5c93b759a5a7f17b37ca25992752cf2722', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-5.tgz' },
  { idx: 6, name: 'lib-6', modules: 13, mb: 45.8, bytes: 48027441, sha256: '98d127bbd498a036c067f0414102bacb4ca2a7700bb703570d9e5dd10353f99e', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-6.tgz' },
  { idx: 7, name: 'lib-7', modules: 13, mb: 45.8, bytes: 48043684, sha256: '55535088cda6bd06744ee80242a714fcbc8eb4c9ad20d0444258f94013eca9d4', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-7.tgz' },
  { idx: 8, name: 'lib-8', modules: 14, mb: 47.5, bytes: 49850903, sha256: 'f530a995ce411212817f8653d8417d8b9723bafbd5e5b2a90a6d47a6daa95cfd', url: 'https://gitee.com/Daniele-WOLF-Holo/shenshen-actions/releases/download/library/lib-8.tgz' },
];

const STATE_ONLY_IDS = new Set(['state-idle', 'state-walk', 'state-drag', 'look-around']);
const REACTION_IDS = new Set(['cheer-wave', 'cheer-hop', 'tickle-giggle', 'shy-startle', 'tsun-pout', 'curtsy', 'spin-show', 'startle']);
// 这些特殊状态/节日/负面片段保留可点名触发，但排除出待机随机轮播，避免大白天突然自己打盹、气急败坏或过圣诞节
const NO_RANDOM_VARIETY_IDS = new Set([
  'nap', 'doze-startle', 'yawn', 'rage-quit', 'work-sigh', 'startle', 'tsun-pout',
  'balance-broke', 'balance-empty', 'balance-frown', 'balance-full', 'balance-jingle', 'balance-normal',
  'christmas-tree', 'chrysanthemum', 'jack-o-lantern', 'lion-dance', 'mooncake',
  'qixi-needle', 'red-envelope', 'river-lantern', 'sky-lantern', 'snowman', 'write-fu',
  'eat-chongyang', 'eat-laba', 'eat-niangao', 'eat-qingtuan', 'eat-tangyuan', 'eat-zongzi',
  'work-cheer', 'work-filing', 'work-pace', 'work-thinking', 'work-typing',
]);

export function createShenshenManager({ packDir, libraryDir, catalogPath, log = () => {} }) {
  const extDir = join(packDir, '额外动作拓展');
  const dlState = {
    running: false,
    doneParts: 0,
    totalParts: 0,
    currentPart: '',
    error: '',
    finishedAt: 0,
  };

  function readCatalog() {
    try {
      return JSON.parse(readFileSync(catalogPath, 'utf8'));
    } catch {
      return { count: 0, categories: [], actions: [] };
    }
  }

  function readEnabledList() {
    try {
      const arr = JSON.parse(readFileSync(join(extDir, 'index.json'), 'utf8'));
      return Array.isArray(arr) ? arr : [];
    } catch {
      return [];
    }
  }

  function hasClipInLibrary(cat, id) {
    const dir = join(libraryDir, 'actions', cat, id);
    if (!existsSync(dir)) return false;
    return existsSync(join(dir, 'anim.webp')) || existsSync(join(dir, 'f_0001.webp'));
  }

  function getCatalogState(includeThumbs = false) {
    const cat = readCatalog();
    const enabled = readEnabledList();
    const enabledSet = new Set(enabled.map((e) => e.word || e.id));
    let inLibCount = 0;
    const actions = (cat.actions || [])
      .filter((a) => !STATE_ONLY_IDS.has(a.id))
      .map((a) => {
        const inLib = hasClipInLibrary(a.category, a.id);
        if (inLib) inLibCount++;
        return {
          id: a.id,
          zh: a.zh || a.id,
          category: a.category,
          catZh: a.catZh || a.category,
          seconds: a.seconds || 6,
          reaction: Boolean(a.reaction || REACTION_IDS.has(a.id)),
          inLibrary: inLib,
          enabled: enabledSet.has(a.id),
          ...(includeThumbs && a.thumb ? { thumb: a.thumb } : {}),
        };
      });
    return {
      ok: true,
      total: actions.length,
      inLibraryCount: inLibCount,
      enabledCount: enabled.length,
      enabledIds: [...enabledSet],
      categories: cat.categories || [],
      actions,
      download: { ...dlState },
    };
  }

  function saveEnabledActions(ids) {
    const reqIds = [...new Set((ids || []).map((x) => String(x || '').trim()).filter((x) => x && !STATE_ONLY_IDS.has(x)))];
    const cat = readCatalog();
    const byId = new Map((cat.actions || []).map((a) => [a.id, a]));

    mkdirSync(extDir, { recursive: true });
    // Remove unselected clip dirs inside extDir
    const wantedPaths = new Set();
    const entries = [];
    const vocab = [];

    for (const id of reqIds) {
      const meta = byId.get(id);
      if (!meta) continue;
      const category = meta.category;
      const srcDir = join(libraryDir, 'actions', category, id);
      if (!existsSync(srcDir)) continue;
      const dstDir = join(extDir, category, id);
      mkdirSync(dstDir, { recursive: true });
      wantedPaths.add(`${category}/${id}`);

      for (const fname of readdirSync(srcDir)) {
        if (fname === 'action.json' || fname === 'anim.webp' || fname === 'preview.webp' || /^f_\d+\.webp$/i.test(fname)) {
          const dstFile = join(dstDir, fname);
          if (!existsSync(dstFile)) {
            copyFileSync(join(srcDir, fname), dstFile);
          }
        }
      }
      const hasAnim = existsSync(join(dstDir, 'anim.webp'));
      const frames = Number(meta.frames || 240);
      const fps = Number(meta.fps || 24);
      const seconds = Number(meta.seconds || (frames / Math.max(1, fps)).toFixed(3));
      entries.push({
        word: id,
        clip: `额外动作拓展/${category}/${id}`,
        frames,
        fps,
        seconds,
        name: meta.zh || id,
        category,
        anim: hasAnim,
        noMirror: Boolean(meta.noMirror),
        reaction: Boolean(meta.reaction || REACTION_IDS.has(id)),
        random: !NO_RANDOM_VARIETY_IDS.has(id),
      });
      vocab.push({
        id,
        kind: 'motion',
        names: { zh: [meta.zh || id, id], en: [id] },
        seconds,
      });
    }

    // Prune unchecked action folders inside extDir
    for (const catEntry of readdirSync(extDir, { withFileTypes: true })) {
      if (!catEntry.isDirectory()) continue;
      const catPath = join(extDir, catEntry.name);
      for (const actEntry of readdirSync(catPath, { withFileTypes: true })) {
        if (!actEntry.isDirectory()) continue;
        if (!wantedPaths.has(`${catEntry.name}/${actEntry.name}`)) {
          try { rmSync(join(catPath, actEntry.name), { recursive: true, force: true }); } catch { /* ignore */ }
        }
      }
    }

    writeFileSync(join(extDir, 'index.json'), JSON.stringify(entries, null, 2), 'utf8');
    writeFileSync(join(extDir, 'index.js'), `export default ${JSON.stringify(entries, null, 2)};\n`, 'utf8');

    // Sync figure.json vocab
    const fjPath = join(packDir, 'figure.json');
    if (existsSync(fjPath)) {
      const fj = JSON.parse(readFileSync(fjPath, 'utf8'));
      fj.vocab = vocab;
      writeFileSync(fjPath, JSON.stringify(fj, null, 2), 'utf8');
    }

    log(`shenshen actions saved: ${entries.length} enabled`);
    return { ok: true, enabledCount: entries.length, enabledIds: entries.map((e) => e.word) };
  }

  function pickActionForCategory(preferredCats = []) {
    const enabled = readEnabledList();
    if (!enabled.length) return null;
    for (const cat of preferredCats) {
      const pool = enabled.filter((e) => e.category === cat);
      if (pool.length) return pool[Math.floor(Math.random() * pool.length)].word;
    }
    return enabled[Math.floor(Math.random() * enabled.length)].word;
  }

  function pickPreferredAction(preferredIds = [], fallbackCats = []) {
    const enabled = readEnabledList();
    if (!enabled.length) return null;
    const enabledSet = new Set(enabled.map((e) => e.word || e.id));
    const hits = (preferredIds || []).filter((id) => enabledSet.has(id));
    if (hits.length) return hits[Math.floor(Math.random() * hits.length)];
    if (fallbackCats && fallbackCats.length) return pickActionForCategory(fallbackCats);
    return null;
  }

  function getEnabledSet() {
    return new Set(readEnabledList().map((e) => e.word || e.id));
  }

  async function verifyTarEntries(tgzPath) {
    const listing = await new Promise((resolve, reject) => {
      const p = spawn('tar.exe', ['-tzf', tgzPath], { windowsHide: true });
      let out = '', err = '';
      p.stdout?.on('data', (d) => { out += String(d); });
      p.stderr?.on('data', (d) => { err += String(d); });
      p.on('exit', (code) => (code === 0 ? resolve(out) : reject(new Error(err || `tar list exit ${code}`))));
      p.on('error', reject);
    });
    for (const rawLine of listing.split(/\r?\n/)) {
      const entry = rawLine.trim();
      if (!entry) continue;
      if (entry.startsWith('/') || entry.startsWith('\\') || /^[A-Za-z]:/.test(entry) || entry.split(/[\\/]+/).includes('..')) {
        throw new Error(`unsafe tar entry rejected: ${entry}`);
      }
    }
  }

  async function extractTgz(tgzPath, targetDir) {
    await verifyTarEntries(tgzPath);
    mkdirSync(targetDir, { recursive: true });
    await new Promise((resolve, reject) => {
      const p = spawn('tar.exe', ['-xzf', tgzPath, '-C', targetDir], { windowsHide: true });
      let err = '';
      p.stderr?.on('data', (d) => { err += String(d); });
      p.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(err || `tar exit ${code}`))));
      p.on('error', reject);
    });
    // npm tgz wraps contents under package/actions/... -> hoist into libraryDir/actions/
    const pkgActions = join(targetDir, 'package', 'actions');
    if (existsSync(pkgActions)) {
      const dstActions = join(libraryDir, 'actions');
      mkdirSync(dstActions, { recursive: true });
      for (const catEnt of readdirSync(pkgActions, { withFileTypes: true })) {
        if (!catEnt.isDirectory()) continue;
        const srcCat = join(pkgActions, catEnt.name);
        const dstCat = join(dstActions, catEnt.name);
        mkdirSync(dstCat, { recursive: true });
        for (const actEnt of readdirSync(srcCat, { withFileTypes: true })) {
          if (!actEnt.isDirectory()) continue;
          const srcAct = join(srcCat, actEnt.name);
          const dstAct = join(dstCat, actEnt.name);
          mkdirSync(dstAct, { recursive: true });
          for (const fn of readdirSync(srcAct)) {
            if (fn === 'action.json' || fn === 'anim.webp' || fn === 'preview.webp' || /^f_\d+\.webp$/i.test(fn)) {
              copyFileSync(join(srcAct, fn), join(dstAct, fn));
            }
          }
        }
      }
      try { rmSync(join(targetDir, 'package'), { recursive: true, force: true }); } catch { /* ignore */ }
    }
  }

  function startDownload(partIndices = null, onComplete = null) {
    if (dlState.running) return { ok: false, error: '动作库正在下载中，请稍候', download: { ...dlState } };
    const parts = Array.isArray(partIndices) && partIndices.length
      ? SHENSHEN_LIB_PARTS.filter((p) => partIndices.includes(p.idx))
      : [...SHENSHEN_LIB_PARTS];
    if (!parts.length) return { ok: false, error: '未选择有效分片' };

    dlState.running = true;
    dlState.doneParts = 0;
    dlState.totalParts = parts.length;
    dlState.currentPart = parts[0].name;
    dlState.error = '';

    const tmpRoot = join(libraryDir, '_tmp_dl');
    mkdirSync(tmpRoot, { recursive: true });

    (async () => {
      try {
        for (const part of parts) {
          dlState.currentPart = `${part.name} (${part.mb}MB)`;
          log(`downloading ${part.url}`);
          const resp = await fetch(part.url, {
            redirect: 'follow',
            signal: AbortSignal.timeout(180000),
            headers: { 'User-Agent': 'xiaoxi-desk-pet/1.0' },
          });
          if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status} for ${part.name}`);
          const tgzFile = join(tmpRoot, `${part.name}.tgz`);
          const maxBytes = (part.bytes ? part.bytes + 1024 * 1024 : 90 * 1024 * 1024);
          let gotBytes = 0;
          const hasher = createHash('sha256');
          const guardStream = new Transform({
            transform(chunk, _enc, cb) {
              gotBytes += chunk.length;
              if (gotBytes > maxBytes) return cb(new Error(`archive size limit exceeded for ${part.name}`));
              hasher.update(chunk);
              cb(null, chunk);
            },
          });
          await pipeline(resp.body, guardStream, createWriteStream(tgzFile));
          if (part.sha256) {
            const actual = hasher.digest('hex');
            if (actual !== part.sha256) {
              try { rmSync(tgzFile, { force: true }); } catch { /* ignore */ }
              throw new Error(`sha256 mismatch for ${part.name}`);
            }
          }
          const stageDir = join(tmpRoot, `stage_${part.idx}`);
          await extractTgz(tgzFile, stageDir);
          try { rmSync(tgzFile, { force: true }); } catch { /* ignore */ }
          try { rmSync(stageDir, { recursive: true, force: true }); } catch { /* ignore */ }
          dlState.doneParts++;
        }
        dlState.currentPart = '全部完成';
        dlState.finishedAt = Date.now();
        log(`shenshen library download finished (${parts.length} parts)`);
        if (typeof onComplete === 'function') onComplete();
      } catch (e) {
        dlState.error = String(e?.message || e);
        log(`shenshen download error: ${dlState.error}`);
      } finally {
        dlState.running = false;
      }
    })();

    return { ok: true, download: { ...dlState } };
  }

  return {
    getCatalogState,
    saveEnabledActions,
    pickActionForCategory,
    pickPreferredAction,
    getEnabledSet,
    startDownload,
    getDownloadState: () => ({ ...dlState }),
  };
}
