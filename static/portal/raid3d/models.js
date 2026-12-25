// OSS 按内容寻址。静态回退也要避开旧版团员网格和场地材质。
const rebuiltModels = new Set(['boss_explorer.glb', 'boss_morzahi.glb', 'add_jawae.glb', 'add_amani.glb']);
const assetVersion = name => rebuiltModels.has(name) ? 'v4' : /^(hero_|arena_).*\.glb$/.test(name) ? 'v3' : 'v2';
const CACHE_NAME = 'wowdaily-raid3d-glb-v2';

// 切换首领时复用解压结果，按内容地址合并请求。
const glbByteCache = new Map();
const glbInFlight = new Map();

export const HERO_DEFS = {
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

export const BOSS_CONFIGS = {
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

export function modelUrl(name, map, base) {
  return map?.[name] || `${base}${name}?v=${assetVersion(name)}`;
}

function validModel(buf) {
  if (buf.byteLength < 12) return false;
  const header = new DataView(buf);
  return header.getUint32(0, true) === 0x46546c67 && header.getUint32(8, true) === buf.byteLength;
}

// 预取只准备字节。邻场不创建 WebGL、解码贴图、加载音频或整场录像。
export async function warmModels(key, map, base, signal, neighbor = false) {
  const cfg = BOSS_CONFIGS[key];
  if (!cfg || signal.aborted) return;
  const fetchFile = (name, priority) => fetchGlbBytes(modelUrl(name, map, base), signal, priority);
  const tasks = [cfg.arena, ...cfg.primaryFiles].map(name => fetchFile(name, neighbor ? 'low' : 'high'));
  if (!neighbor) {
    for (const {file} of Object.values(HERO_DEFS)) tasks.push(fetchFile(file, 'auto'));
  }
  await Promise.allSettled(tasks);
}

async function decodeMaybeGzip(arrayBuffer) {
  const head = new Uint8Array(arrayBuffer, 0, Math.min(2, arrayBuffer.byteLength));
  if (head.length === 2 && head[0] === 31 && head[1] === 139 && typeof DecompressionStream === 'function') {
    const stream = new Blob([arrayBuffer]).stream().pipeThrough(new DecompressionStream('gzip'));
    return await new Response(stream).arrayBuffer();
  }
  return arrayBuffer;
}

export async function fetchGlbBytes(url, signal, priority = 'auto') {
  if (glbByteCache.has(url)) return glbByteCache.get(url);
  const pending = glbInFlight.get(url);
  if (pending && !pending.signal?.aborted) return pending.task;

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
          if (!validModel(buf)) throw new Error('缓存模型无效');
          glbByteCache.set(url, buf);
          return buf;
        }
      } catch {}
    }

    const crossOrigin = /^https?:\/\//i.test(url) && !url.startsWith(location.origin + '/');
    const resp = await fetch(url, { signal, priority, credentials: crossOrigin ? 'omit' : 'same-origin' });
    if (!resp.ok) throw new Error(`模型资源加载失败 (${resp.status})`);
    const raw = await resp.arrayBuffer();
    const buf = await decodeMaybeGzip(raw);
    if (!validModel(buf)) throw new Error('模型内容无效');
    if (cache) {
      try {
        cache.put(url, new Response(raw.slice(0), {
          headers: { 'Content-Type': resp.headers.get('Content-Type') || 'model/gltf-binary' },
        })).catch(() => {});
      } catch {}
    }
    glbByteCache.set(url, buf);
    return buf;
  })();

  glbInFlight.set(url, { task, signal });
  try {
    return await task;
  } finally {
    if (glbInFlight.get(url)?.task === task) glbInFlight.delete(url);
  }
}
