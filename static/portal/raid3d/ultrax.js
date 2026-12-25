import * as T from './three.module.min.js';
import {createEggCarry,eggClearance,eggRadius} from './egg-contact.js?v=live14';
import {filmWaves,section} from './ultrax-waves.js?v=live12';

import {surface} from './effects.js?v=live24';

// 沿用战斗轨迹与原浪头截面，水纹和壳面照明仅作用于可见表面。
const clamp=n=>Math.min(1,Math.max(0,n)),flat=color=>new T.MeshBasicMaterial({color});
function shellGeometry(){
 const g=new T.SphereGeometry(1,36,26),a=g.attributes.position;
 for(let i=0;i<a.count;i++){
  const y=a.getY(i),f=1-.20*y;
  a.setXYZ(i,a.getX(i)*f,1.38*y,a.getZ(i)*f)
 }
 g.computeVertexNormals();return g
}
const eggGeo=shellGeometry(),bead=new T.SphereGeometry(1,10,7);
const shellMats=[0xace82a,0xff9a41].map(color=>surface(color,'egg'));
const rims=[flat(0xfff89b),flat(0xffde96)];
function add(parent,geo,mat,x=0,y=0,z=0){
 const m=new T.Mesh(geo,mat);m.position.set(x,y,z);parent.add(m);return m
}
const shells=new T.SphereGeometry(1,28,18),border=flat(0x74deff);
const arc=new T.TorusGeometry(1,.016,6,48),belt=new T.TorusGeometry(1,.029,6,48);
function eggModel(arena,big){
 const root=new T.Group(),body=new T.Group(),shield=new T.Group(),k=+big;
 root.add(body,shield);arena.add(root);
 add(body,eggGeo,shellMats[k]);
 const trim=add(body,belt,rims[k],0,-.34);trim.rotation.x=Math.PI/2;
 add(shield,shells,surface(0x309dff,'shield'));
 for(let j=0;j<3;j++){const band=add(shield,arc,border);band.rotation.x=Math.PI/2;band.rotation.y=j*Math.PI/3;band.rotation.z=j}
 return {root,body,shield}
}
const globes=new T.SphereGeometry(.65,24,16),glint=flat(0xe9ff9b),bubble=surface(0x9bcc0d),foam=flat(0xdfff49);
const C=new T.Color();
const ct=56, profile=[
 [-4.8,.05,0x264011],[-2.6,.15,0x375004],[-1.2,.7,0x415d08],[-.63,1.53,0x6d990a],[.09,2.12,0xbdf51c],[.68,2.1,0xeeff84],[1.03,1.66,0xc7f52c],[.87,1.09,0x719c08],[1.55,.38,0x8dc30b],[1.96,.1,0xc5f028]];
function liquid(){
 return new T.ShaderMaterial({
  vertexColors:true,side:T.DoubleSide,transparent:true,depthWrite:false,forceSinglePass:true,
  uniforms:{age:{value:0}},
  vertexShader:`
   varying vec4 dye;varying vec2 stream;
   void main(){
    dye=color;stream=vec2(position.x,uv.y);
    gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);
   }`,
  fragmentShader:`
   varying vec4 dye;varying vec2 stream;uniform float age;
   void main(){
    float x=stream.x,y=stream.y;
    float sweep=y*18.-age*4.+sin(x*1.7+age*2.);
    float flow=sin(sweep+.62*sin(x*3.8-age))+cos(x*2.1+.52*cos(sweep));
    float foam=1.-smoothstep(.01,.31+fwidth(flow),abs(flow));
    float lip=exp(-abs(y-.54-.028*flow)*15.);
    vec3 acid=mix(dye.rgb*vec3(.56,.83,.88),dye.rgb,.58+.21*flow);
    acid+=vec3(.29,.48,.03)*foam*(.34+lip);
    acid+=vec3(.53,.55,.32)*lip*(.74+.26*flow);
    gl_FragColor=vec4(acid,dye.a*(.85+.15*lip));
    #include <colorspace_fragment>
   }`
 });
}
function crest(arena){
 const shape=new T.Group();arena.add(shape);
 const pos=new T.BufferAttribute(new Float32Array((ct+1)*profile.length*3),3);
 const rgb=new T.BufferAttribute(new Float32Array((ct+1)*profile.length*4),4),g=new T.BufferGeometry(),uv=new T.BufferAttribute(new Float32Array(pos.count*2),2),ndx=[];
 for(let i=0;i<=ct;i++)for(let k=0;k<profile.length;k++){
  const n=i*profile.length+k;
  uv.setXY(n,i/ct,k/(profile.length-1));
  const edge=Math.min(1,i/3,(ct-i)/3);
  const alpha=k===0?0:k===1?.41:k===profile.length-1?.5:.97;
  C.set(profile[k][2]).multiplyScalar(.94+.06*Math.sin(i*.91+k*.7));
  rgb.setXYZW(n,C.r,C.g,C.b,alpha*(.25+.75*edge));
  if(k&&i){const m=n-profile.length;ndx.push(m-1,m,n,n,m-1,n-1)}
 }
 g.setAttribute('position',pos);g.setAttribute('uv',uv);g.setAttribute('color',rgb);g.setIndex(ndx);pos.setUsage(T.DynamicDrawUsage);
 const front=add(shape,g,liquid());front.frustumCulled=false;
 const drops=Array.from({length:12},(_,i)=>add(shape,bead,i%3?foam:glint));
 const globe=add(shape,globes,bubble.clone());
 return {shape,pos,front,drops,globe}
}
// 英雄每隔 1.12 码一列，前缘 0.96、尾流至 -2.665，偏移与判定共用同一时间轴。
function heroicSection(f,width,life,sec,wave){
 const u=(f-.5)*width, column=u/1.12;
 const shift=.34*Math.sin(column*.47+sec*5);
 const strength=clamp(Math.min(life*2.5,(109-life*wave.speed-shift)/6));
 return {u,shift,peak:strength*(3.55+.48*Math.cos(column*.65+sec*4))/2.12};
}
function drawWave(o,x,z,A,width,life,seed,span,heroic){
 const {shape,pos,front,drops,globe}=o;shape.visible=true;shape.position.set(x,.085,z);shape.rotation.y=A;
 front.material.uniforms.age.value=globe.material.uniforms.time.value=life+seed;
  front.visible=life>=0;globe.visible=life<0;
 if(life<0){
  const k=clamp(1+life/span);
  globe.position.y=1+.3*Math.sin(8*life+seed);globe.scale.setScalar(.74+.7*k);
  for(let j=0;j<drops.length;j++){
   const d=drops[j];d.visible=true;d.scale.setScalar(.11+.09*k);
   d.position.set((j-5.5)*width/12,.25+.13*Math.sin(life*5+j),0)
  }
  return;
 }
 for(let i=0;i<=ct;i++){
  const {u,peak,shift,scale}=heroic ? heroicSection(i/ct,width,life,seed,heroic) : section(i/ct,width,life,seed);
  const amp=heroic ? peak : peak*(.94+.16*Math.sin(u*1.97+life*6+seed)+.075*Math.cos(u*3.25-life*3));
  for(let k=0;k<profile.length;k++){
   const [depth,height]=profile[k];
   const offset=heroic ? depth*(depth<0?2.665/4.8:.96/1.96) : depth*scale;
   pos.setXYZ(i*profile.length+k,u,.03+amp*height,shift+offset)
  }
 }
 pos.needsUpdate=true;
 drops.forEach((spray,j)=>{
  const f=(life*(1.21+.12*(j%4))+j*.39+seed)%1,side=(j+.5)/12;
  spray.visible=true;spray.scale.setScalar((.1+.23*(1-f))*(j%2?.73:1));
  spray.scale.y*=1.35;
  spray.position.set((side-.5)*width+.18*Math.cos(j+f*5),.3+Math.sin(Math.PI*side)*1.96+Math.sin(f*Math.PI)*(.66+(j%3)*.35),1.2+f*1.45)
 })
}

// 日志库仅复用几何和材质，不调用教学录像的固定波列表。
export {eggModel, crest, drawWave};

export function prepareWaves({D,waves,G},level) {
  // 英雄场景保留原波列和释放前的预警，释放后交给连续水面绘制。
  if (level==='heroic') {
    for (const wave of waves) {
      wave.customCrest=true;
      // 英雄的箭头与水面共用原始波列。史诗则由 filmWaves 提供动态取样。
      wave.crestAt=t=>{
        const life=(t-wave.m)/1000, travel=life*wave.speed;
        if (life<0 || travel>109) return null;
        return {x:wave.p.x+Math.sin(wave.a)*travel,z:wave.p.z+Math.cos(wave.a)*travel,angle:wave.a,life};
      };
    }
    return;
  }
  if (D.duration!==596358 || !D.casts.some(([,m,q])=>m===37876 && q===1298570)) throw Error('浪潮与录像不匹配');
  waves.push(...filmWaves(G));
}

export function attachEncounter(engine,level,assignments) {
  const {arena,G,pose,D,waves}=engine;
  const eggs=(assignments.find(g=>g.id==='egg')?.items || []).map(item=>
    item.pickup ? item : {...item,pickup:pose(D.tracks[item.actor],item.at)});
  const carry=createEggCarry(eggs,engine);
  const edge=new T.RingGeometry(eggClearance-.17,eggClearance,48);
  const red=flat(0xff4757);
  const shells=eggs.map(item=>({
    item, spot:item.pickup,
    danger:item.volatile ? add(arena,edge,red) : null,
    ...eggModel(arena,!!item.big),
  }));
  const water=[];
  let warning='', heldEgg=null;
  G.encounter=(t,poses)=>{
    const walk=G.mode==='walk', hero=G.hero, carried=carry.step(t);
    heldEgg=carried;
    let closest=Infinity, neighbour;
    const sec=t/1000;
    for (const {item,spot,root,body,shield,danger} of shells) {
      const {actor,at,end,big,crack}=item;
      const own=walk && G.selected===actor;
      if (danger) danger.visible=false;
      root.visible=t>=(item.appeared ?? item.start) && t<end && item!==carry.failure?.item;
      if (!root.visible) continue;
      const mine=item===carried;
      const held=mine || (!own && t>=at);
      if (own && !mine && t>at+1600) {root.visible=false;continue;}
      if (held && !mine && walk && G.team && !G.team.hasEgg(item)) {root.visible=false;continue;}
      const p=mine ? hero : poses[actor];
      if (danger && carried?.volatile && !mine && held && !p.stale && p.hp>0) {
        const distance=Math.hypot(hero.x-p.x,hero.z-p.z);
        if (distance<closest) { closest=distance; neighbour=actor; }
        if (distance<=15) {
          danger.visible=true;
          danger.rotation.x=-Math.PI/2;
          danger.position.set(p.x,.12,p.z);
        }
      }
      const zoom=(mine || (!walk && actor===G.selected) ? 1.18 : 1)*(big ? 1.26 : 1);
      const yaw=held ? (p.attack?.facing ?? p.yaw) : sec*.38;
      const back=.89*zoom;
      if (held) root.position.set(p.x-back*Math.sin(yaw),1.73*zoom+(p.y||0)+.11*Math.sin((p.run||0)*3.4),p.z-back*Math.cos(yaw));
      else root.position.set(spot.x,1.88+.07*Math.sin(sec*3.8),spot.z);
      body.rotation.set(held ? -.32 : 0,yaw,.07*Math.sin(sec*2),'YXZ');
      // 教学特写中让蛋从地面弹到肩后。碰撞仍以原始拾取点、时刻和队员坐标为准。
      const close=G.lessonLens && held && !G.panels && !walk;
      const hop=close ? clamp((t-at)/240) : 1;
      if (close) {
        root.position.x-=.55*Math.cos(yaw);
        root.position.z+=.55*Math.sin(yaw);
        root.position.y+=.24;
      }
      if (hop<1) {
        const ease=hop*(2-hop);
        root.position.x=spot.x+(root.position.x-spot.x)*ease;
        root.position.z=spot.z+(root.position.z-spot.z)*ease;
        root.position.y+=Math.sin(hop*Math.PI)*1.4;
      }
      body.scale.setScalar(close ? (eggRadius*(1-hop)+.61*zoom*hop)*clamp((end-t)/180) : held ? .88*zoom : eggRadius);
      shield.visible=t<crack;
      if (shield.visible) {
        shield.children[0].material.uniforms.fracture.value=clamp(1-(crack-t)/900);
        shield.scale.set(1.93,2.33,1.93);
        shield.rotation.y=sec*1.6;
        shield.rotation.z=.17*Math.sin(sec*4);
      }
    }
    warning=closest<=6 ? '避开 '+neighbour+' 号携卵者 · 相距 '+closest.toFixed(1)+' 码' : '';
    if (G.practice?.egg) G.practice.nearCarrier=warning ? neighbour : null;
    let k=0;
    for (const wave of waves) {
      const f=wave.crestAt ? wave.crestAt(t) : wave.sample(t,poses);
      if (!f) continue;
      const obj=water[k++]??=crest(arena);
      if (level==='heroic') drawWave(obj,f.x,f.z,f.angle,wave.width*2.24+1.24,f.life,sec,0,wave);
      else drawWave(obj,f.x,f.z,f.angle,wave.width,f.life,wave.seed,(wave.m-wave.start)/1000);
    }
    for (;k<water.length;k++) water[k].shape.visible=false;
  };
  return {reset(){heldEgg=null;carry.reset();}, get heldEgg(){return heldEgg;},
    get warning() { return warning; }, get failure() { return carry.failure; }};
}
