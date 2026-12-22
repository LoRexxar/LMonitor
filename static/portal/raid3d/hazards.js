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
  const zones = [];
  const fx = tracks.extra?.fx || [];
  const balls = mythic && D.key === 77 ? tracks['双球'] : null;
  const outside = (t,actor) => !D.depth?.some(([,enter,exit,id]) =>
    actor === id && t >= enter && t < exit);
  const buckets = new Map();


  function attached(id,p,t,radius) {
    const carrier=unit(id,t);
    return carrier && !carrier.stale && carrier.hp!==0 && distance(p,carrier)<=radius;
  }
  function unit(id, time) {
    const firstAdd = D.key === 41 && mythic ? 21 : 31;
    const rows = id >= firstAdd ? D.adds[id - firstAdd] : D.tracks[id];
    return rows?.length ? pose(rows, time) : null;
  }
  function add(start, end, name, test, settings = {}) {
    end = Math.min(end, D.duration);
    if (start > end) return;
    // 试算与实战共用同一对象，试算不写入冷却、血量、毒层或落点。
    const event = {start, end, name, lethal:false, ...settings,
      test: (p,t,actor=G.selected) => t >= start && t <= end && (D.key !== 41 || outside(t,actor)) && !!test(p,t,actor)};
    zones.push(event);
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
    add(t, t, hit[0], (p,t,actor) => !(soak && targets.has(actor)) && distance(p, center) <= hit[1],
      {toxin: spell === 1289201, assignedSoak:soak});
  }
  // 史诗 41 的 hits 只画受击粒子，不能像英雄版苦痛回响那样扩成危险圈。
  const safeRings = new Map();
  if (D.key === 78) {
    for (const [start, , , , style, radius, point, , spell] of fx) {
      if (spell === 1310763 && style === '界' && radius > 0 && point?.length === 2 && point.every(Number.isFinite)) {
        safeRings.set(start, {center:{x:point[0], z:point[1]}, radius});
      }
    }
  }
  // 训练中按双难度原始伤害与队伍生命值划分高危正面。坦克正常承接不判死。
  const heavy = '正面由坦克承接。读条结束前移到首领侧后方。';
  for (const [a, b, q, target, source, label] of D.casts) {
    if (source < 0 || ['未完成','点名','中止'].includes(label) || label?.includes('打断')) continue;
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
    const facingAtHit = () => angle(origin,G.landings?.get(q+'-'+target+'-'+b) ?? victim);
    const axis = victim ? angle(origin, victim) : 0;
    const name = D.book?.[q]?.[0];
    if (victim && [1277002,1277027,1299684,1307292,1286620].includes(q)) {
      const swing = q === 1277002 || q === 1277027;
      // 史诗祭坛的刀向按双球记录锁定，与结算时坦克的朝向不一定相同。
      const long = mythic && D.key === 77 && q !== 1286620;
      const facing = balls?.cleaves?.find(r => r[1] === b)?.[2] ?? axis;
      const half = q === 1277002 || long ? 0.5 : q === 1277027 ? 0.83 : 0.56;
      const split = q === 1277027;
      add(b, b, name, p => inCone(p, origin, facing, swing ? 28 : long ? 34 : 31, half), {
        lethal: q === 1277002 || q === 1299684 ? 'nonTank' : false,
        hint: split ? '毁伤需要分组承接，按分工进入扇形。' : heavy,
        tankSoak: true, soak:split,
      });
    } else if (victim && q === 1296062) {
      // 三枚龟壳各自有独立轨道，预警线及尚未飞抵的部分不参与命中。
      for (const delta of [-0.39, 0, 0.39]) {
        add(b, b + 2680, name, (p, t) =>
          t < b+2680 && (p.y ?? 0) < 1.45 && distance(p, radial(origin, facingAtHit() + delta, 2 + (t - b) * 14 / 800)) <= 2.1,
          {text: '被击中',owner:target});
      }
    } else if (q === 1287072) {
      add(b, b + 12100, name, (p, t) => {
        if (t <= b || t >= b+12100) return false;
        const f = (t - b) / 12100;
        for (let i = 0; i < 7; i++)
          if (distance(p, radial(origin, i * Math.PI * 2 / 7 + f * 3.42, 3 + f * 41)) <= 3.19) return true;
      }, {period: 1000});
    } else if (q === 1294293 && label === '阶段') {
      add(a, b, name, (p, t) => t < b &&
        band(p, unit(source, t), -0.48 + 1.94 * (t-a)/(b-a), 0, 83, 4 + 0.75/2),
        {toxin: true, period: 500});
    } else if (q === 1290956) {
      for (let i = 0; i < 3; i++) {
        const m = a + 2000 * i;
        add(m, Math.min(m + 2450, b), name, (p, t) => {
          const o = unit(source, t), r = (t-m) * 78 / 2450;
          // 31 个浪块，间距 1.05，宽 1.12、深 1.36；阶段结束第三浪也停止绘制。
          return t < b && t < m+2450 && band(p, o, angle(o, {x:0,z:0}), r-0.68, r+0.68, 15*1.05+0.56);
        }, {toxin: true});
      }
    } else if (q === 1289192 && victim) {
      // 腐蚀洪流跟随承接坦克，只检查目标圈，不把链接线当成扫射。
      add(b, b+5000, name, (p,t,actor) => target !== actor && attached(target,p,t,2.3),
        {toxin:true, owner:target, hint:'离开承接洪流的坦克脚下。'});
    } else if (q === 1291478 && victim) {
      add(b, b+1000, name, (p,t) => {
        if (t >= b+1000) return false;
        const f = (t-b)/1000, reach = f*43, tail = Math.max(0,reach-12.04);
        const axis=facingAtHit();
        if (band(p,origin,axis,tail,reach,.46/2)) return true;
        const tip = radial(origin,axis,lerp(tail,reach,(f*3)%1));
        return Math.abs(p.x-tip.x) <= .42 && Math.abs(p.z-tip.z) <= .42;
      }, {toxin:true,owner:target});
    } else if (q === 1296301) {
      impact(b, name, origin, 35);
    } else if (victim && [1284458,1284487,1280935].includes(q)) {
      // 单体锁定不会因为靠近坦克就传给其他玩家。
      add(b, b, name, (p,t,actor) => actor === target, {tankSoak:true, targeted:true});
    }
  }

  const purge = D.casts.filter(c => c[2] === 1284588 && c[5] !== '未完成');
  for (const [a, b, q, id] of D.marks || []) {
    const name = D.book?.[q]?.[0], original = unit(id, b);
    const first=zones.length;
    const landing = () => G.landings?.get(q+'-'+id+'-'+b) || original;
    if (!original || (b >= D.duration && q !== 1294933)) continue;
    if (q === 1294933 && D.key === 41 && !mythic) {
      add(a,b,'蛇行烈焰',(p,t,actor) => t < b && id !== actor && attached(id,p,t,1.3),
        {period:1000,hint:'避开带火队员的移动路径。'});
    } else if (q === 1281913) {
      add(a,b,name,(p,t,actor)=>t<b && id!==actor && attached(id,p,t,4.5),
        {period:1000,hint:'离开队友身上的泡沫圈。'});
      add(b, b + 2800, name, (p,time,actor) => {
        if (time >= b+2800) return false;
        const o = landing(), r = (time - b) * 0.016;
        if (id === actor && r <= 1.45) return false;
        return Math.hypot(Math.abs(p.x - o.x) - r, p.z - o.z) <= 1.45 ||
          Math.hypot(p.x - o.x, Math.abs(p.z - o.z) - r) <= 1.45;
      });
    } else if (q === 1296025) {
      add(b, b, name, (p,t,actor) => id !== actor && distance(p, landing()) <= 6.3,
        {hint:'靠近闪现落点会受伤，提前离开冰圈。'});
    } else if (q === 1295173) {
      // 手册 1295209 是全团伤害。爆炸动画半径不代表安全线。
      add(b,b,name,()=>true,{raid:true,hint:'感染移除造成全团伤害，提前留好减伤。'});
    } else if (q === 1290814) {
      add(a,b,name,(p,t,actor)=>t<b && id!==actor && attached(id,p,t,3+6*(b-t)/(b-a)),
        {period:1000,hint:'远离携带脓液的队友，留意不断缩小的圈。'});
      add(b, b+38000, name, (p,t) => t < b+38000 && distance(p, landing()) <= 4.2,
        {period:1000, hint:'离开盘卷脓液留下的红色毒池。'});
    } else if ([1284471,1288297,1288260].includes(q)) {
      if (q === 1284471 && D.cleanses?.some(([m,j]) => j === id && Math.abs(m-b) < 70)) continue;
      const clear = purge.find(c => c[1] >= b)?.[1] ?? D.duration;
      // 分摊圈收束后再检查留下的地面。读条期间进入分摊圈是正确操作。
      const start = q === 1288260 ? b + 1000 : b; // 分摊结算后给承接者一秒撤离。
      add(start, clear, name, (p, t) => distance(p, landing()) <=
        (q === 1288260 ? 7.5 : 4.45) * Math.min(1, 0.4 + (t-b)/533), {period:1000});
    } else if (q === 1310881 || q === 1312967) {
      // 原点名者的圈不留在原轨迹上反过来炸自己。其他队员按记录中的位置引爆。
      add(b, b, name, (p,t,actor) => id !== actor && distance(p, landing()) <= (q === 1310881 ? 15 : 5), {
        lethal: q === 1312967 && mythic ? 'nonTank' : null,
        hint: q === 1310881 ? '避开其他队员的幽暗炸弹，等紫圈炸完再归队。'
          : '远离其他队员脚下的绿圈，等易爆清除炸完再归队。',
      });
    }
    for (let j=first;j<zones.length;j++) zones[j].owner=id;
  }
  // 手册附加图层中的实心地面。与 guide.js 一样，相邻同色区只保留本帧先绘制的一块。
  const floors = fx.filter(r => r[4] === '区' && r[6] &&
    [1296667, 1298591, 1297648, 1297649].includes(r[8]));
  for (const [a,b,,color,,radius,[x,z],,q] of floors) {
    const frostfire = q === 1297648 || q === 1297649;
    const name = frostfire ? '霜火连射' : q === 1296667 ? '腐蚀残渣' : '亵渎大地';
    const markers = frostfire ? fx.filter(r => (r[8] === 1295928 || r[8] === 1295954) && r[3] === color) : [];
    add(a,b,name,(p,t,actor) => {
      if (t >= b || Math.hypot(p.x-x,p.z-z) > radius) return false;
      // 异色地面可消除印记，未确认本人颜色时不作惩罚。
      if (frostfire && !markers.some(([s,e,id]) => id === actor && s <= t && t < e)) return false;
      const drawn = [];
      for (const [s,e,,c,,r,pt] of floors) {
        if (s > t) break;
        if (c !== color || t >= e || drawn.some(v => Math.hypot(v[0]-pt[0],v[1]-pt[1]) < r*.92)) continue;
        if (pt[0] === x && pt[1] === z) return s === a;
        drawn.push(pt);
      }
      return false;
    }, {period:1000, hint:frostfire ? '避开同色地面，找异色地面消除印记。' : '移出脚下的'+name+'。'});
  }

  if (D.key === 69 && D.marks?.length) {
    // 与两场录像一致，每批粘稠囊肿的爆裂记录只终止最近的一颗。
    const cysts=D.marks.filter(r=>r[2]===1305963).map(([,start,,id])=>
      ({start,id,p:unit(id,start),end:D.duration})).filter(v=>v.p);
    let last=-Infinity;
    for (const [m,,q,id] of D.marks) {
      if (q!==1287205 || m-last<=2000) continue;
      last=m;
      const p=unit(id,m);
      if (!p) continue;
      const nearest=cysts.filter(o=>o.start<m && o.end===D.duration)
        .sort((a,b)=>distance(a.p,p)-distance(b.p,p))[0];
      if (nearest) nearest.end=m;
    }
    for (const o of cysts) {
      const key='1305963-'+o.id+'-'+o.start;
      add(o.start,o.end,'粘稠囊肿',(p,t)=>t<o.end && distance(p,G.landings?.get(key) || o.p)<=4,
        {cyst:o.id,owner:o.id,hint:'远离囊肿，放置后绕行，避免提前触发。'});
    }
  }

  if (D.key === 71) {
    // 史诗另一道洪流只在 guide.js 画出了目标圈和连线，不复用腐蚀洪流的叠毒。
    for (const [a,b,id,,style,radius,,,q] of fx) {
      if (q !== 1303230 || style !== '线') continue;
      add(a,b,'鲜血洪流',(p,t,actor) => {
        if (t >= b || id === actor) return false;
        const target = unit(id,t);
        return target && !target.stale && target.hp !== 0 && distance(p,target) <= radius;
      }, {owner:id,hint:'远离鲜血洪流的目标圈。'});
    }
    // 与 effects.js 使用同一批分摊时刻和队伍圆心。逐人检验位置，不照搬名单。
    const feasts = [];
    for (const [t,,id,q] of D.impact || []) {
      if (q !== 1290662) continue;
      let row = feasts.at(-1);
      if (!row || t-row.t > 400) {
        row = {t,points:[]};
        feasts.push(row);
      }
      row.points.push(unit(id,row.t));
    }
    for (const {t,points} of feasts) {
      if (points.some(p => !p)) continue;
      const x = points.reduce((n,p) => n+p.x,0)/points.length;
      const z = points.reduce((n,p) => n+p.z,0)/points.length;
      add(t,t,'贪婪盛宴',p => Math.hypot(p.x-x,p.z-z) <= 14,{cleanse:true});
    }
    const stains = [];
    for (const [t,q,type,,id] of D.aux || []) {
      if (type !== 'cast' && type !== 'applydebuff') continue;
      const p = unit(id,t);
      if (!p) continue;
      if (q === 1289092 && type === 'cast') {
        impact(t,'碎石击',p,3.5,{tankSoak:true,lethal:'nonTank',hint:'让坦克单独承接，避开蓝色落点。'});
      } else if (q === 1306925 && type === 'applydebuff') {
        if (stains.some(row => t-row.t < 5500 && distance(p,row.p) < 5)) continue;
        stains.push({t,p});
        add(t,t+8000,'血色风暴',(v,m) => m < t+8000 && distance(v,p) <= 4,
          {period:1000,hint:'避开红色落点，别走回血池。'});
      }
    }
  }

  if (D.key === 77) {
    // 只检查实际带球窗口。紫球碰其他球有风险，绿绿相遇及空手拾取不算。
    for (const [a,b,c,id] of balls?.carry || []) {
      const orb=balls.balls.find(r=>r[1]===a && r[2]===c && r[5]==='拾取');
      add(orb?.[0] ?? a,b,'诱变毒液',(p,t,actor) => {
        if (id!==actor || t>=b) return false;
        const task=actor===G.selected && orb && G.practice?.orb===orb;
        if (actor!==G.selected && G.team?.lostOrb(id,a)) return false;
        if (task ? !G.practice.picked || t<G.practice.pickedAt : t<a) return false;
        return balls.balls.some(ball=>{
          const [s,e,k,x,z]=ball;
          if (ball===orb || !(c || k) || t<s || t>=e) return false;
          return distance(p,G.ballPosition?.(ball) || {x,z})<=1.88;
        }) ||
          balls.carry.some(([s,e,k,j]) => {
            if (j===id || !(c || k) || t<s || t>=e || G.team?.lostOrb(j,s)) return false;
            const mate=unit(j,t);
            return mate && !mate.stale && mate.hp!==0 && distance(p,mate)<=1.32;
          });
      }, {orb,hint:'携带紫球时避开其他球，绿球主动让开紫球。'});
    }
    for (const [kind,rows] of D.moving || []) {
      const [m,z,x] = rows[0];
      if (kind === 2946) {
        // 飞斧的柄与斧刃均按实际旋转方块投影。
        const o = {x:-x,z}, direction = Math.atan2(-x,z);
        add(m,m+5000,'碎斧',(p,t) => {
          if (t >= m+5000) return false;
          const middle = radial(o,direction,(t-m)*.006), yaw = t*.006;
          return band(p,middle,yaw,-2.1,2.1,.16) ||
            band(p,middle,yaw,1.72-.585,1.72+.585,.885);
        }, {hint:'横移避开旋转飞斧。'});
      } else if (kind === 2951) {
        add(m,m+16000,'恐惧具象',(p,t) => {
          const [,pz,px] = rows.findLast(r => r[0] <= t);
          return t < m+16000 && Math.hypot(p.x+px,p.z-pz) <= 1.5;
        }, {hint:'离开紫色追兵脚下的圈。'});
      }
    }
  }

  if (D.key === 41) {
    add(0, D.duration, '盘魂之井', (p,t,actor) =>
      Math.hypot(p.x,p.z) < (mythic ? 5.92 : 7.45) &&
      !D.depth?.some(([down,enter,,id]) => id === actor && t >= down && t < enter),
      {period:1000, hint:'未轮到进井时远离井口。'});
    if (mythic) {
      // 史诗每轮五发，飞行终点锁定在目标的实录到达位置。只碰弹头，不判预警线。
      const barrages = D.casts.filter(r => r[2] === 1284103);
      for (const [i,t] of (tracks.events?.bolts || []).entries()) {
        if (!barrages[Math.floor(i/5)]) continue;
        const [,b,,target] = barrages[Math.floor(i/5)];
        const start = Math.min(t-380,b+i%5*470);
        const from = unit(D.boss,start), to = unit(target,t);
        if (!from || !to) continue;
        add(start,t,'附身弹幕',(p,m) => {
          const u = (m-start)/(t-start);
          return m < t && Math.hypot(p.x-lerp(from.x,to.x,u),p.z-lerp(from.z,to.z,u)) <= .75;
        }, {owner:target,hint:'幽灵飞出后横移，避开飞行路线。'});
      }
      for (const [a,b,id] of tracks.events?.fires || []) {
        add(a,b,'蛇行烈焰',(p,t,actor) => t < b && actor !== id && attached(id,p,t,2.4),
          {period:1000,owner:id,hint:'给带火的队员让路。'});
      }
      tracks.events?.rend?.forEach(([, , b], i) => add(b, D.duration, '潜藏的教徒', (p,t) =>
        distance(p, engine.orbit(i,t)) <= tracks.refined.radius * Math.min(1,(t-b)/350),
        {period:1000}));
    } else {
      // 英雄弹幕从读条开始就有四个可见弹体，读条结束后朝向固定。
      for (const [a,b,q,id,source,label] of D.casts) {
        if (q !== 1284103 || id <= 0 || label === '点名') continue;
        for (let i=0;i<4;i++) {
          const start = a+i*440, duration = b-a+460;
          add(start,start+duration,'附身弹幕',(p,t) => {
            const now = Math.min(t,b), from = unit(source,now), to = unit(id,now);
            const r = 54*(t-start)/duration;
            return band(p,from,angle(from,to),r-1.94,r+1.94,.31);
          }, {hint:'横移离开紫色弹道。'});
        }
      }
      const pools = (D.aux || []).filter(r => r[1] === 1287434 && r[2] === 'removedebuff');
      pools.forEach(([b,,,,id], i) => {
        const original = unit(id,b), path = D.orbit.paths[i];
        if (!path?.length || !original) return;
        add(b, D.duration, '潜藏的教徒', (p,t) => {
          const o=G.landings?.get('1287434-'+id+'-'+b) ?? original;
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
    const test = (p,t,actor) => !(wave.actor===actor && t-m<400) && touches(p,t);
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
      const release=w.launch?.();
      const origin=release || w.p, axis=release ? release.yaw+w.turn : w.a;
      const along=(G.hero.x-origin.x)*Math.sin(axis)+(G.hero.z-origin.z)*Math.cos(axis);
      const at=w.m+1000*along/w.speed;
      if (at<Math.max(G.time,w.m) || at>w.end || at>G.time+6000 ||
          (w.actor===G.selected && at<w.m+400) || !w.touches(G.hero,at)) continue;
      count++;
      if (at<next) {next=at;heading=G.yaw-axis;}
    }
    if (!count) return '';
    const side=['正前方','右前方','右侧','右后方','后方','左后方','左侧','左前方'];
    return side[(Math.round(heading*4/Math.PI)%8+8)%8]+'来浪'+(count>1 ? ' · 注意多道浪' : '');
  }

  // 区域和空间采样共用。每个参战者各自维护首次接触、免伤、毒层与血量。
  function meter() {
    const cooldown = new Map(), departed = new Set();
    let previous, poison, hp = 100, protectedUntil = -Infinity;
    function reset() {
      previous = null;
      hp = 100;
      protectedUntil = -Infinity;
      poison = undefined;
      cooldown.clear();
      departed.clear();
    }
    function advance(id,t,p,onContact) {
      const last = previous;
      // 播放器在定位和切段时显式 reset。不能把长帧当作跳转，否则会穿浪或回血。
      const takeover = !last || last.id !== id || t < last.time;
      if (takeover && last) reset();
      previous = {x:p.x, z:p.z, y:p.y || 0, time:t, id};
      if (takeover) {
        // 接管时继承当时实际层数，此后不再套用日志中原玩家的中毒、净化或死亡。
        poison ??= engine.toxinHistory?.findLast(row => row[0] <= t && row[1] === id)?.[2] || 0;
        return null;
      }
      if (!hp || t === last.time) return null;
      if (last.time>=Math.floor(t/1000)*1000 && !buckets.has(Math.floor(t/1000))) return null;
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
            if (e.cyst===id && !departed.has(e)) {
              // 放置者从中心起步，第一次离圈才开始判定回踩。
              if (!e.test(at,now,id)) departed.add(e);
              continue;
            }
            if (!e.test(at,now,id)) continue;
            cooldown.set(e, e.period ? now + e.period : Infinity);
            if (e.cleanse) {
              poison = Math.max(0,poison-1);
              continue;
            }
            onContact?.(e);
            const tank = (e.tankSoak || e.lethal === 'nonTank') && engine.kind(id) === 0;
            const hit = {zone:e, time:now, name:e.name, text:e.text, hint:e.hint,
              lethal:e.lethal === true || (e.lethal === 'nonTank' && !tank)};
            if (e.toxin) {
              poison++;
              hit.name += ' · 永恒毒液 ' + poison + '/10 层';
              hit.lethal = poison >= 10;
              hit.poison = poison;
              hit.hint = hit.lethal ? '永恒毒液叠到 10 层。高层时让队友接球，提前离开喷吐和浪潮路径。'
                : e.hint || '高层时让队友接球，按分组承接盛宴减层。';
            }
            // 训练血量，不套用实录伤害。普通命中间隔至少 450ms，必死和毒液层数独立结算。
            if (!hit.lethal && now < protectedUntil && !e.toxin) continue;
            if (hit.lethal) hp = 0;
            else if (now >= protectedUntil) {
              const soak = e.soak || (tank && e.tankSoak);
              const amount = soak || e.raid ? 5 : e.toxin ? 8 : e.period ? 12 : 25;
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
    function interrupt() {
      previous=null;
    }
    function heal(amount) {
      if (hp && amount>0) hp=Math.min(100,hp+amount);
    }
    return {advance,reset,heal,interrupt,get poison(){return poison ?? 0;},get hp(){return hp;}};
  }
  const player=meter();
  function step(onContact) {
    if (G.mode!=='walk') {player.reset();return null;}
    return player.advance(G.selected,G.time,G.hero,onContact);
  }
  // 选路只试算会因位置而改变的伤害，不把分摊、净化和点名本身当成禁区。
  function unsafe(id,p,t) {
    const rows=buckets.get(Math.floor(t/1000));
    if (!rows) return false;
    for (const e of rows) {
      if (e.raid || e.cleanse || e.targeted || e.soak || (e.tankSoak && engine.kind(id)===0)) continue;
      if (e.test(p,t,id)) return true;
    }
    return false;
  }
  zones.sort((a,b) => a.start-b.start || a.end-b.end);
  return {step, reset:player.reset, incoming, waves, zones, meter, unsafe,
    get poison() { return player.poison; },get hp() { return player.hp; }};
}
