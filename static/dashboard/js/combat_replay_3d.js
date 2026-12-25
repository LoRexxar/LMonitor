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

// 浪头没有连续位置。以本场施法点和朝向为基准，用同一轮的直接命中坐标校准速度。
// 仅采用落在唯一一条波带上的实测点，持续伤害和方向不明的来源不参与。
function waveSources(track) {
    const waves = track.waves.map(([start, t, spell, point]) => ({
        start: start ?? t, t, spell, origin: point && place(new T.Vector3(), point[0], point[1]),
        yaw: point?.[2] == null ? null : point[2] + Math.PI, speed:13.25, width:8, samples:new Map()
    }));
    for (const [t, id, point] of track.hits) {
        if (!point) continue;
        const p = place(new T.Vector3(), point[0], point[1]);
        const options = [];
        for (const wave of waves) {
            if (wave.spell !== '1298570' || wave.yaw === null) continue;
            const dt = (t-wave.t)/1000;
            if (dt <= 0 || dt > 11) continue;
            const dx = p.x-wave.origin.x, dz = p.z-wave.origin.z;
            const along = dx*Math.sin(wave.yaw) + dz*Math.cos(wave.yaw);
            const lateral = dx*Math.cos(wave.yaw) - dz*Math.sin(wave.yaw);
            if (Math.abs(lateral) <= 14 && along/dt >= 8 && along/dt <= 16) options.push({wave, dt, along, lateral});
        }
        if (options.length === 1) options[0].wave.samples.set(id, options[0]);
    }
    for (const wave of waves) {
        if (wave.samples.size < 2) continue;
        let sum = 0, weight = 0, min = 0, max = 0;
        for (const {dt, along, lateral} of wave.samples.values()) {
            sum += along * dt;
            weight += dt * dt;
            min = Math.min(min, lateral);
            max = Math.max(max, lateral);
        }
        wave.speed = sum/weight;
        wave.width = clamp(2*Math.max(-min,max)+2,8,28);
    }
    return waves;
}

function encounter(arena, track, entries) {
    const eggs = new Map(), water = [];
    const sources = waveSources(track);
    function draw(time, enabled) {
        let count = 0, prompt = '';
        for (const item of eggs.values()) item.root.visible = false;
        if (enabled) {
            for (const [start, end, id, spell] of track.eggs) {
                if (time < start || time >= end) continue;
                const actor = entries.get(id);
                if (!actor?.group.visible || actor.dead || actor.stale) continue;
                const big = spell === '1300312';
                const key = id + ':' + big;
                if (!eggs.has(key)) eggs.set(key, eggModel(arena, big));
                const {root, shield} = eggs.get(key);
                root.visible = true;
                shield.visible = false;
                const {position, rotation} = actor.group;
                root.position.set(position.x - Math.sin(rotation.y), 2.25, position.z - Math.cos(rotation.y));
                root.scale.setScalar(big ? .91 : .69);
                actor.badge = big ? '背大蛋' : '背蛋';
            }
            for (const wave of sources) {
                const {start, t, spell, origin, yaw} = wave;
                const age = (time - t) / 1000;
                if (time < start || age > 13) continue;
                // 释放点的朝向来自这一次实测。翼浪、尾浪没有逐列位置，只提示施法。
                if (spell !== '1298570' || !origin || yaw === null) {
                    if (age < .9) prompt = '腐蚀浪潮 · ' + (age < 0 ? '读条中' : '已施放');
                    continue;
                }
                const distance = Math.max(0, age) * wave.speed;
                if (distance > 103) continue;
                if (!water[count]) water.push(crest(arena));
                drawWave(water[count++], origin.x + Math.sin(yaw)*distance, origin.z + Math.cos(yaw)*distance,
                    yaw, wave.width, age, t / 1000, (t - start) / 1000);
                prompt = '侧浪 · 轨迹示意';
            }
            for (const [t, id] of track.hits) {
                if (t <= time && time < t + 1000 && entries.has(id)) entries.get(id).hit = true;
            }
        }
        for (let i = count; i < water.length; i++) water[i].shape.visible = false;
        return prompt;
    }
    return draw;
}

function controls(canvas, camera, entries, handlers, signal) {
    const pointers = new Map(), target = new T.Vector3();
    const overview = $('scene-overview'), follow = $('scene-follow');
    let yaw, pitch, dist, following = false, drag, pinch, lastTime, span = 0;
    const center = new T.Vector3();
    let orientOnArrival = false;
    function setFollow(enabled, actor) {
        following = enabled;
        orientOnArrival = enabled && !actor;
        reset();
        if (enabled && actor?.group.visible) {
            const p = actor.group.position;
            yaw = Math.atan2(p.x, p.z);
        }
    }
    function reset() {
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
    const waves = [];
    for (const [start, end, spell] of handlers.track.waves) {
        const t = start ?? end;
        if (spell === '1298570' && (!waves.length || t - waves.at(-1).t > 1000)) waves.push({t});
    }
    jumps('scene-wave', waves.length ? waves : handlers.track.waves.map(([a,b]) => ({t:a ?? b})), false);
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
        dist = clamp(dist * ratio, 9, 212);
        handlers.redraw();
    }
    canvas.addEventListener('wheel', e => {
        e.preventDefault();
        zoom(Math.exp(clamp(e.deltaY * .0013, -.35, .35)));
    }, {passive:false, signal});
    const spread = () => {
        const [a,b] = pointers.values();
        return Math.max(1, Math.hypot(a.clientX-b.clientX, a.clientY-b.clientY));
    };
    canvas.addEventListener('pointerdown', e => {
        if (e.button !== 0) return;
        canvas.setPointerCapture(e.pointerId);
        pointers.set(e.pointerId, e);
        drag = pointers.size === 1 ? e : null;
        if (pointers.size === 2) pinch = spread();
    }, {signal});
    canvas.addEventListener('pointermove', e => {
        const prev = pointers.get(e.pointerId);
        if (!prev) return;
        pointers.set(e.pointerId, e);
        if (pointers.size > 1) {
            const next = spread();
            zoom(pinch / next);
            pinch = next;
        } else {
            if (drag && Math.hypot(e.clientX - drag.clientX, e.clientY - drag.clientY) < 4) return;
            drag = null;
            yaw -= (e.clientX - prev.clientX) * .008;
            pitch = clamp(pitch + (e.clientY - prev.clientY) * .006, .13, 1.54);
            handlers.redraw();
        }
    }, {signal});
    canvas.addEventListener('pointerup', e => {
        if (drag && drag.pointerId === e.pointerId) {
            const id = handlers.pick(e.offsetX, e.offsetY);
            if (id) handlers.select(id);
        }
        pointers.delete(e.pointerId);
        drag = null;
    }, {signal});
    canvas.addEventListener('lostpointercapture', e => { pointers.delete(e.pointerId); drag = null; }, {signal});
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
        else target.copy(center);
        const fit = Math.max(80, (span+28) / Math.min(1.6,camera.aspect), (span+25)*.78);
        const radius = active ? Math.max(dist, selected.height * 1.65) :
            clamp(fit * (following ? 1 : dist/101), 12, 330);
        state.selected = active ? selected.actor.id : -1;
        state.dist = radius;
        camera.position.setFromSphericalCoords(radius, Math.PI/2 - pitch, yaw).add(target);
        camera.lookAt(target);
        return following && !active;
    };
}

function markers(context, camera, entries) {
    const v = new T.Vector3(), targets = [];
    function paint({w, h, dpr, selectedId, compareId, layers, effects}) {
        context.setTransform(dpr,0,0,dpr,0,0);
        context.clearRect(0,0,w,h);
        targets.length = 0;
        context.font = '600 12px system-ui, sans-serif';
        context.textAlign = 'center';
        for (const entry of entries.values()) {
            const {actor, group, height, dead, badge, hit, hp, stale} = entry;
            if (!group.visible) continue;
            v.copy(group.position).setY(dead ? .4 : height * .55).project(camera);
            if (v.z < -1 || v.z > 1 || Math.abs(v.x)>1.1 || Math.abs(v.y)>1.1) continue;
            const x = (1 + v.x) * w/2, y = (1 - v.y) * h/2;
            const chosen = actor.id === selectedId, compared = actor.id === compareId;
            const tank = actor.role === 'tank', boss = entry.npc === 257758;
            const color = dead ? '#ffc8c5' : hit ? '#ff6749' : (chosen || badge) ? '#ffdd77' :
                compared ? '#97ebff' : boss ? '#ff9281' : tank ? '#72dcff' : '#c3f9cf';
            targets.push({x,y,id:actor.id});
            if (chosen || compared || hit || badge || tank || (dead && effects)) {
                context.lineWidth = chosen || hit ? 2.6 : 1.6;
                context.strokeStyle = color;
                context.beginPath();
                context.arc(x,y,chosen || hit ? 12 : 8,0,Math.PI*2);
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
            const label = [chosen ? 'A' : compared ? 'B' : '',
                boss ? '乌拉特克' : layers.names && actor.family === 'Player' ? actor.name : '',
                badge && (chosen || compared || badge === '背大蛋') ? badge : '',hit ? '浪潮命中' : '',dead && effects ? '阵亡' : stale && chosen ? '上次位置' : '']
                .filter(Boolean).join(' ');
            if (!label && !bar) continue;
            v.copy(group.position).setY(dead ? 1.5 : badge ? 4.1 : height * 1.09).project(camera);
            const top = Math.max(boss && w < 500 ? 55 : 17, Math.min(y - (tank ? 24 : 12), (1 - v.y)*h/2 - 3));
            if (label) {
                const width = Math.min(168, context.measureText(label).width + 10);
                const left = clamp(x, width/2+2, w-width/2-2);
                context.fillStyle = 'rgba(8,18,28,.86)';
                context.beginPath();
                context.roundRect(left-width/2, top-15, width, 16, 4);
                context.fill();
                context.fillStyle = color;
                context.fillText(label, left, top-3, width-6);
            }
            if (bar && hp != null) {
                const width = boss ? 80 : (chosen || compared) ? 45 : 21;
                context.fillStyle = '#0f1923';
                context.fillRect(x-width/2-1, top+1, width+2, 5);
                context.fillStyle = color;
                context.fillRect(x-width/2,top+2,width*hp,3);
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

export async function createScene({actors, track, signal, progress, redraw, select, jump, onLost}) {
    const container = $('scene-viewport');
    const overlay = document.createElement('canvas');
    overlay.setAttribute('aria-label','本次战斗的三维回放，可从单位列表选择跟随目标');
    const renderer = new T.WebGLRenderer({antialias:true, alpha:false});
    const arena = new T.Scene(), camera = new T.PerspectiveCamera(54,1,.18,530);
    const entries = new Map(), raiderEntries = [], npcEntries = [];
    const D = {key:78, map:{}, spec:{}, npcids:{}};
    let bossId;
    for (const actor of actors.values()) {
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
        const updateCamera = controls(overlay, camera, entries, {redraw, select, jump, track, pick:hud.pick}, inputs.signal);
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
