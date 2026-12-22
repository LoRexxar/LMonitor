export const eggClearance = 3;
export const eggRadius = 1.34;

// 在相对运动线段上求首次进入半径的时刻，擦边也算接触。
function entry(a, b, radius) {
  const dx = b.x - a.x, dz = b.z - a.z;
  const c = a.x*a.x + a.z*a.z - radius**2;
  if (c <= 0) return 0;
  const v = dx*dx + dz*dz, dot = a.x*dx + a.z*dz;
  const disc = dot*dot - v*c;
  if (dot >= 0 || disc < 0) return null;
  const u = c / (-dot + Math.sqrt(disc));
  return u <= 1 ? u : null;
}

// 以碰到蛋身的瞬间开始背蛋。同一帧内接蛋前经过队友不触发喷溅。
export function pickupTime(item, last, hero, t, deadline) {
  const start = Math.max(last?.t ?? t, item.crack ?? item.at);
  const stop = Math.min(t, deadline, item.end);
  if (start > stop || start >= item.end) return null;
  const from = last && t > last.t ? last : hero;
  const relative = time => {
    const u = from === hero ? 1 : (time-from.t)/(t-from.t);
    return {
      x:from.x + (hero.x-from.x)*u - item.pickup.x,
      z:from.z + (hero.z-from.z)*u - item.pickup.z,
    };
  };
  const u = entry(relative(start), relative(stop), eggRadius);
  return u === null ? null : start+(stop-start)*u;
}

export function eggContact(item, items, tracks, pose, last, hero, t, pickedAt, selected = item.actor, eligible) {
  if (item.volatile !== true || !Number.isFinite(pickedAt)) return null;
  const prev = last && last.t < t ? last : null;
  let first = null;
  for (const other of items) {
    const {actor, at, end} = other;
    if (other.volatile !== true || other.id === item.id || actor === selected || (eligible && !eligible(other))) continue;
    const rows = tracks[actor];
    const start = Math.max(prev?.t ?? t, pickedAt, at);
    const until = Math.min(item.end, end);
    const stop = Math.min(t, until);
    if (!rows?.length || start >= until || start > stop || (first && start >= first.time)) continue;

    // 队友沿实录曲线移动。短段内同时扫过双方的位置，不跨死亡或断轨插值。
    const steps = Math.ceil((stop - start) / 20);
    let a = null;
    for (let i = 0; i <= steps; i++) {
      const time = i === steps ? stop : start + (stop-start)*i/steps;
      const p = pose(rows, time);
      if (!p || p.stale || !(p.hp > 0)) { a = null; continue; }
      const f = prev ? (time - prev.t) / (t - prev.t) : 1;
      const x = (prev ? prev.x + (hero.x-prev.x)*f : hero.x) - p.x;
      const z = (prev ? prev.z + (hero.z-prev.z)*f : hero.z) - p.z;
      const b = {x, z, time};
      const u = entry(a ?? b, b, eggClearance);
      if (u !== null) {
        const hit = a ? a.time + (time-a.time)*u : time;
        if (hit < until && (!first || hit < first.time)) {
          first = {actor, time:hit, distance:u === 0 ? Math.hypot(x,z) : eggClearance};
        }
        break;
      }
      a = b;
    }
  }
  return first;
}

// 自由走位和指定搬蛋共用接蛋、携带和碰撞窗口。队友用全团记录，不受职责筛选影响。
export function createEggCarry(eggs, {D,G,pose}) {
  let last, carried, pickedAt, failure;
  function reset() {
    last = carried = failure = null;
    if (G.practice?.egg) G.practice.carried = G.practice.nearCarrier = false;
  }
  function step(t) {
    const {hero,selected} = G;
    const practice=G.practice?.egg ? G.practice : null;
    if (G.mode !== 'walk' || !hero) {
      reset();
      return null;
    }
    if (!last || last.hero !== hero || last.egg !== practice?.egg || t < last.t) reset();
    if (failure) return null;
    if (!carried) {
      for (const item of eggs) {
        if (practice && item.id !== practice.egg) continue;
        // 自由走位可抢先碰到未被带走的蛋，队友背起后就不能再拿。
        const deadline = item.actor === selected ? item.at+1600 : item.at;
        const time = pickupTime(item,last,hero,t,deadline);
        if (time !== null && (!carried || time < pickedAt)) {
          carried = item;
          pickedAt = time;
        }
      }
    }
    if (carried) {
      const hit = eggContact(carried,eggs,D.tracks,pose,last,hero,t,pickedAt,selected,G.team?.hasEgg);
      if (hit) {
        if (practice) practice.carried = false;
        failure = {item:carried, ...hit,
          reason:'你和 '+hit.actor+' 号携卵者进入 3 码内，触发剧毒喷溅，蛇卵提前孵化。背蛋时绕开红圈。'};
        carried = null;
      } else if (practice) {
        // 交蛋帧仍要让任务核对终点，碰撞结算优先。
        practice.carried = true;
      } else if (t >= carried.end) carried = null;
    }
    last = {hero,egg:practice?.egg,t,x:hero.x,z:hero.z};
    return carried;
  }
  return {step,reset,get failure() { return failure; }};
}
