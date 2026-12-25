import {roles,planDrills,routeFor,createDrill} from './log-drills.js?v=tactics30';

const clock=ms=>Math.floor(ms/60000)+':'+String(Math.floor(ms/1000)%60).padStart(2,'0');
const jobs=['坦克','近战','远程','治疗'];
const html=`<div class="raid3d-picker" hidden>
  <section role="dialog" aria-label="分工练习">
    <header><strong>机制练习</strong><button data-close>返回观战</button></header>
    <div class="raid3d-format"><button data-route="phase">阶段连练</button><button data-route="single">单项练习</button></div>
    <div class="raid3d-roles">${jobs.map((s,i)=>'<button data-role="'+i+'">'+s+'</button>').join('')}</div>
    <div class="raid3d-launch"><select data-phase aria-label="选择练习阶段"></select></div>
    <div class="raid3d-filters"></div>
    <div class="raid3d-launch"><select data-actor aria-label="指定队员"></select><button data-free>自由走位</button></div>
    <p data-goal></p>
    <div class="raid3d-launch"><select data-instance aria-label="队员与出现时刻"></select><button data-start>开始连练</button></div>
    <small>WASD 或摇杆移动，空格跳跃，E 处理分工。位置和伤害为练习示意。</small>
  </section></div>
  <div class="log-running" hidden>
    <div class="raid3d-health" role="meter" aria-label="练习生命值" aria-valuemin="0" aria-valuemax="100"><i></i><b></b></div>
    <div class="raid3d-practice"><div><b></b><button data-again>重练</button><button data-change>换职责</button><button data-exit>退出</button></div><span></span></div>
    <div class="raid3d-actions"><div class="raid3d-stick" aria-label="拖动移动"><i></i></div><button data-jump>跳跃</button></div>
    <div data-combat></div><div class="raid3d-parallel" hidden></div>
    <button data-act hidden><span></span> <kbd>E</kbd></button>
    <div class="raid3d-hit" hidden><i></i><span role="status"></span></div>
  </div>
  <div class="raid3d-death" hidden><section role="alertdialog" aria-label="练习结果">
    <strong></strong><b></b><p></p><div><button data-retry>重试 R</button><button data-next>下一阶段</button>
    <button data-switch>换职责</button><button data-watch>返回观战</button></div>
  </section></div>`;

export function mountDrills(host,options,data,signal,focus,refresh,redraw) {
  const plan=planDrills(data,options.boss), {media}=options;
  const wrap=document.createElement('div');
  wrap.className='raid3d-view log-drills';
  wrap.innerHTML=html;
  host.append(wrap);
  const $=s=>wrap.querySelector(s), listen=(el,k,f,opt={})=>el.addEventListener(k,f,{signal,...opt});
  const picker=$('.raid3d-picker'), running=$('.log-running'), result=$('.raid3d-death');
  const actor=$('[data-actor]'), phase=$('[data-phase]'), list=$('[data-instance]'), filters=$('.raid3d-filters');
  const stick=$('.raid3d-stick'), status=$('.raid3d-practice'), meter=$('.raid3d-health'), action=$('[data-act]');
  const keys=new Set();
  let role=null,stage=0,continuous=true,member,groups=[],run,sim,activeId,lastHit,stickX=0,stickZ=0;
  const active=()=>!!sim||!picker.hidden;
  function release(){
    keys.clear();stickX=stickZ=0;stick.firstElementChild.style.transform='';
  }
  function update(){
    picker.hidden=false;
    const group=groups[stage], id=continuous?group?.id:list.value;
    const item=group?.items.find(i=>i.id===id);
    const work=group?.items.filter(e=>e.job)||[];
    $('[data-start]').disabled=!member || !id;
    $('[data-free]').disabled=!member;
    $('[data-goal]').textContent=!member?'先选择职责，再选择队员和分工。':continuous?
      group.items.length+' 个机制 · '+(work.length?work.slice(0,3).map(e=>e.job).join('、'):'跟队避险'):
      item?.hint||'勾选本阶段的练习分工';
    options.onRole(role,groups,id);
  }
  function choose(id){
    const group=groups[stage];
    const enabled=new Set([...filters.querySelectorAll('input:checked')].map(el=>el.value));
    const items=continuous?[group].filter(Boolean):group?.items.filter(e=>enabled.has(e.type))||[];
    list.replaceChildren(...items.map(e=>new Option(continuous?clock(e.start)+' — '+clock(e.end):
      clock(e.at)+' · '+e.label,e.id)));
    list.disabled=!items.length||continuous;
    if(items.some(v=>v.id===id)) list.value=id;
    update();
  }
  function select(id){
    for(const opt of actor.options) {
      const person=plan.members.find(p=>p.id===+opt.value);
      if(!person) continue;
      const work=routeFor(plan,person)[stage].items.map(e=>e.job).filter(Boolean);
      const unique=[...new Set(work)].sort((a,b)=>Number(['爆发','转火','群疗'].includes(a))-Number(['爆发','转火','群疗'].includes(b)));
      opt.textContent=person.name+' · '+(unique.slice(0,3).join('、')||'跟队避险');
    }
    member=plan.members.find(m=>m.id===+actor.value);
    groups=member?routeFor(plan,member):[];
    for(const b of wrap.querySelectorAll('[data-route]')) b.setAttribute('aria-pressed',(b.dataset.route==='phase')===continuous);
    for(const b of wrap.querySelectorAll('[data-role]')) b.setAttribute('aria-pressed',+b.dataset.role===role);
    phase.selectedIndex=stage;
    filters.replaceChildren();
    $('[data-start]').textContent=continuous?'开始连练':'开始练习';
    const items=groups[stage]?.items||[];
    if(!continuous) {
      const preferred=items.find(i=>i.id===id)||items.find(i=>i.job)||items[0];
      for(const [type,label] of new Map(items.map(e=>[e.type,e.label.split(' · ')[0]]))) {
        const l=document.createElement('label'), input=document.createElement('input');
        input.type='checkbox';input.value=type;input.checked=type===preferred.type;
        l.append(input,label);filters.append(l);
      }
    }
    choose(id);
  }
  function pick(index,id) {
    if(sim) reset();
    options.onRequireFull();
    media.pause();
    const old=member?.id;
    role=index;
    const people=plan.members.filter(p=>p.role===roles[role]);
    actor.replaceChildren(...people.map(p=>new Option(p.name+' · '+p.id+' 号',p.id)));
    actor.disabled=!people.length;
    if(!people.length) actor.add(new Option('选择职责',''));
    if(people.some(p=>p.id===old)) actor.value=old;
    if(id) {
      const i=plan.phases.findIndex(p=>p.id===id);
      if(i>=0){stage=i;continuous=true;}
      else {stage=plan.events.find(e=>e.id===id)?.phase??stage;continuous=false;}
    }
    picker.hidden=false;
    options.onPracticeState(true);
    select(id);
  }
  function openPicker() {
    stage=Math.max(0,plan.phases.findLastIndex(p=>p.start<=media.currentTime*1000));
    const current=options.currentRole();
    pick(sim?role:current?current-1:null);
    ($('.raid3d-roles [aria-pressed=true]')||$('[data-role]')).focus({preventScroll:true});
  }
  phase.replaceChildren(...plan.phases.map((p,i)=>new Option((i+1)+' · '+p.label,i)));
  for(const b of wrap.querySelectorAll('[data-role]')) listen(b,'click',()=>pick(+b.dataset.role));
  for(const b of wrap.querySelectorAll('[data-route]')) listen(b,'click',()=>{continuous=b.dataset.route==='phase';select();});
  listen(actor,'change',()=>select());
  listen(phase,'change',()=>{stage=+phase.value;select();});
  listen(filters,'change',()=>choose(list.value));
  listen(list,'change',update);
  function reset() {
    release();
    sim=null; activeId=lastHit=null;
    picker.hidden=running.hidden=result.hidden=true;
    host.classList.remove('in-drill');
    options.onTraining(false);
  }
  function exitPractice() {
    reset();
    options.onPracticeState(false);
    refresh();
    redraw();
  }
  function watch() {
    exitPractice();
    options.onResume(media.currentTime);
  }
  function launch(route) {
    release();
    run=route;
    sim=createDrill(plan,member,route);
    options.onRole(role,groups,route.single?route.items[0].id:route.id);
    activeId=lastHit=null;
    picker.hidden=result.hidden=$('.raid3d-hit').hidden=true;
    running.hidden=false;
    host.classList.add('in-drill');
    options.onTraining(true,1);
    focus(member.id);
    options.onResume(run.start/1000,true);
    redraw();
  }
  function start() {
    const g=groups[stage];
    if(continuous) return launch(g);
    const item=g.items.find(v=>v.id===list.value);
    if(!item) return;
    launch({...g,start:Math.max(0,item.at-4200),end:Math.min(data.duration,item.end+300),items:[item],single:true});
  }
  function retry() {if(sim) launch(run);}
  function next() {
    if(run.single) {
      const j=list.selectedIndex+1;
      if(j>=list.length) return openPicker();
      list.selectedIndex=j;
    } else { stage++;phase.selectedIndex=stage; }
    start();
  }
  listen($('[data-start]'),'click',start);
  listen($('[data-free]'),'click',()=>launch({...groups[stage],free:true,
    start:Math.min(media.currentTime*1000,data.duration-1000),end:data.duration,items:groups.flatMap(g=>g.items)}));
  listen($('[data-next]'),'click',next);
  for(const s of ['[data-again]','[data-retry]']) listen($(s),'click',retry);
  for(const s of ['[data-exit]','[data-close]','[data-watch]']) listen($(s),'click',watch);
  for(const s of ['[data-change]','[data-switch]']) listen($(s),'click',openPicker);
  listen($('[data-jump]'),'click',()=>sim?.jump());
  listen(action,'click',()=>sim?.act());
  listen(window,'keydown',e=>{
    if(!active()||e.metaKey||e.ctrlKey||e.altKey) return;
    if(e.code==='Escape') {e.preventDefault();e.stopPropagation();watch();return;}
    if(!sim || !['KeyW','KeyA','KeyS','KeyD','KeyE','KeyR','Space','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.code)) return;
    e.preventDefault();e.stopPropagation();
    if(e.repeat) return;
    if(e.code==='KeyR') retry();
    else if(e.code==='KeyE') sim.act();
    else if(e.code==='Space') sim.jump();
    else keys.add(e.code);
  },{capture:true});
  listen(window,'keyup',e=>keys.delete(e.code));
  listen(window,'blur',release);
  listen(stick,'pointerdown',e=>{stick.setPointerCapture(e.pointerId);steer(e);});
  function steer(e) {
    if(!stick.hasPointerCapture(e.pointerId)) return;
    const r=stick.getBoundingClientRect(),x=e.clientX-r.left-r.width/2,z=e.clientY-r.top-r.height/2;
    const l=Math.max(r.width*.35,Math.hypot(x,z));
    stickX=x/l;stickZ=z/l;
    stick.firstElementChild.style.transform='translate('+stickX*85+'%,'+stickZ*85+'%)';
  }
  listen(stick,'pointermove',steer);
  listen(stick,'lostpointercapture',release);
  function settle(state) {
    release();
    media.pause();
    options.onDeath();
    running.hidden=true;
    result.hidden=false;
    const {status,reason}=state.result;
    result.dataset.status=status;
    result.querySelector('strong').textContent={death:'已死亡',wipe:'团队覆灭',fail:'机制失败',success:'练习完成'}[status];
    result.querySelector('b').textContent=reason;
    result.querySelector('p').textContent=member.name+' · '+clock(state.time)+' · '+(state.task?.hint||run.label);
    const next=$('[data-next]');
    next.textContent=run.single?'下一项':'下一阶段';
    next.hidden=run.free||status!=='success'||(run.single?list.selectedIndex+1>=list.length:stage+1>=groups.length);
  }
  function hud(state) {
    const p=sim.me,task=state.task;
    if(state.result) {if(result.hidden) settle(state);return;}
    if(task && task.id!==activeId) {
      activeId=task.id;
      options.onRole(role,groups,activeId);
    }
    const hp=Math.ceil(p.hp);
    meter.setAttribute('aria-valuenow',hp);
    meter.firstElementChild.style.width=hp+'%';
    meter.lastElementChild.textContent='生命 '+hp;
    meter.classList.toggle('critical',hp<35);
    const goal=state.goal;
    const detail=goal?' · '+Math.round(Math.hypot(p.x-goal.x,p.z-goal.z))+' 码':'';
    status.querySelector('b').textContent=run.free?'自由走位':member.name+' · '+sim.tasks.filter(t=>t.done).length+'/'+sim.tasks.length;
    const countdown=task?((task.at>state.time?task.at:task.end)-state.time)/1000:0;
    const hint=task?.hint;
    const other=$('.raid3d-parallel');
    other.hidden=!state.parallel;
    if(state.parallel) other.textContent='同时 · '+state.parallel.hint;
    status.querySelector('span').textContent=p.stun?'冥河怒嚎 · 昏迷中':state.note||
      (task?(task.at>state.time?'即将 · ':'')+hint+detail+' · '+Math.max(0,countdown).toFixed(1)+' 秒':'继续走位，留意地面');
    $('[data-combat]').textContent='存活 '+state.alive+'/'+sim.roster.length+' · '+
      (p.layers?'湮消 '+p.layers+' 层':p.auto?(p.role==='healer'?'自动治疗':'自动攻击'):'射程外')+
      (p.stacks?' · 失效 '+p.stacks:'');
    action.hidden=!state.action;
    action.firstElementChild.textContent=state.action;
    const hit=$('.raid3d-hit');
    if(state.hurt && state.hurt!==lastHit) {
      lastHit=state.hurt;
      hit.hidden=false;
      hit.querySelector('span').textContent=lastHit.reason+' −'+lastHit.n;
      for(const a of hit.getAnimations({subtree:true})) a.currentTime=0;
    }
    if(lastHit && state.time-lastHit.time>720) hit.hidden=true;
  }
  function frame(time,heading,sampled) {
    if(!sim || media.seeking || time<run.start-100) return {points:sampled};
    const held=(k,a)=>Number(keys.has(k)||keys.has(a));
    const x=held('KeyD','ArrowRight')-held('KeyA','ArrowLeft')+stickX;
    const z=held('KeyS','ArrowDown')-held('KeyW','ArrowUp')+stickZ;
    const l=Math.max(1,Math.hypot(x,z)),c=Math.cos(heading)/l,s=Math.sin(heading)/l;
    sim.advance(media.ended?data.duration:time,{x:x*c+z*s,z:z*c-x*s});
    hud(sim.state);
    return sim.frame(sampled);
  }
  return {frame,openPicker,pick,exitPractice, get practicing(){return active();},
    get picking(){return !picker.hidden;},get dead(){return !result.hidden;},get running(){return !!sim;}};
}
