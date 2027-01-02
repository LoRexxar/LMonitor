// 教学只取脱敏后的击杀轨迹。音频提供时钟，镜头、光环和技能与日志页共用同一绘制器。
import {createScene} from '../../dashboard/js/combat_replay_3d.js?v=tactics38';
import {mountDrills} from './log-practice.js?v=tactics30';

async function readTrack(response) {
  if (!response.ok) throw new Error('读取战斗轨迹失败');
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (bytes[0] === 31 && bytes[1] === 139) {
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).json();
  }
  return JSON.parse(new TextDecoder().decode(bytes));
}

// 允许来回跳转。在长时间没有坐标的两点之间不做直线穿墙插值。
export function sample(points, time) {
  const frame = [];
  for (const [id, seq] of points) {
    let lo=0, hi=seq.length;
    while (lo<hi) {
      const j=(lo+hi)>>1;
      if (seq[j][0]<=time) lo=j+1;
      else hi=j;
    }
    if (!lo && seq[0][0] > time+500) continue;
    const [t,x,y,hp,facing] = seq[Math.max(0,lo-1)];
    if (time-t>4000) continue;
    const next=seq[lo], gap=next && next[0]-t;
    const f=gap>0 && gap<3500 ? Math.max(0,(time-t)/gap) : 0;
    frame.push({id,t,x:f ? x+f*(next[1]-x) : x,y:f ? y+f*(next[2]-y) : y,
      dead:hp===0,hp,max:hp==null ? 0 : 1000,facing});
  }
  return frame;
}

export function mount(host, options) {
  const {boss,media,currentRole,initialMode,initialQuality,onFailure,togglePlayback} = options;
  const controller = new AbortController();
  const {signal}=controller;
  host.innerHTML = `<div id="scene-viewport" class="log-viewport"></div>
    <div class="log-camera" role="group" aria-label="战斗视角">
      <button id="scene-overview">全景</button><button id="scene-follow">跟随</button>
      <button id="scene-reset">复位</button>
      <select id="actor" aria-label="选择跟随队员"></select>
    </div>
    <div class="log-hint"></div><div class="log-subtitle"></div>`;
  const box=host.querySelector('#scene-viewport'), choice=host.querySelector('#actor');
  const caption=host.querySelector('.log-subtitle'), hint=host.querySelector('.log-hint');
  const layers={mechanics:true,health:false,names:false};
  const roles=['','tank','melee','ranged','healer'];
  let scene, drills, sandbox, points, actors, live=false, raf=0, mode=initialMode, selectedId=-1;
  let chapter = Math.max(0, Math.min((boss.rows?.length || 1) - 1, options.initialChapter || 0));
  let quality=initialQuality, last=0, slow=0;
  const selectedPlayers=new Set();
  const resize=new ResizeObserver(redraw);
  function refreshRole() {
    if (drills?.running) return;
    selectedPlayers.clear();
    const role=roles[currentRole()];
    choice.replaceChildren(new Option('选择队员','-1'));
    for (const actor of actors.values()) {
      if (actor.family!=='Player' || (role && actor.role!==role)) continue;
      if (role) selectedPlayers.add(actor.id);
      choice.append(new Option(actor.name,actor.id));
    }
    select(role ? selectedPlayers.values().next().value ?? -1 : -1);
  }
  function select(id) {
    selectedId=id;
    choice.value=String(id);
    redraw();
  }
  let style=options.initialStyle==='pixel'?'pixel':'real3d';
  let allowPixel;
  const pixelRequested=new Promise(resolve=>{allowPixel=resolve;});
  if(style==='pixel') allowPixel();
  function draw(now) {
    raf=0;
    if (!scene || !live || signal.aborted) return;
    const seconds=media.currentTime;
    const row=boss.rows.find(r=>seconds>=r.a && seconds<r.b) ?? boss.rows.at(-1);
    const time=Math.round(1000*(mode ? seconds : Math.min(row.e,row.s+seconds-row.a)));
    const w=box.clientWidth,h=box.clientHeight;
    if (!w || !h) return;
    try {
      const frame=drills.frame(time,scene.heading,sample(points,time));
      scene.paint({w,h,dpr:quality==='light' ? .8 : window.devicePixelRatio, time,
        selectedId, selectedPlayers, layers, effects:true, activeMechanics:[], failures:new Map(),
        ...frame,style,ready:true, map:{id:scene.floor}});
      const text=mode ? '' : row.lines[Number(seconds-row.a >= row.split)];
      if (caption.textContent!==text) caption.textContent=text;
      if (hint.textContent!==scene.caption) {
        hint.textContent=scene.caption;
        hint.classList.toggle('pending',style==='real3d' && !scene.modelsReady);
      }
      if (style==='real3d' && quality==='original' && last && !media.paused && now-last>62 && now-last<500) {
        if (++slow>=35) { quality='light'; options.onQuality(quality); }
      } else slow=Math.max(0,slow-1);
      last=now;
      if (!media.paused && !media.ended) redraw();
    } catch { onFailure('无法绘制本场轨迹'); }
  }
  function redraw() {
    if (!raf && live && !signal.aborted) raf=requestAnimationFrame(draw);
  }
  const ready=(async()=>{
    const data=await readTrack(options.trackResponse);
    signal.throwIfAborted();
    if (data.encounter!==boss.k || data.difficulty!==(options.difficulty==='mythic'?5:4) ||
        Math.abs(data.duration-boss.times[1]*1000)>100) throw new Error('轨迹与当前战斗不符');
    actors=new Map(data.actors.map(a=>[a.id,a]));
    points=new Map(Object.entries(data.points).map(([k,v])=>[+k,v]));
    refreshRole();
    data.track.assets=options.assetMap;
    options.onProgress('正在加载队员与场地…');
    scene=await createScene({actors,track:data.track,duration:data.duration,events:[],deaths:data.deaths,
      signal, pixelRequested, select:id=>{if(!drills?.practicing) select(id);}, redraw,
      togglePlayback:()=>{if(!drills?.practicing) togglePlayback();}, progress:options.onProgress,
      onLost:()=>onFailure('三维画面中断')});
    if (signal.aborted) { scene.dispose(); return; }
    drills=mountDrills(host,options,data,signal,id=>{
      selectedPlayers.clear();
      choice.replaceChildren(new Option(actors.get(id).name,id));
      select(id);
      host.querySelector('#scene-overview').click();
    },refreshRole,redraw);
    const cameraBar = host.querySelector('.log-camera');
    resize.observe(box);
    choice.addEventListener('change',()=>select(+choice.value),{signal});
    for (const name of ['seeked','pause','playing','loadedmetadata','timeupdate'])
      media.addEventListener(name,redraw,{signal});
    try {
      const { mountSandboxHost } = await import('./ptr/sandbox-host.js?v=12');
      if (!signal.aborted) {
        sandbox = mountSandboxHost(host, {
          boss,
          isMythic: options.difficulty === 'mythic',
          media,
          initialMode: mode,
          initialChapter: chapter,
          initialStyle: style,
          assetBase: options.assetBase,
          assetMap: options.assetMap,
          onStyle: next => {
            style = next === 'pixel' ? 'pixel' : 'real3d';
            if (style === 'pixel') allowPixel();
            options.onStyle(style);
            redraw();
          },
          onOpenPractice: () => drills.openPicker(),
          onResetLive: () => host.querySelector('#scene-reset')?.click(),
          togglePlayback: () => { if (!drills?.practicing) togglePlayback(); },
          isPracticing: () => Boolean(drills?.practicing || drills?.picking),
          setLegacyUiHidden: hide => {
            if (cameraBar) cameraBar.hidden = hide;
            if (caption) caption.hidden = hide;
            if (hint) hint.hidden = hide;
          },
        });
      }
    } catch { /* 非沙盘首领沿用原回放视图 */ }
  })();
  return {
    ready, refreshRole,
    get style(){return style;},
    setStyle(value){
      style=value==='pixel'?'pixel':'real3d';
      if(style==='pixel') allowPixel();
      last=slow=0;
      sandbox?.setStyle(style);
      options.onStyle(style);
      redraw();
    },
    get practicing(){return drills.practicing;},
    get picking(){return drills.picking;},
    get dead(){return drills.dead;},
    openPicker(){drills.openPicker(); sandbox?.refresh();},
    pick(index,id){drills.pick(index,id); sandbox?.refresh();},
    exitPractice(){drills.exitPractice(); sandbox?.refresh();},
    sync(next, idx) {mode=next; if (typeof idx === 'number') chapter=idx; sandbox?.sync(mode, chapter); redraw();},
    setQuality(value) {quality=value; slow=0; redraw();},
    navigate() {last=0; sandbox?.refresh(); redraw();},
    activate() {live=true; if(options.openPickerOnStart) drills.openPicker(); sandbox?.refresh(); redraw();},
    destroy() {
      live=false;
      sandbox?.destroy();
      sandbox=null;
      host.classList.remove('in-drill');
      controller.abort();
      resize.disconnect();
      cancelAnimationFrame(raf);
      scene?.dispose();
      box.remove();
    }
  };
}
