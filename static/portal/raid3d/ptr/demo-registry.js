// 12.2 世界之核全团本 9 大首领「独立机制沙盘」统一注册表
// 按首领 ID 分发独立沙盘数据与专属电影运镜，供 viewer.js 统一驱动「先独立机制沙盘，再实战录像印证」。
import { build2902DemoData, compute2902DemoCamera } from './demo-2902.js?v=1';
import { build2903DemoData, compute2903DemoCamera } from './demo-2903.js?v=2';
import { build2904DemoData, compute2904DemoCamera } from './demo-2904.js?v=1';
import { build2905DemoData, compute2905DemoCamera } from './demo-2905.js?v=1';
import { build2906DemoData, compute2906DemoCamera } from './demo-2906.js?v=1';
import { build2907DemoData, compute2907DemoCamera } from './demo-2907.js?v=1';
import { build2908DemoData, compute2908DemoCamera } from './demo-2908.js?v=1';
import { build2909DemoData, compute2909DemoCamera } from './demo-2909.js?v=1';
import { build2910DemoData, compute2910DemoCamera } from './demo-2910.js?v=1';

const REGISTRY = new Map([
  [2902, { build: build2902DemoData, camera: compute2902DemoCamera }],
  [2903, { build: build2903DemoData, camera: compute2903DemoCamera }],
  [2904, { build: build2904DemoData, camera: compute2904DemoCamera }],
  [2905, { build: build2905DemoData, camera: compute2905DemoCamera }],
  [2906, { build: build2906DemoData, camera: compute2906DemoCamera }],
  [2907, { build: build2907DemoData, camera: compute2907DemoCamera }],
  [2908, { build: build2908DemoData, camera: compute2908DemoCamera }],
  [2909, { build: build2909DemoData, camera: compute2909DemoCamera }],
  [2910, { build: build2910DemoData, camera: compute2910DemoCamera }],
]);

export function hasBossDemo(bossKey) {
  return REGISTRY.has(Number(bossKey));
}

export function buildBossDemoData(bossKey, isMythic = false) {
  const entry = REGISTRY.get(Number(bossKey));
  return entry ? entry.build(Boolean(isMythic)) : null;
}

export function computeBossDemoCamera(bossKey, slot, demoFrac, isMythic, poses) {
  const entry = REGISTRY.get(Number(bossKey));
  if (entry?.camera) return entry.camera(slot, demoFrac, Boolean(isMythic), poses);
  return { x: 0, y: 1.6, z: 0, yaw: 0, pitch: 0.78, dist: 54 };
}
