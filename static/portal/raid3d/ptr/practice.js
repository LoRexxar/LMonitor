import * as T from '../three.module.min.js';
import {
  create
} from './stage.js';
import {
  contact,
  timeline
} from './hazards.js';
import {
  task,
  plan,
  distance,
  shift
} from './rules.js';
const jobs = ['坦克', '近战', '远程', '治疗'];
const phases = {
  2902: [0, 6, 9],
  2903: [0, 4],
  2904: [0, 4],
  2905: [0, 4],
  2906: [0, 4],
  2907: [0, 4],
  2908: [0, 4, 7],
  2909: [0, 4, 10, 14],
  2910: [0, 5]
};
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
    scene, art, D, rigs, units, fx, zones, bars, hero, game, span, elapsed, spanIndex, frames, raf, previous, act, active =
    false,
    yaw = 0,
    zoom = 31,
    team = [],
    end, attacks = 0;
  let firstIndex, firstSlot, carry, overview = false,
    count = 0;
  const mark = (...args) => zones[count++]?.show(...args);

  function windowFor(i) {
    const r = data.rows[i];
    return r.实战 || [D.chapters.find(x => x[0] === 600000 + i * 15000).slice(0, 2)]
  }

  function assigned(i) {
    const [a, b] = windowFor(index)[0];
    const spells = {
      '晶体投掷': 1308553,
      '撕裂尖刺': 1310960,
      '饥渴：星辰': 1327119,
      '饥渴：微粒': 1327136,
      '封锁': 1321541,
      '宇宙碰撞': 1308158
    };
    if (row().技能 === '贪噬幻影') return i === (D.sim ? 7 : D.roles.indexOf(2));
    return (D.echo || D.marks).some(([l, h, q, j]) => q === spells[row().技能] && i === j && a <= h && l <= b);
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
      art = create(D)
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
    clear();
    el('.pt-marker').hidden = true;
    panel.hidden = false;
    run.hidden = true;
    hud.hidden = true;
    panel.innerHTML =
      '<strong>机制练习</strong><button data-key="exit">返回观战</button><div><button data-key="phase">阶段连练</button><button data-key="single">单项练习</button></div><div class="pt-jobs"></div><select aria-label="练习章节"></select><select aria-label="指定队员"></select><p></p><small>WASD / 摇杆移动 · 拖动画面转向 · 空格跳跃 · E 行动 · 自动攻击<br>范围、训练分工与伤害为示意，青绿承接，红色避让。</small><div><button data-key="free">自由走位</button><button data-key="start">开始练习</button></div>';
    jobs.forEach((name, i) => {
      const b = document.createElement('button');
      b.textContent = name;
      b.dataset.job = i;
      b.setAttribute('aria-pressed', role === i);
      el('.pt-jobs').append(b)
    });
    el('[data-key="phase"]').setAttribute('aria-pressed', chain);
    el('[data-key="single"]').setAttribute('aria-pressed', !chain);
    const [pick, actors] = panel.querySelectorAll('select');
    const starts = phases[boss.k];
    end = chain ? (starts.find(i => i > index) ?? boss.rows.length) : index + 1;
    data.rows.forEach((r, i) => pick.add(option((chain ? '阶段 ' + starts.filter(j => i >= j).length + ' · ' : '') + (i + 1) +
      ' ' + r.技能 + (r.实战 ? '' : ' · 推演'), i)));
    pick.value = index;
    pick.onchange = () => {
      index = +pick.value;
      picker()
    };
    selectData();
    highlight(index, role);
    const valid = role >= 0;
    for (const b of panel.querySelectorAll('[data-key=start],[data-key=free],select[aria-label=指定队员]')) b.disabled = !valid;
    if (!valid) {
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
      saved.set(key, {
        role,
        slot
      })
    };
    el('p').textContent = plan(row().技能, role, index).title + ' · ' + chapter().acts[role] + (chain ? '（练至第 ' + end + ' 项）' :
      '');
  }

  function restart() {
    index = firstIndex;
    slot = firstSlot;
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
    highlight(index, role);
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
    span = windowFor(index);
    spanIndex = 0;
    elapsed = 0;
    const total = span.reduce((v, [a, b]) => v + b - a, 0);
    const time = span[0][0],
      bossAt = art.unit(0, time);
    const alternate = shift(bossAt, role === 0 ? -5 : 5, role < 2 ? 2 : 10);
    const first = sub ? (art.onFloor(alternate.x, alternate.z) ? alternate : {
      x: 0,
      z: 0
    }) : art.unit(slot, time);
    const seed = carry && carry.D === D && art.onFloor(carry.hero.x, carry.hero.z) ? carry.hero : first;
    hero = {
      ...art.origin(),
      ...seed,
      hp: 100,
      stale: false
    };
    const place = (x, z) => {
      for (let i = 0; i < 12; i++) {
        const a = i * Math.PI / 6,
          p = shift(seed, x * Math.cos(a) - z * Math.sin(a), z * Math.cos(a) + x * Math.sin(a));
        if (art.onFloor(p.x, p.z)) return p
      }
      return shift(seed, 0, 0)
    };
    const skill = row().技能;
    const required = {
      '巨型泰坦炮弹': 1309278,
      '护盾弹药筒': 1309276
    } [skill];
    const ammo = D.ammo?.filter(([a, b, i, q]) => (!required || q === required) && a <= span[0][1] && b >= time - 15000)
      .sort((a, b) => Math.abs(time - a[0]) - Math.abs(time - b[0]))[0];
    const ready = ammo && D.ready.find(r => Math.abs(r[1] - ammo[1]) <= 2);
    const gun = ready && D.guns[ready[2]];
    const matrix = D.key === 2904 && D.objects?.flat().filter(([t, x, z]) => t >= time - 25000 && t < span[0][1] && !carry
        ?.removed.has(x + ':' + z))
      .sort((a, b) => Math.hypot(a[1] - hero.x, a[2] - hero.z) - Math.hypot(b[1] - hero.x, b[2] - hero.z))[0];
    const point = ammo && art.unit(ammo[2], ammo[0]);
    const actual = {
      free,
      floor: art.onFloor,
      marked: assigned(slot),
      payload: point && !point.stale ? point : null,
      release: row().出手 ? (row().出手 - time) / total : .55,
      gun,
      ammo: ammo?.[3] === 1309276 ? '盾筒' : ammo?.[3] === 1309262 ? '破界炮弹' : '巨型炮弹',
      matrix: matrix ? {
        x: matrix[1],
        z: matrix[2]
      } : null
    };
    if (!ammo) actual.ammo = null;
    if (row().出手) actual.settle = actual.release;
    if (skill === '音波冲击' && !D.sim) {
      const crystals = D.labels.flatMap((label, i) => label === '水晶' ? [art.unit(i + 30, row().出手 || time)] : []).filter(p => !p
        .stale && p.hp);
      actual.matrix = crystals.sort((a, b) => distance(hero, a) - distance(hero, b))[0];
    }
    if (skill === '护盾弹药筒' && D.sim) {
      actual.gun = {
        x: -10,
        z: 9
      };
      actual.ammo = '盾筒';
      actual.side = '示意炮位';
      actual.cover = actual.gun
    }
    if (gun) {
      actual.other = D.guns[1 - ready[2]];
      actual.side = ready[2] ? '西炮' : '东炮';
      const group = D.protect.filter(([a, b]) => a >= time && a <= span.at(-1)[1]).map(([a, b, i]) => art.unit(i, a)).filter(
        p => !p.stale);
      if (group.length) actual.cover = {
        x: group.reduce((n, p) => n + p.x, 0) / group.length,
        z: group.reduce((n, p) => n + p.z, 0) / group.length
      }
    }
    const tank = D.tanks.find(i => i !== slot && art.unit(i, time).hp && !art.unit(i, time).stale);
    if (tank) actual.tank = art.unit(tank, time);
    if (D.sim) {
      if (['天启', '末日', '愤怨之焰', '恒星坍缩', '主机组件', '俯冲轰炸', '坠落', '裂隙撕扯'].includes(skill)) actual.goal = {
        x: 9,
        z: 6
      };
      if (['圣光新月', '解救', '视界之门'].includes(skill)) actual.goal = {
        x: -10,
        z: 9
      };
      if (skill === '心灵折磨') actual.goal = bossAt;
      if (['音波冲击', '不谐鸣响', '活体水晶'].includes(skill)) actual.matrix = {
        x: 15,
        z: -3
      };
      if (skill === '主机组件') actual.second = bossAt;
    }
    if (skill === '贪噬幻影' && D.sim) actual.goal = art.unit(0, time);
    if (skill === '欧米伽光束' && actual.cover) actual.goal = actual.cover;
    if (skill === '宇宙碰撞' || skill === '饥渴：星辰') {
      const q = skill === '宇宙碰撞' ? 1308158 : 1327119;
      const mark = D.marks.find(([a, b, s, i]) => s === q && i !== slot && a <= span[0][1] && b >= time);
      if (mark) {
        const p = art.unit(mark[3], Math.min(mark[1], span[0][1]));
        if (!p.stale) actual.goal = p
      }
    }
    if (skill === '寂静湮灭' || skill === '爆炸') {
      const caster = D.stops.find(([a, b, q, tag, i]) => a >= time && a <= span[0][1] && tag === '打断' && [1328247, 1325658]
        .includes(q));
      if (caster) {
        actual.cutOpen = (caster[0] - time) / total;
        actual.cutEnd = (caster[1] - time) / total;
        if (caster[4] > 0) {
          const p = art.unit(caster[4], caster[0]);
          if (!p.stale) actual.goal = p
        }
      }
    }
    if (skill === '深渊冲撞' || skill === '深渊突袭' || skill === '俯冲轰炸') {
      const event = D.fx?.find(([a, b, i, tag]) => ['冲撞', '分摊'].includes(tag) && a >= time && a <= span[0][1] && i > 0);
      if (event) {
        const recipient = art.unit(event[2], event[0]);
        if (!recipient.stale) actual.goal = recipient
      }
    }
    if (skill === '封锁') {
      actual.bystander = !D.echo.some(([a, b, q, i]) => q === 1321541 && i === slot && a <= span[0][1] && b >= time);
    }
    if (skill === '晶体投掷') {
      actual.flight = art.flights.find(r => r.i === slot && r.end === row().出手);
      actual.bystander = !actual.flight;
    }
    if (skill === '晶体回旋') actual.flight = art.flights.find(r => r.back >= time && r.back <= span[0][1]);
    const wave = D.fx?.find(([a, b, q, k]) => k === '回响' && a <= span[0][1] && b > time + 200);
    const web = D.echo?.filter(([a, b, q]) => q === 1321541 && a <= span[0][1] && b >= time) || [];
    if (skill === '回响突袭' || skill === '恶毒回响') {
      actual.waveCenter = wave ? art.unit(0, wave[0]) : bossAt;
      actual.waveRange = D.sim ? 31 : D.map.radius - 6;
    }
    let lastAttack = 0;
    const hazards = timeline(D, art, time, span.at(-1)[1]);
    if (['辉光升腾', '贪婪的影魔', '灾厄预兆', '蜂拥', '净化共鸣'].includes(skill)) {
      const arrival = D.adds.map(tr => art.actorPose(tr, Math.min(span[0][1], time + 4500))).filter(p => !p.stale && p.hp);
      if (arrival.length) actual.goal = arrival.sort((a, b) => distance(a, hero) - distance(b, hero))[0]
    }
    game = task(skill, role, index, hero, bossAt, place, actual);
    game.hp = carry?.hp ?? 100;
    const removed = carry?.removed || new Set();
    const seconds = Math.max(10, skill === '险恶遮盖' ? distance(hero, bossAt) / 5 + 9 : 0, skill === '深渊领域' ? 5 / Math.max(.12,
        actual.release) : 0, actual.cutEnd ? (distance(hero, game.target) / 6 + 2) / actual.cutEnd : 0, distance(hero, game
        .target) / 6 + 5, actual.matrix ? distance(hero, actual.matrix) / 5 + 7 : 0, total / 1000, skill === '暮光处决' ? 25 /
      .81 : 0, gun ? (distance(hero, actual.payload || hero) + distance(actual.payload || hero, gun) + distance(gun, actual
        .cover || gun)) / 6 + 10 : 0, matrix ? distance(hero, actual.matrix) / 6 + 8 : 0);
    previous = performance.now();
    active = true;
    team = carry?.D === D ? carry.team : [];
    attacks = 0;

    function frame(now) {
      if (!active) return;
      const dt = Math.max(.001, Math.min(.1, (now - previous) / 1000));
      previous = now;
      elapsed += dt;
      const u = Math.min(1, elapsed / seconds);
      let remain = total * u,
        j = 0;
      while (j < span.length - 1 && remain >= span[j][1] - span[j][0]) {
        remain -= span[j][1] - span[j][0];
        j++
      }
      if (j !== spanIndex) {
        team = [];
        spanIndex = j
      }
      const t = span[j][0] + remain;
      const cast = art.cur(t);
      if (wave) actual.waveProgress = Math.max(0, Math.min(1, (t - wave[0]) / (wave[1] - wave[0])));
      const dx = +keys.has('KeyD') - keys.has('KeyA') + stick[0],
        dz = +keys.has('KeyS') - keys.has('KeyW') + stick[1];
      art.move(hero, dx, dz, yaw, dt);
      const poses = D.tracks.map((tr, i) => i === slot ? hero : art.actorPose(tr, t));
      if (sub) poses.push(hero);
      const targets = poses.map(p => ({
        ...p
      }));
      const allies = [];
      poses.forEach((p, i) => {
        if (!i || i === slot) return;
        if (p.stale || !p.hp) {
          team[i] = null;
          return
        }
        if (team[i]) Object.assign(p, team[i]);
        if (p.hp) allies.push(p)
      });
      const objects = [];
      if (skill === '封锁') actual.web = web.map(r => poses[r[3]]).filter(p => p && !p.stale);
      game.tick(dt, u, act, objects, allies);
      act = false;
      hazards(t, objects);
      for (const a of objects)
        if (!a.good && contact(hero, a)) {
          if (a.live && (!a.rim || hero.y < .45)) game.hurt(dt * 36, a.why);
        }
      if (game.hp <= 0) game.failed = '生命耗尽 · ' + game.hit;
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
      const close = game.type === 'burst'
        ? distance(hero,game.focus) <= (role<2?5:22)
        : distance(hero, poses[0]) < (role < 2 ? 8 : 40);
      if (close && elapsed >= lastAttack + 1) {
        attacks++;
        lastAttack = elapsed
      }
      for (let i = 1; i < poses.length; i++) {
        const p = poses[i],
          f = units[i];
        f.root.visible = !p.stale;
        if (i !== slot && !p.stale && p.hp) {
          const last = team[i] || {
            ...p
          };
          let dest = targets[i];
          if (game.rally && allies.indexOf(p) < 4) dest = shift(game.rally, Math.sin(i * 2) * 2, Math.cos(i * 2) * 2);
          for (const a of objects)
            if (!a.good && contact(last, a)) {
              const l = distance(last, a.p) || 1;
              dest = shift(last, (last.x - a.p.x) / l * 5, (last.z - a.p.z) / l * 5);
              if (a.b) dest = shift(last, (a.b.z - a.p.z) * .2, (a.p.x - a.b.x) * .2);
              if (a.live !== false) last.loss = (last.loss || 0) + dt * 12
            }
          const f = Math.min(1, dt * 8 / (distance(last, dest) || 1)),
            v = shift(last, (dest.x - last.x) * f, (dest.z - last.z) * f);
          if (art.onFloor(v.x, v.z)) Object.assign(last, v);
          last.hp = Math.max(0, targets[i].hp - (last.loss || 0));
          team[i] = last;
          Object.assign(p, last)
        }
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
      const center = overview ? {
        x: 0,
        z: 0
      } : shift(hero, (poses[0].x + focus.x - 2 * hero.x) / 3, (poses[0].z + focus.z - 2 * hero.z) / 3);
      const reach = overview ? D.map.radius : Math.max(...[hero, poses[0], focus].map(v => distance(v, center))) + 6;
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
        sub ? '替补' : ' ' + slot) + (actual.marked ? (skill==='贪噬幻影'?' 示意点名':' 点名') : '') + ' · ' + row().技能 + ' · ' + Math.max(0, Math.ceil(seconds -
        elapsed)) + '秒\n' + ((free ? '自由走位 · ' : '') + game.title + ' · HP ' + Math.ceil(game.hp) + ' ' + (game.hit || (game
        .progress ? '已满足' : '待处理'))) + ' · 自动攻击 ' + attacks + (cast && D.book[cast[2]] ? '\n' + D.book[cast[2]][0] +
        ' · 读条 ' + ((cast[1] - t) / 1000).toFixed(1) + '秒' : '');
      if (game.failed || u === 1) {
        active = false;
        if (!game.failed && !free && index + 1 < end) {
          if (game.cleared) removed.add(game.cleared.x + ':' + game.cleared.z);
          carry = {
            slot,
            hero,
            hp: game.hp,
            team,
            D,
            removed
          };
          index++;
          start();
          return
        }
        el('.pt-marker').hidden = true;
        run.hidden = true;
        panel.hidden = false;
        panel.innerHTML =
          '<strong></strong><p></p><button data-key="retry">重试 R</button><button data-key="menu">换分工</button><button data-key="exit">返回观战</button>';
        el('strong').textContent = game.failed ? '练习失败' : free ? '自由走位结束' : '练习完成';
        el('p').textContent = (game.failed || game.title) + ' · ' + chapter().acts[role];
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
    if (key === 'menu') picker();
    if (key === 'phase' || key === 'single') {
      chain = key === 'phase';
      picker()
    }
    if (key === 'start' || key === 'free') {
      free = key === 'free';
      firstIndex = index;
      firstSlot = slot;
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
    if (i != null) index = i;
    if (job != null) role = job;
    picker()
  }
}
