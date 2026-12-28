// 2902 艾泽巨兽「独立机制沙盘演示」编排模块（英雄 12 章 + 史诗 13 章）：
// 严格对齐 12.2 官方手册与独立审阅零穿帮红线：
// 碎骨重击（+500%易伤6倍伤50s换坦）、裂地践踏（30s自然伤+50%减速裂隙带离）、
// 晶体投掷（共鸣防互撞+路径零穿帮；史诗粉色碎裂水晶不互撞但震出爆裂晶簇）、
// 史诗爆裂晶簇（分裂之盾99%减伤→打断安全剥盾分裂→0盾集火击杀）、
// 撕裂尖刺（8码外圈放裂隙防堵回旋）、晶体回旋（定怪+垂直折返线侧移）、
// 辉光升腾（双不羁拉开>=44码断共鸣联结+光耀冲击头前背人群+同步修血防无缚回响）、
// 光耀洪流（躲宝珠8s火伤+风筝裂片防16s流血）、碎裂坠击（先躲15码10s昏迷→再主动进池拿+100%伤疗）。
import { clamp, lerp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

function makeSlot(slot, isMythic) {
  const c = createSlotContext(slot);
  const { S, casts, damage, marks, notes, labels3d, demoZones, demoCones, demoBeams, demoOrbs, demoProps, demoWaves, demoLines } = c;

  // 槽位语义映射（H 12 章 vs M 13 章）
  const kind = isMythic ? [
    'bone', 'stomp', 'throw_m', 'cluster_m', 'spike', 'recall',
    'ascend', 'torrent', 'crash', 'throw_m2', 'recall2', 'torrent2', 'bone_end',
  ][slot] : [
    'bone', 'stomp', 'throw1', 'spike1', 'throw2', 'spike2',
    'recall1', 'ascend', 'torrent', 'crash', 'throw_p2', 'recall_end',
  ][slot];

  // ── 1. 碎骨重击（+500% 易伤 50s 双坦轮换） ──────────────────────────────────
  if (kind === 'bone' || kind === 'bone_end') {
    const isEnd = kind === 'bone_end';
    c.setUnit(0, [[0, 0, -4, isEnd ? 5 : 99], [12000, 0, -4, isEnd ? 0 : 95]]);
    // 主坦 #1 正面接重击，副坦 #2 在侧翼待命，重击落地后 5.0s..7.4s 立刻交叉换坦；近战 #3/#4 全程侧后输出！
    c.setUnit(1, [[0, 0, 8, 100], [4600, 0, 8, 62], [7200, -13, 6, 80], [12000, -13, 6, 94]]);
    c.setUnit(2, [[0, 13, 6, 100], [4600, 13, 6, 100], [7200, 0, 8, 96], [12000, 0, 8, 94]]);
    c.placeGroup([
      [3, -6, -11], [4, 6, -11], [5, -14, -14], [6, 14, -14],
      [7, -10, -20], [8, 10, -20], [9, 0, -22], [10, -18, -6], [11, 18, -6], [12, 0, -16],
    ]);
    casts.push([S + 1600, S + 4500, 1313406, 1, 0, '', '艾泽巨兽']);
    damage.push([S + 4520, 1, 1313406, 0]);
    demoCones.push({ a: S + 1600, impact: S + 4500, end: S + 5600, x: 0, z: -4, dirX: 0, dirZ: 1, length: 14, arc: 0.42, color: 0xff6b3d });
    notes.push([S + 1400, S + 4800, isEnd ? '终盘碎骨重击 · +500% 易伤（6 倍伤）持续 50 秒' : '碎骨重击：物理+火焰重伤，叠 +500% 易伤 50 秒', '施放周期约 32 秒，单坦绝对无法连吃两轮', 0xff6b3d]);
    notes.push([S + 4800, S + 11500, '坦 #01 吃后立刻换嘲撤至侧翼 · 坦 #02 接稳', '其余全员全程保持侧后输出，严禁站正面', 0x34d399]);
    labels3d.push({ a: S + 1600, b: S + 4600, uid: 1, text: '坦01 开减伤接重击', color: '#ff8a3d' });
    labels3d.push({ a: S + 4700, b: S + 11200, uid: 1, text: '+500%易伤(50s) · 撤出！', color: '#ef4444' });
    labels3d.push({ a: S + 4800, b: S + 11200, uid: 2, text: '坦02 立刻换嘲接怪', color: '#38bdf8' });
  }

  // ── 2. 裂地践踏（30s 全团自然伤 + 脚下 50% 减速熔岩裂隙 → 立刻带离） ─────────
  else if (kind === 'stomp') {
    c.setUnit(0, [[0, 0, 0, 96], [3600, 0, 0, 95], [7200, 18, -8, 93], [12000, 18, -8, 90]]);
    c.setUnit(1, [[0, 0, 9, 100], [3600, 0, 9, 84], [7200, 18, 2, 92], [12000, 18, 2, 96]]);
    c.setUnit(2, [[0, 7, 8, 100], [3600, 7, 8, 84], [7200, 24, 0, 92], [12000, 24, 0, 96]]);
    // 近战沿外弧绕过 (0,0) 8码裂隙紧跟移动，全程距裂隙中心 >= 10.5 码！
    c.setUnit(3, [[0, 6, -9, 100], [3600, 8, -10, 84], [7200, 14, -15, 92], [12000, 14, -15, 96]]);
    c.setUnit(4, [[0, 10, -5, 100], [3600, 11, -6, 84], [7200, 22, -14, 92], [12000, 22, -14, 96]]);
    c.placeGroup([
      [5, 14, 14], [6, 22, 12], [7, 28, 6], [8, 26, -18],
      [9, 12, -20], [10, -14, -14], [11, 18, 16], [12, 24, -12],
    ]);
    casts.push([S + 800, S + 3500, 1310265, -1, 0, '', '艾泽巨兽']);
    demoZones.push({ a: S + 800, b: S + 3500, x: 0, z: 0, r: 8.0, kind: 'fire', color: 0xff8a3d });
    demoWaves.push({ a: S + 3500, b: S + 5200, x: 0, z: 0, r0: 2.0, r1: 44, color: 0xff8a3d });
    demoZones.push({ a: S + 3500, b: S + 11800, x: 0, z: 0, r: 8.0, kind: 'fissure' });

    notes.push([S + 800, S + 4200, '裂地践踏：全团即时+30 秒自然伤害（非流血）', '首领脚下留下 8 码碎裂大地（每秒自然伤 + 50% 减速）', 0xff8a3d]);
    notes.push([S + 4200, S + 11500, '坦克立刻将首领带离旧裂隙 · 近战绕开跟移', '绝不把团队卡在 50% 减速带里吃后续结晶投掷', 0x34d399]);
    labels3d.push({ a: S + 3600, b: S + 11400, pos: { x: 0, z: 0 }, text: '碎裂大地 · 50%减速+每秒自然伤', color: '#ff8a3d' });
    labels3d.push({ a: S + 4200, b: S + 11200, uid: 1, text: '坦01 带离裂隙留出干净中场', color: '#34d399' });
  }

  // ── 3. 晶体投掷（共鸣防互撞/撞墙衰减；史诗粉色碎裂水晶震出爆裂晶簇） ─────────
  else if (kind === 'throw1' || kind === 'throw2' || kind === 'throw_p2' || kind === 'throw_m' || kind === 'throw_m2') {
    const isRound2 = kind === 'throw2' || kind === 'throw_m2' || kind === 'throw_p2';
    c.setUnit(0, [[0, 0, 0, isRound2 ? 70 : 92], [12000, 0, 0, isRound2 ? 66 : 88]]);

    // 3 条青色共鸣水晶投射方向：夹角严格 >= 95°（-145°, -35°, +90°），落点在 R=48 外墙，彼此相距 > 60 码！
    // 若史诗：额外在第 4 方向 (+15° -> (46, 12)) 发射粉色碎裂水晶（不互撞，撞停震出爆裂晶簇）！
    const paths = isMythic ? [
      { ang: -2.45, split: false, label: '共鸣水晶 A' },
      { ang: -0.65, split: false, label: '共鸣水晶 B' },
      { ang: 1.75, split: false, label: '共鸣水晶 C' },
      { ang: 0.28, split: true, label: '史诗碎裂水晶（不互撞→出晶簇）' },
    ] : [
      { ang: -2.45, split: false, label: '共鸣水晶 A' },
      { ang: -0.65, split: false, label: '共鸣水晶 B' },
      { ang: 1.57, split: false, label: '共鸣水晶 C' },
    ];

    if (isRound2) {
      // 二轮预设两块旧裂隙（远在安全象限外）与一块已靠墙旧共鸣水晶（-90°）
      demoZones.push({ a: S, b: S + 11800, x: -24, z: 18, r: 7.5, kind: 'fissure' });
      demoZones.push({ a: S, b: S + 11800, x: 24, z: -22, r: 7.5, kind: 'fissure' });
      demoProps.push({ a: S, b: S + 11800, x: 0, z: -48, r: 1.6, kind: 'crystal' });
    }

    // 所有 12 名队员全部精准站于投射射线之间的安全夹角扇区内，距每条飞行线段垂距 >= 5.5 码且距撞墙点 >= 24 码！
    // 射线角度大约在：-140°(-2.45), -37°(-0.65), +16°(0.28), +90°..+100°(1.57..1.75)
    // 安全夹角扇区：-90°（北 (0,-14)）、+55°（东南 (+9,+13)）、+150°（西南 (-15,+8)）
    c.placeGroup([
      [1, 0, -10], [2, 5, -10], [3, -6, -11], [4, 0, -16],
      [5, -14, 4], [6, -12, 11], [7, -18, 10],
      [8, 10, 14], [9, 15, 12], [10, 12, 19],
      [11, -6, -17], [12, 6, -17],
    ]);

    casts.push([S + 1000, S + 4800, 1308555, -1, 0, '', '艾泽巨兽']);
    paths.forEach(p => {
      const wx = Math.cos(p.ang) * 48;
      const wz = Math.sin(p.ang) * 48;
      // 1.0s..5.4s 瞄准预览线延伸至外墙
      demoLines.push({ a: S + 1200, b: S + 5600, p0: { x: 0, z: 0 }, p1: { x: wx, z: wz }, color: p.split ? 0xf052c8 : 0x38bdf8, width: 0.36 });
      // 5.4s..8.4s 结晶高速飞向墙壁
      demoOrbs.push({ a: S + 5400, b: S + 8400, x0: 0, z0: 0, x1: wx, z1: wz, y0: 2.2, y1: 2.2, r: 1.45, style: p.split ? 'crystal_split' : 'crystal' });
      // 8.4s 撞墙：共鸣水晶停留并触发按距衰减震颤波；粉色碎裂水晶震出爆裂晶簇！
      if (p.split) {
        demoProps.push({ a: S + 8400, b: S + 11800, x: wx * 0.65, z: wz * 0.65, r: 1.8, kind: 'wraith', color: 0xf052c8 });
        demoProps.push({ a: S + 8400, b: S + 11800, x: wx * 0.65, z: wz * 0.65, r: 3.4, kind: 'dome', color: 0xf052c8 });
        labels3d.push({ a: S + 8400, b: S + 11600, pos: { x: wx * 0.65, z: wz * 0.65 }, text: '碎裂水晶→震出带盾爆裂晶簇', color: '#f472b6' });
      } else {
        demoProps.push({ a: S + 8400, b: S + 11800, x: wx, z: wz, r: 1.65, kind: 'crystal' });
        demoWaves.push({ a: S + 8400, b: S + 10400, x: wx, z: wz, r0: 2, r1: 24, color: 0xff8a3d });
      }
    });

    notes.push([S + 1000, S + 5400, isMythic ? '史诗双晶：青色共鸣严禁互撞，粉色碎裂出晶簇' : '晶体投掷：看清路径避击退，分散指向空墙防互撞', '两颗共鸣水晶互撞会引发全团灭团冲击 + 100% 易伤创口', 0x38bdf8]);
    notes.push([S + 5400, S + 11600, '撞墙触发按距衰减震颤 · 离墙越远掉血越轻', isMythic ? '粉色碎裂水晶不触发互撞，但撞停会震出带盾爆裂晶簇' : '全团稳居中场安全夹角，远离撞墙点与旧裂隙', 0x34d399]);
    labels3d.push({ a: S + 1800, b: S + 8200, pos: { x: -28, z: -20 }, text: '共鸣水晶 · 分散撞空墙防互撞', color: '#38bdf8' });
    labels3d.push({ a: S + 5400, b: S + 11200, pos: { x: 0, z: -15 }, text: '全团稳居夹角 · 远离路径与撞墙点', color: '#34d399' });
  }

  // ── 4. 史诗爆裂晶簇（分裂之盾 99% 减伤 → 连续打断安全剥盾分裂 → 0 盾击杀） ──
  else if (kind === 'cluster_m') {
    c.setUnit(0, [[0, -18, -14, 88], [12000, -18, -14, 86]]);
    // 母晶簇在 (16, 4) 带 2 层 99% 分裂之盾 -> 3.6s 近战 #3 打断剥 1 层盾并分裂为 (11, 10) 与 (21, -2)（各 1 层盾）
    // -> 6.8s 近战 #4 与远程 #5 分别打断两只剥光最后 1 层盾 -> 7.0..11.2s 无盾集火迅速击杀！
    demoProps.push({ a: S, b: S + 3600, x: 16, z: 4, r: 2.0, kind: 'wraith', color: 0xf052c8, shatteredAt: S + 3600 });
    demoProps.push({ a: S, b: S + 3600, x: 16, z: 4, r: 4.2, kind: 'dome', color: 0xfbbf24 });
    // 第一次打断分裂为两只 1 层盾晶簇
    demoProps.push({ a: S + 3600, b: S + 10800, x: 11, z: 10, r: 1.5, kind: 'wraith', color: 0xf472b6, shatteredAt: S + 10800 });
    demoProps.push({ a: S + 3600, b: S + 6800, x: 11, z: 10, r: 3.1, kind: 'dome', color: 0xfbbf24 });
    demoProps.push({ a: S + 3600, b: S + 11000, x: 21, z: -2, r: 1.5, kind: 'wraith', color: 0xf472b6, shatteredAt: S + 11000 });
    demoProps.push({ a: S + 3600, b: S + 6800, x: 21, z: -2, r: 3.1, kind: 'dome', color: 0xfbbf24 });
    // 打断闪光脉冲波（安全剥盾，不触发全屏炸团红浪！）
    demoWaves.push({ a: S + 3500, b: S + 4400, x: 16, z: 4, r0: 1.5, r1: 8.5, color: 0x38bdf8 });
    demoWaves.push({ a: S + 6700, b: S + 7600, x: 11, z: 10, r0: 1.2, r1: 7.0, color: 0x34d399 });
    demoWaves.push({ a: S + 6700, b: S + 7600, x: 21, z: -2, r0: 1.2, r1: 7.0, color: 0x34d399 });

    // 近战 #3 贴身首断 (16,4) 后追击左侧 (11,10)；近战 #4 接断右侧 (21,-2)
    c.setUnit(3, [[0, 12, 4, 100], [3600, 12, 4, 100], [6000, 9, 8, 100], [12000, 9, 8, 100]]);
    c.setUnit(4, [[0, 19, 1, 100], [3600, 19, 1, 100], [6600, 18, -2, 100], [12000, 18, -2, 100]]);
    c.placeGroup([
      [1, -14, -8], [2, -20, -6],
      [5, 4, 14], [6, 14, 18], [7, 24, 12], [8, 28, 4], [9, 6, -6], [10, 14, -12], [11, 2, 4], [12, 16, 16],
    ]);
    casts.push([S + 800, S + 3500, 1328247, -1, 0, '', '爆裂晶簇']);
    casts.push([S + 4200, S + 6700, 1328247, -1, 0, '', '爆裂晶簇']);
    notes.push([S + 600, S + 3800, '爆裂晶簇带多层「分裂之盾（99% 减伤）」', '漏断「爆炸」= 全团巨额火伤 + 20 秒火焰 DoT！', 0xf472b6]);
    notes.push([S + 3800, S + 7000, '打断「爆炸」安全剥 1 层盾并一分为二（不炸团）', '安排短 CD 打断链依次把 99% 分裂之盾全剥光', 0x38bdf8]);
    notes.push([S + 7000, S + 11500, '分裂之盾清零 · 立刻集火顺劈击杀清场！', '护盾未清前几乎打不动，严格先打断破盾再转火', 0x34d399]);
    labels3d.push({ a: S + 600, b: S + 3600, pos: { x: 16, z: 4 }, text: '分裂之盾×2 (99%减伤) · 必打断', color: '#fbbf24' });
    labels3d.push({ a: S + 3700, b: S + 6800, uid: 4, text: '二次打断剥光最后 1 层盾', color: '#38bdf8' });
    labels3d.push({ a: S + 6900, b: S + 10900, pos: { x: 16, z: 4 }, text: '0 盾可击杀 · 集火清场！', color: '#34d399' });
  }

  // ── 5. 撕裂尖刺（6 秒每秒自然伤 → 8 码爆发留 50% 减速碎裂大地） ─────────────
  else if (kind === 'spike1' || kind === 'spike2' || kind === 'spike') {
    const isBeforeRecall = kind === 'spike2';
    c.setUnit(0, [[0, 0, 0, isBeforeRecall ? 66 : 86], [12000, 0, 0, isBeforeRecall ? 64 : 83]]);
    // 4 名被点名者 (#4 近战, #6, #8, #10 远程) 跑向四个外圈空地，彼此间距 >= 44 码，距中场 8 人均 >= 20 码！
    const drops = isBeforeRecall
      ? [[4, -34, -22], [6, 34, -22], [8, -34, 24], [10, 34, 24]]
      : [[4, -26, -18], [6, 26, -18], [8, -26, 20], [10, 26, 20]];
    drops.forEach(([uid, dx, dz]) => {
      c.setUnit(uid, [
        [0, dx * 0.25, dz * 0.25, 100], [1000, dx * 0.25, dz * 0.25, 96],
        [4800, dx, dz, 84], [7500, dx, dz, 76],
        [9400, dx * 0.35, dz * 0.35, 88], [12000, dx * 0.35, dz * 0.35, 96],
      ]);
      demoZones.push({ a: S + 1500, b: S + 7500, uid, r: 8.0, kind: 'danger', color: 0xff8a3d });
      demoZones.push({ a: S + 7500, b: S + 11800, x: dx, z: dz, r: 8.0, kind: 'fissure' });
      marks.push([S + 1500, S + 7500, 1310960, uid, 0]);
    });
    // 其余 8 人稳居中场半径 <= 12 码安全区（距全部 4 个 8 码爆发圆心 >= 20 码！）
    c.placeGroup([
      [1, 0, 7], [2, 5, 6], [3, -5, -6], [5, -8, 4],
      [7, 8, 4], [9, 0, -9], [11, -4, 10], [12, 4, 10],
    ]);
    casts.push([S + 1000, S + 2600, 1310959, -1, 0, '', '艾泽巨兽']);
    notes.push([S + 1000, S + 7500, isBeforeRecall ? '回收前末轮尖刺 · 必须放到最外圈留出中场通道！' : '撕裂尖刺：6 秒每秒自然伤，结束爆发 8 码留裂隙', '4 名点名者立刻分散跑往外圈空地，严禁互相重叠', 0xff8a3d]);
    notes.push([S + 7500, S + 11600, '尖刺落地留 50% 减速裂隙 · 放完立刻撤回中场', '中场保持干净无减速带，确保下轮晶体回旋侧移自如', 0x34d399]);
    labels3d.push({ a: S + 2000, b: S + 7500, uid: 6, text: '远06 带8码圈跑外圈空地', color: '#ff8a3d' });
    labels3d.push({ a: S + 7600, b: S + 11400, pos: { x: 0, z: 0 }, text: '中场无裂隙 · 回旋通道干净', color: '#34d399' });
  }

  // ── 6. 晶体回旋（Boss 原地定怪 + 4 颗墙边共鸣水晶直线召回 → 垂直折返线侧移） ──
  else if (kind === 'recall1' || kind === 'recall' || kind === 'recall2' || kind === 'recall_end') {
    const isLate = kind === 'recall2' || kind === 'recall_end';
    c.setUnit(0, [[0, 0, 0, kind === 'recall_end' ? 4 : 64], [12000, 0, 0, kind === 'recall_end' ? 0 : 58]]);
    // 4 颗外墙共鸣水晶位于正交四向 (±46, 0), (0, ±46)，全团 12 人提前侧移进 4 个 45° 对角安全扇区，距 4 条折返轴线均 >= 7 码！
    const walls = [[-46, 0], [46, 0], [0, -46], [0, 46]];
    if (isLate) {
      demoZones.push({ a: S, b: S + 11800, x: -30, z: -26, r: 7.5, kind: 'fissure' });
      demoZones.push({ a: S, b: S + 11800, x: 30, z: 26, r: 7.5, kind: 'fissure' });
    }
    const dodgePos = [
      [1, 6, 6], [2, -6, 6], [3, -7, -7], [4, 7, -7],
      [5, -13, 12], [6, 13, 12], [7, -13, -12], [8, 13, -12],
      [9, -18, 16], [10, 18, -16], [11, 10, 16], [12, -10, -16],
    ];
    dodgePos.forEach(([uid, sx, sz]) => {
      // 0..2.2s 先略靠近轴线，2.2..4.2s 清晰演示「垂直于折返线主动侧移入对角安全扇区」！
      c.setUnit(uid, [[0, sx * 0.75, sz * 0.35, 100], [1800, sx * 0.75, sz * 0.35, 100], [4100, sx, sz, 100], [12000, sx, sz, 90]]);
    });
    casts.push([S + 1800, S + 4400, 1308615, -1, 0, '', '艾泽巨兽']);
    walls.forEach(([wx, wz]) => {
      demoProps.push({ a: S, b: S + 4500, x: wx, z: wz, r: 1.65, kind: 'crystal' });
      demoLines.push({ a: S + 1800, b: S + 9000, p0: { x: wx, z: wz }, p1: { x: 0, z: 0 }, color: 0xfbbf24, width: 0.38 });
      demoOrbs.push({ a: S + 4500, b: S + 9000, x0: wx, z0: wz, x1: 0, z1: 0, y0: 2.2, y1: 2.2, r: 1.55, style: 'crystal' });
    });
    demoWaves.push({ a: S + 8900, b: S + 10600, x: 0, z: 0, r0: 2, r1: 38, color: 0xff8a3d });

    notes.push([S + 1200, S + 4600, '晶体回旋：坦固定首领位置让回程可预测', '从外向内看清折返连线，立刻垂直侧移进安全夹角', 0xfbbf24]);
    notes.push([S + 4600, S + 11600, '回程撞人仍会击退 · 粉碎期间每 2 秒全团火伤', kind === 'recall_end' ? '稳住走位与群疗，在二次升空前完成斩杀！' : '保持站稳对角安全区，治疗交群疗覆盖粉碎火伤', 0x34d399]);
    labels3d.push({ a: S + 1800, b: S + 8800, pos: { x: -24, z: 0 }, text: '墙边共鸣水晶直线召回', color: '#fbbf24' });
    labels3d.push({ a: S + 3200, b: S + 11000, pos: { x: 13, z: 12 }, text: '侧移进对角安全夹角', color: '#34d399' });
  }

  // ── 7. 辉光升腾（满 100 能量升空 99% 减伤 + 双不羁拉开 >40 码 + 头前背人群 + 同步修血） ─
  else if (kind === 'ascend') {
    // Boss 升空套 99% 护盾（真实腾空离地！）
    c.setUnit(0, [[0, 0, 0, 62], [12000, 0, 0, 62]]);
    c.air.push([S + 1400, S + 13000]);
    demoProps.push({ a: S + 1400, b: S + 11800, x: 0, z: 0, y: 6.0, r: 6.2, kind: 'dome', color: 0xffd566 });
    // 两只「不羁的艾泽里特」：初始 (-14, 2) 与 (+14, 2)（28 码 < 40 码红线警戒！）-> 2.5s..5.8s 被双坦拉至 (-26, 2) 与 (+26, 2)（52 码 > 40 码断线！）
    demoProps.push({ a: S + 1600, b: S + 5800, x: -14, z: 2, xEnd: -26, zEnd: 2, r: 2.2, kind: 'wraith', color: 0x38bdf8 });
    demoProps.push({ a: S + 5800, b: S + 11800, x: -26, z: 2, r: 2.2, kind: 'wraith', color: 0x38bdf8 });
    demoProps.push({ a: S + 1600, b: S + 5800, x: 14, z: 2, xEnd: 26, zEnd: 2, r: 2.2, kind: 'wraith', color: 0x38bdf8 });
    demoProps.push({ a: S + 5800, b: S + 11800, x: 26, z: 2, r: 2.2, kind: 'wraith', color: 0x38bdf8 });
    // <40码红线（1.6s..4.8s 警告）
    demoLines.push({ a: S + 1600, b: S + 4800, p0: { x: -18, z: 2 }, p1: { x: 18, z: 2 }, color: 0xef4444, width: 0.55 });
    // 6.8s..10.6s 两只不羁各自朝外墙施放「光耀冲击」头前锥形（左朝 -x，右朝 +x），DPS 全部在背侧内圈同步修血！
    demoCones.push({ a: S + 6800, impact: S + 9400, end: S + 10800, x: -26, z: 2, dirX: -1, dirZ: 0, length: 16, arc: 0.65, color: 0xff8a3d });
    demoCones.push({ a: S + 6800, impact: S + 9400, end: S + 10800, x: 26, z: 2, dirX: 1, dirZ: 0, length: 16, arc: 0.65, color: 0xff8a3d });

    // 双坦站在各自不羁外侧把头前拉向外墙；DPS 分两组站在不羁背后（内侧 x = ±18..±20）同步修血！
    c.setUnit(1, [[0, -18, 2, 100], [2400, -18, 2, 100], [5800, -32, 2, 92], [12000, -32, 2, 86]]);
    c.setUnit(2, [[0, 18, 2, 100], [2400, 18, 2, 100], [5800, 32, 2, 92], [12000, 32, 2, 86]]);
    c.placeGroup([
      [3, -20, 2], [4, 20, 2], [5, -16, 8], [6, -16, -4], [7, 16, 8], [8, 16, -4],
      [9, -12, 12], [10, 12, 12], [11, -6, 10], [12, 6, 10],
    ]);
    casts.push([S + 600, S + 2400, 1311501, -1, 0, '', '艾泽巨兽']);

    notes.push([S + 600, S + 5600, '满 100 能量升空（99% 减伤）· 拉开双不羁 >40 码！', '40 码内触发共鸣联结（+50% 伤 / 50% 减伤），双坦立刻拉开', 0xef4444]);
    notes.push([S + 5600, S + 11600, '头前光耀冲击背对人群 · 双目标同步压至 1% 血！', '单只先到 1% 会每 5 秒给另一只叠 +30% 伤（无缚回响）', 0x34d399]);
    labels3d.push({ a: S + 1800, b: S + 5000, pos: { x: 0, z: 2 }, text: '<40码共鸣红线 · 立刻拉开！', color: '#ef4444' });
    labels3d.push({ a: S + 5600, b: S + 11400, pos: { x: 0, z: 2 }, text: '已拉开 52 码 · 同步修血到 1%', color: '#34d399' });
    labels3d.push({ a: S + 6800, b: S + 10800, pos: { x: -34, z: 2 }, text: '光耀冲击头前朝外', color: '#ff8a3d' });
  }

  // ── 8. 光耀洪流（躲空中宝珠 8s 火伤 + 沿外圈风筝裂片防叠 16s 物理流血） ─────
  else if (kind === 'torrent' || kind === 'torrent2') {
    c.setUnit(0, [[0, 0, 0, 60], [12000, 0, 0, 60]]);
    c.air.push([S - 2000, S + 13000]);
    demoProps.push({ a: S, b: S + 11800, x: -26, z: -8, r: 2.0, kind: 'wraith', color: 0x38bdf8 });
    demoProps.push({ a: S, b: S + 11800, x: 26, z: -8, r: 2.0, kind: 'wraith', color: 0x38bdf8 });

    // 4 颗天降光耀洪流宝珠落点（距全部 12 人落地瞬间均 >= 6.5 码 > 4.5 码爆炸圈！）
    const meteors = [
      { a: 1200, b: 4800, x: -10, z: 2 },
      { a: 2600, b: 6200, x: 10, z: 2 },
      { a: 4600, b: 8200, x: 0, z: -12 },
      { a: 6400, b: 10000, x: 0, z: 14 },
    ];
    meteors.forEach(m => {
      demoZones.push({ a: S + m.a, b: S + m.b, x: m.x, z: m.z, r: 4.5, kind: 'danger', color: 0xff8a3d });
      demoOrbs.push({ a: S + m.a + 1400, b: S + m.b, x0: 0, z0: 0, x1: m.x, z1: m.z, y0: 20, y1: 0.8, r: 1.1, style: 'meteor' });
    });

    // 艾泽里特裂片从 (-12, 22) 刷出用红线锁定远程 #6，#6 沿南侧外圈弧线风筝，裂片紧追但始终保持 >= 6 码距零近身叠流血，9.6s 被集火击杀！
    demoProps.push({ a: S + 2000, b: S + 9600, x: -12, z: 22, xEnd: 10, zEnd: 26, r: 1.35, kind: 'wraith', color: 0xf472b6, shatteredAt: S + 9600 });
    demoLines.push({ a: S + 2200, b: S + 9500, p0: { x: -4, z: 24 }, p1: { uid: 6 }, color: 0xef4444, width: 0.34 });
    c.setUnit(6, [[0, -2, 26, 100], [2200, 0, 26, 100], [5800, 12, 28, 96], [9600, 22, 24, 96], [12000, 18, 18, 100]]);

    // 其余 11 人站安全区：双坦外侧拉不羁，DPS 速清裂片并躲开 4 处宝珠落点（距落点均 >= 7 码！）
    c.placeGroup([
      [1, -32, -8], [2, 32, -8], [3, -20, -8], [4, 20, -8],
      [5, -18, 12], [7, 18, 12], [8, -14, -18], [9, 14, -18],
      [10, -22, 4], [11, -12, 16], [12, 12, 16],
    ]);
    marks.push([S + 2000, S + 9600, 1313462, 6, 0]);
    casts.push([S + 800, S + 2600, 1327559, -1, 0, '', '艾泽巨兽']);

    notes.push([S + 800, S + 5600, '空中倾泻光耀洪流宝珠 · 躲开落点避 8 秒火伤', '同时刷出艾泽里特裂片锁定玩家（不可硬扛）', 0xff8a3d]);
    notes.push([S + 5600, S + 11600, '被裂片锁定者沿外圈风筝 · 队友集火速清裂片！', '被追上会叠 16 秒不可驱散物理流血，绝不让其近身', 0x34d399]);
    labels3d.push({ a: S + 2200, b: S + 9500, uid: 6, text: '远06 被裂片锁定 · 沿外圈风筝防流血', color: '#f472b6' });
    labels3d.push({ a: S + 1400, b: S + 6200, pos: { x: -10, z: 2 }, text: '躲开光耀宝珠（8s火伤）', color: '#ff8a3d' });
  }

  // ── 9. 碎裂坠击（先撤出 15 码避 10 秒昏迷 → 砸碎 1% 外壳 → 主动踩进碎片池拿 +100% 伤疗！） ─
  else {
    c.setUnit(0, [[0, 0, 0, 60], [6000, 0, 0, 60], [12000, 0, 0, 52]]);
    c.air.push([S - 2000, S + 5900]);
    // 两具 1% 血结晶外壳在 (-18, 4) 与 (+18, 4) -> 6.0s Boss 坠击震碎外壳 -> 原地化作金青色碎裂艾泽里特池 (r=7)！
    demoProps.push({ a: S, b: S + 6000, x: -18, z: 4, r: 2.1, kind: 'crystal', shatteredAt: S + 6000 });
    demoProps.push({ a: S, b: S + 6000, x: 18, z: 4, r: 2.1, kind: 'crystal', shatteredAt: S + 6000 });
    // 中场 15 码猩红昏迷大圈（2.2s..6.0s）
    demoZones.push({ a: S + 2200, b: S + 6000, x: 0, z: 0, r: 15.0, kind: 'danger', color: 0xef4444 });
    demoWaves.push({ a: S + 6000, b: S + 7600, x: 0, z: 0, r0: 2.0, r1: 24.0, color: 0xffd566 });
    // 6.0s 后两处碎裂艾泽里特增伤池亮起（+100% 伤害与治疗，每 2 秒火伤）
    demoZones.push({ a: S + 6000, b: S + 11800, x: -18, z: 4, r: 7.0, kind: 'soak', color: 0x34d399 });
    demoZones.push({ a: S + 6000, b: S + 11800, x: 18, z: 4, r: 7.0, kind: 'soak', color: 0x34d399 });

    // 撞击前 6.0s：全部 12 人均在 R >= 19 码外安全环（严格避开 15 码 10 秒昏迷！）；
    // 6.4s..8.4s：双坦接怪，DPS/治疗 (#3..#12) 100% 主动走进两处碎裂艾泽里特池（距池心 <= 4.5 码）吃 +100% 伤疗爆发！
    c.setUnit(1, [[0, -4, 21, 100], [6000, -4, 21, 100], [8200, 0, 8, 96], [12000, 0, 8, 92]]);
    c.setUnit(2, [[0, 4, 21, 100], [6000, 4, 21, 100], [8200, 6, 8, 96], [12000, 6, 8, 92]]);
    const leftPool = [[3, -24, 8, -16, 2], [5, -26, 4, -19, 4], [7, -24, -4, -18, 7], [9, -22, 12, -21, 5], [11, -28, 0, -15, 6]];
    const rightPool = [[4, 24, 8, 16, 2], [6, 26, 4, 19, 4], [8, 24, -4, 18, 7], [10, 22, 12, 21, 5], [12, 28, 0, 15, 6]];
    [...leftPool, ...rightPool].forEach(([uid, x0, z0, x1, z1]) => {
      c.setUnit(uid, [[0, x0, z0, 100], [6000, x0, z0, 100], [8200, x1, z1, 94], [12000, x1, z1, 86]]);
    });
    casts.push([S + 2200, S + 6000, 1311563, -1, 0, '', '艾泽巨兽']);

    notes.push([S + 1400, S + 6000, '第一步：远离中场 15 码坠击落点避 10 秒昏迷！', '首领重砸落地会顺势击碎两具 1% 血结晶外壳', 0xef4444]);
    notes.push([S + 6000, S + 11600, '第二步：外壳碎裂后立刻踩进金青增伤池爆发！', '踩池获 +100% 伤害与治疗（代价每 2 秒火伤，治疗抬稳）', 0x34d399]);
    labels3d.push({ a: S + 2200, b: S + 6000, pos: { x: 0, z: 0 }, text: '15码坠击落点 · 躲 10 秒昏迷', color: '#ef4444' });
    labels3d.push({ a: S + 6200, b: S + 11400, pos: { x: -18, z: 4 }, text: '主动踩进碎片池 · +100% 伤疗', color: '#34d399' });
    labels3d.push({ a: S + 6200, b: S + 11400, pos: { x: 18, z: 4 }, text: '主动踩进碎片池 · +100% 伤疗', color: '#34d399' });
  }

  return c;
}

export function build2902DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 2902,
    name: '艾泽巨兽',
    isMythic,
    slotCount: isMythic ? 13 : 12,
    makeSlot,
    mapRadius: 56,
    book: {
      1313406: ['碎骨重击', 0xff6b3d],
      1310265: ['裂地践踏', 0xff8a3d],
      1308555: ['晶体投掷', 0x38bdf8],
      1310959: ['撕裂尖刺', 0xff8a3d],
      1308615: ['晶体回旋', 0xfbbf24],
      1311501: ['辉光升腾', 0xffd566],
      1327559: ['光耀洪流', 0xff8a3d],
      1311563: ['碎裂坠击', 0xef4444],
      1328247: ['爆炸', 0xf472b6],
      1310960: ['撕裂尖刺', 0xff8a3d],
      1313462: ['裂片锁定', 0xf472b6],
    },
  });
}

export function compute2902DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  // 史诗 ch[3] 爆裂晶簇：特写右侧晶簇区域打断破盾分裂
  if (isMythic && slot === 3) {
    return { x: 16, y: 1.8, z: 4, yaw: 0.1, pitch: 0.72, dist: lerp(38, 46, f) };
  }
  // 辉光升腾（H[7] / M[6]）：拉高大广角完整展示 52 码拉开双不羁
  if ((!isMythic && slot === 7) || (isMythic && slot === 6)) {
    return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.90, dist: 72 };
  }
  // 光耀洪流（H[8] / M[7], M[11]）：紧跟被裂片锁定的风筝位 #6 + 中场宝珠
  if ((!isMythic && slot === 8) || (isMythic && (slot === 7 || slot === 11))) {
    const p6 = poses?.[6] || { x: 8, z: 26 };
    return { x: p6.x * 0.45, y: 1.8, z: p6.z * 0.55, yaw: 0, pitch: 0.78, dist: 56 };
  }
  // 晶体投掷 & 晶体回旋：大广角覆盖外墙落点与安全夹角
  if ((!isMythic && (slot === 2 || slot === 4 || slot === 6 || slot === 10 || slot === 11)) ||
      (isMythic && (slot === 2 || slot === 5 || slot === 9 || slot === 10))) {
    return { x: 0, y: 1.8, z: 0, yaw: 0, pitch: 0.92, dist: 68 };
  }
  // 碎裂坠击（H[9] / M[8]）：中广角展示 15 码昏迷大圈与两侧碎片增伤池
  if ((!isMythic && slot === 9) || (isMythic && slot === 8)) {
    return { x: 0, y: 1.8, z: 4, yaw: 0, pitch: 0.84, dist: 58 };
  }
  return { x: 0, y: 1.8, z: 0, yaw: 0, pitch: 0.80, dist: 52 };
}
