// 一场日志只有一个时钟。这里接收二维回放已经采样好的时刻，不另起播放循环。
import * as T from '../../portal/raid3d/three.module.min.js';
import {BOSS_CONFIGS, SANDBOX_BOSS_CONFIGS} from '../../portal/raid3d/models.js?v=live32';
import {attachReal3dSkin} from '../../portal/raid3d/wow3d-skin.js?v=live41';
import {
    createWowZoneDecalMaterial,
    createSoftUnitRingMaterial,
    createGroundVoidRayMaterial,
    createCrystalVeinMaterial,
    createWoWTargetRingMaterial,
    createBossSignatureVfx,
} from '../../portal/raid3d/ptr/visual-fx.js?v=10';
import {bindMechanics, venomEffects} from './combat_replay_venom.js?v=tactics32';

const $ = id => document.getElementById(id);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const melee = new Set([70,71,72,103,251,252,255,259,260,261,263,269,577]);
const kind = a => a.role === 'tank' ? 0 : a.role === 'healer' ? 3 : melee.has(a.spec_id) ? 1 : 2;

// 同一次引导可能有首领、尾部、左右两侧多个施法点。只有引导和直接受击有时间证据，
// 每列的宽度、间距和路径为示意，不用画面的相交替代日志中的失误判定。
function waveSources(track, place) {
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

function ulatek(arena, track, entries, place, {eggModel, crest, drawWave}) {
    const eggs = [[],[]], water = [];
    const sources = waveSources(track, place);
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

// 复用二维机制判定和当前筛选。统一采用 visual-fx.js 暴雪 Premultiplied Alpha 贴花与光环着色器，
// 确保日志 3D 讲解、录像、机制练习与后台战斗日志 3D 回放保持 100% 一致的视觉品质。
function eventEffects(arena, track, entries, vfxTime) {
    const pools = new Map();
    const casts = track.casts.filter(row => entries.get(row[4])?.boss);
    const fans = (track.specials || []).filter(e => e.style==='fan');
    const yAxis = new T.Vector3(0,1,0);
    const unitPlane = new T.PlaneGeometry(2,2).rotateX(-Math.PI/2);
    const linkPlane = new T.PlaneGeometry(1,1).rotateX(-Math.PI/2);
    function acquire(kind) {
        let pool = pools.get(kind);
        if (!pool) {
            pool = {objects:[], used:0};
            pools.set(kind, pool);
        }
        let obj = pool.objects[pool.used++];
        if (!obj) {
            let mat;
            if (kind === 'link') {
                mat = createGroundVoidRayMaterial(vfxTime);
                mat.uniforms.uWarn.value = 0.42;
            } else if (kind === 'rim') {
                mat = createSoftUnitRingMaterial(0x6cd5ff, vfxTime, {opacity: 0.90, innerR: 0.78, outerR: 0.94});
            } else {
                mat = createWowZoneDecalMaterial(vfxTime, 0x6cd5ff, kind === 'cone' ? 1.0 : 0.0);
            }
            obj = new T.Mesh(kind === 'link' ? linkPlane : unitPlane, mat);
            obj.renderOrder = kind === 'rim' ? 6 : 4;
            pool.objects.push(obj);
            arena.add(obj);
        }
        obj.visible = true;
        return obj;
    }
    function point(id) {
        const entry = entries.get(id);
        return entry?.group.visible && !entry.stale ? entry.group.position : null;
    }
    return ({activeMechanics, ready, layers, effects, time}) => {
        for (const pool of pools.values()) pool.used = 0;
        const names = new Set();
        if (ready && effects) for (const [a,b,spell,,who] of casts) {
            if (time < a || time >= b || !point(who)) continue;
            const title = track.spells?.[spell] || '施法中';
            entries.get(who).badge = title;
            if (track.spells?.[spell]) names.add(title);
        }
        if (ready && layers.mechanics) for (const e of activeMechanics) {
            // 通用命中标记会延续两秒，不能在下一刀读条时再画一次上一刀的扇形。
            // 失误、受击者姓名和右侧检查结果仍使用原始记录。
            if (e.shape==='cone' && (e.rule_id==='ravage_frontal' || e.rule_id==='cleave_frontal') &&
                fans.some(f=>f.source===e.source_id && Math.abs(f.cast-e.t)<160)) continue;
            if (e.rule_id==='corrosive_wave_avoid' && track.hits?.some(([t,id])=>id===e.target_id && Math.abs(t-e.t)<100)) continue;
            const from = point(e.source_id), to = point(e.target_id);
            const center = e.target_id ? to : from;
            const color = e.color || '#6cd5ff';
            if (e.shape === 'line' && from && to) {
                const link = acquire('link');
                const dist = from.distanceTo(to);
                link.position.copy(from).lerp(to,.5).setY(.20);
                link.scale.set(1.15, 1, dist);
                link.rotation.set(0, Math.atan2(to.x-from.x,to.z-from.z), 0);
                link.material.uniforms.uColor.value.set(color);
                link.material.uniforms.uLen.value = Math.max(4, dist);
            } else if (e.shape === 'ring') {
                for (const id of new Set([e.target_id, ...e.targets])) {
                    const pos = point(id);
                    if (pos) {
                        const obj = acquire('rim');
                        obj.position.copy(pos).setY(.22);
                        obj.scale.setScalar(1.9);
                        obj.material.color.set(color);
                        obj.material.opacity = 0.92;
                    }
                }
            } else if (e.shape === 'pulse' && center) {
                const phase = (time-e.t)/Math.max(1,e.end_t-e.t);
                const obj = acquire('rim');
                obj.position.copy(center).setY(.22);
                obj.scale.setScalar(1.3+phase*2.2);
                obj.material.color.set(color);
                obj.material.opacity = 0.9 - 0.6 * phase;
            } else if (e.shape === 'circle' || e.shape === 'cone') {
                const cone = e.shape === 'cone', pos = cone ? from : center;
                const radius = cone ? e.cone_range_yards : e.radius_yards;
                const angle = cone ? e.cone_angle_deg : 360;
                if (!pos || !(radius>0 && angle>0)) continue;
                let yaw = 0;
                if (cone) {
                    const facing = entries.get(e.source_id).facing;
                    if (facing != null) yaw = facing+Math.PI;
                    else if (to && !from.equals(to)) yaw = Math.atan2(to.x-from.x,to.z-from.z);
                    else continue;
                }
                const obj = acquire(cone ? 'cone' : 'circle');
                obj.position.copy(pos).setY(.18);
                obj.scale.setScalar(radius);
                obj.quaternion.setFromAxisAngle(yAxis, cone ? yaw - Math.PI : yaw);
                obj.material.uniforms.tint.value.set(color);
                obj.material.uniforms.type.value = cone ? 1.0 : 0.0;
                obj.material.uniforms.halfArc.value = (angle * Math.PI) / 360;
                obj.material.uniforms.alpha.value = 0.88;
                obj.material.uniforms.prog.value = 0.0;
            }
        }
        for (const pool of pools.values()) {
            for (let i=pool.used;i<pool.objects.length;i++) pool.objects[i].visible = false;
        }
        return [...names].join(' / ');
    };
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
        orientOnArrival = enabled && (!actor || (roomBoss && !actor.npc));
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
        if (!button) return; // 教学页由章节时间轴定位。
        button.disabled = !rows.length;
        button.addEventListener('click', () => {
            const event = rows.find(item => item.t > lastTime + 50) || rows[0];
            if (!event) return;
            setFollow(withActor);
            handlers.jump(event.t, event.id);
        }, {signal});
    }
    function grouped(times, gap) {
        const rows = [];
        for (const t of times) if (!rows.length || t-rows.at(-1).t>gap) rows.push({t});
        return rows;
    }
    const {track, events, deaths, duration} = handlers;
    const roomBoss=[...entries.values()].find(e=>e.sculpted && e.boss);
    bindMechanics($('scene-specials'), track.scene.key && track.specials || [], t => {
        setFollow(false);
        handlers.jump(t);
    }, signal);
    if (track.scene.key === 78) {
        jumps('scene-egg', track.eggs.filter(([, , id]) => entries.has(id)).map(([t, , id]) => ({t,id})), true);
        jumps('scene-ground',grouped(track.ground.filter(e=>e.end-e.start>400)
            .map(e=>e.start+Math.min(1300,Math.floor((e.end-e.start)/2))), 3500),false);
        jumps('scene-wave',grouped(track.waves.map(([,t]) => Math.min(t+1600,duration)),1000),false);
    } else {
        jumps('scene-cast',grouped(track.casts.filter(row => entries.get(row[4])?.boss).map(row=>row[0]), 80),false);
        jumps('scene-mechanic',grouped(events.map(e=>e.t), 180),false);
        jumps('scene-death',deaths.filter(d=>entries.has(d.actor)).map(d=>({t:Math.max(0,d.t-2000),id:d.actor})),true);
    }
    overview.addEventListener('click', () => { following = false; reset(); handlers.redraw(); }, {signal});
    follow.addEventListener('click', () => {
        const current = entries.get(Number($('actor').value));
        const tanks = [...entries.values()].filter(
            entry => entry.actor.role === 'tank' && entry.group.visible && !entry.dead
        );
        if (roomBoss?.group.visible) {
            const origin=roomBoss.group.position;
            tanks.sort((a,b)=>a.group.position.distanceToSquared(origin)-b.group.position.distanceToSquared(origin));
        }
        const focus = current?.group.visible ? current : tanks[0] || [...entries.values()].find(entry => entry.group.visible);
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
        manual.x -= step*(c*dx+s*dz);
        manual.z += step*(s*dx-c*dz);
        if (track.scene.key) {
            manual.x = clamp(manual.x,-160,160);
            manual.z = clamp(manual.z,-120,120);
        }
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
        let left = Infinity, right = -Infinity, near = -Infinity, far = Infinity;
        for (const entry of entries.values()) {
            if ((entry.npc && !entry.boss && !entry.sculpted) || (entry.dead && entry !== selected) || !entry.group.visible) continue;
            const {x,z} = entry.group.position;
            left = Math.min(left,x);
            right = Math.max(right,x);
            far = Math.min(far,z);
            near = Math.max(near,z);
        }
        const dt = state.time - lastTime;
        const ease = dt >= 0 && dt < 250 && !state.floorChanged ? 1 - Math.exp(-dt / 380) : 1;
        if (state.floorChanged) panned = false;
        if (left <= right) {
            const wide = Math.max(Math.abs(left), Math.abs(right)) > 65;
            const fitParty = roomBoss || !track.scene.key || wide || showDeath;
            const x = (left+right)/2, z = (near+far)/2;
            center.lerp(target.set(fitParty ? x : x*.46, 1, fitParty ? z : z*.45), ease);
            const size = Math.max(0, right-left, (near-far) * (showDeath ? 1.42 : 1.16));
            span += (size-span)*ease;
            state.inWings = wide;
            lastTime = state.time;
        }
        if (active && orientOnArrival) {
            yaw = selected.group.rotation.y + Math.PI/2;
            // 首次跟随从队员侧后方取景，将转火前方的首领放进画面。之后保留用户旋转。
            if (roomBoss?.group.visible && !selected.npc) {
                const p=selected.group.position, b=roomBoss.group.position;
                yaw=Math.atan2(p.x-b.x,p.z-b.z)+.56;
                dist=camera.aspect<1.9 ? 27 : 23;
            }
            orientOnArrival = false;
        }
        if (active) {
            const aimHeight=roomBoss && !selected.npc ? (canvas.clientWidth<500 ? 4.4 : 2.36) : selected.height*.46;
            target.copy(selected.group.position).setY(aimHeight);
        }
        else target.copy(panned ? manual : center);
        const fit = Math.max(80, (span+28) / Math.min(1.6,camera.aspect), span+17);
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

function markers(context, camera, entries, signal) {
    const v = new T.Vector3(), targets = [];
    const widths = new Map();
    // 浮窗可以调整大小。只在布局变化时读边界，避免每帧强制浏览器重新排版。
    const panels = [...document.querySelectorAll('.replay-stage .unit-legend, .replay-stage .damage-meter')];
    const reserved = [];
    const resize = new ResizeObserver(() => {
        const view = context.canvas.getBoundingClientRect();
        reserved.length = 0;
        for (const panel of panels) {
            const r = panel.getBoundingClientRect();
            if (r.top >= view.bottom || !r.width) continue;
            reserved.push({left:r.left-view.left-3,right:r.right-view.left+3,
                top:r.top-view.top-3,bottom:r.bottom-view.top+3});
        }
    });
    for (const el of [context.canvas,...panels]) resize.observe(el);
    signal.addEventListener('abort', () => resize.disconnect(), {once:true});
    function widthOf(text) {
        if (!widths.has(text)) widths.set(text,Math.ceil(context.measureText(text).width));
        return widths.get(text);
    }
    function paint({w, h, dpr, backdrop, selectedId, compareId, layers, effects, selectedPlayers, activeMechanics, failures}) {
        context.setTransform(dpr,0,0,dpr,0,0);
        context.clearRect(0,0,w,h);
        if (backdrop) {
            context.imageSmoothingEnabled=false;
            context.drawImage(backdrop,0,0,w,h);
        }
        targets.length = 0;
        context.font = '600 12px system-ui, sans-serif';
        context.textAlign = 'center';
        const labels = [], mistakes = new Map(), seenTypes=new Set();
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
            const tank = actor.role === 'tank', boss = entry.boss;
            const color = dead ? '#ffc8c5' : hit || mistake ? '#ff6749' :
                entry.mechanicColor ? '#'+entry.mechanicColor.toString(16).padStart(6,'0') : (chosen || badge) ? '#ffdd77' :
                compared ? '#97ebff' : boss ? '#ff9281' : entry.sculpted ? '#ffc070' : marked ? actor.color || '#fff' : tank ? '#72dcff' : '#c3f9cf';
            targets.push({x,y,id:actor.id});
            if (chosen || compared || hit || mistake || marked || (badge && !entry.sculpted) || tank || (dead && effects)) {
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
            const bar = boss || chosen || compared || (layers.health && (actor.family === 'Player' || entry.sculpted));
            const example=entry.sculpted && !boss && !dead && !seenTypes.has(entry.npcId) && w>=750;
            if(example) seenTypes.add(entry.npcId);
            const label = [chosen && compareId ? 'A' : compared ? 'B' : '',
                boss || example || (entry.npc && (chosen || compared)) ? entry.title : '',
                badge && (boss || !entry.npc || entry.innerEnemy) ? badge : '',
                hit ? '浪潮命中' : '', mistake, dead && effects ? '阵亡' : stale && chosen ? '上次位置' : '']
                .filter(Boolean).join(' ');
            if (!label && !bar && !named) continue;
            v.copy(group.position).setY(dead ? 1.5 : badge && !entry.sculpted ? 4.1 : height * 1.09).project(camera);
            const clearance=entry.sculpted && boss ? Math.max(18,4.8*h/camera.position.distanceTo(group.position)) :
                tank ? 24 : 12;
            const top = Math.max(boss && w < 500 ? 55 : 17, Math.min(y-clearance, (1 - v.y)*h/2 - 3));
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
            const sw = label ? Math.min(w-nw-8, widthOf(label)+10) : 0;
            const width = nw+sw;
            let left = clamp(x-width/2,3,w-width-3), bottom = top;
            let found = false;
            const offsets = [0, -width*.78, width*.78, -width*1.55, width*1.55];
            if (x>w/2) offsets.splice(1,2,width*.78,-width*.78);
            for (const d of steps) {
                // 先就近错开两行，再尝试屏幕边缘，避免多首领名牌横跨整个战场。
                if (d === -60) offsets.push(-w,w);
                bottom = top+d;
                if (bottom<limit || bottom>h-3) continue;
                for (const offset of offsets) {
                    left = clamp(x-width/2+offset,3,w-width-3);
                    if (reserved.some(r=>left<r.right && left+width>r.left && bottom>r.top && bottom-16<r.bottom)) continue;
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

// 没有对应房间时以当前楼层的实测区域为原点，采用暗石雕纹底板与抗锯齿五码战术网格。
function coordinateFloor(arena) {
    const floor = new T.Group();
    const mat = new T.ShaderMaterial({
        uniforms: {
            uStoneDark: {value: new T.Color(0x162230)},
            uStoneLight: {value: new T.Color(0x223347)},
            uGridMajor: {value: new T.Color(0x5280a0)},
            uGridMinor: {value: new T.Color(0x314a60)},
        },
        vertexShader: `
            varying vec3 vWorld;
            varying vec2 vLocal;
            void main() {
                vLocal = position.xz;
                vec4 wp = modelMatrix * vec4(position, 1.0);
                vWorld = wp.xyz;
                gl_Position = projectionMatrix * viewMatrix * wp;
            }
        `,
        fragmentShader: `
            uniform vec3 uStoneDark, uStoneLight, uGridMajor, uGridMinor;
            varying vec3 vWorld;
            varying vec2 vLocal;
            float hash21(vec2 p) {
                p = fract(p * vec2(123.34, 456.21));
                p += dot(p, p + 45.32);
                return fract(p.x * p.y);
            }
            float gridLine(vec2 coord, float stepSize, float width) {
                vec2 g = abs(fract(coord / stepSize - 0.5) - 0.5) / fwidth(coord / stepSize);
                return 1.0 - smoothstep(0.0, width, min(g.x, g.y));
            }
            void main() {
                vec2 cell = floor(vWorld.xz / 5.0);
                float tileTone = hash21(cell) * 0.65 + hash21(floor(vWorld.xz * 0.7)) * 0.35;
                vec3 col = mix(uStoneDark, uStoneLight, tileTone * 0.75);
                float minor = gridLine(vWorld.xz, 5.0, 1.25);
                float major = gridLine(vWorld.xz, 25.0, 1.6);
                float distFade = 1.0 - smoothstep(95.0, 260.0, length(vLocal));
                col = mix(col, uGridMinor, minor * 0.42 * distFade);
                col = mix(col, uGridMajor, major * 0.68 * distFade);
                col = mix(vec3(0.06, 0.10, 0.15), col, 0.35 + 0.65 * distFade);
                gl_FragColor = vec4(col, 1.0);
            }
        `,
    });
    const plane = new T.Mesh(new T.PlaneGeometry(1000,1000).rotateX(-Math.PI/2), mat);
    plane.position.y = -.08;
    floor.add(plane);
    arena.add(floor);
    return floor;
}

// 未收录模型的敌人使用统一切割晶簇着色器 + 魔兽目标朝向环，避免显示为塑料八面体或另一只首领。
function enemyMarker(group, boss, vfxTime) {
    const color = boss ? 0xed7660 : 0xf4b764;
    const shape = new T.Mesh(
        new T.OctahedronGeometry(0.95, 0),
        createCrystalVeinMaterial(color, vfxTime, {emissiveBoost: 1.05})
    );
    shape.scale.set(0.75, 1.35, 0.75);
    shape.position.y = 1.45;
    const targetRing = new T.Mesh(
        new T.PlaneGeometry(3.0, 3.0).rotateX(-Math.PI/2),
        createWoWTargetRingMaterial(color, vfxTime)
    );
    targetRing.position.y = 0.14;
    targetRing.renderOrder = 5;
    group.add(shape, targetRing);
    group.scale.setScalar(boss ? 2.5 : 1.15);
}

export async function createScene({actors, track, duration, deaths, events:mechanicEvents, signal, pixelRequested, progress, redraw, select, jump, togglePlayback, onLost}) {
    const container = $('scene-viewport');
    const overlay = document.createElement('canvas');
    overlay.setAttribute('aria-label','本次战斗的三维回放，点击空白处播放或暂停，点击单位选中目标');
    const renderer = new T.WebGLRenderer({antialias:true, alpha:false});
    const arena = new T.Scene(), camera = new T.PerspectiveCamera(54,1,.18,530);
    const entries = new Map(), raiderEntries = [], npcEntries = [];
    const {scene} = track;
    const cfg = BOSS_CONFIGS[scene.key];
    // 独立团本保留机制键，模型层仅使用已有的队员资源。
    const D = {key:cfg ? scene.key : 0, map:{}, spec:{}, npcids:{}};
    const bossIds = new Set();
    const custom = scene.key===3379 || scene.key===3513;
    const fallback = !cfg && !custom && coordinateFloor(arena);
    let centerX = scene.x, centerY = scene.y, lastMap;
    // 日志为北、西，三维场景为东、南。保留原始距离，不按每次交战重拉比例。
    const place = (v,x,y) => v.set(centerY-y,0,centerX-x);
    const clutches = new Set(track.ground?.filter(r=>r.kind==='clutch').map(r=>r.actor));
    for (const actor of actors.values()) {
        if (clutches.has(actor.id)) continue;
        const player = actor.family === 'Player';
        const npc = !player && Number(actor.guid.split('-')[5]);
        const innerEnemy = scene.key===41 && npc===268204;
        const beacon = custom && npc===268181;
        const model = cfg?.byNpcId?.[npc];
        const boss = !player && (scene.primary.length ? scene.primary.includes(npc) : actor.is_boss);
        if (!player && !model && !boss && !beacon && !innerEnemy && !actor.is_boss_add && (cfg || actor.side !== 'enemy')) continue;
        const group = new T.Group();
        group.visible = false;
        const height = player ? 2.3 : (cfg?.models[model]?.h || (boss ? 6 : 3));
        if (player) {
            raiderEntries.push({playerId:actor.id, group});
            D.spec[actor.id] = actor.spec_id;
        } else {
            if (boss) bossIds.add(actor.id);
            if (model) {
                D.npcids[actor.id] = npc;
                npcEntries.push({actorId:actor.id, slotIdx:actor.id, group});
            } else {
                arena.add(group);
            }
        }
        const title = boss && scene.primary.length === 1 ? track.name : beacon ? '引导信标' : actor.name;
        entries.set(actor.id, {actor, group, height, npc:!player, npcId:npc, boss, title, innerEnemy, marker:!player && !model});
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
    let skin, ground, customBossSig;
    function dispose() {
        inputs.abort();
        customBossSig?.dispose();
        ground?.dispose();
        skin?.dispose();
        arena.traverse(obj => {
            if (obj.isInstancedMesh) obj.dispose();
            obj.geometry?.dispose();
            obj.material?.dispose();
        });
        renderer.dispose();
        renderer.forceContextLoss();
        renderer.domElement.remove();
        overlay.remove();
    }
    try {
        // 场地与队员并行加载，其余团本不请求这两个场景的模块。
        const actorsReady=attachReal3dSkin(engine, {raiderEntries, npcEntries, voxelArena:[], ghostLines:[]},
            {assetMap:track.assets, logRoster:custom, events, signal, onProgress:progress, onAsyncReady:redraw});
        let failed=false;
        const models=actorsReady.then(value=>{
            if (inputs.signal.aborted) { value.dispose(); return; }
            skin=value;
            if (ground) {
                ground.applySky();
                redraw();
            }
        });
        const [room]=await Promise.all([
            custom ? import('../../portal/raid3d/raid-grounds.js?v=tactics33') : null,
            custom && pixelRequested ? Promise.race([models,pixelRequested]) : models
        ]);
        signal.throwIfAborted();
        if (room) {
            ground=room.buildGround(arena,track,inputs.signal,redraw);
            for (const entry of entries.values()) if (ground.heights[entry.npcId]) {
                entry.height=ground.heights[entry.npcId];
                entry.sculpted=true;
            }
            if (!skin) models.catch(error=>{
                if (!inputs.signal.aborted) {
                    failed=true;
                    console.warn('队员模型未就绪，保留像素画面',error);
                    redraw();
                }
            });
        }
        const vfxTime = {value: 0};
        const customCfg = SANDBOX_BOSS_CONFIGS[scene.key];
        customBossSig = custom && customCfg ? createBossSignatureVfx(scene.key, customCfg, vfxTime, null) : null;
        if (customBossSig) arena.add(customBossSig.root);
        let prevPaintAt = performance.now();
        const special = scene.key === 78
            ? ulatek(arena, track, entries, place, await import('../../portal/raid3d/ultrax.js?v=log1')) : null;
        signal.throwIfAborted();
        const effects = eventEffects(arena, track, entries, vfxTime);
        const venom = track.scene.key && track.specials?.length ? venomEffects(arena, entries, track.specials, ground?.effect) : null;
        const hud = markers(overlay.getContext('2d'), camera, entries, inputs.signal);
        const updateCamera = controls(overlay, camera, entries, {redraw, select, jump, togglePlayback,
            track, duration, events:mechanicEvents, deaths, pick:hud.pick}, inputs.signal);
        renderer.domElement.addEventListener('webglcontextlost', onLost, {signal:inputs.signal});
        container.append(renderer.domElement, overlay);
        return {
            dispose, bossIds, floor:scene.floor, caption:'',
            get modelsReady() { return !!skin; },
            get heading() { return Math.atan2(camera.matrixWorld.elements[8],camera.matrixWorld.elements[10]); },
            paint(frame) {
                const {w,h,time,selectedId,layers,points,ready,map} = frame;
                G.floorChanged = lastMap !== map.id;
                if (fallback && !scene.key && G.floorChanged) {
                    centerX = (map.x0+map.x1)/2;
                    centerY = (map.y0+map.y1)/2;
                }
                lastMap = map.id;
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
                    entry.mechanicColor = null;
                    entry.hit = false;
                }
                let count = 0;
                for (const p of points) {
                    const entry = entries.get(p.id);
                    if (!entry || !ready) continue;
                    const {group} = entry;
                    place(group.position, p.x, p.y);
                    if (p.height) group.position.y = p.height;
                    if (cfg && (Math.abs(group.position.x)>160 || Math.abs(group.position.z)>120)) continue;
                    entry.dead = p.dead;
                    entry.stale = Math.abs(time-p.t) > 4000;
                    entry.hp = p.max > 0 ? clamp(p.hp / p.max,0,1) : null;
                    group.visible = !entry.stale || p.dead;
                    if (group.visible && entry.marker && !group.children.length)
                        entry.pose = entry.sculpted ? ground.mount(group,entry.npcId,p.id) : enemyMarker(group,entry.boss,vfxTime);
                    if (group.visible) entry.pose?.(time,entry.dead);
                    entry.facing = p.facing;
                    group.rotation.y = p.facing == null ? Math.atan2(-group.position.x,-group.position.z) : p.facing+Math.PI;
                    group.rotation.x = entry.npc && p.dead ? -Math.PI/2 : 0;
                    group.rotation.z = !entry.npc && p.dead ? Math.PI/2 : 0;
                    if (group.visible && !entry.npc) count++;
                }
                G.time = time;
                vfxTime.value = time * 0.001;
                const nowMs = performance.now();
                const paintDt = clamp((nowMs - prevPaintAt) * 0.001, 0.001, 0.08);
                prevPaintAt = nowMs;
                const roomBoss = custom ? [...entries.values()].find(e => e.sculpted && e.boss) : null;
                G.bossPos = roomBoss?.group.visible && !roomBoss.dead ? roomBoss.group.position : null;
                if (customBossSig) {
                    const bCasting = Boolean(roomBoss?.badge);
                    customBossSig.update(
                        paintDt, vfxTime.value,
                        roomBoss?.group.visible ? roomBoss.group.position : null,
                        roomBoss?.group.rotation.y || 0,
                        bCasting, false, Boolean(!roomBoss?.group.visible || roomBoss.dead)
                    );
                }
                const missing = updateCamera(G, entries.get(selectedId));
                if (fallback) fallback.position.set(Math.round(camera.position.x/5)*5,0,Math.round(camera.position.z/5)*5);
                const pixel=ground && (frame.style==='pixel' || !skin);
                ground?.update(time,camera,frame.practiceCues,pixel);
                const casting = effects(frame);
                const details = venom?.(frame);
                const note = special?.(time, ready && layers.mechanics);
                let carried = 0;
                if (special) for (const entry of entries.values()) if (entry.badge==='背蛋' || entry.badge==='背大蛋') carried++;
                if (pixel) camera.updateMatrixWorld();
                else engine.render();
                hud.paint({...frame,dpr,backdrop:pixel && ground.paint(camera,entries,frame)});
                const death = entries.get(selectedId)?.dead && layers.names ? actors.get(selectedId)?.name : '';
                const uniqueCasts = casting.split(' / ').filter(name => !details?.split(' · ').includes(name));
                this.caption = !skin && frame.style!=='pixel' ?
                    (failed?'队员模型加载失败，保留像素画面':'正在加载实景模型，暂用像素画面') : !ready ? '正在读取当前时段…' :
                    [track.name, ground ? '场地示意（每格 5 码）' : fallback && '坐标示意（每格 5 码）', count+' 名玩家',
                        entries.get(selectedId)?.dead ? (death || '选中单位')+'已阵亡' : '',
                        carried ? '背蛋 '+carried+' 人' : '', missing ? '跟随目标缺少坐标' : '',
                        note, details, uniqueCasts.join(' / ')].filter(Boolean).join(' · ');
            }
        };
    } catch (err) {
        dispose();
        throw err;
    }
}
