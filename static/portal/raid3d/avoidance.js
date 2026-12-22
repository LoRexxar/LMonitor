import {green} from './mechanics.js?v=live14';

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
  let last=-Infinity, now=-Infinity, selected=-1, nextPlan=0, team;
  for (const id of ids) {
    const s={id,tank:kind(id)===0};
    slots[id]=s;
    byTrack.set(D.tracks[id],s);
  }
  function clear(s) {
    s.dx=s.dz=s.prevX=s.prevZ=s.goalX=s.goalZ=s.until=s.wait=0;
    s.escape=s.retry=0;
    s.shelter=null;
    s.current=s.previous=null;
    s.live=false;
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
      if (item.ticks?.length) {
        // 嘲讽读条期可以躲浪；第一口前回圈，此后逐口站定。
        add(actor,at-1200,at,'hold');
        add(actor,at,item.ticks[0]-500,'swap',item.ticks[0]);
        add(actor,item.ticks[0]-500,end,'hold');
      } else if (item.impact || item.share || item.contains || item.shield || item.flight ||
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
  function clearance(me,s) {
    if (me.hold || s.hold || s.swap || s.anchor) return 0;
    if (me.egg && s.egg) return 3.85;
    if (me.orb && s.orb && (me.orb==='紫' || s.orb==='紫')) return 1.85;
    if (me.wave && me.wave===s.wave) {
      const a=me.green, b=s.green;
      return a && b && a+b!==4 ? 3.95 : 0;
    }
    if (me.circle || s.circle) return me.circle && s.circle ? 0 : 2.55;
    if (s.tank || s.egg || s.orb) return 0;
    return Math.max(me.radius,s.radius)+.45;
  }
  // 让路不能在第三人身上制造新的接触。分摊、互补球等主动集合仍按原轨迹执行。
  function spacing(s,q) {
    if (s.egg && q.egg) return 3.05;
    if (s.orb && q.orb && (s.orb==='紫' || q.orb==='紫')) return 1.85;
    if (s.wave && s.wave===q.wave && s.green && q.green && s.green+q.green!==4) return 3.55;
    if (!!s.circle!==!!q.circle) return 2.15;
    return 1.01;
  }
  function safe(id,x,z,t) {
    return walkable(x,z) && !team?.unsafe(id,{x,z},t);
  }
  // 只在选侧时短暂前瞻到交会点。用本帧速度估算近邻位置，保留原路和已选的绕行路线。
  function route(s,gx,gz,eta) {
    const length=Math.max(.001,Math.hypot(gx-s.dx,gz-s.dz));
    const steps=Math.max(1,Math.ceil(eta*10));
    for (let i=1;i<=steps;i++) {
      const dt=eta*i/steps, f=Math.min(1,dt*5.5/length);
      const x=s.x+s.vx*dt+s.dx+(gx-s.dx)*f, z=s.z+s.vz*dt+s.dz+(gz-s.dz)*f;
      if (!safe(s.id,x,z,now+dt*1000)) return false;
      for (const id of ids) {
        const q=slots[id];
        if (q===s || id===selected || !q.live) continue;
        const dx=x-q.x-q.vx*dt, dz=z-q.z-q.vz*dt;
        if (Math.abs(dx)>8 && Math.abs(dx-q.dx)>8 || Math.abs(dz)>8 && Math.abs(dz-q.dz)>8) continue;
        const r=spacing(s,q);
        if (dx*dx+dz*dz<r*r || (dx-q.dx)**2+(dz-q.dz)**2<r*r) return false;
        if (q.until>now && (dx-q.goalX)**2+(dz-q.goalZ)**2<r*r) return false;
      }
    }
    return true;
  }
  // 实走与归位都扫过上一帧到本帧的相对线段。原已重叠时只允许拉开距离。
  function clearPath(s,x,z) {
    const a=s.current, vx=x-a.x, vz=z-a.z;
    for (const id of ids) {
      const q=slots[id];
      if (q===s || !q.live) continue;
      const bx=q.x+q.dx, bz=q.z+q.dz;
      const prev=q.current;
      const dx=a.x-(prev?.x ?? bx), dz=a.z-(prev?.z ?? bz);
      const ex=x-bx, ez=z-bz;
      if (dx*ex>0 && Math.min(Math.abs(dx),Math.abs(ex))>4 ||
          dz*ez>0 && Math.min(Math.abs(dz),Math.abs(ez))>4) continue;
      // 普通站位没有相撞伤害。整团过浪可共用一个缺口，危险携带物仍保留间距。
      if ((s.escape>now || s.swap || s.hold) && spacing(s,q)===1.01) continue;
      const r=spacing(s,q), ux=ex-dx, uz=ez-dz, dot=dx*ux+dz*uz;
      if (dot>=0) continue;
      const u=Math.min(1,-dot/(ux*ux+uz*uz));
      if ((dx+u*ux)**2+(dz+u*uz)**2<r*r) return false;
    }
    const steps=Math.max(1,Math.ceil(Math.hypot(vx,vz)/.3),Math.ceil((now-last)/40));
    for (let i=1;i<=steps;i++) {
      const f=i/steps;
      if (!safe(s.id,a.x+vx*f,a.z+vz*f,last+(now-last)*f)) return false;
    }
    return true;
  }
  // 等在原地也可能被另一名移动队友堵住。只在确实被夹时寻找一步内的出口。
  function sidestep(s,x,z,dt) {
    const p=s.current;
    if (clearPath(s,p.x,p.z)) return p;
    const heading=Math.atan2(z-p.z,x-p.x), stride=Math.min(.12,dt)*8;
    for (const turn of [0,1,-1,2,-2,3,-3,4,-4,5,-5,6]) {
      const a=heading+turn*Math.PI/6, u=p.x+Math.cos(a)*stride, v=p.z+Math.sin(a)*stride;
      if (clearPath(s,u,v)) return {x:u,z:v};
    }
    return p;
  }
  // 宽浪交叉时，第一道的边缘可能在第二道浪正中。按实际列宽同时找两道浪的空隙。
  function shelter(s,t,at) {
    const from=s.current, waves=team.waves;
    const wide=waves.some(w=>w.width>=18);
    const limit=Math.min(wide ? 48 : 8,(at-t)*.0078);
    for (let r=0;r<=limit;r+=wide?2:.7) for (let j=0;j<(r?24:1);j++) {
      const angle=(j+s.id*.13)*Math.PI/12;
      const x=from.x+r*Math.cos(angle),z=from.z+r*Math.sin(angle);
      if (!walkable(x,z)) continue;
      let until=at+700, ok=true;
      for (const w of waves) {
        const u=Math.sin(w.a),v=Math.cos(w.a);
        const along=(x-w.p.x)*u+(z-w.p.z)*v;
        const lateral=(x-w.p.x)*v-(z-w.p.z)*u;
        const passing=w.m+1000*along/w.speed;
        if (passing<t-620 || passing>w.end+500) continue;
        if (Math.abs(lateral)<(w.sample?w.width/2+.14:w.width*1.12+1)) {ok=false;break;}
        until=Math.max(until,passing+800);
      }
      if (!ok) continue;
      for (let m=t+100;m<t+r*125;m+=100) {
        const f=(m-t)/(r*125);
        if (!safe(s.id,from.x+(x-from.x)*f,from.z+(z-from.z)*f,m)) {ok=false;break;}
      }
      if (ok) {
        s.shelter={x,z};
        s.escape=s.until=until;
        return true;
      }
    }
    return false;
  }
  // 只看已经预警的浪。利用实录路线找交会点，提前侧移到最近的安全缺口。
  // 同时检查正交浪、尾流和其他技能。所有路线仍要通过当帧实际扫碰。
  function escape(s,t) {
    if (!team?.waves?.length || !s.current || s.escape>t || s.retry>t) return;
    const waves=team.waves;
    let first,at,p;
    const track=D.tracks[s.id];
    for (let m=t+100;m<=t+5400;m+=125) {
      p=recorded(track,m);
      if (p.stale || !p.hp) break;
      for (const w of waves) {
        if (m<w.m || m>w.end || (w.actor===s.id && m<w.m+400)) continue;
        if (w.touches(p,m)) {first=w;at=m;break;}
      }
      if (first) break;
    }
    if (!first) {s.retry=t+220;return;}
    s.retry=t+240;
    s.shelter=null;
    if (s.swap && at>s.swap-500) return;
    if (!(s.egg || s.orb || s.swap) && shelter(s,t,at)) return;
    const a=first.a, nx=Math.cos(a), nz=-Math.sin(a);
    const side=(p.x-first.p.x)*nx+(p.z-first.p.z)*nz<0 ? -1 : 1;
    const limit=Math.min(28,Math.max(5,(at-t)*.008+1));
    const end=Math.min(at+790,s.swap ? s.swap-500 : Infinity);
    // 一次评估中的候选路线共用轨迹采样。
    const path=[];
    for (let m=at-300;m<=end;m+=100) path.push([m,recorded(track,m)]);
    for (let gap=.65;gap<limit;gap+=.65) {
      for (const sign of [side,-side]) {
        const x=nx*gap*sign,z=nz*gap*sign;
        if (!walkable(p.x+x,p.z+z)) continue;
        let ok=true;
        for (const [m,q] of path) {
          const point={x:q.x+x,z:q.z+z};
          if (team.unsafe(s.id,point,m)) {ok=false;break;}
        }
        if (!ok) continue;
        s.goalX=x;
        s.goalZ=z;
        s.escape=s.until=end;
        return;
      }
    }
  }
  function plan(s,p,me,t) {
    s.wait=0;
    const x=p.x-G.hero.x, z=p.z-G.hero.z;
    const {vx,vz}=s;
    const speed2=vx*vx+vz*vz;
    if (x*x+z*z>144 || !s.current || !me.live) {
      s.until=0;
      return;
    }
    const gap=clearance(me,s);
    if (!gap) { s.until=0; return; }
    // 只对队友自己正在接近的路线让行。玩家主动扑向静止队友时不能把人推开。
    const approach=-(x*vx+z*vz);
    // 已经绕到旁边时，不要因队友减速或折返过早切回正中。
    if (s.until>t && x*x+z*z<gap*gap) s.until=t+240;
    if (speed2<1 || approach<=0 || approach>speed2*1.15) return;
    const speed=Math.sqrt(speed2), nx=-vz/speed, nz=vx/speed;
    const side=x*nx+z*nz;
    if (Math.abs(side)>=gap) return;
    // 交会前保持同一侧，避免迎面接近时左右摇摆。选择偏移前先检查边界和孔洞。
    let direction=s.until>t ? s.goalX*nx+s.goalZ*nz : side;
    if (Math.abs(direction)<.001) direction=s.id%2 ? 1 : -1;
    const eta=approach/speed2;
    for (const sign of direction<0 ? [-1,1] : [1,-1]) {
      const amount=sign*gap-side, gx=nx*amount, gz=nz*amount;
      if (Math.abs(amount)>4 || !walkable(p.x+gx,p.z+gz)) continue;
      if (!route(s,gx,gz,eta)) continue;
      s.goalX=gx;
      s.goalZ=gz;
      s.until=t+eta*1000+140;
      return;
    }
    s.until=0;
    s.wait=t+125;
  }

  // 窄处的避让者可能同时被两个携带者夹住。后方赶来的队友也需看见已让出的新位置。
  function blockedAhead(s,dt) {
    if (s.tank || s.hold || s.anchor || s.escape>now || !s.current || s.vx*s.vx+s.vz*s.vz<1) return false;
    for (const q of moving) {
      if (q===s || q.escape>now || (!q.dx && !q.dz)) continue;
      const x=s.x-q.x, z=s.z-q.z, r=spacing(s,q);
      if (x*x+z*z<r*r) continue;
      const dx=x-q.dx,dz=z-q.dz;
      const limit=r+Math.min(1.6,dt*14);
      if (dx*dx+dz*dz<=limit*limit && dx*s.vx+dz*s.vz<0) return true;
    }
    return false;
  }
  const moving=[];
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
    if (decide) team?.prepare?.(t);
    if (fresh) {
      if (decide) nextPlan=t+100;
      for (const id of ids) {
        const s=slots[id];
        s.swap=s.hold=s.anchor=s.egg=s.orb=s.wave=s.circle=false;
        s.radius=.55;
      }
      const rows=windows[Math.floor(t/1000)];
      if (rows) for (const r of rows) if (r.start<=t && t<r.end) slots[r.actor][r.tag]=r.value;
      me.egg=!!cargo?.volatile;
      if (G.practice?.orb) me.orb=G.practice.picked && (G.practice.orb[2]?'紫':'绿');
      moving.length=0;
      // 在改写任何坐标前记录全团原位。后处理的队员也能看到前面已确定的偏移。
      for (const id of ids) {
        const s=slots[id], p=id===selected ? G.hero : poses[id];
        if (!p || p.stale || (id!==selected && !(p.hp>0)) || (team && !team.alive(id))) {
          clear(s);
          continue;
        }
        s.vx=s.current ? (p.x-s.x)/dt : 0;
        s.vz=s.current ? (p.z-s.z)/dt : 0;
        if (s.vx*s.vx+s.vz*s.vz>196) {
          // 跑速与采样间隔不恒定。只有真实跨区的位移才应丢弃已选的避浪位置。
          if (s.escape<=t || (p.x-s.x)**2+(p.z-s.z)**2>256) clear(s);
          s.vx=s.vz=0;
        }
        s.live=true;
        if (s.dx || s.dz) moving.push(s);
        s.green=s.wave && green(s.wave,id,t);
        s.x=p.x; s.z=p.z;
        s.prevX=s.dx; s.prevZ=s.dz;
        s.previous=s.current;
      }
    }
    for (const id of ids) {
      if (id===selected) continue;
      const s=slots[id], p=poses[id];
      if (!s.live || !p) continue;
      if (fresh) {
        if (decide && !s.hold && !s.anchor) escape(s,t);
        if (s.hold || s.anchor) s.escape=s.until=s.wait=0;
        else if (s.escape<=t) {
          if (me.hold) s.until=s.wait=0;
          else if (decide) plan(s,p,me,t);
        }
        if (s.until>t || s.wait>t || s.dx || s.dz || (moving.length && blockedAhead(s,dt))) {
          const anchor=s.escape>t && s.shelter;
          const dx=anchor ? anchor.x-s.current.x : (s.until>t?s.goalX:0)-s.dx;
          const dz=anchor ? anchor.z-s.current.z : (s.until>t?s.goalZ:0)-s.dz;
          const scale=Math.min(1,Math.min(dt,.12)*(s.escape>t || s.swap || s.hold ? 8 : 5.5)/Math.max(.001,Math.sqrt(dx*dx+dz*dz)));
          const x=(anchor?s.current.x:p.x+s.dx)+dx*scale, z=(anchor?s.current.z:p.z+s.dz)+dz*scale;
          if (clearPath(s,x,z)) {
            s.dx=anchor ? x-p.x : s.dx+dx*scale;
            s.dz=anchor ? z-p.z : s.dz+dz*scale;
          } else if ((!dx && !dz) || !clearPath(s,p.x+s.dx,p.z+s.dz)) {
            // 动态危险封路时先减速，不能直接清空偏移跳回实录。
            const a=s.current, mx=(a.x+x)/2, mz=(a.z+z)/2;
            const half=clearPath(s,mx,mz);
            const next=half ? {x:mx,z:mz} : sidestep(s,x,z,dt);
            s.dx=next.x-p.x;
            s.dz=next.z-p.z;
          }
        }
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
    }
    if (fresh) {
      for (const id of ids) if (slots[id].live)
        slots[id].current=id===selected ? {x:G.hero.x,z:G.hero.z} : poses[id];
      team?.step(poses,t,cargo);
    } else team?.redraw?.(poses);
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
  function bind(groups,encounter,groupState) {
    team=groupState;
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
