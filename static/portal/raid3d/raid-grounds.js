// 单首领场地沿用日志原点和码数。岩壁、台基及远景仅作方向参照，不参与机制结算。
import * as T from './three.module.min.js';
import {Relief,mountedFigures,heights} from './raid-figures.js?v=tactics30';
import {pixelBoard} from './raid-pixel.js?v=tactics30';

const tau=Math.PI*2;
function sequence(seed) {
    return ()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
}

// 一张共享的小型噪声图提供石材、沙纹和波光的多尺度变化，不加载额外贴图。
function grain() {
    const next=sequence(63), bytes=new Uint8Array(256*256);
    for (let i=0;i<bytes.length;i++) bytes[i]=next()*256;
    const map=new T.DataTexture(bytes,256,256,T.RedFormat);
    map.generateMipmaps=map.needsUpdate=true;
    map.wrapS=map.wrapT=T.RepeatWrapping;
    map.minFilter=T.LinearMipmapLinearFilter;
    map.magFilter=T.LinearFilter;
    return map;
}

const paving=`
uniform sampler2D noiseMap;
uniform float seconds;
uniform vec3 mist;
uniform vec2 reach;
varying vec3 world;
float tex(vec2 p){return texture2D(noiseMap,p/256.).r-.5;}
float textureStone(vec2 p){
    return tex(p*.16)+.51*tex(p*.54)+.29*tex(p*2.16)+.17*tex(p*9.2)+.12*tex(p*46.);
}
float ink(float d,float w){
    float blur=max(fwidth(d)*.72,.018);
    return 1.-smoothstep(max(w-blur,0.),w+blur,abs(d));
}
float repeatLine(float u,float length){
    return abs(fract(u/length+.5)-.5)*length;
}
void main(){
    vec2 p=world.xz;
    float r=length(p);
    float a=atan(p.x,p.y);
    float v=textureStone(p);
    float vein=tex(p*.44+v*.27)+.38*tex(p*2.2);
    float detail=tex(p*7.)+.4*tex(p*20.);
    vec3 col;
    #ifdef GROTTO
    // 潮池的浅滩、高水线和外海。暖色岩沙与青蓝的技能提示分层。
    float bank=r+3.7*v+2.*sin(5.*a)+2.5*cos(3.*a);
    float shallows=smoothstep(57.,80.,bank);
    float surf=sin(.68*bank+3.*vein+seconds*.45);
    vec2 q=p+vec2(sin(.18*p.y+seconds*.24),cos(.33*p.x-seconds*.3));
    float caustic=abs(tex(q*.54+seconds*.11)+.55*tex(q*1.27-seconds*.09));
    float light=.5+.5*sin(p.x*.12+p.y*.08+v*.7);
    col=mix(vec3(.19,.37,.42),vec3(.41,.57,.55),light*.54+.33*smoothstep(-.38,.4,v));
    float channels=abs(sin(bank*.22+1.45*sin(4.*a)+.9*vein));
    col+=vec3(.11,.066,.028)*smoothstep(.6,1.,channels)*(.3+.7*light);
    col=mix(col,vec3(.07,.36,.44),shallows*.81);
    col+=vec3(.17,.27,.23)*(.19+.81*shallows)*(1.-smoothstep(.01,.078,caustic))*(.7+.3*surf);
    col+=vec3(.19,.24,.19)*ink(bank-74.-1.28*surf,.27);
    col*=1.-.34*smoothstep(79.,96.,bank);
    col+=vec3(.024,.089,.09)*surf*shallows;
    // 断续贝壳镶边和八向水道，中心保持平整。
    float rim=r+sin(8.*a)*.87;
    float coral=ink(rim-25.,.12)+ink(rim-26.,.08)+ink(rim-55.,.18)+ink(rim-56.,.08);
    col+=vec3(.14,.11,.072)*coral*smoothstep(.04,.35,abs(cos(8.*a)));
    col+=vec3(.034,.05,.041)*ink(sin(4.*a)*r*.25,.18)*smoothstep(25.,35.,r);
    #else
    // 以日志中的友方位置为圆心，外围保留北侧走位空间。
    float band=floor(r/6.);
    float radial=repeatLine(r,6.);
    float slices=8.*max(1.,1.+floor(band*.56));
    float spokes=repeatLine(a/6.2831853+.5/slices*mod(band,2.),1./slices)*6.2831853*r;
    float seam=min(radial,spokes)+.12*vein;
    float panel=tex(floor((p+vec2(1.))/6.)*2.431);
    vec3 stone=mix(vec3(.237,.241,.34),vec3(.445,.393,.49),.5+.31*v+.19*cos(a*8.)+.12*panel);
    col=stone*(.93+.09*cos(r*.06)+.06*panel);
    col-=vec3(.102,.093,.093)*ink(seam,.055);
    col+=vec3(.064,.062,.058)*ink(seam-.13,.047);
    float pointed=abs(cos(a*4.));
    float star=6.9+pow(pointed,6.)*9.4;
    float anchor=ink(r-star,.16)+ink(r-5.7,.16)+ink(r-17.4,.12);
    float outer=ink(r-35.6,.18)+ink(r-37.4,.13)+ink(r-58.7,.25)+ink(r-60.8,.26);
    float inlay=anchor*.62+outer+ink(repeatLine(a*8./3.1415926,1.)*r,.21)*smoothstep(38.,52.,r);
    col+=vec3(.245,.149,.037)*inlay;
    col+=vec3(.163,.103,.046)*ink(abs(r-36.5)+.71*abs(sin(a*52.))-.72,.07);
    col*=1.-.19*smoothstep(52.,68.,r);
    float fissure=abs(vein+.36*v+.35*cos(a*17.));
    float deep=smoothstep(56.,84.,r);
    col+=vec3(.36,.09,.51)*deep*(1.-smoothstep(.005,.084,fissure))*(.76+.24*sin(seconds+r*.16));
    col=mix(col,vec3(.15,.13,.27),.76*smoothstep(79.,107.,r+v*4.));
    #endif
    // 同一世界坐标系下每格五码。以像素导数抗锯齿，远景不出现密集摩尔纹。
    vec2 cell=abs(fract(p/5.+.5)-.5)*5.;
    vec2 dx=max(fwidth(p),vec2(.028));
    vec2 grid=1.-smoothstep(dx*.08,dx*.86,cell);
    float dist=length(cameraPosition-world);
    col+=.055*v+.036*detail;
    col+=.085*max(grid.x,grid.y)*(1.-smoothstep(.63,2.5,max(dx.x,dx.y)))*(1.-smoothstep(90.,107.,r));
    col*=1.-.24*smoothstep(84.,100.,r+v*5.);
    gl_FragColor=vec4(mix(col,mist,smoothstep(reach.x,reach.y,dist)),1.);
}`;

// 同批场景仅绘制一个静态外景网格，较高的装饰固定在交战区域外。
function perimeter(tide) {
    const p=new Relief(), rand=sequence(tide?3379:3513);
    const stone=tide?0x356577:0x433760, rock=tide?0x142e42:0x201735;
    const edge=tide?0xa1beb1:0x9087a4, crystal=tide?0x31dec5:0xc47bff;
    function spire(x,z,w,h,drift,color,tip) {
        p.sweep([[x,-1,z,w],[x+drift*.1,h*.28,z,w*.93],[x+drift*.7,h*.8,z,w*.54],
            [x+drift,h,z-w*.26,0]],color,tip,6,.14);
    }
    for (let i=0;i<94;i++) {
        const a=tau*i/94,r=(tide?96:110)+rand()*7;
        const x=r*Math.sin(a),z=r*Math.cos(a),w=4+7*rand();
        const h=(tide?9:3)+rand()*(tide?14:12)+7*Math.sin(a*3)**2;
        p.sweep([[x,-1,z,w*1.3],[x,h*.24,z,w],[x+2,h*.75,z+2,w*.79],
            [x+3,h,z+2,w*.47],[x+2,h+.51,z+2,0]],rock,stone,9,.19);
        for(let j=0;j<3;j++) {
            const q=tide ? .91 : .95;
            spire(x*q+rand()*5,z*q+rand()*4,1.12+rand()*2,h*(.21+rand()*.69),rand()*5-2,stone,j?edge:crystal);
        }
    }
    for(let i=0;i<16;i++) {
        const a=i*tau/16, r=tide?91:105, x=r*Math.sin(a),z=r*Math.cos(a);
        if(tide) {
            // 层叠石灰岩和珊瑚树，四处较高的洞口作方位参照。
            for(let j=0;j<16;j++) {
                const u=x+rand()*11-5.5,w=z+rand()*10-5,v=rand()*5+.65;
                p.sweep([[u,0,w,.34],[u-.4,.58*v,w,.19],[u+.6,v,w-.16,0]],stone,j%4?0x5cd2bd:0xfa926d,6);
                p.sweep([[u-.35,.51*v,w,.21],[u-1,.71*v,w+.1,.12],[u-.87,.95*v,w,0]],stone,0xffbb86,6);
            }
            if(i%4===0) for(const s of [-1,1]) {
                const d=Math.cos(a)*s,e=-Math.sin(a)*s;
                p.sweep([[x+d*13,-1,z+e*13,6],[x+d*13,17,z+e*13,4],[x+d*8,25,z+e*8,5],
                    [x,29,z,4]],rock,edge,10,.18);
            }
        } else {
            const h=i%4?14:27;
            p.sweep([[x,-1,z,6],[x,2,z,5.4],[x,4,z,3.8],[x,h,z,2.76],[x,h+1.21,z,4],
                [x,h+1.63,z,0]],rock,edge,8,.12);
            for (const y of [4,h-1]) p.sweep([[x,y-.7,z,3.33],[x,y,z,4.26],[x,y+.48,z,3.22]],0x804529,0xffcf7f,8);
            spire(x,z,2.55,h+8,0,0x2c2549,crystal);
            for(const s of [-1,1]) {
                const dx=Math.cos(a)*s,dz=-Math.sin(a)*s;
                p.sweep([[x+dx*7,0,z+dz*7,2],[x+dx*5,h*.55,z+dz*5,1.8],
                    [x+dx*3,h+3,z+dz*3,.26]],stone,0xecbd89,5);
            }
        }
    }
    return p;
}

export function buildGround(arena,track,signal,redraw) {
    const tide=track.scene.key===3379;
    const haze=new T.Color(tide?0x78b9c3:0x877ca8);
    function applySky() {
        arena.fog?.color.copy(haze);
        arena.background?.copy(haze).multiplyScalar(.87);
    }
    applySky();
    const uniforms={seconds:{value:0},noiseMap:{value:grain()},mist:{value:haze.clone().convertLinearToSRGB()},
        reach:{value:new T.Vector2()}};
    const ground=new T.Mesh(new T.PlaneGeometry(1100,1100).rotateX(-Math.PI/2),
        new T.ShaderMaterial({uniforms,defines:tide?{GROTTO:1}:{},fragmentShader:paving,
            vertexShader:`varying vec3 world;
                void main(){world=(modelMatrix*vec4(position,1.)).xyz;gl_Position=projectionMatrix*viewMatrix*vec4(world,1.);}`}));
    ground.position.y=-.08;
    const wall=perimeter(tide).mesh(new T.MeshStandardMaterial({vertexColors:true,roughness:.87,flatShading:true,side:T.DoubleSide}));
    // 跟随、缩放或自由平移到外沿时切掉近景墙体，不挡住主角和点名。
    wall.material.onBeforeCompile=shader=>{
        shader.uniforms.rockGrain=uniforms.noiseMap;
        shader.vertexShader='varying vec3 ledge;\n'+shader.vertexShader.replace('#include <begin_vertex>',
            '#include <begin_vertex>\nledge=position;');
        shader.fragmentShader='uniform sampler2D rockGrain; varying vec3 ledge;\n'+shader.fragmentShader
            .replace('#include <clipping_planes_fragment>',
                '#include <clipping_planes_fragment>\nif (vViewPosition.z<35.) discard;')
            .replace('#include <color_fragment>',`#include <color_fragment>
                vec2 slab=vec2(ledge.x+.72*ledge.z,ledge.y+.12*ledge.x);
                float n=texture2D(rockGrain,slab*.016).r;
                float h=texture2D(rockGrain,slab*vec2(.006,.055)+n*.004).r;
                float strata=sin(ledge.y*3.+n*1.6+h);
                float light=.46+.49*smoothstep(-1.,6.,ledge.y);
                diffuseColor.rgb*=light*(.6+.45*n+.24*h+.095*strata);
                diffuseColor.rgb+=vec3(.052,.072,.074)*(1.-smoothstep(0.,.36,abs(ledge.y-.28)));
            `);
    };
    arena.add(ground,wall);
    let board;
    const figures=mountedFigures(track,uniforms.noiseMap,signal,redraw);
    const {mount}=figures, units=new Map();
    return {
        heights, applySky,
        mount,
        effect:(...args)=>board?.effect(...args),
        paint:(...args)=>board.paint(...args),
        update(time,camera,cues,pixel) {
            if (pixel && !board) board=pixelBoard(tide);
            board?.reset(pixel);
            uniforms.seconds.value=time*.001;
            const elevation=Math.max(0,camera.position.y);
            uniforms.reach.value.set(16+1.07*elevation,154+1.83*elevation);
            // 只保留同屏数量的训练单位，重复练习和返回观战时复用或隐藏。
            for (const pool of units.values()) for (const unit of pool) unit.visible=false;
            for (const {npc,at,yaw} of cues || []) {
                if (!npc) continue;
                if (!units.has(npc)) units.set(npc,[]);
                const pool=units.get(npc);
                let unit=pool.find(g=>!g.visible);
                if (!unit) {
                    unit=new T.Group();
                    unit.pose=mount(unit,npc,pool.length);
                    pool.push(unit);
                    arena.add(unit);
                }
                unit.visible=true;
                unit.position.set(at[0],0,at[1]);
                unit.rotation.y=yaw??0;
                unit.pose?.(time,false);
            }
        },
        dispose(){figures.dispose();uniforms.noiseMap.value.dispose();}
    };
}
