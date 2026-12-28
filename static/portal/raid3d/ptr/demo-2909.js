// 2909 萨拉塔斯「独立机制沙盘演示」编排模块（英雄 18 章 + 史诗 21 章，100% 独立沙盘承接）：
// 严格执行独立审阅纠偏（r <= 36 兼容 map_r=44）：
// P1 心灵折磨（17.5s转身直面梦魇避心灵撕裂+史诗险恶之形三联压：20s险恶遮盖/5.5码险恶之手/险恶笼罩）、
// 饥饿啃袭（魔法/全减伤压100%暗伤蓄力+离间低语异见者禁触背叛）、黑暗帝国之刃（结算蓄力+25s易伤换坦刷穿吸收）、
// 坠落（双8码圈6+6分摊压低16s粉碎层+异见错位）、史诗湮灭（200%最大生命陷阱打断条严禁抢断）、
// 弹幕射击+虚假承诺（错开团抬+辨真伪投影与史诗暗影步躲罗网H60%/M90%减速）、蜂拥（看门朝向整队横移避裂疤）、
// P2 视界之门（外场合一压迫+内场时空膨胀+5%急速）、集体记忆（100%互通打安全目标）、深渊倾注（10码外置+史诗4s8码回响）、虚空导能器（退10码避喷射按需互传）、
// 转阶段永恒的终结（奥蕾莉亚至真之箭+图拉扬至真之刃碎眸重置大招）、暮光处决（25s翻倍落锤+躲4码暮光雷霆+每2.5s清算）、
// P3 史诗天启（6人分摊螺旋星系）、末日（预分单接避战后余波）、圣光新月（进通透圣光屏障挡至暗蚀刻拿+100%被鼓舞与解救充能+12s艾泽拉斯悲泣）、
// 解救（圣光柱轰开蚀变进军缺口穿行）、永恒细丝（黑洞外侧边缘环内侧轮截防扩大加盾）、
// 星河披风（7码扇区散开+12s内光撞光/暗撞暗同色消星严禁光暗太阳熔合+史诗宇宙主义外轨切线绝不擦身玩家）、
// 吞噬世界之魂（苍穹坠落6s激光冲击波+120s易伤H+200%/M+500%换坦+躲撕裂宇宙+叠被鼓舞抢满能前斩杀）。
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
    c.faceNearestProp = [S + 1600, S + 6000];
    // 心灵撕裂裂隙带位于正南 z=+14，全团停手转身直面各自背后的菲涅尔梦魇并横步避开裂隙！
    demoLines.push({ a: S + 1400, b: S + 6800, p0: { x: -24, z: 14 }, p1: { x: 24, z: 14 }, color: 0xd946ef, width: 0.9 });
    // 4 个代表性梦魇幻影刷在队员身后 6 码处，队员 2..6s 面向梦魇直面恐惧将其驱散！
    for (const [nx, nz] of [[-12, 4], [12, 4], [-6, -2], [6, -2]]) {
      demoProps.push({ a: S + 1400, b: S + 6000, x: nx, z: nz, r: 1.35, kind: 'wraith', color: 0x9333ea, shatteredAt: S + 6000 });
    }
    if (isMythic) {
      // 史诗 6..12s 切出「险恶之形」三联压：Boss 20s 险恶遮盖盾 + 副坦 #2 迎踩 (14, -4) 5.5 码险恶之手流星 + 治疗刷险恶笼罩！
      demoProps.push({ a: S + 6200, b: S + 11600, x: 0, z: -10, r: 6.2, kind: 'dome', color: 0xa855f7 });
      demoZones.push({ a: S + 6400, b: S + 10000, x: 14, z: -4, r: 5.5, kind: 'soak', color: 0xf59e0b });
      demoOrbs.push({ a: S + 7600, b: S + 9800, x0: 14, z0: -4, x1: 14, z1: -4, y0: 22, y1: 0.6, r: 1.3, style: 'meteor' });
      c.setUnit(2, [[0, 6, -4, 100], [6400, 6, -4, 100], [9200, 14, -4, 80], [12000, 14, -4, 92]]);
      labels3d.push({ a: S + 6400, b: S + 11400, uid: 2, text: '坦02 接 5.5 码险恶之手防炸团！', color: '#fbbf24' });
    } else {
      c.placeStatic(2, 5, -4);
    }
    c.placeGroup([
      [1, -2, -4], [3, -6, 2], [4, 6, 2], [5, -12, 8], [6, 12, 8],
      [7, -18, 2], [8, 18, 2], [9, -14, -6], [10, 14, -6], [11, -4, 8], [12, 4, 8],
    ]);
    notes.push([S + 600, S + 6000, '满 100 能「心灵折磨」：17.5 秒内停手转身直面梦魇脱身！', '超时永久迷失即死，同时横步避开地面「心灵撕裂」裂隙带', 0xa855f7]);
    notes.push([S + 6000, S + 11600, isMythic ? '史诗同步「险恶之形」三联压：破 20s 盾 + 坦接 5.5 码流星 + 刷吸收！' : '直面恐惧驱散梦魇立刻回归输出，治疗覆盖折磨暗伤', isMythic ? '险恶之形为三职责联动套件（非可拉小怪），各司其职速解' : '全团保持警惕防范离间低语异见者接触', 0x34d399]);
    labels3d.push({ a: S + 1600, b: S + 6000, pos: { x: -12, z: 4 }, text: '停手转身直面梦魇脱身！', color: '#e879f9' });
  } else if (key === 'sinister_cover') {
    c.setUnit(0, [[0, 0, -8, 92], [12000, 0, -8, 86]]);
    // Boss 套 20s 险恶遮盖黑紫厚盾 -> 全团倾泻火力 9.2s 破盾归零；副坦 #2 在 (16, -2) 稳接 5.5 码险恶之手！
    demoProps.push({ a: S + 600, b: S + 9200, x: 0, z: -8, r: 6.5, kind: 'dome', color: 0x9333ea, shatteredAt: S + 9200 });
    demoWaves.push({ a: S + 9200, b: S + 10400, x: 0, z: -8, r0: 2, r1: 16, color: 0x34d399 });
    demoZones.push({ a: S + 2600, b: S + 8400, x: 16, z: -2, r: 5.5, kind: 'soak', color: 0xf59e0b });
    demoOrbs.push({ a: S + 5600, b: S + 8400, x0: 16, z0: -2, x1: 16, z1: -2, y0: 22, y1: 0.6, r: 1.3, style: 'meteor' });
    c.setUnit(2, [[0, 8, -4, 100], [5400, 16, -2, 100], [8400, 16, -2, 74], [12000, 12, -2, 92]]);
    c.placeGroup([
      [1, -2, -2], [3, -6, -2], [4, 4, -2], [5, -14, 6], [6, -6, 10],
      [7, 4, 10], [8, 12, 10], [9, -16, -6], [10, -2, 14], [11, -8, 14], [12, 6, 14],
    ]);
    notes.push([S + 600, S + 6200, '史诗险恶遮盖：20 秒内必须打碎护盾，剩余量全炸全团！', 'DPS 第一时间交小爆发倾泻护盾，绝不留残盾到期爆炸', 0xa855f7]);
    notes.push([S + 6200, S + 11600, '同期坦接 5.5 码「险恶之手」防空接 + 奶刷穿「险恶笼罩」！', '9.2 秒护盾爆碎零反伤，稳步进入魔刃与至暗之眸循环', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 9200, pos: { x: 0, z: -8 }, text: '险恶遮盖护盾 · 20s内必须打碎！', color: '#e879f9' });
    labels3d.push({ a: S + 3000, b: S + 8600, uid: 2, text: '坦02 单接 5.5 码险恶之手', color: '#fbbf24' });
  } else if (key === 'ravenous_gnaw') {
    c.setUnit(0, [[0, 0, -6, 90], [12000, 0, -6, 86]]);
    // 主坦 #1 顶前开蓝金魔法/全减伤盾压低暗伤蓄力；2 组离间低语异见者 (#3 vs #4, #5 vs #6) 清晰左右错开 >= 12 码防背叛！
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
    // 4.0s 黑暗帝国之刃劈主坦 #1（挂治疗吸收+25s饥饿啃袭易伤）-> 4.2s 副坦 #2 秒换嘲接正南 -> #1 撤侧翼，#11/#12 绿光刷穿吸收盾！
    c.setUnit(1, [[0, 0, 2, 100], [4000, 0, 2, 54], [6400, -14, 4, 72], [12000, -14, 4, 96]]);
    c.setUnit(2, [[0, 12, 2, 100], [4000, 12, 2, 100], [5400, 0, 2, 96], [12000, 0, 2, 92]]);
    c.placeGroup([
      [3, -6, -12], [4, 6, -12], [5, -14, 16], [6, 14, 16],
      [7, -18, -4], [8, 18, -4], [9, 0, 18], [10, 10, 12], [11, -8, 12], [12, 8, 10],
    ]);
    demoWaves.push({ a: S + 3800, b: S + 4800, x: 0, z: 2, r0: 1.5, r1: 8.0, color: 0xef4444 });
    demoZones.push({ a: S + 4000, b: S + 8600, uid: 1, r: 3.4, kind: 'danger', color: 0xd946ef });
    demoLines.push({ a: S + 4400, b: S + 8600, p0: { uid: 11 }, p1: { uid: 1 }, color: 0x34d399, width: 0.36 });
    notes.push([S + 600, S + 4800, '黑暗帝国之刃：结算物理+此前 100% 蓄力暗伤 + 治疗吸收盾！', '同时叠加 25 秒「饥饿啃袭易伤」，不立刻换坦下轮蓄力必秒坦', 0xef4444]);
    notes.push([S + 4800, S + 11600, '大刀落地瞬间坦 #02 秒换嘲 · 治疗第一时间单刷穿透吸收盾！', '换坦跑位注意避开场中离间低语异见队友', 0x34d399]);
    labels3d.push({ a: S + 4000, b: S + 9200, uid: 1, text: '中吸收盾+25s易伤 · 撤出速刷穿！', color: '#ef4444' });
    labels3d.push({ a: S + 4200, b: S + 11200, uid: 2, text: '坦02 立刻换嘲接稳首领', color: '#38bdf8' });
  } else if (key === 'plummet') {
    c.setUnit(0, [[0, 0, -14, 82], [12000, 0, -14, 78]]);
    // 左右双 8 码绿圈 (-14, 6) 与 (+14, 6) 圆心距 28 码绝不重叠；全团严格 6+6 进圈，异见者在圈内对角错位 >= 6 码！
    const left6 = [[1, -18, 4], [3, -10, 4], [5, -18, 9], [7, -10, 9], [9, -14, 2], [11, -14, 10]];
    const right6 = [[2, 18, 4], [4, 10, 4], [6, 18, 9], [8, 10, 9], [10, 14, 2], [12, 14, 10]];
    [...left6, ...right6].forEach(([uid, x, z]) => {
      c.setUnit(uid, [[0, x * 0.45, z - 8, 100], [4200, x, z, 100], [7600, x, z, 78], [12000, x, z, 94]]);
    });
    demoZones.push({ a: S + 1000, b: S + 7600, x: -14, z: 6, r: 8.0, kind: 'soak', color: 0x4df5a8 });
    demoZones.push({ a: S + 1000, b: S + 7600, x: 14, z: 6, r: 8.0, kind: 'soak', color: 0x4df5a8 });
    demoOrbs.push({ a: S + 5000, b: S + 7500, x0: -14, z0: 6, x1: -14, z1: 6, y0: 24, y1: 0.6, r: 1.8, color: 0xa855f7, style: 'void' });
    demoOrbs.push({ a: S + 5000, b: S + 7500, x0: 14, z0: 6, x1: 14, z1: 6, y0: 24, y1: 0.6, r: 1.8, color: 0xa855f7, style: 'void' });
    notes.push([S + 600, S + 7500, '至暗之眸「坠落」：双 8 码圈严格 6+6 均匀分摊压低粉碎层数！', '两圈严禁重叠，人数越多 16 秒（每 2 秒一跳）粉碎流血层数越低', 0x4df5a8]);
    notes.push([S + 7500, S + 11600, '圈内离间异见者对角错位防背叛 · 治疗稳抬 16 秒粉碎流血！', '落地接稳双圈后迅速回归正常阵型', 0x34d399]);
    labels3d.push({ a: S + 1400, b: S + 7600, pos: { x: -14, z: 6 }, text: '左组 6 人进 8 码（异见对角错位）', color: '#4df5a8' });
    labels3d.push({ a: S + 1400, b: S + 7600, pos: { x: 14, z: 6 }, text: '右组 6 人进 8 码分摊', color: '#4df5a8' });
  } else if (key === 'annihilate') {
    c.setUnit(0, [[0, 0, -14, 78], [12000, 0, -14, 74]]);
    // 史诗至暗之眸 (-16, -2) 锁定远06 (+14, 8) 充能 200% 最大生命激光（陷阱打断条：打断也会直接射！），#6 开金色无敌穹顶硬吃，其余全团让开通道！
    demoProps.push({ a: S, b: S + 11800, x: -16, z: -2, r: 2.2, kind: 'wraith', color: 0xd946ef });
    demoBeams.push({ a: S + 1200, lockAt: S + 6800, fireStart: S + 7500, fireEnd: S + 10800, x0: -16, z0: -2, x1: 14, z1: 8, width: 1.25, color: 0xd946ef, warnColor: 0xef4444 });
    demoProps.push({ a: S + 5600, b: S + 10800, x: 14, z: 8, r: 3.2, kind: 'dome', color: 0xfbbf24 });
    c.setUnit(6, [[0, 6, 12, 100], [3600, 14, 8, 100], [12000, 14, 8, 92]]);
    c.placeGroup([
      [1, -2, -8], [2, 4, -8], [3, -6, -12], [4, 6, -12],
      [5, -8, 14], [7, 0, 18], [8, 10, 20], [9, -16, 14], [10, 16, -8], [11, 2, -18], [12, 8, -16],
    ]);
    notes.push([S + 600, S + 7400, '史诗「湮灭」200% 最大生命蒸发激光：严禁交普通打断！', '这是陷阱打断条：读完或被打断都会当场发射，抢断会害死队友！', 0xef4444]);
    notes.push([S + 7400, S + 11600, '被锁定者交无敌/免死 + 治疗给足外减硬吃 · 队友让开激光线！', '给被锁队员留出充能反应时间，稳稳保活', 0xfbbf24]);
    labels3d.push({ a: S + 1200, b: S + 7500, pos: { x: -16, z: -2 }, text: '陷阱打断条！严禁抢断湮灭！', color: '#ef4444' });
    labels3d.push({ a: S + 4400, b: S + 10800, uid: 6, text: '远06 开无敌/免死+外减硬吃！', color: '#fbbf24' });
  } else if (key === 'barrage_promises') {
    c.setUnit(0, [[0, 0, -14, 74], [12000, 0, -14, 70]]);
    // 0..5s 弹幕射击全团飞弹+治疗大抬；5..12s 虚假承诺（2假1真投影；史诗 6.5s 真投影暗影步瞬移至东侧放罗网波浪），全团识破横撤至西侧零中波！
    demoWaves.push({ a: S + 800, b: S + 2400, x: 0, z: -14, r0: 2, r1: 32, color: 0xa855f7 });
    demoWaves.push({ a: S + 2600, b: S + 4200, x: 0, z: -14, r0: 2, r1: 32, color: 0xa855f7 });
    // 3 投影：左假 (-18, 2) 6.5s 消散；真投影在东 (+18, 2)（史诗由北瞬移至东）于 8.5s 朝南释放宽幅罗网波浪覆盖东半场 x>=+6！
    demoProps.push({ a: S + 5000, b: S + 6800, x: -18, z: 2, r: 1.5, kind: 'wraith', color: 0x60d5ff, shatteredAt: S + 6800 });
    demoProps.push({ a: S + 5000, b: S + 11600, x: 18, z: -6, xEnd: 18, zEnd: 2, r: 1.65, kind: 'wraith', color: 0xd946ef });
    demoZones.push({ a: S + 8200, b: S + 11600, x: 16, z: 12, r: 11.0, kind: 'danger', color: 0xd946ef });
    // 全团 12 人在 6.5..8.2s 识破真投影，全部横移撤至西侧安全区 (x <= -4，距东侧罗网区 >= 9 码！)
    const team = [
      [1, 0, -6, -12, -6], [2, 6, -6, -8, -6], [3, 4, 2, -14, 2], [4, 10, 2, -10, 2],
      [5, 8, 8, -16, 8], [6, 14, 10, -10, 10], [7, 12, 16, -14, 16], [8, 4, 14, -18, 14],
      [9, 16, 6, -6, 6], [10, 2, 10, -12, 12], [11, 8, 14, -8, 14], [12, 12, 6, -6, 12],
    ];
    team.forEach(([uid, x0, z0, x1, z1]) => {
      c.setUnit(uid, [[0, x0, z0, 100], [5800, x0, z0, 86], [8000, x1, z1, 90], [12000, x1, z1, 96]]);
    });
    notes.push([S + 600, S + 5000, '弹幕射击 + 至高威权：错开群疗大抬，全员交个人减伤！', '紧接着进入「虚假承诺」（15 秒暗伤 + 萨拉塔斯真假投影放罗网）', 0xa855f7]);
    notes.push([S + 5000, S + 11600, isMythic ? '史诗暗影步「眼见为实」：识破真投影躲 90% 减速罗网（6秒）！' : '英雄欺诈真假投影：辨明真投影横撤躲 60% 减速罗网（4秒）！', '全团识破东侧真投影提前撤至西侧安全区零中减速', 0x34d399]);
    labels3d.push({ a: S + 6800, b: S + 11600, pos: { x: 18, z: 2 }, text: isMythic ? '暗影步真投影 · 90%减速罗网！' : '真投影 · 躲60%减速罗网！', color: '#ef4444' });
  } else if (key === 'swarm') {
    c.setUnit(0, [[0, 0, -10, 70], [4200, 14, -10, 68], [12000, 14, -10, 64]]);
    // 北侧 (-6, -24) 洞开巨大虚空传送门 -> 沿着 x=-6 宽 12 码通道 (x∈[-12, 0]) 涌出蜂拥大军并烙出裂疤；全团 12 人提前同步东移至 x >= +10（距通道中心 >= 16 码！）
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
    notes.push([S + 5800, S + 11600, '全团东撤让出走廊绝不回踩裂疤 · 横移时保离间异见间距！', '稳住 P1 末段进入 P2 视界之门', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 11200, pos: { x: -6, z: -24 }, text: '蜂拥传送门 · 整队东移让出通道', color: '#e879f9' });
  } else if (key === 'horizon_gate') {
    c.setUnit(0, [[0, 0, -18, 60], [12000, 0, -18, 56]]);
    demoProps.push({ a: S, b: S + 11600, x: 0, z: -2, r: 3.0, kind: 'portal' });
    demoProps.push({ a: S + 6400, b: S + 11800, x: 0, z: -14, r: 2.1, kind: 'wraith', color: 0xa855f7 });
    demoLines.push({ a: S + 6600, b: S + 11600, p0: { x: -16, z: -16 }, p1: { x: 16, z: -16 }, color: 0xfbbf24, width: 0.4 });
    for (let uid = 1; uid <= 12; uid++) {
      const ox = ((uid % 4) - 1.5) * 6;
      const oz = 14 + Math.floor((uid - 1) / 4) * 5;
      c.setUnit(uid, [[0, ox, oz, 100], [3600, ox * 0.5, 4, 100], [6800, ox * 0.9, -6 - (uid <= 2 ? 4 : 0), 92], [12000, ox * 0.9, -6 - (uid <= 2 ? 4 : 0), 88]]);
    }
    notes.push([S + 600, S + 6200, 'P2 坠入黑暗：外场萨拉塔斯「与世界之魂合一」加速飞升！', '全团速穿「视界之门」进内场迎战 6 段黑暗追忆解救家族', 0xa855f7]);
    notes.push([S + 6200, S + 11600, '内场「时空膨胀」每秒宇宙伤 + 提高 5% 急速 · 抢杀追忆！', '借急速加成尽快斩断永恒锁链，绝不让外场飞升超时', 0x38bdf8]);
    labels3d.push({ a: S + 800, b: S + 6800, pos: { x: 0, z: -2 }, text: '穿视界之门入内场（+5%急速）', color: '#c084fc' });
  } else if (key === 'collective_mem') {
    c.setUnit(0, [[0, 14, -4, 54], [12000, 14, -4, 42]]);
    // 左回忆 (-16,-4) 周围布满紫红高危圈，右回忆 (+14,-4) 开阔安全，两者 100% 伤害互通金紫光链相连；全团 100% 在右半场集火！
    demoProps.push({ a: S, b: S + 11800, x: -16, z: -4, r: 2.1, kind: 'wraith', color: 0xef4444 });
    demoZones.push({ a: S, b: S + 11800, x: -16, z: -4, r: 10.5, kind: 'danger', color: 0xef4444 });
    demoProps.push({ a: S, b: S + 11800, x: 14, z: -4, r: 2.1, kind: 'wraith', color: 0x34d399 });
    demoLines.push({ a: S + 400, b: S + 11600, p0: { x: -16, z: -4 }, p1: { x: 14, z: -4 }, color: 0xfbbf24, width: 0.6 });
    c.placeGroup([
      [1, 14, 2], [2, 18, 0], [3, 10, -2], [4, 14, -10],
      [5, 6, 6], [6, 12, 10], [7, 18, 10], [8, 22, 4], [9, 6, -8], [10, 20, -10], [11, 10, 14], [12, 16, 14],
    ]);
    notes.push([S + 600, S + 6000, '集体记忆：所有黑暗追忆 100% 伤害互通，同生共死！', '左侧回忆区高危机制密布，硬穿过去白白掉血减员', 0xfbbf24]);
    notes.push([S + 6000, S + 11600, '全团锁死右侧最安全可达目标集火 → 同步打穿全部追忆！', '利用共享伤害零风险压血，高效推进 P2 进程', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 11200, pos: { x: 0, z: -4 }, text: '100% 伤害互通 · 挑安全目标集火！', color: '#fbbf24' });
  } else if (key === 'abyssal_infusion') {
    c.setUnit(0, [[0, 0, -10, 48], [12000, 0, -10, 44]]);
    // 点名 #5/#6 挂 10 码深渊倾注跑向东西边缘 (-26, 6) / (+26, 6) 放虚空导能器（距大团 >= 16 码！）；史诗 6..10s 爆 4s 8 码深渊回响，#5/#6 放完立刻撤回至 (-14, 12)/(+14, 12)（距导能器 >= 13 码 > 10 码！）
    c.setUnit(5, [[0, -8, 4, 100], [4600, -26, 6, 86], [6200, -26, 6, 80], [8800, -12, 14, 92], [12000, -12, 14, 96]]);
    c.setUnit(6, [[0, 8, 4, 100], [4600, 26, 6, 86], [6200, 26, 6, 80], [8800, 12, 14, 92], [12000, 12, 14, 96]]);
    c.placeGroup([[1, -2, -4], [2, 3, -4], [3, -5, -8], [4, 5, -8], [7, -6, 6], [8, 6, 6], [9, 0, 12], [10, 0, -16], [11, -4, 12], [12, 4, 12]]);
    demoZones.push({ a: S + 800, b: S + 6000, uid: 5, r: 10.0, kind: 'void', color: 0xa855f7 });
    demoZones.push({ a: S + 800, b: S + 6000, uid: 6, r: 10.0, kind: 'void', color: 0xa855f7 });
    demoProps.push({ a: S + 6000, b: S + 11800, x: -26, z: 6, r: 1.5, kind: 'matrix', color: 0xc084fc });
    demoProps.push({ a: S + 6000, b: S + 11800, x: 26, z: 6, r: 1.5, kind: 'matrix', color: 0xc084fc });
    if (isMythic) {
      demoZones.push({ a: S + 6000, b: S + 10000, x: -26, z: 6, r: 8.0, kind: 'danger', color: 0xef4444 });
      demoZones.push({ a: S + 6000, b: S + 10000, x: 26, z: 6, r: 8.0, kind: 'danger', color: 0xef4444 });
    }
    notes.push([S + 600, S + 6000, '深渊倾注：6 秒每秒炸 10 码 → 结束落地化作「虚空导能器」', '点名者立刻出人群放外围空位，绝不堵反拉暴食之丝的通道', 0xa855f7]);
    notes.push([S + 6000, S + 11600, isMythic ? '史诗 4 秒后爆 8 码「深渊回响」· 放完立刻疾跑撤出 >=10 码！' : '导能器落地立刻撤出 10 码安全区，等待按需传送使用', '治疗保住 6 秒点名持续宇宙掉血', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 6200, uid: 5, text: '远05 带10码圈放外围空地！', color: '#c084fc' });
    if (isMythic) labels3d.push({ a: S + 6200, b: S + 10200, pos: { x: -26, z: 6 }, text: '史诗4s 8码深渊回响 · 速撤>10码！', color: '#ef4444' });
  } else if (key === 'void_conduit') {
    c.setUnit(0, [[0, 0, -12, 44], [12000, 0, -12, 40]]);
    // 2 座导能器 (-22, 6) 与 (+22, 6)：0..6.5s 开启炸 10 码 + 喷射射线，全团全部在 11 码外且避射线；7.5s 暴食之丝强吸，#3 主动进左门瞬间传至右门安全脱身！
    demoProps.push({ a: S, b: S + 11800, x: -22, z: 6, r: 1.6, kind: 'matrix', color: 0x38bdf8 });
    demoProps.push({ a: S, b: S + 11800, x: 22, z: 6, r: 1.6, kind: 'matrix', color: 0xc084fc });
    demoZones.push({ a: S + 1000, b: S + 6200, x: -22, z: 6, r: 10.0, kind: 'danger', color: 0xa855f7 });
    demoZones.push({ a: S + 1000, b: S + 6200, x: 22, z: 6, r: 10.0, kind: 'danger', color: 0xa855f7 });
    demoBeams.push({ a: S + 2000, fireStart: S + 3200, fireEnd: S + 6200, x0: -22, z0: 6, x1: -22, z1: -22, width: 0.85, color: 0xd946ef });
    demoBeams.push({ a: S + 2000, fireStart: S + 3200, fireEnd: S + 6200, x0: 22, z0: 6, x1: 22, z1: -22, width: 0.85, color: 0xd946ef });
    demoLines.push({ a: S + 7600, b: S + 10400, p0: { x: -22, z: 6 }, p1: { x: 22, z: 6 }, color: 0x38bdf8, width: 0.45 });
    c.setUnit(3, [[0, -6, 6, 100], [6400, -6, 6, 100], [8000, -21, 6, 94], [8400, 18, 6, 94], [12000, 14, 4, 98]]);
    c.placeGroup([[1, -2, -6], [2, 3, -6], [4, 4, -2], [5, -6, 14], [6, 6, 14], [7, 0, 18], [8, -8, -4], [9, 8, -4], [10, 0, 4], [11, -4, 10], [12, 4, 10]]);
    notes.push([S + 600, S + 6400, '虚空导能器：开启炸 10 码并喷射碎片击退 · 全员先撤出 10 码！', '垂直侧步避开导能器喷射直线，切勿在爆发期误触传送', 0xd946ef]);
    notes.push([S + 6400, S + 11600, '需要跨场对抗「暴食之丝」拉扯时，再主动跨入导能器互传！', '善用双向传送瞬间脱离强吸，稳步击穿追忆', 0x38bdf8]);
    labels3d.push({ a: S + 7600, b: S + 11200, uid: 3, text: '按需跨入导能器 → 瞬传对侧脱险！', color: '#38bdf8' });
  } else if (key === 'eternity_end') {
    c.setUnit(0, [[0, 0, -10, 40], [12000, 0, -10, 40]]);
    // 奥蕾莉亚银箭 + 图拉扬圣刃交叉击穿至暗之眸 -> 7s 回归现实全团金环重置大招冷却！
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
    notes.push([S + 600, S + 6800, '永恒的终结：斩断永恒锁链 → 奥蕾莉亚至真之箭 + 图拉扬至真之刃碎眸！', '摧毁至暗之眸回归现实，立刻重置全团所有主要大招冷却！', 0xfbbf24]);
    notes.push([S + 6800, S + 11600, '落地迅速围拢中场核对大招 · 迎接 25 秒「暮光处决」翻倍爆发窗！', '治疗提前抬满血线准备应对每 2.5 秒清算暮光伤', 0x34d399]);
    labels3d.push({ a: S + 3800, b: S + 7200, pos: { x: 0, z: -10 }, text: '家族合力碎眸 · 重置全团大招冷却！', color: '#fbbf24' });
  } else if (key === 'twilight_exec') {
    c.setUnit(0, [[0, 0, -6, 40], [9500, 0, -6, 28], [10000, 0, -6, 16], [12000, 0, -6, 15]]);
    // 奥蕾莉亚紫束+图拉扬金束增效 -> 天降暮光处决巨锤 (0,-6) 25s 蓄力，9.5s 砸落追加 100% 总伤！地面 3 处 4 码暮光雷霆全团灵巧避开 (>=5.5码)！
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
    notes.push([S + 600, S + 6400, '暮光处决（25 秒巨锤）：落锤追加期间总伤的 100%（伤害翻倍）！', '若输出不足将触发「萨拉塔斯挣脱」狂怒灭团，大招尽早交在前段', 0xfbbf24]);
    notes.push([S + 6400, S + 11600, '小步躲开 4 码「暮光雷霆」· 治疗覆每 2.5 秒「清算」暮光团伤！', '巨锤轰落瞬间双倍结算打穿血线，进军 P3 蚀变女皇', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 9800, pos: { x: 0, z: -6 }, text: '25秒暮光巨锤 · 落锤追加100%总伤！', color: '#fbbf24' });
  } else if (key === 'apocalypse') {
    c.setUnit(0, [[0, 0, -14, 34], [12000, 0, -14, 30]]);
    // 史诗天启螺旋星系 (0, 8) r=7 码 -> 预排 6 人小组 (#3,#4,#5,#6,#7,#11) 齐进中心 <= 5 码分摊，与单接末日 (-20, 6) 相距 20 码清晰区分！
    const grp6 = [[3, -3, 6], [4, 3, 6], [5, -3, 10], [6, 3, 10], [7, 0, 8], [11, 0, 11]];
    grp6.forEach(([uid, x, z]) => c.setUnit(uid, [[0, x * 2, z - 8, 100], [4400, x, z, 100], [7600, x, z, 72], [12000, x, z, 94]]));
    c.placeGroup([[1, -2, -8], [2, 4, -8], [8, -20, 6], [9, 18, 2], [10, 16, 12], [12, 10, 16]]);
    demoZones.push({ a: S + 1000, b: S + 7600, x: 0, z: 8, r: 7.0, kind: 'soak', color: 0x4df5a8 });
    demoOrbs.push({ a: S + 4400, b: S + 7500, x0: 0, z0: 8, x1: 0, z1: 8, y0: 26, y1: 0.8, r: 2.2, color: 0xa855f7, style: 'void' });
    demoZones.push({ a: S + 1600, b: S + 8000, x: -20, z: 6, r: 4.0, kind: 'holy', color: 0xfbbf24 });
    notes.push([S + 600, S + 7500, '史诗 P3「天启」螺旋星系：预排 6 人小组齐进落点分摊！', '单人硬吃必死、漏接则全团吃满巨伤，与单接「末日」严格区分', 0x4df5a8]);
    notes.push([S + 7500, S + 11600, '星系落地瞬间交团减群抬 · 旁侧同步安排专人单接「末日」', '稳住 P3 开场飞升压力，准备进入圣光新月', 0x34d399]);
    labels3d.push({ a: S + 1400, b: S + 7800, pos: { x: 0, z: 8 }, text: '史诗天启星系 · 6人小组齐进分摊！', color: '#4df5a8' });
    labels3d.push({ a: S + 1800, b: S + 8200, uid: 8, text: '远08 单接末日陨石', color: '#fbbf24' });
  } else if (key === 'doom') {
    c.setUnit(0, [[0, 0, -14, 30], [12000, 0, -14, 26]]);
    // 2 处 4 码末日陨石 (-14, 6) 与 (+14, 6) 由 #5/#6 精准单接 @6.5s -> 落地后四散 6 枚战后余波恒星残骸，全团沿安全夹缝躲球 (>=3.5码)！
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
    notes.push([S + 600, S + 6600, '末日：预分单人承接暗黑陨石（空接炸全团！）', '提前分好主接与替补，绝不赌临场反应', 0xfbbf24]);
    notes.push([S + 6600, S + 11600, '落地向四周发射「战后余波」恒星残骸 · 全团穿插躲球！', '治疗第一时间抬稳单接陨石队员的高额掉血', 0x34d399]);
    labels3d.push({ a: S + 1200, b: S + 6600, uid: 5, text: '远05 站稳中心单接末日！', color: '#fbbf24' });
  } else if (key === 'light_crescent') {
    c.setUnit(0, [[0, 0, -16, 24], [12000, 0, -16, 20]]);
    // 外围紫黑至暗蚀刻暗潮合拢，东南 (8, 8) 撑起半径 10 码通透圣光新月屏障 -> 全团 12 人 100% 冲进罩内拿 +100% 被鼓舞与解救充能！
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
    notes.push([S + 600, S + 6400, '至暗蚀刻全场清场逼近 · 全团速进「圣光新月」通透屏障保命！', '罩内获得可叠加「被鼓舞 +100% 伤害」与 1 层「解救」充能', 0xfbbf24]);
    notes.push([S + 6400, S + 11600, '叠高「被鼓舞」是 P3 斩杀关键 · 治疗覆盖 12 秒艾泽拉斯悲泣火伤！', '拿好解救充能，准备轰开紧接着的蚀变进军队列', 0x34d399]);
    labels3d.push({ a: S + 1000, b: S + 11400, pos: { x: 8, z: 8 }, text: '圣光新月 · 保命+叠100%被鼓舞+解救！', color: '#fbbf24' });
  } else if (key === 'deliverance') {
    c.setUnit(0, [[0, 0, -18, 20], [12000, 0, -18, 16]]);
    // 场北横向排开 5 个蚀变进军虚空单位匀速南推 (z:-12->+12)，#5 于 4.6s 砸下「解救」金色圣光柱轰碎中间 2 个清出宽 14 码缺口，全团沿正中安全北穿！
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
    // 内黑洞无尽之喉 r=11 + 外沿黑暗之环 r=36..44；3 条永恒细丝从外环射向黑洞，1 组 (#3,#5,#7) 在 r=22 截停至 6.8s 减速高撤出，2 组 (#4,#6,#8) 接棒截停！
    demoProps.push({ a: S, b: S + 11900, x: 0, z: 0, r: 11.0, kind: 'blackhole', color: 0x9333ea });
    demoWaves.push({ a: S, b: S + 11900, x: 0, z: 0, r0: 37, r1: 37.2, color: 0xef4444 });
    const angs = [0, 2.094, 4.188];
    const g1 = [3, 5, 7], g2 = [4, 6, 8];
    angs.forEach((a, i) => {
      const ox = Math.cos(a) * 36, oz = Math.sin(a) * 36;
      const ix = Math.cos(a) * 22, iz = Math.sin(a) * 22;
      const sx1 = Math.cos(a + 0.35) * 23, sz1 = Math.sin(a + 0.35) * 23;
      const sx2 = Math.cos(a - 0.35) * 23, sz2 = Math.sin(a - 0.35) * 23;
      // 细丝物理截停在 r=22 截丝队员处（绝不流入 r=11 黑洞！）
      demoBeams.push({ a: S + 1200, fireStart: S + 1600, fireEnd: S + 11600, x0: ox, z0: oz, x1: ix, z1: iz, width: 0.6, color: 0x38bdf8 });
      c.setUnit(g1[i], [[0, ix, iz, 100], [6600, ix, iz, 70], [7800, sx1, sz1, 84], [12000, sx1, sz1, 94]]);
      c.setUnit(g2[i], [[0, sx2, sz2, 100], [6000, sx2, sz2, 100], [7000, ix, iz, 94], [12000, ix, iz, 78]]);
    });
    c.placeGroup([[1, -18, -14], [2, 18, -14], [9, 0, -24], [10, 0, 24], [11, -18, 16], [12, 18, 16]]);
    notes.push([S + 600, S + 6600, '无尽之喉内黑洞 + 黑暗之环外焚化 · 全团守中间安全走廊！', '永恒细丝流入黑洞会扩大事件视界并加盾，必须外侧截停', 0x38bdf8]);
    notes.push([S + 6600, S + 11600, '截丝每 0.5 秒掉血叠减速 · 1 组层高撤出，2 组无缝接棒！', '严禁越过黑洞视界或贴外缘焚化环，治疗强抬截丝队员', 0x34d399]);
    labels3d.push({ a: S + 1600, b: S + 6800, uid: 3, text: '1组外侧截丝 · 减速高立刻换人！', color: '#38bdf8' });
    labels3d.push({ a: S + 6800, b: S + 11400, uid: 4, text: '2组无缝接棒截停防黑洞扩大', color: '#34d399' });
  } else if (key === 'cloak_stars') {
    c.setUnit(0, [[0, 0, -14, 10], [12000, 0, -14, 7]]);
    // 12 人按扇区严格 >= 8.5 码散开吃 3.5s 7 码爆发；随后 4..8.5s 示范：
    // 左侧光+光 (#5/#7 金焰被遗忘的太阳) 在两人中点 (-14, 6) 外轨相撞安全湮灭；
    // 右侧暗+暗 (#6/#8 紫暗遗忘星群) 在两人中点 (+14, 6) 外轨相撞安全湮灭；
    // 光暗全程隔离 >= 22 码（严禁异色太阳熔合！），史诗外轨撞点距玩家肉身 >= 3.2 码（严防宇宙主义撞人秒杀！）
    const spread12 = [
      [1, -5, -8], [2, 5, -8], [3, -24, -6], [4, 24, -6],
      [5, -19, 6], [7, -9, 6], [6, 9, 6], [8, 19, 6],
      [9, -18, 18], [10, 18, 18], [11, -5, 18], [12, 5, 18],
    ];
    spread12.forEach(([uid, x, z]) => {
      c.setUnit(uid, [[0, x, z, 100], [3600, x, z, 86], [12000, x, z, 96]]);
      demoZones.push({ a: S + 1000, b: S + 3600, uid, r: 3.5, kind: 'void', color: 0xa855f7, fill: false });
    });
    // 左光+光外轨相向于 (-14, 6) 湮灭 @8.5s（距 #5(-19,6)/#7(-9,6) 均为 5 码 > 2.2 码！）
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: -19, z0: 10, x1: -14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xfbbf24, style: 'solar' });
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: -9, z0: 2, x1: -14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xfbbf24, style: 'solar' });
    demoWaves.push({ a: S + 8500, b: S + 9600, x: -14, z: 6, r0: 1, r1: 6, color: 0x34d399 });
    // 右暗+暗外轨相向于 (+14, 6) 湮灭 @8.5s
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: 9, z0: 2, x1: 14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xa855f7, style: 'void' });
    demoOrbs.push({ a: S + 4000, b: S + 8500, x0: 19, z0: 10, x1: 14, z1: 6, y0: 2.0, y1: 2.0, r: 1.25, color: 0xa855f7, style: 'void' });
    demoWaves.push({ a: S + 8500, b: S + 9600, x: 14, z: 6, r0: 1, r1: 6, color: 0x34d399 });

    notes.push([S + 600, S + 4200, '星河披风：先分扇区 7 码散开，随后 12 秒内必须消掉环绕天体！', '超时爆致命超级新星；只能光撞光、暗撞暗，严禁光暗「太阳熔合」', 0xfbbf24]);
    notes.push([S + 4200, S + 11600, isMythic ? '史诗「宇宙主义」天体撞玩家即秒杀！仅借外轨切线同色对撞湮灭' : '同色两人靠拢让外轨光撞光/暗撞暗安全湮灭，异色严格隔离！', '全团零误碰异色与肉身，平安进入最后斩杀', 0x34d399]);
    labels3d.push({ a: S + 4200, b: S + 9400, pos: { x: -14, z: 6 }, text: '光撞光安全湮灭（禁碰暗星！）', color: '#fbbf24' });
    labels3d.push({ a: S + 4200, b: S + 9400, pos: { x: 14, z: 6 }, text: isMythic ? '暗撞暗外轨对撞 · 禁擦身玩家！' : '暗撞暗安全湮灭', color: '#c084fc' });
  } else {
    // devour_worldsoul：苍穹坠落 6s 轨道激光 + 时空冲击波 + 120s 苍穹之击 (H +200% / M +500%) 换坦 + 躲撕裂宇宙裂隙 + 叠被鼓舞极限斩杀！
    c.setUnit(0, [[0, 0, -10, 7], [10800, 0, -10, 0], [12000, 0, -10, 0]]);
    c.setUnit(1, [[0, -6, -4, 100], [4200, -6, -4, 62], [6200, -18, -6, 82], [12000, -18, -6, 96]]);
    c.setUnit(2, [[0, 10, -4, 100], [4200, 10, -4, 100], [5400, 0, -3, 94], [12000, 0, -3, 90]]);
    c.placeGroup([[3, -4, 2], [4, 4, 2], [5, -10, 8], [6, 10, 8], [7, -14, 14], [8, 14, 14], [9, 0, 14], [10, -8, 18], [11, 8, 18], [12, 0, 8]]);
    demoBeams.push({ a: S + 800, fireStart: S + 1200, fireEnd: S + 4400, x0: -6, z0: -4, x1: -6, z1: -3.6, y: 20, width: 1.3, color: 0x38bdf8 });
    demoWaves.push({ a: S + 2000, b: S + 4200, x: -6, z: -4, r0: 2, r1: 28, color: 0x38bdf8 });
    // 撕裂宇宙致命裂隙位于远东 (+22, 0) 安全避让
    demoLines.push({ a: S + 4600, b: S + 10600, p0: { x: 22, z: -18 }, p1: { x: 22, z: 20 }, color: 0xef4444, width: 1.0 });
    demoZones.push({ a: S + 6000, b: S + 11400, x: 0, z: 6, r: 12.0, kind: 'holy', color: 0xfbbf24, fill: false });
    notes.push([S + 600, S + 5600, isMythic ? '苍穹坠落：6s 激光+冲击波，挂 120s +500% 史诗易伤立刻换坦！' : '苍穹坠落：6s 激光+冲击波，挂 120s +200% 易伤立刻换坦！', '同步躲开致命「撕裂宇宙」裂隙，绝不贪输出减员', 0x38bdf8]);
    notes.push([S + 5600, S + 11600, '满 100 能「吞噬世界之魂」硬狂暴！凭多层被鼓舞极限斩杀！', '全团交光所有剩余爆发与大减，抢在能量满百前击杀萨拉塔斯！', 0xfbbf24]);
    labels3d.push({ a: S + 1200, b: S + 6000, uid: 1, text: isMythic ? '120s +500%苍穹之击 · 秒换坦！' : '120s +200%苍穹之击 · 秒换坦！', color: '#ef4444' });
    labels3d.push({ a: S + 6600, b: S + 11200, pos: { x: 0, z: -10 }, text: '抢满 100 能前叠被鼓舞斩杀！', color: '#fbbf24' });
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
      1315507: ['虚假承诺', 0xd946ef],
      1321384: ['蜂拥', 0xa855f7],
      1315618: ['暮光处决', 0xfbbf24],
      1315646: ['圣光新月', 0xffe484],
      1329567: ['无尽之喉', 0x9333ea],
      1315628: ['星河披风', 0xfbbf24],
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
  if (key === 'plummet' || key === 'collective_mem' || key === 'abyssal_infusion') {
    return { x: 0, y: 1.8, z: 4, yaw: 0, pitch: 0.84, dist: 58 };
  }
  return { x: 0, y: 1.8, z: 2, yaw: 0, pitch: 0.80, dist: 52 };
}
