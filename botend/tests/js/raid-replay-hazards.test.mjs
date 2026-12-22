import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const source = await readFile(new URL('../../../static/portal/raid3d/hazards.js', import.meta.url));
const {createHazards} = await import('data:text/javascript;base64,' + source.toString('base64'));

function fight(changes = {}, options = {}) {
  const origin = {x:0, z:0}, target = {x:0, z:12};
  const battle = {
    key:69, duration:30000, tracks:[[origin], [target], [target]], adds:[],
    casts:[[1000,3000,1277002,1,0,'']], book:{1277002:['劫掠']}, ...changes,
  };
  const G = {mode:'walk', selected:2};
  const engine = {G, pose: rows => rows[0], kind:id => id === 1 ? 0 : 2, ...options};
  const {step, reset} = createHazards({battle, level:'mythic'}, engine);
  function at(time,x=0,z=8) {
    Object.assign(G,{time,hero:{x,y:0,z}});
    return step();
  }
  return {at, G, reset};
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
  assert.equal(hit.lethal,false);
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
