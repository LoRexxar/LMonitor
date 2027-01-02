(() => {
  'use strict';
  const catalog = JSON.parse(document.getElementById('raid-guide-data').textContent);
  let raid3dAssetMap = {};
  try {
    const el = document.getElementById('raid3d-assets-data');
    if (el) raid3dAssetMap = JSON.parse(el.textContent || '{}') || {};
  } catch {}
  const root = document.querySelector('.raid-guide');
  const $ = (s) => root.querySelector(s),
    movie = $('video'),
    quality = $('#quality'),
    list = $('#list'),
    range = $('#seek');
  // 所有镜头、章节、练习共用原时间线。分速音轨已按目标时长混好，原生播放器用 1 倍速。
  let audioScale = 1;
  const audio = new Proxy($('#raidAudio'), {
    get(track, key) {
      const value = track[key];
      if (key === 'currentTime' || key === 'duration' || key === 'playbackRate') return value * audioScale;
      return typeof value === 'function' ? value.bind(track) : value;
    },
    set(track, key, value) {
      track[key] = key === 'currentTime' || key === 'playbackRate' ? value / audioScale : value;
      return true;
    },
  });
  for (const track of [movie, audio]) track.preservesPitch = true;
  const season = $('#season'), bossSelect = $('#bossName'),
    difficulty = $('#difficulty'),
    player = $('.player');
  const groups = catalog.filter((group) => group.bosses.length);
  let current,
    bosses = [];
  const roles = ['全部', '坦克', '近战', '远程', '治疗'];
  const fmt = (s) =>
    [Math.floor(s / 60), Math.floor(s % 60)].map((a) => String(a).padStart(2, '0')).join(':');
  let boss,
    mode = 0,
    role = 0,
    idx = 0,
    allowed = [],
    repeat = false,
    raf = 0,
    lastPaint = -1,
    ended = false;
  const row = () => boss.rows[idx],
    begin = (i) => (mode ? boss.rows[i].s : boss.rows[i].a);
  // PTR 字幕按厘秒取整，首帧可能残留上章文字。按原章起点定位到 30 fps 第二帧中点。
  const lessonStart = r => current.ptr && r.a > 0 ? r.a + 1.5 / 30 : r.a;
  const seekStart = i => mode ? begin(i) : lessonStart(boss.rows[i]);
  const cycleStart = () => boss.cycles ? boss.cycles[row().cycle] : idx;
  const cycleEnd = () => boss.cycles ? (boss.rows[boss.cycles[row().cycle + 1]]?.a ?? boss.times[0]) : row().b;
  const teachingSpan = r => r.b - r.a - r.h - (boss.cycles ? 0 : 1 / 30);
  const escapeText = (value) =>
    String(value).replace(
      /[&<>"]/g,
      (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch],
    );
  const setBtn = (el, state) => $(el).setAttribute('aria-pressed', state);
  // 普通播放与练习音轨独立加载，v 始终指向当前控制的媒体时钟。
  let v = movie;
  movie.controls = false;
  function releaseMedia(media) {
    if (!media.hasAttribute('src')) return;
    media.pause();
    media.removeAttribute('src');
    media.load();
  }
  // 目录按赛季、副本和首领合并。章节下标只属于原难度，不能跨场复用。
  const seasons = new Map();
  const defaultSeason = groups.find(g => g.ptr)?.season || groups[0].season;
  groups.forEach(group => {
    if (!seasons.has(group.season)) seasons.set(group.season, new Map());
    const raids = seasons.get(group.season);
    if (!raids.has(group.raid)) raids.set(group.raid, {name:group.name, entries:new Map()});
    const entries = raids.get(group.raid).entries;
    group.bosses.forEach((clip, index) => {
      if (!entries.has(clip.k)) entries.set(clip.k, []);
      entries.get(clip.k).push({group, clip, index});
    });
  });
  let entries = [];
  function selectSeason(name) {
    season.value = name;
    entries = [];
    bossSelect.replaceChildren();
    for (const raid of seasons.get(name).values()) {
      const section = document.createElement('optgroup');
      section.label = raid.name;
      for (const variants of raid.entries.values()) {
        variants.sort((a,b) => Number(a.group.difficulty==='mythic') - Number(b.group.difficulty==='mythic'));
        section.append(new Option(variants[0].clip.label, entries.length));
        entries.push(variants);
      }
      bossSelect.append(section);
    }
    const teaching = entries.some(items => items.some(v => v.clip.films.lesson));
    $('#scope').hidden = !teaching;
    $('.index-sheet').classList.toggle('full-only', !teaching);
  }
  function selectVariant(variant) {
    current = variant.group;
    bosses = current.bosses;
    const index = entries.findIndex(items => items.includes(variant));
    bossSelect.value = index;
    difficulty.replaceChildren(...entries[index].map(({group}) => new Option(group.level, group.difficulty)));
    difficulty.value = current.difficulty;
  }
  function link(clip, chapter) {
    const params = new URLSearchParams({ raid: current.raid, difficulty: current.difficulty });
    params.set('season', season.value);
    if (clip) {
      params.set('boss', clip.k);
      params.set('chapter', chapter);
      if (clip.cycles) params.set('cut', 'cycle');
    }
    return '#' + params.toString();
  }
  function roleChips() {
    $('.roles').hidden = !boss.films.lesson;
    $('.roles').innerHTML = roles
      .map((n, i) => '<button data-id="' + i + '" aria-pressed="' + (role === i) + '">' + n + '</button>')
      .join('');
    $('.counter').textContent =
      (boss.cycles ? boss.cycles.length + ' 阶段' : allowed.length + ' 段') + ' · ' +
      fmt(mode ? boss.times[1] : allowed.reduce((q, i) => q + boss.rows[i].b - boss.rows[i].a, 0));
    $('#lesson h2').textContent = mode ? '全程定位' : boss.cycles ? '阶段连讲' : '分段讲解';
    $('.roles').setAttribute('aria-label', boss.cycles ? '突出职责，保留完整阶段' : '筛选职责');
  }
  function contents() {
    // 连讲模式按职责突出分工，不再因某个技能没有个人提示而跳过转场。
    allowed = boss.rows.map((r, i) => i).filter(i =>
      (drill || !mode || boss.rows[i].s != null) && (boss.cycles || !role || boss.rows[i].acts[role - 1]));
    roleChips();
    const jump = $('#cycleJump');
    jump.hidden = !boss.cycles || !!(scene?.groups && role);
    $('#lesson h2').hidden = !jump.hidden;
    if (!jump.hidden) {
      jump.replaceChildren(...boss.cycles.map((i, n) =>
        new Option((n + 1) + '  ' + boss.rows[i].phase, i)));
    }
    if (scene?.groups && role) {
      const groups = scene.groups;
      if (groups[0]?.phase !== undefined) {
        $('#lesson h2').textContent = roles[role]+' · 阶段连练';
        const actor = groups.find(g=>g.route)?.route.actor;
        $('.counter').textContent = actor ? actor+' 号' : '选择队员';
        list.innerHTML = groups.map((g,n) =>
          '<button class="phase cycle" data-task="'+g.id+'"><b>'+String(n+1).padStart(2,'0')+'</b>'+
          escapeText(g.label)+'</button>'+
          (g.items.map(item=>'<button class="chapter" data-route-id="'+g.id+'" data-task="'+escapeText(item.id)+
            '"><time>'+fmt(item.at/1000)+'</time><span class="txt"><strong>'+escapeText(item.label)+(item.hits>1?' ×'+item.hits:'')+
            '</strong><small>'+escapeText(item.hint)+'</small></span></button>').join('') ||
            '<div class="phase">'+(g.route ? '跟随团队走位，避开地面危险' : '请选择其他队员')+'</div>')
        ).join('');
        lastPaint=-1;
        return;
      }
      $('#lesson h2').textContent = roles[role]+'分工';
      $('.counter').textContent = groups.length+' 种 · '+groups.reduce((n,g)=>n+g.items.length,0)+' 次';
      list.innerHTML = groups.map(group =>
        '<div class="phase">'+escapeText(group.label)+' · '+group.items.length+'</div>'+
        group.items.map(item => '<button class="chapter" data-task="'+escapeText(item.id)+'"><time>'+
          fmt(item.at/1000)+'</time><span class="txt"><strong>'+escapeText(group.label)+' · '+
          escapeText(item.name)+'</strong><small>'+item.actor+' 号 · '+escapeText(item.hint)+'</small></span></button>'
        ).join('')).join('') || '<div class="phase">本场没有该职责的分工记录</div>';
      list.scrollTop = 0;
      lastPaint = -1;
      return;
    }
    let prev = '',
      html = '';
    for (let i of allowed) {
      let r = boss.rows[i];
      if (r.phase && r.phase !== prev) {
        prev = r.phase;
        html += boss.cycles
          ? '<button class="phase cycle" data-i="' + i + '" data-cycle="' + r.cycle +
            '"><b>' + String(r.cycle + 1).padStart(2, '0') + '</b>' + escapeText(r.phase) + '</button>'
          : '<div class="phase">' + escapeText(r.phase) + '</div>';
      }
      const duty = (current.ptr || boss.cycles) && role && r.acts[role - 1];
      const label = current.ptr ? [r.role, duty || null].filter(Boolean).join(" · ") : duty || (r.original === undefined && boss.cycles
        ? r.lines[0] : r.role ? r.skill + ' · ' + r.role : '');
      html +=
        '<button class="chapter' + (duty ? ' has-duty' : '') + '" data-i="' +
        i +
        '"><time>' +
        (drill ? String(i+1).padStart(2,'0') : fmt(begin(i))) +
        '</time><span class="txt"><strong>' +
        escapeText(r.tip) +
        '</strong>' +
        (label ? '<small>' + escapeText(label) + '</small>' : '') +
        (!mode && r.skip ? '<small>已略去 ' + r.skip + ' 秒重复或输出段</small>' : '') +
        '</span><svg><use href="#playicon"/></svg></button>';
    }
    list.innerHTML = html;
    lastPaint = -1;
  }
  function desc(force = false) {
    if (drill) return;
    const r = row(),
      between = mode && (v.currentTime < r.s - 0.06 || v.currentTime >= r.e + 0.06);
    const key = idx + ' ' + between;
    if (!force && lastPaint === key) return;
    lastPaint = key;
    if (boss.cycles && !$('#cycleJump').hidden) {
      $('#cycleJump').selectedIndex = r.cycle;
      $('.counter').textContent = (r.cycle + 1) + ' / ' + boss.cycles.length;
    }
    for (const el of list.querySelectorAll('[data-cycle]'))
      el.setAttribute('aria-current', +el.dataset.cycle === r.cycle);
    for (let el of list.querySelectorAll('.chapter[data-i]')) {
      const active = +el.dataset.i === idx && !between;
      el.setAttribute('aria-current', active);
      if (active) {
        if (
          el.offsetTop + el.offsetHeight > list.scrollTop + list.clientHeight - 5 ||
          el.offsetTop < list.scrollTop ||
          (boss.cycles && idx === cycleStart())
        )
          list.scrollTop = el.offsetTop - 40;
      }
    }
    $('#context').textContent =
      (current.ptr ? r.role + ' · ' : '') + (between && boss.films.lesson ? '关联讲解 · ' : '') + [...new Set([r.phase, r.skill].filter(Boolean))].join(' / ');
    $('#say').textContent = r.say;
    const causalEl = $('#causal');
    if (causalEl) {
      const hasLogic = Array.isArray(r.logic) && r.logic.length === 3 && r.logic.every(Boolean);
      causalEl.hidden = !hasLogic;
      if (hasLogic) {
        const meta = [
          ['what', '① 机制是什么'],
          ['why', '② 为什么关键 · 后果'],
          ['how', '③ 如何应对'],
        ];
        causalEl.innerHTML = meta.map(([key, title], i) =>
          '<div class="causal-step" data-step="' + key + '"><strong>' + title + '</strong><p>' +
          escapeText(r.logic[i]) + '</p></div>'
        ).join('');
      } else {
        causalEl.replaceChildren();
      }
    }
    const active = !!(role && r.acts[role - 1] && !between && !mode);
    $('#action').hidden = !active;
    $('#action b').textContent = roles[role];
    $('#action span').textContent = active ? r.acts[role - 1] : '';
    $('#duties').replaceChildren();
    r.acts.forEach((text, i) => {
      if (!text) return;
      const line = document.createElement('p'),
        who = document.createElement('b');
      who.textContent = roles[i + 1];
      line.append(who, text);
      if (i + 1 === role) line.classList.add('selected');
      $('#duties').append(line);
    });
    $('#sync').hidden = !boss.films.lesson || !boss.films.full || r.s == null;
    $('#sync').textContent = mode ? '看讲解 ' + fmt(r.a) : '看全程 ' + fmt(r.s);
    const stops = boss.cycles || allowed;
    const position = boss.cycles ? cycleStart() : idx;
    $('#prev').disabled = savedRate !== null || !stops.some((i) => i < position || (!boss.cycles && between && begin(i) < v.currentTime - 0.01));
    $('#next').disabled = savedRate !== null || !stops.some((i) => i > position);
    const alternate = $('#alternate');
    alternate.hidden = !boss.hasCourse;
    if (boss.hasCourse) {
      const clip = boss.cycles ? (r.original ?? boss.rows.slice(idx).find(c => c.original !== undefined)?.original ?? boss.clipCount - 1) : idx;
      alternate.textContent = boss.cycles ? '按机制看特写' : '返回阶段连讲';
      const hash = new URLSearchParams({ season:season.value, raid: current.raid, difficulty: current.difficulty, boss: boss.k, chapter: clip });
      alternate.href = location.pathname + (boss.cycles ? '?clips=1' : '') + '#' + hash;
    }
    $('#loop').disabled = !!mode;
    setBtn('#loop', repeat && !mode);
  }
  function clock() {
    const t = v.currentTime,
      m = boss.times[mode];
    $('#now').textContent = fmt(t);
    range.value = t;
    range.setAttribute('aria-valuetext', fmt(t));
    range.style.setProperty('--done', Math.min(100, (t / m) * 100) + '%');
  }
  function showPlay() {
    $('#toggle use').setAttribute('href', '#playicon');
    $('#toggle').setAttribute('aria-label', '播放');
  }
  function play() {
    if (drill) return;
    if (scene?.engine.dead || scene?.engine.picking || (savedRate !== null && v.ended)) return;
    if (ended || v.ended) {
      ended = false;
      go(mode ? 0 : allowed[0], false);
      if (mode) v.currentTime = 0;
    }
    if (!source) return;
    if (source.error) return reloadVideo();
    const request = source;
    request.run = true;
    if (request.boot) return;
    if (v.preload !== 'auto') v.preload = 'auto';
    if (v.readyState < 3 || v.seeking) buffering();
    v.play().catch((e) => {
      if (source !== request || e.name === 'AbortError') return;
      if (e.name !== 'NotAllowedError') return mediaError();
      request.run = false;
      buffered();
      showPlay();
      $('.play').hidden = false;
    });
  }
  function markChapter() {
    const fragment = link(boss, mode ? 'full-' + idx : idx);
    if (location.hash !== fragment) history.replaceState({...history.state, role}, '', fragment);
  }
  function go(i, run = true) {
    if (drill) return drill.select?.(i);
    if (savedRate !== null || scene?.engine.picking) return;
    scene?.engine.navigate();
    idx = i;
    ended = false;
    markChapter();
    v.currentTime = seekStart(idx);
    syncScene();
    desc(true);
    clock();
    if (run) {
      play();
      if (matchMedia('(max-width: 760px)').matches && player.getBoundingClientRect().top < 0)
        player.scrollIntoView({ block: 'center' });
    }
  }
  function move(dir) {
    if (boss.cycles) {
      const next = boss.cycles[row().cycle + dir];
      if (next !== undefined) go(next);
      return;
    }
    const t = mode ? v.currentTime : begin(idx);
    let j =
      dir > 0 ? allowed.find((i) => begin(i) > t + 0.01) : allowed.findLast((i) => begin(i) < t - 0.01);
    if (mode && dir < 0 && v.currentTime >= row().s && v.currentTime < row().e)
      j = allowed.findLast((i) => i < idx);
    if (j !== undefined) go(j);
  }
  function syncFrame() {
    if (drill) return;
    if (scene?.engine.dead || v.readyState === 0 || v.seeking) return;
    const t = v.currentTime;
    if (!mode && !v.paused && repeat && t >= cycleEnd() - 0.003) {
      go(cycleStart(), false);
      return;
    }
    let now = mode
      ? Math.max(
          0,
          boss.rows.findLastIndex((r) => r.s != null && r.s <= t + 0.001),
        )
      : boss.rows.findIndex((r) => t < r.b - 0.0003);
    if (now < 0) now = boss.rows.length - 1;
    if (!mode && !allowed.includes(now)) {
      const j = allowed.find((i) => i > now);
      if (j !== undefined) {
        go(j, false);
        return;
      }
      if (!ended) {
        source.run = false;
        v.pause();
        go(allowed.at(-1), false);
        v.currentTime = row().b - 0.05;
        ended = true;
      }
      return;
    }
    if (idx !== now) {
      idx = now;
      syncScene();
    }
    desc();
    clock();
  }
  // 时间轴只更新十次每秒，画面交给浏览器原生解码，练习场景另有绘制循环。
  let lastClock = 0;
  function schedule(now = performance.now()) {
    cancelAnimationFrame(raf);
    if (!v.paused) {
      if (now - lastClock >= 100) {
        checkPlayback(now);
        syncFrame();
        lastClock = now;
      }
      raf = requestAnimationFrame(schedule);
    }
  }
  const host = $('#raidScene');
  let scene = null, source = null, savedRate = null, statusTimer;
  let sceneStyle = 'real3d';
  let preferVideo = false;
  const activeVariant = () => mode ? 'full' : !narration && boss?.films?.quiet ? 'quiet' : 'lesson';
  const hasReal3dFilm = (variant = activeVariant()) => Boolean(boss?.films3d?.[variant]);
  function sameMedia(media, url) {
    if (!url || !media?.src) return false;
    const target = new URL(url, location.href).href;
    if (media.src === target) return true;
    const relay = media.src.match(/\/media\/([a-f0-9]{64})\/$/);
    const direct = target.match(/-([a-f0-9]{64})\.(?:mp4|m4a)$/);
    return Boolean(relay && direct && relay[1] === direct[1]);
  }
  const hasLiveScene = (b = boss, g = current) => !!(b?.live || g?.ptr);
  const isPtrScene = (b = boss, g = current) => !!(g?.ptr && !b?.live);
  const failedVoices = new Set();
  function voiceUrl(m, rate) {
    const url = boss?.voices?.[Math.round(rate * 100)];
    return !m && narration && !failedVoices.has(url) ? url : null;
  }
  function liveAudioUrl(m = mode, rate = +$('#rate').value) {
    if (!boss?.live) return '';
    if (!m) return voiceUrl(m, rate) || (!narration && boss.live.quiet ? boss.live.quiet : boss.live.lesson);
    return quality.value === 'light' && boss.light?.audio || boss.live.full;
  }
  function selectAudio(m) {
    const rate = +$('#rate').value;
    audioScale = voiceUrl(m, rate) ? rate : 1;
    audio.preload = 'auto';
    audio.src = liveAudioUrl(m, rate);
    audio.playbackRate = rate;
  }
  // 手动选视频时以画面为时钟。分速配音真正起播才静音内嵌声道，卡顿时立刻交还。
  let filmVoice = null;
  function stopFilmVoice() {
    if (!filmVoice) return;
    filmVoice = null;
    movie.muted = audio.muted;
    releaseMedia(audio);
  }
  function syncFilmVoice() {
    if (scene || preparing || !source || source.boot) return;
    const rate = +$('#rate').value;
    const url = voiceUrl(mode, rate);
    if (filmVoice && filmVoice.url !== url) stopFilmVoice();
    if (!url || movie.paused || movie.seeking || movie.readyState < 3) return;
    if (!filmVoice) {
      filmVoice = {url};
      selectAudio(mode);
    }
    if (!audio.seeking && Math.abs(audio.currentTime - movie.currentTime) > .14 * rate)
      audio.currentTime = movie.currentTime;
    if (audio.paused && !audio.ended) {
      const active = filmVoice;
      audio.play().catch(error => {
        if (filmVoice !== active || error.name === 'AbortError') return;
        failedVoices.add(url);
        stopFilmVoice();
      });
    }
  }
  for (const event of ['pause', 'waiting', 'seeking', 'ended']) {
    movie.addEventListener(event, () => {
      if (filmVoice) audio.pause();
    });
  }
  for (const event of ['playing', 'timeupdate', 'ratechange']) movie.addEventListener(event, syncFilmVoice);
  audio.addEventListener('playing', () => {
    if (!filmVoice || audio.paused) return;
    syncFilmVoice();
    if (filmVoice) movie.muted = true;
  });
  audio.addEventListener('waiting', () => {
    if (filmVoice) movie.muted = audio.muted;
  });
  audio.addEventListener('error', () => {
    if (!filmVoice || !audio.error) return;
    failedVoices.add(filmVoice.url);
    stopFilmVoice();
  });
  function restoreNarration(request) {
    const bad = voiceUrl(mode, +$('#rate').value);
    if (!scene || !bad) return false;
    failedVoices.add(bad);
    loadFilm(request.loaded ? v.currentTime : request.at, request.run, true);
    notice('分速音轨暂不可用，已切至原旁白');
    return true;
  }
  function syncRenderButtons(live = !!scene) {
    const activeLive = live || Boolean(preparing);
    const can3d = activeLive ? hasLiveScene() : hasReal3dFilm();
    const effectiveStyle = sceneStyle === 'real3d' && can3d ? 'real3d' : 'pixel';
    setBtn('#liveView', effectiveStyle === 'real3d');
    if ($('#pixelView')) setBtn('#pixelView', effectiveStyle === 'pixel');
    if (!preparing) {
      $('#liveView').disabled = !can3d;
      if ($('#pixelView')) $('#pixelView').disabled = false;
    }
    if ($('#interactiveView')) {
      $('#interactiveView').disabled = !hasLiveScene();
      setBtn('#interactiveView', activeLive);
    }
    setBtn('#filmView', !activeLive);
  }
  function syncModeButtons() {
    const practicing = !!drill || !!scene?.engine.practicing;
    setBtn('#teach', !practicing && !mode);
    setBtn('#full', !practicing && !!mode);
    if ($('#practiceMode')) setBtn('#practiceMode', practicing);
  }

  function notice(message = '') {
    clearTimeout(statusTimer);
    $('#sceneStatus').textContent = message;
    $('#sceneStatus').hidden = !message;
    if (message) statusTimer = setTimeout(() => notice(), 5500);
  }

  const status = $('#mediaStatus'), message = $('#mediaMessage');
  const retry = $('#mediaRetry'), cancel = $('#mediaCancel');
  let preparing = null, waitTimer;

  // 视频首帧、播放中缓冲和练习初始化共用一个提示。只允许当前片源清除自己的等待状态。
  function showStatus() {
    const problem = !preparing && source?.error;
    const text = problem || preparing?.phase || source?.waiting || '';
    status.hidden = !text;
    status.dataset.state = problem ? 'error' : 'loading';
    if (message.textContent !== text) message.textContent = text;
    retry.hidden = !problem && !(source?.slow && !preparing && !scene);
    cancel.hidden = !preparing && !(source?.slow && scene);
    cancel.textContent = source?.boot ? '切换视频' : preparing ? '取消' : '返回视频';
    player.setAttribute('aria-busy', String(!!text && !problem));
  }
  function buffered() {
    if (!source?.waiting) return;
    clearTimeout(waitTimer);
    source.waiting = '';
    source.position = null;
    source.slow = false;
    showStatus();
  }
  function buffering() {
    const request = source;
    if (!request || request.error || v.error || v.ended || (scene && !request.run)) return;
    const label = request.reconnecting ? (scene ? '正在重连练习音轨…' : '正在重连视频…')
      : scene ? '正在同步练习音轨…' : !request.loaded ? '正在加载视频…'
      : v.seeking ? '正在定位视频…' : '正在缓冲…';
    if (!request.waiting) {
      const direct = relayPath(v);
      request.waitAt = v.currentTime;
      request.slow = !direct;
      waitTimer = setTimeout(() => recover(request), direct ? 5000 : 15000);
    }
    request.waiting = label;
    showStatus();
  }
  // 直连卡住时换到本站的有界分段请求。不能用 load() 重复等待原连接。
  function relayPath(media) {
    const match = media.src.match(/-([a-f0-9]{64})\.(?:mp4|m4a)$/);
    return match && '/portal/raid-replays/media/' + match[1] + '/';
  }
  function useRelay(request) {
    const url = relayPath(v);
    if (!url) return false;
    clearTimeout(waitTimer);
    const at = v.error && !request.loaded ? request.at : v.currentTime;
    const next = {run:request.run, at, light:request.light, lightFailed:request.lightFailed, reconnecting:true};
    source = next;
    v.src = url;
    if (at > 0) v.currentTime = at;
    v.playbackRate = savedRate === null ? +$('#rate').value : practiceRate;
    if (next.run) play();
    else if (!scene) buffering();
    return true;
  }
  // 部分浏览器卡在可播放状态但时钟不再走，也不会发出 waiting。
  function lighterMovie(request) {
    if (scene || preparing || quality.hidden || request.light || request.lightFailed) return false;
    quality.value = 'light';
    loadFilm(request.loaded ? v.currentTime : request.at, request.run, false);
    notice('播放不流畅，已切换到流畅画质');
    return true;
  }
  function checkPlayback(now) {
    const request = source;
    if (!request?.run || request.waiting || request.error || v.ended || document.hidden) return;
    if (!scene && !preparing && !quality.hidden && !request.light && !v.seeking && movie.getVideoPlaybackQuality &&
        (!request.sample || now - request.sample.at >= 2500)) {
      const {totalVideoFrames:total,droppedVideoFrames:dropped} = movie.getVideoPlaybackQuality();
      const prior = request.sample;
      request.sample = {at:now,total,dropped};
      const lag = prior && total-prior.total >= 24 && (dropped-prior.dropped) > (total-prior.total)*.18;
      request.lag = lag ? (request.lag || 0)+1 : 0;
      if (request.lag >= 2 && lighterMovie(request)) return;
    }
    if (request.position !== v.currentTime) {
      request.position = v.currentTime;
      request.advancedAt = now;
    } else if (now - request.advancedAt > 5000) {
      if (!lighterMovie(request) && !useRelay(request)) buffering();
    }
  }
  function recover(request) {
    if (request !== source || !request.waiting) return;
    if (v.readyState >= 3 && !v.seeking && (v.paused || v.currentTime !== request.waitAt)) return buffered();
    if (lighterMovie(request) || useRelay(request)) return;
    if (restoreNarration(request)) return;
    if (scene?.ptrScene) {
      request.run = false;
      buffered();
      showPlay();
      notice('音频加载超时，3D 场景仍可自由旋转和练习');
      return;
    }
    if (scene) return fallback(scene, '音轨加载超时');
    request.at = v.currentTime;
    request.loaded = request.run = false;
    request.error = '视频加载超时';
    v.pause();
    showPlay();
    $('.play').hidden = true;
    showStatus();
  }
  function mediaError() {
    // 超时已交给用户重试，迟到的错误不能再切换片源或隐藏重试按钮。
    if (!source || source.error) return;
    if (useRelay(source)) return;
    if (restoreNarration(source)) return;
    if (scene?.ptrScene) {
      const wasRunning = !!source.run;
      source.run = false;
      buffered();
      showPlay();
      if (wasRunning) notice('音频暂不可用，3D 场景仍可自由旋转和练习');
      return;
    }
    if (scene) return fallback(scene, '音轨加载失败');
    if (source.light) {
      const {loaded, at, run} = source;
      quality.value = 'original';
      loadFilm(loaded ? v.currentTime : at, run);
      source.lightFailed = true;
      notice('流畅片源暂不可用，已切至原画');
      return;
    }
    if (preparing) return;
    clearTimeout(waitTimer);
    source.run = false;
    source.error = '视频加载失败';
    showPlay();
    $('.play').hidden = true;
    showStatus();
  }
  function reloadVideo() {
    if (source && !scene) loadFilm(source.loaded ? v.currentTime : source.at, true, false);
  }
  retry.onclick = reloadVideo;
  cancel.onclick = () => {
    preferVideo = true;
    if (preparing) leavePreparation();
    else if (scene) returnToVideo();
  };

  let practiceRate = 1;
  function training(active, speed = 1) {
    if (active === (savedRate !== null) && speed === practiceRate) return;
    practiceRate = speed;
    const rate = $('#rate');
    if (active && savedRate === null) savedRate = rate.value;
    rate.value = active ? '1' : savedRate;
    if (!active) savedRate = null;
    v.playbackRate = active ? practiceRate : +rate.value;
    for (const el of [range, rate, $('#prev'), $('#next'), $('#loop'), $('#teach'), $('#full'), $('#sync')]) {
      if (el) el.disabled = active;
    }
    list.inert = active;
    $('.roles').inert = active;
    syncModeButtons();
    if (!active) desc(true);
  }
  let drill;
  function leaveDrill(resume = true) {
    if (!drill) return;
    drill.controller.abort();
    drill.node.remove();
    const previous = drill;
    drill = null;
    role = previous.role;
    syncModeButtons();
    if (!resume) return;
    contents();
    desc(true);
    if (previous.source === source && previous.run) play();
  }
  async function practicePTR() {
    if (drill) return leaveDrill();
    const run = playing();
    if (source) source.run = false;
    v.pause();
    const node = document.createElement('div');
    node.className = 'ptr-drill';
    node.textContent = '正在准备练习…';
    host.parentElement.append(node);
    const controller = new AbortController();
    const currentDrill = drill = {controller, node, role, run, source};
    syncModeButtons();
    try {
      const module = await import(new URL('ptr/practice.js?v=17', new URL(host.dataset.module, location.href)));
      if (controller.signal.aborted) return;
      currentDrill.select = await module.mount(node, boss, current.journalDifficulty, idx, (i, job, goal, changing = false) => {
        if (changing) {
          $('#context').textContent = goal;
          $('#say').textContent = goal;
          const active = list.querySelector('.chapter[aria-current=true] small');
          if (active) active.textContent = goal;
          const duty = $('#duties .selected');
          if (duty) duty.textContent = roles[job+1]+' · '+goal;
          return;
        }
        role = job + 1;
        contents();
        const r = boss.rows[i];
        $('#context').textContent = goal || r.skill;
        $('#say').textContent = goal || r.say;
        $('#duties').replaceChildren(...r.acts.map((text,k) => {
          const line = document.createElement('p');
          line.textContent = roles[k+1]+' · '+(k===job && goal ? goal : text);
          line.classList.toggle('selected',k === job);
          return line;
        }));
        $('#lesson h2').textContent = role ? roles[role] + ' · 机制练习' : '选择练习职责';
        $('.counter').textContent = (i+1)+' / '+boss.rows.length;
        for (const item of list.querySelectorAll('.chapter')) {
          item.setAttribute('aria-current', String(+item.dataset.i === i));
          if (+item.dataset.i === i) {
            if (goal && item.querySelector('small')) item.querySelector('small').textContent = goal;
            list.scrollTop = item.offsetTop - 50;
          }
        }
      }, leaveDrill, controller.signal, {
        assetBase: host.dataset.assets,
        assetMap: raid3dAssetMap,
        initialStyle: sceneStyle,
      });
    } catch (error) {
      if (controller.signal.aborted) return;
      console.error(error);
      node.textContent = '练习加载失败，点击返回观战';
      node.onclick = () => leaveDrill();
    }
  }
  function destroyScene() {
    leaveDrill(false);
    stopFilmVoice();
    cancelPreparation();
    clearTimeout(waitTimer);
    training(false);
    const old = scene;
    scene = null;
    movie.style.visibility = '';
    if (!old) return;
    try { old.engine?.destroy(); } catch { /* 即使引擎清理失败也恢复视频 */ }
    old.controller.abort();
    v = movie;
    releaseMedia(audio);
    host.replaceChildren();
    host.hidden = true;
    notice();
  }

  function returnToVideo(reason = '') {
    const t = v.currentTime, run = playing();
    if (scene?.engine.practicing) scene.engine.exitPractice?.();
    const reuse = Boolean(scene?.keepFilm && !movie.error && movie.readyState >= 1);
    destroyScene();
    loadFilm(t, run, false, reuse);
    if (reason) notice(reason + '，已切换到视频');
  }

  function fallback(owner, reason) {
    if (owner && owner === scene) returnToVideo(reason || '练习画面不可用');
  }

  function syncScene() {
    const owner = scene;
    if (!owner) return;
    try { owner.engine.sync(mode, idx); }
    catch { fallback(owner, '场景同步失败'); }
  }

  function cancelPreparation() {
    const owner = preparing;
    if (!owner) return;
    preparing = null;
    syncRenderButtons(false);
    clearTimeout(owner.timer);
    owner.controller.abort();
    owner.engine?.destroy();
    releaseMedia(audio);
    host.hidden = true;
    host.style.visibility = '';
    $('#liveView').disabled = false;
    if ($('#pixelView')) $('#pixelView').disabled = false;
    if ($('#practiceMode')) $('#practiceMode').disabled = false;
    showStatus();
  }
  function leavePreparation(reason) {
    const boot = source?.boot;
    cancelPreparation();
    if (boot) loadFilm(movie.currentTime, source.run, false);
    if (reason) notice(reason + (boot ? '，已切换到视频' : '，已保留视频'));
  }
  function stopPreparation(owner, reason) {
    if (owner === preparing) leavePreparation(reason);
  }
  // 初始化时视频仍可播放和拖动。以切换瞬间的实际播放时间定位，不能沿用点击时的章节。
  function battleTime() {
    if (mode) return v.currentTime;
    const r = row();
    const fraction = (v.currentTime - r.a - r.h) / teachingSpan(r);
    return scene?.engine.lessonTime?.(r,idx,v.currentTime) ??
      r.s + (r.e - r.s) * Math.min(1, Math.max(0, fraction));
  }
  const sceneModule = name => new URL(name, new URL(host.dataset.module, location.href)).href;
  const warmed = new Set();
  function warmScene(owner, style) {
    if (boss.logScene) return;
    const base = host.dataset.assets;
    const key = boss.k, difficulty = current.difficulty;
    const {signal} = owner.controller;
    // 在轨迹返回前拉起本场依赖，避免逐层等待动态导入。
    const modules = ['three.module.min.js', 'three.core.min.js',
      difficulty + '-' + key + '.js?v=' + ([50, 78].includes(key) ? 'live24' : 'live10')];
    if (key === 78) modules.push('ultrax.js?v=live28');
    if (boss.cycles) {
      modules.push('lesson-hud.js?v=live29');
      if (key === 78 && difficulty === 'mythic') modules.push('ultrax-director.js?v=live29');
      else modules.push('encounter-director.js?v=live29', 'lesson-plans.js?v=live28');
    }
    if (style === 'real3d') {
      modules.push('wow3d-skin.js?v=live37', 'GLTFLoader.js', 'SkeletonUtils.js');
      import(sceneModule('models.js?v=live31')).then(({warmModels}) =>
        warmModels(key, raid3dAssetMap, base, signal)).catch(() => {});
    }
    for (const name of modules) {
      if (warmed.has(name)) continue;
      const link = document.createElement('link');
      link.rel = 'modulepreload';
      link.href = sceneModule(name);
      document.head.append(link);
      warmed.add(name);
    }
  }

  function warmNeighbor(owner) {
    const next = bosses[(bosses.indexOf(boss) + 1) % bosses.length];
    if ((!next?.live && !current.ptr) || next === boss || sceneStyle !== 'real3d') return;
    const {signal} = owner.controller;
    const idle = () => {
      const network = navigator.connection;
      if (owner !== scene || signal.aborted || document.hidden || sceneStyle !== 'real3d' ||
          network?.saveData || /^(slow-)?[23]g$/.test(network?.effectiveType) ||
          source?.waiting || v.seeking || (!owner.ptrScene && v.readyState < 3)) return;
      import(sceneModule('models.js?v=live31')).then(({warmModels}) =>
        warmModels(next.k, raid3dAssetMap, host.dataset.assets, signal, true)).catch(() => {});
    };
    setTimeout(() => {
      if (signal.aborted) return;
      if (window.requestIdleCallback) window.requestIdleCallback(idle);
      else idle();
    }, 2500);
  }
  // 脚本就绪并不表示轨迹正文已经到达。所有 12.1 目录轨迹均支持本站 5 秒备用回源。
  async function sceneTrack(owner, currentBoss) {
    const url = currentBoss.live.data, {signal} = owner.controller;
    const match = url.match(/\/data-([a-f0-9]{64})\.json\.gz$/);
    if (!match) return fetch(url, {signal, credentials:'omit'});
    const transfer = new AbortController();
    const abort = () => transfer.abort();
    signal.addEventListener('abort', abort, {once:true});
    let timer, startBackup;
    const backupDue = new Promise(resolve => { startBackup = resolve; });
    async function read(path, relay) {
      const response = await fetch(path, {signal:transfer.signal, credentials:relay ? 'same-origin' : 'omit',
        redirect:'error'});
      if (!response.ok) throw new Error('轨迹请求失败');
      const bytes = await response.arrayBuffer();
      if (!bytes.byteLength) throw new Error('轨迹为空');
      return {bytes, relay};
    }
    try {
      timer = setTimeout(startBackup, 5000);
      const direct = read(url, false).catch(error => { startBackup(); throw error; });
      const backup = backupDue.then(() => {
        signal.throwIfAborted();
        owner.phase = '正在通过本站重连战斗轨迹…';
        showStatus();
        return read('/portal/raid-replays/track/' + match[1] + '/', true);
      });
      const {bytes, relay} = await Promise.any([direct, backup]);
      owner.relayTrack = relay;
      owner.phase = '轨迹已收到，正在准备三维模块…';
      showStatus();
      return new Response(bytes);
    } finally {
      clearTimeout(timer);
      signal.removeEventListener('abort', abort);
      abort();
    }
  }

  async function mountScene(targetStyle = sceneStyle, { openPicker = false, forceFull = false } = {}) {
    const desiredStyle = targetStyle === 'pixel' ? 'pixel' : 'real3d';
    sceneStyle = desiredStyle;
    if (scene) {
      syncRenderButtons(true);
      if (scene.engine.style !== desiredStyle) scene.engine.setStyle?.(desiredStyle);
      if (openPicker) {
        if (!mode) switchMode(1, false, { keepPractice: true });
        scene.engine.openPicker?.();
        syncModeButtons();
      }
      return;
    }
    if (preparing && boss.logScene) {
      preparing.engine?.setStyle(desiredStyle);
      syncRenderButtons(true);
      return;
    }
    if (preparing || !hasLiveScene()) return;
    if (isPtrScene()) {
      const targetMode = forceFull || !boss.films.lesson ? 1 : mode;
      stopFilmVoice();
      const startChapter = idx;
      const owner = { phase: '正在加载 12.2 实景 3D 场地与模型…', controller: new AbortController(), ptrScene: true };
      preparing = owner;
      syncRenderButtons(true);
      $('#liveView').disabled = true;
      if ($('#pixelView')) $('#pixelView').disabled = true;
      notice();
      showStatus();
      owner.timer = setTimeout(() => stopPreparation(owner, '3D 场景初始化超时'), desiredStyle === 'real3d' ? 60000 : 30000);
      try {
        if (desiredStyle === 'real3d') {
          import(sceneModule('models.js?v=live31')).then(({ warmModels }) =>
            warmModels(boss.k, raid3dAssetMap, host.dataset.assets, owner.controller.signal)).catch(() => {});
        }
        const { mount } = await import(sceneModule('ptr/viewer.js?v=33'));
        if (owner !== preparing) return;
        host.style.visibility = 'hidden';
        host.hidden = false;
        owner.engine = mount(host, {
          boss,
          journalDifficulty: current.journalDifficulty,
          media: movie,
          initialMode: targetMode,
          initialChapter: startChapter,
          initialStyle: sceneStyle,
          initialQuality: quality.value,
          assetBase: host.dataset.assets,
          assetMap: raid3dAssetMap,
          onStyle(nextStyle, reason) {
            sceneStyle = nextStyle === 'pixel' ? 'pixel' : 'real3d';
            if (scene === owner) syncRenderButtons(true);
            if (reason) notice(reason);
          },
          onProgress(phase) {
            if (owner !== preparing) return;
            owner.phase = phase;
            showStatus();
          },
          onFailure(reason) {
            if (owner === preparing) stopPreparation(owner, reason);
            else fallback(owner, reason);
          },
          onOpenPractice: () => practicePTR(),
          togglePlayback: toggle,
        });
        await owner.engine.ready;
        if (preparing !== owner) return;
        const wasPlaying = playing();
        clearTimeout(owner.timer);
        preparing = null;
        scene = owner;
        owner.keepFilm = true;
        owner.movieQuality = source?.light ? 'light' : 'original';
        mode = targetMode;
        if (source) source.boot = false;
        $('#liveView').disabled = false;
        if ($('#pixelView')) $('#pixelView').disabled = false;
        host.style.visibility = '';
        movie.style.visibility = 'hidden';
        v = movie;
        syncRenderButtons(true);
        syncModeButtons();
        showStatus();
        owner.engine.activate();
        owner.ready = true;
        if (wasPlaying && movie.paused) play();
        warmNeighbor(owner);
      } catch (err) {
        if (!owner.controller.signal.aborted) console.error('12.2 实景 3D 加载失败:', err);
        if (owner === preparing) stopPreparation(owner, '3D 场景加载失败');
        else fallback(owner, '3D 画面不可用');
      }
      return;
    }
    const targetMode = forceFull || !boss.films.lesson ? 1 : mode;
    stopFilmVoice();
    const startChapter = idx;
    const owner = {phase:'正在加载战斗轨迹和音轨…', controller:new AbortController()};
    preparing = owner;
    syncRenderButtons(true);
    $('#liveView').disabled = true;
    if ($('#pixelView')) $('#pixelView').disabled = !boss.logScene;
    if ($('#practiceMode')) $('#practiceMode').disabled = true;
    notice();
    showStatus();
    owner.timer = setTimeout(() => stopPreparation(owner, '3D 场景初始化超时' +
      (boss.logScene ? '（' + owner.phase.replace(/…$/, '') + '）' : '')), desiredStyle === 'real3d' ? 60000 : 30000);
    try {
      // 音轨按当前模式选择：机制教学用讲解/无旁白音轨，完整录像/模拟用全程音轨。
      warmScene(owner, desiredStyle);
      selectAudio(targetMode);
      const [{mount}, tracks] = await Promise.all([
        import(boss.logScene ? sceneModule('log-lesson.js?v=tactics41') : host.dataset.module),
        sceneTrack(owner, boss),
      ]);
      if (owner !== preparing) return;
      host.style.visibility = 'hidden';
      host.hidden = false;
      owner.engine = mount(host, {
        boss, difficulty: current.difficulty, trackResponse:tracks, media:audio,
        initialTime: () => (targetMode === mode ? v.currentTime : battleTime()),
        initialMode: targetMode,
        initialChapter: startChapter,
        initialStyle: sceneStyle,
        initialQuality: quality.value,
        onQuality(value) {
          if (scene !== owner) return;
          quality.value = value;
          notice('持续掉帧，已切换到流畅画质');
        },
        openPickerOnStart: openPicker,
        assetBase: host.dataset.assets,
        // 轨迹直连已失效时，队员改用随站发布的同款 GLB，避免继续排在同一故障域名后面。
        assetMap: owner.relayTrack ? null : raid3dAssetMap,
        onStyle(nextStyle, reason) {
          sceneStyle = nextStyle === 'pixel' ? 'pixel' : 'real3d';
          if (scene === owner) syncRenderButtons(true);
          if (reason) notice(reason);
        },
        onPracticeState(active) {
          if (scene !== owner) return;
          if (!active && owner.groups) {
            owner.groups = null;
            contents();
          }
          syncModeButtons();
        },
        onRequireFull() {
          if (scene === owner && !mode) switchMode(1, false, { keepPractice: true });
        },
        onProgress(phase) {
          if (owner !== preparing) return;
          owner.phase = phase;
          showStatus();
        },
        onFailure(reason) {
          if (owner === preparing) stopPreparation(owner, reason);
          else fallback(owner, reason);
        },
        onTraining: training,
        initialRole: role ? role-1 : null,
        togglePlayback: toggle,
        currentRole: () => role,
        onRole(index, groups, itemId) {
          if (owner !== scene) return;
          // 目录和选择器消费同一次过滤的分工，左右切换保留实际队员和发生时间。
          if (owner.groups !== groups) {
            owner.groups = groups;
            setRole(index === null ? 0 : index+1);
          }
          for (const el of list.querySelectorAll('[data-task]')) {
            const active = el.dataset.task === itemId;
            el.setAttribute('aria-current',active);
            if (active && (el.offsetTop<list.scrollTop || el.offsetTop+el.offsetHeight>list.scrollTop+list.clientHeight))
              list.scrollTop = el.offsetTop-36;
          }
        },
        reconnectingAt: (time) => source?.reconnecting && Math.abs(source.at - time) < 0.05,
        onDeath() {
          if (owner !== scene) return;
          source.run = false;
          cancelAnimationFrame(raf);
          $('.play').hidden = true;
          showPlay();
          clock();
        },
        onResume(time, practice = false) {
          if (owner !== scene) return;
          ended = false;
          if (practice) {
            repeat = false;
            owner.engine.navigate();
          }
          v.currentTime = time;
          idx = Math.max(0, boss.rows.findLastIndex(r => (mode ? r.s : r.a) <= time + 0.001));
          syncScene();
          markChapter();
          desc(true);
          clock();
          play();
        },
      });
      await owner.engine.ready;
      if (preparing !== owner) return;
      if (audio.error || (owner.relayTrack && !audio.readyState)) {
        const backup = relayPath(audio);
        if (!backup) return stopPreparation(owner, '练习音轨加载失败');
        audio.src = backup;
      }
      const at = targetMode === mode ? v.currentTime : battleTime();
      const wasPlaying = playing();
      owner.movieQuality = source.light ? 'light' : 'original';
      clearTimeout(owner.timer);
      preparing = null;
      scene = owner;
      // 暂停并保留已解码的视频缓存；完全保持当前模式（机制教学/完整录像），仅在主动进模拟时切至全程。
      owner.keepFilm = targetMode === mode && movie.readyState >= 2 && !movie.error;
      mode = targetMode;
      if (openPicker) repeat = false;
      markChapter();
      $('#liveView').disabled = false;
      if ($('#pixelView')) $('#pixelView').disabled = false;
      if ($('#practiceMode')) $('#practiceMode').disabled = false;
      host.style.visibility = '';
      movie.style.visibility = 'hidden';
      v = audio;
      if (owner.keepFilm) {
        movie.pause();
        movie.preload = 'metadata';
      } else releaseMedia(movie);
      loadFilm(at, !openPicker && wasPlaying, true, true);
      owner.engine.activate();
      owner.ready = true;
      warmNeighbor(owner);
      syncModeButtons();
    } catch (err) {
      if (!owner.controller.signal.aborted) console.error('3D 场景加载失败:', err);
      if (owner === preparing) stopPreparation(owner, '3D 场景加载失败');
      else fallback(owner, '3D 画面不可用');
    }
  }

  function playing() {
    return !v.paused || !!source?.run;
  }
  function selectVisualStyle(style) {
    const next = style === 'pixel' ? 'pixel' : 'real3d';
    const activeLive = Boolean(scene || preparing);
    if (!activeLive && next === 'real3d' && !hasReal3dFilm()) return;
    sceneStyle = next;
    if (activeLive) return mountScene(next);
    if (source) loadFilm(source.loaded ? v.currentTime : source.at, playing(), false, true);
    else syncRenderButtons(false);
  }
  $('#liveView').onclick = () => selectVisualStyle('real3d');
  if ($('#pixelView')) $('#pixelView').onclick = () => selectVisualStyle('pixel');
  if ($('#practiceMode')) $('#practiceMode').onclick = () => {
    preferVideo = false;
    return current.ptr ? practicePTR() : mountScene(sceneStyle, { openPicker: true, forceFull: true });
  };
  if ($('#interactiveView')) $('#interactiveView').onclick = () => {
    if (!hasLiveScene()) return;
    preferVideo = false;
    if (scene || preparing) return syncRenderButtons(true);
    mountScene(sceneStyle);
  };
  $('#filmView').onclick = () => {
    preferVideo = true;
    if (preparing) {
      const wasBoot = !!source?.boot;
      const at = source?.loaded ? v.currentTime : (source?.at ?? movie.currentTime);
      const run = playing();
      leavePreparation();
      if (!wasBoot && source) loadFilm(at, run, false, true);
      return;
    }
    if (scene) return returnToVideo();
    if (source) loadFilm(source.loaded ? v.currentTime : source.at, playing(), false, true);
  };
  quality.onchange = () => {
    const owner = scene || preparing;
    if (owner) owner.engine?.setQuality(quality.value);
    else if (source) loadFilm(source.loaded ? v.currentTime : source.at, playing());
  };
  function loadFilm(t = 0, run = false, live = !!scene, reuse = false, boot = false) {
    stopFilmVoice();
    const restart = !!preparing;
    const startingScene = boot || (restart && source?.boot);
    cancelPreparation();
    clearTimeout(waitTimer);
    if (scene?.ready) scene.engine.navigate();
    v.pause();
    showPlay();
    ended = false;
    syncModeButtons();
    $('.play').hidden = (live && scene?.engine.practicing) || t > 0;
    range.max = boss.times[mode];
    $('#length').textContent = ' / ' + fmt(boss.times[mode]);
    voiceState();
    const variant = mode ? 'full' : !narration && boss.films.quiet ? 'quiet' : 'lesson';
    const download = $('#downloadFilm');
    const edition = { full: '完整录像', lesson: '机制教学', quiet: '机制教学（无旁白）' }[variant];
    download.dataset.url = `/portal/raid-replays/download/${current.raid}/${current.difficulty}/${boss.k}/${variant}/`;
    if (boss.hasCourse && !boss.cycles) download.dataset.url += '?clips=1';
    download.dataset.edition = edition;
    download.title = `选择下载版本 · ${boss.label} · ${edition}（MP4）`;
    download.setAttribute('aria-label', download.title);
    const using3dFilm = !live && !startingScene && sceneStyle === 'real3d' && hasReal3dFilm(variant);
    quality.hidden = !live && (using3dFilm || !boss.light?.[variant]);
    const light = !live && !using3dFilm && !quality.hidden && quality.value === 'light';
    const request = { run, at:t, light, boot:startingScene };
    source = request;
    const locked = savedRate !== null;
    $('#teach').disabled = $('#full').disabled = $('#sync').disabled = locked;
    syncRenderButtons(live);
    let reused = false, activeUrl = '';
    if (startingScene && !isPtrScene()) {
      // 冷启动没有旧画面可保留，只加载场景和音轨。空视频仅暂存章节定位。
      releaseMedia(movie);
      movie.style.visibility = 'hidden';
      $('.play').hidden = true;
    } else if (!live && !startingScene) {
      movie.style.visibility = '';
      v.preload = 'auto';
      const filmUrl = using3dFilm ? boss.films3d[variant] : (light ? boss.light : boss.films)[variant];
      activeUrl = filmUrl;
      reused = Boolean(reuse && sameMedia(v, filmUrl) && !v.error && v.readyState >= 1);
      if (!reused && (v.error || !sameMedia(v, filmUrl))) v.src = filmUrl;
    } else if (isPtrScene()) {
      movie.style.visibility = 'hidden';
      v.preload = run ? 'auto' : 'metadata';
      const filmUrl = (light ? boss.light : boss.films)[variant];
      activeUrl = filmUrl;
      reused = Boolean(reuse && sameMedia(v, filmUrl) && !v.error && v.readyState >= 1);
      if (!reused && (v.error || !sameMedia(v, filmUrl))) v.src = filmUrl;
    } else {
      const audioUrl = liveAudioUrl(mode);
      activeUrl = audioUrl;
      reused = Boolean(reuse && sameMedia(v, audioUrl) && !v.error && v.readyState >= 1);
      if (!reused && (v.error || !sameMedia(v, audioUrl))) selectAudio(mode);
    }
    if (t > 0 || reused || startingScene) v.currentTime = t;
    v.playbackRate = Number($('#rate').value);
    if (startingScene || live || ((reused || (activeUrl && sameMedia(v, activeUrl) && !v.error)) && !v.seeking && v.readyState >= 3)) showStatus();
    else buffering();
    syncScene();
    if (request !== source) return;
    contents();
    desc(true);
    clock();
    if (run) play();
    if (boot || restart) mountScene(sceneStyle);
  }
  // 教学有起始停帧和慢放，在两种片源之间按当前机制区间映射时间（视频与 3D 均支持自由切换）。
  function switchMode(to, chapter = false, { keepPractice = false } = {}) {
    leaveDrill();
    if (savedRate !== null || !boss.films.lesson || (to && !boss.films.full)) return;
    const wasPracticing = !!scene?.engine.practicing;
    if (scene && !keepPractice && wasPracticing) scene.engine.exitPractice?.();
    if (to === mode) {
      syncModeButtons();
      return;
    }
    const r = row(),
      t = v.currentTime,
      run = playing();
    let at;
    // PTR 成片含变速与跳切。全程锚点取实测事件秒，推演段只能从头打开全程。
    if (current.ptr) {
      if (to && r.s == null) idx = boss.rows.findIndex(item => item.s != null);
      at = to ? r.s ?? 0 : lessonStart(r);
    } else if (to) at = chapter ? r.s : battleTime();
    else {
      // 完整录像停在精简掉的区间时，从下一段继续，避免重看上一轮。
      if (boss.cycles && !chapter && t >= r.e && idx + 1 < boss.rows.length) idx++;
      if (!allowed.includes(idx)) idx = allowed.find((i) => i >= idx) ?? allowed.at(-1);
      const b = row();
      at =
        chapter || t <= b.s || t >= b.e
          ? b.a
          : scene?.engine.lessonTime?.(b,idx,t,true) ??
            b.a + b.h + (teachingSpan(b) * (t - b.s)) / (b.e - b.s);
    }
    mode = to;
    repeat = false;
    if (current.ptr && to && r.s == null)
      history.replaceState({...history.state, role}, '', link(boss, 'all'));
    else markChapter();
    loadFilm(at, !keepPractice && (run || chapter), !!scene);
  }
  // 目录的短标题、默认展示顺序与搜索别名均随章节维护。
  const home = $('#home'),
    lesson = $('#lesson'),
    search = $('#search');
  const directory = $('#directory');
  const wideDirectory = matchMedia('(min-width: 1140px)');
  const roleIcons = ['all', 'tank', 'melee', 'ranged', 'heal'];
  directory.addEventListener('error', event => {
    if (event.target.tagName === 'IMG') event.target.hidden = true;
  }, true);
  let narration = true;
  try {
    narration = localStorage.getItem('wowdaily.replays.narration') !== 'off';
  } catch {}
  const order = (n) =>
    bosses[n].rows.map((r, i) => i).filter((i) => !role || bosses[n].rows[i].acts[role - 1]);
  function renderBoard() {
    $('#scope').innerHTML = roles
      .map(
        (name, i) =>
          `<button aria-pressed="${role === i}" data-role="${i}">
            <svg aria-hidden="true"><use href="#raid-${roleIcons[i]}"/></svg>${name}
          </button>`,
      )
      .join('');
    const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
    let total = 0, matched = 0, html = '', lastRaid;
    entries.forEach((variants, n) => {
      const {clip, group} = variants[0];
      const terms = words.flatMap(word => word.replace(clip.label, '').replace(group.name, '').split(/\s+/))
        .filter(word => word && !clip.label.includes(word) && !group.name.includes(word) && word !== clip.num);
      const points = new Map();
      const actions = [];
      variants.forEach(({clip: fight, group: g}, variant) => {
        const shown = [];
        fight.rows.forEach((r, i) => {
          if (role && !r.acts[role-1]) return;
          const text = [r.short,r.aliases,r.tip,r.skill,r.phase,r.say,r.role,...r.acts].join(' ').toLowerCase();
          if (!terms.every(w => text.includes(w))) return;
          shown.push(i);
          const key = r.short || r.skill;
          if (!points.has(key)) points.set(key, {variant, i, r, g, fight});
        });
        if (!shown.length) return;
        const step = terms.length || !fight.cycles ? shown[0] : 0;
        actions.push(`<button class="level ${g.difficulty === 'mythic' ? 'mythic' : 'heroic'}"
          data-variant="${variant}" data-index="${step}" aria-label="${escapeText(clip.label+' '+g.level)}">${escapeText(g.level)}${g.ptr ? '<small>' + escapeText(fight.evidence.replace('击杀片段＋推演', '片段＋推演')) + '</small>' : ''}</button>`);
      });
      if (!points.size) return;
      matched++;
      total += points.size;
      if (lastRaid !== group.raid) {
        html += `<h2 class="raid-section">${escapeText(group.name)}${group.ptr ? ' <span class="ptr-tag">PTR</span>' : ''}</h2>`;
        lastRaid = group.raid;
      }
      const visible = [...points.values()];
      if (!terms.length) {
        visible.sort((a,b) => Number(!!b.r.featured) - Number(!!a.r.featured));
        visible.splice(wideDirectory.matches ? 5 : 3);
        visible.sort((a,b) => a.i-b.i);
      }
      const links = visible.map(({variant,i,r,g,fight}) =>
        `<button data-variant="${variant}" data-index="${i}" title="${escapeText(g.level+' · '+r.skill)} · ${fmt(fight.films.lesson?r.a:r.s)}">${escapeText(r.short || r.skill)}</button>`
      ).join('<i></i>');
      const portrait = directory.dataset.previews + encodeURIComponent(group.raid) + '/' + clip.k + '.webp';
      const thumbnail = `<small>${escapeText(clip.num)}</small><img alt="" src="${escapeText(portrait)}" width="56" height="49" decoding="async">`;
      html += `<div class="entry" data-boss="${n}">
        <button class="whom">${thumbnail}
          <span><strong>${escapeText(clip.label)}</strong><span class="summary">${points.size} ${terms.length || role ? '处匹配' : '项机制'}</span></span>
        </button>
        <div class="focus">${links}</div>
        <div class="levels">${actions.join('')}</div>
      </div>`;
    });
    $('#totals').textContent = matched + ' 个首领 · ' + total + (words.length || role ? ' 处匹配' : ' 项机制');
    directory.innerHTML = html;
    $('#empty').hidden = !!matched;
  }
  const filmOptions = $('#filmOptions'), filmFields = filmOptions.querySelector('fieldset');
  const saveFilm = $('#saveFilm'), buildFilm = $('#buildFilm'), filmBar = filmOptions.querySelector('progress');
  const filmStatus = $('#filmProgress'), dismissFilm = $('#dismissFilm');
  let filmJob, movieURL;
  function updateDownload() {
    const pixel = filmFields.querySelector(':checked').value === 'pixel';
    const direct3d = !pixel && hasReal3dFilm();
    saveFilm.hidden = !pixel && !direct3d;
    buildFilm.hidden = pixel || direct3d;
    saveFilm.removeAttribute('download');
    const baseUrl = $('#downloadFilm').dataset.url;
    if (direct3d) {
      saveFilm.href = baseUrl + (baseUrl.includes('?') ? '&' : '?') + 'edition=real3d';
      saveFilm.textContent = '下载实景 3D';
    } else {
      saveFilm.href = baseUrl;
      saveFilm.textContent = boss.logScene ? '下载战术俯视版' : '下载像素版';
    }
    filmStatus.textContent = '';
    filmBar.hidden = true;
  }
  function closeDownload() {
    filmJob?.abort();
    filmJob = null;
    if (movieURL) {
      const url = movieURL;
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      movieURL = null;
    }
    saveFilm.removeAttribute('href');
  }
  filmFields.onchange = updateDownload;
  filmOptions.onclose = closeDownload;
  dismissFilm.onclick = () => filmOptions.close();
  $('#downloadFilm').onclick = () => {
    if (playing()) toggle();
    $('#filmSummary').textContent = boss.label+' · '+$('#downloadFilm').dataset.edition;
    filmFields.disabled = false;
    const direct3d = hasReal3dFilm();
    const canExport3d = direct3d || Boolean((boss.live && !boss.logScene) || current.ptr);
    const real = filmFields.querySelector('[value=real3d]');
    real.disabled = !canExport3d;
    real.closest('label').hidden = !canExport3d;
    const realHint = real.closest('label').querySelector('small');
    if (realHint) {
      realHint.textContent = direct3d
        ? '直接下载已预录的实景 3D 高清 MP4'
        : '在本机生成带音轨的实景 3D 高清 MP4，需保持此页打开';
    }
    $('#filmKind').textContent = boss.logScene ? '战术俯视版' : '像素版';
    filmFields.querySelector(canExport3d ? '[value=real3d]' : '[value=pixel]').checked = true;
    dismissFilm.textContent = '取消';
    updateDownload();
    filmOptions.showModal();
  };
  buildFilm.onclick = async () => {
    if (filmJob) return;
    filmJob = new AbortController();
    const {signal} = filmJob;
    const report = (msg, fraction) => {
      if (signal.aborted) return;
      filmStatus.textContent = msg;
      filmBar.hidden = false;
      if (typeof fraction === 'number') filmBar.value = fraction;
      else filmBar.removeAttribute('value');
    };
    filmFields.disabled = buildFilm.hidden = true;
    dismissFilm.textContent = '取消生成';
    report('正在加载视频编码器…');
    try {
      const {exportMovie} = await import(new URL('./export.js?v=live37', new URL(host.dataset.module,location.href)));
      signal.throwIfAborted();
      const variant = activeVariant();
      const blob = await exportMovie({
        boss, difficulty: current.difficulty, journalDifficulty: current.journalDifficulty,
        ptr: Boolean(current.ptr), mode, signal, report,
        assetBase: host.dataset.assets, assetMap: raid3dAssetMap,
        audioUrl: current.ptr ? boss.films[variant] : (mode ? boss.live.full : liveAudioUrl(0, 1)),
      });
      if (signal.aborted) return;
      movieURL = URL.createObjectURL(blob);
      saveFilm.href = movieURL;
      saveFilm.download = $('#filmSummary').textContent+' · 实景3D.mp4';
      saveFilm.textContent = '保存实景 3D';
      saveFilm.hidden = false;
      filmBar.hidden = true;
      filmStatus.textContent = '已生成实景 3D 录像。若未自动下载，可再次保存。';
      dismissFilm.textContent = '关闭';
      saveFilm.click();
    } catch (err) {
      if (signal.aborted) return;
      console.error('实景 3D 导出失败',err);
      filmJob = null;
      buildFilm.hidden = filmFields.disabled = false;
      filmBar.hidden = true;
      filmStatus.textContent = err.message?.includes('H.264') ? err.message : '实景 3D 生成失败，请重试或选择像素版。';
      dismissFilm.textContent = '取消';
    }
  };

  function choose(n, full = 0, step = null, playNow = false, video = false) {
    filmOptions.close();
    home.hidden = true;
    lesson.hidden = false;
    source = null;
    destroyScene();
    releaseMedia(movie);
    boss = bosses[n];
    $('#teach span').textContent = boss.cycles ? '阶段连讲' : '机制讲解';
    $('#prev span').textContent = boss.cycles ? '上一阶段' : '上一段';
    $('#next span').textContent = boss.cycles ? '下一阶段' : '下一段';
    $('#loop span').textContent = boss.cycles ? '阶段循环' : '单段循环';
    const liveCapable = hasLiveScene();
    const styleCapable = liveCapable || Boolean(boss?.films3d && Object.keys(boss.films3d).length);
    $('#renderMode').hidden = !styleCapable;
    if ($('#playbackMode')) $('#playbackMode').hidden = !liveCapable;
    if ($('#practiceMode')) $('#practiceMode').hidden = !current.ptr && !boss.live;
    if (!scene) notice();
    const teaching = !!boss.films.lesson;
    mode = teaching ? Number(full && !!boss.films.full) : 1;
    $('#full').hidden = !boss.films.full;
    $('#evidence').hidden = !current.ptr;
    $('#evidence').textContent = current.ptr ? 'PTR · ' + boss.evidence + '　' + boss.note : '';
    $('#basis').textContent = current.ptr
      ? (boss.films.full ? '实战站位依据日志坐标，范围与弹道为示意。' : '') +
        '手册推演中的站位和动作仅作示范。手册与 DBC 版本为 12.2.0.71601。'
      : '按击杀日志重建，范围与弹道为示意。';
    repeat = false;
    if (!teaching || !order(n).length) role = 0;
    $('.mode').hidden = !teaching && !boss.live;
    $('#teach').hidden = $('#loop').hidden = $('#sync').hidden = $('#narrator').hidden = !teaching;
    $('.assignments h3').textContent = teaching ? '职责分工' : '观察要点';
    $('#duties').hidden = !teaching;
    $('#note').textContent = current.ptr ? '' : boss.note || '';
    $('#logReplay').hidden = !boss.replayUrl;
    if (boss.replayUrl) $('#logReplay').href = boss.replayUrl;
    for (const key of ['log', 'guide']) {
      const ref = $('#' + key);
      ref.hidden = !boss[key];
      if (boss[key]) ref.href = boss[key];
    }
    document.title = boss.label + ' · ' + current.name + ' · ' + current.level + ' · WowDaily';
    v.setAttribute('aria-label', boss.label + ' 战斗复盘');
    const options = boss.cycles ? boss.rows.map((_,i) => i) : order(n);
    if (mode && boss.rows[step]?.s == null) step = null;
    idx = options.includes(step) ? step : mode ? boss.rows.findIndex(r => r.s != null) : options[0];
    list.scrollTop = 0;
    quality.value = 'original';
    loadFilm(mode && step === null ? 0 : seekStart(idx), playNow, false, false, !video && liveCapable);
    document.body.scrollTop = 0;
  }
  function toBoard(state = {}) {
    filmOptions.close();
    wide(false);
    if (document.fullscreenElement === player) document.exitFullscreen();
    v.pause();
    source = null;
    destroyScene();
    showStatus();
    lesson.hidden = true;
    home.hidden = false;
    releaseMedia(v);
    document.title = season.value + ' · 团本回放攻略 · WowDaily';
    renderBoard();
    // portal.css 将正文设为独立滚动区，必须在目录重建后恢复。
    document.body.scrollTop = state.scroll || 0;
    const entry = directory.querySelector('[data-boss="' + state.origin + '"]');
    if (entry) {
      const target = Array.from(entry.querySelectorAll('button')).find(button =>
        button.dataset.variant === state.variant && button.dataset.index === state.index &&
        button.classList.contains('level') === state.level);
      (target || entry.querySelector('.whom')).focus({preventScroll: true});
    }
  }
  function route() {
    const params = new URLSearchParams(location.hash.slice(1));
    const state = history.state || {};
    const name = params.get('season') || groups.find(g =>
      params.has('raid') ? g.raid === params.get('raid') : g.bosses.some(b => String(b.k) === params.get('boss')))?.season;
    selectSeason(seasons.has(name) ? name : defaultSeason);
    // 未携带难度的旧链接沿用原目录顺序，不受按钮展示顺序影响。
    const candidates = entries.flat().filter(({clip,group}) =>
      String(clip.k) === params.get('boss') &&
      (!params.has('raid') || params.get('raid') === group.raid) &&
      (!params.has('difficulty') || params.get('difficulty') === group.difficulty) &&
      (!params.has('season') || params.get('season') === group.season));
    const variant = candidates.sort((a,b) => groups.indexOf(a.group) - groups.indexOf(b.group))[0];
    role = state.role || 0;
    if (!variant) {
      search.value = state.query || '';
      toBoard(state);
      return;
    }
    selectVariant(variant);
    const pos = variant.index;
    const cue = params.get('chapter') || '';
    const full = cue === 'all' || cue.startsWith('full-');
    let step = !cue || cue === 'all' ? null : Number(cue.replace(/^full-/, ''));
    if (bosses[pos].hasCourse && bosses[pos].cycles && step !== null && params.get('cut') !== 'cycle')
      step = bosses[pos].rows.findIndex(r => r.original === step);
    preferVideo = Boolean(state.video);
    sceneStyle = state.style || 'real3d';
    choose(pos, Number(full), step, false, state.video);
  }
  season.onchange = () => {
    selectSeason(season.value);
    role = 0;
    search.value = '';
    history.replaceState(null, '', '#'+new URLSearchParams({season:season.value}));
    toBoard();
  };
  bossSelect.onchange = difficulty.onchange = () => {
    const variants = entries[+bossSelect.value];
    const next = variants.find(v => v.group.difficulty === difficulty.value) || variants[0];
    const video = preferVideo && hasLiveScene() && !scene && !preparing;
    const depth = history.state?.depth;
    selectVariant(next);
    const full = !!next.clip.films.full && (mode || !next.clip.films.lesson);
    const first = next.clip.cycles ? 0 : (order(next.index)[0] ?? 0);
    history.pushState({depth:depth ? depth+1 : 0, role, video, style:sceneStyle}, '', link(next.clip, full ? 'all' : first));
    choose(next.index, Number(full), null, false, video);
  };
  function voiceState() {
    $('#voice').hidden = !!mode || !boss.films.quiet;
    $('#voice').setAttribute('aria-pressed', String(narration));
    $('#voice').title = narration ? '关闭旁白，保留配乐和音效' : '开启中文讲解';
    $('#voice span').textContent = narration ? '旁白开' : '旁白关';
  }
  $('#voice').onclick = () => {
    if (mode) return;
    const t = v.currentTime,
      run = playing();
    narration = !narration;
    try {
      localStorage.setItem('wowdaily.replays.narration', narration ? 'on' : 'off');
    } catch {}
    loadFilm(t, run);
  };
  $('#scope').onclick = (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    role = +b.dataset.role;
    renderBoard();
    $('#scope [data-role="' + role + '"]').focus({ preventScroll: true });
  };
  search.oninput = renderBoard;
  wideDirectory.addEventListener('change', () => {
    if (!home.hidden) renderBoard();
  });
  $('#reset').onclick = () => {
    search.value = '';
    role = 0;
    renderBoard();
    search.focus();
  };
  directory.onclick = (e) => {
    const item = e.target.closest('.entry');
    if (!item) return;
    const button = e.target.closest('[data-variant]') || item.querySelector('.level');
    const n = Number(item.dataset.boss);
    const variant = entries[n][+button.dataset.variant];
    const {clip, index} = variant;
    const full = !clip.films.lesson;
    const step = full && button.classList.contains('level') ? null : +button.dataset.index;
    const trigger = e.target.closest('button') || button;
    history.replaceState({
      scroll: document.body.scrollTop, query: search.value, origin: n, role,
      variant: trigger.dataset.variant, index: trigger.dataset.index, level: trigger.classList.contains('level'),
    }, '');
    selectVariant(variant);
    const fragment = link(clip, full ? (step === null ? 'all' : 'full-' + step) : step);
    preferVideo = false;
    sceneStyle = 'real3d';
    history.pushState({depth:1, role}, '', fragment);
    choose(index, Number(full), step, !!button.closest('.focus'));
  };
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
  $('#back').onclick = () => {
    if (history.state?.depth) history.go(-history.state.depth);
    else {
      history.replaceState(null, '', '#'+new URLSearchParams({season:season.value}));
      route();
    }
  };
  window.addEventListener('popstate', route);
  function setRole(i) {
    role = i;
    contents();
    ended = false;
    if (!mode && !allowed.includes(idx)) go(allowed.find((a) => a >= idx) ?? allowed[0], false);
    desc(true);
  }
  function toggle() {
    if (playing()) {
      source.run = false;
      v.pause();
      buffered();
      showPlay();
    } else play();
  }
  // 网页全屏只改变容器布局，保留当前片源、进度和浏览器工具栏。
  function wide(on) {
    if (player.classList.contains('wide') === on) return;
    player.classList.toggle('wide', on);
    document.documentElement.classList.toggle('replay-wide', on);
    setBtn('#wide', on);
    const text = on ? '退出网页全屏' : '网页全屏';
    $('#wide').title = text + ' (W)';
    $('#wide').setAttribute('aria-label', text);
    if (on) $('#wide').focus({ preventScroll: true });
  }
  function toggleWide() {
    if (document.fullscreenElement) return;
    wide(!player.classList.contains('wide'));
  }
  function syncFullscreen() {
    const active = document.fullscreenElement === player;
    $('#wide').hidden = active;
    const text = active ? '退出全屏' : '全屏';
    $('#expand').title = text + ' (F)';
    $('#expand').setAttribute('aria-label', text);
    setBtn('#expand', active);
  }
  async function expand() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else if (player.requestFullscreen && document.fullscreenEnabled) await player.requestFullscreen();
      else if (!scene && v.videoWidth && v.webkitEnterFullscreen) v.webkitEnterFullscreen();
      else wide(true);
    } catch {
      wide(true);
    }
  }
  document.addEventListener('fullscreenchange', syncFullscreen);
  $('#wide').onclick = toggleWide;
  syncFullscreen();
  $('.roles').onclick = (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    const index = +b.dataset.id;
    if (drill) return drill.select?.(null, index-1);
    if (scene && scene.engine.practicing) scene.engine.pick(index ? index-1 : null);
    else setRole(index);
    scene?.engine.refreshRole?.();
  };
  list.onclick = (e) => {
    const b = e.target.closest('button');
    if (b?.dataset.task) scene?.engine.pick(role-1,b.dataset.routeId || b.dataset.task);
    else if (b) go(+b.dataset.i);
  };
  $('#cycleJump').onchange = e => go(Number(e.target.value));
  $('#teach').onclick = () => switchMode(0);
  $('#full').onclick = () => switchMode(1);
  $('#sync').onclick = () => switchMode(1 - mode, true);
  $('#loop').onclick = () => {
    repeat = !repeat;
    desc(true);
    if (repeat && v.paused && !scene?.engine.dead) go(cycleStart());
  };
  $('#prev').onclick = () => move(-1);
  $('#next').onclick = () => move(1);
  const soundLevel = $('#soundLevel'), mute = $('#volume');
  const soundKey = 'wowdaily.replays.sound';
  let lastVolume = 100;
  function setSound(value, save = true) {
    const muted = value === 0;
    if (!muted) lastVolume = value;
    for (const media of [movie, audio]) {
      media.volume = value / 100;
      media.muted = muted || (media === movie && !!filmVoice && !audio.paused && audio.readyState >= 3);
    }
    soundLevel.value = value;
    soundLevel.style.setProperty('--done', value + '%');
    soundLevel.setAttribute('aria-valuetext', value + '%');
    $('#soundValue').textContent = value + '%';
    $('#volume use').setAttribute('href', muted ? '#muteicon' : '#soundicon');
    mute.title = muted ? '取消静音' : '静音';
    mute.setAttribute('aria-label', mute.title);
    if (save) {
      try { localStorage.setItem(soundKey, JSON.stringify({ lastVolume, muted })); } catch {}
    }
  }
  let silent = false;
  try {
    const saved = JSON.parse(localStorage.getItem(soundKey));
    if (Number.isInteger(saved?.lastVolume) && saved.lastVolume > 0 && saved.lastVolume <= 100) {
      lastVolume = saved.lastVolume;
      silent = saved.muted === true;
    }
  } catch {}
  setSound(silent ? 0 : lastVolume, false);
  soundLevel.oninput = () => setSound(soundLevel.valueAsNumber);
  mute.onclick = () => setSound(soundLevel.valueAsNumber ? 0 : lastVolume);
  $('#expand').onclick = expand;
  $('#rate').onchange = (e) => {
    if (savedRate !== null) e.target.value = '1';
    const speed = +e.target.value;
    if (scene && !mode && narration && boss.voices && speed !== v.playbackRate) {
      loadFilm(v.currentTime, playing(), true);
    } else {
      v.playbackRate = speed;
      if (preparing && !mode && narration && boss.voices) selectAudio(mode);
    }
  };
  function onMedia(events, handler) {
    for (const media of [movie, audio]) {
      for (const type of events.split(' ')) {
        media.addEventListener(type, () => {
          if (v === media && source && !source.boot) handler();
        });
      }
    }
  }
  onMedia('ratechange', () => {
    if (savedRate !== null && Math.abs(v.playbackRate - practiceRate) > .0001) v.playbackRate = practiceRate;
  });
  range.oninput = () => {
    if (savedRate !== null || scene?.engine.picking) return clock();
    scene?.engine.navigate();
    ended = false;
    repeat = false;
    v.currentTime = +range.value;
    desc(true);
    clock();
  };
  movie.onclick = audio.onclick = $('.play').onclick = $('#toggle').onclick = toggle;
  onMedia('play', () => {
    if (drill) return v.pause();
    if (!source || v.paused) return;
    if (scene && (scene.engine.dead || scene.engine.picking)) return v.pause();
    source.run = true;
    $('.play').hidden = true;
    $('#toggle use').setAttribute('href', '#pauseicon');
    $('#toggle').setAttribute('aria-label', '暂停');
    if (v.readyState < 3) buffering();
  });
  onMedia('playing', () => {
    if (v.paused || !source) return;
    buffered();
    source.position = null;
    schedule();
  });
  document.addEventListener('visibilitychange', () => {
    if (source) source.position = null;
  });
  onMedia('waiting', () => {
    if (!v.paused) {
      cancelAnimationFrame(raf);
      buffering();
    }
  });
  onMedia('stalled', () => {
    if (v.readyState < 3 && !v.paused) buffering();
  });
  onMedia('seeking', () => { if (v.readyState < 2) buffering(); });
  onMedia('canplay', () => {
    if (!v.seeking && v.readyState >= 3) buffered();
  });
  onMedia('pause', () => {
    if (!v.paused) return;
    if (source && !v.error && v.readyState) {
      source.run = false;
      buffered();
    }
    cancelAnimationFrame(raf);
    showPlay();
  });
  onMedia('ended', () => {
    if (!source || !v.ended || scene?.engine.dead) return;
    source.run = false;
    if (repeat && !mode) {
      v.currentTime = seekStart(cycleStart());
      play();
    } else {
      ended = true;
      $('.play').hidden = false;
    }
  });
  onMedia('error', () => { if (v.error) mediaError(); });
  onMedia('loadedmetadata', () => (v.playbackRate = savedRate === null ? +$('#rate').value : practiceRate));
  onMedia('seeked loadeddata', () => {
    if (source && !v.seeking && v.readyState >= 2) {
      source.loaded = true;
      source.reconnecting = false;
      if (v.paused || v.readyState >= 3) buffered();
    }
    if (!lesson.hidden) syncFrame();
  });
  onMedia('timeupdate', () => { if (!lesson.hidden) syncFrame(); });
  document.addEventListener('keydown', (e) => {
    if (drill || $('#filmOptions').open || lesson.hidden || e.altKey || e.ctrlKey || e.metaKey || e.repeat) return;
    if (e.code === 'Escape' && !document.fullscreenElement && player.classList.contains('wide')) {
      wide(false);
      return;
    }
    if (e.defaultPrevented || host.contains(e.target) ||
        (scene && !boss.logScene && ['KeyW', 'KeyF', 'Space', 'ArrowLeft', 'ArrowRight'].includes(e.code))) return;
    if (!e.target.closest('.portal-header') && !['INPUT', 'SELECT'].includes(e.target.tagName)) {
      if (e.code === 'KeyW') return toggleWide();
      if (e.code === 'KeyF') return expand();
    }
    if (e.target.closest('.portal-header') || ['INPUT', 'SELECT', 'BUTTON', 'A'].includes(e.target.tagName))
      return;
    if (e.code === 'Space') {
      e.preventDefault();
      toggle();
    }
    if (e.code === 'ArrowRight') move(1);
    if (e.code === 'ArrowLeft') move(-1);
  });
  if (!groups.length) {
    $('#home').hidden = true;
    const empty = document.createElement('p');
    empty.textContent = '暂时没有可用的团本录像';
    root.append(empty);
    return;
  }
  season.replaceChildren(...[defaultSeason, ...Array.from(seasons.keys()).filter(s => s !== defaultSeason)].map(name => new Option(name, name)));
  if (document.readyState === 'complete') route();
  else window.addEventListener('DOMContentLoaded', route, { once: true });
})();
