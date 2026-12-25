/* 首领机制筛选、时间标记与俯视回放覆盖层。 */
window.CombatReplayMechanics = function ({data, duration, actors, query, precise, redraw, jump, loop}) {
    const $ = id => document.getElementById(id);
    const ruleControl = $('mech-rule'), statusControl = $('mech-status');
    const strip = $('mechanic-strip'), list = $('mech-list'), activePanel = $('mech-active');
    const panel = $('replay-mechanics'), stageBar = $('stage-mechanics-bar');
    const toggle = $('mech-link-toggle'), layer = $('show-mechanics');
    const all = $('mech-quick-all'), abnormal = $('mech-quick-abnormal');
    const rules = data.rules, events = data.events, chips = new Map();
    const disabledRules = new Set(query.getAll('mechOff').filter(id => rules.some(rule => rule.id === id)));
    let linked = layer.checked;
    const priority = {fail:0,warn:1,pass:2,recorded:3};
    const severity = {critical:0,important:1,info:2};
    const tones = {fail:'#fb7185',warn:'#fbbf24',pass:'#5eead4',recorded:'#38bdf8'};
    const checks = new Map(rules.map(rule => [rule.id,rule.check_type]));
    // 只标记有明确玩家目标的个人判定。未驱散的目标不等同于负责驱散的人。
    const failures = new Map();
    if ($('with-scene')) for (const event of events) {
        if (event.status !== 'fail' || event.targets.length !== 1) continue;
        const actor = actors.get(event.targets[0]), type = checks.get(event.rule_id);
        if (actor?.family !== 'Player' || !['avoidable_damage','dispel'].includes(type)) continue;
        failures.set(event, {actor, text:type === 'dispel' ? '未驱散' : '失误'});
    }
    function playerTag(actor) {
        const tag = element('b',actor.name,'mech-player');
        tag.style.color = actor.color || '#fff';
        if (actor.lightPlate) tag.classList.add('light');
        return tag;
    }
    let filtered = [], longest = 0, focused = null, focusedRow = null, releaseFocus = 0, activeKey = '';
    let rows = new Map(), listDirty = true;

    function element(tag, label, className) {
        const node = document.createElement(tag);
        if (label) node.textContent = label;
        if (className) node.className = className;
        return node;
    }
    function statusBadge(event) {
        const badge = element('span',event.status_label,'mech-badge');
        badge.dataset.status = event.status;
        return badge;
    }
    function focus(event) {
        clearTimeout(releaseFocus);
        focusedRow?.classList.remove('is-focused');
        focused = event;
        focusedRow = rows.get(event);
        focusedRow?.classList.add('is-focused');
        releaseFocus = setTimeout(() => {
            focused = null;
            focusedRow?.classList.remove('is-focused');
            focusedRow = null;
            redraw();
        },1800);
    }
    function go(event, fromStrip = false) {
        focus(event);
        jump(event.t,fromStrip,event.targets[0]);
        if (fromStrip && focusedRow) {
            const row = focusedRow.getBoundingClientRect(), bounds = list.getBoundingClientRect();
            if (row.top < bounds.top) list.scrollTop += row.top-bounds.top;
            else if (row.bottom > bounds.bottom) list.scrollTop += row.bottom-bounds.bottom;
        }
    }
    function eventItem(event) {
        const row = element('li','','replay-event-card mech-card');
        row.dataset.ruleId = event.rule_id;
        row.dataset.status = event.status;
        const timestamp = element('time',precise(event.t));
        timestamp.dateTime = 'PT'+event.t/1000+'S';
        const content = element('div','','mech-card-body');
        content.append(element('strong',event.title),statusBadge(event));
        const units = [...new Set([event.source_id,event.target_id])].map(id => actors.get(id)?.name)
            .filter(name => name && name !== '未知');
        const failure = failures.get(event);
        if (failure) {
            const line = element('p','','mech-units');
            const source = actors.get(event.source_id);
            if (source && source !== failure.actor && source.name !== '未知') line.append(source.name+' → ');
            line.append(playerTag(failure.actor));
            content.append(line);
        } else if (units.length) content.append(element('p',units.join(' → '),'mech-units'));
        if (event.detail) content.append(element('p',event.detail));
        const actions = element('div','','replay-event-actions');
        const locate = element('button','定位');
        locate.type = 'button';
        locate.onclick = () => go(event);
        const repeat = element('button','循环±5s');
        repeat.type = 'button';
        repeat.disabled = !duration;
        repeat.onclick = () => { focus(event); loop(event.t); };
        const evidence = element('a','原文');
        evidence.href = event.evidence_url;
        evidence.title = '查看原文 #'+event.line;
        actions.append(locate,repeat,evidence);
        row.append(timestamp,content,actions);
        return row;
    }
    function renderStrip() {
        const ordered = [...filtered].sort((a,b) => priority[a.status]-priority[b.status] ||
            severity[a.severity]-severity[b.severity] || a.t-b.t || a.line-b.line);
        const marks = [];
        for (const event of ordered) {
            if (!marks.some(mark => Math.abs(mark.t-event.t) < Math.max(1,duration)*0.012)) marks.push(event);
        }
        strip.replaceChildren(...marks.sort((a,b) => a.t-b.t).map(event => {
            const button = element('button');
            button.type = 'button';
            button.title = precise(event.t)+' · '+event.title+' · '+event.status_label;
            button.setAttribute('aria-label',button.title);
            button.dataset.status = event.status;
            button.dataset.ruleId = event.rule_id;
            button.style.left = (100*event.t/Math.max(1,duration))+'%';
            button.onclick = () => go(event,true);
            return button;
        }));
        strip.hidden = !marks.length;
    }
    function renderList() {
        if (!listDirty || panel.hidden) return;
        listDirty = false;
        rows = new Map(filtered.map(event => [event,eventItem(event)]));
        focusedRow = rows.get(focused);
        focusedRow?.classList.add('is-focused');
        list.replaceChildren(...rows.values());
        list.scrollTop = 0;
        if (!filtered.length) list.append(element('li',events.length ? '当前筛选下没有机制轮次。' : '本场没有可展示的首领机制轮次。','replay-event-empty'));
    }
    function renderFilters() {
        const status = statusControl.value;
        filtered = events.filter(event => ruleEnabled(event.rule_id) &&
            (!status || (status === 'abnormal' ? ['fail','warn'].includes(event.status) : event.status === status)));
        for (const [id,chip] of chips) chip.setAttribute('aria-pressed',String(ruleEnabled(id)));
        ruleControl.options[0].textContent = disabledRules.size ? '已启用机制（'+(rules.length-disabledRules.size)+'）' : '全部机制';
        all.setAttribute('aria-pressed',String(!status && !ruleControl.value && !disabledRules.size));
        abnormal.setAttribute('aria-pressed',String(status === 'abnormal'));
        longest = filtered.reduce((span,event) => Math.max(span,event.end_t-event.t),0);
        listDirty = true;
        const count = filtered.length === events.length ? events.length+' 条轮次' : filtered.length+' / '+events.length+' 条轮次';
        $('mech-summary').textContent = [data.mode_label,count].filter(Boolean).join(' · ');
        renderStrip();
    }
    function ruleEnabled(id) {
        return !disabledRules.has(id) && (!ruleControl.value || ruleControl.value === id);
    }
    function applyFilters() {
        renderFilters();
        redraw();
    }
    function setRuleEnabled(id, enabled) {
        if (ruleControl.value) {
            for (const rule of rules) if (rule.id !== ruleControl.value) disabledRules.add(rule.id);
        }
        if (enabled) disabledRules.delete(id);
        else disabledRules.add(id);
        const remaining = rules.filter(rule => !disabledRules.has(rule.id));
        ruleControl.value = remaining.length === 1 ? remaining[0].id : '';
        applyFilters();
    }
    function setLinked(on) {
        linked = on;
        toggle.setAttribute('aria-pressed',String(on));
        toggle.textContent = on ? '关闭机制' : '开启机制';
    }
    for (const rule of rules) {
        const option = new Option(rule.title,rule.id);
        if (rule.phase) option.title = rule.phase;
        ruleControl.add(option);
        const chip = element('button',rule.title,'mech-chip');
        chip.type = 'button';
        chip.title = rule.phase;
        for (const [status,label] of [['fail','失误'],['warn','告警']]) {
            const count = rule[status+'_count'];
            if (count) chip.append(statusBadge({status,status_label:label+' '+count}));
        }
        chip.onclick = () => setRuleEnabled(rule.id,!ruleEnabled(rule.id));
        chips.set(rule.id,chip);
    }
    $('mech-chips').append(...chips.values());
    $('mech-quick-bar').hidden = !rules.length;
    if (rules.some(rule => rule.id === query.get('mech'))) ruleControl.value = query.get('mech');
    if (rules.some(rule => rule.check_type === 'raid_wave')) {
        statusControl.add(new Option('已观测','recorded'));
    }
    if ([...statusControl.options].some(option => option.value === query.get('mechStatus'))) {
        statusControl.value = query.get('mechStatus');
    }
    ruleControl.onchange = () => {
        disabledRules.clear();
        applyFilters();
    };
    statusControl.onchange = applyFilters;
    all.onclick = () => {
        ruleControl.value = statusControl.value = '';
        disabledRules.clear();
        applyFilters();
    };
    abnormal.onclick = () => {
        statusControl.value = 'abnormal';
        applyFilters();
    };
    toggle.onclick = () => {
        layer.checked = !linked;
        layer.dispatchEvent(new Event('change'));
    };
    setLinked(linked);
    renderFilters();

    function upperTime(time) {
        let lo = 0, hi = filtered.length;
        while (lo < hi) {
            const mid = (lo+hi) >>> 1;
            if (filtered[mid].t <= time) lo = mid+1;
            else hi = mid;
        }
        return lo;
    }
    let playhead = 0;
    function travel(direction) {
        const i = upperTime(playhead);
        const event = direction > 0 ? filtered[i] : direction < 0 ?
            filtered[upperTime(playhead-1)-1] : filtered[i-1] || filtered[0];
        if (!event) return;
        if (direction) go(event, true);
        else { focus(event); loop(event.t); }
    }
    $('mech-prev').onclick = () => travel(-1);
    $('mech-next').onclick = () => travel(1);
    $('mech-repeat').onclick = () => travel(0);
    function activeAt(time) {
        if (!linked) return [];
        const end = upperTime(time);
        const active = filtered.slice(upperTime(time-longest),end).filter(event => time < event.end_t);
        // 时间轴拖动后，已过期的焦点不能延长覆盖层的寿命。
        return active;
    }
    function update(time) {
        playhead = time;
        $('mech-prev').disabled = !filtered.length || filtered[0].t >= time;
        $('mech-next').disabled = !filtered.length || filtered.at(-1).t <= time;
        $('mech-repeat').disabled = !filtered.length;
        renderList();
        const active = activeAt(time);
        const key = active.map(event => event.rule_id+':'+event.line).join(',');
        if (key !== activeKey) {
            activeKey = key;
            const visible = active.slice(0,6).map(event => {
                const label = element('span',event.title,'mech-now');
                label.append(statusBadge(event));
                if (failures.has(event)) label.append(playerTag(failures.get(event).actor));
                return label;
            });
            if (active.length > visible.length) visible.push(element('small','另有 '+(active.length-visible.length)+' 条'));
            activePanel.replaceChildren(...visible);
            const current = new Map();
            for (const event of active) {
                const prior = current.get(event.rule_id);
                if (!prior || priority[event.status] < priority[prior.status]) current.set(event.rule_id,event);
            }
            stageBar.replaceChildren(...[...current.values()].sort((a,b)=>priority[a.status]-priority[b.status]).slice(0,6).map(event => {
                const label = element('span',event.title,'mech-now');
                label.dataset.ruleId = event.rule_id;
                const dismiss = element('button','×');
                dismiss.type = 'button';
                dismiss.setAttribute('aria-label','关闭 '+event.title);
                dismiss.onclick = () => {
                    chips.get(event.rule_id).focus({preventScroll:true});
                    setRuleEnabled(event.rule_id,false);
                };
                label.append(statusBadge(event));
                if (failures.has(event)) {
                    const players = new Set(active.filter(e => e.rule_id===event.rule_id && failures.has(e))
                        .map(e => failures.get(e).actor));
                    for (const actor of players) label.append(playerTag(actor));
                }
                label.append(dismiss);
                return label;
            }));
            stageBar.hidden = !active.length;
        }
        return active;
    }
    function label(ctx, point, text, w, h) {
        const half = ctx.measureText(text).width/2;
        const x = Math.max(half+4,Math.min(w-half-4,point.x));
        const y = Math.max(14,Math.min(h-6,point.y-17));
        if (point.x < -10 || point.x > w+10 || point.y < -10 || point.y > h+10) return;
        ctx.textAlign = 'center';
        ctx.globalAlpha = 1;
        ctx.lineWidth = 3;
        ctx.strokeStyle = '#121b27';
        ctx.fillStyle = '#f4f6f8';
        ctx.strokeText(text,x,y);
        ctx.fillText(text,x,y);
    }
    function draw(ctx, {active, positions, px, py, scale, time, foreground, w, h}) {
        const point = id => {
            const p = positions.get(id);
            return p && {x:px(p.y),y:py(p.x),facing:p.facing};
        };
        function connect(a,b) {
            if (!a || !b || (a.x === b.x && a.y === b.y)) return;
            ctx.setLineDash([6,4]);
            ctx.beginPath();
            ctx.moveTo(a.x,a.y);
            ctx.lineTo(b.x,b.y);
            ctx.stroke();
            ctx.setLineDash([]);
        }
        function ring(p,radius) {
            ctx.beginPath();
            ctx.arc(p.x,p.y,radius,0,2*Math.PI);
            ctx.stroke();
        }
        const labels = new Set();
        for (const event of active) {
            const source = point(event.source_id), target = point(event.target_id);
            const center = target || source;
            const progress = Math.max(0,Math.min(1,(time-event.t)/Math.max(1,event.end_t-event.t)));
            const highlighted = event === focused;
            let anchor, yards;
            ctx.save();
            ctx.lineWidth = highlighted ? 3 : 1.75;
            ctx.strokeStyle = ctx.fillStyle = event.color;
            if (event.shape === 'circle' && center) {
                anchor = center;
                yards = event.radius_yards;
                if (!foreground && yards > 0) {
                    ctx.beginPath();
                    ctx.arc(center.x,center.y,yards*scale,0,2*Math.PI);
                    ctx.globalAlpha = highlighted ? .3 : .18;
                    ctx.fill();
                    ctx.globalAlpha = .85;
                    if (event.status !== 'fail') ctx.setLineDash([5,4]);
                    ctx.stroke();
                }
            } else if (event.shape === 'cone' && source) {
                let heading;
                if (source.facing != null) heading = Math.atan2(-Math.cos(source.facing),-Math.sin(source.facing));
                else if (target && (target.x !== source.x || target.y !== source.y)) {
                    heading = Math.atan2(target.y-source.y,target.x-source.x);
                }
                if (heading != null) {
                    anchor = source;
                    yards = event.cone_range_yards;
                    if (!foreground && yards > 0) {
                        const halfAngle = event.cone_angle_deg*Math.PI/360;
                        ctx.beginPath();
                        ctx.moveTo(source.x,source.y);
                        ctx.arc(source.x,source.y,yards*scale,heading-halfAngle,heading+halfAngle);
                        ctx.closePath();
                        ctx.globalAlpha = highlighted ? .33 : .2;
                        ctx.fill();
                        ctx.globalAlpha = .86;
                        ctx.stroke();
                    }
                }
            } else if (foreground && event.shape === 'line' && source && target) {
                connect(source,target);
                anchor = {x:(source.x+target.x)/2,y:(source.y+target.y)/2};
            } else if (foreground && event.shape === 'ring') {
                const recipients = [...new Set([event.target_id,...event.targets])].map(point).filter(Boolean);
                for (const p of recipients) ring(p,14);
                if (['fail','warn'].includes(event.status) || highlighted) {
                    ctx.globalAlpha = .7-.35*progress;
                    ctx.strokeStyle = tones[event.status];
                    for (const p of recipients) ring(p,17+6*progress);
                }
                anchor = recipients[0];
            } else if (foreground && event.shape === 'pulse' && center) {
                ctx.strokeStyle = tones[event.status] || event.color;
                ctx.globalAlpha = .9-.55*progress;
                const radius = Math.max(14,event.radius_yards*scale*(.25+.75*progress));
                ring(center,radius);
                connect(source,target);
                anchor = center;
            }
            if (foreground && anchor) {
                const key = event.rule_id+':'+Math.round(anchor.x)+':'+Math.round(anchor.y);
                if (!labels.has(key)) {
                    labels.add(key);
                    label(ctx,anchor,event.title+(yards ? ' '+yards+'码' : ''),w,h);
                }
            }
            ctx.restore();
        }
    }
    return {
        activeAt, update, draw, setLinked, failures,
        share(params) {
            if (ruleControl.value) params.set('mech',ruleControl.value);
            else for (const id of disabledRules) params.append('mechOff',id);
            if (statusControl.value) params.set('mechStatus',statusControl.value);
        }
    };
};
