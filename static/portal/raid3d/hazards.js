// 自由走位的训练判定。时刻均为战斗毫秒，位置来自场景自身的世界坐标采样。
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
  let previous, poison;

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
    if (!center || seen.some(e => e.spell === spell && e.source === source &&
      Math.abs(t - e.t) < 80 && distance(e.center, center) < 1)) continue;
    seen.push({source, spell, t, center});
    impact(t, hit[0], center, hit[1], {toxin: spell === 1289201});
  }
  for (const [t, spell, id] of D.hits || []) {
    if (spell === 1294846) impact(t, '苦痛回响', unit(id, t), 2.9);
  }

  // 训练中按双难度原始伤害与队伍生命值划分高危正面。坦克正常承接不判死。
  const heavy = '正面由坦克承接。读条结束前移到首领侧后方。';
  for (const [a, b, q, target, source, label] of D.casts) {
    if (source < 0 || ['未完成','点名','中止'].includes(label)) continue;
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
        hint: heavy,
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
      add(b, b, name, () => G.selected === target);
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
      add(b, clear, name, (p, t) => distance(p, o) <=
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
  // 乌拉特克复用渲染器根据本场接触记录拟合的波前，只检测绿色浪墙实体，不碰起点预告。
  for (const {m,p:o,a,speed,width} of engine.waves || []) {
    if (speed <= 0) continue;
    add(m, Math.min(D.duration, m + 109000 / speed), '腐蚀浪潮', (p,t) => {
      const lateral = (p.x-o.x)*Math.cos(a) - (p.z-o.z)*Math.sin(a);
      const i = Math.round(lateral/1.12);
      if (Math.abs(i) > width) return false;
      const r = (t-m) * speed / 1000 + 0.34 * Math.sin(i*0.47 + t*0.005);
      return band(p,o,a,r-2.6,r+0.96,1.12*width+0.59);
    });
  }

  function reset() {
    previous = null;
    poison = 0;
    cooldown.clear();
  }
  function step() {
    if (G.mode !== 'walk') return null;
    const t = G.time, p = G.hero;
    const last = previous;
    previous = {x:p.x, z:p.z, y:p.y || 0, time:t, id:G.selected};
    if (!last || last.id !== G.selected || t < last.time || t-last.time > 1000) {
      cooldown.clear();
      // 接管时继承当时实际层数，此后不再套用日志中原玩家的中毒、净化或死亡。
      poison = engine.toxinHistory?.findLast(row => row[0] <= t && row[1] === G.selected)?.[2] || 0;
      return null;
    }
    if (t === last.time) return null;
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
          const hit = {time:now, name:e.name, text:e.text, hint:e.hint,
            lethal:e.lethal === 'nonTank' && engine.kind(G.selected) !== 0};
          if (e.toxin) {
            poison++;
            hit.name += ' · 永恒毒液 ' + poison + '/10 层';
            hit.lethal = poison >= 10;
            hit.hint = '永恒毒液叠到 10 层。高层时让队友接球，提前离开喷吐和浪潮路径。';
          }
          if (hit.lethal) return hit;
          if (!feedback || e.toxin) feedback = hit;
        }
      }
    }
    return feedback;
  }
  return {step, reset};
}
