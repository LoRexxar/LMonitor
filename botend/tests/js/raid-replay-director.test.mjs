import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const src=name=>readFile(new URL('../../../static/portal/raid3d/'+name+'.js',import.meta.url),'utf8');
const url=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
const hudText=url(await src('hud-text'));
const hud=url((await src('lesson-hud')).replace(/\.\/hud-text\.js[^'"]*/,hudText));
const contact=url(await src('egg-contact'));
const {eggContact}=await import(contact);
const {filmWaves}=await import(url(await src('ultrax-waves')));
const {lessonClock,shotAt,matchesLesson,mistakeAt}=await import(url(
  (await src('ultrax-director')).replace(/\.\/lesson-hud\.js[^'"]*/,hud).replace('./egg-contact.js?v=live14',contact)));

test('史诗乌拉特克的分镜只匹配这场击杀和这版讲解',()=>{
  const rows=Array.from({length:29},()=>({}));
  rows[1].short='破盾背蛋';
  rows[8].short='背蛋躲浪';
  rows[28].short='最后一个核心';
  const boss={rows,cycles:[0,6,12,18,22]};
  const data={duration:596358,tracks:Array(20),marks:[[247086,265311,1300312,12]]};
  assert.ok(matchesLesson(boss,data));
  assert.ok(!matchesLesson({...boss,cycles:null},data));
  assert.ok(!matchesLesson({...boss,rows:rows.slice(1)},data));
  assert.ok(!matchesLesson(boss,{...data,marks:[]}));
  assert.ok(!matchesLesson(boss,{...data,duration:596359}));
});

test('破盾、换坦、交蛋、翼浪和朝外放浪按换句对齐，来回切换仍是同一战斗时刻',()=>{
  const cases=[
    [1,19.8,24.1,21.432],[2,24.1,33,26.943],[4,39.1,54,40.298],
    [5,54,71,56.762],[24,412.6,428.5,417.627],
  ];
  for (const [i,s,e,at] of cases) {
    const row={s,e,a:70,b:80,split:4.7};
    assert.equal(lessonClock(row,i,70),s);
    assert.equal(lessonClock(row,i,80),e);
    assert.ok(Math.abs(lessonClock(row,i,74.7)-at)<1e-9);
    let last=-1;
    for (let frame=0;frame<=300;frame++) {
      const t=70+frame/30, real=lessonClock(row,i,t);
      assert.ok(real>last);
      assert.ok(Math.abs(lessonClock(row,i,real,true)-t)<1e-8);
      last=real;
    }
  }
  assert.equal(lessonClock({s:10,e:30,a:30,b:35,split:1},8,32.5),20);
});

test('过浪前后机位可随机访问，略过重复轮不提前移向下一阶段',()=>{
  const at=shotAt(115.125);
  assert.deepEqual(at.slice(0,2),[20,15]);
  assert.deepEqual(shotAt(354),shotAt(384.9));
  assert.notDeepEqual(shotAt(385),shotAt(354));
  assert.deepEqual(shotAt(115.125),at);
  assert.deepEqual(shotAt(598.3),shotAt(596.358));
});

test('暂停比较的两个失误位置都命中练习判定，原轨迹不会被改写',()=>{
  const t=115125, waves=filmWaves({});
  const hero=Object.freeze({x:21.8,z:13.3,hp:100});
  const other=Object.freeze({x:19.6,z:22,hp:100});
  const wrong=mistakeAt(hero,other,waves,t,{});
  assert.ok(wrong);
  assert.ok(waves.some(w=>w.touches(wrong.hit,t)));
  assert.ok(!waves.some(w=>w.touches(hero,t)));
  const item={id:'15',at:111659,end:137508,volatile:true,actor:15};
  const second={...item,id:'14',actor:14,at:109880};
  const hit=p=>eggContact(item,[second],{14:[other]},rows=>rows[0],null,p,t,item.at);
  assert.equal(hit(hero),null);
  assert.ok(Math.abs(hit(wrong.collision).distance-2)<1e-8);
  assert.equal(mistakeAt(hero,other,[],t,{}),null);
});
