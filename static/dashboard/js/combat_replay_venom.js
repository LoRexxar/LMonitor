// 只按本场时钟取样，暂停、倒拖和换视角都不会改变机制状态。
import * as T from '../../portal/raid3d/three.module.min.js';

const colors = {lime:0x95ff43, red:0xff3656, violet:0xc084ff, gold:0xffd65a,
    blue:0x51e6ff, fire:0xff7227, white:0xf7fcff, grey:0xaebad0};
const tau = 2*Math.PI;

// 同形状共享网格和材质，尤其是全团头顶的球，避免每颗球单独一次绘制。
function painter(arena) {
    const batches = new Map(), pose = new T.Object3D(), tint = new T.Color();
    function draw(key, geometry, alpha, color, x, y, z, w, h=w, d=w, yaw=0) {
        let batch = batches.get(key);
        if (!batch) {
            batch = {used:0, parts:[], shape:geometry(), material:new T.MeshBasicMaterial({
                transparent:true, opacity:alpha, depthWrite:false, side:T.DoubleSide, toneMapped:false
            })};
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
        draw('orb',()=>new T.SphereGeometry(1,14,10),.98,color,x,y,z,r);
        draw('shine',()=>new T.SphereGeometry(1,8,6),.87,'white',x-r*.33,y+r*.69,z+r*.36,r*.25);
    }
    function dome(x,z,r,color) {
        draw('shield',()=>new T.SphereGeometry(1,24,12,0,tau,0,Math.PI/2),.25,color,x,.24,z,r,1.3*r,r);
    }
    return {reset,flush,ring,bar,link,orb,dome};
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

export function venomEffects(arena, entries, cues) {
    const {reset,flush,ring,bar,link,orb,dome}=painter(arena);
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
            const chosen=entry && (id===selectedId || selectedPlayers.has(id));
            if (entry && !entry.npc && (chosen || style==='carry' || style==='inner' || style==='pair' ||
                style==='wind' || style==='soak' || style==='beam' || style==='shrink' ||
                (style==='ring' && r>=4) || label.includes('找'))) {
                entry.badge=label;
                entry.mechanicColor=colors[color];
            }
            if (style==='bubble') {
                dome(x,z,r+.24*beat,color);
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
                orb(x,(id?3.3:1.25)+.15*beat,z,light?.51:.88,color);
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
