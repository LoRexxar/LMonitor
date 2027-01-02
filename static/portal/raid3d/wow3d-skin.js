import * as THREE from './three.module.min.js';
import { GLTFLoader } from './GLTFLoader.js';
import * as SkeletonUtils from './SkeletonUtils.js';

import { BOSS_CONFIGS, HERO_DEFS, modelUrl, fetchGlbBytes, fetchModelBytes } from './models.js?v=live32';
import {
  createStudioEnvironment,
  createCosmicSkyDome,
  createArenaVista,
  applyBossRimShader,
  applyUnitPbrShader,
  createCombatActionVfx,
  createBurstAndScorchVfx,
  createBossSignatureVfx,
  createBossCastAura,
  createAmbientMotes,
  createAbyssalFloorMaterial,
  createHdrBloomComposer,
  createAdaptiveQuality,
  attachHeroWeapons,
  createStoneMicroGrainTexture,
  applyRealisticArenaFloorShader,
  upgradeSharedZoneDecalShader,
  createSoftUnitRingMaterial,
  createWoWTargetRingMaterial,
  createVenomHeartMaterial,
  createRunicAuraRingMaterial,
} from './ptr/visual-fx.js?v=10';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const wrapAngle = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));


// 在同一光照下保留各厅的冷暖差异，升级 PMREM IBL、2048 实时柔影与洞窟天球；原像素场景动态技能点光源继续工作。
function sceneLighting(scene, root, renderer, bossKey, cfg, timeUniform, useSkyDome = true) {
  const originalFog = scene.fog;
  const originalSky = scene.background;
  const originalEnv = scene.environment;
  const originalEnvIntensity = scene.environmentIntensity;
  const originalShadowEnabled = renderer.shadowMap.enabled;
  const originalShadowType = renderer.shadowMap.type;
  const lights = scene.children.filter(o => o.isHemisphereLight || o.isDirectionalLight);
  const visible = lights.map(o => o.visible);
  const accent = new THREE.Color(cfg.rimColor);
  const haze = new THREE.Color(cfg.haze);
  const deepSky = haze.clone().multiplyScalar(0.38).lerp(new THREE.Color(0x06100e), 0.55);
  const fog = new THREE.Fog(haze.clone().multiplyScalar(0.80), 28, 185);

  const studioEnv = createStudioEnvironment(renderer, cfg);
  const skyDome = useSkyDome ? createCosmicSkyDome(bossKey, cfg, timeUniform) : null;
  if (skyDome) root.add(skyDome.mesh);

  const hemiSky = new THREE.Color(0xc4d8f0).lerp(accent, 0.22);
  const hemiGround = haze.clone().multiplyScalar(0.32).lerp(new THREE.Color(0x0f1816), 0.62);
  const ambient = new THREE.HemisphereLight(hemiSky, hemiGround, 0.54);

  const key = new THREE.DirectionalLight(0xffeacc, 3.60);
  key.position.set(-60, 46, 50);
  key.castShadow = useSkyDome;
  if (useSkyDome) {
    key.shadow.mapSize.set(2048, 2048);
    Object.assign(key.shadow.camera, { left: -48, right: 48, top: 48, bottom: -48, near: 10, far: 215 });
    key.shadow.bias = -0.00055;
    key.shadow.normalBias = 0.055;
  }

  const rim = new THREE.DirectionalLight(accent.clone().lerp(new THREE.Color(0xbce0ff), 0.48), 1.92);
  rim.position.set(50, 22, -48);
  const spellLight = new THREE.PointLight(accent, 0, 72, 1.5);
  spellLight.position.set(0, 8, 0);
  root.add(ambient, key, key.target, rim, spellLight);

  let shadowsActive = useSkyDome;
  let spellEnergy = 0;

  return {
    enable(on) {
      lights.forEach((light, i) => { light.visible = !on && visible[i]; });
      scene.fog = on ? fog : originalFog;
      if (useSkyDome) scene.background = on ? deepSky : originalSky;
      scene.environment = on ? studioEnv.texture : originalEnv;
      if ('environmentIntensity' in scene) {
        scene.environmentIntensity = on ? 0.64 : (originalEnvIntensity ?? 1);
      }
      if (useSkyDome) {
        renderer.shadowMap.enabled = on ? shadowsActive : originalShadowEnabled;
        renderer.shadowMap.type = on ? THREE.PCFSoftShadowMap : originalShadowType;
        key.castShadow = on && shadowsActive;
      }
    },
    setShadows(on) {
      if (!useSkyDome) return;
      const next = Boolean(on);
      if (next === shadowsActive) return;
      shadowsActive = next;
      renderer.shadowMap.enabled = next;
      key.castShadow = next;
      renderer.shadowMap.needsUpdate = true;
    },
    pulseSpell(casting, impact, bossPos, dt) {
      const target = impact ? 1.0 : casting ? 0.62 : 0.0;
      spellEnergy += (target - spellEnergy) * Math.min(1, dt * (impact ? 14 : 6));
      spellLight.intensity = spellEnergy * 42;
      if (bossPos) spellLight.position.set(bossPos.x, (bossPos.y || 0) + 7.5, bossPos.z);
    },
    adjust(camera) {
      // 跟随镜头时压低远处墙体反差，全景抬高时把雾推到队伍背后。
      const height = Math.max(0, camera.position.y);
      fog.near = 28 + height * 1.15;
      fog.far = fog.near + 175 + height * 0.90;
      skyDome?.sync(camera);
    },
    dispose() {
      studioEnv.dispose();
      skyDome?.dispose();
      if (useSkyDome) {
        renderer.shadowMap.enabled = originalShadowEnabled;
        renderer.shadowMap.type = originalShadowType;
      }
    },
  };
}

// WMO 地板若含透明背景压黑或黑斑边角，用同场地无缝石材按亮度平滑补底，保留原始金环与建筑镶嵌。
function inlayDarkMask(material, stoneTex, inlay) {
  stoneTex.wrapS = stoneTex.wrapT = THREE.RepeatWrapping;
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  const tint = new THREE.Color(inlay.tint || 0xffffff).multiplyScalar(0.72);
  material.customProgramCacheKey = () => key + ':live-inlay';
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

// 特效遮罩不能直接当作地面颜色。按场地坐标铺石材，保留原有镶嵌图案。
function stoneInlay(shader, stone, blend = -1) {
  shader.uniforms.stone = {value: stone};
  shader.uniforms.tileBlend = {value: blend};
  shader.vertexShader = 'varying vec2 stoneUv;\n' + shader.vertexShader.replace(
    '#include <uv_vertex>', '#include <uv_vertex>\nstoneUv = position.xz / 22.0;'
  );
  shader.fragmentShader = 'uniform sampler2D stone; uniform float tileBlend; varying vec2 stoneUv;\n' + shader.fragmentShader.replace(
    '#include <map_fragment>',
    `#include <map_fragment>
     vec3 baseStone = texture2D(stone, stoneUv).rgb * diffuse;
     diffuseColor.rgb = mix(baseStone, diffuseColor.rgb, tileBlend < 0.0 ? diffuseColor.a : tileBlend);`
  );
}

// 使用原材质的细节层，远处由 mipmap 接管，不叠加固定屏幕噪点。
function refineSurface(material, cutDepth, paving, reliefEnabled) {
  const original = material.onBeforeCompile;
  const key = material.customProgramCacheKey();
  material.customProgramCacheKey = () => key + ':surface:' + paving;
  material.onBeforeCompile = (shader, renderer) => {
    original.call(material, shader, renderer);
    shader.uniforms.cutDepth = cutDepth;
    shader.uniforms.reliefEnabled = reliefEnabled;
    shader.vertexShader = 'varying vec3 surfacePos;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>', '#include <begin_vertex>\nsurfacePos = (modelMatrix * vec4(position, 1.0)).xyz;'
    );
    if (paving) {
      // 探险者场地中的数段地砖被压进了同一小块 UV，用统一尺度消除横向拉伸。
      shader.fragmentShader = shader.fragmentShader.replace('#include <map_fragment>',
        'diffuseColor *= texture2D(map, surfacePos.xz / 22.0);');
    }
    const source = shader.uniforms.stone ? 'stone' : 'map';
    const uv = shader.uniforms.stone ? 'stoneUv' : paving ? '(surfacePos.xz / 22.0)' : 'vMapUv';
    shader.fragmentShader = 'varying vec3 surfacePos; uniform float cutDepth; uniform bool reliefEnabled;\n' + shader.fragmentShader.replace(
      '#include <clipping_planes_fragment>',
      `#include <clipping_planes_fragment>
       if (surfacePos.y > 2.35 && vViewPosition.z < cutDepth) discard;`
    ).replace('#include <color_fragment>', `#include <color_fragment>
      #ifdef USE_MAP
        float nearWeight = 1.0 - smoothstep(18., 94., length(vViewPosition));
        vec3 base = diffuseColor.rgb;
        vec3 texel = texture2D(${source}, ${uv}).rgb;
        vec3 blur = texture2D(${source}, ${uv}, 1.22).rgb;
        vec3 edge = clamp((texel - blur) * 0.56, vec3(-0.055), vec3(0.055));
        base += clamp(edge * diffuse, -base*.28, base*.41) * (.36+.64*nearWeight);
        if (reliefEnabled) {
          vec2 stonePos = surfacePos.xz + vec2(surfacePos.y, -surfacePos.y);
          vec2 grainUv = mat2(.81,.59,-.59,.81) * stonePos / 6.2;
          vec3 grain = texture2D(${source}, grainUv).rgb;
          vec3 soft = texture2D(${source}, grainUv, 2.6).rgb;
          float detail = dot((grain-soft)/(.15+soft), vec3(.24,.61,.15));
          base *= 1. + clamp(detail, -.33, .33)*nearWeight*.67;
        }
        diffuseColor.rgb = base;
      #endif`).replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
      #ifdef USE_MAP
        // 凹缝粗糙、石面轻微反光，随距离淡出。只使用贴图自身色差，避免在地面叠加假裂纹。
        if (reliefEnabled) {
          float relief = dot(diffuseColor.rgb, vec3(.23,.62,.15));
          vec3 dx = dFdx(-vViewPosition), dy = dFdy(-vViewPosition);
          vec3 u = cross(dy, normal), v = cross(normal, dx);
          float det = dot(dx, u);
          vec3 slope = (u*dFdx(relief) + v*dFdy(relief)) * sign(det) / max(abs(det), .00001);
          float pavingWeight = smoothstep(.70,.96,abs((vec4(normal,0.) * viewMatrix).y))*nearWeight;
          normal = normalize(normal - slope * ((nearWeight*.24 + pavingWeight*.19) / (1. + length(slope))));
          roughnessFactor = mix(roughnessFactor, .91-.30*smoothstep(.035,.42,relief), pavingWeight);
        }
      #endif`);
  };
}

// 仅对齐可见石台和战斗记录中的场地，不改变日志坐标、碰撞与技能范围。
function alignArena(root, key) {
  switch (Number(key)) {
    case 41:
      root.scale.x = 123.58 / 112.07;
      break;
    case 50:
      root.scale.set(147 / 121.24, 1, 144.54 / 121.24);
      root.position.x = 2;
      break;
    case 77:
      root.scale.set(112.538 / 97.24, 1, 111.377 / 97.24);
      root.position.set(0.58, 0, 1.16);
      break;
    case 78: {
      // 两翼与中央平台独立建模，保留通道及内场原点。
      const factor = 40.606 / 37.86;
      root.getObjectByName('center_platform')?.scale.set(factor, 1, factor);
      break;
    }
  }
}

// 场外毒池沿用原底面。用静态明暗表现液面，避免与移动的技能预警混淆。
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
    shader.uniforms.glow = {value: new THREE.Color(light)};
    shader.fragmentShader = 'uniform vec3 glow;\n' + shader.fragmentShader.replace(
      '#include <map_fragment>',
      `vec2 st = vMapUv;
       vec2 warp = vec2(texture2D(map, st*3.1).r, texture2D(map, st*2.8+vec2(.31,0.)).r)-.5;
       vec2 uv = st + .006*warp;
       float broad = texture2D(map, st).r*.52 + texture2D(map, uv*3.).r*.48;
       float fine = texture2D(map, uv*8.).r*.7 + texture2D(map, uv*12.).r*.3;
       float ripple = texture2D(map, uv*vec2(14.,39.)).r;
       float foam = 1. - smoothstep(.005,.075,abs(.5-fine));
       vec3 water = mix(diffuse, glow, smoothstep(.04,.95,broad*.67+fine*.19+.025));
       diffuseColor.rgb = water + (.07*foam + .15*pow(ripple,4.))*glow;`
    );
  };
  return mat;
}

// 全团和敌方共用一批渐变投影，不需要再渲染一遍骨骼或请求阴影贴图。
function contactShadows(capacity) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 96;
  const ctx = canvas.getContext('2d');
  const shade = ctx.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 0.66], [0.26, 0.49], [0.62, 0.19], [1, 0]]) {
    shade.addColorStop(stop, 'rgba(255,255,255,' + alpha + ')');
  }
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, 96, 96);
  const mesh = new THREE.InstancedMesh(
    new THREE.PlaneGeometry(2, 2).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({
      map: new THREE.CanvasTexture(canvas), color: 0x101324, transparent: true,
      depthWrite: false, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -1,
    }), capacity
  );
  mesh.count = 0;
  mesh.frustumCulled = false;
  mesh.renderOrder = -1;
  mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
  const matrix = new THREE.Matrix4();
  return {
    mesh,
    place(pos, radius) {
      const size = radius / (1 + Math.max(0, pos.y) * 0.55);
      matrix.makeScale(size * 1.22, 1, size);
      matrix.setPosition(pos.x - size * 0.16, 0.14, pos.z - size * 0.1);
      mesh.setMatrixAt(mesh.count++, matrix);
    },
  };
}

export function supportsReal3d(bossKey) {
  return Object.prototype.hasOwnProperty.call(BOSS_CONFIGS, bossKey);
}

function createGlowTexture() {
  const c = document.createElement('canvas');
  c.width = c.height = 96;
  const g = c.getContext('2d');
  const grad = g.createRadialGradient(48, 48, 0, 48, 48, 48);
  for (const [stop, alpha] of [[0, 1], [0.12, 0.78], [0.3, 0.3], [0.6, 0.08], [1, 0]]) {
    grad.addColorStop(stop, `rgba(255,255,255,${alpha})`);
  }
  g.fillStyle = grad;
  g.fillRect(0, 0, 96, 96);
  return new THREE.CanvasTexture(c);
}

function createVenomHeartMesh(glowTex, timeUniform) {
  const root = new THREE.Group();
  const core = new THREE.Group();
  root.add(core);
  const outer = new THREE.Mesh(
    new THREE.IcosahedronGeometry(2.65, 3),
    createVenomHeartMaterial(timeUniform)
  );
  outer.scale.set(0.95, 1.32, 0.95);
  outer.position.y = 3.6;
  core.add(outer);
  const rings = [];
  const ringMat = createRunicAuraRingMaterial(0xf5c868, timeUniform, 0.88);
  const toxicRingMat = createRunicAuraRingMaterial(0xff4c66, timeUniform, 0.82);
  for (let i = 0; i < 3; i++) {
    const r = new THREE.Mesh(new THREE.TorusGeometry(3.2 + i * 0.34, 0.13, 10, 40), i === 1 ? toxicRingMat : ringMat);
    r.position.y = 3.6;
    r.rotation.set(0.55 + i * 0.72, i * 0.9, 0);
    root.add(r);
    rings.push(r);
  }
  const spr = new THREE.Sprite(new THREE.SpriteMaterial({
    color: 0xff4c66, map: glowTex, blending: THREE.AdditiveBlending,
    transparent: true, opacity: 0.48, depthWrite: false,
  }));
  spr.position.set(0, 3.8, 0);
  spr.scale.set(11, 11, 1);
  root.add(spr);
  root.visible = false;
  return { root, core, rings };
}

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
  addPoly(map.area, 0x67e8b8, 0.42, 0.08);
  for (const pad of map.pads || []) addPoly(pad, 0xf2c97d, 0.45, 0.09);
  for (const br of map.bridges || []) addPoly(br, 0x7bc2d8, 0.35, 0.08);
  for (const hole of map.holes || []) addPoly(hole, 0x8b6bff, 0.55, 0.1);
  return group;
}

/**
 * Inspects engine.arena immediately after boss module create() and BEFORE encounter overlays.
 * Works across all 16 heroic/mythic modules (including mythic-41.js legacy layout).
 */
export function scanVoxelScene(engine, baseChildren = null) {
  const scene = engine.arena;
  const B = engine.D;
  const children = baseChildren || scene.children;

  let firstShaderIdx = -1;
  for (let i = 0; i < children.length; i++) {
    if (children[i].isMesh && children[i].material?.isShaderMaterial) {
      firstShaderIdx = i;
      break;
    }
  }
  if (firstShaderIdx < 0) throw new Error('Unable to locate telegraph decals in raid3d scene');

  const voxelArena = [];
  for (let i = 0; i < firstShaderIdx; i++) {
    const o = children[i];
    if (o.isLight || (o.type === 'Object3D' && o.children.length === 0)) continue;
    voxelArena.push(o);
  }

  let cursor = firstShaderIdx + 2;
  const npcEntries = [];
  const legacy41 = !(B.npcs && B.npcs.length);

  if (legacy41) {
    npcEntries.push({ group: children[cursor], shadow: children[cursor + 1], slotIdx: 0, legacyKind: 'boss' });
    cursor += 2;
  } else {
    for (let i = 0; i < B.npcs.length; i++) {
      npcEntries.push({ group: children[cursor], shadow: children[cursor + 1], slotIdx: B.npcs[i], legacyKind: null });
      cursor += 2;
    }
  }

  // Skip 2 fixed decals + 1 target indicator group, then skip all consecutive ShaderMaterial pool meshes (200 or 118)
  cursor += 3;
  while (cursor < children.length && children[cursor].isMesh && children[cursor].material?.isShaderMaterial) {
    cursor++;
  }

  const raiderEntries = [];
  for (const playerId of engine.ids) {
    if (cursor + 1 >= children.length) break;
    raiderEntries.push({ playerId, group: children[cursor], shadow: children[cursor + 1] });
    cursor += 2;
  }

  if (legacy41 && Array.isArray(B.adds)) {
    for (let i = 0; i < 2 && cursor < children.length; i++) {
      if (children[cursor]?.isGroup) {
        npcEntries.push({ group: children[cursor], shadow: null, slotIdx: -1, legacyKind: 'clone' });
        cursor++;
      }
    }
    const extraAdds = Math.max(0, B.adds.length - 2);
    for (let i = 0; i < extraAdds && cursor < children.length; i++) {
      if (children[cursor]?.isGroup) {
        npcEntries.push({ group: children[cursor], shadow: null, slotIdx: -1, legacyKind: 'amani' });
        cursor++;
      }
    }
  }

  const ghostLines = [];
  for (let i = cursor; i < children.length; i++) {
    const ch = children[i];
    if (ch.isLine && ch.material?.color?.getHex?.() === 6684649) {
      ghostLines.push(ch);
    }
  }

  const zoneMeshes = [];
  for (const ch of children) {
    if (ch.isMesh && ch.material?.isShaderMaterial) {
      ch.material.polygonOffset = true;
      ch.material.polygonOffsetFactor = -3;
      ch.material.polygonOffsetUnits = -3;
      ch.renderOrder = 4;
      zoneMeshes.push(ch);
    }
  }

  // 两版录像均在团员的投射物之后接辉光精灵，另一批方块是机制判定提示。
  const shots = children.find((mesh, i) => mesh.isInstancedMesh && mesh.geometry?.type === 'BoxGeometry' &&
    mesh.instanceMatrix.count === (legacy41 ? 1400 : 2900) && children[i + 1]?.isSprite);
  return { voxelArena, npcEntries, raiderEntries, ghostLines, shots, zoneMeshes };
}

function heroKeyForSpec(specId, role, idx) {
  if (role === 0) return idx % 2 === 0 ? 'turalyon' : 'liadrin';
  if (specId === 253 || specId === 254) return 'alleria';
  if ([259, 261, 577, 269, 255].includes(specId)) return 'valeera';
  if (role === 1) return idx % 2 === 0 ? 'arator' : 'thrall';
  if (role === 3) return idx % 2 === 0 ? 'tyrande' : 'velen';
  return idx % 2 === 0 ? 'khadgar' : 'alleria';
}

// 保持引擎原有的批量绘制和每段轨迹的方向，只替换团员弹道的截面。
function makeShotSkin(mesh) {
  if (!mesh) return null;
  const original = {geometry: mesh.geometry, material: mesh.material};
  const geometry = new THREE.SphereGeometry(1, 8, 4);
  const pos = geometry.attributes.position;
  const color = new THREE.BufferAttribute(new Float32Array(pos.count * 4), 4);
  for (let i = 0; i < pos.count; i++) {
    const z = pos.getZ(i);
    const radius = 0.48 + z * 0.19;
    pos.setXYZ(i, pos.getX(i)*radius, pos.getY(i)*radius, z*0.94);
    color.setXYZW(i, 1, 1, 1, 0.59 + z * 0.35);
  }
  geometry.setAttribute('color', color);
  const material = new THREE.MeshBasicMaterial({
    vertexColors: true, transparent: true, depthWrite: false, toneMapped: false,
  });
  return {
    enable(on) {
      mesh.geometry = on ? geometry : original.geometry;
      mesh.material = on ? material : original.material;
    },
    dispose() {
      this.enable(false);
      geometry.dispose();
      material.dispose();
    },
  };
}

// 按日志中的实际命中时间定位动作。随机跳转和倍速切换无需回放历史事件。
function actionTimeline(rows, column) {
  const byActor = new Map();
  for (const row of rows || []) {
    const id = row[column] ?? 0;
    if (!byActor.has(id)) byActor.set(id, []);
    byActor.get(id).push(row[0]);
  }
  for (const times of byActor.values()) times.sort((a, b) => a - b);
  return (id, now, lead, duration) => {
    const times = byActor.get(id);
    if (!times) return -1;
    let lo = 0, hi = times.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (times[mid] <= now + lead) lo = mid + 1;
      else hi = mid;
    }
    if (!lo) return -1;
    const phase = (now + lead - times[lo - 1]) / duration;
    return phase < 1 ? phase : -1;
  };
}

// 两个日志场地不依赖 GLB 场景。个别队员资源不可达时，复用本团已解码的角色外观。
async function loadLogRoster(keys, parsed, load, signal, progress) {
  const files = [...new Set(keys.map(key => HERO_DEFS[key].file))];
  if (!files.length) return;
  signal.throwIfAborted();
  const group = new AbortController();
  let cancel;
  const cancelled = new Promise((_, reject) => { cancel = reject; });
  const stop = () => {
    group.abort();
    cancel(signal.reason);
  };
  signal.addEventListener('abort', stop, {once:true});
  const pending = new Set(files);
  const update = () => progress?.(`正在加载队员模型（${parsed.size}/${files.length}）` +
    (pending.size === 1 ? ' · ' + [...pending][0] : '…'));
  update();
  let limit;
  const tasks = files.map(async file => {
    const gltf = await load(file, group.signal);
    group.signal.throwIfAborted();
    parsed.set(file, gltf);
    pending.delete(file);
    update();
  });
  try {
    const all = Promise.allSettled(tasks);
    const first = Promise.any(tasks);
    // 保留慢连接的正常机会。超出首屏预算后至少等一份完整模型，不显示空队伍。
    const budget = new Promise(resolve => { limit = setTimeout(resolve, 9000); });
    await Promise.race([cancelled, Promise.all([first, Promise.race([all, budget])])]);
    signal.throwIfAborted();
    const ready = keys.filter(key => parsed.has(HERO_DEFS[key].file));
    if (pending.size) console.warn('以下队员模型未就绪，本场复用已载入外观', [...pending]);
    keys.forEach((key, i) => {
      if (pending.has(HERO_DEFS[key].file)) keys[i] = ready[i % ready.length];
    });
  } finally {
    clearTimeout(limit);
    signal.removeEventListener('abort', stop);
    group.abort();
  }
}

export async function attachReal3dSkin(engine, scanned, {
  logRoster = false,
  assetBase = '/static/portal/raid3d/assets/',
  assetMap = null,
  events = {},
  signal,
  canRefine = () => true,
  onProgress,
  onAsyncReady,
} = {}) {
  const B = engine.D;
  // 日志回放可能只有实测坐标，没有对应房间或怪物资产。此时只加载队员。
  const cfg = B.key === 0 ? {
    primaryFiles: [], models: {}, haze: 0x4c647e, rimColor: 0x91c6ff, abyssColor: 0x182636,
  } : BOSS_CONFIGS[B.key];
  const swingPhase = actionTimeline(events.swings, 3);
  const spellPhase = actionTimeline(events.casts, 1);
  if (!cfg) throw new Error(`Boss ${B.key} does not have a Real 3D config`);

  const base = assetBase.endsWith('/') ? assetBase : assetBase + '/';
  const scene = engine.arena;
  const renderer = engine.renderer;
  const maxAniso = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const loader = new GLTFLoader();
  const glowTex = createGlowTexture();

  const urlFor = filename => modelUrl(filename, assetMap, base);

  const parsedMap = new Map();
  async function decodeFile(filename, active) {
    const bytes = await fetchModelBytes(filename, assetMap, base, active);
    active?.throwIfAborted();
    return new Promise((resolve, reject) => loader.parse(bytes.slice(0), base, resolve, reject));
  }
  async function loadGlb(filename) {
    if (!parsedMap.has(filename)) parsedMap.set(filename, await decodeFile(filename, signal));
    return parsedMap.get(filename);
  }

  // 首帧加载场地、主首领、主力小怪与本团实际使用的角色，确保 12.1 全部首领首帧即呈完整 PBR 小怪与英雄。
  const heroKeys = scanned.raiderEntries.map(({playerId}, i) =>
    heroKeyForSpec(B.spec?.[playerId], engine.kind(playerId), i));
  const defaultAddFile = !logRoster ? cfg.models?.[cfg.defaultAdd]?.file : null;
  const stage1Files = [...new Set([cfg.arena, ...cfg.primaryFiles, defaultAddFile, ...heroKeys.map(key => HERO_DEFS[key].file)].filter(Boolean))];
  if (logRoster) {
    await loadLogRoster(heroKeys, parsedMap, decodeFile, signal, onProgress);
  } else {
    let stage1Done = 0;
    onProgress?.(`正在加载场地、首领和队员 (0/${stage1Files.length})…`);
    await Promise.all(stage1Files.map(async (fname) => {
      await loadGlb(fname);
      stage1Done++;
      onProgress?.(`正在加载场地、首领和队员 (${stage1Done}/${stage1Files.length})…`);
    }));
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

  function tuneMat(m) {
    if (!m) return;
    if (m.map) m.map.anisotropy = maxAniso;
    if (m.transparent) m.depthWrite = false;
  }

  const skinRoot = new THREE.Group();
  skinRoot.name = 'wow3d-real-skin';
  scene.add(skinRoot);

  // --- 1. Real 12.2 WMO Arena ---
  const wingCutawayPlane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 5.6);
  const outerMats = [];
  const arena = parsedMap.get(cfg.arena);
  const arenaRoot = arena?.scene || new THREE.Group();
  alignArena(arenaRoot, B.key);
  const cutDepth = {value: 0};
  const reliefEnabled = {value: true};
  const neutral = new THREE.Color(0xe8e5df);
  const inlay = cfg.floor || arena?.parser.json.extras?.floorLayers;
  const darkInlay = cfg.floorInlay;
  const darkInlayTiles = new Set();
  let darkInlayStoneTex = null;
  let stone, tile;
  arenaRoot.traverse(o => {
    if (!o.isMesh) return;
    o.receiveShadow = true;
    o.castShadow = false;
    if (o.material) {
      o.material.color.set(cfg.stone).lerp(neutral, 0.26);
      o.material.roughness = 0.76;
      o.material.metalness = 0.14;
      if ('envMapIntensity' in o.material) o.material.envMapIntensity = 1.04;
      tuneMat(o.material);
      const index = arena.parser.associations.get(o.material.map)?.textures;
      if (cfg.moss !== undefined && index === cfg.moss) {
        // 瓦什尼克的石墙与地面共用苔藓图，降低绿色对暗部的覆盖。
        o.material.onBeforeCompile = shader => {
          shader.fragmentShader = shader.fragmentShader.replace('#include <map_fragment>',
            `#include <map_fragment>
             diffuseColor.rgb = mix(diffuseColor.rgb, diffuse * vec3(diffuseColor.g), 0.87);`);
        };
      }
      if (inlay) {
        if (index === inlay.stone) stone = o.material.map;
        if (index === inlay.tile) tile = o.material;
      }
      if (darkInlay && index !== undefined) {
        if (index === darkInlay.stone && o.material.map) darkInlayStoneTex = o.material.map;
        if (index === darkInlay.tile) darkInlayTiles.add(o.material);
      }
    }
  });
  if (tile && stone) tile.onBeforeCompile = shader => stoneInlay(shader, stone, inlay.blend);
  if (darkInlay && darkInlayStoneTex) {
    for (const mat of darkInlayTiles) inlayDarkMask(mat, darkInlayStoneTex, darkInlay);
  }
  const outerNode = cfg.wingCutaway ? arenaRoot.getObjectByName('outer_temple') : null;
  if (outerNode) {
    outerNode.traverse(o => {
      if (o.isMesh && o.material && !outerMats.includes(o.material)) {
        o.material = o.material.clone();
        outerMats.push(o.material);
      }
    });
  }
  const vfxTime = { value: 0 };
  const stoneGrainTex = createStoneMicroGrainTexture(maxAniso);
  const floorHazeHex = new THREE.Color(cfg.haze || 0x16222c).multiplyScalar(0.58).getHex();
  const surfaces = new Set();
  arenaRoot.traverse(o => { if (o.isMesh && o.material) surfaces.add(o.material); });
  for (const material of surfaces) {
    const paving = cfg.paving !== undefined && arena.parser.associations.get(material.map)?.textures === cfg.paving;
    applyRealisticArenaFloorShader(material, {
      cutDepth,
      reliefEnabled,
      timeUniform: vfxTime,
      stoneGrainTex,
      hazeColor: floorHazeHex,
      accentColor: cfg.rimColor || 0x62d9ff,
      paving,
      keySuffix: 'live-pbr3',
    });
  }
  skinRoot.add(arenaRoot);

  let enabled = true;
  const zoneUpgrades = [];
  const upgradedZoneMats = new WeakSet();
  const orbRingSwaps = [];
  const orbRingSeen = new WeakSet();
  function tryUpgradeSceneChild(ch) {
    if (!ch) return;
    if (ch.isMesh && ch.material?.isShaderMaterial && !upgradedZoneMats.has(ch.material)) {
      const upg = upgradeSharedZoneDecalShader(ch.material);
      if (upg) {
        upgradedZoneMats.add(ch.material);
        ch.material.polygonOffset = true;
        ch.material.polygonOffsetFactor = -3;
        ch.material.polygonOffsetUnits = -3;
        ch.renderOrder = 4;
        upg.setReal3d(enabled);
        zoneUpgrades.push(upg);
      }
    }
    if (ch.children?.length >= 2) {
      const [core, ring] = ch.children;
      if (core?.geometry?.type === 'SphereGeometry' && ring?.geometry?.type === 'TorusGeometry' &&
          ring.material && !orbRingSeen.has(ring)) {
        orbRingSeen.add(ring);
        const origMat = ring.material;
        const hex = origMat.color?.getHex?.() ?? 0x62d9ff;
        const wowMat = createRunicAuraRingMaterial(hex, vfxTime, 0.88);
        orbRingSwaps.push({ mesh: ring, origMat, wowMat });
        if (enabled) ring.material = wowMat;
      }
    }
  }
  for (const zm of scanned.zoneMeshes || []) tryUpgradeSceneChild(zm);
  let seenSceneChildren = 0;

  // 12.1 统一魔兽目标圈（主首领红圈 + 走位/机制练习玩家青金定位环），与 12.2 ptr-skin 共用同一套着色器组件。
  const targetRingGeo = new THREE.PlaneGeometry(3.0, 3.0).rotateX(-Math.PI / 2);
  const bossTargetMat = createWoWTargetRingMaterial(0xff4636, vfxTime);
  const bossTargetMesh = new THREE.Mesh(targetRingGeo, bossTargetMat);
  bossTargetMesh.renderOrder = 6;
  bossTargetMesh.visible = false;
  const playerTargetMat = createWoWTargetRingMaterial(0x52ffea, vfxTime);
  const playerTargetMesh = new THREE.Mesh(targetRingGeo, playerTargetMat);
  playerTargetMesh.renderOrder = 7;
  playerTargetMesh.visible = false;
  skinRoot.add(bossTargetMesh, playerTargetMesh);

  const abyssFloor = new THREE.Mesh(
    new THREE.CircleGeometry(cfg.pool ? 260 : 195, 48).rotateX(-Math.PI / 2),
    cfg.pool ? poolMaterial(cfg.pool) : createAbyssalFloorMaterial(cfg.abyssColor || 0x0e1824, cfg.rimColor || 0x62d9ff, vfxTime)
  );
  abyssFloor.position.y = cfg.pool ? -3.8 : -18;
  skinRoot.add(abyssFloor);

  const bossRimPow = { value: 0.50 };
  const lighting = sceneLighting(scene, skinRoot, renderer, B.key, cfg, vfxTime, !logRoster);
  const bloomComposer = createHdrBloomComposer(renderer);
  const mobileDevice = typeof matchMedia === 'function' && (matchMedia('(pointer: coarse)').matches || (typeof innerWidth === 'number' && innerWidth < 768));
  const adaptiveQuality = createAdaptiveQuality({ initialTier: mobileDevice ? 0 : 2, locked: Boolean(engine.G?.exportDt) });
  // 全 12.1 与 3379/3513 独立团本齐平萨拉塔斯级特效系统（3379/3513 保留专属雕刻地形与天穹，同样享受 HDR Bloom、打击挥砍飞弹与氛围粒子）
  const arenaVista = !logRoster ? createArenaVista(B.key, cfg, B.map?.radius || 52, vfxTime) : null;
  const combatVfx = createCombatActionVfx(glowTex);
  const burstScorch = !logRoster ? createBurstAndScorchVfx(glowTex) : null;
  const bossSigVfx = !logRoster ? createBossSignatureVfx(B.key, cfg, vfxTime, glowTex) : null;
  const bossCastAura = !logRoster ? createBossCastAura(cfg.rimColor, glowTex, vfxTime) : null;
  const ambientMotes = createAmbientMotes(cfg.rimColor, B.map?.radius || 52, glowTex);
  if (arenaVista) skinRoot.add(arenaVista.root);
  if (combatVfx) skinRoot.add(combatVfx.root);
  if (burstScorch) skinRoot.add(burstScorch.root);
  if (bossSigVfx) skinRoot.add(bossSigVfx.root);
  if (bossCastAura) skinRoot.add(bossCastAura.root);
  if (ambientMotes) skinRoot.add(ambientMotes.mesh);
  let prevBossCasting = false;
  let lastBossBurstAt = -9;
  const raiderFxNext = new Map();
  const shots = makeShotSkin(scanned.shots);
  const contacts = contactShadows(scanned.npcEntries.length + scanned.raiderEntries.length);
  skinRoot.add(contacts.mesh);

  let cutawayOn = false;
  function setCutaway(on) {
    if (!cfg.wingCutaway || on === cutawayOn) return;
    cutawayOn = on;
    for (const m of outerMats) {
      m.clippingPlanes = on ? [wingCutawayPlane] : [];
      m.needsUpdate = true;
    }
  }

  // --- Actor factory ---
  const opaqueCache = new WeakMap();
  const fadeCache = new WeakMap();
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
      o.castShadow = !logRoster;
      o.receiveShadow = true;
      o.frustumCulled = false;
      if (o.material) {
        o.material = o.material.clone();
        if (typeof o.material.roughness === 'number') o.material.roughness = Math.min(o.material.roughness, 0.78);
        if (typeof o.material.metalness === 'number') o.material.metalness = Math.max(o.material.metalness, 0.14);
        if ('envMapIntensity' in o.material) o.material.envMapIntensity = 1.15;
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
            rimStrength: isAddUnit ? 0.46 : 0.32,
            isAdd: isAddUnit,
          });
        }
        tuneMat(o.material);
      }
    });
    root.add(model);

    const mixer = new THREE.AnimationMixer(model);
    const actions = {};
    for (const clip of gltf.animations) actions[clip.name] = mixer.clipAction(clip);
    let curName = null, curAct = null, lastSwitch = -999;

    function setAnim(name, nowSec, force = false, timeScale = 1.0) {
      const pick = actions[name] || actions['Stand'] || Object.values(actions)[0];
      if (!pick) return;
      if (name === curName && pick === curAct) {
        pick.timeScale = timeScale;
        return;
      }
      if (!force && nowSec - lastSwitch < 0.25 && name !== 'Death' && name !== 'Run') return;
      if (pick === curAct) {
        curName = name;
        pick.timeScale = timeScale;
        return;
      }
      const fadeDur = (name === 'Death' || force) ? 0.08 : 0.16;
      pick.reset();
      pick.enabled = true;
      pick.timeScale = timeScale;
      if (name === 'Death') {
        pick.setLoop(THREE.LoopOnce);
        pick.clampWhenFinished = true;
      } else {
        pick.setLoop(THREE.LoopRepeat);
      }
      pick.play();
      if (curAct && curAct !== pick) curAct.crossFadeTo(pick, fadeDur, false);
      else pick.fadeIn(fadeDur);
      curAct = pick;
      curName = name;
      lastSwitch = nowSec;
    }
    function playAt(name, phase, nowSec) {
      const action = actions[name] || actions.Attack;
      if (!action) return false;
      // 命中后的收招也跟随媒体时间，不让短片段在低倍速时循环播放。
      setAnim(action.getClip().name, nowSec, true, 0);
      action.time = action.getClip().duration * phase;
      return true;
    }
    setAnim('Stand', 0, true, 1.0);

    let blocked = false;
    function setBlocked(flag) {
      if (flag === blocked) return;
      blocked = flag;
      model.traverse(o => {
        if (!o.isMesh) return;
        if (!flag) {
          if (opaqueCache.has(o)) o.material = opaqueCache.get(o);
          return;
        }
        if (!opaqueCache.has(o)) opaqueCache.set(o, o.material);
        const orig = opaqueCache.get(o);
        if (!fadeCache.has(orig)) {
          const fm = orig.clone();
          fm.transparent = true;
          fm.opacity = 0.24;
          fm.depthWrite = false;
          fadeCache.set(orig, fm);
        }
        o.material = fadeCache.get(orig);
      });
    }

    root.visible = false;
    skinRoot.add(root);
    const actor = {
      root, model, mixer, actions, setAnim, playAt, setBlocked,
      smoothYaw: null, isRunning: false,
      lastPos: new THREE.Vector3(), hasLast: false, smoothSpeed: 0,
    };
    createdActors.push(actor);
    return actor;
  }

  function modelKeyForNpc(entry) {
    if (entry.legacyKind) return entry.legacyKind;
    const npcId = B.npcids?.[entry.slotIdx];
    if (npcId !== undefined && cfg.byNpcId[npcId]) return cfg.byNpcId[npcId];
    return cfg.defaultAdd;
  }

  const npcPools = new Map();
  function acquireNpcActor(mkey) {
    const mdef = cfg.models[mkey] || Object.values(cfg.models)[0];
    const gltf = parsedMap.get(mdef.file);
    if (!gltf) return null; // Still streaming in background -> keep voxel stand-in until ready!
    let pool = npcPools.get(mkey);
    if (!pool) {
      pool = [];
      npcPools.set(mkey, pool);
    }
    let actor = pool.find(a => !a._inUse);
    if (!actor) {
      actor = prepareActor(gltf, mdef.h, mdef.tint ?? null, mdef.sink ?? 0, mdef.tintI ?? 0.04, mkey === cfg.bossModel);
      actor.shadowRadius = clamp(mdef.h * 0.49, 1.2, 8);
      pool.push(actor);
    }
    actor._inUse = true;
    return actor;
  }

  const heartObj = B.key === 78 ? createVenomHeartMesh(glowTex, vfxTime) : null;
  if (heartObj) skinRoot.add(heartObj.root);

  // Pre-warm primary boss actors loaded in Stage 1
  for (let i = 0; i < Math.min(4, scanned.npcEntries.length); i++) {
    const mk = modelKeyForNpc(scanned.npcEntries[i]);
    if (mk !== 'heart') {
      const a = acquireNpcActor(mk);
      if (a) a._inUse = false;
    }
  }

  // --- 3. Raiders: build immediately if already cached, else stream in Stage 2! ---
  const roleColors = [0x4cc9ff, 0xff9f43, 0xc77dff, 0x3ee68a];
  const ringGeo = new THREE.PlaneGeometry(2.25, 2.25).rotateX(-Math.PI / 2);
  let disposed = false;
  const raiderSlots = [];

  function attachHeroActorToSlot(slot, gltf) {
    if (slot.actor || disposed) return;
    const hDef = HERO_DEFS[slot.hKey];
    const actor = prepareActor(gltf, hDef.h, null, 0.02);
    attachHeroWeapons(actor.model, slot.hKey, glowTex);
    const footRing = new THREE.Mesh(
      ringGeo,
      createSoftUnitRingMaterial(roleColors[slot.role] || 0x4cc9ff, vfxTime, {
        opacity: 0.64,
        innerR: 0.76,
        outerR: 0.92,
      })
    );
    footRing.position.y = 0.15;
    footRing.renderOrder = 5;
    actor.root.add(footRing);
    actor.footRing = footRing;
    actor.mixer.update((slot.idx * 0.37) % 3.0);
    slot.actor = actor;
  }

  scanned.raiderEntries.forEach((entry, idx) => {
    const role = engine.kind(entry.playerId);
    const hKey = heroKeys[idx];
    const slot = { idx, playerId: entry.playerId, role, hKey, actor: null, voxelGroup: entry.group, shadow: entry.shadow };
    attachHeroActorToSlot(slot, parsedMap.get(HERO_DEFS[hKey].file));
    raiderSlots.push(slot);
  });

  function setVoxelChildrenVisible(group, vis) {
    if (!group) return;
    for (const ch of group.children) ch.visible = vis;
  }

  let lastPerf = performance.now();
  let lastSimTime = -1;
  let elapsedSec = 0;
  let frameToken = 0;
  let lastSyncedToken = -1;

  const origToneMapping = renderer.toneMapping;
  const origExposure = renderer.toneMappingExposure;
  const origLocalClipping = renderer.localClippingEnabled;

  function applyModeState() {
    if (disposed) return;
    skinRoot.visible = enabled;
    lighting.enable(enabled);
    shots?.enable(enabled);
    for (const u of zoneUpgrades) u.setReal3d(enabled);
    for (const sw of orbRingSwaps) sw.mesh.material = enabled ? sw.wowMat : sw.origMat;
    for (const o of scanned.voxelArena) o.visible = !enabled;
    for (const e of scanned.npcEntries) {
      const mk = modelKeyForNpc(e);
      const ready = mk === 'heart' || parsedMap.has((cfg.models[mk] || Object.values(cfg.models)[0]).file);
      setVoxelChildrenVisible(e.group, !enabled || !ready);
      if (e.shadow) e.shadow.visible = !enabled;
    }
    for (const s of raiderSlots) {
      setVoxelChildrenVisible(s.voxelGroup, !enabled || !s.actor);
      if (s.shadow) s.shadow.visible = !enabled;
    }
    for (const gl of scanned.ghostLines) if (gl) gl.visible = !enabled;

    if (enabled) {
      renderer.localClippingEnabled = Boolean(cfg.wingCutaway);
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.08;
    } else {
      renderer.localClippingEnabled = origLocalClipping;
      renderer.toneMapping = origToneMapping;
      renderer.toneMappingExposure = origExposure;
    }
  }
  applyModeState();

  // 其余出场单位在后台解码。
  const bgAddFiles = [...new Set(Object.values(cfg.models).map(m => m.file))].filter(f => !parsedMap.has(f));

  let missingModels = false;
  const bgLoads = [
    ...bgAddFiles.map(async (fname) => {
      try {
        await loadGlb(fname);
        if (!disposed) {
          applyModeState();
          onAsyncReady?.();
        }
      } catch (err) {
        missingModels = true;
        if (!signal?.aborted) console.warn('背景小怪模型加载跳过:', fname, err);
      }
    }),
  ];
  const readyAll = Promise.all(bgLoads);

  // 三维主体全部到齐后才考虑高清细节。全景不请求贴图，也不另起渲染循环。
  let detailReady = false, nextCheck = 0, target = '', timer, request;
  const bitmaps = new Set();
  const refined = new Set();
  const center = new THREE.Vector3();
  readyAll.then(() => {
    detailReady = true;
    if (enabled && !disposed) onAsyncReady?.();
  });

  function nearHero() {
    const net = navigator.connection;
    if (!enabled || disposed || document.hidden || signal?.aborted || engine.G.panels ||
        net?.saveData || /^(slow-2g|2g|3g)$/.test(net?.effectiveType) || !canRefine()) return '';
    const {G} = engine;
    const camera=G.lessonLens || engine.camera;
    const height = renderer.domElement.height;
    const following = G.selected >= 0;
    let best = 0, key = '';
    for (const slot of raiderSlots) {
      if (!slot.actor?.root.visible || (following && slot.playerId !== G.selected)) continue;
      const half = HERO_DEFS[slot.hKey].h * 0.5;
      center.copy(slot.actor.root.position);
      center.y += half;
      center.applyMatrix4(camera.matrixWorldInverse);
      if (center.z >= -camera.near) continue;
      const pixels = height * half * camera.projectionMatrix.elements[5] / -center.z;
      if (pixels < (following ? 96 : 180)) continue;
      center.applyMatrix4(camera.projectionMatrix);
      const margin = pixels / height;
      if (Math.abs(center.x) > 1 + margin * 0.5 || Math.abs(center.y) > 1 + margin * 0.8) continue;
      const score = pixels / (1 + center.x ** 2 + center.y ** 2);
      if (score > best) { best = score; key = slot.hKey; }
    }
    return key;
  }

  function cancelDetail() {
    clearTimeout(timer);
    request?.abort();
    request = null;
    target = '';
  }

  function checkDetail() {
    const key = nearHero();
    if (key === target) return;
    cancelDetail();
    target = key;
    if (!key || refined.has(key)) return;
    timer = setTimeout(async () => {
      if (nearHero() !== key) return cancelDetail();
      const controller = request = new AbortController();
      const active = () => !controller.signal.aborted && nearHero() === key;
      try {
        const {refineHero} = await import('./raider-detail.js?v=1');
        if (!active()) return;
        const gltf = parsedMap.get(HERO_DEFS[key].file);
        await refineHero({key, gltf, renderer, urlFor, active, signal:controller.signal,
          Source:THREE.Source, bitmaps, refresh:onAsyncReady});
        if (active()) refined.add(key);
      } catch (err) {
        // 保留已显示的基础贴图，避免可选请求失败中断战斗或触发整场重载。
        if (!controller.signal.aborted) console.warn('近景贴图未升级', key, err);
      } finally {
        if (request === controller) {
          request = null;
          if (!active()) target = '';
        }
      }
    }, 400);
  }

  const hideDetail = () => { if (document.hidden) cancelDetail(); };
  document.addEventListener('visibilitychange', hideDetail);

  const npcAssignment = new Map();

  function syncBeforeRender(cam) {
    if (!enabled || disposed) return;
    lighting.adjust(cam);

    if (cam.isPerspectiveCamera && (cam.near < 0.9 || cam.far < 600)) {
      cam.near = 1.0;
      cam.far = 680;
      cam.updateProjectionMatrix();
    }

    const simTime = engine.G.time;
    // 只裁跟随镜头与团员之间的近景建筑，脚下地面和远景保持完整。
    reliefEnabled.value = !!engine.G.fx;
    cutDepth.value = engine.G.selected >= 0 && !engine.G.panels ? engine.G.dist : 0;
    if (cfg.wingCutaway) {
      const inWings = B.split && simTime >= B.split[0] && simTime < B.split[1];
      const camInWing = Math.abs(cam.position.x) > 46;
      setCutaway(Boolean(engine.G.panels || engine.G.inWings || inWings || camInWing));
    }

    if (lastSyncedToken === frameToken) return;
    lastSyncedToken = frameToken;
    while (seenSceneChildren < scene.children.length) {
      tryUpgradeSceneChild(scene.children[seenSceneChildren++]);
    }
    contacts.mesh.count = 0;
    bossTargetMesh.visible = false;
    playerTargetMesh.visible = false;

    for (const e of scanned.npcEntries) if (e.shadow) e.shadow.visible = false;
    for (const s of raiderSlots) if (s.shadow) s.shadow.visible = false;
    for (const gl of scanned.ghostLines) if (gl) gl.visible = false;

    const now = performance.now();
    const realDt = engine.G.exportDt || clamp((now - lastPerf) / 1000, 0, 0.05);
    lastPerf = now;
    const simDeltaMs = lastSimTime >= 0 ? Math.abs(simTime - lastSimTime) : 0;
    const simAdvancing = simDeltaMs > 0.5 || !engine.G.paused || (engine.G.mode === 'walk' && engine.G.hero?.speed > 0.01);
    // 跨段定位时完成一次淡入；播放态下即便媒体时钟帧间未跳动也保持骨骼 60fps 流畅推进，避免隔帧停顿。
    const animDt = simDeltaMs > 240 ? 0.11 : simAdvancing ? realDt : 0;
    const simDtSec = clamp(simDeltaMs * 0.001, 0.001, 0.1);
    lastSimTime = simTime;
    elapsedSec += realDt;
    const seeking = events.loggedOnly && simDeltaMs > 240;
    const yawLerp = seeking ? 1 : 1 - Math.exp(-realDt * 14);
    if (simDeltaMs > 240) {
      combatVfx?.clear();
      burstScorch?.clear();
    }
    arenaVista?.update(elapsedSec);
    combatVfx?.update(realDt);
    burstScorch?.update(realDt);
    ambientMotes?.update(realDt);

    // --- Sync Bosses & Adds ---
    if (heartObj) heartObj.root.visible = false;
    let primaryBossPos = engine.G.bossPos || null;
    let primaryBossRadius = 4.2;
    const activeNpcs = new Set();
    for (let i = 0; i < scanned.npcEntries.length; i++) {
      const vg = scanned.npcEntries[i].group;
      if (vg && vg.visible) {
        if (engine.G.lessonLens && engine.G.lessonShells?.has(i)) setVoxelChildrenVisible(vg,false);
        else activeNpcs.add(i);
      }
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
    for (const i of activeNpcs) {
      const entry = scanned.npcEntries[i];
      const vg = entry.group;
      const mkey = modelKeyForNpc(entry);
      if (mkey === 'heart' && heartObj) {
        setVoxelChildrenVisible(vg, false);
        heartObj.root.visible = true;
        heartObj.root.position.copy(vg.position);
        const pulse = 1 + 0.08 * Math.sin(simTime * 0.009);
        heartObj.core.scale.setScalar(pulse);
        heartObj.core.rotation.y = elapsedSec * 0.7;
        heartObj.rings.forEach((rg, ri) => {
          rg.rotation.x += animDt * (0.8 + ri * 0.35);
          rg.rotation.y += animDt * (0.6 - ri * 0.25);
        });
        continue;
      }
      let actor = npcAssignment.get(i);
      if (!actor) {
        actor = acquireNpcActor(mkey);
        if (!actor) {
          // Still streaming -> keep voxel stand-in visible seamlessly
          setVoxelChildrenVisible(vg, true);
          continue;
        }
        npcAssignment.set(i, actor);
      }
      setVoxelChildrenVisible(vg, false);
      actor.root.visible = true;
      actor.root.position.copy(vg.position);
      contacts.place(vg.position, actor.shadowRadius);
      const tYaw = vg.rotation.y;
      actor.smoothYaw = actor.smoothYaw === null ? tYaw : actor.smoothYaw + wrapAngle(tYaw, actor.smoothYaw) * yawLerp;
      actor.root.rotation.y = actor.smoothYaw;
      if (seeking) { actor.hasLast = false; actor.smoothSpeed = 0; }
      if (simDeltaMs > 0.5 && actor.hasLast) {
        const d = Math.hypot(vg.position.x - actor.lastPos.x, vg.position.z - actor.lastPos.z);
        const instSpd = d < 20 ? d / simDtSec : 0;
        actor.smoothSpeed += (clamp(instSpd, 0, 14) - actor.smoothSpeed) * 0.35;
      }
      actor.lastPos.copy(vg.position);
      actor.hasLast = true;
      // 读条末尾蓄力，结算后快速落下并回正。改动模型局部姿势，不移动判定中心。
      const isDead = vg.rotation.x < -0.5;
      if (i === 0 && !isDead && !logRoster) {
        bossTargetMesh.visible = true;
        bossTargetMesh.position.set(vg.position.x, 0.19, vg.position.z);
        bossTargetMesh.rotation.y = actor.smoothYaw;
        bossTargetMesh.scale.setScalar(clamp(actor.shadowRadius * 0.80, 2.6, 5.8));
      }
      if (i===0 && engine.G.lessonShells) {
        const cast=engine.G.lessonLens && !isDead && B.casts.find(([a,b,spell,,who])=>
          who===0 && (spell===1298367 || spell===1295905 || spell===1300751) && a<=simTime && simTime<b+420);
        const dt=cast ? simTime-cast[1] : -1000;
        actor.root.rotation.x=dt<0 ? -.074*clamp(1+dt/760,0,1) :
          -.074*Math.max(0,1-dt/90)+.115*Math.sin(Math.PI*dt/420);
      }
      const casterId = entry.actorId ?? (i === 0 ? 0 : 30 + i);
      const isCasting = (B.casts || []).some(c => c[0] <= simTime && simTime < c[1] && c[4] === casterId && c[5] !== '点名');
      const hit = swingPhase(casterId, simTime, 440, 910);
      if (isDead || isCasting || hit < 0 || !actor.playAt('Attack', hit, elapsedSec)) {
        const castAnim = actor.actions?.CastReady ? 'CastReady' : 'Cast';
        actor.setAnim(isDead ? 'Death' : isCasting ? castAnim : actor.smoothSpeed > 1.8 ? 'Run' : 'Stand', elapsedSec, isDead);
      }
      actor.setBlocked(!!vg.userData.blocked);
      actor.mixer.update(animDt);
      if (i === 0 && !logRoster) {
        if (!isDead) {
          primaryBossPos = vg.position;
          primaryBossRadius = clamp(actor.shadowRadius * 0.80, 2.6, 5.8);
        }
        const justFinishedCast = prevBossCasting && !isCasting && !isDead && simDeltaMs < 240;
        const isImpact = justFinishedCast || (!isDead && hit >= 0.35 && hit <= 0.55);
        prevBossCasting = !isDead && isCasting;
        bossCastAura?.update(realDt, !isDead && isCasting, vg.position.x, vg.position.y, vg.position.z, primaryBossRadius, cfg.models[mkey]?.h || 11);
        lighting.pulseSpell(!isDead && isCasting, isImpact, vg.position, realDt);
        const rimTarget = isDead ? 0.0 : isImpact ? 1.45 : isCasting ? 1.12 : 0.50;
        bossRimPow.value += (rimTarget - bossRimPow.value) * Math.min(1, realDt * 8);
        bossSigVfx?.update(realDt, elapsedSec, vg.position, actor.smoothYaw || 0, isCasting, isImpact, isDead);
        if (isImpact && elapsedSec - lastBossBurstAt > 0.85) {
          lastBossBurstAt = elapsedSec;
          const byaw = actor.smoothYaw || 0;
          const fxX = vg.position.x + Math.sin(byaw) * (primaryBossRadius * 0.85);
          const fxZ = vg.position.z + Math.cos(byaw) * (primaryBossRadius * 0.85);
          combatVfx?.spawnSlash(vg.position.x, vg.position.y + 2.8, vg.position.z, byaw, primaryBossRadius * 1.45, cfg.rimColor || 0x62d9ff, 0.38, 0.16);
          if (justFinishedCast) {
            burstScorch?.emitBurst(fxX, 0.5, fxZ, cfg.rimColor || 0x62d9ff, 26, 11.5);
            burstScorch?.placeScorch(fxX, fxZ, clamp(primaryBossRadius * 1.35, 3.6, 8.5), cfg.rimColor || 0x62d9ff, 5.2);
          }
        }
      }
    }

    // --- Sync Iconic WoW Heroes (with seamless progressive swap!) ---
    for (const r of raiderSlots) {
      const vg = r.voxelGroup;
      if (!r.actor) {
        setVoxelChildrenVisible(vg, true);
        continue;
      }
      setVoxelChildrenVisible(vg, false);
      if (!vg || !vg.visible) {
        r.actor.root.visible = false;
        continue;
      }
      r.actor.root.visible = true;
      r.actor.root.position.copy(vg.position);
      r.actor.root.scale.copy(vg.scale);
      contacts.place(vg.position, 1.42 * vg.scale.x);
      const isDead = Math.abs(vg.rotation.z) > 0.7;
      const isHero = engine.G.mode === 'walk' && engine.G.selected === r.playerId;
      if (r.actor.footRing) r.actor.footRing.visible = !isDead && !isHero;
      if (isHero && !isDead) {
        playerTargetMesh.visible = true;
        playerTargetMesh.position.set(vg.position.x, 0.21, vg.position.z);
        playerTargetMesh.rotation.y = vg.rotation.y;
        playerTargetMesh.scale.setScalar(1.48);
      }

      if ((engine.G.lessonLens || events.loggedOnly) && simDeltaMs>240) {
        r.actor.smoothYaw=vg.rotation.y;
        r.actor.smoothSpeed=0;
        r.actor.hasLast=false;
      }
      if (isHero) {
        r.actor.smoothYaw = vg.rotation.y;
        r.actor.smoothSpeed = (engine.G.hero?.speed || 0) * 8.0;
      } else {
        const tYaw = vg.rotation.y;
        r.actor.smoothYaw = r.actor.smoothYaw === null ? tYaw : r.actor.smoothYaw + wrapAngle(tYaw, r.actor.smoothYaw) * yawLerp;
        if (simDeltaMs > 0.5 && r.actor.hasLast) {
          const d = Math.hypot(vg.position.x - r.actor.lastPos.x, vg.position.z - r.actor.lastPos.z);
          const instSpd = d < 12 ? d / simDtSec : 0;
          r.actor.smoothSpeed += (clamp(instSpd, 0, 14) - r.actor.smoothSpeed) * 0.32;
        }
      }
      r.actor.root.rotation.y = r.actor.smoothYaw;
      r.actor.lastPos.copy(vg.position);
      r.actor.hasLast = true;

      if (isDead) {
        r.actor.isRunning = false;
        r.actor.setAnim('Death', elapsedSec, true, 1.0);
      } else {
        if (r.actor.isRunning) { if (r.actor.smoothSpeed < 1.1) r.actor.isRunning = false; }
        else { if (r.actor.smoothSpeed > 2.2) r.actor.isRunning = true; }
        if (r.actor.isRunning) {
          const runRate = clamp(0.75 + r.actor.smoothSpeed * 0.06, 0.85, 1.35);
          r.actor.setAnim('Run', elapsedSec, false, runRate);
        } else {
          const cast = spellPhase(r.playerId, simTime, 290, 640);
          if (r.role <= 1 || cast < 0 || !r.actor.playAt('Cast', cast, elapsedSec)) {
            if (events.loggedOnly) {
              const hit = swingPhase(r.playerId, simTime, 270, 620);
              if (hit < 0 || !r.actor.playAt('Attack', hit, elapsedSec)) r.actor.setAnim('Stand', elapsedSec);
            } else r.actor.setAnim(r.role <= 1 ? 'Attack' : 'CastReady', elapsedSec, false, 1.0);
          }
          if (combatVfx && primaryBossPos && simAdvancing) {
            const nextFx = raiderFxNext.get(r.playerId) ?? (0.3 + (r.idx * 0.43) % 1.4);
            if (elapsedSec >= nextFx) {
              const dist = Math.hypot(primaryBossPos.x - vg.position.x, primaryBossPos.z - vg.position.z);
              if (r.role <= 1 && dist <= primaryBossRadius + 5.8) {
                raiderFxNext.set(r.playerId, elapsedSec + 1.15 + (r.idx % 3) * 0.28);
                combatVfx.spawnSlash(vg.position.x, vg.position.y + 1.35, vg.position.z, r.actor.root.rotation.y, 1.75, roleColors[r.role] || 0xff9f43, 0.26, 0.22);
              } else if (r.role >= 2 && dist > 6 && dist < 56) {
                raiderFxNext.set(r.playerId, elapsedSec + 1.35 + (r.idx % 4) * 0.32);
                combatVfx.spawnBolt(vg.position.x, vg.position.y + 1.65, vg.position.z, primaryBossPos.x, primaryBossPos.y + 3.4, primaryBossPos.z, roleColors[r.role] || 0xc77dff, 0.44);
              } else {
                raiderFxNext.set(r.playerId, elapsedSec + 0.65);
              }
            }
          }
        }
      }
      r.actor.setBlocked(false);
      r.actor.mixer.update(animDt);
    }
    contacts.mesh.instanceMatrix.needsUpdate = true;
  }

  // Wrap BOTH engine.render (完整录像/模拟) and engine.picture (机制教学) so frameToken advances in every mode!
  const origEngineRender = engine.render;
  Object.defineProperty(engine, 'render', {
    value: function (...args) {
      frameToken++;
      return origEngineRender.apply(this, args);
    },
    configurable: true,
    enumerable: true,
  });
  const origEnginePicture = engine.picture;
  if (typeof origEnginePicture === 'function') {
    Object.defineProperty(engine, 'picture', {
      value: function (...args) {
        frameToken++;
        return origEnginePicture.apply(this, args);
      },
      configurable: true,
      enumerable: true,
    });
  }

  const origRendererRender = renderer.render.bind(renderer);
  const drawSize = new THREE.Vector2();
  let inBloomPass = false;
  renderer.render = function (sc, cam) {
    if (inBloomPass) return origRendererRender(sc, cam);
    const auto=sc===scene && cam===engine.camera;
    if (auto && !engine.G.panels && engine.G.lessonLens) cam=engine.G.lessonLens;
    if (sc === scene) {
      vfxTime.value = elapsedSec;
      if (adaptiveQuality) lighting.setShadows(adaptiveQuality.shadows && engine.G.fx !== false);
      syncBeforeRender(cam);
    }
    let result;
    const canBloom = Boolean(
      bloomComposer && enabled && sc === scene && !engine.G.panels &&
      adaptiveQuality?.bloom && engine.G.fx !== false && renderer.getRenderTarget() === null
    );
    if (canBloom) {
      renderer.getDrawingBufferSize(drawSize);
      bloomComposer.setSize(drawSize.x, drawSize.y, 1);
      const t0 = performance.now();
      inBloomPass = true;
      try {
        bloomComposer.render(sc, cam, { bloom: true, bloomStrength: 0.28, exposure: 1.04 });
      } finally {
        inBloomPass = false;
      }
      if (!engine.G.exportDt) adaptiveQuality.sample(performance.now() - t0);
    } else {
      result = origRendererRender(sc, cam);
    }
    if (detailReady && enabled && auto) {
      const now = performance.now();
      if (now >= nextCheck) {
        nextCheck = now + 125;
        checkDetail();
      }
    }
    return result;
  };

  function dispose() {
    if (disposed) return;
    disposed = true;
    enabled = false;
    cancelDetail();
    document.removeEventListener('visibilitychange', hideDetail);
    renderer.render = origRendererRender;
    lighting.enable(false);
    lighting.dispose();
    arenaVista?.dispose();
    combatVfx?.dispose();
    burstScorch?.dispose();
    bossSigVfx?.dispose();
    bossCastAura?.dispose();
    ambientMotes?.dispose();
    bloomComposer?.dispose();
    shots?.dispose();
    for (const u of zoneUpgrades) u.setReal3d(false);
    for (const sw of orbRingSwaps) {
      sw.mesh.material = sw.origMat;
      sw.wowMat.dispose();
    }
    targetRingGeo.dispose();
    bossTargetMat.dispose();
    playerTargetMat.dispose();
    contacts.mesh.dispose();
    renderer.localClippingEnabled = origLocalClipping;
    renderer.toneMapping = origToneMapping;
    renderer.toneMappingExposure = origExposure;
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
    resources.add(glowTex);
    resources.add(ringGeo);
    for (const r of resources) r.dispose();
    for (const image of bitmaps) image.close();
    bitmaps.clear();
  }

  return {
    get enabled() { return enabled; },
    readyAll,
    get missingModels() { return missingModels; },
    setEnabled(val) {
      enabled = !!val;
      if (!enabled) cancelDetail();
      applyModeState();
    },
    dispose,
  };
}
