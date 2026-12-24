import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const src = await readFile(new URL('../../../static/portal/raid3d/raider-detail.js', import.meta.url));
const {refineHero} = await import('data:text/javascript;base64,' + src.toString('base64'));

function scene(t) {
  const controller = new AbortController();
  const original = {
    image: {width:256, height:128},
    clone: () => ({dispose:t.mock.fn()}),
    dispose:t.mock.fn(),
  };
  const materials = [{map:original}, {map:original}];
  const gltf = {
    scene:{traverse:visit => materials.forEach(material => visit({material}))},
    parser:{associations:new Map([[original, {textures:0}]])},
  };
  const image = {width:512, height:256, close:t.mock.fn()};
  const options = {
    gltf, key:'liadrin', renderer:{initTexture:t.mock.fn()}, bitmaps:new Set(),
    Source:class { constructor(data) { this.data = data; } },
    urlFor:name => '/assets/' + name, active:() => !controller.signal.aborted,
    signal:controller.signal, refresh:t.mock.fn(),
  };
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('test'));
  globalThis.requestAnimationFrame = f => queueMicrotask(f);
  globalThis.createImageBitmap = async () => image;
  return {controller, original, materials, image, options, fetch};
}

test('近景仅取一次共享贴图，上传成功后再替换原材质', async t => {
  const {options, original, materials, image, fetch} = scene(t);
  options.renderer.initTexture.mock.mockImplementation(() => {
    assert.equal(materials[0].map, original);
    assert.equal(original.dispose.mock.callCount(), 0);
  });
  await refineHero(options);
  await refineHero(options);
  assert.equal(fetch.mock.callCount(), 1);
  const [url, request] = fetch.mock.calls[0].arguments;
  assert.equal(url, '/assets/hero_liadrin_0.webp');
  assert.equal(request.priority, 'low');
  assert.equal(request.signal, options.signal);
  assert.equal(materials[0].map, materials[1].map);
  assert.equal(materials[0].map.source.data, image);
  assert.ok(options.bitmaps.has(image));
  assert.equal(original.dispose.mock.callCount(), 1);
  assert.equal(options.refresh.mock.callCount(), 1);
});

test('解码完成后切换视角，释放新图且不再提交显卡', async t => {
  const {options, controller, original, materials, image} = scene(t);
  globalThis.requestAnimationFrame = f => { controller.abort(); f(); };
  await refineHero(options);
  assert.equal(materials[0].map, original);
  assert.equal(options.renderer.initTexture.mock.callCount(), 0);
  assert.equal(image.close.mock.callCount(), 1);
  assert.equal(options.bitmaps.size, 0);
});

test('错误尺寸或显卡上传失败时基础贴图仍可使用', async t => {
  const {options, original, materials, image} = scene(t);
  image.width = 128;
  await assert.rejects(refineHero(options), /尺寸/);
  image.width = 512;
  options.renderer.initTexture.mock.mockImplementation(() => { throw Error('显存不足'); });
  await assert.rejects(refineHero(options), /显存不足/);
  assert.equal(materials[0].map, original);
  assert.equal(original.dispose.mock.callCount(), 0);
  assert.equal(image.close.mock.callCount(), 2);
  assert.equal(options.refresh.mock.callCount(), 0);
});
