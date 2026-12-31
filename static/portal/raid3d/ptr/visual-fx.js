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
  } else {
    // 泰坦圣殿/晶窟：深邃圣光穹顶射线与远景晶芒
    float rays = pow(max(0.0, sin(az * 6.0 + n1 * 2.2)), 6.0) * smoothstep(-0.06, 0.18, elev) * smoothstep(0.75, 0.12, elev);
    col += mix(uAccent, uAccent2, 0.5) * rays * 0.28;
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
  if (bossKey === 2904 || bossKey === 2910) mode = 1;
  else if (bossKey === 2902 || bossKey === 2905 || bossKey === 2907) mode = 2;

  const zenith = mode === 0
    ? new THREE.Color(0x04020d)
    : mode === 1
      ? new THREE.Color(0x100605)
      : new THREE.Color(0x050e1c);
  const horizon = mode === 0
    ? haze.clone().multiplyScalar(0.36).lerp(new THREE.Color(0x180a30), 0.55)
    : mode === 1
      ? new THREE.Color(0x3c160b)
      : haze.clone().multiplyScalar(0.45);
  const accent2 = mode === 0
    ? new THREE.Color(0x3a6ce8)
    : mode === 1
      ? new THREE.Color(0xff9a38)
      : new THREE.Color(0xdcb466);

  const geo = new THREE.SphereGeometry(420, 32, 20);
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: timeUniform,
      uZenith: { value: zenith },
      uHorizon: { value: horizon },
      uAccent: { value: accent },
      uAccent2: { value: accent2 },
      uMode: { value: mode },
      uPlanet: { value: bossKey === 2909 ? 1.0 : 0.0 },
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
