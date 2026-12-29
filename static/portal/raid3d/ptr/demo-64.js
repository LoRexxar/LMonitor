// 64 迷失的探险者（烈毒之渊 4 号）独立机制沙盘（英雄 12 章 / 史诗 11 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_64 = {
  6401: ['冰封烈焰 · 排断', '#38bdf8'],
  6402: ['闪现新星', '#c084fc'],
  6403: ['旋壳 · 三连弹道', '#f59e0b'],
  6404: ['投掷垃圾 · 分批踩箱', '#fb923c'],
  6405: ['莫尔扎希的命令', '#fde047'],
  6406: ['霜火连射 · 异色相消', '#ef4444'],
  6407: ['巨力重击 · 三连分摊', '#4ade80'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    return ['interrupt', 'blink', 'shell1', 'shell3', 'regroup', 'smash_prep', 'smash3', 'interrupt', 'smash_prep', 'smash3', 'spread', 'finish'][slot] || 'finish';
  }
  return ['interrupt', 'blink', 'shell1', 'trash', 'regroup', 'command', 'frostfire', 'blink', 'frostfire', 'smash_prep', 'smash_line'][slot] || 'smash_line';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  // 三探险者分立三角：主控制位在 (0, -8)，另两位在 (-16, -6) 和 (16, -6)
  ctx.demoProps.push({ a: S, b: S + 12000, x: -16, z: -6, r: 2.5, kind: 'add', color: 0x62d6ff });
  ctx.demoProps.push({ a: S, b: S + 12000, x: 16, z: -6, r: 2.5, kind: 'add', color: 0xd088ff });

  if (kind === 'interrupt' || kind === 'regroup' || kind === 'spread' || kind === 'finish') {
    placeStatic(0, 0, -8, 92 - slot * 6);
    placeGroup([
      [1, 0, 2, 94], [2, -14, 2, 94], [3, -12, -2, 96], [4, 12, -2, 96],
      [5, -16, 12, 96], [6, 16, 12, 96], [7, -8, 14, 96], [8, 8, 14, 96],
      [9, -2, 16, 96], [10, 4, 16, 96], [11, -6, 9, 96], [12, 6, 9, 96],
    ]);
    ctx.casts.push([S + 1600, S + 4400, 6401, 3, 0, '', '迷失的探险者']);
    ctx.demoLines.push({ a: S + 2400, b: S + 5600, p0: { uid: 3 }, p1: { x: -16, z: -6 }, color: 0x38bdf8, width: 1.3 });
    ctx.demoLines.push({ a: S + 2400, b: S + 5600, p0: { uid: 4 }, p1: { x: 16, z: -6 }, color: 0xc084fc, width: 1.3 });
    ctx.labels3d.push({ a: S + 1200, b: S + 11000, pos: [0, 4.4, -8], text: '三目标排好打断链 · 漏断及时驱散', color: '#38bdf8' });
  } else if (kind === 'blink') {
    // 首领闪现至右侧 (18, 6) 释放闪现新星（离落点越近越疼），全团迅速向左外撤 >= 20 码
    setUnit(0, [[0, 0, -8, 86], [4200, 18, 6, 84], [12000, 18, 6, 82]]);
    setUnit(1, [[0, 0, 2, 94], [4800, 4, 4, 86], [9000, 14, 6, 90], [12000, 14, 6, 92]]);
    [[2, -4, 4, -14, 4], [3, 4, 0, -10, 0], [4, 8, 2, -8, 4], [5, 10, 10, -14, 10],
     [6, 14, 12, -10, 14], [7, 6, 14, -12, 16], [8, 12, 16, -8, 18], [9, 2, 18, -16, 16],
     [10, 8, 18, -10, 20], [11, 4, 10, -12, 8], [12, 10, 8, -8, 10]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3800, ex, ez, 96], [12000, ex, ez, 94]]);
    });
    ctx.casts.push([S + 1400, S + 4400, 6402, 0, 0, '', '迷失的探险者']);
    ctx.demoZones.push({ a: S + 1400, b: S + 6800, x: 18, z: 6, r: 12, kind: 'danger', color: 0xc084fc });
    ctx.demoWaves.push({ a: S + 4400, b: S + 7000, x: 18, z: 6, r0: 3, r1: 36, color: 0xc084fc });
    ctx.labels3d.push({ a: S + 1400, b: S + 10800, pos: [18, 4.4, 6], text: '闪现新星 · 距落点越远伤害越低', color: '#c084fc' });
  } else if (kind === 'shell1' || kind === 'shell3') {
    placeStatic(0, 0, -8, 80);
    // 近战 3 号提前站靠右外墙 (16, 2) 引导旋壳，方向锁定后立刻垂直横移 (>= 8 码) 避开三枚龟壳扇面
    setUnit(3, [[0, 12, 2, 98], [3200, 18, 0, 96], [5600, 18, 12, 96], [12000, 14, 14, 96]]);
    placeGroup([
      [1, -4, 0, 96], [2, -10, 2, 96], [4, -6, 6, 96], [5, -14, 10, 96], [6, -8, 14, 96],
      [7, -2, 16, 96], [8, 4, 18, 96], [9, -12, 18, 96], [10, -4, 20, 96], [11, -8, 8, 96], [12, 0, 12, 96],
    ]);
    ctx.casts.push([S + 1400, S + 4800, 6403, 3, 0, '', '迷失的探险者']);
    ctx.demoBeams.push({ a: S + 1400, lockAt: S + 4200, fireStart: S + 5600, fireEnd: S + 10200, x0: 0, z0: -8, x1: 26, z1: 2, width: 2.2, color: 0xf59e0b });
    ctx.demoOrbs.push({ a: S + 5600, b: S + 9600, x0: 0, z0: -8, x1: 26, z1: 2, r: 1.8, color: 0xfbbf24, style: 'azerite' });
    ctx.demoOrbs.push({ a: S + 6000, b: S + 10000, x0: 0, z0: -8, x1: 26, z1: -8, r: 1.8, color: 0xfbbf24, style: 'azerite' });
    ctx.demoOrbs.push({ a: S + 6400, b: S + 10400, x0: 0, z0: -8, x1: 18, z1: -22, r: 1.8, color: 0xfbbf24, style: 'azerite' });
    ctx.labels3d.push({ a: S + 1400, b: S + 5400, uid: 3, text: '靠墙/空地引导旋壳 · 勿瞄人群', color: '#fbbf24' });
    ctx.labels3d.push({ a: S + 5500, b: S + 11400, uid: 3, text: '锁定后横移躲三枚龟壳 · 勿原路折返', color: '#5ef9d8' });
  } else if (kind === 'trash') {
    placeStatic(0, 0, -8, 72);
    placeGroup([[1, 0, 2, 94], [2, -10, 2, 94], [3, -6, 0, 96], [4, 6, 0, 96], [9, -4, 16, 96], [10, 4, 16, 96], [11, -6, 10, 96], [12, 6, 10, 96]]);
    // 4 只垃圾箱先砸地（躲开落点），然后分两批（5/6 先踩 2 个，等流血消完 7/8 再踩后 2 个）
    setUnit(5, [[0, -14, 10, 96], [4600, -14, 10, 96], [6200, -12, 16, 80], [9200, -14, 10, 92], [12000, -14, 10, 96]]);
    setUnit(6, [[0, 14, 10, 96], [4600, 14, 10, 96], [6200, 12, 16, 80], [9200, 14, 10, 92], [12000, 14, 10, 96]]);
    setUnit(7, [[0, -10, 22, 96], [8400, -10, 22, 96], [9600, -6, 20, 82], [12000, -10, 22, 92]]);
    setUnit(8, [[0, 10, 22, 96], [8400, 10, 22, 96], [9600, 6, 20, 82], [12000, 10, 22, 92]]);
    ctx.casts.push([S + 1200, S + 4400, 6404, 0, 0, '', '迷失的探险者']);
    [[-12, 16, 6200], [12, 16, 6200], [-6, 20, 9600], [6, 20, 9600]].forEach(([x, z, clearT]) => {
      ctx.demoZones.push({ a: S + 1400, b: S + 4400, x, z, r: 3.5, kind: 'danger', color: 0xfb923c });
      ctx.demoProps.push({ a: S + 4400, b: S + clearT + 300, x, z, r: 1.9, kind: 'matrix', color: 0xfb923c, shatteredAt: S + clearT });
    });
    ctx.labels3d.push({ a: S + 1400, b: S + 4400, pos: [0, 4.2, 18], text: '箱子砸地先躲开', color: '#fb923c' });
    ctx.labels3d.push({ a: S + 4600, b: S + 11400, pos: [0, 4.2, 18], text: '分两批踩箱 · 等全团流血消完再踩', color: '#5ef9d8' });
  } else if (kind === 'command') {
    placeStatic(0, 0, -8, 62);
    placeGroup([
      [1, 0, 2, 94], [2, 14, 2, 94], [3, 10, -2, 96], [4, 14, -10, 96],
      [5, 6, 12, 96], [6, 14, 12, 96], [7, 2, 16, 96], [8, 10, 16, 96],
      [9, 18, 12, 96], [10, 16, 18, 96], [11, 6, 8, 96], [12, 12, 8, 96],
    ]);
    ctx.casts.push([S + 1400, S + 6800, 6405, 0, 0, '', '莫尔扎希']);
    ctx.demoLines.push({ a: S + 1400, b: S + 11200, p0: { x: 0, z: -8 }, p1: { x: 16, z: -6 }, color: 0xfde047, width: 1.5 });
    ctx.labels3d.push({ a: S + 1400, b: S + 11200, pos: [16, 4.8, -6], text: '认准命令目标转火 · 按序交鱼', color: '#fde047' });
  } else if (kind === 'frostfire') {
    placeStatic(0, 0, -8, 48);
    placeGroup([[1, 0, 2, 94], [2, -8, 2, 94], [3, -6, 0, 94], [4, 6, 0, 94], [11, -4, 10, 96], [12, 4, 10, 96]]);
    // 左侧冰面 (-14, 14) 给带火队员 5/7/9 踩，右侧火面 (14, 14) 给带冰队员 6/8/10 踩
    [[5, -6, 12, -14, 12], [7, -4, 16, -16, 16], [9, -2, 18, -12, 16]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [4600, ex, ez, 90], [12000, ex, ez, 94]]);
    });
    [[6, 6, 12, 14, 12], [8, 4, 16, 16, 16], [10, 2, 18, 12, 16]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [4600, ex, ez, 90], [12000, ex, ez, 94]]);
    });
    ctx.casts.push([S + 1400, S + 7600, 6406, 0, 0, '', '迷失的探险者']);
    ctx.demoZones.push({ a: S + 600, b: S + 11600, x: -14, z: 14, r: 6.5, kind: 'soak', color: 0x38bdf8 });
    ctx.demoZones.push({ a: S + 600, b: S + 11600, x: 14, z: 14, r: 6.5, kind: 'fissure', color: 0xf97316 });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [-14, 4.2, 14], text: '带火踩冰面 · 勿迎撞飞弹', color: '#38bdf8' });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [14, 4.2, 14], text: '带冰踩火面 · 异色相消', color: '#fb923c' });
  } else {
    // 巨力重击（三连分摊 / 史诗由近及远直线分摊）
    placeStatic(0, 0, -10, 26);
    const pts = kind === 'smash_line'
      ? [[0, 4], [0, 12], [0, 20]]
      : [[-6, 10], [0, 12], [6, 10]];
    const offsets = [[1, -2, -2], [2, 2, -2], [3, -3, 0], [4, 3, 0], [5, -4, 2], [6, 4, 2],
      [7, -2, 3], [8, 2, 3], [9, 0, 4], [10, 0, -3], [11, -3, 2], [12, 3, 2]];
    offsets.forEach(([u, ox, oz]) => {
      setUnit(u, [
        [0, pts[0][0] + ox, pts[0][1] + oz, 96],
        [3600, pts[0][0] + ox, pts[0][1] + oz, 78],
        [6400, pts[1][0] + ox, pts[1][1] + oz, 74],
        [9200, pts[2][0] + ox, pts[2][1] + oz, 72],
        [12000, pts[2][0] + ox, pts[2][1] + oz, 90],
      ]);
    });
    ctx.casts.push([S + 1600, S + 9200, 6407, 1, 0, '', '迷失的探险者']);
    pts.forEach(([px, pz], i) => {
      const t = 3600 + i * 2800;
      ctx.demoZones.push({ a: S + t - 2000, b: S + t + 600, x: px, z: pz, r: 6.5, kind: 'soak', color: 0x4ade80 });
      ctx.demoWaves.push({ a: S + t, b: S + t + 1200, x: px, z: pz, r0: 2, r1: 12, color: 0x4ade80 });
    });
    ctx.labels3d.push({ a: S + 1000, b: S + 11400, pos: [0, 4.6, 12], text: kind === 'smash_line' ? '直线三连重击 · 由近到远依次集体分摊' : '三连巨力重击 · 隔 2 秒连吃三次再散开', color: '#5ef9d8' });
  }

  return ctx;
}

export function build64DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 64,
    name: '迷失的探险者',
    isMythic,
    slotCount: isMythic ? 11 : 12,
    makeSlot: makeSlotConfig,
    book: BOOK_64,
    mapRadius: 46,
    colors: [0xf0c26c, 0x62d6ff],
  });
}

export function compute64DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 1.8, z: 6, yaw: -0.18 + 0.36 * f, pitch: 0.78, dist: 58 };
}
