import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)));
const require = createRequire(
  path.join(root, '..', 'xiaoxi-wallpaper', 'package.json'),
);
const { build } = require('esbuild');

// 1. Bundle src/main.mjs -> app.js (IIFE so file:// CEF never hits ES module CORS!)
await build({
  entryPoints: [path.join(root, 'src', 'main.mjs')],
  bundle: true,
  format: 'iife',
  target: 'chrome100',
  outfile: path.join(root, 'app.js'),
  minify: true,
  sourcemap: false,
});

// Verify loopback-only network usage
const js = await fs.readFile(path.join(root, 'app.js'), 'utf8');
const urls = js.match(/https?:\/\/[^\s"'`<>\\)]+/g) || [];
const nonLocal = urls.filter((u) => !/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/.test(u));
if (nonLocal.length) {
  throw new Error(`Unexpected external URL in bundle: ${nonLocal.join(', ')}`);
}

// 2. Generate local-bridge.js from ~/.xiaoxi-memory/wallpaper_bridge_token.txt (never committed)
let token = String(process.env.XIAOXI_WALLPAPER_TOKEN || '').trim();
if (!token) {
  try {
    token = (
      await fs.readFile(path.join(os.homedir(), '.xiaoxi-memory', 'wallpaper_bridge_token.txt'), 'utf8')
    ).trim();
  } catch {}
}
const bridgeJs = `window.__XIAOXI_BRIDGE_CONFIG=${JSON.stringify({
  endpoint: 'http://127.0.0.1:3018',
  token,
})};\n`;
await fs.writeFile(path.join(root, 'local-bridge.js'), bridgeJs, 'utf8');

// 3. Copy clean runtime files into Wallpaper Engine myprojects/xiaoxi_rain_daily_2k
const weTarget = path.join(
  'D:\\SteamLibrary\\steamapps\\common\\wallpaper_engine\\projects\\myprojects',
  'xiaoxi_rain_daily_2k',
);
await fs.mkdir(path.join(weTarget, 'assets', 'scenes'), { recursive: true });

for (const file of ['index.html', 'style.css', 'app.js', 'local-bridge.js', 'project.json', 'preview.gif']) {
  await fs.copyFile(path.join(root, file), path.join(weTarget, file));
}
await fs.copyFile(
  path.join(root, 'assets', 'ambient.ogg'),
  path.join(weTarget, 'assets', 'ambient.ogg'),
);
await fs.copyFile(
  path.join(root, 'assets', 'poster.jpg'),
  path.join(weTarget, 'assets', 'poster.jpg'),
);
for (const scene of ['coding.webm', 'eating.webm', 'sleeping.webm', 'staring.webm', 'peeking.webm', 'full.webm']) {
  await fs.copyFile(
    path.join(root, 'assets', 'scenes', scene),
    path.join(weTarget, 'assets', 'scenes', scene),
  );
}
// Clean up legacy .mp4 files from WE target so folder stays lean
for (const oldScene of ['coding.mp4', 'eating.mp4', 'sleeping.mp4', 'staring.mp4', 'peeking.mp4', 'full.mp4']) {
  await fs.rm(path.join(weTarget, 'assets', 'scenes', oldScene), { force: true });
}

console.log(`Built app.js (${js.length} bytes) and synced xiaoxi_rain_daily_2k to Wallpaper Engine!`);
