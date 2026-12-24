import * as T from './three.module.min.js';
import {createEggCarry,eggClearance,eggRadius} from './egg-contact.js?v=live14';
import {filmWaves,section} from './ultrax-waves.js?v=live12';

// 与教学片相同的蛋壳、护盾和浪头截面。只在乌拉特克场景装入。
const clamp=n=>Math.min(1,Math.max(0,n)),flat=color=>new T.MeshBasicMaterial({color});
function shellGeometry(){
 const g=new T.SphereGeometry(1,14,10),a=g.attributes.position;
 for(let i=0;i<a.count;i++){
  const y=a.getY(i),f=1-.20*y;
  a.setXYZ(i,a.getX(i)*f,1.38*y,a.getZ(i)*f)
 }
 g.computeVertexNormals();return g
}
const eggGeo=shellGeometry(),bead=new T.IcosahedronGeometry(1,0);
const shellMats=[0xace82a,0xff9a41].map((color,i)=>new T.MeshPhongMaterial({color,flatShading:true,emissive:i?0x7f2409:0x304e05,shininess:44}));
const spotMats=[flat(0x476c19),flat(0x95270f)],rims=[flat(0xfff89b),flat(0xffde96)];
function add(parent,geo,mat,x=0,y=0,z=0){
 const m=new T.Mesh(geo,mat);m.position.set(x,y,z);parent.add(m);return m
}
const shells=new T.IcosahedronGeometry(1,1),glass=new T.MeshPhongMaterial({color:0x4392ff,transparent:true,opacity:.30,depthWrite:false,flatShading:true,shininess:68}),border=flat(0x74deff);
const arc=new T.TorusGeometry(1,.033,5,32),belt=new T.TorusGeometry(1,.066,5,18);
function eggModel(arena,big){
 const root=new T.Group(),body=new T.Group(),shield=new T.Group(),k=+big;
 root.add(body,shield);arena.add(root);
 add(body,eggGeo,shellMats[k]);
 for(let j=0;j<9;j++){
  const a=j*2.4,y=.75*(j%3-1),r=Math.sqrt(1-(y/1.38)**2)*(1-.145*y);
  const spot=add(body,bead,spotMats[k],Math.sin(a)*r*.96,y,Math.cos(a)*r*.96);spot.scale.setScalar(j%3===1?.22:.138)
 }
 const trim=add(body,belt,rims[k],0,-.34);trim.rotation.x=Math.PI/2;
 add(shield,shells,glass);
 for(let j=0;j<3;j++){const band=add(shield,arc,border);band.rotation.x=Math.PI/2;band.rotation.y=j*Math.PI/3;band.rotation.z=j}
 return {root,body,shield}
}
const globes=new T.SphereGeometry(.65,8,6),glint=flat(0xe9ff9b),bubble=flat(0x9bcc0d),foam=flat(0xdfff49);
const C=new T.Color();
const ct=56, profile=[
 [-4.8,.05,0x264011],[-2.6,.15,0x375004],[-1.2,.7,0x415d08],[-.63,1.53,0x6d990a],[.09,2.12,0xbdf51c],[.68,2.1,0xeeff84],[1.03,1.66,0xc7f52c],[.87,1.09,0x719c08],[1.55,.38,0x8dc30b],[1.96,.1,0xc5f028]];
const liquid=new T.MeshBasicMaterial({vertexColors:true,side:T.DoubleSide,transparent:true,depthWrite:false,forceSinglePass:true});
function crest(arena){
 const shape=new T.Group();arena.add(shape);
 const pos=new T.BufferAttribute(new Float32Array((ct+1)*profile.length*3),3);
 const rgb=new T.BufferAttribute(new Float32Array((ct+1)*profile.length*4),4),g=new T.BufferGeometry(),ndx=[];
 for(let i=0;i<=ct;i++)for(let k=0;k<profile.length;k++){
  const n=i*profile.length+k;
  const edge=Math.min(1,i/3,(ct-i)/3);
  const alpha=k===0?0:k===1?.41:k===profile.length-1?.5:.97;
  C.set(profile[k][2]).multiplyScalar(.94+.06*Math.sin(i*.91+k*.7));
  rgb.setXYZW(n,C.r,C.g,C.b,alpha*(.25+.75*edge));
  if(k&&i){const m=n-profile.length;ndx.push(m-1,m,n,n,m-1,n-1)}
 }
 g.setAttribute('position',pos);g.setAttribute('color',rgb);g.setIndex(ndx);pos.setUsage(T.DynamicDrawUsage);
 const front=add(shape,g,liquid);front.frustumCulled=false;
 const drops=Array.from({length:12},(_,i)=>add(shape,bead,i%3?foam:glint));
 const globe=add(shape,globes,bubble);add(globe,bead,glint,0,.32,.16).scale.setScalar(.34);
 return {shape,pos,front,drops,globe}
}
function drawWave(o,x,z,A,width,life,seed,span){
 const {shape,pos,front,drops,globe}=o;shape.visible=true;shape.position.set(x,.085,z);shape.rotation.y=A;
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
  const {u,peak,shift,scale}=section(i/ct,width,life,seed);
  const amp=peak*(.94+.16*Math.sin(u*1.97+life*6+seed)+.075*Math.cos(u*3.25-life*3));
  for(let k=0;k<profile.length;k++){
   const [depth,height]=profile[k];pos.setXYZ(i*profile.length+k,u,.03+amp*height,shift+depth*scale)
  }
 }
 pos.needsUpdate=true;
 drops.forEach((spray,j)=>{
  const f=(life*(1.21+.12*(j%4))+j*.39+seed)%1,side=(j+.5)/12;
  spray.visible=true;spray.scale.setScalar((.1+.23*(1-f))*(j%2?.73:1));
  spray.position.set((side-.5)*width+.18*Math.cos(j+f*5),.3+Math.sin(Math.PI*side)*1.96+Math.sin(f*Math.PI)*(.66+(j%3)*.35),1.2+f*1.45)
 })
}

export function prepareWaves({D,waves,G},level) {
  // 只绑定同一场击杀。英雄录像的波列由英雄场景自身生成。
  if (level!=='mythic') return;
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
      body.scale.setScalar(held ? .88*zoom : eggRadius);
      shield.visible=t<crack;
      if (shield.visible) {
        shield.scale.set(1.93,2.33,1.93);
        shield.rotation.y=sec*1.6;
        shield.rotation.z=.17*Math.sin(sec*4);
      }
    }
    warning=closest<=6 ? '避开 '+neighbour+' 号携卵者 · 相距 '+closest.toFixed(1)+' 码' : '';
    if (G.practice?.egg) G.practice.nearCarrier=warning ? neighbour : null;
    let k=0;
    if (level==='mythic') for (const wave of waves) {
      const f=wave.sample(t,poses);
      if (!f) continue;
      const obj=water[k++]??=crest(arena);
      drawWave(obj,f.x,f.z,f.angle,wave.width,f.life,wave.seed,(wave.m-wave.start)/1000);
    }
    for (;k<water.length;k++) water[k].shape.visible=false;
  };
  return {reset(){heldEgg=null;carry.reset();}, get heldEgg(){return heldEgg;},
    get warning() { return warning; }, get failure() { return carry.failure; }};
}
