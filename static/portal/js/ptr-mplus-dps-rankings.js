(() => {
    const root = document.querySelector('[data-ptr-rankings]');
    if (!root) return;

    const pick = selector => root.querySelector(selector);
    const roles = Array.from(root.querySelectorAll('[data-role]'));
    const scopes = pick('[data-scope-tabs]');
    const results = pick('#ptr-scope-results');
    const status = pick('[data-rank-status]');
    const retry = pick('[data-rank-retry]');
    const tierBoard = pick('[data-tier-board]');
    const tierGroups = pick('[data-tier-groups]');
    const list = pick('[data-rank-table]');
    const body = pick('[data-rank-rows]');
    const updated = pick('[data-rank-updated]');
    const tiers = ['S', 'A', 'B', 'C', 'D', 'E', 'F'];
    const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 0});
    const compact = new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1});
    const shanghaiTime = new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit',
        day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
    });
    let role = 'dps';
    const unit = () => role === 'healer' ? 'HPS' : 'DPS';
    let scope = 'overall';
    let payload = null;
    let pending = true;
    let error = false;
    let message = '';

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function specLink(row, className) {
        const link = element('a', className);
        if (/^\/portal\/ptr\/spec\/[A-Za-z0-9]+\/[A-Za-z0-9]+\/$/.test(row.detail_url)) {
            link.href = row.detail_url;
        }
        return link;
    }

    function specIcon(row, size) {
        const placeholder = element('span', 'ptr-rank-icon-placeholder');
        placeholder.setAttribute('aria-hidden', 'true');
        const src = window.publishedImageUrl(row.icon_url || '');
        if (!src) return placeholder;
        const icon = element('img');
        icon.alt = '';
        icon.loading = 'lazy';
        icon.width = size;
        icon.height = size;
        icon.addEventListener('error', () => icon.replaceWith(placeholder), {once: true});
        icon.src = src;
        return icon;
    }

    function setClassColor(node, row) {
        if (/^#[a-f0-9]{6}$/i.test(row.class_color)) node.style.setProperty('--class-color', row.class_color);
    }

    function grade(row) {
        return !row.low_sample && tiers.includes(row.tier) ? row.tier : '—';
    }

    function renderTiers(rows) {
        const ranked = rows.filter(row => grade(row) !== '—');
        const averages = ranked.map(row => row.average_dps);
        const minimum = Math.min(...averages);
        const maximum = Math.max(...averages);
        const step = (maximum - minimum) / tiers.length;
        pick('[data-tier-count]').textContent = ranked.length + ' 个专精参与分档';
        tierGroups.replaceChildren(...tiers.map((tier, index) => {
            const group = element('div', 'mplus-rank-tier-group mplus-rank-tier-group-' + tier.toLowerCase());
            group.dataset.tier = tier;
            const label = element('div', 'mplus-rank-tier-label');
            let range = '—';
            if (ranked.length && (maximum > minimum || index === 0)) {
                const low = minimum + step * (tiers.length - 1 - index);
                range = index === 0 ? compact.format(low) + '+' : compact.format(low) + '–' + compact.format(low + step);
            }
            label.append(element('strong', 'mplus-rank-tier-letter', tier), element('span', '', range));
            const items = element('div', 'mplus-rank-tier-items');
            for (const row of ranked.filter(row => row.tier === tier)) {
                const card = specLink(row, 'mplus-rank-tier-card');
                setClassColor(card, row);
                card.title = row.spec_name_cn + row.class_name_cn;
                const identity = element('span', 'mplus-rank-tier-identity');
                identity.append(element('strong', '', row.spec_name_cn),
                    element('span', 'mplus-rank-tier-dps', compact.format(row.average_dps)));
                card.append(specIcon(row, 32), identity);
                items.append(card);
            }
            if (!items.childElementCount) items.append(element('span', 'mplus-rank-tier-empty', '—'));
            group.append(label, items);
            return group;
        }));
    }

    function metric(label, value, className) {
        const cell = element('div', 'mplus-rank-metric ' + className);
        cell.append(element('span', '', label), element('strong', '', value));
        return cell;
    }

    function renderRow(row, index, rows, scale) {
        const entry = element('div', 'mplus-rank-row');
        const tier = grade(row);
        const tierKey = tier === '—' ? 'unranked' : tier.toLowerCase();
        entry.classList.add('mplus-rank-tier-' + tierKey);
        if (row.rank <= 3) entry.classList.add('mplus-rank-top-' + row.rank);
        if (index && tier !== grade(rows[index - 1])) entry.classList.add('mplus-rank-tier-break');
        setClassColor(entry, row);
        entry.append(element('div', 'mplus-rank-position', number.format(row.rank)));

        const stats = element('div', 'mplus-rank-metrics');
        const average = compact.format(row.average_dps);
        const peak = compact.format(row.highest_dps);
        const sample = metric('样本', row.sample_size + '/' + row.sample_cap, 'mplus-rank-extra');
        if (row.low_sample) sample.append(element('small', 'ptr-rank-low', '样本不足'));
        stats.append(element('span', 'mplus-rank-tier tier-' + tierKey, tier),
            metric('加权 ' + unit(), average, 'primary'), metric('最高 ' + unit(), peak, 'peak'), sample,
            metric('均层', '+' + Number(row.avg_keystone_level).toFixed(1), 'mplus-rank-extra'));
        entry.append(stats);

        const plot = specLink(row, 'mplus-rank-plot');
        const identity = row.spec_name_cn + row.class_name_cn;
        const dungeons = (row.dungeon_breakdown || []).map(part => part.dungeon_name + ' ' + part.count);
        plot.title = [identity, unit(), '最低 ' + number.format(row.lower_dps), '中位 ' + number.format(row.median_dps),
            '最高 ' + number.format(row.highest_dps), ...dungeons].join(' · ');
        plot.setAttribute('aria-label', identity + '，加权 ' + unit() + ' ' + average + '，最高 ' + unit() + ' ' + peak);
        const track = element('span', 'mplus-rank-track');
        const peakBar = element('span', 'mplus-rank-peak-bar');
        const averageBar = element('span', 'mplus-rank-average-bar');
        peakBar.style.width = Math.min(100, row.highest_dps / scale * 100) + '%';
        averageBar.style.width = Math.min(100, row.average_dps / scale * 100) + '%';
        peakBar.setAttribute('aria-hidden', 'true');
        averageBar.setAttribute('aria-hidden', 'true');
        track.append(peakBar, averageBar, element('strong', 'mplus-rank-bar-label', identity));
        plot.append(specIcon(row, 26), track);
        entry.append(plot);
        return entry;
    }

    function render() {
        document.querySelectorAll('[data-metric-unit]').forEach(node => { node.textContent = unit(); });
        for (const selector of ['[data-rank-dedup]', '[data-rank-bands]']) {
            const node = pick(selector);
            node.textContent = node.textContent.replace(/DPS|HPS/g, unit());
        }
        document.querySelectorAll('h1, .mplus-rank-eyebrow').forEach(node => {
            node.textContent = node.textContent.replace(/DPS|HPS/g, unit());
        });
        document.title = document.title.replace(/DPS|HPS/g, unit());
        for (const button of roles) {
            const active = button.dataset.role === role;
            button.classList.toggle('active', active);
            button.setAttribute('aria-selected', String(active));
            button.tabIndex = active ? 0 : -1;
        }
        for (const button of scopes.querySelectorAll('[data-scope]')) {
            const active = button.dataset.scope === scope;
            button.classList.toggle('active', active);
            button.setAttribute('aria-pressed', String(active));
        }
        results.setAttribute('aria-labelledby', 'ptr-role-' + role);
        results.setAttribute('aria-busy', String(pending));
        const rows = payload?.role_rankings?.[role]?.[scope] || [];
        tierBoard.hidden = list.hidden = !rows.length;
        status.hidden = Boolean(rows.length);
        retry.hidden = !error;
        status.textContent = pending ? '正在加载 PTR 榜单…' : message || (role === 'healer' ? '暂无治疗量样本' : '此范围暂无该角色的限时样本。');
        if (!rows.length) return;

        renderTiers(rows);
        const scopeLabel = payload.scopes.find(item => item.key === scope)?.label;
        pick('[data-rank-heading]').textContent = roles.find(item => item.dataset.role === role).textContent + ' · ' + scopeLabel;
        pick('[data-rank-count]').textContent = number.format(rows.reduce((sum, row) => sum + row.sample_size, 0)) + ' 份样本';
        const scale = Math.max(1, ...rows.map(row => row.highest_dps));
        body.replaceChildren(...rows.map((row, index) => renderRow(row, index, rows, scale)));
    }

    function applySnapshot(data) {
        if (!data || data.branch !== 'ptr' || !Array.isArray(data.scopes)) throw new Error('无效的 PTR 快照');
        payload = data;
        if (!data.scopes.some(item => item.key === scope)) scope = 'overall';
        scopes.replaceChildren(...data.scopes.map(item => {
            const button = element('button', 'mplus-rank-tab');
            button.classList.toggle('is-empty', !item.has_samples);
            button.type = 'button';
            button.dataset.scope = item.key;
            button.append(element('span', '', item.label), element('small', 'ptr-scope-count', number.format(item.sample_count) + ' 份'));
            return button;
        }));
        const stamp = new Date(data.generated_at);
        if (Number.isFinite(stamp.getTime())) updated.textContent = shanghaiTime.format(stamp) + '（北京时间）';
        const timers = data.scopes.filter(item => item.dungeon_id && item.par_time_ms > 0);
        pick('[data-method-timers]').replaceChildren(...timers.map(item =>
            element('span', '', item.name + ' ' + number.format(item.par_time_ms / 1000) + ' 秒')));
        const method = data.method;
        if (!method) return;

        const gain = Number((1 / method.decay_factor).toFixed(4));
        const cutoff = method.cutoff_at ? new Date(method.cutoff_at) : null;
        const cutoffNote = cutoff && Number.isFinite(cutoff.getTime())
            ? '仅统计 ' + shanghaiTime.format(cutoff) + '（北京时间）起的战斗。' : '无硬性过期。';
        const dedup = method.dedup_scope === 'per_spec_dungeon_character'
            ? '同专精内每个角色在每个副本最多入选 1 份最高优先级限时日志。'
            : '同专精按角色去重。';
        const region = method.dedup_ignores_region
            ? '去重忽略 WCL 上传区服差异。'
            : '当前快照的去重仍区分 WCL 上传区服。';
        const decayTerm = method.decay_cap_days == null
            ? `${method.decay_factor}^天数`
            : `${method.decay_factor}^min(天数, ${method.decay_cap_days})`;
        const ilvlNote = method.min_item_level != null ? `、装等 ${method.min_item_level} 及以上` : '';
        pick('[data-rank-method]').textContent =
            `取 Zone ${method.zone_id} ${method.min_keystone_level} 层及以上${ilvlNote}的限时战斗。连续 24 小时记为一天，分数为 ${decayTerm} × ${gain}^(层数 − ${method.min_keystone_level})。${cutoffNote}`;
        const weighted = method.aggregation_weight === 'selection_score';
        const cap = `综合榜每专精总计最多 ${method.sample_cap_per_spec} 份，单副本榜各自最多 ${method.sample_cap_per_spec} 份。DPS ${weighted ? '按选样分数加权平均' : '按样本等权平均'}。`;
        pick('[data-rank-dedup]').textContent = region + dedup + cap;
        pick('[data-rank-bands]').textContent =
            `同角色类型、同统计范围内，至少有 ${method.low_sample_threshold || 5} 份样本的专精按${weighted ? '加权平均' : '平均'} DPS 极差等分为 7 档（S–F）。样本不足的专精保留排序，档位显示为 —。`;
    }

    async function load() {
        pending = true;
        error = false;
        payload = null;
        message = '';
        render();
        try {
            const response = await fetch(root.dataset.apiUrl, {headers: {Accept: 'application/json'}});
            if (!response.ok) throw new Error('榜单响应失败');
            const result = await response.json();
            if (result.status === 'empty') message = result.message;
            else if (result.status === 'ok') applySnapshot(result.data);
            else throw new Error('无效的榜单响应');
        } catch {
            error = true;
            payload = null;
            message = '暂时无法读取 PTR 榜单，请重新加载。';
        } finally {
            pending = false;
            if (!payload) updated.textContent = '暂无快照';
            render();
        }
    }

    for (const button of roles) {
        button.addEventListener('click', () => {
            role = button.dataset.role;
            render();
        });
        button.addEventListener('keydown', event => {
            const index = roles.indexOf(button);
            const offset = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
            const next = event.key === 'Home' ? 0 : event.key === 'End' ? roles.length - 1
                : offset ? (index + roles.length + offset) % roles.length : null;
            if (next === null) return;
            event.preventDefault();
            roles[next].click();
            roles[next].focus();
        });
    }
    scopes.addEventListener('click', event => {
        const button = event.target.closest('[data-scope]');
        if (!button) return;
        scope = button.dataset.scope;
        render();
    });
    retry.addEventListener('click', load);
    load();
})();
