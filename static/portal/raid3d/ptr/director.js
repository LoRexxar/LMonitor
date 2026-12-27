// 12.2 实景 3D 教学导演模块：音画锚点对齐、分句字幕、战术提示牌、跳切横幅与自动取景。
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

export function fmtClock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
}

function pickPrimarySpan(spans, packRow) {
  if (!Array.isArray(spans) || !spans.length) return null;
  if (spans.length === 1) return spans[0];
  const anchor = Number.isFinite(packRow?.出手) ? packRow.出手
    : Number.isFinite(packRow?.锚点) ? packRow.锚点 : null;
  if (anchor !== null) {
    const hit = spans.find(([lo, hi]) => anchor >= lo && anchor <= hi);
    if (hit) return hit;
  }
  return spans.reduce((best, cur) => (cur[1] - cur[0] > best[1] - best[0] ? cur : best), spans[0]);
}

export function resolveChapterWindow(row, packRow, data, idx) {
  const durMs = Math.max(1000, ((row?.b ?? 8) - (row?.a ?? 0)) * 1000);
  if (packRow?.实战?.length && data?.实战) {
    const D = data.实战;
    const primary = pickPrimarySpan(packRow.实战, packRow);
    const spanLo = primary[0];
    const spanHi = Math.max(spanLo + 400, primary[1]);
    const maxDurMs = Number.isFinite(D.duration) && D.duration > 0 ? Math.max(D.duration, spanHi) : spanHi;

    const castAt = Number.isFinite(packRow.出手) && packRow.出手 >= spanLo && packRow.出手 <= spanHi
      ? packRow.出手 : null;
    const anchorAt = Number.isFinite(packRow.锚点) && packRow.锚点 >= spanLo && packRow.锚点 <= spanHi
      ? packRow.锚点 : null;
    const focusMs = castAt ?? anchorAt ?? (spanLo + spanHi) * 0.5;

    const rawCue = Number.isFinite(packRow.字幕亮点) ? packRow.字幕亮点 : durMs * 0.54;
    const cueFrac = clamp(rawCue / durMs, 0.30, 0.72);
    const beforeAudio = cueFrac * durMs;
    const afterAudio = (1 - cueFrac) * durMs;

    const isExtended = durMs >= 11500;
    const MIN_RATE = isExtended ? 0.45 : 0.72;
    const MAX_RATE = 1.38;

    // 1) 前半段：让关键出手/锚点对准旁白重点（字幕亮点），避免技能在片头 1 秒就放完。
    const availBefore = focusMs - spanLo;
    let winLo = spanLo;
    if (availBefore < beforeAudio * MIN_RATE) {
      // 技能触发过早：从实战时间轴向前借取自然前摇；扩展因果长章最多借 3.5 秒，避免跨入上一机制。
      const targetBefore = isExtended
        ? Math.min(beforeAudio * 0.72, availBefore + 3500)
        : beforeAudio * 0.92;
      winLo = Math.max(0, focusMs - targetBefore);
    } else if (availBefore > beforeAudio * MAX_RATE) {
      // 前置跨度过长（例如 8 秒超长前摇）：严格限制前段倍速不超过 MAX_RATE，保持观感平滑不跳帧。
      winLo = focusMs - beforeAudio * MAX_RATE;
    }

    // 2) 后半段：限制尾段快进速度不超过 1.38x；扩展因果长章严控不越界切入下一机制，以舒缓慢放保持焦点。
    const availAfter = spanHi - focusMs;
    let winHi = spanHi;
    if (availAfter > afterAudio * MAX_RATE) {
      winHi = focusMs + afterAudio * MAX_RATE;
    } else if (availAfter < afterAudio * MIN_RATE) {
      const targetAfter = isExtended
        ? Math.min(afterAudio * 0.72, availAfter + 1500)
        : afterAudio * 0.92;
      winHi = Math.min(maxDurMs, focusMs + targetAfter);
    }

    // 保证严格单调递增，避免极短边界退化。
    const safeFocus = clamp(focusMs, winLo + 120, Math.max(winLo + 240, winHi - 120));
    const safeHi = Math.max(safeFocus + 120, winHi);
    const rateBefore = (safeFocus - winLo) / Math.max(1, beforeAudio);
    const rateAfter = (safeHi - safeFocus) / Math.max(1, afterAudio);
    return {
      kind: '实战',
      D,
      winLo,
      focusMs: safeFocus,
      winHi: safeHi,
      cueFrac,
      rateBefore,
      rateAfter,
      spanLo,
      spanHi,
      durMs,
    };
  }

  const D = data?.推演 || data?.实战;
  const chapters = D?.chapters || [];
  const expectedStart = 600000 + idx * 15000;
  const match = chapters.find(c => Math.abs(c[0] - expectedStart) < 1000)
    || chapters.find(c => packRow?.技能 && c[2] === packRow.技能)
    || chapters[idx]
    || chapters[0];
  const winLo = match ? match[0] : 0;
  const winHi = match ? Math.max(match[0] + 500, match[1]) : Math.max(1000, D?.duration || 10000);
  return {
    kind: D === data?.推演 ? '推演' : '实战',
    D,
    winLo,
    focusMs: (winLo + winHi) * 0.5,
    winHi,
    cueFrac: 0.5,
    rateBefore: 1,
    rateAfter: 1,
    spanLo: winLo,
    spanHi: winHi,
    durMs,
  };
}

export function evalChapterTime(win, frac) {
  const f = clamp(frac, 0, 1);
  if (f <= win.cueFrac) {
    const u = win.cueFrac > 1e-6 ? f / win.cueFrac : 0;
    return win.winLo + u * (win.focusMs - win.winLo);
  }
  const u = 1 - win.cueFrac > 1e-6 ? (f - win.cueFrac) / (1 - win.cueFrac) : 1;
  return win.focusMs + u * (win.winHi - win.focusMs);
}

export function resolveBattleTime(data, boss, mode, chapterIdx, mediaTime) {
  const rows = boss?.rows || [];
  if (mode === 1 && data?.实战) {
    const D = data.实战;
    const maxMs = D.duration || (boss?.times?.[1] ? boss.times[1] * 1000 : 1e9);
    const tMs = clamp(mediaTime * 1000, 0, maxMs);
    let idx = rows.findLastIndex(r => r.s != null && r.s <= mediaTime + 0.001);
    if (idx < 0) idx = chapterIdx;
    return {
      kind: '实战',
      D,
      tMs,
      idx: clamp(idx, 0, Math.max(0, rows.length - 1)),
      frac: 0,
      win: null,
    };
  }

  let idx = rows.findIndex(r => mediaTime < r.b - 0.0003);
  if (idx < 0) idx = clamp(chapterIdx, 0, Math.max(0, rows.length - 1));
  const row = rows[idx] || rows[0];
  const packRow = data?.rows?.[idx];
  const frac = row && row.b > row.a ? clamp((mediaTime - row.a) / (row.b - row.a), 0, 1) : 0;
  const win = resolveChapterWindow(row, packRow, data, idx);
  const tMs = evalChapterTime(win, frac);
  return { kind: win.kind, D: win.D, tMs, idx, frac, win };
}

export function buildTransitionInfo(data, boss, idx) {
  const rows = boss?.rows || [];
  if (idx <= 0 || idx >= rows.length) return null;
  const prevWin = resolveChapterWindow(rows[idx - 1], data?.rows?.[idx - 1], data, idx - 1);
  const curWin = resolveChapterWindow(rows[idx], data?.rows?.[idx], data, idx);
  const prevRow = rows[idx - 1];
  const curRow = rows[idx];
  const phaseChanged = Boolean(prevRow?.phase && curRow?.phase && prevRow.phase !== curRow.phase);
  const phase = curRow?.phase ? ` · ${curRow.phase}` : '';

  if (prevWin.kind === '实战' && curWin.kind === '推演') {
    return {
      type: 'mode-sim',
      badge: phaseChanged ? '阶段切换 · 推演' : '切换推演',
      text: `后续暂无实测录像 · 切换至手册机制推演${phase}`,
      accent: '#6df2de',
    };
  }
  if (prevWin.kind === '推演' && curWin.kind === '实战') {
    return {
      type: 'mode-real',
      badge: phaseChanged ? '阶段切换 · 实战' : '返回实战',
      text: `切换回真实战斗日志${phase}`,
      accent: '#ffcf6b',
    };
  }
  if (prevWin.kind === '实战' && curWin.kind === '实战') {
    const gapMs = curWin.winLo - prevWin.winHi;
    if (gapMs >= 10000) {
      const sec = Math.round(gapMs / 1000);
      return {
        type: 'skip',
        gapSec: sec,
        badge: phaseChanged ? `阶段切换 · 略去 ${sec} 秒` : `已略去 ${sec} 秒`,
        text: `跳至 ${fmtClock(curWin.winLo)}${phase}`,
        accent: phaseChanged ? '#ffd36b' : '#ffcf6b',
      };
    }
    if (gapMs <= -5000) {
      const sec = Math.round(-gapMs / 1000);
      return {
        type: 'rewind',
        gapSec: sec,
        badge: '回看',
        text: `回看 ${fmtClock(curWin.winLo)}${phase}`,
        accent: '#7ce8ff',
      };
    }
  }
  if (phaseChanged) {
    return {
      type: 'phase',
      badge: '进入新阶段',
      text: curRow.phase,
      accent: '#ffd36b',
    };
  }
  return null;
}

export function splitNarrationClauses(say) {
  const text = String(say || '').trim();
  if (!text) return [];
  const sentences = text.match(/[^。！？；]+[。！？；]?/g) || [text];
  const clauses = [];
  for (const raw of sentences) {
    const s = raw.trim();
    if (!s) continue;
    if (s.length <= 28) {
      clauses.push(s);
      continue;
    }
    const parts = s.split(/(?<=，)/);
    let buf = '';
    for (const part of parts) {
      if (buf && (buf + part).length > 26) {
        clauses.push(buf.trim());
        buf = part;
      } else {
        buf += part;
      }
    }
    if (buf.trim()) clauses.push(buf.trim());
  }
  return clauses.length ? clauses : [text];
}

export function activeSubtitle(row, frac) {
  const hasLogic = Array.isArray(row?.logic) && row.logic.length === 3;
  const stepTag = hasLogic
    ? (frac < 0.36 ? '机制' : frac < 0.68 ? '因果' : '应对')
    : '';
  const clauses = splitNarrationClauses(row?.say);
  if (!clauses.length) {
    const fallback = row?.tip && row.tip !== row.skill ? row.tip : row?.skill || '';
    return fallback ? { text: fallback, index: 0, total: 1, stepTag } : null;
  }
  const weights = clauses.map(c => Math.max(4, c.replace(/[，。！？；、\s]/g, '').length));
  const totalWeight = weights.reduce((a, b) => a + b, 0);
  const target = clamp(frac, 0, 0.9999) * totalWeight;
  let acc = 0;
  for (let i = 0; i < clauses.length; i++) {
    acc += weights[i];
    if (target <= acc || i === clauses.length - 1) {
      return { text: clauses[i], index: i, total: clauses.length, stepTag };
    }
  }
  return { text: clauses[clauses.length - 1], index: clauses.length - 1, total: clauses.length, stepTag };
}

export function buildMechanicCard(row, frac = 0) {
  if (!row) return null;
  const skill = String(row.skill || '').trim();
  const phase = String(row.phase || '').trim();
  const tip = String(row.tip || '').trim();
  const hasLogic = Array.isArray(row.logic)
    && row.logic.length === 3
    && row.logic.every(s => String(s || '').trim().length > 0);
  if (hasLogic) {
    const f = clamp(Number.isFinite(frac) ? frac : 0, 0, 1);
    const activeStep = f < 0.36 ? 0 : f < 0.68 ? 1 : 2;
    return {
      skill,
      phase,
      tip,
      hasLogic: true,
      activeStep,
      steps: [
        { key: 'what', badge: '机制', label: '① 机制是什么', accent: '#38bdf8', text: String(row.logic[0]).trim() },
        { key: 'why', badge: '因果', label: '② 为什么关键', accent: '#f59e0b', text: String(row.logic[1]).trim() },
        { key: 'how', badge: '应对', label: '③ 如何应对', accent: '#34d399', text: String(row.logic[2]).trim() },
      ],
    };
  }
  const steps = [];
  if (tip && tip !== skill) {
    steps.push({ key: 'what', badge: '要点', label: '机制要点', accent: '#38bdf8', text: tip });
  }
  const say = String(row.say || '').trim();
  if (say) {
    steps.push({ key: 'how', badge: '说明', label: '机制说明', accent: '#34d399', text: say });
  }
  if (!steps.length && !skill) return null;
  return {
    skill,
    phase,
    tip,
    hasLogic: false,
    activeStep: -1,
    steps,
  };
}

export function isRedundantHudNote(note, row) {
  if (!note || !row) return false;
  const title = String(note.title || '').trim();
  const tip = String(row.tip || '').trim();
  if (!title || !tip) return false;
  if (title === tip) return true;
  return title.length >= 6 && (tip.includes(title) || title.includes(tip));
}

export function activeNoteAt(D, tMs) {
  const notes = D?.notes;
  if (!Array.isArray(notes) || !notes.length) return null;
  let best = null;
  let bestSpan = Infinity;
  for (let i = 0; i < notes.length; i++) {
    const row = notes[i];
    if (!Array.isArray(row) || row.length < 4) continue;
    const [a, b] = row;
    if (tMs >= a && tMs < b) {
      const span = b - a;
      if (span < bestSpan) {
        bestSpan = span;
        best = row;
      }
    }
  }
  if (!best) return null;
  const [a, b, title, detail, col] = best;
  const alpha = clamp(Math.min((tMs - a) / 150, (b - tMs) / 180), 0, 1);
  const accent = typeof col === 'number'
    ? '#' + (col >>> 0).toString(16).padStart(6, '0').slice(-6)
    : '#6df2de';
  return { title, detail: detail || '', accent, alpha, start: a, end: b };
}

export function syntheticCastAt(kind, row, frac) {
  if (kind !== '推演' || !row?.skill) return null;
  const start = 0.06;
  const end = 0.78;
  if (frac < start || frac > end) return null;
  const pct = clamp((frac - start) / (end - start), 0, 1);
  const durSec = Math.max(1, (row.b ?? 8) - (row.a ?? 0));
  const leftSec = Math.max(0, (end - frac) * durSec);
  return {
    tag: '推演示意',
    name: row.skill,
    pct,
    left: leftSec.toFixed(1) + 's',
    accent: '#6df2de',
  };
}

export function activeFocalRaiders(D, tMs, maxCount = 6) {
  const found = [];
  const seen = new Set();
  const push = (id, kind, color) => {
    if (!id || id <= 0 || seen.has(id) || found.length >= maxCount) return;
    seen.add(id);
    found.push({ id, kind, color });
  };

  if (Array.isArray(D?.ammo)) {
    for (const entry of D.ammo) {
      const [a, b, id] = entry;
      if (tMs >= a && tMs <= b) push(id, '弹药', '#61f1ff');
    }
  }
  if (Array.isArray(D?.marks)) {
    for (const entry of D.marks) {
      const [a, b, spellId, dst] = entry;
      if (tMs >= a && tMs <= b && dst > 0) {
        const label = D.book?.[spellId]?.[0] || '点名';
        push(dst, label, '#ff9c54');
      }
    }
  }
  return found;
}

export function computeAutoDirectorView({ D, kind, tMs, poses, npcGroups, radius }) {
  const bossPos = poses?.[0] || { x: 0, z: 0 };
  const baseRadius = radius || D?.map?.radius || 52;

  // 2905 火炮充能/搬弹阶段：平滑带入泰坦炮桥全景，还原原版取景意图。
  if (D?.key === 2905 && kind === '实战' && Array.isArray(D.ready) && D.ready.length) {
    let bridgeWeight = 0;
    for (const [a, b] of D.ready) {
      const w = clamp(Math.min((tMs - a + 1800) / 1600, (b + 10000 - tMs) / 2200), 0, 1);
      if (w > bridgeWeight) bridgeWeight = w;
    }
    if (bridgeWeight > 0.02) {
      const baseDist = clamp(baseRadius * 1.32, 46, 80);
      return {
        x: bossPos.x * 0.25 * (1 - bridgeWeight),
        y: 1.4,
        z: bossPos.z * 0.25 * (1 - bridgeWeight) + 4 * bridgeWeight,
        yaw: 0.95 * bridgeWeight,
        pitch: 0.84 - 0.12 * bridgeWeight,
        dist: baseDist + (clamp(baseRadius * 1.55, 76, 108) - baseDist) * bridgeWeight,
      };
    }
  }

  if (kind === '推演') {
    return {
      x: bossPos.x * 0.25,
      y: 1.5,
      z: bossPos.z * 0.25 + 2.5,
      yaw: 0,
      pitch: 0.78,
      dist: clamp(baseRadius * 1.18, 42, 58),
    };
  }

  // 实战智能聚焦：以首领、当前活跃小怪与点名/搬运队员构造紧凑战术取景框。
  const pts = [{ x: bossPos.x, z: bossPos.z, w: 1.3 }];
  if (Array.isArray(npcGroups)) {
    let addCount = 0;
    for (let i = 1; i < npcGroups.length && addCount < 3; i++) {
      const g = npcGroups[i];
      if (g?.root?.visible) {
        pts.push({ x: g.root.position.x, z: g.root.position.z, w: 0.8 });
        addCount++;
      }
    }
  }
  const focalRaiders = activeFocalRaiders(D, tMs, 4);
  for (const r of focalRaiders) {
    const p = poses?.[r.id];
    if (p && !p.stale && p.hp > 0) {
      pts.push({ x: p.x, z: p.z, w: 0.65 });
    }
  }

  let sx = 0, sz = 0, sw = 0;
  for (const p of pts) {
    sx += p.x * p.w;
    sz += p.z * p.w;
    sw += p.w;
  }
  const cx = sw > 0 ? sx / sw : 0;
  const cz = sw > 0 ? sz / sw : 0;
  // 向场地中心轻微收敛，防止相机飘出场地边缘。
  const tx = clamp(cx * 0.65, -baseRadius * 0.55, baseRadius * 0.55);
  const tz = clamp(cz * 0.65, -baseRadius * 0.55, baseRadius * 0.55);

  let maxSpan = 12;
  for (const p of pts) {
    const d = Math.hypot(p.x - tx, p.z - tz);
    if (d > maxSpan) maxSpan = d;
  }
  const dist = clamp(Math.max(40, maxSpan * 1.72 + 20), 40, clamp(baseRadius * 1.38, 52, 86));
  const pitch = clamp(0.68 + (dist - 40) * 0.004, 0.68, 0.88);
  return { x: tx, y: 1.4, z: tz, yaw: 0, pitch, dist };
}

// 推演模式（D.sim）实时施法演出与专属 3D 场景道具编排（供 ptr-skin.js 驱动）。
const SIM_PROP_MAP = {
  // 2909 萨拉塔斯
  '坠落': ['abyssalEye'],
  '湮灭': ['abyssalEye'],
  '弹幕射击': ['abyssalEye'],
  '蜂拥': ['abyssalEye', 'voidPortal'],
  '视界之门': ['conduitC', 'conduitA'],
  '虚空导能器': ['conduitC', 'conduitA'],
  '集体记忆': ['conduitC', 'conduitA'],
  '深渊倾注': ['conduitFar'],
  '圣光新月': ['radiantDome'],
  '解救': ['radiantDome', 'lightPillars'],
  '永恒细丝': ['singularity'],
  '天启': ['twilightMeteor'],
  '末日': ['twilightMeteor'],
  '吞噬世界之魂': ['worldsoulVortex'],
  // 2910 史诗诺克提纳克斯
  '崩落': ['crystalRing'],
  '共鸣尖啸': ['crystalRing'],
  '音波冲击': ['livingCrystal'],
  '不谐鸣响': ['livingCrystal'],
  '活体水晶': ['livingCrystal'],
  // 史诗补全推演章
  '护盾弹药筒': ['titanDome'],
  '裂隙充能': ['voidRiftCenter'],
  '裂隙撕扯': ['voidRiftPair'],
  '愤怨之焰': ['voidRiftPair'],
  '反应堆护盾': ['bossShield'],
  '主机组件': ['titanCore'],
  '眩光': ['solarPrism'],
};

export function resolveSimChoreography(D, simTime) {
  if (!D?.sim || !Array.isArray(D.chapters) || !D.chapters.length) return null;
  const hit = D.chapters.find(([a, b]) => simTime >= a && simTime < b);
  if (!hit) return null;
  const [a, b, skill] = hit;
  const frac = clamp((simTime - a) / Math.max(1, b - a), 0, 1);
  return {
    active: true,
    skill,
    frac,
    bossCasting: frac >= 0.06 && frac <= 0.78,
    bossImpact: frac >= 0.76 && frac <= 0.92,
    props: SIM_PROP_MAP[skill] || [],
  };
}
