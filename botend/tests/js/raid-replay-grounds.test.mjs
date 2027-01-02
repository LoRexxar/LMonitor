import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

// 在无浏览器的 Node 测试里直接使用项目的 Three 几何内核，不构造 WebGL 上下文。
const root=new URL('../../../static/portal/raid3d/',import.meta.url);
const read=file=>readFileSync(new URL(file,root),'utf8');
const src=text=>'data:text/javascript;base64,'+Buffer.from(text).toString('base64');
const core=src(read('three.core.min.js'));
const T=await import(core);
const moduleCode=file=>read(file).replace('./three.module.min.js',core);
const visualFx=src(read('ptr/visual-fx.js').replace('../three.module.min.js',core));
const {buildGround}=await import(src(moduleCode('raid-grounds.js')
    .replace(/\.\/raid-pixel\.js\?v=\w+/,src(moduleCode('raid-pixel.js')))
    .replace(/\.\/raid-figures\.js\?v=\w+/,src(moduleCode('raid-figures.js').replace(/\.\/ptr\/visual-fx\.js\?v=\w+/,visualFx)))));

for(const [key,npc,adds] of [[3379,252959,[253032,253180,257892]],[3513,267861,[268190,268192,268194,268201,268181]]]) {
    test(key+' 场地、首领动作、随从和练习目标共用坐标，拖动后能还原',()=>{
        const scene=new T.Scene(), camera=new T.PerspectiveCamera();
        scene.fog=new T.Fog(0);
        scene.background=new T.Color();
        const room=buildGround(scene,{scene:{key},casts:[[500,1900,1,3,7]],actions:[[3700,7,1]]});
        const [floor,wall]=scene.children;
        const outer=wall.geometry.attributes.position;
        const limit=key===3379 ? 80 : 96;
        for(let i=0;i<outer.count;i++)
            assert.ok(Math.hypot(outer.getX(i),outer.getZ(i))>limit,'高墙不得侵入本场走位');
        const body=new T.Group();
        body.position.set(14,0,-12);
        const pose=room.mount(body,npc,7);
        function sample(t) {
            pose(t,false);
            const box=new T.Box3().setFromObject(body);
            assert.ok(box.max.y>7 && box.max.y<11);
            assert.deepEqual(body.position.toArray(),[14,0,-12]);
            return box.max.toArray();
        }
        const casting=sample(1400);
        assert.notDeepEqual(sample(3720),casting);
        assert.deepEqual(sample(1400),casting);
        for(const id of adds) {
            const mob=new T.Group();
            room.mount(mob,id,8)?.(1000,false);
            const box=new T.Box3().setFromObject(mob);
            assert.ok(box.max.y>1 && box.max.y<5);
        }
        const cue={npc:adds[0],at:[-7,21],yaw:.3};
        room.update(2500,camera,[cue]);
        const unit=scene.children.at(-1);
        assert.deepEqual(unit.position.toArray(),[-7,0,21]);
        room.update(4000,camera);
        assert.equal(unit.visible,false);
        room.update(2500,camera,[cue]);
        assert.equal(scene.children.at(-1),unit);
        assert.equal(unit.visible,true);
        let freed=false;
        floor.material.uniforms.noiseMap.value.addEventListener('dispose',()=>{freed=true;});
        room.dispose();
        assert.ok(freed);
    });
}
