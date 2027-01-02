import * as T from './three.module.min.js';

// 地面预警沿用每场战斗的半径、扇区和时间函数，只替换表面着色与边缘采样。
function refineDecal(material) {
  const source = material?.fragmentShader;
  if (!source?.includes('floor(v*110.') || source.includes('uSpellTex') || !material.uniforms.halfArc) return;
  material.fragmentShader = source
    .replace('floor(v*110.+.5)/110.', 'v')
    .replace('k+.006', 'k+max(.002, fwidth(x)*.85)')
    .replace('void main()', `
    float current(vec2 q, float t) {
      vec2 w = q * 11.;
      w += .86 * sin(w.yx * .81 + vec2(t,-t));
      float ripple = sin(w.x+t) + cos(w.y-t*.71) + .46*cos(dot(w,vec2(1.43,.81))-t);
      return 1. - smoothstep(.04, .38 + fwidth(ripple), abs(ripple));
    }
    void main()`)
    .replace('gl_FragColor=vec4(rgb,alpha', `
      float thread = current(v*1.65,spin*.47);
      float rimGlow = exp(-max(0.,border-r)*18.);
      rgb *= .81+.18*thread+.22*rimGlow;
      rgb += (tint+.12)*(.28*thread+.44*rimGlow);
      gl_FragColor=vec4(rgb,alpha`)
    .replace('gl_FragColor=vec4(mix(tint,', `
      vec3 enamel = tint*(.84+.31*shine+.13*cos(r*12.-spin));
      if (fill>.06) enamel += .18*tint*current(v,spin*.38);
      gl_FragColor=vec4(mix(enamel,`);
  material.needsUpdate = true;
}

// 同一个球面着色器生成能量核、卵壳和冰蓝护盾。用物体坐标避免两极拉伸和背面接缝。
export function surface(color, layer = 'orb', time = {value:0}) {
  const shield = layer === 'shield';
  return new T.ShaderMaterial({
    uniforms:{base:{value:new T.Color(color)}, time, fracture:{value:0}},
    defines:{[layer.toUpperCase()]:1},
    transparent:shield, depthWrite:!shield,
    vertexShader:`
      varying vec3 localPoint, viewN, sight;
      void main() {
        localPoint = position;
        vec4 p = modelViewMatrix * vec4(position,1.);
        sight = -p.xyz;
        viewN = normalMatrix * normal;
        gl_Position = projectionMatrix*p;
      }`,
    fragmentShader:`
      varying vec3 localPoint, viewN, sight;
      uniform vec3 base;
      uniform float time, fracture;
      void main(){
        vec3 n = normalize(viewN), eye = normalize(sight);
        float edge = pow(1.-clamp(dot(n,eye),0.,1.),2.);
        vec3 light = normalize(vec3(-.55,.83,.58));
        float key = .5+.5*dot(n,light);
        float sheen = max(dot(n,normalize(light+eye)),0.);
        vec3 p = localPoint;
        vec3 c;
        float opacity = 1.;
        #ifdef EGG
          vec3 q = p*8.+.81*sin(11.*p.yzx)+.33*cos(24.*p.zxy);
          float spots = sin(q.x)*cos(q.z)+.54*sin(q.y);
          float pore = smoothstep(.65,.93,spots);
          float seam = 1.-smoothstep(.0,.12+fwidth(spots),abs(spots-.59));
          c = base*(.27+key*.84+.08*spots-.55*pore);
          c += vec3(1.,.83,.25)*(.09*seam+.17*edge+.24*pow(sheen,20.));
          c += .37*pow(sheen,71.);
        #elif defined(SHIELD)
          vec3 web = abs(sin(p*8.+sin(p.zxy*6.)));
          float vein = 1.-smoothstep(.025,.10+fwidth(web.x),abs(web.x+web.z-web.y));
          float split = vein*(.14+.86*fracture);
          c = base + vec3(.65,.89,1.)*(edge+split+pow(sheen,16.));
          opacity = .08+.8*edge+.61*split;
        #else
          vec3 w = p*5.+1.2*sin(p.zxy*3.+time*1.35);
          float coil = sin(w.y+time)+.66*cos(w.x-w.z-.87*time);
          float filament = 1.-smoothstep(.01,.23+fwidth(coil),abs(coil));
          float core = exp(-3.4*dot(n.xy,n.xy));
          c = base*(.26+.64*key+core+.57*filament+1.55*edge);
          c += vec3(.84,.96,1.)*(.18*core+.55*edge+.95*pow(sheen,47.)+.15*filament);
        #endif
        gl_FragColor = vec4(c,opacity);
        #include <colorspace_fragment>
      }`
  });
}

export function dressEffects(arena, G) {
  const time = {value:0};
  const orbs = new Map();
  let ball, seen = 0;
  // 部分球只在首次点名时创建，渲染前只扫描新加入的对象，分屏第二个视口不重复处理。
  const before = arena.onBeforeRender;
  arena.onBeforeRender = function (...args) {
    before?.apply(this,args);
    time.value = G.time / 1000;
    while (seen < arena.children.length) {
      const obj = arena.children[seen++];
      refineDecal(obj.material);
      const [core, ring, shine] = obj.children;
      if (core?.geometry?.type !== 'SphereGeometry' || !core.material?.isMeshPhongMaterial ||
          ring?.geometry?.type !== 'TorusGeometry' || shine?.geometry?.type !== 'OctahedronGeometry') continue;
      const color = core.material.color.getHex();
      if (!orbs.has(color)) orbs.set(color,surface(color,'orb',time));
      core.geometry = ball ??= new T.SphereGeometry(1,32,22);
      core.material = orbs.get(color);
      // 保留绿球圆环与紫球菱框，原来用作反光的白色棱锥改为视角相关高光。
      shine.visible = false;
    }
  };
}

// 哨兵头顶的红绿球只有十个像素，预绘两张透明小图，保留原有计数、未知状态和外圈。
const beads = [];
export function drawBead(ctx,x,y,green) {
  const key = Number(green);
  if (!beads[key]) {
    const tile = document.createElement('canvas');
    tile.width = tile.height = 32;
    const pen = tile.getContext('2d');
    const shade = pen.createRadialGradient(11,9,1,16,16,16);
    shade.addColorStop(0,'#fffce6');
    shade.addColorStop(.24,green ? '#a2ffc2' : '#ffb28d');
    shade.addColorStop(.61,green ? '#1edf8d' : '#ff3654');
    shade.addColorStop(1,green ? '#086349' : '#891133');
    pen.fillStyle = shade;
    pen.beginPath();
    pen.arc(16,16,16,0,Math.PI*2);
    pen.fill();
    beads[key] = tile;
  }
  ctx.drawImage(beads[key],x-5.24,y-5.24,10.48,10.48);
}
