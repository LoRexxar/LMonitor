// node --experimental-default-type=module --test botend/tests/raid_ptr_practice_test.mjs
import {
  test
} from 'node:test';
import assert from 'node:assert/strict';
import {
  gunzipSync
} from 'node:zlib';
import {
  readFileSync,
  readdirSync
} from 'node:fs';
import {
  create
} from '../../static/portal/raid3d/ptr/stage.js';
import {
  task,
  shift
} from '../../static/portal/raid3d/ptr/rules.js';
import {
  timeline,
  contact
} from '../../static/portal/raid3d/ptr/hazards.js';
const dir = new URL('../../static/portal/raid3d/ptr/', import.meta.url);
const p = (x, z) => ({
  x,
  z,
  y: 0,
  hp: 100
});
const team = [p(8, 3), p(6, 4), p(7, 2)];
const place = (x, z) => shift(p(0, 0), x, z);
test('全部分工均可进入，实战逐段检查施法、命中与替补，闲置不通关', () => {
  let total = 0,
    real = 0,
    sub = 0,
    cuts = 0;
  const files = readdirSync(dir).filter(f => f.endsWith('.bin'));
  assert.equal(files.length, 18);
  for (const file of files) {
    const pack = JSON.parse(gunzipSync(readFileSync(new URL(file, dir))));
    for (const mode of ['实战', '推演']) {
      const d = pack[mode];
      if (!d) continue;
      const art = create(d);
      pack.rows.forEach((row, k) => {
        if (!!row.实战 !== (mode === '实战')) return;
        total++;
        if (row.实战) {
          real++;
          cuts += Number(row.实战.length > 1)
        }
        const spans = row.实战 || [d.chapters.find(x => x[0] === 600000 + k * 15000).slice(0, 2)];
        for (const t of [row.锚点, row.出手].filter(Boolean)) assert(spans.some(([a, b]) => a <= t && t <= b));
        for (const [a, b] of spans) {
          const hazards = timeline(d, art, a, b);
          for (let t = a; t <= b; t += 250) {
            const objects = [];
            hazards(t, objects);
            for (const o of objects) assert(contact(o.rim ? shift(o.p, o.r, 0) : o.p, o))
          }
        }
        for (let role = 0; role < 4; role++) {
          const start = spans[0][0];
          const slot = d.roles.findIndex((r, i) => r === role && art.unit(i, start).hp && !art.unit(i, start).stale);
          if (slot < 0) sub++;
          const hero = slot < 0 ? p(0, 0) : art.unit(slot, start);
          const seed = {
            ...hero
          };
          const game = task(row.技能, role, k, hero, art.unit(0, start), (x, z) => shift(seed, x, z), {
            release: .7
          });
          for (let j = 0; j <= 100; j++) game.tick(.1, j / 100, false, [], team);
          assert(game.failed, file + ' ' + row.技能 + ' ' + role)
        }
      })
    }
  }
  assert.deepEqual({
    total,
    real,
    sub,
    cuts
  }, {
    total: 197,
    real: 134,
    sub: 13,
    cuts: 6
  })
});

function run(skill, act, actual = {}, role = 2, bots = team) {
  const hero = p(0, 0),
    boss = p(-8, 0);
  const g = task(skill, role, 0, hero, boss, place, {
    release: .6,
    ...actual
  });
  for (let j = 0; j <= 100 && !g.failed; j++) {
    const input = act(j, hero);
    g.tick(skill === '暮光处决' ? 25 / 81 : .1, j / 100, input, [], bots)
  }
  return g;
}
const move = (x, z) => (j, h) => {
  Object.assign(h, p(x, z));
  return true
};
test('专属操作与逆例', () => {
  const good = (...args) => assert.equal(run(...args).failed, undefined, args[0]);
  const bad = (...args) => assert.ok(run(...args).failed, args[0]);
  good('晶体投掷', (j, h) => {
    h.x = 10;
    h.z = j > 60 ? 6 : 0
  });
  bad('晶体投掷', move(10, 0));
  good('晶体回旋', (j, h) => {
    if (j > 1) h.z = 5
  });
  good('深渊领域', (j, h) => {
    h.x = j < 75 ? 7 : 24
  });
  bad('深渊领域', move(7, 3));
  good('泰坦矩阵', move(14, 0), {
    matrix: p(4, 0)
  });
  bad('泰坦矩阵', move(14, 10), {
    matrix: p(4, 0)
  });
  good('虚爪猛击', move(0, 9), {}, 0);
  good('虚爪猛击', move(0, 9), {}, 3);
  good('巨型泰坦炮弹', (j, h) => {
    h.x = j < 20 ? 7 : 16;
    return true
  }, {
    payload: p(7, 0),
    gun: p(16, 0),
    ammo: '巨型炮弹'
  });
  bad('护盾弹药筒', (j, h) => {
    h.x = j < 20 ? 7 : 16;
    return true
  }, {
    payload: p(7, 0),
    gun: p(16, 0),
    ammo: '盾筒'
  }, 2, []);
  good('贪噬幻影', move(7, 3), {
    marked: true
  });
  bad('贪噬幻影', move(7, 3), {
    marked: false
  });
  good('幽影坍缩', move(-17, 0));
  bad('幽影坍缩', move(-12, 0));
  good('寂静湮灭', move(7, 3));
  good('饥渴：星辰', move(7, 3));
  bad('饥渴：微粒', move(7, 3));
  good('反应堆护盾', (j, h) => {
    h.x = j < 20 ? 20 : j < 50 ? 7 : -5;
    h.z = j < 20 ? 6 : 3;
    return true
  });
  bad('反应堆护盾', move(7, 3));
  good('恒星坍缩', move(7, 3));
  bad('恒星坍缩', move(7, 3), {}, 2, team.slice(0, 2));
  good('心灵折磨', (j, h) => {
    h.x = 3;
    h.yaw = Math.atan2(4, 3)
  });
  good('暮光处决', () => true);
  bad('暮光处决', j => j < 4);
  good('天启', move(7, 3));
  good('音波冲击', move(22, 6));
  bad('音波冲击', move(4, 0));
  good('恶毒回响', move(0, 14));
  bad('恶毒回响', move(3, 0));
});
import {
  applyContacts,
  training,
  phasesFor,
  batteries,
  intervals,
  assignedTo
} from '../../static/portal/raid3d/ptr/simulation.js';
import {
  distance
} from '../../static/portal/raid3d/ptr/rules.js';

function scenario(pack, index, role, options = {}) {
  const entry = pack.rows[index],
    D = pack[entry.实战 ? '实战' : '推演'],
    art = create(D);
  const span = intervals(D, entry, index, options.battery, options.carry);
  const choices = D.roles.flatMap((r, i) => {
    if (r !== role) return [];
    const a = art.unit(i, span[0][0]);
    return a.hp && !a.stale ? [i] : [];
  });
  const slot = choices.find(i => options.battery ? i === options.battery.actor : assignedTo(D, entry, span, i)) ?? choices[0] ?? D
    .roles.length;
  return training({
    D,
    art,
    index,
    entry,
    role,
    slot,
    ...options
  })
}

function drive(sim, control) {
  const {
    hero,
    seconds,
    game
  } = sim;
  let last = {
      ...hero
    },
    f;
  const dt = .1;
  for (let j = 0; j <= Math.ceil(seconds / dt); j++) {
    const cmd = control?.(sim, j * dt / seconds) || {};
    const {
      to,
      ...input
    } = cmd;
    if (to) {
      const l = distance(hero, to);
      if (l > .55) {
        input.dx = (to.x - hero.x) / l;
        input.dz = (to.z - hero.z) / l
      }
    }
    f = sim.step(dt, input);
    if (!sim.actual.battery && game.type !== 'push') assert(distance(last, hero) <= 8 * dt + .001, '超过移动上限');
    last = {
      ...hero
    };
    if (f.done) return game.failed || '成功';
  }
  throw Error('未结束')
}

function readPack(key) {
  return JSON.parse(gunzipSync(readFileSync(new URL(key + '.bin', dir))))
}

function driveToGoal({
  game: g,
  hero: h,
  actual: a,
  skill
}, u) {
  const away = shift(g.start, 14, 14);
  const cmd = {
    act: true,
    to: g.target
  };
  switch (g.type) {
    case 'burst':
      cmd.to = skill === '险恶遮盖' ? g.origin : g.target;
      break;
    case 'dodge':
    case 'lane':
    case 'wave':
      cmd.to = away;
      break;
    case 'prison':
      cmd.to = g.title.startsWith('离开牢笼') ? away : g.target;
      break;
    case 'store':
      cmd.to = g.origin;
      break;
    case 'throw':
      cmd.to = u > a.release ? shift(g.start, -12, 15) : away;
      break;
    case 'heal':
      cmd.act = g.hp < 80 || u < .15 || u > .4 && u < .5;
      break;
    case 'aim':
      cmd.to = a.matrix || g.target;
      if (a.duty === '侧翼' || a.duty === '援护') cmd.to = shift(cmd.to, 7, 7);
      else cmd.to = shift(cmd.to, (cmd.to.x - g.origin.x) * .1, (cmd.to.z - g.origin.z) * .1);
      break;
    case 'carry':
      cmd.to = g.focus || a.payload || g.target;
      break;
    case 'cut':
      cmd.act = u > .19;
      break;
    case 'link':
    case 'spread':
      cmd.to = shift(g.start, -17, 10);
      break;
    case 'group':
    case 'soak':
      cmd.to = shift(g.target, 1, 1);
      break;
  }
  if (a.duty === '驱散') {
    cmd.act = u > .55 && g.title.endsWith(' 0');
    cmd.to = shift(g.start, -17, -10)
  }
  if (g.type === 'wave') {
    cmd.to = shift(g.start, -35, 0);
    cmd.jump = Math.abs(distance(h, a.waveCenter) - a.waveRange * (1 - Math.abs(2 * (a.waveProgress || 0) - 1))) < 4
  }
  return cmd
}
test('十八组按真实建场、角色、移动及时间窗完成，闲置失败', () => {
  const routes = {
    '2902-15': [1, 2],
    '2902-16': [1, 2],
    '2903-15': [0, 2],
    '2903-16': [0, 2],
    '2904-15': [0, 0],
    '2904-16': [0, 0],
    '2905-15': [3, 2],
    '2905-16': [2, 2],
    '2906-15': [1, 2],
    '2906-16': [3, 3],
    '2907-15': [0, 2],
    '2907-16': [3, 2],
    '2908-15': [0, 2],
    '2908-16': [10, 2],
    '2909-15': [11, 2],
    '2909-16': [14, 3],
    '2910-15': [3, 2],
    '2910-233': [0, 2]
  };
  const failures = [];
  for (const [key, [i, r]] of Object.entries(routes)) {
    const pack = readPack(key),
      sim = scenario(pack, i, r),
      idle = scenario(pack, i, r);
    const result = drive(sim, driveToGoal),
      miss = drive(idle);
    console.log(key, sim.skill, sim.actual.slot, result, miss);
    if (result !== '成功' || miss === '成功') failures.push(key);
  }
  assert.deepEqual(failures, []);
});
test('已发布双炮的二十组装填与命中链，缺少交互不得开炮', () => {
  let total = 0,
    blast = 0;
  for (const key of ['2905-15', '2905-16']) {
    const pack = readPack(key);
    for (const battery of batteries(pack.实战)) {
      total++;
      if (battery.name === '破界炮弹') blast++;
      const role = pack.实战.roles[battery.actor],
        opt = {
          battery,
          duty: '搬运'
        };
      const sim = scenario(pack, 0, role, opt);
      assert.equal(sim.actual.slot, battery.actor);
      const result = drive(sim, ({
        game: g,
        actual: a
      }) => ({
        act: true,
        to: g.action === '装填' ? a.gun : a.payload || g.target
      }));
      assert.equal(result, '成功', key + ' ' + battery.shot[0] + ' ' + result);
      assert.ok(sim.actual.now >= battery.end);
      assert.match(drive(scenario(pack, 0, role, opt)), /错过装填/);
    }
  }
  assert.deepEqual([total, blast], [20, 6])
});
test('同轮恶毒回响保留残影，单练从外波准备开始', () => {
  const pack = readPack('2910-15');
  const s = scenario(pack, 3, 2);
  assert.equal(drive(s, ({
    actual: a
  }) => ({
    dx: a.wave.shadow ? -1 : 0
  })), '成功');
  const carry = s.next();
  assert.ok(carry.wave.shadow && carry.wave.burst);
  const follow = scenario(pack, 4, 2, {
    carry
  });
  assert.equal(follow.actual.wave, carry.wave);
  assert.deepEqual(follow.span, [
    [62684, 69534]
  ]);
  const frame = follow.step(.1);
  assert(frame.objects.filter(o => o.why === '波带命中').length <= 1);
  for (const [i, a] of [
      [4, 56034],
      [7, 176058]
    ]) {
    const solo = scenario(pack, i, 2);
    assert(solo.span[0][0] < a);
    assert.equal(solo.actual.wave.id, a);
    assert.match(drive(solo), /引爆残影/);
  }
});
test('分难度编组不混合日志和推演，真实场景全职责空输入均失败', () => {
  let n = 0;
  for (const file of readdirSync(dir).filter(n => n.endsWith('.bin'))) {
    const key = file.slice(0, -4),
      pack = readPack(key),
      starts = phasesFor(key, pack.rows);
    for (let i = 0; i < pack.rows.length; i++) {
      if (i && !!pack.rows[i].实战 !== !!pack.rows[i - 1].实战) assert(starts.includes(i));
      for (let role = 0; role < 4; role++) {
        const sim = scenario(pack, i, role);
        assert.notEqual(drive(sim), '成功', key + ' ' + i + ' ' + role);
        n++
      }
    }
  }
  assert.equal(n, 788);
});
test('治疗需要观察隔离，触须需要所有队员完成断线', () => {
  for (const [key, i] of [
      ['2907-15', 7],
      ['2907-16', 8],
      ['2906-16', 3]
    ]) {
    const pack = readPack(key);
    assert.equal(drive(scenario(pack, i, 3), driveToGoal), '成功');
    assert.match(drive(scenario(pack, i, 3), () => ({
      act: true
    })), /驱散过早/);
  }
  const pack = readPack('2908-16');
  for (let r = 0; r < 4; r++) assert.equal(drive(scenario(pack, 1, r), driveToGoal), '成功');
});
test('同位置玩家与队友只受生效危险影响，叠加和跳跃判定相同', () => {
  const hero = {
      x: 1,
      z: 0,
      y: 0,
      hp: 100
    },
    ally = {
      ...hero
    },
    game = {
      hurt: n => hero.hp -= n
    };
  const floor = {
      p: {
        x: 0,
        z: 0
      },
      r: 2,
      rate: 10
    },
    wave = {
      ...floor,
      rim: true,
      rate: 20
    };
  const check = expected => {
    applyContacts(hero, [ally], [floor, wave], game, .5);
    assert.deepEqual([hero.hp, ally.hp], [expected, expected]);
  };
  check(100);
  floor.live = wave.live = true;
  check(85);
  hero.y = ally.y = .6;
  check(80);
});

// 上章按实际移动完成，额外施加可控擦伤，通过连练接口继承血量和站位。
function wounded(pack, index, role, damage) {
  const previous = scenario(pack, index - 1, role);
  previous.game.hurt(damage, '擦伤');
  assert.equal(drive(previous, driveToGoal), '成功');
  const carry = previous.next();
  const current = scenario(pack, index, role, { carry, slot: carry.slot });
  assert.equal(current.game.hp, 100 - damage);
  return current;
}

test('带伤连练按两次冲击前的减伤判定，漏开、迟开和致死均失败', () => {
  for (const [key, index, role] of [['2908-15', 3, 2], ['2906-15', 6, 1]]) {
    const pack = readPack(key);
    function run(damage, times) {
      const sim = wounded(pack, index, role, damage);
      let n = 0;
      const result = drive(sim, (s, u) => {
        const act = u >= times[n];
        if (act) n++;
        return { ...driveToGoal(s, u), act };
      });
      return [result, sim.game.hp];
    }
    assert.deepEqual(run(1, [.15, .45]), ['成功', 59]);
    for (const times of [[.15], [.32, .71], [.15, .71], [.12, .24]]) {
      const [result, hp] = run(1, times);
      assert.match(result, /任务未完成/);
      assert.equal(hp, 19);
    }
    assert.match(run(1, [])[0], /生命耗尽/);
    assert.deepEqual(run(60, [.15, .45]), ['生命耗尽 · 团队受击', 0]);
  }
});

test('带伤治疗分次抬血，致死冲击不能同帧复活', () => {
  const pack = readPack('2906-15');
  const sim = wounded(pack, 6, 3, 1);
  assert.equal(drive(sim, driveToGoal), '成功');
  assert.equal(sim.game.used, 2);
  const fatal = wounded(pack, 6, 3, 50);
  assert.match(drive(fatal, () => ({ act: true })), /生命耗尽/);
  assert.equal(fatal.game.hp, 0);
});

test('未点名按本轮投掷判定，带伤避开成功，空输入或主动走入轨迹失败', () => {
  const pack = readPack('2902-15');
  const sim = wounded(pack, 2, 2, 35);
  assert.equal(sim.actual.bystander, true);
  assert.equal(drive(sim, driveToGoal), '成功');
  assert.equal(sim.game.hp, 65);
  assert.notEqual(drive(wounded(pack, 2, 2, 35)), '成功');
  const flight = create(pack.实战).flights.find(f => f.end === pack.rows[2].出手);
  assert.match(drive(wounded(pack, 2, 2, 1), () => ({ to: flight.p })), /未避开晶体投掷路径/);
});
