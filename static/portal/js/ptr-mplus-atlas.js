(() => {
    const root = document.querySelector('[data-atlas]');
    if (!root) return;
    const data = JSON.parse(document.querySelector('#ptr-atlas-data').textContent);
    const at = (name) => root.querySelector('[data-' + name + ']');
    const units = new Map(data.units.map(unit => [unit.id, unit]));
    const duplicateNames = new Set(data.units.filter((unit, index) =>
        data.units.findIndex(other => other.name === unit.name) !== index).map(unit => unit.name));
    const imageURL = (digest) => digest && root.dataset.assetUrl.replace(/0{64}(?=\.webp$)/, digest);
    const label = {
        boss: '首领', enemy: '非首领', summon: '召唤物', unknown: '未知', confirmed: '实战配对可反',
        likely: '推定可反', defends: '仅防御', blocked: '客户端禁止反射', candidate: '反射候选', conflict: '来源冲突',
        dot: '持续伤害', area_periodic: '范围周期伤害', periodic_unknown: '周期伤害目标待核',
        hot: '周期治疗', heal: '治疗', direct_damage: '直接伤害', aura: '光环',
        remove_aura: '驱散效果', trigger: '触发', interrupt_cast: '打断效果', knockback: '击退',
        interrupt: '打断', dispel: '被驱散', dispel_cast: '施放驱散', begincast: '开始施法',
        cast: '完成施法', damage: '伤害', applybuff: '施加增益', refreshdebuff: '刷新减益', applydebuff: '施加减益', aoe: '范围伤害',
        client: '客户端', translation: '暂译', wcl: 'WCL',
    };
    const logTypes = ['interrupt', 'dispel', 'dispel_cast', 'begincast', 'cast', 'damage', 'refreshdebuff', 'applydebuff', 'applybuff', 'heal', 'summon', 'aoe'];
    const date = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' });
    const runDate = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    const styles = { cast: '读条', channel: '引导', instant: '瞬发', passive: '被动', unknown: '施法待核' };
    const targets = { enemy: '敌对单体', unit: '指定单位', area: '范围 / 多目标', self: '自身', friendly: '友方', unknown: '目标待核' };
    const kicks = { observed: '成功打断', likely: '推定可打断', unlikely: '推定不可打断', inapplicable: '无适用读条',
        conflict: '打断冲突', unknown: '打断待核' };
    const cc = { stun: '昏迷', daze: '眩惑（减速）', fear: '恐惧', incapacitate: '瘫痪', disorient: '迷惑',
        knockback: '击退', pull: '拉拽', displacement: '位移', silence: '沉默', interrupt: '打断施法',
        charm: '魅惑', root: '定身', sleep: '睡眠', freeze: '冻结', polymorph: '变形', confuse: '混乱' };
    const outcomes = { applied: '光环落地', immune: '本次免疫', attempted: '仅见施放' };
    const kickFilters = {
        observed: '当前范围 · 成功打断', likely: '客户端 · 推定可打断', unlikely: '客户端 · 推定不可打断',
        inapplicable: '客户端 · 无适用读条', unknown: '客户端 · 待核', conflict: '来源冲突',
    };
    const extra = { style: styles, target: targets, kick: kickFilters, inflict: cc,
        received: { ...outcomes, stun: '昏迷落地', fear: '恐惧落地', incapacitate: '瘫痪落地', disorient: '迷惑落地',
            polymorph: '变形落地', pull: '拉拽施放', knockback: '击退施放', unknown: '无可用证据' } };
    for (const [key, choices] of Object.entries(extra)) options(at(key), [['', '全部'], ...Object.entries(choices)]);
    const alerts = {tank:'坦克', dps:'输出', healer:'治疗', heroic:'英雄难度', deadly:'致命', important:'重要',
        interrupt:'可打断', magic:'法术效果', curse:'诅咒', poison:'中毒', disease:'疾病', enrage:'激怒', mythic:'史诗难度', bleed:'流血'};
    options(at('alert'), Object.entries(alerts));
    const selections = {};
    const has = key => key === 'search' ? Boolean(at(key).value) : selections[key].size > 0;
    const accepts = (key, test) => !has(key) || [...selections[key]].some(test);
    const storageKey = 'ptr-atlas:12.2:filters';
    const filters = ['search', 'alert', 'pattern', 'control', 'role', 'effect', 'dispel', 'school', 'reflect', ...Object.keys(extra)];
    const params = new URLSearchParams(location.search);
    const runKey = (run) => run.code + '-' + run.fight;
    const selectedIndex = data.runs.findIndex(run => runKey(run) === params.get('run'));
    const state = {
        mode: selectedIndex >= 0 ? 'review' : 'catalog', run: selectedIndex >= 0 ? selectedIndex : data.runs.length - 1,
        wave: params.get('wave') || '', floor: data.floors[0]?.id, zoom: 0, selection: null,
        npcs: new Set((params.get('npc') || '').split(',').map(Number).filter(id => units.has(id))),
        expanded: Number(params.get('open')) || null, allSkills: params.get('view') === 'skills',
        review: null, loading: false, error: '',
    };
    const runLabel = (run) => runDate.format(new Date(run.started_at)) + ' · +' + run.level + ' · #' + run.fight;
    const period = (run) => run.before_release ? '发布前历史观察' : '构建未核实';
    const runLink = (run, from, to) => {
        let link = 'https://www.warcraftlogs.com/reports/' + encodeURIComponent(run.code) + '#fight=' + run.fight;
        if (from != null && to > from) link += '&start=' + from + '&end=' + to;
        return link;
    };
    const timestamp = (seconds) => String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(Math.floor(seconds % 60)).padStart(2, '0');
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

    function portrait(unit) {
        const image = node('img', 'atlas-portrait');
        image.alt = '';
        image.width = image.height = 34;
        image.loading = 'lazy';
        image.addEventListener('error', () => image.remove(), { once: true });
        image.src = imageURL(unit.portrait);
        return image;
    }

    function abilityFor(unit, id) {
        const info = meta(id);
        if (info.description) return info;
        const local = units.get(unit.id)?.spells.find(spell => spell.id === id);
        return local?.description ? { ...info, description: local.description,
            description_source: local.description_source, description_original: local.description_original,
            description_from_spell_id: local.description_from_spell_id } : info;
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

    function translated(element, original) {
        element.classList.toggle('atlas-translated', Boolean(original));
        if (original) {
            element.title = '原英文：' + original;
            element.setAttribute('aria-description', element.title);
        } else {
            element.removeAttribute('title');
            element.removeAttribute('aria-description');
        }
        return element;
    }

    function updateURL() {
        const url = new URL(location.href);
        const set = (key, value) => value ? url.searchParams.set(key, value) : url.searchParams.delete(key);
        set('run', state.mode === 'review' && scopedRun() ? runKey(scopedRun()) : '');
        set('wave', state.mode === 'review' ? state.wave : '');
        url.searchParams.delete('build');
        const common = {};
        for (const id of filters) {
            const key = id === 'search' ? 'q' : id;
            const value = id === 'search' ? at(id).value : [...selections[id]].join(',');
            set(key, value);
            if (value) common[key] = value;
        }
        try {
            if (Object.keys(common).length) sessionStorage.setItem(storageKey, JSON.stringify(common));
            else sessionStorage.removeItem(storageKey);
        } catch { /* 禁用会话存储时仍通过链接保留条件。 */ }
        for (const link of root.querySelectorAll('.atlas-dungeons a')) {
            const destination = new URL(link.href);
            destination.search = new URLSearchParams({map: destination.searchParams.get('map'), ...common});
            link.href = destination;
        }
        set('open', state.expanded);
        set('view', state.allSkills ? 'skills' : '');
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

    function resetNPCs() {
        state.expanded = null;
        state.selection = null;
        state.npcs.clear();
        at('npc-search').value = '';
        at('wave-picks').open = false;
        root.querySelector('.atlas-npc-picker').open = false;
    }

    function switchWave(value) {
        state.expanded = null;
        state.wave = String(value);
        const present = new Set(sourceEntries().map(unit => unit.id));
        for (const id of state.npcs) if (!present.has(id)) state.npcs.delete(id);
        state.selection = null;
        chooseFloor(selectedWave()?.units.flatMap(entry => entry.points) || []);
        updateURL();
        render();
    }

    function toggleNPC(id) {
        state.directory = false;
        state.expanded = null;
        if (state.npcs.has(id)) state.npcs.delete(id);
        else state.npcs.add(id);
        state.selection = null;
        updateURL();
        render();
    }

    function firstSeen(entry) {
        const times = (entry.actors || []).map(actor => actor[2]).filter(Number.isFinite);
        return Math.min(...times);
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
                return [{ ...unit, first: firstSeen(entry), instances: entry.instances, points: entry.points.map(([floor, x, y, second]) => [floor, x, y, state.run, second]), spells }];
            });
        }
        const first = new Map();
        for (const group of [...state.review.waves.map(wave => wave.units), state.review.unassigned]) {
            for (const entry of group) first.set(entry.id, Math.min(first.get(entry.id) ?? Infinity, firstSeen(entry)));
        }
        return data.units.filter(unit => unit.runs.includes(state.run)).map(unit => ({
            ...unit,
            first: first.get(unit.id),
            points: unit.points.filter(point => point[3] === state.run),
            spells: unit.spells.flatMap(spell => {
                const evidence = spell.evidence.find(item => item.run === state.run);
                return evidence ? [{ ...spell, ...evidence, evidence: [evidence] }] : [];
            }),
        }));
    }

    function reflection(id, unit) {
        const proof = (data.reflection || []).find(evidence => evidence.npc === unit.id && evidence.spell === id &&
            (state.mode === 'catalog' || (scopedRun()?.code === evidence.code && scopedRun().fight === evidence.fight)));
        const wave = selectedWave();
        function inScope(pair) {
            if (state.mode === 'catalog' || state.wave === 'all') return true;
            if (!wave) return false;
            const offset = pair[0] - state.review.start_ms;
            const windows = state.review.waves.filter(w => w.start <= offset && offset < w.end &&
                w.units.some(n => n.id === unit.id && n.spells.some(s => s.id === id)));
            return windows.length === 1 && windows[0] === wave;
        }
        const pairs = proof?.pairs.filter(inScope) || [];
        const valid = pairs.length ? { ...proof, pairs } : null;
        const candidatePairs = state.review?.reflection_candidates?.filter(entry => entry.npc === unit.id && entry.spell === id)
            .flatMap(entry => entry.pairs.filter(inScope)) || [];
        const info = meta(id);
        const db = info.assessment?.reflection || (info.no_reflection
            ? { state: 'blocked', reason: 'SpellMisc #' + info.spell_misc_id + ' · 0x80 禁止反射位' }
            : { state: 'unknown', reason: '缺少客户端判定' });
        const log = valid || (state.mode === 'review' && state.wave !== 'outside' && candidatePairs.length
            ? { state: 'candidate', pairs: candidatePairs, source: '定向施法与 23920 返伤时序相近，待复核',
                code: scopedRun().code, fight: scopedRun().fight } : null);
        const conflict = log?.state === 'confirmed' && ['blocked', 'defends'].includes(db.state);
        return { ...log, db, state: conflict ? 'conflict' : log?.state || db.state };
    }

    const clientKick = spell => meta(spell.id).assessment?.interrupt?.state || 'unknown';

    function kick(spell) {
        const db = clientKick(spell);
        if (!spell.types.interrupt) return db;
        return ['unlikely', 'inapplicable'].includes(db) ? 'conflict' : 'observed';
    }

    function received(id) {
        if (state.mode === 'catalog') return (data.controls || []).filter(e => e.npc === id);
        return (state.review?.controls || []).filter(e => e.npc === id &&
            (state.wave === 'all' || (e.wave && String(e.wave) === state.wave)));
    }

    function controlState(unit, events) {
        const types = [...new Set(events.filter(e => e.result === 'applied').map(e =>
            ['knockback', 'pull', 'displacement'].includes(e.kind) ? '位移' : e.kind === 'stun' ? '晕' : cc[e.kind] || e.kind))];
        const immune = unit.role === 'boss' || (events.length && events.every(e => e.result === 'immune'));
        return {state: types.length ? 'available' : immune ? 'immune' : 'unknown', types};
    }

    function controlBadges(unit) {
        const events = received(unit.id);
        const {state, types} = controlState(unit, events);
        const group = node('span', 'atlas-control-tags');
        const names = {available: '可控', immune: '免控', unknown: '控场待测'};
        group.append(tag(names[state], 'atlas-cc-' + state));
        for (const type of types.slice(0, 3)) group.append(tag('可' + type));
        if (types.length > 3) group.append(tag('+' + (types.length - 3)));
        const notes = [...new Set(events.map(controlText))];
        if (state === 'immune') notes.unshift(unit.role === 'boss' ? '首领默认免控' : '仅观察到免疫，其他类型待测');
        group.title = notes.join(' · ') || '尚无成功控场记录';
        return group;
    }

    function acceptsNPC(id) {
        const events = received(id);
        if (!accepts('control', value => value === controlState(units.get(id), events).state)) return false;
        return accepts('received', filter => filter === 'unknown' ? !events.length :
            events.some(e => e.result === filter || (e.kind === filter && e.result !== 'immune')));
    }

    function controlText(e) {
        return cc[e.kind] + ' · ' + outcomes[e.result] + ' × ' + e.count;
    }

    function judgments(spell) {
        const a = meta(spell.id).assessment;
        const box = node('section', 'atlas-evidence-block');
        box.append(node('h3', '', '打断 · ' + kicks[kick(spell)]),
            node('p', '', '当前范围 · ' + (spell.types.interrupt ? '成功打断 ' + spell.types.interrupt + ' 次' : '未观察到成功打断')));
        if (a) {
            box.append(node('p', '', [styles[a.cast_style], targets[a.target], ...a.controls.map(k => '造成' + cc[k])].join(' · ')),
                node('p', '', '客户端 · ' + kicks[a.interrupt.state] + '，' + a.interrupt.reason));
            const raw = node('details', 'atlas-original');
            raw.append(node('summary', '', '查看判定字段 · ' + a.build + ' · 难度 ' + a.difficulty));
            for (const [key, row] of Object.entries(a.sources)) {
                raw.append(node('p', '', key + ' · ' + Object.entries(row).map(([k, v]) =>
                    k + '=' + (v == null ? '缺失' : k.startsWith('Attributes') ? '0x' + (v >>> 0).toString(16) : v)).join(' · ')));
            }
            for (const row of a.effects || []) {
                raw.append(node('p', '', 'SpellEffect #' + row.ID + ' · 难度 ' + row.DifficultyID +
                    ' · 效果 ' + row.Effect + ' · 光环 ' + row.EffectAura + ' · 机制 ' + row.EffectMechanic +
                    ' · 目标 ' + row.ImplicitTarget_0 + '/' + row.ImplicitTarget_1 + ' · 连锁 ' + row.EffectChainTargets));
            }
            box.append(raw);
        }
        return box;
    }

    function controlDetails(unit) {
        const events = received(unit.id);
        const details = node('details', 'atlas-evidence-block');
        details.append(node('summary', '', unit.name + ' · 受控记录（' + events.reduce((n, e) => n + e.count, 0) + '）'));
        const sampled = state.mode === 'catalog' ? unit.runs.filter(i => data.runs[i].control_sampled).length : Number(!!state.review?.control_sampled);
        details.append(node('p', '', '已补证 ' + sampled + ' 场。未观察到时结论未知。单次免疫不代表常驻免疫，施放不证明位移，光环落地不证明中断读条。'));
        for (const e of events) {
            const run = data.runs[e.run ?? state.run];
            const line = node('div', 'atlas-evidence-record');
            line.append(link(controlText(e) + ' ↗', runLink(run, Math.max(0, e.first - 1000), e.first + 2500)),
                node('small', '', period(run) + ' · ' + runLabel(run) + ' · #' + e.spell + ' · 实例 ' + e.instance.join('-')));
            details.append(line);
        }
        return details;
    }

    function targetingText(spell) {
        const t = spell.targeting;
        const counts = t && t.single_events + t.aoe_events > 0 ?
            '坦克 ' + t.tank + ' 次 · 非坦 ' + t.non_tank + ' 次（' + t.non_tank_actors + ' 人）' +
            ' · 选择 ' + t.selected + ' / 伤害 ' + t.damage + ' / 减益 ' + t.debuff +
            ' · 1–2 人 ' + t.single_events + ' 组 / 3 人以上 ' + t.aoe_events + ' 组' : '';
        return [spell.target_reason, counts].filter(Boolean).join(' · ');
    }

    function matches(spell, unit) {
        if (!accepts('pattern', v => v === spell.target_role)) return false;
        const query = normalized(at('search').value).replace(/^#/, '');
        const ids = [spell.id, ...new Set((meta(spell.id).effects || []).map(effect => effect.trigger).filter(id => id && id !== spell.id))];
        return ids.find(id => {
            const info = abilityFor(unit, id);
            const text = [id, unit.id, unit.name, unit.original, info.name, info.original, info.description, info.mechanic,
                spell.id, spellName(spell), spell.original, info.name_original, info.description_original, unit.name_original].some(value => normalized(value).includes(query));
            if (!text || !accepts('school', v => info.school?.includes(v)) ||
                !accepts('alert', v => meta(spell.id).alerts?.includes(v)) ||
                !accepts('dispel', v => info.dispel === v)) return false;
            if (!accepts('effect', effect => {
                const client = info.effects?.some(item => item.kind === effect ||
                    (effect === 'aura' && ['dot', 'hot', 'area_periodic', 'periodic_unknown'].includes(item.kind)));
                const observed = id === spell.id && (
                    (effect === 'cast' && (spell.types.cast || spell.types.begincast)) ||
                    (['interrupt', 'heal', 'summon'].includes(effect) && spell.types[effect])
                );
                const bleed = effect === 'bleed' && info.bleed;
                return client || observed || bleed;
            })) return false;
            const a = info.assessment;
            if (Object.keys(extra).some(k => k !== 'received' && has(k)) && id !== spell.id) return false;
            if (!accepts('style', v => v === (a?.cast_style || 'unknown')) ||
                !accepts('target', v => v === (a?.target || 'unknown')) ||
                !accepts('kick', v => v === (['observed', 'conflict'].includes(v) ? kick(spell) : clientKick(spell))) ||
                !accepts('inflict', v => a?.controls.includes(v))) return false;
            if (!has('reflect')) return true;
            const verdict = reflection(id, unit);
            return id === spell.id && accepts('reflect', v => verdict.state === v ||
                (['likely', 'blocked', 'defends'].includes(v) && verdict.db.state === v));
        });
    }

    function availableRows() {
        const candidates = sourceEntries();
        const rows = [];
        for (const unit of candidates) {
            if (!acceptsNPC(unit.id) || (state.npcs.size && !state.npcs.has(unit.id)) || !accepts('role', v => v === unit.role)) continue;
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
        if (info.cast != null && info.assessment?.cast_style !== 'channel') values.push(info.cast ? (info.cast / 1000) + ' 秒施法' : '瞬发字段');
        if (info.school?.length) values.push(info.school.join(' / '));
        if (info.range?.includes(50000)) values.push('任意地点范围字段');
        else if (info.range?.length) values.push(info.range.join(' / ') + ' 码距离');
        if (info.radius?.length) values.push(info.radius.join(' / ') + ' 码半径');
        return values;
    }

    function primaryCast(spell) {
        const style = meta(spell.id).assessment?.cast_style;
        if (style === 'passive') return '';
        if (spell.types.interrupt || spell.types.begincast || ['cast', 'channel'].includes(style)) {
            return kick(spell) === 'unlikely' ? '钢条' : '施法条';
        }
        return style === 'instant' && spell.types.cast ? '瞬发' : '';
    }

    function renderRows(rows, destination) {
        const result = document.createDocumentFragment();
        if (!rows.length) {
            let message = '当前范围没有匹配的技能。';
            if (state.loading) message = '正在读取该场次…';
            else if (state.error) message = state.error;
            result.append(node('p', 'atlas-empty', message));
        }
        for (const row of rows) {
            const { unit, spell, matched } = row;
            const info = abilityFor(unit, matched);
            const text = info.description ? info : abilityFor(unit, spell.id);
            const same = state.selection?.unit.id === unit.id && state.selection?.spell.id === spell.id;
            const item = button('atlas-skill', '', () => {
                state.selection = row;
                renderRows(rows, destination);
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
            name.append(translated(node('strong', '', spellName(spell)), meta(spell.id).name_original));
            if (destination === at('list')) name.append(translated(node('small', '', unit.name + ' · #' + spell.id), unit.name_original));
            const copy = node('span', 'atlas-skill-effect');
            copy.append(node('span', 'atlas-summary', (matched !== spell.id ? '触发 ' + (info.name || '#' + matched) + ' · ' : '') +
                (text.description || '客户端暂无该技能说明')));
            translated(copy.firstChild, text.description_original);
            const a = meta(spell.id).assessment;
            const details = [a?.cast_style === 'channel' ? '引导' : '',
                meta(spell.id).cast > 0 ? meta(spell.id).cast / 1000 + ' 秒' : '',
                a?.target !== 'unknown' && targets[a?.target], ...(a?.controls || []).map(k => cc[k])].filter(Boolean);
            if (details.length) copy.append(node('small', '', details.join(' · ')));
            const badges = node('span', 'atlas-skill-actions');
            if (spell.target_role) {
                const badge = tag(spell.target_role === 'tank_buster' ? '打T' : '随机点名', 'atlas-' + spell.target_role);
                badge.title = targetingText(spell);
                badges.append(badge);
            }
            const primary = primaryCast(spell);
            if (primary) {
                const mark = tag(primary, 'atlas-cast' + (primary === '钢条' ? ' atlas-steel' : ''));
                if (primary === '钢条') mark.title = '客户端推定不可常规打断';
                badges.append(mark);
            }
            const verdict = kick(spell);
            if (['observed', 'likely', 'conflict'].includes(verdict)) {
                badges.append(tag(kicks[verdict] + (spell.types.interrupt ? ' ' + spell.types.interrupt : ''),
                    verdict === 'observed' ? 'atlas-good' : ''));
            }
            const behavior = reflection(spell.id, unit);
            if (['likely', 'confirmed', 'conflict'].includes(behavior.state) ||
                (has('reflect') && behavior.state !== 'unknown')) {
                badges.append(tag(label[behavior.state], behavior.state === 'confirmed' ? 'atlas-good' : ''));
            }
            if (info.effects?.some(effect => effect.kind === 'dot')) badges.append(tag('DoT', 'atlas-dot-tag'));
            for (const key of meta(spell.id).alerts || []) badges.append(tag('手册 · ' + alerts[key], 'atlas-journal'));
            if (info.dispel) badges.append(tag('法术 · ' + info.dispel, 'atlas-dispel'));
            if (info.bleed) badges.append(tag('流血'));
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
        const ability = abilityFor(unit, spell.id);
        const info = meta(matched);
        const title = at('detail').querySelector('h2');
        title.textContent = spellName(spell);
        translated(title, ability.name_original);
        const head = node('div', 'atlas-detail-icon');
        const skillIcon = icon(ability);
        if (skillIcon.firstElementChild) skillIcon.firstElementChild.loading = 'eager';
        head.append(skillIcon, translated(node('p', '', unit.name + ' · 技能 #' + spell.id), unit.name_original));
        const body = [head];
        if (ability.description) body.push(tag(ability.description_original ? 'AI 译文' : ability.description_source === 'translation' ? '客户端正文暂译' : '客户端正文'));
        if (ability.description_from_spell_id) body.push(tag('关联技能正文（#' + ability.description_from_spell_id + '）'));
        body.push(translated(node('p', 'atlas-description', ability.description || '客户端暂无该技能说明'), ability.description_original));
        if (ability.source_text) {
            const original = node('details', 'atlas-original');
            original.append(node('summary', '', '查看正文原文'), node('p', 'atlas-description', ability.source_text));
            body.push(original);
        }
        const attributes = node('dl', 'atlas-attributes');
        detailsField(attributes, '目标实测', targetingText(spell));
        detailsField(attributes, '手册预警', (ability.alerts || []).map(k => alerts[k]).join(' · '));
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
        reflect.append(node('h3', '', '战士法反 · ' + label[behavior.state]), node('p', '', '客户端 · ' + label[behavior.db.state] + '，' + behavior.db.reason),
            node('p', '', behavior.source || '当前范围没有返伤配对'));
        if (behavior.pairs?.length) {
            reflect.append(link('看 WCL 配对片段 ↗', runLink(behavior, behavior.pairs[0][0] - 500, behavior.pairs[0][2] + 1000)));
            reflect.append(node('small', '', behavior.pairs.length + ' 次配对 · 样本客户端构建未核实'));
        }
        body.push(reflect, judgments(spell), controlDetails(unit));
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
        const selected = options.filter(unit => present.has(unit.id) && state.npcs.has(unit.id) && acceptsNPC(unit.id));
        at('npc-proof').replaceChildren(...selected.map(controlDetails));
        const matching = options.filter(unit => acceptsNPC(unit.id)).filter(unit => !search || [unit.id, unit.name, unit.original].some(v => normalized(v).includes(search)));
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
            const summary = [...new Set(received(unit.id).map(e => cc[e.kind] + outcomes[e.result]))];
            row.append(input, translated(node('span', '', [unit.name, ...summary].join(' · ')), unit.name_original), node('small', '', '#' + unit.id));
            return row;
        }));
        if (!matching.length) target.append(node('p', 'atlas-empty', '当前范围无匹配怪物。'));
        at('npc-count').textContent = state.npcs.size || '';
        const chips = at('selected-npcs');
        chips.replaceChildren(...Array.from(state.npcs, id =>
            button('atlas-chip atlas-chip-selected', units.get(id).name + ' ×', () => toggleNPC(id))));
        if (at('search').value) chips.append(button('atlas-chip', at('search').value + ' ×', () => {
            at('search').value = '';
            changed();
        }));
        for (const input of root.querySelectorAll('.atlas-group input:checked')) {
            const text = input.closest('.atlas-group').dataset.title + ' · ' + input.nextElementSibling.textContent;
            chips.append(button('atlas-chip atlas-chip-selected', text + ' ×', () => input.click()));
        }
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
        const isLong = current && current.end - current.start >= 150000;
        const composition = [...selected].sort((a, b) => firstSeen(a) - firstSeen(b) || a.id - b.id);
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
        at('wave-picks').hidden = !chips.length;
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
                    const unit = entries.find(item => item.name === boss.name);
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
                    const selected = state.expanded === unit.id || state.npcs.has(unit.id) || state.selection?.unit.id === unit.id;
                    placeDot(markers, x, y, unit.name + ' · ' + timestamp(second), selected ? 'atlas-marker-selected' : '', () => {
                        if (state.mode === 'review' && state.wave === 'all') {
                            const wave = state.review?.waves.find(item => item.start / 1000 - 1 <= second &&
                                item.end / 1000 > second && item.units.some(entry => entry.id === unit.id));
                            if (wave) state.wave = String(wave.id);
                        }
                        resetNPCs();
                        toggleNPC(unit.id);
                        at('list').scrollIntoView({ block: 'start' });
                    });
                    count++;
                }
            }
        }
        at('points').replaceChildren(markers);
        at('map-count').textContent = count ? count + ' 个交战点' : '暂无可见交战点';
    }

    function renderDirectory() {
        const catalog = state.mode === 'catalog';
        const filtered = state.directory && (state.npcs.size || filters.some(has));
        const groups = new Map();
        if (filtered) {
            for (const row of availableRows()) {
                if (!groups.has(row.unit.id)) groups.set(row.unit.id, []);
                groups.get(row.unit.id).push(row);
            }
        }
        const entries = filtered ? sourceEntries().filter(unit => groups.has(unit.id)) : [...sourceEntries()];
        const time = unit => (catalog ? unit.first_progress : unit.first) ?? Infinity;
        // 进度相同时保留投影的角色与编号顺序，无场次时沿用手册顺序。
        if (data.runs.length) entries.sort((a, b) => time(a) - time(b) || 0);
        at('results').textContent = entries.length + ' 种怪物';
        at('order').textContent = !data.runs.length ? '按冒险手册顺序查看首领技能' :
            catalog ? (entries.some(u => Number.isFinite(time(u))) ? '按各场首次交战时点的中位数排列，路线可能不同' : '暂无交战顺序记录') :
                '按当前范围首次活动时间排列';
        const list = at('list');
        if (!entries.length) {
            if (state.loading || state.error) renderRows([], list);
            else list.replaceChildren(node('p', 'atlas-empty', '当前范围没有怪物活动记录。'));
            return;
        }
        const result = document.createDocumentFragment();
        entries.forEach((unit, index) => {
            const open = state.expanded === unit.id;
            const header = button('atlas-monster', '', () => {
                state.expanded = open ? null : unit.id;
                state.selection = null;
                updateURL();
                render();
                const current = list.querySelector('[data-monster="' + unit.id + '"]');
                current.focus({ preventScroll: true });
                const top = current.getBoundingClientRect().top;
                if (top < 145 || top > innerHeight - 175) current.scrollIntoView({ block: 'start' });
            });
            header.dataset.monster = unit.id;
            header.setAttribute('aria-expanded', String(open));
            const title = translated(node('span', 'atlas-monster-name', unit.name), unit.name_original);
            if (duplicateNames.has(unit.name)) title.append(node('small', '', '#' + unit.id));
            if (unit.role === 'boss') {
                header.classList.add('atlas-boss');
                title.prepend(tag('★ 首领', 'atlas-boss-mark'));
            }
            if (unit.portrait) title.prepend(portrait(unit));
            title.append(controlBadges(unit));
            const progress = !catalog && Number.isFinite(time(unit)) ? timestamp(time(unit) / 1000) : '';
            const hint = unit.instances > 1 ? unit.instances + ' 个实例' : '';
            const rows = groups.get(unit.id) || unit.spells.map(spell => ({ unit, spell, matched: spell.id }));
            const count = rows.length ? rows.length + ' 个技能' : '未见技能';
            const route = node('small', 'atlas-route', [progress, [hint, count].filter(Boolean).join(' · ')].filter(Boolean).join('\n'));
            if (unit.forces_count > 0 && data.forces_total > 0) {
                const label = '进度 ' + (unit.forces_count * 100 / data.forces_total).toFixed(2) + '%';
                const score = node('strong', 'atlas-forces', label);
                score.append(node('span', '', ' (' + unit.forces_count + '/' + data.forces_total + ')'));
                score.title = '敌方部队' + score.textContent;
                route.prepend(score);
            }
            header.append(node('span', 'atlas-index', String(index + 1).padStart(2, '0')), title, route, node('span', 'atlas-arrow', '›'));
            result.append(header);
            if (!open) return;
            const panel = node('div', 'atlas-monster-skills');
            const tools = node('div', 'atlas-unit-tools');
            if (unit.portrait) tools.append(portrait(unit));
            tools.append(node('span', '', 'NPC #' + [unit.id, ...(unit.alias_ids || [])].join(' / #')));
            if (!unit.journal) tools.append(controlDetails(unit));
            panel.append(tools);
            if (unit.spells.length) {
                const skills = node('div');
                renderRows(rows, skills);
                panel.append(skills);
            } else panel.append(node('p', 'atlas-empty', '当前范围没有记录到该怪物的技能。'));
            result.append(panel);
        });
        list.replaceChildren(result);
    }

    function showingSkills() {
        return !state.directory && (state.allSkills || state.npcs.size > 0 || filters.some(has));
    }

    function render() {
        const active = Object.values(selections).reduce((sum, group) => sum + group.size, 0);
        at('active').textContent = active ? ' · 已选 ' + active + ' 项' : ' · 组内任选，组间同时满足';
        renderScope();
        renderNPCs();
        menus.filter(m => m.open).forEach(placeMenu);
        const flat = showingSkills();
        at('view').textContent = flat ? '返回怪物列表' : '全部技能';
        at('order').hidden = Boolean(flat);
        root.querySelector('#atlas-results-title').textContent = flat ? '技能清单' : '怪物列表';
        if (flat) {
            const rows = availableRows();
            at('results').textContent = rows.length + ' 条技能';
            renderRows(rows, at('list'));
            if (!rows.length && !state.loading && !state.error) {
                const query = normalized(at('search').value).replace(/^#/, '');
                for (const unit of sourceEntries()) {
                    if (!unit.spells.length && (!state.npcs.size || state.npcs.has(unit.id)) &&
                        [unit.name, unit.original, unit.id].some(v => normalized(v).includes(query)) &&
                        (state.npcs.has(unit.id) || query)) {
                        at('list').append(node('p', 'atlas-empty', unit.name + ' · 当前范围未记录技能'));
                    }
                }
            }
        } else renderDirectory();
        renderMap(sourceEntries());
        renderDetail();
    }

    let stored = {};
    if (!filters.some(k => params.has(k === 'search' ? 'q' : k))) {
        try { stored = JSON.parse(sessionStorage.getItem(storageKey)) || {}; } catch { /* 仅用 URL */ }
    }
    function changed() {
        state.directory = false;
        state.expanded = null;
        state.selection = null;
        updateURL();
        render();
    }
    at('search').value = params.get('q') ?? stored.q ?? '';
    at('search').addEventListener('input', changed);
    for (const key of filters.slice(1)) {
        const select = at(key);
        const label = select.parentElement;
        const inline = ['alert', 'control', 'pattern', 'role'].includes(key);
        const group = node(inline ? 'div' : 'details', 'atlas-group' + (inline ? '' : ' atlas-popover'));
        const title = label.firstChild.textContent.trim();
        group.dataset.title = title;
        group.setAttribute('aria-label', title);
        if (inline) group.setAttribute('role', 'group');
        const summary = node(inline ? 'strong' : 'summary', '', title);
        const choices = node('div', 'atlas-choices');
        const values = String(params.get(key) ?? stored[key] ?? '').split(',');
        const picked = selections[key] = new Set();
        group.dataset.group = key;
        group.append(summary, choices);
        const paint = () => {
            summary.textContent = title;
            if (!inline && picked.size) summary.append(node('span', 'atlas-count', picked.size));
            group.classList.toggle('is-selected', !!picked.size);
        };
        for (const option of select.options) {
            if (!option.value) continue;
            const input = node('input');
            input.type = 'checkbox';
            input.value = option.value;
            input.checked = values.includes(input.value);
            if (input.checked) picked.add(input.value);
            input.addEventListener('change', () => {
                if (input.checked) picked.add(input.value);
                else picked.delete(input.value);
                paint();
                changed();
            });
            const chip = node('label');
            chip.append(input, node('span', '', option.textContent));
            choices.append(chip);
        }
        label.replaceWith(group);

        group.addEventListener('reset', () => {
            picked.clear();
            choices.querySelectorAll('input').forEach(input => { input.checked = false; });
            paint();
        });
        paint();
    }
    const menus = [...root.querySelectorAll('.atlas-popover, .atlas-npc-picker')];
    function placeMenu(menu) {
        const panel = menu.lastElementChild;
        panel.style.left = '0px';
        const rect = panel.getBoundingClientRect();
        panel.style.left = Math.min(0, document.documentElement.clientWidth - rect.right - 12) + 'px';
        const anchor = menu.getBoundingClientRect();
        const above = innerHeight - anchor.bottom < 225 && anchor.top > innerHeight - anchor.bottom;
        menu.classList.toggle('atlas-above', above);
        panel.style.maxHeight = Math.max(120, Math.min(320, (above ? anchor.top - 85 : innerHeight - anchor.bottom) - 16)) + 'px';
    }
    for (const menu of menus) menu.addEventListener('toggle', () => {
        if (menu.open) placeMenu(menu);
    });
    document.addEventListener('click', event => {
        for (const menu of menus) if (!menu.contains(event.target)) menu.open = false;
    }, true);
    document.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        for (const menu of menus) if (menu.open) {
            menu.open = false;
            menu.firstElementChild.focus();
        }
    });
    window.addEventListener('resize', () => menus.filter(m => m.open).forEach(placeMenu));
    updateURL();
    at('npc-search').addEventListener('input', renderNPCs);
    at('view').addEventListener('click', () => {
        if (showingSkills()) {
            state.allSkills = false;
            state.directory = true;
            updateURL();
            render();
            return;
        }
        state.directory = false;
        state.allSkills = true;
        state.expanded = null;
        state.selection = null;
        updateURL();
        render();
    });
    at('clear').addEventListener('click', () => {
        state.directory = false;
        state.allSkills = false;
        at('more').open = true;
        resetNPCs();
        at('search').value = '';
        root.querySelectorAll('.atlas-group').forEach(group => group.dispatchEvent(new Event('reset')));
        updateURL();
        render();
        at('view').focus({ preventScroll: true });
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
        resetNPCs();
        state.mode = 'catalog';
        state.review = null;
        state.loading = false;
        updateURL();
        render();
    });
    at('replay').addEventListener('click', () => {
        if (state.mode === 'review') return;
        resetNPCs();
        state.mode = 'review';
        loadRun();
    });
    at('run').addEventListener('change', event => {
        resetNPCs();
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
    function locateMonster() {
        if (state.expanded) at('list').querySelector('[data-monster="' + state.expanded + '"]')?.scrollIntoView({ block: 'start' });
    }
    if (state.mode === 'review') loadRun(state.wave).then(locateMonster);
    else {
        render();
        locateMonster();
    }
})();
