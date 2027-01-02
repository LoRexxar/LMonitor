// 只按本场时钟取样，暂停、倒拖和换视角都不会改变机制状态。
import * as T from '../../portal/raid3d/three.module.min.js';
import {createInstancedEffectMaterial} from '../../portal/raid3d/ptr/visual-fx.js?v=10';

const colors = {lime:0x95ff43, red:0xff3656, violet:0xc084ff, gold:0xffd65a,
    blue:0x51e6ff, fire:0xff7227, white:0xf7fcff, grey:0xaebad0};
const tau = 2*Math.PI;

// 同形状共享网格和材质，统一接入 visual-fx.js 实例化着色器（告别所有纯色塑料圈/方条/晶块/传送门）。
function painter(arena, vfxTime) {
    const batches = new Map(), pose = new T.Object3D(), tint = new T.Color();
    function draw(key, geometry, alpha, color, x, y, z, w, h=w, d=w, yaw=0) {
        let batch = batches.get(key);
        if (!batch) {
            let material;
            if (key==='film' || key==='halo') {
                const props={transparent:true,opacity:alpha,depthWrite:false,side:T.FrontSide,toneMapped:false};
                material = new T.MeshBasicMaterial(props);
                material.onBeforeCompile=shader=>{
                    const vary='varying vec3 faceNormal, sight;\n';
                    shader.vertexShader=vary+shader.vertexShader.replace('#include <project_vertex>',
                        '#include <project_vertex>\n faceNormal=normalMatrix*mat3(instanceMatrix)*normal; sight=-mvPosition.xyz;');
                    shader.fragmentShader=vary+shader.fragmentShader.replace('#include <opaque_fragment>',key==='halo'?
                        `diffuseColor.a*=pow(max(0.,dot(normalize(faceNormal),normalize(sight))),3.);
                         #include <opaque_fragment>`:
                        `vec3 n=normalize(faceNormal),v=normalize(sight);
                         float rim=pow(1.-max(dot(n,v),0.),2.);
                         float spark=pow(max(0.,dot(reflect(-v,n),normalize(vec3(-.55,.7,.55)))),19.);
                         float band=sin(n.y*14.+n.x*4.);
                         outgoingLight=mix(outgoingLight,vec3(.97,.65,.98),.32+.27*band)+rim*.65+spark;
                         diffuseColor.a=min(.93,.09+rim+spark+.055*band);
                         #include <opaque_fragment>`);
                };
                material.customProgramCacheKey=()=>key;
            } else {
                const kind = key==='crystal'||key==='blade'||key==='orb'||key==='shield'||key==='veil'||key==='gate'||key==='curl'||key==='bar'
                    ? key : 'arc';
                material = createInstancedEffectMaterial(kind, vfxTime, alpha);
            }
            batch={used:0,parts:[],shape:geometry(),material};
            batches.set(key,batch);
        }
        const index = batch.used++, part = Math.floor(index/64);
        let mesh = batch.parts[part];
        if (!mesh) {
            mesh = new T.InstancedMesh(batch.shape, batch.material, 64);
            mesh.frustumCulled = false;
            mesh.instanceMatrix.setUsage(T.DynamicDrawUsage);
            mesh.renderOrder = Math.round(alpha*20);
            batch.parts.push(mesh);
            arena.add(mesh);
        }
        pose.position.set(x,y,z);
        pose.rotation.y = yaw;
        pose.scale.set(w,h,d);
        pose.updateMatrix();
        mesh.setMatrixAt(index%64,pose.matrix);
        mesh.setColorAt(index%64,tint.setHex(colors[color]));
    }
    function reset() {
        for (const batch of batches.values()) batch.used=0;
    }
    function flush() {
        for (const {parts,used} of batches.values()) parts.forEach((mesh,i)=>{
            mesh.count=Math.min(64,Math.max(0,used-i*64));
            mesh.visible=mesh.count>0;
            if (mesh.visible) {
                mesh.instanceMatrix.needsUpdate=true;
                mesh.instanceColor.needsUpdate=true;
            }
        });
    }
    function ring(x,z,r,color,fill=false,angle=tau,yaw=0) {
        function layer(inner,alpha) {
            draw('arc'+inner+':'+angle,()=>new T.RingGeometry(inner,1,48,1,-(Math.PI+angle)/2,angle)
                .rotateX(-Math.PI/2),alpha,color,x,inner ? .31:.22,z,r,1,r,yaw);
        }
        if (fill) layer(0,.21);
        layer(r>7 ? .975:.91,.94);
    }
    function bar(x,z,yaw,length,width,color,height=.45) {
        draw('bar',()=>new T.BoxGeometry(),.76,color,x,height,z,width,.28,length,yaw);
    }
    function link(x,z,x2,z2,color,width=.31) {
        bar((x+x2)/2,(z+z2)/2,Math.atan2(x2-x,z2-z),Math.hypot(x2-x,z2-z),width,color,.8);
    }
    function orb(x,y,z,r,color) {
        draw('orb',()=>new T.SphereGeometry(1,16,12),.96,color,x,y,z,r);
    }
    function dome(x,z,r,color) {
        draw('shield',()=>new T.SphereGeometry(1,24,12,0,tau,0,Math.PI/2),.25,color,x,.24,z,r,1.3*r,r);
    }
    return {reset,flush,ring,bar,link,orb,dome,draw};
}

export function bindMechanics(select, cues, jump, signal) {
    if (!select) return;
    const times = new Map();
    select.replaceChildren(new Option('定位机制',''));
    for (const cue of cues) {
        const {a,b,label} = cue;
        const key = label.split(' · ')[0];
        const list = times.get(key) || [];
        if (list.length && a-list.at(-1).a < 2000) continue;
        const lead=cue.style==='inner'?3500:550;
        list.push({a,t:Math.min(b-1,a+Math.min(lead,Math.floor((b-a)/2)))});
        times.set(key,list);
    }
    for (const [key, list] of times) {
        const group = document.createElement('optgroup');
        group.label = key;
        for (const {t} of list) {
            const stamp = Math.floor(t/60000)+':'+String(Math.floor(t/1000)%60).padStart(2,'0');
            group.append(new Option(stamp+'  '+key,String(t)));
        }
        select.append(group);
    }
    select.hidden = !times.size;
    select.addEventListener('change',()=>{
        if (select.value) jump(Number(select.value));
        select.value = '';
    },{signal});
}

export function venomEffects(arena, entries, cues, effect) {
    const vfxTime = {value: 0};
    const {reset,flush,ring,bar,link,orb,dome,draw}=painter(arena, vfxTime);
    // 装饰只取当前有效事件，不修改原有判定圈、命中记录与训练结算。
    function detail(e,x,z,from,age,f) {
        const {style,color,r,label}=e, t=age*.001;
        const crystal=(px,y,pz,w,h,yaw,c=color)=>draw('crystal',()=>new T.OctahedronGeometry(),
            .88,c,px,y,pz,w,h,w*.55,yaw);
        const arc=(y,scale,yaw,c)=>draw('curl',()=>new T.TorusGeometry(1,.045,6,28,4.6).rotateX(1.18),
            .84,c,x,y,z,scale,scale,scale,yaw);
        if (style==='bubble' || style==='shield' || style==='echo') {
            if(style==='bubble') {
                draw('film',()=>new T.SphereGeometry(1,36,22),.8,color,x,.16,z,r,r*1.28,r,t);
                for(let i=0;i<24;i++) {
                    const a=tau*i/24+t*.67,h=(i*.382+t*.26)%1;
                    draw('halo',()=>new T.SphereGeometry(1,12,8),.68,'white',
                        x+r*.95*Math.sin(a),.3+h*2,z+r*.95*Math.cos(a),.34+.57*h);
                }
            } else if(style==='shield') {
                for(let i=0;i<10;i++) {
                    const a=i*tau/10+t;
                    crystal(x+.85*r*Math.sin(a),.62*r,z+.85*r*Math.cos(a),.54,.55*r,a,'blue');
                }
            } else for(let i=0;i<2;i++) arc(.55*r,r*.87,t*1.8+i*tau/3,i?'white':color);
        } else if (style==='frost' || style==='blessing' || label.includes('碎片')) {
            const h=style==='blessing'?3.3:style==='frost' && e.id?3.3:1.25;
            for(let i=0;i<6;i++) {
                const a=i*tau/6+2*t;
                crystal(x+Math.sin(a),h+.48*Math.cos(a*3+t),z+Math.cos(a),.31,i%2?.47:.94,a,i%2?color:'white');
            }
            if(style==='frost') {
                draw('halo',()=>new T.SphereGeometry(1,12,8),.68,color,x,h,z,2.25);
                crystal(x,h,z,.94,1.57,t*2);
            }
            if (style==='blessing') arc(h,1.25,t,'gold');
        } else if (label.includes('冰刃')) {
            for(let i=0;i<5;i++) {
                const a=i*tau/5+3*t;
                draw('blade',()=>new T.ExtrudeGeometry(new T.Shape().moveTo(0,0).quadraticCurveTo(.5,.68,2,1)
                    .quadraticCurveTo(.75,1.06,0,.36).closePath(),{depth:.075,bevelEnabled:false}),
                    .93,i%2?'white':'blue',x+Math.sin(a)*r*.82,2,z+Math.cos(a)*r*.82,1.4,1.45,1.8,a);
            }
        } else if (style==='beam' && from && label.includes('喷射')) {
            for(let i=0;i<14;i++) {
                const u=(t*1.6+i/14)%1;
                crystal(from.x+(x-from.x)*u,.7+Math.sin(Math.PI*u)*2,from.z+(z-from.z)*u,.3,.46,u*tau,i%3?color:'white');
            }
        } else if (style==='swarm') {
            for(let i=0;i<5;i++) for(let j=0;j<3;j++) {
                const a=i*tau/5, v=age*.008+tau*j/3;
                const px=x+r*Math.sin(a)+2.7*Math.cos(v), pz=z+r*Math.cos(a)+2.7*Math.sin(v);
                for(const side of [-1,1]) crystal(px+side*.56,1.2+.31*Math.sin(29*t+j),pz,.48,.32,v,'lime');
            }
        } else if (style==='portal') {
            draw('gate',()=>new T.TorusGeometry(1,.13,8,36),.93,color,x,r,z,r*.76,r,r,t);
            draw('veil',()=>new T.CircleGeometry(1,32),.69,'violet',x,r,z,r*.76,r,r,t);
        } else if (style==='fan') {
            // 仅作方向纹理，扇形起止、半径和判定时间仍完全来自原事件。
            for(let i=0;i<4;i++) {
                const phase=(f*2+i/4)%1, d=r*phase;
                draw('ripple'+e.angle,()=>new T.RingGeometry(.86,1,36,1,-(Math.PI+e.angle)/2,e.angle)
                    .rotateX(-Math.PI/2),.42,color,x,.38+.35*phase,z,d,1,d,e.yaw);
                for(let j=0;j<12;j++) {
                    const a=e.yaw+(j/12-.46)*e.angle;
                    crystal(x+Math.sin(a)*d,.55,z+Math.cos(a)*d,.22,.73+.45*Math.sin(j*13+t*7),a,j%4?color:'white');
                }
            }
        } else if (style==='darkness' || style==='scar') {
            const reach=style==='darkness'?r*(1-.73*f):r;
            for(let i=0;i<16;i++) {
                const a=(e.yaw||0)+(i/15-.5)*(e.angle||tau);
                crystal(x+reach*Math.sin(a),.68,z+reach*Math.cos(a),.28,1+.55*Math.sin(i+t*6),a,color);
            }
        }
    }
    function live(id) {
        const entry=entries.get(id);
        return entry?.group.visible && !entry.stale && !entry.dead ? entry : null;
    }
    // 按秒索引，逐帧只访问当前时间窗，长驻地板不随回放速度丢失。
    const windows = new Map();
    for (const e of cues) {
        for (let t=Math.floor(e.a/1000); t*1000<e.b; t++) {
            if (!windows.has(t)) windows.set(t,[]);
            windows.get(t).push(e);
        }
    }
    return ({time,ready,layers,selectedId,selectedPlayers,practiceCues})=>{
        vfxTime.value = time * 0.001;
        reset();
        const labels = new Set();
        let inner=0, toxin=0, unknown=0, green=0, purple=0;
        // 练习只绘制重新结算的物件，不能再叠加原击杀的接球和进门结果。
        const rows = ready && layers.mechanics ? practiceCues ?? windows.get(Math.floor(time/1000)) : null;
        for (const e of rows || []) {
            const {a,b,r,color,style,id,at,yaw,cast,label}=e;
            if (time<a || time>=b) continue;
            const entry=live(id), from=live(e.source)?.group.position;
            const p=entry?.group.position;
            if (!p && !at) continue;
            const x=p?.x ?? at[0], z=p?.z ?? at[1];
            const age=time-a, f=age/(b-a), beat=Math.sin(age*.007);
            const motion=e.motionMs??age;
            if (effect && !effect(e,x,z,from,motion,f,colors[color])) detail(e,x,z,from,motion,f);
            const chosen=entry && (id===selectedId || selectedPlayers.has(id));
            if (entry && !entry.npc && (chosen || style==='carry' || style==='inner' || style==='pair' ||
                style==='wind' || style==='soak' || style==='beam' || style==='shrink' ||
                (style==='ring' && r>=4) || label.includes('找'))) {
                entry.badge=label;
                entry.mechanicColor=colors[color];
            }
            if (style==='bubble') {
                if (!effect) dome(x,z,r+.24*beat,color);
                ring(x,z,r,color);
                for (let i=0;i<6;i++) {
                    const axis=i*tau/6+age*.001;
                    orb(x+Math.sin(axis)*r,1+.8*Math.sin(age*.003+i),z+Math.cos(axis)*r,.45,color);
                }
                if (age<2400) labels.add(label+(e.estimated?' · 位置示意':''));
            } else if (style==='whirlpool' || style==='swarm') {
                const water=style==='whirlpool';
                const reach=water ? r*(1-Math.max(0,(time-cast)/(b-cast))) : r;
                for (let j=0;j<5;j++) {
                    const axis=j*tau/5+(water ? f*.65 : 0);
                    const px=x+Math.sin(axis)*reach, pz=z+Math.cos(axis)*reach;
                    ring(px,pz,3.5,color,true);
                    for (let i=0;i<3;i++) {
                        const theta=age*.008+tau*i/3;
                        orb(px+2.7*Math.cos(theta),.85+.35*beat,pz+2.7*Math.sin(theta),.58,color);
                    }
                }
                labels.add(label+' · 示意');
            } else if (style==='rain') {
                for (let i=0;i<64;i++) {
                    const axis=i*2.4, reach=r*Math.sqrt(i/64);
                    const h=1+((i*.57+1-age/820)%1+1)%1*13;
                    bar(x+reach*Math.cos(axis),z+reach*Math.sin(axis),0,1.2,.13,color,h);
                }
                labels.add(label);
            } else if (style==='frost' || style==='blessing') {
                const light=style==='blessing';
                if(light || !effect) orb(x,(id?3.3:1.25)+.15*beat,z,light?.51:.88,color);
                ring(x,z,r,color,!light);
                if (chosen || age<1000) labels.add(label);
            } else if (style==='darkness') {
                const radius=r*(1-.73*f);
                ring(x,z,radius,'gold');
                ring(x,z,radius+1,color);
                for (let i=0;i<48;i++) {
                    const axis=tau*i/48;
                    bar(x+Math.sin(axis)*(radius+2),z+Math.cos(axis)*(radius+2),axis+tau/4,
                        (radius+2)*tau/48,2,color,1.5+Math.sin(age*.003+i));
                }
                labels.add('窒息黑暗 · 壁垒收缩示意');
            } else if (style==='portal' || style==='scar') {
                ring(x,z,r,color,true);
                ring(x,z,r*(.65+.1*beat),color);
                if (style==='portal') {
                    for (let i=0;i<3;i++) {
                        const axis=age*.002+i*tau/3;
                        orb(x+Math.cos(axis)*r,1.6+.75*Math.sin(i+age*.004),z+Math.sin(axis)*r,.48,color);
                    }
                }
                if (age<1200) labels.add(label+' · 范围示意');
            } else if (style==='ball' || style==='carry') {
                if (color==='lime') green++; else purple++;
                const carried=style==='carry';
                const y=(carried?3.5:1.5)+.22*beat;
                orb(x,y,z,carried ? .85:1.17,color);
                ring(x,z,r,color,true);
                if (carried) ring(x,z,r*1.25,color);
            } else if (style==='toxin') {
                toxin++;
                if (e.merged) {
                    entry.badge=e.green+' 层';
                    orb(x,3.2,z,.53,'gold');
                } else {
                    if (e.green==null) unknown++;
                    for (let i=0;i<4;i++) {
                        const angle=age*.0015+i*tau/4;
                        orb(x+r*Math.sin(angle),2.9+.14*beat,z+r*Math.cos(angle),.57,e.green==null?'grey':i<e.green?'lime':'red');
                    }
                    if (chosen) entry.badge=e.green==null?'球色未知':(4-e.green)+' 红 '+e.green+' 绿';
                }
            } else if (style==='pair' || style==='beam' || style==='break') {
                if (from) link(x,z,from.x,from.z,color,style==='pair'?.7:.36);
                ring(x,z,r,color,true);
                if (style==='pair' && from) ring(from.x,from.z,r,color);
                labels.add(!id && style==='beam' ? label+' · 来源示意' : label);
            } else if (style==='orbit') {
                const radius=Math.hypot(x,z), angle=Math.atan2(z,x)+age*.002/Math.max(10,radius);
                const ox=radius*Math.cos(angle), oz=radius*Math.sin(angle);
                ring(ox,oz,r,color,true);
                orb(ox,1.1,oz,.86,color);
                for (let i=1;i<=4;i++) {
                    const tail=angle-i*1.7/radius;
                    orb(radius*Math.cos(tail),.55,radius*Math.sin(tail),.62-i*.11,color);
                }
                if (age<3000) labels.add('教徒绕井 · 轨迹示意');
            } else if (style==='cross' || style==='storm') {
                const cross=style==='cross', n=cross?4:7, reach=cross?age*.016:3+41*f;
                for (let i=0;i<n;i++) {
                    const axis=i*tau/n+(cross?0:3.42*f);
                    const px=x+Math.sin(axis)*reach, pz=z+Math.cos(axis)*reach;
                    if (cross) bar(px,pz,axis,3.6,.78,color);
                    else ring(px,pz,r,color,true);
                    orb(px,.95,pz,cross ? .83:1.35,color);
                }
                labels.add(label+' · 轨迹示意');
            } else if (style==='fan') {
                ring(x,z,r,color,true,e.angle,yaw);
                for (const angle of [yaw-e.angle/2,yaw+e.angle/2]) {
                    bar(x+Math.sin(angle)*r/2,z+Math.cos(angle)*r/2,angle,r,time>=cast ? .85:.27,color);
                }
                labels.add(label);
            } else if (style==='shell' || style==='spit') {
                const shell=style==='shell', range=shell?47:43;
                for (const offset of shell?[-.39,0,.39]:[0]) {
                    const axis=yaw+offset, dx=Math.sin(axis), dz=Math.cos(axis);
                    if (time<cast) bar(x+dx*range/2,z+dz*range/2,axis,range,.18,color);
                    else {
                        const reach=(time-cast)/(b-cast)*range;
                        const tail=Math.min(reach,shell?3:12);
                        bar(x+dx*(reach-tail/2),z+dz*(reach-tail/2),axis,tail,1,color);
                        orb(x+dx*reach,1,z+dz*reach,shell?1.7:.65,color);
                        if (shell) ring(x+dx*reach,z+dz*reach,r,color);
                    }
                }
                labels.add(label+' · 轨迹示意');
            } else if (style==='waves') {
                const axis=Math.atan2(-x,-z);
                for (let i=0;i<3;i++) {
                    const step=(age-2000*i)/2450;
                    if (step<0 || step>1) continue;
                    const px=x+Math.sin(axis)*78*step, pz=z+Math.cos(axis)*78*step;
                    bar(px,pz,axis+Math.PI/2,2*r,1.35,color,.96);
                    for (let j=-7;j<=7;j++) orb(px+2*j*Math.cos(axis),1.15+.35*Math.sin(j+beat),pz-2*j*Math.sin(axis),1.07,color);
                }
                labels.add(label+' · 浪向示意');
            } else if (style==='sweep') {
                const axis=-.48+1.94*f;
                bar(x+Math.sin(axis)*41.5,z+Math.cos(axis)*41.5,axis,83,r*2,color,.65);
                labels.add(label+' · 扫场示意');
            } else if (style==='burst') {
                ring(x,z,r*(.22+.78*f),color,f<.42);
                if (age<650) labels.add(label);
            } else {
                const size=style==='shrink'?r*(1-f*2/3):r;
                ring(x,z,size,color,['pool','soak','cyst','shrink','inner'].includes(style));
                if (style==='shield' || style==='echo') dome(x,z,r,color);
                if (style==='echo' && entry) entry.badge=label;
                if (style==='cyst') orb(x,1.2,z,1.5+.2*beat,color);
                if (style==='fire') {
                    for (let i=0;i<3;i++) orb(x+Math.sin(i*2),1.2+.55*Math.sin(i+age*.008),z+Math.cos(i*2),.57,color);
                }
                if (style==='wind') {
                    for (let i=0;i<5;i++) orb(x+Math.cos(age*.005+i)*r,i*.63+.4,z+Math.sin(age*.005+i)*r,.35,color);
                }
                if (style==='soak') ring(x,z,r*(1-.32*((age/1050)%1)),color);
                if (style==='inner') inner++;
                else if (age<1850 || chosen || style==='shrink' || style==='soak') labels.add(label);
            }
        }
        flush();
        return [toxin && '螺旋毒素 · 合计四红四绿消除', unknown && '灰球颜色未确认', inner && '井内 '+inner+' 人',
            green && '绿球 '+green, purple && '紫球 '+purple, ...labels].filter(Boolean).slice(0,4).join(' · ');
    };
}
