// 50 陵寝哨兵（烈毒之渊 2 号）独立机制沙盘（英雄 14 章 / 史诗 11 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_50 = {
  5001: ['强化猛击 · 鲜血注射', '#ef4444'],
  5002: ['剧毒水滴', '#22c55e'],
  5003: ['不稳定的瘴气', '#f43f5e'],
  5004: ['变幻的原型毒液', '#a855f7'],
  5005: ['螺旋毒素 · 强酸静滞', '#4ade80'],
  5006: ['凋零之血 · 分组驱散', '#38bdf8'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    // H 14 章: 0猛击 1水滴 2瘴气 3血池 4驱散 5对球 6静滞确认 7换边 8错配减伤 9换边分区 10二轮准备 11二轮对球 12二换边 13终场
    return ['tanks', 'drops', 'soak', 'pool', 'dispel', 'pair31', 'pair22', 'swap', 'mismatch', 'drops', 'prep', 'pair31', 'swap', 'finish'][slot] || 'finish';
  }
  // M 11 章: 0猛击 1水滴 2瘴气 3原型毒液 4对球31 5对球22 6注射换边 7换边归位 8再次靠拢 9二轮静滞 10终场分散
  return ['tanks', 'drops', 'soak', 'proto', 'pair31', 'pair22', 'swap', 'drops', 'prep', 'pair31', 'finish'][slot] || 'finish';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  if (kind === 'tanks') {
    placeStatic(0, -14, -6, 96);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -6, r: 3.4, kind: 'add', color: 0x4ade80 });
    placeGroup([
      [1, -14, 4, 92], [2, 14, 4, 92], [3, -10, -2, 98], [4, 10, -2, 98],
      [5, -18, 12, 98], [6, -10, 14, 98], [7, 10, 14, 98], [8, 18, 12, 98],
      [9, -14, 18, 98], [10, 14, 18, 98], [11, -12, 10, 98], [12, 12, 10, 98],
    ]);
    ctx.casts.push([S + 1600, S + 6600, 5001, 1, 0, '', '鲜血哨兵']);
    ctx.labels3d.push({ a: S + 1200, b: S + 11400, uid: 1, text: '左坦接猛击 · 治疗双侧兼顾', color: '#f87171' });
    ctx.labels3d.push({ a: S + 1200, b: S + 11400, uid: 2, text: '右坦接注射 · 严禁单坦双扛', color: '#4ade80' });
  } else if (kind === 'drops') {
    placeStatic(0, -14, -6, 88);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -6, r: 3.4, kind: 'add', color: 0x4ade80 });
    placeGroup([[1, -14, 4, 94], [2, 14, 4, 94], [3, -10, -2, 96], [4, 10, -2, 96], [11, -10, 10, 96], [12, 10, 10, 96]]);
    // 6 名远程各管一片，主动上前精准踩掉 6 颗剧毒水滴（每人一颗绝不贪多）
    const drops = [[5, -20, 12, -22, 6], [6, -12, 16, -14, 14], [7, -4, 18, -4, 12],
      [8, 4, 18, 4, 12], [9, 12, 16, 14, 14], [10, 20, 12, 22, 6]];
    drops.forEach(([u, sx, sz, dx, dz]) => {
      setUnit(u, [[0, sx, sz, 98], [4600, dx, dz, 84], [8600, sx, sz, 94], [12000, sx, sz, 96]]);
      ctx.demoZones.push({ a: S + 1000, b: S + 5000, x: dx, z: dz, r: 2.8, kind: 'soak', color: 0x22c55e });
    });
    ctx.casts.push([S + 1000, S + 4800, 5002, 0, 0, '', '毒息哨兵']);
    ctx.labels3d.push({ a: S + 1200, b: S + 9800, uid: 5, text: '各管一片踩剧毒水滴 · 勿一人全包', color: '#4ade80' });
  } else if (kind === 'soak' || kind === 'pool') {
    placeStatic(0, -14, -6, 82);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -6, r: 3.4, kind: 'add', color: 0x4ade80 });
    placeGroup([[1, -14, 4, 94], [2, 14, 4, 94], [4, 10, -2, 96], [9, 12, 14, 96], [10, 18, 12, 96], [12, 12, 10, 96]]);
    // 左侧分摊组 3/5/6/7/8/11 先聚拢进 5 号红圈 (-12, 12) 分摊，结算生成血池后立刻向外沿撤出
    [[3, -10, 2, -12, 9, -6, 6], [5, -12, 12, -12, 12, -18, 16], [6, -18, 14, -14, 12, -22, 12],
     [7, -6, 16, -10, 12, -4, 18], [8, -14, 20, -12, 14, -12, 22], [11, -10, 10, -11, 11, -6, 12]].forEach(([u, sx, sz, ix, iz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3400, ix, iz, 96], [6000, ix, iz, 74], [9000, ex, ez, 90], [12000, ex, ez, 94]]);
    });
    ctx.casts.push([S + 1400, S + 6000, 5003, 5, 0, '', '鲜血哨兵']);
    ctx.demoZones.push({ a: S + 1400, b: S + 6000, x: -12, z: 12, r: 6.5, kind: 'soak', color: 0xf43f5e });
    ctx.demoZones.push({ a: S + 6000, b: S + 11800, x: -12, z: 12, r: 6.2, kind: 'fissure', color: 0xbe123c });
    ctx.labels3d.push({ a: S + 1400, b: S + 5900, pos: [-12, 4.2, 12], text: '分摊组齐进红圈 · 抬满团血', color: '#fb7185' });
    ctx.labels3d.push({ a: S + 6100, b: S + 11600, pos: [-12, 4.2, 12], text: '伤害结算立刻撤出血池 · 留站位', color: '#fbbf24' });
  } else if (kind === 'proto' || kind === 'dispel') {
    placeStatic(0, -14, -6, 76);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -6, r: 3.4, kind: 'add', color: 0x4ade80 });
    placeGroup([[1, -14, 4, 94], [2, 14, 4, 94], [3, -10, -2, 96], [4, 10, -2, 96], [7, -18, 16, 96], [8, 18, 16, 96], [9, -12, 20, 96], [10, 12, 20, 96], [11, -10, 10, 98], [12, 10, 10, 98]]);
    if (kind === 'proto') {
      // 史诗原型毒液：5 号与 6 号双双带圈，避开无圈队友向中场 (0, 12) 相撞消毒
      setUnit(5, [[0, -14, 12, 96], [5600, -1, 12, 82], [9600, -10, 14, 94], [12000, -10, 14, 96]]);
      setUnit(6, [[0, 14, 12, 96], [5600, 1, 12, 82], [9600, 10, 14, 94], [12000, 10, 14, 96]]);
      ctx.casts.push([S + 1400, S + 5600, 5004, 5, 0, '', '毒息哨兵']);
      ctx.demoZones.push({ a: S + 1200, b: S + 5800, x: 0, z: 12, r: 4.5, kind: 'soak', color: 0xc084fc });
      ctx.demoLines.push({ a: S + 1200, b: S + 5800, p0: { uid: 5 }, p1: { uid: 6 }, color: 0xc084fc, width: 1.4 });
      ctx.labels3d.push({ a: S + 1200, b: S + 10600, pos: [0, 4.4, 12], text: '双圈点名相撞消毒 · 勿撞无圈队友', color: '#c084fc' });
    } else {
      placeGroup([[5, -14, 14, 78], [6, 14, 14, 78]]);
      ctx.casts.push([S + 1400, S + 6800, 5006, 5, 0, '', '鲜血哨兵']);
      ctx.demoLines.push({ a: S + 2000, b: S + 7600, p0: { uid: 11 }, p1: { uid: 5 }, color: 0x38bdf8, width: 1.3 });
      ctx.demoLines.push({ a: S + 2000, b: S + 7600, p0: { uid: 12 }, p1: { uid: 6 }, color: 0x38bdf8, width: 1.3 });
      ctx.labels3d.push({ a: S + 1400, b: S + 10800, uid: 11, text: '两侧治疗分头驱散凋零之血 · 勿撞驱', color: '#38bdf8' });
    }
  } else if (kind === 'pair31' || kind === 'pair22' || kind === 'mismatch' || kind === 'prep') {
    placeStatic(0, -6, -8, 62);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 6, z: -8, r: 3.4, kind: 'add', color: 0x4ade80 });
    placeGroup([[1, -6, 0, 94], [2, 6, 0, 94], [3, -14, 4, 96], [4, 14, 4, 96], [9, -16, 18, 96], [10, 16, 18, 96], [11, -10, 16, 96], [12, 10, 16, 96]]);
    // 5+6 在左中场 (-6, 10) 配对消球，7+8 在右中场 (6, 10) 配对消球（各凑齐四红四绿）
    setUnit(5, [[0, -14, 10, 96], [4800, -7, 10, 86], [9000, -14, 12, 96], [12000, -14, 12, 96]]);
    setUnit(6, [[0, -1, 14, 96], [4800, -5, 10, 86], [9000, -2, 16, 96], [12000, -2, 16, 96]]);
    setUnit(7, [[0, 14, 10, 96], [5600, 7, 10, 86], [9800, 14, 12, 96], [12000, 14, 12, 96]]);
    setUnit(8, [[0, 1, 14, 96], [5600, 5, 10, 86], [9800, 2, 16, 96], [12000, 2, 16, 96]]);
    ctx.casts.push([S + 1000, S + 6600, 5005, 0, 0, '', '陵寝哨兵']);
    ctx.demoLines.push({ a: S + 1200, b: S + 5200, p0: { uid: 5 }, p1: { uid: 6 }, color: 0x4ade80, width: 1.5 });
    ctx.demoLines.push({ a: S + 1800, b: S + 6000, p0: { uid: 7 }, p1: { uid: 8 }, color: 0x38bdf8, width: 1.5 });
    ctx.demoWaves.push({ a: S + 4900, b: S + 6200, x: -6, z: 10, r0: 1.5, r1: 8, color: 0x4ade80 });
    ctx.demoWaves.push({ a: S + 5700, b: S + 7000, x: 6, z: 10, r0: 1.5, r1: 8, color: 0x38bdf8 });
    const txt = kind === 'pair22' ? '两绿找两绿 · 确认标记消失再走'
      : kind === 'mismatch' ? '三绿撞三绿会错配爆炸 · 超时立刻开减伤'
        : '三绿找一绿 / 两绿找两绿 · 凑四红四绿消球';
    ctx.labels3d.push({ a: S + 1000, b: S + 11000, pos: [0, 4.4, 10], text: txt, color: kind === 'mismatch' ? '#f87171' : '#5ef9d8' });
  } else if (kind === 'swap') {
    placeStatic(0, -14, -6, 48);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -6, r: 3.4, kind: 'add', color: 0x4ade80 });
    // 双坦左右互换位置（1 号去右接毒息、2 号去左接鲜血），输出随团稳妥换边
    setUnit(1, [[0, -14, 4, 92], [5800, 14, 4, 92], [12000, 14, 4, 90]]);
    setUnit(2, [[0, 14, 4, 92], [5800, -14, 4, 92], [12000, -14, 4, 90]]);
    [[3, -10, 0, 10, 0], [4, 10, 0, -10, 0], [5, -14, 14, 14, 14], [6, 14, 14, -14, 14],
     [7, -8, 16, 8, 16], [8, 8, 16, -8, 16], [9, -16, 10, 16, 10], [10, 16, 10, -16, 10],
     [11, -10, 10, 10, 10], [12, 10, 10, -10, 10]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [6200, ex, ez, 96], [12000, ex, ez, 96]]);
    });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 4.6, 6], text: '消完球再换边 · 双坦互换猛击与注射', color: '#fbbf24' });
  } else {
    placeStatic(0, -12, -6, 14);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 12, z: -6, r: 3.4, kind: 'add', color: 0x4ade80 });
    placeGroup([
      [1, -12, 4, 90], [2, 12, 4, 90], [3, -8, -1, 92], [4, 8, -1, 92],
      [5, -16, 12, 92], [6, -8, 14, 92], [7, 8, 14, 92], [8, 16, 12, 92],
      [9, -12, 18, 92], [10, 12, 18, 92], [11, -8, 10, 94], [12, 8, 10, 94],
    ]);
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 4.2, 8], text: '按分区收尾水滴与圈 · 集中斩杀双哨兵', color: '#5ef9d8' });
  }

  return ctx;
}

export function build50DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 50,
    name: '陵寝哨兵',
    isMythic,
    slotCount: isMythic ? 11 : 14,
    makeSlot: makeSlotConfig,
    book: BOOK_50,
    mapRadius: 46,
    colors: [0x62e8a0, 0xf43f5e],
  });
}

export function compute50DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 1.8, z: 6, yaw: -0.18 + 0.36 * f, pitch: 0.80, dist: 58 };
}
