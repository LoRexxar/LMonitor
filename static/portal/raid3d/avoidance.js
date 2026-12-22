import {green} from './mechanics.js?v=live13';

// 只在接管时修改本帧的显示位置。不改轨迹，也不让队友追踪玩家或替玩家完成走位。
function contains(poly,x,z) {
  let inside=false;
  for (let i=0,j=poly.length-1;i<poly.length;j=i++) {
    const a=poly[i], b=poly[j];
    if ((a[1]>z)!==(b[1]>z) && x<(b[0]-a[0])*(z-a[1])/(b[1]-a[1])+a[0]) inside=!inside;
  }
  return inside;
}

export function createAvoidance({D,G,ids,kind,pose:recorded}) {
  const {area,pads=[],bridges=[],holes=[]}=D.map || {};
  const floors=area ? [area,...pads,...bridges] : [];
  function walkable(x,z) {
    if (!area) return true;
    for (const hole of holes) if (contains(hole,x,z)) return false;
    for (const floor of floors) if (contains(floor,x,z)) return true;
    return false;
  }

  const byTrack=new WeakMap(), slots=[], windows=[];
  let last=-Infinity, now=-Infinity, selected=-1, nextPlan=0;
  for (const id of ids) {
    const s={id,tank:kind(id)===0};
    slots[id]=s;
    byTrack.set(D.tracks[id],s);
  }
  function clear(s) {
    s.dx=s.dz=s.prevX=s.prevZ=s.goalX=s.goalZ=s.until=0;
    s.current=s.previous=null;
  }
  function reset() {
    for (const id of ids) clear(slots[id]);
    last=now=-Infinity;
    selected=-1;
    nextPlan=0;
  }
  // 只查当秒活跃的规则，优先保留需要相撞、集合、换嘲和交接的走位。
  function add(actor,start,end,tag,value=true) {
    if (!slots[actor]) return;
    const row={actor,start,end,tag,value};
    for (let i=Math.max(0,Math.floor(start/1000));i<=Math.floor(end/1000);i++)
      (windows[i]??=[]).push(row);
  }
  function index(groups) {
    for (const group of groups) for (const item of group.items) {
      const {actor,at,end,type}=item;
      const due=item.due ?? end;
      if (item.impact || item.share || item.contains || item.shield || item.flight ||
          ['taunt','wrath','wind','well','frostfire','shield'].includes(type)) {
        add(actor,at-1200,end,'hold');
      } else if (item.egg) {
        add(actor,(item.crack ?? at)-1200,at,'hold');
        if (item.volatile) add(actor,at,end,'egg');
      } else if (item.ball) {
        add(actor,at-900,at,'hold');
        add(actor,at,due,'orb',item.color);
      } else if (type==='neutralize') {
        add(actor,at,end,'circle');
      } else if (item.contact || item.spread) {
        add(actor,at,due,'radius',Math.min(4.5,item.contact || item.spread));
        // 其他点名者在固定地面生成前回到落点，避免错开原来的投影。
        add(actor,due-1050,due+100,'anchor');
      }
    }
    for (const wave of D.tox || []) for (const id of ids) {
      const tag=wave.tags[id];
      if (tag) add(id,tag[0],tag[1],'wave',wave);
    }
    for (const [,enter,exit,id] of D.depth || []) add(id,enter-1000,exit,'hold');
  }
  function clearance(me,s,t) {
    if (me.hold || s.hold || s.anchor) return 0;
    if (me.egg && s.egg) return 3.85;
    if (me.orb && s.orb && (me.orb==='紫' || s.orb==='紫')) return 1.85;
    if (me.wave && me.wave===s.wave) {
      const a=green(me.wave,me.id,t), b=green(s.wave,s.id,t);
      return a && b && a+b!==4 ? 3.95 : 0;
    }
    if (me.circle || s.circle) return me.circle && s.circle ? 0 : 2.55;
    if (s.tank || s.egg || s.orb) return 0;
    return Math.max(me.radius,s.radius)+.45;
  }
  function plan(s,p,me,t,dt) {
    const x=p.x-G.hero.x, z=p.z-G.hero.z;
    const vx=p.x-s.x, vz=p.z-s.z;
    const speed2=vx*vx+vz*vz;
    if (x*x+z*z>144 || !s.current || speed2>dt*dt*196) {
      s.until=0;
      return;
    }
    const gap=clearance(me,s,t);
    if (!gap) { s.until=0; return; }
    // 只对队友自己正在接近的路线让行。玩家主动扑向静止队友时不能把人推开。
    const approach=-(x*vx+z*vz);
    // 已经绕到旁边时，不要因队友减速或折返过早切回正中。
    if (s.until>t && x*x+z*z<gap*gap) s.until=t+240;
    if (speed2<dt*dt || approach<=0 || approach*dt>speed2*1.15) return;
    const speed=Math.sqrt(speed2), nx=-vz/speed, nz=vx/speed;
    const side=x*nx+z*nz;
    if (Math.abs(side)>=gap) return;
    // 交会前保持同一侧，避免迎面接近时左右摇摆。选择偏移前先检查边界和孔洞。
    let direction=s.until>t ? s.goalX*nx+s.goalZ*nz : side;
    if (Math.abs(direction)<.001) direction=s.id%2 ? 1 : -1;
    let amount=Math.max(-4,Math.min(4,(direction<0?-gap:gap)-side));
    if (!walkable(p.x+nx*amount,p.z+nz*amount)) {
      // 靠近地图边缘时只在开始让路前尝试另一边，避免绕到一半又横穿玩家。
      if (s.until>t) return;
      amount=(direction<0?gap:-gap)-side;
      if (Math.abs(amount)>4 || !walkable(p.x+nx*amount,p.z+nz*amount)) return;
    }
    s.goalX=nx*amount;
    s.goalZ=nz*amount;
    s.until=t+approach*dt*1000/speed2+140;
  }

  function move(poses,cargo) {
    const t=G.time;
    if (G.selected!==selected || t<now || t-now>500) reset();
    const me=slots[G.selected];
    if (!me) return;
    selected=G.selected;
    const fresh=t>now;
    if (fresh) { last=now;now=t; }
    const dt=(now-last)/1000;
    const decide=fresh && t>=nextPlan;
    if (decide) {
      nextPlan=t+100;
      for (const id of ids) {
        const s=slots[id];
        s.hold=s.anchor=s.egg=s.orb=s.wave=s.circle=false;
        s.radius=.55;
      }
      const rows=windows[Math.floor(t/1000)];
      if (rows) for (const r of rows) if (r.start<=t && t<r.end) slots[r.actor][r.tag]=r.value;
      me.egg=!!cargo?.volatile;
      if (G.practice?.orb) me.orb=G.practice.picked && (G.practice.orb[2]?'紫':'绿');
    }
    for (const id of ids) {
      if (id===selected) continue;
      const s=slots[id], p=poses[id];
      if (!p || p.stale || !(p.hp>0)) { clear(s);continue; }
      if (fresh) {
        if (decide) plan(s,p,me,t,dt);
        s.prevX=s.dx; s.prevZ=s.dz;
        if (s.until>t || s.dx || s.dz) {
          const dx=(s.until>t?s.goalX:0)-s.dx, dz=(s.until>t?s.goalZ:0)-s.dz;
          const scale=Math.min(1,Math.min(dt,.12)*5.5/Math.max(.001,Math.sqrt(dx*dx+dz*dz)));
          if (walkable(p.x+s.dx+dx*scale,p.z+s.dz+dz*scale)) {
            s.dx+=dx*scale;
            s.dz+=dz*scale;
          } else s.dx=s.dz=s.until=0;
        }
        s.x=p.x; s.z=p.z;
        s.previous=s.current;
      }
      if (s.dx || s.dz) {
        p.x+=s.dx; p.z+=s.dz;
        // 由渲染器按移动步态摆腿，不再把脚钉回录像的原始脚印。
        p.path=null;
        if (s.previous && (s.dx!==s.prevX || s.dz!==s.prevZ)) {
          p.speed=Math.max(p.speed,.58);
          p.yaw=Math.atan2(p.x-s.previous.x,p.z-s.previous.z);
        }
      }
      s.current=p;
    }
  }
  function pose(track,t) {
    if (G.mode!=='walk' || t<last || t>now) return recorded(track,t);
    const s=byTrack.get(track);
    if (!s?.current || s.id===selected) return recorded(track,t);
    // 扫碰两端直接复用绘制过的坐标，省掉重复的曲线查找与插值。
    if (t===now) return s.current;
    if (t===last && s.previous) return s.previous;
    const p=recorded(track,t);
    if (!(s.dx || s.dz || s.prevX || s.prevZ) || !s.previous) return p;
    // 帧间扫碰同样要走修正后的路线，不能画面躲过了却仍按原录像扣血。
    const u=(t-last)/(now-last);
    p.x+=s.prevX+(s.dx-s.prevX)*u;
    p.z+=s.prevZ+(s.dz-s.prevZ)*u;
    return p;
  }
  function bind(groups,encounter) {
    index(groups);
    const drive=G.drive;
    G.drive=poses=>{
      if (G.mode==='walk') move(poses,encounter?.heldEgg);
      drive(poses);
    };
  }
  reset();
  return {pose,bind,reset};
}
