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
        try {
            const session = sessionStorage.getItem(key+k);
            return JSON.parse(session ?? localStorage.getItem(key+k));
        } catch { return null; }
    };
    function write(k, v) {
        try {
            sessionStorage.setItem(key+k, JSON.stringify(v));
            // 持久草稿仅保存资源引用和普通战斗参数，不保存导入原文、角色名、附加输入。
            if (k === 'draft') {
                if (v.source.type !== 'specified_spec') v = null;
                else {
                    const p = v.params;
                    v = {...v, params:{time:p.time,target_count:p.target_count,fight_style:p.fight_style,
                        enemy_initial_health_percentage:p.enemy_initial_health_percentage,
                        raid_buffs:p.raid_buffs,use_class_raid_buff:p.use_class_raid_buff,extra_options:p.extra_options}};
                }
            }
            localStorage.setItem(key+k,JSON.stringify(v));
        }
        catch { throw new Error('无法暂存配置，请检查浏览器的会话存储权限。'); }
    }
    let started = false, restoring = false, posting = false, selected = 0, ids = [];
    const rounds = new Map();
    const loading = new Set();
    const busy = () => restoring || posting || !!panel.dataset.matching;
    function status(text, bad=false) {
        el('status').textContent = text;
        el('status').classList.toggle('cp-error', bad);
    }
    const blocked = active && !el('tools').dataset.history;
    function clearIssue() {
        const msg=el('required');
        if (!msg || msg.hidden) return;
        msg.hidden=true;
        panel.querySelector('[aria-describedby="cast-required"]')?.removeAttribute('aria-describedby');
    }
    let phase = 1;
    function message(text='') {
        el('message').hidden = !text;
        el('message').textContent = text;
    }
    function step(next, push=true) {
        if (!active || ![1,2,3].includes(next)) return;
        if (panel.dataset.matching) {
            message('正在匹配角色和循环，请稍候。');
            return;
        }
        message();
        if (next === 2 && !validate(true)) return;
        if (next===2) status('');
        if (next === 3 && (blocked || !ids.length)) {
            message(blocked ? '当前账号没有历史任务查看权限。' : '还没有模拟记录。请先试跑默认 APL，或完成编排后发起模拟。');
            return;
        }
        phase = next;
        el('setup').hidden = next !== 1;
        el('editor').hidden = el('launch').hidden = next !== 2;
        el('results').hidden = next !== 3;
        if (next===1) el('config').open=true;
        el('tabs').querySelectorAll('button').forEach(btn=>{
            if (Number(btn.dataset.phase)===next) btn.setAttribute('aria-current','step');
            else btn.removeAttribute('aria-current');
        });
        const state={phase, owner:panel.dataset.castOwner};
        if (push && history.state?.phase!==next) history.pushState(state,'',location.href);
        else history.replaceState(state,'',location.href);
        write('phase',phase);
        saveDraft();
        document.querySelector('#openers').scrollIntoView({block:'start'});
    }
    function issue(id,text) {
        if (phase!==1) step(1);
        const input=field(id);
        const msg=el('required');
        el('config').open=true;
        const parent=input.closest('details');
        if (parent) parent.open=true;
        input.after(msg);
        msg.textContent=text;
        msg.hidden=false;
        input.setAttribute('aria-describedby',msg.id);
        input.focus({preventScroll:true});
        input.scrollIntoView({block:'center'});
        return false;
    }
    function validate(editing=false) {
        if ((blocked && !editing) || panel.dataset.matching) return false;
        clearIssue();
        const source=capture().source;
        if (source.type==='specified_spec') {
            if (!source.spec) return issue('spec','先选择要调试的专精。');
            if (!source.profile) return issue('profile-select','请选择角色配置。');
        } else if (source.type==='simc_addon') {
            if (!source.addon.trim()) return issue('addon-code','请粘贴 SimC 插件导出内容。');
        } else {
            if (!source.realm.trim()) return issue('bnet-realm','请填写服务器。');
            if (!source.character.trim()) return issue('bnet-character','请填写角色名。');
        }
        if (!simcResolvedCanonicalSpec || !simcResolvedBaseTemplateId)
            return issue('apl-list','尚未取得角色或模板，请检查角色并等待加载完成。');
        if (field('apl-list').dataset.empty) return issue('apl-list',field('apl-list').dataset.empty);
        if (!value('apl-list')) return issue('apl-list','请选择要试跑的 APL。');
        if (field('talent-string').selectedOptions[0]?.dataset.switch) return issue('talent-string','请先选择匹配版本的角色。');
        if (!value('talent-string')) return issue('talent-string','请选择天赋方案。');
        if (!value('backend')) return issue('backend','请选择模拟后端。');
        for (const k of ['time','target-count','enemy-initial-health']) {
            if (!value(k) || !field(k).validity.valid) return issue(k,'请填写有效数值。');
        }
        if (value('additional-input').trim()) return issue('additional-input','请清空附加 SimC 内容再试跑。');
        return true;
    }
    function error(e, baseline=false) {
        if (baseline) {
            el('base-error').textContent=e.message || String(e);
            el('base-error').scrollIntoView({block:'center'});
            return;
        }
        if (phase!==2) { message(e.message || String(e)); return; }
        status(e.message || String(e), true);
        el('status').scrollIntoView({block:'center'});
    }
    function summary() {
        if (!active) return;
        el('conditions').textContent=value('time')+' 秒 · '+value('target-count')+' 目标 · '+label('fight-style');
        const empty = field('apl-list').dataset.empty;
        el('base').disabled=blocked || busy() || simcHomeSubmissionPending || !!empty;
        el('source').textContent = empty || (!field('apl-list').disabled ? label('apl-list') : '选择角色后加载专精技能');
        el('context').textContent = [label('spec'), label('profile-select'), label('talent-string')].filter(Boolean).join(' · ');
        el('scenario').textContent = (el('end').value==='sequence'?'完成即停':value('time')+' 秒')+' · '+value('target-count')+' 目标 · '+el('end').selectedOptions[0].text;
        field('submit-btn').textContent = blocked ? '仅练习 · 不可提交' : simcHomeSubmissionPending || posting ? '正在提交…' : ids.length ? '按当前编排再跑' : '模拟这套序列';
    }
    function capture() {
        const type = panel.querySelector('[name="simc-sim-player-source"]:checked')?.value;
        const source = type === 'specified_spec' ? {type, spec:value('spec'), profile:value('profile-select')} :
            type === 'simc_addon' ? {type, addon:value('addon-code')} :
            {type, realm:value('bnet-realm'), region:value('bnet-region'), character:value('bnet-character')};
        return {source, ptr:simcSelectedUsePtr(), apl:value('apl-list'), talent:field('talent-string').selectedOptions[0]?.dataset.switch ? '' : value('talent-string'), backend:value('backend'),
            params:currentSimcScenario(), plan:active ? SimcCastPlan.snapshot() : null};
    }
    function saveDraft() {
        if (!active || restoring || !started || panel.inert) return;
        try { write('draft',capture()); } catch (e) { error(e); }
    }
    function scenario(params) {
        const set = (k,v) => { if (v != null) field(k).value = v; };
        set('time',params.sequence_requested_time ?? params.max_time ?? params.time);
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
            if (typeof state.ptr==='boolean' && state.ptr!==simcSelectedUsePtr()) {
                field('talent-string').value='';
                throw new Error('原角色的游戏版本已变化，请重新选择角色和天赋。');
            }
            if (active) SimcCastPlan.bind(simcResolvedCanonicalSpec,simcSelectedUsePtr(),plan);
            if (source.profile && value('profile-select') !== String(source.profile)) {
                field('profile-select').value = '';
                throw new Error('原角色已不可选，请重新选择。');
            }
        }
        scenario(params);
        const verifyPtr=state.talent && source.type==='specified_spec' && simcSelectedUsePtr();
        for (const [k,v] of [['talent-string',state.talent],['backend',state.backend],['apl-list',state.apl]]) {
            if (!v) continue;
            field(k).value = v;
            if (verifyPtr && k==='apl-list' && !value(k)) continue; // 原循环下架也要过滤其余备选
            if (!value(k)) throw new Error(({ 'apl-list':'原循环','talent-string':'原天赋',backend:'原后端' })[k]+'已不可选，请重新确认配置。');
        }
        if (state.apl) {
            field('apl-list').dataset.manual='1';
            groupPlannerApls(field('apl-list'),state.apl);
        }
        // 旧历史没有 ptr 字段，按实际回填的角色版本验证，不自动替换原循环。
        if (verifyPtr) {
            if (!state.apl) field('apl-list').value='';
            if (!await switchTalentBranch(field('talent-string'),true))
                throw new Error(field('apl-list').dataset.empty || '原循环不适用，请手选兼容循环。');
        }
        if (active) el('config').open = true;
    }
    async function locked(fn) {
        if (busy() || simcHomeSubmissionPending) return;
        restoring = true;
        panel.inert = true;
        try { await fn(); }
        catch (e) {
            if (active) { step(1,false); error(e); }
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
        return [row.use_ptr ? 'PTR' : '正式服',s.cast_plan.mode === 'default' ? '默认 APL' : s.cast_plan.mode === 'only' ? '历史停手' : s.cast_plan.mode==='sequence'?'按序列结束':'按时间结束 · 接 APL',
            ...(s.cast_plan.mode==='default'?[]:[s.cast_plan.steps.length+' 步']),(s.cast_plan.mode==='sequence'?'保护上限 ':'设定 ')+(s.max_time ?? s.time)+' 秒','实际均值 '+(row.report_summary?.mean_duration ?? '未知')+' 秒',s.desired_targets+' 目标'].join(' · ');
    }
    let pinned = Number(read('pin')), limit = 8;
    const sample = row => row.report_summary?.sample_sequence || [];
    const planOf = row => row.simulation_params.cast_plan;
    function sequence(row, planned=false) {
        const pool = new Map(row.skills.map(s=>[s.skill,s]));
        const item = (step,time='') => {
            const def = pool.get(step.skill);
            return {key:step.skill || 'wait:'+step.wait, skill:step.skill, time,
                name:step.wait ? '等待 '+step.wait/1000+' 秒' : def?.name || row.cast_labels[step.skill] || step.skill,
                icon:def?.icon};
        };
        if (planned) return planOf(row).steps.map(step=>item(step));
        const out=[];
        for (const event of sample(row)) {
            const list=event.action_list_en || event.action_list;
            const match=/^lm_cast_(\d+)$/.exec(list);
            const step=match && planOf(row).steps[Number(match[1])-1];
            const skill=event.action_en || event.action;
            // 编号关联原计划，实际动作可能是技能池外的天赋替换技。仅池内动作可导入。
            if (step?.wait) out.push({...item(step,event.time), number:Number(match[1])});
            else if (step?.skill && skill) {
                out.push({key:skill, number:Number(match[1]), time:event.time,
                    name:SimcCastPlan.actualName(event,row.cast_labels), icon:pool.get(skill)?.icon,
                    skill:pool.has(skill) ? skill : undefined});
            } else if (list!=='precombat' && /^\d+:/.test(event.time) && pool.has(skill)
                && !/^(auto_attack|auto_shot|summon_pet|use_item|use_items|potion|pet|wait|snapshot_stats|variable|flask|food)$/.test(skill)) {
                out.push(item({skill},event.time));
            }
        }
        return out;
    }
    function badge(x) {
        if (!x) return '<span class="op-missing">无此步</span>';
        return '<span class="op-event"><span class="cp-icon">'+esc(x.name[0])+
            (x.icon?'<img alt="" src="'+esc(x.icon)+'">':'')+'</span><span>'+esc(x.name)+
            '<small>'+esc(x.time)+'</small></span></span>';
    }
    function difference(title,x,y,partial=false) {
        const n=Math.max(x.length,y.length);
        let i=0;
        while (i<n && x[i]?.key===y[i]?.key) i++;
        if (partial && i===Math.min(x.length,y.length))
            return '<h4>'+title+' · 已记录的前 '+i+' 步一致，样本有截断，无法判断后续差异</h4>';
        const at=i===n ? 0 : i;
        const note=i===n ? '前后顺序相同，共 '+n+' 步' : '第 '+(i+1)+' 步首次不同'+
            (i===Math.min(x.length,y.length) ? ' · '+(x.length<y.length?'A':'B')+' 已结束' : '');
        let html='<h4>'+title+' · '+note+'</h4>';
        for(let j=Math.max(0,at-1); j<Math.min(at+2,n); j++) {
            html+='<div class="op-pair '+(i===j?'op-hit':'')+'"><b>'+(j+1)+'</b>'+badge(x[j])+badge(y[j])+'</div>';
        }
        return html;
    }
    function settings(row) {
        const {cast_plan,sequence_requested_time,...params}=row.simulation_params;
        if (cast_plan.mode==='sequence') { delete params.max_time; delete params.time; }
        return {角色:row.profile_id,装备版本:row.profile_version_id,天赋:row.talent_string_id,
            天赋版本:row.talent_version_id,循环版本:row.apl_version_id,模板版本:row.template_version_id,
            服务器:row.use_ptr,后端:row.backend_id,内核:row.engine,结束方式:cast_plan.mode==='only'?'停手':cast_plan.mode==='sequence'?'按序列':'按时间',...params};
    }
    function changedSettings(left,right) {
        const a=settings(left), b=settings(right);
        if (!(left.report_summary?.mean_duration>0 && right.report_summary?.mean_duration>0)) return ['实际时长缺失'];
        return [...new Set([...Object.keys(a),...Object.keys(b)])].filter(k=>JSON.stringify(a[k])!==JSON.stringify(b[k]));
    }
    function vsBase(row) {
        const base=rounds.get(pinned);
        if (!row || row.id===pinned || !(dps(base)>0) || dps(row)==null) return '';
        if (changedSettings(base,row).length) return '<small>参数不同</small>';
        const diff=dps(row)-dps(base);
        return '<small>相对 A　'+(diff>0?'+':'')+score(diff)+' · '+(100*diff/dps(base)).toFixed(2)+'%</small>';
    }
    function comparison(left,right) {
        if (!left || left.id===right.id || dps(right)==null || !(dps(left)>0)) return '';
        const keys=changedSettings(left,right);
        const names={max_time:'时长',desired_targets:'目标数',raid_buffs:'团队增益',use_class_raid_buff:'职业增益',fight_style:'模型',profile_overrides:'装备覆盖'};
        const x=sequence(left), y=sequence(right);
        const diff=dps(right)-dps(left);
        return '<div class="op-comparison"><div class="op-pair"><span></span><strong>A · 基准 #'+left.id+'</strong><strong>B · 本轮 #'+right.id+'</strong></div>'+
            (planOf(left).steps.length && planOf(right).steps.length ? difference('编排顺序',sequence(left,true),sequence(right,true)):'')+
            (x.length && y.length ? difference('实际施放（代表轮）',x,y,left.report_summary?.sample_truncated || right.report_summary?.sample_truncated):'<p>缺少可识别的代表轮动作，无法比较实放。</p>')+
            '<p>按可识别动作对齐，时间仅供参考。单轮差异可能来自随机触发。</p>'+
            '<p>实际平均时长　A '+esc(left.report_summary?.mean_duration ?? '未知')+' 秒 → B '+esc(right.report_summary?.mean_duration ?? '未知')+' 秒</p>'+
            '<div class="op-score">整场平均 DPS　'+score(dps(left))+' → '+score(dps(right))+
            (keys.length ? '<p>条件不同，不计算提升 · '+esc(keys.map(k=>names[k]||k).join('、'))+'</p>' :
                '　<strong>'+(diff>0?'+':'')+score(diff)+'（'+(diff>0?'+':'')+(100*diff/dps(left)).toFixed(2)+'%）</strong>')+
            '</div></div>';
    }
    function preview(row) {
        if (row.status!==2) return '';
        const events=sequence(row), items=events.filter(x=>x.skill);
        const canLoad=planOf(row).mode==='default' && items.length;
        return '<div class="op-sample"><div class="cp-bar"><strong>代表轮 · 实际起手</strong>'+
            (canLoad ? '<label>取前 <input id="cast-limit" type="number" min="1" max="'+items.length+'" value="'+Math.min(limit,items.length)+'"> 步</label><button data-act="load">装入草稿</button>':'')+
            '</div><div class="op-strip">'+events.map((x,i)=>'<div><small>'+(x.number ?? i+1)+'</small>'+badge(x)+'</div>').join('')+
            '</div><p>'+(events.length?'展示 '+events.length+' 步，省略 '+(sample(row).length-events.length)+' 条战前、自动攻击、控制或池外记录。'+(row.report_summary?.sample_truncated?'代表轮记录已达原生容量或 2000 条展示上限，之后的步骤未知。':'')+'仅取技能顺序，不复制时间或条件。':sample(row).length?'样本中没有可识别的手动技能。':'原生报告未提供代表轮动作，无法判断具体施放或导入。DPS 为整场统计。')+'</p></div>';
    }
    function draw(changed) {
        const list = el('rounds');
        list.innerHTML = ids.map(id => {
            const row = rounds.get(id);
            const progress = row?.progress == null || [2,3,5].includes(row.status) ? '' : ' '+row.progress+'%';
            const text = row?.problem ? '读取失败' : row?.status_label || '读取中…';
            return '<button type="button" data-round="'+id+'" aria-pressed="'+(selected===id)+'"><span>#'+id+
                (pinned===id?' · 基准 ':' · ')+esc(text+progress)+'</span><strong>'+score(dps(row))+' DPS</strong><small>'+
                (row?.simulation_params ? esc(describe(row)) : '等待任务数据')+'</small>'+vsBase(row)+'</button>';
        }).join('') || '<p>还没有记录。每次模拟都会保留一份独立的方案和结果。</p>';
        if (!el('tools').dataset.history) {
            list.textContent = '当前账号没有历史任务查看权限，无法在本页读取结果。';
            return;
        }
        if (changed && selected !== changed && changed!==pinned) return;
        el('diff').innerHTML='';
        const host = el('preview');
        const row = rounds.get(selected);
        if (!row || row.problem) {
            host.innerHTML = row ? '<p>'+esc(row.problem)+' <button type="button" data-act="refresh">重新读取</button></p>' : '';
            return;
        }
        const params = row.simulation_params;
        const previous = rounds.get(pinned);
        el('diff').innerHTML=comparison(previous,row);
        host.innerHTML = '<div class="cp-bar"><strong>#'+selected+' · '+esc(row.status_label)+' · '+esc(describe(row))+
            '</strong><div class="cp-actions"><button type="button" data-act="reuse">复用这套配置</button>'+
            ([2,3,5].includes(row.status) ? '<button type="button" data-act="again">'+(row.status===2?'原样再跑':'原样重试')+'</button>' : '')+
            '<a href="/dashboard/simc/tasks/'+selected+'/" target="_blank" rel="noopener">完整报告 ↗</a></div></div>'+
            '<p>'+esc([row.profile_name,row.apl_name,'天赋 #'+row.talent_string_id,params.fight_style].join(' · '))+'</p>'+
            (row.task_error_summary ? '<p class="cp-error">'+esc(row.task_error_summary)+'</p>' : '')+
            (dps(row)!=null ? '<button data-act="pin">'+(pinned===selected?'✓ 已固定为基准':'设为对照基准')+'</button>':'')+
            preview(row)+'<details><summary>本轮战斗参数与资源版本</summary><pre>'+esc(JSON.stringify({
                引擎与游戏版本:row.engine,模板版本:row.template_version_id,角色版本:row.profile_version_id,天赋版本:row.talent_version_id,循环版本:row.apl_version_id,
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
            if (!pinned && dps(row)>0) {
                pinned=id;
                try { write('pin',id); } catch (e) { error(e); }
            }
            if (![2,3,5].includes(row.status)) setTimeout(()=>poll(id),3000);
        } catch (e) {
            rounds.set(id,{problem:'未能读取本轮，未重复投递。'+e.message});
        } finally { loading.delete(id); }
        draw(id);
    }
    function remember(id) {
        if (!Number.isSafeInteger(id) || id <= 0) throw new Error('未收到任务号，请先检查历史记录。');
        selected = id;
        ids = [id,...ids.filter(n=>n!==id)].slice(0,10);
        if (pinned && !ids.includes(pinned)) ids[9]=pinned;
        for (const old of rounds.keys()) if (!ids.includes(old)) rounds.delete(old);
        try { write('ids',ids); write('selected',id); } catch (e) { error(e); }
        draw();
        if (el('tools').dataset.history && (!rounds.has(id) || rounds.get(id).problem)) poll(id);
        const card = el('rounds').querySelector('[aria-pressed=true]');
        if (card) el('rounds').scrollLeft = card.offsetLeft - el('rounds').firstElementChild.offsetLeft;
    }
    function created(id) {
        saveDraft();
        remember(Number(id));
        summary();
        status('');
        step(3);
    }
    async function again(id) {
        if (blocked || busy() || simcHomeSubmissionPending) return;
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
            el('entry')?.querySelector('a').addEventListener('click',event=>{
                if (panel.inert) { event.preventDefault(); return; }
                write('phase',1);
                const state = capture();
                const prev = read('draft');
                if (prev?.ptr===state.ptr && JSON.stringify(prev?.source) === JSON.stringify(state.source)) state.plan = prev.plan;
                if (state.source.spec || state.source.addon || state.source.character) write('draft',state);
            });
            if (new URLSearchParams(location.search).get('resume_cast') !== '1') return false;
            locked(async()=>{ await catalogs; const old=read('draft'); if (old) await restore(old); });
            return true;
        }
        document.getElementById('openers').addEventListener('click',e=>{
            const btn=e.target.closest('[data-phase]');
            if (btn && (!busy() || panel.dataset.matching)) step(Number(btn.dataset.phase));
        });
        window.addEventListener('popstate',event=>step(event.state?.owner===panel.dataset.castOwner ? event.state.phase : 1,false));
        for (const k of ['time','target-count']) field(k).addEventListener('input',syncSimcFightPresetFromInputs);
        panel.addEventListener('input',clearIssue);
        panel.addEventListener('change',clearIssue);
        el('base').onclick=event=>{
            el('base-error').textContent='';
            if (event.detail<2) submitSimcHomeCreation(true);
        };
        el('launch').append(field('submit-btn'));
        field('mode').disabled = true;
        el('return').href += '&resume_cast=1';
        el('return').addEventListener('click',event=>{
            if (panel.inert) event.preventDefault();
        });
        history.scrollRestoration = 'manual';
        el('rounds').addEventListener('click',e=>{
            const btn=e.target.closest('[data-round]');
            if (btn) { selected=Number(btn.dataset.round); write('selected',selected); draw(); }
        });
        el('preview').addEventListener('click',e=>{
            const action=e.target.closest('[data-act]')?.dataset.act;
            const id=selected;
            const row=rounds.get(id);
            if (action==='pin') { pinned=id; write('pin',id); draw(); }
            if (action==='load') {
                const input=el('limit');
                if (!input.value || !input.reportValidity()) return;
                if (row.cast_spec!==simcResolvedCanonicalSpec || row.use_ptr!==simcSelectedUsePtr()
                    || row.talent_string_id!==Number(value('talent-string'))
                    || row.apl_id!==Number(value('apl-list'))) {
                    message('请先复用该轮配置，再装入实际起手。'); return;
                }
                if (SimcCastPlan.snapshot().steps.length && !confirm('用代表轮起手替换当前步骤？可撤销。')) return;
                limit=Number(input.value);
                step(2);
                if (phase===2) SimcCastPlan.importSteps(sequence(row).filter(x=>x.skill).slice(0,limit).map(x=>({skill:x.skill})));
            }
            if (action==='refresh') poll(id);
            if (action==='again') again(id);
            if (action==='reuse' && SimcCastPlan.snapshot().steps.length && !confirm('载入该轮配置和计划，将替换当前草稿。继续吗？')) return;
            if (action==='reuse') locked(async()=>{
                await fromHistory((await get(id,true)).rerun_form,id);
                step(planOf(row).mode==='default' ? 1 : 2);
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
        document.addEventListener('visibilitychange',()=>{ if (document.hidden) saveDraft(); });
        window.addEventListener('pagehide',saveDraft);
        ids=blocked ? [] : (read('ids') || []).filter(Number.isSafeInteger).slice(0,10);
        if (!ids.includes(pinned)) pinned=0;
        selected=ids.includes(read('selected')) ? read('selected') : ids[0];
        draw();
        if (el('tools').dataset.history) ids.forEach(id=>poll(id));
        locked(async()=>{
            const target=history.state?.owner===panel.dataset.castOwner ? history.state.phase : read('phase') || 1;
            await catalogs;
            if (blocked && new URLSearchParams(location.search).has('simc_rerun_task')) {
                history.replaceState(null,'',location.pathname);
                message('当前账号没有历史任务查看权限，无法导入历史方案。');
                return;
            }
            if (new URLSearchParams(location.search).has('simc_rerun_task')) {
                const saved=read('draft');
                if (saved?.plan?.steps?.length && !confirm('历史方案会替换当前草稿，继续载入吗？')) {
                    history.replaceState(null,'',location.pathname);
                    return restore(saved);
                }
                await loadSimcRerunFormFromLocation();
                step(SimcCastPlan.snapshot().steps.length ? 2 : 1,false);
            }
            else {
                const draft=read('draft');
                if (draft) await restore(draft);
                step(target,false);
            }
        });
        return true;
    }
    window.SimcCastPage={active, matched:()=>{ if(active) { message(); saveDraft(); } }, blocked, validate, busy, init, created, fromHistory, error, summary};
})();
