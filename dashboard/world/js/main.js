import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

import { WorldEnvironment } from './environment.js';
import { TownBuilder, LANDMARKS, samplePromenadeHeight } from './town_builder.js';
import { XiaoXiCharacter } from './xiaoxi_character.js';
import { WorldAudioEngine } from './audio_engine.js';
import { MemoryConstellation3D } from './memory_constellation.js';
import {
  renderNativeTab, TAB_LABELS, GalgameChatController, showToast, openLightbox, apiPost, esc,
} from './native_panels.js';

const WEATHERS = ['clear', 'snow_light', 'snow_heavy', 'rain_puddles', 'meteor_leaves'];
const QUALITIES = [
  { id: 'high', label: '画质: 高', dpr: 1.25, bloom: true },
  { id: 'medium', label: '画质: 中', dpr: 1.0, bloom: true },
  { id: 'low', label: '画质: 流畅', dpr: 0.85, bloom: false },
];

const PET_LINES = [
  '唔呀～老大摸头好舒服，大肥鱼尾巴翘起来啦 ✨',
  '嘿嘿，再多摸两下今天就能画出绝世神图！',
  '汐光长街的海风加上老大的摸摸头，幸福度 +100% 🌊',
  '咕噜咕噜～被老大投喂精神能量啦！',
];

const RICE_LINES = [
  '🍚 唔姆唔姆！老大添的一大盆热乎白饭真香～大肥鱼吃得肚皮圆滚滚！',
  '🍚 哇哇是刚出锅的白米饭！再来一勺星海鱼汤就完美啦！',
  '🍚 碳水能量补满 100%！今天也要元气满满地画画和陪老大聊天！',
];

const ECO_STROLL_XS = [-76, -56, -36, -16, 0, 20, 40, 60, 82];

class TidelightWorldApp {
  constructor() {
    this.canvas = document.getElementById('worldCanvas');
    this.inShell = (window.self !== window.top) || (new URLSearchParams(window.location.search).get('in_shell') === '1');
    this.tabActive = true;
    this.renderActive = !document.hidden;
    this.rafId = null;
    this.lastRenderAt = 0;
    this.currentDrawerTabId = 'home';
    this.isMobile = window.innerWidth <= 820;
    this.qualityIdx = this.isMobile ? 2 : 0;
    this.activeInterior = null;
    this.nearLandmark = null;
    this.drawerOpen = false;
    this.uiHidden = false;
    this.liveFlags = { gpuOnline: false, thinking: false, playingGame: false, asleep: false };
    this.lastLiveUrls = { phone: '', bili: '', paintings: '' };
    this.lastPaintings = [];
    this.signpostEls = new Map();

    // Living Digital-Life Ecosystem Autopilot (on by default; yields immediately to any user key/click!)
    this.ecoMode = true;
    this.lastUserInputAt = performance.now();
    this.ecoNextDecisionAt = 0;
    this.ecoStrollIdx = 4;

    // Transient head bubble override
    this.transientBubbleUntil = 0;
    this.transientBubbleText = '';
    this.petCount = 0;
    this.riceCount = 0;

    // 2.5D Low-Angle Telephoto Side-Scrolling Cinema Camera State
    this.camPos = new THREE.Vector3(-1.5, 4.5, 22.0);
    this.camLook = new THREE.Vector3(-1.0, 3.6, -2.0);
    this.camZoom = 1.0;
    this.camDragOffset = { x: 0, y: 0 };
    this.mouseNdc = { x: 0, y: 0 };
    this.isDragging = false;
    this.pointerDownPos = { x: 0, y: 0 };
    this.lastDragPos = { x: 0, y: 0 };
    this.lastHoverCheckAt = 0;
    this.hoveredTarget = null;

    this._initRenderer();
    this.env = new WorldEnvironment(this.scene, QUALITIES[this.qualityIdx].id);
    this.town = new TownBuilder(this.scene, this.env, (pct, msg) => this._setLoading(pct, msg));
    this.xiaoxi = new XiaoXiCharacter(this.scene);
    this.audio = new WorldAudioEngine();
    this.vnChat = new GalgameChatController(this);
    this.constellation = null;

    this._bindUI();
    this._boot();
  }

  _initRenderer() {
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(34, window.innerWidth / window.innerHeight, 0.25, 380);
    this.camera.position.copy(this.camPos);
    this.camera.lookAt(this.camLook);

    this.renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: true, powerPreference: 'default' });
    this.renderer.setSize(window.innerWidth, window.innerHeight);
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, QUALITIES[this.qualityIdx].dpr));
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.15;
    this.renderer.shadowMap.enabled = false;

    // PMREM Studio Environment Reflections: brings beveled stone, marble, brass, wrought iron & sculpted hero meshes alive!
    try {
      const pmrem = new THREE.PMREMGenerator(this.renderer);
      const envRT = pmrem.fromScene(new RoomEnvironment(), 0.04);
      this.scene.environment = envRT.texture;
      if ('environmentIntensity' in this.scene) {
        this.scene.environmentIntensity = 0.42;
      }
      pmrem.dispose();
    } catch (e) {
      console.warn('PMREM init note:', e);
    }

    this.composer = new EffectComposer(this.renderer);
    this.composer.addPass(new RenderPass(this.scene, this.camera));
    // Half-resolution Bloom pass: identical dreamy anime glow with ~75% lower GPU fillrate!
    this.bloomPass = new UnrealBloomPass(
      new THREE.Vector2(Math.max(128, Math.round(window.innerWidth * 0.5)), Math.max(128, Math.round(window.innerHeight * 0.5))),
      0.42,
      0.54,
      0.80,
    );
    this.composer.addPass(this.bloomPass);
    this.composer.addPass(new OutputPass());

    this.raycaster = new THREE.Raycaster();
    window.addEventListener('resize', () => this._onResize());
  }

  _onResize() {
    const w = window.innerWidth, h = window.innerHeight;
    if (w < 10 || h < 10) return;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
    this.composer.setSize(w, h);
    if (this.bloomPass?.resolution) {
      this.bloomPass.resolution.set(Math.max(128, Math.round(w * 0.5)), Math.max(128, Math.round(h * 0.5)));
    }
  }

  _setLoading(pct, msg) {
    const bar = document.getElementById('loadingBar');
    const sub = document.getElementById('loadingSub');
    if (bar) bar.style.width = `${Math.min(100, pct)}%`;
    if (sub && msg) sub.textContent = msg;
  }

  async _boot() {
    try {
      this._setLoading(10, '唤醒主角大肥鱼高清动作精灵...');
      await Promise.all([
        this.town.buildAll(),
        this.xiaoxi.loadSprites(),
      ]);

      // Attach 3D Interactive Memory Constellation inside ★ 观星钟楼 Interior!
      const clockInt = this.town.interiorGroups.clocktower;
      if (clockInt && clockInt.group) {
        this.constellation = new MemoryConstellation3D(clockInt.group, (node) => this._renderConstellationDetail(node));
      }

      this._buildSignposts();
      this._setLoading(98, '同步小汐实时状态与光影...');
      void this._pollLiveObservatory();
      setInterval(() => { void this._pollLiveObservatory(); }, 10000);

      // Handle optional ?tab=xxx deep link natively (zero jump to legacy dashboard!)
      const sp = new URLSearchParams(window.location.search);
      const initTab = sp.get('tab');
      if (initTab && TAB_LABELS[initTab]) {
        setTimeout(() => this.openNativeTab(initTab), 550);
      }

      this.clock = new THREE.Clock();
      this._animate();
      setTimeout(() => {
        document.getElementById('loadingVeil')?.classList.add('done');
      }, 240);
    } catch (err) {
      console.error('World boot error:', err);
      this._setLoading(100, `初始化异常: ${err.message}`);
    }
  }

  _buildSignposts() {
    const layer = document.getElementById('signpostLayer');
    if (!layer) return;
    layer.innerHTML = '';
    for (const lm of LANDMARKS) {
      const el = document.createElement('button');
      el.className = `signpost-tag${lm.interior ? ' star-tag' : ''}`;
      el.textContent = `${lm.icon} ${lm.name}`;
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        this.lastUserInputAt = performance.now();
        this.teleportToLandmark(lm.id, true);
      });
      layer.appendChild(el);
      this.signpostEls.set(lm.id, el);
    }
  }

  _bindUI() {
    document.querySelectorAll('#timeGroup .ctrl-btn').forEach((btn) => {
      btn.addEventListener('click', () => this.setTimeMode(btn.dataset.time));
    });
    document.querySelectorAll('#weatherGroup .ctrl-btn').forEach((btn) => {
      btn.addEventListener('click', () => this.setWeather(btn.dataset.weather));
    });

    document.getElementById('btnWatch')?.addEventListener('click', () => this.openNativeTab('home'));
    document.getElementById('btnMoon')?.addEventListener('click', () => {
      const lbl = this.env.toggleMoonPhase();
      document.getElementById('btnMoon').textContent = `月相(L): ${lbl}`;
    });
    document.getElementById('btnStars')?.addEventListener('click', () => {
      const on = this.env.toggleStars();
      const b = document.getElementById('btnStars');
      b.textContent = `星空: ${on ? '开' : '关'}`;
      b.classList.toggle('active', on);
    });
    document.getElementById('btnRoam')?.addEventListener('click', () => this.toggleRoam());
    document.getElementById('btnAudio')?.addEventListener('click', () => this.toggleAudio());
    document.getElementById('btnHideUi')?.addEventListener('click', () => this.setUiHidden(true));
    document.getElementById('btnRestoreUi')?.addEventListener('click', () => this.setUiHidden(false));
    document.getElementById('btnQuality')?.addEventListener('click', () => this.cycleQuality());

    document.getElementById('btnHelp')?.addEventListener('click', () => document.getElementById('helpModal')?.classList.remove('hidden'));
    document.getElementById('btnCloseHelp')?.addEventListener('click', () => document.getElementById('helpModal')?.classList.add('hidden'));

    document.querySelectorAll('#landmarkDock .dock-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        this.lastUserInputAt = performance.now();
        this.teleportToLandmark(btn.dataset.loc, this.drawerOpen);
      });
    });

    document.getElementById('btnInteractPrimary')?.addEventListener('click', () => this._triggerPrimaryInteract());
    document.getElementById('btnInteractInterior')?.addEventListener('click', () => this._triggerInteriorToggle());
    document.getElementById('btnCloseDrawer')?.addEventListener('click', (e) => {
      e.stopPropagation();
      this.closeDrawer();
    });
    document.getElementById('btnDrawerExpand')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const dr = document.getElementById('moduleDrawer');
      const btn = document.getElementById('btnDrawerExpand');
      if (!dr || !btn) return;
      const wide = dr.classList.toggle('expanded');
      btn.textContent = wide ? '⤡ 缩略' : '⤢ 宽屏';
    });
    document.getElementById('btnDrawerPopout')?.addEventListener('click', (e) => {
      e.stopPropagation();
      e.preventDefault();
      if (this.inShell && window.parent && window.parent !== window) {
        this.closeDrawer();
        window.parent.postMessage({ type: 'tidelight-goto-tab', tab: this.currentDrawerTabId || 'home' }, window.location.origin);
      } else {
        const href = e.currentTarget?.getAttribute('href');
        if (href) window.location.assign(href);
      }
    });

    // Listen to parent Observatory shell active/inactive tab messages & browser visibility for 0% idle GPU!
    const syncRenderState = () => {
      this.renderActive = Boolean(this.tabActive) && !document.hidden;
      if (this.renderActive && this.clock && !this.rafId) {
        this.clock.getDelta();
        this._scheduleFrame();
      } else if (!this.renderActive && this.rafId) {
        cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
    };
    window.addEventListener('message', (e) => {
      if (e.origin !== window.location.origin) return;
      const d = e && e.data;
      if (d && d.type === 'tidelight-active') {
        this.tabActive = Boolean(d.active);
        syncRenderState();
      }
    });
    document.addEventListener('visibilitychange', () => syncRenderState());
    document.getElementById('btnDrawerInterior')?.addEventListener('click', () => {
      const key = document.getElementById('btnDrawerInterior')?.dataset.interior;
      if (key) {
        this.closeDrawer();
        this.toggleInterior(key);
      }
    });

    // 3D Memory Constellation HUD controls
    document.getElementById('btnCloseConstellation')?.addEventListener('click', () => this.exit3DMemoryConstellation());
    const doConstSearch = () => {
      const q = document.getElementById('inpConstSearch')?.value || '';
      if (this.constellation) void this.constellation.loadAndShow(q);
    };
    document.getElementById('btnConstSearch')?.addEventListener('click', doConstSearch);
    document.getElementById('inpConstSearch')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') doConstSearch();
    });

    // Cinema drag peek + Diegetic 3D Hover Reticle + Direct 3D Object Click + Click-to-Walk
    this.canvas.addEventListener('pointerdown', (e) => {
      if (this.drawerOpen && e.button === 0) {
        this.closeDrawer();
        return;
      }
      this.pointerDownPos = { x: e.clientX, y: e.clientY };
      this.lastDragPos = { x: e.clientX, y: e.clientY };
      if (e.button === 0) this.isDragging = true;
    });

    window.addEventListener('pointermove', (e) => {
      this.mouseNdc.x = (e.clientX / window.innerWidth) * 2 - 1;
      this.mouseNdc.y = -(e.clientY / window.innerHeight) * 2 + 1;
      if (this.isDragging && !this.drawerOpen) {
        const dx = e.clientX - this.lastDragPos.x;
        const dy = e.clientY - this.lastDragPos.y;
        this.lastDragPos = { x: e.clientX, y: e.clientY };
        this.camDragOffset.x = THREE.MathUtils.clamp(this.camDragOffset.x - dx * 0.018, -5.5, 5.5);
        this.camDragOffset.y = THREE.MathUtils.clamp(this.camDragOffset.y + dy * 0.012, -1.8, 3.2);
        this._hideHoverReticle();
        return;
      }
      if (!this.drawerOpen && !this.uiHidden && e.target === this.canvas) {
        const now = performance.now();
        if (now - this.lastHoverCheckAt > 42) {
          this.lastHoverCheckAt = now;
          this._update3DHover(e.clientX, e.clientY);
        }
      } else {
        this._hideHoverReticle();
      }
    });

    window.addEventListener('pointerup', (e) => {
      const wasDragging = this.isDragging;
      this.isDragging = false;
      if (!wasDragging || e.button !== 0 || this.drawerOpen) return;
      const dist = Math.hypot(e.clientX - this.pointerDownPos.x, e.clientY - this.pointerDownPos.y);
      if (dist > 6) return;

      this.lastUserInputAt = performance.now();
      const rect = this.canvas.getBoundingClientRect();
      const ndc = new THREE.Vector2(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        -((e.clientY - rect.top) / rect.height) * 2 + 1,
      );
      this.raycaster.setFromCamera(ndc, this.camera);

      // Priority 1: 3D Memory Constellation Stars (inside ★ 观星钟楼!)
      if (this.activeInterior === 'clocktower' && this.constellation?.active) {
        const star = this.constellation.raycast(this.raycaster);
        if (star) {
          this.audio.playChime('warp');
          this.constellation.handleClick(star);
          return;
        }
      }

      // Priority 2: Click XiaoXi herself -> Pet & Jump!
      if (this.xiaoxi.spriteMesh) {
        const xHits = this.raycaster.intersectObject(this.xiaoxi.spriteMesh, false);
        if (xHits.length > 0) {
          this.petXiaoXi();
          return;
        }
      }

      // Priority 3: Direct 3D Scene Object / Interior Prop Interaction!
      const interactables = this.town.getActiveInteractables(this.activeInterior);
      if (interactables.length > 0) {
        const iHits = this.raycaster.intersectObjects(interactables, false);
        if (iHits.length > 0) {
          // Pick highest-priority hit among top hits (so e.g. Mill Crystal beats Mill Wall!)
          let bestMeta = iHits[0].object.userData?.interactable;
          for (const h of iHits.slice(0, 4)) {
            const m = h.object.userData?.interactable;
            if (m && bestMeta && (m.priority || 0) > (bestMeta.priority || 0)) {
              bestMeta = m;
            }
          }
          if (bestMeta) {
            this._executeSceneAction(bestMeta);
            return;
          }
        }
      }

      // Priority 4: Click-to-Walk along the 2.5D promenade / interior floor!
      if (this.activeInterior) {
        const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -0.08);
        const hitPt = new THREE.Vector3();
        if (this.raycaster.ray.intersectPlane(plane, hitPt)) {
          this.xiaoxi.setWalkTarget(hitPt);
        }
      } else {
        const hits = this.raycaster.intersectObjects(this.town.walkableTargets, false);
        if (hits.length > 0) {
          this.xiaoxi.setWalkTarget(hits[0].point);
        } else {
          const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -0.1);
          const hitPt = new THREE.Vector3();
          if (this.raycaster.ray.intersectPlane(plane, hitPt)) {
            this.xiaoxi.setWalkTarget(hitPt);
          }
        }
      }
    });

    this.canvas.addEventListener('wheel', (e) => {
      if (this.drawerOpen) return;
      e.preventDefault();
      this.camZoom = THREE.MathUtils.clamp(this.camZoom + e.deltaY * 0.0005, 0.72, 1.38);
    }, { passive: false });

    // Keyboard shortcuts
    window.addEventListener('keydown', (e) => {
      if (e.target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
      if (['KeyA', 'KeyD', 'KeyW', 'KeyS', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Space'].includes(e.code)) {
        this.lastUserInputAt = performance.now();
      }
      this.xiaoxi.keys.add(e.code);
      if (e.code === 'Space' && !this.drawerOpen) {
        e.preventDefault();
        this.xiaoxi.triggerJump();
      } else if (e.code === 'Escape') {
        const lb = document.getElementById('worldLightbox');
        if (lb && !lb.classList.contains('hidden')) {
          lb.classList.add('hidden');
        } else if (this.drawerOpen) {
          this.closeDrawer();
        } else if (this.vnChat.isOpen()) {
          this.vnChat.close();
        } else if (this.constellation?.active) {
          this.exit3DMemoryConstellation();
        } else {
          document.getElementById('helpModal')?.classList.add('hidden');
        }
      } else if (e.code === 'KeyE' && !this.drawerOpen) {
        this._triggerPrimaryInteract();
      } else if (e.code === 'KeyF' && !this.drawerOpen) {
        this._triggerInteriorToggle();
      } else if (e.code === 'Digit0') this.setTimeMode('realtime');
      else if (e.code === 'Digit1') this.setTimeMode('dawn');
      else if (e.code === 'Digit2') this.setTimeMode('dusk');
      else if (e.code === 'Digit3') this.setTimeMode('night');
      else if (e.code === 'KeyL') document.getElementById('btnMoon')?.click();
      else if (e.code === 'KeyM') this.toggleAudio();
      else if (e.code === 'KeyR') this.toggleRoam();
      else if (e.code === 'KeyH') this.setUiHidden(!this.uiHidden);
      else if (e.code === 'KeyV') {
        const next = WEATHERS[(WEATHERS.indexOf(this.env.weather) + 1) % WEATHERS.length];
        this.setWeather(next);
      } else if (e.code.startsWith('F') && e.code.length === 2) {
        const idx = Number(e.code[1]) - 1;
        if (idx >= 0 && idx < WEATHERS.length) {
          e.preventDefault();
          this.setWeather(WEATHERS[idx]);
        }
      }
    });
    window.addEventListener('keyup', (e) => this.xiaoxi.keys.delete(e.code));
  }

  _hideHoverReticle() {
    const ret = document.getElementById('hoverReticle');
    ret?.classList.add('hidden');
    if (this.constellation) this.constellation.hoveredStar = null;
    this.canvas.style.cursor = 'grab';
  }

  _showHoverReticle(x, y, icon, label, badge) {
    const ret = document.getElementById('hoverReticle');
    if (!ret) return;
    document.getElementById('hoverIcon').textContent = icon || '✦';
    document.getElementById('hoverLabel').textContent = label || '';
    document.getElementById('hoverBadge').textContent = badge || '左键';
    ret.style.left = `${Math.min(window.innerWidth - 280, Math.max(12, x + 16))}px`;
    ret.style.top = `${Math.min(window.innerHeight - 48, Math.max(12, y - 16))}px`;
    ret.classList.remove('hidden');
    this.canvas.style.cursor = 'pointer';
  }

  _update3DHover(clientX, clientY) {
    const rect = this.canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1,
    );
    this.raycaster.setFromCamera(ndc, this.camera);

    if (this.activeInterior === 'clocktower' && this.constellation?.active) {
      const star = this.constellation.raycast(this.raycaster);
      this.constellation.hoveredStar = star;
      if (star) {
        const mn = star.userData.memoryNode;
        this._showHoverReticle(clientX, clientY, '🌌', `${mn.tier} 记忆：${(mn.claim || '').slice(0, 26)}`, '查看');
        return;
      }
    }

    if (this.xiaoxi.spriteMesh) {
      const xh = this.raycaster.intersectObject(this.xiaoxi.spriteMesh, false);
      if (xh.length > 0) {
        this._showHoverReticle(clientX, clientY, '🐟', '大肥鱼（小汐） · 摸摸头互动', '摸头');
        return;
      }
    }

    const interactables = this.town.getActiveInteractables(this.activeInterior);
    if (interactables.length > 0) {
      const ih = this.raycaster.intersectObjects(interactables, false);
      if (ih.length > 0) {
        let bestMeta = ih[0].object.userData?.interactable;
        for (const h of ih.slice(0, 4)) {
          const m = h.object.userData?.interactable;
          if (m && bestMeta && (m.priority || 0) > (bestMeta.priority || 0)) bestMeta = m;
        }
        if (bestMeta) {
          this._showHoverReticle(clientX, clientY, bestMeta.icon, bestMeta.label, bestMeta.badge);
          return;
        }
      }
    }
    this._hideHoverReticle();
  }

  async _executeSceneAction(meta) {
    const act = meta.action || '';
    this._hideHoverReticle();
    if (act === 'enter_atelier') {
      this.toggleInterior('atelier');
    } else if (act === 'enter_cottage') {
      this.toggleInterior('cottage');
    } else if (act === 'enter_clocktower') {
      this.toggleInterior('clocktower');
    } else if (act === 'open_vn_chat') {
      this.openGalgameChat();
    } else if (act === 'feed_rice') {
      this.feedXiaoXiRice();
    } else if (act === 'open_constellation') {
      this.enter3DMemoryConstellation();
    } else if (act === 'toggle_gpu') {
      this.audio.playChime('warp');
      const turnOff = this.liveFlags.gpuOnline;
      showToast(turnOff ? '⚙️ 正在给水车磨坊云端算力发送休眠指令...' : '⚡ 正在点亮水车磨坊以太晶石，唤醒云端 GPU...');
      const r = await apiPost(turnOff ? '/api/studio/stop' : '/api/studio/start', {}, 25000);
      showToast(r.ok ? (turnOff ? '💤 云端算力已下达休眠' : '✨ 云端算力正在点亮！可在算力面板查看就绪状态') : (r.error || '请打开算力面板查看详情'));
      void this._pollLiveObservatory();
    } else if (act.startsWith('inspect_easel:')) {
      this.openNativeTab('gallery');
    } else if (act.startsWith('tab:')) {
      this.openNativeTab(act.slice(4));
    }
  }

  showTransientBubble(text, durationMs = 5500) {
    this.transientBubbleText = String(text || '');
    this.transientBubbleUntil = performance.now() + durationMs;
    const el = document.getElementById('xiaoxiBubbleText');
    if (el) el.textContent = this.transientBubbleText.slice(0, 42);
    document.getElementById('xiaoxiBubble')?.classList.remove('hidden');
  }

  petXiaoXi() {
    this.audio.playChime('warp');
    this.xiaoxi.triggerJump();
    const line = PET_LINES[this.petCount++ % PET_LINES.length];
    this.showTransientBubble(line, 5200);
    showToast(`💗 摸了摸大肥鱼的头：${line}`);
  }

  feedXiaoXiRice() {
    this.audio.playChime('door');
    this.xiaoxi.triggerJump();
    const line = RICE_LINES[this.riceCount++ % RICE_LINES.length];
    this.showTransientBubble(line, 6000);
    showToast(line);
  }

  openGalgameChat() {
    this.closeDrawer();
    this.audio.playChime('warp');
    this.vnChat.open();
  }

  enter3DMemoryConstellation() {
    this.closeDrawer();
    const bloomNow = () => {
      document.getElementById('constellationHud')?.classList.remove('hidden');
      if (this.constellation) {
        void this.constellation.loadAndShow('');
      }
      showToast('🌌 3D 记忆星海已展开！点击任意星辰阅读或管理小汐的长期记忆');
    };
    if (this.activeInterior !== 'clocktower') {
      this.toggleInterior('clocktower', bloomNow);
    } else {
      bloomNow();
    }
  }

  exit3DMemoryConstellation() {
    document.getElementById('constellationHud')?.classList.add('hidden');
    if (this.constellation) this.constellation.hide();
  }

  _renderConstellationDetail(node) {
    const el = document.getElementById('constNodeDetail');
    if (!el || !node) return;
    el.innerHTML = `
      <div style="margin-bottom:6px">
        <span class="np-badge ${node.tier === 'L0' ? 'gold' : 'cyan'}">${esc(node.tier)} · ${esc(node.kind || 'memory')}</span>
        ${node.salience ? `<span class="np-badge" style="margin-left:4px">显著度 ${Number(node.salience).toFixed(2)}</span>` : ''}
      </div>
      <div style="font-size:13px;color:#edf5ff;line-height:1.55;margin-bottom:8px">${esc(node.claim || '')}</div>
      <div class="np-row">
        ${node.tier !== 'L0' ? `<button id="btnConstPromote" class="np-btn gold sm">⭐ 升格 L0 核心</button>` : ''}
        <button id="btnConstOpenFull" class="np-btn sm">📋 打开完整记忆管理</button>
      </div>
    `;
    el.querySelector('#btnConstPromote')?.addEventListener('click', async () => {
      const r = await apiPost('/api/memory_v2/node/promote_l0', { id: node.id, text: node.claim, category: 'master_profile' });
      showToast(r.ok ? '⭐ 已升格为 L0 永久核心记忆！' : (r.error || '升格失败'));
      if (r.ok && this.constellation) void this.constellation.loadAndShow('');
    });
    el.querySelector('#btnConstOpenFull')?.addEventListener('click', () => {
      this.exit3DMemoryConstellation();
      this.openNativeTab('memory');
    });
  }

  setTimeMode(mode) {
    const period = this.env.setTimeMode(mode, false);
    this.audio.setPeriod(period);
    document.querySelectorAll('#timeGroup .ctrl-btn').forEach((b) => b.classList.toggle('active', b.dataset.time === mode));
  }

  setWeather(weather) {
    this.env.setWeather(weather);
    this.audio.setWeather(weather);
    document.querySelectorAll('#weatherGroup .ctrl-btn').forEach((b) => b.classList.toggle('active', b.dataset.weather === weather));
  }

  toggleRoam() {
    this.ecoMode = !this.ecoMode;
    this.xiaoxi.autoRoam = false;
    const b = document.getElementById('btnRoam');
    if (b) {
      b.textContent = `活体生态: ${this.ecoMode ? '开' : '关'}`;
      b.classList.toggle('active', this.ecoMode);
    }
    showToast(this.ecoMode ? '🐟 活体数字生命生态已开启：小汐会按真实状态在小镇自主漫游' : '🎮 已切换为纯手动漫游模式');
  }

  async toggleAudio() {
    const on = await this.audio.enable(!this.audio.enabled);
    const b = document.getElementById('btnAudio');
    if (b) {
      b.textContent = `音乐: ${on ? '开' : '关'}`;
      b.classList.toggle('active', on);
    }
  }

  setUiHidden(hide) {
    this.uiHidden = !!hide;
    document.getElementById('hudRoot')?.classList.toggle('ui-hidden', this.uiHidden);
    document.getElementById('worldOverlay')?.classList.toggle('hidden', this.uiHidden);
    document.getElementById('btnRestoreUi')?.classList.toggle('hidden', !this.uiHidden);
    if (hide) this._hideHoverReticle();
  }

  cycleQuality() {
    this.qualityIdx = (this.qualityIdx + 1) % QUALITIES.length;
    const q = QUALITIES[this.qualityIdx];
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, q.dpr));
    const b = document.getElementById('btnQuality');
    if (b) b.textContent = q.label;
  }

  teleportToLandmark(locId, alsoOpenDrawer = false) {
    const lm = LANDMARKS.find((l) => l.id === locId);
    if (!lm) return;
    if (this.activeInterior) {
      this._exitInteriorImmediate();
    }
    this.audio.playChime('warp');
    this.camDragOffset = { x: 0, y: 0 };
    this.camZoom = 1.0;
    this.xiaoxi.teleportTo(lm.x, lm.z, false);
    const destY = samplePromenadeHeight(lm.x, lm.z);
    if (Math.abs(this.camPos.x - lm.x) > 22) {
      this.camPos.set(lm.x + (this.camPos.x > lm.x ? 8 : -8), destY + lm.camY, lm.camZ);
      this.camLook.set(lm.x, destY + lm.lookY, -2.5);
    }
    document.querySelectorAll('#landmarkDock .dock-btn').forEach((b) => b.classList.toggle('active', b.dataset.loc === locId));
    if (alsoOpenDrawer) {
      this.openDrawerForLandmark(lm);
    }
  }

  _triggerPrimaryInteract() {
    if (this.activeInterior) {
      const lm = LANDMARKS.find((l) => l.interior === this.activeInterior);
      if (lm) this.openDrawerForLandmark(lm);
      return;
    }
    if (this.nearLandmark) {
      this.openDrawerForLandmark(this.nearLandmark);
    }
  }

  _triggerInteriorToggle() {
    if (this.activeInterior) {
      this.toggleInterior(null);
    } else if (this.nearLandmark && this.nearLandmark.interior) {
      this.toggleInterior(this.nearLandmark.interior);
    }
  }

  toggleInterior(key, onAfterEnter = null) {
    const curtain = document.getElementById('fadeCurtain');
    this.audio.playChime('door');
    this.exit3DMemoryConstellation();
    this._hideHoverReticle();
    curtain?.classList.add('active');
    setTimeout(() => {
      if (!key || this.activeInterior === key) {
        this._exitInteriorImmediate();
      } else {
        const info = this.town.interiorGroups[key];
        if (info) {
          this.activeInterior = key;
          this.town.exteriorGroup.visible = false;
          this.env.setExteriorAtmosphereVisible(false);
          for (const [k, v] of Object.entries(this.town.interiorGroups)) v.group.visible = (k === key);
          this.camDragOffset = { x: 0, y: 0 };
          this.camZoom = 1.0;
          this.xiaoxi.teleportTo(info.spawn.x, info.spawn.z, true, {
            minX: info.xBounds[0], maxX: info.xBounds[1],
            minZ: info.zBounds[0], maxZ: info.zBounds[1],
          });
          this.camPos.set(0, info.camY, info.camZ);
          this.camLook.set(0, info.lookY, -3.5);
          if (typeof onAfterEnter === 'function') onAfterEnter();
        }
      }
      setTimeout(() => curtain?.classList.remove('active'), 110);
    }, 300);
  }

  _exitInteriorImmediate() {
    this.exit3DMemoryConstellation();
    const prevKey = this.activeInterior;
    this.activeInterior = null;
    for (const v of Object.values(this.town.interiorGroups)) v.group.visible = false;
    this.town.exteriorGroup.visible = true;
    this.env.setExteriorAtmosphereVisible(true);
    const lm = LANDMARKS.find((l) => l.interior === prevKey) || LANDMARKS.find((l) => l.id === 'bridge');
    this.camDragOffset = { x: 0, y: 0 };
    this.xiaoxi.teleportTo(lm.x, lm.z, false);
    const destY = samplePromenadeHeight(lm.x, lm.z);
    this.camPos.set(lm.x, destY + lm.camY, lm.camZ);
    this.camLook.set(lm.x, destY + lm.lookY, -2.5);
  }

  openNativeTab(tabId) {
    const lm = LANDMARKS.find((l) => l.tabs.some((t) => t.id === tabId)) || LANDMARKS.find((l) => l.id === 'bridge');
    this.openDrawerForLandmark(lm, tabId);
  }

  openDrawerForLandmark(lm, initialTabId = null) {
    this.drawerOpen = true;
    this._hideHoverReticle();
    this.vnChat.close();
    const drawer = document.getElementById('moduleDrawer');
    const frame = document.getElementById('drawerFrame');
    const popout = document.getElementById('btnDrawerPopout');
    document.getElementById('drawerIcon').textContent = lm.icon;
    document.getElementById('drawerDesc').textContent = lm.shortDesc;

    const btnInt = document.getElementById('btnDrawerInterior');
    if (lm.interior) {
      btnInt.classList.remove('hidden');
      btnInt.dataset.interior = lm.interior;
      btnInt.textContent = this.activeInterior === lm.interior ? '返回汐光长街' : `进入 ${lm.name} 室内 ★`;
    } else {
      btnInt.classList.add('hidden');
    }

    const subBar = document.getElementById('drawerSubTabs');
    subBar.innerHTML = '';

    const loadTab = (tabObj) => {
      this.currentDrawerTabId = tabObj.id;
      subBar.querySelectorAll('.subtab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tabObj.id));
      document.getElementById('drawerTitle').textContent = `${lm.name} · ${tabObj.label}`;
      if (popout) {
        popout.href = `/?tab=${encodeURIComponent(tabObj.id)}`;
        popout.textContent = this.inShell ? '↗ 切到该板块' : '↗ 完整原页';
      }

      if (frame) {
        // Fast zero-reload tab switching once classic embed frame is already loaded!
        let switchedInPlace = false;
        try {
          const cw = frame.contentWindow;
          if (frame.dataset.loaded === '1' && cw && typeof cw._xx2goto === 'function') {
            cw._xx2goto(tabObj.id);
            switchedInPlace = true;
          }
        } catch {
          switchedInPlace = false;
        }
        if (!switchedInPlace) {
          const targetUrl = `/?embed=${encodeURIComponent(tabObj.id)}`;
          frame.onload = () => {
            frame.dataset.loaded = '1';
          };
          if (frame.getAttribute('src') !== targetUrl) {
            frame.src = targetUrl;
          }
        }
      }
    };

    const tabs = lm.tabs.length ? lm.tabs : [{ id: initialTabId || 'home', label: TAB_LABELS[initialTabId || 'home'] || '观测面板' }];
    if (tabs.length > 1) {
      tabs.forEach((t) => {
        const b = document.createElement('button');
        b.className = 'subtab-btn';
        b.dataset.tab = t.id;
        b.textContent = t.label;
        b.addEventListener('click', () => loadTab(t));
        subBar.appendChild(b);
      });
    }

    const activeTab = tabs.find((t) => t.id === initialTabId) || tabs[0];
    loadTab(activeTab);
    drawer.classList.remove('hidden');
    drawer.setAttribute('aria-hidden', 'false');
  }

  closeDrawer() {
    this.drawerOpen = false;
    const drawer = document.getElementById('moduleDrawer');
    drawer?.classList.add('hidden');
    drawer?.setAttribute('aria-hidden', 'true');
    const frame = document.getElementById('drawerFrame');
    if (frame) {
      frame.dataset.loaded = '0';
      frame.src = 'about:blank';
    }
  }

  async _pollLiveObservatory() {
    if (!this.renderActive) return;
    const fetchJson = (url, timeoutMs = 4500) => {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), timeoutMs);
      return fetch(url, { signal: ctrl.signal })
        .then((r) => (r.ok ? r.json() : null))
        .catch(() => null)
        .finally(() => clearTimeout(t));
    };

    const [ov, st, gal, bili, ph] = await Promise.all([
      fetchJson('/api/overview', 6000),
      fetchJson('/api/studio/status', 12000),
      fetchJson('/api/paintings', 6000),
      fetchJson('/api/bili_history', 6000),
      fetchJson('/api/phone/status', 15000),
    ]);

    try {
      if (ov) {
        const life = ov.lifeState || ov.life || ov.life_state || {};
        const qq = ov.qqStatus || ov.qq_status || {};
        const phaseRaw = String(qq.phase || life.phase || 'idle');
        const phaseZh = ({ idle: '悠闲待机', thinking: '星环思考中', sending: '正在回复', game: '游戏实况中' })[phaseRaw] || phaseRaw;
        const val = typeof life.valence === 'number' ? life.valence : 0.65;
        const mood = String(life.moodLabel || life.mood || life.mood_label || (val >= 0.8 ? '超开心' : val >= 0.55 ? '舒心' : val >= 0.35 ? '平静' : '有点闷'));
        const affRaw = life.affectionToMaster ?? life.affection_to_master ?? life.affection ?? life.closeness;
        const aff = typeof affRaw === 'number' ? Math.round(affRaw) : (affRaw ?? '--');
        const asleep = Boolean(life.isAsleep || life.sleepState === 'sleeping' || life.sleep_state === 'sleeping');
        const mindNotes = Array.isArray(life.mind_notes) ? life.mind_notes : (Array.isArray(ov.mind_notes) ? ov.mind_notes : []);
        const latestMindNote = mindNotes.length ? (mindNotes[mindNotes.length - 1]?.inner_note || mindNotes[0]?.inner_note || '') : '';
        const thoughtsList = Array.isArray(life.thoughts) ? life.thoughts : (Array.isArray(ov.thoughts) ? ov.thoughts : []);
        const latestThought = thoughtsList.length ? (thoughtsList[thoughtsList.length - 1]?.text || thoughtsList[0]?.text || '') : '';
        const rawThought = String(
          latestMindNote || latestThought || life.inner_monologue || life.last_thought || qq.preview || qq.reply_text || '在汐光长街吹着深海星风...',
        ).replace(/\s+/g, ' ').replace(/`+/g, '').trim();
        const isTechSnippet = /(PID|exe|进程|脚本|报错|traceback|http|localhost)/i.test(rawThought);
        const townWhispers = [
          '今晚的月亮好大，沿着汐光长街走走吧 ✦',
          '去玻璃画室看丁达尔光束和我新画的画吧 ✨',
          '鱼鱼小屋圆桌上留着一大盆白饭喔～',
          '走到最右边的悬崖灯塔就能跟大肥鱼海边试聊啦 🌊',
        ];
        const bubbleLine = ((latestMindNote || latestThought || life.inner_monologue) || (!isTechSnippet && rawThought))
          ? rawThought
          : townWhispers[Math.floor(Date.now() / 30000) % townWhispers.length];

        document.getElementById('livePhaseChip').textContent = asleep ? '💤 熟睡中' : `${mood} · ${phaseZh}`;
        document.getElementById('liveAffChip').textContent = `💗 ${aff}`;
        document.getElementById('liveTickerText').textContent = rawThought.slice(0, 62);

        if (performance.now() > this.transientBubbleUntil) {
          const bubble = document.getElementById('xiaoxiBubble');
          document.getElementById('xiaoxiBubbleText').textContent = bubbleLine.slice(0, 38) + (bubbleLine.length > 38 ? '…' : '');
          bubble?.classList.remove('hidden');
        }

        this.liveFlags.thinking = (phaseRaw === 'thinking');
        this.liveFlags.asleep = asleep;
        document.getElementById('dotClock')?.classList.toggle('on', this.liveFlags.thinking);
        this.xiaoxi.setLiveMoodAnim(phaseRaw, asleep);
      }

      if (st) {
        const vmRunning = Boolean(st.vm && String(st.vm.status || '').toUpperCase() === 'RUNNING');
        const gpuOn = Boolean(st.image_ready || st.video_ready || st.tunnel_ok || vmRunning || st.running || st.online);
        this.liveFlags.gpuOnline = gpuOn;
        document.getElementById('dotMill')?.classList.toggle('on', gpuOn);
      }

      const items = (gal && (gal.paintings || gal.items)) || [];
      this.lastPaintings = items;
      const sig = items.slice(0, 3).map((x) => x.url || x.filename).join('|');
      if (items.length && sig !== this.lastLiveUrls.paintings) {
        this.lastLiveUrls.paintings = sig;
        items.slice(0, 3).forEach((it, idx) => {
          const u = it.url || (it.filename ? `/api/painting/${encodeURIComponent(it.filename)}` : '');
          if (u) this.town.updateLiveTexture(`mat_easel_${idx + 1}`, u);
        });
      }

      const bItems = (bili && (bili.items || bili.history || bili.videos)) || [];
      if (bItems.length) {
        const cov = bItems[0].pic || bItems[0].cover || '';
        if (cov && cov !== this.lastLiveUrls.bili) {
          this.lastLiveUrls.bili = cov;
          this.town.updateLiveTexture('cinema', `/api/bili_cover?url=${encodeURIComponent(cov)}`);
        }
      }

      if (ph && ph.ok) {
        const rt = ph.runtime || {};
        const live = ph.live || {};
        const playing = Boolean(rt.running || live.running);
        this.liveFlags.playingGame = playing;
        document.getElementById('dotArcade')?.classList.toggle('hot', playing);
        const snapUrl = rt.last_screenshot_url || '';
        if (snapUrl && snapUrl !== this.lastLiveUrls.phone) {
          this.lastLiveUrls.phone = snapUrl;
          this.town.updateLiveTexture('arcade', `${snapUrl}?t=${Date.now()}`);
        }
        if (playing && live.last_action) {
          document.getElementById('liveTickerText').textContent = `🎮 ${live.app_name || '游戏中'} · ${String(live.last_action).slice(0, 48)}`;
        }
      }
    } catch {
      /* graceful offline fallback */
    }
  }

  _updateLivingEcosystem() {
    if (!this.ecoMode || this.activeInterior || this.drawerOpen || this.vnChat.isOpen()) return;
    const now = performance.now();
    // Yield immediately whenever user drove XiaoXi within the last 14 seconds!
    if (now - this.lastUserInputAt < 14000) return;
    if (this.xiaoxi.walkTarget || now < this.ecoNextDecisionAt) return;

    let targetX = null;
    if (this.liveFlags.asleep) targetX = -76.0;
    else if (this.liveFlags.playingGame) targetX = -56.0;
    else if (this.liveFlags.thinking) targetX = 60.0;
    else if (this.liveFlags.gpuOnline) targetX = -16.0;

    if (targetX !== null) {
      if (Math.abs(this.xiaoxi.pos.x - targetX) > 2.2) {
        this.xiaoxi.setWalkTarget(new THREE.Vector3(targetX, 0.08, 0.5));
      }
      this.ecoNextDecisionAt = now + 8000;
    } else {
      // Gentle scenic living stroll between nearby landmarks
      this.ecoStrollIdx = (this.ecoStrollIdx + 1) % ECO_STROLL_XS.length;
      const sx = ECO_STROLL_XS[this.ecoStrollIdx];
      this.xiaoxi.setWalkTarget(new THREE.Vector3(sx, 0.08, 0.4 + (Math.random() - 0.5) * 1.2));
      this.ecoNextDecisionAt = now + 9500;
    }
  }

  _updateCinemaCamera(dt) {
    const smooth = Math.min(1.0, dt * 4.2);
    if (this.xiaoxi.isMovingNow && !this.isDragging) {
      this.camDragOffset.x *= (1 - Math.min(1, dt * 2.5));
      this.camDragOffset.y *= (1 - Math.min(1, dt * 2.5));
    }

    const parX = this.mouseNdc.x * 0.65;
    const parY = this.mouseNdc.y * 0.28;

    if (this.activeInterior) {
      const info = this.town.interiorGroups[this.activeInterior];
      // Frame the Memory Constellation majestically when active inside ★ 观星钟楼!
      if (this.activeInterior === 'clocktower' && this.constellation?.active) {
        const desiredPos = new THREE.Vector3(parX * 1.1 + this.camDragOffset.x, 4.6 + parY * 0.6, 13.8 * this.camZoom);
        const desiredLook = new THREE.Vector3(0, 4.1, -2.0);
        this.camPos.lerp(desiredPos, smooth);
        this.camLook.lerp(desiredLook, smooth);
      } else {
        const maxPan = Math.max(0, info.xBounds[1] - 7.5);
        const targetX = THREE.MathUtils.clamp(this.xiaoxi.pos.x * 0.65, -maxPan, maxPan) + this.camDragOffset.x;
        const desiredPos = new THREE.Vector3(targetX + parX, info.camY + this.camDragOffset.y + parY, info.camZ * this.camZoom);
        const desiredLook = new THREE.Vector3(targetX * 0.92, info.lookY + this.camDragOffset.y * 0.35, -3.8);
        this.camPos.lerp(desiredPos, smooth);
        this.camLook.lerp(desiredLook, smooth);
      }
    } else {
      let wSum = 0, blendZ = 0, blendY = 0, blendLookY = 0;
      for (const lm of LANDMARKS) {
        const d = Math.abs(this.xiaoxi.pos.x - lm.x);
        const w = 1.0 / (1.0 + Math.pow(d / 9.5, 2.2));
        wSum += w;
        blendZ += lm.camZ * w;
        blendY += lm.camY * w;
        blendLookY += lm.lookY * w;
      }
      const cZ = (blendZ / wSum) * this.camZoom;
      const cY = (blendY / wSum);
      const lY = (blendLookY / wSum);

      const lookAhead = this.xiaoxi.isMovingNow ? (this.xiaoxi.facingLeft ? -1.4 : 1.4) : 0.0;
      const baseElev = this.xiaoxi.pos.y * 0.55;
      const targetX = this.xiaoxi.pos.x + lookAhead + this.camDragOffset.x;
      const desiredPos = new THREE.Vector3(targetX + parX, baseElev + cY + this.camDragOffset.y + parY, cZ);
      const desiredLook = new THREE.Vector3(targetX * 0.995, baseElev + lY + this.camDragOffset.y * 0.35, -3.2);
      this.camPos.lerp(desiredPos, smooth);
      this.camLook.lerp(desiredLook, smooth);
    }

    this.camera.position.copy(this.camPos);
    this.camera.lookAt(this.camLook);
  }

  _updateProjectedOverlay() {
    if (this.uiHidden) return;
    const w = window.innerWidth, h = window.innerHeight;

    const bubble = document.getElementById('xiaoxiBubble');
    if (bubble) {
      const headPos = this.xiaoxi.pos.clone().add(new THREE.Vector3(0, 2.75 + this.xiaoxi.jumpY, 0));
      headPos.project(this.camera);
      if (headPos.z < 1.0 && Math.abs(headPos.x) < 1.04 && Math.abs(headPos.y) < 1.04) {
        bubble.style.left = `${(headPos.x * 0.5 + 0.5) * w}px`;
        bubble.style.top = `${(-headPos.y * 0.5 + 0.5) * h}px`;
        bubble.style.display = 'flex';
      } else {
        bubble.style.display = 'none';
      }
    }

    for (const lm of LANDMARKS) {
      const el = this.signpostEls.get(lm.id);
      if (!el) continue;
      if (this.activeInterior || (this.nearLandmark && this.nearLandmark.id === lm.id)) {
        el.style.display = 'none';
        continue;
      }
      const dx = Math.abs(lm.x - this.xiaoxi.pos.x);
      if (dx > 34) {
        el.style.display = 'none';
        continue;
      }
      const pY = samplePromenadeHeight(lm.x, 0) + (lm.id === 'clocktower' ? 11.5 : (lm.id === 'atelier' ? 10.5 : (lm.id === 'lighthouse' ? 11.0 : 5.4)));
      const p = new THREE.Vector3(lm.x, pY, -6.5);
      p.project(this.camera);
      if (p.z < 1.0 && Math.abs(p.x) < 0.94 && Math.abs(p.y) < 0.88) {
        el.style.display = 'block';
        el.style.left = `${(p.x * 0.5 + 0.5) * w}px`;
        el.style.top = `${(-p.y * 0.5 + 0.5) * h}px`;
        el.style.opacity = String(THREE.MathUtils.clamp(1.15 - dx / 36, 0.35, 0.92));
      } else {
        el.style.display = 'none';
      }
    }
  }

  _updateProximityPrompt() {
    const prompt = document.getElementById('interactPrompt');
    const lblPrim = document.getElementById('interactLabel');
    const btnInt = document.getElementById('btnInteractInterior');
    const lblInt = document.getElementById('interactInteriorLabel');
    if (!prompt || this.drawerOpen || this.vnChat.isOpen() || this.constellation?.active) {
      prompt?.classList.add('hidden');
      return;
    }

    if (this.activeInterior) {
      const lm = LANDMARKS.find((l) => l.interior === this.activeInterior);
      lblPrim.textContent = lm ? `打开 ${lm.tabs[0].label}` : '打开面板';
      btnInt.classList.remove('hidden');
      lblInt.textContent = '返回汐光长街';
      prompt.classList.remove('hidden');
      return;
    }

    let best = null, bestD = 8.5;
    for (const lm of LANDMARKS) {
      const d = Math.abs(this.xiaoxi.pos.x - lm.x);
      if (d < bestD) { bestD = d; best = lm; }
    }
    this.nearLandmark = best;
    if (best) {
      lblPrim.textContent = `${best.name} · 打开${best.tabs[0].label.replace(/^[^\s]+\s/, '')}`;
      if (best.interior) {
        btnInt.classList.remove('hidden');
        lblInt.textContent = `进入 ${best.name} 室内 ★`;
      } else {
        btnInt.classList.add('hidden');
      }
      prompt.classList.remove('hidden');
      document.querySelectorAll('#landmarkDock .dock-btn').forEach((b) => b.classList.toggle('active', b.dataset.loc === best.id));
    } else {
      prompt.classList.add('hidden');
    }
  }

  _scheduleFrame() {
    if (!this.renderActive) {
      this.rafId = null;
      return;
    }
    this.rafId = requestAnimationFrame((now) => this._animate(now));
  }

  _animate(now = performance.now()) {
    this.rafId = null;
    if (!this.renderActive) return;
    this._scheduleFrame();

    // Cap active FPS to 60fps (prevents 144Hz/165Hz GPU burn) and drop to 15fps when floating window covers screen!
    const minInterval = this.drawerOpen ? 66 : 16.5;
    if (now - this.lastRenderAt < minInterval) return;
    this.lastRenderAt = now;

    const dt = Math.min(this.clock.getDelta(), 0.06);
    const elapsed = this.clock.elapsedTime;

    this._updateLivingEcosystem();
    const tint = this.env.resolvedPeriod === 'dawn' ? '#fff4ea' : (this.env.resolvedPeriod === 'dusk' ? '#ffe2d6' : '#dcecff');
    this.xiaoxi.update(dt, elapsed, tint);
    this._updateCinemaCamera(dt);
    this.env.update(dt, elapsed, this.xiaoxi.pos);
    this.town.update(dt, elapsed, this.liveFlags);
    if (this.constellation) this.constellation.update(dt, elapsed);
    this.audio.setOceanProximity(THREE.MathUtils.clamp((this.xiaoxi.pos.x - 42) / 48, 0.08, 1.0));

    this.bloomPass.strength += (this.env.currentBloomTarget - this.bloomPass.strength) * Math.min(1, dt * 2);

    this._updateProjectedOverlay();
    this._updateProximityPrompt();

    if (QUALITIES[this.qualityIdx].bloom) {
      this.composer.render();
    } else {
      this.renderer.render(this.scene, this.camera);
    }
  }
}

window.__TIDELIGHT_WORLD__ = new TidelightWorldApp();
