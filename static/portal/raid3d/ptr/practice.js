import * as T from '../three.module.min.js';
import { create } from './stage.js?v=6';
import {
  training,
  phasesFor,
  intervals,
  assignedTo,
  batteries,
  duties
} from './simulation.js?v=3';
import {
  plan,
  distance,
  shift
} from './rules.js?v=3';
import {
  attachPtrReal3dSkin,
  supportsReal3d
} from './ptr-skin.js?v=28';
import {
  createHdrBloomComposer,
  createAdaptiveQuality,
  createCombatAudioEngine
} from './visual-fx.js?v=10';

const jobs = ['坦克', '近战', '远程', '治疗'];
const saved = new Map();
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const wrapAngle = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));

function scanPracticeScene(scene, D, worldStart, worldEnd, npcStart, npcCount, mechStart) {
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

export async function mount(root, boss, level, index, highlight, exit, signal, opts = {}) {
  const key = boss.k + '-' + level;
  const res = await fetch(new URL(key + '.bin', import.meta.url), { signal });
  if (!res.ok) throw Error('练习数据读取失败');
  const data = await new Response(res.body.pipeThrough(new DecompressionStream('gzip'))).json();
  if (signal.aborted) return;

  root.innerHTML =
    '<canvas></canvas>' +
    '<span class="pt-marker"></span>' +
    '<div class="pt-hud" hidden>' +
      '<div class="pt-frame pt-player">' +
        '<div class="pt-frame-head"><b data-p-name></b><span data-p-meta></span></div>' +
        '<div class="pt-bar"><i data-p-hp></i><span data-p-hp-txt>100%</span></div>' +
      '</div>' +
      '<div class="pt-frame pt-target">' +
        '<div class="pt-frame-head"><b data-t-name></b><span data-t-hp-txt>100%</span></div>' +
        '<div class="pt-bar pt-bar-enemy"><i data-t-hp></i></div>' +
        '<div class="pt-cast" hidden><i data-cast-fill></i><span data-cast-name></span><b data-cast-left></b></div>' +
      '</div>' +
      '<div class="pt-frame pt-goal">' +
        '<div class="pt-goal-top"><b data-g-skill></b><span data-g-clock></span></div>' +
        '<div class="pt-goal-body"><span data-g-title></span><em data-g-state></em></div>' +
      '</div>' +
    '</div>' +
    '<div class="pt-info" hidden></div>' +
    '<div class="pt-skin-tip" hidden></div>' +
    '<div class="pt-panel"></div>' +
    '<div class="pt-run" hidden>' +
      '<button data-key="stick">移动</button>' +
      '<button data-key="act">行动 E</button>' +
      '<button data-key="jump">跳跃 Space</button>' +
      '<button data-key="view">魔兽过肩 V</button>' +
      '<button data-key="style" aria-pressed="true">实景 3D</button>' +
      '<button data-key="retry">重练 R</button>' +
      '<button data-key="menu">分工</button>' +
      '<button data-key="exit">退出</button>' +
    '</div>';

  const el = s => root.querySelector(s),
    panel = el('.pt-panel'),
    hudWrap = el('.pt-hud'),
    hud = el('.pt-info'),
    skinTip = el('.pt-skin-tip'),
    run = el('.pt-run'),
    canvas = el('canvas');

  const renderer = new T.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
  const camera = new T.PerspectiveCamera(48, 1, 0.8, 720);
  const mobilePractice = matchMedia('(pointer: coarse)').matches || innerWidth < 768;
  const bloomComposer = createHdrBloomComposer(renderer);
  const adaptiveQuality = createAdaptiveQuality({ initialTier: mobilePractice ? 0 : 2 });
  const combatAudio = createCombatAudioEngine({ enabled: true });
  let practiceShake = 0;
  let lastPracticeHp = 100;
  const keys = new Set(),
    stick = [0, 0];

  let role = saved.get(key)?.role ?? -1,
    slot = saved.get(key)?.slot,
    chain = true,
    free = false,
    scene, art, D, rigs, units, fx, zones, bars, hero, game, raf, previous, act,
    active = false,
    yaw = 0,
    orbitOffset = 0,
    pitch = 0.42,
    zoom = 23,
    end, attacks = 0;

  let style = opts.initialStyle === 'pixel' ? 'pixel' : 'real3d';
  let skin = null, skinController = null;
  let npcGroups = [];
  let selectedTarget = { kind: 'npc', index: 0 };
  let buttonsDown = 0;
  let firstIndex, firstSlot, firstDuty, carry, overview = false,
    count = 0;

  const mark = (...args) => zones[count++]?.show(...args);
  let battery, duty;
  const starts = phasesFor(key, data.rows);
  const extras = data.实战?.guns ? batteries(data.实战) : [];
  const caption = () => battery
    ? battery.name + ' · ' + (battery.ready[2] ? '西炮' : '东炮') + ' · ' + (battery.shot[0] / 1000).toFixed(3) + ' 秒发射'
    : row().技能;

  function assignment() {
    const dutyTitle = {
      驱散: '等队员隔离后再驱散',
      隔离: '离开人群等待移除',
      解网: '避开点名并解除交叉射线',
      断索: '脱离全部触须',
      侧翼: '避开正面，从侧面输出',
      援护: '避开正面，治疗引导者',
      搬运: '接取对应弹药，送往指定炮位',
      掩护: '在发射前掩护装填',
      治疗护送: '在发射前保护搬运队员'
    };
    return dutyTitle[duty] || plan(row().技能, role, index).title;
  }

  function windowFor(i) {
    return intervals(D, data.rows[i], i, battery, carry);
  }

  function assigned(i) {
    return battery ? i === battery.actor : assignedTo(D, row(), windowFor(index), i);
  }

  function choices() {
    const t = windowFor(index)[0][0];
    return D.roles.flatMap((r, i) => {
      if (role !== r || !i) return [];
      const p = art.unit(i, t);
      return p.hp > 0 && !p.stale ? [i] : [];
    });
  }

  function selectData() {
    const d = data[row().实战 ? '实战' : '推演'];
    if (d !== D) {
      D = d;
      const view = { ...D };
      if (D.key === 2908 && !D.sim) {
        view.marks = D.marks.filter(r => r[2] !== 1335607);
        view.echo = (D.echo || []).filter(r => ![1319895, 1326106].includes(r[2]));
      }
      if (D.key === 2910) view.signals = (D.signals || []).filter(r => r[1] !== 1302891);
      art = create(view);
    }
  }

  const on = (node, name, fn, options) => node.addEventListener(name, fn, { ...options, signal });

  function syncStyleButton() {
    const btn = el('[data-key="style"]');
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(style === 'real3d'));
    btn.textContent = style === 'real3d' ? '实景 3D' : '像素版';
  }

  function syncViewButton() {
    const btn = el('[data-key="view"]');
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(!overview));
    btn.textContent = overview ? '团队全景 V' : '魔兽过肩 V';
  }

  function disposeSkin() {
    skinController?.abort();
    skinController = null;
    if (skin) {
      try { skin.dispose(); } catch {}
      skin = null;
    }
    skinTip.hidden = true;
  }

  function clear(reuse = false) {
    active = false;
    cancelAnimationFrame(raf);
    keys.clear();
    stick.fill(0);
    buttonsDown = 0;
    act = false;
    if (!scene || reuse) return;
    disposeSkin();
    scene.traverse(o => {
      o.geometry?.dispose?.();
      for (const m of [].concat(o.material || [])) {
        m.map?.dispose?.();
        m.dispose?.();
      }
    });
    scene = null;
    npcGroups = [];
  }

  signal.addEventListener('abort', () => {
    clear();
    bloomComposer.dispose();
    combatAudio.dispose();
    renderer.dispose();
    renderer.forceContextLoss();
  }, { once: true });

  function resize() {
    const w = Math.max(1, root.clientWidth),
      h = Math.max(1, root.clientHeight);
    const dpr = Math.min(window.devicePixelRatio || 1, style === 'real3d' ? 1.5 : 1.25);
    renderer.setPixelRatio(dpr);
    renderer.setSize(w, h, false);
    bloomComposer.setSize(w, h, dpr);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize);
  ro.observe(root);
  signal.addEventListener('abort', () => ro.disconnect(), { once: true });

  const row = () => data.rows[index];
  const option = (s, i) => new Option(s, i);

  function picker() {
    const controls = 'button,select';
    const focused = [...panel.querySelectorAll(controls)].indexOf(document.activeElement);
    renderPicker();
    if (focused >= 0) panel.querySelectorAll(controls)[focused]?.focus();
  }

  function renderPicker() {
    carry = null;
    clear();
    el('.pt-marker').hidden = true;
    panel.hidden = false;
    run.hidden = true;
    hudWrap.hidden = true;
    hud.hidden = true;
    panel.innerHTML =
      '<strong>12.2 实景机制练习</strong><button data-key="exit">返回观战</button>' +
      '<div><button data-key="phase">阶段连练</button><button data-key="single">单项练习</button></div>' +
      '<div class="pt-jobs"></div>' +
      '<label>' + (extras.length ? '章节或搬炮' : '练习章节') + '<select aria-label="练习章节"></select></label>' +
      '<label>指定队员<select aria-label="指定队员"></select></label>' +
      '<label>练习分工<select aria-label="练习分工"></select></label>' +
      '<p></p>' +
      '<small>魔兽操作：WASD/Q 移动 · 右键拖动转向 · 左键自由环视 · 左右键同按前进 · 左键点击选目标 · Tab 切敌对 · 空格跳跃 · E/F 行动 · V 切换魔兽过肩/全景</small>' +
      '<div><button data-key="free">自由走位</button><button data-key="start">开始实景练习</button></div>';
    jobs.forEach((name, i) => {
      const b = document.createElement('button');
      b.textContent = name;
      b.dataset.job = i;
      b.setAttribute('aria-pressed', role === i);
      el('.pt-jobs').append(b);
    });
    el('[data-key="phase"]').setAttribute('aria-pressed', chain);
    el('[data-key="single"]').setAttribute('aria-pressed', !chain);
    const [pick, actors, work] = panel.querySelectorAll('select');
    end = chain ? (starts.find(i => i > index) ?? boss.rows.length) : index + 1;
    data.rows.forEach((r, i) => pick.add(option(
      (chain ? '阶段 ' + starts.filter(j => i >= j).length + ' · ' : '') + (i + 1) + ' ' + r.技能 + (r.实战 ? '' : ' · 推演'), i
    )));
    extras.forEach((r, i) => pick.add(option(
      '火炮专项 · ' + r.name + ' · ' + (r.ready[2] ? '西炮' : '东炮') + ' · ' + (r.shot[0] / 1000).toFixed(3) + 's',
      data.rows.length + i
    )));
    pick.value = battery ? data.rows.length + extras.indexOf(battery) : index;
    pick.onchange = () => {
      battery = extras[+pick.value - data.rows.length];
      duty = null;
      slot = null;
      if (battery) {
        chain = false;
        index = data.rows.findIndex(r => r.实战?.some(([a, b]) => a <= battery.shot[0] && b >= battery.shot[0]));
        if (index < 0) index = data.rows.findLastIndex(r => r.实战 && r.实战[0][0] < battery.shot[0]);
      } else index = +pick.value;
      picker();
    };
    selectData();
    highlight(index, role);
    const valid = role >= 0;
    for (const b of panel.querySelectorAll('[data-key=start],[data-key=free],select[aria-label=指定队员]')) b.disabled = !valid;
    if (!valid) {
      work.disabled = true;
      el('p').textContent = '请选择练习职责和队员';
      return;
    }
    const optsList = choices();
    if (!optsList.length) optsList.push(D.roles.length);
    if (!optsList.includes(slot)) slot = optsList.find(assigned) ?? optsList[0];
    optsList.forEach(i => actors.add(option(
      jobs[role] + (i === D.roles.length
        ? ' · 训练替补（本段缺位）'
        : ' · 队员 ' + i + (assigned(i) ? (D.sim || row().技能 === '贪噬幻影' ? ' · 示意点名' : ' · 日志点名') : '')), i
    )));
    actors.value = slot;
    actors.onchange = () => {
      slot = +actors.value;
      duty = null;
      saved.set(key, { role, slot });
      picker();
    };
    const list = duties(row().技能, role, battery, assigned(slot));
    if (!list.includes(duty)) duty = list[0];
    list.forEach(v => work.add(option(v, v)));
    work.value = duty;
    work.onchange = () => {
      duty = work.value;
      picker();
    };
    const goal = caption() + ' · ' + assignment();
    highlight(index, role, goal);
    el('p').textContent = goal + (chain ? '（整阶段 ' + (starts.findLast(i => i <= index) + 1) + ' 至 ' + end + ' 项）' : '');
  }

  function restart() {
    index = firstIndex;
    slot = firstSlot;
    duty = firstDuty;
    carry = null;
    D = null;
    start();
  }

  function cycleEnemyTarget() {
    const visibleNpcs = npcGroups.filter(g => g.root?.visible);
    if (!visibleNpcs.length) return;
    if (selectedTarget.kind !== 'npc') {
      selectedTarget = { kind: 'npc', index: visibleNpcs[0].index };
      return;
    }
    const pos = visibleNpcs.findIndex(g => g.index === selectedTarget.index);
    const next = visibleNpcs[(pos + 1) % visibleNpcs.length];
    selectedTarget = { kind: 'npc', index: next.index };
  }

  function start() {
    resize();
    panel.hidden = true;
    run.hidden = false;
    hudWrap.hidden = false;
    hud.hidden = true;
    syncStyleButton();
    syncViewButton();
    selectData();
    const available = choices();
    if (!available.includes(slot)) slot = available[0] ?? D.roles.length;
    const sub = slot === D.roles.length;
    saved.set(key, { role, slot });
    if (chain && (index !== firstIndex || !duties(row().技能, role, null, assigned(slot)).includes(duty))) {
      duty = duties(row().技能, role, null, assigned(slot))[0];
    }
    highlight(index, role, caption() + ' · ' + assignment());
    const reuse = carry?.D === D && carry.slot === slot;
    clear(reuse);

    if (!reuse) {
      scene = new T.Scene();
      const worldStart = scene.children.length;
      art.world(scene);
      const worldEnd = scene.children.length;

      const npcStart = scene.children.length;
      rigs = D.npcs.map((_, i) => art.design(scene, i));
      const npcCount = D.npcs.length;

      units = (sub ? [...D.roles, role] : D.roles).map((r, i) => i ? art.knight(
        scene,
        i === slot ? 0x23ffcb : [0x61b2ff, 0xff8055, 0xce8fff, 0x6bf675][r],
        r,
        r === 2
      ) : null);
      zones = Array.from({ length: 128 }, () => art.zone(scene));
      bars = Array.from({ length: 32 }, () => {
        const m = new T.Mesh(new T.BoxGeometry(1, 0.1, 1), new T.MeshBasicMaterial({ transparent: true, opacity: 0.56 }));
        scene.add(m);
        return m;
      });
      const mechStart = scene.children.length;
      fx = art.mechanics(scene, mark);

      const scanned = scanPracticeScene(scene, D, worldStart, worldEnd, npcStart, npcCount, mechStart);
      npcGroups = scanned.npcGroups;
      selectedTarget = { kind: 'npc', index: 0 };

      if (supportsReal3d(D.key)) {
        const raiderEntries = [];
        for (let i = 1; i < units.length; i++) {
          if (units[i]?.root) {
            raiderEntries.push({
              index: i,
              role: i === D.roles.length ? role : D.roles[i],
              root: units[i].root,
              isPlayer: i === slot,
            });
          }
        }
        const localCtrl = new AbortController();
        skinController = localCtrl;
        signal.addEventListener('abort', () => localCtrl.abort(), { once: true });
        if (style === 'real3d') {
          skinTip.textContent = '正在加载 12.2 实景场地与首领模型…';
          skinTip.hidden = false;
        }
        attachPtrReal3dSkin({
          scene,
          renderer,
          D,
          voxelArena: scanned.voxelArena,
          npcGroups: scanned.npcGroups,
          raiderEntries,
          zoneMeshes: zones.map(z => z.root),
          cannonEntries: scanned.cannonEntries,
          guideBars: bars,
          assetBase: opts.assetBase || new URL('../assets/', import.meta.url).href,
          assetMap: opts.assetMap || null,
          signal: localCtrl.signal,
          onProgress: msg => {
            if (style === 'real3d' && !localCtrl.signal.aborted) {
              skinTip.textContent = msg;
              skinTip.hidden = false;
            }
          },
        }).then(attached => {
          if (localCtrl.signal.aborted) {
            attached.dispose();
            return;
          }
          skin = attached;
          skin.setEnabled(style === 'real3d');
          skinTip.hidden = true;
          syncStyleButton();
        }).catch(err => {
          if (localCtrl.signal.aborted) return;
          console.warn('练习实景 3D 加载失败，保留像素版:', err);
          style = 'pixel';
          skinTip.hidden = true;
          syncStyleButton();
        });
      }
    }

    const sim = training({
      D, art, entry: row(), index, slot, role, free, carry, battery, duty
    });
    const { actual, seconds, skill } = sim;
    hero = sim.hero;
    game = sim.game;

    // 开局让过肩镜头自然对准首领方向
    const initBoss = art.unit(0, windowFor(index)[0][0]);
    if (initBoss && !initBoss.stale) {
      yaw = Math.atan2(hero.x - initBoss.x, hero.z - initBoss.z);
      hero.yaw = yaw + Math.PI;
    }
    orbitOffset = 0;

    let lastGoal, lastAttack = 0;
    previous = performance.now();
    active = true;
    attacks = 0;

    // 预抓取 HUD DOM 节点，避免每帧重复查询
    const pNameEl = el('[data-p-name]'), pMetaEl = el('[data-p-meta]'),
      pHpBar = el('[data-p-hp]'), pHpTxt = el('[data-p-hp-txt]'),
      tNameEl = el('[data-t-name]'), tHpBar = el('[data-t-hp]'), tHpTxt = el('[data-t-hp-txt]'),
      tFrame = el('.pt-target'),
      castWrap = el('.pt-cast'), castFill = el('[data-cast-fill]'),
      castName = el('[data-cast-name]'), castLeft = el('[data-cast-left]'),
      gSkill = el('[data-g-skill]'), gClock = el('[data-g-clock]'),
      gTitle = el('[data-g-title]'), gState = el('[data-g-state]');

    function frame(now) {
      if (!active) return;
      const dt = Math.max(0.001, Math.min(0.1, (now - previous) / 1000));
      previous = now;

      const mouseForward = (buttonsDown & 3) === 3 ? -1 : 0;
      const dx = (+keys.has('KeyD') + +keys.has('ArrowRight')) - (+keys.has('KeyA') + +keys.has('KeyQ') + +keys.has('ArrowLeft')) + stick[0];
      const dz = (+keys.has('KeyS') + +keys.has('ArrowDown')) - (+keys.has('KeyW') + +keys.has('ArrowUp')) + mouseForward + stick[1];
      const moving = Math.hypot(dx, dz) > 0.08;

      // 魔兽智能回正：左键自由环视松开后，一旦移动镜头平滑回到背后。
      if (moving && !(buttonsDown & 1) && Math.abs(orbitOffset) > 0.002) {
        orbitOffset *= Math.exp(-dt * 8.5);
        if (Math.abs(orbitOffset) < 0.002) orbitOffset = 0;
      }

      const { t, u, j, cast, objects, poses, elapsed } = sim.step(dt, { dx, dz, act, yaw });
      act = false;

      // 右键按住原地转向时，角色朝向实时紧跟镜头正前方（标准魔兽右键转向手感）。
      if ((buttonsDown & 2) && !moving) {
        hero.yaw = yaw + Math.PI;
      }

      for (const m of bars) m.visible = false;
      for (const z of zones) z.root.visible = false;
      count = 0;
      const G = { time: t, threats: [] };
      rigs.forEach(r => r(t, mark, G));
      fx(t, poses, G);

      let barIdx = 0;
      for (const { p, b, r, w, good, rim, live } of objects) {
        const color = good ? 0x32ffab : live === false ? 0xffb733 : 0xff4127;
        if (!b) {
          mark(p.x, p.z, r, rim ? 2 : 0, color, u, t * 0.001, 0.28);
          continue;
        }
        const m = bars[barIdx++];
        if (!m) continue;
        m.visible = true;
        if (m.material?.color) m.material.color.set(color);
        else if (m.material?.uniforms?.uColor) m.material.uniforms.uColor.value.set(color);
        m.position.set((p.x + b.x) / 2, 0.34, (p.z + b.z) / 2);
        m.rotation.y = Math.atan2(b.x - p.x, b.z - p.z);
        m.scale.set(2 * w, 1, distance(p, b));
      }

      const close = game.type === 'burst'
        ? distance(hero, game.focus) <= (role < 2 ? 5 : 22)
        : distance(hero, poses[0]) < (role < 2 ? 8 : 40);
      if (close && elapsed >= lastAttack + 1) {
        attacks++;
        lastAttack = elapsed;
      }

      for (let i = 1; i < poses.length; i++) {
        const p = poses[i], f = units[i];
        f.root.visible = !p.stale;
        f.root.position.set(p.x, p.y || 0, p.z);
        f.root.rotation.y = p.yaw;
        f.root.scale.setScalar(i === slot ? 1.65 : 1);
        f.update(
          elapsed,
          p.speed || 0,
          close && i === slot ? { drive: Math.max(0, Math.sin(elapsed * 6)), cut: true } : null,
          p.y || 0,
          p.hp ? 0 : 1,
          p.run || 0
        );
      }

      // 像素模式下保留原有脚底蓝圈；实景 3D 由 ptr-skin 的玩家朝向光环接管。
      if (!skin?.enabled) {
        mark(hero.x, hero.z, 1.65, 2, 0x45ffff, 1, elapsed, 0.46);
      }

      // 魔兽过肩相机 vs 团队全景相机
      const focus = game.focus || hero;
      const camYaw = yaw + orbitOffset;
      if (overview) {
        const reach = Math.max(D.map.radius * 1.38, zoom * 1.45);
        camera.position.set(
          reach * 0.54 * Math.sin(camYaw),
          reach * 0.88,
          reach * 0.54 * Math.cos(camYaw)
        );
        camera.lookAt(0, 1, 0);
      } else {
        const dist = clamp(zoom, 9, 68);
        const effPitch = clamp(pitch, 0.16, 1.24);
        const horiz = dist * Math.cos(effPitch);
        const lookY = (hero.y || 0) + 2.35;
        camera.position.set(
          hero.x + horiz * Math.sin(camYaw),
          Math.max(2.1, lookY + dist * Math.sin(effPitch)),
          hero.z + horiz * Math.cos(camYaw)
        );
        camera.lookAt(hero.x, lookY, hero.z);
      }

      // 选中目标与玩家脚下指示环
      let targetSpec = null;
      let targetName = D.name || boss.label;
      let targetHp = clamp(poses[0]?.hp ?? 100, 0, 100);
      let targetHostile = true;
      let targetCast = cast;

      if (selectedTarget.kind === 'npc') {
        let g = npcGroups.find(item => item.index === selectedTarget.index);
        if (!g?.root?.visible) {
          g = npcGroups.find(item => item.root?.visible);
          if (g) selectedTarget = { kind: 'npc', index: g.index };
        }
        if (g?.root?.visible) {
          const p = art.unit(g.index ? g.index + 30 : 0, t);
          targetName = g.label || D.name;
          targetHp = clamp(p?.hp ?? 100, 0, 100);
          targetHostile = true;
          targetCast = art.cur?.(t, g.index ? g.index + 30 : 0) || cast;
          targetSpec = {
            visible: true,
            x: g.root.position.x,
            z: g.root.position.z,
            yaw: g.root.rotation.y,
            radius: skin?.getNpcRadius(g.index) || (g.index === 0 ? 4.2 : 2.1),
            hostile: true,
            showFacing: true,
          };
        }
      } else if (selectedTarget.kind === 'raider') {
        const p = poses[selectedTarget.index];
        if (p && !p.stale) {
          const rRole = selectedTarget.index === D.roles.length ? role : D.roles[selectedTarget.index];
          targetName = `${jobs[rRole] || '队员'} · ${selectedTarget.index} 号`;
          targetHp = clamp(p.hp ?? 100, 0, 100);
          targetHostile = false;
          targetCast = null;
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

      if (skin?.enabled) {
        const syncInfo = skin.sync(dt, t, camera, {
          highQuality: true,
          shadows: adaptiveQuality.shadows,
          cutDepth: overview ? 0 : clamp(zoom, 9, 68),
          playerSlot: slot,
          playerAttacking: close,
          heroMoving: moving,
          heroSpeed: hero.speed || 0,
          target: targetSpec,
          player: {
            visible: true,
            x: hero.x,
            z: hero.z,
            yaw: hero.yaw,
            radius: 1.48,
          },
        });
        if (syncInfo?.impactTriggered) {
          practiceShake = Math.max(practiceShake, 0.24);
          combatAudio.playBossImpact();
        } else if (syncInfo?.castStarted) {
          combatAudio.playBossCast();
        }
      }
      if (game.hp < lastPracticeHp - 1) {
        practiceShake = Math.max(practiceShake, 0.26);
        combatAudio.playPlayerHit();
      }
      lastPracticeHp = game.hp;
      if (practiceShake > 0) {
        practiceShake = Math.max(0, practiceShake - dt);
        const m = 0.36 * (practiceShake / 0.26) * (practiceShake / 0.26);
        camera.position.x += Math.sin(now * 0.09) * m;
        camera.position.y += Math.cos(now * 0.12) * m * 0.7;
      }

      const useBloom = Boolean(skin?.enabled && adaptiveQuality.bloom);
      const rStart = performance.now();
      bloomComposer.render(scene, camera, { bloom: useBloom, bloomStrength: 0.32, exposure: 1.06 });
      adaptiveQuality.sample(performance.now() - rStart);

      // 3D 目标定位标签
      const marker = el('.pt-marker'),
        loc = new T.Vector3(focus.x, 3.4, focus.z).project(camera);
      marker.hidden = free || !active || loc.z > 1 || Math.abs(loc.x) > 0.96 || Math.abs(loc.y) > 0.78;
      marker.style.left = (50 + loc.x * 50) + '%';
      marker.style.top = (50 - loc.y * 50) + '%';
      marker.textContent = game.focusLabel || ({
        carry: '搬运', shield: '护盾', face: '梦魇', cut: '施法者', aim: '引导目标',
        group: '集合', soak: '承接', shelter: '保护区', swap: '当前坦克',
        store: '落锤', burst: '转火', prison: '牢笼'
      })[game.type] || '';
      if (!marker.textContent) marker.hidden = true;

      el('[data-key="act"]').hidden = game.action === '确认';
      el('[data-key="act"]').textContent = game.action + ' E';

      // 更新魔兽单位框体 HUD
      const hpPct = clamp(Math.ceil(game.hp), 0, 100);
      pNameEl.textContent = jobs[role] + (sub ? ' 替补' : ' · ' + slot + ' 号') + (actual.marked ? (skill === '贪噬幻影' ? ' · 示意点名' : ' · 点名') : '');
      pMetaEl.textContent = `普攻 ${attacks}`;
      pHpBar.style.width = hpPct + '%';
      pHpBar.parentElement.classList.toggle('critical', hpPct <= 35);
      pHpTxt.textContent = `HP ${hpPct}%`;

      tNameEl.textContent = targetName;
      tHpTxt.textContent = targetHp.toFixed(0) + '%';
      tHpBar.style.width = targetHp + '%';
      tFrame.classList.toggle('friendly', !targetHostile);

      if (targetCast && D.book?.[targetCast[2]]) {
        const [a, b, sid] = targetCast;
        const pct = clamp((t - a) / Math.max(1, b - a), 0, 1) * 100;
        castWrap.hidden = false;
        castFill.style.width = pct + '%';
        castName.textContent = D.book[sid][0];
        castLeft.textContent = Math.max(0, (b - t) / 1000).toFixed(1) + 's';
      } else {
        castWrap.hidden = true;
      }

      gSkill.textContent = (battery ? battery.name : row().技能) + (D.sim ? ' · 推演' : (j ? ' · 跳切' : ' · ' + (t / 1000).toFixed(1) + 's'));
      gClock.textContent = Math.max(0, Math.ceil(seconds - elapsed)) + 's';
      gTitle.textContent = (free ? '自由走位 · ' : '') + game.title;
      const stateStr = game.hit || (game.progress ? '已满足' : '待处理');
      gState.textContent = stateStr;
      gState.dataset.state = game.hit ? 'warn' : game.progress ? 'ok' : 'wait';

      if (game.title !== lastGoal) {
        lastGoal = game.title;
        highlight(index, role, caption() + ' · ' + game.title, true);
      }

      if (game.failed || u === 1) {
        active = false;
        el('.pt-marker').hidden = true;
        if (!game.failed && !free && index + 1 < end) {
          carry = sim.next();
          index++;
          start();
          return;
        }
        run.hidden = true;
        hudWrap.hidden = true;
        panel.hidden = false;
        panel.innerHTML =
          '<strong></strong><p></p><button data-key="retry">重试 R</button><button data-key="menu">换分工</button><button data-key="exit">返回观战</button>';
        if (!game.failed && !battery && end < data.rows.length) {
          const next = document.createElement('button');
          next.dataset.key = 'next';
          next.textContent = chain ? '下一阶段' : '下一项';
          panel.append(next);
        }
        el('strong').textContent = game.failed
          ? (game.hp <= 0 ? '角色死亡' : game.failed.includes('团灭') ? '团队覆灭' : '练习失败')
          : free ? '自由走位结束' : '练习完成';
        el('p').textContent = (game.failed || game.title) + ' · ' + assignment();
        return;
      }
      raf = requestAnimationFrame(frame);
    }
    raf = requestAnimationFrame(frame);
  }

  on(root, 'click', e => {
    combatAudio.unlock();
    const { job, key: actKey } = e.target.dataset;
    if (job != null) {
      role = +job;
      slot = null;
      picker();
    }
    if (actKey === 'view') {
      overview = !overview;
      syncViewButton();
    }
    if (actKey === 'style') {
      style = style === 'real3d' ? 'pixel' : 'real3d';
      skin?.setEnabled(style === 'real3d');
      syncStyleButton();
      resize();
    }
    if (actKey === 'exit') exit();
    if (actKey === 'next') {
      index = end;
      duty = null;
      picker();
    }
    if (actKey === 'menu') picker();
    if (actKey === 'phase' || actKey === 'single') {
      chain = actKey === 'phase';
      if (chain) battery = null;
      duty = null;
      picker();
    }
    if (actKey === 'start' || actKey === 'free') {
      free = actKey === 'free';
      firstIndex = chain && !free ? starts.findLast(i => i <= index) : index;
      firstSlot = slot;
      firstDuty = duty;
      restart();
    }
    if (actKey === 'retry') restart();
    if (actKey === 'act') act = true;
    if (actKey === 'jump' && hero) hero.buffer = 0.16;
  });

  on(window, 'keydown', e => {
    if (e.code === 'Escape') exit();
    if (e.code === 'KeyR' && !e.repeat && hero && role >= 0 && (active || !el('[data-key=start]'))) restart();
    if (!active) return;
    if (['Space', 'Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.code)) {
      e.preventDefault();
    }
    keys.add(e.code);
    if (e.code === 'Space') hero.buffer = 0.16;
    if ((e.code === 'KeyE' || e.code === 'KeyF') && !e.repeat) act = true;
    if (e.code === 'KeyV' && !e.repeat) {
      overview = !overview;
      syncViewButton();
    }
    if (e.code === 'Tab' && !e.repeat) cycleEnemyTarget();
  });
  on(window, 'keyup', e => keys.delete(e.code));
  on(window, 'blur', () => {
    keys.clear();
    buttonsDown = 0;
  });

  // 魔兽级鼠标交互：右键拖转人物与镜头、左键拖自由环视、左右键齐按前进、左键轻点选中目标。
  on(canvas, 'contextmenu', e => e.preventDefault());
  let canvasDrag = null;
  on(canvas, 'pointerdown', e => {
    if (e.pointerType === 'mouse') buttonsDown = e.buttons;
    canvas.setPointerCapture(e.pointerId);
    canvasDrag = {
      id: e.pointerId,
      btn: e.button,
      x: e.clientX,
      y: e.clientY,
      moved: 0,
      isRight: e.button === 2 || (e.buttons & 2) !== 0,
    };
    // 右键按下瞬间，如果有左键遗留偏角，先把角色和基准镜头并入当前视角。
    if (canvasDrag.isRight && Math.abs(orbitOffset) > 0.001) {
      yaw = wrapAngle(yaw + orbitOffset, 0);
      orbitOffset = 0;
    }
  });
  on(canvas, 'pointermove', e => {
    if (e.pointerType === 'mouse') buttonsDown = e.buttons;
    if (!canvasDrag || canvasDrag.id !== e.pointerId) return;
    const dx = e.clientX - canvasDrag.x;
    const dy = e.clientY - canvasDrag.y;
    canvasDrag.moved += Math.hypot(dx, dy);
    canvasDrag.x = e.clientX;
    canvasDrag.y = e.clientY;

    const rightHeld = canvasDrag.isRight || (e.buttons & 2) !== 0 || e.pointerType !== 'mouse';
    if (rightHeld) {
      yaw -= dx * 0.0078;
      pitch = clamp(pitch + dy * 0.0062, 0.16, 1.24);
      if (hero) hero.yaw = yaw + Math.PI;
    } else {
      orbitOffset -= dx * 0.0078;
      pitch = clamp(pitch + dy * 0.0062, 0.16, 1.24);
    }
  });
  on(canvas, 'pointerup', e => {
    if (e.pointerType === 'mouse') buttonsDown = e.buttons;
    if (!canvasDrag || canvasDrag.id !== e.pointerId) return;
    const wasTap = canvasDrag.moved < 6 && canvasDrag.btn === 0;
    canvasDrag = null;
    if (wasTap && skin) {
      const rect = canvas.getBoundingClientRect();
      const ndcX = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ndcY = -((e.clientY - rect.top) / rect.height) * 2 + 1;
      const hit = skin.pickUnit(ndcX, ndcY, camera);
      if (hit) selectedTarget = { kind: hit.kind, index: hit.index };
    }
  });
  on(canvas, 'lostpointercapture', () => {
    canvasDrag = null;
    buttonsDown = 0;
  });
  on(canvas, 'wheel', e => {
    e.preventDefault();
    zoom = clamp(zoom * (1 + e.deltaY * 0.0012), 9, 90);
  }, { passive: false });

  // 触屏虚拟摇杆
  const stickBtn = el('[data-key="stick"]');
  let stickAnchor = null;
  on(stickBtn, 'pointerdown', e => {
    stickBtn.setPointerCapture(e.pointerId);
    stickAnchor = [e.clientX, e.clientY];
  });
  on(stickBtn, 'pointermove', e => {
    if (!stickAnchor) return;
    stick[0] = clamp((e.clientX - stickAnchor[0]) / 32, -1, 1);
    stick[1] = clamp((e.clientY - stickAnchor[1]) / 32, -1, 1);
  });
  on(stickBtn, 'lostpointercapture', () => {
    stickAnchor = null;
    stick.fill(0);
  });

  picker();
  return (i, job) => {
    duty = null;
    if (i != null) {
      index = i;
      battery = null;
      chain = false;
    }
    if (job != null) role = job;
    picker();
  };
}
