// 12.2 实景 3D 渲染管线升级：PMREM 棚拍环境光（IBL）、程序化宇宙/泰坦天球、
// 零依赖双级 HDR 泛光（Bloom）后处理，以及自适应帧率画质降级控制器。
import * as THREE from '../three.module.min.js';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

const FULLSCREEN_VERT = `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = vec4(position.xy, 0.0, 1.0);
}
`;

const BRIGHT_FRAG = `
uniform sampler2D tDiffuse;
uniform float uThreshold;
uniform float uKnee;
varying vec2 vUv;
void main() {
  vec3 c = texture2D(tDiffuse, vUv).rgb;
  float br = max(c.r, max(c.g, c.b));
  float soft = clamp(br - uThreshold + uKnee, 0.0, 2.0 * uKnee);
  soft = (soft * soft) / max(0.0001, 4.0 * uKnee);
  float contrib = max(soft, br - uThreshold) / max(br, 0.0001);
  gl_FragColor = vec4(min(c * contrib, vec3(6.0)), 1.0);
}
`;

const BLUR_FRAG = `
uniform sampler2D tDiffuse;
uniform vec2 uDir;
varying vec2 vUv;
void main() {
  vec3 sum = texture2D(tDiffuse, vUv).rgb * 0.2270270270;
  sum += texture2D(tDiffuse, vUv + uDir * 1.3846153846).rgb * 0.3162162162;
  sum += texture2D(tDiffuse, vUv - uDir * 1.3846153846).rgb * 0.3162162162;
  sum += texture2D(tDiffuse, vUv + uDir * 3.2307692308).rgb * 0.0702702703;
  sum += texture2D(tDiffuse, vUv - uDir * 3.2307692308).rgb * 0.0702702703;
  gl_FragColor = vec4(sum, 1.0);
}
`;

const COMPOSITE_FRAG = `
uniform sampler2D tScene;
uniform sampler2D tBloom1;
uniform sampler2D tBloom2;
uniform float uBloomStrength;
uniform float uExposure;
uniform float uVignette;
varying vec2 vUv;

vec3 acesFilm(vec3 x) {
  const float a = 2.51;
  const float b = 0.03;
  const float c = 2.43;
  const float d = 0.59;
  const float e = 0.14;
  return clamp((x * (a * x + b)) / (x * (c * x + d) + e), 0.0, 1.0);
}

void main() {
  vec3 base = texture2D(tScene, vUv).rgb;
  vec3 b1 = texture2D(tBloom1, vUv).rgb;
  vec3 b2 = texture2D(tBloom2, vUv).rgb;
  vec3 col = base + (b1 * 0.56 + b2 * 0.44) * uBloomStrength;
  vec2 d = vUv - 0.5;
  float vig = 1.0 - dot(d, d) * uVignette;
  col *= clamp(vig, 0.78, 1.0);
  col = acesFilm(col * uExposure);
  col = pow(max(col, vec3(0.0)), vec3(1.0 / 2.2));
  gl_FragColor = vec4(col, 1.0);
}
`;

const SKY_VERT = `
varying vec3 vDir;
void main() {
  vDir = normalize(position);
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

const SKY_FRAG = `
uniform float uTime;
uniform vec3 uZenith;
uniform vec3 uHorizon;
uniform vec3 uAccent;
uniform vec3 uAccent2;
uniform float uMode; // 0 = cosmic/worldcore, 1 = forge/molten, 2 = titan/crystal
uniform float uPlanet; // 1.0 for 2909 Xal'atath Worldcore Azeroth horizon
varying vec3 vDir;

float hash21(vec2 p) {
  p = fract(p * vec2(127.1, 311.7));
  p += dot(p, p + 34.345);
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
float fbm(vec2 p) {
  float s = 0.0, a = 0.52;
  for (int i = 0; i < 4; i++) {
    s += a * vnoise(p);
    p = mat2(1.6, 1.2, -1.2, 1.6) * p + vec2(0.17, -0.11);
    a *= 0.5;
  }
  return s;
}

void main() {
  vec3 dir = normalize(vDir);
  float elev = dir.y;
  float az = atan(dir.z, dir.x);
  vec2 skyUv = vec2(az / 3.14159265 * 2.4, elev * 3.0);

  // 基础天顶-地平线深空渐变（严格控制在 HDR Bloom 阈值以下，保留深邃宇宙质感）
  float hBand = exp(-abs(elev + 0.02) * 5.2);
  vec3 col = mix(uZenith, uHorizon, clamp(hBand * 0.82 + smoothstep(0.42, -0.22, elev) * 0.25, 0.0, 1.0));

  // 多层流转星云 / 穹顶能量雾
  float n1 = fbm(skyUv * 1.55 + vec2(uTime * 0.008, -uTime * 0.005));
  float n2 = fbm(skyUv * 3.1 - vec2(uTime * 0.012, uTime * 0.007) + vec2(n1 * 1.35));
  float neb = smoothstep(0.40, 0.86, n1 * 0.62 + n2 * 0.52);
  float bandMask = smoothstep(-0.18, 0.14, elev) * smoothstep(0.88, 0.14, elev);
  col += uAccent * neb * bandMask * 0.34;
  col += uAccent2 * smoothstep(0.50, 0.88, n2) * bandMask * 0.24;

  if (uMode < 0.5) {
    // 双层宇宙星空：细密微星 + 稀疏亮星（清晰点状闪烁）
    vec2 cell1 = floor(skyUv * vec2(74.0, 44.0));
    vec2 loc1 = fract(skyUv * vec2(74.0, 44.0)) - 0.5;
    float r1 = hash21(cell1);
    float s1 = step(0.955, r1) * smoothstep(-0.04, 0.16, elev) * exp(-dot(loc1, loc1) * 58.0);
    float tw1 = 0.65 + 0.35 * sin(uTime * (1.8 + r1 * 3.5) + r1 * 40.0);
    col += mix(vec3(0.82, 0.90, 1.0), uAccent + 0.35, fract(r1 * 17.3)) * s1 * tw1 * 0.95;

    vec2 cell2 = floor(skyUv * vec2(28.0, 18.0) + 7.3);
    vec2 loc2 = fract(skyUv * vec2(28.0, 18.0) + 7.3) - 0.5;
    float r2 = hash21(cell2);
    float s2 = step(0.972, r2) * smoothstep(0.02, 0.22, elev) * exp(-dot(loc2, loc2) * 72.0);
    col += vec3(1.0, 0.96, 0.90) * s2 * 1.15;

    // 2909 萨拉塔斯专属：左上方世界之核艾泽拉斯行星弧线 + 克制金色大气日珥（不泛白）
    if (uPlanet > 0.5) {
      vec3 pCenter = normalize(vec3(-0.48, -0.44, -0.76));
      float d = acos(clamp(dot(dir, pCenter), -1.0, 1.0));
      float planetBody = 1.0 - smoothstep(0.56, 0.585, d);
      float limb = exp(-abs(d - 0.575) * 34.0);
      vec3 sunPos = normalize(vec3(-0.44, 0.08, -0.89));
      float sunCos = max(0.0, dot(dir, sunPos));
      float flare = pow(sunCos, 54.0) * 1.25 + pow(sunCos, 16.0) * 0.22;
      float cloud = fbm(skyUv * 5.2 + vec2(uTime * 0.004, 0.0));
      vec3 surface = mix(vec3(0.04, 0.09, 0.20), vec3(0.24, 0.36, 0.54), cloud) * (0.35 + 0.75 * pow(sunCos, 3.0));
      col = mix(col, surface, planetBody * smoothstep(-0.22, 0.04, elev));
      col += mix(vec3(1.0, 0.76, 0.38), uAccent, 0.32) * limb * (0.32 + 0.85 * pow(sunCos, 4.0)) * smoothstep(-0.14, 0.03, elev);
      col += vec3(1.0, 0.82, 0.48) * flare * smoothstep(-0.08, 0.14, elev);
    }
  } else if (uMode < 1.5) {
    // 熔炉/齿轮堡：炙热熔岩地平线与上升余烬
    float emberGlow = exp(-max(0.0, elev + 0.04) * 5.8) * (0.55 + 0.35 * n2);
    col += uAccent * emberGlow * 0.52;
    vec2 ec = floor(skyUv * vec2(32.0, 22.0) + vec2(0.0, -uTime * 0.6));
    vec2 el = fract(skyUv * vec2(32.0, 22.0) + vec2(0.0, -uTime * 0.6)) - 0.5;
    float er = hash21(ec);
    float spark = step(0.955, er) * exp(-dot(el, el) * 38.0) * smoothstep(-0.05, 0.25, elev) * smoothstep(0.65, 0.15, elev);
    col += vec3(1.0, 0.72, 0.32) * spark * 1.1;
  } else if (uMode < 2.5) {
    // 泰坦圣殿/晶窟：深邃圣光穹顶射线与远景晶芒
    float rays = pow(max(0.0, sin(az * 6.0 + n1 * 2.2)), 6.0) * smoothstep(-0.06, 0.18, elev) * smoothstep(0.75, 0.12, elev);
    col += mix(uAccent, uAccent2, 0.5) * rays * 0.28;
  } else {
    // 12.1 烈毒之渊/地下洞窟：幽暗翠绿地底溶洞穹顶与漂浮毒孢微光
    float glowBand = exp(-max(0.0, elev + 0.05) * 4.8) * (0.55 + 0.45 * n2);
    col += uAccent * glowBand * 0.36;
    vec2 sc = floor(skyUv * vec2(36.0, 24.0) + vec2(0.0, -uTime * 0.25));
    vec2 sl = fract(skyUv * vec2(36.0, 24.0) + vec2(0.0, -uTime * 0.25)) - 0.5;
    float sr = hash21(sc);
    float spore = step(0.962, sr) * exp(-dot(sl, sl) * 42.0) * smoothstep(-0.04, 0.24, elev) * smoothstep(0.68, 0.12, elev);
    col += mix(uAccent, vec3(0.78, 1.0, 0.62), 0.45) * spore * 0.95;
  }

  // 下半球深渊过渡（让场地边缘悬空感自然融入深渊）
  float abyss = smoothstep(0.02, -0.45, elev);
  col = mix(col, uZenith * 0.32, abyss * 0.85);
  gl_FragColor = vec4(col, 1.0);
}
`;

/**
 * 构建虚拟棚拍 IBL 环境光贴图（零网络请求），让盔甲、武器、泰坦石雕呈现真实金属与冷暖边缘高光。
 */
export function createStudioEnvironment(renderer, cfg) {
  const pmrem = new THREE.PMREMGenerator(renderer);
  pmrem.compileEquirectangularShader();
  const envScene = new THREE.Scene();
  const accent = new THREE.Color(cfg.rimColor || 0x9b7cff);
  const haze = new THREE.Color(cfg.haze || 0x302648);
  const cool = accent.clone().lerp(new THREE.Color(0x6bb8ff), 0.48);
  const warm = new THREE.Color(0xffe4b8);

  const disposables = [];
  const addLightCard = (geo, color, intensity, x, y, z, lookAtOrigin = false) => {
    const mat = new THREE.MeshBasicMaterial({
      color: color.clone().multiplyScalar(intensity),
      side: THREE.DoubleSide,
    });
    const m = new THREE.Mesh(geo, mat);
    m.position.set(x, y, z);
    if (lookAtOrigin) m.lookAt(0, 0, 0);
    envScene.add(m);
    disposables.push(geo, mat);
    return m;
  };

  // 深色包裹棚底 + 顶棚主软箱 + 地面微反光 + 8 盏环形冷暖轮廓灯
  addLightCard(new THREE.SphereGeometry(22, 20, 12), haze.clone().multiplyScalar(0.38), 1.0, 0, 0, 0);
  addLightCard(new THREE.CircleGeometry(7, 24), warm, 8.2, 4, 15, 5, true);
  addLightCard(new THREE.CircleGeometry(9, 24), haze.clone().lerp(accent, 0.35), 1.5, 0, -10, 0, true);
  for (let i = 0; i < 8; i++) {
    const ang = (i / 8) * Math.PI * 2;
    const c = i % 2 === 0 ? accent : cool;
    addLightCard(new THREE.SphereGeometry(1.1, 10, 8), c, 5.4, Math.sin(ang) * 14, 2.2, Math.cos(ang) * 14);
  }

  const rt = pmrem.fromScene(envScene, 0.035);
  pmrem.dispose();
  for (const d of disposables) d.dispose();

  return {
    texture: rt.texture,
    dispose() {
      rt.dispose();
    },
  };
}

/**
 * 构建程序化 3D 天空穹顶（星空 / 星云 / 艾泽拉斯地平线 / 熔炉余烬 / 泰坦圣光），低视角不再面对纯色灰墙。
 */
export function createCosmicSkyDome(bossKey, cfg, timeUniform) {
  const accent = new THREE.Color(cfg.rimColor || 0xa678ff);
  const haze = new THREE.Color(cfg.haze || 0x2c2044);
  let mode = 0;
  if (bossKey < 200) mode = 3;
  else if (bossKey === 2904 || bossKey === 2910) mode = 1;
  else if (bossKey === 2902 || bossKey === 2905 || bossKey === 2907) mode = 2;

  const zenith = mode === 0
    ? new THREE.Color(0x04020d)
    : mode === 1
      ? new THREE.Color(0x100605)
      : mode === 2
        ? new THREE.Color(0x050e1c)
        : new THREE.Color(0x05110e);
  const horizon = mode === 0
    ? haze.clone().multiplyScalar(0.36).lerp(new THREE.Color(0x180a30), 0.55)
    : mode === 1
      ? new THREE.Color(0x3c160b)
      : mode === 2
        ? haze.clone().multiplyScalar(0.45)
        : haze.clone().multiplyScalar(0.42).lerp(new THREE.Color(0x102820), 0.5);
  const accent2 = mode === 0
    ? new THREE.Color(0x3a6ce8)
    : mode === 1
      ? new THREE.Color(0xff9a38)
      : mode === 2
        ? new THREE.Color(0xdcb466)
        : new THREE.Color(0x6bf0a8);

  const geo = new THREE.SphereGeometry(420, 32, 20);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform,
      uZenith: { value: zenith },
      uHorizon: { value: horizon },
      uAccent: { value: accent },
      uAccent2: { value: accent2 },
      uMode: { value: mode },
      uPlanet: { value: (bossKey === 2909 || bossKey === 2903 || bossKey === 2906 || bossKey === 2908) ? 1.0 : 0.0 },
    },
    vertexShader: SKY_VERT,
    fragmentShader: SKY_FRAG,
    side: THREE.BackSide,
    depthWrite: false,
    fog: false,
    toneMapped: true,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = 'ptr-cosmic-sky-dome';
  mesh.frustumCulled = false;
  mesh.renderOrder = -20;
  return {
    mesh,
    sync(camera) {
      if (camera) mesh.position.copy(camera.position);
    },
    dispose() {
      geo.dispose();
      mat.dispose();
    },
  };
}

/**
 * 零依赖双级 HDR Bloom 合成器：保留实景 HDR 高光晕染与 ACES 色调映射，支持一键直通降级。
 */
export function createHdrBloomComposer(renderer) {
  const isWebGL2 = renderer.capabilities.isWebGL2;
  const hasHalfFloat = isWebGL2 || renderer.extensions.has('OES_texture_half_float');
  const rtType = hasHalfFloat ? THREE.HalfFloatType : THREE.UnsignedByteType;

  const makeRT = (w, h, withDepth = false, msaa = 0) => new THREE.WebGLRenderTarget(
    Math.max(2, Math.round(w)),
    Math.max(2, Math.round(h)),
    {
      type: rtType,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
      depthBuffer: withDepth,
      stencilBuffer: false,
      samples: isWebGL2 ? msaa : 0,
    }
  );

  let width = 1280, height = 720, dpr = 1;
  let sceneRT = makeRT(width, height, true, 4);
  let brightRT = makeRT(width / 2, height / 2);
  let blur1A = makeRT(width / 4, height / 4);
  let blur1B = makeRT(width / 4, height / 4);
  let blur2A = makeRT(width / 8, height / 8);
  let blur2B = makeRT(width / 8, height / 8);

  const quadGeo = new THREE.BufferGeometry();
  quadGeo.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 3, -1, 0, -1, 3, 0], 3));
  quadGeo.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
  const postCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);

  const brightMat = new THREE.ShaderMaterial({
    uniforms: { tDiffuse: { value: null }, uThreshold: { value: 0.86 }, uKnee: { value: 0.32 } },
    vertexShader: FULLSCREEN_VERT, fragmentShader: BRIGHT_FRAG, depthTest: false, depthWrite: false, toneMapped: false,
  });
  const blurMat = new THREE.ShaderMaterial({
    uniforms: { tDiffuse: { value: null }, uDir: { value: new THREE.Vector2(1, 0) } },
    vertexShader: FULLSCREEN_VERT, fragmentShader: BLUR_FRAG, depthTest: false, depthWrite: false, toneMapped: false,
  });
  const compMat = new THREE.ShaderMaterial({
    uniforms: {
      tScene: { value: null },
      tBloom1: { value: null },
      tBloom2: { value: null },
      uBloomStrength: { value: 0.34 },
      uExposure: { value: 1.06 },
      uVignette: { value: 0.22 },
    },
    vertexShader: FULLSCREEN_VERT, fragmentShader: COMPOSITE_FRAG, depthTest: false, depthWrite: false, toneMapped: false,
  });

  const quad = new THREE.Mesh(quadGeo, brightMat);
  quad.frustumCulled = false;
  const postScene = new THREE.Scene();
  postScene.add(quad);

  function setSize(w, h, nextDpr = 1) {
    const rw = Math.max(2, Math.round(w * nextDpr));
    const rh = Math.max(2, Math.round(h * nextDpr));
    if (rw === Math.round(width * dpr) && rh === Math.round(height * dpr)) return;
    width = w; height = h; dpr = nextDpr;
    sceneRT.setSize(rw, rh);
    brightRT.setSize(Math.max(2, Math.round(rw / 2)), Math.max(2, Math.round(rh / 2)));
    blur1A.setSize(Math.max(2, Math.round(rw / 4)), Math.max(2, Math.round(rh / 4)));
    blur1B.setSize(Math.max(2, Math.round(rw / 4)), Math.max(2, Math.round(rh / 4)));
    blur2A.setSize(Math.max(2, Math.round(rw / 8)), Math.max(2, Math.round(rh / 8)));
    blur2B.setSize(Math.max(2, Math.round(rw / 8)), Math.max(2, Math.round(rh / 8)));
  }

  function runPass(mat, target) {
    quad.material = mat;
    renderer.setRenderTarget(target);
    renderer.render(postScene, postCam);
  }

  function render(scene, camera, { bloom = true, bloomStrength = 0.34, exposure = 1.06 } = {}) {
    if (!bloom) {
      renderer.setRenderTarget(null);
      renderer.render(scene, camera);
      return;
    }
    const prevTone = renderer.toneMapping;
    const prevExp = renderer.toneMappingExposure;
    renderer.toneMapping = THREE.NoToneMapping;
    renderer.setRenderTarget(sceneRT);
    renderer.clear();
    renderer.render(scene, camera);

    brightMat.uniforms.tDiffuse.value = sceneRT.texture;
    runPass(brightMat, brightRT);

    blurMat.uniforms.tDiffuse.value = brightRT.texture;
    blurMat.uniforms.uDir.value.set(1.0 / blur1A.width, 0);
    runPass(blurMat, blur1A);
    blurMat.uniforms.tDiffuse.value = blur1A.texture;
    blurMat.uniforms.uDir.value.set(0, 1.0 / blur1B.height);
    runPass(blurMat, blur1B);

    blurMat.uniforms.tDiffuse.value = blur1B.texture;
    blurMat.uniforms.uDir.value.set(1.35 / blur2A.width, 0);
    runPass(blurMat, blur2A);
    blurMat.uniforms.tDiffuse.value = blur2A.texture;
    blurMat.uniforms.uDir.value.set(0, 1.35 / blur2B.height);
    runPass(blurMat, blur2B);

    compMat.uniforms.tScene.value = sceneRT.texture;
    compMat.uniforms.tBloom1.value = blur1B.texture;
    compMat.uniforms.tBloom2.value = blur2B.texture;
    compMat.uniforms.uBloomStrength.value = bloomStrength;
    compMat.uniforms.uExposure.value = exposure;
    runPass(compMat, null);

    renderer.toneMapping = prevTone;
    renderer.toneMappingExposure = prevExp;
  }

  function dispose() {
    sceneRT.dispose();
    brightRT.dispose();
    blur1A.dispose();
    blur1B.dispose();
    blur2A.dispose();
    blur2B.dispose();
    quadGeo.dispose();
    brightMat.dispose();
    blurMat.dispose();
    compMat.dispose();
  }

  return { setSize, render, dispose };
}

/**
 * 借鉴实战模拟器 4 档自适应画质：低帧自动关闭 Bloom/阴影，流畅后平滑恢复。
 */
export function createAdaptiveQuality({ initialTier = 2, locked = false } = {}) {
  // tier 2: Bloom + 实时阴影 + 凹凸细节
  // tier 1: 实时阴影 + 凹凸细节（无 Bloom）
  // tier 0: 轻量阴影关闭（保留 IBL + 脚底贴花）
  let tier = clamp(initialTier, 0, 2);
  let emaMs = 16.6;
  let sampleCount = 0;
  let fastStreak = 0;

  return {
    get tier() { return tier; },
    get bloom() { return tier >= 2; },
    get shadows() { return tier >= 1; },
    sample(frameMs) {
      if (locked || !(frameMs > 0) || frameMs > 120) return false;
      emaMs = emaMs * 0.94 + Math.min(frameMs, 50) * 0.06;
      sampleCount++;
      if (emaMs < 16.5) fastStreak++;
      else fastStreak = 0;
      if (sampleCount > 75 && emaMs > 24.0 && tier > 0) {
        tier--;
        sampleCount = 0;
        fastStreak = 0;
        emaMs = 16.6;
        return true;
      }
      if (tier < 2 && fastStreak >= 240) {
        tier++;
        sampleCount = 0;
        fastStreak = 0;
        emaMs = 16.6;
        return true;
      }
      return false;
    },
  };
}

const VISTA_RING_FRAG = `
uniform vec3 uColor;
uniform float uTime;
uniform float uOpacity;
varying vec2 vUv;
void main() {
  float a = vUv.x * 6.2831853 * 16.0;
  float dashes = smoothstep(0.15, 0.55, sin(a + uTime * 0.65) * 0.5 + 0.5);
  float ticks = smoothstep(0.72, 0.95, sin(a * 3.0 - uTime * 0.35) * 0.5 + 0.5);
  float edge = 1.0 - abs(vUv.y - 0.5) * 2.0;
  float band = smoothstep(0.0, 0.32, edge);
  float core = smoothstep(0.55, 0.95, edge);
  vec3 col = uColor * (0.75 + 0.85 * core + 0.65 * ticks);
  float alpha = band * (0.28 + 0.52 * dashes + 0.30 * ticks) * uOpacity;
  gl_FragColor = vec4(col, alpha);
}
`;

/**
 * 远景 3D 建筑群与星环（位于战斗场地外围 1.7×–3.0× 半径处）：
 * 为「魔兽过肩」低视角提供泰坦巨构、悬浮石桥、符文星环与尖塔剪影，不干扰战区内任何机制。
 */
export function createArenaVista(bossKey, cfg, arenaRadius = 52, timeUniform) {
  const root = new THREE.Group();
  root.name = 'ptr-arena-vista';
  const rBase = Math.max(46, arenaRadius);
  const accent = new THREE.Color(cfg.rimColor || 0xa678ff);
  const isForge = bossKey === 2904 || bossKey === 2910;
  const isCavern = bossKey < 200 || bossKey === 3379;
  const isCosmic = bossKey === 2909 || bossKey === 2903 || bossKey === 2906 || bossKey === 2908 || bossKey === 3513;

  const metalMat = new THREE.MeshStandardMaterial({
    color: isForge ? 0x5c3c2e : isCosmic ? 0x9c7b48 : isCavern ? 0x627468 : 0x7e8a9c,
    roughness: 0.36,
    metalness: 0.72,
    envMapIntensity: 1.25,
  });
  const darkStoneMat = new THREE.MeshStandardMaterial({
    color: isForge ? 0x261714 : isCosmic ? 0x231a34 : isCavern ? 0x16221e : 0x1a2738,
    roughness: 0.68,
    metalness: 0.28,
    envMapIntensity: 0.85,
  });
  const crystalCol = accent.clone().lerp(new THREE.Color(0xffe09c), isCosmic ? 0.32 : 0.22).getHex();
  const runeCrystalMat = createCrystalVeinMaterial(crystalCol, timeUniform, { emissiveBoost: 1.05 });
  const runeRingMat = createRunicAuraRingMaterial(crystalCol, timeUniform, 0.84);

  const disposables = [metalMat, darkStoneMat, runeCrystalMat, runeRingMat];

  // 1) 远景低矮泰坦/神庙浮空拱环与阶梯方尖柱（沉在深渊外缘地平线附近，绝不突兀遮挡上半屏星空与 HUD）
  const buildObelisk = (ang, dist, baseY, scale) => {
    const g = new THREE.Group();
    const baseGeo = new THREE.CylinderGeometry(4.2 * scale, 6.2 * scale, 10 * scale, 8);
    const midGeo = new THREE.CylinderGeometry(2.6 * scale, 4.0 * scale, 14 * scale, 8);
    const capGeo = new THREE.OctahedronGeometry(2.2 * scale, 0);
    const ringGeo = new THREE.TorusGeometry(4.8 * scale, 0.28 * scale, 8, 24);
    disposables.push(baseGeo, midGeo, capGeo, ringGeo);

    const b = new THREE.Mesh(baseGeo, darkStoneMat);
    const m = new THREE.Mesh(midGeo, metalMat);
    m.position.y = 11 * scale;
    const c = new THREE.Mesh(capGeo, runeCrystalMat);
    c.position.y = 21.5 * scale;
    const halo = new THREE.Mesh(ringGeo, runeRingMat);
    halo.position.y = 17.5 * scale;
    halo.rotation.x = Math.PI * 0.5;
    g.add(b, m, c, halo);

    g.position.set(Math.sin(ang) * dist, baseY, Math.cos(ang) * dist);
    g.rotation.y = ang;
    root.add(g);
    return { g, crystal: c, halo, baseY: c.position.y };
  };

  const crystals = [];
  const count = 6;
  for (let i = 0; i < count; i++) {
    const ang = (i / count) * Math.PI * 2 + 0.52;
    // 宇宙系场地保留后方深空与艾泽拉斯行星弧线视野开阔
    if (isCosmic && Math.cos(ang) < -0.55) continue;
    const dist = rBase * (2.25 + (i % 2) * 0.45);
    const ob = buildObelisk(ang, dist, -26 + (i % 2) * 4, 0.85 + (i % 2) * 0.22);
    crystals.push({ mesh: ob.crystal, halo: ob.halo, baseY: ob.baseY, phase: i * 1.15 });
  }

  // 2) 环绕世界之核外缘的缓转双层符文星环（主要远景装饰，与宇宙/泰坦/熔炉天球浑然一体）
  const ringMat1 = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: accent.clone().lerp(new THREE.Color(0xffd782), 0.45) },
      uTime: timeUniform,
      uOpacity: { value: isCosmic ? 0.65 : 0.45 },
    },
    vertexShader: `varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: VISTA_RING_FRAG,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    side: THREE.DoubleSide,
    fog: false,
    toneMapped: false,
  });
  const ringGeo1 = new THREE.RingGeometry(rBase * 1.46, rBase * 1.54, 96, 1).rotateX(-Math.PI / 2);
  const ringGeo2 = new THREE.RingGeometry(rBase * 1.88, rBase * 1.94, 96, 1).rotateX(-Math.PI / 2);
  const ringGeo3 = new THREE.TorusGeometry(rBase * 2.18, 0.65, 8, 96);
  disposables.push(ringMat1, ringGeo1, ringGeo2, ringGeo3);

  const ring1 = new THREE.Mesh(ringGeo1, ringMat1);
  ring1.position.y = -4.2;
  ring1.rotation.z = 0.05;
  const ring2 = new THREE.Mesh(ringGeo2, ringMat1);
  ring2.position.y = 8.5;
  ring2.rotation.x = 0.12;
  ring2.rotation.z = -0.07;
  const titanArch = new THREE.Mesh(ringGeo3, metalMat);
  titanArch.position.y = -18;
  titanArch.rotation.x = Math.PI * 0.46;
  titanArch.rotation.z = 0.11;
  root.add(ring1, ring2, titanArch);

  return {
    root,
    update(elapsedSec) {
      ring1.rotation.y = elapsedSec * 0.025;
      ring2.rotation.y = -elapsedSec * 0.018;
      titanArch.rotation.z = 0.11 + Math.sin(elapsedSec * 0.12) * 0.02;
      for (const c of crystals) {
        c.mesh.position.y = c.baseY + Math.sin(elapsedSec * 1.4 + c.phase) * 0.9;
        c.mesh.rotation.y = elapsedSec * 0.8 + c.phase;
        c.halo.rotation.z = -elapsedSec * 0.6 + c.phase;
      }
    },
    dispose() {
      for (const d of disposables) d.dispose();
    },
  };
}

/**
 * 为首领 PBR 材质注入视图空间 Fresnel 边缘光，施法/重击时自动提亮并触发 HDR Bloom，
 * 确保深色首领（如萨拉塔斯）在暗色场地与深空前始终轮廓锐利。
 */
export function applyBossRimShader(material, rimColorHex, intensityUniform) {
  if (!material || material._hasBossRim) return;
  material._hasBossRim = true;
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  const rimCol = new THREE.Color(rimColorHex || 0xd378ff);
  material.customProgramCacheKey = () => key + ':boss-rim-fresnel';
  material.onBeforeCompile = (shader, renderer) => {
    original?.call(material, shader, renderer);
    shader.uniforms.uBossRimCol = { value: rimCol };
    shader.uniforms.uBossRimPow = intensityUniform;
    shader.fragmentShader =
      'uniform vec3 uBossRimCol; uniform float uBossRimPow;\n' +
      shader.fragmentShader.replace(
        '#include <emissivemap_fragment>',
        `#include <emissivemap_fragment>
        vec3 rimN = normalize(vNormal);
        vec3 rimV = normalize(vViewPosition);
        float rimF = pow(1.0 - clamp(abs(dot(rimN, rimV)), 0.0, 1.0), 2.85);
        totalEmissiveRadiance += uBossRimCol * rimF * uBossRimPow;`
      );
  };
  material.needsUpdate = true;
}

const SLASH_FRAG = `
uniform vec3 uColor;
uniform float uProg;
varying vec2 vUv;
void main() {
  // vUv.x 沿弧线扫过，vUv.y 为内外径宽度
  float head = clamp(uProg * 1.45, 0.0, 1.25);
  float tail = max(0.0, head - 0.68);
  float arcMask = smoothstep(tail, tail + 0.25, vUv.x) * (1.0 - smoothstep(head - 0.08, head + 0.04, vUv.x));
  float radial = smoothstep(0.0, 0.28, vUv.y) * smoothstep(1.0, 0.52, vUv.y);
  float edgeBright = smoothstep(0.55, 0.92, vUv.y);
  float fade = (1.0 - smoothstep(0.55, 1.0, uProg)) * smoothstep(0.0, 0.12, uProg);
  vec3 col = mix(uColor, vec3(1.0, 0.98, 0.92), edgeBright * 0.65) * 1.55;
  float alpha = arcMask * radial * fade * 0.92;
  if (alpha < 0.01) discard;
  gl_FragColor = vec4(col, alpha);
}
`;

/**
 * 轻量对象池实战打击特效：近战挥砍刀光弧、远程/治疗法术弹道与受击火花、首领重击顺劈弧。
 * 零逐帧内存分配，配合 HDR Bloom 让整场团战在静帧与动态下均充满魔兽战斗张力。
 */
export function createCombatActionVfx(glowTex) {
  const root = new THREE.Group();
  root.name = 'ptr-combat-action-vfx';

  // 1) 挥砍刀光弧对象池（14 个）
  const slashGeo = new THREE.RingGeometry(0.55, 1.0, 24, 1, -Math.PI * 0.42, Math.PI * 0.84).rotateX(-Math.PI / 2);
  const slashPool = [];
  for (let i = 0; i < 14; i++) {
    const mat = new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Color(0x66e0ff) }, uProg: { value: 1 } },
      vertexShader: `varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: SLASH_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      side: THREE.DoubleSide,
      toneMapped: false,
    });
    const mesh = new THREE.Mesh(slashGeo, mat);
    mesh.visible = false;
    mesh.renderOrder = 8;
    root.add(mesh);
    slashPool.push({ mesh, mat, active: false, age: 0, dur: 0.34, spinDir: 1, baseYaw: 0 });
  }

  // 2) 远程/治疗弹道与受击火花对象池（16 弹道 + 10 火花）
  const boltGeo = new THREE.CylinderGeometry(0.06, 0.14, 1.55, 6, 1, true).rotateX(Math.PI / 2);
  const boltPool = [];
  for (let i = 0; i < 16; i++) {
    const mat = new THREE.MeshBasicMaterial({
      color: 0xa878ff,
      transparent: true,
      opacity: 0.92,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      toneMapped: false,
    });
    const mesh = new THREE.Mesh(boltGeo, mat);
    mesh.visible = false;
    mesh.renderOrder = 9;
    const head = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: 0xffffff, transparent: true, opacity: 0.95,
      blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false,
    }));
    head.scale.setScalar(1.35);
    head.position.z = 0.65;
    mesh.add(head);
    root.add(mesh);
    boltPool.push({
      mesh, mat, headMat: head.material,
      active: false, age: 0, dur: 0.45,
      sx: 0, sy: 1.5, sz: 0, tx: 0, ty: 2.2, tz: 0, arcH: 1.2,
    });
  }

  const sparkPool = [];
  for (let i = 0; i < 10; i++) {
    const mat = new THREE.SpriteMaterial({
      map: glowTex, color: 0xffdf94, transparent: true, opacity: 0,
      blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false,
    });
    const sp = new THREE.Sprite(mat);
    sp.visible = false;
    sp.renderOrder = 9;
    root.add(sp);
    sparkPool.push({ sp, mat, active: false, age: 0, dur: 0.28, baseScale: 2.4 });
  }

  function spawnSpark(x, y, z, colorHex, scale = 2.4) {
    const item = sparkPool.find(s => !s.active) || sparkPool[0];
    item.active = true;
    item.age = 0;
    item.dur = 0.26;
    item.baseScale = scale;
    item.mat.color.setHex(colorHex).multiplyScalar(1.4);
    item.sp.position.set(x, y, z);
    item.sp.scale.setScalar(scale * 0.4);
    item.sp.visible = true;
  }

  function spawnSlash(x, y, z, yaw, radius, colorHex, dur = 0.32, tilt = 0.16) {
    const item = slashPool.find(s => !s.active) || slashPool[0];
    item.active = true;
    item.age = 0;
    item.dur = dur;
    item.baseYaw = yaw;
    item.spinDir = Math.random() > 0.5 ? 1 : -1;
    item.mat.uniforms.uColor.value.setHex(colorHex);
    item.mat.uniforms.uProg.value = 0;
    item.mesh.position.set(x, y, z);
    item.mesh.rotation.set(tilt * item.spinDir, yaw, 0.12 * item.spinDir);
    item.mesh.scale.setScalar(radius);
    item.mesh.visible = true;
  }

  function spawnBolt(sx, sy, sz, tx, ty, tz, colorHex, dur = 0.46) {
    const item = boltPool.find(b => !b.active) || boltPool[0];
    item.active = true;
    item.age = 0;
    item.dur = dur;
    item.sx = sx; item.sy = sy; item.sz = sz;
    item.tx = tx; item.ty = ty; item.tz = tz;
    const dist = Math.hypot(tx - sx, tz - sz);
    item.arcH = clamp(dist * 0.08, 0.6, 3.2);
    item.mat.color.setHex(colorHex).multiplyScalar(1.35);
    item.headMat.color.setHex(colorHex).lerp(new THREE.Color(0xffffff), 0.45).multiplyScalar(1.4);
    item.mesh.position.set(sx, sy, sz);
    item.mesh.visible = true;
  }

  function clear() {
    for (const s of slashPool) { s.active = false; s.mesh.visible = false; }
    for (const b of boltPool) { b.active = false; b.mesh.visible = false; }
    for (const k of sparkPool) { k.active = false; k.sp.visible = false; }
  }

  function update(dt) {
    for (const s of slashPool) {
      if (!s.active) continue;
      s.age += dt;
      const p = s.age / s.dur;
      if (p >= 1) {
        s.active = false;
        s.mesh.visible = false;
        continue;
      }
      s.mat.uniforms.uProg.value = p;
      s.mesh.rotation.y = s.baseYaw + (p - 0.5) * 0.55 * s.spinDir;
    }
    for (const b of boltPool) {
      if (!b.active) continue;
      b.age += dt;
      const p = b.age / b.dur;
      if (p >= 1) {
        spawnSpark(b.tx, b.ty, b.tz, b.mat.color.getHex(), 2.2);
        b.active = false;
        b.mesh.visible = false;
        continue;
      }
      const nx = b.sx + (b.tx - b.sx) * p;
      const nz = b.sz + (b.tz - b.sz) * p;
      const ny = b.sy + (b.ty - b.sy) * p + Math.sin(p * Math.PI) * b.arcH;
      const p2 = Math.min(1, p + 0.05);
      const lx = b.sx + (b.tx - b.sx) * p2;
      const lz = b.sz + (b.tz - b.sz) * p2;
      const ly = b.sy + (b.ty - b.sy) * p2 + Math.sin(p2 * Math.PI) * b.arcH;
      b.mesh.position.set(nx, ny, nz);
      b.mesh.lookAt(lx, ly, lz);
    }
    for (const k of sparkPool) {
      if (!k.active) continue;
      k.age += dt;
      const p = k.age / k.dur;
      if (p >= 1) {
        k.active = false;
        k.sp.visible = false;
        continue;
      }
      k.sp.scale.setScalar(k.baseScale * (0.45 + p * 1.1));
      k.mat.opacity = (1 - p) * 0.9;
    }
  }

  function dispose() {
    clear();
    slashGeo.dispose();
    boltGeo.dispose();
    for (const s of slashPool) s.mat.dispose();
    for (const b of boltPool) { b.mat.dispose(); b.headMat.dispose(); }
    for (const k of sparkPool) k.mat.dispose();
  }

  return { root, spawnSlash, spawnBolt, spawnSpark, clear, update, dispose };
}

// 9 位传奇英雄的精确手掌中心与前臂盾牌骨骼（由 GLB inverseBindMatrices 与动画关键帧实测校准）。
const HERO_HAND_BONES = {
  turalyon: { r: 'bone_47', rPalm: [-0.054, -0.107, 0.020], lArm: 'bone_35', lShield: [0.208, -0.162, 0.048] },
  liadrin:  { r: 'bone_44', rPalm: [-0.032, -0.104, 0.022], lArm: 'bone_33', lShield: [0.162, -0.145, 0.038] },
  arator:   { r: 'bone_54', rPalm: [-0.048, -0.113, 0.055] },
  valeera:  { r: 'bone_49', rPalm: [-0.032, -0.104, 0.022], l: 'bone_44', lPalm: [0.032, -0.104, 0.022] },
  thrall:   { r: 'bone_53', rPalm: [0.088, -0.160, 0.052] },
  khadgar:  { r: 'bone_39', rPalm: [-0.054, -0.107, 0.020] },
  alleria:  { l: 'bone_37', lPalm: [0.032, -0.104, 0.022] },
  tyrande:  { r: 'bone_47', rPalm: [-0.080, -0.057, 0.025] },
  velen:    { r: 'bone_38', rPalm: [0.030, -0.148, 0.038] },
};

function makeWeaponMat(color, metalness = 0.82, roughness = 0.28, emissive = 0x000000, emissiveIntensity = 0) {
  return new THREE.MeshStandardMaterial({
    color,
    metalness,
    roughness,
    envMapIntensity: 1.35,
    emissive,
    emissiveIntensity,
  });
}

function buildSwordMesh({ length = 1.25, width = 0.11, bladeColor = 0xdce6f5, guardColor = 0xd9a84e, glowColor = 0xffd268 }) {
  const g = new THREE.Group();
  const steel = makeWeaponMat(bladeColor, 0.88, 0.22);
  const gold = makeWeaponMat(guardColor, 0.84, 0.28);
  const grip = makeWeaponMat(0x2d1f18, 0.15, 0.85);
  const glow = new THREE.MeshBasicMaterial({ color: new THREE.Color(glowColor).multiplyScalar(1.45), toneMapped: false });

  // 握柄中心严格落在 (0,0,0)，直接契合英雄握拳掌心
  const handle = new THREE.Mesh(new THREE.CylinderGeometry(0.026, 0.030, 0.26, 8).rotateX(Math.PI * 0.5), grip);
  const pommel = new THREE.Mesh(new THREE.OctahedronGeometry(0.050, 0), gold);
  pommel.position.z = -0.15;
  const guard = new THREE.Mesh(new THREE.BoxGeometry(width * 2.8, 0.052, 0.062), gold);
  guard.position.z = 0.13;
  const blade = new THREE.Mesh(new THREE.BoxGeometry(width, 0.024, length * 0.82), steel);
  blade.position.z = 0.13 + length * 0.41;
  const tip = new THREE.Mesh(new THREE.ConeGeometry(width * 0.56, length * 0.22, 4).rotateX(Math.PI * 0.5).rotateZ(Math.PI * 0.25), steel);
  tip.scale.set(1, 0.28, 1);
  tip.position.z = 0.13 + length * 0.91;
  const fuller = new THREE.Mesh(new THREE.BoxGeometry(width * 0.28, 0.030, length * 0.72), glow);
  fuller.position.z = 0.13 + length * 0.40;

  g.add(handle, pommel, guard, blade, tip, fuller);
  g.rotation.set(-0.08, 0, 0);
  return g;
}

function buildShieldMesh({ trimColor = 0xd9a84e, faceColor = 0x223d68, crestColor = 0xffd268 }) {
  const g = new THREE.Group();
  const trim = makeWeaponMat(trimColor, 0.86, 0.26);
  const face = makeWeaponMat(faceColor, 0.55, 0.42);
  const crest = new THREE.MeshBasicMaterial({ color: new THREE.Color(crestColor).multiplyScalar(1.35), toneMapped: false });

  // 盾牌挂在左前臂外侧（+X 朝外，+Y 沿前臂长轴），挥击和奔跑时始终紧贴手臂
  const body = new THREE.Mesh(new THREE.CylinderGeometry(0.40, 0.28, 0.055, 6).rotateZ(Math.PI * 0.5), face);
  body.scale.set(1, 1.24, 0.90);
  const rim = new THREE.Mesh(new THREE.TorusGeometry(0.37, 0.042, 6, 6).rotateY(Math.PI * 0.5), trim);
  rim.scale.set(1, 1.23, 0.90);
  const boss = new THREE.Mesh(new THREE.OctahedronGeometry(0.105, 0), crest);
  boss.position.x = 0.042;
  boss.scale.set(0.45, 1.28, 0.88);

  g.add(body, rim, boss);
  g.rotation.set(0, 0.18, 0);
  return g;
}

function buildHammerMesh() {
  const g = new THREE.Group();
  const iron = makeWeaponMat(0x3a404c, 0.84, 0.34);
  const gold = makeWeaponMat(0xd4a448, 0.86, 0.28);
  const grip = makeWeaponMat(0x332218, 0.2, 0.85);
  const glow = new THREE.MeshBasicMaterial({ color: new THREE.Color(0x52d6ff).multiplyScalar(1.5), toneMapped: false });

  const haft = new THREE.Mesh(new THREE.CylinderGeometry(0.032, 0.036, 0.96, 8).rotateX(Math.PI * 0.5), grip);
  haft.position.z = 0.28;
  const pommel = new THREE.Mesh(new THREE.OctahedronGeometry(0.055, 0), gold);
  pommel.position.z = -0.21;
  const head = new THREE.Mesh(new THREE.BoxGeometry(0.28, 0.42, 0.32), iron);
  head.position.z = 0.74;
  const band = new THREE.Mesh(new THREE.BoxGeometry(0.30, 0.10, 0.34), gold);
  band.position.z = 0.74;
  const rune = new THREE.Mesh(new THREE.BoxGeometry(0.305, 0.04, 0.22), glow);
  rune.position.z = 0.74;

  g.add(haft, pommel, head, band, rune);
  g.rotation.set(-0.10, 0, 0);
  return g;
}

function buildDaggerMesh(glowHex = 0xff4568) {
  return buildSwordMesh({ length: 0.66, width: 0.072, bladeColor: 0x3b384a, guardColor: 0xc29244, glowColor: glowHex });
}

function buildStaffMesh({ shaftColor = 0x4b3628, headColor = 0xd9b056, orbColor = 0xb47cff, tall = 1.95 }) {
  const g = new THREE.Group();
  const wood = makeWeaponMat(shaftColor, 0.32, 0.68);
  const gold = makeWeaponMat(headColor, 0.86, 0.26);
  const orbMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(orbColor).multiplyScalar(1.55), toneMapped: false });

  // 法杖沿握拳拇指-小指轴（+Z）对齐，握持点落在 (0,0,0)：待机斜举不插地，施法时随手腕自然直指苍穹！
  const topLen = tall * 0.64;
  const botLen = tall * 0.36;
  const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.031, tall, 8).rotateX(Math.PI * 0.5), wood);
  shaft.position.z = (topLen - botLen) * 0.5;
  const gripWrap = new THREE.Mesh(new THREE.CylinderGeometry(0.033, 0.033, 0.22, 8).rotateX(Math.PI * 0.5), gold);
  const cradle = new THREE.Mesh(new THREE.TorusGeometry(0.155, 0.026, 8, 18, Math.PI * 1.45), gold);
  cradle.position.z = topLen + 0.09;
  cradle.rotation.set(Math.PI * 0.5, 0, -Math.PI * 0.22);
  const orb = new THREE.Mesh(new THREE.OctahedronGeometry(0.102, 1), orbMat);
  orb.position.z = topLen + 0.12;

  g.add(shaft, gripWrap, cradle, orb);
  g.userData.orbZ = topLen + 0.12;
  g.rotation.set(-0.56, 0, 0);
  return g;
}

function buildBowMesh() {
  const g = new THREE.Group();
  const limbMat = makeWeaponMat(0x3a2660, 0.72, 0.28, 0x6b32b8, 0.34);
  const gold = makeWeaponMat(0xe5bc68, 0.86, 0.24);
  const stringMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(0x7be8ff).multiplyScalar(1.5), toneMapped: false });

  // 精确几何：弓把严格居中于 (0,0,0) 紧贴左手掌心，弓身向 +Z 前拱、两端金饰弓梢向后收束，光弦精准连接上下弓梢
  const R = 0.62;
  const arcAngle = Math.PI * 0.86;
  const half = arcAngle * 0.5;
  const tipY = R * Math.sin(half);
  const tipZ = -R * (1 - Math.cos(half));

  const arcWrap = new THREE.Group();
  const arc = new THREE.Mesh(new THREE.TorusGeometry(R, 0.032, 8, 24, arcAngle), limbMat);
  arc.rotation.z = -half;
  arcWrap.add(arc);
  arcWrap.rotation.y = -Math.PI * 0.5;
  arcWrap.position.z = -R;

  const grip = new THREE.Mesh(new THREE.CylinderGeometry(0.036, 0.036, 0.22, 8), gold);
  const topTip = new THREE.Mesh(new THREE.OctahedronGeometry(0.052, 0), gold);
  topTip.position.set(0, tipY, tipZ);
  const botTip = new THREE.Mesh(new THREE.OctahedronGeometry(0.052, 0), gold);
  botTip.position.set(0, -tipY, tipZ);
  const bowString = new THREE.Mesh(new THREE.CylinderGeometry(0.010, 0.010, tipY * 2, 6), stringMat);
  bowString.position.z = tipZ;

  g.add(arcWrap, grip, topTip, botTip, bowString);
  g.rotation.set(-0.14, 0.28, 0.08);
  return g;
}

/**
 * 为 9 位传奇英雄按实测手掌中心与前臂骨骼挂接标志性 PBR+HDR 武器/盾牌，附带柔和附魔微光，随动作骨骼精准握持。
 */
export function attachHeroWeapons(model, heroKey, glowTex = null) {
  const map = HERO_HAND_BONES[heroKey];
  if (!map || !model) return;
  const rBone = map.r ? model.getObjectByName(map.r) : null;
  const lBone = map.l ? model.getObjectByName(map.l) : null;
  const lArmBone = map.lArm ? model.getObjectByName(map.lArm) : null;

  const markMesh = obj => {
    obj.traverse(o => {
      if (!o.isMesh) return;
      o.castShadow = true;
      o.receiveShadow = false;
      o.frustumCulled = false;
    });
    return obj;
  };

  const mountAt = (bone, offset, obj) => {
    if (!bone) return;
    if (Array.isArray(offset)) obj.position.set(offset[0], offset[1], offset[2]);
    bone.add(markMesh(obj));
  };

  const addEnchantHalo = (parent, colorHex, x, y, z, scale = 0.42) => {
    if (!glowTex || !parent) return;
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex,
      color: new THREE.Color(colorHex).multiplyScalar(1.35),
      transparent: true,
      opacity: 0.72,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      toneMapped: false,
    }));
    sp.position.set(x, y, z);
    sp.scale.setScalar(scale);
    parent.add(sp);
  };

  if (heroKey === 'turalyon') {
    if (rBone) {
      const sw = buildSwordMesh({ length: 1.30, width: 0.118, glowColor: 0xffd86b });
      addEnchantHalo(sw, 0xffd86b, 0, 0, 0.85, 0.48);
      mountAt(rBone, map.rPalm, sw);
    }
    if (lArmBone) {
      mountAt(lArmBone, map.lShield, buildShieldMesh({ faceColor: 0x1e3a68, crestColor: 0xffd86b }));
    }
  } else if (heroKey === 'liadrin') {
    if (rBone) {
      const sw = buildSwordMesh({ length: 1.22, width: 0.102, guardColor: 0xe0a042, glowColor: 0xff6b52 });
      addEnchantHalo(sw, 0xff6b52, 0, 0, 0.78, 0.44);
      mountAt(rBone, map.rPalm, sw);
    }
    if (lArmBone) {
      mountAt(lArmBone, map.lShield, buildShieldMesh({ faceColor: 0x5c141d, trimColor: 0xe2ae52, crestColor: 0xff7852 }));
    }
  } else if (heroKey === 'arator') {
    if (rBone) {
      const sw = buildSwordMesh({ length: 1.54, width: 0.132, glowColor: 0xffe27a });
      addEnchantHalo(sw, 0xffe27a, 0, 0, 0.96, 0.54);
      mountAt(rBone, map.rPalm, sw);
    }
  } else if (heroKey === 'valeera') {
    if (rBone) {
      const d1 = buildDaggerMesh(0xff4268);
      addEnchantHalo(d1, 0xff4268, 0, 0, 0.48, 0.32);
      mountAt(rBone, map.rPalm, d1);
    }
    if (lBone) {
      const off = buildDaggerMesh(0x4cf098);
      addEnchantHalo(off, 0x4cf098, 0, 0, 0.48, 0.32);
      off.rotation.set(0.08, Math.PI, -0.08);
      mountAt(lBone, map.lPalm, off);
    }
  } else if (heroKey === 'thrall') {
    if (rBone) {
      const hm = buildHammerMesh();
      addEnchantHalo(hm, 0x52d6ff, 0, 0, 0.74, 0.50);
      mountAt(rBone, map.rPalm, hm);
    }
  } else if (heroKey === 'khadgar') {
    if (rBone) {
      const st = buildStaffMesh({ shaftColor: 0x3b2c26, orbColor: 0xb47cff, tall: 1.98 });
      addEnchantHalo(st, 0xb47cff, 0, 0, st.userData.orbZ, 0.60);
      mountAt(rBone, map.rPalm, st);
    }
  } else if (heroKey === 'alleria') {
    if (lBone) {
      const bw = buildBowMesh();
      addEnchantHalo(bw, 0x7be8ff, 0, 0, -0.10, 0.42);
      mountAt(lBone, map.lPalm, bw);
    }
  } else if (heroKey === 'tyrande') {
    if (rBone) {
      const st = buildStaffMesh({ shaftColor: 0x3d4b58, headColor: 0xdbe8f8, orbColor: 0x62f2b4, tall: 2.02 });
      addEnchantHalo(st, 0x62f2b4, 0, 0, st.userData.orbZ, 0.58);
      mountAt(rBone, map.rPalm, st);
    }
  } else if (heroKey === 'velen') {
    if (rBone) {
      const st = buildStaffMesh({ shaftColor: 0x665848, headColor: 0xf4d27c, orbColor: 0xfff2b2, tall: 2.12 });
      addEnchantHalo(st, 0xfff2b2, 0, 0, st.userData.orbZ, 0.62);
      mountAt(rBone, map.rPalm, st);
    }
  }
}

const SCORCH_FRAG = `
uniform vec3 uColor;
uniform float uLife; // 0 -> 1
varying vec2 vUv;
float hash21(vec2 p) {
  p = fract(p * vec2(127.1, 311.7));
  p += dot(p, p + 34.345);
  return fract(p.x * p.y);
}
void main() {
  vec2 d = vUv * 2.0 - 1.0;
  float r = length(d);
  if (r > 1.0) discard;
  float a = atan(d.y, d.x);
  float cracks = abs(sin(a * 7.0 + r * 4.5)) * abs(cos(a * 11.0 - r * 3.0));
  float crackGlow = smoothstep(0.58, 0.94, 1.0 - cracks) * (1.0 - smoothstep(0.18, 0.95, r));
  float charMask = (1.0 - smoothstep(0.32, 0.98, r)) * (0.72 + 0.28 * hash21(floor(vUv * 24.0)));
  float cool = 1.0 - smoothstep(0.0, 0.72, uLife);
  float fade = 1.0 - smoothstep(0.62, 1.0, uLife);
  vec3 charCol = vec3(0.04, 0.03, 0.06);
  vec3 emberCol = uColor * (1.65 * cool);
  vec3 col = mix(charCol, emberCol, clamp(crackGlow * cool * 1.4, 0.0, 1.0));
  float alpha = max(charMask * 0.68, crackGlow * cool * 0.85) * fade;
  if (alpha < 0.01) discard;
  gl_FragColor = vec4(col, alpha);
}
`;

/**
 * 技能爆发 3D 粒子喷泉 + 残余地面焦痕贴花对象池（零逐帧分配）。
 */
export function createBurstAndScorchVfx(glowTex) {
  const root = new THREE.Group();
  root.name = 'ptr-burst-scorch-vfx';

  // 1) 140 粒子 3D 喷泉（重力下落 + HDR 发光消散）
  const MAX_P = 140;
  const positions = new Float32Array(MAX_P * 3);
  const colors = new Float32Array(MAX_P * 3);
  const vx = new Float32Array(MAX_P);
  const vy = new Float32Array(MAX_P);
  const vz = new Float32Array(MAX_P);
  const age = new Float32Array(MAX_P);
  const life = new Float32Array(MAX_P);
  const active = new Uint8Array(MAX_P);
  for (let i = 0; i < MAX_P; i++) positions[i * 3 + 1] = -999;

  const pGeo = new THREE.BufferGeometry();
  const posAttr = new THREE.BufferAttribute(positions, 3);
  const colAttr = new THREE.BufferAttribute(colors, 3);
  pGeo.setAttribute('position', posAttr);
  pGeo.setAttribute('color', colAttr);
  const pMat = new THREE.PointsMaterial({
    map: glowTex,
    size: 1.55,
    vertexColors: true,
    transparent: true,
    opacity: 0.92,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    toneMapped: false,
    sizeAttenuation: true,
  });
  const points = new THREE.Points(pGeo, pMat);
  points.frustumCulled = false;
  points.renderOrder = 9;
  root.add(points);

  let cursor = 0;
  const tmpCol = new THREE.Color();
  function emitBurst(x, y, z, colorHex, count = 24, speed = 11.5) {
    tmpCol.setHex(colorHex || 0xd378ff);
    for (let k = 0; k < count; k++) {
      const idx = cursor++ % MAX_P;
      const a = (k / count) * Math.PI * 2 + Math.random() * 0.45;
      const spd = speed * (0.45 + Math.random() * 0.75);
      positions[idx * 3] = x + (Math.random() - 0.5) * 0.8;
      positions[idx * 3 + 1] = y + 0.3 + Math.random() * 0.6;
      positions[idx * 3 + 2] = z + (Math.random() - 0.5) * 0.8;
      vx[idx] = Math.cos(a) * spd;
      vy[idx] = (5.5 + Math.random() * 7.5);
      vz[idx] = Math.sin(a) * spd;
      age[idx] = 0;
      life[idx] = 0.55 + Math.random() * 0.45;
      active[idx] = 1;
      const bright = 1.15 + Math.random() * 0.6;
      colors[idx * 3] = tmpCol.r * bright;
      colors[idx * 3 + 1] = tmpCol.g * bright;
      colors[idx * 3 + 2] = tmpCol.b * bright;
    }
    posAttr.needsUpdate = true;
    colAttr.needsUpdate = true;
  }

  // 2) 地面残余焦痕与灼裂贴花池（8 块）
  const scorchGeo = new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2);
  const scorches = [];
  for (let i = 0; i < 8; i++) {
    const mat = new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Color(0xc07cff) }, uLife: { value: 1 } },
      vertexShader: `varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: SCORCH_FRAG,
      transparent: true,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: -2,
      polygonOffsetUnits: -2,
      toneMapped: false,
    });
    const mesh = new THREE.Mesh(scorchGeo, mat);
    mesh.visible = false;
    mesh.renderOrder = 2;
    root.add(mesh);
    scorches.push({ mesh, mat, active: false, age: 0, dur: 5.2 });
  }

  function placeScorch(x, z, radius, colorHex, dur = 5.2) {
    const item = scorches.find(s => !s.active) || scorches.reduce((a, b) => (a.age > b.age ? a : b));
    item.active = true;
    item.age = 0;
    item.dur = dur;
    item.mat.uniforms.uColor.value.setHex(colorHex || 0xc07cff);
    item.mat.uniforms.uLife.value = 0;
    item.mesh.position.set(x, 0.11, z);
    item.mesh.rotation.y = Math.random() * Math.PI * 2;
    item.mesh.scale.setScalar(clamp(radius, 2.2, 11.5));
    item.mesh.visible = true;
  }

  function clear() {
    for (let i = 0; i < MAX_P; i++) {
      active[i] = 0;
      positions[i * 3 + 1] = -999;
    }
    posAttr.needsUpdate = true;
    for (const s of scorches) { s.active = false; s.mesh.visible = false; }
  }

  function update(dt) {
    let dirty = false;
    for (let i = 0; i < MAX_P; i++) {
      if (!active[i]) continue;
      dirty = true;
      age[i] += dt;
      if (age[i] >= life[i]) {
        active[i] = 0;
        positions[i * 3 + 1] = -999;
        continue;
      }
      vy[i] -= 18.0 * dt;
      positions[i * 3] += vx[i] * dt;
      positions[i * 3 + 1] = Math.max(0.15, positions[i * 3 + 1] + vy[i] * dt);
      positions[i * 3 + 2] += vz[i] * dt;
    }
    if (dirty) posAttr.needsUpdate = true;
    for (const s of scorches) {
      if (!s.active) continue;
      s.age += dt;
      const p = s.age / s.dur;
      if (p >= 1) {
        s.active = false;
        s.mesh.visible = false;
      } else {
        s.mat.uniforms.uLife.value = p;
      }
    }
  }

  function dispose() {
    clear();
    pGeo.dispose();
    pMat.dispose();
    scorchGeo.dispose();
    for (const s of scorches) s.mat.dispose();
  }

  return { root, emitBurst, placeScorch, clear, update, dispose };
}

const VORTEX_PORTAL_FRAG = `
uniform float uTime;
uniform vec3 uColor;
uniform float uAlpha;
varying vec2 vUv;
void main() {
  vec2 d = vUv * 2.0 - 1.0;
  float r = length(d);
  if (r > 1.0) discard;
  float a = atan(d.y, d.x);
  float spiral = sin(a * 5.0 - r * 14.0 + uTime * 4.2) * 0.5 + 0.5;
  float swirl2 = cos(a * 3.0 + r * 9.0 - uTime * 2.8) * 0.5 + 0.5;
  float hole = smoothstep(0.24, 0.44, r);
  float rim = exp(-abs(r - 0.58) * 9.0) * (0.65 + 0.55 * spiral);
  float outerFade = 1.0 - smoothstep(0.68, 1.0, r);
  vec3 coreCol = vec3(0.02, 0.01, 0.06);
  vec3 edgeCol = mix(uColor, vec3(0.55, 0.88, 1.0), swirl2 * 0.42) * 1.65;
  vec3 col = mix(coreCol, edgeCol, hole * (0.35 + 0.65 * spiral) + rim);
  float alpha = clamp((1.0 - smoothstep(0.28, 0.96, r)) * 0.92 + rim * 0.75, 0.0, 1.0) * outerFade * uAlpha;
  gl_FragColor = vec4(col, alpha);
}
`;

/**
 * 2909 萨拉塔斯专属标志性大招特效：
 * 1) 首领身后悬浮双虚空旋涡传送门（常驻微显、读条期张开沸腾）；
 * 2) 「黑帝国之刃」巨型暗紫金边能量巨剑劈落特效。
 */
export function create2909XalatathSignatureVfx(timeUniform) {
  const root = new THREE.Group();
  root.name = 'ptr-xalatath-signature-vfx';
  const disposables = [];

  // 1) 双虚空旋涡传送门（参考世界之核萨拉塔斯肩后双黑洞门）
  const portalGeo = new THREE.PlaneGeometry(5.6, 5.6);
  const portalMat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform,
      uColor: { value: new THREE.Color(0x9b52ff) },
      uAlpha: { value: 0.75 },
    },
    vertexShader: `varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: VORTEX_PORTAL_FRAG,
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    toneMapped: false,
  });
  disposables.push(portalGeo, portalMat);
  const portalL = new THREE.Mesh(portalGeo, portalMat);
  const portalR = new THREE.Mesh(portalGeo, portalMat);
  portalL.position.set(-4.6, 7.6, -2.6);
  portalR.position.set(4.6, 7.6, -2.6);
  portalL.rotation.set(0.22, 0.28, 0);
  portalR.rotation.set(0.22, -0.28, 0);
  portalL.renderOrder = 6;
  portalR.renderOrder = 6;
  root.add(portalL, portalR);

  // 2) 黑帝国巨剑（锻造黑曜虚空钢 + 流动暗紫符文刃面 + 锻金脊线，告别纯色加法塑料方块）
  const bladePivot = new THREE.Group();
  bladePivot.position.set(1.8, 5.6, 0.6);
  const bladeMat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform,
      uColor: { value: new THREE.Color(0x9b4dff) },
      uAlpha: { value: 0.92 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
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
      uniform float uTime, uAlpha;
      uniform vec3 uColor;
      uniform sampler2D uSpellTex;
      void main() {
        float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.0);
        vec3 n = texture2D(uSpellTex, vec2(vUv.x * 1.8, vUv.y * 3.6 - uTime * 1.35)).rgb;
        float edge = smoothstep(0.32, 0.50, abs(vUv.x - 0.5));
        vec3 darkSteel = vec3(0.05, 0.025, 0.10);
        vec3 runeGlow = mix(uColor * 1.25, vec3(1.0, 0.88, 1.0), edge * 0.45 + n.g * 0.35);
        vec3 col = mix(darkSteel, runeGlow, clamp(edge * 0.92 + fres * 0.65 + n.g * 0.55, 0.0, 1.0));
        gl_FragColor = vec4(col, clamp((0.76 + edge * 0.24) * uAlpha, 0.0, 0.96));
        #include <colorspace_fragment>
      }`,
  });
  const spineMat = makeWeaponMat(0xe8be62, 0.90, 0.22, 0x8f5610, 0.55);
  spineMat.transparent = true;
  spineMat.opacity = 0.94;
  const bGeo = new THREE.BoxGeometry(0.95, 0.14, 9.8);
  const tGeo = new THREE.ConeGeometry(0.68, 2.6, 4).rotateX(Math.PI * 0.5).rotateZ(Math.PI * 0.25);
  const sGeo = new THREE.BoxGeometry(0.24, 0.18, 9.4);
  const gGeo = new THREE.BoxGeometry(2.6, 0.28, 0.45);
  disposables.push(bladeMat, spineMat, bGeo, tGeo, sGeo, gGeo);

  const bMesh = new THREE.Mesh(bGeo, bladeMat);
  bMesh.position.z = 5.2;
  const tMesh = new THREE.Mesh(tGeo, bladeMat);
  tMesh.scale.set(1, 0.24, 1);
  tMesh.position.z = 11.2;
  const sMesh = new THREE.Mesh(sGeo, spineMat);
  sMesh.position.z = 5.1;
  const gMesh = new THREE.Mesh(gGeo, spineMat);
  gMesh.position.z = 0.5;
  bladePivot.add(bMesh, tMesh, sMesh, gMesh);
  bladePivot.visible = false;
  bladePivot.renderOrder = 8;
  root.add(bladePivot);

  let swingAge = 9;
  let portalScale = 0.82;

  function triggerBladeSlash() {
    swingAge = 0;
  }

  function update(dt, elapsedSec, bossPos, bossYaw, isCasting, isImpact, isDead) {
    if (!bossPos || isDead) {
      root.visible = false;
      return;
    }
    root.visible = true;
    root.position.set(bossPos.x, bossPos.y || 0, bossPos.z);
    root.rotation.y = bossYaw || 0;

    const targetScale = isCasting || isImpact ? 1.18 : 0.78;
    portalScale += (targetScale - portalScale) * Math.min(1, dt * 5.0);
    const pulse = 1 + 0.06 * Math.sin(elapsedSec * 3.4);
    portalL.scale.setScalar(portalScale * pulse);
    portalR.scale.setScalar(portalScale * pulse);
    portalL.position.y = 7.5 + 0.25 * Math.sin(elapsedSec * 2.0);
    portalR.position.y = 7.5 + 0.25 * Math.cos(elapsedSec * 2.0);
    portalMat.uniforms.uAlpha.value = isCasting || isImpact ? 0.96 : 0.66;

    if (isImpact && swingAge > 0.75) triggerBladeSlash();
    if (swingAge < 0.58) {
      swingAge += dt;
      const p = clamp(swingAge / 0.58, 0, 1);
      const ease = 1 - Math.pow(1 - p, 3);
      bladePivot.visible = true;
      bladePivot.rotation.set(-1.15 + ease * 1.55, 0.45 - ease * 0.95, 0.25);
      const fade = (1 - Math.max(0, (p - 0.62) / 0.38));
      bladeMat.uniforms.uAlpha.value = 0.94 * fade;
      spineMat.opacity = 0.95 * fade;
    } else {
      bladePivot.visible = false;
    }
  }

  function dispose() {
    for (const d of disposables) d.dispose();
  }

  return { root, triggerBladeSlash, update, dispose };
}

/**
 * 全站 19 王（12.2 2902–2910 + 12.1 41–78 + 3379/3513）专属标志性 3D 场景/光环特效分发器：
 * 2909 沿用双虚空旋涡门+黑帝国巨剑；其余 18 王各具主题化旋转星仪/晶簇/日轮/熔岩齿轮/魂井门/毒翼星环，且均响应读条与重击脉冲。
 */
export function createBossSignatureVfx(bossKey, cfg, timeUniform, glowTex) {
  if (bossKey === 2909) return create2909XalatathSignatureVfx(timeUniform);
  if (!bossKey) return null;

  const root = new THREE.Group();
  root.name = `ptr-boss-${bossKey}-signature`;
  const disposables = [];
  const accent = new THREE.Color(cfg?.rimColor || 0x8ad8ff);
  const accent2 = accent.clone().lerp(new THREE.Color(0xffd27a), 0.55);
  const goldMat = makeWeaponMat(0xdca84c, 0.90, 0.22, 0x4a320c, 0.26);
  const glowMat = createRunicAuraRingMaterial(accent.getHex(), timeUniform, 0.78);
  const glowMat2 = createRunicAuraRingMaterial(accent2.getHex(), timeUniform, 0.72);
  const shardMat1 = createCrystalVeinMaterial(accent.getHex(), timeUniform, { emissiveBoost: 1.05 });
  const shardMat2 = createCrystalVeinMaterial(accent2.getHex(), timeUniform, { emissiveBoost: 1.15 });
  disposables.push(goldMat, glowMat, glowMat2, shardMat1, shardMat2);

  const updaters = [];
  let energy = 0.65;

  if (bossKey === 2902) {
    // 艾泽巨兽：3 颗浮空旋转艾泽里特矿物晶簇（真实暗核结晶脉络 + 菲涅尔切面）
    const cGeo = new THREE.OctahedronGeometry(0.95, 0);
    disposables.push(cGeo);
    const shards = [];
    for (let i = 0; i < 3; i++) {
      const m = new THREE.Mesh(cGeo, i === 0 ? shardMat2 : shardMat1);
      m.scale.set(0.7, 1.85, 0.7);
      root.add(m);
      shards.push(m);
    }
    updaters.push((t, e) => {
      for (let i = 0; i < shards.length; i++) {
        const a = t * (0.95 + e * 0.65) + i * ((Math.PI * 2) / 3);
        shards[i].position.set(Math.cos(a) * 4.8, 6.2 + Math.sin(t * 2.2 + i) * 0.6, Math.sin(a) * 4.8);
        shards[i].rotation.y = -a * 1.4;
        shards[i].scale.setScalar(0.85 + e * 0.32);
      }
    });
  } else if (bossKey === 2903) {
    // 凯瑟雷扎尔：肩后双深渊裂隙环
    const rGeo = new THREE.PlaneGeometry(4.4, 4.4);
    const rMat = new THREE.ShaderMaterial({
      uniforms: { uTime: timeUniform, uColor: { value: new THREE.Color(0xa855f7) }, uAlpha: { value: 0.7 } },
      vertexShader: `varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: VORTEX_PORTAL_FRAG,
      transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
    });
    disposables.push(rGeo, rMat);
    const l = new THREE.Mesh(rGeo, rMat), r = new THREE.Mesh(rGeo, rMat);
    l.position.set(-4.4, 8.6, -2.5); r.position.set(4.4, 8.6, -2.5);
    root.add(l, r);
    updaters.push((t, e) => {
      const s = 0.75 + e * 0.45;
      l.scale.setScalar(s); r.scale.setScalar(s);
      rMat.uniforms.uAlpha.value = 0.52 + e * 0.42;
    });
  } else if (bossKey === 2904 || bossKey === 2910) {
    // 熔炉守望者 & 诺克提纳克斯：旋转熔岩泰坦双齿轮环 + 炽热能量核
    const tGeo1 = new THREE.TorusGeometry(5.2, 0.22, 8, 28);
    const tGeo2 = new THREE.TorusGeometry(6.4, 0.14, 8, 12);
    disposables.push(tGeo1, tGeo2);
    const ring1 = new THREE.Mesh(tGeo1, goldMat);
    const ring2 = new THREE.Mesh(tGeo2, glowMat);
    const h = bossKey === 2910 ? 5.6 : 7.8;
    ring1.position.set(0, h, -1.6);
    ring2.position.set(0, h, -1.6);
    root.add(ring1, ring2);
    updaters.push((t, e) => {
      ring1.rotation.set(0.28, 0, t * (0.45 + e * 0.5));
      ring2.rotation.set(-0.22, 0, -t * (0.65 + e * 0.7));
      glowMat.uniforms.uAlpha.value = 0.48 + e * 0.42;
    });
  } else if (bossKey === 2905) {
    // 维希拉斯：背脊后方悬浮冰蓝-紫晶虚空电弧环（不遮挡正面轮廓）
    const tGeo = new THREE.TorusGeometry(3.4, 0.09, 8, 36);
    disposables.push(tGeo);
    const a1 = new THREE.Mesh(tGeo, glowMat), a2 = new THREE.Mesh(tGeo, glowMat2);
    a1.position.set(0, 6.8, -1.9); a2.position.set(0, 6.8, -1.9);
    root.add(a1, a2);
    updaters.push((t, e) => {
      a1.rotation.set(0.28, 0.25, t * (0.7 + e * 0.7));
      a2.rotation.set(-0.26, -0.25, -t * (0.9 + e * 0.8));
      glowMat.uniforms.uAlpha.value = 0.34 + e * 0.38;
      glowMat2.uniforms.uAlpha.value = 0.28 + e * 0.34;
    });
  } else if (bossKey === 2906) {
    // 神谕者：背后神圣金光日轮 + 旋转光铸棱镜
    const hGeo = new THREE.TorusGeometry(4.2, 0.18, 8, 42);
    const pGeo = new THREE.OctahedronGeometry(0.75, 0);
    disposables.push(hGeo, pGeo);
    const halo = new THREE.Mesh(hGeo, glowMat2);
    halo.position.set(0, 7.6, -1.8);
    const pL = new THREE.Mesh(pGeo, goldMat), pR = new THREE.Mesh(pGeo, goldMat);
    root.add(halo, pL, pR);
    updaters.push((t, e) => {
      halo.rotation.z = t * 0.35;
      halo.scale.setScalar(0.92 + e * 0.25);
      pL.position.set(-4.6, 6.8 + Math.sin(t * 2.4) * 0.4, -1.4);
      pR.position.set(4.6, 6.8 + Math.cos(t * 2.4) * 0.4, -1.4);
      pL.rotation.y = t * 1.5; pR.rotation.y = -t * 1.5;
    });
  } else if (bossKey === 2907) {
    // 至尊吉美尔鲁斯：翡翠-紫晶双螺旋光环
    const hGeo = new THREE.TorusGeometry(4.8, 0.13, 8, 36);
    disposables.push(hGeo);
    const h1 = new THREE.Mesh(hGeo, glowMat), h2 = new THREE.Mesh(hGeo, glowMat2);
    h1.position.y = 6.2; h2.position.y = 6.2;
    root.add(h1, h2);
    updaters.push((t, e) => {
      h1.rotation.set(0.45, t * 0.8, 0.25);
      h2.rotation.set(-0.45, -t * 0.9, -0.25);
      const s = 0.88 + e * 0.28;
      h1.scale.setScalar(s); h2.scale.setScalar(s);
    });
  } else if (bossKey === 2908) {
    // 阿扎达斯的回响：肩背巨型金色泰坦双轴星仪陀螺环（后置不遮挡头面）
    const g1 = new THREE.TorusGeometry(5.8, 0.20, 8, 48);
    const g2 = new THREE.TorusGeometry(4.6, 0.14, 8, 40);
    disposables.push(g1, g2);
    const r1 = new THREE.Mesh(g1, goldMat), r2 = new THREE.Mesh(g2, glowMat2);
    r1.position.set(0, 7.8, -1.8); r2.position.set(0, 7.8, -1.8);
    root.add(r1, r2);
    updaters.push((t, e) => {
      r1.rotation.set(0.22 + Math.sin(t * 0.4) * 0.1, 0.18, t * 0.42);
      r2.rotation.set(-0.28, -0.22, -t * (0.68 + e * 0.5));
    });
  } else if (bossKey === 41 || bossKey === 3513) {
    // 盘魂者内克扎莉 / 基希克斯：肩后双魂井/深渊虚空漩涡门 + 符文轨道环
    const pGeo = new THREE.PlaneGeometry(4.8, 4.8);
    const pMat = createVoidPortalShaderMaterial(accent.getHex(), timeUniform);
    const rGeo = new THREE.TorusGeometry(5.2, 0.13, 8, 40);
    disposables.push(pGeo, pMat, rGeo);
    const l = new THREE.Mesh(pGeo, pMat), r = new THREE.Mesh(pGeo, pMat);
    l.position.set(-4.6, 8.2, -2.4); r.position.set(4.6, 8.2, -2.4);
    l.rotation.y = 0.24; r.rotation.y = -0.24;
    const halo = new THREE.Mesh(rGeo, glowMat);
    halo.position.set(0, 7.8, -2.2);
    root.add(l, r, halo);
    updaters.push((t, e) => {
      const s = 0.80 + e * 0.42;
      l.scale.setScalar(s); r.scale.setScalar(s);
      halo.rotation.set(0.24, 0, t * (0.55 + e * 0.65));
      glowMat.uniforms.uAlpha.value = 0.44 + e * 0.42;
    });
  } else if (bossKey === 78) {
    // 乌拉泰克（12.1 尾王）：巨龙背脊后方皇冠级双毒液-流金龙翼星环 + 浮空毒晶
    const g1 = new THREE.TorusGeometry(7.2, 0.22, 8, 48);
    const g2 = new THREE.TorusGeometry(5.8, 0.14, 8, 40);
    const cGeo = new THREE.OctahedronGeometry(1.05, 0);
    disposables.push(g1, g2, cGeo);
    const r1 = new THREE.Mesh(g1, glowMat), r2 = new THREE.Mesh(g2, glowMat2);
    r1.position.set(0, 12.2, -3.2); r2.position.set(0, 12.2, -3.2);
    const cL = new THREE.Mesh(cGeo, shardMat1), cR = new THREE.Mesh(cGeo, shardMat2);
    cL.scale.set(0.75, 1.9, 0.75); cR.scale.set(0.75, 1.9, 0.75);
    root.add(r1, r2, cL, cR);
    updaters.push((t, e) => {
      r1.rotation.set(0.26, 0.14, t * (0.45 + e * 0.55));
      r2.rotation.set(-0.26, -0.14, -t * (0.65 + e * 0.65));
      cL.position.set(-7.6, 11.4 + Math.sin(t * 2.1) * 0.6, -2.6);
      cR.position.set(7.6, 11.4 + Math.cos(t * 2.1) * 0.6, -2.6);
      cL.rotation.y = t * 1.4; cR.rotation.y = -t * 1.4;
      glowMat.uniforms.uAlpha.value = 0.42 + e * 0.44;
    });
  } else if (bossKey === 64 || bossKey === 77) {
    // 探险者 / 祖尔加：金色洛阿/泰坦双轴日轮图腾环 + 悬浮棱镜
    const g1 = new THREE.TorusGeometry(4.8, 0.16, 8, 42);
    const g2 = new THREE.TorusGeometry(3.8, 0.11, 8, 36);
    const pGeo = new THREE.OctahedronGeometry(0.68, 0);
    disposables.push(g1, g2, pGeo);
    const h = bossKey === 64 ? 4.8 : 7.6;
    const r1 = new THREE.Mesh(g1, goldMat), r2 = new THREE.Mesh(g2, glowMat2);
    r1.position.set(0, h, -1.6); r2.position.set(0, h, -1.6);
    const pL = new THREE.Mesh(pGeo, shardMat2), pR = new THREE.Mesh(pGeo, shardMat2);
    root.add(r1, r2, pL, pR);
    updaters.push((t, e) => {
      r1.rotation.set(0.2, 0, t * (0.48 + e * 0.5));
      r2.rotation.set(-0.24, 0, -t * (0.72 + e * 0.6));
      pL.position.set(-4.2, h - 0.5 + Math.sin(t * 2.4) * 0.35, -1.4);
      pR.position.set(4.2, h - 0.5 + Math.cos(t * 2.4) * 0.35, -1.4);
      pL.rotation.y = t * 1.6; pR.rotation.y = -t * 1.6;
    });
  } else {
    // 其余 12.1 烈毒之渊与独立首领（50 血息 / 59 瓦什尼克 / 69 斯索拉克 / 71 双王 / 3379 尼姆瑞莎）：
    // 后置双交叉能量符文环 + 3 颗环绕主题晶簇
    const rGeo = new THREE.TorusGeometry(4.6, 0.13, 8, 38);
    const cGeo = new THREE.OctahedronGeometry(0.76, 0);
    disposables.push(rGeo, cGeo);
    const h = bossKey === 69 || bossKey === 71 || bossKey === 3379 ? 9.2 : 7.6;
    const a1 = new THREE.Mesh(rGeo, glowMat), a2 = new THREE.Mesh(rGeo, glowMat2);
    a1.position.set(0, h, -2.0); a2.position.set(0, h, -2.0);
    const shards = [];
    for (let i = 0; i < 3; i++) {
      const m = new THREE.Mesh(cGeo, i === 0 ? shardMat2 : shardMat1);
      m.scale.set(0.62, 1.55, 0.62);
      root.add(m);
      shards.push(m);
    }
    root.add(a1, a2);
    updaters.push((t, e) => {
      a1.rotation.set(0.32, 0.22, t * (0.62 + e * 0.65));
      a2.rotation.set(-0.30, -0.22, -t * (0.78 + e * 0.72));
      glowMat.uniforms.uAlpha.value = 0.38 + e * 0.42;
      glowMat2.uniforms.uAlpha.value = 0.32 + e * 0.38;
      for (let i = 0; i < shards.length; i++) {
        const a = t * (0.85 + e * 0.55) + i * ((Math.PI * 2) / 3);
        shards[i].position.set(Math.cos(a) * 4.4, h - 0.8 + Math.sin(t * 2.2 + i) * 0.5, Math.sin(a) * 4.4 - 0.8);
        shards[i].rotation.y = -a * 1.4;
      }
    });
  }

  // 所有非 2909 首领在重击/技能爆发瞬间同步迸发扩张能量脉冲环（与萨拉塔斯巨剑劈落同级视觉反馈）
  const burstRingGeo = new THREE.PlaneGeometry(2.0, 2.0).rotateX(-Math.PI / 2);
  const burstRingMat = createSoftUnitRingMaterial(accent.getHex(), timeUniform, { opacity: 0.0, innerR: 0.74, outerR: 0.96 });
  const burstRing = new THREE.Mesh(burstRingGeo, burstRingMat);
  burstRing.position.y = 0.26;
  burstRing.renderOrder = 7;
  burstRing.visible = false;
  root.add(burstRing);
  disposables.push(burstRingGeo, burstRingMat);
  let burstAge = 9;

  return {
    root,
    update(dt, elapsedSec, bossPos, bossYaw, isCasting, isImpact, isDead) {
      if (!bossPos || isDead) {
        root.visible = false;
        return;
      }
      root.visible = true;
      root.position.set(bossPos.x, bossPos.y || 0, bossPos.z);
      root.rotation.y = bossYaw || 0;
      const targetE = isImpact ? 1.0 : isCasting ? 0.82 : 0.28;
      energy += (targetE - energy) * Math.min(1, dt * 6);
      for (const fn of updaters) fn(elapsedSec, energy);
      if (isImpact && burstAge > 0.75) burstAge = 0;
      if (burstAge < 0.65) {
        burstAge += dt;
        const p = clamp(burstAge / 0.65, 0, 1);
        burstRing.visible = true;
        burstRing.scale.setScalar(3.2 + p * 12.5);
        burstRingMat.opacity = (1 - p) * 0.85;
      } else {
        burstRing.visible = false;
      }
    },
    dispose() {
      for (const d of disposables) d.dispose();
    },
  };
}

/**
 * 零外部资源的 Web Audio 魔兽战斗音效合成器：
 * 首次交互自动解锁，播放旁白时自动压低增益避免抢人声，支持一键开关与速率节流。
 */
export function createCombatAudioEngine({ enabled = true } = {}) {
  let ctx = null;
  let on = Boolean(enabled);
  let masterGain = 0.26;
  const lastAt = Object.create(null);

  function ensure() {
    if (!on || typeof window === 'undefined') return null;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!ctx) {
      try { ctx = new AC(); } catch { return null; }
    }
    if (ctx.state === 'suspended') ctx.resume().catch(() => {});
    return ctx.state === 'running' ? ctx : null;
  }

  function gate(key, minMs) {
    const now = performance.now();
    if (now - (lastAt[key] || 0) < minMs) return false;
    lastAt[key] = now;
    return true;
  }

  return {
    get enabled() { return on; },
    setEnabled(val) { on = Boolean(val); },
    setGain(g) { masterGain = clamp(Number(g) || 0, 0, 0.5); },
    unlock() { ensure(); },
    playBossImpact() {
      if (!gate('impact', 480)) return;
      const ac = ensure();
      if (!ac) return;
      const t = ac.currentTime;
      const osc = ac.createOscillator();
      const g = ac.createGain();
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(118, t);
      osc.frequency.exponentialRampToValueAtTime(34, t + 0.34);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(masterGain * 0.85, t + 0.015);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.38);
      osc.connect(g).connect(ac.destination);
      osc.start(t);
      osc.stop(t + 0.40);
    },
    playBossCast() {
      if (!gate('cast', 1400)) return;
      const ac = ensure();
      if (!ac) return;
      const t = ac.currentTime;
      const osc = ac.createOscillator();
      const g = ac.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(160, t);
      osc.frequency.exponentialRampToValueAtTime(320, t + 0.42);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(masterGain * 0.36, t + 0.08);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.46);
      osc.connect(g).connect(ac.destination);
      osc.start(t);
      osc.stop(t + 0.48);
    },
    playRaidWarning() {
      if (!gate('warn', 1800)) return;
      const ac = ensure();
      if (!ac) return;
      const t = ac.currentTime;
      for (const [offset, freq] of [[0, 587.33], [0.11, 880]]) {
        const osc = ac.createOscillator();
        const g = ac.createGain();
        osc.type = 'triangle';
        osc.frequency.setValueAtTime(freq, t + offset);
        g.gain.setValueAtTime(0.0001, t + offset);
        g.gain.linearRampToValueAtTime(masterGain * 0.38, t + offset + 0.012);
        g.gain.exponentialRampToValueAtTime(0.0001, t + offset + 0.24);
        osc.connect(g).connect(ac.destination);
        osc.start(t + offset);
        osc.stop(t + offset + 0.26);
      }
    },
    playMeleeWhoosh() {
      if (!gate('melee', 520)) return;
      const ac = ensure();
      if (!ac) return;
      const t = ac.currentTime;
      const osc = ac.createOscillator();
      const g = ac.createGain();
      osc.type = 'sawtooth';
      osc.frequency.setValueAtTime(380, t);
      osc.frequency.exponentialRampToValueAtTime(140, t + 0.09);
      const flt = ac.createBiquadFilter();
      flt.type = 'bandpass';
      flt.frequency.value = 900;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(masterGain * 0.16, t + 0.012);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.10);
      osc.connect(flt).connect(g).connect(ac.destination);
      osc.start(t);
      osc.stop(t + 0.11);
    },
    playPlayerHit() {
      if (!gate('hit', 260)) return;
      const ac = ensure();
      if (!ac) return;
      const t = ac.currentTime;
      const osc = ac.createOscillator();
      const g = ac.createGain();
      osc.type = 'sawtooth';
      osc.frequency.setValueAtTime(195, t);
      osc.frequency.exponentialRampToValueAtTime(52, t + 0.18);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(masterGain * 0.65, t + 0.01);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.20);
      osc.connect(g).connect(ac.destination);
      osc.start(t);
      osc.stop(t + 0.21);
    },
    dispose() {
      if (ctx) {
        ctx.close().catch(() => {});
        ctx = null;
      }
    },
  };
}

// ── 暴雪实景级地板微石纹 PBR 管线 & 预乘混合（Premultiplied Alpha）地面法阵/光柱着色器 ──

function makeTileableHashNoise(size, seedOffset = 0) {
  const grid = new Float32Array(size * size);
  let s = (0x9e3779b9 ^ (seedOffset * 2654435761)) >>> 0;
  for (let i = 0; i < grid.length; i++) {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    grid[i] = (s >>> 8) / 16777216;
  }
  const sample = (x, y, freq) => {
    const fx = ((x * freq) % freq + freq) % freq;
    const fy = ((y * freq) % freq + freq) % freq;
    const ix = Math.floor(fx), iy = Math.floor(fy);
    const tx = fx - ix, ty = fy - iy;
    const ux = tx * tx * (3 - 2 * tx), uy = ty * ty * (3 - 2 * ty);
    const x0 = ix % freq, x1 = (ix + 1) % freq;
    const y0 = iy % freq, y1 = (iy + 1) % freq;
    const stride = freq;
    const v00 = grid[(y0 * stride + x0) % grid.length];
    const v10 = grid[(y0 * stride + x1) % grid.length];
    const v01 = grid[(y1 * stride + x0) % grid.length];
    const v11 = grid[(y1 * stride + x1) % grid.length];
    return (v00 * (1 - ux) + v10 * ux) * (1 - uy) + (v01 * (1 - ux) + v11 * ux) * uy;
  };
  return (u, v, octaves = 4, baseFreq = 6) => {
    let sum = 0, amp = 0.54, norm = 0, freq = baseFreq;
    for (let o = 0; o < octaves; o++) {
      sum += sample(u + o * 0.137, v + o * 0.293, freq) * amp;
      norm += amp;
      amp *= 0.5;
      freq *= 2;
    }
    return sum / norm;
  };
}

let cachedStoneGrainTex = null;
/**
 * 512×512 高清无缝风化石材微颗粒贴图（零网络开销）：
 * R = 高反差石板矿物斑驳与粗风化，G = 锐利凿痕/细微裂纹/石孔凹坑，B = 磨损抛光反光蒙版（决定粗糙度变化）。
 */
export function createStoneMicroGrainTexture(maxAniso = 8) {
  if (cachedStoneGrainTex) return cachedStoneGrainTex;
  const size = 512;
  const data = new Uint8Array(size * size * 4);
  const fbmA = makeTileableHashNoise(64, 17);
  const fbmB = makeTileableHashNoise(64, 83);
  const fbmC = makeTileableHashNoise(64, 199);
  const fbmD = makeTileableHashNoise(64, 419);
  for (let y = 0; y < size; y++) {
    const v = y / size;
    for (let x = 0; x < size; x++) {
      const u = x / size;
      const coarse = fbmA(u, v, 4, 8);
      const warpU = u + (coarse - 0.5) * 0.09;
      const warpV = v - (coarse - 0.5) * 0.09;
      const ridge1 = 1.0 - Math.abs(fbmB(warpU, warpV, 4, 12) * 2.0 - 1.0);
      const ridge2 = 1.0 - Math.abs(fbmD(u * 2.0, v * 2.0, 3, 16) * 2.0 - 1.0);
      const fine = fbmC(u, v, 3, 28);
      const crack = Math.max(Math.pow(clamp(ridge1, 0, 1), 8.0), Math.pow(clamp(ridge2, 0, 1), 10.0) * 0.75);
      const pit = fine < 0.28 ? (0.28 - fine) * 2.6 : 0.0;
      const rVal = clamp((coarse - 0.5) * 1.45 + 0.5 - crack * 0.42 - pit * 0.25, 0, 1);
      const gVal = clamp(fine * 0.78 + 0.12 - crack * 0.65 - pit * 0.45, 0, 1);
      const bVal = clamp(Math.pow(coarse, 1.5) * 0.65 + fine * 0.35 - crack * 0.75, 0, 1);
      const idx = (y * size + x) * 4;
      data[idx] = Math.round(rVal * 255);
      data[idx + 1] = Math.round(gVal * 255);
      data[idx + 2] = Math.round(bVal * 255);
      data[idx + 3] = 255;
    }
  }
  const tex = new THREE.DataTexture(data, size, size, THREE.RGBAFormat);
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.generateMipmaps = true;
  tex.minFilter = THREE.LinearMipmapLinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.anisotropy = Math.min(8, maxAniso || 4);
  tex.needsUpdate = true;
  cachedStoneGrainTex = tex;
  return tex;
}

let cachedSpellNoiseTex = null;
/**
 * 256×256 无缝暴雪法术贴花复合噪声贴图（零网络开销）：
 * R = 涌动法术云雾，G = 锐利湍流丝缕/裂脉，B = 细腻能量星尘颗粒。
 */
export function createSpellNoiseTexture() {
  if (cachedSpellNoiseTex) return cachedSpellNoiseTex;
  const size = 256;
  const data = new Uint8Array(size * size * 4);
  const fbmCloud = makeTileableHashNoise(64, 311);
  const fbmWisp = makeTileableHashNoise(64, 547);
  const fbmSpark = makeTileableHashNoise(64, 881);
  for (let y = 0; y < size; y++) {
    const v = y / size;
    for (let x = 0; x < size; x++) {
      const u = x / size;
      const w1 = fbmCloud(u, v, 4, 5);
      const w2 = fbmWisp(u + (w1 - 0.5) * 0.16, v - (w1 - 0.5) * 0.16, 4, 8);
      const filament = Math.pow(clamp(1.0 - Math.abs(w2 * 2.0 - 1.0), 0, 1), 2.4);
      const grit = fbmSpark(u, v, 3, 20);
      const spark = Math.pow(clamp(grit, 0, 1), 3.2);
      const idx = (y * size + x) * 4;
      data[idx] = Math.round(clamp(w1, 0, 1) * 255);
      data[idx + 1] = Math.round(clamp(filament, 0, 1) * 255);
      data[idx + 2] = Math.round(clamp(spark, 0, 1) * 255);
      data[idx + 3] = 255;
    }
  }
  const tex = new THREE.DataTexture(data, size, size, THREE.RGBAFormat);
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.generateMipmaps = true;
  tex.minFilter = THREE.LinearMipmapLinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.needsUpdate = true;
  cachedSpellNoiseTex = tex;
  return tex;
}

/**
 * 写实暴雪 WMO 地板材质增强器（同时服务 12.2 与 12.1 全部团本场地）：
 * 1) 双尺度无公度世界空间风化石纹微颗粒（近景彻底告别模糊平面贴图）
 * 2) 自动金属镶金 vs 哑光石板 PBR 分离（金环/泰坦纹饰拥有真实金属反光与冷暖高光，石板沉稳厚重）
 * 3) 基于像素亮度 + 石纹微颗粒的屏幕空间凹凸法线（dFdx/dFdy）
 * 4) 远景外圈贴地氛围薄雾 + 克制的内嵌符文呼吸微光（始终暗于地面技能预警，确保技能高亮弹出）
 */
export function applyRealisticArenaFloorShader(material, {
  cutDepth,
  reliefEnabled,
  timeUniform,
  stoneGrainTex,
  hazeColor = 0x151128,
  accentColor = 0x8b6cff,
  paving = false,
  keySuffix = 'arena-pbr2',
} = {}) {
  if (!material) return;
  const original = material.onBeforeCompile;
  const prevKey = typeof material.customProgramCacheKey === 'function' ? material.customProgramCacheKey() : '';
  const hazeVec = new THREE.Color(hazeColor);
  const accentVec = new THREE.Color(accentColor);
  material.customProgramCacheKey = () => `${prevKey}:${keySuffix}:${paving ? 1 : 0}`;
  material.onBeforeCompile = (shader, renderer) => {
    if (typeof original === 'function') original.call(material, shader, renderer);
    shader.uniforms.cutDepth = cutDepth;
    shader.uniforms.reliefEnabled = reliefEnabled;
    shader.uniforms.uFloorTime = timeUniform || { value: 0 };
    shader.uniforms.uStoneGrain = { value: stoneGrainTex || createStoneMicroGrainTexture() };
    shader.uniforms.uFloorHaze = { value: hazeVec };
    shader.uniforms.uFloorAccent = { value: accentVec };

    shader.vertexShader = 'varying vec3 surfacePos;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>',
      '#include <begin_vertex>\nsurfacePos = (modelMatrix * vec4(position, 1.0)).xyz;'
    );
    if (paving) {
      shader.fragmentShader = shader.fragmentShader.replace(
        '#include <map_fragment>',
        'diffuseColor *= texture2D(map, surfacePos.xz / 22.0);'
      );
    }
    const source = shader.uniforms.stone ? 'stone' : 'map';
    const uv = shader.uniforms.stone ? 'stoneUv' : paving ? '(surfacePos.xz / 22.0)' : 'vMapUv';
    shader.fragmentShader =
      'varying vec3 surfacePos; uniform float cutDepth; uniform bool reliefEnabled; uniform float uFloorTime; uniform sampler2D uStoneGrain; uniform vec3 uFloorHaze, uFloorAccent;\n' +
      shader.fragmentShader
        .replace(
          '#include <clipping_planes_fragment>',
          `#include <clipping_planes_fragment>
           if (surfacePos.y > 2.4 && vViewPosition.z < cutDepth) discard;`
        )
        .replace(
          '#include <color_fragment>',
          `#include <color_fragment>
          float floorNear = 1.0 - smoothstep(26.0, 138.0, length(vViewPosition));
          float floorMetal = 0.0;
          float floorGrain = 0.0;
          float floorSpecWear = 0.5;
          float floorSeamH = 1.0;
          float floorLuma = dot(diffuseColor.rgb, vec3(0.299, 0.587, 0.114));
          #ifdef USE_MAP
            vec3 base = diffuseColor.rgb;
            vec3 texel = texture2D(${source}, ${uv}).rgb;
            vec3 blur = texture2D(${source}, ${uv}, 1.45).rgb;
            vec3 edge = clamp((texel - blur) * 0.68, vec3(-0.075), vec3(0.075));
            base += clamp(edge * diffuse, -base * 0.30, base * 0.42) * (0.40 + 0.60 * floorNear);

            // 双尺度高频世界空间风化石材颗粒（中尺石板斑驳 + 细尺裂纹凿痕，远近景均具备真实石材肌理）
            vec2 stoneUV = surfacePos.xz * 0.115;
            vec3 sCoarse = texture2D(uStoneGrain, stoneUV).rgb;
            vec3 sFine = texture2D(uStoneGrain, mat2(1.93, 2.71, -2.71, 1.93) * stoneUV * 1.45).rgb;
            floorGrain = clamp((sCoarse.r - 0.5) * 1.55 + (sFine.g - 0.5) * 1.45, -0.48, 0.48);
            floorSpecWear = clamp(sCoarse.b * 0.58 + sFine.b * 0.42, 0.0, 1.0);

            // 识别暖金色泰坦/金属镶边 vs 暗黑石板（精准分离金属反光与哑光风化石）
            floorMetal = smoothstep(0.020, 0.28, base.r - base.b) * smoothstep(0.10, 0.38, base.r);
            float stoneMask = 1.0 - floorMetal;

            // 轻度同心雕刻石板砖缝（借鉴 bjoc UG()，补足低清 WMO 地板贴图在石板中区的立体砖缝与斜角高光）
            float fRad = length(surfacePos.xz);
            float fAng = atan(surfacePos.z, surfacePos.x) / 6.2831853 + 0.5;
            float ringIdx = floor(fRad / 5.4);
            float segCnt = max(8.0, floor(ringIdx * 4.5) + 8.0);
            float rFrac = fract(fRad / 5.4);
            float aFrac = fract(fAng * segCnt + ringIdx * 0.37);
            float gR = min(rFrac, 1.0 - rFrac) * 5.4;
            float gA = min(aFrac, 1.0 - aFrac) * 6.2831853 * max(fRad, 1.5) / segCnt;
            float seamGap = min(gR, gA);
            float slabHash = fract(sin(dot(vec2(ringIdx, floor(fAng * segCnt + ringIdx * 0.37)), vec2(127.1, 311.7))) * 43758.5453);
            floorSeamH = mix(1.0, smoothstep(0.0, 0.16, seamGap) * (0.86 + 0.24 * slabHash), stoneMask * 0.65);

            // 石材风化明暗 + 凹缝压黑 + 去除发粉发灰的塑料中间调
            base *= (0.94 + floorGrain * 0.62 * mix(1.0, 0.28, floorMetal)) * (0.76 + 0.24 * floorSeamH);
            float gray = dot(base, vec3(0.299, 0.587, 0.114));
            // 暗石微降饱和、压深阴影层次；暖金微提锻造质感
            vec3 carvedStone = pow(max(mix(vec3(gray), base, 0.78), vec3(0.0001)), vec3(1.22)) * 0.80;
            vec3 forgedGold = pow(max(base, vec3(0.0001)), vec3(1.06)) * vec3(1.12, 0.99, 0.80);
            base = mix(carvedStone, forgedGold, floorMetal * 0.86);

            // 场地外围自然阴影收敛，把视觉重心锚定在战圈
            float radialAO = 1.0 - smoothstep(30.0, 82.0, fRad) * 0.30;
            base *= radialAO;
            diffuseColor.rgb = base;
            floorLuma = dot(base, vec3(0.299, 0.587, 0.114));
          #endif`
        )
        .replace(
          '#include <roughnessmap_fragment>',
          `#include <roughnessmap_fragment>
          #ifdef USE_MAP
            // 磨损石面带细微斜射冷光反差，凹缝与粗石死哑；金属金边低粗糙度反射 IBL 棚拍光
            float stoneRough = clamp(0.88 - 0.34 * smoothstep(0.32, 0.82, floorSpecWear) - 0.12 * floorGrain + (1.0 - floorSeamH) * 0.18, 0.44, 0.95);
            float goldRough = clamp(0.34 - 0.10 * floorSpecWear, 0.20, 0.44);
            roughnessFactor = mix(stoneRough, goldRough, floorMetal);
          #endif`
        )
        .replace(
          '#include <metalnessmap_fragment>',
          `#include <metalnessmap_fragment>
          #ifdef USE_MAP
            metalnessFactor = clamp(0.04 + 0.68 * floorMetal, 0.03, 0.76);
          #endif`
        )
        .replace(
          '#include <normal_fragment_maps>',
          `#include <normal_fragment_maps>
          #ifdef USE_MAP
            if (reliefEnabled) {
              // 结合贴图亮度、高频风化石纹与雕刻砖缝生成真实斜角凹凸法线，在侧斜主光下呈现立体浮雕感
              float height = floorLuma * 0.24 + floorGrain * 0.11 * (1.0 - floorMetal * 0.55) + floorSeamH * 0.14;
              vec3 dx = dFdx(-vViewPosition), dy = dFdy(-vViewPosition);
              vec3 u = cross(dy, normal), v = cross(normal, dx);
              float det = dot(dx, u);
              vec3 slope = (u * dFdx(height) + v * dFdy(height)) * sign(det) / max(abs(det), 0.00001);
              float pavingWeight = smoothstep(0.62, 0.95, abs((vec4(normal, 0.0) * viewMatrix).y));
              normal = normalize(normal - slope * ((0.38 * floorNear + 0.32 * pavingWeight) / (1.0 + length(slope) * 0.75)));
            }
          #endif`
        )
        .replace(
          '#include <emissivemap_fragment>',
          `#include <emissivemap_fragment>
          #ifdef USE_MAP
            float distFloor = length(surfacePos.xz);
            float runePulse = 0.78 + 0.22 * sin(distFloor * 0.28 - uFloorTime * 1.45);
            // 仅在极亮冷青/金色镶嵌缝隙叠加极克制的微光（绝不压过地面技能预警）
            float blueInlay = smoothstep(0.08, 0.32, diffuseColor.b - diffuseColor.r) * smoothstep(0.18, 0.55, floorLuma);
            totalEmissiveRadiance += uFloorAccent * blueInlay * 0.42 * runePulse;
          #endif`
        )
        .replace(
          '#include <fog_fragment>',
          `#include <fog_fragment>
          #ifdef USE_FOG
            float lowMist = exp(-max(surfacePos.y + 0.5, 0.0) * 0.20);
            float outerHaze = smoothstep(52.0, 128.0, length(surfacePos.xz)) * smoothstep(22.0, 115.0, length(vViewPosition));
            gl_FragColor.rgb = mix(gl_FragColor.rgb, uFloorHaze, clamp(outerHaze * (0.36 + 0.32 * lowMist), 0.0, 0.62));
          #endif`
        );
  };
}

/**
 * 魔兽 11.1+ / 12.2 午夜级地面法阵着色器（Premultiplied Alpha: One, OneMinusSrcAlpha）：
 * 同一遍渲染即可同时输出「深色暗墨压底（压暗石板形成强烈轮廓对比）」与「HDR 高亮锐利外缘/倒计时波/符文」，
 * 彻底消除过往普通半透明叠加发灰发白、糊住地板纹理的问题；完整区分 Type 0..10 全部 11 类机制语意。
 */
export const WOW_ZONE_FRAG_V2 = `
varying vec2 v;
uniform vec3 tint;
uniform float type, prog, alpha, halfArc, spin;
uniform sampler2D uSpellTex;

float aaBand(float d, float w) {
  return 1.0 - smoothstep(w, w + max(0.004, fwidth(d) * 1.35), abs(d));
}

void main() {
  float r = length(v);
  float a = atan(v.x, v.y);
  if (r > 1.0) discard;

  float t = spin;
  float around = a / 6.2831853 + 0.5;
  float fw = max(0.004, fwidth(r));

  // 双层反向流动法术贴图（极坐标 + 旋转平面），相乘产出暴雪式锐利魔法丝缕而非模糊灰雾
  vec2 polarA = vec2(around * 3.0 + t * 0.06, r * 1.25 - t * 0.24);
  vec2 polarB = vec2(around * 4.0 - t * 0.08, r * 1.85 + t * 0.16);
  vec3 texA = texture2D(uSpellTex, polarA).rgb;
  vec3 texB = texture2D(uSpellTex, polarB).rgb;
  float c = cos(t * 0.22), s = sin(t * 0.22);
  vec2 rotUv = vec2(v.x * c - v.y * s, v.x * s + v.y * c) * 0.62 + 0.5;
  vec3 discTex = texture2D(uSpellTex, rotUv).rgb;
  vec3 discTex2 = texture2D(uSpellTex, rotUv * 1.65 - vec2(t * 0.09, -t * 0.07)).rgb;

  float wisp = clamp(texA.r * texB.g * 2.1 + texA.g * 0.35, 0.0, 1.0);
  float cloud = clamp(discTex.r * 0.62 + discTex2.r * 0.38, 0.0, 1.0);
  float vein = clamp(discTex.g * discTex2.r * 1.85, 0.0, 1.0);
  float sparks = discTex2.b;

  vec3 darkInk = mix(vec3(0.014, 0.010, 0.028), tint * 0.14, 0.42);
  vec3 richCol = tint * 0.96;
  vec3 borderCol = mix(tint * 1.12, vec3(1.0, 0.96, 0.90), 0.18);
  vec3 hotCol = mix(tint * 1.22, vec3(1.0, 0.96, 0.90), 0.24);

  // ── Type 0: 暴雪 11.1+ 标准预警圆 / 陨石 / 点名躲避圈（暗墨压边槽 + 锐利高饱和外唇 + 清晰透出石板 + 倒计时推进环）──
  if (type < 0.5) {
    float lipW = clamp(1.7 * fw, 0.014, 0.038);
    float lip = smoothstep(1.0 - lipW, 1.0 - lipW * 0.35, r) * smoothstep(1.0, 1.0 - fw * 0.6, r);
    float darkInset = smoothstep(1.0 - lipW * 2.8, 1.0 - lipW * 1.02, r) * (1.0 - lip);
    float innerGlow = exp(-max(0.0, 1.0 - lipW - r) * 16.0) * (0.42 + 0.58 * texA.r);
    float pRad = clamp(prog, 0.0, 0.985) * (1.0 - lipW * 0.8);
    float hasProg = smoothstep(0.02, 0.08, prog);
    float filled = smoothstep(pRad + 0.018, pRad - 0.014, r) * hasProg;
    float progLine = (1.0 - smoothstep(0.004, 0.013 + fw, abs(r - pRad))) * hasProg;
    float urgent = smoothstep(0.74, 0.98, prog) * (0.5 + 0.5 * sin(t * 16.0));
    float runeArc = aaBand(r - 0.78, 0.005) * smoothstep(0.18, 0.62, sin(a * 6.0 - t * 1.1)) * 0.45;

    // 暗墨压底（压暗石板让边界锐利弹出，中心高度通透完整保留石板雕纹）
    float shadowA = clamp((darkInset * 0.78 + (0.06 + 0.09 * filled) * (0.50 + 0.50 * cloud)) * alpha, 0.0, 0.78);
    vec3 premul = darkInk * shadowA;
    // 克制 HDR 亮度防止 Bloom 漂白，保持浓郁法术色相与锐利边缘
    vec3 glow = richCol * ((0.08 + 0.13 * filled) * wisp + innerGlow * 0.30 + runeArc * 0.38 + sparks * 0.22 * filled);
    glow += hotCol * (progLine * (0.78 + 0.22 * urgent) + lip * (0.88 + 0.18 * urgent));
    glow += borderCol * (lip * 0.20);
    float outA = clamp(shadowA + (lip * 0.92 + progLine * 0.70 + innerGlow * 0.20 + wisp * 0.10) * alpha, 0.0, 0.94);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 1: 正面扇形劈砍 / 深渊吐息 / 半场喷发（暗影衬底 + 双侧锐利导轨 + 径向急流丝缕 + 推进波峰）──
  if (type < 1.5) {
    float side = (halfArc - abs(a)) * r;
    if (side < 0.0) discard;
    float sideFw = max(0.004, fwidth(side));
    float sideLip = 1.0 - smoothstep(0.006, 0.018 + sideFw, side);
    float sideDark = smoothstep(0.072, 0.016, side) * (1.0 - sideLip);
    float arcW = clamp(1.7 * fw, 0.014, 0.036);
    float arcLip = smoothstep(1.0 - arcW, 1.0 - arcW * 0.35, r);
    float arcDark = smoothstep(1.0 - arcW * 2.6, 1.0 - arcW, r) * (1.0 - arcLip);

    vec3 flowA = texture2D(uSpellTex, vec2(a * 1.4, r * 1.8 - t * 0.95)).rgb;
    vec3 flowB = texture2D(uSpellTex, vec2(a * 2.6 + 0.3, r * 2.4 - t * 1.35)).rgb;
    float streak = clamp(flowA.g * flowB.r * 2.2, 0.0, 1.0);
    float pRad = clamp(prog, 0.0, 0.98) * 0.96;
    float surge = smoothstep(pRad + 0.03, pRad - 0.06, r) * smoothstep(0.02, 0.1, prog);
    float pWave = (1.0 - smoothstep(0.005, 0.018 + fw, abs(r - pRad))) * smoothstep(0.02, 0.1, prog);

    float shadowA = clamp((0.18 + 0.16 * surge + (sideDark + arcDark) * 0.64) * alpha, 0.0, 0.80);
    vec3 premul = darkInk * shadowA;
    vec3 glow = richCol * (0.14 * flowA.r + streak * (0.40 + 0.36 * surge) + exp(-side * 18.0) * 0.24);
    glow += hotCol * (sideLip * 0.82 + arcLip * 0.88 + pWave * 0.84);
    float outA = clamp(shadowA + (sideLip * 0.88 + arcLip * 0.90 + pWave * 0.62 + streak * 0.20) * alpha, 0.0, 0.93);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 2: 扩散冲击波环（锐利等离子前沿 + 拖尾能量雾与碎屑火花）──
  if (type < 2.5) {
    float crest = exp(-abs(r - 0.935) * 34.0);
    float sharpRim = 1.0 - smoothstep(0.006, 0.018 + fw, abs(r - 0.945));
    float wake = smoothstep(0.42, 0.94, r) * smoothstep(1.0, 0.94, r);
    float darkWake = wake * (0.32 + 0.45 * texA.r) * 0.45;
    vec3 premul = darkInk * darkWake * alpha;
    vec3 glow = richCol * (wake * (0.34 * wisp + 0.22 * texA.r) + wake * sparks * 0.42) + hotCol * (crest * 0.95 + sharpRim * 1.10);
    float outA = clamp((darkWake + crest * 0.65 + sharpRim * 0.85 + wake * wisp * 0.24) * alpha, 0.0, 0.92);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 3: 受击 / 落点瞬间爆发（炽白核心 + 冲击环 + 焦痕暗圈）──
  if (type < 3.5) {
    float fade = 1.0 - smoothstep(0.50, 1.0, prog);
    float scorch = exp(-r * 2.4) * 0.55 * fade;
    float burst = exp(-r * 4.2) * (0.65 + 0.45 * vein) * fade;
    float ringR = 0.22 + prog * 0.72;
    float ring = exp(-abs(r - ringR) * 26.0) * (0.35 + 0.65 * fade);
    vec3 premul = darkInk * scorch * alpha;
    vec3 glow = richCol * (burst * 0.9 + ring * 0.75) + hotCol * (burst * 1.1 + ring * 0.85);
    float outA = clamp((scorch + (burst * 0.55 + ring * 0.72)) * alpha, 0.0, 0.92);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 4: 地面直线预警光道（bjoc 风格高对比暗墨中轴 + 灼亮双导轨 + 沿轴脉冲）──
  if (type < 4.5) {
    float x = abs(v.x);
    if (x > 0.068 || v.y < 0.0) discard;
    float nx = x / 0.068;
    float rail = 1.0 - smoothstep(0.76, 0.96, nx);
    float railGlow = smoothstep(0.72, 0.90, nx) * smoothstep(1.0, 0.92, nx);
    float core = exp(-nx * nx * 16.0);
    vec3 flow = texture2D(uSpellTex, vec2(nx * 1.5, v.y * 2.2 - t * 1.25)).rgb;
    float shadowA = clamp((0.36 + 0.26 * core) * (1.0 - smoothstep(0.92, 1.0, nx)) * alpha, 0.0, 0.76);
    vec3 premul = darkInk * shadowA;
    vec3 glow = richCol * (core * (0.55 + 0.55 * flow.g + 0.35 * prog) + rail * 0.12 * flow.r) + hotCol * (railGlow * 1.25 + core * flow.b * 0.65);
    float outA = clamp(shadowA + (railGlow * 0.85 + core * 0.35) * alpha, 0.0, 0.92);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 5: 分摊圈 / 承伤圈（bjoc DC() 风格：暗墨衬边外环 + 纤细顺时针倒计时能量带 + 锐利八向光耀辐条 + 清晰透出石板）──
  if (type < 5.5) {
    float lipW = clamp(1.7 * fw, 0.014, 0.036);
    float rim = (1.0 - smoothstep(lipW, lipW + fw * 1.4, 1.0 - r)) * step(r, 1.0);
    float darkFrame = smoothstep(1.0 - lipW * 3.1, 1.0 - lipW * 1.02, r) * (1.0 - rim);
    // 顺时针充能/倒计时能量带（r ~ 0.885，更纤细精致且绝不触发过曝白环）
    float band = 1.0 - smoothstep(0.022, 0.022 + fw * 1.3, abs(r - 0.885));
    float arcFill = prog > 0.02 ? mix(0.20, 1.0, step(around, clamp(prog, 0.04, 1.0))) : 0.82;
    band *= arcFill;
    // 8 向纤细光耀辐条 + 刻度齿（不遮挡地板砖缝）
    float spokes = pow(max(0.0, cos(a * 4.0 + t * 0.52)), 76.0) * smoothstep(0.24, 0.44, r) * smoothstep(0.80, 0.66, r);
    float ticks = step(0.62, fract(around * 16.0 - t * 0.06)) * (1.0 - smoothstep(0.012, 0.012 + fw, abs(r - 0.78)));
    float urgent = smoothstep(0.72, 0.98, prog) * (0.5 + 0.5 * sin(t * 14.0));

    float shadowA = clamp((darkFrame * 0.78 + (0.04 + 0.055 * cloud) * smoothstep(1.0, 0.32, r)) * alpha, 0.0, 0.66);
    vec3 premul = darkInk * shadowA;
    vec3 glow = richCol * (wisp * 0.16 + band * 0.52 + ticks * 0.38 + exp(-max(0.0, 1.0 - r) * 14.0) * 0.18);
    glow += hotCol * (rim * (0.90 + 0.20 * urgent) + spokes * 0.42 + band * 0.14);
    float outA = clamp(shadowA + (rim * 0.92 + band * 0.50 + spokes * 0.26 + ticks * 0.20) * alpha, 0.0, 0.90);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 6: 引力坍缩 / 黑洞吸引 / 倒计时内缩 ──
  if (type < 6.5) {
    float turn = a + 3.1 * log(r * 4.5 + 1.0) - t * 1.65;
    vec3 spA = texture2D(uSpellTex, vec2(turn / 6.2831853 * 2.0, r * 1.6 + t * 0.45)).rgb;
    float arms = pow(max(0.0, 0.5 + 0.5 * cos(3.0 * turn + (spA.r - 0.5) * 2.2)), 2.2);
    float shrinkR = (1.0 - clamp(prog, 0.0, 0.95)) * 0.94;
    float shrinkRing = 1.0 - smoothstep(0.008, 0.022 + fw, abs(r - shrinkR));
    float lip = smoothstep(0.94, 0.99, r);
    float hole = smoothstep(0.28, 0.05, r);

    float shadowA = clamp((hole * 0.88 + 0.24 * smoothstep(1.0, 0.35, r)) * alpha, 0.0, 0.90);
    vec3 premul = vec3(0.008, 0.004, 0.018) * shadowA;
    vec3 glow = richCol * (arms * (0.45 + 0.65 * spA.g) * smoothstep(0.08, 0.32, r) + lip * 0.65) + hotCol * (shrinkRing * 1.15 + lip * 0.55);
    float outA = clamp(shadowA + (arms * 0.35 + shrinkRing * 0.78 + lip * 0.75) * alpha, 0.0, 0.94);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 7: 碎裂大地 / 炽热地裂 ──
  if (type < 7.5) {
    float branch = abs(fract((a + (discTex.r - 0.5) * 1.05) * 0.9549) - 0.5);
    float crack = (1.0 - smoothstep(0.014, 0.075 * (1.0 - r * 0.52), branch)) * smoothstep(0.94, 0.14, r);
    float scorch = smoothstep(0.98, 0.26, r + (discTex.r - 0.5) * 0.26);
    float shadowA = clamp(scorch * 0.78 * alpha, 0.0, 0.84);
    vec3 premul = vec3(0.025, 0.018, 0.022) * shadowA;
    vec3 glow = richCol * (crack * 0.85 + vein * scorch * 0.35) + hotCol * (crack * 1.15 * (0.82 + 0.18 * sin(t * 4.5 + r * 8.0)));
    float outA = clamp(shadowA + crack * 0.85 * alpha, 0.0, 0.94);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 8: 召唤法阵 / 符文封印 ──
  if (type < 8.5) {
    float outerR = aaBand(r - 0.95, 0.012);
    float midR = aaBand(r - 0.76, 0.007);
    float innerR = aaBand(r - 0.42, 0.006);
    float hex = aaBand(r - (0.58 + 0.12 * cos(a * 6.0 + t * 0.7)), 0.007);
    float runeTicks = step(0.46, fract(around * 24.0 - t * 0.08)) * (1.0 - smoothstep(0.04, 0.05 + fw, abs(r - 0.855)));
    float shadowA = clamp((0.16 + 0.14 * cloud) * smoothstep(1.0, 0.55, r) * alpha, 0.0, 0.58);
    vec3 premul = darkInk * shadowA;
    vec3 glow = richCol * (wisp * 0.28 + midR * 0.7 + innerR * 0.55 + runeTicks * 0.55) + hotCol * (outerR * 1.2 + hex * 0.95);
    float outA = clamp(shadowA + (outerR * 0.9 + midR * 0.55 + hex * 0.65 + runeTicks * 0.38) * alpha, 0.0, 0.92);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 9: 宇宙/虚空对数螺线漩涡（bjoc Cosmicism 风格）──
  if (type < 9.5) {
    float turn = a + 2.7 * log(r * 5.2 + 1.0) - t * 0.75;
    vec3 nTex = texture2D(uSpellTex, vec2(cos(turn) * r * 0.55 + 0.5, sin(turn) * r * 0.55 + 0.5)).rgb;
    float arm = pow(max(0.0, 0.5 + 0.5 * cos(2.0 * turn + (nTex.r - 0.5) * 2.4)), 2.2);
    float lip = smoothstep(0.92, 0.985, r) * smoothstep(1.0, 0.985, r);
    float edgeMask = smoothstep(1.0, 0.86, r);
    float shadowA = clamp(edgeMask * (0.62 + 0.22 * (1.0 - arm)) * alpha, 0.0, 0.86);
    vec3 premul = vec3(0.012, 0.008, 0.030) * shadowA;
    vec3 glow = richCol * (arm * (0.52 + 0.68 * nTex.g) * edgeMask + lip * 0.75) + hotCol * (sparks * arm * 0.85 + lip * 0.72 + exp(-r * 4.5) * 0.35);
    float outA = clamp(shadowA + (lip * 0.85 + arm * 0.35) * alpha, 0.0, 0.94);
    gl_FragColor = vec4(premul + glow * alpha, outA);
    #include <colorspace_fragment>
    return;
  }

  // ── Type 10: 有机扩散黑水 / 虚空池 / 腐化毒池（不规则扭曲边缘 + 深墨油亮池芯 + 发光毒脉）──
  float border = 0.89 + 0.085 * (discTex.r - 0.5) + 0.035 * sin(a * 5.0 - t * 0.9);
  if (r > border) discard;
  float edgeIn = smoothstep(border, border - 0.14, r);
  float wetRim = exp(-abs(r - (border - 0.025)) * 28.0);
  float shadowA = clamp(edgeIn * (0.72 + 0.18 * cloud) * alpha, 0.0, 0.88);
  vec3 premul = mix(vec3(0.012, 0.008, 0.024), tint * 0.18, cloud * 0.5) * shadowA;
  vec3 glow = richCol * (vein * edgeIn * 0.68 + wetRim * 0.88) + hotCol * (wetRim * 0.52 + sparks * vein * 0.45);
  float outA = clamp(shadowA + wetRim * 0.72 * alpha, 0.0, 0.94);
  gl_FragColor = vec4(premul + glow * alpha, outA);
  #include <colorspace_fragment>
}
`;

export function createWowZoneDecalMaterial(timeUniform, initialTint = 0x4df5a8, initialType = 0.0) {
  return new THREE.ShaderMaterial({
    uniforms: {
      tint: { value: new THREE.Color(initialTint) },
      alpha: { value: 0.92 },
      type: { value: initialType },
      halfArc: { value: 0.7 },
      prog: { value: 0.0 },
      spin: timeUniform,
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    polygonOffset: true,
    polygonOffsetFactor: -3,
    polygonOffsetUnits: -3,
    vertexShader: 'varying vec2 v; void main(){ v = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: WOW_ZONE_FRAG_V2,
  });
}

/**
 * 将引擎内置的像素贴花 ShaderMaterial 无损升级为暴雪 Premultiplied Alpha 高精着色器，
 * 并在切回像素版时 100% 还原原混合模式与原着色器。
 */
export function upgradeSharedZoneDecalShader(material) {
  const orig = material?.fragmentShader;
  if (!material?.isShaderMaterial || !orig || !material.uniforms?.halfArc || !material.uniforms?.tint || !material.uniforms?.type) return null;
  if (orig === WOW_ZONE_FRAG_V2) return null;
  const origBlending = material.blending;
  const origSrc = material.blendSrc;
  const origDst = material.blendDst;
  const origEq = material.blendEquation;
  const spellTex = createSpellNoiseTexture();
  return {
    material,
    orig,
    setReal3d(on) {
      if (on) {
        if (!material.uniforms.uSpellTex) material.uniforms.uSpellTex = { value: spellTex };
        material.blending = THREE.CustomBlending;
        material.blendEquation = THREE.AddEquation;
        material.blendSrc = THREE.OneFactor;
        material.blendDst = THREE.OneMinusSrcAlphaFactor;
        if (material.fragmentShader !== WOW_ZONE_FRAG_V2) {
          material.fragmentShader = WOW_ZONE_FRAG_V2;
          material.needsUpdate = true;
        }
      } else {
        material.blending = origBlending;
        material.blendEquation = origEq;
        material.blendSrc = origSrc;
        material.blendDst = origDst;
        if (material.fragmentShader !== orig) {
          material.fragmentShader = orig;
          material.needsUpdate = true;
        }
      }
    },
  };
}

/**
 * 3D 分摊立体光柱材质（借鉴 bjoc.dev Cosmicism Beacon）：
 * 柔和的 Fresnel 侧壁羽化 + 向上涌动的能量流丝 + 顶部自然淡出，让地面分摊圈具有真实 3D 体积感而不挡人物。
 */
export function createSoakBeaconMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0x4df5a8) },
      uTime: timeUniform,
      uAlpha: { value: 0.55 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      varying vec3 vLocal, vN, vV;
      void main() {
        vLocal = position;
        vec4 eye = modelViewMatrix * vec4(position, 1.0);
        vN = normalize(normalMatrix * normalize(vec3(position.x, 0.0, position.z)));
        vV = normalize(-eye.xyz);
        gl_Position = projectionMatrix * eye;
      }`,
    fragmentShader: `
      varying vec3 vLocal, vN, vV;
      uniform vec3 uColor;
      uniform float uTime, uAlpha;
      uniform sampler2D uSpellTex;
      void main() {
        float a = atan(vLocal.z, vLocal.x) / 6.2831853 + 0.5;
        float soft = abs(dot(normalize(vN), normalize(vV)));
        vec3 n = texture2D(uSpellTex, vec2(a * 3.0, vLocal.y * 1.4 - uTime * 0.42)).rgb;
        float hFade = pow(max(0.0, 1.0 - vLocal.y), 1.85) * smoothstep(0.0, 0.08, vLocal.y);
        float curtain = hFade * (0.28 + 0.85 * n.g * n.r + 0.35 * n.b);
        float aOut = clamp(curtain * soft * soft * uAlpha, 0.0, 0.72);
        vec3 col = mix(uColor, vec3(1.0, 0.97, 0.90), n.g * 0.35);
        gl_FragColor = vec4(col * aOut, aOut);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 贴地虚空裂隙/射线通道贴花（Premultiplied Alpha，彻底替代悬浮塑料荧光管）：
 * 锯齿状有机扭曲暗墨裂口 + 双侧跳动电弧能量丝缕 + 焦黑地面暗影 + 柔和尖削两端。
 */
export function createGroundVoidRayMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0xd946ef) },
      uTime: timeUniform,
      uLen: { value: 24.0 },
      uWarn: { value: 0.0 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    polygonOffset: true,
    polygonOffsetFactor: -4,
    polygonOffsetUnits: -4,
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform vec3 uColor;
      uniform float uTime, uLen, uWarn;
      uniform sampler2D uSpellTex;
      void main() {
        float u = vUv.y;
        float endFade = smoothstep(0.0, 0.085, u) * smoothstep(1.0, 0.915, u);
        float along = u * max(4.0, uLen) * 0.14;

        // 有机锯齿偏移：让贴地裂隙/射线随噪声自然扭动，彻底告别死板直尺矩形
        vec3 n1 = texture2D(uSpellTex, vec2(along * 0.72 - uTime * 0.34, vUv.x * 1.4)).rgb;
        vec3 n2 = texture2D(uSpellTex, vec2(along * 1.65 + uTime * 0.52, vUv.x * 2.4 - uTime * 0.25)).rgb;
        float jitter = ((n1.r - 0.5) * 0.26 + (n2.g - 0.5) * 0.14) * endFade * mix(1.0, 0.35, uWarn);
        float x = (vUv.x - 0.5) * 2.0 + jitter;
        float ax = abs(x);

        // 焦黑石面灼痕 + 深渊暗墨裂口中心（强对比压暗石板，绝不糊白）
        float scorch = smoothstep(0.96, 0.18, ax + (n1.r - 0.5) * 0.25) * endFade;
        float riftCore = smoothstep(0.32, 0.04, ax + (n2.r - 0.5) * 0.12) * endFade * (1.0 - uWarn * 0.65);

        // 两条缠绕跳动的锐利法术电弧丝缕 + 灼亮边界导轨
        float arcA = abs(x - 0.18 * sin(along * 5.2 - uTime * 4.8 + n1.r * 3.0));
        float arcB = abs(x + 0.18 * cos(along * 6.8 + uTime * 5.6 - n2.r * 3.2));
        float strandA = exp(-arcA * 18.0) * (0.45 + 0.85 * n2.g);
        float strandB = exp(-arcB * 22.0) * (0.35 + 0.85 * n1.g);
        float edgeRail = smoothstep(0.82, 0.62, ax) * smoothstep(0.42, 0.66, ax) * (0.45 + 0.55 * n1.g);
        float sparks = n2.b * smoothstep(0.88, 0.15, ax) * endFade;

        vec3 darkInk = mix(vec3(0.010, 0.005, 0.022), uColor * 0.12, 0.30);
        vec3 richCol = uColor * 1.15;
        vec3 hotCol = mix(uColor * 1.45, vec3(1.0, 0.96, 0.90), 0.58);

        float shadowA = clamp((scorch * (0.58 - 0.25 * uWarn) + riftCore * 0.68), 0.0, 0.88);
        vec3 premul = darkInk * shadowA;
        vec3 glow = richCol * ((strandA * 0.72 + strandB * 0.58) * (1.0 - 0.45 * uWarn) + edgeRail * (0.55 + 0.35 * uWarn) + sparks * 0.65);
        glow += hotCol * (pow(strandA, 2.2) * 0.78 + pow(strandB, 2.2) * 0.55) * (1.0 - 0.55 * uWarn);
        glow *= endFade;

        float outA = clamp(shadowA + (strandA * 0.48 + strandB * 0.36 + edgeRail * 0.42) * endFade, 0.0, 0.94);
        gl_FragColor = vec4(premul + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 贴地裂隙上方升腾的薄雾能量气帘（柔和向上羽化消散，赋予地面射线 3D 体积感却无任何硬管轮廓）。
 */
export function createGroundRayMistMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0xd946ef) },
      uTime: timeUniform,
      uLen: { value: 24.0 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform vec3 uColor;
      uniform float uTime, uLen;
      uniform sampler2D uSpellTex;
      void main() {
        float endFade = smoothstep(0.0, 0.12, vUv.x) * smoothstep(1.0, 0.88, vUv.x);
        float hFade = pow(max(0.0, 1.0 - vUv.y), 2.35) * smoothstep(0.0, 0.14, vUv.y);
        float along = vUv.x * max(4.0, uLen) * 0.16;
        vec3 n1 = texture2D(uSpellTex, vec2(along, vUv.y * 1.3 - uTime * 0.65)).rgb;
        vec3 n2 = texture2D(uSpellTex, vec2(along * 1.9 + 0.3, vUv.y * 2.1 - uTime * 1.05)).rgb;
        float wisp = clamp(n1.r * n2.g * 2.1 + n2.b * 0.45, 0.0, 1.0);
        float aOut = clamp(endFade * hFade * (0.14 + 0.62 * wisp) * 0.58, 0.0, 0.48);
        vec3 col = mix(uColor, vec3(1.0, 0.94, 1.0), n2.g * 0.32);
        gl_FragColor = vec4(col * aOut, aOut);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 空中能量流束 / 单位连线飘带着色器（多段波动丝带 + 暗墨能量鞘 + 双螺旋电弧丝，彻底告别圆柱塑料棒与死白内核）。
 */
export function createEnergyRibbonBeamMaterial(timeUniform) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(0xd946ef) },
      uTime: timeUniform,
      uLen: { value: 18.0 },
      uMode: { value: 0.0 }, // 0 = 爆发激光, 1 = 单位连线/预警丝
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
      varying vec2 vUv;
      uniform float uTime, uLen, uMode;
      void main() {
        vUv = uv;
        vec3 p = position;
        float u = uv.y;
        float arch = sin(u * 3.14159265);
        float amp = mix(0.22, 0.12, uMode) * arch;
        float wave = sin(u * max(6.0, uLen * 0.55) - uTime * 8.5) * amp;
        p.x += wave;
        p.y += cos(u * max(5.0, uLen * 0.42) + uTime * 6.5) * amp * 0.65;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
      }`,
    fragmentShader: `
      varying vec2 vUv;
      uniform vec3 uColor;
      uniform float uTime, uLen, uMode;
      uniform sampler2D uSpellTex;
      void main() {
        float u = vUv.y;
        float endFade = smoothstep(0.0, 0.075, u) * smoothstep(1.0, 0.925, u);
        float x = (vUv.x - 0.5) * 2.0;
        float ax = abs(x);
        float along = u * max(4.0, uLen) * 0.18;

        vec3 s1 = texture2D(uSpellTex, vec2(along - uTime * 1.15, vUv.x * 1.6)).rgb;
        vec3 s2 = texture2D(uSpellTex, vec2(along * 1.75 - uTime * 1.85, vUv.x * 2.4 + 0.4)).rgb;

        // 双螺旋纠缠细亮丝 + 细腻中轴脉动，完全不出现整根死白光棒
        float helixA = abs(x - 0.34 * sin(along * 6.5 - uTime * 7.5 + s1.r * 2.2));
        float helixB = abs(x + 0.34 * sin(along * 6.5 - uTime * 7.5 + 1.57 + s2.r * 2.2));
        float threadA = exp(-helixA * 14.0) * (0.55 + 0.85 * s1.g);
        float threadB = exp(-helixB * 16.0) * (0.45 + 0.85 * s2.g);
        float spine = exp(-ax * ax * mix(18.0, 32.0, uMode)) * (0.52 + 0.48 * s2.r);
        float sheath = smoothstep(1.0, 0.12, ax) * (0.35 + 0.65 * s1.r);

        vec3 darkInk = mix(vec3(0.014, 0.006, 0.032), uColor * 0.18, 0.40);
        vec3 hotCol = mix(uColor * 1.45, vec3(1.0, 0.97, 0.92), 0.52);

        float darkA = sheath * mix(0.56, 0.34, uMode) * endFade;
        vec3 premul = darkInk * darkA;
        vec3 glow = uColor * (sheath * 0.34 + (threadA * 0.85 + threadB * 0.72) + spine * 0.55);
        glow += hotCol * (pow(threadA, 2.0) * 0.68 + pow(threadB, 2.0) * 0.52 + spine * 0.48);
        glow *= mix(1.0, 0.78, uMode) * endFade;

        float outA = clamp(darkA + (threadA * 0.52 + threadB * 0.44 + spine * 0.48) * endFade, 0.0, 0.92);
        gl_FragColor = vec4(premul + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
}

// ── 全场景统一材质管线：小怪/英雄 PBR 分离与轮廓光 + 魔兽脚下光环/目标圈 + 召唤物/晶簇/幽影/传送门着色器 ──

/**
 * 为全站所有小怪、分身、英雄单位注入 PBR 材质微分离与轮廓光：
 * 1) 按贴图色相自动区分「金属护甲/金饰（高金属低粗糙反 IBL 高光）」与「暗哑布甲/甲壳/皮肤（高粗糙压实暗部）」；
 * 2) 轻微提升局部明暗对比，消除 GLB 基础材质统一发平的“塑料人偶感”；
 * 3) 注入定向菲涅尔侧逆轮廓光（小怪带冷紫/主题色轮廓，英雄带清爽暖金/天青边缘），与石板地板强分离。
 */
export function applyUnitPbrShader(material, { rimColor = 0x9ecaff, rimStrength = 0.42, isAdd = false } = {}) {
  if (!material || material.userData?.__unitPbrInjected) return material;
  material.userData = { ...(material.userData || {}), __unitPbrInjected: true };
  const prevCompile = material.onBeforeCompile;
  const prevKey = typeof material.customProgramCacheKey === 'function' ? material.customProgramCacheKey() : '';
  const rimVec = new THREE.Color(rimColor);
  material.customProgramCacheKey = () => `${prevKey}:unit-pbr-v1:${isAdd ? 1 : 0}`;
  material.onBeforeCompile = (shader, renderer) => {
    if (typeof prevCompile === 'function') prevCompile.call(material, shader, renderer);
    shader.uniforms.uUnitRimCol = { value: rimVec };
    shader.uniforms.uUnitRimPow = { value: rimStrength };
    shader.fragmentShader =
      'uniform vec3 uUnitRimCol; uniform float uUnitRimPow;\n' +
      shader.fragmentShader
        .replace(
          '#include <color_fragment>',
          `#include <color_fragment>
          float unitMetalHint = 0.0;
          #ifdef USE_MAP
            float uLuma = dot(diffuseColor.rgb, vec3(0.299, 0.587, 0.114));
            float uWarm = smoothstep(0.04, 0.24, diffuseColor.r - diffuseColor.b) * smoothstep(0.18, 0.55, diffuseColor.r);
            float uSteel = smoothstep(0.24, 0.62, uLuma) * (1.0 - smoothstep(0.08, 0.28, abs(diffuseColor.r - diffuseColor.b)));
            unitMetalHint = clamp(max(uWarm, uSteel * 0.72), 0.0, 1.0);
            // 轻微压实暗部并保留甲片高光层次，告别灰蒙塑料感
            diffuseColor.rgb = pow(max(diffuseColor.rgb, vec3(0.0001)), vec3(1.06)) * mix(1.02, 1.10, unitMetalHint);
          #endif`
        )
        .replace(
          '#include <roughnessmap_fragment>',
          `#include <roughnessmap_fragment>
          #ifdef USE_MAP
            roughnessFactor = clamp(mix(max(roughnessFactor, 0.70), min(roughnessFactor, 0.34), unitMetalHint), 0.24, 0.90);
          #endif`
        )
        .replace(
          '#include <metalnessmap_fragment>',
          `#include <metalnessmap_fragment>
          #ifdef USE_MAP
            metalnessFactor = clamp(mix(0.06, 0.66, unitMetalHint), 0.04, 0.72);
          #endif`
        )
        .replace(
          '#include <emissivemap_fragment>',
          `#include <emissivemap_fragment>
          vec3 uV = normalize(vViewPosition);
          vec3 uN = normalize(normal);
          float uRim = pow(1.0 - clamp(abs(dot(uN, uV)), 0.0, 1.0), 2.8);
          float uTop = smoothstep(-0.25, 0.85, uN.y);
          totalEmissiveRadiance += uUnitRimCol * (uRim * uUnitRimPow * (0.45 + 0.55 * uTop));`
        );
  };
  material.needsUpdate = true;
  return material;
}

/**
 * 魔兽脚下柔和发光定位环（Premultiplied Alpha：暗墨细描边 + 抗锯齿发光芯 + 轻微呼吸流光）。
 * 暴露 .color 与 .opacity 代理属性，兼容所有既有的 ring.material.color.setHex(...) 调用。
 */
export function createSoftUnitRingMaterial(colorHex = 0x4cc9ff, timeUniform = null, { opacity = 0.78, innerR = 0.72, outerR = 0.92 } = {}) {
  const col = new THREE.Color(colorHex);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: col },
      uTime: timeUniform || { value: 0 },
      uAlpha: { value: opacity },
      uInner: { value: innerR },
      uOuter: { value: outerR },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    polygonOffset: true,
    polygonOffsetFactor: -3,
    polygonOffsetUnits: -3,
    vertexShader: 'varying vec2 v; void main(){ v = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `
      varying vec2 v;
      uniform vec3 uColor;
      uniform float uTime, uAlpha, uInner, uOuter;
      void main() {
        float r = length(v);
        if (r > 1.0 || uAlpha < 0.01) discard;
        float a = atan(v.y, v.x);
        float fw = max(0.008, fwidth(r));
        float mid = (uInner + uOuter) * 0.5;
        float halfW = max(0.02, (uOuter - uInner) * 0.5);
        float d = abs(r - mid);
        // 暗墨包边（在亮石与暗石上均利落清晰）+ 抗锯齿发光带
        float darkEdge = (1.0 - smoothstep(halfW * 1.15, halfW * 2.25 + fw, d));
        float coreBand = 1.0 - smoothstep(halfW * 0.45, halfW + fw * 1.2, d);
        float shimmer = 0.84 + 0.16 * sin(a * 4.0 - uTime * 2.2);
        float innerMist = smoothstep(uInner, uInner * 0.42, r) * 0.08;

        vec3 darkInk = mix(vec3(0.015, 0.012, 0.028), uColor * 0.12, 0.35);
        vec3 hot = mix(uColor * 1.28, vec3(1.0, 0.98, 0.94), 0.36);

        float shadowA = clamp((darkEdge * 0.65 + innerMist) * uAlpha, 0.0, 0.72);
        vec3 premul = darkInk * shadowA;
        vec3 glow = (uColor * (coreBand * 0.65 + innerMist * 0.5) + hot * (coreBand * 0.72 * shimmer)) * uAlpha;
        float outA = clamp(shadowA + coreBand * 0.78 * uAlpha, 0.0, 0.92);
        gl_FragColor = vec4(premul + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
  mat.color = col;
  Object.defineProperty(mat, 'opacity', {
    get() { return mat.uniforms.uAlpha.value; },
    set(v) { mat.uniforms.uAlpha.value = v; },
    configurable: true,
  });
  return mat;
}

/**
 * 魔兽经典首领目标锁定圈着色器（通透露石板 + 暗墨双槽锐利红环 + 四向刻痕 + 内圈慢旋虚弧 + 正前指向三角）。
 */
export function createWoWTargetRingMaterial(colorHex = 0xff4636, timeUniform = null) {
  const col = new THREE.Color(colorHex);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: col },
      uTime: timeUniform || { value: 0 },
      uShowFacing: { value: 1.0 },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    polygonOffset: true,
    polygonOffsetFactor: -4,
    polygonOffsetUnits: -4,
    vertexShader: 'varying vec2 v; void main(){ v = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `
      varying vec2 v;
      uniform vec3 uColor;
      uniform float uTime, uShowFacing;
      void main() {
        // 平面半径映射到 1.50（主圈落在 r = 0.68，预留空间绘制正前箭头与左右刻痕）
        vec2 p = v * 1.50;
        float r = length(p);
        if (r > 1.48) discard;
        float a = atan(p.x, p.y); // p.y 对应 +Z（经 rotateX(-PI/2) 后需用 -v.y 指向 +Z）
        float fw = max(0.008, fwidth(r));

        // 1) 主目标细环（r = 0.98）+ 暗墨描边槽
        float ringD = abs(r - 0.98);
        float ringDark = 1.0 - smoothstep(0.036, 0.078 + fw, ringD);
        float ringCore = 1.0 - smoothstep(0.012, 0.030 + fw, ringD);
        // 2) 内侧柔和旋转刻度细弧（r = 0.84）
        float innerArc = (1.0 - smoothstep(0.006, 0.014 + fw, abs(r - 0.84))) * smoothstep(0.15, 0.55, sin(a * 4.0 + uTime * 0.9)) * 0.48;
        // 3) 左右与后方三向魔兽定位刻痕
        float sideNotch = (1.0 - smoothstep(0.022, 0.042 + fw, abs(p.y))) * smoothstep(0.96, 1.02, abs(p.x)) * smoothstep(1.18, 1.12, abs(p.x));
        // 4) 正前方指向箭头（uv.y = 0 -> 局部 +Z，因此 p.y < 0 为 +Z 正前方）
        float fz = -p.y;
        float tri = step(0.99, fz) * step(fz, 1.38) * (1.0 - smoothstep(0.0, 0.030 + fw, abs(p.x) - (1.38 - fz) * 0.66));
        float triEdge = tri * smoothstep(0.99, 1.08, fz) * uShowFacing;
        float triDark = step(0.95, fz) * step(fz, 1.42) * (1.0 - smoothstep(0.0, 0.068 + fw, abs(p.x) - (1.42 - fz) * 0.70)) * uShowFacing;

        float innerTint = smoothstep(0.96, 0.52, r) * 0.04;
        vec3 darkInk = mix(vec3(0.02, 0.006, 0.008), uColor * 0.10, 0.3);
        vec3 hotCol = mix(uColor * 1.14, vec3(1.0, 0.92, 0.86), 0.22);

        float shadowA = clamp(ringDark * 0.78 + triDark * 0.66 + sideNotch * 0.48 + innerTint, 0.0, 0.82);
        vec3 premul = darkInk * shadowA;
        vec3 glow = uColor * (ringCore * 0.62 + innerArc * 0.45 + sideNotch * 0.65 + triEdge * 0.64 + innerTint * 0.45);
        glow += hotCol * (ringCore * 0.42 + triEdge * 0.42);
        float outA = clamp(shadowA + ringCore * 0.86 + triEdge * 0.82 + sideNotch * 0.65 + innerArc * 0.32, 0.0, 0.94);
        if (outA < 0.01) discard;
        gl_FragColor = vec4(premul + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
  mat.color = col;
  return mat;
}

/**
 * 魔兽真实虚空/奥术幽影分身着色器（深邃暗墨内核 + 高亮菲涅尔轮廓 + 向上漂浮的能量烟缕，彻底告别半透明果冻塑料）。
 */
export function createSpectralGhostMaterial(colorHex = 0xa855f7, timeUniform = null) {
  const col = new THREE.Color(colorHex);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: col },
      uTime: timeUniform || { value: 0 },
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
      varying vec3 vN, vV, vWorld;
      void main() {
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vWorld = wp.xyz;
        vec4 mv = viewMatrix * wp;
        vN = normalize(normalMatrix * normal);
        vV = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vN, vV, vWorld;
      uniform vec3 uColor;
      uniform float uTime;
      uniform sampler2D uSpellTex;
      void main() {
        float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.15);
        vec3 n1 = texture2D(uSpellTex, vec2(vWorld.x * 0.25 + vWorld.z * 0.25, vWorld.y * 0.34 - uTime * 0.42)).rgb;
        vec3 n2 = texture2D(uSpellTex, vec2(vWorld.z * 0.42 - uTime * 0.12, vWorld.y * 0.52 - uTime * 0.65)).rgb;
        float wisp = clamp(n1.r * n2.g * 2.1 + n1.g * 0.32, 0.0, 1.0);
        float baseFade = smoothstep(0.0, 0.55, vWorld.y);

        float darkA = clamp((0.52 + 0.28 * ndv) * (0.45 + 0.55 * n1.r) * baseFade, 0.0, 0.78);
        vec3 darkInk = mix(vec3(0.014, 0.006, 0.032), uColor * 0.12, 0.35);
        vec3 hot = mix(uColor * 1.4, vec3(0.98, 0.92, 1.0), 0.45);
        vec3 glow = (uColor * (fres * 1.15 + wisp * 0.55) + hot * (pow(fres, 2.2) * 0.92 + wisp * fres * 0.65)) * baseFade;
        float outA = clamp(darkA + (fres * 0.78 + wisp * 0.26) * baseFade, 0.0, 0.94);
        gl_FragColor = vec4(darkInk * darkA + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
  mat.color = col;
  return mat;
}

/**
 * 魔兽矿物晶簇/泰坦晶核/符文石着色器（深色半透内部矿核 + 发光能量晶脉 + 锐利晶面菲涅尔高光）。
 */
export function createCrystalVeinMaterial(colorHex = 0x3ec8ff, timeUniform = null, { emissiveBoost = 1.0 } = {}) {
  const col = new THREE.Color(colorHex);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: col },
      uTime: timeUniform || { value: 0 },
      uBoost: { value: emissiveBoost },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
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
      uniform float uTime, uBoost;
      uniform sampler2D uSpellTex;
      void main() {
        // 用屏幕空间偏导重构锐利晶体切面法线，呈现真实切割矿石高光
        vec3 fN = normalize(cross(dFdx(vLocal), dFdy(vLocal)));
        vec3 n = normalize(mix(normalize(vN), fN, 0.55));
        vec3 v = normalize(vV);
        float ndv = clamp(abs(dot(n, v)), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.2);
        vec3 lightDir = normalize(vec3(-0.55, 0.72, 0.42));
        float spec = pow(max(dot(reflect(-lightDir, n), v), 0.0), 32.0);
        float diff = max(dot(n, lightDir), 0.0) * 0.55 + 0.35;

        vec3 t1 = texture2D(uSpellTex, vec2(vLocal.x * 0.85 + vLocal.z * 0.85, vLocal.y * 0.75 - uTime * 0.14)).rgb;
        vec3 t2 = texture2D(uSpellTex, vec2(vLocal.z * 1.3 - uTime * 0.08, vLocal.y * 1.2 + uTime * 0.12)).rgb;
        float vein = smoothstep(0.32, 0.78, t1.g * 0.65 + t2.g * 0.55);
        float pulse = 0.82 + 0.18 * sin(uTime * 2.8 + vLocal.y * 2.2);

        vec3 deepCore = uColor * 0.10 + vec3(0.012, 0.016, 0.035);
        vec3 crystalBody = mix(deepCore, uColor * (0.26 + 0.54 * diff), 0.35 + 0.45 * ndv);
        vec3 hotEdge = mix(uColor * 1.15, vec3(0.98, 0.99, 1.0), 0.38);
        vec3 col = crystalBody + uColor * (vein * 0.42 * pulse * uBoost + fres * 0.42 * uBoost) + hotEdge * (pow(fres, 2.6) * 0.38 + spec * 0.58);
        gl_FragColor = vec4(col, 1.0);
        #include <colorspace_fragment>
      }`,
  });
  mat.color = col;
  return mat;
}

/**
 * 魔兽流动符文能量环/新月/光圈着色器（Premultiplied Alpha：暗墨能量衬底 + 流动丝缕 + 铭文刻齿 + 边缘羽化）。
 * 彻底替代全站所有纯色 MeshBasicMaterial TorusGeometry 塑料呼啦圈。
 */
export function createRunicAuraRingMaterial(colorHex = 0xc084fc, timeUniform = null, alpha = 0.86) {
  const col = new THREE.Color(colorHex);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: col },
      uTime: timeUniform || { value: 0 },
      uAlpha: { value: alpha },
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
      uniform vec3 uColor;
      uniform float uTime, uAlpha;
      uniform sampler2D uSpellTex;
      void main() {
        float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
        float soft = pow(ndv, 0.72);
        vec3 n1 = texture2D(uSpellTex, vec2(vUv.x * 4.0 - uTime * 0.42, vUv.y * 1.5)).rgb;
        vec3 n2 = texture2D(uSpellTex, vec2(vUv.x * 7.0 + uTime * 0.28, vUv.y * 2.2 - uTime * 0.22)).rgb;
        float wisp = clamp(n1.r * n2.g * 2.2 + n1.g * 0.35, 0.0, 1.0);
        float runeTick = smoothstep(0.35, 0.72, sin(vUv.x * 62.831853 - uTime * 2.4)) * 0.35;
        float coreLine = exp(-pow((vUv.y - 0.5) * 3.8, 2.0));

        vec3 darkInk = mix(vec3(0.015, 0.008, 0.032), uColor * 0.14, 0.35);
        vec3 hot = mix(uColor * 1.38, vec3(1.0, 0.96, 0.90), 0.48);

        float darkA = clamp(0.42 * soft * uAlpha, 0.0, 0.62);
        vec3 premul = darkInk * darkA;
        vec3 glow = (uColor * (wisp * 0.82 + coreLine * 0.48 + runeTick) + hot * (coreLine * wisp * 0.85 + pow(1.0 - ndv, 2.0) * 0.42)) * soft * uAlpha;
        float outA = clamp(darkA + (wisp * 0.45 + coreLine * 0.42) * soft * uAlpha, 0.0, 0.92);
        gl_FragColor = vec4(premul + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
  mat.color = col;
  Object.defineProperty(mat, 'opacity', {
    get() { return mat.uniforms.uAlpha.value; },
    set(v) { mat.uniforms.uAlpha.value = v; },
    configurable: true,
  });
  return mat;
}

/**
 * 魔兽虚空传送门 / 黑洞吸积盘漩涡着色器（Premultiplied Alpha：深渊视界 + 双臂对数螺线电弧 + 羽化外缘）。
 */
export function createVoidPortalShaderMaterial(colorHex = 0xa855f7, timeUniform = null) {
  const col = new THREE.Color(colorHex);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: col },
      uTime: timeUniform || { value: 0 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    vertexShader: 'varying vec2 v; void main(){ v = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `
      varying vec2 v;
      uniform vec3 uColor;
      uniform float uTime;
      uniform sampler2D uSpellTex;
      void main() {
        float r = length(v);
        if (r > 1.0) discard;
        float a = atan(v.y, v.x);
        float turn = a + 3.2 * log(r * 4.5 + 1.0) - uTime * 1.45;
        vec3 n = texture2D(uSpellTex, vec2(turn / 6.2831853 * 2.0, r * 1.5 - uTime * 0.35)).rgb;
        float arms = pow(max(0.0, 0.5 + 0.5 * cos(3.0 * turn + (n.r - 0.5) * 2.4)), 2.2);
        float horizon = smoothstep(0.46, 0.16, r);
        float photonRim = exp(-abs(r - 0.72) * 14.0) * (0.65 + 0.55 * n.g);
        float outerFade = 1.0 - smoothstep(0.76, 1.0, r);

        float shadowA = clamp((horizon * 0.94 + (1.0 - horizon) * 0.55) * outerFade, 0.0, 0.94);
        vec3 premul = vec3(0.008, 0.003, 0.018) * shadowA;
        vec3 hot = mix(uColor * 1.45, vec3(0.95, 0.92, 1.0), 0.45);
        vec3 glow = (uColor * (arms * (0.55 + 0.65 * n.g) * (1.0 - horizon * 0.75) + photonRim * 0.75) + hot * (photonRim * 0.85 + n.b * arms * 0.55)) * outerFade;
        float outA = clamp(shadowA + (photonRim * 0.68 + arms * 0.32) * outerFade, 0.0, 0.96);
        gl_FragColor = vec4(premul + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
  mat.color = col;
  return mat;
}

/**
 * 2909「至暗之眸」专属眼球着色器（深渊竖瞳 + 脉动紫绯虹膜裂纹 + 外层虚空日冕）。
 */
export function createEyeOfMidnightMaterial(timeUniform = null) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform || { value: 0 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    vertexShader: `
      varying vec3 vN, vV, vLocal;
      void main() {
        vLocal = normalize(position);
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        vN = normalize(normalMatrix * normal);
        vV = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vN, vV, vLocal;
      uniform float uTime;
      uniform sampler2D uSpellTex;
      void main() {
        float ndv = clamp(dot(normalize(vN), normalize(vV)), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.1);
        // 正面（+Z）生成竖裂虚空瞳孔与脉动辐射状虹膜
        vec2 irisUv = vLocal.xy;
        float ir = length(irisUv);
        float ia = atan(irisUv.y, irisUv.x);
        vec3 n = texture2D(uSpellTex, vec2(ia / 6.2831853 * 3.0 + uTime * 0.08, ir * 2.0 - uTime * 0.25)).rgb;
        float slit = smoothstep(0.11, 0.04, abs(irisUv.x) * (1.0 + 1.8 * abs(irisUv.y))) * smoothstep(0.55, 0.15, abs(irisUv.y)) * step(0.0, vLocal.z);
        float irisRing = smoothstep(0.68, 0.26, ir) * step(0.0, vLocal.z) * (1.0 - slit);
        float corona = exp(-abs(ir - 0.56) * 14.0) * step(0.0, vLocal.z);

        vec3 sclera = mix(vec3(0.05, 0.015, 0.12), vec3(0.24, 0.06, 0.42), n.r * 0.65);
        vec3 irisCol = mix(vec3(0.68, 0.16, 0.96), vec3(1.0, 0.42, 0.78), n.g * 0.75 + 0.25 * sin(uTime * 3.2));
        vec3 col = mix(sclera, irisCol * 1.25, irisRing * (0.55 + 0.45 * n.g));
        col = mix(col, vec3(0.01, 0.002, 0.02), slit * 0.95);
        col += vec3(0.95, 0.58, 1.0) * (corona * 0.75 + fres * 1.05);
        gl_FragColor = vec4(col, 1.0);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 12.1 乌拉泰克「毒液之心」有机腐化搏动心脏着色器（暗红生物甲壳 + 跃动猩红毒脉 + 潮湿高光，取代线框八面体）。
 */
export function createVenomHeartMaterial(timeUniform = null) {
  return new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform || { value: 0 },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    vertexShader: `
      varying vec3 vN, vV, vLocal;
      uniform float uTime;
      void main() {
        float beat = 1.0 + 0.055 * pow(max(0.0, sin(uTime * 3.4)), 4.0);
        vec3 p = position * beat;
        vLocal = position;
        vec4 mv = modelViewMatrix * vec4(p, 1.0);
        vN = normalize(normalMatrix * normal);
        vV = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vN, vV, vLocal;
      uniform float uTime;
      uniform sampler2D uSpellTex;
      void main() {
        vec3 n = normalize(vN);
        vec3 v = normalize(vV);
        float ndv = clamp(abs(dot(n, v)), 0.0, 1.0);
        float fres = pow(1.0 - ndv, 2.2);
        vec3 lightDir = normalize(vec3(-0.5, 0.75, 0.45));
        float spec = pow(max(dot(reflect(-lightDir, n), v), 0.0), 28.0);
        vec3 t1 = texture2D(uSpellTex, vec2(atan(vLocal.z, vLocal.x) * 0.45, vLocal.y * 0.32 - uTime * 0.16)).rgb;
        vec3 t2 = texture2D(uSpellTex, vec2(vLocal.x * 0.45 + uTime * 0.08, vLocal.y * 0.42)).rgb;
        float vein = smoothstep(0.36, 0.76, t1.g * 0.65 + t2.g * 0.55);
        float beat = 0.65 + 0.55 * pow(max(0.0, sin(uTime * 3.4)), 3.0);

        vec3 flesh = mix(vec3(0.16, 0.02, 0.05), vec3(0.46, 0.06, 0.12), t1.r * 0.7 + max(dot(n, lightDir), 0.0) * 0.4);
        vec3 pulseCol = mix(vec3(1.15, 0.18, 0.28), vec3(0.75, 1.05, 0.25), smoothstep(0.62, 0.92, t2.g) * 0.55);
        vec3 col = flesh + pulseCol * (vein * 0.95 * beat) + vec3(1.0, 0.42, 0.52) * (fres * 0.72 + spec * 0.55);
        gl_FragColor = vec4(col, 1.0);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 构建单网格双正交波动丝带几何体（合并水平+垂直两张分段平面，沿 Z 轴 [-0.5, 0.5]），
 * 让 12.2 实战录像与机制练习的 stage.js 光束/弹道直接单网格替换为与沙盘完全一致的波动能量丝带。
 */
export function createCrossedRibbonGeometry(width = 1.05, segs = 24) {
  const g1 = new THREE.PlaneGeometry(width, 1, 1, segs).rotateX(-Math.PI / 2);
  const g2 = new THREE.PlaneGeometry(width, 1, 1, segs).rotateX(-Math.PI / 2).rotateZ(Math.PI / 2);
  const pos1 = g1.attributes.position.array, pos2 = g2.attributes.position.array;
  const uv1 = g1.attributes.uv.array, uv2 = g2.attributes.uv.array;
  const idx1 = g1.index.array, idx2 = g2.index.array;
  const vCount = g1.attributes.position.count;

  const pos = new Float32Array(pos1.length + pos2.length);
  pos.set(pos1, 0); pos.set(pos2, pos1.length);
  const uv = new Float32Array(uv1.length + uv2.length);
  uv.set(uv1, 0); uv.set(uv2, uv1.length);
  const idx = new Uint16Array(idx1.length + idx2.length);
  idx.set(idx1, 0);
  for (let i = 0; i < idx2.length; i++) idx[idx1.length + i] = idx2[i] + vCount;

  const merged = new THREE.BufferGeometry();
  merged.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  merged.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
  merged.setIndex(new THREE.BufferAttribute(idx, 1));
  g1.dispose();
  g2.dispose();
  return merged;
}

/**
 * 实例化批处理统一材质工厂（兼容 THREE.InstancedMesh `instanceColor`），
 * 让 12.1 日志 3D 讲解/录像/练习及后台战斗日志 3D 回放（combat_replay_venom.js）全部圈、条、球、盾、晶簇、门与全站共用同一套视觉语言。
 */
export function createInstancedEffectMaterial(kind, timeUniform = null, alpha = 0.9) {
  const spellTex = createSpellNoiseTexture();
  const uTime = timeUniform || { value: 0 };
  const commonHead = `
    varying vec2 vUv;
    varying vec3 vN, vV, vLocal, vInstCol;
    void main() {
      vUv = uv;
      vLocal = position;
      #ifdef USE_INSTANCING_COLOR
        vInstCol = instanceColor;
      #else
        vInstCol = vec3(1.0);
      #endif
      vec4 mv = vec4(position, 1.0);
      #ifdef USE_INSTANCING
        mv = instanceMatrix * mv;
        vec3 nWorld = mat3(instanceMatrix) * normal;
      #else
        vec3 nWorld = normal;
      #endif
      mv = modelViewMatrix * mv;
      vN = normalize(normalMatrix * nWorld);
      vV = normalize(-mv.xyz);
      gl_Position = projectionMatrix * mv;
    }`;

  if (kind === 'crystal' || kind === 'blade') {
    return new THREE.ShaderMaterial({
      uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
      transparent: alpha < 0.98,
      depthWrite: alpha >= 0.95,
      side: THREE.DoubleSide,
      vertexShader: commonHead,
      fragmentShader: `
        varying vec3 vN, vV, vLocal, vInstCol;
        uniform float uTime, uAlpha;
        uniform sampler2D uSpellTex;
        void main() {
          vec3 fN = normalize(cross(dFdx(vLocal), dFdy(vLocal)));
          vec3 n = normalize(mix(normalize(vN), fN, 0.55));
          vec3 v = normalize(vV);
          float ndv = clamp(abs(dot(n, v)), 0.0, 1.0);
          float fres = pow(1.0 - ndv, 2.2);
          vec3 lightDir = normalize(vec3(-0.55, 0.72, 0.42));
          float diff = max(dot(n, lightDir), 0.0) * 0.55 + 0.30;
          float spec = pow(max(dot(reflect(-lightDir, n), v), 0.0), 28.0);
          vec3 t1 = texture2D(uSpellTex, vec2(vLocal.x * 0.9 + vLocal.z * 0.9, vLocal.y * 0.8 - uTime * 0.16)).rgb;
          float vein = smoothstep(0.32, 0.78, t1.g);
          vec3 deepCore = vInstCol * 0.12 + vec3(0.015, 0.02, 0.04);
          vec3 body = mix(deepCore, vInstCol * (0.28 + 0.55 * diff), 0.38 + 0.45 * ndv);
          vec3 hot = mix(vInstCol * 1.15, vec3(0.98, 0.99, 1.0), 0.38);
          vec3 col = body + vInstCol * (vein * 0.44 + fres * 0.45) + hot * (pow(fres, 2.5) * 0.38 + spec * 0.55);
          gl_FragColor = vec4(col, uAlpha);
          #include <colorspace_fragment>
        }`,
    });
  }

  if (kind === 'orb') {
    return new THREE.ShaderMaterial({
      uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      vertexShader: commonHead,
      fragmentShader: `
        varying vec3 vN, vV, vLocal, vInstCol;
        uniform float uTime, uAlpha;
        uniform sampler2D uSpellTex;
        void main() {
          float ndv = clamp(dot(normalize(vN), normalize(vV)), 0.0, 1.0);
          float fres = pow(1.0 - ndv, 2.1);
          vec3 n = texture2D(uSpellTex, vec2(atan(vLocal.z, vLocal.x) * 0.45 + uTime * 0.18, vLocal.y * 0.65 - uTime * 0.25)).rgb;
          vec3 deep = vInstCol * 0.22 + vec3(0.01, 0.01, 0.025);
          vec3 hot = mix(vInstCol * 1.25, vec3(1.0, 0.97, 0.92), 0.42);
          vec3 col = mix(deep, vInstCol * 1.08, 0.35 + 0.65 * n.g) + hot * (pow(ndv, 3.2) * 0.55 + fres * 0.78);
          gl_FragColor = vec4(col, clamp((0.68 + fres * 0.32) * uAlpha, 0.0, 0.96));
          #include <colorspace_fragment>
        }`,
    });
  }

  if (kind === 'shield') {
    return new THREE.ShaderMaterial({
      uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
      vertexShader: commonHead,
      fragmentShader: `
        varying vec3 vN, vV, vLocal, vInstCol;
        uniform float uTime, uAlpha;
        uniform sampler2D uSpellTex;
        void main() {
          float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
          float edge = pow(1.0 - ndv, 2.5);
          vec3 p = normalize(vLocal);
          vec3 flow = texture2D(uSpellTex, vec2(atan(p.z, p.x) * 0.48 + uTime * 0.05, p.y * 1.6 - uTime * 0.22)).rgb;
          float baseRim = smoothstep(0.18, 0.0, vLocal.y);
          vec3 hot = mix(vInstCol * 1.2, vec3(0.95, 0.99, 1.0), 0.42);
          vec3 col = vInstCol * (0.06 + 0.08 * flow.r + edge * 0.62) + hot * (edge * 0.68 + baseRim * 0.72);
          float aOut = clamp((0.06 + 0.66 * edge + 0.50 * baseRim) * max(0.75, uAlpha * 2.4), 0.0, 0.84);
          gl_FragColor = vec4(col, aOut);
          #include <colorspace_fragment>
        }`,
    });
  }

  if (kind === 'veil') {
    return new THREE.ShaderMaterial({
      uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
      vertexShader: commonHead,
      fragmentShader: `
        varying vec2 vUv;
        varying vec3 vInstCol;
        uniform float uTime, uAlpha;
        uniform sampler2D uSpellTex;
        void main() {
          vec2 d = vUv * 2.0 - 1.0;
          float r = length(d);
          if (r > 1.0) discard;
          float a = atan(d.y, d.x);
          float turn = a + 3.0 * log(r * 4.5 + 1.0) - uTime * 1.4;
          vec3 n = texture2D(uSpellTex, vec2(turn / 6.2831853 * 2.0, r * 1.5 - uTime * 0.3)).rgb;
          float arms = pow(max(0.0, 0.5 + 0.5 * cos(3.0 * turn + (n.r - 0.5) * 2.2)), 2.2);
          float horizon = smoothstep(0.45, 0.15, r);
          float rim = exp(-abs(r - 0.74) * 14.0) * (0.65 + 0.55 * n.g);
          float outer = 1.0 - smoothstep(0.78, 1.0, r);
          float shadowA = clamp((horizon * 0.92 + (1.0 - horizon) * 0.52) * outer, 0.0, 0.94);
          vec3 hot = mix(vInstCol * 1.3, vec3(0.95, 0.92, 1.0), 0.38);
          vec3 glow = (vInstCol * (arms * 0.68 * (1.0 - horizon * 0.75) + rim * 0.72) + hot * (rim * 0.72)) * outer;
          gl_FragColor = vec4(vec3(0.01, 0.004, 0.02) * shadowA + glow, clamp(shadowA + rim * 0.62 * outer, 0.0, 0.95));
          #include <colorspace_fragment>
        }`,
    });
  }

  if (kind === 'gate' || kind === 'curl') {
    return new THREE.ShaderMaterial({
      uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
      vertexShader: commonHead,
      fragmentShader: `
        varying vec2 vUv;
        varying vec3 vN, vV, vInstCol;
        uniform float uTime, uAlpha;
        uniform sampler2D uSpellTex;
        void main() {
          float ndv = clamp(abs(dot(normalize(vN), normalize(vV))), 0.0, 1.0);
          float soft = pow(ndv, 0.72);
          vec3 n1 = texture2D(uSpellTex, vec2(vUv.x * 4.0 - uTime * 0.42, vUv.y * 1.5)).rgb;
          float wisp = clamp(n1.r * n1.g * 2.4 + n1.g * 0.35, 0.0, 1.0);
          float core = exp(-pow((vUv.y - 0.5) * 3.8, 2.0));
          float darkA = clamp(0.42 * soft * uAlpha, 0.0, 0.62);
          vec3 darkInk = mix(vec3(0.015, 0.008, 0.032), vInstCol * 0.14, 0.35);
          vec3 hot = mix(vInstCol * 1.22, vec3(1.0, 0.96, 0.90), 0.32);
          vec3 glow = (vInstCol * (wisp * 0.78 + core * 0.46) + hot * (core * wisp * 0.72)) * soft * uAlpha;
          gl_FragColor = vec4(darkInk * darkA + glow, clamp(darkA + (wisp * 0.42 + core * 0.40) * soft * uAlpha, 0.0, 0.92));
          #include <colorspace_fragment>
        }`,
    });
  }

  if (kind === 'bar') {
    return new THREE.ShaderMaterial({
      uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.CustomBlending,
      blendEquation: THREE.AddEquation,
      blendSrc: THREE.OneFactor,
      blendDst: THREE.OneMinusSrcAlphaFactor,
      vertexShader: commonHead,
      fragmentShader: `
        varying vec2 vUv;
        varying vec3 vInstCol;
        uniform float uTime, uAlpha;
        uniform sampler2D uSpellTex;
        void main() {
          float ax = abs(vUv.x - 0.5) * 2.0;
          float endFade = smoothstep(0.0, 0.08, vUv.y) * smoothstep(1.0, 0.92, vUv.y);
          vec3 n1 = texture2D(uSpellTex, vec2(vUv.y * 3.0 - uTime * 1.2, vUv.x * 1.8)).rgb;
          float rail = smoothstep(0.95, 0.62, ax) * smoothstep(0.35, 0.68, ax);
          float core = exp(-ax * ax * 10.0) * (0.45 + 0.75 * n1.g);
          float shadowA = clamp((1.0 - smoothstep(0.72, 1.0, ax)) * 0.52 * endFade * uAlpha, 0.0, 0.72);
          vec3 darkInk = mix(vec3(0.015, 0.008, 0.028), vInstCol * 0.14, 0.35);
          vec3 hot = mix(vInstCol * 1.22, vec3(1.0, 0.96, 0.90), 0.32);
          vec3 glow = (vInstCol * (rail * 0.52 + core * 0.75) + hot * (core * 0.55 + rail * 0.35)) * endFade * uAlpha;
          gl_FragColor = vec4(darkInk * shadowA + glow, clamp(shadowA + (rail * 0.45 + core * 0.52) * endFade * uAlpha, 0.0, 0.92));
          #include <colorspace_fragment>
        }`,
    });
  }

  // 默认：地面圆圈/扇形/外环（arc* / ripple*，Premultiplied Alpha 暗墨包边 + 法术丝缕，绝不发灰过曝）
  return new THREE.ShaderMaterial({
    uniforms: { uTime, uAlpha: { value: alpha }, uSpellTex: { value: spellTex } },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation,
    blendSrc: THREE.OneFactor,
    blendDst: THREE.OneMinusSrcAlphaFactor,
    polygonOffset: true,
    polygonOffsetFactor: -3,
    polygonOffsetUnits: -3,
    vertexShader: commonHead,
    fragmentShader: `
      varying vec3 vLocal, vInstCol;
      uniform float uTime, uAlpha;
      uniform sampler2D uSpellTex;
      void main() {
        float r = length(vLocal.xz);
        float a = atan(vLocal.x, vLocal.z) / 6.2831853 + 0.5;
        vec3 n = texture2D(uSpellTex, vec2(a * 3.0 + uTime * 0.06, r * 1.6 - uTime * 0.22)).rgb;
        float isRim = step(0.45, uAlpha);
        float rimBand = smoothstep(0.86, 0.96, r);
        float shadowA = clamp(mix(0.14 + 0.12 * n.r, 0.52 + 0.25 * rimBand, isRim) * min(1.0, uAlpha * 1.25), 0.0, 0.78);
        vec3 darkInk = mix(vec3(0.014, 0.010, 0.028), vInstCol * 0.14, 0.40);
        vec3 hot = mix(vInstCol * 1.18, vec3(1.0, 0.96, 0.90), 0.22);
        vec3 glow = mix(
          vInstCol * (0.20 * n.g + rimBand * 0.45),
          vInstCol * (0.55 + 0.35 * n.g) + hot * 0.36,
          isRim
        ) * min(1.0, uAlpha * 1.15);
        float outA = clamp(shadowA + mix(0.18 + rimBand * 0.4, 0.76, isRim) * uAlpha, 0.0, 0.92);
        gl_FragColor = vec4(darkInk * shadowA + glow, outA);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 全站共享深渊流动星云/瘴气底面着色器（替代非毒池场地的纯色 MeshBasicMaterial，覆盖全部 12.2 与 12.1 浮空/深渊平台）。
 */
export function createAbyssalFloorMaterial(abyssHex = 0x100824, accentHex = 0x8b6cff, timeUniform = null) {
  const baseCol = new THREE.Color(abyssHex || 0x100824).multiplyScalar(0.55);
  const accCol = new THREE.Color(accentHex || 0x8b6cff).multiplyScalar(0.28);
  return new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform || { value: 0 },
      uBase: { value: baseCol },
      uAccent: { value: accCol },
      uSpellTex: { value: createSpellNoiseTexture() },
    },
    transparent: true,
    depthWrite: false,
    vertexShader: 'varying vec2 vUv; void main(){ vUv = uv * 2.0 - 1.0; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `
      varying vec2 vUv;
      uniform float uTime;
      uniform vec3 uBase, uAccent;
      uniform sampler2D uSpellTex;
      void main() {
        float r = length(vUv);
        if (r > 1.0) discard;
        float fade = smoothstep(1.0, 0.34, r);
        vec3 n1 = texture2D(uSpellTex, vUv * 1.45 + vec2(uTime * 0.015, -uTime * 0.010)).rgb;
        vec3 n2 = texture2D(uSpellTex, vUv * 2.60 - vec2(uTime * 0.012, uTime * 0.018)).rgb;
        vec3 col = mix(uBase, uAccent, clamp(n1.r * 0.62 + n2.g * 0.38, 0.0, 1.0));
        gl_FragColor = vec4(col, fade * 0.92);
        #include <colorspace_fragment>
      }`,
  });
}

/**
 * 全站共享首领施法地面符文法阵（Premultiplied Alpha Type 8）+ 身体能量核心光晕（12.2 与 12.1 通用）。
 */
export function createBossCastAura(colorHex, glowTex, timeUniform) {
  const root = new THREE.Group();
  const ringMat = createWowZoneDecalMaterial(timeUniform, colorHex || 0xffaa44, 8.0);
  ringMat.uniforms.alpha.value = 0;
  const diskGeo = new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2);
  const disk = new THREE.Mesh(diskGeo, ringMat);
  disk.position.y = 0.22;
  disk.renderOrder = 6;
  const haloMat = new THREE.SpriteMaterial({
    color: colorHex || 0xffaa44,
    map: glowTex,
    blending: THREE.AdditiveBlending,
    transparent: true,
    opacity: 0,
    depthWrite: false,
  });
  const halo = new THREE.Sprite(haloMat);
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
      ringMat.uniforms.alpha.value = smoothPower * 0.88;
      halo.position.set(0, height * 0.55, 0);
      halo.scale.setScalar(height * (1.25 + 0.12 * Math.sin(timeUniform.value * 7.5)));
      halo.material.opacity = smoothPower * 0.42;
    },
    dispose() {
      diskGeo.dispose();
      ringMat.dispose();
      haloMat.dispose();
    },
  };
}

/**
 * 全站共享团本氛围浮尘 / 火星 / 毒雾 / 虚空粒子（单次 DrawCall，12.2 与 12.1 通用）。
 */
export function createAmbientMotes(colorHex, radius, glowTex) {
  const count = 80;
  const pos = new Float32Array(count * 3);
  const speeds = new Float32Array(count);
  let seed = 12207;
  const rnd = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
  const spread = Math.max(48, (radius || 52) * 1.35);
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
    dispose() {
      geo.dispose();
      mat.dispose();
    },
  };
}
