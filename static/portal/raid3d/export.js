import {mount} from './player.js?v=live26';
import {
  Output, Mp4OutputFormat, BufferTarget, CanvasSource, EncodedAudioPacketSource,
  Input, BlobSource, MP4, EncodedPacketSink, canEncodeVideo,
} from './mediabunny-1.66.8.js';

// 以录像时间逐帧绘制，设备变慢只延长生成时间。沿用原始 AAC 包，避免采集麦克风和二次压缩。
const fps = 30, width = 1280, height = 720, bitrate = 5_000_000;
export async function exportMovie({boss, difficulty, mode, audioUrl, assetBase, assetMap, signal, report}) {
  if (!window.VideoEncoder || !await canEncodeVideo('avc',{width,height,bitrate})) {
    throw Error('当前浏览器不支持本机 H.264 编码，请使用桌面版 Chrome 或 Edge。');
  }
  signal.throwIfAborted();
  report('正在读取原始音轨和战斗轨迹…');
  const [tracks, audioResponse] = await Promise.all([
    fetch(boss.live.data,{signal,credentials:'omit'}),
    fetch(audioUrl,{signal,credentials:'omit'}),
  ]);
  if (!audioResponse.ok) throw Error('音轨读取失败，请重试。');
  const input = new Input({formats:[MP4],source:new BlobSource(await audioResponse.blob())});
  let player, output, failure;
  try {
    const track = await input.getPrimaryAudioTrack();
    const decoderConfig = await track?.getDecoderConfig();
    if (!decoderConfig?.codec.startsWith('mp4a')) throw Error('录像缺少可用的 AAC 音轨。');
    const duration = await track.computeDuration();
    if (!(duration > 0) || Math.abs(duration - boss.times[mode]) > 1)
      throw Error('录像和音轨时长不匹配。');
    signal.throwIfAborted();
    const media = {paused:false,seeking:false,currentTime:0,readyState:4};
    player = mount(document.createElement('div'), {
      boss, difficulty, initialMode:mode, exporting:true, media,
      assetBase, assetMap, trackResponse:tracks, onProgress:report,
      onFailure(reason) { failure = Error(reason); },
    });
    const cancel = () => player.destroy();
    signal.addEventListener('abort',cancel,{once:true});
    try { await player.ready; }
    finally { signal.removeEventListener('abort',cancel); }
    signal.throwIfAborted();
    if (failure) throw failure;
    const canvas = Object.assign(document.createElement('canvas'),{width,height});
    const context = canvas.getContext('2d',{alpha:false});
    const frames = new CanvasSource(canvas,{codec:'avc',bitrate,keyFrameInterval:2});
    const audio = new EncodedAudioPacketSource('aac');
    const target = new BufferTarget();
    output = new Output({format:new Mp4OutputFormat({fastStart:'in-memory'}),target});
    output.addVideoTrack(frames,{frameRate:fps});
    output.addAudioTrack(audio);
    await output.start();
    const packets = new EncodedPacketSink(track).packets();
    let packet = await packets.next(), last = 0;
    const count = Math.ceil(duration*fps);
    for (let i=0; i<count; i++) {
      signal.throwIfAborted();
      if (failure) throw failure;
      const t = i/fps;
      player.renderFrame(t,context);
      await frames.add(t,1/fps);
      while (!packet.done && packet.value.timestamp < (i+1)/fps) {
        if (packet.value.timestamp >= 0) await audio.add(packet.value,{decoderConfig});
        packet = await packets.next();
      }
      if (performance.now()-last > 180) {
        report('正在生成实景 3D · '+ Math.floor(100*i/count)+'%',i/count);
        last = performance.now();
        await new Promise(resolve=>setTimeout(resolve,0));
      }
    }
    audio.close();
    frames.close();
    report('正在封装 MP4…',1);
    await output.finalize();
    return new Blob([target.buffer],{type:'video/mp4'});
  } finally {
    input.dispose();
    if (output?.state === 'started') await output.cancel();
    player?.destroy();
  }
}
