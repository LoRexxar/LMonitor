(() => {
    'use strict';
    const el = id => document.getElementById('cast-' + id);
    const field = id => document.getElementById('simc-sim-' + id);
    const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
    const title = step => step.skill || '等待 ' + step.wait / 1000 + ' 秒';
    const modeName = mode => mode === 'only' ? '历史模式 · 一遍后停手' :
        mode === 'sequence' ? '按序列结束 · 完成即停' : '按时间结束 · 编排一次后接所选 APL';
    const onlyRule = '每步只试一次，打完停手。自动攻击、宠物和持续效果可继续，整场 DPS 包含空等时间。';
    const button = (key, label, text, disabled = false) =>
        `<button type="button" data-cp="${key}" aria-label="${esc(label)}" title="${esc(label)}" ${disabled ? 'disabled' : ''}>${text}</button>`;

    function actualName(event, labels = {}) {
        const token = event.action_en || event.action;
        return event.action && event.action !== token ? event.action : labels[token] || token;
    }

    function report(plan, data, labels = {}) {
        if (!plan || plan.mode === 'default') return '';
        const sample = data?.sample_sequence || [];
        const casts = new Map();
        const names = new Map(sample.filter(r => r.action_en).map(r => [r.action_en,r.action]));
        sample.forEach(row => {
            const m = /^lm_cast_(\d+)$/.exec(row.action_list_en || row.action_list);
            if (m) casts.set(Number(m[1]), row);
        });
        const last = Math.max(0, ...casts.keys());
        const rows = plan.steps.map((step, i) => {
            const row = casts.get(i + 1);
            const missing = !sample.length ? '暂无样本' : !last ? '未记录序列步骤' : i + 1 < last ? '跳过 · 未施放' : '未记录 · 可能跳过或战斗结束';
            const actual = step.wait ? '等待' : row && actualName(row, labels);
            const planned = labels[step.skill] || names.get(step.skill) || title(step);
            const variant = step.skill && row?.action_en && row.action_en !== step.skill;
            return `<li><div class="cp-bar"><strong>${i+1} · ${esc(variant ? planned + ' → ' + actual : planned)}</strong>
                ${row ? '<b>' + esc(row.time) + '　' + esc(actual) + '</b>' : '<small>' + missing + '</small>'}</div>
                ${row ? '<details><summary>' + esc(row.resources || '资源未记录') + '</summary>增益 · ' + esc(row.buffs || '未记录') + '</details>' : ''}</li>`;
        }).join('');
        return `<section class="cp cp-report"><div class="cp-bar"><strong>${modeName(plan.mode)}</strong><b>${casts.size} / ${plan.steps.length} 步有记录</b></div>
            ${plan.mode === 'only' ? '<p>'+onlyRule+'</p>' : ''}
            <p>实际平均时长：${esc(data?.mean_duration ?? '未记录')} 秒。下列时间来自代表轮，DPS 为整场统计。${data?.sample_truncated?'代表轮记录达到原生容量或 2000 条展示上限，后续步骤无法判定。':''}更多记录请查看模拟报告。</p><ol>${rows}</ol></section>`;
    }
    const drafts = new Map();
    let key = '', spec = '', ptr = false, steps = [], history = [], skills = new Map();
    let dragged = null, serial = 0, loaded = false, noApl = false;
    function sync() {
        const entry = el('entry');
        if (entry) entry.hidden = field('mode')?.value !== 'normal';
        window.SimcCastPage?.summary();
    }
    function snapshot() {
        return {mode:el('end').value, steps:steps.slice()};
    }
    function storePlan() {
        if (!spec) return;
        const owner = document.getElementById('simc-workbench-import-panel').dataset.castOwner;
        drafts.set(key,snapshot());
        try { localStorage.setItem('simc.cast.v1.'+owner+'.plan.'+key, JSON.stringify(snapshot())); }
        catch { notice('浏览器存储空间不足，本次编排仅保留在当前页面。',true); }
    }
    function bind(next, isPtr, restored) {
        if (!el('editor')) return;
        const nextKey = next + ':' + isPtr;
        if (key !== nextKey || restored !== undefined) {
            storePlan();
            key = nextKey; spec = next; ptr = isPtr;
            let saved = restored || drafts.get(key);
            const owner = document.getElementById('simc-workbench-import-panel').dataset.castOwner;
            if (!saved && spec) {
                try { saved=JSON.parse(localStorage.getItem('simc.cast.v1.'+owner+'.plan.'+key)); } catch {}
            }
            steps = Array.isArray(saved?.steps) ? saved.steps.slice() : []; history = [];
            const end=el('end');
            end.querySelector('option[value=only]')?.remove();
            if (saved?.mode==='only') end.add(new Option(modeName('only'),'only'));
            end.value=['only','sequence'].includes(saved?.mode) ? saved.mode : 'timed';
            el('search').value = '';
            notice(''); rule(); load();
        } else if (noApl !== !!field('apl-list').dataset.empty) load();
        sync();
    }
    function notice(msg, error=false) {
        el('feedback').textContent = msg;
        el('feedback').classList.toggle('cp-error', error);
    }
    function icon(s) {
        const src = skills.get(s.skill)?.icon;
        return `<span class="cp-icon">${esc(s.skill ? (skills.get(s.skill)?.name || s.skill)[0] : '◷')}${src ? '<img alt="" draggable="false" src="' + esc(src) + '">' : ''}</span>`;
    }
    function pool() {
        const query = el('search').value.trim().toLowerCase();
        const shown = [...skills.values()].filter(s => (s.name + ' ' + s.skill).toLowerCase().includes(query));
        el('total').textContent = shown.length + ' 项';
        el('pool').innerHTML = shown.map(s => `<button type="button" data-skill="${esc(s.skill)}" draggable="true" aria-label="添加${esc(s.name)}">
            ${icon(s)}<span>${esc(s.name)}${s.name !== s.skill ? '<small>' + esc(s.skill) + '</small>' : ''}</span><b>＋</b></button>`).join('') ||
            (skills.size ? '<p>未找到匹配项，试试技能名中的一个字。</p>' : '<p>该专精暂无可用的系统技能，请换一个专精。</p>');
    }
    function render(index, focus) {
        el('count').textContent = '施法顺序 · ' + steps.length + ' 步';
        el('editor').querySelector('[data-cp="clear"]').disabled = !steps.length;
        el('editor').querySelector('[data-cp="undo"]').disabled = !history.length;
        el('list').innerHTML = steps.map((s, i) => {
            const name = skills.get(s.skill)?.name || title(s);
            return `<div class="cp-step${s.skill && !skills.has(s.skill) ? ' cp-invalid' : ''}" data-index="${i}" draggable="true">
                <small>${i+1}</small>${icon(s)}<span>${esc(name)}</span>
                ${button('up','上移第' + (i+1) + '步','↑',!i)}${button('down','下移第' + (i+1) + '步','↓',i===steps.length-1)}${button('remove','移除第' + (i+1) + '步','×')}</div>`;
        }).join('') || '<div class="cp-empty"><strong>从一个技能开始</strong><p>点击技能可重复添加，拖动可插入指定位置。也可用上下箭头改序。</p></div>';
        const row = el('list').children[index];
        if (row) {
            const list = el('list');
            const delta = row.getBoundingClientRect().top - list.getBoundingClientRect().top;
            list.scrollTop += Math.min(0,delta) || Math.max(0,delta+row.offsetHeight-list.clientHeight);
        }
        if (focus && row) {
            const dest = row.querySelector('[data-cp="' + focus + '"]:enabled') || row.querySelector('button:enabled');
            dest?.focus({preventScroll:true});
        }
    }
    function update(next, index, msg, focus) {
        history.push(steps);
        if (history.length > 50) history.shift();
        steps = next;
        storePlan();
        render(index, focus);
        notice(msg);
        if (matchMedia('(max-width:700px)').matches) {
            const row=el('list').children[index];
            if (row && (row.getBoundingClientRect().bottom > innerHeight - 85 || row.getBoundingClientRect().top < 80))
                row.scrollIntoView({block:'center'});
        }
    }
    function insert(step, at=steps.length) {
        const next = steps.slice();
        next.splice(at,0,step);
        update(next,at,'第 ' + (at+1) + ' 步已添加 · ' + (skills.get(step.skill)?.name || title(step)));
    }
    function move(i,j,focus) {
        if (i === j) return;
        const next = steps.slice();
        next.splice(j,0,next.splice(i,1)[0]);
        update(next,j,'已移到第 ' + (j+1) + ' 步',focus);
    }
    function rule() {
        const mode=el('end').value;
        el('rule').textContent = mode === 'only' ? onlyRule : mode === 'sequence' ?
            (sequenceBackend && String(sequenceBackend)===field('backend').value ? (sequenceBusy ? '专用引擎忙碌，提交后排队执行。' : '') : '专用引擎未就绪，请稍后重试或切换按时间结束。') +
            '每步只试一次。最后一次读条、引导、公共冷却或等待结束即停，不计之后的伤害。忽略时间设置，超出保护时限或耗时为零则报错。' :
            '每步只试一次，不可用则跳过。提前完成就接所选 APL，到设定时间立即结束。';
        el('tools').querySelector('[data-cp=burst]').hidden=mode==='sequence';
    }
    let sequenceBackend, sequenceBusy;
    async function refreshSequence() {
        if (!spec || el('end').value!=='sequence') return;
        const ticket=serial;
        try {
            const response=await fetch('/api/simc-apl-candidates/?'+new URLSearchParams({spec,sequence_status:'1'}),{cache:'no-store'});
            const data=await response.json();
            if (ticket===serial) { sequenceBackend=data.sequence_backend; sequenceBusy=data.sequence_busy; }
        } catch {
            if (ticket===serial) sequenceBackend=null;
        }
        rule();
    }
    async function fetchSkills() {
        const q = new URLSearchParams({spec, use_ptr:ptr ? '1':'0', cast_skills:'1'});
        const res = await fetch('/api/simc-apl-candidates/?'+q);
        const data = await res.json();
        if (!res.ok || !data.success) throw new Error();
        return {pool:new Map(data.data.map(s => [s.skill,s])), backend:data.sequence_backend,busy:data.sequence_busy};
    }
    async function load() {
        const ticket = ++serial;
        loaded = false;
        skills.clear();
        el('search').disabled = true;
        el('pool').textContent = '正在加载技能…';
        el('total').textContent = '';
        render();
        const empty = field('apl-list')?.dataset.empty;
        noApl = !!empty;
        if (!spec || field('apl-list')?.disabled) {
            el('pool').textContent = empty || '请先选择角色并等待专精和 APL 加载完成。'; return;
        }
        try {
            const rows = await fetchSkills();
            if (ticket !== serial) return;
            skills = rows.pool;
            sequenceBackend=rows.backend; sequenceBusy=rows.busy; rule();
            el('search').disabled = false;
            loaded = true;
            pool(); render(); sync();
        } catch {
            if (ticket === serial) el('pool').innerHTML = button('retry','重试加载技能','技能加载失败，重试');
        }
    }
    function plan(current) {
        if (!el('editor')) return null;
        if (spec !== current || !loaded) throw new Error('请等待当前专精的技能加载完成。');
        if (!steps.some(s => s.skill)) throw new Error('至少添加一个施法技能。');
        const invalid = steps.findIndex(s => s.skill && !skills.has(s.skill));
        if (invalid >= 0) {
            render(invalid,'remove');
            throw new Error('第 ' + (invalid+1) + ' 步不在技能池内，请移除后重新选择。');
        }
        return snapshot();
    }
    function init() {
        const root = el('tools');
        if (!root) return;
        window.addEventListener('pagehide',storePlan);
        render(); rule();
        el('pool').textContent = '请展开角色与战斗设置，选择专精后加载技能。';
        root.addEventListener('error',e => { if (e.target.tagName === 'IMG') e.target.hidden = true; },true);
        el('search').addEventListener('input',pool);
        el('end').addEventListener('change',()=>{ rule(); storePlan(); sync(); refreshSequence(); });
        window.addEventListener('focus',refreshSequence);
        field('backend').addEventListener('change',rule);
        root.addEventListener('click', e => {
            const target = e.target.closest('button');
            if (!target) return;
            if (target.dataset.skill) return insert({skill:target.dataset.skill});
            const i = Number(target.closest('[data-index]')?.dataset.index);
            switch(target.dataset.cp) {
                case 'retry': return load();
                case 'burst':
                    field('time').value = 30;
                    field('time').dispatchEvent(new Event('input',{bubbles:true}));
                    window.syncSimcFightPresetFromInputs?.();
                    return notice('已设为 30 秒，目标数保持不变。');
                case 'clear': return update([],0,'已清空，可撤销。');
                case 'undo': steps=history.pop(); storePlan(); render(); return notice('已恢复上一步。');
                case 'up': return move(i,i-1,'up');
                case 'down': return move(i,i+1,'down');
                case 'remove': return update(steps.filter((_,j)=>i!==j),Math.min(i,steps.length-2),'已移除第 '+(i+1)+' 步','remove');
                case 'wait': {
                    const input = el('delay');
                    if (!input.value || !input.checkValidity()) {
                        input.focus(); return notice('等待可设 0.1 至 10 秒，精确到 0.1 秒。',true);
                    }
                    return insert({wait:Math.round(input.valueAsNumber*1000)});
                }
            }
        });
        root.addEventListener('dragstart',e=>{
            const node=e.target.closest('[draggable=true]');
            if (!node) return;
            dragged=node.dataset;
            e.dataTransfer.setData('text/plain',dragged.skill || dragged.index);
        });
        const list=el('list');
        const clean=()=>list.querySelectorAll('.cp-before,.cp-after').forEach(n=>n.classList.remove('cp-before','cp-after'));
        root.addEventListener('dragend',()=>{ dragged=null; clean(); });
        list.addEventListener('dragover', e=>{
            if (!dragged) return;
            e.preventDefault(); clean();
            const row=e.target.closest('[data-index]');
            if (row) row.classList.add(e.clientY < row.getBoundingClientRect().top+row.offsetHeight/2 ? 'cp-before':'cp-after');
        });
        list.addEventListener('drop',e=>{
            if (!dragged) return;
            e.preventDefault();
            const row=e.target.closest('[data-index]');
            const at=row ? Number(row.dataset.index)+Number(row.classList.contains('cp-after')) : steps.length;
            clean();
            const from=Number(dragged.index);
            if (dragged.skill) insert({skill:dragged.skill},at);
            else move(from,at>from ? at-1 : at);
            dragged=null;
        });
        sync();
    }
    function importSteps(list) {
        if (!loaded || !list.length || list.some(s=>!skills.has(s.skill))) return notice('请核对当前专精和技能池。',true);
        update(list,0,'已装入实际起手，可撤销或继续修改。');
        el('list').scrollTop=0;
    }
    window.SimcCastPlan = {bind, sync, report, actualName, plan, snapshot, importSteps};
    init();
})();
