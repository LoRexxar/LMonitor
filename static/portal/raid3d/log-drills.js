// 教学和练习共用战斗毫秒与场地坐标。只读施法/点名，实际接触、伤害和成败由练习重新结算。
export const roles = ['tank','melee','ranged','healer'];
const dist = (a,b) => Math.hypot(a.x-b.x,a.z-b.z);
const center = {x:0,z:0};
const polar = (a,r,c=center) => ({x:c.x+Math.sin(a)*r,z:c.z+Math.cos(a)*r});
const angle = (p,c=center) => Math.atan2(p.x-c.x,p.z-c.z);
const lerp = (a,b,f) => ({x:a.x+(b.x-a.x)*f,z:a.z+(b.z-a.z)*f});
const nearLine = (p,a,b) => {
  const x=b.x-a.x,z=b.z-a.z;
  const u=((p.x-a.x)*x+(p.z-a.z)*z)/(x*x+z*z||1);
  return u>=0 && u<=1 && dist(p,lerp(a,b,u))<2;
};
const inCone = (p,e) => dist(p,e)<e.r && Math.cos(angle(p,e)-e.yaw)>Math.cos(e.angle/2);
const pos = e => ({x:e.at?.[0]||0,z:e.at?.[1]||0});
const text = {
  rain:'靠近队友扛过四次雨伤', bubble:'拦住靠近水泡的鱼人', shield:'优先转火泡鳍霜鳞鱼',
  blade:'避开坦克，准备下一轮寒霜', jet:'离开水柱，给坦克留冲冰路线',
  frost:'避开点名路径，准备接球', orb:'错开接球，避开残留冰霜', wave:'横移躲开五道漩涡',
  pop:'背后留空，击退后回场', swarm:'转火虫群，注意甲虫爆炸', beetle:'错开甲虫接触，避免连续爆炸',
  fan:'离开巨虫正面扇形', ruin:'让开坦克和落痕', light:'触碰金色圣光，挡住熄灭',
  fear:'远离被点名者', dark:'保持在金色壁垒内', grip:'被抓后向内走，等待救援',
  shard:'站到碎片飞行路线上拦截', shine:'跟到壁垒消散，集中输出', stun:'昏迷期间等待最后的圣光',
  eclipse:'保持输出，避开碎片', gate:'避开紫圈和门口', negate:'远离进门坦克和复稳爆炸',
};
const timing = {
  '深渊之雨':'rain','诱人水泡':'bubble','水雾护盾':'shield','冰刃乱舞':'blade','水流喷射':'jet',
  '刺骨寒霜':'frost','激荡漩涡':'wave','嘭！ · 全团击退':'pop','虚空虫群':'swarm','肠胃反应':'beetle',
  '烈毒咆哮':'fan','黑暗毁灭':'ruin','熄灭 · 接圣光':'light','不可名状之怖':'fear',
  '窒息黑暗':'dark','深渊攫取':'grip','蚀日碎片 · 拦截':'shard','神圣光辉':'shine',
  '冥河怒嚎':'stun','八重蚀日':'eclipse','虚无之门 · 点名':'gate','湮消':'negate',
};

// 减层、移除和击杀会提前结束原光环。不能把原队伍成功处理的时刻当成玩家的截止时间。
export function planDrills(data,boss) {
  const members=data.actors.filter(a=>a.family==='Player');
  const mythic=data.difficulty===5, events=[];
  const phases=boss.cycles.map((i,n)=>({id:'stage-'+n,phase:n,label:boss.rows[i].phase,
    start:boss.rows[i].s*1000,end:boss.rows[boss.cycles[n+1]]?.s*1000||data.duration}));
  const transition=data.track.specials.find(e=>e.label==='冥河怒嚎')?.a;
  if(transition) phases[1].end=phases[2].start=transition;
  const duration={blade:6200,bubble:10000,swarm:10000,shield:7500,beetle:6800,negate:12000,
    grip:6500,shard:5600,orb:10000,pop:3200,gate:5000,frost:4500,ruin:6200,shine:5200};
  function add(type,e,a=e.a) {
    const end=Math.min(transition && a<transition ? transition : data.duration,duration[type] ? a+duration[type] : e.b);
    if(type==='swarm' && end-a<5000 || type==='fear' && end-a<4500) return;
    const prev=events.find(v=>v.type===type && Math.abs(v.at-a)<(type==='shield'?4500:300));
    if (prev) { prev.marks.push(e); return; }
    const id=type+'-'+a;
    events.push({id,type,at:a,end,marks:[e],label:type==='orb'?'冰霜宝珠':e.label.split(' · ')[0],
      phase:phases.findLastIndex(p=>p.start<=a)});
  }
  for(const e of data.track.specials) {
    const type=timing[e.label];
    if(!type) continue;
    if(type==='shard') add(type,e,Math.max(0,e.a-3600));
    else add(type,e);
    if(type==='frost') add('orb',e,e.a+4500);
  }
  events.sort((a,b)=>a.at-b.at);
  const bossId=data.actors.find(a=>a.is_boss && data.track.scene.primary.includes(+a.guid.split('-')[5])).id;
  function duty(e,actor) {
    const {role,id}=actor, tank=role==='tank', heal=role==='healer';
    const marked=e.marks.some(m=>m.id===id);
    const type=e.type;
    if(type==='light') return ['接圣光',text.light];
    if(type==='negate' && marked) return ['湮消',mythic?'提速后连续进三道门':'带湮消进门解除'];
    if(type==='frost' && marked) return ['刺骨寒霜','离开人群，持续移动分开放三颗球'];
    if(type==='orb' && !tank) return ['接球',mythic?'错开爆裂，触碰一颗球后离开':'触碰一颗宝珠，离开冰面'];
    if(type==='gate' && marked) return ['放门','出人群放门，留出坦克通路'];
    if(type==='fear' && marked) return ['恐惧','离开人群，避免尖啸波及队友'];
    if(type==='grip' && heal) return ['救援','靠近被抓队友，E 刷穿吸收'];
    if(type==='shard' && marked && !heal && !tank) return ['拦碎片',text.shard];
    if(type==='rain' && heal) return ['群疗','雨落时按 E 群疗'];
    if(['jet','blade','ruin'].includes(type) && tank) return marked ?
       ['承伤',type==='jet'?'开减伤，把水柱对准冰面':type==='blade'?'按 E 开减伤，扛住连击':'开减伤并远离队友落痕'] :
       ['换坦','伤害结束时按 E 嘲讽交接'];
    if(type==='swarm' && tank) return ['分拉','按 E 接怪，远离首领'];
    if(['bubble','shield','swarm'].includes(type) && !heal) return ['转火','进入射程，按 E 拦截小怪'];
    if((type==='shine'||type==='eclipse' && e.end-e.at>2200) && !heal) return ['爆发','按 E 集中输出'];
    return ['',text[type]];
  }
  // 场地半径取本场可观测的最大活动范围，不能将日志里合法的远端门判作出界。
  const {x,y}=data.track.scene;
  let edge=55;
  for(const p of members) for(const [,px,py] of data.points[p.id])
    edge=Math.max(edge,Math.ceil(Math.hypot(px-x,py-y))+3);
  return {data,bossId,members,events,phases,mythic,duty,edge};
}

export function routeFor(plan,actor) {
  return plan.phases.map(p=>({...p,route:{actor:actor.id},
    items:plan.events.filter(e=>e.phase===p.phase).map(e=>{
      const [job,hint]=plan.duty(e,actor);
      return {...e,hint,actor:actor.id,label:e.label+(job?' · '+job:''),job};
    })}));
}

// 所有坐标均使用回放渲染器的 x,z 平面。生命、移动速度、射程和未记录的轨迹仅用于训练。
export function createDrill(plan,actor,route) {
  const {data,members,bossId,mythic}=plan, scene=data.track.scene;
  const start=route.start, end=Math.min(data.duration,route.end);
  function recorded(id,t) {
    const seq=data.points[id];
    if(!seq?.length) return null;
    let i=0,j=seq.length;
    while(i<j){const k=(i+j)>>1;if(seq[k][0]<=t)i=k+1;else j=k;}
    const [a,x,y]=seq[Math.max(0,i-1)], b=seq[i];
    const pos={x:scene.y-y,z:scene.x-x};
    if(b && b[0]>a && b[0]-a<3500 && t>a) return lerp(pos,{x:scene.y-b[2],z:scene.x-b[1]},(t-a)/(b[0]-a));
    return pos;
  }
  const roster=members.map(a=>({...a,...recorded(a.id,start),hp:100,stacks:0,ice:0,
    dot:0,guard:0,hurt:new Map(),jump:0,aim:0}));
  const me=roster.find(a=>a.id===actor.id);
  const byId=id=>roster.find(p=>p.id===id);
  // 练习中的鱼人、护盾目标、虫群和甲虫以本次交互为准，不能叠放原录像的同类目标。
  const simulated=new Set(data.actors.filter(a=>[253032,257892,268192,268194].includes(+a.guid?.split('-')[5])).map(a=>a.id));
  const timeline=plan.events.filter(e=>e.end>start && e.at<end &&
    (e.at>=start || ['dark','wave','stun'].includes(e.type))).map(e=>({...e,
    targets:e.marks.map(m=>byId(m.id)).filter(Boolean),used:new Set(),next:e.at}));
  let time=start, boss=recorded(bossId,time), hazards=[], objects=[], live=[], result=null;
  let task=null, message='', until=0, hurt=null, lastHeal=0, lastAttack=0, lastIce=-1e5;
  const tasks=route.items.map(e=>({...e,done:false}));
  const focus=e=>e && tasks.find(g=>g.id===e.id);
  const point=(p,r=0)=>({x:p.x,z:p.z,r});
  const spawn=(type,p,r,life,extra={})=>{
    const o={type,...point(p,r),a:time,b:time+life,...extra};
    objects.push(o);
    return o;
  };
  function finish(status,reason) {
    if(!result) result={status,reason,time};
  }
  function tell(s) { message=s;until=time+1400; }
  function damage(p,n,reason,cd=0) {
    if(!p.hp || (p.hurt.get(reason)||0)>time) return;
    p.hurt.set(reason,time+cd);
    p.hp=Math.max(0,p.hp-n);
    if(p===me) {
      hurt={time,reason,n};
      if(!p.hp) finish('death',reason);
    }
  }
  function raidHit(n,reason) { for(const p of roster) damage(p,n,reason); }
  function done(e) {
    const g=focus(e);
    if(g && !g.done){g.done=true;tell('完成 · '+g.label);}
  }
  function taskFail(e,reason) {
    if(focus(e) && !focus(e).done && !route.free) finish('fail',reason);
  }
  function nearest(p,items) {
    let best=null,d=Infinity;
    for(const o of items){const q=dist(p,o);if(q<d){best=o;d=q;}}
    return best;
  }
  const of=type=>objects.filter(o=>o.type===type && o.b>time);
  function move(p,goal,delta) {
    const d=dist(p,goal);
    if(d<.01) return;
    p.facing=angle(goal,p)-Math.PI;
    Object.assign(p,lerp(p,goal,Math.min(1,delta/d)));
  }
  // 从一个阶段或一项机制中途接管时，仅恢复此前已落地、尚未消失的场地物件。
  for(const v of data.track.specials) if(v.a<start && v.b>start && ['portal','scar'].includes(v.style))
    spawn(v.style,pos(v),v.r,v.style==='portal'?end-start:v.b-start,{next:start+1200});
  function open(e) {
    e.started=true;
    const m=e.marks[0],kind=e.type;
    if(kind==='light') {
      // 本场的落光坐标缺失。按队员当前站位沿内侧散布可触碰的光粒。
      for(const p of roster) if(p.hp) {
        const a=angle(p)+.3;
        const v=polar(a,Math.max(4,Math.min(20,dist(p,center)-5)));
        spawn('light',v,1.7,e.end-time,{owner:p.id,event:e});
      }
    }
    if(kind==='negate') for(const p of e.targets) p.layers=mythic?3:1;
    if(kind==='grip') for(const p of e.targets) p.grab=e;
    if(kind==='shard') {
      const scars=of('scar');
      for(const mark of e.marks) {
        const origin=nearest(recorded(mark.id,mark.a)||center,scars)||recorded(mark.id,mark.a)||polar(mark.id,22);
        spawn('shard',origin,1.85,e.end-time,{from:point(origin),event:e,owner:mark.id});
      }
    }
    if(kind==='shard' && focus(e)?.job && !route.free)
      nearest(me,of('shard').filter(o=>o.event===e)).reserved=true;
    if(['swarm','bubble','shield'].includes(kind)) {
      const target=kind==='shield'?nearest(me,e.marks.map(pos)):polar(angle(boss)+1.1,kind==='bubble'?26:18);
      const npc=kind==='shield'?257892:kind==='bubble'?253032:268192;
      spawn(kind==='shield'?'guard':'add',target,2.6,e.end-time,{event:e,hp:100,npc});
    }
    if(kind==='beetle') for(const [i,mark] of e.marks.entries())
      spawn('beetle',pos(mark),1.7,4000+i*1250,{event:e,npc:268194});
    if(kind==='pop') {
      raidHit(24,'嘭！');
      for(const p of roster) Object.assign(p,polar(angle(p),dist(p,center)+11));
    }
    if(kind==='fan') e.fan={...m,...pos(m)};
    if(kind==='stun') objects=objects.filter(o=>!['scar','shard','add','beetle'].includes(o.type));
    if(kind==='eclipse') raidHit(16,'八重蚀日');
    if(kind==='frost') e.next=e.at+1500;
    if(kind==='frost') {
      // 每人保留一条连续落球路线，避开其他点名者未来三次落点。
      const paths=[];
      for(const p of e.targets) {
        let best=Infinity;
        for(let i=0;i<24;i++) {
          const a=i*Math.PI/12, path=[10,20,30].map(r=>polar(a,r,p));
          let cost=Math.abs(dist(path[2],center)-38);
          for(const q of path) {
            for(const lane of paths) for(const v of lane) cost+=Math.max(0,8-dist(q,v))*30;
            for(const v of roster) if(v!==p) cost+=Math.max(0,5-dist(q,v))*2;
            for(const o of of('ice')) cost+=Math.max(0,6-dist(q,o))*4;
          }
          if(cost<best) {best=cost;p.dest=path[2];}
        }
        paths.push([lerp(p,p.dest,1/3),lerp(p,p.dest,2/3),p.dest]);
      }
    }
    if(kind==='gate' || kind==='fear' || kind==='ruin') {
      for(const p of e.targets) {
        const far=kind==='gate'?26:Math.min(33,(wall?.r||42)-8);
        // 以点名者当前方位寻找可达的空地，避免把全团引向同一个固定落点。
        let best=Infinity;
        for(let i=0;i<36;i++) {
          const q=polar(i*Math.PI/18,far);
          let cost=dist(q,p);
          for(const other of roster) if(p!==other && other.hp) {
            const booked=other.dest && e.targets.includes(other);
            cost+=Math.max(0,12-dist(q,other.dest||other))*(booked?25:2);
          }
          for(const o of objects) if(['scar','portal','ice'].includes(o.type)) cost+=Math.max(0,10-dist(q,o))*4;
          if(cost<best){best=cost;p.dest=q;}
        }
      }
    }
    if(kind==='orb') {
      const balls=of('ball');
      if(!balls.length && start>e.at-4500) {
        for(const b of data.track.specials.filter(v=>v.style==='frost'&&!v.id && Math.abs(v.a-e.at)<4100))
          spawn('ball',pos(b),1.5,10800);
      }
      const pick=nearest(me,of('ball'));
      if(pick && focus(e)?.job && !route.free) pick.reserved=true;
    }
  }
  function action(e) {
    const job=focus(e)?.job;
    if(!job || focus(e).done) return '';
    if(job==='换坦') return time>=e.end-2400?'嘲讽':'';
    if(job==='承伤' && !e.protected) return '减伤';
    if(job==='群疗') return '群疗';
    if(job==='救援') return '解除吸收';
    if(job==='分拉' && !e.pulled) return '接怪';
    if(job==='爆发') return '爆发';
    if(job==='转火') return '转火';
    return '';
  }
  function act() {
    if(result || me.stun) return;
    const e=live.find(v=>action(v)),name=e && action(e);
    if(!name){tell('当前无需按键');return;}
    if(name==='减伤') me.guard=e.end+200;
    if(name==='群疗') for(const p of roster) if(p.hp && dist(p,me)<34) p.hp=Math.min(100,p.hp+40);
    if(name==='解除吸收') {
      const target=nearest(me,e.targets.filter(p=>p.grab===e));
      if(!target || dist(me,target)>32){tell('靠近被抓的队友');return;}
      for(const p of e.targets) if(p.grab===e && dist(p,me)<=32) p.grab=null;
    }
    if(name==='接怪' || name==='转火') {
      const mob=objects.find(o=>o.event===e);
      if(!mob || dist(me,mob)>(me.role==='melee'?8:36)){tell('靠近标记小怪');return;}
      if(name==='接怪') { mob.tank=me; tell('带离首领 12 码');e.pulled=true;return; }
      mob.b=time;
    }
    if(name==='爆发') {
      if(dist(me,boss)>(me.role==='ranged'?40:12)){tell('靠近首领再爆发');return;}
      me.aim=point(boss);me.auto=true;lastAttack=time;
    }
    if(name==='减伤') {e.protected=true;tell('减伤已开启');return;}
    done(e);
  }
  function resolve(e) {
    const g=focus(e), type=e.type;
    if(['fear','gate','ruin','frost'].includes(type)) for(const p of e.targets) p.dest=null;
    if(type==='light') for(const p of roster) {
      if(!e.used.has(p.id)) damage(p,110,'熄灭时没有圣光之拥');
      else damage(p,9,'熄灭');
    }
    if(type==='stun') for(const p of roster) if(p.hp) p.hp=100;
    if(type==='dark') objects=objects.filter(o=>o.type!=='shard');
    if(type==='orb' && time>=e.end) for(const o of of('ball')) {raidHit(28,'冰霜宝珠碎裂');o.b=time;}
    if(type==='negate') for(const p of e.targets) if(p.layers) damage(p,120,'湮消未解除');
    if(type==='grip') for(const p of e.targets) if(p.grab===e) {
      damage(p,110,'深渊攫取未解除');p.grab=null;
    }
    if(type==='fear' || type==='gate') for(const p of e.targets) {
      const exposed=roster.filter(q=>q!==p && q.hp && dist(q,p)<(type==='fear'?8:5));
      if(type==='gate') spawn('portal',p,2.7,end-time+50,{next:time+1200});
      for(const q of exposed) damage(q,type==='fear'?36:44,type==='fear'?'极度恐惧':'虚无之门');
      if(p===me) {
        if(exposed.length) taskFail(e,'点名没有离开队友，波及 '+exposed.length+' 人');
        else done(e);
      }
    }

    if(!g) return;
    if(!g.job || g.job==='刺骨寒霜' || g.job==='承伤'&&e.protected) done(e);
    if(!g.done) taskFail(e,'未完成'+g.label+' · '+g.hint);
  }
  function missShard(o) {
    raidHit(22,'碎片命中莉亚德琳');o.b=time;
    const activeWall=live.find(v=>v.type==='dark');
    if(activeWall && wall) {
      activeWall.lost=(activeWall.lost||0)+2;
      // 即使本次漏拦刚好触发失败，停帧也要画出已经收缩的壁垒。
      wall.r=Math.max(6,wall.r-2);
    }
  }
  function nextGoal(p) {
    if(p.layers) return nearest(p,of('portal'));
    if(p.grab) return center;
    for(const e of live) {
      if(e.type==='light' && !e.used.has(p.id)) return of('light').find(o=>o.owner===p.id);
      if(['fear','ruin','gate','frost'].includes(e.type) && e.targets.includes(p)) {
        if(e.type==='ruin' && e.fired) return p===me?null:p.assignment;
        if(!p.dest) continue;
        return p.dest;
      }
    }
    if(p===me) {
      const e=live.find(v=>action(v));
      if(e && action(e)==='爆发') return boss;
      if(e?.type==='grip') return nearest(p,e.targets);
      if(e && ['swarm','shield','bubble'].includes(e.type)) return objects.find(o=>o.event===e);
      if(live.some(e=>e.type==='orb'&&focus(e)?.job&&!focus(e).done)) return of('ball').find(o=>o.reserved);
      if(live.some(e=>e.type==='shard'&&focus(e)?.job&&!focus(e).done)) return of('shard').find(o=>o.reserved);
      return null;
    }
    return p.assignment;
  }
  let wall,beam,whirls=[],lastPlan=-Infinity;
  function assign() {
    // 只在低频更新队友路径；所有接触仍使用同一小步长。每颗球只分配给一名存活队友。
    for(const p of roster) p.assignment=null;
    for(const o of objects) {
      if(o.reserved || o.b<=time || !['ball','shard'].includes(o.type)) continue;
      const ice=o.type==='ball';
      // 爆裂间隔只限制触碰，不能让所有接球者在间隔内反复原路折返。
      if(ice && time-o.a<750) continue;
      const candidates=roster.filter(p=>p!==me && p.hp && !p.grab && !p.assignment && !p.layers &&
        !live.some(e=>e.type==='frost' && e.targets.includes(p)) && (!ice || p.ice<time));
      const p=nearest(o,candidates);
      if(p) p.assignment=o;
    }
  }
  function avoid(p,goal) {
    let x=goal.x,z=goal.z;
    const dodge=o=>{
      const d=dist(p,o);
      if(d>o.r+3) return;
      const a=angle(p,o),push=o.r+3-d;
      x+=Math.sin(a)*push*2;z+=Math.cos(a)*push*2;
    };
    for(const q of roster) if(q!==p && q.hp && Math.abs(q.x-p.x)<3 && Math.abs(q.z-p.z)<3) {
      const d=dist(p,q);
      if(d<1.55) {const a=angle(p,q);x+=Math.sin(a)*2;z+=Math.cos(a)*2;}
    }
    for(const o of hazards) if(!p.layers || o.type!=='void') {
      if(o.type==='ice' && p.assignment?.type==='ball' && dist(o,p.assignment)<6) continue;
      dodge(o);
    }
    if(!p.dest && !p.assignment) for(const e of live) if(['gate','fear','ruin','frost'].includes(e.type))
      for(const q of e.targets) if(q!==p && q.hp && dist(p,q)<11) {
        const a=angle(p,q),force=12-dist(p,q);
        x+=Math.sin(a)*force*3;z+=Math.cos(a)*force*3;
      }
    if(beam && p!==beam.p && nearLine(p,beam.from,beam.to)) {
      const a=angle(beam.to,beam.from)+Math.PI/2;
      x+=Math.sin(a)*5;z+=Math.cos(a)*5;
    }
    const fan=live.find(v=>v.fan)?.fan;
    if(fan && inCone(p,fan)) return polar(fan.yaw+(Math.sin(angle(p,fan)-fan.yaw)>0?1:-1)*1.4,11,fan);
    if(wall && Math.hypot(x,z)>wall.r-1.5 && !p.layers) return polar(Math.atan2(x,z),wall.r-1.5);
    return {x,z};
  }
  function tick(e) {
    const m=e.marks[0],kind=e.type,age=time-e.at;
    if(kind==='dark') wall={...pos(m),r:Math.max(6,m.r*(1-.73*age/(e.end-e.at))-(e.lost||0))};
    if(kind==='wave') {
      for(let j=0;j<5;j++) whirls.push({...polar(j*2*Math.PI/5+age/(e.end-e.at)*.65,
        m.r*(1-Math.max(0,(time-m.cast)/(e.end-m.cast))),pos(m)),r:3.5,type:'wave'});
    }
    if(kind==='jet' && e.targets[0]) {
      const p=e.targets[0];
      beam={from:boss,to:polar(angle(p,boss),55,boss),p};
      for(const o of of('ice')) if(nearLine(o,boss,beam.to)) o.b=time;
    }
    if(kind==='grip' && age>2400 && !focus(e)?.job) for(const p of e.targets) if(p.grab===e) p.grab=null;
    if(kind==='fan' && !e.fired && time>=m.cast) {
      e.fired=true;
      for(const p of roster) if(inCone(p,e.fan)) damage(p,85,'烈毒咆哮');
    }
    if(kind==='ruin' && !e.fired && time>=m.b) {
      e.fired=true;
      for(const p of e.targets) {
        const others=roster.filter(q=>q!==p && q.hp && dist(q,p)<7);
        for(const q of others) damage(q,80,'黑暗毁灭');
        damage(p,p===me && p.guard<time?96:27,'黑暗毁灭');
        if(p===me && others.length && !route.free) finish('fail','黑暗毁灭波及 '+others.length+' 名队友');
        spawn('scar',p,3,180000,{owner:p.id});
      }
    }
    if(time<e.next) return;
    e.next+=kind==='frost'?1500:1000;
    if(kind==='rain') raidHit(12,'深渊之雨');
    if(kind==='jet'||kind==='blade') for(const p of e.targets) {
      damage(p,p===me && p.guard<time?19:7,e.label);
      if(kind==='jet') Object.assign(p,polar(angle(p,boss),dist(p,boss)+1.3,boss));
    }
    if(kind==='frost') for(const p of e.targets) {
      if(!p.hp) continue;
      damage(p,7,'刺骨寒霜');
      if(p===me && objects.some(o=>['ball','ice'].includes(o.type)&&dist(o,p)<2.6))
        taskFail(e,'落球重叠，点名期间要持续移动');
      spawn('ball',p,1.5,14500,{owner:p.id});
    }
  }
  function touch(o,dt) {
    const age=time-o.a;
    if(o.type==='void') Object.assign(o,polar(o.yaw,dt*9,o));
    if(o.type==='shard') Object.assign(o,lerp(o.from,center,Math.min(1,age/5600)));
    if(o.type==='portal' && time>=o.next) {
      o.next+=4400;
      for(let j=0;j<3;j++) spawn('void',o,1.25,3550,{yaw:angle(center,o)+j*2*Math.PI/3+age*.0002});
    }
    if(o.type==='beetle') {
      const target=nearest(o,roster.filter(q=>q.hp));
      if(target) {
        o.yaw=angle(target,o);
        move(o,target,dt*3);
      }
      if(target && dist(target,o)<=o.r || time+50>=o.b) {
        raidHit(14,'肠胃反应');o.b=time;
      }
    }
    if(o.type==='add'||o.type==='guard') {
      const water=o.event.type==='bubble';
      o.yaw=angle(o.tank||center,o);
      if(o.tank) {
        move(o,o.tank,dt*7);
        if(dist(o,boss)>=12 && dist(o,me)<9) done(o.event);
      } else if(water) move(o,center,dt*2);
      if(!focus(o.event)?.job && age>5100) o.b=time;
      if((water && dist(o,center)<=6.1 || time+50>=o.b && o.b>time) && !focus(o.event)?.done)
        raidHit(35,water?'鱼人进入水泡':'小怪未处理');
    }
    for(const p of roster) {
      if(!p.hp || o.b<=time || Math.abs(o.x-p.x)>o.r || dist(p,o)>o.r) continue;
      if(o.type==='light' && !o.event.used.has(p.id)) {
        if(p!==me && o.owner!==p.id) continue;
        // 接走另一个人的光后，把自己尚未消耗的光留给对方。
        const own=objects.find(v=>v.type==='light'&&v.owner===p.id&&v.b>time);
        if(own) own.owner=o.owner;
        o.event.used.add(p.id);o.b=time;
        if(p===me) done(o.event);
      } else if(o.type==='portal' && p.layers) {
        p.layers--;o.b=time;
        spawn('blast',o,7,750);
        for(const v of objects) if(['void','portal'].includes(v.type) && dist(v,o)<=7) v.b=time;
        for(const q of roster) if(q!==p && dist(o,q)<7) damage(q,72,'爆炸复稳');
        if(p===me) {
          if(p.layers) tell('湮消剩余 '+p.layers+' 层');
          else done(live.find(e=>e.type==='negate'&&e.targets.includes(p)));
        }
      } else if(o.type==='void' && !p.layers) {
        o.b=time;
        damage(p,++p.stacks>=5?100:17,'虚无碎片 · 失效 '+p.stacks+' 层');
      } else if(o.type==='ball' && age>600) {
        if(p!==me && (o.reserved || p.assignment!==o || time-lastIce<(mythic?490:150))) continue;
        if(o.owner===p.id && age<1050) continue;
        damage(p,p.ice>time?54:15,'冰霜宝珠');
        if(mythic) raidHit(time-lastIce<440?22:3,'冰霜爆裂');
        p.ice=time+12000;lastIce=time;
        o.b=time;spawn('ice',o,2.4,46000);
        const e=live.find(v=>v.type==='orb');
        if(p===me && e) done(e);
      } else if(o.type==='shard') {
        if(o.reserved && p!==me) continue;
        o.consumed=true;o.b=time;p.dot=time+4600;
        damage(p,16,'蚀日碎片');
        if(p===me) done(o.event);
      } else if(o.type==='ice' && age>850) damage(p,12,'残留冰霜',700);
      else if(o.type==='scar' && age>650 && (p.id!==o.owner || age>1250)) {
        damage(p,18,'虚空之痕',900);
        Object.assign(p,polar(angle(p,o),4.2,o));
      }
    }
  }
  function step(ms,input) {
    const dt=ms/1000;
    time+=ms;
    boss=recorded(bossId,time)||boss;
    live=timeline.filter(e=>!e.closed && time>=e.at);
    wall=beam=null; whirls=[];
    for(const e of live) {
      if(!e.started) open(e);
      if(time<e.end || e.type==='frost') tick(e);
    }
    hazards=objects.filter(o=>['ice','scar','void','beetle'].includes(o.type)).concat(whirls);
    if(time-lastPlan>160) {assign();lastPlan=time;}
    for(const p of roster) {
      if(!p.hp) continue;
      p.stun=live.some(e=>e.type==='stun');
      const speed=p.layers?13:live.some(e=>e.type==='frost'&&e.targets.includes(p))?6.8:8;
      if(!p.stun) {
        if(p===me) {
          if(input.x || input.z) move(p,{x:p.x+input.x,z:p.z+input.z},dt*speed);
          else p.facing=angle(boss,p)-Math.PI;
        } else {
          const goal=nextGoal(p)||recorded(p.id,time)||center;
          move(p,avoid(p,goal),dt*speed);
        }
        if(p.grab) Object.assign(p,polar(angle(p),dist(p,center)+dt*2.4));
      }
      if(dist(p,center)>plan.edge) damage(p,100,'离开练习场地');
      if(wall && dist(p,wall)>wall.r) damage(p,24,'窒息黑暗',600);
      if(beam && p!==beam.p && nearLine(p,boss,beam.to)) damage(p,21,'水流喷射',750);
      for(const v of whirls) if(dist(p,v)<v.r) damage(p,58,'激荡漩涡',780);
      if(p.hp && time-lastHeal>=1000) {
        for(const q of roster) if(q.hp && q.dot>time && dist(q,p)<3) damage(p,5,'蚀日碎片脉冲');
        const healers=roster.some(q=>q.hp && q.role==='healer' && dist(q,p)<40);
        if(healers && !p.grab && p.hp) p.hp=Math.min(100,p.hp+8);
      }
    }
    if(time-lastHeal>=1000) lastHeal=time;
    for(const o of objects) if(o.b>time) touch(o,dt);
    for(const o of objects) if(o.type==='shard' && o.b<=time && !o.consumed) missShard(o);
    objects=objects.filter(o=>o.b>time);
    for(const e of live) if(time>=e.end || time>=end && focus(e)) {resolve(e);e.closed=true;}
    if(time-lastAttack>1050 && !me.stun) {
      lastAttack=time;
      const heal=me.role==='healer';
      const patient=heal && roster.filter(p=>p.hp&&dist(p,me)<32).sort((a,b)=>a.hp-b.hp)[0];
      const enemy=nearest(me,of('guard').concat(of('add')));
      const target=patient||enemy||boss;
      me.auto=dist(me,target)<(heal || me.role==='ranged'?39:9);
      if(me.auto) {
        if(patient && !patient.grab) patient.hp=Math.min(100,patient.hp+10);
        else if(enemy) enemy.hp-=9;
        me.aim=point(target);
      }
    }
    if(roster.filter(p=>p.hp).length<roster.length*.5) finish('wipe','存活队员不足半数');
    if(time>=end) {
      const missed=tasks.find(g=>!g.done);
      if(missed && !route.free) finish('fail','未完成'+missed.label);
      else finish('success',route.free?'自由走位结束':'本轮任务已完成');
    }
    const openTasks=live.filter(e=>focus(e) && !focus(e).done);
    task=openTasks.find(e=>focus(e).job)||openTasks.find(e=>e.type!=='dark')||
      timeline.find(e=>e.at>time && e.at-time<4000 && focus(e))||openTasks[0]||
      timeline.find(e=>e.at>time && focus(e));
  }
  function advance(to,input={}) {
    while(time<Math.min(end,to) && !result) step(Math.min(50,end-time,to-time),input);
  }
  function cues() {
    const list=[];
    function add(p,r,style,label,color,extra={}) {
      // 帧内物件的判定窗逐帧重建，装饰相位单独取已推进的练习时钟。
      list.push({at:[p.x,p.z],a:time,b:time+100,motionMs:time,r,style,label,color,...extra});
    }
    add(center,plan.edge,'ring','场地示意','grey');
    if(wall) add(wall,wall.r,'darkness','辉光壁垒','violet');
    if(beam) add(beam.to,2,'beam','水流喷射','blue',{source:bossId});
    for(const o of whirls) add(o,o.r,'cyst','激荡漩涡','blue');
    for(const e of live) {
      const m=e.marks[0];
      if(['rain','fan','stun','shine','eclipse'].includes(e.type)) list.push(m);
      if(['gate','fear','frost','ruin','grip','negate'].includes(e.type)) {
        for(const p of e.targets) {
          if(e.type==='negate'&&!p.layers || e.type==='grip'&&!p.grab || e.type==='ruin'&&e.fired) continue;
          add(p,m.r,'ring',e.label,p===me?'gold':m.color,{id:p.id});
        }
      }
    }
    for(const e of data.track.specials) if(e.style==='bubble' && time>=e.a && time<e.b) list.push(e);
    for(const o of objects) {
      if(o.b<=time) continue;
      const model=appearance[o.type];
      add(o,o.r,...model,o.npc ? {npc:o.npc,yaw:o.yaw} : {});
    }
    if(me.auto && time-lastAttack<230) add(me.aim,.5,'beam',me.role==='healer'?'治疗':'攻击',me.role==='healer'?'lime':'white',{source:me.id});
    const goal=nextGoal(me);
    if(goal) add(goal,2.35,'beam','目标','gold',{source:me.id});
    return list;
  }
  function frame(sampled) {
    const points=sampled.filter(p=>!byId(p.id) && !simulated.has(p.id) && !p.dead);
    for(const p of roster) points.push({id:p.id,x:scene.x-p.z,y:scene.y-p.x,hp:p.hp,max:100,dead:!p.hp,t:time,
      facing:p.facing,height:p.jump>time?1.8*Math.sin((p.jump-time)*Math.PI/750):0});
    return {points,practiceCues:cues()};
  }
  return {advance,frame,me,roster,act,tasks, jump(){if(me.jump<=time && !me.stun) me.jump=time+750;},
    get state(){
      const e=live.find(v=>action(v));
      const parallel=live.find(v=>v!==task && focus(v) && !focus(v).done && focus(v).job);
      return {time,result,objects,wall,whirls,beam,hurt,task:focus(task),parallel:focus(parallel),action:e?action(e):'',
        note:time<until?message:'',alive:roster.filter(p=>p.hp).length,goal:nextGoal(me)};
    }};
}
const appearance={
  ice:['pool','残留冰霜','blue'],ball:['frost','冰霜宝珠','blue'],light:['blessing','圣光之拥','gold'],
  scar:['scar','虚空之痕','violet'],portal:['portal','虚无之门','violet'],blast:['pool','爆炸复稳','red'],
  shard:['cyst','蚀日碎片','violet'],void:['frost','虚无碎片','red'],guard:['shield','水雾护盾','blue'],
  beetle:['pool','自爆甲虫','lime'],add:['pool','拦截目标','red'],
};
