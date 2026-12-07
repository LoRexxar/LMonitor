(() => {
    const root = document.querySelector('[data-ptr-rankings]');
    if (root) startRankings(root);

    for (const control of document.querySelectorAll('[data-ptr-copy]')) {
        control.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(control.dataset.ptrCopy);
                control.textContent = '已复制';
            } catch {
                control.textContent = '请从下方复制';
                control.closest('.ptr-fold').querySelector('.ptr-build-code').open = true;
            }
        });
    }

    function startRankings(root) {
        const pick = name => root.querySelector(name);
        const roles = Array.from(root.querySelectorAll('[data-role]'));
        const scopes = pick('[data-scope-tabs]');
        const results = pick('#ptr-scope-results');
        const status = pick('[data-rank-status]');
        const retry = pick('[data-rank-retry]');
        const tierBoard = pick('[data-tier-board]');
        const tierGroups = pick('[data-tier-groups]');
        const table = pick('[data-rank-table]');
        const body = pick('[data-rank-rows]');
        const updated = pick('[data-rank-updated]');
        const tiers = ['S', 'A', 'B', 'C', 'D', 'E', 'F'];
        const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 0});
        const shanghaiTime = new Intl.DateTimeFormat('zh-CN', {
            timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit',
            day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
        });
        let role = 'dps';
        let scope = 'overall';
        let payload = null;
        let pending = true;
        let error = false;
        let message = '';

        function element(tag, text, className) {
            const node = document.createElement(tag);
            if (text !== undefined) node.textContent = text;
            if (className) node.className = className;
            return node;
        }

        function specLink(row, className) {
            const link = element('a', undefined, className);
            if (/^\/portal\/ptr\/spec\/[A-Za-z0-9]+\/[A-Za-z0-9]+\/$/.test(row.detail_url)) {
                link.href = row.detail_url;
            }
            if (/^https:\/\/oss\.wowdaily\.cn\/wow_icons_oss\/large\/[\w.-]+$/.test(row.icon_url)) {
                const icon = element('img');
                icon.src = row.icon_url;
                icon.alt = '';
                icon.loading = 'lazy';
                icon.width = 32;
                icon.height = 32;
                icon.addEventListener('error', () => { icon.hidden = true; }, {once: true});
                link.append(icon);
            }
            const identity = row.spec_name_cn + row.class_name_cn;
            link.title = identity;
            link.append(element('strong', className === 'ptr-tier-link' ? row.spec_name_cn : identity));
            return link;
        }

        function renderTiers(rows) {
            const groups = new Map(tiers.map(tier => [tier, []]));
            for (const row of rows) {
                if (!row.low_sample && groups.has(row.tier)) groups.get(row.tier).push(row);
            }
            tierGroups.replaceChildren(...tiers.map(tier => {
                const group = element('div', undefined, 'ptr-tier mplus-rank-tier-group-' + tier.toLowerCase());
                group.dataset.tier = tier;
                const label = element('div', undefined, 'mplus-rank-tier-label');
                label.append(element('strong', tier, 'mplus-rank-tier-letter'));
                const list = element('div', undefined, 'ptr-tier-specs');
                for (const row of groups.get(tier)) list.append(specLink(row, 'ptr-tier-link'));
                if (!list.childElementCount) list.append(element('span', '—', 'ptr-muted'));
                group.append(label, list);
                return group;
            }));
        }

        function renderRow(row) {
            const entry = element('tr');
            entry.append(element('td', number.format(row.rank)));
            const tier = element('td');
            const grade = !row.low_sample && tiers.includes(row.tier) ? row.tier : '—';
            tier.append(element('span', grade, 'ptr-rank-grade'));
            if (grade !== '—') tier.firstChild.dataset.grade = grade;
            entry.append(tier);
            const identity = element('th');
            identity.scope = 'row';
            identity.append(specLink(row, 'ptr-rank-spec'));
            entry.append(identity);

            const dps = element('td', undefined, 'ptr-dps-range');
            const detail = [
                '低 ' + number.format(row.lower_dps), '中 ' + number.format(row.median_dps),
                '高 ' + number.format(row.highest_dps)
            ];
            const bar = element('div', undefined, 'ptr-dps-bar');
            const point = element('span');
            const width = row.highest_dps - row.lower_dps;
            const midpoint = width > 0 ? (row.median_dps - row.lower_dps) / width * 100 : 50;
            point.style.left = Math.max(0, Math.min(100, midpoint)) + '%';
            bar.setAttribute('aria-hidden', 'true');
            bar.append(point);
            dps.append(element('strong', number.format(row.average_dps)), bar, element('small', detail.join(' · ')));
            entry.append(dps);

            const sample = element('td');
            sample.append(element('strong', row.sample_size + '/' + row.sample_cap));
            if (row.low_sample) sample.append(element('small', '样本不足', 'ptr-low'));
            entry.append(sample, element('td', '+' + Number(row.avg_keystone_level).toFixed(1)));
            const dungeons = element('td');
            const tags = element('div', undefined, 'ptr-tags');
            for (const part of row.dungeon_breakdown || []) {
                tags.append(element('span', part.dungeon_name + ' ' + part.count));
            }
            dungeons.append(tags);
            entry.append(dungeons);
            return entry;
        }

        function render() {
            for (const button of roles) {
                const active = button.dataset.role === role;
                button.setAttribute('aria-selected', String(active));
                button.tabIndex = active ? 0 : -1;
            }
            for (const button of scopes.querySelectorAll('[data-scope]')) {
                button.setAttribute('aria-pressed', String(button.dataset.scope === scope));
            }
            results.setAttribute('aria-labelledby', 'ptr-role-' + role);
            results.setAttribute('aria-busy', String(pending));
            const rows = payload?.role_rankings?.[role]?.[scope] || [];
            tierBoard.hidden = table.hidden = !rows.length;
            status.hidden = Boolean(rows.length);
            retry.hidden = !error;
            status.textContent = pending ? '正在加载 PTR 榜单…' : message || '此范围暂无该角色的限时样本。';
            if (rows.length) {
                renderTiers(rows);
                body.replaceChildren(...rows.map(renderRow));
            }
        }

        function applySnapshot(data) {
            if (!data || data.branch !== 'ptr' || !Array.isArray(data.scopes)) throw new Error('无效的 PTR 快照');
            payload = data;
            const buttons = data.scopes.map(item => {
                const button = element('button', undefined, item.has_samples ? '' : 'is-empty');
                button.type = 'button';
                button.dataset.scope = item.key;
                button.append(element('span', item.label), element('small', number.format(item.sample_count) + ' 份'));
                return button;
            });
            scopes.replaceChildren(...buttons);
            const stamp = new Date(data.generated_at);
            if (Number.isFinite(stamp.getTime())) updated.textContent = '快照 ' + shanghaiTime.format(stamp) + '（北京时间）';
            const timers = data.scopes.filter(item => item.dungeon_id && item.par_time_ms > 0);
            pick('[data-method-timers]').replaceChildren(...timers.map(item =>
                element('span', item.name + ' ' + number.format(item.par_time_ms / 1000) + ' 秒')));
            const method = data.method;
            if (method) {
                const gain = Number((1 / method.decay_factor).toFixed(4));
                const cutoff = method.cutoff_at
                    ? '仅统计 ' + shanghaiTime.format(new Date(method.cutoff_at)) + '（北京时间）起的战斗。' : '无硬性过期。';
                const dedup = method.dedup_scope === 'per_spec_dungeon_character'
                    ? '同专精内按副本与角色去重，每个角色在每个副本最多入选 1 份最高优先级限时日志。'
                    : '同专精按角色去重。';
                pick('[data-rank-method]').textContent =
                    `取 Zone ${method.zone_id} ${method.min_keystone_level} 层及以上的限时记录。连续 24 小时记为一天，分数为 ${method.decay_factor}^min(天数, ${method.decay_cap_days}) × ${gain}^(层数 − ${method.min_keystone_level})。${dedup}取分数最高的 ${method.sample_cap_per_spec} 份，入选样本等权平均。${cutoff}`;
            }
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
    }
})();
