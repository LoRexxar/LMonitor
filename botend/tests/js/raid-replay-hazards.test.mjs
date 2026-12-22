import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const source = await readFile(new URL('../../../static/portal/raid3d/hazards.js', import.meta.url));
const {createHazards} = await import('data:text/javascript;base64,' + source.toString('base64'));

function fight(changes = {}, options = {}, extra = {}) {
  const origin = {x:0, z:0}, target = {x:0, z:12};
  const battle = {
    key:69, duration:30000, tracks:[[origin], [target], [target]], adds:[],
    casts:[[1000,3000,1277002,1,0,'']], book:{1277002:['劫掠']}, ...changes,
  };
  const G = {mode:'walk', selected:2};
  const engine = {G, pose: rows => rows[0], kind:id => id === 1 ? 0 : 2, ...options};
  const hazards = createHazards({battle, extra, level:'mythic'}, engine);
  function at(time,x=0,z=8,y=0) {
    Object.assign(G,{time,hero:{x,y,z}});
    return hazards.step();
  }
  return {at, G, reset:hazards.reset, hazards};
}

test('扇形只在结算帧判定，坦克受到提示，非坦克正面致死，背后安全', () => {
  const {at,G,reset} = fight();
  G.mode = 'log';
  assert.equal(at(3000), null);
  G.mode = 'walk';
  assert.equal(at(2650), null);
  assert.equal(at(2999), null);
  const hit = at(3080);
  assert.equal(hit.lethal, true);
  assert.equal(hit.time, 3000);
  assert.equal(hit.name,'劫掠');
  assert.equal(at(3120),null);
  reset();
  G.selected = 1;
  at(2960);
  assert.equal(at(3010).lethal,false);
  G.selected = 2;
  at(2950,0,-8);
  assert.equal(at(3050,0,-8),null);
});

test('跳转和重试不会补算之前的正面，实际跨帧按位置插值', () => {
  const {at, reset} = fight();
  at(100);
  reset(); // 播放器定位时显式重置，不能用帧间隔推断跳转。
  assert.equal(at(3100),null);
  reset();
  at(2980,8,8);
  assert.equal(at(3020,8,8),null);
  at(2950,0,8);
  assert.equal(at(3150,8,8).lethal,true);
});

test('浪潮穿越两次绘制之间的位置仍受击，波浪过后不重复判定', () => {
  const {at} = fight({key:78,casts:[]},{waves:[{m:1000,p:{x:0,z:0},a:0,speed:10,width:18}]});
  at(1500);
  const hit = at(2210);
  assert.equal(hit.name,'腐蚀浪潮');
  assert.deepEqual([hit.lethal,hit.damage,hit.hp],[true,100,0]);
  assert.equal(at(2300),null);
  at(1500,30,8);
  assert.equal(at(2210,30,8),null);
});

test('双子按接管时层数起算，叠到十层才致死，重复命中点不重复叠层', () => {
  const {at,reset} = fight({
    key:71,casts:[],impact:[[1000,0,1,1289201],[1002,0,2,1289201],[1700,0,1,1289201]],
  }, {toxinHistory:[[100,2,8],[1250,2,2]]});
  at(900,0,12);
  const first = at(1100,0,12);
  assert.equal(first.lethal,false);
  assert.match(first.name,/9\/10/);
  assert.equal(at(1730,0,12).lethal,true);
  reset();
  at(1600,0,12);
  assert.match(at(1740,0,12).name,/3\/10/);
});

test('点名者不会被原轨迹的圈误杀，旁人进入史诗易爆清除才触发', () => {
  const {at,G,reset} = fight({
    key:78,casts:[],marks:[[500,2000,1312967,1]],book:{1312967:['易爆清除']},
  });
  at(1950,0,12);
  assert.equal(at(2050,0,12).lethal,true);
  reset();
  G.selected = 1;
  at(1950,0,12);
  assert.equal(at(2050,0,12),null);
});

const wave = {m:1000,p:{x:0,z:0},a:0,speed:10,width:18};
function waveFight(row=wave) {
  return fight({key:78,casts:[]},{waves:[row]});
}

test('浪墙前沿、尾流、左右边缘按绘制方块判定，起点预警安全', () => {
  function touch(i, dx, dz) {
    const {at} = waveFight();
    const t = 2000, x = i*1.12+dx, z = 10+.34*Math.sin(i*.47+t*.005)+dz;
    at(t-1,x,z);
    return at(t,x,z)?.lethal ?? false;
  }
  for (const sign of [-1,1]) {
    assert.equal(touch(sign*18,sign*.58,.95),true);
    assert.equal(touch(sign*18,sign*.60,.95),false);
    assert.equal(touch(sign*18,sign*.61,-2.66),true);
    assert.equal(touch(sign*18,sign*.63,-2.66),false);
  }
  assert.equal(touch(0,0,.97),false);
  assert.equal(touch(0,0,-2.67),false);
  const {at} = waveFight();
  at(100,0,0);
  assert.equal(at(999,0,0),null);
});

test('超过一秒的长帧仍检查旋转波前与走位交点，死亡锁定直到复位', () => {
  const {at,hazards,reset} = waveFight({...wave,a:Math.PI/2,p:{x:4,z:6}});
  at(1100,25,6);
  const hit = at(3200,4,6);
  assert.ok(hit.time>1100 && hit.time<3200);
  assert.equal(hazards.hp,0);
  assert.equal(at(3250,26,6),null);
  reset();
  assert.equal(hazards.hp,100);
  assert.equal(at(3200,26,6),null);
});

test('瞬间多击扣一次，累计归零致死；切人、退出和重试恢复只读血量', () => {
  const {at,G,hazards,reset} = fight({casts:[],impact:[1000,1001,1200,1750,2500,3250,4000]
    .map(t=>[t,0,1,t===1001?1292764:1286885])});
  assert.throws(()=>{hazards.hp=42;},TypeError);
  at(900,0,12);
  for (const [t,hp] of [[1250,75],[1800,50],[2550,25],[3300,0]]) {
    const hit = at(t,0,12);
    assert.deepEqual([hit.damage,hit.hp,hazards.hp,hit.lethal],[25,hp,hp,hp===0]);
  }
  G.selected=1;
  assert.equal(at(3400,0,12),null);
  assert.equal(hazards.hp,100);
  assert.equal(at(4050,0,12).hp,75);
  G.mode='log';
  assert.equal(at(4100),null);
  G.mode='walk';
  assert.equal(at(4200),null);
  assert.equal(hazards.hp,100);
  reset();
  assert.equal(hazards.hp,100);
});

test('同帧的普通落石不豁免必死浪潮，长帧返回实际总损失', () => {
  const {at} = fight({key:78,casts:[],impact:[[2000,0,1,1286885]]},{waves:[wave]});
  at(1900,0,12);
  const hit = at(2300,0,12);
  assert.deepEqual([hit.name,hit.damage,hit.hp],['腐蚀浪潮',100,0]);
});

test('乌拉特克溃烂爆发仅在完成施法时判圈外，边界、打断和孤立预告安全', () => {
  const fx = [[1000,5000,-1,0,'界',10,[4,6],null,1310763]];
  function run(x,label='',rows=fx) {
    const {at} = fight({key:78,casts:[[1000,3012,1310763,-1,106,label]]},{},{fx:rows});
    at(1000,18,6);
    assert.equal(at(3011,18,6),null);
    return at(3012,x,6);
  }
  assert.equal(run(14),null);
  assert.equal(run(14.01).name,'溃烂爆发');
  assert.equal(run(18,'中止'),null);
  assert.equal(run(18,'',[]),null);
});

test('正常坦克接正面、蛇母撕咬和分摊不会被累计误杀，承接本人水滴安全', () => {
  const casts = Array.from({length:22},(_,i)=>[i*1000,i*1000+900,1277002,1,0,'']);
  const {at,G,hazards} = fight({casts});
  G.selected=1;
  at(0);
  for (let i=1;i<=22;i++) assert.equal(at(i*1000).lethal,false);
  assert.equal(hazards.hp,1);
  const tank = fight({key:78,casts:[[100,500,1298367,1,0,''],[100,600,1299010,1,0,'']],
    impact:Array.from({length:9},(_,i)=>[800+330*i,0,1,1298369])});
  tank.G.selected=1;
  tank.at(0,0,12);
  assert.equal(tank.at(4000,0,12),null);
  const drop = fight({casts:[],impact:[[500,0,1,1284451],[500,0,2,1284451],[1500,0,2,1282602]]});
  drop.at(0,0,12);
  assert.equal(drop.at(2000,0,12),null);
});

test('分摊收束后允许撤离，留在地面持续掉血，低帧合并结算', () => {
  const {at,reset} = fight({casts:[],marks:[[1000,2000,1288260,1]],book:{1288260:['不稳定的瘴气']}});
  at(1200,0,12);
  assert.equal(at(2000,0,12),null);
  assert.equal(at(3200,0,24),null);
  reset();
  at(1900,0,12);
  const hit=at(4100,0,12);
  assert.deepEqual([hit.damage,hit.hp],[24,76]);
});

test('坦克也不能硬吃浪墙，致死只扣剩余血量', () => {
  const {G,at} = fight({key:78,casts:[],impact:[[1900,0,1,1286885]]},{waves:[wave]});
  G.selected=1;
  at(1800,0,12);
  assert.equal(at(1950,0,12).hp,75);
  const hit=at(2300,0,12);
  assert.deepEqual([hit.name,hit.lethal,hit.damage,hit.hp],['腐蚀浪潮',true,75,0]);
});

const table = await readFile(new URL('../../../static/portal/raid3d/ultrax-waves.js', import.meta.url));
const {filmWaves} = await import('data:text/javascript;base64,' + table.toString('base64'));

test('录像每条浪头的预告安全、实体致死，缺口不连接，浪尾消失后不再命中', () => {
  const waves = filmWaves();
  assert.equal(waves.length,110);
  assert.deepEqual(new Set(waves.map(w=>w.source)),new Set(['翼浪','尾浪','侧浪','正面','队员']));
  for (const w of waves) {
    const {at,hazards} = fight({key:78,duration:596358,casts:[]},{waves:[w]});
    const time = w.m+900;
    const p=w.sample(time);
    assert.ok(p,w.source+' '+time);
    at(w.start,w.p.x,w.p.z);
    assert.equal(at(w.m-1,w.p.x,w.p.z),null);
    const hit=at(time,p.x,p.z);
    assert.equal(hit?.lethal,true,w.source+' '+time);
    assert.equal(hazards.hp,0);
    const u=w.width*.5+.1;
    assert.ok(!w.touches({x:p.x+u*Math.cos(w.a),z:p.z-u*Math.sin(w.a)},time));
    assert.equal(w.sample(w.end+1),null);
    hazards.reset();
    assert.equal(hazards.hp,100);
  }
  const first=waves[0].sample(38876);
  assert.ok(Math.abs(first.x+41.44)<.01 && Math.abs(first.z+.429)<.01);
  const wing=waves.filter(w=>w.m===55912 && w.source==='翼浪');
  const [a,b]=wing.map(w=>w.sample(57000));
  const gap={x:(a.x+b.x)/2,z:(a.z+b.z)/2};
  assert.ok(!wing.some(w=>w.touches(gap,57000)));
});

test('预告后按镜头显示来浪方向，走出浪道立即清除',()=>{
  const wave={m:5000,a:0,p:{x:0,z:0},speed:10,width:2};
  const {at,G,hazards}=fight({key:78,casts:[]},{waves:[wave]});
  G.yaw=0;
  at(2400,0,10);
  assert.equal(hazards.incoming(),'');
  at(2650,0,10);
  assert.equal(hazards.incoming(),'正前方来浪');
  G.yaw=Math.PI/2;
  assert.equal(hazards.incoming(),'右侧来浪');
  at(3000,5,10);
  assert.equal(hazards.incoming(),'');
});
