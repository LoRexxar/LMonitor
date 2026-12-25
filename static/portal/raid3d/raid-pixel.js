// 两个场地独立的像素图集。坐标与命中区来自日志或当前训练帧。
import {Vector3} from './three.module.min.js';

const atlas={
    252959:['#157ca3','#31ded6','#ffc461',
        '...3....3','3..23..32','.32.23322','..3232231','3.1221133','232113331','.32134.21','..3211222','111232244','322112113','.31233222','..2112221','.33111223','..3323111','...311223'],
    267861:['#673294','#e852b3','#ffd983',
        '..2.....2','..12...21','3.112.212','.31221211','..3111123','..1211321','221143143','.21111111','..2131331','.311311.3','311.31...','31...33..','.3.....3.'],
    253032:['#157b85','#fe9551','#ffdc73','..2..3','...223','.12212','..2411','.31222','1.1121','12.122','..31..'],
    253180:['#ac2444','#ff693c','#ffcb55','3....2','33.322','13.232','.13211','..2143','131221','111333','13.121','.32211','..31..'],
    257892:['#1164ca','#58e6ff','#c2fcff','.....3','2..332','321221','.31243','..3212','.33..2'],
    268190:['#42652c','#b0ed43','#ffdab4','.3..3','..331','1312.','..3..','.132.','..131','..221','.1221','..112','.1121'],
    268192:['#612689','#c64fe9','#ff89dc','3....2','.31.21','..2133','.11241','211211','1..132','1.21..','..1...'],
    268194:['#566312','#bbe747','#fcfb81','..332','12112','.1213','21144','..11.','..1..'],
    268201:['#7f469d','#c780ec','#ffe6fa','....3','...32','..132','.1322','.1213','.1121','..111'],
    268181:['#ca790d','#ffd548','#fffcb6','....3','3...3','23.33','.3234','..233','..1.2','...12','..122'],
    tank:['#3c70cd','#93beff','#fee6a3','.3222','.2111','..343','22311','21231','22111','.1.11'],
    melee:['#da5626','#ff9d48','#fef6aa','..212','..111','3.343','3.211','.3211','..111','.11.1'],
    ranged:['#883abd','#fba0ff','#ffdeb3','...2.','..122','.1111','3.343','3.211','1.121','.1222'],
    healer:['#168665','#84ffb5','#fff7cb','...3.','..333','...3.','..343','.2121','..121','.1222']
};
function sprite([dark,light,trim,...rows],mirror) {
    const image=document.createElement('canvas'), w=rows[0].length;
    image.width=w*(mirror?2:1)+2;
    image.height=rows.length+2;
    const ctx=image.getContext('2d');
    for(const outline of [true,false]) rows.forEach((row,y)=>[...row].forEach((n,x)=>{
        if(n==='.') return;
        ctx.fillStyle=outline?'#120e23':['',dark,light,trim,'#fff'][n];
        for(const u of mirror?[x+1,w*2-x]:[x+1]) {
            if(outline) ctx.fillRect(u-1,y,3,3);
            else ctx.fillRect(u,y+1,1,1);
        }
    }));
    return image;
}

const marks={
    frost:[8,42,28,127,28,42,8],blessing:[8,8,28,127,28,8,8],
    portal:[28,54,99,99,99,54,28],scar:[48,24,12,62,24,12,6],
    fire:[8,24,26,59,127,119,34],shard:[8,28,62,127,62,28,8],
    cyst:[62,65,93,85,89,64,62]
};
const tau=Math.PI*2;
export function pixelBoard(tide) {
    const canvas=document.createElement('canvas'), floor=document.createElement('canvas');
    const ctx=canvas.getContext('2d'), tile=floor.getContext('2d'), v=new Vector3();
    const sprites=new Map(), cues=[];
    let enabled, camera, last;
    function project(x,z,y=0) {
        v.set(x,y,z).project(camera);
        return [Math.round((1+v.x)*canvas.width/2),Math.round((1-v.y)*canvas.height/2)];
    }
    function line(c,[x,y],[u,w],color,size=1) {
        const n=Math.max(Math.abs(x-u),Math.abs(y-w),1);
        if(n>canvas.width*4) return;
        c.fillStyle=color;
        for(let i=0;i<=n;i++) c.fillRect(Math.round(x+(u-x)*i/n),Math.round(y+(w-y)*i/n),size,size);
    }
    function terrain() {
        const key=camera.matrixWorld.elements.join()+':'+canvas.width+':'+canvas.height;
        if(last===key) return;
        last=key;
        floor.width=canvas.width;
        floor.height=canvas.height;
        tile.fillStyle=tide?'#0d3446':'#1f112f';
        tile.fillRect(0,0,floor.width,floor.height);
        for(let x=-110;x<110;x+=5) for(let z=-110;z<110;z+=5) {
            const corners=[[x,z],[x+5,z],[x+5,z+5],[x,z+5]].map(([a,b])=>project(a,b));
            if(v.z>1 || v.z<0) continue;
            const seed=Math.abs((x*79+z*13+x*z)%17);
            tile.fillStyle=(tide?['#215161','#225869','#255765']:['#46375b','#403255','#443459'])[seed%3];
            tile.beginPath();
            for(const [u,w] of corners) tile.lineTo(u,w);
            tile.fill();
            const [u,w]=project(x+1+seed%3,z+2);
            tile.fillStyle=tide?'#347084':'#655178';
            tile.fillRect(u,w,3,1);
        }
        // 与实景同向同尺度。水窟的浅滩、四个拱门与珊瑚，破封厅的同心砌石、八芒星及镶金立柱。
        function polar(a,r,y=0) {return project(Math.sin(a)*r,Math.cos(a)*r,y);}
        function band(radius,n,color,wave=0) {
            let prev;
            for(let i=0;i<=n;i++) {
                const a=i*tau/n, p=polar(a,radius+wave*Math.cos(8*a));
                if(prev) line(tile,prev,p,color);
                prev=p;
            }
        }
        if(tide) {
            for(const r of [25,55,73,75,79]) band(r,192,r>71?'#419099':'#537778',r>71?2:.9);
            for(let i=0;i<8;i++) line(tile,polar(i*tau/8,26),polar(i*tau/8,54),'#3c767d');
            for(let i=0;i<128;i++) {
                const a=i*tau/128,r=88+4*Math.sin(i*5);
                line(tile,polar(a,r),polar(a,r,5+i%8),'#14435b',10);
                const c=i%4?'#3ba59c':'#f78b71';
                line(tile,polar(a,r-3),polar(a,r-3,6),c,2);
                line(tile,polar(a,r-3,2),polar(a+.018,r-3,5),c,2);
            }
            for(let i=0;i<4;i++) for(const side of [-1,1]) {
                const a=i*tau/4, b=a+side*.14;
                line(tile,polar(b,91),polar(b,91,19),'#367083',10);
                line(tile,polar(b,91,19),polar(a,91,29),'#679fa4',9);
            }
        } else {
            for(let r=6;r<=96;r+=6) band(r,128,r%30?'#382d50':'#997467');
            for(let i=0;i<16;i++) {
                const a=i*tau/16;
                if(i%2) continue;
                line(tile,polar(a,16),polar(a+tau/16,7),'#aa8067');
                line(tile,polar(a+tau/16,7),polar(a+tau/8,16),'#aa8067');
            }
            for(let i=0;i<16;i++) {
                const a=i*tau/16;
                line(tile,polar(a,37),polar(a,96),'#85636a');
                const h=i%4?14:27;
                line(tile,polar(a,105),polar(a,105,h),'#271a43',10);
                line(tile,polar(a,105,h),polar(a,105,h+7),'#bc6fee',4);
                tile.fillStyle='#e1a666';
                for(const y of [4,h]) tile.fillRect(...polar(a,105,y),12,2);
            }
            band(35.6,128,'#be935d');
            band(37.4,128,'#ae7755');
        }
    }
    function glyph(e,x,z,from,age,f,tint) {
        const {style,r,angle=tau,yaw=0,cast}=e;
        const color='#'+tint.toString(16).padStart(6,'0'), center=project(x,z);
        const t=age*.001;
        function circle(a,b,radius) {
            let prev;
            for(let i=0;i<=48;i++) {
                const dir=yaw+angle*(i/48-.5), p=project(a+radius*Math.sin(dir),b+radius*Math.cos(dir));
                if(prev) line(ctx,prev,p,color);
                if(angle!==tau && (!i || i===48)) line(ctx,center,p,color,2);
                prev=p;
            }
        }
        if(style==='swarm'||style==='whirlpool') {
            const water=style==='whirlpool', reach=water?r*(1-Math.max(0,(age+e.a-cast)/(e.b-cast))):r;
            for(let i=0;i<5;i++) {
                const a=i*tau/5+(water?f*.65:0),u=x+Math.sin(a)*reach,w=z+Math.cos(a)*reach;
                circle(u,w,3.5);
                for(let j=0;j<3;j++) {
                    const b=t*8+j*tau/3;
                    ctx.fillStyle=water?'#adffff':'#d4ff47';
                    ctx.fillRect(...project(u+2.7*Math.cos(b),w+2.7*Math.sin(b)),3,2);
                }
            }
            return;
        }
        const scale=style==='darkness'?1-.73*f:style==='shrink'?1-f*2/3:style==='burst'?.22+.78*f:1;
        circle(x,z,r*scale);
        if(style==='beam' && from) line(ctx,center,project(from.x,from.z),color,3);
        if(style==='rain') {
            for(let i=0;i<64;i++) {
                const d=r*Math.sqrt(i/64);
                ctx.fillStyle=color;
                ctx.fillRect(...project(x+d*Math.cos(i*2.4),z+d*Math.sin(i*2.4),1+((i*.57+1-age/820)%1+1)%1*13),1,4);
            }
        }
        const blades=e.label.includes('冰刃');
        if(blades || style==='bubble'||style==='shield'||style==='echo'||style==='darkness') {
            const count=blades?5:style==='darkness'?48:12;
            for(let i=0;i<count;i++) {
                const a=tau*i/count+t*(blades?3:1), d=r*scale;
                const px=x+Math.sin(a)*d,pz=z+Math.cos(a)*d;
                const p=project(px,pz,1+.7*Math.sin(a*3+t));
                if(blades) {
                    line(ctx,p,project(px+2*Math.cos(a),pz-2*Math.sin(a),2),'#fff',2);
                    ctx.fillStyle='#29b4ff';
                    ctx.fillRect(p[0]-1,p[1]-1,3,3);
                } else {
                    ctx.fillStyle=i%2 ? color:'#fff';
                    ctx.fillRect(...p,2,2);
                }
            }
        }
        const mark=e.label.includes('碎片')?'shard':style;
        const stamp=marks[mark];
        if(stamp) {
            const y=center[1]-Math.round(Math.sin(t*5))-(style==='blessing'?17:9);
            for(let i=0;i<stamp.length;i++) for(let j=0;j<7;j++) if(stamp[i] & (1<<j)) {
                ctx.fillStyle=i===1 || j===1?'white':color;
                ctx.fillRect(center[0]+j-3,y+i,1,1);
            }
        }
    }
    function paint(view,entries,{time,w,h,practiceCues}) {
        camera=view;
        const width=Math.min(620,Math.max(320,Math.round(w/2))),height=Math.round(width*h/w);
        if(canvas.width!==width || canvas.height!==height) {
            canvas.width=width;
            canvas.height=height;
            ctx.imageSmoothingEnabled=false;
        }
        terrain();
        ctx.drawImage(floor,0,0);
        for(const cue of cues) glyph(...cue);
        const actors=[];
        function add(key,x,z,y,yaw,dead,id) {
            const [u,b]=project(x,z,y);
            if(v.z>1 || v.z<0) return;
            const size=Math.max(1,Math.min(5,Math.round(canvas.height*1.15/(9*camera.position.distanceTo(v.set(x,y,z))))));
            actors.push({key,u,b,size,dead,id,tip:project(x+Math.sin(yaw)*3,z+Math.cos(yaw)*3,y)});
        }
        for(const {group,actor,npcId,dead} of entries.values()) if(group.visible) {
            const {x,z,y}=group.position;
            add(npcId||actor.role,x,z,y,group.rotation.y,dead,actor.id);
        }
        for(const {npc,at,yaw} of practiceCues||[]) if(npc) add(npc,...at,0,yaw||0,false,npc);
        for(const {key,u,b,size,dead,id,tip} of actors.sort((a,b)=>a.b-b.b)) {
            if(!sprites.has(key)) sprites.set(key,sprite(atlas[key]||atlas.melee,!!atlas[key] && Number.isInteger(key)));
            const img=sprites.get(key);
            ctx.fillStyle='#09182ba8';
            ctx.fillRect(u-4*size,b-size,8*size,2*size);
            if(dead) {line(ctx,[u-2,b-3],[u+2,b+1],'#bbb');continue;}
            if(key!==268181 && key!==268201) line(ctx,[u,b],tip,Number.isInteger(key)?'#ff9758':'#96dfff');
            const bob=Math.round(Math.sin(time*.005+id));
            ctx.drawImage(img,u-Math.floor(img.width*size/2),b-img.height*size+1+bob,img.width*size,img.height*size);
        }
        return canvas;
    }
    return {paint,reset(on){enabled=on;cues.length=0;},effect(...args){if(enabled) cues.push(args);return enabled;}};
}
