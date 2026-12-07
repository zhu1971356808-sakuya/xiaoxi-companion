import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

/**
 * Tidelight Town v3 — 2.5D HD-2D Layered Anime Art Stage (汐光浮屿 · 香草社/十三机兵级唯美横版星夜舞台)
 * - 11 unified 2K hand-painted Japanese anime architectural artworks (color + extracted warm/cyan emissive glow + Scharr normal relief)
 *   placed at multi-depth 3D parallax planes (Far Misty Castle Skyline -> Continuous Gothic Townhouses -> 9 Hero Landmarks)
 * - True 3D sculpted Stone Arch Bridge (clean Gothic masonry), cobblestone boulevard, curving starry brooks & ocean,
 *   3D rotating astrolabe rings, floating clickable Ether Crystal, live MuMu 12 & Bilibili screens, volumetric lighthouse moonbeam,
 *   and 3 wide 2.5D interiors with diagonal God Rays & 3D Interactive Memory Constellation!
 */
export const LANDMARKS = [
  {
    id: 'cottage',
    name: '★ 鱼鱼小屋',
    shortDesc: '温馨童话坡顶屋 · 桌宠窝与独处手账日记',
    icon: '🏡',
    x: -76.0,
    z: 0.4,
    camZ: 21.5,
    camY: 4.1,
    lookY: 3.2,
    tabs: [
      { id: 'cabin', label: '🏡 鱼鱼窝 · 桌宠' },
      { id: 'sanctuary', label: '📔 独处手账' },
    ],
    interior: 'cottage',
  },
  {
    id: 'arcade',
    name: '霓虹电玩亭',
    shortDesc: '实时投屏小汐的 MuMu 12 游戏实况与操控',
    icon: '🎮',
    x: -56.0,
    z: 0.8,
    camZ: 18.8,
    camY: 3.5,
    lookY: 2.9,
    tabs: [
      { id: 'phone', label: '📱 小汐的手机 / 游戏直播' },
    ],
    interior: null,
  },
  {
    id: 'mill',
    name: '水车磨坊',
    shortDesc: '以太晶石动力水车 · 云端算力开关与费用',
    icon: '⚙️',
    x: -35.8,
    z: 0.6,
    camZ: 21.8,
    camY: 4.1,
    lookY: 3.3,
    tabs: [
      { id: 'studio', label: '☁️ 云端算力 L4' },
    ],
    interior: null,
  },
  {
    id: 'atelier',
    name: '★ 玻璃画室',
    shortDesc: '哥特鲸鱼彩窗大教堂 · Krea 2 画廊、影像与 ComfyUI',
    icon: '🎨',
    x: -16.0,
    z: 0.6,
    camZ: 29.2,
    camY: 5.7,
    lookY: 6.4,
    tabs: [
      { id: 'gallery', label: '🖼️ 画廊 · 生图' },
      { id: 'video', label: '🎞️ 影像 · 生视频' },
      { id: 'comfy', label: '🎛️ ComfyUI 工作台' },
    ],
    interior: 'atelier',
  },
  {
    id: 'bridge',
    name: '汐光拱桥',
    shortDesc: '小镇中心石拱桥 · 观测站总览与内心剧场',
    icon: '🌊',
    x: 0.0,
    z: 0.2,
    camZ: 22.0,
    camY: 4.5,
    lookY: 3.6,
    tabs: [
      { id: 'home', label: '🏠 首页总览' },
      { id: 'overview', label: '✨ 内心剧场' },
    ],
    interior: null,
  },
  {
    id: 'console',
    name: '星盘凉亭',
    shortDesc: '汐光穹顶凉亭与黄铜星盘 · 作息节律与主动聊天参数',
    icon: '🧭',
    x: 20.0,
    z: 0.5,
    camZ: 21.8,
    camY: 4.2,
    lookY: 3.8,
    tabs: [
      { id: 'prefs', label: '🎚️ 节律调参' },
    ],
    interior: null,
  },
  {
    id: 'cafe',
    name: '海湾邮局',
    shortDesc: '露天放映咖啡馆与红木邮筒 · B站、QQ空间与 GitHub',
    icon: '☕',
    x: 40.0,
    z: 0.6,
    camZ: 21.8,
    camY: 3.9,
    lookY: 3.2,
    tabs: [
      { id: 'bili', label: '📺 B站观影' },
      { id: 'qzone', label: '📮 QQ 空间' },
      { id: 'github', label: '🐙 GitHub 收集' },
    ],
    interior: null,
  },
  {
    id: 'clocktower',
    name: '★ 观星钟楼',
    shortDesc: '星环哥特钟楼与记忆图书馆 · 思考流与记忆图谱',
    icon: '🕰️',
    x: 60.0,
    z: 0.8,
    camZ: 32.0,
    camY: 6.3,
    lookY: 7.9,
    tabs: [
      { id: 'mind', label: '🧠 思维与日志' },
      { id: 'memory', label: '🌌 记忆图谱' },
    ],
    interior: 'clocktower',
  },
  {
    id: 'lighthouse',
    name: '悬崖灯塔',
    shortDesc: '伸向星海的悬崖灯塔与海景凉亭 · 试聊与绝美打卡',
    icon: '🗼',
    x: 84.0,
    z: 0.5,
    camZ: 34.5,
    camY: 7.4,
    lookY: 9.0,
    tabs: [
      { id: 'lab', label: '💬 试聊 · 表情' },
    ],
    interior: null,
  },
];

/**
 * Sample ground/bridge elevation along the 2.5D linear Gothic promenade.
 */
export function samplePromenadeHeight(x, z = 0) {
  if (Math.abs(x) <= 8.2 && Math.abs(z) <= 2.7) {
    const u = x / 8.0;
    return Math.max(0.08, 1.72 * (1.0 - u * u) + 0.10);
  }
  if (x > 70.0) {
    const t = THREE.MathUtils.clamp((x - 70.0) / 10.5, 0, 1);
    const smooth = t * t * (3 - 2 * t);
    return 0.08 + smooth * 2.25;
  }
  return 0.08;
}

/**
 * Sample sculpted backdrop terrain height:
 * - Smooth curving Central Starry Brook under Stone Arch Bridge (x ~ 0)
 * - Smooth curving West Mill Stream running naturally beneath the road & waterwheel (x ~ -41.2, ZERO abrupt rectangular cutout!)
 * - Elevated coastal cliff promontory on the far east (x > 70) sloping down into the starry sea
 */
function sampleBackdropTerrain(x, z) {
  let h = 0.0;
  if (z < -16) {
    h += Math.min(3.0, (-16 - z) * 0.075) + Math.sin(x * 0.08) * 0.45;
  }
  if (x > 70 && x < 98) {
    const t = THREE.MathUtils.clamp((x - 70) / 10.5, 0, 1);
    h += t * t * (3 - 2 * t) * 2.25;
  }
  if (x >= 94) {
    h -= Math.pow((x - 94) / 7.0, 1.5) * 4.2;
  }
  // Central Starry Brook channel running smoothly north-south under the Stone Arch Bridge
  const brookMainDist = Math.abs(x - Math.sin(z * 0.065) * 1.4);
  if (brookMainDist < 6.4) {
    const t = Math.cos((brookMainDist / 6.4) * Math.PI * 0.5);
    h -= t * t * 2.25;
  }
  // Natural curving West Mill Stream flowing continuously from behind the waterwheel out toward the foreground bay!
  const millStreamCenter = -41.4 + Math.sin(z * 0.11 + 0.4) * 1.65;
  const brookMillDist = Math.abs(x - millStreamCenter);
  if (brookMillDist < 4.2) {
    const t = Math.cos((brookMillDist / 4.2) * Math.PI * 0.5);
    h -= t * t * 1.85;
  }
  if (z > 13) {
    h -= (z - 13) * 0.14;
  }
  return h;
}

function makeSoftGlowSpriteTex(innerHex, midHex) {
  const c = document.createElement('canvas');
  c.width = c.height = 128;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(64, 64, 2, 64, 64, 64);
  g.addColorStop(0, innerHex);
  g.addColorStop(0.32, midHex);
  g.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 128, 128);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function makeContactShadowTex() {
  const c = document.createElement('canvas');
  c.width = 256; c.height = 64;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(128, 32, 8, 128, 32, 124);
  g.addColorStop(0, 'rgba(5, 9, 24, 0.72)');
  g.addColorStop(0.55, 'rgba(5, 9, 24, 0.36)');
  g.addColorStop(1, 'rgba(5, 9, 24, 0.0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 256, 64);
  return new THREE.CanvasTexture(c);
}

function makeGodRayMaterial(hexColor, opacity = 0.22) {
  return new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    uniforms: {
      uColor: { value: new THREE.Color(hexColor) },
      uOpacity: { value: opacity },
      uTime: { value: 0 },
    },
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: `
      uniform vec3 uColor;
      uniform float uOpacity, uTime;
      varying vec2 vUv;
      void main() {
        float edgeX = sin(vUv.x * 3.14159265);
        edgeX = pow(max(edgeX, 0.0), 1.65);
        float fadeY = smoothstep(0.0, 0.45, vUv.y) * smoothstep(1.0, 0.72, vUv.y);
        float shimmer = 0.85 + 0.15 * sin(vUv.x * 11.0 + uTime * 0.65) * cos(vUv.y * 5.0 - uTime * 0.4);
        float alpha = edgeX * fadeY * shimmer * uOpacity;
        gl_FragColor = vec4(uColor, alpha);
      }
    `,
  });
}

export class TownBuilder {
  constructor(scene, env, onProgress) {
    this.scene = scene;
    this.env = env;
    this.onProgress = onProgress || (() => {});
    this.exteriorGroup = new THREE.Group();
    this.interiorGroups = {};
    this.scene.add(this.exteriorGroup);

    this.texLoader = new THREE.TextureLoader();
    this.gltfLoader = new GLTFLoader();
    this.wettableMats = [];
    this.snowableMats = [];
    this.godRayMats = [];
    this.lampHaloMats = [];
    this.animeEmissiveMats = [];
    this.animeManifest = {};

    this.animatedRefs = {
      waterwheel: null,
      crystalCore: null,
      astrolabeRings: [],
      lighthouseBeacon: null,
      lighthouseBeam: null,
      libRings: [],
      memoryOrb: null,
      arcadeScreenMat: null,
      cinemaScreenMat: null,
      easelMats: {},
      leafCanopies: [],
    };
    this.walkableTargets = [];
    this.exteriorInteractables = [];
    this.interiorInteractables = { atelier: [], cottage: [], clocktower: [] };
  }

  _tagInteractable(root, meta, scope = 'exterior') {
    if (!root || !meta) return;
    const bucket = scope === 'exterior'
      ? this.exteriorInteractables
      : (this.interiorInteractables[scope] || (this.interiorInteractables[scope] = []));
    root.traverse((obj) => {
      if (!obj.isMesh) return;
      if (obj.userData && obj.userData.interactable && obj.userData.interactable.priority > (meta.priority || 0)) {
        return;
      }
      obj.userData.interactable = meta;
      if (!bucket.includes(obj)) bucket.push(obj);
    });
  }

  getActiveInteractables(activeInterior) {
    if (activeInterior) {
      return this.interiorInteractables[activeInterior] || [];
    }
    return this.exteriorInteractables;
  }

  _loadTex(url, rx = 1, ry = rx, isColor = true, clamp = false) {
    const t = this.texLoader.load(url);
    t.wrapS = t.wrapT = clamp ? THREE.ClampToEdgeWrapping : THREE.RepeatWrapping;
    if (!clamp) t.repeat.set(rx, ry);
    if (isColor) t.colorSpace = THREE.SRGBColorSpace;
    t.anisotropy = 8;
    return t;
  }

  async buildAll() {
    this.onProgress(16, '加载 2K 二次元星夜分层建筑原画、发光窗罩与石砖贴图...');
    this.tex = {
      stone: this._loadTex('/world/assets/textures/stone_wall.jpg', 1, 1, true),
      stoneNorm: this._loadTex('/world/assets/textures/stone_wall_normal.jpg', 1, 1, false),
      cobble: this._loadTex('/world/assets/textures/cobblestone.jpg', 1, 1, true),
      cobbleNorm: this._loadTex('/world/assets/textures/cobblestone_normal.jpg', 1, 1, false),
      roof: this._loadTex('/world/assets/textures/roof_tiles.jpg', 1, 1, true),
      roofNorm: this._loadTex('/world/assets/textures/roof_tiles_normal.jpg', 1, 1, false),
      meadow: this._loadTex('/world/assets/textures/meadow_ground.jpg', 34, 14, true),
      stainedGlass: this._loadTex('/world/assets/textures/stained_glass_whale.jpg', 1, 1, true, true),
      leafCrimson: this._loadTex('/world/assets/textures/leaves_crimson.png', 1, 1, true, true),
      leafBlossom: this._loadTex('/world/assets/textures/leaves_blossom.png', 1, 1, true, true),
      warmHalo: makeSoftGlowSpriteTex('rgba(255, 224, 150, 0.72)', 'rgba(255, 178, 86, 0.22)'),
      cyanHalo: makeSoftGlowSpriteTex('rgba(130, 232, 255, 0.65)', 'rgba(65, 185, 255, 0.18)'),
      mistTex: makeSoftGlowSpriteTex('rgba(116, 150, 224, 0.24)', 'rgba(72, 102, 176, 0.08)'),
      contactShadow: makeContactShadowTex(),
    };

    try {
      this.animeManifest = await fetch('/world/assets/anime_layers/manifest.json?v=v3_1').then((r) => r.json());
    } catch (e) {
      console.warn('anime_layers manifest load warning:', e);
      this.animeManifest = {};
    }

    this._buildLinearTerrainAndBoulevard();
    this.onProgress(42, '加载精修石拱桥、长街路灯铁艺与 3 座室内精模...');

    const v = '?v=v3_1';
    const [
      bridgeG, propsG, extrasG,
      intAtelierG, intCottageG, intClockG,
    ] = await Promise.all([
      this._loadGlb('/world/assets/models/stone_arch_bridge.glb' + v),
      this._loadGlb('/world/assets/models/props_and_trees.glb' + v),
      this._loadGlb('/world/assets/models/promenade_extras.glb' + v),
      this._loadGlb('/world/assets/models/interior_atelier.glb' + v),
      this._loadGlb('/world/assets/models/interior_cottage.glb' + v),
      this._loadGlb('/world/assets/models/interior_clocktower.glb' + v),
    ]);

    this.onProgress(70, '搭设 2.5D 分层二次元哥特长街、动态星环与实时银幕...');
    this._placePromenadeLandmarks({ bridgeG });
    this._placeParallaxStreetAndTrees(propsG, extrasG);
    this._buildWildflowersAndMist();
    this._setupInteriors25D({ intAtelierG, intCottageG, intClockG });

    this.onProgress(90, '点亮教堂鲸鱼彩窗、暖金窗灯与悬崖灯塔星光...');
    return this;
  }

  _loadGlb(url) {
    if (!url) return Promise.resolve(new THREE.Group());
    return new Promise((resolve) => {
      this.gltfLoader.load(
        url,
        (gltf) => {
          this._upgradeMaterials(gltf.scene);
          resolve(gltf.scene);
        },
        undefined,
        (err) => {
          console.warn('GLB load failed:', url, err);
          resolve(new THREE.Group());
        },
      );
    });
  }

  /**
   * Build a 2.5D multi-map layered anime architectural diorama piece (Color + Dynamic Emissive Glow + Relief Normal + Ground Contact Shadow)
   */
  _createAnimeBuilding(key, targetH, opts = {}) {
    const info = this.animeManifest[key];
    const group = new THREE.Group();
    if (!info) return { group, width: targetH, height: targetH };

    const v = '?v=v3_1';
    const width = targetH * (info.aspect || 1.0);
    const colTex = this._loadTex(info.color + v, 1, 1, true, true);
    const emiTex = this._loadTex(info.emissive + v, 1, 1, true, true);
    const nrmTex = this._loadTex(info.normal + v, 1, 1, false, true);

    const geo = new THREE.PlaneGeometry(width, targetH);
    geo.translate(0, targetH * 0.5, 0);

    let mat;
    if (opts.isSkyline) {
      mat = new THREE.MeshBasicMaterial({
        map: colTex,
        transparent: true,
        opacity: opts.opacity ?? 0.88,
        depthWrite: false,
        fog: true,
        side: THREE.DoubleSide,
      });
    } else {
      const emBase = opts.emissiveBase ?? 1.15;
      mat = new THREE.MeshStandardMaterial({
        map: colTex,
        emissiveMap: emiTex,
        emissive: new THREE.Color('#ffffff'),
        emissiveIntensity: emBase,
        normalMap: nrmTex,
        normalScale: new THREE.Vector2(opts.normalScale ?? 0.55, opts.normalScale ?? 0.55),
        alphaTest: 0.22,
        transparent: true,
        depthWrite: true,
        side: THREE.DoubleSide,
        roughness: 0.78,
        metalness: 0.05,
        envMapIntensity: 0.42,
        color: new THREE.Color(opts.tint || '#e4ecff'),
      });
      this.animeEmissiveMats.push({ mat, base: emBase, isTownhouse: !!opts.isTownhouse });
    }

    const mesh = new THREE.Mesh(geo, mat);
    mesh.name = `anime_layer_${key}`;
    mesh.receiveShadow = !opts.isSkyline;
    group.add(mesh);

    // Soft grounding contact shadow strip so building anchors naturally onto the 3D cobblestone plaza
    if (!opts.isSkyline && !opts.noShadow) {
      const shGeo = new THREE.PlaneGeometry(width * 0.92, Math.min(3.4, width * 0.28));
      shGeo.rotateX(-Math.PI / 2);
      const shMat = new THREE.MeshBasicMaterial({
        map: this.tex.contactShadow,
        transparent: true,
        opacity: 0.68,
        depthWrite: false,
      });
      const shMesh = new THREE.Mesh(shGeo, shMat);
      shMesh.position.set(0, 0.04, 0.45);
      group.add(shMesh);
    }

    return { group, mesh, width, height: targetH };
  }

  _upgradeMaterials(root) {
    root.traverse((obj) => {
      if (!obj.isMesh) return;
      obj.castShadow = true;
      obj.receiveShadow = true;
      const m = obj.material;
      if (!m) return;
      const mn = m.name || '';

      if (mn === 'mat_stone' || mn === 'mat_stone_dark') {
        m.map = this.tex.stone;
        m.normalMap = this.tex.stoneNorm;
        m.normalScale = new THREE.Vector2(0.82, 0.82);
        m.color.set(mn === 'mat_stone_dark' ? '#6d7ba0' : '#becbe6');
        m.roughness = 0.80;
        m.envMapIntensity = 0.68;
        this.wettableMats.push({ mat: m, baseRough: 0.80 });
      } else if (mn === 'mat_cobble') {
        m.map = this.tex.cobble;
        m.normalMap = this.tex.cobbleNorm;
        m.normalScale = new THREE.Vector2(1.0, 1.0);
        m.color.set('#aebcdd');
        m.roughness = 0.68;
        m.envMapIntensity = 0.72;
        this.wettableMats.push({ mat: m, baseRough: 0.68 });
        this.snowableMats.push({ mat: m, baseColor: new THREE.Color('#aebcdd') });
      } else if (mn === 'mat_roof') {
        m.map = this.tex.roof;
        m.normalMap = this.tex.roofNorm;
        m.normalScale = new THREE.Vector2(1.05, 1.05);
        m.color.set('#4c5c96');
        m.roughness = 0.56;
        m.envMapIntensity = 0.82;
        this.wettableMats.push({ mat: m, baseRough: 0.56 });
        this.snowableMats.push({ mat: m, baseColor: new THREE.Color('#4c5c96') });
      } else if (mn === 'mat_glass_whale') {
        m.map = this.tex.stainedGlass;
        m.emissiveMap = this.tex.stainedGlass;
        m.emissive = new THREE.Color('#96e4ff');
        m.emissiveIntensity = 1.32;
        m.roughness = 0.14;
        m.envMapIntensity = 1.25;
        m.side = THREE.DoubleSide;
        obj.castShadow = false;
      } else if (mn === 'mat_warm_glow') {
        m.emissive = new THREE.Color('#ffbe66');
        m.emissiveIntensity = 1.48;
        obj.castShadow = false;
      } else if (mn === 'mat_cyan_glow') {
        m.emissive = new THREE.Color('#52e4ff');
        m.emissiveIntensity = 1.38;
        obj.castShadow = false;
      } else if (mn === 'mat_pink_glow') {
        m.emissive = new THREE.Color('#ff69c4');
        m.emissiveIntensity = 1.35;
        obj.castShadow = false;
      } else if (mn === 'mat_glass_clear') {
        m.transparent = true;
        m.opacity = 0.42;
        m.roughness = 0.08;
        m.metalness = 0.25;
        m.envMapIntensity = 1.45;
        m.color.set('#8ed4ff');
        m.emissive = new THREE.Color('#2a5a96');
        m.emissiveIntensity = 0.42;
        obj.castShadow = false;
      } else if (mn === 'mat_marble_light' || mn === 'mat_marble_dark') {
        m.roughness = 0.16;
        m.metalness = 0.14;
        m.envMapIntensity = 1.35;
      } else if (mn === 'mat_gold' || mn === 'mat_iron') {
        m.envMapIntensity = 1.4;
      } else if (mn.startsWith('mat_easel_')) {
        m.side = THREE.DoubleSide;
        this.animatedRefs.easelMats[mn] = m;
        this._paintPlaceholderScreen(m, '🎨 汐光画室 · Krea 2', '正在同步小汐最新画作...', '#182442', '#ffd479');
      }
      m.needsUpdate = true;

      if (obj.name.includes('lib_ring')) this.animatedRefs.libRings.push(obj);
      if (obj.name.includes('memory_core_orb')) {
        this.animatedRefs.memoryOrb = obj;
        obj.material = new THREE.MeshStandardMaterial({
          color: '#3ec8ff',
          emissive: '#22a6ff',
          emissiveIntensity: 0.92,
          roughness: 0.16,
          metalness: 0.25,
          transparent: true,
          opacity: 0.90,
        });
      }
    });
  }

  _paintPlaceholderScreen(mat, title, sub, bgHex, accentHex, flipY = false) {
    const c = document.createElement('canvas');
    c.width = 512; c.height = 512;
    const ctx = c.getContext('2d');
    const g = ctx.createLinearGradient(0, 0, 512, 512);
    g.addColorStop(0, bgHex);
    g.addColorStop(1, '#090e20');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 512, 512);
    ctx.strokeStyle = accentHex;
    ctx.lineWidth = 6;
    ctx.strokeRect(20, 20, 472, 472);
    ctx.fillStyle = accentHex;
    ctx.font = 'bold 34px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText(title, 256, 235);
    ctx.fillStyle = '#dceaff';
    ctx.font = '22px sans-serif';
    ctx.fillText(sub, 256, 290);
    const t = new THREE.CanvasTexture(c);
    t.colorSpace = THREE.SRGBColorSpace;
    t.flipY = flipY;
    mat.map = t;
    mat.emissiveMap = t;
    mat.emissive = new THREE.Color('#ffffff');
    mat.emissiveIntensity = 0.56;
    mat.needsUpdate = true;
  }

  updateLiveTexture(targetKey, imageUrl) {
    if (!imageUrl) return;
    const mat = targetKey === 'arcade'
      ? this.animatedRefs.arcadeScreenMat
      : targetKey === 'cinema'
        ? this.animatedRefs.cinemaScreenMat
        : this.animatedRefs.easelMats[targetKey];
    if (!mat) return;
    const flip = (targetKey === 'arcade' || targetKey === 'cinema'); // Three.js PlaneGeometry UVs use default flipY=true!
    this.texLoader.load(imageUrl, (tex) => {
      tex.colorSpace = THREE.SRGBColorSpace;
      tex.flipY = flip;
      tex.anisotropy = 4;
      const oldMap = mat.map;
      const oldEmissive = mat.emissiveMap;
      if (oldMap && oldMap !== tex) oldMap.dispose();
      if (oldEmissive && oldEmissive !== oldMap && oldEmissive !== tex) oldEmissive.dispose();
      mat.map = tex;
      mat.emissiveMap = tex;
      mat.emissive = new THREE.Color('#ffffff');
      mat.emissiveIntensity = targetKey === 'arcade' ? 0.34 : 0.56;
      mat.needsUpdate = true;
    });
  }

  _buildLinearTerrainAndBoulevard() {
    // 1. Sculpted moonlit twilight blue-teal park meadow spanning X in [-135, +135], Z in [-58, +32]
    const geo = new THREE.PlaneGeometry(270, 90, 150, 50);
    geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position;
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i);
      const z = pos.getZ(i) - 13;
      pos.setZ(i, z);
      pos.setY(i, sampleBackdropTerrain(x, z));
    }
    geo.computeVertexNormals();
    const groundMat = new THREE.MeshStandardMaterial({
      map: this.tex.meadow,
      color: '#466a82', // Harmonized twilight blue-teal park turf matching our anime stone & sky!
      roughness: 0.92,
    });
    this.snowableMats.push({ mat: groundMat, baseColor: new THREE.Color('#466a82') });
    const terrain = new THREE.Mesh(geo, groundMat);
    terrain.receiveShadow = true;
    this.exteriorGroup.add(terrain);

    // 2. Continuous European Cobblestone Boulevard
    const makeStreetMat = (repX, repY) => {
      const m = new THREE.MeshStandardMaterial({
        map: this._loadTex('/world/assets/textures/cobblestone.jpg', repX, repY, true),
        normalMap: this._loadTex('/world/assets/textures/cobblestone_normal.jpg', repX, repY, false),
        normalScale: new THREE.Vector2(0.95, 0.95),
        color: '#aebcdd',
        roughness: 0.64,
        envMapIntensity: 0.75,
      });
      this.wettableMats.push({ mat: m, baseRough: 0.64 });
      this.snowableMats.push({ mat: m, baseColor: new THREE.Color('#aebcdd') });
      return m;
    };

    const addRoadStrip = (xStart, xEnd, widthZ, centerZ = 0.0, yFunc = (x) => samplePromenadeHeight(x, 0)) => {
      const len = xEnd - xStart;
      const segX = Math.max(4, Math.round(len / 2));
      const sGeo = new THREE.PlaneGeometry(len, widthZ, segX, 2);
      sGeo.rotateX(-Math.PI / 2);
      const sp = sGeo.attributes.position;
      for (let i = 0; i < sp.count; i++) {
        const wx = (xStart + xEnd) * 0.5 + sp.getX(i);
        sp.setY(i, yFunc(wx) + 0.03);
      }
      sGeo.computeVertexNormals();
      const mesh = new THREE.Mesh(sGeo, makeStreetMat(Math.max(1, len / 4.2), widthZ / 4.2));
      mesh.position.set((xStart + xEnd) * 0.5, 0, centerZ);
      mesh.receiveShadow = true;
      this.exteriorGroup.add(mesh);
      this.walkableTargets.push(mesh);
    };

    addRoadStrip(-92.0, -7.8, 7.6, 0.0, () => 0.08);
    addRoadStrip(7.8, 70.2, 7.6, 0.0, () => 0.08);
    addRoadStrip(69.8, 92.5, 7.8, 0.0, (x) => samplePromenadeHeight(x, 0));

    // Raised stone curb edging along north & south sides of boulevard (plus low stone bridge coping over Mill Brook!)
    const curbMat = new THREE.MeshStandardMaterial({
      map: this.tex.stone,
      normalMap: this.tex.stoneNorm,
      color: '#8e9ec2',
      roughness: 0.76,
    });
    for (const [xs, xe] of [[-92, -8.0], [8.0, 70.0]]) {
      const len = xe - xs;
      for (const cz of [-3.9, 3.9]) {
        const cm = new THREE.Mesh(new THREE.BoxGeometry(len, 0.24, 0.36), curbMat);
        cm.position.set((xs + xe) * 0.5, 0.14, cz);
        cm.receiveShadow = true;
        this.exteriorGroup.add(cm);
      }
    }

    // Subtle stone culvert parapet where West Mill Stream passes cleanly beneath the road at x = -41.4!
    for (const cz of [-4.05, 4.05]) {
      const wall = new THREE.Mesh(new THREE.BoxGeometry(6.2, 0.65, 0.44), curbMat);
      wall.position.set(-41.4, 0.22, cz);
      wall.receiveShadow = true;
      this.exteriorGroup.add(wall);
    }

    // Courtyard cobblestone aprons leading back cleanly to every landmark's doorway!
    for (const [cx, cz, w, d] of [
      [-76.0, -5.8, 12.6, 5.2],
      [-56.0, -5.4, 11.2, 4.4],
      [-34.0, -5.8, 10.2, 5.2],
      [-16.0, -7.4, 18.0, 8.0],
      [20.0, -5.8, 12.0, 5.2],
      [40.0, -5.6, 14.5, 5.2],
      [60.0, -6.8, 11.5, 6.8],
    ]) {
      const pm = new THREE.Mesh(new THREE.PlaneGeometry(w, d), makeStreetMat(w / 4, d / 4));
      pm.rotation.x = -Math.PI / 2;
      pm.position.set(cx, 0.085, cz);
      pm.receiveShadow = true;
      this.exteriorGroup.add(pm);
    }

    const bWalk = new THREE.Mesh(new THREE.PlaneGeometry(16.4, 4.8), new THREE.MeshBasicMaterial({ visible: false }));
    bWalk.rotation.x = -Math.PI / 2;
    bWalk.position.set(0, 1.72, 0);
    this.exteriorGroup.add(bWalk);
    this.walkableTargets.push(bWalk);
  }

  _extractPrefab(root, prefix) {
    const g = new THREE.Group();
    root.traverse((obj) => {
      if (obj.isMesh && obj.name.startsWith(prefix)) {
        g.add(obj.clone());
      }
    });
    return g;
  }

  _addHalo(x, y, z, isCyan = false, scale = 2.6) {
    const mat = new THREE.SpriteMaterial({
      map: isCyan ? this.tex.cyanHalo : this.tex.warmHalo,
      transparent: true,
      opacity: 0.72,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const sp = new THREE.Sprite(mat);
    sp.position.set(x, y, z);
    sp.scale.set(scale, scale, 1);
    this.exteriorGroup.add(sp);
    this.lampHaloMats.push(mat);
    return sp;
  }

  _placePromenadeLandmarks({ bridgeG }) {
    const placeBuilding = (key, targetH, x, z, opts = {}, interactMeta = null) => {
      const baseY = (x > 70) ? samplePromenadeHeight(x, 0) : 0.08;
      const built = this._createAnimeBuilding(key, targetH, opts);
      built.group.position.set(x, baseY + (opts.yOffset || 0), z);
      this.exteriorGroup.add(built.group);
      if (interactMeta) {
        this._tagInteractable(built.group, interactMeta, 'exterior');
      }
      return built;
    };

    // 1. Clean M3 Sculpted 3D Hero Stone Arch Bridge spanning the Starry Brook at x = 0!
    bridgeG.position.set(0, 0.07, 0);
    this.exteriorGroup.add(bridgeG);
    this._tagInteractable(bridgeG, {
      id: 'bridge', icon: '🌊', label: '汐光拱桥 · 展开星象怀表总览', badge: '星象怀表', action: 'tab:home', priority: 1,
    });
    this._addHalo(-3.2, 4.75, 2.2, false, 3.0);
    this._addHalo(3.2, 4.75, 2.2, false, 3.0);
    this._addHalo(-3.2, 4.75, -2.2, false, 2.6);
    this._addHalo(3.2, 4.75, -2.2, false, 2.6);

    // 2. ★ Cozy Whale Fairy-Tale Cottage (x = -76)
    placeBuilding('cottage', 9.4, -76.0, -7.8, { emissiveBase: 1.25 }, {
      id: 'cottage', icon: '🏡', label: '★ 鱼鱼小屋 · 进入温馨内室 / 桌宠手账', badge: '进入室内', action: 'enter_cottage', priority: 2,
    });
    this._addHalo(-73.4, 3.3, -7.3, false, 2.6);

    // 3. Neon Gothic Arcade Pavilion (x = -56) + Live 3D MuMu 12 Gameplay Screen nestled cleanly inside center frame!
    const arcBuilt = placeBuilding('arcade', 7.8, -56.0, -6.9, { emissiveBase: 1.35 }, {
      id: 'arcade', icon: '🎮', label: '霓虹电玩亭 · 查看小汐实时 MuMu 12 游戏屏幕', badge: '直播操控', action: 'tab:phone', priority: 2,
    });
    const arcScreenMat = new THREE.MeshStandardMaterial({
      color: '#ffffff',
      roughness: 0.2,
      metalness: 0.05,
      side: THREE.DoubleSide,
    });
    this.animatedRefs.arcadeScreenMat = arcScreenMat;
    this._paintPlaceholderScreen(arcScreenMat, '🎮 小汐游戏实况屏', '连接 MuMu 12 中...', '#132145', '#5ce1ff', true);
    const arcScreen = new THREE.Mesh(new THREE.PlaneGeometry(arcBuilt.width * 0.215, arcBuilt.height * 0.40), arcScreenMat);
    arcScreen.position.set(-56.0, 0.08 + arcBuilt.height * 0.432, -6.68);
    this.exteriorGroup.add(arcScreen);
    this._tagInteractable(arcScreen, {
      id: 'arcade_screen', icon: '📱', label: 'MuMu 12 实时游戏屏 · 点开直播操控面板', badge: '直播操控', action: 'tab:phone', priority: 4,
    });
    this._addHalo(-56.0, 7.0, -6.5, true, 2.3);

    // 4. Ether Waterwheel Mill (x = -35.8) + Interactive Floating 3D Spinning Cyan Ether Crystal on the Rune Pedestal!
    const millBuilt = placeBuilding('mill', 9.2, -35.8, -7.8, { emissiveBase: 1.22 }, {
      id: 'mill', icon: '⚙️', label: '水车磨坊 · 打开云端算力 L4 控制室', badge: '算力面板', action: 'tab:studio', priority: 2,
    });
    const crysGeo = new THREE.OctahedronGeometry(0.68, 0);
    crysGeo.scale(0.75, 1.48, 0.75);
    const crysMat = new THREE.MeshStandardMaterial({
      color: '#6ef2ff',
      emissive: '#38dcff',
      emissiveIntensity: 1.85,
      roughness: 0.12,
      metalness: 0.2,
      envMapIntensity: 1.5,
    });
    const crystal = new THREE.Mesh(crysGeo, crysMat);
    const crysX = -35.8 + millBuilt.width * 0.405;
    crystal.position.set(crysX, 3.85, -7.25);
    crystal.userData.baseY = 3.85;
    this.exteriorGroup.add(crystal);
    this.animatedRefs.crystalCore = crystal;
    this._tagInteractable(crystal, {
      id: 'mill_crystal', icon: '⚡', label: '以太动力晶石 · 点击一键开启 / 休眠云端 GPU', badge: '一键开关', action: 'toggle_gpu', priority: 5,
    });
    this._addHalo(crysX, 3.85, -7.1, true, 3.2);

    // 5. ★ Monumental Gothic Glass-Dome Whale Cathedral Atelier (x = -16)
    placeBuilding('cathedral', 17.4, -16.0, -10.8, { emissiveBase: 1.38 }, {
      id: 'atelier', icon: '🎨', label: '★ 玻璃画室大教堂 · 步入丁达尔光束画廊', badge: '进入内殿', action: 'enter_atelier', priority: 2,
    });
    this._addHalo(-16.0, 7.1, -10.2, true, 5.4);
    this._addHalo(-16.0, 13.6, -10.2, true, 5.2);

    // 6. Moonlit Verdigris-Dome Gothic Gazebo Plaza (x = +20)
    placeBuilding('gazebo', 9.2, 20.0, -7.8, { emissiveBase: 1.25 }, {
      id: 'gazebo', icon: '🧭', label: '星盘凉亭 · 调校小汐作息节律与主动聊天参数', badge: '节律调参', action: 'tab:prefs', priority: 2,
    });
    this._addHalo(20.0, 4.9, -7.3, false, 3.8);

    // 7. Harbor Bistro Cafe & Postbox (x = +40) + Live 3D Wrought-Iron Outdoor Bilibili Cinema Screen on Left Terrace!
    placeBuilding('cafe', 8.8, 40.4, -7.6, { emissiveBase: 1.25 }, {
      id: 'cafe', icon: '📺', label: '海湾邮局 · B站观影 / QQ空间 / GitHub', badge: '打开面板', action: 'tab:bili', priority: 2,
    });
    const cinemaGroup = new THREE.Group();
    cinemaGroup.position.set(32.2, 0.08, -6.5);
    const ironMat = new THREE.MeshStandardMaterial({ color: '#1b2238', roughness: 0.34, metalness: 0.85, envMapIntensity: 1.3 });
    const goldMat = new THREE.MeshStandardMaterial({ color: '#e6be62', roughness: 0.25, metalness: 0.92, envMapIntensity: 1.4 });
    for (const sx of [-2.05, 2.05]) {
      const post = new THREE.Mesh(new THREE.CylinderGeometry(0.08, 0.11, 4.2, 10), ironMat);
      post.position.set(sx, 2.1, 0);
      cinemaGroup.add(post);
      const finial = new THREE.Mesh(new THREE.ConeGeometry(0.11, 0.32, 8), goldMat);
      finial.position.set(sx, 4.32, 0);
      cinemaGroup.add(finial);
    }
    const frameBack = new THREE.Mesh(new THREE.BoxGeometry(4.26, 2.48, 0.14), ironMat);
    frameBack.position.set(0, 2.85, -0.05);
    cinemaGroup.add(frameBack);
    const frameRim = new THREE.Mesh(new THREE.BoxGeometry(4.12, 2.34, 0.16), goldMat);
    frameRim.position.set(0, 2.85, -0.02);
    cinemaGroup.add(frameRim);
    const cinMat = new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.22, side: THREE.DoubleSide });
    this.animatedRefs.cinemaScreenMat = cinMat;
    this._paintPlaceholderScreen(cinMat, '📺 B站观影露天幕布', '正在同步最近看过的视频...', '#20183a', '#ff8bc4', true);
    const cinScreen = new THREE.Mesh(new THREE.PlaneGeometry(3.92, 2.20), cinMat);
    cinScreen.position.set(0, 2.85, 0.08);
    cinemaGroup.add(cinScreen);
    this.exteriorGroup.add(cinemaGroup);
    this._tagInteractable(cinemaGroup, {
      id: 'cinema_screen', icon: '📺', label: '海湾露天银幕 · 查看小汐的 B 站观影记录', badge: 'B站观影', action: 'tab:bili', priority: 4,
    });

    // 8. ★ Stargazer Gothic Clock Tower (x = +60) + Live 3D Orbiting Cyan & Gold Astrolabe Rings!
    placeBuilding('clocktower', 19.6, 60.0, -9.8, { emissiveBase: 1.32 }, {
      id: 'clocktower', icon: '🕰️', label: '★ 观星钟楼 · 步入记忆图书馆与 3D 记忆星海', badge: '进入内殿', action: 'enter_clocktower', priority: 2,
    });
    const ringCyanMat = new THREE.MeshStandardMaterial({
      color: '#6ef0ff', emissive: '#38d8ff', emissiveIntensity: 1.9, roughness: 0.16, metalness: 0.4,
    });
    const ringGoldMat = new THREE.MeshStandardMaterial({
      color: '#ffd670', emissive: '#ffb840', emissiveIntensity: 1.1, roughness: 0.22, metalness: 0.9,
    });
    const r1 = new THREE.Mesh(new THREE.TorusGeometry(3.0, 0.075, 12, 64), ringCyanMat);
    r1.position.set(60.0, 16.4, -9.6);
    r1.rotation.set(1.18, 0.2, 0.1);
    this.exteriorGroup.add(r1);
    const r2 = new THREE.Mesh(new THREE.TorusGeometry(2.25, 0.065, 12, 64), ringGoldMat);
    r2.position.set(60.0, 16.9, -9.6);
    r2.rotation.set(0.82, -0.45, 0.35);
    this.exteriorGroup.add(r2);
    this.animatedRefs.astrolabeRings.push(r1, r2);
    this._addHalo(60.0, 12.2, -9.2, false, 4.4);

    // 9. Coastal Cliffside Starlight Lighthouse (x = +86.5) + Sweeping Volumetric Moon-Beam Cone!
    const cliffBaseY = samplePromenadeHeight(86.5, 0);
    placeBuilding('lighthouse', 17.6, 86.5, -6.8, { emissiveBase: 1.35 }, {
      id: 'lighthouse', icon: '🗼', label: '悬崖灯塔 · 打开原版试聊与表情工坊', badge: '试聊表情', action: 'tab:lab', priority: 2,
    });
    this._addHalo(86.5, cliffBaseY + 13.7, -6.3, false, 5.2);

    const beamGeo = new THREE.ConeGeometry(4.4, 52, 20, 1, true);
    beamGeo.translate(0, -26, 0);
    beamGeo.rotateX(Math.PI / 2);
    const beamMat = new THREE.MeshBasicMaterial({
      color: '#ffe6a8',
      transparent: true,
      opacity: 0.14,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const beam = new THREE.Mesh(beamGeo, beamMat);
    beam.position.set(86.5, cliffBaseY + 13.7, -6.5);
    this.exteriorGroup.add(beam);
    this.animatedRefs.lighthouseBeam = beam;

    // 10. Continuous Cohesive 2K Anime European Gothic Townhouse Streetscape (ZERO floating roofs!)
    const rowhouses = [
      ['rowhouse_a', -89.5, -11.6, 8.6],
      ['rowhouse_b', -66.0, -11.8, 8.8],
      ['rowhouse_a', -46.8, -12.0, 8.5],
      ['rowhouse_b', -26.8, -12.4, 8.9],
      ['rowhouse_a', 11.4,  -12.0, 8.6],
      ['rowhouse_b', 29.5,  -12.2, 8.8],
      ['rowhouse_a', 50.0,  -12.0, 8.7],
      ['rowhouse_b', 69.8,  -12.4, 8.6],
    ];
    for (const [rk, rx, rz, rh] of rowhouses) {
      placeBuilding(rk, rh, rx, rz, { emissiveBase: 1.05, isTownhouse: true, tint: '#cbd8f8' });
    }

    // 11. Seamless Panoramic Misty Far-Background Gothic Castle & Spire Skyline (ends cleanly before the coastal cliff so Lighthouse gazes over open starry sea!)
    for (const sx of [-88, -30, 26]) {
      const skyStrip = this._createAnimeBuilding('skyline_far', 22.5, { isSkyline: true, opacity: 0.84 });
      skyStrip.group.position.set(sx, -1.2, -32.0);
      this.exteriorGroup.add(skyStrip.group);
    }

    // Key Warm & Starlight PointLights harmonizing across the 2.5D promenade
    const keyLights = [
      [-76, 4.4, -4.0, '#ffba66', 20],
      [-56, 4.0, -3.6, '#5ce1ff', 18],
      [-35, 4.4, -4.2, '#52e0ff', 18],
      [-16, 8.4, -4.5, '#76deff', 30],
      [0,   5.2,  1.5, '#ffb860', 22],
      [20,  5.0, -4.2, '#ffc26e', 24],
      [40,  4.6, -4.0, '#ffba6a', 22],
      [60, 13.5, -5.0, '#ffd080', 28],
      [86, 16.5, -4.5, '#ffe29a', 30],
    ];
    for (const [lx, ly, lz, hex, dist] of keyLights) {
      const pl = new THREE.PointLight(hex, 3.2, dist, 1.55);
      pl.position.set(lx, ly, lz);
      this.exteriorGroup.add(pl);
      this.env.registerLampLight(pl);
    }
  }

  _placeParallaxStreetAndTrees(propsG, extrasG) {
    const lampPrefab = this._extractPrefab(propsG, 'prop_streetlamp');
    const lanternPrefab = this._extractPrefab(propsG, 'prop_stone_lantern');
    const benchPrefab = this._extractPrefab(propsG, 'prop_bench');
    const fencePrefab = this._extractPrefab(propsG, 'prop_fence');
    const consolePrefab = this._extractPrefab(propsG, 'prop_console');
    const trunkPrefab = this._extractPrefab(propsG, 'prop_tree_trunk');
    const balustradePrefab = this._extractPrefab(extrasG, 'extra_balustrade');

    const spawn = (prefab, x, z, rotY = 0, scale = 1.0, yOverride = null) => {
      const inst = prefab.clone();
      const y = yOverride !== null ? yOverride : ((Math.abs(z) <= 4.6) ? samplePromenadeHeight(x, z) : sampleBackdropTerrain(x, z));
      inst.position.set(x, y, z);
      inst.rotation.y = rotY;
      inst.scale.setScalar(scale);
      this.exteriorGroup.add(inst);
      return inst;
    };

    // Brass Astrolabe Tuning Console beside Gazebo Plaza
    const consoleObj = spawn(consolePrefab, 23.8, -3.5, -0.25, 1.15, 0.08);
    this._tagInteractable(consoleObj, {
      id: 'console_brass', icon: '🎚️', label: '黄铜星盘控制台 · 调节作息节律与主动冒泡', badge: '节律调参', action: 'tab:prefs', priority: 4,
    });
    this._addHalo(23.8, 2.0, -3.5, true, 2.1);

    // Double-Headed Victorian Warm Streetlamps along north curb
    const lampXs = [-83, -68, -62, -48, -28, -23, -10, 10, 15, 25.5, 36.5, 47.5, 54, 67, 77];
    for (const lx of lampXs) {
      const ly = samplePromenadeHeight(lx, 0);
      spawn(lampPrefab, lx, -3.55, 0.0, 0.96, ly);
      this._addHalo(lx, ly + 3.4, -3.55, false, 2.65);
    }

    // Foreground Scrolled Wrought-Iron Promenade Balustrade (leaves wide open bays in front of every landmark!)
    for (let bx = -88; bx <= 88; bx += 6.0) {
      if (Math.abs(bx) < 9.5) continue;
      if (bx > -45.5 && bx < -37.5) continue;
      const nearAnyLandmark = LANDMARKS.some((lm) => Math.abs(bx - lm.x) < 5.8);
      if (nearAnyLandmark) continue;
      const by = samplePromenadeHeight(bx, 0);
      spawn(balustradePrefab, bx, 4.45, 0.0, 0.86, by - 0.18);
    }

    // Glowing Stone Lanterns & Benches
    for (const lx of [-80, -60, -45, -24, -10.5, 10.5, 26, 36, 52, 68, 80]) {
      const ly = samplePromenadeHeight(lx, 0);
      spawn(lanternPrefab, lx, 3.45, 0.2, 0.90, ly);
      this._addHalo(lx, ly + 1.42, 3.45, false, 1.55);
    }
    for (const bx of [-70, -50, -24, 14, 48, 74]) {
      spawn(benchPrefab, bx, -3.15, 0.0, 0.96, samplePromenadeHeight(bx, 0));
    }
    for (const fx of [-84, -64, -48, -26, 12, 48, 68]) {
      spawn(fencePrefab, fx, -4.65, 0.0, 1.0, 0.06);
    }

    // Hand-Painted Anime Crimson Maple & Glowing Twilight Lavender-Blossom Trees
    // Framed carefully BETWEEN buildings so they enhance 2.5D depth without blocking a single hero facade!
    const crimsonMat = new THREE.MeshStandardMaterial({
      map: this.tex.leafCrimson,
      alphaTest: 0.28,
      transparent: true,
      side: THREE.DoubleSide,
      roughness: 0.72,
      emissive: new THREE.Color('#6b1824'),
      emissiveIntensity: 0.42,
    });
    const blossomMat = new THREE.MeshStandardMaterial({
      map: this.tex.leafBlossom,
      alphaTest: 0.28,
      transparent: true,
      side: THREE.DoubleSide,
      roughness: 0.65,
      emissive: new THREE.Color('#5a6ce6'),
      emissiveIntensity: 0.54,
    });
    this.snowableMats.push({ mat: crimsonMat, baseColor: new THREE.Color('#ffffff') });
    this.snowableMats.push({ mat: blossomMat, baseColor: new THREE.Color('#ffffff') });

    const treeLayout = [
      // Midground trees placed strictly in the bays beside landmarks (z = -8.6..-10.6)
      [-83.5, -8.8, 'crimson', 1.18], [-68.5, -9.2, 'blossom', 1.22],
      [-62.0, -8.8, 'crimson', 1.14], [-49.8, -9.2, 'blossom', 1.18],
      [-43.5, -9.0, 'crimson', 1.12], [-27.2, -9.6, 'blossom', 1.24],
      [-8.5,  -9.2, 'crimson', 1.24], [8.2,   -9.0, 'blossom', 1.24],
      [14.5,  -9.2, 'crimson', 1.16], [26.2,  -9.2, 'blossom', 1.20],
      [48.2,  -9.2, 'crimson', 1.20], [54.2,  -9.8, 'blossom', 1.24],
      [66.2,  -9.8, 'crimson', 1.22], [76.5,  -8.8, 'blossom', 1.20],
      [92.5,  -9.5, 'blossom', 1.12],
      // Deep Park Trees (z = -18..-22) softening the boundary behind townhouses
      [-74, -18, 'blossom', 1.38], [-54, -19, 'crimson', 1.35], [-34, -19, 'blossom', 1.38],
      [-4,  -20, 'crimson', 1.42], [22,  -19, 'blossom', 1.40], [44,  -19, 'crimson', 1.36],
      [72,  -19, 'blossom', 1.34],
      // Foreground Cinema Parallax Framing Trees (placed cleanly BETWEEN landmarks!)
      [-86.0, 6.8, 'crimson', 1.18], [-66.5, 7.2, 'blossom', 1.22],
      [-46.8, 7.0, 'crimson', 1.20], [-26.2, 7.4, 'blossom', 1.22],
      [-9.8,  6.8, 'crimson', 1.18], [10.2,  6.8, 'blossom', 1.20],
      [29.5,  7.2, 'crimson', 1.18], [50.2,  7.4, 'blossom', 1.22],
      [71.0,  7.2, 'crimson', 1.18],
    ];

    const cardGeo = new THREE.PlaneGeometry(3.0, 3.0);
    const branchOffsets = [
      [0.0, 5.4, 0.0, 1.26], [1.42, 4.8, 0.85, 1.10], [-1.42, 4.7, 0.9, 1.12],
      [0.55, 5.0, -1.52, 1.10], [-1.32, 5.0, -1.2, 1.08], [1.90, 4.2, 0.2, 0.98],
      [-1.85, 4.1, -0.2, 0.98], [0.85, 4.4, 1.65, 1.00], [-0.80, 4.3, -1.70, 0.96],
      [0.15, 6.0, 0.25, 0.96], [1.08, 5.6, -0.82, 0.98], [-1.02, 5.7, 0.72, 0.98],
      [0.0, 4.5, 0.0, 1.15], [1.18, 4.4, -1.08, 0.94],
    ];

    treeLayout.forEach(([tx, tz, kind, sc], idx) => {
      const tree = new THREE.Group();
      const ty = (tz > 4.5) ? samplePromenadeHeight(tx, 0) - 0.18 : sampleBackdropTerrain(tx, tz) - 0.08;
      tree.position.set(tx, Math.max(-0.2, ty), tz);
      tree.rotation.y = (idx * 1.73) % (Math.PI * 2);
      tree.scale.setScalar(sc);

      tree.add(trunkPrefab.clone());
      const canopy = new THREE.Group();
      const mat = kind === 'crimson' ? crimsonMat : blossomMat;
      for (let b = 0; b < branchOffsets.length; b++) {
        const [bx, by, bz, bs] = branchOffsets[b];
        for (let k = 0; k < 2; k++) {
          const card = new THREE.Mesh(cardGeo, mat);
          card.position.set(bx, by, bz);
          card.scale.setScalar(bs * (0.9 + ((idx + b) % 3) * 0.08));
          card.rotation.set(
            ((b + k) % 3 - 1) * 0.28,
            k * (Math.PI * 0.5) + b * 0.65,
            ((idx + b) % 3 - 1) * 0.22,
          );
          canopy.add(card);
        }
      }
      tree.add(canopy);
      this.animatedRefs.leafCanopies.push({ group: canopy, phase: idx * 0.85 });
      this.exteriorGroup.add(tree);
    });
  }

  _buildWildflowersAndMist() {
    const count = 1200;
    const geo = new THREE.PlaneGeometry(0.42, 0.56);
    geo.translate(0, 0.28, 0);
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    const ctx = c.getContext('2d');
    ctx.strokeStyle = '#387c78';
    ctx.lineWidth = 3;
    ctx.beginPath(); ctx.moveTo(32, 62); ctx.quadraticCurveTo(30, 42, 32, 24); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(32, 62); ctx.quadraticCurveTo(22, 46, 18, 34); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(32, 62); ctx.quadraticCurveTo(42, 46, 46, 36); ctx.stroke();
    for (const [fx, fy, r] of [[32, 20, 9], [18, 30, 7], [46, 32, 7]]) {
      ctx.fillStyle = '#ffffff';
      for (let p = 0; p < 5; p++) {
        const a = (p / 5) * Math.PI * 2;
        ctx.beginPath();
        ctx.arc(fx + Math.cos(a) * r * 0.55, fy + Math.sin(a) * r * 0.55, r * 0.45, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = '#ffe580';
      ctx.beginPath(); ctx.arc(fx, fy, r * 0.28, 0, Math.PI * 2); ctx.fill();
    }
    const fTex = new THREE.CanvasTexture(c);
    fTex.colorSpace = THREE.SRGBColorSpace;
    const mat = new THREE.MeshBasicMaterial({ map: fTex, alphaTest: 0.25, side: THREE.DoubleSide, transparent: true, opacity: 0.92 });
    const inst = new THREE.InstancedMesh(geo, mat, count);
    const dummy = new THREE.Object3D();
    const palette = [
      new THREE.Color('#a6e8ff'), new THREE.Color('#d2b4ff'),
      new THREE.Color('#fff4c2'), new THREE.Color('#ffb8d9'), new THREE.Color('#ffffff'),
    ];
    let placed = 0;
    for (let tries = 0; tries < count * 4 && placed < count; tries++) {
      const x = -92 + Math.random() * 184;
      const isSouth = Math.random() < 0.48;
      const z = isSouth ? (4.1 + Math.random() * 4.5) : (-4.2 - Math.random() * 7.0);
      const y = sampleBackdropTerrain(x, z);
      if (y < -0.15) continue;
      dummy.position.set(x, y, z);
      dummy.rotation.y = (Math.random() - 0.5) * 0.6;
      const sc = 0.72 + Math.random() * 0.72;
      dummy.scale.set(sc, sc, sc);
      dummy.updateMatrix();
      inst.setMatrixAt(placed, dummy.matrix);
      inst.setColorAt(placed, palette[placed % palette.length]);
      placed++;
    }
    inst.count = placed;
    inst.instanceMatrix.needsUpdate = true;
    if (inst.instanceColor) inst.instanceColor.needsUpdate = true;
    this.exteriorGroup.add(inst);

    // Dreamy velvety twilight ground mist softening the horizon between townhouses & far Gothic castle skyline!
    const mistMat = new THREE.SpriteMaterial({
      map: this.tex.mistTex,
      transparent: true,
      opacity: 0.52,
      depthWrite: false,
    });
    for (let mx = -95; mx <= 95; mx += 16) {
      const ms = new THREE.Sprite(mistMat);
      ms.position.set(mx, 2.5, -21.5 - (Math.abs(mx) % 5));
      ms.scale.set(32, 10, 1);
      this.exteriorGroup.add(ms);
    }
  }

  _setupInteriors25D({ intAtelierG, intCottageG, intClockG }) {
    const configs = [
      {
        key: 'atelier',
        model: intAtelierG,
        spawn: new THREE.Vector3(-4.2, 0.08, 1.2),
        xBounds: [-16.5, 16.5],
        zBounds: [-1.8, 2.2],
        camZ: 23.8,
        camY: 5.2,
        lookY: 5.4,
        lights: [
          [-10, 9.2, 1.5, '#ffd48a', 3.4, 24],
          [0, 9.2, 1.5, '#ffd48a', 3.8, 26],
          [10, 9.2, 1.5, '#ffd48a', 3.4, 24],
          [-6.6, 6.2, -5.0, '#6edcff', 3.6, 22],
          [6.6, 6.2, -5.0, '#6edcff', 3.6, 22],
        ],
        godRays: [
          { x: -12.0, y: 5.5, z: -2.4, w: 3.6, h: 12.5, rotZ: -0.34, rotX: 0.24, col: '#5ecbff', op: 0.24 },
          { x: -5.4,  y: 5.5, z: -2.4, w: 3.6, h: 12.5, rotZ: -0.34, rotX: 0.24, col: '#5ecbff', op: 0.26 },
          { x: 1.2,   y: 5.2, z: -2.4, w: 3.6, h: 11.8, rotZ: -0.34, rotX: 0.24, col: '#78dcff', op: 0.24 },
          { x: 7.8,   y: 5.5, z: -2.4, w: 3.6, h: 12.5, rotZ: -0.34, rotX: 0.24, col: '#5ecbff', op: 0.26 },
          { x: 14.4,  y: 5.5, z: -2.4, w: 3.6, h: 12.5, rotZ: -0.34, rotX: 0.24, col: '#5ecbff', op: 0.24 },
        ],
      },
      {
        key: 'cottage',
        model: intCottageG,
        spawn: new THREE.Vector3(-2.8, 0.08, 0.8),
        xBounds: [-7.2, 7.2],
        zBounds: [-1.6, 2.2],
        camZ: 15.2,
        camY: 3.1,
        lookY: 2.4,
        lights: [
          [-4.2, 4.3, 0.5, '#ffc97a', 2.8, 16],
          [0.0, 4.3, 0.5, '#ffc97a', 3.2, 16],
          [4.6, 3.2, -2.5, '#ffbe66', 2.4, 12],
          [0.0, 3.4, -3.5, '#7ad8ff', 2.2, 14],
        ],
        godRays: [
          { x: 0.8, y: 2.6, z: -1.8, w: 3.4, h: 6.4, rotZ: -0.30, rotX: 0.28, col: '#72d4ff', op: 0.20 },
        ],
      },
      {
        key: 'clocktower',
        model: intClockG,
        spawn: new THREE.Vector3(-4.2, 0.08, 1.0),
        xBounds: [-12.2, 12.2],
        zBounds: [-1.5, 2.5],
        camZ: 20.0,
        camY: 5.0,
        lookY: 5.0,
        lights: [
          [0, 4.2, -1.6, '#5ce1ff', 3.2, 22],
          [-7.5, 5.5, 0.5, '#ffc772', 3.0, 18],
          [7.5, 5.5, 0.5, '#ffc772', 3.0, 18],
          [0, 6.8, 3.5, '#ffe0a8', 2.2, 18],
        ],
        godRays: [
          { x: -6.8, y: 6.2, z: -2.2, w: 3.2, h: 12.0, rotZ: -0.28, rotX: 0.22, col: '#6ad2ff', op: 0.20 },
          { x: 0.8,  y: 6.2, z: -2.2, w: 3.4, h: 12.0, rotZ: -0.28, rotX: 0.22, col: '#8ee6ff', op: 0.22 },
          { x: 8.4,  y: 6.2, z: -2.2, w: 3.2, h: 12.0, rotZ: -0.28, rotX: 0.22, col: '#6ad2ff', op: 0.20 },
        ],
      },
    ];

    for (const cfg of configs) {
      const grp = new THREE.Group();
      grp.visible = false;
      grp.add(cfg.model);
      grp.add(new THREE.AmbientLight('#7a8ec8', 0.92));
      for (const [lx, ly, lz, hex, inten, dist] of cfg.lights) {
        const pl = new THREE.PointLight(hex, inten, dist, 1.5);
        pl.position.set(lx, ly, lz);
        grp.add(pl);
      }
      for (const r of cfg.godRays || []) {
        const rMat = makeGodRayMaterial(r.col, r.op);
        this.godRayMats.push(rMat);
        const rMesh = new THREE.Mesh(new THREE.PlaneGeometry(r.w, r.h), rMat);
        rMesh.position.set(r.x, r.y, r.z);
        rMesh.rotation.set(r.rotX, 0, r.rotZ);
        rMesh.renderOrder = 4;
        grp.add(rMesh);
      }
      this.scene.add(grp);
      this.interiorGroups[cfg.key] = { group: grp, ...cfg };

      cfg.model.traverse((obj) => {
        if (!obj.isMesh) return;
        const n = (obj.name || '').toLowerCase();
        if (cfg.key === 'atelier') {
          if (n.includes('easel_canvas_1')) {
            this._tagInteractable(obj, { id: 'easel_1', icon: '🖼️', label: '一号展画 · 放大赏画与查看 Prompt / LoRA', badge: '高清赏画', action: 'inspect_easel:0', priority: 5 }, 'atelier');
          } else if (n.includes('easel_canvas_2')) {
            this._tagInteractable(obj, { id: 'easel_2', icon: '🖼️', label: '二号展画 · 放大赏画与查看 Prompt / LoRA', badge: '高清赏画', action: 'inspect_easel:1', priority: 5 }, 'atelier');
          } else if (n.includes('easel_canvas_3')) {
            this._tagInteractable(obj, { id: 'easel_3', icon: '🖼️', label: '三号展画 · 放大赏画与查看 Prompt / LoRA', badge: '高清赏画', action: 'inspect_easel:2', priority: 5 }, 'atelier');
          } else if (n.includes('rose_whale') || n.includes('lancet')) {
            this._tagInteractable(obj, { id: 'atelier_rose', icon: '🎨', label: '鲸鱼彩窗画坛 · 打开画廊 / Krea 2 现场作画', badge: '去作画', action: 'tab:gallery', priority: 3 }, 'atelier');
          }
        } else if (cfg.key === 'cottage') {
          if (n.includes('rice')) {
            this._tagInteractable(obj, { id: 'rice_bowl', icon: '🍚', label: '一大盆热乎白饭 · 给大肥鱼添饭投喂！', badge: '投喂彩蛋', action: 'feed_rice', priority: 6 }, 'cottage');
          } else if (n.includes('books') || n.includes('wood')) {
            this._tagInteractable(obj, { id: 'cottage_diary', icon: '📔', label: '书桌与手账本 · 翻阅小汐的羊皮纸独处日记', badge: '读手账', action: 'tab:sanctuary', priority: 4 }, 'cottage');
          } else if (n.includes('blue')) {
            this._tagInteractable(obj, { id: 'cottage_bed', icon: '🛏️', label: '深海蓝绒软床 · 查看鱼鱼窝状态与桌宠', badge: '鱼鱼窝', action: 'tab:cabin', priority: 4 }, 'cottage');
          }
        } else if (cfg.key === 'clocktower') {
          if (n.includes('memory_core_orb') || n.includes('lib_ring')) {
            this._tagInteractable(obj, { id: 'memory_orb', icon: '🌌', label: '记忆蓝宝石星核 · 展开 3D 交互记忆星海图谱！', badge: '3D 星海', action: 'open_constellation', priority: 6 }, 'clocktower');
          } else if (n.includes('books') || n.includes('shelves')) {
            this._tagInteractable(obj, { id: 'lib_books', icon: '🧠', label: '星穹藏书阁 · 打开实时思维流与系统日志', badge: '思维日志', action: 'tab:mind', priority: 3 }, 'clocktower');
          }
        }
      });
    }
  }

  update(dt, elapsed, liveFlags = {}) {
    const windBoost = this.env.weather === 'rain_puddles' ? 2.4 : (this.env.weather === 'meteor_leaves' ? 1.65 : 1.0);
    for (const c of this.animatedRefs.leafCanopies) {
      c.group.rotation.z = Math.sin(elapsed * 1.15 * windBoost + c.phase) * 0.032 * windBoost;
      c.group.rotation.x = Math.cos(elapsed * 0.92 * windBoost + c.phase) * 0.022 * windBoost;
    }

    for (const gMat of this.godRayMats) {
      gMat.uniforms.uTime.value = elapsed;
    }

    // Dynamic window emissive glow & seasonal tint on all 2K layered anime buildings!
    const sleepDim = liveFlags.asleep ? 0.45 : 1.0;
    const period = this.env.resolvedPeriod;
    const emiMult = (period === 'dawn' ? 0.28 : (period === 'dusk' ? 0.96 : 1.38)) * sleepDim;
    const flicker = 0.95 + Math.sin(elapsed * 3.4) * 0.05;
    const targetTint = new THREE.Color(
      period === 'dawn' ? '#fff3f6' : (period === 'dusk' ? '#ffdee8' : '#dde8ff'),
    );
    const targetTownTint = new THREE.Color(
      period === 'dawn' ? '#eef0fb' : (period === 'dusk' ? '#e8cde2' : '#c6d5f6'),
    );
    for (const item of this.animeEmissiveMats) {
      item.mat.emissiveIntensity = item.base * emiMult * flicker;
      item.mat.color.lerp(item.isTownhouse ? targetTownTint : targetTint, Math.min(1, dt * 3));
    }

    const haloTarget = (period === 'dawn' ? 0.28 : (period === 'dusk' ? 0.62 : 0.78)) * sleepDim;
    for (const hm of this.lampHaloMats) {
      hm.opacity = haloTarget * flicker;
    }

    if (this.animatedRefs.crystalCore) {
      const baseY = this.animatedRefs.crystalCore.userData.baseY || 3.85;
      this.animatedRefs.crystalCore.rotation.y += dt * (liveFlags.gpuOnline ? 1.9 : 0.65);
      this.animatedRefs.crystalCore.position.y = baseY + Math.sin(elapsed * 2.2) * 0.22;
      if (this.animatedRefs.crystalCore.material) {
        this.animatedRefs.crystalCore.material.emissiveIntensity = liveFlags.gpuOnline ? 3.2 : 1.65;
      }
    }

    const thinkBoost = liveFlags.thinking ? 3.0 : 1.0;
    this.animatedRefs.astrolabeRings.forEach((r, i) => {
      r.rotation.z += dt * (i === 0 ? 0.35 : -0.52) * thinkBoost;
      r.rotation.y += dt * 0.20 * thinkBoost;
    });

    if (this.animatedRefs.lighthouseBeam) {
      this.animatedRefs.lighthouseBeam.rotation.y += dt * 0.52;
      this.animatedRefs.lighthouseBeam.visible = (period !== 'dawn');
    }

    this.animatedRefs.libRings.forEach((r, i) => {
      r.rotation.y += dt * (i === 0 ? 0.55 : -0.78);
      r.rotation.x += dt * 0.22;
    });
    if (this.animatedRefs.memoryOrb) {
      this.animatedRefs.memoryOrb.position.y = 4.1 + Math.sin(elapsed * 1.9) * 0.18;
    }

    const wet = this.env.rainWetness;
    for (const item of this.wettableMats) {
      item.mat.roughness = THREE.MathUtils.lerp(item.baseRough, 0.14, wet);
    }
    const snow = this.env.snowBlend;
    const frostColor = new THREE.Color('#dde8ff');
    for (const item of this.snowableMats) {
      item.mat.color.copy(item.baseColor).lerp(frostColor, snow * 0.58);
    }
  }
}
