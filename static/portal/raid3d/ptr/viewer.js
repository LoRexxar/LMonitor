import * as T from '../three.module.min.js';
import { create } from './stage.js';
import { attachPtrReal3dSkin, supportsReal3d } from './ptr-skin.js?v=3';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const WIDTH = 1280, HEIGHT = 720;
const JOBS = ['坦克', '近战', '远程', '治疗'];
const compact = () => matchMedia('(pointer: coarse)').matches || innerWidth < 768;

const fmtClock = ms => {
  const s = Math.max(0, Math.floor(ms / 1000));
  return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
};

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

function resolveBattleTime(data, boss, mode, chapterIdx, mediaTime) {
  const rows = boss.rows || [];
  if (mode === 1 && data.实战) {
    const D = data.实战;
    const maxMs = D.duration || (boss.times?.[1] ? boss.times[1] * 1000 : 1e9);
    const tMs = clamp(mediaTime * 1000, 0, maxMs);
    let idx = rows.findLastIndex(r => r.s != null && r.s <= mediaTime + 0.001);
    if (idx < 0) idx = chapterIdx;
    return { kind: '实战', D, tMs, idx: clamp(idx, 0, Math.max(0, rows.length - 1)) };
  }
  let idx = rows.findIndex(r => mediaTime < r.b - 0.0003);
  if (idx < 0) idx = clamp(chapterIdx, 0, Math.max(0, rows.length - 1));
  const r = rows[idx] || rows[0];
  const packRow = data.rows?.[idx];
  const frac = r && r.b > r.a ? clamp((mediaTime - r.a) / (r.b - r.a), 0, 1) : 0;

  if (packRow?.实战?.length && data.实战) {
    const spans = packRow.实战;
    const total = spans.reduce((acc, [lo, hi]) => acc + Math.max(1, hi - lo), 0);
    let rem = frac * total;
    let tMs = spans[0][0];
    for (let i = 0; i < spans.length; i++) {
      const [lo, hi] = spans[i];
      const len = Math.max(1, hi - lo);
      if (rem <= len || i === spans.length - 1) {
        tMs = lo + clamp(rem, 0, len);
        break;
      }
      rem -= len;
    }
    return { kind: '实战', D: data.实战, tMs, idx };
  }

  const D = data.推演 || data.实战;
  const chapters = D?.chapters || [];
  const match = chapters.find(c => packRow?.技能 && c[2] === packRow.技能) || chapters[idx] || chapters[0];
  const tMs = match ? match[0] + frac * Math.max(0, match[1] - match[0]) : clamp(mediaTime * 1000, 0, D?.duration || 60000);
  return { kind: D === data.推演 ? '推演' : '实战', D, tMs, idx };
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
        <option value="auto">团队全景</option>
        <option value="wow">魔兽过肩</option>
      </select>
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
  const styleBtn = root.querySelector('[data-style]');
  const practiceBtn = root.querySelector('[data-practice]');
  const resetBtn = root.querySelector('[data-reset]');

  const renderer = new T.WebGLRenderer({ canvas: stage, antialias: !mobile, powerPreference: 'high-performance' });
  const camera = new T.PerspectiveCamera(46, WIDTH / HEIGHT, 0.8, 720);

  let mode = initialMode ? 1 : 0;
  let chapter = clamp(initialChapter || 0, 0, Math.max(0, (boss.rows?.length || 1) - 1));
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

  function drawHud(st, tMs, poses, G, activeIdx, activeCast) {
    const D = st.D;
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
    try {
      st.art.eggChart?.(ctx, WIDTH, HEIGHT, poses, G, camera);
    } catch {}

    const bar = (x, y, w, h, fill) => {
      ctx.fillStyle = fill;
      ctx.fillRect(x, y, w, h);
    };
    const label = (text, x, y, size, fill, align = 'left') => {
      ctx.font = `600 ${size}px "Microsoft YaHei", sans-serif`;
      ctx.fillStyle = fill;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x, y);
    };

    // 顶部信息栏（对齐 12.1 player.js 风格）
    bar(0, 0, WIDTH, 56, '#07111edd');
    const viewLabel = panned
      ? '自由平移'
      : camMode === 'auto'
        ? (customCam ? '自由环视' : '团队全景')
        : camMode === 'wow'
          ? '魔兽过肩'
          : `${JOBS[D.roles[camMode]] || '队员'} · ${camMode} 号`;
    label(`${viewLabel} · ${st.kind === '推演' ? '手册推演' : '实战日志'}`, 22, 28, 19, '#87eacf');

    const bossPose = poses[0];
    const hp = clamp(bossPose?.hp ?? 100, 0, 100);
    label(D.name || boss.label, 640, 21, 22, '#ffdc95', 'center');
    bar(488, 40, 304, 6, '#49272d');
    bar(488, 40, 3.04 * hp, 6, '#fc785d');
    label(hp.toFixed(1) + '%', 804, 29, 17, '#ffe9da');

    const activeRow = boss.rows?.[activeIdx];
    const rightText = `${activeRow?.phase || activeRow?.skill || ''} · ${fmtClock(tMs)}`;
    label(rightText, 1256, 28, 18, '#f9dc95', 'right');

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

    // 首领读条框
    if (activeCast && D.book?.[activeCast[2]]) {
      const [a, b, spellId] = activeCast;
      const spellName = D.book[spellId][0];
      const pct = clamp((tMs - a) / Math.max(1, b - a), 0, 1);
      const left = Math.max(0, (b - tMs) / 1000).toFixed(1) + 's';
      bar(445, 598, 390, 62, '#09131deb');
      bar(445, 598, 4, 62, '#ffae42');
      label('首领施法', 462, 616, 15, '#b8cbd9');
      label(spellName, 462, 642, 21, '#ffd98e');
      label(left, 820, 642, 18, '#ffffff', 'right');
      bar(445, 657, 390 * pct, 3, '#ffae42');
    }

    // 教学模式字幕条
    if (mode === 0 && activeRow?.tip) {
      const caption = `${activeRow.skill} · ${activeRow.tip}`;
      ctx.save();
      ctx.font = '600 22px "Microsoft YaHei", sans-serif';
      const w = Math.min(WIDTH - 64, ctx.measureText(caption).width + 34);
      bar((WIDTH - w) / 2, 668, w, 40, '#07111eee');
      label(caption, WIDTH / 2, 688, 22, '#ffffff', 'center');
      ctx.restore();
    }
  }

  function renderAt(now) {
    if (!data || disposed) return;
    const dt = clamp((now - lastNow) / 1000, 0.001, 0.08);
    lastNow = now;

    const mediaTime = Number.isFinite(media?.currentTime) ? media.currentTime : 0;
    const resolved = resolveBattleTime(data, boss, mode, chapter, mediaTime);
    const { kind, D, tMs, idx: activeIdx } = resolved;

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
      targetX = bossPos.x * 0.25;
      targetY = 1.2;
      targetZ = bossPos.z * 0.25;
      if (!customCam) {
        camYaw = 0;
        camPitch = 0.86;
        camDist = clamp(radius * 1.48, 48, 96);
      }
    }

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
    drawHud(st, tMs, poses, G, activeIdx, activeCast);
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
    selectedTarget = { kind: 'npc', index: 0 };
    viewSelect.value = 'auto';
    wake(350);
  });
  listen(styleBtn, 'click', () => setStyle(style === 'real3d' ? 'pixel' : 'real3d'));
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
      const binKey = `${boss.k}-${journalDifficulty}.bin`;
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
