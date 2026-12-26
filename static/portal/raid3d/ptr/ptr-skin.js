import * as THREE from '../three.module.min.js';
import { GLTFLoader } from '../GLTFLoader.js';
import * as SkeletonUtils from '../SkeletonUtils.js';
import { BOSS_CONFIGS, HERO_DEFS, modelUrl, fetchGlbBytes } from '../models.js?v=live27';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const wrapAngle = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));
const ROLE_COLORS = [0x4cc9ff, 0xff9f43, 0xc77dff, 0x3ee68a];

export function supportsReal3d(bossKey) {
  return Object.prototype.hasOwnProperty.call(BOSS_CONFIGS, bossKey);
}

function heroKeyForRole(role, idx) {
  if (role === 0) return idx % 2 === 0 ? 'turalyon' : 'liadrin';
  if (role === 1) return idx % 3 === 0 ? 'valeera' : idx % 3 === 1 ? 'arator' : 'thrall';
  if (role === 3) return idx % 2 === 0 ? 'tyrande' : 'velen';
  return idx % 2 === 0 ? 'khadgar' : 'alleria';
}

function modelKeyForLabel(cfg, index, label) {
  if (index === 0 && cfg.bossModel) return cfg.bossModel;
  if (label && cfg.byLabel) {
    if (cfg.byLabel[label]) return cfg.byLabel[label];
    for (const [needle, key] of Object.entries(cfg.byLabel)) {
      if (label.includes(needle)) return key;
    }
  }
  return cfg.defaultAdd || cfg.bossModel || Object.keys(cfg.models)[0];
}

function sceneLighting(scene, root, cfg) {
  const originalFog = scene.fog;
  const originalSky = scene.background;
  const lights = scene.children.filter(o => o.isHemisphereLight || o.isDirectionalLight);
  const visible = lights.map(o => o.visible);
  const accent = new THREE.Color(cfg.rimColor || 0x7bc8ff);
  const haze = new THREE.Color(cfg.haze || 0x4c6880);
  const sky = haze.clone().multiplyScalar(0.84);
  const fog = new THREE.Fog(haze, 16, 150);
  const ambient = new THREE.HemisphereLight(0xf2f5ff, 0xb7bdc7, 2.16);
  ambient.groundColor.lerp(haze, 0.14);
  const key = new THREE.DirectionalLight(0xfff3dc, 3.12);
  key.position.set(-64, 120, 66);
  const rim = new THREE.DirectionalLight(accent.clone().lerp(new THREE.Color(0xc9e4ff), 0.72), 1.32);
  rim.position.set(-42, 24, -48);
  root.add(ambient, key, rim);
  return {
    enable(on) {
      lights.forEach((light, i) => { light.visible = !on && visible[i]; });
      scene.fog = on ? fog : originalFog;
      scene.background = on ? sky : originalSky;
    },
    adjust(camera) {
      const height = Math.max(0, camera.position.y);
      fog.near = 18 + height * 1.1;
      fog.far = fog.near + 145 + height * 0.85;
    },
  };
}

function refineSurface(material, cutDepth, reliefEnabled) {
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  material.customProgramCacheKey = () => key + ':ptr-surface';
  material.onBeforeCompile = (shader, renderer) => {
    original.call(material, shader, renderer);
    shader.uniforms.cutDepth = cutDepth;
    shader.uniforms.reliefEnabled = reliefEnabled;
    shader.vertexShader = 'varying vec3 surfacePos;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>',
      '#include <begin_vertex>\nsurfacePos = (modelMatrix * vec4(position, 1.0)).xyz;'
    );
    shader.fragmentShader = 'varying vec3 surfacePos; uniform float cutDepth; uniform bool reliefEnabled;\n' +
      shader.fragmentShader.replace(
        '#include <clipping_planes_fragment>',
        `#include <clipping_planes_fragment>
         if (surfacePos.y > 2.4 && vViewPosition.z < cutDepth) discard;`
      ).replace('#include <color_fragment>', `#include <color_fragment>
        #ifdef USE_MAP
          float nearWeight = 1.0 - smoothstep(18., 96., length(vViewPosition));
          vec3 base = diffuseColor.rgb;
          vec3 texel = texture2D(map, vMapUv).rgb;
          vec3 blur = texture2D(map, vMapUv, 1.22).rgb;
          vec3 edge = clamp((texel - blur) * 0.54, vec3(-0.055), vec3(0.055));
          base += clamp(edge * diffuse, -base * .28, base * .40) * (.36 + .64 * nearWeight);
          if (reliefEnabled) {
            vec2 stonePos = surfacePos.xz + vec2(surfacePos.y, -surfacePos.y);
            vec2 grainUv = mat2(.81, .59, -.59, .81) * stonePos / 6.4;
            vec3 grain = texture2D(map, grainUv).rgb;
            vec3 soft = texture2D(map, grainUv, 2.5).rgb;
            float detail = dot((grain - soft) / (.15 + soft), vec3(.24, .61, .15));
            base *= 1. + clamp(detail, -.32, .32) * nearWeight * .62;
          }
          diffuseColor.rgb = base;
        #endif`).replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
        #ifdef USE_MAP
          if (reliefEnabled) {
            float relief = dot(diffuseColor.rgb, vec3(.23, .62, .15));
            vec3 dx = dFdx(-vViewPosition), dy = dFdy(-vViewPosition);
            vec3 u = cross(dy, normal), v = cross(normal, dx);
            float det = dot(dx, u);
            vec3 slope = (u * dFdx(relief) + v * dFdy(relief)) * sign(det) / max(abs(det), .00001);
            float pavingWeight = smoothstep(.70, .96, abs((vec4(normal, 0.) * viewMatrix).y)) * nearWeight;
            normal = normalize(normal - slope * ((nearWeight * .22 + pavingWeight * .18) / (1. + length(slope))));
            roughnessFactor = mix(roughnessFactor, .91 - .28 * smoothstep(.035, .42, relief), pavingWeight);
          }
        #endif`);
  };
}

function poolMaterial([dark, light]) {
  const pixels = new Uint8Array(64 * 64);
  let seed = 71;
  for (let i = 0; i < pixels.length; ++i) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    pixels[i] = seed >>> 24;
  }
  const noise = new THREE.DataTexture(pixels, 64, 64, THREE.RedFormat);
  noise.wrapS = noise.wrapT = THREE.RepeatWrapping;
  noise.generateMipmaps = true;
  noise.minFilter = THREE.LinearMipmapLinearFilter;
  noise.magFilter = THREE.LinearFilter;
  noise.needsUpdate = true;
  const mat = new THREE.MeshBasicMaterial({ map: noise, color: dark, toneMapped: false });
  mat.onBeforeCompile = shader => {
    shader.uniforms.glow = { value: new THREE.Color(light) };
    shader.fragmentShader = 'uniform vec3 glow;\n' + shader.fragmentShader.replace(
      '#include <map_fragment>',
      `vec2 st = vMapUv;
       vec2 warp = vec2(texture2D(map, st * 3.1).r, texture2D(map, st * 2.8 + vec2(.31, 0.)).r) - .5;
       vec2 uv = st + .006 * warp;
       float broad = texture2D(map, st).r * .52 + texture2D(map, uv * 3.).r * .48;
       float fine = texture2D(map, uv * 8.).r * .7 + texture2D(map, uv * 12.).r * .3;
       float ripple = texture2D(map, uv * vec2(14., 39.)).r;
       float foam = 1. - smoothstep(.005, .075, abs(.5 - fine));
       vec3 water = mix(diffuse, glow, smoothstep(.04, .95, broad * .67 + fine * .19 + .025));
       diffuseColor.rgb = water + (.07 * foam + .15 * pow(ripple, 4.)) * glow;`
    );
  };
  return mat;
}

function contactShadows(capacity) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 96;
  const ctx = canvas.getContext('2d');
  const shade = ctx.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 0.66], [0.26, 0.49], [0.62, 0.19], [1, 0]]) {
    shade.addColorStop(stop, `rgba(255,255,255,${alpha})`);
  }
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, 96, 96);
  const mesh = new THREE.InstancedMesh(
    new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({
      map: new THREE.CanvasTexture(canvas), color: 0x101324, transparent: true,
      depthWrite: false, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -1,
    }), Math.max(1, capacity)
  );
  mesh.count = 0;
  mesh.frustumCulled = false;
  mesh.renderOrder = -1;
  mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
  const matrix = new THREE.Matrix4();
  return {
    mesh,
    place(pos, radius) {
      if (mesh.count >= capacity) return;
      const size = radius / (1 + Math.max(0, pos.y) * 0.55);
      matrix.makeScale(size * 1.22, 1, size);
      matrix.setPosition(pos.x - size * 0.16, 0.14, pos.z - size * 0.1);
      mesh.setMatrixAt(mesh.count++, matrix);
    },
  };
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
  addPoly(map.area, 0x67e8b8, 0.42, 0.1);
  for (const pad of map.pads || []) addPoly(pad, 0xf2c97d, 0.45, 0.11);
  for (const br of map.bridges || []) addPoly(br, 0x7bc2d8, 0.38, 0.1);
  for (const hole of map.holes || []) addPoly(hole, 0x8b6bff, 0.58, 0.12);
  return group;
}

// 魔兽经典目标选择圈 + 首领正前方扇形指示箭头。
function createTargetRing() {
  const root = new THREE.Group();
  const ringMat = new THREE.MeshBasicMaterial({
    color: 0xff4636, transparent: true, opacity: 0.88,
    side: THREE.DoubleSide, depthWrite: false, toneMapped: false,
    polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,
  });
  const outer = new THREE.Mesh(new THREE.RingGeometry(0.92, 1.04, 48).rotateX(-Math.PI / 2), ringMat);
  outer.renderOrder = 6;
  const innerMat = new THREE.MeshBasicMaterial({
    color: 0xff4636, transparent: true, opacity: 0.14,
    side: THREE.DoubleSide, depthWrite: false, toneMapped: false,
    polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,
  });
  const inner = new THREE.Mesh(new THREE.CircleGeometry(0.92, 48).rotateX(-Math.PI / 2), innerMat);
  inner.renderOrder = 5;

  // 正前方三角形指向标（局部 +Z 方向）。
  const arrowShape = new THREE.Shape();
  arrowShape.moveTo(0, 1.48);
  arrowShape.lineTo(-0.34, 1.04);
  arrowShape.lineTo(0.34, 1.04);
  arrowShape.closePath();
  const arrowGeo = new THREE.ShapeGeometry(arrowShape).rotateX(-Math.PI / 2);
  // ShapeGeometry rotateX(-PI/2) maps +Y -> -Z, so rotateY(PI) aligns tip to +Z.
  arrowGeo.rotateY(Math.PI);
  const arrow = new THREE.Mesh(arrowGeo, ringMat);
  arrow.renderOrder = 6;

  // 左右两侧魔兽风格定位刻痕。
  const notchGeo = new THREE.PlaneGeometry(0.24, 0.08).rotateX(-Math.PI / 2);
  for (const side of [-1, 1]) {
    const n = new THREE.Mesh(notchGeo, ringMat);
    n.position.set(side * 1.12, 0, 0);
    n.renderOrder = 6;
    root.add(n);
  }
  root.add(inner, outer, arrow);
  root.visible = false;
  return {
    root,
    update(spec) {
      if (!spec || !spec.visible) {
        root.visible = false;
        return;
      }
      root.visible = true;
      root.position.set(spec.x, 0.19, spec.z);
      root.rotation.y = spec.yaw || 0;
      const r = Math.max(1.25, spec.radius || 2.5);
      root.scale.setScalar(r);
      const col = spec.hostile === false ? 0x4ef7a5 : 0xff4438;
      ringMat.color.setHex(col);
      innerMat.color.setHex(col);
      arrow.visible = spec.showFacing !== false;
    },
  };
}

// 玩家脚下青金定位环与朝向箭头，过肩视角下清晰辨认站位和正面。
function createPlayerRing() {
  const root = new THREE.Group();
  const mat = new THREE.MeshBasicMaterial({
    color: 0x52ffea, transparent: true, opacity: 0.9,
    side: THREE.DoubleSide, depthWrite: false, toneMapped: false,
    polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,
  });
  const ring = new THREE.Mesh(new THREE.RingGeometry(0.92, 1.08, 36).rotateX(-Math.PI / 2), mat);
  ring.renderOrder = 7;
  const chevShape = new THREE.Shape();
  chevShape.moveTo(0, 1.52);
  chevShape.lineTo(-0.34, 1.06);
  chevShape.lineTo(0, 1.18);
  chevShape.lineTo(0.34, 1.06);
  chevShape.closePath();
  const chevGeo = new THREE.ShapeGeometry(chevShape).rotateX(-Math.PI / 2);
  chevGeo.rotateY(Math.PI);
  const chev = new THREE.Mesh(chevGeo, mat);
  chev.renderOrder = 7;
  root.add(ring, chev);
  root.visible = false;
  return {
    root,
    update(spec) {
      if (!spec || !spec.visible) {
        root.visible = false;
        return;
      }
      root.visible = true;
      root.position.set(spec.x, 0.21, spec.z);
      root.rotation.y = spec.yaw || 0;
      root.scale.setScalar(spec.radius || 1.38);
    },
  };
}

function setChildrenVisible(group, vis) {
  if (!group) return;
  for (const ch of group.children) ch.visible = vis;
}

export async function attachPtrReal3dSkin({
  scene,
  renderer,
  D,
  voxelArena = [],
  npcGroups = [],
  raiderEntries = [],
  zoneMeshes = [],
  cannonEntries = [],
  assetBase = '/static/portal/raid3d/assets/',
  assetMap = null,
  signal,
  onProgress,
  onAsyncReady,
} = {}) {
  const cfg = BOSS_CONFIGS[D.key];
  if (!cfg) throw new Error(`Boss ${D.key} does not have a Real 3D config`);

  const base = assetBase.endsWith('/') ? assetBase : assetBase + '/';
  const maxAniso = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const loader = new GLTFLoader();
  const urlFor = filename => modelUrl(filename, assetMap, base);

  const parsedMap = new Map();
  async function loadGlb(filename) {
    if (parsedMap.has(filename)) return parsedMap.get(filename);
    const bytes = await fetchGlbBytes(urlFor(filename), signal);
    signal?.throwIfAborted();
    const gltf = await new Promise((resolve, reject) => loader.parse(bytes.slice(0), base, resolve, reject));
    parsedMap.set(filename, gltf);
    return gltf;
  }

  // 第一阶段优先拉起场地、主首领与本团所需英雄模型，首帧即呈现完整 3D。
  const heroKeys = raiderEntries.map((entry, idx) => heroKeyForRole(entry.role, idx));
  const stage1Files = [...new Set([
    cfg.arena,
    ...(cfg.primaryFiles || []),
    ...heroKeys.map(k => HERO_DEFS[k].file),
  ].filter(Boolean))];

  let loaded = 0;
  onProgress?.(`正在加载实景场地与首领模型 (0/${stage1Files.length})…`);
  await Promise.all(stage1Files.map(async fname => {
    await loadGlb(fname);
    loaded++;
    onProgress?.(`正在加载实景场地与首领模型 (${loaded}/${stage1Files.length})…`);
  }));
  signal?.throwIfAborted();

  // 所有地面预警贴花启用深度偏移，杜绝与真实 WMO 地面闪烁。
  for (const zm of zoneMeshes) {
    if (!zm?.material) continue;
    zm.material.polygonOffset = true;
    zm.material.polygonOffsetFactor = -3;
    zm.material.polygonOffsetUnits = -3;
    zm.renderOrder = 4;
  }

  function tuneMat(m) {
    if (!m) return;
    if (m.map) m.map.anisotropy = maxAniso;
    if (m.transparent) m.depthWrite = false;
  }

  const skinRoot = new THREE.Group();
  skinRoot.name = 'ptr-wow3d-real-skin';
  scene.add(skinRoot);

  // 1. 真实 12.2 团本 WMO / ADT 场地
  const arenaGltf = parsedMap.get(cfg.arena);
  const arenaRoot = arenaGltf ? SkeletonUtils.clone(arenaGltf.scene) : new THREE.Group();
  const cutDepth = { value: 0 };
  const reliefEnabled = { value: true };
  const neutral = new THREE.Color(0xe8e5df);
  const surfaces = new Set();
  arenaRoot.traverse(o => {
    if (!o.isMesh) return;
    o.receiveShadow = true;
    o.castShadow = false;
    if (o.material) {
      o.material = o.material.clone();
      o.material.color.set(cfg.stone || 0xdce4ee).lerp(neutral, 0.42);
      o.material.roughness = 0.96;
      o.material.metalness = 0;
      tuneMat(o.material);
      surfaces.add(o.material);
    }
  });
  for (const material of surfaces) refineSurface(material, cutDepth, reliefEnabled);
  skinRoot.add(arenaRoot);

  const boundaryOutline = createBoundaryOutline(D.map);
  skinRoot.add(boundaryOutline);

  const abyssFloor = new THREE.Mesh(
    new THREE.CircleGeometry(280, 48).rotateX(-Math.PI / 2),
    cfg.pool ? poolMaterial(cfg.pool) : new THREE.MeshBasicMaterial({ color: cfg.abyssColor || 0x0e1824 })
  );
  abyssFloor.position.y = cfg.pool ? -3.8 : -24;
  skinRoot.add(abyssFloor);

  const lighting = sceneLighting(scene, skinRoot, cfg);
  const contacts = contactShadows(npcGroups.length + raiderEntries.length + 8);
  skinRoot.add(contacts.mesh);

  const targetRing = createTargetRing();
  const playerRing = createPlayerRing();
  skinRoot.add(targetRing.root, playerRing.root);

  // 2. 骨骼模型工厂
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
      const pick = actions[name] || actions.Stand || Object.values(actions)[0];
      if (!pick) return;
      if (name === curName && pick === curAct) {
        pick.timeScale = timeScale;
        return;
      }
      if (!force && nowSec - lastSwitch < 0.22 && name !== 'Death' && name !== 'Run') return;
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
    root.visible = false;
    skinRoot.add(root);
    const actor = {
      root, model, mixer, setAnim, targetHeight,
      smoothYaw: null, isRunning: false,
      lastPos: new THREE.Vector3(), hasLast: false, smoothSpeed: 0,
    };
    createdActors.push(actor);
    return actor;
  }

  // 3. 首领 & 小怪对象池（按模型 key 复用，未下载完的小怪平滑保留像素替身直到就绪）
  const npcPools = new Map();
  const npcAssignment = new Map();
  function acquireNpcActor(mkey) {
    const mdef = cfg.models[mkey] || Object.values(cfg.models)[0];
    const gltf = parsedMap.get(mdef.file);
    if (!gltf) return null;
    let pool = npcPools.get(mkey);
    if (!pool) {
      pool = [];
      npcPools.set(mkey, pool);
    }
    let actor = pool.find(a => !a._inUse);
    if (!actor) {
      actor = prepareActor(gltf, mdef.h, mdef.tint ?? null, mdef.sink ?? 0, mdef.tintI ?? 0.04);
      actor.shadowRadius = clamp(mdef.h * 0.44, 1.3, 7.5);
      actor.ringRadius = clamp(mdef.h * 0.34, 1.5, 5.4);
      pool.push(actor);
    }
    actor._inUse = true;
    return actor;
  }

  // 4. 英雄团员（复用 9 位魔兽传奇英雄模型）
  const ringGeo = new THREE.RingGeometry(0.84, 1.04, 28).rotateX(-Math.PI / 2);
  const raiderSlots = raiderEntries.map((entry, idx) => {
    const hKey = heroKeys[idx];
    const hDef = HERO_DEFS[hKey];
    const gltf = parsedMap.get(hDef.file);
    const actor = gltf ? prepareActor(gltf, hDef.h, null, 0.02) : null;
    if (actor) {
      const footRing = new THREE.Mesh(
        ringGeo,
        new THREE.MeshBasicMaterial({
          color: ROLE_COLORS[entry.role] || 0x4cc9ff,
          transparent: true, opacity: entry.isPlayer ? 0.0 : 0.48,
          side: THREE.DoubleSide, depthWrite: false,
          polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
        })
      );
      footRing.position.y = 0.14;
      actor.root.add(footRing);
      actor.footRing = footRing;
      actor.mixer.update((idx * 0.37) % 3.0);
    }
    return { ...entry, idx, hKey, actor };
  });

  // 5. 2905 泰坦火炮实体替换
  const cannonActors = [];
  function buildCannons() {
    if (!cfg.cannonFile || !cannonEntries.length || cannonActors.length) return;
    const gltf = parsedMap.get(cfg.cannonFile);
    if (!gltf) return;
    for (const entry of cannonEntries) {
      const root = new THREE.Group();
      const model = SkeletonUtils.clone(gltf.scene);
      model.updateMatrixWorld(true);
      const box = new THREE.Box3().setFromObject(model);
      const size = new THREE.Vector3();
      box.getSize(size);
      const scale = 6.2 / Math.max(0.1, size.y);
      model.scale.setScalar(scale);
      model.position.y = -box.min.y * scale - 0.1;
      model.traverse(o => {
        if (!o.isMesh) return;
        o.receiveShadow = true;
        o.frustumCulled = false;
        tuneMat(o.material);
      });
      root.add(model);
      root.position.set(entry.x, 0.2, entry.z);
      skinRoot.add(root);
      cannonActors.push({ entry, root });
    }
  }

  let enabled = true;
  let disposed = false;
  let elapsedSec = 0;
  let lastSimTime = -1;
  const origToneMapping = renderer.toneMapping;
  const origExposure = renderer.toneMappingExposure;

  function applyModeState() {
    if (disposed) return;
    skinRoot.visible = enabled;
    lighting.enable(enabled);
    for (const o of voxelArena) o.visible = !enabled;
    for (const g of npcGroups) {
      const mk = modelKeyForLabel(cfg, g.index, g.label);
      const mdef = cfg.models[mk] || Object.values(cfg.models)[0];
      const ready = parsedMap.has(mdef.file);
      setChildrenVisible(g.root, !enabled || !ready);
    }
    for (const s of raiderSlots) {
      setChildrenVisible(s.root, !enabled || !s.actor);
    }
    if (cannonActors.length) {
      for (const c of cannonActors) {
        setChildrenVisible(c.entry.root, !enabled);
        c.root.visible = enabled;
      }
    }
    if (enabled) {
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.08;
    } else {
      renderer.toneMapping = origToneMapping;
      renderer.toneMappingExposure = origExposure;
    }
  }
  applyModeState();

  // 第二阶段在后台加载本场小怪模型和泰坦火炮，加载完成立刻无缝切换。
  const bgFiles = [...new Set([
    ...Object.values(cfg.models).map(m => m.file),
    ...(cfg.cannonFile ? [cfg.cannonFile] : []),
  ])].filter(f => !parsedMap.has(f));

  const readyAll = Promise.all(bgFiles.map(async fname => {
    try {
      await loadGlb(fname);
      if (!disposed) {
        buildCannons();
        applyModeState();
        onAsyncReady?.();
      }
    } catch (err) {
      if (!signal?.aborted) console.warn('12.2 后台模型跳过:', fname, err);
    }
  }));

  const projVec = new THREE.Vector3();

  function sync(dt, simTime, camera, opts = {}) {
    if (!enabled || disposed) return;
    const realDt = clamp(dt || 0.016, 0, 0.08);
    elapsedSec += realDt;
    lighting.adjust(camera);

    if (camera.isPerspectiveCamera && (camera.near < 0.8 || camera.far < 600)) {
      camera.near = 0.8;
      camera.far = 720;
      camera.updateProjectionMatrix();
    }

    reliefEnabled.value = opts.highQuality !== false;
    cutDepth.value = opts.cutDepth ?? 0;

    const simDeltaMs = lastSimTime >= 0 ? Math.abs(simTime - lastSimTime) : 0;
    const simAdvancing = simDeltaMs > 0.5 || opts.heroMoving;
    const animDt = simDeltaMs > 260 ? 0.1 : simAdvancing ? realDt : realDt * 0.45;
    const simDtSec = clamp(simDeltaMs * 0.001, 0.001, 0.1);
    lastSimTime = simTime;
    const yawLerp = simDeltaMs > 260 ? 1 : 1 - Math.exp(-realDt * 14);

    contacts.mesh.count = 0;

    // 同步首领与小怪
    const activeNpcs = new Set();
    for (const g of npcGroups) {
      if (g.root?.visible) activeNpcs.add(g.index);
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
    for (const g of npcGroups) {
      if (!g.root?.visible) continue;
      const mkey = modelKeyForLabel(cfg, g.index, g.label);
      let actor = npcAssignment.get(g.index);
      if (!actor) {
        actor = acquireNpcActor(mkey);
        if (!actor) {
          setChildrenVisible(g.root, true);
          continue;
        }
        npcAssignment.set(g.index, actor);
      }
      setChildrenVisible(g.root, false);
      actor.root.visible = true;
      const hoverY = D.key === 2909 && g.index === 0 ? 0.62 + 0.18 * Math.sin(elapsedSec * 2.2) : 0;
      actor.root.position.set(g.root.position.x, g.root.position.y + hoverY, g.root.position.z);
      contacts.place(g.root.position, actor.shadowRadius);

      const tYaw = g.root.rotation.y;
      actor.smoothYaw = actor.smoothYaw === null ? tYaw : actor.smoothYaw + wrapAngle(tYaw, actor.smoothYaw) * yawLerp;
      actor.root.rotation.y = actor.smoothYaw;
      if (simDeltaMs > 0.5 && actor.hasLast) {
        const d = Math.hypot(g.root.position.x - actor.lastPos.x, g.root.position.z - actor.lastPos.z);
        const spd = d < 22 ? d / simDtSec : 0;
        actor.smoothSpeed += (clamp(spd, 0, 14) - actor.smoothSpeed) * 0.35;
      }
      actor.lastPos.copy(g.root.position);
      actor.hasLast = true;

      const casterId = g.index === 0 ? 0 : 30 + g.index;
      const isCasting = (D.casts || []).some(c => c[0] <= simTime && simTime < c[1] && c[4] === casterId && c[5] !== '点名');
      const isDead = g.root.rotation.x < -0.5;
      actor.setAnim(isDead ? 'Death' : isCasting ? 'Cast' : actor.smoothSpeed > 1.7 ? 'Run' : 'Stand', elapsedSec, isDead);
      actor.mixer.update(animDt);
    }

    // 同步团员与玩家角色
    const playerSlotIdx = opts.playerSlot ?? -1;
    const playerAttacking = !!opts.playerAttacking;
    for (const s of raiderSlots) {
      if (!s.actor) {
        setChildrenVisible(s.root, true);
        continue;
      }
      setChildrenVisible(s.root, false);
      if (!s.root?.visible) {
        s.actor.root.visible = false;
        continue;
      }
      const isPlayer = s.index === playerSlotIdx;
      s.actor.root.visible = true;
      s.actor.root.position.copy(s.root.position);
      const scaleVal = isPlayer ? 1.18 : 1.0;
      s.actor.root.scale.setScalar(scaleVal);
      if (s.actor.footRing) s.actor.footRing.visible = !isPlayer;
      contacts.place(s.root.position, 1.42 * scaleVal);

      const isDead = Math.abs(s.root.rotation.z) > 0.7;
      if (isPlayer) {
        s.actor.smoothYaw = s.root.rotation.y;
        s.actor.smoothSpeed = (opts.heroSpeed || 0) * 8.0;
      } else {
        const tYaw = s.root.rotation.y;
        s.actor.smoothYaw = s.actor.smoothYaw === null ? tYaw : s.actor.smoothYaw + wrapAngle(tYaw, s.actor.smoothYaw) * yawLerp;
        if (simDeltaMs > 0.5 && s.actor.hasLast) {
          const d = Math.hypot(s.root.position.x - s.actor.lastPos.x, s.root.position.z - s.actor.lastPos.z);
          const spd = d < 14 ? d / simDtSec : 0;
          s.actor.smoothSpeed += (clamp(spd, 0, 14) - s.actor.smoothSpeed) * 0.32;
        }
      }
      s.actor.root.rotation.y = s.actor.smoothYaw;
      s.actor.lastPos.copy(s.root.position);
      s.actor.hasLast = true;

      if (isDead) {
        s.actor.isRunning = false;
        s.actor.setAnim('Death', elapsedSec, true, 1.0);
      } else {
        if (s.actor.isRunning) { if (s.actor.smoothSpeed < 1.0) s.actor.isRunning = false; }
        else { if (s.actor.smoothSpeed > 2.0) s.actor.isRunning = true; }
        if (s.actor.isRunning) {
          const runRate = clamp(0.78 + s.actor.smoothSpeed * 0.06, 0.85, 1.38);
          s.actor.setAnim('Run', elapsedSec, false, runRate);
        } else if (isPlayer && !playerAttacking) {
          s.actor.setAnim('Stand', elapsedSec, false, 1.0);
        } else {
          s.actor.setAnim(s.role <= 1 ? 'Attack' : 'CastReady', elapsedSec, false, 1.0);
        }
      }
      s.actor.mixer.update(isPlayer ? realDt : animDt);
    }

    // 同步 2905 泰坦火炮朝向
    for (const c of cannonActors) {
      if (c.entry.barrel) c.root.rotation.y = c.entry.barrel.rotation.y;
    }

    contacts.mesh.instanceMatrix.needsUpdate = true;
    targetRing.update(opts.target);
    playerRing.update(opts.player);
  }

  function pickUnit(ndcX, ndcY, camera) {
    let best = null;
    let bestDist = 0.09; // NDC 命中半径
    const consider = (kind, index, label, role, pos, height, yaw, radius, hostile) => {
      projVec.set(pos.x, pos.y + height * 0.45, pos.z).project(camera);
      if (projVec.z < -1 || projVec.z > 1) return;
      const d = Math.hypot(projVec.x - ndcX, projVec.y - ndcY);
      const limit = kind === 'npc' ? 0.13 : 0.075;
      if (d < limit && d < bestDist) {
        bestDist = d;
        best = { kind, index, label, role, pos, yaw, radius, hostile };
      }
    };
    for (const g of npcGroups) {
      if (!g.root?.visible) continue;
      const actor = npcAssignment.get(g.index);
      const h = actor?.targetHeight || (g.index === 0 ? 11 : 4.2);
      const r = actor?.ringRadius || (g.index === 0 ? 4.2 : 2.1);
      consider('npc', g.index, g.label || D.name, -1, g.root.position, h, g.root.rotation.y, r, true);
    }
    for (const s of raiderSlots) {
      if (!s.root?.visible) continue;
      consider('raider', s.index, `队员 ${s.index}`, s.role, s.root.position, 2.4, s.root.rotation.y, 1.45, false);
    }
    return best;
  }

  function getNpcRadius(index) {
    const actor = npcAssignment.get(index);
    if (actor) return actor.ringRadius;
    const g = npcGroups.find(item => item.index === index);
    const mk = modelKeyForLabel(cfg, index, g?.label);
    const mdef = cfg.models[mk];
    return clamp((mdef?.h || (index === 0 ? 12 : 4)) * 0.34, 1.5, 5.4);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    enabled = false;
    lighting.enable(false);
    contacts.mesh.dispose();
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
    resources.add(ringGeo);
    for (const r of resources) r.dispose();
  }

  return {
    get enabled() { return enabled; },
    readyAll,
    setEnabled(val) {
      enabled = !!val;
      applyModeState();
    },
    sync,
    pickUnit,
    getNpcRadius,
    dispose,
  };
}
