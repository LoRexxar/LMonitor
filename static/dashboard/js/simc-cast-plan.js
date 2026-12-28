(() => {
    'use strict';
    const el = id => document.getElementById('cast-' + id);
    const field = id => document.getElementById('simc-sim-' + id);
    const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
    const title = step => step.skill || '等待 ' + step.wait / 1000 + ' 秒';
    const modeName = mode => mode === 'only' ? '仅观察序列' : '起手后接原 APL';
    const onlyRule = '每步只试一次，打完停手。自动攻击、宠物和持续效果可继续，整场 DPS 包含空等时间。';
    const button = (key, label, text, disabled = false) =>
        `<button type="button" data-cp="${key}" aria-label="${esc(label)}" title="${esc(label)}" ${disabled ? 'disabled' : ''}>${text}</button>`;

    function report(plan, data, labels = {}) {
        if (!plan) return '';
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
            const actual = step.wait ? '等待' : row?.action;
            return `<li><div class="cp-bar"><strong>${i+1} · ${esc(labels[step.skill] || names.get(step.skill) || title(step))}</strong>
                ${row ? '<b>' + esc(row.time) + '　' + esc(actual) + '</b>' : '<small>' + missing + '</small>'}</div>
                ${row ? '<details><summary>' + esc(row.resources || '资源未记录') + '</summary>增益 · ' + esc(row.buffs || '未记录') + '</details>' : ''}</li>`;
        }).join('');
        return `<section class="cp cp-report"><div class="cp-bar"><strong>${modeName(plan.mode)}</strong><b>${casts.size} / ${plan.steps.length} 步有记录</b></div>
            ${plan.mode === 'only' ? '<p>'+onlyRule+'</p>' : ''}
            <p>左侧为计划，时间来自代表性单轮，不代表全部轮次。DPS 为整场统计。完整时间轴见模拟报告。</p><ol>${rows}</ol></section>`;
    }
    const drafts = new Map();
    let key = '', spec = '', ptr = false, enabled = false, steps = [], history = [], skills = new Map();
    let dragged = null, burst = false, serial = 0;
    function sync() {
        if (!el('tools')) return;
        el('tools').hidden = field('mode')?.value !== 'normal';
        const saved = drafts.get(key);
        el('summary').hidden = !enabled;
        el('tools').querySelector('[data-cp="off"]').setAttribute('aria-pressed', String(!enabled));
        el('tools').querySelector('[data-cp="edit"]').setAttribute('aria-pressed', String(enabled));
        if (enabled && saved) {
            el('summary').innerHTML = `<div class="cp-bar"><strong>${modeName(saved.mode)} · ${saved.steps.length} 步</strong>${button('edit','编辑序列','编辑')}</div>
                <p>${saved.steps.slice(0, 5).map(s => esc(skills.get(s.skill)?.name || title(s))).join(' → ')}${saved.steps.length > 5 ? ' …' : ''}</p>
                ${saved.mode === 'only' ? '<p>'+onlyRule+'</p>' : ''}`;
        }
    }
    function bind(next, isPtr, restored) {
        const nextKey = next + ':' + isPtr;
        if (key !== nextKey || restored !== undefined) {
            el('editor')?.close();
            serial++;
            key = nextKey; spec = next; ptr = isPtr;
            skills.clear();
            enabled = !!restored;
            if (restored) {
                drafts.set(key, {mode: restored.mode, steps: restored.steps.map(s => s.skill ? {skill:s.skill} : {wait:s.wait})});
                const ticket = serial;
                fetchSkills().then(rows => {
                    if (ticket === serial) { skills = rows; sync(); }
                }).catch(() => { /* 暂用冻结的技能标识，打开编辑器时可重试。 */ });
            }
        }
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
        el('count').textContent = '施法顺序 · ' + steps.length + '/40';
        el('editor').querySelector('[data-cp="clear"]').disabled = !steps.length;
        el('editor').querySelector('[data-cp="undo"]').disabled = !history.length;
        el('list').innerHTML = steps.map((s, i) => {
            const name = skills.get(s.skill)?.name || title(s);
            return `<div class="cp-step${s.skill && !skills.has(s.skill) ? ' cp-invalid' : ''}" data-index="${i}" draggable="true">
                <small>${i+1}</small>${icon(s)}<span>${esc(name)}</span>
                ${button('up','上移第' + (i+1) + '步','↑',!i)}${button('down','下移第' + (i+1) + '步','↓',i===steps.length-1)}${button('remove','移除第' + (i+1) + '步','×')}</div>`;
        }).join('') || '<div class="cp-empty"><strong>从一个技能开始</strong><p>点击技能可重复添加，拖动可插入指定位置。也可用上下箭头改序。</p></div>';
        const row = el('list').children[index];
        row?.scrollIntoView({block:'nearest'});
        if (focus && row) {
            const dest = row.querySelector('[data-cp="' + focus + '"]:enabled') || row.querySelector('button:enabled');
            dest?.focus({preventScroll:true});
        }
    }
    function update(next, index, msg, focus) {
        if (next.length > 40) return notice('已达 40 步，请先移除一步。',true);
        history.push(steps);
        if (history.length > 50) history.shift();
        steps = next;
        render(index, focus);
        notice(msg);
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
        el('rule').textContent = el('end').value === 'only' ? onlyRule :
            '保留原战前准备。起手只执行一遍，随后按当前 APL 循环。';
    }
    async function fetchSkills() {
        const q = new URLSearchParams({spec, use_ptr:ptr ? '1':'0', cast_skills:'1'});
        const res = await fetch('/api/simc-apl-candidates/?'+q);
        const data = await res.json();
        if (!res.ok || !data.success) throw new Error();
        return new Map(data.data.map(s => [s.skill,s]));
    }
    async function open() {
        const ticket = ++serial;
        const saved = drafts.get(key);
        steps = saved?.steps.slice() || []; history = []; burst = false;
        el('source').textContent = (ptr ? 'PTR' : '正式服') + ' · ' + (field('apl-list')?.selectedOptions[0]?.text || spec);
        el('end').value = saved?.mode || 'opener';
        el('delay').value = '1'; el('search').value = '';
        el('editor').querySelector('[data-cp="burst"]').setAttribute('aria-pressed','false');
        el('editor').querySelector('[data-cp="save"]').disabled = true;
        el('search').disabled = true;
        el('pool').textContent = '正在加载技能…';
        el('total').textContent = '';
        notice(''); rule(); render();
        el('editor').showModal();
        if (!spec || field('apl-list')?.disabled) {
            el('pool').textContent = '请先选择角色并等待专精和 APL 加载完成。'; return;
        }
        try {
            const rows = await fetchSkills();
            if (ticket !== serial) return;
            skills = rows;
            el('search').disabled = false;
            el('editor').querySelector('[data-cp="save"]').disabled = false;
            pool(); render(); sync();
        } catch {
            if (ticket === serial) el('pool').innerHTML = button('retry','重试加载技能','技能加载失败，重试');
        }
    }
    function save() {
        if (!steps.some(s => s.skill)) return notice('至少添加一个施法技能。',true);
        const invalid = steps.findIndex(s => s.skill && !skills.has(s.skill));
        if (invalid >= 0) {
            render(invalid,'remove');
            return notice('第 ' + (invalid+1) + ' 步不在技能池内，请移除后重新选择。',true);
        }
        drafts.set(key,{steps:steps.slice(),mode:el('end').value});
        if (burst) {
            field('time').value = 30;
            field('time').dispatchEvent(new Event('input',{bubbles:true}));
            window.syncSimcFightPresetFromInputs?.();
        }
        enabled = true; sync(); el('editor').close();
    }
    function init() {
        const root = el('tools');
        if (!root) return;
        root.addEventListener('error',e => { if (e.target.tagName === 'IMG') e.target.hidden = true; },true);
        el('search').addEventListener('input',pool);
        el('end').addEventListener('change',rule);
        root.addEventListener('click', e => {
            const target = e.target.closest('button');
            if (!target) return;
            if (target.dataset.skill) return insert({skill:target.dataset.skill});
            const i = Number(target.closest('[data-index]')?.dataset.index);
            switch(target.dataset.cp) {
                case 'edit': return open();
                case 'retry': el('editor').close(); return open();
                case 'off': enabled = false; return sync();
                case 'close': el('editor').close(); break;
                case 'save': return save();
                case 'burst':
                    burst = !burst;
                    target.setAttribute('aria-pressed',String(burst));
                    return notice(burst ? '应用后将时长设为 30 秒，目标数保持不变。' : '保持原战斗时长。');
                case 'clear': return update([],0,'已清空，可撤销。');
                case 'undo': steps=history.pop(); render(); return notice('已恢复上一步。');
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
    window.SimcCastPlan={bind,sync,report,plan:(current=spec)=>{
        if (enabled && current !== spec) throw new Error('专精已变化，请重新选择施法序列。');
        return enabled ? drafts.get(key) : null;
    }};
    init();
})();
