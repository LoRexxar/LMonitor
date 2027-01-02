import * as THREE from '../three.module.min.js';
import { GLTFLoader } from '../GLTFLoader.js';
import * as SkeletonUtils from '../SkeletonUtils.js';
import { BOSS_CONFIGS, SANDBOX_BOSS_CONFIGS, HERO_DEFS, fetchModelBytes } from '../models.js?v=live31';
import { resolve2903RealmState, resolveBossActionState, resolveSimChoreography } from './director.js?v=10';
import {
  createStudioEnvironment,
  createCosmicSkyDome,
  createArenaVista,
  applyBossRimShader,
  applyUnitPbrShader,
  createCombatActionVfx,
  attachHeroWeapons,
  createBurstAndScorchVfx,
  createBossSignatureVfx,
  createStoneMicroGrainTexture,
  createSpellNoiseTexture,
  applyRealisticArenaFloorShader,
  createWowZoneDecalMaterial,
  upgradeSharedZoneDecalShader,
  createSoakBeaconMaterial,
  createGroundVoidRayMaterial,
  createGroundRayMistMaterial,
  createEnergyRibbonBeamMaterial,
  createSoftUnitRingMaterial,
  createWoWTargetRingMaterial,
  createSpectralGhostMaterial,
  createCrystalVeinMaterial,
  createRunicAuraRingMaterial,
  createVoidPortalShaderMaterial,
  createEyeOfMidnightMaterial,
} from './visual-fx.js?v=8';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const wrapAngle = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));
const ROLE_COLORS = [0x4cc9ff, 0xff9f43, 0xc77dff, 0x3ee68a];
const bossConfigFor = bossKey => BOSS_CONFIGS[bossKey] || SANDBOX_BOSS_CONFIGS[bossKey] || null;

export function supportsReal3d(bossKey) {
  return Boolean(bossConfigFor(bossKey));
}

function heroKeyForRole(role, idx) {
  if (role === 0) return idx % 2 === 0 ? 'turalyon' : 'liadrin';
  if (role === 1) return idx % 3 === 0 ? 'valeera' : idx % 3 === 1 ? 'arator' : 'thrall';
  if (role === 3) return idx % 2 === 0 ? 'tyrande' : 'velen';
  return idx % 2 === 0 ? 'khadgar' : 'alleria';
}

function modelKeyForLabel(cfg, index, label) {
  if (index === 0 && cfg.bossModel) return cfg.bossModel;
  if (label && cfg.byLabel) {
    if (cfg.byLabel[label]) return cfg.byLabel[label];
    for (const [needle, key] of Object.entries(cfg.byLabel)) {
      if (label.includes(needle)) return key;
    }
  }
  return cfg.defaultAdd || cfg.bossModel || Object.keys(cfg.models)[0];
}

function sceneLighting(scene, root, renderer, bossKey, cfg, timeUniform) {
  const originalFog = scene.fog;
  const originalSky = scene.background;
  const originalEnv = scene.environment;
  const originalEnvIntensity = scene.environmentIntensity;
  const originalShadowEnabled = renderer.shadowMap.enabled;
  const originalShadowType = renderer.shadowMap.type;
  const lights = scene.children.filter(o => o.isHemisphereLight || o.isDirectionalLight);
  const visible = lights.map(o => o.visible);

  const accent = new THREE.Color(cfg.rimColor || 0x7bc8ff);
  const haze = new THREE.Color(cfg.haze || 0x4c6880);
  const deepSky = haze.clone().multiplyScalar(0.32).lerp(new THREE.Color(0x090616), 0.55);
  const fog = new THREE.Fog(haze.clone().multiplyScalar(0.76), 44, 240);

  // PMREM 虚拟棚拍环境贴图（IBL）：让金属铠甲、武器和泰坦金边拥有真实冷暖反光。
  const studioEnv = createStudioEnvironment(renderer, cfg);
  const skyDome = createCosmicSkyDome(bossKey, cfg, timeUniform);
  root.add(skyDome.mesh);

  // 戏剧化侧斜主光 + 克制冷暗环境光：让石板砖缝、风化微孔与泰坦金边在侧斜光下真正吃出高光与立体阴影
  const hemiSky = new THREE.Color(0xc4d4f2).lerp(accent, 0.24);
  const hemiGround = haze.clone().multiplyScalar(0.32).lerp(new THREE.Color(0x120d1d), 0.65);
  const ambient = new THREE.HemisphereLight(hemiSky, hemiGround, 0.50);

  const key = new THREE.DirectionalLight(0xffe9c4, 3.65);
  key.position.set(-60, 44, 48);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  Object.assign(key.shadow.camera, { left: -46, right: 46, top: 46, bottom: -46, near: 10, far: 210 });
  key.shadow.bias = -0.00055;
  key.shadow.normalBias = 0.055;

  const rim = new THREE.DirectionalLight(accent.clone().lerp(new THREE.Color(0xbcdfff), 0.42), 1.98);
  rim.position.set(52, 22, -48);

  // 克制场心氛围点光 + 首领施法爆发动态点光（不泛白冲淡石板凹凸对比）
  const centerFill = new THREE.PointLight(accent, 24, 72, 1.65);
  centerFill.position.set(0, 6.5, 0);
  const spellLight = new THREE.PointLight(accent, 0, 56, 1.55);
  spellLight.position.set(0, 6.0, 0);

  root.add(ambient, key, key.target, rim, centerFill, spellLight);

  let shadowsActive = true;
  let spellIntensity = 0;

  return {
    enable(on) {
      lights.forEach((light, i) => { light.visible = !on && visible[i]; });
      scene.fog = on ? fog : originalFog;
      scene.background = on ? deepSky : originalSky;
      scene.environment = on ? studioEnv.texture : originalEnv;
      if ('environmentIntensity' in scene) {
        scene.environmentIntensity = on ? 0.68 : (originalEnvIntensity ?? 1);
      }
      renderer.shadowMap.enabled = on ? shadowsActive : originalShadowEnabled;
      renderer.shadowMap.type = on ? THREE.PCFSoftShadowMap : originalShadowType;
      key.castShadow = on && shadowsActive;
    },
    setShadows(on) {
      const next = Boolean(on);
      if (next === shadowsActive) return;
      shadowsActive = next;
      renderer.shadowMap.enabled = next;
      key.castShadow = next;
      renderer.shadowMap.needsUpdate = true;
    },
    pulseSpell(active, impact, pos, dt) {
      const target = impact ? 210 : active ? 135 : 0;
      const rate = target > spellIntensity ? 12 : 5.5;
      spellIntensity += (target - spellIntensity) * Math.min(1, dt * rate);
      spellLight.intensity = spellIntensity;
      if (pos) spellLight.position.set(pos.x, (pos.y || 0) + 5.8, pos.z);
    },
    adjust(camera, bossPos) {
      const height = Math.max(0, camera.position.y);
      fog.near = 44 + height * 1.25;
      fog.far = fog.near + 215 + height * 1.05;
      skyDome.sync(camera);
      if (bossPos) {
        key.target.position.set(bossPos.x * 0.45, 0, bossPos.z * 0.45);
        key.position.set(bossPos.x * 0.45 - 60, 44, bossPos.z * 0.45 + 48);
        key.target.updateMatrixWorld();
      }
    },
    dispose() {
      studioEnv.dispose();
      skyDome.dispose();
      renderer.shadowMap.enabled = originalShadowEnabled;
      renderer.shadowMap.type = originalShadowType;
    },
  };
}

// WMO 地板若含透明背景压黑或黑斑边角，用同场地无缝石材按亮度平滑补底，保留原始金环与建筑镶嵌。
function inlayDarkMask(material, stoneTex, inlay) {
  stoneTex.wrapS = stoneTex.wrapT = THREE.RepeatWrapping;
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  const tint = new THREE.Color(inlay.tint || 0xffffff).multiplyScalar(0.72);
  material.customProgramCacheKey = () => key + ':ptr-inlay';
  material.onBeforeCompile = (shader, renderer) => {
    original.call(material, shader, renderer);
    shader.uniforms.inlayStone = { value: stoneTex };
    shader.uniforms.inlayTint = { value: tint };
    shader.uniforms.inlayScale = { value: inlay.scale || 20.0 };
    shader.uniforms.inlayRange = { value: new THREE.Vector2(inlay.lo ?? 0.05, inlay.hi ?? 0.20) };
    shader.vertexShader = 'varying vec3 inlayPos;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>',
      '#include <begin_vertex>\ninlayPos = (modelMatrix * vec4(position, 1.0)).xyz;'
    );
    shader.fragmentShader =
      'varying vec3 inlayPos; uniform sampler2D inlayStone; uniform vec3 inlayTint; uniform float inlayScale; uniform vec2 inlayRange;\n' +
      shader.fragmentShader.replace(
        '#include <map_fragment>',
        `#include <map_fragment>
        #ifdef USE_MAP
          vec3 origSample = texture2D(map, vMapUv).rgb;
          vec3 blurSample = texture2D(map, vMapUv, 2.2).rgb;
          float origLuma = dot(origSample, vec3(.299, .587, .114));
          float blurLuma = dot(blurSample, vec3(.299, .587, .114));
          float keepMask = smoothstep(inlayRange.x, inlayRange.y, min(origLuma, blurLuma * 1.12));
          vec3 stoneRgb = texture2D(inlayStone, inlayPos.xz / inlayScale).rgb * inlayTint * diffuse;
          diffuseColor.rgb = mix(stoneRgb, diffuseColor.rgb, keepMask);
        #endif`
      );
  };
}

function refineSurface(material, cutDepth, reliefEnabled) {
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  material.customProgramCacheKey = () => key + ':ptr-surface2';
  material.onBeforeCompile = (shader, renderer) => {
    original.call(material, shader, renderer);
    shader.uniforms.cutDepth = cutDepth;
    shader.uniforms.reliefEnabled = reliefEnabled;
    shader.vertexShader = 'varying vec3 surfacePos;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>',
      '#include <begin_vertex>\nsurfacePos = (modelMatrix * vec4(position, 1.0)).xyz;'
    );
    shader.fragmentShader = 'varying vec3 surfacePos; uniform float cutDepth; uniform bool reliefEnabled;\n' +
      shader.fragmentShader.replace(
        '#include <clipping_planes_fragment>',
        `#include <clipping_planes_fragment>
         if (surfacePos.y > 2.4 && vViewPosition.z < cutDepth) discard;`
      ).replace('#include <color_fragment>', `#include <color_fragment>
        #ifdef USE_MAP
          float nearWeight = 1.0 - smoothstep(18., 96., length(vViewPosition));
          vec3 base = diffuseColor.rgb;
          vec3 texel = texture2D(map, vMapUv).rgb;
          vec3 blur = texture2D(map, vMapUv, 1.22).rgb;
          vec3 edge = clamp((texel - blur) * 0.42, vec3(-0.045), vec3(0.045));
          base += clamp(edge * diffuse, -base * .20, base * .28) * (.32 + .58 * nearWeight);
          diffuseColor.rgb = base;
        #endif`).replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
        #ifdef USE_MAP
          if (reliefEnabled) {
            float relief = dot(diffuseColor.rgb, vec3(.23, .62, .15));
            vec3 dx = dFdx(-vViewPosition), dy = dFdy(-vViewPosition);
            vec3 u = cross(dy, normal), v = cross(normal, dx);
            float det = dot(dx, u);
            vec3 slope = (u * dFdx(relief) + v * dFdy(relief)) * sign(det) / max(abs(det), .00001);
            float pavingWeight = smoothstep(.70, .96, abs((vec4(normal, 0.) * viewMatrix).y)) * nearWeight;
            normal = normalize(normal - slope * ((nearWeight * .18 + pavingWeight * .14) / (1. + length(slope))));
            roughnessFactor = mix(roughnessFactor, .91 - .24 * smoothstep(.035, .42, relief), pavingWeight);
          }
        #endif`);
  };
}

function poolMaterial([dark, light]) {
  const pixels = new Uint8Array(64 * 64);
  let seed = 71;
  for (let i = 0; i < pixels.length; ++i) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    pixels[i] = seed >>> 24;
  }
  const noise = new THREE.DataTexture(pixels, 64, 64, THREE.RedFormat);
  noise.wrapS = noise.wrapT = THREE.RepeatWrapping;
  noise.generateMipmaps = true;
  noise.minFilter = THREE.LinearMipmapLinearFilter;
  noise.magFilter = THREE.LinearFilter;
  noise.needsUpdate = true;
  const mat = new THREE.MeshBasicMaterial({ map: noise, color: dark, toneMapped: false });
  mat.onBeforeCompile = shader => {
    shader.uniforms.glow = { value: new THREE.Color(light) };
    shader.fragmentShader = 'uniform vec3 glow;\n' + shader.fragmentShader.replace(
      '#include <map_fragment>',
      `vec2 st = vMapUv;
       vec2 warp = vec2(texture2D(map, st * 3.1).r, texture2D(map, st * 2.8 + vec2(.31, 0.)).r) - .5;
       vec2 uv = st + .006 * warp;
       float broad = texture2D(map, st).r * .52 + texture2D(map, uv * 3.).r * .48;
       float fine = texture2D(map, uv * 8.).r * .7 + texture2D(map, uv * 12.).r * .3;
       float ripple = texture2D(map, uv * vec2(14., 39.)).r;
       float foam = 1. - smoothstep(.005, .075, abs(.5 - fine));
       vec3 water = mix(diffuse, glow, smoothstep(.04, .95, broad * .67 + fine * .19 + .025));
       diffuseColor.rgb = water + (.07 * foam + .15 * pow(ripple, 4.)) * glow;`
    );
  };
  return mat;
}

function contactShadows(capacity) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 96;
  const ctx = canvas.getContext('2d');
  const shade = ctx.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 0.66], [0.26, 0.49], [0.62, 0.19], [1, 0]]) {
    shade.addColorStop(stop, `rgba(255,255,255,${alpha})`);
  }
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, 96, 96);
  const mesh = new THREE.InstancedMesh(
    new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({
      map: new THREE.CanvasTexture(canvas), color: 0x101324, transparent: true,
      depthWrite: false, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -1,
    }), Math.max(1, capacity)
  );
  mesh.count = 0;
  mesh.frustumCulled = false;
  mesh.renderOrder = -1;
  mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
  const matrix = new THREE.Matrix4();
  return {
    mesh,
    place(pos, radius) {
      if (mesh.count >= capacity) return;
      const size = radius / (1 + Math.max(0, pos.y) * 0.55);
      matrix.makeScale(size * 1.22, 1, size);
      matrix.setPosition(pos.x - size * 0.16, 0.14, pos.z - size * 0.1);
      mesh.setMatrixAt(mesh.count++, matrix);
    },
  };
}

// 实景 3D 场地边界（真实 WMO 场地已自带完整边缘雕饰，不再叠加生硬的 CAD 多边形线框）。
function createBoundaryOutline(map) {
  const group = new THREE.Group();
  const addPoly = (pts, color, opacity, y) => {
    if (!pts || pts.length < 3) return;
    const verts = [];
    for (const [x, z] of pts) verts.push(x, y, z);
    verts.push(pts[0][0], y, pts[0][1]);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(verts, 3));
    group.add(new THREE.Line(g, new THREE.LineBasicMaterial({ color, transparent: true, opacity })));
  };
  for (const hole of map.holes || []) addPoly(hole, 0xa882ff, 0.28, 0.12);
  return group;
}

function createSoftGlowTexture() {
  const c = document.createElement('canvas');
  c.width = c.height = 96;
  const g = c.getContext('2d');
  const grad = g.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 1], [0.16, 0.78], [0.42, 0.28], [0.75, 0.06], [1, 0]]) {
    grad.addColorStop(stop, `rgba(255,255,255,${alpha})`);
  }
  g.fillStyle = grad;
  g.fillRect(0, 0, 96, 96);
  return new THREE.CanvasTexture(c);
}

// 魔兽 11.1+ / 午夜风格高精地面法阵着色器（完全替代像素版的四叶草线框与分段罗盘，保留像素版可切回）。
const WOW_ZONE_FRAG = `
varying vec2 v;
uniform vec3 tint;
uniform float type, prog, alpha, halfArc, spin;

float hash21(vec2 p) {
  p = fract(p * vec2(123.34, 456.21));
  p += dot(p, p + 45.32);
  return fract(p.x * p.y);
}
float vnoise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash21(i), hash21(i + vec2(1.0, 0.0)), f.x),
    mix(hash21(i + vec2(0.0, 1.0)), hash21(i + vec2(1.0, 1.0)), f.x),
    f.y
  );
}
float wowFbm(vec2 p, float t) {
  vec2 q = vec2(vnoise(p + vec2(t * 0.45, -t * 0.32)), vnoise(p * 1.4 - vec2(t * 0.36, t * 0.42)));
  float n = 0.56 * vnoise(p + q * 1.35 + vec2(0.0, -t * 0.55));
  n += 0.30 * vnoise(p * 2.15 - q * 1.1 + vec2(t * 0.72, t * 0.48));
  n += 0.14 * vnoise(p * 4.3 + vec2(-t * 0.9, t * 0.65));
  return n;
}
float aaLine(float d, float w) {
  return 1.0 - smoothstep(w, w + max(0.004, fwidth(d) * 1.25), abs(d));
}

void main() {
  float r = length(v);
  float a = atan(v.x, v.y);
  if (r > 1.0) discard;

  float t = spin;
  // 极坐标流动噪声（沿径向柔和涌动，不出现机械网格感）
  vec2 swirlUv = vec2(v.x * cos(t * 0.25) - v.y * sin(t * 0.25), v.x * sin(t * 0.25) + v.y * cos(t * 0.25));
  float mist = wowFbm(swirlUv * 3.1, t * 0.85);
  float wisp = wowFbm(swirlUv * 5.6 + vec2(mist * 1.1), t * 1.25);
  vec3 deepCol = tint * 0.42;
  vec3 midCol = tint * 0.95;
  vec3 hotCol = mix(tint, vec3(1.0, 0.96, 0.86), 0.52);

  // Type 0: 标准圆圈 / 分摊 / 陨石 / 预警法阵（暴雪 11.1+ 清晰外缘 + 流动法术云雾 + 铭文弧环 + 径向倒计时波）
  if (type < 0.5) {
    float outerShadow = smoothstep(1.0, 0.92, r) * smoothstep(0.83, 0.97, r) * 0.58;
    float rim = aaLine(r - 0.958, 0.015);
    float innerRim = exp(-abs(r - 0.945) * 26.0) * 0.78;
    float runeArc = aaLine(r - 0.72, 0.008) * smoothstep(0.15, 0.55, sin(a * 6.0 - t * 1.4));
    float pRad = clamp(prog, 0.02, 0.98) * 0.955;
    float fillZone = smoothstep(pRad + 0.035, pRad - 0.025, r);
    float leadWave = exp(-abs(r - pRad) * 28.0) * smoothstep(0.04, 0.15, prog);
    float coreCloud = smoothstep(0.96, 0.12, r) * (0.35 + 0.65 * mist);
    float body = (0.14 + 0.26 * fillZone) * (0.55 + 0.65 * mist) + 0.16 * wisp * fillZone;
    vec3 col = mix(deepCol, midCol, clamp(coreCloud + fillZone * 0.45, 0.0, 1.0));
    col = mix(col, hotCol, clamp(rim * 0.75 + leadWave * 0.72 + innerRim * 0.38 + runeArc * 0.42, 0.0, 1.0));
    col = mix(col, vec3(0.02, 0.03, 0.05), outerShadow * (1.0 - rim));
    float aOut = clamp((body + outerShadow * 0.68 + rim * 0.88 + innerRim * 0.55 + leadWave * 0.65 + runeArc * 0.34) * alpha, 0.0, 0.93);
    gl_FragColor = vec4(col, aOut);
    #include <colorspace_fragment>
    return;
  }

  // Type 1: 正面扇形劈砍 / 深渊半场喷发锥（暗影裂地脉冲纹 + 径向涌浪 + 蓄力推进前沿 + 深色外缘压边）
  if (type < 1.5) {
    float side = (halfArc - abs(a)) * r;
    if (side < 0.0) discard;
    float sideRim = aaLine(side, 0.014) + exp(-side * 26.0) * 0.58;
    float arcRim = aaLine(r - 0.962, 0.015) + exp(-abs(r - 0.95) * 26.0) * 0.60;
    float outerDark = smoothstep(1.0, 0.91, r) * smoothstep(0.84, 0.96, r) * 0.45;
    float sweep = wowFbm(vec2(a * 5.2, r * 4.8 - t * 2.8), t * 1.25);
    float crack = 1.0 - smoothstep(0.04, 0.17, abs(wowFbm(vec2(a * 8.5, r * 6.5 - t * 1.4), t * 0.9) - 0.5));
    float surge = smoothstep(prog + 0.04, prog - 0.08, r);
    float pWave = exp(-abs(r - prog * 0.95) * 26.0);
    vec3 col = mix(deepCol * 0.72, midCol, clamp(0.32 + 0.58 * sweep + 0.28 * surge, 0.0, 1.0));
    col = mix(col, hotCol, clamp(crack * 0.42 * (0.4 + 0.6 * surge) + sideRim * 0.60 + arcRim * 0.68 + pWave * 0.78, 0.0, 1.0));
    col = mix(col, vec3(0.05, 0.01, 0.03), outerDark * (1.0 - arcRim));
    float aOut = clamp((0.18 + 0.24 * sweep + 0.22 * surge + crack * 0.26 + sideRim * 0.68 + arcRim * 0.76 + pWave * 0.62) * alpha, 0.0, 0.90);
    gl_FragColor = vec4(col, aOut);
    #include <colorspace_fragment>
    return;
  }

  // Type 2: 扩散冲击波环（平滑流光等离子波峰 + 柔和拖尾烟雾，告别机械分瓣罗盘）
  if (type < 2.5) {
    float crest = exp(-abs(r - 0.925) * 30.0);
    float wake = smoothstep(0.46, 0.93, r) * smoothstep(1.0, 0.93, r) * (0.42 + 0.58 * mist);
    float wisps = smoothstep(0.55, 0.95, r) * wisp * 0.45;
    vec3 col = mix(deepCol, midCol, clamp(wake * 1.35 + wisps, 0.0, 1.0));
    col = mix(col, hotCol, clamp(crest * 0.82, 0.0, 1.0));
    float aOut = clamp((wake * 0.52 + crest * 0.88 + wisps * 0.38) * alpha, 0.0, 0.92);
    gl_FragColor = vec4(col, aOut);
    #include <colorspace_fragment>
    return;
  }

  // Type 3: 受击 / 爆发脉冲
  if (type < 3.5) {
    float burst = exp(-r * 3.1) * (0.65 + 0.35 * wisp);
    float ring = exp(-abs(r - (0.35 + prog * 0.60)) * 22.0);
    float fade = 1.0 - smoothstep(0.55, 1.0, prog);
    vec3 col = mix(midCol, hotCol, clamp(burst * 0.75 + ring * 0.65, 0.0, 1.0));
    float aOut = clamp((burst * 0.78 + ring * 0.82) * (0.35 + 0.65 * fade) * alpha, 0.0, 0.92);
    gl_FragColor = vec4(col, aOut);
    #include <colorspace_fragment>
    return;
  }

  // Type 4: 地面直线预警光道
  if (type < 4.5) {
    float x = abs(v.x);
    if (x > 0.062 || v.y < 0.0) discard;
    float edge = 1.0 - smoothstep(0.036, 0.062, x);
    float rail = exp(-abs(x - 0.052) * 95.0);
    float stream = wowFbm(vec2(v.x * 24.0, v.y * 8.0 - t * 3.2), t);
    vec3 col = mix(midCol, hotCol, clamp(rail * 0.7 + stream * 0.35, 0.0, 1.0));
    float aOut = clamp((edge * (0.28 + 0.32 * stream + 0.2 * prog) + rail * 0.72) * alpha, 0.0, 0.88);
    gl_FragColor = vec4(col, aOut);
    #include <colorspace_fragment>
    return;
  }

  // Type 5 / 6 / 7 / 8 / 9 / 10: 持续法池 / 虚空池 / 裂隙 / 聚集法阵
  float borderNoise = 0.92 + 0.055 * (mist - 0.5);
  if (r > borderNoise) discard;
  float edgeFade = smoothstep(borderNoise, borderNoise - 0.14, r);
  float rim = exp(-abs(r - (borderNoise - 0.03)) * 26.0);
  float veins = 1.0 - smoothstep(0.06, 0.26, abs(wisp - 0.52));
  vec3 col = mix(deepCol * 0.75, midCol, mist * 0.85);
  col += mix(tint, hotCol, 0.55) * (veins * 0.42 + rim * 0.62);
  float aOut = clamp((edgeFade * (0.48 + 0.32 * mist) + rim * 0.68 + veins * 0.26) * alpha, 0.0, 0.92);
  gl_FragColor = vec4(col, aOut);
  #include <colorspace_fragment>
}
`;

// 复用 visual-fx.js 共享暴雪 11.1+ Premultiplied Alpha 高精地面法阵升级器
function upgradeZoneDecalShader(material) {
  return upgradeSharedZoneDecalShader(material);
}

// 魔兽风格暗墨核 + 螺旋流光能量光束（Premultiplied Alpha，告别荧光棒死白与过度膨胀；uMode=1 为轻盈预警牵引线）。
function createWowBeamMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0x62d9ff) },
      uTime: timeUniform,
      uMode: { value: 0.0 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    side: THREE.DoubleSide,
    vertexShader: `
      varying vec2 vUv;
      varying vec3 vNormalV, vViewDir;
      uniform float uTime, uMode;
      void main() {
        vUv = uv;
        vec3 p = position;
        float radiusMul = mix(1.18, 0.72, uMode);
        p.y *= radiusMul;
        float pulse = 1.0 + 0.12 * sin(uv.y * 14.0 - uTime * 9.5) * (1.0 - uMode);
        p.x *= pulse;
        p.y *= pulse;
        vec4 mv = modelViewMatrix * vec4(p, 1.0);
        vNormalV = normalize(normalMatrix * normalize(vec3(normal.x, normal.y / radiusMul, normal.z)));
        vViewDir = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec2 vUv;
      varying vec3 vNormalV, vViewDir;
      uniform vec3 uColor;
      uniform float uTime, uMode;
      uniform sampler2D uSpellTex;
      void main() {
        float ndv = abs(dot(normalize(vNormalV), normalize(vViewDir)));
        float core = pow(ndv, 5.2);
        float sheath = pow(ndv, 1.25);
        vec3 s1 = texture2D(uSpellTex, vec2(vUv.x * 2.0 + uTime * 0.25, vUv.y * 3.2 - uTime * 1.35)).rgb;
        vec3 s2 = texture2D(uSpellTex, vec2(vUv.x * 3.0 - uTime * 0.35, vUv.y * 5.0 - uTime * 2.1)).rgb;
        float strand = clamp(s1.g * 0.65 + s2.g * 0.55, 0.0, 1.0);
        float endFade = smoothstep(0.0, 0.08, vUv.y) * smoothstep(1.0, 0.92, vUv.y);
        vec3 darkEdge = mix(vec3(0.02, 0.01, 0.04), uColor * 0.22, 0.45);
        vec3 hotCore = mix(uColor * 1.35, vec3(1.0, 0.97, 0.90), 0.52);
        float darkA = sheath * (0.48 - 0.22 * uMode) * endFade;
        vec3 premul = darkEdge * darkA;
        vec3 beamGlow = (uColor * (sheath * (0.42 + 0.78 * strand)) + hotCore * (core * (0.92 + 0.35 * s2.b))) * endFade;
        vec3 trailGlow = (uColor * (sheath * (0.26 + 0.45 * strand)) + hotCore * core * 0.48) * endFade;
        vec3 glow = mix(beamGlow, trailGlow, uMode);
        float aOut = clamp(darkA + mix((sheath * 0.45 + core * 0.72), (sheath * 0.22 + core * 0.35), uMode) * endFade, 0.0, 0.92);
        gl_FragColor = vec4(premul + glow, aOut);
        #include <colorspace_fragment>
      }`,
  });
}

// 魔兽风格法术飞弹/能量法球（浓郁法术旋涡 + 边缘辉光，不发白发灰）。
function createWowOrbMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0x62d9ff) },
      uTime: timeUniform,
    },
    transparent: true,
    depthWrite: false,
    blending: THREE.NormalBlending,
    vertexShader: `
      varying vec3 localPoint, viewN, sight;
      void main() {
        localPoint = position;
        vec4 p = modelViewMatrix * vec4(position, 1.0);
        sight = -p.xyz;
        viewN = normalMatrix * normal;
        gl_Position = projectionMatrix * p;
      }`,
    fragmentShader: `
      varying vec3 localPoint, viewN, sight;
      uniform vec3 uColor;
      uniform float uTime;
      void main() {
        vec3 n = normalize(viewN), eye = normalize(sight);
        float ndv = clamp(dot(n, eye), 0.0, 1.0);
        float edge = pow(1.0 - ndv, 2.0);
        vec3 p = localPoint;
        vec3 w = p * 5.0 + 1.15 * sin(p.zxy * 3.4 + uTime * 3.2);
        float coil = sin(w.y + uTime * 2.8) + 0.65 * cos(w.x - w.z - uTime * 2.1);
        float filament = 1.0 - smoothstep(0.03, 0.30, abs(coil));
        float hotCore = pow(ndv, 3.0);
        vec3 deep = uColor * 0.45;
        vec3 bright = mix(uColor, vec3(1.0, 0.97, 0.88), 0.55);
        vec3 c = mix(deep, uColor * 1.18, clamp(0.45 + filament * 0.65 + edge * 0.55, 0.0, 1.0));
        c = mix(c, bright, clamp(hotCore * 0.68 + edge * 0.35, 0.0, 0.88));
        float alpha = clamp(0.65 + hotCore * 0.35 + edge * 0.30, 0.0, 0.96);
        gl_FragColor = vec4(c, alpha);
        #include <colorspace_fragment>
      }`,
  });
}

// 飞行弹道落点微光星标（替代旧版突兀悬浮的五棱大圆锥箭头）。
function createWowReticleMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0x62d9ff) },
      uTime: timeUniform,
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv * 2.0 - 1.0;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform vec3 uColor;
      uniform float uTime;
      void main() {
        float r = length(vUv);
        if (r > 1.0) discard;
        float ring = exp(-abs(r - 0.72) * 18.0);
        float core = exp(-r * 4.5) * (0.75 + 0.25 * sin(uTime * 9.0));
        vec3 col = mix(uColor, vec3(1.0, 0.96, 0.88), core * 0.55);
        gl_FragColor = vec4(col, clamp((ring * 0.65 + core * 0.82) * 0.85, 0.0, 0.9));
        #include <colorspace_fragment>
      }`,
  });
}

// 2902 熔岩/艾泽里特地裂焦土贴花（替代 15 组褐色方条蜘蛛腿）。
function createWowFissureMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform,
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: -2,
    polygonOffsetUnits: -2,
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv * 2.0 - 1.0;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform float uTime;
      float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
      float noise(vec2 p) {
        vec2 i = floor(p), f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
                   mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x), f.y);
      }
      void main() {
        float r = length(vUv);
        if (r > 1.0) discard;
        float a = atan(vUv.y, vUv.x);
        float n = noise(vUv * 5.5) * 0.65 + noise(vUv * 12.0) * 0.35;
        float scorch = smoothstep(0.95, 0.22, r + (n - 0.5) * 0.32);
        // 5 道有机分叉熔岩裂纹 + 焦黑裂口
        float branch = abs(fract((a + (n - 0.5) * 1.15) * 0.79577) - 0.5);
        float crack = (1.0 - smoothstep(0.018, 0.105 * (1.0 - r * 0.58), branch)) * smoothstep(0.88, 0.12, r);
        float hotCenter = exp(-r * 3.8) * (0.65 + 0.35 * n);
        float pulse = 0.80 + 0.20 * sin(uTime * 3.1 + n * 6.0);
        vec3 rock = vec3(0.05, 0.04, 0.05);
        vec3 magma = mix(vec3(0.98, 0.38, 0.08), vec3(1.0, 0.86, 0.38), clamp((crack * 1.25 + hotCenter * 0.75) * pulse, 0.0, 1.0));
        vec3 col = mix(rock, magma, clamp(crack * 1.45 + hotCenter * 0.85, 0.0, 1.0));
        float aOut = clamp(scorch * 0.78 + crack * 0.94 + hotCenter * 0.65, 0.0, 0.95);
        gl_FragColor = vec4(col, aOut);
        #include <colorspace_fragment>
      }`,
  });
}

// 2909 暮光处决高精金属符文战锤（锻造微粒陨铁 + 锻金箍 + 发光晶脉符文锤面，告别无纹理塑料块）。
function createSculptedTwilightHammer(glowTex, timeUniform) {
  const root = new THREE.Group();
  const grainTex = createStoneMicroGrainTexture();
  const ironMat = new THREE.MeshStandardMaterial({
    color: 0x352e46, metalness: 0.86, roughness: 0.30, envMapIntensity: 1.35,
    bumpMap: grainTex, bumpScale: 0.08,
  });
  const goldMat = new THREE.MeshStandardMaterial({
    color: 0xe6b85c, metalness: 0.90, roughness: 0.22, envMapIntensity: 1.42,
    emissive: 0x4a2f08, emissiveIntensity: 0.38,
  });
  const runeMat = createCrystalVeinMaterial(0x6ecaff, timeUniform, { emissiveBoost: 1.25 });
  const runeBandMat = createRunicAuraRingMaterial(0x7dd3fc, timeUniform, 0.92);
  // 战锤长柄与尾饰
  const haft = new THREE.Mesh(new THREE.CylinderGeometry(0.32, 0.38, 7.6, 16), ironMat);
  haft.position.y = -3.6;
  const grip = new THREE.Mesh(new THREE.CylinderGeometry(0.42, 0.42, 1.4, 16), goldMat);
  grip.position.y = -1.2;
  const pommel = new THREE.Mesh(new THREE.OctahedronGeometry(0.62, 1), goldMat);
  pommel.position.y = -7.5;
  // 锤头主体（锻造暮光符文战锤：收腰八角金属锤身 + 双金箍 + 发光符文环）
  const head = new THREE.Mesh(new THREE.CylinderGeometry(1.52, 1.52, 6.4, 8).rotateZ(Math.PI / 2), ironMat);
  for (const s of [-1, 1]) {
    const flange = new THREE.Mesh(new THREE.CylinderGeometry(1.98, 1.56, 1.35, 8).rotateZ(Math.PI / 2), goldMat);
    flange.position.x = s * 3.25;
    const face = new THREE.Mesh(new THREE.CylinderGeometry(1.48, 1.72, 0.52, 8).rotateZ(Math.PI / 2), runeMat);
    face.position.x = s * 4.02;
    const runeBand = new THREE.Mesh(new THREE.TorusGeometry(1.64, 0.14, 10, 28).rotateY(Math.PI / 2), runeBandMat);
    runeBand.position.x = s * 1.75;
    root.add(flange, face, runeBand);
  }
  const collar = new THREE.Mesh(new THREE.TorusGeometry(1.88, 0.22, 10, 24).rotateY(Math.PI / 2), goldMat);
  const coreGem = new THREE.Mesh(new THREE.OctahedronGeometry(1.15, 1), runeMat);
  coreGem.scale.set(0.75, 1.25, 1.1);
  const halo = new THREE.Sprite(new THREE.SpriteMaterial({
    color: 0x8cd2ff, map: glowTex, blending: THREE.AdditiveBlending, transparent: true, opacity: 0.52, depthWrite: false,
  }));
  halo.scale.set(8.6, 8.6, 1);
  root.add(haft, grip, pommel, head, collar, coreGem, halo);
  return root;
}

// 2902/2910 艾泽里特矿物晶体簇（深核矿脉着色器 + 切割晶面高光 + 锻金副晶，彻底告别塑料八面体）。
function createSculptedCrystal(isSplit, glowTex, timeUniform) {
  const root = new THREE.Group();
  const mainCol = isSplit ? 0xe848c4 : 0x3ec8ff;
  const shardMat = createCrystalVeinMaterial(mainCol, timeUniform, { emissiveBoost: 1.15 });
  const goldMat = new THREE.MeshStandardMaterial({
    color: 0xf0be54, emissive: 0x704208, emissiveIntensity: 0.42,
    roughness: 0.20, metalness: 0.88, envMapIntensity: 1.4,
  });
  const main = new THREE.Mesh(new THREE.OctahedronGeometry(0.92, 0), shardMat);
  main.scale.set(0.68, 1.75, 0.68);
  root.add(main);
  for (const s of [-1, 1]) {
    const side = new THREE.Mesh(new THREE.OctahedronGeometry(0.62, 0), isSplit ? shardMat : goldMat);
    side.scale.set(0.55, 1.35, 0.55);
    side.position.set(s * 0.46, -0.15, 0);
    side.rotation.z = -s * 0.42;
    root.add(side);
  }
  const spr = new THREE.Sprite(new THREE.SpriteMaterial({
    color: mainCol, map: glowTex, blending: THREE.AdditiveBlending, transparent: true, opacity: 0.46, depthWrite: false,
  }));
  spr.scale.set(4.4, 4.4, 1);
  root.add(spr);
  return root;
}

// 天降光耀/熔岩陨石（熔岩龟裂核心 + 柔和渐变火焰尾流，告别硬边青色锥体）。
function createSculptedMeteor(glowTex, timeUniform) {
  const root = new THREE.Group();
  const spellTex = createSpellNoiseTexture();
  const core = new THREE.Mesh(
    new THREE.SphereGeometry(0.76, 18, 14),
    new THREE.ShaderMaterial({
      uniforms: { uTime: timeUniform || { value: 0 }, uSpellTex: { value: spellTex } },
      vertexShader: `
        varying vec3 vN, vV, vP;
        void main() {
          vP = position;
          vec4 mv = modelViewMatrix * vec4(position, 1.0);
          vN = normalize(normalMatrix * normal);
          vV = normalize(-mv.xyz);
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `
        varying vec3 vN, vV, vP;
        uniform float uTime;
        uniform sampler2D uSpellTex;
        void main() {
          float ndv = clamp(dot(normalize(vN), normalize(vV)), 0.0, 1.0);
          vec3 n = texture2D(uSpellTex, vP.xy * 1.1 + vec2(0.0, uTime * 0.35)).rgb;
          float crack = smoothstep(0.32, 0.76, n.g);
          vec3 crust = vec3(0.24, 0.06, 0.03);
          vec3 magma = mix(vec3(1.15, 0.38, 0.06), vec3(1.55, 1.18, 0.45), crack);
          vec3 col = mix(crust, magma, clamp(crack * 0.85 + pow(1.0 - ndv, 1.8) * 0.85 + 0.25, 0.0, 1.0));
          gl_FragColor = vec4(col, 1.0);
          #include <colorspace_fragment>
        }`,
    })
  );
  const tailGeo = new THREE.ConeGeometry(0.78, 3.6, 18, 1, true);
  tailGeo.translate(0, 1.8, 0);
  const tail = new THREE.Mesh(
    tailGeo,
    new THREE.ShaderMaterial({
      uniforms: { uTime: timeUniform || { value: 0 }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      side: THREE.DoubleSide,
      vertexShader: `
        varying vec2 vUv;
        varying vec3 vN, vV;
        void main() {
          vUv = uv;
          vec4 mv = modelViewMatrix * vec4(position, 1.0);
          vN = normalize(normalMatrix * normal);
          vV = normalize(-mv.xyz);
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `
        varying vec2 vUv;
        varying vec3 vN, vV;
        uniform float uTime;
        uniform sampler2D uSpellTex;
        void main() {
          float soft = pow(abs(dot(normalize(vN), normalize(vV))), 1.35);
          vec3 n = texture2D(uSpellTex, vec2(vUv.x * 2.5, vUv.y * 1.8 - uTime * 1.9)).rgb;
          float h = smoothstep(1.0, 0.08, vUv.y) * smoothstep(0.0, 0.14, vUv.y);
          vec3 col = mix(vec3(1.15, 0.34, 0.06), vec3(1.45, 0.92, 0.35), smoothstep(0.75, 0.12, vUv.y));
          float aOut = clamp(h * soft * (0.35 + 0.85 * n.g * n.r), 0.0, 0.78);
          gl_FragColor = vec4(col * aOut, aOut);
          #include <colorspace_fragment>
        }`,
    })
  );
  const spr = new THREE.Sprite(new THREE.SpriteMaterial({
    color: 0xff9d3b, map: glowTex, blending: THREE.AdditiveBlending, transparent: true, opacity: 0.52, depthWrite: false,
  }));
  spr.scale.set(4.2, 4.2, 1);
  root.add(core, tail, spr);
  return root;
}

// 魔兽风格奥术/圣光/虚空通透护盾穹顶（平滑菲涅尔轮廓 + 细腻能量流波 + 清晰底圈，绝不出现杂乱碎玻璃折线）。
function createWowShieldMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0x62d9ff) },
      uTime: timeUniform,
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    vertexShader: `
      varying vec3 localPoint, viewN, sight;
      void main() {
        localPoint = position;
        vec4 p = modelViewMatrix * vec4(position, 1.0);
        sight = -p.xyz;
        viewN = normalMatrix * normal;
        gl_Position = projectionMatrix * p;
      }`,
    fragmentShader: `
      varying vec3 localPoint, viewN, sight;
      uniform vec3 uColor;
      uniform float uTime;
      uniform sampler2D uSpellTex;
      void main() {
        vec3 n = normalize(viewN), eye = normalize(sight);
        float ndv = abs(dot(n, eye));
        float edge = pow(1.0 - ndv, 2.6);
        vec3 p = normalize(localPoint);
        float az = atan(p.z, p.x) / 6.2831853 + 0.5;
        vec3 flow = texture2D(uSpellTex, vec2(az * 3.0 + uTime * 0.04, p.y * 1.6 - uTime * 0.22)).rgb;
        float sweep = exp(-abs(fract(p.y * 1.5 - uTime * 0.28) - 0.5) * 14.0) * 0.28;
        float baseRim = smoothstep(0.18, 0.0, localPoint.y);
        float bodyTint = (0.04 + 0.06 * flow.r) * (1.0 - baseRim);
        vec3 rimCol = mix(uColor * 1.25, vec3(0.95, 0.99, 1.0), 0.45);
        vec3 col = uColor * (bodyTint + sweep * (0.4 + 0.6 * flow.g) + edge * 0.65) + rimCol * (edge * 0.72 + baseRim * 0.78);
        float aOut = clamp(0.06 + 0.68 * edge + 0.52 * baseRim + sweep * 0.18, 0.0, 0.84);
        gl_FragColor = vec4(col, aOut);
        #include <colorspace_fragment>
      }`,
  });
}

// 练习模式矩形危险通道（正面劈砍/直线冲击）升级为魔兽风格半透明流光预警带。
function createWowLaneMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0xffb844) },
      uTime: timeUniform,
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: -3,
    polygonOffsetUnits: -3,
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform vec3 uColor;
      uniform float uTime;
      void main() {
        float side = min(vUv.x, 1.0 - vUv.x);
        float end = min(vUv.y, 1.0 - vUv.y);
        float rail = 1.0 - smoothstep(0.015, 0.075, side);
        float cap = 1.0 - smoothstep(0.01, 0.045, end);
        float chevron = 0.5 + 0.5 * sin((vUv.y * 10.0 - abs(vUv.x - 0.5) * 4.0) * 3.14159 - uTime * 5.2);
        float wave = smoothstep(0.55, 0.96, chevron) * 0.28;
        float rimGlow = exp(-side * 16.0) * 0.45;
        vec3 col = mix(uColor, vec3(1.0, 0.95, 0.78), clamp(rail * 0.65 + cap * 0.5 + wave * 0.5, 0.0, 0.85));
        float alpha = clamp(0.18 + rimGlow + rail * 0.55 + cap * 0.42 + wave, 0.0, 0.84);
        gl_FragColor = vec4(col, alpha);
        #include <colorspace_fragment>
      }`,
  });
}

function bindSharedColor(shaderMat, origMat) {
  if (origMat?.color) {
    shaderMat.uniforms.uColor.value = origMat.color;
    shaderMat.color = origMat.color;
  } else {
    shaderMat.color = shaderMat.uniforms.uColor.value;
  }
  return shaderMat;
}

// 2910 残影回响：用真实魔兽英雄模型克隆出深核菲涅尔虚空幻影（告别紫色半透明果冻塑料）。
function createSpectralEcho(gltf, glowTex, timeUniform) {
  const root = new THREE.Group();
  const model = SkeletonUtils.clone(gltf.scene);
  model.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(model);
  const size = new THREE.Vector3();
  box.getSize(size);
  const scale = 3.25 / Math.max(0.1, size.y);
  model.scale.setScalar(scale);
  model.position.y = -box.min.y * scale;
  const ghostMat = createSpectralGhostMaterial(0xb45cff, timeUniform);
  model.traverse(o => {
    if (!o.isMesh) return;
    o.material = ghostMat;
    o.frustumCulled = false;
    o.renderOrder = 5;
  });
  const aura = new THREE.Sprite(new THREE.SpriteMaterial({
    color: 0xc574ff, map: glowTex, blending: THREE.AdditiveBlending, transparent: true, opacity: 0.48, depthWrite: false,
  }));
  aura.position.y = 1.6;
  aura.scale.set(4.8, 4.8, 1);
  root.add(model, aura);
  if (gltf.animations?.length) {
    const mixer = new THREE.AnimationMixer(model);
    const clip = gltf.animations.find(a => a.name === 'CastReady')
      || gltf.animations.find(a => a.name === 'Stand')
      || gltf.animations[0];
    if (clip) {
      const act = mixer.clipAction(clip);
      act.setLoop(THREE.LoopRepeat);
      act.play();
      mixer.update(Math.random() * 2.0);
    }
    root.userData.mixer = mixer;
  }
  return root;
}

// 2903 凯瑟雷扎尔专属实景 3D 机制套件（零占用 zones[128] 通用池）：
// ① 场地外围「虚空束缚」光幕边界；②「蠕动的疯狂」边缘滚入宝珠 + 10 分钟「吞噬之怖」黑水池 + 史诗游荡黑水；
// ③「幻影之怒」爆发 + 4 个真实骨骼虚空分身「幻影回响」+ 锁定持续致命激光「幻影湮灭」扫清分身；
// ④「深渊领域」立体暗紫牢笼圆顶 + 30% 转阶段中止碎裂。
function create2903EncounterVfx(D, bossGltf, glowTex, vfxTime) {
  const root = new THREE.Group();
  if (D?.key !== 2903 || D?.sim) return { root, update() {} };

  const arenaR = (D.map?.radius || 52) - 1.2;
  const isMythic = Boolean(D.isMythic) || (D.damage || []).some(e => e[2] === 1325041);
  const isDemo = Boolean(D.isDemo);

  const samplePos = (uid, tMs) => {
    const tr = D.tracks?.[uid];
    if (!Array.isArray(tr) || !tr.length) return null;
    if (tMs <= tr[0][0]) return { x: -tr[0][2], z: tr[0][1] };
    const last = tr[tr.length - 1];
    if (tMs >= last[0]) return { x: -last[2], z: last[1] };
    let lo = 0, hi = tr.length - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (tr[mid][0] <= tMs) lo = mid;
      else hi = mid;
    }
    const a = tr[lo], b = tr[hi];
    const f = (tMs - a[0]) / Math.max(1, b[0] - a[0]);
    return { x: -(a[2] + (b[2] - a[2]) * f), z: a[1] + (b[1] - a[1]) * f };
  };

  // 1) 场地外缘「虚空束缚」半透明虚空边界环
  const wallGeo = new THREE.CylinderGeometry(arenaR, arenaR, 2.8, 64, 1, true);
  const wallMat = new THREE.ShaderMaterial({
    uniforms: { uTime: vfxTime },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    vertexShader: `
      varying vec2 vUv;
      void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }
    `,
    fragmentShader: `
      varying vec2 vUv;
      uniform float uTime;
      void main() {
        float w1 = 0.5 + 0.5 * sin(vUv.x * 48.0 + uTime * 2.2);
        float w2 = 0.5 + 0.5 * sin(vUv.x * 96.0 - uTime * 3.6 + vUv.y * 5.0);
        float fade = smoothstep(1.0, 0.05, vUv.y);
        float baseRim = smoothstep(0.24, 0.0, vUv.y);
        vec3 col = mix(vec3(0.28, 0.07, 0.48), vec3(0.76, 0.36, 1.0), baseRim * 0.75 + w1 * w2 * 0.45);
        float alpha = clamp((fade * 0.24 + baseRim * 0.42 + w1 * w2 * fade * 0.16), 0.0, 0.62);
        gl_FragColor = vec4(col, alpha);
        #include <colorspace_fragment>
      }
    `,
  });
  const boundaryWall = new THREE.Mesh(wallGeo, wallMat);
  boundaryWall.position.y = 1.4;
  boundaryWall.renderOrder = 3;
  root.add(boundaryWall);

  // 2) 预处理全部「蠕动的疯狂」(1305273) 滚入宝珠与 10 分钟「吞噬之怖」黑水记录
  const orbEvents = [];
  for (const m of D.marks || []) {
    if (m[2] !== 1305273 || m[3] <= 0) continue;
    const [a, b, , uid] = m;
    const hitP = samplePos(uid, a);
    const dropP = samplePos(uid, b);
    if (!hitP || !dropP) continue;
    const dist = Math.hypot(hitP.x, hitP.z);
    const ang = dist > 1 ? Math.atan2(hitP.z, hitP.x) : (uid * 1.17);
    const spawnP = { x: Math.cos(ang) * (arenaR - 1.5), z: Math.sin(ang) * (arenaR - 1.5) };
    orbEvents.push({ a, b, uid, spawnP, hitP, dropP, ang });
  }

  // 滚入疯狂宝珠池（16 颗：暗黑虚空核 + 扭曲紫光触须环 + 地面暗影尾迹）
  const orbGeo = new THREE.SphereGeometry(0.95, 16, 12);
  const orbMat = createWowOrbMaterial(vfxTime);
  orbMat.uniforms.uColor.value.setHex(0x9333ea);
  const orbRingGeo = new THREE.TorusGeometry(1.38, 0.09, 8, 28);
  const orbRingMat = createRunicAuraRingMaterial(0xe879f9, vfxTime, 0.85);
  const orbGroundMat = new THREE.ShaderMaterial({
    uniforms: { uTime: vfxTime },
    transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -3,
    vertexShader: 'varying vec2 vUv; void main(){ vUv = uv*2.0-1.0; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.0); }',
    fragmentShader: `
      varying vec2 vUv; uniform float uTime;
      void main() {
        float r = length(vUv); if (r > 1.0) discard;
        float a = atan(vUv.y, vUv.x);
        float tendril = 0.5 + 0.5 * sin(a * 5.0 - r * 7.0 + uTime * 5.0);
        float core = smoothstep(1.0, 0.15, r);
        vec3 col = mix(vec3(0.06, 0.01, 0.12), vec3(0.76, 0.24, 0.98), tendril * 0.55 + exp(-abs(r - 0.78) * 14.0) * 0.65);
        gl_FragColor = vec4(col, core * (0.58 + 0.28 * tendril));
        #include <colorspace_fragment>
      }`,
  });
  const orbPool = Array.from({ length: 16 }, () => {
    const g = new THREE.Group();
    const sphere = new THREE.Mesh(orbGeo, orbMat);
    const orbitRing = new THREE.Mesh(orbRingGeo, orbRingMat);
    orbitRing.rotation.x = Math.PI * 0.35;
    const groundDisc = new THREE.Mesh(new THREE.CircleGeometry(2.15, 24).rotateX(-Math.PI / 2), orbGroundMat);
    groundDisc.position.y = -1.24;
    groundDisc.renderOrder = 2;
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc026d3, transparent: true, opacity: 0.65, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    halo.scale.set(4.6, 4.6, 1);
    g.add(sphere, orbitRing, groundDisc, halo);
    g.userData.orbitRing = orbitRing;
    g.visible = false;
    root.add(g);
    return g;
  });

  // 10 分钟静态「吞噬之怖」黑水池（96 滩：有机锯齿虚空侵蚀边缘 + 深渊漆黑核心 + 紫色虚空裂纹脉络，告别平整紫圆饼）
  const puddleGeo = new THREE.CircleGeometry(1, 32).rotateX(-Math.PI / 2);
  const puddleMat = new THREE.ShaderMaterial({
    uniforms: { uTime: vfxTime },
    transparent: true,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -2,
    polygonOffsetUnits: -2,
    vertexShader: `
      varying vec2 vUv;
      void main() { vUv = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }
    `,
    fragmentShader: `
      varying vec2 vUv;
      uniform float uTime;
      float h21(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
      float vn(vec2 p){
        vec2 i=floor(p), f=fract(p); f=f*f*(3.0-2.0*f);
        return mix(mix(h21(i),h21(i+vec2(1,0)),f.x), mix(h21(i+vec2(0,1)),h21(i+vec2(1,1)),f.x), f.y);
      }
      float fbm(vec2 p, float t){
        float n = 0.55*vn(p + vec2(t*0.25, -t*0.20));
        n += 0.30*vn(p*2.15 - vec2(t*0.35, t*0.28));
        n += 0.15*vn(p*4.4 + vec2(-t*0.45, t*0.38));
        return n;
      }
      void main() {
        float r = length(vUv);
        float a = atan(vUv.y, vUv.x);
        float n1 = fbm(vUv * 3.2, uTime);
        float n2 = fbm(vUv * 5.8 + vec2(n1 * 1.4), uTime * 1.35);
        float jagged = 0.85 + 0.13 * (n1 - 0.5) * 2.0 + 0.04 * sin(a * 7.0 + uTime * 0.9);
        if (r > jagged) discard;
        float edgeDist = jagged - r;
        float rim = exp(-edgeDist * 19.0);
        float body = smoothstep(0.0, 0.16, edgeDist);
        float veins = 1.0 - smoothstep(0.02, 0.13, abs(n2 - 0.50));
        float bubble = smoothstep(0.76, 0.92, n2) * smoothstep(0.82, 0.12, r);
        vec3 abyss = mix(vec3(0.03, 0.01, 0.07), vec3(0.14, 0.03, 0.24), n1 * 0.85);
        vec3 col = abyss + vec3(0.58, 0.18, 0.94) * (veins * 0.58 + bubble * 0.45);
        col = mix(col, vec3(0.84, 0.36, 1.0), rim * 0.82);
        float alpha = clamp(body * (0.86 + 0.10 * n1) + rim * 0.78, 0.0, 0.95);
        gl_FragColor = vec4(col, alpha);
        #include <colorspace_fragment>
      }
    `,
  });
  const puddlePool = Array.from({ length: Math.min(96, Math.max(1, orbEvents.length)) }, () => {
    const mesh = new THREE.Mesh(puddleGeo, puddleMat);
    mesh.position.y = 0.065;
    mesh.renderOrder = 2;
    mesh.visible = false;
    root.add(mesh);
    return mesh;
  });

  // 史诗专属：活体游荡的「吞噬之怖」（最多 8 团：5 触须有机虚空地面拖痕 + 浮空暗影虚空魔核 + 双绕飞暗紫幽灵火星）
  const wanderMat = new THREE.ShaderMaterial({
    uniforms: { uTime: vfxTime },
    transparent: true,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -3,
    polygonOffsetUnits: -3,
    vertexShader: `
      varying vec2 vUv;
      void main() { vUv = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }
    `,
    fragmentShader: `
      varying vec2 vUv;
      uniform float uTime;
      void main() {
        float r = length(vUv);
        float a = atan(vUv.y, vUv.x);
        float arms = 0.82 + 0.16 * sin(a * 5.0 - uTime * 3.2 + r * 4.5);
        if (r > arms) discard;
        float ed = arms - r;
        float swirl = 0.5 + 0.5 * sin(a * 5.0 + r * 9.5 - uTime * 4.8);
        float rim = exp(-ed * 16.0);
        vec3 core = mix(vec3(0.05, 0.01, 0.10), vec3(0.46, 0.06, 0.42), swirl * 0.65);
        vec3 col = mix(core, vec3(0.98, 0.30, 0.76), rim * 0.90 + exp(-r * 3.5) * 0.35);
        float alpha = clamp(smoothstep(0.0, 0.22, ed) * 0.86 + rim * 0.90, 0.0, 0.95);
        gl_FragColor = vec4(col, alpha);
        #include <colorspace_fragment>
      }
    `,
  });
  const wraithGeo = new THREE.IcosahedronGeometry(1.15, 2);
  const wraithMat = new THREE.ShaderMaterial({
    uniforms: { uTime: vfxTime },
    transparent: true,
    depthWrite: false,
    vertexShader: `
      varying vec3 vN, vV, vPos;
      uniform float uTime;
      void main() {
        vec3 p = position;
        float disp = 0.14 * sin(p.x * 3.5 + uTime * 4.2) * cos(p.y * 3.8 - uTime * 3.6);
        p += normal * disp;
        vPos = p;
        vec4 mv = modelViewMatrix * vec4(p, 1.0);
        vN = normalize(normalMatrix * normal);
        vV = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vN, vV, vPos;
      uniform float uTime;
      void main() {
        float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.0);
        float pulse = 0.5 + 0.5 * sin(vPos.y * 5.0 - uTime * 5.5);
        vec3 col = mix(vec3(0.05, 0.01, 0.11), vec3(0.96, 0.28, 0.82), clamp(fres * 1.15 + pulse * 0.22, 0.0, 1.0));
        gl_FragColor = vec4(col, clamp(0.68 + fres * 0.32, 0.0, 0.95));
        #include <colorspace_fragment>
      }`,
  });
  const wanderPool = isMythic ? Array.from({ length: 8 }, () => {
    const g = new THREE.Group();
    const disk = new THREE.Mesh(puddleGeo, wanderMat);
    disk.position.y = 0.095;
    disk.scale.setScalar(3.4);
    disk.renderOrder = 3;
    const wraith = new THREE.Mesh(wraithGeo, wraithMat);
    wraith.position.y = 1.65;
    wraith.renderOrder = 5;
    const wispA = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xf43f97, transparent: true, opacity: 0.72, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    wispA.scale.set(3.2, 3.2, 1);
    const wispB = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xa855f7, transparent: true, opacity: 0.62, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    wispB.scale.set(2.4, 2.4, 1);
    g.add(disk, wraith, wispA, wispB);
    g.userData = { wraith, wispA, wispB };
    g.visible = false;
    root.add(g);
    return g;
  }) : [];

  // 3)「幻影回响」4 个真实虚空幽影分身（共享 Premultiplied Alpha 暗核虚空幽影着色器）
  const cloneGhostMat = createSpectralGhostMaterial(0x9b4dff, vfxTime);
  const cloneActors = Array.from({ length: 4 }, (_, cIdx) => {
    const g = new THREE.Group();
    let mixer = null;
    const actions = {};
    let curAct = null;
    if (bossGltf) {
      const m = SkeletonUtils.clone(bossGltf.scene);
      m.updateMatrixWorld(true);
      const box = new THREE.Box3().setFromObject(m);
      const sz = new THREE.Vector3();
      box.getSize(sz);
      const sc = 9.0 / Math.max(0.1, sz.y);
      m.scale.setScalar(sc);
      m.position.y = -box.min.y * sc;
      m.traverse(o => {
        if (!o.isMesh) return;
        o.material = cloneGhostMat;
        o.frustumCulled = false;
        o.renderOrder = 5;
      });
      g.add(m);
      if (bossGltf.animations?.length) {
        mixer = new THREE.AnimationMixer(m);
        for (const clip of bossGltf.animations) actions[clip.name] = mixer.clipAction(clip);
        curAct = actions.CastReady || actions.Stand || Object.values(actions)[0];
        if (curAct) {
          curAct.setLoop(THREE.LoopRepeat);
          curAct.play();
          mixer.update(cIdx * 0.45);
        }
      }
    }
    const play = (name) => {
      const pick = actions[name] || actions.CastReady || actions.Stand || Object.values(actions)[0];
      if (!pick || pick === curAct) return;
      pick.reset();
      pick.enabled = true;
      pick.setLoop(name === 'Cast' ? THREE.LoopOnce : THREE.LoopRepeat);
      pick.clampWhenFinished = name === 'Cast';
      pick.play();
      if (curAct) curAct.crossFadeTo(pick, 0.18, false);
      curAct = pick;
    };
    const baseRing = new THREE.Mesh(
      new THREE.PlaneGeometry(6.8, 6.8).rotateX(-Math.PI / 2),
      createSoftUnitRingMaterial(0xc084fc, vfxTime, { opacity: 0.86, innerR: 0.78, outerR: 0.94 })
    );
    baseRing.position.y = 0.14;
    const aura = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc084fc, transparent: true, opacity: 0.52, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    aura.position.y = 4.5;
    aura.scale.set(9.0, 9.0, 1);
    g.add(baseRing, aura);
    g.visible = false;
    root.add(g);
    return { g, baseRing, aura, mixer, play };
  });

  // 高精暴雪虚空波动丝带激光束（双正交波纹丝带 + 贴地预警光道，彻底告别圆柱塑料棒与死白内核）
  const ribHGeo = new THREE.PlaneGeometry(0.92, 1, 1, 24).rotateX(-Math.PI / 2);
  const ribVGeo = new THREE.PlaneGeometry(0.92, 1, 1, 24).rotateX(-Math.PI / 2).rotateZ(Math.PI / 2);
  const laneGeo = new THREE.PlaneGeometry(1.75, 1).rotateX(-Math.PI / 2);
  const echoBeams = Array.from({ length: 2 }, () => {
    const laneMat = createWowLaneMaterial(vfxTime);
    laneMat.uniforms.uColor.value.setHex(0xff4d79);
    const laneMesh = new THREE.Mesh(laneGeo, laneMat);
    laneMesh.renderOrder = 4;
    laneMesh.visible = false;

    const aimMat = createEnergyRibbonBeamMaterial(vfxTime);
    aimMat.uniforms.uColor.value.setHex(0xff5a87);
    aimMat.uniforms.uMode.value = 1.0;
    aimMat.uniforms.uLen.value = 36.0;
    aimMat.color = aimMat.uniforms.uColor.value;
    const aimMesh = new THREE.Group();
    const aimH = new THREE.Mesh(ribHGeo, aimMat);
    const aimV = new THREE.Mesh(ribVGeo, aimMat);
    aimH.renderOrder = aimV.renderOrder = 6;
    aimMesh.add(aimH, aimV);
    aimMesh.visible = false;

    const sheathMat = createEnergyRibbonBeamMaterial(vfxTime);
    sheathMat.uniforms.uColor.value.setHex(0xc026d3);
    sheathMat.uniforms.uMode.value = 0.0;
    sheathMat.uniforms.uLen.value = 36.0;
    const sheathMesh = new THREE.Group();
    const shH = new THREE.Mesh(ribHGeo, sheathMat);
    const shV = new THREE.Mesh(ribVGeo, sheathMat);
    shH.renderOrder = shV.renderOrder = 7;
    sheathMesh.add(shH, shV);
    sheathMesh.visible = false;

    const coreMesh = new THREE.Group();
    coreMesh.visible = false;

    const muzzle = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xf0abfc, transparent: true, opacity: 0.78, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    muzzle.scale.set(4.5, 4.5, 1);
    muzzle.visible = false;

    root.add(laneMesh, aimMesh, sheathMesh, coreMesh, muzzle);
    return { laneMesh, laneMat, aimMesh, aimMat, coreMesh, sheathMesh, muzzle };
  });

  // 幻影之怒爆发波 + 分身被射线清除爆裂环（Premultiplied Alpha 发光波环，告别硬边塑料圆环）
  const burstRings = Array.from({ length: 3 }, (_, idx) => {
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(2.0, 2.0).rotateX(-Math.PI / 2),
      createSoftUnitRingMaterial(idx === 0 ? 0xf59e0b : 0xf0abfc, vfxTime, { opacity: 0.88, innerR: 0.74, outerR: 0.96 })
    );
    mesh.position.y = 0.25;
    mesh.visible = false;
    root.add(mesh);
    return mesh;
  });

  // 实战模式（!isDemo）：基于真实 1307759「幻影回响」施法时刻，按真实存活团员坐标求解安全避人通道，
  // 还原 4 个虚空分身与高精激光清分身演出，避免切回实战印证时分身与射线消失，且绝不让发射激光横穿大团站位。
  const liveEchoWaves = [];
  if (!isDemo) {
    const distPointToRay = (px, pz, ax, az, ux, uz) => {
      const vx = px - ax, vz = pz - az;
      const proj = vx * ux + vz * uz;
      if (proj < 0) return Math.hypot(vx, vz);
      return Math.abs(vx * (-uz) + vz * ux);
    };
    const solveWave = (castEnd, singlePair = false) => {
      const aimStart = castEnd + 650;
      const lockAt = castEnd + 3600;
      const fireStart = castEnd + 4200;
      const fireEnd = castEnd + 11500;
      const pts = [];
      let rcx = 0, rcz = 0;
      const sampleTimes = [fireStart + 600, fireStart + 3000, fireStart + 5600];
      const nPlayers = (D.roles || []).length;
      for (const stT of sampleTimes) {
        for (let uid = 1; uid < nPlayers; uid++) {
          const p = samplePos(uid, stT);
          if (!p) continue;
          if (Math.hypot(p.x, p.z) <= 34) {
            pts.push(p);
            rcx += p.x;
            rcz += p.z;
          }
        }
      }
      if (pts.length) { rcx /= pts.length; rcz /= pts.length; }
      const clampDisk = (x, z, maxR) => {
        const r = Math.hypot(x, z);
        if (r <= maxR || r < 1e-4) return { x, z };
        return { x: (x / r) * maxR, z: (z / r) * maxR };
      };
      let best = null;
      let bestScore = -1e9;
      for (let k = 0; k < 24; k++) {
        const theta = (k / 24) * Math.PI;
        const ux = Math.cos(theta), uz = Math.sin(theta);
        const nx = -uz, nz = ux;
        for (const d of [14, 17, 20]) {
          const m1x = rcx + nx * d, m1z = rcz + nz * d;
          const a = clampDisk(m1x - ux * 16, m1z - uz * 16, 26);
          const c = clampDisk(m1x + ux * 10, m1z + uz * 10, 24);
          const d1x = c.x - a.x, d1z = c.z - a.z;
          const l1 = Math.hypot(d1x, d1z);
          if (l1 < 12) continue;
          const u1x = d1x / l1, u1z = d1z / l1;

          let b = null, dPt = null, u2x = 0, u2z = 0;
          if (!singlePair) {
            const m2x = rcx - nx * d, m2z = rcz - nz * d;
            b = clampDisk(m2x + ux * 16, m2z + uz * 16, 26);
            dPt = clampDisk(m2x - ux * 10, m2z - uz * 10, 24);
            const d2x = dPt.x - b.x, d2z = dPt.z - b.z;
            const l2 = Math.hypot(d2x, d2z);
            if (l2 < 12) continue;
            u2x = d2x / l2; u2z = d2z / l2;
          }

          let minClear = 99;
          for (const p of pts) {
            const c1 = distPointToRay(p.x, p.z, a.x, a.z, u1x, u1z);
            if (c1 < minClear) minClear = c1;
            if (!singlePair) {
              const c2 = distPointToRay(p.x, p.z, b.x, b.z, u2x, u2z);
              if (c2 < minClear) minClear = c2;
            }
          }
          const avgR = singlePair
            ? (Math.hypot(a.x, a.z) + Math.hypot(c.x, c.z)) * 0.5
            : (Math.hypot(a.x, a.z) + Math.hypot(c.x, c.z) + Math.hypot(b.x, b.z) + Math.hypot(dPt.x, dPt.z)) * 0.25;
          const score = minClear - Math.abs(avgR - 20) * 0.08;
          if (score > bestScore) {
            bestScore = score;
            best = singlePair
              ? [
                { x: a.x, z: a.z, role: 'shooter', targetUid: -1, clearIdx: 1, aimEnd: { x: c.x, z: c.z }, sweepDir: 1 },
                { x: c.x, z: c.z, role: 'target', clearAt: fireStart + 1900 },
              ]
              : [
                { x: a.x, z: a.z, role: 'shooter', targetUid: -1, clearIdx: 2, aimEnd: { x: c.x, z: c.z }, sweepDir: 1 },
                { x: b.x, z: b.z, role: 'shooter', targetUid: -1, clearIdx: 3, aimEnd: { x: dPt.x, z: dPt.z }, sweepDir: -1 },
                { x: c.x, z: c.z, role: 'target', clearAt: fireStart + 1800 },
                { x: dPt.x, z: dPt.z, role: 'target', clearAt: fireStart + 2600 },
              ];
          }
        }
      }
      if (best) {
        liveEchoWaves.push({ burstAt: castEnd, spawnAt: castEnd, aimStart, lockAt, fireStart, fireEnd, clones: best });
      }
    };
    for (const c of D.casts || []) {
      if (c[2] === 1307759) solveWave(c[1], false);
    }
    if (isMythic) {
      const p2First = (D.casts || []).find(c => c[2] === 1309805);
      if (p2First) solveWave(p2First[0] + 1800, true);
    }
  }

  // 4) 深渊领域立体暗黑虚空牢笼结界（俯视顶心高度通透不糊地板，周壁呈厚重暗紫虚空迷雾幕墙 + 上升虚空裂隙）
  const domeMat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0x8b5cf6) },
      uTime: vfxTime,
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    vertexShader: `
      varying vec3 vN, vV, vLocal;
      void main() {
        vLocal = position;
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        vN = normalize(normalMatrix * normal);
        vV = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vN, vV, vLocal;
      uniform vec3 uColor;
      uniform float uTime;
      void main() {
        float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.2);
        float ang = atan(vLocal.z, vLocal.x);
        float baseBand = smoothstep(0.46, 0.0, vLocal.y);
        float seam = smoothstep(0.74, 0.98, 0.5 + 0.5 * sin(ang * 12.0 + vLocal.y * 5.0 - uTime * 2.4));
        float mist = 0.5 + 0.5 * sin(ang * 7.0 - uTime * 1.4) * cos(vLocal.y * 9.0 - uTime * 2.2);
        vec3 darkVoid = vec3(0.07, 0.02, 0.16);
        vec3 col = mix(darkVoid, uColor * 1.25, clamp(fres * 0.85 + seam * 0.45 + baseBand * 0.35, 0.0, 1.0));
        // 顶部中心极低不透明度（确保地板绿圈与半场红扇形 100% 锐利可见），四周结界壁深邃醒目
        float alpha = clamp(fres * 0.58 + baseBand * (0.48 + 0.18 * mist) + seam * fres * 0.35 + 0.03, 0.0, 0.84);
        gl_FragColor = vec4(col, alpha);
        #include <colorspace_fragment>
      }`,
  });
  const cageDome = new THREE.Mesh(new THREE.SphereGeometry(1, 40, 20, 0, Math.PI * 2, 0, Math.PI * 0.5), domeMat);
  cageDome.position.y = 0.06;
  cageDome.renderOrder = 4;
  cageDome.visible = false;
  root.add(cageDome);

  const abortSigs = (D.signals || []).filter(s => s[1] === 1306631 && s[3] === '起手');

  function placeBeam(mesh, ax, az, bx, bz, height, sx = 1, sy = 1) {
    const dx = bx - ax, dz = bz - az;
    const len = Math.max(0.5, Math.hypot(dx, dz));
    mesh.position.set(ax + dx * 0.5, height, az + dz * 0.5);
    mesh.rotation.set(0, Math.atan2(dx, dz), 0);
    mesh.scale.set(sx, sy, len);
    mesh.visible = true;
  }

  return {
    root,
    update(simTime, poses, realm, animDt = 0.016) {
      const slotIdx = isDemo ? Math.floor(simTime / 20000) : -1;
      const slotMeta = isDemo ? D.demoMeta?.slots?.[slotIdx] : null;

      // A) 滚入疯狂宝珠（a-4200 .. a）与 10 分钟静态黑水（b .. b+600000）+ 沙盘预设黑水
      let orbIdx = 0;
      let pudIdx = 0;
      const recentDrops = [];
      if (slotMeta?.demoPuddles?.length) {
        for (let i = 0; i < slotMeta.demoPuddles.length && pudIdx < puddlePool.length; i++) {
          const dp = slotMeta.demoPuddles[i];
          const pm = puddlePool[pudIdx++];
          pm.visible = true;
          pm.position.set(dp.x, 0.065, dp.z);
          pm.scale.setScalar(dp.r || 3.8);
          recentDrops.push({ b: slotMeta.start - 8000, dropP: dp });
        }
      }
      for (let i = 0; i < orbEvents.length; i++) {
        const ev = orbEvents[i];
        if (isDemo && (ev.a < slotMeta?.start || ev.a > slotMeta?.end + 1000)) continue;
        if (simTime >= ev.a - 4200 && simTime < ev.a && orbIdx < orbPool.length) {
          const u = clamp((simTime - (ev.a - 4200)) / 4200, 0, 1);
          const orb = orbPool[orbIdx++];
          orb.visible = true;
          orb.position.set(
            ev.spawnP.x + (ev.hitP.x - ev.spawnP.x) * u,
            1.35 + 0.22 * Math.sin(u * 12.0 + i),
            ev.spawnP.z + (ev.hitP.z - ev.spawnP.z) * u
          );
          if (orb.userData.orbitRing) {
            orb.userData.orbitRing.rotation.z = simTime * 0.005 + i;
            orb.userData.orbitRing.rotation.y = simTime * 0.0035 - i;
          }
          orb.scale.setScalar(0.85 + 0.25 * u);
        }
        if (simTime >= ev.b && simTime < ev.b + 600000 && pudIdx < puddlePool.length) {
          const pm = puddlePool[pudIdx++];
          pm.visible = true;
          const fadeIn = clamp((simTime - ev.b) / 450, 0.2, 1);
          pm.position.set(ev.dropP.x, 0.065 + (i % 5) * 0.002, ev.dropP.z);
          pm.scale.setScalar((3.1 + (i % 3) * 0.42) * fadeIn);
          recentDrops.push(ev);
        }
      }
      for (let i = orbIdx; i < orbPool.length; i++) orbPool[i].visible = false;
      for (let i = pudIdx; i < puddlePool.length; i++) puddlePool[i].visible = false;

      // B) 史诗游荡黑水（仅在已落水黑水后生成并缓慢巡游）
      if (wanderPool.length) {
        const activeDrops = recentDrops.slice(-wanderPool.length);
        for (let i = 0; i < wanderPool.length; i++) {
          const wg = wanderPool[i];
          if (i >= activeDrops.length) {
            wg.visible = false;
            continue;
          }
          const ev = activeDrops[i];
          const ageSec = Math.max(0, (simTime - ev.b) * 0.001);
          const baseAng = Math.atan2(ev.dropP.z, ev.dropP.x);
          const orbitAng = baseAng + (i % 2 ? 1 : -1) * ageSec * 0.14;
          const orbitR = clamp(24 + 10 * Math.sin(ageSec * 0.25 + i * 1.4), 18, arenaR - 6);
          wg.visible = true;
          wg.position.set(Math.cos(orbitAng) * orbitR, 0, Math.sin(orbitAng) * orbitR);
          const ud = wg.userData;
          if (ud?.wraith) {
            ud.wraith.position.y = 1.65 + 0.32 * Math.sin(ageSec * 3.1 + i * 1.7);
            ud.wraith.rotation.y = ageSec * 1.2 + i;
            ud.wispA.position.set(Math.cos(ageSec * 2.6 + i) * 1.75, 1.45 + 0.35 * Math.sin(ageSec * 3.8), Math.sin(ageSec * 2.6 + i) * 1.75);
            ud.wispB.position.set(Math.cos(-ageSec * 2.1 + i + 2.2) * 2.15, 2.05 + 0.28 * Math.cos(ageSec * 3.2), Math.sin(-ageSec * 2.1 + i + 2.2) * 2.15);
          }
        }
      }

      // C) 幻影回响 4 个真实虚空分身 + 精准瞄准/锁定变色警示 + 暴雪风格纤细虚空激光扫清分身（沙盘演示与实战录像印证共用）
      for (const br of burstRings) br.visible = false;
      for (const eb of echoBeams) {
        eb.laneMesh.visible = false;
        eb.aimMesh.visible = false;
        eb.coreMesh.visible = false;
        eb.sheathMesh.visible = false;
        eb.muzzle.visible = false;
      }
      const cfg = isDemo
        ? slotMeta?.demoBeams?.[0]
        : liveEchoWaves.find(w => simTime >= w.spawnAt && simTime <= w.fireEnd + 600);
      if (!cfg || simTime < cfg.spawnAt) {
        for (const ca of cloneActors) ca.g.visible = false;
      } else {
        // 幻影之怒全团爆发环
        if (simTime >= cfg.burstAt && simTime < cfg.burstAt + 1400) {
          const bf = (simTime - cfg.burstAt) / 1400;
          const bossP = poses?.[0] || { x: 0, z: 0 };
          burstRings[0].visible = true;
          burstRings[0].position.set(bossP.x, 0.35, bossP.z);
          burstRings[0].scale.setScalar(4 + bf * (arenaR * 0.92));
          burstRings[0].material.opacity = (1 - bf) * 0.85;
        }

        let beamIdx = 0;
        for (let i = 0; i < cloneActors.length; i++) {
          const ca = cloneActors[i];
          const cdef = cfg.clones[i];
          if (!cdef) {
            ca.g.visible = false;
            continue;
          }
          const clearedAt = cdef.clearAt || Infinity;
          if (simTime > clearedAt + 750 || simTime > cfg.fireEnd + 400) {
            ca.g.visible = false;
            continue;
          }
          ca.g.visible = true;
          ca.g.position.set(cdef.x, 0, cdef.z);
          let sc = clamp((simTime - cfg.spawnAt) / 650, 0.05, 1);
          if (simTime >= clearedAt) {
            const df = clamp((simTime - clearedAt) / 750, 0, 1);
            sc = Math.max(0.05, 1 - df);
            const br = burstRings[Math.min(2, Math.max(1, i - 1))] || burstRings[1];
            if (br) {
              br.visible = true;
              br.position.set(cdef.x, 0.32, cdef.z);
              br.scale.setScalar(2.6 + df * 11.0);
              br.material.opacity = (1 - df) * 0.94;
            }
          }
          ca.g.scale.setScalar(sc);

          // 发射分身：瞄准期跟踪被点名玩家（沙盘）或微调扫入通道（实战），锁定后廊道切换亮金橙警示，发炮射穿对侧分身！
          if (cdef.role === 'shooter' && beamIdx < echoBeams.length) {
            const eb = echoBeams[beamIdx++];
            let aimPt = cdef.aimEnd;
            if (simTime < cfg.lockAt && cdef.targetUid > 0 && poses?.[cdef.targetUid] && !poses[cdef.targetUid].stale) {
              aimPt = poses[cdef.targetUid];
            }
            const dx = aimPt.x - cdef.x;
            const dz = aimPt.z - cdef.z;
            let ang = Math.atan2(dx, dz);
            if (!isDemo && simTime < cfg.lockAt && cdef.sweepDir) {
              const u = clamp((simTime - cfg.aimStart) / Math.max(1, cfg.lockAt - cfg.aimStart), 0, 1);
              ang += (1 - u) * 0.18 * cdef.sweepDir;
            }
            ca.g.rotation.y = ang;

            const rayLen = arenaR * 1.45;
            const ex = cdef.x + Math.sin(ang) * rayLen;
            const ez = cdef.z + Math.cos(ang) * rayLen;
            const handX = cdef.x + Math.sin(ang) * 2.2;
            const handZ = cdef.z + Math.cos(ang) * 2.2;

            if (simTime >= cfg.aimStart && simTime < cfg.fireStart) {
              ca.play?.('CastReady');
              const isLocked = simTime >= cfg.lockAt;
              eb.laneMat.uniforms.uColor.value.setHex(isLocked ? 0xff9f1c : 0xff4d79);
              eb.aimMat.color.setHex(isLocked ? 0xffd166 : 0xff5a87);
              placeBeam(eb.laneMesh, handX, handZ, ex, ez, 0.10, isLocked ? 1.15 : 1.0, 1.0);
              placeBeam(eb.aimMesh, handX, handZ, ex, ez, 2.2, isLocked ? 1.05 : 0.75, isLocked ? 1.05 : 0.75);
              eb.aimMat.opacity = isLocked ? (0.78 + 0.22 * Math.sin(simTime * 0.045)) : (0.55 + 0.35 * Math.sin(simTime * 0.025));
              eb.muzzle.visible = true;
              eb.muzzle.position.set(handX, 2.2, handZ);
              eb.muzzle.scale.setScalar(isLocked ? 4.2 : 3.2);
            } else if (simTime >= cfg.fireStart && simTime <= cfg.fireEnd) {
              ca.play?.('Cast');
              eb.laneMat.uniforms.uColor.value.setHex(0xff4d79);
              placeBeam(eb.laneMesh, handX, handZ, ex, ez, 0.10, 1.25, 1.0);
              placeBeam(eb.sheathMesh, handX, handZ, ex, ez, 2.3, 1.05, 1.05);
              placeBeam(eb.coreMesh, handX, handZ, ex, ez, 2.3, 1.0, 1.0);
              eb.muzzle.visible = true;
              eb.muzzle.position.set(handX, 2.3, handZ);
              eb.muzzle.scale.setScalar(5.0);
            } else {
              ca.play?.('CastReady');
            }
          } else {
            ca.g.rotation.y = Math.atan2(-cdef.x, -cdef.z);
            ca.play?.('CastReady');
          }
          ca.mixer?.update(animDt);
        }
      }

      // D) 深渊领域立体暗紫半圆牢笼光罩 + 30% 转阶段中止碎裂演出
      const activeAbort = abortSigs.find(s => simTime >= s[0] && simTime < s[0] + 5700);
      if (realm?.cageActive && realm.cageCenter) {
        cageDome.visible = true;
        cageDome.position.set(realm.cageCenter.x, 0.06, realm.cageCenter.z);
        cageDome.scale.setScalar(realm.cageRadius || 16.5);
        domeMat.uniforms.uColor.value.setHex(0x8b5cf6);
      } else if (activeAbort) {
        const a0 = activeAbort[0];
        const sh = a0 + 4300;
        const tankP = poses?.[D.tanks?.[0]] || poses?.[0] || { x: 0, z: 0 };
        cageDome.visible = true;
        cageDome.position.set(tankP.x, 0.06, tankP.z);
        if (simTime < sh) {
          const u = clamp((simTime - a0) / (sh - a0), 0, 1);
          cageDome.scale.setScalar(3 + 7 * u);
          domeMat.uniforms.uColor.value.setHex(0xa855f7);
        } else {
          const sf = clamp((simTime - sh) / 1400, 0, 1);
          cageDome.scale.setScalar(10 + sf * 14);
          domeMat.uniforms.uColor.value.setHex(0xfbbf24);
          if (sf > 0.85) cageDome.visible = false;
        }
      } else {
        cageDome.visible = false;
      }
    },
  };
}

// 全团本（2902 / 2904 / 2905 / 2906 / 2907 / 2908 / 2909 / 2910）通用独立机制沙盘暴雪级 3D 特效引擎：
// 直接复用 WOW_ZONE_FRAG（六弧符文圈 / 裂纹喷发扇形 / 等离子声波环 / 锯齿虚空池）、熔岩地裂、螺旋光束、
// 高光艾泽里特结晶簇、彗焰陨石、暮光符文战锤、俯视通透菲涅尔穹顶、真实英雄幽影残影与泰坦矩阵，
// 确保所有 Boss 沙盘演示与示范团走位达到数学级精确对齐且具备一致的暴雪级视觉品质。
function createGenericDemoVfx(D, glowTex, vfxTime, ghostGltf, getAddGltf = null) {
  const root = new THREE.Group();
  if (!D?.isDemo || D.key === 2903 || !D.demoMeta?.slots) return { root, update() {} };

  const zoneGeo = new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2);
  const makeWowDecalMat = () => createWowZoneDecalMaterial(vfxTime, 0x4df5a8, 0.0);

  // 1) 地面法阵 / 分摊圈 / 危险圈 / 虚空黑水 / 熔岩地裂 / 扩散冲击波 池（最多 24 个）
  const zonePool = Array.from({ length: 24 }, () => {
    const mat = makeWowDecalMat();
    const mesh = new THREE.Mesh(zoneGeo, mat);
    mesh.position.y = 0.14;
    mesh.renderOrder = 4;
    mesh.visible = false;
    root.add(mesh);
    return { mesh, mat };
  });
  // 1b) 立体分摊上升光柱池（bjoc Cosmicism Beacon 风格，赋予分摊圈真实 3D 垂直体积感）
  const soakBeaconGeo = new THREE.CylinderGeometry(1, 1, 1, 28, 1, true);
  soakBeaconGeo.translate(0, 0.5, 0);
  const soakBeaconPool = Array.from({ length: 8 }, () => {
    const mat = createSoakBeaconMaterial(vfxTime);
    const mesh = new THREE.Mesh(soakBeaconGeo, mat);
    mesh.position.y = 0.10;
    mesh.renderOrder = 5;
    mesh.visible = false;
    root.add(mesh);
    return { mesh, mat };
  });
  const fissurePool = Array.from({ length: 10 }, () => {
    const mat = createWowFissureMaterial(vfxTime);
    const mesh = new THREE.Mesh(zoneGeo, mat);
    mesh.position.y = 0.11;
    mesh.renderOrder = 3;
    mesh.visible = false;
    root.add(mesh);
    return { mesh, mat };
  });

  // 2) 裂纹喷发扇形 / 头前劈砍 池（最多 6 个）
  const conePool = Array.from({ length: 6 }, () => {
    const mat = makeWowDecalMat();
    mat.uniforms.type.value = 1.0;
    const mesh = new THREE.Mesh(zoneGeo, mat);
    mesh.position.y = 0.16;
    mesh.renderOrder = 4;
    mesh.visible = false;
    root.add(mesh);
    return { mesh, mat };
  });

  // 3) 贴地虚空裂隙/射线池（groundRayPool：锯齿贴地暗墨裂口 + 升腾薄雾气帘，彻底告别地面悬浮塑料管）
  const groundRayGeo = new THREE.PlaneGeometry(1, 1, 1, 24).rotateX(-Math.PI / 2);
  groundRayGeo.translate(0, 0, 0.5);
  const groundMistGeo = new THREE.PlaneGeometry(1, 1, 24, 1);
  groundMistGeo.rotateY(Math.PI / 2);
  groundMistGeo.translate(0, 0.5, 0.5);
  const groundRayPool = Array.from({ length: 12 }, () => {
    const g = new THREE.Group();
    const rayMat = createGroundVoidRayMaterial(vfxTime);
    const mistMat = createGroundRayMistMaterial(vfxTime);
    const decal = new THREE.Mesh(groundRayGeo, rayMat);
    decal.position.y = 0.145;
    decal.renderOrder = 4;
    const mistA = new THREE.Mesh(groundMistGeo, mistMat);
    mistA.position.y = 0.12;
    mistA.renderOrder = 5;
    const mistB = new THREE.Mesh(groundMistGeo, mistMat);
    mistB.position.y = 0.12;
    mistB.rotation.z = 0.22;
    mistB.renderOrder = 5;
    const startGlow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc084fc, transparent: true, opacity: 0.42, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    const endGlow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc084fc, transparent: true, opacity: 0.42, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    g.add(decal, mistA, mistB, startGlow, endGlow);
    g.visible = false;
    root.add(g);
    return { g, decal, rayMat, mistA, mistB, mistMat, startGlow, endGlow };
  });

  // 3b) 空中波动丝带能量束 / 单位连线池（双正交多段波动丝带，彻底移除刚性圆柱管与死白光棒）
  const ribbonGeoH = new THREE.PlaneGeometry(1, 1, 1, 28).rotateX(-Math.PI / 2);
  ribbonGeoH.translate(0, 0, 0.5);
  const ribbonGeoV = new THREE.PlaneGeometry(1, 1, 1, 28).rotateX(-Math.PI / 2).rotateZ(Math.PI / 2);
  ribbonGeoV.translate(0, 0, 0.5);
  const beamPool = Array.from({ length: 12 }, () => {
    const g = new THREE.Group();
    const ribbonMat = createEnergyRibbonBeamMaterial(vfxTime);
    const ribH = new THREE.Mesh(ribbonGeoH, ribbonMat);
    const ribV = new THREE.Mesh(ribbonGeoV, ribbonMat);
    const startGlow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc084fc, transparent: true, opacity: 0.52, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc084fc, transparent: true, opacity: 0.58, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    g.add(ribH, ribV, startGlow, glow);
    g.visible = false;
    g.renderOrder = 6;
    root.add(g);
    return { g, ribH, ribV, ribbonMat, startGlow, glow };
  });

  // 4) 飞行投射物（艾泽里特结晶 / 碎裂水晶 / 天降陨石 / 宇宙星体与虚空宝珠）池（最多 12 颗）
  const orbPool = Array.from({ length: 12 }, () => {
    const g = new THREE.Group();
    const crystal = createSculptedCrystal(false, glowTex);
    const crystalSplit = createSculptedCrystal(true, glowTex);
    const meteor = createSculptedMeteor(glowTex, vfxTime);
    const sphereMat = createWowOrbMaterial(vfxTime);
    const sphere = new THREE.Mesh(new THREE.SphereGeometry(0.95, 16, 12), sphereMat);
    const sphereHalo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xc084fc, transparent: true, opacity: 0.65, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    sphereHalo.scale.set(4.5, 4.5, 1);
    const orbWrap = new THREE.Group();
    orbWrap.add(sphere, sphereHalo);
    g.add(crystal, crystalSplit, meteor, orbWrap);
    g.visible = false;
    root.add(g);
    return { g, crystal, crystalSplit, meteor, orbWrap, sphereMat, sphereHalo };
  });

  // 5) 场景 3D 立体道具（结晶柱 / 泰坦矩阵 / 通透护盾穹顶 / 虚空裂隙与黑洞 / 英雄幽影残影 / 暮光巨锤 / 传送门 / 圣光新月 / 星体 / 活体魔像或游荡虚空体）
  const makeMatrixMesh = () => {
    const g = new THREE.Group();
    const goldMat = new THREE.MeshStandardMaterial({
      color: 0xdcb464, metalness: 0.88, roughness: 0.22, envMapIntensity: 1.4,
      emissive: 0x3b2608, emissiveIntensity: 0.28,
    });
    const base = new THREE.Mesh(new THREE.CylinderGeometry(1.35, 1.75, 0.55, 8), goldMat);
    base.position.y = 0.28;
    const py = new THREE.Mesh(
      new THREE.OctahedronGeometry(1.15, 0),
      createCrystalVeinMaterial(0x38bdf8, vfxTime, { emissiveBoost: 1.18 })
    );
    py.scale.set(0.82, 2.05, 0.82);
    py.position.y = 2.75;
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(1.72, 0.11, 10, 32).rotateX(Math.PI / 2),
      createRunicAuraRingMaterial(0x60d5ff, vfxTime, 0.88)
    );
    ring.position.y = 2.35;
    const padMat = createWowZoneDecalMaterial(vfxTime, 0x38bdf8, 8.0);
    const pad = new THREE.Mesh(zoneGeo, padMat);
    pad.position.y = 0.12;
    pad.scale.setScalar(2.45);
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0x60d5ff, transparent: true, opacity: 0.42, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    halo.position.y = 2.75;
    halo.scale.set(5.0, 5.0, 1);
    g.add(base, py, ring, pad, halo);
    return { g, py, ring, halo };
  };

  const makeDomeMesh = () => {
    const mat = createWowShieldMaterial(vfxTime);
    const mesh = new THREE.Mesh(new THREE.SphereGeometry(1, 32, 18, 0, Math.PI * 2, 0, Math.PI * 0.5), mat);
    mesh.position.y = 0.05;
    mesh.renderOrder = 5;
    return { mesh, mat };
  };

  const makeRiftMesh = () => {
    const g = new THREE.Group();
    const mat = createWowZoneDecalMaterial(vfxTime, 0xa855f7, 9.0);
    const vortex = new THREE.Mesh(zoneGeo, mat);
    vortex.position.y = 0.02;
    vortex.renderOrder = 5;
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0x9b4dff, transparent: true, opacity: 0.42, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    halo.position.y = 0.45;
    halo.scale.set(2.2, 2.2, 1);
    g.add(vortex, halo);
    return { g, rim: { material: { color: mat.uniforms.tint.value } }, mat, halo };
  };

  const makeWraithMesh = () => {
    const g = new THREE.Group();
    const spellTex = createSpellNoiseTexture();
    const bodyMat = new THREE.ShaderMaterial({
      uniforms: { uTime: vfxTime, uColor: { value: new THREE.Color(0xa855f7) }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
      vertexShader: `
        varying vec3 vN, vV, vPos;
        uniform float uTime;
        void main() {
          vec3 p = position;
          float wave = 0.14 * sin(p.y * 3.8 - uTime * 4.5 + p.x * 2.5);
          p += normal * wave;
          vPos = p;
          vec4 mv = modelViewMatrix * vec4(p, 1.0);
          vN = normalize(normalMatrix * normal);
          vV = normalize(-mv.xyz);
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `
        varying vec3 vN, vV, vPos;
        uniform float uTime;
        uniform vec3 uColor;
        uniform sampler2D uSpellTex;
        void main() {
          float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
          float fres = pow(1.0 - ndv, 2.2);
          vec3 n = texture2D(uSpellTex, vec2(atan(vPos.z, vPos.x) * 0.45, vPos.y * 0.45 - uTime * 0.45)).rgb;
          float darkA = clamp(0.76 * (0.45 + 0.55 * ndv), 0.0, 0.84);
          vec3 premul = vec3(0.015, 0.006, 0.032) * darkA;
          vec3 glow = uColor * (fres * (1.15 + 0.55 * n.g) + n.g * 0.28) + mix(uColor, vec3(1.0, 0.94, 1.0), 0.45) * pow(fres, 2.2) * 0.72;
          float aOut = clamp(darkA + fres * 0.58, 0.0, 0.94);
          gl_FragColor = vec4(premul + glow, aOut);
          #include <colorspace_fragment>
        }`,
    });
    bodyMat.emissive = bodyMat.uniforms.uColor.value;
    const body = new THREE.Mesh(new THREE.IcosahedronGeometry(1.18, 2), bodyMat);
    body.scale.set(0.84, 1.38, 0.84);
    body.position.y = 2.2;
    const orbitMat = createRunicAuraRingMaterial(0xa855f7, vfxTime, 0.84);
    const orbitA = new THREE.Mesh(new THREE.TorusGeometry(1.55, 0.08, 8, 32), orbitMat);
    orbitA.position.y = 2.2;
    orbitA.rotation.set(0.82, 0.35, 0);
    const orbitB = new THREE.Mesh(new THREE.TorusGeometry(1.88, 0.06, 8, 32), orbitMat);
    orbitB.position.y = 2.2;
    orbitB.rotation.set(-0.68, -0.45, 0.4);
    const poolMat = createWowZoneDecalMaterial(vfxTime, 0xa855f7, 9.0);
    const pool = new THREE.Mesh(zoneGeo, poolMat);
    pool.position.y = 0.14;
    pool.scale.setScalar(1.9);
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xa855f7, transparent: true, opacity: 0.38, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    halo.position.y = 2.2;
    halo.scale.set(4.2, 4.2, 1);
    g.add(body, orbitA, orbitB, pool, halo);
    return {
      g,
      body,
      orbitA,
      orbitB,
      orbitMat,
      ring: { material: { color: poolMat.uniforms.tint.value } },
      halo,
    };
  };

  const makePortalMesh = () => {
    const g = new THREE.Group();
    const frameMat = new THREE.MeshStandardMaterial({
      color: 0xd4a44a, metalness: 0.88, roughness: 0.24, envMapIntensity: 1.4,
      emissive: 0x3b2208, emissiveIntensity: 0.30,
    });
    const frame = new THREE.Mesh(new THREE.TorusGeometry(2.75, 0.16, 12, 36), frameMat);
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(2.55, 0.22, 12, 36),
      createRunicAuraRingMaterial(0xc084fc, vfxTime, 0.90)
    );
    const vortex = new THREE.Mesh(
      new THREE.PlaneGeometry(5.6, 5.6),
      createVoidPortalShaderMaterial(0xb05cff, vfxTime)
    );
    vortex.renderOrder = 5;
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xa855f7, transparent: true, opacity: 0.48, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    halo.scale.set(7.0, 7.0, 1);
    g.position.y = 3.2;
    g.add(vortex, frame, ring, halo);
    return { g, ring, halo };
  };

  const makeCrescentMesh = () => {
    const g = new THREE.Group();
    const arc = new THREE.Mesh(
      new THREE.TorusGeometry(1.0, 0.14, 10, 36, Math.PI * 1.15).rotateX(Math.PI / 2),
      createRunicAuraRingMaterial(0xffe484, vfxTime, 0.94)
    );
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xffd566, transparent: true, opacity: 0.48, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    glow.position.y = 1.6;
    glow.scale.set(3.0, 3.0, 1);
    g.position.y = 0.25;
    g.add(arc, glow);
    return { g, arc, glow };
  };

  const crystalProps = Array.from({ length: 10 }, (_, i) => {
    const c = createSculptedCrystal(i >= 7, glowTex, vfxTime);
    c.visible = false;
    root.add(c);
    return c;
  });
  const matrixProps = Array.from({ length: 8 }, () => {
    const m = makeMatrixMesh();
    m.g.visible = false;
    root.add(m.g);
    return m;
  });
  const domeProps = Array.from({ length: 4 }, () => {
    const d = makeDomeMesh();
    d.mesh.visible = false;
    root.add(d.mesh);
    return d;
  });
  const riftProps = Array.from({ length: 6 }, () => {
    const r = makeRiftMesh();
    r.g.visible = false;
    root.add(r.g);
    return r;
  });
  const wraithProps = Array.from({ length: 8 }, () => {
    const w = makeWraithMesh();
    w.g.visible = false;
    root.add(w.g);
    return w;
  });
  // 真实暴雪 3D 小怪生物池：背景 GLB 就绪后替换 wraith/add 胶囊替身，朝向真实行进方向并播放跑步/战斗动作
  const creaturePool = [];
  function getCreatureSlot(slotIdx, gltf, targetH, colHex) {
    let entry = creaturePool[slotIdx];
    if (entry && entry.gltf === gltf) return entry;
    if (entry) root.remove(entry.g);
    const g = new THREE.Group();
    const model = SkeletonUtils.clone(gltf.scene);
    model.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(model);
    const sz = new THREE.Vector3();
    box.getSize(sz);
    const sc = (targetH || 4.2) / Math.max(0.1, sz.y);
    model.scale.setScalar(sc);
    model.position.y = -box.min.y * sc;
    model.traverse(o => {
      if (!o.isMesh) return;
      o.castShadow = true;
      o.receiveShadow = true;
      o.frustumCulled = false;
      if (o.material) {
        o.material = o.material.clone();
        if (typeof o.material.roughness === 'number') o.material.roughness = Math.min(o.material.roughness, 0.78);
        if (typeof o.material.metalness === 'number') o.material.metalness = Math.max(o.material.metalness, 0.16);
        if ('envMapIntensity' in o.material) o.material.envMapIntensity = 1.18;
        if (o.material.map) o.material.map.anisotropy = 8;
        if (o.material.transparent) o.material.depthWrite = false;
        applyUnitPbrShader(o.material, { rimColor: colHex ?? 0x9ecaff, rimStrength: 0.50, isAdd: true });
      }
    });
    const ring = new THREE.Mesh(
      new THREE.PlaneGeometry(3.3, 3.3).rotateX(-Math.PI / 2),
      createSoftUnitRingMaterial(colHex ?? 0x38bdf8, vfxTime, { opacity: 0.82, innerR: 0.74, outerR: 0.92 })
    );
    ring.position.y = 0.14;
    g.add(model, ring);
    const mixer = new THREE.AnimationMixer(model);
    const actions = {};
    for (const clip of gltf.animations || []) actions[clip.name] = mixer.clipAction(clip);
    let cur = null;
    const play = (name) => {
      const pick = actions[name] || actions.CastReady || actions.Attack || actions.Stand || Object.values(actions)[0];
      if (!pick || pick === cur) return;
      pick.reset();
      pick.enabled = true;
      pick.setLoop(THREE.LoopRepeat);
      pick.play();
      if (cur) cur.crossFadeTo(pick, 0.18, false);
      else pick.fadeIn(0.18);
      cur = pick;
    };
    play(actions.CastReady ? 'CastReady' : (actions.Attack ? 'Attack' : 'Stand'));
    mixer.update((slotIdx * 0.63) % 2.4);
    g.visible = false;
    root.add(g);
    entry = { g, model, ring, mixer, actions, play, gltf, baseH: targetH || 4.2, baseScale: sc, baseY: -box.min.y * sc };
    creaturePool[slotIdx] = entry;
    return entry;
  }
  const echoProps = Array.from({ length: 6 }, () => {
    const e = ghostGltf ? createSpectralEcho(ghostGltf, glowTex, vfxTime) : makeWraithMesh().g;
    e.visible = false;
    root.add(e);
    return e;
  });
  const portalProps = Array.from({ length: 4 }, () => {
    const p = makePortalMesh();
    p.g.visible = false;
    root.add(p.g);
    return p;
  });
  const crescentProps = Array.from({ length: 2 }, () => {
    const c = makeCrescentMesh();
    c.g.visible = false;
    root.add(c.g);
    return c;
  });
  const hammerProp = createSculptedTwilightHammer(glowTex, vfxTime);
  hammerProp.visible = false;
  root.add(hammerProp);

  const ZONE_COLORS = {
    soak: 0x4df5a8,
    danger: 0xff5a5f,
    void: 0xa855f7,
    eclipse: 0x7c3aed,
    holy: 0xffd566,
    arcane: 0x38bdf8,
    fire: 0xff8a3d,
  };

  const resolveEndpoint = (pt, poses) => {
    if (!pt) return null;
    if (pt.uid != null) {
      const p = poses?.[pt.uid];
      return p && !p.stale ? { x: p.x, z: p.z } : null;
    }
    return { x: pt.x, z: pt.z };
  };

  return {
    root,
    update(simTime, poses, dtSec = 0.016, paused = false) {
      for (const z of zonePool) z.mesh.visible = false;
      for (const sb of soakBeaconPool) sb.mesh.visible = false;
      for (const f of fissurePool) f.mesh.visible = false;
      for (const c of conePool) c.mesh.visible = false;
      for (const gr of groundRayPool) gr.g.visible = false;
      for (const b of beamPool) b.g.visible = false;
      for (const o of orbPool) o.g.visible = false;
      for (const c of crystalProps) c.visible = false;
      for (const m of matrixProps) m.g.visible = false;
      for (const d of domeProps) d.mesh.visible = false;
      for (const r of riftProps) r.g.visible = false;
      for (const w of wraithProps) w.g.visible = false;
      for (const cr of creaturePool) if (cr) cr.g.visible = false;
      for (const e of echoProps) e.visible = false;
      for (const p of portalProps) p.g.visible = false;
      for (const c of crescentProps) c.g.visible = false;
      hammerProp.visible = false;

      const slotIdx = Math.floor(simTime / 20000);
      const slotMeta = D.demoMeta?.slots?.[slotIdx];
      if (!slotMeta) return;

      const tSec = vfxTime.value;
      let zi = 0, sbi = 0, fi = 0, ci = 0, gri = 0, bi = 0, oi = 0;

      // A) 地面区域 & 熔岩地裂（精准映射暴雪 11 类法阵语义，分摊圈额外升起 3D 垂直光幕）
      for (const item of slotMeta.demoZones || []) {
        if (simTime < item.a || simTime > item.b) continue;
        const frac = clamp((simTime - item.a) / Math.max(1, item.b - item.a), 0, 1);
        const rad = item.rEnd != null ? item.r + (item.rEnd - item.r) * frac : item.r;
        const px = item.uid != null && poses?.[item.uid] ? poses[item.uid].x : item.x;
        const pz = item.uid != null && poses?.[item.uid] ? poses[item.uid].z : item.z;
        if (item.kind === 'fissure' && fi < fissurePool.length) {
          const f = fissurePool[fi++];
          f.mesh.visible = true;
          f.mesh.position.set(px, 0.11, pz);
          f.mesh.scale.setScalar(rad);
          continue;
        }
        if (zi >= zonePool.length) continue;
        const z = zonePool[zi++];
        z.mesh.visible = true;
        z.mesh.position.set(px, 0.14 + zi * 0.002, pz);
        z.mesh.scale.setScalar(rad);
        const col = item.color ?? ZONE_COLORS[item.kind] ?? 0x4df5a8;
        z.mat.uniforms.tint.value.setHex(col);
        const zoneType = item.kind === 'soak' || item.kind === 'holy' ? 5.0
          : (item.kind === 'void' || item.kind === 'eclipse') ? 10.0
          : (item.kind === 'vortex' || item.kind === 'pull') ? 6.0
          : (item.kind === 'rune' || item.kind === 'seal') ? 8.0
          : (item.kind === 'cosmic' || item.kind === 'galaxy') ? 9.0
          : 0.0;
        z.mat.uniforms.type.value = zoneType;
        z.mat.uniforms.prog.value = item.fill === false ? 0.0 : frac;
        z.mat.uniforms.alpha.value = item.alpha ?? 0.92;
        if ((item.kind === 'soak' || item.kind === 'holy') && sbi < soakBeaconPool.length) {
          const sb = soakBeaconPool[sbi++];
          sb.mesh.visible = true;
          sb.mesh.position.set(px, 0.12, pz);
          sb.mesh.scale.set(rad * 0.92, clamp(rad * 1.15, 4.5, 11.5), rad * 0.92);
          sb.mat.uniforms.uColor.value.setHex(col);
          sb.mat.uniforms.uAlpha.value = 0.42 + 0.16 * Math.sin(tSec * 3.5 + sbi);
        }
      }

      // B) 扩散/内收冲击波环
      for (const item of slotMeta.demoWaves || []) {
        if (simTime < item.a || simTime > item.b || zi >= zonePool.length) continue;
        const frac = clamp((simTime - item.a) / Math.max(1, item.b - item.a), 0, 1);
        const rad = Math.max(0.8, item.r0 + (item.r1 - item.r0) * frac);
        const z = zonePool[zi++];
        z.mesh.visible = true;
        z.mesh.position.set(item.x || 0, 0.22, item.z || 0);
        z.mesh.scale.setScalar(rad);
        z.mat.uniforms.tint.value.setHex(item.color ?? 0x38bdf8);
        z.mat.uniforms.type.value = 2.0;
        z.mat.uniforms.prog.value = frac;
        z.mat.uniforms.alpha.value = 0.92 * (1 - 0.25 * Math.pow(frac, 3));
      }

      // C) 裂纹喷发扇形 / 头前劈砍
      for (const item of slotMeta.demoCones || []) {
        if (simTime < item.a || simTime > item.end || ci >= conePool.length) continue;
        const c = conePool[ci++];
        const isHit = simTime >= item.impact;
        const prog = isHit ? 1.0 : clamp((simTime - item.a) / Math.max(1, item.impact - item.a), 0, 1);
        const fade = isHit ? clamp(1 - (simTime - item.impact) / Math.max(1, item.end - item.impact), 0.15, 1) : 0.88;
        c.mesh.visible = true;
        c.mesh.position.set(item.x, 0.16, item.z);
        c.mesh.rotation.set(0, Math.atan2(item.dirX, item.dirZ) - Math.PI, 0);
        c.mesh.scale.setScalar(item.length || 32);
        c.mat.uniforms.tint.value.setHex(item.color ?? (isHit ? 0xff4252 : 0xff9444));
        c.mat.uniforms.halfArc.value = item.arc ?? 0.65;
        c.mat.uniforms.prog.value = prog;
        c.mat.uniforms.alpha.value = fade;
      }

      // D) 贴地虚空裂隙射线 + 空中波动丝带激光 / 单位连线
      const placeGroundRay = (x0, z0, x1, z1, width, colorHex, isWarn) => {
        if (gri >= groundRayPool.length) return;
        const dx = x1 - x0, dz = z1 - z0;
        const len = Math.hypot(dx, dz);
        if (len < 0.25) return;
        const gr = groundRayPool[gri++];
        gr.g.visible = true;
        gr.g.position.set(x0, 0, z0);
        gr.g.rotation.set(0, Math.atan2(dx, dz), 0);
        const w = clamp(width * 3.1, 1.35, 5.2);
        gr.decal.scale.set(w, 1, len);
        gr.rayMat.uniforms.uColor.value.setHex(colorHex);
        gr.rayMat.uniforms.uLen.value = len;
        gr.rayMat.uniforms.uWarn.value = isWarn ? 1.0 : 0.0;
        const mistH = isWarn ? 0.0 : clamp(width * 2.2, 1.15, 2.6);
        gr.mistA.visible = gr.mistB.visible = !isWarn;
        if (!isWarn) {
          gr.mistA.scale.set(1, mistH, len);
          gr.mistB.scale.set(1, mistH * 0.85, len);
          gr.mistMat.uniforms.uColor.value.setHex(colorHex);
          gr.mistMat.uniforms.uLen.value = len;
        }
        gr.startGlow.position.set(0, 0.35, 0.4);
        gr.endGlow.position.set(0, 0.35, Math.max(0.4, len - 0.4));
        const gs = clamp(width * 2.4, 1.4, 3.8);
        gr.startGlow.scale.setScalar(gs);
        gr.endGlow.scale.setScalar(gs);
        gr.startGlow.material.color.setHex(colorHex);
        gr.endGlow.material.color.setHex(colorHex);
        gr.startGlow.material.opacity = isWarn ? 0.22 : 0.45;
        gr.endGlow.material.opacity = isWarn ? 0.22 : 0.45;
      };

      const placeBeam = (x0, z0, x1, z1, width, colorHex, yH, isWarn) => {
        if (bi >= beamPool.length) return;
        const dx = x1 - x0, dz = z1 - z0;
        const len = Math.hypot(dx, dz);
        if (len < 0.2) return;
        const b = beamPool[bi++];
        b.g.visible = true;
        b.g.position.set(x0, yH, z0);
        b.g.rotation.set(0, Math.atan2(dx, dz), 0);
        const w = clamp(width * (isWarn ? 1.05 : 1.75), 0.38, 2.8);
        b.ribH.scale.set(w, 1, len);
        b.ribV.scale.set(w, 1, len);
        b.ribbonMat.uniforms.uColor.value.setHex(colorHex);
        b.ribbonMat.uniforms.uLen.value = len;
        b.ribbonMat.uniforms.uMode.value = isWarn ? 1.0 : 0.0;
        b.startGlow.position.set(0, 0, 0.15);
        b.startGlow.scale.setScalar(clamp(width * (isWarn ? 1.5 : 2.6), 0.9, 3.4));
        b.startGlow.material.color.setHex(colorHex);
        b.startGlow.material.opacity = isWarn ? 0.32 : 0.56;
        b.glow.position.set(0, 0, len);
        b.glow.scale.setScalar(clamp(width * (isWarn ? 1.8 : 3.2), 1.0, 4.2));
        b.glow.material.color.setHex(colorHex);
        b.glow.material.opacity = isWarn ? 0.35 : 0.62;
      };

      for (const item of slotMeta.demoBeams || []) {
        if (simTime < item.a || simTime > item.fireEnd) continue;
        const isFire = simTime >= item.fireStart;
        const isLocked = item.lockAt != null && simTime >= item.lockAt;
        let x1 = item.x1 ?? 0, z1 = item.z1 ?? 0;
        if (item.targetUid != null && (!isLocked || !isFire)) {
          const tp = poses?.[item.targetUid];
          if (tp && !tp.stale) { x1 = tp.x; z1 = tp.z; }
        }
        const col = isFire ? (item.color ?? 0xc084fc) : (isLocked ? 0xfbbf24 : (item.warnColor ?? 0x60d5ff));
        placeGroundRay(item.x0, item.z0, x1, z1, item.width ?? 0.62, col, !isFire);
        placeBeam(item.x0, item.z0, x1, z1, item.width ?? 0.62, col, item.y ?? 1.85, !isFire);
      }

      for (const ln of slotMeta.demoLines || []) {
        if (simTime < ln.a || simTime > ln.b) continue;
        const p0 = resolveEndpoint(ln.p0, poses);
        const p1 = resolveEndpoint(ln.p1, poses);
        if (!p0 || !p1) continue;
        const isUnitTether = ln.p0?.uid != null || ln.p1?.uid != null;
        const col = ln.color ?? 0x60d5ff;
        if (isUnitTether) {
          placeBeam(p0.x, p0.z, p1.x, p1.z, ln.width ?? 0.32, col, ln.y ?? 1.35, true);
        } else {
          // 静态地面裂隙带/地面射线：紧贴雕刻石板渲染锯齿暗墨虚空裂隙与升腾气帘，绝不浮空成塑料管
          placeGroundRay(p0.x, p0.z, p1.x, p1.z, ln.width ?? 0.48, col, false);
        }
      }

      // E) 飞行投射物
      for (const item of slotMeta.demoOrbs || []) {
        if (simTime < item.a || simTime > item.b || oi >= orbPool.length) continue;
        const frac = clamp((simTime - item.a) / Math.max(1, item.b - item.a), 0, 1);
        const o = orbPool[oi++];
        o.g.visible = true;
        const px = item.x0 + (item.x1 - item.x0) * frac;
        const pz = item.z0 + (item.z1 - item.z0) * frac;
        const py = (item.y0 ?? 1.8) + ((item.y1 ?? 1.8) - (item.y0 ?? 1.8)) * frac + (item.arcH ? Math.sin(frac * Math.PI) * item.arcH : 0);
        o.g.position.set(px, py, pz);
        o.g.scale.setScalar(item.r ?? 1.0);
        o.crystal.visible = item.style === 'crystal';
        o.crystalSplit.visible = item.style === 'crystal_split';
        o.meteor.visible = item.style === 'meteor';
        o.orbWrap.visible = !o.crystal.visible && !o.crystalSplit.visible && !o.meteor.visible;
        if (o.crystal.visible) o.crystal.rotation.y = tSec * 3.0;
        if (o.crystalSplit.visible) o.crystalSplit.rotation.y = -tSec * 3.2;
        if (o.orbWrap.visible) {
          o.sphereMat.uniforms.uColor.value.setHex(item.color ?? 0xa855f7);
          o.sphereHalo.material.color.setHex(item.color ?? 0xc084fc);
        }
      }

      // F) 立体场景道具
      let piCrys = 0, piSplit = 7, piMat = 0, piDome = 0, piRift = 0, piWraith = 0, piEcho = 0, piPortal = 0, piCresc = 0;
      for (const item of slotMeta.demoProps || []) {
        if (simTime < item.a || simTime > item.b) continue;
        if (item.shatteredAt != null && simTime >= item.shatteredAt) continue;
        const frac = clamp((simTime - item.a) / Math.max(1, item.b - item.a), 0, 1);
        const px = item.xEnd != null ? item.x + (item.xEnd - item.x) * frac : item.x;
        const pz = item.zEnd != null ? item.z + (item.zEnd - item.z) * frac : item.z;
        const rad = item.rEnd != null ? item.r + (item.rEnd - item.r) * frac : (item.r ?? 1.4);

        if (item.kind === 'crystal' && piCrys < 7) {
          const c = crystalProps[piCrys++];
          c.visible = true;
          const cracked = item.crackedAt != null && simTime >= item.crackedAt;
          c.position.set(px, cracked ? 0.35 + 0.15 * Math.sin(tSec * 12) : 0.2, pz);
          c.scale.setScalar(rad * (cracked ? 1.15 : 1.0));
          c.rotation.y = tSec * (cracked ? 2.6 : 0.5);
        } else if (item.kind === 'crystal_split' && piSplit < crystalProps.length) {
          const c = crystalProps[piSplit++];
          c.visible = true;
          c.position.set(px, 0.25, pz);
          c.scale.setScalar(rad);
          c.rotation.y = -tSec * 1.4;
        } else if (item.kind === 'matrix' && piMat < matrixProps.length) {
          const m = matrixProps[piMat++];
          m.g.visible = true;
          m.g.position.set(px, 0, pz);
          const disarmed = item.crackedAt != null && simTime >= item.crackedAt;
          m.g.scale.setScalar(disarmed ? 0.45 : rad * 0.72);
          m.py.rotation.y = tSec * 1.8;
          m.ring.rotation.z = -tSec * 1.4;
          m.halo.material.color.setHex(disarmed ? 0x34d399 : (item.color ?? 0x38bdf8));
        } else if (item.kind === 'dome' && piDome < domeProps.length) {
          const d = domeProps[piDome++];
          d.mesh.visible = true;
          d.mesh.position.set(px, item.y ?? 0.06, pz);
          d.mesh.scale.setScalar(rad);
          d.mat.uniforms.uColor.value.setHex(item.color ?? 0x62d9ff);
        } else if ((item.kind === 'rift' || item.kind === 'blackhole') && piRift < riftProps.length) {
          const r = riftProps[piRift++];
          r.g.visible = true;
          r.g.position.set(px, 0.16, pz);
          r.g.scale.setScalar(rad);
          r.rim.material.color.setHex(item.color ?? (item.kind === 'blackhole' ? 0xff4d8d : 0xb45eff));
          r.halo.material.color.setHex(item.color ?? 0x9b4dff);
          r.g.rotation.y = tSec * 1.6;
        } else if (item.kind === 'echo' && piEcho < echoProps.length) {
          const e = echoProps[piEcho++];
          e.visible = true;
          e.position.set(px, 0.08 * Math.sin(tSec * 2.6 + piEcho), pz);
          e.rotation.y = item.yaw ?? Math.atan2(-px, -pz);
          e.userData?.mixer?.update(paused ? dtSec * 0.25 : dtSec);
        } else if ((item.kind === 'wraith' || item.kind === 'star' || item.kind === 'add') && piWraith < wraithProps.length) {
          const col = item.color ?? (item.kind === 'star' ? 0xffd566 : 0xa855f7);
          const isMovingProp = item.xEnd != null && Math.hypot(item.xEnd - item.x, (item.zEnd ?? item.z) - item.z) > 0.3;
          const addSpec = (item.kind !== 'star' && typeof getAddGltf === 'function') ? getAddGltf(item.modelKey, rad) : null;
          if (addSpec?.gltf) {
            const slotNum = piWraith++;
            const cr = getCreatureSlot(slotNum, addSpec.gltf, addSpec.h || rad * 2.2, col);
            cr.g.visible = true;
            const hover = 0.08 * Math.sin(tSec * 2.4 + slotNum * 1.3);
            cr.g.position.set(px, (item.y ?? 0) + (isMovingProp ? 0 : hover), pz);
            cr.ring.material.color.setHex(col);
            cr.ring.scale.setScalar(clamp(rad * 0.72, 0.75, 1.8));
            if (isMovingProp) {
              cr.g.rotation.y = Math.atan2(item.xEnd - item.x, (item.zEnd ?? item.z) - item.z);
              cr.play(paused ? 'Stand' : 'Run');
            } else {
              let faceYaw = item.yaw ?? Math.atan2(-px, -pz);
              if (item.yaw == null && poses?.length > 1) {
                let bestD = Infinity;
                for (let pid = 1; pid < poses.length; pid++) {
                  const pp = poses[pid];
                  if (!pp || pp.stale || pp.hp <= 0) continue;
                  const pd = Math.hypot(pp.x - px, pp.z - pz);
                  if (pd > 0.3 && pd < bestD) { bestD = pd; faceYaw = Math.atan2(pp.x - px, pp.z - pz); }
                }
              }
              cr.g.rotation.y = faceYaw;
              // 驻场小怪保持持续攻击/蓄力动作与微幅呼吸，杜绝站桩僵直
              const combatAnim = cr.actions?.Attack ? 'Attack' : (cr.actions?.CastReady ? 'CastReady' : 'Stand');
              cr.play(paused ? 'Stand' : combatAnim);
              const breath = 1 + 0.018 * Math.sin(tSec * 2.8 + slotNum * 1.1);
              cr.model.scale.set(cr.baseScale, cr.baseScale * breath, cr.baseScale);
            }
            cr.mixer.update(paused ? dtSec * 0.25 : dtSec);
          } else {
            const w = wraithProps[piWraith++];
            w.g.visible = true;
            w.g.position.set(px, item.y ?? 0, pz);
            w.g.scale.setScalar(rad * 0.65);
            w.body.material.emissive.setHex(col);
            w.ring.material.color.setHex(col);
            w.halo.material.color.setHex(col);
            if (w.orbitMat) w.orbitMat.color.setHex(col);
            if (w.orbitA) {
              w.orbitA.rotation.z = tSec * 1.4 + piWraith;
              w.orbitB.rotation.z = -tSec * 1.8 - piWraith;
            }
            if (item.kind === 'star') {
              w.body.rotation.y = tSec * 1.2;
              w.body.position.y = 2.4 + 0.22 * Math.sin(tSec * 2.8 + piWraith);
              if (w.orbitA) { w.orbitA.position.y = w.body.position.y; w.orbitB.position.y = w.body.position.y; }
            } else {
              w.body.rotation.y = isMovingProp ? Math.atan2(item.xEnd - item.x, (item.zEnd ?? item.z) - item.z) : 0;
              w.body.position.y = 2.1 + 0.14 * Math.sin(tSec * 2.4 + piWraith);
              if (w.orbitA) { w.orbitA.position.y = w.body.position.y; w.orbitB.position.y = w.body.position.y; }
            }
          }
        } else if (item.kind === 'portal' && piPortal < portalProps.length) {
          const p = portalProps[piPortal++];
          p.g.visible = true;
          p.g.position.set(px, 3.2, pz);
          p.g.rotation.y = Math.atan2(-px, -pz);
          p.ring.rotation.z = tSec * 2.2;
          p.g.scale.setScalar(rad * 0.55);
        } else if (item.kind === 'crescent' && piCresc < crescentProps.length) {
          const c = crescentProps[piCresc++];
          c.g.visible = true;
          c.g.position.set(px, 0.25, pz);
          c.g.scale.setScalar(rad);
          c.g.rotation.y = item.yaw ?? 0;
        } else if (item.kind === 'hammer') {
          hammerProp.visible = true;
          const y0 = item.y ?? 24;
          const dropY = y0 + (3.5 - y0) * Math.pow(frac, 1.8);
          hammerProp.position.set(px, dropY, pz);
          hammerProp.rotation.y = tSec * 0.8;
          hammerProp.scale.setScalar(rad * 0.85);
        }
      }
    },
  };
}

// 推演模式（2909 萨拉塔斯 / 2910-233 史诗诺克提纳克斯 / 史诗补全推演章）专属 3D 场景道具演出。
function createSimEncounterProps(D, glowTex, vfxTime) {
  const root = new THREE.Group();
  if (!D?.sim) return { root, update() {} };

  const stoneGrain = createStoneMicroGrainTexture();
  const makeConduit = (x, z, colorHex) => {
    const g = new THREE.Group();
    g.position.set(x, 0, z);
    const col = new THREE.Color(colorHex);
    const pillar = new THREE.Mesh(
      new THREE.CylinderGeometry(0.55, 0.95, 4.6, 8),
      new THREE.MeshStandardMaterial({
        color: 0x201a2e, metalness: 0.72, roughness: 0.34, envMapIntensity: 1.32,
        bumpMap: stoneGrain, bumpScale: 0.08, emissive: col, emissiveIntensity: 0.24,
      })
    );
    pillar.castShadow = true;
    pillar.receiveShadow = true;
    pillar.position.y = 2.3;
    const collar = new THREE.Mesh(
      new THREE.TorusGeometry(0.88, 0.12, 8, 24).rotateX(Math.PI / 2),
      new THREE.MeshStandardMaterial({ color: 0xdcb464, metalness: 0.88, roughness: 0.22, envMapIntensity: 1.4 })
    );
    collar.position.y = 4.4;
    const crown = new THREE.Mesh(
      new THREE.OctahedronGeometry(1.05, 0),
      createCrystalVeinMaterial(colorHex, vfxTime, { emissiveBoost: 1.25 })
    );
    crown.position.y = 5.5;
    const baseRing = new THREE.Mesh(
      new THREE.PlaneGeometry(4.8, 4.8).rotateX(-Math.PI / 2),
      createWowZoneDecalMaterial(vfxTime, colorHex, 8.0)
    );
    baseRing.position.y = 0.14;
    baseRing.renderOrder = 3;
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: col, transparent: true, opacity: 0.48, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    glow.position.y = 5.5;
    glow.scale.set(4.6, 4.6, 1);
    g.add(pillar, collar, crown, baseRing, glow);
    g.visible = false;
    root.add(g);
    return { g, crown, baseRing };
  };

  const makeDome = (x, z, radius, colorHex) => {
    const mat = createWowShieldMaterial(vfxTime);
    mat.uniforms.uColor.value.setHex(colorHex);
    const mesh = new THREE.Mesh(new THREE.SphereGeometry(radius, 32, 18, 0, Math.PI * 2, 0, Math.PI * 0.5), mat);
    mesh.position.set(x, 0.05, z);
    mesh.renderOrder = 5;
    mesh.visible = false;
    root.add(mesh);
    return mesh;
  };

  const makeRift = (x, z, radius, colorHex) => {
    const g = new THREE.Group();
    g.position.set(x, 0.14, z);
    const col = new THREE.Color(colorHex);
    const outer = new THREE.Mesh(
      new THREE.PlaneGeometry(radius * 2.25, radius * 2.25).rotateX(-Math.PI / 2),
      createWowZoneDecalMaterial(vfxTime, colorHex, 9.0)
    );
    outer.renderOrder = 4;
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: col, transparent: true, opacity: 0.46, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    halo.position.y = 1.1;
    halo.scale.set(radius * 2.0, radius * 2.0, 1);
    g.add(outer, halo);
    g.visible = false;
    root.add(g);
    return { g, outer };
  };

  // 1) 2909 至暗之眸 + 传送门漩涡（竖裂虚空瞳孔着色器 + 流动符文双环）
  const eyeGroup = new THREE.Group();
  eyeGroup.position.set(0, 4.2, -12);
  const eyeCore = new THREE.Mesh(
    new THREE.SphereGeometry(1.75, 28, 20),
    createEyeOfMidnightMaterial(vfxTime)
  );
  const eyeRingA = new THREE.Mesh(
    new THREE.TorusGeometry(2.7, 0.14, 10, 36),
    createRunicAuraRingMaterial(0xc58cff, vfxTime, 0.90)
  );
  const eyeRingB = new THREE.Mesh(
    new THREE.TorusGeometry(3.4, 0.11, 10, 36),
    createRunicAuraRingMaterial(0xff62a8, vfxTime, 0.84)
  );
  const eyeGlow = new THREE.Sprite(new THREE.SpriteMaterial({
    map: glowTex, color: 0xb16bff, transparent: true, opacity: 0.56, blending: THREE.AdditiveBlending, depthWrite: false,
  }));
  eyeGlow.scale.set(8.2, 8.2, 1);
  eyeGroup.add(eyeCore, eyeRingA, eyeRingB, eyeGlow);
  eyeGroup.visible = false;
  root.add(eyeGroup);

  // 2) 虚空导能器 / 视界之门方尖碑
  const conduitC = makeConduit(-10, 9, 0x62d9ff);
  const conduitA = makeConduit(9, 6, 0xb76bff);
  const conduitFar = makeConduit(23, 5, 0xc36eff);

  // 3) 圣光新月护盾穹顶 & 解救圣光之柱（羽化垂直圣光幕，告别硬边塑料黄柱）
  const radiantDome = makeDome(-10, 9, 7.0, 0xffe494);
  const lightPillars = new THREE.Group();
  const pillarGeo = new THREE.CylinderGeometry(1.0, 1.3, 1.0, 24, 1, true);
  pillarGeo.translate(0, 0.5, 0);
  const pillarMat = createSoakBeaconMaterial(vfxTime);
  pillarMat.uniforms.uColor.value.setHex(0xffe084);
  pillarMat.uniforms.uAlpha.value = 0.65;
  for (const [px, pz] of [[7, 3], [9, 6]]) {
    const beam = new THREE.Mesh(pillarGeo, pillarMat);
    beam.position.set(px, 0.12, pz);
    beam.scale.set(1.15, 14, 1.15);
    lightPillars.add(beam);
  }
  lightPillars.visible = false;
  root.add(lightPillars);

  // 4) 永恒细丝奇点黑洞（光子环菲涅尔黑洞核 + 对数螺线虚空吸积盘）
  const singularity = new THREE.Group();
  singularity.position.set(19, 2.2, 5);
  const bhCore = new THREE.Mesh(
    new THREE.SphereGeometry(2.1, 28, 20),
    new THREE.ShaderMaterial({
      vertexShader: `
        varying vec3 vN, vV;
        void main() {
          vec4 mv = modelViewMatrix * vec4(position, 1.0);
          vN = normalize(normalMatrix * normal);
          vV = normalize(-mv.xyz);
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `
        varying vec3 vN, vV;
        void main() {
          float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
          float photon = pow(1.0 - ndv, 3.6);
          vec3 col = vec3(0.008, 0.003, 0.018) + vec3(0.82, 0.42, 1.0) * photon * 1.45;
          gl_FragColor = vec4(col, 1.0);
          #include <colorspace_fragment>
        }`,
    })
  );
  const bhDisk = new THREE.Mesh(
    new THREE.PlaneGeometry(9.6, 9.6).rotateX(Math.PI * 0.42),
    createVoidPortalShaderMaterial(0xb05cff, vfxTime)
  );
  const bhHalo = new THREE.Sprite(new THREE.SpriteMaterial({
    map: glowTex, color: 0x9945ff, transparent: true, opacity: 0.52, blending: THREE.AdditiveBlending, depthWrite: false,
  }));
  bhHalo.scale.set(10.2, 10.2, 1);
  singularity.add(bhCore, bhDisk, bhHalo);
  singularity.visible = false;
  root.add(singularity);

  // 5) 天启 / 末日天降陨石
  const twilightMeteor = createSculptedMeteor(glowTex, vfxTime);
  twilightMeteor.scale.setScalar(1.35);
  twilightMeteor.visible = false;
  root.add(twilightMeteor);

  // 6) 吞噬世界之魂虚空风暴（流动符文能量双环）
  const worldsoulVortex = new THREE.Group();
  const wsRingA = new THREE.Mesh(
    new THREE.TorusGeometry(5.5, 0.24, 12, 42).rotateX(Math.PI / 2),
    createRunicAuraRingMaterial(0xb95cff, vfxTime, 0.88)
  );
  const wsRingB = new THREE.Mesh(
    new THREE.TorusGeometry(8.2, 0.16, 12, 48).rotateX(Math.PI / 2),
    createRunicAuraRingMaterial(0xff5a84, vfxTime, 0.82)
  );
  worldsoulVortex.add(wsRingA, wsRingB);
  worldsoulVortex.visible = false;
  root.add(worldsoulVortex);

  // 7) 2910-233 5 根结晶柱 & 活体水晶
  const crystalRing = [];
  if (D.key === 2910) {
    for (let j = 0; j < 5; j++) {
      const c = createSculptedCrystal(false, glowTex, vfxTime);
      c.scale.setScalar(1.35);
      c.visible = false;
      root.add(c);
      crystalRing.push(c);
    }
  }
  const livingCrystal = D.key === 2910 ? createSculptedCrystal(true, glowTex, vfxTime) : null;
  if (livingCrystal) {
    livingCrystal.position.set(15, 0, -3);
    livingCrystal.scale.setScalar(1.9);
    livingCrystal.visible = false;
    root.add(livingCrystal);
  }

  // 8) 史诗补全推演：泰坦护盾穹顶 / 虚空裂隙 / 反应堆护盾 / 主机核心 / 眩光棱镜
  const titanDome = D.key === 2905 ? makeDome(-10, 9, 7.0, 0x61e8ff) : null;
  const riftCenter = D.key === 2906 ? makeRift(0, 5, 4.6, 0xa855ff) : null;
  const riftPairA = D.key === 2906 ? makeRift(9, 6, 3.4, 0xc365ff) : null;
  const riftPairB = D.key === 2906 ? makeRift(-10, 6, 3.4, 0xc365ff) : null;
  const bossShield = D.key === 2908 ? makeDome(0, -12, 6.2, 0x80d8ff) : null;
  const titanCore = D.key === 2908 ? makeConduit(9, 6, 0xffd166) : null;
  const solarPrism = D.key === 2904 ? makeConduit(0, -4, 0xffae42) : null;

  return {
    root,
    update(choreo, elapsedSec, bossPos) {
      eyeGroup.visible = false;
      conduitC.g.visible = false;
      conduitA.g.visible = false;
      conduitFar.g.visible = false;
      radiantDome.visible = false;
      lightPillars.visible = false;
      singularity.visible = false;
      twilightMeteor.visible = false;
      worldsoulVortex.visible = false;
      for (const c of crystalRing) c.visible = false;
      if (livingCrystal) livingCrystal.visible = false;
      if (titanDome) titanDome.visible = false;
      if (riftCenter) riftCenter.g.visible = false;
      if (riftPairA) riftPairA.g.visible = false;
      if (riftPairB) riftPairB.g.visible = false;
      if (bossShield) bossShield.visible = false;
      if (titanCore) titanCore.g.visible = false;
      if (solarPrism) solarPrism.g.visible = false;

      if (!choreo?.active) return;
      const f = choreo.frac;
      const has = name => choreo.props.includes(name);
      const bx = bossPos?.x ?? 0;
      const bz = bossPos?.z ?? -12;

      if (has('abyssalEye')) {
        eyeGroup.visible = true;
        const isPortal = has('voidPortal');
        const pulse = isPortal ? 1.25 + 0.16 * Math.sin(elapsedSec * 6) : 1.0 + 0.08 * Math.sin(elapsedSec * 4);
        eyeGroup.scale.setScalar(pulse);
        eyeRingA.rotation.set(elapsedSec * 1.4, elapsedSec * 2.1, 0);
        eyeRingB.rotation.set(-elapsedSec * 1.8, 0, elapsedSec * 1.5);
      }
      if (has('conduitC')) {
        conduitC.g.visible = true;
        conduitC.crown.rotation.y = elapsedSec * 2.0;
        conduitC.crown.position.y = 5.4 + 0.25 * Math.sin(elapsedSec * 3.2);
      }
      if (has('conduitA')) {
        conduitA.g.visible = true;
        conduitA.crown.rotation.y = -elapsedSec * 2.2;
        conduitA.crown.position.y = 5.4 + 0.25 * Math.cos(elapsedSec * 3.0);
      }
      if (has('conduitFar') && f >= 0.68) {
        conduitFar.g.visible = true;
        const grow = clamp((f - 0.68) / 0.18, 0.1, 1);
        conduitFar.g.scale.setScalar(grow);
        conduitFar.crown.rotation.y = elapsedSec * 2.5;
      }
      if (has('radiantDome')) {
        radiantDome.visible = true;
        const grow = clamp((f - 0.12) * 3.5, 0.2, 1);
        radiantDome.scale.setScalar(grow);
      }
      if (has('lightPillars') && f >= 0.42) {
        lightPillars.visible = true;
        lightPillars.scale.set(1, clamp((f - 0.42) * 4, 0.1, 1), 1);
      }
      if (has('singularity')) {
        singularity.visible = true;
        bhDisk.rotation.y = elapsedSec * 1.4;
        singularity.scale.setScalar(0.95 + 0.12 * Math.sin(elapsedSec * 4.5));
      }
      if (has('twilightMeteor') && f < 0.82) {
        twilightMeteor.visible = true;
        const tFall = clamp(f / 0.78, 0, 1);
        const h = 1.0 + 16.5 * (1 - tFall * tFall * tFall);
        twilightMeteor.position.set(9, h, 6);
        twilightMeteor.rotation.y = elapsedSec * 3.5;
      }
      if (has('worldsoulVortex')) {
        worldsoulVortex.visible = true;
        worldsoulVortex.position.set(bx, 1.4, bz);
        const burst = f < 0.56 ? 0.55 + (f / 0.56) * 0.85 : 1.4 + ((f - 0.56) / 0.44) * 2.4;
        worldsoulVortex.scale.setScalar(burst);
        wsRingA.rotation.z = elapsedSec * 2.4;
        wsRingB.rotation.z = -elapsedSec * 1.9;
      }
      if (has('crystalRing') && crystalRing.length) {
        const isShatter = choreo.skill === '共鸣尖啸';
        for (let j = 0; j < crystalRing.length; j++) {
          const ang = (j - 2) * 0.62;
          const cx = bx + 17 * Math.sin(ang);
          const cz = bz + 17 * Math.cos(ang);
          const c = crystalRing[j];
          const shatterAt = 0.25 + j * 0.1;
          if (isShatter && f >= shatterAt + 0.16) {
            c.visible = false;
            continue;
          }
          c.visible = true;
          const dropY = !isShatter ? Math.max(0, (1 - clamp(f * 3.2 - j * 0.15, 0, 1)) * 11) : 0;
          const scaleS = isShatter && f >= shatterAt ? 1.35 * (1 + (f - shatterAt) * 3.5) : 1.35;
          c.position.set(cx, dropY, cz);
          c.scale.setScalar(scaleS);
          c.rotation.y = elapsedSec * 0.7 + j;
        }
      }
      if (has('livingCrystal') && livingCrystal) {
        livingCrystal.visible = f < 0.68;
        const hitPulse = f >= 0.52 ? 1.9 + 0.35 * Math.sin(elapsedSec * 24) : 1.9;
        livingCrystal.scale.setScalar(hitPulse);
        livingCrystal.rotation.y = elapsedSec * 1.1;
      }
      if (has('titanDome') && titanDome) {
        titanDome.visible = true;
        titanDome.scale.setScalar(clamp((f - 0.1) * 3.2, 0.25, 1));
      }
      if (has('voidRiftCenter') && riftCenter) {
        riftCenter.g.visible = true;
        riftCenter.outer.rotation.y = elapsedSec * 1.2;
      }
      if (has('voidRiftPair') && riftPairA && riftPairB) {
        riftPairA.g.visible = true;
        riftPairB.g.visible = true;
        riftPairA.outer.rotation.y = elapsedSec * 1.2;
        riftPairB.outer.rotation.y = -elapsedSec * 1.2;
      }
      if (has('bossShield') && bossShield) {
        bossShield.visible = f < 0.85;
        bossShield.position.set(bx, 0.1, bz);
        bossShield.scale.setScalar(clamp(1.05 - f * 0.35, 0.35, 1.05));
      }
      if (has('titanCore') && titanCore) {
        titanCore.g.visible = true;
        titanCore.crown.rotation.y = elapsedSec * 2.4;
        titanCore.crown.position.y = 5.4 + 0.28 * Math.sin(elapsedSec * 3.6);
      }
      if (has('solarPrism') && solarPrism) {
        solarPrism.g.visible = true;
        solarPrism.crown.rotation.y = elapsedSec * 3.0;
        solarPrism.crown.position.y = 5.4 + 0.3 * Math.sin(elapsedSec * 4.0);
      }
    },
  };
}

// 扫描并美化 stage.js mechanics() 创建的所有光束、弹道球、目标微标、护盾、2902 裂隙/晶体/陨石、2909 战锤、2910 虚空残影与练习危险通道。
function dressMechanicsVfx(scene, vfxTime, guideBars = [], glowTex = null, bossKey = 0, ghostGltf = null) {
  const beamGeo = new THREE.CylinderGeometry(0.42, 0.42, 1, 14, 1, true);
  beamGeo.rotateX(Math.PI / 2);
  const orbGeo = new THREE.SphereGeometry(0.74, 20, 14);
  // stage.js 对 tip 施加 rotation.set(pi/2, yaw, 0)，因此保留 XY 平面即可在旋转后完美平贴地面
  const reticleGeo = new THREE.PlaneGeometry(1.75, 1.75);
  const laneGeo = new THREE.PlaneGeometry(1, 1).rotateX(-Math.PI / 2);
  const fissureGeo = new THREE.PlaneGeometry(8.4, 8.4).rotateX(-Math.PI / 2);
  const fissureMat = createWowFissureMaterial(vfxTime);

  const items = [];
  const shieldItems = [];
  const laneItems = [];
  const swappedGroups = []; // { host, origChildren, wowNode }
  const createdMats = [fissureMat];

  for (const m of guideBars) {
    if (!m?.isMesh) continue;
    const wowMat = bindSharedColor(createWowLaneMaterial(vfxTime), m.material);
    createdMats.push(wowMat);
    laneItems.push({ mesh: m, origGeo: m.geometry, origMat: m.material, wowMat });
  }

  for (const ch of scene.children) {
    // 1. 通用 90 组 [bar(BoxGeometry), orb(OctahedronGeometry), tip(ConeGeometry)]
    if (ch.isGroup && ch.children.length === 3) {
      const [bar, orb, tip] = ch.children;
      if (bar?.geometry?.type === 'BoxGeometry' &&
          orb?.geometry?.type === 'OctahedronGeometry' &&
          tip?.geometry?.type === 'ConeGeometry') {
        const origMat = bar.material;
        const beamMat = bindSharedColor(createWowBeamMaterial(vfxTime), origMat);
        const orbMat = bindSharedColor(createWowOrbMaterial(vfxTime), origMat);
        const retMat = bindSharedColor(createWowReticleMaterial(vfxTime), origMat);
        createdMats.push(beamMat, orbMat, retMat);
        items.push({
          root: ch,
          origMat,
          beamMat,
          orbMesh: orb,
          parts: [
            { mesh: bar, origGeo: bar.geometry, origMat: bar.material, wowGeo: beamGeo, wowMat: beamMat },
            { mesh: orb, origGeo: orb.geometry, origMat: orb.material, wowGeo: orbGeo, wowMat: orbMat },
            { mesh: tip, origGeo: tip.geometry, origMat: tip.material, wowGeo: reticleGeo, wowMat: retMat },
          ],
        });
        continue;
      }
      // 2. 2902 晶体连线 paths: [bar(BoxGeometry), Group(obj), Group(fork)]
      if (bar?.geometry?.type === 'BoxGeometry' && orb?.isGroup && tip?.isGroup) {
        const origMat = bar.material;
        const beamMat = bindSharedColor(createWowBeamMaterial(vfxTime), origMat);
        createdMats.push(beamMat);
        items.push({
          root: ch,
          origMat,
          beamMat,
          orbMesh: orb,
          forkMesh: tip,
          parts: [
            { mesh: bar, origGeo: bar.geometry, origMat: bar.material, wowGeo: beamGeo, wowMat: beamMat },
          ],
        });
        if (glowTex) {
          const origObj = orb.children.slice();
          const wowObj = createSculptedCrystal(false, glowTex, vfxTime);
          orb.add(wowObj);
          swappedGroups.push({ host: orb, origChildren: origObj, wowNode: wowObj });

          const origFork = tip.children.slice();
          const wowFork = createSculptedCrystal(true, glowTex, vfxTime);
          tip.add(wowFork);
          swappedGroups.push({ host: tip, origChildren: origFork, wowNode: wowFork });
        }
        continue;
      }
    }
    // 3. 2905 保护罩半球 + 线框
    if (ch.isMesh && ch.geometry?.type === 'SphereGeometry' && ch.children.length === 1 && ch.children[0]?.isLineSegments) {
      const shieldMat = bindSharedColor(createWowShieldMaterial(vfxTime), ch.material);
      createdMats.push(shieldMat);
      shieldItems.push({
        mesh: ch,
        wire: ch.children[0],
        origMat: ch.material,
        wowMat: shieldMat,
      });
      continue;
    }
    // 4. 2902 地面裂缝 scars（y=0.06 处的单 Mesh 褐色方条蜘蛛腿） -> 熔岩地裂贴花
    if (bossKey === 2902 && ch.isGroup && Math.abs(ch.position.y - 0.06) < 0.02 &&
        ch.children.length === 1 && ch.children[0]?.isMesh && ch.children[0].geometry?.attributes?.color) {
      const origChildren = ch.children.slice();
      const decal = new THREE.Mesh(fissureGeo, fissureMat);
      decal.position.y = 0.08;
      decal.rotation.y = (ch.position.x * 1.7 + ch.position.z * 2.3);
      decal.renderOrder = 3;
      ch.add(decal);
      swappedGroups.push({ host: ch, origChildren, wowNode: decal });
      continue;
    }
    // 5. 2902 天降光耀洪流陨石 drops（[Mesh(lit), Sprite(glow)]） -> 炽热彗焰陨石
    if (bossKey === 2902 && glowTex && ch.isGroup && ch.children.length === 2 &&
        ch.children[0]?.isMesh && ch.children[0].geometry?.attributes?.color && ch.children[1]?.isSprite) {
      const origChildren = ch.children.slice();
      const meteor = createSculptedMeteor(glowTex, vfxTime);
      ch.add(meteor);
      swappedGroups.push({ host: ch, origChildren, wowNode: meteor });
      continue;
    }
    // 6. 2909 暮光处决巨锤 hammer（[Mesh(matte), Mesh(lit)] 合并的方块巨锤） -> 高精金属符文战锤
    if (bossKey === 2909 && glowTex && ch.isGroup && ch.children.length === 2 &&
        ch.children[0]?.isMesh && ch.children[1]?.isMesh &&
        ch.children[0].geometry?.attributes?.color && ch.children[1].geometry?.attributes?.color &&
        ch.position.lengthSq() < 0.01) {
      const origChildren = ch.children.slice();
      const wowHammer = createSculptedTwilightHammer(glowTex, vfxTime);
      ch.add(wowHammer);
      swappedGroups.push({ host: ch, origChildren, wowNode: wowHammer });
      continue;
    }
    // 7. 2910 回响突袭虚空残影 ghost（位置 (0,0,5) 的紫色半透明方块骑士） -> 真实魔兽英雄虚空幻影
    if (bossKey === 2910 && ghostGltf && glowTex && ch.isGroup &&
        Math.abs(ch.position.x) < 0.05 && Math.abs(ch.position.z - 5) < 0.05) {
      let hasPurpleGhostMat = false;
      ch.traverse(o => {
        if (o.isMesh && o.material?.transparent && o.material?.color?.getHex() === 0xcc77ff) {
          hasPurpleGhostMat = true;
        }
      });
      if (hasPurpleGhostMat) {
        const origChildren = ch.children.slice();
        const echo = createSpectralEcho(ghostGltf, glowTex, vfxTime);
        ch.add(echo);
        swappedGroups.push({ host: ch, origChildren, wowNode: echo });
        continue;
      }
    }
  }

  return {
    setEnabled(on) {
      for (const item of items) {
        for (const p of item.parts) {
          p.mesh.geometry = on ? p.wowGeo : p.origGeo;
          p.mesh.material = on ? p.wowMat : p.origMat;
          p.mesh.renderOrder = on ? 6 : 0;
        }
      }
      for (const s of shieldItems) {
        s.mesh.material = on ? s.wowMat : s.origMat;
        s.wire.visible = !on;
        s.mesh.renderOrder = on ? 5 : 0;
      }
      for (const l of laneItems) {
        l.mesh.geometry = on ? laneGeo : l.origGeo;
        l.mesh.material = on ? l.wowMat : l.origMat;
        l.mesh.renderOrder = on ? 4 : 0;
      }
      for (const sw of swappedGroups) {
        for (const c of sw.origChildren) c.visible = !on;
        sw.wowNode.visible = on;
      }
    },
    syncColors(dt = 0) {
      // 动态区分“飞行弹道”（柔化路径光带）与“持续光束/激光”（完整饱满能量束），并推进残影骨骼动画
      for (const item of items) {
        if (!item.root.visible || !item.beamMat) continue;
        const flying = Boolean(item.orbMesh?.visible || item.forkMesh?.visible);
        item.beamMat.uniforms.uMode.value = flying ? 1.0 : 0.0;
      }
      if (dt > 0) {
        for (const sw of swappedGroups) {
          if (sw.wowNode.visible && sw.wowNode.userData?.mixer) {
            sw.wowNode.userData.mixer.update(dt);
          }
        }
      }
    },
    dispose() {
      this.setEnabled(false);
      beamGeo.dispose();
      orbGeo.dispose();
      reticleGeo.dispose();
      laneGeo.dispose();
      fissureGeo.dispose();
      for (const sw of swappedGroups) {
        sw.host.remove(sw.wowNode);
        sw.wowNode.traverse(o => {
          if (o.geometry && o.geometry !== fissureGeo) o.geometry.dispose();
          if (o.material && o.material !== fissureMat) o.material.dispose();
        });
      }
      for (const m of createdMats) m.dispose();
    },
  };
}

// 首领施法时的地面法阵辉光 + 身体能量核心光晕（魔兽读条视觉反馈）。
function createBossCastAura(colorHex, glowTex, timeUniform) {
  const root = new THREE.Group();
  const ringMat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(colorHex || 0xffaa44) },
      uTime: timeUniform,
      uPower: { value: 0 },
    },
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: -4,
    polygonOffsetUnits: -4,
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv * 2.0 - 1.0;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform vec3 uColor;
      uniform float uTime, uPower;
      void main() {
        float r = length(vUv);
        if (r > 1.0 || uPower < 0.01) discard;
        float a = atan(vUv.y, vUv.x);
        float outer = exp(-abs(r - 0.90) * 26.0);
        float inner = exp(-abs(r - 0.62) * 22.0) * (0.55 + 0.45 * cos(a * 8.0 + uTime * 3.5));
        float swirl = 0.5 + 0.5 * sin(a * 6.0 - r * 14.0 + uTime * 5.0);
        float glow = (outer * 1.1 + inner * 0.75 + smoothstep(0.95, 0.25, r) * 0.28 * swirl) * uPower;
        vec3 col = mix(uColor, vec3(1.0, 0.96, 0.88), outer * 0.45);
        gl_FragColor = vec4(col, clamp(glow * 0.82, 0.0, 0.95));
        #include <colorspace_fragment>
      }`,
  });
  const disk = new THREE.Mesh(new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2), ringMat);
  disk.position.y = 0.22;
  disk.renderOrder = 6;
  const halo = new THREE.Sprite(new THREE.SpriteMaterial({
    color: colorHex || 0xffaa44,
    map: glowTex,
    blending: THREE.AdditiveBlending,
    transparent: true,
    opacity: 0,
    depthWrite: false,
  }));
  halo.renderOrder = 7;
  root.add(disk, halo);
  root.visible = false;
  let smoothPower = 0;
  return {
    root,
    update(dt, active, x, y, z, radius, height) {
      smoothPower += ((active ? 1 : 0) - smoothPower) * (1 - Math.exp(-dt * 9));
      if (smoothPower < 0.015) {
        root.visible = false;
        return;
      }
      root.visible = true;
      root.position.set(x, y, z);
      const r = Math.max(3.6, radius * 1.55);
      disk.scale.setScalar(r);
      ringMat.uniforms.uPower.value = smoothPower;
      halo.position.set(0, height * 0.55, 0);
      halo.scale.setScalar(height * (1.25 + 0.12 * Math.sin(timeUniform.value * 7.5)));
      halo.material.opacity = smoothPower * 0.48;
    },
  };
}

// 团本氛围浮尘 / 火星 / 虚空粒子（单次 DrawCall，不干扰机制识别）。
function createAmbientMotes(colorHex, radius, glowTex) {
  const count = 80;
  const pos = new Float32Array(count * 3);
  const speeds = new Float32Array(count);
  let seed = 12207;
  const rnd = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
  const spread = Math.max(48, radius * 1.35);
  for (let i = 0; i < count; i++) {
    const a = rnd() * Math.PI * 2;
    const d = (0.25 + 0.85 * Math.sqrt(rnd())) * spread;
    pos[i * 3] = Math.cos(a) * d;
    pos[i * 3 + 1] = 0.8 + rnd() * 19;
    pos[i * 3 + 2] = Math.sin(a) * d;
    speeds[i] = 0.55 + rnd() * 1.15;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const mat = new THREE.PointsMaterial({
    color: colorHex || 0x88ccff,
    map: glowTex,
    size: 1.8,
    transparent: true,
    opacity: 0.46,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    sizeAttenuation: true,
  });
  const pts = new THREE.Points(geo, mat);
  pts.frustumCulled = false;
  pts.renderOrder = 2;
  return {
    mesh: pts,
    update(dt) {
      const arr = geo.attributes.position.array;
      for (let i = 0; i < count; i++) {
        let y = arr[i * 3 + 1] + speeds[i] * dt;
        if (y > 21) y = 0.6;
        arr[i * 3 + 1] = y;
      }
      geo.attributes.position.needsUpdate = true;
    },
  };
}

// 魔兽经典目标选择圈（Premultiplied Alpha：暗墨双槽锐利红环 + 旋转内刻度 + 清晰露石板 + 正前指向三角，告别平涂红盘）。
function createTargetRing(timeUniform) {
  const root = new THREE.Group();
  const mat = createWoWTargetRingMaterial(0xff4636, timeUniform);
  const disc = new THREE.Mesh(new THREE.PlaneGeometry(3.0, 3.0).rotateX(-Math.PI / 2), mat);
  disc.renderOrder = 6;
  root.add(disc);
  root.visible = false;
  return {
    root,
    update(spec) {
      if (!spec || !spec.visible) {
        root.visible = false;
        return;
      }
      root.visible = true;
      root.position.set(spec.x, 0.19, spec.z);
      root.rotation.y = spec.yaw || 0;
      const r = Math.max(1.25, spec.radius || 2.5);
      root.scale.setScalar(r);
      const col = spec.hostile === false ? 0x4ef7a5 : 0xff4438;
      mat.color.setHex(col);
      mat.uniforms.uShowFacing.value = spec.showFacing !== false ? 1.0 : 0.0;
    },
  };
}

// 玩家脚下青金定位环与朝向箭头（Premultiplied Alpha 暗墨描边发光环 + 清晰正面指示）。
function createPlayerRing(timeUniform) {
  const root = new THREE.Group();
  const mat = createWoWTargetRingMaterial(0x52ffea, timeUniform);
  const disc = new THREE.Mesh(new THREE.PlaneGeometry(3.0, 3.0).rotateX(-Math.PI / 2), mat);
  disc.renderOrder = 7;
  root.add(disc);
  root.visible = false;
  return {
    root,
    update(spec) {
      if (!spec || !spec.visible) {
        root.visible = false;
        return;
      }
      root.visible = true;
      root.position.set(spec.x, 0.21, spec.z);
      root.rotation.y = spec.yaw || 0;
      root.scale.setScalar(spec.radius || 1.38);
    },
  };
}

function setChildrenVisible(group, vis) {
  if (!group) return;
  for (const ch of group.children) ch.visible = vis;
}

export async function attachPtrReal3dSkin({
  scene,
  renderer,
  D,
  voxelArena = [],
  npcGroups = [],
  raiderEntries = [],
  zoneMeshes = [],
  cannonEntries = [],
  guideBars = [],
  assetBase = '/static/portal/raid3d/assets/',
  assetMap = null,
  signal,
  onProgress,
  onAsyncReady,
} = {}) {
  const cfg = bossConfigFor(D.key);
  if (!cfg) throw new Error(`Boss ${D.key} does not have a Real 3D config`);

  const base = assetBase.endsWith('/') ? assetBase : assetBase + '/';
  const maxAniso = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const loader = new GLTFLoader();
  const parsedMap = new Map();
  async function loadGlb(filename, priority = 'high') {
    if (parsedMap.has(filename)) return parsedMap.get(filename);
    const bytes = await fetchModelBytes(filename, assetMap, base, signal, priority);
    signal?.throwIfAborted();
    const gltf = await new Promise((resolve, reject) => loader.parse(bytes.slice(0), base, resolve, reject));
    parsedMap.set(filename, gltf);
    return gltf;
  }

  // 第一阶段仅阻塞场地与主首领（2910 附带 1 个残影基准英雄），首帧秒出实景 3D；
  // 团员传奇英雄与小怪模型在第二阶段后台并发拉取并无缝替换，避免首屏长时间卡死。
  const heroKeys = raiderEntries.map((entry, idx) => heroKeyForRole(entry.role, idx));
  const stage1Files = [...new Set([
    cfg.arena,
    ...(cfg.primaryFiles || []),
    ...(D.key === 2910 && HERO_DEFS[heroKeys[0] || 'alleria'] ? [HERO_DEFS[heroKeys[0] || 'alleria'].file] : []),
  ].filter(Boolean))];

  let loaded = 0;
  onProgress?.(`正在加载实景场地与首领模型 (0/${stage1Files.length})…`);
  await Promise.all(stage1Files.map(async fname => {
    await loadGlb(fname, 'high');
    loaded++;
    onProgress?.(`正在加载实景场地与首领模型 (${loaded}/${stage1Files.length})…`);
  }));
  signal?.throwIfAborted();

  // 所有地面预警贴花启用深度偏移，并升级为魔兽风格流动法阵着色器。
  const zoneUpgrades = [];
  for (const zm of zoneMeshes) {
    if (!zm?.material) continue;
    zm.material.polygonOffset = true;
    zm.material.polygonOffsetFactor = -3;
    zm.material.polygonOffsetUnits = -3;
    zm.renderOrder = 4;
    const upg = upgradeZoneDecalShader(zm.material);
    if (upg) zoneUpgrades.push(upg);
  }

  const vfxTime = { value: 0 };
  const glowTex = createSoftGlowTexture();
  const ghostGltf = D.key === 2910 ? parsedMap.get(HERO_DEFS[heroKeys[0] || 'alleria']?.file) : null;
  const mechVfx = dressMechanicsVfx(scene, vfxTime, guideBars, glowTex, D.key, ghostGltf);
  const simProps = createSimEncounterProps(D, glowTex, vfxTime);
  const boss2903Vfx = create2903EncounterVfx(D, D.key === 2903 ? parsedMap.get(cfg.models.kethrezar?.file) : null, glowTex, vfxTime);
  const getAddGltfForDemo = (modelKey, rad = 1.6) => {
    const models = cfg.models || {};
    let mdef = modelKey ? models[modelKey] : null;
    if (!mdef) {
      const nonBoss = Object.entries(models).filter(([k, v]) => k !== cfg.bossModel && v?.file && !/(crystal|egg|conduit|containment)/i.test(v.file));
      if (rad >= 1.9 && nonBoss.length > 1) mdef = nonBoss[0][1];
      else {
        const def = models[cfg.defaultAdd];
        mdef = (def?.file && !/(crystal|egg|conduit|containment)/i.test(def.file)) ? def : nonBoss[0]?.[1];
      }
    }
    if (!mdef?.file) return null;
    const gltf = parsedMap.get(mdef.file);
    return gltf ? { gltf, h: clamp(mdef.h || rad * 2.2, 2.4, 6.2) } : null;
  };
  const genericDemoVfx = createGenericDemoVfx(D, glowTex, vfxTime, ghostGltf, getAddGltfForDemo);

  function tuneMat(m) {
    if (!m) return;
    if (m.map) m.map.anisotropy = maxAniso;
    if (m.transparent) m.depthWrite = false;
  }

  const skinRoot = new THREE.Group();
  skinRoot.name = 'ptr-wow3d-real-skin';
  scene.add(skinRoot);
  skinRoot.add(simProps.root, boss2903Vfx.root, genericDemoVfx.root);

  // 1. 真实 12.2 团本 WMO / ADT 场地
  const arenaGltf = parsedMap.get(cfg.arena);
  const arenaRoot = arenaGltf ? SkeletonUtils.clone(arenaGltf.scene) : new THREE.Group();
  const cutDepth = { value: 0 };
  const reliefEnabled = { value: true };
  const neutral = new THREE.Color(0xe8e5df);
  const surfaces = new Set();
  const inlay = cfg.floorInlay;
  const inlayTiles = [];
  let inlayStoneTex = null;
  arenaRoot.traverse(o => {
    if (!o.isMesh) return;
    o.receiveShadow = true;
    o.castShadow = false;
    if (o.material) {
      const texIndex = arenaGltf?.parser?.associations?.get(o.material.map)?.textures;
      o.material = o.material.clone();
      o.material.color.set(cfg.stone || 0xdce4ee).lerp(neutral, 0.24);
      o.material.roughness = 0.72;
      o.material.metalness = 0.18;
      o.material.envMapIntensity = 1.08;
      tuneMat(o.material);
      if (inlay && texIndex !== undefined) {
        if (texIndex === inlay.stone && o.material.map) inlayStoneTex = o.material.map;
        if (texIndex === inlay.tile) inlayTiles.push(o.material);
      }
      surfaces.add(o.material);
    }
  });
  if (inlay && inlayStoneTex) {
    for (const mat of inlayTiles) inlayDarkMask(mat, inlayStoneTex, inlay);
  }
  const stoneGrainTex = createStoneMicroGrainTexture(maxAniso);
  const floorHazeHex = new THREE.Color(cfg.haze || 0x1e1a30).multiplyScalar(0.58).getHex();
  for (const material of surfaces) {
    applyRealisticArenaFloorShader(material, {
      cutDepth,
      reliefEnabled,
      timeUniform: vfxTime,
      stoneGrainTex,
      hazeColor: floorHazeHex,
      accentColor: cfg.rimColor || 0x8b6cff,
      keySuffix: 'ptr-pbr3',
    });
  }
  skinRoot.add(arenaRoot);

  const boundaryOutline = createBoundaryOutline(D.map);
  skinRoot.add(boundaryOutline);

  const abyssMat = D.key === 2909
    ? new THREE.ShaderMaterial({
      uniforms: { uTime: vfxTime, uSpellTex: { value: createSpellNoiseTexture() } },
      transparent: true,
      depthWrite: false,
      vertexShader: 'varying vec2 vUv; void main(){ vUv = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: `
        varying vec2 vUv;
        uniform float uTime;
        uniform sampler2D uSpellTex;
        void main() {
          float r = length(vUv);
          if (r > 1.0) discard;
          float fade = smoothstep(1.0, 0.36, r);
          vec3 n = texture2D(uSpellTex, vUv * 1.4 + vec2(uTime * 0.015, -uTime * 0.01)).rgb;
          vec3 col = mix(vec3(0.018, 0.010, 0.042), vec3(0.11, 0.04, 0.24), n.r * 0.65 + n.g * 0.35);
          gl_FragColor = vec4(col, fade * 0.92);
          #include <colorspace_fragment>
        }`,
    })
    : (cfg.pool ? poolMaterial(cfg.pool) : new THREE.MeshBasicMaterial({ color: cfg.abyssColor || 0x0e1824 }));
  const abyssFloor = new THREE.Mesh(
    new THREE.CircleGeometry(D.key === 2909 ? 165 : 280, 48).rotateX(-Math.PI / 2),
    abyssMat
  );
  abyssFloor.position.y = D.key === 2909 ? -18 : (cfg.pool ? -3.8 : -24);
  skinRoot.add(abyssFloor);

  const lighting = sceneLighting(scene, skinRoot, renderer, D.key, cfg, vfxTime);
  const contacts = contactShadows(npcGroups.length + raiderEntries.length + 8);
  skinRoot.add(contacts.mesh);

  const bossRimPow = { value: 0.52 };
  const arenaVista = createArenaVista(D.key, cfg, D.map?.radius || 52, vfxTime);
  const combatVfx = createCombatActionVfx(glowTex);
  const burstScorch = createBurstAndScorchVfx(glowTex);
  const bossSigVfx = createBossSignatureVfx(D.key, cfg, vfxTime, glowTex);
  const targetRing = createTargetRing(vfxTime);
  const playerRing = createPlayerRing(vfxTime);
  const bossCastAura = createBossCastAura(cfg.rimColor, glowTex, vfxTime);
  const ambientMotes = createAmbientMotes(cfg.rimColor, D.map?.radius || 52, glowTex);
  skinRoot.add(arenaVista.root, combatVfx.root, burstScorch.root, targetRing.root, playerRing.root, bossCastAura.root, ambientMotes.mesh);
  if (bossSigVfx) skinRoot.add(bossSigVfx.root);

  // 2. 骨骼模型工厂
  const createdActors = [];
  function prepareActor(gltf, targetHeight, tintColor = null, sinkY = 0, tintIntensity = 0.04, isBoss = false) {
    const root = new THREE.Group();
    const model = SkeletonUtils.clone(gltf.scene);
    model.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(model);
    const size = new THREE.Vector3();
    box.getSize(size);
    const scale = targetHeight / Math.max(0.1, size.y);
    model.scale.setScalar(scale);
    model.position.y = -box.min.y * scale - sinkY;
    model.traverse(o => {
      if (!o.isMesh) return;
      o.castShadow = true;
      o.receiveShadow = true;
      o.frustumCulled = false;
      if (o.material) {
        o.material = o.material.clone();
        if (typeof o.material.roughness === 'number') o.material.roughness = Math.min(o.material.roughness, 0.78);
        if (typeof o.material.metalness === 'number') o.material.metalness = Math.max(o.material.metalness, 0.16);
        if ('envMapIntensity' in o.material) o.material.envMapIntensity = 1.18;
        if (tintColor !== null && tintColor !== undefined) {
          o.material.emissive = new THREE.Color(tintColor);
          o.material.emissiveIntensity = tintIntensity;
        }
        if (isBoss) {
          applyBossRimShader(o.material, cfg.rimColor, bossRimPow);
        } else {
          const isAddUnit = targetHeight > 2.75 || tintColor != null;
          applyUnitPbrShader(o.material, {
            rimColor: tintColor ?? (isAddUnit ? cfg.rimColor : 0xb8dcff),
            rimStrength: isAddUnit ? 0.48 : 0.34,
            isAdd: isAddUnit,
          });
        }
        tuneMat(o.material);
      }
    });
    root.add(model);

    const mixer = new THREE.AnimationMixer(model);
    const actions = {};
    const clipDurs = {};
    for (const clip of gltf.animations) {
      actions[clip.name] = mixer.clipAction(clip);
      clipDurs[clip.name] = Math.max(0.35, clip.duration || 1.0);
    }
    let curName = null, curAct = null, lastSwitch = -999;
    let oneShotEnd = -1, oneShotReturn = 'Stand', oneShotActive = false;

    function resolvePick(name) {
      return actions[name]
        || (name === 'Cast' ? actions.CastReady : null)
        || (name === 'CastReady' ? actions.Cast : null)
        || actions.Stand
        || Object.values(actions)[0];
    }

    function setAnim(name, nowSec, force = false, timeScale = 1.0) {
      const pick = resolvePick(name);
      if (!pick) return;
      // 正在播放单次攻击/施法收招时，除非死亡/奔跑/强制打断，否则让本次动作平滑完整演完
      if (oneShotActive && !force && name !== 'Death' && name !== 'Run' && nowSec < oneShotEnd) {
        oneShotReturn = name;
        return;
      }
      if (name === 'Death' || name === 'Run' || force) oneShotActive = false;
      if (name === curName && pick === curAct) {
        pick.timeScale = timeScale;
        return;
      }
      if (!force && nowSec - lastSwitch < 0.22 && name !== 'Death' && name !== 'Run') return;
      if (pick === curAct) {
        curName = name;
        pick.timeScale = timeScale;
        return;
      }
      const fadeDur = name === 'Death' ? 0.10 : force ? 0.14 : 0.22;
      pick.reset();
      pick.enabled = true;
      pick.timeScale = timeScale;
      if (name === 'Death') {
        pick.setLoop(THREE.LoopOnce);
        pick.clampWhenFinished = true;
      } else {
        pick.setLoop(THREE.LoopRepeat);
        pick.clampWhenFinished = false;
      }
      pick.play();
      // 严禁传 warp=true：不同步长动作间拉伸 timeScale 会造成突兀的慢动作-骤停-加速感
      if (curAct && curAct !== pick) {
        curAct.crossFadeTo(pick, fadeDur, false);
      } else {
        pick.fadeIn(fadeDur);
      }
      curAct = pick;
      curName = name;
      lastSwitch = nowSec;
    }

    function triggerOneShot(name, returnTo, nowSec, timeScale = 1.0) {
      const pick = resolvePick(name);
      if (!pick) return false;
      const actualName = pick.getClip().name;
      const dur = (clipDurs[actualName] || 1.0) / Math.max(0.4, timeScale);
      const fadeDur = 0.16;
      pick.reset();
      pick.enabled = true;
      pick.timeScale = timeScale;
      pick.setLoop(THREE.LoopOnce);
      pick.clampWhenFinished = true;
      pick.play();
      if (curAct && curAct !== pick) {
        curAct.crossFadeTo(pick, fadeDur, false);
      } else {
        pick.fadeIn(fadeDur);
      }
      curAct = pick;
      curName = actualName;
      lastSwitch = nowSec;
      oneShotActive = true;
      oneShotReturn = returnTo || 'Stand';
      oneShotEnd = nowSec + Math.max(0.28, dur - 0.18);
      return true;
    }

    function tickOneShot(nowSec) {
      if (oneShotActive && nowSec >= oneShotEnd) {
        oneShotActive = false;
        setAnim(oneShotReturn, nowSec, true, 1.0);
      }
    }

    setAnim('Stand', 0, true, 1.0);
    root.visible = false;
    skinRoot.add(root);
    const actor = {
      root, model, mixer, actions, clipDurs, setAnim, triggerOneShot, tickOneShot,
      targetHeight, baseScale: scale, baseModelY: -box.min.y * scale - sinkY,
      smoothYaw: null, lastMoveYaw: null, isRunning: false,
      lastPos: new THREE.Vector3(), hasLast: false, smoothSpeed: 0,
      nextActionAt: -1,
    };
    createdActors.push(actor);
    return actor;
  }

  // 3. 首领 & 小怪对象池（按模型 key 复用，未下载完的小怪平滑保留像素替身直到就绪）
  const npcPools = new Map();
  const npcAssignment = new Map();
  function acquireNpcActor(mkey) {
    const mdef = cfg.models[mkey] || Object.values(cfg.models)[0];
    const gltf = parsedMap.get(mdef.file);
    if (!gltf) return null;
    let pool = npcPools.get(mkey);
    if (!pool) {
      pool = [];
      npcPools.set(mkey, pool);
    }
    let actor = pool.find(a => !a._inUse);
    if (!actor) {
      const isBossModel = mkey === cfg.bossModel;
      actor = prepareActor(gltf, mdef.h, mdef.tint ?? null, mdef.sink ?? 0, mdef.tintI ?? 0.04, isBossModel);
      actor.shadowRadius = clamp(mdef.h * 0.44, 1.3, 7.5);
      actor.ringRadius = clamp(mdef.h * 0.34, 1.5, 5.4);
      pool.push(actor);
    }
    actor._inUse = true;
    return actor;
  }

  // 4. 英雄团员（复用 9 位魔兽传奇英雄模型，支持首帧后渐进无缝替换）
  const ringGeo = new THREE.PlaneGeometry(2.25, 2.25).rotateX(-Math.PI / 2);
  function buildRaiderActor(gltf, hDef, entry, idx) {
    const actor = prepareActor(gltf, hDef.h, null, 0.02);
    attachHeroWeapons(actor.model, entry.hKey || heroKeys[idx], glowTex);
    const footRing = new THREE.Mesh(
      ringGeo,
      createSoftUnitRingMaterial(ROLE_COLORS[entry.role] || 0x4cc9ff, vfxTime, {
        opacity: entry.isPlayer ? 0.0 : 0.62,
        innerR: 0.76,
        outerR: 0.92,
      })
    );
    footRing.position.y = 0.14;
    footRing.renderOrder = 5;
    actor.root.add(footRing);
    actor.footRing = footRing;
    actor.mixer.update((idx * 0.37) % 3.0);
    return actor;
  }
  const raiderSlots = raiderEntries.map((entry, idx) => {
    const hKey = heroKeys[idx];
    const hDef = HERO_DEFS[hKey];
    const gltf = parsedMap.get(hDef.file);
    const actor = gltf ? buildRaiderActor(gltf, hDef, entry, idx) : null;
    return { ...entry, idx, hKey, actor };
  });
  function hydrateRaiderActors() {
    for (const s of raiderSlots) {
      if (s.actor) continue;
      const hDef = HERO_DEFS[s.hKey];
      const gltf = parsedMap.get(hDef.file);
      if (gltf) s.actor = buildRaiderActor(gltf, hDef, s, s.idx);
    }
  }

  // 5. 2905 泰坦火炮实体替换
  const cannonActors = [];
  function buildCannons() {
    if (!cfg.cannonFile || !cannonEntries.length || cannonActors.length) return;
    const gltf = parsedMap.get(cfg.cannonFile);
    if (!gltf) return;
    for (const entry of cannonEntries) {
      const root = new THREE.Group();
      const model = SkeletonUtils.clone(gltf.scene);
      model.updateMatrixWorld(true);
      const box = new THREE.Box3().setFromObject(model);
      const size = new THREE.Vector3();
      box.getSize(size);
      const scale = 6.2 / Math.max(0.1, size.y);
      model.scale.setScalar(scale);
      model.position.y = -box.min.y * scale - 0.1;
      model.traverse(o => {
        if (!o.isMesh) return;
        o.castShadow = true;
        o.receiveShadow = true;
        o.frustumCulled = false;
        if (o.material) {
          o.material = o.material.clone();
          if (typeof o.material.roughness === 'number') o.material.roughness = Math.min(o.material.roughness, 0.72);
          if (typeof o.material.metalness === 'number') o.material.metalness = Math.max(o.material.metalness, 0.24);
          if ('envMapIntensity' in o.material) o.material.envMapIntensity = 1.24;
          applyUnitPbrShader(o.material, { rimColor: cfg.rimColor || 0x62d9ff, rimStrength: 0.36, isAdd: true });
          tuneMat(o.material);
        }
      });
      root.add(model);
      root.position.set(entry.x, 0.2, entry.z);
      skinRoot.add(root);
      cannonActors.push({ entry, root });
    }
  }

  let enabled = true;
  let disposed = false;
  let elapsedSec = 0;
  let lastSimTime = -1;
  let simStallSec = 0;
  const origToneMapping = renderer.toneMapping;
  const origExposure = renderer.toneMappingExposure;

  function applyModeState() {
    if (disposed) return;
    skinRoot.visible = enabled;
    lighting.enable(enabled);
    for (const upg of zoneUpgrades) upg.setReal3d(enabled);
    mechVfx.setEnabled(enabled);
    for (const o of voxelArena) o.visible = !enabled;
    for (const g of npcGroups) {
      const mk = modelKeyForLabel(cfg, g.index, g.label);
      const mdef = cfg.models[mk] || Object.values(cfg.models)[0];
      const ready = parsedMap.has(mdef.file);
      setChildrenVisible(g.root, !enabled || !ready);
    }
    for (const s of raiderSlots) {
      setChildrenVisible(s.root, !enabled || !s.actor);
    }
    if (cannonActors.length) {
      for (const c of cannonActors) {
        setChildrenVisible(c.entry.root, !enabled);
        c.root.visible = enabled;
      }
    }
    if (enabled) {
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.08;
    } else {
      renderer.toneMapping = origToneMapping;
      renderer.toneMappingExposure = origExposure;
    }
  }
  applyModeState();

  // 第二阶段在后台并发加载英雄团员、小怪模型和泰坦火炮，加载完成立刻无缝切换。
  const bgFiles = [...new Set([
    ...heroKeys.map(k => HERO_DEFS[k].file),
    ...Object.values(cfg.models).map(m => m.file),
    ...(cfg.cannonFile ? [cfg.cannonFile] : []),
  ])].filter(f => !parsedMap.has(f));

  const readyAll = Promise.all(bgFiles.map(async fname => {
    try {
      await loadGlb(fname, 'auto');
      if (!disposed) {
        hydrateRaiderActors();
        buildCannons();
        applyModeState();
        onAsyncReady?.();
      }
    } catch (err) {
      if (!signal?.aborted) console.warn('12.2 后台模型跳过:', fname, err);
    }
  }));

  const projVec = new THREE.Vector3();
  const HERO_SLASH_COLORS = {
    turalyon: 0xffd268,
    liadrin: 0xffb84d,
    arator: 0xffe082,
    valeera: 0xff4d72,
    thrall: 0x52d6ff,
  };
  const HERO_BOLT_COLORS = {
    khadgar: 0xb084ff,
    alleria: 0x7be8ff,
    tyrande: 0x62f2b4,
    velen: 0xffe89c,
  };
  let lastBossSlashAt = -9;
  let prevBossCasting = false;

  function sync(dt, simTime, camera, opts = {}) {
    if (!enabled || disposed) return;
    const realDt = clamp(dt || 0.016, 0, 0.08);
    elapsedSec += realDt;
    vfxTime.value = elapsedSec;
    mechVfx.syncColors(realDt);
    ambientMotes.update(realDt);
    arenaVista.update(elapsedSec);
    if (opts.shadows !== undefined) lighting.setShadows(opts.shadows);
    lighting.adjust(camera, npcGroups[0]?.root?.visible ? npcGroups[0].root.position : null);

    if (camera.isPerspectiveCamera && (camera.near < 0.8 || camera.far < 600)) {
      camera.near = 0.8;
      camera.far = 720;
      camera.updateProjectionMatrix();
    }

    reliefEnabled.value = opts.highQuality !== false;
    cutDepth.value = opts.cutDepth ?? 0;

    const simDeltaMs = lastSimTime >= 0 ? Math.abs(simTime - lastSimTime) : 0;
    const simJumped = simDeltaMs > 260;
    if (simJumped) {
      combatVfx.clear();
      burstScorch.clear();
    } else {
      combatVfx.update(realDt);
      burstScorch.update(realDt);
    }
    let impactTriggered = false;
    let castStarted = false;
    let meleeHit = false;
    let healHit = false;
    if (simDeltaMs > 0.5) simStallSec = 0;
    else simStallSec += realDt;
    const explicitPaused = Boolean(opts.paused) && !opts.heroMoving;
    const simPaused = explicitPaused || (simStallSec > 0.35 && !opts.heroMoving);
    // 播放中骨骼动画始终按全速 realDt 推进，绝不因音频时钟步进间隙降速或冻结！
    const animDt = simJumped ? 0.08 : explicitPaused ? realDt * 0.22 : realDt;
    const simDtSec = clamp(simDeltaMs * 0.001, 0.008, 0.16);
    const playRateRatio = clamp(simDeltaMs / Math.max(1, realDt * 1000), 0.55, 1.45);
    lastSimTime = simTime;
    const yawLerp = simJumped ? 1 : 1 - Math.exp(-realDt * 14);

    contacts.mesh.count = 0;

    const simChoreo = D.sim ? resolveSimChoreography(D, simTime) : null;
    const bossNpc = npcGroups[0];
    const bossAction = resolveBossActionState(D, simTime, bossNpc?.root?.position, opts.poses, simChoreo);
    const realm2903 = resolve2903RealmState(D, simTime);
    simProps.update(simChoreo, elapsedSec, bossNpc?.root?.position);
    boss2903Vfx.update(simTime, opts.poses, realm2903, animDt);
    genericDemoVfx.update(simTime, opts.poses, animDt, explicitPaused);

    // 同步首领与小怪
    const activeNpcs = new Set();
    for (const g of npcGroups) {
      if (g.root?.visible) activeNpcs.add(g.index);
    }
    for (const [idx, actor] of npcAssignment.entries()) {
      if (!activeNpcs.has(idx)) {
        actor.root.visible = false;
        actor.hasLast = false;
        actor.smoothYaw = null;
        actor.smoothSpeed = 0;
        actor._inUse = false;
        npcAssignment.delete(idx);
      }
    }
    for (const g of npcGroups) {
      if (!g.root?.visible) continue;
      const mkey = modelKeyForLabel(cfg, g.index, g.label);
      let actor = npcAssignment.get(g.index);
      if (!actor) {
        actor = acquireNpcActor(mkey);
        if (!actor) {
          setChildrenVisible(g.root, true);
          continue;
        }
        npcAssignment.set(g.index, actor);
      }
      setChildrenVisible(g.root, false);
      actor.root.visible = true;
      const hoverY = D.key === 2909 && g.index === 0 ? 0.62 + 0.18 * Math.sin(elapsedSec * 2.2) : 0;
      actor.root.position.set(g.root.position.x, g.root.position.y + hoverY, g.root.position.z);
      contacts.place(g.root.position, actor.shadowRadius);

      let moveDx = 0, moveDz = 0, moveDist = 0;
      if (simJumped || explicitPaused) {
        actor.smoothSpeed = explicitPaused ? actor.smoothSpeed * Math.exp(-realDt * 20) : 0;
        actor.isRunning = false;
        if (simJumped) actor.lastMoveYaw = null;
      } else if (simDeltaMs > 0.5 && actor.hasLast) {
        moveDx = g.root.position.x - actor.lastPos.x;
        moveDz = g.root.position.z - actor.lastPos.z;
        moveDist = Math.hypot(moveDx, moveDz);
        if (moveDist < 22) {
          const worldSpd = moveDist / simDtSec;
          const targetSpd = clamp(worldSpd * Math.min(1.0, playRateRatio), 0, 14);
          const alpha = targetSpd > actor.smoothSpeed ? 0.48 : 0.30;
          actor.smoothSpeed += (targetSpd - actor.smoothSpeed) * alpha;
          if (moveDist > 0.015) actor.lastMoveYaw = Math.atan2(moveDx, moveDz);
        } else {
          actor.smoothSpeed = 0;
          actor.lastMoveYaw = null;
        }
      } else if (simPaused) {
        actor.smoothSpeed *= Math.exp(-realDt * 14);
      }
      if (actor.isRunning) { if (actor.smoothSpeed < 0.25) actor.isRunning = false; }
      else { if (actor.smoothSpeed > 0.65) actor.isRunning = true; }

      const casterId = g.index === 0 ? 0 : 30 + g.index;
      const isCasting = g.index === 0
        ? Boolean(bossAction?.isCasting)
        : (D.casts || []).some(c => c[0] <= simTime && simTime < c[1] && c[4] === casterId && c[5] !== '点名');
      const isImpact = g.index === 0 && Boolean(bossAction?.isImpact);
      const isDead = g.root.rotation.x < -0.5;

      let tYaw = g.root.rotation.y;
      const forceBossFace = g.index === 0 && (isCasting || isImpact) && bossAction?.facePoint;
      if (forceBossFace) {
        const dx = bossAction.facePoint.x - g.root.position.x;
        const dz = bossAction.facePoint.z - g.root.position.z;
        if (dx * dx + dz * dz > 0.25) tYaw = Math.atan2(dx, dz);
      } else if (actor.isRunning && actor.lastMoveYaw !== null) {
        tYaw = actor.lastMoveYaw;
      } else if (g.index === 0 && bossAction?.facePoint) {
        const dx = bossAction.facePoint.x - g.root.position.x;
        const dz = bossAction.facePoint.z - g.root.position.z;
        if (dx * dx + dz * dz > 0.25) tYaw = Math.atan2(dx, dz);
      }
      actor.smoothYaw = (actor.smoothYaw === null || simJumped) ? tYaw : actor.smoothYaw + wrapAngle(tYaw, actor.smoothYaw) * yawLerp;
      actor.root.rotation.y = actor.smoothYaw;
      if (g.index === 0) g.root.rotation.y = actor.smoothYaw;
      actor.lastPos.copy(g.root.position);
      actor.hasLast = true;

      // 首领与小怪采用连贯状态机：读条用无缝循环 CastReady、释放/重击用单次完整 Cast/Attack、
      // 战斗待机期间定时平砍或保持浮空蓄力，杜绝站桩雕像和循环跳帧。
      const isCasterBoss = g.index === 0 && (D.key === 2909 || D.key === 2906);
      const bossIdleAnim = isCasterBoss && actor.actions?.CastReady ? 'CastReady' : 'Stand';
      actor.tickOneShot(elapsedSec);
      if (isDead) {
        actor.setAnim('Death', elapsedSec, true, 1.0);
        actor.model.scale.setScalar(actor.baseScale);
      } else if (isImpact && elapsedSec - (actor._lastImpactAnimAt ?? -9) > 0.85) {
        actor._lastImpactAnimAt = elapsedSec;
        const hitClip = (isCasterBoss && actor.actions?.Cast) ? 'Cast' : 'Attack';
        actor.triggerOneShot(hitClip, bossIdleAnim, elapsedSec, 1.05);
      } else if (actor.isRunning && !forceBossFace) {
        const runRate = clamp(0.62 + actor.smoothSpeed * 0.11, 0.62, 1.40);
        actor.setAnim('Run', elapsedSec, false, runRate);
      } else if (isCasting) {
        // 读条蓄力期用无缝循环 CastReady，绝不用一次性 Cast 硬循环
        actor.setAnim(actor.actions?.CastReady ? 'CastReady' : 'Cast', elapsedSec, false, 1.0);
      } else if (actor.isRunning) {
        const runRate = clamp(0.62 + actor.smoothSpeed * 0.11, 0.62, 1.40);
        actor.setAnim('Run', elapsedSec, false, runRate);
      } else if (!explicitPaused) {
        // 实战交战期：首领和小怪按自然攻速周期穿插完整平砍/施法，避免长达数秒僵立不动
        if (actor.nextActionAt < 0) actor.nextActionAt = elapsedSec + 1.1 + (g.index * 0.47) % 1.4;
        if (elapsedSec >= actor.nextActionAt) {
          const swingClip = (isCasterBoss && actor.actions?.Cast) ? 'Cast' : (actor.actions?.Attack ? 'Attack' : bossIdleAnim);
          const cadence = g.index === 0 ? (isCasterBoss ? 3.2 : 2.35) : 2.25;
          actor.nextActionAt = elapsedSec + cadence + ((g.index * 0.37) % 0.65);
          if (swingClip !== bossIdleAnim) {
            actor.triggerOneShot(swingClip, bossIdleAnim, elapsedSec, 0.96);
          } else {
            actor.setAnim(bossIdleAnim, elapsedSec, false, 1.0);
          }
        } else {
          actor.setAnim(bossIdleAnim, elapsedSec, false, 1.0);
        }
      } else {
        actor.setAnim(bossIdleAnim, elapsedSec, false, 1.0);
      }
      if (!isDead) {
        const breath = 1 + 0.014 * Math.sin(elapsedSec * 2.4 + g.index * 1.1);
        actor.model.scale.set(actor.baseScale, actor.baseScale * breath, actor.baseScale);
      }
      actor.mixer.update(animDt);
      if (g.index === 0) {
        bossCastAura.update(realDt, !isDead && isCasting, g.root.position.x, g.root.position.y, g.root.position.z, actor.ringRadius, actor.targetHeight);
        lighting.pulseSpell(!isDead && isCasting, !isDead && isImpact, g.root.position, realDt);
        const rimTarget = isDead ? 0.0 : isImpact ? 1.48 : isCasting ? 1.15 : 0.56;
        bossRimPow.value += (rimTarget - bossRimPow.value) * Math.min(1, realDt * 8);
        bossSigVfx?.update(realDt, elapsedSec, g.root.position, actor.smoothYaw || 0, isCasting, isImpact, isDead);
        if (!isDead && isCasting && !prevBossCasting) castStarted = true;
        prevBossCasting = !isDead && isCasting;
        if (!isDead && isImpact && elapsedSec - lastBossSlashAt > 0.72) {
          lastBossSlashAt = elapsedSec;
          impactTriggered = true;
          const byaw = actor.smoothYaw || 0;
          const fx = g.root.position.x + Math.sin(byaw) * (actor.ringRadius * 0.85);
          const fz = g.root.position.z + Math.cos(byaw) * (actor.ringRadius * 0.85);
          combatVfx.spawnSlash(
            g.root.position.x, g.root.position.y + Math.min(3.0, actor.targetHeight * 0.30), g.root.position.z,
            byaw, actor.ringRadius * 1.48, cfg.rimColor || 0xd378ff, 0.38, 0.16
          );
          burstScorch.emitBurst(fx, 0.5, fz, cfg.rimColor || 0xd378ff, 28, 12.0);
          burstScorch.placeScorch(fx, fz, clamp(actor.ringRadius * 1.35, 3.6, 8.5), cfg.rimColor || 0xd378ff, 5.4);
        }
      }
    }

    // 同步团员与玩家角色（收集活跃敌方目标位置，杜绝近战/坦克在 25 码外隔空挥刀）
    const bossActor = npcAssignment.get(0);
    const bossPos3 = bossNpc?.root?.visible ? bossNpc.root.position : null;
    const bossAlive = Boolean(bossPos3 && bossNpc.root.rotation.x > -0.5 && (opts.poses?.[0]?.hp ?? 100) > 0);
    const bossGrounded = bossAlive && (bossPos3.y || 0) < 3.0;
    const bossMeleeReach = (bossActor?.ringRadius || 4.2) + 5.2;
    const activeHostiles = [];
    for (let ni = 1; ni < npcGroups.length; ni++) {
      const ng = npcGroups[ni];
      if (ng?.root?.visible && ng.root.rotation.x > -0.5) activeHostiles.push(ng.root.position);
    }
    if (D.isDemo && D.demoMeta?.slots) {
      const sm = D.demoMeta.slots[Math.floor(simTime / 20000)];
      for (const pr of sm?.demoProps || []) {
        if (simTime < pr.a || simTime > pr.b) continue;
        if (pr.shatteredAt != null && simTime >= pr.shatteredAt) continue;
        if (pr.kind !== 'wraith' && pr.kind !== 'add' && pr.kind !== 'echo' && pr.kind !== 'crystal_split') continue;
        const f = clamp((simTime - pr.a) / Math.max(1, pr.b - pr.a), 0, 1);
        activeHostiles.push({
          x: pr.xEnd != null ? pr.x + (pr.xEnd - pr.x) * f : pr.x,
          z: pr.zEnd != null ? pr.z + (pr.zEnd - pr.z) * f : pr.z,
        });
      }
    }

    const playerSlotIdx = opts.playerSlot ?? -1;
    const playerAttacking = !!opts.playerAttacking;
    for (const s of raiderSlots) {
      if (!s.actor) {
        setChildrenVisible(s.root, true);
        continue;
      }
      setChildrenVisible(s.root, false);
      if (!s.root?.visible) {
        s.actor.root.visible = false;
        continue;
      }
      const isPlayer = s.index === playerSlotIdx;
      s.actor.root.visible = true;
      s.actor.root.position.copy(s.root.position);
      const scaleVal = isPlayer ? 1.18 : 1.0;
      s.actor.root.scale.setScalar(scaleVal);
      if (s.actor.footRing) {
        s.actor.footRing.visible = !isPlayer;
        if (D.key === 2903 && !D.sim && !isPlayer) {
          let ringColor = ROLE_COLORS[s.role] || 0x4cc9ff;
          let ringOpacity = 0.48;
          let ringScale = 1.0;
          if (realm2903?.cageActive) {
            if (realm2903.innerIds.has(s.index)) {
              ringColor = 0xc084fc;
              ringOpacity = 0.85;
              ringScale = 1.2;
            } else {
              ringOpacity = 0.22;
            }
          }
          // 200% 易伤赤红警示环 & 90s 虚空淬炼紫环
          let hasVuln = false, hasTempered = false;
          for (const [dm, duid, dsp] of D.damage || []) {
            if (dm > simTime) break;
            if (duid !== s.index) continue;
            if (dsp === 1309805 && simTime - dm < 15000) hasVuln = true;
            if (dsp === 1306631 && simTime - dm < 90000) hasTempered = true;
          }
          if (hasVuln) {
            ringColor = 0xff3b30;
            ringOpacity = 0.92;
            ringScale = 1.55 + 0.18 * Math.sin(elapsedSec * 9.0);
          } else if (hasTempered && !realm2903?.cageActive) {
            ringColor = 0xc084fc;
            ringOpacity = 0.78;
            ringScale = 1.18;
          }
          s.actor.footRing.material.color.setHex(ringColor);
          s.actor.footRing.material.opacity = ringOpacity;
          s.actor.footRing.scale.setScalar(ringScale);
        }
      }
      contacts.place(s.root.position, 1.42 * scaleVal);

      const isDead = Math.abs(s.root.rotation.z) > 0.7;
      if (isPlayer) {
        s.actor.smoothYaw = s.root.rotation.y;
        s.actor.smoothSpeed = (opts.heroSpeed || 0) * 8.0;
      } else {
        const poseSpd = (opts.poses?.[s.index]?.speed || 0) * 6.95;
        if (simJumped || explicitPaused) {
          s.actor.smoothSpeed = explicitPaused ? s.actor.smoothSpeed * Math.exp(-realDt * 20) : (poseSpd > 0.45 ? poseSpd : 0);
          s.actor.isRunning = !explicitPaused && s.actor.smoothSpeed > 0.50;
          if (simJumped) s.actor.lastMoveYaw = null;
          if (simJumped) s.actor.smoothYaw = s.root.rotation.y;
        } else {
          if (simDeltaMs > 0.5 && s.actor.hasLast) {
            const mdx = s.root.position.x - s.actor.lastPos.x;
            const mdz = s.root.position.z - s.actor.lastPos.z;
            const d = Math.hypot(mdx, mdz);
            if (d < 14) {
              const worldSpd = d / simDtSec;
              const targetSpd = clamp(Math.max(worldSpd, poseSpd * 0.9) * Math.min(1.0, playRateRatio), 0, 14);
              const alpha = targetSpd > s.actor.smoothSpeed ? 0.52 : 0.30;
              s.actor.smoothSpeed += (targetSpd - s.actor.smoothSpeed) * alpha;
              if (d > 0.012) s.actor.lastMoveYaw = Math.atan2(mdx, mdz);
            } else {
              s.actor.smoothSpeed = 0;
              s.actor.lastMoveYaw = null;
            }
          } else if (simPaused) {
            s.actor.smoothSpeed *= Math.exp(-realDt * 16);
          } else if (poseSpd > 0.55) {
            s.actor.smoothSpeed += (poseSpd * Math.min(1.0, playRateRatio) - s.actor.smoothSpeed) * 0.25;
          }
        }
        if (s.actor.isRunning) { if (s.actor.smoothSpeed < 0.22 || explicitPaused) s.actor.isRunning = false; }
        else { if (s.actor.smoothSpeed > 0.60 && !explicitPaused) s.actor.isRunning = true; }
        const tYaw = (s.actor.isRunning && s.actor.lastMoveYaw !== null)
          ? s.actor.lastMoveYaw
          : s.root.rotation.y;
        s.actor.smoothYaw = (s.actor.smoothYaw === null || simJumped)
          ? tYaw
          : s.actor.smoothYaw + wrapAngle(tYaw, s.actor.smoothYaw) * yawLerp;
      }
      s.actor.root.rotation.y = s.actor.smoothYaw;
      s.actor.lastPos.copy(s.root.position);
      s.actor.hasLast = true;

      s.actor.tickOneShot(elapsedSec);
      if (isDead) {
        s.actor.isRunning = false;
        s.actor.setAnim('Death', elapsedSec, true, 1.0);
        s.actor.model.scale.setScalar(s.actor.baseScale);
      } else {
        if (isPlayer) {
          if (s.actor.isRunning) { if (s.actor.smoothSpeed < 0.45) s.actor.isRunning = false; }
          else { if (s.actor.smoothSpeed > 0.75) s.actor.isRunning = true; }
        }
        if (s.actor.isRunning) {
          const runRate = clamp(0.58 + s.actor.smoothSpeed * 0.12, 0.62, 1.45);
          s.actor.setAnim('Run', elapsedSec, false, runRate);
        } else if (explicitPaused || (isPlayer && !playerAttacking)) {
          s.actor.setAnim('Stand', elapsedSec, false, 1.0);
        } else if (s.role <= 1) {
          // 坦克/近战在有效攻击距离内按完整单次挥击节奏连贯出招，绝不中途打断或生硬跳回待机
          const dBoss = bossGrounded ? Math.hypot(s.root.position.x - bossPos3.x, s.root.position.z - bossPos3.z) : Infinity;
          let inMelee = dBoss <= bossMeleeReach;
          if (!inMelee && activeHostiles.length) {
            for (const hp of activeHostiles) {
              if (Math.hypot(s.root.position.x - hp.x, s.root.position.z - hp.z) <= 6.2) { inMelee = true; break; }
            }
          }
          if (inMelee) {
            if (s.actor.nextActionAt < 0) s.actor.nextActionAt = elapsedSec + ((s.index * 0.31) % 1.15);
            if (elapsedSec >= s.actor.nextActionAt) {
              const rate = 0.88 + (s.index % 3) * 0.08;
              const clipDur = (s.actor.clipDurs?.Attack || 1.0) / rate;
              s.actor.triggerOneShot('Attack', 'Stand', elapsedSec, rate);
              s.actor.nextActionAt = elapsedSec + clipDur + 0.18 + (s.index % 3) * 0.09;
              meleeHit = true;
              const yaw = s.actor.smoothYaw || 0;
              combatVfx.spawnSlash(
                s.root.position.x + Math.sin(yaw) * 0.9, 1.35, s.root.position.z + Math.cos(yaw) * 0.9,
                yaw, s.role === 0 ? 2.45 : 2.15, HERO_SLASH_COLORS[s.hKey] || 0x7be8ff, 0.32, 0.22
              );
            } else {
              s.actor.setAnim('Stand', elapsedSec, false, 1.0);
            }
          } else {
            s.actor.setAnim('Stand', elapsedSec, false, 1.0);
          }
        } else {
          // 远程/治疗持续无缝 CastReady 蓄力，周期性完整演完一次 Cast/Attack 并发射弹道，平滑回落 CastReady
          const dBoss = bossAlive ? Math.hypot(s.root.position.x - bossPos3.x, s.root.position.z - bossPos3.z) : Infinity;
          const inRange = dBoss <= 52 || activeHostiles.length > 0;
          if (inRange) {
            if (s.actor.nextActionAt < 0) s.actor.nextActionAt = elapsedSec + 0.65 + ((s.index * 0.43) % 1.6);
            if (elapsedSec >= s.actor.nextActionAt) {
              const releaseAnim = s.hKey === 'alleria' ? 'Attack' : 'Cast';
              const rate = 0.92 + (s.index % 3) * 0.06;
              const clipDur = (s.actor.clipDurs?.[releaseAnim] || 1.0) / rate;
              s.actor.triggerOneShot(releaseAnim, 'CastReady', elapsedSec, rate);
              s.actor.nextActionAt = elapsedSec + clipDur + 1.15 + (s.index % 3) * 0.24;
              const isHeal = s.role === 3;
              if (isHeal) healHit = true;
              else meleeHit = true;
              const tankSlot = isHeal ? raiderSlots.find(r => r.role === 0 && r.root?.visible) : null;
              const tx = tankSlot ? tankSlot.root.position.x : (bossPos3?.x ?? 0);
              const tz = tankSlot ? tankSlot.root.position.z : (bossPos3?.z ?? 0);
              const ty = tankSlot ? 1.5 : Math.min(4.6, (bossActor?.targetHeight || 9) * 0.44);
              combatVfx.spawnBolt(
                s.root.position.x, 1.65, s.root.position.z,
                tx, ty, tz, HERO_BOLT_COLORS[s.hKey] || 0xb084ff, 0.44
              );
            } else {
              s.actor.setAnim('CastReady', elapsedSec, false, 1.0);
            }
          } else {
            s.actor.setAnim('Stand', elapsedSec, false, 1.0);
          }
        }
        // 细腻呼吸与战斗重心微晃，彻底消除 Stand 帧幅极小模型（图拉扬/泰兰德/瓦莉拉等）的静止塑料感
        const breath = 1 + 0.015 * Math.sin(elapsedSec * 2.9 + s.index * 1.17);
        s.actor.model.scale.set(s.actor.baseScale, s.actor.baseScale * breath, s.actor.baseScale);
      }
      s.actor.mixer.update(isPlayer ? realDt : animDt);
    }

    // 同步 2905 泰坦火炮朝向与微幅充能脉动
    for (let ci = 0; ci < cannonActors.length; ci++) {
      const c = cannonActors[ci];
      if (c.entry.barrel) c.root.rotation.y = c.entry.barrel.rotation.y;
      c.root.position.y = 0.2 + 0.06 * Math.sin(elapsedSec * 2.5 + ci * 1.4);
    }

    if (opts.target && opts.target.kind === 'npc' && opts.target.index === 0 && bossNpc?.root) {
      opts.target = { ...opts.target, yaw: bossNpc.root.rotation.y };
    }
    contacts.mesh.instanceMatrix.needsUpdate = true;
    targetRing.update(opts.target);
    playerRing.update(opts.player);
    return { impactTriggered, castStarted, meleeHit, healHit };
  }

  function pickUnit(ndcX, ndcY, camera) {
    let best = null;
    let bestDist = 0.09; // NDC 命中半径
    const consider = (kind, index, label, role, pos, height, yaw, radius, hostile) => {
      projVec.set(pos.x, pos.y + height * 0.45, pos.z).project(camera);
      if (projVec.z < -1 || projVec.z > 1) return;
      const d = Math.hypot(projVec.x - ndcX, projVec.y - ndcY);
      const limit = kind === 'npc' ? 0.13 : 0.075;
      if (d < limit && d < bestDist) {
        bestDist = d;
        best = { kind, index, label, role, pos, yaw, radius, hostile };
      }
    };
    for (const g of npcGroups) {
      if (!g.root?.visible) continue;
      const actor = npcAssignment.get(g.index);
      const h = actor?.targetHeight || (g.index === 0 ? 11 : 4.2);
      const r = actor?.ringRadius || (g.index === 0 ? 4.2 : 2.1);
      consider('npc', g.index, g.label || D.name, -1, g.root.position, h, g.root.rotation.y, r, true);
    }
    for (const s of raiderSlots) {
      if (!s.root?.visible) continue;
      consider('raider', s.index, `队员 ${s.index}`, s.role, s.root.position, 2.4, s.root.rotation.y, 1.45, false);
    }
    return best;
  }

  function getNpcRadius(index) {
    const actor = npcAssignment.get(index);
    if (actor) return actor.ringRadius;
    const g = npcGroups.find(item => item.index === index);
    const mk = modelKeyForLabel(cfg, index, g?.label);
    const mdef = cfg.models[mk];
    return clamp((mdef?.h || (index === 0 ? 12 : 4)) * 0.34, 1.5, 5.4);
  }

  function getBossHeight() {
    const actor = npcAssignment.get(0);
    if (actor) return actor.targetHeight;
    const mdef = cfg.models[cfg.bossModel] || Object.values(cfg.models)[0];
    return mdef?.h || 10;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    enabled = false;
    lighting.enable(false);
    lighting.dispose();
    arenaVista.dispose();
    combatVfx.dispose();
    burstScorch.dispose();
    bossSigVfx?.dispose();
    contacts.mesh.dispose();
    renderer.toneMapping = origToneMapping;
    renderer.toneMappingExposure = origExposure;
    for (const upg of zoneUpgrades) upg.setReal3d(false);
    mechVfx.dispose();
    glowTex.dispose();
    for (const a of createdActors) a.mixer.stopAllAction();
    scene.remove(skinRoot);
    const resources = new Set();
    skinRoot.traverse(o => {
      if (o.geometry) resources.add(o.geometry);
      for (const m of [o.material].flat()) {
        if (!m || resources.has(m)) continue;
        resources.add(m);
        for (const v of Object.values(m)) if (v?.isTexture) resources.add(v);
      }
    });
    resources.add(ringGeo);
    for (const r of resources) r.dispose();
  }

  return {
    get enabled() { return enabled; },
    readyAll,
    setEnabled(val) {
      enabled = !!val;
      applyModeState();
    },
    sync,
    pickUnit,
    getNpcRadius,
    getBossHeight,
    dispose,
  };
}
