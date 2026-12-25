import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile, readdir } from 'node:fs/promises';

const root = new URL('../../../static/portal/raid3d/', import.meta.url);

test('团员、探险者和小怪的三角形与顶点顺序匹配，避免整个人物被跨身长边拉成团', async () => {
  const dir = new URL('assets/', root);
  const heroes = (await readdir(dir)).filter(name => /^hero_.*\.glb$/.test(name));
  assert.equal(heroes.length, 9);
  const repaired = ['boss_explorer.glb', 'boss_morzahi.glb', 'add_amani.glb', 'add_jawae.glb'];
  for (const name of [...heroes, ...repaired]) {
    const data = await readFile(new URL(name, dir));
    const end = 20 + data.readUInt32LE(12);
    const gltf = JSON.parse(data.toString('utf8', 20, end));
    function values(id, type, ArrayType, width) {
      const a = gltf.accessors[id], view = gltf.bufferViews[a.bufferView];
      assert.equal(a.componentType, type, name);
      assert.equal(view.byteStride || width * ArrayType.BYTES_PER_ELEMENT, width * ArrayType.BYTES_PER_ELEMENT);
      const offset = data.byteOffset + end + 8 + (view.byteOffset || 0) + (a.byteOffset || 0);
      return new ArrayType(data.buffer, offset, a.count * width);
    }
    for (const mesh of gltf.meshes) {
      for (const part of mesh.primitives) {
        const id = part.attributes.POSITION;
        const xyz = values(id, 5126, Float32Array, 3);
        const indices = values(part.indices, 5123, Uint16Array, 1);
        const height = gltf.accessors[id].max[1] - gltf.accessors[id].min[1];
        assert.ok(indices.length > 0 && indices.length % 3 === 0, name);
        // 原始九套网格最长边为身高的 21.95%，错序后会出现接近整个身高的边。
        for (let i = 0; i < indices.length; i++) {
          const a = indices[i] * 3, b = indices[i % 3 === 2 ? i - 2 : i + 1] * 3;
          const edge = Math.hypot(xyz[a] - xyz[b], xyz[a+1] - xyz[b+1], xyz[a+2] - xyz[b+2]);
          assert.ok(edge < height * 0.25, `${name} 面 ${Math.floor(i / 3)} 边长异常`);
        }
      }
    }
  }
});

const models = await readFile(new URL('models.js', root), 'utf8');
test('冷启合并模型请求，邻场只低优先级预取场地和首领，切换后不继承取消信号', async () => {
  const requests = [];
  const data = new Uint32Array([0x46546c67, 2, 12]).buffer;
  const { warmModels, fetchGlbBytes } = await import(
    'data:text/javascript;base64,' + Buffer.from(models).toString('base64')
  );
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async (url, { priority, signal }) => {
      requests.push([url, priority]);
      await Promise.resolve();
      signal.throwIfAborted();
      return new Response(data);
    };
    const old = new AbortController();
    const pending = warmModels(78, {}, '/', old.signal);
    old.abort();
    const current = new AbortController();
    await Promise.all([pending, warmModels(78, {}, '/', current.signal),
      fetchGlbBytes('/boss_ulatek.glb?v=v2', current.signal)]);
    assert.equal(requests.filter(([url]) => url.startsWith('/boss_ulatek')).length, 2);
    const start = requests.length;
    await warmModels(41, {}, '/', current.signal, true);
    assert.deepEqual(requests.slice(start), [['/arena_41.glb?v=v3', 'low'], ['/boss_nekzali.glb?v=v2', 'low']]);
    await warmModels(41, {}, '/', current.signal);
    assert.equal(requests.length, start + 2);
  } finally {
    globalThis.fetch = original;
  }
});

const skinSrc = (await readFile(new URL('wow3d-skin.js', root), 'utf8'))
  .replace(/import \* as THREE from '\.\/three\.module\.min\.js';/, 'const THREE = {};')
  .replace(/import \{ GLTFLoader \} from '\.\/GLTFLoader\.js';/, 'const GLTFLoader = class {};')
  .replace(/import .* from '\.\/models\.js[^']*';/, () => models)
  .replace(/import \* as SkeletonUtils from '\.\/SkeletonUtils\.js';/, 'const SkeletonUtils = {};');
const { supportsReal3d, scanVoxelScene, actionTimeline, alignArena, loadLogRoster } = await import(
  'data:text/javascript;base64,' + Buffer.from(skinSrc + '\nexport { actionTimeline, alignArena, loadLogRoster };').toString('base64')
);

test('攻击按记录时间分别驱动首领、分身和施法者，回退和跳转保持命中相位', () => {
  const swings = actionTimeline([[8200, 3, 0], [4000, 5, 0, 31], [2000, 5, 0, 0]], 3);
  assert.equal(swings(0, 8200, 400, 800), .5);
  assert.equal(swings(0, 4000, 400, 800), -1);
  assert.equal(swings(31, 4000, 400, 800), .5);
  assert.equal(swings(0, 1600, 400, 800), 0);
  assert.equal(swings(0, 2400, 400, 800), -1);
  const casts = actionTimeline([[2, 8, 0, 275773, 0]], 1);
  assert.equal(casts(8, 2, 290, 640), 290 / 640);
  assert.equal(casts(0, 2, 290, 640), -1);
});

test('平台对齐日志边界，乌拉特克两翼与中央平台独立', () => {
  const scale = {set(x, y, z) { Object.assign(this, {x, y, z}); }};
  const center = {scale: {...scale}};
  const root = {scale: {...scale}, position: {...scale}, getObjectByName: name => name === 'center_platform' && center};
  alignArena(root, 78);
  assert.equal(root.scale.x, undefined);
  assert.ok(Math.abs(center.scale.x * 37.86 - 40.606) < .01);
  assert.equal(center.scale.y, 1);
  alignArena(root, 77);
  assert.ok(Math.abs(48.62 * root.scale.x + root.position.x - 56.849) < .01);
  assert.ok(Math.abs(-48.62 * root.scale.z + root.position.z + 54.528) < .01);
});

const shaderMesh = () => ({ isMesh: true, material: { isShaderMaterial: true } });
const group = (name) => ({ isGroup: true, name, children: [] });
const shadow = (name) => ({ isMesh: true, name, material: {} });
const line = (hex) => ({ isLine: true, material: { color: { getHex: () => hex } } });

test('烈毒之渊全部 8 个首领均启用实景 3D 映射，未知首领安全回退', () => {
  for (const k of [41, 50, 59, 64, 69, 71, 77, 78]) {
    assert.equal(supportsReal3d(k), true, `boss ${k} should support Real 3D`);
  }
  assert.equal(supportsReal3d(999), false);
});

test('scanVoxelScene 正确识别标准 15 套场景的场地、NPC、团员与幽灵拖影线', () => {
  const arenaFloor = { isMesh: true, name: 'floor', material: {} };
  const light = { isLight: true };
  const npc0 = group('boss'), npc0Sh = shadow('bossSh');
  const npc1 = group('add1'), npc1Sh = shadow('add1Sh');
  const r1 = group('p1'), r1Sh = shadow('p1Sh');
  const r2 = group('p2'), r2Sh = shadow('p2Sh');
  const ghost = line(6684649);
  const tether = line(0x4cf0a4);
  const shots = {isInstancedMesh: true, geometry: {type: 'BoxGeometry'}, instanceMatrix: {count: 2900}};
  const mechanic = {...shots, instanceMatrix: {count: 4096}};
  const children = [
    light, arenaFloor,
    shaderMesh(), shaderMesh(),
    npc0, npc0Sh, npc1, npc1Sh,
    shaderMesh(), shaderMesh(), group('target'),
    ...Array.from({ length: 200 }, shaderMesh),
    r1, r1Sh, r2, r2Sh,
    ghost, tether, mechanic, {isSprite: true}, shots, {isSprite: true},
  ];
  const engine = {
    arena: { children },
    D: { npcs: [0, 1], tracks: [[], [], []] },
    ids: [1, 2],
  };
  const scanned = scanVoxelScene(engine);
  assert.deepEqual(scanned.voxelArena, [arenaFloor]);
  assert.equal(scanned.npcEntries.length, 2);
  assert.equal(scanned.npcEntries[0].group, npc0);
  assert.equal(scanned.npcEntries[1].group, npc1);
  assert.equal(scanned.raiderEntries.length, 2);
  assert.equal(scanned.raiderEntries[0].playerId, 1);
  assert.equal(scanned.raiderEntries[0].group, r1);
  assert.equal(scanned.raiderEntries[1].group, r2);
  assert.deepEqual(scanned.ghostLines, [ghost]);
  assert.equal(children[2].material.polygonOffset, true);
  assert.equal(scanned.shots, shots);
});

test('scanVoxelScene 兼容 mythic-41.js 118 贴花池与后置分身/小怪结构', () => {
  const floor = { isMesh: true, name: 'floor', material: {} };
  const boss = group('nekzali'), bossSh = shadow('nekSh');
  const r1 = group('p1'), r1Sh = shadow('p1Sh');
  const clone1 = group('clone1'), clone2 = group('clone2'), amani1 = group('amani1');
  const ghost = line(6684649);
  const children = [
    floor,
    shaderMesh(), shaderMesh(),
    boss, bossSh,
    shaderMesh(), shaderMesh(), group('target'),
    ...Array.from({ length: 118 }, shaderMesh),
    r1, r1Sh,
    clone1, clone2, amani1,
    ghost,
  ];
  const engine = {
    arena: { children },
    D: { tracks: [[], []], adds: [[], [], []] },
    ids: [1],
  };
  const scanned = scanVoxelScene(engine, children.slice());
  assert.equal(scanned.npcEntries.length, 4);
  assert.deepEqual(
    scanned.npcEntries.map((e) => [e.legacyKind, e.group]),
    [['boss', boss], ['clone', clone1], ['clone', clone2], ['amani', amani1]]
  );
  assert.equal(scanned.raiderEntries.length, 1);
  assert.equal(scanned.raiderEntries[0].group, r1);
  assert.deepEqual(scanned.ghostLines, [ghost]);
});

test('日志场地单个队员挂起时复用已就绪外观，迟到解码不改本场映射', async t => {
  t.mock.timers.enable({apis:['setTimeout']});
  const keys = ['turalyon', 'thrall'], parsed = new Map();
  let late, pending;
  const result = loadLogRoster(keys, parsed, (name, signal) => {
    if (name === 'hero_thrall.glb') return Promise.resolve('完整外观');
    pending = signal;
    return new Promise(resolve => { late = resolve; });
  }, new AbortController().signal);
  t.mock.timers.tick(9000);
  await result;
  assert.ok(pending.aborted);
  assert.deepEqual(keys, ['thrall', 'thrall']);
  late('过期外观');
  await Promise.resolve();
  assert.deepEqual([...parsed], [['hero_thrall.glb', '完整外观']]);
});

test('日志场地切场撤销成员加载，不等待不响应取消的解码器', async () => {
  const owner = new AbortController(), parsed = new Map();
  let late, pending;
  const result = loadLogRoster(['thrall'], parsed, (_, signal) => {
    pending = signal;
    return new Promise(resolve => { late = resolve; });
  }, owner.signal);
  owner.abort();
  await assert.rejects(result, {name:'AbortError'});
  assert.ok(pending.aborted);
  late('另一场');
  await Promise.resolve();
  assert.equal(parsed.size, 0);
});
