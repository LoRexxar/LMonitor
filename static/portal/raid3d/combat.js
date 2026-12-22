// 自由走位的攻击只驱动模型、命中特效和练习计数，实录的血量曲线保持原样。
// 16 个场景的 render 在角色采样后调用 G.drive，原有的武器、手臂和法术系统读取 hero.attack。
const distance = (a,b) => Math.hypot(a.x-b.x, a.z-b.z);
const clamp = v => Math.max(0, Math.min(1,v));
const ease = v => { const t = clamp(v); return t*t*(3-2*t); };
const palette = ['#ffd783','#ffbd86','#81dcff','#87ffb6'];

export function createCombat({events}, {D,G,pose,ids,kind,Vector3,camera}) {
  const point = new Vector3();
  const bosses = Array.from({length:D.count || 1}, (_,i) => i ? i+30 : D.boss);
  const adds = new Set(events.casts.map(row=>row[2]).filter(i=>i>=31 && !bosses.includes(i)));
  let cycle, projectile, count, label, last, running;
  function reset() {
    cycle = projectile = G.strike = G.practice = null;
    count = 0;
    last = -1;
    label = '';
    running = false;
    if (G.hero) G.hero.attack = null;
  }

  function enemy(id,t) {
    const rows = id===D.boss ? D.tracks[id] : D.adds[id-31];
    if (!rows?.length || (id!==D.boss && (t<rows[0][0] || t>rows.at(-1)[0]))) return;
    if (id===D.boss && D.revive && t>=D.revive[0] && t<D.revive[1]) return;
    const p = pose(rows,t);
    if (p.hp<=0 || (p.stale && id!==D.boss)) return;
    return p;
  }
  function acquire(poses, role, t) {
    const p = G.hero, focus = G.practice?.focus;
    const melee = role < 2;
    if (focus) {
      const target = focus.spot || poses[focus.actor];
      const reach = focus.boss ? (D.key===78 ? 15 : 5) : melee ? 2 : 0;
      if (target && target.hp!==0 && distance(p,target) <= reach + (melee ? 5 : 40))
        return {point:target, key:focus.key, name:focus.name, heal:!!focus.heal};
      return;
    }
    if (role===3) {
      let ally;
      for (const id of ids) {
        const v = poses[id];
        if (id===G.selected || v.stale || v.hp<=0 || v.hp>=98 || distance(p,v)>40) continue;
        if (!ally || v.hp < ally.point.hp) ally = {point:v, key:id, name:id+' 号', heal:true};
      }
      if (ally) return ally;
    }
    let best;
    function consider(id, chief) {
      const q = enemy(id,t);
      if (!q) return;
      const reach = chief ? (D.key===78 ? 15 : 5) : 1.8;
      const range = distance(p,q)-reach;
      if (range > (melee ? 5 : 40)) return;
      const score = range + (chief ? 0 : 6);
      if (!best || score < best.score) best = {
        point:q, key:id, score, name:chief?'首领':'小怪',
      };
    }
    for (const id of bosses) consider(id,true);
    if (!best || best.score > 6) for (const id of adds) consider(id,false);
    return best;
  }
  // 一次挥击对应一次命中，跨过多个绘制帧不会多计。动作中脱离距离就取消。
  G.drive = poses => {
    const p = G.hero, t = G.time, role = kind(G.selected), melee = role<2;
    if (!running || last===t) return;
    if (t<last) reset();
    last = t;
    const goal = acquire(poses,role,t);
    p.attack = null;
    if (!goal) {
      cycle = null;
      label = G.practice?.focus ? '目标太远 · 靠近' : '靠近目标自动攻击';
      return;
    }
    const q = goal.point, facing = Math.atan2(q.x-p.x,q.z-p.z);
    const lead = melee ? 325 : 530;
    if (!cycle || cycle.key!==goal.key || t-cycle.start >= (melee ? 1320 : 1620)) {
      cycle = {start:t, key:goal.key, hit:false};
    }
    const age = t-cycle.start-lead;
    const shade = goal.heal ? 3 : role===3 ? 2 : role;
    const color = palette[shade];
    if (age>=0 && !cycle.hit) {
      cycle.hit = true;
      G.strike = {serial:++count, time:t, key:goal.key, heal:!!goal.heal};
      if (goal.heal) G.team?.heal(G.practice?.focus?.actor ?? goal.key,12);
      projectile = {start:t, from:{x:p.x,z:p.z}, to:{x:q.x,z:q.z}, color, melee, heal:goal.heal};
    }
    const f = ease((age+lead)/(lead*.65)) * (1-ease((age-85)/310));
    const hit = ease((age+90)/190);
    const aim = Math.atan2(Math.sin(facing-p.yaw),Math.cos(facing-p.yaw));
    p.attack = {
      facing:p.speed>.08 ? p.yaw : facing, aim:p.speed>.08 ? Math.max(-1.1,Math.min(1.1,aim))*f : 0,
      drive:f*hit, draw:f*(1-hit), cut:melee, age, lead:age<400 ? lead : 0,
      color:parseInt(color.slice(1),16), hand:count%2?1:-1, variant:count%3, heavy:role===0,
      brace:G.practice?.taunted ? .48 : 0,
    };
    label = (goal.heal ? '自动治疗' : '自动攻击')+' · '+goal.name;
  };
  function project(p,h) {
    point.set(p.x,h,p.z).project(camera);
    return Math.abs(point.z)>1 ? null : [(1+point.x)*640,(1-point.y)*360];
  }
  function draw(ctx, poses, active) {
    running = active;
    if (!projectile) return label;
    const {start,from,to,melee,color,heal} = projectile;
    const age = G.time-start, travel = melee ? 40 : 360;
    if (age>=0 && age<travel+300) {
      const a = project(from,2.4), b = project(to,1.6);
      if (a && b) {
        ctx.save();
        ctx.strokeStyle = ctx.shadowColor = color;
        ctx.shadowBlur = 8;
        ctx.lineWidth = 4;
        ctx.lineCap = 'round';
        ctx.beginPath();
        if (age<travel && !melee) {
          for (let i=0;i<=5;i++) {
            const r = clamp(age/travel - (5-i)*.035);
            const x = a[0]+(b[0]-a[0])*r, y = a[1]+(b[1]-a[1])*r-35*Math.sin(r*Math.PI);
            if (!i) ctx.moveTo(x,y); else ctx.lineTo(x,y);
          }
        } else {
          const r = clamp((age-travel)/300);
          ctx.globalAlpha = 1-r;
          for (let i=0;i<(heal ? 4 : 6);i++) {
            const theta=i*Math.PI/(heal ? 2 : 3), dx=Math.cos(theta),dy=Math.sin(theta);
            ctx.moveTo(b[0]+dx*r*22,b[1]+dy*r*22);
            ctx.lineTo(b[0]+dx*(r*22+11),b[1]+dy*(r*22+11));
          }
        }
        ctx.stroke();
        ctx.restore();
      }
    }
    return label;
  }
  reset();
  return {draw,reset};
}
