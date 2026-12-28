// 2905 维希拉斯「独立机制沙盘演示」编排模块（英雄 10 章 + 史诗 9 章）：
// 严格对齐 12.2 真实炮桥几何（东炮 40.0, 53.6 / 西炮 -38.6, 53.8，复现实景 3D 泰坦火炮模型）与独立审阅零穿帮红线：
// 不稳定能量（5码爆发+远离炮桥通道放幽影凝体）、虚爪猛击（+300% 4倍易伤22s+击退+6s后离通道放凝体）、
// 宇宙碰撞（无弹药10码分摊缩毒瘴，搬运者禁进圈/禁踩毒瘴）、护盾穹顶（全团进罩吃60%减伤挡10s欧米伽光束，坦克站罩内边缘把Boss/神谕者/小怪全拉在罩外！）、
// 热能排放与泰坦排斥轮换（H 20s / M 300s 5分钟全团排班！）、巨型炮弹（+50%易伤20s / 史诗破神谕者99%壳壁压75%逼退）、
// 护送搬运（截杀掘地者防2s昏迷跳跃+断飞翼喷吐防50%减速+无弹队友肉身挡黑暗之力宝珠）、破界炮弹（回中场防坠桥拿12s不稳定，史诗间隔错峰撞凝体防连吃可怖震颤）。
import { clamp, lerp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=2';

const EAST_X = 40.0;
const WEST_X = -38.6;
const CANNONS = [{ x: EAST_X, z: 53.6 }, { x: WEST_X, z: 53.8 }];

function makeSlot(slot, isMythic) {
  const c = createSlotContext(slot);
  const { S, casts, damage, marks, notes, labels3d, demoZones, demoCones, demoBeams, demoOrbs, demoProps, demoWaves, demoLines } = c;

  const kind = isMythic ? [
    'unstable', 'collision1', 'mega_oracle1', 'claw_repel', 'collision2',
    'mega_oracle2', 'escort_break', 'mega_oracle3', 'omega_dome',
  ][slot] : [
    'unstable', 'claw', 'collision1', 'omega_dome1', 'claw_repel',
    'mega_boss', 'omega_dome2', 'escort', 'break_orbs', 'collision_end',
  ][slot];

  // 通用地标：东/西桥军需储藏箱（便于视觉辨认炮桥运输起点）
  demoProps.push({ a: S, b: S + 11900, x: EAST_X, z: -10, r: 1.35, kind: 'matrix', color: 0xfbbf24 });
  demoProps.push({ a: S, b: S + 11900, x: WEST_X, z: -10, r: 1.35, kind: 'matrix', color: 0x38bdf8 });

  // ── 1. 不稳定的能量（5 码虚空爆发 → 远离东西炮桥放幽影凝体） ─────────────────
  if (kind === 'unstable') {
    c.setUnit(0, [[0, 0, 0, 99], [12000, 0, 0, 96]]);
    // 点名 #5/#6 跑往西内侧安全空地 (-18,-14) / (-14,14)，远离东桥运输线 (x=40) >= 54 码，爆发时距全团 >= 7 码！
    c.setUnit(5, [[0, -6, -6, 100], [3400, -18, -14, 100], [5000, -18, -14, 82], [9000, -10, -8, 94], [12000, -10, -8, 96]]);
    c.setUnit(6, [[0, -6, 6, 100], [3400, -14, 14, 100], [5000, -14, 14, 82], [9000, -8, 10, 94], [12000, -8, 10, 96]]);
    // 搬运者 #7 沿东桥中心线 x=40 畅通无阻运弹药至东炮 (40, 51)！
    c.setUnit(7, [[0, EAST_X, -8, 100], [11000, EAST_X, 51, 100], [12000, EAST_X, 51, 100]]);
    c.placeGroup([
      [1, 0, 8], [2, 6, 8], [3, -4, -7], [4, 4, -7],
      [8, 10, -6], [9, 12, 4], [10, 14, -14], [11, 8, 14], [12, 16, 10],
    ]);
    casts.push([S + 600, S + 4500, 1307616, -1, 0, '', '维希拉斯']);
    demoZones.push({ a: S + 800, b: S + 4500, uid: 5, r: 5.0, kind: 'void', color: 0xa855f7 });
    demoZones.push({ a: S + 800, b: S + 4500, uid: 6, r: 5.0, kind: 'void', color: 0xa855f7 });
    demoProps.push({ a: S + 4500, b: S + 11800, x: -18, z: -14, r: 1.8, kind: 'wraith', color: 0x9333ea });
    demoProps.push({ a: S + 4500, b: S + 11800, x: -14, z: 14, r: 1.8, kind: 'wraith', color: 0x9333ea });
    demoLines.push({ a: S + 600, b: S + 11500, p0: { x: EAST_X, z: -10 }, p1: { x: EAST_X, z: 52 }, color: 0x34d399, width: 0.34 });

    notes.push([S + 600, S + 4800, '不稳定的能量：结束炸 5 码并化作幽影凝体（每 3 秒全团暗伤）', '携带弹药撞上凝体会引爆 8 秒全团火伤（动荡爆炸）！', 0xa855f7]);
    notes.push([S + 4800, S + 11600, '点名远离东西炮桥运输线规整放置，绝不堵搬运通道！', isMythic ? '史诗后期清凝体还会触发全团可怖震颤，更要规整排放' : '让搬运队员沿炮桥顺畅装弹，切忌把凝体丢在桥口', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 4800, uid: 5, text: '远05 离桥 5 码外放幽影凝体', color: '#c084fc' });
    labels3d.push({ a: S + 2000, b: S + 11200, uid: 7, text: '远07 沿东炮桥安全搬运弹药', color: '#34d399' });
  }

  // ── 2. 虚爪猛击（+300% = 4 倍易伤 22s + 击退 + 6s 后离通道放凝体；含 H[4]/M[3] 排斥轮换） ─
  else if (kind === 'claw' || kind === 'claw_repel') {
    const isRepel = kind === 'claw_repel';
    c.setUnit(0, [[0, 0, -4, isRepel ? 81 : 98], [12000, 0, -4, isRepel ? 77 : 94]]);
    // 主坦 #1 站 (-8,-4) 背靠开阔西中场（非悬崖），4.2s 吃虚爪猛击被向西击退 6 码至 (-14,-4) 并挂 4 倍易伤 22s，再带离通道至 (-22,-18) 于 10.2s 留凝体！
    c.setUnit(1, [[0, -8, -4, 100], [4100, -8, -4, 100], [4700, -14, -4, 62], [9800, -22, -18, 76], [12000, -22, -18, 90]]);
    c.setUnit(2, [[0, 7, -4, 100], [4200, 7, -4, 100], [5400, 5, -4, 96], [12000, 5, -4, 94]]);
    if (isRepel) {
      // 东炮冒热能排放火浪 (0..6.2s)：前任搬运者 #5 挂排斥（H:20s / M:300s!）退离东桥 -> 新队员 #6 从储藏箱 (40,-10) 取弹运至东炮 (40,51) 闭合炮膛！
      c.setUnit(5, [[0, 26, -6, 100], [12000, 22, -12, 92]]);
      c.setUnit(6, [[0, EAST_X, -10, 100], [1800, EAST_X, -10, 100], [9200, EAST_X, 51, 94], [12000, EAST_X, 51, 96]]);
      demoWaves.push({ a: S + 800, b: S + 3200, x: EAST_X, z: 53.6, r0: 2, r1: 22, color: 0xff6b3d });
      demoWaves.push({ a: S + 3400, b: S + 6000, x: EAST_X, z: 53.6, r0: 2, r1: 22, color: 0xff6b3d });
      demoZones.push({ a: S + 1000, b: S + 11400, uid: 5, r: 3.4, kind: 'danger', color: 0xef4444, fill: false });
      labels3d.push({ a: S + 1400, b: S + 11200, uid: 5, text: isMythic ? '300秒排斥(5分钟) · 禁再搬弹！' : '20秒泰坦排斥 · 换人搬弹', color: '#ef4444' });
      labels3d.push({ a: S + 2000, b: S + 11200, uid: 6, text: '远06 轮换速装闭合炮膛停热能', color: '#34d399' });
    } else {
      c.placeStatic(5, 10, 8);
      c.placeStatic(6, 14, -10);
    }
    c.placeGroup([
      [3, 6, 1], [4, 7, -9], [7, 14, 12], [8, 16, 0],
      [9, 12, -14], [10, 18, 8], [11, 10, 14], [12, 14, -4],
    ]);
    casts.push([S + 1600, S + 4200, 1307463, 1, 0, '', '维希拉斯']);
    damage.push([S + 4220, 1, 1307463, 0]);
    demoCones.push({ a: S + 1600, impact: S + 4200, end: S + 5000, x: 0, z: -4, dirX: -1, dirZ: 0, length: 14, arc: 0.48, color: 0xff5a5f });
    demoZones.push({ a: S + 4300, b: S + 10200, uid: 1, r: 4.5, kind: 'void', color: 0xa855f7 });
    demoProps.push({ a: S + 10200, b: S + 11800, x: -22, z: -18, r: 1.8, kind: 'wraith', color: 0x9333ea });

    notes.push([S + 1200, S + 5600, '虚爪猛击：击退坦克 + 叠 22 秒 +300%（4 倍）易伤！', '主坦背靠安全中场防坠桥，副坦秒换嘲，6 秒后离通道放凝体', 0xff5a5f]);
    notes.push([S + 5600, S + 11600, isRepel ? (isMythic ? '史诗泰坦排斥长达 300 秒（5 分钟）！全团 8–10 人轮换装炮' : '炮膛满能开启每 2 秒热能烧团 · 按 20 秒排斥轮换速装') : '旧坦 6 秒内带离炮桥放好凝体，其余人侧后安全输出', isRepel ? '炮膛开启不装弹会持续烧团，速装即可闭合炮膛' : '绝不可让带有 4 倍易伤的旧坦连吃第二击', 0x34d399]);
    labels3d.push({ a: S + 4300, b: S + 10200, uid: 1, text: '+300%(4倍)易伤 · 6秒离通道放凝体', color: '#ef4444' });
  }

  // ── 3. 宇宙碰撞（无弹药 10 码多人分摊缩宇宙毒瘴；搬运者禁进圈/禁踩毒瘴） ───────
  else if (kind === 'collision1' || kind === 'collision2' || kind === 'collision_end') {
    const isEnd = kind === 'collision_end';
    c.setUnit(0, [[0, 0, -8, isEnd ? 6 : 92], [11600, 0, -8, isEnd ? 0 : 88], [12000, 0, -8, isEnd ? 0 : 88]]);
    // 7 名无弹药队员 (#3..#9) 全部进 (-12, 10) 10 码绿圈分摊 (<= 5.5 码) -> 6.5s 坠落只留小半径 5 码毒瘴 -> 7.2s 全员秒撤出毒瘴！
    const soakers = [[3, -14, 8], [4, -10, 8], [5, -15, 11], [6, -12, 10], [7, -9, 11], [8, -13, 13], [9, -10, 13]];
    soakers.forEach(([uid, sx, sz]) => {
      c.setUnit(uid, [[0, sx * 0.4, sz - 8, 100], [4200, sx, sz, 100], [6600, sx, sz, 76], [8200, sx + 16, sz - 6, 90], [12000, sx + 16, sz - 6, 96]]);
    });
    // 搬运者 #10 携金色弹药沿东桥 x=40 安全绕开 >= 50 码装填！
    c.setUnit(10, [[0, EAST_X, -10, 100], [10400, EAST_X, 51, 100], [12000, EAST_X, 51, 100]]);
    if (kind === 'collision2' && isMythic) {
      // 史诗二轮强调旧搬运者 #11 挂 300s 排斥远离桥口，由新批次无排斥 #10 搬运
      c.placeGroup([[1, -2, -1], [2, 5, -1], [11, 20, -10], [12, 4, 16]]);
      labels3d.push({ a: S + 1400, b: S + 11000, uid: 10, text: '新批次无排斥队员沿东桥搬弹', color: '#fbbf24' });
    } else {
      c.placeGroup([[1, -2, -1], [2, 5, -1], [11, 6, 16], [12, 10, 12]]);
      labels3d.push({ a: S + 1400, b: S + 11000, uid: 10, text: '远10 携弹药严禁进圈/踩毒瘴', color: '#fbbf24' });
    }
    casts.push([S + 800, S + 6500, 1308158, 6, 0, '', '维希拉斯']);
    demoZones.push({ a: S + 800, b: S + 6500, x: -12, z: 10, r: 10.0, kind: 'soak', color: 0x4df5a8 });
    demoOrbs.push({ a: S + 4500, b: S + 6500, x0: -12, z0: 10, x1: -12, z1: 10, y0: 26, y1: 0.6, r: 1.5, style: 'meteor' });
    demoZones.push({ a: S + 6500, b: S + 11800, x: -12, z: 10, r: 5.0, kind: 'void', color: 0x7c3aed });

    notes.push([S + 800, S + 6600, '宇宙碰撞（8 秒坠落）：无弹药大团齐进 10 码分摊缩毒瘴！', '分摊人数越多，留下的蔓延黑水「宇宙毒瘴」最大范围越小', 0x4df5a8]);
    notes.push([S + 6600, S + 11600, '搬运弹药者严禁进圈或踩毒瘴（必触发 8 秒动荡爆炸）！', isEnd ? '分摊落地秒出毒瘴，全力灌完爆发直接斩杀！' : '落地后全员立刻撤出 5 码毒瘴继续输出', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 6500, pos: { x: -12, z: 10 }, text: '7人无弹进10码分摊 · 压小毒瘴', color: '#4df5a8' });
    labels3d.push({ a: S + 6800, b: S + 11400, pos: { x: -12, z: 10 }, text: '宇宙毒瘴 · 全员立刻撤出', color: '#c084fc' });
  }

  // ── 4. 欧米伽光束 + 护盾穹顶（全团进罩吃 60% 减伤，Boss/神谕者/小怪全部严禁进罩！） ─
  else if (kind === 'omega_dome1' || kind === 'omega_dome2' || kind === 'omega_dome') {
    // 穹顶中心 (-12, 12) 半径 10 码；Boss 位于 (+10, -2)（距罩心 26.1 码 >> 10 码！），集火小怪/神谕者位于 (+14, 12)（距罩心 26 码 >> 10 码！）
    c.setUnit(0, [[0, 10, -2, 66], [12000, 10, -2, 60]]);
    if (kind !== 'omega_dome1') {
      demoProps.push({ a: S, b: S + 11800, x: 14, z: 12, r: 1.9, kind: 'wraith', color: 0xf472b6 });
      labels3d.push({ a: S + 4400, b: S + 11400, pos: { x: 14, z: 12 }, text: '小怪/神谕者严禁拉进穹顶！', color: '#ef4444' });
    }
    // 0..3.6s #5 沿东桥装填冰蓝护盾弹药筒 -> 3.8s 东炮射出冰蓝弹道在 (-12,12) 撑开 10 码通透护盾穹顶 -> #5 迅速跑进穹顶！
    c.setUnit(5, [[0, EAST_X, 6, 100], [3400, EAST_X, 51, 100], [5800, -10, 14, 94], [12000, -10, 14, 88]]);
    // 主坦 #1 站穹顶东缘内侧 (-3.5, 10)（距罩心 8.7 码 <= 9.5 码！）吃 60% 减伤，把 Boss (10,-2) 严格留在罩外！
    c.setUnit(1, [[0, 2, 2, 100], [4200, -3.5, 10, 100], [12000, -3.5, 10, 82]]);
    const inside = [
      [2, -6, 14], [3, -8, 9], [4, -9, 15], [6, -15, 9], [7, -16, 14],
      [8, -12, 17], [9, -12, 7], [10, -18, 12], [11, -13, 12], [12, -10, 12],
    ];
    inside.forEach(([uid, ix, iz]) => {
      c.setUnit(uid, [[0, ix * 0.4, iz * 0.4, 100], [4400, ix, iz, 100], [12000, ix, iz, 84]]);
    });
    casts.push([S + 4600, S + 11600, 1308392, -1, 0, '', '维希拉斯']);
    demoBeams.push({ a: S + 3400, fireStart: S + 3600, fireEnd: S + 4600, x0: EAST_X, z0: 53.6, x1: -12, z1: 12, width: 0.72, color: 0x38bdf8 });
    demoProps.push({ a: S + 4000, b: S + 11800, x: -12, z: 12, r: 10.0, kind: 'dome', color: 0x38bdf8 });
    // 10 秒粗壮暗紫欧米伽光束从 Boss (10,-2) 轰向穹顶方向
    demoBeams.push({ a: S + 4600, fireStart: S + 5000, fireEnd: S + 11600, x0: 10, z0: -2, x1: -28, z1: 22, width: 1.55, color: 0xa855f7 });

    notes.push([S + 600, S + 4800, '满 100 能量喷 10 秒欧米伽光束 · 速装护盾弹药筒开罩！', '护盾穹顶提供 60% 减伤，但英雄/史诗会同时保护罩内所有敌人！', 0x38bdf8]);
    notes.push([S + 4800, S + 11600, '全团进罩吃 60% 减伤 · 坦站罩内边缘把 Boss/小怪全留罩外！', '绝不把首领或神谕者拉进穹顶白送 60% 减伤，治疗交团抬', 0x34d399]);
    labels3d.push({ a: S + 4200, b: S + 11400, pos: { x: -12, z: 12 }, text: '全团进 60% 减伤护盾穹顶', color: '#38bdf8' });
    labels3d.push({ a: S + 4800, b: S + 11400, pos: { x: 10, z: -2 }, text: 'Boss 必须留在穹顶外！', color: '#ef4444' });
  }

  // ── 5. 巨型泰坦炮弹（H[5] Boss +50% 易伤 20s / M[2,5,7] 破史诗神谕者 99% 壳壁逼 75% 撤退！） ─
  else if (kind === 'mega_boss' || kind === 'mega_oracle1' || kind === 'mega_oracle2' || kind === 'mega_oracle3') {
    const isOracle = kind !== 'mega_boss';
    const tgtX = isOracle ? -6 : 4;
    const tgtZ = isOracle ? 4 : -4;
    c.setUnit(0, [[0, isOracle ? 12 : 4, isOracle ? -14 : -4, 70], [12000, isOracle ? 12 : 4, isOracle ? -14 : -4, 60]]);
    if (isOracle) {
      // 史诗神谕者 (-6, 4) 初始套 99% 暗紫厚壳，5.4s 金色巨型炮弹贯穿碎壳亮 +50% 易伤 20s，10.6s 压到 75% 血撤退！
      demoProps.push({ a: S, b: S + 10600, x: tgtX, z: tgtZ, r: 2.1, kind: 'wraith', color: 0xa855f7, shatteredAt: S + 10600 });
      demoProps.push({ a: S, b: S + 5400, x: tgtX, z: tgtZ, r: 4.4, kind: 'dome', color: 0x9333ea });
      demoZones.push({ a: S + 5400, b: S + 10600, x: tgtX, z: tgtZ, r: 6.2, kind: 'holy', color: 0xfbbf24 });
      // 3 条宇宙丝缕光带（全团站夹角安全区零踩踏！）
      demoLines.push({ a: S + 1400, b: S + 10400, p0: { x: -24, z: -12 }, p1: { x: 16, z: -24 }, color: 0xd946ef, width: 0.36 });
      demoLines.push({ a: S + 1400, b: S + 10400, p0: { x: -26, z: 20 }, p1: { x: 20, z: 26 }, color: 0xd946ef, width: 0.36 });
      labels3d.push({ a: S + 600, b: S + 5300, pos: { x: tgtX, z: tgtZ }, text: '史诗神谕者 · 99% 虚空壳壁', color: '#c084fc' });
      labels3d.push({ a: S + 5500, b: S + 10600, pos: { x: tgtX, z: tgtZ }, text: '破壳 +50%易伤！速压至 75% 逼退', color: '#fbbf24' });
    } else {
      // 英雄先完成一轮宇宙碰撞分摊，再迎巨型炮弹给 Boss 挂 +50% 易伤 20s
      demoZones.push({ a: S + 600, b: S + 4400, x: -16, z: 12, r: 9.0, kind: 'soak', color: 0x4df5a8 });
      demoZones.push({ a: S + 4400, b: S + 11800, x: -16, z: 12, r: 4.8, kind: 'void', color: 0x7c3aed });
      demoZones.push({ a: S + 5400, b: S + 11800, x: tgtX, z: tgtZ, r: 6.5, kind: 'holy', color: 0xfbbf24 });
      labels3d.push({ a: S + 5500, b: S + 11400, pos: { x: tgtX, z: tgtZ }, text: '巨型炮弹命中！+50% 易伤 20 秒全爆发', color: '#fbbf24' });
    }
    // 搬运者 #6 沿东桥运巨型炮弹至 (40,51) -> 4.6..5.8s 东炮射出金色巨型激光直击 (tgtX, tgtZ)！
    c.setUnit(6, [[0, EAST_X, -10, 100], [4200, EAST_X, 51, 100], [12000, EAST_X, 51, 96]]);
    demoBeams.push({ a: S + 4400, fireStart: S + 4800, fireEnd: S + 6600, x0: EAST_X, z0: 53.6, x1: tgtX, z1: tgtZ, width: 1.2, color: 0xfbbf24 });
    c.placeGroup([
      [1, 6, -8], [2, -2, 10], [3, -10, 0], [4, -1, 0],
      [5, -14, -2], [7, -12, 12], [8, 4, 10], [9, 8, 4], [10, 0, 14], [11, -6, 15], [12, 6, 15],
    ]);

    notes.push([S + 600, S + 5400, isOracle ? '史诗神谕者挂 99% 壳壁并织宇宙丝缕 · 速装巨型炮弹！' : '巨型泰坦炮弹：命中目标每 0.5 秒奥伤 + 20 秒 +50% 易伤！', isOracle ? '唯有巨型泰坦炮弹能刺穿 99% 虚空壳壁并挂 +50% 易伤' : '稳住 Boss 位置确保命中，等易伤生效再交大招爆发', 0xfbbf24]);
    notes.push([S + 5400, S + 11600, isOracle ? '壳壁碎裂！全团躲开 0.5 秒丝缕全力压到 75% 逼退！' : '炮弹命中生效 · 全团避开毒瘴全力灌满 20 秒易伤爆发', isOracle ? '压至 75% 血神谕者即撤退回血，切忌拖进欧米伽光束' : '治疗同时注意飞翼恐兽虚空喷吐与黑暗之力宝珠', 0x34d399]);
  }

  // ── 6. 躁乱跳跃 + 飞翼恐兽护送搬运（H[7] 纯护送 / M[6] 护送+破界错峰撞凝体防连吃可怖震颤） ─
  else if (kind === 'escort' || kind === 'escort_break') {
    const withBreak = kind === 'escort_break';
    c.setUnit(0, [[0, -6, -12, 38], [12000, -6, -12, 34]]);
    // 搬运者 #5 沿东桥 x=40 运弹药；
    c.setUnit(5, [[0, EAST_X, -8, 100], [5000, EAST_X, 51, 100], [12000, EAST_X, 51, 96]]);
    // 威胁 1：虚缚掘地者 (26, 4) 企图躁乱跳跃（2s 昏迷+引爆），副坦 #2 在 (28, 6) 嘲讽截停（远离 #5 >= 11 码）速杀！
    demoProps.push({ a: S + 600, b: S + 4400, x: 26, z: 4, r: 1.5, kind: 'wraith', color: 0xff6b3d, shatteredAt: S + 4400 });
    demoZones.push({ a: S + 1200, b: S + 3200, x: 28, z: 6, r: 4.0, kind: 'danger', color: 0xff6b3d });
    // 威胁 2：飞翼恐兽 (22, 28) 读条虚空喷吐被 #7 打断，随后射出「黑暗之力」宝珠，无弹药近战 #4 站 (34, 30) 肉身截停保护 #5！
    demoProps.push({ a: S + 1000, b: S + 5600, x: 22, z: 28, r: 1.5, kind: 'wraith', color: 0xa855f7, shatteredAt: S + 5600 });
    demoOrbs.push({ a: S + 2400, b: S + 4200, x0: 22, z0: 28, x1: 34, z1: 30, y0: 2.0, y1: 1.6, r: 1.0, color: 0xd946ef, style: 'void' });
    demoWaves.push({ a: S + 4200, b: S + 5000, x: 34, z: 30, r0: 1.0, r1: 4.5, color: 0xd946ef });

    c.setUnit(2, [[0, 28, 6, 100], [5400, 28, 6, 86], [8000, 4, -6, 94], [12000, 4, -6, 96]]);
    c.setUnit(4, [[0, 34, 24, 100], [2800, 34, 30, 100], [4300, 34, 30, 76], [7000, 14, 10, 90], [12000, 14, 10, 96]]);

    if (withBreak) {
      // 史诗 M[6] 后半段 5.4s..11.8s：装填破界炮弹击退全场拿 12s 不稳定 -> 3 颗凝体由 #3/#6/#7 严格间隔 1.8s 错峰撞碎防连吃可怖震颤！
      demoBeams.push({ a: S + 5000, fireStart: S + 5200, fireEnd: S + 6000, x0: EAST_X, z0: 53.6, x1: 0, z1: 4, width: 1.0, color: 0xc084fc });
      demoWaves.push({ a: S + 5400, b: S + 6400, x: 0, z: 4, r0: 2, r1: 28, color: 0xc084fc });
      const masses = [
        { uid: 3, x: -14, z: 6, hit: 6600 },
        { uid: 6, x: 0, z: 16, hit: 8400 },
        { uid: 7, x: 14, z: 6, hit: 10200 },
      ];
      masses.forEach(m => {
        demoProps.push({ a: S, b: S + m.hit, x: m.x, z: m.z, r: 1.75, kind: 'wraith', color: 0x9333ea, shatteredAt: S + m.hit });
        demoWaves.push({ a: S + m.hit, b: S + m.hit + 1200, x: m.x, z: m.z, r0: 1.5, r1: 26, color: 0xef4444 });
        c.setUnit(m.uid, [[0, m.x * 0.4, m.z * 0.4, 100], [5600, m.x * 0.55, m.z * 0.55, 90], [m.hit, m.x, m.z, 78], [12000, m.x * 0.7, m.z * 0.7, 92]]);
      });
      c.placeGroup([[1, -6, -4], [8, -8, 12], [9, 8, 12], [10, 0, -2], [11, -4, 10], [12, 4, 10]]);
      notes.push([S + 600, S + 5400, '护送搬运：截杀掘地者 + 断飞翼喷吐 + 无弹队友肉身挡宝珠！', '掘地者躁乱跳跃（2s昏迷）与黑暗之力宝珠均会当场引爆弹药', 0xff6b3d]);
      notes.push([S + 5400, S + 11600, '史诗破界拿 12 秒不稳定后：逐颗错峰撞凝体防连吃可怖震颤！', '每摧毁 1 颗凝体触发一次全团暗伤，严禁多人同时连撞', 0x34d399]);
      labels3d.push({ a: S + 2400, b: S + 5200, uid: 4, text: '近04 无弹肉身挡黑暗之力宝珠！', color: '#38bdf8' });
      labels3d.push({ a: S + 6400, b: S + 11400, pos: { x: 0, z: 16 }, text: '间隔 >=1.8s 错峰撞碎凝体', color: '#fbbf24' });
    } else {
      c.placeGroup([
        [1, -6, -4], [3, 24, 2], [6, 18, 22], [7, 20, 32],
        [8, 14, 14], [9, 10, 4], [10, 16, -6], [11, 24, 18], [12, 28, 34],
      ]);
      notes.push([S + 600, S + 5400, '搬弹引来掘地者与飞翼恐兽 · 护送小组立刻接管！', '躁乱跳跃 2 秒昏迷引爆弹药；虚空喷吐可打断/驱散（20s 50%减速）', 0xff6b3d]);
      notes.push([S + 5400, S + 11600, '飞翼「黑暗之力」宝珠碰首人即引爆 · 无弹队友主动挡珠！', '护送搬运者安抵炮台装填，绝不让弹药中途触发 8 秒动荡爆炸', 0x34d399]);
      labels3d.push({ a: S + 1200, b: S + 4400, uid: 2, text: '坦02 截杀掘地者防躁乱跳跃', color: '#ff8a3d' });
      labels3d.push({ a: S + 2400, b: S + 5600, uid: 4, text: '近04 肉身替搬运者挡黑暗之力宝珠', color: '#38bdf8' });
    }
  }

  // ── 7. H[8] 破界炮弹撞碎幽影凝体（全团先回中场防坠桥 → 击退拿 12 秒不稳定 → 撞凝体清场） ─
  else {
    c.setUnit(0, [[0, 0, -14, 18], [12000, 0, -14, 14]]);
    // 4 颗散落中场外围的幽影凝体，全团先内收中场 (r<=14) 吃西炮破界炮弹击退 10 码（全部稳在平台 |x|<=28 内不坠桥！）并拿 12s 不稳定，随后 #3/#4/#6/#7 撞碎 4 颗凝体！
    c.setUnit(5, [[0, WEST_X, -4, 100], [3400, WEST_X, 51, 100], [6400, -18, 22, 92], [12000, -14, 16, 96]]);
    demoBeams.push({ a: S + 3600, fireStart: S + 4000, fireEnd: S + 5000, x0: WEST_X, z0: 53.8, x1: 0, z1: 2, width: 1.1, color: 0xc084fc });
    demoWaves.push({ a: S + 4200, b: S + 5400, x: 0, z: 2, r0: 2, r1: 30, color: 0xc084fc });
    const orbs = [
      { uid: 3, x: -20, z: -6, hit: 8200 },
      { uid: 4, x: 20, z: -6, hit: 8400 },
      { uid: 6, x: -18, z: 18, hit: 8800 },
      { uid: 7, x: 18, z: 18, hit: 9000 },
    ];
    orbs.forEach(o => {
      demoProps.push({ a: S, b: S + o.hit, x: o.x, z: o.z, r: 1.75, kind: 'wraith', color: 0x9333ea, shatteredAt: S + o.hit });
      c.setUnit(o.uid, [[0, o.x * 0.35, o.z * 0.35, 100], [4200, o.x * 0.35, o.z * 0.35, 100], [5400, o.x * 0.65, o.z * 0.65, 86], [o.hit, o.x, o.z, 82], [12000, o.x * 0.5, o.z * 0.5, 94]]);
      demoZones.push({ a: S + 4400, b: S + 11600, uid: o.uid, r: 2.8, kind: 'arcane', color: 0xc084fc, fill: false });
    });
    const stayMid = [[1, -4, -6], [2, 4, -6], [8, -8, 6], [9, 8, 6], [10, 0, 10], [11, -5, 2], [12, 5, 2]];
    stayMid.forEach(([uid, mx, mz]) => {
      c.setUnit(uid, [[0, mx, mz, 100], [4200, mx, mz, 100], [5400, mx * 1.7, mz * 1.7, 86], [12000, mx * 1.3, mz * 1.3, 94]]);
    });
    notes.push([S + 600, S + 4600, '破界炮弹发射前：全团退回中场背靠安全区防坠桥！', '重砸全场击退并赋予 12 秒「不稳定」（每 2 秒奥伤）', 0xc084fc]);
    notes.push([S + 4600, S + 11600, '拿到 12 秒不稳定后主动撞碎幽影凝体清场！', '注意携带弹药时绝不可撞凝体，清完减轻全团暗影压力', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 4400, pos: { x: 0, z: 2 }, text: '全团先回中场防破界击退坠桥', color: '#fbbf24' });
    labels3d.push({ a: S + 5600, b: S + 9600, uid: 3, text: '带 12 秒不稳定主动撞碎凝体！', color: '#34d399' });
  }

  return c;
}

export function build2905DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 2905,
    name: '维希拉斯',
    isMythic,
    slotCount: isMythic ? 9 : 10,
    makeSlot,
    mapRadius: 85,
    guns: CANNONS,
    book: {
      1307616: ['不稳定的能量', 0xa855f7],
      1307463: ['虚爪猛击', 0xff5a5f],
      1308158: ['宇宙碰撞', 0x4df5a8],
      1308392: ['欧米伽光束', 0xa855f7],
      1308577: ['巨型泰坦炮弹', 0xfbbf24],
      1308611: ['护盾弹药筒', 0x38bdf8],
      1308621: ['破界炮弹', 0xc084fc],
      1312506: ['躁乱跳跃', 0xff6b3d],
    },
  });
}

export function compute2905DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  // 东桥护送（H[7] / M[6]）：前半紧跟东桥搬运与挡珠，M[6] 后半切中场看错峰撞凝体
  if ((!isMythic && slot === 7) || (isMythic && slot === 6)) {
    if (isMythic && f >= 0.46) return { x: 0, y: 1.8, z: 4, yaw: 0, pitch: 0.84, dist: 56 };
    return { x: 30, y: 1.8, z: lerp(4, 34, isMythic ? f / 0.46 : f), yaw: 0.2, pitch: 0.76, dist: 52 };
  }
  // 欧米伽光束 + 护盾穹顶：前半看东炮装填，后半框进「穹顶内全团 + 穹顶外 Boss + 欧米伽光束」
  if ((!isMythic && (slot === 3 || slot === 6)) || (isMythic && slot === 8)) {
    if (f < 0.30) return { x: 34, y: 1.8, z: 28, yaw: 0.22, pitch: 0.76, dist: 52 };
    return { x: 0, y: 1.8, z: 6, yaw: -0.15, pitch: 0.80, dist: 58 };
  }
  // 巨型炮弹破壳/易伤：大广角带入东炮与中场目标，后半推进特写目标
  if ((!isMythic && slot === 5) || (isMythic && (slot === 2 || slot === 5 || slot === 7))) {
    if (f < 0.36) return { x: 14, y: 1.8, z: 18, yaw: 0.14, pitch: 0.84, dist: 72 };
    return { x: isMythic ? -4 : 4, y: 1.8, z: 2, yaw: 0, pitch: 0.78, dist: 50 };
  }
  // 排斥轮换：前半中场虚爪猛击，后半切东桥装填
  if ((!isMythic && slot === 4) || (isMythic && slot === 3)) {
    if (f < 0.42) return { x: -4, y: 1.8, z: -4, yaw: 0, pitch: 0.78, dist: 50 };
    return { x: 32, y: 1.8, z: 20, yaw: 0.2, pitch: 0.78, dist: 56 };
  }
  return { x: 4, y: 1.8, z: 4, yaw: 0, pitch: 0.82, dist: 62 };
}
