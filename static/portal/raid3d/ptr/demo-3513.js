// 3513 基希克斯（基希克斯破封）独立机制沙盘（英雄 12 章 / 史诗 13 章）
// 100% 对齐 raid_replays.json 章节顺序：史诗在 ch[8] 新增「黑暗中的熄灭」，后续 ch[9..12] 对应英雄 ch[8..11]。
import {
  clamp,
  createSlotContext,
  finalizeBossDemoData,
} from './demo-helpers.js?v=3';

const BOOK_3513 = {
  1301511: ['虚空虫群', '#a855f7'],
  1302884: ['烈毒咆哮', '#84cc16'],
  1304424: ['熄灭', '#fbbf24'],
  1304930: ['黑暗毁灭', '#f43f5e'],
  1302951: ['窒息黑暗', '#7c3aed'],
  1303406: ['深渊攫取', '#ec4899'],
  1303169: ['神圣光辉', '#fde047'],
  1301479: ['八重蚀日', '#c084fc'],
  1308873: ['虚无之门', '#9333ea'],
  1318467: ['湮消', '#f59e0b'],
};

function canonicalSlot(slot, isMythic) {
  if (isMythic) return slot; // 0..12
  return slot >= 8 ? slot + 1 : slot; // 英雄跳过 M 专属 ch[8]「黑暗中的熄灭」
}

function makeSlotConfig(slot, isMythic) {
  const ctx = createSlotContext(slot);
  const { S, setUnit, placeStatic, placeGroup } = ctx;
  const kind = canonicalSlot(slot, isMythic);

  // ── 0: 虚空虫群 · 双坦拉开首领与亚基（防统帅威仪减伤覆盖），输出跟副坦转火
  if (kind === 0) {
    setUnit(0, [[0, -6, -6, 98], [3200, -16, -8, 96], [12000, -16, -8, 93]]);
    setUnit(1, [[0, -6, 4, 98], [3200, -16, 2, 92], [12000, -16, 2, 90]]);
    setUnit(2, [[0, 6, 4, 98], [3200, 15, 6, 92], [12000, 15, 6, 88]]);
    // 近战/远程全部跟副坦集火右侧亚基虫群
    [[3, 12, 2], [4, 12, 10], [5, 8, 16], [6, 16, 18], [7, 2, 18], [8, 12, 20],
     [9, 4, 22], [10, 18, 14], [11, 0, 10], [12, 6, 12]].forEach(([u, x, z]) => placeStatic(u, x, z, 96));
    ctx.casts.push([S + 1400, S + 7600, 1301511, 0, 0, '', '基希克斯']);
    ctx.demoZones.push({ a: S + 1400, b: S + 11600, x: -16, z: -8, r: 13, kind: 'arcane', color: 0xa855f7 });
    ctx.demoProps.push({ a: S + 1200, b: S + 11400, x: 18, z: 6, r: 2.5, kind: 'add', color: 0xc084fc, shatteredAt: S + 10800 });
    ctx.demoProps.push({ a: S + 1200, b: S + 10600, x: 20, z: 11, r: 2.3, kind: 'add', color: 0xa78bfa, shatteredAt: S + 10000 });
    ctx.labels3d.push({ a: S + 1600, b: S + 11200, pos: [-16, 6.2, -8], text: '主坦拉开首领 · 避开统帅减伤圈', color: '#c084fc' });
    ctx.labels3d.push({ a: S + 2000, b: S + 10800, pos: [18, 4.4, 8], text: '跟副坦集火亚基虫群', color: '#5ef9d8' });
  }

  // ── 1: 烈毒咆哮 · 肠胃反应 · 巨虫背对人群喷毒，错开处理自爆甲虫 ──────────
  else if (kind === 1) {
    placeStatic(0, -14, -10, 92);
    placeStatic(1, -14, 0, 94);
    placeStatic(2, 10, -2, 92);
    // 巨虫在 (10, -8) 朝右外侧 (+X) 喷出烈毒咆哮，所有近战/远程在巨虫侧后方 (-X/+Z) 100% 安全
    placeGroup([
      [3, 4, -8, 96], [4, 6, 4, 96], [5, -2, 12, 96], [6, 6, 14, 96],
      [7, -6, 16, 96], [8, 2, 18, 96], [9, 10, 16, 96], [10, 14, 14, 96],
      [11, -2, 8, 96], [12, 4, 10, 96],
    ]);
    ctx.casts.push([S + 2000, S + 5600, 1302884, 2, 0, '', '亚基巨虫']);
    ctx.demoProps.push({ a: S + 400, b: S + 11600, x: 10, z: -8, r: 3.2, kind: 'add', color: 0x84cc16 });
    ctx.demoCones.push({ a: S + 2000, impact: S + 5200, end: S + 6400, x: 10, z: -8, dirX: 1, dirZ: -0.2, length: 22, arc: 1.15, color: 0x84cc16 });
    // 两只自爆甲虫错开击杀（4.4s / 8.6s）
    ctx.demoProps.push({ a: S + 1200, b: S + 4600, x: 0, z: 22, xEnd: 0, zEnd: 17, r: 1.9, kind: 'wraith', color: 0xa3e635, shatteredAt: S + 4400 });
    ctx.demoProps.push({ a: S + 5200, b: S + 9200, x: 14, z: 22, xEnd: 12, zEnd: 18, r: 1.9, kind: 'wraith', color: 0xa3e635, shatteredAt: S + 8800 });
    ctx.demoWaves.push({ a: S + 4400, b: S + 5600, x: 0, z: 17, r0: 2, r1: 14, color: 0xa3e635 });
    ctx.demoWaves.push({ a: S + 8800, b: S + 10000, x: 12, z: 18, r0: 2, r1: 14, color: 0xa3e635 });
    ctx.labels3d.push({ a: S + 1800, b: S + 6600, pos: [20, 4.2, -10], text: '烈毒咆哮朝外 · 严禁站巨虫正面', color: '#a3e635' });
    ctx.labels3d.push({ a: S + 3200, b: S + 10000, pos: [6, 3.8, 20], text: '自爆甲虫错开击杀 · 防胃液连叠', color: '#fbbf24' });
  }

  // ── 2: 熄灭 · 圣光之拥 · 读条前抢先踩进金色圣光圈拿减伤硬抗暗影冲击 ─────
  else if (kind === 2) {
    placeStatic(0, 0, -10, 86);
    // 全团 12 人从各处迅速聚拢进中央金色圣光圈 (0, 8, r=9)，在 t=6800ms 熄灭爆发前 100% 拿到圣光之拥
    const starts = [
      [1, 0, 1, 0, 4], [2, 8, 2, 4, 5], [3, -10, 2, -4, 6], [4, 10, 4, 4, 8],
      [5, -18, 12, -5, 10], [6, 18, 12, 5, 10], [7, -14, 20, -3, 12], [8, 14, 20, 3, 12],
      [9, -8, 24, -1, 13], [10, 8, 24, 2, 13], [11, -12, 14, -2, 9], [12, 12, 14, 2, 9],
    ];
    starts.forEach(([u, sx, sz, ix, iz]) => {
      setUnit(u, [[0, sx, sz, 98], [4200, ix, iz, 98], [6800, ix, iz, 78], [12000, ix, iz, 94]]);
    });
    ctx.casts.push([S + 1400, S + 6800, 1304424, 0, 0, '', '基希克斯']);
    ctx.demoZones.push({ a: S + 600, b: S + 9200, x: 0, z: 9, r: 9.5, kind: 'holy', color: 0xfde047 });
    ctx.demoWaves.push({ a: S + 6800, b: S + 9200, x: 0, z: -10, r0: 4, r1: 42, color: 0xa855f7 });
    ctx.labels3d.push({ a: S + 1000, b: S + 6600, pos: [0, 4.2, 9], text: '全团先踩圣光圈 · 拿「圣光之拥」', color: '#fde047' });
    ctx.labels3d.push({ a: S + 6900, b: S + 11400, pos: [0, 4.4, 9], text: '硬扛熄灭暗影冲击', color: '#5ef9d8' });
  }

  // ── 3: 不可名状之怖 · 黑暗毁灭 · 恐惧点名趁能动跑远，主坦侧边落痕并换坦 ───
  else if (kind === 3) {
    placeStatic(0, 0, -6, 80);
    // 主坦 1 把黑暗毁灭带到右侧 (18, 2) 落虚空之痕，随后与副坦 2 换坦
    setUnit(1, [[0, 0, 4, 96], [3600, 18, 2, 90], [6400, 18, 2, 64], [9200, 10, 8, 84], [12000, 10, 8, 92]]);
    setUnit(2, [[0, -8, 4, 100], [5600, -8, 4, 100], [7400, 0, 4, 96], [12000, 0, 4, 92]]);
    // 恐惧点名 5 号、6 号趁还能移动迅速跑到左/后外圈远离大团
    setUnit(5, [[0, -8, 12, 98], [3800, -24, 14, 90], [12000, -24, 14, 92]]);
    setUnit(6, [[0, 4, 16, 98], [3800, 4, 28, 90], [12000, 4, 28, 92]]);
    placeGroup([
      [3, -6, 2, 98], [4, 4, 2, 98], [7, -10, 14, 98], [8, -2, 16, 98],
      [9, -6, 18, 98], [10, 6, 14, 98], [11, -4, 12, 98], [12, 2, 12, 98],
    ]);
    ctx.casts.push([S + 1600, S + 6200, 1304930, 1, 0, '', '基希克斯']);
    ctx.demoZones.push({ a: S + 6200, b: S + 11800, x: 18, z: 2, r: 5.5, kind: 'void', color: 0x9333ea });
    ctx.demoZones.push({ a: S + 1600, b: S + 7600, x: -24, z: 14, r: 5.0, kind: 'danger', color: 0xc084fc });
    ctx.demoZones.push({ a: S + 1600, b: S + 7600, x: 4, z: 28, r: 5.0, kind: 'danger', color: 0xc084fc });
    ctx.labels3d.push({ a: S + 1600, b: S + 8400, uid: 1, text: '主坦侧边落虚空之痕 · 重创换坦', color: '#f43f5e' });
    ctx.labels3d.push({ a: S + 1600, b: S + 9000, uid: 5, text: '恐惧点名趁能动跑远大团', color: '#c084fc' });
  }

  // ── 4: 窒息黑暗 · 清掉残余亚基，紧跟金色辉光壁垒向中心收拢 ───────────────
  else if (kind === 4) {
    placeStatic(0, 0, -4, 72);
    // 全团从半径 22 码外圈紧跟收缩中的金色壁垒向中心 (0, 6) 收拢，顺手清掉最后一只亚基
    const moves = [
      [1, 0, 8, 0, 5], [2, 10, 6, 5, 5], [3, -12, 6, -5, 5], [4, 12, 10, 6, 7],
      [5, -22, 14, -7, 9], [6, 22, 14, 7, 9], [7, -18, 22, -5, 11], [8, 18, 22, 5, 11],
      [9, -10, 26, -2, 12], [10, 10, 26, 2, 12], [11, -14, 16, -3, 8], [12, 14, 16, 3, 8],
    ];
    moves.forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 96], [3600, (sx + ex) * 0.5, (sz + ez) * 0.5, 92], [8600, ex, ez, 90], [12000, ex, ez, 94]]);
    });
    ctx.casts.push([S + 1000, S + 11400, 1302951, 0, 0, '', '基希克斯']);
    // 金色辉光壁垒从 r=26 平滑收拢至 r=14
    ctx.demoProps.push({ a: S + 600, b: S + 11800, x: 0, z: 6, r: 26, rEnd: 14, h: 9.0, kind: 'dome', color: 0xfde047 });
    ctx.demoZones.push({ a: S + 600, b: S + 11800, x: 0, z: 6, r: 26, rEnd: 14, kind: 'holy', color: 0xfde047 });
    ctx.demoProps.push({ a: S + 800, b: S + 5600, x: 14, z: 8, r: 2.3, kind: 'add', color: 0xa855f7, shatteredAt: S + 5200 });
    ctx.labels3d.push({ a: S + 800, b: S + 5400, pos: [14, 4.2, 8], text: '先清残余亚基 · 防强化', color: '#c084fc' });
    ctx.labels3d.push({ a: S + 3200, b: S + 11400, pos: [0, 7.2, 6], text: '紧跟金色壁垒向里收 · 勿落黑暗', color: '#fde047' });
  }

  // ── 5: 深渊攫取 · 蚀日碎片 · 刷穿触须吸收盾 + 分人拦截碎片护莉亚德琳 ──────
  else if (kind === 5) {
    placeStatic(0, 0, -14, 66);
    placeGroup([[1, -3, -2, 94], [2, 3, -2, 94], [3, -6, 2, 94], [4, 6, 2, 94],
      [9, -4, 9, 94], [10, 4, 9, 94], [11, -3, 6, 98], [12, 3, 6, 98]]);
    // 8 号被触须深渊攫取定身，治疗集中刷穿吸收；5/6/7 分守左/右/下路径拦截从虚空之痕飞向中央莉亚德琳 (0, 6) 的蚀日碎片
    setUnit(8, [[0, 6, 10, 96], [3200, 6, 10, 56], [7600, 6, 10, 84], [12000, 6, 10, 96]]);
    setUnit(5, [[0, -8, 6, 96], [3000, -12, 6, 94], [6400, -12, 6, 74], [12000, -10, 6, 90]]);
    setUnit(6, [[0, 8, 6, 96], [3000, 12, 6, 94], [7400, 12, 6, 74], [12000, 10, 6, 90]]);
    setUnit(7, [[0, 0, 12, 96], [3000, 0, 15, 94], [8400, 0, 15, 74], [12000, 0, 13, 90]]);
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: 0, z: 6, r: 16, h: 7.5, kind: 'dome', color: 0xfde047 });
    ctx.demoZones.push({ a: S + 200, b: S + 11800, x: -24, z: 6, r: 4.0, kind: 'void', color: 0x9333ea });
    ctx.demoZones.push({ a: S + 200, b: S + 11800, x: 24, z: 6, r: 4.0, kind: 'void', color: 0x9333ea });
    ctx.demoZones.push({ a: S + 200, b: S + 11800, x: 0, z: 26, r: 4.0, kind: 'void', color: 0x9333ea });
    // 三颗蚀日碎片飞向中央，分别在拦截位被 5/6/7 挡住
    ctx.demoOrbs.push({ a: S + 2400, b: S + 6400, x0: -24, z0: 6, x1: -12, z1: 6, r: 1.4, color: 0xc084fc, style: 'void' });
    ctx.demoOrbs.push({ a: S + 3400, b: S + 7400, x0: 24, z0: 6, x1: 12, z1: 6, r: 1.4, color: 0xc084fc, style: 'void' });
    ctx.demoOrbs.push({ a: S + 4400, b: S + 8400, x0: 0, z0: 26, x1: 0, z1: 15, r: 1.4, color: 0xc084fc, style: 'void' });
    ctx.demoProps.push({ a: S + 2200, b: S + 8000, x: 6, z: 10, r: 2.0, kind: 'add', color: 0xec4899, shatteredAt: S + 7600 });
    ctx.labels3d.push({ a: S + 2200, b: S + 7800, uid: 8, text: '深渊攫取 · 治疗优先刷穿吸收', color: '#ec4899' });
    ctx.labels3d.push({ a: S + 2400, b: S + 10400, uid: 5, text: '分人拦蚀日碎片 · 禁碰莉亚德琳', color: '#c084fc' });
  }

  // ── 6: 神圣光辉 · 圣光驱散黑暗并昏迷首领，全团集中交爆发 ─────────────────
  else if (kind === 6) {
    placeStatic(0, 0, -4, 58);
    // 先紧守小壁垒，t=5400ms 神圣光辉爆发驱散黑暗、首领昏迷易伤，全团贴近全力爆发
    const unitPts = [
      [1, 0, 5, 0, 4], [2, 5, 5, 4, 4], [3, -5, 4, -4, 3], [4, 5, 3, 4, 2],
      [5, -8, 10, -7, 8], [6, 8, 10, 7, 8], [7, -5, 12, -4, 10], [8, 5, 12, 4, 10],
      [9, -2, 13, -2, 11], [10, 2, 13, 2, 11], [11, -4, 9, -4, 7], [12, 4, 9, 4, 7],
    ];
    unitPts.forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 92], [5400, sx, sz, 94], [7600, ex, ez, 98], [12000, ex, ez, 98]]);
    });
    ctx.casts.push([S + 2000, S + 5400, 1303169, 0, 0, '', '莉亚德琳']);
    ctx.demoProps.push({ a: S + 200, b: S + 5500, x: 0, z: 6, r: 12, rEnd: 9.5, h: 7.0, kind: 'dome', color: 0xfde047 });
    ctx.demoWaves.push({ a: S + 5400, b: S + 8400, x: 0, z: 6, r0: 4, r1: 42, color: 0xfde047 });
    ctx.demoZones.push({ a: S + 5600, b: S + 11600, x: 0, z: -4, r: 8.5, kind: 'holy', color: 0xfde047 });
    ctx.labels3d.push({ a: S + 1000, b: S + 5200, pos: [0, 6.2, 6], text: '壁垒收至最小 · 切勿提前散开', color: '#fde047' });
    ctx.labels3d.push({ a: S + 5600, b: S + 11600, uid: 0, text: '黑暗驱散 · 首领昏迷全力交爆发', color: '#5ef9d8' });
  }

  // ── 7: 第二轮黑暗 · 提前站壁垒附近，按新虚空之痕分扇区拦截碎片 ───────────
  else if (kind === 7) {
    placeStatic(0, 0, -10, 44);
    placeGroup([[1, -3, 2, 92], [2, 3, 2, 92], [3, -6, 5, 92], [4, 6, 5, 92],
      [9, -5, 10, 92], [10, 5, 10, 92], [11, -2, 7, 96], [12, 2, 7, 96]]);
    // 5/6/7/8 分别站位拦截四个方向的新虚空之痕碎片
    setUnit(5, [[0, -10, 2, 94], [5200, -11, 2, 76], [12000, -9, 3, 90]]);
    setUnit(6, [[0, 10, 2, 94], [6200, 11, 2, 76], [12000, 9, 3, 90]]);
    setUnit(7, [[0, -8, 13, 94], [7200, -9, 13, 76], [12000, -7, 11, 90]]);
    setUnit(8, [[0, 8, 13, 94], [8200, 9, 13, 76], [12000, 7, 11, 90]]);
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: 0, z: 6, r: 17, rEnd: 13, h: 7.5, kind: 'dome', color: 0xfde047 });
    [[-22, 0, -11, 2, 2200, 5200], [22, 0, 11, 2, 3200, 6200], [-18, 22, -9, 13, 4200, 7200], [18, 22, 9, 13, 5200, 8200]].forEach(([x0, z0, x1, z1, a, b]) => {
      ctx.demoZones.push({ a: S + 200, b: S + 11800, x: x0, z: z0, r: 3.6, kind: 'void', color: 0x9333ea });
      ctx.demoOrbs.push({ a: S + a, b: S + b, x0, z0, x1, z1, r: 1.4, color: 0xc084fc, style: 'void' });
    });
    ctx.labels3d.push({ a: S + 1000, b: S + 11200, pos: [0, 6.8, 6], text: '二轮黑暗更紧凑 · 提前守新痕方向', color: '#fde047' });
    ctx.labels3d.push({ a: S + 2400, b: S + 9800, uid: 5, text: '接碎片者严格分开 · 防重吃', color: '#c084fc' });
  }

  // ── 8 (史诗专属): 黑暗中的熄灭 · 壁垒内先接光，恐惧贴内缘走禁出界 ─────────
  else if (kind === 8) {
    placeStatic(0, 0, -8, 36);
    placeGroup([[1, -3, 3, 92], [2, 3, 3, 92], [3, -5, 6, 92], [4, 5, 6, 92],
      [7, -4, 9, 92], [8, 4, 9, 92], [9, -2, 10, 92], [10, 2, 10, 92], [11, -3, 7, 94], [12, 3, 7, 94]]);
    // 5/6 号先在中央踩圣光拿 buff (t=3800)，随后贴着壁垒内缘 (r<=11.5) 散开处理恐惧，绝不踩出壁垒外黑暗
    setUnit(5, [[0, -4, 6, 96], [3800, -2, 6, 84], [7400, -10, 8, 86], [12000, -10, 8, 92]]);
    setUnit(6, [[0, 4, 6, 96], [3800, 2, 6, 84], [7400, 10, 8, 86], [12000, 10, 8, 92]]);
    ctx.casts.push([S + 1400, S + 4400, 1304424, 0, 0, '', '基希克斯']);
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: 0, z: 6, r: 14, h: 7.5, kind: 'dome', color: 0xfde047 });
    ctx.demoZones.push({ a: S + 800, b: S + 5000, x: 0, z: 6, r: 7.2, kind: 'holy', color: 0xfde047 });
    ctx.demoZones.push({ a: S + 5600, b: S + 11200, x: -10, z: 8, r: 3.6, kind: 'danger', color: 0xc084fc });
    ctx.demoZones.push({ a: S + 5600, b: S + 11200, x: 10, z: 8, r: 3.6, kind: 'danger', color: 0xc084fc });
    ctx.labels3d.push({ a: S + 1000, b: S + 4800, pos: [0, 4.2, 6], text: '壁垒内先踩圣光扛熄灭', color: '#fde047' });
    ctx.labels3d.push({ a: S + 5400, b: S + 11400, uid: 5, text: '恐惧贴安全区内缘 · 严禁踩出黑暗', color: '#f43f5e' });
  }

  // ── 9 (H8/M9): 冥河怒嚎 · 八重蚀日 · 最后的圣光抬满全团，全力 RUSH ────────
  else if (kind === 9) {
    placeStatic(0, 0, -6, 28);
    // t=0..4600 怒嚎昏迷掉血，t=4800 最后的圣光回满并赋光耀恩典，全团前压全力 RUSH
    const rush = [
      [1, 0, 6, 0, 4], [2, 5, 6, 4, 4], [3, -6, 5, -4, 3], [4, 6, 5, 4, 3],
      [5, -12, 14, -8, 10], [6, 12, 14, 8, 10], [7, -8, 18, -5, 13], [8, 8, 18, 5, 13],
      [9, -4, 20, -2, 14], [10, 4, 20, 2, 14], [11, -6, 12, -4, 9], [12, 6, 12, 4, 9],
    ];
    rush.forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 62], [4600, sx, sz, 56], [5200, sx, sz, 100], [8400, ex, ez, 96], [12000, ex, ez, 92]]);
    });
    ctx.casts.push([S + 1000, S + 4600, 1301479, 0, 0, '', '基希克斯']);
    ctx.demoWaves.push({ a: S + 1600, b: S + 4400, x: 0, z: -6, r0: 4, r1: 40, color: 0xa855f7 });
    ctx.demoWaves.push({ a: S + 4800, b: S + 7600, x: 0, z: 6, r0: 4, r1: 42, color: 0xfde047 });
    ctx.demoZones.push({ a: S + 5000, b: S + 11600, x: 0, z: 6, r: 16, kind: 'holy', color: 0xfde047 });
    ctx.labels3d.push({ a: S + 1000, b: S + 4600, uid: 0, text: '冥河怒嚎昏迷 · 等待最后的圣光', color: '#c084fc' });
    ctx.labels3d.push({ a: S + 5000, b: S + 11600, pos: [0, 4.4, 8], text: '光耀恩典就绪 · 八重蚀日前全力 RUSH', color: '#fde047' });
  }

  // ── 10 (H9/M10): 虚无之门 · 紫圈分散放外侧，给坦克留通畅进门路 ────────────
  else if (kind === 10) {
    placeStatic(0, 0, -6, 20);
    placeGroup([[1, 0, 4, 94], [2, 6, 4, 94], [3, -6, 3, 94], [4, 5, 1, 94],
      [8, 0, 15, 94], [9, -5, 16, 94], [10, 5, 16, 94], [11, -3, 12, 96], [12, 3, 12, 96]]);
    // 5/6/7 紫圈点名分散跑向三处外围点位，t=5800ms 倒计时结束落地成虚无之门
    setUnit(5, [[0, -8, 12, 96], [4800, -20, 6, 92], [7200, -12, 12, 94], [12000, -12, 12, 96]]);
    setUnit(6, [[0, 8, 12, 96], [4800, 20, 6, 92], [7200, 12, 12, 94], [12000, 12, 12, 96]]);
    setUnit(7, [[0, 0, 16, 96], [4800, 0, 26, 92], [7200, -4, 18, 94], [12000, -4, 18, 96]]);
    ctx.casts.push([S + 1400, S + 5800, 1308873, 5, 0, '', '基希克斯']);
    [[-20, 6], [20, 6], [0, 26]].forEach(([x, z]) => {
      ctx.demoZones.push({ a: S + 1400, b: S + 5800, x, z, r: 4.5, kind: 'danger', color: 0xc084fc });
      ctx.demoProps.push({ a: S + 5800, b: S + 11800, x, z, r: 3.4, h: 6.2, kind: 'portal', color: 0x9333ea });
    });
    ctx.labels3d.push({ a: S + 1400, b: S + 5800, uid: 5, text: '紫圈分散外放 · 不压大团', color: '#c084fc' });
    ctx.labels3d.push({ a: S + 6000, b: S + 11600, pos: [-20, 5.4, 6], text: '落地成虚无之门 · 留坦克通道', color: '#5ef9d8' });
  }

  // ── 11 (H10/M11): 湮消 · 爆炸复稳 · 坦克带湮消进门消除（史诗逐层进多门），队友远避
  else if (kind === 11) {
    placeStatic(0, 0, -6, 13);
    placeStatic(2, 0, 4, 94);
    placeGroup([
      [3, -6, 2, 94], [4, 6, 2, 94], [5, -10, 14, 94], [6, 10, 14, 94],
      [7, -6, 18, 94], [8, 6, 18, 94], [9, -2, 16, 94], [10, 2, 16, 94],
      [11, -5, 11, 96], [12, 5, 11, 96],
    ]);
    // 坦 1 身上带湮消跑进左门 (-20, 6) 触发爆炸复稳；史诗接着跑进右门 (20, 6) 清完多层
    if (isMythic) {
      setUnit(1, [[0, -2, 4, 92], [3200, -20, 6, 76], [6800, 0, 22, 82], [9400, 20, 6, 74], [12000, 10, 4, 88]]);
      ctx.demoWaves.push({ a: S + 3200, b: S + 4600, x: -20, z: 6, r0: 2, r1: 11, color: 0xf59e0b });
      ctx.demoWaves.push({ a: S + 9400, b: S + 10800, x: 20, z: 6, r0: 2, r1: 11, color: 0xf59e0b });
    } else {
      setUnit(1, [[0, -2, 4, 92], [4400, -20, 6, 72], [8600, -8, 4, 88], [12000, -4, 4, 92]]);
      ctx.demoWaves.push({ a: S + 4400, b: S + 6200, x: -20, z: 6, r0: 2, r1: 11, color: 0xf59e0b });
    }
    ctx.casts.push([S + 1200, S + 4400, 1318467, 1, 0, '', '基希克斯']);
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: -20, z: 6, r: 3.4, h: 6.2, kind: 'portal', color: 0x9333ea });
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: 20, z: 6, r: 3.4, h: 6.2, kind: 'portal', color: 0x9333ea });
    ctx.labels3d.push({ a: S + 1200, b: S + 10800, uid: 1, text: isMythic ? '史诗多层湮消 · 逐门进消确认清零' : '主坦进门解湮消 · 队友远离爆炸', color: '#fbbf24' });
  }

  // ── 12 (H11/M12): 虚无碎片 · 地面门持续射出碎片，全员侧步走空隙斩杀 ────────
  else {
    placeStatic(0, 0, -6, 6);
    placeGroup([[1, 0, 4, 90], [2, 6, 4, 92], [3, -6, 3, 92], [4, 6, 1, 92], [11, -3, 12, 92], [12, 3, 12, 92]]);
    // 远程持续小幅侧步躲开从两扇门飞出的虚无碎片直线弹道
    [[5, -10, 12, -10, 19], [6, 10, 12, 10, 19], [7, -6, 18, -12, 16], [8, 6, 18, 12, 16],
     [9, -2, 20, 4, 22], [10, 2, 20, -4, 22]].forEach(([u, sx, sz, ex, ez]) => {
      setUnit(u, [[0, sx, sz, 92], [4200, ex, ez, 92], [8400, sx, sz, 92], [12000, ex, ez, 92]]);
    });
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: -22, z: 8, r: 3.2, h: 6.0, kind: 'portal', color: 0x9333ea });
    ctx.demoProps.push({ a: S + 200, b: S + 11800, x: 22, z: 8, r: 3.2, h: 6.0, kind: 'portal', color: 0x9333ea });
    ctx.demoOrbs.push({ a: S + 1200, b: S + 5400, x0: -22, z0: 8, x1: 24, z1: 12, r: 1.3, color: 0xc084fc, style: 'void' });
    ctx.demoOrbs.push({ a: S + 2600, b: S + 6800, x0: 22, z0: 8, x1: -24, z1: 14, r: 1.3, color: 0xc084fc, style: 'void' });
    ctx.demoOrbs.push({ a: S + 5600, b: S + 9800, x0: -22, z0: 8, x1: 20, z1: 22, r: 1.3, color: 0xc084fc, style: 'void' });
    ctx.demoOrbs.push({ a: S + 6800, b: S + 11200, x0: 22, z0: 8, x1: -20, z1: 22, r: 1.3, color: 0xc084fc, style: 'void' });
    ctx.labels3d.push({ a: S + 1200, b: S + 11200, uid: 5, text: '侧步躲虚无碎片 · 防叠满失效', color: '#c084fc' });
    ctx.labels3d.push({ a: S + 3200, b: S + 11200, uid: 0, text: '边走边打 · 斩杀基希克斯', color: '#5ef9d8' });
  }

  return ctx;
}

export function build3513DemoData(isMythic = false) {
  return finalizeBossDemoData({
    key: 3513,
    name: '基希克斯',
    isMythic,
    slotCount: isMythic ? 13 : 12,
    makeSlot: makeSlotConfig,
    book: BOOK_3513,
    mapRadius: 46,
    colors: [0xa855f7, 0xfde047],
  });
}

export function compute3513DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);
  const kind = canonicalSlot(slot, isMythic);
  if (kind === 0) return { x: 2, y: 1.8, z: 4, yaw: -0.18 + 0.34 * f, pitch: 0.76, dist: 58 };
  if (kind === 1) return { x: 8, y: 1.8, z: 4, yaw: 0.25 - 0.18 * f, pitch: 0.74, dist: 56 };
  if (kind === 2) return { x: 0, y: 1.8, z: 6, yaw: -0.15 + 0.30 * f, pitch: 0.76, dist: 52 };
  if (kind === 3) return { x: 0, y: 1.8, z: 8, yaw: 0.22 - 0.44 * f, pitch: 0.78, dist: 60 };
  if (kind === 4) return { x: 0, y: 2.2, z: 6, yaw: 0.2 * f, pitch: 0.82, dist: 62 };
  if (kind === 5) return { x: 0, y: 2.0, z: 8, yaw: -0.25 + 0.50 * f, pitch: 0.78, dist: 58 };
  if (kind === 6) return { x: 0, y: 1.8, z: 3, yaw: 0.12 - 0.24 * f, pitch: 0.74, dist: 50 };
  if (kind === 7) return { x: 0, y: 2.0, z: 8, yaw: -0.20 + 0.40 * f, pitch: 0.80, dist: 58 };
  if (kind === 8) return { x: 0, y: 1.8, z: 6, yaw: -0.18 + 0.36 * f, pitch: 0.74, dist: 48 };
  if (kind === 9) return { x: 0, y: 1.8, z: 6, yaw: 0.15 - 0.30 * f, pitch: 0.76, dist: 54 };
  if (kind === 10) return { x: 0, y: 2.0, z: 10, yaw: -0.22 + 0.44 * f, pitch: 0.80, dist: 60 };
  if (kind === 11) {
    const p1 = poses?.[1];
    return p1 ? { x: p1.x * 0.45, y: 1.8, z: p1.z * 0.45 + 4, yaw: 0.25 - 0.45 * f, pitch: 0.76, dist: 56 }
      : { x: 0, y: 1.8, z: 6, yaw: 0.15, pitch: 0.76, dist: 56 };
  }
  return { x: 0, y: 1.8, z: 10, yaw: -0.20 + 0.40 * f, pitch: 0.78, dist: 58 };
}
