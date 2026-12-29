// 77 盘卷祭坛（烈毒之渊 7 号）独立机制沙盘（英雄 17 章 / 史诗 18 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_77 = {
  7701: ['剧毒洪流 · 两色球分路', '#a855f7'],
  7702: ['撕裂 · 正面清毒液', '#22c55e'],
  7703: ['处斩 · 分摊避斧爆', '#f59e0b'],
  7704: ['恐惧行军 · 破盾解救', '#ec4899'],
  7705: ['恐惧哀嚎 · 排断', '#38bdf8'],
  7706: ['幽暗炸弹 · 分散/双弹破盾', '#c084fc'],
  7707: ['灵魂撕裂 · 坦克正面清幽灵', '#60a5fa'],
  7708: ['惊惧再生 · 拦截残片', '#ef4444'],
  7709: ['永恒夜幕 · 破暮光之帷秒断', '#f43f5e'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    return ['orbs', 'rend', 'execute', 'execute', 'swap_m', 'march', 'wail', 'bomb_spread', 'soul_rend', 'regen_prep', 'regen', 'dual', 'dual', 'execute_dual', 'nightfall', 'dual', 'finish'][slot] || 'finish';
  }
  return ['orbs', 'orb_place', 'rend', 'execute', 'orbs', 'swap_m', 'march', 'bomb_shield', 'soul_rend', 'dual', 'nightfall', 'dual', 'regen', 'dual', 'execute_dual', 'nightfall', 'execute_dual', 'finish'][slot] || 'finish';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  if (kind === 'orbs' || kind === 'orb_place') {
    placeStatic(0, 0, -10, 94);
    placeGroup([[1, 0, 2, 94], [2, 8, 2, 94], [3, -6, 0, 96], [4, 6, -2, 96], [9, -4, 18, 96], [10, 4, 18, 96], [11, -8, 10, 96], [12, 8, 10, 96]]);
    // 5 号拿紫球放到坦克正面劈砍区 (0, 6) 后侧撤，6/7/8 拿绿球主动绕开紫球绝不相撞
    setUnit(5, [[0, -14, 12, 96], [4400, 0, 6, 90], [8200, -10, 8, 94], [12000, -10, 8, 96]]);
    setUnit(6, [[0, 16, 12, 96], [5600, 20, 4, 96], [12000, 16, 10, 96]]);
    setUnit(7, [[0, -16, 18, 96], [5600, -20, 14, 96], [12000, -14, 16, 96]]);
    placeStatic(8, 14, 18, 96);
    ctx.casts.push([S + 1200, S + 6200, 7701, 5, 0, '', '祖尔加']);
    ctx.demoProps.push({ a: S + 400, b: S + 11800, x: -12, z: 12, xEnd: 0, zEnd: 6, r: 1.9, kind: 'crystal', color: 0xa855f7 });
    ctx.demoProps.push({ a: S + 400, b: S + 11800, x: 18, z: 10, r: 1.8, kind: 'crystal', color: 0x22c55e });
    ctx.labels3d.push({ a: S + 1000, b: S + 11000, uid: 5, text: '紫球禁碰他球 · 放至坦克引刀位即侧撤', color: '#c084fc' });
  } else if (kind === 'rend' || kind === 'soul_rend') {
    placeStatic(0, 0, -10, 86);
    // 坦克 1 将正面撕裂对准中前方毒液球/幽灵 (0, 6)，所有输出与被追者均从左右两侧撤出正面扇形
    placeStatic(1, 0, 0, 90);
    setUnit(5, [[0, -2, 8, 96], [3000, -14, 8, 96], [12000, -14, 8, 96]]);
    setUnit(6, [[0, 2, 8, 96], [3000, 14, 8, 96], [12000, 14, 8, 96]]);
    placeGroup([
      [2, -8, -4, 96], [3, -10, -6, 96], [4, 10, -6, 96], [7, -16, 12, 96], [8, 16, 12, 96],
      [9, -12, 18, 96], [10, 12, 18, 96], [11, -10, 4, 96], [12, 10, 4, 96],
    ]);
    ctx.casts.push([S + 1400, S + 5600, kind === 'rend' ? 7702 : 7707, 1, 0, '', '盘卷祭坛']);
    ctx.demoCones.push({ a: S + 1400, impact: S + 5600, end: S + 6600, x: 0, z: -10, dirX: 0, dirZ: 1, length: 24, arc: 0.85, color: kind === 'rend' ? 0x22c55e : 0x60a5fa });
    ctx.demoProps.push({ a: S + 400, b: S + 6000, x: 0, z: 6, r: 2.2, kind: kind === 'rend' ? 'crystal' : 'wraith', color: kind === 'rend' ? 0xa855f7 : 0x60a5fa, shatteredAt: S + 5700 });
    ctx.labels3d.push({ a: S + 1400, b: S + 10600, pos: [0, 4.4, 6], text: kind === 'rend' ? '坦克撕裂对准毒液扫清 · 队友站两侧' : '坦克灵魂撕裂清幽灵 · 追人者侧撤', color: '#5ef9d8' });
  } else if (kind === 'execute' || kind === 'execute_dual') {
    placeStatic(0, -10, -10, 74);
    if (kind === 'execute_dual') ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -10, r: 3.4, kind: 'add', color: 0xc084fc });
    placeGroup([[1, -10, 0, 94], [2, 12, 0, 94], [4, 10, -4, 96], [8, 14, 12, 96], [10, 12, 16, 96], [12, 8, 8, 96]]);
    // 分摊组 3/5/6/7/9/11 聚拢进 5 号处斩圈 (-6, 12) 分摊，t=5800ms 扛完后立刻撤离避开落地斧爆 (t=8400ms)
    [[3, -8, 2, -6, 10, -14, 6], [5, -6, 12, -6, 12, -16, 14], [6, 2, 12, -4, 12, 4, 16],
     [7, -14, 14, -8, 12, -18, 18], [9, -6, 20, -6, 14, -4, 22], [11, -10, 8, -7, 11, -12, 8]].forEach(([u, sx, sz, ix, iz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3200, ix, iz, 96], [5800, ix, iz, 72], [8000, ex, ez, 90], [12000, ex, ez, 94]]);
    });
    ctx.casts.push([S + 1400, S + 5800, 7703, 5, 0, '', '祖尔加']);
    ctx.demoZones.push({ a: S + 1400, b: S + 5800, x: -6, z: 12, r: 5.8, kind: 'soak', color: 0xf59e0b });
    ctx.demoZones.push({ a: S + 6000, b: S + 9200, x: -6, z: 12, r: 6.4, kind: 'danger', color: 0xef4444 });
    ctx.demoWaves.push({ a: S + 8400, b: S + 9800, x: -6, z: 12, r0: 2, r1: 12, color: 0xef4444 });
    ctx.labels3d.push({ a: S + 1400, b: S + 5800, pos: [-6, 4.4, 12], text: '分摊组进圈扛处斩 · 勿弃队友', color: '#fbbf24' });
    ctx.labels3d.push({ a: S + 6000, b: S + 11400, pos: [-6, 4.4, 12], text: '扛完立刻撤离 · 避开落地巨斧二段炸', color: '#f43f5e' });
  } else if (kind === 'march' || kind === 'wail') {
    placeStatic(0, 0, -10, 64);
    placeGroup([[1, 0, 0, 94], [2, 8, 0, 94], [3, -6, 4, 96], [4, 6, 4, 96],
      [7, -10, 14, 96], [8, 10, 14, 96], [9, -4, 18, 96], [10, 4, 18, 96], [11, -6, 10, 96], [12, 6, 10, 96]]);
    // 5 号被恐惧行军控制往场边走，队友集火破盾救出后顺手控/断刷新的小怪
    setUnit(5, [[0, -4, 10, 86], [4200, -14, 14, 78], [7600, -12, 12, 92], [12000, -6, 10, 96]]);
    placeStatic(6, 14, 10, 96);
    ctx.casts.push([S + 1200, S + 5600, kind === 'march' ? 7704 : 7705, 5, 0, '', '玛拉卡斯']);
    ctx.demoProps.push({ a: S + 1000, b: S + 5600, x: -12, z: 13, r: 3.0, h: 3.6, kind: 'dome', color: 0xec4899, shatteredAt: S + 5400 });
    ctx.demoProps.push({ a: S + 5600, b: S + 11400, x: -14, z: 14, r: 2.2, kind: 'add', color: 0x38bdf8, shatteredAt: S + 10800 });
    ctx.labels3d.push({ a: S + 1200, b: S + 10800, uid: 5, text: kind === 'march' ? '立刻破盾救被控队友 · 留群控接小怪' : '排好打断怨毒盘魂者「恐惧哀嚎」', color: '#ec4899' });
  } else if (kind === 'bomb_spread' || kind === 'bomb_shield') {
    placeStatic(0, 0, -10, 56);
    placeGroup([[1, 0, 0, 94], [2, 8, 0, 94], [3, -6, 2, 96], [4, 6, 2, 96],
      [7, -8, 12, 96], [8, 8, 12, 96], [9, -2, 16, 96], [10, 2, 16, 96], [11, -5, 8, 96], [12, 5, 8, 96]]);
    if (kind === 'bomb_shield') {
      // 史诗幽暗炸弹：5/6 两颗炸弹齐落右侧护盾怪 (18, 6) 破盾
      setUnit(5, [[0, 6, 10, 96], [4400, 17, 5, 84], [8400, 10, 10, 94], [12000, 10, 10, 96]]);
      setUnit(6, [[0, 10, 14, 96], [4400, 19, 7, 84], [8400, 12, 14, 94], [12000, 12, 14, 96]]);
      ctx.demoProps.push({ a: S + 400, b: S + 11400, x: 18, z: 6, r: 2.5, kind: 'add', color: 0xc084fc });
      ctx.demoProps.push({ a: S + 400, b: S + 5000, x: 18, z: 6, r: 4.5, h: 4.8, kind: 'dome', color: 0xc084fc, shatteredAt: S + 4800 });
      ctx.labels3d.push({ a: S + 1200, b: S + 10800, pos: [18, 5.2, 6], text: '两颗幽暗炸弹同落护盾破盾 · 破盾即断', color: '#c084fc' });
    } else {
      // 英雄幽暗炸弹：5/6 各往左右外圈分散隔开 >= 15 码
      setUnit(5, [[0, -8, 10, 96], [4600, -22, 12, 84], [9000, -12, 12, 94], [12000, -12, 12, 96]]);
      setUnit(6, [[0, 8, 10, 96], [4600, 22, 12, 84], [9000, 12, 12, 94], [12000, 12, 12, 96]]);
      ctx.demoZones.push({ a: S + 1200, b: S + 5600, x: -22, z: 12, r: 5.5, kind: 'danger', color: 0xc084fc });
      ctx.demoZones.push({ a: S + 1200, b: S + 5600, x: 22, z: 12, r: 5.5, kind: 'danger', color: 0xc084fc });
      ctx.labels3d.push({ a: S + 1200, b: S + 10600, uid: 5, text: '幽暗炸弹分路散开 15 码 · 勿挤同路', color: '#c084fc' });
    }
    ctx.casts.push([S + 1200, S + 5000, 7706, 5, 0, '', '玛拉卡斯']);
  } else if (kind === 'regen' || kind === 'regen_prep') {
    placeStatic(0, -14, -8, 46);
    placeGroup([[1, -14, 2, 94], [2, 14, 2, 94], [3, -10, 6, 96], [4, 10, 6, 96], [11, -6, 10, 96], [12, 6, 10, 96]]);
    // 四枚残片从外围向左侧倒地的祖尔加 (-14, -8) 汇聚，5/6/7/8 错开站路拦截撞碎阻断回血
    [[5, -20, 8, -18, 2], [6, -6, 14, -10, 4], [7, 2, 8, -4, -4], [8, -22, -16, -20, -12]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [5200, ex, ez, 80], [9200, sx, sz, 92], [12000, sx, sz, 96]]);
    });
    placeGroup([[9, 4, 16, 96], [10, 14, 14, 96]]);
    ctx.casts.push([S + 1200, S + 7600, 7708, 0, 0, '', '祖尔加']);
    ctx.demoOrbs.push({ a: S + 1400, b: S + 5200, x0: -26, z0: 14, x1: -18, z1: 2, r: 1.5, color: 0xef4444, style: 'azerite' });
    ctx.demoOrbs.push({ a: S + 2000, b: S + 5600, x0: 4, z0: 18, x1: -10, z1: 4, r: 1.5, color: 0xef4444, style: 'azerite' });
    ctx.demoOrbs.push({ a: S + 2600, b: S + 6000, x0: 14, z0: -2, x1: -4, z1: -4, r: 1.5, color: 0xef4444, style: 'azerite' });
    ctx.labels3d.push({ a: S + 1200, b: S + 11000, pos: [-14, 4.8, -4], text: '分方向拦截回血残片 · 错峰撞碎防连炸', color: '#f43f5e' });
  } else if (kind === 'nightfall') {
    placeStatic(0, 12, -8, 34);
    ctx.demoProps.push({ a: S, b: S + 12000, x: -14, z: -8, r: 3.4, kind: 'add', color: 0xf59e0b });
    // 全团转火玛拉卡斯 (12, -8)，先轰破暮光之帷护盾 (t=6200ms) 再秒断永恒夜幕读条
    placeGroup([
      [1, -14, 2, 92], [2, 12, 2, 90], [3, 8, -2, 90], [4, 16, -2, 90],
      [5, 4, 10, 86], [6, 12, 12, 86], [7, 20, 10, 86], [8, 8, 16, 86],
      [9, 16, 16, 86], [10, 2, 14, 86], [11, 8, 8, 92], [12, 14, 8, 92],
    ]);
    ctx.casts.push([S + 1400, S + 7200, 7709, 0, 0, '', '玛拉卡斯']);
    ctx.demoProps.push({ a: S + 1400, b: S + 6400, x: 12, z: -8, r: 5.5, h: 6.5, kind: 'dome', color: 0xf43f5e, shatteredAt: S + 6200 });
    ctx.labels3d.push({ a: S + 1400, b: S + 6200, pos: [12, 6.2, -8], text: '全团集火先破暮光之帷 · 禁提前按断', color: '#f43f5e' });
    ctx.labels3d.push({ a: S + 6300, b: S + 11400, pos: [12, 5.2, -8], text: '护盾已破 · 立即打断永恒夜幕', color: '#5ef9d8' });
  } else {
    // 双首领交接/联手/收尾
    placeStatic(0, -12, -8, 22);
    ctx.demoProps.push({ a: S, b: S + 12000, x: 12, z: -8, r: 3.4, kind: 'add', color: 0xc084fc });
    placeGroup([
      [1, -12, 2, 92], [2, 12, 2, 92], [3, -8, -2, 94], [4, 8, -2, 94],
      [5, -14, 12, 94], [6, 14, 12, 94], [7, -6, 14, 94], [8, 6, 14, 94],
      [9, -10, 18, 94], [10, 10, 18, 94], [11, -6, 9, 96], [12, 6, 9, 96],
    ]);
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 4.6, 4], text: '双首领分侧站稳 · 一边留断一边接处斩', color: '#5ef9d8' });
  }

  return ctx;
}

export function build77DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 77,
    name: '盘卷祭坛',
    isMythic,
    slotCount: isMythic ? 18 : 17,
    makeSlot: makeSlotConfig,
    book: BOOK_77,
    mapRadius: 46,
    colors: [0xf0c258, 0xc084fc],
  });
}

export function compute77DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 1.8, z: 4, yaw: -0.18 + 0.36 * f, pitch: 0.78, dist: 58 };
}
