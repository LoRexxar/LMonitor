(() => {
    const root = document.querySelector('[data-atlas]');
    if (!root) return;
    const data = JSON.parse(document.querySelector('#ptr-atlas-data').textContent);
    const at = (name) => root.querySelector('[data-' + name + ']');
    const units = new Map(data.units.map(unit => [unit.id, unit]));
    // 仅清理页面副本。采样后的原始章节可能只含编号、空链接或未解析的 DB2 表达式。
    function displayText(value) {
        const text = (value || '').replace(/\|Hspell:\d+\|h|\|h/g, '').trim();
        return /^(?:第\s*\d+\s*(?:部分|区)|section\s*#?\s*\d+|\[PH\])$|\$|\|H/i.test(text) ? '' : text;
    }
    // 旧投影已保存同难度的原槽，补足派生效果中缺少的两种直接伤害。
    const damageKinds = {9: 'leech', 31: 'weapon_percent'};
    for (const info of Object.values(data.spells)) {
        for (const slot of info.assessment?.effects || []) {
            const kind = damageKinds[slot.Effect];
            if (kind && !info.effects?.some(e => e.effect === slot.Effect)) {
                (info.effects ??= []).push({kind, effect: slot.Effect,
                    targets: [slot.ImplicitTarget_0, slot.ImplicitTarget_1].filter(Boolean)});
            }
        }
        for (const key of ['name', 'description', 'source_text', 'name_original', 'description_original']) {
            if (info[key]) info[key] = displayText(info[key]);
        }
    }
    // 目录按遭遇成员关联展示，行仍持有原单位。复盘不使用此索引。
    const parents = new Map();
    const folded = new Map();
    const encounters = new Map();
    for (const unit of data.units) {
        for (const spell of unit.spells) {
            const hosts = new Set();
            for (const section of spell.sections || []) {
                for (const key of ['title', 'body', 'via', 'group']) section[key] = displayText(section[key]);
                const bosses = section.npcs.filter(id => units.get(id)?.role === 'boss');
                for (const id of bosses) encounters.set(id, section.encounter);
                if (bosses.includes(unit.id)) continue;
                const named = bosses.filter(id => units.get(id).name === section.group);
                for (const id of named.length === 1 ? named : bosses) hosts.add(id);
            }
            if (hosts.size) parents.set(spell, [...hosts]);
        }
        if (unit.role === 'encounter' && unit.spells.length && unit.spells.every(s => parents.has(s))) {
            folded.set(unit.id, parents.get(unit.spells[0])[0]);
        }
    }
    const directoryUnits = data.units.filter(unit => !folded.has(unit.id));
    const duplicateNames = new Set(directoryUnits.filter((unit, index) =>
        directoryUnits.findIndex(other => other.name === unit.name) !== index).map(unit => unit.name));
    const imageURL = (digest) => digest && root.dataset.assetUrl.replace(/0{64}(?=\.webp$)/, digest);
    const label = {
        boss: '首领', enemy: '非首领', summon: '召唤物', unknown: '未知',
        defends: '法反仅防御', blocked: '禁止法反', possible: '可能法反', conflict: '法反标记冲突',
        dot: '周期伤害光环', area_periodic: '区域周期光环',
        hot: '周期治疗', heal: '治疗', direct_damage: '直接伤害', weapon_percent: '武器百分比伤害', leech: '吸血伤害', aura: '光环',
        remove_aura: '驱散效果', trigger: '触发', interrupt_cast: '打断效果', knockback: '击退',
        interrupt: '被打断', dispel: '被驱散', dispel_cast: '施放驱散', begincast: '开始施法',
        cast: '完成施法', damage: '伤害', applybuff: '施加增益', refreshdebuff: '刷新减益', applydebuff: '施加减益', aoe: '范围伤害',
        client: '客户端', translation: '暂译', wcl: 'WCL',
    };
    const logTypes = ['interrupt', 'dispel', 'dispel_cast', 'begincast', 'cast', 'damage', 'refreshdebuff', 'applydebuff', 'applybuff', 'heal', 'summon', 'aoe'];
    const date = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' });
    const runDate = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    const styles = { cast: '读条', channel: '引导', instant: '瞬发（有施放记录）', passive: '被动', unknown: '施法方式未确认' };
    const selectors = {
        1: '自身', 2: '附近敌方', 6: '指定敌方', 7: '起点区域单位', 8: '落点区域单位',
        15: '起点区域敌方', 16: '落点区域敌方', 18: '施法者位置', 21: '指定友方', 22: '施法者起点',
        24: '锥形敌方', 25: '指定单位', 28: '敌方动态物体位置', 30: '起点区域友方', 31: '落点区域友方',
        35: '小队目标', 38: '附近单位', 45: '连锁治疗友方', 46: '附近单位位置', 47: '施法者前方',
        48: '施法者后方', 53: '敌方目标位置', 57: '团队目标', 63: '目标位置', 72: '施法者周围随机位置',
        73: '施法者半径位置', 76: '引导目标位置', 77: '引导目标', 78: '落点前方', 86: '落点周围随机位置',
        87: '指定落点', 91: '落点半径位置', 104: '朝落点锥形敌方', 110: '朝落点锥形单位',
        129: '矩形敌方', 134: '朝落点矩形敌方', 138: '地面落点',
    };
    const selectorName = id => selectors[id] || '选择器 #' + id;
    const targetIds = new Set(Object.values(data.spells).flatMap(s => s.assessment?.targets || []));
    const targets = Object.fromEntries([...targetIds].map(id => [id, selectorName(id)]));
    targets.unknown = '无选择器记录';
    const cc = { stun: '昏迷', daze: '眩惑（减速）', fear: '恐惧', incapacitate: '瘫痪', disorient: '迷惑',
        knockback: '击退', pull: '拉拽', grip: '牵引', horror: '惊骇', sap: '闷棍', silence: '沉默', interrupt: '打断目标施法',
        charm: '魅惑', root: '定身', sleep: '睡眠', freeze: '冻结', polymorph: '变形', confuse: '混乱' };
    const outcomes = { applied: '光环落地', immune: '本次免疫', attempted: '仅见施放' };
    const kickFilters = {
        observed: '实测可打断', journal: '建议打断', likely: '推测可打断',
        unrecorded: '读条或引导，未见打断', silence: '沉默限制位', special: '特殊打断位',
    };
    const extra = { style: styles, target: targets, kick: kickFilters, inflict: cc,
        received: { ...outcomes, stun: '昏迷落地', fear: '恐惧落地', incapacitate: '瘫痪落地', disorient: '迷惑落地',
            polymorph: '变形落地', pull: '拉拽施放', knockback: '击退施放', unknown: '无可用证据' } };
    for (const [key, choices] of Object.entries(extra)) options(at(key), [['', '全部'], ...Object.entries(choices)]);
    const alerts = {tank:'坦克', dps:'输出', healer:'治疗', heroic:'英雄难度', deadly:'致命', important:'重要',
        interrupt:'建议打断', magic:'法术效果', curse:'诅咒', poison:'中毒', disease:'疾病', enrage:'激怒', mythic:'史诗难度', bleed:'流血'};
    options(at('alert'), Object.entries(alerts));
    const {actions, players, groups, version} = data.remedies;
    const solutionKeys = ['player', 'spec', 'aid', 'tool'];
    const specKey = (player, spec) => player + '·' + spec;
    options(at('debuff'), groups.map(k => [k, k]));
    options(at('player'), Object.keys(players).map(k => [k, k]));
    options(at('spec'), Object.entries(players).flatMap(([player, specs]) =>
        specs.map(spec => [specKey(player, spec), player + ' · ' + spec])));
    options(at('aid'), [['队友', '可帮队友'], ['自身', '仅限自身'], ['敌方', '敌方增益'], ['免疫', '免疫清除 · 学派对照']]);
    options(at('tool'), [...new Map(actions.map(a => [String(a.id), a.player + ' · ' + a.name]))]);
    const selections = {};
    const has = key => key === 'search' ? Boolean(at(key).value) : selections[key].size > 0;
    const accepts = (key, test) => !has(key) || [...selections[key]].some(test);
    const storageKey = 'ptr-atlas:12.2:evidence';
    const filters = ['search', 'alert', 'pattern', 'control', 'role', 'effect', 'dispel', 'school', 'reflect', 'debuff', ...solutionKeys, ...Object.keys(extra)];
    const params = new URLSearchParams(location.search);
    const runKey = (run) => run.code + '-' + run.fight;
    const selectedIndex = data.runs.findIndex(run => runKey(run) === params.get('run'));
    const state = {
        mode: selectedIndex >= 0 ? 'review' : 'catalog', run: selectedIndex >= 0 ? selectedIndex : data.runs.length - 1,
        wave: params.get('wave') || '', floor: data.floors[0]?.id, zoom: 0, selection: null,
        npcs: new Set((params.get('npc') || '').split(',').map(Number).filter(id => units.has(id))),
        expanded: folded.get(Number(params.get('open'))) || Number(params.get('open')) || null, allSkills: params.get('view') === 'skills',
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
    const chinese = text => /[一-鿿]/.test(text || '');
    // 旧投影的完整中文直节能纠正旧版法术文本。单独的标题或难度补句不能覆盖法术资料。
    const fullSection = spell => spell.sections?.find(s => !s.linked && chinese(s.title) &&
        chinese(s.body) && !/^在史诗难度下/.test(s.body));
    function spellName(spell) {
        const name = meta(spell.id).name;
        const title = spell.sections?.find(s => !s.linked && chinese(s.title))?.title;
        return fullSection(spell)?.title || (chinese(name) && name) || title || name ||
            displayText(spell.original) || spell.sections?.find(s => s.title)?.title ||
            (spell.id > 0 ? '技能 #' + spell.id : '关联机制');
    }
    const owner = unit => unit.role === 'encounter' ? unit.name + ' · 关联机制' :
        duplicateNames.has(unit.name) ? unit.name + ' #' + unit.id : unit.name;
    const sectionLabel = entry => [...new Set([entry.encounter, entry.group, entry.via, entry.title].filter(Boolean))].join(' › ');
    const unitLabel = unit => unit.id < 0 ? '关联机制' : '#' + unit.id;

    // 动态伤害系数不是实测伤害。保留时长、半径、百分比和叠层。
    function readableText(text, dynamic, unit) {
        if (unit.id === 231865) text = text.replaceAll('德根特里乌斯', unit.name);
        if (dynamic) text = text.replace(/\d+(?:\.\d+)?\s*点(?=[一-鿿]{0,6}伤害)/g, '');
        return text.replace(/\s*（动态数值）\s*点(?=[一-鿿]{0,6}伤害)/g, '')
            .replace(/（部分动态数值未展开。）/g, '').replace(/每t\d+秒/g, '周期性').trim();
    }

    function description(unit, spell, info) {
        const sections = spell.sections || [];
        const direct = fullSection(spell) || (!chinese(info.description) &&
            sections.find(s => !s.linked && chinese(s.body)));
        if (direct) return readableText(direct.body, info.dynamic, unit);
        if (info.description) return readableText(info.description, info.dynamic, unit);
        const entry = sections[0];
        if (entry?.body) {
            const lines = entry.body.split('•').map(v => v.trim()).filter(Boolean);
            const relevant = lines.find(line => entry.title && line.includes(entry.title));
            return relevant || '相关机制 · ' + entry.body;
        }
        // 已识别的效果在机制栏逐项展示，原始编号保留在详情。
        if (info.effects?.length) return '';
        const effects = info.assessment?.effects?.map(e => e.Effect).filter(Boolean) || [];
        return effects.length ? '效果编号 ' + [...new Set(effects)].join('、') : '暂无技能说明';
    }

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
            image.addEventListener('error', () => image.remove());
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
                const spells = entry.spells.map(spell => {
                    // 只借同一单位、同一技能的展示文本，实测字段全部取本波。
                    const source = unit.spells.find(item => item.id === spell.id);
                    return { ...spell, sections: source?.sections, original: spell.original || source?.original,
                        evidence: [{ run: state.run, types: spell.types, first: spell.first, examples: spell.examples }] };
                });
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

    // 只用该技能自身的难度记录。法反伤害事件无法反推原技能。
    function reflection(info) {
        const a = info.assessment;
        const flags = a?.reflection || [];
        const misc = a?.sources.SpellMisc;
        const blocked = flags.includes('blocked') || info.no_reflection;
        const defends = flags.includes('defends');
        if (blocked && (defends || flags.includes('allowed'))) return 'conflict';
        if (blocked) return 'blocked';
        if (defends) return 'defends';
        if (!misc || !Array.isArray(info.radius) || ![misc.Attributes_0, misc.Attributes_1, misc.Attributes_7].every(Number.isInteger) ||
            (misc.Attributes_0 & 0x20000050) || (misc.Attributes_1 & 0x80) || a.sources.SpellCategories?.DefenseType !== 1 ||
            info.radius?.length || a.sources.SpellTargetRestrictions?.MaxTargets > 1) return 'unknown';
        // 魔法直伤、指定敌方，所有效果都必须是同一单体，排除连锁和范围。
        return a.effects.some(e => e.Effect === 2) && a.effects.every(e =>
            e.ImplicitTarget_0 === 6 && e.ImplicitTarget_1 === 0 && [0, 1].includes(e.EffectChainTargets)
        ) ? 'possible' : 'unknown';
    }

    function castStyle(spell) {
        const style = meta(spell.id).assessment?.cast_style;
        if (style === 'channel' || style === 'passive') return style;
        if (spell.types.begincast) return 'cast';
        if (style === 'instant' && !spell.types.cast) return 'unknown';
        return style || 'unknown';
    }

    function kickState(spell) {
        if (spell.types.interrupt) return 'observed';
        const info = meta(spell.id);
        if (info.alerts?.includes('interrupt')) return 'journal';
        if (!['cast', 'channel'].includes(castStyle(spell))) return '';
        const a = info.assessment;
        return ['cast', 'channel'].includes(a?.cast_style) && (a.interrupt_flag || a.silence)
            ? 'likely' : 'unrecorded';
    }

    function kickMatches(spell, key) {
        const a = meta(spell.id).assessment;
        if (key === 'journal') return meta(spell.id).alerts?.includes('interrupt');
        if (key === 'silence') return a?.silence;
        if (key === 'special') return a?.interrupt_flag;
        if (key === 'unrecorded') return !spell.types.interrupt && ['cast', 'channel'].includes(castStyle(spell));
        return kickState(spell) === key;
    }

    function combatTags(spell) {
        const info = meta(spell.id);
        const group = node('span', 'atlas-skill-actions');
        const style = castStyle(spell);
        const kick = kickState(spell);
        const reflect = reflection(info);
        if (style !== 'unknown') {
            const time = style === 'cast' && info.cast > 0 ? ' ' + info.cast / 1000 + '秒' : '';
            group.append(tag((style === 'instant' ? '瞬发' : styles[style]) + time, 'atlas-cast'));
        }
        if (kick === 'observed') group.append(tag('实测可打断 ×' + spell.types.interrupt, 'atlas-good'));
        else if (kick && kick !== 'unrecorded') group.append(tag(kickFilters[kick], 'atlas-journal'));
        if (reflect === 'unknown' && info.assessment?.reflection.includes('allowed')) group.append(tag('允许反射标记'));
        if (reflect !== 'unknown') group.append(tag(label[reflect], reflect === 'possible' ? 'atlas-dispel' : ''));
        return group;
    }

    function received(id) {
        if (state.mode === 'catalog') return (data.controls || []).filter(e => e.npc === id);
        return (state.review?.controls || []).filter(e => e.npc === id &&
            (state.wave === 'all' || (state.wave === 'outside' ? e.wave === 0 : e.wave && String(e.wave) === state.wave)));
    }

    function appendControlTags(title, unit) {
        const events = received(unit.id);
        if (!events.length) return;
        const group = node('span', 'atlas-control-tags');
        for (const result of ['applied', 'immune', 'attempted']) {
            const rows = events.filter(e => e.result === result);
            if (!rows.length) continue;
            const types = [...new Set(rows.map(e => cc[e.kind] || e.kind))].join('、');
            const badge = tag(types, 'atlas-cc-' + result);
            badge.title = outcomes[result] + ' · ' + types;
            badge.setAttribute('role', 'img');
            badge.setAttribute('aria-label', badge.title);
            group.append(badge);
        }
        title.append(group);
    }

    function acceptsNPC(id) {
        const events = received(id);
        if (!accepts('control', value => events.some(e => e.result === value))) return false;
        return accepts('received', filter => filter === 'unknown' ? !events.length :
            events.some(e => e.result === filter || (e.kind === filter && e.result !== 'immune')));
    }

    const playerNames = new Map(actions.map(a => [a.id, a.name]));
    function playerAbility(id, original) {
        return (playerNames.get(Number(id)) || meta(id).name || original || '技能') + ' #' + id;
    }

    function controlText(e) {
        return cc[e.kind] + ' · ' + outcomes[e.result] + ' × ' + e.count;
    }

    function spellEvidence(spell) {
        const a = meta(spell.id).assessment;
        const box = node('section', 'atlas-evidence-block');
        const kick = kickState(spell);
        const reflect = reflection(meta(spell.id));
        const why = {
            possible: '魔法类单体直伤，指定敌方且无连锁或范围证据，实际反射待验证。',
            blocked: '技能属性明确禁止反射。',
            defends: '仅有防御作用，不推定能反弹伤害。',
            conflict: '禁止反射与其他反射标记并存，不能确认可反射。',
            unknown: '法反未确认。没有禁止标记也不能证明可反射。',
        };
        box.append(combatTags(spell), node('p', '', why[reflect]));
        if (kick === 'observed') box.append(node('p', '', '当前范围内该怪物的这项施法有成功打断记录。'));
        else if (kick === 'journal') box.append(node('p', '', '技能预警建议打断，当前范围内未确认成功。'));
        else if (kick === 'likely') box.append(node('p', '', '读条或引导有打断相关属性，怪物免疫或阶段可能影响结果。'));
        else box.append(node('p', '', '能否打断未确认。'));
        if (a) {
            const shown = new Set((meta(spell.id).effects || []).flatMap(e => e.targets || []));
            const facts = [...a.targets.filter(id => !shown.has(id)).map(selectorName), ...a.controls.map(k => cc[k])];
            const maxTargets = a.sources.SpellTargetRestrictions?.MaxTargets;
            if (maxTargets > 0) facts.push('目标上限 ' + maxTargets);
            if (a.silence) facts.push('施法受沉默限制');
            if (a.interrupt_flag) facts.push('特殊打断属性');
            if (a.reflection.includes('allowed')) facts.push('有允许反射标记');
            if (facts.length) box.append(node('p', '', facts.join(' · ')));
            if (!Object.keys(a.sources).length && !a.effects.length) return box;
            const raw = node('details', 'atlas-original');
            raw.append(node('summary', '', '查看原始字段 · ' + (a.build || '构建未记录') + ' · 难度 ' + a.difficulty));
            for (const [key, row] of Object.entries(a.sources)) {
                raw.append(node('p', '', key + ' · ' + Object.entries(row).map(([k, v]) =>
                    k + '=' + (v == null ? '缺失' : k.startsWith('Attributes') ? '0x' + (v >>> 0).toString(16) : v)).join(' · ')));
            }
            for (const row of a.effects || []) {
                raw.append(node('p', '', 'SpellEffect #' + row.ID + ' · 难度 ' + row.DifficultyID +
                    ' · 效果 ' + row.Effect + ' · 光环 ' + row.EffectAura + ' · 机制 ' + row.EffectMechanic +
                    ' · 目标 ' + [row.ImplicitTarget_0, row.ImplicitTarget_1].map(id => id ? selectorName(id) + ' (' + id + ')' : (id ?? '缺失')).join(' / ') +
                    ' · 连锁 ' + (row.EffectChainTargets ?? '缺失')));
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
        const bySpell = new Map();
        for (const e of events) {
            if (!bySpell.has(e.spell)) bySpell.set(e.spell, {applied: 0, immune: 0, attempted: 0});
            bySpell.get(e.spell)[e.result] += e.count;
        }
        for (const [id, stats] of bySpell) {
            const counts = ['applied', 'immune', 'attempted'].filter(k => stats[k]).map(k => outcomes[k] + ' ' + stats[k]);
            details.append(node('p', '', playerAbility(id) + ' · ' + counts.join(' · ')));
        }
        for (const e of events) {
            const run = data.runs[e.run ?? state.run];
            const line = node('div', 'atlas-evidence-record');
            line.append(link(controlText(e) + ' ↗', runLink(run, Math.max(0, e.first - 1000), e.first + 2500)),
                node('small', '', period(run) + ' · ' + runLabel(run) + ' · #' + e.spell + ' · 实例 ' + e.instance.join('-')));
            details.append(line);
        }
        return details;
    }

    // 目录只比较同一怪物的逐场首例。单波另核实例与毫秒，不把总次数当成逐次配对。
    function firstPattern(unit, spell, catalog) {
        if (!catalog && (unit.instances !== 1 || state.wave === 'outside')) return;
        const name = meta(spell.id).name;
        if (!name || unit.alias_ids?.length || !spell.types.cast || !spell.evidence?.length || spell.types.summon) return;
        const peers = unit.spells.filter(s => s.id !== spell.id && s.evidence?.length && meta(s.id).name === name);
        const starts = peers.filter(s => s.types.begincast || s.types.summon);
        if (starts.length !== 1) return;
        const other = starts[0];
        const summon = !!other.types.summon;
        const hits = [...peers, spell].filter(s => s.types.damage);
        if (!summon && hits.length !== 1) return;
        const hit = summon ? null : hits[0];
        const records = [spell, other, hit].filter(Boolean).map(s => new Map(s.evidence.map(e => [e.run, e])));
        const scopes = new Set(records.flatMap(m => [...m.keys()]));
        if (catalog && scopes.size < 3) return;
        const time = (e, key) => catalog ? e?.first?.[key] : e?.examples?.[key]?.[0] / 1000;
        const pairs = [];
        const delays = [];
        let completed = 0;
        for (const i of scopes) {
            const [a, b, h] = records.map(m => m.get(i));
            const type = summon ? 'summon' : 'begincast';
            const x = a?.types.cast, y = b?.types[type];
            const gap = time(b, type) - time(a, 'cast');
            if (!x || !y || !Number.isFinite(gap) || Math.abs(gap) > (summon ? 1 : 0)) return;
            if (summon) {
                if (y % x || y <= x || (pairs.length && y / x !== pairs[0][1] / pairs[0][0])) return;
            } else {
                const delay = time(h, 'damage') - time(a, 'cast');
                if (x !== y || !Number.isFinite(delay) || delay <= 0 || delay > 10) return;
                delays.push(delay);
            }
            pairs.push([x, y]);
            completed += b.types.cast || 0;
        }
        const total = i => pairs.reduce((n, p) => n + p[i], 0);
        const scope = catalog ? scopes.size + ' 场，同名技能逐场统计' : '本波单实例';
        if (summon) return [
            '召唤记录 ' + total(1) / total(0) + ':1',
            scope + '。完成 ' + total(0) + ' 次，#' + other.id + ' 召唤 ' + total(1) + ' 条。' +
            pairs.map(p => p.join('→')).join('、') + '。首例相隔不超过 1 秒，比例不代表逐次召唤数量。',
        ];
        if (Math.max(...delays) - Math.min(...delays) > 1) return;
        const times = delays.map(t => Number(t.toFixed(3)));
        const interval = [...new Set([Math.min(...times), Math.max(...times)])].join('–');
        return [
            '首伤约 +' + interval + ' 秒',
            scope + '。首次施放与 #' + other.id + ' 起手同' + (catalog ? '秒' : '毫秒') +
            '，#' + hit.id + ' 首伤晚 ' + times.join('、') + ' 秒。施放 ' + total(0) +
            '，起手 ' + total(1) + '，完成 ' + completed + '。仅首例间隔，未确认每次触发关系。',
        ];
    }

    // 目录与单场响应各只索引一次；切波只筛当前技能。
    const patternIndexes = new WeakMap();
    function localPatterns(unit, spell) {
        const catalog = state.mode === 'catalog';
        const scope = catalog ? data : state.review;
        if (!scope || !spell.evidence?.length) return [];
        if (!patternIndexes.has(scope)) {
            const index = new Map();
            (catalog ? data.runs : [scope]).forEach((run, i) => {
                for (const r of run.patterns || []) {
                    const key = [i, r.npc, r.spell].join(':');
                    if (!index.has(key)) index.set(key, []);
                    index.get(key).push(r);
                }
            });
            patternIndexes.set(scope, index);
        }
        const index = patternIndexes.get(scope);
        const get = i => index.get([i, unit.id, spell.id].join(':')) || [];
        return catalog ? spell.evidence.flatMap(e => get(e.run)) :
            get(0).filter(r => state.wave === 'all' || String(r.wave) === state.wave);
    }

    function observations(unit, spell) {
        const catalog = state.mode === 'catalog';
        const local = localPatterns(unit, spell);
        const notes = [];
        const badges = [];
        const pairs = local.flatMap(r => r.pairs || []);
        if (pairs.length) {
            const conflict = ['conflict', 'blocked', 'defends'].includes(reflection(meta(spell.id)));
            badges.push('法反配对候选 ×' + pairs.length + (conflict ? ' · 与资料冲突' : ''));
            notes.push('同波同怪实例，施法目标为已开启法反的战士。施法至移除、移除至返伤各不超过 500 毫秒，差值不超过 50 毫秒。排除竞争和错移命中。两段间隔（毫秒）' +
                pairs.map(p => p.join('/')).join('、') + '。返伤没有原技能编号，不能确认反射。');
        }
        const first = catalog || state.wave !== 'all' ? firstPattern(unit, spell, catalog) : null;
        if (first) {
            badges.push(first[0]);
            notes.push(first[1]);
        }
        if (!catalog && state.wave === 'all' && spell.types.cast && unit.spells.some(s => s.id !== spell.id && meta(s.id).name === meta(spell.id).name) && !unit.alias_ids?.length) {
            const examples = [];
            let multiple = 0, unmatched = 0;
            for (const wave of state.review?.waves || []) {
                const raw = wave.units.find(u => u.id === unit.id);
                if (!raw?.spells.some(s => s.id === spell.id && s.types.cast)) continue;
                if (raw.instances !== 1) {
                    multiple++;
                    continue;
                }
                const spells = raw.spells.map(s => ({...s, evidence: [s]}));
                const clue = firstPattern({...raw, spells}, spells.find(s => s.id === spell.id), false);
                if (clue) examples.push('第 ' + wave.id + ' 波 ' + clue[0]);
                else unmatched++;
            }
            if (examples.length) notes.push('本场单实例首例或比例 · ' + examples.join('，') +
                '。另有 ' + unmatched + ' 波不满足条件，' + multiple + ' 波多实例或实例不明，未计入。');
        }
        const summons = new Map();
        for (const r of local.flatMap(r => r.summons || [])) {
            if (!summons.has(r.child)) summons.set(r.child, {casts: 0, covered: 0, matched: 0, recorded: 0, verified: {}});
            const total = summons.get(r.child);
            for (const k of ['casts', 'covered', 'matched', 'recorded']) total[k] += r[k];
            for (const [n, count] of Object.entries(r.verified)) total.verified[n] = (total.verified[n] || 0) + count;
        }
        for (const [child, r] of summons) {
            if (!r.matched) continue;
            const dist = Object.entries(r.verified).map(([n, count]) => n + ' 个不同目标 × ' + count + ' 次');
            const verified = Object.values(r.verified).reduce((sum, n) => sum + n, 0);
            notes.push('同实例完成前后 50 毫秒内，#' + child + ' 召唤记录唯一配对 ' + r.matched + '/' + r.recorded +
                ' 条。关联波中完成 ' + r.casts + ' 次，未配到 ' + (r.casts - r.covered) + ' 次，目标实例缺失或重复 ' +
                (r.covered - verified) + ' 次。' + dist.join('，'));
        }
        const roles = {begincast: '起手选中', cast: '施放选中', damage: '非周期伤害', tick: '周期伤害', applydebuff: '减益落地'};
        for (const [key, title] of Object.entries(roles)) {
            const split = local.flatMap(r => r.roles?.[key] ? [r.roles[key]] : []);
            if (!split.length) continue;
            const tank = split.reduce((n, p) => n + p[0], 0);
            const other = split.reduce((n, p) => n + p[1], 0);
            notes.push(title + ' · 坦克 ' + tank + '，非坦 ' + other + '（单实例波，排除范围和同刻多人，按事件计）');
        }
        const t = spell.targeting;
        const count = t ? t.tank + t.non_tank : 0;
        if (count && !t.aoe_events && !spell.types.aoe && count === t.single_events) {
            if (t.selected === count && !t.damage && !t.debuff &&
                Boolean(spell.types.cast) !== Boolean(spell.types.begincast)) {
                const tank = t.tank >= t.non_tank;
                const majority = Math.max(t.tank, t.non_tank);
                const summary = '点名' + (tank ? '坦克 ' : '非坦 ') + majority + '/' + count;
                notes.push(summary + '，其余 ' + (count - majority) + ' 次。仅统计职责明确的选择事件，同种怪合计，不代表固定目标。');
                const comparable = (spell.evidence || []).filter(e => e.targeting?.selected);
                if (catalog && !unit.alias_ids?.length && count >= 20 && majority / count >= .95 &&
                    comparable.length >= 3 && comparable.every(e =>
                        e.targeting[tank ? 'tank' : 'non_tank'] / e.targeting.selected >= .9
                    )) badges.push(summary);
            } else if (t.damage === count && !t.selected && !t.debuff) {
                notes.push('承伤事件 · 坦克 ' + t.tank + '，非坦 ' + t.non_tank + '。可能包含多段，不能据此判断点名。');
            }
        }
        const cleanses = new Map();
        const sides = {self: '自身', party: '队友', enemy: '敌方', unknown: '目标未明'};
        for (const r of local) for (const [id, counts] of Object.entries(r.cleanses || {})) {
            if (!cleanses.has(id)) cleanses.set(id, {});
            const total = cleanses.get(id);
            for (const [side, n] of Object.entries(counts)) total[side] = (total[side] || 0) + n;
        }
        for (const [id, counts] of cleanses) {
            const skill = playerAbility(id, local.find(r => r.skills?.[id])?.skills[id]);
            const targets = Object.entries(counts).map(([side, n]) => sides[side] + ' ×' + n);
            const unknown = local.reduce((sum, r) => sum + Object.values(r.unknown_instance?.[id] || {})
                .reduce((n, count) => n + count, 0), 0);
            notes.push(skill + ' 解除光环 #' + spell.id + ' · ' + targets.join('、') + '。同波核对目标和唯一光环来源。' +
                (unknown ? '其中 ' + unknown + ' 次来源实例未明。' : ''));
        }
        const gaps = local.flatMap(r => r.restarts || []);
        if (gaps.length) notes.push('同波同实例被打断后，首次再次起手间隔 ' +
            gaps.map(t => t / 1000).join('、') + ' 秒。未计没有后续起手的记录，不代表冷却时间。');
        const ticks = local.flatMap(r => r.ticks || []);
        if (ticks.length) notes.push('同波同实例对同一目标，连续周期伤害间隔 ' +
            Math.min(...ticks.map(t => t[1])) + '–' + Math.max(...ticks.map(t => t[2])) +
            ' 毫秒，共 ' + ticks.reduce((n, t) => n + t[0], 0) + ' 个间隔。仅列至少 3 个且波动不超过 100 毫秒的序列。');
        return { badges, notes };
    }


    function targetingText(spell) {
        const t = spell.targeting;
        return t && t.single_events + t.aoe_events > 0 ?
            '坦克 ' + t.tank + ' 次 · 非坦 ' + t.non_tank + ' 次（' + t.non_tank_actors + ' 人）' +
            ' · 选择 ' + t.selected + ' / 伤害 ' + t.damage + ' / 减益 ' + t.debuff +
            ' · 1–2 人 ' + t.single_events + ' 组 / 3 人以上 ' + t.aoe_events + ' 组' : '';
    }

    function fitsSpec(action) {
        return accepts('player', v => v === action.player) &&
            accepts('spec', v => (action.specs.length ? action.specs : players[action.player])
                .some(s => specKey(action.player, s) === v));
    }

    function fitsTarget(action) {
        if (has('aid')) return selections.aid.has(action.target);
        // 选职业默认查玩家减益。直接点选敌方技能时也能单独查看增益。
        if (has('tool')) return true;
        return action.target === '自身' || action.target === '队友';
    }

    function enabledAction(action) {
        return fitsSpec(action) && fitsTarget(action) && accepts('tool', v => v === String(action.id));
    }

    function syncRemedyOptions() {
        for (const key of ['spec', 'tool']) {
            const group = root.querySelector('[data-group="' + key + '"]');
            const allowed = key === 'tool' ? new Set(actions.filter(a =>
                fitsSpec(a) && accepts('aid', v => v === a.target)).map(a => String(a.id))) : null;
            for (const input of group.querySelectorAll('input')) {
                const valid = allowed ? allowed.has(input.value) : accepts('player', v => input.value.startsWith(v + '·'));
                input.parentElement.hidden = !valid;
                if (!valid && input.checked) {
                    input.checked = false;
                    selections[key].delete(input.value);
                }
            }
            group.dispatchEvent(new Event('paint'));
        }
    }

    function remediesFor(spell, id) {
        const r = meta(id).remedy;
        if (!r) return { tags: [], tools: [] };
        // 不把父法术的实战记录套在触发法术上，也不拿整本记录替代波次记录。
        const direct = id === spell.id;
        const buff = direct && spell.types.applybuff > 0;
        const debuff = r.debuff || (direct && spell.targeting?.debuff > 0);
        if (Boolean(buff) === Boolean(debuff)) return { tags: [], tools: [] };
        const tools = r.actions.map(i => actions[i]).filter(a => (a.target === '敌方') === buff);
        return { tags: debuff ? r.tags : [], tools, buff, debuff };
    }

    function toolName(action) {
        const name = node('strong', 'atlas-tool-name');
        const url = data.remedies.icons?.[action.id];
        if (url) {
            const image = node('img');
            image.alt = '';
            image.loading = 'lazy';
            image.addEventListener('error', () => { image.hidden = true; });
            image.src = url;
            name.append(image);
        }
        name.append(action.name);
        return name;
    }

    const targetNames = { 队友: '可帮队友', 敌方: '敌方增益', 自身: '仅自身', 免疫: '免疫对照' };

    function toolCondition(a) {
        const roles = a.specs.length ? a.specs.join(' / ') : '全专精';
        let talent = a.talents.length ? '天赋 · ' + a.talents.map(t => t.name).join(' + ') : '';
        if (a.talents.length === 1 && a.talents[0].id === a.id) talent = '同名天赋';
        return [a.player, roles, talent, a.note].filter(Boolean).join(' · ');
    }

    function toolLine(a) {
        const item = node('div', 'atlas-tool-line');
        const title = toolName(a);
        title.title = '技能 #' + a.id;
        const condition = node('small', '', toolCondition(a));
        condition.title = a.talents.map(t => t.name + ' #' + t.id).join(' / ');
        item.append(title, tag(targetNames[a.target], 'atlas-aid'), node('span', '', a.kinds.join('、')), condition);
        return item;
    }

    function appendAnswers(item, tools, triggered) {
        // 同一技能可能有多种专精或天赋条件。行内只列一次，详情仍按条件逐条展示。
        const bySkill = new Map();
        for (const action of tools.filter(enabledAction)) {
            if (!bySkill.has(action.id)) bySkill.set(action.id, []);
            bySkill.get(action.id).push(action);
        }
        if (!bySkill.size) return;
        const answer = node('span', 'atlas-answer');
        if (triggered) answer.append(tag('应对触发技能'));
        for (const variants of bySkill.values()) {
            const first = variants[0];
            const pill = node('span', 'atlas-counter');
            pill.dataset.toolId = first.id;
            pill.title = variants.map(a => [a.name, targetNames[a.target], toolCondition(a)].join(' · ')).join('\n');
            pill.append(toolName(first));
            const notes = [];
            if (variants.every(a => a.target === '自身')) notes.push('自解');
            if (first.target === '免疫') notes.push('免疫对照');
            if (first.target === '敌方') notes.push('敌方增益');
            const talents = variants.map(a => a.talents.filter(t => t.id !== a.id).map(t => t.name).join(' + '));
            if (talents.every(Boolean)) notes.push('需' + [...new Set(talents)].join('或'));
            if (notes.length) pill.append(node('small', '', notes.join(' · ')));
            answer.append(pill);
        }
        if (bySkill.size <= 3) item.classList.add('atlas-answers-aside');
        item.append(answer);
    }

    function renderHandbook(rows) {
        const panel = at('handbook');
        panel.hidden = !solutionKeys.some(has);
        if (panel.hidden) return;
        const hits = new Map();
        for (const {spell, matched} of rows) {
            for (const action of remediesFor(spell, matched).tools) {
                if (!hits.has(action)) hits.set(action, new Set());
                hits.get(action).add(matched);
            }
        }
        const selected = actions.filter(enabledAction).sort((a, b) =>
            (hits.get(b)?.size || 0) - (hits.get(a)?.size || 0));
        const count = new Set(selected.map(a => a.id)).size;
        at('handbook-title').textContent = '职业技能速查 · ' + count + ' 个技能' +
            (!has('aid') && !has('tool') ? ' · 默认查玩家减益' : '');
        const tip = selected.some(a => a.target === '免疫') ? '免疫仅按学派对照，不保证能清除副本机制。' :
            '可选方案含互斥天赋。敌方增益、免疫清除请在「处理目标」单独选择。';
        const help = node('p', '', tip + ' 职业资料 ' + version);
        const lines = selected.map(a => {
            const item = toolLine(a);
            const total = hits.get(a)?.size || 0;
            item.insertBefore(node('span', 'atlas-match-count', total ? '匹配 ' + total + ' 种' : '未匹配'), item.lastChild);
            return item;
        });
        at('handbook-body').replaceChildren(help, ...lines);
    }

    function remedyDetails(spell, id) {
        const result = remediesFor(spell, id);
        const panel = node('section', 'atlas-evidence-block atlas-solutions');
        const selected = solutionKeys.some(has);
        const tools = result.tools.filter(a => selected ? enabledAction(a) : a.target !== '免疫');
        const kind = result.buff ? '敌方增益' : '玩家减益';
        const labels = [...new Set([meta(id).dispel, ...result.tags].filter(Boolean))];
        if ((!result.buff && !result.debuff) || (!labels.length && !tools.length)) return panel;
        panel.append(node('h3', '', kind + ' · ' + labels.join(' / ')));
        const note = result.buff ? '当前范围有施加增益记录' :
            (id === spell.id && spell.targeting?.debuff > 0 ? '当前范围有玩家减益记录' : '客户端负面光环标记');
        panel.append(node('p', '', (id === spell.id ? '' : '触发技能 #' + id + ' · ') + note +
            (result.buff && meta(id).remedy.no_steal ? ' · 不可偷取' : '')));
        if (result.tags.includes('移动限制')) {
            panel.append(node('p', '', '移动限制包含诱捕、定身和移动减缓。仅有减缓光环时，不计作诱捕。'));
        }
        if (!tools.length) {
            panel.append(node('p', '', '未匹配到明确的职业解法。'));
            return panel;
        }
        const list = node('details', 'atlas-handbook');
        list.open = selected;
        list.append(node('summary', '', '可用技能与天赋 · ' + new Set(tools.map(a => a.id)).size + ' 个技能'));
        const rows = node('div', '');
        rows.append(...tools.map(toolLine));
        list.append(rows);
        const hint = tools.some(a => a.target === '免疫') ? '免疫只对照学派，不能证明该减益能被清除。' :
            '按类型和机制匹配，含可选天赋。副本特殊限制及施放时机需以实战为准。';
        panel.append(list, node('p', '', hint));
        return panel;
    }

    function matches(spell, unit) {
        if (!accepts('pattern', v => (spell.targeting?.[v] || 0) > 0)) return false;
        const query = normalized(at('search').value).replace(/^#/, '');
        const ids = [spell.id, ...new Set((meta(spell.id).effects || []).map(effect => effect.trigger).filter(id => id && id !== spell.id))];
        return ids.find(id => {
            // 触发技能保留效果、学派、驱散和解法检索。施法和法反只判断主技能。
            if (id !== spell.id && (has('reflect') || Object.keys(extra).some(k => k !== 'received' && has(k)))) return false;
            const info = abilityFor(unit, id);
            const text = [id, unit.id, unit.name, unit.original, info.name, info.search_alias, info.original, info.description, info.mechanic,
                spell.id, spellName(spell), ...(unit.alias_ids || []), displayText(spell.original), info.name_original, info.description_original, unit.name_original,
                ...(spell.sections || []).flatMap(s => [sectionLabel(s), s.body, s.section, s.invalid_link, ...s.npcs])].some(value => normalized(value).includes(query));
            if (!text || !accepts('school', v => info.school?.includes(v)) ||
                !accepts('alert', v => meta(spell.id).alerts?.includes(v)) ||
                !accepts('dispel', v => info.dispel === v)) return false;
            if (has('debuff') || solutionKeys.some(has)) {
                const result = remediesFor(spell, id);
                if (!accepts('debuff', v => result.tags.includes(v)) ||
                    (solutionKeys.some(has) && !result.tools.some(enabledAction))) return false;
            }
            if (!accepts('effect', effect => {
                const client = info.effects?.some(item => item.kind === effect ||
                    (effect === 'direct_damage' && damageKinds[item.effect]) ||
                    (effect === 'aura' && ['dot', 'hot', 'area_periodic'].includes(item.kind)));
                const observed = id === spell.id && (
                    (effect === 'cast' && (spell.types.cast || spell.types.begincast)) ||
                    (['interrupt', 'heal', 'summon'].includes(effect) && spell.types[effect])
                );
                const bleed = effect === 'bleed' && info.bleed;
                return client || observed || bleed;
            })) return false;
            const a = info.assessment;
            if (!accepts('style', v => v === castStyle(spell)) ||
                !accepts('target', v => v === 'unknown' ? !a?.targets.length : a?.targets.includes(Number(v))) ||
                !accepts('kick', v => kickMatches(spell, v)) ||
                !accepts('inflict', v => a?.controls.includes(v))) return false;
            return accepts('reflect', v => {
                if (v === 'paired') return localPatterns(unit, spell).some(row => row.pairs?.length);
                return v === 'allowed' ? a?.reflection.includes(v) : reflection(info) === v;
            });
        });
    }

    function availableRows() {
        const candidates = sourceEntries();
        const rows = [];
        for (const unit of candidates) {
            if (!acceptsNPC(unit.id)) continue;
            for (const spell of unit.spells) {
                const hosts = state.mode === 'catalog' && parents.get(spell);
                const own = (!state.npcs.size || state.npcs.has(unit.id)) && accepts('role', v => v === unit.role);
                const linked = hosts && accepts('role', v => v === 'boss') &&
                    (!state.npcs.size || hosts.some(id => state.npcs.has(id)));
                if (!own && !linked) continue;
                const matched = matches(spell, unit);
                if (matched) rows.push({ unit, spell, matched });
            }
        }
        return rows.sort((a, b) => (b.spell.types.interrupt || 0) - (a.spell.types.interrupt || 0) ||
            a.unit.name.localeCompare(b.unit.name, 'zh') || a.spell.id - b.spell.id);
    }

    function triggerSummary(spell, id) {
        const info = meta(id);
        const values = ['触发 ' + (info.name || '技能') + ' #' + id, info.school?.join('/'),
            ...(info.effects || []).map(e => label[e.kind]), ...(info.assessment?.controls || []).map(k => cc[k]),
            info.dispel, info.bleed && '流血', ...remediesFor(spell, id).tags];
        return [...new Set(values.filter(Boolean))].join(' · ');
    }

    function measurements(info) {
        const values = [];
        if (info.school?.length) values.push(info.school.join(' / '));
        if (info.range?.includes(50000)) values.push('任意地点范围字段');
        else if (info.range?.length) values.push(info.range.join(' / ') + ' 码距离');
        if (info.radius?.length) values.push(info.radius.join(' / ') + ' 码半径');
        return values;
    }

    function renderRows(rows, destination) {
        const result = document.createDocumentFragment();
        if (!rows.length) {
            let message = '当前范围没有匹配的技能。';
            if (state.loading) message = '正在读取该场次…';
            else if (state.error) message = state.error;
            result.append(node('p', 'atlas-empty', message));
        }
        const names = new Set();
        const repeated = new Set();
        for (const { spell } of rows) {
            const title = spellName(spell);
            if (names.has(title)) repeated.add(title);
            names.add(title);
        }
        for (const row of rows) {
            const { unit, spell, matched } = row;
            const info = abilityFor(unit, spell.id);
            const same = state.selection?.unit.id === unit.id && state.selection?.spell.id === spell.id;
            const item = button('atlas-skill', '', () => {
                at('list').querySelector('.atlas-skill[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false');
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
            const group = spell.sections?.[0]?.group;
            const caption = destination === at('list') ? owner(unit) + (spell.id > 0 ? ' · #' + spell.id : '') :
                row.related && unit.role !== 'encounter' ? owner(unit) :
                spell.id > 0 && repeated.has(spellName(spell)) ? '#' + spell.id : '';
            if (caption) name.append(node('small', '', caption));
            if (unit.role === 'encounter' && group && group !== unit.name) name.append(node('small', '', group));
            const copy = node('span', 'atlas-skill-effect');
            const summary = description(unit, spell, info);
            if (summary) {
                copy.append(node('span', 'atlas-summary', summary));
                if (summary === info.description) translated(copy.firstChild, info.description_original);
            }
            const a = info.assessment;
            const kinds = new Set((info.effects || []).map(e => e.kind));
            const details = [info.school?.join('/'),
                kinds.has('aura') && !summary && !a?.controls.length ? '光环' : '',
                kinds.has('trigger') && !summary ? '触发技能' : '',
                ...['direct_damage', 'leech', 'weapon_percent', 'dot', 'hot', 'heal', 'area_periodic', 'summon', 'remove_aura'].filter(k => kinds.has(k)).map(k => label[k]),
                ...(a?.controls || []).map(k => cc[k]), ...(a?.targets || []).map(k => selectors[k])].filter(Boolean);
            if (details.length) copy.append(node('small', '', [...new Set(details)].join(' · ')));
            if (matched !== spell.id) copy.append(node('strong', 'atlas-summary', triggerSummary(spell, matched)));
            const badges = combatTags(spell);
            const insights = observations(unit, spell);
            for (const badge of insights.badges) badges.append(tag(badge, 'atlas-dispel'));
            const t = spell.targeting;
            if (!insights.badges.some(b => b.startsWith('点名')) && (t?.tank || t?.non_tank)) {
                const badge = tag('坦 ' + t.tank + ' · 非坦 ' + t.non_tank, 'atlas-target-counts');
                badge.title = targetingText(spell);
                badges.append(badge);
            }
            for (const key of meta(spell.id).alerts || []) {
                if (['deadly', 'important', 'enrage'].includes(key)) {
                    badges.append(tag(alerts[key], 'atlas-journal'));
                }
            }
            if (info.dispel) badges.append(tag(info.dispel, 'atlas-dispel'));
            if (info.bleed) badges.append(tag('流血'));
            const solution = remediesFor(spell, spell.id);
            for (const kind of solution.tags) {
                if (!['移动限制', '控制效果', '流血', '持续伤害'].includes(kind)) badges.append(tag(kind, 'atlas-debuff'));
            }
            const seen = new Set(details);
            for (const badge of [...badges.children]) {
                if (seen.has(badge.textContent)) badge.remove();
                else seen.add(badge.textContent);
            }
            item.append(icon(meta(spell.id)), name, copy, badges);
            if (solutionKeys.some(has)) appendAnswers(item, remediesFor(spell, matched).tools, matched !== spell.id);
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
        const title = at('detail').querySelector('h2');
        title.textContent = spellName(spell);
        translated(title, ability.name_original);
        const head = node('div', 'atlas-detail-icon');
        const skillIcon = icon(ability);
        if (skillIcon.firstElementChild) skillIcon.firstElementChild.loading = 'eager';
        const group = unit.role === 'encounter' && spell.sections?.[0]?.group;
        const subtitle = [owner(unit), group && group !== unit.name ? group : '', spell.id > 0 ? '#' + spell.id : ''].filter(Boolean);
        head.append(skillIcon, translated(node('p', '', subtitle.join(' · ')), unit.name_original));
        const text = description(unit, spell, ability);
        const body = [head];
        if (text) body.push(translated(node('p', 'atlas-description', text),
            text === ability.description ? ability.description_original : ''));
        const entry = spell.sections?.[0];
        if (entry?.invalid_link) body.push(node('small', '', '原链接 #' + entry.invalid_link + ' 指向不符，未采用其效果。'));
        else if (entry?.linked && !ability.name && !ability.assessment?.effects?.length) {
            body.push(node('small', '', '暂无同版法术数据'));
        }
        const insights = observations(unit, spell);
        if (insights.notes.length) {
            const panel = node('details', 'atlas-evidence-block');
            panel.append(node('summary', '', '实战观察 · ' + (insights.badges.join(' · ') || '查看依据')));
            for (const text of insights.notes) panel.append(node('p', '', text));
            body.push(panel);
        }
        body.push(spellEvidence(spell));
        if (ability.description_from_spell_id) body.push(node('small', '', '关联技能 #' + ability.description_from_spell_id));
        if (ability.source_text && !spell.sections?.some(s => !s.linked && s.body)) {
            const original = node('details', 'atlas-original');
            original.append(node('summary', '', '查看正文原文'), node('p', 'atlas-description', ability.source_text));
            body.push(original);
        }
        const attributes = node('dl', 'atlas-attributes');
        detailsField(attributes, '目标实测', targetingText(spell));
        detailsField(attributes, '预警', (ability.alerts || []).map(k => alerts[k]).join(' · '));
        detailsField(attributes, '学派与范围', measurements(ability).join(' · '));
        detailsField(attributes, '目标光环驱散分类', ability.dispel);
        detailsField(attributes, '机制', ability.bleed && !ability.mechanic ? '流血' : ability.mechanic);
        for (const effect of ability.effects || []) {
            const entries = [...(effect.targets || []).map(selectorName), effect.tick > 0 ? (effect.tick / 1000) + ' 秒一跳' : '',
                effect.duration > 0 ? '持续 ' + (effect.duration / 1000) + ' 秒' : ''];
            if (effect.trigger) entries.push('触发 ' + (meta(effect.trigger).name || '技能') + ' #' + effect.trigger);
            detailsField(attributes, label[effect.kind] || effect.kind, entries.filter(Boolean).join(' · ') || '客户端效果 ' + effect.effect);
        }
        if (attributes.childElementCount) body.push(attributes);
        if (matched !== spell.id) {
            const child = meta(matched);
            const panel = node('section', 'atlas-evidence-block');
            panel.append(node('h3', '', triggerSummary(spell, matched)));
            if (child.description) panel.append(node('p', '', readableText(child.description, child.dynamic, unit)));
            const answers = remedyDetails(spell, matched);
            if (answers.childElementCount) panel.append(answers);
            body.push(panel);
        }
        const solutions = remedyDetails(spell, spell.id);
        if (solutions.childElementCount) body.push(solutions);
        if (!unit.journal && received(unit.id).length) body.push(controlDetails(unit));
        const evidence = node('section', 'atlas-evidence-block');
        evidence.append(node('h3', '', '实测记录'));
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
        if (spell.evidence.length) body.push(evidence);
        if (!unit.journal && (state.mode !== 'review' || unit.points.length)) body.splice(1, 0, button('atlas-inline', '在地图定位', () => {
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
        const options = data.units.filter(unit => (present.has(unit.id) && !folded.has(unit.id)) || state.npcs.has(unit.id));
        const selected = options.filter(unit => present.has(unit.id) && state.npcs.has(unit.id) && acceptsNPC(unit.id));
        at('npc-proof').replaceChildren(...selected.filter(unit => !unit.journal && received(unit.id).length).map(controlDetails));
        const matching = options.filter(unit => acceptsNPC(unit.id)).filter(unit => !search || [unit.id, unit.name, unit.original, encounters.get(unit.id), ...(unit.alias_ids || [])].some(v => normalized(v).includes(search)));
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
            const title = translated(node('span', '', unit.name), unit.name_original);
            appendControlTags(title, unit);
            row.append(input, title, node('small', '', unitLabel(unit)));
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
            : '暂无该副本的实战样本';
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
                ' · ' + (current.encounter
                    ? (current.kill ? '首领击杀' : '首领未击杀') + (current.attempt > 1 ? ' · 第 ' + current.attempt + ' 次交战' : '')
                    : 'WCL 拉怪窗口') +
                ' · ' + count + ' 个实例' + (current.end - current.start >= 150000 ? ' · 较长 WCL 窗口' : '')
            : state.wave === 'outside' ? '未归波次 · ' + count + ' 个有记录实例'
            : '整场 · ' + windows.length + ' 个 WCL 窗口' + (review?.counts?.unassigned ? ' · ' + review.counts.unassigned + ' 条技能计数未归波次' : ''));
        if (review && state.wave === 'all' && review.reflect_hits?.length) {
            const hits = review.reflect_hits.filter(hit => !state.npcs.size || state.npcs.has(hit.npc));
            if (hits.length) {
                const first = hits[0].time;
                const total = (review.patterns || []).filter(r => !state.npcs.size || state.npcs.has(r.npc))
                    .reduce((n, r) => n + (r.pairs?.length || 0), 0);
                const note = total ? '其中 ' + total + ' 次有配对候选' : '未关联技能';
                at('wave-message').append(' · ', link('23920 伤害事件 ' + hits.length + ' 次（' + note + '）↗',
                    runLink(scopedRun(), Math.max(0, first - 500), first + 1000)));
            }
        }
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
                placeDot(markers, boss.x, boss.y, boss.name, 'atlas-marker-journal', () => {
                    const unit = entries.find(item => item.role === 'boss' && (item.name === boss.name || encounters.get(item.id) === boss.name));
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

    function renderDirectory(filteredRows) {
        const catalog = state.mode === 'catalog';
        const filtered = state.directory && (state.npcs.size || filters.some(has));
        const groups = new Map();
        const candidates = sourceEntries();
        const rows = filtered ? filteredRows : candidates.flatMap(unit =>
            unit.spells.map(spell => ({ unit, spell, matched: spell.id })));
        function add(id, row) {
            if (!groups.has(id)) groups.set(id, []);
            groups.get(id).push(row);
        }
        for (const row of rows) {
            const { unit, spell } = row;
            if (!folded.has(unit.id) && (!state.npcs.size || state.npcs.has(unit.id)) &&
                    accepts('role', role => role === unit.role)) add(unit.id, row);
            if (!catalog) continue;
            for (const id of parents.get(spell) || []) {
                if (state.npcs.size && !state.npcs.has(id) && !state.npcs.has(unit.id)) continue;
                if (!folded.has(unit.id) && (!accepts('role', role => role === 'boss') ||
                        (state.npcs.size && !state.npcs.has(id)))) continue;
                add(id, { ...row, related: true });
            }
        }
        const entries = candidates.filter(unit => !folded.has(unit.id) && (!filtered || groups.has(unit.id)));
        const time = unit => (catalog ? unit.first_progress : unit.first) ?? Infinity;
        // 进度相同时保留投影的角色与编号顺序，无场次时沿用手册顺序。
        if (data.runs.length) entries.sort((a, b) => time(a) - time(b) || 0);
        at('results').textContent = entries.length + ' 种怪物';
        at('order').textContent = !data.runs.length ? '按遭遇顺序查看技能' :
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
            if (duplicateNames.has(unit.name)) title.append(node('small', '', unitLabel(unit)));
            if (unit.role === 'boss' || unit.role === 'encounter') {
                header.classList.add('atlas-boss');
                title.prepend(tag(unit.id < 0 ? '关联机制' : '★ 首领', 'atlas-boss-mark'));
            }
            if (unit.portrait) title.prepend(portrait(unit));
            appendControlTags(title, unit);
            const progress = !catalog && Number.isFinite(time(unit)) ? timestamp(time(unit) / 1000) : '';
            const hint = unit.instances > 1 ? unit.instances + ' 个实例' : '';
            const rows = groups.get(unit.id) || [];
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
            tools.append(node('span', '', unit.id < 0 ? '施法单位未确认' : 'NPC #' + [unit.id, ...(unit.alias_ids || [])].join(' / #')));
            if (!unit.journal && received(unit.id).length) tools.append(controlDetails(unit));
            panel.append(tools);
            const own = rows.filter(row => !row.related);
            const related = rows.filter(row => row.related);
            if (own.length) {
                const skills = node('div');
                renderRows(own, skills);
                panel.append(skills);
            }
            if (related.length) {
                const skills = node('div');
                renderRows(related, skills);
                panel.append(node('div', 'atlas-unit-tools', '关联机制'), skills);
            }
            if (!rows.length) panel.append(node('p', 'atlas-empty', '当前范围没有记录到该怪物的技能。'));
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
        const flat = showingSkills();
        const rows = flat || (state.directory && (state.npcs.size || filters.some(has))) ? availableRows() : [];
        renderHandbook(rows);
        renderScope();
        renderNPCs();
        menus.filter(m => m.open).forEach(placeMenu);
        at('view').textContent = flat ? '返回怪物列表' : '全部技能';
        at('order').hidden = Boolean(flat);
        root.querySelector('#atlas-results-title').textContent = flat ? '技能清单' : '怪物列表';
        if (flat) {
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
        } else renderDirectory(rows);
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
                if (['player', 'spec', 'aid'].includes(key)) syncRemedyOptions();
                changed();
            });
            const chip = node('label');
            chip.append(input, node('span', '', option.textContent));
            choices.append(chip);
        }
        label.replaceWith(group);

        group.addEventListener('paint', paint);
        group.addEventListener('reset', () => {
            picked.clear();
            choices.querySelectorAll('input').forEach(input => { input.checked = false; });
            paint();
        });
        paint();
    }
    syncRemedyOptions();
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
        syncRemedyOptions();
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
