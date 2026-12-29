// 3379 尼姆瑞莎·唤波者（潮缚石窟）独立机制沙盘（英雄 10 章 / 史诗 10 章）
// 100% 对齐 raid_replays.json 章节顺序，英雄 ch[2]=冰刃乱舞 / 史诗 ch[2]=水流喷射，史诗 ch[4] 强调宝珠全团爆裂错峰接球。
import {
  clamp,
  createSlotContext,
  finalizeBossDemoData,
} from './demo-helpers.js?v=3';

const BOOK_3379 = {
  1260837: ['深渊之雨', '#38bdf8'],
  1284015: ['诱人水泡', '#67e8f9'],
  1282937: ['冰刃乱舞', '#7dd3fc'],
  1281951: ['水流喷射', '#0ea5e9'],
  1313393: ['刺骨寒霜', '#93c5fd'],
  1313448: ['冰霜宝珠', '#bae6fd'],
  1258673: ['激荡漩涡', '#22d3ee'],
  1258150: ['嘭！全团击退', '#f43f5e'],
};

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;

  // ── Slot 0: 深渊之雨 · 全团靠拢治疗稳血，雨停外扩接鱼人 ──────────────────
  if (slot === 0) {
    placeStatic(0, 0, -6, 97);
    placeStatic(1, 0, 5, 86);
    placeStatic(2, 5, 5, 92);
    placeGroup([[3, -5, 4, 88], [4, 5, 1, 88], [11, -3, 12, 92], [12, 3, 12, 92]]);
    // 远程从外圈向中场治疗区靠拢，雨停后再向两侧略微展开准备接鱼人
    [[5, -18, 16, -7, 13, -12, 14], [6, 18, 16, 7, 13, 12, 14], [7, -15, 24, -4, 15, -10, 18],
     [8, 15, 24, 4, 15, 10, 18], [9, -9, 26, -2, 16, -6, 18], [10, 9, 26, 2, 16, 6, 18]].forEach(([u, sx, sz, mx, mz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [2800, mx, mz, 90], [6400, mx, mz, 72], [8600, mx, mz, 84], [12000, ex, ez, 94]]);
    });
    ctx.casts.push([S + 1600, S + 7600, 1260837, 0, 0, '', '尼姆瑞莎']);
    ctx.demoZones.push({ a: S + 1800, b: S + 8200, x: 0, z: 12, r: 12, kind: 'soak', color: 0x38bdf8 });
    ctx.demoWaves.push({ a: S + 2400, b: S + 4600, x: 0, z: -6, r0: 4, r1: 38, color: 0x38bdf8 });
    ctx.demoWaves.push({ a: S + 5000, b: S + 7400, x: 0, z: -6, r0: 4, r1: 38, color: 0x7dd3fc });
    ctx.labels3d.push({ a: S + 1600, b: S + 8000, pos: [0, 3.6, 12], text: '靠拢治疗绿圈 · 扛过深渊之雨', color: '#5ef9d8' });
    ctx.labels3d.push({ a: S + 8400, b: S + 11800, uid: 5, text: '雨停展开 · 准备外围接鱼人', color: '#7dd3fc' });
  }

  // ── Slot 1: 诱人水泡 · 场边鱼人游向中场水泡，减速集火截杀在泡外 ───────────
  else if (slot === 1) {
    placeStatic(0, -10, -8, 92);
    placeStatic(1, -10, 3, 94);
    placeStatic(2, 2, -2, 95);
    placeGroup([[11, -4, 14, 96], [12, 6, 14, 96]]);
    // 近战/远程主动迎向三只来袭鱼人，在水泡外 12 码处减速击杀
    setUnit(3, [[0, -6, 2, 100], [3200, -14, 10, 96], [8200, -14, 10, 92], [12000, -10, 4, 96]]);
    setUnit(4, [[0, 6, 4, 100], [3200, 14, 8, 96], [8200, 14, 8, 92], [12000, 8, 4, 96]]);
    [[5, -18, 16], [6, -12, 20], [7, 16, 16], [8, 12, 20], [9, 0, 22], [10, 8, 22]].forEach(([u, x, z]) => placeStatic(u, x, z, 98));
    // 中场诱人水泡
    ctx.demoProps.push({ a: S + 600, b: S + 11800, x: 2, z: 6, r: 5.5, h: 6.5, kind: 'dome', color: 0x38bdf8 });
    // 三只从外围游向水泡的鱼人小怪（到达水泡外被减速截杀，绝不进泡）
    ctx.demoProps.push({ a: S + 1200, b: S + 8400, x: -28, z: 14, xEnd: -15, zEnd: 10, r: 2.2, kind: 'add', color: 0x67e8f9, shatteredAt: S + 8000 });
    ctx.demoProps.push({ a: S + 1400, b: S + 8800, x: 28, z: 12, xEnd: 15, zEnd: 9, r: 2.2, kind: 'add', color: 0x67e8f9, shatteredAt: S + 8400 });
    ctx.demoProps.push({ a: S + 1800, b: S + 9200, x: 4, z: 32, xEnd: 4, zEnd: 20, r: 2.2, kind: 'add', color: 0x67e8f9, shatteredAt: S + 8800 });
    ctx.demoZones.push({ a: S + 1000, b: S + 11600, x: 2, z: 6, r: 6.5, kind: 'arcane', color: 0x38bdf8 });
    ctx.labels3d.push({ a: S + 1000, b: S + 11400, pos: [2, 6.2, 6], text: '诱人水泡 · 严禁鱼人游入强化', color: '#38bdf8' });
    ctx.labels3d.push({ a: S + 2200, b: S + 8200, pos: [-16, 4.2, 10], text: '泡外减速集火截杀', color: '#fbbf24' });
  }

  // ── Slot 2: 英雄=冰刃乱舞（坦克连劈+易伤换坦） / 史诗=水流喷射（引水冲冰+转火护盾鱼）
  else if (slot === 2) {
    if (!isMythic) {
      placeStatic(0, 0, -6, 86);
      // 坦 1 开减伤吃第一波冰刃扇形后撤，坦 2 接手嘲讽换坦
      setUnit(1, [[0, 0, 6, 98], [5200, 0, 6, 62], [7400, -10, 9, 76], [12000, -10, 9, 92]]);
      setUnit(2, [[0, 10, 9, 100], [5600, 10, 9, 100], [7400, 0, 6, 94], [12000, 0, 6, 88]]);
      // 近战与大团全部在首领侧后方，100% 避开正面冰刃扇形
      placeGroup([
        [3, -8, -12, 98], [4, 8, -12, 98], [5, -16, -15, 98], [6, 16, -15, 98],
        [7, -12, -20, 98], [8, 12, -20, 98], [9, -4, -22, 98], [10, 4, -22, 98],
        [11, -10, -16, 98], [12, 10, -16, 98],
      ]);
      ctx.casts.push([S + 1600, S + 5000, 1282937, 1, 0, '', '尼姆瑞莎']);
      ctx.demoCones.push({ a: S + 1600, impact: S + 4600, end: S + 5600, x: 0, z: -6, dirX: 0, dirZ: 1, length: 20, arc: 1.05, color: 0x38bdf8 });
      ctx.labels3d.push({ a: S + 1600, b: S + 5800, uid: 1, text: '减伤硬吃冰刃 · 叠易伤', color: '#7dd3fc' });
      ctx.labels3d.push({ a: S + 6000, b: S + 11600, uid: 2, text: '副坦及时嘲讽接手', color: '#5ef9d8' });
    } else {
      placeStatic(0, 0, -6, 86);
      // 史诗水流喷射：坦 1 对准右侧冰面引水柱冲刷，全团在左侧安全区转火带水雾护盾的霜鳞鱼
      setUnit(1, [[0, 6, 2, 96], [3000, 10, 2, 90], [7800, 14, 2, 78], [12000, 9, 2, 88]]);
      placeStatic(2, -4, 4, 96);
      placeGroup([
        [3, -12, 6, 96], [4, -10, 10, 96], [5, -16, 14, 96], [6, -12, 18, 96],
        [7, -6, 18, 96], [8, -18, 10, 96], [9, -15, 22, 96], [10, -8, 22, 96],
        [11, -10, 14, 96], [12, -4, 16, 96],
      ]);
      ctx.casts.push([S + 2000, S + 8000, 1281951, 1, 0, '', '尼姆瑞莎']);
      ctx.demoZones.push({ a: S + 400, b: S + 6800, x: 22, z: 2, r: 7.5, kind: 'void', color: 0x93c5fd });
      ctx.demoBeams.push({ a: S + 1800, lockAt: S + 2400, fireStart: S + 2600, fireEnd: S + 8200, x0: 0, z0: -6, x1: 26, z1: 3, width: 1.9, color: 0x38bdf8 });
      // 带水雾护盾的霜鳞鱼（在左侧被大团优先转火破盾）
      ctx.demoProps.push({ a: S + 1000, b: S + 10400, x: -16, z: 6, r: 2.6, kind: 'add', color: 0x67e8f9, shatteredAt: S + 9800 });
      ctx.demoProps.push({ a: S + 1000, b: S + 7600, x: -16, z: 6, r: 3.8, h: 4.2, kind: 'dome', color: 0x7dd3fc });
      ctx.labels3d.push({ a: S + 1800, b: S + 8400, pos: [20, 3.8, 2], text: '引水柱冲刷冰面 · 队友让开', color: '#38bdf8' });
      ctx.labels3d.push({ a: S + 2000, b: S + 10000, pos: [-16, 4.8, 6], text: '优先转火霜鳞鱼破护盾', color: '#fbbf24' });
    }
  }

  // ── Slot 3: 刺骨寒霜 · 点名外圈空地跑动落球，远离人群与换坦区 ────────────
  else if (slot === 3) {
    placeStatic(0, 0, -4, 80);
    placeGroup([[1, 0, 7, 96], [2, 6, 7, 96], [3, -6, 6, 98], [4, 6, 2, 98],
      [7, -8, 16, 98], [8, 0, 18, 98], [9, 8, 16, 98], [10, 4, 20, 98], [11, -4, 15, 98], [12, 4, 15, 98]]);
    // 点名者 5 号（左外圈）与 6 号（右外圈）沿边缘空地匀速跑动，每跳留下一颗冰霜宝珠
    setUnit(5, [[0, -10, 14, 98], [2600, -20, 12, 90], [5600, -24, 2, 82], [8600, -22, -10, 76], [12000, -18, -14, 86]]);
    setUnit(6, [[0, 10, 14, 98], [2600, 20, 12, 90], [5600, 24, 2, 82], [8600, 22, -10, 76], [12000, 18, -14, 86]]);
    ctx.casts.push([S + 1400, S + 8800, 1313393, 5, 0, '', '尼姆瑞莎']);
    [[-20, 12, 2800], [-24, 2, 5600], [-22, -10, 8600], [20, 12, 2800], [24, 2, 5600], [22, -10, 8600]].forEach(([x, z, t]) => {
      ctx.demoProps.push({ a: S + t, b: S + 11800, x, z, r: 1.8, kind: 'crystal', color: 0x7dd3fc });
      ctx.demoZones.push({ a: S + t, b: S + 11800, x, z, r: 3.4, kind: 'danger', color: 0x38bdf8 });
    });
    ctx.labels3d.push({ a: S + 1600, b: S + 9600, uid: 5, text: '刺骨寒霜 · 沿外圈空地落球', color: '#7dd3fc' });
    ctx.labels3d.push({ a: S + 1800, b: S + 9600, uid: 6, text: '远离大团与近战换坦路线', color: '#38bdf8' });
  }

  // ── Slot 4: 冰霜宝珠 · 分人错峰接球，避开旧冰防连炸叠层 ──────────────────
  else if (slot === 4) {
    placeStatic(0, 0, -6, 74);
    placeGroup([[1, 0, 5, 95], [2, 6, 5, 95], [3, -6, 4, 96], [4, 6, 1, 96], [9, -4, 16, 96], [10, 4, 16, 96], [11, -6, 12, 98], [12, 6, 12, 98]]);
    // 5、6、7、8 号严格错开时间（2.2s / 5.2s / 8.2s）依次接球，绝不同时引爆
    setUnit(5, [[0, -12, 14, 98], [2200, -20, 10, 74], [4600, -12, 14, 90], [12000, -12, 14, 96]]);
    setUnit(6, [[0, 12, 14, 98], [4000, 12, 14, 96], [5400, 20, 10, 74], [8000, 12, 14, 90], [12000, 12, 14, 96]]);
    setUnit(7, [[0, -10, 20, 98], [7000, -10, 20, 96], [8400, -20, -2, 74], [10800, -10, 16, 90], [12000, -10, 16, 96]]);
    placeStatic(8, 10, 20, 96);
    ctx.demoProps.push({ a: S + 200, b: S + 2400, x: -20, z: 10, r: 2.0, kind: 'crystal', color: 0x7dd3fc, shatteredAt: S + 2250 });
    ctx.demoProps.push({ a: S + 200, b: S + 5600, x: 20, z: 10, r: 2.0, kind: 'crystal', color: 0x7dd3fc, shatteredAt: S + 5450 });
    ctx.demoProps.push({ a: S + 200, b: S + 8600, x: -20, z: -2, r: 2.0, kind: 'crystal', color: 0x7dd3fc, shatteredAt: S + 8450 });
    if (isMythic) {
      ctx.demoWaves.push({ a: S + 2250, b: S + 3400, x: -20, z: 10, r0: 2, r1: 28, color: 0x38bdf8 });
      ctx.demoWaves.push({ a: S + 5450, b: S + 6600, x: 20, z: 10, r0: 2, r1: 28, color: 0x38bdf8 });
      ctx.demoWaves.push({ a: S + 8450, b: S + 9600, x: -20, z: -2, r0: 2, r1: 28, color: 0x38bdf8 });
    }
    ctx.labels3d.push({ a: S + 800, b: S + 4400, uid: 5, text: isMythic ? '第1棒接球 · 等团血抬稳' : '第1棒先接球', color: '#5ef9d8' });
    ctx.labels3d.push({ a: S + 4600, b: S + 7600, uid: 6, text: '错峰接第2颗 · 禁连爆', color: '#fbbf24' });
    ctx.labels3d.push({ a: S + 7800, b: S + 11200, uid: 7, text: '第3棒收尾 · 绕开冰面', color: '#7dd3fc' });
  }

  // ── Slot 5: 寒霜叠加深渊之雨 · 先分散落球，再回中场接雨错开双伤 ──────────
  else if (slot === 5) {
    setUnit(0, [[0, 0, -6, 68], [5000, 0, -6, 65], [8800, -10, -10, 62], [12000, -10, -10, 60]]);
    setUnit(1, [[0, 0, 5, 92], [5000, 0, 5, 84], [8800, -10, 1, 86], [12000, -10, 1, 90]]);
    placeGroup([[2, 6, 4, 92], [3, -6, 4, 92], [4, 4, 1, 92], [9, -4, 15, 88], [10, 4, 15, 88], [11, -3, 12, 92], [12, 3, 12, 92]]);
    // 5/6 先外圈分散放完球，再进中场绿圈吃群疗扛深渊之雨
    setUnit(5, [[0, -18, 12, 92], [3400, -24, 2, 82], [6600, -6, 13, 76], [12000, -6, 13, 90]]);
    setUnit(6, [[0, 18, 12, 92], [3400, 24, 2, 82], [6600, 6, 13, 76], [12000, 6, 13, 90]]);
    placeGroup([[7, -8, 18, 90], [8, 8, 18, 90]]);
    ctx.demoProps.push({ a: S + 3200, b: S + 11800, x: -24, z: 2, r: 1.9, kind: 'crystal', color: 0x7dd3fc });
    ctx.demoProps.push({ a: S + 3200, b: S + 11800, x: 24, z: 2, r: 1.9, kind: 'crystal', color: 0x7dd3fc });
    ctx.demoZones.push({ a: S + 4800, b: S + 11600, x: 0, z: 13, r: 11, kind: 'soak', color: 0x38bdf8 });
    ctx.casts.push([S + 5200, S + 10800, 1260837, 0, 0, '', '尼姆瑞莎']);
    ctx.demoWaves.push({ a: S + 6000, b: S + 8400, x: 0, z: -6, r0: 4, r1: 36, color: 0x38bdf8 });
    ctx.labels3d.push({ a: S + 800, b: S + 4600, uid: 5, text: '先外圈放球 · 不堵退路', color: '#7dd3fc' });
    ctx.labels3d.push({ a: S + 5200, b: S + 11600, pos: [0, 3.8, 13], text: '深渊之雨覆盖 · 延后接球防双伤', color: '#fbbf24' });
  }

  // ── Slot 6: 激荡漩涡 · 漩涡冲向水泡，提前看无冰退路并横向让开通道 ────────
  else if (slot === 6) {
    placeStatic(0, 0, -16, 56);
    placeStatic(1, -6, -6, 94);
    placeStatic(2, 6, -6, 94);
    // 漩涡从 (0, -16) 沿 +Z 直线冲向中场水泡 (0, 14)，全员从通道中心迅速横向分向左右两侧 (>= 11 码)
    [[3, -3, -2, -13, -2], [4, 3, -2, 13, -2], [5, -4, 6, -15, 6], [6, 4, 6, 15, 6],
     [7, -3, 12, -16, 12], [8, 3, 12, 16, 12], [9, -2, 18, -14, 18], [10, 2, 18, 14, 18],
     [11, -5, 10, -15, 10], [12, 5, 10, 15, 10]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 98], [2600, ex, ez, 98], [12000, ex, ez, 96]]);
    });
    ctx.casts.push([S + 1400, S + 4800, 1258673, 0, 0, '', '尼姆瑞莎']);
    ctx.demoProps.push({ a: S + 400, b: S + 11800, x: 0, z: 16, r: 5.5, h: 6.5, kind: 'dome', color: 0x38bdf8 });
    // 漩涡路径光束与移动漩涡实体
    ctx.demoBeams.push({ a: S + 1400, lockAt: S + 3200, fireStart: S + 4400, fireEnd: S + 9600, x0: 0, z0: -16, x1: 0, z1: 16, width: 6.5, color: 0x22d3ee });
    ctx.demoProps.push({ a: S + 4400, b: S + 9800, x: 0, z: -14, xEnd: 0, zEnd: 16, r: 5.0, kind: 'rift', color: 0x0ea5e9 });
    // 外围一块旧冰提醒背后选无冰区
    ctx.demoZones.push({ a: S + 200, b: S + 11800, x: 24, z: 20, r: 7.0, kind: 'void', color: 0x93c5fd });
    ctx.labels3d.push({ a: S + 1200, b: S + 9800, pos: [0, 5.2, 0], text: '激荡漩涡冲向水泡 · 横向让开通道', color: '#22d3ee' });
    ctx.labels3d.push({ a: S + 2400, b: S + 11200, uid: 5, text: '提前占无冰侧翼 · 准备水泡击退', color: '#5ef9d8' });
  }

  // ── Slot 7: 嘭！ · 水泡破裂全团击退，提前留出背后安全空间，落地归队清怪 ───
  else if (slot === 7) {
    placeStatic(0, 0, -14, 48);
    // 全团贴近水泡 (0, 6) 内侧站位（背后留足 20 码干净退路），t=5200ms 统一向外平滑击退 14 码再归队
    const members = [
      [1, -4, 0, -14, -8], [2, 4, 0, 14, -8], [3, -6, 6, -18, 6], [4, 6, 6, 18, 6],
      [5, -7, 11, -18, 18], [6, 7, 11, 18, 18], [7, -3, 13, -10, 24], [8, 3, 13, 10, 24],
      [9, -8, 9, -20, 14], [10, 8, 9, 20, 14], [11, -4, 12, -12, 22], [12, 4, 12, 12, 22],
    ];
    members.forEach(([u, sx, sz, kx, kz]) => {
      setUnit(u, [[0, sx, sz, 96], [4800, sx, sz, 96], [6200, kx, kz, 72], [9600, sx * 1.15, sz * 1.1, 88], [12000, sx * 1.15, sz * 1.1, 94]]);
    });
    ctx.casts.push([S + 2000, S + 5000, 1258150, 0, 0, '', '尼姆瑞莎']);
    ctx.demoProps.push({ a: S + 200, b: S + 5100, x: 0, z: 6, r: 5.8, rEnd: 7.2, h: 6.8, kind: 'dome', color: 0xf43f5e, shatteredAt: S + 5050 });
    ctx.demoWaves.push({ a: S + 5050, b: S + 7600, x: 0, z: 6, r0: 5, r1: 38, color: 0xf43f5e });
    ctx.demoProps.push({ a: S + 6800, b: S + 11800, x: -16, z: 14, xEnd: -10, zEnd: 10, r: 2.3, kind: 'add', color: 0x67e8f9 });
    ctx.labels3d.push({ a: S + 1000, b: S + 5000, pos: [0, 6.2, 6], text: '水泡将破 · 背后留空勿贴冰', color: '#f43f5e' });
    ctx.labels3d.push({ a: S + 5400, b: S + 11400, uid: 11, text: '击退落地迅速归队 · 清残余鱼人', color: '#5ef9d8' });
  }

  // ── Slot 8: 第二轮水泡 · 避开旧冰面，转至干净一侧重新分两翼拦截 ──────────
  else if (slot === 8) {
    placeStatic(0, -10, -8, 34);
    placeStatic(1, -10, 2, 92);
    placeStatic(2, -4, 4, 94);
    // 右侧已有大片旧冰，全团整体转至左/下方干净半场设防拦截新鱼人
    [[3, 4, 6, -14, 10], [4, 8, 8, -4, 16], [5, 10, 14, -18, 16], [6, 12, 16, 4, 20],
     [7, 6, 18, -12, 22], [8, 10, 20, 0, 24], [9, 2, 16, -20, 10], [10, 6, 14, -6, 22],
     [11, 4, 12, -10, 14], [12, 8, 12, -2, 18]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3400, ex, ez, 96], [12000, ex, ez, 94]]);
    });
    ctx.demoZones.push({ a: S + 200, b: S + 11800, x: 18, z: 4, r: 10, kind: 'void', color: 0x93c5fd });
    ctx.demoZones.push({ a: S + 200, b: S + 11800, x: 16, z: 18, r: 8, kind: 'void', color: 0x93c5fd });
    ctx.demoProps.push({ a: S + 1200, b: S + 11800, x: -8, z: 10, r: 5.2, h: 6.2, kind: 'dome', color: 0x38bdf8 });
    ctx.demoProps.push({ a: S + 2400, b: S + 10600, x: -30, z: 16, xEnd: -17, zEnd: 12, r: 2.2, kind: 'add', color: 0x67e8f9, shatteredAt: S + 10200 });
    ctx.demoProps.push({ a: S + 2800, b: S + 11000, x: -4, z: 32, xEnd: -4, zEnd: 22, r: 2.2, kind: 'add', color: 0x67e8f9, shatteredAt: S + 10600 });
    ctx.labels3d.push({ a: S + 800, b: S + 11400, pos: [17, 3.4, 10], text: '旧冰危险区 · 整体换边', color: '#93c5fd' });
    ctx.labels3d.push({ a: S + 2400, b: S + 11400, pos: [-8, 5.8, 10], text: '干净半场重分两翼拦截', color: '#5ef9d8' });
  }

  // ── Slot 9: 收尾 · 保持节奏，点名照常出人群、远程收球、治疗覆最后一轮雨 ───
  else {
    placeStatic(0, 0, -6, 12);
    placeGroup([[1, 0, 5, 88], [2, 6, 5, 92], [3, -6, 4, 90], [4, 6, 1, 90],
      [7, -6, 15, 86], [8, 6, 15, 86], [9, -2, 16, 86], [10, 2, 16, 86], [11, -4, 12, 90], [12, 4, 12, 90]]);
    // 5 号点名照常出外圈放球，6 号错峰接远端球，大团中场稳血斩杀
    setUnit(5, [[0, -10, 14, 92], [3600, -22, 6, 84], [7200, -22, -4, 82], [12000, -14, 8, 90]]);
    setUnit(6, [[0, 12, 14, 94], [5200, 20, 8, 76], [8600, 10, 14, 88], [12000, 8, 14, 94]]);
    ctx.casts.push([S + 2600, S + 9200, 1260837, 0, 0, '', '尼姆瑞莎']);
    ctx.demoProps.push({ a: S + 3600, b: S + 11800, x: -22, z: 6, r: 1.8, kind: 'crystal', color: 0x7dd3fc });
    ctx.demoProps.push({ a: S + 400, b: S + 5400, x: 20, z: 8, r: 1.9, kind: 'crystal', color: 0x7dd3fc, shatteredAt: S + 5250 });
    ctx.demoZones.push({ a: S + 2600, b: S + 10400, x: 0, z: 12, r: 11, kind: 'soak', color: 0x38bdf8 });
    ctx.demoWaves.push({ a: S + 4200, b: S + 6800, x: 0, z: -6, r0: 4, r1: 36, color: 0x38bdf8 });
    ctx.labels3d.push({ a: S + 1200, b: S + 9600, uid: 5, text: '收尾不贪伤害 · 点名照常出人群', color: '#fbbf24' });
    ctx.labels3d.push({ a: S + 3200, b: S + 11200, pos: [0, 3.8, 12], text: '留最后一轮群疗 · 稳步斩杀', color: '#5ef9d8' });
  }

  return ctx;
}

export function build3379DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 3379,
    name: '尼姆瑞莎·唤波者',
    isMythic,
    slotCount: 10,
    makeSlot: makeSlotConfig,
    book: BOOK_3379,
    mapRadius: 46,
    colors: [0x38bdf8, 0x7dd3fc],
  });
}

export function compute3379DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  if (slot === 0) return { x: 0, y: 1.8, z: 7, yaw: 0.14 * f, pitch: 0.78, dist: 50 };
  if (slot === 1) return { x: 0, y: 2.0, z: 8, yaw: -0.22 + 0.44 * f, pitch: 0.72, dist: 58 };
  if (slot === 2) {
    return isMythic
      ? { x: 2, y: 1.8, z: 3, yaw: -0.18 + 0.25 * f, pitch: 0.74, dist: 56 }
      : { x: 0, y: 1.8, z: -4, yaw: 0.35 + 0.15 * f, pitch: 0.70, dist: 48 };
  }
  if (slot === 3) {
    const p5 = poses?.[5];
    return p5 ? { x: p5.x * 0.45, y: 1.8, z: p5.z * 0.45, yaw: -0.35 + 0.35 * f, pitch: 0.78, dist: 58 }
      : { x: 0, y: 1.8, z: 4, yaw: -0.2, pitch: 0.80, dist: 58 };
  }
  if (slot === 4) return { x: 0, y: 1.8, z: 8, yaw: -0.25 + 0.5 * f, pitch: 0.76, dist: 56 };
  if (slot === 5) return { x: 0, y: 1.8, z: 8, yaw: 0.12 - 0.24 * f, pitch: 0.78, dist: 56 };
  if (slot === 6) return { x: 0, y: 2.0, z: 4, yaw: 0.42 - 0.22 * f, pitch: 0.76, dist: 58 };
  if (slot === 7) return { x: 0, y: 2.0, z: 8, yaw: 0.18 * f, pitch: 0.82, dist: 62 };
  if (slot === 8) return { x: -4, y: 2.0, z: 12, yaw: -0.32 + 0.24 * f, pitch: 0.78, dist: 60 };
  return { x: 0, y: 1.8, z: 8, yaw: -0.16 + 0.32 * f, pitch: 0.76, dist: 56 };
}
