import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const file=new URL('../../../static/portal/raid3d/log-drills.js',import.meta.url);
const {planDrills,routeFor,createDrill}=await import('data:text/javascript;base64,'+readFileSync(file).toString('base64'));

function fight(specials,difficulty=5) {
  const actors=['tank','melee','ranged','healer','tank'].map((role,i)=>({id:i+1,role,family:'Player'}));
  actors.push({id:6,guid:'Creature-0-0-0-0-252959-6',is_boss:true});
  const points=Object.fromEntries(actors.map(a=>[a.id,[[0,0,-a.id*6],[60000,0,-a.id*6]]]));
  const data={difficulty,duration:60000,actors,points,track:{specials,scene:{x:0,y:0,primary:[252959]}}};
  const plan=planDrills(data,{cycles:[0,1,2],rows:[{s:0},{s:30},{s:45}]});
  return (id=1,free=false,start=0)=>{
    const actor=actors[id-1];
    return createDrill(plan,actor,{...routeFor(plan,actor)[0],free,start});
  };
}

test('同一轮冰刃，承伤和交接是两种分工，错过后暂停在失败时刻',()=>{
  const create=fight([{a:1000,b:27000,label:'冰刃乱舞',id:1}],4);
  const tank=create(),off=create(5);
  tank.advance(1300);off.advance(1300);
  assert.equal(tank.state.action,'减伤');
  assert.equal(off.state.action,'');
  tank.act();
  off.advance(5500);
  assert.equal(off.state.action,'嘲讽');
  off.advance(30000);
  assert.equal(off.state.result.status,'fail');
  assert.ok(off.state.time<7400);
  tank.advance(30000);
  assert.equal(tank.state.result.status,'success');
});

test('落球随当前走位，重试重新结算，静止叠球失败',()=>{
  const create=fight([{a:1000,b:5500,label:'刺骨寒霜',id:2,r:4}]);
  const sim=create(2);
  sim.advance(2600,{x:0,z:1});
  const ball=sim.state.objects.find(o=>o.type==='ball');
  assert.ok(ball.z>15);
  assert.ok(sim.frame([]).practiceCues.some(o=>o.style==='frost'&&o.at[1]===ball.z));
  const orb=()=>sim.frame([]).practiceCues.find(o=>o.style==='frost');
  const paused=orb();
  assert.deepEqual(orb(),paused);
  sim.advance(2750);
  assert.equal(orb().motionMs-paused.motionMs,150);
  assert.deepEqual(orb().at,paused.at);
  assert.equal(orb().b-orb().a,100);
  const retry=create(2);
  assert.equal(retry.me.hp,100);
  assert.deepEqual(retry.state.objects,[]);
  retry.advance(5600);
  assert.equal(retry.state.result.status,'fail');
});

test('练习与绘制使用同一批漩涡，击退作用于其他队员',()=>{
  const sim=fight([{a:100,b:5000,label:'激荡漩涡',at:[0,0],r:18,cast:1500},
    {a:5000,b:6000,label:'嘭！ · 全团击退'}])(1,true);
  sim.advance(1100);
  assert.equal(sim.state.whirls.length,5);
  assert.deepEqual(sim.frame([]).practiceCues.filter(c=>c.label==='激荡漩涡').map(c=>c.at),
    sim.state.whirls.map(p=>[p.x,p.z]));
  sim.advance(4950,{x:1,z:0});
  const peer=sim.roster[3],r=Math.hypot(peer.x,peer.z);
  sim.advance(5000);
  assert.ok(Math.hypot(peer.x,peer.z)>r+10);
});

test('自由走位也要接光，原日志增益不能代替接触',()=>{
  const create=fight([{a:1000,b:8500,label:'熄灭 · 接圣光'},{a:2000,b:8500,id:4,label:'圣光之拥'}]);
  const sim=create(4,true);
  sim.advance(9000);
  assert.equal(sim.state.result.status,'death');
  const retry=create(4);
  retry.advance(1050);
  const goal=retry.state.goal;
  const x=goal.x-retry.me.x,z=goal.z;
  const d=Math.hypot(x,z);
  retry.advance(1050+d*125,{x:x/d,z:z/d});
  retry.advance(9000);
  assert.equal(retry.state.result,null);
  assert.equal(retry.tasks[0].done,true);
});

test('英雄消一层，史诗逐门消三层，复稳摧毁邻近门',()=>{
  for(const difficulty of [4,5]){
    const portals=[6,10,20,32].map(x=>({a:1,b:28000,label:'虚无之门 · 落点',at:[x,0],style:'portal',r:2.7}));
    const sim=fight([...portals,{a:400,b:1600,label:'湮消',id:1}],difficulty)(1,false,200);
    sim.advance(450);
    assert.equal(sim.me.layers,difficulty===4?0:2);
    assert.equal(sim.state.objects.filter(o=>o.type==='portal').length,2);
    if(difficulty===5) sim.advance(2500,{x:1,z:0});
    assert.equal(sim.me.layers,0);
    assert.equal(sim.tasks[0].done,true);
  }
});

test('门需由实际点名者放下，未解除湮消会死亡',()=>{
  const sim=fight([{a:900,b:5900,label:'虚无之门 · 点名',id:3,r:5}])(3,true);
  sim.advance(6000,{x:0,z:1});
  assert.ok(sim.state.objects.some(o=>o.type==='portal'&&o.z>40));
  const lost=fight([{a:400,b:1600,label:'湮消',id:1}])(1,true);
  lost.advance(13000);
  assert.equal(lost.state.result.status,'death');
});

test('壁垒外持续掉血，漏拦碎片加速收缩',()=>{
  const sim=fight([{a:100,b:26000,label:'窒息黑暗',at:[0,0],r:32},
    {a:5000,b:8000,label:'蚀日碎片 · 拦截',id:2}])(2);
  sim.advance(3900,{x:0,z:1});
  sim.advance(7100,{x:0,z:-1});
  assert.ok(sim.me.hp<100);
  assert.ok(sim.state.wall.r<32*(1-.73*(sim.state.time-100)/25900));
});

test('连续阶段不能因单项通过提前结束，治疗需处理下一次吸收',()=>{
  const sim=fight([{a:200,b:4000,label:'深渊之雨'},{a:8000,b:9000,id:3,label:'深渊攫取'}])(4);
  sim.advance(400);sim.act();
  sim.advance(5200);
  assert.equal(sim.state.result,null);
  assert.equal(sim.tasks[0].done,true);
  sim.advance(8300);
  assert.equal(sim.state.action,'解除吸收');
  sim.act();sim.advance(30000);
  assert.equal(sim.state.result.status,'success');
});

test('练习里的鱼人模型与拦截判定同位，转火完成立即撤下',()=>{
  const sim=fight([{a:100,b:10500,label:'诱人水泡',at:[0,0]}])(3);
  for (const t of [200,1300]) {
    sim.advance(t);
    const target=sim.state.objects.find(o=>o.type==='add');
    const cue=sim.frame([]).practiceCues.find(c=>c.npc===253032);
    assert.deepEqual(cue.at,[target.x,target.z]);
    assert.equal(cue.r,target.r);
  }
  sim.act();
  assert.equal(sim.frame([]).practiceCues.some(c=>c.npc===253032),false);
});
