import {
  task,
  nearLine,
  distance,
  shift
} from './rules.js?v=2';
import {
  contact,
  timeline
} from './hazards.js';
export function phasesFor(key, rows) {
  const starts = {
    '2902-15': [0, 6, 9],
    '2902-16': [0, 5, 9],
    '2903-15': [0, 4, 7],
    '2903-16': [0, 3, 7],
    '2904-15': [0, 4, 7],
    '2904-16': [0, 3, 6],
    '2905-15': [0, 4, 7],
    '2905-16': [0, 3, 6],
    '2906-15': [0, 4],
    '2906-16': [0, 3, 6],
    '2907-15': [0, 4],
    '2907-16': [0, 5],
    '2908-15': [0, 5, 7],
    '2908-16': [0, 3, 6, 9],
    '2909-15': [0, 3, 7, 11, 14],
    '2909-16': [0, 4, 8, 13, 16],
    '2910-15': [0, 5, 9],
    '2910-233': [0, 3, 6]
  } [key];
  return rows.flatMap((r, i) => starts.includes(i) || !!r.实战 !== !!rows[i - 1]?.实战 ? [i] : []);
}
export function batteries(D) {
  const out = [];
  for (const load of D.ammo || []) {
    const [a, b, actor, id] = load;
    const ready = D.ready.find(r => Math.abs(r[1] - b) <= 2);
    if (!ready) continue;
    const [name, spell] = ({
      1309276: ['盾筒', 1308949],
      1309278: ['巨型炮弹', 1309014],
      1309262: ['破界炮弹', 1309011]
    })[id];
    const shot = D.shots.find(([m, j, q]) => m >= b && j === ready[2] && q === spell && m - b < 30000);
    if (!shot) continue;
    const end = spell === 1309014 ? D.shots.find(([m, j, q]) => m >= shot[0] && j === ready[2] && q === 1309958)?.[0] :
      (spell === 1309011 ? D.blast : D.protect).filter(([m]) => m >= shot[0]).sort((x, y) => x[0] - y[0])[0]?.[0];
    if (end && end - shot[0] < 8000) out.push({
      name,
      load,
      ready,
      shot,
      end,
      actor,
      span: [
        [a - 2500, end + 3000]
      ]
    });
  }
  return out.sort((x, y) => x.shot[0] - y.shot[0])
}
export function intervals(D, row, index, battery, carry) {
  if (battery) return battery.span;
  if (!row.实战) return [D.chapters.find(x => x[0] === 600000 + index * 15000).slice(0, 2)];
  const span = row.实战.map(r => r.slice());
  if (row.技能 === '恶毒回响') {
    const wave = D.fx.find(([a, b, q, k]) => k === '回响' && a <= span[0][0] && b >= span[0][0]);
    if (wave && carry?.wave?.id !== wave[0]) span[0][0] = wave[0] - 1500;
  }
  return span;
}
export function assignedTo(D, row, span, i) {
  const [a, b] = span[0], skill = row.技能;
  const spells = {
    '晶体投掷': 1308553,
    '撕裂尖刺': 1310960,
    '饥渴：星辰': 1327119,
    '饥渴：微粒': 1327136,
    '封锁': 1321541,
    '暗黑系索': 1335607,
    '宇宙碰撞': 1308158
  };
  if (skill === '贪噬幻影') return i === (D.sim ? 7 : D.roles.indexOf(2));
  if (skill === '幽影坍缩') return i === 7;
  return [...D.marks, ...D.echo || []].some(([l, h, q, j]) => q === spells[skill] && i === j && l <= b && h >= a)
}
export function duties(skill, role, battery, marked = false) {
  if (battery) return role === 3 ? ['治疗护送', '搬运'] : role === 0 ? ['掩护', '搬运'] : ['搬运', '掩护'];
  if (['幽影坍缩', '星界燃烬'].includes(skill)) return role === 3 ? ['驱散', '隔离'] : ['隔离'];
  if (skill === '暗黑系索') return ['断索'];
  if (skill === '封锁') return ['解网'];
  if (['音波冲击', '不谐鸣响', '活体水晶', '信念之锤', '泰坦矩阵', '眩光'].includes(skill))
    return role === 0 ? ['换嘲'] : role === 3 ? ['援护'] : ['侧翼'];
  if (['巨型泰坦炮弹', '护盾弹药筒'].includes(skill)) return role === 3 ? ['援护'] : role === 0 ? ['侧翼'] : ['搬运'];
  return [marked ? '点名处理' : '本职行动'];
}
export function training({
  D,
  art,
  entry,
  index,
  slot,
  role,
  free = false,
  carry,
  battery,
  duty
}) {
  const row = () => entry,
    sub = slot === D.roles.length,
    assigned = i => assignedTo(D, entry, span, i);
  let span, spanIndex, elapsed, hero, game, team = carry?.D === D ? carry.team : [],
    done = false;
  span = intervals(D, entry, index, battery, carry);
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
  const skill = battery ? '巨型泰坦炮弹' : row().技能;
  const required = {
    '巨型泰坦炮弹': 1309278,
    '护盾弹药筒': 1309276
  } [skill];
  const ammo = battery?.load || D.ammo?.filter(([a, b, i, q]) => (!required || q === required) && a <= span[0][1] && b >= time -
      15000)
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
  const wave = D.fx?.find(([a, b, q, k]) => k === '回响' && a <= span[0][1] && b > time);
  const web = D.echo?.filter(([a, b, q]) => q === 1321541 && a <= span[0][1] && b >= time) || [];
  if (skill === '回响突袭' || skill === '恶毒回响') {
    actual.waveCenter = wave ? art.unit(0, wave[0]) : bossAt;
    actual.waveRange = D.sim ? 31 : D.map.radius - 6;
  }
  const hazards = timeline(D, art, time, span.at(-1)[1]);
  if (['辉光升腾', '贪婪的影魔', '灾厄预兆', '蜂拥', '净化共鸣'].includes(skill)) {
    const arrival = D.adds.map(tr => art.actorPose(tr, Math.min(span[0][1], time + 4500))).filter(p => !p.stale && p.hp);
    if (arrival.length) actual.goal = arrival.sort((a, b) => distance(a, hero) - distance(b, hero))[0]
  }
  actual.slot = slot;
  actual.duty = duty || duties(skill, role, battery, actual.marked)[0];
  actual.anchors = [];
  actual.inWeb = skill === '暗黑系索';
  if (actual.duty === '驱散') {
    const v = D.sim ? 7 : D.roles.findIndex((r, i) => i && i !== slot && r === 2 && !art.unit(i, time).stale && art.unit(i, time)
      .hp);
    actual.patient = v;
  }
  actual.battery = battery;
  actual.wave = wave && carry?.wave?.id === wave[0] ? carry.wave : {
    id: wave?.[0]
  };
  actual.waveEvent = wave;
  if (battery) {
    actual.goal = actual.payload;
    actual.deadline = battery.load[1];
    actual.cover = actual.cover || gun;
  }
  actual.network = [...D.echo || [], ...D.marks].filter(([a, b, q]) => [1319895, 1335607, 1326106].includes(q) && a < span[0][
    1] && b >= time);
  game = task(skill, role, index, hero, bossAt, place, actual);
  game.hp = carry?.hp ?? 100;
  const removed = carry?.removed || new Set();
  // 炮位专项仅延长接取和搬运操作时间。发射、命中段按一倍速推进。
  const approach = battery ? distance(hero, actual.payload || game.target) / 6 + 2 : 0;
  const transport = battery ? distance(actual.payload || game.target, gun) / 6 + 3 : 0;
  const seconds = battery ? approach + transport + (span[0][1] - battery.load[1]) / 1000 : Math.max(10, skill === '险恶遮盖' ?
    distance(hero, bossAt) / 5 + 9 : 0, skill === '深渊领域' ? 5 / Math.max(.12,
      actual.release) : 0, actual.cutEnd ? (distance(hero, game.target) / 6 + 2) / actual.cutEnd : 0, distance(hero, game
      .target) / 6 + 5, actual.matrix ? distance(hero, actual.matrix) / 5 + 7 : 0, total / 1000, skill === '暮光处决' ? 25 /
    .81 : 0, gun ? (distance(hero, actual.payload || hero) + distance(actual.payload || hero, gun) + distance(gun, actual
      .cover || gun)) / 6 + 10 : 0, matrix ? distance(hero, actual.matrix) / 6 + 8 : 0);
  let last = time,
    previousCut = 0;

  function step(dt, {
    dx = 0,
    dz = 0,
    yaw = 0,
    act = false,
    jump = false
  } = {}) {
    if (done) throw Error('本段已结束');
    if (jump) hero.buffer = .16;
    elapsed += dt;
    const u = Math.min(1, elapsed / seconds);
    let remain = total * u,
      j = 0;
    if (battery) {
      const [a, b] = battery.load;
      remain = elapsed <= approach ? (a - time) * elapsed / approach :
        elapsed <= approach + transport ? a - time + (b - a) * (elapsed - approach) / transport :
        Math.min(total, b - time + (elapsed - approach - transport) * 1000)
    }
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
    actual.now = t;
    actual.previous = last;
    last = t;
    if (j !== previousCut) {
      actual.previous = t;
      previousCut = j
    }
    art.move(hero, dx, dz, yaw, dt * (game.slow ? .5 : 1));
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
    actual.poses = poses;
    if (actual.duty === '断索' && !actual.anchors.length) {
      for (const [a, b, q, i] of actual.network) {
        if (q !== 1335607 || i < 1) continue;
        const source = art.unit(i, a);
        if (source.stale) continue;
        const center = i === slot ? {
          ...hero
        } : source;
        const options = Array.from({
          length: 12
        }, (_, k) => shift(center, Math.sin(i * 2 + k * .524) * 14, Math.cos(i * 2 + k * .524) * 14));
        const destination = options.find(v => art.onFloor(v.x, v.z) && actual.anchors.every(o => !o.destination || distance(v, o
          .destination) > 2));
        actual.anchors.push({
          i,
          source: center,
          destination
        })
      }
    }
    if (actual.patient != null) {
      const patient = poses[actual.patient];
      actual.victim = patient && !patient.stale && patient.hp ? patient : game.target;
    }
    game.tick(dt, u, act, objects, allies);
    hazards(t, objects);
    applyContacts(hero, allies, objects, game, dt);
    if (game.hp <= 0) game.failed = '生命耗尽 · ' + game.hit;
    if (allies.length > 1 && allies.every(p => !p.hp)) game.failed = '队员全部倒下 · 团灭';
    for (let i = 1; i < poses.length; i++) {
      const p = poses[i];
      if (i === slot || p.stale) continue;
      if (p.hp) {
        const tether = actual.anchors.find(x => x.i === i);
        const dest = tether?.destination ? tether.destination : i === actual.patient ? game.target : game.rally && allies.indexOf(
          p) < 4 ? shift(game.rally, Math.sin(i * 2) * 2, Math.cos(i * 2) * 2) : targets[i];
        steer(p, dest, dt, objects, art, allies, hero);
        p.hp = Math.min(targets[i].hp, p.hp)
      }
      team[i] = p;
    }
    done = !!game.failed || u >= 1;
    return {
      objects,
      t,
      u,
      j,
      poses,
      cast,
      elapsed,
      done
    };
  }

  function next() {
    if (game.cleared) removed.add(game.cleared.x + ':' + game.cleared.z);
    return {
      slot,
      hero,
      hp: game.hp,
      team,
      D,
      removed,
      wave: actual.wave
    }
  }
  return {
    step,
    next,
    game,
    hero,
    seconds,
    actual,
    span,
    skill
  }
}

function steer(p, dest, dt, objects, art, allies, hero) {
  const speed = 8 * dt,
    angle = Math.atan2(dest.x - p.x, dest.z - p.z);
  const risks = objects.filter(o => !o.good && o.exempt !== p && o.b !== p && !o.link);
  const near = [hero, ...allies].filter(v => v !== p && distance(v, p) < 3);
  const cost = q => distance(q, dest) + near.reduce((s, v) => s + Math.max(0, 1.15 - distance(q, v)) * 3, 0) + risks.reduce((s,
    o) => {
      if (!contact(q, o)) return s;
      const gap = o.b ? nearLine(q, o.p, o.b) : o.rim ? Math.abs(distance(q, o.p) - o.r) : distance(q, o.p);
      return s + (o.live ? 14 : 5) * (1 + Math.max(0, (o.w ?? o.r) - gap))
    }, 0);
  let best = p,
    score = cost(p);
  for (const turn of [0, 1, -1, 2, -2, 3]) {
    const length = turn ? speed : Math.min(speed, distance(p, dest));
    const q = shift(p, Math.sin(angle + turn) * length, Math.cos(angle + turn) * length);
    const n = cost(q);
    if (n < score && art.onFloor(q.x, q.z)) {
      best = q;
      score = n
    }
  }
  p.speed = distance(p, best) / speed;
  if (p.speed > .1) p.yaw = Math.atan2(best.x - p.x, best.z - p.z);
  Object.assign(p, best)
}
export function applyContacts(hero, allies, objects, game, dt) {
  for (const p of [hero, ...allies]) {
    for (const a of objects) {
      if (!a.live || a.good || a.exempt === p || (a.rim || a.jump) && p.y >= .45 || !contact(p, a)) continue;
      const loss = (a.rate ?? 36) * dt;
      if (p === hero) game.hurt(loss, a.why);
      else p.hp = Math.max(0, p.hp - loss);
    }
  }
}
