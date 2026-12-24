import {createGuide} from './assignments.js?v=live15';
import {eggContact,pickupTime} from './egg-contact.js?v=live14';

const distance=(a,b)=>Math.hypot(a.x-b.x,a.z-b.z);

// 共享场景与技能区域，单独保存每个参战者的生命、接触历史和分工进度。
// 观战不运行。团队失误留在战场内，只有明确的团灭条件中断接管者。
export function createTeam(engine,groups,hazards,landings,recorded) {
  const {D,G,ids,kind,pose}=engine;
  const byId=[], ordered=groups.flatMap(g=>g.items).sort((a,b)=>a.start-b.start);
  const eggs=ordered.filter(i=>i.egg);
  const matches=new Map();
  const active=[], results=new Map(), lost=new Map(), carried=new Map();
  let index, last, selected, failure, previousHero, hero, notice, deaths, now;
  for (const id of ids) {
    const meter=hazards.meter();
    const local=Object.create(G);
    Object.assign(local,{selected:id,practice:null,strike:null,hero:null});
    const scene=Object.create(engine,{G:{value:local},automated:{value:true}});
    const member=byId[id]={id,meter,scene,rows:new Set()};
    member.contact=zone=>{
      for (const row of member.rows) row.guide.onHit(zone);
    };
  }

  function reset() {
    last=now=previousHero=hero=failure=notice=null;
    selected=G.selected;
    index=deaths=active.length=0;
    results.clear();
    matches.clear();
    lost.clear();
    carried.clear();
    for (const id of ids) {
      const m=byId[id];
      m.rows.clear();
      m.meter.reset();
      m.dead=m.prev=m.health=null;
      m.scene.G.strike=null;
    }
  }
  const waves=[];
  function prepare(t) {
    waves.length=0;
    for (const w of hazards.waves) if ((w.start ?? w.m-2400)<=t && t<w.end) waves.push(w);
  }
  // 同一轮接触只消费一次。对方在本帧稍后才结算时也能读到同一配对结果。
  function matched(item,id,t) {
    const row=matches.get(item.type+'-'+id);
    return row && row.at<=t && row.until>item.at && row.round===item.wave ? row.partner : null;
  }
  function match(item,id,t) {
    const other=ordered.find(i=>i.actor===id && i.type===item.type && i.at<=t && i.end>t);
    const until=other?.end ?? item.end;
    matches.set(item.type+'-'+item.actor,{partner:id,at:t,until:item.end,round:item.wave});
    matches.set(item.type+'-'+id,{partner:item.actor,at:t,until,round:item.wave});
  }
  function alive(id) {return id===G.selected || !byId[id]?.dead;}
  function heal(id,n) {
    if (id!==G.selected && alive(id)) byId[id]?.meter.heal(n);
  }
  // 玩家不再沿录像运动。队友的接触判定也必须看到玩家在两帧之间的实际位置。
  function sample(id,t) {
    if (G.mode!=='walk') return;
    const dead=byId[id]?.dead;
    if (dead && t>=dead.t) return dead;
    if (id!==selected || !hero || t>now) return;
    if (t===now) return hero;
    if (!previousHero || t<previousHero.t) return;
    const a=previousHero, f=(t-a.t)/(now-a.t);
    return {x:a.x+(hero.x-a.x)*f,z:a.z+(hero.z-a.z)*f,hp:100};
  }
  function message(text,priority) {
    if (!notice || notice.until<=now || priority>notice.priority)
      notice={text,priority,until:now+(priority>=2?2600:1300)};
  }
  function die(m,p,t,name) {
    if (m.dead) return;
    m.dead={x:p.x,z:p.z,yaw:p.yaw,t,hp:0,speed:0,stale:false,attack:null,path:null};
    deaths++;
    message(m.id+' 号阵亡 · '+name,3);
    for (const row of m.rows) if (row.item.egg) carried.delete(row.item.id);
  }
  function hasEgg(item) {
    return alive(item.actor) && carried.has(item.id);
  }
  function lostOrb(id,start) {return lost.get(id)===start;}
  function finish(row,outcome) {
    const {item,m}=row;
    if (results.has(item.id)) return;
    results.set(item.id,outcome);
    if (outcome.status==='success') return;
    if (item.egg) carried.delete(item.id);
    if (item.ball) lost.set(item.actor,item.at);
    const reason=item.actor+' 号 · '+outcome.reason;
    if (outcome.status==='wipe' && !failure)
      failure={...outcome,name:item.name,reason,start:item.start};
    if (!m.dead && !['guard','burst','shield'].includes(item.type)) {
      const name=item.type==='taunt'?'换嘲':item.name;
      message(item.actor+' 号 · '+name+'失败',2);
    }
  }
  function createRow(item) {
    const m=byId[item.actor];
    const guide=createGuide(item,m.scene,true);
    const row={item,m,guide,serial:0,nextStrike:0};
    // 进入正在进行的分工时承接该时刻已经获得的光环，不补判接管前的动作。
    if (last>=item.at && item.egg && last<item.end) carried.set(item.id,item.at);
    if (last>=item.at && item.ball) Object.assign(guide.state,{picked:true,pickedAt:item.at});
    if (last>=item.at && (item.ticks || item.type==='taunt')) guide.state.taunted=true;
    m.rows.add(row);
    active.push(row);
  }
  function take(row,cargo) {
    const {item,m,guide}=row;
    if (now<item.at || m.dead || !m.scene.G.hero || m.scene.G.hero.stale) return;
    const key=item.id;
    if (item.egg && cargo?.id===key) {
      finish(row,{status:'failure',reason:'蛇卵已被其他队员接走。'});
      return;
    }
    if ((!item.egg || carried.has(key)) && (!item.ball || guide.state.picked)) return;
    const path=D.tracks[item.actor];
    // 日志中的获得事件比插值坐标精确。偏离实录的队员必须实际碰到目标。
    const logged=(last<=item.at || (!m.prev && now<=item.at+1600)) &&
      distance(pose(path,item.at),recorded(path,item.at))<.01;
    if (item.egg) {
      const when=logged ? item.at : item.pickup && pickupTime(item,m.prev,m.scene.G.hero,now,item.at+1600);
      if (when!=null) carried.set(key,when);
    } else if (item.ball && logged && !G.ballPosition?.(item.ball)) {
      Object.assign(guide.state,{picked:true,pickedAt:item.at});
    }
  }
  function shells() {
    if (carried.size<2) return;
    const contacts=[];
    for (const item of eggs) {
      if (!item.volatile || !hasEgg(item)) continue;
      const m=byId[item.actor], p=m.scene.G.hero;
      if (!p || p.stale || !m.prev) continue;
      const hit=eggContact(item,eggs,D.tracks,pose,m.prev,p,now,carried.get(item.id),item.actor,
        other=>other.actor>item.actor && hasEgg(other));
      if (hit) contacts.push({item,...hit});
    }
    for (const hit of contacts.sort((a,b)=>a.time-b.time)) {
      const {item,actor,time}=hit;
      const other=eggs.find(e=>e.actor===actor && hasEgg(e) && e.at<=time && time<e.end);
      if (!other || !hasEgg(item)) continue;
      const reason=item.actor+' 号与 '+actor+' 号携卵者相撞，触发剧毒喷溅。';
      message(reason,2);
      for (const egg of [item,other]) {
        const row=active.find(r=>r.item===egg);
        if (row) finish(row,{status:'failure',reason,time});
      }
    }
  }
  function perform(row,poses) {
    const {m,item,guide}=row, local=m.scene.G;
    if (results.has(item.id)) return;
    if (m.dead) {
      const wipe=item.ticks && now>=item.at;
      if (!item.ticks || wipe) finish(row,{status:wipe?'wipe':'failure',reason:'队员已阵亡，无法完成'+item.name+'。'});
      return;
    }
    if (!local.hero || local.hero.stale) return;
    if (item.egg) guide.state.carried=hasEgg(item);
    if (guide.ready && (item.ticks || now>=item.at)) guide.act();
    const focus=guide.state.focus;
    if (focus && now>=row.nextStrike && now<=item.end) {
      const target=focus.spot || poses[focus.actor], melee=kind(m.id)<2;
      const reach=(melee?5:40)+(focus.boss?(D.key===78?15:5):melee?2:0);
      if (target && !target.stale && target.hp!==0 && distance(local.hero,target)<=reach) {
        local.strike={key:item.id,time:now,serial:++row.serial};
        row.nextStrike=now+(melee?1320:1620);
        if (focus.heal) heal(focus.actor,12);
      }
    }
    // 同一套判定在无绘制模式下运行，换嘲、对球、清除、落点与分摊均用实坐标。
    guide.draw(null);
    if (guide.result) finish(row,guide.result);
  }
  function redraw(poses) {
    for (const id of ids) {
      const m=byId[id], p=poses[id];
      if (!p || id===selected) continue;
      if (m.dead) Object.assign(p,m.dead);
      else if (!p.stale) p.hp=m.meter.hp;
    }
  }
  function step(poses,t,cargo) {
    if (G.mode!=='walk') return;
    if (selected!==G.selected || (now!=null && t<now)) reset();
    if (now===t) return redraw(poses);
    last=now ?? t;
    now=t;
    previousHero=hero;
    hero={x:G.hero.x,z:G.hero.z,y:G.hero.y,t,hp:100};
    if (carried.size) for (const egg of eggs) if (egg.end<=last) carried.delete(egg.id);
    landings.updateTeam(last,now,recorded);
    while (index<ordered.length && ordered[index].start<=t) {
      const item=ordered[index++];
      if (item.actor===selected || item.end<=last) continue;
      // 只接管尚未结算的分工，不能从撤离或片尾阶段开始，反判早已结束的任务。
      if (item.impact && item.at<last || (item.due ?? Infinity)<last ||
          (item.type==='guard' || item.type==='burst' || item.type==='shield') && item.at<last) continue;
      createRow(item);
    }
    for (const id of ids) {
      if (id===selected) continue;
      const m=byId[id], p=poses[id];
      m.scene.G.hero=p;
      if (!p) continue;
      if (!m.dead && p.hp<=0 && !p.stale) die(m,p,t,'实录阵亡');
      if (m.dead) { Object.assign(p,m.dead); continue; }
      if (p.stale) {m.meter.interrupt();m.prev=m.health=null;continue;}
      // 只采用实录里可证实的回血增量，不直接套用整条血线，不复活练习中死亡的队员。
      if (m.health!=null && p.hp>m.health) m.meter.heal(p.hp-m.health);
      m.health=p.hp;
      const hit=m.meter.advance(id,t,p,m.contact);
      if (hit?.lethal) {
        die(m,p,hit.time,hit.name);
        Object.assign(p,m.dead);
      } else {
        if (hit?.damage) message(id+' 号 · '+hit.name+' −'+Math.ceil(hit.damage),1);
        p.hp=m.meter.hp;
      }
    }
    for (const row of active) if (row.item.egg || row.item.ball) take(row,cargo);
    shells();
    for (let i=0;i<active.length;) {
      const row=active[i], {item,m}=row;
      perform(row,poses);
      if (results.has(item.id) || t>=item.end) {
        if (!results.has(item.id)) finish(row,{status:'failure',reason:'结算时没有有效位置。'});
        m.rows.delete(row);
        // 成功交付的终帧仍要给接管者做帧间扫碰，下一帧清除。
        active.splice(i,1);
      } else i++;
    }
    for (const id of ids) {
      if (id===selected) continue;
      const m=byId[id], p=poses[id];
      if (p && !p.stale && !m.dead) m.prev={x:p.x,z:p.z,t};
    }
  }
  reset();
  return {step,redraw,prepare,waves,matched,match,reset,sample,alive,heal,results,hasEgg,lostOrb,unsafe:hazards.unsafe,
    get failure(){return failure;},
    get text(){return [deaths?'阵亡 '+deaths+' 人':'',notice?.until>now ? notice.text:''].filter(Boolean).join(' · ');}};
}
