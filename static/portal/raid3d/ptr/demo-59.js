// 59 万毒邪祟者瓦什尼克（烈毒之渊 3 号）独立机制沙盘（英雄 12 章 / 史诗 12 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_59 = {
  5901: ['滴毒之牙', '#84cc16'],
  5902: ['瘟疫泡沫 · 十字毒浪', '#22c55e'],
  5903: ['痛饮 · 活体毒液', '#10b981'],
  5904: ['恶性催化剂', '#a855f7'],
  5905: ['爆炸感染 / 冥河感染', '#f97316'],
  5906: ['燃烧领域', '#ef4444'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    return ['fountain', 'fang', 'foam', 'drink', 'catalyst', 'infect', 'intercept', 'fountain', 'drink', 'catalyst', 'stack', 'finish'][slot] || 'finish';
  }
  return ['fang', 'foam', 'burning', 'catalyst', 'infect', 'totem', 'intercept', 'totem', 'drink', 'catalyst', 'drink', 'finish'][slot] || 'finish';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  // 四角毒液喷泉常驻定位
  [[-24, -18], [24, -18], [-24, 18], [24, 18]].forEach(([fx, fz]) => {
    ctx.demoProps.push({ a: S, b: S + 12000, x: fx, z: fz, r: 3.0, h: 4.5, kind: 'crystal', color: 0x22c55e });
  });

  if (kind === 'fang') {
    placeStatic(0, 0, -6, 94);
    setUnit(1, [[0, 0, 5, 96], [4200, 0, 5, 62], [7200, -10, 8, 76], [12000, -10, 8, 92]]);
    setUnit(2, [[0, 10, 8, 100], [5200, 10, 8, 100], [7200, 0, 5, 94], [12000, 0, 5, 88]]);
    placeGroup([
      [3, -7, -10, 98], [4, 7, -10, 98], [5, -14, -14, 98], [6, 14, -14, 98],
      [7, -10, -18, 98], [8, 10, -18, 98], [9, -4, -18, 98], [10, 4, -18, 98],
      [11, -8, -14, 98], [12, 8, -14, 98],
    ]);
    ctx.casts.push([S + 1600, S + 4400, 5901, 1, 0, '', '瓦什尼克']);
    ctx.demoCones.push({ a: S + 1600, impact: S + 4200, end: S + 5200, x: 0, z: -6, dirX: 0, dirZ: 1, length: 16, arc: 0.9, color: 0x84cc16 });
    ctx.labels3d.push({ a: S + 1400, b: S + 6000, uid: 1, text: '咬击前开减伤 · 持续流血换坦', color: '#84cc16' });
    ctx.labels3d.push({ a: S + 6200, b: S + 11400, uid: 2, text: '副坦接下一口 · 治疗兼顾旧坦', color: '#5ef9d8' });
  } else if (kind === 'foam' || kind === 'totem') {
    placeStatic(0, 0, -6, 84);
    placeGroup([[1, 0, 4, 96], [2, 6, 4, 96], [3, -6, -2, 96], [4, 6, -2, 96],
      [7, -8, 12, 96], [8, 8, 12, 96], [9, -3, 14, 96], [10, 3, 14, 96], [11, -5, 9, 96], [12, 5, 9, 96]]);
    // 点名 5/6 号各走左右空地放泡沫，结算后四向十字毒浪喷出，队友均站在 45° 空隙安全区
    setUnit(5, [[0, -10, 6, 96], [4200, -18, 6, 92], [6800, -14, 12, 94], [12000, -12, 10, 96]]);
    setUnit(6, [[0, 10, 6, 96], [4200, 18, 6, 92], [6800, 14, 12, 94], [12000, 12, 10, 96]]);
    ctx.casts.push([S + 1200, S + 5200, 5902, 5, 0, '', '瓦什尼克']);
    ctx.demoZones.push({ a: S + 1200, b: S + 5200, x: -18, z: 6, r: 4.0, kind: 'danger', color: 0x22c55e });
    ctx.demoZones.push({ a: S + 1200, b: S + 5200, x: 18, z: 6, r: 4.0, kind: 'danger', color: 0x22c55e });
    // 十字毒浪射向四方（史诗图腾模式穿过放置好的图腾将其清除）
    ctx.demoBeams.push({ a: S + 5200, fireStart: S + 5300, fireEnd: S + 9200, x0: -18, z0: 6, x1: -18, z1: -12, width: 1.8, color: 0x4ade80 });
    ctx.demoBeams.push({ a: S + 5200, fireStart: S + 5300, fireEnd: S + 9200, x0: -18, z0: 6, x1: -32, z1: 6, width: 1.8, color: 0x4ade80 });
    ctx.demoBeams.push({ a: S + 5200, fireStart: S + 5300, fireEnd: S + 9200, x0: 18, z0: 6, x1: 18, z1: -12, width: 1.8, color: 0x4ade80 });
    ctx.demoBeams.push({ a: S + 5200, fireStart: S + 5300, fireEnd: S + 9200, x0: 18, z0: 6, x1: 32, z1: 6, width: 1.8, color: 0x4ade80 });
    if (kind === 'totem') {
      ctx.demoProps.push({ a: S + 200, b: S + 6800, x: -18, z: -6, r: 2.2, kind: 'matrix', color: 0xfbbf24, shatteredAt: S + 6400 });
      ctx.demoProps.push({ a: S + 200, b: S + 6800, x: 18, z: -6, r: 2.2, kind: 'matrix', color: 0xfbbf24, shatteredAt: S + 6400 });
    }
    ctx.labels3d.push({ a: S + 1200, b: S + 10600, uid: 5, text: kind === 'totem' ? '调角度让毒浪扫穿图腾清除' : '分侧外放泡沫 · 十字毒浪留空隙', color: '#4ade80' });
  } else if (kind === 'burning') {
    placeStatic(0, -10, -8, 78);
    placeStatic(1, -10, 2, 94);
    placeStatic(2, 10, 4, 92);
    placeGroup([[3, 8, 8, 96], [4, 14, 6, 96], [5, 2, 14, 96], [6, 10, 16, 96], [7, 16, 14, 96], [8, -2, 16, 96], [9, 6, 18, 96], [10, 14, 18, 96], [11, 2, 10, 96], [12, 8, 12, 96]]);
    // 2 只火怪被控制在外围，副坦单独拉 1 只到 (12, 2) 逐个集火击杀防连续爆炸
    ctx.demoProps.push({ a: S + 400, b: S + 9600, x: 12, z: 2, r: 2.4, kind: 'add', color: 0xf97316, shatteredAt: S + 9200 });
    ctx.demoProps.push({ a: S + 400, b: S + 11800, x: 24, z: -4, r: 2.2, kind: 'add', color: 0xfb923c });
    ctx.demoProps.push({ a: S + 400, b: S + 11800, x: 24, z: 12, r: 2.2, kind: 'add', color: 0xfb923c });
    ctx.casts.push([S + 1600, S + 9000, 5906, 2, 0, '', '燃烧魔怪']);
    ctx.labels3d.push({ a: S + 1000, b: S + 10600, pos: [12, 4.4, 2], text: '单拉一只逐个击杀 · 禁齐杀连爆', color: '#fb923c' });
    ctx.labels3d.push({ a: S + 1400, b: S + 11200, pos: [24, 4.2, 4], text: '其余火怪先控住错开处理', color: '#fbbf24' });
  } else if (kind === 'fountain' || kind === 'drink') {
    // 主坦把首领带向北侧两座喷泉之间 (0, -14)，两股毒液连线激活，输出在喷泉前拦截活体毒液
    setUnit(0, [[0, 0, -4, 72], [3800, 0, -14, 70], [12000, 0, -14, 66]]);
    setUnit(1, [[0, 0, 5, 94], [3800, 0, -5, 92], [12000, 0, -5, 92]]);
    placeGroup([[2, 6, -4, 94], [3, -12, -14, 96], [4, 12, -14, 96], [5, -18, -10, 96], [6, 18, -10, 96],
      [7, -14, 4, 96], [8, 14, 4, 96], [9, -6, 10, 96], [10, 6, 10, 96], [11, -8, 2, 96], [12, 8, 2, 96]]);
    ctx.casts.push([S + 3200, S + 9800, 5903, 0, 0, '', '瓦什尼克']);
    ctx.demoLines.push({ a: S + 3400, b: S + 10600, p0: { x: -24, z: -18 }, p1: { x: 0, z: -14 }, color: 0x22c55e, width: 1.5 });
    ctx.demoLines.push({ a: S + 3400, b: S + 10600, p0: { x: 24, z: -18 }, p1: { x: 0, z: -14 }, color: 0x22c55e, width: 1.5 });
    ctx.demoProps.push({ a: S + 4400, b: S + 10600, x: -22, z: -16, xEnd: -13, zEnd: -14, r: 2.1, kind: 'add', color: 0x4ade80, shatteredAt: S + 10200 });
    ctx.demoProps.push({ a: S + 4400, b: S + 10600, x: 22, z: -16, xEnd: 13, zEnd: -14, r: 2.1, kind: 'add', color: 0x4ade80, shatteredAt: S + 10200 });
    ctx.labels3d.push({ a: S + 1600, b: S + 11200, pos: [0, 5.2, -14], text: '痛饮连最近两座喷泉 · 提前拦截活体毒液', color: '#4ade80' });
  } else if (kind === 'catalyst' || kind === 'intercept') {
    placeStatic(0, 0, -6, 56);
    placeGroup([[1, 0, 4, 94], [2, 6, 4, 94], [11, -5, 8, 96], [12, 5, 8, 96]]);
    // 输出分头拦截从外围爬向中央首领的 4 只活体毒液，优先打掉离中场最近的目标
    [[3, -10, -4], [4, 10, -4], [5, -18, 2], [6, 18, 2], [7, -14, 14], [8, 14, 14], [9, -6, 16], [10, 6, 16]].forEach(([u, x, z]) => placeStatic(u, x, z, 96));
    ctx.casts.push([S + 1400, S + 7600, 5904, 0, 0, '', '瓦什尼克']);
    ctx.demoProps.push({ a: S + 1200, b: S + 8400, x: -22, z: -6, xEnd: -11, zEnd: -5, r: 2.2, kind: 'add', color: 0xa855f7, shatteredAt: S + 8000 });
    ctx.demoProps.push({ a: S + 1200, b: S + 8800, x: 22, z: -6, xEnd: 11, zEnd: -5, r: 2.2, kind: 'add', color: 0xa855f7, shatteredAt: S + 8400 });
    ctx.demoProps.push({ a: S + 1800, b: S + 9600, x: -20, z: 14, xEnd: -13, zEnd: 11, r: 2.0, kind: 'add', color: 0x4ade80, shatteredAt: S + 9200 });
    ctx.demoProps.push({ a: S + 1800, b: S + 9600, x: 20, z: 14, xEnd: 13, zEnd: 11, r: 2.0, kind: 'add', color: 0x4ade80, shatteredAt: S + 9200 });
    ctx.labels3d.push({ a: S + 1200, b: S + 10800, pos: [-12, 4.2, -5], text: '优先拦击离中场最近的毒液 · 禁爬入炸团', color: '#c084fc' });
  } else if (kind === 'infect') {
    placeStatic(0, 0, -8, 48);
    placeGroup([[1, 0, 2, 94], [2, 6, 2, 94], [3, -6, 0, 94], [4, 6, -2, 94], [9, -4, 14, 94], [10, 4, 14, 94], [11, -10, 10, 98], [12, 10, 10, 98]]);
    // 5/7 中暗影感染留在左侧治疗圈内刷穿吸收盾；6/8 中火焰感染分散到右侧空地等待错峰逐个驱散
    setUnit(5, [[0, -10, 12, 74], [5600, -10, 12, 86], [12000, -10, 12, 96]]);
    setUnit(7, [[0, -14, 16, 74], [5600, -14, 16, 86], [12000, -14, 16, 96]]);
    setUnit(6, [[0, 8, 12, 92], [3800, 18, 8, 86], [7200, 18, 8, 76], [12000, 12, 12, 94]]);
    setUnit(8, [[0, 10, 16, 92], [3800, 20, 18, 86], [9600, 20, 18, 76], [12000, 12, 16, 94]]);
    ctx.casts.push([S + 1400, S + 7600, 5905, 5, 0, '', '瓦什尼克']);
    ctx.demoZones.push({ a: S + 1200, b: S + 9200, x: -12, z: 14, r: 5.5, kind: 'arcane', color: 0xa855f7 });
    ctx.demoZones.push({ a: S + 3400, b: S + 7600, x: 18, z: 8, r: 5.0, kind: 'fissure', color: 0xf97316 });
    ctx.demoZones.push({ a: S + 6800, b: S + 10600, x: 20, z: 18, r: 5.0, kind: 'fissure', color: 0xf97316 });
    ctx.labels3d.push({ a: S + 1200, b: S + 10800, uid: 5, text: '暗影感染 · 集中刷穿治疗吸收', color: '#c084fc' });
    ctx.labels3d.push({ a: S + 2000, b: S + 11200, uid: 6, text: '火焰感染 · 分散逐个驱散防连炸', color: '#fb923c' });
  } else {
    placeStatic(0, 0, -6, 16);
    placeGroup([
      [1, 0, 4, 90], [2, 6, 4, 92], [3, -6, 2, 92], [4, 6, 0, 92],
      [5, -10, 10, 92], [6, 10, 10, 92], [7, -6, 14, 92], [8, 6, 14, 92],
      [9, -2, 15, 92], [10, 2, 15, 92], [11, -4, 9, 94], [12, 4, 9, 94],
    ]);
    ctx.demoZones.push({ a: S + 1000, b: S + 11400, x: 0, z: 10, r: 10, kind: 'soak', color: 0x22c55e });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 4.2, 10], text: '补清近身毒液 · 靠拢治疗稳血斩杀', color: '#5ef9d8' });
  }

  return ctx;
}

export function build59DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 59,
    name: '万毒邪祟者瓦什尼克',
    isMythic,
    slotCount: 12,
    makeSlot: makeSlotConfig,
    book: BOOK_59,
    mapRadius: 46,
    colors: [0x6cf286, 0xf97316],
  });
}

export function compute59DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 1.8, z: 2, yaw: -0.20 + 0.40 * f, pitch: 0.78, dist: 58 };
}
