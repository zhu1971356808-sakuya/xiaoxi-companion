import * as THREE from 'three';

/**
 * 3D Interactive Star-Constellation Memory Viewer (★ 观星钟楼专属 3D 记忆星图!)
 * Renders XiaoXi's real long-term memory graph (/api/soul/graph + L0 core identities)
 * as orbiting glowing color-coded stars connected by luminous constellation filaments
 * around the Clocktower Library's sapphire Memory Orb!
 */
const KIND_COLORS = {
  l0: '#ffd479',
  constraint: '#ff7ab6',
  preference: '#c09bff',
  fact: '#5ce1ff',
  episodic: '#7ae8c8',
  relation: '#ffae70',
};

export class MemoryConstellation3D {
  constructor(parentGroup, onSelectNode) {
    this.parentGroup = parentGroup;
    this.onSelectNode = onSelectNode || (() => {});
    this.group = new THREE.Group();
    this.group.position.set(0, 4.1, -2.0);
    this.group.visible = false;
    this.parentGroup.add(this.group);

    this.starMeshes = [];
    this.nodeMap = new Map();
    this.active = false;
    this.loaded = false;
    this.filterText = '';
    this.hoveredStar = null;

    this._starGeo = new THREE.SphereGeometry(0.14, 12, 10);
  }

  async loadAndShow(query = '') {
    this.active = true;
    this.group.visible = true;
    this.filterText = query.trim().toLowerCase();
    if (!this.loaded || query) {
      await this._fetchAndBuild(query);
    }
    this._applyFilter();
  }

  hide() {
    this.active = false;
    this.group.visible = false;
  }

  async _fetchAndBuild(query = '') {
    try {
      const qParam = query ? `?q=${encodeURIComponent(query)}` : '';
      const [graph, ov] = await Promise.all([
        fetch(`/api/soul/graph${qParam}`).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch('/api/memory_v2/overview').then((r) => (r.ok ? r.json() : null)).catch(() => null),
      ]);

      // Clear previous stars/edges
      while (this.group.children.length > 0) {
        const ch = this.group.children.pop();
        if (ch.geometry && ch.geometry !== this._starGeo) ch.geometry.dispose();
        if (ch.material) ch.material.dispose();
      }
      this.starMeshes = [];
      this.nodeMap.clear();

      const allNodes = [];
      const l0Items = (ov && ov.l0 && ov.l0.items) || [];
      l0Items.slice(0, 18).forEach((it, idx) => {
        allNodes.push({
          id: it.id || `l0_${idx}`,
          kind: 'l0',
          claim: it.text || it.content || String(it),
          category: it.category || 'L0 核心记忆',
          tier: 'L0',
          salience: 1.0,
        });
      });

      const gNodes = (graph && graph.nodes) || [];
      gNodes.slice(0, 68).forEach((n) => {
        allNodes.push({
          id: n.id,
          kind: n.kind || 'fact',
          claim: n.claim || n.text || '',
          category: n.kind || 'memory',
          tier: 'L1',
          salience: n.salience ?? 0.65,
          support: n.support ?? 1,
        });
      });

      // Arrange stars on two harmonious golden-spiral celestial shells around the Memory Orb!
      const N = Math.max(1, allNodes.length);
      const goldenAngle = Math.PI * (3 - Math.sqrt(5));
      const posById = new Map();

      allNodes.forEach((node, i) => {
        const isL0 = node.tier === 'L0';
        const rad = isL0 ? 2.45 : (3.3 + (i % 4) * 0.52);
        const yNorm = 1 - (i / Math.max(1, N - 1)) * 1.55;
        const clampedY = THREE.MathUtils.clamp(yNorm, -0.78, 0.85);
        const ringR = Math.sqrt(Math.max(0.05, 1 - clampedY * clampedY));
        const theta = goldenAngle * i;
        const px = Math.cos(theta) * ringR * rad * 1.45; // wider horizontally for 2.5D viewing!
        const py = clampedY * rad * 0.78;
        const pz = Math.sin(theta) * ringR * rad * 0.72;

        const colHex = KIND_COLORS[node.kind] || '#7ad8ff';
        const mat = new THREE.MeshBasicMaterial({ color: colHex, transparent: true, opacity: 0.94 });
        const star = new THREE.Mesh(this._starGeo, mat);
        const sc = isL0 ? 1.45 : (0.78 + (node.salience || 0.5) * 0.55);
        star.scale.setScalar(sc);
        star.position.set(px, py, pz);
        star.userData = { memoryNode: node, baseScale: sc, baseColor: colHex };
        this.group.add(star);
        this.starMeshes.push(star);
        this.nodeMap.set(node.id, star);
        posById.set(node.id, star.position);
      });

      // Draw luminous constellation filaments from graph edges + gentle L0 ring links
      const linePts = [];
      const edges = (graph && graph.edges) || [];
      for (const e of edges) {
        const p1 = posById.get(e.source);
        const p2 = posById.get(e.target);
        if (p1 && p2) {
          linePts.push(p1.clone(), p2.clone());
        }
      }
      // Subtle visual constellation links between neighboring stars if edges are sparse
      if (linePts.length < 24 && allNodes.length > 6) {
        for (let i = 0; i < Math.min(28, allNodes.length - 1); i++) {
          const p1 = posById.get(allNodes[i].id);
          const p2 = posById.get(allNodes[(i + 3) % allNodes.length].id);
          if (p1 && p2 && p1.distanceTo(p2) < 4.5) {
            linePts.push(p1.clone(), p2.clone());
          }
        }
      }
      if (linePts.length > 0) {
        const lGeo = new THREE.BufferGeometry().setFromPoints(linePts);
        const lMat = new THREE.LineBasicMaterial({
          color: '#6ad8ff',
          transparent: true,
          opacity: 0.28,
          blending: THREE.AdditiveBlending,
        });
        this.group.add(new THREE.LineSegments(lGeo, lMat));
      }
      this.loaded = true;
    } catch (e) {
      console.warn('MemoryConstellation3D load error:', e);
    }
  }

  _applyFilter() {
    const q = this.filterText;
    for (const st of this.starMeshes) {
      const node = st.userData.memoryNode;
      const match = !q || (node.claim || '').toLowerCase().includes(q) || (node.kind || '').toLowerCase().includes(q);
      st.material.opacity = match ? 0.96 : 0.14;
      const filterScale = match ? (q ? 1.35 : 1.0) : 0.55;
      st.filterScale = filterScale;
      st.userData.filterScale = filterScale;
      st.scale.setScalar((st.userData.baseScale || 1.0) * filterScale);
    }
  }

  raycast(raycaster) {
    if (!this.active || !this.starMeshes.length) return null;
    const hits = raycaster.intersectObjects(this.starMeshes, false);
    if (hits.length > 0) {
      return hits[0].object;
    }
    return null;
  }

  handleClick(starObj) {
    if (!starObj || !starObj.userData?.memoryNode) return;
    this.onSelectNode(starObj.userData.memoryNode);
  }

  update(dt, elapsed) {
    if (!this.active) return;
    this.group.rotation.y += dt * 0.14;
    for (let i = 0; i < this.starMeshes.length; i++) {
      const s = this.starMeshes[i];
      const pulse = 1.0 + Math.sin(elapsed * 2.6 + i * 0.7) * 0.14;
      const boost = (s === this.hoveredStar) ? 1.65 : 1.0;
      const base = s.userData.baseScale || 1.0;
      const fScale = s.filterScale ?? s.userData.filterScale ?? 1.0;
      s.scale.setScalar(base * fScale * pulse * boost);
    }
  }
}
