// 2910 诺克提纳克斯「独立机制沙盘演示」编排模块（英雄 11 章 + 史诗弹性 10 章）：
// 完整演示崩落（6.5码致命火伤+免疫结晶）、音波冲击（5秒读条嘲讽改向扫晶/+500%易伤90s无视护甲）、
// 俯冲轰炸（>=6人进12码分摊破晶）、回响突袭 & 恶毒回响（外扩/内收双段均6码分散+提前撤离残影）、
// 共鸣尖啸（10秒吸气前清晶压低15秒艾泽里特碎片火伤）、史诗活体水晶破壳→初生魔像锁定风筝→净化共鸣递增速杀。
import { clamp, lerp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=2';

function makeSlot(slot, isMythic) {
  const c = createSlotContext(slot);
  const { S, casts, damage, marks, notes, labels3d, demoZones, demoBeams, demoOrbs, demoProps, demoWaves, demoLines } = c;

  const kind = isMythic ? [
    'collapse', 'sonic', 'living', 'fixate', 'discord',
    'purify', 'dive', 'echo_out', 'echo_in', 'screech',
  ][slot] : [
    'collapse1', 'sonic', 'dive1', 'echo_out1', 'echo_in1', 'screech1',
    'collapse2', 'echo_in2', 'screech2', 'echo_out2', 'dive_end',
  ][slot];

  // ── 1. 崩落（6.5 码红圈落晶 + 免疫状态；史诗区分普通晶与活体水晶） ───────────
  if (kind === 'collapse1' || kind === 'collapse2' || kind === 'collapse') {
    const isRound2 = kind === 'collapse2';
    c.setUnit(0, [[0, 0, -4, isRound2 ? 62 : 98], [12000, 0, -4, isRound2 ? 58 : 94]]);
    const drops = isMythic ? [
      { x: -16, z: 6, split: false }, { x: 16, z: 6, split: false },
      { x: -18, z: -12, split: true }, { x: 18, z: -12, split: true },
    ] : [
      { x: -18, z: 4, split: false }, { x: -10, z: 12, split: false },
      { x: 16, z: 6, split: false }, { x: 14, z: -10, split: false },
    ];
    // 全团 12 人提前撤离 6.5 码落点（落地瞬间距任意红圈圆心 >= 8.5 码！）
    c.placeGroup([
      [1, 0, 5], [2, 5, 5], [3, -4, 3], [4, 4, 2],
      [5, -6, 22], [6, 6, 22], [7, 0, 25], [8, -2, -18],
      [9, 6, -18], [10, -28, 14], [11, 28, 14], [12, 0, 16],
    ]);
    casts.push([S + 1000, S + 5200, 1300047, -1, 0, '', '诺克提纳克斯']);
    drops.forEach(d => {
      demoZones.push({ a: S + 1000, b: S + 5200, x: d.x, z: d.z, r: 6.5, kind: 'danger', color: d.split ? 0xf472b6 : 0xff6b3d });
      demoOrbs.push({ a: S + 3600, b: S + 5200, x0: d.x, z0: d.z, x1: d.x, z1: d.z, y0: 24, y1: 0.4, r: 1.4, style: d.split ? 'crystal_split' : 'crystal' });
      demoProps.push({ a: S + 5200, b: S + 11800, x: d.x, z: d.z, r: 1.55, kind: d.split ? 'crystal_split' : 'crystal' });
    });

    notes.push([S + 800, S + 5400, '崩落：躲开 6.5 码致命落点，结晶落地默认免疫！', isMythic ? '史诗混有粉色「活体水晶」（破壳放魔像，留到尖啸灭团）' : '必须先靠「音波冲击」或「>=6 人俯冲轰炸」打脆弱再清', 0xff6b3d]);
    notes.push([S + 5400, S + 11600, isRound2 ? '把音波与轰炸分开覆盖两堆结晶 · 勿重复打同堆' : '每摧毁 1 块脆弱晶全团叠 +2% 伤疗（25 秒艾泽里特涌动）', '清晶越多，后续共鸣尖啸全团 15 秒火伤越低', 0x34d399]);
    labels3d.push({ a: S + 5200, b: S + 11400, pos: { x: drops[0].x, z: drops[0].z }, text: '免疫结晶 · 须先破防变脆弱', color: '#38bdf8' });
    if (isMythic) {
      labels3d.push({ a: S + 5200, b: S + 11400, pos: { x: -18, z: -12 }, text: '史诗活体水晶 · 破壳出魔像', color: '#f472b6' });
    }
  }

  // ── 2. 音波冲击（5 秒读条副坦嘲讽改向扫过 2 枚结晶，无视护甲 +500% 易伤 90s） ─
  else if (kind === 'sonic' || kind === 'living') {
    const isLiving = kind === 'living';
    c.setUnit(0, [[0, -14, 0, 90], [12000, -14, 0, 86]]);
    // 待破防结晶严格落在 Boss (-14,0) -> 副坦 (+20,0) 的正东直线上！
    // 若史诗活体水晶：目标活体水晶在 (+4, 0)，另一颗未计划释放的活体水晶在 (+4, -15) 刻意避开（垂距 15 码）！
    if (isLiving) {
      demoProps.push({ a: S, b: S + 7600, x: 4, z: 0, r: 1.7, kind: 'crystal_split', shatteredAt: S + 7600 });
      demoProps.push({ a: S + 7600, b: S + 11800, x: 4, z: 0, r: 1.8, kind: 'wraith', color: 0xf59e0b });
      demoProps.push({ a: S, b: S + 11800, x: 4, z: -15, r: 1.7, kind: 'crystal_split' });
      labels3d.push({ a: S + 1800, b: S + 7400, pos: { x: 4, z: -15 }, text: '第二枚活体水晶 · 刻意避开防连放', color: '#38bdf8' });
      labels3d.push({ a: S + 7600, b: S + 11500, pos: { x: 4, z: 0 }, text: '破壳放出初生魔像 · 立刻转火！', color: '#fbbf24' });
    } else {
      demoProps.push({ a: S, b: S + 10800, x: -2, z: 0, r: 1.55, kind: 'crystal', crackedAt: S + 7600, shatteredAt: S + 10800 });
      demoProps.push({ a: S, b: S + 11200, x: 10, z: 0, r: 1.55, kind: 'crystal', crackedAt: S + 7600, shatteredAt: S + 11200 });
      demoZones.push({ a: S + 7600, b: S + 11200, x: -2, z: 0, r: 3.4, kind: 'soak', color: 0x34d399 });
      demoZones.push({ a: S + 7600, b: S + 11200, x: 10, z: 0, r: 3.4, kind: 'soak', color: 0x34d399 });
      if (isMythic) {
        demoProps.push({ a: S, b: S + 11800, x: 6, z: -15, r: 1.6, kind: 'crystal_split' });
      }
    }

    // 主坦 #1 初始在南侧 (-14, 10) 拉怪，读条后撤离；副坦 #2 跑到 (+20, 0) 在读条中嘲讽把音波改向正东扫过结晶！
    c.setUnit(1, [[0, -14, 10, 100], [3400, -14, 10, 100], [5200, -22, 12, 100], [12000, -22, 12, 100]]);
    c.setUnit(2, [[0, 14, 12, 100], [2800, 20, 0, 100], [7600, 20, 0, 66], [12000, 20, 0, 88]]);
    // 其余 10 人全在安全南北两翼（|z| >= 9 码，距正东轴线垂距 >= 9 码，零穿帮！）
    c.placeGroup([
      [3, -10, 10], [4, -4, 10], [5, 2, 12], [6, 10, 12],
      [7, -8, -10], [8, 0, -10], [9, 12, -10], [10, -18, -10], [11, -2, 16], [12, 10, 16],
    ]);

    casts.push([S + 2500, S + 7500, 1323462, 2, 0, '', '诺克提纳克斯']);
    damage.push([S + 7520, 2, 1323462, 0]);
    // 2.5s..4.0s 先指主坦，4.0s 副坦嘲讽改向正东扫过结晶，7.5s 发炮！
    demoBeams.push({ a: S + 2500, fireStart: S + 99999, fireEnd: S + 4000, x0: -14, z0: 0, x1: -14, z1: 12, width: 0.7, warnColor: 0x38bdf8 });
    demoBeams.push({ a: S + 4000, lockAt: S + 6800, fireStart: S + 7500, fireEnd: S + 9600, x0: -14, z0: 0, x1: 24, z1: 0, width: 1.05, color: 0x38bdf8, warnColor: 0xfbbf24 });

    notes.push([S + 2200, S + 7500, isLiving ? '史诗活体水晶：嘲讽改向只扫 1 枚，严禁连放多只！' : '音波冲击（5 秒读条）：副坦站结晶外侧嘲讽改向！', '音波无视护甲并叠 90 秒 +500% 易伤（6 倍致死），须给吸收/通用减伤', 0x38bdf8]);
    notes.push([S + 7500, S + 11600, isLiving ? '活体水晶破壳放出初生魔像 · 全团立刻转火' : '被扫结晶立刻变脆弱 · 全团集火碎晶叠 +2% 涌动', '绝不可让活体水晶留到共鸣尖啸（震碎直接灭团）', 0x34d399]);
    labels3d.push({ a: S + 3200, b: S + 7600, uid: 2, text: '坦02 读条嘲讽把音波拉过结晶', color: '#fbbf24' });
    if (!isLiving) {
      labels3d.push({ a: S + 7600, b: S + 11200, pos: { x: 4, z: 0 }, text: '已脆弱！立刻集火碎晶', color: '#34d399' });
    }
  }

  // ── 3. 俯冲轰炸（>=6 人 / 超过 5 名进 12 码分摊破晶） ─────────────────────────
  else if (kind === 'dive1' || kind === 'dive' || kind === 'dive_end') {
    const isEnd = kind === 'dive_end';
    c.setUnit(0, [[0, -10, -8, isEnd ? 4 : 85], [6400, -10, -8, isEnd ? 2 : 84], [7200, 10, 4, isEnd ? 1 : 82], [12000, 10, 4, isEnd ? 0 : 78]]);
    // 目标结晶位于 (10, 4)，远05 带 12 码分摊圈跑至结晶旁，6 名队友 (#1,#3,#4,#6,#7,#11 共 7 人 > 5!) 齐进圈内！
    demoProps.push({ a: S, b: S + 11200, x: 10, z: 4, r: 1.6, kind: 'crystal', crackedAt: S + 6900, shatteredAt: S + 11200 });
    demoZones.push({ a: S + 6900, b: S + 11200, x: 10, z: 4, r: 3.6, kind: 'soak', color: 0x34d399 });
    if (isMythic) {
      // 史诗非目标活体水晶置 20 码外 (-12, 16) 绝不误触！
      demoProps.push({ a: S, b: S + 11800, x: -12, z: 16, r: 1.65, kind: 'crystal_split' });
      labels3d.push({ a: S + 1800, b: S + 10800, pos: { x: -12, z: 16 }, text: '远处活体水晶 · 避开防误放', color: '#f472b6' });
    }
    c.setUnit(5, [[0, 2, 12, 100], [1600, 2, 12, 100], [4200, 10, 4, 100], [7000, 10, 4, 72], [12000, 10, 4, 92]]);
    const soakers = [
      [1, -4, -4, 6, 2], [3, -2, 2, 8, 8], [4, 2, -2, 14, 2],
      [6, 18, 12, 14, 8], [7, 20, -4, 12, -1], [11, 4, 16, 6, 7],
    ];
    soakers.forEach(([uid, x0, z0, x1, z1]) => {
      c.setUnit(uid, [[0, x0, z0, 100], [1800, x0, z0, 100], [5000, x1, z1, 100], [7000, x1, z1, 74], [12000, x1, z1, 94]]);
    });
    c.placeGroup([[2, -16, -8], [8, -14, -16], [9, -20, 4], [10, -8, 18], [12, 22, 14]]);

    casts.push([S + 1600, S + 6800, 1297078, 5, 0, '', '诺克提纳克斯']);
    demoZones.push({ a: S + 1600, b: S + 6900, uid: 5, r: 12.0, kind: 'soak', color: 0x4df5a8 });
    demoWaves.push({ a: S + 6800, b: S + 8000, x: 10, z: 4, r0: 2, r1: 12.5, color: 0x4df5a8 });

    notes.push([S + 1200, S + 6800, '俯冲轰炸：点名带到结晶旁 · 至少 6 人（>5 名）进 12 码！', '若圈内 <=5 人无法施加脆弱，分摊同时压低物理爆发伤', 0x4df5a8]);
    notes.push([S + 6800, S + 11600, isEnd ? '7 人稳接末轮分摊保活 · 交光爆发直接斩杀！' : '轰炸落地瞬间结晶变脆弱 · 立刻转火清晶叠涌动', '治疗提前抬满血线，覆盖轰炸物理分摊伤害', 0x34d399]);
    labels3d.push({ a: S + 2400, b: S + 6900, uid: 5, text: '7人进12码分摊 (>5人达标！)', color: '#4df5a8' });
    labels3d.push({ a: S + 7000, b: S + 11200, pos: { x: 10, z: 4 }, text: '结晶已脆弱 · 立刻集火', color: '#34d399' });
  }

  // ── 4. 回响突袭（外扩 & 内收两段均须 6 码分散，外扩命中留残影） ───────────────
  else if (kind === 'echo_out1' || kind === 'echo_out2' || kind === 'echo_out') {
    c.setUnit(0, [[0, 0, 0, 81], [12000, 0, 0, 77]]);
    // 12 人严格分散（任意两两间距 >= 8.5 码 > 6.0 码！），外扩波 r: 2 -> 46 @ 2.2s..5.6s
    // 4 个外扩生成残影的点位于 4 名队员位置，在波纹经过精确时刻留下半透明英雄残影；随后全团再横移 >= 10 码远离残影迎接内收波！
    const spread = [
      [1, -8, -8, -8, -8], [2, 8, -8, 8, -8],
      [3, -10, 8, -10, 8], [4, 10, 8, 10, 8],
      [5, -22, -6, -24, 10], [6, 22, -6, 24, 10],
      [7, -18, 20, -6, 22], [8, 18, 20, 6, 22],
      [9, 0, -22, 0, -22], [10, 0, 14, 0, 14],
      [11, -18, -20, -18, -20], [12, 18, -20, 18, -20],
    ];
    spread.forEach(([uid, x0, z0, x1, z1]) => {
      c.setUnit(uid, [[0, x0 * 0.7, z0 * 0.7, 100], [1800, x0, z0, 100], [5000, x0, z0, 92], [6800, x1, z1, 92], [12000, x1, z1, 92]]);
    });
    // 4 个残影严格在波纹扫过 #5(-22,-6 r=22.8), #6(22,-6 r=22.8), #7(-18,20 r=26.9), #8(18,20 r=26.9) 瞬间生成
    // t_out(r) = 2200 + (r - 2) / 44 * 3400 => r=22.8 -> 3807ms, r=26.9 -> 4124ms
    const echoes = [
      { x: -22, z: -6, spawn: 3800, det: 8100 },
      { x: 22, z: -6, spawn: 3800, det: 8100 },
      { x: -18, z: 20, spawn: 4120, det: 7780 },
      { x: 18, z: 20, spawn: 4120, det: 7780 },
    ];
    casts.push([S + 1400, S + 2200, 1302849, -1, 0, '', '诺克提纳克斯']);
    demoWaves.push({ a: S + 2200, b: S + 5600, x: 0, z: 0, r0: 2, r1: 46, color: 0x38bdf8 });
    demoWaves.push({ a: S + 6200, b: S + 9800, x: 0, z: 0, r0: 46, r1: 2, color: 0xff6b3d });
    echoes.forEach(e => {
      demoProps.push({ a: S + e.spawn, b: S + e.det + 200, x: e.x, z: e.z, kind: 'echo', shatteredAt: S + e.det + 200 });
      demoZones.push({ a: S + e.det - 200, b: S + e.det + 900, x: e.x, z: e.z, r: 8.0, kind: 'danger', color: 0xff5a5f });
    });

    notes.push([S + 1000, S + 5600, '回响突袭：外扩青波扫过全场 · 全团保持 6 码分散！', '外扩与内收两段波命中都会炸 6 码，外波有几率原地留残影', 0x38bdf8]);
    notes.push([S + 5600, S + 11600, '内收橙波来临前：记清残影立刻撤离，同时保持 6 码分散', '留意「坠落碎片」30% 减速，减速者提前起跑', 0xff6b3d]);
    labels3d.push({ a: S + 3800, b: S + 7800, pos: { x: -22, z: -6 }, text: '外波留下的虚空残影 · 内波会引爆！', color: '#c084fc' });
    labels3d.push({ a: S + 5200, b: S + 9400, uid: 5, text: '远05 提前撤离残影且保 6 码分散', color: '#34d399' });
  }

  // ── 5. 恶毒回响（特写外圈残影 + 坠落碎片 30% 减速者趁内波前及时撤离） ───────
  else if (kind === 'echo_in1' || kind === 'echo_in2' || kind === 'echo_in') {
    c.setUnit(0, [[0, 0, 0, 79], [12000, 0, 0, 75]]);
    // 4 个外圈已有残影（r ≈ 26），内收波 r: 44 -> 2 @ 4.2s..8.6s，抵达 r=26 约在 6.08s！
    const echoes = [
      { x: 24, z: 10, det: 6080 }, { x: -24, z: 10, det: 6080 },
      { x: 20, z: -16, det: 6120 }, { x: -20, z: -16, det: 6120 },
    ];
    echoes.forEach(e => {
      demoProps.push({ a: S, b: S + e.det + 200, x: e.x, z: e.z, kind: 'echo', shatteredAt: S + e.det + 200 });
      demoZones.push({ a: S + 1200, b: S + e.det, x: e.x, z: e.z, r: 8.0, kind: 'void', color: 0xc084fc, fill: false });
      demoZones.push({ a: S + e.det, b: S + e.det + 1100, x: e.x, z: e.z, r: 8.0, kind: 'danger', color: 0xff4252 });
    });
    // 外圈 #8 初始紧贴残影 (24,10) 且带 30% 减速 -> 1.8s..4.8s 治疗给加速立刻撤离至 (12, 18)（距残影 14.4 码 > 9 码且与全团保 6.8 码间距！）
    c.setUnit(8, [[0, 22, 12, 100], [1600, 22, 12, 92], [4800, 12, 18, 92], [12000, 12, 18, 96]]);
    c.setUnit(7, [[0, -22, 12, 100], [1600, -22, 12, 92], [4800, -12, 18, 92], [12000, -12, 18, 96]]);
    c.placeGroup([
      [1, -8, -4], [2, 8, -4], [3, -6, 8], [4, 6, 8],
      [5, -18, -2], [6, 18, -2], [9, 0, -16], [10, 0, 20], [11, -10, -12], [12, 10, -12],
    ]);
    demoWaves.push({ a: S + 4200, b: S + 8600, x: 0, z: 0, r0: 44, r1: 2, color: 0xff6b3d });
    notes.push([S + 600, S + 5600, '外圈自查身后残影 · 趁内收橙波在外提前撤离！', '内波撞上残影会引爆 8 码致命火环，减速者提前开位移', 0xff6b3d]);
    notes.push([S + 5600, S + 11500, '撤离残影同时维持 6 码分散防内波互炸！', '身后的残影轰然引爆，全员零减员安全过波', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 6000, pos: { x: 24, z: 10 }, text: '身后残影 · 内波必炸 8 码！', color: '#ef4444' });
    labels3d.push({ a: S + 1400, b: S + 6200, uid: 8, text: '远08 提前跨出残影爆圈且保 6 码', color: '#34d399' });
  }

  // ── 6. 共鸣尖啸（10 秒吸气持续火伤 → 震碎剩晶叠 15 秒火焰碎片 DoT） ─────────
  else if (kind === 'screech1' || kind === 'screech2' || kind === 'screech') {
    const isClean = kind === 'screech2';
    c.setUnit(0, [[0, 0, 0, isClean ? 34 : 67], [12000, 0, 0, isClean ? 30 : 64]]);
    // 2 枚已脆弱结晶在尖啸前 (4.8s / 6.0s) 被全团集火清光；尖啸 @7.2s 只震碎少量残晶（H ch[8] 清至 0 晶！）
    demoProps.push({ a: S, b: S + 4800, x: -12, z: 8, r: 1.5, kind: 'crystal', crackedAt: S, shatteredAt: S + 4800 });
    demoZones.push({ a: S, b: S + 4800, x: -12, z: 8, r: 3.4, kind: 'soak', color: 0x34d399 });
    demoProps.push({ a: S, b: S + 6000, x: 12, z: 8, r: 1.5, kind: 'crystal', crackedAt: S, shatteredAt: S + 6000 });
    demoZones.push({ a: S, b: S + 6000, x: 12, z: 8, r: 3.4, kind: 'soak', color: 0x34d399 });
    if (!isClean) {
      demoProps.push({ a: S, b: S + 7400, x: -24, z: -12, r: 1.55, kind: 'crystal', shatteredAt: S + 7400 });
      demoZones.push({ a: S + 1200, b: S + 7400, x: -24, z: -12, r: 3.8, kind: 'danger', color: 0xff6b3d });
    }
    c.placeGroup([
      [1, 0, -9], [2, 6, -8], [3, -10, 6], [4, 10, 6],
      [5, -8, 16], [6, 8, 16], [7, 0, 18], [8, -16, 12],
      [9, 16, 12], [10, 0, 12], [11, -6, 20], [12, 6, 20],
    ]);
    casts.push([S + 1200, S + 7200, 1294383, -1, 0, '', '诺克提纳克斯']);
    demoWaves.push({ a: S + 1200, b: S + 7000, x: 0, z: 0, r0: 28, r1: 3, color: 0xff8a3d });
    demoWaves.push({ a: S + 7200, b: S + 9600, x: 0, z: 0, r0: 2, r1: 46, color: 0xef4444 });
    demoProps.push({ a: S + 6800, b: S + 11400, x: 0, z: 14, r: 9.0, kind: 'dome', color: 0x34d399 });

    notes.push([S + 1000, S + 6600, isMythic ? '共鸣尖啸（10s 吸气）：务必清光活体水晶与脆弱晶！' : '共鸣尖啸（10s 吸气每秒火伤）：抢在尖啸前清完脆弱晶', isMythic ? '史诗活体水晶留到尖啸震碎会直接叠灭团层数' : '每多留 1 块结晶，全团多叠 1 层 15 秒火焰持续伤害', 0xff8a3d]);
    notes.push([S + 6800, S + 11600, isClean ? '脆晶清零 · 0 层艾泽里特碎片火伤稳过！' : '尖啸震碎残晶 · 治疗交团队大减顶 15 秒火伤 DoT', '注意是火焰持续伤害（非流血），合理排好减伤链', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 6000, pos: { x: 12, z: 8 }, text: '速清脆弱晶 · 压低火伤层数', color: '#34d399' });
    labels3d.push({ a: S + 7200, b: S + 11400, pos: { x: 0, z: 14 }, text: '治疗大减顶 15 秒火焰 DoT', color: '#fbbf24' });
  }

  // ── 7. 史诗 M[3] 锁定（初生魔像不吃嘲讽追人 → 外圈弧线风筝 + 减速给加速 + 集火击杀） ─
  else if (kind === 'fixate') {
    c.setUnit(0, [[0, 0, -10, 82], [12000, 0, -10, 78]]);
    // 魔像从 (-14, 14) 追击至 (+14, 14)，远程 #6 始终领先魔像 6.2 码沿外圈风筝（零贴身穿模！），10.6s 魔像被集火击杀！
    demoProps.push({ a: S + 600, b: S + 10600, x: -16, z: 16, xEnd: 12, zEnd: 16, r: 1.8, kind: 'wraith', color: 0xf59e0b, shatteredAt: S + 10600 });
    c.setUnit(6, [[0, -9, 16, 100], [600, -9.5, 16, 100], [10600, 18.5, 16, 92], [12000, 18.5, 16, 98]]);
    demoLines.push({ a: S + 800, b: S + 10500, p0: { x: -2, z: 16 }, p1: { uid: 6 }, color: 0xfbbf24, width: 0.36 });
    c.placeGroup([
      [1, 0, -2], [2, 6, -3], [3, -6, 6], [4, 6, 6],
      [5, -10, 4], [7, 10, 4], [8, 0, 2], [9, -16, -2], [10, 16, -2], [11, 0, 24], [12, 12, 24],
    ]);
    marks.push([S + 600, S + 10600, 1326654, 6, 0]);
    notes.push([S + 600, S + 5600, '初生魔像不吃嘲讽 · 随机锁定追人且贴身致命！', '被锁定者沿外圈空地弧线风筝，若中坠落碎片 30% 减速立刻要加速', 0xfbbf24]);
    notes.push([S + 5600, S + 11500, '其余队友让开风筝通道 · 全力转火秒杀魔像！', '双坦在安全侧稳住首领，绝不穿过风筝路线', 0x34d399]);
    labels3d.push({ a: S + 800, b: S + 10600, uid: 6, text: '远06 被魔像锁定 · 保持 6 码外圈风筝', color: '#fbbf24' });
  }

  // ── 8. 史诗 M[4] 不谐鸣响（90 秒 +500% 易伤无视护甲 → 严格 1 换 1 轮换 + 吸收减伤） ─
  else if (kind === 'discord') {
    c.setUnit(0, [[0, -10, 0, 78], [12000, -10, 0, 74]]);
    // 第一波 2.8s 由坦 #1 吃下挂 [谐] 90s (+500%) -> 立刻撤出至 (-18, -14) 安全区 -> 8.6s 第二波由坦 #2 嘲讽顶上接稳！
    c.setUnit(1, [[0, 6, 0, 100], [3000, 6, 0, 62], [5800, -18, -14, 78], [12000, -18, -14, 92]]);
    c.setUnit(2, [[0, -18, 12, 100], [4200, -18, 12, 100], [6600, 6, 4, 100], [8800, 6, 4, 64], [12000, 6, 4, 88]]);
    c.placeGroup([
      [3, -12, 12], [4, -6, 12], [5, 0, 14], [6, 10, 16],
      [7, -6, -12], [8, 4, -12], [9, 14, -12], [10, 18, 14], [11, -14, 18], [12, 4, 18],
    ]);
    demoBeams.push({ a: S + 800, lockAt: S + 2400, fireStart: S + 2800, fireEnd: S + 4200, x0: -10, z0: 0, x1: 12, z1: 0, width: 0.95, color: 0x38bdf8 });
    demoBeams.push({ a: S + 5600, lockAt: S + 8000, fireStart: S + 8600, fireEnd: S + 10200, x0: -10, z0: 0, x1: 12, z1: 5.5, width: 0.95, color: 0xfbbf24 });
    damage.push([S + 2820, 1, 1328963, 0], [S + 8620, 2, 1328963, 0]);
    notes.push([S + 600, S + 5200, '不谐鸣响：90 秒 +500% 音波易伤（6 倍致死）+ 无视护甲流血', '90 秒覆盖多轮音波，吃过一轮绝对禁止连吃第二波！', 0xef4444]);
    notes.push([S + 5200, S + 11500, '坦 #01 带易伤撤至侧后 · 坦 #02 嘲讽轮换接二波', '护甲类减伤无效，治疗必须覆盖吸收盾与通用减伤', 0x34d399]);
    labels3d.push({ a: S + 2900, b: S + 11000, uid: 1, text: '坦01 带90s +500%易伤 · 撤离！', color: '#ef4444' });
    labels3d.push({ a: S + 5600, b: S + 10600, uid: 2, text: '坦02 轮换吃第二波 + 覆盖吸收盾', color: '#38bdf8' });
  }

  // ── 9. 史诗 M[5] 净化共鸣（初生魔像每 2 秒递增火焰脉冲 → 速杀终止共鸣） ────────
  else {
    c.setUnit(0, [[0, -6, -6, 74], [12000, -6, -6, 70]]);
    // 魔像在 (+8, 6) 每 2.0s (2.0/4.0/6.0/8.0s) 释放递增火焰波，9.4s 被全团集火秒杀终止共鸣！
    demoProps.push({ a: S, b: S + 9400, x: 8, z: 6, r: 1.85, kind: 'wraith', color: 0xff6b3d, shatteredAt: S + 9400 });
    [2000, 4000, 6000, 8000].forEach((t, i) => {
      demoWaves.push({ a: S + t, b: S + t + 1400, x: 8, z: 6, r0: 2, r1: 16 + i * 7, color: i >= 2 ? 0xef4444 : 0xff8a3d });
    });
    demoProps.push({ a: S + 5500, b: S + 9400, x: 0, z: 14, r: 8.5, kind: 'dome', color: 0x34d399 });
    // 坦克把 Boss 头前朝西北 (-12,-14) 避开风筝与远程半场，同时靠拢方便顺劈！
    c.placeGroup([
      [1, -12, -12], [2, -14, -4], [3, 2, 2], [4, 4, 10],
      [5, -4, 14], [6, 16, 12], [7, 14, -2], [8, 0, 18], [9, 8, 18], [10, -10, 10], [11, -2, 16], [12, 4, 16],
    ]);
    notes.push([S + 600, S + 5600, '净化共鸣：魔像每 2 秒辐射一次递增全团火焰伤害！', '存活越久脉冲越痛，绝不能把高递增魔像拖进尖啸', 0xff6b3d]);
    notes.push([S + 5600, S + 11500, '全团集火 9 秒内速杀魔像终止共鸣！', '坦克内侧微调首领辅助顺劈，同时头前避开远程路线', 0x34d399]);
    labels3d.push({ a: S + 1400, b: S + 9400, pos: { x: 8, z: 6 }, text: '净化共鸣递增脉冲 · 必须速杀！', color: '#ef4444' });
  }

  return c;
}

export function build2910DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 2910,
    name: '诺克提纳克斯',
    isMythic,
    slotCount: isMythic ? 10 : 11,
    makeSlot,
    mapRadius: 54,
    book: {
      1300047: ['崩落', 0xff6b3d],
      1323462: ['音波冲击', 0x38bdf8],
      1297078: ['俯冲轰炸', 0x4df5a8],
      1302849: ['回响突袭', 0x38bdf8],
      1302891: ['恶毒回响', 0xff6b3d],
      1294383: ['共鸣尖啸', 0xef4444],
      1328963: ['不谐鸣响', 0xef4444],
      1326654: ['锁定', 0xfbbf24],
    },
  });
}

export function compute2910DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  // 音波冲击 & 史诗活体水晶：先聚焦 Boss，再拉宽框住「Boss → 结晶 → 副坦」三点一线
  if ((!isMythic && slot === 1) || (isMythic && (slot === 1 || slot === 2))) {
    return { x: lerp(-8, 4, f), y: 1.8, z: 0, yaw: 0, pitch: 0.78, dist: lerp(46, 54, f) };
  }
  // 史诗 M[3] 锁定风筝：电影镜头紧跟被锁定者 #6 与追击魔像
  if (isMythic && slot === 3) {
    const p6 = poses?.[6] || { x: 4, z: 16 };
    return { x: p6.x * 0.7, y: 1.8, z: 14, yaw: 0, pitch: 0.74, dist: 46 };
  }
  // 恶毒回响：特写外圈残影与撤离队员 #8
  if ((!isMythic && (slot === 4 || slot === 7)) || (isMythic && slot === 8)) {
    return { x: 14, y: 1.8, z: 10, yaw: 0.14, pitch: 0.78, dist: 50 };
  }
  // 回响突袭：高俯角全景覆盖 46 码外扩/内收双波与 12 人 6 码分散
  if ((!isMythic && (slot === 3 || slot === 9)) || (isMythic && slot === 7)) {
    return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.92, dist: 68 };
  }
  return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.80, dist: 54 };
}
