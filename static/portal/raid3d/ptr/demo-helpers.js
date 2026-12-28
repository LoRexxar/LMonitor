// 12.2 世界之核全团本「独立机制沙盘」通用编排基础设施
// 供 demo-2902.js .. demo-2910.js 共用，确保 12 人教学示范团轨迹、坐标映射与槽位元数据结构完全一致。

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
export const lerp = (a, b, f) => a + (b - a) * clamp(f, 0, 1);

export const DEMO_SLOT_STRIDE_MS = 20000;
export const DEMO_SLOT_DUR_MS = 12000;

// 12 人标准教学示范团：
// 1=坦A, 2=坦B, 3/4=近战, 5..10=远程, 11/12=治疗
export const DEMO_ROLES = [-1, 0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 3, 3];

export function sampleKeyframes(kfs, t) {
  if (!kfs?.length) return [t, 0, 14, 100];
  if (t <= kfs[0][0]) return kfs[0];
  const last = kfs[kfs.length - 1];
  if (t >= last[0]) return last;
  for (let i = 0; i < kfs.length - 1; i++) {
    const a = kfs[i], b = kfs[i + 1];
    if (t >= a[0] && t <= b[0]) {
      const f = (t - a[0]) / Math.max(1, b[0] - a[0]);
      const s = f * f * (3 - 2 * f);
      return [t, lerp(a[1], b[1], s), lerp(a[2], b[2], s), lerp(a[3], b[3], f)];
    }
  }
  return last;
}

// 计算世界坐标系朝向 (worldYaw = atan2(dx, dz)，+Z 为 0，+X 为 +pi/2) 并按 stage.js 约定取反写入 p[3]（stage.js 读 angle = -p[3]）
function pickStationaryWorldYaw(uid, lt, absT, wx, wz, allKfs, slotCfg) {
  if (uid === 0) {
    for (const cn of slotCfg?.demoCones || []) {
      if (absT >= cn.a && absT <= cn.end) {
        if ((cn.dirX || 0) * (cn.dirX || 0) + (cn.dirZ || 0) * (cn.dirZ || 0) > 1e-4) {
          return Math.atan2(cn.dirX, cn.dirZ);
        }
      }
    }
    for (const sl of slotCfg?.demoSlams || []) {
      if (absT >= sl.a && absT <= sl.end) {
        const dx = sl.x - wx, dz = sl.z - wz;
        if (dx * dx + dz * dz > 0.25) return Math.atan2(dx, dz);
      }
    }
    for (const bm of slotCfg?.demoBeams || []) {
      if (absT >= bm.a && absT <= bm.fireEnd && Math.hypot((bm.x0 ?? 0) - wx, (bm.z0 ?? 0) - wz) < 5.5) {
        let tx = bm.x1, tz = bm.z1;
        if (bm.targetUid > 0 && allKfs?.[bm.targetUid]) {
          const tp = sampleKeyframes(allKfs[bm.targetUid], lt);
          tx = tp[1]; tz = tp[2];
        }
        if (Number.isFinite(tx) && Number.isFinite(tz)) {
          const dx = tx - wx, dz = tz - wz;
          if (dx * dx + dz * dz > 0.25) return Math.atan2(dx, dz);
        }
      }
    }
    let bestD = Infinity, bestYaw = 0;
    for (const tid of [1, 2]) {
      if (!allKfs?.[tid]) continue;
      const tp = sampleKeyframes(allKfs[tid], lt);
      if (tp[3] <= 0) continue;
      const d = Math.hypot(tp[1] - wx, tp[2] - wz);
      if (d > 0.25 && d < bestD) {
        bestD = d;
        bestYaw = Math.atan2(tp[1] - wx, tp[2] - wz);
      }
    }
    return bestYaw;
  }

  // 团员静止时：若当前槽位开启面向近身幽影/梦魇（如 2909 心灵折磨）或首领较远且身旁有活跃敌方小怪，面向最近威胁；否则面向首领
  const bp = allKfs?.[0] ? sampleKeyframes(allKfs[0], lt) : [lt, 0, 0, 100];
  let tx = bp[1], tz = bp[2];
  const bossDist = Math.hypot(tx - wx, tz - wz);
  const preferProp = Boolean(slotCfg?.faceNearestProp && absT >= (slotCfg.faceNearestProp[0] ?? 0) && absT <= (slotCfg.faceNearestProp[1] ?? Infinity));
  if ((preferProp || bossDist > 16) && slotCfg?.demoProps?.length) {
    let bestPropD = preferProp ? 22 : 14;
    for (const pr of slotCfg.demoProps) {
      if (absT < pr.a || absT > pr.b) continue;
      if (pr.shatteredAt != null && absT >= pr.shatteredAt) continue;
      if (pr.kind !== 'wraith' && pr.kind !== 'add' && pr.kind !== 'echo') continue;
      const f = clamp((absT - pr.a) / Math.max(1, pr.b - pr.a), 0, 1);
      const px = pr.xEnd !== undefined ? lerp(pr.x, pr.xEnd, f) : pr.x;
      const pz = pr.zEnd !== undefined ? lerp(pr.z, pr.zEnd, f) : pr.z;
      const d = Math.hypot(px - wx, pz - wz);
      if (d > 0.5 && d < bestPropD) {
        bestPropD = d;
        tx = px;
        tz = pz;
      }
    }
  }
  const dx = tx - wx, dz = tz - wz;
  return dx * dx + dz * dz > 0.09 ? Math.atan2(dx, dz) : 0;
}

// 将世界坐标 (wx, wz) 转换为 stage.js 轨迹格式 [tMs, z, -x, -worldYaw, hp]（stage.js 读 x = -p[2], z = p[1], yaw = -p[3]）
export function buildTrackSamples(slotStart, kfs, uid = 1, allKfs = null, slotCfg = null, stepMs = 180) {
  const out = [];
  for (let lt = 0; lt <= DEMO_SLOT_DUR_MS; lt += stepMs) {
    const absT = slotStart + lt;
    const [, wx, wz, hp] = sampleKeyframes(kfs, lt);
    const prev = sampleKeyframes(kfs, Math.max(0, lt - 120));
    const next = sampleKeyframes(kfs, Math.min(DEMO_SLOT_DUR_MS, lt + 120));
    const dx = next[1] - prev[1];
    const dz = next[2] - prev[2];
    const worldYaw = dx * dx + dz * dz > 0.015
      ? Math.atan2(dx, dz)
      : pickStationaryWorldYaw(uid, lt, absT, wx, wz, allKfs, slotCfg);
    out.push([
      absT,
      Number(wz.toFixed(2)),
      Number((-wx).toFixed(2)),
      Number((-worldYaw).toFixed(3)),
      Number(hp.toFixed(1)),
    ]);
  }
  return out;
}

export function circleArea(radius = 52, segments = 32) {
  return Array.from({ length: segments }, (_, i) => {
    const a = (i / segments) * Math.PI * 2;
    return [Number((Math.cos(a) * radius).toFixed(2)), Number((Math.sin(a) * radius).toFixed(2))];
  });
}

// 创建单个沙盘槽位的标准上下文（所有自定义 VFX 字段均与 ptr-skin.js createGenericDemoVfx 严格对齐）
export function createSlotContext(slot) {
  const S = slot * DEMO_SLOT_STRIDE_MS;
  const kfs = Array.from({ length: 13 }, () => [[0, 0, 14, 100], [DEMO_SLOT_DUR_MS, 0, 14, 100]]);
  const ctx = {
    slot,
    S,
    kfs,
    casts: [],
    damage: [],
    marks: [],
    fx: [],
    signals: [],
    notes: [],
    air: [],
    labels3d: [],
    demoZones: [],  // [{ a, b, x, z, r, rEnd?, kind:'soak'|'danger'|'fissure'|'void'|'holy'|'arcane'|'eclipse', color? }]
    demoCones: [],  // [{ a, impact, end, x, z, dirX, dirZ, length, arc, color?, kind? }]
    demoBeams: [],  // [{ a, lockAt?, fireStart, fireEnd, x0, z0, x1?, z1?, targetUid?, width?, color? }]
    demoOrbs: [],   // [{ a, b, x0, z0, x1, z1, y0?, y1?, r?, color?, style:'crystal'|'crystal_split'|'meteor'|'void'|'azerite'|'solar' }]
    demoProps: [],  // [{ a, b, x, z, xEnd?, zEnd?, y?, r?, rEnd?, h?, kind:'crystal'|'crystal_split'|'matrix'|'dome'|'rift'|'blackhole'|'echo'|'hammer'|'portal'|'wraith'|'star'|'crescent'|'cannon', color?, crackedAt?, shatteredAt? }]
    demoWaves: [],  // [{ a, b, x, z, r0, r1, color? }]
    demoLines: [],  // [{ a, b, p0:{x,z}|{uid}, p1:{x,z}|{uid}, color?, width? }]
    setUnit(uid, pts) {
      kfs[uid] = pts;
    },
    placeStatic(uid, x, z, hp = 100) {
      kfs[uid] = [[0, x, z, hp], [DEMO_SLOT_DUR_MS, x, z, hp]];
    },
    placeGroup(entries) {
      for (const [uid, x, z, hp = 100] of entries) {
        kfs[uid] = [[0, x, z, hp], [DEMO_SLOT_DUR_MS, x, z, hp]];
      }
    },
  };
  return ctx;
}

export function finalizeBossDemoData({
  key,
  name,
  isMythic = false,
  slotCount,
  makeSlot,
  book = {},
  mapRadius = 52,
  colors = [0xffd066],
  guns = [],
}) {
  const tracks = Array.from({ length: 13 }, () => []);
  const casts = [];
  const damage = [];
  const marks = [];
  const fx = [];
  const signals = [];
  const notes = [];
  const air = [];
  const demoMeta = { isMythic, slots: {} };

  for (let slot = 0; slot < slotCount; slot++) {
    const cfg = makeSlot(slot, isMythic);
    for (let uid = 0; uid < 13; uid++) {
      tracks[uid].push(...buildTrackSamples(cfg.S, cfg.kfs[uid], uid, cfg.kfs, cfg));
    }
    casts.push(...cfg.casts);
    damage.push(...cfg.damage);
    marks.push(...cfg.marks);
    fx.push(...cfg.fx);
    signals.push(...cfg.signals);
    notes.push(...cfg.notes);
    if (cfg.air?.length) air.push(...cfg.air);
    demoMeta.slots[slot] = {
      start: cfg.S,
      end: cfg.S + DEMO_SLOT_DUR_MS,
      labels3d: cfg.labels3d,
      demoZones: cfg.demoZones,
      demoCones: cfg.demoCones,
      demoBeams: cfg.demoBeams,
      demoOrbs: cfg.demoOrbs,
      demoProps: cfg.demoProps,
      demoWaves: cfg.demoWaves,
      demoLines: cfg.demoLines,
    };
  }

  casts.sort((a, b) => a[0] - b[0]);
  damage.sort((a, b) => a[0] - b[0]);
  marks.sort((a, b) => a[0] - b[0]);
  fx.sort((a, b) => a[0] - b[0]);
  signals.sort((a, b) => a[0] - b[0]);
  notes.sort((a, b) => a[0] - b[0]);

  return {
    key,
    name,
    isDemo: true,
    isMythic,
    demoMeta,
    duration: slotCount * DEMO_SLOT_STRIDE_MS,
    colors,
    boss: 0,
    count: 1,
    tracks,
    adds: [],
    npcs: [0],
    dead: [9999999],
    labels: [name],
    roles: DEMO_ROLES,
    tanks: [1, 2],
    casts,
    marks,
    hits: [],
    waves: [],
    damage,
    signals,
    stops: [],
    air,
    ammo: [],
    blast: [],
    boost: [],
    chapters: [],
    crystals: {},
    echo: [],
    objEvents: [],
    objects: [],
    protect: [],
    ready: [],
    revive: [],
    shots: [],
    split: [],
    fx,
    notes,
    guns,
    sim: false,
    book,
    map: {
      radius: mapRadius,
      area: circleArea(mapRadius, 32),
      pads: [],
      bridges: [],
      holes: [],
      pins: [],
    },
  };
}
