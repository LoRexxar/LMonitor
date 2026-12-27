import * as T from '../three.module.min.js';
import { create } from './stage.js?v=2';
import { attachPtrReal3dSkin, supportsReal3d } from './ptr-skin.js?v=6';
import {
  activeFocalRaiders,
  activeNoteAt,
  activeSubtitle,
  buildMechanicCard,
  buildTransitionInfo,
  computeAutoDirectorView,
  fmtClock,
  isRedundantHudNote,
  resolveBattleTime,
  syntheticCastAt,
} from './director.js?v=5';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const WIDTH = 1280, HEIGHT = 720;
const JOBS = ['坦克', '近战', '远程', '治疗'];
const compact = () => matchMedia('(pointer: coarse)').matches || innerWidth < 768;

function scanStageScene(scene, D, art, worldStart, worldEnd, npcStart, npcCount, mechStart) {
  const voxelArena = [];
  for (let i = worldStart; i < worldEnd; i++) {
    const o = scene.children[i];
    if (o && !o.isLight && !(o.type === 'Object3D' && o.children.length === 0)) {
      voxelArena.push(o);
    }
  }
  const npcGroups = [];
  for (let i = 0; i < npcCount; i++) {
    const root = scene.children[npcStart + i];
    if (root) {
      npcGroups.push({
        index: i,
        root,
        label: D.labels?.[i] || D.name,
        role: D.npcs?.[i] ?? 0,
      });
    }
  }
  // 2905 泰坦火炮位于 mechanics() 初始添加的 D.guns.length 个 Group 中。
  const cannonEntries = [];
  if (D.guns?.length) {
    for (let i = mechStart; i < scene.children.length && cannonEntries.length < D.guns.length; i++) {
      const ch = scene.children[i];
      if (ch?.isGroup && ch.children.length >= 1) {
        const g = D.guns[cannonEntries.length];
        if (Math.hypot(ch.position.x - g.x, ch.position.z - g.z) < 0.5) {
          cannonEntries.push({ root: ch, barrel: ch.children[0], x: g.x, z: g.z });
        }
      }
    }
  }
  return { voxelArena, npcGroups, cannonEntries };
}

export function mount(host, {
  boss,
  journalDifficulty,
  media,
  initialMode = 0,
  initialChapter = 0,
  initialStyle = 'real3d',
  initialQuality = 'original',
  assetBase,
  assetMap,
  onStyle,
  onProgress,
  onFailure,
  onOpenPractice,
  togglePlayback,
} = {}) {
  const lifecycle = new AbortController();
  const { signal } = lifecycle;
  const listen = (target, name, fn, opts) => target.addEventListener(name, fn, { ...opts, signal });
  const mobile = compact();
  const scales = mobile ? [1, 0.72, 0.55] : [1, 0.82, 0.65];

  const root = document.createElement('div');
  root.className = 'raid3d-view ptr-live-view';
  root.innerHTML = `
    <canvas class="raid3d-stage" tabindex="0" aria-label="12.2 实景三维战斗场景，左键拖动平移地图，右键或按住 Shift 左键拖动旋转镜头，滚轮缩放，单击空白处播放或暂停，点击单位选中目标"></canvas>
    <canvas class="raid3d-hud" width="${WIDTH}" height="${HEIGHT}" aria-hidden="true"></canvas>
    <div class="raid3d-tools" role="group" aria-label="镜头与视角">
      <select aria-label="视角选择" title="切换视角或跟随队员">
        <option value="auto">智能导播</option>
        <option value="wow">魔兽过肩</option>
      </select>
      <button type="button" data-card aria-pressed="true" title="显示或隐藏左侧机制说明卡">机制卡</button>
      <button type="button" data-practice title="进入魔兽操作机制练习">机制练习</button>
      <button type="button" data-style aria-pressed="true" title="切换实景 3D 与像素版">实景 3D</button>
      <button type="button" data-reset title="复位镜头">复位</button>
    </div>`;
  host.replaceChildren(root);

  const stage = root.querySelector('.raid3d-stage');
  const hud = root.querySelector('.raid3d-hud');
  const ctx = hud.getContext('2d');
  const tools = root.querySelector('.raid3d-tools');
  const viewSelect = root.querySelector('select');
  const cardBtn = root.querySelector('[data-card]');
  const styleBtn = root.querySelector('[data-style]');
  const practiceBtn = root.querySelector('[data-practice]');
  const resetBtn = root.querySelector('[data-reset]');

  const renderer = new T.WebGLRenderer({ canvas: stage, antialias: !mobile, powerPreference: 'high-performance' });
  const camera = new T.PerspectiveCamera(46, WIDTH / HEIGHT, 0.8, 720);

  let mode = initialMode ? 1 : 0;
  let showCard = true;
  let chapter = clamp(initialChapter || 0, 0, Math.max(0, (boss.rows?.length || 1) - 1));
  if (cardBtn) cardBtn.hidden = mode === 1;
  let style = initialStyle === 'pixel' ? 'pixel' : 'real3d';
  let quality = initialQuality === 'light' ? 1 : 0;
  let data = null;
  let raf = 0;
  let lastNow = performance.now();
  let activeUntil = 0;
  let disposed = false;

  // 相机状态：同步日志复盘交互（左键平移地图、右键/Shift+左键旋转、滚轮缩放、单击空白播放/暂停）。
  let camMode = 'auto'; // 'auto' | 'wow' | number(raider index)
  let manualYaw = 0;
  let manualPitch = 0.72;
  let manualDist = 56;
  let customCam = false;
  let panned = false;
  const panTarget = new T.Vector3(0, 1.2, 0);
  const lastTarget = new T.Vector3(0, 1.2, 0);
  let lastYaw = 0;
  let lastPitch = 0.86;
  let lastDist = 56;
  let selectedTarget = { kind: 'npc', index: 0 };
  const autoTarget = new T.Vector3(0, 1.4, 0);
  let autoYaw = 0;
  let autoPitch = 0.82;
  let autoDist = 56;
  let autoCamReady = false;
  let prevActiveIdx = -1;
  let prevBattleMs = -1;
  const projVec = new T.Vector3();

  // 按需缓存 实战 / 推演 两套场景，共享 WebGL 上下文与 GLB 缓存。
  const stages = new Map();
  let currentKind = null;
  let buildingKind = null;
  let currentStage = null;

  function syncStyleBtn(loading = false) {
    styleBtn.disabled = loading;
    styleBtn.setAttribute('aria-pressed', String(style === 'real3d'));
    styleBtn.textContent = loading ? '加载实景…' : style === 'real3d' ? '实景 3D' : '像素版';
  }

  function populateRaiderSelect(D) {
    if (!D?.roles) return;
    while (viewSelect.options.length > 2) viewSelect.remove(2);
    for (let r = 0; r < 4; r++) {
      const members = [];
      for (let i = 1; i < D.roles.length; i++) {
        if (D.roles[i] === r) members.push(i);
      }
      if (!members.length) continue;
      const og = document.createElement('optgroup');
      og.label = JOBS[r];
      for (const id of members) {
        og.append(new Option(`${JOBS[r]} · 队员 ${id}`, String(id)));
      }
      viewSelect.append(og);
    }
  }

  async function buildStage(kind, D) {
    if (stages.has(kind)) return stages.get(kind);
    const scene = new T.Scene();
    const art = create(D);
    const worldStart = scene.children.length;
    art.world(scene);
    const worldEnd = scene.children.length;

    const npcStart = scene.children.length;
    const rigs = D.npcs.map((_, i) => art.design(scene, i));
    const npcCount = D.npcs.length;

    const units = D.roles.map((r, i) => i ? art.knight(scene, [0x61b2ff, 0xff8055, 0xce8fff, 0x6bf675][r], r, r === 2) : null);
    const zones = Array.from({ length: 128 }, () => art.zone(scene));
    let zoneCount = 0;
    const mark = (...args) => zones[zoneCount++]?.show(...args);
    const mechStart = scene.children.length;
    const fx = art.mechanics(scene, mark);

    const { voxelArena, npcGroups, cannonEntries } = scanStageScene(scene, D, art, worldStart, worldEnd, npcStart, npcCount, mechStart);
    const raiderEntries = [];
    for (let i = 1; i < units.length; i++) {
      if (units[i]?.root) {
        raiderEntries.push({ index: i, role: D.roles[i], root: units[i].root, isPlayer: false });
      }
    }
    const zoneMeshes = zones.map(z => z.root);

    const st = {
      kind, D, art, scene, rigs, units, zones, fx,
      voxelArena, npcGroups, raiderEntries, zoneMeshes, cannonEntries,
      resetZones() {
        for (const z of zones) z.root.visible = false;
        zoneCount = 0;
      },
      mark,
      skin: null,
      skinPromise: null,
    };
    stages.set(kind, st);
    return st;
  }

  async function ensureSkin(st, silent = false) {
    if (!st || st.skin || !supportsReal3d(st.D.key)) return st?.skin || null;
    if (st.skinPromise) return st.skinPromise;
    st.skinPromise = (async () => {
      try {
        const attached = await attachPtrReal3dSkin({
          scene: st.scene,
          renderer,
          D: st.D,
          voxelArena: st.voxelArena,
          npcGroups: st.npcGroups,
          raiderEntries: st.raiderEntries,
          zoneMeshes: st.zoneMeshes,
          cannonEntries: st.cannonEntries,
          assetBase: assetBase || new URL('../assets/', import.meta.url).href,
          assetMap,
          signal,
          onProgress: silent ? undefined : onProgress,
          onAsyncReady: () => wake(320),
        });
        if (disposed || signal.aborted) {
          attached.dispose();
          return null;
        }
        attached.setEnabled(style === 'real3d');
        st.skin = attached;
        return attached;
      } catch (err) {
        if (!signal.aborted) console.warn('12.2 实景 3D 加载失败，回退像素版:', err);
        return null;
      } finally {
        st.skinPromise = null;
      }
    })();
    return st.skinPromise;
  }

  function fit() {
    if (disposed) return;
    const w = Math.max(320, Math.min(host.clientWidth || WIDTH, (host.clientHeight || HEIGHT) * WIDTH / HEIGHT));
    root.style.width = w + 'px';
    const dpr = Math.min(devicePixelRatio || 1, style === 'real3d' && !mobile ? 1.65 : 1.25);
    const s = scales[quality] * clamp(w * dpr / WIDTH, 0.65, 1.6);
    renderer.setSize(Math.round(WIDTH * s), Math.round(HEIGHT * s), false);
    camera.aspect = WIDTH / HEIGHT;
    camera.updateProjectionMatrix();
    wake(200);
  }

  function wake(ms = 400) {
    if (disposed || signal.aborted) return;
    activeUntil = Math.max(activeUntil, performance.now() + ms);
    if (!raf) raf = requestAnimationFrame(tick);
  }

  function drawUnitBadges(st, tMs, poses, activeCast) {
    const D = st.D;
    const used = [];
    const reserve = (cx, cy, hw, hh) => {
      if (used.some(([u, v, dx, dy]) => Math.abs(cx - u) < dx + hw + 4 && Math.abs(cy - v) < dy + hh + 4)) return false;
      used.push([cx, cy, hw, hh]);
      return true;
    };
    const project = (x, y, z) => {
      projVec.set(x, y, z).project(camera);
      if (projVec.z < -1 || projVec.z > 1 || Math.abs(projVec.x) > 0.98 || Math.abs(projVec.y) > 0.96) return null;
      return {
        x: (1 + projVec.x) * WIDTH * 0.5,
        y: (1 - projVec.y) * HEIGHT * 0.5,
      };
    };

    ctx.save();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';

    // 1) 活跃小怪头顶血条名牌（排除主首领 index=0）
    for (let i = 1; i < st.npcGroups.length; i++) {
      const g = st.npcGroups[i];
      if (!g?.root?.visible) continue;
      const p = st.art.unit(i + 30, tMs);
      if (!p || p.stale || p.hp <= 0) continue;
      const scr = project(g.root.position.x, 3.8, g.root.position.z);
      if (!scr || scr.y < 64 || scr.y > 570) continue;
      const name = g.label || '敌方';
      ctx.font = '600 13px "Microsoft YaHei", sans-serif';
      const bw = clamp(ctx.measureText(name).width + 26, 68, 168);
      const bh = 22;
      const cx = clamp(scr.x, bw * 0.5 + 8, WIDTH - bw * 0.5 - 8);
      const cy = clamp(scr.y - 14, 72, 560);
      if (!reserve(cx, cy, bw * 0.5, bh * 0.5)) continue;
      const hue = g.role === 1 ? '#ff9f43' : '#ff6b6b';
      ctx.fillStyle = '#09111ce0';
      ctx.fillRect(cx - bw * 0.5, cy - bh * 0.5, bw, bh);
      ctx.fillStyle = '#3b1e28';
      ctx.fillRect(cx - bw * 0.5, cy + bh * 0.5 - 4, bw, 4);
      ctx.fillStyle = hue;
      ctx.fillRect(cx - bw * 0.5, cy + bh * 0.5 - 4, bw * clamp(p.hp / 100, 0, 1), 4);
      ctx.fillStyle = '#ffeed6';
      ctx.fillText(name, cx, cy - 2, bw - 10);
    }

    // 2) 坦克头顶盾标（识别主副坦与换坦）
    const tanks = Array.isArray(D.tanks) ? D.tanks : [];
    for (const id of tanks) {
      const p = poses[id];
      if (!p || p.stale || p.hp <= 0) continue;
      const scr = project(p.x, 3.1, p.z);
      if (!scr || scr.y < 64 || scr.y > 580) continue;
      const isCastTarget = activeCast && activeCast[3] === id;
      const cx = clamp(scr.x, 22, WIDTH - 22);
      const cy = clamp(scr.y - 16, 72, 568);
      if (!reserve(cx, cy, 18, 13)) continue;
      const rim = isCastTarget ? '#ff8b5c' : '#74d6ff';
      ctx.fillStyle = isCastTarget ? '#7c2116e6' : '#0b2d52e6';
      ctx.beginPath();
      ctx.roundRect(cx - 17, cy - 11, 34, 22, 6);
      ctx.fill();
      ctx.strokeStyle = rim;
      ctx.lineWidth = 1.6;
      ctx.stroke();
      ctx.font = '700 12px "Microsoft YaHei", sans-serif';
      ctx.fillStyle = isCastTarget ? '#fff0c2' : '#e4f8ff';
      ctx.fillText('坦', cx, cy + 0.5);
    }

    // 3) 当前点名 / 弹药搬运目标头标
    const focal = activeFocalRaiders(D, tMs, 6);
    for (const item of focal) {
      const p = poses[item.id];
      if (!p || p.stale || p.hp <= 0) continue;
      const scr = project(p.x, 3.2, p.z);
      if (!scr || scr.y < 64 || scr.y > 580) continue;
      const shortTag = item.kind.length > 6 ? item.kind.slice(0, 6) : item.kind;
      ctx.font = '600 12px "Microsoft YaHei", sans-serif';
      const bw = clamp(ctx.measureText(shortTag).width + 18, 46, 112);
      const cx = clamp(scr.x, bw * 0.5 + 8, WIDTH - bw * 0.5 - 8);
      const cy = clamp(scr.y - 18, 72, 566);
      if (!reserve(cx, cy, bw * 0.5, 11)) continue;
      ctx.fillStyle = '#11101de6';
      ctx.beginPath();
      ctx.roundRect(cx - bw * 0.5, cy - 10, bw, 20, 5);
      ctx.fill();
      ctx.strokeStyle = item.color;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.fillStyle = '#fff5e4';
      ctx.fillText(shortTag, cx, cy + 0.5, bw - 8);
    }
    ctx.restore();
  }

  function drawHud(st, tMs, poses, G, activeIdx, activeCast, frac, mediaTime) {
    const D = st.D;
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
    try {
      st.art.eggChart?.(ctx, WIDTH, HEIGHT, poses, G, camera);
    } catch {}

    drawUnitBadges(st, tMs, poses, activeCast);

    const bar = (x, y, w, h, fill) => {
      ctx.fillStyle = fill;
      ctx.fillRect(x, y, w, h);
    };
    const label = (text, x, y, size, fill, align = 'left', maxWidth) => {
      ctx.font = `600 ${size}px "Microsoft YaHei", sans-serif`;
      ctx.fillStyle = fill;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      if (maxWidth) ctx.fillText(text, x, y, maxWidth);
      else ctx.fillText(text, x, y);
    };

    const activeRow = boss.rows?.[activeIdx];
    const isSim = st.kind === '推演';

    // 顶部信息栏（对齐 12.1 player.js 风格，区分实战日志与手册推演）
    bar(0, 0, WIDTH, 56, '#07111edd');
    const viewLabel = panned
      ? '自由平移'
      : camMode === 'auto'
        ? (customCam ? '自由环视' : '智能导播')
        : camMode === 'wow'
          ? '魔兽过肩'
          : `${JOBS[D.roles[camMode]] || '队员'} · ${camMode} 号`;
    label(`${viewLabel} · ${isSim ? '手册推演' : '实战日志'}`, 22, 28, 18, isSim ? '#6df2de' : '#87eacf');

    label(D.name || boss.label, 640, isSim ? 20 : 21, 22, '#ffdc95', 'center');
    if (isSim) {
      label('手册机制推演 · 站位与技能示意', 640, 42, 13, '#8be8dc', 'center');
    } else {
      const bossPose = poses[0];
      const hp = clamp(bossPose?.hp ?? 100, 0, 100);
      bar(488, 40, 304, 6, '#49272d');
      bar(488, 40, 3.04 * hp, 6, '#fc785d');
      label(hp.toFixed(1) + '%', 804, 29, 17, '#ffe9da');
    }

    const totalChapters = boss.rows?.length || 0;
    const rightText = isSim
      ? `${activeRow?.phase || activeRow?.skill || ''} · 第 ${activeIdx + 1}/${totalChapters} 节`
      : `${activeRow?.phase || activeRow?.skill || ''} · ${fmtClock(tMs)}`;
    label(rightText, 1256, 28, 17, '#f9dc95', 'right', 360);

    // 章节大跳或「实战→推演」切换过场提示横幅（每章前 2.4 秒淡出）
    if (mode === 0 && activeRow) {
      const trans = buildTransitionInfo(data, boss, activeIdx);
      const elapsed = Math.max(0, mediaTime - activeRow.a);
      if (trans && elapsed < 2.4) {
        const alpha = clamp(Math.min(elapsed / 0.18, (2.4 - elapsed) / 0.45), 0, 1);
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.font = '600 15px "Microsoft YaHei", sans-serif';
        const pillText = `${trans.badge}  ${trans.text}`;
        const tw = Math.min(680, ctx.measureText(pillText).width + 36);
        const tx = (WIDTH - tw) * 0.5;
        ctx.fillStyle = '#0a1626eb';
        ctx.beginPath();
        ctx.roundRect(tx, 64, tw, 32, 16);
        ctx.fill();
        ctx.strokeStyle = trans.accent;
        ctx.lineWidth = 1.5;
        ctx.stroke();
        label(pillText, WIDTH * 0.5, 80, 15, '#fff5e0', 'center', tw - 24);
        ctx.restore();
      }
    }

    // 左侧机制说明小卡（教学模式下位于工具栏下方安全区，实时列出「机制是什么 / 为什么关键 / 如何应对」）
    const wrapHudLines = (text, maxWidth, maxLines = 4) => {
      const s = String(text || '').trim();
      if (!s) return [];
      const tokens = s.match(/[0-9A-Za-z]+(?:[.%→-][0-9A-Za-z%]+)*|\s+|./gu) || [];
      const lines = [];
      let line = '';
      const noStart = /^[，。、；：！？）》】」]/;
      for (let i = 0; i < tokens.length; i++) {
        const tok = tokens[i];
        const next = line + tok;
        if (line && ctx.measureText(next).width > maxWidth) {
          if (noStart.test(tok) && ctx.measureText(next).width <= maxWidth + 14) {
            lines.push(next.trimEnd());
            line = '';
          } else {
            lines.push(line.trimEnd());
            line = tok.trimStart();
          }
          if (lines.length >= maxLines) {
            let last = lines[maxLines - 1];
            while (last.length > 1 && ctx.measureText(last + '…').width > maxWidth) {
              last = last.slice(0, -1);
            }
            lines[maxLines - 1] = last + '…';
            return lines;
          }
        } else {
          line = next;
        }
      }
      if (line.trim()) lines.push(line.trim());
      return lines;
    };

    let leftStackY = 118;
    const mechCard = mode === 0 && showCard ? buildMechanicCard(activeRow, frac) : null;
    if (mechCard && mechCard.steps.length) {
      const cx = 19;
      const cy = leftStackY;
      const cw = 334;
      const padX = 13;
      const innerW = cw - padX * 2 - 14;
      const bodyFont = '500 13px "Microsoft YaHei", sans-serif';
      const lineH = 18;
      const headerH = mechCard.phase ? 46 : 30;

      ctx.save();
      ctx.font = bodyFont;
      const measured = mechCard.steps.map(step => {
        const maxLines = mechCard.hasLogic ? 4 : (step.key === 'what' ? 2 : 5);
        const lines = wrapHudLines(step.text, innerW, maxLines);
        const boxH = 22 + lines.length * lineH + 7;
        return { step, lines, boxH };
      });
      const totalH = headerH + 8 + measured.reduce((sum, m) => sum + m.boxH, 0) + (measured.length - 1) * 6 + 10;

      // 卡片外框
      ctx.fillStyle = '#07111fe8';
      ctx.beginPath();
      ctx.roundRect(cx, cy, cw, totalH, 10);
      ctx.fill();
      ctx.strokeStyle = 'rgba(135, 198, 255, 0.28)';
      ctx.lineWidth = 1.2;
      ctx.stroke();

      // 头部：技能名 + 当前步骤标签 + 阶段副标题
      const activeStepObj = mechCard.activeStep >= 0 ? mechCard.steps[mechCard.activeStep] : null;
      const titleMaxW = activeStepObj ? cw - 118 : cw - padX * 2;
      label(mechCard.skill || '当前机制', cx + padX, cy + 17, 16, '#ffdc95', 'left', titleMaxW);
      if (activeStepObj) {
        const pill = `正在讲 · ${activeStepObj.badge}`;
        ctx.font = '600 11.5px "Microsoft YaHei", sans-serif';
        const pw = ctx.measureText(pill).width + 16;
        const px = cx + cw - padX - pw;
        const py = cy + 7;
        ctx.fillStyle = activeStepObj.accent + '28';
        ctx.beginPath();
        ctx.roundRect(px, py, pw, 20, 10);
        ctx.fill();
        ctx.strokeStyle = activeStepObj.accent + 'aa';
        ctx.lineWidth = 1;
        ctx.stroke();
        label(pill, px + pw * 0.5, py + 10.5, 11.5, activeStepObj.accent, 'center');
      }
      if (mechCard.phase) {
        label(mechCard.phase, cx + padX, cy + 36, 12, '#8db4d8', 'left', cw - padX * 2);
      }

      // 分隔线
      ctx.fillStyle = 'rgba(148, 189, 232, 0.16)';
      ctx.fillRect(cx + padX, cy + headerH + 1, cw - padX * 2, 1);

      // 分段渲染：当前解说步骤高亮，其余步骤保持清晰可读
      let sy = cy + headerH + 8;
      for (let i = 0; i < measured.length; i++) {
        const { step, lines, boxH } = measured[i];
        const isCurrent = mechCard.hasLogic && i === mechCard.activeStep;
        const bx = cx + padX;
        const bw = cw - padX * 2;

        ctx.fillStyle = isCurrent ? 'rgba(20, 44, 72, 0.92)' : 'rgba(11, 24, 41, 0.68)';
        ctx.beginPath();
        ctx.roundRect(bx, sy, bw, boxH, 7);
        ctx.fill();
        if (isCurrent) {
          ctx.strokeStyle = step.accent + '99';
          ctx.lineWidth = 1.2;
          ctx.stroke();
        }
        bar(bx, sy + 5, isCurrent ? 3.5 : 2.5, boxH - 10, isCurrent ? step.accent : step.accent + '88');

        const titleColor = isCurrent ? step.accent : '#9ec2e2';
        label(step.label, bx + 11, sy + 12, 12.5, titleColor, 'left', bw - 20);

        ctx.font = bodyFont;
        ctx.fillStyle = isCurrent ? '#f7fbff' : '#c3d6e8';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        for (let li = 0; li < lines.length; li++) {
          ctx.fillText(lines[li], bx + 11, sy + 28 + li * lineH, innerW + 2);
        }
        sy += boxH + 6;
      }
      ctx.restore();
      leftStackY = cy + totalH + 10;
    }

    // 逐秒实时战术提示牌（位于左侧机制卡下方；与机制卡重复的章节摘要自动去重，实时事件警报照常弹出）
    const note = activeNoteAt(D, tMs);
    const hideDupNote = Boolean(mechCard && isRedundantHudNote(note, activeRow));
    if (note && !hideDupNote && note.alpha > 0.02) {
      const ch = note.detail ? 52 : 32;
      if (leftStackY + ch <= 576) {
        ctx.save();
        ctx.globalAlpha = note.alpha;
        ctx.font = '600 15px "Microsoft YaHei", sans-serif';
        const w1 = ctx.measureText(note.title).width;
        ctx.font = '500 13px "Microsoft YaHei", sans-serif';
        const w2 = note.detail ? ctx.measureText(note.detail).width : 0;
        const cw = clamp(Math.max(w1, w2) + 32, 210, 334);
        const cx = 19, cy = leftStackY;
        ctx.fillStyle = '#081322eb';
        ctx.beginPath();
        ctx.roundRect(cx, cy, cw, ch, 7);
        ctx.fill();
        ctx.strokeStyle = note.accent + '66';
        ctx.lineWidth = 1;
        ctx.stroke();
        bar(cx, cy + 5, 4, ch - 10, note.accent);
        label(note.title, cx + 13, cy + (note.detail ? 17 : 16), 14.5, note.accent, 'left', cw - 22);
        if (note.detail) {
          label(note.detail, cx + 13, cy + 37, 12.5, '#edf4fc', 'left', cw - 22);
        }
        ctx.restore();
      }
    }

    // 目标框（选中非主首领或小怪/团员时展示魔兽目标卡片）
    if (selectedTarget && !(selectedTarget.kind === 'npc' && selectedTarget.index === 0)) {
      let tName = '', tHp = 100, tColor = '#ff7b6b';
      if (selectedTarget.kind === 'npc') {
        const g = st.npcGroups[selectedTarget.index];
        const p = st.art.unit(selectedTarget.index ? selectedTarget.index + 30 : 0, tMs);
        tName = g?.label || '敌方目标';
        tHp = clamp(p?.hp ?? 100, 0, 100);
      } else {
        const id = selectedTarget.index;
        const p = poses[id];
        tName = `${JOBS[D.roles[id]] || '队员'} · ${id} 号`;
        tHp = clamp(p?.hp ?? 100, 0, 100);
        tColor = '#66f2b3';
      }
      bar(1010, 70, 248, 48, '#091422e8');
      bar(1010, 70, 4, 48, tColor);
      label(tName, 1024, 86, 16, '#eef7ff');
      label(tHp.toFixed(0) + '%', 1246, 86, 15, '#cde2f2', 'right');
      bar(1024, 103, 222, 6, '#2b3342');
      bar(1024, 103, 2.22 * tHp, 6, tColor);
    }

    // 首领读条框（实战用真实施法读条，推演模式用机制示意读条）
    let castBar = null;
    if (activeCast && D.book?.[activeCast[2]]) {
      const [a, b, spellId] = activeCast;
      castBar = {
        tag: '首领施法',
        name: D.book[spellId][0],
        pct: clamp((tMs - a) / Math.max(1, b - a), 0, 1),
        left: Math.max(0, (b - tMs) / 1000).toFixed(1) + 's',
        accent: '#ffae42',
      };
    } else if (mode === 0) {
      castBar = syntheticCastAt(st.kind, activeRow, frac);
    }
    if (castBar) {
      bar(450, 582, 380, 56, '#09131deb');
      bar(450, 582, 4, 56, castBar.accent);
      label(castBar.tag, 466, 599, 14, '#b8cbd9');
      label(castBar.name, 466, 622, 19, '#ffd98e', 'left', 270);
      label(castBar.left, 816, 622, 17, '#ffffff', 'right');
      bar(450, 635, 380 * castBar.pct, 3, castBar.accent);
    }

    // 教学模式实时分句字幕条（按配音进度切分 say，彻底消除“技能 · 技能”复读）
    if (mode === 0 && activeRow) {
      const sub = activeSubtitle(activeRow, frac);
      if (sub?.text) {
        const tag = sub.stepTag ? `${activeRow.skill} · ${sub.stepTag}` : `${activeRow.skill}`;
        ctx.save();
        ctx.font = '600 15px "Microsoft YaHei", sans-serif';
        const tagW = ctx.measureText(tag).width + 20;
        ctx.font = '600 20px "Microsoft YaHei", sans-serif';
        const textW = ctx.measureText(sub.text).width;
        const totalW = Math.min(WIDTH - 52, tagW + textW + 44);
        const boxX = (WIDTH - totalW) * 0.5;
        const boxY = 652;
        ctx.fillStyle = '#07111ef0';
        ctx.beginPath();
        ctx.roundRect(boxX, boxY, totalW, 48, 8);
        ctx.fill();
        ctx.fillStyle = '#241a10';
        ctx.beginPath();
        ctx.roundRect(boxX + 10, boxY + 10, tagW, 28, 5);
        ctx.fill();
        ctx.strokeStyle = '#e7b55a';
        ctx.lineWidth = 1;
        ctx.stroke();
        label(tag, boxX + 10 + tagW * 0.5, boxY + 24, 14, '#ffd98e', 'center');
        label(sub.text, boxX + 22 + tagW, boxY + 24, 20, '#ffffff', 'left', totalW - tagW - 34);
        ctx.restore();
      }
    }
  }

  function renderAt(now) {
    if (!data || disposed) return;
    const dt = clamp((now - lastNow) / 1000, 0.001, 0.08);
    lastNow = now;

    const mediaTime = Number.isFinite(media?.currentTime) ? media.currentTime : 0;
    const resolved = resolveBattleTime(data, boss, mode, chapter, mediaTime);
    const { kind, D, tMs, idx: activeIdx, frac } = resolved;

    if (currentStage?.kind !== kind) {
      currentKind = kind;
      if (stages.has(kind)) {
        currentStage = stages.get(kind);
        buildingKind = null;
        populateRaiderSelect(D);
        if (style === 'real3d' && !currentStage.skin && !currentStage.skinPromise) {
          ensureSkin(currentStage, true).then(sk => {
            if (sk && !disposed) wake(300);
          });
        }
      } else {
        if (buildingKind !== kind) {
          buildingKind = kind;
          buildStage(kind, D).then(async st => {
            if (disposed) return;
            if (currentKind === kind) {
              currentStage = st;
              populateRaiderSelect(D);
            }
            if (style === 'real3d') await ensureSkin(st, true);
            if (buildingKind === kind) buildingKind = null;
            wake(300);
          }).catch(err => {
            if (buildingKind === kind) buildingKind = null;
            if (!signal.aborted) console.error('12.2 切场构建失败:', kind, err);
          });
        }
        return;
      }
    }

    const st = currentStage;
    if (!st || st.kind !== kind) return;

    st.resetZones();
    const G = { time: tMs, threats: [] };
    st.rigs.forEach(fn => fn(tMs, st.mark, G));

    const poses = D.roles.map((_, i) => i ? st.art.actorPose(D.tracks[i], tMs) : st.art.unit(0, tMs));
    st.fx(tMs, poses, G);

    const sec = tMs * 0.001;
    for (let i = 1; i < st.units.length; i++) {
      const p = poses[i];
      const f = st.units[i];
      if (!f || !p) continue;
      f.root.visible = !p.stale;
      f.root.position.set(p.x, 0, p.z);
      f.root.rotation.y = p.yaw;
      f.root.scale.setScalar(1);
      f.update(sec, p.speed || 0, null, 0, p.hp > 0 ? 0 : 1, p.run || 0, p.lean || 0, 0, p.twist || 0, p);
    }

    // 相机定位（团队全景 / 魔兽过肩 / 跟随指定队员）
    const bossPos = poses[0] || { x: 0, z: 0, yaw: 0 };
    const radius = D.map?.radius || 52;
    let targetX = 0, targetY = 1.6, targetZ = 0;
    let camYaw = manualYaw, camPitch = manualPitch, camDist = manualDist;

    if (panned) {
      targetX = panTarget.x;
      targetY = panTarget.y;
      targetZ = panTarget.z;
    } else if (typeof camMode === 'number' && poses[camMode] && !poses[camMode].stale) {
      const fp = poses[camMode];
      targetX = fp.x;
      targetY = 2.2;
      targetZ = fp.z;
      if (!customCam) {
        camYaw = Math.atan2(fp.x - bossPos.x, fp.z - bossPos.z);
        camPitch = 0.44;
        camDist = 24;
      }
    } else if (camMode === 'wow') {
      const tankIdx = D.roles.findIndex((r, i) => i > 0 && r === 0 && poses[i] && !poses[i].stale);
      const fp = poses[tankIdx > 0 ? tankIdx : 1] || { x: 0, z: 16 };
      targetX = (fp.x * 0.65 + bossPos.x * 0.35);
      targetY = 2.4;
      targetZ = (fp.z * 0.65 + bossPos.z * 0.35);
      if (!customCam) {
        camYaw = Math.atan2(fp.x - bossPos.x, fp.z - bossPos.z);
        camPitch = 0.42;
        camDist = 26;
      }
    } else {
      const desired = computeAutoDirectorView({
        D,
        kind: st.kind,
        tMs,
        poses,
        npcGroups: st.npcGroups,
        radius,
      });
      const jumped = !autoCamReady || activeIdx !== prevActiveIdx || Math.abs(tMs - prevBattleMs) > 6000;
      const blend = jumped ? 1 : 1 - Math.exp(-dt * 4.2);
      autoTarget.set(
        autoTarget.x + (desired.x - autoTarget.x) * blend,
        autoTarget.y + (desired.y - autoTarget.y) * blend,
        autoTarget.z + (desired.z - autoTarget.z) * blend
      );
      autoYaw += (desired.yaw - autoYaw) * blend;
      autoPitch += (desired.pitch - autoPitch) * blend;
      autoDist += (desired.dist - autoDist) * blend;
      autoCamReady = true;

      targetX = autoTarget.x;
      targetY = autoTarget.y;
      targetZ = autoTarget.z;
      if (!customCam) {
        camYaw = autoYaw;
        camPitch = autoPitch;
        camDist = autoDist;
      }
    }
    prevActiveIdx = activeIdx;
    prevBattleMs = tMs;

    lastTarget.set(targetX, targetY, targetZ);
    lastYaw = camYaw;
    lastPitch = camPitch;
    lastDist = camDist;

    const horiz = camDist * Math.cos(camPitch);
    camera.position.set(
      targetX + horiz * Math.sin(camYaw),
      Math.max(2.6, targetY + camDist * Math.sin(camPitch)),
      targetZ + horiz * Math.cos(camYaw)
    );
    camera.lookAt(targetX, targetY, targetZ);

    // 同步选中目标光环
    let targetSpec = null;
    if (selectedTarget?.kind === 'npc') {
      const g = st.npcGroups[selectedTarget.index];
      if (g?.root?.visible) {
        targetSpec = {
          visible: true,
          x: g.root.position.x,
          z: g.root.position.z,
          yaw: g.root.rotation.y,
          radius: st.skin?.getNpcRadius(selectedTarget.index) || (selectedTarget.index === 0 ? 4.2 : 2.1),
          hostile: true,
          showFacing: true,
        };
      }
    } else if (selectedTarget?.kind === 'raider') {
      const p = poses[selectedTarget.index];
      if (p && !p.stale) {
        targetSpec = {
          visible: true,
          x: p.x,
          z: p.z,
          yaw: p.yaw,
          radius: 1.5,
          hostile: false,
          showFacing: false,
        };
      }
    }

    if (st.skin?.enabled) {
      st.skin.sync(dt, tMs, camera, {
        highQuality: quality === 0,
        cutDepth: camMode !== 'auto' ? camDist : 0,
        target: targetSpec,
        player: null,
      });
    }

    renderer.render(st.scene, camera);
    const activeCast = st.art.cur?.(tMs, 0) || st.art.cur?.(tMs);
    drawHud(st, tMs, poses, G, activeIdx, activeCast, frac, mediaTime);
  }

  function tick(now) {
    raf = 0;
    if (disposed || signal.aborted || document.hidden) return;
    try {
      renderAt(now);
    } catch (err) {
      console.error('12.2 实景渲染帧异常:', err);
    }
    const mediaRunning = media && !media.paused && !media.ended;
    if (mediaRunning || buildingKind || now < activeUntil) {
      raf = requestAnimationFrame(tick);
    }
  }

  // 对齐日志复盘交互：左键拖动平移地图、右键或 Shift+左键旋转俯仰、滚轮缩放、单击空白播放/暂停、点击单位选目标、双击队员跟随、双指触屏缩放平移旋转。
  function enterManual() {
    if (!customCam) {
      manualYaw = lastYaw;
      manualPitch = lastPitch;
      manualDist = lastDist;
      customCam = true;
    }
  }
  function pan(dx, dy) {
    enterManual();
    if (!panned) {
      panTarget.copy(lastTarget);
      panned = true;
    }
    const maxPan = Math.max(120, (currentStage?.D?.map?.radius || 60) * 2.1);
    const step = 2 * lastDist * Math.tan(camera.fov * Math.PI / 360) / Math.max(1, stage.clientHeight);
    const dz = dy / Math.max(0.32, Math.sin(manualPitch));
    const c = Math.cos(manualYaw), s = Math.sin(manualYaw);
    panTarget.x = clamp(panTarget.x - step * (c * dx + s * dz), -maxPan, maxPan);
    panTarget.z = clamp(panTarget.z + step * (s * dx - c * dz), -maxPan, maxPan);
  }
  function zoom(ratio) {
    enterManual();
    manualDist = clamp(manualDist * ratio, 10, panned ? 210 : 140);
    wake(300);
  }

  const pointers = new Map();
  let drag = null, pinch = null, rotating = false;
  const gesture = () => {
    const [a, b] = pointers.values();
    const dx = b.clientX - a.clientX, dy = b.clientY - a.clientY;
    return {
      span: Math.max(1, Math.hypot(dx, dy)),
      angle: Math.atan2(dy, dx),
      x: (a.clientX + b.clientX) / 2,
      y: (a.clientY + b.clientY) / 2,
    };
  };

  listen(root, 'click', e => e.stopPropagation());
  listen(stage, 'contextmenu', e => e.preventDefault());
  listen(stage, 'pointerdown', e => {
    if (pointers.size >= 2 || e.button > 2) return;
    e.preventDefault();
    stage.focus({ preventScroll: true });
    stage.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, e);
    drag = pointers.size === 1 ? e : null;
    rotating = e.button === 2 || e.shiftKey;
    if (pointers.size === 2) pinch = gesture();
  });
  listen(stage, 'pointermove', e => {
    const prev = pointers.get(e.pointerId);
    if (!prev) return;
    pointers.set(e.pointerId, e);
    if (pointers.size > 1) {
      const next = gesture();
      enterManual();
      manualYaw += next.angle - pinch.angle;
      pan(next.x - pinch.x, next.y - pinch.y);
      zoom(pinch.span / next.span);
      pinch = next;
      wake(350);
      return;
    }
    if (drag && Math.hypot(e.clientX - drag.clientX, e.clientY - drag.clientY) < 4) return;
    const dx = e.clientX - (drag || prev).clientX;
    const dy = e.clientY - (drag || prev).clientY;
    drag = null;
    if (rotating) {
      enterManual();
      manualYaw -= dx * 0.008;
      manualPitch = clamp(manualPitch + dy * 0.006, 0.14, 1.48);
    } else {
      pan(dx, dy);
    }
    wake(350);
  });
  listen(stage, 'pointerup', e => {
    if (drag && !rotating && drag.button === 0 && drag.pointerId === e.pointerId &&
        Math.hypot(e.clientX - drag.clientX, e.clientY - drag.clientY) < 4) {
      let hit = null;
      if (currentStage?.skin) {
        const rect = stage.getBoundingClientRect();
        const ndcX = ((e.clientX - rect.left) / rect.width) * 2 - 1;
        const ndcY = -((e.clientY - rect.top) / rect.height) * 2 + 1;
        hit = currentStage.skin.pickUnit(ndcX, ndcY, camera);
      }
      if (hit) {
        selectedTarget = { kind: hit.kind, index: hit.index };
        wake(240);
      } else {
        togglePlayback?.();
      }
    }
    pointers.delete(e.pointerId);
    drag = null;
    if (pointers.size < 2) pinch = null;
  });
  const releasePointer = e => {
    pointers.delete(e.pointerId);
    drag = null;
    if (pointers.size < 2) pinch = null;
  };
  listen(stage, 'lostpointercapture', releasePointer);
  listen(stage, 'pointercancel', releasePointer);
  listen(stage, 'dblclick', e => {
    if (!currentStage?.skin) return;
    const rect = stage.getBoundingClientRect();
    const ndcX = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    const ndcY = -((e.clientY - rect.top) / rect.height) * 2 + 1;
    const hit = currentStage.skin.pickUnit(ndcX, ndcY, camera);
    if (hit?.kind === 'raider') {
      camMode = hit.index;
      customCam = false;
      panned = false;
      viewSelect.value = String(hit.index);
      wake(350);
    }
  });
  listen(stage, 'wheel', e => {
    e.preventDefault();
    zoom(Math.exp(clamp(e.deltaY * (e.deltaMode ? 0.025 : 0.0013), -0.35, 0.35)));
  }, { passive: false });

  listen(viewSelect, 'change', () => {
    const v = viewSelect.value;
    camMode = v === 'auto' || v === 'wow' ? v : Number(v);
    customCam = false;
    panned = false;
    wake(350);
  });
  listen(resetBtn, 'click', () => {
    camMode = 'auto';
    customCam = false;
    panned = false;
    autoCamReady = false;
    selectedTarget = { kind: 'npc', index: 0 };
    viewSelect.value = 'auto';
    wake(350);
  });
  listen(styleBtn, 'click', () => setStyle(style === 'real3d' ? 'pixel' : 'real3d'));
  if (cardBtn) {
    listen(cardBtn, 'click', () => {
      showCard = !showCard;
      cardBtn.setAttribute('aria-pressed', String(showCard));
      wake(260);
    });
  }
  listen(practiceBtn, 'click', () => onOpenPractice?.());

  if (media) {
    for (const ev of ['play', 'pause', 'seeked', 'seeking', 'timeupdate', 'loadeddata']) {
      listen(media, ev, () => wake(ev === 'play' ? 1200 : 260));
    }
  }
  listen(document, 'visibilitychange', () => {
    if (!document.hidden) wake(300);
  });

  const ro = new ResizeObserver(fit);
  ro.observe(host);

  async function setStyle(nextStyle) {
    const target = nextStyle === 'pixel' ? 'pixel' : 'real3d';
    style = target;
    if (target === 'real3d' && currentStage && !currentStage.skin) {
      syncStyleBtn(true);
      const sk = await ensureSkin(currentStage, false);
      if (!sk && !signal.aborted) {
        style = 'pixel';
        syncStyleBtn(false);
        onStyle?.('pixel', '实景 3D 模型加载失败，已切回像素版');
        fit();
        return;
      }
    }
    for (const st of stages.values()) st.skin?.setEnabled(style === 'real3d');
    syncStyleBtn(false);
    onStyle?.(style);
    fit();
  }

  const ready = (async () => {
    try {
      const binKey = `${boss.k}-${journalDifficulty}.bin?v=4`;
      onProgress?.('正在加载 12.2 团本三维轨迹…');
      const res = await fetch(new URL(binKey, import.meta.url), { signal });
      if (!res.ok) throw new Error(`轨迹读取失败 (${res.status})`);
      const blob = await res.blob();
      const head = new Uint8Array(await blob.slice(0, 2).arrayBuffer());
      const stream = head[0] === 31 && head[1] === 139
        ? blob.stream().pipeThrough(new DecompressionStream('gzip'))
        : blob;
      data = await new Response(stream).json();
      signal.throwIfAborted();

      const first = resolveBattleTime(data, boss, mode, chapter, media?.currentTime || 0);
      currentKind = first.kind;
      currentStage = await buildStage(first.kind, first.D);
      populateRaiderSelect(first.D);
      if (style === 'real3d') {
        const sk = await ensureSkin(currentStage, false);
        if (!sk) style = 'pixel';
      }
      syncStyleBtn(false);
      fit();
      renderAt(performance.now());
      wake(600);
    } catch (err) {
      if (signal.aborted || disposed) return;
      console.error('12.2 实景 3D 初始化失败:', err);
      onFailure?.('3D 场景加载失败');
      throw err;
    }
  })();

  function destroy() {
    if (disposed) return;
    disposed = true;
    lifecycle.abort();
    cancelAnimationFrame(raf);
    ro.disconnect();
    for (const st of stages.values()) {
      st.skin?.dispose();
      st.scene.traverse(o => {
        o.geometry?.dispose?.();
        for (const m of [o.material].flat()) {
          if (!m) continue;
          m.map?.dispose?.();
          m.dispose?.();
        }
      });
    }
    stages.clear();
    renderer.dispose();
    renderer.forceContextLoss();
    root.remove();
  }

  return {
    ready,
    get style() { return style; },
    get dead() { return false; },
    get picking() { return false; },
    get practicing() { return false; },
    activate() {
      fit();
      wake(600);
    },
    sync(nextMode, nextChapter) {
      mode = nextMode ? 1 : 0;
      chapter = clamp(nextChapter || 0, 0, Math.max(0, (boss.rows?.length || 1) - 1));
      if (cardBtn) cardBtn.hidden = mode === 1;
      wake(400);
    },
    navigate() {
      wake(400);
    },
    setStyle,
    setQuality(q) {
      quality = q === 'light' ? 1 : 0;
      fit();
    },
    refreshRole() {
      wake(200);
    },
    openPicker() {
      onOpenPractice?.();
    },
    destroy,
  };
}
