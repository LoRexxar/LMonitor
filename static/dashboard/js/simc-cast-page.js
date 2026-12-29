(() => {
    'use strict';
    const el = k => document.getElementById('cast-' + k);
    const field = k => document.getElementById('simc-sim-' + k);
    const panel = document.getElementById('simc-workbench-import-panel');
    if (!panel || !panel.dataset.castOwner) return;
    const active = !!el('editor');
    const key = 'simc.cast.v1.' + panel.dataset.castOwner + '.';
    const esc = v => escapeHtml(String(v ?? ''));
    const value = k => field(k)?.value || '';
    const label = k => field(k)?.selectedOptions[0]?.textContent || '';
    const read = k => {
        try { return JSON.parse(sessionStorage.getItem(key+k)); } catch { return null; }
    };
    function write(k, v) {
        try { sessionStorage.setItem(key+k, JSON.stringify(v)); }
        catch { throw new Error('无法暂存配置，请检查浏览器的会话存储权限。'); }
    }
    let started = false, restoring = false, posting = false, selected = 0, ids = [];
    const rounds = new Map();
    const loading = new Set();
    const busy = () => restoring || posting;
    function status(text, bad=false) {
        el('status').textContent = text;
        el('status').classList.toggle('cp-error', bad);
    }
    function error(e) {
        status(e.message || String(e), true);
    }
    function summary() {
        if (!active) return;
        el('source').textContent = value('apl-list') ? label('apl-list') : '选择角色后加载专精技能';
        el('context').textContent = [label('spec'), label('profile-select'), label('talent-string')].filter(Boolean).join(' · ');
        el('scenario').textContent = value('time')+' 秒 · '+value('target-count')+' 目标 · '+el('end').selectedOptions[0].text;
        field('submit-btn').textContent = simcHomeSubmissionPending || posting ? '正在提交…' : ids.length ? '按当前编排再跑' : '模拟这套序列';
    }
    function capture() {
        const type = panel.querySelector('[name="simc-sim-player-source"]:checked')?.value;
        const source = type === 'specified_spec' ? {type, spec:value('spec'), profile:value('profile-select')} :
            type === 'simc_addon' ? {type, addon:value('addon-code')} :
            {type, realm:value('bnet-realm'), region:value('bnet-region'), character:value('bnet-character')};
        return {source, apl:value('apl-list'), talent:value('talent-string'), backend:value('backend'),
            params:currentSimcScenario(), plan:active ? SimcCastPlan.snapshot() : null};
    }
    function saveDraft() {
        if (!active || restoring || !started) return;
        try { write('draft',capture()); } catch (e) { error(e); }
    }
    function scenario(params) {
        const set = (k,v) => { if (v != null) field(k).value = v; };
        set('time',params.max_time ?? params.time);
        set('target-count',params.desired_targets ?? params.target_count);
        set('fight-style',params.fight_style);
        set('enemy-initial-health',params.enemy_initial_health_percentage ?? 100);
        set('additional-input',params.additional_simc_input || '');
        field('use-class-raid-buff').checked = params.use_class_raid_buff !== false;
        if (Array.isArray(params.raid_buffs)) setSimcRaidBuffs(params.raid_buffs);
        panel.querySelectorAll('[data-simc-extra-option]').forEach(input => {
            input.checked = (params.extra_options || []).includes(input.value);
        });
        const overrides = {...params.profile_overrides};
        for (const pair of (overrides.temporary_enchant || '').split('/')) {
            const [slot, enchant] = pair.split(':');
            if (enchant) overrides['temporary_enchant_'+slot] = enchant;
        }
        panel.querySelectorAll('[data-simc-profile-override]').forEach(input => {
            input.value = overrides[input.dataset.simcProfileOverride] || '';
        });
        syncSimcFightPresetFromInputs();
    }
    async function restore(state) {
        const {source, params, plan} = state;
        const radio = Array.from(panel.querySelectorAll('[name="simc-sim-player-source"]')).find(r => r.value === source.type);
        radio.checked = true;
        switchSimcPlayerImportMode({resolve:false});
        if (source.type === 'specified_spec') field('spec').value = source.spec;
        if (source.type === 'simc_addon') field('addon-code').value = source.addon;
        if (source.type === 'battlenet') {
            for (const k of ['region','realm','character']) field('bnet-'+k).value = source[k];
        }
        scenario(params);
        if (source.spec || source.addon || (source.realm && source.character)) {
            field('profile-select').value = '';
            await resolveSimcPlayerSource(source.profile);
            if (!simcResolvedCanonicalSpec) throw new Error('无法恢复角色，请重新检查角色来源。');
            if (!await loadSimcTalentStringCandidates(simcResolvedCanonicalSpec)) {
                await loadSimcTalentStringCandidates(simcResolvedCanonicalSpec,{force:true});
            }
            SimcCastPlan.bind(simcResolvedCanonicalSpec,simcSelectedPreparedProfile(),plan);
            if (source.profile && value('profile-select') !== String(source.profile)) {
                field('profile-select').value = '';
                throw new Error('原角色已不可选，请重新选择。');
            }
        }
        scenario(params);
        for (const [k,v] of [['apl-list',state.apl],['talent-string',state.talent],['backend',state.backend]]) {
            if (!v) continue;
            field(k).value = v;
            if (!value(k)) throw new Error(({ 'apl-list':'原循环','talent-string':'原天赋',backend:'原后端' })[k]+'已不可选，请重新确认配置。');
        }
        if (active) el('config').open = !value('talent-string') || !value('apl-list');
    }
    async function locked(fn) {
        if (busy() || simcHomeSubmissionPending) return;
        restoring = true;
        panel.inert = true;
        try { await fn(); }
        catch (e) {
            if (active) { el('config').open = true; error(e); }
            else showMessage(e.message,'warning');
        } finally {
            panel.inert = false;
            restoring = false;
            summary(); syncSimcHomeSubmitState();
        }
    }
    async function fromHistory(form, id) {
        const params = form.simulation_params;
        if (!params.cast_plan) throw new Error('这不是施法序列任务。');
        remember(Number(id));
        await restore({source:{type:'specified_spec',spec:form.spec,profile:form.profile_id},
            params, plan:params.cast_plan, apl:form.apl_id, talent:form.talent_string_id, backend:form.backend_id});
        status('已载入 #'+Number(id)+'，可修改后提交。原记录不变。');
    }
    async function get(id, form=false) {
        const url = '/api/simc-workbench/tasks/'+id+'/?'+(form ? 'rerun_form' : 'cast_result')+'=1';
        const response = await fetch(url,{cache:'no-store'});
        const payload = await response.json();
        if (!response.ok || !payload.success) throw new Error(payload.error || '读取失败');
        return payload.data;
    }
    const dps = row => row?.status === 2 ? row.report_summary?.dps ?? row.result_summary?.dps : null;
    const score = n => n == null ? '—' : Number(n).toLocaleString('zh-CN',{maximumFractionDigits:1});
    function describe(row) {
        const s = row.simulation_params;
        return [row.use_ptr ? 'PTR' : '正式服',s.cast_plan.mode === 'only' ? '仅观察' : '起手接循环',
            s.cast_plan.steps.length+' 步',(s.max_time ?? s.time)+' 秒',s.desired_targets+' 目标'].join(' · ');
    }
    function draw(changed) {
        const list = el('rounds');
        list.innerHTML = ids.map(id => {
            const row = rounds.get(id);
            const progress = row?.progress == null || [2,3,5].includes(row.status) ? '' : ' '+row.progress+'%';
            const text = row?.problem ? '读取失败' : row?.status_label || '读取中…';
            return '<button type="button" data-round="'+id+'" aria-pressed="'+(selected===id)+'"><span>#'+id+
                ' · '+esc(text+progress)+'</span><strong>'+score(dps(row))+' DPS</strong><small>'+
                (row?.simulation_params ? esc(describe(row)) : '等待任务数据')+'</small></button>';
        }).join('') || '<p>还没有记录。每次模拟都会保留一份独立的方案和结果。</p>';
        if (!el('tools').dataset.history) {
            list.textContent = '当前账号没有历史任务查看权限，无法在本页读取结果。';
            return;
        }
        if (changed && selected !== changed && !ids.slice(ids.indexOf(selected)+1).includes(changed)) return;
        const host = el('preview');
        const row = rounds.get(selected);
        if (!row || row.problem) {
            host.innerHTML = row ? '<p>'+esc(row.problem)+' <button type="button" data-act="refresh">重新读取</button></p>' : '';
            return;
        }
        const params = row.simulation_params;
        const previous = ids.slice(ids.indexOf(selected)+1).map(id=>rounds.get(id)).find(r=>dps(r)>0);
        const sameScene = previous && previous.profile_id === row.profile_id && previous.use_ptr === row.use_ptr
            && ['desired_targets','max_time','fight_style'].every(k=>params[k]===previous.simulation_params[k])
            && previous.simulation_params.cast_plan.mode === params.cast_plan.mode;
        const delta = sameScene && dps(row)!=null ? (dps(row)/dps(previous)-1)*100 : null;
        const compare = delta == null ? (previous && dps(row)!=null ? '<p>与上一轮的角色、场景或结束方式不同，仅并列展示。</p>' : '') : '<p>较上一成功轮 #'+previous.id+'　'+(delta>0?'+':'')+
            delta.toFixed(2)+'% · 仅比较整场 DPS，配置可能不同</p>';
        host.innerHTML = '<div class="cp-bar"><strong>#'+selected+' · '+esc(row.status_label)+' · '+esc(describe(row))+
            '</strong><div class="cp-actions"><button type="button" data-act="reuse">复用这套配置</button>'+
            ([2,3,5].includes(row.status) ? '<button type="button" data-act="again">'+(row.status===2?'原样再跑':'原样重试')+'</button>' : '')+
            '<a href="/dashboard/simc/tasks/'+selected+'/" target="_blank" rel="noopener">完整报告 ↗</a></div></div>'+
            '<p>'+esc([row.profile_name,row.apl_name,'天赋 #'+row.talent_string_id,params.fight_style].join(' · '))+'</p>'+
            (row.task_error_summary ? '<p class="cp-error">'+esc(row.task_error_summary)+'</p>' : '')+
            compare+'<details><summary>本轮战斗参数与资源版本</summary><pre>'+esc(JSON.stringify({
                角色版本:row.profile_version_id,天赋版本:row.talent_version_id,循环版本:row.apl_version_id,
                ...params,cast_plan:undefined},null,2))+'</pre></details>'+
            SimcCastPlan.report(params.cast_plan,row.report_summary,row.cast_labels);
    }
    async function poll(id) {
        if (loading.has(id) || !ids.includes(id)) return;
        loading.add(id);
        try {
            const row = await get(id);
            if (row.id !== id || !row.simulation_params?.cast_plan) throw new Error('任务与序列不符');
            if (!ids.includes(id)) return;
            rounds.set(id,row);
            if (![2,3,5].includes(row.status)) setTimeout(()=>poll(id),3000);
        } catch (e) {
            rounds.set(id,{problem:'未能读取本轮，未重复投递。'+e.message});
        } finally { loading.delete(id); }
        draw(id);
    }
    function remember(id) {
        if (!Number.isSafeInteger(id) || id <= 0) throw new Error('未收到任务号，请先检查历史记录。');
        selected = id;
        ids = [id,...ids.filter(n=>n!==id).slice(0,9)].sort((a,b)=>b-a);
        for (const old of rounds.keys()) if (!ids.includes(old)) rounds.delete(old);
        try { write('ids',ids); } catch (e) { error(e); }
        draw();
        if (el('tools').dataset.history && (!rounds.has(id) || rounds.get(id).problem)) poll(id);
        const card = el('rounds').querySelector('[aria-pressed=true]');
        if (card) el('rounds').scrollLeft = card.offsetLeft - el('rounds').firstElementChild.offsetLeft;
    }
    function created(id) {
        saveDraft();
        remember(Number(id));
        summary();
        status('已提交 #'+id+(el('tools').dataset.history ? '，下方自动更新进度。' : '，当前账号无历史查看权限。'));
        el('results').scrollIntoView({block:'start'});
    }
    async function again(id) {
        if (busy() || simcHomeSubmissionPending) return;
        posting = true;
        syncSimcHomeSubmitState(); summary();
        status('正在按 #'+id+' 的冻结版本新建任务…');
        try {
            const response = await fetch('/api/simc-task/',{method:'POST',headers:{
                'Content-Type':'application/json','X-CSRFToken':getCSRFToken()
            },body:JSON.stringify({action:'rerun',id})});
            const payload = await response.json();
            if (!response.ok || !payload.success) throw new Error(payload.error || '重跑失败');
            created(payload.data.id);
        } catch (e) { error(e); }
        finally { posting=false; syncSimcHomeSubmitState(); summary(); }
    }
    function init(catalogs) {
        if (started) return true;
        started = true;
        if (!active) {
            el('entry')?.querySelector('a').addEventListener('click',()=>{
                const state = capture();
                const prev = read('draft');
                if (JSON.stringify(prev?.source) === JSON.stringify(state.source)) state.plan = prev.plan;
                if (state.source.spec || state.source.addon || state.source.character) write('draft',state);
            });
            if (new URLSearchParams(location.search).get('resume_cast') !== '1') return false;
            locked(async()=>{ await catalogs; const old=read('draft'); if (old) await restore(old); });
            return true;
        }
        document.title='施法序列模拟 · WowDaily';
        el('launch').append(field('submit-btn'));
        field('mode').disabled = true;
        el('return').href += '&resume_cast=1';
        history.scrollRestoration = 'manual';
        el('rounds').addEventListener('click',e=>{
            const btn=e.target.closest('[data-round]');
            if (btn) { selected=Number(btn.dataset.round); draw(); }
        });
        el('preview').addEventListener('click',e=>{
            const action=e.target.closest('[data-act]')?.dataset.act;
            const id=selected;
            if (action==='refresh') poll(id);
            if (action==='again') again(id);
            if (action==='reuse') locked(async()=>{
                await fromHistory((await get(id,true)).rerun_form,id);
                el('editor').scrollIntoView({block:'start'});
            });
        });
        panel.addEventListener('click',event=>{
            if (event.detail > 1 && event.target.closest('#simc-sim-submit-btn,[data-act=again]')) {
                event.preventDefault();
                event.stopImmediatePropagation();
            }
        },true);
        panel.addEventListener('input',summary);
        panel.addEventListener('change',summary);
        window.addEventListener('pagehide',saveDraft);
        ids=(read('ids') || []).filter(Number.isSafeInteger).slice(0,10);
        selected=ids[0];
        draw();
        if (el('tools').dataset.history) ids.forEach(id=>poll(id));
        locked(async()=>{
            await catalogs;
            if (new URLSearchParams(location.search).has('simc_rerun_task')) await loadSimcRerunFormFromLocation();
            else if (read('draft')) await restore(read('draft'));
        });
        return true;
    }
    window.SimcCastPage={active, busy, init, created, fromHistory, error, summary};
})();
