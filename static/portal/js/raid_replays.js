(() => {
  'use strict';
  const catalog = JSON.parse(document.getElementById('raid-guide-data').textContent);
  const root = document.querySelector('.raid-guide');
  const $ = (s) => root.querySelector(s),
    v = $('video'),
    list = $('#list'),
    range = $('#seek');
  const raid = $('#raid'),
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
    seen = false,
    raf = 0,
    lastPaint = -1,
    ended = false;
  const row = () => boss.rows[idx],
    begin = (i) => (mode ? boss.rows[i].s : boss.rows[i].a);
  const escapeText = (value) =>
    String(value).replace(
      /[&<>"]/g,
      (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch],
    );
  const setBtn = (el, state) => $(el).setAttribute('aria-pressed', state);
  v.controls = false;
  function selectGroup(raidKey, level) {
    const available = groups.filter((g) => g.raid === raidKey);
    const next = available.find((g) => g.difficulty === level) || available[0] || groups[0];
    if (current === next) return;
    current = next;
    raid.value = current.raid;
    difficulty.replaceChildren(
      ...groups.filter((g) => g.raid === current.raid).map((g) => new Option(g.level, g.difficulty)),
    );
    difficulty.value = current.difficulty;
    bosses = current.bosses;
    role = 0;
    previous = 0;
    originButton = null;
    search.value = '';
    const hasTeaching = bosses.some((b) => b.films.lesson);
    $('#scope').hidden = !hasTeaching;
    $('.index-sheet').classList.toggle('full-only', !hasTeaching);
    $('#location').textContent = current.name + ' · ' + current.level;
  }
  function link(clip, chapter) {
    const params = new URLSearchParams({ raid: current.raid, difficulty: current.difficulty });
    if (clip) {
      params.set('boss', clip.k);
      params.set('chapter', chapter);
    }
    return '#' + params.toString();
  }
  function roleChips() {
    $('.roles').hidden = !boss.films.lesson;
    $('.roles').innerHTML = roles
      .map((n, i) => '<button data-id="' + i + '" aria-pressed="' + (role === i) + '">' + n + '</button>')
      .join('');
    $('.counter').textContent =
      allowed.length +
      ' 段 · ' +
      fmt(mode ? boss.times[1] : allowed.reduce((q, i) => q + boss.rows[i].b - boss.rows[i].a, 0));
    $('#lesson h2').textContent = mode ? '全程定位' : '分段讲解';
  }
  function contents() {
    allowed = boss.rows.map((r, i) => i).filter((i) => !role || boss.rows[i].acts[role - 1]);
    roleChips();
    let prev = '',
      html = '';
    for (let i of allowed) {
      let r = boss.rows[i];
      if (r.phase && r.phase !== prev) {
        prev = r.phase;
        html += '<div class="phase">' + escapeText(r.phase) + '</div>';
      }
      html +=
        '<button class="chapter" data-i="' +
        i +
        '"><time>' +
        fmt(begin(i)) +
        '</time><span class="txt"><strong>' +
        escapeText(r.tip) +
        '</strong>' +
        (r.role ? '<small>' + escapeText(r.skill) + ' · ' + escapeText(r.role) + '</small>' : '') +
        '</span><svg><use href="#playicon"/></svg></button>';
    }
    list.innerHTML = html;
    lastPaint = -1;
  }
  function desc(force = false) {
    const r = row(),
      between = mode && (v.currentTime < r.s - 0.06 || v.currentTime >= r.e + 0.06);
    const key = idx + ' ' + between;
    if (!force && lastPaint === key) return;
    lastPaint = key;
    for (let el of list.querySelectorAll('button')) {
      const active = +el.dataset.i === idx && !between;
      el.setAttribute('aria-current', active);
      if (active) {
        if (
          el.offsetTop + el.offsetHeight > list.scrollTop + list.clientHeight - 5 ||
          el.offsetTop < list.scrollTop
        )
          list.scrollTop = el.offsetTop - 40;
      }
    }
    $('#context').textContent =
      (between && boss.films.lesson ? '关联讲解 · ' : '') + [r.phase, r.skill].filter(Boolean).join(' / ');
    $('#say').textContent = r.say;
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
    $('#sync').textContent = mode ? '看讲解 ' + fmt(r.a) : '看全程 ' + fmt(r.s);
    $('#prev').disabled = savedRate !== null || !allowed.some((i) => begin(i) < (between ? v.currentTime : begin(idx)) - 0.01);
    $('#next').disabled = savedRate !== null || !allowed.some((i) => begin(i) > (between ? v.currentTime : begin(idx)) + 0.01);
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
    if (scene?.engine.dead || scene?.engine.picking || (savedRate !== null && v.ended)) return;
    if (ended || v.ended) {
      ended = false;
      go(mode ? 0 : allowed[0], false);
      if (mode) v.currentTime = 0;
    }
    const request = source;
    request.run = true;
    if (scene && !scene.ready) {
      $('#toggle use').setAttribute('href', '#pauseicon');
      $('#toggle').setAttribute('aria-label', '取消自动播放');
      return;
    }
    v.play().catch((e) => {
      if (source !== request || e.name === 'AbortError') return;
      if (scene && e.name === 'NotSupportedError') return fallback(scene, '实时音频不可用');
      request.run = false;
      showPlay();
      $('.play').hidden = false;
    });
  }
  function markChapter() {
    const fragment = link(boss, mode ? 'full-' + idx : idx);
    if (location.hash !== fragment) history.replaceState(history.state, '', fragment);
  }
  function go(i, run = true) {
    if (savedRate !== null || scene?.engine.picking) return;
    scene?.engine.navigate();
    idx = i;
    ended = false;
    markChapter();
    v.currentTime = begin(idx);
    syncScene();
    desc(true);
    clock();
    if (run) play();
  }
  function move(dir) {
    const t = mode ? v.currentTime : begin(idx);
    let j =
      dir > 0 ? allowed.find((i) => begin(i) > t + 0.01) : allowed.findLast((i) => begin(i) < t - 0.01);
    if (mode && dir < 0 && v.currentTime >= row().s && v.currentTime < row().e)
      j = allowed.findLast((i) => i < idx);
    if (j !== undefined) go(j);
  }
  function syncFrame() {
    if (scene?.engine.dead || v.readyState === 0 || v.seeking) return;
    const t = v.currentTime;
    if (!mode && !v.paused && repeat && t >= row().b - 0.003) {
      go(idx, false);
      return;
    }
    let now = mode
      ? Math.max(
          0,
          boss.rows.findLastIndex((r) => r.s <= t + 0.001),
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
  function schedule() {
    cancelAnimationFrame(raf);
    if (!v.paused) {
      syncFrame();
      raf = requestAnimationFrame(schedule);
    }
  }
  const host = $('#raidScene');
  let scene = null, source = null, savedRate = null, statusTimer;

  function notice(message = '') {
    clearTimeout(statusTimer);
    $('#sceneStatus').textContent = message;
    $('#sceneStatus').hidden = !message;
    if (message && !scene) statusTimer = setTimeout(() => notice(), 5500);
  }

  let practiceRate = 1;
  function training(active, speed = 1) {
    if (active === (savedRate !== null) && speed === practiceRate) return;
    practiceRate = speed;
    const rate = $('#rate');
    if (active && savedRate === null) savedRate = rate.value;
    rate.value = active ? '1' : savedRate;
    if (!active) savedRate = null;
    v.playbackRate = active ? practiceRate : +rate.value;
    for (const el of [range, rate, $('#prev'), $('#next'), $('#loop')]) el.disabled = active;
    list.inert = active;
    $('.roles').inert = active;
    if (!active) desc(true);
  }
  function destroyScene() {
    training(false);
    const old = scene;
    scene = null;
    if (!old) return;
    clearTimeout(old.timer);
    try { old.engine?.destroy(); } catch { /* 即使引擎清理失败也恢复视频 */ }
    host.replaceChildren();
    host.hidden = true;
    v.style.visibility = '';
    notice();
  }

  function switchView(live, reason = '') {
    const t = v.currentTime, run = playing();
    if (!live) destroyScene();
    notice();
    loadFilm(t, run && !live, live);
    if (reason) notice(reason + '，已切换到视频');
  }

  function fallback(owner, reason) {
    if (owner && owner === scene) switchView(false, reason || '实时画面不可用');
  }

  function syncScene() {
    const owner = scene;
    if (!owner) return;
    try { owner.engine.sync(mode, idx); }
    catch { fallback(owner, '场景同步失败'); }
  }

  function mountScene() {
    const owner = { ready: false };
    scene = owner;
    host.hidden = false;
    v.style.visibility = 'hidden';
    notice('正在加载实时场景…');
    const fail = (reason) => queueMicrotask(() => fallback(owner, reason));
    try {
      owner.engine = window.WowRaid3D.mount(host, {
        boss, difficulty: current.difficulty, media: v, onFailure: fail,
        onTraining: training,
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
      owner.timer = setTimeout(() => fallback(owner, '场景加载超时'), 30000);
      owner.engine.ready.then(() => {
        if (scene !== owner) return;
        clearTimeout(owner.timer);
        owner.ready = true;
        notice();
        syncScene();
        if (scene !== owner) return;
        if (source.run) play();
        else $('.play').hidden = seen;
      }, () => fail('场景加载失败'));
    } catch {
      fail('实时模块未就绪');
    }
  }

  // 场景加载期间保留播放意图，切换音轨时只认最新一次请求。
  function playing() {
    return !v.paused || !!source?.run;
  }
  $('#liveView').onclick = () => {
    if (scene) return;
    v.pause();
    if (!mode) {
      const r = row();
      const fraction = (v.currentTime - r.a - r.h) / (r.b - r.a - r.h - 1 / 30);
      const at = r.s + (r.e - r.s) * Math.min(1, Math.max(0, fraction));
      mode = 1;
      repeat = false;
      markChapter();
      loadFilm(at, false, true);
    } else switchView(true);
  };
  $('#filmView').onclick = () => {
    if (scene) switchView(false);
  };
  function loadFilm(t = 0, run = false, live = !!scene) {
    scene?.engine.navigate();
    v.pause();
    showPlay();
    ended = false;
    $('#err').style.display = 'none';
    setBtn('#teach', !mode);
    setBtn('#full', !!mode);
    seen = t > 0;
    $('.play').hidden = seen;
    range.max = boss.times[mode];
    $('#length').textContent = ' / ' + fmt(boss.times[mode]);
    voiceState();
    const variant = mode ? 'full' : !narration && boss.films.quiet ? 'quiet' : 'lesson';
    if (live && !scene && typeof window.WowRaid3D?.mount !== 'function') {
      live = false;
      notice('实时模块未就绪，已切换到视频');
    }
    const request = { run, live };
    source = request;
    $('#teach').disabled = $('#sync').disabled = live;
    setBtn('#liveView', live);
    setBtn('#filmView', !live);
    v.src = (live ? boss.live : boss.films)[variant];
    v.currentTime = t;
    v.playbackRate = Number($('#rate').value);
    if (live && !scene) mountScene();
    syncScene();
    if (request !== source) return;
    if (scene && !scene.ready) $('.play').hidden = true;
    contents();
    desc(true);
    clock();
    if (run) play();
  }
  // 教学有起始停帧和慢放，在两种片源之间按当前机制区间映射时间。
  function switchMode(to, chapter = false) {
    if (scene || to === mode || !boss.films.lesson) return;
    const r = row(),
      t = v.currentTime,
      run = playing();
    let at;
    if (to)
      at = chapter
        ? r.s
        : t === 0
          ? r.s
          : r.s + (r.e - r.s) * Math.min(1, Math.max(0, (t - r.a - r.h) / (r.b - r.a - r.h - 1 / 30)));
    else {
      if (!allowed.includes(idx)) idx = allowed.find((i) => i >= idx) ?? allowed.at(-1);
      const b = row();
      at =
        chapter || t <= b.s || t >= b.e
          ? b.a
          : b.a + b.h + ((b.b - b.a - b.h - 1 / 30) * (t - b.s)) / (b.e - b.s);
    }
    mode = to;
    repeat = false;
    markChapter();
    loadFilm(at, run || chapter);
  }
  // 目录的短标题、默认展示顺序与搜索别名均随章节维护。
  const home = $('#home'),
    lesson = $('#lesson'),
    search = $('#search');
  const glyph =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path stroke="none" fill="currentColor" d="M10 7.5 17 12l-7 4.5z"/></svg>';
  let narration = true,
    previous = 0,
    originButton = null;
  try {
    narration = localStorage.getItem('wowdaily.replays.narration') !== 'off';
  } catch {}
  const order = (n) =>
    bosses[n].rows.map((r, i) => i).filter((i) => !role || bosses[n].rows[i].acts[role - 1]);
  function renderBoard() {
    $('#scope').innerHTML = roles
      .map(
        (name, i) =>
          '<button aria-pressed="' + (role === i) + '" data-role="' + i + '">' + name + '</button>',
      )
      .join('');
    const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
    let total = 0,
      matched = 0,
      html = '';
    bosses.forEach((boss, n) => {
      const options = order(n);
      const terms = words
        .flatMap((w) => w.replace(boss.label, '').split(/\s+/))
        .filter((w) => w && !boss.label.includes(w) && w !== boss.num);
      const shown = options.filter((i) => {
        const r = boss.rows[i],
          s = [r.short, r.aliases, r.tip, r.skill, r.phase, r.say, r.role, ...r.acts].join(' ');
        return terms.every((w) => s.toLowerCase().includes(w));
      });
      if (!shown.length) return;
      total += shown.length;
      matched++;
      const ranked = [...shown].sort(
        (a, b) => Number(boss.rows[b].featured) - Number(boss.rows[a].featured),
      );
      const entry = terms.length ? shown[0] : options[0];
      const short = terms.length
        ? shown
        : ranked.slice(0, matchMedia('(min-width: 1300px)').matches ? 5 : 3).sort((x, y) => x - y);
      const points = short
        .map(
          (i) =>
            '<button data-index="' +
            i +
            '" title="' +
            escapeText(boss.rows[i].skill) +
            ' · ' +
            fmt(boss.films.lesson ? boss.rows[i].a : boss.rows[i].s) +
            '">' +
            escapeText(boss.rows[i].short) +
            '</button>',
        )
        .join('<i></i>');
      const duration = boss.films.lesson
        ? options.reduce((s, i) => s + boss.rows[i].b - boss.rows[i].a, 0)
        : 0;
      html +=
        '<div class="entry" data-boss="' +
        n +
        '" data-first="' +
        entry +
        '">' +
        '<button class="whom" aria-label="查看' +
        escapeText(boss.label) +
        '"><small>' +
        escapeText(boss.num) +
        '</small><strong>' +
        escapeText(boss.label) +
        '</strong></button>' +
        '<div class="focus">' +
        points +
        '</div>' +
        (boss.films.lesson
          ? '<button class="learn" title="播放当前职责的整套教学" data-index="' +
            options[0] +
            '" aria-label="播放' +
            escapeText(boss.label) +
            '教学"><span>' +
            options.length +
            ' 段</span>' +
            glyph +
            '<time>' +
            fmt(duration) +
            '</time></button>'
          : '<span class="no-lesson">仅全程</span>') +
        '<button class="long" data-film="1" aria-label="播放' +
        escapeText(boss.label) +
        '完整录像">' +
        glyph +
        '<time>' +
        fmt(boss.times[1]) +
        '</time></button>' +
        '<button class="jump" aria-label="进入' +
        escapeText(boss.label) +
        '详情"><svg viewBox="0 0 24 24"><path d="m9 5 7 7-7 7"/></svg></button></div>';
    });
    $('.titles span:nth-child(2)').textContent = words.length ? '匹配机制' : '重点机制';
    $('.titles span:nth-child(3)').textContent = role ? '职责教学' : '教学';
    $('#totals').textContent =
      matched +
      ' 个首领 · ' +
      total +
      (words.length ? ' 处匹配' : $('#scope').hidden ? ' 个时间点' : ' 段讲解');
    $('#directory').innerHTML = html;
    $('#empty').hidden = !!matched;
  }
  function choose(n, full = 0, step = null, playNow = false) {
    home.hidden = true;
    lesson.hidden = false;
    destroyScene();
    boss = bosses[n];
    $('#renderMode').hidden = !boss.live;
    if (!scene) notice();
    const teaching = !!boss.films.lesson;
    mode = teaching ? full : 1;
    repeat = false;
    if (!teaching) role = 0;
    $('.mode').hidden = $('#loop').hidden = $('#sync').hidden = $('#narrator').hidden = !teaching;
    $('.assignments h3').textContent = teaching ? '职责分工' : '观察要点';
    $('#duties').hidden = !teaching;
    $('#note').textContent = boss.note || '';
    $('#bossName').textContent = boss.label;
    for (const key of ['log', 'guide']) {
      const ref = $('#' + key);
      ref.hidden = !boss[key];
      if (boss[key]) ref.href = boss[key];
    }
    document.title = boss.label + ' · ' + $('#location').textContent + ' · WowDaily';
    v.setAttribute('aria-label', boss.label + ' 战斗复盘');
    const options = order(n);
    idx = options.includes(step) ? step : mode ? 0 : options[0];
    list.scrollTop = 0;
    loadFilm(mode && step === null ? 0 : begin(idx), playNow, false);
    window.scrollTo(0, 0);
  }
  function toBoard() {
    wide(false);
    if (document.fullscreenElement === player) document.exitFullscreen();
    v.pause();
    source = null;
    destroyScene();
    lesson.hidden = true;
    home.hidden = false;
    if (v.hasAttribute('src')) {
      v.removeAttribute('src');
      v.load();
    }
    document.title = $('#location').textContent + ' · 团本回放攻略 · WowDaily';
    renderBoard();
    window.scrollTo(0, previous);
    if (originButton !== null)
      root.querySelector('[data-boss="' + originButton + '"] .whom')?.focus({ preventScroll: true });
  }
  function route() {
    const params = new URLSearchParams(location.hash.slice(1));
    selectGroup(params.get('raid'), params.get('difficulty'));
    const ok =
      (!params.has('raid') || params.get('raid') === current.raid) &&
      (!params.has('difficulty') || params.get('difficulty') === current.difficulty);
    const pos = ok ? bosses.findIndex((b) => String(b.k) === params.get('boss')) : -1;
    if (pos < 0) {
      toBoard();
      return;
    }
    const cue = params.get('chapter');
    const full = cue === 'all' || cue?.startsWith('full-');
    const step = cue === null || cue === 'all' ? null : Number(cue.replace(/^full-/, ''));
    choose(pos, Number(full), step);
  }
  function changeFilter() {
    selectGroup(raid.value, difficulty.value);
    history.replaceState(null, '', link());
    toBoard();
  }
  raid.onchange = difficulty.onchange = changeFilter;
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
  matchMedia('(min-width: 1300px)').addEventListener('change', () => {
    if (!home.hidden) renderBoard();
  });
  $('#reset').onclick = () => {
    search.value = '';
    role = 0;
    renderBoard();
    search.focus();
  };
  $('#directory').onclick = (e) => {
    const item = e.target.closest('.entry');
    if (!item) return;
    const el = e.target.closest('button'),
      n = +item.dataset.boss,
      full = Number(el?.dataset.film === '1');
    const step =
      full || (!bosses[n].films.lesson && el?.dataset.index === undefined)
        ? null
        : Number(el?.dataset.index ?? item.dataset.first);
    previous = scrollY;
    originButton = n;
    const fragment = link(
      bosses[n],
      step === null ? 'all' : bosses[n].films.lesson ? step : 'full-' + step,
    );
    history.pushState({ fromList: true }, '', fragment);
    choose(n, full, step, !!(full || el?.dataset.index !== undefined));
  };
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
  $('#back').onclick = () => {
    if (history.state?.fromList) history.back();
    else {
      history.replaceState(null, '', link());
      toBoard();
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
      if (scene && !scene.ready) {
        showPlay();
        $('.play').hidden = false;
      }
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
    if (b) setRole(+b.dataset.id);
  };
  list.onclick = (e) => {
    const b = e.target.closest('button');
    if (b) go(+b.dataset.i);
  };
  $('#teach').onclick = () => switchMode(0);
  $('#full').onclick = () => switchMode(1);
  $('#sync').onclick = () => switchMode(1 - mode, true);
  $('#loop').onclick = () => {
    repeat = !repeat;
    desc(true);
    if (repeat && v.paused && !scene?.engine.dead) go(idx);
  };
  $('#prev').onclick = () => move(-1);
  $('#next').onclick = () => move(1);
  $('#volume').onclick = () => {
    v.muted = !v.muted;
    $('#volume use').setAttribute('href', v.muted ? '#muteicon' : '#soundicon');
    $('#volume').setAttribute('aria-label', v.muted ? '取消静音' : '静音');
  };
  $('#expand').onclick = expand;
  $('#rate').onchange = (e) => {
    if (savedRate !== null) e.target.value = '1';
    v.playbackRate = +e.target.value;
  };
  v.onratechange = () => {
    if (savedRate !== null && Math.abs(v.playbackRate - practiceRate) > .0001) v.playbackRate = practiceRate;
  };
  range.oninput = () => {
    if (savedRate !== null || scene?.engine.picking) return clock();
    scene?.engine.navigate();
    ended = false;
    repeat = false;
    v.currentTime = +range.value;
    desc(true);
    clock();
  };
  v.onclick = $('.play').onclick = $('#toggle').onclick = toggle;
  v.onplay = () => {
    if (!source || v.paused) return;
    if (scene && (!scene.ready || scene.engine.dead || scene.engine.picking)) return v.pause();
    source.run = true;
    seen = true;
    $('.play').hidden = true;
    $('#toggle use').setAttribute('href', '#pauseicon');
    $('#toggle').setAttribute('aria-label', '暂停');
    schedule();
  };
  v.onpause = () => {
    if (!v.paused || (scene && !scene.ready && source.run)) return;
    if (source && !v.error && v.readyState && (!scene || scene.ready)) source.run = false;
    cancelAnimationFrame(raf);
    showPlay();
  };
  v.onended = () => {
    if (!source || !v.ended || scene?.engine.dead) return;
    source.run = false;
    if (repeat && !mode) {
      v.currentTime = row().a;
      play();
    } else {
      ended = true;
      $('.play').hidden = false;
    }
  };
  v.onerror = () => {
    if (!source || !v.error) return;
    if (source.live) return fallback(scene, '实时音频加载失败');
    $('#err').style.display = 'block';
  };
  v.onloadedmetadata = () => (v.playbackRate = +$('#rate').value);
  v.onseeked =
    v.onloadeddata =
    v.ontimeupdate =
      () => {
        if (!lesson.hidden) syncFrame();
      };
  document.addEventListener('keydown', (e) => {
    if (lesson.hidden || e.altKey || e.ctrlKey || e.metaKey || e.repeat) return;
    if (e.code === 'Escape' && !document.fullscreenElement && player.classList.contains('wide')) {
      wide(false);
      return;
    }
    if (e.defaultPrevented || host.contains(e.target) ||
        (scene && ['KeyW', 'KeyF', 'Space', 'ArrowLeft', 'ArrowRight'].includes(e.code))) return;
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
  const raids = new Map(groups.map((g) => [g.raid, g.name]));
  raid.replaceChildren(...Array.from(raids, ([key, name]) => new Option(name, key)));
  if (document.readyState === 'complete') route();
  else window.addEventListener('DOMContentLoaded', route, { once: true });
})();
