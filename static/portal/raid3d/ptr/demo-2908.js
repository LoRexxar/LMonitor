// 2908 阿扎达斯的回响「独立机制沙盘演示」编排模块（英雄 10 章 + 史诗 11 章）：
// 严格遵守对象池配额（beam+line <= 12、zone+wave <= 24、r <= 40 兼容 H=66/M=60）与独立审阅零穿帮红线：
// 封锁（6码击退成网→扯直解交叉拿75s未授权访问80%暗蚀减伤→必须立刻进暗蚀防净化协议每秒叠伤！）、
// 史诗双网分流（蓝金封锁之网拿授权→必进暗蚀；紫黑暗黑系索无授权→必留亮区防-2%/s阑珊暮光！）、
// 黑暗之蚀守卫（离Boss防95%投射装甲+进出暗蚀控共鸣0..100+50%血秒破30%消解护盾压中和）、
// 抑制装置（暗蚀外99%防御矩阵+换断禁锢守5s免断+躲灭绝光线→进暗蚀能源故障仅剩可断泰坦弹幕）、
// 回荡猛击 + 熔铸之击（10码击退+复制电路+2全息守护者）+ 史诗淬炼↔日食火花暗蚀内外4码乒乓接球、
// 转阶段失控熔毁（速杀管理者中止+5%转储、史诗全面封锁日食晶格→引6码黑暗闪电汽化反应堆护盾→搬运主机组件→核心释能击退）、
// P2 全蚀（阑珊暮光变永久）+ 蚀变裁决（6码+200%即3倍伤40s换坦+腐化物质/史诗恒星坍缩>=4人6码分摊15s+200%回响轮换）+ 暗影星座（80%减速）+ 指令：根除（6秒昏迷闪电波）。
import { clamp, lerp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=1';

function makeSlot(slot, isMythic) {
  const c = createSlotContext(slot);
  const { S, casts, damage, marks, notes, labels3d, demoZones, demoBeams, demoOrbs, demoProps, demoWaves, demoLines } = c;

  const kind = isMythic ? [
    'shadow_grasp_m', 'dark_tether_m', 'lockdown_spark_m', 'overload_lattice_m',
    'dump_m', 'lightning_m', 'reactor_shield_m', 'component_m',
    'totality_m', 'verdict_m', 'stellar_collapse_m',
  ][slot] : [
    'lockdown1', 'eclipse_guard', 'bind_suppressor', 'slam_forge', 'lockdown2',
    'dump_h', 'totality_h', 'verdict_h', 'constellation_h', 'verdict_end_h',
  ][slot];

  // 辅助：铺设西半场清晰的暗蚀紫黑雾带（仅 3 块 eclipse 区域，绝不盖满全场，亮区 vs 暗蚀一目了然！）
  const addWestEclipse = (edgeX = -8) => {
    for (const ez of [-16, 0, 16]) {
      demoZones.push({ a: S, b: S + 11900, x: edgeX - 11, z: ez, r: 11.5, kind: 'eclipse', color: 0x581c87, alpha: 0.78 });
    }
  };

  // ── 1. H[0] 封锁（6 码击退分散 → 解 4 边蓝金网拿 75s 未授权访问 → 立刻进暗蚀防净化协议！） ─
  if (kind === 'lockdown1' || kind === 'lockdown2') {
    const isTight = kind === 'lockdown2';
    c.setUnit(0, [[0, isTight ? 0 : 8, -8, isTight ? 64 : 95], [12000, isTight ? 0 : 8, -8, isTight ? 60 : 91]]);
    if (isTight) {
      // 二次封锁：暗蚀已逼近外环 (r > 15)，仅留中场半径 14 亮区！
      for (const [ex, ez] of [[-24, 0], [24, 0], [0, -24], [0, 24]]) {
        demoZones.push({ a: S, b: S + 11900, x: ex, z: ez, r: 12.5, kind: 'eclipse', color: 0x581c87, alpha: 0.78 });
      }
    } else {
      addWestEclipse(-8);
    }
    // 4 名被点名者 (#5,#6,#7,#8)：4.5s 爆发瞬间两两 >= 7 码且距其余 8 人 >= 7 码 -> 4.5..8.0s 交叉换位拉直解网 -> 9.0..11.5s 拿 75s 授权后立刻跨进暗蚀防净化协议！
    const endX = isTight ? -18 : -16;
    c.setUnit(5, [[0, 2, 0, 100], [4500, 2, 0, 88], [8000, 10, 0, 84], [10400, endX, -4, 92], [12000, endX, -4, 96]]);
    c.setUnit(6, [[0, 10, 8, 100], [4500, 10, 8, 88], [8000, 2, 8, 84], [10400, endX, 4, 92], [12000, endX, 4, 96]]);
    c.setUnit(7, [[0, 10, 0, 100], [4500, 10, 0, 88], [8000, 10, 8, 84], [10400, endX, 10, 92], [12000, endX, 10, 96]]);
    c.setUnit(8, [[0, 2, 8, 100], [4500, 2, 8, 88], [8000, 2, 0, 84], [10400, endX, -10, 92], [12000, endX, -10, 96]]);
    // 其余 8 人留在亮区安全位（x >= 0，且距 4 个 6 码点名圈 >= 7.5 码，绝不被炸进暗蚀吃 -2%/s 阑珊暮光！）
    c.placeGroup([
      [1, 6, -10], [2, 12, -10], [3, 18, -6], [4, 18, 2],
      [9, 18, 10], [10, 12, 16], [11, 4, 17], [12, -2, -12],
    ]);
    casts.push([S + 600, S + 4500, 1321568, -1, 0, '', '阿扎达斯的回响']);
    for (const uid of [5, 6, 7, 8]) {
      demoZones.push({ a: S + 800, b: S + 4500, uid, r: 6.0, kind: 'arcane', color: 0x38bdf8 });
      demoZones.push({ a: S + 8200, b: S + 11800, uid, r: 3.0, kind: 'soak', color: 0x34d399, fill: false });
    }
    // 4 条封锁之网（4.5..8.2s 由红交叉变蓝解开）
    demoLines.push({ a: S + 4500, b: S + 8200, p0: { uid: 5 }, p1: { uid: 6 }, color: 0xf59e0b, width: 0.36 });
    demoLines.push({ a: S + 4500, b: S + 8200, p0: { uid: 7 }, p1: { uid: 8 }, color: 0xf59e0b, width: 0.36 });
    demoLines.push({ a: S + 4500, b: S + 8200, p0: { uid: 5 }, p1: { uid: 8 }, color: 0x38bdf8, width: 0.30 });
    demoLines.push({ a: S + 4500, b: S + 8200, p0: { uid: 6 }, p1: { uid: 7 }, color: 0x38bdf8, width: 0.30 });

    notes.push([S + 600, S + 4800, '封锁：6 秒炸 6 码带击退 · 勿把无授权队友炸进暗蚀！', '无授权踩暗蚀每秒 -2% 最大生命（阑珊暮光），解网拿 75 秒 80% 减伤', 0x38bdf8]);
    notes.push([S + 4800, S + 11600, '拉直解交叉网获「未授权访问」→ 必须立刻主动进暗蚀！', '拿到未授权访问若赖在亮区，会吃「净化协议」每秒叠加高额奥伤', 0x34d399]);
    labels3d.push({ a: S + 4600, b: S + 8200, pos: { x: 6, z: 4 }, text: '扯直解开交叉网（50%减速渐强）', color: '#fbbf24' });
    labels3d.push({ a: S + 8400, b: S + 11600, uid: 5, text: '已拿授权 · 必进暗蚀防净化协议！', color: '#34d399' });
  }

  // ── 2. H[1] 黑暗之蚀（守卫离 Boss 防 95% 投射装甲 + 控共鸣 0..100 + 50% 血破 30% 消解护盾） ─
  else if (kind === 'eclipse_guard') {
    addWestEclipse(-8);
    c.setUnit(0, [[0, 16, -6, 88], [12000, 16, -6, 85]]);
    // 守卫从 (4, 4) 拉离 Boss >= 18 码（断掉 95% 投射装甲蓝线），3..6.5s 副坦 #2 干脆拉进西暗蚀 (-14, 4) 降共鸣（触发 1 次虚空震颤紫波），6.5..9.5s 50% 血撑起消解护盾被集火打碎！
    demoProps.push({ a: S, b: S + 3200, x: 4, z: 4, xEnd: -14, zEnd: 4, r: 2.0, kind: 'wraith', color: 0xf59e0b });
    demoProps.push({ a: S + 3200, b: S + 11800, x: -14, z: 4, r: 2.0, kind: 'wraith', color: 0xf59e0b });
    demoLines.push({ a: S, b: S + 2200, p0: { x: 16, z: -6 }, p1: { x: 4, z: 4 }, color: 0x38bdf8, width: 0.45 });
    demoWaves.push({ a: S + 2400, b: S + 3600, x: -8, z: 4, r0: 2, r1: 28, color: 0xa855f7 });
    demoProps.push({ a: S + 6200, b: S + 9600, x: -14, z: 4, r: 4.5, kind: 'dome', color: 0x34d399, shatteredAt: S + 9600 });

    c.setUnit(2, [[0, 0, 4, 100], [3200, -18, 4, 90], [12000, -18, 4, 86]]);
    c.placeGroup([
      [1, 16, 1], [3, -10, 8], [4, -10, 0], [5, -6, 12], [6, 2, 12],
      [7, 10, 10], [8, 12, -14], [9, 20, -12], [10, 4, -10], [11, 2, 6], [12, 8, 2],
    ]);
    notes.push([S + 600, S + 6000, '守卫离 Boss 防 95% 投射装甲 · 进出暗蚀控共鸣（0..100）！', '暗蚀外满 100 共鸣永久 +500% 伤；暗蚀内归 0 炸腐蚀过载 60s DoT', 0xf59e0b]);
    notes.push([S + 6000, S + 11600, '守卫 50% 血撑起 30%「消解护盾」· 留爆发秒破防叠中和吸收！', '注意构造体或玩家穿暗蚀边缘会触发全团虚空震颤，避免反复横跳', 0x34d399]);
    labels3d.push({ a: S + 600, b: S + 3000, pos: { x: 10, z: -1 }, text: '拉开断 95% 投射装甲！', color: '#38bdf8' });
    labels3d.push({ a: S + 6200, b: S + 9800, pos: { x: -14, z: 4 }, text: '50%血消解护盾 · 爆发秒破！', color: '#34d399' });
  }

  // ── 3. H[2] 禁锢与抑制装置（99% 防御矩阵 → 换断禁锢守 5s 免断 + 躲灭绝光线 → 进暗蚀能源故障） ─
  else if (kind === 'bind_suppressor') {
    addWestEclipse(-10);
    c.setUnit(0, [[0, 10, -8, 79], [12000, 10, -8, 75]]);
    // 抑制装置位于 (-12, -6) 初始带 99% 防御矩阵蓝罩 -> 8.5s 暗蚀推进淹没装置触发能源故障熄灭护盾，仅读可断泰坦弹幕！
    demoProps.push({ a: S, b: S + 11800, x: -12, z: -6, r: 1.6, kind: 'matrix', color: 0x38bdf8 });
    demoProps.push({ a: S, b: S + 8500, x: -12, z: -6, r: 4.0, kind: 'dome', color: 0x38bdf8, shatteredAt: S + 8500 });
    // 0..3.5s 禁锢绑 #3 -> 3.5s #4 打断转移束缚并给装置 5s 免断 -> 5.0..8.4s 灭绝光线沿东南通道 (-12,-6)->(16,18) 扫出，全团 12 人避让 >= 5 码！
    demoLines.push({ a: S + 400, b: S + 3500, p0: { x: -12, z: -6 }, p1: { uid: 3 }, color: 0xef4444, width: 0.36 });
    demoLines.push({ a: S + 3500, b: S + 8500, p0: { x: -12, z: -6 }, p1: { uid: 4 }, color: 0xf59e0b, width: 0.36 });
    demoBeams.push({ a: S + 4600, lockAt: S + 5600, fireStart: S + 6000, fireEnd: S + 8500, x0: -12, z0: -6, x1: 16, z1: 18, width: 1.1, color: 0xef4444, warnColor: 0xfbbf24 });
    // 8.5s 暗蚀推进覆盖 (-12,-6) 触发能源故障！
    demoZones.push({ a: S + 8500, b: S + 11900, x: -12, z: -6, r: 8.5, kind: 'eclipse', color: 0x581c87 });

    c.setUnit(3, [[0, -6, -4, 100], [3500, -6, -4, 88], [5200, -14, 10, 92], [12000, -14, 10, 96]]);
    c.setUnit(4, [[0, -6, -12, 100], [3500, -8, -10, 100], [5200, -2, -14, 92], [12000, -2, -14, 96]]);
    // 授权远程 #5 在 8.5s 进暗蚀盯断泰坦弹幕
    c.setUnit(5, [[0, -16, 4, 100], [8500, -16, 2, 94], [12000, -16, 2, 92]]);
    c.placeGroup([
      [1, 10, -2], [2, 16, -6], [6, 16, -14], [7, 18, 2],
      [8, 20, -4], [9, 6, -16], [10, -8, 16], [11, 14, -10], [12, 2, -18],
    ]);
    notes.push([S + 600, S + 6000, '抑制装置暗蚀外 99% 减伤+免位移 · 换人打断禁锢（5秒免断）！', '打断会将禁锢转移给打断者并触发 5 秒免断，切忌抢断', 0x38bdf8]);
    notes.push([S + 6000, S + 11600, '侧移躲致命灭绝光线 · 等暗蚀淹没触发「能源故障」！', '进暗蚀后光线与禁锢停摆，仅剩可打断泰坦弹幕（授权位盯断）', 0x34d399]);
    labels3d.push({ a: S + 3400, b: S + 8400, uid: 4, text: '近04 换断接禁锢（装置5s免断）', color: '#fbbf24' });
    labels3d.push({ a: S + 6000, b: S + 8600, pos: { x: 4, z: 8 }, text: '致命灭绝光线 · 全员侧移避开', color: '#ef4444' });
    labels3d.push({ a: S + 8600, b: S + 11600, pos: { x: -12, z: -6 }, text: '能源故障！仅剩可断泰坦弹幕', color: '#34d399' });
  }

  // ── 4. H[3] 回荡猛击 + 熔铸之击（守卫双砸瞬抬 + Boss 10 码熔铸击退/60% 减速复制电路/2 全息守护者） ─
  else if (kind === 'slam_forge') {
    addWestEclipse(-14);
    c.setUnit(0, [[0, 12, -4, 77], [12000, 12, -4, 73]]);
    // 左侧守卫 (-8, 4) 于 2.5s / 5.2s 连续两次「回荡猛击」全团奥伤波（期间无人跨暗蚀边！）
    demoProps.push({ a: S, b: S + 11800, x: -8, z: 4, r: 1.9, kind: 'wraith', color: 0xf59e0b });
    demoWaves.push({ a: S + 2500, b: S + 3600, x: -8, z: 4, r0: 2, r1: 30, color: 0xfbbf24 });
    demoWaves.push({ a: S + 5200, b: S + 6300, x: -8, z: 4, r0: 2, r1: 30, color: 0xfbbf24 });
    // 6.5s Boss (12,-4) 朝主坦 #1 (12, 4) 砸 10 码「熔铸之击」击退并铺开蓝色复制电路 (12,4)->(12,20) 刷出 2 名全息守护者！
    demoZones.push({ a: S + 4800, b: S + 6600, x: 12, z: 4, r: 10.0, kind: 'arcane', color: 0x38bdf8 });
    demoLines.push({ a: S + 6600, b: S + 11600, p0: { x: 12, z: 4 }, p1: { x: 12, z: 20 }, color: 0x38bdf8, width: 0.72 });
    demoProps.push({ a: S + 7600, b: S + 11800, x: 12, z: 10, r: 1.4, kind: 'wraith', color: 0x60d5ff });
    demoProps.push({ a: S + 7600, b: S + 11800, x: 12, z: 18, r: 1.4, kind: 'wraith', color: 0x60d5ff });

    c.setUnit(1, [[0, 12, 4, 100], [6500, 12, 4, 62], [7500, 22, 4, 78], [12000, 18, -4, 92]]);
    // 其余 11 人距熔铸落点 (12,4) >= 12 码且不在复制电路带内！
    c.placeGroup([
      [2, -8, -2], [3, -4, 4], [4, -4, 8], [5, -2, -10], [6, 4, -14],
      [7, 16, -16], [8, 24, -10], [9, -2, 16], [10, -8, 16], [11, 0, 10], [12, 2, -6],
    ]);
    notes.push([S + 600, S + 5800, '回荡猛击：守卫连续砸地两次 · 两次间瞬抬且严禁穿暗蚀边！', '穿暗蚀边触发虚空震颤叠双重砸地极易秒团', 0xfbbf24]);
    notes.push([S + 5800, S + 11600, '同步防 Boss「熔铸之击」（10码击退+复制电路+2全息守护者）', '躲 60% 减速电路与守护者旋风/2s 昏迷壁垒，恒星之力高层换坦', 0x38bdf8]);
    labels3d.push({ a: S + 2200, b: S + 5800, pos: { x: -8, z: 4 }, text: '回荡猛击双砸 · 间歇瞬抬勿穿边', color: '#fbbf24' });
    labels3d.push({ a: S + 6600, b: S + 11400, pos: { x: 12, z: 14 }, text: '复制电路(60%减速)→出2全息守护者', color: '#38bdf8' });
  }

  // ── 5. M[0] 暗影之握 & M[1] 暗黑系索（史诗全团 >=6.5 码蜂窝分散 + 蓝金/紫黑双网清晰分流！） ─
  else if (kind === 'shadow_grasp_m' || kind === 'dark_tether_m') {
    addWestEclipse(-12);
    c.setUnit(0, [[0, 6, -12, 95], [12000, 6, -12, 91]]);
    if (kind === 'shadow_grasp_m') {
      // 12 人全在亮区 (x >= -6) 蜂窝分散，任意两人 >= 7.5 码 (> 6.5 码)！#5..#8 蓝金封锁，其余 8 人暗紫暗影之握
      const honey = [
        [1, 0, -14], [2, 12, -14], [3, -4, -4], [4, 6, -4],
        [5, 16, -4], [6, -4, 6], [7, 6, 6], [8, 16, 6],
        [9, -4, 16], [10, 6, 16], [11, 16, 16], [12, 26, 6],
      ];
      honey.forEach(([uid, hx, hz]) => {
        c.setUnit(uid, [[0, hx * 0.7, hz * 0.7, 100], [2400, hx, hz, 100], [6000, hx, hz, 84], [12000, hx, hz, 94]]);
        const isLock = uid >= 5 && uid <= 8;
        demoZones.push({ a: S + 1200, b: S + 6000, uid, r: 6.0, kind: isLock ? 'arcane' : 'void', color: isLock ? 0x38bdf8 : 0xa855f7 });
      });
      notes.push([S + 600, S + 6200, '史诗全员必点名：蓝金「封锁（6码击退）」+ 其余全员「暗影之握」！', '12 人立刻在亮区展开 >=6 码蜂窝分散，严防互炸或把队友炸进暗蚀', 0xa855f7]);
      notes.push([S + 6200, S + 11600, '6 秒安全引爆零叠炸 · 随后蓝金/紫黑各自成网迅速解线！', '未获授权者绝不能踩进西侧暗蚀（每秒 -2% 最大生命）', 0x34d399]);
      labels3d.push({ a: S + 1600, b: S + 6000, pos: { x: 6, z: 6 }, text: '全团 12 人 >=6.5 码亮区蜂窝分散', color: '#38bdf8' });
    } else {
      // M[1] 双网清晰分流（总共 8 条线 <= beamPool 12！）：
      // 北侧 4 人 (#5..#8) 解蓝金封锁之网 -> 6.5s 解开拿授权 -> 立刻进西暗蚀 (x=-16) 防净化协议！
      // 南侧 4 人 (#3,#4,#9,#10) 解紫黑暗黑系索 -> 6.5s 解开无授权 -> 坚决留东亮区 (x=+10) 防 -2%/s 阑珊暮光！
      c.setUnit(5, [[0, 2, -6, 100], [6400, 10, -6, 86], [9600, -16, -8, 92], [12000, -16, -8, 96]]);
      c.setUnit(6, [[0, 10, 0, 100], [6400, 2, 0, 86], [9600, -16, -2, 92], [12000, -16, -2, 96]]);
      c.setUnit(7, [[0, 10, -6, 100], [6400, 10, 0, 86], [9600, -16, 4, 92], [12000, -16, 4, 96]]);
      c.setUnit(8, [[0, 2, 0, 100], [6400, 2, -6, 86], [9600, -16, 10, 92], [12000, -16, 10, 96]]);
      c.setUnit(3, [[0, 2, 8, 100], [6400, 10, 8, 86], [9600, 10, 8, 94], [12000, 10, 8, 96]]);
      c.setUnit(4, [[0, 10, 15, 100], [6400, 2, 15, 86], [9600, 4, 15, 94], [12000, 4, 15, 96]]);
      c.setUnit(9, [[0, 10, 8, 100], [6400, 10, 15, 86], [9600, 14, 15, 94], [12000, 14, 15, 96]]);
      c.setUnit(10, [[0, 2, 15, 100], [6400, 2, 8, 86], [9600, 6, 8, 94], [12000, 6, 8, 96]]);
      c.placeGroup([[1, 6, -12], [2, 14, -12], [11, 18, 4], [12, 18, 12]]);
      // 蓝金 4 边 + 紫黑 4 边 = 8 边
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 5 }, p1: { uid: 6 }, color: 0x38bdf8, width: 0.36 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 7 }, p1: { uid: 8 }, color: 0x38bdf8, width: 0.36 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 5 }, p1: { uid: 8 }, color: 0x60d5ff, width: 0.26 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 6 }, p1: { uid: 7 }, color: 0x60d5ff, width: 0.26 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 3 }, p1: { uid: 4 }, color: 0xa855f7, width: 0.36 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 9 }, p1: { uid: 10 }, color: 0xa855f7, width: 0.36 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 3 }, p1: { uid: 10 }, color: 0xd946ef, width: 0.26 });
      demoLines.push({ a: S + 600, b: S + 6500, p0: { uid: 4 }, p1: { uid: 9 }, color: 0xd946ef, width: 0.26 });

      notes.push([S + 600, S + 6600, '史诗双网分流铁律：蓝金封锁之网 + 紫黑暗黑系索同步扯直！', '两网均 50% 减速渐强，越拖越痛必须第一时间解开', 0x38bdf8]);
      notes.push([S + 6600, S + 11600, '蓝金解网拿授权 → 必进暗蚀！紫黑解网无授权 → 必留亮区！', '授权留亮区吃净化协议叠伤；无授权进暗蚀吃 -2%/s 阑珊暮光', 0x34d399]);
      labels3d.push({ a: S + 6600, b: S + 11400, uid: 5, text: '蓝金拿授权 → 速进西暗蚀！', color: '#34d399' });
      labels3d.push({ a: S + 6600, b: S + 11400, uid: 3, text: '紫黑无授权 → 留亮区禁进暗蚀！', color: '#fbbf24' });
    }
  }

  // ── 6. M[2] 史诗封锁 + 淬炼火花 ↔ 日食火花（暗蚀内外 4 码乒乓接球！） ─────────
  else if (kind === 'lockdown_spark_m') {
    addWestEclipse(-6);
    c.setUnit(0, [[0, 6, -10, 66], [12000, 6, -10, 62]]);
    // 0..4.5s 缩圈下安全封锁，5.0s Boss 抛金色「淬炼火花」飞入西暗蚀 (-16, 6) 4 码绿圈，授权远程 #5 稳稳接住 @7.2s -> 弹射紫球「日食火花」飞回东亮区 (+12, 6) 4 码绿圈，亮区远程 #9 精准接住 @10.4s！
    demoOrbs.push({ a: S + 4600, b: S + 7200, x0: 6, z0: -10, x1: -16, z1: 6, y0: 2.0, y1: 1.0, arcH: 10, r: 1.25, color: 0xfbbf24, style: 'solar' });
    demoZones.push({ a: S + 4400, b: S + 7400, x: -16, z: 6, r: 4.0, kind: 'soak', color: 0xfbbf24 });
    demoOrbs.push({ a: S + 7200, b: S + 10400, x0: -16, z0: 6, x1: 12, z1: 6, y0: 1.5, y1: 1.0, arcH: 10, r: 1.25, color: 0xa855f7, style: 'void' });
    demoZones.push({ a: S + 7200, b: S + 10600, x: 12, z: 6, r: 4.0, kind: 'soak', color: 0xc084fc });
    // 75% 减速复制电路（北侧避开全团）
    demoLines.push({ a: S + 4200, b: S + 9600, p0: { x: 6, z: -10 }, p1: { x: 24, z: -16 }, color: 0x38bdf8, width: 0.65 });

    c.setUnit(5, [[0, -14, 0, 100], [5600, -16, 6, 100], [7400, -16, 6, 80], [12000, -16, 6, 94]]);
    c.setUnit(9, [[0, 14, 14, 100], [8400, 12, 6, 100], [10600, 12, 6, 80], [12000, 12, 6, 94]]);
    c.placeGroup([
      [1, 6, -3], [2, 12, -3], [3, 2, -6], [4, 10, -6],
      [6, -14, -10], [7, 2, 14], [8, 20, 14], [10, 18, -4], [11, 2, 4], [12, 8, 16],
    ]);
    notes.push([S + 600, S + 6800, '史诗熔铸之击（75% 减速电路）额外抛「淬炼火花」入暗蚀！', '由暗蚀内有授权队员稳接 4 码落点，漏接全团吃高额奥伤', 0xfbbf24]);
    notes.push([S + 6800, S + 11600, '弹射化作「日食火花」飞回亮区 → 亮区队员接住防全团治疗吸收！', '暗蚀内外 4 码乒乓接球绝不漏接，同步控好守卫共鸣与 50% 盾', 0xc084fc]);
    labels3d.push({ a: S + 4400, b: S + 7600, uid: 5, text: '授权位接暗蚀「淬炼火花」(4码)', color: '#fbbf24' });
    labels3d.push({ a: S + 7400, b: S + 11200, uid: 9, text: '亮区位接弹射「日食火花」(4码)', color: '#c084fc' });
  }

  // ── 7. M[3] 腐蚀过载 + 史诗全面封锁/日食晶格（清守卫防归0 → 解晶格才刷恶毒上传） ─
  else if (kind === 'overload_lattice_m') {
    c.setUnit(0, [[0, 0, -2, 54], [2800, 0, -2, 54], [12000, 0, -2, 54]]);
    // 0..2.8s 西北守卫警示不让共鸣归 0 -> 3.0..8.0s 暗蚀漫中触发「全面封锁 · 日食晶格」（6 人 6 条交叉线 <= 12）-> 8.0s 解开后恶毒上传 3 处 6 码落点才降临！
    demoProps.push({ a: S, b: S + 2800, x: -14, z: -10, r: 1.8, kind: 'wraith', color: 0xf59e0b, shatteredAt: S + 2800 });
    const lPts = [
      [5, -8, -6, 8, -6], [6, 8, 6, -8, 6], [7, 8, -6, 8, 6],
      [8, -8, 6, -8, -6], [9, -14, 0, -14, 0], [10, 14, 0, 14, 0],
    ];
    lPts.forEach(([uid, x0, z0, x1, z1]) => {
      c.setUnit(uid, [[0, x0, z0, 100], [3000, x0, z0, 92], [7800, x1, z1, 86], [12000, x1, z1, 94]]);
    });
    c.placeGroup([[1, 0, -14], [2, 6, -14], [3, -6, -14], [4, 0, 14], [11, -10, 16], [12, 10, 16]]);
    demoLines.push({ a: S + 3000, b: S + 8000, p0: { uid: 5 }, p1: { uid: 6 }, color: 0x38bdf8, width: 0.34 });
    demoLines.push({ a: S + 3000, b: S + 8000, p0: { uid: 7 }, p1: { uid: 8 }, color: 0xa855f7, width: 0.34 });
    demoLines.push({ a: S + 3000, b: S + 8000, p0: { uid: 5 }, p1: { uid: 8 }, color: 0x38bdf8, width: 0.26 });
    demoLines.push({ a: S + 3000, b: S + 8000, p0: { uid: 6 }, p1: { uid: 7 }, color: 0xa855f7, width: 0.26 });
    // 8.5s 解完晶格后，3 处恶毒上传管理者落地（均距全部 12 人 >= 7 码！）
    for (const [ux, uz] of [[-24, -14], [24, -14], [0, 24]]) {
      demoZones.push({ a: S + 8400, b: S + 10400, x: ux, z: uz, r: 6.0, kind: 'danger', color: 0xd946ef });
      demoProps.push({ a: S + 10400, b: S + 11900, x: ux, z: uz, r: 1.6, kind: 'wraith', color: 0xa855f7 });
    }
    notes.push([S + 600, S + 4400, '暗蚀漫中前必清守卫防共鸣归 0 炸「腐蚀过载（60s DoT）」！', '漫中瞬间先触发史诗「全面封锁 · 日食晶格」（50% 减速交叉网）', 0xf59e0b]);
    notes.push([S + 4400, S + 11600, '全团速解日食晶格交叉线 → 恶毒上传才会降下管理者！', '晶格解开立刻躲开 6 码落地，开启转阶段清管理者运组件', 0x34d399]);
    labels3d.push({ a: S + 3200, b: S + 8000, pos: { x: 0, z: 0 }, text: '史诗日食晶格 · 解完交叉才出管理者', color: '#c084fc' });
  }

  // ── 8. 转阶段：转储 / 黑暗闪电 / 反应堆护盾 / 主机组件（H[5] + M[4..7]） ───────
  else if (kind === 'dump_h' || kind === 'dump_m' || kind === 'lightning_m' || kind === 'reactor_shield_m' || kind === 'component_m') {
    // 中央世界之核主机 (0, -2) 每 4s 爆发失控熔毁波
    c.setUnit(0, [[0, 0, -2, 52], [12000, 0, -2, 52]]);
    demoProps.push({ a: S, b: S + 11900, x: 0, z: -2, r: 2.2, kind: 'matrix', color: 0xfbbf24 });
    demoWaves.push({ a: S + 2000, b: S + 3400, x: 0, z: -2, r0: 2, r1: 30, color: 0xa855f7 });
    demoWaves.push({ a: S + 6000, b: S + 7400, x: 0, z: -2, r0: 2, r1: 30, color: 0xa855f7 });

    if (kind === 'dump_h' || kind === 'dump_m') {
      // 3 名腐化管理者向中央主机连紫线「转储 (+5%叠伤)」-> 4.8s 击杀左右两只抛出 4 码奥伤+组件（史诗组件裹蓝色反应堆护盾禁碰！）
      demoProps.push({ a: S, b: S + 4800, x: -16, z: 4, r: 1.6, kind: 'wraith', color: 0xa855f7, shatteredAt: S + 4800 });
      demoProps.push({ a: S, b: S + 4800, x: 16, z: 4, r: 1.6, kind: 'wraith', color: 0xa855f7, shatteredAt: S + 4800 });
      demoProps.push({ a: S, b: S + 11600, x: 0, z: 18, r: 1.6, kind: 'wraith', color: 0xa855f7 });
      demoLines.push({ a: S + 400, b: S + 4800, p0: { x: -16, z: 4 }, p1: { x: 0, z: -2 }, color: 0xd946ef, width: 0.36 });
      demoLines.push({ a: S + 400, b: S + 4800, p0: { x: 16, z: 4 }, p1: { x: 0, z: -2 }, color: 0xd946ef, width: 0.36 });
      demoLines.push({ a: S + 400, b: S + 11400, p0: { x: 0, z: 18 }, p1: { x: 0, z: -2 }, color: 0xd946ef, width: 0.36 });
      // 抛出 4 码奥伤 + 落地金色组件
      demoZones.push({ a: S + 4800, b: S + 6200, x: -16, z: 4, r: 4.0, kind: 'arcane', color: 0x38bdf8 });
      demoProps.push({ a: S + 5000, b: S + 11800, x: -16, z: 4, r: 1.2, kind: 'star', color: 0xfbbf24 });
      if (isMythic) {
        demoProps.push({ a: S + 5000, b: S + 11800, x: -16, z: 4, r: 3.5, kind: 'dome', color: 0x38bdf8 });
        labels3d.push({ a: S + 5200, b: S + 11400, pos: { x: -16, z: 4 }, text: '带反应堆护盾 · 未破禁碰防击飞！', color: '#38bdf8' });
        c.placeStatic(3, -10, 12);
      } else {
        // 英雄无护盾：#3 避开 4 码抛出伤后 7.2s 拾取组件运回中央主机 (0,-2)！
        c.setUnit(3, [[0, -10, 10, 100], [6400, -10, 10, 100], [8200, -16, 4, 96], [11200, 0, -2, 96], [12000, 0, -2, 98]]);
        labels3d.push({ a: S + 7600, b: S + 11400, uid: 3, text: '近03 拾取组件运回中央主机', color: '#34d399' });
      }
      c.placeGroup([
        [1, -4, 14], [2, 4, 14], [4, 10, 10], [5, -10, -12], [6, 10, -12],
        [7, -22, 12], [8, 22, 12], [9, 0, -16], [10, 14, -4], [11, -8, -4], [12, 8, -4],
      ]);
      notes.push([S + 600, S + 5400, '主机每 4 秒「失控熔毁」· 速杀管理者中止 +5% 叠伤转储！', '注意转储不可脚踢打断，唯有击杀管理者中止并逼出主机组件', 0xd946ef]);
      notes.push([S + 5400, S + 11600, isMythic ? '史诗组件裹「反应堆护盾」（强碰击飞），须引黑暗闪电破盾！' : '避 4 码抛出奥伤 + 6 码黑暗闪电，专人把组件运回中央主机', '组件归还达标即中止熔毁并触发核心释能转入二阶段', 0x34d399]);
    } else if (kind === 'lightning_m' || kind === 'reactor_shield_m') {
      // M[5] 黑暗闪电破双盾 / M[6] 反应堆护盾超近景三步（未破禁碰 → 引电汽化 → 6 码外候命秒捡）
      const isSingle = kind === 'reactor_shield_m';
      const comps = isSingle ? [[0, 6]] : [[-14, 4], [14, 4]];
      comps.forEach(([cx, cz]) => {
        demoProps.push({ a: S, b: S + 11800, x: cx, z: cz, r: 1.25, kind: 'star', color: 0xfbbf24 });
        demoProps.push({ a: S, b: S + 7200, x: cx, z: cz, r: 3.6, kind: 'dome', color: 0x38bdf8, shatteredAt: S + 7200 });
        demoBeams.push({ a: S + 6800, fireStart: S + 7000, fireEnd: S + 7800, x0: 0, z0: -2, x1: cx, z1: cz, width: 0.9, color: 0xc084fc });
      });
      if (isSingle) {
        // #5 引电手压 (0, 6) 破盾 @7.2s；搬运手 #3 在 6 码外 (-8, 12) 候命防炸，破盾瞬间 7.6s 冲入 (0,6) 秒捡起跑！
        c.setUnit(5, [[0, 12, 12, 100], [5600, 2, 6, 100], [7400, 2, 6, 78], [9400, 12, 12, 90], [12000, 12, 12, 96]]);
        c.setUnit(3, [[0, -8, 12, 100], [7200, -8, 12, 100], [9200, 0, 6, 96], [11600, 0, 0, 96], [12000, 0, 0, 98]]);
        demoZones.push({ a: S + 2400, b: S + 7200, uid: 5, r: 6.0, kind: 'danger', color: 0xc084fc });
        c.placeGroup([[1, -14, -8], [2, 14, -8], [4, 16, 4], [6, -16, 4], [7, -14, 18], [8, 14, 18], [9, 0, 20], [10, 0, -16], [11, -8, -14], [12, 8, -14]]);
        labels3d.push({ a: S + 2400, b: S + 7200, uid: 5, text: '引电手带 6 码闪电精准压护盾！', color: '#c084fc' });
        labels3d.push({ a: S + 7400, b: S + 11400, uid: 3, text: '护盾汽化！6码外候命手秒捡组件', color: '#34d399' });
      } else {
        c.setUnit(5, [[0, -8, 12, 100], [5800, -12, 4, 100], [7400, -12, 4, 78], [12000, -10, 12, 94]]);
        c.setUnit(6, [[0, 8, 12, 100], [5800, 12, 4, 100], [7400, 12, 4, 78], [12000, 10, 12, 94]]);
        demoZones.push({ a: S + 2400, b: S + 7200, uid: 5, r: 6.0, kind: 'danger', color: 0xc084fc });
        demoZones.push({ a: S + 2400, b: S + 7200, uid: 6, r: 6.0, kind: 'danger', color: 0xc084fc });
        c.placeGroup([[1, -6, -14], [2, 6, -14], [3, -22, 14], [4, 22, 14], [7, 0, 18], [8, -2, -18], [9, -24, -6], [10, 24, -6], [11, -8, 18], [12, 8, 18]]);
        labels3d.push({ a: S + 2400, b: S + 7200, uid: 5, text: '远05 引 6 码黑暗闪电汽化护盾！', color: '#c084fc' });
      }
      notes.push([S + 600, S + 7000, '反应堆护盾会击退一切拾取者 · 唯有「黑暗闪电」能汽化！', '全团分散 6 码让路，被点名者立刻把 6 码圈压到带盾组件上', 0xc084fc]);
      notes.push([S + 7000, S + 11600, '闪电劈下瞬间护盾汽化 · 6 码外候命搬运手立刻秒捡起跑！', '切勿提前贴近组件防吃 6 码闪电或被护盾击飞', 0x34d399]);
    } else {
      // M[7] 主机组件运回 → 中止熔毁 → 核心释能击退！
      c.setUnit(3, [[0, -16, 8, 100], [8200, 0, -2, 96], [9600, -8, 4, 82], [12000, -8, 4, 94]]);
      c.setUnit(4, [[0, 16, 8, 100], [8200, 0, -2, 96], [9600, 8, 4, 82], [12000, 8, 4, 94]]);
      demoProps.push({ a: S, b: S + 8200, x: -16, z: 8, xEnd: 0, zEnd: -2, r: 1.1, kind: 'star', color: 0xfbbf24, shatteredAt: S + 8200 });
      demoProps.push({ a: S, b: S + 8200, x: 16, z: 8, xEnd: 0, zEnd: -2, r: 1.1, kind: 'star', color: 0xfbbf24, shatteredAt: S + 8200 });
      demoWaves.push({ a: S + 8600, b: S + 10600, x: 0, z: -2, r0: 2, r1: 38, color: 0xef4444 });
      const others = [[1, -4, -12], [2, 4, -12], [5, -12, -8], [6, 12, -8], [7, -14, 14], [8, 14, 14], [9, 0, 16], [10, 0, -16], [11, -6, 10], [12, 6, 10]];
      others.forEach(([uid, x, z]) => {
        const len = Math.max(1, Math.hypot(x, z + 2));
        c.setUnit(uid, [[0, x, z, 100], [8600, x, z, 96], [9800, x + (x / len) * 7, z + ((z + 2) / len) * 7, 80], [12000, x, z, 92]]);
      });
      notes.push([S + 600, S + 8200, '无盾主机组件火速运回中央主机 · 余众继续清管理者！', '归还达标瞬间立刻中止失控熔毁', 0xfbbf24]);
      notes.push([S + 8200, S + 11600, '存入最后组件触发「核心释能」全团暗伤+击退 → 提前抬满血！', '重组完成正式进入 P2 全蚀阶段', 0xef4444]);
      labels3d.push({ a: S + 1200, b: S + 8200, uid: 3, text: '搬运手速送组件归还中央主机', color: '#fbbf24' });
    }
  }

  // ── 9. P2 全蚀（核心释能重组 + 8 秒全蚀暗伤 + 阑珊暮光变永久） ───────────────
  else if (kind === 'totality_h' || kind === 'totality_m') {
    c.setUnit(0, [[0, 0, -8, 52], [12000, 0, -8, 48]]);
    demoProps.push({ a: S, b: S + 11800, x: 0, z: 4, r: 2.0, kind: 'matrix', color: 0xa855f7 });
    demoBeams.push({ a: S + 3200, fireStart: S + 3600, fireEnd: S + 11600, x0: 0, z0: -8, x1: 0, z1: 4, width: 1.25, color: 0xa855f7 });
    demoWaves.push({ a: S + 1400, b: S + 3000, x: 0, z: 4, r0: 2, r1: 36, color: 0xef4444 });
    demoWaves.push({ a: S + 5600, b: S + 7200, x: 0, z: -8, r0: 2, r1: 34, color: 0xa855f7 });
    demoWaves.push({ a: S + 8600, b: S + 10200, x: 0, z: -8, r0: 2, r1: 34, color: 0xa855f7 });
    // 主坦 #1 在正北 (0,-15) 接稳 Boss 朝北，其余 11 人全部撤在侧后方远离正面 >= 9 码！
    c.placeGroup([
      [1, 0, -15], [2, 10, -8], [3, -6, -2], [4, 6, -2],
      [5, -14, 6], [6, 14, 6], [7, -10, 12], [8, 10, 12], [9, -16, 14], [10, 16, 14], [11, -8, 8], [12, 8, 8],
    ]);
    if (isMythic) {
      demoZones.push({ a: S + 6800, b: S + 11800, x: -12, z: 10, r: 6.0, kind: 'soak', color: 0x34d399, fill: false });
      demoZones.push({ a: S + 6800, b: S + 11800, x: 12, z: 10, r: 6.0, kind: 'soak', color: 0x38bdf8, fill: false });
      labels3d.push({ a: S + 7000, b: S + 11600, pos: { x: -12, z: 10 }, text: '史诗坍缩 1/2 组预备站位', color: '#34d399' });
    }
    notes.push([S + 600, S + 5600, '组件归还触发核心释能击退 · 坦立刻接 Boss 朝外！', '进入 P2「全蚀」（8 秒每 2 秒全团暗伤），残留阑珊暮光变永久！', 0xa855f7]);
    notes.push([S + 5600, S + 11600, '治疗交大抬覆盖 8 秒全蚀与每 2 秒「世界之魂的低语」', isMythic ? '提前站好 P2 恒星坍缩 4 人轮换分摊组，严防暗影星座与闪电波' : '全团散开正面，迎接 P2 蚀变裁决、暗影星座与根除闪电波', 0x34d399]);
  }

  // ── 10. P2 蚀变裁决 / 暗影星座 + 指令：根除 / 史诗恒星坍缩 4 人轮换分摊 ───────
  else if (kind === 'verdict_h' || kind === 'verdict_end_h' || kind === 'verdict_m') {
    const isEnd = kind === 'verdict_end_h';
    c.setUnit(0, [[0, 0, -8, isEnd ? 8 : 46], [11600, 0, -8, isEnd ? 0 : 40], [12000, 0, -8, isEnd ? 0 : 40]]);
    // 主坦 #1 (0,-15) 吃 6 码「蚀变裁决」叠 40s +200%（3倍）虚无裂伤 -> 3.4s 副坦 #2 秒换嘲接正北，#1 撤出侧翼！其余 11 人全部 >= 8 码外！
    c.setUnit(1, [[0, 0, -15, 100], [2600, 0, -15, 62], [4600, -14, -14, 80], [12000, -14, -14, 94]]);
    c.setUnit(2, [[0, 12, -14, 100], [2600, 12, -14, 100], [4200, 0, -15, 96], [12000, 0, -15, 92]]);
    // 2 颗腐化物质从天缓降 (-12, 8) 与 (+12, 8)，#5/#6 站下方接球
    demoOrbs.push({ a: S + 3400, b: S + 8800, x0: -12, z0: 8, x1: -12, z1: 8, y0: 18, y1: 0.6, r: 1.35, color: 0xa855f7, style: 'void' });
    demoOrbs.push({ a: S + 3400, b: S + 8800, x0: 12, z0: 8, x1: 12, z1: 8, y0: 18, y1: 0.6, r: 1.35, color: 0xa855f7, style: 'void' });
    demoZones.push({ a: S + 3400, b: S + 8800, x: -12, z: 8, r: 5.0, kind: 'soak', color: 0x4df5a8 });
    demoZones.push({ a: S + 3400, b: S + 8800, x: 12, z: 8, r: 5.0, kind: 'soak', color: 0x4df5a8 });
    demoZones.push({ a: S + 1000, b: S + 3000, x: 0, z: -15, r: 6.0, kind: 'danger', color: 0xef4444 });
    // 南侧保留暗影星座连线 + 根除闪电波预告
    demoLines.push({ a: S + 4000, b: S + 11600, p0: { x: -18, z: 20 }, p1: { x: 18, z: 20 }, color: 0xd946ef, width: 0.55 });
    c.setUnit(5, [[0, -6, 6, 100], [6400, -12, 8, 92], [9000, -12, 8, 76], [12000, -10, 6, 94]]);
    c.setUnit(6, [[0, 6, 6, 100], [6400, 12, 8, 92], [9000, 12, 8, 76], [12000, 10, 6, 94]]);
    c.placeGroup([
      [3, -6, -1], [4, 6, -1], [7, -4, 6], [8, 4, 6],
      [9, 0, 12], [10, -16, -2], [11, -4, 2], [12, 4, 2],
    ]);
    notes.push([S + 600, S + 5600, '蚀变裁决：6 码砸坦叠 40 秒 +200%（3 倍）虚无裂伤 · 秒换嘲！', '非坦严禁靠近主坦 6 码，抛出的腐化物质由专人站下方引向自身', 0xef4444]);
    notes.push([S + 5600, S + 11600, '治疗优先刷穿「腐化治疗吸收」（盾未清再吃伤害提高 200% = 3 倍！）', '同步绕开南侧暗影星座（80% 减速）与指令：根除 6 秒昏迷闪电波', 0x34d399]);
    labels3d.push({ a: S + 2700, b: S + 8000, uid: 1, text: '+200%(3倍)虚无裂伤(40s) · 换坦！', color: '#ef4444' });
    labels3d.push({ a: S + 4200, b: S + 9200, uid: 5, text: '站下方接腐化 · 治疗先刷穿吸收盾', color: '#4df5a8' });
  } else if (kind === 'constellation_h') {
    // H[8] 黯淡宇宙 6s 放 6 码暗星排齐外缘 → 暗影星座（80% 减速致命）+ 指令：根除（6 秒昏迷闪电波）！
    c.setUnit(0, [[0, 0, -10, 30], [12000, 0, -10, 26]]);
    // 3 名点名者跑到南外缘三角 (-18, 16), (0, 22), (+18, 16) 放下暗星后迅速北撤，4.5s 三星连成暗影星座！
    c.setUnit(5, [[0, -10, 8, 100], [3600, -18, 16, 90], [6400, -12, 2, 96], [12000, -12, 2, 98]]);
    c.setUnit(6, [[0, 0, 10, 100], [3600, 0, 22, 90], [6400, 0, 4, 96], [12000, 0, 4, 98]]);
    c.setUnit(7, [[0, 10, 8, 100], [3600, 18, 16, 90], [6400, 12, 2, 96], [12000, 12, 2, 98]]);
    c.placeGroup([[1, -2, -15], [2, 4, -15], [3, -6, -4], [4, 6, -4], [8, -14, -6], [9, 14, -6], [10, 0, -2], [11, -6, 6], [12, 6, 6]]);
    for (const [sx, sz] of [[-18, 16], [0, 22], [18, 16]]) {
      demoZones.push({ a: S + 800, b: S + 4000, x: sx, z: sz, r: 6.0, kind: 'void', color: 0xa855f7 });
      demoProps.push({ a: S + 4000, b: S + 11800, x: sx, z: sz, r: 1.5, kind: 'star', color: 0xd946ef });
    }
    demoLines.push({ a: S + 4500, b: S + 11800, p0: { x: -18, z: 16 }, p1: { x: 0, z: 22 }, color: 0xd946ef, width: 0.58 });
    demoLines.push({ a: S + 4500, b: S + 11800, p0: { x: 0, z: 22 }, p1: { x: 18, z: 16 }, color: 0xd946ef, width: 0.58 });
    demoLines.push({ a: S + 4500, b: S + 11800, p0: { x: -18, z: 16 }, p1: { x: 18, z: 16 }, color: 0xd946ef, width: 0.58 });
    // 指令：根除闪电波从东向西穿行 z = +10 通道（全团全部在 z <= +6 安全穿行，零吃 6 秒昏迷！）
    demoOrbs.push({ a: S + 6400, b: S + 11200, x0: 28, z0: 10, x1: -28, z1: 10, y0: 1.5, y1: 1.5, r: 1.3, color: 0x38bdf8, style: 'solar' });
    demoLines.push({ a: S + 5800, b: S + 11200, p0: { x: 28, z: 10 }, p1: { x: -28, z: 10 }, color: 0x38bdf8, width: 0.36 });

    notes.push([S + 600, S + 5400, '黯淡宇宙：6 秒在脚下落 6 码暗星 → 排齐外缘控制连线！', '暗星连成「暗影星座」：每秒高额暗伤 + 80% 减速致命', 0xd946ef]);
    notes.push([S + 5400, S + 11600, '同步规避「指令：根除」闪电波（命中昏迷 6 秒）！', '一旦在星座连线旁被闪电波晕 6 秒必死，贴中场安全空隙输出', 0x38bdf8]);
    labels3d.push({ a: S + 4600, b: S + 11400, pos: { x: 0, z: 19 }, text: '暗影星座连线 · 80%减速致命！', color: '#e879f9' });
    labels3d.push({ a: S + 6400, b: S + 11200, pos: { x: 0, z: 10 }, text: '指令：根除闪电波（中即昏6s）', color: '#38bdf8' });
  } else {
    // M[10] 史诗恒星坍缩：落点 A (-10,8) @4.5s 由 1 组 4 人 (#3,#5,#7,#11) 接稳叠 15s +200% (3倍) 虚空回响撤离；
    // 落点 B (+10,8) @9.5s 换 2 组 4 人 (#4,#6,#8,#12) 严守 >=4 人 6 码分摊，1 组全撤至 x <= -12 绝不连分！
    c.setUnit(0, [[0, 0, -10, 14], [12000, 0, -10, 6]]);
    const g1 = [[3, -12, 6], [5, -8, 6], [7, -12, 10], [11, -8, 10]];
    const g2 = [[4, 8, 6], [6, 12, 6], [8, 8, 10], [12, 12, 10]];
    g1.forEach(([uid, x, z]) => {
      c.setUnit(uid, [[0, x * 0.5, z - 8, 100], [3600, x, z, 100], [4600, x, z, 72], [7200, x - 6, z - 6, 86], [12000, x - 6, z - 6, 94]]);
    });
    g2.forEach(([uid, x, z]) => {
      c.setUnit(uid, [[0, x * 0.5, z - 8, 100], [5600, x * 0.5, z - 6, 100], [8600, x, z, 100], [9600, x, z, 72], [12000, x, z, 90]]);
    });
    c.placeGroup([[1, -2, -16], [2, 4, -16], [9, -2, -2], [10, 2, -2]]);
    demoZones.push({ a: S + 800, b: S + 4600, x: -10, z: 8, r: 6.0, kind: 'soak', color: 0x34d399 });
    demoOrbs.push({ a: S + 2200, b: S + 4600, x0: -10, z0: 8, x1: -10, z1: 8, y0: 18, y1: 0.6, r: 1.4, color: 0xa855f7, style: 'void' });
    demoZones.push({ a: S + 5600, b: S + 9600, x: 10, z: 8, r: 6.0, kind: 'soak', color: 0x38bdf8 });
    demoOrbs.push({ a: S + 7200, b: S + 9600, x0: 10, z0: 8, x1: 10, z1: 8, y0: 18, y1: 0.6, r: 1.4, color: 0xa855f7, style: 'void' });

    notes.push([S + 600, S + 5200, '史诗恒星坍缩：每颗腐化物质落地须 >=4 人进 6 码分摊！', '少于 4 人全团吃满伤并全团叠 15 秒 +200%（3 倍）虚空回响！', 0x34d399]);
    notes.push([S + 5200, S + 11600, '1 组吃后带 15 秒 3 倍易伤撤出 · 2 组 4 人严格轮换接第 2 颗！', '治疗同步刷穿腐化治疗吸收，躲开暗影星座与根除闪电波斩杀', 0x38bdf8]);
    labels3d.push({ a: S + 1200, b: S + 4800, pos: { x: -10, z: 8 }, text: '1组 4人进6码分摊 → 叠15s 3倍易伤', color: '#34d399' });
    labels3d.push({ a: S + 5600, b: S + 10200, pos: { x: 10, z: 8 }, text: '2组 4人轮换接圈 · 1组严禁连分！', color: '#38bdf8' });
  }

  return c;
}

export function build2908DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 2908,
    name: '阿扎达斯的回响',
    isMythic,
    slotCount: isMythic ? 11 : 10,
    makeSlot,
    mapRadius: isMythic ? 60 : 66,
    book: {
      1321568: ['封锁', 0x38bdf8],
      1317303: ['黑暗之蚀', 0x7c3aed],
      1326841: ['禁锢', 0xef4444],
      1331541: ['回荡猛击', 0xfbbf24],
      1326117: ['转储', 0xd946ef],
      1325258: ['黑暗闪电', 0xc084fc],
      1324139: ['全蚀', 0xa855f7],
      1318047: ['蚀变裁决', 0xef4444],
      1330971: ['暗影星座', 0xd946ef],
      1336023: ['恒星坍缩', 0x34d399],
    },
  });
}

export function compute2908DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  // M[1] 双网分流：前半看南北双网，后半摇广角对比蓝金进暗蚀 vs 紫黑留亮区
  if (isMythic && slot === 1) {
    return { x: lerp(4, -2, f), y: 1.8, z: 4, yaw: 0, pitch: 0.84, dist: lerp(46, 56, f) };
  }
  // M[6] 反应堆护盾：超近景锁死组件护盾汽化与秒捡
  if (isMythic && slot === 6) {
    return { x: 0, y: 1.8, z: 6, yaw: 0, pitch: 0.72, dist: 38 };
  }
  // M[10] 恒星坍缩：前半跟 1 组 (-10,8)，后半摇向 2 组 (+10,8)
  if (isMythic && slot === 10) {
    return { x: lerp(-8, 8, f), y: 1.8, z: 8, yaw: 0, pitch: 0.78, dist: 44 };
  }
  return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.82, dist: 52 };
}
