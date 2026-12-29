// 78 乌拉特克（烈毒之渊 8 号关底）独立机制沙盘（英雄 24 章 / 史诗 29 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_78 = {
  7801: ['毒蛇呼唤 · 破盾接卵', '#4ade80'],
  7802: ['蛇母之怒 · 换坦接击退', '#f59e0b'],
  7803: ['幽魂盘卷 · 分摊交蛋', '#a855f7'],
  7804: ['恶臭痛击 · 击退留位', '#ef4444'],
  7805: ['腐蚀浪潮 · 翼浪/尾浪穿隙', '#22c55e'],
  7806: ['溃烂爆发 · 进小怪10码安全区', '#38bdf8'],
  7807: ['烈毒之心 · 集中爆发', '#fde047'],
  7808: ['两翼分队 · 破守卫运卵入锅', '#60a5fa'],
  7809: ['攫取毒牙 · 分批解救', '#ec4899'],
  7810: ['痛苦哀嚎 · 轮流打断', '#fb923c'],
  7811: ['毒蛇之咬 · 吸毒+易爆清除', '#f43f5e'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    // H 24 章
    return [
      'eggs', 'wrath', 'coil', 'tail', 'wave',
      'eggs', 'eggs', 'wave', 'heart', 'heart',
      'wings', 'wings_guard', 'wings_egg', 'wings_cauldron', 'wail',
      'return_mid', 'heart', 'heart', 'eggs', 'coil',
      'bite', 'bite', 'purge', 'wave',
    ][slot] || 'wave';
  }
  // M 29 章
  return [
    'eggs_shield', 'eggs_shield', 'wrath', 'fester_safe', 'coil', 'wave',
    'wave', 'wave', 'wave', 'coil', 'heart', 'wings',
    'wings', 'wings_guard', 'grab_fang', 'wings_cauldron', 'wail', 'wail',
    'return_mid', 'heart', 'coil', 'coil',
    'bite', 'bite', 'purge', 'tail', 'bite', 'tail', 'heart',
  ][slot] || 'heart';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  if (kind === 'eggs' || kind === 'eggs_shield') {
    placeStatic(0, 0, -14, 96);
    placeGroup([[1, -3, -2, 96], [2, 3, -2, 96], [11, -4, 8, 98], [12, 4, 8, 98]]);
    // 4 枚蛇卵分布在场中（史诗先打掉蓝盾再上前拿蛋），拿蛋后每人间隔 >= 3 码避免相撞
    [[3, -12, 4, -14, 8], [4, 12, 4, 14, 8], [5, -10, 14, -12, 18], [6, 10, 14, 12, 18]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3600, sx, sz, 96], [6200, ex, ez, 92], [12000, ex, ez, 96]]);
    });
    placeGroup([[7, -6, 10, 96], [8, 6, 10, 96], [9, -4, 16, 96], [10, 4, 16, 96]]);
    ctx.casts.push([S + 1000, S + 4800, 7801, 0, 0, '', '乌拉特克']);
    [[-14, 8], [14, 8], [-12, 18], [12, 18]].forEach(([x, z]) => {
      ctx.demoProps.push({ a: S + 400, b: S + 6400, x, z, r: 1.6, kind: 'crystal', color: 0x4ade80, shatteredAt: S + 6200 });
      if (kind === 'eggs_shield') {
        ctx.demoProps.push({ a: S + 400, b: S + 4000, x, z, r: 2.8, h: 3.2, kind: 'dome', color: 0x38bdf8, shatteredAt: S + 3800 });
      }
    });
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [0, 4.6, 10], text: kind === 'eggs_shield' ? '先破蛋上蓝盾再拾卵 · 背蛋间隔 ≥3 码' : '每人分领一枚蛇卵 · 避开毒浪防孵化', color: '#4ade80' });
  } else if (kind === 'wrath' || kind === 'tail') {
    placeStatic(0, 0, -10, 90);
    // 坦 1 吃蛇母之怒被击退，坦 2 提前贴近立刻嘲讽接上；背后留干净击退空间
    setUnit(1, [[0, 0, 2, 96], [4200, 0, 2, 68], [5800, 0, 14, 74], [10400, -8, 6, 90], [12000, -8, 6, 92]]);
    setUnit(2, [[0, 8, 2, 98], [4400, 8, 2, 98], [5800, 0, 2, 94], [12000, 0, 2, 90]]);
    placeGroup([
      [3, -10, 0, 96], [4, 10, 0, 96], [5, -14, 8, 96], [6, 14, 8, 96],
      [7, -12, 16, 96], [8, 12, 16, 96], [9, -6, 18, 96], [10, 6, 18, 96],
      [11, -8, 10, 96], [12, 8, 10, 96],
    ]);
    ctx.casts.push([S + 1400, S + 4400, kind === 'wrath' ? 7802 : 7804, 1, 0, '', '乌拉特克']);
    ctx.demoWaves.push({ a: S + 4400, b: S + 6400, x: 0, z: -10, r0: 4, r1: 28, color: 0xf59e0b });
    ctx.labels3d.push({ a: S + 1200, b: S + 11000, uid: 2, text: kind === 'wrath' ? '主坦吃击退瞬间副坦秒接 · 首领旁禁空坦' : '提前看背后击退落点 · 稳位勿落毒区', color: '#fbbf24' });
  } else if (kind === 'fester_safe') {
    placeStatic(0, 0, -14, 84);
    // 溃烂爆发：全团聚拢进小怪脚下 10 码安全圈 (0, 8)，背蛋队友沿圈边散开互不碰撞
    const pos = [
      [1, -2, 3], [2, 2, 3], [3, -6, 6], [4, 6, 6],
      [5, -8, 9], [6, 8, 9], [7, -5, 13], [8, 5, 13],
      [9, 0, 14], [10, 0, 4], [11, -3, 9], [12, 3, 9],
    ];
    pos.forEach(([u, x, z]) => setUnit(u, [[0, x * 1.5, z + 4, 96], [4200, x, z, 96], [12000, x, z, 94]]));
    ctx.casts.push([S + 1200, S + 7600, 7806, 0, 0, '', '乌拉特克']);
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: 0, z: 8, r: 2.6, kind: 'add', color: 0x38bdf8 });
    ctx.demoZones.push({ a: S + 400, b: S + 11600, x: 0, z: 8, r: 10.0, kind: 'soak', color: 0x38bdf8 });
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [0, 4.6, 8], text: '小怪 10 码内为安全区 · 背蛋沿圈边间隔站', color: '#38bdf8' });
  } else if (kind === 'coil') {
    placeStatic(0, 0, -12, 76);
    placeGroup([[1, -3, -2, 94], [2, 3, -2, 94], [11, -4, 8, 96], [12, 4, 8, 96]]);
    // 左右两个幽魂盘卷圈 (-12, 10) 与 (12, 10)：A 组背蛋进左圈分摊交蛋，B 组接右圈，确认头顶蛋消失再撤
    [[3, -10, 2, -12, 8], [5, -16, 12, -14, 10], [7, -8, 16, -10, 12], [9, -12, 20, -12, 12]].forEach(([u, sx, sz, ix, iz]) => {
      setUnit(u, [[0, sx, sz, 96], [3400, ix, iz, 96], [6600, ix, iz, 74], [9600, sx, sz, 90], [12000, sx, sz, 94]]);
    });
    [[4, 10, 2, 12, 8], [6, 16, 12, 14, 10], [8, 8, 16, 10, 12], [10, 12, 20, 12, 12]].forEach(([u, sx, sz, ix, iz]) => {
      setUnit(u, [[0, sx, sz, 96], [3400, ix, iz, 96], [6600, ix, iz, 74], [9600, sx, sz, 90], [12000, sx, sz, 94]]);
    });
    ctx.casts.push([S + 1400, S + 6600, 7803, 0, 0, '', '乌拉特克']);
    ctx.demoZones.push({ a: S + 1400, b: S + 7000, x: -12, z: 10, r: 6.0, kind: 'soak', color: 0xa855f7 });
    ctx.demoZones.push({ a: S + 1400, b: S + 7000, x: 12, z: 10, r: 6.0, kind: 'soak', color: 0xa855f7 });
    ctx.demoWaves.push({ a: S + 6600, b: S + 8000, x: -12, z: 10, r0: 2, r1: 12, color: 0xc084fc });
    ctx.demoWaves.push({ a: S + 6600, b: S + 8000, x: 12, z: 10, r0: 2, r1: 12, color: 0xc084fc });
    ctx.labels3d.push({ a: S + 1400, b: S + 11200, pos: [0, 4.6, 10], text: '背蛋进指定分摊圈 · 确认头顶交蛋成功再撤', color: '#c084fc' });
  } else if (kind === 'wave') {
    placeStatic(0, 0, -16, 68);
    // 腐蚀浪潮：左翼先推绿浪过来，全团先靠右半场 (x > 6) 避开第一排，再从尾浪空隙回穿
    [[1, -2, -2, 10, -2], [2, 4, -2, 14, -2], [3, -4, 4, 8, 4], [4, 6, 4, 16, 4],
     [5, -8, 10, 6, 10], [6, 4, 10, 14, 10], [7, -6, 16, 8, 16], [8, 6, 16, 16, 16],
     [9, -2, 20, 10, 20], [10, 8, 20, 18, 20], [11, -4, 12, 8, 12], [12, 4, 12, 14, 12]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3400, ex, ez, 96], [8400, ex - 6, ez, 96], [12000, sx + 4, sz, 96]]);
    });
    ctx.casts.push([S + 1200, S + 8600, 7805, 0, 0, '', '乌拉特克']);
    // 左翼向南推进的三股腐蚀绿浪（安全区在右侧 x >= 6）
    ctx.demoOrbs.push({ a: S + 2000, b: S + 7600, x0: -16, z0: -14, x1: -16, z1: 28, r: 3.4, color: 0x22c55e, style: 'azerite' });
    ctx.demoOrbs.push({ a: S + 2000, b: S + 7600, x0: -6, z0: -14, x1: -6, z1: 28, r: 3.4, color: 0x22c55e, style: 'azerite' });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [10, 4.6, 10], text: '哪侧抬翼往另侧躲 · 背蛋分道穿隙勿相撞', color: '#4ade80' });
  } else if (kind === 'heart' || kind === 'return_mid') {
    placeStatic(0, 0, -14, 52);
    // 烈毒之心在中央 (0, 6) 暴露，全团躲开砸地后集中向中心交主力爆发
    [[1, -4, 0], [2, 4, 0], [3, -6, 5], [4, 6, 5], [5, -10, 8], [6, 10, 8],
     [7, -8, 12], [8, 8, 12], [9, -4, 14], [10, 4, 14], [11, -6, 10], [12, 6, 10]].forEach(([u, x, z]) => {
      setUnit(u, [[0, x * 1.4, z + 6, 94], [4200, x, z, 96], [12000, x, z, 96]]);
    });
    ctx.casts.push([S + 1400, S + 9200, 7807, 0, 0, '', '烈毒之心']);
    ctx.demoProps.push({ a: S + 1000, b: S + 11600, x: 0, z: 6, r: 3.2, h: 4.5, kind: 'crystal', color: 0xfde047 });
    ctx.demoZones.push({ a: S + 1000, b: S + 11600, x: 0, z: 6, r: 8.5, kind: 'holy', color: 0xfde047 });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 5.2, 6], text: '烈毒之心暴露 · 全团集中交爆发轰击核心', color: '#fde047' });
  } else if (kind === 'wings' || kind === 'wings_guard' || kind === 'wings_egg' || kind === 'wings_cauldron' || kind === 'grab_fang' || kind === 'wail') {
    placeStatic(0, 0, -22, 42);
    // 西翼 (-18, 6) 与东翼 (18, 6) 分成两队：破厄鳞守卫、分批解攫取毒牙、运卵进大锅、轮断痛苦哀嚎
    placeGroup([
      [1, -18, 0, 94], [3, -14, 4, 96], [5, -22, 8, 96], [7, -14, 12, 96], [9, -20, 14, 96], [11, -16, 8, 98],
      [2, 18, 0, 94], [4, 14, 4, 96], [6, 22, 8, 96], [8, 14, 12, 96], [10, 20, 14, 96], [12, 16, 8, 98],
    ]);
    if (kind === 'wings_cauldron' || kind === 'wings_egg') {
      setUnit(5, [[0, -22, 10, 96], [5800, -18, 18, 92], [12000, -16, 12, 96]]);
      setUnit(6, [[0, 22, 10, 96], [5800, 18, 18, 92], [12000, 16, 12, 96]]);
      ctx.demoZones.push({ a: S + 400, b: S + 11600, x: -18, z: 18, r: 4.0, kind: 'soak', color: 0x60a5fa });
      ctx.demoZones.push({ a: S + 400, b: S + 11600, x: 18, z: 18, r: 4.0, kind: 'soak', color: 0x60a5fa });
    }
    ctx.casts.push([S + 1400, S + 6800, kind === 'grab_fang' ? 7809 : kind === 'wail' ? 7810 : 7808, 0, 0, '', '厄鳞守卫']);
    ctx.demoProps.push({ a: S + 400, b: S + 11400, x: -18, z: 4, r: 2.6, kind: 'add', color: 0x60a5fa });
    ctx.demoProps.push({ a: S + 400, b: S + 11400, x: 18, z: 4, r: 2.6, kind: 'add', color: 0x60a5fa });
    const msg = kind === 'grab_fang' ? '攫取毒牙分批解救 · 勿齐解炸团'
      : kind === 'wail' ? '排好打断链 · 轮断两连「痛苦哀嚎」'
        : kind === 'wings_cauldron' ? '两翼运卵齐交大锅 · 立刻转火小怪'
          : '东西两翼分队 · 先杀厄鳞守卫再运卵';
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [0, 4.8, 8], text: msg, color: '#60a5fa' });
  } else {
    // 终局：毒蛇之咬吸毒 + 易爆清除朝空地放浪
    placeStatic(0, 0, -10, 14);
    placeGroup([[1, -3, 0, 92], [2, 3, 0, 92], [3, -6, 4, 94], [4, 6, 4, 94],
      [8, 6, 12, 94], [9, -4, 14, 94], [10, 4, 14, 94], [11, -5, 8, 96], [12, 5, 8, 96]]);
    // 5 号中石化毒蛇之咬，6 号在倒计时结束前靠拢吸毒；吸完后 6 号立刻跑向右侧场边 (22, 10) 朝场外放易爆清除浪
    placeStatic(5, -14, 12, 76);
    setUnit(6, [[0, -6, 12, 96], [3400, -13, 12, 84], [7400, 22, 10, 82], [12000, 12, 12, 94]]);
    placeStatic(7, -8, 18, 94);
    ctx.casts.push([S + 1200, S + 7800, 7811, 5, 0, '', '乌拉特克']);
    ctx.demoZones.push({ a: S + 800, b: S + 4400, x: -14, z: 12, r: 4.0, kind: 'soak', color: 0xf43f5e });
    ctx.demoBeams.push({ a: S + 6800, fireStart: S + 7600, fireEnd: S + 10800, x0: 22, z0: 10, x1: 34, z1: 10, width: 2.2, color: 0x4ade80 });
    ctx.labels3d.push({ a: S + 1000, b: S + 4600, uid: 5, text: '毒蛇之咬 · 指定队友按时靠拢吸毒', color: '#f43f5e' });
    ctx.labels3d.push({ a: S + 5000, b: S + 11400, uid: 6, text: '吸完毒立刻去场边 · 易爆清除箭头朝场外', color: '#4ade80' });
  }

  return ctx;
}

export function build78DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 78,
    name: '乌拉特克',
    isMythic,
    slotCount: isMythic ? 29 : 24,
    makeSlot: makeSlotConfig,
    book: BOOK_78,
    mapRadius: 48,
    colors: [0x4cf0a4, 0xfde047],
  });
}

export function compute78DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 2.0, z: 4, yaw: -0.18 + 0.36 * f, pitch: 0.80, dist: 62 };
}
