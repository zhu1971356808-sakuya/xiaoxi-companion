import * as THREE from 'three';
import { samplePromenadeHeight } from './town_builder.js';

/**
 * 2.5D Side-Scrolling HD-2D Protagonist: 大肥鱼（小汐）
 * - Crisp 16-frame animated transparent WebP sprite sheets from XiaoXi's own shenshen-actions library
 * - Side-scrolling controls: A/D (or Left/Right) run along the Gothic promenade, W/S slight depth lane,
 *   Space bouncy jump with squash-and-stretch, Shift sprint, Click-to-Walk, and Auto-Roam scenic tour!
 */
const ROAM_STOPS_X = [-76, -56, -36, -16, 0, 20, 40, 60, 84, 60, 20, 0, -16, -56];

export class XiaoXiCharacter {
  constructor(scene) {
    this.scene = scene;
    this.group = new THREE.Group();
    this.scene.add(this.group);

    this.pos = new THREE.Vector3(-2.6, samplePromenadeHeight(-2.6, 0.3), 0.3);
    this.group.position.copy(this.pos);
    this.facingLeft = false;
    this.inInterior = false;
    this.bounds = { minX: -88, maxX: 89, minZ: -2.3, maxZ: 2.3 };

    // Jump physics for bouncy 2.5D side-scrolling feel!
    this.jumpY = 0;
    this.jumpVel = 0;

    this.anims = {};
    this.activeAnim = 'idle';
    this.frameAcc = 0;
    this.frameIdx = 0;

    this.keys = new Set();
    this.walkTarget = null;
    this.autoRoam = false;
    this.roamIdx = 4;
    this.roamWait = 0;
    this.liveOverrideAnim = null;
    this.isMovingNow = false;

    this._buildVisuals();
  }

  _buildVisuals() {
    const geo = new THREE.PlaneGeometry(2.45, 2.45);
    geo.translate(0, 1.18, 0);
    this.spriteMat = new THREE.MeshBasicMaterial({
      color: '#ffffff',
      transparent: true,
      alphaTest: 0.08,
      side: THREE.DoubleSide,
      depthWrite: false,
    });
    this.spriteMesh = new THREE.Mesh(geo, this.spriteMat);
    this.spriteMesh.renderOrder = 5;
    this.group.add(this.spriteMesh);

    // Soft ground contact shadow (shrinks subtly during Space jump!)
    const shC = document.createElement('canvas');
    shC.width = shC.height = 64;
    const sctx = shC.getContext('2d');
    const sg = sctx.createRadialGradient(32, 32, 2, 32, 32, 30);
    sg.addColorStop(0, 'rgba(6, 10, 26, 0.65)');
    sg.addColorStop(1, 'rgba(6, 10, 26, 0.0)');
    sctx.fillStyle = sg;
    sctx.fillRect(0, 0, 64, 64);
    const shGeo = new THREE.PlaneGeometry(1.75, 1.75);
    shGeo.rotateX(-Math.PI / 2);
    this.shadowMesh = new THREE.Mesh(shGeo, new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(shC), transparent: true, depthWrite: false }));
    this.shadowMesh.position.y = 0.04;
    this.group.add(this.shadowMesh);

    // Subtle luminous cyan tidelight ring under feet
    const ringGeo = new THREE.RingGeometry(0.60, 0.70, 28);
    ringGeo.rotateX(-Math.PI / 2);
    this.haloRing = new THREE.Mesh(
      ringGeo,
      new THREE.MeshBasicMaterial({
        color: '#62e4ff',
        transparent: true,
        opacity: 0.38,
        side: THREE.DoubleSide,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      }),
    );
    this.haloRing.position.y = 0.06;
    this.group.add(this.haloRing);

    // Click-to-walk cyan ground ripple
    const tGeo = new THREE.RingGeometry(0.32, 0.46, 24);
    tGeo.rotateX(-Math.PI / 2);
    this.targetMarker = new THREE.Mesh(
      tGeo,
      new THREE.MeshBasicMaterial({
        color: '#5ce1ff',
        transparent: true,
        opacity: 0.0,
        side: THREE.DoubleSide,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      }),
    );
    this.scene.add(this.targetMarker);
  }

  async loadSprites() {
    const loader = new THREE.TextureLoader();
    try {
      const resp = await fetch('/world/assets/xiaoxi/manifest.json');
      const manifest = await resp.json();
      await Promise.all(
        Object.entries(manifest).map(([key, info]) => new Promise((resolve) => {
          loader.load(
            `/world/${info.url}`,
            (tex) => {
              tex.colorSpace = THREE.SRGBColorSpace;
              tex.wrapS = THREE.RepeatWrapping;
              tex.wrapT = THREE.ClampToEdgeWrapping;
              tex.repeat.set(1 / info.frames, 1);
              tex.minFilter = THREE.LinearFilter;
              tex.magFilter = THREE.LinearFilter;
              this.anims[key] = { tex, frames: info.frames, fps: info.fps || 8 };
              resolve();
            },
            undefined,
            () => resolve(),
          );
        })),
      );
      this.setAnimation('idle');
    } catch (e) {
      console.warn('XiaoXi sprite manifest load warning:', e);
    }
  }

  setAnimation(name) {
    const eff = this.anims[name] ? name : (this.anims.idle ? 'idle' : null);
    if (!eff) return;
    if (this.activeAnim === eff && this.spriteMat.map === this.anims[eff].tex) return;
    this.activeAnim = eff;
    this.frameIdx = 0;
    this.frameAcc = 0;
    this.spriteMat.map = this.anims[eff].tex;
    this.spriteMat.needsUpdate = true;
    this._applyFrameOffset();
  }

  _applyFrameOffset() {
    const a = this.anims[this.activeAnim];
    if (!a) return;
    const step = 1.0 / a.frames;
    if (this.facingLeft) {
      a.tex.repeat.set(-step, 1);
      a.tex.offset.set((this.frameIdx + 1) * step, 0);
    } else {
      a.tex.repeat.set(step, 1);
      a.tex.offset.set(this.frameIdx * step, 0);
    }
  }

  triggerJump() {
    if (this.jumpY <= 0.02) {
      this.jumpVel = 8.4;
      this.setAnimation('happy');
    }
  }

  teleportTo(x, z, inInterior = false, customBounds = null) {
    this.inInterior = inInterior;
    this.bounds = customBounds || { minX: -88, maxX: 89, minZ: -2.3, maxZ: 2.3 };
    this.walkTarget = null;
    this.jumpY = 0;
    this.jumpVel = 0;
    this.pos.set(
      THREE.MathUtils.clamp(x, this.bounds.minX, this.bounds.maxX),
      inInterior ? 0.08 : samplePromenadeHeight(x, z),
      THREE.MathUtils.clamp(z, this.bounds.minZ, this.bounds.maxZ),
    );
    this.group.position.copy(this.pos);
    this.setAnimation('happy');
    setTimeout(() => {
      if (!this.isMovingNow && this.jumpY <= 0.02) this.setAnimation(this.liveOverrideAnim || 'idle');
    }, 1200);
  }

  setWalkTarget(vec3) {
    const tx = THREE.MathUtils.clamp(vec3.x, this.bounds.minX, this.bounds.maxX);
    const tz = THREE.MathUtils.clamp(vec3.z, this.bounds.minZ, this.bounds.maxZ);
    const ty = this.inInterior ? 0.08 : samplePromenadeHeight(tx, tz);
    this.walkTarget = new THREE.Vector3(tx, ty, tz);
    this.targetMarker.position.set(tx, ty + 0.08, tz);
    this.targetMarker.material.opacity = 0.85;
  }

  setLiveMoodAnim(phase, asleep) {
    if (asleep) this.liveOverrideAnim = 'sleep';
    else if (phase === 'thinking' || phase === 'game') this.liveOverrideAnim = 'think';
    else if (phase === 'sending') this.liveOverrideAnim = 'happy';
    else this.liveOverrideAnim = null;
  }

  update(dt, elapsed, envTintHex = '#ffffff') {
    const step = Math.min(dt, 0.05);
    let dx = 0, dz = 0;

    // Pure 2.5D side-scrolling axes: A/D move Left/Right along X; W/S adjust shallow promenade depth along Z!
    if (this.keys.has('KeyA') || this.keys.has('ArrowLeft')) dx -= 1;
    if (this.keys.has('KeyD') || this.keys.has('ArrowRight')) dx += 1;
    if (this.keys.has('KeyW') || this.keys.has('ArrowUp')) dz -= 0.65;
    if (this.keys.has('KeyS') || this.keys.has('ArrowDown')) dz += 0.65;

    const running = this.keys.has('ShiftLeft') || this.keys.has('ShiftRight');
    const speed = running ? 11.2 : 6.4;
    let moved = false;

    if (Math.abs(dx) > 0.01 || Math.abs(dz) > 0.01) {
      const len = Math.hypot(dx, dz);
      this.walkTarget = null;
      this.pos.x += (dx / len) * speed * step;
      this.pos.z += (dz / len) * speed * step;
      if (Math.abs(dx) > 0.05) this.facingLeft = (dx < 0);
      moved = true;
    } else if (this.walkTarget) {
      const rx = this.walkTarget.x - this.pos.x;
      const rz = this.walkTarget.z - this.pos.z;
      const dist = Math.hypot(rx, rz);
      if (dist > 0.35) {
        const moveD = Math.min(dist, speed * step);
        this.pos.x += (rx / dist) * moveD;
        this.pos.z += (rz / dist) * moveD;
        if (Math.abs(rx) > 0.08) this.facingLeft = (rx < 0);
        moved = true;
      } else {
        this.walkTarget = null;
      }
    } else if (this.autoRoam && !this.inInterior) {
      if (this.roamWait > 0) {
        this.roamWait -= step;
      } else {
        const targetX = ROAM_STOPS_X[this.roamIdx % ROAM_STOPS_X.length];
        const rx = targetX - this.pos.x;
        if (Math.abs(rx) > 0.6) {
          const dir = Math.sign(rx);
          this.pos.x += dir * 5.2 * step;
          this.pos.z += (0.4 - this.pos.z) * Math.min(1, step * 2.5);
          this.facingLeft = (dir < 0);
          moved = true;
        } else {
          this.roamIdx = (this.roamIdx + 1) % ROAM_STOPS_X.length;
          this.roamWait = 2.4;
        }
      }
    }

    // Clamp cleanly within active exterior promenade or interior hall
    this.pos.x = THREE.MathUtils.clamp(this.pos.x, this.bounds.minX, this.bounds.maxX);
    this.pos.z = THREE.MathUtils.clamp(this.pos.z, this.bounds.minZ, this.bounds.maxZ);
    this.pos.y = this.inInterior ? 0.08 : samplePromenadeHeight(this.pos.x, this.pos.z);

    // Jump arc physics
    if (this.jumpY > 0 || this.jumpVel > 0) {
      this.jumpY += this.jumpVel * step;
      this.jumpVel -= 22.5 * step;
      if (this.jumpY <= 0) {
        this.jumpY = 0;
        this.jumpVel = 0;
      }
    }

    this.isMovingNow = moved;
    this.group.position.copy(this.pos);

    // Upright facing straight toward 2.5D side-scrolling camera (+Z) with joyful walk bounce & jump height!
    const bounce = moved && this.jumpY <= 0.01 ? Math.abs(Math.sin(elapsed * 11.2)) * 0.13 : 0.0;
    this.spriteMesh.position.y = this.jumpY + bounce;
    this.spriteMesh.rotation.y = 0;

    // Gentle squash-and-stretch on jump + shadow scale!
    const airScale = THREE.MathUtils.clamp(1.0 - this.jumpY * 0.25, 0.45, 1.0);
    this.shadowMesh.scale.set(airScale, 1, airScale);
    this.spriteMat.color.lerp(new THREE.Color(envTintHex), Math.min(1, step * 3));

    if (this.jumpY > 0.05) {
      this.setAnimation('happy');
    } else if (moved) {
      this.setAnimation('walk');
    } else if (this.activeAnim === 'walk') {
      this.setAnimation(this.liveOverrideAnim || 'idle');
    }

    const curA = this.anims[this.activeAnim];
    if (curA) {
      this.frameAcc += step * curA.fps * (moved && running ? 1.4 : 1.0);
      if (this.frameAcc >= 1.0) {
        this.frameIdx = (this.frameIdx + Math.floor(this.frameAcc)) % curA.frames;
        this.frameAcc %= 1.0;
      }
      this._applyFrameOffset();
    }

    const pulse = 0.94 + Math.sin(elapsed * 2.8) * 0.08;
    this.haloRing.scale.set(pulse * airScale, 1, pulse * airScale);
    if (this.targetMarker.material.opacity > 0.01) {
      this.targetMarker.material.opacity = Math.max(0, this.targetMarker.material.opacity - step * 1.1);
      const ts = 1.0 + (1.0 - this.targetMarker.material.opacity) * 0.8;
      this.targetMarker.scale.set(ts, 1, ts);
    }
  }
}
