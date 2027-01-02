// 正式服（12.1 烈毒之渊 / 潮缚石窟 / 基希克斯破封）统一「独立机制沙盘 → 实战印证」共享宿主。
// 在 Mode 0（机制教学）接管前 68% 独立 3D 沙盘、暗玻璃工具栏、左团队框体与右三段因果机制卡；
// 后 32% 无缝退让露出底层真实日志 3D 战斗印证；Mode 1（完整录像）与机制练习完全交还原生引擎。
import * as T from '../three.module.min.js';
import { create } from './stage.js?v=6';
import { attachPtrReal3dSkin, supportsReal3d } from './ptr-skin.js?v=28';
import { createHdrBloomComposer, createAdaptiveQuality, createCombatAudioEngine } from './visual-fx.js?v=10';
import { buildBossDemoData, computeBossDemoCamera, hasBossDemo } from './demo-registry.js?v=5';
import { fitText, wrapText, fillFitText } from '../hud-text.js?v=1';
import {
  activeNoteAt,
  activeSubtitle,
  buildMechanicCard,
  computeRaidFrameState,
  fmtClock,
  isRedundantHudNote,
  resolveBossActionState,
} from './director.js?v=10';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const WIDTH = 1280, HEIGHT = 720;
const JOBS = ['坦克', '近战', '远程', '治疗'];
const ROLE_FILL = ['#3275b8', '#c96f28', '#6874d6', '#289965'];
const ROLE_SHORT = ['坦', '近', '远', '治'];
const compact = () => matchMedia('(pointer: coarse)').matches || innerWidth < 768;

function scanStageScene(scene, D, worldStart, worldEnd, npcStart, npcCount) {
  const voxelArena = [];
  for (let i = worldStart; i < worldEnd; i++) {
    const o = scene.children[i];
    if (o && !o.isLight && !(o.type === 'Object3D' && o.children.length === 0)) voxelArena.push(o);
  }
  const npcGroups = [];
  for (let i = 0; i < npcCount; i++) {
    const root = scene.children[npcStart + i];
    if (root) npcGroups.push({ index: i, root, label: D.labels?.[i] || D.name, role: D.npcs?.[i] ?? 0 });
  }
  return { voxelArena, npcGroups, cannonEntries: [] };
}

export function mountSandboxHost(container, {
  boss,
  isMythic = false,
  media,
  initialMode = 0,
  initialChapter = 0,
  initialStyle = 'real3d',
  assetBase,
  assetMap,
  onStyle,
  onOpenPractice,
  onResetLive,
  togglePlayback,
  isPracticing = () => false,
  setLegacyUiHidden = () => {},
} = {}) {
  if (!boss || !hasBossDemo(boss.k)) return null;
  const demoData = buildBossDemoData(boss.k, Boolean(isMythic));
  if (!demoData) return null;

  const lifecycle = new AbortController();
  const { signal } = lifecycle;
  const listen = (target, name, fn, opts) => target.addEventListener(name, fn, { ...opts, signal });
  const mobile = compact();
  const slotCount = Math.max(1, Object.keys(demoData.demoMeta?.slots || {}).length);

  const layer = document.createElement('div');
  layer.className = 'ptr-sandbox-layer ptr-live-view';
  layer.innerHTML = `
    <canvas class="ptr-sandbox-stage" tabindex="0" aria-label="独立机制沙盘 3D 场景，左键拖动平移地图，右键或按住 Shift 左键拖动旋转镜头，滚轮缩放，单击空白处播放或暂停"></canvas>
    <canvas class="ptr-sandbox-hud" width="${WIDTH}" height="${HEIGHT}" aria-hidden="true"></canvas>
    <div class="raid3d-tools ptr-tools" role="group" aria-label="沙盘与视角控制">
      <select aria-label="视角选择" title="切换视角或跟随队员">
        <option value="auto">智能导播</option>
        <option value="wow">魔兽过肩</option>
      </select>
      <span class="ptr-sep" aria-hidden="true"></span>
      <button type="button" data-demo aria-pressed="true" title="切换先独立机制沙盘后实战印证、仅看沙盘或仅看实战">沙盘→实战</button>
      <button type="button" data-immersive aria-pressed="false" title="切换魔兽沉浸实战界面（释放 90%+ 三维视野）">沉浸实战</button>
      <button type="button" data-sfx aria-pressed="true" title="开关战斗打击与施法合成音效">音效</button>
      <button type="button" data-raid aria-pressed="true" title="显示或隐藏左侧团队框体（支持单击选中/双击跟随）">团队</button>
      <button type="button" data-card aria-pressed="true" title="显示或隐藏右侧机制说明卡">机制卡</button>
      <button type="button" data-style aria-pressed="true" title="切换实景 3D 与像素版">实景 3D</button>
      <span class="ptr-sep" aria-hidden="true"></span>
      <button type="button" data-practice title="进入魔兽操作机制练习">机制练习</button>
      <button type="button" data-reset title="复位镜头">复位</button>
    </div>
    <div class="ptr-toast" aria-live="polite" hidden></div>
    <div class="ptr-hint" aria-hidden="true">左键平移 · 右键旋转 · 滚轮缩放 · 点击队员选目标</div>`;
  container.append(layer);

  const stage = layer.querySelector('.ptr-sandbox-stage');
  const hud = layer.querySelector('.ptr-sandbox-hud');
  const ctx = hud.getContext('2d');
  const viewSelect = layer.querySelector('select');
  const demoBtn = layer.querySelector('[data-demo]');
  const immersiveBtn = layer.querySelector('[data-immersive]');
  const sfxBtn = layer.querySelector('[data-sfx]');
  const raidBtn = layer.querySelector('[data-raid]');
  const cardBtn = layer.querySelector('[data-card]');
  const styleBtn = layer.querySelector('[data-style]');
  const practiceBtn = layer.querySelector('[data-practice]');
  const resetBtn = layer.querySelector('[data-reset]');
  const toastEl = layer.querySelector('.ptr-toast');
  const hintEl = layer.querySelector('.ptr-hint');

  let toastTimer = 0;
  function flashToast(text) {
    if (!toastEl) return;
    toastEl.textContent = text;
    toastEl.hidden = false;
    toastEl.classList.remove('show');
    void toastEl.offsetWidth;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.classList.remove('show'); toastEl.hidden = true; }, 680);
  }

  const renderer = new T.WebGLRenderer({ canvas: stage, antialias: !mobile, powerPreference: 'high-performance' });
  const camera = new T.PerspectiveCamera(46, WIDTH / HEIGHT, 0.8, 720);
  const bloomComposer = createHdrBloomComposer(renderer);
  const adaptiveQuality = createAdaptiveQuality({ initialTier: mobile ? 0 : 2 });
  const combatAudio = createCombatAudioEngine({ enabled: true });

  let mode = initialMode ? 1 : 0;
  let chapter = clamp(initialChapter || 0, 0, Math.max(0, (boss.rows?.length || 1) - 1));
  let demoMode = 'auto'; // 'auto' | 'demo' | 'live'
  let immersiveHud = false;
  let prevCamBeforeImmersive = 'auto';
  let shakeTimer = 0;
  let shakeAmp = 0;
  let showRaidFrame = true;
  let showCard = true;
  let style = initialStyle === 'pixel' ? 'pixel' : 'real3d';
  let stageEntry = null;
  let raf = 0;
  let lastNow = performance.now();
  let activeUntil = 0;
  let disposed = false;

  let camMode = 'auto';
  let manualYaw = 0, manualPitch = 0.72, manualDist = 56;
  let customCam = false, panned = false;
  let autoCamReady = false;
  let lastSlotRendered = -1;
  let lastInSandbox = null;
  let lastPhaseIdx = -1;
  let selectedTarget = { kind: 'npc', index: 0 };
  let raidHitBoxes = [];
  let hoveredRaidId = -1;
  let lastHoverCheck = 0;

  const camTarget = new T.Vector3(0, 1.5, 0);
  const autoCam = { x: 0, y: 1.5, z: 0, yaw: 0, pitch: 0.72, dist: 56 };
  const projV = new T.Vector3();

  // 填充 12 人教学示范团跟随菜单
  const byRole = [[], [], [], []];
  for (let i = 1; i < demoData.roles.length; i++) {
    const r = demoData.roles[i];
    if (r >= 0 && r < 4) byRole[r].push(i);
  }
  byRole.forEach((ids, r) => {
    if (!ids.length) return;
    const grp = document.createElement('optgroup');
    grp.label = JOBS[r];
    ids.forEach(id => grp.append(new Option(`${JOBS[r]} ${id} 号`, String(id))));
    viewSelect.append(grp);
  });

  function syncStyleBtn(loading = false) {
    if (!styleBtn) return;
    styleBtn.disabled = loading || !supportsReal3d(boss.k);
    styleBtn.setAttribute('aria-pressed', String(style === 'real3d'));
    styleBtn.textContent = loading ? '加载实景…' : style === 'real3d' ? '实景 3D' : '像素版';
  }

  function syncDemoBtn() {
    if (!demoBtn) return;
    demoBtn.textContent = demoMode === 'auto' ? '沙盘→实战' : demoMode === 'demo' ? '仅机制沙盘' : '仅实战日志';
    demoBtn.setAttribute('aria-pressed', String(demoMode !== 'live'));
  }

  function fit() {
    const rect = container.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = Math.min(window.devicePixelRatio || 1, mobile ? 1.5 : 2);
    renderer.setPixelRatio(dpr);
    renderer.setSize(rect.width, rect.height, false);
    bloomComposer.setSize(rect.width, rect.height, dpr);
    camera.aspect = rect.width / rect.height;
    camera.updateProjectionMatrix();
    wake(120);
  }

  function wake(ms = 320) {
    if (disposed) return;
    activeUntil = Math.max(activeUntil, performance.now() + ms);
    if (!raf) raf = requestAnimationFrame(loop);
  }

  function bar(x, y, w, h, fill) {
    ctx.fillStyle = fill;
    ctx.fillRect(x, y, w, h);
  }

  function label(text, x, y, size, fill, align = 'left', maxW) {
    ctx.font = `600 ${size}px "Microsoft YaHei", sans-serif`;
    ctx.fillStyle = fill;
    ctx.textAlign = align;
    ctx.textBaseline = 'middle';
    fillFitText(ctx, text, x, y, maxW);
  }

  function wrapLines(text, maxW, font, maxLines = 4) {
    ctx.font = font;
    return wrapText(ctx, text, maxW, maxLines);
  }

  function projectWorld(wx, wy, wz) {
    projV.set(wx, wy, wz).project(camera);
    if (projV.z < -1 || projV.z > 1) return null;
    const sx = (projV.x * 0.5 + 0.5) * WIDTH;
    const sy = (-projV.y * 0.5 + 0.5) * HEIGHT;
    if (sx < -80 || sx > WIDTH + 80 || sy < -60 || sy > HEIGHT + 60) return null;
    return { x: sx, y: sy };
  }

  function resolveChapterState(mediaTime) {
    const rows = boss.rows || [];
    if (!rows.length) return { idx: 0, row: null, frac: 0 };
    let idx = rows.findIndex(r => mediaTime >= r.a - 0.02 && mediaTime < r.b);
    if (idx < 0) idx = mediaTime < rows[0].a ? 0 : rows.length - 1;
    const row = rows[idx];
    const span = Math.max(0.1, (row.b ?? 1) - (row.a ?? 0));
    const frac = clamp((mediaTime - (row.a ?? 0)) / span, 0, 1);
    return { idx, row, frac };
  }

  function drawMechanicCard(row, frac) {
    if (!showCard || immersiveHud || !row) return;
    const card = buildMechanicCard(row, frac);
    if (!card?.steps?.length) return;
    const cw = 324;
    const cx = WIDTH - cw - 18;
    const cy = 68;
    const pad = 12;
    const bodyFont = '500 12.5px "Microsoft YaHei", sans-serif';
    const blocks = card.steps.map(step => ({
      ...step,
      lines: wrapLines(step.text, cw - pad * 2 - 14, bodyFont, 4),
    }));
    const headerH = card.phase ? 44 : 28;
    const ch = headerH + 10 + blocks.reduce((acc, b) => acc + 22 + b.lines.length * 16.5 + 8, 0) + 4;

    ctx.save();
    ctx.fillStyle = '#07111ee8';
    ctx.beginPath();
    ctx.roundRect(cx, cy, cw, ch, 10);
    ctx.fill();
    ctx.strokeStyle = 'rgba(134, 197, 255, 0.34)';
    ctx.lineWidth = 1.2;
    ctx.stroke();

    const activeStepObj = card.activeStep >= 0 ? card.steps[card.activeStep] : null;
    label(card.skill || row.skill || '当前机制', cx + pad, cy + 16, 15, '#ffdf9a', 'left', activeStepObj ? cw - 114 : cw - pad * 2);
    if (activeStepObj) {
      const pill = `正在讲 · ${activeStepObj.badge}`;
      ctx.font = '600 11px "Microsoft YaHei", sans-serif';
      const pw = ctx.measureText(pill).width + 14;
      const px = cx + cw - pad - pw;
      ctx.fillStyle = activeStepObj.accent + '28';
      ctx.beginPath();
      ctx.roundRect(px, cy + 6, pw, 19, 10);
      ctx.fill();
      ctx.strokeStyle = activeStepObj.accent + 'aa';
      ctx.lineWidth = 1;
      ctx.stroke();
      label(pill, px + pw * 0.5, cy + 15.5, 11, activeStepObj.accent, 'center');
    }
    if (card.phase) label(card.phase, cx + pad, cy + 34, 11.5, '#8db4d8', 'left', cw - pad * 2);
    bar(cx + pad, cy + headerH + 1, cw - pad * 2, 1, 'rgba(148, 184, 224, 0.22)');

    let y = cy + headerH + 8;
    blocks.forEach((b, i) => {
      const isCur = card.hasLogic && i === card.activeStep;
      const boxH = 20 + b.lines.length * 16.5 + 6;
      ctx.fillStyle = isCur ? 'rgba(20, 44, 72, 0.92)' : 'rgba(11, 24, 41, 0.68)';
      ctx.beginPath();
      ctx.roundRect(cx + pad, y, cw - pad * 2, boxH, 7);
      ctx.fill();
      bar(cx + pad, y + 4, isCur ? 3.5 : 2.5, boxH - 8, isCur ? b.accent : b.accent + '88');
      label(b.label, cx + pad + 10, y + 11, 12, isCur ? b.accent : '#9ec2e2', 'left', cw - pad * 2 - 16);
      ctx.font = bodyFont;
      ctx.fillStyle = isCur ? '#f7fbff' : '#c9dbee';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      let ty = y + 21;
      for (const ln of b.lines) {
        ctx.fillText(ln, cx + pad + 10, ty);
        ty += 16.5;
      }
      y += boxH + 6;
    });
    ctx.restore();
  }

  function drawRaidFrame(raidState) {
    raidHitBoxes = [];
    if (!showRaidFrame || immersiveHud || !raidState?.total) return;
    const rx = 18, ry = 116;
    const cols = raidState.total <= 10 ? 2 : 3;
    const cellW = cols === 2 ? 124 : 84;
    const cellH = 33, gap = 4, pad = 8;
    const rw = pad * 2 + cols * cellW + (cols - 1) * gap;
    let totalH = pad;
    for (const grp of raidState.groups) {
      const rowsCnt = Math.max(1, Math.ceil(grp.members.length / cols));
      totalH += 20 + rowsCnt * cellH + Math.max(0, rowsCnt - 1) * gap + 7;
    }
    totalH += 4;

    ctx.save();
    ctx.fillStyle = '#090e17e8';
    ctx.beginPath();
    ctx.roundRect(rx, ry, rw, totalH, 8);
    ctx.fill();
    ctx.strokeStyle = 'rgba(130, 158, 194, 0.36)';
    ctx.lineWidth = 1.2;
    ctx.stroke();

    let gy = ry + pad;
    for (const grp of raidState.groups) {
      bar(rx + pad, gy + 2, 3, 13, grp.accent);
      label(grp.label, rx + pad + 8, gy + 8.5, 11.5, grp.accent, 'left', rw - pad * 2 - 10);
      gy += 20;
      for (let i = 0; i < grp.members.length; i++) {
        const m = grp.members[i];
        const cx = rx + pad + (i % cols) * (cellW + gap);
        const cy = gy + Math.floor(i / cols) * (cellH + gap);
        raidHitBoxes.push({ id: m.id, x: cx, y: cy, w: cellW, h: cellH });
        const isSel = selectedTarget?.kind === 'raider' && selectedTarget.index === m.id;
        const isHov = hoveredRaidId === m.id;

        ctx.fillStyle = m.dead ? '#1d1f26' : '#161b24';
        ctx.fillRect(cx, cy, cellW, cellH);
        if (!m.dead && m.hp > 0) {
          const fw = Math.max(2, (cellW - 2) * (m.hp / 100));
          ctx.fillStyle = ROLE_FILL[m.role] || '#4a7ec4';
          ctx.fillRect(cx + 1, cy + 1, fw, cellH - 2);
          ctx.fillStyle = 'rgba(255,255,255,0.13)';
          ctx.fillRect(cx + 1, cy + 1, fw, 6);
        }
        if (isSel || isHov) {
          ctx.strokeStyle = isSel ? '#ffd978' : 'rgba(147, 197, 253, 0.85)';
          ctx.lineWidth = isSel ? 2.0 : 1.4;
        } else if (m.hitIntensity > 0.02) {
          ctx.fillStyle = `rgba(255, 55, 45, ${(m.hitIntensity * 0.28).toFixed(3)})`;
          ctx.fillRect(cx + 1, cy + 1, cellW - 2, cellH - 2);
          ctx.strokeStyle = `rgba(255, 68, 58, ${(0.45 + m.hitIntensity * 0.55).toFixed(3)})`;
          ctx.lineWidth = 1.6;
        } else {
          ctx.strokeStyle = 'rgba(10, 14, 22, 0.92)';
          ctx.lineWidth = 1;
        }
        ctx.strokeRect(cx + 0.5, cy + 0.5, cellW - 1, cellH - 1);
        const nameTxt = `${ROLE_SHORT[m.role] || '队'}${String(m.id).padStart(2, '0')}`;
        label(nameTxt, cx + 4, cy + 9.5, 11, m.dead ? '#7c8594' : '#ffffff', 'left', cellW - 8);
        label(m.dead ? '死亡' : `${Math.round(m.hp)}%`, cx + 4, cy + 24.5, 10.5, m.dead ? '#f87171' : (m.hp < 45 ? '#fde047' : '#e2eef8'), 'left');
      }
      gy += Math.max(1, Math.ceil(grp.members.length / cols)) * (cellH + gap) + 3;
    }
    ctx.restore();
  }

  function drawTacticalMinimap(poses) {
    const r = 56;
    const cx = WIDTH - r - 20;
    const cy = (!showCard || immersiveHud) ? (72 + r) : (HEIGHT - r - 72);
    const mapR = Math.max(32, (demoData.map?.radius || 52) * 1.12);
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(7, 13, 24, 0.84)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(229, 188, 102, 0.68)';
    ctx.lineWidth = 2.2;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, r * 0.62, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(130, 175, 225, 0.16)';
    ctx.lineWidth = 1;
    ctx.stroke();

    // 相机视锥扇区
    const lookAng = manualYaw + Math.PI;
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.arc(cx, cy, r * 0.92, lookAng - Math.PI * 0.5 - 0.36, lookAng - Math.PI * 0.5 + 0.36);
    ctx.closePath();
    ctx.fillStyle = 'rgba(98, 217, 255, 0.11)';
    ctx.fill();

    for (let i = 1; i < poses.length; i++) {
      const p = poses[i];
      if (!p || p.stale || p.hp <= 0) continue;
      const mx = cx + clamp(p.x / mapR, -0.92, 0.92) * (r - 6);
      const my = cy + clamp(p.z / mapR, -0.92, 0.92) * (r - 6);
      ctx.fillStyle = ROLE_FILL[demoData.roles[i]] || '#62d9ff';
      ctx.beginPath();
      ctx.arc(mx, my, 3.0, 0, Math.PI * 2);
      ctx.fill();
    }
    const bp = poses[0];
    if (bp && !bp.stale && bp.hp > 0) {
      const bx = cx + clamp(bp.x / mapR, -0.92, 0.92) * (r - 7);
      const by = cy + clamp(bp.z / mapR, -0.92, 0.92) * (r - 7);
      ctx.fillStyle = '#ff4b4b';
      ctx.strokeStyle = '#ffd98e';
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(bx, by, 5.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
    label('N', cx, cy - r + 9, 10, '#f3d286', 'center');
    ctx.restore();
  }

  function drawSandboxHud(poses, activeIdx, activeRow, slot, frac, demoFrac, tMs, mediaTime, bossAction, raidState) {
    ctx.clearRect(0, 0, WIDTH, HEIGHT);

    // 1. 顶部信息栏
    bar(0, 0, WIDTH, 56, '#07111edd');
    const viewLabel = panned
      ? '自由平移'
      : camMode === 'auto'
        ? (customCam ? '自由环视' : '智能导播')
        : camMode === 'wow'
          ? '魔兽过肩'
          : `${JOBS[demoData.roles[camMode]] || '队员'} · ${camMode} 号`;
    label(`${viewLabel} · 独立机制沙盘`, 22, 28, 16.5, '#5ef9d8', 'left', 430);
    label(demoData.name || boss.label, 640, 21, 22, '#ffdc95', 'center');
    const hp = clamp(poses[0]?.hp ?? 100, 0, 100);
    bar(488, 40, 304, 6, '#49272d');
    bar(488, 40, 3.04 * hp, 6, '#fc785d');
    label(hp.toFixed(1) + '%', 804, 29, 17, '#ffe9da');
    const rightText = `${activeRow?.skill || activeRow?.phase || ''} · 沙盘 ${Math.round(demoFrac * 100)}%`;
    label(rightText, 1256, 28, 16.5, '#f9dc95', 'right', 390);

    // 2. 3D 场内注释标签（严格避开左团队框 x>=306、右机制卡 x<=936、顶栏 y>=114）
    const slotCfg = demoData.demoMeta?.slots?.[slot];
    if (slotCfg?.labels3d?.length) {
      const placed = [];
      for (const item of slotCfg.labels3d) {
        if (tMs < item.a || tMs > item.b) continue;
        let wx, wy, wz;
        if (item.uid != null) {
          const p = poses[item.uid];
          if (!p || p.stale) continue;
          wx = p.x; wy = item.uid === 0 ? 7.6 : 4.2; wz = p.z;
        } else if (item.pos) {
          [wx, wy, wz] = item.pos;
        } else continue;
        const scr = projectWorld(wx, wy, wz);
        if (!scr) continue;
        ctx.save();
        ctx.font = '700 13px "Microsoft YaHei", sans-serif';
        const tw = Math.min(250, ctx.measureText(item.text).width + 20);
        const bx = clamp(scr.x - tw * 0.5, 306, WIDTH - 344 - tw);
        let by = clamp(scr.y - 14, 114, 570);
        for (const r of placed) {
          if (Math.abs(bx - r.x) < (tw + r.w) * 0.5 && Math.abs(by - r.y) < 26) by = clamp(r.y - 28, 114, 570);
        }
        placed.push({ x: bx, y: by, w: tw });
        ctx.fillStyle = '#08121feb';
        ctx.beginPath();
        ctx.roundRect(bx, by, tw, 24, 6);
        ctx.fill();
        ctx.strokeStyle = item.color || '#5ef9d8';
        ctx.lineWidth = 1.4;
        ctx.stroke();
        label(item.text, bx + tw * 0.5, by + 12, 12.5, item.color || '#e9fff9', 'center', tw - 12);
        ctx.restore();
      }
    }

    // 3. 左团队框 + 右三段因果机制卡 + 魔兽圆形战术小地图
    drawRaidFrame(raidState);
    drawMechanicCard(activeRow, frac);
    drawTacticalMinimap(poses);

    // 4. 关键节点提示条（自动换行自适应高度，严禁压扁字形）
    const note = activeNoteAt(demoData, tMs);
    if (note && !isRedundantHudNote(note, activeRow)) {
      const nw = 430;
      const nx = clamp(640 - nw * 0.5, 306, WIDTH - 344 - nw);
      const ny = 68;
      ctx.save();
      ctx.font = '600 13.5px "Microsoft YaHei", sans-serif';
      const titleLines = wrapText(ctx, note.title, nw - 24, 2);
      ctx.font = '500 11.5px "Microsoft YaHei", sans-serif';
      const bodyLines = note.body ? wrapText(ctx, note.body, nw - 24, 2) : [];
      const nh = 12 + titleLines.length * 18 + (bodyLines.length ? 4 + bodyLines.length * 16 : 0);
      ctx.fillStyle = '#091524eb';
      ctx.beginPath();
      ctx.roundRect(nx, ny, nw, nh, 8);
      ctx.fill();
      ctx.strokeStyle = note.accent || '#38bdf8';
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.font = '600 13.5px "Microsoft YaHei", sans-serif';
      ctx.fillStyle = '#fff5dc';
      let ty = ny + 15;
      for (const ln of titleLines) {
        ctx.fillText(ln, nx + nw * 0.5, ty);
        ty += 18;
      }
      if (bodyLines.length) {
        ty += 2;
        ctx.font = '500 11.5px "Microsoft YaHei", sans-serif';
        ctx.fillStyle = '#b6d5ec';
        for (const ln of bodyLines) {
          ctx.fillText(ln, nx + nw * 0.5, ty);
          ty += 16;
        }
      }
      ctx.restore();
    }

    // 5. 首领施法条 + 底部解说字幕（超宽自动双行排版，严禁横向压扁字形）
    const cast = bossAction?.overheadCast;
    if (cast) {
      bar(450, 588, 380, 50, '#09131deb');
      bar(450, 588, 4, 50, cast.accent || '#fbbf24');
      label('首领正在施放技能', 466, 603, 12.5, '#b8cbd9');
      label(cast.name, 466, 623, 17.5, '#ffd98e', 'left', 270);
      label(cast.left || '', 816, 623, 16, '#ffffff', 'right');
      bar(450, 635, 380 * clamp(cast.pct, 0, 1), 3, cast.accent || '#fbbf24');
    }

    const sub = activeSubtitle(activeRow, frac);
    if (sub?.text) {
      const rawTag = sub.stepTag ? `${activeRow.skill} · ${sub.stepTag}` : `${activeRow.skill || ''}`;
      ctx.save();
      ctx.font = '600 14px "Microsoft YaHei", sans-serif';
      const tag = rawTag ? fitText(ctx, rawTag, 230) : '';
      const tagW = tag ? ctx.measureText(tag).width + 20 : 0;
      const maxBoxW = WIDTH - 48;
      const maxTextW = maxBoxW - tagW - 36;
      ctx.font = '600 19.5px "Microsoft YaHei", sans-serif';
      const singleW = ctx.measureText(sub.text).width;
      let subLines = [sub.text];
      let subFontSize = 19.5;
      let boxH = 48;
      let boxY = 652;
      if (singleW > maxTextW) {
        subFontSize = 17;
        ctx.font = `600 ${subFontSize}px "Microsoft YaHei", sans-serif`;
        subLines = wrapText(ctx, sub.text, maxTextW, 2);
        boxH = subLines.length > 1 ? 58 : 48;
        boxY = 702 - boxH;
      }
      const widestLine = Math.max(...subLines.map(ln => ctx.measureText(ln).width));
      const totalW = Math.min(maxBoxW, tagW + widestLine + 38);
      const boxX = (WIDTH - totalW) * 0.5;
      ctx.fillStyle = '#07111ef0';
      ctx.beginPath();
      ctx.roundRect(boxX, boxY, totalW, boxH, 8);
      ctx.fill();
      if (tag) {
        ctx.fillStyle = '#241a10';
        ctx.beginPath();
        ctx.roundRect(boxX + 10, boxY + (boxH - 28) * 0.5, tagW, 28, 5);
        ctx.fill();
        ctx.strokeStyle = '#e7b55a';
        ctx.lineWidth = 1;
        ctx.stroke();
        label(tag, boxX + 10 + tagW * 0.5, boxY + boxH * 0.5, 14, '#ffd98e', 'center');
      }
      ctx.font = `600 ${subFontSize}px "Microsoft YaHei", sans-serif`;
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      const textX = boxX + (tag ? 22 + tagW : 20);
      if (subLines.length === 1) {
        ctx.fillText(subLines[0], textX, boxY + boxH * 0.5);
      } else {
        const lh = 22;
        const startY = boxY + (boxH - lh) * 0.5;
        ctx.fillText(subLines[0], textX, startY);
        ctx.fillText(subLines[1], textX, startY + lh);
      }
      ctx.restore();
    }
  }

  function drawLiveProofOverlay(activeIdx, activeRow, frac) {
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
    drawMechanicCard(activeRow, frac);
    if (demoMode === 'auto' && frac >= 0.68 && frac < 0.88) {
      const pillText = '切换实战印证  ·  以下对照真实击杀战斗日志';
      ctx.save();
      ctx.font = '600 14px "Microsoft YaHei", sans-serif';
      const tw = Math.min(440, ctx.measureText(pillText).width + 30);
      const tx = clamp(640 - tw * 0.5, 440, WIDTH - 348 - tw);
      ctx.fillStyle = '#241808ee';
      ctx.beginPath();
      ctx.roundRect(tx, 68, tw, 30, 15);
      ctx.fill();
      ctx.strokeStyle = '#ffcf6b';
      ctx.lineWidth = 1.4;
      ctx.stroke();
      label(pillText, tx + tw * 0.5, 83, 13.5, '#fff4d2', 'center', tw - 20);
      ctx.restore();
    }
  }

  async function ensureSkin(entry) {
    if (!entry || entry.skin || entry.skinFailed || !supportsReal3d(boss.k)) return entry?.skin || null;
    syncStyleBtn(true);
    try {
      const sk = await attachPtrReal3dSkin({
        scene: entry.scene,
        renderer,
        D: demoData,
        voxelArena: entry.voxelArena,
        npcGroups: entry.npcGroups,
        raiderEntries: entry.raiderEntries,
        zoneMeshes: entry.zoneMeshes,
        cannonEntries: entry.cannonEntries,
        assetBase: assetBase || new URL('../assets/', import.meta.url).href,
        assetMap,
        signal,
        onAsyncReady: () => wake(200),
      });
      if (signal.aborted || disposed) { sk.dispose(); return null; }
      entry.skin = sk;
      sk.setEnabled(style === 'real3d');
      syncStyleBtn(false);
      wake(300);
      return sk;
    } catch (err) {
      if (!signal.aborted) console.warn('沙盘实景 3D 加载失败:', err);
      entry.skinFailed = true;
      style = 'pixel';
      syncStyleBtn(false);
      return null;
    }
  }

  function buildStage() {
    const scene = new T.Scene();
    const art = create(demoData);
    const worldStart = scene.children.length;
    art.world(scene);
    const worldEnd = scene.children.length;

    const npcStart = scene.children.length;
    const rigs = demoData.npcs.map((_, i) => art.design(scene, i));
    const npcCount = demoData.npcs.length;

    const units = demoData.roles.map((r, i) => i ? art.knight(scene, [0x61b2ff, 0xff8055, 0xce8fff, 0x6bf675][r], r, r === 2) : null);
    const zones = Array.from({ length: 128 }, () => art.zone(scene));
    let zoneCount = 0;
    const mark = (...args) => zones[zoneCount++]?.show(...args);
    const fx = art.mechanics(scene, mark);

    const { voxelArena, npcGroups, cannonEntries } = scanStageScene(scene, demoData, worldStart, worldEnd, npcStart, npcCount);
    const raiderEntries = [];
    for (let i = 1; i < units.length; i++) {
      if (units[i]?.root) raiderEntries.push({ index: i, role: demoData.roles[i], root: units[i].root, isPlayer: false });
    }
    const zoneMeshes = zones.map(z => z.root);
    return {
      scene, art, rigs, units, zones, fx,
      voxelArena, npcGroups, raiderEntries, zoneMeshes, cannonEntries,
      resetZones() {
        for (const z of zones) z.root.visible = false;
        zoneCount = 0;
      },
      mark,
      skin: null,
      skinFailed: false,
    };
  }

  function renderAt(now) {
    const dt = clamp((now - lastNow) / 1000, 0, 0.08);
    lastNow = now;
    const practicing = Boolean(isPracticing());
    const activeOverlay = mode === 0 && !practicing;

    layer.hidden = !activeOverlay;
    setLegacyUiHidden(activeOverlay);
    if (!activeOverlay) {
      lastInSandbox = null;
      return;
    }

    const mediaTime = media?.currentTime || 0;
    const { idx: activeIdx, row: activeRow, frac } = resolveChapterState(mediaTime);
    if (activeIdx !== lastPhaseIdx) {
      lastPhaseIdx = activeIdx;
      // 切换章节自动释放旧平移/环视锁
      customCam = false;
      panned = false;
      autoCamReady = false;
    }

    const inSandbox = demoMode === 'demo' || (demoMode === 'auto' && frac < 0.68);
    if (inSandbox !== lastInSandbox) {
      lastInSandbox = inSandbox;
      stage.style.opacity = inSandbox ? '1' : '0';
      stage.style.pointerEvents = inSandbox ? 'auto' : 'none';
      if (hintEl) hintEl.hidden = !inSandbox;
      if (raidBtn) raidBtn.hidden = !inSandbox;
      if (viewSelect) viewSelect.hidden = !inSandbox;
    }

    if (!inSandbox) {
      drawLiveProofOverlay(activeIdx, activeRow, frac);
      return;
    }

    if (!stageEntry) return;
    const slot = clamp(activeIdx, 0, slotCount - 1);
    const demoFrac = demoMode === 'demo' ? frac : clamp(frac / 0.68, 0, 1);
    const tMs = slot * 20000 + demoFrac * 12000;
    if (slot !== lastSlotRendered) {
      lastSlotRendered = slot;
      autoCamReady = false;
    }

    stageEntry.resetZones();
    const G = { time: tMs, threats: [] };
    stageEntry.rigs.forEach(fn => fn(tMs, stageEntry.mark, G));
    const poses = demoData.roles.map((_, i) => i ? stageEntry.art.actorPose(demoData.tracks[i], tMs) : stageEntry.art.unit(0, tMs));
    stageEntry.fx(tMs, poses, G);

    const sec = tMs * 0.001;
    for (let i = 1; i < stageEntry.units.length; i++) {
      const p = poses[i];
      const f = stageEntry.units[i];
      if (!f || !p) continue;
      f.root.visible = !p.stale;
      f.root.position.set(p.x, 0, p.z);
      f.root.rotation.y = p.yaw;
      f.root.scale.setScalar(1);
      f.update(sec, p.speed || 0, null, 0, p.hp > 0 ? 0 : 1, p.run || 0, p.lean || 0, 0, p.twist || 0, p);
    }

    const bossAction = resolveBossActionState(demoData, tMs, poses[0], poses, null);
    if (bossAction?.facePoint && stageEntry.npcGroups[0]?.root) {
      const dx = bossAction.facePoint.x - stageEntry.npcGroups[0].root.position.x;
      const dz = bossAction.facePoint.z - stageEntry.npcGroups[0].root.position.z;
      if (dx * dx + dz * dz > 0.25) stageEntry.npcGroups[0].root.rotation.y = Math.atan2(dx, dz);
    }
    const raidState = computeRaidFrameState(demoData, poses, tMs);

    // 相机更新
    if (camMode === 'auto' && !customCam && !panned) {
      const targetCam = computeBossDemoCamera(boss.k, slot, demoFrac, Boolean(isMythic), poses);
      const blend = autoCamReady ? clamp(dt * 4.2, 0, 1) : 1;
      autoCamReady = true;
      autoCam.x += (targetCam.x - autoCam.x) * blend;
      autoCam.y += ((targetCam.y ?? 1.6) - autoCam.y) * blend;
      autoCam.z += (targetCam.z - autoCam.z) * blend;
      const dy = Math.atan2(Math.sin(targetCam.yaw - autoCam.yaw), Math.cos(targetCam.yaw - autoCam.yaw));
      autoCam.yaw += dy * blend;
      autoCam.pitch += (targetCam.pitch - autoCam.pitch) * blend;
      autoCam.dist += (targetCam.dist - autoCam.dist) * blend;
      camTarget.set(autoCam.x, autoCam.y, autoCam.z);
      manualYaw = autoCam.yaw;
      manualPitch = autoCam.pitch;
      manualDist = autoCam.dist;
    } else if (camMode === 'wow') {
      const tp = poses[1] || poses[0] || { x: 0, z: 0, yaw: 0 };
      camTarget.set(tp.x, 2.2, tp.z);
      if (!customCam) { manualYaw = (tp.yaw || 0) + Math.PI; manualPitch = 0.34; manualDist = 18; }
    } else if (typeof camMode === 'number' && poses[camMode]) {
      const tp = poses[camMode];
      camTarget.set(tp.x, 2.0, tp.z);
      if (!customCam) { manualPitch = 0.54; manualDist = 26; }
    }

    const cp = clamp(manualPitch, 0.14, 1.48);
    const cd = clamp(manualDist, 14, 130);
    camera.position.set(
      camTarget.x + Math.sin(manualYaw) * Math.cos(cp) * cd,
      camTarget.y + Math.sin(cp) * cd,
      camTarget.z + Math.cos(manualYaw) * Math.cos(cp) * cd,
    );
    camera.lookAt(camTarget);
    camera.updateMatrixWorld();

    let targetSpec = null;
    if (selectedTarget?.kind === 'npc' && stageEntry.npcGroups[0]?.root?.visible) {
      const g = stageEntry.npcGroups[0];
      targetSpec = {
        visible: true, kind: 'npc', index: 0,
        x: g.root.position.x, z: g.root.position.z, yaw: g.root.rotation.y,
        radius: stageEntry.skin?.getNpcRadius(0) || 4.2, hostile: true, showFacing: true,
      };
    } else if (selectedTarget?.kind === 'raider') {
      const p = poses[selectedTarget.index];
      if (p && !p.stale) {
        targetSpec = {
          visible: true, kind: 'raider', index: selectedTarget.index,
          x: p.x, z: p.z, yaw: p.yaw, radius: 1.5, hostile: false, showFacing: false,
        };
      }
    }

    if (stageEntry.skin?.enabled) {
      const syncInfo = stageEntry.skin.sync(dt, tMs, camera, {
        highQuality: true,
        shadows: adaptiveQuality.shadows,
        cutDepth: camMode !== 'auto' ? cd : 0,
        target: targetSpec,
        player: null,
        poses,
        paused: Boolean(media?.paused || media?.ended),
      });
      if (syncInfo?.impactTriggered && !media?.paused) {
        shakeTimer = 0.28;
        shakeAmp = 0.55;
        combatAudio.playBossImpact();
      } else if (syncInfo?.castStarted && !media?.paused) {
        combatAudio.playBossCast();
      }
    }
    if (shakeTimer > 0) {
      shakeTimer = Math.max(0, shakeTimer - dt);
      const decay = shakeTimer / 0.28;
      const m = shakeAmp * decay * decay;
      camera.position.x += Math.sin(now * 0.085) * m;
      camera.position.y += Math.cos(now * 0.115) * m * 0.7;
    }
    const useBloom = Boolean(stageEntry.skin?.enabled && adaptiveQuality.bloom);
    const rStart = performance.now();
    bloomComposer.render(stageEntry.scene, camera, { bloom: useBloom, bloomStrength: 0.30, exposure: 1.05 });
    adaptiveQuality.sample(performance.now() - rStart);
    drawSandboxHud(poses, activeIdx, activeRow, slot, frac, demoFrac, tMs, mediaTime, bossAction, raidState);
  }

  function loop(now) {
    raf = 0;
    if (disposed) return;
    renderAt(now);
    const running = !layer.hidden && (!media?.paused || now < activeUntil);
    if (running) raf = requestAnimationFrame(loop);
  }

  // ── 指针交互（与 12.2 ptr/viewer.js 完全一致） ────────────────────────────
  function hitRaidCell(e) {
    if (!raidHitBoxes.length) return -1;
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return -1;
    const hx = ((e.clientX - rect.left) / rect.width) * WIDTH;
    const hy = ((e.clientY - rect.top) / rect.height) * HEIGHT;
    for (const box of raidHitBoxes) {
      if (hx >= box.x && hx <= box.x + box.w && hy >= box.y && hy <= box.y + box.h) return box.id;
    }
    return -1;
  }

  let dragMode = null, dragMoved = false, prevX = 0, prevY = 0, downX = 0, downY = 0;
  listen(stage, 'contextmenu', e => e.preventDefault());
  listen(stage, 'pointerdown', e => {
    if (e.button !== 0 && e.button !== 2) return;
    e.preventDefault();
    stage.focus({ preventScroll: true });
    stage.setPointerCapture(e.pointerId);
    downX = prevX = e.clientX;
    downY = prevY = e.clientY;
    dragMoved = false;
    dragMode = (e.button === 2 || e.shiftKey) ? 'orbit' : 'pan';
  });
  listen(stage, 'pointermove', e => {
    if (!dragMode) {
      const now = performance.now();
      if (now - lastHoverCheck > 40) {
        lastHoverCheck = now;
        const rid = hitRaidCell(e);
        if (rid !== hoveredRaidId) { hoveredRaidId = rid; wake(120); }
        stage.style.cursor = rid >= 0 ? 'pointer' : '';
      }
      return;
    }
    const dx = e.clientX - prevX, dy = e.clientY - prevY;
    prevX = e.clientX; prevY = e.clientY;
    if (!dragMoved && Math.hypot(e.clientX - downX, e.clientY - downY) >= 4) dragMoved = true;
    if (!dragMoved) return;
    if (dragMode === 'orbit') {
      customCam = true;
      manualYaw -= dx * 0.0058;
      manualPitch = clamp(manualPitch + dy * 0.0046, 0.14, 1.48);
    } else {
      panned = true;
      const scale = manualDist * 0.0014;
      const rightX = Math.cos(manualYaw), rightZ = -Math.sin(manualYaw);
      const fwdX = -Math.sin(manualYaw), fwdZ = -Math.cos(manualYaw);
      camTarget.x -= (dx * rightX - dy * fwdX) * scale;
      camTarget.z -= (dx * rightZ - dy * fwdZ) * scale;
    }
    wake(200);
  });
  listen(stage, 'pointerup', e => {
    const wasTap = dragMode && !dragMoved && e.button === 0;
    dragMode = null;
    if (!wasTap) return;
    const rid = hitRaidCell(e);
    if (rid >= 0) {
      selectedTarget = { kind: 'raider', index: rid };
      flashToast(`选中队员 ${rid} 号`);
      wake(260);
      return;
    }
    if (stageEntry?.skin) {
      const rect = stage.getBoundingClientRect();
      const ndcX = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ndcY = -((e.clientY - rect.top) / rect.height) * 2 + 1;
      const hit = stageEntry.skin.pickUnit(ndcX, ndcY, camera);
      if (hit) {
        selectedTarget = hit;
        flashToast(hit.kind === 'raider' ? `选中队员 ${hit.index} 号` : `选中 ${demoData.name}`);
        wake(260);
        return;
      }
    }
    togglePlayback?.();
    flashToast(media?.paused ? '❚❚ 已暂停' : '▶ 继续播放');
    wake(260);
  });
  listen(stage, 'dblclick', e => {
    const rid = hitRaidCell(e);
    if (rid >= 0) {
      camMode = rid;
      customCam = false;
      panned = false;
      viewSelect.value = String(rid);
      flashToast(`跟随队员 ${rid} 号`);
      wake(350);
    }
  });
  listen(stage, 'wheel', e => {
    e.preventDefault();
    customCam = true;
    manualDist = clamp(manualDist * Math.exp(clamp(e.deltaY * (e.deltaMode ? 0.025 : 0.0013), -0.35, 0.35)), 14, 130);
    wake(200);
  }, { passive: false });

  // ── 工具栏事件 ─────────────────────────────────────────────────────────────
  listen(viewSelect, 'change', () => {
    const v = viewSelect.value;
    camMode = v === 'auto' || v === 'wow' ? v : Number(v);
    customCam = false;
    panned = false;
    wake(300);
  });
  listen(demoBtn, 'click', () => {
    combatAudio.unlock();
    demoMode = demoMode === 'auto' ? 'demo' : demoMode === 'demo' ? 'live' : 'auto';
    autoCamReady = false;
    syncDemoBtn();
    wake(350);
  });
  listen(immersiveBtn, 'click', () => {
    combatAudio.unlock();
    immersiveHud = !immersiveHud;
    immersiveBtn.setAttribute('aria-pressed', String(immersiveHud));
    if (immersiveHud) {
      prevCamBeforeImmersive = camMode;
      camMode = 'wow';
      customCam = false;
      panned = false;
      viewSelect.value = 'wow';
      flashToast('沉浸实战：已切换魔兽过肩视野');
    } else {
      camMode = prevCamBeforeImmersive || 'auto';
      customCam = false;
      panned = false;
      viewSelect.value = String(camMode);
      flashToast('已恢复标准教学界面');
    }
    wake(400);
  });
  listen(sfxBtn, 'click', () => {
    const nextOn = !combatAudio.enabled;
    combatAudio.setEnabled(nextOn);
    if (nextOn) combatAudio.unlock();
    sfxBtn.setAttribute('aria-pressed', String(nextOn));
    sfxBtn.textContent = nextOn ? '音效' : '静音';
    flashToast(nextOn ? '战斗音效已开启' : '战斗音效已静音');
  });
  listen(raidBtn, 'click', () => {
    showRaidFrame = !showRaidFrame;
    raidBtn.setAttribute('aria-pressed', String(showRaidFrame));
    wake(220);
  });
  listen(cardBtn, 'click', () => {
    showCard = !showCard;
    cardBtn.setAttribute('aria-pressed', String(showCard));
    wake(220);
  });
  listen(styleBtn, 'click', () => {
    const next = style === 'real3d' ? 'pixel' : 'real3d';
    setStyle(next);
    onStyle?.(next);
  });
  listen(practiceBtn, 'click', () => onOpenPractice?.());
  listen(resetBtn, 'click', () => {
    if (!lastInSandbox) {
      onResetLive?.();
      return;
    }
    camMode = 'auto';
    customCam = false;
    panned = false;
    autoCamReady = false;
    selectedTarget = { kind: 'npc', index: 0 };
    viewSelect.value = 'auto';
    wake(300);
  });
  listen(layer, 'click', e => e.stopPropagation());

  if (media) {
    for (const ev of ['play', 'pause', 'seeked', 'seeking', 'timeupdate', 'loadeddata']) {
      listen(media, ev, () => wake(ev === 'play' ? 1200 : 260));
    }
  }
  const ro = new ResizeObserver(fit);
  ro.observe(container);

  async function setStyle(nextStyle) {
    style = nextStyle === 'pixel' ? 'pixel' : 'real3d';
    if (style === 'real3d' && stageEntry && !stageEntry.skin && !stageEntry.skinFailed) {
      await ensureSkin(stageEntry);
    }
    stageEntry?.skin?.setEnabled(style === 'real3d');
    syncStyleBtn(false);
    wake(260);
  }

  // 初始化沙盘场景
  stageEntry = buildStage();
  syncDemoBtn();
  syncStyleBtn(false);
  fit();
  const skinPromise = style === 'real3d' ? ensureSkin(stageEntry) : Promise.resolve(null);
  wake(600);

  return {
    ready: skinPromise,
    sync(nextMode, nextChapter) {
      const m = nextMode ? 1 : 0;
      const ch = clamp(nextChapter ?? chapter, 0, Math.max(0, (boss.rows?.length || 1) - 1));
      if (m !== mode || ch !== chapter) {
        mode = m;
        chapter = ch;
        customCam = false;
        panned = false;
        autoCamReady = false;
      }
      wake(350);
    },
    setStyle,
    refresh() { wake(260); },
    destroy() {
      if (disposed) return;
      disposed = true;
      lifecycle.abort();
      cancelAnimationFrame(raf);
      ro.disconnect();
      setLegacyUiHidden(false);
      stageEntry?.skin?.dispose();
      stageEntry?.scene.traverse(o => {
        o.geometry?.dispose?.();
        for (const m of [o.material].flat()) {
          if (!m) continue;
          m.map?.dispose?.();
          m.dispose?.();
        }
      });
      bloomComposer.dispose();
      combatAudio.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      layer.remove();
    },
  };
}
