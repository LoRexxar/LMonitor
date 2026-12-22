import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const source = await readFile(new URL('../../../static/portal/raid3d/hazards.js', import.meta.url));
const {createHazards} = await import('data:text/javascript;base64,' + source.toString('base64'));

function fight(changes = {}, options = {}, extra = {}, data = {}) {
  const origin = {x:0, z:0}, target = {x:0, z:12};
  const battle = {
    key:69, duration:30000, tracks:[[origin], [target], [target]], adds:[],
    casts:[[1000,3000,1277002,1,0,'']], book:{1277002:['劫掠']}, ...changes,
  };
  const G = {mode:'walk', selected:2};
  const engine = {G, pose: rows => rows[0], kind:id => id === 1 ? 0 : 2, ...options};
  const hazards = createHazards({battle, extra, level:'mythic', ...data}, engine);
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

test('队员放浪按真实释放点和朝向锁定，拒绝用原路线判伤，重试后复原',()=>{
  const G={landings:new Map()};
  const wave=filmWaves(G).find(w=>w.actor && !w.turn);
  const t=wave.m+1000;
  const original=wave.sample(t);
  G.landings.set('1312967-'+wave.actor+'-'+wave.m,{x:0,z:0,yaw:Math.PI/2});
  const actual=wave.sample(t);
  assert.equal(actual.x,wave.speed);
  assert.ok(Math.abs(actual.z)<1e-6);
  assert.equal(wave.touches(actual,t),true);
  assert.equal(wave.touches(original,t),false);
  G.landings.clear();
  assert.deepEqual(wave.sample(t),original);
});

test('囊肿允许放置者首次撤离，随后回踩和其他人接触都受击，爆裂后消失',()=>{
  const {at,G,reset}=fight({casts:[],marks:[[1000,2000,1305963,2],[5000,5100,1287205,1]]});
  at(1900,0,12);
  assert.equal(at(2100,0,12),null);
  assert.equal(at(2500,6,12),null);
  assert.equal(at(2800,0,12).name,'粘稠囊肿');
  reset();
  G.selected=1;
  at(1900,0,12);
  assert.equal(at(2200,0,12).name,'粘稠囊肿');
  reset();
  at(5100,0,12);
  assert.equal(at(5400,0,12),null);
});

test('泡沫和收缩中的脓液在落地前就能碰伤旁人，同一圈不误伤携带者',()=>{
  for (const [key,q,x] of [[59,1281913,4],[71,1290814,7]]) {
    const {at,G,reset}=fight({key,casts:[],marks:[[1000,5000,q,1]],book:{[q]:['移动点名']}});
    at(900,x,12);
    assert.equal(at(1100,x,12).name,'移动点名');
    reset();
    if (key===71) {
      at(4200,x,12);
      assert.equal(at(4500,x,12),null);
    }
    G.selected=1;
    at(900,x,12);
    assert.equal(at(1100,x,12),null);
  }
});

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


test('避险试算不扣血，命中指向同一事件；毁伤分摊与劫掠分开处理', () => {
  const {at,hazards} = fight({casts:[[0,500,1277027,1,0,''],[500,1500,1277002,1,0,'']],
    book:{1277027:['毁伤'],1277002:['劫掠']}});
  const [share,cleave] = hazards.zones;
  const p = {x:0,z:28};
  assert.equal(share.test(p,499),false);
  assert.equal(share.test(p,500),true);
  assert.equal(share.test({...p,z:28.01},500),false);
  assert.equal(hazards.hp,100);
  at(0);
  const hit=at(550);
  assert.equal(hit.zone,share);
  assert.equal(hit.damage,5);
  assert.equal(at(1600).zone,cleave);
  assert.equal(hazards.hp,0);
});

test('个人落点在创建后动态读取，切回实录、驱散和清场即时生效', () => {
  for (const [key,q,dt] of [[50,1288260,1000],[50,1284471,500],[50,1288297,500],
    [59,1281913,500],[64,1296025,0],[71,1290814,1000],[77,1310881,0]]) {
    const {G,hazards}=fight({key,casts:[[2000,3000,1284588,-1,0,'阶段']],
      marks:[[100,1000,q,1]],book:{[q]:['标记']}});
    const zone=hazards.zones.find(s=>s.start>=1000), t=1000+dt, z=q===1281913?20:12;
    assert.equal(zone.test({x:0,z},t),true,String(q));
    G.landings=new Map([[q+'-1-1000',{x:40,z:12}]]);
    assert.equal(zone.test({x:0,z},t),false);
    assert.equal(zone.test({x:40,z},t),true);
    G.landings.clear();
    assert.equal(zone.test({x:0,z},t),true);
    if (key===50) assert.equal(zone.test({x:0,z},3001),false);
  }
  const {hazards}=fight({key:50,casts:[],marks:[[0,500,1284471,1]],cleanses:[[501,1]]});
  assert.equal(hazards.zones.length,0);
});

test('内克扎莉双难度弹幕独立；进井隔离所有外场伤害，出井恢复', () => {
  const battle={key:41,boss:0,casts:[[0,1000,1284103,1,0,'']],depth:[[500,1200,1700,2]],
    hits:[[1300,1294846,1]]};
  const {hazards,G}=fight(battle,{}, {}, {events:{bolts:[2000],fires:[[1100,2500,1]]}});
  const zone=name=>hazards.zones.find(z=>z.name===name);
  assert.equal(zone('苦痛回响'),undefined);
  assert.equal(zone('附身弹幕').test({x:0,z:6},1500),false);
  assert.equal(zone('蛇行烈焰').test({x:0,z:12},1500),false);
  assert.equal(zone('盘魂之井').test({x:0,z:0},1699),false);
  assert.equal(zone('盘魂之井').test({x:0,z:0},1700),true);
  G.selected=1;
  assert.equal(zone('附身弹幕').test({x:0,z:6},1500),true);
  assert.equal(zone('蛇行烈焰').test({x:0,z:12},1800),false);
  const heroic=fight({...battle,depth:[]},{},{},{level:'heroic'}).hazards;
  const bolts=heroic.zones.filter(z=>z.name==='附身弹幕');
  assert.deepEqual(bolts.map(z=>z.start),[0,440,880,1320]);
  assert.equal(bolts[0].test({x:.3,z:27},730),true);
  assert.equal(bolts[0].test({x:.32,z:27},730),false);
});

test('三道浪按两秒间隔横穿，最后一浪截于阶段末；横扫不吃预读条', () => {
  const {hazards}=fight({key:71,casts:[[500,6500,1290956,-1,0,'阶段'],
    [6800,7000,1294293,-1,0,''],[7000,17000,1294293,-1,0,'阶段']],
    book:{1290956:['搅动深渊'],1294293:['邪恶洪流']}});
  const waves=hazards.zones.slice(0,3);
  assert.deepEqual(waves.map(z=>[z.start,z.end]),[[500,2950],[2500,4950],[4500,6500]]);
  for (const z of waves) {
    assert.ok(z.test({x:16.30,z:39},z.start+1225));
    assert.ok(!z.test({x:16.32,z:39},z.start+1225));
    assert.ok(!z.test({x:0,z:39.69},z.start+1225));
  }
  const sweep=hazards.zones[3];
  assert.equal(hazards.zones.length,4);
  const atAngle=(r,offset=0)=>({x:r*Math.sin(.49)+offset*Math.cos(.49),z:r*Math.cos(.49)-offset*Math.sin(.49)});
  assert.ok(sweep.test(atAngle(82,4.37),12000));
  assert.ok(!sweep.test(atAngle(82,4.38),12000));
  assert.ok(!sweep.test(atAngle(84),12000));
  assert.ok(!sweep.test(atAngle(10),6999));
});

test('三次盛宴每圈只减一层，未进圈不减；低帧仍可叠到十层', () => {
  const impact=[1000,3000,4500].flatMap(t=>[[t,0,1,1290662],[t+10,0,2,1290662]]);
  impact.push([5100,0,1,1289201],[5800,0,1,1289201],[6600,0,1,1289201]);
  const {at,hazards}=fight({key:71,casts:[],impact},{toxinHistory:[[0,2,9],[1500,2,0]]});
  at(100,0,12);
  assert.equal(at(1100,0,12),null);
  assert.equal(hazards.poison,8);
  at(2800,30,12);
  at(3200,30,12);
  assert.equal(hazards.poison,8);
  at(4600,0,12);
  assert.equal(hazards.poison,7);
  const hit=at(6700,0,12);
  assert.equal(hit.hp,0);
  assert.match(hit.name,/10\/10/);
});

test('碎石击仅在实际蓝圈结算时判定，坦克可接，血池去重且不伤预警期', () => {
  const {at,G,reset,hazards}=fight({key:71,casts:[],aux:[
    [300,1289092,'cast',20,1],[301,1289092,'applydebuff',20,1],
    [1000,1306925,'applydebuff',20,1],[1100,1306925,'applydebuff',20,2]]});
  assert.equal(hazards.zones.length,2);
  at(250,0,12);
  assert.equal(at(301,0,12).lethal,true);
  reset();G.selected=1;at(250,0,12);
  assert.equal(at(301,0,12).lethal,false);
  const pool=hazards.zones[1];
  assert.equal(pool.test({x:4,z:12},999),false);
  assert.equal(pool.test({x:4,z:12},1000),true);
  assert.equal(pool.test({x:4,z:12},9000),false);
});


test('祭坛史诗采用实录刀向与34码，英雄仍按目标31码，灵魂撕裂不扩大', () => {
  const d={key:77,casts:[[0,500,1299684,1,0,''],[500,1000,1286620,1,0,'']],
    book:{1299684:['撕裂'],1286620:['灵魂撕裂']}};
  const [blade,soul]=fight(d,{},{},{双球:{cleaves:[[0,500,Math.PI/2]]}}).hazards.zones;
  assert.ok(blade.test({x:34,z:0},500));
  assert.ok(!blade.test({x:0,z:20},500));
  assert.ok(!blade.test({x:34.1,z:0},500));
  assert.ok(soul.test({x:0,z:31},1000));
  assert.ok(!soul.test({x:0,z:32},1000));
  const hero=fight(d,{},{},{level:'heroic'}).hazards.zones[0];
  assert.ok(hero.test({x:0,z:31},500));
  assert.ok(!hero.test({x:0,z:32},500));
});

test('紫球携带期间避开其他球，空手拾取、自己头上的球、绿绿会合不误伤', () => {
  const records={balls:[[0,500,1,0,12],[500,2000,0,10,10],[500,2000,1,20,10]],
    carry:[[500,1000,1,2],[1000,2000,0,2],[600,1500,0,1]]};
  const {hazards}=fight({key:77,casts:[]},{},{},{双球:records});
  const [purple,,green]=hazards.zones;
  assert.ok(!purple.test({x:0,z:12},499));
  assert.ok(!purple.test({x:0,z:12},500));
  assert.ok(purple.test({x:0,z:12},600));
  assert.ok(purple.test({x:11.87,z:10},700));
  assert.ok(!purple.test({x:11.89,z:10},700));
  assert.ok(!purple.test({x:10,z:10},1000));
  assert.ok(!green.test({x:10,z:10},1000));
  assert.ok(green.test({x:20,z:10},1000));
});

test('霜火只惩罚有同色印记者；重叠未绘制的地板不扩大判定', () => {
  const fx=[[100,1000,2,10,'菱',1.25,null,null,1295928],
    [200,1500,-1,10,'区',5,[0,0],null,1297649],
    [210,1500,-1,10,'区',5,[3,0],null,1297649],
    [220,1500,-1,11,'区',5,[20,0],null,1297648]];
  const {hazards}=fight({key:64,casts:[]},{},{fx});
  const touches=(x,t)=>hazards.zones.some(z=>z.test({x,z:0},t));
  assert.ok(touches(5,300));
  assert.ok(!touches(7,300));
  assert.ok(!touches(20,300));
  assert.ok(!touches(0,1000));
});

test('旋壳三路有实体才命中，跳起免受撞击；风暴沿七条螺旋轨道移动', () => {
  const shells=fight({key:64,casts:[[0,500,1296062,1,0,'']],book:{1296062:['旋壳']}}).hazards.zones;
  assert.equal(shells.length,3);
  for (const [i,angle] of [-.39,0,.39].entries()) {
    const p={x:16*Math.sin(angle),z:16*Math.cos(angle)};
    assert.equal(shells[i].test(p,499),false);
    assert.equal(shells[i].test(p,1300),true);
    assert.equal(shells[i].test({...p,y:1.45},1300),false);
  }
  const storm=fight({casts:[[0,1000,1287072,-1,0,'']],book:{1287072:['风暴']}}).hazards.zones[0];
  for(let i=0;i<7;i++){
    const a=i*Math.PI*2/7+1.71;
    assert.ok(storm.test({x:23.5*Math.sin(a),z:23.5*Math.cos(a)},7050));
  }
  assert.ok(!storm.test({x:0,z:0},7050));
});


test('双洪流以目标圈为准，连线不伤人，鲜血洪流不套用毒层', () => {
  const fx=[[1000,6000,1,0,'线',2.1,null,31,1303230]];
  const {hazards,at,G}=fight({key:71,casts:[[0,800,1289192,1,0,'']],
    book:{1289192:['腐蚀洪流']}},{},{fx});
  const [green,red]=hazards.zones;
  assert.ok(!green.test({x:0,z:6},1200));
  assert.ok(!red.test({x:0,z:6},1200));
  assert.ok(green.test({x:2.2,z:12},1200));
  assert.ok(!red.test({x:2.2,z:12},1200));
  at(5801,0,12);
  const hit=at(5900,0,12);
  assert.equal(hit.zone,red);
  assert.equal(hazards.poison,0);
  G.selected=1;
  assert.ok(!green.test({x:0,z:12},1200));
  assert.ok(!red.test({x:0,z:12},1200));
});

test('进井小队下潜时只豁免井口，其他人仍须避开；实录移动飞斧及追兵不预判未来位置', () => {
  const well=fight({key:41,casts:[],depth:[[200,1000,2000,2]]});
  const p={x:0,z:0};
  assert.equal(well.hazards.zones[0].test(p,500),false);
  well.G.selected=1;
  assert.ok(well.hazards.zones[0].test(p,500));
  const {hazards}=fight({key:77,casts:[],moving:[
    [2946,[[100,10,0]]],[2951,[[200,5,-8],[500,10,-15]]]]});
  const [axe,ghost]=hazards.zones;
  assert.ok(axe.test({x:0,z:16},1100));
  assert.ok(!axe.test({x:0,z:16},5100));
  assert.ok(!ghost.test({x:15,z:10},499));
  assert.ok(ghost.test({x:15,z:10},500));
});

test('泡沫按新落点的十字臂扣血，爆炸感染按全团伤害处理', () => {
  const {at,G,hazards}=fight({key:59,casts:[],marks:[[0,1000,1281913,2],[0,2000,1295173,1]],
    book:{1281913:['瘟疫泡沫'],1295173:['爆炸感染']}});
  G.landings=new Map([['1281913-2-1000',{x:30,z:10}],['1295173-1-2000',{x:30,z:20}]]);
  at(900,30,10);
  assert.equal(at(1001,30,10),null);
  const [carrier,spray,blast]=hazards.zones;
  assert.equal(carrier.test({x:0,z:12},800),false);
  assert.equal(spray.test({x:38,z:18},1500),false);
  assert.ok(spray.test({x:38,z:10},1500));
  assert.equal(at(1500,38,10).zone,spray);
  assert.equal(at(1600,39.6,10),null);
  assert.equal(blast.test({x:30,z:26},2000),true);
  assert.equal(blast.test({x:130,z:126},2000),true);
  assert.equal(at(2000,130,126).damage,5);
});
