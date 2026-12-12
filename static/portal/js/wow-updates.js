(function () {
    'use strict';

    const search = document.getElementById('wow-updates-search');
    const clear = document.getElementById('wow-updates-clear');
    const hotfixSearch = document.getElementById('wow-hotfix-search');
    const hotfixBranch = document.getElementById('wow-hotfix-branch');
    const hotfixBuild = document.getElementById('wow-hotfix-build');
    const hotfixTable = document.getElementById('wow-hotfix-table');
    const hotfixMode = document.getElementById('wow-hotfix-mode');
    const hotfixSort = document.getElementById('wow-hotfix-sort');
    const hotfixBreakdown = document.getElementById('wow-hotfix-breakdown');
    const hotfixAdvanced = document.getElementById('wow-hotfix-advanced');
    const hotfixAdvancedSummary = document.getElementById('wow-hotfix-advanced-summary');
    const hotfixList = document.getElementById('wow-hotfix-list');
    const hotfixPagination = document.getElementById('wow-hotfix-pagination');
    const tabs = Array.from(document.querySelectorAll('[data-updates-tab]'));
    const activeTab = tabs.find(tab => tab.getAttribute('aria-selected') === 'true').dataset.updatesTab;
    const announced = document.getElementById('wow-ptr-announcements');
    const announcementList = document.getElementById('wow-ptr-announcements-list');
    const queryBranch = new URLSearchParams(window.location.search).get('branch');
    let hotfixRequest = null;
    let hotfixQueryTimer = null;
    const mobileHotfixFilters = window.matchMedia('(max-width: 760px)');
    function syncAdvancedFilters() { hotfixAdvanced.open = !mobileHotfixFilters.matches; }
    syncAdvancedFilters();
    mobileHotfixFilters.addEventListener('change', syncAdvancedFilters);
    const sections = {
        states: {url: '/portal/api/wow-skill-diff/states/', node: document.getElementById('wow-skill-diff-states'), items: null},
        reports: {url: '/portal/api/wow-skill-diffs/', node: document.getElementById('wow-skill-diff-list'), items: null},
    };
    if (['wow', 'wowt', 'wowxptr', 'wow_beta'].includes(queryBranch)) {
        sections.reports.url += `?branch=${queryBranch}`;
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function safeUrl(raw) {
        const value = String(raw || '').trim();
        if (!value || value === '-' || value === '#') return '';
        try {
            const url = new URL(value, window.location.origin);
            return ['https:', 'http:'].includes(url.protocol) ? url.href : '';
        } catch (_) {
            return '';
        }
    }

    function filtered(items) {
        const query = search.value.trim().toLowerCase();
        return query ? items.filter(item => Object.values(item).join(' ').toLowerCase().includes(query)) : items;
    }

    function message(container, text) {
        container.replaceChildren(element('p', 'wow-updates-message', text));
    }

    function addLink(container, label, raw, external) {
        const href = safeUrl(raw);
        if (!href) return;
        const link = element('a', '', label);
        link.href = href;
        if (external) {
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
        }
        container.appendChild(link);
    }

    function stateRow(item, hotfix) {
        const prefix = hotfix ? 'hotfix_' : '';
        const row = element('article', 'wow-updates-state');
        const identity = element('div', 'wow-updates-identity');
        identity.append(
            element('h3', '', hotfix ? (item.branch === 'wowxptr' ? 'PTR Hotfix' : '正式服 Hotfix') : item.branch || ''),
            element('span', 'wow-updates-build', hotfix && Number(item.hotfix_push_id) > 0
                ? `#${item.hotfix_push_id}` : item.build || '-')
        );
        const detail = element('div', 'wow-updates-detail');
        const badges = element('div', 'wow-updates-badges');
        const runFailed = item[`${prefix}last_run_status`] === '异常';
        const runStatus = item[`${prefix}last_run_status`];
        if (runStatus) badges.appendChild(element('span', `wow-updates-badge ${runFailed ? 'is-error' : 'is-normal'}`, runStatus));
        const event = String(item[`${prefix}last_event_status`] || '');
        if (event) {
            const hasUpdate = event.includes('有职业更新');
            badges.appendChild(element('span', `wow-updates-badge${hasUpdate ? ' is-update' : ''}`, hasUpdate ? (hotfix ? 'Hotfix 有更新' : '有职业更新') : event));
        }
        detail.appendChild(badges);
        const summary = item[`${prefix}summary_title`];
        if (summary) detail.appendChild(element('p', 'wow-updates-summary', summary));
        if (hotfix && item.hotfix_history_label) {
            detail.appendChild(element('p', 'wow-updates-summary', item.hotfix_history_label));
        }
        const times = element('div', 'wow-updates-times');
        for (const [key, label] of [['last_run_at', '心跳'], ['last_event_at', '事件时间']]) {
            const value = item[`${prefix}${key}`];
            if (value) times.appendChild(element('span', '', `${label}：${value}`));
        }
        detail.appendChild(times);
        const actions = element('div', 'wow-updates-actions');
        addLink(actions, hotfix ? 'Hotfix' : '报告', item[`${prefix}report_url`], false);
        addLink(actions, hotfix ? 'Hotfix Wago' : 'Wago', hotfix ? item.hotfix_wago_url : item.wago_diff_url, true);
        row.append(identity, detail, actions);
        return row;
    }

    function renderStates() {
        const {node, items} = sections.states;
        if (items === null) return;
        if (!items.length) return message(node, '暂无服务器监控配置');
        const rows = filtered(items);
        if (!rows.length) return message(node, '无匹配结果');
        node.replaceChildren();
        rows.filter(item => (item.branch === 'wow' && Number(item.hotfix_push_id || 0) > 0)
            || item.branch === 'wowxptr').forEach(item => node.appendChild(stateRow(item, true)));
        rows.slice(0, 12).forEach(item => node.appendChild(stateRow(item, false)));
    }

    function renderReports() {
        const {node, items} = sections.reports;
        if (items === null) return;
        if (!items.length) return message(node, '暂无数据');
        const rows = filtered(items);
        if (!rows.length) return message(node, '无匹配结果');
        node.replaceChildren();
        rows.slice(0, 20).forEach(item => {
            const row = element('article', 'wow-updates-report');
            const url = safeUrl(item.url);
            const title = element(url ? 'a' : 'span', '', item.title || '');
            if (url) title.href = url;
            row.appendChild(title);
            const time = String(item.time || '').replaceAll('\n', ' ').trim();
            if (time) row.appendChild(element('time', '', time));
            node.appendChild(row);
        });
    }

    function renderAnnouncements(items) {
        announcementList.replaceChildren();
        announced.hidden = !Array.isArray(items) || !items.length;
        if (announced.hidden) return;
        for (const item of items) {
            const entry = element('details', 'wow-updates-report');
            entry.append(element('summary', '', `${item.date} · ${item.title}`));
            const links = element('div', 'wow-updates-actions');
            addLink(links, '站内全文', item.url, false);
            addLink(links, '暴雪原文', item.source_url, true);
            entry.append(links);
            for (const group of item.classes) {
                entry.append(element('h3', '', group.name));
                const list = element('ul', '');
                for (const statement of group.statements) list.append(element('li', '', statement));
                entry.append(list);
            }
            announcementList.append(entry);
        }
    }

    async function load(key) {
        const section = sections[key];
        section.items = null;
        section.node.setAttribute('aria-busy', 'true');
        message(section.node, key === 'states' ? '正在加载服务器状态…' : '正在加载更新报告…');
        try {
            const response = await fetch(section.url, {headers: {'Accept': 'application/json'}});
            if (!response.ok) throw new Error('加载失败');
            const payload = await response.json();
            if (!Array.isArray(payload.data)) throw new Error('数据格式无效');
            section.items = payload.data;
            if (key === 'states') renderStates();
            else {
                renderReports();
                renderAnnouncements(payload.announcements);
            }
        } catch (_) {
            message(section.node, key === 'states' ? '服务器状态暂时无法加载。' : '更新报告暂时无法加载。');
            const retry = element('button', '', '重试');
            retry.type = 'button';
            retry.addEventListener('click', () => load(key));
            section.node.firstElementChild.appendChild(retry);
        } finally {
            section.node.setAttribute('aria-busy', 'false');
        }
    }

    function searchChanged() {
        clear.hidden = !search.value;
        renderStates();
        renderReports();
    }
    search.addEventListener('input', searchChanged);
    clear.addEventListener('click', () => {
        search.value = '';
        searchChanged();
        search.focus();
    });
    function hotfixMessage(text) {
        const row = element('tr');
        const cell = element('td', 'wow-updates-message', text);
        cell.colSpan = 3;
        row.append(cell);
        hotfixList.replaceChildren(row);
        return cell;
    }
    function updateHotfixOptions(select, values, emptyLabel) {
        if (!Array.isArray(values)) return;
        const selected = select.value;
        const options = [new Option(emptyLabel, '')];
        for (const value of values) {
            const text = String(value);
            if (text && !options.some(option => option.value === text)) options.push(new Option(text, text));
        }
        if (selected && !options.some(option => option.value === selected)) options.push(new Option(selected, selected));
        select.replaceChildren(...options);
        select.value = selected;
    }
    function hotfixField(field) {
        const fact = element('span', 'wow-hotfix-field');
        const key = String(field.key ?? '-');
        const label = String(field.label || key);
        const identity = element('span', 'wow-hotfix-field-key', label.includes(key) ? label : `${label} / ${key}`);
        fact.append(identity);
        const value = String(field.text || field.after || '-');
        const verifiedPair = (field.before !== null && field.before !== undefined && field.before !== '')
            || field.comparison === 'client_baseline';
        const arrow = verifiedPair ? value.indexOf(' → ') : -1;
        if (arrow >= 0) {
            fact.append(element('span', 'wow-hotfix-field-before', value.slice(0, arrow)),
                element('span', 'wow-hotfix-field-arrow', '→'),
                element('span', 'wow-hotfix-field-text', value.slice(arrow + 3)));
        } else {
            fact.append(element('span', 'wow-hotfix-field-text', value));
        }
        return fact;
    }
    function renderHotfixEntries(payload) {
        const entries = payload.data;
        const meta = payload.meta;
        updateHotfixOptions(hotfixBuild, meta.builds, '全部构建');
        updateHotfixOptions(hotfixTable, meta.tables, '全部表');
        const counts = meta.counts || {};
        const countParts = [];
        if (counts.change) countParts.push(element('strong', '', `已核实旧→新 ${counts.change} 条`));
        if (counts.new_value) countParts.push(element('span', '', `仅本次值 ${counts.new_value} 条（旧值未知）`));
        const pending = (counts.status || 0) + (counts.unresolved || 0);
        if (pending) countParts.push(element('span', '', `仅状态 / 未解析 ${pending} 条`));
        hotfixBreakdown.replaceChildren(...(countParts.length ? countParts : [element('span', '', '没有匹配的来源记录')]));
        hotfixList.replaceChildren();
        if (!entries.length) hotfixMessage('没有匹配的 Hotfix 来源记录');
        entries.forEach(item => {
            const row = element('tr');
            const subject = element('td', 'wow-hotfix-subject');
            subject.append(element('strong', '', String(item.title || '对象未解析')));
            subject.append(element('span', 'wow-hotfix-record-id',
                `${item.table || '-'} #${item.record_id ?? '-'}`));
            const fields = element('td', 'wow-hotfix-changes-cell');
            const flow = element('div', 'wow-hotfix-changes');
            fields.append(flow);
            const facts = Array.isArray(item.fields) ? item.fields : [];
            if (facts.length && item.kind !== 'status') {
                facts.slice(0, 5).forEach(field => flow.append(hotfixField(field)));
                if (facts.length > 5) {
                    const more = element('details', 'wow-hotfix-more');
                    more.append(element('summary', '', `展开其余 ${facts.length - 5} 个字段`));
                    const rest = element('div', 'wow-hotfix-more-changes');
                    facts.slice(5).forEach(field => rest.append(hotfixField(field)));
                    more.append(rest);
                    flow.append(more);
                }
            }
            else flow.append(element('span', 'wow-hotfix-secondary', 'data=null；无可解码字段'));
            const source = element('td', 'wow-hotfix-source');
            const sourceTop = element('div', 'wow-hotfix-source-top');
            const kind = ['change', 'new_value', 'status', 'unresolved'].includes(item.kind) ? item.kind : 'unresolved';
            const labels = {change: '确证变化', new_value: '本次配置', status: '来源状态', unresolved: '未解析'};
            sourceTop.append(element('strong', '', `push ${item.push ?? '-'}`),
                element('span', `wow-hotfix-kind is-${kind}`, String(item.status_label || labels[kind])));
            const sourceMeta = element('div', 'wow-hotfix-source-meta');
            sourceMeta.append(element('span', '', `build ${item.build || '未知'}`),
                element('span', '', `${item.branch || '-'} · ${item.region_name || '区域未核实'} / ${item.locale || '-'}`));
            const updated = element('time', 'wow-hotfix-updated',
                `更新时间（Wago）：${item.time || '未知'}`);
            updated.title = 'Wago 来源记录的 created_at，按源端时间原样显示；不是本站采集时间或报告生成时间。';
            if (item.spell_id !== null && item.spell_id !== undefined && item.spell_id !== '') {
                sourceMeta.append(element('span', '', `SpellID ${item.spell_id}`));
            }
            const links = element('div', 'wow-hotfix-links');
            addLink(links, '报告', item.report_url, false);
            addLink(links, 'Wago', item.source_url, true);
            const sourceDetails = element('details', 'wow-hotfix-source-details');
            sourceDetails.append(element('summary', '', '来源详情'), sourceMeta, links);
            source.append(sourceTop, updated, sourceDetails);
            row.append(subject, fields, source);
            hotfixList.append(row);
        });
        hotfixPagination.replaceChildren();
        hotfixPagination.hidden = !meta.total;
        if (meta.total) {
            const previous = element('button', '', '上一页');
            previous.type = 'button';
            previous.disabled = !meta.has_previous;
            previous.addEventListener('click', () => loadHotfixEntries(meta.page - 1));
            const next = element('button', '', '下一页');
            next.type = 'button';
            next.disabled = !meta.has_next;
            next.addEventListener('click', () => loadHotfixEntries(meta.page + 1));
            hotfixPagination.append(previous,
                element('span', '', `第 ${meta.page} / ${meta.total_pages} 页 · 共 ${meta.total} 条来源记录`), next);
        }
    }
    async function loadHotfixEntries(page) {
        hotfixAdvancedSummary.textContent = [hotfixBranch, hotfixBuild, hotfixTable].some(filter => filter.value)
            ? '更多筛选（已启用）' : '更多筛选（分支 / 构建 / DB2 表）';
        if (hotfixRequest) hotfixRequest.abort();
        const controller = new AbortController();
        hotfixRequest = controller;
        const params = new URLSearchParams({mode: hotfixMode.value, sort: hotfixSort.value,
            page: String(page), page_size: '20'});
        if (hotfixSearch.value.trim()) params.set('q', hotfixSearch.value.trim());
        if (hotfixBranch.value) params.set('branch', hotfixBranch.value);
        if (hotfixBuild.value) params.set('build', hotfixBuild.value);
        if (hotfixTable.value) params.set('table', hotfixTable.value);
        hotfixList.setAttribute('aria-busy', 'true');
        hotfixBreakdown.textContent = '正在统计来源事实…';
        hotfixPagination.hidden = true;
        hotfixMessage('正在查询 Hotfix 来源记录…');
        try {
            const response = await fetch(`/portal/api/hotfix-entries/?${params}`, {
                headers: {'Accept': 'application/json'}, signal: controller.signal,
            });
            if (!response.ok) throw new Error('加载失败');
            const payload = await response.json();
            if (hotfixRequest !== controller) return;
            if (!Array.isArray(payload.data) || !payload.meta) throw new Error('数据格式无效');
            renderHotfixEntries(payload);
        } catch (error) {
            if (error.name === 'AbortError' || hotfixRequest !== controller) return;
            hotfixBreakdown.textContent = '来源事实暂时不可用';
            hotfixMessage('Hotfix 来源记录暂时无法加载。');
            const retry = element('button', '', '重试');
            retry.type = 'button';
            retry.addEventListener('click', () => loadHotfixEntries(page));
            hotfixList.firstElementChild.firstElementChild.append(retry);
        } finally {
            if (hotfixRequest === controller) {
                hotfixRequest = null;
                hotfixList.setAttribute('aria-busy', 'false');
            }
        }
    }
    tabs.forEach((tab, index) => {
        tab.addEventListener('keydown', event => {
            if (event.key === ' ') {
                event.preventDefault();
                tab.click();
                return;
            }
            const offset = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
            if (!offset && event.key !== 'Home' && event.key !== 'End') return;
            event.preventDefault();
            const target = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs[tabs.length - 1] : tabs[(index + offset + tabs.length) % tabs.length];
            tab.tabIndex = -1;
            target.tabIndex = 0;
            target.focus();
        });
    });
    function followLegacyInstanceAnchor() {
        if (activeTab === 'instances' || window.location.hash !== '#wow-instance-reports') return false;
        const url = new URL(window.location.href);
        url.searchParams.set('tab', 'instances');
        window.location.replace(url);
        return true;
    }
    window.addEventListener('hashchange', followLegacyInstanceAnchor);
    function hotfixFilterChanged() {
        clearTimeout(hotfixQueryTimer);
        if (hotfixRequest) {
            hotfixRequest.abort();
            hotfixRequest = null;
        }
        hotfixQueryTimer = setTimeout(() => loadHotfixEntries(1), 280);
    }
    hotfixSearch.addEventListener('input', hotfixFilterChanged);
    [hotfixBranch, hotfixBuild, hotfixTable, hotfixMode, hotfixSort].forEach(filter => filter.addEventListener('change', () => {
        clearTimeout(hotfixQueryTimer);
        loadHotfixEntries(1);
    }));
    if (followLegacyInstanceAnchor()) return;
    if (activeTab === 'build') {
        load('states');
        load('reports');
    } else if (activeTab === 'hotfix') {
        loadHotfixEntries(1);
    } else if (activeTab === 'instances') {
        const filters = document.querySelector('.wow-instance-filters');
        // 还原与服务端列表对应的筛选值，避免缓存保留提交前的编辑。
        window.addEventListener('pageshow', event => {
            if (event.persisted) filters.reset();
        });
    }
}());
