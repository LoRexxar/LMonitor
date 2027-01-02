import {dressEffects} from './effects.js?v=live25';
import {createTeam} from './team.js?v=live15';
import {createCombat} from './combat.js?v=live14';
import {buildAssignments, buildPhaseRoutes, createPractice, linkedTasks} from './assignments.js?v=live15';
import {createLandings} from './mechanics.js?v=live14';
import {createAvoidance} from './avoidance.js?v=live14';
import {createHazards} from './hazards.js?v=live14';
import {wrapText} from './hud-text.js?v=1';
// 实时回放使用与视频相同的章节帧表。音轨是唯一播放时钟，镜头和走位按显示时间更新。
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const width = 1280, height = 720;
const moveKeys = new Set(['KeyW','KeyA','KeyS','KeyD','ArrowLeft','ArrowRight','ArrowUp','ArrowDown']);
const compact = () => matchMedia('(pointer: coarse)').matches || innerWidth < 768;

async function loadTracks(response) {
  if (!response.ok) throw Error('轨迹不可用');
  const data = await response.blob();
  const signature = new Uint8Array(await data.slice(0, 2).arrayBuffer());
  // 兼容由 CDN 解压过的响应。
  const input = signature[0] === 31 && signature[1] === 139
    ? data.stream().pipeThrough(new DecompressionStream('gzip')) : data;
  return new Response(input).json();
}

function dispose(engine) {
  if (!engine) return;
  const resources = new Set();
  engine.arena.traverse(obj => {
    if (obj.geometry) resources.add(obj.geometry);
    for (const mat of [obj.material, obj.userData?.opaque].flat()) {
      if (!mat || resources.has(mat)) continue;
      resources.add(mat);
      for (const value of Object.values(mat)) if (value?.isTexture) resources.add(value);
    }
  });
  for (const resource of resources) resource.dispose();
  engine.renderer.dispose();
  engine.renderer.forceContextLoss();
}

function fullFrame(engine, ctx, time, dt, snap, lesson, index, second, compare, near) {
  const {G, D, camera, render, badges, phase, signal, bossLabel, kind, jobs} = engine;
  G.time = Math.min(time * 1000, D.duration);
  G.fall = clamp((time * 1000 - D.duration) / 700, 0, 1);
  if (lesson) lesson.begin(near,index,compare);
  else G.lessonLens=null;
  const {poses, v} = render(dt, snap);
  ctx.clearRect(0, 0, width, height);
  if (lesson?.paint(ctx,poses,v,index,second,compare)) return poses;
  ctx.save();
  badges(ctx, width, height, poses, G, camera);
  ctx.restore();
  const bar = (x, y, w, h, fill) => {
    ctx.fillStyle = fill;
    ctx.fillRect(x, y, w, h);
  };
  const label = (s, x, y, size, fill, align = 'left') => {
    ctx.font = '600 ' + size + 'px "Microsoft YaHei", sans-serif';
    ctx.fillStyle = fill;
    ctx.textAlign = align;
    ctx.textBaseline = 'middle';
    ctx.fillText(s, x, y);
  };
  const id = G.selected;
  bar(0, 0, width, 57, '#07111edd');
  label(id < 0 ? '团队全景' : jobs[kind(id)] + ' · ' + id + ' 号' +
    (G.mode === 'walk' ? (G.practice && !G.practice.free ? ' · 机制练习' : ' · 自由走位') : ''), 22, 29, 20, '#87eacf');
  label(bossLabel(G.time), 640, 23, 22, '#ffdc95', 'center');
  const hp = clamp(v.hp ?? 0, 0, 100);
  bar(488, 42, 304, 6, '#49272d');
  bar(488, 42, 3.04 * hp, 6, '#fc785d');
  label(hp.toFixed(1) + '%', 805, 30, 18, '#ffe9da');
  label(phase(G.time), 1256, 29, 20, '#f9dc95', 'right');
  const cast = signal(G.time, id);
  if (G.time >= D.duration) {
    label('击杀完成', 640, 638, 32, '#ffdc95', 'center');
  } else if (cast && !(G.inset && G.wellView === 2)) {
    bar(445, 618, 390, 75, '#09131deb');
    bar(445, 618, 4, 75, cast.color);
    label(cast.tag, 463, 637, 16, '#b8cbd9');
    label(cast.name, 463, 670, 22, cast.color);
    label(cast.left, 818, 670, 18, '#fff', 'right');
    bar(445, 690, 390 * clamp(cast.pct, 0, 1), 3, cast.color);
  }
  return poses;
}

export function mount(host, {boss, difficulty, trackResponse, media, initialTime, initialMode = 1, initialChapter = 0, initialStyle = 'real3d', initialQuality = 'original', onQuality, exporting = false, openPickerOnStart = false, assetBase, assetMap, onStyle, onPracticeState, onRequireFull, onProgress, onFailure, onDeath, onResume, onTraining, initialRole, onRole, reconnectingAt, togglePlayback}) {
  const lifecycle = new AbortController();
  const {signal} = lifecycle;
  const listen = (target, name, listener, opts) =>
    target.addEventListener(name, listener, {...opts, signal});
  const mobile = !exporting && compact();
  const interval = 1000 / (mobile ? 30 : 60);
  const scales = mobile ? [1, 0.7, 0.5] : [1, 0.8, 0.6];
  let engine, director, sandbox, sandboxMod = null, tracks, poses, recorded, resizeObserver, raf = 0, failed = false;
  let style = initialStyle === 'pixel' ? 'pixel' : 'real3d';
  let skin = null, skinMod = null, skinLoading = null, baseSceneChildren = null;
  let mode = initialMode ? 1 : 0, chapter = clamp(initialChapter || 0, 0, Math.max(0, boss.rows.length - 1));
  let drawn = -1, lastMode = -1, custom = false, snap = true;
  let quality = initialQuality === 'light' ? 1 : 0, lastDraw = 0, deadline = 0, activeUntil = 0;
  let sampleStart = 0, frames = 0, slow = 0, steady = 0, lowSamples = 0;
  let frameMs = interval;
  let buttonsDown = 0, toolsUntil = 0;
  let panX = 0, panZ = 0;
  const root = document.createElement('div');
  root.className = 'raid3d-view';
  root.innerHTML = `
    <canvas class="raid3d-stage" tabindex="0" aria-label="战斗场景，观战时左键拖动平移地图、右键或 Shift+左键旋转视角，走位时右键转向、左键自由环视，滚轮缩放"></canvas>
    <canvas class="raid3d-hud" width="1280" height="720" aria-hidden="true"></canvas>
    <div class="raid3d-tools" role="group" aria-label="镜头与走位" hidden>
      <select aria-label="跟随视角" title="跟随视角"><option value="auto">自动镜头</option><option value="-1">团队全景</option></select>
      <button type="button" data-walk aria-pressed="false" title="用 WASD 或方向键移动，空格跳跃">自由走位</button>
      <button type="button" data-assignments aria-expanded="false" hidden>分工</button>
      <button type="button" data-style aria-pressed="false" title="切换 12.2 实景 3D 与经典像素版">实景 3D</button>
      <button type="button" data-reset title="退出走位，恢复原始镜头">复位</button>
    </div>
    <div class="raid3d-actions" hidden>
      <div class="raid3d-stick" aria-label="拖动移动"><i></i></div>
      <span>WASD 移动 · 右键转向 · 左右键齐按前进 · 空格跳跃</span>
      <button type="button" data-jump>跳跃</button>
    </div>
    <div class="raid3d-picker" hidden>
      <section role="dialog" aria-label="分工练习" aria-modal="true">
        <header><strong>机制练习</strong><button type="button" data-close>返回观战</button></header>
        <div class="raid3d-format" role="group" aria-label="练习方式" hidden>
          <button type="button" data-route="phase">阶段连练</button>
          <button type="button" data-route="single">单项练习</button>
        </div>
        <div class="raid3d-roles" role="group" aria-label="职责"></div>
        <div class="raid3d-launch" hidden><select data-phase aria-label="选择练习阶段"></select></div>
        <div class="raid3d-filters"></div>
        <p data-goal>先选择职责，再选择分工或自由走位。</p>
        <div class="raid3d-launch"><select data-instance aria-label="队员与出现时刻"></select>
          <button type="button" data-start>开始练习</button></div>
        <div class="raid3d-launch"><select data-actor aria-label="指定队员"></select>
          <button type="button" data-free>自由走位</button></div>
      </section>
    </div>
    <div class="raid3d-health" role="meter" aria-label="练习生命值" aria-valuemin="0" aria-valuemax="100" aria-valuenow="100" hidden><i></i><b>生命 100</b></div>
    <span class="raid3d-incoming" hidden></span>
    <div class="raid3d-parallel" hidden></div>
    <div class="raid3d-team" hidden></div>
    <div data-combat hidden></div>
    <button type="button" data-act hidden><span></span> <kbd>E</kbd></button>
    <div class="raid3d-practice" hidden>
      <div><b></b><button type="button" data-again>重练</button>
        <button type="button" data-exit>退出</button></div>
      <span></span>
    </div>
    <div class="raid3d-hit" hidden><i></i><span role="status"></span></div>
    <div class="raid3d-death" hidden>
      <section role="alertdialog" aria-labelledby="deathTitle" aria-describedby="deathTip">
        <strong id="deathTitle">已死亡</strong>
        <b></b><p id="deathTip"></p>
        <div><button type="button" data-retry>重试 <kbd>R</kbd></button>
        <button type="button" data-next hidden>下一项</button>
        <button type="button" data-change hidden>换职责</button>
        <button type="button" data-watch>回到观战</button></div>
      </section>
    </div>`;
  const find = selector => root.querySelector(selector);
  const stage = find('.raid3d-stage'), hud = find('.raid3d-hud');
  const ctx = hud.getContext('2d'), tools = find('.raid3d-tools');
  const walk = find('[data-walk]'), views = find('select'), styleBtn = find('[data-style]');
  const actions = find('.raid3d-actions'), stick = find('.raid3d-stick');
  const flash = find('.raid3d-hit'), death = find('.raid3d-death');
  const picker = find('.raid3d-picker'), practice = find('.raid3d-practice');
  const hint = practice.querySelector('span');
  const parallel = find('.raid3d-parallel');
  const action = find('[data-act]'), combatText = find('[data-combat]');
  let currentTask, guide, closePicker, pickTask, exitPracticeFn, openPickerFn, assignments, combat, encounterState, started = false, locating = false, canAdvance = false;
  let updatePhase;
  function settle(status, reason, name = currentTask?.name) {
    if (dead) return;
    const titles = {success:currentTask?.steps ? '阶段完成' : '任务完成', failure:'任务失败', wipe:'团灭'};
    death.dataset.status = status;
    find('#deathTitle').textContent = titles[status] || titles.failure;
    death.querySelector('b').textContent = name;
    death.querySelector('p').textContent = reason;
    lock(true);
  }
  function updateAction() {
    const label = guide?.action ?? currentTask?.action ?? '';
    action.hidden = !started || !label || dead;
    action.disabled = media.paused || media.seeking || !guide?.ready;
    if (action.firstElementChild.textContent !== label) action.firstElementChild.textContent = label;
  }
  const teamText=find('.raid3d-team');
  let team,hazards, landings, avoidance, dead = false, rejoin = false, hitTimer;
  let retryTime = 0, protectedUntil = 0, lastHit = -Infinity, releaseInputs;
  let audio, blind=false, compare=false, near=false;
  let compareButton, angleButton;
  function unlockSound() {
    if (!window.AudioContext || audio?.state==='running' || media.muted || !media.volume) return;
    try {
      audio ??= new AudioContext();
      if (audio.state==='suspended') audio.resume().catch(()=>{});
    } catch { /* 无声播放 */ }
  }
  function soundCue(hz) {
    if (media.muted || !media.volume || audio?.state!=='running') return;
    const start=audio.currentTime;
    const note=audio.createOscillator(), gain=audio.createGain();
    note.type='sine';
    note.frequency.setValueAtTime(hz,start);
    note.frequency.exponentialRampToValueAtTime(hz*(hz>400 ? 1.5 : .45),start+.18);
    gain.gain.setValueAtTime(0,start);
    gain.gain.linearRampToValueAtTime(media.volume*.085,start+.012);
    gain.gain.exponentialRampToValueAtTime(.0001,start+.28);
    note.connect(gain).connect(audio.destination);
    note.start(start);
    note.stop(start+.29);
  }
  // 由走位手势解锁音频，沿用播放器静音设置。反馈音短于一句旁白。
  function impactSound(lethal) {
    if (media.muted || !media.volume || audio?.state !== 'running') return;
    const tone = audio.createOscillator(), gain = audio.createGain();
    const start = audio.currentTime, duration = lethal ? 0.43 : 0.14;
    tone.frequency.setValueAtTime(lethal ? 156 : 225, start);
    tone.frequency.exponentialRampToValueAtTime(lethal ? 38 : 78, start + duration);
    gain.gain.setValueAtTime(0, start);
    gain.gain.linearRampToValueAtTime(media.volume * (lethal ? 0.24 : 0.14), start + 0.009);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    tone.connect(gain).connect(audio.destination);
    tone.start(start);
    tone.stop(start + duration);
  }
  const health = find('.raid3d-health'), incoming = find('.raid3d-incoming');
  function updateHealth(hp) {
    health.setAttribute('aria-valuenow', hp);
    health.querySelector('i').style.width = hp+'%';
    health.querySelector('b').textContent = '生命 '+hp;
    health.classList.toggle('critical',hp<=30);
  }
  function resetHits() {
    avoidance?.reset();
    team?.reset();
    teamText.hidden=true;
    hazards?.reset();
    landings?.reset();
    encounterState?.reset();
    if (!currentTask) guide=null;
    parallel.hidden=true;
    updateHealth(100);
    incoming.hidden = true;
    lastHit = -Infinity;
    clearTimeout(hitTimer);
    flash.hidden = true;
  }
  function lock(value) {
    dead = value;
    death.hidden = !value;
    find('[data-next]').hidden = !value || !currentTask || !canAdvance || death.dataset.status !== 'success';
    find('[data-next]').textContent = currentTask?.steps ? '下一阶段' : '下一项';
    find('[data-change]').hidden = !value || !currentTask;
    find('[data-retry]').firstChild.nodeValue = currentTask?.steps ? '重练本阶段 ' : currentTask ? '重练 ' : '重试 ';
    action.hidden = true;
    stage.inert = tools.inert = actions.inert = practice.inert = value;
    if (value) {
      releaseInputs();
      media.pause();
      onDeath();
      find('[data-retry]').focus({preventScroll:true});
    }
  }
  function navigate() {
    if (!engine) return;
    if (!picker.hidden) closePicker();
    if (currentTask) return;
    if (dead) lock(false);
    protectedUntil = 0;
    rejoin = engine.G.mode === 'walk';
    combat.reset();
    snap = true;
    resetHits();
    refresh();
  }
  function feedback(hit, now) {
    updateHealth(hit.hp);
    if (hit.lethal) {
      impactSound(true);
      death.dataset.status = 'death';
      find('#deathTitle').textContent = '已死亡';
      retryTime = mode ? Math.max(0, hit.time / 1000 - 5) : tracks.cuts[drawn].frame / 30;
      flash.hidden = true;
      death.querySelector('b').textContent = engine.clock(hit.time) + ' · ' + hit.name;
      death.querySelector('p').textContent = hit.hint || '留意预警，提前离开危险区域。';
      lock(true);
      return;
    }
    if (now - lastHit < 400) return;
    clearTimeout(hitTimer);
    lastHit = now;
    impactSound(false);
    flash.querySelector('span').textContent = '−' + hit.damage + ' · ' + hit.name;
    const {G, camera, Vector3} = engine;
    const hero = G.hero;
    const point = new Vector3(hero.x, (hero.y || 0) + 1.4, hero.z).project(G.panels?.[0] || camera);
    const marker = flash.querySelector('i');
    marker.hidden = Math.max(Math.abs(point.x), Math.abs(point.y), Math.abs(point.z)) > 1;
    marker.style.left = (point.x + 1) * 50 / (G.panels?.length || 1) + '%';
    marker.style.top = (1 - point.y) * 50 + '%';
    flash.hidden = false;
    hitTimer = setTimeout(() => { flash.hidden = true; }, 1000);
  }
  const fail = reason => {
    if (signal.aborted || failed) return;
    failed = true;
    onFailure(reason);
  };
  const refresh = (assetReady = false) => {
    if (exporting) return;
    // 异步模型到达仅需补画，避免在暂停观察时反复切回播放分辨率。
    if (assetReady) deadline = 0;
    else activeUntil = Math.max(activeUntil, performance.now() + 360);
    if (engine && !dead && !raf && !failed && !signal.aborted) raf = requestAnimationFrame(frame);
  };
  function syncStyleButton(loading = false) {
    if (!styleBtn) return;
    styleBtn.disabled = loading;
    styleBtn.setAttribute('aria-pressed', String(style === 'real3d'));
    styleBtn.textContent = loading ? '加载实景…' : style === 'real3d' ? '实景 3D' : '像素版';
  }
  async function ensureSkin(progressCb) {
    if (skin) return skin;
    if (skinLoading) return skinLoading;
    skinLoading = (async () => {
      skinMod ??= await import('./wow3d-skin.js?v=live41');
      if (!skinMod.supportsReal3d(boss.k)) throw new Error('该首领暂未配置实景模型');
      const scanned = skinMod.scanVoxelScene(engine, baseSceneChildren);
      const attached = await skinMod.attachReal3dSkin(engine, scanned, {
        assetBase: assetBase || new URL('./assets/', import.meta.url).href,
        assetMap,
        events: tracks.events,
        signal,
        canRefine: () => !exporting && !dead && !failed && !media.seeking &&
          (media.paused || (media.readyState >= 3 && frameMs <= 1000 / (mobile ? 24 : 40))),
        onProgress: progressCb,
        onAsyncReady: () => refresh(true),
      });
      if (signal.aborted) {
        attached.dispose();
        return null;
      }
      skin = attached;
      // 基础角色并行解码和首次绘制的开销不代表持续播放性能。
      attached.readyAll.then(() => {
        if (!signal.aborted && attached.enabled) resetSample();
      });
      return skin;
    })();
    try {
      return await skinLoading;
    } finally {
      skinLoading = null;
    }
  }
  async function setStyle(nextStyle, {silent = false} = {}) {
    const target = nextStyle === 'pixel' ? 'pixel' : 'real3d';
    if (!engine) {
      style = target;
      syncStyleButton();
      return;
    }
    if (target === 'real3d') {
      if (!skin) {
        syncStyleButton(true);
        try {
          await ensureSkin(silent ? undefined : onProgress);
        } catch (err) {
          if (signal.aborted) return;
          console.warn('实景 3D 加载失败，已回退像素版', err);
          style = 'pixel';
          syncStyleButton(false);
          onStyle?.('pixel', '实景 3D 模型加载失败，已切回像素版');
          fit();
          return;
        }
      }
      if (signal.aborted || !skin) return;
      style = 'real3d';
      skin.setEnabled(true);
    } else {
      style = 'pixel';
      skin?.setEnabled(false);
    }
    syncStyleButton(false);
    sandbox?.setStyle(style);
    onStyle?.(style);
    resetSample();
    fit();
  }
  // 暂停且镜头静止后只加绘一次，拖动、恢复播放时立即归还像素预算。
  let still = false;
  function fit(redraw = true) {
    if (!engine) return;
    const w = Math.min(host.clientWidth, host.clientHeight * width / height);
    root.style.width = w + 'px';
    // 只有旧版特写的 picture() 在独立区域绘制标题和字幕。连讲字幕已叠在全幅 HUD 上。
    const inset = !mode && !boss.cycles;
    const top = inset ? 62 : 0, h = inset ? 524 : height;
    stage.style.top = (100 * top / height) + '%';
    stage.style.height = (100 * h / height) + '%';
    flash.style.top = stage.style.top;
    flash.style.height = stage.style.height;
    const maxDprScale = style === 'real3d' && !mobile ? 1.75 : 1.25;
    const effectiveDpr = still && style === 'real3d' ? Math.max(devicePixelRatio, 1.5) : devicePixelRatio;
    const scale = exporting ? 1 : scales[still ? 0 : quality] * clamp(w * effectiveDpr / width, 0.625, maxDprScale);
    engine.resize(Math.round(width * scale), Math.round(h * scale));
    // 只精简装饰性战斗粒子，首领施法、轨迹、地板和点名始终保留。
    engine.G.fx = still || quality === 0;
    if (redraw) refresh();
  }
  function resetSample() {
    frames = sampleStart = slow = steady = lowSamples = 0;
    frameMs = interval;
    deadline = 0;
  }
  function adapt(now) {
    if (document.hidden || media.paused || media.seeking || media.readyState < 3) return;
    if (!sampleStart) { sampleStart = now; return; }
    frames++;
    if (now - sampleStart < 2500) return;
    const fps = frames * 1000 / (now - sampleStart);
    frames = 0;
    sampleStart = now;
    if (quality < scales.length - 1 && fps < (mobile ? 23 : 38)) {
      slow = steady = 0;
      // 排除单次首次编译、拖动和加载产生的长帧。
      if (++lowSamples < 2 && fps >= 16) return;
      lowSamples = 0;
      if (++quality === 1) onQuality?.('light');
      fit();
    } else if (quality === scales.length - 1 && fps < 16) {
      steady = 0;
      if (!currentTask && engine.G.mode !== 'walk' && ++slow >= 2) fail('设备持续掉帧');
    } else {
      lowSamples = slow = 0;
      // 升档比降档更保守，避免镜头切换或短暂空闲造成画质来回跳动。
      steady = quality > 1 && fps >= (mobile ? 28 : 52) ? steady + 1 : 0;
      if (steady >= 3) {
        steady = 0;
        quality--;
        fit();
      }
    }
  }
  function draw(now, t = media.currentTime || 0) {
    const dt = exporting ? 1/30 : clamp((now - lastDraw) / 1000, 0, 0.1);
    const {G} = engine;
    const seek = snap;
    if (currentTask && (locating || media.seeking || media.readyState < 2)) return;
    const beginning = currentTask && !started;
    if (beginning) {
      if (media.paused) return;
      if (t < currentTask.start / 1000 - 0.05 || t > currentTask.end / 1000) return settle('failure', '未能定位到练习起点，请重练。');
      started = true;
      guide = createPractice(currentTask,assignments,engine,undefined,hazards.zones);
      if (guide.rate<1) {
        onTraining(true,guide.rate);
        practice.querySelector('b').textContent += ' · 慢练';
      }
    }
    // 长帧跨阶段时只结算本阶段最后一帧，避免下一轮伤害提前算入。
    if (currentTask?.steps) t=Math.min(t,currentTask.end/1000);
    if (lastMode !== mode) {
      lastMode = mode;
      drawn = -1;
      G.focus = G.focusId = null;
      G.wellView = 1;
      if (!custom) engine.select(-1);
      fit();
    }
    if (seek) resetHits();
    const bothButtons = (buttonsDown & 3) === 3;
    if (G.mode === 'walk') {
      if (bothButtons) G.stick[1] = -1;
      else if (G.stick[1] === -1 && !G._touchStick) G.stick[1] = 0;
    }
    engine.advance(beginning || rejoin || media.paused ? 0 : dt);
    if (mode && G.mode==='walk' && !rejoin && !media.paused && !media.seeking) {
      guide ??= createPractice(null,assignments,engine,t*1000);
      guide.prepare(t*1000);
      landings.update(t*1000);
    }
    function paint() {
      if (mode) {
        poses = fullFrame(engine, ctx, t, dt, seek);
      } else if (boss.cycles) {
        // 阶段课与视频共用时间映射，跨机制照常推进相机，只有跳过重复轮才重置。
        let i = chapter;
        const rows = boss.rows;
        while (i > 0 && t < rows[i].a) i--;
        while (i + 1 < rows.length && t >= rows[i].b) i++;
        const r = rows[i];
        const time = director && style==='real3d' ? director.clock(r,i,t) :
          r.s + (r.e - r.s) * clamp((t - r.a) / (r.b - r.a), 0, 1);
        const cut = drawn !== i && (drawn !== i - 1 || r.skip);
        const guided=director && style==='real3d' && !custom && !G.manual && G.selected<0 && G.mode!=='walk';
        const second=t-r.a>=r.split;
        poses = fullFrame(engine, ctx, time, dt, seek || !!cut, guided ? director : null, i, second, compare, near);
        drawn = i;
        director?.sound(soundCue,guided && !exporting && !media.paused && !media.seeking && !seek && !cut);
        if (guided) return;
        const caption = r.lines[Number(second)];
        ctx.save();
        ctx.font = '600 25px "Microsoft YaHei", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const maxW = width - 72;
        let lines = [caption];
        let fontSize = 25;
        if (ctx.measureText(caption).width > maxW) {
          fontSize = 21;
          ctx.font = `600 ${fontSize}px "Microsoft YaHei", sans-serif`;
          lines = wrapText(ctx, caption, maxW, 2);
        }
        const widest = Math.max(...lines.map(ln => ctx.measureText(ln).width));
        const size = Math.min(width - 48, widest + 34);
        const boxH = lines.length > 1 ? 60 : 44;
        ctx.fillStyle = '#07111eef';
        const captionY = G.selected >= 0 && !G.panels ? 642 : 586;
        ctx.fillRect((width - size) / 2, captionY - boxH / 2, size, boxH);
        ctx.fillStyle = '#fff';
        if (lines.length === 1) {
          ctx.fillText(lines[0], width / 2, captionY);
        } else {
          ctx.fillText(lines[0], width / 2, captionY - 13);
          ctx.fillText(lines[1], width / 2, captionY + 13);
        }
        ctx.restore();
      } else {
        // 用逐帧时间确定讲解段落，避免播放器的章节事件晚一帧。
        const f = t * 30, rows = tracks.cuts;
        let i = chapter;
        while (i > 0 && rows[i].frame > f + 0.002) i--;
        while (i + 1 < rows.length && rows[i + 1].frame <= f + 0.002) i++;
        const r = rows[i];
        poses = engine.picture(i, clamp(f - r.frame, 0, r.n - 1), seek || drawn !== i, custom, dt);
        if (drawn !== i) {
          resetHits();
          rejoin = G.mode === 'walk';
        }
        drawn = i;
      }
    }
    paint();
    // picture 将教学时间换算为战斗时间，必须在换算完成后再采样原轨迹。
    if (rejoin && G.mode === 'walk' && !media.seeking) {
      engine.join();
      engine.resetCam();
      rejoin = false;
      paint();
    }
    if (G.mode === 'walk' && !media.seeking && !media.paused && encounterState?.failure) {
      const {item,reason} = encounterState.failure;
      retryTime = mode ? item.start/1000 : tracks.cuts[drawn].frame/30;
      impactSound(false);
      settle('failure',reason,item.name);
    }
    if (!dead && G.mode === 'walk' && !media.seeking && !media.paused && media.readyState >= 2 && t >= protectedUntil) {
      const hit = hazards.step(guide?.onHit);
      if (hit) feedback(hit, now);
    }
    if (G.mode==='walk' && !media.seeking && !media.paused && !dead && team.failure) {
      const {start,reason,name}=team.failure;
      retryTime=mode ? start/1000 : tracks.cuts[drawn].frame/30;
      settle('wipe',reason,name);
    }
    if (mode && G.mode === 'walk' && !media.seeking && !dead) {
      const statusTeam=team.text;
      if (teamText.textContent!==statusTeam) teamText.textContent=statusTeam;
      teamText.hidden=blind || !statusTeam;
      ctx.save();
      const warning = hazards.incoming() || encounterState?.warning || '';
      if (incoming.textContent !== warning) incoming.textContent = warning;
      incoming.hidden = blind || !warning;
      const status = combat.draw(ctx, poses, !media.paused) || '';
      ctx.restore();
      combatText.hidden = !status;
      if (combatText.textContent !== status) combatText.textContent = status;
      if (guide && !media.paused) {
        ctx.save();
        // 无提示时只裁掉指引绘制，实际判定、受击、死亡和任务结束仍执行。
        if (blind) { ctx.beginPath(); ctx.rect(0,0,0,0); ctx.clip(); }
        const text = guide.draw(ctx) || currentTask?.hint;
        ctx.restore();
        if (!blind && text && hint.textContent !== text) hint.textContent = text;
        if (parallel.textContent!==guide.extra) parallel.textContent=guide.extra;
        parallel.hidden=blind || !guide.extra;
        if (currentTask?.steps) updatePhase();
        updateAction();
        if (guide.result) {
          if (!currentTask) retryTime=guide.result.start/1000;
          settle(guide.result.status,guide.result.reason,guide.result.name);
        }
      }
    }
    tools.classList.toggle('split-view', Boolean(G.panels));
    if (compareButton) {
      root.classList.toggle('guided',Boolean(G.lessonLens));
      const enable=!mode && !currentTask && style==='real3d';
      if (compareButton.hidden === enable) compareButton.hidden=!enable;
      const showAngle=enable && compare;
      if (angleButton.hidden === showAngle) angleButton.hidden=!showAngle;
      root.classList.toggle('comparing',showAngle);
      const label=showAngle ? '返回实录' : director.compareLabel;
      if (compareButton.textContent!==label) compareButton.textContent=label;
      if (!enable) compare=near=false;
      const title=enable ? '教学镜头' : '自动镜头';
      if (views.options[0].textContent!==title) views.options[0].textContent=title;
    }
    tools.classList.toggle('resting', !mobile && !currentTask && !media.paused && now > toolsUntil);
    lastDraw = now;
    snap = false;
  }
  function frame(now) {
    raf = 0;
    if (signal.aborted || failed || dead || document.hidden) return;
    try {
      const refine = !mobile && style === 'real3d' && media.paused && !media.seeking &&
        !buttonsDown && now >= activeUntil && !engine.G.keys.size && !engine.G.stick.some(Boolean);
      if (still !== refine) {
        still = refine;
        deadline = 0;
        fit(false);
      }
      if (now >= deadline - 1) {
        deadline = Math.max(deadline + interval, now + 0.5);
        if (now - lastDraw > interval * 2) deadline = now + interval;
        if (sampleStart) frameMs += (now - lastDraw - frameMs) * 0.1;
        draw(now);
        // 首回调的帧时间戳可能早于初始化完成，按实际绘制完成时间采样。
        adapt(performance.now());
      }
      if (!dead && !failed && !raf && (!media.paused || now < activeUntil || engine.G.keys.size || engine.G.stick.some(Boolean)))
        raf = requestAnimationFrame(frame);
    } catch (err) {
      console.warn('练习画面无法绘制', err);
      fail('练习画面异常');
    }
  }

  function controls() {
    const {G, jobs, picks, ids, kind, classes, specs, Vector3} = engine;
    const point = new Vector3();
    if (director) {
      compareButton=document.createElement('button');
      compareButton.type='button';
      compareButton.textContent=director.compareLabel;
      compareButton.title=director.compareTitle;
      compareButton.dataset.compare='';
      tools.insertBefore(compareButton,walk);
      angleButton=document.createElement('button');
      angleButton.type='button';
      angleButton.hidden=true;
      angleButton.dataset.angle='';
      angleButton.textContent='切近景';
      tools.insertBefore(angleButton,walk);
      listen(angleButton,'click',()=>{
        near=!near;
        angleButton.textContent=near ? '看全局' : '切近景';
        refresh();
      });
      const check=document.createElement('input');
      check.type='checkbox';
      check.dataset.unaided='';
      const label=document.createElement('label');
      label.className='raid3d-unaided';
      label.append(check,'无提示练习');
      picker.querySelector('.raid3d-format').after(label);
      listen(check,'change',()=>{ blind=check.checked; root.classList.toggle('unaided',blind); });
      listen(compareButton,'click',()=>{
        if (mode || currentTask || style!=='real3d') return;
        if (compare) {
          compare=near=false;
          refresh();
          return;
        }
        media.pause();
        choose('auto');
        compare=true;
        angleButton.textContent='切近景';
        media.currentTime=director.compareTime;
        refresh();
      });
      listen(media,'play',()=>{ compare=near=false; unlockSound(); });
      listen(media,'seeking',()=>{ if (Math.abs(media.currentTime-director.compareTime)>.08) compare=near=false; });
    }
    for (const [index, role] of jobs.entries()) {
      const members = ids.filter(id => kind(id) === index);
      const group = document.createElement('optgroup');
      group.label = role;
      for (const id of new Set([picks[index], ...members])) {
        if (!members.includes(id)) continue;
        const label = role + ' ' + id + ' 号';
        const option = new Option(label, id);
        option.title = classes[specs[id]] || label;
        group.append(option);
      }
      if (group.children.length) views.append(group);
    }
    const pointers = new Map();
    let stickId, tap, mouseBtn = -1, mouseDragStart = null, mouseDragPrev = null, mouseTap = false;
    function release() {
      stickId = null;
      G._touchStick = false;
      buttonsDown = 0;
      mouseBtn = -1;
      mouseDragStart = mouseDragPrev = null;
      mouseTap = false;
      stick.firstElementChild.style.transform = '';
      engine.clearInputs();
      refresh();
    }
    releaseInputs = () => {
      pointers.clear();
      tap = null;
      release();
    };
    function resume(retry) {
      if (!dead) return;
      if (!retry) {
        choose('auto');
        onResume(media.currentTime);
        return;
      }
      if (currentTask) return train(position);
      navigate();
      protectedUntil = retryTime + 1.5;
      stage.focus({preventScroll:true});
      onResume(retryTime);
    }
    listen(find('[data-retry]'), 'click', () => resume(true));
    listen(find('[data-watch]'), 'click', () => resume(false));
    listen(document, 'keydown', e => {
      if (e.target.closest?.('dialog')) return;
      if (!dead && e.code === 'KeyE' && currentTask && !e.altKey && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) act();
        return;
      }
      if (!dead || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.code === 'KeyR') {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) resume(true);
      } else if (moveKeys.has(e.code) || e.code === 'Space') {
        if (e.target.tagName !== 'INPUT') e.preventDefault();
        e.stopPropagation();
      }
    }, {capture:true});
    function state(value) {
      resetHits();
      protectedUntil = 0;
      rejoin = false;
      views.value = value;
      actions.hidden = health.hidden = G.mode !== 'walk';
      walk.setAttribute('aria-pressed', String(!actions.hidden));
      walk.textContent = actions.hidden ? '自由走位' : '回到轨迹';
      onPracticeState?.(G.mode === 'walk' || !picker.hidden);
      stage.focus({preventScroll:true});
      snap = true;
      refresh();
    }
    function choose(value) {
      if (dead) lock(false);
      if (currentTask) {
        onTraining(false);
        onRole(role,groups,null);
      }
      combat.reset();
      locating = started = false;
      combatText.hidden = action.hidden = true;
      guide = currentTask = null;
      practice.hidden = true;
      release();
      compare=near=false;
      custom = value !== 'auto';
      G.focus = G.focusId = null;
      G.wellView = 1;
      resetPan();
      engine.select(custom ? Number(value) : -1);
      if (custom && style === 'real3d' && G.selected >= 0) G.dist = Math.max(22, G.dist);
      G.manual = false;
      state(value);
    }
    exitPracticeFn = () => {
      if (!picker.hidden) closePicker?.();
      if (G.mode === 'walk' || currentTask || dead) choose('auto');
    };
    function join() {
      if (dead) return;
      if (G.mode === 'walk') return choose('auto');
      if (!mode) onRequireFull?.();
      unlockSound();
      if (!custom || !ids.includes(G.selected) || views.value !== String(G.selected)) return openPicker();
      const id = G.selected;
      resetPan();
      engine.join();
      engine.resetCam();
      state(id);
    }
    function jump() {
      if (dead || media.paused || media.seeking || (currentTask && !started)) return;
      engine.jump();
      stage.focus({preventScroll:true});
      activeUntil = performance.now() + 1400;
      if (!raf) raf = requestAnimationFrame(frame);
    }
    function manual() {
      if (!custom) {
        custom = true;
        G.focus = G.focusId = null;
        views.value = G.selected;
      }
      G.manual = true;
      refresh();
    }
    function resetPan() {
      panX = panZ = 0;
    }
    function pan(dx, dy) {
      manual();
      const cam = engine.camera;
      const radius = Math.max(12, (cam.position.y - 1.5) / Math.max(0.18, Math.sin(G.pitch || 0.7)));
      const step = 2 * radius * Math.tan(cam.fov * Math.PI / 360) / Math.max(1, stage.clientHeight);
      const dz = dy / Math.max(0.32, Math.sin(G.pitch || 0.7));
      const c = Math.cos(G.yaw), s = Math.sin(G.yaw);
      panX = clamp(panX - step * (c * dx + s * dz), -160, 160);
      panZ = clamp(panZ + step * (s * dx - c * dz), -140, 140);
      refresh();
    }
    function zoom(factor) {
      manual();
      G.dist = G.selected < 0 ? clamp(G.dist * factor, 0.34, 1.74) : clamp(G.dist * factor, 5, 88);
    }
    function pick(e) {
      const bounds = stage.getBoundingClientRect();
      const cameras = G.panels || [G.lessonLens || engine.camera];
      const paneW = bounds.width / cameras.length;
      let target = -1, distance = clamp(bounds.width / 62, 11, 22);
      // 把日志中的位置投影到当前相机，分屏时分别命中左右两个视口。
      cameras.forEach((camera, i) => {
        for (const id of ids) {
          const p = poses[id];
          if (!p || p.stale || p.hp <= 0) continue;
          point.set(p.x, 1.15 + (p.y || 0), p.z).project(camera);
          if (Math.max(Math.abs(point.x), Math.abs(point.y), Math.abs(point.z)) > 1) continue;
          const d = Math.hypot(e.clientX - bounds.left - (i + (point.x + 1) / 2) * paneW,
            e.clientY - bounds.top - (1 - point.y) * bounds.height / 2);
          if (d < distance) { distance = d; target = id; }
        }
      });
      if (target >= 0 && !currentTask) choose(target);
      else if (!currentTask) media.click();
    }
    const opener = find('[data-assignments]'), filters = find('.raid3d-filters');
    const instances = find('[data-instance]'), startButton = find('[data-start]');
    const actors = find('[data-actor]'), free = find('[data-free]'), goal = find('[data-goal]');
    const format=find('.raid3d-format'), phases=find('[data-phase]');
    let continuous=!!boss.cycles, phaseIndex=0, plans, itinerary, lastStep, lastTitle;
    format.hidden=!boss.cycles;
    if (boss.cycles) {
      phases.replaceChildren(...boss.cycles.map((first,i)=>new Option(
        (i+1)+' · '+boss.rows[first].phase+'　'+engine.clock(boss.rows[first].s*1000),i)));
      for (const button of format.children) listen(button,'click',()=>{
        continuous=button.dataset.route==='phase';
        selectRole(role);
      });
      listen(phases,'change',()=>selectPhase(phases.selectedIndex,choices[instances.selectedIndex]?.item.actor));
    }
    let choices = [], queue = [], position = 0, role = initialRole ?? null, groups = [];
    opener.hidden = false;
    opener.textContent = '换职责';
    for (const [index, label] of ['坦克','近战','远程','治疗'].entries()) {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.role = index;
      button.textContent = label;
      button.setAttribute('aria-pressed', 'false');
      listen(button, 'click', () => selectRole(index));
      find('.raid3d-roles').append(button);
    }
    function selectPhase(index,actor) {
      phases.selectedIndex=phaseIndex=index;
      const routes=plans[index].routes;
      choices=routes.map(item=>({item,group:plans[index]}));
      instances.replaceChildren(...routes.map(item=>{
        const tasks=[...new Set(item.steps.map(step=>step.label))];
        const detail=tasks.length ? item.steps.length+' 项 · '+tasks.join('、') : '跟队避险';
        return new Option(item.actor+' 号 · '+detail,item.id);
      }));
      if (!routes.length) instances.add(new Option(role===null ? '请选择职责' : '该阶段没有可接管的队员'));
      instances.disabled=startButton.disabled=!routes.length;
      instances.selectedIndex=Math.max(0,routes.findIndex(r=>r.actor===actor));
      showGoal();
    }
    function showGoal() {
      const item = choices[instances.selectedIndex]?.item;
      if (continuous) {
        if (item) actors.value=item.actor;
        // 优先保持同一队员，若下阶段已阵亡或缺席则交给玩家重选。
        itinerary=plans.map((plan,i)=>{
          const route=plan.routes.find(r=>r.actor===item?.actor);
          return {id:'phase-'+i,label:plan.label,phase:i,route,items:route?.cues || []};
        });
        onRole(role,itinerary,itinerary[phaseIndex].id);
        const steps=item?.cues.map(s=>s.label+(s.hits>1?' ×'+s.hits:''));
        goal.textContent=item ? engine.clock(item.start)+' – '+engine.clock(item.end)+' · '+
          (steps.length ? steps.slice(0,4).join(' → ')+(steps.length>4?' 等 '+item.steps.length+' 项':'') : '跟队移动，存活至本阶段结束') :
          role===null ? '选择职责和队员，连续处理整段机制。' : '请改选阶段或职责。';
        return;
      }
      onRole(role,groups,item?.id);
      goal.textContent = item?.hint || (role === null ? '先选职责，再练机制或自由走位。' : '勾选分工开始练习，也可指定队员自由走位。');
      if (item) {
        actors.value = item.actor;
        const linked=linkedTasks(item,assignments,item.actor,item.start,item.end);
        const labels=[...new Set(linked.map(r=>r.item.egg?'接蛋搬运':r.item.type==='taunt'?'换嘲接怪':r.item.name))];
        if (item.coil || linked.some(r=>r.item.coil)) labels.push('幽魂盘卷分摊');
        if (labels.length) goal.textContent+=' · 同时留意'+labels.join('、');
      }
    }
    function filterTasks() {
      const selected = new Set(Array.from(filters.querySelectorAll(':checked'), el => el.value));
      const previous = choices[instances.selectedIndex]?.item;
      choices = groups.filter(group => selected.has(group.id))
        .flatMap(group => group.items.map(item => ({group, item})));
      instances.replaceChildren(...choices.map(({group, item}) =>
        new Option(engine.clock(item.at) + ' · ' + item.actor + ' 号 · ' + group.label + ' · ' + item.name, item.id)));
      if (!choices.length) instances.add(new Option('请选择分工'));
      instances.disabled = startButton.disabled = !choices.length;
      instances.selectedIndex = Math.max(0, choices.findIndex(c => c.item === previous));
      showGoal();
    }
    function selectRole(index, itemId, actor) {
      role = index;
      for (const button of format.children)
        button.setAttribute('aria-pressed',String((button.dataset.route==='phase')===continuous));
      phases.parentElement.hidden=!continuous;
      filters.hidden=continuous;
      startButton.textContent=continuous?'开始连练':'开始练习';
      instances.setAttribute('aria-label',continuous?'接管队员与阶段任务':'队员与出现时刻');
      groups = assignments.map(group => ({...group, items:group.items.filter(item => kind(item.actor) === role)}))
        .filter(group => group.items.length);
      for (const button of find('.raid3d-roles').children)
        button.setAttribute('aria-pressed', String(+button.dataset.role === role));
      const members = ids.filter(id => kind(id) === role);
      actors.replaceChildren(...members.map(id => new Option(id + ' 号 · ' + (classes[specs[id]] || jobs[role]), id)));
      actors.disabled = free.disabled = !members.length;
      if (!members.length) actors.add(new Option(role === null ? '请选择职责' : '暂无队员'));
      filters.replaceChildren();
      choices = [];
      if (continuous) {
        plans=buildPhaseRoutes(boss,groups,{D:engine.D,pose:recorded},members);
        selectPhase(phaseIndex,actor);
        return;
      }
      for (const group of groups) {
        const count = group.items.length;
        const label = document.createElement('label');
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = group.id;
        label.append(input, group.label + ' · ' + count);
        filters.append(label);
      }
      const inputs = Array.from(filters.querySelectorAll('input'));
      const preferred = inputs.find((el,i) => itemId ? groups[i].items.some(it=>it.id===itemId) : role===0 && /^(wrath|taunt)$/.test(el.value));
      if (inputs.length) (preferred || inputs[0]).checked = true;
      filterTasks();
      if (itemId && choices.some(c => c.item.id === itemId)) {
        instances.value = itemId;
        showGoal();
      }
    }
    closePicker = () => {
      picker.hidden = true;
      // 预选只在选择器内有效。保留职责和完整目录，开练时由 train 标记实际任务。
      onRole(role,groups,null);
      opener.setAttribute('aria-expanded', 'false');
      stage.inert = tools.inert = actions.inert = practice.inert = false;
      onPracticeState?.(G.mode === 'walk');
      stage.focus({preventScroll:true});
    };
    function openPicker() { pickTask(role); }
    openPickerFn = openPicker;
    pickTask = (index, itemId) => {
      const previous=currentTask?.actor ?? (continuous && !picker.hidden ? choices[instances.selectedIndex]?.item.actor : null);
      if (continuous) {
        phaseIndex=itemId ? itinerary.findIndex(g=>g.id===itemId)
          : currentTask?.phase ?? (picker.hidden ? boss.rows[chapter].cycle : phaseIndex);
      }
      if (!mode) onRequireFull?.();
      media.pause();
      releaseInputs();
      choose('auto');
      stage.inert = tools.inert = actions.inert = practice.inert = true;
      picker.hidden = false;
      opener.setAttribute('aria-expanded', 'true');
      onPracticeState?.(true);
      selectRole(index,itemId,previous);
      (itemId ? startButton : find('[data-role][aria-pressed=true]') || find('[data-role]')).focus({preventScroll:true});
    };
    function watch() {
      closePicker();
      onResume(media.currentTime);
    }
    listen(opener, 'click', openPicker);
    listen(find('[data-change]'), 'click', openPicker);
    listen(filters, 'change', filterTasks);
    listen(instances, 'change', showGoal);
    listen(find('[data-close]'), 'click', watch);
    listen(free, 'click', () => {
      if (role === null || free.disabled) return;
      closePicker();
      choose(Number(actors.value));
      G.time = media.currentTime * 1000;
      join();
      onResume(media.currentTime);
    });
    listen(picker, 'keydown', e => {
      e.stopPropagation();
      if (e.key === 'Escape') {
        e.preventDefault();
        watch();
      } else if (e.key === 'Tab') {
        const fields = picker.querySelectorAll('button:enabled,input,select:enabled');
        const first = fields[0], last = fields[fields.length - 1];
        if (e.target === (e.shiftKey ? first : last)) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
        }
      }
    });
    updatePhase=()=>{
      const progress=currentTask.steps.length ? guide.completed+'/'+currentTask.steps.length : '跟队避险';
      const title=currentTask.actor+' 号 · 第 '+(position+1)+' 阶段 · '+progress+
        (guide.rate<1?' · 慢练':guide.rate>1?' · 快进':'');
      if (lastTitle!==title) {
        practice.querySelector('b').textContent=lastTitle=title;
        onTraining(true,guide.rate);
      }
      const step=guide.current?.cueId || guide.current?.id || itinerary[position].id;
      if (step!==lastStep) {
        onRole(role,itinerary,step);
        lastStep=step;
      }
    };
    function train(index) {
      const {group, item} = queue[index];
      position = index;
      canAdvance = !!queue[index+1];
      releaseInputs();
      choose(item.actor);
      media.pause();
      onTraining(true);
      onResume(item.start / 1000, true);
      if (signal.aborted) return;
      G.time = item.start;
      join();
      currentTask = item;
      if (item.steps) {
        lastStep=lastTitle=null;
        phaseIndex=index;
        onRole(role,itinerary,itinerary[index].id);
      } else onRole(role,groups,item.id);
      locating = media.seeking;
      practice.querySelector('b').textContent = item.actor + ' 号 · ' + group.label;
      hint.textContent = blind ? '无提示练习' : item.hint;
      practice.hidden = false;
      updateAction();
    }
    function act() {
      if (!guide || dead || media.paused || media.seeking || action.hidden) return;
      guide.act();
      stage.focus({preventScroll:true});
      if (guide.result) settle(guide.result.status, guide.result.reason);
      else updateAction();
    }
    listen(action, 'click', act);
    listen(startButton, 'click', () => {
      if (!choices.length || role === null) return;
      closePicker();
      queue = continuous ? itinerary.map(group=>group.route && {group,item:group.route}) : choices;
      train(continuous ? phaseIndex : instances.selectedIndex);
    });
    listen(find('[data-again]'), 'click', () => train(position));
    listen(find('[data-next]'), 'click', () => {
      if (dead && currentTask && canAdvance && guide.result?.status === 'success') train(position + 1);
    });
    listen(find('[data-exit]'), 'click', () => choose('auto'));
    listen(views, 'change', () => { if (!currentTask) choose(views.value); });
    listen(walk, 'click', () => { if (!currentTask) join(); });
    listen(styleBtn, 'click', () => { setStyle(style === 'real3d' ? 'pixel' : 'real3d'); });
    listen(find('[data-reset]'), 'click', () => { if (!currentTask) choose('auto'); });
    listen(find('[data-jump]'), 'click', jump);
    listen(root, 'click', e => e.stopPropagation());
    listen(stage, 'keydown', e => {
      if (dead || e.altKey || e.ctrlKey || e.metaKey) return;
      if (moveKeys.has(e.code)) {
        if (G.mode !== 'walk') join();
        if (G.mode === 'walk' && !media.paused) G.keys.add(e.code);
      } else if (e.code === 'Space') {
        if (!e.repeat) G.mode === 'walk' ? jump() : media.click();
      } else return;
      e.preventDefault();
      e.stopPropagation();
      refresh();
    });
    listen(stage, 'keyup', e => {
      if (G.keys.delete(e.code)) refresh();
    });
    listen(stage, 'blur', release);
    listen(window, 'blur', () => { pointers.clear(); tap = null; release(); });
    listen(stage, 'contextmenu', e => e.preventDefault());
    listen(stage, 'wheel', e => {
      e.preventDefault();
      zoom(Math.exp(e.deltaY * (e.deltaMode ? 0.025 : 0.001)));
    }, {passive:false});
    // 观战/讲解同步日志复盘键位：左键拖动平移地图、右键或 Shift+左键旋转视角；走位练习保留魔兽键位（右键转向、左键自由环视、左右键齐按前进）。
    listen(stage, 'pointerdown', e => {
      if (e.pointerType === 'mouse') {
        if (e.button !== 0 && e.button !== 2) return;
        e.preventDefault();
        stage.focus({preventScroll:true});
        stage.setPointerCapture(e.pointerId);
        buttonsDown = e.buttons;
        mouseBtn = e.button;
        mouseDragStart = {x: e.clientX, y: e.clientY};
        mouseDragPrev = {x: e.clientX, y: e.clientY};
        mouseTap = e.button === 0 && !e.shiftKey;
        refresh();
        return;
      }
      if (e.button !== 0) return;
      stage.focus({preventScroll:true});
      stage.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, e);
      tap = pointers.size === 1 ? e : null;
    });
    listen(stage, 'pointermove', e => {
      if (e.pointerType === 'mouse') {
        buttonsDown = e.buttons;
        if (!mouseDragPrev) return;
        const dx = e.clientX - mouseDragPrev.x;
        const dy = e.clientY - mouseDragPrev.y;
        if (mouseTap && Math.hypot(e.clientX - mouseDragStart.x, e.clientY - mouseDragStart.y) >= 4)
          mouseTap = false;
        mouseDragPrev = {x: e.clientX, y: e.clientY};
        if ((buttonsDown & 2) || mouseBtn === 2 || (G.mode !== 'walk' && e.shiftKey)) {
          manual();
          G.yaw -= dx * 0.0058;
          G.pitch = clamp(G.pitch + dy * 0.0046, 0.085, 1.54);
          if (G.mode === 'walk' && G.hero) G.hero.yaw = G.yaw + Math.PI;
        } else if (((buttonsDown & 1) || mouseBtn === 0) && !mouseTap) {
          if (G.mode === 'walk') {
            manual();
            G.yaw -= dx * 0.0052;
            G.pitch = clamp(G.pitch + dy * 0.0042, 0.085, 1.54);
          } else {
            pan(dx, dy);
          }
        }
        return;
      }
      const prev = pointers.get(e.pointerId);
      if (!prev) return;
      const dist = (a, b) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
      if (tap && dist(e, tap) < 4) return;
      tap = null;
      pointers.set(e.pointerId, e);
      if (pointers.size > 1) {
        const other = [...pointers.values()].find(p => p.pointerId !== e.pointerId);
        zoom((1 + dist(prev, other)) / (1 + dist(e, other)));
      } else if (G.mode === 'walk') {
        manual();
        G.yaw -= (e.clientX - prev.clientX) * 0.0055;
        G.pitch = clamp(G.pitch + (e.clientY - prev.clientY) * 0.0045, 0.085, 1.54);
      } else {
        pan(e.clientX - prev.clientX, e.clientY - prev.clientY);
      }
    });
    listen(stage, 'pointerup', e => {
      if (e.pointerType === 'mouse') {
        buttonsDown = e.buttons;
        if (mouseTap && e.button === 0 && poses) pick(e);
        if (buttonsDown === 0) {
          mouseBtn = -1;
          mouseDragStart = mouseDragPrev = null;
          mouseTap = false;
        }
        refresh();
        return;
      }
      if (tap?.pointerId === e.pointerId && poses) pick(e);
      pointers.delete(e.pointerId);
      tap = null;
    });
    listen(stage, 'lostpointercapture', e => {
      pointers.delete(e.pointerId);
      tap = null;
      buttonsDown = 0;
      mouseBtn = -1;
      mouseDragStart = mouseDragPrev = null;
      mouseTap = false;
    });
    function push(e) {
      if (stickId !== e.pointerId) return;
      const r = stick.getBoundingClientRect();
      const x = e.clientX - r.left - r.width / 2, y = e.clientY - r.top - r.height / 2;
      const reach = r.width * 0.31, scale = Math.max(reach, Math.hypot(x, y));
      G._touchStick = true;
      G.stick = [x / scale, y / scale];
      stick.firstElementChild.style.transform =
        'translate(' + (reach * G.stick[0]) + 'px,' + (reach * G.stick[1]) + 'px)';
      refresh();
    }
    listen(stick, 'pointerdown', e => {
      e.preventDefault();
      stickId = e.pointerId;
      stick.setPointerCapture(stickId);
      push(e);
    });
    listen(stick, 'pointermove', push);
    listen(stick, 'lostpointercapture', release);
    tools.hidden = false;
    if (openPickerOnStart) openPicker();
  }
  async function start() {
    if (!['heroic', 'mythic'].includes(difficulty) || !Number.isInteger(boss.k) ||
        !window.WebGL2RenderingContext || !ctx || !ctx.roundRect) {
      fail('浏览器不支持机制练习');
      return;
    }
    onProgress('正在加载战斗轨迹…');
    const ultrax=boss.k===78 && difficulty==='mythic';
    const [module, data, encounter, lesson, loadedSandbox] = await Promise.all([
      import('./' + difficulty + '-' + boss.k + ([50,78].includes(boss.k) ? '.js?v=live24' : '.js?v=live10')),
      loadTracks(trackResponse),
      boss.k === 78 ? import('./ultrax.js?v=live28') : null,
      !boss.cycles ? null : ultrax ? import('./ultrax-director.js?v=live29') : import('./encounter-director.js?v=live29'),
      exporting ? null : import('./ptr/sandbox-host.js?v=16').catch(err => {
        console.warn('[raid3d] sandbox-host load failed:', err);
        return null;
      }),
    ]);
    if (signal.aborted) return;
    sandboxMod = loadedSandbox;
    if (data.level !== difficulty || data.battle.key !== boss.k || data.cuts.length !== (boss.clipCount ?? boss.rows.length))
      throw Error('场景与章节不匹配');
    tracks = data;
    onProgress('正在初始化战斗场景…');
    // 让浏览器先画出提示，再建立 WebGL 资源。此时原视频仍在播放。
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    if (signal.aborted) return;
    host.append(root);
    listen(stage, 'webglcontextlost', () => fail('图形环境已断开'));
    engine = module.create(stage, hud, tracks);
    const origRender = engine.renderer.render.bind(engine.renderer);
    engine.renderer.render = (sceneObj, camObj) => {
      if (!exporting && engine.G.mode !== 'walk' && !engine.G.panels && (panX || panZ) && camObj === engine.camera) {
        camObj.position.x += panX;
        camObj.position.z += panZ;
        camObj.updateMatrixWorld();
      }
      return origRender(sceneObj, camObj);
    };
    baseSceneChildren = engine.arena.children.slice();
    dressEffects(engine.arena, engine.G);
    if (exporting) engine.G.exportDt = 1/30;
    encounter?.prepareWaves(engine,difficulty);
    recorded=engine.pose;
    avoidance = createAvoidance(engine);
    // 引擎导出只读。练习判定统一从同一个位置读取器采样，原始轨迹仍供回放使用。
    const byTrack=new WeakMap(engine.ids.map(id=>[engine.D.tracks[id],id]));
    const sample=(rows,t)=>team?.sample(byTrack.get(rows),t) ?? avoidance.pose(rows,t);
    engine = Object.create(engine,{pose:{value:sample}});
    landings = createLandings(tracks,engine);
    hazards = createHazards(tracks, engine);
    assignments = buildAssignments(tracks,engine,hazards.waves,hazards.zones);
    encounterState = encounter?.attachEncounter(engine,difficulty,assignments);
    director=lesson?.createDirector(engine,assignments,boss,tracks);
    combat = createCombat(tracks, engine);
    team=engine.G.team=createTeam(engine,assignments,hazards,landings,recorded);
    avoidance.bind(assignments,encounterState,team);
    engine.G.outputMovie = true;
    engine.G.running = false;
    if (style === 'real3d') {
      await ensureSkin(onProgress);
      if (signal.aborted) return;
      if (exporting) {
        await skin.readyAll;
        if (skin?.missingModels) throw Error('场景模型未加载完整');
      }
    }
    syncStyleButton(false);
    if (!exporting) draw(performance.now(), initialTime());
  }

  // 首帧绘制完成后，播放器才交出媒体时钟和键盘焦点。
  function activate() {
    resetSample();
    controls();
    const showTools = () => {
      toolsUntil = performance.now() + 2600;
      tools.classList.remove('resting');
    };
    showTools();
    listen(root, 'pointermove', showTools, {passive: true});
    listen(root, 'focusin', showTools);
    listen(media, 'play', showTools);
    resizeObserver = new ResizeObserver(fit);
    resizeObserver.observe(host);
    for (const event of ['playing','play','pause','seeking','seeked','loadeddata','ended']) {
      listen(media, event, () => {
        if (dead) {
          if (event === 'play' || event === 'playing') media.pause();
          return;
        }
        if (event === 'seeked' && !media.seeking) locating = false;
        if (event === 'pause') releaseInputs();
        if (event === 'ended' && currentTask) return settle('failure', '战斗结束，未完成目标。');
        // 音轨在同一时间点切换连接，保留当前训练目标和受击状态。
        if (event === 'seeking' && !reconnectingAt?.(media.currentTime)) {
          if (started && media.seeking) return settle('failure', '训练中改变了战斗时间，请重练。');
          snap = true;
          rejoin = !currentTask && engine.G.mode === 'walk';
          combat.reset();
          resetHits();
        }
        updateAction();
        resetSample();
        refresh();
      });
    }
    listen(document, 'visibilitychange', () => {
      resetSample();
      if (!document.hidden) refresh();
      else {
        engine.clearInputs();
        if (currentTask) media.pause();
      }
    });
    if (!exporting && sandboxMod?.mountSandboxHost && !signal.aborted) {
      try {
        sandbox = sandboxMod.mountSandboxHost(root, {
          boss,
          isMythic: difficulty === 'mythic',
          media,
          initialMode: mode,
          initialChapter: chapter,
          initialStyle: style,
          assetBase,
          assetMap,
          onStyle: next => setStyle(next),
          onOpenPractice: () => { if (!dead) openPickerFn?.(); },
          onResetLive: () => find('[data-reset]')?.click(),
          togglePlayback,
          isPracticing: () => Boolean((engine && engine.G.mode === 'walk') || !picker.hidden || dead),
          setLegacyUiHidden: hide => { tools.hidden = hide; },
        });
      } catch (err) {
        console.warn('[raid3d] sandbox mount failed:', err);
      }
    }
    refresh();
  }
  return {
    ready: start(),
    setQuality(value) {
      quality = value === 'light' ? 1 : 0;
      still = false;
      resetSample();
      fit();
    },
    renderFrame(t, target) {
      if (!exporting || failed) throw Error('场景绘制中断');
      media.currentTime = t;
      draw(t * 1000, t);
      const inset = !mode && !boss.cycles;
      target.fillStyle = '#07111e';
      target.fillRect(0,0,width,height);
      target.drawImage(stage,0,inset ? 62 : 0);
      target.drawImage(hud,0,0);
    },
    activate,
    navigate,
    setStyle,
    openPicker() { if (!dead) openPickerFn?.(); sandbox?.refresh(); },
    exitPractice() { exitPracticeFn?.(); sandbox?.refresh(); },
    lessonTime(row,index,value,inverse=false) {
      if (director && style==='real3d') return director.clock(row,index,value,inverse);
    },
    get style() { return style; },
    get practicing() { return Boolean((engine && engine.G.mode === 'walk') || !picker.hidden); },
    pick(index, itemId) { if (!currentTask && !dead) pickTask(index, itemId); sandbox?.refresh(); },
    get picking() { return !picker.hidden; },
    get dead() { return dead; },
    sync(nextMode, index) {
      if (mode === nextMode && chapter === index) return;
      if (dead || (currentTask && mode !== nextMode)) return;
      // 完整录像播放越过章节标题时战斗并未跳转，保留已吃到的毒层和技能冷却。
      if ((!mode && !boss.cycles) || mode !== nextMode) {
        resetHits();
        snap = true;
      }
      if (mode!==nextMode) compare=near=false;
      mode = nextMode;
      chapter = clamp(index, 0, boss.rows.length - 1);
      sandbox?.sync(mode, chapter);
      refresh();
    },
    destroy() {
      if (signal.aborted) return;
      sandbox?.destroy();
      sandbox = null;
      lifecycle.abort();
      combat?.reset();
      clearTimeout(hitTimer);
      audio?.close().catch(() => {});
      cancelAnimationFrame(raf);
      resizeObserver?.disconnect();
      root.remove();
      try { skin?.dispose(); } catch {}
      skin = null;
      dispose(engine);
      engine = tracks = poses = null;
    },
  };
}
