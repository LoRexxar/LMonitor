// 41 盘魂者内克扎莉（烈毒之渊 1 号）独立机制沙盘（英雄 13 章 / 史诗 13 章）
import { clamp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const BOOK_41 = {
  4101: ['盘魂点燃', '#f59e0b'],
  4102: ['精华撕裂', '#eab308'],
  4103: ['碧绿旋涡', '#22c55e'],
  4104: ['附身弹幕', '#a855f7'],
  4105: ['紧攫深渊 · 下井', '#38bdf8'],
  4106: ['盘魂者诅咒', '#ef4444'],
  4107: ['觉醒仪式 · 灵魂转移', '#c084fc'],
  4108: ['噬灭烈焰', '#f97316'],
  4109: ['祈求 · 停手防沉默', '#fde047'],
};

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  // 中央盘魂之井 (0, 0, r=6.5) 常驻标识
  ctx.demoProps.push({ a: S, b: S + 12000, x: 0, z: 0, r: 6.2, h: 2.2, kind: 'rift', color: 0x38bdf8 });

  // ── Slot 0: 开场站位 / 盘魂点燃（坦克正面朝外，留出井口通道） ──────────────
  if (slot === 0) {
    placeStatic(0, 0, -14, 98);
    placeStatic(1, 0, -24, 96);
    placeStatic(2, -7, -20, 98);
    placeGroup([
      [3, -5, -9, 98], [4, 5, -9, 98], [5, -15, -4, 98], [6, 15, -4, 98],
      [7, -14, 10, 98], [8, 14, 10, 98], [9, -6, 16, 98], [10, 6, 16, 98],
      [11, -9, -1, 98], [12, 9, -1, 98],
    ]);
    ctx.casts.push([S + 2000, S + 6000, 4101, 1, 0, '', '盘魂者内克扎莉']);
    ctx.demoCones.push({ a: S + 2000, impact: S + 5600, end: S + 6600, x: 0, z: -14, dirX: 0, dirZ: -1, length: 18, arc: 1.0, color: 0xf59e0b });
    ctx.labels3d.push({ a: S + 1000, b: S + 11400, pos: [0, 3.8, 0], text: isMythic ? '盘魂之井 · 留出下井通道' : '盘魂之井 · 留出放圈路线', color: '#38bdf8' });
    ctx.labels3d.push({ a: S + 1800, b: S + 9600, uid: 1, text: '坦克把正面转朝场外', color: '#fbbf24' });
  }

  // ── Slot 1: 精华撕裂（H: 金圈外放留教徒 / M: 抵住拉扯往外跑+留击飞空位） ──
  else if (slot === 1) {
    placeStatic(0, 0, -14, 93);
    placeGroup([[1, 0, -23, 96], [2, -7, -19, 96], [3, -5, -10, 98], [4, 5, -10, 98],
      [7, -12, 12, 98], [8, 12, 12, 98], [9, -4, 16, 98], [10, 4, 16, 98], [11, -8, 6, 98], [12, 8, 6, 98]]);
    // 点名 5/6 号主动远离井口与大团跑向左右外围空地
    setUnit(5, [[0, -10, -2, 98], [4200, -24, 6, 86], [7600, -28, 10, 74], [12000, -18, 8, 90]]);
    setUnit(6, [[0, 10, -2, 98], [4200, 24, 6, 86], [7600, 28, 10, 74], [12000, 18, 8, 90]]);
    ctx.casts.push([S + 1400, S + 5600, 4102, 5, 0, '', '盘魂者内克扎莉']);
    ctx.demoZones.push({ a: S + 1400, b: S + 6800, x: -24, z: 6, r: 5.0, kind: 'holy', color: 0xeab308 });
    ctx.demoZones.push({ a: S + 1400, b: S + 6800, x: 24, z: 6, r: 5.0, kind: 'holy', color: 0xeab308 });
    ctx.demoProps.push({ a: S + 6800, b: S + 11800, x: -24, z: 6, r: 2.2, kind: 'add', color: 0x22c55e });
    ctx.demoProps.push({ a: S + 6800, b: S + 11800, x: 24, z: 6, r: 2.2, kind: 'add', color: 0x22c55e });
    ctx.labels3d.push({ a: S + 1400, b: S + 10600, uid: 5, text: isMythic ? '往外跑抵住拉扯 · 背后留击飞位' : '金圈带往外圈空地 · 原地留教徒', color: '#fde047' });
  }

  // ── Slot 2: H=碧绿旋涡（绕井绿圈找空隙） / M=附身弹幕（先带人少处再横移）
  else if (slot === 2) {
    placeStatic(0, 0, -14, 88);
    placeGroup([[1, 0, -23, 95], [2, -7, -19, 96], [3, -5, -10, 98], [4, 5, -10, 98], [11, -8, 12, 98], [12, 8, 12, 98]]);
    if (!isMythic) {
      // 绿圈绕中央井逆时针公转，远程顺圈边侧移找空隙穿过
      [[5, -14, 4, -18, 14], [6, 14, 4, 18, -4], [7, -10, 14, -2, 20], [8, 10, 14, 18, 10],
       [9, -16, -6, -20, 4], [10, 16, -6, 12, -14]].forEach(([u, sx, sz, ex, ez]) => {
        setUnit(u, [[0, sx, sz, 98], [5200, ex, ez, 98], [12000, sx, sz, 98]]);
      });
      ctx.demoProps.push({ a: S + 400, b: S + 11800, x: -12, z: -2, xEnd: -4, zEnd: 13, r: 4.0, kind: 'rift', color: 0x22c55e });
      ctx.demoProps.push({ a: S + 400, b: S + 11800, x: 12, z: 2, xEnd: 4, zEnd: -13, r: 4.0, kind: 'rift', color: 0x22c55e });
      ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [-8, 3.8, 8], text: '碧绿旋涡绕井旋转 · 找空隙穿行勿挤井口', color: '#4ade80' });
    } else {
      // 史诗附身弹幕：点名 5 号先往人少右侧带，幽灵锁定后 5 号横向撤出弹道 >= 8 码
      setUnit(5, [[0, 12, 4, 98], [3400, 18, 2, 96], [5600, 18, 12, 96], [12000, 14, 12, 96]]);
      placeGroup([[6, -14, 6, 98], [7, -10, 14, 98], [8, 4, 16, 98], [9, -16, -4, 98], [10, -4, 18, 98]]);
      ctx.casts.push([S + 1400, S + 4600, 4104, 5, 0, '', '盘魂者内克扎莉']);
      ctx.demoBeams.push({ a: S + 1400, lockAt: S + 4200, fireStart: S + 5600, fireEnd: S + 10200, x0: 0, z0: -14, x1: 24, z1: 4, width: 2.4, color: 0xa855f7 });
      ctx.demoOrbs.push({ a: S + 5600, b: S + 9600, x0: 0, z0: -14, x1: 24, z1: 4, r: 1.8, color: 0xc084fc, style: 'void' });
      ctx.labels3d.push({ a: S + 1400, b: S + 5400, uid: 5, text: '先往人少处引导弹幕', color: '#c084fc' });
      ctx.labels3d.push({ a: S + 5500, b: S + 11200, uid: 5, text: '横向侧步躲幽灵 · 绝不直线后退', color: '#5ef9d8' });
    }
  }

  // ── Slot 3: H=附身弹幕（坦克引开+侧躲） / M=紧攫深渊（进井组带治疗下井） ──
  else if (slot === 3) {
    placeStatic(0, 0, -14, 82);
    if (!isMythic) {
      setUnit(1, [[0, 0, -23, 96], [3600, 10, -23, 92], [5800, 10, -14, 92], [12000, 2, -22, 94]]);
      placeGroup([[2, -8, -20, 98], [3, -6, -9, 98], [4, -2, -8, 98], [5, -14, 4, 98], [6, -12, 12, 98],
        [7, -4, 15, 98], [8, 6, 15, 98], [9, 14, 12, 98], [10, 16, 4, 98], [11, -8, 6, 98], [12, 8, 8, 98]]);
      ctx.casts.push([S + 1400, S + 4600, 4104, 1, 0, '', '盘魂者内克扎莉']);
      ctx.demoBeams.push({ a: S + 1400, lockAt: S + 4200, fireStart: S + 5600, fireEnd: S + 10200, x0: 0, z0: -14, x1: 18, z1: -26, width: 2.4, color: 0xa855f7 });
      ctx.labels3d.push({ a: S + 1400, b: S + 10600, uid: 1, text: '坦克把弹幕引向场外 · 锁定后侧步让过', color: '#c084fc' });
    } else {
      placeGroup([[1, 0, -23, 96], [2, -8, -20, 96], [4, -6, -10, 96], [7, -18, 12, 96], [8, 18, 12, 96], [9, -12, 20, 96], [10, 12, 20, 96], [12, 16, 2, 96]]);
      // 进井组 3/5/6/11（带治疗）主动步入井口 (0,0)，其余队员保持 >= 15 码防误吸
      [[3, -8, -8, -2, -2], [5, -12, 6, -3, 2], [6, 12, 6, 3, 2], [11, 0, 12, 0, 3]].forEach(([u, sx, sz, ex, ez]) => {
        setUnit(u, [[0, sx, sz, 98], [4600, ex, ez, 92], [12000, ex, ez, 90]]);
      });
      ctx.casts.push([S + 1400, S + 6600, 4105, 0, 0, '', '盘魂者内克扎莉']);
      ctx.demoZones.push({ a: S + 1400, b: S + 11400, x: 0, z: 0, r: 7.5, kind: 'soak', color: 0x38bdf8 });
      ctx.labels3d.push({ a: S + 1400, b: S + 11400, pos: [0, 4.4, 0], text: '进井组带治疗下井 · 其余人远离井口', color: '#38bdf8' });
    }
  }

  // ── Slot 4: H=仪式前撤离 / M=盘魂者诅咒（井下打断+躲精魂集火回响） ────────
  else if (slot === 4) {
    if (!isMythic) {
      setUnit(0, [[0, 0, -14, 76], [5600, 0, -14, 74], [9600, 0, 0, 74], [12000, 0, 0, 74]]);
      // 全团从井口 8 码内主动外撤至 16+ 码环带
      [[1, 0, -18, 0, -24], [2, -6, -15, -10, -22], [3, -5, -9, -14, -14], [4, 5, -9, 14, -14],
       [5, -9, 2, -20, 4], [6, 9, 2, 20, 4], [7, -8, 10, -16, 16], [8, 8, 10, 16, 16],
       [9, -3, 12, -6, 20], [10, 3, 12, 6, 20], [11, -6, 6, -14, 10], [12, 6, 6, 14, 10]].forEach(([u, sx, sz, ex, ez]) => {
        setUnit(u, [[0, sx, sz, 96], [4800, ex, ez, 96], [12000, ex, ez, 96]]);
      });
      ctx.demoZones.push({ a: S + 1000, b: S + 11400, x: 0, z: 0, r: 12, kind: 'danger', color: 0xf43f5e });
      ctx.labels3d.push({ a: S + 1200, b: S + 11200, pos: [0, 4.8, 0], text: '首领退回井中 · 全员提前撤离井口', color: '#fbbf24' });
    } else {
      placeStatic(0, 0, -22, 76);
      placeGroup([[1, 0, -28, 94], [2, -6, -26, 94], [4, -4, -16, 94], [7, -18, 16, 94], [8, 18, 16, 94], [9, -12, 22, 94], [10, 12, 22, 94], [12, 16, 10, 94]]);
      // 井下小队 3/5/6/11 绕着游动精魂走，优先打断盘魂者诅咒并集火回响
      setUnit(3, [[0, -6, 2, 96], [4200, -4, -4, 92], [8400, 4, -4, 90], [12000, 4, 2, 94]]);
      setUnit(5, [[0, -8, 6, 96], [5600, -10, -2, 94], [12000, -6, 6, 96]]);
      setUnit(6, [[0, 8, 6, 96], [5600, 10, -2, 94], [12000, 6, 6, 96]]);
      placeStatic(11, 0, 8, 96);
      ctx.casts.push([S + 1800, S + 4400, 4106, 3, 0, '', '盘魂回响']);
      ctx.demoProps.push({ a: S + 600, b: S + 10200, x: 0, z: -2, r: 2.6, kind: 'add', color: 0xc084fc, shatteredAt: S + 9800 });
      ctx.demoProps.push({ a: S + 1000, b: S + 11400, x: -10, z: 4, xEnd: 10, zEnd: 4, r: 1.8, kind: 'wraith', color: 0x38bdf8 });
      ctx.labels3d.push({ a: S + 1400, b: S + 5600, pos: [0, 4.4, -2], text: '秒断「盘魂者诅咒」· 漏断整组弹出', color: '#f43f5e' });
      ctx.labels3d.push({ a: S + 5800, b: S + 11400, uid: 3, text: '绕游动精魂 · 集火打完回响出井', color: '#5ef9d8' });
    }
  }

  // ── Slot 5/6/8/11: 觉醒仪式 · 灵魂转移（顺连线集火回响，切勿猛打免疫首领） ─
  else if (slot === 5 || slot === 6 || slot === 8 || slot === 11) {
    placeStatic(0, 0, 0, 66 - slot * 2);
    // 左上回响 (-18, -10) 与右上回响 (18, -10) 连线至中央首领，全团先集火左侧再转右侧
    const focusLeft = slot === 5 || slot === 6;
    const tx = focusLeft ? -16 : 16;
    placeGroup([
      [1, tx + 2, -6, 94], [2, tx - 3, -6, 94], [3, tx - 4, -12, 96], [4, tx + 4, -12, 96],
      [5, tx * 0.6 - 4, 4, 96], [6, tx * 0.6 + 4, 4, 96], [7, tx * 0.5 - 6, 10, 96], [8, tx * 0.5 + 6, 10, 96],
      [9, 0, 14, 96], [10, tx * 0.4, 16, 96], [11, tx * 0.5 - 2, 0, 96], [12, tx * 0.5 + 2, 0, 96],
    ]);
    ctx.casts.push([S + 1400, S + 7200, 4107, 0, 0, '', '盘魂者内克扎莉']);
    ctx.demoProps.push({ a: S + 400, b: S + 10600, x: -18, z: -10, r: 2.8, kind: 'add', color: 0xc084fc, shatteredAt: focusLeft ? S + 9800 : undefined });
    ctx.demoProps.push({ a: S + 400, b: S + 10600, x: 18, z: -10, r: 2.8, kind: 'add', color: 0xc084fc, shatteredAt: !focusLeft ? S + 9800 : undefined });
    ctx.demoLines.push({ a: S + 600, b: S + 9800, p0: { x: 0, z: 0 }, p1: { x: -18, z: -10 }, color: 0xc084fc, width: 1.4 });
    ctx.demoLines.push({ a: S + 600, b: S + 9800, p0: { x: 0, z: 0 }, p1: { x: 18, z: -10 }, color: 0xc084fc, width: 1.4 });
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [tx, 4.8, -10], text: '顺连线集火同一只回响 · 首领免疫勿贪', color: '#c084fc' });
  }

  // ── Slot 7: 噬灭烈焰（带火跑过场上残骸烧毁，队友让开路径） ───────────────
  else if (slot === 7) {
    placeStatic(0, 0, 0, 56);
    placeGroup([[1, -12, -12, 94], [2, -6, -14, 94], [3, -10, -8, 94], [4, -4, -10, 94],
      [7, -14, 8, 94], [8, -8, 12, 94], [9, -16, 2, 94], [10, -12, 14, 94], [11, -8, 4, 96], [12, -12, 0, 96]]);
    // 点名 5 号和 6 号带着噬灭烈焰依次扫过右侧两堆残骸 (16, -8) 与 (18, 10) 将其彻底烧毁
    setUnit(5, [[0, 6, -12, 96], [4200, 16, -8, 86], [8400, 22, -2, 88], [12000, 14, -2, 94]]);
    setUnit(6, [[0, 6, 12, 96], [4200, 18, 10, 86], [8400, 22, 16, 88], [12000, 14, 14, 94]]);
    ctx.casts.push([S + 1400, S + 8400, 4108, 5, 0, '', '盘魂者内克扎莉']);
    ctx.demoProps.push({ a: S + 200, b: S + 4600, x: 16, z: -8, r: 2.2, kind: 'crystal', color: 0xf97316, shatteredAt: S + 4300 });
    ctx.demoProps.push({ a: S + 200, b: S + 4600, x: 18, z: 10, r: 2.2, kind: 'crystal', color: 0xf97316, shatteredAt: S + 4300 });
    ctx.demoZones.push({ a: S + 1800, b: S + 9200, x: 16, z: -8, r: 4.5, kind: 'fissure', color: 0xf97316 });
    ctx.demoZones.push({ a: S + 1800, b: S + 9200, x: 18, z: 10, r: 4.5, kind: 'fissure', color: 0xf97316 });
    ctx.labels3d.push({ a: S + 1400, b: S + 10400, uid: 5, text: '带火扫过残骸彻底烧毁 · 队友让路', color: '#fb923c' });
  }

  // ── Slot 9: 回到盘魂之井 / 解除盘卷（坦克接正面，准备祈求） ────────────────
  else if (slot === 9) {
    setUnit(0, [[0, 0, 0, 44], [4800, 0, -14, 42], [12000, 0, -14, 40]]);
    setUnit(1, [[0, 0, -18, 94], [4800, 0, -24, 92], [12000, 0, -24, 90]]);
    placeGroup([
      [2, -8, -20, 96], [3, -6, -9, 96], [4, 6, -9, 96], [5, -14, 4, 96], [6, 14, 4, 96],
      [7, -10, 14, 96], [8, 10, 14, 96], [9, -4, 16, 96], [10, 4, 16, 96], [11, -8, 8, 96], [12, 8, 8, 96],
    ]);
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, uid: 1, text: '首领返回外场 · 坦克稳接正面准备祈求', color: '#5ef9d8' });
  }

  // ── Slot 10: 祈求（读条快结束时远程与治疗必须停手，防被反制沉默 3 秒） ────
  else if (slot === 10) {
    placeStatic(0, 0, -14, 34);
    placeGroup([
      [1, 0, -24, 92], [2, -7, -20, 94], [3, -5, -9, 94], [4, 5, -9, 94],
      [5, -14, 4, 96], [6, 14, 4, 96], [7, -10, 14, 96], [8, 10, 14, 96],
      [9, -4, 16, 96], [10, 4, 16, 96], [11, -8, 8, 96], [12, 8, 8, 96],
    ]);
    ctx.casts.push([S + 1600, S + 6800, 4109, 0, 0, '', '盘魂者内克扎莉']);
    ctx.demoWaves.push({ a: S + 6800, b: S + 9200, x: 0, z: -14, r0: 4, r1: 42, color: 0xfde047 });
    ctx.labels3d.push({ a: S + 1600, b: S + 6800, uid: 5, text: '祈求结算前 1 秒停手 · 禁贪读条防沉默', color: '#fde047' });
    ctx.labels3d.push({ a: S + 7000, b: S + 11400, uid: 11, text: '冲击结束 · 立即恢复读条治疗', color: '#5ef9d8' });
  }

  // ── Slot 12: 收尾（清眼前目标，留井口空位稳步斩杀） ────────────────────────
  else {
    placeStatic(0, 0, -14, 10);
    placeGroup([
      [1, 0, -24, 90], [2, -7, -20, 92], [3, -5, -9, 92], [4, 5, -9, 92],
      [5, -14, 4, 92], [6, 14, 4, 92], [7, -10, 14, 92], [8, 10, 14, 92],
      [9, -4, 16, 92], [10, 4, 16, 92], [11, -8, 8, 92], [12, 8, 8, 92],
    ]);
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [0, 3.8, 0], text: '留出井口安全区 · 全力收尾斩杀', color: '#5ef9d8' });
  }

  return ctx;
}

export function build41DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 41,
    name: '盘魂者内克扎莉',
    isMythic,
    slotCount: 13,
    makeSlot: makeSlotConfig,
    book: BOOK_41,
    mapRadius: 46,
    colors: [0x8e6bff, 0x38bdf8],
  });
}

export function compute41DemoCamera(slot, demoFrac) {
  const f = clamp(demoFrac, 0, 1);
  if (slot === 0) return { x: 0, y: 1.8, z: -8, yaw: 0.2 - 0.4 * f, pitch: 0.78, dist: 56 };
  if (slot === 1) return { x: 0, y: 1.8, z: 2, yaw: -0.25 + 0.5 * f, pitch: 0.80, dist: 62 };
  if (slot === 2 || slot === 3) return { x: 2, y: 1.8, z: -4, yaw: 0.18 - 0.36 * f, pitch: 0.78, dist: 58 };
  if (slot === 4) return { x: 0, y: 1.8, z: 0, yaw: -0.2 + 0.4 * f, pitch: 0.76, dist: 52 };
  if (slot === 7) return { x: 8, y: 1.8, z: 0, yaw: -0.3 + 0.3 * f, pitch: 0.76, dist: 56 };
  return { x: 0, y: 1.8, z: -4, yaw: -0.18 + 0.36 * f, pitch: 0.78, dist: 58 };
}
