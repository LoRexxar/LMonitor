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
    const isExtended = durMs >= 13500;

    // 扩展因果长章（>13.5s）：不再硬拉一镜到底或飘进无关阶段，而是把镜头锁死在当前机制的核心窗口，
    // 按自然战术慢放（约 0.62x–0.92x）循环演示 2–3 遍，确保解说每一秒画面都在演示当前机制。
    if (isExtended) {
      let winLo = spanLo;
      let winHi = spanHi;
      const spanDur = spanHi - spanLo;
      // 如果章节取景本身已精确核定（<= 19s，如 2903 幻影回响 17s、蠕动的疯狂 14s、30%转阶段 13s、深渊突袭两拳 16s），
      // 完整保留审定区间，不再用 castAt+2600 粗暴腰斩后续分身引导或第二拳！
      if (spanDur > 19000) {
        if (anchorAt !== null && castAt !== null && castAt > anchorAt + 500) {
          winLo = Math.max(spanLo, anchorAt - 1800);
          winHi = Math.min(spanHi, castAt + 2600);
        } else if (anchorAt !== null) {
          winLo = Math.max(0, Math.min(spanLo, anchorAt - 2400));
          winHi = Math.min(spanHi, winLo + 13500);
        }
      }
      if (winHi - winLo < 3200) {
        winHi = Math.min(maxDurMs, Math.max(spanHi, winLo + 4800));
      }
      const coreDur = Math.max(1500, winHi - winLo);
      // 期望每遍约 0.78x 慢放，长于 12s 的完整机制窗取 2 遍（约 0.85x–1.15x），短窗取 2–3 遍
      const targetRate = coreDur >= 13000 ? 0.92 : 0.72;
      const loops = clamp(Math.round(durMs / (coreDur / targetRate)), 1, 3);
      const passDurMs = durMs / loops;
      const playRate = coreDur / Math.max(1, passDurMs * 0.94);
      const safeFocus = clamp(focusMs, winLo + 120, Math.max(winLo + 240, winHi - 120));
      return {
        kind: '实战',
        D,
        winLo,
        focusMs: safeFocus,
        winHi,
        cueFrac: clamp((safeFocus - winLo) / Math.max(1, winHi - winLo), 0.15, 0.85),
        rateBefore: playRate,
        rateAfter: playRate,
        playRate,
        loops,
        spanLo,
        spanHi,
        durMs,
      };
    }

    const beforeAudio = cueFrac * durMs;
    const afterAudio = (1 - cueFrac) * durMs;
    const MIN_RATE = 0.72;
    const MAX_RATE = 1.38;

    // 短章（7–13s）：单遍锚点对齐
    const availBefore = focusMs - spanLo;
    let winLo = spanLo;
    if (availBefore < beforeAudio * MIN_RATE) {
      winLo = Math.max(0, focusMs - beforeAudio * 0.92);
    } else if (availBefore > beforeAudio * MAX_RATE) {
      winLo = focusMs - beforeAudio * MAX_RATE;
    }

    const availAfter = spanHi - focusMs;
    let winHi = spanHi;
    if (availAfter > afterAudio * MAX_RATE) {
      winHi = focusMs + afterAudio * MAX_RATE;
    } else if (availAfter < afterAudio * MIN_RATE) {
      winHi = Math.min(maxDurMs, focusMs + afterAudio * 0.92);
    }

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
      playRate: (safeHi - winLo) / Math.max(1, durMs),
      loops: 1,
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
  const simDur = Math.max(1500, winHi - winLo);
  const loops = durMs >= 15000 ? clamp(Math.round(durMs / (simDur / 0.82)), 1, 3) : 1;
  return {
    kind: D === data?.推演 ? '推演' : '实战',
    D,
    winLo,
    focusMs: (winLo + winHi) * 0.5,
    winHi,
    cueFrac: 0.5,
    rateBefore: 1,
    rateAfter: 1,
    playRate: (simDur * loops) / Math.max(1, durMs),
    loops,
    spanLo: winLo,
    spanHi: winHi,
    durMs,
  };
}

export function evalChapterTime(win, frac) {
  const f = clamp(frac, 0, 1);
  if ((win.loops || 1) > 1) {
    const scaled = f * win.loops;
    const rawPass = Math.min(win.loops - 1, Math.floor(scaled));
    const localF = f >= 1 ? 1 : scaled - rawPass;
    // 每遍末尾留 6% 短暂停顿定格落点结果，便于看清站位后再开始下一遍循环演示。
    const activeF = clamp(localF / 0.94, 0, 1);
    return win.winLo + activeF * (win.winHi - win.winLo);
  }
  if (f <= win.cueFrac) {
    const u = win.cueFrac > 1e-6 ? f / win.cueFrac : 0;
    return win.winLo + u * (win.focusMs - win.winLo);
  }
  const u = 1 - win.cueFrac > 1e-6 ? (f - win.cueFrac) / (1 - win.cueFrac) : 1;
  return win.focusMs + u * (win.winHi - win.focusMs);
}

export function resolveBattleTime(data, boss, mode, chapterIdx, mediaTime, demoOpt = null) {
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
      demoSlot: -1,
      demoFrac: 0,
      liveJustEntered: false,
      loopIndex: 1,
      loopCount: 1,
      playRate: 1,
      stageTag: '实战录像',
    };
  }

  let idx = rows.findIndex(r => mediaTime < r.b - 0.0003);
  if (idx < 0) idx = clamp(chapterIdx, 0, Math.max(0, rows.length - 1));
  const row = rows[idx] || rows[0];
  const packRow = data?.rows?.[idx];
  const frac = row && row.b > row.a ? clamp((mediaTime - row.a) / (row.b - row.a), 0, 1) : 0;
  const win = resolveChapterWindow(row, packRow, data, idx);

  // 两段式教学模式（仅在支持独立机制沙盘的首领且非「仅实战」模式下生效）：
  // 有真实战斗日志的章节：前 68% 播独立机制沙盘，后 32% 切真实击杀日志印证；
  // 无真实战斗日志的纯推演章（如 2909 / 2910-233 / 史诗补全章）：100% 由高精度独立机制沙盘完整承接，绝不退回空壳旧推演。
  if (demoOpt?.data && demoOpt.mode !== 'live') {
    const hasLiveProof = win.kind === '实战';
    const split = (demoOpt.mode === 'demo' || !hasLiveProof) ? 1.01 : clamp(demoOpt.split ?? 0.68, 0.35, 0.9);
    if (frac < split) {
      const demoFrac = clamp(frac / Math.min(1, split), 0, 1);
      const slotMeta = demoOpt.data.demoMeta?.slots?.[idx];
      const slotStart = slotMeta ? slotMeta.start : idx * 20000;
      const slotDur = slotMeta ? (slotMeta.end - slotMeta.start) : 12000;
      const tMs = slotStart + demoFrac * slotDur;
      const durMs = Math.max(1000, ((row?.b ?? 12) - (row?.a ?? 0)) * 1000 * Math.min(1, split));
      return {
        kind: '演示',
        D: demoOpt.data,
        tMs,
        idx,
        frac,
        win: null,
        demoSlot: idx,
        demoFrac,
        liveJustEntered: false,
        loopIndex: 1,
        loopCount: 1,
        playRate: slotDur / durMs,
        stageTag: '独立机制沙盘',
      };
    }
    const liveFrac = clamp((frac - split) / Math.max(0.01, 1 - split), 0, 1);
    const tMs = win.winLo + liveFrac * (win.winHi - win.winLo);
    const durMs = Math.max(1000, ((row?.b ?? 12) - (row?.a ?? 0)) * 1000 * (1 - split));
    return {
      kind: win.kind,
      D: win.D,
      tMs,
      idx,
      frac,
      win,
      demoSlot: -1,
      demoFrac: 0,
      liveJustEntered: (frac - split) < 0.085,
      loopIndex: 1,
      loopCount: 1,
      playRate: (win.winHi - win.winLo) / durMs,
      stageTag: win.kind === '实战' ? '实战录像印证' : '手册推演',
    };
  }

  const tMs = evalChapterTime(win, frac);
  const loopCount = win.loops || 1;
  const loopIndex = loopCount > 1
    ? Math.min(loopCount, Math.floor(clamp(frac, 0, 0.999999) * loopCount) + 1)
    : 1;
  return {
    kind: win.kind,
    D: win.D,
    tMs,
    idx,
    frac,
    win,
    demoSlot: -1,
    demoFrac: 0,
    liveJustEntered: false,
    loopIndex,
    loopCount,
    playRate: win.playRate || 1,
    stageTag: win.kind === '推演' ? '手册推演' : '实战日志',
  };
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

function sampleTrackPoint(track, tMs) {
  if (!Array.isArray(track) || !track.length) return null;
  let lo = 0, hi = track.length - 1;
  if (tMs <= track[0][0]) return { x: -track[0][2], z: track[0][1] };
  if (tMs >= track[hi][0]) return { x: -track[hi][2], z: track[hi][1] };
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (track[mid][0] <= tMs) lo = mid;
    else hi = mid;
  }
  const a = track[lo], b = track[hi];
  const f = (tMs - a[0]) / Math.max(1, b[0] - a[0]);
  return {
    x: -(a[2] + (b[2] - a[2]) * f),
    z: a[1] + (b[1] - a[1]) * f,
  };
}

// 统一计算首领动作状态（Cast / CastReady / Attack / Run / Stand）、真实施法目标朝向与头顶技能读条。
export function resolveBossActionState(D, tMs, bossPos, poses, simChoreo = null) {
  const bx = bossPos?.x ?? 0;
  const bz = bossPos?.z ?? 0;
  const tanks = Array.isArray(D?.tanks) ? D.tanks : [];
  const casts = Array.isArray(D?.casts) ? D.casts : [];
  const damage = Array.isArray(D?.damage) ? D.damage : [];
  const fx = Array.isArray(D?.fx) ? D.fx : [];

  const nearestLiveTank = () => {
    let best = null, bestD = Infinity;
    for (const tid of tanks) {
      const p = poses?.[tid];
      if (!p || p.stale || p.hp <= 0) continue;
      const d = Math.hypot(p.x - bx, p.z - bz);
      if (d < bestD) { bestD = d; best = { id: tid, x: p.x, z: p.z }; }
    }
    return best;
  };

  // 辅助：查询独立机制沙盘当前槽位里由首领发起的定向锥形 / 砸地 / 射线目标点，确保读条和出手朝向与机制严格一致
  const demoSlotMeta = D?.isDemo && D.demoMeta?.slots
    ? D.demoMeta.slots[Math.floor(tMs / 20000)] || null
    : null;
  const activeDemoDirTarget = () => {
    if (!demoSlotMeta) return null;
    for (const cn of demoSlotMeta.demoCones || []) {
      if (tMs >= cn.a && tMs <= cn.end) {
        return {
          x: cn.x + (cn.dirX || 0) * 16,
          z: cn.z + (cn.dirZ || 0) * 16,
          phase: tMs < cn.impact ? 'cast' : (tMs < Math.min(cn.end, cn.impact + 950) ? 'impact' : 'idle'),
        };
      }
    }
    for (const sl of demoSlotMeta.demoSlams || []) {
      if (tMs >= sl.a && tMs <= sl.end) {
        return {
          x: sl.x,
          z: sl.z,
          phase: tMs < sl.impact ? 'cast' : (tMs < Math.min(sl.end, sl.impact + 950) ? 'impact' : 'idle'),
        };
      }
    }
    for (const bm of demoSlotMeta.demoBeams || []) {
      if (tMs >= bm.a && tMs < bm.fireEnd && Math.hypot((bm.x0 ?? 0) - bx, (bm.z0 ?? 0) - bz) < 5.5) {
        let tx = bm.x1, tz = bm.z1;
        if (bm.targetUid > 0 && poses?.[bm.targetUid] && !poses[bm.targetUid].stale) {
          tx = poses[bm.targetUid].x;
          tz = poses[bm.targetUid].z;
        }
        if (Number.isFinite(tx) && Number.isFinite(tz)) {
          return { x: tx, z: tz, phase: 'cast' };
        }
      }
    }
    return null;
  };
  const demoDir = activeDemoDirTarget();

  const demoBossMoving = () => {
    if (!D?.isDemo || !Array.isArray(D.tracks?.[0]) || D.tracks[0].length < 2) return false;
    const pPrev = sampleTrackPoint(D.tracks[0], Math.max(0, tMs - 150));
    const pNext = sampleTrackPoint(D.tracks[0], tMs + 150);
    return Boolean(pPrev && pNext && Math.hypot(pNext.x - pPrev.x, pNext.z - pPrev.z) > 0.16);
  };

  // 1) 正在读条的真实主首领技能
  const activeCast = casts.find(c => c[0] <= tMs && tMs < c[1] && c[4] === 0 && c[5] !== '点名');
  if (activeCast) {
    const [a, b, spellId, targetId] = activeCast;
    const spellName = D?.book?.[spellId]?.[0] || '首领技能';
    let facePoint = null;
    let castTargetId = targetId > 0 ? targetId : -1;
    if (demoDir) {
      facePoint = { x: demoDir.x, z: demoDir.z };
    } else if (targetId > 0 && poses?.[targetId] && !poses[targetId].stale) {
      facePoint = { x: poses[targetId].x, z: poses[targetId].z };
    } else if (!demoBossMoving()) {
      // 战斗日志常不标 CAST_START 目标：从结算瞬间的 DAMAGE 回溯实际承伤坦克/目标位置，使首领读条时正面对准目标！
      const hitsAtEnd = damage.filter(([m, uid, sp]) => sp === spellId && Math.abs(m - b) < 550 && uid > 0 && uid < 31);
      const tankHit = hitsAtEnd.find(h => tanks.includes(h[1])) || hitsAtEnd[0];
      if (tankHit) {
        castTargetId = tankHit[1];
        const liveP = poses?.[tankHit[1]];
        facePoint = (liveP && !liveP.stale) ? { x: liveP.x, z: liveP.z } : sampleTrackPoint(D?.tracks?.[tankHit[1]], tankHit[0]);
      } else {
        facePoint = nearestLiveTank();
        if (facePoint) castTargetId = facePoint.id;
      }
    }
    return {
      anim: 'Cast',
      isCasting: true,
      isImpact: false,
      facePoint,
      targetId: castTargetId,
      overheadCast: {
        name: spellName,
        pct: clamp((tMs - a) / Math.max(1, b - a), 0, 1),
        left: Math.max(0, (b - tMs) / 1000).toFixed(1) + 's',
        accent: '#ffae42',
        kind: 'cast',
      },
    };
  }

  // 2) 刚刚读条结束的释放/重击帧（1.1s 内播 Attack 砸击动作，避免读完立刻变原地晃手）
  const recentCast = casts.findLast(c => c[4] === 0 && c[5] !== '点名' && tMs >= c[1] && tMs < c[1] + 1100);
  if (recentCast) {
    const [, b, spellId, targetId] = recentCast;
    let facePoint = null;
    if (targetId > 0 && poses?.[targetId] && !poses[targetId].stale) {
      facePoint = { x: poses[targetId].x, z: poses[targetId].z };
    } else {
      const hitsAtEnd = damage.filter(([m, uid, sp]) => sp === spellId && Math.abs(m - b) < 550 && uid > 0 && uid < 31);
      const tankHit = hitsAtEnd.find(h => tanks.includes(h[1])) || hitsAtEnd[0];
      facePoint = tankHit ? sampleTrackPoint(D?.tracks?.[tankHit[1]], tankHit[0]) : nearestLiveTank();
    }
    return {
      anim: 'Attack',
      isCasting: false,
      isImpact: true,
      facePoint,
      targetId: -1,
      overheadCast: null,
    };
  }

  // 3) 2903 专属状态：30% 转阶段中止的深渊领域起手信号 + 深渊冲撞蓄力砸拳
  if (D?.key === 2903 && !D?.sim) {
    const abortSig = (D.signals || []).find(s => s[1] === 1306631 && s[3] === '起手' && tMs >= s[0] && tMs < s[0] + 5800);
    if (abortSig) {
      const a0 = abortSig[0];
      const shatterAt = a0 + 4300;
      if (tMs >= a0 && tMs < shatterAt) {
        const tank = nearestLiveTank();
        return {
          anim: 'Cast',
          isCasting: true,
          isImpact: false,
          facePoint: tank,
          targetId: tank?.id ?? -1,
          overheadCast: {
            name: '深渊领域（即将中止）',
            pct: clamp((tMs - a0) / 5000, 0, 0.86),
            left: '30%',
            accent: '#c084fc',
            kind: 'cast',
          },
        };
      }
      if (tMs >= shatterAt && tMs < shatterAt + 1500) {
        return {
          anim: 'Attack',
          isCasting: false,
          isImpact: true,
          facePoint: nearestLiveTank(),
          targetId: -1,
          overheadCast: {
            name: '30% 转阶段 · 牢笼中止',
            pct: 1,
            left: '二阶段',
            accent: '#fbbf24',
            kind: 'cast',
          },
        };
      }
    }

    const impactSlam = fx.find(([a, b, q, tag]) => tag === '冲撞' && tMs >= a && tMs < Math.min(b, a + 900));
    if (impactSlam) {
      const [a, , q] = impactSlam;
      const spot = sampleTrackPoint(D?.tracks?.[q], a);
      return {
        anim: 'Attack',
        isCasting: false,
        isImpact: true,
        facePoint: spot,
        targetId: q,
        overheadCast: null,
      };
    }
    const windupSlam = fx.find(([a, , , tag]) => tag === '冲撞' && tMs >= a - 2300 && tMs < a);
    if (windupSlam) {
      const [a, , q] = windupSlam;
      const spot = sampleTrackPoint(D?.tracks?.[q], a);
      return {
        anim: 'Cast',
        isCasting: true,
        isImpact: false,
        facePoint: spot,
        targetId: q,
        overheadCast: {
          name: '深渊冲撞 · 蓄力砸拳',
          pct: clamp((tMs - (a - 2300)) / 2300, 0, 1),
          left: Math.max(0, (a - tMs) / 1000).toFixed(1) + 's',
          accent: '#4df5a8',
          kind: 'slam',
        },
      };
    }
  }

  // 3.5) 独立机制沙盘：无显式 casts 记录的定向锥形/砸地/首领射线自动驱动施法与重击动作及朝向
  if (demoDir && demoDir.phase !== 'idle') {
    const isImpact = demoDir.phase === 'impact';
    return {
      anim: isImpact ? 'Attack' : 'Cast',
      isCasting: !isImpact,
      isImpact,
      facePoint: { x: demoDir.x, z: demoDir.z },
      targetId: -1,
      overheadCast: null,
    };
  }

  // 4) 推演模式编排
  if (simChoreo?.active) {
    return {
      anim: simChoreo.bossImpact ? 'Attack' : simChoreo.bossCasting ? 'Cast' : 'Stand',
      isCasting: !!simChoreo.bossCasting,
      isImpact: !!simChoreo.bossImpact,
      facePoint: nearestLiveTank(),
      targetId: -1,
      overheadCast: simChoreo.bossCasting ? {
        name: simChoreo.skill,
        pct: clamp((simChoreo.frac - 0.06) / 0.72, 0, 1),
        left: '推演',
        accent: '#6df2de',
        kind: 'sim',
      } : null,
    };
  }

  // 5) 沙盘首领移动期不强锁坦克朝向（避免首领背对行进方向倒着飘走）
  if (D?.isDemo && Array.isArray(D.tracks?.[0]) && D.tracks[0].length > 1) {
    const pPrev = sampleTrackPoint(D.tracks[0], Math.max(0, tMs - 150));
    const pNext = sampleTrackPoint(D.tracks[0], tMs + 150);
    if (pPrev && pNext && Math.hypot(pNext.x - pPrev.x, pNext.z - pPrev.z) > 0.16) {
      return {
        anim: null,
        isCasting: false,
        isImpact: false,
        facePoint: null,
        targetId: -1,
        overheadCast: null,
      };
    }
  }

  // 6) 常态：始终面向当前最近的存活坦克（避免日志朝向僵死时首领面朝空墙）
  const liveTank = nearestLiveTank();
  return {
    anim: null,
    isCasting: false,
    isImpact: false,
    facePoint: liveTank,
    targetId: liveTank?.id ?? -1,
    overheadCast: null,
  };
}

// 计算 2903 深渊领域内外场状态（哪些玩家在牢笼内场、哪些在竞技场外场、笼子持续时间窗）
export function resolve2903RealmState(D, tMs) {
  if (D?.key !== 2903 || D?.sim) return null;
  const casts = Array.isArray(D.casts) ? D.casts : [];
  const damage = Array.isArray(D.damage) ? D.damage : [];
  const fx = Array.isArray(D.fx) ? D.fx : [];

  // 检查是否正在读条「深渊领域」(1306631) 或 30% 转阶段中止起手：用于提前标出 10 码分摊进笼目标坦克
  const activeDomainCast = casts.find(c => c[2] === 1306631 && c[0] <= tMs && tMs < c[1]);
  const abortSig = (D.signals || []).find(s => s[1] === 1306631 && s[3] === '起手' && tMs >= s[0] && tMs < s[0] + 4300);
  const activeAbortCast = Boolean(abortSig);
  let castingTankId = -1;
  if (activeDomainCast) {
    const [, b] = activeDomainCast;
    const hits = damage.filter(([m, uid, sp]) => sp === 1306631 && Math.abs(m - b) < 400 && uid > 0);
    const tHit = hits.find(h => (D.tanks || []).includes(h[1])) || hits[0];
    castingTankId = tHit ? tHit[1] : (D.tanks?.[0] ?? -1);
  } else if (activeAbortCast) {
    castingTankId = D.tanks?.[0] ?? -1;
  }

  // 检查当前是否处于已开启的深渊牢笼内（每次 1306631 结算后 ~24s，直至本轮最后一拳深渊冲撞后 1.8s）
  const prevDomain = casts.findLast(c => c[2] === 1306631 && c[1] <= tMs && tMs - c[1] < 25000);
  if (!prevDomain) {
    return {
      cageActive: false,
      castingDomain: Boolean(activeDomainCast || activeAbortCast),
      abortingDomain: Boolean(activeAbortCast),
      castingTankId,
      innerIds: new Set(),
      cageCenter: null,
      cageRadius: 16.5,
      remainingSec: 0,
    };
  }
  const cageStart = prevDomain[1];
  const slamsInCage = fx.filter(([a, , , tag]) => tag === '冲撞' && a > cageStart && a < cageStart + 25000);
  const cageEnd = slamsInCage.length
    ? Math.max(...slamsInCage.map(s => s[0])) + 1800
    : cageStart + 18000;
  if (tMs > cageEnd) {
    return {
      cageActive: false,
      castingDomain: Boolean(activeDomainCast || activeAbortCast),
      abortingDomain: Boolean(activeAbortCast),
      castingTankId,
      innerIds: new Set(),
      cageCenter: null,
      cageRadius: 16.5,
      remainingSec: 0,
    };
  }
  const innerIds = new Set(
    damage
      .filter(([m, uid, sp]) => sp === 1306631 && Math.abs(m - cageStart) < 400 && uid > 0 && uid < 31)
      .map(h => h[1])
  );
  // 锚定在牢笼开启瞬间 cageStart 的固定场地质心，避免圆顶随队员走位漂移
  const bossPt = sampleTrackPoint(D.tracks?.[0], cageStart);
  let sx = bossPt ? bossPt.x : 0, sz = bossPt ? bossPt.z : 0, cnt = bossPt ? 1 : 0;
  for (const uid of innerIds) {
    const pt = sampleTrackPoint(D.tracks?.[uid], cageStart);
    if (pt) { sx += pt.x; sz += pt.z; cnt++; }
  }
  return {
    cageActive: innerIds.size > 0,
    castingDomain: Boolean(activeDomainCast || activeAbortCast),
    abortingDomain: Boolean(activeAbortCast),
    castingTankId,
    innerIds,
    cageCenter: cnt > 0 ? { x: sx / cnt, z: sz / cnt } : bossPt,
    cageRadius: 16.5,
    remainingSec: Math.max(0, (cageEnd - tMs) / 1000),
  };
}

// 构造魔兽世界原生风格团队框体实时数据（HP / 职责 / 受击闪烁 / Buff&Debuff 图标与剩余秒数 / 2903 内外场分组）
const SPELL_ICON_META = {
  1305273: { short: '狂', name: '蠕动的疯狂', color: '#f97316', kind: 'debuff' },
  1308484: { short: '锁', name: '幻影湮灭锁定', color: '#ff5a87', kind: 'debuff' },
  1310859: { short: '淬', name: '虚空淬炼', color: '#a855f7', kind: 'buff' },
  1315707: { short: '易', name: '湮灭终局 200%易伤', color: '#ef4444', kind: 'debuff' },
  1308553: { short: '晶', name: '晶体点名', color: '#38bdf8', kind: 'debuff' },
  1308158: { short: '星', name: '宇宙碰撞', color: '#22c55e', kind: 'debuff' },
  1307616: { short: '能', name: '不稳定能量', color: '#a855f7', kind: 'debuff' },
  1319227: { short: '压', name: '压制力场', color: '#f59e0b', kind: 'debuff' },
};

export function computeRaidFrameState(D, poses, tMs) {
  const roles = Array.isArray(D?.roles) ? D.roles : [];
  const marks = Array.isArray(D?.marks) ? D.marks : [];
  const damage = Array.isArray(D?.damage) ? D.damage : [];
  const realm = resolve2903RealmState(D, tMs);

  const members = [];
  const legendMap = new Map();

  for (let id = 1; id < roles.length; id++) {
    const role = roles[id];
    const p = poses?.[id];
    const hp = p && !p.stale ? clamp(p.hp ?? 100, 0, 100) : 0;
    const dead = !p || p.stale || hp <= 0;

    // 1) 最近 550ms 内是否受到伤害（用于团队框体红色受击闪框）
    let hitIntensity = 0;
    let lastHitSpell = '';
    for (let j = damage.length - 1; j >= 0; j--) {
      const [m, uid, sp] = damage[j];
      if (m > tMs) continue;
      if (tMs - m > 600) break;
      if (uid === id) {
        hitIntensity = Math.max(hitIntensity, clamp(1 - (tMs - m) / 600, 0, 1));
        if (!lastHitSpell) lastHitSpell = D?.book?.[sp]?.[0] || '受击';
      }
    }

    // 2) 实时 Debuff / Buff 列表（来自 D.marks + 2903 派生核心增益/易伤）
    const auras = [];
    const seenAura = new Set();
    const pushAura = (key, short, name, color, leftSec, kind = 'debuff') => {
      if (seenAura.has(key) || auras.length >= 3) return;
      seenAura.add(key);
      auras.push({ key, short, name, color, leftSec, kind });
      if (!legendMap.has(short)) legendMap.set(short, { short, name, color, kind });
    };

    for (let j = 0; j < marks.length; j++) {
      const [a, b, sp, uid] = marks[j];
      if (uid !== id || tMs < a || tMs >= b) continue;
      const meta = SPELL_ICON_META[sp];
      const fullName = meta?.name || D?.book?.[sp]?.[0] || '效果';
      const short = meta?.short || fullName.slice(0, 1);
      const color = meta?.color || '#f59e0b';
      pushAura(`m:${sp}`, short, fullName, color, Math.max(0, (b - tMs) / 1000), meta?.kind || 'debuff');
    }

    // 2903 派生关键状态：90s 虚空淬炼（挡 100 能量大招 & 400% 进笼易伤）与 15s 湮灭终局（200% 重拳易伤）
    if (D?.key === 2903 && !D?.sim) {
      let lastAssault = -1;
      let lastDomain = -1;
      for (let j = 0; j < damage.length; j++) {
        const [m, uid, sp] = damage[j];
        if (m > tMs) break;
        if (uid !== id) continue;
        if (sp === 1309805) lastAssault = m;
        else if (sp === 1306631) lastDomain = m;
      }
      if (lastAssault >= 0 && tMs - lastAssault < 15000) {
        const meta = SPELL_ICON_META[1315707];
        pushAura('d:1315707', meta.short, meta.name, meta.color, (15000 - (tMs - lastAssault)) / 1000, 'debuff');
      }
      if (lastDomain >= 0 && tMs - lastDomain < 90000) {
        const meta = SPELL_ICON_META[1310859];
        pushAura('b:1310859', meta.short, meta.name, meta.color, (90000 - (tMs - lastDomain)) / 1000, 'buff');
      }
    }

    const inCage = Boolean(realm?.cageActive && realm.innerIds.has(id));
    members.push({
      id,
      role,
      hp,
      dead,
      hitIntensity,
      lastHitSpell,
      auras,
      inCage,
    });
  }

  // 排序：坦克优先，其次近战/远程/治疗，同职责按编号
  members.sort((a, b) => (a.role - b.role) || (a.id - b.id));

  const groups = realm?.cageActive
    ? [
      { key: 'inner', label: `内场 · 深渊牢笼 (${members.filter(m => m.inCage).length})`, accent: '#c084fc', members: members.filter(m => m.inCage) },
      { key: 'outer', label: `外场 · 竞技场 (${members.filter(m => !m.inCage).length})`, accent: '#38bdf8', members: members.filter(m => !m.inCage) },
    ]
    : [
      { key: 'all', label: `团队框架 · ${members.length} 人`, accent: '#7dd3fc', members },
    ];

  return {
    total: members.length,
    realm,
    groups,
    members,
    legend: [...legendMap.values()].slice(0, 4),
  };
}
