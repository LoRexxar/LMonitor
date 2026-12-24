// 仅列出与当前 GLB 的基础色贴图逐张核对过的原尺寸版本。索引来自 glTF textures。
const detailMaps = {
  alleria: [0, 3, 4], arator: [0], khadgar: [0], liadrin: [0], thrall: [0, 1],
  turalyon: [0, 1], tyrande: [0, 1], valeera: [0], velen: [0],
};

export async function refineHero({key, gltf, renderer, urlFor, active, signal, Source, bitmaps, refresh}) {
  const maps = new Map();
  gltf.scene.traverse(mesh => {
    const texture = mesh.material?.map;
    if (!texture) return;
    const index = gltf.parser.associations.get(texture)?.textures;
    if (!detailMaps[key]?.includes(index)) return;
    if (!maps.has(texture)) maps.set(texture, {index, materials:new Set()});
    maps.get(texture).materials.add(mesh.material);
  });

  // 角色克隆共享材质。一次只解码和上传一张，旧贴图一直保留到新贴图就绪。
  for (const [texture, {index, materials}] of maps) {
    if (!active()) return;
    const url = urlFor(`hero_${key}_${index}.webp`);
    const response = await fetch(url, {signal, priority:'low', cache:'force-cache', credentials:'omit'});
    if (!response.ok) throw Error(`贴图请求失败 ${response.status}`);
    const blob = await response.blob();
    if (!active()) return;
    const image = await createImageBitmap(blob, {premultiplyAlpha:'none', colorSpaceConversion:'none'});
    try {
      if (!active()) return;
      if (image.width !== texture.image.width * 2 || image.height !== texture.image.height * 2)
        throw Error('贴图尺寸与模型不匹配');
      await new Promise(resolve => requestAnimationFrame(resolve));
      if (!active()) return;
      const replacement = texture.clone();
      replacement.source = new Source(image);
      replacement.needsUpdate = true;
      try {
        renderer.initTexture(replacement);
      } catch (err) {
        replacement.dispose();
        throw err;
      }
      for (const material of materials) material.map = replacement;
      bitmaps.add(image);
      texture.dispose();
      refresh?.();
    } finally {
      if (!bitmaps.has(image)) image.close();
    }
  }
}
