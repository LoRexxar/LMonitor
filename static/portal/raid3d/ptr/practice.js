import * as T from '../three.module.min.js';
import {
  create
} from './stage.js';
import {
  training,
  phasesFor,
  intervals,
  assignedTo,
  batteries,
  duties
} from './simulation.js?v=2';
import {
  plan,
  distance,
  shift
} from './rules.js?v=2';
const jobs = ['坦克', '近战', '远程', '治疗'];
const saved = new Map();
export async function mount(root, boss, level, index, highlight, exit, signal) {
  const key = boss.k + '-' + level;
  const res = await fetch(new URL(key + '.bin', import.meta.url), {
    signal
  });
  if (!res.ok) throw Error('练习数据读取失败');
  const data = await new Response(res.body.pipeThrough(new DecompressionStream('gzip'))).json();
  if (signal.aborted) return;
  root.innerHTML =
    '<canvas></canvas><span class="pt-marker"></span><div class="pt-info"></div><div class="pt-panel"></div><div class="pt-run" hidden><button data-key="stick">移动</button><button data-key="act">行动 E</button><button data-key="view">全景</button><button data-key="jump">跳</button><button data-key="retry">重练</button><button data-key="menu">分工</button><button data-key="exit">退出</button></div>';
  const el = s => root.querySelector(s),
    panel = el('.pt-panel'),
    hud = el('.pt-info'),
    run = el('.pt-run'),
    canvas = el('canvas');
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true
  });
  const camera = new T.PerspectiveCamera(48, 1, .1, 500);
  const keys = new Set(),
    stick = [0, 0];
  let role = saved.get(key)?.role ?? -1,
    slot = saved.get(key)?.slot,
    chain = true,
    free = false,
    scene, art, D, rigs, units, fx, zones, bars, hero, game, raf, previous, act, active =
    false,
    yaw = 0,
    zoom = 31,
    end, attacks = 0;
  let firstIndex, firstSlot, firstDuty, carry, overview = false,
    count = 0;
  const mark = (...args) => zones[count++]?.show(...args);
  let battery, duty;
  const starts = phasesFor(key, data.rows);
  const extras = data.实战?.guns ? batteries(data.实战) : [];
  const caption = () => battery ? battery.name + ' · ' + (battery.ready[2] ? '西炮' : '东炮') + ' · ' + (battery.shot[0] / 1000)
    .toFixed(3) + ' 秒发射' : row().技能;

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
    return intervals(D, data.rows[i], i, battery, carry)
  }

  function assigned(i) {
    return battery ? i === battery.actor : assignedTo(D, row(), windowFor(index), i)
  }

  function choices() {
    const t = windowFor(index)[0][0];
    return D.roles.flatMap((r, i) => {
      if (role !== r || !i) return [];
      const p = art.unit(i, t);
      return p.hp > 0 && !p.stale ? [i] : [];
    })
  }

  function selectData() {
    const d = data[row().实战 ? '实战' : '推演'];
    if (d !== D) {
      D = d;
      // 互动解线和引爆改用本轮判定，不能叠画课堂里旧的连线和伤害目标。
      const view = {
        ...D
      };
      if (D.key === 2908 && !D.sim) {
        view.marks = D.marks.filter(r => r[2] !== 1335607);
        view.echo = (D.echo || []).filter(r => ![1319895, 1326106].includes(r[2]));
      }
      if (D.key === 2910) view.signals = (D.signals || []).filter(r => r[1] !== 1302891);
      art = create(view)
    }
  }
  const on = (node, name, fn) => node.addEventListener(name, fn, {
    signal
  });

  function clear(reuse = false) {
    active = false;
    cancelAnimationFrame(raf);
    keys.clear();
    stick.fill(0);
    act = false;
    if (!scene || reuse) return;
    scene.traverse(o => {
      o.geometry?.dispose();
      for (const m of [].concat(o.material || [])) {
        m.map?.dispose();
        m.dispose()
      }
    });
    scene = null;
  }
  signal.addEventListener('abort', () => {
    clear();
    renderer.dispose();
    renderer.forceContextLoss()
  }, {
    once: true
  });

  function resize() {
    const w = root.clientWidth,
      h = root.clientHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix()
  }
  const ro = new ResizeObserver(resize);
  ro.observe(root);
  signal.addEventListener('abort', () => ro.disconnect(), {
    once: true
  });
  const row = () => data.rows[index],
    chapter = () => boss.rows[index];
  const option = (s, i) => new Option(s, i);

  function picker() {
    // 更新联动选项会替换控件，按原顺序恢复键盘焦点。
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
    hud.hidden = true;
    panel.innerHTML =
      '<strong>机制练习</strong><button data-key="exit">返回观战</button><div><button data-key="phase">阶段连练</button><button data-key="single">单项练习</button></div><div class="pt-jobs"></div>' +
      '<label>' + (extras.length ? '章节或搬炮' : '练习章节') + '<select aria-label="练习章节"></select></label>' +
      '<label>指定队员<select aria-label="指定队员"></select></label>' +
      '<label>练习分工<select aria-label="练习分工"></select></label>' +
      '<p></p><small>WASD / 摇杆移动 · 拖动画面转向 · 空格跳跃 · E 行动 · 自动攻击<br>范围、训练分工与伤害为示意，青绿承接，红色避让。</small><div><button data-key="free">自由走位</button><button data-key="start">开始练习</button></div>';
    jobs.forEach((name, i) => {
      const b = document.createElement('button');
      b.textContent = name;
      b.dataset.job = i;
      b.setAttribute('aria-pressed', role === i);
      el('.pt-jobs').append(b)
    });
    el('[data-key="phase"]').setAttribute('aria-pressed', chain);
    el('[data-key="single"]').setAttribute('aria-pressed', !chain);
    const [pick, actors, work] = panel.querySelectorAll('select');
    end = chain ? (starts.find(i => i > index) ?? boss.rows.length) : index + 1;
    data.rows.forEach((r, i) => pick.add(option((chain ? '阶段 ' + starts.filter(j => i >= j).length + ' · ' : '') + (i + 1) +
      ' ' + r.技能 + (r.实战 ? '' : ' · 推演'), i)));
    extras.forEach((r, i) => pick.add(option('火炮专项 · ' + r.name + ' · ' + (r.ready[2] ? '西炮' : '东炮') + ' · ' + (r.shot[0] /
      1000).toFixed(3) + 's', data.rows.length + i)));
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
      picker()
    };
    selectData();
    highlight(index, role);
    const valid = role >= 0;
    for (const b of panel.querySelectorAll('[data-key=start],[data-key=free],select[aria-label=指定队员]')) b.disabled = !valid;
    if (!valid) {
      work.disabled = true;
      el('p').textContent = '请选择练习职责和队员';
      return
    }
    const opts = choices();
    if (!opts.length) opts.push(D.roles.length);
    if (!opts.includes(slot)) slot = opts.find(assigned) ?? opts[0];
    opts.forEach(i => actors.add(option(jobs[role] + (i === D.roles.length ? ' · 训练替补（本段缺位）' : ' · 队员 ' + i + (assigned(i) ? (D
      .sim || row().技能 === '贪噬幻影' ? ' · 示意点名' : ' · 日志点名') : '')), i)));
    actors.value = slot;
    actors.onchange = () => {
      slot = +actors.value;
      duty = null;
      saved.set(key, {
        role,
        slot
      })
      picker()
    };
    const list = duties(row().技能, role, battery, assigned(slot));
    if (!list.includes(duty)) duty = list[0];
    list.forEach(v => work.add(option(v, v)));
    work.value = duty;
    work.onchange = () => {
      duty = work.value;
      picker()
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
    start()
  }

  function start() {
    resize();
    panel.hidden = true;
    run.hidden = false;
    hud.hidden = false;
    selectData();
    const available = choices();
    if (!available.includes(slot)) slot = available[0] ?? D.roles.length;
    const sub = slot === D.roles.length;
    saved.set(key, {
      role,
      slot
    });
    if (chain && (index !== firstIndex || !duties(row().技能, role, null, assigned(slot)).includes(duty))) duty = duties(row().技能,
      role, null, assigned(slot))[0];
    highlight(index, role, caption() + ' · ' + assignment());
    const reuse = carry?.D === D && carry.slot === slot;
    clear(reuse);
    if (!reuse) {
      scene = new T.Scene();
      art.world(scene);
      rigs = D.npcs.map((_, i) => art.design(scene, i));
      units = (sub ? [...D.roles, role] : D.roles).map((r, i) => i ? art.knight(scene, i === slot ? 0x23ffcb : [0x61b2ff,
        0xff8055, 0xce8fff, 0x6bf675
      ][r], r, r === 2) : null);
      zones = Array.from({
        length: 128
      }, () => art.zone(scene));
      bars = Array.from({
        length: 32
      }, () => {
        const m = new T.Mesh(new T.BoxGeometry(1, .1, 1), new T.MeshBasicMaterial({
          transparent: true,
          opacity: .52
        }));
        scene.add(m);
        return m
      });
      fx = art.mechanics(scene, mark);
    }
    const sim = training({
      D,
      art,
      entry: row(),
      index,
      slot,
      role,
      free,
      carry,
      battery,
      duty
    });
    const {
      actual,
      seconds,
      skill
    } = sim;
    hero = sim.hero;
    game = sim.game;
    let lastGoal, lastAttack = 0;
    previous = performance.now();
    active = true;
    attacks = 0;

    function frame(now) {
      if (!active) return;
      const dt = Math.max(.001, Math.min(.1, (now - previous) / 1000));
      previous = now;
      const dx = +keys.has('KeyD') - keys.has('KeyA') + stick[0],
        dz = +keys.has('KeyS') - keys.has('KeyW') + stick[1];
      const {
        t,
        u,
        j,
        cast,
        objects,
        poses,
        elapsed
      } = sim.step(dt, {
        dx,
        dz,
        act,
        yaw
      });
      act = false;
      for (const m of bars) m.visible = false;
      for (const z of zones) z.root.visible = false;
      count = 0;
      const G = {
        time: t,
        threats: []
      };
      rigs.forEach(r => r(t, mark, G));
      fx(t, poses, G);
      let bar = 0;
      for (const {
          p,
          b,
          r,
          w,
          good,
          rim,
          live
        }
        of objects) {
        const color = good ? 0x32ffab : live === false ? 0xffb733 : 0xff4127;
        if (!b) {
          mark(p.x, p.z, r, rim ? 2 : 0, color, u, t * .001, .28);
          continue
        }
        const m = bars[bar++];
        if (!m) continue;
        m.visible = true;
        m.material.color.set(color);
        m.position.set((p.x + b.x) / 2, .34, (p.z + b.z) / 2);
        m.rotation.y = Math.atan2(b.x - p.x, b.z - p.z);
        m.scale.set(2 * w, 1, distance(p, b))
      }
      const close = game.type === 'burst' ?
        distance(hero, game.focus) <= (role < 2 ? 5 : 22) :
        distance(hero, poses[0]) < (role < 2 ? 8 : 40);
      if (close && elapsed >= lastAttack + 1) {
        attacks++;
        lastAttack = elapsed
      }
      for (let i = 1; i < poses.length; i++) {
        const p = poses[i],
          f = units[i];
        f.root.visible = !p.stale;
        f.root.position.set(p.x, p.y || 0, p.z);
        f.root.rotation.y = p.yaw;
        f.root.scale.setScalar(i === slot ? 1.65 : 1);
        f.update(elapsed, p.speed || 0, close && i === slot ? {
          drive: Math.max(0, Math.sin(elapsed * 6)),
          cut: true
        } : null, p.y || 0, p.hp ? 0 : 1, p.run || 0)
      }
      mark(hero.x, hero.z, 1.65, 2, 0x45ffff, 1, elapsed, .46);
      const focus = game.focus || hero;
      const source = battery && actual.now < battery.shot[0] ? focus : poses[0];
      const center = overview ? {
        x: 0,
        z: 0
      } : shift(hero, (source.x + focus.x - 2 * hero.x) / 3, (source.z + focus.z - 2 * hero.z) / 3);
      const reach = overview ? D.map.radius : Math.max(...[hero, source, focus].map(v => distance(v, center))) + 6;
      const range = Math.max(zoom, reach * Math.max(2.52, 2.3 / camera.aspect));
      camera.position.set(center.x + range * .56 * Math.sin(yaw), range * .85, center.z + range * .56 * Math.cos(yaw));
      camera.lookAt(center.x, 1, center.z);
      renderer.render(scene, camera);
      const marker = el('.pt-marker'),
        loc = new T.Vector3(focus.x, 3, focus.z).project(camera);
      marker.hidden = free || !active || Math.abs(loc.x) > .96 || Math.abs(loc.y) > .68;
      marker.style.left = (50 + loc.x * 50) + '%';
      marker.style.top = (50 - loc.y * 50) + '%';
      marker.textContent = game.focusLabel || ({
        carry: '搬运',
        shield: '护盾',
        face: '梦魇',
        cut: '施法者',
        aim: '引导目标',
        group: '集合',
        soak: '承接',
        shelter: '保护区',
        swap: '当前坦克',
        store: '落锤',
        burst: '转火',
        prison: '牢笼'
      })[game.type] || '';
      if (!marker.textContent) marker.hidden = true;
      el('[data-key="act"]').hidden = game.action === '确认';
      el('[data-key="act"]').textContent = game.action + ' E';
      hud.textContent = (D.sim ? '手册推演' : (j ? '跳切 · ' : '') + '日志时轴 ' + (t / 1000).toFixed(1) + 's') + ' · ' + jobs[role] + (
        sub ? '替补' : ' ' + slot) + (actual.marked ? (skill === '贪噬幻影' ? ' 示意点名' : ' 点名') : '') + ' · ' + (battery ? battery
        .name : row().技能) + ' · ' + Math.max(0, Math.ceil(seconds -
        elapsed)) + '秒\n' + ((free ? '自由走位 · ' : '') + game.title + ' · HP ' + Math.ceil(game.hp) + ' ' + (game.hit || (game
        .progress ? '已满足' : '待处理'))) + ' · 自动攻击 ' + attacks + (cast && D.book[cast[2]] ? '\n' + D.book[cast[2]][0] +
        ' · 读条 ' + ((cast[1] - t) / 1000).toFixed(1) + '秒' : '');
      if (game.title !== lastGoal) {
        lastGoal = game.title;
        highlight(index, role, caption() + ' · ' + game.title, true)
      }
      if (game.failed || u === 1) {
        active = false;
        if (!game.failed && !free && index + 1 < end) {
          carry = sim.next();
          index++;
          start();
          return
        }
        el('.pt-marker').hidden = true;
        run.hidden = true;
        panel.hidden = false;
        panel.innerHTML =
          '<strong></strong><p></p><button data-key="retry">重试 R</button><button data-key="menu">换分工</button><button data-key="exit">返回观战</button>';
        if (!game.failed && !battery && end < data.rows.length) {
          const next = document.createElement('button');
          next.dataset.key = 'next';
          next.textContent = chain ? '下一阶段' : '下一项';
          panel.append(next)
        }
        el('strong').textContent = game.failed ? (game.hp <= 0 ? '角色死亡' : game.failed.includes('团灭') ? '团队覆灭' : '练习失败') : free ?
          '自由走位结束' : '练习完成';
        el('p').textContent = (game.failed || game.title) + ' · ' + assignment();
        return
      }
      raf = requestAnimationFrame(frame)
    }
    raf = requestAnimationFrame(frame)
  }
  on(root, 'click', e => {
    const {
      job,
      key
    } = e.target.dataset;
    if (job != null) {
      role = +job;
      slot = null;
      picker()
    }
    if (key === 'view') {
      overview = !overview;
      e.target.textContent = overview ? '跟随' : '全景'
    }
    if (key === 'exit') exit();
    if (key === 'next') {
      index = end;
      duty = null;
      picker()
    }
    if (key === 'menu') picker();
    if (key === 'phase' || key === 'single') {
      chain = key === 'phase';
      if (chain) battery = null;
      duty = null;
      picker()
    }
    if (key === 'start' || key === 'free') {
      free = key === 'free';
      firstIndex = chain && !free ? starts.findLast(i => i <= index) : index;
      firstSlot = slot;
      firstDuty = duty;
      restart()
    }
    if (key === 'retry') restart();
    if (key === 'act') act = true;
    if (key === 'jump') hero.buffer = .16
  });
  on(window, 'keydown', e => {
    if (e.code === 'Escape') exit();
    if (e.code === 'KeyR' && !e.repeat && hero && role >= 0 && (active || !el('[data-key=start]'))) restart();
    if (!active) return;
    keys.add(e.code);
    if (e.code === 'Space') {
      hero.buffer = .16;
      e.preventDefault()
    }
    if (e.code === 'KeyE' && !e.repeat) act = true
  });
  on(window, 'keyup', e => keys.delete(e.code));
  on(window, 'blur', () => keys.clear());
  for (const node of [canvas, el('[data-key="stick"]')]) {
    let anchor;
    on(node, 'pointerdown', e => {
      node.setPointerCapture(e.pointerId);
      anchor = [e.clientX, e.clientY, yaw]
    });
    on(node, 'pointermove', e => {
      if (!anchor) return;
      if (node === canvas) yaw = anchor[2] - (e.clientX - anchor[0]) * .009;
      else {
        stick[0] = (e.clientX - anchor[0]) / 32;
        stick[1] = (e.clientY - anchor[1]) / 32
      }
    });
    on(node, 'lostpointercapture', () => {
      anchor = null;
      stick.fill(0)
    })
  }
  on(canvas, 'wheel', e => {
    e.preventDefault();
    zoom = Math.max(12, Math.min(95, zoom + e.deltaY * .04))
  });
  picker();
  return (i, job) => {
    duty = null;
    if (i != null) {
      index = i;
      battery = null;
      chain = false
    }
    if (job != null) role = job;
    picker()
  }
}
