import * as THREE from 'three';

/**
 * 2.5D Side-Scrolling Atmospheric Environment (汐光浮屿):
 * - Custom GLSL Twilight Sky Dome + Deep-Sea Aurora Ribbons + Painterly Drifting Clouds
 * - Huge Parallax Full/Crescent Moon gliding majestically behind the northern Gothic skyline!
 * - 2,600 Twinkling Starfield Dome
 * - Stylized Anime Sparkling Ocean & Starry Brook Water Shader (pinpoint stars + golden bridge lantern ripples)
 * - 5 Full Weather VFX Systems that track XiaoXi seamlessly along the entire 180m promenade:
 *   clear (tidelight fireflies), snow_light, snow_heavy, rain_puddles (slanted rain + wet promenade puddles + ripple rings),
 *   meteor_leaves (blazing shooting stars across the side-view sky + sweeping crimson maple & lavender petals!)
 */
const TIME_PRESETS = {
  dawn: {
    zenith: new THREE.Color('#34589c'),
    mid: new THREE.Color('#7c8cc4'),
    horizon: new THREE.Color('#f7c0a6'),
    fogColor: new THREE.Color('#9aa0c8'),
    fogDensity: 0.0082,
    sunDir: new THREE.Vector3(0.42, 0.34, -0.84).normalize(),
    sunColor: new THREE.Color('#ffd8b6'),
    sunIntensity: 1.95,
    hemiSky: new THREE.Color('#a8ccff'),
    hemiGround: new THREE.Color('#424464'),
    hemiIntensity: 1.05,
    lampIntensity: 1.5,
    starOpacity: 0.25,
    moonOpacity: 0.48,
    auroraStrength: 0.10,
    bloomStrength: 0.28,
    waterDeep: new THREE.Color('#1a3d6e'),
    waterShallow: new THREE.Color('#48a4d2'),
  },
  dusk: {
    zenith: new THREE.Color('#1d1f4c'),
    mid: new THREE.Color('#643b78'),
    horizon: new THREE.Color('#f0866e'),
    fogColor: new THREE.Color('#56406e'),
    fogDensity: 0.0102,
    sunDir: new THREE.Vector3(-0.35, 0.24, -0.90).normalize(),
    sunColor: new THREE.Color('#ffa278'),
    sunIntensity: 1.65,
    hemiSky: new THREE.Color('#9c78cc'),
    hemiGround: new THREE.Color('#2c223e'),
    hemiIntensity: 0.90,
    lampIntensity: 3.1,
    starOpacity: 0.68,
    moonOpacity: 0.85,
    auroraStrength: 0.28,
    bloomStrength: 0.38,
    waterDeep: new THREE.Color('#161f4a'),
    waterShallow: new THREE.Color('#4a6eb0'),
  },
  night: {
    zenith: new THREE.Color('#0c1330'),
    mid: new THREE.Color('#202b5e'),
    horizon: new THREE.Color('#43447e'),
    fogColor: new THREE.Color('#242d5a'),
    fogDensity: 0.0106,
    sunDir: new THREE.Vector3(0.18, 0.42, -0.88).normalize(),
    sunColor: new THREE.Color('#a8d0ff'),
    sunIntensity: 1.25,
    hemiSky: new THREE.Color('#5c78c8'),
    hemiGround: new THREE.Color('#1b2038'),
    hemiIntensity: 0.85,
    lampIntensity: 4.0,
    starOpacity: 1.0,
    moonOpacity: 1.0,
    auroraStrength: 0.50,
    bloomStrength: 0.44,
    waterDeep: new THREE.Color('#0c1b42'),
    waterShallow: new THREE.Color('#2a6ec0'),
  },
};

function makeSoftCircleTex(size = 64, coreHex = '#ffffff', edgeHex = 'rgba(255,255,255,0)') {
  const c = document.createElement('canvas');
  c.width = c.height = size;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  g.addColorStop(0, coreHex);
  g.addColorStop(0.42, coreHex);
  g.addColorStop(1, edgeHex);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function makePetalTex() {
  const c = document.createElement('canvas');
  c.width = c.height = 64;
  const ctx = c.getContext('2d');
  ctx.translate(32, 32);
  ctx.fillStyle = '#ffffff';
  ctx.beginPath();
  ctx.moveTo(0, -24);
  ctx.bezierCurveTo(18, -14, 18, 12, 0, 24);
  ctx.bezierCurveTo(-18, 12, -18, -14, 0, -24);
  ctx.fill();
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function makeMoonTex(crescent = false) {
  const c = document.createElement('canvas');
  c.width = c.height = 256;
  const ctx = c.getContext('2d');
  const halo = ctx.createRadialGradient(128, 128, 34, 128, 128, 126);
  halo.addColorStop(0, 'rgba(255, 248, 218, 0.96)');
  halo.addColorStop(0.42, 'rgba(255, 228, 165, 0.34)');
  halo.addColorStop(1, 'rgba(255, 210, 140, 0.0)');
  ctx.fillStyle = halo;
  ctx.fillRect(0, 0, 256, 256);

  const m = document.createElement('canvas');
  m.width = m.height = 256;
  const mc = m.getContext('2d');
  mc.fillStyle = '#fff8de';
  mc.beginPath();
  mc.arc(128, 128, 56, 0, Math.PI * 2);
  mc.fill();
  if (crescent) {
    mc.globalCompositeOperation = 'destination-out';
    mc.beginPath();
    mc.arc(106, 114, 48, 0, Math.PI * 2);
    mc.fill();
  }
  ctx.drawImage(m, 0, 0);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

export class WorldEnvironment {
  constructor(scene, quality = 'high') {
    this.scene = scene;
    this.quality = quality;
    this.timeMode = 'night';
    this.resolvedPeriod = 'night';
    this.weather = 'meteor_leaves';
    this.moonCrescent = false; // Default to iconic luminous Full Moon behind Gothic spires (toggleable to Crescent via L!)
    this.starsEnabled = true;
    this.lampLights = [];
    this.puddleMeshes = [];
    this.ripples = [];
    this.meteors = [];
    this.rainWetness = 0.0;
    this.snowBlend = 0.0;
    this.currentBloomTarget = 0.44;

    this._buildFogAndLights();
    this._buildSkyDome();
    this._buildMoonAndStars();
    this._buildWater();
    this._buildWeatherParticles();
    this._buildPromenadePuddles();
    this._buildMeteors();
    this.setTimeMode('night', true);
    this.setWeather('meteor_leaves');
  }

  _buildFogAndLights() {
    this.fog = new THREE.FogExp2('#242d5a', 0.0106);
    this.scene.fog = this.fog;

    this.hemiLight = new THREE.HemisphereLight('#5c78c8', '#1b2038', 0.85);
    this.scene.add(this.hemiLight);

    // Front-top key directional light angled slightly from camera-side so building facades & textures read clearly!
    this.dirLight = new THREE.DirectionalLight('#a8d0ff', 1.25);
    this.dirLight.position.set(18, 42, 46);
    this.dirLight.castShadow = false;
    this.scene.add(this.dirLight);
    this.scene.add(this.dirLight.target);

    // Subtle cool cyan tidelight rim light from north-sky behind buildings
    this.rimLight = new THREE.DirectionalLight('#68d0ff', 0.52);
    this.rimLight.position.set(-20, 26, -42);
    this.scene.add(this.rimLight);
  }

  _buildSkyDome() {
    const geo = new THREE.SphereGeometry(260, 32, 24);
    this.skyUniforms = {
      uZenith: { value: new THREE.Color('#0c1330') },
      uMid: { value: new THREE.Color('#202b5e') },
      uHorizon: { value: new THREE.Color('#43447e') },
      uSunDir: { value: new THREE.Vector3(0.18, 0.42, -0.88).normalize() },
      uSunColor: { value: new THREE.Color('#a8d0ff') },
      uTime: { value: 0 },
      uAurora: { value: 0.5 },
      uStorm: { value: 0.0 },
    };
    const mat = new THREE.ShaderMaterial({
      side: THREE.BackSide,
      depthWrite: false,
      uniforms: this.skyUniforms,
      vertexShader: `
        varying vec3 vWorldDir;
        void main() {
          vec4 wp = modelMatrix * vec4(position, 1.0);
          vWorldDir = normalize(position);
          gl_Position = projectionMatrix * viewMatrix * wp;
        }
      `,
      fragmentShader: `
        uniform vec3 uZenith, uMid, uHorizon, uSunDir, uSunColor;
        uniform float uTime, uAurora, uStorm;
        varying vec3 vWorldDir;
        float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123); }
        float noise(vec2 p) {
          vec2 i = floor(p), f = fract(p);
          f = f * f * (3.0 - 2.0 * f);
          return mix(mix(hash(i), hash(i + vec2(1,0)), f.x), mix(hash(i + vec2(0,1)), hash(i + vec2(1,1)), f.x), f.y);
        }
        void main() {
          vec3 d = normalize(vWorldDir);
          float h = clamp(d.y, 0.0, 1.0);
          vec3 col = mix(uHorizon, uMid, smoothstep(0.0, 0.30, h));
          col = mix(col, uZenith, smoothstep(0.24, 0.88, h));

          float sunDot = max(dot(d, normalize(uSunDir)), 0.0);
          col += uSunColor * pow(sunDot, 10.0) * 0.28 * (1.0 - uStorm * 0.7);
          col += uSunColor * pow(sunDot, 64.0) * 0.30 * (1.0 - uStorm * 0.85);

          if (d.y > 0.01) {
            vec2 uv = d.xz / (d.y + 0.22) * 1.4;
            float n1 = noise(uv + vec2(uTime * 0.012, uTime * 0.005));
            float n2 = noise(uv * 2.3 - vec2(uTime * 0.018, 0.0));
            float cloud = smoothstep(0.46, 0.82, n1 * 0.65 + n2 * 0.35) * smoothstep(0.01, 0.22, d.y) * smoothstep(0.92, 0.32, d.y);
            vec3 cloudCol = mix(uHorizon * 1.2, vec3(0.48, 0.54, 0.80), 0.35);
            col = mix(col, cloudCol, cloud * (0.30 + uStorm * 0.32));
          }

          if (uAurora > 0.05 && d.y > 0.12) {
            float wave = sin(d.x * 5.2 + uTime * 0.22 + sin(d.z * 3.1 - uTime * 0.15));
            float band = exp(-pow((d.y - 0.30 - wave * 0.07) * 7.2, 2.0));
            float shimmer = 0.55 + 0.45 * sin(d.x * 16.0 - uTime * 0.7 + d.z * 9.0);
            vec3 aurCol = mix(vec3(0.22, 0.88, 1.0), vec3(0.62, 0.42, 1.0), 0.5 + 0.5 * sin(d.x * 3.0 + uTime * 0.2));
            col += aurCol * band * shimmer * uAurora * 0.36 * (1.0 - uStorm * 0.8);
          }

          col = mix(col, col * vec3(0.56, 0.62, 0.74), uStorm * 0.62);
          gl_FragColor = vec4(col, 1.0);
        }
      `,
    });
    this.skyDome = new THREE.Mesh(geo, mat);
    this.scene.add(this.skyDome);
  }

  _buildMoonAndStars() {
    this.moonTexCrescent = makeMoonTex(true);
    this.moonTexFull = makeMoonTex(false);
    this.moonMat = new THREE.SpriteMaterial({
      map: this.moonTexFull,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      fog: false,
    });
    // Giant luminous moon hovering dramatically in the NORTHERN sky (-Z) straight behind the Gothic skyline!
    this.moonSprite = new THREE.Sprite(this.moonMat);
    this.moonSprite.position.set(10, 29, -125);
    this.moonSprite.scale.set(30, 30, 1);
    this.scene.add(this.moonSprite);

    const count = this.quality === 'low' ? 1000 : 2600;
    const pos = new Float32Array(count * 3);
    const col = new Float32Array(count * 3);
    const palette = [new THREE.Color('#ffffff'), new THREE.Color('#bfe8ff'), new THREE.Color('#ffe8b6'), new THREE.Color('#d9c2ff')];
    for (let i = 0; i < count; i++) {
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(0.08 + Math.random() * 0.90);
      const r = 195 + Math.random() * 25;
      pos[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      pos[i * 3 + 1] = r * Math.cos(phi);
      pos[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
      const c = palette[i % palette.length];
      col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
    }
    const sGeo = new THREE.BufferGeometry();
    sGeo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    sGeo.setAttribute('color', new THREE.BufferAttribute(col, 3));
    this.starMat = new THREE.PointsMaterial({
      size: 1.85,
      map: makeSoftCircleTex(32),
      vertexColors: true,
      transparent: true,
      opacity: 0.95,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      fog: false,
    });
    this.starField = new THREE.Points(sGeo, this.starMat);
    this.scene.add(this.starField);
  }

  _buildWater() {
    const geo = new THREE.PlaneGeometry(520, 260, 110, 56);
    geo.rotateX(-Math.PI / 2);
    this.waterUniforms = {
      uTime: { value: 0 },
      uDeepColor: { value: new THREE.Color('#0c1b42') },
      uShallowColor: { value: new THREE.Color('#2a6ec0') },
      uMoonDir: { value: new THREE.Vector3(0.18, 0.42, -0.88).normalize() },
      uMoonColor: { value: new THREE.Color('#ffe8b6') },
      uFogColor: { value: new THREE.Color('#242d5a') },
      uFogDensity: { value: 0.0106 },
    };
    const mat = new THREE.ShaderMaterial({
      transparent: true,
      uniforms: this.waterUniforms,
      vertexShader: `
        uniform float uTime;
        varying vec3 vWorldPos;
        void main() {
          vec3 p = position;
          p.y += sin(p.x * 0.24 + uTime * 1.15) * 0.06 + cos(p.z * 0.28 - uTime * 0.92) * 0.06;
          vec4 wp = modelMatrix * vec4(p, 1.0);
          vWorldPos = wp.xyz;
          gl_Position = projectionMatrix * viewMatrix * wp;
        }
      `,
      fragmentShader: `
        uniform float uTime, uFogDensity;
        uniform vec3 uDeepColor, uShallowColor, uMoonDir, uMoonColor, uFogColor;
        varying vec3 vWorldPos;
        float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
        float noise(vec2 p) {
          vec2 i = floor(p), f = fract(p);
          f = f * f * (3.0 - 2.0 * f);
          return mix(mix(hash(i), hash(i+vec2(1,0)), f.x), mix(hash(i+vec2(0,1)), hash(i+vec2(1,1)), f.x), f.y);
        }
        void main() {
          vec3 V = normalize(cameraPosition - vWorldPos);
          vec2 uv = vWorldPos.xz * 0.16;
          float n1 = noise(uv + vec2(uTime * 0.14, uTime * 0.08));
          float n2 = noise(uv * 2.1 - vec2(uTime * 0.11, -uTime * 0.16));
          vec3 N = normalize(vec3((n1 - 0.5) * 0.24, 1.0, (n2 - 0.5) * 0.24));

          float fresnel = pow(1.0 - max(dot(N, V), 0.0), 3.0);
          float nearBridge = exp(-pow(vWorldPos.x * 0.10, 2.0));
          float nearMill = exp(-pow((vWorldPos.x + 40.5) * 0.14, 2.0));
          float isBrook = clamp(nearBridge + nearMill, 0.0, 1.0);
          vec3 col = mix(uDeepColor, uShallowColor, fresnel * 0.65 + isBrook * 0.45);

          // Pinpoint bioluminescent starlight sparkles (zero square blocks!)
          vec2 p1 = vWorldPos.xz * 2.4 + vec2(uTime * 0.22, -uTime * 0.15);
          vec2 c1 = floor(p1), f1 = fract(p1) - 0.5;
          vec2 j1 = vec2(hash(c1) - 0.5, hash(c1 + 19.3) - 0.5) * 0.55;
          float star1 = exp(-length(f1 - j1) * 22.0) * smoothstep(0.68, 0.99, hash(c1 + 4.7)) * (0.45 + 0.55 * sin(uTime * 3.6 + hash(c1 + 7.1) * 20.0));

          vec2 p2 = vWorldPos.xz * 4.6 + vec2(-uTime * 0.18, uTime * 0.26);
          vec2 c2 = floor(p2), f2 = fract(p2) - 0.5;
          vec2 j2 = vec2(hash(c2 + 31.0) - 0.5, hash(c2 + 73.0) - 0.5) * 0.6;
          float star2 = exp(-length(f2 - j2) * 26.0) * smoothstep(0.76, 0.99, hash(c2 + 11.3)) * (0.4 + 0.6 * cos(uTime * 4.8 + hash(c2) * 25.0));
          col += vec3(0.58, 0.94, 1.0) * (star1 * 1.15 + star2 * 0.85) * (0.45 + isBrook * 1.25);

          // Warm golden bridge-lantern water reflections
          float bridgeGlow = exp(-dot(vWorldPos.xz * vec2(0.18, 0.22), vWorldPos.xz * vec2(0.18, 0.22)));
          float rippleBand = 0.55 + 0.45 * sin(vWorldPos.z * 3.8 + uTime * 2.6 + n1 * 4.5);
          col += vec3(1.0, 0.76, 0.42) * bridgeGlow * rippleBand * 0.38;

          // Moonlight water path glints
          vec3 H = normalize(normalize(uMoonDir) + V);
          float spec = pow(max(dot(N, H), 0.0), 72.0);
          col += uMoonColor * spec * 1.15;

          float caust = smoothstep(0.62, 0.86, n1 * 0.55 + n2 * 0.45);
          col += vec3(0.32, 0.74, 1.0) * caust * (0.14 + isBrook * 0.28);

          float dist = length(cameraPosition - vWorldPos);
          float fogF = 1.0 - exp(-pow(dist * uFogDensity, 2.0));
          col = mix(col, uFogColor, clamp(fogF, 0.0, 1.0));
          gl_FragColor = vec4(col, 0.93);
        }
      `,
    });
    this.waterMesh = new THREE.Mesh(geo, mat);
    this.waterMesh.position.set(20, -0.82, -15);
    this.scene.add(this.waterMesh);
  }

  _buildWeatherParticles() {
    const scale = this.quality === 'low' ? 0.45 : (this.quality === 'medium' ? 0.72 : 1.0);
    const softTex = makeSoftCircleTex(32);
    const petalTex = makePetalTex();

    // Tidelight fireflies
    this.fireflies = this._makeParticlePool(Math.round(280 * scale), 62, 26, 12, 0.38, softTex, ['#5ce1ff', '#ffd479', '#b8a8ff']);
    this.scene.add(this.fireflies.points);

    // Snowflakes
    this.snow = this._makeParticlePool(Math.round(2200 * scale), 72, 34, 28, 0.34, softTex, ['#ffffff', '#e6f2ff', '#d4e8ff']);
    this.scene.add(this.snow.points);

    // Slanted Rain Streaks
    const rCount = Math.round(1800 * scale);
    const rPos = new Float32Array(rCount * 6);
    this.rainSeeds = new Float32Array(rCount * 3);
    for (let i = 0; i < rCount; i++) {
      const x = (Math.random() - 0.5) * 68;
      const y = Math.random() * 26;
      const z = -12 + Math.random() * 26;
      this.rainSeeds[i * 3] = x; this.rainSeeds[i * 3 + 1] = y; this.rainSeeds[i * 3 + 2] = z;
      rPos[i * 6] = x; rPos[i * 6 + 1] = y; rPos[i * 6 + 2] = z;
      rPos[i * 6 + 3] = x - 0.22; rPos[i * 6 + 4] = y - 1.25; rPos[i * 6 + 5] = z;
    }
    const rGeo = new THREE.BufferGeometry();
    rGeo.setAttribute('position', new THREE.BufferAttribute(rPos, 3));
    this.rainLines = new THREE.LineSegments(rGeo, new THREE.LineBasicMaterial({ color: '#c0e0ff', transparent: true, opacity: 0.48, depthWrite: false }));
    this.rainLines.visible = false;
    this.scene.add(this.rainLines);

    // Swirling Crimson Maple Leaves & Lavender Blossom Petals (sweeping dramatically across 2.5D foreground & midground!)
    this.leaves = this._makeParticlePool(Math.round(480 * scale), 68, 28, 22, 0.56, petalTex, ['#ff4b5c', '#ff7b54', '#c9a0ff', '#9be7ff']);
    this.scene.add(this.leaves.points);
  }

  _makeParticlePool(count, spreadX, spreadZ, maxY, size, map, hexList) {
    const pos = new Float32Array(count * 3);
    const col = new Float32Array(count * 3);
    const vel = new Float32Array(count * 3);
    const colors = hexList.map((h) => new THREE.Color(h));
    for (let i = 0; i < count; i++) {
      pos[i * 3] = (Math.random() - 0.5) * spreadX;
      pos[i * 3 + 1] = 0.5 + Math.random() * maxY;
      pos[i * 3 + 2] = -spreadZ * 0.45 + Math.random() * spreadZ;
      vel[i * 3] = (Math.random() - 0.5) * 0.9;
      vel[i * 3 + 1] = 0.6 + Math.random() * 1.1;
      vel[i * 3 + 2] = (Math.random() - 0.5) * 0.9;
      const c = colors[i % colors.length];
      col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
    const mat = new THREE.PointsMaterial({ size, map, vertexColors: true, transparent: true, opacity: 0.88, blending: THREE.AdditiveBlending, depthWrite: false });
    return { points: new THREE.Points(geo, mat), geo, mat, vel, count, spreadX, spreadZ, maxY };
  }

  _buildPromenadePuddles() {
    // Reflective wet rain puddles + animated expanding ripple rings positioned cleanly along the 2.5D promenade!
    this.puddleMat = new THREE.MeshStandardMaterial({
      color: '#344c80',
      roughness: 0.05,
      metalness: 0.78,
      transparent: true,
      opacity: 0.0,
      depthWrite: false,
    });
    const puddleSpots = [];
    for (let x = -82; x <= 68; x += 11.5) {
      if (Math.abs(x) < 8.5) continue;
      puddleSpots.push([x, 0.125, ((Math.abs(x) * 7) % 3) - 1.0, 1.55 + (Math.abs(x) % 1.1)]);
    }
    puddleSpots.push([-2.4, 1.68, 0.3, 1.05], [2.4, 1.68, -0.3, 1.05]);
    for (const [x, y, z, r] of puddleSpots) {
      const m = new THREE.Mesh(new THREE.CircleGeometry(r, 20), this.puddleMat);
      m.rotation.x = -Math.PI / 2;
      m.position.set(x, y, z);
      this.scene.add(m);
      this.puddleMeshes.push(m);
    }

    const ringGeo = new THREE.RingGeometry(0.14, 0.19, 18);
    ringGeo.rotateX(-Math.PI / 2);
    for (let i = 0; i < 22; i++) {
      const m = new THREE.MeshBasicMaterial({ color: '#cceaff', transparent: true, opacity: 0.0, side: THREE.DoubleSide, depthWrite: false });
      const mesh = new THREE.Mesh(ringGeo, m);
      const sp = puddleSpots[i % puddleSpots.length];
      mesh.position.set(sp[0], sp[1] + 0.02, sp[2]);
      this.scene.add(mesh);
      this.ripples.push({ mesh, mat: m, phase: Math.random(), spot: sp });
    }
  }

  _buildMeteors() {
    // 7 Blazing shooting stars streaking diagonally across the northern night sky behind the Gothic spires!
    for (let i = 0; i < 7; i++) {
      const geo = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0, 0), new THREE.Vector3(-12, 5.2, 0)]);
      const mat = new THREE.LineBasicMaterial({ color: i % 2 === 0 ? '#a8ecff' : '#ffe39e', transparent: true, opacity: 0.0, blending: THREE.AdditiveBlending });
      const line = new THREE.Line(geo, mat);
      this.scene.add(line);
      this.meteors.push({ line, mat, life: -Math.random() * 4.5, maxLife: 1.3 + Math.random() * 1.0, vel: new THREE.Vector3(38, -16.5, 0) });
    }
  }

  registerLampLight(light) {
    this.lampLights.push(light);
  }

  setTimeMode(mode, instant = false) {
    this.timeMode = mode;
    let p = mode;
    if (mode === 'realtime') {
      const h = new Date().getHours();
      p = (h >= 5 && h < 11) ? 'dawn' : ((h >= 16 && h < 20) ? 'dusk' : 'night');
    }
    this.resolvedPeriod = TIME_PRESETS[p] ? p : 'night';
    const cfg = TIME_PRESETS[this.resolvedPeriod];
    this.targetPreset = cfg;
    this.currentBloomTarget = cfg.bloomStrength;
    if (instant) this._applyPresetImmediate(cfg);
    return this.resolvedPeriod;
  }

  _applyPresetImmediate(cfg) {
    this.skyUniforms.uZenith.value.copy(cfg.zenith);
    this.skyUniforms.uMid.value.copy(cfg.mid);
    this.skyUniforms.uHorizon.value.copy(cfg.horizon);
    this.skyUniforms.uSunDir.value.copy(cfg.sunDir);
    this.skyUniforms.uSunColor.value.copy(cfg.sunColor);
    this.skyUniforms.uAurora.value = cfg.auroraStrength;
    this.fog.color.copy(cfg.fogColor);
    this.fog.density = cfg.fogDensity;
    this.dirLight.color.copy(cfg.sunColor);
    this.dirLight.intensity = cfg.sunIntensity;
    this.hemiLight.color.copy(cfg.hemiSky);
    this.hemiLight.groundColor.copy(cfg.hemiGround);
    this.hemiLight.intensity = cfg.hemiIntensity;
    this.waterUniforms.uDeepColor.value.copy(cfg.waterDeep);
    this.waterUniforms.uShallowColor.value.copy(cfg.waterShallow);
    this.waterUniforms.uMoonDir.value.copy(cfg.sunDir);
    this.waterUniforms.uFogColor.value.copy(cfg.fogColor);
    this.waterUniforms.uFogDensity.value = cfg.fogDensity;
    this.starMat.opacity = this.starsEnabled ? cfg.starOpacity : 0.0;
    this.moonMat.opacity = cfg.moonOpacity;
    for (const l of this.lampLights) l.intensity = cfg.lampIntensity;
  }

  toggleMoonPhase() {
    this.moonCrescent = !this.moonCrescent;
    this.moonMat.map = this.moonCrescent ? this.moonTexCrescent : this.moonTexFull;
    this.moonMat.needsUpdate = true;
    return this.moonCrescent ? '眉月' : '满月';
  }

  toggleStars() {
    this.starsEnabled = !this.starsEnabled;
    this.starField.visible = this.starsEnabled;
    return this.starsEnabled;
  }

  setWeather(weather) {
    this.weather = weather;
    this.rainLines.visible = (weather === 'rain_puddles');
    this.snow.points.visible = (weather === 'snow_light' || weather === 'snow_heavy');
    this.leaves.points.visible = (weather === 'meteor_leaves');
    this.fireflies.points.visible = (weather === 'clear' || weather === 'meteor_leaves');
    this.snow.mat.opacity = weather === 'snow_heavy' ? 0.92 : 0.64;
    this.snow.mat.size = weather === 'snow_heavy' ? 0.42 : 0.28;
  }

  setExteriorAtmosphereVisible(vis) {
    this.waterMesh.visible = vis;
    this.moonSprite.visible = vis;
    this.starField.visible = vis && this.starsEnabled;
    for (const pm of this.puddleMeshes) pm.visible = vis;
    for (const rp of this.ripples) rp.mesh.visible = vis;
    for (const mt of this.meteors) mt.line.visible = vis;
  }

  update(dt, elapsed, focusPos) {
    const step = Math.min(dt, 0.06);
    this.skyUniforms.uTime.value = elapsed;
    this.waterUniforms.uTime.value = elapsed;

    const cx = focusPos ? focusPos.x : 0;
    // Sky, stars, moon, and shadow frustum glide seamlessly along X with smooth parallax!
    this.skyDome.position.x = cx;
    this.starField.position.x = cx * 0.95;
    this.moonSprite.position.set(cx * 0.88 + 9.0, 27.5, -125);
    this.dirLight.position.set(cx + 18, 42, 46);
    this.dirLight.target.position.set(cx, 0, -4);
    this.dirLight.target.updateMatrixWorld();

    const cfg = this.targetPreset || TIME_PRESETS.night;
    const k = Math.min(1.0, step * 2.2);
    this.skyUniforms.uZenith.value.lerp(cfg.zenith, k);
    this.skyUniforms.uMid.value.lerp(cfg.mid, k);
    this.skyUniforms.uHorizon.value.lerp(cfg.horizon, k);
    this.skyUniforms.uSunDir.value.lerp(cfg.sunDir, k).normalize();
    this.skyUniforms.uSunColor.value.lerp(cfg.sunColor, k);
    this.skyUniforms.uAurora.value += (cfg.auroraStrength - this.skyUniforms.uAurora.value) * k;

    const wantStorm = this.weather === 'rain_puddles' ? 1.0 : 0.0;
    this.skyUniforms.uStorm.value += (wantStorm - this.skyUniforms.uStorm.value) * k;
    this.rainWetness += (wantStorm - this.rainWetness) * Math.min(1.0, step * 1.4);
    const wantSnow = this.weather === 'snow_heavy' ? 1.0 : (this.weather === 'snow_light' ? 0.45 : 0.0);
    this.snowBlend += (wantSnow - this.snowBlend) * Math.min(1.0, step * 1.1);

    const targetFogD = cfg.fogDensity + (this.weather === 'snow_heavy' ? 0.0042 : (this.weather === 'rain_puddles' ? 0.0030 : 0.0));
    this.fog.color.lerp(cfg.fogColor, k);
    this.fog.density += (targetFogD - this.fog.density) * k;
    this.dirLight.color.lerp(cfg.sunColor, k);
    this.dirLight.intensity += (cfg.sunIntensity * (1.0 - wantStorm * 0.35) - this.dirLight.intensity) * k;
    this.hemiLight.color.lerp(cfg.hemiSky, k);
    this.hemiLight.groundColor.lerp(cfg.hemiGround, k);
    this.hemiLight.intensity += (cfg.hemiIntensity - this.hemiLight.intensity) * k;

    this.waterUniforms.uDeepColor.value.lerp(cfg.waterDeep, k);
    this.waterUniforms.uShallowColor.value.lerp(cfg.waterShallow, k);
    this.waterUniforms.uMoonDir.value.copy(this.skyUniforms.uSunDir.value);
    this.waterUniforms.uFogColor.value.copy(this.fog.color);
    this.waterUniforms.uFogDensity.value = this.fog.density;

    const flicker = 1.0 + Math.sin(elapsed * 4.2) * 0.035;
    for (let i = 0; i < this.lampLights.length; i++) {
      this.lampLights[i].intensity += (cfg.lampIntensity * flicker - this.lampLights[i].intensity) * k;
    }

    if (this.starsEnabled) {
      this.starMat.opacity = cfg.starOpacity * (1.0 - wantStorm * 0.78) * (0.86 + 0.14 * Math.sin(elapsed * 1.6));
      this.starField.rotation.y = elapsed * 0.003;
    }
    this.moonMat.opacity = cfg.moonOpacity * (1.0 - wantStorm * 0.65);

    // Fireflies centered smoothly around current promenade X
    if (this.fireflies.points.visible) {
      const a = this.fireflies.geo.attributes.position.array;
      for (let i = 0; i < this.fireflies.count; i++) {
        a[i * 3] += Math.sin(elapsed * 0.8 + i) * step * 0.45;
        a[i * 3 + 1] += Math.cos(elapsed * 1.1 + i * 0.7) * step * 0.22;
        if (Math.abs(a[i * 3] - cx) > 34) a[i * 3] = cx + (Math.random() - 0.5) * 60;
        if (a[i * 3 + 1] < 0.4 || a[i * 3 + 1] > 12) a[i * 3 + 1] = 1.0 + Math.random() * 10;
      }
      this.fireflies.geo.attributes.position.needsUpdate = true;
    }

    // Snowfall tracking X
    if (this.snow.points.visible) {
      const a = this.snow.geo.attributes.position.array;
      const spd = this.weather === 'snow_heavy' ? 4.2 : 2.1;
      for (let i = 0; i < this.snow.count; i++) {
        a[i * 3] += (Math.sin(elapsed * 0.9 + i) * 0.8 + (this.weather === 'snow_heavy' ? 1.5 : 0.45)) * step;
        a[i * 3 + 1] -= this.snow.vel[i * 3 + 1] * spd * step;
        if (a[i * 3 + 1] < -0.5 || Math.abs(a[i * 3] - cx) > 38) {
          a[i * 3] = cx + (Math.random() - 0.5) * this.snow.spreadX;
          a[i * 3 + 1] = this.snow.maxY;
          a[i * 3 + 2] = -12 + Math.random() * this.snow.spreadZ;
        }
      }
      this.snow.geo.attributes.position.needsUpdate = true;
    }

    // Rain streaks + wet puddles + ripples
    this.puddleMat.opacity = this.rainWetness * 0.60;
    if (this.rainLines.visible) {
      const a = this.rainLines.geometry.attributes.position.array;
      const rCount = this.rainSeeds.length / 3;
      for (let i = 0; i < rCount; i++) {
        let x = this.rainSeeds[i * 3] - 4.8 * step;
        let y = this.rainSeeds[i * 3 + 1] - 32.0 * step;
        let z = this.rainSeeds[i * 3 + 2];
        if (y < -0.5 || Math.abs(x - cx) > 36) {
          x = cx + (Math.random() - 0.5) * 68;
          y = 20 + Math.random() * 10;
          z = -12 + Math.random() * 24;
        }
        this.rainSeeds[i * 3] = x; this.rainSeeds[i * 3 + 1] = y; this.rainSeeds[i * 3 + 2] = z;
        a[i * 6] = x; a[i * 6 + 1] = y; a[i * 6 + 2] = z;
        a[i * 6 + 3] = x - 0.24; a[i * 6 + 4] = y - 1.35; a[i * 6 + 5] = z;
      }
      this.rainLines.geometry.attributes.position.needsUpdate = true;

      for (const rp of this.ripples) {
        rp.phase += step * 1.45;
        if (rp.phase >= 1.0) {
          rp.phase -= 1.0;
          rp.mesh.position.set(
            rp.spot[0] + (Math.random() - 0.5) * rp.spot[3],
            rp.spot[1] + 0.02,
            rp.spot[2] + (Math.random() - 0.5) * rp.spot[3],
          );
        }
        const s = 0.5 + rp.phase * 3.6;
        rp.mesh.scale.set(s, 1, s);
        rp.mat.opacity = Math.sin(rp.phase * Math.PI) * 0.52 * this.rainWetness;
      }
    } else {
      for (const rp of this.ripples) rp.mat.opacity = 0;
    }

    // Sweeping Crimson Maple Leaves & Lavender Petals + Northern-Sky Meteors!
    if (this.leaves.points.visible) {
      const a = this.leaves.geo.attributes.position.array;
      for (let i = 0; i < this.leaves.count; i++) {
        a[i * 3] += (1.75 + Math.sin(elapsed * 1.3 + i) * 0.85) * step;
        a[i * 3 + 1] -= this.leaves.vel[i * 3 + 1] * 1.15 * step;
        if (a[i * 3 + 1] < 0.0 || Math.abs(a[i * 3] - cx) > 38) {
          a[i * 3] = cx - 24 + (Math.random() - 0.5) * 62;
          a[i * 3 + 1] = 10 + Math.random() * 14;
          a[i * 3 + 2] = -10 + Math.random() * 22;
        }
      }
      this.leaves.geo.attributes.position.needsUpdate = true;

      for (const mt of this.meteors) {
        mt.life += step;
        if (mt.life > mt.maxLife) {
          mt.life = -0.5 - Math.random() * 3.2;
          mt.mat.opacity = 0;
          mt.line.position.set(cx - 48 + Math.random() * 72, 34 + Math.random() * 24, -95 - Math.random() * 25);
        } else if (mt.life > 0) {
          mt.line.position.addScaledVector(mt.vel, step);
          const p = mt.life / mt.maxLife;
          mt.mat.opacity = Math.sin(p * Math.PI) * 0.92;
        }
      }
    } else {
      for (const mt of this.meteors) mt.mat.opacity = 0;
    }
  }
}
