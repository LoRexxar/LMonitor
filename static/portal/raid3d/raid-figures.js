// 在场景加载时生成截面网格，同一关节的所有部件合成一次绘制。坐标以码为单位，正 Z 是正面。
import * as T from './three.module.min.js';
const tau = Math.PI*2;
const tint = c => new T.Color(c);

export class Relief {
    xyz = [];
    rgb = [];
    faces = [];

    // 依次连接截面，保留同一条棱，避免弯曲的角、尾、触须在拐点翻转。
    sweep(path, start, end=start, sides=10, ridge=0) {
        const n = path.length, centers=path.map(([x,y,z])=>new T.Vector3(x,y,z));
        let u;
        for (let i=0;i<n;i++) {
            const axis=centers[Math.min(n-1,i+1)].clone().sub(centers[Math.max(0,i-1)]).normalize();
            if (!u) u=Math.abs(axis.x)>.88 ? new T.Vector3(0,0,1) : new T.Vector3(1,0,0);
            const v=new T.Vector3().crossVectors(axis,u).normalize();
            u=new T.Vector3().crossVectors(v,axis);
            const base=this.xyz.length/3, r=path[i][3], h=path[i][4]??r;
            const color=tint(start).lerp(tint(end),i/(n-1));
            for (let j=0;j<sides;j++) {
                const a=tau*j/sides, f=j%2 ? 1-ridge : 1;
                const p=centers[i].clone().addScaledVector(u,Math.cos(a)*r*f).addScaledVector(v,Math.sin(a)*h*f);
                this.xyz.push(p.x,p.y,p.z);
                this.rgb.push(color.r*f,color.g*f,color.b*f);
                if (i) {
                    const b=base+j, c=base+(j+1)%sides;
                    this.faces.push(b-sides,c-sides,b,b,c-sides,c);
                }
            }
        }
        return this;
    }

    oval([x,y,z],[a,b,c],color,tilt=0,sides=12,steps=8) {
        const path=[];
        for (let i=0;i<=steps;i++) {
            const angle=Math.PI*(i/steps-.5), r=Math.cos(angle), d=b*Math.sin(angle);
            path.push([x,y+d*Math.cos(tilt),z+d*Math.sin(tilt),a*r,c*r]);
        }
        return this.sweep(path,tint(color).multiplyScalar(.46),color,sides);
    }

    // 鳍面、披甲接缝和水晶的分面沿边缘提亮。
    fan(origin,edge,base,tip) {
        const i=this.xyz.length/3;
        for (const [j,p] of [origin,...edge].entries()) {
            this.xyz.push(...p);
            const c=tint(j ? tip : base);
            this.rgb.push(c.r,c.g,c.b);
            if (j>1) this.faces.push(i,i+j-1,i+j);
        }
        return this;
    }

    mesh(mat) {
        const g=new T.BufferGeometry();
        g.setAttribute('position',new T.Float32BufferAttribute(this.xyz,3));
        g.setAttribute('color',new T.Float32BufferAttribute(this.rgb,3));
        g.setIndex(this.faces);
        g.computeVertexNormals();
        return new T.Mesh(g,mat);
    }
}

const sea=0x07516d, jade=0x12bebf, ice=0xb3fff7, pearl=0xfff5d4, gold=0xf9b25a;
const ink=0x201532, shell=0x49388b, amethyst=0x9845bc, flare=0xf5a4ff, bone=0xdfab83;
const mirror=[-1,1];

// 潮缚石窟。尾鳍、肩鳍和下颚分开摆动，鳍骨与鳍膜共用边缘顶点。
function flipper(part,s,x,y,z,w,h,l) {
    const origin=[s*x,y,z], edge=[];
    for (let i=0;i<=6;i++) {
        const f=i/6, a=w*(1-.58*f*f);
        const tip=[s*(x+a),y+h*(1-f*1.45),z-l*f];
        if (i) edge.push([s*(x+.78*a),tip[1]+h*.09,tip[2]+l*.07]);
        edge.push(tip);
        part.sweep([[...origin,w*.044],[s*(x+.6*a),y+(tip[1]-y)*.6,tip[2]+l*f*.28,w*.024],[...tip,0]],sea,i ? ice : gold,6);
    }
    part.fan(origin,edge,sea,jade);
}

function tideBody() {
    const p=new Relief();
    p.sweep([[0,-2.4,-2.4,.2],[0,-2,-2,1.08],[0,-1.28,-.72,1.44,1.36],
        [0,-.38,-.12,1.83,1.62],[0,.63,-.16,1.95,1.42],[0,1.32,-.38,1.35,1.2],
        [0,1.88,.1,1.1,1.22],[0,2.1,.74,.44]],sea,0x1496ae,24,.04);
    for(let i=0;i<6;i++) {
        const w=1.02+.22*Math.sin(i*.9), y=-1.56+.52*i, z=.51+.85*Math.sin(i*.52+.17);
        p.sweep([[0,y-.47,z-.2,.18,.09],[0,y,z,w,.29],[0,y+.22,z-.06,w*.86,.25]],0x367983,0xffefbb,14);
    }
    for(const s of mirror) {
        for(let i=0;i<4;i++) {
            const y=.85-i*.55, x=1.4-i*.09;
            p.sweep([[s*x,y,.12,.73],[s*(x+.5),y+.33,-.42,.54],[s*(x+.87),y+.57,-1.17,.02]],sea,i===0?gold:jade);
            p.sweep([[s*(x+.25),y-.18,.34,.06],[s*(x+.58),y+.21,-.37,.109],
                [s*(x+.89),y+.57,-1.16,0]],0x1a7c9d,i===0?pearl:ice,8);
        }
        p.sweep([[s*.74,1.07,-.45,.37],[s*1.46,1.42,-1.06,.39],[s*1.81,1.66,-1.8,.19],
            [s*2.02,2.24,-2.75,.02]],0x965228,gold);
        for(let i=0;i<6;i++) {
            const a=i*.31;
            p.oval([s*Math.sin(a)*1.93,.13+a*.41,Math.cos(a)*1.69-.12],[.13,.13,.13],i%2?ice:gold,0,8,5);
        }
    }
    p.sweep([[0,-.6,1.6,0],[0,.29,1.68,.42,.26],[0,.7,1.41,.22,.23],[0,.96,1.2,0]],gold,pearl,8);
    p.oval([0,.27,1.89],[.219,.38,.13],jade);
    return p;
}
function tideHead() {
    const p=new Relief();
    p.oval([0,.16,.45],[1.27,1.2,1.49],sea,.16,20,14);
    p.sweep([[0,.38,.21,1.1,.85],[0,.03,1.19,1.21,.65],[0,-.18,2.11,.85,.47],
        [0,-.21,2.42,.66,.29],[0,-.26,2.48,0]],sea,0x52d6d4,16);
    for (const s of mirror) {
        flipper(p,s,.91,.2,.4,1.78,1.42,2.35);
        p.sweep([[s*.61,.82,.28,.47],[s*1.07,1.55,-.31,.32],
            [s*1.38,1.96,-1.09,.2],[s*1.51,2.6,-1.58,0]],0x91603a,pearl,12,.13);
        p.oval([s*.95,.17,1.43],[.36,.22,.4],ink,-.18);
        p.oval([s*1.08,.2,1.57],[.235,.134,.26],0xffcc41,-.26);
        p.oval([s*1.21,.22,1.7],[.055,.124,.061],0x322022);
        p.sweep([[s*.5,.33,1.86,.06],[s*1.05,.5,1.42,.22],[s*1.67,1.17,.08,0]],gold,pearl);
        for (let i=0;i<4;i++) p.sweep([[s*(.68+.07*i),-.47,2.18-.28*i,.11],
            [s*(.61+.08*i),-.95+.06*i,2.25-.28*i,0]],pearl,ice,7);
        p.sweep([[s*.58,-.24,2.08,.15],[s*.96,-.28,2.39,.118],[s*1.32,-.51,2.61,.09],
            [s*1.58,-.85,2.68,.072],[s*1.83,-1.08,2.6,.054],[s*2.11,-1.25,2.38,.038],[s*2.29,-1.3,2.05,0]],gold,ice,8);
        p.sweep([[s*1.1,-.28,.99,.1],[s*1.51,-.41,.64,.134],[s*1.9,-.36,-.55,0]],jade,pearl);
        for(let i=0;i<5;i++) p.oval([s*(1.21+i*.125),.41+i*.17,.64-i*.16],[.08,.09,.105],ice,0,7,4);
    }
    p.sweep([[0,.22,1.82,.05],[0,.86,1.28,.35],[0,1.59,.43,.2],[0,2.06,-.36,.01]],gold,ice);
    p.oval([0,1.01,1.27],[.21,.36,.23],ice,-.41);
    return p;
}
function tideTail() {
    const p=new Relief();
    p.sweep([[0,0,0,1.03],[-.32,-.52,-1.31,.89],[0,-.67,-2.63,.62],[1.1,-.57,-3.49,.46],
        [2.22,-.11,-3.87,.34],[2.63,.6,-4.37,.24]],sea,jade,16,.08);
    for(const s of mirror) flipper(p,s,s*2.63,.6,-4.37,1.32,1.77,1.61);
    p.sweep([[2.17,.05,-3.89,.41],[2.45,.3,-4.06,.39],[2.59,.55,-4.26,.28]],0xab612b,pearl,12,.16);
    p.fan([0,-.21,-2.7],[[0,.85,-.29],[-.22,1.01,-1.92],[0,.39,-1.68],[.2,.85,-2.79],[.66,.02,-2.92],[1.22,.49,-3.6],[1.57,-.38,-3.67]],sea,jade);
    return p;
}

// 破封场地。重叠背甲、分节步足、镰肢和腹部的发光节理共同构成轮廓。
function eclipseBody() {
    const p=new Relief();
    p.oval([0,.1,-1.06],[2.24,2.18,3.04],ink,.29,24,16);
    for(let i=0;i<5;i++) {
        const z=1.1-i*1.05, w=1.48+Math.sin(i*.8+.2)*.68, y=.63+.49*Math.sin(i*.86+.3);
        p.sweep([[0,y-.67,z+.88,w*.73,.91],[0,y,z+.19,w,1.29],[0,y+.3,z-.12,w*1.05,1.22],
            [0,y+.51,z-1.09,w*.44,.68],[0,y+.81,z-1.44,0]],ink,i%2?amethyst:shell,16,.09);
        p.sweep([[0,y+1.14,z,.25],[0,y+1.73,z-.42,.21],[0,y+1.96,z-1.22,0]],amethyst,flare);
        for(const s of mirror) {
            p.sweep([[s*.13,y+1.41,z,.06],[s*w*.68,y+1.14,z+.04,.11],
                [s*w*.94,y+.48,z-.12,.082],[s*w*1.05,y-.28,z-.54,0]],flare,amethyst,6);
            p.sweep([[s*w*.96,y+.39,z,.21],[s*w*1.17,y-.28,z-.59,.3],
                [s*w*1.11,y-.85,z-1.04,0]],shell,0x9b65cd,7);
        }
    }
    for(const s of mirror) {
        p.sweep([[s*1.26,1.05,.1,1.06],[s*2.23,1.92,-.57,.88],[s*2.71,2.8,-1.33,.57],
            [s*2.95,3.85,-2.14,.34],[s*2.62,4.61,-2.49,0]],ink,shell,12,.19);
        for(let i=0;i<4;i++) {
            const a=i*.53, x=1.52+i*.38;
            p.sweep([[s*x,a+1,.23-a,.15],[s*(x+.61),a+1.59,-.28-a,.23],[s*(x+.92),a+2.18,-1.14-a,0]],shell,i?bone:flare);
        }
    }
    return p;
}

function eclipseHead() {
    const p=new Relief();
    p.oval([0,0,.2],[1.65,1.63,1.39],ink,0,20,12);
    for(const s of mirror) {
        p.sweep([[s*.23,-.73,1.26,.06],[s*.84,.65,1.24,.51],[s*1.46,1.24,.42,.56],
            [s*1.61,2.04,-.41,.3],[s*1.28,2.63,-.81,0]],shell,0xc878ee,10,.17);
        for(let j=0;j<3;j++) {
            p.oval([s*(.46+j*.38),.15-j*.15,1.45-j*.18],[.23,.157,.2],0xff7826);
            p.oval([s*(.46+j*.38),.18-j*.15,1.57-j*.18],[.135,.107,.12],pearl);
        }
        p.sweep([[s*1,-.48,.69,.42],[s*1.28,-1.01,1.62,.3],[s*.85,-1.33,2.27,.21],
            [s*.32,-.93,2.55,0]],0xac6947,pearl,10,.11);
        for(let i=0;i<3;i++) p.sweep([[s*(.25+.25*i),-.51,1.3,.136],[s*(.23+.26*i),-.96,1.63,0]],bone,pearl,6);
    }
    p.sweep([[0,-.29,1.24,.04],[0,.91,1.34,.69],[0,1.94,.48,.25],[0,2.66,.18,.01]],amethyst,shell,8,.24);
    p.oval([0,.98,1.71],[.22,.43,.17],flare,-.23);
    return p;
}
function sickle(s) {
    const p=new Relief();
    p.sweep([[0,0,0,.56],[s*1.43,.46,.46,.78],[s*2.11,.77,1.87,.58],
        [s*2.14,.92,2.21,.44]],ink,shell,12,.15);
    p.sweep([[s*2.09,.81,1.57,.33],[s*2.24,.86,2.07,.67],[s*1.94,.27,2.92,.48],
        [s*1.34,-.54,3.68,.3],[s*.14,-1.53,4.24,0]],amethyst,bone,10,.21);
    p.sweep([[s*1.73,.63,1.36,.29],[s*2.46,1.07,1.68,.57],[s*2.97,1.9,1.31,.29],
        [s*3.09,2.39,.94,0]],ink,flare,8,.16);
    p.sweep([[s*2.42,1.27,2.3,.08],[s*2.39,.41,2.89,.12],[s*1.63,-.51,3.78,.08],
        [s*.14,-1.53,4.24,0]],flare,pearl,7);
    for(let i=0;i<3;i++) p.sweep([[s*(1.82-.26*i),i*-.32,2.6+.38*i,.21],[s*(1.1-.29*i),-.15-.33*i,2.6+.3*i,0]],ink,bone);
    return p;
}
function legs(s) {
    const p=new Relief();
    for (let i=0;i<3;i++) {
        const z=1.06-1.64*i,x=2.92+.68*Math.sin(i*1.57), bend=1.68-1.51*i;
        p.sweep([[s*.88,0,z,.47],[s*x*.76,.61,z+.62*bend,.44],[s*x,1.25,z+bend,.53],
            [s*(x+.55),.45,z+bend,.39],[s*(x+1),-1.5,z+1.31*bend,.27],
            [s*(x+.84),-3.2,z+1.6*bend,0]],ink,shell,10,.15);
        p.sweep([[s*x*.87,1,z+bend,.42],[s*x,1.53,z+bend,.31],[s*(x+.37),2,z+bend-.27,0]],shell,flare);
        p.sweep([[s*(x+.49),.6,z+bend,.43],[s*(x+.64),.19,z+1.04*bend,.51],
            [s*(x+.99),-.87,z+1.19*bend,.28],[s*(x+1),-1.76,z+1.35*bend,0]],shell,amethyst,8,.14);
        p.sweep([[s*(x+1),-1.62,z+1.34*bend,.16],[s*(x+1),-1.87,z+1.38*bend,.245],
            [s*(x+.84),-3.2,z+1.6*bend,0]],0x603354,bone,7);
    }
    return p;
}

// 小怪保留功能轮廓。卵静止，霜鳞鱼有背帆，甲虫用分节外壳，与远程浮游单位区分。
function addBody(npc) {
    const p=new Relief();
    if (npc===268201) {
        p.oval([0,.88,0],[.68,.99,.68],0xe1a1ff);
        for(let i=0;i<7;i++) {
            const x=Math.sin(i*tau/7),z=Math.cos(i*tau/7);
            p.sweep([[x*.35,0,z*.35,.22],[x*.65,.6,z*.65,.21],[x*.44,1.45,z*.44,.085],[0,1.85,0,0]],ink,shell,6);
        }
    } else if(npc===268181) {
        // 友方位置用琥珀色圣光信标表示。
        p.sweep([[0,0,0,.72],[0,.17,0,.93],[0,.31,0,.65],[0,1.15,0,0]],0x87512f,gold);
        p.sweep([[0,.55,0,0],[0,1.83,0,.59],[0,3.24,0,0]],gold,pearl,6);
        for(const s of mirror) for(let i=0;i<3;i++)
            p.sweep([[s*.2,.94+.3*i,0,.06],[s*.78,1.1+.43*i,0,.15],[s*(1+.18*i),1.64+.47*i,0,0]],gold,pearl,6);
    } else if (npc===268190) {
        p.sweep([[0,0,0,1.11],[0,1,-.38,.93],[0,2.13,-.53,.85],[0,3.08,.17,1.06],[0,2.93,1.1,.51]],ink,0x81d03e,12,.18);
        for (let i=0;i<8;i++) {
            const x=Math.cos(i*tau/8),y=Math.sin(i*tau/8);
            p.sweep([[x*.85,3+y*.85,.36,.27],[x*.72,3+y*.72,1.24,.17],[x*.42,2.95+y*.42,1.68,0]],shell,pearl,6);
        }
    } else if (npc===268194 || npc===268192) {
        const beetle=npc===268194;
        p.oval([0,.91,-.35],[.85,.82,1.04],beetle?0xc8f64c:amethyst);
        p.oval([0,.73,.55],[.71,.56,.58],shell);
        for (const s of mirror) {
            p.oval([s*.29,.78,1.01],[.15,.13,.14],gold);
            for(let i=0;i<3;i++) {
                const z=.55-i*.58;
                p.sweep([[s*.43,.84,z,.18],[s*(beetle?1.02:1.53),beetle ? .95:1.68,z,.19],
                    [s*(beetle?1.32:2),.03,z*1.78,0]],ink,beetle?bone:flare,6);
            }
        }
    } else {
        const fish=npc===257892, big=npc===253180;
        const c=fish ? 0x61dcff : big ? 0xe74d22 : 0xff8841;
        p.oval([0,1.21,0],[.67,.84,fish?1.37:.7],fish?jade:0x368a97,.14);
        p.oval([0,1.54,.55],[.72,.54,.53],c);
        p.fan([0,1.43,.44],[[0,2.14,.54],[0,2.78,-.2],[0,2.2,-.84],[0,1.36,-1.27]],c,pearl);
        for(const s of mirror) {
            p.oval([s*.4,1.69,.94],[.19,.2,.17],pearl,0,8,5);
            p.oval([s*.39,1.7,1.08],[.083,.1,.07],ink,0,8,5);
            if(fish) flipper(p,s,.4,1.2,0,1.06,.82,1);
            else {
                p.sweep([[s*.46,1.35,0,.22],[s*.91,.88,0,.19],[s*.94,1.1,.79,.07]],sea,c,7);
                p.sweep([[s*.24,.83,0,.24],[s*.44,.14,-.11,.18],[s*.54,.1,.52,.06]],sea,c,7);
            }
        }
    }
    return p;
}

export const heights={252959:8.55,267861:8.6,253032:2.65,253180:4.15,257892:2.85,
    268201:1.9,268181:3.25,268194:1.85,268192:2.35,268190:4.22};

// 采样日志时刻，暂停或倒拖不依赖上一帧。没有施法、挥击记录时只做呼吸和摆动。
function envelope(track,id) {
    const casts=track.casts.filter(r=>r[4]===id);
    const swings=track.actions.filter(r=>r[1]===id && r[2]);
    return time=>{
        let charge=0, hit=0;
        for (const [a,b] of casts) {
            if (time>=a && time<b) charge=Math.max(charge,Math.min(1,(time-a)/480,(b-time)/160));
            if (time>=b && time<b+520) hit=Math.max(hit,Math.sin(Math.PI*(time-b)/520));
        }
        for (const [at] of swings) {
            if (time>=at-200 && time<=at+290) hit=Math.max(hit,Math.sin(Math.PI*(time-at+200)/490));
        }
        return {charge,hit};
    };
}

// 纹理固定在每块甲片的局部空间，转向和倒拖时不会在模型表面滑动。
export function createFigures(track,noiseMap) {
    const cache=new Map();
    const mat=new T.MeshStandardMaterial({vertexColors:true,roughness:.49,metalness:.23,side:T.DoubleSide});
    mat.defines={...mat.defines,...(track.scene.key===3379?{GROTTO:1}:{})};
    mat.onBeforeCompile=shader=>{
        shader.uniforms.fleck=noiseMap;
        shader.vertexShader='varying vec3 localPoint;\n'+shader.vertexShader.replace('#include <begin_vertex>',
            '#include <begin_vertex>\n localPoint=position;');
        shader.fragmentShader='uniform sampler2D fleck; varying vec3 localPoint;\n'+shader.fragmentShader
            .replace('#include <color_fragment>',`#include <color_fragment>
                vec2 uvw=localPoint.zy+vec2(.68,-.35)*abs(localPoint.x);
                float speckle=texture2D(fleck,uvw*.39).r;
                float grain=texture2D(fleck,uvw*.051).r;
                float ink=texture2D(fleck,uvw*.017).r;
                float crisp=1.-smoothstep(.03,.11,length(fwidth(uvw)));
                diffuseColor.rgb*=.65+.35*ink+.22*grain+.24*(speckle-.5);
                #ifdef GROTTO
                  vec2 row=uvw*vec2(3.6,5.1);
                  row.x+=.5*mod(floor(row.y),2.);
                  float d=length(vec2(fract(row.x)-.5,fract(row.y)-.89));
                  float scale=smoothstep(.66,.8,d);
                  diffuseColor.rgb*=1.+crisp*(.27*smoothstep(.47,.69,d)-.6*scale);
                  diffuseColor.rgb+=vec3(.061,.18,.18)*crisp*step(.87,grain);
                #else
                  float band=abs(sin(uvw.x*11.+1.15*sin(uvw.y*6.)+2.3*ink+.64*grain));
                  diffuseColor.rgb*=.84+.33*band;
                  diffuseColor.rgb+=vec3(.37,.092,.44)*crisp*(1.-smoothstep(.025,.17,band))*ink;
                #endif`)
            .replace('#include <opaque_fragment>',`float glint=pow(1.-abs(dot(normal,normalize(vViewPosition))),3.);
                outgoingLight+=glint*vec3(.075,.14,.185);
                #include <opaque_fragment>`);
    };
    const shadow=new T.Mesh(new T.CircleGeometry(1,32).rotateX(-Math.PI/2),
        new T.ShaderMaterial({transparent:true,depthWrite:false,
            vertexShader:'varying vec2 coord; void main(){coord=uv*2.-1.;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}',
            fragmentShader:'varying vec2 coord; void main(){gl_FragColor=vec4(.013,.018,.05,.56*(1.-smoothstep(.08,1.,length(coord))));}'}));
    function base(parent,key,build,x=0,y=0,z=0) {
        if(!cache.has(key)) cache.set(key,build().mesh(mat));
        const part=cache.get(key).clone();
        part.position.set(x,y,z);
        parent.add(part);
        return part;
    }
    return (group,npc,id)=>{
        const boss=npc===252959 || npc===267861, tide=npc===252959;
        const contact=shadow.clone();
        contact.position.y=.014;
        contact.scale.setScalar(boss?5.6:heights[npc]*.67);
        group.add(contact);
        if (!boss) {
            const add=base(group,npc,()=>addBody(npc));
            const scale=npc===253180?1.53:npc===268192?1.29:1;
            add.scale.setScalar(scale);
            if (npc===268201 || npc===268181) return;
            return (time,dead)=>{
                const t=time*.004+id;
                add.rotation.x=dead?0:.063*Math.sin(t);
                add.position.y=dead?0:(npc===257892 ? .27:.06)*(1+Math.sin(t*1.65));
            };
        }
        const motion=envelope(track,id);
        const torso=base(group,npc,tide?tideBody:eclipseBody);
        const head=base(torso,'head',tide?tideHead:eclipseHead,0,tide?1.76:.67,tide ? .47:1.77);
        let tail,jaw;
        if(tide) {
            tail=base(torso,'tail',tideTail,0,-1.81,-1.91);
            jaw=base(head,'jaw',()=>new Relief().sweep([[0,0,0,.86,.42],[0,-.25,.93,.88,.26],[0,-.28,1.77,.61,.17],[0,-.28,1.88,0]],sea,pearl),0,-.45,.5);
        }
        const arms=mirror.map(s=>base(torso,'arm'+s,()=>{
            if (!tide) return sickle(s);
            const p=new Relief();
            flipper(p,s,0,0,0,3.85,1.05,3.71);
            p.sweep([[0,0,0,.31],[s*1.65,.57,.1,.27],[s*3.1,.98,.07,.14],[s*4.28,1,-.23,0]],sea,gold);
            return p;
        },s*1.52,tide ? .22:-.04,tide ? .21:1));
        const feet=tide?[]:mirror.map(s=>base(group,'feet'+s,()=>legs(s),0,3.2,0));
        const ring=new T.Mesh(new T.RingGeometry(3.5,3.63,64).rotateX(-Math.PI/2),
            new T.MeshBasicMaterial({color:0xffae72,side:T.DoubleSide}));
        ring.position.y=.065;
        const arrow=new T.Mesh(new T.ConeGeometry(.61,1.58,4).rotateX(Math.PI/2),
            new T.MeshBasicMaterial({color:0xffefca}));
        arrow.position.set(0,.21,4.55);
        group.add(ring,arrow);
        return (time,dead)=>{
            const t=dead?0:time*.001, pulse=Math.sin(t*2.6);
            const {charge,hit}=dead?{charge:0,hit:0}:motion(time);
            torso.position.y=(tide?3.48:3.89)+pulse*.13+.46*charge-.31*hit;
            torso.rotation.x=.05*pulse-.19*charge+.21*hit;
            head.rotation.x=.085*Math.sin(t*2.1)-charge*.22+hit*.18;
            head.rotation.y=.087*Math.sin(t*1.7);
            if(tide) {
                tail.rotation.y=.43*Math.sin(t*2.2);
                jaw.rotation.x=.04+.4*charge+.26*hit;
            }
            for(const [i,arm] of arms.entries()) {
                arm.rotation.z=mirror[i]*(.19*Math.sin(t*2.2)+.39*charge-.24*hit);
                arm.rotation.x=(tide ? .23:.08)*pulse-.15*charge+.21*hit;
                if(!tide) feet[i].rotation.y=mirror[i]*.045*Math.sin(t*3.1);
            }
            contact.visible=ring.visible=arrow.visible=!dead;
        };
    };
}
