import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const read=file=>readFile(new URL('../../../'+file,import.meta.url),'utf8');
const src=name=>read('static/portal/raid3d/'+name+'.js');
const url=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
const plans=url(await src('lesson-plans'));
const {lessons}=await import(plans);
const hudText=url(await src('hud-text'));
const hud=url((await src('lesson-hud')).replace(/\.\/hud-text\.js[^'"]*/,hudText));
const {bindLesson,comparison}=await import(url((await src('encounter-director'))
  .replace('./lesson-plans.js?v=live28',plans)
  .replace(/\.\/lesson-hud\.js[^'"]*/,hud)
  .replace('./mechanics.js?v=live14',url(await src('mechanics')))
  .replace('./egg-contact.js?v=live14',url(await src('egg-contact')))));
const courses=JSON.parse(await read('botend/data/raid_replay_cycles.json'));
const live=JSON.parse(await read('botend/data/raid_replay_live.json'));

function example(key) {
  const [level,k]=key.split('-');
  const plan=lessons[key], path='venomous-abyss/'+level+'/'+k;
  const boss={k:+k,cycles:[0],rows:courses[path].rows,live:{...live[path],lesson:'/lesson-'+courses[path].media['audio-lesson']+'.m4a'}};
  const tracks={battle:{key:+k,duration:plan.duration,tracks:Array(31).fill([1])},level,cuts:[]};
  const [,type,at,id,t,peer]=plan.contrast;
  const items=[id,peer].filter(Boolean).map(actor=>({actor,type,at,end:t+1000}));
  if (type==='pair') items[0].wave={
    tags:{[id]:[at,t+1000],[peer]:[at,t+1000],3:[at,t+1000]},
    initial:{[id]:3,[peer]:1,3:3},events:[[t+800,id,peer,4,3,1]],
  };
  return {boss,tracks,items};
}

test('两种难度其余十五场逐章检查配音、分镜和战斗时钟往返',()=>{
  const keys=Object.keys(courses).filter(s=>s!=='venomous-abyss/mythic/78').map(s=>s.split('/').slice(1).join('-'));
  assert.deepEqual(Object.keys(lessons).sort(),keys.sort());
  assert.equal(keys.length,15);
  for (const key of keys) {
    const {boss,tracks,items}=example(key);
    const lesson=bindLesson(boss,tracks,items);
    assert.ok(lesson,key);
    const {clock,chapters,compareTime,index,t}=lesson;
    assert.ok(Math.abs(clock(boss.rows[index],index,compareTime)*1000-t)<1e-6,key);
    for (const [i,r] of boss.rows.entries()) {
      const {cues,beat}=chapters[i];
      assert.ok(cues.length===2 && cues.every(s=>s.length>0 && s.length<22),key+i);
      assert.equal(clock(r,i,r.a),r.s);
      assert.ok(Math.abs(clock(r,i,r.b)-r.e)<1e-7);
      if (beat) assert.ok(Math.abs(clock(r,i,r.a+r.split)*1000-beat)<1e-6);
      let last=-1;
      for (let n=0;n<=20;n++) {
        const original=r.a+(r.b-r.a)*n/20;
        const value=clock(r,i,original);
        assert.ok(value>last);
        last=value;
        assert.ok(Math.abs(clock(r,i,value,true)-original)<1e-7);
      }
    }
    assert.equal(bindLesson(boss,tracks,[]),null);
    assert.equal(bindLesson({...boss,live:{data:'其他击杀'}},tracks,items),null);
    assert.equal(bindLesson({...boss,live:{...boss.live,lesson:'其他配音'}},tracks,items),null);
    assert.equal(bindLesson({...boss,cycles:null},tracks,items),null);
    assert.equal(bindLesson({...boss,rows:boss.rows.slice(1)},tracks,items),null);
  }
});

const players=Array.from({length:31},(_,i)=>Object.freeze({x:i*2,z:i,hp:100}));
test('哨兵只对实录互补的两人连线，未知颜色不能充当失误样例',()=>{
  for (const key of ['heroic-50','mythic-50']) {
    const {boss,tracks,items}=example(key);
    const shot=bindLesson(boss,tracks,items);
    const ids=[items[0].actor,items[1].actor,3];
    const pair=comparison(shot,players,ids);
    assert.equal(pair.wrong,players[3]);
    assert.equal(pair.paths[0][1],players[ids[1]]);
    items[0].wave.initial[3]=null;
    assert.equal(comparison(shot,players,ids),null);
    items[0].wave.events=[];
    assert.equal(bindLesson(boss,tracks,items),null);
  }
});

test('盘卷祭坛的双弹覆盖与十五码分散独立，示意只读',()=>{
  for (const key of ['heroic-77','mythic-77']) {
    const {boss,tracks,items}=example(key);
    const shield=key==='mythic-77';
    Object.assign(items[0],shield?{shield:[],goal:{x:3,z:2},mate:1}:{spread:15});
    const before=structuredClone(items);
    const shot=bindLesson(boss,tracks,items);
    const drawing=comparison(shot,players,[]);
    assert.deepEqual(drawing.rings.map(r=>r[1]),shield?[15,15,1.8]:[15,15]);
    assert.equal(drawing.reason,shield?'漏掉护盾':'间距不足');
    assert.deepEqual(items,before);
    assert.equal(bindLesson(boss,tracks,items.slice(0,1)),null);
  }
});
