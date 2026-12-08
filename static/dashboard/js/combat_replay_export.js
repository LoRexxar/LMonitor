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
    const speeds = [0.5,1,2,4], maxDuration = 180000;
    const profiles = {
        compact:{w:960,h:540,hud:38,fps:20,bps:450000},
        hd:{w:1280,h:720,hud:44,fps:24,bps:900000}
    };
    const candidates = [
        ['video/mp4','mp4','MP4'],
        ['video/webm;codecs=vp9','webm','WebM'], ['video/webm;codecs=vp8','webm','WebM'],
        ['video/webm','webm','WebM']
    ];
    let state, job = null, objectUrl = '';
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
        const profile = profiles[quality.value];
        let hint = '';
        if (!formats.length) hint = '当前浏览器不支持回放视频录制。';
        else if (!Number.isFinite(duration) || from < 0 || to > data.duration || from >= to) {
            hint = '请输入有效区间，结束时间须晚于开始时间且位于本场战斗内。';
        } else {
            const megabytes = duration/1000*profile.bps/8/1_000_000;
            const size = (Math.ceil(megabytes*10)/10).toFixed(1);
            hint = [timestamp(from)+' – '+timestamp(to),rate+'×','预计录制 '+seconds(duration),formats[0][2],
                '预计体积 ≤ '+size+' MB'].join(' · ');
            if (duration > maxDuration) hint += '。视频最多 180 秒，请提高倍速或缩短导出区间。';
        }
        const invalid = !formats.length || !Number.isFinite(duration) || from < 0 || to > data.duration ||
            duration <= 0 || duration > maxDuration;
        startButton.disabled = Boolean(job) || invalid;
        summary.textContent = hint;
        summary.classList.toggle('is-invalid',invalid);
        return {from,to,rate,duration,profile};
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

    function stopTracks(stream) {
        stream.getTracks().forEach(track => track.stop());
    }
    function recordFormat(chunks, scene, clip, format, signal) {
        const {from,to,rate,duration,profile} = clip;
        const {w,h,hud,fps,bps} = profile, frameStep = 1000/fps;
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d',{alpha:false});
        const deaths = data.deaths.filter(d => from-3000 <= d.t && d.t <= to);
        function render(t) {
            ctx.save();
            ctx.translate(0,hud);
            const result = scene.renderFrame(ctx,w,h-hud-4,t,chunks.get(Math.floor(t/data.chunk)));
            ctx.restore();
            ctx.save();
            paintHud(ctx,t,{...state,floorName:result.floorName || state.floorName},
                result.activeMechanics,clip,deaths);
            ctx.restore();
        }
        render(from);
        const stream = canvas.captureStream(fps);
        return new Promise((resolve,reject) => {
            let recorder, timer, raf, lastFrame = 0, tail = null, finished = false;
            const parts = [];
            function finish(error, result) {
                if (finished) return;
                finished = true;
                clearInterval(timer);
                cancelAnimationFrame(raf);
                signal.removeEventListener('abort',abort);
                if (recorder) {
                    recorder.onstop = recorder.onerror = recorder.ondataavailable = null;
                    if (recorder.state !== 'inactive') recorder.stop();
                }
                stopTracks(stream);
                if (error) reject(error);
                else resolve(result);
            }
            function abort() {
                finish(signal.reason);
            }
            try {
                recorder = new MediaRecorder(stream,{mimeType:format[0],videoBitsPerSecond:bps});
                recorder.start();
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
                if (!blob.size) finish(new DOMException('编码器未生成视频。','EncodingError'));
                else finish(null,{blob,format});
            };
            signal.addEventListener('abort',abort,{once:true});
            const track = stream.getVideoTracks()[0];
            const begun = performance.now();
            function tick(now) {
                if (finished || recorder.state !== 'recording') return;
                if (tail !== null) {
                    if (now-tail >= frameStep) recorder.stop();
                    return;
                }
                const elapsed = now-begun;
                if (elapsed < duration && elapsed-lastFrame < frameStep-.5) return;
                lastFrame = elapsed;
                try {
                    render(Math.min(to,from+elapsed*rate));
                    track.requestFrame?.();
                } catch (error) {
                    finish(error);
                    return;
                }
                if (elapsed >= duration) tail = now;
                say('正在录制 '+format[2]+' · 还需约 '+Math.max(0,Math.ceil((duration-elapsed)/1000))+' 秒',
                    Math.min(100,elapsed/duration*100));
            }
            function onFrame(now) {
                tick(now);
                if (!finished) raf = requestAnimationFrame(onFrame);
            }
            try {
                render(from);
                track.requestFrame?.();
            } catch (error) {
                finish(error);
                return;
            }
            say('正在录制 '+format[2]+' · 还需约 '+Math.ceil(duration/1000)+' 秒',0);
            timer = setInterval(() => tick(performance.now()),frameStep);
            raf = requestAnimationFrame(onFrame);
        });
    }
    async function record(chunks,scene,clip,signal) {
        for (const [index,format] of formats.entries()) {
            signal.throwIfAborted();
            if (index) say('正在尝试 '+format[2]+' 编码…',0);
            try {
                return await recordFormat(chunks,scene,clip,format,signal);
            } catch (error) {
                if (signal.aborted || !['NotSupportedError','EncodingError'].includes(error.name)) throw error;
            }
        }
        throw Error('浏览器未能生成视频，请缩短片段或更换浏览器。');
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
    async function run() {
        const clip = updateSummary();
        if (startButton.disabled) return;
        adapter.stopPlayback();
        clearResult();
        const controller = new AbortController(), {signal} = controller;
        job = controller;
        setBusy(true);
        $('export-progress-wrap').hidden = false;
        cancelButton.focus({preventScroll:true});
        try {
            const scene = adapter.createScene(signal,{cameraMode:camera.value});
            const chunks = new Map(), assets = [...scene.iconRequests];
            const first = Math.floor(clip.from/data.chunk), last = Math.floor(clip.to/data.chunk);
            for (let n = first; n <= last; n++) {
                say('正在预加载回放分段（'+(n-first+1)+' / '+(last-first+1)+'）…',0);
                const chunk = await scene.loadChunk(n);
                signal.throwIfAborted();
                chunks.set(n,chunk);
                assets.push(...scene.prepareTerrain(Math.max(clip.from,n*data.chunk),chunk));
            }
            say('正在准备楼层底图与专精图标…');
            await waitForAssets(assets,signal);
            signal.throwIfAborted();
            const {blob,format} = await record(chunks,scene,clip,signal);
            signal.throwIfAborted();
            const stem = state.fightTitle.replace(/[<>:"/\\|?*\x00-\x1f]/g,'_').trim().slice(0,72) || '战斗回放';
            const stamp = ms => clock(ms).replace(':','m')+'s';
            objectUrl = URL.createObjectURL(blob);
            download.href = objectUrl;
            download.download = stem+'_'+stamp(clip.from)+'-'+stamp(clip.to)+'_'+clip.rate+'x.'+format[1];
            $('export-size').textContent = blob.size >= 1048576 ? (blob.size/1048576).toFixed(1)+' MB' :
                Math.ceil(blob.size/1024)+' KB';
            $('export-result').hidden = false;
            say('已生成 '+format[2]+' 视频',100);
            download.click();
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
        speed.value = speeds.includes(state.speed) ? state.speed : 0.5;
        camera.value = 'auto';
        quality.value = 'compact';
        start.max = end.max = data.duration/1000;
        const [from,to] = interval();
        start.value = Math.round(from)/1000; end.value = Math.round(to)/1000;
        $('export-progress-wrap').hidden = true;
        updateSummary();
        dialog.showModal();
    };
    range.onchange = () => {
        if (range.value === 'full' && data.duration/Number(speed.value) > 120000) {
            speed.value = speeds.find(rate => data.duration/rate <= 120000) || speeds.at(-1);
        }
        updateSummary();
    };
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
        clearResult();
    });
};
