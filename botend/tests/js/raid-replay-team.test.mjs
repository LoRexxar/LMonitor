import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const root=new URL('../../../static/portal/raid3d/',import.meta.url);
const urls={};
for (const name of ['mechanics','egg-contact','assignments','hazards','team']) {
  const body=(await readFile(new URL(name+'.js',root),'utf8'))
    .replace(/\.\/([\w-]+)\.js\?v=\w+/g,(_,key)=>urls[key]);
  urls[name]='data:text/javascript;base64,'+Buffer.from(body).toString('base64');
}
const {createTeam}=await import(urls.team);
const {createHazards}=await import(urls.hazards);
const {createLandings,soakCount}=await import(urls.mechanics);

const spot=(x,z)=>({x,z,hp:100});
function fight(items=[],changes={},extras={}) {
  const D={key:78,duration:10000,tracks:[spot(0,0),spot(20,20),spot(-6,8),spot(6,8),spot(0,22)].map(p=>[p]),
    marks:[],casts:[],impact:[],boss:0,...changes};
  const G={mode:'walk',selected:1,hero:spot(20,20)};
  const ids=[1,2,3,4], recorded=rows=>({...rows[0]});
  let team, live;
  const pose=(rows,t)=>{
    const id=D.tracks.indexOf(rows);
    return team?.sample(id,t) || (t===G.time && live?.[id]) || recorded(rows);
  };
  const engine={D,G,ids,pose,kind:id=>id===2?0:1,...extras};
  const tracks={battle:D,level:'mythic',events:{}};
  const landings=createLandings(tracks,engine), hazards=createHazards(tracks,engine);
  team=G.team=createTeam(engine,[{items}],hazards,landings,recorded);
  const step=(t,override={})=>{
    G.time=t;
    live=Object.assign(D.tracks.map(recorded),override);
    live[1]=G.hero;
    team.step(live,t,null);
    return live;
  };
  return {team,hazards,engine,G,step,landings};
}
const task=(type,actor,extra={})=>({type,id:type+'-'+actor,name:'训练',at:100,start:0,end:850,actor,...extra});
const egg=actor=>task('egg',actor,{egg:true,volatile:true,end:2000});
test('两个携卵队友跨帧相撞，两枚蛋均失效，未撞到的玩家继续，重练清除失败',()=>{
  const eggs=[egg(2),egg(3)];
  const {team,step}=fight(eggs);
  step(0);step(100);
  assert.ok(eggs.every(team.hasEgg));
  step(220,{2:spot(5,8),3:spot(-5,8)});
  assert.ok(eggs.every(i=>!team.hasEgg(i)));
  assert.equal(team.results.size,2);
  assert.match(team.results.get('egg-3').reason,/剧毒喷溅/);
  assert.equal(team.failure,null);
  team.reset();step(0);step(100);
  assert.ok(eggs.every(team.hasEgg));
  assert.equal(team.results.size,0);
});

test('队友使用独立的周期伤害、治疗、死亡与接管者不同的目标判定',()=>{
  const {team,step,hazards,G}=fight([],{
    marks:[[0,100,1290814,2]],casts:[[0,1800,1284458,2,0,'']],book:{1290814:['脓液'],1284458:['点名']}
  });
  step(0);
  assert.ok(!team.unsafe(2,spot(-6,8),50));
  assert.ok(team.unsafe(3,spot(-6,8),50));
  const a=step(101,{3:spot(-6,8)});
  assert.equal(a[2].hp,88);
  assert.equal(a[3].hp,88);
  assert.equal(a[4].hp,100);
  assert.equal(hazards.hp,100);
  team.heal(2,10);
  const b=step(120,{3:spot(-6,8)});
  assert.equal(b[2].hp,98);
  assert.equal(b[3].hp,88);
  assert.equal(G.selected,1);
  const c=step(1800);
  assert.ok(c[2].hp<88);
});

test('浪头命中后队友倒在命中位置，不再计入分摊，也不能被治疗复活',()=>{
  const wave={m:100,end:200,speed:12,p:spot(0,0),a:0,width:3,touches:p=>p.x<0};
  const {team,step,engine}=fight([],{}, {waves:[wave]});
  step(50);
  assert.equal(step(300)[2].hp,0);
  assert.equal(team.alive(2),false);
  team.heal(2,90);
  const p=step(500,{2:spot(9,9)})[2];
  assert.equal(p.hp,0); assert.equal(p.x,-6);
  assert.equal(soakCount(engine,{actor:1},500,()=>true),2);
  assert.match(team.text,/阵亡/);
  team.reset();assert.equal(team.alive(2),true);
});
test('存活坦克按每口撕咬结算，离开圈才触发全团失败',()=>{
  const {team,step}=fight([task('wrath',2,{ticks:[200,400]})]);
  step(0);step(100);step(200);
  assert.equal(team.failure,null);
  step(400,{2:spot(1,8)});
  assert.equal(team.failure.status,'wipe');
  assert.match(team.failure.reason,/2 号.*第 2 次/);
  team.reset();step(0);step(100);step(200);step(400);
  assert.equal(team.results.get('wrath-2').status,'success');
});
test('侧移的队员按实际落点留池，暂停不重复扣血，观战不留状态',()=>{
  const {team,G,step,landings}=fight([],{marks:[[0,100,1290814,2]],book:{1290814:['脓液']}});
  step(0);const ps=step(100,{2:spot(12,8),3:spot(12,8)});
  assert.equal(G.landings.get('1290814-2-100').x,12);
  assert.equal(team.unsafe(4,spot(-6,8),120),false);
  assert.equal(team.unsafe(4,spot(12,8),120),true);
  assert.equal(step(100)[3].hp,ps[3].hp);
  G.mode='log';team.reset();landings.reset();
  assert.equal(step(200)[3].hp,100);assert.equal(G.landings.size,0);
});

test('对球只消耗一组互补颜色，第三名不能重复使用已经消除的队友',()=>{
  const wave={initial:{2:1,3:3,4:1},tags:{2:[100,850],3:[100,850],4:[100,850]},events:[]};
  const {team,step}=fight([2,3,4].map(id=>task('pair',id,{wave,partner:id===2?3:2})));
  step(0);
  step(120,{2:spot(0,8),3:spot(1,8),4:spot(2,8)});
  step(880);
  assert.equal(team.results.get('pair-2').status,'success');
  assert.equal(team.results.get('pair-3').status,'success');
  assert.equal(team.results.get('pair-4').status,'failure');
});

test('提前离场的队友不能充当分摊人数，原名额由实际到场的玩家补齐',()=>{
  const {G,team,step}=fight([task('coil',3,{impact:true,minimum:3,goal:spot(0,8),radius:10})]);
  step(0);step(100);
  assert.equal(team.results.get('coil-3').status,'failure');
  team.reset();step(0);G.hero=spot(3,8);step(100);
  assert.equal(team.results.get('coil-3').status,'success');
});

test('团队受击取各自的毒层，十层击杀不串给另一个人，重练重新接管',()=>{
  const {team,hazards,step}=fight([],{
    key:71,impact:[[200,0,2,1289201]]
  },{toxinHistory:[[0,2,9],[0,3,2]]});
  step(0);
  const ps=step(220,{3:spot(-6,8)});
  assert.equal(ps[2].hp,0);
  assert.equal(ps[3].hp,92);
  assert.equal(hazards.poison,0);
  assert.equal(team.alive(3),true);
  team.reset();step(0);const clean=step(220,{2:spot(20,20)});
  assert.equal(clean[2].hp,100);
});

test('队员失去携带物后不再透过原定轨迹引爆其他蛋',()=>{
  const eggs=[egg(2),egg(3),egg(4)];
  const {team,step}=fight(eggs);
  step(0);step(100);
  step(220,{2:spot(0,8),3:spot(1,8)});
  step(400,{2:spot(0,22),3:spot(1,22)});
  assert.equal(team.results.size,2);
  assert.ok(team.hasEgg(eggs[2]));
});
