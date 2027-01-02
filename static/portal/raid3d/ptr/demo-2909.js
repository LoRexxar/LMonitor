// 2909 萨拉塔斯「独立机制沙盘演示」编排模块（严格对齐暴雪 12.2.0.71601 官方地下城手册）：
// 英雄 18 章 + 史诗 21 章，100% 独立沙盘承接（r <= 36 兼容 map_r=44，零几何穿帮）：
// P1 心灵折磨（各自独立幻境 17.5s 避心灵撕裂近身直面梦魇；史诗同步险恶之形：坦独自连踩两发 5.5s 5.5码险恶之手 + DPS 20s 破险恶面具盾 + 奶刷无限期险恶披风）、
// 饥饿啃袭（魔法/全减伤压 100% 暗伤蓄力 + 离间低语异见者禁触背叛）、黑暗帝国之刃（结算蓄力 + 450治疗吸收 + 25s H+200%/M+500% 易伤毫秒换坦）、
// 坠落（双 8 码圈 6+6 均匀分摊压低 16s 粉碎流血 + 异见对角错位）、
// 史诗湮灭（Obliterate 2s 充能满 200% 最大生命：读完或打断都会射，越早断伤害越低 → 锁定瞬间立刻秒打断！）、
// 弹幕射击+虚假承诺（15s 持续暗伤 + 场边多投影射出多条直线罗网通道 H60%4s/M90%6s，假投影闪烁、横步躲实心直线通道）、
// 蜂拥（看至暗之眸门洞朝向整队平行横移避裂疤）、
// P2 视界之门（全团进双眸传送门，不留外场队！外场萨拉塔斯独自合一飞升，内场时空膨胀 +5% 急速连战三组六王追忆）、
// 第一组追忆（安苏雷克女王 + 加里维克斯 100% 血量互通：暴食之丝强拉/收缩毒环 + 散射罐分摊/吸收罐/延迟炸弹）、
// 深渊倾注与导能器（在安苏雷克吐沫暴食毒环内外放置成对双向传送门瞬移跨环；史诗开启 4s 后双门爆 8 码深渊回响，放完先撤 >8 码！）、
// 第二/三组追忆（萨拉达尔 Conquer 蓝圈破誓+两连劈换坦 & 迪门修斯移动重力井躲大吞噬 → 奥蕾莉亚终焉之箭拉断 & 鲁拉暗黑大天使远离+死亡安魂曲按序踩符文）、
// 转阶段永恒的终结（奥蕾莉亚至真之箭 + 图拉扬至真之刃碎眸重置全团大招）、暮光处决（阿拉托尔晕 25s 落锤复算 100% 总伤 + 躲 4 码雷霆 + 每 3.6s 清算）、
// P3 史诗天启（3.5s 6人分摊螺旋星系）、末日（H5s/M2s 单接陨石防空炸 + 落地喷射 30s 高速战后余波飞球躲球）、
// 圣光新月（满 100 能吞噬世界之魂触发至暗蚀刻 → 全团进通透屏障叠被鼓舞与解救充能 + 艾泽拉斯悲泣）、
// 解救（圣光柱轰开蚀变进军中轴缺口整队穿墙）、无尽之喉与永恒细丝（H17s/M18s 黑洞外缘走廊双组轮截防扩大加盾）、
// 星河披风（7码散开 + 10s 内光撞光/暗撞暗同色消星严禁光暗太阳熔合 + 史诗宇宙主义外轨切线绝不擦碰玩家）、
// 苍穹坠落与终局斩杀（6s每0.3s轨道激光+冲击波+120s H+200%/M+500%易伤换坦 + 撕裂宇宙 + 满能吞噬蚀刻循环叠被鼓舞斩杀）。
import { clamp, lerp, createSlotContext, finalizeBossDemoData } from './demo-helpers.js?v=3';

const H_KEYS = [
  'torment', 'ravenous_gnaw', 'blade_empire', 'plummet', 'barrage_promises', 'swarm',
  'horizon_gate', 'collective_mem', 'abyssal_infusion', 'void_conduit',
  'eternity_end', 'twilight_exec',
  'doom', 'light_crescent', 'deliverance', 'eternal_strands', 'cloak_stars', 'devour_worldsoul',
];
const M_KEYS = [
  'torment', 'sinister_cover', 'ravenous_gnaw', 'blade_empire', 'plummet', 'annihilate', 'barrage_promises', 'swarm',
  'horizon_gate', 'collective_mem', 'abyssal_infusion', 'void_conduit',
  'eternity_end', 'twilight_exec',
  'apocalypse', 'doom', 'light_crescent', 'deliverance', 'eternal_strands', 'cloak_stars', 'devour_worldsoul',
];

function makeSlot(slot, isMythic) {
  const c = createSlotContext(slot);
  const { S, casts, damage, marks, notes, labels3d, demoZones, demoBeams, demoOrbs, demoProps, demoWaves, demoLines } = c;
  const key = (isMythic ? M_KEYS : H_KEYS)[slot];

  if (key === 'torment') {
    c.setUnit(0, [[0, 0, -10, 96], [12000, 0, -10, 92]]);
    c.faceNearestProp = [S + 1400, S + 6200];
    // 各自独立幻境（队友无法跨幻境互助）：地面心灵撕裂裂隙带 + 近身直面梦魇脱身！
    demoLines.push({ a: S + 1200, b: S + 6600, p0: { x: -24, z: 12 }, p1: { x: 24, z: 12 }, color: 0xd946ef, width: 0.9 });
    for (const [nx, nz] of [[-12, 3], [12, 3], [-6, -2], [6, -2]]) {
      demoProps.push({ a: S + 1200, b: S + 6000, x: nx, z: nz, r: 1.35, kind: 'wraith', color: 0x9333ea, shatteredAt: S + 6000 });
    }
    // 幻境隔离圈提示（每组玩家处于各自私密幻境）
    demoZones.push({ a: S + 800, b: S + 6000, x: -12, z: 5, r: 5.2, kind: 'void', color: 0x7c3aed, fill: false });
    demoZones.push({ a: S + 800, b: S + 6000, x: 12, z: 5, r: 5.2, kind: 'void', color: 0x7c3aed, fill: false });
    if (isMythic) {
      // 史诗险恶之形：Boss 套 20s 险恶面具盾 + 坦克 #2 在独立幻境中独自连续踩稳两发 5.5s 5.5 码险恶之手蓝圈！
      demoProps.push({ a: S + 1600, b: S + 11600, x: 0, z: -10, r: 6.2, kind: 'dome', color: 0xa855f7 });
      demoZones.push({ a: S + 1600, b: S + 5600, x: 10, z: -4, r: 5.5, kind: 'soak', color: 0x38bdf8 });
      demoOrbs.push({ a: S + 3400, b: S + 5500, x0: 10, z0: -4, x1: 10, z1: -4, y0: 22, y1: 0.6, r: 1.25, style: 'meteor' });
      demoZones.push({ a: S + 6000, b: S + 10400, x: 16, z: 2, r: 5.5, kind: 'soak', color: 0x38bdf8 });
      demoOrbs.push({ a: S + 8000, b: S + 10300, x0: 16, z0: 2, x1: 16, z1: 2, y0: 22, y1: 0.6, r: 1.25, style: 'meteor' });
      c.setUnit(2, [[0, 6, -4, 100], [3200, 10, -4, 100], [5600, 10, -4, 86], [7800, 16, 2, 92], [10400, 16, 2, 82], [12000, 14, 0, 94]]);
      labels3d.push({ a: S + 1800, b: S + 11200, uid: 2, text: '坦独自连踩两发 5.5s 险恶之手！', color: '#38bdf8' });
    } else {
      c.placeStatic(2, 5, -4);
    }
    c.placeGroup([
      [1, -2, -4], [3, -6, 2], [4, 6, 2], [5, -12, 7], [6, 12, 7],
      [7, -18, 2], [8, 18, 2], [9, -14, -6], [10, 14, -6], [11, -4, 8], [12, 4, 8],
    ]);
    notes.push([S + 600, S + 6000, '满 100 能「心灵折磨」：全团拉入各自独立幻境，17.5s 避裂隙近身直面梦魇！', '独立幻境中队友无法互助，超时永久迷失即死', 0xa855f7]);
    notes.push([S + 6000, S + 11600, isMythic ? '史诗同步「险恶之形」：坦独自连踩两发 5.5s 蓝圈 + DPS 破面具盾 + 奶刷披风！' : '直面恐惧驱散梦魇立刻回归主场地恢复输出', isMythic ? '漏踩任意一发 5.5 码险恶之手立刻全团重创 666' : '全团脱身后警惕离间低语异见队友间距', 0x34d399]);
    labels3d.push({ a: S + 1400, b: S + 6000, pos: { x: -12, z: 3 }, text: '独立幻境 · 避裂隙近身直面梦魇！', color: '#e879f9' });
  } else if (key === 'sinister_cover') {
    c.setUnit(0, [[0, 0, -8, 92], [12000, 0, -8, 86]]);
    // 史诗险恶之形三联压：DPS 9.2s 打碎 20s 险恶面具盾 + 坦 #2 11s 内连踩两发 5.5s 5.5 码险恶之手蓝圈 + 奶 #11 绿线清险恶披风治疗吸收！
    demoProps.push({ a: S + 600, b: S + 9200, x: 0, z: -8, r: 6.5, kind: 'dome', color: 0x9333ea, shatteredAt: S + 9200 });
    demoWaves.push({ a: S + 9200, b: S + 10400, x: 0, z: -8, r0: 2, r1: 16, color: 0x34d399 });
    // 两轮连续 5.5s 险恶之手蓝圈（第 1 发 @5.2s，第 2 发 @9.8s）
    demoZones.push({ a: S + 1200, b: S + 5400, x: 12, z: -4, r: 5.5, kind: 'soak', color: 0x38bdf8 });
    demoOrbs.push({ a: S + 3200, b: S + 5300, x0: 12, z0: -4, x1: 12, z1: -4, y0: 22, y1: 0.6, r: 1.25, style: 'meteor' });
    demoZones.push({ a: S + 5600, b: S + 9800, x: 18, z: 4, r: 5.5, kind: 'soak', color: 0x38bdf8 });
    demoOrbs.push({ a: S + 7600, b: S + 9700, x0: 18, z0: 4, x1: 18, z1: 4, y0: 22, y1: 0.6, r: 1.25, style: 'meteor' });
    demoLines.push({ a: S + 1600, b: S + 9600, p0: { uid: 11 }, p1: { uid: 5 }, color: 0x34d399, width: 0.32 });
    c.setUnit(2, [[0, 8, -4, 100], [2800, 12, -4, 100], [5400, 12, -4, 84], [7400, 18, 4, 92], [9800, 18, 4, 82], [12000, 12, 2, 94]]);
    c.placeGroup([
      [1, -2, -2], [3, -6, -2], [4, 4, -2], [5, -14, 6], [6, -6, 10],
      [7, 4, 10], [8, 12, 10], [9, -16, -6], [10, -2, 14], [11, -8, 14], [12, 6, 14],
    ]);
    notes.push([S + 600, S + 5600, '史诗险恶之形：DPS 20s 破险恶面具盾 + 坦 11s 内连踩两发 5.5s 险恶之手！', '面具残盾到期全炸团，险恶之手空接一发即炸 666，幻境队友无法帮踩', 0xa855f7]);
    notes.push([S + 5600, S + 11600, '坦踩稳第一发再移第二发蓝圈 · 奶全力清穿无限期「险恶披风」吸收！', '9.2 秒面具盾爆碎零反伤，稳步进入魔刃与至暗之眸循环', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 9200, pos: { x: 0, z: -8 }, text: '险恶面具盾 · 20s内必须打碎！', color: '#e879f9' });
    labels3d.push({ a: S + 1400, b: S + 9800, uid: 2, text: '坦02 连踩两发 5.5码险恶之手！', color: '#38bdf8' });
  } else if (key === 'ravenous_gnaw') {
    c.setUnit(0, [[0, 0, -6, 90], [12000, 0, -6, 86]]);
    demoProps.push({ a: S + 800, b: S + 11600, x: 0, z: 2, r: 3.4, kind: 'dome', color: 0x38bdf8 });
    demoZones.push({ a: S + 1000, b: S + 11600, uid: 5, r: 3.2, kind: 'danger', color: 0xef4444, fill: false });
    demoZones.push({ a: S + 1000, b: S + 11600, uid: 6, r: 3.2, kind: 'arcane', color: 0x38bdf8, fill: false });
    demoLines.push({ a: S + 1200, b: S + 11400, p0: { uid: 5 }, p1: { uid: 6 }, color: 0xef4444, width: 0.24 });
    c.placeGroup([
      [1, 0, 2], [2, 8, 2], [3, -6, -12], [4, 6, -12],
      [5, -14, 12], [6, 14, 12], [7, -18, 2], [8, 18, 2],
      [9, 0, 18], [10, -8, 18], [11, 8, 18], [12, 0, -18],
    ]);
    notes.push([S + 600, S + 6000, '饥饿啃袭：未减免暗影伤害 100% 蓄入下一发「黑暗帝国之刃」！', '纯护甲压不住暗伤，坦克必须全程覆盖魔法减伤与全减伤', 0x38bdf8]);
    notes.push([S + 6000, S + 11600, 'P1 全程伴随「离间低语」：异见者一旦接触立刻致命「背叛」！', '近战与远程带异见标记时严格左右错开 >= 6.5 码绝不擦身', 0xef4444]);
    labels3d.push({ a: S + 1000, b: S + 11200, uid: 1, text: '坦01 开魔减/全减压低魔刃蓄力！', color: '#38bdf8' });
    labels3d.push({ a: S + 1400, b: S + 11200, uid: 5, text: '离间异见者 · 禁接触防致命背叛', color: '#ef4444' });
  } else if (key === 'blade_empire') {
    c.setUnit(0, [[0, 0, -6, 86], [12000, 0, -6, 82]]);
    c.setUnit(1, [[0, 0, 2, 100], [4000, 0, 2, 54], [6400, -14, 4, 72], [12000, -14, 4, 96]]);
    c.setUnit(2, [[0, 12, 2, 100], [4000, 12, 2, 100], [5400, 0, 2, 96], [12000, 0, 2, 92]]);
    c.placeGroup([
      [3, -6, -12], [4, 6, -12], [5, -14, 16], [6, 14, 16],
      [7, -18, -4], [8, 18, -4], [9, 0, 18], [10, 10, 12], [11, -8, 12], [12, 8, 10],
    ]);
    demoWaves.push({ a: S + 3800, b: S + 4800, x: 0, z: 2, r0: 1.5, r1: 8.0, color: 0xef4444 });
    demoZones.push({ a: S + 4000, b: S + 8600, uid: 1, r: 3.4, kind: 'danger', color: 0xd946ef });
    demoLines.push({ a: S + 4400, b: S + 8600, p0: { uid: 11 }, p1: { uid: 1 }, color: 0x34d399, width: 0.36 });
    const vuln = isMythic ? '+500%（6倍）' : '+200%（3倍）';
    notes.push([S + 600, S + 4800, `黑暗帝国之刃：结算蓄力 + 450 治疗吸收 + 25s ${vuln} 易伤！`, '带着易伤连吃下轮饥饿啃袭必倒坦，大刀命中副坦必须毫秒换嘲', 0xef4444]);
    notes.push([S + 4800, S + 11600, '坦 #02 秒换嘲接稳 · 治疗第一时间单刷穿透 450 治疗吸收盾！', '换坦撤出侧翼注意避开场中离间低语异见队友', 0x34d399]);
    labels3d.push({ a: S + 4000, b: S + 9200, uid: 1, text: `中吸收盾+25s ${vuln}易伤 · 撤出速刷穿！`, color: '#ef4444' });
    labels3d.push({ a: S + 4200, b: S + 11200, uid: 2, text: '坦02 立刻换嘲接稳首领', color: '#38bdf8' });
  } else if (key === 'plummet') {
    c.setUnit(0, [[0, 0, -14, 82], [12000, 0, -14, 78]]);
    // 左右双 8 码绿圈 (-14, 6) 与 (+14, 6) 严格 6+6 均匀分摊，圈内异见对角错位
    const left6 = [[1, -18, 4], [3, -10, 4], [5, -18, 9], [7, -10, 9], [9, -14, 2], [11, -14, 10]];
    const right6 = [[2, 18, 4], [4, 10, 4], [6, 18, 9], [8, 10, 9], [10, 14, 2], [12, 14, 10]];
    [...left6, ...right6].forEach(([uid, x, z]) => {
      c.setUnit(uid, [[0, x * 0.45, z - 8, 100], [4200, x, z, 100], [7600, x, z, 78], [12000, x, z, 94]]);
    });
    demoZones.push({ a: S + 1000, b: S + 7600, x: -14, z: 6, r: 8.0, kind: 'soak', color: 0x4df5a8 });
    demoZones.push({ a: S + 1000, b: S + 7600, x: 14, z: 6, r: 8.0, kind: 'soak', color: 0x4df5a8 });
    demoOrbs.push({ a: S + 5000, b: S + 7500, x0: -14, z0: 6, x1: -14, z1: 6, y0: 24, y1: 0.6, r: 1.8, color: 0xa855f7, style: 'void' });
    demoOrbs.push({ a: S + 5000, b: S + 7500, x0: 14, z0: 6, x1: 14, z1: 6, y0: 24, y1: 0.6, r: 1.8, color: 0xa855f7, style: 'void' });
    notes.push([S + 600, S + 7500, '至暗之眸「坠落」：双 8 码圈严格 6+6 均匀分摊压低粉碎层数！', '两圈严禁重叠，人数越多 16 秒粉碎流血层数越低', 0x4df5a8]);
    notes.push([S + 7500, S + 11600, '圈内离间异见者对角错位防背叛 · 治疗稳抬 16 秒粉碎流血！', '落地接稳双圈后迅速回归正常阵型', 0x34d399]);
    labels3d.push({ a: S + 1400, b: S + 7600, pos: { x: -14, z: 6 }, text: '左组 6 人进 8 码（异见对角错位）', color: '#4df5a8' });
    labels3d.push({ a: S + 1400, b: S + 7600, pos: { x: 14, z: 6 }, text: '右组 6 人进 8 码分摊', color: '#4df5a8' });
  } else if (key === 'annihilate') {
    c.setUnit(0, [[0, 0, -14, 78], [12000, 0, -14, 74]]);
    // 严格对齐 12.2.0.71601 史诗 Obliterate (#1335398/#1335400/#1335458)：
    // 两颗至暗之眸 (-16, -2) 与 (+16, -2) 锁定读条 2s 不断叠充能（满充能 200% 最大生命秒杀）！
    // 正确解法：#1 坦与 #3 近战锁定瞬间立刻秒打断（2.8s 提前触发低层轻伤细光束，HP 100->88% 安全吃下！）
    demoProps.push({ a: S, b: S + 11800, x: -16, z: -2, r: 2.1, kind: 'wraith', color: 0xd946ef });
    demoProps.push({ a: S, b: S + 11800, x: 16, z: -2, r: 2.1, kind: 'wraith', color: 0xd946ef });
    // 第一轮 2.8s 秒断 -> 细低伤青紫光束；第二轮 7.8s 秒断 -> 再次安全化解
    demoBeams.push({ a: S + 1200, lockAt: S + 2500, fireStart: S + 2800, fireEnd: S + 4400, x0: -16, z0: -2, x1: -8, z1: 4, width: 0.55, color: 0x38bdf8, warnColor: 0xfbbf24 });
    demoBeams.push({ a: S + 1200, lockAt: S + 2500, fireStart: S + 2800, fireEnd: S + 4400, x0: 16, z0: -2, x1: 8, z1: 4, width: 0.55, color: 0x38bdf8, warnColor: 0xfbbf24 });
    demoWaves.push({ a: S + 2700, b: S + 3800, x: -16, z: -2, r0: 1.5, r1: 7.5, color: 0x34d399 });
    demoWaves.push({ a: S + 2700, b: S + 3800, x: 16, z: -2, r0: 1.5, r1: 7.5, color: 0x34d399 });
    demoBeams.push({ a: S + 6400, lockAt: S + 7600, fireStart: S + 7900, fireEnd: S + 9500, x0: -16, z0: -2, x1: -8, z1: 4, width: 0.55, color: 0x38bdf8, warnColor: 0xfbbf24 });
    demoBeams.push({ a: S + 6400, lockAt: S + 7600, fireStart: S + 7900, fireEnd: S + 9500, x0: 16, z0: -2, x1: 8, z1: 4, width: 0.55, color: 0x38bdf8, warnColor: 0xfbbf24 });
    demoWaves.push({ a: S + 7800, b: S + 8900, x: -16, z: -2, r0: 1.5, r1: 7.5, color: 0x34d399 });
    demoWaves.push({ a: S + 7800, b: S + 8900, x: 16, z: -2, r0: 1.5, r1: 7.5, color: 0x34d399 });
    c.setUnit(1, [[0, -6, -4, 100], [1800, -10, 2, 100], [3200, -8, 4, 88], [7600, -8, 4, 96], [8400, -8, 4, 86], [12000, -8, 4, 96]]);
    c.setUnit(3, [[0, 6, -4, 100], [1800, 10, 2, 100], [3200, 8, 4, 88], [7600, 8, 4, 96], [8400, 8, 4, 86], [12000, 8, 4, 96]]);
    c.placeGroup([
      [2, 0, -8], [4, 0, -4], [5, -6, 14], [6, 6, 14],
      [7, 0, 18], [8, -12, 16], [9, 12, 16], [10, -4, 10], [11, 4, 10], [12, 0, 14],
    ]);
    notes.push([S + 600, S + 5600, '史诗「湮灭」：读满 2 秒炸 200% 最大生命！锁定瞬间立刻秒打断！', '读完或被打断都会发射，但伤害按当前充能层数缩放：越早断越轻伤！', 0x34d399]);
    notes.push([S + 5600, S + 11600, '两人盯死两颗至暗之眸毫秒秒断 → 1-2 层轻伤光束轻松吃下！', '切勿漏断让它读满 2 秒，治疗顺手抬稳轻伤即可', 0x38bdf8]);
    labels3d.push({ a: S + 1000, b: S + 5400, pos: { x: -16, z: -2 }, text: '秒打断！早断=低层轻伤 / 满2s=200%秒杀', color: '#34d399' });
    labels3d.push({ a: S + 1000, b: S + 5400, pos: { x: 16, z: -2 }, text: '队友同步秒断第二颗至暗之眸！', color: '#38bdf8' });
  } else if (key === 'barrage_promises') {
    c.setUnit(0, [[0, 0, -14, 74], [12000, 0, -14, 70]]);
    // 0..4s 弹幕射击全团飞弹；4..12s 虚假承诺（15s 持续暗伤 + 4 投影：2 闪烁假投影 6.2s 消散，2 实心真投影横纵拉出 2 条直线 Entrap 罗网通道！）
    demoWaves.push({ a: S + 600, b: S + 2200, x: 0, z: -14, r0: 2, r1: 30, color: 0xa855f7 });
    demoWaves.push({ a: S + 2200, b: S + 3800, x: 0, z: -14, r0: 2, r1: 30, color: 0xa855f7 });
    // 2 个闪烁假投影 (青色, 6.2s 消散)
    demoProps.push({ a: S + 4200, b: S + 6200, x: 18, z: -16, r: 1.5, kind: 'wraith', color: 0x38bdf8, shatteredAt: S + 6200 });
    demoProps.push({ a: S + 4200, b: S + 6200, x: 18, z: 14, r: 1.5, kind: 'wraith', color: 0x38bdf8, shatteredAt: S + 6200 });
    // 2 个实心真投影 (紫红) 沿东西 (-24,-4 -> +24,-4) 与南北 (-6,-24 -> -6,+24) 射出两条实心直线罗网通道！
    demoProps.push({ a: S + 4200, b: S + 11600, x: -24, z: -4, r: 1.65, kind: 'wraith', color: 0xd946ef });
    demoProps.push({ a: S + 4200, b: S + 11600, x: -6, z: -24, r: 1.65, kind: 'wraith', color: 0xd946ef });
    demoBeams.push({ a: S + 4600, lockAt: S + 7000, fireStart: S + 7600, fireEnd: S + 11400, x0: -24, z0: -4, x1: 24, z1: -4, width: 2.8, color: 0xd946ef, warnColor: 0xef4444 });
    demoBeams.push({ a: S + 4600, lockAt: S + 7000, fireStart: S + 7600, fireEnd: S + 11400, x0: -6, z0: -24, x1: -6, z1: 24, width: 2.8, color: 0xd946ef, warnColor: 0xef4444 });
    // 全团 12 人辨清闪烁假投影后，提前横步穿出两条实心直线通道，全部安全落位东南象限 (x∈[4..22], z∈[4..20])！
    const team = [
      [1, -8, -4, 6, 5], [2, -4, -4, 10, 5], [3, -10, 0, 6, 9], [4, -2, 0, 12, 9],
      [5, -12, 4, 16, 6], [6, -4, 4, 18, 10], [7, -8, 10, 8, 14], [8, 0, 10, 14, 14],
      [9, -6, 14, 20, 14], [10, 2, 14, 10, 18], [11, -4, 18, 16, 18], [12, 4, 18, 22, 10],
    ];
    team.forEach(([uid, x0, z0, x1, z1]) => {
      c.setUnit(uid, [[0, x0, z0, 100], [5200, x0, z0, 86], [7400, x1, z1, 90], [12000, x1, z1, 96]]);
    });
    notes.push([S + 600, S + 4600, '弹幕射击 + 15 秒「虚假承诺」：治疗错开大抬稳住每秒暗影团伤！', '场边出现多个萨拉塔斯投影拉出直线「罗网」暗影通道', 0xa855f7]);
    notes.push([S + 4600, S + 11600, isMythic ? '史诗「诡计」：辨清闪烁假投影，横步躲实心 90% 减速 6s 致命通道！' : '英雄欺诈：假投影闪烁消散，横步让开实心 60% 减速 4s 罗网通道！', '全团及时横穿至东南安全象限零中直线通道', 0x34d399]);
    labels3d.push({ a: S + 6000, b: S + 11400, pos: { x: -12, z: -4 }, text: isMythic ? '实心罗网直线通道 · 90%减速6s！' : '实心罗网直线通道 · 60%减速4s！', color: '#ef4444' });
  } else if (key === 'swarm') {
    c.setUnit(0, [[0, 0, -10, 70], [4200, 14, -10, 68], [12000, 14, -10, 64]]);
    demoProps.push({ a: S + 600, b: S + 11600, x: -6, z: -24, r: 2.8, kind: 'portal' });
    demoLines.push({ a: S + 1200, b: S + 11600, p0: { x: -6, z: -24 }, p1: { x: -6, z: 26 }, color: 0xd946ef, width: 3.2 });
    for (let k = 0; k < 4; k++) {
      demoOrbs.push({ a: S + 5800 + k * 900, b: S + 9400 + k * 700, x0: -6, z0: -24, x1: -6, z1: 26, y0: 1.6, y1: 1.6, r: 1.4, color: 0xa855f7, style: 'void' });
    }
    for (let uid = 1; uid <= 12; uid++) {
      const rx = 10 + (uid % 3) * 5;
      const rz = -12 + Math.floor((uid - 1) / 3) * 8;
      c.setUnit(uid, [[0, rx - 14, rz, 100], [2200, rx - 14, rz, 100], [5400, rx, rz, 100], [12000, rx, rz, 96]]);
    }
    notes.push([S + 600, S + 5800, '至暗之眸化作传送门「蜂拥」· 看清朝向整队同步横移让路！', '虚空大军碾压直线通道并在地面灼烧持久「裂疤」', 0xd946ef]);
    notes.push([S + 5800, S + 11600, '全团东撤让出走廊绝不回踩裂疤 · 横移时保离间异见间距！', '稳住 P1 末段准备全团穿门进入 P2', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 11200, pos: { x: -6, z: -24 }, text: '蜂拥传送门 · 整队东移让出通道', color: '#e879f9' });
  } else if (key === 'horizon_gate') {
    c.setUnit(0, [[0, 0, -20, 60], [12000, 0, -20, 56]]);
    // 两颗至暗之眸化作双门 (-10,-2) 与 (+10,-2)；全团 12 人悉数进门（不留外场队！），外场萨拉塔斯独自「与世界之魂合一」蓄能！
    demoProps.push({ a: S, b: S + 11600, x: -10, z: -2, r: 2.8, kind: 'portal' });
    demoProps.push({ a: S, b: S + 11600, x: 10, z: -2, r: 2.8, kind: 'portal' });
    demoBeams.push({ a: S + 400, fireStart: S + 800, fireEnd: S + 11600, x0: 0, z0: -20, x1: 0, z1: -19.6, y: 20, width: 1.8, color: 0xfbbf24 });
    // 内场预告 3 组追忆开启
    demoProps.push({ a: S + 6800, b: S + 11800, x: -10, z: -12, r: 1.9, kind: 'wraith', color: 0xa855f7 });
    demoProps.push({ a: S + 6800, b: S + 11800, x: 10, z: -12, r: 1.9, kind: 'wraith', color: 0xf59e0b });
    for (let uid = 1; uid <= 12; uid++) {
      const left = uid % 2 === 1;
      const gx = left ? -10 : 10;
      const sx = gx + ((uid % 3) - 1) * 4;
      const sz = 14 + Math.floor((uid - 1) / 4) * 4;
      const iz = -6 - (uid <= 4 ? 3 : 0);
      c.setUnit(uid, [[0, sx, sz, 100], [3800, gx, 0, 100], [6800, sx * 0.85, iz, 92], [12000, sx * 0.85, iz, 88]]);
    }
    notes.push([S + 600, S + 6200, 'P2 视界之门：全团进双眸传送门（不留外场队，超时也会被拉入）！', '外场萨拉塔斯独自「与世界之魂合一」蓄能，内场连打三组六王追忆', 0xa855f7]);
    notes.push([S + 6200, S + 11600, '内场「时空膨胀」叠每层 +5% 急速 · 全速打穿三组共享血量追忆！', '①安苏雷克+加里维克斯 → ②萨拉达尔+迪门修斯 → ③奥蕾莉亚+鲁拉', 0x38bdf8]);
    labels3d.push({ a: S + 800, b: S + 6400, pos: { x: 0, z: -2 }, text: '全团穿双眸视界之门（不留外场！）', color: '#c084fc' });
  } else if (key === 'collective_mem') {
    // 第一组追忆：安苏雷克女王 (-14,-4) + 加里维克斯 (+14,-4)，集体记忆 100% 血量互通！
    c.setUnit(0, [[0, 14, -4, 54], [12000, 14, -4, 42]]);
    demoProps.push({ a: S, b: S + 11800, x: -14, z: -4, r: 2.3, kind: 'wraith', color: 0x9333ea });
    demoProps.push({ a: S, b: S + 11800, x: 14, z: -4, r: 2.3, kind: 'wraith', color: 0xf59e0b });
    // 100% 共享血量金链
    demoLines.push({ a: S + 400, b: S + 11600, p0: { x: -14, z: -4 }, p1: { x: 14, z: -4 }, color: 0xfbbf24, width: 0.65 });
    // 安苏雷克：收缩毒环「吐沫暴食」 + 暴食之丝拉扯
    demoWaves.push({ a: S + 1000, b: S + 9600, x: -14, z: -4, r0: 16, r1: 5.5, color: 0x4df5a8 });
    // 加里维克斯：正面散射罐分摊圈 (+14,+5) + 延迟炸弹 (+4,+12)
    demoZones.push({ a: S + 1800, b: S + 7600, x: 14, z: 5, r: 6.0, kind: 'soak', color: 0xfbbf24 });
    demoZones.push({ a: S + 4800, b: S + 10200, x: 2, z: 12, r: 4.5, kind: 'danger', color: 0xef4444 });
    demoOrbs.push({ a: S + 3200, b: S + 9600, x0: 14, z0: -4, x1: 2, z1: 12, y0: 4.0, y1: 0.8, r: 1.15, color: 0xf97316, style: 'solar' });
    c.placeGroup([
      [1, -8, -4], [2, 14, 1], [3, 12, 4], [4, 16, 4],
      [5, 10, 6], [6, 14, 7], [7, 18, 6], [8, 22, 2], [9, 8, -8], [10, 20, -8], [11, 12, 13], [12, 18, 12],
    ]);
    notes.push([S + 600, S + 6000, '第一组追忆：安苏雷克女王 + 加里维克斯（100% 血量互通）！', '对抗安苏雷克暴食之丝拉扯与收缩毒环，正面分摊加里维克斯散射罐', 0xfbbf24]);
    notes.push([S + 6000, S + 11600, isMythic ? '史诗加里维克斯吸收罐残余盾炸全团 · 速刷穿透并躲延迟炸弹！' : '双目标安全顺劈压血 · 刷穿加里维克斯治疗吸收罐躲开延迟炸弹！', '利用 100% 共享血池高效推进第一组追忆', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 11200, pos: { x: -14, z: -4 }, text: '安苏雷克（收缩毒环+暴食之丝）', color: '#c084fc' });
    labels3d.push({ a: S + 1000, b: S + 11200, pos: { x: 14, z: -4 }, text: '加里维克斯（分摊散射罐+吸收罐）', color: '#fbbf24' });
  } else if (key === 'abyssal_infusion') {
    c.setUnit(0, [[0, 0, -10, 48], [12000, 0, -10, 44]]);
    // 安苏雷克「吐沫暴食」毒环向中心合拢 + 点名 #5/#6 放成对虚空导能器（内门 (-12, 2) 与 外门 (-26, 10)）跨环瞬移！
    // 史诗：放门后 4s (6s..10s) 双门爆 8 码深渊回响，#5/#6 先撤出 >9 码，炸完后 #3 踩门瞬间传到环外脱险！
    demoWaves.push({ a: S + 800, b: S + 11600, x: 0, z: -10, r0: 28, r1: 12, color: 0x4df5a8 });
    c.setUnit(5, [[0, -6, 2, 100], [4200, -12, 2, 86], [6200, -12, 2, 82], [8600, 2, 10, 92], [12000, 2, 10, 96]]);
    c.setUnit(6, [[0, -12, 6, 100], [4200, -26, 10, 86], [6200, -26, 10, 82], [8600, -14, 18, 92], [12000, -14, 18, 96]]);
    c.setUnit(3, [[0, -4, -4, 100], [9200, -4, -2, 100], [10400, -12, 2, 94], [10800, -26, 10, 94], [12000, -24, 14, 98]]);
    c.placeGroup([[1, -2, -4], [2, 4, -4], [4, 6, -2], [7, 8, 6], [8, 14, 4], [9, 6, 12], [10, 12, 12], [11, 2, 14], [12, 10, 16]]);
    demoZones.push({ a: S + 800, b: S + 5800, uid: 5, r: 7.0, kind: 'void', color: 0xa855f7, fill: false });
    demoZones.push({ a: S + 800, b: S + 5800, uid: 6, r: 7.0, kind: 'void', color: 0xa855f7, fill: false });
    demoProps.push({ a: S + 5800, b: S + 11800, x: -12, z: 2, r: 1.6, kind: 'portal' });
    demoProps.push({ a: S + 5800, b: S + 11800, x: -26, z: 10, r: 1.6, kind: 'portal' });
    demoLines.push({ a: S + 6000, b: S + 11600, p0: { x: -12, z: 2 }, p1: { x: -26, z: 10 }, color: 0x38bdf8, width: 0.45 });
    if (isMythic) {
      demoZones.push({ a: S + 5800, b: S + 9800, x: -12, z: 2, r: 8.0, kind: 'danger', color: 0xef4444 });
      demoZones.push({ a: S + 5800, b: S + 9800, x: -26, z: 10, r: 8.0, kind: 'danger', color: 0xef4444 });
    }
    notes.push([S + 600, S + 5800, '安苏雷克收缩毒环 + 「深渊倾注」：在毒环内外放成对虚空导能器！', '导能器是成对双向传送门（非玩家互传），用于瞬移跨过吐沫暴食毒环', 0xa855f7]);
    notes.push([S + 5800, S + 11600, isMythic ? '史诗 4 秒爆 8 码「深渊回响」· 先撤 >8 码等炸完再踩门跨环！' : '开启先躲喷射碎片，毒环逼近时踩进内门瞬间传送到环外安全区！', '安全脱离收缩毒环与暴食之丝强拉', 0x34d399]);
    labels3d.push({ a: S + 6000, b: S + 11400, pos: { x: -26, z: 10 }, text: isMythic ? '双门先撤>8码躲4s回响 → 再瞬移跨环！' : '成对导能器 · 瞬移跨过安苏雷克毒环！', color: '#38bdf8' });
  } else if (key === 'void_conduit') {
    c.setUnit(0, [[0, 0, -14, 42], [12000, 0, -14, 36]]);
    // 前半 0..6.0s：第二组追忆（萨拉达尔 Conquer 蓝圈破誓 + 两连劈换坦 & 迪门修斯移动重力井躲大吞噬）
    demoProps.push({ a: S, b: S + 6000, x: -14, z: -6, r: 2.1, kind: 'wraith', color: 0x38bdf8, shatteredAt: S + 6000 });
    demoProps.push({ a: S, b: S + 6000, x: 14, z: -6, r: 2.2, kind: 'wraith', color: 0x7c3aed, shatteredAt: S + 6000 });
    demoLines.push({ a: S + 200, b: S + 5800, p0: { x: -14, z: -6 }, p1: { x: 14, z: -6 }, color: 0xfbbf24, width: 0.55 });
    // 萨拉达尔 Conquer 破誓蓝圈 (-14, +4) + 迪门修斯移动重力井 (+12, +6)
    demoZones.push({ a: S + 600, b: S + 5600, x: -14, z: 4, r: 6.2, kind: 'soak', color: 0x38bdf8 });
    demoZones.push({ a: S + 600, b: S + 5800, x: 12, z: 6, r: 6.5, kind: 'holy', color: 0x60d5ff });
    demoOrbs.push({ a: S + 600, b: S + 5800, x0: 8, z0: 6, x1: 16, z1: 6, y0: 2.6, y1: 2.6, r: 1.2, color: 0x38bdf8, style: 'void' });

    // 后半 6.0..12.0s：第三组追忆（奥蕾莉亚终焉之箭拉断 + 鲁拉暗黑大天使远离 + 死亡安魂曲 ①→②→③ 音符符文）
    demoProps.push({ a: S + 6000, b: S + 11800, x: -14, z: -6, r: 2.1, kind: 'wraith', color: 0xa855f7 });
    demoProps.push({ a: S + 6000, b: S + 11800, x: 14, z: -6, r: 2.2, kind: 'wraith', color: 0xd946ef });
    demoLines.push({ a: S + 6200, b: S + 11600, p0: { x: -14, z: -6 }, p1: { x: 14, z: -6 }, color: 0xfbbf24, width: 0.55 });
    // 鲁拉暗黑大天使近身致命炸圈 + 3 枚按顺序踩亮的死亡安魂曲金色音符符文
    demoZones.push({ a: S + 6400, b: S + 11400, x: 14, z: -6, r: 10.0, kind: 'danger', color: 0xd946ef });
    demoZones.push({ a: S + 6600, b: S + 8400, x: -4, z: 10, r: 3.0, kind: 'holy', color: 0xfbbf24 });
    demoZones.push({ a: S + 8000, b: S + 10000, x: 4, z: 14, r: 3.0, kind: 'holy', color: 0x34d399 });
    demoZones.push({ a: S + 9400, b: S + 11600, x: 12, z: 12, r: 3.0, kind: 'holy', color: 0x38bdf8 });
    // 奥蕾莉亚终焉之箭连线（#5 跑远拉断减疗）
    demoLines.push({ a: S + 6400, b: S + 9800, p0: { x: -14, z: -6 }, p1: { uid: 5 }, color: 0xa855f7, width: 0.42 });

    c.setUnit(1, [[0, -14, -1, 100], [5800, -14, -1, 90], [7200, -12, 0, 94], [12000, -12, 0, 96]]);
    c.setUnit(2, [[0, -10, -2, 100], [3200, -14, 1, 92], [7200, -4, 4, 96], [12000, -4, 4, 96]]);
    c.setUnit(5, [[0, 10, 6, 100], [5600, 14, 6, 94], [6400, -12, 2, 86], [9600, -24, 12, 92], [12000, -24, 12, 96]]);
    c.setUnit(6, [[0, 12, 4, 100], [5600, 14, 4, 94], [7400, -4, 10, 94], [9000, 4, 14, 94], [10800, 12, 12, 96], [12000, 12, 12, 98]]);
    c.placeGroup([
      [3, -14, 4], [4, -12, 6], [7, 10, 8], [8, 14, 8],
      [9, -16, 6], [10, 12, 10], [11, 0, 14], [12, 4, 16],
    ]);
    notes.push([S + 600, S + 6000, '第二组追忆：萨拉达尔（踩蓝圈破誓+两连劈换坦）+ 迪门修斯（跟重力井躲吞噬）！', isMythic ? '萨拉达尔两连劈史诗 +500% 易伤必换坦，离开移动重力井即被迪门修斯吞噬' : '单次踩蓝圈破誓防心控，全团紧跟移动重力井躲大吞噬', 0x38bdf8]);
    notes.push([S + 6000, S + 11600, '第三组追忆：奥蕾莉亚（拉断终焉之箭）+ 鲁拉（远离大天使+按序踩音符）！', '鲁拉死亡安魂曲踩错顺序会沉默并炸团，全速击穿第三组进转阶段！', 0xfbbf24]);
    labels3d.push({ a: S + 800, b: S + 5800, pos: { x: -14, z: 4 }, text: '萨拉达尔蓝圈破誓 + 迪门修斯移动重力井', color: '#38bdf8' });
    labels3d.push({ a: S + 6200, b: S + 11400, pos: { x: 4, z: 14 }, text: '鲁拉死亡安魂曲 ①→②→③ 按序踩符文！', color: '#fbbf24' });
  } else if (key === 'eternity_end') {
    c.setUnit(0, [[0, 0, -10, 40], [12000, 0, -10, 40]]);
    demoProps.push({ a: S, b: S + 6800, x: 0, z: -10, r: 2.8, kind: 'wraith', color: 0xa855f7, shatteredAt: S + 6800 });
    demoBeams.push({ a: S + 3400, fireStart: S + 4000, fireEnd: S + 7000, x0: -22, z0: 8, x1: 0, z1: -10, width: 1.0, color: 0x38bdf8 });
    demoBeams.push({ a: S + 3400, fireStart: S + 4000, fireEnd: S + 7000, x0: 22, z0: 8, x1: 0, z1: -10, width: 1.0, color: 0xfbbf24 });
    demoWaves.push({ a: S + 6800, b: S + 9200, x: 0, z: -10, r0: 2, r1: 38, color: 0xfbbf24 });
    for (let uid = 1; uid <= 12; uid++) {
      const ang = (uid / 12) * Math.PI * 2;
      const r = uid <= 4 ? 8 : 15;
      c.placeStatic(uid, Math.cos(ang) * r, -10 + Math.sin(ang) * r + 10);
      demoZones.push({ a: S + 7400, b: S + 11600, uid, r: 2.6, kind: 'holy', color: 0xfbbf24, fill: false });
    }
    notes.push([S + 600, S + 6800, '永恒的终结：三组追忆击穿 → 奥蕾莉亚至真之箭 + 图拉扬至真之刃碎眸！', '摧毁至暗之眸回归现实，立刻重置全团所有主要大招冷却！', 0xfbbf24]);
    notes.push([S + 6800, S + 11600, '落地迅速围拢中场核对大招 · 迎接阿拉托尔 25 秒「暮光处决」！', '治疗提前抬满血线准备应对每 3.6 秒清算暮光伤', 0x34d399]);
    labels3d.push({ a: S + 3800, b: S + 7200, pos: { x: 0, z: -10 }, text: '家族合力碎眸 · 重置全团大招冷却！', color: '#fbbf24' });
  } else if (key === 'twilight_exec') {
    c.setUnit(0, [[0, 0, -6, 40], [9500, 0, -6, 28], [10000, 0, -6, 16], [12000, 0, -6, 15]]);
    // 奥蕾莉亚紫束 + 图拉扬金束赋能阿拉托尔 -> 击晕萨拉塔斯 25s 砸下暮光处决巨锤复算 100% 总伤！
    demoProps.push({ a: S + 600, b: S + 10200, x: 0, z: -6, y: 26, r: 1.45, kind: 'hammer' });
    demoBeams.push({ a: S + 600, fireStart: S + 1000, fireEnd: S + 9500, x0: -20, z0: -14, x1: 0, z1: -6, width: 0.55, color: 0xa855f7 });
    demoBeams.push({ a: S + 600, fireStart: S + 1000, fireEnd: S + 9500, x0: 20, z0: -14, x1: 0, z1: -6, width: 0.55, color: 0xfbbf24 });
    demoWaves.push({ a: S + 9500, b: S + 11400, x: 0, z: -6, r0: 2, r1: 36, color: 0xfbbf24 });
    for (const [bx, bz, t0] of [[-12, 12, 2400], [12, 12, 4600], [0, 18, 6800]]) {
      demoZones.push({ a: S + t0, b: S + t0 + 2200, x: bx, z: bz, r: 4.0, kind: 'danger', color: 0x38bdf8 });
    }
    c.placeGroup([
      [1, -4, 0], [2, 4, 0], [3, -6, -6], [4, 6, -6],
      [5, -18, 2], [6, 18, 2], [7, -14, -14], [8, 14, -14], [9, -4, 8], [10, 4, 8], [11, -10, 2], [12, 10, 2],
    ]);
    notes.push([S + 600, S + 6400, '阿拉托尔「暮光处决」（25s 眩晕巨锤）：落锤复制期间 100% 总伤！', '奥蕾莉亚虚空与图拉扬圣光联手赋能，输出不足会触发萨拉塔斯挣脱灭团', 0xfbbf24]);
    notes.push([S + 6400, S + 11600, '小步躲开 4 码「暮光雷霆」· 治疗覆每 3.6 秒「清算」暮光团伤！', '巨锤轰落瞬间双倍结算打穿血线，进军 P3 蚀变女皇', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 9800, pos: { x: 0, z: -6 }, text: '阿拉托尔 25s 暮光巨锤 · 复制100%总伤！', color: '#fbbf24' });
  } else if (key === 'apocalypse') {
    c.setUnit(0, [[0, 0, -14, 34], [12000, 0, -14, 30]]);
    const grp6 = [[3, -3, 6], [4, 3, 6], [5, -3, 10], [6, 3, 10], [7, 0, 8], [11, 0, 11]];
    grp6.forEach(([uid, x, z]) => c.setUnit(uid, [[0, x * 2, z - 8, 100], [4400, x, z, 100], [7600, x, z, 72], [12000, x, z, 94]]));
    c.placeGroup([[1, -2, -8], [2, 4, -8], [8, -20, 6], [9, 18, 2], [10, 16, 12], [12, 10, 16]]);
    demoZones.push({ a: S + 1000, b: S + 7600, x: 0, z: 8, r: 7.0, kind: 'soak', color: 0x4df5a8 });
    demoOrbs.push({ a: S + 4400, b: S + 7500, x0: 0, z0: 8, x1: 0, z1: 8, y0: 26, y1: 0.8, r: 2.2, color: 0xa855f7, style: 'void' });
    demoZones.push({ a: S + 1600, b: S + 8000, x: -20, z: 6, r: 4.0, kind: 'holy', color: 0xfbbf24 });
    notes.push([S + 600, S + 7500, '史诗飞升「天启」（3.5s 螺旋星系）：预排 6 人小组齐进分摊 460 伤！', '漏接空圈全团吃满 460 宇宙重伤，与旁侧 2s 单接「末日」严格区分', 0x4df5a8]);
    notes.push([S + 7500, S + 11600, '星系落地瞬间交团减群抬 · 旁侧同步安排专人单接「末日」陨石', '稳住 P3 飞升压力，准备进入吞噬世界之魂蚀刻循环', 0x34d399]);
    labels3d.push({ a: S + 1400, b: S + 7800, pos: { x: 0, z: 8 }, text: '史诗天启 3.5s · 6人分摊防全团炸！', color: '#4df5a8' });
    labels3d.push({ a: S + 1800, b: S + 8200, uid: 8, text: '远08 单接末日陨石', color: '#fbbf24' });
  } else if (key === 'doom') {
    c.setUnit(0, [[0, 0, -14, 30], [12000, 0, -14, 26]]);
    c.setUnit(5, [[0, -8, 10, 100], [4200, -14, 6, 100], [6600, -14, 6, 70], [10000, -10, 14, 92], [12000, -10, 14, 96]]);
    c.setUnit(6, [[0, 8, 10, 100], [4200, 14, 6, 100], [6600, 14, 6, 70], [10000, 10, 14, 92], [12000, 10, 14, 96]]);
    c.placeGroup([[1, -2, -8], [2, 3, -8], [3, -6, -6], [4, 6, -6], [7, 0, 6], [8, 0, 16], [9, -24, -6], [10, 24, -6], [11, -6, 20], [12, 6, 20]]);
    for (const [dx, dz] of [[-14, 6], [14, 6]]) {
      demoZones.push({ a: S + 1000, b: S + 6500, x: dx, z: dz, r: 4.0, kind: 'soak', color: 0xfbbf24 });
      demoOrbs.push({ a: S + 4000, b: S + 6500, x0: dx, z0: dz, x1: dx, z1: dz, y0: 24, y1: 0.6, r: 1.35, style: 'meteor' });
      for (const a of [0.35, 1.85, 3.45, 5.05]) {
        demoOrbs.push({ a: S + 6600, b: S + 11400, x0: dx, z0: dz, x1: dx + Math.cos(a) * 20, z1: dz + Math.sin(a) * 20, y0: 1.4, y1: 1.4, r: 0.85, color: 0xff8a3d, style: 'solar' });
      }
    }
    notes.push([S + 600, S + 6600, isMythic ? '末日（史诗 2 秒速落）：预分方位一坑一人单接，空接炸全团！' : '末日（5 秒落地）：预分方位一坑一人单接暗影陨石，空接炸全团！', '提前分好主接与替补，落地绝不空圈', 0xfbbf24]);
    notes.push([S + 6600, S + 11600, '落地喷射 30 秒高速「战后余波」残骸飞球（碰人即炸）· 全团躲球！', '治疗单点稳住接圈专员高额宇宙掉血', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 6600, uid: 5, text: isMythic ? '远05 2秒内单接末日！落地躲飞球！' : '远05 站稳中心单接末日！', color: '#fbbf24' });
  } else if (key === 'light_crescent') {
    c.setUnit(0, [[0, 0, -16, 24], [12000, 0, -16, 20]]);
    demoWaves.push({ a: S + 1200, b: S + 8400, x: 0, z: 0, r0: 42, r1: 18, color: 0x7c3aed });
    demoProps.push({ a: S + 800, b: S + 11800, x: 8, z: 8, r: 10.5, kind: 'dome', color: 0xffe484 });
    demoProps.push({ a: S + 800, b: S + 11800, x: 8, z: 8, r: 10.5, kind: 'crescent' });
    for (let uid = 1; uid <= 12; uid++) {
      const ang = (uid / 12) * Math.PI * 2;
      const r = uid <= 4 ? 3.0 : 5.8;
      const ix = 8 + Math.cos(ang) * r;
      const iz = 8 + Math.sin(ang) * r;
      c.setUnit(uid, [[0, ix - 16, iz - 10, 100], [5600, ix, iz, 96], [12000, ix, iz, 92]]);
    }
    notes.push([S + 600, S + 6400, '满 100 能「吞噬世界之魂」触发「至暗蚀刻」· 全团速进圣光新月保命！', '罩内存活获得可叠加「被鼓舞」增伤与 1 层「解救」充能', 0xfbbf24]);
    notes.push([S + 6400, S + 11600, '叠高「被鼓舞」是 P3 斩杀关键 · 治疗覆盖「艾泽拉斯的悲泣」火伤！', '带好解救充能，准备轰开紧接着的蚀变进军队列', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 11400, pos: { x: 8, z: 8 }, text: '圣光新月 · 挡至暗蚀刻+叠被鼓舞+解救！', color: '#fbbf24' });
  } else if (key === 'deliverance') {
    c.setUnit(0, [[0, 0, -18, 20], [12000, 0, -18, 16]]);
    for (const [idx, mx] of [[-22, 0], [-14, 1], [0, 2], [14, 3], [22, 4]].entries()) {
      const clear = mx[0] === 0;
      demoProps.push({ a: S + 600, b: S + (clear ? 4800 : 11600), x: mx[0], z: -12, xEnd: mx[0], zEnd: 12, r: 1.9, kind: 'wraith', color: 0x7c3aed, shatteredAt: clear ? S + 4800 : undefined });
    }
    demoBeams.push({ a: S + 3800, fireStart: S + 4400, fireEnd: S + 6200, x0: 0, z0: 0, x1: 0, z1: 0.4, y: 18, width: 3.4, color: 0xffe484 });
    demoZones.push({ a: S + 4400, b: S + 10600, x: 0, z: 0, r: 6.5, kind: 'holy', color: 0xffe484 });
    for (let uid = 1; uid <= 12; uid++) {
      const ox = ((uid % 3) - 1) * 2.4;
      const sz = 14 + Math.floor((uid - 1) / 3) * 2.6;
      c.setUnit(uid, [[0, ox, sz, 100], [5400, ox, sz, 100], [10200, ox, sz - 24, 96], [12000, ox, sz - 24, 98]]);
    }
    notes.push([S + 600, S + 5400, '蚀变进军致死队列南推 · 按排班错开交「解救」圣光柱轰出缺口！', '切勿把所有解救充能全砸在同一处浪费，留给后续波次', 0xfbbf24]);
    notes.push([S + 5400, S + 11600, '圣光柱轰开 14 码缺口 · 全团统一沿缺口穿行绝不硬撞队列！', '穿行后继续输出压低蚀变女皇血量', 0x34d399]);
    labels3d.push({ a: S + 4200, b: S + 10400, pos: { x: 0, z: 0 }, text: '解救圣光柱轰出缺口 · 全团穿行！', color: '#fbbf24' });
  } else if (key === 'eternal_strands') {
    c.setUnit(0, [[0, 0, 0, 16], [12000, 0, 0, 12]]);
    demoProps.push({ a: S, b: S + 11900, x: 0, z: 0, r: 11.0, kind: 'blackhole', color: 0x9333ea });
    demoWaves.push({ a: S, b: S + 11900, x: 0, z: 0, r0: 37, r1: 37.2, color: 0xef4444 });
    const angs = [0, 2.094, 4.188];
    const g1 = [3, 5, 7], g2 = [4, 6, 8];
    angs.forEach((a, i) => {
      const ox = Math.cos(a) * 36, oz = Math.sin(a) * 36;
      const ix = Math.cos(a) * 22, iz = Math.sin(a) * 22;
      const sx1 = Math.cos(a + 0.35) * 23, sz1 = Math.sin(a + 0.35) * 23;
      const sx2 = Math.cos(a - 0.35) * 23, sz2 = Math.sin(a - 0.35) * 23;
      demoBeams.push({ a: S + 1200, fireStart: S + 1600, fireEnd: S + 11600, x0: ox, z0: oz, x1: ix, z1: iz, width: 0.6, color: 0x38bdf8 });
      c.setUnit(g1[i], [[0, ix, iz, 100], [6600, ix, iz, 70], [7800, sx1, sz1, 84], [12000, sx1, sz1, 94]]);
      c.setUnit(g2[i], [[0, sx2, sz2, 100], [6000, sx2, sz2, 100], [7000, ix, iz, 94], [12000, ix, iz, 78]]);
    });
    c.placeGroup([[1, -18, -14], [2, 18, -14], [9, 0, -24], [10, 0, 24], [11, -18, 16], [12, 18, 16]]);
    notes.push([S + 600, S + 6600, `无尽之喉（${isMythic ? '18' : '17'}秒黑洞）+ 外圈黑暗之环 · 守中间安全走廊！`, '永恒细丝流入黑洞会扩大事件视界并加盾，必须外侧截停', 0x38bdf8]);
    notes.push([S + 6600, S + 11600, '截丝持续掉血叠减速 · 1 组层高撤出，2 组无缝接棒！', '严禁越过黑洞视界或贴外缘黑暗之环，治疗强抬截丝队员', 0x34d399]);
    labels3d.push({ a: S + 1600, b: S + 6800, uid: 3, text: '1组外侧截丝 · 层高立刻换人！', color: '#38bdf8' });
    labels3d.push({ a: S + 6800, b: S + 11400, uid: 4, text: '2组无缝接棒截停防黑洞扩大', color: '#34d399' });
  } else if (key === 'cloak_stars') {
    c.setUnit(0, [[0, 0, -14, 10], [12000, 0, -14, 7]]);
    // 严格保持测试几何：12 人扇区散开；左光+光 (-14, 6) 与右暗+暗 (+14, 6) 外轨碰撞距玩家肉身 >= 5 码 (> 3.0 码)
    const spread12 = [
      [1, -5, -8], [2, 5, -8], [3, -24, -6], [4, 24, -6],
      [5, -19, 6], [7, -9, 6], [6, 9, 6], [8, 19, 6],
      [9, -18, 18], [10, 18, 18], [11, -5, 18], [12, 5, 18],
    ];
    spread12.forEach(([uid, x, z]) => {
      c.setUnit(uid, [[0, x, z, 100], [3600, x, z, 86], [12000, x, z, 96]]);
      demoZones.push({ a: S + 1000, b: S + 3600, uid, r: 3.5, kind: 'void', color: 0xa855f7, fill: false });
    });
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: -19, z0: 10, x1: -14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xfbbf24, style: 'solar' });
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: -9, z0: 2, x1: -14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xfbbf24, style: 'solar' });
    demoWaves.push({ a: S + 8500, b: S + 9600, x: -14, z: 6, r0: 1, r1: 6, color: 0x34d399 });
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: 9, z0: 2, x1: 14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xa855f7, style: 'void' });
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: 19, z0: 10, x1: 14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xa855f7, style: 'void' });
    demoWaves.push({ a: S + 8500, b: S + 9600, x: 14, z: 6, r0: 1, r1: 6, color: 0x34d399 });

    notes.push([S + 600, S + 4200, '星河披风：先分扇区 7 码散开，随后 10 秒内必须消掉环绕天体！', isMythic ? '超时爆超级新星；异色太阳熔合高达 480 暮光重伤，严禁光暗互碰' : '超时爆超级新星；只能光撞光、暗撞暗，严禁光暗太阳熔合', 0xfbbf24]);
    notes.push([S + 4200, S + 11600, isMythic ? '史诗「宇宙主义」天体碰撞玩家致命！仅借外轨切线同色对撞湮灭' : '同色两人靠拢让外轨光撞光/暗撞暗安全湮灭，异色严格隔离！', '全团零误碰异色与肉身，平安进入最后斩杀', 0x34d399]);
    labels3d.push({ a: S + 4200, b: S + 9400, pos: { x: -14, z: 6 }, text: '光撞光安全湮灭（禁碰暗星！）', color: '#fbbf24' });
    labels3d.push({ a: S + 4200, b: S + 9400, pos: { x: 14, z: 6 }, text: isMythic ? '暗撞暗外轨对撞 · 禁擦身玩家！' : '暗撞暗安全湮灭', color: '#c084fc' });
  } else {
    // devour_worldsoul：常规坦技「苍穹坠落」(6s每0.3s激光+冲击波+120s H+200%/M+500%易伤换坦) + 撕裂宇宙 + 满能吞噬蚀刻循环叠被鼓舞斩杀！
    c.setUnit(0, [[0, 0, -10, 7], [10800, 0, -10, 0], [12000, 0, -10, 0]]);
    c.setUnit(1, [[0, -6, -4, 100], [4200, -6, -4, 62], [6200, -18, -6, 82], [12000, -18, -6, 96]]);
    c.setUnit(2, [[0, 10, -4, 100], [4200, 10, -4, 100], [5400, 0, -3, 94], [12000, 0, -3, 90]]);
    c.placeGroup([[3, -4, 2], [4, 4, 2], [5, -10, 8], [6, 10, 8], [7, -14, 14], [8, 14, 14], [9, 0, 14], [10, -8, 18], [11, 8, 18], [12, 0, 8]]);
    demoBeams.push({ a: S + 800, fireStart: S + 1200, fireEnd: S + 4400, x0: -6, z0: -4, x1: -6, z1: -3.6, y: 20, width: 1.3, color: 0x38bdf8 });
    demoWaves.push({ a: S + 2000, b: S + 4200, x: -6, z: -4, r0: 2, r1: 28, color: 0x38bdf8 });
    demoLines.push({ a: S + 4600, b: S + 10600, p0: { x: 22, z: -18 }, p1: { x: 22, z: 20 }, color: 0xef4444, width: 1.0 });
    demoZones.push({ a: S + 6000, b: S + 11400, x: 0, z: 6, r: 12.0, kind: 'holy', color: 0xfbbf24, fill: false });
    notes.push([S + 600, S + 5600, isMythic ? '常规高压「苍穹坠落」：6s 激光+冲击波，挂 120s +500% 易伤立刻换坦！' : '常规高压「苍穹坠落」：6s 激光+冲击波，挂 120s +200% 易伤立刻换坦！', '同步躲开「撕裂宇宙」地面裂隙与冲击波，绝不贪输出减员', 0x38bdf8]);
    notes.push([S + 5600, S + 11600, '满 100 能「吞噬世界之魂」触发蚀刻循环 · 借圣光新月叠被鼓舞极限斩杀！', '交光最后爆发与大减，趁飞升威压彻底拖崩治疗前击杀萨拉塔斯！', 0xfbbf24]);
    labels3d.push({ a: S + 1200, b: S + 6000, uid: 1, text: isMythic ? '120s +500%苍穹之击 · 秒换坦！' : '120s +200%苍穹之击 · 秒换坦！', color: '#ef4444' });
    labels3d.push({ a: S + 6600, b: S + 11200, pos: { x: 0, z: -10 }, text: '叠多层被鼓舞 · 全力斩杀萨拉塔斯！', color: '#fbbf24' });
  }

  return c;
}

export function build2909DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 2909,
    name: '萨拉塔斯',
    isMythic,
    slotCount: isMythic ? M_KEYS.length : H_KEYS.length,
    makeSlot,
    mapRadius: 44,
    book: {
      1315496: ['心灵折磨', 0xa855f7],
      1315514: ['黑暗帝国之刃', 0xef4444],
      1332589: ['坠落', 0x4df5a8],
      1335398: ['湮灭', 0x34d399],
      1315507: ['虚假承诺', 0xd946ef],
      1321384: ['蜂拥', 0xa855f7],
      1315583: ['视界之门', 0xc084fc],
      1315618: ['暮光处决', 0xfbbf24],
      1315646: ['圣光新月', 0xffe484],
      1329567: ['无尽之喉', 0x9333ea],
      1315628: ['星河披风', 0xfbbf24],
      1315638: ['苍穹坠落', 0x38bdf8],
      1315643: ['吞噬世界之魂', 0xef4444],
    },
  });
}

export function compute2909DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  const key = (isMythic ? M_KEYS : H_KEYS)[slot];
  if (key === 'eternal_strands') {
    return { x: 0, y: 1.8, z: 0, yaw: 0, pitch: 0.92, dist: 66 };
  }
  if (key === 'cloak_stars') {
    return { x: 0, y: 1.8, z: 6, yaw: 0, pitch: 0.86, dist: lerp(60, 48, f) };
  }
  if (key === 'plummet' || key === 'collective_mem' || key === 'abyssal_infusion' || key === 'void_conduit' || key === 'barrage_promises') {
    return { x: 0, y: 1.8, z: 4, yaw: 0, pitch: 0.84, dist: 58 };
  }
  return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.80, dist: 52 };
}
