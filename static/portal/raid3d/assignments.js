// 该场史诗乌拉特克的实时包只含大蛋标记。补录同场已核对的 39 次剧毒之壳。
// 背蛋记录.csv → 获得、移除、回放槽位、硬化移除、卵坐标 x/z。毫秒均相对开战。
// 槽位已跳过没有轨迹的队员，不能用原始团员列表的序号。更换录像后不跨场沿用。
const shellRows = [
  [21468,40298,5,21432,-12.37,5.84],
  [22726,40299,16,20591,17.25,-0.39],
  [23509,40299,2,23443,6.98,11.9],
  [23941,40299,1,20881,1.17,-5.31],
  [26233,40298,13,23049,-9.08,-1.8],
  [28447,40299,14,28393,-31.31,-1.2],
  [30073,43528,4,23379,-16.84,0.37],
  [32264,40298,11,24228,0.83,16.45],
  [90285,134272,5,90178,8.84,5.15],
  [94966,134272,1,93572,7.76,-9.55],
  [95296,134272,16,93718,-8.08,11.16],
  [96056,134272,7,95296,0.83,16.45],
  [109716,134272,4,85841,1.17,-5.31],
  [109880,137508,14,93532,6.98,11.9],
  [111659,137508,15,94562,11.97,-3.12],
  [112876,137508,11,99624,24.98,-1.89],
  [219521,228653,14,194863,87.56,-61.93],
  [220848,228290,4,202355,72.36,-69.46],
  [221591,227776,12,204632,68.14,-69.79],
  [221792,230319,17,204329,85.24,-65.49],
  [222189,229678,10,201573,74.17,-73.27],
  [223583,231219,11,204029,68.52,-75.31],
  [224953,235798,2,210457,62.94,-79.73],
  [226594,233204,3,207484,62.35,-75.1],
  [232146,238611,5,199191,-92.47,-57.06],
  [232146,242234,7,223323,-65.98,-82.75],
  [232147,238963,6,204431,-71.76,-73.71],
  [232147,239822,15,203642,-70.84,-69.57],
  [232147,240125,8,207376,-66.68,-68.96],
  [232809,241437,9,209123,-60.58,-74.76],
  [233143,241944,1,203398,-66.75,-74.45],
  [331030,344358,16,330954,1.17,-5.31],
  [334645,350444,15,333008,6.98,2.92],
  [337489,344358,7,336204,-22.91,0.35],
  [338940,348423,14,338917,0.54,26.02],
  [340230,344358,9,338491,3.64,-33.18],
  [341361,348423,6,339097,17.02,15.51],
  [342769,350444,10,340334,-13.69,14.78],
  [344060,348423,2,340874,24.98,-1.89],
];

function sameEggFight(d) {
  return d.duration === 596358 && d.tracks.length === 20 &&
    d.marks.some(([a, b, q, id]) => q === 1300312 && id === 12 && a === 247086 && b === 265311);
}

// 只用点名、光环、结算对象和已记录的配对取队员，不按职业或章节镜头猜分工。
const marks = {
  1287427: ['rend', '放圈', '精华撕裂', '把圈带离人群，给自己留退路'],
  1294933: ['fire', '带火', '蛇行烈焰', '带火绕开队友'],
  1288260: ['share', '集合分摊', '不稳定的瘴气', '带红圈与分摊组集合'],
  1296880: ['neutralize', '撞圈消毒', '变幻的原型毒液', '找同样带圈的队友相撞'],
  1281913: ['foam', '引导泡沫', '瘟疫泡沫', '分散，别让喷射穿过人群'],
  1296025: ['nova', '引导新星', '闪现新星', '把落点带出近战区'],
  1305963: ['cyst', '放囊肿', '剧毒涌动', '远离队伍，把囊肿留在外侧'],
  1285425: ['wind', '引导侧风', '狂怒侧风', '和另一组错开站位，让飞行路线相交'],
  1285453: ['wind', '引导侧风', '狂怒侧风', '和另一组错开站位，让飞行路线相交'],
  1290814: ['pool', '放脓液', '盘卷脓液', '带圈离队，留出回场路线'],
  1293979: ['spit', '引导喷吐', '腐蚀唾液', '把喷吐方向带离队友'],
  1282419: ['orb', '放毒球', '烈性毒液', '把球留在下一次劈砍的方向'],
  1310881: ['bomb', '炸弹破盾', '幽暗炸弹', '靠近需要破盾的队友，避开其他人'],
  1283485: ['axe', '引导处斩', '处斩', '到分摊组，砸下后躲开斧头'],
  1299266: ['axe', '引导处斩', '冷酷处斩', '带到分摊组，避开另一组'],
  1295360: ['egg', '搬蛋', '恶性甲壳', '避开浪头，跟随参考路线'],
  1300312: ['egg', '搬蛋', '厄鳞外壳', '背好大蛋，留意孵化时间'],
  1307612: ['egg', '搬蛋', '剧毒之壳', '与其他背蛋人拉开 3 码'],
  1311611: ['fang', '挣脱毒牙', '攫取毒牙', '按约定分批挣脱'],
  1312967: ['purge', '引导清除', '易爆清除', '留意箭头方向，避开队友'],
};
const impacts = {
  1284451: ['drop', '踩水滴', '剧毒水滴', '分区接住水滴'],
  1282602: ['bile', '接胆汁', '催化胆汁', '分散接住落点'],
  1290662: ['feast', '分摊盛宴', '贪婪盛宴', '跟本组进场分摊'],
};

export function buildAssignments({battle: d, level, events}, {ids}) {
  const groups = new Map(), players = new Set(ids), seen = new Set();
  function add(rule, actor, at, end, extra) {
    if (!rule || !players.has(actor) || !d.tracks[actor]?.length ||
        !(0 <= at && at < d.duration && end > at)) return;
    const [key, label, name, hint] = rule;
    const id = [key, actor, at].join('-');
    if (seen.has(id)) return;
    seen.add(id);
    if (!groups.has(key)) groups.set(key, {id:key, label, items:[]});
    groups.get(key).items.push({
      id, name, actor, at, start:Math.max(0, at - 4000), end:Math.min(end, d.duration), hint, ...extra,
    });
  }
  if (d.key === 78 && level === 'mythic' && sameEggFight(d)) {
    for (const [a, b, actor, crack, x, z] of shellRows) {
      add(marks[1307612], actor, a, b, {egg:true, crack, pickup:{x,z}});
    }
  }
  for (const [a, b, q, actor] of d.marks || []) {
    add(marks[q], actor, a, b, {egg:marks[q]?.[0] === 'egg'});
  }
  for (const [a, b, q, actor, , state] of d.casts) {
    if (q === 1296062 && !['未完成','中止','点名'].includes(state))
      add(['spin','引导旋壳','旋壳','沿外圈引走旋转'], actor, a, b);
  }
  for (const [t, , actor, q] of d.impact || []) {
    if (impacts[q]) add(impacts[q], actor, t, t + 1100, {impact:true});
  }
  if (d.key === 41 && level === 'mythic') {
    for (const [a, b, , actor] of events.rend) add(marks[1287427], actor, a, b);
    for (const [a, , b, actor] of d.depth)
      add(['well','进井','紧攫深渊','跟小队进井，转火回响'], actor, a, b);
  }
  // 只提供有对应队员且确实消除的配对，未记录的初始球数不作推算。
  for (const wave of d.tox || []) {
    for (const [t, a, b, value] of wave.events) {
      if (value !== 4 || !players.has(a) || !players.has(b)) continue;
      for (const [actor, partner] of [[a,b], [b,a]]) {
        const start = wave.tags[actor][0];
        add(['pair','对球','螺旋毒素','找 ' + partner + ' 号，凑齐四红四绿'],
          actor, start, t, {partner});
      }
    }
  }
  const result = [...groups.values()];
  for (const group of result) group.items.sort((a,b) => a.at - b.at || a.actor - b.actor);
  return result;
}

// 金色为接蛋点，薄荷色为实录路线。仅比较练习者和参考点的位置，不修改实录或队友行为。
const gold = '#ffda82', mint = '#73f8da';
const dist = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
export function createGuide(item, {D, G, camera, Vector3, pose}) {
  const point = new Vector3();
  const path = D.tracks[item.actor];
  const pickup = item.pickup || pose(path, item.at);
  // 卵坐标与携带者轨迹是两组采样，原片拾取瞬间最多相差 4.15 码。
  // 无卵坐标时只参照光环获得时的站位。容差仅用于走位练习。
  const pickupRadius = item.pickup ? 4.5 : 3;
  let carried, finish;
  function reset() {
    carried = false;
    finish = '';
  }
  function project(p, h = 0.22) {
    point.set(p.x, h, p.z).project(camera);
    if (Math.abs(point.z) > 1) return null;
    return [(1 + point.x) * 640, (1 - point.y) * 360];
  }
  function badge(ctx) {
    const pos = project(G.hero, (G.hero.y || 0) + 3.1);
    if (!pos) return;
    const [x,y] = pos;
    ctx.beginPath();
    ctx.ellipse(x, y, 10, 14, -0.16, 0, Math.PI*2);
    ctx.fillStyle = gold;
    ctx.fill();
    ctx.strokeStyle = '#382910';
    ctx.lineWidth = 3;
    ctx.stroke();
    ctx.fillStyle = '#a76221';
    for (const [dx,dy] of [[-2,-6], [4,0], [-3,5]]) {
      ctx.beginPath();
      ctx.arc(x+dx, y+dy, 2.5, 0, Math.PI*2);
      ctx.fill();
    }
  }
  function marker(ctx, target, color, label) {
    const src = project(G.hero);
    if (!src) return;
    // 目标在镜头外时，沿脚下指向目标的方向绘制边缘提示。
    const [sx,sy] = src;
    const direct = project(target);
    const dst = direct || project({
      x:G.hero.x + (target.x - G.hero.x) * 0.03,
      z:G.hero.z + (target.z - G.hero.z) * 0.03,
    });
    if (!dst) return;
    const dx = dst[0]-sx, dy = dst[1]-sy;
    const scale = Math.min(direct ? 1 : Infinity,
      dx ? (dx > 0 ? 1230-sx : sx-50) / Math.abs(dx) : Infinity,
      dy ? (dy > 0 ? 655-sy : sy-110) / Math.abs(dy) : Infinity);
    if (!(scale > 0 && Number.isFinite(scale))) return;
    const x = sx + dx*scale, y = sy + dy*scale;
    ctx.strokeStyle = color;
    ctx.lineWidth = 3;
    ctx.shadowColor = '#06121c';
    ctx.shadowBlur = 5;
    if (dist(G.hero, target) > 2) {
      ctx.setLineDash([6,7]);
      ctx.beginPath();
      ctx.moveTo(...src);
      ctx.lineTo(x,y);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.beginPath();
    if (direct && scale === 1) ctx.ellipse(x, y, 23, 10, 0, 0, 2*Math.PI);
    else {
      const heading = Math.atan2(dy, dx);
      ctx.moveTo(x-18*Math.cos(heading-0.6),y-18*Math.sin(heading-0.6));
      ctx.lineTo(x,y);
      ctx.lineTo(x-18*Math.cos(heading+0.6),y-18*Math.sin(heading+0.6));
    }
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.font = 'bold 18px "Microsoft YaHei", sans-serif';
    ctx.textBaseline = 'bottom';
    ctx.textAlign = 'center';
    ctx.fillText(label, x, y-14);
  }
  function draw(ctx) {
    const t = G.time;
    if (t < item.start) return '还没到本次分工，可点重练';
    if (finish) return finish;
    if (t >= item.end) {
      if (!item.egg) finish = '本次练习结束';
      else if (!carried) finish = '未接到蛋，可重练';
      else {
        const end = pose(path, item.end);
        finish = end.stale ? '背蛋阶段结束' : dist(G.hero, end) <= 3
          ? '已背蛋到达参考终点' : '背蛋结束，偏离参考终点';
      }
      return finish;
    }
    if (item.egg && !carried) {
      // 破盾前不能拿蛋，延迟少许以容纳移动输入和跨帧结算。
      const open = item.crack ?? item.at;
      if (t > item.at + 1600) {
        finish = '错过接蛋，点重练再试';
        return finish;
      }
      if (t < open || dist(G.hero, pickup) > pickupRadius) {
        marker(ctx, pickup, gold, '接蛋');
        if (t < open) return (item.crack ? '等破盾' : '准备接蛋') + ' · ' +
          Math.ceil((open - t) / 1000) + ' 秒';
        return '靠近金圈接蛋';
      }
      carried = true;
    }
    // 对球标出同场实录的搭档，其他机制给出稍提前的队员站位。
    const target = item.partner ? pose(D.tracks[item.partner], t)
      : item.impact ? pickup : pose(path, Math.min(t + 900, item.end));
    if (!target.stale) {
      marker(ctx, target, mint, item.partner ? item.partner + ' 号' : item.impact ? '落点' : '参考');
    }
    if (carried) {
      badge(ctx);
      return '已背蛋 · ' + item.hint;
    }
    if (t < item.at) return Math.ceil((item.at - t) / 1000) + ' 秒后 · ' + item.hint;
    return item.hint;
  }
  reset();
  return {draw, reset, get finished() { return !!finish; }};
}
