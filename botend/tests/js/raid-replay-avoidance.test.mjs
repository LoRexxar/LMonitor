import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const base=new URL('../../../static/portal/raid3d/',import.meta.url);
const read=name=>readFile(new URL(name+'.js',base),'utf8');
const url=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
const mechanics=url(await read('mechanics'));
const {createAvoidance}=await import(url((await read('avoidance')).replace(/\.\/mechanics\.js\?v=\w+/,mechanics)));
const {eggContact}=await import(url(await read('egg-contact')));

const egg=actor=>({id:'egg-'+actor,type:'egg',actor,egg:true,volatile:true,at:1000,end:9000});
const eggs=[egg(1),egg(2)];
function lane(items=eggs,changes={}) {
  const D={tracks:[[],[1],[2]],...changes};
  const G={selected:1,mode:'walk',hero:{x:0,z:0},drive(){}};
  const anchor={heldEgg:items[0]?.egg ? items[0] : null};
  const recorded=([id],t)=>({x:id===2?(t-5000)*.006:0,z:0,hp:100,speed:1});
  const move=createAvoidance({D,G,ids:[1,2],kind:()=>1,pose:recorded});
  move.bind([{items}],anchor);
  function step(t,override) {
    const poses=D.tracks.map(track=>recorded(track,t));
    Object.assign(poses[2],override);
    G.time=t;
    G.drive(poses);
    return poses[2];
  }
  function crossing() {
    let p;
    for (let t=3200;t<=5000;t+=40) p=step(t);
    return p;
  }
  return {D,G,move,step,crossing,anchor};
}

test('携卵者提前让开，扫碰与画面同步，主动追撞仍然孵化，重试恢复原位',()=>{
  const {D,G,move,step,crossing}=lane();
  const p=crossing();
  assert.ok(Math.abs(p.z)>3);
  assert.equal(move.pose(D.tracks[2],5000).z,p.z);
  const last={...G.hero,t:4980};
  assert.equal(eggContact(eggs[0],eggs,D.tracks,move.pose,last,G.hero,5000,1100),null);
  assert.equal(eggContact(eggs[0],eggs,D.tracks,move.pose,last,p,5000,1100).actor,2);
  assert.equal(step(5000).z,p.z);
  G.mode='log';
  assert.equal(move.pose(D.tracks[2],5000).z,0);
  G.mode='walk';
  move.reset();
  assert.equal(step(5000).z,0);
  assert.equal(crossing().z,p.z);
  for (let t=5040;t<=6800;t+=40) step(t);
  assert.equal(move.pose(D.tracks[2],6800).z,0);
});

test('不移动站定、死亡或断轨队友，切换接管者和大幅跳转时清空偏移',()=>{
  const {G,move,crossing,step}=lane();
  for (let t=3200;t<5000;t+=40) assert.equal(step(t,{x:0}).z,0);
  for (const status of [{hp:0},{stale:true}]) {
    crossing();
    assert.equal(step(5040,status).z,0);
  }
  crossing();
  assert.equal(step(5800).z,0);
  crossing();
  G.selected=2;
  assert.equal(step(5040).z,0);
  move.reset();
});

test('对球和撞圈以机制为先，互补或同有圈时不让，错误配色与单圈会让行',()=>{
  const wave={tags:{1:[1500,7000],2:[1500,7000]},events:[],initial:{1:1,2:3}};
  assert.equal(lane([],{tox:[wave]}).crossing().z,0);
  wave.initial[2]=2;
  assert.ok(Math.abs(lane([],{tox:[wave]}).crossing().z)>3.5);
  const marks=[1,2].map(actor=>({type:'neutralize',actor,at:1500,end:7000}));
  assert.equal(lane(marks).crossing().z,0);
  assert.ok(Math.abs(lane(marks.slice(0,1)).crossing().z)>2.1);
});

test('保留分摊、交接、双弹和同飞的路线，避让不越过平台边界或进入洞口',()=>{
  for (const props of [{share:9},{impact:true},{shield:[]},{flight:4400},{contains:()=>true}]) {
    const job={actor:2,at:4500,end:7000,...props};
    assert.equal(lane([job]).crossing().z,0);
  }
  const strip=[[-15,-1],[15,-1],[15,1],[-15,1]];
  assert.equal(lane(eggs,{map:{area:strip}}).crossing().z,0);
  const holes=[[[-14,-6],[14,-6],[14,-2],[-14,-2]]];
  const area=[[-15,-8],[15,-8],[15,8],[-15,8]];
  assert.ok(lane(eggs,{map:{area,holes}}).crossing().z>3);
});

function crowd({items=eggs,third,unsafe=()=>false,alive=()=>true,tox}={}) {
  const D={tracks:[[],[1],[2],[3]],tox};
  const events=[];
  const G={selected:1,mode:'walk',hero:{x:0,z:0},drive(poses){events.push(['原驱动',poses]);}};
  const recorded=([id],t)=>({hp:100,speed:1,x:id===2?(t-5000)*.006:0,z:0,
    ...(id===3?third(t):{})});
  const move=createAvoidance({D,G,ids:[1,2,3],kind:()=>1,pose:recorded});
  const anchor={heldEgg:items.find(i=>i.actor===1 && i.egg)};
  move.bind([{items}],anchor,{unsafe,alive,step(poses,t,cargo){
    assert.equal(move.pose(D.tracks[2],t),poses[2]);
    events.push(['全团',poses,t,cargo]);
  }});
  function frame(t) {
    const poses=D.tracks.map(track=>recorded(track,t));
    G.time=t;
    G.drive(poses);
    return poses;
  }
  return {frame,events,move,D};
}

test('避开第三名携卵者、普通队员和不相容球，站定的队员不被推开',()=>{
  const tags={1:[1000,9000],2:[1000,9000],3:[1000,9000]};
  for (const opts of [
    {items:[...eggs,egg(3)],z:-6,r:3},
    {items:eggs,z:-3.85,r:1},
    {items:[],tox:[{tags,initial:{1:1,2:1,3:2},events:[]}],z:-6,r:3.5},
  ]) {
    const {frame}=crowd({...opts,third:()=>({x:0,z:opts.z})});
    for (let t=3200;t<=6600;t+=40) {
      const [,,p,q]=frame(t);
      assert.equal(q.z,opts.z);
      assert.ok(Math.hypot(p.x-q.x,p.z-q.z)>opts.r);
      if (t===5000) assert.ok(p.z>3);
    }
  }
});

test('全团结算使用当帧修正坐标和当前携卵对象，早于原驱动，暂停重绘不重复结算',()=>{
  const {frame,events}=crowd({third:()=>({x:0,z:-3.85}),alive:id=>id!==3});
  for (let t=3200;t<=5000;t+=40) frame(t);
  const before=events.length;
  const poses=frame(5000);
  assert.equal(events.length,before+1);
  assert.equal(events.at(-3)[0],'全团');
  assert.equal(events.at(-3)[1],events.at(-2)[1]);
  assert.equal(events.at(-3)[2],5000);
  assert.equal(events.at(-3)[3],eggs[0]);
  assert.ok(poses[2].z < -3);
});

test('动态地板挡住侧移途中时换侧，归位时重新检查临时出现的危险带',()=>{
  let block=false;
  const unsafe=(id,p,t)=>id===2 && ((t<5000 && p.z<-.8 && p.z>-2) ||
    (block && p.z>1 && p.z<2));
  const {frame}=crowd({third:()=>({x:30,z:0}),unsafe});
  for (let t=3200;t<=5000;t+=40) assert.ok(!unsafe(2,frame(t)[2],t));
  assert.ok(frame(5000)[2].z>3);
  block=true;
  for (let t=5040;t<=6000;t+=40) assert.ok(frame(t)[2].z>=2);
  block=false;
  for (let t=6040;t<=6800;t+=40) frame(t);
  assert.equal(frame(6800)[2].z,0);
});

test('相向的两名携卵者预约不同侧，不能同时占用同一绕行位置',()=>{
  const {frame}=crowd({items:[...eggs,egg(3)],third:t=>({x:(5000-t)*.006,z:0})});
  for (let t=3200;t<=6200;t+=40) {
    const [,,p,q]=frame(t);
    assert.ok(Math.hypot(p.x-q.x,p.z-q.z)>3);
    if (t===5000) assert.ok(p.z < -3 && q.z > 3);
  }
});

test('两边都不安全时减速停下，不强穿玩家、危险区或移动静止队友',()=>{
  const {frame}=crowd({third:()=>({x:15,z:0}),unsafe:(id,p)=>Math.abs(p.z)>.2});
  for (let t=3200;t<=5100;t+=40) {
    const [,,p,q]=frame(t);
    assert.ok(p.x < -3);
    assert.equal(p.z,0);
    assert.equal(q.x,15);
  }
});

test('归位途中经过站定队友时延后回切，安全后回到实录',()=>{
  const {frame}=crowd({third:()=>({x:3.6,z:-2})});
  for (let t=3200;t<=6800;t+=40) {
    const [,,p,q]=frame(t);
    assert.ok(Math.hypot(p.x-q.x,p.z-q.z)>=1);
    if (t===5000) assert.ok(p.z < -3);
    if (t===6800) assert.equal(p.z,0);
  }
});
