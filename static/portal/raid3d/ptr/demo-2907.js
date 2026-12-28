// 2907 至尊吉美尔鲁斯「独立机制沙盘演示」编排模块（英雄 9 章 + 史诗 10 章）：
// 完整演示心灵灼烧（6秒5码出群）、寰宇裂伤（3连闪现+H 5码60s / M 7码120s零度裂口）、
// 星河轰击（+500% 6倍伤与击退30s换坦）、寂静湮灭（H 6s / M 12s全团沉默必打断→血量一分为二二次双断链）、
// 引力脉冲（2秒外推逆走避裂口）、三大星座拼法与强化对照（一分为二2大/群星有首1大+多小/宇宙入侵者全小、20s 99%众生盾）、
// 史诗无餍宇宙三标记（饥渴：星辰合大星 / 饥渴：微粒单小星 / 饥渴：熵能禁成星）、星界燃烬（碎宇宙入侵者后错开驱散防毁灭吸收）。
import { clamp, lerp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=1';

function makeSlot(slot, isMythic) {
  const c = createSlotContext(slot);
  const { S, casts, damage, marks, notes, labels3d, demoZones, demoOrbs, demoProps, demoWaves, demoLines } = c;

  const kind = isMythic ? [
    'mind', 'rift', 'bombard', 'hunger_star', 'silence',
    'gravity1', 'hunger_mote', 'prolif_m', 'embers', 'gravity_end',
  ][slot] : [
    'mind', 'rift', 'bombard', 'silence', 'gravity1',
    'prolif1', 'prolif2', 'embers', 'gravity_end',
  ][slot];

  const riftR = isMythic ? 7.0 : 5.0;

  // ── 1. 心灵灼烧（6 秒每秒 5 码溅射 → 被点 3 人迅速离群） ────────────────────
  if (kind === 'mind') {
    c.setUnit(0, [[0, 0, -4, 98], [12000, 0, -4, 94]]);
    // 被点 #3(近战)、#5/#6(远程) 在 2.4s..8.4s 与全团 11 人保持 >= 7.5 码 (> 5 码溅射！)
    c.setUnit(3, [[0, -4, 0, 100], [1000, -4, 0, 100], [2300, -16, 4, 94], [8600, -16, 4, 82], [11200, -6, 1, 94], [12000, -6, 1, 96]]);
    c.setUnit(5, [[0, -8, 12, 100], [1000, -8, 12, 100], [2300, -24, 16, 94], [8600, -24, 16, 82], [11200, -12, 12, 94], [12000, -12, 12, 96]]);
    c.setUnit(6, [[0, 10, 12, 100], [1000, 10, 12, 100], [2300, 22, 12, 94], [8600, 22, 12, 82], [11200, 12, 12, 94], [12000, 12, 12, 96]]);
    c.placeGroup([
      [1, 0, 4], [2, 5, 4], [4, 5, -2],
      [7, -4, 14], [8, 4, 14], [9, 0, 20], [10, 10, 2], [11, -3, 18], [12, 6, 18],
    ]);
    casts.push([S + 800, S + 2400, 1315863, -1, 0, '', '至尊吉美尔鲁斯']);
    for (const uid of [3, 5, 6]) {
      demoZones.push({ a: S + 2400, b: S + 8400, uid, r: 5.0, kind: 'void', color: 0xd946ef });
      marks.push([S + 2400, S + 8400, 1315869, uid, 0]);
    }
    demoWaves.push({ a: S + 3200, b: S + 5600, x: 0, z: -4, r0: 4, r1: 36, color: 0xa855f7 });
    notes.push([S + 800, S + 5600, '满 100 能增殖拼三大星座，每碎一星 +20% 易伤', '白炽星尘全程每 2 秒全团暗伤，且每碎一星递增 +10%', 0xc084fc]);
    notes.push([S + 5600, S + 11600, '心灵灼烧：6 秒每秒溅射 5 码 · 点名立刻离群！', '近战被点迅速横撤出近战堆，防溅射炸伤大团', 0x34d399]);
    labels3d.push({ a: S + 2200, b: S + 8400, uid: 3, text: '近03 中灼烧 · 立刻出群 >5 码', color: '#e879f9' });
    labels3d.push({ a: S + 2400, b: S + 8400, uid: 6, text: '远06 散开 5 码防溅射', color: '#e879f9' });
  }

  // ── 2. 寰宇裂伤（连续闪现 3 名玩家 + H 5码/60s vs M 7码/120s 零度裂口） ────
  else if (kind === 'rift') {
    // 3 处外圈闪现点：(-20,-6), (+20,-6), (0,+20)（距中场大团均 >= 15 码 > R+2.5！）
    c.setUnit(0, [
      [0, 0, -4, 96], [2800, 0, -4, 95],
      [3100, -20, -6, 95], [4200, -20, -6, 94],
      [4500, 20, -6, 94], [5600, 20, -6, 93],
      [5900, 0, 20, 93], [6900, 0, 20, 92],
      [8200, 0, -4, 91], [12000, 0, -4, 89],
    ]);
    // 3 名点名者先跑外缘放点，闪现落地 0.6s 后立刻滑步出裂口（>= R+2 码）！
    c.setUnit(5, [[0, -12, -4, 100], [2200, -20, -6, 100], [3100, -20, -6, 78], [3800, -31, -11, 84], [12000, -31, -11, 94]]);
    c.setUnit(6, [[0, 12, -4, 100], [3600, 20, -6, 100], [4500, 20, -6, 78], [5200, 31, -11, 84], [12000, 31, -11, 94]]);
    c.setUnit(7, [[0, 0, 10, 100], [5000, 0, 20, 100], [5900, 0, 20, 78], [6600, 11, 29, 84], [12000, 11, 29, 94]]);
    // 其余 9 人稳居中场 (r <= 8 码，距全部 3 处闪现点与裂口圆心 >= 13 码 > M 9.5 码！)
    c.placeGroup([
      [1, 0, 3], [2, 4, 2], [3, -4, 2], [4, 3, -2],
      [8, -6, 5], [9, 6, 5], [10, 0, -9], [11, -5, -8], [12, 5, -8],
    ]);

    casts.push([S + 800, S + 3000, 1318359, -1, 0, '', '至尊吉美尔鲁斯']);
    const pts = [[-20, -6, 3100], [20, -6, 4500], [0, 20, 5900]];
    demoLines.push({ a: S + 2800, b: S + 6800, p0: { x: 0, z: -4 }, p1: { x: -20, z: -6 }, color: 0xa855f7, width: 0.42 });
    demoLines.push({ a: S + 4200, b: S + 7600, p0: { x: -20, z: -6 }, p1: { x: 20, z: -6 }, color: 0xa855f7, width: 0.42 });
    demoLines.push({ a: S + 5600, b: S + 8400, p0: { x: 20, z: -6 }, p1: { x: 0, z: 20 }, color: 0xa855f7, width: 0.42 });
    pts.forEach(([x, z, t]) => {
      demoZones.push({ a: S + t - 1400, b: S + t, x, z, r: riftR, kind: 'danger', color: 0xd946ef });
      demoWaves.push({ a: S + t, b: S + t + 1100, x, z, r0: 1.5, r1: riftR + 1.5, color: 0xc084fc });
      demoProps.push({ a: S + t, b: S + 11800, x, z, r: riftR, kind: 'rift', color: 0x9333ea });
    });

    notes.push([S + 800, S + 6200, isMythic ? '史诗寰宇裂伤：三连闪现炸 7 码 · 留 2 分钟裂口！' : '寰宇裂伤：连续闪现 3 名玩家炸 5 码 + 22 秒叠加暗伤', '被点名向干净外缘散开且互相错开，闪完立刻滑步出裂口', 0xd946ef]);
    notes.push([S + 6200, S + 11600, isMythic ? '史诗零度裂口持续 120 秒（两分钟）· 绝不放中场！' : '留 60 秒零度空间裂口 · 碎「一分为二」后每次闪现会分裂', '坦把首领拉回中场干净空地，为后续机制保留走位', 0x34d399]);
    labels3d.push({ a: S + 3100, b: S + 11200, pos: { x: -20, z: -6 }, text: isMythic ? '史诗 7 码零度裂口 (120秒)' : '5 码零度裂口 (60秒)', color: '#c084fc' });
  }

  // ── 3. 星河轰击（+500% = 6 倍伤害与 6 倍击退 30 秒 → 背对安全空地接后秒换坦） ─
  else if (kind === 'bombard') {
    c.setUnit(0, [[0, 0, -4, 95], [12000, 0, -4, 91]]);
    // 两侧既有裂口 (-18, 10) 与 (+18, 10)，主坦 #1 背靠正南开阔安全走廊 (0, +16) 接击退，绝不背靠裂口或边缘！
    demoProps.push({ a: S, b: S + 11800, x: -18, z: 10, r: riftR, kind: 'rift', color: 0x9333ea });
    demoProps.push({ a: S, b: S + 11800, x: 18, z: 10, r: riftR, kind: 'rift', color: 0x9333ea });
    c.setUnit(1, [[0, 0, 3, 100], [3500, 0, 3, 100], [4300, 0, 15, 62], [7200, -10, -4, 80], [12000, -10, -4, 94]]);
    c.setUnit(2, [[0, 8, -2, 100], [3600, 8, -2, 100], [5000, 0, 3, 98], [12000, 0, 3, 94]]);
    // 其余 10 人全部站在北侧 (-z) 安全区，100% 远离正面轰击扇区！
    c.placeGroup([
      [3, -4, -10], [4, 4, -10], [5, -10, -14], [6, 10, -14],
      [7, -6, -18], [8, 6, -18], [9, 0, -21], [10, -14, -9], [11, 14, -9], [12, 0, -15],
    ]);
    casts.push([S + 1200, S + 3600, 1315806, 1, 0, '', '至尊吉美尔鲁斯']);
    damage.push([S + 3620, 1, 1315806, 0]);
    demoWaves.push({ a: S + 3600, b: S + 4600, x: 0, z: 3, r0: 1.5, r1: 8.5, color: 0xff5a5f });
    demoZones.push({ a: S + 3600, b: S + 11200, uid: 1, r: 3.4, kind: 'danger', color: 0xef4444, fill: false });
    demoLines.push({ a: S + 1400, b: S + 4300, p0: { x: 0, z: 3 }, p1: { x: 0, z: 15 }, color: 0xfbbf24, width: 0.38 });

    notes.push([S + 1000, S + 4400, '星河轰击：击退当前坦并叠 30 秒 +500% 伤与击退（6 倍！）', '主坦背靠干净空地接击退，切忌背对裂口或边缘', 0xff5a5f]);
    notes.push([S + 4400, S + 11500, '吃后挂 6 倍易伤与 6 倍击退 · 副坦必须立刻换嘲！', '其余 10 人全程站北侧安全区，严禁站在正面吃轰击', 0x34d399]);
    labels3d.push({ a: S + 3700, b: S + 11000, uid: 1, text: '+500%伤与击退(6倍/30s) · 换坦！', color: '#ef4444' });
    labels3d.push({ a: S + 4200, b: S + 11000, uid: 2, text: '坦02 立刻嘲讽接稳首领', color: '#38bdf8' });
  }

  // ── 4. 史诗 M[3] 饥渴：星辰 & M[6] 饥渴：微粒（含第三致死标记「饥渴：熵能」对照！） ─
  else if (kind === 'hunger_star' || kind === 'hunger_mote') {
    const isStar = kind === 'hunger_star';
    c.setUnit(0, [[0, 0, -14, isStar ? 92 : 74], [12000, 0, -14, isStar ? 88 : 70]]);
    if (isStar) {
      // 4 名星辰 (#3,#4,#5,#6) 8 秒内跑进 (-13, 6) 紧贴抱团成大星；2 名微粒 (#7,#8) 东侧孤立；1 名熵能 (#9) 撤正南 (0,25) 严禁参与任何星体！
      const stars = [[3, -15, 5], [4, -11, 5], [5, -15, 7], [6, -11, 7]];
      stars.forEach(([uid, tx, tz]) => {
        c.setUnit(uid, [[0, tx * 0.4, tz - 6, 100], [4200, tx, tz, 100], [9200, tx, tz, 92], [12000, tx, tz, 96]]);
      });
      c.setUnit(7, [[0, 8, 0, 100], [4200, 16, -2, 100], [12000, 16, -2, 94]]);
      c.setUnit(8, [[0, 10, 8, 100], [4200, 20, 14, 100], [12000, 20, 14, 94]]);
      c.setUnit(9, [[0, 0, 8, 100], [4200, 0, 25, 100], [12000, 0, 25, 98]]);
      c.placeGroup([[1, -3, -6], [2, 3, -6], [10, 4, -22], [11, -18, -12], [12, 18, -16]]);

      demoZones.push({ a: S + 1000, b: S + 9000, x: -13, z: 6, r: 5.5, kind: 'soak', color: 0x34d399 });
      demoZones.push({ a: S + 1000, b: S + 9000, x: 16, z: -2, r: 4.0, kind: 'arcane', color: 0x38bdf8 });
      demoZones.push({ a: S + 1000, b: S + 9000, x: 20, z: 14, r: 4.0, kind: 'arcane', color: 0x38bdf8 });
      demoZones.push({ a: S + 1000, b: S + 9000, x: 0, z: 25, r: 4.2, kind: 'danger', color: 0xd946ef, fill: false });
      demoProps.push({ a: S + 9000, b: S + 11800, x: -13, z: 6, r: 2.4, kind: 'star', color: 0x34d399 });
      demoProps.push({ a: S + 9000, b: S + 11800, x: 16, z: -2, r: 1.3, kind: 'star', color: 0x38bdf8 });
      demoProps.push({ a: S + 9000, b: S + 11800, x: 20, z: 14, r: 1.3, kind: 'star', color: 0x38bdf8 });

      notes.push([S + 800, S + 6200, '史诗无餍宇宙 3 标记（8 秒即死判定）！', '【星辰】必抱团合大星 | 【微粒】必独站小星 | 【熵能】禁成星', 0x34d399]);
      notes.push([S + 6200, S + 11600, '饥渴：星辰 4 人贴紧绿阵凝成大星 · 零减员过关！', '微粒与熵能严禁混进大星堆，否则 8 秒到期直接毙命', 0xfbbf24]);
      labels3d.push({ a: S + 1400, b: S + 9200, pos: { x: -13, z: 6 }, text: '星辰(绿) · 8秒内抱团合大星', color: '#34d399' });
      labels3d.push({ a: S + 1600, b: S + 9200, uid: 9, text: '熵能(紫) · 严禁参与任何星体！', color: '#f472b6' });
    } else {
      // M[6] 饥渴：微粒：5 名微粒 (#5..#9) 散至 5 个独立冰蓝圈（两两 >= 13 码）；2 名熵能 (#10,#11) 停南侧避星；其余留北侧！
      const motes = [[5, -24, -4], [6, -20, 14], [7, 24, -4], [8, 20, 14], [9, 0, 8]];
      motes.forEach(([uid, tx, tz]) => {
        c.setUnit(uid, [[0, tx * 0.45, tz * 0.45, 100], [4200, tx, tz, 100], [12000, tx, tz, 94]]);
        demoZones.push({ a: S + 1000, b: S + 9000, x: tx, z: tz, r: 4.5, kind: 'arcane', color: 0x38bdf8 });
        demoProps.push({ a: S + 9000, b: S + 11800, x: tx, z: tz, r: 1.35, kind: 'star', color: 0x38bdf8 });
      });
      c.setUnit(10, [[0, -6, 20, 100], [4200, -10, 27, 100], [12000, -10, 27, 98]]);
      c.setUnit(11, [[0, 6, 20, 100], [4200, 10, 27, 100], [12000, 10, 27, 98]]);
      c.placeGroup([[1, -4, -10], [2, 4, -10], [3, -6, -18], [4, 6, -18], [12, 0, -24]]);
      demoZones.push({ a: S + 1000, b: S + 9000, x: -10, z: 27, r: 4.2, kind: 'danger', color: 0xd946ef, fill: false });
      demoZones.push({ a: S + 1000, b: S + 9000, x: 10, z: 27, r: 4.2, kind: 'danger', color: 0xd946ef, fill: false });

      notes.push([S + 800, S + 6200, '饥渴：微粒 · 8 秒内必须独自站空地凝小星（扎堆即死）', '同步警惕「饥渴：熵能」：既不进大星也不凝小星，必须避星！', 0x38bdf8]);
      notes.push([S + 6200, S + 11600, '5 名微粒彼此拉开超 11 码安全成小星 · 熵能避星存活', '小星成型后立刻集火转掉，别被星界燃烬拖垮', 0x34d399]);
      labels3d.push({ a: S + 1400, b: S + 9200, uid: 5, text: '微粒(蓝) · 8秒内独自成小星', color: '#38bdf8' });
      labels3d.push({ a: S + 1600, b: S + 9200, uid: 10, text: '熵能(紫) · 避开任何星体条件！', color: '#f472b6' });
    }
  }

  // ── 5. 寂静湮灭（H 6秒 / M 12秒 全团沉默必打断 → 打断血量一分为二 → 双断链） ─
  else if (kind === 'silence') {
    c.setUnit(0, [[0, 0, -10, 92], [12000, 0, -10, 88]]);
    // 母体在 (10, 2) 读条寂静湮灭 -> 3.6s #3 秒断 -> 分裂为 (6, 4) 与 (14, 4) 两只半血分体 -> 5.6s..7.4s #3 与 #4 分别双断 -> 10.8s 顺劈双杀！
    demoProps.push({ a: S, b: S + 3600, x: 10, z: 2, r: 1.9, kind: 'wraith', color: 0xd946ef, shatteredAt: S + 3600 });
    demoZones.push({ a: S + 1200, b: S + 3600, x: 10, z: 2, r: 4.5, kind: 'danger', color: 0xef4444 });
    demoWaves.push({ a: S + 3600, b: S + 4400, x: 10, z: 2, r0: 1.5, r1: 8.0, color: 0x34d399 });
    demoProps.push({ a: S + 3600, b: S + 10800, x: 6, z: 4, r: 1.45, kind: 'wraith', color: 0xc084fc, shatteredAt: S + 10800 });
    demoProps.push({ a: S + 3600, b: S + 10800, x: 14, z: 4, r: 1.45, kind: 'wraith', color: 0xc084fc, shatteredAt: S + 10800 });
    demoLines.push({ a: S + 3600, b: S + 5000, p0: { x: 6, z: 4 }, p1: { x: 14, z: 4 }, color: 0xfbbf24, width: 0.35 });
    demoZones.push({ a: S + 5600, b: S + 7400, x: 6, z: 4, r: 3.8, kind: 'danger', color: 0xef4444 });
    demoZones.push({ a: S + 5600, b: S + 7400, x: 14, z: 4, r: 3.8, kind: 'danger', color: 0xef4444 });
    demoWaves.push({ a: S + 7400, b: S + 8200, x: 6, z: 4, r0: 1.2, r1: 6.5, color: 0x34d399 });
    demoWaves.push({ a: S + 7400, b: S + 8200, x: 14, z: 4, r0: 1.2, r1: 6.5, color: 0x34d399 });

    c.setUnit(3, [[0, 7, 2, 100], [3600, 7, 2, 100], [5600, 4, 4, 100], [12000, 4, 4, 100]]);
    c.setUnit(4, [[0, 12, -2, 100], [3600, 12, -2, 100], [5600, 16, 4, 100], [12000, 16, 4, 100]]);
    c.placeGroup([
      [1, 0, -3], [2, 6, -4], [5, -6, 8], [6, 2, 12], [7, 10, 14],
      [8, 18, 12], [9, -12, 2], [10, 20, -2], [11, -2, 16], [12, 12, 18],
    ]);
    casts.push([S + 1200, S + 3600, 1325658, -1, 0, '', '幻变吉美尔鲁斯']);
    casts.push([S + 5600, S + 7400, 1325658, -1, 0, '', '幻变吉美尔鲁斯']);

    notes.push([S + 800, S + 4400, isMythic ? '史诗寂静湮灭：读完沉默全团 12 秒！必须秒断' : '寂静湮灭：读完沉默全团 6 秒！必须第一时间打断', '打断会使施法者血量一分为二，且两只分体会继续读条！', 0xef4444]);
    notes.push([S + 4400, S + 11500, '提前排好 1 断 → 2 断双打断链，聚拢顺劈速清！', '绝不可一断完就放松，漏断任何一只分体都会全团沉默', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 3800, uid: 3, text: '近03 首断 → 母体裂成两半', color: '#fbbf24' });
    labels3d.push({ a: S + 5400, b: S + 8400, uid: 4, text: '近04 二断链同步打断双分体！', color: '#34d399' });
  }

  // ── 6. 引力脉冲（2 秒外推逆走避裂口；终盘强化推力斩杀） ─────────────────────
  else if (kind === 'gravity1' || kind === 'gravity_end') {
    const isEnd = kind === 'gravity_end';
    c.setUnit(0, [[0, 0, -2, isEnd ? 10 : 86], [11400, 0, -2, isEnd ? 0 : 82], [12000, 0, -2, isEnd ? 0 : 82]]);
    // 外圈 3 个残留零度裂口 (-24,-12), (24,-12), (0,28)（距中心 >= 27 码，全团即使被强推 9 码也全停在 r <= 18 码零踩裂口！）
    for (const [rx, rz] of [[-24, -12], [24, -12], [0, 28]]) {
      demoProps.push({ a: S, b: S + 11800, x: rx, z: rz, r: riftR, kind: 'rift', color: 0x9333ea });
    }
    const pushDist = isEnd ? 8.5 : 5.5;
    for (let uid = 1; uid <= 12; uid++) {
      const ang = (uid / 12) * Math.PI * 2 + 0.3;
      const rIn = uid <= 4 ? 6.0 : 8.5;
      const rOut = rIn + pushDist;
      const rBack = uid <= 4 ? 7.0 : 10.5;
      c.setUnit(uid, [
        [0, Math.cos(ang) * (rIn + 4), -2 + Math.sin(ang) * (rIn + 4), 100],
        [2400, Math.cos(ang) * rIn, -2 + Math.sin(ang) * rIn, 100],
        [4800, Math.cos(ang) * rOut, -2 + Math.sin(ang) * rOut, 84],
        [8400, Math.cos(ang) * rBack, -2 + Math.sin(ang) * rBack, 92],
        [12000, Math.cos(ang) * rBack, -2 + Math.sin(ang) * rBack, 96],
      ]);
    }
    casts.push([S + 2600, S + 4800, 1318160, -1, 0, '', '至尊吉美尔鲁斯']);
    demoWaves.push({ a: S + 2800, b: S + 4200, x: 0, z: -2, r0: 2, r1: 30, color: isEnd ? 0xef4444 : 0xa855f7 });
    demoWaves.push({ a: S + 3600, b: S + 5200, x: 0, z: -2, r0: 2, r1: 34, color: isEnd ? 0xfbbf24 : 0x38bdf8 });

    notes.push([S + 600, S + 5200, isEnd ? '碎「群星有首」强化引力脉冲 · 推力大增叠加白炽星尘！' : '引力脉冲：持续 2 秒连续外推并每秒暗伤', '脉冲前提前贴近首领内侧逆推，绝不被吹进身后裂口', isEnd ? 0xef4444 : 0xa855f7]);
    notes.push([S + 5200, S + 11600, isEnd ? '顶住强推贴回中场 · 趁多层碎星 +40%~60% 易伤斩杀！' : '稳住内侧身位，顺势为满 100 能增殖拼星座留足调整位', '治疗交大抬覆白炽星尘软狂暴高压', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 5400, pos: { x: 0, z: 10 }, text: isEnd ? '强化推力！紧贴中场逆推避裂口' : '提前贴内侧逆推 · 防吹进裂口', color: '#fbbf24' });
  }

  // ── 7. 增殖（H5 一分为二 2大星破99%盾 / H6 群星有首 1大+5小 & 一分为二分裂闪现 / M7 三标记拼群星有首） ─
  else if (kind === 'prolif1' || kind === 'prolif2' || kind === 'prolif_m') {
    c.setUnit(0, [[0, 0, -10, kind === 'prolif1' ? 83 : 66], [12000, 0, -10, kind === 'prolif1' ? 76 : 58]]);
    if (kind === 'prolif1') {
      // 英雄一轮：拼「星座：一分为二（2 颗大星）」→ Boss 获 20 秒 99% 众生之盾 → 20 秒内全清双大星提前破盾拿 +20% 易伤！
      const leftG = [[1, -15, 5], [3, -13, 4], [5, -15, 7], [7, -11, 7], [9, -13, 8], [11, -12, 5]];
      const rightG = [[2, 15, 5], [4, 13, 4], [6, 15, 7], [8, 11, 7], [10, 13, 8], [12, 12, 5]];
      [...leftG, ...rightG].forEach(([uid, tx, tz]) => {
        c.setUnit(uid, [[0, tx * 0.4, tz - 6, 100], [3600, tx, tz, 100], [9800, tx, tz, 86], [12000, tx * 0.65, tz - 4, 94]]);
      });
      casts.push([S + 800, S + 4400, 1318509, -1, 0, '', '至尊吉美尔鲁斯']);
      demoZones.push({ a: S + 800, b: S + 4400, x: -13, z: 6, r: 5.5, kind: 'soak', color: 0x34d399 });
      demoZones.push({ a: S + 800, b: S + 4400, x: 13, z: 6, r: 5.5, kind: 'soak', color: 0x34d399 });
      // 4.4s 迸裂生成 2 大星 + 99% 众生之盾穹顶，9.8s 提前全清破盾！
      demoProps.push({ a: S + 4400, b: S + 9800, x: -13, z: 6, r: 2.5, kind: 'star', color: 0x34d399, shatteredAt: S + 9800 });
      demoProps.push({ a: S + 4400, b: S + 9800, x: 13, z: 6, r: 2.5, kind: 'star', color: 0x34d399, shatteredAt: S + 9800 });
      demoProps.push({ a: S + 4400, b: S + 9800, x: 0, z: -10, r: 8.5, kind: 'dome', color: 0x38bdf8 });
      demoLines.push({ a: S + 4400, b: S + 9800, p0: { x: -13, z: 6 }, p1: { x: 0, z: -10 }, color: 0x38bdf8, width: 0.35 });
      demoLines.push({ a: S + 4400, b: S + 9800, p0: { x: 13, z: 6 }, p1: { x: 0, z: -10 }, color: 0x38bdf8, width: 0.35 });
      demoZones.push({ a: S + 9800, b: S + 11800, x: 0, z: -10, r: 7.5, kind: 'holy', color: 0xfbbf24 });

      notes.push([S + 800, S + 4600, '满 100 能增殖：扎堆成大星、孤立成小星，拼 3 大星座！', '一分为二(2大) / 群星有首(1大+多小) / 宇宙入侵者(全小)', 0x34d399]);
      notes.push([S + 4600, S + 11600, '子体给首领套 20 秒 99% 众生之盾 · 速杀破盾换 +20% 易伤！', '同步使白炽星尘 +10%，全员转火 20 秒内清光双大星', 0xfbbf24]);
      labels3d.push({ a: S + 4400, b: S + 9800, pos: { x: 0, z: -10 }, text: '众生之盾 · 99%减伤(20s) 杀子体破盾！', color: '#38bdf8' });
      labels3d.push({ a: S + 9800, b: S + 11800, pos: { x: 0, z: -10 }, text: '星座碎裂！首领 +20% 易伤', color: '#fbbf24' });
    } else if (kind === 'prolif2') {
      // 英雄二轮：前半演示「群星有首（1大 + 5小）」站位；后半演示碎「一分为二」后强化寰宇裂伤双闪分裂！
      const bigG = [[1, -15, 3], [2, -13, 3], [3, -15, 5], [4, -13, 5], [11, -14, 6], [12, -12, 4]];
      const smallG = [[5, 8, -4], [6, 20, -4], [7, 10, 8], [8, 22, 8], [9, 14, 19], [10, 2, 18]];
      bigG.forEach(([uid, tx, tz]) => c.setUnit(uid, [[0, tx, tz, 100], [6000, tx, tz, 100], [8800, -10, -4, 100], [12000, -10, -4, 100]]));
      smallG.forEach(([uid, tx, tz]) => c.setUnit(uid, [[0, tx, tz, 100], [6000, tx, tz, 100], [8800, 12, -6, 100], [12000, 12, -6, 100]]));
      // 前半 1 大 + 5 小（共 6 颗 star <= 池上限 8！）
      demoZones.push({ a: S + 400, b: S + 5600, x: -14, z: 4, r: 5.5, kind: 'soak', color: 0x34d399 });
      demoProps.push({ a: S + 2400, b: S + 5800, x: -14, z: 4, r: 2.4, kind: 'star', color: 0x34d399 });
      smallG.slice(0, 5).forEach(([, tx, tz]) => {
        demoProps.push({ a: S + 2400, b: S + 5800, x: tx, z: tz, r: 1.25, kind: 'star', color: 0x38bdf8 });
      });
      // 后半 6.4s..11.6s：演示碎「一分为二」后，寰宇裂伤闪现时分裂出分体双线扑击 (-18, 16) 与 (+18, 16)！
      demoLines.push({ a: S + 6800, b: S + 11400, p0: { x: 0, z: -10 }, p1: { x: -18, z: 16 }, color: 0xd946ef, width: 0.42 });
      demoLines.push({ a: S + 6800, b: S + 11400, p0: { x: 0, z: -10 }, p1: { x: 18, z: 16 }, color: 0xd946ef, width: 0.42 });
      demoProps.push({ a: S + 8400, b: S + 11600, x: -18, z: 16, r: 5.0, kind: 'rift', color: 0x9333ea });
      demoProps.push({ a: S + 8400, b: S + 11600, x: 18, z: 16, r: 5.0, kind: 'rift', color: 0x9333ea });
      demoProps.push({ a: S + 7600, b: S + 11400, x: 18, z: 16, r: 1.6, kind: 'wraith', color: 0xe879f9 });

      notes.push([S + 400, S + 6000, '二轮拆「群星有首（1大+多小）」或「宇宙入侵者（全小）」', '按团本顺序拆星，20 秒内全清子体破 99% 盾拿 +20% 易伤', 0x38bdf8]);
      notes.push([S + 6000, S + 11600, '三大星座强化对照：一分为二→裂伤分裂！', '群星有首→引力脉冲猛增 | 宇宙入侵者→驱散燃烬挂毁灭吸收', 0xd946ef]);
      labels3d.push({ a: S + 1200, b: S + 5800, pos: { x: 14, z: 6 }, text: '群星有首 · 1大星 + 多小星', color: '#38bdf8' });
      labels3d.push({ a: S + 7200, b: S + 11400, pos: { x: 18, z: 16 }, text: '碎一分为二强化 · 闪现双分裂！', color: '#e879f9' });
    } else {
      // M[7] 史诗增殖：服从三标记约束拼「群星有首（1大+5小）」+ 20 秒内全清破 99% 盾！
      const bigM = [[1, -15, 4], [2, -13, 4], [3, -15, 6], [4, -13, 6]];
      const smallM = [[5, 8, -2], [6, 20, -2], [7, 10, 10], [8, 22, 10], [9, 14, 22]];
      bigM.forEach(([uid, tx, tz]) => c.setUnit(uid, [[0, tx * 0.5, tz - 4, 100], [4200, tx, tz, 100], [10000, tx, tz, 86], [12000, tx, tz, 94]]));
      smallM.forEach(([uid, tx, tz]) => c.setUnit(uid, [[0, tx * 0.5, tz * 0.5, 100], [4200, tx, tz, 100], [10000, tx, tz, 86], [12000, tx, tz, 94]]));
      c.setUnit(10, [[0, 0, 12, 100], [4200, 0, 26, 100], [12000, 0, 26, 98]]);
      c.placeGroup([[11, -14, 14], [12, -2, -20]]);
      demoZones.push({ a: S + 800, b: S + 4400, x: -14, z: 5, r: 5.0, kind: 'soak', color: 0x34d399 });
      demoProps.push({ a: S + 4400, b: S + 10000, x: -14, z: 5, r: 2.3, kind: 'star', color: 0x34d399, shatteredAt: S + 10000 });
      smallM.forEach(([, tx, tz]) => {
        demoProps.push({ a: S + 4400, b: S + 10000, x: tx, z: tz, r: 1.25, kind: 'star', color: 0x38bdf8, shatteredAt: S + 10000 });
      });
      demoProps.push({ a: S + 4400, b: S + 10000, x: 0, z: -10, r: 8.5, kind: 'dome', color: 0x38bdf8 });
      demoZones.push({ a: S + 10000, b: S + 11800, x: 0, z: -10, r: 7.5, kind: 'holy', color: 0xfbbf24 });

      notes.push([S + 600, S + 4600, '史诗增殖：按星辰(大星)/微粒(小星)/熵能(避星)拼星座！', '严守三标记防即死，同步拼出目标星座（如 1 大 + 多小）', 0x34d399]);
      notes.push([S + 4600, S + 11600, '20 秒内全清子体破 99% 众生盾 → +20% 易伤！', '注意三星座强化代价，治疗稳住递增白炽星尘', 0xfbbf24]);
      labels3d.push({ a: S + 1000, b: S + 9800, uid: 10, text: '熵能 · 避星保命', color: '#f472b6' });
      labels3d.push({ a: S + 4400, b: S + 10000, pos: { x: 0, z: -10 }, text: '99% 众生之盾 · 速清子体破盾', color: '#38bdf8' });
    }
  }

  // ── 8. 星界燃烬（碎宇宙入侵者后：40s 高额法术 DoT 需驱散，但驱散者自身吃「毁灭」吸收盾 → 错开驱散！） ─
  else {
    c.setUnit(0, [[0, 0, -10, 43], [12000, 0, -10, 38]]);
    c.placeGroup([
      [1, -2, -3], [2, 3, -3], [3, -5, -7], [4, 5, -7],
      [5, -14, 10], [6, 14, 10], [7, -18, 2], [8, 18, 2],
      [9, 0, 18], [10, 0, 2], [11, -8, 16], [12, 8, 16],
    ]);
    // 1.2s 给 #5/#6 挂 40s 紫燃烬 DoT；
    // 3.4s 治疗 #11 单驱 #5 -> #5 消除，#11 自身立刻亮红「毁灭治疗吸收盾」-> 5.0..6.6s 双治疗刷穿变绿；
    // 7.4s 治疗 #12 错开单驱 #6（间隔 4.0s！）-> #12 接「毁灭」吸收盾并迅速刷穿！
    demoZones.push({ a: S + 1200, b: S + 3400, uid: 5, r: 3.4, kind: 'void', color: 0xa855f7 });
    demoZones.push({ a: S + 1200, b: S + 7400, uid: 6, r: 3.4, kind: 'void', color: 0xa855f7 });
    demoLines.push({ a: S + 3200, b: S + 4200, p0: { uid: 11 }, p1: { uid: 5 }, color: 0x34d399, width: 0.42 });
    demoZones.push({ a: S + 3400, b: S + 6400, uid: 11, r: 3.8, kind: 'danger', color: 0xef4444 });
    demoZones.push({ a: S + 6400, b: S + 7200, uid: 11, r: 3.8, kind: 'soak', color: 0x34d399 });
    demoLines.push({ a: S + 7200, b: S + 8200, p0: { uid: 12 }, p1: { uid: 6 }, color: 0x34d399, width: 0.42 });
    demoZones.push({ a: S + 7400, b: S + 10600, uid: 12, r: 3.8, kind: 'danger', color: 0xef4444 });
    demoZones.push({ a: S + 10600, b: S + 11600, uid: 12, r: 3.8, kind: 'soak', color: 0x34d399 });
    marks.push([S + 1200, S + 3400, 1319554, 5, 0], [S + 1200, S + 7400, 1319554, 6, 0]);

    notes.push([S + 800, S + 5600, '碎「宇宙入侵者」后：驱散 40 秒星界燃烬会反噬驱散者！', '每次驱散都会给驱散者自己挂高额治疗吸收盾「毁灭」', 0xef4444]);
    notes.push([S + 5600, S + 11600, '治疗严格错开驱散：刷穿 #11 吸收盾后，再由 #12 驱下一名！', '严禁一口气群驱把治疗自己吸死，稳血稳步压进斩杀', 0x34d399]);
    labels3d.push({ a: S + 3400, b: S + 6600, uid: 11, text: '治11 驱散吃「毁灭」吸收 · 先刷穿！', color: '#ef4444' });
    labels3d.push({ a: S + 7400, b: S + 11000, uid: 12, text: '治12 错开驱散接第二层吸收', color: '#38bdf8' });
  }

  return c;
}

export function build2907DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 2907,
    name: '至尊吉美尔鲁斯',
    isMythic,
    slotCount: isMythic ? 10 : 9,
    makeSlot,
    mapRadius: 50,
    book: {
      1315863: ['心灵灼烧', 0xd946ef],
      1315869: ['心灵灼烧', 0xd946ef],
      1318359: ['寰宇裂伤', 0xa855f7],
      1315806: ['星河轰击', 0xff5a5f],
      1325658: ['寂静湮灭', 0xef4444],
      1318160: ['引力脉冲', 0x38bdf8],
      1318509: ['增殖', 0x34d399],
      1319554: ['星界燃烬', 0xa855f7],
    },
  });
}

export function compute2907DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  // 寂静湮灭：特写右侧幻变体分裂与双断链
  if ((!isMythic && slot === 3) || (isMythic && slot === 4)) {
    return { x: 10, y: 1.8, z: 3, yaw: 0.08, pitch: 0.74, dist: lerp(38, 48, f) };
  }
  // 星界燃烬：聚焦双治疗错开驱散区
  if ((!isMythic && slot === 7) || (isMythic && slot === 8)) {
    return { x: 0, y: 1.8, z: 10, yaw: 0, pitch: 0.76, dist: 46 };
  }
  // 史诗无餍宇宙 / 增殖拼星座：高广角全览大星/小星/熵能站位
  if ((!isMythic && (slot === 5 || slot === 6)) || (isMythic && (slot === 3 || slot === 6 || slot === 7))) {
    return { x: 0, y: 1.8, z: 4, yaw: 0, pitch: 0.88, dist: 62 };
  }
  return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.80, dist: 54 };
}
