import {lessons} from './lesson-plans.js?v=live28';
import {gold,mint,ink,red,limit,line,badge,clockAt,frame,waveArrows} from './lesson-hud.js?v=live28';
import {green} from './mechanics.js?v=live14';
import {eggClearance} from './egg-contact.js?v=live14';

const alive=p=>p && p.hp>0 && !p.stale;
const dist=(a,b)=>Math.hypot(a.x-b.x,a.z-b.z);
const mix=(a,b,u)=>a+(b-a)*u;
const names={well:'下井',rend:'金圈',fire:'带火',share:'分摊',neutralize:'消毒',foam:'泡沫',
  spin:'引壳',nova:'新星',cyst:'囊肿',wind:'侧风',ravage:'单接',feast:'分摊',pool:'放池',
  bomb:'炸弹',axe:'处斩',egg:'携卵',purge:'清除',wrath:'接击退'};

// 从当前场次的练习任务定位同一条点名。章节、战斗或事件变了就使用原有全景。
export function bindLesson(boss,tracks,items) {
  const {level,battle:D,cuts}=tracks;
  const plan=lessons[level+'-'+boss.k];
  if (!plan || !boss.cycles || D.key!==boss.k || D.duration!==plan.duration ||
      !boss.live?.data?.includes('/data-'+plan.source) || !boss.live.lesson?.includes('/lesson-'+plan.lesson) ||
      boss.rows.length!==plan.cues.length) return null;
  const [label,type,at,id,t,peer]=plan.contrast;
  const target=items.find(r=>r.type===type && r.at===at && r.actor===id && t>=r.at && t<r.end);
  const other=peer && items.find(r=>r.type===type && r.actor===peer && t>=r.at && t<r.end);
  const index=boss.rows.findIndex(r=>r.s*1000<=t && t<r.e*1000);
  if (!target || index<0 || peer && !other) return null;
  if (type==='pair' && (green(target.wave,id,t)!==3 || green(target.wave,peer,t)!==1 ||
      !target.wave.events.some(([when,a,b,total])=>when>t && a===id && b===peer && total===4))) return null;
  if (target.shield && (target.mate!==peer || !target.goal)) return null;
  const chapters=boss.rows.map((row,i)=>{
    const ids=plan.focus[i] ?? cuts[row.original]?.ids ?? [];
    const focus=ids.filter(n=>D.tracks[n]?.length).slice(0,2);
    const beat=plan.beats[i];
    return {focus,cues:plan.cues[i].split(','),beat,events:items.filter(r=>focus.includes(r.actor) &&
      r.end>row.s*1000 && r.at<row.e*1000 && (names[r.type] || ['pair','orb'].includes(r.type)))};
  });
  if (chapters.some(({beat},i)=>beat && !(beat>boss.rows[i].s*1000 && beat<boss.rows[i].e*1000))) return null;
  const clock=(row,i,value,inverse=false)=>clockAt(row,value,inverse,chapters[i].beat && chapters[i].beat/1000);
  const compareTime=clock(boss.rows[index],index,t/1000,true);
  return {plan,chapters,target,other,t,index,clock,compareTime,compareLabel:label+'对照',compareTitle:plan.warning};
}

const mean=(points,key)=>points.reduce((s,p)=>s+p[key],0)/points.length;
const center=points=>({x:mean(points,'x'),z:mean(points,'z')});
function box(points,minimum) {
  const xs=points.map(p=>p.x), zs=points.map(p=>p.z);
  const x=(Math.max(...xs)+Math.min(...xs))/2, z=(Math.max(...zs)+Math.min(...zs))/2;
  const h=Math.max(minimum, ...points.map(p=>Math.max(Math.abs(p.x-x)*1.52,Math.abs(p.z-z)*2.55)));
  return {x,z,h};
}

// 预先从存活队员和点名轨迹采样。约两秒一个镜位，同一画面与帧率、拖动方向无关。
function cameraPath(engine,rows,chapters) {
  const {D,ids,pose}=engine;
  const path=[];
  for (const [i,row] of rows.entries()) {
    const start=row.s*1000,end=Math.min(row.e*1000,D.duration);
    const count=Math.max(1,Math.ceil((end-start)/2200));
    for (let j=0;j<=count;j++) {
      const time=mix(start,end,j/count);
      const people=ids.map(id=>pose(D.tracks[id],time)).filter(alive);
      const actors=chapters[i].focus.map(id=>pose(D.tracks[id],time)).filter(alive);
      const main=pose(D.tracks[0],time);
      const party=people.length ? center(people) : main;
      let shot;
      if (actors.length) {
        const mid=center(actors);
        const context=[party,main].filter(p=>p && dist(p,mid)<42);
        shot=box([...actors,...context],27);
      } else {
        // 离群者和分层玩家不应把全队拉成小点。两翼分屏另由原相机渲染。
        people.sort((a,b)=>dist(a,party)-dist(b,party));
        const group=people.slice(0,Math.ceil(.88*people.length));
        if (!group.length || main && dist(main,party)<46) group.push(main);
        shot=box(group,47);
        // 下井队员另有同步小窗，外场镜头留在首领和未进井的队伍。
        if (D.key===41 && row.short==='打断诅咒') shot=box([party,main],43);
      }
      const cut=j===0 && (row.skip || !path.length || Math.abs(path.at(-1).time-start)>2);
      if (!j && !cut) continue;
      path.push({...shot,time,cut});
    }
  }
  // 平滑连续镜位，不越过剪掉重复轮的位置。
  const keys=path.map((p,i)=>{
    const a=p.cut ? p : path[i-1], b=path[i+1]?.cut ? p : path[i+1] ?? p;
    return {time:p.time,cut:p.cut,x:(a.x+2*p.x+b.x)/4,z:(a.z+2*p.z+b.z)/4,h:(a.h+2*p.h+b.h)/4};
  });
  return t=>{
    const i=keys.findIndex(p=>p.time>t);
    if (i<1) return i<0 ? keys.at(-1) : keys[0];
    const a=keys[i-1],b=keys[i];
    const u=b.cut ? 0 : (t-a.time)/(b.time-a.time);
    return {x:mix(a.x,b.x,u),z:mix(a.z,b.z,u),h:mix(a.h,b.h,u)};
  };
}

function along(a,b,n) {
  const d=dist(a,b) || 1;
  return {x:a.x+(b.x-a.x)*n/d,z:a.z+(b.z-a.z)*n/d};
}

// 红叉始终是教学假设，只计算投影，绝不向练习引擎写入伤害或位置。
export function comparison(lesson,poses,ids) {
  const {target:r,other,t}=lesson;
  const a=poses[r.actor], b=other && poses[other.actor];
  if (!alive(a) || other && !alive(b)) return null;
  const team=ids.filter(id=>id!==r.actor && alive(poses[id]));
  const rings=[], paths=[];
  const mark=(p,size,color)=>rings.push([p,size,color]);
  const arrow=(from,to,color)=>paths.push([from,to,color]);
  let wrong,reason;
  switch (r.type) {
    case 'pair': {
      const bad=team.filter(id=>green(r.wave,id,t)===3).sort((i,j)=>dist(a,poses[i])-dist(a,poses[j]))[0];
      if (!bad) return null;
      wrong=poses[bad];
      reason=bad+' 号 · 三绿错配';
      arrow(a,b,mint);
      arrow(a,wrong,red);
      break;
    }
    case 'well':
      mark(r.goal,5.92,mint);
      wrong={x:r.goal.x-3,z:r.goal.z+2};
      reason='非本组误入';
      break;
    case 'ravage': {
      // 复用本次首领朝向和扇形判定，只在劫掠实际覆盖的区域放错位示意。
      const origin=poses[0];
      wrong=[6,4,2,0].map(n=>along(origin,r.goal,dist(origin,r.goal)+n)).find(p=>r.contains(p));
      if (!wrong) return null;
      arrow(origin,wrong,red);
      reason='队友误入正面';
      break;
    }
    case 'spin': {
      const group=team.map(i=>poses[i]);
      if (!group.length) return null;
      const count=p=>group.filter(q=>dist(p,q)<=7).length;
      wrong=group.reduce((p,q)=>count(q)>count(p)?q:p);
      reason='向大团引壳';
      arrow(poses[0],a,mint);
      arrow(poses[0],wrong,red);
      break;
    }
    case 'feast':
      mark(r.goal,r.radius,gold);
      wrong={x:r.goal.x-13,z:r.goal.z+8};
      reason='站在分摊外';
      break;
    case 'bomb':
      if (r.shield) {
        mark(a,15,gold); mark(b,15,mint);
        mark(r.goal,1.8,'#fff');
        wrong={x:r.goal.x-18,z:r.goal.z};
        reason='漏掉护盾';
        arrow(wrong,r.goal,red);
        break;
      }
      // 英雄难度只需要分散，和史诗的双弹破盾分开处理。
    default: {
      const gap=r.type==='egg' ? eggClearance : r.type==='pool' ?
        3+6*(r.due-t)/(r.due-r.at) : r.spread;
      if (!b || !(gap>0)) return null;
      mark(a,gap,gold);
      mark(b,gap,mint);
      wrong=along(b,a,gap*.68);
      reason=r.type==='egg'?'携卵相撞':'间距不足';
      break;
    }
  }
  const points=[a,b,wrong,r.goal,...paths.flatMap(([p,q])=>[p,q])].filter(Boolean);
  for (const [p,n] of rings) points.push({x:p.x+n,z:p.z+n},{x:p.x-n,z:p.z-n});
  return {wrong,reason,rings,paths,points};
}

function taskLabel(item,t) {
  if (!item || t<item.at || t>=item.end) return '';
  if (item.type==='pair') {
    const n=green(item.wave,item.actor,t);
    return n ? n+'绿 '+(4-n)+'红' : '';
  }
  if (item.type==='orb') return t<item.due ? (item.color || '')+'球' : '已放球';
  if (item.due && t>=item.due) return '撤离';
  return names[item.type];
}

export function createDirector(engine,assignments,boss,tracks) {
  const {G,D,ids,camera,Vector3,pose}=engine;
  const lesson=bindLesson(boss,tracks,assignments.flatMap(g=>g.items));
  if (!lesson) return null;
  const {plan,chapters,target,other,t:pauseAt,index:pauseRow}=lesson;
  const follow=cameraPath(engine,boss.rows,chapters);
  const paused=D.tracks.map(path=>path.length ? pose(path,pauseAt) : null);
  const example=comparison(lesson,paused,ids);
  if (!example) return null;
  const wide=box(example.points,35);
  // 对照近景沿两名队员的连线构图，纵向相隔很远也能同时入镜。
  const detail=example.points.slice(0,other ? 3 : 2);
  const close=box(detail,16);
  const axis=Math.atan2(detail[1].z-detail[0].z,detail[1].x-detail[0].x);
  const yaw=Math.abs(Math.sin(axis))>.5 ? (Math.cos(axis)<0 ? Math.PI-axis : -axis) : 0;
  const sin=Math.sin(yaw), cos=Math.cos(yaw);
  close.h=Math.max(16,...detail.map(p=>{
    const dx=p.x-close.x,dz=p.z-close.z;
    return Math.max(1.48*Math.abs(dx*cos-dz*sin),2.45*Math.abs(dz*cos+dx*sin));
  }));
  const lens=camera.clone(), vec=new Vector3();
  let last=-1;
  const accents=[];
  for (const chapter of chapters) {
    if (chapter.beat) accents.push([chapter.beat,435]);
    for (const event of chapter.events) {
      accents.push([event.at,690],[event.due || event.end,245]);
    }
  }
  const sounds=accents.sort((a,b)=>a[0]-b[0]).filter(([s],i,all)=>!i || s-all[i-1][0]>950);

  function project(p,cam=lens,pane=-1) {
    vec.set(p.x,p.y || 0,p.z).project(cam);
    if (!Number.isFinite(vec.x+vec.y) || Math.abs(vec.z)>1) return null;
    return [(pane<0?640:320)*(1+vec.x)+(pane>0?640:0),360*(1-vec.y)];
  }
  function ring(c,p,radius,color) {
    const points=[];
    for (let i=0;i<=56;i++) {
      const u=i*Math.PI/28;
      const xy=project({x:p.x+radius*Math.cos(u),z:p.z+radius*Math.sin(u)});
      if (!xy) return;
      points.push(xy);
    }
    line(c,points,ink,5); line(c,points,color,2.6);
  }
  const used=[];
  function tag(c,at,label,color,side,low=false,pane=-1) {
    if (!at) return;
    const [x,y]=at;
    if (x<0 || x>1280 || y<81 || y>614) return;
    const mid=pane<0 ? 640 : 320+640*pane, range=pane<0 ? 510 : 200;
    const dx=limit(x+side*148,mid-range,mid+range);
    const offsets=low ? [105,-125,162,-182,229,-235] : [-114,-170,106,163,-228,225];
    const top=pane>=0 ? 247 : 201;
    const dy=offsets.map(d=>limit(y+d,top,552)).find(v=>Math.abs(y-v)>56 &&
      used.every(([i,j])=>Math.abs(dx-i)>244 || Math.abs(v-j)>49));
    if (dy==null) return;
    used.push([dx,dy]);
    line(c,[at,[dx,dy]],ink,5); line(c,[at,[dx,dy]],color,2.4);
    badge(c,dx,dy,label,color);
  }
  function mark(c,p,id,key,color,side,pane=-1) {
    if (!alive(p)) return;
    const at=project(p,pane<0 ? lens : G.panels[pane],pane);
    if (!at || at[1]<84 || at[1]>610) return;
    c.beginPath(); c.ellipse(...at,21,13,0,0,2*Math.PI);
    c.strokeStyle=ink;c.lineWidth=6;c.stroke();
    c.strokeStyle=color;c.lineWidth=3;c.stroke();
    tag(c,at,id+' 号'+(key?' · '+key:''),color,side,false,pane);
  }
  function showContrast(c,poses,t) {
    for (const [p,r,color] of example.rings) ring(c,p,r,color);
    for (const [p,q,color] of example.paths) {
      const a=project(p),b=project(q);
      if (a && b) {
        c.setLineDash([11,7]);
        line(c,[a,b],ink,6);line(c,[a,b],color,3);
        c.setLineDash([]);
      }
    }
    const at=project(example.wrong);
    if (at) {
      const [x,y]=at;
      for (const i of [-1,1]) {
        const path=[[x-13,y-13*i],[x+13,y+13*i]];
        line(c,path,ink,10);line(c,path,red,6);
      }
      tag(c,at,example.reason,red,x>640?1:-1,true);
    }
    const side=other && project(poses[target.actor])?.[0]>project(poses[other.actor])?.[0] ? 1 : -1;
    mark(c,poses[target.actor],target.actor,taskLabel(target,t),gold,side);
    if (other) mark(c,poses[other.actor],other.actor,taskLabel(other,t),mint,-side);
    if (target.shield) tag(c,project(target.goal),'护盾','#fff',1,true);
  }
  return {
    compareTime:lesson.compareTime, compareLabel:lesson.compareLabel, compareTitle:lesson.compareTitle,
    clock:lesson.clock,
    begin(near,index,compare) {
      const frozen=compare && index===pauseRow && Math.abs(G.time-pauseAt)<100;
      const shoulder=frozen && near;
      const {x,z,h}=frozen ? (shoulder?close:wide) : follow(G.time);
      if (shoulder) lens.position.set(x+h*1.03*sin,h*.78,z+h*1.03*cos);
      else lens.position.set(x,h,z+h*.54);
      lens.lookAt(x,0,z);
      lens.aspect=16/9;
      lens.fov=shoulder ? 49 : 51;
      lens.updateProjectionMatrix();
      lens.updateMatrixWorld();
      G.lessonLens=lens;
    },
    sound(play,enabled) {
      const t=G.time;
      if (enabled && last>=0 && t>last && t-last<550) {
        const beat=sounds.find(([at])=>last<at && at<=t);
        if (beat) play(beat[1]);
      }
      last=enabled?t:-1;
    },
    paint(c,poses,v,index,second,compare) {
      const t=G.time,row=boss.rows[index],chapter=chapters[index];
      const frozen=compare && index===pauseRow && Math.abs(t-pauseAt)<100;
      c.save();
      c.lineJoin=c.lineCap='round';
      used.length=0;
      if (frozen) showContrast(c,poses,pauseAt);
      else if (G.panels) {
        line(c,[[640,0],[640,720]],ink,4);
        G.panels.forEach((cam,pane)=>{
          badge(c,320+640*pane,107,pane?'东翼':'西翼',pane?mint:gold);
          const egg=chapter.events.find(r=>r.type==='egg' && t>=r.at && t<r.end && poses[r.actor].x*(pane?1:-1)>0);
          if (egg) mark(c,poses[egg.actor],egg.actor,'携卵',pane?mint:gold,pane?1:-1,pane);
        });
      } else {
        // 井下小窗、球色、坦克和小怪血条沿用本场原始图层，传入与三维场景相同的镜头。
        c.save();
        engine.badges(c,1280,720,poses,G,lens);
        c.restore();
        if (D.key===78 && engine.waves) {
          waveArrows(c,t,poses,poses[chapter.focus[0] ?? 0],engine.waves,(p,y)=>project({...p,y}));
        }
        chapter.focus.forEach((id,j)=>{
          const event=chapter.events.find(r=>r.actor===id && r.at<=t && t<r.end);
          if ((G.inset && D.key===41) || (!event && engine.kind(id)===0)) return;
          if (D.key===50 && chapter.events.some(r=>r.type==='pair')) return;
          mark(c,poses[id],id,taskLabel(event,t),j?mint:gold,j?1:-1);
        });
      }
      const cue=frozen ? '失误示意 · '+plan.warning : chapter.cues[+second];
      frame(c,engine,v,row,cue,frozen ? plan.explain : row.lines[+second],!frozen && !G.inset);
      c.restore();
      return true;
    },
  };
}
