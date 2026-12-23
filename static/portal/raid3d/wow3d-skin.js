import * as THREE from './three.module.min.js';
import { GLTFLoader } from './GLTFLoader.js';
import * as SkeletonUtils from './SkeletonUtils.js';

const ASSET_VER = 'v1';
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const wrapAngle = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));

// Keep fetched raw GLB bytes in memory across boss switches so shared 9 hero models load once per session.
const glbByteCache = new Map();

const HERO_DEFS = {
  turalyon: { file: 'hero_turalyon.glb', h: 2.55 },
  liadrin:  { file: 'hero_liadrin.glb',  h: 2.45 },
  arator:   { file: 'hero_arator.glb',   h: 2.45 },
  thrall:   { file: 'hero_thrall.glb',   h: 2.55 },
  valeera:  { file: 'hero_valeera.glb',  h: 2.35 },
  khadgar:  { file: 'hero_khadgar.glb',  h: 2.42 },
  alleria:  { file: 'hero_alleria.glb',  h: 2.38 },
  velen:    { file: 'hero_velen.glb',    h: 2.58 },
  tyrande:  { file: 'hero_tyrande.glb',  h: 2.45 },
};

const BOSS_CONFIGS = {
  41: {
    arena: 'arena_41.glb',
    rimColor: 0x8e6bff,
    abyssColor: 0x0c0f24,
    models: {
      boss:  { file: 'boss_nekzali.glb', h: 11.5, sink: 0.1 },
      clone: { file: 'boss_nekzali.glb', h: 10.5, sink: 0.1, tint: 0x7b5cff, tintI: 0.24 },
      jawae: { file: 'add_jawae.glb',    h: 4.5,  sink: 0.05 },
      amani: { file: 'add_amani.glb',    h: 3.8,  sink: 0.05 },
    },
    byNpcId: { 259927: 'boss', 263050: 'jawae', 261509: 'amani' },
    defaultAdd: 'amani',
  },
  50: {
    arena: 'arena_50.glb',
    rimColor: 0x62e8a0,
    abyssColor: 0x0b261f,
    models: {
      blood:   { file: 'boss_blood.glb',   h: 11.2, sink: 0.1 },
      breath:  { file: 'boss_breath.glb',  h: 11.2, sink: 0.1 },
      clot:    { file: 'add_clot.glb',     h: 3.4,  sink: 0.05 },
      vashnik: { file: 'boss_vashnik.glb', h: 10.5, sink: 0.1 },
    },
    byNpcId: { 258558: 'blood', 258557: 'breath', 260766: 'clot', 266403: 'vashnik' },
    defaultAdd: 'clot',
  },
  59: {
    arena: 'arena_59.glb',
    rimColor: 0x6cf286,
    abyssColor: 0x0a291a,
    models: {
      vashnik:  { file: 'boss_vashnik.glb', h: 12.6, sink: 0.1 },
      shrouded: { file: 'add_shrouded.glb', h: 3.6,  sink: 0.05 },
      burning:  { file: 'add_burning.glb',  h: 3.6,  sink: 0.05 },
    },
    byNpcId: { 259181: 'vashnik', 260895: 'shrouded', 260905: 'burning' },
    defaultAdd: 'shrouded',
  },
  64: {
    arena: 'arena_64.glb',
    rimColor: 0xf0c26c,
    abyssColor: 0x1c1812,
    models: {
      nema:    { file: 'boss_explorer.glb', h: 5.2, sink: 0.05, tint: 0xff8c5a, tintI: 0.09 },
      gebbo:   { file: 'boss_explorer.glb', h: 5.0, sink: 0.05, tint: 0x62d6ff, tintI: 0.09 },
      epu:     { file: 'boss_explorer.glb', h: 5.0, sink: 0.05, tint: 0xd088ff, tintI: 0.09 },
      morzahi: { file: 'boss_morzahi.glb',  h: 9.8, sink: 0.1 },
      statue:  { file: 'add_guard.glb',     h: 4.5, sink: 0.05, tint: 0xffe080, tintI: 0.12 },
      fish:    { file: 'add_clot.glb',      h: 2.8, sink: 0.05, tint: 0x66ffbb, tintI: 0.12 },
    },
    byNpcId: {
      261835: 'nema', 261848: 'gebbo', 261843: 'epu',
      261584: 'morzahi', 264706: 'statue', 265670: 'fish',
    },
    defaultAdd: 'fish',
  },
  69: {
    arena: 'arena_69.glb',
    rimColor: 0x5cf0a8,
    abyssColor: 0x0a261f,
    models: {
      sszorak: { file: 'boss_sszorak.glb', h: 15.2, sink: 0.2 },
    },
    byNpcId: { 257347: 'sszorak' },
    defaultAdd: 'sszorak',
  },
  71: {
    arena: 'arena_71.glb',
    rimColor: 0x68e8d0,
    abyssColor: 0x092421,
    models: {
      vexhul:    { file: 'boss_vexhul.glb',   h: 14.5, sink: 0.3 },
      ithraz:    { file: 'boss_ithraz.glb',   h: 14.5, sink: 0.3 },
      spawn_vex: { file: 'add_spawn_vex.glb', h: 4.2,  sink: 0.05 },
      spawn_ith: { file: 'add_spawn_ith.glb', h: 4.2,  sink: 0.05 },
    },
    byNpcId: { 257361: 'vexhul', 257368: 'ithraz', 264023: 'spawn_vex', 270898: 'spawn_ith' },
    defaultAdd: 'spawn_vex',
  },
  77: {
    arena: 'arena_77.glb',
    rimColor: 0xf0c258,
    abyssColor: 0x161412,
    models: {
      zuljan:     { file: 'boss_zuljan.glb',    h: 11.6, sink: 0.1 },
      malacrass:  { file: 'boss_malacrass.glb', h: 9.2,  sink: 0.1 },
      soulcoiler: { file: 'add_soulcoiler.glb', h: 4.6,  sink: 0.05 },
    },
    byNpcId: { 257911: 'zuljan', 259854: 'malacrass', 261521: 'soulcoiler' },
    defaultAdd: 'soulcoiler',
  },
  78: {
    arena: 'arena_ulatek_mythic.glb',
    wingCutaway: true,
    rimColor: 0x4cf0a4,
    abyssColor: 0x0b3326,
    models: {
      ulatek:    { file: 'boss_ulatek.glb', h: 24.5, sink: 3.2 },
      rattle:    { file: 'add_rattle.glb',  h: 10.2, sink: 0.8 },
      guard:     { file: 'add_guard.glb',   h: 6.4,  sink: 0.05 },
      weak:      { file: 'add_guard.glb',   h: 5.6,  sink: 0.05, tint: 0x72ffa8, tintI: 0.14 },
      viper:     { file: 'add_rattle.glb',  h: 3.6,  sink: 0.2 },
      hatchling: { file: 'add_rattle.glb',  h: 2.0,  sink: 0.12, tint: 0x9eff52, tintI: 0.08 },
      egg:       { file: 'add_egg.glb',     h: 2.5,  sink: 0.2 },
      wretch:    { file: 'add_guard.glb',   h: 4.4,  sink: 0.05, tint: 0xb8ff4a, tintI: 0.12 },
    },
    byNpcId: {
      257758: 'ulatek', 259555: 'rattle', 267460: 'heart', 264045: 'guard',
      269200: 'weak', 261915: 'viper', 261874: 'hatchling',
      263535: 'egg', 271194: 'egg',
    },
    defaultAdd: 'wretch',
  },
};

export function supportsReal3d(bossKey) {
  return Object.prototype.hasOwnProperty.call(BOSS_CONFIGS, bossKey);
}

function createGlowTexture() {
  const c = document.createElement('canvas');
  c.width = c.height = 96;
  const g = c.getContext('2d');
  const grad = g.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 1], [0.12, 0.78], [0.3, 0.3], [0.6, 0.08], [1, 0]]) {
    grad.addColorStop(stop, `rgba(255,255,255,${alpha})`);
  }
  g.fillStyle = grad;
  g.fillRect(0, 0, 96, 96);
  return new THREE.CanvasTexture(c);
}

function createVenomHeartMesh(glowTex) {
  const root = new THREE.Group();
  const core = new THREE.Group();
  root.add(core);
  const outer = new THREE.Mesh(
    new THREE.OctahedronGeometry(2.6, 1),
    new THREE.MeshStandardMaterial({
      color: 0xd83254, emissive: 0x8a102c, emissiveIntensity: 1.0,
      roughness: 0.28, metalness: 0.2, flatShading: true,
    })
  );
  outer.scale.set(0.95, 1.35, 0.95);
  outer.position.y = 3.6;
  core.add(outer);
  const inner = new THREE.Mesh(
    new THREE.OctahedronGeometry(2.2, 0),
    new THREE.MeshBasicMaterial({ color: 0xff6e7a, wireframe: true, transparent: true, opacity: 0.65 })
  );
  inner.scale.set(1.06, 1.45, 1.06);
  inner.position.y = 3.6;
  core.add(inner);
  const rings = [];
  const ringMat = new THREE.MeshStandardMaterial({
    color: 0xf5c868, emissive: 0x6e4b12, emissiveIntensity: 0.6, metalness: 0.7, roughness: 0.3,
  });
  for (let i = 0; i < 3; i++) {
    const r = new THREE.Mesh(new THREE.TorusGeometry(3.2 + i * 0.3, 0.14, 8, 40), ringMat);
    r.position.y = 3.6;
    r.rotation.set(0.55 + i * 0.72, i * 0.9, 0);
    root.add(r);
    rings.push(r);
  }
  const spr = new THREE.Sprite(new THREE.SpriteMaterial({
    color: 0xff4c66, map: glowTex, blending: THREE.AdditiveBlending,
    transparent: true, opacity: 0.62, depthWrite: false,
  }));
  spr.position.set(0, 3.8, 0);
  spr.scale.set(12, 12, 1);
  root.add(spr);
  root.visible = false;
  return { root, core, rings };
}

function createBoundaryOutline(map) {
  const group = new THREE.Group();
  const addPoly = (pts, color, opacity, y) => {
    if (!pts || pts.length < 3) return;
    const verts = [];
    for (const [x, z] of pts) verts.push(x, y, z);
    verts.push(pts[0][0], y, pts[0][1]);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(verts, 3));
    group.add(new THREE.Line(g, new THREE.LineBasicMaterial({ color, transparent: true, opacity })));
  };
  addPoly(map.area, 0x67e8b8, 0.42, 0.08);
  for (const pad of map.pads || []) addPoly(pad, 0xf2c97d, 0.45, 0.09);
  for (const br of map.bridges || []) addPoly(br, 0x7bc2d8, 0.35, 0.08);
  for (const hole of map.holes || []) addPoly(hole, 0x8b6bff, 0.55, 0.1);
  return group;
}

/**
 * Inspects engine.arena immediately after boss module create() and BEFORE encounter overlays.
 * Works across all 16 heroic/mythic modules (including mythic-41.js legacy layout).
 */
export function scanVoxelScene(engine, baseChildren = null) {
  const scene = engine.arena;
  const B = engine.D;
  const children = baseChildren || scene.children;

  let firstShaderIdx = -1;
  for (let i = 0; i < children.length; i++) {
    if (children[i].isMesh && children[i].material?.isShaderMaterial) {
      firstShaderIdx = i;
      break;
    }
  }
  if (firstShaderIdx < 0) throw new Error('Unable to locate telegraph decals in raid3d scene');

  const voxelArena = [];
  for (let i = 0; i < firstShaderIdx; i++) {
    const o = children[i];
    if (o.isLight || (o.type === 'Object3D' && o.children.length === 0)) continue;
    voxelArena.push(o);
  }

  let cursor = firstShaderIdx + 2;
  const npcEntries = []; // { group, shadow, modelHint }
  const legacy41 = !(B.npcs && B.npcs.length);

  if (legacy41) {
    // mythic-41.js: single primary boss + shadow before decals
    npcEntries.push({ group: children[cursor], shadow: children[cursor + 1], slotIdx: 0, legacyKind: 'boss' });
    cursor += 2;
  } else {
    for (let i = 0; i < B.npcs.length; i++) {
      npcEntries.push({ group: children[cursor], shadow: children[cursor + 1], slotIdx: B.npcs[i], legacyKind: null });
      cursor += 2;
    }
  }

  // Skip 2 fixed decals + 1 target indicator group, then skip all consecutive ShaderMaterial pool meshes (200 or 118)
  cursor += 3;
  while (cursor < children.length && children[cursor].isMesh && children[cursor].material?.isShaderMaterial) {
    cursor++;
  }

  const raiderEntries = [];
  for (const playerId of engine.ids) {
    if (cursor + 1 >= children.length) break;
    raiderEntries.push({ playerId, group: children[cursor], shadow: children[cursor + 1] });
    cursor += 2;
  }

  // mythic-41.js appends 2 clone bosses + (B.adds.length - 2) add groups immediately after raiders
  if (legacy41 && Array.isArray(B.adds)) {
    for (let i = 0; i < 2 && cursor < children.length; i++) {
      if (children[cursor]?.isGroup) {
        npcEntries.push({ group: children[cursor], shadow: null, slotIdx: -1, legacyKind: 'clone' });
        cursor++;
      }
    }
    const extraAdds = Math.max(0, B.adds.length - 2);
    for (let i = 0; i < extraAdds && cursor < children.length; i++) {
      if (children[cursor]?.isGroup) {
        npcEntries.push({ group: children[cursor], shadow: null, slotIdx: -1, legacyKind: 'amani' });
        cursor++;
      }
    }
  }

  // Hide only the hero's cyan ghost trail line (color 0x65ffe9 = 6684649) in Real 3D mode
  const ghostLines = [];
  for (let i = cursor; i < children.length; i++) {
    const ch = children[i];
    if (ch.isLine && ch.material?.color?.getHex?.() === 6684649) {
      ghostLines.push(ch);
    }
  }

  // Prevent Z-fighting of ground mechanic ShaderMaterials on real WMO stone floors
  for (const ch of children) {
    if (ch.isMesh && ch.material?.isShaderMaterial) {
      ch.material.polygonOffset = true;
      ch.material.polygonOffsetFactor = -3;
      ch.material.polygonOffsetUnits = -3;
      ch.renderOrder = 4;
    }
  }

  return { voxelArena, npcEntries, raiderEntries, ghostLines };
}

function heroKeyForSpec(specId, role, idx) {
  if (role === 0) return idx % 2 === 0 ? 'turalyon' : 'liadrin';
  if (specId === 253 || specId === 254) return 'alleria';
  if ([259, 261, 577, 269, 255].includes(specId)) return 'valeera';
  if (role === 1) return idx % 2 === 0 ? 'arator' : 'thrall';
  if (role === 3) return idx % 2 === 0 ? 'tyrande' : 'velen';
  return idx % 2 === 0 ? 'khadgar' : 'alleria';
}

export async function attachReal3dSkin(engine, scanned, { assetBase = '/static/portal/raid3d/assets/', signal, onProgress } = {}) {
  const B = engine.D;
  const cfg = BOSS_CONFIGS[B.key];
  if (!cfg) throw new Error(`Boss ${B.key} does not have a Real 3D config`);

  const base = assetBase.endsWith('/') ? assetBase : assetBase + '/';
  const scene = engine.arena;
  const renderer = engine.renderer;
  const maxAniso = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const loader = new GLTFLoader();
  const glowTex = createGlowTexture();

  async function loadGlb(filename) {
    const url = `${base}${filename}?v=${ASSET_VER}`;
    let bytes = glbByteCache.get(filename);
    if (!bytes) {
      const resp = await fetch(url, { signal, credentials: 'same-origin' });
      if (!resp.ok) throw new Error(`模型资源加载失败 (${filename}: ${resp.status})`);
      bytes = await resp.arrayBuffer();
      glbByteCache.set(filename, bytes);
    }
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    return await new Promise((resolve, reject) => loader.parse(bytes.slice(0), base, resolve, reject));
  }

  // Deduplicate all GLB files needed for this boss + the active raid roster's hero models
  const heroKeysUsed = new Set();
  scanned.raiderEntries.forEach((entry, idx) => {
    const role = engine.kind(entry.playerId);
    const specId = B.spec?.[entry.playerId];
    heroKeysUsed.add(heroKeyForSpec(specId, role, idx));
  });

  const fileSet = new Set([cfg.arena]);
  for (const mdef of Object.values(cfg.models)) fileSet.add(mdef.file);
  for (const hkey of heroKeysUsed) fileSet.add(HERO_DEFS[hkey].file);

  const fileList = [...fileSet];
  let loadedCount = 0;
  onProgress?.(`正在加载 12.2 实景模型 (0/${fileList.length})…`);
  const parsedMap = new Map();
  await Promise.all(fileList.map(async (fname) => {
    const gltf = await loadGlb(fname);
    parsedMap.set(fname, gltf);
    loadedCount++;
    onProgress?.(`正在加载 12.2 实景模型 (${loadedCount}/${fileList.length})…`);
  }));
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

  function tuneMat(m) {
    if (!m) return;
    if (m.map) m.map.anisotropy = maxAniso;
    if (m.transparent) m.depthWrite = false;
  }

  const skinRoot = new THREE.Group();
  skinRoot.name = 'wow3d-real-skin';
  scene.add(skinRoot);

  // --- 1. Real 12.2 WMO Arena ---
  const wingCutawayPlane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 5.6);
  const outerMats = [];
  const arenaGltf = parsedMap.get(cfg.arena);
  const arenaRoot = arenaGltf.scene;
  arenaRoot.traverse(o => {
    if (!o.isMesh) return;
    o.receiveShadow = true;
    o.castShadow = false;
    if (o.material) {
      o.material.roughness = 0.88;
      o.material.metalness = 0.06;
      tuneMat(o.material);
    }
  });
  const outerNode = cfg.wingCutaway ? arenaRoot.getObjectByName('outer_temple') : null;
  if (outerNode) {
    outerNode.traverse(o => {
      if (o.isMesh && o.material && !outerMats.includes(o.material)) {
        o.material = o.material.clone();
        outerMats.push(o.material);
      }
    });
  }
  skinRoot.add(arenaRoot);

  const boundaryOutline = createBoundaryOutline(B.map);
  skinRoot.add(boundaryOutline);

  const abyssFloor = new THREE.Mesh(
    new THREE.CircleGeometry(260, 48).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({ color: cfg.abyssColor || 0x0b261f })
  );
  abyssFloor.position.y = -24;
  skinRoot.add(abyssFloor);

  const rimLight = new THREE.DirectionalLight(cfg.rimColor || 0x4cf0a4, 0.78);
  rimLight.position.set(-48, 24, -55);
  skinRoot.add(rimLight);

  let cutawayOn = false;
  function setCutaway(on) {
    if (!cfg.wingCutaway || on === cutawayOn) return;
    cutawayOn = on;
    for (const m of outerMats) {
      m.clippingPlanes = on ? [wingCutawayPlane] : [];
      m.needsUpdate = true;
    }
  }

  // --- Actor factory ---
  const opaqueCache = new WeakMap();
  const fadeCache = new WeakMap();
  const createdActors = [];

  function prepareActor(gltf, targetHeight, tintColor = null, sinkY = 0, tintIntensity = 0.04) {
    const root = new THREE.Group();
    const model = SkeletonUtils.clone(gltf.scene);
    model.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(model);
    const size = new THREE.Vector3();
    box.getSize(size);
    const scale = targetHeight / Math.max(0.1, size.y);
    model.scale.setScalar(scale);
    model.position.y = -box.min.y * scale - sinkY;
    model.traverse(o => {
      if (!o.isMesh) return;
      o.castShadow = false;
      o.receiveShadow = true;
      o.frustumCulled = false;
      if (o.material) {
        if (tintColor !== null && tintColor !== undefined) {
          o.material = o.material.clone();
          o.material.emissive = new THREE.Color(tintColor);
          o.material.emissiveIntensity = tintIntensity;
        }
        tuneMat(o.material);
      }
    });
    root.add(model);

    const mixer = new THREE.AnimationMixer(model);
    const actions = {};
    for (const clip of gltf.animations) actions[clip.name] = mixer.clipAction(clip);
    let curName = null, curAct = null, lastSwitch = -999;

    function setAnim(name, nowSec, force = false, timeScale = 1.0) {
      const pick = actions[name] || actions['Stand'] || Object.values(actions)[0];
      if (!pick) return;
      if (name === curName && pick === curAct) {
        pick.timeScale = timeScale;
        return;
      }
      if (!force && nowSec - lastSwitch < 0.25 && name !== 'Death' && name !== 'Run') return;
      if (pick === curAct) {
        curName = name;
        pick.timeScale = timeScale;
        return;
      }
      if (curAct) curAct.fadeOut(0.10);
      pick.reset();
      pick.timeScale = timeScale;
      pick.fadeIn(0.10).play();
      if (name === 'Death') {
        pick.setLoop(THREE.LoopOnce);
        pick.clampWhenFinished = true;
      } else {
        pick.setLoop(THREE.LoopRepeat);
      }
      curAct = pick;
      curName = name;
      lastSwitch = nowSec;
    }
    setAnim('Stand', 0, true, 1.0);

    let blocked = false;
    function setBlocked(flag) {
      if (flag === blocked) return;
      blocked = flag;
      model.traverse(o => {
        if (!o.isMesh) return;
        if (!flag) {
          if (opaqueCache.has(o)) o.material = opaqueCache.get(o);
          return;
        }
        if (!opaqueCache.has(o)) opaqueCache.set(o, o.material);
        const orig = opaqueCache.get(o);
        if (!fadeCache.has(orig)) {
          const fm = orig.clone();
          fm.transparent = true;
          fm.opacity = 0.24;
          fm.depthWrite = false;
          fadeCache.set(orig, fm);
        }
        o.material = fadeCache.get(orig);
      });
    }

    root.visible = false;
    skinRoot.add(root);
    const actor = {
      root, model, mixer, setAnim, setBlocked,
      smoothYaw: null, isRunning: false,
      lastPos: new THREE.Vector3(), hasLast: false, smoothSpeed: 0,
    };
    createdActors.push(actor);
    return actor;
  }

  // --- 2. Resolve each NPC entry's model key & create lazy-growing pools ---
  function modelKeyForNpc(entry) {
    if (entry.legacyKind) return entry.legacyKind;
    const npcId = B.npcids?.[entry.slotIdx];
    if (npcId !== undefined && cfg.byNpcId[npcId]) return cfg.byNpcId[npcId];
    return cfg.defaultAdd;
  }

  const npcPools = new Map(); // modelKey -> Actor[]
  function acquireNpcActor(mkey) {
    let pool = npcPools.get(mkey);
    if (!pool) {
      pool = [];
      npcPools.set(mkey, pool);
    }
    let actor = pool.find(a => !a._inUse);
    if (!actor) {
      const mdef = cfg.models[mkey] || Object.values(cfg.models)[0];
      const gltf = parsedMap.get(mdef.file);
      actor = prepareActor(gltf, mdef.h, mdef.tint ?? null, mdef.sink ?? 0, mdef.tintI ?? 0.04);
      pool.push(actor);
    }
    actor._inUse = true;
    return actor;
  }

  const heartObj = B.key === 78 ? createVenomHeartMesh(glowTex) : null;
  if (heartObj) skinRoot.add(heartObj.root);

  // Pre-warm primary boss actor(s) so first frame has zero shader-compile stutter
  const uniqueBossKeys = new Set();
  for (let i = 0; i < Math.min(4, scanned.npcEntries.length); i++) {
    const mk = modelKeyForNpc(scanned.npcEntries[i]);
    if (mk !== 'heart') uniqueBossKeys.add(mk);
  }
  for (const mk of uniqueBossKeys) {
    const a = acquireNpcActor(mk);
    a._inUse = false;
  }

  // --- 3. Iconic WoW Heroes for every raider ---
  const roleColors = [0x4cc9ff, 0xff9f43, 0xc77dff, 0x3ee68a];
  const ringGeo = new THREE.RingGeometry(0.86, 1.08, 28).rotateX(-Math.PI / 2);
  const raiderActors = [];
  scanned.raiderEntries.forEach((entry, idx) => {
    const role = engine.kind(entry.playerId);
    const specId = B.spec?.[entry.playerId];
    const hKey = heroKeyForSpec(specId, role, idx);
    const hDef = HERO_DEFS[hKey];
    const actor = prepareActor(parsedMap.get(hDef.file), hDef.h, null, 0.02);
    const footRing = new THREE.Mesh(
      ringGeo,
      new THREE.MeshBasicMaterial({
        color: roleColors[role] || 0x4cc9ff, transparent: true, opacity: 0.72,
        side: THREE.DoubleSide, depthWrite: false,
        polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
      })
    );
    footRing.position.y = 0.05;
    actor.root.add(footRing);
    actor.mixer.update((idx * 0.37) % 3.0);
    raiderActors.push({ playerId: entry.playerId, role, actor, voxelGroup: entry.group });
  });

  function setVoxelChildrenVisible(group, vis) {
    if (!group) return;
    for (const ch of group.children) ch.visible = vis;
  }

  let enabled = true;
  let lastPerf = performance.now();
  let lastSimTime = -1;
  let elapsedSec = 0;
  let frameToken = 0;
  let lastSyncedToken = -1;
  let disposed = false;

  const origToneMapping = renderer.toneMapping;
  const origExposure = renderer.toneMappingExposure;
  const origLocalClipping = renderer.localClippingEnabled;

  function applyModeState() {
    if (disposed) return;
    skinRoot.visible = enabled;
    for (const o of scanned.voxelArena) o.visible = !enabled;
    for (const e of scanned.npcEntries) {
      setVoxelChildrenVisible(e.group, !enabled);
      if (e.shadow) e.shadow.visible = !enabled;
    }
    for (const e of scanned.raiderEntries) {
      setVoxelChildrenVisible(e.group, !enabled);
      if (e.shadow) e.shadow.visible = !enabled;
    }
    for (const gl of scanned.ghostLines) if (gl) gl.visible = !enabled;

    if (enabled) {
      renderer.localClippingEnabled = Boolean(cfg.wingCutaway);
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.12;
    } else {
      renderer.localClippingEnabled = origLocalClipping;
      renderer.toneMapping = origToneMapping;
      renderer.toneMappingExposure = origExposure;
    }
  }
  applyModeState();

  const npcAssignment = new Map(); // npcIndex -> actor

  function syncBeforeRender(cam) {
    if (!enabled || disposed) return;

    if (cam.isPerspectiveCamera && (cam.near < 0.9 || cam.far < 600)) {
      cam.near = 1.0;
      cam.far = 680;
      cam.updateProjectionMatrix();
    }

    const simTime = engine.G.time;
    if (cfg.wingCutaway) {
      const inWings = B.split && simTime >= B.split[0] && simTime < B.split[1];
      const camInWing = Math.abs(cam.position.x) > 46;
      setCutaway(Boolean(engine.G.panels || inWings || camInWing));
    }

    if (lastSyncedToken === frameToken) return;
    lastSyncedToken = frameToken;

    // Keep voxel shadows and hero ghost trail hidden even after engine render() toggles them
    for (const e of scanned.npcEntries) if (e.shadow) e.shadow.visible = false;
    for (const e of scanned.raiderEntries) if (e.shadow) e.shadow.visible = false;
    for (const gl of scanned.ghostLines) if (gl) gl.visible = false;

    const now = performance.now();
    const realDt = clamp((now - lastPerf) / 1000, 0, 0.05);
    lastPerf = now;
    const simDeltaMs = lastSimTime >= 0 ? Math.abs(simTime - lastSimTime) : 0;
    const simAdvancing = simDeltaMs > 0.5 || (engine.G.mode === 'walk' && engine.G.hero?.speed > 0.01);
    const animDt = simAdvancing ? realDt : 0;
    const simDtSec = clamp(simDeltaMs * 0.001, 0.001, 0.1);
    lastSimTime = simTime;
    elapsedSec += realDt;
    const yawLerp = 1 - Math.exp(-realDt * 14);

    // --- Sync Bosses & Adds ---
    if (heartObj) heartObj.root.visible = false;
    const activeNpcs = new Set();
    for (let i = 0; i < scanned.npcEntries.length; i++) {
      const vg = scanned.npcEntries[i].group;
      setVoxelChildrenVisible(vg, false);
      if (vg && vg.visible) activeNpcs.add(i);
    }
    for (const [idx, actor] of npcAssignment.entries()) {
      if (!activeNpcs.has(idx)) {
        actor.root.visible = false;
        actor.hasLast = false;
        actor.smoothYaw = null;
        actor.smoothSpeed = 0;
        actor._inUse = false;
        npcAssignment.delete(idx);
      }
    }
    for (const i of activeNpcs) {
      const entry = scanned.npcEntries[i];
      const vg = entry.group;
      const mkey = modelKeyForNpc(entry);
      if (mkey === 'heart' && heartObj) {
        heartObj.root.visible = true;
        heartObj.root.position.copy(vg.position);
        const pulse = 1 + 0.08 * Math.sin(simTime * 0.009);
        heartObj.core.scale.setScalar(pulse);
        heartObj.core.rotation.y = elapsedSec * 0.7;
        heartObj.rings.forEach((rg, ri) => {
          rg.rotation.x += animDt * (0.8 + ri * 0.35);
          rg.rotation.y += animDt * (0.6 - ri * 0.25);
        });
        continue;
      }
      let actor = npcAssignment.get(i);
      if (!actor) {
        actor = acquireNpcActor(mkey);
        npcAssignment.set(i, actor);
      }
      actor.root.visible = true;
      actor.root.position.copy(vg.position);
      const tYaw = vg.rotation.y;
      actor.smoothYaw = actor.smoothYaw === null ? tYaw : actor.smoothYaw + wrapAngle(tYaw, actor.smoothYaw) * yawLerp;
      actor.root.rotation.y = actor.smoothYaw;
      if (simDeltaMs > 0.5 && actor.hasLast) {
        const d = Math.hypot(vg.position.x - actor.lastPos.x, vg.position.z - actor.lastPos.z);
        const instSpd = d < 20 ? d / simDtSec : 0;
        actor.smoothSpeed += (clamp(instSpd, 0, 14) - actor.smoothSpeed) * 0.35;
      }
      actor.lastPos.copy(vg.position);
      actor.hasLast = true;
      const isDead = vg.rotation.x < -0.5;
      const casterId = i === 0 ? 0 : 30 + i;
      const isCasting = (B.casts || []).some(c => c[0] <= simTime && simTime < c[1] && c[4] === casterId && c[5] !== '点名');
      actor.setAnim(isDead ? 'Death' : isCasting ? 'Cast' : actor.smoothSpeed > 1.8 ? 'Run' : 'Stand', elapsedSec, isDead);
      actor.setBlocked(!!vg.userData.blocked);
      actor.mixer.update(animDt);
    }

    // --- Sync Iconic WoW Heroes ---
    for (const r of raiderActors) {
      const vg = r.voxelGroup;
      setVoxelChildrenVisible(vg, false);
      if (!vg || !vg.visible) {
        r.actor.root.visible = false;
        continue;
      }
      r.actor.root.visible = true;
      r.actor.root.position.copy(vg.position);
      r.actor.root.scale.copy(vg.scale);
      const isDead = Math.abs(vg.rotation.z) > 0.7;
      const isHero = engine.G.mode === 'walk' && engine.G.selected === r.playerId;

      if (isHero) {
        r.actor.smoothYaw = vg.rotation.y;
        r.actor.smoothSpeed = (engine.G.hero?.speed || 0) * 8.0;
      } else {
        const tYaw = vg.rotation.y;
        r.actor.smoothYaw = r.actor.smoothYaw === null ? tYaw : r.actor.smoothYaw + wrapAngle(tYaw, r.actor.smoothYaw) * yawLerp;
        if (simDeltaMs > 0.5 && r.actor.hasLast) {
          const d = Math.hypot(vg.position.x - r.actor.lastPos.x, vg.position.z - r.actor.lastPos.z);
          const instSpd = d < 12 ? d / simDtSec : 0;
          r.actor.smoothSpeed += (clamp(instSpd, 0, 14) - r.actor.smoothSpeed) * 0.32;
        }
      }
      r.actor.root.rotation.y = r.actor.smoothYaw;
      r.actor.lastPos.copy(vg.position);
      r.actor.hasLast = true;

      if (isDead) {
        r.actor.isRunning = false;
        r.actor.setAnim('Death', elapsedSec, true, 1.0);
      } else {
        if (r.actor.isRunning) { if (r.actor.smoothSpeed < 1.1) r.actor.isRunning = false; }
        else { if (r.actor.smoothSpeed > 2.2) r.actor.isRunning = true; }
        if (r.actor.isRunning) {
          const runRate = clamp(0.75 + r.actor.smoothSpeed * 0.06, 0.85, 1.35);
          r.actor.setAnim('Run', elapsedSec, false, runRate);
        } else {
          r.actor.setAnim(r.role <= 1 ? 'Attack' : 'CastReady', elapsedSec, false, 1.0);
        }
      }
      r.actor.setBlocked(false);
      r.actor.mixer.update(animDt);
    }
  }

  const origEngineRender = engine.render;
  Object.defineProperty(engine, 'render', {
    value: function (...args) {
      frameToken++;
      return origEngineRender.apply(this, args);
    },
    configurable: true,
    enumerable: true,
  });

  const origRendererRender = renderer.render.bind(renderer);
  renderer.render = function (sc, cam) {
    if (sc === scene) syncBeforeRender(cam);
    return origRendererRender(sc, cam);
  };

  function dispose() {
    if (disposed) return;
    disposed = true;
    enabled = false;
    renderer.render = origRendererRender;
    renderer.localClippingEnabled = origLocalClipping;
    renderer.toneMapping = origToneMapping;
    renderer.toneMappingExposure = origExposure;
    for (const a of createdActors) a.mixer.stopAllAction();
    scene.remove(skinRoot);
    const resources = new Set();
    skinRoot.traverse(o => {
      if (o.geometry) resources.add(o.geometry);
      for (const m of [o.material].flat()) {
        if (!m || resources.has(m)) continue;
        resources.add(m);
        for (const v of Object.values(m)) if (v?.isTexture) resources.add(v);
      }
    });
    resources.add(glowTex);
    resources.add(ringGeo);
    for (const r of resources) r.dispose();
  }

  return {
    get enabled() { return enabled; },
    setEnabled(val) {
      enabled = !!val;
      applyModeState();
    },
    dispose,
  };
}
