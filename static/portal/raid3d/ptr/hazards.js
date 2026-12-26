// 日志锚定施放和目标，碰撞宽度、伤害量与队友反应时间属于训练示意。
import {
  distance,
  nearLine,
  shift
} from './rules.js';
export function contact(v, a) {
  if (a.b) return nearLine(v, a.p, a.b) <= a.w;
  const d = distance(v, a.p);
  return a.rim ? Math.abs(d - a.r) < 1.2 : d <= a.r;
}
export function timeline(D, art, from, to) {
  const list = [];
  const add = (a, b, why, shape) => {
    if (a <= to && b >= from) list.push({
      a,
      b,
      why,
      shape
    })
  };
  const point = (t, i, r, why) => {
    if (i < 0 || t + 650 < from || t - 1400 > to) return;
    const p = art.unit(i, t);
    if (!p.stale) add(t - 1400, t + 650, why, () => ({
      p,
      r,
      land: t
    }));
  };
  for (const [a, b, q, i] of D.marks) {
    if (q === 1310960 && i > 0) point(b, i, 8, '尖刺爆发');
  }
  for (const [, b, q] of D.casts)
    if (q === 1310265) point(b, 0, 4, '践踏');
  for (const [m, i, q] of D.damage)
    if (q === 1327752 && i > 0) point(m, i, 2.7, '光耀洪流');
  for (const [m, k, q] of D.objEvents || [])
    if (q === 1334389) {
      const [, x, z] = D.objects[k][0];
      add(m - 1100, m + 550, '矩阵冲击', () => ({
        p: {
          x,
          z
        },
        r: 5,
        land: m
      }));
    }
  for (const {
      p,
      wall,
      end,
      back,
      v
    }
    of art.flights) {
    if (v.stale || p.stale) continue;
    add(end, end + 1100, '晶体投掷', () => ({
      p,
      b: wall,
      w: 1.5
    }));
    if (Number.isFinite(back)) add(back, back + 2600, '晶体回旋', t => ({
      p: wall,
      b: art.unit(0, t),
      w: 1.5
    }));
  }
  for (const [a, b, q, i, j] of D.echo || []) {
    if (q === 1331543 && j >= 0) {
      const p = art.unit(j, a);
      if (!p.stale) add(a, a + 940, '守卫双击', t => ({
        p,
        r: 34 * (t - a) / 940,
        rim: true
      }))
    }
    if (q === 1321541 && i > 0) point(b, i, 6, '封锁爆发');
  }
  for (const [a, b, q, tag, i] of D.fx || []) {
    if (b < from || a > to || i < 0) continue;
    const p = art.unit(i, a);
    if (p.stale) continue;
    const at = (r, x) => shift(p, Math.sin(x) * r, Math.cos(x) * r);
    if (tag === '射线') {
      const hit = D.key === 2910 && D.damage.find(([m, i, q]) => m >= a && m < a + 850 && i > 0 && i < 31 && q === 1323466);
      const v = hit && art.unit(hit[1], hit[0]);
      const yaw = v && !v.stale ? Math.atan2(v.x - p.x, v.z - p.z) : p.yaw;
      add(a, b, tag, () => ({
        p,
        b: at((D.map.radius - 6) * 1.28, yaw),
        w: 1.42,
        land: a + (b - a) * .35
      }))
    }
    if (tag === '环') add(a, b, tag, t => ({
      p,
      r: 5 + (t - a) * 3 / (b - a),
      land: a + (b - a) * .55
    }));
    if (tag === '共鸣') add(a, b, tag, t => ({
      p,
      r: (D.map.radius - 6) * .7 * (t - a) / (b - a),
      rim: true
    }));
    if (tag === '弹片')
      for (let n = 0; n < 8; n++) add(a, b, tag, t => ({
        p,
        b: at((D.map.radius - 6) * .6, n * Math.PI / 4),
        w: 1,
        land: (a + b) / 2
      }));
    if (tag === '冲击' || tag === '脉冲') add(a, b, tag, t => ({
      p,
      r: (tag === '冲击' ? 22 : 28) * (t - a) / (b - a),
      rim: true
    }));
    if (tag === '裂隙') add(a, b, tag, t => ({
      p,
      r: 4 + 6 * (t - a) / (b - a)
    }));
    if (tag === '旋转')
      for (const sign of [-1, 1]) add(a, b, tag, t => ({
        p: {
          x: 0,
          z: 0
        },
        b: shift(at(D.map.radius - 6, Math.PI * ((t - a) / (b - a) + sign / 2)), -p.x, -p.z),
        w: 1.6
      }));
  }
  return (t, objects) => {
    for (const {
        a,
        b,
        shape,
        why
      }
      of list)
      if (t >= a && t < b) {
        const marker = shape(t);
        objects.push({
          ...marker,
          why,
          live: !(t < marker.land)
        });
      }
  }
}
