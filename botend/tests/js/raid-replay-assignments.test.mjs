import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const modules = new URL('../../../static/portal/raid3d/',import.meta.url);
const mechanics = await readFile(new URL('mechanics.js',modules));
const uri = 'data:text/javascript;base64,'+mechanics.toString('base64');
const {createLandings} = await import(uri);
const carrier = await readFile(new URL('egg-contact.js',modules));
const {createEggCarry} = await import('data:text/javascript;base64,'+carrier.toString('base64'));
const source = Buffer.from((await readFile(new URL('assignments.js',modules),'utf8'))
  .replace(/\.\/mechanics\.js\?v=\w+/,uri));
const {buildAssignments, buildPhaseRoutes, createGuide, createPractice} = await import('data:text/javascript;base64,' + source.toString('base64'));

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
  assert.equal(egg.items.filter(it=>it.volatile).length,39);
  assert.ok(egg.items.every(it=>it.big !== true || !it.volatile));
  assert.ok(!groups({key:78,marks:[[104,5072,1295360,2]]},'heroic')[0].items[0].volatile);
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
  const list = groups({key:50,tox:[{initial:{1:3,2:1,3:null},tags:{1:[1000,2000],2:[1001,2000],3:[1001,2400]},
    events:[[2000,1,2,4,3,1],[2400,3,0,0]]}]});
  assert.deepEqual(list[0].items.map(it => [it.actor,it.partner,it.at,it.end]),[[1,2,1001,2000],[2,1,1001,2000]]);
});

test('接蛋看练习者的站位与破盾时间，错过可重练，背到参考终点后结束', () => {
  const G = {hero:{x:0,z:0}};
  const Vector3 = class {
    set() { return this; }
    project() { this.z = 2; }
  };
  const item = {id:'egg-1-4000',actor:1,start:0,at:4000,end:12000,crack:3950,pickup:{x:0,z:0},egg:true,hint:'避开队友'};
  const engine = {G,Vector3,D:{tracks:[[],[1]]},pose:() => ({x:9,z:0})};
  G.mode='walk';
  G.selected=1;
  const guide = createGuide(item,engine), carry = createEggCarry([item],engine);
  function move(t,x) {
    G.time=t;
    G.hero.x=x;
    carry.step(t);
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

function phaseFight() {
  const e=setup();
  Object.assign(e.D,{duration:30000,casts:[],phases:[[0,'开战'],[15000,'转场']]});
  e.G.keys=new Set();
  const boss={cycles:[0,2],rows:[
    {phase:'接怪',s:0,e:5,a:0,b:3,acts:['进入正面']},
    {phase:'接怪',s:10,e:15,a:3,b:8,skip:5,acts:[],tip:'小心脚下'},
    {phase:'转场',s:15,e:30,a:8,b:14,acts:[],tip:'跟随团队'},
  ]};
  return {boss,e};
}

test('阶段从原战斗时钟取边界，保留开场点名、跨阶段结算和同一人的破盾接蛋',()=>{
  const {e,boss}=phaseFight();
  const item={actor:1,start:0,end:1900,at:100,id:'opening',type:'egg',egg:true};
  const shell={...item,egg:false,id:'one',type:'shield',at:4000,end:9000};
  const groups=[{label:'分工',items:[
    item,shell,{...shell,id:'mine',at:4200,handoff:'carry'},
    {...item,id:'carry',at:12000,start:8000,end:17000},
    {...item,id:'next',at:15000,start:11000,end:19000,actor:2},
  ]}];
  e.D.tracks[1][0][0]=850;
  const [a,b]=buildPhaseRoutes(boss,groups,e,[1,2]);
  assert.equal(a.routes[0].start,0);
  assert.equal(a.routes[0].end,17000);
  assert.deepEqual(a.routes[0].steps.map(i=>i.id),['opening','mine','carry']);
  assert.deepEqual(b.routes[0].steps.map(i=>i.id),['next']);
  assert.equal(b.routes[0].start,11000);
  assert.equal(b.routes[1].steps.length,0);
  assert.equal(groups[0].items.length,5);
});

test('阶段内连续两次换嘲，第一次成功不跳转，第二次必须独立处理，未到转场不通关',()=>{
  const {e,boss}=phaseFight();
  const item={actor:1,start:0,end:5200,at:3400,id:'first',type:'taunt',name:'首领'};
  const groups=[{label:'换嘲',items:[item,{...item,id:'second',start:7000,at:11000,end:12800}]}];
  const route=buildPhaseRoutes(boss,groups,e,[1])[0].routes[0];
  for (const complete of [false,true]) {
    const run=createPractice(route,groups,e);
    const at=t=>{e.G.time=t;run.prepare(t);run.draw({});};
    at(3400);
    run.act();
    at(5200);
    assert.equal(run.completed,1);
    assert.equal(run.result,undefined);
    at(11000);
    assert.equal(run.ready,true);
    if (complete) run.act();
    at(12800);
    if (!complete) {
      assert.equal(run.result.status,'failure');
      assert.match(run.result.reason,/未及时换嘲/);
      continue;
    }
    assert.equal(run.completed,2);
    assert.equal(run.result,undefined);
    at(15000);
    assert.equal(run.result.status,'success');
  }
});

test('无人点名仍练转场走位，危险和移动时禁止快进，阶段结尾才结算',()=>{
  const {e,boss}=phaseFight();
  const route=buildPhaseRoutes(boss,[],e,[1])[1].routes[0];
  const run=createPractice(route,[],e,undefined,[{start:26000,end:27000}]);
  const at=t=>{e.G.time=t;run.prepare(t);run.draw({});return run.rate;};
  assert.equal(at(15500),1);
  assert.equal(at(20100),1.6);
  e.G.keys.add('KeyW');
  assert.equal(at(20500),1);
  e.G.keys.clear();
  assert.equal(at(23000),1);
  assert.equal(run.result,undefined);
  at(30000);
  assert.equal(run.result.status,'success');
});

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

function training(key,opts={},level='mythic') {
  const e=setup(1);
  e.D={...e.D,key,duration:60000,casts:[],marks:[],impact:[],adds:[],moving:[],...opts};
  const tracks={battle:e.D,level};
  const landings=createLandings(tracks,e);
  const list=()=>buildAssignments(tracks,e).flatMap(g=>g.items);
  function start(type) {
    landings.reset();
    const guide=createGuide(list().find(i=>i.type===type),e);
    return {guide,frame(t,x,z=0){
      Object.assign(e.G.hero,{x,z});
      e.G.time=t;
      landings.update(t);
      guide.draw({});
      return guide.result?.status;
    }};
  }
  return {e,tracks,start,list,landings};
}

test('盘魂者仅在入井时检查井心，不把原玩家的出发位置当入口',()=>{
  const {start}=training(41,{depth:[[5000,8000,18000,1]]});
  assert.equal(start('well').frame(8000,6),'failure');
  assert.equal(start('well').frame(8000,5.9),'success');
});

test('哨兵只接受真实互补的四红四绿，撞错、未知和重练分别处理',()=>{
  const {e,start,list}=training(50,{tox:[{initial:{1:1,2:3,3:1},
    tags:{1:[4000,7000],2:[4000,7000],3:[4000,8000]},events:[[7000,1,2,4,1,3]]}]});
  e.ids.push(3);
  e.D.tracks.push([{x:-8,z:0,hp:80}]);
  const {guide,frame}=start('pair');
  assert.equal(guide.action,'');
  assert.equal(frame(4000,-2),undefined);
  assert.equal(frame(5000,-8),'failure');
  assert.match(guide.result.reason,/误撞/);
  guide.reset();
  assert.equal(frame(5200,3),'success');
  e.D.tox[0].initial[2]=null;
  assert.equal(list().length,0);
});

test('瓦什尼克的泡沫在结算帧之间插值，命中十字喷射失败，重练不继承落点',()=>{
  const {e,start}=training(59,{marks:[[4000,8000,1281913,1]]});
  const {guide,frame}=start('foam');
  frame(7900,10);
  assert.equal(frame(8100,14),undefined);
  assert.deepEqual(e.G.landings.get('1281913-1-8000'),{x:12,z:0});
  guide.onHit({name:'瘟疫泡沫'});
  assert.equal(guide.result.status,'failure');
  const retry=start('foam');
  assert.equal(e.G.landings.size,0);
  retry.frame(8000,12);
  assert.equal(retry.frame(10800,18,6),'success');
});

test('旋壳引导后继续躲三条弹道，异色地面须等生成再接触',()=>{
  const {start,tracks}=training(64,{casts:[[5000,8000,1296062,1,0,'']]});
  const spin=start('spin');
  assert.equal(spin.frame(8000,0),undefined);
  assert.equal(spin.frame(10680,0),'failure');
  tracks.extra={fx:[[5000,8000,1,1,'菱',1,null,null,1295928],
    [5300,8000,-1,2,'区',5,[10,0],null,1297648]]};
  const f=start('frostfire');
  assert.equal(f.frame(5200,10),undefined);
  assert.equal(f.frame(5300,10),'success');
});

test('斯索拉克的劫掠安排坦克，毁伤按实际扇面分摊',()=>{
  const {e,list,start}=training(69,{casts:[[4000,6000,1277002,2,0,''],[7000,9000,1277027,2,0,'']]});
  e.kind=id=>id===2?0:1;
  assert.deepEqual(list().map(i=>[i.type,i.actor]),[['ravage',2],['maul',1]]);
  assert.equal(start('maul').frame(9000,10),'failure');
  assert.equal(start('maul').frame(9000,1),'failure');
  for (let i=3;i<=6;i++) {
    e.ids.push(i);
    e.D.tracks[i]=[{x:2,z:0,hp:100}];
  }
  assert.equal(start('maul').frame(9000,1),'success');
  e.D.tracks[6][0].stale=true;
  assert.equal(start('maul').frame(9000,1),'failure');
});

test('换嘲与接刀从任一入口都要处理两件事，漏接会失败，重试不沿用上次的嘲讽',()=>{
  const e=setup();
  const swap={type:'taunt',name:'首领',actor:1,id:'taunt-1',at:4500,start:500,end:6300};
  const blade={type:'ravage',name:'劫掠',actor:1,id:'ravage-1',start:1000,at:5000,end:8000,
    contains:p=>p.x>=4,goal:{x:5,z:0},hint:'接刀'};
  const tasks=[{items:[swap,blade,{...blade,id:'next',at:10000,end:12500},{...blade,id:'other',actor:2}]}];
  let session;
  const at=(t,x)=>{
    e.G.time=t;
    e.G.hero.x=x;
    session.prepare(t);
    session.draw({});
    return session.result?.status;
  };
  for (const entry of [swap,blade]) {
    session=createPractice(entry,tasks,e);
    at(4500,0);
    assert.equal(session.ready,true);
    session.act();
    assert.equal(at(6300,0),undefined);
    assert.ok(session.extra || entry===blade);
    assert.equal(at(8000,0),'failure');
    session=createPractice(entry,tasks,e);
    at(4500,0);
    assert.equal(at(5500,0),'failure');
    session=createPractice(entry,tasks,e);
    at(4500,0);
    session.act();
    at(6300,0);
    assert.equal(at(8000,5),'success');
    assert.match(session.result.reason,/同时完成 1 项/);
  }
});

test('自由走位只接管本人仍有效的点名，按落点时刻结算并给出重试起点',()=>{
  const {e,tracks}=training(78,{marks:[[5000,7000,1312967,1],[4000,6000,1312967,2]]});
  const tasks=buildAssignments(tracks,e);
  function play(begin) {
    const guide=createPractice(null,tasks,e,begin);
    for (const [t,x] of [[begin,12],[6000,3],[7000,3]]) {
      e.G.hero.x=x;
      e.G.time=t;
      guide.prepare(t);
      guide.draw({});
      if (t<7000) assert.equal(guide.result,undefined);
    }
    return guide.result;
  }
  assert.deepEqual([play(3000).name,play(3000).start],['易爆清除',1000]);
  assert.equal(play(7000),undefined);
});

test('接球先按帧间轨迹拾取，撞到异色球不能再按正常交球通过',()=>{
  const {e,tracks,list}=training(77);
  tracks.双球={balls:[[3500,5000,1,6,0,'拾取']],carry:[[5000,10000,1,1]],cleaves:[]};
  const item=list().find(it=>it.ball);
  const guide=createPractice(item,[{items:[item]}],e);
  for (const [t,x] of [[4800,0],[5200,12]]) {
    e.G.hero.x=x;
    e.G.time=t;
    guide.prepare(t);
    guide.draw({});
  }
  assert.ok(e.G.practice.pickedAt>4800 && e.G.practice.pickedAt<5000);
  guide.onHit({orb:item.ball});
  guide.draw({});
  assert.equal(guide.result.status,'failure');
  assert.match(guide.result.reason,/紫球/);
});

test('不稳定的瘴气按存活人数结算，不能用原玩家的旧位置凑人数',()=>{
  const {e,start}=training(50,{marks:[[5000,9000,1288260,1]]});
  e.ids.push(3,4);
  e.D.tracks.push([{x:3,z:0,hp:50}],[{x:2,z:0,hp:0}]);
  assert.equal(start('share').frame(9000,0),'failure');
  e.D.tracks[4][0].hp=90;
  const good=start('share');
  assert.equal(good.frame(9000,0),undefined);
  assert.equal(good.frame(11000,9),'success');
  assert.equal(start('share').frame(9000,12),'failure');
});

test('易爆清除释放后仍要检查浪道扫过的队友，不能在离队时直接通过',()=>{
  const {e,tracks}=training(78,{marks:[[5000,9000,1312967,1]]});
  const wave={actor:1,m:9000,p:{x:15,z:0},a:0,speed:12,end:13000,touches:(p,t)=>p.x===3 && t>=10100 && t<10200};
  const item=buildAssignments(tracks,e,[wave])[0].items[0];
  const guide=createGuide(item,e);
  e.G.hero.x=15;
  e.G.time=9000;
  guide.draw({});
  assert.equal(guide.result,null);
  e.G.time=13000;
  guide.draw({});
  assert.match(guide.result.reason,/扫到 2 号/);
});

test('破盾者随后负责搬蛋时，破盾不结算，碰蛋交接和盘卷分摊共用同一个玩家',()=>{
  const {e,tracks}=training(78,{marks:[[8200,14500,1300312,1]],tele:[[10500,14501,0,0,1299010]]});
  const egg=buildAssignments(tracks,e)[0].items[0];
  Object.assign(egg,{crack:8100,pickup:{x:12,z:0}});
  const shield={id:'shield',name:'剧毒之壳',actor:1,type:'shield',pickup:egg.pickup,
    start:0,at:1000,end:8100,handoff:egg.id};
  const session=createPractice(shield,[{items:[shield,egg]}],e);
  const carry=createEggCarry([egg],e);
  e.G.mode='walk';
  function frame(t,x) {
    Object.assign(e.G.hero,{x});
    e.G.time=t;
    session.prepare(t);
    carry.step(t);
    session.draw({});
  }
  frame(1100,12);
  session.act();
  for (const t of [1200,2200]) {
    e.G.strike={key:shield.id,serial:t,time:t};
    frame(t,12);
  }
  assert.equal(session.result,undefined);
  assert.equal(e.G.practice.focus,null);
  frame(8080,12);
  assert.equal(e.G.practice.carried,false);
  frame(8140,12);
  assert.equal(e.G.practice.carried,true);
  frame(13500,5);
  assert.match(session.extra,/带蛋进圈/);
  frame(14520,5);
  assert.equal(session.result.status,'success');
  assert.match(session.result.reason,/实录队友不足/);
});

test('双子盛宴检查整组圆心，脓液落地后须撤离',()=>{
  const {list,start}=training(71,{marks:[[5000,9000,1290814,1]],impact:[[13000,31,1,1290662],[13010,31,2,1290662]]});
  const feast=list().filter(i=>i.type==='feast');
  assert.deepEqual(feast.map(i=>[i.goal.x,i.radius,i.at]),[[1.5,14,13000],[1.5,14,13000]]);
  assert.equal(start('feast').frame(13000,15.6),'failure');
  const pool=start('pool');
  assert.equal(pool.frame(9000,12),undefined);
  assert.equal(pool.frame(11000,18),'success');
});

test('盘卷祭坛英雄分散，史诗双弹同盾，紫球接触才可带走',()=>{
  const marks=[[5000,10000,1310881,1],[5000,10000,1310881,2]];
  const heroic=training(77,{marks},'heroic');
  assert.equal(heroic.start('bomb').frame(10000,0),'failure');
  assert.equal(heroic.start('bomb').frame(10000,23),'success');
  const mythic=training(77,{marks});
  assert.equal(mythic.list().length,0);
  mythic.e.D.casts=[[3000,11000,1286399,-1,32,'']];
  mythic.e.D.adds=[[],[[2000],[12000]]];
  Object.assign(mythic.e.D.adds[1][0],{x:0,z:0});
  assert.equal(mythic.start('bomb').frame(10000,0),'success');
  assert.equal(mythic.start('bomb').frame(10000,23),'failure');
  mythic.tracks.双球={balls:[[3500,5000,1,8,0,'拾取']],carry:[[5000,10000,1,1]],cleaves:[]};
  assert.equal(mythic.start('orb').frame(5400,0),'failure');
  const orb=mythic.start('orb');
  assert.equal(orb.frame(5000,8),undefined);
  assert.ok(mythic.e.G.practice.picked);
  orb.frame(10000,0);
  assert.equal(orb.frame(11300,4),'success');
});
