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
