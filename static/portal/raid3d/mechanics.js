// 录像和练习共享世界坐标及战斗时钟。接管者和避让队友按实际轨迹落地，回放数据始终只读。
const dist = (a,b) => Math.hypot(a.x-b.x, a.z-b.z);
const angle = (a,b) => Math.atan2(b.x-a.x,b.z-a.z);
const center = {x:0,z:0};
const available = p => p && !p.stale && p.hp>0;
const inFan = (p,from,axis,length,half) =>
  dist(from,p)<=length && Math.cos(angle(from,p)-axis)>=Math.cos(half);

// 本场遗漏的两种狂怒侧风点名及湍流阵风窗口。用 1285616 的 32 条同毫秒命中逐条对齐队员槽位。
// 获得点名、点名结束、法术、队员、腾空、移除。未获得湍流的第 8 号只显示预警。
const winds = [
  [39760,47761,1285425,20,47762,48762],
  [39760,47761,1285453,4,47762,48762],
  [39866,47762,1297096,17,47784,48143],
  [39866,47762,1297111,12,47785,48245],
  [39971,47762,1285425,13,47785,48143],
  [39971,47762,1285453,3,47784,48122],
  [40066,47762,1297111,10,47784,48122],
  [40066,47783,1297096,7,47785,48245],
  [86774,94798,1285425,15,94800,95019],
  [86774,94798,1285453,5,94801,95019],
  [86865,94770,1297096,18,94799,95790],
  [86865,94798,1297111,14,94801,99287],
  [86956,94769,1285425,8,0,0],
  [86956,94769,1285453,16,94770,95049],
  [87077,94798,1297096,19,94800,95049],
  [87077,94798,1297111,11,94800,95790],
  [166807,174820,1285425,18,174836,175307],
  [166807,174820,1285453,4,174836,175063],
  [166905,174819,1297096,7,174835,175063],
  [166905,174819,1297111,19,174835,175026],
  [167017,174820,1285453,1,174836,175307],
  [167023,174820,1285425,16,174836,175063],
  [167125,174819,1297096,8,174835,175026],
  [167125,174819,1297111,13,174833,175063],
  [213809,221813,1285453,17,221824,222065],
  [213809,221814,1285425,20,221824,223332],
  [213914,221813,1297096,14,221824,222083],
  [213914,221813,1297111,12,221824,226647],
  [214035,221839,1285425,10,221840,222840],
  [214035,221840,1285453,2,221841,226647],
  [214135,221839,1297096,3,221840,222065],
  [214135,221839,1297111,15,221840,222083],
];
function gusts({battle:d,level}) {
  if (d.key!==69 || level!=='mythic' || d.duration!==235417 ||
      !d.marks.some(([a,b,q,i])=>a===39760 && b===47761 && q===1285425 && i===20)) return [];
  return winds;
}

function rifts({battle:d,events}) {
  if (d.key!==41) return [];
  if (events?.rend) return events.rend.map(([a,,b,i]) => [a,b,1287434,i]);
  const removals = (d.aux || []).filter(([,q,kind])=>q===1287434 && kind==='removedebuff');
  return (d.marks || []).filter(r=>r[2]===1287427).flatMap(([a,m,,id])=>{
    const exit = removals.find(([b,,,,j])=>id===j && b>m && b-m<16700);
    return exit ? [[a,exit[0],1287434,id]] : [];
  });
}

export function createLandings(tracks,{G,pose}) {
  const d=tracks.battle;
  const drops=[...(d.marks || []),...rifts(tracks),...(tracks.双球?.carry || []).map(([a,b,c,i])=>[a,b,c? '紫':'绿',i])];
  for (const [a,b,q,i] of d.casts) {
    if (q===1291478 || q===1296062) drops.push([a,b,q,i]);
  }
  const map=G.landings=new Map();
  G.gusts=gusts(tracks);
  // 两色球的落地记录与携带移除偶有数毫秒之差，按同色、同队员落点找回实体。
  const dropped=new Map();
  for (const [,b,c,id] of tracks.双球?.carry || []) {
    const p=pose(d.tracks[id],b);
    const balls=tracks.双球.balls.filter(([s,,color,,,,,spawn])=>spawn && color===c && Math.abs(s-b)<50);
    const gap=r=>Math.hypot(p.x-r[3],p.z-r[4]);
    const nearest=balls.sort((u,v)=>gap(u)-gap(v))[0];
    if (nearest) dropped.set(nearest,(c?'紫':'绿')+'-'+id+'-'+b);
  }
  G.ballPosition=ball=>map.get(dropped.get(ball));
  let last;
  function reset() {
    map.clear();
    index=0;
    last=null;
  }
  function update(t) {
    const {selected,hero}=G;
    const flight=G.practice?.flight;
    if (last && (last.id!==selected || t<last.t)) reset();
    if (flight && last && t>=flight && last.t<t) {
      const from=pose(d.tracks[selected],Math.max(flight,last.t));
      const to=pose(d.tracks[selected],t);
      if (dist(from,to)<16) {
        hero.x+=to.x-from.x;
        hero.z+=to.z-from.z;
      }
    }
    const {x,z}=hero;
    if (last && last.t<t) {
      for (const [,b,q,id] of drops) {
        if (id!==selected || b<=last.t || t<b) continue;
        const u=(b-last.t)/(t-last.t);
        const drop={x:last.x+(x-last.x)*u,z:last.z+(z-last.z)*u};
        if (q===1312967) {
          const change=(hero.yaw ?? last.yaw)-last.yaw;
          drop.yaw=last.yaw+Math.atan2(Math.sin(change),Math.cos(change))*u;
        }
        map.set(q+'-'+id+'-'+b,drop);
      }
    }
    last={id:selected,t,x,z,yaw:hero.yaw ?? 0};
  }
  const ordered=drops.slice().sort((a,b)=>a[1]-b[1]);
  let index=0;
  function updateTeam(from,t,recorded) {
    // 过帧时按每个实际落点采样。接管者的落点由 update 记录，录像数据不回写。
    while (index<ordered.length && ordered[index][1]<=t) {
      const [,b,q,id]=ordered[index++];
      if (b<=from || id===G.selected || !d.tracks[id]?.length) continue;
      const p=pose(d.tracks[id],b);
      if (!available(p)) continue;
      const base=recorded(d.tracks[id],b);
      if (dist(base,p)<.001) continue;
      const spot={x:p.x,z:p.z};
      if (q===1312967) spot.yaw=p.yaw;
      map.set(q+'-'+id+'-'+b,spot);
    }
  }
  return {reset,update,updateTeam};
}

// 只在两端都有实录球色时分配。层数为绿球数，记录缺失或已合并的队员不参与碰撞。
export function green(wave,id,t) {
  const tag=wave.tags[id];
  if (!tag || t<tag[0] || t>=tag[1]) return null;
  let n=wave.initial?.[id];
  for (const [time,i,j,value] of wave.events) {
    if (time>t) break;
    if (i===id || j===id) n=value;
  }
  return n>=1 && n<=3 ? n : null;
}

// 每个任务单独记录接管位置；只在双方有效期的交集内求相对运动首次入圈。
function contacts(state,{hero,time:t},item,open=item.at) {
  const prev=state.contact;
  const last=prev && prev.t<t && prev.t>=(item.start ?? 0) ? prev : null;
  const ignored=prev && prev.t<=t && t>=open ? prev.ignored : new Set();
  const alive=!hero.stale && !(hero.hp<=0);
  state.contact={x:hero.x,z:hero.z,t,ignored,alive};
  const from=last?.alive ? last.t : t;
  function sweep(start,end,radius,position,ignoreId) {
    const a=Math.max(from,start,open), until=Math.min(end,item.end), b=Math.min(t,until);
    if (!alive || a>b || a>=until) return null;
    // 队友轨迹是曲线，分段拟合；不跨死亡、断轨或瞬移连线。
    const steps=Math.ceil((b-a)/20);
    let prior;
    for (let i=0;i<=steps;i++) {
      const m=i===steps ? b : a+(b-a)*i/steps;
      const p=position(m);
      if (!p) { prior=null; continue; }
      const f=from<t ? (t-m)/(t-from) : 0;
      const x=hero.x+(f ? (last.x-hero.x)*f : 0)-p.x;
      const z=hero.z+(f ? (last.z-hero.z)*f : 0)-p.z;
      const r=typeof radius==='function' ? radius(m) : radius;
      const c=x*x+z*z-r*r;
      // 点名瞬间已有的错误重叠须先分开，之后重新进入才算错撞。
      if (ignoreId!=null && i===0 && (m===start || !prev) && c<=0) ignored.add(ignoreId);
      if (ignored.has(ignoreId)) {
        if (c<=0) continue;
        ignored.delete(ignoreId);
      }
      if (prior && dist(prior.p,p)<=16) {
        const dx=x-prior.x, dz=z-prior.z, dot=prior.x*dx+prior.z*dz;
        const disc=dot*dot-(dx*dx+dz*dz)*prior.c;
        if (dot<0 && disc>=0) {
          const u=prior.c/(-dot+Math.sqrt(disc));
          const hit=prior.m+(m-prior.m)*u;
          if (u<=1 && hit<until) return hit;
        }
      }
      if (c<=0 && m<until) return m;
      prior={x,z,c,m,p};
    }
    return null;
  }
  return {from,sweep};
}

// 按球色变化或消毒圈起止拆分窗口，避免用当前帧的颜色回算整段。
function contactWindows(item,ids) {
  const {type,actor,at,end,wave}=item, windows=[];
  for (const id of ids) {
    if (id===actor) continue;
    if (type==='pair') {
      if (!wave.tags[id] || !wave.tags[actor]) continue;
      let start=Math.max(at,wave.tags[id][0],wave.tags[actor][0]);
      const stop=Math.min(end,wave.tags[id][1],wave.tags[actor][1]);
      const cuts=wave.events.filter(([m,i,j])=>m>start && m<stop &&
        (i===id || j===id || i===actor || j===actor)).map(r=>r[0]);
      for (const e of [...cuts,stop]) {
        const mine=green(wave,actor,start), other=green(wave,id,start);
        if (start<e && mine && other) windows.push({id,start,e,valid:mine+other===4,total:mine+other,other});
        start=e;
      }
    } else {
      // 有圈时按双圈相交，无圈时按队员中心进入本人 2.1 码圈（1296962）。
      let start=at;
      for (const [a,b] of item.others.filter(r=>r[3]===id).sort((x,y)=>x[0]-y[0])) {
        if (start<a) windows.push({id,start,e:a,valid:false});
        if (start<b) windows.push({id,start:Math.max(a,start),e:b,valid:true});
        start=Math.max(start,b);
      }
      if (start<end) windows.push({id,start,e:end,valid:false});
    }
  }
  return windows;
}

export function addEncounters(tracks,{ids,pose,kind},zones,add) {
  const d=tracks.battle;
  const point=(id,t)=>pose(d.tracks[id],t);
  // 噬灭烈焰以回响为圆心。英雄的 impact 与史诗的 hits 分别记录了实际参与者。
  if (d.key===41 && pose) {
    const hits=d.hits || (d.impact || []).map(([m,,i,q])=>[m,q,i]);
    for (const [,b,q,,source] of d.casts) {
      if (q!==1289855) continue;
      const rows=d.adds?.[source-(d.hits ? 21 : 31)];
      if (!rows?.length) continue;
      const goal=pose(rows,b);
      for (const [m,spell,i] of hits) {
        if (spell!==q || Math.abs(m-b)>300) continue;
        add(['cremation','烈焰分摊','噬灭烈焰','进入回响周围 10 码，至少 4 人分摊'],i,b,b+500,
          {goal,impact:true,radius:10,minimum:4});
      }
    }
  }
  for (const [a,b,q,i] of rifts(tracks)) {
    add(['rend','放圈撤离','精华撕裂','离开人群放圈，随后避开绕井移动的教徒'],i,a,b+1900,
      {q,due:b,spread:5.4,clear:5.4});
  }
  for (const [a,b,i] of tracks.events?.fires || [])
    add(['fire','带火','蛇行烈焰','引火离队，沿途避开队友'],i,a,b,{spread:2.4,contact:2.4});
  for (const [a,b,,i,s,end] of gusts(tracks)) {
    if (!s) continue;
    const others=winds.filter(r=>r[3]!==i && r[4] && r[4]<end && r[5]>s);
    if (!others.length) continue;
    // 两人同处湍流时才可相撞。参考起点按两条实录轨迹的相对位移反推，接触时刻仍由实际走位决定。
    let best;
    for (const [,,,j,start,stop] of others) {
      const meet=(Math.max(start,s)+Math.min(stop,end))/2;
      const p=point(i,meet), mate=point(j,meet), home=point(i,s);
      const goal={x:home.x+mate.x-p.x,z:home.z+mate.z-p.z};
      if (!best || dist(home,goal)<best.gap) best={goal,gap:dist(home,goal),mate:j};
    }
    add(['wind','空中相撞','狂怒侧风','先对齐起飞位置，腾空后接触同样带湍流的队友'],i,a,end,
      {flight:s,others,due:b,...best,route:true});
  }
  for (const wave of d.tox || []) {
    for (const [t,a,b,n] of wave.events) {
      if (n!==4 || !ids.includes(a) || !ids.includes(b) || !wave.tags[a] || !wave.tags[b]) continue;
      // 移除与合并日志可能相差一毫秒。只取本轮已确认球色的共同有效期。
      const end=Math.min(t,wave.tags[a][1],wave.tags[b][1]);
      const x=green(wave,a,end-1), y=green(wave,b,end-1);
      if (!x || !y || x+y!==4) continue;
      let open=Math.max(wave.tags[a][0],wave.tags[b][0]);
      for (const [m,i,j] of wave.events) {
        if (m>=end) break;
        if (i===a || i===b || j===a || j===b) open=Math.max(open,m);
      }
      for (const [actor,partner] of [[a,b],[b,a]]) {
        add(['pair','对球','螺旋毒素','接触互补队友，合计四红四绿'],actor,open,end,{wave,partner});
      }
    }
  }
  for (const [a,b,q,i] of d.marks || []) {
    if (b>=d.duration) continue;
    if (q===1296880) {
      const others=d.marks.filter(([s,e,k,id])=>k===q && id!==i && s<b && e>a);
      if (others.length) add(['neutralize','撞圈消毒','变幻的原型毒液','两人都有圈时接触消毒'],i,a,b,{others});
    }
    if (q===1310881) {
      const bombs=d.marks.filter(([,e,k,j])=>k===q && j!==i && Math.abs(e-b)<100);
      if (tracks.level==='heroic') {
        add(['bomb','炸弹分散','幽暗炸弹','分开走，让其他队员离开爆炸范围'],i,a,b,{spread:15});
        continue;
      }
      // 只分配能验证同一只怨毒盘魂者、两枚炸弹的记录。没有敌方轨迹时不凭空画盾。
      for (const [slot,rows] of d.adds.entries()) {
        if (!rows.length || rows[0][0]>b || rows.at(-1)[0]<b ||
            !d.casts.some(r=>r[4]===31+slot && r[2]===1286399)) continue;
        const shield=pose(rows,b);
        if (dist(point(i,b),shield)>15) continue;
        const mate=bombs.find(([,e,,j])=>dist(point(j,e),shield)<=15);
        if (!mate) continue;
        add(['bomb','双弹破盾','幽暗炸弹','与 '+mate[3]+' 号同时覆盖同一只怨毒盘魂者'],i,a,b,
          {shield:rows,mate:mate[3],goal:shield});
        break;
      }
    }
  }
  // 盛宴的场景是按第一条承伤的时间和整组承伤者的重心绘制的。
  const rounds=[];
  for (const [m,,id,q] of d.impact || []) {
    if (q!==1290662) continue;
    if (!rounds.length || m-rounds.at(-1).m>400) rounds.push({m,team:[]});
    rounds.at(-1).team.push(id);
  }
  for (const {m,team} of rounds) {
    const goal={x:0,z:0};
    for (const i of team) {
      const p=point(i,m);
      goal.x+=p.x/team.length;
      goal.z+=p.z/team.length;
    }
    for (const i of team) add(['feast','分摊盛宴','贪婪盛宴','轮到本组时进金圈接下这一击'],i,m,m+500,
      {goal,impact:true,radius:14,minimum:4});
  }
  for (const [,b,i] of d.leaps || []) {
    add(['leap','重击分摊','巨力重击','在落地瞬间接住本组重击'],i,b,b+500,{impact:true,radius:6,minimum:3});
  }
  for (const [a,b,q,target,source,label] of d.casts) {
    if (!['','阶段'].includes(label) || target<=0 || !pose) continue;
    if (q===1277002 || q===1277027) {
      const origin=point(source,b), axis=angle(origin,point(target,b));
      const solo=q===1277002;
      const contains=p=>inFan(p,origin,axis,28,solo?.5:.83);
      const team=ids.filter(i=>available(point(i,b)) && contains(point(i,b)));
      for (const i of team) {
        if (solo ? i!==target || kind(i)!==0 : kind(i)===0) continue;
        add(solo ? ['ravage','坦克接刀','劫掠','坦克单接蓝色扇形，其他人离开正面'] :
          ['maul','正面分摊','毁伤','轮到本组时进入绿色扇形，和坦克一起接刀'],i,a,b,
          {contains,goal:point(i,b),minimum:solo ? 0 : 6});
      }
    }
  }
  if (d.key===64) {
    const fx=tracks.extra?.fx || [];
    for (const [a,b,i,,,,,,q] of fx) {
      if (q!==1295928 && q!==1295954) continue;
      const fire=q===1295928, need=fire?1297648:1297649;
      const options=fx.filter(([s,e,,,style,,,,spell])=>spell===need && style==='区' && s<b && e>a)
        .map(([s,e,,,,radius,[x,z]])=>({s,e,x,z,radius}));
      if (!options.length) continue;
      const goal=options.slice().sort((p,r)=>dist(point(i,b),p)-dist(point(i,b),r))[0];
      const hint=fire?'身上有火，碰蓝色冰霜区域消除':'身上有冰，碰橙色火焰区域消除';
      add(['frostfire','冰火消除',fire?'燃烧烈焰':'穿刺冰霜',hint],i,a,b,{options,goal,route:true});
    }
  }
  if (d.key===77 && tracks.level==='heroic') {
    const used=new Set();
    for (const [a,b,q,i] of d.marks) {
      if (q!==1282419) continue;
      const p=point(i,a);
      const balls=d.moving.filter(([n,rows])=>n===2944 && !used.has(rows)).map(([,rows])=>{
        const [s,z,x]=rows[0];
        return {s,x:-x,z,rows};
      }).filter(r=>r.s<=a && a-r.s<22000 && dist(p,r)<4.9).sort((v,w)=>dist(v,p)-dist(w,p));
      const src=balls[0];
      if (!src) {
        add(['orb','接球引刀','烈性毒液','从已带球时刻开始，抵达实录落点后撤离'],i,a,b+1300,
          {q,due:b,start:a,route:true,goal:point(i,b),clear:1.88});
        continue;
      }
      used.add(src.rows);
      add(['orb','接球引刀','烈性毒液','碰绿球后把它带到引刀位置，再撤离'],i,a,b+1300,
        {q,pickup:src,ball:src.rows,color:'绿',open:src.s,due:b,route:true,goal:point(i,b),clear:1.88});
    }
  }
  for (const [a,b,c,i] of tracks.双球?.carry || []) {
    const ball=tracks.双球.balls.find(([,e,color,,,why])=>e===a && c===color && why==='拾取');
    if (!ball) continue;
    const pickup={x:ball[3],z:ball[4]};
    const color=c?'紫':'绿';
    const placed=tracks.双球.balls.find(([s,,color,,,,,spawn])=>spawn && color===c && Math.abs(s-b)<50);
    const cut=placed && tracks.双球.cleaves.find(r=>Math.abs(placed[1]-r[4])<50);
    const cast=cut && d.casts.find(r=>r[1]===cut[1] && r[4]>=0);
    const from=cast && point(cast[4],cut[1]);
    const line=from && (p=>inFan(p,from,cut[2],cast[2]===1286620?31:34,cast[2]===1286620?.56:.50));
    // 缺失下一刀方向时只用实录落点做路线参照。
    const lane=line && line(point(i,b)) ? line : null;
    add(['orb','接球引刀',c?'诱变毒液':'烈性毒液','触碰'+color+'球，带到'+(lane?'下一刀的扇形内':'实录落点')+'再撤离'],
      i,a,b+1300,{q:color,pickup,ball,color,open:ball[0],due:b,lane,route:true,clear:1.88,goal:point(i,b)});
  }
  if (d.key!==78) addDodges(d,ids,kind,point,zones,add);
}

// 用实际可命中的轨道挑选避险课。跳过安全站位、单体锁定和本应承伤的分工。
function addDodges(d,ids,kind,point,zones,add) {
  const chosen=new Set();
  for (const zone of zones) {
    const {name,start,end}=zone;
    if (!name || start<2800 || zone.raid || zone.cleanse || zone.soak || (zone.tankSoak && !zone.lethal) || /水滴|胆汁|分摊|盛宴|毁伤|盘魂之井|重击/.test(name)) continue;
    const begin=start-2750, last=Math.min(start+5200,end,d.duration-50);
    for (const actor of ids) {
      const key=name+'-'+kind(actor);
      if (actor===zone.owner || chosen.has(key) || zone.tankSoak && kind(actor)===0) continue;
      const p=point(actor,begin);
      if (!available(p)) continue;
      const spot={x:p.x,z:p.z,y:0};
      let hit=start;
      while (hit<=last && (!zone.test(spot,hit) ||
        (end>start && !zone.test(spot,Math.min(end,hit+20))))) hit+=20;
      if (hit>last || !available(point(actor,hit)) || d.depth?.some(([,a,b,i])=>i===actor && a<=hit && hit<b)) continue;
      if (zones.some(z=>z.start<=begin && z.end>=begin && z.test(spot,begin))) continue;
      const finish=Math.min(d.duration,Math.max(start+420,Math.min(end,hit+1500)));
      add(['dodge','避险',name,zone.hint || '避开危险范围，保持到倒计时结束'],actor,start,finish,
        {start:begin,zone});
      chosen.add(key);
    }
  }
}

// 读条结束与技能结束分开处理。落地后仍有危险的机制必须走完撤离阶段。
export function markRule(d,level,q,i,b) {
  switch(q) {
    case 1287427: case 1296880: case 1310881: return null;
    case 1282419: return null;
    case 1288260: return {share:7.5,clear:7.5,minimum:4};
    case 1283485: case 1299266: {
      // 用本轮真实承伤名单校验分组，不把模拟中的最低人数写成手册数值。
      const spell=q===1283485 ? 1283594 : 1299296;
      const group=new Set((d.impact || []).filter(([m,,,id])=>id===spell && Math.abs(m-b)<200).map(r=>r[2]));
      group.delete(i);
      return {share:9,clear:9,group,minimum:5};
    }
    case 1290814: return {spread:4.2,clear:4.2,contact:9};
    case 1296025: return {spread:6.3};
    case 1305963: return {spread:4,clear:4};
    case 1281913: return {spread:4.5,clear:4.5,cross:true,contact:4.5};
    case 1312967: return {spread:5};
    case 1293979: {
      const cast=d.casts.find(r=>r[2]===1291478 && r[3]===i && Math.abs(r[1]-b)<100);
      return cast ? {source:cast[4],due:cast[1],q:1291478,clear:2} : {spread:2};
    }
    case 1285425: case 1285453: {
      return level==='mythic' ? null : {wind:true,route:true};
    }
    case 1294933: return {spread:1.3,contact:1.3};
    default: return {};
  }
}

// 分散时的引导点按同一帧的队友修正。结算只检查实际距离，不强制踩固定坐标。
function crossesTeam(from,p,team) {
  const a=angle(from,p);
  return team.some(q=>dist(from,q)<43 && Math.cos(angle(from,q)-a)>0 &&
    Math.abs(dist(from,q)*Math.sin(angle(from,q)-a))<=.65);
}

export function suggestedDrop(item,engine,original) {
  const {D,pose,ids}=engine;
  const team=ids.filter(i=>i!==item.actor).map(i=>pose(D.tracks[i],item.due ?? item.end)).filter(available);
  const from=item.source!=null && pose(D.adds[item.source-31],item.due);
  function safe(p) {
    if (from) return !crossesTeam(from,p,team);
    return !(D.key===41 && dist(center,p)<8) && team.every(q=>dist(p,q)>item.spread+.7);
  }
  if (safe(original)) return original;
  for (let r=2;r<=16;r+=2) {
    for (let n=0;n<24;n++) {
      const p={x:original.x+r*Math.sin(n*Math.PI/12),z:original.z+r*Math.cos(n*Math.PI/12)};
      if (safe(p)) return p;
    }
  }
  return original;
}

// 画球和伤害判定都要在同一帧拿到真实的拾取时刻，不能沿用原队员的领取结果。
export function catchOrb(item,state,G,t) {
  if (state.picked || state.contact?.t===t) return;
  const {sweep}=contacts(state,{hero:G.hero,time:t},item,item.open);
  const spot=G.ballPosition?.(item.ball) || item.pickup;
  const picked=sweep(item.open,item.at+301,1.88,()=>spot);
  if (picked!=null && picked<=item.at+300) {
    state.picked=true;
    state.pickedAt=picked;
  }
}

// 人数沿用站内日志机制检查的训练标准。接管后移除本人的旧坐标，以免一人占两个名额。
export function soakCount({D,ids,pose},item,t,inside) {
  let count=0;
  for (const i of ids) {
    if (i===item.actor || (item.group?.size && !item.group.has(i))) continue;
    if (D.depth?.some(([,enter,exit,id])=>i===id && enter<=t && t<exit)) continue;
    const p=pose(D.tracks[i],t);
    if (available(p) && inside(p)) count++;
  }
  return count;
}

export function encounterStep(item,engine,state,ui) {
  const {D,G,pose,ids}=engine;
  const {type,at,end,actor,due=end}=item;
  const {time,marker,success,miss,goal,gold,mint,edge}=ui;
  const {hero,time:t}=G;
  const point=(id,m)=>pose(id>=31 ? D.adds[id-31] : D.tracks[id],m);
  const remaining=time(due);
  const positionAt=ui.positionAt || (()=>hero);
  const settled=positionAt(due);
  if (type==='dodge') {
    if (t>=end) return success('已躲开'+item.name+'。');
    return (t<at ? item.name+' · '+time(at)+' 后结算' : '避开'+item.name+' · '+time(end));
  }
  if (type==='well') {
    if (t>=item.enter) return dist(positionAt(item.enter),center)<=5.92 ? success('本组已进井，准备转火回响。') : miss('错过进井时机，轮到本组时靠近井心。');
    marker(center,gold,'井心');
    return (t<at?'等本组进井 · '+time(at):'进入井口 · '+time(item.enter));
  }
  if (type==='pair' || type==='neutralize') {
    const {from,sweep}=contacts(state,G,item), pair=type==='pair';
    if (t<at) return (pair?'准备与 '+item.partner+' 号对球':'等双方点名')+' · '+time(at);
    const mate=G.team?.matched(item,actor,t);
    if (mate) return success('已和 '+mate+' 号'+(pair?'合计四红四绿，完成对球。':'接触，完成消毒。'));
    const windows=state.windows ??= contactWindows(item,ids);
    let first,partner;
    for (const w of windows) {
      const {id,start,e,valid}=w;
      if (e<=from || start>t || !D.tracks[id]?.length || G.team?.matched(item,id,t)) continue;
      const live=m=>{ const p=point(id,m); return available(p) ? p : null; };
      const hit=sweep(start,e,pair?3.5:valid?4.2:2.1,live,valid?null:id);
      if (hit!=null && (!first || hit<first.hit || (hit===first.hit && !valid))) first={...w,hit};
      if (!valid || t>=e || t>=end) continue;
      const p=live(t);
      if (p && (!partner || id===item.partner || (partner.id!==item.partner && dist(hero,p)<dist(hero,partner.p))))
        partner={...w,p};
    }
    if (first) {
      const {id,total,valid}=first;
      if (valid) G.team?.match(item,id,first.hit);
      if (!pair) return valid ? success('已和 '+id+' 号带圈队员接触，完成消毒。')
        : miss('误撞无圈的 '+id+' 号队员，触发毒液。绕开未被污染的队友。');
      if (!valid) return miss('误撞 '+id+' 号，合计 '+total+' 绿 '+(8-total)+' 红。需要四红四绿。');
      return success('与 '+id+' 号合计四红四绿，已消除。');
    }
    if (t>=end) return miss(pair?'未及时碰到球色互补的队友。':'圈消失前没有碰到带圈队友。');
    const color=n=>n+' 绿 '+(4-n)+' 红';
    if (partner) marker(partner.p,gold,partner.id+' 号'+(pair?' · '+color(partner.other):' · 有圈'));
    const mine=pair && green(item.wave,actor,t);
    if (pair && !mine) return '等球色确认 · '+remaining;
    return (pair ? '你有 '+color(mine)+' · 找 '+color(4-mine) : '绕开无圈队员，接触另一名带圈队友')+' · '+remaining;
  }
  if (item.minimum && !state.drop) {
    const deadline=item.impact ? at : due, m=Math.min(t,deadline);
    const here=positionAt(deadline);
    const center=item.share ? (t>=deadline && G.landings?.get(item.q+'-'+actor+'-'+deadline)) || here : goal;
    const radius=item.share || item.radius;
    const inside=item.contains || (p=>dist(p,center)<=radius);
    const mine=inside(here);
    const count=soakCount(engine,item,m,inside)+Number(mine);
    const tally=count+' 人在内 · 需要 '+item.minimum+' 人';
    if (t<deadline) {
      if (item.contains || item.share) marker(goal,mine && count>=item.minimum?mint:gold,item.share?'集合位置':'接刀方向');
      if (radius) edge(center,radius,count<item.minimum);
      return item.hint+' · '+tally+' · '+time(deadline);
    }
    if (!mine) return miss('未进入'+item.name+'分摊范围。'+item.hint+'。');
    if (count<item.minimum) return miss(item.name+'分摊人数不足。'+tally+'。');
    if (!item.clear) return success('已完成'+item.name+'，共 '+count+' 人分摊。');
  }
  if (item.contains) {
    const inside=item.contains(settled);
    if (t>=end) return inside ? success('已进入正面，完成'+item.name+'承接。') : miss('未在扇形内接住'+item.name+'。');
    marker(goal,inside?mint:gold,inside?'已就位':'接刀方向');
    return item.hint+' · '+remaining;
  }
  if (item.shield) {
    const shield=pose(item.shield,Math.min(t,due));
    const mate=point(item.mate,Math.min(t,due));
    const both=available(mate) && !shield.stale && shield.hp!==0 && dist(settled,shield)<=15 && dist(mate,shield)<=15;
    if (t>=due) return both ? success('两枚炸弹都覆盖了同一面盾。') : miss('双弹没有覆盖同一面盾。让小怪进入你的紫圈。');
    marker(shield,both?mint:gold,'双弹目标');
    return (both?'保持双弹覆盖':'让紫圈覆盖目标')+' · '+remaining;
  }
  if (type==='frostfire') {
    const {sweep}=contacts(state,G,item);
    let target;
    for (const p of item.options) {
      if (sweep(p.s,p.e,p.radius,()=>p)!=null) return success('接触异色区域，已消除'+item.name+'。');
      if (p.s<=t && t<p.e && (!target || dist(p,hero)<dist(target,hero))) target=p;
    }
    if (t>=end) return miss('未及时消除。'+item.hint+'。');
    marker(target || goal,gold,item.name==='燃烧烈焰'?'找冰':'找火');
    return item.hint+' · '+remaining;
  }
  if (item.ball && !state.picked) {
    catchOrb(item,state,G,t);
    if (!state.picked) {
      if (t>=at+300) return miss('未接到'+item.color+'球。球出现后直接触碰。');
      marker(item.pickup,gold,item.color+'球',true);
      return t<item.open?'提前靠近 · '+time(item.open)+' 后出球':'直接触碰'+item.color+'球 · '+time(at+300);
    }
  }
  if (item.flight) {
    const {sweep}=contacts(state,G,item);
    const live=(id,m)=>{
      const p=D.tracks[id]?.length && point(id,m);
      return available(p) ? p : null;
    };
    const matched=G.team?.matched(item,actor,t);
    if (matched) return success('与 '+matched+' 号相撞，湍流消除。');
    if (t<item.flight) {
      marker(goal,dist(hero,goal)<=3?mint:gold,'起飞参考');
      const mate=live(item.mate,t);
      if (mate) marker(mate,gold,item.mate+' 号');
      return '起飞后碰到同样腾空的队友 · '+time(item.flight);
    }
    let first;
    for (const [,,,id,a,b] of item.others) {
      if (id===actor || !a || b<=a || G.team?.matched(item,id,t)) continue;
      const hit=sweep(Math.max(item.flight,a),b,3.5,m=>live(id,m));
      if (hit!=null && (!first || hit<first.hit)) first={hit,id};
      if (id===item.mate && a<=t && t<b && t<end) {
        const p=live(id,t);
        if (p) marker(p,gold,'空中相撞');
      }
    }
    if (first) G.team?.match(item,first.id,first.hit);
    if (first) return success('与同样腾空的 '+first.id+' 号相撞，湍流消除。');
    return t>=end ? miss('腾空期间没有碰到另一名湍流队员。') : '接触腾空队员 · '+time(end);
  }
  if (item.wind) {
    if (t>=due) return dist(settled,goal)<=4 ? success('已在上风侧预留退路。') : miss('起飞前没有到达迎风位置。');
    marker(goal,gold,'迎风参考');
    return item.hint+' · '+remaining;
  }
  if (!(item.spread || item.share || item.clear || item.route)) return null;
  const landing=G.landings?.get(item.q+'-'+actor+'-'+due) ?? settled;
  if (item.contact && !state.drop) {
    const {sweep}=contacts(state,G,item);
    const radius=item.type==='pool' ? m=>3+6*(due-m)/(due-at) : item.contact;
    let clip;
    for (const id of ids) {
      if (id===actor) continue;
      const hit=sweep(at,due,radius,m=>{
        const p=point(id,m);
        return available(p) ? p : null;
      },id);
      if (hit!=null && (!clip || hit<clip.hit)) clip={hit,id};
    }
    // 光环是周期伤害。记录走位风险并提示分开，不把短暂相交当作即时引爆。
    if (clip) {
      state.clipped=clip.id;
      state.warnUntil=t+900;
    }
  }
  if (!state.drop && t>=due) {
    const team=ids.filter(i=>i!==actor).map(i=>point(i,due)).filter(available);
    if (item.spread && team.some(p=>dist(p,landing)<=item.spread)) return miss('落点覆盖了其他队员。'+item.hint+'。');
    if (item.lane ? !item.lane(landing) : item.route && dist(landing,goal)>4) return miss('落点偏离了引导方向。');
    if (item.source!=null) {
      if (crossesTeam(point(item.source,due),landing,team)) return miss('喷吐路线穿过了队友。');
    }
    if (!item.clear && !item.launched) return success('已完成'+item.name+'。');
    state.drop={x:landing.x,z:landing.z};
    if (item.ball) state.atDrop=state.drop;
  }
  if (state.drop) {
    if (item.launched) {
      // 释放后的方向、离场时刻和尾流直接用本轮实绘浪头，不用静态扇形代替。
      const stop=Math.min(t,end);
      const from=state.checked ?? due;
      const samples=Math.max(1,Math.ceil((stop-from)/20));
      for (let i=1;i<=samples;i++) {
        const m=from+(stop-from)*i/samples;
        for (const id of ids) {
          if (id===actor) continue;
          const p=point(id,m);
          if (available(p) && item.launched.some(w=>w.touches(p,m)))
            return miss('你放出的浪扫到 '+id+' 号队员。离开人群，朝空地放浪。');
        }
      }
      state.checked=stop;
      return t>=end ? success('清除完成，浪头没有扫到队友。') : '已放浪 · 避开交叉浪 · '+time(end);
    }
    const away=dist(positionAt(end),state.drop)>item.clear;
    if (item.share || item.type==='cyst' || item.type==='orb') edge(state.drop,item.clear);
    if (t>=end) return away ? success('已完成'+item.name+'并安全撤离。') : miss('落点正确，但未及时离开危险区。');
    return (away?'留在安全位置':item.cross?'斜向离开十字喷射':'立即撤离落点')+' · '+time(end);
  }
  marker(goal,gold,item.lane?'引刀方向':item.spread?'分散参考':'实录参考');
  if (state.warnUntil>t) return '远离 '+state.clipped+' 号队员 · '+remaining;
  return (item.ball?'已接到'+item.color+'球 · 前往引刀位置':item.hint)+' · '+remaining;
}
