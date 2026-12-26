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
test('各章节四职责存在可完成的训练路径', () => {
  let cases = 0;
  for (const file of readdirSync(dir).filter(f => f.endsWith('.bin'))) {
    const pack = JSON.parse(gunzipSync(readFileSync(new URL(file, dir))));
    pack.rows.forEach(({
      技能
    }, k) => {
      for (let role = 0; role < 4; role++) {
        const hero = p(0, 0);
        const game = task(技能, role, k, hero, p(-8, 0), place, {
          release: .6,
          marked: true
        });
        for (let j = 0; j <= 100 && !game.failed; j++) {
          let action = true;
          switch (game.type) {
            case 'store':
              hero.x = -6;
              break;
            case 'burst':
              hero.x = 技能 === '险恶遮盖' ? -8 : 7;
              hero.z = 3;
              break;
            case 'face':
              hero.x = 3;
              hero.yaw = Math.atan2(4, 3);
              break;
            case 'swap':
              hero.z = 9;
              hero.x = role === 1 ? -8 : 0;
              break;
            case 'heal':
              action = role === 3 ? j === 30 || j === 70 : j === 20 || j === 45;
              break;
            case 'push':
              hero.z = -7;
              break;
            case 'aim':
              hero.x = 22;
              hero.z = 6;
              break;
            case 'throw':
              hero.x = 10;
              hero.z = j > 60 ? 6 : 0;
              break;
            case 'recall':
              if (j) hero.z = 6;
              break;
            case 'prison':
              hero.x = j < 75 ? 7 : 24;
              break;
            case 'carry':
              hero.x = j < 40 ? 7 : -5;
              hero.z = 3;
              break;
            case 'shield':
              hero.x = j < 20 ? 20 : j < 50 ? 7 : -5;
              hero.z = j < 20 ? 6 : 3;
              break;
            case 'spread':
            case 'link':
              hero.x = -20;
              break;
            case 'lane':
            case 'wave':
            case 'dodge':
              hero.z = 16;
              break;
            default:
              hero.x = 7;
              hero.z = 3;
          }
          game.tick(game.type === 'store' ? 25 / 81 : .1, j / 100, action, [], team)
        }
        assert.equal(game.failed, undefined, file + ' ' + 技能 + ' ' + role + ' ' + game.failed);
        cases++;
      }
    })
  }
  assert.equal(cases, 788)
});
