import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const src=readFileSync(new URL('../../../static/portal/raid3d/mechanics.js',import.meta.url));
const {addEncounters,encounterStep}=await import('data:text/javascript;base64,'+src.toString('base64'));
const ui={goal:{x:0,z:0},marker(){},time:String,success:s=>'成功 '+s,miss:s=>'失败 '+s};
const pos=(x,hp=100,stale=false)=>({x,z:0,hp,stale});
function run(task,others) {
  const tracks=[null,[()=>pos(0)],...others.map(fn=>[fn])];
  const engine={D:{tracks},ids:tracks.slice(1).map((_,i)=>i+1),G:{hero:{}},pose:([fn],t)=>fn(t)};
  const item={actor:1,start:0,at:100,end:300,...task}, state={};
  return (time,x,z=0)=>{
    Object.assign(engine.G.hero,{x,z});
    engine.G.time=time;
    return encounterStep(item,engine,state,ui);
  };
}

test('球色在前次合并后才确认，双方提前移除取早；实录合并不替练习者结算',()=>{
  const wave={initial:{1:null,2:1,3:null},tags:{1:[100,299],2:[115,300],3:[100,200]},
    events:[[200,1,3,3],[300,1,2,4]]};
  const tasks=[];
  addEncounters({battle:{key:50,tox:[wave],casts:[]}}, {ids:[1,2,3]},[],
    ([type],actor,at,end,extra)=>tasks.push({type,actor,at,end,...extra}));
  assert.deepEqual(tasks.map(i=>[i.actor,i.at,i.end]),[[1,200,299],[2,200,299]]);
  const step=run(tasks[0],[()=>pos(0)]);
  step(150,0);
  assert.match(step(350,30),/^失败/);
});

test('低帧按入圈先后裁决，重练不继承前次移动，死亡或断轨的错误球不参与',()=>{
  const item={type:'pair',partner:2,wave:{initial:{1:1,2:3,3:1},
    tags:{1:[100,300],2:[100,300],3:[100,300]},events:[[300,1,2,4]]}};
  const step=run(item,[()=>pos(5),()=>pos(-5)]);
  step(100,-15);
  assert.match(step(310,15),/误撞 3/);
  step(80,15);
  assert.match(step(310,-15),/^成功/);
  for (const p of [pos(-5,0),pos(-5,100,true)]) {
    const pass=run(item,[()=>pos(5),()=>p]);
    pass(100,-15);
    assert.match(pass(310,15),/^成功/);
  }
});

test('消毒先撞无圈活人失败，初始重叠须分开重入，死者不触发',()=>{
  const task={type:'neutralize',others:[[100,300,1296880,2]]};
  const step=run(task,[()=>pos(9),()=>pos(0)]);
  step(80,-10);
  assert.match(step(300,10),/误撞无圈/);
  const retry=run(task,[()=>pos(9),()=>pos(0)]);
  assert.doesNotMatch(retry(100,0),/^失败/);
  assert.doesNotMatch(retry(150,-5),/^失败/);
  assert.match(retry(250,2),/误撞无圈/);
  const dead=run(task,[()=>pos(9),()=>pos(0,0)]);
  dead(80,-10);
  assert.match(dead(300,10),/^成功/);
});

test('消毒按碰撞当时判圈，队友刚失圈只检查本人圈内',()=>{
  const task={type:'neutralize',others:[[100,180,1296880,2]]};
  const step=run(task,[()=>pos(0)]);
  step(100,-12);
  assert.match(step(310,0),/误撞无圈/);
  const early=run(task,[()=>pos(0)]);
  early(100,-6);
  assert.match(early(310,12),/^成功/);
});

test('异色地板只在窗口内生效，擦边后离开仍成功，到期才入圈不算',()=>{
  const task={type:'frostfire',options:[{s:150,e:200,x:0,z:0,radius:5}]};
  const step=run(task,[]);
  step(50,-12,5);
  assert.match(step(310,14,5),/^成功/);
  const late=run(task,[]);
  late(100,-10);
  assert.match(late(300,0),/^失败/);
});

test('短暂共同腾空时移动队友穿过有效，未同时腾空、死亡或断轨无效',()=>{
  const task={type:'wind',flight:180,mate:2,others:[[0,0,0,2,170,190]]};
  for (const [mate,expected] of [[t=>pos(t-185),/^成功/],[t=>pos(t-175),/^失败/],
    [()=>pos(0,0),/^失败/],[()=>pos(0,100,true),/^失败/]]) {
    const step=run(task,[mate]);
    step(150,0);
    assert.match(step(320,0),expected);
  }
});
