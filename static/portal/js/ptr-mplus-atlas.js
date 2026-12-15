(() => {
    const root = document.querySelector('[data-atlas]');
    if (!root) return;
    const data = JSON.parse(document.querySelector('#ptr-atlas-data').textContent);
    const at = (name) => root.querySelector('[data-' + name + ']');
    const units = new Map(data.units.map(unit => [unit.id, unit]));
    const imageURL = (digest) => digest && root.dataset.assetUrl.replace(/0{64}(?=\.webp$)/, digest);
    const label = {
        boss: '首领', enemy: '非首领', summon: '召唤物', unknown: '未知', confirmed: '实战配对可反',
        blocked: '客户端禁止反射', candidate: '反射候选', conflict: '来源冲突',
        dot: '持续伤害', area_periodic: '范围周期伤害', periodic_unknown: '周期伤害目标待核',
        hot: '周期治疗', heal: '治疗', direct_damage: '直接伤害', aura: '光环',
        remove_aura: '驱散效果', trigger: '触发', interrupt_cast: '打断效果', knockback: '击退',
        interrupt: '打断', dispel: '被驱散', dispel_cast: '施放驱散', begincast: '开始施法',
        cast: '完成施法', damage: '伤害', applybuff: '施加增益', applydebuff: '施加减益', aoe: '范围伤害',
        client: '客户端', translation: '暂译', wcl: 'WCL',
    };
    const logTypes = ['interrupt', 'dispel', 'dispel_cast', 'begincast', 'cast', 'damage', 'applydebuff', 'applybuff', 'heal', 'summon', 'aoe'];
    const date = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' });
    const runDate = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    const filters = ['search', 'role', 'effect', 'dispel', 'school', 'reflect'];
    const params = new URLSearchParams(location.search);
    const runKey = (run) => run.code + '-' + run.fight;
    const selectedIndex = data.runs.findIndex(run => runKey(run) === params.get('run'));
    const state = {
        mode: selectedIndex >= 0 ? 'review' : 'catalog', run: selectedIndex >= 0 ? selectedIndex : data.runs.length - 1,
        wave: params.get('wave') || '', floor: data.floors[0]?.id, zoom: 0, selection: null,
        npcs: new Set((params.get('npc') || '').split(',').map(Number).filter(id => units.has(id))),
        review: null, loading: false, error: '',
    };
    const runLabel = (run) => runDate.format(new Date(run.started_at)) + ' · +' + run.level + ' · #' + run.fight;
    const period = (run) => run.before_release ? '发布前历史观察' : '构建未核实';
    const runLink = (run, from, to) => {
        let link = 'https://www.warcraftlogs.com/reports/' + encodeURIComponent(run.code) + '#fight=' + run.fight;
        if (from != null && to > from) link += '&start=' + from + '&end=' + to;
        return link;
    };
    const timestamp = (seconds) => Math.floor(seconds / 60) + ':' + String(Math.floor(seconds % 60)).padStart(2, '0');
    const normalized = (value) => String(value ?? '').trim().toLocaleLowerCase();
    const meta = (id) => data.spells[id] || {};
    const spellName = (spell) => meta(spell.id).name || spell.original || '技能 #' + spell.id;
    const scopedRun = () => data.runs[state.run];
    const selectedWave = () => state.review?.waves.find(wave => String(wave.id) === state.wave);
    const currentWaveUnits = () => state.wave === 'outside' ? state.review?.unassigned : selectedWave()?.units;

    function node(tag, cls, text) {
        const result = document.createElement(tag);
        if (cls) result.className = cls;
        if (text != null) result.textContent = text;
        return result;
    }

    function button(cls, text, activate) {
        const result = node('button', cls, text);
        result.type = 'button';
        result.addEventListener('click', activate);
        return result;
    }

    function link(title, url) {
        const result = node('a', '', title);
        result.href = url;
        result.target = '_blank';
        result.rel = 'noopener noreferrer';
        return result;
    }

    function options(select, rows, selected) {
        select.replaceChildren(...rows.map(([value, title]) => {
            const option = node('option', '', title);
            option.value = value;
            return option;
        }));
        if (selected != null) select.value = selected;
        select.disabled = rows.length < 2;
    }

    function tag(text, cls = '') {
        return node('span', 'atlas-tag ' + cls, text);
    }

    function icon(info) {
        const box = node('span', 'atlas-icon');
        const source = imageURL(info.icon);
        if (source) {
            const image = node('img');
            image.alt = '';
            image.loading = 'lazy';
            image.src = source;
            box.append(image);
        } else {
            box.textContent = '·';
            box.setAttribute('aria-hidden', 'true');
        }
        return box;
    }

    function updateURL() {
        const url = new URL(location.href);
        const set = (key, value) => value ? url.searchParams.set(key, value) : url.searchParams.delete(key);
        set('run', state.mode === 'review' && scopedRun() ? runKey(scopedRun()) : '');
        set('wave', state.mode === 'review' ? state.wave : '');
        for (const id of filters) set(id === 'search' ? 'q' : id, at(id).value);
        set('npc', Array.from(state.npcs).join(','));
        history.replaceState(null, '', url);
    }

    function chooseFloor(points) {
        if (!points.length || points.some(point => point[0] === state.floor)) return;
        state.floor = points[0][0];
    }

    const reviewCache = new Map();
    let requestId = 0;
    async function loadRun(preferred = '') {
        const run = scopedRun();
        if (!run) return;
        const request = ++requestId;
        const key = runKey(run);
        state.review = null;
        state.loading = true;
        state.error = '';
        state.wave = preferred || '';
        state.selection = null;
        render();
        try {
            if (!reviewCache.has(key)) {
                const url = new URL(location.href);
                url.searchParams.set('review', key);
                const response = await fetch(url, { headers: { Accept: 'application/json' } });
                if (!response.ok) throw Error(response.status);
                reviewCache.set(key, await response.json());
            }
            if (request !== requestId) return;
            const payload = reviewCache.get(key);
            state.review = { waves: [], unassigned: [], ...payload };
            const valid = ['all', 'outside', ...state.review.waves.map(wave => String(wave.id))];
            state.wave = valid.includes(preferred) ? preferred
                : String(state.review.waves.find(wave => wave.units.length)?.id ?? 'all');
            chooseFloor(selectedWave()?.units.flatMap(entry => entry.points) || []);
        } catch {
            if (request !== requestId) return;
            state.error = '无法加载该场次，请重新选择场次或切回全副本。';
        }
        state.loading = false;
        updateURL();
        render();
    }

    function switchWave(value) {
        state.wave = String(value);
        state.selection = null;
        chooseFloor(selectedWave()?.units.flatMap(entry => entry.points) || []);
        updateURL();
        render();
    }

    function toggleNPC(id) {
        if (state.npcs.has(id)) state.npcs.delete(id);
        else state.npcs.add(id);
        state.selection = null;
        updateURL();
        render();
    }

    function sourceEntries() {
        if (state.mode === 'catalog') return data.units;
        if (state.loading || state.error) return [];
        const waveUnits = currentWaveUnits();
        if (waveUnits) {
            return waveUnits.flatMap(entry => {
                const unit = units.get(entry.id);
                if (!unit) return [];
                const spells = entry.spells.map(spell => ({
                    ...spell,
                    evidence: [{ run: state.run, types: spell.types, first: spell.first, examples: spell.examples }],
                }));
                return [{ ...unit, points: entry.points.map(([floor, x, y, second]) => [floor, x, y, state.run, second]), spells }];
            });
        }
        return data.units.filter(unit => unit.runs.includes(state.run)).map(unit => ({
            ...unit,
            points: unit.points.filter(point => point[3] === state.run),
            spells: unit.spells.flatMap(spell => {
                const evidence = spell.evidence.find(item => item.run === state.run);
                return evidence ? [{ ...spell, evidence: [evidence], types: evidence.types }] : [];
            }),
        }));
    }

    function reflection(id, unit) {
        const proof = data.reflection.find(evidence => evidence.npc === unit.id && evidence.spell === id &&
            (state.mode === 'catalog' || (scopedRun()?.code === evidence.code && scopedRun().fight === evidence.fight)));
        let pairs = state.mode === 'review' && state.wave === 'outside' ? [] : proof?.pairs ?? [];
        const wave = selectedWave();
        if (wave && state.review) {
            pairs = pairs.filter(pair => {
                const offset = pair[0] - state.review.start_ms;
                return wave.start <= offset && offset < wave.end;
            });
        }
        const valid = pairs.length ? { ...proof, pairs } : null;
        const candidate = state.review?.reflection_candidates?.find(entry => entry.npc === unit.id && entry.spell === id);
        const candidatePairs = candidate?.pairs.filter(pair => !wave ||
            (wave.start <= pair[0] - state.review.start_ms && pair[0] - state.review.start_ms < wave.end)) || [];
        if (valid?.state === 'confirmed' && meta(id).no_reflection) return { ...valid, state: 'conflict' };
        if (meta(id).no_reflection) return { state: 'blocked', source: 'DB2 SpellMisc ' + meta(id).spell_misc_id + ' · Attributes_1 的 0x80 禁止反射位' };
        if (valid) return valid;
        if (state.mode === 'review' && state.wave !== 'outside' && candidatePairs.length) {
            return { state: 'candidate', pairs: candidatePairs, source: 'WCL 定向施法与 23920 返伤时序配对，待复核',
                code: scopedRun().code, fight: scopedRun().fight };
        }
        return { state: 'unknown', source: '这个查询范围暂无可确认的法反证据' };
    }

    function matches(spell, unit) {
        const query = normalized(at('search').value).replace(/^#/, '');
        const ids = [spell.id, ...new Set((meta(spell.id).effects || []).map(effect => effect.trigger).filter(id => id && id !== spell.id))];
        return ids.find(id => {
            const info = meta(id);
            const text = [id, unit.id, unit.name, unit.original, info.name, info.original, info.description, info.mechanic,
                spell.id, spellName(spell), spell.original].some(value => normalized(value).includes(query));
            if (!text || (at('school').value && !info.school?.includes(at('school').value))) return false;
            const dispel = at('dispel').value;
            const effect = at('effect').value;
            if (dispel && info.dispel !== dispel) return false;
            if (effect) {
                const client = info.effects?.some(item => item.kind === effect ||
                    (effect === 'aura' && ['dot', 'hot', 'area_periodic', 'periodic_unknown'].includes(item.kind)));
                const observed = id === spell.id && (
                    (effect === 'cast' && (spell.types.cast || spell.types.begincast)) ||
                    (['interrupt', 'heal', 'summon'].includes(effect) && spell.types[effect])
                );
                const bleed = effect === 'bleed' && info.bleed;
                if (!client && !observed && !bleed) return false;
            }
            const reflect = at('reflect').value;
            return !reflect || (id === spell.id && reflection(id, unit).state === reflect);
        });
    }

    function availableRows() {
        const candidates = sourceEntries();
        const role = at('role').value;
        const rows = [];
        for (const unit of candidates) {
            if ((state.npcs.size && !state.npcs.has(unit.id)) || (role && unit.role !== role)) continue;
            for (const spell of unit.spells) {
                const matched = matches(spell, unit);
                if (matched) rows.push({ unit, spell, matched });
            }
        }
        return rows.sort((a, b) => (b.spell.types.interrupt || 0) - (a.spell.types.interrupt || 0) ||
            a.unit.name.localeCompare(b.unit.name, 'zh') || a.spell.id - b.spell.id);
    }

    function measurements(info) {
        const values = [];
        if (info.cast != null) values.push(info.cast ? (info.cast / 1000) + ' 秒施法' : '瞬发字段');
        if (info.school?.length) values.push(info.school.join(' / '));
        if (info.range?.includes(50000)) values.push('任意地点范围字段');
        else if (info.range?.length) values.push(info.range.join(' / ') + ' 码距离');
        if (info.radius?.length) values.push(info.radius.join(' / ') + ' 码半径');
        return values;
    }

    function renderRows(rows) {
        const destination = at('list');
        at('results').textContent = rows.length + ' 条技能 · ' + new Set(rows.map(row => row.unit.id)).size + ' 种施法单位';
        const result = document.createDocumentFragment();
        if (!rows.length) {
            let message = '当前范围没有匹配的技能。';
            if (state.loading) message = '正在读取该场次…';
            else if (state.error) message = state.error;
            result.append(node('p', 'atlas-empty', message));
        }
        for (const row of rows) {
            const { unit, spell, matched } = row;
            const info = meta(matched);
            const same = state.selection?.unit.id === unit.id && state.selection?.spell.id === spell.id;
            const item = button('atlas-skill', '', () => {
                state.selection = row;
                renderRows(rows);
                renderDetail();
                const detail = at('detail').querySelector('h2');
                detail.focus({ preventScroll: true });
                const top = detail.getBoundingClientRect().top;
                if (top < 120 || top > innerHeight - 110) detail.scrollIntoView({ block: 'start' });
            });
            item.dataset.spellId = spell.id;
            item.dataset.npcId = unit.id;
            item.setAttribute('aria-pressed', String(same));
            const name = node('span', 'atlas-skill-name');
            name.append(node('strong', '', spellName(spell)), node('small', '', unit.name + ' · #' + spell.id));
            const copy = node('span', 'atlas-skill-effect');
            copy.append(node('span', 'atlas-summary', (matched !== spell.id ? '触发 ' + (info.name || '#' + matched) + ' · ' : '') +
                (info.description || meta(spell.id).description || '暂无客户端说明')));
            const details = measurements(meta(spell.id)).slice(0, 2);
            if (details.length) copy.append(node('small', '', details.join(' · ')));
            const badges = node('span', 'atlas-skill-actions');
            if (spell.types.interrupt) badges.append(tag('打断 ' + spell.types.interrupt, 'atlas-good'));
            if (info.effects?.some(effect => effect.kind === 'dot')) badges.append(tag('DoT', 'atlas-dot-tag'));
            if (info.dispel) badges.append(tag(info.dispel, 'atlas-dispel'));
            if (info.bleed) badges.append(tag('流血'));
            const behavior = reflection(spell.id, unit);
            if (behavior.state !== 'unknown' || at('reflect').value) {
                badges.append(tag(label[behavior.state], behavior.state === 'confirmed' ? 'atlas-good' : ''));
            }
            if (unit.journal) badges.append(tag('手册'));
            item.append(icon(meta(spell.id)), name, copy, badges);
            result.append(item);
        }
        destination.replaceChildren(result);
    }

    function fromReplayTime(evidenceRow, run) {
        const impact = Object.values(evidenceRow.examples || {}).sort((a, b) => a[0] - b[0])[0];
        if (impact) return runLink(run, Math.max(0, impact[0] - 1000), impact[0] + 3500);
        return runLink(run);
    }

    function detailsField(group, name, value) {
        if (!value) return;
        const field = node('div');
        field.append(node('dt', '', name), node('dd', '', value));
        group.append(field);
    }

    function renderDetail() {
        const section = at('detail');
        section.hidden = !state.selection;
        if (!state.selection) return;
        const { unit, spell, matched } = state.selection;
        const workspace = at('detail-body');
        const ability = meta(spell.id);
        const info = meta(matched);
        const title = at('detail').querySelector('h2');
        title.textContent = spellName(spell);
        const head = node('div', 'atlas-detail-icon');
        const skillIcon = icon(ability);
        if (skillIcon.firstElementChild) skillIcon.firstElementChild.loading = 'eager';
        head.append(skillIcon, node('p', '', unit.name + ' · 技能 #' + spell.id));
        const body = [head];
        if (ability.description) body.push(tag(ability.description_source === 'translation' ? '客户端正文暂译' : '客户端正文'));
        body.push(node('p', 'atlas-description', ability.description || '暂无客户端正文。'));
        if (ability.source_text) {
            const original = node('details', 'atlas-original');
            original.append(node('summary', '', '查看正文原文'), node('p', 'atlas-description', ability.source_text));
            body.push(original);
        }
        const attributes = node('dl', 'atlas-attributes');
        detailsField(attributes, '客户端基础字段', measurements(ability).join(' · '));
        detailsField(attributes, '目标光环驱散分类', ability.dispel);
        detailsField(attributes, '机制', ability.bleed && !ability.mechanic ? '流血' : ability.mechanic);
        if (matched !== spell.id) detailsField(attributes, '筛选命中的触发技能', (info.name || '技能') + ' #' + matched);
        for (const effect of info.effects || []) {
            const entries = [effect.target, effect.tick > 0 ? (effect.tick / 1000) + ' 秒一跳' : '',
                effect.duration > 0 ? '持续 ' + (effect.duration / 1000) + ' 秒' : ''];
            if (effect.trigger) entries.push('触发 ' + (meta(effect.trigger).name || '技能') + ' #' + effect.trigger);
            detailsField(attributes, label[effect.kind] || effect.kind, entries.filter(Boolean).join(' · ') || '客户端效果 ' + effect.effect);
        }
        if (attributes.childElementCount) body.push(attributes);
        const behavior = reflection(spell.id, unit);
        const reflect = node('section', 'atlas-evidence-block');
        reflect.append(node('h3', '', '战士法反 · ' + label[behavior.state]), node('p', '', behavior.source));
        if (behavior.pairs?.length) {
            reflect.append(link('看 WCL 配对片段 ↗', runLink(behavior, behavior.pairs[0][0] - 500, behavior.pairs[0][2] + 1000)));
            reflect.append(node('small', '', behavior.pairs.length + ' 次配对 · 样本客户端构建未核实'));
        }
        body.push(reflect);
        const evidence = node('section', 'atlas-evidence-block');
        evidence.append(node('h3', '', 'WCL 日志证据'));
        const periodLabels = ['发布前历史观察', '构建未核实'];
        for (const periodName of periodLabels) {
            const items = spell.evidence.filter(item => period(data.runs[item.run]) === periodName);
            if (!items.length) continue;
            const group = node('div', 'atlas-evidence-group');
            group.append(tag(periodName + ' · ' + items.length + ' 场'));
            for (const source of items) {
                const run = data.runs[source.run];
                const counts = logTypes.filter(kind => source.types[kind]).map(kind => label[kind] + ' × ' + source.types[kind]);
                const target = [...new Set(Object.values(source.examples || {}).map(item => item[2]).filter(Boolean))];
                const time = Math.min(...Object.values(source.first || {}));
                const record = node('div', 'atlas-evidence-record');
                record.append(link(runLabel(run) + ' ↗', fromReplayTime(source, run)),
                    node('p', '', counts.join(' · ')),
                    node('small', '', (Number.isFinite(time) ? '首次 ' + timestamp(time) : '') + (target.length ? ' · 对象 ' + target.join('、') : '')));
                if (state.mode === 'catalog') {
                    record.append(button('atlas-inline', '打开此场复盘', () => {
                        state.mode = 'review';
                        state.run = source.run;
                        loadRun('all');
                    }));
                }
                group.append(record);
            }
            evidence.append(group);
        }
        if (!spell.evidence.length) evidence.append(node('p', '', '暂无该技能的战斗事件样本。'));
        body.push(evidence);
        if (state.mode !== 'review' || unit.points.length) body.splice(1, 0, button('atlas-inline', '在地图定位', () => {
            if (state.mode === 'catalog' && unit.points.length && !unit.points.some(point => point[3] === state.run)) {
                state.run = unit.points.at(-1)[3];
            }
            chooseFloor(unit.points.filter(point => state.mode === 'review' || point[3] === state.run));
            at('map-panel').open = true;
            renderMap(sourceEntries());
            at('map-panel').scrollIntoView({ block: 'nearest' });
        }));
        workspace.replaceChildren(...body);
    }

    function renderNPCs() {
        const target = at('npc-options');
        const search = normalized(at('npc-search').value).replace(/^#/, '');
        const present = new Set(sourceEntries().map(unit => unit.id));
        const options = data.units.filter(unit => present.has(unit.id) || state.npcs.has(unit.id));
        const matching = options.filter(unit => !search || [unit.id, unit.name, unit.original].some(v => normalized(v).includes(search)));
        target.replaceChildren(...matching.map(unit => {
            const row = node('label', 'atlas-npc-choice');
            const input = node('input');
            input.type = 'checkbox';
            input.value = unit.id;
            input.checked = state.npcs.has(unit.id);
            input.addEventListener('change', () => {
                toggleNPC(unit.id);
                target.querySelector('input[value="' + unit.id + '"]')?.focus({ preventScroll: true });
            });
            row.append(input, node('span', '', unit.name), node('small', '', '#' + unit.id));
            return row;
        }));
        if (!matching.length) target.append(node('p', 'atlas-empty', '当前范围无匹配怪物。'));
        at('selected-npcs').replaceChildren(...Array.from(state.npcs, id =>
            button('atlas-chip atlas-chip-selected', units.get(id).name + ' ×', () => toggleNPC(id))));
    }

    function renderScope() {
        const enabled = state.mode === 'review';
        at('catalog').setAttribute('aria-pressed', String(!enabled));
        at('replay').setAttribute('aria-pressed', String(enabled));
        at('replay').disabled = !data.runs.length;
        at('run-controls').hidden = !enabled;
        at('wave-overview').hidden = !enabled;
        const run = scopedRun();
        const status = at('coverage');
        const periods = at('periods');
        status.textContent = data.runs.length
            ? data.runs.length + ' 场 · ' + date.format(new Date(data.runs[0].started_at)) + ' 至 ' + date.format(new Date(data.runs.at(-1).started_at))
            : '暂无该副本的实战样本 · 显示客户端底图与手册';
        const historical = data.runs.filter(row => row.before_release).length;
        periods.textContent = [historical ? historical + ' 场发布前历史观察' : '',
            data.runs.length > historical ? data.runs.length - historical + ' 场构建未核实' : ''].filter(Boolean).join(' · ');
        if (!enabled || !run) return;
        at('run').value = state.run;
        at('run-link').href = runLink(run);
        at('run-period').textContent = period(run);
        at('run-period').dataset.historical = String(run.before_release);
        const review = state.review;
        const windows = review?.waves || [];
        const current = selectedWave();
        const waveRows = [['all', '整场 · ' + windows.length + ' 个 WCL 窗口']];
        for (const window of windows) {
            waveRows.push([String(window.id), '第 ' + window.id + ' 波 · ' +
                timestamp(window.start / 1000) + '–' + timestamp(window.end / 1000) + ' · ' + (data.units.find(unit => unit.original === window.name)?.name || window.name || '交战窗口') +
                (window.units.length ? '' : ' · 缺活动证据')]);
        }
        if (review?.unassigned?.length || !windows.length) waveRows.push(['outside', '未归波次']);
        options(at('wave'), waveRows, state.wave || 'all');
        const index = windows.findIndex(window => window.id === current?.id);
        at('prev').disabled = index <= 0;
        at('next').disabled = !windows.length || index >= windows.length - 1;
        const selected = currentWaveUnits() || [];
        const count = selected.reduce((total, unit) => total + unit.instances, 0);
        at('wave-message').textContent = state.error || (state.loading ? '正在读取波次…'
            : current ? '第 ' + current.id + ' 波 · ' + timestamp(current.start / 1000) + '–' + timestamp(current.end / 1000) +
                ' · ' + (current.source === 'events' ? '事件推断' : current.encounter
                    ? (current.kill ? '首领击杀' : '首领未击杀') + (current.attempt > 1 ? ' · 第 ' + current.attempt + ' 次交战' : '')
                    : 'WCL 拉怪窗口') +
                ' · ' + count + ' 个实例' + (current.end - current.start >= 150000 ? ' · 较长 WCL 窗口' : '')
            : state.wave === 'outside' ? '未归波次 · ' + count + ' 个有记录实例'
            : '整场 · ' + windows.length + ' 个 WCL 窗口' + (review?.counts?.unassigned ? ' · ' + review.counts.unassigned + ' 条技能计数未归波次' : ''));
        const firstSeen = entry => Math.min(...(entry.actors || []).map(actor => actor[2]));
        const isLong = current && current.end - current.start >= 150000;
        const composition = isLong ? [...selected].sort((a, b) => firstSeen(a) - firstSeen(b)) : selected;
        const chips = composition.map(entry => {
            const unit = units.get(entry.id);
            const time = firstSeen(entry);
            const hint = Number.isFinite(time) ? timestamp(time / 1000) : '';
            const text = (unit?.name || '#' + entry.id) + ' ×' + entry.instances + (isLong && hint ? ' · ' + hint : '');
            const chip = button('atlas-chip', text, () => toggleNPC(entry.id));
            if (hint) chip.title = '该波首次记录于 ' + hint;
            chip.setAttribute('aria-pressed', String(state.npcs.has(entry.id)));
            return chip;
        });
        at('composition').replaceChildren(...chips);
    }

    function placeDot(container, x, y, title, className, handler) {
        const dot = button('atlas-marker ' + className, '', handler);
        dot.title = title;
        dot.setAttribute('aria-label', title);
        dot.style.left = (x * 100) + '%';
        dot.style.top = (y * 100) + '%';
        container.append(dot);
    }

    function renderMap(entries) {
        const floor = data.floors.find(item => item.id === state.floor);
        const image = at('map-image');
        const map = at('map');
        const empty = at('map-empty');
        const hasImage = Boolean(floor?.image);
        map.hidden = !hasImage;
        image.hidden = !hasImage;
        empty.hidden = hasImage;
        empty.textContent = floor ? '这层的客户端底图暂缺。' : '暂无可用楼层资料。';
        if (hasImage && image.dataset.floor !== String(floor.id)) {
            image.dataset.floor = floor.id;
            image.src = imageURL(floor.image);
            image.alt = floor.name + ' · 客户端底图';
            image.width = floor.width;
            image.height = floor.height;
        }
        map.style.width = (100 + state.zoom * 40) + '%';
        at('zoom-in').disabled = !hasImage || state.zoom === 2;
        at('zoom-out').disabled = !hasImage || state.zoom === 0;
        at('floor').value = state.floor ?? '';
        const markers = document.createDocumentFragment();
        let count = 0;
        if (hasImage) {
            for (const boss of data.bosses.filter(boss => boss.floor === floor.id)) {
                placeDot(markers, boss.x, boss.y, boss.name + ' · 手册位置', 'atlas-marker-journal', () => {
                    const unit = data.units.find(item => item.name === boss.name);
                    if (unit) toggleNPC(unit.id);
                });
            }
            const used = new Set();
            for (const unit of entries) {
                for (const [id, x, y, run, second] of unit.points) {
                    if (id !== floor.id || run !== state.run) continue;
                    const bin = [unit.id, Math.floor(x * 65), Math.floor(y * 65)].join('-');
                    if (used.has(bin)) continue;
                    used.add(bin);
                    const selected = state.npcs.has(unit.id) || state.selection?.unit.id === unit.id;
                    placeDot(markers, x, y, unit.name + ' · ' + timestamp(second), selected ? 'atlas-marker-selected' : '', () => {
                        if (state.mode === 'review' && state.wave === 'all') {
                            const wave = state.review?.waves.find(item => item.start / 1000 - 1 <= second &&
                                item.end / 1000 > second && item.units.some(entry => entry.id === unit.id));
                            if (wave) state.wave = String(wave.id);
                        }
                        toggleNPC(unit.id);
                        at('list').scrollIntoView({ block: 'nearest' });
                    });
                    count++;
                }
            }
        }
        at('points').replaceChildren(markers);
        at('map-count').textContent = count ? count + ' 个交战点' : '暂无可见交战点';
    }

    function render() {
        renderScope();
        renderNPCs();
        const rows = availableRows();
        renderRows(rows);
        renderMap(sourceEntries());
        renderDetail();
    }

    for (const id of filters) {
        const control = at(id);
        control.value = params.get(id === 'search' ? 'q' : id) || '';
        if (id !== 'search' && control.selectedIndex < 0) control.value = '';
        control.addEventListener(id === 'search' ? 'input' : 'change', () => {
            state.selection = null;
            updateURL();
            render();
        });
    }
    at('npc-search').addEventListener('input', renderNPCs);
    at('clear').addEventListener('click', () => {
        for (const id of filters) at(id).value = '';
        at('npc-search').value = '';
        state.npcs.clear();
        state.selection = null;
        updateURL();
        render();
        at('search').focus();
    });
    at('close-detail').addEventListener('click', () => {
        const selected = state.selection;
        state.selection = null;
        render();
        if (selected) at('list').querySelector('[data-npc-id="' + selected.unit.id + '"][data-spell-id="' + selected.spell.id + '"]')?.focus();
    });
    options(at('run'), data.runs.map((run, i) => [i, runLabel(run)]), state.run);
    options(at('floor'), data.floors.map((floor, i) => [floor.id, (i + 1) + ' · ' + floor.name]), state.floor);
    at('catalog').addEventListener('click', () => {
        requestId++;
        state.mode = 'catalog';
        state.review = null;
        state.selection = null;
        state.loading = false;
        updateURL();
        render();
    });
    at('replay').addEventListener('click', () => {
        if (state.mode === 'review') return;
        state.mode = 'review';
        loadRun();
    });
    at('run').addEventListener('change', event => {
        state.run = Number(event.target.value);
        loadRun();
    });
    at('wave').addEventListener('change', event => switchWave(event.target.value));
    at('prev').addEventListener('click', () => {
        const index = state.review?.waves.indexOf(selectedWave());
        if (index > 0) switchWave(state.review.waves[index - 1].id);
    });
    at('next').addEventListener('click', () => {
        const index = state.review?.waves.indexOf(selectedWave());
        const next = state.review?.waves[(index ?? -1) + 1];
        if (next) switchWave(next.id);
    });
    at('floor').addEventListener('change', event => {
        state.floor = Number(event.target.value);
        renderMap(sourceEntries());
    });
    at('zoom-in').addEventListener('click', () => {
        state.zoom++;
        renderMap(sourceEntries());
    });
    at('zoom-out').addEventListener('click', () => {
        state.zoom--;
        renderMap(sourceEntries());
    });
    at('map-image').addEventListener('error', () => {
        at('map').hidden = true;
        at('map-empty').hidden = false;
        at('map-empty').textContent = '底图暂时无法加载。';
    });
    at('map-panel').open = matchMedia('(min-width: 901px)').matches;
    if (state.mode === 'review') loadRun(state.wave);
    else render();
})();
