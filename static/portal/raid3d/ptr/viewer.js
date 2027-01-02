import * as T from '../three.module.min.js';
import { create } from './stage.js?v=6';
import { attachPtrReal3dSkin, supportsReal3d } from './ptr-skin.js?v=27';
import { createHdrBloomComposer, createAdaptiveQuality, createCombatAudioEngine } from './visual-fx.js?v=10';
import { buildBossDemoData, computeBossDemoCamera } from './demo-registry.js?v=5';
import { fitText, wrapText, fillFitText } from '../hud-text.js?v=1';
import {
  activeFocalRaiders,
  activeNoteAt,
  activeSubtitle,
  buildMechanicCard,
  buildTransitionInfo,
  computeAutoDirectorView,
  computeRaidFrameState,
  fmtClock,
  isRedundantHudNote,
  resolveBattleTime,
  resolveBossActionState,
  resolveSimChoreography,
  syntheticCastAt,
} from './director.js?v=10';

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
  exporting = false,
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
    <div class="raid3d-tools ptr-tools" role="group" aria-label="镜头与视角">
      <select aria-label="视角选择" title="切换视角或跟随队员">
        <option value="auto">智能导播</option>
        <option value="wow">魔兽过肩</option>
      </select>
      <span class="ptr-sep" aria-hidden="true"></span>
      <button type="button" data-demo aria-pressed="true" hidden title="切换先独立机制沙盘后实战印证、仅看沙盘或仅看实战">沙盘→实战</button>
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
  host.replaceChildren(root);

  const stage = root.querySelector('.raid3d-stage');
  const hud = root.querySelector('.raid3d-hud');
  const ctx = hud.getContext('2d');
  const tools = root.querySelector('.raid3d-tools');
  const viewSelect = root.querySelector('select');
  const demoBtn = root.querySelector('[data-demo]');
  const immersiveBtn = root.querySelector('[data-immersive]');
  const sfxBtn = root.querySelector('[data-sfx]');
  const raidBtn = root.querySelector('[data-raid]');
  const cardBtn = root.querySelector('[data-card]');
  const styleBtn = root.querySelector('[data-style]');
  const practiceBtn = root.querySelector('[data-practice]');
  const resetBtn = root.querySelector('[data-reset]');
  const toastEl = root.querySelector('.ptr-toast');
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
  let raidHitBoxes = [];
  let hoveredRaidId = -1;
  let lastHoverCheck = 0;

  const renderer = new T.WebGLRenderer({ canvas: stage, antialias: !mobile, powerPreference: 'high-performance' });
  const camera = new T.PerspectiveCamera(46, WIDTH / HEIGHT, 0.8, 720);
  const bloomComposer = createHdrBloomComposer(renderer);
  const adaptiveQuality = createAdaptiveQuality({ initialTier: mobile ? 0 : 2, locked: exporting });
  const combatAudio = createCombatAudioEngine({ enabled: !exporting });
  const fctPool = Array.from({ length: 14 }, () => ({
    active: false, age: 0, dur: 1.05, wx: 0, wy: 5, wz: 0, vx: 0, vy: 2.2, text: '', color: '#ffdf75', size: 17,
  }));
  let fctCursor = 0;
  let lastBossFctAt = -999;
  let bossFctLane = 0;
  function pushFct(wx, wy, wz, text, color, size = 17, driftVx = null) {
    const it = fctPool[fctCursor++ % fctPool.length];
    it.active = true; it.age = 0; it.dur = 1.05;
    it.wx = wx + (driftVx == null ? (Math.random() - 0.5) * 2.4 : (Math.random() - 0.5) * 0.7);
    it.wy = wy + (driftVx == null ? (Math.random() - 0.5) * 1.2 : (Math.random() - 0.5) * 0.45);
    it.wz = wz + (Math.random() - 0.5) * 1.4;
    it.vx = driftVx == null ? (Math.random() - 0.5) * 26 : driftVx;
    it.vy = 46 + Math.random() * 16;
    it.text = text; it.color = color; it.size = size;
  }

  const isMythicDiff = journalDifficulty === 16 || journalDifficulty === 233;
  const demoData = buildBossDemoData(boss.k, isMythicDiff);
  let demoMode = 'auto'; // 'auto' (先独立机制沙盘 → 后实战印证) | 'demo' | 'live'
  let mode = initialMode ? 1 : 0;
  let immersiveHud = false;
  let prevCamBeforeImmersive = 'auto';
  let shakeTimer = 0;
  let shakeAmp = 0;
  let showRaidFrame = true;
  let showCard = true;
  let chapter = clamp(initialChapter || 0, 0, Math.max(0, (boss.rows?.length || 1) - 1));
  if (cardBtn) cardBtn.hidden = mode === 1;
  if (demoBtn) demoBtn.hidden = !demoData || mode === 1;
  let style = initialStyle === 'pixel' ? 'pixel' : 'real3d';
  let quality = initialQuality === 'light' ? 1 : 0;
  let data = null;
  let raf = 0;
  let lastNow = performance.now();
  let lastRawMediaTime = -1;
  let lastRawMediaPerf = 0;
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
    const rw = Math.round(WIDTH * s);
    const rh = Math.round(HEIGHT * s);
    renderer.setSize(rw, rh, false);
    bloomComposer.setSize(rw, rh, 1);
    camera.aspect = WIDTH / HEIGHT;
    camera.updateProjectionMatrix();
    wake(200);
  }

  function wake(ms = 400) {
    if (disposed || signal.aborted) return;
    activeUntil = Math.max(activeUntil, performance.now() + ms);
    if (!raf) raf = requestAnimationFrame(tick);
  }

  function drawUnitBadges(st, tMs, poses, activeCast, skipFocalIds = null) {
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
      fillFitText(ctx, name, cx, cy - 2, bw - 10);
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
      if (skipFocalIds?.has(item.id)) continue;
      const p = poses[item.id];
      if (!p || p.stale || p.hp <= 0) continue;
      const scr = project(p.x, 3.2, p.z);
      if (!scr || scr.y < 64 || scr.y > 580) continue;
      if (D.isDemo && (scr.x < 306 || scr.x > WIDTH - 350)) continue;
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
      fillFitText(ctx, shortTag, cx, cy + 0.5, bw - 8);
    }
    ctx.restore();
  }

  function drawImmersiveHud(st, tMs, poses, activeIdx, activeCast, frac, bossAction, raidState) {
    const D = st.D;
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
    raidHitBoxes = [];

    const bar = (x, y, w, h, fill) => {
      ctx.fillStyle = fill;
      ctx.fillRect(x, y, w, h);
    };
    const label = (text, x, y, size, fill, align = 'left', maxWidth, weight = 600) => {
      ctx.font = `${weight} ${size}px "Microsoft YaHei", sans-serif`;
      ctx.fillStyle = fill;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      fillFitText(ctx, text, x, y, maxWidth);
    };
    const activeRow = boss.rows?.[activeIdx];
    const bossPos = poses[0];

    // 1) 左上紧凑 4×3 魔兽小队网格（仅占 196×72 px，支持单击选中与双击跟随）
    if (raidState?.members?.length) {
      const cols = 4;
      const cw = 46, ch = 18, gap = 3;
      const gx = 14, gy = 14;
      const rows = Math.ceil(raidState.members.length / cols);
      const pw = cols * cw + (cols - 1) * gap + 10;
      const ph = rows * ch + (rows - 1) * gap + 10;
      ctx.save();
      ctx.fillStyle = 'rgba(7, 13, 24, 0.78)';
      ctx.beginPath();
      ctx.roundRect(gx, gy, pw, ph, 6);
      ctx.fill();
      ctx.strokeStyle = 'rgba(180, 200, 230, 0.25)';
      ctx.lineWidth = 1;
      ctx.stroke();
      const roleColors = ['#3b82f6', '#f97316', '#818cf8', '#22c55e'];
      raidState.members.forEach((m, idx) => {
        const c = idx % cols, r = Math.floor(idx / cols);
        const bx = gx + 5 + c * (cw + gap);
        const by = gy + 5 + r * (ch + gap);
        raidHitBoxes.push({ id: m.id, x: bx, y: by, w: cw, h: ch });
        const hpFrac = clamp((m.hp ?? 100) / 100, 0, 1);
        const isSel = selectedTarget?.kind === 'raider' && selectedTarget.index === m.id;
        ctx.fillStyle = '#121826';
        ctx.fillRect(bx, by, cw, ch);
        ctx.fillStyle = m.dead ? '#3a1a22' : (roleColors[m.role] || '#64748b');
        ctx.fillRect(bx, by, cw * hpFrac, ch);
        if (isSel || hoveredRaidId === m.id) {
          ctx.strokeStyle = isSel ? '#ffdf85' : '#ffffffaa';
          ctx.lineWidth = 1.4;
          ctx.strokeRect(bx + 0.5, by + 0.5, cw - 1, ch - 1);
        }
        label(`${['坦', '近', '远', '治'][m.role] || ''}${String(m.id).padStart(2, '0')}`, bx + 4, by + ch * 0.5, 10, '#ffffff', 'left', cw - 6, 700);
      });
      ctx.restore();
    }

    // 2) 左中精简 DBM 即将到来技能倒计时条（最多 3 条，过滤纯数字 ID）
    const upcoming = [];
    for (const c of D.casts || []) {
      if (c[0] > tMs && c[0] - tMs <= 28000 && c[5] !== '点名') {
        const rawName = (typeof c[2] === 'string' && c[2] && isNaN(Number(c[2])))
          ? c[2]
          : (typeof c[3] === 'string' && c[3] && isNaN(Number(c[3])))
            ? c[3]
            : (typeof c[5] === 'string' && c[5] && isNaN(Number(c[5])))
              ? c[5]
              : '';
        if (!rawName || upcoming.some(u => u.name === rawName)) continue;
        upcoming.push({ name: rawName, leftSec: (c[0] - tMs) / 1000, total: 28, color: '#a87bff' });
        if (upcoming.length >= 3) break;
      }
    }
    if (upcoming.length) {
      ctx.save();
      let uy = 98;
      for (const item of upcoming) {
        const uw = 204, uh = 22;
        const pct = clamp(1 - item.leftSec / item.total, 0.08, 1);
        ctx.fillStyle = 'rgba(10, 14, 24, 0.80)';
        ctx.beginPath();
        ctx.roundRect(14, uy, uw, uh, 4);
        ctx.fill();
        ctx.fillStyle = item.leftSec < 5 ? 'rgba(232, 76, 61, 0.55)' : 'rgba(130, 92, 232, 0.48)';
        ctx.beginPath();
        ctx.roundRect(15, uy + 1, (uw - 2) * pct, uh - 2, 3);
        ctx.fill();
        ctx.strokeStyle = item.leftSec < 5 ? '#ff7c66' : 'rgba(184, 150, 255, 0.55)';
        ctx.lineWidth = 1;
        ctx.stroke();
        label(item.name, 22, uy + uh * 0.5, 11.5, '#f6f9ff', 'left', uw - 56, 600);
        label(item.leftSec.toFixed(1) + 's', 14 + uw - 8, uy + uh * 0.5, 11.5, '#ffe09c', 'right', 42, 700);
        uy += uh + 5;
      }
      ctx.restore();
    }

    // 3) 顶部居中魔兽 Raid Warning 悬浮预警文字（无厚重黑栏，直接透出宇宙星空）
    const warnTitle = bossAction?.overheadCast?.name || activeCast?.name || activeRow?.skill || D.name || boss.label;
    const warnSub = activeRow?.tip || activeRow?.acts?.[0] || '';
    ctx.save();
    ctx.shadowColor = 'rgba(0, 0, 0, 0.92)';
    ctx.shadowBlur = 10;
    label(warnTitle, WIDTH * 0.5, 34, 26, bossAction?.overheadCast ? '#ffae66' : '#ffe29c', 'center', 680, 700);
    if (warnSub) {
      label(warnSub, WIDTH * 0.5, 62, 14, '#eef4ff', 'center', 680, 600);
    }
    ctx.restore();

    // 4) 左下角玩家（主坦）魔兽经典圆框血条
    const tankIdx = D.roles.findIndex((r, i) => i > 0 && r === 0 && poses[i] && !poses[i].stale);
    const povIdx = typeof camMode === 'number' ? camMode : (tankIdx > 0 ? tankIdx : 1);
    const povPose = poses[povIdx];
    const povHp = clamp(povPose?.hp ?? 100, 0, 100);
    {
      const fx = 22, fy = 568, fw = 248, fh = 62;
      ctx.save();
      ctx.fillStyle = 'rgba(8, 13, 24, 0.86)';
      ctx.beginPath();
      ctx.roundRect(fx + 28, fy + 6, fw - 28, fh - 12, 8);
      ctx.fill();
      ctx.strokeStyle = 'rgba(228, 186, 104, 0.72)';
      ctx.lineWidth = 1.4;
      ctx.stroke();

      // 姓名 + 血条 + 能量条
      label(`${JOBS[D.roles[povIdx]] || '队员'} · ${povIdx}号`, fx + 68, fy + 19, 12.5, '#ffe8b2', 'left', 120, 700);
      label(`${povHp.toFixed(0)}%`, fx + fw - 10, fy + 19, 12, '#e2f8ec', 'right', 48, 700);
      bar(fx + 66, fy + 30, fw - 76, 12, '#1f2b24');
      bar(fx + 66, fy + 30, (fw - 76) * (povHp / 100), 12, '#22c55e');
      bar(fx + 66, fy + 45, fw - 76, 6, '#172538');
      bar(fx + 66, fy + 45, (fw - 76) * (0.45 + 0.35 * Math.sin(tMs * 0.002)), 6, '#38bdf8');

      // 圆形职业徽章框
      ctx.beginPath();
      ctx.arc(fx + 32, fy + fh * 0.5, 27, 0, Math.PI * 2);
      ctx.fillStyle = '#15253f';
      ctx.fill();
      ctx.lineWidth = 2.6;
      ctx.strokeStyle = '#e5b85c';
      ctx.stroke();
      label(['坦', '近', '远', '治'][D.roles[povIdx]] || '战', fx + 32, fy + fh * 0.5 + 1, 20, '#8fe8ff', 'center', 40, 700);
      ctx.restore();
    }

    // 5) 右下角首领魔兽金龙目标框 + 集成施法火花条
    {
      const fx = WIDTH - 270, fy = 568, fw = 248, fh = 62;
      const bossHp = clamp(bossPos?.hp ?? 100, 0, 100);
      const bossEnergy = clamp(Math.round((tMs * 0.012) % 100), 0, 100);
      ctx.save();
      ctx.fillStyle = 'rgba(12, 10, 22, 0.88)';
      ctx.beginPath();
      ctx.roundRect(fx, fy + 6, fw - 28, fh - 12, 8);
      ctx.fill();
      ctx.strokeStyle = 'rgba(240, 186, 86, 0.82)';
      ctx.lineWidth = 1.5;
      ctx.stroke();

      label(D.name || boss.label, fx + 12, fy + 19, 13, '#ffdf95', 'left', 136, 700);
      label(`${bossHp.toFixed(1)}%`, fx + fw - 66, fy + 19, 12, '#ffe4da', 'right', 52, 700);
      bar(fx + 10, fy + 30, fw - 76, 12, '#3a161c');
      bar(fx + 10, fy + 30, (fw - 76) * (bossHp / 100), 12, '#dc4c3e');
      bar(fx + 10, fy + 45, fw - 76, 6, '#231636');
      bar(fx + 10, fy + 45, (fw - 76) * (bossEnergy / 100), 6, '#a855f7');

      // 首领金龙徽章圆框
      ctx.beginPath();
      ctx.arc(fx + fw - 32, fy + fh * 0.5, 27, 0, Math.PI * 2);
      ctx.fillStyle = '#251436';
      ctx.fill();
      ctx.lineWidth = 2.8;
      ctx.strokeStyle = '#f5c45e';
      ctx.stroke();
      label('☠', fx + fw - 32, fy + fh * 0.5 + 1, 22, '#ffd88a', 'center', 40, 700);

      // 集成施法条 + 火花
      const oh = bossAction?.overheadCast;
      if (oh) {
        const cy = fy + 64, ch = 22, cw = fw - 28;
        const pct = clamp(oh.pct, 0, 1);
        ctx.fillStyle = 'rgba(16, 11, 8, 0.92)';
        ctx.beginPath();
        ctx.roundRect(fx, cy, cw, ch, 5);
        ctx.fill();
        ctx.fillStyle = oh.accent || '#f59e0b';
        ctx.beginPath();
        ctx.roundRect(fx + 1.5, cy + 1.5, Math.max(4, (cw - 3) * pct), ch - 3, 4);
        ctx.fill();
        // 读条前沿火花
        const sparkX = fx + 1.5 + (cw - 3) * pct;
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(sparkX - 1.5, cy + 1, 3, ch - 2);
        ctx.strokeStyle = '#ffd278';
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.roundRect(fx, cy, cw, ch, 5);
        ctx.stroke();
        label(oh.name, fx + 8, cy + ch * 0.5, 11.5, '#ffffff', 'left', cw - 52, 700);
        label(oh.left, fx + cw - 7, cy + ch * 0.5, 11.5, '#fff4cc', 'right', 42, 700);
      }
      ctx.restore();
    }

    // 6) 右上角魔兽圆形小地图（实时绘制场地轮廓、镜头视锥、首领红钻与全团站位）
    {
      const mx = WIDTH - 76, my = 72, mr = 52;
      const mapRadius = Math.max(28, D.map?.radius || 52);
      const scale = (mr - 7) / mapRadius;
      ctx.save();
      // 深色底盘 + 裁剪圆
      ctx.beginPath();
      ctx.arc(mx, my, mr, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(7, 11, 22, 0.86)';
      ctx.fill();
      ctx.save();
      ctx.clip();

      // 场地边界多边形
      const poly = D.map?.area;
      if (Array.isArray(poly) && poly.length >= 3) {
        ctx.beginPath();
        poly.forEach(([px, pz], idx) => {
          const sx = mx + px * scale, sy = my + pz * scale;
          if (idx === 0) ctx.moveTo(sx, sy);
          else ctx.lineTo(sx, sy);
        });
        ctx.closePath();
        ctx.fillStyle = 'rgba(84, 72, 128, 0.34)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(232, 196, 118, 0.65)';
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      // 镜头朝向视锥扇面
      ctx.beginPath();
      const fovAngle = Math.atan2(lastTarget.z - camera.position.z, lastTarget.x - camera.position.x);
      ctx.moveTo(mx, my);
      ctx.arc(mx, my, mr - 4, fovAngle - 0.38, fovAngle + 0.38);
      ctx.closePath();
      ctx.fillStyle = 'rgba(135, 234, 207, 0.10)';
      ctx.fill();

      // 团员实时点位
      const dotColors = ['#3b82f6', '#f97316', '#a78bfa', '#22c55e'];
      for (let i = 1; i < poses.length; i++) {
        const p = poses[i];
        if (!p || p.stale || p.hp <= 0) continue;
        ctx.fillStyle = dotColors[D.roles[i]] || '#94a3b8';
        ctx.beginPath();
        ctx.arc(mx + p.x * scale, my + p.z * scale, 2.5, 0, Math.PI * 2);
        ctx.fill();
      }
      // 首领猩红菱形标
      if (bossPos && !bossPos.stale) {
        const bx = mx + bossPos.x * scale, by = my + bossPos.z * scale;
        ctx.fillStyle = '#ff4d4f';
        ctx.beginPath();
        ctx.moveTo(bx, by - 4.5); ctx.lineTo(bx + 4.5, by);
        ctx.lineTo(bx, by + 4.5); ctx.lineTo(bx - 4.5, by);
        ctx.closePath();
        ctx.fill();
        ctx.strokeStyle = '#ffd88a';
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      ctx.restore();

      // 金色表盘外环 + 底部战斗时钟胶囊
      ctx.beginPath();
      ctx.arc(mx, my, mr, 0, Math.PI * 2);
      ctx.strokeStyle = '#d9ae5a';
      ctx.lineWidth = 2.4;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(mx, my, mr - 3, 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(255, 230, 165, 0.25)';
      ctx.lineWidth = 1;
      ctx.stroke();

      const clkText = fmtClock(tMs);
      ctx.fillStyle = 'rgba(8, 12, 22, 0.90)';
      ctx.beginPath();
      ctx.roundRect(mx - 30, my + mr - 8, 60, 19, 9);
      ctx.fill();
      ctx.strokeStyle = 'rgba(217, 174, 90, 0.75)';
      ctx.lineWidth = 1;
      ctx.stroke();
      label(clkText, mx, my + mr + 1.5, 11, '#ffe4a8', 'center', 54, 700);
      ctx.restore();
    }

    // 7) 实时浮动战斗飘字（伤害暴击 / 坦克承伤 / 治疗回血，严格限额 14 条）
    {
      ctx.save();
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.lineJoin = 'round';
      for (const it of fctPool) {
        if (!it.active) continue;
        projVec.set(it.wx, it.wy, it.wz).project(camera);
        if (projVec.z < -1 || projVec.z > 1) continue;
        const p = clamp(it.age / it.dur, 0, 1);
        const sx = (1 + projVec.x) * WIDTH * 0.5 + it.vx * p;
        const sy = (1 - projVec.y) * HEIGHT * 0.5 - it.vy * p + 18 * p * p;
        const pop = p < 0.14 ? 0.72 + (p / 0.14) * 0.44 : 1.16 - 0.16 * p;
        const alpha = p > 0.65 ? 1 - (p - 0.65) / 0.35 : 1;
        ctx.globalAlpha = clamp(alpha, 0, 1);
        ctx.font = `700 ${Math.round(it.size * pop)}px "Microsoft YaHei", sans-serif`;
        ctx.lineWidth = 3.2;
        ctx.strokeStyle = 'rgba(6, 9, 18, 0.88)';
        ctx.strokeText(it.text, sx, sy);
        ctx.fillStyle = it.color;
        ctx.fillText(it.text, sx, sy);
      }
      ctx.restore();
    }

    // 8) 底部居中精简字幕条（仅教学模式有旁白时显示，不挡两侧圆框）
    if (mode === 0 && activeRow) {
      const sub = activeSubtitle(activeRow, frac);
      if (sub?.text) {
        ctx.save();
        ctx.font = '600 17px "Microsoft YaHei", sans-serif';
        const maxTextW = 640;
        const lines = wrapText(ctx, sub.text, maxTextW, 2);
        const widest = Math.max(...lines.map(ln => ctx.measureText(ln).width));
        const bw = Math.min(680, widest + 34);
        const bh = lines.length > 1 ? 50 : 38;
        const bx = (WIDTH - bw) * 0.5;
        const by = HEIGHT - bh - 16;
        ctx.fillStyle = 'rgba(7, 15, 28, 0.84)';
        ctx.beginPath();
        ctx.roundRect(bx, by, bw, bh, 8);
        ctx.fill();
        ctx.strokeStyle = 'rgba(231, 181, 90, 0.42)';
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = '#ffffff';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const lh = 21;
        const sy = by + bh * 0.5 - ((lines.length - 1) * lh) * 0.5;
        lines.forEach((ln, i) => ctx.fillText(ln, WIDTH * 0.5, sy + i * lh));
        ctx.restore();
      }
    }
  }

  function drawHud(st, tMs, poses, G, activeIdx, activeCast, frac, mediaTime, resolved, bossAction, raidState) {
    if (immersiveHud) {
      drawImmersiveHud(st, tMs, poses, activeIdx, activeCast, frac, bossAction, raidState);
      return;
    }
    const D = st.D;
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
    try {
      st.art.eggChart?.(ctx, WIDTH, HEIGHT, poses, G, camera);
    } catch {}

    const isDemoStage = st.kind === '演示';
    const slotLabels = (isDemoStage && D.demoMeta?.slots?.[resolved?.demoSlot]?.labels3d) || [];
    const demoLabeledUids = isDemoStage ? new Set(
      slotLabels.filter(it => it.uid != null && tMs >= it.a && tMs <= it.b).map(it => it.uid)
    ) : null;

    drawUnitBadges(st, tMs, poses, activeCast, demoLabeledUids);

    const projectWorld = (x, y, z) => {
      projVec.set(x, y, z).project(camera);
      if (projVec.z < -1 || projVec.z > 1) return null;
      return {
        x: (1 + projVec.x) * WIDTH * 0.5,
        y: (1 - projVec.y) * HEIGHT * 0.5,
      };
    };

    const bar = (x, y, w, h, fill) => {
      ctx.fillStyle = fill;
      ctx.fillRect(x, y, w, h);
    };
    const label = (text, x, y, size, fill, align = 'left', maxWidth) => {
      ctx.font = `600 ${size}px "Microsoft YaHei", sans-serif`;
      ctx.fillStyle = fill;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      fillFitText(ctx, text, x, y, maxWidth);
    };

    const activeRow = boss.rows?.[activeIdx];
    const isSim = st.kind === '推演';

    // 先计算首领头顶姓名板与施法条矩形，确保 3D 场内标签自动避让，杜绝重叠。
    const bossPos = poses[0];
    let bossPlate = null;
    if (bossPos && !bossPos.stale) {
      const headScr = projectWorld(bossPos.x, 12.2, bossPos.z);
      if (headScr) {
        const pw = 196;
        let px = clamp(headScr.x - pw * 0.5, 310, WIDTH - 348 - pw);
        let py = clamp(headScr.y - 34, 104, 500);
        if (px < 474 && py < 116) py = 116;
        const oh = bossAction?.overheadCast;
        bossPlate = { x: px, y: py, w: pw, h: oh ? 48 : 24, oh };
      }
    }

    // 独立机制沙盘专属 3D 场内角色/分身/安全半场标注（按实测字宽撑开并自动避让首领血条/施法条）
    if (isDemoStage && slotLabels.length) {
      ctx.save();
      const placed = [];
      if (bossPlate) placed.push({ x: bossPlate.x - 4, y: bossPlate.y - 4, w: bossPlate.w + 8, h: bossPlate.h + 8 });
      for (const item of slotLabels) {
        if (tMs < item.a || tMs > item.b) continue;
        let wx = 0, wz = 0, wy = 4.4;
        if (item.uid != null) {
          const up = poses[item.uid];
          if (!up || up.stale) continue;
          wx = up.x; wz = up.z; wy = item.uid === 0 ? 11.2 : 4.2;
        } else if (item.pos) {
          wx = item.pos.x; wz = item.pos.z; wy = item.text.includes('分身') ? 9.8 : 2.6;
        } else continue;
        const scr = projectWorld(wx, wy, wz);
        if (!scr) continue;
        ctx.font = '700 12px "Microsoft YaHei", sans-serif';
        const maxTagW = 240;
        const tagTxt = fitText(ctx, item.text, maxTagW - 18);
        const tw = Math.min(maxTagW, ctx.measureText(tagTxt).width + 18);
        let bx = clamp(scr.x - tw * 0.5, 306, WIDTH - 344 - tw);
        let by = clamp(scr.y - 11, 114, 558);
        for (let attempt = 0; attempt < 4; attempt++) {
          const hit = placed.find(r => bx < r.x + r.w && bx + tw > r.x && by < r.y + r.h && by + 22 > r.y);
          if (!hit) break;
          const above = hit.y - 26;
          const below = hit.y + hit.h + 4;
          if (below + 22 <= 564) by = below;
          else if (above >= 114) by = above;
          else bx = clamp(hit.x - tw - 6 >= 306 ? hit.x - tw - 6 : hit.x + hit.w + 6, 306, WIDTH - 344 - tw);
        }
        placed.push({ x: bx, y: by, w: tw, h: 24 });
        ctx.fillStyle = '#09111ee8';
        ctx.beginPath();
        ctx.roundRect(bx, by, tw, 22, 6);
        ctx.fill();
        ctx.strokeStyle = item.color || '#6df2de';
        ctx.lineWidth = 1.3;
        ctx.stroke();
        label(tagTxt, bx + tw * 0.5, by + 11, 12, '#ffffff', 'center');
      }
      ctx.restore();
    }

    // 首领头顶魔兽姓名板 + 实时技能读条（直观区分「首领正在读技能」与阶段进度，绝不与阶段倒计时混淆）
    if (bossPlate) {
      const { x: px, y: py, w: pw, oh } = bossPlate;
      const bossHp = clamp(bossPos.hp ?? 100, 0, 100);
      ctx.save();
      ctx.fillStyle = '#09101be8';
      ctx.beginPath();
      ctx.roundRect(px, py, pw, 22, 4);
      ctx.fill();
      ctx.strokeStyle = 'rgba(255, 166, 128, 0.55)';
      ctx.lineWidth = 1;
      ctx.stroke();
      bar(px + 2, py + 15, pw - 4, 5, '#3b181f');
      bar(px + 2, py + 15, (pw - 4) * (bossHp / 100), 5, '#e84c3d');
      label(D.name || boss.label, px + 6, py + 8.5, 11.5, '#ffdf9e', 'left', pw - 52);
      if (!isSim) label(bossHp.toFixed(0) + '%', px + pw - 6, py + 8.5, 11, '#ffe4d6', 'right');

      if (oh) {
        const cy = py + 25;
        const ch = 20;
        ctx.fillStyle = '#120d08f2';
        ctx.beginPath();
        ctx.roundRect(px, cy, pw, ch, 4);
        ctx.fill();
        ctx.fillStyle = oh.accent + '44';
        ctx.beginPath();
        ctx.roundRect(px + 1, cy + 1, Math.max(2, (pw - 2) * clamp(oh.pct, 0, 1)), ch - 2, 3);
        ctx.fill();
        bar(px + 1, cy + ch - 3, Math.max(2, (pw - 2) * clamp(oh.pct, 0, 1)), 2.5, oh.accent);
        ctx.strokeStyle = oh.accent;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.roundRect(px, cy, pw, ch, 4);
        ctx.stroke();
        label(`施法 · ${oh.name}`, px + 6, cy + 9.5, 11.5, '#fff6df', 'left', pw - 46);
        label(oh.left, px + pw - 5, cy + 9.5, 11, '#ffd98e', 'right');
      }
      ctx.restore();
    }

    // 2903 专属 3D 场内标识：10码深渊领域范围文字 + 内场深渊牢笼标识（相机无关锚点）
    const realm = raidState?.realm;
    if (realm?.castingDomain && realm.castingTankId > 0) {
      const tp = poses[realm.castingTankId];
      if (tp && !tp.stale) {
        const scr = projectWorld(tp.x, 4.6, tp.z);
        if (scr) {
          ctx.save();
          const txt = realm.abortingDomain ? '深渊领域 · 30% 血量即将中止' : '深渊领域 · 10码分摊进笼';
          ctx.font = '700 13px "Microsoft YaHei", sans-serif';
          const tw = ctx.measureText(txt).width + 22;
          const bx = clamp(scr.x - tw * 0.5, 306, WIDTH - 344 - tw);
          const by = clamp(scr.y - 14, 72, 550);
          ctx.fillStyle = realm.abortingDomain ? '#2e1d08eb' : '#23103beb';
          ctx.beginPath();
          ctx.roundRect(bx, by, tw, 24, 6);
          ctx.fill();
          ctx.strokeStyle = realm.abortingDomain ? '#fbbf24' : '#c084fc';
          ctx.lineWidth = 1.4;
          ctx.stroke();
          label(txt, bx + tw * 0.5, by + 12, 13, realm.abortingDomain ? '#fef08a' : '#f3e8ff', 'center');
          ctx.restore();
        }
      }
    } else if (realm?.cageActive && realm.cageCenter) {
      const scr = projectWorld(realm.cageCenter.x, 16.2, realm.cageCenter.z);
      if (scr) {
        ctx.save();
        const txt = `内场 · 深渊牢笼 (${realm.innerIds.size}人)`;
        ctx.font = '700 12.5px "Microsoft YaHei", sans-serif';
        const tw = ctx.measureText(txt).width + 20;
        const bx = clamp(scr.x - tw * 0.5, 306, WIDTH - 344 - tw);
        const by = clamp(scr.y - 12, 112, 540);
        ctx.fillStyle = '#1f0d36e0';
        ctx.beginPath();
        ctx.roundRect(bx, by, tw, 22, 6);
        ctx.fill();
        ctx.strokeStyle = '#a855f7cc';
        ctx.lineWidth = 1.2;
        ctx.stroke();
        label(txt, bx + tw * 0.5, by + 11, 12, '#e9d5ff', 'center');
        ctx.restore();
      }
    }

    // 顶部信息栏（清晰标明「独立机制沙盘演示」vs「实战录像印证」）
    bar(0, 0, WIDTH, 56, '#07111edd');
    const viewLabel = panned
      ? '自由平移'
      : camMode === 'auto'
        ? (customCam ? '自由环视' : '智能导播')
        : camMode === 'wow'
          ? '魔兽过肩'
          : `${JOBS[D.roles[camMode]] || '队员'} · ${camMode} 号`;
    const stageTag = resolved?.stageTag || (isDemoStage ? '独立机制沙盘' : isSim ? '手册推演' : '实战日志');
    const loopSuffix = (!isDemoStage && mode === 0 && (resolved?.loopCount || 1) > 1)
      ? ` · 循环 ${resolved.loopIndex}/${resolved.loopCount} (${resolved.playRate.toFixed(2)}×)`
      : '';
    const topLeftColor = isDemoStage ? '#5ef9d8' : (stageTag === '实战录像印证' ? '#ffd98e' : (isSim ? '#6df2de' : '#87eacf'));
    label(`${viewLabel} · ${stageTag}${loopSuffix}`, 22, 28, 16.5, topLeftColor, 'left', 430);

    label(D.name || boss.label, 640, isSim ? 20 : 21, 22, '#ffdc95', 'center');
    if (isSim) {
      label('手册机制推演 · 站位与技能示意', 640, 42, 13, '#8be8dc', 'center');
    } else {
      const hp = clamp(bossPos?.hp ?? 100, 0, 100);
      bar(488, 40, 304, 6, '#49272d');
      bar(488, 40, 3.04 * hp, 6, '#fc785d');
      label(hp.toFixed(1) + '%', 804, 29, 17, '#ffe9da');
    }

    const totalChapters = boss.rows?.length || 0;
    const rightText = isDemoStage
      ? `${activeRow?.phase || activeRow?.skill || ''} · 沙盘 ${Math.round((resolved?.demoFrac || 0) * 100)}%`
      : isSim
        ? `${activeRow?.phase || activeRow?.skill || ''} · 第 ${activeIdx + 1}/${totalChapters} 节`
        : `${activeRow?.phase || activeRow?.skill || ''} · ${fmtClock(tMs)}`;
    label(rightText, 1256, 28, 16.5, '#f9dc95', 'right', 390);

    // 章节大跳、阶段切换，或「独立机制沙盘 → 实战录像印证」切场横幅
    let topBannerShown = false;
    if (mode === 0 && activeRow) {
      if (resolved?.liveJustEntered) {
        topBannerShown = true;
        const pillText = '切换实战印证  ·  以下对照真实击杀战斗日志';
        ctx.save();
        ctx.font = '600 14px "Microsoft YaHei", sans-serif';
        const tw = Math.min(440, ctx.measureText(pillText).width + 30);
        const tx = clamp(695 - tw * 0.5, 476, WIDTH - 348 - tw);
        ctx.fillStyle = '#241808ee';
        ctx.beginPath();
        ctx.roundRect(tx, 68, tw, 30, 15);
        ctx.fill();
        ctx.strokeStyle = '#ffcf6b';
        ctx.lineWidth = 1.4;
        ctx.stroke();
        label(pillText, tx + tw * 0.5, 83, 13.5, '#fff4d2', 'center', tw - 20);
        ctx.restore();
      } else {
        const trans = buildTransitionInfo(data, boss, activeIdx);
        const elapsed = Math.max(0, mediaTime - activeRow.a);
        if (trans && elapsed < 2.4) {
          topBannerShown = true;
          const alpha = clamp(Math.min(elapsed / 0.18, (2.4 - elapsed) / 0.45), 0, 1);
          ctx.save();
          ctx.globalAlpha = alpha;
          ctx.font = '600 14.5px "Microsoft YaHei", sans-serif';
          const pillText = `${trans.badge}  ${trans.text}`;
          const tw = Math.min(440, ctx.measureText(pillText).width + 30);
          const tx = clamp(695 - tw * 0.5, 476, WIDTH - 348 - tw);
          ctx.fillStyle = '#0a1626eb';
          ctx.beginPath();
          ctx.roundRect(tx, 68, tw, 30, 15);
          ctx.fill();
          ctx.strokeStyle = trans.accent;
          ctx.lineWidth = 1.4;
          ctx.stroke();
          label(pillText, tx + tw * 0.5, 83, 14, '#fff5e0', 'center', tw - 20);
          ctx.restore();
        }
      }
    }

    // 2903 内外场状态顶栏提示（放在工具栏与右侧机制卡之间的开放区，零重叠）
    if (!topBannerShown && realm?.cageActive) {
      const innerN = realm.innerIds.size;
      const outerN = Math.max(0, (raidState?.total || 0) - innerN);
      const pillText = `深渊牢笼 · 内场 ${innerN} 人（接拳） | 外场 ${outerN} 人（待命/撞球）`;
      ctx.save();
      ctx.font = '600 13px "Microsoft YaHei", sans-serif';
      const tw = Math.min(440, ctx.measureText(pillText).width + 26);
      const tx = clamp(695 - tw * 0.5, 476, WIDTH - 348 - tw);
      ctx.fillStyle = '#180d2ae6';
      ctx.beginPath();
      ctx.roundRect(tx, 68, tw, 28, 14);
      ctx.fill();
      ctx.strokeStyle = '#c084fcaa';
      ctx.lineWidth = 1.2;
      ctx.stroke();
      label(pillText, tx + tw * 0.5, 82, 13, '#f3e8ff', 'center', tw - 18);
      ctx.restore();
    }

    // 左侧：魔兽世界原生风格团队框体（支持单击选目标、双击跟随队员视角）
    raidHitBoxes = [];
    let leftStackY = 116;
    if (showRaidFrame && raidState && raidState.total > 0) {
      const rx = 18;
      const ry = leftStackY;
      const cols = raidState.total <= 10 ? 2 : 3;
      const cellW = cols === 2 ? 124 : 84;
      const cellH = 33;
      const gap = 4;
      const pad = 8;
      const rw = pad * 2 + cols * cellW + (cols - 1) * gap;
      const ROLE_FILL = ['#3275b8', '#c96f28', '#6874d6', '#289965'];
      const ROLE_SHORT = ['坦', '近', '远', '治'];

      let totalH = pad;
      for (const grp of raidState.groups) {
        const rowsCnt = Math.max(1, Math.ceil(grp.members.length / cols));
        totalH += 20 + rowsCnt * cellH + Math.max(0, rowsCnt - 1) * gap + 7;
      }
      if (raidState.legend.length) totalH += 20;
      totalH += 4;

      ctx.save();
      // 暴雪团队框体外框（深灰金属边框）
      ctx.fillStyle = '#090e17e8';
      ctx.beginPath();
      ctx.roundRect(rx, ry, rw, totalH, 8);
      ctx.fill();
      ctx.strokeStyle = 'rgba(130, 158, 194, 0.36)';
      ctx.lineWidth = 1.2;
      ctx.stroke();

      let gy = ry + pad;
      for (const grp of raidState.groups) {
        // 分组标题条（2903 内场/外场用醒目紫/蓝横条区分）
        bar(rx + pad, gy + 2, 3, 13, grp.accent);
        label(grp.label, rx + pad + 8, gy + 8.5, 11.5, grp.accent, 'left', rw - pad * 2 - 10);
        gy += 20;

        for (let idx = 0; idx < grp.members.length; idx++) {
          const m = grp.members[idx];
          const col = idx % cols;
          const row = Math.floor(idx / cols);
          const cx = rx + pad + col * (cellW + gap);
          const cy = gy + row * (cellH + gap);
          raidHitBoxes.push({ id: m.id, x: cx, y: cy, w: cellW, h: cellH });
          const isSelectedCell = selectedTarget?.kind === 'raider' && selectedTarget.index === m.id;
          const isHoveredCell = hoveredRaidId === m.id;

          // 单元格暗底（掉血空槽）
          ctx.fillStyle = m.dead ? '#1d1f26' : '#161b24';
          ctx.fillRect(cx, cy, cellW, cellH);

          // 血量填充条 + 顶部微高光（魔兽原生 Raid Frame 质感）
          if (!m.dead && m.hp > 0) {
            const fw = Math.max(2, (cellW - 2) * (m.hp / 100));
            ctx.fillStyle = ROLE_FILL[m.role] || '#4a7ec4';
            ctx.fillRect(cx + 1, cy + 1, fw, cellH - 2);
            ctx.fillStyle = 'rgba(255,255,255,0.13)';
            ctx.fillRect(cx + 1, cy + 1, fw, 6);
          }

          // 受到伤害时红框闪烁，选中/悬停队员显示金色高亮外框
          if (isSelectedCell || isHoveredCell) {
            ctx.strokeStyle = isSelectedCell ? '#ffd978' : 'rgba(147, 197, 253, 0.85)';
            ctx.lineWidth = isSelectedCell ? 2.0 : 1.4;
            ctx.strokeRect(cx + 0.5, cy + 0.5, cellW - 1, cellH - 1);
          } else if (m.hitIntensity > 0.02) {
            ctx.fillStyle = `rgba(255, 55, 45, ${(m.hitIntensity * 0.28).toFixed(3)})`;
            ctx.fillRect(cx + 1, cy + 1, cellW - 2, cellH - 2);
            ctx.strokeStyle = `rgba(255, 68, 58, ${(0.45 + m.hitIntensity * 0.55).toFixed(3)})`;
            ctx.lineWidth = 1.6;
            ctx.strokeRect(cx + 0.5, cy + 0.5, cellW - 1, cellH - 1);
          } else {
            ctx.strokeStyle = m.inCage ? 'rgba(192, 132, 252, 0.55)' : 'rgba(10, 14, 22, 0.92)';
            ctx.lineWidth = 1;
            ctx.strokeRect(cx + 0.5, cy + 0.5, cellW - 1, cellH - 1);
          }

          // 左上：职责 + 编号（带阴影保证清晰）
          const nameTxt = `${ROLE_SHORT[m.role] || '队'}${String(m.id).padStart(2, '0')}`;
          label(nameTxt, cx + 4, cy + 9.5, 11, m.dead ? '#7c8594' : '#ffffff', 'left', cellW - 8);

          // 左下：血量百分比或死亡状态
          const hpTxt = m.dead ? '死亡' : `${Math.round(m.hp)}%`;
          label(hpTxt, cx + 4, cy + 24.5, 10.5, m.dead ? '#f87171' : (m.hp < 45 ? '#fde047' : '#e2eef8'), 'left');

          // 右下：魔兽方形 Buff/Debuff 图标（最多 2 个，带剩余秒数）
          const showAuras = m.auras.slice(0, cols === 2 ? 3 : 2);
          for (let ai = 0; ai < showAuras.length; ai++) {
            const au = showAuras[ai];
            const isz = 15;
            const ix = cx + cellW - 3 - (ai + 1) * (isz + 2) + 2;
            const iy = cy + cellH - isz - 3;
            ctx.fillStyle = '#090c14f0';
            ctx.fillRect(ix, iy, isz, isz);
            ctx.fillStyle = au.color + '40';
            ctx.fillRect(ix + 1, iy + 1, isz - 2, isz - 2);
            ctx.strokeStyle = au.color;
            ctx.lineWidth = 1.2;
            ctx.strokeRect(ix + 0.5, iy + 0.5, isz - 1, isz - 1);
            label(au.short, ix + isz * 0.5, iy + isz * 0.5 + 0.5, 9.5, '#ffffff', 'center');
            // 极短剩余秒数标注在图标上方（深底白字高对比度）
            if (au.leftSec > 0 && au.leftSec < 95) {
              const secStr = au.leftSec < 10 ? au.leftSec.toFixed(0) : Math.ceil(au.leftSec).toString();
              ctx.fillStyle = '#080c14d9';
              ctx.fillRect(ix, iy - 10, isz, 9.5);
              label(secStr, ix + isz * 0.5, iy - 5, 8.5, '#ffffff', 'center');
            }
          }
        }
        const rowsCnt = Math.max(1, Math.ceil(grp.members.length / cols));
        gy += rowsCnt * cellH + Math.max(0, rowsCnt - 1) * gap + 7;
      }

      // 底部紧凑图例（说明当前出现的 Debuff/Buff 图标含义）
      if (raidState.legend.length) {
        const legStr = raidState.legend.map(l => `[${l.short}]${l.name}`).join('  ');
        label(legStr, rx + pad, gy + 7, 10.5, '#b6cce2', 'left', rw - pad * 2);
      }
      ctx.restore();
      leftStackY = ry + totalH + 8;
    }

    // 右上目标框（仅选中非主首领或小怪/团员时展示魔兽目标卡片）
    let rightStackY = 68;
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
      ctx.save();
      ctx.fillStyle = '#091422eb';
      ctx.beginPath();
      ctx.roundRect(938, 66, 324, 38, 8);
      ctx.fill();
      ctx.strokeStyle = tColor + '88';
      ctx.lineWidth = 1.2;
      ctx.stroke();
      bar(938, 72, 4, 26, tColor);
      label(tName, 952, 79, 14, '#eef7ff', 'left', 220);
      label(tHp.toFixed(0) + '%', 1250, 79, 13.5, '#cde2f2', 'right');
      bar(952, 93, 298, 5, '#2b3342');
      bar(952, 93, 2.98 * tHp, 5, tColor);
      ctx.restore();
      rightStackY = 110;
    }

    // 右侧机制说明小卡（教学模式下展示「① 机制是什么 / ② 为什么关键 / ③ 如何应对」，与左侧团队框体左右对称不遮挡中心场地）
    const wrapHudLines = (text, maxWidth, maxLines = 4) => wrapText(ctx, text, maxWidth, maxLines);

    const mechCard = mode === 0 && showCard ? buildMechanicCard(activeRow, frac) : null;
    if (mechCard && mechCard.steps.length) {
      const cw = 324;
      const cx = WIDTH - cw - 18;
      const cy = rightStackY;
      const padX = 12;
      const innerW = cw - padX * 2 - 14;
      const bodyFont = '500 12.5px "Microsoft YaHei", sans-serif';
      const lineH = 17.5;
      const headerH = mechCard.phase ? 44 : 28;

      ctx.save();
      ctx.font = bodyFont;
      const measured = mechCard.steps.map(step => {
        const maxLines = mechCard.hasLogic ? 4 : (step.key === 'what' ? 2 : 5);
        const lines = wrapHudLines(step.text, innerW, maxLines);
        const boxH = 21 + lines.length * lineH + 7;
        return { step, lines, boxH };
      });
      const totalH = headerH + 8 + measured.reduce((sum, m) => sum + m.boxH, 0) + (measured.length - 1) * 6 + 10;

      ctx.fillStyle = '#07111fe8';
      ctx.beginPath();
      ctx.roundRect(cx, cy, cw, totalH, 10);
      ctx.fill();
      ctx.strokeStyle = 'rgba(135, 198, 255, 0.28)';
      ctx.lineWidth = 1.2;
      ctx.stroke();

      const activeStepObj = mechCard.activeStep >= 0 ? mechCard.steps[mechCard.activeStep] : null;
      const titleMaxW = activeStepObj ? cw - 114 : cw - padX * 2;
      label(mechCard.skill || '当前机制', cx + padX, cy + 16, 15.5, '#ffdc95', 'left', titleMaxW);
      if (activeStepObj) {
        const pill = `正在讲 · ${activeStepObj.badge}`;
        ctx.font = '600 11px "Microsoft YaHei", sans-serif';
        const pw = ctx.measureText(pill).width + 14;
        const px = cx + cw - padX - pw;
        const py = cy + 6;
        ctx.fillStyle = activeStepObj.accent + '28';
        ctx.beginPath();
        ctx.roundRect(px, py, pw, 19, 10);
        ctx.fill();
        ctx.strokeStyle = activeStepObj.accent + 'aa';
        ctx.lineWidth = 1;
        ctx.stroke();
        label(pill, px + pw * 0.5, py + 10, 11, activeStepObj.accent, 'center');
      }
      if (mechCard.phase) {
        label(mechCard.phase, cx + padX, cy + 34, 11.5, '#8db4d8', 'left', cw - padX * 2);
      }

      ctx.fillStyle = 'rgba(148, 189, 232, 0.16)';
      ctx.fillRect(cx + padX, cy + headerH + 1, cw - padX * 2, 1);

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
        label(step.label, bx + 10, sy + 11.5, 12, titleColor, 'left', bw - 18);

        ctx.font = bodyFont;
        ctx.fillStyle = isCurrent ? '#f7fbff' : '#c3d6e8';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        for (let li = 0; li < lines.length; li++) {
          ctx.fillText(lines[li], bx + 10, sy + 27 + li * lineH);
        }
        sy += boxH + 6;
      }
      ctx.restore();
    }

    // 逐秒实时战术提示牌（按框宽自动换行并自适应高度，严禁水平压扁文字）
    const note = activeNoteAt(D, tMs);
    const hideDupNote = Boolean(mechCard && isRedundantHudNote(note, activeRow));
    if (note && !hideDupNote && note.alpha > 0.02) {
      const cw = 282;
      const textMaxW = cw - 22;
      ctx.save();
      ctx.font = '600 13px "Microsoft YaHei", sans-serif';
      const titleLines = wrapText(ctx, note.title, textMaxW, 2);
      ctx.font = '500 11.5px "Microsoft YaHei", sans-serif';
      const detailLines = note.detail ? wrapText(ctx, note.detail, textMaxW, 3) : [];
      const titleLineH = 17.5;
      const detailLineH = 16;
      const ch = 12 + titleLines.length * titleLineH + (detailLines.length ? 4 + detailLines.length * detailLineH : 0);
      if (leftStackY + ch <= 638) {
        ctx.globalAlpha = clamp(note.alpha * 1.18, 0.35, 1);
        const cx = 18, cy = leftStackY;
        ctx.fillStyle = '#07111ff2';
        ctx.beginPath();
        ctx.roundRect(cx, cy, cw, ch, 7);
        ctx.fill();
        ctx.strokeStyle = note.accent + '66';
        ctx.lineWidth = 1;
        ctx.stroke();
        bar(cx, cy + 5, 4, ch - 10, note.accent);
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.font = '600 13px "Microsoft YaHei", sans-serif';
        ctx.fillStyle = note.accent;
        let ty = cy + 6 + titleLineH * 0.5;
        for (const ln of titleLines) {
          ctx.fillText(ln, cx + 12, ty);
          ty += titleLineH;
        }
        if (detailLines.length) {
          ty += 4 - (titleLineH - detailLineH) * 0.5;
          ctx.font = '500 11.5px "Microsoft YaHei", sans-serif';
          ctx.fillStyle = '#edf4fc';
          for (const ln of detailLines) {
            ctx.fillText(ln, cx + 12, ty);
            ty += detailLineH;
          }
        }
      }
      ctx.restore();
    }

    // 底部首领读条框（与首领头顶读条同步，清晰标明「首领施法技能」而非阶段倒计时）
    let castBar = null;
    if (bossAction?.overheadCast) {
      castBar = {
        tag: bossAction.overheadCast.kind === 'sim' ? '推演施法' : '首领正在施放技能',
        name: bossAction.overheadCast.name,
        pct: bossAction.overheadCast.pct,
        left: bossAction.overheadCast.left,
        accent: bossAction.overheadCast.accent,
      };
    } else if (activeCast && D.book?.[activeCast[2]]) {
      const [a, b, spellId] = activeCast;
      castBar = {
        tag: '首领正在施放技能',
        name: D.book[spellId][0],
        pct: clamp((tMs - a) / Math.max(1, b - a), 0, 1),
        left: Math.max(0, (b - tMs) / 1000).toFixed(1) + 's',
        accent: '#ffae42',
      };
    } else if (mode === 0) {
      castBar = syntheticCastAt(st.kind, activeRow, frac);
    }
    if (castBar) {
      bar(450, 588, 380, 50, '#09131deb');
      bar(450, 588, 4, 50, castBar.accent);
      label(castBar.tag, 466, 603, 12.5, '#b8cbd9');
      label(castBar.name, 466, 623, 17.5, '#ffd98e', 'left', 270);
      label(castBar.left, 816, 623, 16, '#ffffff', 'right');
      bar(450, 635, 380 * castBar.pct, 3, castBar.accent);
    }

    // 教学模式实时分句字幕条（超宽自动双行排版，严禁横向压扁字形）
    if (mode === 0 && activeRow) {
      const sub = activeSubtitle(activeRow, frac);
      if (sub?.text) {
        const tag = sub.stepTag ? `${activeRow.skill} · ${sub.stepTag}` : `${activeRow.skill}`;
        ctx.save();
        ctx.font = '600 14px "Microsoft YaHei", sans-serif';
        const tagText = fitText(ctx, tag, 230);
        const tagW = ctx.measureText(tagText).width + 20;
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
        ctx.fillStyle = '#241a10';
        ctx.beginPath();
        ctx.roundRect(boxX + 10, boxY + (boxH - 28) * 0.5, tagW, 28, 5);
        ctx.fill();
        ctx.strokeStyle = '#e7b55a';
        ctx.lineWidth = 1;
        ctx.stroke();
        label(tagText, boxX + 10 + tagW * 0.5, boxY + boxH * 0.5, 14, '#ffd98e', 'center');
        ctx.font = `600 ${subFontSize}px "Microsoft YaHei", sans-serif`;
        ctx.fillStyle = '#ffffff';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        if (subLines.length === 1) {
          ctx.fillText(subLines[0], boxX + 22 + tagW, boxY + boxH * 0.5);
        } else {
          const lh = 22;
          const startY = boxY + (boxH - lh) * 0.5;
          ctx.fillText(subLines[0], boxX + 22 + tagW, startY);
          ctx.fillText(subLines[1], boxX + 22 + tagW, startY + lh);
        }
        ctx.restore();
      }
    }
  }

  function renderAt(now) {
    if (!data || disposed) return;
    const dt = clamp((now - lastNow) / 1000, 0.001, 0.08);
    lastNow = now;

    const rawMediaTime = Number.isFinite(media?.currentTime) ? media.currentTime : 0;
    let mediaTime = rawMediaTime;
    if (media && !media.paused && !media.ended && !exporting && media.readyState >= 2) {
      if (Math.abs(rawMediaTime - lastRawMediaTime) > 0.0005) {
        lastRawMediaTime = rawMediaTime;
        lastRawMediaPerf = now;
      } else if (lastRawMediaPerf > 0) {
        // 浏览器音视频 currentTime 往往 25~100ms 跳动一次；帧间平滑外推确保 60fps 走位与动作零卡顿
        const extra = clamp(((now - lastRawMediaPerf) / 1000) * (media.playbackRate || 1), 0, 0.14);
        mediaTime = rawMediaTime + extra;
      }
    } else {
      lastRawMediaTime = rawMediaTime;
      lastRawMediaPerf = now;
    }
    const demoOpt = demoData ? { data: demoData, mode: demoMode, split: 0.68 } : null;
    const resolved = resolveBattleTime(data, boss, mode, chapter, mediaTime, demoOpt);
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
      const bossH = st.skin?.getBossHeight?.() || 10;
      targetX = (fp.x * 0.44 + bossPos.x * 0.56);
      targetY = clamp(bossH * 0.42, 3.0, 5.4);
      targetZ = (fp.z * 0.44 + bossPos.z * 0.56);
      if (!customCam) {
        camYaw = Math.atan2(fp.x - bossPos.x, fp.z - bossPos.z);
        camPitch = 0.21;
        camDist = clamp(24 + bossH * 1.15, 27, 40);
      }
    } else {
      const desired = st.kind === '演示'
        ? computeBossDemoCamera(boss.k, resolved.demoSlot, resolved.demoFrac, Boolean(demoData?.isMythic), poses)
        : computeAutoDirectorView({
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
    let shakeX = 0, shakeY = 0, shakeZ = 0;
    if (shakeTimer > 0 && !exporting && (camMode === 'wow' || immersiveHud)) {
      shakeTimer = Math.max(0, shakeTimer - dt);
      const decay = shakeTimer / 0.24;
      const mag = shakeAmp * decay * decay;
      shakeX = Math.sin(now * 0.085) * mag;
      shakeY = Math.cos(now * 0.11) * mag * 0.7;
      shakeZ = Math.sin(now * 0.072 + 1.3) * mag;
    }
    camera.position.set(
      targetX + horiz * Math.sin(camYaw) + shakeX,
      Math.max(2.6, targetY + camDist * Math.sin(camPitch) + shakeY),
      targetZ + horiz * Math.cos(camYaw) + shakeZ
    );
    camera.lookAt(targetX, targetY, targetZ);

    // 同步首领动作与真实目标朝向（像素版与实景 3D 共用）
    const simChoreo = D.sim ? resolveSimChoreography(D, tMs) : null;
    const bossAction = resolveBossActionState(D, tMs, poses[0], poses, simChoreo);
    if (bossAction?.facePoint && st.npcGroups[0]?.root) {
      const dx = bossAction.facePoint.x - st.npcGroups[0].root.position.x;
      const dz = bossAction.facePoint.z - st.npcGroups[0].root.position.z;
      if (dx * dx + dz * dz > 0.25) st.npcGroups[0].root.rotation.y = Math.atan2(dx, dz);
    }

    // 同步选中目标光环
    let targetSpec = null;
    if (selectedTarget?.kind === 'npc') {
      const g = st.npcGroups[selectedTarget.index];
      if (g?.root?.visible) {
        targetSpec = {
          visible: true,
          kind: 'npc',
          index: selectedTarget.index,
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
          kind: 'raider',
          index: selectedTarget.index,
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
      const syncInfo = st.skin.sync(dt, tMs, camera, {
        highQuality: quality === 0,
        shadows: adaptiveQuality.shadows && quality === 0,
        cutDepth: camMode !== 'auto' ? camDist : 0,
        target: targetSpec,
        player: null,
        poses,
        paused: Boolean(media?.paused || media?.ended),
      });
      // 推进浮动战斗飘字
      for (const it of fctPool) {
        if (!it.active) continue;
        it.age += dt;
        if (it.age >= it.dur) it.active = false;
      }
      const playingLive = !exporting && !(media?.paused || media?.ended);
      const vol = media?.muted ? 0 : (media?.volume ?? 0.8);
      combatAudio.setGain(vol * (mode === 0 ? 0.14 : 0.30));

      if (syncInfo?.impactTriggered) {
        if (playingLive && (camMode === 'wow' || immersiveHud)) {
          shakeTimer = 0.24;
          shakeAmp = 0.34;
        }
        if (playingLive) combatAudio.playBossImpact();
        if (immersiveHud) {
          const tankIdx = D.roles.findIndex((r, i) => i > 0 && r === 0 && poses[i] && !poses[i].stale);
          const tp = poses[tankIdx > 0 ? tankIdx : 1];
          if (tp) pushFct(tp.x, 3.2, tp.z, `-${(140 + Math.round((tMs % 90))).toFixed(0)}万`, '#ff5e62', 19);
        }
      } else if (syncInfo?.castStarted) {
        if (playingLive) {
          if (immersiveHud) combatAudio.playRaidWarning();
          else combatAudio.playBossCast();
        }
      }
      if (syncInfo?.meleeHit) {
        if (playingLive && immersiveHud) combatAudio.playMeleeWhoosh();
        if (immersiveHud && bossPos && !bossPos.stale && (now - lastBossFctAt) >= 240) {
          lastBossFctAt = now;
          const lanes = [-1.0, 1.0, -0.52, 0.52];
          const heights = [0.56, 0.78, 0.68, 0.86];
          const slot = bossFctLane++ % lanes.length;
          const lane = lanes[slot];
          const bossH = st.skin?.getBossHeight?.() || 9;
          const isCrit = (Math.floor(tMs * 0.01) % 3) === 0;
          const val = isCrit ? `${(42 + (tMs % 27)).toFixed(1)}万!` : `${(18 + (tMs % 15)).toFixed(1)}万`;
          const rightX = Math.cos(camYaw);
          const rightZ = -Math.sin(camYaw);
          pushFct(
            bossPos.x + rightX * lane * 3.4,
            bossH * heights[slot],
            bossPos.z + rightZ * lane * 3.4,
            val,
            isCrit ? '#ffd85c' : '#f4f8ff',
            isCrit ? 19 : 15,
            lane * 42
          );
        }
      }
      if (syncInfo?.healHit && immersiveHud) {
        const tankIdx = D.roles.findIndex((r, i) => i > 0 && r === 0 && poses[i] && !poses[i].stale);
        const tp = poses[tankIdx > 0 ? tankIdx : 1];
        if (tp) pushFct(tp.x, 2.8, tp.z, `+${(64 + (tMs % 38)).toFixed(1)}万`, '#4cf098', 16);
      }
    }

    const useBloom = Boolean(st.skin?.enabled && adaptiveQuality.bloom && quality === 0);
    const renderStart = performance.now();
    bloomComposer.render(st.scene, camera, { bloom: useBloom, bloomStrength: 0.34, exposure: 1.06 });
    if (!exporting && !(media?.paused || media?.ended)) {
      adaptiveQuality.sample(performance.now() - renderStart);
    }
    const activeCast = st.art.cur?.(tMs, 0) || st.art.cur?.(tMs);
    const raidState = computeRaidFrameState(D, poses, tMs);
    drawHud(st, tMs, poses, G, activeIdx, activeCast, frac, mediaTime, resolved, bossAction, raidState);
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

  function hitRaidFrame(clientX, clientY) {
    if (!showRaidFrame || !raidHitBoxes.length) return -1;
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return -1;
    const hx = ((clientX - rect.left) / rect.width) * WIDTH;
    const hy = ((clientY - rect.top) / rect.height) * HEIGHT;
    for (const box of raidHitBoxes) {
      if (hx >= box.x && hx <= box.x + box.w && hy >= box.y && hy <= box.y + box.h) return box.id;
    }
    return -1;
  }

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
    if (!prev) {
      // 未按下拖动时：悬停在团队框体或可点单位上显示手型指针并高亮对应格子
      const nowMs = performance.now();
      if (nowMs - lastHoverCheck > 45) {
        lastHoverCheck = nowMs;
        const rId = hitRaidFrame(e.clientX, e.clientY);
        if (rId !== hoveredRaidId) {
          hoveredRaidId = rId;
          wake(160);
        }
        let overClickable = rId > 0;
        if (!overClickable && currentStage?.skin) {
          const rect = stage.getBoundingClientRect();
          const ndcX = ((e.clientX - rect.left) / rect.width) * 2 - 1;
          const ndcY = -((e.clientY - rect.top) / rect.height) * 2 + 1;
          overClickable = Boolean(currentStage.skin.pickUnit(ndcX, ndcY, camera));
        }
        stage.style.cursor = overClickable ? 'pointer' : '';
      }
      return;
    }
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
  listen(stage, 'pointerleave', () => {
    if (hoveredRaidId !== -1) {
      hoveredRaidId = -1;
      wake(160);
    }
    stage.style.cursor = '';
  });
  listen(stage, 'pointerup', e => {
    if (drag && !rotating && drag.button === 0 && drag.pointerId === e.pointerId &&
        Math.hypot(e.clientX - drag.clientX, e.clientY - drag.clientY) < 4) {
      const raidId = hitRaidFrame(e.clientX, e.clientY);
      if (raidId > 0) {
        selectedTarget = { kind: 'raider', index: raidId };
        wake(260);
      } else {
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
          const willPlay = Boolean(media?.paused);
          togglePlayback?.();
          if (media) flashToast(willPlay ? '▶ 继续播放' : '❚❚ 已暂停');
        }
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
    const raidId = hitRaidFrame(e.clientX, e.clientY);
    if (raidId > 0) {
      camMode = raidId;
      customCam = false;
      panned = false;
      viewSelect.value = String(raidId);
      flashToast(`跟随队员 ${raidId}`);
      wake(350);
      return;
    }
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
      flashToast(`跟随队员 ${hit.index}`);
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
  if (demoBtn) {
    const syncDemoBtn = () => {
      demoBtn.textContent = demoMode === 'auto' ? '沙盘→实战' : demoMode === 'demo' ? '仅机制沙盘' : '仅实战日志';
      demoBtn.setAttribute('aria-pressed', String(demoMode !== 'live'));
    };
    listen(demoBtn, 'click', () => {
      demoMode = demoMode === 'auto' ? 'demo' : demoMode === 'demo' ? 'live' : 'auto';
      autoCamReady = false;
      syncDemoBtn();
      wake(350);
    });
  }
  if (immersiveBtn) {
    listen(immersiveBtn, 'click', () => {
      combatAudio.unlock();
      immersiveHud = !immersiveHud;
      immersiveBtn.setAttribute('aria-pressed', String(immersiveHud));
      if (immersiveHud) {
        prevCamBeforeImmersive = camMode;
        if (camMode === 'auto') {
          camMode = 'wow';
          customCam = false;
          panned = false;
          viewSelect.value = 'wow';
        }
        flashToast('已切换魔兽沉浸实战界面');
      } else {
        if (camMode === 'wow' && prevCamBeforeImmersive === 'auto') {
          camMode = 'auto';
          customCam = false;
          panned = false;
          viewSelect.value = 'auto';
        }
        flashToast('已恢复机制教学界面');
      }
      wake(400);
    });
  }
  if (sfxBtn) {
    listen(sfxBtn, 'click', () => {
      const next = !combatAudio.enabled;
      combatAudio.setEnabled(next);
      if (next) combatAudio.unlock();
      sfxBtn.setAttribute('aria-pressed', String(next));
      sfxBtn.textContent = next ? '音效' : '静音';
      flashToast(next ? '已开启战斗合成音效' : '已关闭战斗合成音效');
    });
  }
  listen(root, 'pointerdown', () => combatAudio.unlock(), { passive: true });
  if (raidBtn) {
    listen(raidBtn, 'click', () => {
      showRaidFrame = !showRaidFrame;
      raidBtn.setAttribute('aria-pressed', String(showRaidFrame));
      wake(260);
    });
  }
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
      const binKey = `${boss.k}-${journalDifficulty}.bin?v=8`;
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
      if (demoData) {
        const realMap = data?.实战?.map || data?.推演?.map;
        if (realMap) {
          demoData.map = { ...realMap, pins: Array.isArray(realMap.pins) ? realMap.pins : [] };
        }
      }

      const demoOpt = demoData ? { data: demoData, mode: demoMode, split: 0.68 } : null;
      const first = resolveBattleTime(data, boss, mode, chapter, media?.currentTime || 0, demoOpt);
      currentKind = first.kind;
      currentStage = await buildStage(first.kind, first.D);
      populateRaiderSelect(first.D);
      if (style === 'real3d') {
        const sk = await ensureSkin(currentStage, false);
        if (!sk && !signal.aborted) {
          style = 'pixel';
          onStyle?.('pixel', '实景 3D 模型加载失败，已切回像素版');
        } else if (sk && exporting) {
          await sk.readyAll;
        }
      }
      syncStyleBtn(false);
      if (exporting) {
        renderer.setSize(WIDTH, HEIGHT, false);
        bloomComposer.setSize(WIDTH, HEIGHT, 1);
        camera.aspect = WIDTH / HEIGHT;
        camera.updateProjectionMatrix();
      } else {
        fit();
      }
      // 后台预热实战/推演场景，确保从「独立机制沙盘」切入「实战录像印证」时零卡顿瞬间衔接
      const backKinds = exporting
        ? ['实战', '推演'].filter(k => data[k] && !stages.has(k))
        : (demoData && first.kind === '演示'
          ? [data.实战 ? '实战' : (data.推演 ? '推演' : null)].filter(k => k && !stages.has(k))
          : []);
      const prewarmTasks = backKinds.map(backKind => buildStage(backKind, data[backKind]).then(async st => {
        if (!disposed && style === 'real3d') {
          const bsk = await ensureSkin(st, true);
          if (exporting && bsk) await bsk.readyAll;
        }
      }).catch(() => {}));
      if (exporting && prewarmTasks.length) await Promise.all(prewarmTasks);
      if (!exporting) {
        renderAt(performance.now());
        wake(600);
      }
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
    bloomComposer.dispose();
    combatAudio.dispose();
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
    renderFrame(t, target) {
      if (!exporting || disposed) throw new Error('场景绘制中断');
      if (media) media.currentTime = t;
      renderAt(t * 1000);
      target.fillStyle = '#07111e';
      target.fillRect(0, 0, WIDTH, HEIGHT);
      target.drawImage(stage, 0, 0, WIDTH, HEIGHT);
      target.drawImage(hud, 0, 0, WIDTH, HEIGHT);
    },
    sync(nextMode, nextChapter) {
      const m = nextMode ? 1 : 0;
      const ch = clamp(nextChapter || 0, 0, Math.max(0, (boss.rows?.length || 1) - 1));
      if (m !== mode || ch !== chapter) {
        // 切换章节或模式时自动释放手动平移/环视锁，避免新章镜头死盯上一章空地板
        customCam = false;
        panned = false;
        autoCamReady = false;
      }
      mode = m;
      chapter = ch;
      if (cardBtn) cardBtn.hidden = mode === 1;
      if (demoBtn) demoBtn.hidden = !demoData || mode === 1;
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
