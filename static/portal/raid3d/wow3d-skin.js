import * as THREE from './three.module.min.js';
import { GLTFLoader } from './GLTFLoader.js';
import * as SkeletonUtils from './SkeletonUtils.js';

// OSS 按内容寻址。静态回退也要避开旧版团员网格和场地材质。
const rebuiltModels = new Set(['boss_explorer.glb', 'boss_morzahi.glb', 'add_jawae.glb', 'add_amani.glb']);
const assetVersion = name => rebuiltModels.has(name) ? 'v4' : /^(hero_|arena_).*\.glb$/.test(name) ? 'v3' : 'v2';
const CACHE_NAME = 'wowdaily-raid3d-glb-v2';
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const wrapAngle = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));

// Keep decompressed GLB ArrayBuffers in memory across boss switches so shared heroes load once per session.
const glbByteCache = new Map();
const glbInFlight = new Map();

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
    haze: 0x5681a0, stone: 0xc3e6ff,
    primaryFiles: ['boss_nekzali.glb'],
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
    haze: 0xa3986a, stone: 0xf6edcf,
    floor: { tile: 9, stone: 12, blend: 0.025 },
    primaryFiles: ['boss_blood.glb', 'boss_breath.glb'],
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
    haze: 0x7e7d92, stone: 0xe5e7ff, moss: 15,
    primaryFiles: ['boss_vashnik.glb'],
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
    haze: 0x758386, stone: 0xd7e6f5,
    paving: 3,
    floor: { tile: 1, stone: 3, blend: 0.23 },
    primaryFiles: ['boss_explorer.glb'],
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
    haze: 0x73917a, stone: 0xe1f3d6,
    primaryFiles: ['boss_sszorak.glb'],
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
    haze: 0x86a473, stone: 0xe6edda,
    pool: [0x3c6529, 0xb8df66],
    primaryFiles: ['boss_vexhul.glb', 'boss_ithraz.glb'],
    rimColor: 0x68e8d0,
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
    haze: 0x827a5e, stone: 0xf1eccd,
    floor: { tile: 14, stone: 5, blend: 0.13 },
    primaryFiles: ['boss_zuljan.glb', 'boss_malacrass.glb'],
    rimColor: 0xf0c258,
    abyssColor: 0x454328,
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
    haze: 0x648378, stone: 0xc4f2ec,
    pool: [0x275830, 0xa5ce35],
    primaryFiles: ['boss_ulatek.glb'],
    wingCutaway: true,
    rimColor: 0x4cf0a4,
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

// 在同一光照下保留各厅的冷暖差异。原像素场景的动态技能点光源继续工作。
function sceneLighting(scene, root, cfg) {
  const originalFog = scene.fog;
  const originalSky = scene.background;
  const lights = scene.children.filter(o => o.isHemisphereLight || o.isDirectionalLight);
  const visible = lights.map(o => o.visible);
  const accent = new THREE.Color(cfg.rimColor);
  const haze = new THREE.Color(cfg.haze);
  const sky = haze.clone().multiplyScalar(0.86);
  const fog = new THREE.Fog(haze, 12, 115);
  const ambient = new THREE.HemisphereLight(0xf2f5ff, 0xb7bdc7, 2.16);
  ambient.groundColor.lerp(haze, 0.12);
  const key = new THREE.DirectionalLight(0xfff3dc, 3.16);
  key.position.set(-64, 120, 66);
  const rim = new THREE.DirectionalLight(accent.lerp(new THREE.Color(0xc9e4ff), 0.78), 1.30);
  rim.position.set(-42, 21, -48);
  root.add(ambient, key, rim);
  return {
    enable(on) {
      lights.forEach((light, i) => { light.visible = !on && visible[i]; });
      scene.fog = on ? fog : originalFog;
      scene.background = on ? sky : originalSky;
    },
    adjust(camera) {
      // 跟随镜头时压低远处墙体反差，全景抬高时把雾推到队伍背后。
      const height = Math.max(0, camera.position.y);
      fog.near = 16 + height * 1.07;
      fog.far = fog.near + 138 + height * 0.76;
    },
  };
}

// 特效遮罩不能直接当作地面颜色。按场地坐标铺石材，保留原有镶嵌图案。
function stoneInlay(shader, stone, blend = -1) {
  shader.uniforms.stone = {value: stone};
  shader.uniforms.tileBlend = {value: blend};
  shader.vertexShader = 'varying vec2 stoneUv;\n' + shader.vertexShader.replace(
    '#include <uv_vertex>', '#include <uv_vertex>\nstoneUv = position.xz / 22.0;'
  );
  shader.fragmentShader = 'uniform sampler2D stone; uniform float tileBlend; varying vec2 stoneUv;\n' + shader.fragmentShader.replace(
    '#include <map_fragment>',
    `#include <map_fragment>
     vec3 baseStone = texture2D(stone, stoneUv).rgb * diffuse;
     diffuseColor.rgb = mix(baseStone, diffuseColor.rgb, tileBlend < 0.0 ? diffuseColor.a : tileBlend);`
  );
}

// 使用原材质的细节层，远处由 mipmap 接管，不叠加固定屏幕噪点。
function refineSurface(material, cutDepth, paving, reliefEnabled) {
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  material.customProgramCacheKey = () => key + ':surface:' + paving;
  material.onBeforeCompile = (shader, renderer) => {
    original.call(material, shader, renderer);
    shader.uniforms.cutDepth = cutDepth;
    shader.uniforms.reliefEnabled = reliefEnabled;
    shader.vertexShader = 'varying vec3 surfacePos;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>', '#include <begin_vertex>\nsurfacePos = (modelMatrix * vec4(position, 1.0)).xyz;'
    );
    if (paving) {
      // 探险者场地中的数段地砖被压进了同一小块 UV，用统一尺度消除横向拉伸。
      shader.fragmentShader = shader.fragmentShader.replace('#include <map_fragment>',
        'diffuseColor *= texture2D(map, surfacePos.xz / 22.0);');
    }
    const source = shader.uniforms.stone ? 'stone' : 'map';
    const uv = shader.uniforms.stone ? 'stoneUv' : paving ? '(surfacePos.xz / 22.0)' : 'vMapUv';
    shader.fragmentShader = 'varying vec3 surfacePos; uniform float cutDepth; uniform bool reliefEnabled;\n' + shader.fragmentShader.replace(
      '#include <clipping_planes_fragment>',
      `#include <clipping_planes_fragment>
       if (surfacePos.y > 2.35 && vViewPosition.z < cutDepth) discard;`
    ).replace('#include <color_fragment>', `#include <color_fragment>
      #ifdef USE_MAP
        float nearWeight = 1.0 - smoothstep(18., 94., length(vViewPosition));
        vec3 base = diffuseColor.rgb;
        vec3 texel = texture2D(${source}, ${uv}).rgb;
        vec3 blur = texture2D(${source}, ${uv}, 1.22).rgb;
        vec3 edge = clamp((texel - blur) * 0.56, vec3(-0.055), vec3(0.055));
        base += clamp(edge * diffuse, -base*.28, base*.41) * (.36+.64*nearWeight);
        if (reliefEnabled) {
          vec2 stonePos = surfacePos.xz + vec2(surfacePos.y, -surfacePos.y);
          vec2 grainUv = mat2(.81,.59,-.59,.81) * stonePos / 6.2;
          vec3 grain = texture2D(${source}, grainUv).rgb;
          vec3 soft = texture2D(${source}, grainUv, 2.6).rgb;
          float detail = dot((grain-soft)/(.15+soft), vec3(.24,.61,.15));
          base *= 1. + clamp(detail, -.33, .33)*nearWeight*.67;
        }
        diffuseColor.rgb = base;
      #endif`).replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
      #ifdef USE_MAP
        // 凹缝粗糙、石面轻微反光，随距离淡出。只使用贴图自身色差，避免在地面叠加假裂纹。
        if (reliefEnabled) {
          float relief = dot(diffuseColor.rgb, vec3(.23,.62,.15));
          vec3 dx = dFdx(-vViewPosition), dy = dFdy(-vViewPosition);
          vec3 u = cross(dy, normal), v = cross(normal, dx);
          float det = dot(dx, u);
          vec3 slope = (u*dFdx(relief) + v*dFdy(relief)) * sign(det) / max(abs(det), .00001);
          float pavingWeight = smoothstep(.70,.96,abs((vec4(normal,0.) * viewMatrix).y))*nearWeight;
          normal = normalize(normal - slope * ((nearWeight*.24 + pavingWeight*.19) / (1. + length(slope))));
          roughnessFactor = mix(roughnessFactor, .91-.30*smoothstep(.035,.42,relief), pavingWeight);
        }
      #endif`);
  };
}

// 仅对齐可见石台和战斗记录中的场地，不改变日志坐标、碰撞与技能范围。
function alignArena(root, key) {
  switch (Number(key)) {
    case 41:
      root.scale.x = 123.58 / 112.07;
      break;
    case 50:
      root.scale.set(147 / 121.24, 1, 144.54 / 121.24);
      root.position.x = 2;
      break;
    case 77:
      root.scale.set(112.538 / 97.24, 1, 111.377 / 97.24);
      root.position.set(0.58, 0, 1.16);
      break;
    case 78: {
      // 两翼与中央平台独立建模，保留通道及内场原点。
      const factor = 40.606 / 37.86;
      root.getObjectByName('center_platform')?.scale.set(factor, 1, factor);
      break;
    }
  }
}

// 场外毒池沿用原底面。用静态明暗表现液面，避免与移动的技能预警混淆。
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
    shader.uniforms.glow = {value: new THREE.Color(light)};
    shader.fragmentShader = 'uniform vec3 glow;\n' + shader.fragmentShader.replace(
      '#include <map_fragment>',
      `vec2 st = vMapUv;
       vec2 warp = vec2(texture2D(map, st*3.1).r, texture2D(map, st*2.8+vec2(.31,0.)).r)-.5;
       vec2 uv = st + .006*warp;
       float broad = texture2D(map, st).r*.52 + texture2D(map, uv*3.).r*.48;
       float fine = texture2D(map, uv*8.).r*.7 + texture2D(map, uv*12.).r*.3;
       float ripple = texture2D(map, uv*vec2(14.,39.)).r;
       float foam = 1. - smoothstep(.005,.075,abs(.5-fine));
       vec3 water = mix(diffuse, glow, smoothstep(.04,.95,broad*.67+fine*.19+.025));
       diffuseColor.rgb = water + (.07*foam + .15*pow(ripple,4.))*glow;`
    );
  };
  return mat;
}

// 全团和敌方共用一批渐变投影，不需要再渲染一遍骨骼或请求阴影贴图。
function contactShadows(capacity) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 96;
  const ctx = canvas.getContext('2d');
  const shade = ctx.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 0.66], [0.26, 0.49], [0.62, 0.19], [1, 0]]) {
    shade.addColorStop(stop, 'rgba(255,255,255,' + alpha + ')');
  }
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, 96, 96);
  const mesh = new THREE.InstancedMesh(
    new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({
      map: new THREE.CanvasTexture(canvas), color: 0x101324, transparent: true,
      depthWrite: false, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -1,
    }), capacity
  );
  mesh.count = 0;
  mesh.frustumCulled = false;
  mesh.renderOrder = -1;
  mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
  const matrix = new THREE.Matrix4();
  return {
    mesh,
    place(pos, radius) {
      const size = radius / (1 + Math.max(0, pos.y) * 0.55);
      matrix.makeScale(size * 1.22, 1, size);
      matrix.setPosition(pos.x - size * 0.16, 0.14, pos.z - size * 0.1);
      mesh.setMatrixAt(mesh.count++, matrix);
    },
  };
}

export function supportsReal3d(bossKey) {
  return Object.prototype.hasOwnProperty.call(BOSS_CONFIGS, bossKey);
}

async function decodeMaybeGzip(arrayBuffer) {
  const head = new Uint8Array(arrayBuffer, 0, Math.min(2, arrayBuffer.byteLength));
  if (head.length === 2 && head[0] === 31 && head[1] === 139 && typeof DecompressionStream === 'function') {
    const stream = new Blob([arrayBuffer]).stream().pipeThrough(new DecompressionStream('gzip'));
    return await new Response(stream).arrayBuffer();
  }
  return arrayBuffer;
}

async function fetchGlbBytes(url, signal) {
  if (glbByteCache.has(url)) return glbByteCache.get(url);
  if (glbInFlight.has(url)) return await glbInFlight.get(url);

  const task = (async () => {
    let cache = null;
    try {
      if (typeof caches !== 'undefined') cache = await caches.open(CACHE_NAME);
    } catch {}

    if (cache) {
      try {
        const hit = await cache.match(url);
        if (hit && hit.ok) {
          const buf = await decodeMaybeGzip(await hit.arrayBuffer());
          glbByteCache.set(url, buf);
          return buf;
        }
      } catch {}
    }

    const crossOrigin = /^https?:\/\//i.test(url) && !url.startsWith(location.origin + '/');
    const resp = await fetch(url, { signal, credentials: crossOrigin ? 'omit' : 'same-origin' });
    if (!resp.ok) throw new Error(`模型资源加载失败 (${resp.status})`);
    const raw = await resp.arrayBuffer();
    if (cache) {
      try {
        await cache.put(url, new Response(raw.slice(0), {
          headers: { 'Content-Type': resp.headers.get('Content-Type') || 'model/gltf-binary' },
        }));
      } catch {}
    }
    const buf = await decodeMaybeGzip(raw);
    glbByteCache.set(url, buf);
    return buf;
  })();

  glbInFlight.set(url, task);
  try {
    return await task;
  } finally {
    glbInFlight.delete(url);
  }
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
  const npcEntries = [];
  const legacy41 = !(B.npcs && B.npcs.length);

  if (legacy41) {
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

  const ghostLines = [];
  for (let i = cursor; i < children.length; i++) {
    const ch = children[i];
    if (ch.isLine && ch.material?.color?.getHex?.() === 6684649) {
      ghostLines.push(ch);
    }
  }

  for (const ch of children) {
    if (ch.isMesh && ch.material?.isShaderMaterial) {
      ch.material.polygonOffset = true;
      ch.material.polygonOffsetFactor = -3;
      ch.material.polygonOffsetUnits = -3;
      ch.renderOrder = 4;
    }
  }

  // 两版录像均在团员的投射物之后接辉光精灵，另一批方块是机制判定提示。
  const shots = children.find((mesh, i) => mesh.isInstancedMesh && mesh.geometry?.type === 'BoxGeometry' &&
    mesh.instanceMatrix.count === (legacy41 ? 1400 : 2900) && children[i + 1]?.isSprite);
  return { voxelArena, npcEntries, raiderEntries, ghostLines, shots };
}

function heroKeyForSpec(specId, role, idx) {
  if (role === 0) return idx % 2 === 0 ? 'turalyon' : 'liadrin';
  if (specId === 253 || specId === 254) return 'alleria';
  if ([259, 261, 577, 269, 255].includes(specId)) return 'valeera';
  if (role === 1) return idx % 2 === 0 ? 'arator' : 'thrall';
  if (role === 3) return idx % 2 === 0 ? 'tyrande' : 'velen';
  return idx % 2 === 0 ? 'khadgar' : 'alleria';
}

// 保持引擎原有的批量绘制和每段轨迹的方向，只替换团员弹道的截面。
function makeShotSkin(mesh) {
  if (!mesh) return null;
  const original = {geometry: mesh.geometry, material: mesh.material};
  const geometry = new THREE.SphereGeometry(1, 8, 4);
  const pos = geometry.attributes.position;
  const color = new THREE.BufferAttribute(new Float32Array(pos.count * 4), 4);
  for (let i = 0; i < pos.count; i++) {
    const z = pos.getZ(i);
    const radius = 0.48 + z * 0.19;
    pos.setXYZ(i, pos.getX(i)*radius, pos.getY(i)*radius, z*0.94);
    color.setXYZW(i, 1, 1, 1, 0.59 + z * 0.35);
  }
  geometry.setAttribute('color', color);
  const material = new THREE.MeshBasicMaterial({
    vertexColors: true, transparent: true, depthWrite: false, toneMapped: false,
  });
  return {
    enable(on) {
      mesh.geometry = on ? geometry : original.geometry;
      mesh.material = on ? material : original.material;
    },
    dispose() {
      this.enable(false);
      geometry.dispose();
      material.dispose();
    },
  };
}

// 按日志中的实际命中时间定位动作。随机跳转和倍速切换无需回放历史事件。
function actionTimeline(rows, column) {
  const byActor = new Map();
  for (const row of rows || []) {
    const id = row[column] ?? 0;
    if (!byActor.has(id)) byActor.set(id, []);
    byActor.get(id).push(row[0]);
  }
  for (const times of byActor.values()) times.sort((a, b) => a - b);
  return (id, now, lead, duration) => {
    const times = byActor.get(id);
    if (!times) return -1;
    let lo = 0, hi = times.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (times[mid] <= now + lead) lo = mid + 1;
      else hi = mid;
    }
    if (!lo) return -1;
    const phase = (now + lead - times[lo - 1]) / duration;
    return phase < 1 ? phase : -1;
  };
}

export async function attachReal3dSkin(engine, scanned, {
  assetBase = '/static/portal/raid3d/assets/',
  assetMap = null,
  events = {},
  signal,
  canRefine = () => true,
  onProgress,
  onAsyncReady,
} = {}) {
  const B = engine.D;
  const cfg = BOSS_CONFIGS[B.key];
  const swingPhase = actionTimeline(events.swings, 3);
  const spellPhase = actionTimeline(events.casts, 1);
  if (!cfg) throw new Error(`Boss ${B.key} does not have a Real 3D config`);

  const base = assetBase.endsWith('/') ? assetBase : assetBase + '/';
  const scene = engine.arena;
  const renderer = engine.renderer;
  const maxAniso = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const loader = new GLTFLoader();
  const glowTex = createGlowTexture();

  const urlFor = (filename) =>
    (assetMap && typeof assetMap[filename] === 'string' && assetMap[filename]) || `${base}${filename}?v=${assetVersion(filename)}`;

  const parsedMap = new Map();
  async function loadGlb(filename) {
    if (parsedMap.has(filename)) return parsedMap.get(filename);
    const bytes = await fetchGlbBytes(urlFor(filename), signal);
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    const gltf = await new Promise((resolve, reject) => loader.parse(bytes.slice(0), base, resolve, reject));
    parsedMap.set(filename, gltf);
    return gltf;
  }

  // Stage 1 (blocking, ~1.5-3.5 MB): load ONLY arena + primary boss(es) so scene appears fast!
  const stage1Files = [...new Set([cfg.arena, ...(cfg.primaryFiles || [])])];
  let stage1Done = 0;
  onProgress?.(`正在加载 12.2 实景殿堂与首领 (0/${stage1Files.length})…`);
  await Promise.all(stage1Files.map(async (fname) => {
    await loadGlb(fname);
    stage1Done++;
    onProgress?.(`正在加载 12.2 实景殿堂与首领 (${stage1Done}/${stage1Files.length})…`);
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
  const arena = parsedMap.get(cfg.arena);
  const arenaRoot = arena.scene;
  alignArena(arenaRoot, B.key);
  const cutDepth = {value: 0};
  const reliefEnabled = {value: true};
  const neutral = new THREE.Color(0xe8e5df);
  const inlay = cfg.floor || arena.parser.json.extras?.floorLayers;
  let stone, tile;
  arenaRoot.traverse(o => {
    if (!o.isMesh) return;
    o.receiveShadow = true;
    o.castShadow = false;
    if (o.material) {
      o.material.color.set(cfg.stone).lerp(neutral, 0.42);
      o.material.roughness = 0.96;
      o.material.metalness = 0;
      tuneMat(o.material);
      const index = arena.parser.associations.get(o.material.map)?.textures;
      if (cfg.moss !== undefined && index === cfg.moss) {
        // 瓦什尼克的石墙与地面共用苔藓图，降低绿色对暗部的覆盖。
        o.material.onBeforeCompile = shader => {
          shader.fragmentShader = shader.fragmentShader.replace('#include <map_fragment>',
            `#include <map_fragment>
             diffuseColor.rgb = mix(diffuseColor.rgb, diffuse * vec3(diffuseColor.g), 0.87);`);
        };
      }
      if (inlay) {
        if (index === inlay.stone) stone = o.material.map;
        if (index === inlay.tile) tile = o.material;
      }
    }
  });
  if (tile && stone) tile.onBeforeCompile = shader => stoneInlay(shader, stone, inlay.blend);
  const outerNode = cfg.wingCutaway ? arenaRoot.getObjectByName('outer_temple') : null;
  if (outerNode) {
    outerNode.traverse(o => {
      if (o.isMesh && o.material && !outerMats.includes(o.material)) {
        o.material = o.material.clone();
        outerMats.push(o.material);
      }
    });
  }
  const surfaces = new Set();
  arenaRoot.traverse(o => { if (o.isMesh && o.material) surfaces.add(o.material); });
  for (const material of surfaces) {
    const paving = cfg.paving !== undefined && arena.parser.associations.get(material.map)?.textures === cfg.paving;
    refineSurface(material, cutDepth, paving, reliefEnabled);
  }
  skinRoot.add(arenaRoot);

  const boundaryOutline = createBoundaryOutline(B.map);
  skinRoot.add(boundaryOutline);

  const abyssFloor = new THREE.Mesh(
    new THREE.CircleGeometry(260, 48).rotateX(-Math.PI / 2),
    cfg.pool ? poolMaterial(cfg.pool) : new THREE.MeshBasicMaterial({ color: cfg.abyssColor })
  );
  abyssFloor.position.y = cfg.pool ? -3.8 : -24;
  skinRoot.add(abyssFloor);

  const lighting = sceneLighting(scene, skinRoot, cfg);
  const shots = makeShotSkin(scanned.shots);
  const contacts = contactShadows(scanned.npcEntries.length + scanned.raiderEntries.length);
  skinRoot.add(contacts.mesh);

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
    function playAt(name, phase, nowSec) {
      const action = actions[name] || actions.Attack;
      if (!action) return false;
      // 命中后的收招也跟随媒体时间，不让短片段在低倍速时循环播放。
      setAnim(action.getClip().name, nowSec, true, 0);
      action.time = action.getClip().duration * phase;
      return true;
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
      root, model, mixer, setAnim, playAt, setBlocked,
      smoothYaw: null, isRunning: false,
      lastPos: new THREE.Vector3(), hasLast: false, smoothSpeed: 0,
    };
    createdActors.push(actor);
    return actor;
  }

  function modelKeyForNpc(entry) {
    if (entry.legacyKind) return entry.legacyKind;
    const npcId = B.npcids?.[entry.slotIdx];
    if (npcId !== undefined && cfg.byNpcId[npcId]) return cfg.byNpcId[npcId];
    return cfg.defaultAdd;
  }

  const npcPools = new Map();
  function acquireNpcActor(mkey) {
    const mdef = cfg.models[mkey] || Object.values(cfg.models)[0];
    const gltf = parsedMap.get(mdef.file);
    if (!gltf) return null; // Still streaming in background -> keep voxel stand-in until ready!
    let pool = npcPools.get(mkey);
    if (!pool) {
      pool = [];
      npcPools.set(mkey, pool);
    }
    let actor = pool.find(a => !a._inUse);
    if (!actor) {
      actor = prepareActor(gltf, mdef.h, mdef.tint ?? null, mdef.sink ?? 0, mdef.tintI ?? 0.04);
      actor.shadowRadius = clamp(mdef.h * 0.49, 1.2, 8);
      pool.push(actor);
    }
    actor._inUse = true;
    return actor;
  }

  const heartObj = B.key === 78 ? createVenomHeartMesh(glowTex) : null;
  if (heartObj) skinRoot.add(heartObj.root);

  // Pre-warm primary boss actors loaded in Stage 1
  for (let i = 0; i < Math.min(4, scanned.npcEntries.length); i++) {
    const mk = modelKeyForNpc(scanned.npcEntries[i]);
    if (mk !== 'heart') {
      const a = acquireNpcActor(mk);
      if (a) a._inUse = false;
    }
  }

  // --- 3. Raiders: build immediately if already cached, else stream in Stage 2! ---
  const roleColors = [0x4cc9ff, 0xff9f43, 0xc77dff, 0x3ee68a];
  const ringGeo = new THREE.RingGeometry(0.86, 1.08, 28).rotateX(-Math.PI / 2);
  const raiderSlots = [];
  const heroKeysUsed = new Set();

  function attachHeroActorToSlot(slot, gltf) {
    if (slot.actor || disposed) return;
    const hDef = HERO_DEFS[slot.hKey];
    const actor = prepareActor(gltf, hDef.h, null, 0.02);
    const footRing = new THREE.Mesh(
      ringGeo,
      new THREE.MeshBasicMaterial({
        color: roleColors[slot.role] || 0x4cc9ff, transparent: true, opacity: 0.54,
        side: THREE.DoubleSide, depthWrite: false,
        polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
      })
    );
    footRing.position.y = 0.15;
    actor.root.add(footRing);
    actor.mixer.update((slot.idx * 0.37) % 3.0);
    slot.actor = actor;
  }

  scanned.raiderEntries.forEach((entry, idx) => {
    const role = engine.kind(entry.playerId);
    const specId = B.spec?.[entry.playerId];
    const hKey = heroKeyForSpec(specId, role, idx);
    heroKeysUsed.add(hKey);
    const slot = { idx, playerId: entry.playerId, role, hKey, actor: null, voxelGroup: entry.group, shadow: entry.shadow };
    const cachedGltf = parsedMap.get(HERO_DEFS[hKey].file);
    if (cachedGltf) attachHeroActorToSlot(slot, cachedGltf);
    raiderSlots.push(slot);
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
    lighting.enable(enabled);
    shots?.enable(enabled);
    for (const o of scanned.voxelArena) o.visible = !enabled;
    for (const e of scanned.npcEntries) {
      const mk = modelKeyForNpc(e);
      const ready = mk === 'heart' || parsedMap.has((cfg.models[mk] || Object.values(cfg.models)[0]).file);
      setVoxelChildrenVisible(e.group, !enabled || !ready);
      if (e.shadow) e.shadow.visible = !enabled;
    }
    for (const s of raiderSlots) {
      setVoxelChildrenVisible(s.voxelGroup, !enabled || !s.actor);
      if (s.shadow) s.shadow.visible = !enabled;
    }
    for (const gl of scanned.ghostLines) if (gl) gl.visible = !enabled;

    if (enabled) {
      renderer.localClippingEnabled = Boolean(cfg.wingCutaway);
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.08;
    } else {
      renderer.localClippingEnabled = origLocalClipping;
      renderer.toneMapping = origToneMapping;
      renderer.toneMappingExposure = origExposure;
    }
  }
  applyModeState();

  // Stage 2 (background non-blocking stream): load adds + 9 hero models progressively without blocking first frame!
  const bgAddFiles = [...new Set(Object.values(cfg.models).map(m => m.file))].filter(f => !parsedMap.has(f));
  const bgHeroKeys = [...heroKeysUsed];

  let missingModels = false;
  const bgLoads = [
    ...bgAddFiles.map(async (fname) => {
      try {
        await loadGlb(fname);
        if (!disposed) {
          applyModeState();
          onAsyncReady?.();
        }
      } catch (err) {
        missingModels = true;
        if (!signal?.aborted) console.warn('背景小怪模型加载跳过:', fname, err);
      }
    }),
    ...bgHeroKeys.map(async (hKey) => {
      try {
        const gltf = await loadGlb(HERO_DEFS[hKey].file);
        if (disposed) return;
        for (const slot of raiderSlots) {
          if (slot.hKey === hKey) attachHeroActorToSlot(slot, gltf);
        }
        applyModeState();
        onAsyncReady?.();
      } catch (err) {
        missingModels = true;
        if (!signal?.aborted) console.warn('背景英雄模型加载跳过:', hKey, err);
      }
    }),
  ];
  const readyAll = Promise.all(bgLoads);

  // 三维主体全部到齐后才考虑高清细节。全景不请求贴图，也不另起渲染循环。
  let detailReady = false, nextCheck = 0, target = '', timer, request;
  const bitmaps = new Set();
  const refined = new Set();
  const center = new THREE.Vector3();
  readyAll.then(() => {
    detailReady = true;
    if (enabled && !disposed) onAsyncReady?.();
  });

  function nearHero() {
    const net = navigator.connection;
    if (!enabled || disposed || document.hidden || signal?.aborted || engine.G.panels ||
        net?.saveData || /^(slow-2g|2g|3g)$/.test(net?.effectiveType) || !canRefine()) return '';
    const {G} = engine;
    const camera=G.lessonLens || engine.camera;
    const height = renderer.domElement.height;
    const following = G.selected >= 0;
    let best = 0, key = '';
    for (const slot of raiderSlots) {
      if (!slot.actor?.root.visible || (following && slot.playerId !== G.selected)) continue;
      const half = HERO_DEFS[slot.hKey].h * 0.5;
      center.copy(slot.actor.root.position);
      center.y += half;
      center.applyMatrix4(camera.matrixWorldInverse);
      if (center.z >= -camera.near) continue;
      const pixels = height * half * camera.projectionMatrix.elements[5] / -center.z;
      if (pixels < (following ? 96 : 180)) continue;
      center.applyMatrix4(camera.projectionMatrix);
      const margin = pixels / height;
      if (Math.abs(center.x) > 1 + margin * 0.5 || Math.abs(center.y) > 1 + margin * 0.8) continue;
      const score = pixels / (1 + center.x ** 2 + center.y ** 2);
      if (score > best) { best = score; key = slot.hKey; }
    }
    return key;
  }

  function cancelDetail() {
    clearTimeout(timer);
    request?.abort();
    request = null;
    target = '';
  }

  function checkDetail() {
    const key = nearHero();
    if (key === target) return;
    cancelDetail();
    target = key;
    if (!key || refined.has(key)) return;
    timer = setTimeout(async () => {
      if (nearHero() !== key) return cancelDetail();
      const controller = request = new AbortController();
      const active = () => !controller.signal.aborted && nearHero() === key;
      try {
        const {refineHero} = await import('./raider-detail.js?v=1');
        if (!active()) return;
        const gltf = parsedMap.get(HERO_DEFS[key].file);
        await refineHero({key, gltf, renderer, urlFor, active, signal:controller.signal,
          Source:THREE.Source, bitmaps, refresh:onAsyncReady});
        if (active()) refined.add(key);
      } catch (err) {
        // 保留已显示的基础贴图，避免可选请求失败中断战斗或触发整场重载。
        if (!controller.signal.aborted) console.warn('近景贴图未升级', key, err);
      } finally {
        if (request === controller) {
          request = null;
          if (!active()) target = '';
        }
      }
    }, 400);
  }

  const hideDetail = () => { if (document.hidden) cancelDetail(); };
  document.addEventListener('visibilitychange', hideDetail);

  const npcAssignment = new Map();

  function syncBeforeRender(cam) {
    if (!enabled || disposed) return;
    lighting.adjust(cam);

    if (cam.isPerspectiveCamera && (cam.near < 0.9 || cam.far < 600)) {
      cam.near = 1.0;
      cam.far = 680;
      cam.updateProjectionMatrix();
    }

    const simTime = engine.G.time;
    // 只裁跟随镜头与团员之间的近景建筑，脚下地面和远景保持完整。
    reliefEnabled.value = !!engine.G.fx;
    cutDepth.value = engine.G.selected >= 0 && !engine.G.panels ? engine.G.dist : 0;
    if (cfg.wingCutaway) {
      const inWings = B.split && simTime >= B.split[0] && simTime < B.split[1];
      const camInWing = Math.abs(cam.position.x) > 46;
      setCutaway(Boolean(engine.G.panels || inWings || camInWing));
    }

    if (lastSyncedToken === frameToken) return;
    lastSyncedToken = frameToken;
    contacts.mesh.count = 0;

    for (const e of scanned.npcEntries) if (e.shadow) e.shadow.visible = false;
    for (const s of raiderSlots) if (s.shadow) s.shadow.visible = false;
    for (const gl of scanned.ghostLines) if (gl) gl.visible = false;

    const now = performance.now();
    const realDt = engine.G.exportDt || clamp((now - lastPerf) / 1000, 0, 0.05);
    lastPerf = now;
    const simDeltaMs = lastSimTime >= 0 ? Math.abs(simTime - lastSimTime) : 0;
    const simAdvancing = simDeltaMs > 0.5 || (engine.G.mode === 'walk' && engine.G.hero?.speed > 0.01);
    // 跨段定位时完成一次淡入，暂停在命中帧也能直接看到新动作。
    const animDt = simDeltaMs > 240 ? 0.11 : simAdvancing ? realDt : 0;
    const simDtSec = clamp(simDeltaMs * 0.001, 0.001, 0.1);
    lastSimTime = simTime;
    elapsedSec += realDt;
    const yawLerp = 1 - Math.exp(-realDt * 14);

    // --- Sync Bosses & Adds ---
    if (heartObj) heartObj.root.visible = false;
    const activeNpcs = new Set();
    for (let i = 0; i < scanned.npcEntries.length; i++) {
      const vg = scanned.npcEntries[i].group;
      if (vg && vg.visible) {
        if (engine.G.lessonLens && engine.G.lessonShells?.has(i)) setVoxelChildrenVisible(vg,false);
        else activeNpcs.add(i);
      }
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
        setVoxelChildrenVisible(vg, false);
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
        if (!actor) {
          // Still streaming -> keep voxel stand-in visible seamlessly
          setVoxelChildrenVisible(vg, true);
          continue;
        }
        npcAssignment.set(i, actor);
      }
      setVoxelChildrenVisible(vg, false);
      actor.root.visible = true;
      actor.root.position.copy(vg.position);
      contacts.place(vg.position, actor.shadowRadius);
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
      // 读条末尾蓄力，结算后快速落下并回正。改动模型局部姿势，不移动判定中心。
      const isDead = vg.rotation.x < -0.5;
      if (i===0 && engine.G.lessonShells) {
        const cast=engine.G.lessonLens && !isDead && B.casts.find(([a,b,spell,,who])=>
          who===0 && (spell===1298367 || spell===1295905 || spell===1300751) && a<=simTime && simTime<b+420);
        const dt=cast ? simTime-cast[1] : -1000;
        actor.root.rotation.x=dt<0 ? -.074*clamp(1+dt/760,0,1) :
          -.074*Math.max(0,1-dt/90)+.115*Math.sin(Math.PI*dt/420);
      }
      const casterId = i === 0 ? 0 : 30 + i;
      const isCasting = (B.casts || []).some(c => c[0] <= simTime && simTime < c[1] && c[4] === casterId && c[5] !== '点名');
      const hit = swingPhase(casterId, simTime, 440, 910);
      if (isDead || isCasting || hit < 0 || !actor.playAt('Attack', hit, elapsedSec)) {
        actor.setAnim(isDead ? 'Death' : isCasting ? 'Cast' : actor.smoothSpeed > 1.8 ? 'Run' : 'Stand', elapsedSec, isDead);
      }
      actor.setBlocked(!!vg.userData.blocked);
      actor.mixer.update(animDt);
    }

    // --- Sync Iconic WoW Heroes (with seamless progressive swap!) ---
    for (const r of raiderSlots) {
      const vg = r.voxelGroup;
      if (!r.actor) {
        setVoxelChildrenVisible(vg, true);
        continue;
      }
      setVoxelChildrenVisible(vg, false);
      if (!vg || !vg.visible) {
        r.actor.root.visible = false;
        continue;
      }
      r.actor.root.visible = true;
      r.actor.root.position.copy(vg.position);
      r.actor.root.scale.copy(vg.scale);
      contacts.place(vg.position, 1.42 * vg.scale.x);
      const isDead = Math.abs(vg.rotation.z) > 0.7;
      const isHero = engine.G.mode === 'walk' && engine.G.selected === r.playerId;

      if (engine.G.lessonLens && simDeltaMs>240) {
        r.actor.smoothYaw=vg.rotation.y;
        r.actor.smoothSpeed=0;
        r.actor.hasLast=false;
      }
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
          const cast = spellPhase(r.playerId, simTime, 290, 640);
          if (r.role <= 1 || cast < 0 || !r.actor.playAt('Cast', cast, elapsedSec)) {
            r.actor.setAnim(r.role <= 1 ? 'Attack' : 'CastReady', elapsedSec, false, 1.0);
          }
        }
      }
      r.actor.setBlocked(false);
      r.actor.mixer.update(animDt);
    }
    contacts.mesh.instanceMatrix.needsUpdate = true;
  }

  // Wrap BOTH engine.render (完整录像/模拟) and engine.picture (机制教学) so frameToken advances in every mode!
  const origEngineRender = engine.render;
  Object.defineProperty(engine, 'render', {
    value: function (...args) {
      frameToken++;
      return origEngineRender.apply(this, args);
    },
    configurable: true,
    enumerable: true,
  });
  const origEnginePicture = engine.picture;
  if (typeof origEnginePicture === 'function') {
    Object.defineProperty(engine, 'picture', {
      value: function (...args) {
        frameToken++;
        return origEnginePicture.apply(this, args);
      },
      configurable: true,
      enumerable: true,
    });
  }

  const origRendererRender = renderer.render.bind(renderer);
  renderer.render = function (sc, cam) {
    const auto=sc===scene && cam===engine.camera;
    if (auto && !engine.G.panels && engine.G.lessonLens) cam=engine.G.lessonLens;
    if (sc === scene) syncBeforeRender(cam);
    const result = origRendererRender(sc, cam);
    if (detailReady && enabled && auto) {
      const now = performance.now();
      if (now >= nextCheck) {
        nextCheck = now + 125;
        checkDetail();
      }
    }
    return result;
  };

  function dispose() {
    if (disposed) return;
    disposed = true;
    enabled = false;
    cancelDetail();
    document.removeEventListener('visibilitychange', hideDetail);
    renderer.render = origRendererRender;
    lighting.enable(false);
    shots?.dispose();
    contacts.mesh.dispose();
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
    for (const image of bitmaps) image.close();
    bitmaps.clear();
  }

  return {
    get enabled() { return enabled; },
    readyAll,
    get missingModels() { return missingModels; },
    setEnabled(val) {
      enabled = !!val;
      if (!enabled) cancelDetail();
      applyModeState();
    },
    dispose,
  };
}
