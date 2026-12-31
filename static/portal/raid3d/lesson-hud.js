import { fillFitText, wrapText } from './hud-text.js?v=1';

export const gold='#ffda7d', mint='#86f8e0', ink='#071622', red='#ff9186';
export const limit=(x,a,b)=>Math.min(b,Math.max(a,x));

export function text(c,s,x,y,color,size,align='center',max=1150) {
  c.fillStyle=color;
  c.textAlign=align;
  c.textBaseline='middle';
  c.font='600 '+size+'px "Microsoft YaHei", sans-serif';
  fillFitText(c,s,x,y,max);
}
export function line(c,points,color,w) {
  c.beginPath();
  for (const [x,y] of points) c.lineTo(x,y);
  c.strokeStyle=color;
  c.lineWidth=w;
  c.stroke();
}
export function gradient(c,y,end) {
  const g=c.createLinearGradient(0,y,0,end);
  g.addColorStop(0,'rgba(4,12,21,.94)');
  g.addColorStop(1,'rgba(4,12,21,0)');
  c.fillStyle=g;
  c.fillRect(0,y,1280,end-y);
}
export function badge(c,x,y,s,color) {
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

export function clockAt(row,value,inverse,at) {
  const src=[row.a,row.a+row.split,row.b];
  const dst=[row.s,at,row.e];
  const [x,y]=inverse ? [dst,src] : [src,dst];
  const k=at && value>x[1] ? 1 : 0;
  const j=at ? k+1 : 2;
  return y[k]+(y[j]-y[k])*limit((value-x[k])/(x[j]-x[k]),0,1);
}

export function frame(c,engine,v,row,cue,caption,showCast) {
  const {G:{time:t},D}=engine;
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
  if (cast && !kill && showCast) {
    const label=cast.name+'   '+cast.left;
    text(c,label,640,611,'#fff',21);
    line(c,[[493,633],[787,633]],ink,5);
    line(c,[[493,633],[493+294*limit(cast.pct,0,1),633]],cast.color,4);
  }
  c.font='600 28px "Microsoft YaHei", sans-serif';
  if (c.measureText(caption).width <= 1180) {
    text(c,caption,640,671,'#fff',28,'center',1180);
  } else {
    c.font='600 23px "Microsoft YaHei", sans-serif';
    const lines=wrapText(c,caption,1180,2);
    c.fillStyle='#fff';
    c.textAlign='center';
    c.textBaseline='middle';
    if (lines.length===1) c.fillText(lines[0],640,671);
    else { c.fillText(lines[0],640,656); c.fillText(lines[1],640,686); }
  }
}

export function waveArrows(c,t,poses,origin,waves,project) {
  const visible=[];
  for (const wave of waves) {
    const f=wave.crestAt ? wave.crestAt(t) : wave.sample(t,poses);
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
