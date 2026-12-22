import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const code = await readFile(new URL('../../../static/portal/raid3d/egg-contact.js', import.meta.url));
const {eggContact, eggClearance, createEggCarry} = await import('data:text/javascript;base64,' + code.toString('base64'));
const egg = {id:'a', actor:1, at:500, end:1000, volatile:true};
const other = {id:'b', actor:2, at:0, end:900, volatile:true};
const hero = {x:0,z:0};
const pose = ([point], t) => typeof point === 'function' ? point(t) : point;
const live = (x,z=0) => ({x,z,hp:100});

test('按实际拾取开始，三码边界算接触，双方放下时都已失效', () => {
  const check = (t, x=3, end=900, picked=100) => eggContact(egg,[{...other,end}],
    {2:[live(x)]},pose,null,hero,t,picked);
  assert.equal(eggClearance,3);
  assert.equal(check(99),null);
  assert.deepEqual(check(100),{actor:2,time:100,distance:3});
  assert.equal(check(500,3.001),null);
  assert.equal(check(500,1,900,null),null);
  assert.equal(check(900),null);
  assert.equal(check(1000,1,1200),null);
  assert.deepEqual(check(0,1,900,0),{actor:2,time:0,distance:1});
});

test('两人必须都带小蛋，排除同蛋、本人零号、死亡、断轨和缺失', () => {
  const items = [{...egg,actor:3},{...other,actor:0},{...other,volatile:false},
    ...[4,5,6,7].map(actor=>({...other,actor}))];
  const tracks = {0:[live(0)],2:[live(0)],3:[live(0)],4:[{...live(0),hp:0}],
    5:[{...live(0),stale:true}],6:[]};
  assert.equal(eggContact(egg,items,tracks,pose,null,hero,600,0,0),null);
  assert.equal(eggContact({...egg,volatile:false},[other],tracks,pose,null,hero,600,0),null);
  assert.equal(eggContact(egg,[{...other,actor:1}],{1:[live(0)]},pose,null,hero,600,0),null);
});

test('低帧穿越取最早接触者，窗口裁剪不改变本人插值速度', () => {
  const run = (at,end,picked=0) => eggContact(egg,[{...other,actor:3,at,end},{...other,at,end}],
    {2:[live(-2)],3:[live(6)]},pose,{x:-10,z:0,t:0},{x:10,z:0},200,picked);
  assert.deepEqual(run(0,200),{actor:2,time:50,distance:3});
  assert.equal(run(0,50),null);
  assert.deepEqual(run(60,200),{actor:2,time:60,distance:2});
  assert.deepEqual(run(0,200,120),{actor:3,time:130,distance:3});
});

test('队友往返穿过和两帧间相切均命中，不跨断轨连线', () => {
  const run = path => eggContact(egg,[other],{2:[path]},pose,{...hero,t:0},hero,100,0);
  assert.deepEqual(run(t=>live(Math.abs(t-50)/5)),{actor:2,time:35,distance:3});
  assert.deepEqual(run(t=>live(t-50,3)),{actor:2,time:50,distance:3});
  assert.equal(run(t=>t===40 ? null : live(t<40?-8:8)),null);
});

test('指定搬蛋与自由走位共用判定，拾取前经过无效，交蛋帧穿过仍失败，重试清空', () => {
  for (const assigned of [true,false]) {
    const G={mode:'walk',selected:1,hero:{x:-10,z:0},practice:assigned ? {egg:egg.id} : null};
    const mine={...egg,crack:300,pickup:{x:0,z:0}};
    const carry=createEggCarry([mine,{...other,end:1000,pickup:{x:60,z:0}}],
      {G,D:{tracks:{2:[live(-5)]}},pose});
    assert.equal(carry.step(300),null);
    G.hero.x=0;
    assert.equal(carry.step(400),mine);
    assert.equal(carry.failure,null);
    carry.step(950);
    G.hero.x=-10;
    assert.equal(carry.step(1010),null);
    assert.equal(carry.failure.actor,2);
    assert.match(carry.failure.reason,/剧毒喷溅/);
    assert.ok(!G.practice?.carried);
    carry.reset();
    assert.equal(carry.failure,null);
    assert.equal(carry.step(100),null);
    G.hero.x=0;
    assert.equal(carry.step(500),mine);
    G.hero.x=10;
    carry.step(1000);
    assert.equal(carry.failure,null);
  }
});
