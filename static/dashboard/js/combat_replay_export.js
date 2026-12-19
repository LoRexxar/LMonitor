/* 在独立画布上录制回放片段，视频只保存在当前浏览器。 */
window.createReplayExport = function (adapter) {
    const $ = id => document.getElementById(id);
    const dialog = $('export-dialog'), range = $('export-range'), speed = $('export-speed');
    const camera = $('export-camera'), quality = $('export-quality');
    const start = $('export-start'), end = $('export-end'), startButton = $('export-start-btn');
    const cancelButton = $('export-cancel-btn'), download = $('export-download');
    const progress = $('export-progress'), status = $('export-status'), summary = $('export-summary');
    const controls = [range,speed,camera,quality,start,end];
    const {data} = adapter;
    const frameEncoding = typeof VideoEncoder !== 'undefined' && typeof VideoFrame !== 'undefined';
    const profiles = {
        compact:{w:960,h:540,hud:38,fps:20,bps:450000},
        hd:{w:1280,h:720,hud:44,fps:24,bps:900000}
    };
    const candidates = [
        ['video/mp4','mp4','MP4'],
        ['video/webm;codecs=vp9','webm','WebM'], ['video/webm;codecs=vp8','webm','WebM'],
        ['video/webm','webm','WebM']
    ];
    let state, job = null, objectUrl = '', lastVideo = null;
    function pickFormat() {
        if (typeof MediaRecorder === 'undefined' || typeof HTMLCanvasElement === 'undefined' ||
            typeof HTMLCanvasElement.prototype.captureStream !== 'function') return [];
        return candidates.filter(([mime]) => MediaRecorder.isTypeSupported(mime));
    }
    const formats = pickFormat();
    const clock = ms => {
        const seconds = Math.floor(ms/1000);
        return String(Math.floor(seconds/60)).padStart(2,'0')+':'+String(seconds%60).padStart(2,'0');
    };
    const timestamp = ms => clock(ms)+'.'+Math.floor(ms%1000/100);
    const exactTime = ms => clock(ms)+'.'+String(Math.floor(ms%1000)).padStart(3,'0');
    const secondsFormat = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:3});
    const seconds = ms => secondsFormat.format(ms/1000)+' 秒';
    function interval() {
        switch (range.value) {
        case 'loop': return [state.loop.start,state.loop.end];
        case 'full': return [0,data.duration];
        case 'custom': return [start.valueAsNumber*1000,end.valueAsNumber*1000].map(Math.round);
        default: {
            const half = range.value === 'around60' ? 30000 : 15000;
            return [Math.max(0,state.time-half),Math.min(data.duration,state.time+half)];
        }
        }
    }
    function updateSummary() {
        $('export-custom').hidden = range.value !== 'custom';
        const [from,to] = interval(), rate = Number(speed.value), duration = (to-from)/rate;
        const base = profiles[quality.value];
        const fps = Math.min(60, base.fps * Math.max(1,rate));
        const profile = {...base, fps, bps:Math.round(base.bps * fps / base.fps)};
        const invalid = (!frameEncoding && !formats.length) || !Number.isFinite(duration) ||
            from < 0 || to > data.duration || duration <= 0;
        const key = JSON.stringify([from,to,rate,quality.value,adapter.sceneKey(camera.value)]);
        const reuse = !invalid && lastVideo?.key === key;
        if (!frameEncoding && !formats.length) summary.textContent = '当前浏览器不支持回放视频录制。';
        else if (invalid) summary.textContent = '请输入有效区间，结束时间须晚于开始时间且位于本场战斗内。';
        else {
            const size = (Math.ceil(duration/1000 * profile.bps/8/1_000_000 * 10)/10).toFixed(1);
            summary.textContent = [exactTime(from)+' – '+exactTime(to),rate+'×',fps+' fps',
                '视频时长 '+seconds(duration)].join(' · ') + (reuse ? '' : ' · 约 '+size+' MB');
        }
        startButton.disabled = Boolean(job) || invalid;
        startButton.textContent = reuse ? '再次下载' : '开始导出';
        if (!job && objectUrl && !reuse) {
            clearResult();
            $('export-progress-wrap').hidden = true;
        }
        summary.classList.toggle('is-invalid',invalid);
        return {from,to,rate,duration,profile,key};
    }
    function clearResult() {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl = '';
        download.removeAttribute('href');
        $('export-result').hidden = true;
    }
    function say(text, percent = progress.value) {
        if (status.textContent !== text) status.textContent = text;
        progress.value = percent;
    }
    function setBusy(busy) {
        for (const control of controls) control.disabled = busy;
        $('export-close').setAttribute('aria-label',busy ? '取消并关闭' : '关闭导出');
        cancelButton.textContent = busy ? '取消导出' : '关闭';
        updateSummary();
    }

    function paintHud(ctx,t,{fightTitle,floorName},activeMechanics,{rate,from,to,profile},deaths) {
        const {w,h,hud} = profile;
        const ratio = w/1280, compact = w === 960;
        ctx.fillStyle = 'rgba(12,19,30,.94)';
        ctx.fillRect(0,0,w,hud);
        ctx.textBaseline = 'middle';
        ctx.fillStyle = '#f3f7ff';
        ctx.font = '600 '+(compact ? 15 : 18)+'px "Segoe UI",sans-serif';
        ctx.fillText([fightTitle,floorName].filter(Boolean).join(' · '),18*ratio,hud/2,385*ratio);
        ctx.font = (compact ? 13 : 15)+'px "Segoe UI",sans-serif';
        let left = 427*ratio;
        const titles = new Set();
        for (const event of activeMechanics) {
            if (titles.has(event.title)) continue;
            titles.add(event.title);
            const text = event.title, width = Math.min(ctx.measureText(text).width,(compact ? 142 : 158)*ratio);
            ctx.fillStyle = ({fail:'#fb7185',warn:'#fbbf24',pass:'#5eead4'})[event.status] || '#91b7eb';
            ctx.beginPath();ctx.arc(left,hud/2,4,0,Math.PI*2);ctx.fill();
            ctx.fillStyle = '#f3f7ff';ctx.fillText(text,left+10,hud/2,width);
            left += width+30*ratio;
            if (titles.size >= 3) break;
        }
        if (!titles.size) {
            const death = deaths.findLast(d => d.t <= t && d.t >= t-3000);
            if (death) {
                ctx.fillStyle = '#ff9ea6';
                ctx.fillText('× '+clock(death.t)+' '+death.name+' 阵亡',left,hud/2,525*ratio);
            }
        }
        ctx.textAlign = 'right';
        ctx.fillStyle = '#f3f7ff';
        ctx.font = (compact ? 14 : 16)+'px ui-monospace,monospace';
        ctx.fillText(timestamp(t)+' / '+clock(data.duration)+' · '+rate+'×',w-18*ratio,hud/2);
        ctx.fillStyle = '#c2cfe1';
        ctx.font = '13px "Segoe UI",sans-serif';
        ctx.fillText('wowdaily.cn',w-16,h-19);
        ctx.textAlign = 'left';
        ctx.fillStyle = '#304158';ctx.fillRect(0,h-4,w,4);
        ctx.fillStyle = '#8ab9ff';ctx.fillRect(0,h-4,w*(t-from)/(to-from),4);
        ctx.fillStyle = '#ff747b';
        for (const death of deaths) {
            if (death.t >= from) ctx.fillRect(Math.min(w-3,w*(death.t-from)/(to-from)),h-4,3,4);
        }
    }

    // 只保留当前分段和下一分段，完整地图数据走播放端相同的缓存。
    async function createRenderer(scene,clip,signal) {
        const {from,to,profile} = clip;
        const {w,h,hud} = profile;
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d',{alpha:false});
        const deaths = data.deaths.filter(d => from-3000 <= d.t && d.t <= to);
        let current, next;
        function fetchPart(n) {
            const part = {n};
            part.ready = scene.loadChunk(n).then(async chunk => {
                signal.throwIfAborted();
                const assets = scene.prepareTerrain(Math.max(from,n*data.chunk),chunk);
                if (assets.length) await waitForAssets(assets,signal);
                signal.throwIfAborted();
                part.chunk = chunk;
            });
            // 预取错误留到真正使用该段时报告。
            part.ready.catch(() => {});
            return part;
        }
        async function prepare(t) {
            const n = Math.floor(t/data.chunk);
            if (current?.n === n) return;
            current = next?.n === n ? next : fetchPart(n);
            await current.ready;
            next = (n+1)*data.chunk <= to ? fetchPart(n+1) : null;
        }
        function render(t,stamp) {
            ctx.save();
            ctx.translate(0,hud);
            const result = scene.renderFrame(ctx,w,h-hud-4,t,current.chunk,stamp);
            ctx.restore();
            ctx.save();
            paintHud(ctx,t,{...state,floorName:result.floorName || state.floorName},
                result.activeMechanics,clip,deaths);
            ctx.restore();
        }
        say('正在准备回放、底图与专精图标…',0);
        await Promise.all([prepare(from),waitForAssets(scene.iconRequests,signal)]);
        signal.throwIfAborted();
        return {canvas,render,prepare, inPart:t => Math.floor(t/data.chunk) === current.n};
    }

    // 封装器会回填文件头和索引。用 Blob 分段替换，避免把整部视频复制进一个连续数组。
    function videoParts() {
        let parts = [], length = 0;
        const stream = new WritableStream({
            write({data,position}) {
                if (position < length) {
                    const saved = new Blob(parts);
                    parts = [saved.slice(0,position),new Blob([data]),saved.slice(position+data.length)];
                } else {
                    if (position > length) parts.push(new Uint8Array(position-length));
                    parts.push(new Blob([data]));
                }
                length = Math.max(length,position+data.length);
            }
        });
        return {stream,blob:type => new Blob(parts,{type})};
    }

    async function encodeFrames(renderer,clip,signal) {
        const {profile:{w,h,fps,bps},from,to,duration} = clip;
        const lib = await import(dialog.dataset.encoder).catch(() => null);
        if (!lib) return null;
        const count = Math.ceil(duration*fps/1000);
        for (const codec of ['avc','vp9','vp8']) {
            signal.throwIfAborted();
            const options = {bitrate:bps,latencyMode:'quality'};
            if (!await lib.canEncodeVideo(codec,{...options,width:w,height:h,frameRate:fps})) continue;
            const mp4 = codec === 'avc';
            const format = mp4 ? candidates[0] : candidates.at(-1);
            const file = videoParts();
            const output = new lib.Output({
                format: mp4 ? new lib.Mp4OutputFormat({fastStart:false}) : new lib.WebMOutputFormat(),
                target:new lib.StreamTarget(file.stream,{chunked:true,chunkSize:2*1024*1024})
            });
            const source = new lib.CanvasSource(renderer.canvas,{codec,...options,keyFrameInterval:2});
            output.addVideoTrack(source);
            let index = 0;
            try {
                await output.start();
                await renderer.prepare(from);
                let lastYield = performance.now(), lastReport = -Infinity;
                for (; index<count; index++) {
                    signal.throwIfAborted();
                    // 以输出帧号驱动战斗时刻和镜头平滑。编码变慢时等待编码器，不跳过战斗内容。
                    const t = count === 1 ? from : from + (to-from)*index/(count-1);
                    if (!renderer.inPart(t)) await renderer.prepare(t);
                    const stamp = index/fps;
                    renderer.render(t,stamp*1000);
                    await source.add(stamp,Math.min(1/fps,duration/1000-stamp));
                    const now = performance.now();
                    if (now-lastReport >= 150) {
                        say('正在逐帧生成 '+format[2]+' · '+(index+1)+' / '+count+' 帧',99*(index+1)/count);
                        lastReport = now;
                    }
                    if (now-lastYield >= 32) {
                        if (window.scheduler?.yield) await window.scheduler.yield();
                        else await new Promise(resolve => setTimeout(resolve,0));
                        lastYield = performance.now();
                    }
                }
                signal.throwIfAborted();
                say('正在写入视频索引…',99);
                await output.finalize();
                const blob = file.blob(format[0]);
                if (blob.size) return {blob,format};
                throw Error('编码器未生成视频。');
            } catch (error) {
                await output.cancel().catch(() => {});
                // 仅在编码器未能启动时换格式。分段或中途编码失败不能悄悄重录或下载残片。
                if (index || signal.aborted || error.name === 'SecurityError') throw error;
            }
        }
        return null;
    }

    // 缺少 WebCodecs 的浏览器沿用实时录制，跨段等待数据时同步暂停视频时钟。
    function recordFormat(renderer, clip, format, signal) {
        const {from,to,rate,duration,profile:{fps,bps}} = clip;
        const frameStep = 1000/fps;
        const stream = renderer.canvas.captureStream(fps);
        return new Promise((resolve,reject) => {
            let recorder, timer, finished = false, reachedEnd = false;
            const parts = [];
            function finish(error, result) {
                if (finished) return;
                finished = true;
                clearTimeout(timer);
                signal.removeEventListener('abort',abort);
                if (recorder) {
                    recorder.onstop = recorder.onerror = recorder.ondataavailable = null;
                    if (recorder.state !== 'inactive') recorder.stop();
                }
                stream.getTracks().forEach(track => track.stop());
                if (error) reject(error);
                else resolve(result);
            }
            function abort() {
                finish(signal.reason);
            }
            try {
                recorder = new MediaRecorder(stream,{mimeType:format[0],videoBitsPerSecond:bps});
                recorder.start(1000);
            } catch (error) {
                finish(error);
                return;
            }
            recorder.ondataavailable = event => {
                if (event.data.size) parts.push(event.data);
            };
            recorder.onerror = () => finish(new DOMException('视频编码中断。','EncodingError'));
            recorder.onstop = () => {
                const blob = new Blob(parts,{type:format[0].split(';')[0]});
                if (!reachedEnd || !blob.size) finish(new DOMException('未能录制完整视频。','EncodingError'));
                else finish(null,{blob,format});
            };
            signal.addEventListener('abort',abort,{once:true});
            const track = stream.getVideoTracks()[0];
            let begun = performance.now(), due = 0;
            async function tick() {
                if (finished) return;
                try {
                    const elapsed = due ? Math.min(duration,performance.now()-begun) : 0;
                    const t = Math.min(to,from+elapsed*rate);
                    if (!renderer.inPart(t)) {
                        const before = performance.now();
                        recorder.pause();
                        await renderer.prepare(t);
                        if (finished) return;
                        recorder.resume();
                        begun += performance.now()-before;
                    }
                    renderer.render(t,elapsed);
                    track.requestFrame?.();
                    say('正在录制 '+format[2]+' · 还需约 '+Math.ceil((duration-elapsed)/1000)+' 秒',elapsed/duration*100);
                    reachedEnd = elapsed >= duration;
                    if (reachedEnd) {
                        timer = setTimeout(() => { if (recorder.state === 'recording') recorder.stop(); },frameStep);
                    } else {
                        due = Math.min(duration,Math.max(due+frameStep,elapsed));
                        timer = setTimeout(tick,Math.max(0,begun+due-performance.now()));
                    }
                } catch (error) { finish(error); }
            }
            tick();
        });
    }
    async function record(renderer,clip,signal) {
        if (frameEncoding) {
            const result = await encodeFrames(renderer,clip,signal);
            if (result) return result;
        }
        for (const format of formats) {
            signal.throwIfAborted();
            await renderer.prepare(clip.from);
            signal.throwIfAborted();
            try {
                return await recordFormat(renderer,clip,format,signal);
            } catch (error) {
                if (signal.aborted || !['NotSupportedError','EncodingError'].includes(error.name)) throw error;
            }
        }
        throw Error('浏览器未能生成视频，请尝试其他浏览器。');
    }

    function waitForAssets(requests,signal) {
        return new Promise(resolve => {
            const timer = setTimeout(done,3000);
            function done() {
                clearTimeout(timer);
                signal.removeEventListener('abort',done);
                resolve();
            }
            signal.addEventListener('abort',done,{once:true});
            Promise.all(requests).then(done);
        });
    }
    function save({blob,format},clip) {
        clearResult();
        const stem = state.fightTitle.replace(/[<>:"/\\|?*\x00-\x1f]/g,'_').trim().slice(0,72) || '战斗回放';
        const stamp = ms => (ms%1000 ? exactTime(ms) : clock(ms)).replace(':','m')+'s';
        objectUrl = URL.createObjectURL(blob);
        download.href = objectUrl;
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = stem+'_'+stamp(clip.from)+'-'+stamp(clip.to)+'_'+clip.rate+'x.'+format[1];
        $('export-size').textContent = blob.size >= 1048576 ? (blob.size/1048576).toFixed(1)+' MB' :
            Math.ceil(blob.size/1024)+' KB';
        $('export-result').hidden = false;
        say('已生成 '+format[2]+' 视频',100);
        link.click();
    }
    async function run() {
        const clip = updateSummary();
        if (startButton.disabled) return;
        $('export-progress-wrap').hidden = false;
        if (lastVideo?.key === clip.key) {
            save(lastVideo,clip);
            return;
        }
        adapter.stopPlayback();
        lastVideo = null;
        clearResult();
        const controller = new AbortController(), {signal} = controller;
        job = controller;
        setBusy(true);
        cancelButton.focus({preventScroll:true});
        try {
            const scene = adapter.createScene(signal,{cameraMode:camera.value});
            const renderer = await createRenderer(scene,clip,signal);
            const {blob,format} = await record(renderer,clip,signal);
            signal.throwIfAborted();
            lastVideo = {key:clip.key,blob,format};
            save(lastVideo,clip);
        } catch (error) {
            if (dialog.open) say(signal.aborted ? '已取消导出。' : '导出失败：'+error.message,0);
        } finally {
            controller.abort();
            job = null;
            setBusy(false);
            if (dialog.open && document.activeElement === cancelButton) startButton.focus({preventScroll:true});
        }
    }
    $('export-video').onclick = () => {
        state = adapter.getState();
        const loopOption = range.querySelector('[value="loop"]');
        loopOption.disabled = !state.loop;
        loopOption.textContent = state.loop ? '当前循环区间（'+timestamp(state.loop.start)+' – '+timestamp(state.loop.end)+'）' :
            '当前循环区间（未开启）';
        range.value = state.loop ? 'loop' : 'around30';
        speed.value = String(state.speed);
        camera.value = 'auto';
        quality.value = 'compact';
        start.max = end.max = data.duration/1000;
        const [from,to] = interval();
        start.value = Math.round(from)/1000; end.value = Math.round(to)/1000;
        $('export-progress-wrap').hidden = true;
        updateSummary();
        dialog.showModal();
    };
    range.onchange = updateSummary;
    speed.onchange = quality.onchange = start.oninput = end.oninput = updateSummary;
    startButton.onclick = run;
    cancelButton.onclick = () => job ? job.abort() : dialog.close();
    $('export-close').onclick = () => {
        job?.abort();
        dialog.close();
    };
    dialog.addEventListener('cancel',() => job?.abort());
    dialog.addEventListener('close',() => {
        job?.abort();
        clearResult();
    });
    window.addEventListener('pagehide',() => {
        job?.abort();
        if (dialog.open) dialog.close();
        lastVideo = null;
        clearResult();
    });
};
