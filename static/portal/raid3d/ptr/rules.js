// 原记录只决定时序和初始布置。以下距离、容错、队友补位和行动窗口是训练规则。
const plans = {
  swap: '碎骨重击 虚爪猛击 星河轰击 精神崩溃 蚀变裁决 饥饿啃袭 黑暗帝国之刃',
  spread: '撕裂尖刺 寰宇裂伤 黑暗释能 幽影坍缩 暗影之握 深渊倾注 星河披风 裂隙充能 封锁 饥渴：微粒',
  split: '增殖',
  group: '饥渴：星辰 坠落 天启 恒星坍缩 宇宙碰撞 俯冲轰炸',
  prison: '深渊领域',
  soak: '深渊冲撞 深渊突袭 裂隙撕扯 愤怨之焰 永恒细丝 末日',
  dodge: '裂地践踏 光耀洪流 碎裂坠击 躁乱跳跃 圣光之锤 崩落',
  cut: '爆炸 寂静湮灭 贪噬幻影 禁锢',
  burst: '辉光升腾 心灵灼烧 险恶遮盖 协议：锻造指令 贪婪的影魔 灾厄预兆 转储 全蚀 蜂拥 集体记忆 虚空导能器 永恒的终结 吞噬世界之魂 净化共鸣 共鸣尖啸',
  heal: '回荡猛击 星界燃烬 被遗忘者颂歌 腐蚀过载',
  lane: '幻影回响 压制力场 星辰弹片 光刃弹幕 暗影星座 黑暗闪电 弹幕射击 湮灭',
  link: '蠕动的疯狂 暗黑系索 锁定',
  push: '引力脉冲',
  aim: '泰坦矩阵 信念之锤 眩光 音波冲击 不谐鸣响 活体水晶',
  shelter: '黑暗之蚀 欧米伽光束 圣光新月 视界之门',
  carry: '巨型泰坦炮弹 护盾弹药筒 不稳定的能量 主机组件 解救',
  face: '心灵折磨',
  shield: '反应堆护盾',
  wave: '回响突袭 恶毒回响',
  store: '暮光处决',
  throw: '晶体投掷',
  recall: '晶体回旋'
};
const rules = new Map(Object.entries(plans).flatMap(([k, v]) => v.split(' ').map(s => [s, k])));
export const distance = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
export const shift = (p, x, z) => ({
  x: p.x + x,
  z: p.z + z
});
export function nearLine(p, a, b) {
  const x = b.x - a.x,
    z = b.z - a.z;
  const f = Math.min(1, Math.max(0, ((p.x - a.x) * x + (p.z - a.z) * z) / (x * x + z * z || 1)));
  return distance(p, shift(a, x * f, z * f));
}
export function plan(skill, role, chapter) {
  let type = rules.get(skill);
  if (!type) throw Error('缺少练习规则 ' + skill);
  if (type === 'split') type = role < 2 ? 'group' : 'spread';
  const radius = ({
    '深渊领域': 10,
    '宇宙碰撞': 10,
    '天启': 5,
    '俯冲轰炸': 12,
    '恒星坍缩': 6,
    '幽影坍缩': 15,
    '深渊冲撞': 10,
    '深渊突袭': 10,
    '深渊倾注': 10,
    '撕裂尖刺': 8
  })[skill] || 6;
  const titles = {
    swap: role === 0 ? '侧面接嘲，避开旧坦' : role === 3 ? '抬起换坦目标血量' : '离开坦克正面，侧翼输出',
    spread: '点名隔离 ' + radius + ' 码',
    group: '进绿圈分摊 · ' + radius + ' 码',
    prison: '十码分摊后离开牢笼淬炼',
    soak: '进入绿圈承接',
    dodge: '撤出落点',
    cut: '靠近读条目标再打断',
    burst: '锁定转火目标并连续输出',
    heal: role === 3 ? '分次抬血' : '两次伤害前开减伤',
    lane: '侧移避开红线',
    link: '拉开连线，勿穿队伍',
    push: '朝首领移动抵消推力',
    aim: skill === '信念之锤' || skill === '泰坦矩阵' || skill === '眩光' ? '引锤穿过矩阵' : '换嘲使音波穿晶',
    shelter: '进入保护区',
    carry: '取物后送到金标',
    shield: '引闪电破盾后取组件',
    wave: '避开外波，远离回程残影',
    face: '面向梦魇，保持直视',
    store: '窗口内蓄伤，落锤复算',
    throw: '引向外场，出手后侧移',
    recall: '避开晶体回程'
  };
  return {
    type,
    radius,
    title: titles[type]
  };
}
export function task(skill, role, index, hero, boss, place, actual) {
  const {
    type,
    radius,
    title
  } = plan(skill, role, index);
  const start = {
      ...hero
    },
    target = actual.goal || place(7, 3),
    second = actual.second || place(-5, 4),
    origin = {
      ...boss
    };
  const waveState = actual.wave || {};
  const state = {
    hp: 100,
    used: 0,
    ready: 0,
    progress: 0,
    hit: '',
    title,
    action: '确认',
    target,
    second,
    type,
    origin,
    start
  };
  state.hurt = (n, why) => hurt(n, why);
  let held = 0,
    impact = 0, handled = 0,
    taunt, lock, charge = 0;
  const hurt = (n, why) => {
    state.hp = Math.max(0, state.hp - n);
    state.hit = why;
    if (type === 'throw' && actual.bystander && why === '晶体投掷') {
      state.progress = 0;
      fail('未避开晶体投掷路径');
    }
  };
  const fail = reason => {
    if (!actual.free || state.hp <= 0) state.failed = reason
  };
  state.tick = (dt, u, act, objects, team) => {
    const circle = (p, r, good = false) => objects.push({
      p,
      r,
      good
    });
    const ray = (p, b, w, good = false) => objects.push({
      p,
      b,
      w,
      good
    });
    const at = (p, r) => distance(hero, p) <= r;
    const hit = (p, b, w) => nearLine(hero, p, b) <= w;
    const living = team.filter(p => !p.stale && p.hp > 0);
    const others = (p, r) => living.filter(v => distance(p, v) < r).length;
    let ok = false;
    const fire = (label, condition = true, wait = .1) => {
      state.action = label;
      if (!act || u < state.ready) return false;
      if (!condition) {
        state.hit = '位置或时机不对';
        return false
      }
      state.used++;
      state.ready = u + wait;
      state.hit = '';
      return true;
    };
    const finish = u >= 1;
    const settle = actual.settle ?? .65;
    const moving = distance(start, hero) > 2;
    state.rally = null;
    state.focus = target;
    state.avoid = null;
    const warning = (live, why, rate, jump = false) => Object.assign(objects.at(-1), {
      live,
      why,
      rate,
      jump
    });
    const handling = actual.duty;
    if (handling === '驱散' || handling === '隔离') {
      const collapse = skill === '幽影坍缩',
        r = collapse ? 15 : 6;
      const victim = handling === '隔离' ? hero : actual.victim;
      const near = living.filter(p => p !== victim && distance(p, victim) < r).length + Number(victim !== hero && at(victim,
      r));
      state.focus = victim;
      state.focusLabel = '待驱散';
      state.slow = collapse && victim === hero && !impact;
      if (!impact) {
        circle(victim, r);
        objects.at(-1).exempt = victim;
        state.title = (collapse ? '移除会击退' : '驱散附带损毁风险') + ' · 圈内其他人 ' + near;
        if (handling === '驱散') {
          if (fire('驱散', distance(hero, victim) <= 40)) {
            if (near || u < .2) fail('驱散过早 · 波及队友');
            else impact = 1;
          }
        } else if (u >= .78) {
          if (!moving || near) fail('移除时未隔离');
          else impact = 1
        }
      }
      if (impact) {
        state.title = '已安全驱散';
        state.action = '确认'
      }
      ok = impact;
    } else if (handling === '解网' || handling === '断索') {
      const dark = handling === '断索',
        net = actual.network;
      const edges = net.filter(r => r[2] === (dark ? 1335607 : 1319895));
      const begin = edges.length ? Math.min(...edges.map(r => r[0])) : actual.now;
      const connected = edges.some(r => r[3] === actual.slot);
      const endpoints = edges.map(r => actual.poses[r[3]]).filter(p => p && p !== hero && !p.stale && p.hp);
      const a = endpoints[0] || target,
        b = endpoints[1] || second,
        c = endpoints[2] || origin;
      const turn = (a, b, p) => (b.x - a.x) * (p.z - a.z) - (b.z - a.z) * (p.x - a.x);
      const cross = (a, b, c, d) => turn(a, b, c) * turn(a, b, d) < 0 && turn(c, d, a) * turn(c, d, b) < 0;
      const live = actual.now >= begin;
      state.slow = live && connected && !impact;
      state.focus = a;
      if (!live) {
        circle(hero, 6);
        state.title = '点名预警 · 分散六码';
        charge = others(hero, 6) === 0 ? 1 : 0
      } else if (!impact) {
        if (dark) {
          const anchors = actual.anchors;
          let bound = 0;
          for (const {
              i,
              source
            }
            of anchors) {
            const victim = actual.poses[i];
            if (!victim || victim.stale || !victim.hp) continue;
            if (i === actual.slot) {
              circle(source, 10);
              objects.at(-1).link = true
            }
            if (distance(source, victim) < 10) {
              bound++;
              ray(source, victim, .3);
              objects.at(-1).link = true
            }
          }
          state.title = (connected ? '断索示意' : '未点名 · 避线') + ' · 剩余连接 ' + bound;
          const safe = connected || !objects.some(o => o.b && hit(o.p, o.b, 1));
          if (!bound && moving && safe) held += dt;
          else held = 0;
        } else {
          const blocked = connected ? cross(hero, a, b, c) : nearLine(hero, b, c) < 3 || nearLine(hero, a, b) < 3;
          ray(connected ? hero : a, connected ? a : b, .32, !blocked);
          ray(b, c, .32, !blocked);
          state.title = connected ? '解网示意 · ' + (blocked ? '射线交叉' : '保持不交叉') : '未入网 · 离开射线';
          if (moving && !blocked && (!connected || charge || actual.inWeb)) held += dt;
          else held = 0;
        }
        if (held > .6) impact = 1;
        if (connected) hurt(dt * (2 + u * 5), '网络持续伤害');
      }
      if (impact) state.title = dark ? '触须已全部脱离' : '解除封锁 · 未授权访问';
      ok = impact;
    } else if (handling === '侧翼' || handling === '援护') {
      const line = actual.matrix || target;
      const end = shift(origin, (line.x - origin.x) * 1.5, (line.z - origin.z) * 1.5);
      ray(origin, end, 2);
      warning(u > .6 && u < .8, '正面冲击', 100);
      state.title = handling === '侧翼' ? '让开正面 · 侧翼输出' : '让开正面 · 治疗引导者';
      state.focus = line;
      if (fire(handling === '侧翼' ? '侧击' : '治疗', u > .25 && moving && !hit(origin, end, 2) && at(line, 40))) charge = 1;
      ok = charge && !hit(origin, end, 2);
    } else if (actual.battery) {
      const {
        load,
        shot,
        end
      } = actual.battery, now = actual.now;
      const gun = actual.gun,
        from = actual.payload || target;
      const shield = actual.ammo === '盾筒',
        push = actual.ammo === '破界炮弹';
      const cover = actual.cover || gun;
      state.focus = charge ? gun : from;
      state.title = actual.side + ' · ' + actual.ammo;
      if (handling === '搬运') {
        if (!charge) {
          circle(from, 3, true);
          state.title += ' · 取弹';
          if (fire('接取', now >= load[0] && at(from, 3), .01)) charge = 1
        } else if (charge === 1) {
          circle(gun, 4, true);
          circle(actual.other, 4);
          state.title += ' · 装填';
          if (act && at(actual.other, 4)) fail('弹种与炮位不符');
          if (fire('装填', at(gun, 4))) charge = 2;
        }
        if (now > load[1] && charge !== 2) fail('错过装填 · 火炮未就绪');
      } else {
        state.focus = cover;
        circle(cover, 12, true);
        if (fire(handling === '治疗护送' ? '保护' : '掩护', moving && now < shot[0] && at(cover, 12))) charge = 2;
        if (now >= shot[0] && !charge) fail('未及时护送')
      }
      if (charge === 2) {
        state.title += now < shot[0] ? ' · 已装填' : ' · 已发射';
        if (now >= shot[0]) ray(gun, shield ? cover : origin, .55, true);
        if (shield) {
          state.focus = cover;
          state.rally = cover;
          circle(cover, 12, true);
          state.title = '穹顶 · 保护两名队员';
          ok = now >= end && others(cover, 12) >= 2 && (handling === '搬运' || at(cover, 12))
        } else if (now >= end) {
          if (push && !impact) {
            const len = distance(hero, origin) || 1;
            const v = shift(hero, (hero.x - origin.x) * 6 / len, (hero.z - origin.z) * 6 / len);
            if (!actual.floor(v.x, v.z)) fail('破界击退出界');
            else Object.assign(hero, v);
            impact = 1
          }
          state.title = push ? '破界命中 · 稳住落点' : '巨型炮弹命中 · 壳壁移除';
          ok = true;
        }
      }
    } else switch (type) {
      case 'face': {
        const dx = target.x - hero.x,
          dz = target.z - hero.z;
        const facing = (dx * Math.sin(hero.yaw) + dz * Math.cos(hero.yaw)) > distance(hero, target) * .87;
        circle(target, 1.7, true);
        ray(hero, target, .15, facing);
        if (u > .45 && !facing) hurt(85 * dt, '背对梦魇');
        if (facing && moving) held += dt;
        else held = 0;
        ok = held > 1;
        break
      }
      case 'heal':
        if (u >= .28 && impact === 0 || u >= .66 && impact === 1) {
          impact++;
          // 先结算本次冲击，再处理按键。同帧按下不能追溯减伤。
          if (role !== 3 && charge) handled++;
          hurt(role === 3 ? 55 : charge ? 20 : 60, '团队受击');
          charge = 0;
          if (!state.hp) break;
        }
        if (role === 3) {
          if (fire('群体治疗', impact === handled + 1)) {
            state.hp = Math.min(100, state.hp + 50);
            handled++;
          }
        } else if (fire('减伤', impact < 2 && !charge)) charge = 1;
        state.title = title + ' · ' + handled + '/2' + (charge ? ' · 减伤就绪' : '');
        ok = handled === 2;
        break;
      case 'swap': {
        const tank = actual.tank || start;
        const end = shift(origin, (tank.x - origin.x) * 2, (tank.z - origin.z) * 2);
        ray(origin, end, 3);
        circle(tank, 6);
        state.focus = tank;
        Object.assign(objects.at(-2), {
          live: u > .55,
          why: '正面受击',
          rate: 95
        });
        const safe = !hit(origin, end, 3) && !at(tank, 6);
        if (role === 3) {
          if (u > .35 && !impact) {
            impact = 1;
            state.title = '坦克受伤 · 立即治疗'
          }
          if (fire('治疗坦克', impact && safe && at(tank, 35))) taunt = true;
          if (u > .85 && !taunt) fail('倒坦 · 治疗未到');
        } else if (fire(['换嘲', '侧击', '远射'][role], safe && u > .32 && u < .86 && at(origin, [18, 10, 42][role]))) taunt = true;
        if (taunt && role === 0) {
          ray(origin, hero, .5, true);
          state.title = '已接嘲 · 正面远离队友'
        }
        ok = taunt && safe;
        break
      }
      case 'cut':
        circle(target, 5, true);
        if (skill === '贪噬幻影' && !actual.marked) {
          state.title = role === 3 ? '未点名 · 支援被点队员' : '未点名 · 远离幻影，不抢断';
          if (act && at(target, 5)) fail('未被点名，无法打断');
          if (role === 3 && fire('治疗点名', !at(target, 5) && at(target, 25))) charge = 1;
          ok = moving && !at(target, 7) && (role !== 3 || charge);
          break
        }
        if (skill === '贪噬幻影') {
          state.title = '训练点名 · 仅本人可断亮圈幻影';
          circle(second, 2);
          if (act && at(second, 2)) fail('误断他人幻影');
        }
        if (!state.interrupt) {
          const open = actual.cutOpen ?? .18,
            close = actual.cutEnd ?? .9;
          if (actual.cutEnd) state.title = u < open ? '靠近施法者 · 等起手' : '读条中 · 立即打断';
          if (fire('打断', at(target, 5) && u >= open && u < close && (skill !== '贪噬幻影' || actual.marked))) state.interrupt =
            true;
          if (u >= close && !state.interrupt) fail('训练中未打断 · 团灭');
        }
        if (state.interrupt && skill === '寂静湮灭') {
          circle(second, 3);
          circle(place(2, -6), 3);
          state.title = '分裂 · 避开两处落点';
          for (const o of objects.slice(-2)) Object.assign(o, {
            live: true,
            rate: 80,
            why: '分裂命中'
          })
        }
        if (state.interrupt) state.action = '确认';
        ok = state.interrupt;
        break;
      case 'carry':
      case 'shield': {
        const gun = actual.gun || second,
          from = actual.payload || target;
        state.focus = charge ? gun : from;
        state.focusLabel = charge ? (actual.side || '交付') : type === 'shield' && !lock ? '护盾' : actual.ammo || '拾取';
        if (!charge) circle(from, 3, true);
        circle(gun, 4, true);
        ray(from, gun, .25, true);
        if (actual.other) {
          circle(actual.other, 4);
          if (charge === 1 && act && at(actual.other, 4)) fail('弹种与炮位不符')
        }
        if (actual.ammo) state.title = actual.ammo + (charge ? ' · 送到' + actual.side : ' · 接取弹药');
        if (type === 'shield' && !lock) {
          ray(origin, hero, 2);
          state.title = '穿过护盾后引雷';
          if (fire('引雷', nearLine(from, origin, hero) <= 2 && !at(from, 2))) lock = true;
        } else if (!charge) {
          if (fire(type === 'shield' ? '取组件' : actual.ammo || '拾取', at(from, 3))) charge = 1;
        } else if (charge === 1 && fire(actual.gun ? '装填发射' : '交付', at(gun, 4))) charge = 2;
        if (charge === 2) {
          held += dt;
          state.action = '确认';
          if (actual.ammo === '盾筒') {
            const cover = actual.cover || gun;
            state.rally = cover;
            state.focus = cover;
            state.focusLabel = '穹顶';
            circle(cover, 12, true);
            state.title = '穹顶 · 保护至少两名队员';
            ok = others(cover, 12) >= 2 && at(cover, 12)
          } else {
            ray(gun, origin, .7, true);
            ok = held >= (actual.gun ? 2 : .2);
            state.title = !actual.gun ? '组件已交付' : !ok ? '发射中' : actual.ammo === '破界炮弹' ? '破界击退' : '炮弹命中 · 壳壁移除';
          }
        }
        break
      }
      case 'aim': {
        const crystal = actual.matrix || target;
        state.focus = crystal;
        circle(crystal, 2, true);
        ray(origin, hero, .8, true);
        const aimed = nearLine(crystal, origin, hero) <= 2 && distance(origin, hero) > distance(origin, crystal);
        const sonic = ['音波冲击', '不谐鸣响', '活体水晶'].includes(skill);
        const command = role === 0 ? '换嘲' : role === 3 ? '援护坦克' : sonic ? '引导穿晶' : '引锤';
        if (fire(command, u > .15 && aimed)) taunt = true;
        ok = taunt && aimed;
        if (ok) {
          state.title = sonic ? '音波穿晶 · 免疫解除' : '信念之锤 · 消除矩阵';
          state.cleared = crystal;
        }
        break
      }
      case 'wave': {
        const f = actual.waveProgress ?? u,
          center = actual.waveCenter || shift(start, 0, -10);
        const r = (actual.waveRange || 16) * (1 - Math.abs(2 * f - 1));
        if (f > 0 && f < 1) {
          objects.push({
            p: center,
            r,
            rim: true,
            live: true,
            jump: true,
            why: '波带命中',
            rate: 85
          });
          if (f < .5 && !waveState.shadow && Math.abs(distance(hero, center) - r) < 1.2 && hero.y < .45)
            waveState.shadow = {
              ...hero
            };
        }
        const shadow = waveState.shadow;
        if (shadow && !waveState.burst) {
          circle(shadow, 4);
          state.title = '残影已留下 · 立即离开';
          if (f >= .5 && r <= distance(center, shadow)) {
            waveState.burst = true;
            waveState.explosion = actual.now;
            if (at(shadow, 4)) fail('回波引爆残影');
          }
        }
        if (waveState.burst && actual.now - waveState.explosion < 700) circle(shadow, 4);
        if (f >= 1) state.title = waveState.burst ? '残影已引爆 · 保持安全' : '回波结束 · 未留影';
        ok = moving && (!shadow || !at(shadow, 4));
        break
      }
      case 'link':
      case 'spread':
        if (skill === '封锁' && actual.bystander) {
          state.title = '未点名 · 避开封锁网';
          let safe = true;
          for (const p of actual.web || []) {
            circle(p, 6);
            if (at(p, 6)) safe = false
          }
          ok = moving && safe;
          break
        }
        state.avoid = {
          p: hero,
          r: radius
        };
        circle(hero, radius);
        ray(start, hero, .22);
        ok = distance(hero, start) >= radius && others(hero, radius) === 0;
        break;
      case 'group':
      case 'prison':
      case 'soak':
      case 'shelter': {
        const r = type === 'soak' && !skill.startsWith('深渊') ? 3 : radius;
        const point = actual.soak || target;
        if (type === 'group' || type === 'prison' || skill.startsWith('深渊')) state.rally = point;
        state.focus = point;
        if (role === 3 && state.rally && fire('覆盖分摊', at(point, r))) charge = 1;
        circle(point, r, true);
        const count = others(point, r) + Number(at(point, r));
        const enough = !state.rally || count >= (skill === '恒星坍缩' ? 4 : 3) && (role !== 3 || charge);
        if (state.rally) state.title = title + ' · ' + count + '人';
        if (moving && at(point, r) && enough) held += dt;
        if (skill === '天启' && u >= .78 && !impact) {
          impact = 1;
          if (!enough || !at(point, r)) fail('天启落地未分摊 · 团灭')
        }
        if (type === 'prison' && u >= settle && !impact) {
          impact = at(point, r) && enough && moving ? 1 : -1;
          if (impact < 0) fail('十码分摊不足 · 牢笼未破');
        }
        if (type === 'prison' && impact === 1 && held > .65) {
          state.title = '离开牢笼 · 淬炼';
          ok = !at(point, r)
        } else ok = type !== 'prison' && moving && at(point, r) && enough && held > .45;
        break
      }
      case 'push': {
        const p = place(0, -7);
        circle(p, 5, true);
        if (u > settle && u < settle + .32) {
          const len = distance(start, p) || 1;
          const landing = shift(hero, (start.x - p.x) * dt * 4 / len, (start.z - p.z) * dt * 4 / len);
          if (!actual.floor || actual.floor(landing.x, landing.z)) Object.assign(hero, landing);
        }
        ok = moving && at(p, 5);
        break
      }
      case 'throw':
      case 'recall': {
        const f = actual.release;
        if (actual.bystander) {
          state.title = '未点名 · 避开投掷路径';
          ok = moving && !state.failed;
          break
        }
        if (!lock && (type === 'recall' || u >= f)) lock = {
          ...hero
        };
        const p = lock || hero,
          dx = p.x - origin.x,
          dz = p.z - origin.z;
        const wall = actual.flight?.wall || shift(origin, dx * 3, dz * 3);
        if (actual.flight && !impact && type === 'throw') {
          const {
            p,
            v
          } = actual.flight;
          const angle = Math.atan2(hero.x - p.x, hero.z - p.z);
          const x = Math.sin(angle),
            z = Math.cos(angle),
            dot = x * p.x + z * p.z;
          const length = Math.sqrt(Math.max(0, 56 * 56 - p.x * p.x - p.z * p.z + dot * dot)) - dot;
          Object.assign(wall, shift(p, length * x, length * z));
          v.x = hero.x;
          v.z = hero.z;
          if (lock) impact = 1
        }
        state.focus = origin;
        ray(actual.flight?.p || origin, wall, 1.8, !lock);
        if (!actual.flight && lock && u > f + .05 && hit(origin, wall, 1.8)) hurt(dt * 62, '晶体命中');
        ok = moving && lock && !hit(actual.flight?.p || origin, wall, 1.8) && (type === 'recall' || distance(lock, start) >
          2 &&
          distance(origin, lock) > 8 && others(lock, 3) === 0);
        break
      }
      case 'dodge':
      case 'lane': {
        const p = shift(start, -14, 0),
          b = shift(start, 14, 0);
        if (type === 'lane') ray(p, b, 3);
        else circle(start, 7);
        ok = type === 'lane' ? !hit(p, b, 3) : !at(start, 7);
        warning(u > settle, '未撤离', 95, true);
        break
      }
      case 'store': {
        const time = u * 25 / .81;
        const range = role < 2 ? 7 : 36;
        state.focus = origin;
        circle(origin, range, true);
        if (time < 25) {
          if (fire('爆发', at(origin, range), .16)) charge = 3;
          if (at(origin, range)) held += dt * (charge > 0 ? 3 : 1);
          charge = Math.max(0, charge - dt);
          state.title = '蓄伤 ' + Math.ceil(25 - time) + '秒 · 训练伤害 ' + Math.floor(held);
        } else {
          impact = Math.floor(held);
          state.title = '落锤复算 ' + impact + ' + ' + impact;
        }
        ok = impact >= 32;
        break
      }
      case 'burst': {
        const range = role < 2 ? 5 : 22;
        const add = ['贪婪的影魔', '辉光升腾', '灾厄预兆', '蜂拥', '净化共鸣'].includes(skill);
        const shield = skill === '险恶遮盖';
        if (shield) state.focusLabel = '险恶遮盖';
        const label = shield ? '破盾' : add ? '转火增援' : '压制读条';
        const command = role === 3 ? '支援治疗' : role === 0 && add ? '接怪' : label;
        const source = shield ? origin : target;
        state.focus = source;
        circle(source, range, true);
        if (fire(command, u < .87 && at(source, range), .14)) charge += role === 3 ? 26 : 22;
        // 自动攻击与主动技能都计入练习目标，单靠自动攻击无法解除威胁。
        if (at(source, range) && u < .87) held = Math.min(40, held + dt * 7);
        const left = Math.max(0, Math.ceil(100 - charge - held));
        if (left && u > .87) fail(label + '超时 · 团灭');
        state.title = label + ' · ' + command + ' · 剩余威胁 ' + left + '%';
        ok = left === 0;
        break
      }
    }
    if (state.hp <= 0) fail('生命耗尽 · ' + state.hit);
    state.progress = ok ? 1 : 0;
    if (!actual.free && finish && !ok && !state.failed) fail(state.title + ' · 任务未完成');
  };
  return state;
}
