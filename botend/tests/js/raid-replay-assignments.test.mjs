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
  assert.match(move(4200,9),/靠近/);
  assert.match(move(5800,9),/错过/);
  assert.ok(guide.finished);
  guide.reset();
  assert.equal(guide.finished,false);
  assert.match(move(4000,0),/已背蛋/);
  assert.match(move(9900,7),/避开队友/);
  assert.match(move(12000,9),/到达参考终点/);
  assert.ok(guide.finished);
});
