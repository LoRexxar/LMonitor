// 2903 凯瑟雷扎尔「独立机制沙盘演示」编排模块：
// 为英雄 / 史诗每一章提供 100% 物理与站位精确对齐的独立 3D 教学片段（与实战日志完全解耦），
// 包含专属电影运镜（特写分身生成、跟踪被锁定引导玩家、跟踪外围撞球位、双坦换接特写），
// 供 viewer.js 在教学模式中「先播独立沙盘演示，再切实战录像印证」。

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const lerp = (a, b, f) => a + (b - a) * clamp(f, 0, 1);

export const DEMO_SLOT_STRIDE_MS = 20000;
export const DEMO_SLOT_DUR_MS = 12000;

function sampleKeyframes(kfs, t) {
  if (t <= kfs[0][0]) return kfs[0];
  const last = kfs[kfs.length - 1];
  if (t >= last[0]) return last;
  for (let i = 0; i < kfs.length - 1; i++) {
    const a = kfs[i], b = kfs[i + 1];
    if (t >= a[0] && t <= b[0]) {
      const f = (t - a[0]) / Math.max(1, b[0] - a[0]);
      // 平滑缓动避免瞬移感
      const s = f * f * (3 - 2 * f);
      return [t, lerp(a[1], b[1], s), lerp(a[2], b[2], s), lerp(a[3], b[3], f)];
    }
  }
  return last;
}

// 将世界坐标 (wx, wz) 转换为 stage.js 轨迹格式 [tMs, z, -x, -worldYaw, hp]（stage.js 读 x = -p[2], z = p[1], yaw = -p[3]）
function buildTrackSamples(slotStart, kfs, uid, allKfs, slotCfg, stepMs = 180) {
  const out = [];
  for (let lt = 0; lt <= DEMO_SLOT_DUR_MS; lt += stepMs) {
    const absT = slotStart + lt;
    const [, wx, wz, hp] = sampleKeyframes(kfs, lt);
    const prev = sampleKeyframes(kfs, Math.max(0, lt - 120));
    const next = sampleKeyframes(kfs, Math.min(DEMO_SLOT_DUR_MS, lt + 120));
    const dx = next[1] - prev[1];
    const dz = next[2] - prev[2];
    let worldYaw = 0;
    if (dx * dx + dz * dz > 0.015) {
      worldYaw = Math.atan2(dx, dz);
    } else if (uid === 0) {
      let found = false;
      for (const sl of slotCfg?.demoSlams || []) {
        if (absT >= sl.a && absT <= sl.end) {
          const sx = sl.x - wx, sz = sl.z - wz;
          if (sx * sx + sz * sz > 0.25) { worldYaw = Math.atan2(sx, sz); found = true; break; }
        }
      }
      if (!found) {
        let bestD = Infinity;
        for (const tid of [1, 2]) {
          const tp = allKfs?.[tid] ? sampleKeyframes(allKfs[tid], lt) : null;
          if (!tp || tp[3] <= 0) continue;
          const d = Math.hypot(tp[1] - wx, tp[2] - wz);
          if (d > 0.25 && d < bestD) { bestD = d; worldYaw = Math.atan2(tp[1] - wx, tp[2] - wz); }
        }
      }
    } else {
      const bp = allKfs?.[0] ? sampleKeyframes(allKfs[0], lt) : [lt, 0, -4, 100];
      const bx = bp[1] - wx, bz = bp[2] - wz;
      worldYaw = bx * bx + bz * bz > 0.09 ? Math.atan2(bx, bz) : 0;
    }
    out.push([slotStart + lt, Number(wz.toFixed(2)), Number((-wx).toFixed(2)), Number((-worldYaw).toFixed(3)), Number(hp.toFixed(1))]);
  }
  return out;
}

// 12 人标准教学示范团：
// 1=坦A, 2=坦B, 3=近战A, 4=近战B, 5/6/7=远程A组(5为射线引导位,7为撞球位), 8/9/10=远程B组, 11=治疗A, 12=治疗B
const DEMO_ROLES = [-1, 0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 3, 3];
const GROUP_A = [1, 3, 5, 6, 7, 11];
const GROUP_B = [2, 4, 8, 9, 10, 12];

function makeSlotConfig(slot, isMythic) {
  const S = slot * DEMO_SLOT_STRIDE_MS;
  const casts = [];
  const damage = [];
  const marks = [];
  const fx = [];
  const signals = [];
  const notes = [];
  const kfs = Array.from({ length: 13 }, () => [[0, 0, 14, 100], [12000, 0, 14, 100]]);
  const labels3d = []; // [{ a, b, uid?, pos?, text, color }]
  const demoBeams = []; // 精确绑定的分身与射线配置
  const demoPuddles = []; // 预先存在的黑水坐标
  const demoSlams = []; // [{ a, impact, end, x, z, bossX, bossZ, radius, arc, uid }]

  const setUnit = (uid, pts) => { kfs[uid] = pts; };

  // 辅助：站位分组
  const placeStatic = (uid, x, z, hp = 100) => setUnit(uid, [[0, x, z, hp], [12000, x, z, hp]]);

  // ── Slot 0: 深渊领域 · 一组进 10 码分摊进笼拿虚空淬炼 ───────────────────────
  if (slot === 0) {
    setUnit(0, [[0, 0, -4, 96], [12000, 0, -4, 92]]);
    // 坦 A (#1) 站首领正面 (0, 8) 接 10 码圈
    setUnit(1, [[0, 0, 8, 100], [6800, 0, 8, 96], [7200, 0, 8, 68], [12000, 0, 8, 86]]);
    // A 组队友从 14 码外主动跑进坦 A 10 码圈分摊进笼
    const aStarts = [[3, -12, 12], [5, -14, 16], [6, 13, 15], [7, 15, 10], [11, 2, 21]];
    const aIns = [[3, -4, 7], [5, -5, 11], [6, 5, 11], [7, 5, 7], [11, 0, 13]];
    aStarts.forEach(([uid, sx, sz], i) => {
      const [, ix, iz] = aIns[i];
      setUnit(uid, [[0, sx, sz, 100], [2200, sx, sz, 100], [5000, ix, iz, 100], [7200, ix, iz, 66], [12000, ix, iz, 88]]);
    });
    // B 组 (#2,4,8,9,10,12) 明确退到 10 码外（z = 24..28）待命
    const bPos = [[2, 18, 12], [4, 20, 18], [8, -16, 25], [9, -6, 27], [10, 8, 27], [12, 18, 25]];
    bPos.forEach(([uid, x, z]) => placeStatic(uid, x, z, 100));

    casts.push([S + 2000, S + 7000, 1306631, 1, 0, '', '凯瑟雷扎尔']);
    for (const uid of GROUP_A) damage.push([S + 7020, uid, 1306631, 0]);
    notes.push([S + 2000, S + 6800, 'A 组贴进 10 码分摊进笼', 'B 组留在 10 码外等待下一轮', 0xc084fc]);
    notes.push([S + 7050, S + 11600, 'A 组获得 90 秒「虚空淬炼」', '左侧团队框体已点亮 [淬] 护盾', 0x38bdf8]);
    labels3d.push({ a: S + 1800, b: S + 6900, uid: 1, text: 'A组 · 10码分摊进笼', color: '#c084fc' });
    labels3d.push({ a: S + 2200, b: S + 6900, uid: 9, text: 'B组 · 保持10码外', color: '#38bdf8' });
  }

  // ── Slot 1: 深渊冲撞 · 地板绿圈 + 宽幅半场喷发，全员精准跨中轴躲避 ───────────
  else if (slot === 1) {
    setUnit(0, [[0, 0, -2, 88], [12000, 0, -2, 84]]);
    // 预先触发进笼状态（让笼子与 [淬] 生效）
    casts.push([S - 4500, S - 500, 1306631, 1, 0, '', '凯瑟雷扎尔']);
    for (const uid of GROUP_A) damage.push([S - 480, uid, 1306631, 0]);

    // 第一拳（左侧 x = -10, z = 4 @ 4.0s）：坦 A 跑进左侧绿圈，其余 A 组全员跨过中轴撤到右侧安全半场 (x = +9..+14)！
    // 第二拳（右侧 x = +10, z = 4 @ 9.6s）：坦 A 横移跑进右侧绿圈，其余 A 组全员跨回左侧安全半场 (x = -9..-14)！
    setUnit(1, [
      [0, 0, 8, 100], [1400, -5, 6, 100], [2800, -10, 4, 100], [4200, -10, 4, 72],
      [6200, 0, 6, 84], [8400, 10, 4, 92], [9800, 10, 4, 68], [12000, 10, 4, 86],
    ]);
    const innerMates = [
      [3, -4, 8, 9, 4, -10, 5],
      [5, -6, 11, 11, 8, -11, 9],
      [6, 2, 11, 13, 3, -13, 3],
      [7, 4, 9, 10, -2, -10, -2],
      [11, 0, 12, 12, 11, -12, 11],
    ];
    innerMates.forEach(([uid, x0, z0, rx, rz, lx, lz]) => {
      setUnit(uid, [
        [0, x0, z0, 100], [1200, x0, z0, 100],
        [2700, rx, rz, 100], [5600, rx, rz, 100],
        [7800, lx, lz, 100], [12000, lx, lz, 100],
      ]);
    });
    // B 组在笼外远端待命
    const bOut = [[2, 28, -14], [4, 30, -6], [8, 26, 18], [9, -28, 18], [10, -30, -8], [12, 0, 32]];
    bOut.forEach(([uid, x, z]) => placeStatic(uid, x, z, 100));

    demoSlams.push({ a: S + 1500, impact: S + 4000, end: S + 5100, x: -10, z: 4, bossX: 0, bossZ: -2, radius: 4.4, arc: 1.12, uid: 1 });
    demoSlams.push({ a: S + 7100, impact: S + 9600, end: S + 10700, x: 10, z: 4, bossX: 0, bossZ: -2, radius: 4.4, arc: 1.12, uid: 1 });
    fx.push([S + 4000, S + 5100, 1, '冲撞', 0]);
    fx.push([S + 9600, S + 10700, 1, '冲撞', 0]);
    damage.push([S + 4000, 1, 1306935, 0], [S + 9600, 1, 1307468, 0]);
    notes.push([S + 1500, S + 4200, '左侧地板绿圈 · 坦克快跑进圈', '其余内场队友撤往右侧安全半场', 0x4df5a8]);
    notes.push([S + 7100, S + 9800, '换打右侧 · 同一坦克横移接拳', '内场队友折返左侧安全半场', 0x4df5a8]);
    labels3d.push({ a: S + 1600, b: S + 4300, pos: { x: -10, z: 4 }, text: '地板绿圈 · 必有人接', color: '#4df5a8' });
    labels3d.push({ a: S + 1800, b: S + 4300, pos: { x: 11, z: 6 }, text: '安全半场', color: '#38bdf8' });
    labels3d.push({ a: S + 7200, b: S + 9900, pos: { x: 10, z: 4 }, text: '地板绿圈 · 必有人接', color: '#4df5a8' });
    labels3d.push({ a: S + 7400, b: S + 9900, pos: { x: -11, z: 6 }, text: '安全半场', color: '#38bdf8' });
  }

  // ── Slot 2: 史诗 3 秒紧接反侧单坦连吃 / 英雄二组轮换进笼避 400% 易伤 ─────────
  else if (slot === 2 && isMythic) {
    setUnit(0, [[0, 0, -2, 84], [12000, 0, -2, 80]]);
    casts.push([S - 4500, S - 500, 1306631, 1, 0, '', '凯瑟雷扎尔']);
    for (const uid of GROUP_A) damage.push([S - 480, uid, 1306631, 0]);

    // 史诗连砸：3.2s 砸左 -> 仅隔 3.0s -> 6.2s 砸右 -> 9.8s 再砸左！单坦 #1 急速左右横移，全员贴中轴快速折返
    setUnit(1, [
      [0, -2, 6, 100], [1800, -10, 4, 100], [3300, -10, 4, 72],
      [4400, 0, 5, 80], [5600, 10, 4, 86], [6300, 10, 4, 65],
      [7800, 0, 5, 78], [9100, -10, 4, 86], [9900, -10, 4, 66], [12000, -10, 4, 84],
    ]);
    const mMates = [
      [3, 4, 7, 7, 5, -7, 5, 7, 5],
      [5, 5, 10, 9, 9, -9, 9, 9, 9],
      [6, 3, 12, 8, 12, -8, 12, 8, 12],
      [7, 6, 3, 10, 2, -10, 2, 10, 2],
      [11, 2, 9, 7, 8, -7, 8, 7, 8],
    ];
    mMates.forEach(([uid, x0, z0, rx, rz, lx, lz, rx2, rz2]) => {
      setUnit(uid, [
        [0, x0, z0, 100], [1800, rx, rz, 100], [3600, rx, rz, 100],
        [5200, lx, lz, 100], [6700, lx, lz, 100],
        [8600, rx2, rz2, 100], [12000, rx2, rz2, 100],
      ]);
    });
    const bOut = [[2, -30, -10], [4, 30, -6], [8, 26, 18], [9, -28, 18], [10, 0, 32], [12, 24, -18]];
    bOut.forEach(([uid, x, z]) => placeStatic(uid, x, z, 100));

    demoSlams.push({ a: S + 1000, impact: S + 3200, end: S + 4100, x: -10, z: 4, bossX: 0, bossZ: -2, radius: 4.4, arc: 1.12, uid: 1 });
    demoSlams.push({ a: S + 4100, impact: S + 6200, end: S + 7100, x: 10, z: 4, bossX: 0, bossZ: -2, radius: 4.4, arc: 1.12, uid: 1 });
    demoSlams.push({ a: S + 7500, impact: S + 9800, end: S + 10800, x: -10, z: 4, bossX: 0, bossZ: -2, radius: 4.4, arc: 1.12, uid: 1 });
    fx.push([S + 3200, S + 4100, 1, '冲撞', 0], [S + 6200, S + 7100, 1, '冲撞', 0], [S + 9800, S + 10800, 1, '冲撞', 0]);
    damage.push([S + 3200, 1, 1307468, 0], [S + 6200, 1, 1325041, 0], [S + 9800, 1, 1307468, 0]);
    notes.push([S + 1000, S + 3400, '史诗首拳（左）· 单坦硬接', '副坦 #02 在笼外等待换组', 0x4df5a8]);
    notes.push([S + 4100, S + 6600, '3 秒后反侧二拳（右）！', '同一坦克急速横移 · 大团贴中轴折返', 0xf59e0b]);
    labels3d.push({ a: S + 3500, b: S + 6500, uid: 1, text: '单坦横移连吃对面', color: '#4df5a8' });
    labels3d.push({ a: S + 1200, b: S + 10500, uid: 2, text: '副坦在笼外等二轮', color: '#38bdf8' });
  }

  // ── 英雄 Slot 2 / 史诗 Slot 3: 深渊领域二轮 · B 组轮换进笼，带淬炼的 A 组退 10 码外 ─
  else if ((slot === 2 && !isMythic) || (slot === 3 && isMythic)) {
    setUnit(0, [[0, 0, -4, 78], [12000, 0, -4, 74]]);
    // A 组已在 40 秒前拿到虚空淬炼（剩余 ~50s）
    for (const uid of GROUP_A) damage.push([S - 40000, uid, 1306631, 0]);
    // 坦 B (#2) 接怪站 (0, 8)；B 组跑进 10 码分摊进笼；A 组带紫光主动后撤到 10 码外
    setUnit(2, [[0, 0, 8, 100], [6800, 0, 8, 96], [7200, 0, 8, 68], [12000, 0, 8, 88]]);
    const bRuns = [[4, 12, 12, 4, 7], [8, 14, 16, 5, 11], [9, -13, 15, -5, 11], [10, -15, 10, -5, 7], [12, 0, 20, 0, 13]];
    bRuns.forEach(([uid, sx, sz, ix, iz]) => {
      setUnit(uid, [[0, sx, sz, 100], [2000, sx, sz, 100], [4800, ix, iz, 100], [7200, ix, iz, 66], [12000, ix, iz, 88]]);
    });
    const aBack = [[1, -6, 10, -20, 18], [3, -4, 13, -14, 24], [5, 2, 14, -4, 26], [6, 6, 12, 10, 26], [7, 8, 10, 18, 22], [11, 0, 15, 4, 27]];
    aBack.forEach(([uid, sx, sz, ex, ez]) => {
      setUnit(uid, [[0, sx, sz, 100], [2000, sx, sz, 100], [4600, ex, ez, 100], [12000, ex, ez, 100]]);
    });
    casts.push([S + 2000, S + 7000, 1306631, 2, 0, '', '凯瑟雷扎尔']);
    for (const uid of GROUP_B) damage.push([S + 7020, uid, 1306631, 0]);
    notes.push([S + 1800, S + 6800, 'A 组已有 [淬] · 必须退至 10 码外', '连吃进笼多承受 400% 伤害必死', 0xf59e0b]);
    notes.push([S + 7050, S + 11600, 'B 组进笼补齐「虚空淬炼」', '全团 12 人均带 [淬]，迎接满能大招', 0x34d399]);
    labels3d.push({ a: S + 2000, b: S + 6900, uid: 2, text: 'B组 · 本轮进10码拿淬炼', color: '#c084fc' });
    labels3d.push({ a: S + 2000, b: S + 6900, uid: 5, text: 'A组已有淬炼 · 撤离10码外', color: '#f59e0b' });
  }

  // ── 幻影回响（H slot 3 / M slot 4；二轮 H slot 5 / M slot 6）─────────────────
  else if ((slot === 3 && !isMythic) || (slot === 4 && isMythic) || (slot === 5 && !isMythic) || (slot === 6 && isMythic)) {
    const isRound2 = (slot === 5 && !isMythic) || (slot === 6 && isMythic);
    // 全团已带虚空淬炼
    for (const uid of GROUP_A) damage.push([S - 55000, uid, 1306631, 0]);
    for (const uid of GROUP_B) damage.push([S - 20000, uid, 1306631, 0]);

    if (isRound2) {
      // 二轮满能：西南外围已有 6 滩 10 分钟静态黑水，大团提前站到干净东北侧！
      demoPuddles.push(
        { x: -30, z: 18, r: 4.0 }, { x: -24, z: 26, r: 3.8 }, { x: -14, z: 32, r: 4.2 },
        { x: -34, z: 6, r: 3.6 }, { x: -32, z: -8, r: 3.9 }, { x: -22, z: -24, r: 3.8 },
      );
    }

    const bx = isRound2 ? 2 : -1;
    const bz = -15;
    setUnit(0, [[0, bx, bz, isRound2 ? 48 : 72], [12000, bx, bz, isRound2 ? 44 : 68]]);

    // 4 个精确坐标的幻影分身（全部落在镀金内环醒目区域，分身 C/D 间距 9 码互不重叠）：
    // Clone A (-16, -6) -> Clone C (+2, +4.5) -> 远05 站分身C背后 (+10.2, +9.3)（严格三点一线！）；
    // Clone B (-15, +10) -> Clone D (+1, -4.5) -> 远06 站分身D背后 (+6.9, -9.9)（严格三点一线！）；
    // 核心因果：
    // ① 3.0s..5.5s 远05 从南侧 (+5, +15) 主动跑到分身 C 背后 (+10.2, +9.3)，把分身 A 射线严格拉过分身 C；
    // ② 5.8s 射线方向锁定（lockAt），远05 在 5.8s..6.9s（发炮前 300ms！）彻底侧步撤出通道至 (+4.5, +16)；
    // ③ 7.2s 致命射线喷发：穿透并爆裂清除分身 C，同时继续轰穿远05刚才所站位置，直观证明「射到玩家必死，锁定后必须侧步躲开」！
    setUnit(5, [
      [0, 5, 15, 100], [3000, 5, 15, 100],
      [5500, 10.2, 9.3, 100], [5800, 10.2, 9.3, 100],
      [6900, 4.5, 16, 100], [12000, 4.5, 16, 100],
    ]);
    // #6 同样跑至分身 D 背后 (+6.9, -9.9) 把分身 B 射线拉过分身 D，并在 5.8s 锁定后立刻侧步至 (+12, -4) 彻底避开激光！
    setUnit(6, [
      [0, 11, -5, 100], [3000, 11, -5, 100],
      [5500, 6.9, -9.9, 100], [5800, 6.9, -9.9, 100],
      [6900, 12, -4, 100], [12000, 12, -4, 100],
    ]);
    // 其余 10 名队员全部站在北侧（首领脚下 z <= -11.5）或南侧安全区（z >= +14.5），全员距两条射线通道 >= 6 码，绝零交叉穿帮！
    const safeSpots = [
      [1, bx - 1.5, -11.5], [2, bx + 1.5, -12.5],
      [3, bx - 4.5, -11.5], [4, bx - 2.5, -13.5],
      [7, -8, -14], [8, -7, 14.5], [9, -2, 15.5], [10, 1, 17],
      [11, -1, -18], [12, -4, 17.5],
    ];
    safeSpots.forEach(([uid, x, z]) => placeStatic(uid, x, z, 100));

    casts.push([S + 400, S + 2400, 1307759, -1, 0, '', '凯瑟雷扎尔']);
    marks.push([S + 3000, S + 7000, 1308484, 5, 0], [S + 3000, S + 7000, 1308484, 6, 0]);
    demoBeams.push({
      burstAt: S + 2400,
      spawnAt: S + 2400,
      aimStart: S + 3000,
      lockAt: S + 5800,
      fireStart: S + 7200,
      fireEnd: S + 11500,
      clones: [
        { x: -16, z: -6, role: 'shooter', targetUid: 5, clearIdx: 2, aimEnd: { x: 2, z: 4.5 } },
        { x: -15, z: 10, role: 'shooter', targetUid: 6, clearIdx: 3, aimEnd: { x: 1, z: -4.5 } },
        { x: 2, z: 4.5, role: 'target', clearAt: S + 8400 },
        { x: 1, z: -4.5, role: 'target', clearAt: S + 9100 },
      ],
    });
    notes.push([S + 2400, S + 4200, '满 100 能量 · 召唤 4 个幻影分身', '全团凭 [淬] 硬吃幻影之怒', 0xc084fc]);
    notes.push([S + 4200, S + 5800, '被锁定者站对侧分身背后 · 拉直射线', '三点一线穿过目标分身，其余队友远离通道', 0xf59e0b]);
    notes.push([S + 5800, S + 7200, '射线方向已锁定 · 立刻侧步撤出！', '激光穿过分身仍会继续向前秒杀玩家', 0xef4444]);
    notes.push([S + 7200, S + 11400, '幻影湮灭喷发 · 穿透清除分身！', '锁定者已提前侧步保命，激光顺势消掉分身', 0x34d399]);
    labels3d.push({ a: S + 2600, b: S + 11400, pos: { x: -16, z: -6 }, text: '幻影分身 A（发射线）', color: '#e879f9' });
    labels3d.push({ a: S + 2600, b: S + 8400, pos: { x: 2, z: 4.5 }, text: '幻影分身 C（待清除）', color: '#c084fc' });
    labels3d.push({ a: S + 8400, b: S + 11000, pos: { x: 2, z: 4.5 }, text: '分身 C 已被射线清除！', color: '#34d399' });
    labels3d.push({ a: S + 3100, b: S + 5800, uid: 5, text: '远05 站分身C背后 · 拉直射线', color: '#ff6b81' });
    labels3d.push({ a: S + 5800, b: S + 7600, uid: 5, text: '射线已锁定！侧步躲避致命激光', color: '#fbbf24' });
  }

  // ── 蠕动的疯狂（H slot 4 / M slot 5）：外围滚球 → 专人拦截 → 5s加速贴边放黑水 ─
  else if ((slot === 4 && !isMythic) || (slot === 5 && isMythic)) {
    setUnit(0, [[0, 0, 0, 64], [12000, 0, 0, 60]]);
    // 坦与大团在中场干净区域输出，远离外围滚球与黑水
    const midRaid = [
      [1, 0, 8], [2, 5, 7], [3, -4, 6], [4, 4, 4],
      [5, -8, -8], [6, 8, -8], [9, 10, 10], [10, -10, 10], [11, 0, -11], [12, 12, 0],
    ];
    midRaid.forEach(([uid, x, z]) => placeStatic(uid, x, z, 100));

    // 撞球位 #7（左侧）与 #8（右侧）：主动迎向边缘滚来的疯狂宝珠，3.4s 撞球获 5s 加速，带到靠边但不碰墙处 8.4s 落水！
    setUnit(7, [
      [0, -15, 6, 100], [1200, -18, 9, 100], [3400, -24, 14, 92],
      [6000, -34, 19, 82], [8400, -39, 20, 74],
      [10200, -24, 12, 86], [12000, -18, 10, 94],
    ]);
    setUnit(8, [
      [0, 15, -6, 100], [1400, 20, -10, 100], [3800, 25, -14, 90],
      [6400, 35, -18, 80], [8800, 39, -19, 72],
      [10600, 24, -12, 84], [12000, 18, -10, 92],
    ]);
    marks.push([S + 3400, S + 8400, 1305273, 7, 0], [S + 3800, S + 8800, 1305273, 8, 0]);
    damage.push([S + 3400, 7, 1305273, 0], [S + 3800, 8, 1305273, 0]);
    demoPuddles.push({ x: -34, z: -22, r: 3.6 }, { x: 34, z: 22, r: 3.6 });

    notes.push([S + 400, S + 3400, '边缘刷出疯狂宝珠滚向首领', '切勿让宝珠撞到首领给全团挂病', 0xc084fc]);
    notes.push([S + 3400, S + 8400, '拦截撞球 · 获 5 秒加速带边放水', '别一人叠多层，贴边但勿碰虚空墙', 0xf59e0b]);
    notes.push([S + 8400, S + 11800, isMythic ? '落 10 分钟黑水 + 史诗游荡黑水' : '落 10 分钟黑水 · 中场保持干净', isMythic ? '全团盯紧紫红游荡黑水轨迹绕开' : '把黑水全留在外围，中场留足走位', 0x34d399]);
    labels3d.push({ a: S + 600, b: S + 3400, uid: 7, text: '远07 · 主动迎球拦截', color: '#c084fc' });
    labels3d.push({ a: S + 3500, b: S + 8400, uid: 7, text: '5秒加速 · 贴边但不碰墙放水', color: '#f59e0b' });
    labels3d.push({ a: S + 8500, b: S + 11800, pos: { x: -39, z: 20 }, text: '10分钟黑水贴边落地', color: '#34d399' });
  }

  // ── 英雄 Slot 6: 30% 血量转阶段 · 当场中止深渊领域，瞬移场边进入二阶段 ───────
  else if (slot === 6 && !isMythic) {
    setUnit(0, [[0, 0, -2, 32.5], [4600, 0, -2, 30.0], [5600, 0, -2, 29.8], [7600, 0, -22, 29.2], [12000, 0, -22, 28.0]]);
    setUnit(1, [[0, 0, 8, 100], [5600, 0, 8, 100], [8600, -10, -12, 100], [12000, -10, -12, 100]]);
    setUnit(2, [[0, 12, 6, 100], [5600, 12, 6, 100], [8600, 10, -12, 100], [12000, 10, -12, 100]]);
    const spread = [
      [3, -4, 7, -6, -4], [4, 4, 7, 6, -4],
      [5, -10, 14, -12, 4], [6, -3, 16, -4, 6], [7, 4, 16, 4, 6],
      [8, 12, 14, 12, 4], [9, -14, 8, -16, -2], [10, 14, 8, 16, -2],
      [11, -6, 19, -8, 10], [12, 6, 19, 8, 10],
    ];
    spread.forEach(([uid, sx, sz, ex, ez]) => {
      setUnit(uid, [[0, sx, sz, 100], [5400, sx, sz, 100], [9000, ex, ez, 100], [12000, ex, ez, 100]]);
    });
    demoPuddles.push({ x: -34, z: 16, r: 3.8 }, { x: 34, z: 18, r: 3.8 }, { x: -32, z: -18, r: 3.8 });
    signals.push([S + 600, 1306631, 0, '起手']);
    notes.push([S + 600, S + 4900, '血量逼近 30% · 深渊领域起手', '压过 30% 将当场打断中止牢笼', 0xc084fc]);
    notes.push([S + 4900, S + 11500, '30% 血量转入二阶段「湮灭终局」！', '不再关笼，全团重整站位准备轮换接拳', 0xfbbf24]);
    labels3d.push({ a: S + 4900, b: S + 9000, uid: 0, text: '30% 转阶段 · 中止牢笼转场', color: '#fbbf24' });
  }

  // ── 二阶段深渊突袭（H slot 7/8 & M slot 7/8）：双坦 200% 易伤严格轮换 + 安全半场 ─
  else {
    const isExecute = (slot === 8);
    setUnit(0, [[0, 0, -14, isExecute ? 7.5 : 27], [11200, 0, -14, isExecute ? 0.0 : 21], [12000, 0, -14, isExecute ? 0.0 : 20]]);
    demoPuddles.push(
      { x: -34, z: 14, r: 4.0 }, { x: -28, z: 26, r: 3.8 },
      { x: 34, z: 12, r: 4.0 }, { x: 26, z: 26, r: 3.8 },
    );

    // 拳 #1（左侧 (-11, -6) @ 4.4s）：坦 A (#1) 接拳 -> 叠 15s [易] 200%易伤 -> 立刻撤出！
    // 拳 #2（右侧 (+11, -6) @ 9.6s）：坦 B (#2, 无易伤) 立刻补位接拳！
    setUnit(1, [
      [0, -8, -4, 100], [1800, -11, -6, 100], [4500, -11, -6, 62],
      [6200, -4, 6, 78], [12000, -4, 6, 92],
    ]);
    setUnit(2, [
      [0, 6, 4, 100], [5000, 6, 4, 100],
      [7400, 11, -6, 100], [9700, 11, -6, 60], [12000, 11, -6, 84],
    ]);
    // 其余 10 名队员：第一拳全部撤到右侧安全半场 (+8..+18)，第二拳全部折返左侧安全半场 (-8..-18)，远离场边虚空束缚！
    const p2Mates = [
      [3, 8, -4, -9, -4], [4, 11, -2, -12, -2],
      [5, 10, 4, -10, 4], [6, 14, 6, -14, 6], [7, 16, 1, -16, 1],
      [8, 9, 10, -9, 10], [9, 14, 12, -14, 12], [10, 18, 8, -18, 8],
      [11, 8, 14, -8, 14], [12, 13, 15, -13, 15],
    ];
    p2Mates.forEach(([uid, rx, rz, lx, lz]) => {
      setUnit(uid, [
        [0, rx * 0.6, rz, 100], [2200, rx, rz, 100], [5400, rx, rz, 100],
        [7600, lx, lz, 100], [12000, lx, lz, 100],
      ]);
    });

    casts.push([S + 600, S + 4400, 1309805, 1, 0, '', '凯瑟雷扎尔']);
    casts.push([S + 5800, S + 9600, 1309805, 2, 0, '', '凯瑟雷扎尔']);
    damage.push([S + 4410, 1, 1309805, 0], [S + 9610, 2, 1309805, 0]);
    demoSlams.push({ a: S + 600, impact: S + 4400, end: S + 5400, x: -11, z: -6, bossX: 0, bossZ: -14, radius: 4.8, arc: 1.15, uid: 1 });
    demoSlams.push({ a: S + 5800, impact: S + 9600, end: S + 10600, x: 11, z: -6, bossX: 0, bossZ: -14, radius: 4.8, arc: 1.15, uid: 2 });
    notes.push([S + 600, S + 4600, '第一拳（左）· 坦 #01 接圈叠 200% 易伤', '其余人撤右侧安全半场躲喷发', 0x4df5a8]);
    notes.push([S + 5400, S + 10200, '坦 #01 带 [易] 撤出 · 坦 #02 换接右拳！', '连吃必死，严格轮换 + 大团折返左侧', 0xef4444]);
    labels3d.push({ a: S + 800, b: S + 4500, uid: 1, text: '坦01 接第1拳', color: '#4df5a8' });
    labels3d.push({ a: S + 4500, b: S + 10500, uid: 1, text: '200%易伤 · 换人撤出！', color: '#ef4444' });
    labels3d.push({ a: S + 5600, b: S + 9800, uid: 2, text: '坦02 轮换接第2拳', color: '#38bdf8' });

    if (isMythic) {
      // 史诗二阶段叠加一只边缘分身从南向北射出一道侧翼射线（完全避开团队安全走位）
      demoBeams.push({
        burstAt: S + 3200,
        spawnAt: S + 3200,
        aimStart: S + 3800,
        lockAt: S + 5800,
        fireStart: S + 6200,
        fireEnd: S + 10600,
        clones: [
          { x: -24, z: 22, role: 'shooter', targetUid: -1, clearIdx: 1, aimEnd: { x: 24, z: 22 } },
          { x: 24, z: 22, role: 'target', clearAt: S + 8200 },
        ],
      });
    }
  }

  return { slot, S, kfs, casts, damage, marks, fx, signals, notes, labels3d, demoBeams, demoPuddles, demoSlams };
}

export function build2903DemoData(isMythic = false) {
  const tracks = Array.from({ length: 13 }, () => []);
  const casts = [];
  const damage = [];
  const marks = [];
  const fx = [];
  const signals = [];
  const notes = [];
  const demoMeta = {
    isMythic,
    slots: {},
  };

  for (let slot = 0; slot < 9; slot++) {
    const cfg = makeSlotConfig(slot, isMythic);
    for (let uid = 0; uid < 13; uid++) {
      tracks[uid].push(...buildTrackSamples(cfg.S, cfg.kfs[uid], uid, cfg.kfs, cfg));
    }
    casts.push(...cfg.casts);
    damage.push(...cfg.damage);
    marks.push(...cfg.marks);
    fx.push(...cfg.fx);
    signals.push(...cfg.signals);
    notes.push(...cfg.notes);
    demoMeta.slots[slot] = {
      start: cfg.S,
      end: cfg.S + DEMO_SLOT_DUR_MS,
      labels3d: cfg.labels3d,
      demoBeams: cfg.demoBeams,
      demoPuddles: cfg.demoPuddles,
      demoSlams: cfg.demoSlams,
    };
  }

  casts.sort((a, b) => a[0] - b[0]);
  damage.sort((a, b) => a[0] - b[0]);
  marks.sort((a, b) => a[0] - b[0]);
  fx.sort((a, b) => a[0] - b[0]);
  signals.sort((a, b) => a[0] - b[0]);
  notes.sort((a, b) => a[0] - b[0]);

  return {
    key: 2903,
    name: '凯瑟雷扎尔',
    isDemo: true,
    isMythic,
    demoMeta,
    duration: 9 * DEMO_SLOT_STRIDE_MS,
    colors: [0xffd066],
    boss: 0,
    count: 1,
    tracks,
    adds: [],
    npcs: [0],
    dead: [9999999],
    labels: ['凯瑟雷扎尔'],
    roles: DEMO_ROLES,
    tanks: [1, 2],
    casts,
    marks,
    hits: [],
    waves: [],
    damage,
    signals,
    stops: [],
    air: [],
    fx,
    notes,
    sim: false,
    book: {
      1306631: ['深渊领域', 0xffd066],
      1306935: ['深渊冲撞', 0xffd066],
      1307468: ['深渊冲撞', 0xffd066],
      1325041: ['深渊冲撞', 0xffd066],
      1307759: ['幻影回响', 0xffd066],
      1308484: ['幻影湮灭', 0xff6b81],
      1305273: ['蠕动的疯狂', 0xc084fc],
      1309805: ['深渊突袭', 0xffd066],
    },
    map: {
      radius: 52,
      area: Array.from({ length: 32 }, (_, i) => {
        const a = (i / 32) * Math.PI * 2;
        return [Number((Math.cos(a) * 52).toFixed(2)), Number((Math.sin(a) * 52).toFixed(2))];
      }),
      pads: [],
      bridges: [],
      holes: [],
      pins: [],
    },
  };
}

// 专属电影运镜：让每一章沙盘演示都把镜头精准对准「真正执行机制的人或分身」！
export function compute2903DemoCamera(slot, demoFrac, isMythic, poses) {
  const f = clamp(demoFrac, 0, 1);

  // 幻影回响（H slot 3/5, M slot 4/6）：
  // 0.00..0.24 特写聚焦左上分身A生成 -> 0.24..0.58 同时构图「分身A → 分身C → 站在分身C背后的远05」 -> 0.58..1.00 居中展示锁定侧步躲避 + 双激光穿透清除分身！
  const isEcho = (slot === 3 && !isMythic) || (slot === 4 && isMythic) || (slot === 5 && !isMythic) || (slot === 6 && isMythic);
  if (isEcho) {
    const p5 = poses?.[5] || { x: 10, z: 6.2 };
    if (f < 0.24) {
      const u = f / 0.24;
      return { x: lerp(-4, -12, u), y: 2.0, z: lerp(-2, -4, u), yaw: -0.14 * u, pitch: lerp(0.76, 0.58, u), dist: lerp(52, 38, u) };
    }
    if (f < 0.58) {
      const u = (f - 0.24) / 0.34;
      // 镜头中心落在分身 A (-16,-6) 与 远05 (+10,+6) 的黄金中段，让三点一线全貌无裁切呈现在画面中央
      const midX = lerp(-12, clamp(p5.x * 0.25 - 2.5, -6, 2), u);
      const midZ = lerp(-4, clamp(p5.z * 0.3, -2, 3), u);
      return { x: midX, y: 1.8, z: midZ, yaw: lerp(-0.14, 0.02, u), pitch: lerp(0.58, 0.76, u), dist: lerp(38, 52, u) };
    }
    const u = (f - 0.58) / 0.42;
    return { x: lerp(-1, -1.5, u), y: 1.6, z: lerp(1.5, 1, u), yaw: lerp(0.02, 0, u), pitch: lerp(0.76, 0.84, u), dist: lerp(52, 58, u) };
  }

  // 蠕动的疯狂（H slot 4, M slot 5）：镜头紧跟外围撞球位 #7（迎球拦截 → 5秒加速带边放水）
  const isOrb = (slot === 4 && !isMythic) || (slot === 5 && isMythic);
  if (isOrb) {
    const p7 = poses?.[7] || { x: -24, z: 12 };
    return { x: p7.x * 0.72, y: 1.6, z: p7.z * 0.72, yaw: -0.25, pitch: 0.76, dist: 56 };
  }

  // 深渊冲撞（slot 1 & M slot 2）：紧凑俯拍牢笼中轴与左右半场喷发（留出顶栏安全区不遮首领姓名板）
  if (slot === 1 || (slot === 2 && isMythic)) {
    return { x: 0, y: 1.5, z: 1.5, yaw: 0, pitch: 0.84, dist: 50 };
  }

  // 深渊领域（slot 0 & 二轮）：聚焦首领与 10 码分摊圈 + 圈外待命组
  if (slot === 0 || (slot === 2 && !isMythic) || (slot === 3 && isMythic)) {
    return { x: 0, y: 1.6, z: 10, yaw: 0, pitch: 0.76, dist: 48 };
  }

  // 30% 转阶段 / 二阶段深渊突袭双坦换接：稳居中轴展示双坦轮换与安全半场
  return { x: 0, y: 1.5, z: -2, yaw: 0, pitch: 0.80, dist: 54 };
}
