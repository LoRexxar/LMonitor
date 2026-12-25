import {eggClearance} from './egg-contact.js?v=live14';

const gold='#ffda7d', mint='#86f8e0', ink='#071622', red='#ff9186';
const limit=(x,a,b)=>Math.min(b,Math.max(a,x));

// 只适用于这次击杀的阶段剪辑。关键帧用战斗秒数，拖动、倍速和离线导出都按同一时刻取景。
// [时间, 注视点 x、z, 镜头高度、后移量, 垂直视角]。切掉重复轮的位置直接切镜，双翼由原生双机位接管。
const shots=[
  [0,0,-14,84,48,49],[8,0,-6,68,37,49],[13,-6,1,59,33,46],
  [20,-12,6,14,14,42],[21.9,-12,6,12,14,42],[24,-6,3,30,20,44],
  [26,2,-32,40,35,46],[29,7,-27,46,32,49],[33,22,-1,40,26,46],
  [37,26,1,30,23,48],[39.9,25,0,34,26,46],[42.3,22,0,35,25,47],
  [48,5,-11,61,37,48],[55,0,-15,72,36,51],[67,0,-7,75,42,49],
  [78,0,0,89,41,53],[92,-13,1,73,40,52],[107,0,4,65,35,51],
  [111,7,5,54,33,46],[114.1,20,15,25,17,43],[117.2,20,15,24,16,43],
  [119.6,10,15,41,24,45],[124,9,18,45,26,46],[131,5,21,54,28,47],
  [139,1,22,55,36,50],[146,-15,7,68,42,51],[153,-30,1,34,24,49],[159,-29,0,36,29,50],
  [168,0,0,85,49,55],[173,0,0,103,53,57],
  [284,0,0,113,52,61],[291,-15,-2,74,37,53],[300,-30,0,37,31,48],
  [310,-27,-1,43,35,49],[316,-22,0,47,35,51],[323,-1,0,79,37,54],[333,0,0,70,41,54],
  [344,0,-1,69,38,53],[354,0,0,84,48,51],
  [385,17,15,57,34,50],[398,20,15,45,26,49],[403,26,12,26,18,45],
  [409,26,11,27,17,46],[413,24,10,43,28,47],[417.5,7,-1,74,35,51],
  [427,5,0,77,39,53],[436,16,10,56,34,49],[445,15,-17,42,26,48],
  [458,16,-18,39,25,48],[466,17,-17,51,30,50],
  [534,-14,-14,58,32,52],[548,-19,-7,52,32,50],[558,-15,0,62,37,51],
  [571,-20,21,62,32,51],[583,-22,22,53,35,50],[591,-24,26,46,28,51],
  [596.358,-28,27,36,29,49],
];

export function shotAt(sec) {
  const i=shots.findIndex(s=>s[0]>sec);
  if (i<=0) return shots[i===0 ? 0 : shots.length-1].slice(1);
  const from=shots[i-1], to=shots[i];
  const cut=to[0]===284 || to[0]===385 || to[0]===534 || to[0]===571;
  const u=cut ? 0 : (sec-from[0])/(to[0]-from[0]);
  return from.slice(1).map((a,k)=>a+(to[k+1]-a)*u*u*(3-2*u));
}

// 讲解换句时正好抵达关键动作。以同一个锚点做双向映射，片长和章节边界不变。
const beatsByLine=new Map([[1,21.432],[2,26.943],[4,40.298],[5,56.762],[24,417.627]]);
export function lessonClock(row,index,value,inverse=false) {
  const at=beatsByLine.get(index);
  const src=[row.a,row.a+row.split,row.b];
  const dst=[row.s,at,row.e];
  const [x,y]=inverse ? [dst,src] : [src,dst];
  const k=at && value>x[1] ? 1 : 0;
  const j=at ? k+1 : 2;
  return y[k]+(y[j]-y[k])*limit((value-x[k])/(x[j]-x[k]),0,1);
}

const cues=[
  ['认领一枚蛇卵','没分到蛋就帮忙破盾'],
  ['等蓝盾打空','碰蛋即背上，拉开三码'],
  ['看主坦的击退方向','另一坦补位接怪'],
  ['进小怪的保护圈','携卵者沿圈边散开'],
  ['进分摊，等砸地','确认背上的蛋消失'],
  ['先躲翼浪','回头找尾浪的缺口'],
  ['别抢中间的位置','给下一排浪留出通道'],
  ['看浪从哪边来','和携卵者分道走'],
  ['看 15 号和前面的队友','先让横浪，再错身穿过'],
  ['过浪后拉开距离','接分摊，准备转火'],
  ['治疗补齐团血','输出转火烈毒之心'],
  ['打完核心','按分组去两翼'],
  ['确认自己在哪一翼','找本组的守卫和蛇卵'],
  ['稳住守卫，确认回程','被抓后等解救顺序'],
  ['先开减伤','按批次挣脱'],
  ['带到本侧的锅边','等齐再交，转火新怪'],
  ['确认守卫的外壳','破壳前排好打断'],
  ['盯住橙色标记','打断痛苦哀嚎'],
  ['两翼回中','先躲落点再靠拢'],
  ['集火烈毒之心','打完离开砸地中心'],
  ['分摊队伍错开','等前一组撤出再进'],
  ['背蛋进自己组的圈','交完核对有没有漏蛋'],
  ['为吸毒留出位置','认清自己负责的人'],
  ['给 1 号和 7 号让路','赶在倒计时前靠近'],
  ['到场边面朝外','等浪离开再归队'],
  ['先确认背后有落点','站稳再吸毒'],
  ['落地确认队友位置','给吸毒的人让路'],
  ['给击退留足距离','落稳再去帮忙'],
  ['先处理脚下的机制','转火最后的烈毒之心'],
];

export function matchesLesson(boss,D) {
  return D.duration===596358 && D.tracks.length===20 &&
    D.marks.some(([a,b,q,id])=>q===1300312 && id===12 && a===247086 && b===265311) &&
    boss.cycles && boss.rows.length===cues.length &&
    boss.rows[1].short==='破盾背蛋' && boss.rows[8].short==='背蛋躲浪' &&
    boss.rows[28].short==='最后一个核心';
}

function text(c,s,x,y,color,size,align='center',max=1150) {
  c.fillStyle=color;
  c.textAlign=align;
  c.textBaseline='middle';
  c.font='600 '+size+'px "Microsoft YaHei", sans-serif';
  c.fillText(s,x,y,max);
}
function line(c,points,color,w) {
  c.beginPath();
  for (const [x,y] of points) c.lineTo(x,y);
  c.strokeStyle=color;
  c.lineWidth=w;
  c.stroke();
}
function gradient(c,y,end) {
  const g=c.createLinearGradient(0,y,0,end);
  g.addColorStop(0,'rgba(4,12,21,.94)');
  g.addColorStop(1,'rgba(4,12,21,0)');
  c.fillStyle=g;
  c.fillRect(0,y,1280,end-y);
}
function badge(c,x,y,s,color) {
  c.font='600 23px "Microsoft YaHei", sans-serif';
  const w=c.measureText(s).width+30;
  c.fillStyle=ink;
  c.beginPath();
  c.roundRect(x-w/2,y-21,w,42,9);
  c.fill();
  c.strokeStyle=color;
  c.lineWidth=1.7;
  c.stroke();
  text(c,s,x,y+1,color,23);
}

// 对照只在暂停帧上投影假设位置，不改队员轨迹、战斗状态或实际结算。
export function mistakeAt(hero,other,waves,t,poses) {
  const distance=Math.hypot(hero.x-other.x,hero.z-other.z);
  if (distance<=eggClearance) return null;
  let nearest, best=Infinity;
  for (const wave of waves) {
    if (t<wave.m) continue;
    const f=wave.sample(t,poses);
    if (!f || !wave.touches(f,t)) continue;
    const d=Math.hypot(hero.x-f.x,hero.z-f.z);
    if (d<best) {best=d;nearest=f;}
  }
  if (!nearest || best>14) return null;
  const r=(eggClearance-1)/distance;
  return {collision:{x:other.x+(hero.x-other.x)*r,z:other.z+(hero.z-other.z)*r},hit:nearest};
}

export function createDirector(engine,assignments,boss) {
  const {camera,Vector3,G,D,waves}=engine;
  if (!matchesLesson(boss,D)) return null;
  const eggs=assignments.find(g=>g.id==='egg').items;
  const first=eggs.find(e=>e.actor===5);
  const crossing=eggs.find(e=>e.actor===15 && e.at<115125 && e.end>115125);
  const next=eggs.find(e=>e.actor===14 && e.at<115125 && e.end>115125);
  if (!first?.pickup || !crossing || !next) return null;
  // 这场的蛇卵同时有 NPC 轨迹和盾事件。二者同地、同时出生才隐藏重叠的 NPC 外形。
  const shells=new Set();
  D.adds.forEach((path,i)=>{
    if (!path.length) return;
    const [at,z,minusX]=path[0];
    if (eggs.some(e=>e.pickup && e.appeared===at && Math.hypot(e.pickup.x+minusX,e.pickup.z-z)<.05)) shells.add(i+1);
  });
  const lens=camera.clone(), vector=new Vector3();
  const chapter=boss.rows[8];
  const compareTime=chapter.a+(115.125-chapter.s)*(chapter.b-chapter.a)/(chapter.e-chapter.s);
  const beats=[[first.at,720],[26943,162],[first.end,435],[55912,238],
    [crossing.at,720],[crossing.end,435],[215159,234],[239822,435],[350444,435],[417627,238],[588659,238]];
  let last=-1;
  const project=(p,y=0,cam=lens,pane=-1)=>{
    vector.set(p.x,(p.y||0)+y,p.z).project(cam);
    if (Math.max(Math.abs(vector.x),Math.abs(vector.y),Math.abs(vector.z))>1) return null;
    return [(pane<0 ? 640 : 320)*(vector.x+1)+(pane>0 ? 640 : 0),360*(1-vector.y)];
  };
  function mark(c,p,label,color,side,cam=lens,pane=-1) {
    if (!p || p.stale || p.hp<=0) return;
    const at=project(p,0,cam,pane);
    if (!at || at[1]<90 || at[1]>622) return;
    const [x,y]=at;
    const radius=limit(Math.abs((project({...p,x:p.x+1.7},0,cam,pane)?.[0]??x+21)-x),18,58);
    c.beginPath();
    c.ellipse(x,y,radius,radius*.62,0,0,Math.PI*2);
    c.strokeStyle=ink;
    c.lineWidth=6;
    c.stroke();
    c.strokeStyle=color;
    c.lineWidth=3.5;
    c.stroke();
    const center=pane<0 ? 640 : 320+640*pane;
    const offset=pane<0 ? 515 : 202;
    const dx=limit(x+side*152,center-offset,center+offset);
    const dy=limit(y-(side<0?135:87),133,563);
    const start=[x+side*radius*.8,y-radius*.38];
    line(c,[start,[dx,dy]],ink,5);
    line(c,[start,[dx,dy]],color,2.5);
    badge(c,dx,dy,label,color);
  }
  function arrows(c,t,poses,origin) {
    const visible=[];
    for (const wave of waves) {
      const f=wave.sample(t,poses);
      if (!f) continue;
      const a=project(f,2);
      const b=project({x:f.x+Math.sin(f.angle)*3,z:f.z+Math.cos(f.angle)*3},2);
      if (!a || !b || a[1]<121 || a[1]>575) continue;
      visible.push({a,b,pre:t<wave.m,d:Math.hypot(f.x-origin.x,f.z-origin.z)});
    }
    const used=[];
    for (const {a,b,pre} of visible.sort((a,b)=>a.d-b.d)) {
      if (used.some(p=>Math.hypot(p[0]-a[0],p[1]-a[1])<116)) continue;
      c.save();
      c.translate(...a);
      c.rotate(Math.atan2(b[1]-a[1],b[0]-a[0]));
      for (const [color,w] of [[ink,9],[pre?gold:'#fff',4]]) {
        line(c,[[-22,0],[26,0]],color,w);
        line(c,[[12,-12],[26,0],[12,12]],color,w);
      }
      c.restore();
      used.push(a);
      if (used.length===3) break;
    }
  }
  return {
    compareTime,
    clock:lessonClock,
    begin(near) {
      const [x,z,h,back,fov]=shotAt(G.time/1000);
      lens.position.set(x,h,z+back);
      lens.lookAt(x,0,z);
      // 固定站位的越肩特写。过浪前切回全景，避免跟随日志中的位置跳变。
      const shoulder=near && G.time>=113650 && G.time<118350;
      if (shoulder) {
        lens.position.set(21.8,9,1.3);
        lens.lookAt(21.8,.6,17.3);
      }
      lens.aspect=16/9;
      lens.fov=shoulder ? 52 : fov;
      lens.updateProjectionMatrix();
      lens.updateMatrixWorld();
      G.lessonShells=shells;
      G.lessonLens=lens;
    },
    sound(play,enabled) {
      const t=G.time;
      if (enabled && last>=0 && t>last && t-last<550) {
        const beat=beats.find(([at])=>last<at && at<=t);
        if (beat) play(beat[1]);
      }
      last=enabled ? t : -1;
    },
    paint(c,poses,v,index,second,compare) {
      if (!G.lessonLens) return false;
      const t=G.time, row=boss.rows[index];
      const egg=(actor)=>eggs.find(e=>e.actor===actor && e.at<=t && t<e.end);
      let cue=cues[index][+second];
      const showMistake=compare && index===8 && Math.abs(t-115125)<100 && egg(15) && egg(14);
      c.save();
      c.lineJoin=c.lineCap='round';
      if (G.panels) {
        line(c,[[640,0],[640,720]],'#07111ecc',4);
        G.panels.forEach((cam,pane)=>{
          const onSide=id=>poses[id]?.x*(pane ? 1 : -1)>0;
          const target=engine.ids.find(id=>onSide(id) && (
            index===14 ? D.marks.some(([a,b,spell,n])=>n===id && spell===1311611 && a<=t && t<b) :
            index===15 || index===16 ? egg(id) : engine.kind(id)===0));
          if (target) mark(c,poses[target],target+' 号 · '+(index===14?'被缠住':egg(target)?'携卵':'坦克'),pane?mint:gold,pane?1:-1,cam,pane);
          badge(c,320+640*pane,107,pane?'东翼':'西翼',pane?mint:gold);
        });
      } else if (index<2) {
        if (t>=first.at) cue='已背蛋  ·  离其他携带者超过三码';
        else if (t>=first.crack) cue='盾已破  ·  触碰蛇卵';
        if (t>=first.appeared && t<first.at) {
          mark(c,first.pickup,t<first.crack?'蛇卵 · 护盾':'蛇卵',mint,-1);
          const [x,y]=project(first.pickup,4.6) || [];
          if (x && t<first.crack && y>75) {
            c.fillStyle=ink;
            c.fillRect(x-62,y-5,124,11);
            c.fillStyle='#68ceff';
            c.fillRect(x-60,y-3,120*limit((first.crack-t)/(first.crack-first.appeared),0,1),7);
          }
        }
        if (t>10000) mark(c,poses[5],t<first.at?'5 号':'5 号 · 已背蛋',gold,1);
      } else if (index===2) {
        mark(c,poses[8],'8 号 · 主坦',gold,-1);
        mark(c,poses[10],'10 号 · 接应',mint,1);
      } else if (index===3 || index===4) {
        if (t<first.end+2100) mark(c,poses[5],t<first.end?'5 号 · 携卵':'5 号 · 已交蛋',gold,1);
        if (index===4 && t>=first.end) cue='5 号已交蛋  ·  核对其他携带者';
        if (index===4 && t>=first.end && t<first.end+800) {
          const p=project(poses[5]);
          if (p) {
            const u=(t-first.end)/800;
            c.globalAlpha=1-u;
            c.strokeStyle=gold;
            c.lineWidth=5;
            c.beginPath(); c.ellipse(...p,26+u*70,18+u*46,0,0,2*Math.PI); c.stroke();
            c.globalAlpha=1;
          }
        }
      } else if (index===8) {
        const wrong=showMistake && mistakeAt(poses[15],poses[14],waves,t,poses);
        if (wrong) {
          cue='失误模拟  ·  抢道会撞蛋，横移太早会吃浪';
          // 越肩机位与俯视机位朝向相反，用屏幕坐标把两个标签排到两侧。
          const side=project(wrong.hit)?.[0]<640 ? -1 : 1;
          mark(c,wrong.hit,'踩进浪头',red,side);
          mark(c,wrong.collision,'相距 2 码 · 撞蛋',red,-side);
          mark(c,poses[15],'15 号 · 实际站位',gold,-1);
        } else {
          if (t>=114300 && t<117300) cue='先让横浪过去  ·  别追前面的携带者';
          arrows(c,t,poses,poses[15]);
          if (egg(14)) mark(c,poses[14],'14 号 · 携卵',mint,1);
          mark(c,poses[15],egg(15)?'15 号 · 携卵':'15 号',gold,-1);
        }
      } else if ([5,6,7,24,25,26,27,28].includes(index)) {
        arrows(c,t,poses,poses[5]);
        if (index===24 && t<417627) mark(c,poses[5],'5 号 · 朝外',gold,-1);
      } else if (index===9 || index===21) {
        const item=index===9 ? crossing : eggs.find(e=>e.actor===15 && e.at>330000);
        if (item && t>=item.at && t<item.end+2000)
          mark(c,poses[15],t<item.end?'15 号 · 携卵':'15 号 · 已交蛋',gold,-1);
      } else if (index===23) {
        mark(c,poses[1],'1 号',gold,-1);
        mark(c,poses[7],'7 号',mint,1);
      }
      gradient(c,0,109);
      gradient(c,720,570);
      const kill=t>=D.duration;
      const hp=limit(v.hp??0,0,100);
      text(c,'P'+(row.cycle+1)+'   '+row.short,27,36,mint,26,'left',305);
      text(c,kill?'击杀完成':cue,640,36,gold,27,'center',620);
      text(c,engine.bossLabel(t)+'   '+hp.toFixed(1)+'%',1251,35,'#f2f7ff',22,'right',280);
      c.fillStyle='#502a37';
      c.fillRect(1011,57,240,5);
      c.fillStyle='#ff8269';
      c.fillRect(1011,57,2.4*hp,5);
      const cast=engine.signal(t,-1);
      if (cast && !kill && !showMistake && index!==8) {
        const label=cast.name+'   '+cast.left;
        text(c,label,640,611,'#fff',21);
        line(c,[[493,633],[787,633]],ink,5);
        line(c,[[493,633],[493+294*limit(cast.pct,0,1),633]],cast.color,4);
      }
      const caption=showMistake?'红圈是模拟失误位置。15 号原地等浪，和 14 号错开后再走。':row.lines[+second];
      text(c,caption,640,671,'#fff',29);
      c.restore();
      return true;
    },
  };
}
