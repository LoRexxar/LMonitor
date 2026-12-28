// 由 tools/build_ptr_drills.py 从定版课堂生成。每次进入使用独立的场景状态。
import * as T from '../three.module.min.js';
import {mergeGeometries} from '../BufferGeometryUtils.js';
export function create(D) {


const B=D.boss,ids=D.tracks.map((_,i)=>i).filter(i=>i!==B);
const names=Object.fromEntries(ids.map((id,i)=>[id,'队员 '+String(i+1).padStart(2,'0')]));
const one=(a,b)=>Math.atan2(Math.sin(a-b),Math.cos(a-b));
function index(rows,t){let l=0,h=rows.length;while(l<h){let m=l+h>>1;if(rows[m][0]<=t)l=m+1;else h=m}return l-1}
const limit=(n,a,b)=>Math.max(a,Math.min(b,n));
const motion=new Map();
// 将位置插值和步态分开。跨缺测、瞬移不连线，每个有效采样时刻仍准确落在原坐标。
for(let rows of [...D.tracks,...D.adds]){
 let run=0,angle=-rows[0][3];
 const data=rows.map((p,i)=>{
  const next=rows[i+1]||p,dt=next[0]-p[0],len=Math.hypot(next[1]-p[1],next[2]-p[2]);
  const valid=dt>0&&dt<=2000&&len<=15&&!(p[4]>0&&next[4]===0);
  angle+=one(-p[3],angle);
  const m={dt,run,len:valid?len:0,valid,angle,rate:valid?len/dt:0};
  if(valid)run+=len;
  return m
 });
 // 局部单调切线，避免原地转身时位置越过端点。
 for(let i=0;i<rows.length;i++){
  let a=data[i-1],b=data[i];b.slope=[0,0,0];
  if(a?.valid&&b.valid)for(let k=1;k<=2;k++){
   let left=(rows[i][k]-rows[i-1][k])/a.dt,right=(rows[i+1][k]-rows[i][k])/b.dt;
   if(left*right>0)b.slope[k]=2*left*right/(left+right)
  }
 }
 motion.set(rows,data)
}
function raw(rows,t){
 const id=index(rows,t),i=Math.max(0,id),j=Math.min(i+1,rows.length-1),p=rows[i],q=rows[j];
 const data=motion.get(rows),m=data[i],n=data[j];
 const u=m.valid?limit((t-p[0])/m.dt,0,1):0,r=u*u*(3-2*u);
 const coord=k=>p[k]+r*(q[k]-p[k])+u*(1-u)*m.dt*((1-u)*m.slope[k]-u*n.slope[k]);
 const x=-coord(2),z=coord(1);
 return {x,z,hp:p[4],yaw:m.angle+(n.angle-m.angle)*r,run:m.run+Math.hypot(x+p[2],z-p[1]),stale:id<0||(!m.valid&&i!==j&&t>p[0]+500)||t-p[0]>2000}
}
const pose=raw;
// 用步心处的轨迹与切线建立世界坐标落脚点。以里程寻址，不依赖上一渲染帧。
const stops=new WeakMap();
function plant(p,scale,center,side){
 const rows=p.path;
 if(!rows)return null;
 const data=motion.get(rows);
 let cache=stops.get(rows);
 if(!cache){cache=new Map();stops.set(rows,cache)}
 const key=Math.round(center*1e4)*10+(scale===1?1:4)+side;
 let target=cache.get(key);
 if(!target){
  let l=0,h=data.length;
  while(l<h){const m=l+h>>1;if(data[m].run<=center)l=m+1;else h=m}
  const j=l-1,m=data[j];
  if(!m?.len)return null;
  let a=rows[j][0],b=a+m.dt;
  for(let k=0;k<12;k++){
   const t=(a+b)/2;
   if(raw(rows,t).run<center)a=t;else b=t
  }
  const mid=(a+b)/2,here=raw(rows,mid),first=raw(rows,mid-62),last=raw(rows,mid+62);
  const yaw=Math.atan2(last.x-first.x,last.z-first.z);
  target={x:here.x+scale*(side*.196*Math.cos(yaw)+.067*Math.sin(yaw)),z:here.z+scale*(.067*Math.cos(yaw)-side*.196*Math.sin(yaw))};
  cache.set(key,target)
 }
 const dx=(target.x-p.x)/scale,dz=(target.z-p.z)/scale,c=Math.cos(p.yaw),s=Math.sin(p.yaw);
 if(dx*dx+dz*dz>1.1)return null;
 return [dx*c-dz*s-side*.196,dx*s+dz*c-.067]
}
function actorPose(rows,t){
 const a=raw(rows,t-105),b=raw(rows,t),c=raw(rows,t+105);
 b.speed=b.stale?0:limit((c.run-a.run)/1.46,0,1);
 b.yaw+=(one(a.yaw,b.yaw)+one(c.yaw,b.yaw))*.28;
 if(rows!==D.tracks[B]&&b.speed>.001){
  b.path=rows;
  const dx=c.x-a.x,dz=c.z-a.z;
  if(Math.hypot(dx,dz)<Math.max(.004,(c.run-a.run)*1.15)){
   // 下身随实际行进方向，胸甲保留一部分日志朝向。原地时完整保留记录。
   const turn=one(Math.atan2(dx,dz),b.yaw),w=limit(b.speed*5,0,1);
   b.twist=-limit(turn,-.66,.66)*w;
   b.yaw+=turn*w;
   const prev=Math.atan2(b.x-a.x,b.z-a.z),next=Math.atan2(c.x-b.x,c.z-b.z);
   if(Math.hypot(b.x-a.x,b.z-a.z)>.035&&Math.hypot(c.x-b.x,c.z-b.z)>.035)b.lean=-limit(one(next,prev),-.65,.65)*b.speed*.31
  }
 }
 return b
}
const castList=D.casts;
function cur(t,actor=null){return castList.find(([a,b,q,v,u,mode])=>a<=t&&t<b&&(actor===null||u===actor&&mode!=='点名'))}
const chiefs=[0,...Array.from({length:D.count-1},(_,i)=>31+i)];
const unit=(i,t)=>pose(i<31?D.tracks[i]:D.adds[i-31],t);
function live(j,t){
 if(D.key===77&&j===31&&t<D.adds[0][0][0])return false;
 if(D.key===77&&j===0&&t>=D.revive[0]&&t<D.revive[1])return false;
 return true
}
function enemy(t,who=-1){
 const p=who<0?null:unit(who,t);
 let near=Infinity,best;
 let pool=chiefs;if(D.casts.some(([a,b,q])=>q===1299526&&t>=a&&t<b))pool=[33];
 if(D.key===78&&t>D.split[0]&&t<D.split[1])pool=t<D.adds[5][0][0]?[34,35]:[36,37,38,39];
 for(const j of pool){if(!live(j,t))continue;let e=unit(j,t),d=(p?Math.hypot(e.x-p.x,e.z-p.z):0)+(e.hp<=0?200:0);
 if(d<near){near=d;best=e}}
 return best||unit(0,t)
}
const bossLabel=t=>D.name;
const origin=()=>({x:0,z:0,yaw:0,y:0,dy:0,vx:0,vz:0,speed:0,run:0,lean:0,land:0,buffer:0});
function onFloor(x,z){
 const hit=P=>{
  let inside=false;
  for(let i=0,j=P.length-1;i<P.length;j=i++){
   let [a,b]=P[j],[u,v]=P[i];if((b>z)!==(v>z)&&x<(u-a)*(z-b)/(v-b)+a)inside=!inside
  }return inside
 };
 return ([D.map.area,...D.map.bridges,...D.map.pads].some(hit)&&!D.map.holes.some(hit))||D.key===78&&Math.abs(z)<14&&Math.abs(x)<85
}
function move(p,dx,dz,yaw,dt){
 const len=Math.hypot(dx,dz),input=limit((len-.09)/.91,0,1);
 const heading=Math.atan2(dx,dz)+yaw;
 const turn=one(heading,p.yaw),ground=p.y<=0;
 const response=1-Math.exp(-dt*(ground?(input?23:33):12));
 p.vx+=(Math.sin(heading)*input*8-p.vx)*response;
 p.vz+=(Math.cos(heading)*input*8-p.vz)*response;
 if(input)p.yaw+=one(Math.atan2(p.vx,p.vz),p.yaw)*(1-Math.exp(-dt*31));
 p.lean+=(limit(-turn*.23,-.29,.29)*input-p.lean)*(1-Math.exp(-dt*13));
 const ox=p.x,oz=p.z;
 p.x+=p.vx*dt;p.z+=p.vz*dt;
 if(!onFloor(p.x,p.z)&&onFloor(ox,oz)){
  if(onFloor(ox,p.z))p.x=ox;
  else if(onFloor(p.x,oz))p.z=oz;
  else{p.x=ox;p.z=oz}
 }
 const actual=Math.hypot(p.x-ox,p.z-oz);
 if(ground)p.run+=actual;
 p.speed=limit(actual/(8*dt),0,1);
 p.land=Math.max(0,p.land-dt*5);
 if(ground&&p.buffer>0){p.dy=9.6;p.buffer=0;p.land=0}
 p.buffer=Math.max(0,p.buffer-dt);
 p.y+=p.dy*dt-13*dt*dt;p.dy-=26*dt;
 if(p.y<=0){if(!ground)p.land=1;p.y=0;p.dy=0}
}



const pi=Math.PI,tau=2*pi,V=T.Vector3;
const clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x)), mix=(a,b,u)=>a+(b-a)*u;
function group(p,x=0,y=0,z=0){let o=new T.Group();p.add(o);o.position.set(x,y,z);return o}
const matte=new T.MeshPhongMaterial({vertexColors:true,flatShading:true,specular:0x342826,shininess:10,side:T.DoubleSide}),lit=new T.MeshBasicMaterial({vertexColors:true,side:T.DoubleSide});
function batch(p){
 const parts=[[],[]];
 function put(g,c,x,y,z,sx,sy,sz,rx=0,ry=0,rz=0,light=0){
  if(g.index)g=g.toNonIndexed();g.deleteAttribute('uv');
  g.scale(sx,sy,sz);g.applyMatrix4(new T.Matrix4().makeRotationFromEuler(new T.Euler(rx,ry,rz,'YXZ')));g.translate(x,y,z);
  const a=new Float32Array(g.attributes.position.count*3),color=new T.Color(c);
  for(let i=0;i<a.length;i+=3)color.toArray(a,i);
  g.setAttribute('color',new T.BufferAttribute(a,3));parts[light].push(g)
 }
 const box=(...a)=>put(new T.BoxGeometry(),...a);
 const gem=(...a)=>put(new T.OctahedronGeometry(),...a);
 const rock=(...a)=>put(new T.DodecahedronGeometry(1,0),...a);
 const drum=(c,x,y,z,r1,r2,h,n=8,rx=0,ry=0,rz=0,l=0)=>put(new T.CylinderGeometry(r1,r2,h,n),c,x,y,z,1,1,1,rx,ry,rz,l);
 const ring=(c,x,y,z,r,t,rx=0,l=0)=>put(new T.TorusGeometry(r,t,5,64),c,x,y,z,1,1,1,rx,0,0,l);
 function tri(c,a,b,d,l=0){let g=new T.BufferGeometry();g.setAttribute('position',new T.Float32BufferAttribute([...a,...b,...d],3));g.computeVertexNormals();put(g,c,0,0,0,1,1,1,0,0,0,l)}
 function done(){parts.forEach((arr,i)=>{if(!arr.length)return;let geo=mergeGeometries(arr);let m=new T.Mesh(geo,i?lit:matte);p.add(m);for(let g of arr)g.dispose();arr.length=0})}
 return {box,gem,rock,drum,ring,tri,done}
}
let dot;
function glow(p,c,x,y,z,size,opacity=.6){
 if(!dot){let q=document.createElement('canvas');q.width=q.height=96;let ctx=q.getContext('2d'),gr=ctx.createRadialGradient(48,48,0,48,48,48);for(let [r,a]of [[0,1],[.09,.75],[.24,.32],[.5,.105],[1,0]])gr.addColorStop(r,'rgba(255,255,255,'+a+')');ctx.fillStyle=gr;ctx.fillRect(0,0,96,96);dot=new T.CanvasTexture(q)}
 let s=new T.Sprite(new T.SpriteMaterial({color:c,map:dot,blending:T.AdditiveBlending,transparent:true,opacity,depthWrite:false}));
 s.position.set(x,y,z);s.scale.set(size,size,1);p.add(s);return s
}
// 在模型局部坐标上着色，石斑随每一块护甲运动。
matte.onBeforeCompile=s=>{
 s.vertexShader='varying vec3 localPoint;\n'+s.vertexShader.replace('#include <begin_vertex>','#include <begin_vertex>\nlocalPoint=position;');
 s.fragmentShader='varying vec3 localPoint;\n'+s.fragmentShader.replace('#include <color_fragment>',`#include <color_fragment>
 vec3 px=floor(localPoint*13.31);
 float v=fract(sin(dot(px,vec3(51.011,37.26,82.37)))*4573.19);
 diffuseColor.rgb*=.78+.36*v+.23*step(.94,v);
 `)
};
const iron=0x433d42,dark=0x231e25,mid=0x615454,rim=0x997463,brass=0xbe8050,flame=0xff5312,coal=0x17141a;
// 祭司、外场回响使用相同骨架，分别用长袍和轮盘区分轮廓。
function titan(p,echo=false){
 const root=group(p),body=group(root,0,4.2),head=group(body,0,2.27),legs=[],arms=[];
 const ink=0x15172b,teal=echo?0x8a3d45:0x483b88,shade=echo?0x381e32:0x131d46;
 const gold=echo?0xf78c48:0xdca350,wire=0xffda84,light=echo?0xff7126:0x32fcd1,ivory=echo?0xffffab:0xdbffec;
 let b=batch(body);const q=(...v)=>b.box(...v);
 if(!echo){
  b.drum(ink,0,-2.81,0,1.04,1.73,2.38,10);
  for(let i=0;i<14;i++){
   const a=i*tau/14,s=Math.sin(a),c=Math.cos(a);
   q(i%2?0x413071:0x25245e,s*1.59,-2.82,c*1.59,.73,2.4,.26,-.26,a);
   q(i%3?gold:light,s*1.89,-3.9,c*1.89,.81,.13,.27,-.26,a);
   b.gem(light,s*1.77,-3.22,c*1.77,.1,.49,.14,-.26,a,0,1)
  }
 }
 b.drum(shade,0,.07,0,echo?1.66:1.25,.94,2.64,8);
 b.drum(ink,0,-1.55,0,.99,1.86,1.45);
 b.drum(gold,0,-.89,0,1.24,1.21,.3);
 b.drum(gold,0,1.44,0,1.43,1.65,.28);
 for(let j=0;j<8;j++){
  const a=j*pi/4;
  q(teal,Math.sin(a)*1.37,-1.68,Math.cos(a)*1.37,.84,1.49,.23,-.43,a);
  q(gold,Math.sin(a)*1.73,-2.32,Math.cos(a)*1.73,.92,.17,.2,-.43,a)
 }
 for(let s of [-1,1]){
  for(let n=0;n<4;n++){
   q(n%2?shade:teal,s*(1.05+n*.28),1.08-.35*n,.31,1.04,.57,1.66,0,0,-s*.51);
   q(gold,s*(.78+n*.2),.98-.35*n,1.21,1.04,.16,.16,0,0,s*.58)
  }
  for(let j=0;j<(echo?5:0);j++){
   const u=s*(.91+.54*j),h=4.9-j*.7;
   q(shade,u,2.5-j*.53,-1.32,.57,h,.28,-.15,0,-s*(.16+.16*j));
   q(gold,u,2.5-j*.53,-1.14,.13,h,.18,-.15,0,-s*(.16+.16*j))
  }
 }
 b.ring(gold,0,.43,1.36,.82,.16);
 b.gem(light,0,.43,1.48,.52,.9,.46,0,0,0,1);
 b.gem(ivory,0,.46,1.8,.18,.51,.16,0,0,0,1);
 b.done();const core=glow(body,light,0,.44,1.89,5.2,.7);
 const dial=group(body,0,2.56,-1.98);
 if(echo){b=batch(dial);b.ring(gold,0,0,0,2.8,.12);b.ring(light,0,0,0,2.6,.047,0,1);
 for(let j=0;j<16;j++){
  const a=j*pi/8;
  q(j%4?gold:light,3*Math.sin(a),3*Math.cos(a),0,j%4?.19:.4,j%4?.46:1.22,.28,0,0,-a,j%4?0:1)
 }
 b.done()}
 b=batch(head);q(ink,0,.12,0,1.75,1.93,1.3);
 for(const s of [-1,1]){
  q(teal,.79*s,.02,.42,.54,1.75,.88,0,0,-.18*s);
  q(gold,.9*s,-.33,.87,.22,1.42,.34,0,0,-.36*s);
  q(gold,s*.52,.48,.83,1.14,.24,.41,0,0,s*.36);
  q(light,s*.45,.13,.78,.62,.23,.15,0,0,s*.26,1);
  q(ivory,s*.41,.15,.86,.23,.19,.12,0,0,0,1);
  glow(head,light,s*.45,.12,.97,1.42,.66);
  for(let n=0;n<3;n++){
   q(n===0?wire:gold,s*(.81+.36*n),1.31-.28*n,.1,.27,1.68-.23*n,.43,0,0,-s*(.22+.26*n));
   b.gem(light,s*(1.02+.45*n),2.23-.47*n,.1,.15,.39,.16,0,0,-s*.3,1)
  }
 }
 if(!echo){
  // 交叠的玉石和一对侧向飘带围出祭司的月牙形高冠。
  for(let s of [-1,1]){
   for(let j=0;j<7;j++){
    const a=j*.37,xx=s*(1.05+1.24*Math.sin(a)),y= .7+.37*j;
    q(j%2?0x6143a0:0x483171,xx,y,-.51,.66,.79,.76,0,0,-s*.78*Math.cos(a));
    q(j%2?light:gold,xx,y,-.09,.54,.13,.27,0,0,-s*.78*Math.cos(a))
   }
   b.gem(ivory,1.89*s,3.37,-.51,.2,.78,.22,0,0,s*.52);
   for(let j=0;j<7;j++)q(j%3?teal:gold,(1.2+j*.1)*s,.31-j*.48,-.85,.37,.55,.33,.22,0,.24*s);
   b.gem(ivory,s*.5,-.33,.94,.17,.59,.2,-.52,0,-s*.2)
  }
  b.gem(light,0,2.19,.13,.38,.9,.36,0,0,0,1)
 }else b.gem(gold,0,-.38,.95,.32,.93,.45,-.34);
 b.gem(light,0,.94,.83,.34,.57,.27,0,0,0,1);b.done();
 for(const s of [-1,1]){
  const arm=group(body,2.04*s,1.16),fist=group(arm,0,-1.94);
  const tip=group(fist,0,-2.38,.6),heat=glow(fist,light,0,-1.94,.96,4,0);
  const band=new T.Mesh(new T.BoxGeometry(1.21,.14,1.24),new T.MeshBasicMaterial({color:light,transparent:true,depthWrite:false}));
  band.position.y=-.81;fist.add(band);arms.push({arm,fist,s,tip,heat,band});
  b=batch(arm);
  q(ink,0,-.89,0,.85,2.3,.9);q(gold,0,-1.31,0,.99,.22,1.05);
  for(let j=0;j<3;j++){
   q(j===1?gold:teal,.14*s*j,.48-.33*j,0,1.68+.23*j,.32,1.85,0,0,s*.21)
  }
  b.gem(light,.42*s,.16,.96,.32,.49,.21,0,0,0,1);
  b.done();b=batch(fist);
  q(teal,0,-.95,0,echo?1.14:.82,2.03,echo?1.2:.94);q(ink,0,-1.91,.26,1.28,.85,1.04);
  for(let y of [-.19,-.59,-1.48])q(gold,0,y,0,1.32,.19,1.29);
  for(let j=-1;j<=1;j++){
   q(wire,.43*j,-2.25,.56,.28,.71,.32,-.41);
   b.gem(light,.43*j,-2.63,.96,.18,.58,.18,-.92,0,0,1)
  }
  b.done();
  const leg=group(root,1.21*s,2.93),shin=group(leg,0,-1.27),foot=group(shin,0,-1.18);
  legs.push({leg,shin,foot,s});
  b=batch(leg);q(shade,0,-.52,0,.95,1.62,1.13);b.done();
  b=batch(shin);q(teal,0,-.49,0,1.01,1.62,1.16);q(gold,0,-.57,0,1.16,.26,1.23);
  b.gem(gold,0,0,.66,.76,.69,.39);b.done();
  b=batch(foot);q(ink,0,0,.23,1.46,.79,2.02);
  for(let i=-1;i<=1;i++)q(gold,i*.43,-.14,1.16,.33,.39,.68);b.done()
 }
 return {root,body,head,arms,legs,core,dial}
}
function knight(p,c,type,archer=false){
 let bow,nock,arrow;
 const cords=[],tip=new V(),stringEnd=new V(),alongBow=new V(),axis=new V(0,1,0);
 const root=group(p),body=group(root,0,1.07),cape=group(body,0,.58,-.28),legs=[],hands=[];
 const tunic=new T.Color(c),low=tunic.clone().multiplyScalar(.41),top=tunic.clone().multiplyScalar(1.36);
 const steel=0x8d8b8c,edge=0xd6c9b2,boot=0x392c2e,cloth=0x22212b;
 let b=batch(body),q=(...args)=>b.box(...args);
 q(cloth,0,.27,0,.64,.76,.41);q(steel,0,.39,0,.69,.49,.48);
 q(boot,0,.04,0,.73,.15,.51);q(brass,0,.04,.27,.18,.15,.06);
 q(cloth,0,.879,0,.43,.57,.48);q(steel,0,1.02,0,.53,.35,.58);q(mid,0,1.24,0,.39,.12,.42);
 q(edge,0,1.055,0,.079,.43,.64);q(dark,0,.92,.29,.47,.112,.09);
 for(let s of [-1,1]){q(steel,s*.21,.814,.06,.11,.3,.42);q(0xfcc673,s*.1,.92,.346,.095,.044,.015,0,0,0,1)}
 q(tunic,0,.602,0,.73,.15,.62);b.done();
 b=batch(cape);
 for(let k=-3;k<=3;k++){
  let len=1.14+.07*((k*k+2)%3);
  q(Math.abs(k)==3?brass:k%2?low:tunic,k*.109,-len/2,-.03*Math.abs(k%2),.114,len,.087);
  q(brass,k*.109,-len,-.04,.117,.065,.104)
 }
 q(edge,0,-.52,-.104,.1,.55,.043);q(edge,0,-.44,-.106,.36,.11,.049);b.done();
 for(let s of [-1,1]){
  const leg=group(root,s*.19,1.02),shin=group(leg,0,-.46),foot=group(shin,0,-.45),arm=group(body,s*.447,.516);
  legs.push({leg,shin,foot,s});hands.push({s,arm});
  b=batch(leg);q(cloth,0,-.23,0,.265,.52,.3);q(mid,0,-.1,0,.323,.24,.35);b.done();
  b=batch(shin);q(boot,0,-.256,0,.29,.51,.31);q(steel,0,-.09,.04,.33,.24,.39);b.done();
  b=batch(foot);q(coal,0,0,.064,.349,.17,.496);q(0x251e23,0,-.079,.067,.357,.053,.509);q(mid,0,.034,.201,.352,.12,.244);b.done();
  b=batch(arm);q(boot,0,-.32,0,.216,.79,.239);
  q(steel,0,0,0,.432,.29,.55);q(edge,0,.17,0,.33,.095,.465);q(mid,0,-.17,0,.416,.105,.5);
  q(steel,0,-.51,0,.31,.26,.336);q(boot,0,-.74,.04,.282,.23,.256);
  if(s===1&&type===0){
   q(brass,.13,-.54,.32,.124,.95,.78);
   for(let u=-2;u<=2;u++){q(steel,.23,-.55,.32+u*.183,.12,1.09-Math.abs(u)*.14,.18);q(low,.31,-.52,.32+u*.141,.083,.84-Math.abs(u)*.105,.149)}
   q(edge,.365,-.55,.32,.046,.54,.091);q(edge,.365,-.45,.32,.049,.091,.4)
  }else if(s<0&&archer){
   b.done();bow=group(arm,0,-.76,.06);b=batch(bow);
   q(0x563124,0,0,0,.144,.53,.147);
   for(const side of [-1,1]){
    q(edge,0,side*.25,0,.19,.118,.19);
    q(0x854626,0,side*.55,-.083,.114,.62,.143,-side*.27);
    q(brass,0,side*.93,-.29,.126,.44,.122,-side*.77);
    q(0x78edff,0,side*1.1,-.432,.133,.105,.13,0,0,0,1);
    const cord=group(body);cords.push(cord);
    b.done();b=batch(cord);q(0xffecbf,0,0,0,.022,1,.022,0,0,0,1);b.done();b=batch(bow)
   }
   arrow=group(body);b=batch(arrow);
   q(0xe3cc97,0,0,.65,.045,.045,1.32);q(0x92efff,0,0,1.32,.118,.13,.32,0,0,0,1);
   q(0x4487a5,0,0,.15,.14,.067,.27);
  }else if(s<0&&type>=2){
   q(0x845234,0,-.43,.135,.096,2.49,.096);q(brass,0,.72,.135,.28,.29,.28);
   const glowColor=type===3?0x67ff91:0x62caff;
   q(glowColor,0,.979,.135,.188,.36,.188,0,0,0,1);if(type===3)q(glowColor,0,1,.135,.48,.111,.136,0,0,0,1);
   glow(arm,glowColor,0,.96,.135,.99)
  }else if(type===1||s<0){
   q(brass,0,-.76,.18,.134,.41,.11);q(steel,0,-.76,.79,.1,.162,1.19);
   q(edge,0,-.81,.84,.104,.061,1.29);q(edge,0,-.777,1.516,.05,.064,.137)
  }b.done()
 }
 return {root,cape,legs,hands,body,update(t,speed,attack,height,fall,stride=0,lean=0,landing=0,twist=0,pose=null){
  // 一个周期内两次落脚。支撑时鞋底按根节点的真实位移等量反移，摆动时再收膝送脚。
  const air=clamp(height*2.8),power=clamp(speed*3.9)*(1-air),pace=stride/root.scale.x;
  const cycle=3.54,phase=pace/cycle%1,run=Math.cos(phase*tau)*power,weight=Math.sin(phase*tau)*power;
  const hop=Math.cos(phase*tau*2);
  const {draw=0,drive=0,hand=-1,cut=false,aim=0,brace=0,recoil=0,heavy=false,variant=0}=attack||{};
  const ready=(1-power)*(1-air)*(1-fall),swing=cut?drive:0,wind=cut?draw:0;
  const hip=.989-power*(.097-.059*hop)-landing*.142-.06*air-ready*(.08*draw+.088*drive+.105*brace+.022*(1+Math.sin(t*4)));
  const sway=run*.048+hand*(.08*wind-.105*swing)+ready*.023*Math.sin(t*3);
  body.position.set(sway,hip+.071+Math.sin(t*3)*.018*(1-power),-.025*speed+.21*drive-.096*draw-.18*recoil);
  body.rotation.order='YXZ';
  body.rotation.z=lean*.88-weight*.053+hand*(.12*draw-.18*drive)-brace*.18;
  body.rotation.x=.214*speed+.30*drive-.147*draw+.21*landing+.09*air+.15*brace+.071*ready-.29*recoil;
  body.rotation.y=twist+aim+weight*.222+hand*(.55*wind-.62*swing)+(!cut?.36*draw-.34*drive:0)+.34*brace;
  cape.rotation.x=.157+speed*.57+.062*Math.sin(t*4)+air*.33+hop*.068*power+.36*drive;
  cape.rotation.y=Math.sin(t*2.8)*.156-weight*.22+.35*hand*(swing-wind);
  for(const l of legs){
   const {leg,shin,foot,s}=l;
   const q=(phase+(s<0?.5:0)+.125)%1,planted=q<.25;
   const u=clamp((q-.25)/.75),lift=Math.sin(pi*u)**2;
   // 落地、支撑、蹬离及摆腿。足尖在腾空后向后卷起，着地前抬起。
   const along=planted?(.125-q)*cycle:-.4425*Math.cos(pi*u)-.205*Math.sin(tau*u);
   let dz=along*power+air*(s<0?.38:-.39)+ready*s*.17,dx=ready*s*.119;
   const up=power*lift*(.276+.112*speed+.08*Math.cos(pi*u))+air*(s<0?.34:.22);
   const vertical=hip-.106-up;
   if(pose?.path&&power&&lift<.36){
    const center=stride+(.125-q+(q>.625?1:0))*cycle*root.scale.x;
    const xy=plant(pose,root.scale.x,center,s);
    if(xy){
     const blend=power*(1-lift/.36)**2;
     dx=clamp(xy[0],-.19,.19)*blend;
     dz+=clamp(xy[1]-along,-.25,.25)*blend
    }
   }
   const y=Math.hypot(vertical,dx),side=Math.atan2(dx,vertical);
   dz=clamp(dz,-Math.sqrt(Math.max(0,.91**2-y*y)),Math.sqrt(Math.max(0,.91**2-y*y)));
   const bend=Math.acos(clamp((y*y+dz*dz-.46**2-.45**2)/(2*.46*.45),-1,1));
   const thigh=-Math.atan2(dz,y)-Math.atan2(.45*Math.sin(bend),.46+.45*Math.cos(bend));
   leg.position.set(s*.196,hip,0);
   leg.rotation.set(thigh,0,side,'ZXY');shin.rotation.x=bend;
   foot.rotation.z=-side;
   foot.rotation.x=-thigh-bend+power*lift*(.41+.81*Math.sin(tau*u))+air*.32;
   l.planted=planted&&power>.99;
  }
  for(const {s,arm} of hands){
   let x=-.26-s*weight*(.57+.15*speed)-air*.63-.07*ready*Math.cos(t*4+s);
   let y=0,z=s*(.205+.143*speed+.49*air);
   if(type<2){
    // 刀身沿局部正前方，出刀时以肩为轴斜切，副手向后平衡。
    x-=.24*ready;
    const use=s===hand?1:(type===1&&heavy&&variant===0?.86:0);
    x+=use*(-(.62+variant*.28)*wind+(.24+variant*.065)*swing)+(1-use)*(.4*wind-.26*swing);
    y=s*(ready*.22+use*(1.08*wind-.99*swing));
    z+=s*use*(.4*wind+.12*swing);
    if(type===0&&s===1){
     x-=.47+.63*brace+.17*wind;y=-.59-.77*brace;z-=.13*brace
    }
    if(!cut){x-=(s===1?.65:.37)*(draw+drive);z+=s*.45*draw}
   }else if(archer){
    // 拉弦手、持弓手与弓弦使用同一组关节，移动时可以继续开弓。
    if(s===-1){
     x=-.77-.81*draw-.79*drive-.27*weight;y=.25+.11*draw;z=-.15;
     bow.rotation.set(-x,.04,.15+.22*draw)
    }else{
     x=-.63-.67*draw-.39*drive+.23*weight;y=-.84-.53*draw+.62*drive;z=-.3-.26*draw+.63*drive
    }
   }else if(s===-1){
    // 法杖竖向聚能，以法杖顶端为发光锚点。另一只手向目标前送。
    x=.09+.15*weight-.48*draw+.92*drive;
    y=-.17*draw+.34*drive;z=-.04+.28*draw+.39*drive
   }else{
    x-=.12*ready+(.84+.21*variant)*draw+1.23*drive;
    y=.44*draw-.36*drive;z+=.52*draw-.28*drive
   }
   arm.rotation.set(x,y,z,'YXZ')
  }
  if(archer){
   const left=hands[0].arm,right=hands[1].arm;
   nock=stringEnd.set(0,-.74,.04).applyQuaternion(right.quaternion).add(right.position);
   const toBody=v=>v.applyQuaternion(bow.quaternion).add(bow.position).applyQuaternion(left.quaternion).add(left.position);
   const center=toBody(alongBow.set(0,0,-.435));
   const pull=clamp(draw*1.5-drive);
   nock.lerp(center,1-pull);
   for(let j=0;j<2;j++){
    const strand=cords[j];
    toBody(tip.set(0,j?1.1:-1.1,-.435));
    strand.position.lerpVectors(nock,tip,.5);
    strand.scale.y=tip.distanceTo(nock);
    strand.quaternion.setFromUnitVectors(axis,tip.sub(nock).normalize())
   }
   arrow.visible=draw>.12;
   arrow.position.copy(nock);
   arrow.quaternion.setFromUnitVectors(axis.set(0,0,1),toBody(tip.set(0,0,0)).sub(nock).normalize());
   axis.set(0,1,0)
  }
  root.rotation.z=fall*1.47
 }}
}

// 地面共享世界坐标，5 码一道。采样足迹越大，细线越淡。
const enabled={value:1};
function switchGrid(){enabled.value=1-enabled.value;return enabled.value}
const hasGrid=()=>!!enabled.value;
function floorMaterial(color,grid){
 const mat=new T.MeshLambertMaterial({color,emissive:0x080b0f});
 if(!grid)return mat;
 mat.customProgramCacheKey=()=> 'reserve-grid-5';
 mat.onBeforeCompile=s=>{
  s.uniforms.showGrid=enabled;
  s.vertexShader='varying vec2 arenaPos;\n'+s.vertexShader.replace('#include <begin_vertex>','#include <begin_vertex>\n arenaPos=(modelMatrix*vec4(position,1.0)).xz;');
  s.fragmentShader='varying vec2 arenaPos; uniform float showGrid;\n'+s.fragmentShader.replace('#include <opaque_fragment>',`
   vec2 coord=arenaPos/5.0;
   vec2 w=max(fwidth(coord),vec2(.0001));
   vec2 dist=abs(fract(coord+.5)-.5)/w;
   vec2 line=(1.0-smoothstep(vec2(0.),vec2(.86),dist))*(1.0-smoothstep(vec2(.052),vec2(.145),w));
   vec2 isMajor=1.0-step(vec2(.25),abs(fract(coord*.5+.5)-.5));
   vec2 weight=line*(.011+.008*isMajor);
   outgoingLight+=showGrid*vec3(.81,.98,1.14)*max(weight.x,weight.y);
   #include <opaque_fragment>`);
 };
 return mat;
}
const {world,zone}=(()=>{




let seed=21946;function rand(){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296}
function bitmap(w,h,draw){
 const el=document.createElement('canvas');el.width=w;el.height=h;
 const c=el.getContext('2d');
 function box(col,x,y,a,b){c.fillStyle=col;c.fillRect(Math.floor(x),Math.floor(y),Math.ceil(a),Math.ceil(b))}
 draw(c,box,w,h);let tex=new T.CanvasTexture(el);tex.colorSpace=T.SRGBColorSpace;tex.magFilter=T.NearestFilter;tex.minFilter=T.NearestMipmapLinearFilter;tex.wrapS=tex.wrapT=T.RepeatWrapping;return tex
}
function skyTexture(){
 return bitmap(2048,768,(c,box,w,h)=>{
  const g=c.createLinearGradient(0,240,0,415);
  for(const [a,b] of [[0,'#070c21'],[.57,'#103448'],[.88,'#19747b'],[1,'#12192d']])g.addColorStop(a,b);
  box(g,0,0,w,h);
  for(let j=0;j<260;j++){
   const x=rand()*w,d=rand()*120+40,y=200+rand()*65;
   box('#070d20b8',x,y,4+rand()*18,d);
   box('#060b17',x,382-rand()*30,rand()*31,95);
   if(j%4===0)box('#6efbd799',x+4,y+d,1,2)
  }
 })
}
function world(scene){
 const sky=group(scene);
 const backdrop=new T.Mesh(new T.CylinderGeometry(208,208,490,128,1,true),new T.MeshBasicMaterial({map:skyTexture(),side:T.BackSide,fog:false,depthWrite:false}));
 backdrop.renderOrder=-10;sky.add(backdrop);scene.background=new T.Color(0x102530);
 scene.fog=new T.FogExp2(({[D.key]:0x152939,41:0x2c1f44,71:0x10282b,77:0x3b1d2b,78:0x132535,50:0x382642,59:0x132923,64:0x422132,69:0x163443})[D.key],.0048);
 scene.add(new T.HemisphereLight(0xc8e7ff,0xa193ac,1.62));
 const light=new T.DirectionalLight(0xffefd7,2.03);light.castShadow=true;light.shadow.mapSize.set(1024,1024);Object.assign(light.shadow.camera,{left:-36,right:36,bottom:-36,top:36,near:1,far:109});light.shadow.camera.updateProjectionMatrix();light.shadow.bias=-.00035;light.shadow.normalBias=.03;scene.add(light,light.target);
 const edge=new T.DirectionalLight(D.colors[0],1.1);edge.position.set(-8,4,11);scene.add(edge);
 const flash=new T.PointLight(0x42ffbe,50,23,1.75);scene.add(flash);
 const env=group(scene),bld=batch(env),K=D.key,{area,bridges,pins}=D.map;
 const oldColors={[D.key]:0x152939,41:0xd4c5ff,71:0xc6e2c7,77:0xffc1a4,78:0xb0e1dd,50:0xdbc9fa,59:0xc4d8a3,64:0xffdda1,69:0x9dcbf4}[K],brass=0xb38d57,lightgold=0xffdf94;
 const stone=0x303948,slate=0x202532,sea=0x60eab6;

 // 世界坐标按码铺砖，各房间不挤压材质，局部转角跟随建筑。
 const angle={[D.key]:0,41:0,71:Math.PI/6,77:0,78:Math.PI/4,50:.505,59:.49,64:0,69:-.495}[K];
 function face(points,y,col,rot=angle,unit=56){
  const shape=new T.Shape(points.map(([x,z])=>new T.Vector2(x,-z)));
  if(points===area)for(const H of D.map.holes)shape.holes.push(new T.Path(H.map(([x,z])=>new T.Vector2(x,-z))));
  const geo=new T.ShapeGeometry(shape).rotateX(-pi/2);
  const o=new T.Mesh(geo,floorMaterial(col,y<.08));o.position.y=y;o.receiveShadow=true;scene.add(o)
 }
 function bar(p,q,col,width=.23,y=.02,h=.038,lit=0){
  const [x,z]=p,[u,v]=q;
  bld.box(col,(u+x)/2,y,(v+z)/2,width,h,Math.hypot(u-x,v-z)+width*.28,0,Math.atan2(u-x,v-z),0,lit)
 }
 const rad=(r,a,x=0,z=0)=>[x+r*Math.cos(a),z+r*Math.sin(a)];
 const ngon=(n,r,a=0,x=0,z=0)=>Array.from({length:n},(_,i)=>rad(r,a+i*tau/n,x,z));
 const resize=(P,s)=>P.map(([x,z])=>[x*s,z*s]);
 function rail(P,...args){P.forEach((p,i)=>bar(p,P[(i+1)%P.length],...args))}
 function pylon([x,z],h=8,c=sea,w=1){
  const a=Math.atan2(x,z);
  for(const [y,height,r,color] of [[.1,2.7,3.45,slate],[1.7,.7,3.12,brass],[h*.5+1,h-1.65,2.38,stone],[h+1,.76,2.74,brass],[h+1.67,.65,2.99,slate]]){
   bld.drum(color,x,y,z,r*w,r*w,height,8,0,a)
  }
  for(let s of [-1,1])bld.box(0x536066,x+s*2*w*Math.cos(a),h*.5+1,z-s*2*w*Math.sin(a),.75*w,h,2*w,0,a);
  bld.gem(c,x,h+3.44*w+.96,z,1.14*w,2.94*w,1.14*w,0,a,0,1);
  bld.gem(0xffefaa,x,h+3.55*w+.96,z,.72*w,1.5*w,1.34*w,0,a,0,1);
  glow(scene,c,x,h+3*w+1,z,9*w,.72)
 }
 // 台底、外廊与发光的低洼区域使用独立几何。
 face(ngon(48,228),-8.1,0x090d12,0,90);
 const moat={[D.key]:D.map.radius+32,41:87,71:186,77:140,78:173}[K];
 const pool=new T.Mesh(new T.CylinderGeometry(moat,moat,1,K===64?8:64),new T.MeshBasicMaterial({color:K===41?0x101a2c:0x0d231f}));
 pool.position.y=-2.65;scene.add(pool);
 for(let i=0;i<38;i++){
  const a=tau*i/38,r=moat+9+rand()*13,h=14+rand()*20;
  if(bridges.some(B=>{
   const [u,v]=B.reduce((p,q)=>Math.hypot(...p)>Math.hypot(...q)?p:q);
   return (u*Math.sin(a)+v*Math.cos(a))/Math.hypot(u,v)>.951
  })){
   bar(rad(moat*.85,pi/2-a),rad(moat*1.6,pi/2-a),0x1e2834,moat*.21,-1.56,2.9);
   continue
  }
  bld.box(i%2?0x1d2634:0x192437,r*Math.sin(a),h/2-9,r*Math.cos(a),23,h,20,0,a);
  for(let j=0;j<3;j++)bld.box(0x354053,r*Math.sin(a),h-9-j*7.5,r*Math.cos(a),21,1.15,22,0,a);
  if(i%3===1)pylon(rad(r-10,pi/2-a),h*.75,D.colors[0],1.67);
  if(i%2===0)bld.box(0x47a593,(r-11)*Math.sin(a),h*.5-6,(r-11)*Math.cos(a),.42,h*.75,.38,0,a,0,1)
 }

 const tint={2902:0x203447,2903:0x32233e,2904:0x43372b,2905:0x152939,2906:0x39323e,2907:0x152e30,2908:0x262442,2909:0x301e39,2910:0x3c3030,41:0x192336,50:0x282538,59:0x1c2e2c,64:0x2a2731,69:0x172937,71:0x1b2d30,77:0x30262a,78:0x1a2b33}[K];
 function edgeFloor(P,base,mat){
   face(P,base,mat);rail(P,0x101722,.78,base-1.84,3.60);
   rail(P,0x706951,.32,base+.01,.035);
 }
 edgeFloor(area,0,tint);
   for(const g of D.guns||[]){
    const x=g.x,z=g.z;
    edgeFloor([[x-6,-68],[x+6,-68],[x+6,z],[x-6,z]],.13,0x39414c);
    edgeFloor(ngon(10,9,0,x,z),.22,0x545269);
    for(let i=-65;i<47;i+=6)bar([x-6,i],[x+6,i],0x917a51,.2,.15,.09);
    for(let s of [-1,1])bar([x+s*6,-68],[x+s*6,z],0xf5bf67,.4,.18,.12)
   }

 for(let j=0;j<2;j++){
  const a=j*tau/2,r=80;
  bar(rad(r*.78,a),rad(r*.94,a),5622527,.18,.024,.025);
  bar(rad(r*.86,a-.034),rad(r*.86,a+.034),brass,.2,.027,.02)
 }
 rail(resize(area,.95),5622527,.13,.022,.025);

 for(const h of D.map.holes||[])rail(h,0x407e81,.6,.06,.13);
 for(const p of D.map.pads||[])edgeFloor(p,.016,tint);
 for(const p of bridges)edgeFloor(p,.041,0x263038);
 if(K===41){
  for(let i=0;i<5;i++)bld.drum(0x102538,0,-2+.38*i,0,2+i*1.2,2+i*1.2,.42,32);
  bld.ring(0x7ae7d8,0,.1,0,8,.145,pi/2,1);glow(scene,0x48bccc,0,.1,0,19,.45)
 }
 if(K===59){
  for(const [x,z]of pins){const basin=ngon(12,6.8,0,x,z);face(basin,.087,0x2f5447);rail(basin,0x738b75,.45,.1)}
 }else if(K!==64){
  pins.forEach((p,i)=>pylon(p,K===71?12:7,K===50?i%2?0xe16e7a:0x56d9af:5622527,.76));
 }
 bld.done();
 for(const part of env.children){
  part.material=part.material.clone();
  if(!part.material.isMeshPhongMaterial)continue;
  part.material.onBeforeCompile=shader=>{
   shader.fragmentShader=shader.fragmentShader.replace('#include <clipping_planes_fragment>','#include <clipping_planes_fragment>\nif (gl_FragCoord.w>0.043 && vViewPosition.y*(-viewMatrix[1][1])+vViewPosition.x*(-viewMatrix[1][0])+vViewPosition.z*(-viewMatrix[1][2])+cameraPosition.y>1.) discard;')
  }
 }
 scene.fog.density=.0027;
 const dust=group(scene);
 return {sky,flash,dust,env,light}
}
let shadowTex;
function shadow(scene,w,d){
 if(!shadowTex){let q=document.createElement('canvas');q.width=q.height=128;let c=q.getContext('2d');let f=c.createRadialGradient(64,64,0,64,64,64);
 f.addColorStop(0,'#010618e8');f.addColorStop(.44,'#00081a91');f.addColorStop(1,'#01081e00');c.fillStyle=f;c.fillRect(0,0,128,128);shadowTex=new T.CanvasTexture(q)}
 const m=new T.Mesh(new T.PlaneGeometry(w,d),new T.MeshBasicMaterial({map:shadowTex,transparent:true,depthWrite:false}));m.rotation.x=-pi/2;m.renderOrder=1;scene.add(m);return m
}
// 仅绘制视觉投影。局部 +Z 为正前方。
function zone(scene){
 const material=new T.ShaderMaterial({transparent:true,depthWrite:false,side:T.DoubleSide,uniforms:{tint:{value:new T.Color(0xff651c)},type:{value:0},prog:{value:0},alpha:{value:1},halfArc:{value:.56},spin:{value:0}},
 vertexShader:'varying vec2 v;void main(){v=vec2(position.x,-position.y);gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}',
 fragmentShader:`varying vec2 v;uniform vec3 tint;uniform float type,prog,alpha,halfArc,spin;
 float line(float x,float k){return 1.-smoothstep(k,k+.006,abs(x));}
 void main(){
 vec2 pixel=floor(v*110.+.5)/110.;float r=length(pixel),a=atan(pixel.x,pixel.y);if(r>1.)discard;
 float edge=line(r-.982,.008)+line(r-.918,.002)*.72;
 float shine=exp(-abs(r-.98)*24.);float p=0.;float fill=0.;
 if(type<.5){
 p=edge+line(r-.745,.002)*.47+line(r-prog*.92,.01)*.8;
 p+=max(0.,cos(a*12.+spin)) * line(r-.861,.036)*.45;
 p+=line(r-.6-abs(sin(a*4.+spin*.26))*.18,.003)*.67;
 fill=.14+.42*shine+.075*cos(r*52.-spin*6.);
 }else if(type<1.5){
 float side=(halfArc-abs(a))*r;if(side<0.)discard;
 p=edge+line(side,.006)+line(r-prog*.95,.007);
 p+=line(r-.82,.002)*.67+line(abs(a)*.45-abs(r-.74),.005)*.8;
 fill=.47+shine*.46+.15*prog+exp(-side*24.)*.34;
 }else if(type<2.5){
 p=edge+line(r-.83,.034);float s=abs(sin(a*2.+spin*.5));p+=step(r,.91)*step(.55,r)*step(s,(r-.55)*.6);
 fill=shine*.72;
 }else if(type<3.5){p=line(r-.95,.017)+line(r-.87,.012);fill=shine*.65;}
 else if(type<4.5){
   float x=abs(v.x);if(x>.054||v.y<0.)discard;
   p=step(.049,x)+step(.87,fract(v.y*9.+x*5.-spin*2.))*.76;
   fill=.31+.23*prog;
 }else if(type<5.5){
   float rays=abs(fract(a*1.90986+.5)-.5);
   p=edge+line(r-.83,.005)+line(r-prog*.97,.012);
   p+=step(.77,r)*step(r,.9)*step(rays,.06);
   fill=.11+.42*shine+.26*smoothstep(.84,.96,prog);
 }else if(type<6.5){
   float rays=abs(fract(a*1.27324+.5)-.5);
   p=line(r-.96,.016)+line(r-.77,.009)+step(.7,r)*step(rays,.04)+line(r-(1.-prog)*.9,.01);
   fill=.18+.32*shine;
 }else if(type<7.5){
   float cracks=abs(fract(a*2.387+sin(r*31.+floor(a*4.))*.083)-.5);
   p=line(r-.97,.013)+step(cracks,.013+.044*(1.-r))*smoothstep(.05,.25,r);
   fill=exp(-cracks*19.)*.51;
 }else if(type>9.5){
   float pattern=sin(12.*v.x+spin)*cos(11.*v.y+spin*.67)+.65*sin(17.*(v.y+v.x)-spin*.75);
   float border=.926+.034*pattern;
   if(r>border)discard;
   p=line(r-border+.035,.014)*.45;
   vec3 rgb=tint*(.48+.145*pattern+.35*smoothstep(.7,1.,r))+tint*p;
   gl_FragColor=vec4(rgb,alpha*(.85+.12*sin(r*9.+spin)));
   #include <colorspace_fragment>
   return;
   }else if(type>8.5){
   float f=a*3.+r*9.-spin*2.1;
   float bands=.5+.5*sin(f+sin(3.*a+spin)*.5);
   float w=.5+.5*cos(a*5.+r*14.-spin*2.9);
   float mist=pow(bands,3.)*.68+.32*pow(w,3.);
   vec3 dark=vec3(.002,.019,.035),shineColor=vec3(.018,1.,.63);
   float rim=line(r-.961,.01)*.9+line(r-.89,.013)*.4;
   float tail=pow(max(0.,cos(a+spin*1.6)),6.);
   vec3 rgb=mix(dark,tint,.06+.6*mist)+shineColor*(rim*(.44+tail)+mist*.21+shine*.28);
   gl_FragColor=vec4(rgb,(.72+.21*shine)*alpha);
   #include <colorspace_fragment>
   return;
 }else{
   float s=abs(cos(a*3.+spin*.65));
   p=line(r-.92,.011)+line(r-.25-s*.44,.008)+line(r-.79,.004);
   fill=.12+.4*shine;
 }
 gl_FragColor=vec4(mix(tint,vec3(1.,.95,.63),min(1.,p*.59)),clamp(p+fill,0.,1.)*alpha);
 #include <colorspace_fragment>
 }`});
 const root=new T.Mesh(new T.PlaneGeometry(2,2).rotateX(-pi/2),material);
 material.vertexShader=material.vertexShader.replace('position.x,-position.y','position.x,position.z');
 root.renderOrder=3;root.visible=false;scene.add(root);
 return {root,show(x,z,r,type,color,progress,spin,y=.055,angle=0,opacity=1,arc=.56){
  root.position.set(x,y,z);root.scale.setScalar(r);root.rotation.y=angle;root.visible=true;
  const u=material.uniforms;u.type.value=type;u.tint.value.set(color);u.alpha.value=opacity;u.prog.value=progress;u.spin.value=spin;u.halfArc.value=arc
 }}
}

return {world,zone}})();
if (D.key===2902) {



const ice=0x5ceaff,gold=0xffcf60,hot=0xff5934;
const notes=[[303666, 304966, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [302489, 303789, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [301606, 302906, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [314547, 315847, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [300723, 302023, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [300011, 301311, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [268350, 269650, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [269840, 271140, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [279201, 280501, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [266450, 267750, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [264475, 265775, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [242417, 243717, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [233149, 234449, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [242709, 244009, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [242669, 243969, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [230602, 231902, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [231895, 233195, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [118527, 119827, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [115499, 116799, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [104945, 106245, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [68583, 69883, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [67225, 68525, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [66194, 67494, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [68430, 69730, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [45333, 46633, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [47201, 48501, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [41973, 43273, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [33435, 34735, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [32499, 33799, "晶簇读条被打断", "爆炸后果为手册风险，本次未引爆", 6553548], [31382, 32682, "晶簇被击杀 · 爆炸中止", "爆炸后果为手册风险，本次未引爆", 6553548], [296807, 297907, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [262847, 263947, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [228674, 229774, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [97655, 98755, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [64023, 65123, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [63493, 64593, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [29965, 31065, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [29457, 30557, "震颤 · 位置示意", "治疗照顾近墙队员", 16759381], [286124, 290224, "青色共鸣 · 粉色碎裂", "按日志来源分型 · 配色示意", 7733213], [252120, 256220, "青色共鸣 · 粉色碎裂", "按日志来源分型 · 配色示意", 7733213], [218139, 222239, "青色共鸣 · 粉色碎裂", "按日志来源分型 · 配色示意", 7733213], [87018, 91118, "青色共鸣 · 粉色碎裂", "按日志来源分型 · 配色示意", 7733213], [52993, 57093, "青色共鸣 · 粉色碎裂", "按日志来源分型 · 配色示意", 7733213], [19012, 23112, "青色共鸣 · 粉色碎裂", "按日志来源分型 · 配色示意", 7733213], [389846, 391996, "碎裂坠击 · 首领落地", "避开冲击，重新靠近坦克", 16758336], [184115, 186265, "碎裂坠击 · 首领落地", "避开冲击，重新靠近坦克", 16758336], [367482, 375476, "光耀洪流 · 空中引导", "宝珠轨迹示意 · 红圈为实测命中", 6679039], [347648, 355648, "光耀洪流 · 空中引导", "宝珠轨迹示意 · 红圈为实测命中", 6679039], [168970, 176981, "光耀洪流 · 空中引导", "宝珠轨迹示意 · 红圈为实测命中", 6679039], [149512, 157503, "光耀洪流 · 空中引导", "宝珠轨迹示意 · 红圈为实测命中", 6679039], [3994, 5503, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [9998, 12510, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [19012, 27013, "晶体点名 · 看准方向", "稳定位置  /  远离撞点", 6619100], [27013, 28463, "晶体出手", "红色脉冲为实测命中，远离落点", 16750681], [31996, 33997, "撕裂尖刺", "留撤退路线  /  别堵回场路", 6619100], [33997, 40097, "撕裂尖刺", "爆发范围 8 码 · 裂痕只标历史位置", 16759381], [37993, 39499, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [44016, 46502, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [52993, 61006, "晶体点名 · 看准方向", "稳定位置  /  远离撞点", 6619100], [61006, 62456, "晶体出手", "红色脉冲为实测命中，远离落点", 16750681], [66003, 68014, "撕裂尖刺", "留撤退路线  /  别堵回场路", 6619100], [68014, 74114, "撕裂尖刺", "爆发范围 8 码 · 裂痕只标历史位置", 16759381], [71982, 73503, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [77997, 80494, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [87018, 95015, "晶体点名 · 看准方向", "稳定位置  /  远离撞点", 6619100], [95015, 96465, "晶体出手", "红色脉冲为实测命中，远离落点", 16750681], [99993, 102002, "撕裂尖刺", "留撤退路线  /  别堵回场路", 6619100], [102002, 108102, "撕裂尖刺", "爆发范围 8 码 · 裂痕只标历史位置", 16759381], [106003, 107507, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [112015, 114520, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [119982, 121989, "晶体回旋 · 路径示意", "观察回程  /  往侧面移", 6619100], [121989, 124589, "返回金色棱晶", "从外向内看，侧移避开回程", 7793663], [128015, 133015, "升空 · 即将分坦", "分开接怪  /  优先集火", 6619100], [133015, 140615, "分坦接红标", "拉开两只不羁，注意裂片锁定", 16749137], [146504, 149512, "光耀洪流", "保持间距  /  锁定后引开", 6619100], [165971, 168971, "光耀洪流", "保持间距  /  锁定后引开", 6619100], [180115, 184115, "碎裂坠击", "重新接怪  /  绕开残留", 6619100], [203124, 204630, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [209116, 211630, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [218139, 226148, "晶体点名 · 看准方向", "稳定位置  /  远离撞点", 6619100], [226148, 227598, "晶体出手", "红色脉冲为实测命中，远离落点", 16750681], [231111, 233110, "撕裂尖刺", "留撤退路线  /  别堵回场路", 6619100], [233110, 239210, "撕裂尖刺", "爆发范围 8 码 · 裂痕只标历史位置", 16759381], [237109, 238616, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [243089, 245600, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [252120, 260133, "晶体点名 · 看准方向", "稳定位置  /  远离撞点", 6619100], [260133, 261583, "晶体出手", "红色脉冲为实测命中，远离落点", 16750681], [265102, 267112, "撕裂尖刺", "留撤退路线  /  别堵回场路", 6619100], [267112, 273212, "撕裂尖刺", "爆发范围 8 码 · 裂痕只标历史位置", 16759381], [271124, 272591, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [277101, 279614, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [286124, 294120, "晶体点名 · 看准方向", "稳定位置  /  远离撞点", 6619100], [294120, 295570, "晶体出手", "红色脉冲为实测命中，远离落点", 16750681], [299119, 301113, "撕裂尖刺", "留撤退路线  /  别堵回场路", 6619100], [301113, 307213, "撕裂尖刺", "爆发范围 8 码 · 裂痕只标历史位置", 16759381], [305123, 306646, "碎骨重击", "轮换到最后  /  集中首领", 6619100], [311128, 313610, "裂地践踏", "拉出旧地面  /  保留中场", 6619100], [319123, 321123, "晶体回旋 · 路径示意", "观察回程  /  往侧面移", 6619100], [321123, 323723, "返回金色棱晶", "从外向内看，侧移避开回程", 7793663], [327157, 332146, "升空 · 即将分坦", "分开接怪  /  优先集火", 6619100], [332146, 339746, "分坦接红标", "拉开两只不羁，注意裂片锁定", 16749137], [344639, 347648, "光耀洪流", "保持间距  /  锁定后引开", 6619100], [364477, 367482, "光耀洪流", "保持间距  /  锁定后引开", 6619100], [385848, 389846, "碎裂坠击", "重新接怪  /  绕开残留", 6619100], [408844, 410359, "碎骨重击", "轮换到最后  /  集中首领", 6619100]];
const iceBoss=D.key===2902;
const lift=t=>Math.max(0,...D.air.map(([a,b])=>clamp((t-a)/1150)*clamp((b-t)/1250)));
function design(scene,i){
 const role=D.npcs[i],id=i?i+30:0;
 const rig=role===2?null:titan(scene,role===1),root=rig?.root||group(scene);
 const b=batch(rig?.body||root);
 if(!rig){b.gem(ice,0,1,0,.95,1.52,.89,0,0,0,1);for(let s of [-1,1])b.gem(gold,s*.71,1,-.2,.42,.9,.51,0,0,-s*.65);glow(root,ice,0,1,0,3)}
 else for(let s of [-1,1])for(let j=0;j<3;j++)b.gem(j===1?gold:ice,s*(1+j*.37),2.24-j*.22,-1,.58,2.24-j*.21,.6,-.38,0,-s*(.22+j*.26),1);
 if(iceBoss&&role<2){b.gem(i?0xff202a:0xffc311,0,5.65,0,.95,1.48,.95,0,0,0,1);glow(rig.body,i?0xff1626:0xffbf11,0,5.65,0,4,.68)}
 b.done();
 return (t,mark,G)=>{
  const p=unit(id,t),u=t*.001;
  root.visible=!p.stale&&p.hp>0&&t<D.dead[i];if(!root.visible)return null;
  const y=i?0:lift(t)*6;
  root.position.set(p.x,y,p.z);root.rotation.y=p.yaw;
  root.scale.setScalar(role===1?.62:1);
  if(!rig){root.position.y=.67+.24*Math.sin(u*6+i);root.rotation.y+=u*2}
  else{
   const cast=cur(t),power=!i&&cast?clamp((t-cast[0])/700)*clamp((cast[1]-t)/220):0;
   rig.body.position.y=4.2+.11*Math.sin(u*3);
   for(const {arm,s} of rig.arms){arm.rotation.x=-.18-power*1.83+s*.21*Math.sin(u*4);arm.rotation.z=s*(.21+power*.43)}
   for(const {leg,s} of rig.legs)leg.rotation.x=s*.19*Math.sin(u*5);
   rig.dial.rotation.z=u;
  }
  if(role!==2||D.labels[i]==='爆裂晶簇')G.threats.push({id:i,role,p,h:y+[9,5.7,3][role],label:D.labels[i]});
  return root
 }
}
const pos=(i,t)=>unit(i,t);
const flight=(D.isDemo?[]:(D.marks||[])).filter(r=>r[2]===1308553&&r[3]>0).map(([a,b,q,i])=>{
 const end=D.casts.find(r=>r[2]===1308555&&a>=r[0]&&a<=r[1])?.[1]??b,p=pos(0,end),v=pos(i,end);
 const u=new V(v.x-p.x,0,v.z-p.z).normalize(),dot=p.x*u.x+p.z*u.z;
 const length=Math.sqrt(Math.max(0,56*56-p.x*p.x-p.z*p.z+dot*dot))-dot;
 const wall={x:p.x+u.x*length,z:p.z+u.z*length};
 const hit=D.hits.find(([m,j])=>m>=end&&m<end+2000&&j===i);
 const back=D.casts.find(r=>r[2]===1308615&&r[0]>end)?.[1]??Infinity;return {a,end,i,p,v,wall,back,hit:hit?.[0]||end+Math.hypot(v.x-p.x,v.z-p.z)*14}
});
function mechanics(scene,mark){
 const scars=[];
 if(iceBoss&&!D.isDemo)for(const [m,id,burst] of [...D.casts.filter(r=>r[2]===1310265).map(r=>[r[1],0,false]),...D.marks.filter(r=>r[2]===1310960&&r[3]>0).map(r=>[r[1],r[3],true])]){
  const p=pos(id,m),root=group(scene,p.x,.06,p.z),b=batch(root);
  for(let j=0;j<8;j++){
   const angle=j*2.4+m,L=1.6+j%4*.52;
   b.box(0x584044,Math.sin(angle)*L*.5,0,Math.cos(angle)*L*.5,.27,.05,L,0,angle);
   b.box(0x9c6349,Math.sin(angle)*L,.01,Math.cos(angle)*L,.15,.08,1.3,0,angle+.7)
  }
  b.done();scars.push({root,m,p,burst})
 }
 const drops=Array.from({length:26},()=>{const g=group(scene),b=batch(g);b.rock(gold,0,0,0,.88,.88,.88,0,0,0,1);b.gem(ice,0,1.75,0,.5,2.2,.5,0,0,0,1);b.done();glow(g,ice,0,0,0,5);return g});
 const paths=Array.from({length:48},()=>{
  const root=group(scene),bar=new T.Mesh(new T.BoxGeometry(1,1,1),new T.MeshBasicMaterial({transparent:true,opacity:.76}));
  root.add(bar);const obj=group(root),b=batch(obj);b.gem(ice,0,0,0,.83,1.78,.83,0,0,0,1);b.gem(gold,0,0,0,1.08,.48,1.08,0,0,0,1);b.done();glow(obj,ice,0,0,0,5);
  const fork=group(root),f=batch(fork);
  for(const side of [-1,1])f.gem(0xff76dd,side*.46,0,0,.68,2.04,.8,0,0,-side*.38,1);
  f.done();glow(fork,0xff76dd,0,0,0,5);return {root,bar,obj,fork}
 });
 return (t,poses)=>{
  for(const g of drops)g.visible=false;let used=0;
  for(const [a,b,q]of D.marks)if(q===1327559&&t>=a&&t<b){
   for(let j=0;j<6;j++){
    const f=((t-a)/1120+j/6)%1,orb=drops[used++],ang=j*2.4+(Math.floor((t-a)/1120+j/6))*.72;
    const x=poses[0].x+Math.sin(ang)*9*f,z=poses[0].z+Math.cos(ang)*9*f;
    orb.visible=true;orb.position.set(x,12-11*f*f,z);orb.scale.setScalar(.68);
   }
  }
  for(const [m,i,q]of D.damage)if(q===1327752&&t>=m-515&&t<m+320){
   const p=pos(i,m);if(p.stale)continue;
   const orb=drops[used++],f=clamp((m-t)/515);orb.visible=t<m;orb.position.set(p.x,1+f*14,p.z);orb.scale.setScalar(1);
   mark(p.x,p.z,2.7,0,t<m?gold:hot,1-f,t*.001,.1)
  }
  for(const [a,b]of D.air)if(t>=b-1000&&t<b+1450){
   const p=pos(0,b),f=clamp((t-b)/1450);
   mark(p.x,p.z,t<b?5:4+38*f,2,gold,f,t*.001,.1);
   if(t>b)for(let j=0;j<12;j++){const g=drops[used++];g.visible=true;g.scale.setScalar(.6*(1-f));g.position.set(p.x+19*f*Math.sin(j*2.4),5*Math.sin(f*Math.PI),p.z+19*f*Math.cos(j*2.4))}
  }
  for(const p of paths)p.root.visible=false;let n=0;
  function line(a,b,color,width,f=-1){
   const {root,bar,obj,fork}=paths[n++];root.visible=true;
   const dx=b.x-a.x,dz=b.z-a.z;bar.visible=width>0;bar.material.color.set(color);bar.position.set(a.x+dx*.5,.24,a.z+dz*.5);bar.rotation.y=Math.atan2(dx,dz);bar.scale.set(width,.13,Math.hypot(dx,dz));
   fork.visible=f>=0&&color===0xff76dd;obj.visible=f>=0&&!fork.visible;obj.position.set(a.x+dx*f,1.64+.48*Math.sin(f*Math.PI),a.z+dz*f);obj.rotation.y=t*.01;fork.position.copy(obj.position);fork.rotation.y=t*.002
  }
  for(const [a,b,i] of (D.boost||[]))if(t>=a&&t<b){
   const p=pos(i,t);if(!p.stale){mark(p.x,p.z,4.8,2,hot,(t-a)/(b-a),t*.001,.1);mark(p.x,p.z,3+.6*Math.sin(t*.014),0,gold,1,t*.001,.12)}
  }
  for(const {a,end,i,p,v,wall,hit,back} of flight){
   if(t<a||t>back+2600)continue;
   const special=D.crystals?.[a+':'+i]===278925,shade=special?0xff76dd:ice;
   if(t<end){if(!poses[i].stale){line(poses[0],poses[i],shade,.27);mark(poses[i].x,poses[i].z,2.3,0,shade,(t-a)/(end-a),t*.001,.1)}}
   else if(t<back){
    if(t<hit)line(p,v,shade,.39,(t-end)/(hit-end));
    else line(v,wall,shade,t<hit+650?.31:0,clamp((t-hit)/650))
   }else if(!special&&t<back+2600)line(wall,poses[0],gold,.24,(t-back)/2600);
  }
  for(const [m,i]of D.hits)if(t>=m&&t<m+650){const p=pos(i,m);mark(p.x,p.z,3.1,3,hot,(t-m)/650,t*.001,.12)}
  for(const m of D.waves)if(t>=m&&t<m+1200)for(const r of flight)if(m>r.end&&m-r.end<5000)mark(r.wall.x,r.wall.z,2+(t-m)*.022,2,gold,(t-m)/1200,t*.001,.1);
  for(const {root,m,p,burst} of scars){
   root.visible=t>=m;
   if(t>=m&&t<m+800)mark(p.x,p.z,burst?8:4,0,hot,(t-m)/800,t*.001,.1)
  }
  if(!D.isDemo){
   for(const [m,i,q] of D.damage)if(t>=m&&t<m+440&&i>0&&i<31&&!poses[i].stale&&q!==1310225)mark(poses[i].x,poses[i].z,1.72,3,q===1310268?0xff6720:hot,(t-m)/440,t*.001,.11);
   for(const [a,b,q,i,j] of D.marks)if(t>=a&&t<b&&i>0&&i<31&&!poses[i].stale){
    const p=poses[i];
    if(q===1310268)mark(p.x,p.z,1.65,3,hot,1,t*.001,.1);if(q===1310960)mark(p.x,p.z,8.0,0,gold,(t-a)/(b-a),t*.001,.1);
    if(q===1313462&&j>=31&&!pos(j,t).stale&&t<D.dead[j-30])line(pos(j,t),p,hot,.17)
   }
  }
 }
}
function plot(c,P,t){for(let i=0;i<D.adds.length;i++){const p=pos(i+31,t);if(!p.stale&&t<D.dead[i+1]){const [x,y]=P([p.x,p.z]);c.fillStyle=D.npcs[i+1]===1?'#ff973a':'#fa6657';c.fillRect(x-2,y-2,4,4)}}for(const r of flight)if(t>=r.end+1300&&t<=r.back){const [x,y]=P([r.wall.x,r.wall.z]);c.fillStyle=D.crystals?.[r.a+':'+r.i]===278925?'#ff76dd':'#8af7ff';c.fillRect(x-2,y-2,4,4)}}
function eggChart(c,w,h,poses,G,cam){
 if(D.isDemo)return;
 const t=G.time;c.save();c.font='bold 16px Microsoft YaHei';c.textAlign='center';c.textBaseline='middle';
 for(const [a,b,q,i] of D.marks)if(t>=a&&t<b&&q===1308553&&i>0&&i<31&&!poses[i].stale){
  const p=poses[i],v=new V(p.x,3.6,p.z).project(cam),x=w*(1+v.x)/2,y=h*(1-v.y)/2;
  if(x<306||x>936||y<118||y>548)continue;

  const split=D.crystals?.[a+':'+i]===278925;c.fillStyle=split?'#ff84df':'#69eaff';c.fillRect(x-23,y-11,46,22);c.fillStyle='#061423';c.fillText((split?'碎':'')+String(i).padStart(2,'0'),x,y)
 }
 const stamp=D.signals.find(([m,q,i,k])=>q===1310268&&['DAMAGE','AURA_APPLIED'].includes(k)&&t>=m&&t<m+530&&i>0);
 if(stamp){const sx=Math.round(w*0.5-96),sy=548;c.fillStyle='#29161be6';c.fillRect(sx,sy,193,29);c.fillStyle='#ffc283';c.fillText('踩地记录 · '+stamp[2]+' 号',sx+96,sy+15)}
 c.restore()
}

const flights=flight;
return {flights,world,zone,design,mechanics,knight,actorPose,unit,move,onFloor,origin,eggChart,cur};}
if (D.sim) {



const ice=0x62d9ff,gold=0xffce63,hot=0xff6441,purple=0xbd83fa,green=0x5ef9ba,iron=0x344058,black=0x1b1634;
const K=D.key,pi=Math.PI,tau=pi*2,point=(a,r,p={x:0,z:0})=>({x:p.x+r*Math.sin(a),z:p.z+r*Math.cos(a)});
const notes=D.notes;
function build(root,k){
 const core=group(root,0,3,0),b=batch(core),arms=[];
 const hue=({2903:purple,2904:gold,2905:ice,2906:gold,2907:ice,2908:hot,2909:purple,2910:hot})[k]||ice;
 const wing=[2905,2910,30].includes(k);
 if(wing){
  b.rock(k===2910?0x843838:0x274776,0,0,0,1.92,1.61,3.1);
  for(let j=0;j<6;j++){b.gem(j%2?iron:hue,0,.78-j*.22,-1-j*.91,.98-j*.11,1.51-j*.16,1.9,.65);b.box(iron,0,-.2,-j,1.4-j*.14,.67,1.2)}
  b.rock(iron,0,.57,3,1.47,1.27,1.5);b.gem(hue,0,.06,4.44,.87,.43,1.12);
 }else if(k===2907||k===2909||k===20){
  for(let j=0;j<3;j++)b.ring(j===1?hue:gold,0,1,0,2.57+j*.47,.115,j*.93,1);
  b.rock(black,0,1,0,2,2,2);b.gem(hue,0,1,1.91,1.16,1.66,.43,0,0,0,1);
  for(let j=0;j<10;j++){const a=j*tau/10;b.gem(j%2?hue:iron,3.2*Math.sin(a),1+3.2*Math.cos(a),0,.44,1.18,.46,0,0,-a)}
 }else if(k===40){
  for(let j=0;j<4;j++)b.gem(j===0?ice:purple,(j%2?1:-1)*j*.43,0,0,.93,3.5-j*.58,1,0,0,(j%2?-1:1)*j*.22);
 }else{
  for(let j=0;j<6;j++)b.drum(j%2?iron:black,0,-2.6+j*.75,0,1.1+j*.17,1.8-j*.12,.91,8,0,j*.22);
  b.rock(iron,0,2.38,0,1.39,1.53,1.38);b.gem(hue,0,2.31,1.24,1,.23,.41,0,0,0,1);
  if(k===2906){b.ring(gold,0,3.05,-.9,2.68,.17,0,1);b.drum(0xf3edc7,0,-1.2,0,1.14,2.67,3.6,12)}
  if(k===2908)for(let j=0;j<4;j++)b.drum(j%2?hot:iron,0,j*.45+3.46,0,2.3-j*.3,2.6-j*.3,.37,8)
 }
 for(let s of [-1,1]){
  const arm=group(core,1.34*s,.72,0),m=batch(arm);arms.push([arm,s]);
  if(wing){
   for(let j=0;j<6;j++){
    const x=1.72+j*1.04;
    m.tri(j%2?hue:0x536387,[0,0,1.7],[x*s,1+j*.32,2-j*.56],[(x+1.7)*s,1+j*.24,-2-j*.85]);
    m.gem(j%2?iron:hue,s*x,1+j*.27,1.97-j*.56,.93,.32,1.64,.39,-s*.62)
   }
   b.gem(gold,s*.77,1.8,2.55,.34,1.56,.4,-.55,0,-s*.36);
   b.gem(hot,s*.69,.96,4.11,.31,.27,.22,0,0,0,1)
  }else if(k===2909){
   for(let j=0;j<7;j++)m.rock(j%2?black:purple,s*(1.2+Math.sin(j*.66)),1-j*.87,-j*.37,.82-j*.082,1.1,.68)
  }else if(![20,40,2907].includes(k)){
   m.rock(iron,s*.89,.36,0,1.42,1.25,1.62);m.box(hue,s*.89,.55,.2,2.76,.4,2.91);
   m.box(black,s*1.52,-1.37,.37,1.38,3.51,1.73);m.rock(iron,s*1.55,-2.67,1,1.19,1.26,1.36);
   if(k===2904&&s===1){m.box(gold,1.66,-2.5,2, .46,.46,6);m.box(iron,1.66,-2.42,5,3.65,2.54,2.12);m.box(hot,1.66,-2.42,5,3.8,.66,2.24)}
   if(k===2903)for(let j=0;j<4;j++)m.gem(purple,s*(.41+j*.78),-2.91,2.1,.52,.76,2.19,-.23);
   if(k===2906)m.gem(gold,s*1.63,.5,.9,.31,4,.37)
  }
  m.done()
 }
 b.done();glow(core,hue,0,1,1.86,3,.42);
 return (u,power,speed)=>{
  core.position.y=3.2+.22*Math.sin(u*3)+power*.7;
  if([2907,2909,20].includes(k))core.rotation.z=u*.44;
  for(const [a,s] of arms){a.rotation.z=s*(wing?.49*Math.sin(u*4)+.25:.16+power*.54);a.rotation.x=wing?power*.72:power*1.44+s*Math.sin(u*4)*(.1+speed*.19)}
 }
}
function design(scene,i){
 const role=D.npcs[i],id=i?i+30:0,name=D.labels[i],root=group(scene);
 const shape=!i?K:/魔像|构造体/.test(name)?2904:/水晶|装置|组件/.test(name)?40:/蚀|型|分体|化身|之眸/.test(name)?20:/恐魔|影魔|钻地/.test(name)?30:/神谕|图拉扬/.test(name)?2906:10;
 const move=build(root,shape);
 return (t,mark,G)=>{
  const p=unit(id,t),old=unit(id,t-180);
  root.visible=!p.stale&&t<D.dead[i]&&(p.hp>0||D.sim);
  if(!root.visible)return null;
  const c=cur(t,id),power=c?Math.min(1,(t-c[0])/500,(c[1]-t)/220):0;
  root.position.set(p.x,0,p.z);root.rotation.y=p.yaw;
  const scale=!i?1:role===1?.69:name==='大型'?.59:name==='小型'?.27:.42;root.scale.setScalar(scale);
  move(t*.001,power,clamp(Math.hypot(p.x-old.x,p.z-old.z)));
  if(!D.sim&&(!i||role===1||name==='大型'))G.threats.push({id:i,role,p,h:scale*8,label:name});
  return root
 }
}
function plot(c,P,t){for(const g of D.guns||[]){const [x,y]=P([g.x,g.z]);c.fillStyle="#ffd066";c.fillRect(x-4,y-4,8,8)}if(D.sim)return;for(let i=0;i<D.adds.length;i++){const p=unit(i+31,t);if(!p.stale&&t<D.dead[i+1]){const [x,y]=P([p.x,p.z]);c.fillStyle='#ff9b59';c.fillRect(x-2,y-2,4,4)}}}
function eggChart(c,w,h,poses,G,cam){
 const t=G.time,labels=[];gunsHUD(labels,t,poses);
 if(D.sim){
  const row=D.chapters.find(([a,b])=>a<=t&&t<b);
  if(row&&K===2909){
   const [a,b,q]=row,f=(t-a)/(b-a);
   if(q==='暮光处决'||q==='吞噬世界之魂'){
    const hammer=q==='暮光处决',u=clamp(f/(hammer?.81:.56));
    const label=hammer?(u<1?'加速示意 · 剩余 '+Math.ceil(25*(1-u))+' 秒 · 累计伤害':'落锤 · 再结算同额伤害'):(u<1?'能量积累 · 示意':'100 能量 · 视线内灭场');
    c.save();c.fillStyle='#08142dee';c.fillRect(455,63,370,40);c.font='bold 20px Microsoft YaHei';c.textAlign='center';c.fillStyle=hammer?'#ffdf70':'#ff937d';c.fillText(label,640,89);c.fillRect(459,96,362*u,4);c.restore()
   }
   if(q==='末日'||q==='天启')labels.push([{x:9,z:6},q==='天启'?'小组分摊':'接住陨石',5])
  }
  if(row&&K===2910){
   const [a,b,q]=row,f=(t-a)/(b-a);
   if(['音波冲击','活体水晶','不谐鸣响'].includes(q)){
    labels.push([poses[f<.34?1:2],f<.34?'当前坦':'换嘲',3.5]);
    if(f<.68)labels.push([{x:15,z:-3},f<.56?'免疫':'脆弱',5])
   }
   if(['回响突袭','恶毒回响'].includes(q)&&f>=17/62)labels.push([{x:0,z:5},f<1-17/62?'残影':'回爆',3.8]);
   if(q==='净化共鸣')labels.push([{x:9,z:6},'共鸣 × '+Math.floor((t-a)/2000),8])
  }
  for(let j=0;j<D.adds.length;j++){
   const p=unit(j+31,t);if(!p.stale&&t<=D.dead[j+1])labels.push([p,D.labels[j+1],5.1])
  }
 }else{
  if(D.key===2907)for(const [a,b,q,i]of D.marks)if(t>=a&&t<b&&i>0&&i<31&&[1327119,1327136,1327159].includes(q))labels.push([poses[i],q===1327119?'合':q===1327159?'避':'散',3.23]);
  if(D.key===2905)for(const [a,b,q,i]of D.marks)if(t>=a&&t<b&&i>=31&&q===1327373)labels.push([unit(i,t),'壳壁',8]);
  if(D.key===2908)for(const [a,b,q,i,j] of D.echo){
   if(t<a||i<=0||i>30)continue;
   if(q===1321541&&t<b)labels.push([poses[i],'散',3.5]);
   if(q===1322483&&t<a+1700)labels.push([poses[i],'暗蚀',3.8]);
   if(q===1326854&&t<b)labels.push([poses[i],'禁锢',3.8]);
   if(q===1330971&&t<a+1500)labels.push([unit(i,a),'接触',5.2])
  }
  if(D.key===2908)for(const [a,b,q,i]of D.marks)if(t>=a&&t<b&&i>=31&&q===1326117)labels.push([unit(i,t),'转储',4])
 }
 c.save();c.font='bold 16px Microsoft YaHei';c.textAlign='center';c.textBaseline='middle';
 const used=[];
 for(const [p,tag,height]of labels){
  if(p.stale)continue;
  const s=new V(p.x,height,p.z).project(cam),x=w*(s.x+1)/2,y=h*(1-s.y)/2;
  if(x<306||x>w-344||y<114||y>540||used.some(([u,v])=>Math.abs(x-u)<60&&Math.abs(y-v)<24))continue;
  used.push([x,y]);const r=c.measureText(tag).width/2+6;
  c.fillStyle=tag==='散'?'#7cd6ff':tag==='合'?'#81ffb9':tag==='避'?'#fca5a5':'#ffcf76';c.fillRect(x-r,y-11,r*2,22);
  c.fillStyle='#160e21';c.fillText(tag,x,y)
 }
 c.restore()
}



function mechanics(scene,mark){
 const hammer=D.sim&&K===2909?group(scene):null;
 if(hammer){
  const h=batch(hammer);
  h.box(iron,0,-3.8,0,.64,7,.64);
  h.box(gold,0,0,0,7.6,2.9,2.9);
  for(let j of [-1,1]){h.box(iron,j*3.3,0,0,1.5,3.6,3.6);h.box(gold,j*3.35,0,0,.45,3.85,3.85)}
  h.gem(ice,0,0,1.62,1.8,2.7,1,0,0,0,1);h.done()
 }
 const guns=carriers(scene);const ghost=D.sim&&K===2910?knight(scene,0xcb77ff,2,false):null;
 if(ghost){ghost.root.traverse(o=>{if(o.isMesh)o.material=new T.MeshBasicMaterial({color:0xcc77ff,transparent:true,opacity:.69})});ghost.root.position.set(0,0,5);ghost.root.rotation.y=pi;ghost.update(0,0,null,0,0)}
 const objects=Array.from({length:90},()=>{
  const root=group(scene),mat=new T.MeshBasicMaterial({transparent:true,opacity:.82}),bar=new T.Mesh(new T.BoxGeometry(1,1,1),mat),orb=new T.Mesh(new T.OctahedronGeometry(1),mat),tip=new T.Mesh(new T.ConeGeometry(.64,1.9,5),mat);
  root.add(bar,orb,tip);return {root,bar,orb,tip,mat}
 });
 const xy=(p,r,a)=>point(a,r,p);
 return (t,poses)=>{
  let z=0;for(const o of objects)o.root.visible=false;
  function line(a,b,c,w=.25,f=-1,h=.35){
   if(z>=objects.length||!a||!b||a.stale||b.stale)return;
   const {root,bar,orb,tip,mat}=objects[z++],dx=b.x-a.x,dz=b.z-a.z;
   root.visible=true;mat.color.set(c);bar.position.set(a.x+dx/2,h,a.z+dz/2);bar.scale.set(w,.12,Math.hypot(dx,dz));bar.rotation.y=Math.atan2(dx,dz);
   tip.visible=orb.visible=f>=0;orb.position.set(a.x+dx*f,h+.22,a.z+dz*f);tip.rotation.order='YXZ';tip.rotation.set(pi/2,bar.rotation.y,0);tip.position.set(b.x,h+.1,b.z)
  }
  function ring(a,r,c,u=.9,type=0){if(a&&!a.stale)mark(a.x,a.z,r,type,c,u,t*.001,.1)}
  function wave(p,r,c,f){ring(p,r*f+.3,c,f,2)}
  const boss=poses[0],tank=poses[D.tanks[0]],origin={x:0,z:0},R=D.map.radius-6;
  const hit=(m,i,q)=>{if(i>=0&&i<31&&t>=m&&t<m+540)ring(poses[i],2,hot,(t-m)/540,3)};
  for(const [m,i,q] of D.damage)hit(m,i,q);
  const pos=i=>i<0?null:i<31?poses[i]:unit(i,t);
  for(const [a,b,q,i,j] of D.marks){
   if(t<a||t>=b||i<0)continue;
   const p=pos(i);if(!p||p.stale)continue;
   if([1327373,1308158,1315863,1327136,1327119,1335603,1335607,1321568,1322963,1319554,1319227,1305273].includes(q)){
    ring(p,q===1308158?10:q===1315863?5:q===1327373?6:2.6,q===1327119||q===1308158?green:q===1327136?ice:purple,(t-a)/(b-a));
    if([1335607,1326854].includes(q)&&j>=0)line(pos(j),p,purple,.19)
   }
  }
  for(const [a,b,q,tag,source] of D.fx){
   if(t<a||t>b)continue;
   const f=(t-a)/Math.max(1,b-a),src=pos(source)||boss;
   const near=(r,angle)=>xy(src,r,angle);
   if(tag==='冲撞'){const dest=pos(q);if(dest)ring(dest,4,green,f);continue}
   if(tag==='冲击'){wave(src,22,hot,f);continue}
   if(tag==='目标'){ring(pos(q),3,ice,f);continue}
   if(tag==='卸壳'){ring(pos(q),6,gold,1-f);continue}
   if(tag==='打断'){ring(src,5,green,f,3);continue}
   if(tag==='转场'){wave(origin,R,ice,f);continue}
   if(tag==='共鸣'){wave(src,R*.7,hot,f);continue}
   if(tag==='旋转'){for(let s of [-1,1])line(origin,xy(origin,R,f*pi+s*pi/2),hot,1.6);continue}
   if(tag==='分摊'){ring(pos(q),12,green,f);continue}
   if(tag==='弹片'){for(let j=0;j<8;j++){const p=near(R*.6,j*pi/4);f<.5?line(src,p,gold,.14,f*2):line(p,src,hot,.17,2*f-1)}continue}
   if(tag==='回响'){
    const axis=unit(0,a),rad=R*(1-Math.abs(2*f-1)),dir=f<.5?1:-1;wave(axis,R,ice,rad/R);
    for(let h=0;h<8;h++)line(xy(axis,rad-dir*2,h*pi/4),xy(axis,rad+dir*2,h*pi/4),ice,.3,.5);
    continue}
   if(tag==='脉冲'){wave(src,28,hot,f);for(let j=0;j<5;j++){const a=j*tau/5;line(near(4,a),near(15,a),hot,.32,f);line(near(22,a+.24),near(9,a+.24),green,.38,f)}continue}
   if(tag==='护盾'){ring(src,7,ice,1-f);continue}
   if(tag==='裂隙'){ring(src,4+f*6,purple,f);continue}
   if(tag==='矩阵')continue
   if(tag==='射线'){
    const target=K===2910?D.damage.find(([m,i,q])=>m>=a&&m<a+850&&i>0&&i<31&&q===1323466):null;
    const v=target&&unit(target[1],target[0]),o=unit(0,a),angle=v&&!v.stale?Math.atan2(v.x-o.x,v.z-o.z):o.yaw;
    line(o,xy(o,R*1.28,angle),hot,1.42,f,1);continue}
   if(tag==='环'){ring(src,5+f*3,gold,f);continue}
  }
  for(const track of D.objects||[]){
   const r=track.findLast(p=>p[0]<=t);if(!r||t-r[0]>2800)continue;
   const p={x:r[1],z:r[2]},u=(t-r[0])/2800;
   if(K===2904){ring(p,5,gold,u);for(let j=0;j<3;j++)line(xy(p,1,j*tau/3),xy(p,.22,j*tau/3),gold,.52,1,1+j*.64);for(let j=0;j<4;j++)line(xy(p,2,j*pi/2),xy(p,2,(j+1)*pi/2),ice,.32,-1,.6)}
   if(K===2908){ring(p,3,ice,u);line(xy(p,3,0),xy(p,3,pi),ice,.43,-1,2)}
   if(K===2905){ring(p,2,purple,u);line(p,xy(p,.1,0),purple,.7,u,1.9)}
  }
  if(K===2910&&!D.sim)for(const [m,q,i,kind]of D.signals){
   if(q!==1302891||kind!=='DAMAGE'||i<=0||i>=31||t<m||t>m+710)continue;
   const p=unit(i,m);wave(p,5,hot,(t-m)/710)
  }
  if(!D.sim){
   if(K===2904){
    for(const [m,i,q,tag]of D.objEvents)if(m<=t&&t<m+1250&&q===1334389){
     const [,x,z]=D.objects[i][0];wave({x,z},6,hot,(t-m)/1250)
    }
   }
   for(const [a,b,q,i,j] of D.marks)if(t>=a&&t<b&&i>=0){
    const p=pos(i);
    if(q===1326117&&i>=31)line(p,origin,purple,.25,((t-a)%1100)/1100,2);

    if(q===1321215)wave(p,22,gold,((t-a)%1500)/1500)
   }
   for(const [a,b,q]of D.casts){
    if(t<b||t>b+4800)continue;const u=(t-b)/4800;
    if(q===1308392&&!D.guns){const p=xy(boss,14,boss.yaw+1.5);ring(p,6,green,u);for(let j=0;j<5;j++)line(xy(p,6,j*tau/5),p,ice,.2,u,1+4*u)}
    if(q===1302849&&u>.22&&K!==2910){for(const [m,i,k] of D.damage)if(k===1302891&&m>=b&&m<b+10000&&i>0){const p=unit(i,m);if(!p.stale)ring(p,2.3,purple,u)}}
    if(q===1318509){for(const [j,l]of D.labels.entries())if(j&&['大型','小型','分体'].includes(l)){const p=pos(j+30);if(!p.stale)ring(p,l==='大型'?4:1.8,l==='大型'?green:ice,u)}}
   }
  }
  if(K===2908&&!D.sim){
   for(const [m,q,i,kind]of D.signals){
    if(q===1325258&&kind==='DAMAGE'&&t>=m&&t<m+570&&i>0&&i<31){const p=unit(i,m);for(let l=1;l<=6;l++)line(xy(p,1.24,l*2.4),p,purple,.56,-1,l*1.35)}
    if(q===1323334&&kind==='CAST_SUCCESS'&&t>=m&&t<m+1300)wave(origin,32,hot,(t-m)/1300);
   }
   for(const [m,j,q,kind]of D.objEvents)if(kind==='SPELL_AURA_APPLIED'&&m<=t&&t<m+2100){
    const v=D.objects[j].findLast(r=>r[0]<=t);
    if(v&&t-v[0]<1500)ring({x:v[1],z:v[2]},3,ice,.7)
   }
  }
  guns(t,poses,line,ring,wave);
  if(ghost){const row=D.chapters.find(([a,b])=>a<=t&&t<b);ghost.root.visible=!!row&&['回响突袭','恶毒回响'].includes(row[2])&&Math.abs((t-row[0])/(row[1]-row[0])-.5)<.5-17/62}
  if(hammer){
   const r=D.chapters.find(([a,b])=>a<=t&&t<b);
   hammer.visible=r?.[2]==='暮光处决';
   if(hammer.visible){
    const f=(t-r[0])/(r[1]-r[0]),k=clamp((f-.69)/.12)**2;
    hammer.position.set(0,13-10*k,-10);hammer.rotation.z=-.95+2.45*k;
    hammer.scale.setScalar(1-clamp((f-.89)/.11))
   }
  }
  if(D.sim)demonstrate(t,poses,ring,line,wave,xy)
 }
}

function gunIndex(g,t){return D.shots.find(([a,i,q])=>i===g&&q!==1309958&&a>=t)}
function carriers(scene){
 if(!D.guns)return ()=>{};
 const guns=D.guns.map(({x,z},i)=>{
  const root=group(scene,x,0,z),b=batch(root),barrel=group(root,0,3,0),m=batch(barrel);
  b.drum(iron,0,1,0,3.1,4,2,10);b.drum(gold,0,2,0,3.2,3.1,.4,10);
  for(const s of [-1,1])b.box(iron,s*2,3,0,.8,2.5,3);
  m.drum(black,0,0,2,1.36,1.8,7,10,pi/2);
  for(const z of [1,3.9,5.6])m.drum(gold,0,0,z,1.65,1.65,.62,10,pi/2);
  m.drum(ice,0,0,6,1,1,.26,10,pi/2,0,0,1);m.done();b.done();return barrel
 });
 const bubble=new T.Mesh(new T.SphereGeometry(1,24,12,0,tau,0,pi/2),new T.MeshBasicMaterial({color:ice,transparent:true,opacity:.23,depthWrite:false,side:T.DoubleSide}));scene.add(bubble);
 const frame=new T.LineSegments(new T.EdgesGeometry(bubble.geometry,10),new T.LineBasicMaterial({color:ice,transparent:true,opacity:.38}));bubble.add(frame);
 return (t,poses,line,ring,wave)=>{
  const boss=poses[0];bubble.visible=false;
  for(const [i,g]of D.guns.entries()){
   const last=D.shots.findLast(([m,j,q])=>m<=t&&i===j&&q!==1309958);
   const v=last&&t<last[0]+2400?unit(0,last[0]):boss;
   guns[i].rotation.order='YXZ';guns[i].rotation.set(-.18,Math.atan2(v.x-g.x,v.z-g.z),0);
   if(last&&last[2]===1309011){
    const m=D.blast?.find(([u])=>u>=last[0]&&u-last[0]<5500)?.[0];
    if(m&&t<m)line(g,{x:0,z:0},purple,.72,(t-last[0])/(m-last[0]),3);
    if(m&&t>=m&&t<m+1360)wave({x:0,z:0},58,hot,(t-m)/1360);
   }else if(last&&t-last[0]<2200){
    const f=(t-last[0])/2200;line(g,v,last[2]===1308949?ice:gold,.47,f,3);
    wave(g,5,hot,clamp(f*4))
   }
   if(D.ready.some(([a,b,j])=>j===i&&t>=a&&t<b))ring(g,5,gold,.74);
   const ready=D.ready.findLast(([a,b,j])=>j===i&&b<=t);
   if(ready&&(!last||ready[1]>last[0]))ring(g,5,green,.75)
  }
  for(const [a,b,i,q]of D.ammo)if(a<=t&&b>t){
   const p=poses[i];if(!p||p.stale)continue;
   const c=q===1309276?ice:q===1309278?gold:purple;
   ring(p,2,c,.9);
   const r=D.ready.find(([,m])=>Math.abs(m-b)<=2);
   if(r)line(p,D.guns[r[2]],c,.26,(t-a)/(b-a),1.2)
  }
  for(const [m,j]of D.blast||[])if(j>0&&j<31&&t>=m&&t<m+1020){
   const p=unit(j,m),v=poses[j];
   ring(p,2.45,hot,(t-m)/1020);
   if(!p.stale&&!v.stale&&Math.hypot(v.x-p.x,v.z-p.z)<15)line(p,v,hot,.27,1)
  }
  const inside=D.protect.filter(([a,b,i])=>a<=t&&t<b&&i>0&&i<31&&!poses[i].stale).map(r=>poses[r[2]]);
  if(inside.length){
   const x=inside.reduce((s,v)=>s+v.x,0)/inside.length,z=inside.reduce((s,v)=>s+v.z,0)/inside.length;
   bubble.visible=true;bubble.position.set(x,0,z);bubble.scale.set(12,7,12);ring({x,z},12,ice,.7,2);
   for(const v of inside)ring(v,1.35,green,.6,2)
  }
  for(const [m,i,q] of D.shots)if(q===1309958&&m<=t&&t<m+1500){wave(unit(0,m),12,gold,(t-m)/1500)}
 }
}
function gunsHUD(labels,t,poses){
 if(!D.guns)return;
 for(const [i,g]of D.guns.entries()){
  const ready=D.ready.findLast(([a,b,j])=>j===i&&a<=t),shot=D.shots.findLast(([a,j,q])=>j===i&&a<=t&&q!==1309958);
  if(!ready)continue;
  const load=D.ammo.find(([a,b])=>Math.abs(ready[1]-b)<=2);
  labels.push([g,(i?'西炮':'东炮')+' · '+(t<ready[1]?'就绪':shot&&shot[0]>ready[1]?(t<shot[0]+2300?(shot[2]===1309011?'破界发射':'发射'):'待机'):load?ammoName(load[3]):'装填'),6])
 }
 const blast=D.blast?.find(([m])=>m<=t&&t<m+1300);
 if(blast)labels.push([{x:0,z:0},'破界命中 · 击退',5]);
 for(const [a,b,i,q]of D.ammo)if(a<=t&&b>t&&i<31)labels.push([poses[i],ammoName(q),4])
}
function ammoName(q){return q===1309276?'盾筒':q===1309278?'巨型炮弹':'破界炮弹'}

function demonstrate(t,p,ring,line,wave,xy){
 const r=D.chapters.find(([a,b])=>t>=a&&t<b);if(!r)return;
 const [a,b,q]=r,f=(t-a)/(b-a),u=clamp((f-.18)*1.7),B=p[0],A={x:9,z:6},C={x:-10,z:9},E={x:0,z:5},left={x:-10,z:6},eye={x:0,z:-12};
 const bolt=(x,y,c=ice,h=1.45)=>line(x,y,c,.38,(f*3)%1,h);
 const column=(o,c)=>{for(let j=0;j<7;j++)line(xy(o,1,j),o,c,.5,-1,.3+j*.84)};
 switch(q){
 case '心灵折磨':for(let j=1;j<=4;j++)bolt(B,p[j],purple);ring(B,7,hot,f);break;
 case '险恶遮盖':case '反应堆护盾':ring(B,7,ice,1-u);for(let j=3;j<10;j++)bolt(p[j],B,q==='反应堆护盾'?purple:gold);break;
 case '饥饿啃袭':case '精神崩溃':bolt(B,p[1],hot);ring(p[1],2+f*3,hot,f);break;
 case '黑暗帝国之刃':bolt(B,p[1],hot);if(f>.42){bolt(p[11],p[1],green);bolt(p[2],B,ice)}break;
 case '坠落':for(const o of [A,left]){ring(o,8,green,u);if(u>.9)wave(o,8,ice,(u-.9)*10)}break;
 case '湮灭':column(eye,purple);line(eye,p[8],hot,f>.53?1.7:.2,u,2);ring(p[8],2,hot,f);break;
 case '弹幕射击':for(const v of p.slice(1))bolt(B,v,hot);break;
 case '蜂拥':case '光刃弹幕':case '眩光':ring(B,4,purple,f);for(let j=-2;j<=2;j++)line({x:j*2,z:-12},{x:j*2,z:24},hot,.44,(f*2)%1,1);break;
 case '视界之门':case '虚空导能器':column(C,ice);column(A,purple);ring(C,6,green,f);bolt(C,A);break;
 case '集体记忆':for(const v of [A,C,B])ring(v,3,purple,f);bolt(A,C);bolt(C,B);bolt(B,A);break;
 case '深渊倾注':ring(p[7],10,hot,f);if(f>.76)column(p[7],purple);break;
 case '永恒的终结':wave(B,32,ice,f);for(const v of p.slice(1))ring(v,1.9,green,f);break;
 case '暮光处决':{
  if(f<.81){
   for(let i=3;i<11;i++)line(p[i],B,gold,.16,(f*5+i*.26)%1,1.8);
   ring(B,5,gold,f/.81)
  }else{wave(B,32,gold,(f-.81)/.19);wave(B,22,ice,(f-.81)/.19)}
  break}
 case '吞噬世界之魂':{
  if(f<.56)for(let i=0;i<7;i++)line(xy(B,10,i*tau/7+f*4),B,purple,.32,(f*4)%1,3);
  else for(const v of p.slice(1)){
   const r=clamp((f-.56)*6),e={x:B.x+(v.x-B.x)*r*1.22,z:B.z+(v.z-B.z)*r*1.22};
   line(B,e,hot,.62,-1,1.3);if(r===1)ring(v,1.55,hot,1,3)
  }break}
 case '天启':case '末日':{
  const share=q==='天启',impact=.78;
  ring(A,share?5:3.6,green,clamp(f/impact));
  if(f<impact){
   const h=1+13*(1-(f/impact)**3);
   if(share)for(let i=3;i<=8;i++)line(p[i],A,green,.17,-1,.7);
   for(let i=0;i<5;i++)line(xy(A,1.65,i*tau/5),A,share?gold:hot,.74,.85,h+i*.4)
  }else wave(A,share?6:4,green,(f-impact)/.22);
  break}
 case '圣光新月':case '解救':case '护盾弹药筒':ring(C,7,green,u);for(let j=-4;j<=4;j++)column(xy(C,7,pi+j*.3),gold);if(q==='解救'){for(let j=0;j<4;j++)column({x:7,z:j*3},purple);if(f>.54)column(A,gold)}break;
 case '永恒细丝':ring({x:19,z:5},6,purple,.85);for(let j=-1;j<=1;j++)bolt({x:-14,z:5+j*2},{x:8,z:5+j*2},gold);break;
 case '星河披风':for(const v of p.slice(1))ring(v,7,hot,f);break;
 case '裂隙充能':ring(E,6,purple,f);bolt({x:13,z:-4},p[7],hot);break;
 case '贪噬幻影':ring(p[7],2,ice,u);bolt(f<.5?B:p[7],f<.5?p[7]:B,f<.5?purple:green);break;
 case '幽影坍缩':ring(p[7],15,purple,u);if(f>.67)wave(p[7],15,hot,(f-.67)*3);break;
 case '愤怨之焰':case '裂隙撕扯':for(const o of [A,left])ring(o,4,u>.84?green:hot,f);break;
 case '主机组件':column(A,gold);bolt(A,B,green);break;
 case '全蚀':wave(B,26,purple,u);line(B,p[1],hot,1.8,u);break;
 case '蚀变裁决':ring(p[1],6,hot,f);bolt(B,p[1],hot);if(f>.62)line(p[1],A,gold,.3,(f-.62)*2.63,3);break;
 case '恒星坍缩':ring(A,6,green,u);for(const v of p.slice(3,7))ring(v,1.2,ice,u);break;
 case '崩落':case '共鸣尖啸':for(let j=0;j<5;j++){const o=xy(B,17,(j-2)*.62);const v=clamp((f-.25-j*.1)*4);if(q==='崩落'||!v)column(o,ice);else{wave(o,7,hot,v);for(let h=0;h<5;h++)line(o,xy(o,5,h*tau/5),ice,.15,v,1+2*Math.sin(v*pi));if(v<.65)for(const ally of p.slice(1))ring(ally,1.35,hot,v)}}break;
 case '音波冲击':case '不谐鸣响':case '活体水晶':{
  const j=f<.34?1:2,d=p[j],impact={x:15,z:-3};
  if(f<.68)column(impact,f<.56?ice:hot);
  ring(d,2.4,green,.8);if(q==='不谐鸣响')ring(p[1],3,hot,1);
  if(f<.34)line(B,d,hot,.45,f/.34,1.2);
  else if(f<.68)line(B,{x:25,z:3},gold,1.5,clamp((f-.34)/.36),1.2);
  if(f>=.56){wave(impact,5,ice,(f-.56)/.44);for(let j=0;j<5;j++)line(impact,xy(impact,5,j*tau/5),ice,.15,(f-.56)/.44,1)}
  break;
 }
 case '锁定':case '净化共鸣':{const m={x:9+(q==='锁定'?f*5.7:0),z:6};
 if(q==='锁定')line(m,p[7],hot,.43,u,1.6);else{const sec=(t-a)/1000,l=Math.floor(sec/2);wave(m,18+l*3,l>1?hot:gold,sec%2/2);if(l>0)wave(m,15+l*3,hot,sec%2/2)}
 for(const v of p.slice(3,7))bolt(v,m,ice);break}
 case '俯冲轰炸':column(A,ice);ring(A,12,green,u);line(B,A,hot,.56,f);break;
 case '回响突袭':case '恶毒回响':{
  const radius=31*(1-Math.abs(2*f-1)),sign=f<.5?1:-1;
  wave(B,31,ice,radius/31);
  for(let j=-2;j<=2;j++)line(xy(B,radius-sign*2,j*.46),xy(B,radius+sign*2,j*.46),ice,.26,.5,.5);
  if(f>=17/62&&f<1-17/62)ring(E,1.9,purple,f);
  if(f>=1-17/62)wave(E,7,hot,clamp((f-1+17/62)*4));
  break;
 }
 default:throw Error('缺分镜 '+q)
 }
}

const flights=[];
return {flights,world,zone,design,mechanics,knight,actorPose,unit,move,onFloor,origin,eggChart,cur};}
if (true) {



const ice=0x62d9ff,gold=0xffce63,hot=0xff6441,purple=0xbd83fa,green=0x5ef9ba,iron=0x344058,black=0x1b1634;
const K=D.key,pi=Math.PI,tau=pi*2,point=(a,r,p={x:0,z:0})=>({x:p.x+r*Math.sin(a),z:p.z+r*Math.cos(a)});
const notes=D.notes;
function build(root,k){
 const core=group(root,0,3,0),b=batch(core),arms=[];
 const hue=({2903:purple,2904:gold,2905:ice,2906:gold,2907:ice,2908:hot,2909:purple,2910:hot})[k]||ice;
 const wing=[2905,2910,30].includes(k);
 if(wing){
  b.rock(k===2910?0x843838:0x274776,0,0,0,1.92,1.61,3.1);
  for(let j=0;j<6;j++){b.gem(j%2?iron:hue,0,.78-j*.22,-1-j*.91,.98-j*.11,1.51-j*.16,1.9,.65);b.box(iron,0,-.2,-j,1.4-j*.14,.67,1.2)}
  b.rock(iron,0,.57,3,1.47,1.27,1.5);b.gem(hue,0,.06,4.44,.87,.43,1.12);
 }else if(k===2907||k===2909||k===20){
  for(let j=0;j<3;j++)b.ring(j===1?hue:gold,0,1,0,2.57+j*.47,.115,j*.93,1);
  b.rock(black,0,1,0,2,2,2);b.gem(hue,0,1,1.91,1.16,1.66,.43,0,0,0,1);
  for(let j=0;j<10;j++){const a=j*tau/10;b.gem(j%2?hue:iron,3.2*Math.sin(a),1+3.2*Math.cos(a),0,.44,1.18,.46,0,0,-a)}
 }else if(k===40){
  for(let j=0;j<4;j++)b.gem(j===0?ice:purple,(j%2?1:-1)*j*.43,0,0,.93,3.5-j*.58,1,0,0,(j%2?-1:1)*j*.22);
 }else{
  for(let j=0;j<6;j++)b.drum(j%2?iron:black,0,-2.6+j*.75,0,1.1+j*.17,1.8-j*.12,.91,8,0,j*.22);
  b.rock(iron,0,2.38,0,1.39,1.53,1.38);b.gem(hue,0,2.31,1.24,1,.23,.41,0,0,0,1);
  if(k===2906){b.ring(gold,0,3.05,-.9,2.68,.17,0,1);b.drum(0xf3edc7,0,-1.2,0,1.14,2.67,3.6,12)}
  if(k===2908)for(let j=0;j<4;j++)b.drum(j%2?hot:iron,0,j*.45+3.46,0,2.3-j*.3,2.6-j*.3,.37,8)
 }
 for(let s of [-1,1]){
  const arm=group(core,1.34*s,.72,0),m=batch(arm);arms.push([arm,s]);
  if(wing){
   for(let j=0;j<6;j++){
    const x=1.72+j*1.04;
    m.tri(j%2?hue:0x536387,[0,0,1.7],[x*s,1+j*.32,2-j*.56],[(x+1.7)*s,1+j*.24,-2-j*.85]);
    m.gem(j%2?iron:hue,s*x,1+j*.27,1.97-j*.56,.93,.32,1.64,.39,-s*.62)
   }
   b.gem(gold,s*.77,1.8,2.55,.34,1.56,.4,-.55,0,-s*.36);
   b.gem(hot,s*.69,.96,4.11,.31,.27,.22,0,0,0,1)
  }else if(k===2909){
   for(let j=0;j<7;j++)m.rock(j%2?black:purple,s*(1.2+Math.sin(j*.66)),1-j*.87,-j*.37,.82-j*.082,1.1,.68)
  }else if(![20,40,2907].includes(k)){
   m.rock(iron,s*.89,.36,0,1.42,1.25,1.62);m.box(hue,s*.89,.55,.2,2.76,.4,2.91);
   m.box(black,s*1.52,-1.37,.37,1.38,3.51,1.73);m.rock(iron,s*1.55,-2.67,1,1.19,1.26,1.36);
   if(k===2904&&s===1){m.box(gold,1.66,-2.5,2, .46,.46,6);m.box(iron,1.66,-2.42,5,3.65,2.54,2.12);m.box(hot,1.66,-2.42,5,3.8,.66,2.24)}
   if(k===2903)for(let j=0;j<4;j++)m.gem(purple,s*(.41+j*.78),-2.91,2.1,.52,.76,2.19,-.23);
   if(k===2906)m.gem(gold,s*1.63,.5,.9,.31,4,.37)
  }
  m.done()
 }
 b.done();glow(core,hue,0,1,1.86,3,.42);
 return (u,power,speed)=>{
  core.position.y=3.2+.22*Math.sin(u*3)+power*.7;
  if([2907,2909,20].includes(k))core.rotation.z=u*.44;
  for(const [a,s] of arms){a.rotation.z=s*(wing?.49*Math.sin(u*4)+.25:.16+power*.54);a.rotation.x=wing?power*.72:power*1.44+s*Math.sin(u*4)*(.1+speed*.19)}
 }
}
function design(scene,i){
 const role=D.npcs[i],id=i?i+30:0,name=D.labels[i],root=group(scene);
 const shape=!i?K:/魔像|构造体/.test(name)?2904:/水晶|装置|组件/.test(name)?40:/蚀|型|分体|化身|之眸/.test(name)?20:/恐魔|影魔|钻地/.test(name)?30:/神谕|图拉扬/.test(name)?2906:10;
 const move=build(root,shape);
 return (t,mark,G)=>{
  const p=unit(id,t),old=unit(id,t-180);
  root.visible=!p.stale&&t<D.dead[i]&&(p.hp>0||D.sim);
  if(!root.visible)return null;
  const c=cur(t,id),power=c?Math.min(1,(t-c[0])/500,(c[1]-t)/220):0;
  root.position.set(p.x,0,p.z);root.rotation.y=p.yaw;
  const scale=!i?1:role===1?.69:name==='大型'?.59:name==='小型'?.27:.42;root.scale.setScalar(scale);
  move(t*.001,power,clamp(Math.hypot(p.x-old.x,p.z-old.z)));
  if(!D.sim&&(!i||role===1||name==='大型'))G.threats.push({id:i,role,p,h:scale*8,label:name});
  return root
 }
}
function plot(c,P,t){for(const g of D.guns||[]){const [x,y]=P([g.x,g.z]);c.fillStyle="#ffd066";c.fillRect(x-4,y-4,8,8)}if(D.sim)return;for(let i=0;i<D.adds.length;i++){const p=unit(i+31,t);if(!p.stale&&t<D.dead[i+1]){const [x,y]=P([p.x,p.z]);c.fillStyle='#ff9b59';c.fillRect(x-2,y-2,4,4)}}}
function eggChart(c,w,h,poses,G,cam){
 const t=G.time,labels=[];gunsHUD(labels,t,poses);
 if(D.sim){
  const row=D.chapters.find(([a,b])=>a<=t&&t<b);
  if(row&&K===2910){
   const [a,b,q]=row,f=(t-a)/(b-a);
   if(['音波冲击','活体水晶','不谐鸣响'].includes(q)){
    labels.push([poses[f<.34?1:2],f<.34?'当前坦':'换嘲',3.5]);
    if(f<.68)labels.push([{x:15,z:-3},f<.56?'免疫':'脆弱',5])
   }
   if(['回响突袭','恶毒回响'].includes(q)&&f>=17/62)labels.push([{x:0,z:5},f<1-17/62?'残影':'回爆',3.8]);
   if(q==='净化共鸣')labels.push([{x:9,z:6},'共鸣 × '+Math.floor((t-a)/2000),8])
  }
  for(let j=0;j<D.adds.length;j++){
   const p=unit(j+31,t);if(!p.stale&&t<=D.dead[j+1])labels.push([p,D.labels[j+1],5.1])
  }
 }else{
  if(D.key===2907)for(const [a,b,q,i]of D.marks)if(t>=a&&t<b&&i>0&&i<31&&[1327119,1327136,1327159].includes(q))labels.push([poses[i],q===1327119?'合':q===1327159?'避':'散',3.23]);
  if(D.key===2905)for(const [a,b,q,i]of D.marks)if(t>=a&&t<b&&i>=31&&q===1327373)labels.push([unit(i,t),'壳壁',8]);
  if(D.key===2908)for(const [a,b,q,i,j] of D.echo){
   if(t<a||i<=0||i>30)continue;
   if(q===1321541&&t<b)labels.push([poses[i],'散',3.5]);
   if(q===1322483&&t<a+1700)labels.push([poses[i],'暗蚀',3.8]);
   if(q===1326854&&t<b)labels.push([poses[i],'禁锢',3.8]);
   if(q===1330971&&t<a+1500)labels.push([unit(i,a),'接触',5.2])
  }
  if(D.key===2908)for(const [a,b,q,i]of D.marks)if(t>=a&&t<b&&i>=31&&q===1326117)labels.push([unit(i,t),'转储',4])
 }
 c.save();c.font='bold 16px Microsoft YaHei';c.textAlign='center';c.textBaseline='middle';
 const used=[];
 for(const [p,tag,height]of labels){
  if(p.stale)continue;
  const s=new V(p.x,height,p.z).project(cam),x=w*(s.x+1)/2,y=h*(1-s.y)/2;
  if(x<306||x>w-344||y<114||y>540||used.some(([u,v])=>Math.abs(x-u)<60&&Math.abs(y-v)<24))continue;
  used.push([x,y]);const r=c.measureText(tag).width/2+6;
  c.fillStyle=tag==='散'?'#7cd6ff':tag==='合'?'#81ffb9':tag==='避'?'#fca5a5':'#ffcf76';c.fillRect(x-r,y-11,r*2,22);
  c.fillStyle='#160e21';c.fillText(tag,x,y)
 }
 c.restore()
}



function mechanics(scene,mark){
 const guns=carriers(scene);const ghost=D.sim&&K===2910?knight(scene,0xcb77ff,2,false):null;
 if(ghost){ghost.root.traverse(o=>{if(o.isMesh)o.material=new T.MeshBasicMaterial({color:0xcc77ff,transparent:true,opacity:.69})});ghost.root.position.set(0,0,5);ghost.root.rotation.y=pi;ghost.update(0,0,null,0,0)}
 const objects=Array.from({length:90},()=>{
  const root=group(scene),mat=new T.MeshBasicMaterial({transparent:true,opacity:.82}),bar=new T.Mesh(new T.BoxGeometry(1,1,1),mat),orb=new T.Mesh(new T.OctahedronGeometry(1),mat),tip=new T.Mesh(new T.ConeGeometry(.64,1.9,5),mat);
  root.add(bar,orb,tip);return {root,bar,orb,tip,mat}
 });
 const xy=(p,r,a)=>point(a,r,p);
 return (t,poses)=>{
  let z=0;for(const o of objects)o.root.visible=false;
  function line(a,b,c,w=.25,f=-1,h=.35){
   if(z>=objects.length||!a||!b||a.stale||b.stale)return;
   const {root,bar,orb,tip,mat}=objects[z++],dx=b.x-a.x,dz=b.z-a.z;
   root.visible=true;mat.color.set(c);bar.position.set(a.x+dx/2,h,a.z+dz/2);bar.scale.set(w,.12,Math.hypot(dx,dz));bar.rotation.y=Math.atan2(dx,dz);
   tip.visible=orb.visible=f>=0;orb.position.set(a.x+dx*f,h+.22,a.z+dz*f);tip.rotation.order='YXZ';tip.rotation.set(pi/2,bar.rotation.y,0);tip.position.set(b.x,h+.1,b.z)
  }
  function ring(a,r,c,u=.9,type=0){if(a&&!a.stale)mark(a.x,a.z,r,type,c,u,t*.001,.1)}
  function wave(p,r,c,f){ring(p,r*f+.3,c,f,2)}
  const boss=poses[0],tank=poses[D.tanks[0]],origin={x:0,z:0},R=D.map.radius-6;
  const hit=(m,i,q)=>{if(i>=0&&i<31&&t>=m&&t<m+540)ring(poses[i],2,hot,(t-m)/540,3)};
  for(const [m,i,q] of D.damage)hit(m,i,q);
  const pos=i=>i<0?null:i<31?poses[i]:unit(i,t);
  for(const [a,b,q,i,j] of D.marks){
   if(t<a||t>=b||i<0)continue;
   const p=pos(i);if(!p||p.stale)continue;
   if([1327373,1308158,1315863,1327136,1327119,1335603,1335607,1321568,1322963,1319554,1319227,1305273].includes(q)){
    ring(p,q===1308158?10:q===1315863?5:q===1327373?6:2.6,q===1327119||q===1308158?green:q===1327136?ice:purple,(t-a)/(b-a));
    if([1335607,1326854].includes(q)&&j>=0)line(pos(j),p,purple,.19)
   }
  }
  for(const [a,b,q,tag,source] of D.fx){
   if(K===2903&&tag==='射线')continue;
   if(K===2903&&tag==='环'&&q===1309805)continue;
   if(tag==='冲撞'){
    if(K===2903&&(D.casts||[]).some(c=>c[2]===1309805&&Math.abs(c[1]-a)<600))continue;
    const lead=2300;
    if(t<a-lead||t>b)continue;
    const spot=q>0&&q<31?unit(q,a):pos(q);
    if(!spot||spot.stale)continue;
    const dirAng=Math.atan2(spot.x-boss.x,spot.z-boss.z);
    if(t<a){
     const u=(t-(a-lead))/lead;
     if(D.isDemo)mark(boss.x,boss.z,24,1,hot,u,t*.001,.055,dirAng,.38+.24*u,1.12);
     ring(spot,4.4,green,.94);
     ring(spot,Math.max(.8,4.4*(1-u*.72)),green,.9,2);
     line(boss,spot,green,.26,-1,.14);
    }else{
     const f=(t-a)/Math.max(1,b-a);
     if(D.isDemo)mark(boss.x,boss.z,26,1,hot,f,t*.001,.065,dirAng,(1-f)*.88,1.15);
     ring(spot,4.4,green,1-f);
     wave(spot,D.isDemo?12:8,hot,f);
    }
    continue
   }
   if(t<a||t>b)continue;
   const f=(t-a)/Math.max(1,b-a),src=pos(source)||boss;
   const near=(r,angle)=>xy(src,r,angle);
   if(tag==='冲击'){wave(src,22,hot,f);continue}
   if(tag==='目标'){ring(pos(q),3,ice,f);continue}
   if(tag==='卸壳'){ring(pos(q),6,gold,1-f);continue}
   if(tag==='打断'){ring(src,5,green,f,3);continue}
   if(tag==='转场'){wave(origin,R,ice,f);continue}
   if(tag==='共鸣'){wave(src,R*.7,hot,f);continue}
   if(tag==='旋转'){for(let s of [-1,1])line(origin,xy(origin,R,f*pi+s*pi/2),hot,1.6);continue}
   if(tag==='分摊'){ring(pos(q),12,green,f);continue}
   if(tag==='弹片'){for(let j=0;j<8;j++){const p=near(R*.6,j*pi/4);f<.5?line(src,p,gold,.14,f*2):line(p,src,hot,.17,2*f-1)}continue}
   if(tag==='回响'){
    const axis=unit(0,a),rad=R*(1-Math.abs(2*f-1)),dir=f<.5?1:-1;wave(axis,R,ice,rad/R);
    for(let h=0;h<8;h++)line(xy(axis,rad-dir*2,h*pi/4),xy(axis,rad+dir*2,h*pi/4),ice,.3,.5);
    continue}
   if(tag==='脉冲'){wave(src,28,hot,f);for(let j=0;j<5;j++){const a=j*tau/5;line(near(4,a),near(15,a),hot,.32,f);line(near(22,a+.24),near(9,a+.24),green,.38,f)}continue}
   if(tag==='护盾'){ring(src,7,ice,1-f);continue}
   if(tag==='裂隙'){ring(src,4+f*6,purple,f);continue}
   if(tag==='矩阵')continue
   if(tag==='射线'){
    const target=K===2910?D.damage.find(([m,i,q])=>m>=a&&m<a+850&&i>0&&i<31&&q===1323466):null;
    const v=target&&unit(target[1],target[0]),o=unit(0,a),angle=v&&!v.stale?Math.atan2(v.x-o.x,v.z-o.z):o.yaw;
    line(o,xy(o,R*1.28,angle),hot,1.42,f,1);continue}
   if(tag==='环'){ring(src,5+f*3,gold,f);continue}
  }
  for(const track of D.objects||[]){
   const r=track.findLast(p=>p[0]<=t);if(!r||t-r[0]>2800)continue;
   const p={x:r[1],z:r[2]},u=(t-r[0])/2800;
   if(K===2904){ring(p,5,gold,u);for(let j=0;j<3;j++)line(xy(p,1,j*tau/3),xy(p,.22,j*tau/3),gold,.52,1,1+j*.64);for(let j=0;j<4;j++)line(xy(p,2,j*pi/2),xy(p,2,(j+1)*pi/2),ice,.32,-1,.6)}
   if(K===2908){ring(p,3,ice,u);line(xy(p,3,0),xy(p,3,pi),ice,.43,-1,2)}
   if(K===2905){ring(p,2,purple,u);line(p,xy(p,.1,0),purple,.7,u,1.9)}
  }
  if(K===2910&&!D.sim)for(const [m,q,i,kind]of D.signals){
   if(q!==1302891||kind!=='DAMAGE'||i<=0||i>=31||t<m||t>m+710)continue;
   const p=unit(i,m);wave(p,5,hot,(t-m)/710)
  }
  if(!D.sim){
   if(K===2903){
    const abortSig=(D.signals||[]).find(s=>s[1]===1306631&&s[3]==='起手'&&t>=s[0]&&t<s[0]+5800);
    if(abortSig){
     const a0=abortSig[0],sh=a0+4300,tp=D.tanks?.[0]>0?pos(D.tanks[0]):boss;
     if(tp&&!tp.stale){
      if(t<sh){const u=(t-a0)/5000;ring(tp,10,purple,u);ring(tp,10,gold,.85,2);line(boss,tp,purple,.35,-1,.18);}
      else{wave(tp,16,gold,(t-sh)/1500);wave(tp,12,purple,(t-sh)/1500);}
     }
    }
    for(const [a,b,q]of D.casts){
     if(q===1306631&&t>=a&&t<=b+25000){
      const hits=D.damage.filter(([m,i,sp])=>sp===1306631&&Math.abs(m-b)<450&&i>0&&i<31);
      const tHit=hits.find(h=>D.tanks.includes(h[1]))||hits[0];
      const tid=tHit?tHit[1]:D.tanks[0];
      const tp=tid>0?pos(tid):boss;
      if(t<b&&tp&&!tp.stale){
       const u=(t-a)/Math.max(1,b-a);
       ring(tp,10,purple,u);
       ring(tp,10,gold,.88,2);
       line(boss,tp,purple,.35,-1,.18);
      }else if(t>=b&&t<b+1100&&tp&&!tp.stale){
       wave(tp,12,purple,(t-b)/1100);
      }
      const slams=D.fx.filter(([sa,,,tg])=>tg==='冲撞'&&sa>b&&sa<b+25000);
      const cageEnd=slams.length?Math.max(...slams.map(s=>s[0]))+1800:b+18000;
      if(t>=b&&t<=cageEnd&&hits.length){
       const b0=unit(0,b);let cx=b0.x,cz=b0.z,cnt=1;
       for(const h of hits){const hp=unit(h[1],b);if(hp&&!hp.stale){cx+=hp.x;cz+=hp.z;cnt++;}}
       const center={x:cx/cnt,z:cz/cnt};
       ring(center,16.5,purple,.72,5);
       ring(center,16.5,purple,.82,2);
      }
     }
     if(q!==1309805||t<a||t>b+1200)continue;
     const hit=D.damage.find(([m,i,sp])=>sp===1309805&&Math.abs(m-b)<500&&i>0&&i<31);
     const spot=hit?unit(hit[1],hit[0]):null;
     if(!spot||spot.stale)continue;
     const dirAng=Math.atan2(spot.x-boss.x,spot.z-boss.z);
     if(t<b){
      const u=(t-a)/Math.max(1,b-a);
      if(D.isDemo)mark(boss.x,boss.z,26,1,hot,u,t*.001,.055,dirAng,.36+.24*u,1.14);
      ring(spot,4.8,green,.94);
      ring(spot,Math.max(.8,4.8*(1-u*.72)),green,.9,2);
      line(boss,spot,green,.28,-1,.14);
     }else{
      const f=(t-b)/1200;
      if(D.isDemo)mark(boss.x,boss.z,28,1,hot,f,t*.001,.065,dirAng,(1-f)*.88,1.18);
      ring(spot,4.8,green,1-f);
      wave(spot,D.isDemo?13:9,hot,f);
     }
    }
   }
   if(K===2904){
    for(const [m,i,q,tag]of D.objEvents)if(m<=t&&t<m+1250&&q===1334389){
     const [,x,z]=D.objects[i][0];wave({x,z},6,hot,(t-m)/1250)
    }
   }
   for(const [a,b,q,i,j] of D.marks)if(t>=a&&t<b&&i>=0){
    const p=pos(i);
    if(q===1326117&&i>=31)line(p,origin,purple,.25,((t-a)%1100)/1100,2);

    if(q===1321215)wave(p,22,gold,((t-a)%1500)/1500)
   }
   for(const [a,b,q]of D.casts){
    if(t<b||t>b+4800)continue;const u=(t-b)/4800;
    if(q===1308392&&!D.guns){const p=xy(boss,14,boss.yaw+1.5);ring(p,6,green,u);for(let j=0;j<5;j++)line(xy(p,6,j*tau/5),p,ice,.2,u,1+4*u)}
    if(q===1302849&&u>.22&&K!==2910){for(const [m,i,k] of D.damage)if(k===1302891&&m>=b&&m<b+10000&&i>0){const p=unit(i,m);if(!p.stale)ring(p,2.3,purple,u)}}
    if(q===1318509){for(const [j,l]of D.labels.entries())if(j&&['大型','小型','分体'].includes(l)){const p=pos(j+30);if(!p.stale)ring(p,l==='大型'?4:1.8,l==='大型'?green:ice,u)}}
   }
  }
  if(K===2908&&!D.sim){   const web=[],strikes=new Set();
   for(const [a,b,q,i,j] of D.echo){
    if(t<a)continue;
    const age=t-a,p=pos(i),s=pos(j),f=age/Math.max(1,b-a);
    if(q===1324139&&t<b){
     const o=s&&!s.stale?s:origin;
     ring(o,5,purple,f);
     for(let l=0;l<8;l++)line(xy(o,18,l*pi/4+f*2),o,purple,.3,(f*4)%1,1.6);
     wave(o,18,ice,1-f);continue
    }
    if(q===1331543&&age<940&&!strikes.has(j)){
     strikes.add(j);wave(s,34,hot,age/940)
    }
    if(!p||p.stale)continue;
    if(q===1321541&&t<b)ring(p,6,gold,f);
    if(q===1319895&&t<b){web.push(p);ring(p,1.85,ice,.8)}
    if(q===1326106&&age<1100)wave(p,4,green,age/1100);
    if(q===1326854&&t<b){ring(p,2.3,hot,f);line(s,p,hot,.46,(age%950)/950,1.7);ring(s,2.4,gold,.8)}
    if(q===1322483&&age<1800){
     ring(p,2.3,purple,1-age/1800,3);
     for(let l=0;l<3;l++)line(xy(p,1.6,l*tau/3+age*.004),p,purple,.34,-1,1+l*.95)
    }
    if(q===1331541&&t<b)ring(p,4,gold,f);
    if(q===1331543&&age<620)ring(p,1.8,hot,age/620,3);
    if(q===1330971&&age<1700){
     const v=unit(i,a);if(v.stale)continue;
     for(let l=0;l<5;l++)line(xy(v,3,l*tau/5),xy(v,3,(l+2)*tau/5),purple,.32,-1,2.8);
     wave(v,4,ice,age/1700)
    }
   }
   for(let l=1;l<web.length;l++)line(web[l-1],web[l],ice,.22,-1,1.3);

   for(const [m,q,i,kind]of D.signals){
    if(q===1325258&&kind==='DAMAGE'&&t>=m&&t<m+570&&i>0&&i<31){const p=unit(i,m);for(let l=1;l<=6;l++)line(xy(p,1.24,l*2.4),p,purple,.56,-1,l*1.35)}
    if(q===1323334&&kind==='CAST_SUCCESS'&&t>=m&&t<m+1300)wave(origin,32,hot,(t-m)/1300);
   }
   for(const [m,j,q,kind]of D.objEvents)if(kind==='SPELL_AURA_APPLIED'&&m<=t&&t<m+2100){
    const v=D.objects[j].findLast(r=>r[0]<=t);
    if(v&&t-v[0]<1500)ring({x:v[1],z:v[2]},3,ice,.7)
   }
  }
  guns(t,poses,line,ring,wave);
  if(ghost){const row=D.chapters.find(([a,b])=>a<=t&&t<b);ghost.root.visible=!!row&&['回响突袭','恶毒回响'].includes(row[2])&&Math.abs((t-row[0])/(row[1]-row[0])-.5)<.5-17/62}
  if(D.sim)demonstrate(t,poses,ring,line,wave,xy)
 }
}

function gunIndex(g,t){return D.shots.find(([a,i,q])=>i===g&&q!==1309958&&a>=t)}
function carriers(scene){
 if(!D.guns)return ()=>{};
 const guns=D.guns.map(({x,z},i)=>{
  const root=group(scene,x,0,z),b=batch(root),barrel=group(root,0,3,0),m=batch(barrel);
  b.drum(iron,0,1,0,3.1,4,2,10);b.drum(gold,0,2,0,3.2,3.1,.4,10);
  for(const s of [-1,1])b.box(iron,s*2,3,0,.8,2.5,3);
  m.drum(black,0,0,2,1.36,1.8,7,10,pi/2);
  for(const z of [1,3.9,5.6])m.drum(gold,0,0,z,1.65,1.65,.62,10,pi/2);
  m.drum(ice,0,0,6,1,1,.26,10,pi/2,0,0,1);m.done();b.done();return barrel
 });
 const bubble=new T.Mesh(new T.SphereGeometry(1,24,12,0,tau,0,pi/2),new T.MeshBasicMaterial({color:ice,transparent:true,opacity:.23,depthWrite:false,side:T.DoubleSide}));scene.add(bubble);
 const frame=new T.LineSegments(new T.EdgesGeometry(bubble.geometry,10),new T.LineBasicMaterial({color:ice,transparent:true,opacity:.38}));bubble.add(frame);
 return (t,poses,line,ring,wave)=>{
  const boss=poses[0];bubble.visible=false;
  for(const [i,g]of D.guns.entries()){
   const last=D.shots.findLast(([m,j,q])=>m<=t&&i===j&&q!==1309958);
   const v=last&&t<last[0]+2400?unit(0,last[0]):boss;
   guns[i].rotation.order='YXZ';guns[i].rotation.set(-.18,Math.atan2(v.x-g.x,v.z-g.z),0);
   if(last&&last[2]===1309011){
    const m=D.blast?.find(([u])=>u>=last[0]&&u-last[0]<5500)?.[0];
    if(m&&t<m)line(g,{x:0,z:0},purple,.72,(t-last[0])/(m-last[0]),3);
    if(m&&t>=m&&t<m+1360)wave({x:0,z:0},58,hot,(t-m)/1360);
   }else if(last&&t-last[0]<2200){
    const f=(t-last[0])/2200;line(g,v,last[2]===1308949?ice:gold,.47,f,3);
    wave(g,5,hot,clamp(f*4))
   }
   if(D.ready.some(([a,b,j])=>j===i&&t>=a&&t<b))ring(g,5,gold,.74);
   const ready=D.ready.findLast(([a,b,j])=>j===i&&b<=t);
   if(ready&&(!last||ready[1]>last[0]))ring(g,5,green,.75)
  }
  for(const [a,b,i,q]of D.ammo)if(a<=t&&b>t){
   const p=poses[i];if(!p||p.stale)continue;
   const c=q===1309276?ice:q===1309278?gold:purple;
   ring(p,2,c,.9);
   const r=D.ready.find(([,m])=>Math.abs(m-b)<=2);
   if(r)line(p,D.guns[r[2]],c,.26,(t-a)/(b-a),1.2)
  }
  for(const [m,j]of D.blast||[])if(j>0&&j<31&&t>=m&&t<m+1020){
   const p=unit(j,m),v=poses[j];
   ring(p,2.45,hot,(t-m)/1020);
   if(!p.stale&&!v.stale&&Math.hypot(v.x-p.x,v.z-p.z)<15)line(p,v,hot,.27,1)
  }
  const inside=D.protect.filter(([a,b,i])=>a<=t&&t<b&&i>0&&i<31&&!poses[i].stale).map(r=>poses[r[2]]);
  if(inside.length){
   const x=inside.reduce((s,v)=>s+v.x,0)/inside.length,z=inside.reduce((s,v)=>s+v.z,0)/inside.length;
   bubble.visible=true;bubble.position.set(x,0,z);bubble.scale.set(12,7,12);ring({x,z},12,ice,.7,2);
   for(const v of inside)ring(v,1.35,green,.6,2)
  }
  for(const [m,i,q] of D.shots)if(q===1309958&&m<=t&&t<m+1500){wave(unit(0,m),12,gold,(t-m)/1500)}
 }
}
function gunsHUD(labels,t,poses){
 if(!D.guns)return;
 for(const [i,g]of D.guns.entries()){
  const ready=D.ready.findLast(([a,b,j])=>j===i&&a<=t),shot=D.shots.findLast(([a,j,q])=>j===i&&a<=t&&q!==1309958);
  if(!ready)continue;
  const load=D.ammo.find(([a,b])=>Math.abs(ready[1]-b)<=2);
  labels.push([g,(i?'西炮':'东炮')+' · '+(t<ready[1]?'就绪':shot&&shot[0]>ready[1]?(t<shot[0]+2300?(shot[2]===1309011?'破界发射':'发射'):'待机'):load?ammoName(load[3]):'装填'),6])
 }
 const blast=D.blast?.find(([m])=>m<=t&&t<m+1300);
 if(blast)labels.push([{x:0,z:0},'破界命中 · 击退',5]);
 for(const [a,b,i,q]of D.ammo)if(a<=t&&b>t&&i<31)labels.push([poses[i],ammoName(q),4])
}
function ammoName(q){return q===1309276?'盾筒':q===1309278?'巨型炮弹':'破界炮弹'}


const flights=[];
return {flights,world,zone,design,mechanics,knight,actorPose,unit,move,onFloor,origin,eggChart,cur};}
}
