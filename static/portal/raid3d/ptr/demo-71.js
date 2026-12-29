// 71 双子毒牙（烈毒之渊 6 号）独立机制沙盘（英雄 14 章 / 史诗 13 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_71 = {
  7101: ['腐蚀洪流 / 鲜血洪流', '#22c55e'],
  7102: ['碎石击 · 补空圈', '#f59e0b'],
  7103: ['唤醒子嗣 · 分工打断', '#84cc16'],
  7104: ['盘卷脓液 · 外放毒池', '#f43f5e'],
  7105: ['搅动深渊 · 找空隙避浪', '#38bdf8'],
  7106: ['贪婪盛宴 · 三组轮换分摊', '#ef4444'],
  7107: ['倒刺壁垒 · 群控破盾接球', '#c084fc'],
  7108: ['血色风暴 · 迎球穿射线', '#fb7185'],
};

function canonicalKind(slot, isMythic) {
  if (!isMythic) {
    return ['torrent', 'rocks', 'snakes', 'pool', 'wave', 'feast', 'torrent', 'feast', 'storm', 'torrent', 'move_se', 'snakes', 'feast', 'finish'][slot] || 'finish';
  }
  return ['split', 'torrent', 'barrier', 'snakes', 'feast', 'poison10', 'snakes', 'feast', 'storm_beam', 'regroup', 'snakes', 'feast', 'finish'][slot] || 'finish';
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalKind(slot, isMythic);

  // 另一只双子常驻右侧 (14, -10)
  if (kind !== 'finish' && kind !== 'storm_beam') {
    ctx.demoProps.push({ a: S, b: S + 12000, x: 14, z: -10, r: 3.6, kind: 'add', color: 0x68e8d0 });
  }

  if (kind === 'torrent' || kind === 'split') {
    placeStatic(0, -14, -10, 94);
    placeGroup([
      [1, -14, 0, 82], [2, 14, 0, 92], [3, -6, -6, 96], [4, 6, -6, 96],
      [5, -20, 10, 96], [6, -6, 12, 96], [7, 6, 12, 96], [8, 20, 10, 96],
      [9, -12, 18, 96], [10, 12, 18, 96], [11, -8, 6, 98], [12, 8, 6, 98],
    ]);
    ctx.casts.push([S + 1400, S + 6400, 7101, 1, 0, '', '双子毒牙']);
    ctx.demoBeams.push({ a: S + 1400, lockAt: S + 2600, fireStart: S + 3000, fireEnd: S + 8400, x0: -14, z0: -10, x1: -14, z1: 4, width: 2.0, color: isMythic ? 0xef4444 : 0x22c55e });
    ctx.labels3d.push({ a: S + 1400, b: S + 10800, uid: 1, text: isMythic ? '双洪流开减伤 · 治疗优先刷吸收盾' : '洪流朝坦克 · 队友避开溅射范围', color: '#fb7185' });
  } else if (kind === 'rocks' || kind === 'poison10') {
    placeStatic(0, -14, -10, 88);
    placeGroup([[1, -14, 0, 94], [2, 14, 0, 94], [3, -8, -4, 96], [4, 8, -4, 96], [11, -8, 10, 96], [12, 8, 10, 96]]);
    // 三个落点圈 (-14, 14), (0, 16), (14, 14) 分别由 5/7/9 精准进圈补位，6/8/10 待命替补
    [[5, -18, 10, -14, 14], [7, -4, 12, 0, 16], [9, 18, 10, 14, 14]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [4200, ex, ez, 82], [9000, sx, sz, 92], [12000, sx, sz, 96]]);
    });
    placeGroup([[6, -10, 20, 96], [8, 6, 20, 96], [10, 16, 18, 96]]);
    ctx.casts.push([S + 1200, S + 5200, 7102, 0, 0, '', '双子毒牙']);
    [[-14, 14], [0, 16], [14, 14]].forEach(([x, z]) => {
      ctx.demoZones.push({ a: S + 1200, b: S + 5600, x, z, r: 3.6, kind: 'soak', color: 0xf59e0b });
    });
    ctx.labels3d.push({ a: S + 1200, b: S + 10600, pos: [0, 4.4, 16], text: kind === 'poison10' ? '叠满 10 层必死 · 高层喊队友替补接球' : '三处落点各进一人 · 扫一眼补空圈', color: '#fbbf24' });
  } else if (kind === 'barrier') {
    placeStatic(0, -14, -10, 82);
    placeGroup([[1, -14, 0, 94], [2, 14, 0, 94], [3, -6, 6, 96], [4, 6, 6, 96], [9, -12, 18, 96], [10, 12, 18, 96], [11, -8, 12, 96], [12, 8, 12, 96]]);
    // 先由远程交群控打碎血刺壁垒 (t=4400)，随后 5/6/7/8 再进场一人接一颗球
    [[5, -14, 14, -8, 10], [6, 14, 14, 8, 10], [7, -6, 18, -3, 12], [8, 6, 18, 3, 12]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [4400, sx, sz, 96], [7600, ex, ez, 82], [11200, sx, sz, 94], [12000, sx, sz, 96]]);
    });
    ctx.casts.push([S + 1000, S + 4400, 7107, 0, 0, '', '双子毒牙']);
    ctx.demoProps.push({ a: S + 400, b: S + 4600, x: 0, z: 11, r: 10.5, h: 4.5, kind: 'dome', color: 0xef4444, shatteredAt: S + 4450 });
    [[-8, 10], [8, 10], [-3, 12], [3, 12]].forEach(([x, z]) => {
      ctx.demoProps.push({ a: S + 400, b: S + 7800, x, z, r: 1.5, kind: 'crystal', color: 0xc084fc, shatteredAt: S + 7600 });
    });
    ctx.labels3d.push({ a: S + 600, b: S + 4400, pos: [0, 5.2, 11], text: '先交群控破倒刺壁垒', color: '#f43f5e' });
    ctx.labels3d.push({ a: S + 4600, b: S + 11200, pos: [0, 4.4, 11], text: '壁垒破后再进场一人接一颗球', color: '#5ef9d8' });
  } else if (kind === 'snakes') {
    placeStatic(0, -14, -10, 74);
    placeGroup([
      [1, -14, 0, 94], [2, 14, 0, 94], [3, -10, 6, 96], [4, 10, 6, 96],
      [5, -16, 12, 96], [6, 16, 12, 96], [7, -8, 14, 96], [8, 8, 14, 96],
      [9, -12, 18, 96], [10, 12, 18, 96], [11, -6, 8, 96], [12, 6, 8, 96],
    ]);
    ctx.casts.push([S + 1400, S + 5600, 7103, 3, 0, '', '毒牙子嗣']);
    ctx.demoProps.push({ a: S + 600, b: S + 10200, x: -10, z: 10, r: 2.2, kind: 'add', color: 0x84cc16, shatteredAt: S + 9800 });
    ctx.demoProps.push({ a: S + 600, b: S + 10600, x: 10, z: 10, r: 2.2, kind: 'add', color: 0x84cc16, shatteredAt: S + 10200 });
    ctx.demoLines.push({ a: S + 2000, b: S + 6200, p0: { uid: 3 }, p1: { x: -10, z: 10 }, color: 0x38bdf8, width: 1.3 });
    ctx.demoLines.push({ a: S + 2000, b: S + 6200, p0: { uid: 4 }, p1: { x: 10, z: 10 }, color: 0x38bdf8, width: 1.3 });
    ctx.labels3d.push({ a: S + 1200, b: S + 10600, pos: [0, 4.4, 10], text: '左右分工转火小蛇 · 打断错开交勿重', color: '#a3e635' });
  } else if (kind === 'pool' || kind === 'wave') {
    placeStatic(0, -14, -10, 66);
    placeGroup([[1, -14, 0, 94], [2, 14, 0, 94], [3, -6, 0, 96], [4, 6, 0, 96],
      [7, -8, 12, 96], [8, 8, 12, 96], [9, -2, 14, 96], [10, 2, 14, 96], [11, -5, 8, 96], [12, 5, 8, 96]]);
    // 点名 5/6 号分开把红圈毒池放到左右最外沿 (-24, 14) 与 (24, 14)，落地再归队，浪从空隙穿行
    setUnit(5, [[0, -12, 10, 96], [4800, -24, 14, 88], [9200, -12, 12, 94], [12000, -12, 12, 96]]);
    setUnit(6, [[0, 12, 10, 96], [4800, 24, 14, 88], [9200, 12, 12, 94], [12000, 12, 12, 96]]);
    ctx.casts.push([S + 1400, S + 5000, kind === 'pool' ? 7104 : 7105, 5, 0, '', '双子毒牙']);
    ctx.demoZones.push({ a: S + 4800, b: S + 11800, x: -24, z: 14, r: 5.2, kind: 'fissure', color: 0x22c55e });
    ctx.demoZones.push({ a: S + 4800, b: S + 11800, x: 24, z: 14, r: 5.2, kind: 'fissure', color: 0x22c55e });
    if (kind === 'wave') {
      ctx.demoWaves.push({ a: S + 3200, b: S + 8400, x: 0, z: -12, r0: 6, r1: 42, color: 0x38bdf8 });
    }
    ctx.labels3d.push({ a: S + 1400, b: S + 11200, uid: 5, text: kind === 'pool' ? '红圈分开外放 · 留出中场回撤通道' : '先看浪与毒池空隙 · 站稳勿踩另一滩毒', color: '#4ade80' });
  } else if (kind === 'feast') {
    placeStatic(0, -10, -10, 52);
    placeGroup([[1, -10, 0, 92], [2, 12, 0, 94], [11, -5, 10, 96], [12, 5, 10, 96]]);
    // 三组轮流进中央 (0, 6) 接贪婪盛宴三次分摊（1组: 5/6, 2组: 7/8, 3组: 3/4），接完立刻撤离给下组让位
    [[5, -14, 10, -2, 6, 1800, 4200], [6, 14, 10, 2, 6, 1800, 4200],
     [7, -14, 16, -2, 6, 4800, 7200], [8, 14, 16, 2, 6, 4800, 7200],
     [3, -8, -2, -2, 6, 7800, 10200], [4, 8, -2, 2, 6, 7800, 10200]].forEach(([u, sx, sz, ix, iz, a, b]) => {
      setUnit(u, [[0, sx, sz, 96], [a, sx, sz, 96], [a + 1200, ix, iz, 96], [b, ix, iz, 74], [b + 1400, sx, sz, 90], [12000, sx, sz, 94]]);
    });
    placeGroup([[9, -10, 20, 96], [10, 10, 20, 96]]);
    ctx.casts.push([S + 1600, S + 10200, 7106, 0, 0, '', '双子毒牙']);
    ctx.demoZones.push({ a: S + 1600, b: S + 10600, x: 0, z: 6, r: 6.0, kind: 'soak', color: 0xef4444 });
    [4000, 7000, 10000].forEach(t => ctx.demoWaves.push({ a: S + t, b: S + t + 1000, x: 0, z: 6, r0: 2, r1: 12, color: 0xf43f5e }));
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 4.6, 6], text: '贪婪盛宴三连 · 三组严格轮换，背后勿贴池', color: '#fb7185' });
  } else if (kind === 'storm' || kind === 'storm_beam') {
    placeStatic(0, 0, -18, 36);
    // 血色风暴：全团在场中绕行避开连续红圈与旋转血线
    [[1, -8, 2, -12, -4], [2, 8, 2, 12, -4], [3, -10, 8, -4, 14], [4, 10, 8, 4, 14],
     [5, -14, 12, -8, 18], [6, 14, 12, 8, 18], [7, -6, 16, 4, 16], [8, 6, 16, -4, 16],
     [9, -12, 4, -14, 10], [10, 12, 4, 14, 10], [11, -4, 8, -8, 12], [12, 4, 8, 8, 12]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 94], [5800, ex, ez, 92], [12000, sx, sz, 94]]);
    });
    ctx.casts.push([S + 1200, S + 10200, 7108, 0, 0, '', '双子毒牙']);
    [[-16, 0], [0, 4], [16, 0], [-6, 22], [6, 22]].forEach(([x, z], i) => {
      ctx.demoZones.push({ a: S + 1200 + i * 1200, b: S + 6400 + i * 1200, x, z, r: 4.0, kind: 'danger', color: 0xf43f5e });
    });
    if (kind === 'storm_beam') {
      ctx.demoBeams.push({ a: S + 1600, fireStart: S + 2400, fireEnd: S + 10400, x0: 0, z0: 4, x1: 26, z1: 4, width: 1.8, color: 0xf43f5e });
      ctx.demoBeams.push({ a: S + 1600, fireStart: S + 2400, fireEnd: S + 10400, x0: 0, z0: 4, x1: -26, z1: 4, width: 1.8, color: 0xf43f5e });
    }
    ctx.labels3d.push({ a: S + 1000, b: S + 11400, pos: [0, 4.8, 8], text: kind === 'storm_beam' ? '迎着旋转小球穿射线 · 脚下血圈同步让开' : '小步挪开连续红圈 · 留出空地躲后续洪流', color: '#fb7185' });
  } else {
    // 换位东南 / 收尾单王
    placeStatic(0, 10, 6, 16);
    placeGroup([
      [1, 10, -4, 92], [2, 16, -2, 94], [3, 4, 8, 94], [4, 14, 12, 94],
      [5, -2, 14, 94], [6, 8, 18, 94], [7, -6, 10, 94], [8, 2, 18, 94],
      [9, -4, 18, 94], [10, 14, 18, 94], [11, 2, 12, 96], [12, 8, 14, 96],
    ]);
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, uid: 1, text: kind === 'finish' ? '仅剩一王 · 摆稳朝向侧面全力斩杀' : '转至东南干净半场 · 重分两边打断', color: '#5ef9d8' });
  }

  return ctx;
}

export function build71DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 71,
    name: '双子毒牙',
    isMythic,
    slotCount: isMythic ? 13 : 14,
    makeSlot: makeSlotConfig,
    book: BOOK_71,
    mapRadius: 46,
    colors: [0x68e8d0, 0xf43f5e],
  });
}

export function compute71DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  return { x: 0, y: 1.8, z: 4, yaw: -0.18 + 0.36 * f, pitch: 0.78, dist: 58 };
}
