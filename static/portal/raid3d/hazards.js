// 自由走位与分工共用的训练判定。时刻均为战斗毫秒，位置来自场景自身的世界坐标采样。
// 只处理能与画面对应的技能，不把原队员的扣血、死亡、敌方血条或普通指示圈当成命中。
const distance = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
const lerp = (a, b, u) => a + (b - a) * u;
const angle = (a, b) => Math.atan2(b.x - a.x, b.z - a.z);
const radial = (p, a, r) => ({x: p.x + Math.sin(a) * r, z: p.z + Math.cos(a) * r});

function inCone(p, origin, direction, radius, halfAngle) {
  const dx = p.x - origin.x, dz = p.z - origin.z;
  const len = Math.hypot(dx, dz);
  return len <= radius && dx * Math.sin(direction) + dz * Math.cos(direction) >= len * Math.cos(halfAngle);
}

function band(p, origin, a, from, to, halfWidth) {
  const dx = p.x - origin.x, dz = p.z - origin.z;
  const along = dx * Math.sin(a) + dz * Math.cos(a);
  return from <= along && along <= to && Math.abs(dx * Math.cos(a) - dz * Math.sin(a)) <= halfWidth;
}

// 落点来自实际命中时刻，按同一落点去重，不能按日志中的受害人数重复扣层。
const impacts = {
  1294846: ['苦痛回响', 3.3],
  1284451: ['剧毒水滴', 1.88],
  1282602: ['催化胆汁', 3.68],
  1291935: ['投掷垃圾', 3],
  1292764: ['邪眼', 3],
  1289201: ['腐蚀液滴', 4],
  1286885: ['落石', 3.3],
};

export function createHazards(tracks, engine) {
  const {battle: D, level} = tracks;
  const {G, pose} = engine;
  const mythic = level === 'mythic';
  const buckets = new Map();
  const cooldown = new Map();
  let previous, poison, hp = 100, protectedUntil = -Infinity;

  function unit(id, time) {
    const rows = id >= 31 ? D.adds[id - 31] : D.tracks[id];
    return rows?.length ? pose(rows, time) : null;
  }
  function add(start, end, name, test, settings = {}) {
    const event = {start, end, name, test, ...settings};
    for (let i = Math.floor(start / 1000); i <= Math.floor(end / 1000); i++) {
      if (!buckets.has(i)) buckets.set(i, []);
      buckets.get(i).push(event);
    }
  }
  function impact(t, name, center, radius, settings) {
    if (center) add(t, t, name, p => distance(p, center) <= radius, settings);
  }
  const seen = [];
  for (const [t, source, target, spell] of D.impact || []) {
    const hit = impacts[spell];
    if (!hit) continue;
    const center = unit(target, t);
    if (!center) continue;
    const existing = seen.find(e => e.spell === spell && e.source === source &&
      Math.abs(t - e.t) < 80 && distance(e.center, center) < 1);
    if (existing) {
      existing.targets.add(target);
      continue;
    }
    const targets = new Set([target]);
    seen.push({source, spell, t, center, targets});
    // 分配给本人的水滴和胆汁是承接目标，不把按要求进圈算作走位失误。
    const soak = spell === 1284451 || spell === 1282602;
    add(t, t, hit[0], p => !(soak && targets.has(G.selected)) && distance(p, center) <= hit[1],
      {toxin: spell === 1289201});
  }
  for (const [t, spell, id] of D.hits || []) {
    if (spell === 1294846) impact(t, '苦痛回响', unit(id, t), 2.9);
  }

  const safeRings = new Map();
  if (D.key === 78) {
    for (const [start, , , , style, radius, point, , spell] of tracks.extra?.fx || []) {
      if (spell === 1310763 && style === '界' && radius > 0 && point?.length === 2 && point.every(Number.isFinite)) {
        safeRings.set(start, {center:{x:point[0], z:point[1]}, radius});
      }
    }
  }
  // 训练中按双难度原始伤害与队伍生命值划分高危正面。坦克正常承接不判死。
  const heavy = '正面由坦克承接。读条结束前移到首领侧后方。';
  for (const [a, b, q, target, source, label] of D.casts) {
    if (source < 0 || ['未完成','点名','中止'].includes(label)) continue;
    if (q === 1310763 && safeRings.has(a)) {
      // 乌拉特克：界圈特效固定显示四秒，实际读条可能只有两秒。只在读条结束结算。
      const {center, radius} = safeRings.get(a);
      add(b, b, '溃烂爆发', p => distance(p, center) > radius,
        {hint:'读条结束前进入畸体脚下的保护圈。'});
      continue;
    }
    const origin = unit(source, b);
    if (!origin) continue;
    const victim = target > 0 && unit(target, b);
    const axis = victim ? angle(origin, victim) : 0;
    const name = D.book?.[q]?.[0];
    if (victim && [1277002,1277027,1299684,1307292,1286620].includes(q)) {
      const swing = q === 1277002 || q === 1277027;
      const half = q === 1277002 ? 0.5 : q === 1277027 ? 0.83 : 0.56;
      add(b, b, name, p => inCone(p, origin, axis, swing ? 28 : 31, half), {
        lethal: q === 1277002 || q === 1299684 ? 'nonTank' : null,
        hint: heavy, tankSoak: true,
      });
    } else if (victim && q === 1296062) {
      // 三枚龟壳各自有独立轨道，预警线及尚未飞抵的部分不参与命中。
      for (const delta of [-0.39, 0, 0.39]) {
        add(b, b + 2680, name, (p, t) =>
          p.y < 1.45 && distance(p, radial(origin, axis + delta, 2 + (t - b) * 14 / 800)) <= 2.1,
          {text: '被击中'});
      }
    } else if (q === 1287072) {
      add(b, b + 12100, name, (p, t) => {
        const f = (t - b) / 12100;
        for (let i = 0; i < 7; i++)
          if (distance(p, radial(origin, i * Math.PI * 2 / 7 + f * 3.42, 3 + f * 41)) <= 3.19) return true;
      }, {period: 1000});
    } else if (q === 1294293 && label === '阶段') {
      add(a, b, name, (p, t) => band(p, unit(source, t), -0.48 + 1.94 * (t-a)/(b-a), 0, 83, 4.36),
        {toxin: true, period: 500});
    } else if (q === 1290956) {
      for (let i = 0; i < 3; i++) {
        const m = a + 2000 * i;
        add(m, Math.min(m + 2450, b), name, (p, t) => {
          const o = unit(source, t), r = (t-m) * 78 / 2450;
          return band(p, o, angle(o, {x:0,z:0}), r-0.8, r+0.8, 16.3);
        }, {toxin: true});
      }
    } else if (q === 1291478 && victim) {
      add(b, b+1000, name, (p,t) => {
        const reach = (t-b) * 43 / 1000;
        return band(p, origin, axis, Math.max(0, reach - 12.04), reach, 0.65);
      }, {toxin: true});
    } else if (q === 1296301) {
      impact(b, name, origin, 35);
    } else if (victim && [1284458,1284487,1280935].includes(q)) {
      // 单体锁定不会因为靠近坦克就传给其他玩家。
      add(b, b, name, () => G.selected === target, {tankSoak:true});
    }
  }

  const purge = D.casts.filter(c => c[2] === 1284588 && c[5] !== '未完成');
  for (const [, b, q, id] of D.marks || []) {
    const name = D.book?.[q]?.[0], o = unit(id, b);
    if (!o || b >= D.duration) continue;
    if (q === 1281913) {
      add(b, b + 2800, name, (p, time) => {
        const r = (time - b) * 0.016;
        return Math.hypot(Math.abs(p.x - o.x) - r, p.z - o.z) <= 1.45 ||
          Math.hypot(p.x - o.x, Math.abs(p.z - o.z) - r) <= 1.45;
      });
    } else if (q === 1296025) {
      impact(b, name, o, 6.3);
    } else if (q === 1290814) {
      add(b, b+38000, name, p => distance(p, o) <= 4.2, {period:1000});
    } else if ([1284471,1288297,1288260].includes(q)) {
      if (q === 1284471 && D.cleanses?.some(([m,j]) => j === id && Math.abs(m-b) < 70)) continue;
      const clear = purge.find(c => c[1] >= b)?.[1] ?? D.duration;
      // 分摊圈收束后再检查留下的地面。读条期间进入分摊圈是正确操作。
      const start = q === 1288260 ? b + 1000 : b; // 分摊结算后给承接者一秒撤离。
      add(start, clear, name, (p, t) => distance(p, o) <=
        (q === 1288260 ? 7.5 : 4.45) * Math.min(1, 0.4 + (t-b)/533), {period:1000});
    } else if (q === 1310881 || q === 1312967) {
      // 原点名者的圈不留在原轨迹上反过来炸自己。其他队员按记录中的位置引爆。
      add(b, b, name, p => id !== G.selected && distance(p, o) <= (q === 1310881 ? 15 : 5), {
        lethal: q === 1312967 && mythic ? 'nonTank' : null,
        hint: '远离其他队员脚下的绿圈，等易爆清除炸完再归队。',
      });
    }
  }
  if (D.key === 41) {
    const outside = t => !D.depth?.some(([,a,b,id]) => G.selected === id && t >= a && t <= b);
    add(0, D.duration, '盘魂之井', (p,t) =>
      outside(t) && Math.hypot(p.x,p.z) < (mythic ? 5.92 : 7.45), {period:1000});
    if (mythic) {
      tracks.events.rend.forEach(([, , b], i) => add(b, D.duration, '潜藏的教徒', (p,t) =>
        outside(t) && distance(p, engine.orbit(i,t)) <= tracks.refined.radius * Math.min(1,(t-b)/350),
        {period:1000}));
    } else {
      const pools = D.aux.filter(r => r[1] === 1287434 && r[2] === 'removedebuff');
      pools.forEach(([b,,,,id], i) => {
        const o = unit(id,b), path = D.orbit.paths[i];
        if (!path?.length || !o) return;
        add(b, D.duration, '潜藏的教徒', (p,t) => {
          const u = Math.min((t-b) / D.orbit.dt, path.length-1), j = Math.floor(u);
          const a = path[j], e = path[j+1] || a;
          const r = Math.hypot(o.x,o.z) + lerp(a[1],e[1],u-j);
          const theta = Math.atan2(o.z,o.x) + lerp(a[0],e[0],u-j);
          return Math.hypot(p.x - r*Math.cos(theta),p.z - r*Math.sin(theta)) <= D.orbit.radius;
        }, {period:1000});
      });
    }
  }
  // 乌拉特克两场录像使用不同的网格，实体均从渲染器读取，预告不造成伤害。
  const waves = [];
  for (const wave of engine.waves || []) {
    const {m,p:o,a,speed,width} = wave;
    if (!(speed > 0)) continue;
    const end = Math.min(D.duration,wave.end ?? m + 109000 / speed);
    const touches = wave.touches || ((p,t) => {
      const lateral = (p.x-o.x)*Math.cos(a) - (p.z-o.z)*Math.sin(a);
      const along = (p.x-o.x)*Math.sin(a) + (p.z-o.z)*Math.cos(a);
      // effects.js 的前墙与尾流方块宽度不同。边缘及接缝处检查实际覆盖的相邻列。
      const first = Math.max(-width, Math.ceil((lateral-0.62)/1.12));
      const last = Math.min(width, Math.floor((lateral+0.62)/1.12));
      for (let i = first; i <= last; i++) {
        const r = (t-m) * speed / 1000 + 0.34 * Math.sin(i*0.47 + t*0.005);
        if (r >= 109) continue;
        const dz = along-r, dx = Math.abs(lateral-i*1.12);
        if ((dx <= 0.59 && Math.abs(dz) <= 0.96) ||
            (dx <= 0.62 && Math.abs(dz+1.4) <= 1.265)) return true;
      }
      return false;
    });
    const source = wave.actor ? wave.actor+' 号放浪' : wave.source;
    // 放浪者在光环消失的位置发出自身浪头。仅避开发射瞬间的自碰，交叉浪仍结算。
    const test = (p,t) => !(wave.actor===G.selected && t-m<400) && touches(p,t);
    add(m, end, source ? '腐蚀浪潮 · '+source : '腐蚀浪潮', test,
      {lethal:true, hint:'看清来向，移出绿色浪头和尾流的路径。'});
    waves.push({...wave,end,touches});
  }

  // 预警只看现有站位与已预告的浪道。镜头转动时同步更新来向，命中仍按实际碰撞单独处理。
  function incoming() {
    if (!waves.length || G.mode!=='walk') return '';
    let next=Infinity, heading=0, count=0;
    for (const w of waves) {
      if (G.time<(w.start ?? w.m-2400) || G.time>=w.end) continue;
      const along=(G.hero.x-w.p.x)*Math.sin(w.a)+(G.hero.z-w.p.z)*Math.cos(w.a);
      const at=w.m+1000*along/w.speed;
      if (at<Math.max(G.time,w.m) || at>w.end || at>G.time+6000 ||
          (w.actor===G.selected && at<w.m+400) || !w.touches(G.hero,at)) continue;
      count++;
      if (at<next) {next=at;heading=G.yaw-w.a;}
    }
    if (!count) return '';
    const side=['正前方','右前方','右侧','右后方','后方','左后方','左侧','左前方'];
    return side[(Math.round(heading*4/Math.PI)%8+8)%8]+'来浪'+(count>1 ? ' · 注意多道浪' : '');
  }

  function reset() {
    previous = null;
    hp = 100;
    protectedUntil = -Infinity;
    poison = 0;
    cooldown.clear();
  }
  function step() {
    if (G.mode !== 'walk') {
      if (previous) reset();
      return null;
    }
    const t = G.time, p = G.hero;
    const last = previous;
    // 播放器在定位和切段时显式 reset。不能把长帧当作跳转，否则会穿浪或回血。
    const takeover = !last || last.id !== G.selected || t < last.time;
    if (takeover) reset();
    previous = {x:p.x, z:p.z, y:p.y || 0, time:t, id:G.selected};
    if (takeover) {
      // 接管时继承当时实际层数，此后不再套用日志中原玩家的中毒、净化或死亡。
      poison = engine.toxinHistory?.findLast(row => row[0] <= t && row[1] === G.selected)?.[2] || 0;
      return null;
    }
    if (!hp || t === last.time) return null;
    const initialHp = hp;
    let feedback = null;
    const delta = t - last.time;
    // 取样最大间隔 20 毫秒。落点只在跨过结算时刻时命中，快进与低帧也不会穿过薄浪。
    const steps = Math.ceil(delta/20);
    for (let i = 1; i <= steps; i++) {
      const before = last.time + delta*(i-1)/steps, end = last.time + delta*i/steps;
      for (let j = Math.floor(before/1000); j <= Math.floor(end/1000); j++) {
        for (const e of buckets.get(j) || []) {
          if (e.start > end || e.end <= before) continue;
          const now = Math.min(end,e.end);
          if (now < (cooldown.get(e) ?? -Infinity)) continue;
          const u = (now-last.time)/delta;
          const at = {x:lerp(last.x,p.x,u),z:lerp(last.z,p.z,u),y:lerp(last.y,p.y || 0,u)};
          if (!e.test(at,now)) continue;
          cooldown.set(e, e.period ? now + e.period : Infinity);
          const tank = (e.tankSoak || e.lethal === 'nonTank') && engine.kind(G.selected) === 0;
          const hit = {time:now, name:e.name, text:e.text, hint:e.hint,
            lethal:e.lethal === true || (e.lethal === 'nonTank' && !tank)};
          if (e.toxin) {
            poison++;
            hit.name += ' · 永恒毒液 ' + poison + '/10 层';
            hit.lethal = poison >= 10;
            hit.hint = '永恒毒液叠到 10 层。高层时让队友接球，提前离开喷吐和浪潮路径。';
          }
          // 训练血量，不套用实录伤害。普通命中间隔至少 450ms，必死和毒液层数独立结算。
          if (!hit.lethal && now < protectedUntil && !e.toxin) continue;
          if (hit.lethal) hp = 0;
          else if (now >= protectedUntil) {
            const soak = tank && e.tankSoak;
            const amount = soak ? 5 : e.toxin ? 8 : e.period ? 12 : 25;
            hp = Math.max(soak ? 1 : 0, hp - amount);
            protectedUntil = now + 450;
          }
          // 单帧跨过多次结算时，返回本帧实际总扣血及最后一次命中。
          feedback = {...hit, damage:initialHp-hp, hp, lethal:hp === 0};
          if (!hp) return feedback;
        }
      }
    }
    return feedback;
  }
  return {step, reset, incoming, waves, get hp() { return hp; }};
}
