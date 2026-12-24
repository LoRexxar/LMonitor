import {addEncounters,markRule,encounterStep,suggestedDrop,catchOrb,soakCount} from './mechanics.js?v=live14';

// 该场史诗乌拉特克的实时包只含大蛋标记。补录同场已核对的 39 次剧毒之壳。
// 背蛋记录.csv → 获得、移除、回放槽位、硬化移除、卵坐标 x/z、首次出现。毫秒均相对开战。
// 槽位已跳过没有轨迹的队员，不能用原始团员列表的序号。更换录像后不跨场沿用。
const shellRows = [
  [21468,40298,5,21432,-12.37,5.84,10710],
  [22726,40299,16,20591,17.25,-0.39,10924],
  [23509,40299,2,23443,6.98,11.9,11190],
  [23941,40299,1,20881,1.17,-5.31,11311],
  [26233,40298,13,23049,-9.08,-1.8,10505],
  [28447,40299,14,28393,-31.31,-1.2,10321],
  [30073,43528,4,23379,-16.84,0.37,11536],
  [32264,40298,11,24228,0.83,16.45,10111],
  [90285,134272,5,90178,8.84,5.15,80333],
  [94966,134272,1,93572,7.76,-9.55,80923],
  [95296,134272,16,93718,-8.08,11.16,81517],
  [96056,134272,7,95296,0.83,16.45,80110],
  [109716,134272,4,85841,1.17,-5.31,81123],
  [109880,137508,14,93532,6.98,11.9,80506],
  [111659,137508,15,94562,11.97,-3.12,80713],
  [112876,137508,11,99624,24.98,-1.89,81339],
  [219521,228653,14,194863,87.56,-61.93,179576],
  [220848,228290,4,202355,72.36,-69.46,184377],
  [221591,227776,12,204632,68.14,-69.79,184377],
  [221792,230319,17,204329,85.24,-65.49,180817],
  [222189,229678,10,201573,74.17,-73.27,184377],
  [223583,231219,11,204029,68.52,-75.31,183180],
  [224953,235798,2,210457,62.94,-79.73,184377],
  [226594,233204,3,207484,62.35,-75.1,184377],
  [232146,238611,5,199191,-92.47,-57.06,182454],
  [232146,242234,7,223323,-65.98,-82.75,190973],
  [232147,238963,6,204431,-71.76,-73.71,185389],
  [232147,239822,15,203642,-70.84,-69.57,185389],
  [232147,240125,8,207376,-66.68,-68.96,185389],
  [232809,241437,9,209123,-60.58,-74.76,188903],
  [233143,241944,1,203398,-66.75,-74.45,188902],
  [331030,344358,16,330954,1.17,-5.31,324367],
  [334645,350444,15,333008,6.98,2.92,324743],
  [337489,344358,7,336204,-22.91,0.35,324578],
  [338940,348423,14,338917,0.54,26.02,324174],
  [340230,344358,9,338491,3.64,-33.18,324743],
  [341361,348423,6,339097,17.02,15.51,324105],
  [342769,350444,10,340334,-13.69,14.78,324481],
  [344060,348423,2,340874,24.98,-1.89,324278],
];

function sameEggFight(d) {
  return d.duration === 596358 && d.tracks.length === 20 &&
    d.marks.some(([a, b, q, id]) => q === 1300312 && id === 12 && a === 247086 && b === 265311);
}

// 只用点名、光环、结算对象和已记录的配对取队员，不按职业或章节镜头猜分工。
const marks = {
  1294933: ['fire', '带火', '蛇行烈焰', '带火绕开队友'],
  1288260: ['share', '集合分摊', '不稳定的瘴气', '带红圈与分摊组集合'],
  1281913: ['foam', '引导泡沫', '瘟疫泡沫', '分散，别让喷射穿过人群'],
  1296025: ['nova', '引导新星', '闪现新星', '把落点带出近战区'],
  1305963: ['cyst', '放囊肿', '剧毒涌动', '远离队伍，把囊肿留在外侧'],
  1285425: ['wind', '引导侧风', '狂怒侧风', '和另一组错开站位，让飞行路线相交'],
  1285453: ['wind', '引导侧风', '狂怒侧风', '和另一组错开站位，让飞行路线相交'],
  1290814: ['pool', '放脓液', '盘卷脓液', '带圈离队，留出回场路线'],
  1293979: ['spit', '引导喷吐', '腐蚀唾液', '把喷吐方向带离队友'],
  1282419: ['orb', '放毒球', '烈性毒液', '把球留在下一次劈砍的方向'],
  1283485: ['axe', '引导处斩', '处斩', '到分摊组，砸下后躲开斧头'],
  1299266: ['axe', '引导处斩', '冷酷处斩', '带到分摊组，避开另一组'],
  1295360: ['egg', '搬蛋', '恶性甲壳', '触碰蛇卵自动背起，躲开浪头'],
  1300312: ['egg', '搬蛋', '厄鳞外壳', '触碰大蛋自动背起，送往大锅'],
  1307612: ['egg', '搬蛋', '剧毒之壳', '破盾后触碰蛇卵，绕开其他携卵者的 3 码红圈，避免提前孵化'],
  1311611: ['fang', '挣脱毒牙', '攫取毒牙', '按实录分批走到毒牙断裂位置'],
  1312967: ['purge', '引导清除', '易爆清除', '离开人群，排毒时别让绿圈盖到队友'],
};
const impacts = {
  1284451: ['drop', '踩水滴', '剧毒水滴', '分区接住水滴'],
  1282602: ['bile', '接胆汁', '催化胆汁', '分散接住落点'],
};

export function buildAssignments(tracks, engine, waves = [], zones = []) {
  const {battle:d,level,events}=tracks, {ids,kind,pose}=engine;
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
      id, type:key, name, actor, at, start:Math.max(0, at - 4000), end:Math.min(end, d.duration), hint, ...extra,
    });
  }
  // 读条、实际承伤坦克及每一口撕咬均来自同场记录。小圈和按键是训练判定。
  const isTank = i => players.has(i) && kind?.(i) === 0;
  const isDamage = i => players.has(i) && [1,2].includes(kind?.(i));
  for (const [a,b,q] of d.casts) {
    if (q !== 1298367) continue;
    const bites = d.impact.filter(([t,,i,spell]) =>
      spell === 1298369 && t >= b && t <= b+3400 && isTank(i));
    if (!bites.length || bites.some(row => row[2] !== bites[0][2])) continue;
    const ticks = bites.map(row => row[0]);
    add(['wrath','换嘲站圈','蛇母之怒','读条时进小圈按 E 换嘲，守住 '+ticks.length+' 次撕咬。漏嘲或出圈判团灭。'],
      bites[0][2], a, ticks.at(-1)+350, {ticks});
  }
  for (const [t,i,j] of events?.taunts || []) {
    if (t<5000 || !isTank(i) || !(j===d.boss || (j>=31 && j<30+(d.count||1)))) continue;
    // 同一次撕咬中的嘲讽必须连站小圈，不能另外提供一个提前通过的普通接怪任务。
    if (j===d.boss && groups.get('wrath')?.items.some(item=>item.actor===i && item.at<=t && t<=item.end)) continue;
    add(['taunt','换嘲接怪',d.name,'接近实录接怪点，按 E 嘲讽，留在圈内稳住目标。'], i,t,t+1800);
  }
  const casts = events?.casts || [];
  const healers = new Set();
  for (const [t,i,j] of casts) {
    if (t<6000 || t>d.duration-5500 || !isTank(j) || kind(i)!==3 || healers.has(i)) continue;
    healers.add(i);
    add(['guard','照看坦克','保护 '+j+' 号','靠近标记的坦克，按 E 锁定，保持治疗距离直至两次治疗命中。'],
      i,t,t+5500,{tank:j});
  }
  if (d.key === 78 && level === 'mythic' && sameEggFight(d)) {
    for (const [a, b, actor, crack, x, z, appeared] of shellRows) {
      add(marks[1307612], actor, a, b, {egg:true, volatile:true, crack, appeared, pickup:{x,z}});
      const slot = d.adds?.findIndex(rows => rows.length && rows[0][0] < crack &&
        rows.at(-1)[0] >= crack-300 && Math.hypot(-rows[0][2]-x,rows[0][1]-z)<.25);
      if (!(slot>=0)) continue;
      const first = d.adds[slot][0][0];
      const team = new Set(casts.filter(([t,i,j]) => j===31+slot && t>=first && t<=crack && isDamage(i))
        .map(row => row[1]));
      for (const i of team) {
        if (crack-first < 3200) continue;
        add(['shield','转火破盾','剧毒之壳','按 E 转火卵盾，在破盾前自动命中两次。近战要贴近。'],
          i,first,crack,{pickup:{x,z},handoff:i===actor ? 'egg-'+actor+'-'+a : null});
      }
    }
  }
  for (const [a, b, q, actor] of d.marks || []) {
    const egg = marks[q]?.[0] === 'egg';
    // 未记录蛇卵实体位置的场次，只用携带开始时本人的位置，不补造破盾。
    const rule=marks[q];
    // 击杀截断的点名没有结算和撤离阶段，不能让玩家在录像末帧练一个必败任务。
    if (!rule || (!egg && b>=d.duration)) continue;
    if (egg) {
      add(rule,actor,a,b,{egg,big:q===1300312,volatile:level==='mythic' && q===1307612});
      continue;
    }
    const options=markRule(d,level,q,actor,b);
    if (!options) continue;
    const due=options.due ?? b;
    if (q===1312967) {
      const launched=waves.filter(w=>w.actor===actor && w.m===b);
      if (launched.length) {
        options.launched=launched;
        options.hint='带圈离队，朝空地放浪。浪消失前别让它扫到队友';
      }
    }
    const retreat=options.launched ? Math.max(...options.launched.map(w=>w.end))-due
      : options.cross ? 2800 : options.clear ? 2000 : 0;
    const hint=options.hint || (options.wind && level==='heroic' ? '迎风走，身后留出退路' : rule[3]);
    if (retreat && due+retreat>d.duration) continue;
    add(rule,actor,a,due+retreat,{q,due,hint,...options});
  }
  for (const [a, b, q, actor, , state] of d.casts) {
    if (q === 1296062 && !['未完成','中止','点名'].includes(state))
      add(['spin','引导旋壳','旋壳','沿外圈引走旋转'], actor,a,b+2680,{q,due:b,route:true,clear:2,hint:'提前靠外引导，锁定后横移避开三枚旋壳'});
  }
  for (const [t, , actor, q] of d.impact || []) {
    if (impacts[q]) add(impacts[q], actor, t, t + 1100, {impact:true,radius:q===1284451?1.88:3.68});
  }
  if (d.key === 41 && level === 'mythic') {
    for (const [a, enter, , actor] of d.depth)
      add(['well','进井','紧攫深渊','轮到本组再靠井，进入井口'],actor,a,enter,{enter,goal:{x:0,z:0}});
  }
  addEncounters(tracks,engine,zones,add);
  // 幽魂盘卷的冲击点与实绘圈一致。只将同一时刻、同一落点的交蛋与分摊联动。
  if (d.key===78 && pose) for (const [,b,x,z,q] of d.tele || []) {
    if (q!==1299010) continue;
    const goal={x:x*.62,z:z*.62};
    const inside=p=>dist(goal,p)<=10;
    const team=ids.filter(i=>{
      const p=pose(d.tracks[i],b);
      return p.hp>0 && !p.stale && inside(p);
    });
    for (const egg of groups.get('egg')?.items || []) {
      if (Math.abs(egg.end-b)<=50 && team.includes(egg.actor)) egg.coil={goal,at:b,minimum:team.length>=4 ? 4 : 0};
    }
    // 回放中凑不齐四人时，已在圈内的玩家无法替队友补位，不强加不可完成的目标。
    for (const actor of team) {
      if (team.length<4 || groups.get('egg')?.items.some(i=>i.actor===actor && i.at<=b && i.end>=b-50)) continue;
      add(['coil','盘卷分摊','幽魂盘卷','进入盘卷落点 10 码，至少 4 人分摊'],actor,b,b+500,
        {goal,impact:true,radius:10,minimum:4});
    }
  }
  // 每位输出队员取一段开场集火，供没有点名的队员练习跟随首领保持射程。
  const attacking = new Set();
  for (const [t,i,j] of casts) {
    if (j!==d.boss || t<5000 || t>d.duration-5500 || !isDamage(i) || attacking.has(i)) continue;
    attacking.add(i);
    add(['burst','集火首领',d.name,'按 E 锁定首领，跟随移动，保持射程完成两次攻击。'],i,t,t+5500);
  }
  // 每种浪只选各职责一个站着会被击中的起点。用同一条浪的网格验证，不拿原队员的扣血代替练习判定。
  const drills = new Set();
  for (const wave of waves) {
    const {source,actor:caster,m,p,a,speed} = wave;
    const start = Math.max(0,wave.start ?? m-2400);
    for (const actor of ids) {
      const key = (source || '浪墙')+'-'+kind(actor);
      if (drills.has(key) || actor===caster) continue;
      const spot=pose(d.tracks[actor],start);
      if (spot.stale || spot.hp<=0) continue;
      const hit=m+1000*((spot.x-p.x)*Math.sin(a)+(spot.z-p.z)*Math.cos(a))/speed;
      if (hit<m+600 || hit>wave.end || hit<start+2800 || hit>d.duration-1000 || !wave.touches(spot,hit)) continue;
      if (waves.some(w=>w.m<=start && start<w.end && w.touches(spot,start))) continue;
      add(['wave','躲浪',caster ? caster+' 号放浪' : source || '腐蚀浪潮','注意交叉来浪，避开浪头和尾流'],
        actor,m,Math.min(wave.end,hit+1500),{start});
      drills.add(key);
    }
  }
  const result = [...groups.values()];
  for (const group of result) group.items.sort((a,b) => a.at - b.at || a.actor - b.actor);
  return result;
}

// 圈的大小、按键窗口和所需命中数只用于练习。实录目标、时间和原始轨迹不重写。
const gold = '#ffda82', mint = '#73f8da';
const dist = (a,b) => Math.hypot(a.x-b.x, a.z-b.z);
const verbs = {
  rend:'放圈', fire:'放火', share:'分摊', neutralize:'消毒', foam:'引导',
  nova:'放新星', cyst:'放囊肿', wind:'引导', pool:'放脓液', spit:'引导',
  orb:'放毒球', bomb:'破盾', axe:'分摊', fang:'挣脱', purge:'引导',
  drop:'接水滴', bile:'接胆汁', feast:'分摊', spin:'引导', well:'进井', pair:'对球',
  wrath:'换嘲', taunt:'嘲讽', guard:'锁定坦克', shield:'转火卵盾', burst:'集火',
};
export function createGuide(item, engine, linked=false) {
  const {D,G,camera,Vector3,pose}=engine;
  const point = engine.automated ? null : new Vector3();
  const {type, at, end, ticks} = item;
  const path = D.tracks[item.actor];
  const pickup = item.pickup || pose(path, at);
  const tank = type==='wrath' || type==='taunt';
  const combat = ['guard','shield','burst'].includes(type);
  const due = ticks?.[0] ?? (item.impact ? at : item.enter ?? item.due ?? end);
  const original = item.goal ?? (tank ? pose(path, ticks ? due : at) : item.impact ? pickup : pose(path,due));
  const goal = item.spread || item.source!=null ? suggestedDrop(item,engine,original) : original;
  // 实录中含高速移动和位移技能，步行每秒约 8 码。只在练习中给长距离路线留出反应时间。
  const startPos = pose(path,item.start);
  const pace = (from,to,ms) => Math.max(.25, Math.min(1, ms / (1000 + dist(from,to)*170)));
  const rate = item.egg ? Math.min(pace(startPos,pickup,at+800-item.start),pace(pickup,goal,end-at))
    : item.ball ? Math.min(pace(startPos,pickup,at-item.start),pace(pickup,goal,due-at))
    : item.partner || item.route || item.spread || item.share || item.shield || item.impact || item.enter || item.contains
      ? pace(startPos,goal,due-item.start) : 1;
  const open = ticks ? at : type==='taunt' ? at-1200 : combat ? at : due-2500;
  const deadline = type==='taunt' ? at+900 : due;
  const verb = verbs[type] || '就位';
  let state, result, hits, serial, feedback, until, previous;
  function reset() {
    state = {egg:item.egg ? item.id : null,pair:type==='pair',orb:item.ball,flight:item.flight};
    if (!linked) G.practice=state;
    previous=null;
    result = null;
    hits = serial = until = 0;
    feedback = '';
  }
  function finish(status, reason) {
    if (!result) result = {status, reason};
    return result.reason;
  }
  function success(reason) { return finish('success', reason); }
  function miss(reason) { return finish(ticks ? 'wipe' : 'failure', reason); }
  function action() {
    if (result || state.focus || state.taunted || !(tank || combat)) return '';
    return verb;
  }
  function project(p, h = 0.22) {
    if (!point) return null;
    point.set(p.x, h, p.z).project(camera);
    if (Math.abs(point.z) > 1) return null;
    return [(1 + point.x) * 640, (1 - point.y) * 360];
  }
  function marker(ctx, target, color, label, egg = false) {
    if (!point) return;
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
    // 终点直线可能穿过队友的危险圈，背剧毒之卵时只标位置。
    if (dist(G.hero, target) > 2 && !(item.volatile && state.carried)) {
      ctx.setLineDash([6,7]);
      ctx.beginPath();
      ctx.moveTo(...src);
      ctx.lineTo(x,y);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.beginPath();
    if (direct && scale === 1) {
      if (!egg) ctx.ellipse(x, y, 23, 10, 0, 0, 2*Math.PI);
    }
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
    ctx.fillText(label, x, y-(egg ? 46 : 14));
  }
  function ring(ctx, target, radius, label, danger=false) {
    if (!point) return;
    const color = danger ? '#ff8767' : dist(G.hero,target)<=radius ? mint : gold;
    if (project(target)) {
      ctx.beginPath();
      let whole = true;
      for (let i=0;i<=40;i++) {
        const a = Math.PI*i/20;
        const p = project({x:target.x+radius*Math.cos(a),z:target.z+radius*Math.sin(a)},.12);
        if (!p) { whole=false; break; }
        if (!i) ctx.moveTo(...p); else ctx.lineTo(...p);
      }
      if (whole) {
        ctx.fillStyle = color+'36';
        ctx.fill();
        ctx.lineWidth = 3;
        ctx.strokeStyle = color;
        ctx.stroke();
      }
    }
    if (label) marker(ctx,target,color,label);
  }
  function target(t) {
    if (item.egg) return state.carried ? goal : pickup;
    return goal;
  }
  const radius = () => item.radius ?? 3;
  function warn(text) {
    feedback = text;
    until = G.time + 800;
  }
  function prompt(t) {
    return t>=open && t<=deadline;
  }
  function act() {
    const t=G.time;
    if (!action() || t<item.start || t>end) return;
    if (!prompt(t)) return warn('还没到时机 · 等待倒计时');
    if (combat) {
      state.focus = {key:item.id, actor:item.tank ?? D.boss, spot:item.pickup,
        heal:type==='guard', boss:type==='burst',
        name:type==='guard' ? item.tank+' 号坦克' : type==='shield' ? '卵盾' : '首领'};
      return;
    }
    if (dist(G.hero,target(t))>radius()) return warn('距离过远 · 先进入标记圈');
    until = 0;
    state.taunted = true;
  }
  function draw(ctx) {
    if (result) return result.reason;
    const t=G.time;
    const last=previous;
    previous={t,x:G.hero.x,z:G.hero.z};
    const positionAt=m=>{
      if (!last || t<=last.t || m>=t) return G.hero;
      const u=Math.max(0,(m-last.t)/(t-last.t));
      return {x:last.x+(G.hero.x-last.x)*u,z:last.z+(G.hero.z-last.z)*u};
    };
    const time = limit => (Math.max(0,limit-t)/1000/rate).toFixed(1)+' 秒';
    const cue = text => t<until ? feedback : text;
    if (combat) {
      const focus = state.focus, strike = G.strike;
      if (focus && strike?.key===item.id && strike.serial!==serial && strike.time<=end) {
        serial = strike.serial;
        if (++hits===2) return success(type==='guard' ? '已连续治疗目标坦克两次。'
          : type==='shield' ? '已完成破盾。' : '集火完成，两次攻击均已命中。');
      }
      if (t>=end) return miss(!focus ? '未按 E '+verb+'。' : '仅命中 '+hits+' 次，提前锁定并保持射程。');
      const p = item.pickup || pose(D.tracks[item.tank ?? D.boss],t);
      marker(ctx,p,focus ? mint : gold,focus?.name || verb);
      if (t<at) return cue(time(at)+' 后按 E '+verb);
      return cue((focus ? (focus.heal ? '治疗 ' : '命中 ')+hits+'/2 · 保持射程' : '按 E '+verb)+' · '+time(end));
    }
    if (type==='wave') {
      if (t>=end) return success('避开腐蚀浪潮，安全通过。');
      return (t<at ? item.name+' · '+time(at)+' 后发出' : '躲开浪道 · '+time(end));
    }
    const p = target(t);
    const inside = dist(positionAt(due),p)<=radius();
    if (tank) {
      ring(ctx,p,3,state.taunted ? '已接怪' : '接怪点');
      if (ticks && state.taunted && D.tracks[D.boss]) {
        const a = project(pose(D.tracks[D.boss],t),3);
        const b = project(G.hero,1.8);
        if (a && b) {
          ctx.beginPath();
          ctx.moveTo(...a);
          ctx.lineTo(...b);
          ctx.lineWidth = 3;
          ctx.strokeStyle = inside ? '#ffac5c' : '#ff576c';
          ctx.stroke();
        }
      }
      if (!state.taunted && t>=deadline) return miss('未及时换嘲。进入小圈，倒计时结束前按 E 接怪。');
      if (ticks) {
        while (hits<ticks.length && t>=ticks[hits]) {
          if (dist(positionAt(ticks[hits]),p)>radius()) return miss('第 '+(hits+1)+' 次撕咬时离开小圈，团队承受了撕咬。');
          hits++;
        }
        if (hits && t-ticks[hits-1]<220) {
          const pos = project(G.hero,1.25);
          if (pos) {
            const f = (t-ticks[hits-1])/220;
            ctx.beginPath();
            ctx.arc(...pos,24+f*25,0,2*Math.PI);
            ctx.lineWidth = 5;
            ctx.strokeStyle = 'rgba(255,143,76,'+(1-f)+')';
            ctx.stroke();
          }
        }
        if (hits===ticks.length) return success('换嘲成功，已在圈内接住全部 '+hits+' 次撕咬。');
        if (hits) return (inside?'稳住站位':'马上回圈')+' · 撕咬 '+hits+'/'+ticks.length;
      } else if (t>=end) return inside ? success('接怪成功，已稳住站位。') : miss('换嘲后离开了接怪点。');
      if (t<open) return cue('进小圈 · '+time(open)+' 后开始换嘲');
      return cue((state.taunted ? '已换嘲 · 留在圈内' : inside ? '按 E '+verb : '进圈按 E '+verb)
        +' · '+time(state.taunted && !ticks ? end : deadline));
    }
    if (item.egg) {
      if (!state.carried) {
        const crack = item.crack ?? at;
        if (t>at+1600 || t>=end) return miss('错过接蛋。等护盾消失后直接碰到蛋身。');
        marker(ctx,pickup,gold,item.pickup ? '蛇卵' : '蛇卵 · 参考位置',true);
        if (t<crack) return (item.crack ? '等破盾' : '准备接蛋')+' · '+time(crack);
        return '触碰蛋身自动背起 · '+time(Math.min(at+1600,end));
      }
      if (item.coil) {
        const {goal:spot,at:impact}=item.coil;
        const inside=p=>dist(p,spot)<=10;
        const mine=inside(positionAt(end));
        const count=soakCount(engine,item,Math.min(impact,t),inside)+Number(mine);
        if (t>=end) {
          if (!mine) return miss('交蛋时错过幽魂盘卷。带蛋进入分摊圈，注意和其他携卵者保持间距。');
          if (count<4 && item.coil.minimum) return miss('幽魂盘卷分摊人数不足，只有 '+count+' 人存活并在圈内，需要 4 人。');
          return success('已送达并参与幽魂盘卷分摊，共 '+count+' 人。'+(count<4?'本轮实录队友不足，团队仍有风险。':''));
        }
        if (t>=impact-4000) {
          ring(ctx,spot,10,'盘卷分摊');
          return '带蛋进圈 · '+count+' 人在内 · '+(item.volatile?'保持 3 码间距 · ':'')+time(end);
        }
      }
      const delivered = dist(positionAt(end),goal)<=3;
      if (t>=end) return delivered ? success('已背蛋到达参考终点。') : miss('背蛋结束时未到达参考终点。');
      marker(ctx,goal,delivered ? mint : gold,'参考终点');
      if (t<end-3000 && !state.nearCarrier) marker(ctx,pose(path,t+900),mint,'路线');
      const instruction = state.nearCarrier ? '远离 '+state.nearCarrier+' 号' : delivered ? '保持位置' : item.big ? '送往大锅'
        : item.volatile ? '绕开携卵者 3 码红圈' : '躲开浪头，前往终点';
      return '已背蛋 · '+instruction+' · '+time(end);
    }
    const cueText=encounterStep(item,engine,state,{
      time,marker:(...args)=>marker(ctx,...args),edge:(p,r,danger=true)=>ring(ctx,p,r,'',danger),success,miss,goal,gold,mint,
      positionAt,last,
    });
    if (cueText!=null) return cueText;
    if (t>=due) return inside ? success('已完成'+verb+'，结算时站位正确。')
      : miss('未及时'+verb+'。'+item.hint+'。');
    ring(ctx,p,radius(),item.impact ? item.name : '参考点');
    return (inside ? '保持站位' : item.hint)+' · '+time(due);
  }
  function onHit(zone) {
    if (item.ball && zone?.orb===item.ball) return miss('诱变毒液撞到了其他液滴。紫球要避开所有球，绿球要避开紫球。');
    if (type==='cyst' && zone?.cyst!=null) return miss('碰到了粘稠囊肿。离开落点后绕开其他囊肿。');
    if (zone && (item.zone===zone || (['spin','spit','foam'].includes(type) && zone?.name===item.name && G.time>=due)))
      miss('被'+zone.name+'击中。'+item.hint+'。');
  }
  reset();
  return {draw, reset, act, rate, onHit, get state() { return state; }, get ready() { return !!action() && prompt(G.time); },
    get action() { return action(); }, get result() { return result; },
    get finished() { return !!result; }};
}

// 一次接管只有一个玩家。职责列表决定从哪里开始，不裁掉同一玩家同时要处理的点名。
// 转火、治疗和避险是自选教学，不能把回放中的每一次攻击都变成额外按键任务。
export function linkedTasks(task,groups,actor,start,end) {
  const pending=[];
  for (const group of groups) for (const item of group.items) {
    if (item.actor!==actor || item===task || (task && item.id===task.id)) continue;
    if (item.at>end && item.id!==task?.handoff) continue;
    if (['guard','burst','shield','wave','dodge'].includes(item.type)) continue;
    const swap=item.type==='taunt' || item.type==='wrath';
    if (swap && (!task || item.at<start || ['taunt','wrath'].includes(task.type))) continue;
    // 接管之前已落地的技能只保留场地伤害。自由走位可自行选蛋，不强制接原队员的蛋。
    const due=item.impact ? item.at : item.due ?? item.enter ?? item.end;
    if (due<=start || (item.egg && !task) || ((item.egg || item.ball) && item.at<start)) continue;
    if (item.impact && (!task || item.at<task.at || (task.egg && item.type==='coil'))) continue;
    if (item.flight && item.flight<start) continue;
    const open=item.impact ? item.at-2000 : item.egg || item.ball || swap ? item.start : item.at-1200;
    pending.push({item,open,due});
  }
  return pending.sort((a,b)=>a.open-b.open);
}

// 阶段沿用连讲的原战斗秒数。一次只接管同一个队员，跨界的点名留到实际结算。
export function buildPhaseRoutes(boss,groups,{D,pose},members) {
  const byActor=new Map(members.map(id=>[id,[]]));
  for (const group of groups) for (const item of group.items) {
    // 普通集火仍由自动攻击负责，单项练习才额外要求按键锁定首领。
    if (item.type!=='burst') byActor.get(item.actor)?.push({...item,label:group.label});
  }
  return boss.cycles.map((first,phase)=>{
    const next=boss.cycles[phase+1];
    const rows=boss.rows.slice(first,next);
    const start=Math.round(rows[0].s*1000);
    const end=next==null ? D.duration : Math.round(boss.rows[next].s*1000);
    const label=rows[0].phase, routes=[];
    for (const [actor,items] of byActor) {
      const steps=[];
      for (const item of items.filter(i=>i.at>=start && i.at<end).sort((a,b)=>a.at-b.at)) {
        // 范围攻击可在同轮命中多个卵盾，单人只选一个转火目标，优先自己将接走的卵。
        if (item.type==='shield') {
          const same=steps.findIndex(i=>i.type==='shield' && i.end>item.at);
          if (same>=0) {
            if (item.handoff) steps[same]=item;
            continue;
          }
        }
        steps.push(item);
      }
      steps.sort((a,b)=>a.at-b.at);
      let from=Math.min(start,...steps.map(i=>i.start));
      const until=Math.min(D.duration,Math.max(end,...steps.map(i=>i.end)));
      const path=D.tracks[actor];
      // 开怪首个坐标晚于零点时，和回放一样用首帧站位，不能跳过已出现的点名。
      const p=pose(path,Math.max(from,path[0][0]));
      if (p.hp<=0 || p.stale) {
        // 转场时已阵亡的队员只从本阶段真实恢复行动的位置接管。
        const resume=path.find(r=>r[0]>from && r[4]>0);
        if (!resume || resume[0]>=(steps[0]?.at ?? until)) continue;
        from=resume[0];
      }
      // 一秒内同名的多次踩水滴等合在一条提示中，命中判定仍逐次执行。
      const cues=[];
      for (const step of steps) {
        const last=cues.at(-1);
        if (step.impact && last?.type===step.type && step.at-last.at<1000) {
          last.hits++;
          step.cueId=last.id;
        } else cues.push({...step,hits:1});
      }
      routes.push({id:'phase-'+phase+'-'+actor,phase,name:label,actor,steps,cues,rows,
        at:start,start:from,end:until,hint:rows[0].tip});
    }
    routes.sort((a,b)=>b.steps.length-a.steps.length || a.actor-b.actor);
    return {label,start,end,routes};
  });
}

// 连练始终走全程音轨。只压缩教学已标出的空档，危险预警、转阶段和移动前恢复原速。
function phasePace(task,engine,zones) {
  const blocked=[
    ...engine.D.phases.map(([t])=>[t-5000,t+5000]),
    ...engine.D.casts.map(([a,b])=>[a-3000,b+1000]),
    ...zones.map(z=>[z.start-3000,z.end+1000]),
    ...task.steps.map(i=>[i.start-3000,i.end+1000]),
  ].filter(([a,b])=>a<task.end && b>task.start);
  const windows=[];
  for (const row of task.rows) {
    if (row.skip) windows.push([(row.s-row.skip)*1000,row.s*1000]);
    if (row.e-row.s>1.6*(row.b-row.a)) windows.push([row.s*1000,row.e*1000]);
  }
  let gaps=windows.map(([a,b])=>[Math.max(task.start+3000,a),Math.min(task.end-3000,b)]);
  for (const [a,b] of blocked) {
    if (!gaps.length) break;
    gaps=gaps.flatMap(([s,e])=>[[s,Math.min(e,a)],[Math.max(s,b),e]]).filter(([s,e])=>e-s>=3000);
  }
  return t=>gaps.some(([a,b])=>t>=a && t<b) && !engine.G.keys.size && !engine.G.hero.speed ? 1.6 : 1;
}

export function createPractice(task, groups, engine, begin, zones=[]) {
  const {G}=engine;
  const phase=task?.steps;
  const pace=phase && phasePace(task,engine,zones);
  const main=task && !phase ? createGuide(task,engine) : null;
  const primary=phase ? {} : main?.state;
  const free={free:true};
  const pending=phase ? phase.map(item=>({item,open:item.start,due:item.impact ? item.at : item.due ?? item.enter ?? item.end}))
    .sort((a,b)=>a.open-b.open) : linkedTasks(task,groups,G.selected,task?.start ?? begin,task?.end ?? engine.D.duration);
  const active=[];
  let index=0, result, extra='', completed=0, pinned, delivery='';
  let rate=main?.rate ?? 1, current;
  const lead=main && {item:task,guide:main};
  function prepare(t) {
    if (result) return;
    while (index<pending.length && pending[index].open<=t) {
      const row=pending[index++];
      row.guide=createGuide(row.item,engine,true);
      active.push(row);
    }
    // 每个判定各有自己的计数和接触历史。只向场景投影当前携带物、配色和位移。
    const shared=primary || free;
    const rows=lead && !main.result ? [lead,...active] : active;
    const egg=rows.find(r=>r.item.egg);
    const orb=rows.find(r=>r.item.ball);
    if (phase) {
      shared.focus=active.find(r=>r.guide.state.focus)?.guide.state.focus;
      shared.taunted=active.some(r=>r.guide.state.taunted);
      if (shared.egg!==egg?.item.id) shared.carried=shared.nearCarrier=false;
      rate=active.length ? Math.min(...active.map(r=>r.guide.rate)) : pace(t);
    }
    shared.egg=egg?.item.id;
    shared.pair=rows.some(r=>r.item.type==='pair');
    shared.flight=rows.find(r=>r.item.flight)?.item.flight;
    shared.orb=orb?.item.ball;
    if (orb) {
      const state=orb.guide.state;
      catchOrb(orb.item,state,G,t);
      shared.picked=state.picked;
      shared.pickedAt=state.pickedAt;
    }
    G.practice=primary || (orb || shared.pair || shared.flight ? free : null);
  }
  function onHit(zone) {
    main?.onHit(zone);
    for (const row of active) row.guide.onHit(zone);
  }
  function draw(ctx) {
    const t=G.time;
    const text=main?.draw(ctx);
    if (main?.result && main.result.status!=='success') {
      result=main.result;
      return text;
    }
    // 主目标完成后收完正在处理的点名和指定交接，不继续串入整场之后的新任务。
    if (main?.result && !pinned) {
      pinned=true;
      primary.focus=null;
      const handoff=pending.slice(index).find(row=>row.item.id===task.handoff);
      if (handoff) {
        handoff.guide=createGuide(handoff.item,engine,true);
        active.push(handoff);
      }
      index=pending.length;
    }
    let next, second;
    for (let i=0;i<active.length;) {
      const row=active[i], {item,guide}=row;
      if (item.egg) Object.assign(guide.state,{carried:primary.carried,nearCarrier:primary.nearCarrier});
      if (pinned && item.at>t && item.id!==task.handoff && !guide.state.picked && !guide.state.carried && !guide.state.taunted) {
        active.splice(i,1);
        continue;
      }
      const cue=guide.draw(ctx);
      if (guide.result || t>item.end) {
        if (guide.result?.status!=='success') {
          result={status:guide.result?.status || 'failure',name:item.name,reason:guide.result?.reason || '未及时处理'+item.name+'。',start:item.start};
          return result.reason;
        }
        if (item.id===task?.handoff) delivery=guide.result.reason;
        completed++;
        active.splice(i,1);
        continue;
      }
      if (!next || row.due<next.due) {
        second=next;
        next={...row,cue};
      } else if (!second || row.due<second.due) second={...row,cue};
      i++;
    }
    if (phase) {
      current=next?.item;
      extra=second && second.item.label!==current.label ? second.item.label+' · '+second.cue : '';
      if (t>=task.end) {
        result=completed===phase.length
          ? {status:'success',reason:completed ? '存活至阶段结束，已完成 '+completed+' 项分工。' : '已存活至阶段结束。'}
          : {status:'failure',reason:'阶段结束时仍有分工未完成。'};
        return result.reason;
      }
      if (next) return next.item.label+' · '+next.cue;
      const upcoming=pending[index]?.item;
      const row=task.rows.findLast(r=>r.s*1000<=t);
      const tip=row && t<row.e*1000 ? row.acts[engine.kind(task.actor)] || row.tip : '跟随团队走位，避开地面危险';
      return (upcoming ? Math.ceil((upcoming.at-t)/1000)+' 秒后 · '+upcoming.label : '存活至转场或结束')+' · '+tip;
    }
    if (pinned && !active.length) {
      const details=delivery || '已同时完成 '+completed+' 项机制。';
      result=completed ? {...main.result,reason:main.result.reason+' '+details} : main.result;
      return result.reason;
    }
    extra=next ? (next.item.type==='taunt'?'换嘲接怪':next.item.name)+' · '+next.cue : '';
    return main?.result ? '主目标完成，继续处理同时发生的机制' : text;
  }
  const control=()=>main?.action ? main : (active.find(row=>row.guide.ready) || active.find(row=>row.guide.action))?.guide;
  return {prepare,draw,onHit,act:()=>control()?.act(),get rate(){return rate;},
    get current(){return current;},get completed(){return completed;},
    get extra(){return extra;}, get result(){return result;},
    get action(){return control()?.action;},get ready(){return control()?.ready;}};
}
