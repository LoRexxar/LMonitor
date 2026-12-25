// 一场日志只有一个时钟。这里接收二维回放已经采样好的时刻，不另起播放循环。
import * as T from '../../portal/raid3d/three.module.min.js';
import {BOSS_CONFIGS} from '../../portal/raid3d/models.js?v=live26';
import {attachReal3dSkin} from '../../portal/raid3d/wow3d-skin.js?v=log1';
import {eggModel, crest, drawWave} from '../../portal/raid3d/ultrax.js?v=log1';

const $ = id => document.getElementById(id);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const cfg = BOSS_CONFIGS[78];
const melee = new Set([70,71,72,103,251,252,255,259,260,261,263,269,577]);
const kind = a => a.role === 'tank' ? 0 : a.role === 'healer' ? 3 : melee.has(a.spec_id) ? 1 : 2;

// 2610 盘卷祭坛。场地中心位于原图 (500,174)，每像素 581.25 / 501 码。
// 日志库的世界坐标为北、西，场地为东、南。WCL 导入时已完成一次轴变换。
const scale = 581.25 / 501;
function place(v, x, y) {
    return v.set(581.25 - 500 * scale - y, 0, 1755 - 174 * scale - x);
}

// 同一次引导可能有首领、尾部、左右两侧多个施法点。只有引导和直接受击有时间证据，
// 每列的宽度、间距和路径为示意，不用画面的相交替代日志中的失误判定。
function waveSources(track) {
    const waves = track.waves.map(([start, t, spell, point, end]) => ({
        start:start ?? t, t, end, spell, origin:point && place(new T.Vector3(),point[0],point[1]),
        yaw:point?.[2] == null ? null : point[2]+Math.PI, speed:13.25, width:8, samples:new Map()
    }));
    const result = [];
    for (const wave of waves) {
        const {spell, t, end, origin} = wave;
        const wing = spell === '1319282', tail = spell === '1311807';
        wave.name = wing ? '翼浪' : tail ? '尾浪' : spell === '1292211' ? '正面浪潮' : '侧浪';
        if (!origin) {
            result.push(wave);
            continue;
        }
        if (wing || tail) {
            if (wave.yaw == null) {
                result.push(wave);
                continue;
            }
            // 两个方向分别以本次施法者的朝向为轴，先画远离另一施法者的一侧。
            const pair = waves.find(v => v.origin && v.spell === (wing ? '1311807' : '1319282') && Math.abs(v.t-t)<900);
            const dx = Math.sin(wave.yaw), dz = Math.cos(wave.yaw);
            const sign = pair && (pair.origin.x-origin.x)*dz-(pair.origin.z-origin.z)*dx > 0 ? -1 : 1;
            const sides = end-t >= 8000 ? [sign,-sign] : [sign];
            sides.forEach((side, i) => {
                const release = i ? (t+end)/2 : t;
                const depth = wing ? 8 : 5;
                for (const lateral of (wing ? [4,11,18,25,32,39] : [7,15,23])) {
                    const p = origin.clone();
                    p.x += dx*depth+side*lateral*dz;
                    p.z += dz*depth-side*lateral*dx;
                    result.push({...wave, t:release, start:i ? release-1800 : wave.start,
                        origin:p, width:wing ? 5.85 : 5.7, range:80});
                }
            });
            continue;
        }
        // 同一人多段直接伤害只取首次。末段从本次首领施法点向本轮实测命中点拟合。
        const frontal = spell === '1292211';
        const contacts = new Map();
        for (const [at,id,point] of track.hits) {
            const dt = (at-t)/1000;
            if (dt<=0 || dt> (frontal ? 8 : 11) || !point || contacts.has(id)) continue;
            const p = place(new T.Vector3(),point[0],point[1]).sub(origin);
            contacts.set(id, {dt, p});
        }
        if (frontal && contacts.size >= 2) {
            const center = new T.Vector3();
            for (const {p} of contacts.values()) center.add(p);
            wave.yaw = Math.atan2(center.x,center.z);
        }
        let sum = 0, weight = 0, edge = 0;
        for (const [id,{p,dt}] of contacts) {
            if (wave.yaw == null) break;
            const along = p.x*Math.sin(wave.yaw)+p.z*Math.cos(wave.yaw);
            const lateral = p.x*Math.cos(wave.yaw)-p.z*Math.sin(wave.yaw);
            if (Math.abs(lateral) > (frontal ? 26 : 14) || along/dt < 8 || along/dt > (frontal ? 23 : 16)) continue;
            if (!frontal && waves.some(other => {
                if (other===wave || other.spell!==spell || other.yaw==null || Math.abs(other.t-t)>1000) return false;
                const x = p.x+origin.x-other.origin.x, z = p.z+origin.z-other.origin.z;
                const speed = (x*Math.sin(other.yaw)+z*Math.cos(other.yaw))/dt;
                return speed>=8 && speed<=16 && Math.abs(x*Math.cos(other.yaw)-z*Math.sin(other.yaw))<=14;
            })) continue;
            wave.samples.set(id, dt);
            sum += along*dt;
            weight += dt*dt;
            edge = Math.max(edge,Math.abs(lateral));
        }
        if (wave.samples.size >= 2) wave.speed = sum/weight;
        wave.width = frontal ? clamp(edge*2+3,24,52) : clamp(edge*2+2,8,28);
        result.push(wave);
    }
    return result;
}

function encounter(arena, track, entries) {
    const eggs = [[],[]], water = [];
    const sources = waveSources(track);
    const ground = (track.ground || []).map(item => ({...item, pos:place(new T.Vector3(),item.x,item.y)}));
    const used = [0,0];
    function shell(big, protectedEgg) {
        const k = +big, i = used[k]++;
        const item = eggs[k][i] ??= eggModel(arena,big);
        item.root.visible = true;
        item.shield.visible = protectedEgg;
        return item;
    }
    function draw(time, enabled) {
        let count = 0, nests = 0, spots = 0, protectedCount = 0;
        const notes = new Set();
        used.fill(0);
        if (enabled) {
            for (const item of ground) {
                if (time<item.start || time>=item.end) continue;
                const big = item.kind === 'big', clutch = item.kind === 'clutch';
                const {root,shield} = shell(big, time<item.shield);
                const size = big ? 2.1 : clutch ? 1.68 : 1.17;
                root.position.copy(item.pos).setY(size*1.38);
                root.scale.setScalar(size);
                root.rotation.y = time*.00036;
                if (shield.visible) {
                    shield.scale.set(1.48,1.84,1.48);
                    shield.children[0].material.uniforms.fracture.value = clamp(1-(item.shield-time)/900,0,1);
                    shield.rotation.y = time*.0016;
                    protectedCount++;
                }
                if (clutch) nests++; else spots++;
            }
            if (nests) notes.add('卵巢 '+nests);
            if (spots) notes.add('地蛋 '+spots+' · 拾取位置示意');
            if (protectedCount) notes.add('保护中 '+protectedCount);
            for (const [start, end, id, spell] of track.eggs) {
                if (time < start || time >= end) continue;
                const actor = entries.get(id);
                if (!actor?.group.visible || actor.dead || actor.stale) continue;
                const big = spell === '1300312';
                const {root} = shell(big, false);
                const {position, rotation} = actor.group;
                root.position.set(position.x - Math.sin(rotation.y), 2.25, position.z - Math.cos(rotation.y));
                root.rotation.y = rotation.y;
                root.scale.setScalar(big ? 1.05 : .77);
                actor.badge = big ? '背大蛋' : '背蛋';
            }
            for (const wave of sources) {
                const {start, t, origin, yaw, name} = wave;
                const age = (time-t)/1000;
                if (time < start || age > 13) continue;
                if (!origin || yaw == null) {
                    if (age < .9) notes.add(name+' · '+(age<0 ? '读条中' : '已施放'));
                    continue;
                }
                const distance = Math.max(0,age)*wave.speed;
                if (distance > (wave.range || 109)) continue;
                const x = origin.x+Math.sin(yaw)*distance, z = origin.z+Math.cos(yaw)*distance;
                if (Math.max(Math.abs(x), Math.abs(z))>63) continue;
                const obj = water[count++] ??= crest(arena);
                drawWave(obj,x,z,yaw,wave.width,age,t/1000,(t-start)/1000);
                notes.add(name+(age<0 ? '蓄力' : ''));
            }
            if (count) notes.add('轨迹示意');
            for (const [t, id] of track.hits) {
                if (t <= time && time < t + 1000 && entries.has(id)) entries.get(id).hit = true;
            }
        }
        eggs.forEach((pool,k) => {
            for (let i=used[k];i<pool.length;i++) pool[i].root.visible = false;
        });
        for (let i=count;i<water.length;i++) water[i].shape.visible = false;
        return [...notes].join(' · ');
    }
    return draw;
}

function controls(canvas, camera, entries, handlers, signal) {
    const pointers = new Map(), target = new T.Vector3();
    const overview = $('scene-overview'), follow = $('scene-follow');
    let yaw, pitch, dist, following = false, drag, pinch, lastTime, span = 0;
    const center = new T.Vector3(), manual = new T.Vector3();
    let panned = false, lastRadius = 101, rotating = false;
    let orientOnArrival = false;
    function setFollow(enabled, actor) {
        following = enabled;
        reset();
        orientOnArrival = enabled && !actor;
        if (enabled && actor?.group.visible) {
            const p = actor.group.position;
            yaw = Math.atan2(p.x, p.z);
        }
    }
    function reset() {
        panned = false;
        orientOnArrival = following;
        yaw = 0;
        pitch = following ? .52 : .98;
        dist = following ? 22 : 101;
        overview.setAttribute('aria-pressed', String(!following));
        follow.setAttribute('aria-pressed', String(following));
    }
    reset();
    function jumps(id, rows, withActor) {
        const button = $(id);
        button.disabled = !rows.length;
        button.addEventListener('click', () => {
            const event = rows.find(item => item.t > lastTime + 50) || rows[0];
            if (!event) return;
            setFollow(withActor);
            handlers.jump(event.t, event.id);
        }, {signal});
    }
    jumps('scene-egg', handlers.track.eggs.filter(([, , id]) => entries.has(id))
        .map(([t, , id]) => ({t,id})), true);
    function grouped(times, gap) {
        const rows = [];
        for (const t of times) if (!rows.length || t-rows.at(-1).t>gap) rows.push({t});
        return rows;
    }
    jumps('scene-ground',grouped((handlers.track.ground || []).filter(e=>e.end-e.start>400)
        .map(e=>e.start+Math.min(1300,Math.floor((e.end-e.start)/2))), 3500),false);
    // 跳到浪头进入场地的时刻，避免停在空白读条；同一时刻多方向只跳一次。
    jumps('scene-wave',grouped(handlers.track.waves.map(([,t]) => Math.min(t+1600,handlers.duration)),1000),false);
    overview.addEventListener('click', () => { following = false; reset(); handlers.redraw(); }, {signal});
    follow.addEventListener('click', () => {
        const current = entries.get(Number($('actor').value));
        const focus = current?.group.visible ? current : [...entries.values()].find(
            entry => entry.actor.role === 'tank' && entry.group.visible && !entry.dead
        ) || [...entries.values()].find(entry => entry.group.visible);
        if (focus) {
            setFollow(true, focus);
            handlers.select(focus.actor.id);
        }
    }, {signal});
    $('scene-reset').addEventListener('click', () => { reset(); handlers.redraw(); }, {signal});
    function zoom(ratio) {
        dist = clamp(dist * ratio, 9, panned ? 330 : 212);
        handlers.redraw();
    }
    function pan(dx,dy) {
        if (!panned) {
            manual.copy(target);
            dist = lastRadius;
            following = false;
            follow.setAttribute('aria-pressed','false');
            overview.setAttribute('aria-pressed','false');
            panned = true;
        }
        // 将像素位移沿相机的左右轴、地面前后轴投影，缩放后拖动仍跟手。
        const step = 2*lastRadius*Math.tan(camera.fov*Math.PI/360)/canvas.clientHeight;
        const dz = dy/Math.max(.32,Math.sin(pitch)), c = Math.cos(yaw), s = Math.sin(yaw);
        manual.x = clamp(manual.x-step*(c*dx+s*dz),-160,160);
        manual.z = clamp(manual.z+step*(s*dx-c*dz),-120,120);
    }
    canvas.addEventListener('wheel', e => {
        e.preventDefault();
        zoom(Math.exp(clamp(e.deltaY * .0013, -.35, .35)));
    }, {passive:false, signal});
    const gesture = () => {
        const [a,b] = pointers.values();
        const dx = b.clientX-a.clientX, dy = b.clientY-a.clientY;
        return {span:Math.max(1,Math.hypot(dx,dy)), angle:Math.atan2(dy,dx),
            x:(a.clientX+b.clientX)/2, y:(a.clientY+b.clientY)/2};
    };
    canvas.addEventListener('contextmenu', e => e.preventDefault(), {signal});
    canvas.addEventListener('pointerdown', e => {
        if (pointers.size>=2 || e.button>2) return;
        canvas.setPointerCapture(e.pointerId);
        pointers.set(e.pointerId, e);
        drag = pointers.size === 1 ? e : null;
        rotating = e.button===2 || e.shiftKey;
        if (pointers.size === 2) pinch = gesture();
    }, {signal});
    canvas.addEventListener('pointermove', e => {
        const prev = pointers.get(e.pointerId);
        if (!prev) return;
        pointers.set(e.pointerId, e);
        if (pointers.size > 1) {
            const next = gesture();
            yaw += next.angle-pinch.angle;
            if (!following) pan(next.x-pinch.x,next.y-pinch.y);
            zoom(pinch.span / next.span);
            pinch = next;
        } else {
            if (drag && Math.hypot(e.clientX - drag.clientX, e.clientY - drag.clientY) < 4) return;
            const dx = e.clientX-(drag || prev).clientX, dy = e.clientY-(drag || prev).clientY;
            drag = null;
            if (rotating) {
                yaw -= dx*.008;
                pitch = clamp(pitch+dy*.006,.13,1.54);
            } else pan(dx,dy);
            handlers.redraw();
        }
    }, {signal});
    canvas.addEventListener('pointerup', e => {
        if (drag && !rotating && drag.button===0 && drag.pointerId === e.pointerId &&
            Math.hypot(e.clientX-drag.clientX, e.clientY-drag.clientY) < 4) {
            const id = handlers.pick(e.offsetX, e.offsetY);
            if (id != null) handlers.select(id);
            else handlers.togglePlayback();
        }
        pointers.delete(e.pointerId);
        drag = null;
    }, {signal});
    function release(e) {
        pointers.delete(e.pointerId);
        drag = null;
    }
    canvas.addEventListener('lostpointercapture', release, {signal});
    canvas.addEventListener('pointercancel', release, {signal});
    return (state, selected) => {
        const active = following && selected?.group.visible;
        const showDeath = selected?.group.visible && selected.dead;
        // 依据此刻活人的分布构图，转场直接定位，连续播放时平滑移动。
        let left = 160, right = -160, near = -120, far = 120;
        for (const entry of entries.values()) {
            if (entry.npc || (entry.dead && entry !== selected) || !entry.group.visible) continue;
            const {x,z} = entry.group.position;
            left = Math.min(left,x);
            right = Math.max(right,x);
            far = Math.min(far,z);
            near = Math.max(near,z);
        }
        const dt = state.time - lastTime;
        const ease = dt >= 0 && dt < 250 ? 1 - Math.exp(-dt / 380) : 1;
        if (left <= right) {
            const wide = Math.max(Math.abs(left), Math.abs(right)) > 65;
            const fitParty = wide || showDeath;
            const x = (left+right)/2, z = (near+far)/2;
            center.lerp(target.set(fitParty ? x : x*.46, 1, fitParty ? z : z*.45), ease);
            const size = Math.max(0, right-left, (near-far) * (showDeath ? 1.42 : 1));
            span += (size-span)*ease;
            state.inWings = wide;
            lastTime = state.time;
        }
        if (active && orientOnArrival) {
            yaw = selected.group.rotation.y + Math.PI/2;
            orientOnArrival = false;
        }
        if (active) target.copy(selected.group.position).setY(selected.height * .46);
        else target.copy(panned ? manual : center);
        const fit = Math.max(80, (span+28) / Math.min(1.6,camera.aspect), (span+25)*.78);
        const radius = panned ? dist : active ? Math.max(dist, selected.height * 1.65) :
            clamp(fit * (following ? 1 : dist/101), 12, 330);
        lastRadius = radius;
        if (panned && Math.abs(manual.x)>55) state.inWings = true;
        state.selected = active ? selected.actor.id : -1;
        state.dist = radius;
        camera.position.setFromSphericalCoords(radius, Math.PI/2 - pitch, yaw).add(target);
        camera.lookAt(target);
        return following && !active;
    };
}

function markers(context, camera, entries) {
    const v = new T.Vector3(), targets = [];
    const widths = new Map();
    function widthOf(text) {
        if (!widths.has(text)) widths.set(text,Math.ceil(context.measureText(text).width));
        return widths.get(text);
    }
    function paint({w, h, dpr, selectedId, compareId, layers, effects, selectedPlayers, activeMechanics, failures}) {
        context.setTransform(dpr,0,0,dpr,0,0);
        context.clearRect(0,0,w,h);
        targets.length = 0;
        context.font = '600 12px system-ui, sans-serif';
        context.textAlign = 'center';
        const labels = [], mistakes = new Map();
        if (layers.mechanics) for (const event of activeMechanics) {
            const fail = failures.get(event);
            if (fail) mistakes.set(fail.actor.id, fail.text);
        }
        for (const entry of entries.values()) {
            const {actor, group, height, dead, badge, hit, hp, stale} = entry;
            if (!group.visible) continue;
            v.copy(group.position).setY(dead ? .4 : height * .55).project(camera);
            if (v.z < -1 || v.z > 1 || Math.abs(v.x)>1.1 || Math.abs(v.y)>1.1) continue;
            const x = (1 + v.x) * w/2, y = (1 - v.y) * h/2;
            const chosen = actor.id === selectedId, compared = actor.id === compareId;
            const marked = selectedPlayers.has(actor.id), mistake = mistakes.get(actor.id);
            const named = actor.family === 'Player' && (marked || chosen || compared || hit || mistake || layers.names);
            const tank = actor.role === 'tank', boss = entry.npc === 257758;
            const color = dead ? '#ffc8c5' : hit || mistake ? '#ff6749' : (chosen || badge) ? '#ffdd77' :
                compared ? '#97ebff' : boss ? '#ff9281' : marked ? actor.color || '#fff' : tank ? '#72dcff' : '#c3f9cf';
            targets.push({x,y,id:actor.id});
            if (chosen || compared || hit || mistake || marked || badge || tank || (dead && effects)) {
                const radius = chosen || hit || marked || mistake ? 12 : 8;
                context.beginPath();
                context.arc(x,y,radius,0,Math.PI*2);
                if (marked) {
                    context.strokeStyle = '#061424';
                    context.lineWidth = 5;
                    context.stroke();
                    context.fillStyle = 'rgba(255,255,255,.14)';
                    context.fill();
                }
                context.lineWidth = chosen || hit || mistake || marked ? 2.6 : 1.6;
                context.strokeStyle = color;
                context.stroke();
            }
            if (tank && !dead) {
                context.fillStyle = '#8fe7ff';
                context.strokeStyle = '#173249';
                context.lineWidth = 1.5;
                context.beginPath();
                context.moveTo(x-6, y-19);
                context.lineTo(x+6, y-19);
                context.lineTo(x+5, y-12);
                context.lineTo(x,y-8);
                context.lineTo(x-5,y-12);
                context.closePath();
                context.fill();
                context.stroke();
            }
            const bar = boss || chosen || compared || (layers.health && actor.family === 'Player');
            const label = [chosen && compareId ? 'A' : compared ? 'B' : '',
                boss ? '乌拉特克' : '', badge && (named || badge === '背大蛋') ? badge : '',
                hit ? '浪潮命中' : '', mistake, dead && effects ? '阵亡' : stale && chosen ? '上次位置' : '']
                .filter(Boolean).join(' ');
            if (!label && !bar && !named) continue;
            v.copy(group.position).setY(dead ? 1.5 : badge ? 4.1 : height * 1.09).project(camera);
            const top = Math.max(boss && w < 500 ? 55 : 17, Math.min(y - (tank ? 24 : 12), (1 - v.y)*h/2 - 3));
            if (label || named) labels.push({actor,x,y,top,label,named,marked,color,
                priority:mistake || hit ? 4 : chosen || compared ? 3 : marked ? 2 : boss ? 1 : 0});
            if (bar && hp != null) {
                const width = boss ? 80 : (chosen || compared) ? 45 : 21;
                context.fillStyle = '#0f1923';
                context.fillRect(x-width/2-1, top+1, width+2, 5);
                context.fillStyle = color;
                context.fillRect(x-width/2,top+2,width*hp,3);
            }
        }
        // 同时中招或全选施法者时先排失误姓名，错位标签用细线连回各自单位。
        const occupied = [];
        const limit = activeMechanics.length ? 56 : 18;
        const crowded = labels.length>10;
        const steps = [0,-20,20,-40,40,-60,60,-80,80,-100,100,-120,120,-140,140,-160,160];
        for (const {actor,x,y,top,label,named,marked,color,priority} of labels.sort((a,b)=>b.priority-a.priority)) {
            const nw = named ? Math.min(124,widthOf(actor.name)+10) : 0;
            const sw = label ? widthOf(label)+10 : 0;
            const width = nw+sw;
            let left = clamp(x-width/2,3,w-width-3), bottom = top;
            let found = false;
            const offsets = [0, -width*.78, width*.78, -width*1.55, width*1.55, -w, w];
            if (x>w/2) offsets.splice(1,2,width*.78,-width*.78);
            for (const d of steps) {
                bottom = top+d;
                if (bottom<limit || bottom>h-3) continue;
                for (const offset of offsets) {
                    left = clamp(x-width/2+offset,3,w-width-3);
                    if (occupied.some(r=>left<r.right && left+width>r.left && Math.abs(bottom-r.bottom)<19)) continue;
                    // 集中站位时优先把名牌推向两侧，留出模型和命中圈。
                    if (!crowded && Math.abs(d)<60 && targets.some(p=>Math.abs(bottom-7-p.y)<15 &&
                        p.x>left-8 && p.x<left+width+8)) continue;
                    found = true;
                    break;
                }
                if (found) break;
            }
            if (!found && !priority) continue;
            if (!found) bottom = Math.max(limit,top);
            occupied.push({left:left-3,right:left+width+3,bottom});
            if (bottom!==top || Math.abs(left+width/2-x)>12) {
                context.strokeStyle = crowded ? 'rgba(245,249,255,.35)' : 'rgba(245,249,255,.72)';
                context.lineWidth = 1;
                context.beginPath();context.moveTo(x,y);
                context.lineTo(clamp(x,left+4,left+width-4),bottom-8);context.stroke();
            }
            context.fillStyle = '#081323ee';
            context.beginPath();
            context.roundRect(left,bottom-15,width,16,4);
            context.fill();
            if (marked || priority===4) {
                context.strokeStyle = priority===4 ? '#ff6749' : '#fbf5cd';
                context.lineWidth = 1.4;
                context.stroke();
            }
            if (named) {
                if (actor.lightPlate) {
                    context.fillStyle = '#fff';
                    context.beginPath();context.roundRect(left,bottom-15,nw,16,4);context.fill();
                }
                context.fillStyle = actor.color || '#fff';
                context.fillText(actor.name,left+nw/2,bottom-3,nw-6);
            }
            if (label) {
                context.fillStyle = color;
                context.fillText(label,left+nw+sw/2,bottom-3,sw-6);
            }
        }
    }
    function pick(x,y) {
        let best = 22, id;
        for (const point of targets) {
            const distance = Math.hypot(x-point.x,y-point.y);
            if (distance < best) { best = distance; id = point.id; }
        }
        return id;
    }
    return {paint, pick};
}

export async function createScene({actors, track, duration, signal, progress, redraw, select, jump, togglePlayback, onLost}) {
    const container = $('scene-viewport');
    const overlay = document.createElement('canvas');
    overlay.setAttribute('aria-label','本次战斗的三维回放，点击空白处播放或暂停，点击单位选中目标');
    const renderer = new T.WebGLRenderer({antialias:true, alpha:false});
    const arena = new T.Scene(), camera = new T.PerspectiveCamera(54,1,.18,530);
    const entries = new Map(), raiderEntries = [], npcEntries = [];
    const D = {key:78, map:{}, spec:{}, npcids:{}};
    let bossId;
    const clutches = new Set(track.ground?.filter(r=>r.kind==='clutch').map(r=>r.actor));
    for (const actor of actors.values()) {
        if (clutches.has(actor.id)) continue;
        const player = actor.family === 'Player';
        const npc = !player && Number(actor.guid.split('-')[5]);
        const model = cfg.byNpcId[npc];
        if (!player && !model) continue;
        const group = new T.Group();
        group.visible = false;
        const height = player ? 2.3 : (cfg.models[model]?.h || 3);
        if (player) {
            raiderEntries.push({playerId:actor.id, group});
            D.spec[actor.id] = actor.spec_id;
        } else {
            if (npc === 257758) bossId = actor.id;
            D.npcids[actor.id] = npc;
            npcEntries.push({actorId:actor.id, slotIdx:actor.id, group});
        }
        entries.set(actor.id, {actor, group, height, npc});
    }
    D.casts = track.casts.filter(row => D.npcids[row[4]]);
    const events = {swings:[], casts:[], loggedOnly:true};
    for (const [time, src, swing] of track.actions) {
        if (!entries.has(src)) continue;
        if (swing) events.swings.push([time,0,0,src]);
        else events.casts.push([time,src]);
    }
    const G = {time:0, fx:true, dist:101, selected:-1};
    const engine = {arena, renderer, camera, D, G, kind:id => kind(actors.get(id)),
        render:() => renderer.render(arena,camera)};
    const inputs = new AbortController();
    let skin;
    function dispose() {
        inputs.abort();
        skin?.dispose();
        arena.traverse(obj => {
            obj.geometry?.dispose();
            obj.material?.dispose();
        });
        renderer.dispose();
        renderer.forceContextLoss();
        renderer.domElement.remove();
        overlay.remove();
    }
    try {
        skin = await attachReal3dSkin(engine, {raiderEntries, npcEntries, voxelArena:[], ghostLines:[]},
            {assetMap:track.assets, events, signal, onProgress:progress, onAsyncReady:redraw});
        signal.throwIfAborted();
        const mechanics = encounter(arena, track, entries);
        const hud = markers(overlay.getContext('2d'), camera, entries);
        const updateCamera = controls(overlay, camera, entries, {redraw, select, jump, togglePlayback, track, duration, pick:hud.pick}, inputs.signal);
        renderer.domElement.addEventListener('webglcontextlost', onLost, {signal:inputs.signal});
        container.append(renderer.domElement, overlay);
        return {
            dispose, bossId, caption:'',
            paint(frame) {
                const {w,h,time,selectedId,layers,points,ready} = frame;
                const dpr = Math.min(frame.dpr, 1.65);
                if (overlay.width !== Math.round(w*dpr) || overlay.height !== Math.round(h*dpr)) {
                    overlay.width = Math.round(w*dpr);
                    overlay.height = Math.round(h*dpr);
                    renderer.setSize(overlay.width,overlay.height,false);
                    camera.aspect = w/h;
                    camera.updateProjectionMatrix();
                }
                for (const entry of entries.values()) {
                    entry.group.visible = false;
                    entry.badge = '';
                    entry.hit = false;
                }
                let count = 0;
                for (const p of points) {
                    const entry = entries.get(p.id);
                    if (!entry || !ready) continue;
                    const {group} = entry;
                    place(group.position, p.x, p.y);
                    if (Math.abs(group.position.x)>160 || Math.abs(group.position.z)>120) continue;
                    entry.dead = p.dead;
                    entry.stale = Math.abs(time-p.t) > 4000;
                    entry.hp = p.max > 0 ? clamp(p.hp / p.max,0,1) : null;
                    group.visible = !entry.stale || p.dead;
                    group.rotation.y = p.facing == null ? Math.atan2(-group.position.x,-group.position.z) : p.facing+Math.PI;
                    group.rotation.x = entry.npc && p.dead ? -Math.PI/2 : 0;
                    group.rotation.z = !entry.npc && p.dead ? Math.PI/2 : 0;
                    if (group.visible && !entry.npc) count++;
                }
                G.time = time;
                const missing = updateCamera(G, entries.get(selectedId));
                const note = mechanics(time, ready && layers.mechanics);
                let carried = 0;
                for (const entry of entries.values()) if (entry.badge) carried++;
                engine.render();
                hud.paint({...frame,dpr});
                const death = entries.get(selectedId)?.dead && layers.names ? actors.get(selectedId)?.name : '';
                this.caption = !ready ? '正在读取当前时段…' :
                    ['乌拉特克', count+' 名玩家', entries.get(selectedId)?.dead ? (death || '选中单位')+'已阵亡' : '', carried ? '背蛋 '+carried+' 人' : '', missing ? '跟随目标缺少坐标' : '', note].filter(Boolean).join(' · ');
            }
        };
    } catch (err) {
        dispose();
        throw err;
    }
}
