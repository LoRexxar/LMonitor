import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const source = await readFile(new URL('../../../static/portal/raid3d/assignments.js', import.meta.url));
const {buildAssignments, createGuide} = await import('data:text/javascript;base64,' + source.toString('base64'));

function groups(battle, level='mythic') {
  const d = {duration:60000, tracks:[[],[1],[2],[3]], marks:[], casts:[], ...battle};
  return buildAssignments({level, battle:d}, {ids:d.tracks.map((_,i) => i).slice(1)});
}

test('史诗小蛋只绑定同一场轨迹，和实录大蛋一起列出，英雄不混入', () => {
  const battle = {key:78, duration:596358, tracks:Array.from({length:20}, () => [1]),
    marks:[[247086,265311,1300312,12],[250633,265421,1300312,2],
      [256827,275175,1300312,7],[261703,275983,1300312,13]]};
  const [egg] = groups(battle);
  assert.equal(egg.items.length,43);
  const item = egg.items[0];
  assert.deepEqual([item.actor,item.start,item.crack,item.at,item.end],[5,17468,21432,21468,40298]);
  assert.equal(groups(battle,'heroic')[0].items.length,4);
  assert.equal(groups({...battle,duration:596359})[0].items.length,4);
  assert.equal(groups({...battle,marks:[]}).length,0);
  assert.equal(groups({key:78,marks:[[104,5072,1295360,2]]},'heroic')[0].items[0].start,0);
});

test('排除非玩家和中止施法，重复记录只列一次，分开不同时刻的同一人', () => {
  const list = groups({marks:[[9000,10000,1296025,1],[3000,4000,1296025,1],[3000,4000,1296025,1],
    [10,20,1296025,0],[10,20,1296025,31]], casts:[[100,200,1296062,2,0,'中止'],[300,500,1296062,3,0,'']]});
  assert.deepEqual(list.map(g => [g.label,g.items.map(it => [it.at,it.actor])]),
    [['引导新星',[[3000,1],[9000,1]]],['引导旋壳',[[300,3]]]]);
});

test('对球提供成功消除的双方，不以未知层数补造队员', () => {
  const list = groups({key:50,tox:[{tags:{1:[1000],2:[1001]},
    events:[[1300,1,3,5],[2000,1,2,4],[2400,3,0,0]]}]});
  assert.deepEqual(list[0].items.map(it => [it.actor,it.partner,it.at,it.end]),[[1,2,1000,2000],[2,1,1001,2000]]);
});

test('接蛋看练习者的站位与破盾时间，错过可重练，背到参考终点后结束', () => {
  const G = {hero:{x:0,z:0}};
  const Vector3 = class {
    set() { return this; }
    project() { this.z = 2; }
  };
  const item = {actor:1,start:0,at:4000,end:12000,crack:3950,pickup:{x:0,z:0},egg:true,hint:'避开队友'};
  const guide = createGuide(item,{G,Vector3,D:{tracks:[[],[1]]},pose:() => ({x:9,z:0})});
  function move(t,x) {
    G.time=t;
    G.hero.x=x;
    return guide.draw({});
  }
  assert.match(move(3600,0),/等破盾/);
  assert.match(move(4200,9),/触碰/);
  assert.match(move(5800,9),/错过/);
  assert.ok(guide.finished);
  guide.reset();
  assert.equal(guide.finished,false);
  assert.equal(guide.action,'');
  assert.match(move(3900,0),/等破盾/);
  guide.act();
  assert.ok(!G.practice.carried);
  assert.match(move(3950,0),/已背蛋/);
  assert.equal(guide.action,'');
  assert.ok(G.practice.carried);
  assert.match(move(7900,4),/前往终点/);
  assert.match(move(9900,7),/保持位置/);
  guide.act();
  assert.equal(guide.finished,false);
  assert.match(move(12000,9),/到达参考终点/);
  guide.reset();
  move(4200,2);
  guide.act();
  assert.ok(!G.practice.carried);
  move(4550,-2);
  assert.ok(G.practice.carried);
  assert.match(move(12000,1),/未到达/);
  assert.ok(guide.finished);
});


const mod = await readFile(new URL('../../../static/portal/raid3d/combat.js', import.meta.url));
const {createCombat} = await import('data:text/javascript;base64,' + mod.toString('base64'));

function setup(role=0) {
  const hero={x:0,z:0,yaw:0,speed:0,hp:100};
  const poses=[{x:4,z:0,hp:100},hero,{x:3,z:0,hp:85}];
  return {D:{tracks:poses.map(p=>[{...p}]),boss:0}, G:{hero,selected:1,time:0},kind:()=>role,
    ids:[1,2],poses,pose:rows=>rows[0],Vector3:class {
      set() { return this; }
      project() { this.z=2; }
    }};
}

test('按承伤记录生成换嘲训练，漏嘲、出圈均会团灭，重练后按每次撕咬检查', () => {
  const e=setup();
  Object.assign(e.D,{duration:15000,casts:[[4200,9100,1298367,-1,0,'']],impact:[[9300,0,1,1298369],[9700,0,1,1298369]]});
  const [group]=buildAssignments({battle:e.D},e);
  const guide=createGuide(group.items[0],e);
  const frame=t=>{ e.G.time=t; guide.draw({}); };
  frame(1000);
  guide.act();
  frame(9300);
  assert.equal(guide.result.status,'wipe');
  frame(10000);
  assert.match(guide.result.reason,/换嘲/);
  guide.reset();
  frame(5000);
  guide.act();
  frame(9450);
  assert.equal(guide.result,null);
  e.G.hero.x=5;
  frame(9700);
  assert.match(guide.result.reason,/第 2 次/);
  assert.equal(guide.result.status,'wipe');
  guide.reset();
  e.G.hero.x=0;
  frame(5000);
  guide.act();
  frame(9800);
  assert.equal(guide.result.status,'success');
});

test('转火和治疗只认选定目标的实际命中，出射程与重复渲染不计数', () => {
  for (const role of [1,2,3]) {
    const e=setup(role), {G,poses}=e;
    const combat=createCombat({events:{casts:[]}},e);
    const item={actor:1,at:1000,end:7000,start:0,id:'practice',hint:'',...(role===3 ?
      {type:'guard',tank:2} : {type:'shield',pickup:{x:6,z:0}})};
    const guide=createGuide(item,e);
    function frame(t) {
      G.time=t;
      combat.draw({},poses,true);
      G.drive(poses);
      guide.draw({});
    }
    frame(0);
    frame(600);
    assert.ok(G.hero.attack);
    assert.equal(G.strike.heal,role===3);
    frame(1100);
    guide.act();
    G.hero.x=50;
    frame(1500);
    assert.equal(G.hero.attack,null);
    G.hero.x=0;
    frame(2000);
    frame(2600);
    frame(2600);
    assert.equal(G.strike.key,item.id);
    assert.equal(guide.result,null);
    frame(3700);
    frame(4300);
    assert.equal(guide.result.status,'success');
    combat.reset();
    guide.reset();
    frame(7001);
    assert.equal(guide.result.status,'failure');
  }
});

test('踩点按结算站位自动判定，提前离开会失败', () => {
  const e=setup(), guide=createGuide({type:'drop',actor:1,at:4000,end:5100,start:0,impact:true,hint:'踩水滴'},e);
  const frame=t=>{ e.G.time=t; guide.draw({}); };
  e.G.hero.z=6;
  frame(4400);
  assert.equal(guide.result.status,'failure');
  e.G.hero.z=0;
  guide.reset();
  frame(3000);
  guide.act();
  assert.equal(guide.result,null);
  e.G.hero.z=5;
  frame(4010);
  assert.equal(guide.result.status,'failure');
  guide.reset();
  e.G.hero.z=0;
  frame(3100);
  assert.equal(guide.action,'');
  frame(4010);
  assert.equal(guide.result.status,'success');
});

test('躲浪按录像起点选人，排除施法者和缺口内的队员，安全等到整波结算', () => {
  const e=setup(1);
  Object.assign(e.D,{key:78,duration:16000,casts:[],marks:[]});
  e.D.tracks[1][0]={x:0,z:7,hp:100};
  e.D.tracks[2][0]={x:9,z:7,hp:100};
  const w={m:4000,start:1000,p:{x:0,z:0},speed:7,end:11000,a:0,source:'侧浪',
    touches:(p,t)=>Math.abs(p.x)<1 && Math.abs((t-4000)*.007-p.z)<.5};
  const select=waves=>buildAssignments({battle:e.D},e,waves);
  assert.deepEqual(select([{...w,actor:1}]),[]);
  const [group]=select([w,w]);
  assert.equal(group.items.length,1);
  const item=group.items[0];
  assert.deepEqual([item.actor,item.start,item.at,item.end],[1,1000,4000,6500]);
  const guide=createGuide(item,e);
  e.G.time=5000;
  guide.draw({});
  assert.equal(guide.action,'');
  assert.equal(guide.result,null);
  e.G.time=6500;
  guide.draw({});
  assert.equal(guide.result.status,'success');
});
