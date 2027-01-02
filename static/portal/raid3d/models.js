// OSS 按内容寻址。静态回退也要避开旧版团员网格和场地材质。
const rebuiltModels = new Set(['boss_explorer.glb', 'boss_morzahi.glb', 'add_jawae.glb', 'add_amani.glb']);
const assetVersion = name => rebuiltModels.has(name) ? 'v4' : /^(hero_|arena_).*\.glb$/.test(name) ? 'v3' : 'v2';
const CACHE_NAME = 'wowdaily-raid3d-glb-v2';

// 切换首领时复用解压结果，按内容地址合并请求。
const glbByteCache = new Map();
const glbInFlight = new Map();
const OSS_RACE_MS = 4000;
const OSS_BYPASS_MS = 120000;
let ossFailures = 0;
let ossBypassUntil = 0;

export function resetModelSourceState() {
  ossFailures = 0;
  ossBypassUntil = 0;
}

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
    bossModel: 'boss',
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
    bossModel: 'blood',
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
    bossModel: 'vashnik',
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
    bossModel: 'nema',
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
    bossModel: 'sszorak',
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
    bossModel: 'vexhul',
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
    bossModel: 'zuljan',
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
    bossModel: 'ulatek',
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
  // === 12.2 第三赛季：世界之核 (2902-2909) & 齿轮堡 (2910) ===
  2902: {
    arena: 'arena_2902.glb',
    haze: 0x4b6a82, stone: 0xc7def0,
    rimColor: 0xffcf60,
    pool: [0x12324c, 0x3ec8e8],
    primaryFiles: ['boss_azhemoth.glb'],
    bossModel: 'azhemoth',
    models: {
      azhemoth: { file: 'boss_azhemoth.glb',       h: 11.5, sink: 0.12 },
      unbound:  { file: 'add_unbound_azerite.glb', h: 5.8,  sink: 0.08 },
      shard:    { file: 'add_shardling.glb',       h: 3.1,  sink: 0.05 },
      geode:    { file: 'add_geode.glb',           h: 2.9,  sink: 0.05 },
    },
    byLabel: { '艾泽巨兽': 'azhemoth', '不羁': 'unbound', '裂片': 'shard', '爆裂晶簇': 'geode' },
    byNpcId: { 271466: 'azhemoth', 271787: 'unbound', 273091: 'shard', 271477: 'geode', 278925: 'geode' },
    defaultAdd: 'shard',
  },
  2903: {
    arena: 'arena_2903.glb',
    haze: 0x5d4c78, stone: 0xd6cceb,
    rimColor: 0xc07cff,
    abyssColor: 0x120b24,
    primaryFiles: ['boss_kethrezar.glb'],
    bossModel: 'kethrezar',
    models: {
      kethrezar: { file: 'boss_kethrezar.glb', h: 13.0, sink: 0.15 },
    },
    byLabel: { '凯瑟雷扎尔': 'kethrezar' },
    byNpcId: { 266276: 'kethrezar' },
    defaultAdd: 'kethrezar',
  },
  2904: {
    arena: 'arena_2904.glb',
    haze: 0x7a5c44, stone: 0xe8d5bf,
    rimColor: 0xff9447,
    pool: [0x521808, 0xff7824],
    primaryFiles: ['boss_eccutus.glb'],
    bossModel: 'eccutus',
    models: {
      eccutus: { file: 'boss_eccutus.glb', h: 12.2, sink: 0.12 },
    },
    byLabel: { '熔炉守望者埃库图斯': 'eccutus' },
    byNpcId: { 266404: 'eccutus' },
    defaultAdd: 'eccutus',
  },
  2905: {
    arena: 'arena_2905.glb',
    haze: 0x466680, stone: 0xd0e2f0,
    rimColor: 0x62d9ff,
    abyssColor: 0x0c1b2a,
    primaryFiles: ['boss_vixilath.glb'],
    bossModel: 'vixilath',
    cannonFile: 'prop_titan_cannon.glb',
    models: {
      vixilath: { file: 'boss_vixilath.glb',     h: 9.8,  sink: 0.14 },
      horror:   { file: 'add_winged_horror.glb', h: 4.8,  sink: 0.08 },
      burrower: { file: 'add_burrower.glb',      h: 3.9,  sink: 0.08 },
      oracle:   { file: 'boss_oracle.glb',       h: 6.5,  sink: 0.08 },
      arator:   { file: 'hero_arator.glb',       h: 2.6,  sink: 0.02 },
    },
    byLabel: { '维希拉斯': 'vixilath', '飞翼恐魔': 'horror', '钻地者': 'burrower', '神谕者': 'oracle', '阿拉托尔': 'arator' },
    byNpcId: { 266400: 'vixilath', 270849: 'horror', 270850: 'burrower', 274608: 'oracle', 274614: 'arator' },
    defaultAdd: 'burrower',
  },
  2906: {
    arena: 'arena_2906.glb',
    haze: 0x766c80, stone: 0xece4f0,
    rimColor: 0xffe082,
    abyssColor: 0x181326,
    primaryFiles: ['boss_oracle.glb'],
    bossModel: 'oracle',
    models: {
      oracle:      { file: 'boss_oracle.glb',     h: 10.6, sink: 0.1 },
      turalyon:    { file: 'hero_turalyon.glb',   h: 2.8,  sink: 0.02 },
      arator:      { file: 'hero_arator.glb',     h: 2.7,  sink: 0.02 },
      warrior:     { file: 'add_lightforged.glb', h: 3.4,  sink: 0.05 },
      battlemage:  { file: 'hero_khadgar.glb',    h: 2.7,  sink: 0.02, tint: 0xffd27a, tintI: 0.1 },
      shadowfiend: { file: 'add_shadowfiend.glb', h: 3.6,  sink: 0.05 },
      solitude:    { file: 'add_shadowfiend.glb', h: 4.8,  sink: 0.05, tint: 0x8c42ff, tintI: 0.22 },
    },
    byLabel: {
      '神谕者': 'oracle', '图拉扬': 'turalyon', '阿拉托尔': 'arator',
      '战士': 'warrior', '战斗法师': 'battlemage', '影魔': 'shadowfiend', '孤独化身': 'solitude',
    },
    byNpcId: {
      274608: 'oracle', 274611: 'turalyon', 274613: 'turalyon', 274614: 'arator',
      274665: 'warrior', 274620: 'battlemage', 277657: 'shadowfiend', 275204: 'solitude',
    },
    defaultAdd: 'shadowfiend',
  },
  2907: {
    arena: 'arena_2907.glb',
    haze: 0x446d75, stone: 0xcbe8e8,
    rimColor: 0x5ef9ba,
    pool: [0x0d2d38, 0x3ed4c8],
    primaryFiles: ['boss_gemellus.glb'],
    bossModel: 'gemellus',
    models: {
      gemellus: { file: 'boss_gemellus.glb', h: 12.5, sink: 0.12 },
      large:    { file: 'add_gemellus.glb',  h: 5.5,  sink: 0.08 },
      split:    { file: 'add_gemellus.glb',  h: 4.8,  sink: 0.08, tint: 0xa378ff, tintI: 0.16 },
      small:    { file: 'add_gemellus.glb',  h: 2.6,  sink: 0.04 },
    },
    byLabel: { '至尊吉美尔鲁斯': 'gemellus', '大型': 'large', '分体': 'split', '小型': 'small' },
    byNpcId: { 266913: 'gemellus', 275579: 'large', 276021: 'split', 275580: 'small' },
    defaultAdd: 'large',
  },
  2908: {
    arena: 'arena_2908.glb',
    haze: 0x54597c, stone: 0xdcd9ec,
    rimColor: 0xffb85c,
    pool: [0x141a38, 0x4b74d9],
    primaryFiles: ['boss_archaedas.glb'],
    bossModel: 'archaedas',
    models: {
      archaedas:   { file: 'boss_archaedas.glb',       h: 13.5, sink: 0.12 },
      warder:      { file: 'add_worldcore_warder.glb', h: 5.2,  sink: 0.06 },
      manager:     { file: 'add_worldcore_warder.glb', h: 4.0,  sink: 0.06, tint: 0x68d4ff, tintI: 0.14 },
      containment: { file: 'add_containment.glb',      h: 3.8,  sink: 0.04 },
      eclipse:     { file: 'add_dark_eclipse.glb',     h: 5.6,  sink: 0.08 },
    },
    byLabel: {
      '阿扎达斯的回响': 'archaedas', '守卫': 'warder', '管理者': 'manager',
      '封锁装置': 'containment', '组件': 'containment', '黑暗之蚀': 'eclipse',
    },
    byNpcId: {
      272770: 'archaedas', 275377: 'warder', 275381: 'warder', 279109: 'manager',
      276012: 'containment', 277002: 'eclipse',
    },
    defaultAdd: 'warder',
  },
  2909: {
    arena: 'arena_2909.glb',
    haze: 0x4e3769, stone: 0xc7b5de,
    floorInlay: { tile: 1, stone: 8, scale: 22.0, tint: 0x9b86c4, lo: 0.05, hi: 0.22 },
    rimColor: 0xd378ff,
    pool: [0x140826, 0x6f2ca8],
    primaryFiles: ['boss_xalatath.glb', 'add_shadowfiend.glb'],
    bossModel: 'xalatath',
    models: {
      xalatath:    { file: 'boss_xalatath.glb',        h: 9.2, sink: 0.08 },
      shadowfiend: { file: 'add_shadowfiend.glb',      h: 3.6, sink: 0.05 },
      march:       { file: 'add_shadowfiend.glb',      h: 3.4, sink: 0.05, tint: 0x9c4aff, tintI: 0.18 },
      eye:         { file: 'add_void_eye.glb',         h: 3.8, sink: 0.05 },
      memory:      { file: 'add_distorted_memory.glb', h: 3.5, sink: 0.05 },
      conduit:     { file: 'add_void_conduit.glb',     h: 4.8, sink: 0.05 },
    },
    byLabel: {
      '萨拉塔斯': 'xalatath', '影魔': 'shadowfiend', '进军': 'march',
      '之眸': 'eye', '回忆': 'memory', '导能器': 'conduit',
    },
    defaultAdd: 'shadowfiend',
  },
  2910: {
    arena: 'arena_2910.glb',
    haze: 0x725652, stone: 0xdcc8c2,
    floorInlay: { tile: 6, stone: 1, scale: 16.0, tint: 0xa4948c, lo: 0.04, hi: 0.16 },
    rimColor: 0xff8b5a,
    pool: [0x2b1218, 0xd45238],
    primaryFiles: ['boss_noctinaxx.glb'],
    bossModel: 'noctinaxx',
    models: {
      noctinaxx: { file: 'boss_noctinaxx.glb',       h: 13.8, sink: 0.2 },
      crystal:   { file: 'add_azerite_crystal.glb',  h: 3.4,  sink: 0.04 },
      golem:     { file: 'add_azerite_golem.glb',    h: 5.8,  sink: 0.08 },
    },
    byLabel: { '诺克提纳克斯': 'noctinaxx', '水晶': 'crystal', '魔像': 'golem' },
    byNpcId: { 265255: 'noctinaxx', 265256: 'crystal', 268245: 'golem' },
    defaultAdd: 'crystal',
  },
};

// 正式服独立单王团本（3379 潮缚石窟 / 3513 基希克斯破封）沙盘专用实景配置：
// 与 BOSS_CONFIGS 隔离，确保日志回放 combat_replay_3d.js 继续使用各自专属雕刻地形。
export const SANDBOX_BOSS_CONFIGS = {
  3379: {
    arena: 'arena_71.glb',
    haze: 0x3b6e8c, stone: 0xbde8ff,
    rimColor: 0x38d8ff,
    pool: [0x0c3452, 0x38bdf8],
    primaryFiles: ['boss_ulatek.glb'],
    bossModel: 'nimresa',
    models: {
      nimresa: { file: 'boss_ulatek.glb',    h: 15.8, sink: 1.6, tint: 0x38bdf8, tintI: 0.22 },
      tideadd: { file: 'add_spawn_vex.glb',  h: 4.4,  sink: 0.05, tint: 0x67e8f9, tintI: 0.18 },
      orb:     { file: 'add_geode.glb',      h: 2.6,  sink: 0.04, tint: 0x7dd3fc, tintI: 0.24 },
    },
    byLabel: { '尼姆瑞莎': 'nimresa', '潮汐': 'tideadd', '水泡': 'tideadd', '冰霜': 'orb' },
    defaultAdd: 'tideadd',
  },
  3513: {
    arena: 'arena_2903.glb',
    haze: 0x4b3b6e, stone: 0xd0c4f0,
    rimColor: 0xb57cff,
    abyssColor: 0x100822,
    primaryFiles: ['boss_sszorak.glb'],
    bossModel: 'kithix',
    models: {
      kithix:   { file: 'boss_sszorak.glb',       h: 14.5, sink: 0.15, tint: 0x8b5cf6, tintI: 0.22 },
      aqir:     { file: 'add_winged_horror.glb',  h: 4.6,  sink: 0.05, tint: 0xa78bfa, tintI: 0.16 },
      fiend:    { file: 'add_shadowfiend.glb',    h: 3.8,  sink: 0.05, tint: 0xc084fc, tintI: 0.18 },
      tentacle: { file: 'add_void_eye.glb',       h: 4.2,  sink: 0.05, tint: 0x9333ea, tintI: 0.2 },
    },
    byLabel: { '基希克斯': 'kithix', '亚基': 'aqir', '甲虫': 'fiend', '触须': 'tentacle' },
    defaultAdd: 'aqir',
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
  if (!cfg || signal?.aborted) return;
  const fetchFile = (name, priority) => fetchModelBytes(name, map, base, signal, priority);
  const tasks = [cfg.arena, ...cfg.primaryFiles].map(name => fetchFile(name, neighbor ? 'low' : 'high'));
  if (!neighbor) {
    for (const {file} of Object.values(HERO_DEFS)) tasks.push(fetchFile(file, 'auto'));
  }
  await Promise.allSettled(tasks);
}

// OSS 节点间歇卡死时在超时窗内自动竞速回退到同源静态 GLB，连续超时则短期熔断。
export async function fetchModelBytes(name, map, base, signal, priority = 'auto', { raceMs = OSS_RACE_MS } = {}) {
  const primary = modelUrl(name, map, base);
  const local = modelUrl(name, null, base);
  if (glbByteCache.has(primary)) return glbByteCache.get(primary);
  if (glbByteCache.has(local)) return glbByteCache.get(local);
  if (primary === local || Date.now() < ossBypassUntil) {
    return fetchGlbBytes(local, signal, priority);
  }
  const transfer = new AbortController();
  const stop = () => transfer.abort();
  signal?.addEventListener('abort', stop, { once: true });
  let timer, triggerFallback;
  const fallbackDue = new Promise(resolve => { triggerFallback = resolve; });
  try {
    timer = setTimeout(triggerFallback, raceMs);
    const ossTask = fetchGlbBytes(primary, transfer.signal, priority).then(bytes => {
      ossFailures = 0;
      ossBypassUntil = 0;
      return bytes;
    }).catch(err => {
      triggerFallback();
      throw err;
    });
    const localTask = fallbackDue.then(() => {
      signal?.throwIfAborted();
      return fetchGlbBytes(local, transfer.signal, priority).then(bytes => {
        if (++ossFailures >= 2) ossBypassUntil = Date.now() + OSS_BYPASS_MS;
        return bytes;
      });
    });
    return await Promise.any([ossTask, localTask]);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', stop);
    stop();
  }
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
