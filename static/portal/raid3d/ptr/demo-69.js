// 69 斯索拉克（烈毒之渊 5 号）独立机制沙盘（英雄 12 章 / 史诗 13 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_69 = {
  6901: ['劫掠 · 单坦独接', '#f43f5e'],
  6902: ['毁伤 · 分组分摊', '#4ade80'],
  6903: ['剧毒涌动 · 放囊肿留黏液', '#22c55e'],
  6904: ['狂怒侧风 · 顶风/空中相撞', '#38bdf8'],
  6905: ['毒蛇之怒 · 14人分摊冲锋', '#fbbf24'],
  6906: ['掘地固守 · 易伤爆发', '#a855f7'],
  6907: ['呼啸旋涡 · 顶风稳位', '#0ea5e9'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    return ['ravage1', 'ravage2', 'maim', 'surge', 'wind', 'maim', 'surge', 'burrow', 'vortex', 'regroup', 'wind', 'finish'][slot] || 'finish';
  }
  return ['fury_bait', 'ravage1', 'maim', 'fury_soak', 'surge', 'wind_air', 'wind', 'surge', 'burrow', 'vortex', 'maim', 'surge', 'burrow'][slot] || 'burrow';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  if (kind === 'ravage1' || kind === 'ravage2') {
    placeStatic(0, 0, -8, 94 - slot * 4);
    const activeTank = kind === 'ravage2' ? 2 : 1;
    const offTank = kind === 'ravage2' ? 1 : 2;
    // 只有当前坦在正面 (0, 4) 独接劫掠，副坦和全团严格站在侧后方 (z <= -8 或 |x| >= 11)
    setUnit(activeTank, [[0, 0, 4, 96], [4600, 0, 4, 66], [8400, -10, 4, 82], [12000, -10, 4, 92]]);
    setUnit(offTank, [[0, 12, 2, 98], [6000, 12, 2, 98], [8600, 0, 4, 94], [12000, 0, 4, 92]]);
    placeGroup([
      [3, -12, -8, 98], [4, 12, -8, 98], [5, -16, -14, 98], [6, 16, -14, 98],
      [7, -12, -18, 98], [8, 12, -18, 98], [9, -4, -20, 98], [10, 4, -20, 98],
      [11, -10, -14, 98], [12, 10, -14, 98],
    ]);
    ctx.casts.push([S + 1400, S + 4800, 6901, activeTank, 0, '', '斯索拉克']);
    ctx.demoCones.push({ a: S + 1400, impact: S + 4600, end: S + 5600, x: 0, z: -8, dirX: 0, dirZ: 1, length: 18, arc: 0.95, color: 0xf43f5e });
    ctx.labels3d.push({ a: S + 1400, b: S + 8400, uid: activeTank, text: '劫掠 · 正面只留单坦独接，队友禁进', color: '#f43f5e' });
  } else if (kind === 'maim') {
    placeStatic(0, 0, -8, 84);
    placeStatic(1, 0, 4, 92);
    placeStatic(2, 10, 2, 96);
    // 分摊组 3/5/7/9/11 主动进入首领正面扇形帮坦克一起扛毁伤，B 组 4/6/8/10/12 留在侧后等待下一轮
    [[3, -8, -4, -3, 3], [5, -14, 4, -4, 6], [7, -10, 10, -2, 8], [9, 6, 12, 3, 7], [11, -6, 8, 1, 9]].forEach(([u, sx, sz, ix, iz]) => {
      setUnit(u, [[0, sx, sz, 96], [3600, ix, iz, 96], [5600, ix, iz, 74], [9000, sx, sz, 90], [12000, sx, sz, 94]]);
    });
    placeGroup([[4, 10, -10, 98], [6, 14, -14, 98], [8, 8, -18, 98], [10, 0, -20, 98], [12, -8, -16, 98]]);
    ctx.casts.push([S + 1400, S + 5600, 6902, 1, 0, '', '斯索拉克']);
    ctx.demoCones.push({ a: S + 1400, impact: S + 5600, end: S + 6400, x: 0, z: -8, dirX: 0, dirZ: 1, length: 20, arc: 1.05, color: 0x4ade80 });
    ctx.labels3d.push({ a: S + 1400, b: S + 9600, pos: [0, 4.4, 6], text: '毁伤 · 轮换半团进正面分摊，带创伤者勿进', color: '#4ade80' });
  } else if (kind === 'fury_bait' || kind === 'fury_soak') {
    placeStatic(0, 0, -10, 90);
    // 6 号远程拉远引诱毒蛇之怒冲锋点名，满怒时全团 14+ 人（示范团 10 人）紧跟进圈分摊冲锋再迅速散开
    setUnit(6, [[0, 0, 22, 98], [5800, 0, 22, 74], [9200, 10, 20, 90], [12000, 10, 20, 94]]);
    if (kind === 'fury_soak') {
      [[1, 0, 2, -2, 19], [2, 6, 2, 2, 19], [3, -6, 6, -4, 21], [4, 6, 6, 4, 21],
       [5, -10, 12, -3, 23], [7, 10, 12, 3, 23], [8, -8, 16, -2, 24], [9, 8, 16, 2, 24],
       [11, -4, 14, -1, 21], [12, 4, 14, 1, 21]].forEach(([u, sx, sz, ix, iz]) => {
        setUnit(u, [[0, sx, sz, 96], [3400, ix, iz, 96], [5800, ix, iz, 74], [9200, sx, sz, 90], [12000, sx, sz, 94]]);
      });
      placeStatic(10, -14, 14, 96);
    } else {
      placeGroup([[1, 0, 2, 96], [2, 6, 2, 96], [3, -6, 0, 96], [4, 6, 0, 96], [5, -12, 8, 96],
        [7, 12, 8, 96], [8, -8, 12, 96], [9, 8, 12, 96], [10, 0, 12, 96], [11, -6, 8, 96], [12, 6, 8, 96]]);
    }
    ctx.casts.push([S + 1400, S + 5800, 6905, 6, 0, '', '斯索拉克']);
    ctx.demoZones.push({ a: S + 1400, b: S + 6200, x: 0, z: 22, r: 7.0, kind: 'soak', color: 0xfbbf24 });
    ctx.demoLines.push({ a: S + 1600, b: S + 5800, p0: { x: 0, z: -10 }, p1: { x: 0, z: 22 }, color: 0xfbbf24, width: 1.5 });
    ctx.labels3d.push({ a: S + 1200, b: S + 10600, uid: 6, text: kind === 'fury_soak' ? '全团齐进圈扛冲锋 · 撞完立刻散开' : '最远沙包提前站外圈引毒蛇之怒', color: '#fde047' });
  } else if (kind === 'surge') {
    placeStatic(0, 0, -8, 72);
    placeGroup([[1, 0, 2, 94], [2, 6, 2, 94], [3, -6, 0, 96], [4, 6, 0, 96],
      [7, -8, 12, 96], [8, 8, 12, 96], [9, -3, 14, 96], [10, 3, 14, 96], [11, -5, 8, 96], [12, 5, 8, 96]]);
    // 点名 5/6 号分开往左右侧空地放囊肿，留下黏液别急着踩，留给接下来侧风/固守顶风用
    setUnit(5, [[0, -10, 8, 96], [4400, -20, 6, 82], [8600, -12, 10, 94], [12000, -12, 10, 96]]);
    setUnit(6, [[0, 10, 8, 96], [4400, 20, 6, 82], [8600, 12, 10, 94], [12000, 12, 10, 96]]);
    ctx.casts.push([S + 1400, S + 5200, 6903, 5, 0, '', '斯索拉克']);
    ctx.demoZones.push({ a: S + 4400, b: S + 11800, x: -20, z: 6, r: 4.8, kind: 'soak', color: 0x22c55e });
    ctx.demoZones.push({ a: S + 4400, b: S + 11800, x: 20, z: 6, r: 4.8, kind: 'soak', color: 0x22c55e });
    ctx.labels3d.push({ a: S + 1400, b: S + 11000, uid: 5, text: isMythic ? '分开放囊肿 · 留黏液待会儿顶风用' : '涌动带往空地 · 炸完从空侧归队', color: '#4ade80' });
  } else if (kind === 'wind' || kind === 'wind_air') {
    placeStatic(0, 0, -10, 60);
    if (kind === 'wind_air') {
      // 史诗空中撞击：3 号与 4 号对准连线起飞在空中相撞化解击飞，其余人提前让开路径并逆风站稳
      setUnit(3, [[0, -12, 8, 96], [3600, -6, 8, 92], [5800, -1, 8, 78], [9600, -8, 10, 92], [12000, -8, 10, 96]]);
      setUnit(4, [[0, 12, 8, 96], [3600, 6, 8, 92], [5800, 1, 8, 78], [9600, 8, 10, 92], [12000, 8, 10, 96]]);
      placeGroup([[1, 0, 0, 94], [2, 6, 0, 94], [5, -16, 14, 96], [6, 16, 14, 96], [7, -10, 18, 96], [8, 10, 18, 96], [9, -4, 20, 96], [10, 4, 20, 96], [11, -12, 12, 96], [12, 12, 12, 96]]);
      ctx.demoLines.push({ a: S + 1200, b: S + 6000, p0: { uid: 3 }, p1: { uid: 4 }, color: 0x38bdf8, width: 1.5 });
      ctx.demoWaves.push({ a: S + 5800, b: S + 7200, x: 0, z: 8, r0: 1.5, r1: 10, color: 0x38bdf8 });
      ctx.labels3d.push({ a: S + 1200, b: S + 10600, pos: [0, 4.4, 8], text: '起飞前对准同伴空中相撞 · 旁人让开', color: '#38bdf8' });
    } else {
      // 狂怒侧风从左往右吹 (+X)，全团起风前提前顶向左迎风侧 (-12)，吹推后小步逆风补位
      [[1, -8, 0], [2, -6, 4], [3, -12, 2], [4, -10, 6], [5, -16, 10], [6, -12, 14],
       [7, -14, 18], [8, -8, 16], [9, -16, 16], [10, -10, 20], [11, -12, 10], [12, -8, 12]].forEach(([u, sx, sz]) => {
        setUnit(u, [[0, sx, sz, 96], [4200, sx + 10, sz, 88], [8600, sx + 2, sz, 94], [12000, sx + 2, sz, 96]]);
      });
      ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [-8, 4.6, 10], text: '起风前靠迎风侧留退路 · 吹动时位移补回', color: '#38bdf8' });
    }
    ctx.casts.push([S + 1400, S + 7400, 6904, 0, 0, '', '斯索拉克']);
  } else if (kind === 'burrow' || kind === 'vortex') {
    placeStatic(0, 0, 0, 38);
    // 首领掘地固守易伤 + 呼啸旋涡往外推：全团踩稳黏液或小步向内顶风爆发输出
    [[1, -6, 6], [2, 6, 6], [3, -8, 2], [4, 8, 2], [5, -12, 8], [6, 12, 8],
     [7, -10, 12], [8, 10, 12], [9, -4, 14], [10, 4, 14], [11, -6, 10], [12, 6, 10]].forEach(([u, x, z]) => {
      setUnit(u, [[0, x, z, 96], [4400, x * 1.25, z * 1.25, 84], [8400, x, z, 92], [12000, x, z, 94]]);
    });
    ctx.casts.push([S + 1200, S + 9200, kind === 'burrow' ? 6906 : 6907, 0, 0, '', '斯索拉克']);
    ctx.demoZones.push({ a: S + 600, b: S + 11600, x: 0, z: 0, r: 10, kind: 'holy', color: 0xa855f7 });
    if (isMythic) {
      ctx.demoZones.push({ a: S + 400, b: S + 11600, x: -9, z: 9, r: 5.5, kind: 'soak', color: 0x22c55e });
      ctx.demoZones.push({ a: S + 400, b: S + 11600, x: 9, z: 9, r: 5.5, kind: 'soak', color: 0x22c55e });
    }
    ctx.demoWaves.push({ a: S + 2400, b: S + 6400, x: 0, z: 0, r0: 4, r1: 36, color: 0x38bdf8 });
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [0, 5.2, 0], text: kind === 'burrow' ? '掘地易伤 · 踩稳黏液交全力爆发' : '呼啸旋涡往外推 · 持续小步逆推回场', color: '#c084fc' });
  } else {
    placeStatic(0, 0, -8, 18);
    placeGroup([
      [1, 0, 4, 92], [2, 8, 4, 94], [3, -8, -4, 94], [4, 8, -4, 94],
      [5, -14, 10, 94], [6, 14, 10, 94], [7, -8, 14, 94], [8, 8, 14, 94],
      [9, -3, 16, 94], [10, 3, 16, 94], [11, -6, 9, 96], [12, 6, 9, 96],
    ]);
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, uid: 1, text: '坦克先接稳正面 · 避开劫掠收尾', color: '#5ef9d8' });
  }

  return ctx;
}

export function build69DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 69,
    name: '斯索拉克',
    isMythic,
    slotCount: isMythic ? 13 : 12,
    makeSlot: makeSlotConfig,
    book: BOOK_69,
    mapRadius: 46,
    colors: [0x5cf0a8, 0xf43f5e],
  });
}

export function compute69DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 1.8, z: 4, yaw: -0.18 + 0.36 * f, pitch: 0.78, dist: 58 };
}
