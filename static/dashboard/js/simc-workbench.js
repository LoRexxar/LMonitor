/* SimC 十模型内联工作台：专用 API、事件委托和安全结果预览。version: 20260803a */
(() => {
    'use strict';
    const apiRoot = '/api/simc-workbench/';
    const TASK_POLL_MS = 10000;
    const state = {
        activePanel: '', taskPage: 1, taskScope: 'all', taskSpecFilter: '', taskTypeFilter: 'all',
        taskFetchInFlight: false,
        taskRequestSerial: 0, taskPollTimer: null, taskAbortController: null,
        taskResponseSignature: '', taskCompareIds: new Set(),
        benchmarkExecutionDetails: new Map(),
        detailRequestSerial: 0, detailAbortController: null, detailRequestKey: '',
        dialogStack: [],
        rows: Object.create(null),
        aplQuery: '', aplSpecFilter: '', aplBranch: '',
        aplLoadState: {
            personal: { loading: false, error: '' },
            default: { loading: false, error: '' },
        },
        converterMode: 'apl_to_cn', converterRequestSerial: 0,
        defaultAplCopyInFlight: new Set(),
        aplDetailTranslationCache: new Map(), aplDetailRow: null,
        aplDetailLanguage: 'apl', aplDetailTranslationSerial: 0,
        specOptions: [],
        aplEditor: null, aplEditorGeneration: 0,
        aplImportGeneration: 0, aplImportAbortController: null,
        resourceAbortControllers: Object.create(null),
        resourceRequestSerials: Object.create(null),
    };
    const esc = value => window.escapeHtml(String(value == null ? '' : value));
    const idOf = value => { const id = Number.parseInt(String(value), 10); return Number.isSafeInteger(id) && id > 0 ? id : 0; };
    const resourceUrl = (resource, id) => `${apiRoot}${resource}/${id ? `${id}/` : ''}`;
    const json = async (url, options = {}) => {
        if (!url.startsWith('/') || url.startsWith('//')) throw new Error('拒绝非同源请求');
        const response = await fetch(url, options);
        const payload = await response.json();
        if (!response.ok || !payload.success) throw new Error(payload.error || '请求失败');
        return payload;
    };
    const empty = text => `<div class="rounded-xl border border-dashed p-6 text-center text-gray-500">${esc(text)}</div>`;
    function renderState(host, kind, text, retry) {
        if (!host) return;
        const icon = kind === 'loading' ? '<i class="fas fa-spinner fa-spin mr-2"></i>' : '';
        const retryButton = retry ? `<button type="button" data-wb-retry="${esc(retry)}" class="simc-touch-action mt-3 rounded-lg border bg-white px-3 py-2 text-blue-700">原位重试</button>` : '';
        host.innerHTML = `<div class="rounded-xl border border-dashed p-5 text-center text-gray-500">${icon}${esc(text)}${retryButton}</div>`;
    }
    function captureDialogState() {
        const dialog = document.getElementById('simc-workbench-dialog');
        const body = document.getElementById('simc-dialog-body');
        if (!dialog || dialog.classList.contains('hidden') || !body || !body.innerHTML.trim()) return null;
        return {
            html: body.innerHTML,
            title: document.getElementById('simc-dialog-title')?.textContent || '',
            scrollTop: document.getElementById('simc-workbench-dialog-content')?.scrollTop || 0,
        };
    }
    function pushDialogState() {
        const snapshot = captureDialogState();
        if (snapshot) state.dialogStack.push(snapshot);
    }
    function restoreDialogState() {
        const snapshot = state.dialogStack.pop();
        if (!snapshot) return false;
        cancelDetailRequest();
        const body = document.getElementById('simc-dialog-body');
        const title = document.getElementById('simc-dialog-title');
        const panel = document.getElementById('simc-workbench-dialog-content');
        if (body) body.innerHTML = snapshot.html;
        if (title) title.textContent = snapshot.title;
        if (panel) panel.scrollTop = snapshot.scrollTop;
        return true;
    }
    function openDialog(type) {
        if (typeof window.openSimcWorkbenchDialog !== 'function') throw new Error('统一详情对话框不可用');
        state.dialogStack = [];
        window.openSimcWorkbenchDialog(type, null);
        return document.getElementById('simc-dialog-body');
    }
    function setAplDialogLayout(active) {
        const body = document.getElementById('simc-dialog-body');
        const panel = document.getElementById('simc-workbench-dialog-content');
        const viewport = panel?.parentElement;
        [body, panel, viewport].forEach(node => node?.classList.toggle('is-apl-editor-layout', active));
    }
    function destroyAplEditor() {
        state.aplEditorGeneration += 1;
        state.aplImportGeneration += 1;
        state.aplImportAbortController?.abort();
        state.aplImportAbortController = null;
        if (state.aplEditor) {
            state.aplEditor.destroy();
            state.aplEditor = null;
        }
        setAplDialogLayout(false);
    }
    function closeDialog() {
        cancelDetailRequest();
        destroyAplEditor();
        if (typeof window.closeSimcWorkbenchDialog === 'function') window.closeSimcWorkbenchDialog();
        state.dialogStack = [];
    }
    function beginResourceRequest(resource) {
        const key = String(resource);
        state.resourceRequestSerials[key] = (state.resourceRequestSerials[key] || 0) + 1;
        if (state.resourceAbortControllers[key]) state.resourceAbortControllers[key].abort();
        const controller = new AbortController();
        state.resourceAbortControllers[key] = controller;
        return { serial: state.resourceRequestSerials[key], key, controller };
    }
    function isCurrentResourceRequest(request) {
        return request.serial === state.resourceRequestSerials[request.key]
            && request.controller === state.resourceAbortControllers[request.key];
    }
    function cancelDetailRequest() {
        state.detailRequestSerial += 1;
        if (state.detailAbortController) state.detailAbortController.abort();
        state.detailAbortController = null;
        state.detailRequestKey = '';
    }
    function beginDetailRequest(key) {
        cancelDetailRequest();
        const controller = new AbortController();
        state.detailAbortController = controller;
        state.detailRequestKey = String(key);
        return { serial: state.detailRequestSerial, key: state.detailRequestKey, controller };
    }
    function isCurrentDetailRequest(request) {
        return request.serial === state.detailRequestSerial
            && request.key === state.detailRequestKey
            && request.controller === state.detailAbortController;
    }
    const buttons = (resource, row) => {
        const id = idOf(row.id);
        if (!id) return '';
        const active = row.is_active !== false;
        return `<button data-wb-action="detail" data-resource="${esc(resource)}" data-id="${id}" class="text-blue-700">详情</button> <button data-wb-action="${active ? 'archive' : 'restore'}" data-resource="${esc(resource)}" data-id="${id}" class="text-amber-700">${active ? '停用' : '恢复'}</button>`;
    };
    function syncTaskHistoryScopeTabs() {
        document.querySelectorAll('[data-task-history-scope]').forEach(button => {
            const active = button.dataset.taskHistoryScope === state.taskScope;
            button.setAttribute('aria-selected', active ? 'true' : 'false');
            button.className = active
                ? 'border-b-2 border-blue-600 px-3 py-2 text-sm font-bold text-blue-700'
                : 'border-b-2 border-transparent px-3 py-2 text-sm font-bold text-slate-500 hover:text-slate-800';
        });
    }
    function syncTaskHistoryFilters() {
        const specSelect = document.querySelector('[data-task-history-spec]');
        const typeSelect = document.querySelector('[data-task-history-type]');
        if (specSelect) specSelect.value = state.taskSpecFilter;
        if (typeSelect) {
            typeSelect.value = state.taskTypeFilter;
            ['all', 'benchmark'].forEach(value => {
                const option = typeSelect.querySelector(`option[value="${value}"]`);
                if (option) option.disabled = Boolean(state.taskSpecFilter);
            });
        }
    }
    async function loadTaskHistorySpecOptions() {
        const select = document.querySelector('[data-task-history-spec]');
        if (!select || select.dataset.loaded === '1') return;
        await loadSpecOptions();
        select.innerHTML = '<option value="">全部专精</option>' + state.specOptions.map(row => (
            `<option value="${esc(row.value)}">${esc(row.label || `${row.spec_label} · ${row.class_label}`)}</option>`
        )).join('');
        select.dataset.loaded = '1';
        syncTaskHistoryFilters();
    }
    async function toggleTaskFavorite(button) {
        const taskId = idOf(button.dataset.taskFavoriteId);
        const action = button.dataset.taskFavoriteAction;
        if (!taskId || !['favorite', 'unfavorite'].includes(action)) return;
        button.disabled = true;
        try {
            await json(resourceUrl('task-favorites', taskId), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: JSON.stringify({ action }),
            });
            state.taskResponseSignature = '';
            await loadTasks(state.taskPage);
            window.showMessage(action === 'favorite' ? '任务已收藏' : '已取消收藏', 'success');
        } finally {
            button.disabled = false;
        }
    }
    async function deleteTask(button) {
        const taskId = idOf(button.dataset.taskDelete);
        if (!taskId || !window.confirm('删除后该任务将不再显示，是否继续？')) return;
        button.disabled = true;
        try {
            await json(resourceUrl('tasks', taskId), {
                method: 'DELETE',
                headers: { 'X-CSRFToken': window.getCSRFToken() },
            });
            state.taskResponseSignature = '';
            await loadTasks(state.taskPage);
            window.showMessage('任务已删除', 'success');
        } catch (error) {
            window.showMessage(`删除失败：${error.message}`, 'error');
        } finally {
            button.disabled = false;
        }
    }
    async function rerunBenchmarkCase(button) {
        const [executionId, caseId] = String(button.dataset.benchmarkCaseRerun || '').split(':').map(idOf);
        if (!executionId || !caseId || !window.confirm('只重跑这个专精子任务？历史任务和结果不会被修改。')) return;
        button.disabled = true;
        try {
            await json(`/api/simc-benchmarks/executions/${executionId}/cases/${caseId}/rerun/`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: '{}',
            });
            window.showMessage('专精子任务已作为独立执行重新创建', 'success');
            state.taskResponseSignature = '';
            await loadTasks(state.taskPage);
        } finally {
            if (button.isConnected) button.disabled = false;
        }
    }

    async function loadTasks(page = 1, { background = false } = {}) {
        state.taskPage = Number.isSafeInteger(Number(page)) && Number(page) > 0 ? Number(page) : 1;
        state.taskScope = state.taskScope === 'favorites' ? 'favorites' : 'all';
        syncTaskHistoryScopeTabs();
        const requestedPage = state.taskPage;
        const host = document.getElementById('simc-wb-task-list');
        if (!host) return;
        if (background && state.taskFetchInFlight) {
            scheduleTaskRefresh(true);
            return;
        }
        const requestSerial = ++state.taskRequestSerial;
        const expandedExecutionState = new Map(
            Array.from(host.querySelectorAll('[data-benchmark-task-toggle][aria-expanded="true"]')).map(button => {
                const executionId = idOf(button.dataset.benchmarkTaskToggle);
                const cases = document.getElementById(button.getAttribute('aria-controls'));
                return [executionId, { scrollTop: cases?.scrollTop || 0 }];
            }).filter(([executionId]) => Boolean(executionId))
        );
        const expandedExecutionIds = new Set(expandedExecutionState.keys());
        if (!background) renderState(host, 'loading', '正在加载任务…');
        if (state.taskAbortController) state.taskAbortController.abort();
        const controller = new AbortController();
        state.taskAbortController = controller;
        state.taskFetchInFlight = true;
        let data;
        try {
            data = await json(`${resourceUrl('history')}?page=${requestedPage}&page_size=20&scope=${encodeURIComponent(state.taskScope)}&spec=${encodeURIComponent(state.taskSpecFilter)}&simulation_type=${encodeURIComponent(state.taskTypeFilter)}`, { signal: controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            if (requestSerial === state.taskRequestSerial && state.activePanel === 'tasks') {
                if (background) scheduleTaskRefresh(true);
                else renderState(host, 'error', '加载失败，请稍后重试', 'tasks');
            }
            return;
        } finally {
            if (requestSerial === state.taskRequestSerial) {
                state.taskFetchInFlight = false;
                if (state.taskAbortController === controller) state.taskAbortController = null;
            }
        }
        if (requestSerial !== state.taskRequestSerial || state.activePanel !== 'tasks') return;
        const hasActive = data.data.some(row => row.row_type === 'benchmark_execution' ? ['pending', 'running'].includes(row.status) : [0, 1, 4].includes(Number(row.status)));
        const responseSignature = JSON.stringify({ scope: state.taskScope, data: data.data, pagination: data.pagination || {} });
        if (background && responseSignature === state.taskResponseSignature) {
            scheduleTaskRefresh(hasActive);
            return;
        }
        state.taskResponseSignature = responseSignature;
        state.rows.history = data.data || [];
        const availableTaskCompareIds = new Set(data.data
            .filter(row => Number(row.status) === 2 && row.can_compare === true)
            .map(row => idOf(row.id))
            .filter(Boolean));
        state.taskCompareIds = new Set([...state.taskCompareIds].filter(compareId => availableTaskCompareIds.has(compareId)));
        const compareCount = state.taskCompareIds.size;

        host.innerHTML = data.data.length ? `<div class="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-violet-200 bg-violet-50 p-3" data-task-compare-toolbar><span class="text-sm text-violet-900"><i class="fas fa-check-square mr-1" aria-hidden="true"></i>勾选至少两个已完成结果，生成对比页面</span><button type="button" data-task-compare-submit${compareCount < 2 ? ' disabled' : ''} class="simc-touch-action rounded-lg bg-violet-700 px-3 py-2 text-sm text-white disabled:cursor-not-allowed disabled:opacity-50"><i class="fas fa-balance-scale mr-1" aria-hidden="true"></i>生成对比结果（${compareCount}）</button></div><div class="simc-task-list">${data.data.map(row => {
            if (row.row_type === 'benchmark_execution') {
                Object.assign(row, state.benchmarkExecutionDetails.get(String(row.execution_id || row.id)) || {});
                const executionId = idOf(row.execution_id || row.id);
                const expanded = expandedExecutionIds.has(executionId);
                const runCounts = row.run_counts || {};
                const executionActive = row.is_active === true
                    || (row.is_active == null && ['pending', 'running'].includes(row.status));
                const runCount = key => Math.max(0, Number(runCounts[key]) || 0);
                const terminalRunCount = runCount('success') + runCount('failed') + runCount('cancelled');
                const totalRunCount = Math.max(0, Number(row.run_count) || 0);
                const runSummaryParts = [
                    `Run ${terminalRunCount}/${totalRunCount}`,
                    `成功 ${runCount('success')}`,
                ];
                if (runCount('running')) runSummaryParts.push(`${executionActive ? '运行' : '中断遗留'} ${runCount('running')}`);
                if (runCount('pending')) runSummaryParts.push(`${executionActive ? '等待' : '未执行遗留'} ${runCount('pending')}`);
                if (runCount('failed')) runSummaryParts.push(`失败 ${runCount('failed')}`);
                if (runCount('cancelled')) runSummaryParts.push(`取消 ${runCount('cancelled')}`);
                const runSummary = runSummaryParts.join(' · ');
                const residueNotice = !executionActive && (runCount('pending') > 0 || runCount('running') > 0)
                    ? '<div class="simc-benchmark-task__residue-note">Execution 已结束；遗留 Run 不会继续自动运行。</div>'
                    : '';
                const executionProgress = row.progress !== null && row.progress !== '' && Number.isFinite(Number(row.progress))
                    ? Math.max(0, Math.min(100, Number(row.progress))) : null;
                const executionProgressLabel = executionActive ? '总进度' : '子任务收口';
                const cases = (row.cases || []).map(item => {
                    const itemProgress = Number.isFinite(Number(item.progress))
                        ? Math.max(0, Math.min(100, Number(item.progress))) : null;
                    const itemStatus = ['pending', 'running', 'success', 'partial', 'failed', 'cancelled'].includes(item.status)
                        ? item.status : 'pending';
                    const specLabel = esc(item.labels?.spec || item.coordinate?.spec_key || '—');
                    const scenarioLabel = esc(item.labels?.scenario || item.coordinate?.scenario_key || '—');
                    const profileLabel = esc(item.labels?.profile || item.coordinate?.profile_key || '—');
                    const rerun = !executionActive && idOf(item.case_id)
                        ? `<button type="button" data-benchmark-case-rerun="${executionId}:${idOf(item.case_id)}" class="simc-touch-action simc-task-secondary-action"><i class="fas fa-redo-alt" aria-hidden="true"></i><span>重跑</span></button>`
                        : '';
                    const error = item.error ? `<div class="simc-benchmark-task-case__error"><strong>错误：</strong>${esc(item.error)}</div>` : '';
                    const progress = itemProgress == null
                        ? '<div class="simc-benchmark-task-case__progress is-unknown"><span>待上报</span></div>'
                        : `<div class="simc-benchmark-task-case__progress"><div class="simc-task-progress__track"><div class="simc-task-progress__fill" style="width:${itemProgress}%"></div></div><strong>${itemProgress}%</strong></div>`;
                    return `<div class="simc-benchmark-task-case" data-status="${itemStatus}"><div class="simc-benchmark-task-case__identity"><span class="simc-benchmark-task-case__fact"><small>专精</small><strong>${specLabel}</strong></span><span class="simc-benchmark-task-case__fact"><small>场景</small><strong>${scenarioLabel}</strong></span><span class="simc-benchmark-task-case__fact"><small>Profile</small><strong>${profileLabel}</strong></span></div>${progress}<div class="simc-benchmark-task-case__actions"><span class="simc-task-status is-${itemStatus}">${esc(item.status_label || '未知')}</span>${rerun}</div>${error}</div>`;
                }).join('');
                const summaryProgress = executionProgress == null
                    ? `<div class="simc-benchmark-task-summary__progress is-unknown"><span class="simc-benchmark-task-summary__label">${executionProgressLabel}</span><span>待上报</span></div>`
                    : `<div class="simc-benchmark-task-summary__progress"><span class="simc-benchmark-task-summary__label">${executionProgressLabel}</span><div class="simc-task-progress"><div class="simc-task-progress__track"><div class="simc-task-progress__fill" style="width:${executionProgress}%"></div></div><strong>${executionProgress}%</strong></div></div>`;
                return `<article class="simc-task-card simc-benchmark-task-group"><div class="simc-benchmark-task-summary"><div class="simc-benchmark-task-summary__identity"><div class="simc-task-card__eyebrow"><span class="simc-task-type">基准面板</span><span class="simc-task-id">执行 #${executionId}</span></div><h4 class="simc-task-card__title">${esc(row.name)}</h4></div><div class="simc-benchmark-task-summary__metrics"><div class="simc-benchmark-task-summary__fact"><span class="simc-benchmark-task-summary__label">执行状态</span><span class="simc-task-status is-${esc(row.status)}">${esc(row.status_label)}</span></div><div class="simc-benchmark-task-summary__fact simc-benchmark-task-summary__runs"><span class="simc-benchmark-task-summary__label">Run 状态</span><span>${esc(runSummary)}</span></div>${summaryProgress}</div><button type="button" data-benchmark-task-toggle="${executionId}" aria-expanded="${expanded}" aria-controls="simc-benchmark-task-cases-${executionId}" class="simc-touch-action simc-benchmark-task-summary__toggle">${expanded ? '收起子任务进度' : '展开子任务进度'}</button></div>${residueNotice}<div id="simc-benchmark-task-cases-${executionId}" class="simc-benchmark-task-cases" data-benchmark-task-cases="${executionId}"${expanded ? '' : ' hidden'}>${cases || '暂无独立任务'}</div></article>`;
            }
            const status = Number(row.status);
            const isActive = [0, 1, 4].includes(status);
            const hasProgress = isActive && row.progress !== null && row.progress !== '' && Number.isFinite(Number(row.progress));
            const progress = hasProgress ? Math.max(0, Math.min(100, Number(row.progress))) : 0;
            const progressBar = hasProgress ? `<div class="simc-task-progress"><div class="simc-task-progress__track"><div class="simc-task-progress__fill" style="width:${progress}%"></div></div><span>${progress}%</span></div>` : '';
            const resource = 'tasks';
            const statusClass = status === 2 ? 'is-success' : [3, 5].includes(status) ? 'is-failed' : status === 1 ? 'is-running' : 'is-pending';
            const statusIcon = status === 2 ? 'fa-check-circle' : status === 3 ? 'fa-exclamation-circle' : status === 5 ? 'fa-ban' : status === 1 ? 'fa-spinner fa-spin' : 'fa-clock';
            const typeLabel = row.mode === 'comparison' ? '候选对比' : row.mode === 'attribute_sweep' ? '属性寻优' : '普通模拟';
            const rerunButton = `<button type="button" data-task-rerun="${idOf(row.id)}" class="simc-touch-action simc-task-secondary-action"><i class="fas fa-redo-alt" aria-hidden="true"></i><span>重跑</span></button>`;
            const favoriteAction = row.is_favorite === true ? 'unfavorite' : 'favorite';
            const favoriteLabel = row.is_favorite === true ? '取消收藏' : '收藏';
            const favoriteButton = `<button type="button" data-task-favorite-id="${idOf(row.id)}" data-task-favorite-action="${favoriteAction}" aria-pressed="${row.is_favorite === true}" title="${favoriteLabel}" class="simc-touch-action simc-task-secondary-action"><i class="${row.is_favorite === true ? 'fas' : 'far'} fa-star text-amber-500" aria-hidden="true"></i><span>${favoriteLabel}</span></button>`;
            const pendingActions = status === 0 ? `<button type="button" data-task-status="5" data-task-id="${idOf(row.id)}" title="取消任务" class="simc-touch-action simc-task-secondary-action"><i class="fas fa-ban" aria-hidden="true"></i><span>取消</span></button><button type="button" data-task-status="3" data-task-id="${idOf(row.id)}" title="标记失败" class="simc-touch-action simc-task-secondary-action"><i class="fas fa-exclamation-circle" aria-hidden="true"></i><span>失败</span></button>` : '';
            const deleteButton = [2, 3, 5].includes(status) ? `<button type="button" data-task-delete="${idOf(row.id)}" title="删除任务" class="simc-touch-action simc-task-secondary-action text-red-700"><i class="fas fa-trash-alt" aria-hidden="true"></i><span>删除</span></button>` : '';
            const resourceMeta = `<div class="simc-task-card__resources" aria-label="任务资源"><span title="APL：${esc(row.apl_name || '—')}"><b>APL</b><em>${esc(row.apl_name || '—')}</em></span><span title="天赋字符串：${esc(row.talent_display_name || row.talent_name || '—')}"><b>天赋字符串</b><em>${esc(row.talent_display_name || row.talent_name || '—')}</em></span></div>`;
            const cardAction = status === 2 && row.can_compare === true ? 'compare' : status === 3 ? 'error' : '';
            return `<article class="simc-task-card simc-responsive-row${cardAction ? ' is-status-actionable' : ''}"${cardAction ? ` data-task-card-action="${cardAction}" data-task-card-id="${idOf(row.id)}"` : ''}>
                ${row.can_compare === true && status === 2 ? `<label class="simc-task-card__select"><input type="checkbox" data-task-compare-id="${idOf(row.id)}" aria-label="选择任务 ${idOf(row.id)} 进行对比" class="accent-violet-600"${state.taskCompareIds.has(idOf(row.id)) ? ' checked' : ''}></label>` : ''}
                <div class="simc-task-card__main">
                    <div class="simc-task-card__kind"><span class="simc-task-id">#${idOf(row.id)}</span><span class="simc-task-type">${typeLabel}</span></div>
                    <div class="simc-task-card__identity">
                        <h4 class="simc-task-card__title">${esc(row.name || `任务 #${idOf(row.id)}`)}</h4>
                        ${resourceMeta}
                    </div>
                    <div class="simc-task-card__meta"><span class="simc-task-card__context"><span class="simc-task-card__scenario" title="战斗场景：${esc(row.battle_scenario || '—')}"><b>场景</b><em>${esc(row.battle_scenario || '—')}</em></span><time><i class="far fa-calendar-alt" aria-hidden="true"></i>${esc(row.created_at)}</time></span><span class="simc-task-status ${statusClass}"><i class="fas ${statusIcon}" aria-hidden="true"></i>${esc(row.status_label)}</span></div>
                    ${progressBar}
                </div>
                <div class="simc-task-card__actions"><a href="/dashboard/simc/${resource}/${idOf(row.id)}/" target="_blank" rel="noopener noreferrer" class="simc-touch-action simc-task-primary-action"><i class="fas fa-list-alt" aria-hidden="true"></i><span>查看详情</span></a>${favoriteButton}${pendingActions}${rerunButton}${deleteButton}</div>
            </article>`;
        }).join('')}</div>` : empty(state.taskScope === 'favorites' ? '暂无收藏任务' : '暂无记录');

        expandedExecutionState.forEach((saved, executionId) => {
            const cases = document.querySelector(`[data-benchmark-task-cases="${executionId}"]`);
            if (cases) cases.scrollTop = saved.scrollTop;
        });
        renderPagination(data.pagination || {}, requestedPage);
        scheduleTaskRefresh(hasActive);
    }

    function scheduleTaskRefresh(hasActive) {
        if (state.taskPollTimer) {
            clearTimeout(state.taskPollTimer);
            state.taskPollTimer = null;
        }
        if (!hasActive || state.activePanel !== 'tasks') return;
        const page = state.taskPage;
        state.taskPollTimer = setTimeout(() => {
            state.taskPollTimer = null;
            if (state.activePanel !== 'tasks' || page !== state.taskPage) return;
            loadTasks(page, { background: true }).catch(() => scheduleTaskRefresh(true));
        }, TASK_POLL_MS);
    }

    function renderPagination(pagination) {
        const paginationHost = document.getElementById('simc-wb-task-pagination');
        if (!paginationHost) return;

        const { total = 0, total_pages = 1, page = 1, page_size = 20 } = pagination;
        if (total === 0 || total_pages <= 1) {
            paginationHost.innerHTML = '';
            return;
        }

        const buttons = [];
        if (page > 1) {
            buttons.push(`<button data-pagination-page="${page - 1}" class="px-3 py-1 border rounded hover:bg-gray-100">上一页</button>`);
        }

        const start = Math.max(1, page - 2);
        const end = Math.min(total_pages, page + 2);
        for (let i = start; i <= end; i++) {
            const active = i === page ? 'bg-blue-600 text-white' : 'border hover:bg-gray-100';
            buttons.push(`<button data-pagination-page="${i}" class="px-3 py-1 rounded ${active}">${i}</button>`);
        }

        if (page < total_pages) {
            buttons.push(`<button data-pagination-page="${page + 1}" class="px-3 py-1 border rounded hover:bg-gray-100">下一页</button>`);
        }

        paginationHost.innerHTML = `<div class="flex items-center justify-between mt-3 text-sm"><div class="text-gray-600">共 ${total} 条记录，第 ${page}/${total_pages} 页</div><div class="flex gap-2">${buttons.join('')}</div></div>`;
    }
    function renderTaskRanking(rows) {
        const ranking = Array.isArray(rows) ? rows : [];
        if (!ranking.length) return '<p class="mt-2 text-sm text-gray-500">暂无可排名的 DPS 结果</p>';
        const best = Math.max(...ranking.map(row => Number(row.dps)).filter(Number.isFinite));
        const body = [...ranking].sort((a, b) => (Number(a.rank) || 9999) - (Number(b.rank) || 9999)).map(row => {
            const dps = Number(row.dps);
            const gap = Number.isFinite(dps) && Number.isFinite(best) ? best - dps : null;
            return `<tr class="border-t"><td class="p-2">${esc(row.rank || '-')}</td><td class="p-2">${esc(row.label || row.name || `任务 #${row.id}`)}</td><td class="p-2 text-right">${Number.isFinite(dps) ? Math.round(dps).toLocaleString() : '-'}</td><td class="p-2 text-right">${gap == null ? '-' : Math.round(gap).toLocaleString()}</td></tr>`;
        }).join('');
        return `<div class="mt-2 overflow-x-auto"><table class="w-full text-sm"><thead><tr class="text-left text-gray-500"><th class="p-2">排名</th><th class="p-2">候选任务</th><th class="p-2 text-right">DPS 排名</th><th class="p-2 text-right">距最佳</th></tr></thead><tbody>${body}</tbody></table></div>`;
    }

    function renderAttributeReport(report) {
        if (!report || typeof report !== 'object') return '<p class="mt-2 text-sm text-gray-500">此任务没有 attribute_report</p>';
        const candidates = Array.isArray(report.candidates) ? report.candidates : [];
        const candidateRows = candidates.map(candidate => `<tr class="border-t"><td class="p-2">${esc(candidate.round ?? '-')}</td><td class="p-2">${esc(candidate.label || `#${candidate.id || '-'}`)}</td><td class="p-2">${esc(JSON.stringify(candidate.ratings || {}))}</td><td class="p-2 text-right">${esc(candidate.dps ?? '-')}</td></tr>`).join('');
        const safePath = (Array.isArray(report.search_path) ? report.search_path : []).map(point => ({
            round: point?.round ?? null,
            ratings: point?.ratings && typeof point.ratings === 'object' ? point.ratings : {},
            dps: point?.dps ?? null,
        }));
        return `<div class="mt-2 rounded-lg border bg-amber-50 p-3 text-sm"><div>算法：${esc(report.algorithm || '-')} ${esc(report.algorithm_version || '')} · 步长 ${esc(report.step ?? '-')} · 容差 ${esc(report.tolerance ?? '-')}</div><div class="mt-1">轮次：${esc(report.rounds_completed ?? 0)} / ${esc(report.current_round ?? '-')} · 状态：${esc(report.stop_reason || '运行中')} · 局部最优：${report.local_optimum === true ? '是' : report.local_optimum === false ? '否' : '-'}</div><div class="mt-1">初始属性：<code>${esc(JSON.stringify(report.initial_ratings || {}))}</code> · 总评分：${esc(report.total_rating ?? '-')}</div><div class="mt-3 overflow-x-auto"><table class="w-full text-xs"><thead><tr class="text-left text-gray-500"><th class="p-2">轮次</th><th class="p-2">候选</th><th class="p-2">属性</th><th class="p-2 text-right">DPS</th></tr></thead><tbody>${candidateRows || '<tr><td colspan="4" class="p-2 text-gray-500">暂无候选摘要</td></tr>'}</tbody></table></div>${safePath.length ? `<details class="mt-2"><summary>搜索路径（安全摘要）</summary><pre class="mt-1 overflow-auto text-xs">${esc(JSON.stringify(safePath, null, 2))}</pre></details>` : ''}</div>`;
    }

    function safeRunErrorSummary(run) {
        if (!run || run.status !== 'failed') return '';
        // error_detail may contain commands, paths or stderr. The browser audit only
        // exposes the API's dedicated safe summary when present, otherwise a fixed label.
        const summary = typeof run.error_summary === 'string' ? run.error_summary.trim().slice(0, 200) : '';
        return summary || '执行失败（详细错误已隐藏）';
    }

    async function showRunInput(taskId, runId) {
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;
        renderState(host, 'loading', '正在生成 SimC 输入…');
        const data = await json(`/api/simc-workbench/tasks/${taskId}/runs/${runId}/input/`);
        const payload = data.data || {};
        host.innerHTML = `<div class="flex flex-wrap items-start justify-between gap-3"><h4 class="font-bold">Run #${esc(payload.sequence)} · SimC 输入</h4><button type="button" data-wb-close-detail class="simc-touch-action rounded-lg border px-3 py-2">返回</button></div><pre class="mt-3 max-h-[70vh] overflow-auto rounded-lg border bg-slate-950 p-4 text-xs leading-5 text-slate-100"><code data-run-input-content></code></pre>`;
        const code = host.querySelector('[data-run-input-content]');
        if (code) code.textContent = payload['content'] || '';
    }

    async function showTaskDetail(resource, id) {
        resource = 'tasks';
        window.openSimcWorkbenchDialog('task-detail', null);
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;
        const detailRequest = beginDetailRequest(`task:${resource}:${id}`);
        renderState(host, 'loading', '正在加载详情…');
        let data;
        try {
            data = await json(resourceUrl(resource, id), { signal: detailRequest.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            throw error;
        }
        if (!isCurrentDetailRequest(detailRequest)) return;
        const row = data.data || {};
        const artifacts = Array.isArray(row.artifacts) ? row.artifacts : [];
        const taskFailed = Number(row.status) === 3;
        const artifactList = artifacts.length ? artifacts.map(artifact => `<div class="mt-2 text-sm">${esc(artifact.file_name || artifact.artifact_type || '产物')}${artifact.can_preview === true ? ` <a href="${esc(artifact.preview_url)}" target="_blank" rel="noopener noreferrer" class="text-blue-700">打开报告</a>` : ''}</div>`).join('') : `<p class="mt-2 text-sm text-gray-500">${taskFailed ? '本次失败未生成原生报告' : '暂无结果产物'}</p>`;

        const params = row.simulation_params || {};
        const editable = row.profile_id && row.template_id && row.apl_id && row.profile_version_id && row.template_version_id && row.apl_version_id;
        const rerunButton = editable ? `<button data-task-rerun="${idOf(row.id)}" class="rounded-lg border px-3 py-2 text-blue-700">编辑后重跑</button>` : '';
        const compareButton = row.report_url ? `<button data-wb-action="compare" data-resource="tasks" data-id="${idOf(row.id || id)}" class="rounded-lg border px-3 py-2 text-purple-700">查看对比结果</button>` : '';
        const runs = Array.isArray(row.runs) ? row.runs : [];
        const taskErrors = Array.from(new Set([
            ...runs.filter(run => run?.status === 'failed').map(run => safeRunErrorSummary(run)),
            String(row.task_error_summary || '').trim(),
        ].filter(Boolean))).slice(0, 5);
        const taskErrorPanel = taskFailed ? `<section class="mt-4 rounded-lg border border-red-200 bg-red-50 p-4"><h5 class="font-semibold text-red-800">任务错误</h5>${taskErrors.length ? taskErrors.map(error => `<p class="mt-2 whitespace-pre-wrap text-sm text-red-700">${esc(error)}</p>`).join('') : '<p class="mt-2 text-sm text-red-700">任务执行失败，未记录可展示的错误摘要。</p>'}</section>` : '';
        const runList = runs.length ? runs.map(run => {
            const errorSummary = String(run.error_summary || '').trim();
            const errorTooltip = errorSummary ? `<span class="simc-error-tooltip"><button type="button" class="simc-error-tooltip__trigger" aria-label="查看 Run #${esc(run.sequence)} 失败详情"><i class="fas fa-exclamation-circle" aria-hidden="true"></i></button><span class="simc-error-tooltip__content" role="tooltip">${esc(errorSummary)}</span></span>` : '';
            return `<article class="mt-2 rounded border p-3 text-xs"><div class="flex flex-wrap items-center justify-between gap-2"><div class="font-medium">Run #${esc(run.sequence)} · ${esc(run.status)} · DPS ${esc(run.result_summary?.dps ?? '-')} ${errorTooltip}</div><button type="button" data-run-input data-task-id="${idOf(row.id)}" data-run-id="${idOf(run.id)}" class="simc-touch-action rounded border px-2 py-1 text-blue-700">查看 SimC 输入</button></div><dl class="mt-2 grid gap-1 md:grid-cols-2"><div>input_hash：<code class="break-all">${esc(run.input_hash || '-')}</code></div><div>开始：${esc(run.started_at || '-')}</div><div>完成：${esc(run.completed_at || '-')}</div></dl></article>`;
        }).join('') : '<p class="mt-2 text-sm text-gray-500">暂无执行轮次</p>';
        const report = row.report_summary || null;
        const resultSummary = report
            ? window.SimcResultReport.renderSummary(report)
            : `<section class="mt-4 rounded-lg border p-4 text-sm text-gray-500">${taskFailed ? '任务失败，暂无可展示的模拟结论。' : '暂无可用的结构化模拟结论。'}</section>`;
        const completeReport = report ? window.SimcResultReport.renderDetails(report) : '';
        const comparisonSections = row.mode === 'comparison' || row.mode === 'attribute_sweep' ? `<section class="mt-4"><h5 class="font-semibold">DPS 排名 · 距最佳 · 候选 Run</h5>${renderTaskRanking(row.ranking)}</section><section class="mt-4"><h5 class="font-semibold">属性分析</h5>${renderAttributeReport(row.attribute_report)}</section>` : '';
        host.innerHTML = `<div class="flex flex-wrap justify-between gap-2"><h4 class="font-bold">任务详情：${esc(row.name || `#${id}`)}</h4><div>${compareButton}${rerunButton}<button class="ml-2" data-wb-close-detail>关闭</button></div></div><dl class="mt-3 grid gap-2 text-sm md:grid-cols-3"><div>状态：${esc(row.status_label)}</div><div>DPS：${esc(row.result_summary?.dps ?? '-')}</div><div>更新时间：${esc(row.updated_at)}</div></dl>${taskErrorPanel}${window.SimcCastPlan?.report(params.cast_plan, report, row.cast_labels) || ''}${resultSummary}${comparisonSections}<section class="mt-6 border-t pt-4"><div><h5 class="font-semibold">配置与复现</h5><p class="text-xs text-gray-500">模拟输入、冻结资源、执行轮次与产物集中后置。</p></div>${editable ? `<details class="mt-3 rounded-lg border bg-gray-50 p-3 text-sm"><summary class="font-medium">查看冻结资源与模拟参数</summary><div class="mt-3"><div>Profile #${esc(row.profile_id)} · v${esc(row.profile_version_id)}</div><div>模板 #${esc(row.template_id)} · v${esc(row.template_version_id)}</div><div>APL #${esc(row.apl_id)} · v${esc(row.apl_version_id)}</div><pre class="mt-2 overflow-auto text-xs">${esc(JSON.stringify(params, null, 2))}</pre></div></details>` : ''}<section class="mt-4"><h6 class="font-semibold">执行轮次</h6>${runList}</section><section class="mt-4"><h6 class="font-semibold">结果产物</h6>${artifactList}</section></section>${completeReport}`;
    }
    async function showTaskComparison(id) {
        window.openSimcWorkbenchDialog('task-comparison', null);
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;
        renderState(host, 'loading', '正在加载任务比较…');
        const detailRequest = beginDetailRequest(`comparison:${id}`);
        let data;
        try {
            data = await json(`/api/simc-regular-compare/?task_id=${id}&summary=1`, { signal: detailRequest.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            throw error;
        }
        if (!isCurrentDetailRequest(detailRequest)) return;
        const rows = Array.isArray(data.data?.runs) ? data.data.runs : [];
        const attributeReport = data.data?.attribute_report || null;
        const tableRows = rows.map(row => {
            const validDps = row.dps != null && Number.isFinite(Number(row.dps));
            const dps = validDps ? Math.round(Number(row.dps)).toLocaleString() : (row.status === 3 || row.is_valid === false ? '无效结果' : '无 DPS 数据');
            const deltaValue = row.delta ?? row.delta_dps;
            const delta = validDps && deltaValue != null && Number.isFinite(Number(deltaValue)) ? `${Number(deltaValue) >= 0 ? '+' : ''}${Math.round(Number(deltaValue)).toLocaleString()}` : '-';
            const percent = validDps && row.delta_percent != null ? `${Number(row.delta_percent) >= 0 ? '+' : ''}${row.delta_percent}%` : '-';
            return `<tr class="border-t"><td class="p-2">${esc(row.rank || '-')}</td><td class="p-2">${esc(row.label || row.name)}</td><td class="p-2 text-right">${esc(dps)}</td><td class="p-2 text-right">${esc(delta)}</td><td class="p-2 text-right">${esc(percent)}</td></tr>`;
        }).join('');
        host.innerHTML = `<div class="flex justify-between gap-3"><div><h4 class="font-bold">结果比较</h4><p class="text-xs text-gray-500">仅展示已解析的安全 JSON 摘要；不会把 HTML 报告地址当作 JSON 请求。</p></div><button data-wb-close-detail>关闭</button></div><div class="mt-3 overflow-x-auto"><table class="w-full min-w-[560px] text-sm"><thead><tr class="text-left text-gray-500"><th class="p-2">排名</th><th class="p-2">方案</th><th class="p-2 text-right">DPS</th><th class="p-2 text-right">差值</th><th class="p-2 text-right">差值%</th></tr></thead><tbody>${tableRows || `<tr><td colspan="5" class="p-5 text-center text-gray-500">无有效成员结果</td></tr>`}</tbody></table></div><section class="mt-4"><h5 class="font-semibold">attribute_report</h5>${renderAttributeReport(attributeReport)}</section>`;
    }
    async function resourceOptions(resource, selectedId) {
        const payload = await json(resourceUrl(resource));
        const originalId = idOf(selectedId);
        return (payload.data || []).filter(row => idOf(row.id) === originalId || (row.is_active !== false && row.is_selectable !== false)).map(row => `<option value="${idOf(row.id)}" ${idOf(row.id) === originalId ? 'selected' : ''}>${esc(row.name || row.title || `#${row.id}`)}</option>`).join('');
    }

    function renderTaskRerunForm(taskId) {
        const target = new URL('/dashboard/', window.location.origin);
        target.searchParams.set('section', 'simc-workflow');
        target.searchParams.set('simc_rerun_task', idOf(taskId));
        window.location.assign(target.toString());
    }


    function specLabel(row, fallback = '未标记') {
        return String(row?.spec_label || fallback);
    }
    function classLabel(row, fallback = '通用职业') {
        return String(row?.class_label || row?.class_name || fallback);
    }
    async function loadTemplates() {
        const host = document.getElementById('simc-wb-template-list');
        const request = beginResourceRequest('templates');
        renderState(host, 'loading', '正在加载模板…');
        let data;
        try { data = await json(resourceUrl('templates'), { signal: request.controller.signal }); }
        catch (error) {
            if (error.name === 'AbortError') return;
            if (isCurrentResourceRequest(request)) renderState(host, 'error', '模板加载失败', 'templates');
            return;
        }
        if (!isCurrentResourceRequest(request)) return;
        state.rows.templates = data.data || [];
        const summary = document.querySelector('[data-template-filter-summary]');
        if (summary) summary.textContent = `共 ${data.data.length} 个基础模板`;
        const rows = data.data;
        host.innerHTML = rows.length ? `<div class="simc-template-table-wrap"><table class="simc-template-table">
            <thead><tr><th>模板名称</th><th>类型</th><th class="simc-template-class-col">职业</th><th class="simc-template-spec-col">专精</th><th>来源</th><th>状态</th><th class="simc-template-actions-col">操作</th></tr></thead>
            <tbody>${rows.map(row => {
                const active = row.is_active !== false;
                const readOnly = row.read_only === true;
                const ownership = !readOnly ? '我的模板' : (row.source === 'simc_upstream' ? '上游同步' : '系统内置');
                const sourceClass = readOnly ? 'bg-slate-100 text-slate-600' : 'bg-blue-50 text-blue-700';
                const statusClass = active ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500';
                return `<tr>
                    <td data-label="模板名称"><div class="simc-template-name">${esc(row.name)}</div></td>
                    <td data-label="类型"><span class="simc-template-badge bg-indigo-50 text-indigo-700">${esc(row.type_label)}</span></td>
                    <td data-label="职业" class="simc-template-class-col"><span class="simc-template-scope-value">${esc(row.class_name || '通用职业')}</span></td>
                    <td data-label="专精" class="simc-template-spec-col"><span class="simc-template-scope-value">${esc(specLabel(row, '通用'))}</span></td>
                    <td data-label="来源"><span class="simc-template-badge ${sourceClass}">${esc(ownership)}</span></td>
                    <td data-label="状态"><span class="simc-template-badge ${statusClass}">${active ? '启用' : '已停用'}</span></td>
                    <td data-label="操作" class="simc-template-actions-col"><div class="simc-template-row-actions">${!readOnly ? `<button data-wb-action="template-edit" data-resource="templates" data-id="${idOf(row.id)}" class="simc-touch-action text-blue-700 hover:bg-blue-50"><i class="fas fa-pen mr-1"></i>编辑</button>` : ''}<button data-wb-action="template-detail" data-resource="templates" data-id="${idOf(row.id)}" class="simc-touch-action text-slate-700 hover:bg-slate-100"><i class="fas fa-code mr-1"></i>查看</button></div></td>
                </tr>`;
            }).join('')}</tbody>
        </table></div>` : empty('此类型暂无模板');

    }
    function renderTemplateForm(row = null) {
        window.openSimcWorkbenchDialog('template-form', null);
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;

        const content = row?.content || '';
        host.innerHTML = `<form data-template-form class="simc-editor-form space-y-4">
            <input type="hidden" name="id" value="${idOf(row?.id)}">
            <div class="rounded-2xl bg-gradient-to-br from-slate-900 to-indigo-950 p-4 text-white"><h4 class="text-lg font-bold">编辑基础模板</h4><p class="mt-1 text-xs leading-5 text-indigo-100">模板按引用和不可变版本参与新任务；修改不会回写历史任务。</p></div>
            <section class="simc-editor-section">
                <div class="simc-editor-section__heading"><div><h5 class="text-sm font-bold text-slate-900">系统基础模板</h5><p class="mt-1 text-xs text-slate-500">${esc(row?.name || '基础运行框架')} · 全局通用</p></div><span class="rounded-full bg-blue-50 px-2.5 py-1 text-xs font-medium text-blue-700">ContentTemplate</span></div>
            </section>
            <section class="simc-editor-section">
                <div class="simc-editor-section__heading"><div><h5 class="text-sm font-bold text-slate-900">模板内容</h5><p class="mt-1 text-xs text-slate-500">支持 Tab 缩进；按原始换行保存，不在浏览器端重排。</p></div><span class="rounded-full bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700">SimC</span></div>
                <textarea name="content" required spellcheck="false" autocomplete="off" autocapitalize="off" class="simc-code-editor" placeholder="# SimulationCraft template&#10;iterations=10000"></textarea>
                <div class="simc-code-editor-toolbar"><span data-code-editor-stats>${codeStats(content)}</span><span>Tab 缩进 · 等宽字体 · 不自动换行</span></div>
            </section>
            <div class="simc-editor-actions"><span class="mr-auto hidden text-xs text-gray-500 sm:block">保存后仅影响引用新版本的新任务。</span><button type="button" data-template-action="cancel" class="rounded-lg border bg-white px-4 py-2 text-sm text-slate-700">取消</button><button type="submit" class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"><i class="fas fa-save mr-1"></i>保存内容模板</button></div>
        </form>`;
        const editor = host.querySelector('textarea[name="content"]');
        if (editor) editor.value = content;
    }
    function closeTemplateForm() {
        closeDialog();
    }
    function closeTemplateDetail() {
        closeDialog();
    }
    async function saveTemplate(form) {
        const formData = new FormData(form);
        const id = idOf(formData.get('id'));
        const payload = {
            content: String(formData.get('content') || ''),
        };
        await json(resourceUrl('templates', id), {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
            body: JSON.stringify(payload),
        });
        closeTemplateForm();
        await loadTemplates();
        window.showMessage('模板已更新', 'success');
    }
    async function editTemplate(id) {
        const detailRequest = beginDetailRequest(`template-edit:${id}`);
        const data = await json(resourceUrl('templates', id), { signal: detailRequest.controller.signal });
        if (!isCurrentDetailRequest(detailRequest)) return;
        renderTemplateForm(data.data || {});
    }
    async function showTemplateDetail(id) {
        window.openSimcWorkbenchDialog('template-detail', null);
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;
        renderState(host, 'loading', '正在加载模板…');
        const detailRequest = beginDetailRequest(`template:${id}`);
        let data;
        try {
            data = await json(resourceUrl('templates', id), { signal: detailRequest.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            throw error;
        }
        if (!isCurrentDetailRequest(detailRequest)) return;
        const row = data.data || {};
        const active = row.is_active !== false;
        const sourceLabel = row.source === 'simc_upstream' ? 'SimC 上游' : (row.read_only ? '系统内置' : '用户维护');
        host.innerHTML = `<div class="space-y-4">
            <div class="rounded-2xl bg-gradient-to-br from-slate-900 to-indigo-950 p-4 text-white"><div class="flex flex-wrap items-start justify-between gap-3"><div><p class="text-xs font-bold uppercase tracking-wider text-indigo-200">ContentTemplate</p><h4 class="mt-1 text-lg font-bold">${esc(row.name)}</h4></div><span class="simc-template-badge ${active ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-200 text-slate-700'}">${active ? '启用' : '已停用'}</span></div></div>
            <dl class="simc-template-detail-meta text-sm"><div><dt class="text-xs font-medium text-slate-500">类型</dt><dd class="mt-1 font-semibold text-slate-900">${esc(row.type_label)}</dd></div><div><dt class="text-xs font-medium text-slate-500">来源</dt><dd class="mt-1 font-semibold text-slate-900">${esc(sourceLabel)}</dd></div><div><dt class="text-xs font-medium text-slate-500">专精</dt><dd class="mt-1 font-semibold text-slate-900">${esc(specLabel(row, '通用'))}</dd></div><div><dt class="text-xs font-medium text-slate-500">职业</dt><dd class="mt-1 font-semibold text-slate-900">${esc(row.class_name || '通用')}</dd></div></dl>
            <section class="simc-editor-section"><div class="simc-editor-section__heading"><div><h5 class="text-sm font-bold text-slate-900">模板内容</h5><p class="mt-1 text-xs text-slate-500">只读预览，保持原始换行与缩进。</p></div><span class="text-xs text-slate-500">${codeStats(row.content)}</span></div><pre class="template-code-preview">${esc(row.content)}</pre></section>
        </div>`;
    }
    function codeStats(value) {
        const text = String(value || '');
        return `${text ? text.split('\n').length : 0} 行 · ${text.length} 字符`;
    }
    function renderAplStorageForm(row = null) {
        destroyAplEditor();
        window.openSimcWorkbenchDialog('apl-form', null);
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;
        const specOptions = state.specOptions.length ? state.specOptions : [{ value: row?.spec || '', label: row?.spec || '请选择专精' }];
        const specHtml = specOptions.map(option => `<option value="${esc(option.value)}" ${option.value === row?.spec ? 'selected' : ''}>${esc(option.label)}</option>`).join('');
        const content = row?.apl_code || '';
        host.innerHTML = `<form data-apl-storage-form data-managed-apl="${row?.id ? '1' : '0'}" data-system-apl="${row?.is_system ? '1' : '0'}" class="simc-editor-form simc-apl-editor-form">
            <div class="simc-apl-editor-main space-y-4">
                <input type="hidden" name="id" value="${idOf(row?.id)}">
                <div class="rounded-2xl bg-gradient-to-br from-slate-900 to-indigo-950 p-4 text-white"><h4 class="text-lg font-bold">${row?.id ? '编辑 APL' : '新建 APL'}</h4><p class="mt-1 text-xs leading-5 text-indigo-100">维护名称、适用专精和完整 action priority list。历史 Task 继续绑定原资源版本。</p></div>
                <section class="simc-editor-section">
                    <div class="grid gap-4 p-4 sm:grid-cols-2">
                        <label class="simc-editor-label">名称<input name="title" required maxlength="200" value="${esc(row?.title)}" class="simc-editor-input" placeholder="例如：Fury 单目标"></label>
                        <label class="simc-editor-label">适用专精<select name="spec" required class="simc-editor-input">${specHtml}</select><span class="simc-editor-help">统一使用“职业_专精”标识，便于任务引用与筛选。</span></label>
                    </div>
                </section>
                <section class="simc-apl-import-picker" data-apl-import-picker>
                    <div class="simc-apl-import-picker__copy"><strong>加载其他 APL 内容</strong><span data-apl-import-summary>请选择专精后选择可用 APL；仅点击“加载”后才会替换编辑区正文。</span></div>
                    <div class="simc-apl-import-picker__controls"><select data-apl-import-select class="simc-editor-input" aria-label="选择要加载的 APL"><option value="">请选择 APL</option></select><button type="button" data-apl-import-load disabled>加载</button></div>
                </section>
                <div class="simc-editor-section__heading simc-apl-command-bar" data-apl-command-bar aria-label="APL 编辑操作">
                    <div><h5 class="text-sm font-bold text-slate-900">APL 内容</h5><p class="mt-1 text-xs text-slate-500">操作栏会跟随编辑区；中文正文保存时自动转换为权威 APL。</p></div>
                    <div class="simc-apl-editor-heading-actions"><div class="simc-apl-language-switch" role="group" aria-label="正文语言"><button type="button" data-apl-language="apl" aria-pressed="true">APL</button><button type="button" data-apl-language="cn" aria-pressed="false">中文</button></div><button type="button" data-apl-validate-now>立即结构检查</button><button type="button" data-apl-action="cancel">取消</button><button type="submit" data-apl-save class="simc-apl-command-save"><i class="fas fa-save mr-1"></i>保存 APL</button></div>
                </div>
                <section class="simc-editor-section">
                    <input type="hidden" name="apl_code" value="">
                    <div class="simc-apl-workspace">
                        <div class="simc-apl-editor-column"><div class="simc-apl-editor-shell"><div class="simc-apl-editor-mount" data-apl-editor-mount></div><div class="simc-apl-diagnostics" data-apl-editor-diagnostics aria-live="polite"></div></div></div>
                    </div>
                    <button type="button" class="simc-apl-assistant-toggle" data-apl-assistant-toggle>技能与 Buff 助手</button>
                    <div class="simc-code-editor-toolbar"><span data-code-editor-stats>${codeStats(content)}</span><span data-apl-editor-status>准备检查</span></div>
                </section>
            </div>
            <aside class="simc-apl-assistant" data-apl-assistant aria-label="技能与 Buff 助手"><div data-apl-assistant-host></div></aside>
        </form>`;
        setAplDialogLayout(true);
        const hiddenInput = host.querySelector('input[name="apl_code"]');
        const mount = host.querySelector('[data-apl-editor-mount]');
        const status = host.querySelector('[data-apl-editor-status]');
        const diagnosticsHost = host.querySelector('[data-apl-editor-diagnostics]');
        const assistantHost = host.querySelector('[data-apl-assistant-host]');
        const assistantPanel = host.querySelector('[data-apl-assistant]');
        const languageButtons = Array.from(host.querySelectorAll('[data-apl-language]'));
        const importSelect = host.querySelector('[data-apl-import-select]');
        const importButton = host.querySelector('[data-apl-import-load]');
        const importSummary = host.querySelector('[data-apl-import-summary]');
        const validateButton = host.querySelector('[data-apl-validate-now]');
        let importAplRows = [];
        const renderImportChoices = () => {
            if (!importSelect) return;
            const selectedId = idOf(importSelect.value);
            importSelect.innerHTML = '<option value="">请选择 APL</option>' + importAplRows.map(item => {
                const source = item.is_system ? (item.source === 'simc_upstream' ? 'SimC 上游' : '系统') : '个人';
                return `<option value="${idOf(item.id)}">${esc(item.name || item.title || 'APL')} · ${esc(source)}</option>`;
            }).join('');
            importSelect.value = importAplRows.some(item => idOf(item.id) === selectedId) ? String(selectedId) : '';
            if (importButton) importButton.disabled = !importSelect.value;
            if (importSummary) importSummary.textContent = importAplRows.length
                ? `当前专精共 ${importAplRows.length} 个可用 APL；选择不会修改正文。`
                : '当前专精没有可用 APL。';
        };
        const loadImportChoices = async () => {
            if (!importSelect) return;
            const spec = host.querySelector('select[name="spec"]')?.value || '';
            const {selectAplsForSpec} = await import(window.SIMC_APL_EDITOR_MODULE_URL);
            importAplRows = selectAplsForSpec(state.rows.apls || [], spec);
            renderImportChoices();
        };
        importSelect?.addEventListener('change', () => {
            if (importButton) importButton.disabled = !importSelect.value;
            const selected = importAplRows.find(item => idOf(item.id) === idOf(importSelect.value));
            if (importSummary) importSummary.textContent = selected
                ? `${selected.is_system ? (selected.source === 'simc_upstream' ? 'SimC 上游' : '系统') : '个人'} · ${selected.class_name || ''}${selected.class_name && selected.spec ? ' · ' : ''}${selected.spec || ''}；点击“加载”后替换正文。`
                : `当前专精共 ${importAplRows.length} 个可用 APL；选择不会修改正文。`;
        });
        importButton?.addEventListener('click', async () => {
            if (!importSelect?.value || !state.aplEditor) return;
            state.aplImportGeneration += 1;
            state.aplImportAbortController?.abort();
            const importGeneration = state.aplImportGeneration;
            const controller = new AbortController();
            state.aplImportAbortController = controller;
            const editor = state.aplEditor;
            const specSelect = host.querySelector('select[name="spec"]');
            const originalSpec = specSelect?.value || '';
            const selectedId = importSelect.value;
            const isCurrentImport = () => importGeneration === state.aplImportGeneration
                && state.aplImportAbortController === controller
                && state.aplEditor === editor
                && host.isConnected
                && document.getElementById('simc-dialog-body') === host
                && (specSelect?.value || '') === originalSpec
                && importSelect.value === selectedId;
            importSelect.disabled = true;
            importButton.disabled = true;
            try {
                const detail = (await json(resourceUrl('apls', selectedId), {signal: controller.signal})).data || {};
                if (!isCurrentImport()) return;
                editor.setValue(detail.content || '', 'apl');
                window.showMessage('已加载所选 APL 内容，可继续编辑', 'success');
            } catch (error) {
                if (error.name !== 'AbortError' && isCurrentImport()) notify(error);
            } finally {
                if (state.aplImportAbortController === controller) state.aplImportAbortController = null;
                if (importSelect.isConnected) importSelect.disabled = false;
                if (importButton.isConnected) importButton.disabled = !importSelect.value;
            }
        });
        host.querySelector('select[name="spec"]')?.addEventListener('change', loadImportChoices);
        loadImportChoices().catch(notify);
        const updateLanguageButtons = language => {
            languageButtons.forEach(button => button.setAttribute('aria-pressed', button.dataset.aplLanguage === language ? 'true' : 'false'));
            if (validateButton) validateButton.disabled = language !== 'apl';
        };
        host.querySelector('[data-apl-assistant-toggle]')?.addEventListener('click', () => assistantPanel?.classList.toggle('is-open'));
        languageButtons.forEach(button => button.addEventListener('click', async () => {
            if (!state.aplEditor || button.getAttribute('aria-pressed') === 'true') return;
            languageButtons.forEach(item => { item.disabled = true; });
            if (status) status.textContent = '正在转换正文…';
            try {
                await state.aplEditor.convertLanguage(button.dataset.aplLanguage);
                if (status) status.textContent = button.dataset.aplLanguage === 'cn' ? '中文编辑模式' : 'APL 编辑模式';
            } catch (error) {
                if (error.name !== 'AbortError') notify(error);
            } finally {
                languageButtons.forEach(item => { item.disabled = false; });
            }
        }));
        validateButton?.addEventListener('click', async () => {
            validateButton.disabled = true;
            try { await state.aplEditor?.validateNow(); }
            finally { validateButton.disabled = false; }
        });
        if (hiddenInput) hiddenInput.value = content;
        const editorGeneration = state.aplEditorGeneration;
        import(window.SIMC_APL_EDITOR_MODULE_URL).then(({createSimcAplEditor}) => {
            if (editorGeneration !== state.aplEditorGeneration || !mount?.isConnected || state.aplEditor) return;
            state.aplEditor = createSimcAplEditor({
                mount, status, diagnosticsHost, assistantHost, value: content,
                csrfToken: window.getCSRFToken(),
                getSpec: () => host.querySelector('select[name="spec"]')?.value || '',
                closeAssistant: () => assistantPanel?.classList.remove('is-open'),
                onLanguageChange: updateLanguageButtons,
                onChange: value => {
                    if (hiddenInput) hiddenInput.value = value;
                    const stats = host.querySelector('[data-code-editor-stats]');
                    if (stats) stats.textContent = codeStats(value);
                },
            });
        }).catch(notify);
    }
    function closeAplStorageForm() {
        closeDialog();
    }
    function renderUnifiedAplList() {
        const host = document.getElementById('simc-unified-apl-list');
        if (!host) return;
        const personalRows = (state.rows.apls || []).filter(row => !row.is_system).map(row => ({ ...row, title: row.name, apl_code: '', kind: 'personal', managedViaResource: true }));
        const defaultRows = (state.rows.apls || []).filter(row => row.is_system).map(row => ({ ...row, kind: 'default', managedViaResource: true }));
        const allRows = [...personalRows, ...defaultRows];
        // 来源和归属分开判断。系统维护的 user 循环也可供两服选择。
        const branch = row => row.use_ptr ? 'ptr' : row.is_system && row.source === 'simc_upstream' ? 'live' : 'shared';
        const sourceOf = row => row.is_system ? ({
            simc_upstream: '系统上游', simc_upstream_ptr: '系统上游',
            ptr_prepared: '系统预设', simc_builtin: '系统内置',
        }[row.source] || '系统维护') : '个人';
        const versionOf = row => ({ptr:'PTR',live:'正式服',shared:'共用'})[branch(row)];
        const shelf = row => {
            if (!row.is_active) return '停用';
            if (row.validation_status === 'draft') return '草稿';
            if (!row.can_use_for_task) return '模板与不可选项';
            if (['stale','invalid'].includes(row.validation_status)) return '待重新验证';
            if (row.source === 'simc_builtin') return '内置策略';
            return row.is_system ? '系统循环' : '个人循环';
        };
        const query = state.aplQuery.trim().toLowerCase();
        const filteredRows = allRows.filter(row => {
            if (state.aplBranch && ![state.aplBranch,'shared'].includes(branch(row))) return false;
            if (state.aplSpecFilter && row.spec !== state.aplSpecFilter) return false;
            if (/^#\d+$/.test(query)) return query === '#'+row.id;
            return !query || [row.name, row.class_name, row.class_label, row.spec, row.spec_label,
                sourceOf(row), versionOf(row), shelf(row)].join(' ').toLowerCase().includes(query);
        });
        const specFilter = document.getElementById('simc-apl-spec-filter');
        if (specFilter) {
            const options = Array.from(new Map(allRows
                .filter(row => row.spec)
                .map(row => [row.spec, `${classLabel(row)} · ${specLabel(row)}`])).entries())
                .sort((left, right) => left[1].localeCompare(right[1], 'zh-CN'));
            const current = state.aplSpecFilter;
            specFilter.innerHTML = '<option value="">全部专精</option>' + options
                .map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join('');
            specFilter.value = options.some(([value]) => value === current) ? current : '';
            if (specFilter.value !== current) state.aplSpecFilter = '';
        }
        const statusParts = [];
        if (state.aplLoadState.personal.loading || state.aplLoadState.default.loading) {
            statusParts.push('<div class="mb-3 rounded-lg border border-blue-100 bg-blue-50 px-3 py-2 text-sm text-blue-700">正在加载 APL 资源…</div>');
        }
        if (state.aplLoadState.personal.error) {
            statusParts.push(`<div class="mb-3 rounded-lg border border-red-100 bg-red-50 px-3 py-2 text-sm text-red-700">${esc(state.aplLoadState.personal.error)}</div>`);
        }
        if (state.aplLoadState.default.error) {
            statusParts.push(`<div class="mb-3 rounded-lg border border-amber-100 bg-amber-50 px-3 py-2 text-sm text-amber-700">${esc(state.aplLoadState.default.error)}</div>`);
        }
        const summary = document.querySelector('[data-apl-list-summary]');
        if (summary) summary.textContent = `共 ${allRows.length} 条 · 匹配 ${filteredRows.length} 条`;
        const renderRow = row => {
            const isPersonal = row.kind === 'personal';
            const active = row.is_active !== false;
            const name = row.title || row.name || `APL #${idOf(row.id)}`;
            const sourceLabel = sourceOf(row) + ' · ' + versionOf(row);
            const sourceClass = isPersonal ? 'bg-blue-50 text-blue-700' : 'bg-slate-100 text-slate-600';
            const statusClass = active ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500';
            const canUseForTask = row.can_use_for_task === true;
            const simulateAction = active && canUseForTask
                ? `<button data-apl-action="simulate" data-id="${idOf(row.id)}" data-spec="${esc(row.spec || '')}" class="simc-touch-action text-violet-700 hover:bg-violet-50">立即模拟</button>`
                : '';
            let actions;
            if (isPersonal) {
                actions = `${simulateAction}<button data-apl-action="detail" data-id="${idOf(row.id)}" class="simc-touch-action text-slate-700 hover:bg-slate-100">查看</button><button data-apl-action="copy" data-id="${idOf(row.id)}" class="simc-touch-action text-blue-700 hover:bg-blue-50">复制</button>${row.read_only ? '<span class="px-2 text-xs text-slate-400">只读</span>' : `<button data-apl-action="edit" data-id="${idOf(row.id)}" class="simc-touch-action text-blue-700 hover:bg-blue-50">编辑</button><button data-apl-action="delete" data-id="${idOf(row.id)}" class="simc-touch-action text-red-700 hover:bg-red-50">删除</button>`}`;
            } else {
                const writableActions = `<button data-apl-action="edit" data-id="${idOf(row.id)}" class="simc-touch-action text-blue-700 hover:bg-blue-50">编辑</button><button data-apl-action="delete" data-id="${idOf(row.id)}" class="simc-touch-action text-red-700 hover:bg-red-50">删除</button>`;
                const copyAction = row.can_copy === true ? `<button data-default-apl-action="copy" data-id="${idOf(row.id)}" class="simc-touch-action text-blue-700 hover:bg-blue-50">复制</button>` : '';
                actions = `${simulateAction}<button data-default-apl-action="view" data-id="${idOf(row.id)}" class="simc-touch-action text-slate-700 hover:bg-slate-100">查看</button>${copyAction}${row.read_only ? '' : writableActions}`;
            }
            const status = !active ? '已停用' : ({
                draft:'草稿', stale:'待复核', invalid:'未通过',
            }[row.validation_status] || (!canUseForTask ? '不可选' : row.validation_stale_reason ? '待复核' : '启用'));
            return `<tr>
                <td data-label="APL 名称"><div class="simc-apl-name">${esc(name)}</div><small>#${idOf(row.id)}</small></td>
                <td data-label="职业" class="simc-apl-class-col"><span class="simc-apl-scope-value">${esc(classLabel(row))}</span></td>
                <td data-label="专精" class="simc-apl-spec-col"><span class="simc-apl-scope-value">${esc(specLabel(row))}</span></td>
                <td data-label="来源"><span class="simc-template-badge ${sourceClass}">${esc(sourceLabel)}</span></td>
                <td data-label="状态"><span class="simc-template-badge ${statusClass}">${status}</span></td>
                <td data-label="操作" class="simc-apl-actions-col"><div class="simc-apl-row-actions">${actions}</div></td>
            </tr>`;
        };
        const table = rows => `<div class="simc-apl-table-wrap"><table class="simc-apl-table"><thead><tr><th>APL 名称</th><th class="simc-apl-class-col">职业</th><th class="simc-apl-spec-col">专精</th><th>来源</th><th>状态</th><th class="simc-apl-actions-col">操作</th></tr></thead><tbody>${rows.map(renderRow).join('')}</tbody></table></div>`;
        const groups = ['个人循环','系统循环','草稿','内置策略','模板与不可选项','待重新验证','停用'];
        const sections = [];
        for (const name of groups) {
            const rows = filteredRows.filter(row => shelf(row) === name);
            if (!rows.length) continue;
            const primary = name.endsWith('循环');
            const open = query || (primary && (!sections.length || state.aplSpecFilter));
            const shown = primary && !query && !state.aplSpecFilter ? rows.slice(0,8) : rows;
            const more = rows.length > shown.length
                ? `<details class="apl-shelf"><summary>显示其余 ${rows.length-shown.length} 条${name}</summary>${table(rows.slice(shown.length))}</details>` : '';
            sections.push(`<details class="apl-shelf" ${open ? 'open' : ''}><summary>${name}<span>${rows.length} 条</span></summary>${table(shown)}${more}</details>`);
        }
        host.innerHTML = statusParts.join('') + (sections.join('') || empty(allRows.length ? '无匹配结果，请清除筛选' : '暂无数据'));
    }
    function filterAplList(query='') {
        state.aplQuery = document.getElementById('simc-apl-search').value = query;
        state.aplSpecFilter = document.getElementById('simc-apl-spec-filter').value = '';
        state.aplBranch = document.getElementById('simc-apl-branch').value = '';
        renderUnifiedAplList();
    }
    function renderMyAplList() {
        renderUnifiedAplList();
    }
    function renderDefaultAplList() {
        renderUnifiedAplList();
    }
    async function loadApl(resource, hostId) {
        const host = document.getElementById(hostId);
        const request = beginResourceRequest('apl');
        const unifiedApl = resource === 'apl-storage';
        if (unifiedApl) {
            state.aplLoadState.personal = { loading: true, error: '' };
            renderUnifiedAplList();
        } else {
            renderState(host, 'loading', '正在加载规则数据…');
        }
        let data;
        try { data = await json(resourceUrl(resource) + (unifiedApl ? '?summary=1' : ''), { signal: request.controller.signal }); }
        catch (error) {
            if (error.name === 'AbortError') return;
            if (isCurrentResourceRequest(request)) {
                if (unifiedApl) {
                    state.aplLoadState.personal = { loading: false, error: '个人 APL 加载失败，已保留其他可用资源。' };
                    renderUnifiedAplList();
                } else {
                    renderState(host, 'error', '规则数据加载失败', resource);
                }
            }
            return;
        }
        if (!isCurrentResourceRequest(request)) return;
        state.rows[resource] = data.data || [];
        if (unifiedApl) state.aplLoadState.personal = { loading: false, error: '' };
        const canWrite = resource === 'apl-storage' || resource === 'apls' || data.can_write === true;
        document.querySelector(`[data-inline-create="${resource}"]`)?.classList.toggle('hidden', !canWrite);
        renderUnifiedAplList();
    }
    async function loadDefaultAplLibrary() {
        const host = document.getElementById('simc-unified-apl-list');
        const request = beginResourceRequest('default-apl');
        if (!host) return;
        state.aplLoadState.default = { loading: true, error: '' };
        renderUnifiedAplList();
        let data;
        try {
            data = await json(resourceUrl('apls'), { signal: request.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            if (isCurrentResourceRequest(request)) {
                state.aplLoadState.default = { loading: false, error: '系统默认 APL 加载失败，已保留其他可用资源。' };
                renderUnifiedAplList();
            }
            return;
        }
        if (!isCurrentResourceRequest(request)) return;
        state.rows['default-apl'] = (data.data || []).filter(row => row.is_system && row.is_active && row.is_selectable);
        state.aplLoadState.default = { loading: false, error: '' };
        renderUnifiedAplList();
    }
    async function openNewAplStorageForm() {
        const pending = [];
        if (!state.specOptions.length) pending.push(loadSpecOptions());
        if (!Array.isArray(state.rows.apls)) {
            pending.push(loadApl('apls', 'simc-unified-apl-list'));
        }
        await Promise.all(pending);
        renderAplStorageForm();
    }
    async function fetchAplStorageDetail(id) {
        return fetchManagedAplDetail(id);
    }
    async function showMyAplDetail(id) {
        return showManagedAplDetail(id);
    }
    async function showDefaultAplDetail(id) {
        return showManagedAplDetail(id);
    }
    async function copyDefaultAplToMy(templateId, button) {
        if (state.defaultAplCopyInFlight.has(templateId)) return;
        state.defaultAplCopyInFlight.add(templateId);
        if (button) button.disabled = true;
        try {
            const saved = await json(resourceUrl('apls'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: JSON.stringify({ copy_template_id: templateId }),
            });
            await loadApl('apls', 'simc-unified-apl-list');
            if (saved.data?.id) filterAplList('#'+saved.data.id);
            window.showMessage('已复制到我的APL', 'success');
        } finally {
            state.defaultAplCopyInFlight.delete(templateId);
            if (button) button.disabled = false;
        }
    }
    async function copyAplToMy(sourceId, button) {
        if (state.defaultAplCopyInFlight.has(sourceId)) return;
        state.defaultAplCopyInFlight.add(sourceId);
        if (button) button.disabled = true;
        try {
            const saved = await json(resourceUrl('apls'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: JSON.stringify({ copy_source_id: sourceId }),
            });
            await loadApl('apls', 'simc-unified-apl-list');
            if (saved.data?.id) filterAplList('#'+saved.data.id);
            window.showMessage('APL 已复制', 'success');
        } finally {
            state.defaultAplCopyInFlight.delete(sourceId);
            if (button) button.disabled = false;
        }
    }
    async function saveAplStorage(form) {
        const {runSingleSubmission} = await import(window.SIMC_APL_EDITOR_MODULE_URL);
        await runSingleSubmission(form, async () => {
            const aplCodeInput = form.querySelector('input[name="apl_code"]');
            const editor = state.aplEditor;
            const saveSnapshot = editor ? await editor.getSaveSnapshot() : null;
            if (aplCodeInput && saveSnapshot) aplCodeInput.value = saveSnapshot.content;
            const formData = new FormData(form);
            const id = idOf(formData.get('id'));
            const payload = {
                title: String(formData.get('title') || '').trim(),
                spec: String(formData.get('spec') || '').trim(),
                apl_code: String(formData.get('apl_code') || ''),
            };
            if (id) payload.id = id;
            const validation = await json(`${apiRoot}apl-validation/`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: JSON.stringify({
                    content: payload.apl_code, spec: payload.spec,
                    mode: 'structural', document_version: saveSnapshot?.version ?? 0,
                }),
            });
            if (validation.data?.diagnostics?.some(item => item.severity === 'error')) {
                throw new Error('APL 结构检查未通过，请修复错误后再保存');
            }
            if (saveSnapshot && (state.aplEditor !== editor || !editor.isCurrentSaveSnapshot(saveSnapshot))) {
                throw new Error('保存检查期间正文已变化，请确认最新内容后重试');
            }
            const saved = await json(resourceUrl('apls', id), {
                method: id ? 'PUT' : 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: JSON.stringify({ name: payload.title, spec: payload.spec, content: payload.apl_code }),
            });
            closeAplStorageForm();
            await loadApl('apls', 'simc-unified-apl-list');
            const savedId = id || saved.data?.id;
            if (savedId) filterAplList('#'+savedId);
            window.showMessage(id ? 'APL 已更新' : 'APL 已新增', 'success');
        });
    }
    async function useAplForSimulation(id) {
        const row = await fetchAplStorageDetail(id);
        document.querySelector('.simc-l1-tab[data-simc-l1-tab="workflow"]')?.click();
        const aplSelect = document.getElementById('simc-sim-apl-list');
        if (!aplSelect || !Array.from(aplSelect.options).some(option => idOf(option.value) === idOf(id))) {
            throw new Error('当前 Profile 专精下没有该 APL 引用');
        }
        aplSelect.value = String(id);
        window.showMessage(`已选择“${row.title}”作为 APL 引用`, 'success');
    }
    window.loadSimcWorkbenchApl = () => loadApl('apls', 'simc-unified-apl-list').catch(notify);
    async function loadBackend() {
        const host = document.getElementById('simc-wb-backend-status');
        const actions = document.getElementById('simc-wb-backend-actions');
        const request = beginResourceRequest('backend');
        let data;
        try { data = await json('/api/simc-backend-binary/', { signal: request.controller.signal }); }
        catch (error) {
            if (error.name === 'AbortError') return;
            return;
        }
        if (!isCurrentResourceRequest(request)) return;
        const info = data.data || {};
        const availableLabel = info.available ? '可用' : '不可用';
        const updateLabel = info.need_update ? '有更新' : '已同步';
        const progress = Number.isFinite(Number(info.update_progress)) ? Math.max(0, Math.min(100, Number(info.update_progress))) : 0;
        const policy = info.maintenance_policy || {};
        const maintenanceText = `${policy.enabled === false ? '已停用' : '每日'} ${policy.daily_time || '03:00'} · ${policy.window_minutes || 60} 分钟 · ${policy.timezone || 'Asia/Shanghai'}`;
        host.innerHTML = `<dl class="grid gap-3 md:grid-cols-3">
            <div class="rounded bg-slate-50 p-3">平台<br><b>${esc(info.platform)}</b></div>
            <div class="rounded bg-slate-50 p-3">魔兽世界版本<br><b>${esc(info.game_version || '-')}</b></div>
            <div class="rounded bg-slate-50 p-3">本地源码版本<br><b>${esc(info.current_version || '-')}</b></div>
            <div class="rounded bg-slate-50 p-3">上游源码版本<br><b>${esc(info.latest_version || '-')}</b></div>
            <div class="rounded bg-slate-50 p-3">本地二进制<br><b>${esc(info.binary_name || '-')} · ${esc(availableLabel)}</b></div>
            <div class="rounded bg-slate-50 p-3">源码状态<br><b>${esc(updateLabel)}</b></div>
            <div class="rounded bg-slate-50 p-3">执行状态<br><b>${esc(info.update_status || '未初始化')}</b></div>
            <div class="rounded bg-violet-50 p-3">每日维护窗口<br><b>${esc(maintenanceText)}</b></div>
        </dl>
        <div class="mt-3 h-2 overflow-hidden rounded bg-slate-200"><div class="h-full bg-blue-600" style="width:${progress}%"></div></div>
        <div class="mt-2 text-xs text-gray-500">进度 ${progress}%${info.is_updating ? ' · 正在执行' : ''}${info.has_error ? ' · 最近一次操作失败，请检查服务端日志' : ''}</div>`;
        if (info.can_write !== true) {
            actions.innerHTML = '<span class="text-sm text-gray-500">只读权限</span>';
            return;
        }
        const disabled = info.is_updating ? 'disabled aria-disabled="true"' : '';
        actions.innerHTML = `<div class="flex flex-wrap items-center gap-3"><label class="flex items-center gap-2 text-sm"><input type="checkbox" data-local-worker-enabled ${info.local_worker_enabled !== false ? 'checked' : ''}>本地 Worker 接收任务</label><label class="flex items-center gap-2 text-sm"><input type="checkbox" data-backend-auto-update ${info.auto_update ? 'checked' : ''} ${disabled}>自动更新</label>
            <label class="flex items-center gap-2 text-sm"><input type="checkbox" data-backend-maintenance-enabled ${policy.enabled === false ? '' : 'checked'} ${disabled}>每日维护</label>
            <label class="text-sm">开始 <input type="time" data-backend-maintenance-time value="${esc(policy.daily_time || '03:00')}" ${disabled} class="rounded border px-2 py-1"></label>
            <label class="text-sm">窗口 <input type="number" min="1" max="180" data-backend-maintenance-window value="${esc(policy.window_minutes || 60)}" ${disabled} class="w-20 rounded border px-2 py-1"> 分钟</label>
            <button data-backend-action="save-maintenance-schedule" ${disabled} class="rounded border border-violet-300 bg-violet-50 px-4 py-2 text-violet-800 disabled:opacity-50">保存维护窗口</button>
            <button data-backend-action="check" ${disabled} class="rounded border bg-white px-4 py-2 text-slate-700 disabled:opacity-50">检查版本</button>
            <button data-backend-action="update" ${disabled} class="rounded bg-blue-600 px-4 py-2 text-white disabled:opacity-50">立即更新并编译（本机）</button>
            <button data-backend-action="dispatch-agent-maintenance" data-backend-id="${idOf(info.id)}" ${disabled} class="rounded bg-amber-600 px-4 py-2 text-white disabled:opacity-50">下发 Agent 更新任务</button></div>`;
    }
    async function loadAgents() {
        const host = document.getElementById('simc-agent-list');
        if (!host) return;
        const request = beginResourceRequest('agents');
        renderState(host, 'loading', '正在加载 Agent 节点…');
        let payload;
        try {
            payload = await json(resourceUrl('agents'), { signal: request.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            if (isCurrentResourceRequest(request)) renderState(host, 'error', 'Agent 节点加载失败', 'agents');
            return;
        }
        if (!isCurrentResourceRequest(request)) return;
        const rows = Array.isArray(payload.data) ? payload.data : [];
        if (!rows.length) {
            host.innerHTML = empty('暂无已注册 Agent');
            return;
        }
        const timeText = value => {
            if (!value) return '—';
            const date = new Date(value);
            return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' }).format(date);
        };
        const statusMeta = {
            online: ['空闲', 'bg-emerald-50 text-emerald-700'],
            busy: ['运行中', 'bg-blue-50 text-blue-700'],
            degraded: ['异常', 'bg-amber-50 text-amber-700'],
            unregistered: ['未注册', 'bg-slate-100 text-slate-600'],
        };
        host.innerHTML = `<div class="overflow-x-auto"><table class="simc-responsive-table w-full min-w-[1080px] text-sm">
            <thead><tr class="border-b text-left text-slate-500"><th class="p-2">Agent</th><th class="p-2">Backend</th><th class="p-2">接收任务</th><th class="p-2">接收范围</th><th class="p-2">连接</th><th class="p-2">运行状态</th><th class="p-2">SimC</th><th class="p-2">当前任务</th><th class="p-2">最后心跳</th></tr></thead>
            <tbody>${rows.map(row => {
                const status = statusMeta[row.status] || [row.status || '未知', 'bg-slate-100 text-slate-600'];
                const leases = Array.isArray(row.leases) ? row.leases : (row.lease ? [row.lease] : []);
                const leaseText = leases.length
                    ? leases.map(lease => `<div>Task #${idOf(lease.task_id)} · Run #${idOf(lease.run_id)}<span class="ml-1 text-xs text-slate-500">租约至 ${esc(timeText(lease.expires_at))}</span></div>`).join('')
                    : '—';
                return `<tr class="border-b last:border-0"><td data-label="Agent" class="p-2"><div class="font-medium text-slate-900">${esc(row.name || `Agent #${idOf(row.id)}`)}</div><div class="text-xs text-slate-500">${esc(row.platform || '—')} · Agent ${esc(row.agent_version || '—')}</div></td><td data-label="Backend" class="p-2"><div class="font-medium">${esc(row.backend?.name || row.backend?.identifier || '—')}</div><div class="text-xs text-slate-500">${esc(row.backend?.identifier || '')}</div></td><td data-label="接收任务" class="p-2"><label class="inline-flex items-center gap-2"><input type="checkbox" data-agent-accepting-toggle data-agent-id="${idOf(row.id)}" ${row.is_active ? 'checked' : ''}><span>${row.is_active ? '开启' : '关闭'}</span></label></td><td data-label="接收范围" class="p-2"><select data-agent-task-scope data-agent-id="${idOf(row.id)}" class="rounded border px-2 py-1 text-sm" ${row.is_active ? '' : 'disabled'}><option value="all" ${row.task_scope === 'all' || !row.task_scope ? 'selected' : ''}>全部</option><option value="regular_only" ${row.task_scope === 'regular_only' ? 'selected' : ''}>仅普通模拟</option><option value="benchmark_only" ${row.task_scope === 'benchmark_only' ? 'selected' : ''}>仅 Benchmark</option></select></td><td data-label="连接" class="p-2"><span class="rounded-full px-2 py-1 text-xs font-medium ${row.online ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-700'}">${row.online ? '在线' : '离线'}</span></td><td data-label="运行状态" class="p-2"><span class="rounded-full px-2 py-1 text-xs font-medium ${status[1]}">${esc(status[0])}</span></td><td data-label="SimC" class="p-2"><div>${esc(row.current_version || '—')}</div><div class="text-xs ${row.binary_available ? 'text-emerald-700' : 'text-red-700'}">${row.binary_available ? '二进制可用' : '二进制不可用'}</div></td><td data-label="当前任务" class="p-2">${leaseText}</td><td data-label="最后心跳" class="p-2">${esc(timeText(row.last_seen_at))}</td></tr>`;
            }).join('')}</tbody>
        </table></div>`;
    }
    async function loadAgentEnrollmentCodes() {
        const host = document.getElementById('simc-agent-enrollment-list');
        const form = document.getElementById('simc-agent-enrollment-form');
        if (!host || !form) return;
        const request = beginResourceRequest('agent-enrollment-codes');
        renderState(host, 'loading', '正在加载 Agent 注册码…');
        let payload;
        try {
            payload = await json(resourceUrl('agent-enrollment-codes'), { signal: request.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            if (isCurrentResourceRequest(request)) renderState(host, 'error', 'Agent 注册码加载失败', 'agent-enrollment-codes');
            return;
        }
        if (!isCurrentResourceRequest(request)) return;

        const select = form.elements.backend_identifier;
        const previousBackend = select?.value || '';
        const backends = Array.isArray(payload.backends) ? payload.backends : [];
        if (select) {
            select.innerHTML = backends.map(backend => `<option value="${esc(backend.identifier)}">${esc(backend.name || backend.identifier)} (${esc(backend.identifier)})</option>`).join('');
            if (backends.some(backend => backend.identifier === previousBackend)) select.value = previousBackend;
            select.disabled = backends.length === 0;
            const submit = form.querySelector('button[type="submit"]');
            if (submit) submit.disabled = backends.length === 0;
        }

        const rows = Array.isArray(payload.data) ? payload.data : [];
        if (!rows.length) {
            host.innerHTML = empty('暂无 Agent 注册码');
            return;
        }
        const statusMeta = {
            active: ['可使用', 'bg-emerald-50 text-emerald-700'],
            consumed: ['已使用', 'bg-blue-50 text-blue-700'],
            expired: ['已过期', 'bg-slate-100 text-slate-600'],
            revoked: ['已撤销', 'bg-red-50 text-red-700'],
        };
        const timeText = value => {
            if (!value) return '—';
            const date = new Date(value);
            return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' }).format(date);
        };
        host.innerHTML = `<div class="overflow-x-auto"><table class="simc-responsive-table w-full min-w-[920px] text-sm">
            <thead><tr class="border-b text-left text-slate-500"><th class="p-2">Backend</th><th class="p-2">状态</th><th class="p-2">创建时间</th><th class="p-2">过期时间</th><th class="p-2">使用时间</th><th class="p-2">使用 Agent</th><th class="p-2 text-right">操作</th></tr></thead>
            <tbody>${rows.map(row => {
                const status = statusMeta[row.status] || [row.status || '未知', 'bg-slate-100 text-slate-600'];
                const agentId = idOf(row.consumed_by_agent_id);
                return `<tr class="border-b last:border-0"><td data-label="Backend" class="p-2"><div class="font-medium text-slate-900">${esc(row.backend?.name || row.backend?.identifier || '—')}</div><div class="text-xs text-slate-500">${esc(row.backend?.identifier || '')}</div></td><td data-label="状态" class="p-2"><span class="rounded-full px-2 py-1 text-xs font-medium ${status[1]}">${esc(status[0])}</span></td><td data-label="创建时间" class="p-2">${esc(timeText(row.created_at))}</td><td data-label="过期时间" class="p-2">${esc(timeText(row.expires_at))}</td><td data-label="使用时间" class="p-2">${esc(timeText(row.consumed_at))}</td><td data-label="使用 Agent" class="p-2">${agentId ? `Agent #${agentId}` : '—'}</td><td data-label="操作" class="p-2 text-right">${row.status === 'active' ? `<button type="button" data-agent-enrollment-action="revoke" data-id="${idOf(row.id)}" class="simc-touch-action rounded-lg border border-red-200 px-3 py-2 text-red-700">撤销</button>` : '—'}</td></tr>`;
            }).join('')}</tbody>
        </table></div>`;
    }
    async function createAgentEnrollmentCode(form) {
        const submit = form.querySelector('button[type="submit"]');
        const backendIdentifier = String(form.elements.backend_identifier?.value || '');
        const expiresInSeconds = Number.parseInt(String(form.elements.expires_in_seconds?.value || ''), 10);
        if (!backendIdentifier) throw new Error('请选择 Backend');
        if (!Number.isSafeInteger(expiresInSeconds) || expiresInSeconds < 300 || expiresInSeconds > 86400) throw new Error('有效期必须为 300 至 86400 秒');
        if (submit) submit.disabled = true;
        try {
            const payload = await json(resourceUrl('agent-enrollment-codes'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
                body: JSON.stringify({ backend_identifier: backendIdentifier, expires_in_seconds: expiresInSeconds }),
            });
            const code = String(payload.data?.enrollment_code || '');
            if (!code) throw new Error('服务端未返回注册码明文');
            const reveal = document.getElementById('simc-agent-enrollment-reveal');
            if (reveal) reveal.innerHTML = `<div class="rounded-xl border border-amber-300 bg-amber-50 p-4"><div class="font-bold text-amber-900"><i class="fas fa-exclamation-triangle mr-1" aria-hidden="true"></i>请立即保存：此注册码明文仅显示一次</div><p class="mt-1 text-sm text-amber-800">离开或刷新页面后无法再次查看，只能撤销并重新生成。</p><div class="mt-3 flex flex-col gap-2 sm:flex-row"><input data-agent-enrollment-code readonly aria-label="新生成的 Agent 注册码" value="${esc(code)}" class="min-w-0 flex-1 rounded-lg border bg-white px-3 py-2 font-mono text-sm"><button type="button" data-agent-enrollment-action="copy" class="simc-touch-action rounded-lg bg-amber-700 px-4 py-2 text-white">复制注册码</button></div></div>`;
            window.showMessage('一次性 Agent 注册码已生成', 'success');
            await loadAgentEnrollmentCodes();
        } finally {
            if (submit) submit.disabled = form.elements.backend_identifier?.disabled === true;
        }
    }
    async function revokeAgentEnrollmentCode(id) {
        if (!idOf(id)) throw new Error('注册码无效');
        await json(`${resourceUrl('agent-enrollment-codes', idOf(id))}revoke/`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
            body: JSON.stringify({}),
        });
        window.showMessage('Agent 注册码已撤销', 'success');
        await loadAgentEnrollmentCodes();
    }
    async function runBackendAction(payload) {
        const result = await json('/api/simc-backend-binary/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
            body: JSON.stringify(payload),
        });
        window.showMessage(result.message || '后端操作已提交', 'success');
        await loadBackend();
        return result;
    }
    async function setAgentAcceptingTasks(agentId, enabled) {
        await json(`${resourceUrl('agents', idOf(agentId))}active/`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
            body: JSON.stringify({ is_active: enabled }),
        });
        window.showMessage(`Agent 接收任务已${enabled ? '开启' : '关闭'}`, 'success');
        await loadAgents();
    }
    async function setAgentTaskScope(agentId, taskScope) {
        await json(`${resourceUrl('agents', idOf(agentId))}task-scope/`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
            body: JSON.stringify({ task_scope: taskScope }),
        });
        window.showMessage('Agent 接收范围已更新', 'success');
        await loadAgents();
    }
    async function lifecycle(resource, id, action) {
        await json(resourceUrl(resource, id), { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() }, body: JSON.stringify({ action }) });
        if (resource === 'tasks') await loadTasks(state.taskPage);
        else if (resource === 'apl-storage') await loadApl(resource, 'simc-unified-apl-list');
        else if (resource === 'templates') await loadTemplates();
    }
    async function updatePendingTaskStatus(id, currentStatus) {
        const row = (state.rows.history || []).find(item => idOf(item.id) === id);
        if (!row) throw new Error('任务不存在或列表已刷新');
        const label = currentStatus === 5 ? '取消' : '标记为失败';
        if (!window.confirm(`确认${label}任务 #${id}？`)) return;
        await json('/api/simc-task/', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.getCSRFToken() },
            body: JSON.stringify({ id, name: row.name || `任务 #${id}`, current_status: currentStatus }),
        });
        await loadTasks(state.taskPage);
    }
    async function fetchManagedAplDetail(id, options = {}) {
        const row = (await json(resourceUrl('apls', id), options)).data || {};
        return { ...row, title: row.name, apl_code: row.content };
    }
    function aplDetailTranslationKey(row) {
        return `${idOf(row.id)}:${String(row.spec || '')}:${String(row.content || '')}`;
    }
    function renderManagedAplDetail(row, language = 'apl', status = '') {
        const host = document.getElementById('simc-dialog-body');
        if (!host) return;
        state.aplDetailRow = row;
        state.aplDetailLanguage = language;
        const translated = state.aplDetailTranslationCache.get(aplDetailTranslationKey(row));
        const content = language === 'cn' && translated != null ? translated : row.content;
        const buttonClass = active => active
            ? 'bg-blue-600 text-white'
            : 'bg-white text-slate-600 hover:bg-slate-50';
        host.innerHTML = `<div class="flex flex-wrap justify-between gap-2 mb-3"><h4 class="font-bold">APL 详情</h4><button class="simc-touch-action" data-apl-action="cancel">关闭</button></div><dl class="grid gap-2 text-sm"><div>名称：${esc(row.name)}</div><div>专精：${esc(specLabel(row))}</div><div>来源：${esc(row.is_system ? '系统默认' : '个人')}</div></dl><div class="mt-3"><div class="flex flex-wrap items-center justify-between gap-2"><label class="text-sm font-medium text-gray-700">APL 内容</label><div class="inline-flex overflow-hidden rounded-lg border border-slate-300" role="group" aria-label="APL 内容语言"><button type="button" data-apl-detail-action="language" data-apl-detail-language="apl" class="px-3 py-1.5 text-sm ${buttonClass(language === 'apl')}">APL</button><button type="button" data-apl-detail-action="language" data-apl-detail-language="cn" class="border-l border-slate-300 px-3 py-1.5 text-sm ${buttonClass(language === 'cn')}">中文</button></div></div><div class="mt-1 min-h-5 text-xs text-slate-500" data-apl-detail-status aria-live="polite">${esc(status)}</div><pre class="mt-1 rounded border bg-slate-50 p-3 text-xs overflow-auto max-h-96"><code data-apl-detail-content>${esc(content)}</code></pre></div>`;
    }
    async function setManagedAplDetailLanguage(language) {
        const row = state.aplDetailRow;
        if (!row || !['apl', 'cn'].includes(language)) return;
        if (language === 'apl') {
            state.aplDetailTranslationSerial += 1;
            renderManagedAplDetail(row, 'apl');
            return;
        }
        const cacheKey = aplDetailTranslationKey(row);
        if (state.aplDetailTranslationCache.has(cacheKey)) {
            renderManagedAplDetail(row, 'cn');
            return;
        }
        const requestSerial = ++state.aplDetailTranslationSerial;
        renderManagedAplDetail(row, 'apl', '正在翻译…');
        try {
            const translated = await window.convertText(row.content, 'apl_to_cn', row.spec);
            if (requestSerial !== state.aplDetailTranslationSerial || state.aplDetailRow !== row) return;
            state.aplDetailTranslationCache.set(cacheKey, translated);
            renderManagedAplDetail(row, 'cn');
        } catch (error) {
            if (requestSerial !== state.aplDetailTranslationSerial || state.aplDetailRow !== row) return;
            renderManagedAplDetail(row, 'apl', '翻译失败，请重试');
            throw error;
        }
    }
    async function showManagedAplDetail(id) {
        const host = openDialog('apl-detail');
        if (!host) return;
        const request = beginDetailRequest(`managed-apl-detail:${id}`);
        renderState(host, 'loading', '正在加载 APL 详情…');
        let row;
        try {
            row = await fetchManagedAplDetail(id, { signal: request.controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') return;
            throw error;
        }
        if (!isCurrentDetailRequest(request)) return;
        state.aplDetailTranslationSerial += 1;
        renderManagedAplDetail(row);
    }
    async function editManagedApl(id) {
        const host = openDialog('apl-form');
        if (!host) return;
        const request = beginDetailRequest(`managed-apl-edit:${id}`);
        renderState(host, 'loading', '正在加载 APL 编辑器…');
        const detailPromise = fetchManagedAplDetail(id, { signal: request.controller.signal });
        const specsPromise = state.specOptions.length ? Promise.resolve() : loadSpecOptions();
        const aplsPromise = Array.isArray(state.rows.apls) ? Promise.resolve() : loadApl('apls', 'simc-unified-apl-list');
        let row;
        try {
            [row] = await Promise.all([detailPromise, specsPromise, aplsPromise]);
        } catch (error) {
            if (error.name === 'AbortError') return;
            throw error;
        }
        if (!isCurrentDetailRequest(request) || document.getElementById('simc-dialog-body') !== host) return;
        renderAplStorageForm(row);
    }
    function confirmDeleteApl(id) {
        const host = openDialog('apl-delete');
        if (!host) return;
        host.innerHTML = `<div class="rounded-xl border border-red-200 bg-red-50 p-4"><h4 class="font-bold text-red-800">确认删除 APL？</h4><p class="mt-2 text-sm text-red-700">删除后无法恢复。</p><div class="mt-4 flex gap-2"><button data-apl-action="confirm-delete" data-id="${idOf(id)}" class="rounded-lg bg-red-600 px-4 py-2 text-white">确认删除</button><button data-apl-action="cancel" class="rounded-lg border bg-white px-4 py-2">取消</button></div></div>`;
    }
    async function deleteApl(id) {
        await json(resourceUrl('apls', id), { method: 'DELETE', headers: { 'X-CSRFToken': window.getCSRFToken() } });
        await loadApl('apls', 'simc-unified-apl-list');
        await loadDefaultAplLibrary();
        window.showMessage('APL 已删除', 'success');
    }
    async function loadSpecOptions() {
        if (typeof window.loadSimcSpecOptions !== 'function') throw new Error('专精目录加载器不可用');
        state.specOptions = await window.loadSimcSpecOptions();
    }
    function activate(tab) {
        state.activePanel = tab || '';
        if (tab === 'tasks') {
            loadTaskHistorySpecOptions().catch(notify);
            loadTasks().catch(notify);
        }
        if (tab === 'templates') loadTemplates().catch(notify);
        if (tab === 'apl') {
            loadApl('apls', 'simc-unified-apl-list').catch(notify);
            loadSpecOptions().catch(notify);
        }

        if (tab === 'backend') {
            loadBackend().catch(notify);
            loadAgents().catch(notify);
            loadAgentEnrollmentCodes().catch(notify);
        }
    }
    function deactivate(nextPanel) {
        state.activePanel = nextPanel || '';
        cancelDetailRequest();
        if (nextPanel !== 'tasks') {
            state.taskRequestSerial += 1;
            if (state.taskAbortController) state.taskAbortController.abort();
            state.taskAbortController = null;
            state.taskFetchInFlight = false;
            scheduleTaskRefresh(false);
        }
    }
    window.simcWorkbenchLoadPanel = activate;
    window.simcWorkbenchEditApl = editManagedApl;
    window.simcWorkbenchDeactivatePanel = deactivate;
    window.simcWorkbenchShowTaskDetail = (resource, id) => showTaskDetail(resource, id).catch(notify);
    window.simcWorkbenchLoadTaskResource = (_resource, page = 1) => {
        state.activePanel = 'tasks';
        return loadTasks(page).catch(notify);
    };
    const notify = error => window.showMessage(String(error.message || error), 'error');
    document.addEventListener('simc-dialog-closing', event => {
        if (event.detail?.reason === 'close') state.dialogStack = [];
        cancelDetailRequest();
        destroyAplEditor();
    });
    document.addEventListener('simc-dialog-replace', () => {
        cancelDetailRequest();
        destroyAplEditor();
    });
    document.addEventListener('DOMContentLoaded', () => {
        const root = document.getElementById('simc-workbench');
        if (!root) return;
        document.addEventListener('click', async event => {
            if (event.target.closest('#simc-apl-clear')) return filterAplList();
            const aplCreate = event.target.closest('[data-inline-create="apl-storage"]');
            if (aplCreate) openNewAplStorageForm().catch(notify);

            const myAplAction = event.target.closest('[data-my-apl-action]');
            if (myAplAction) {
                const id = idOf(myAplAction.dataset.id);
                const actionName = myAplAction.dataset.myAplAction;
                if (actionName === 'detail' && id) showMyAplDetail(id).catch(notify);
                else if (actionName === 'use' && id) useAplForSimulation(id).catch(notify);
                else if (actionName === 'edit' && id) fetchAplStorageDetail(id).then(renderAplStorageForm).catch(notify);
                else if ((actionName === 'archive' || actionName === 'restore') && id) lifecycle('apl-storage', id, actionName).catch(notify);
            }
            const myAplDetailAction = event.target.closest('[data-my-apl-detail-action]');
            if (myAplDetailAction && myAplDetailAction.dataset.myAplDetailAction === 'close') closeDialog();
            const defaultAplAction = event.target.closest('[data-default-apl-action]');
            if (defaultAplAction) {
                const id = idOf(defaultAplAction.dataset.id);
                const actionName = defaultAplAction.dataset.defaultAplAction;
                if (actionName === 'view' && id) showDefaultAplDetail(id).catch(notify);
                else if (actionName === 'copy' && id) copyDefaultAplToMy(id, defaultAplAction).catch(notify);
            }
            const defaultAplDetailAction = event.target.closest('[data-default-apl-detail-action]');
            if (defaultAplDetailAction && defaultAplDetailAction.dataset.defaultAplDetailAction === 'close') closeDialog();
            const converterAction = event.target.closest('[data-converter-action]');
            if (converterAction) {
                const actionName = converterAction.dataset.converterAction;
                if (actionName === 'switch') {
                    state.converterRequestSerial += 1;
                    const select = document.getElementById('simc-converter-mode');
                    if (select) {
                        select.value = select.value === 'apl_to_cn' ? 'cn_to_apl' : 'apl_to_cn';
                        state.converterMode = select.value;
                    }
                } else if (actionName === 'execute') {
                    const input = document.getElementById('simc-converter-input');
                    const output = document.getElementById('simc-converter-output');
                    const status = document.getElementById('simc-converter-status');
                    const mode = document.getElementById('simc-converter-mode')?.value || state.converterMode;
                    if (input && output && status) {
                        const requestSerial = ++state.converterRequestSerial;
                        status.textContent = '转换中…';
                        window.convertText(input.value, mode).then(result => {
                            if (requestSerial !== state.converterRequestSerial) return;
                            output.value = result;
                            status.textContent = '转换完成';
                            updateConverterStats();
                        }).catch(error => {
                            if (requestSerial !== state.converterRequestSerial) return;
                            status.textContent = '转换失败';
                            notify(error);
                        });
                    }
                } else if (actionName === 'copy-output') {
                    const output = document.getElementById('simc-converter-output');
                    if (output && output.value) {
                        navigator.clipboard.writeText(output.value).then(() => {
                            window.showMessage('已复制到剪贴板', 'success');
                        }).catch(notify);
                    }
                } else if (actionName === 'clear') {
                    state.converterRequestSerial += 1;
                    const input = document.getElementById('simc-converter-input');
                    const output = document.getElementById('simc-converter-output');
                    const status = document.getElementById('simc-converter-status');
                    if (input) input.value = '';
                    if (output) output.value = '';
                    if (status) status.textContent = '准备就绪';
                    updateConverterStats();
                }
            }
            const aplAction = event.target.closest('[data-apl-action]');
            if (aplAction) {
                const id = idOf(aplAction.dataset.id);
                const actionName = aplAction.dataset.aplAction;
                if (actionName === 'cancel') closeAplStorageForm();
                else if (actionName === 'detail' && id) showManagedAplDetail(id).catch(notify);
                else if (actionName === 'copy' && id) copyAplToMy(id, aplAction).catch(notify);
                else if (actionName === 'edit' && id) editManagedApl(id).catch(notify);
                else if (actionName === 'delete' && id) confirmDeleteApl(id);
                else if (actionName === 'confirm-delete' && id) deleteApl(id).then(closeDialog).catch(notify);
                else if (actionName === 'simulate' && id) {
                    const row = state.rows.apls?.find(item => String(item.id) === String(id));
                    if (row) window.startSimcSimulationFromResource({
                        aplId:id, spec:row.spec, prepared:row.source === 'ptr_prepared',
                        ptr:row.use_ptr ? true : row.is_system && row.source==='simc_upstream' ? false : null,
                    }).catch(notify);
                }
                else if (actionName === 'use' && id) useAplForSimulation(id).catch(notify);
                else if (actionName === 'edit' && id) fetchAplStorageDetail(id).then(renderAplStorageForm).catch(notify);
                else if ((actionName === 'archive' || actionName === 'restore') && id) lifecycle('apl-storage', id, actionName).catch(notify);
            }

            const aplDetailAction = event.target.closest('[data-apl-detail-action]');
            if (aplDetailAction) {
                const actionName = aplDetailAction.dataset.aplDetailAction;
                if (actionName === 'language') {
                    setManagedAplDetailLanguage(aplDetailAction.dataset.aplDetailLanguage).catch(notify);
                }
            }

            const templateAction = event.target.closest('[data-template-action]');
            if (templateAction) {
                const actionName = templateAction.dataset.templateAction;
                if (actionName === 'cancel') closeTemplateForm();
                else if (actionName === 'close-detail') closeTemplateDetail();
            }
            const taskScopeButton = event.target.closest('[data-task-history-scope]');
            if (taskScopeButton) {
                const scope = taskScopeButton.dataset.taskHistoryScope;
                if (['all', 'favorites'].includes(scope) && scope !== state.taskScope) {
                    state.taskScope = scope;
                    state.taskResponseSignature = '';
                    syncTaskHistoryScopeTabs();
                    loadTasks(1).catch(notify);
                }
                return;
            }
            const taskFavoriteButton = event.target.closest('[data-task-favorite-id]');
            if (taskFavoriteButton) {
                toggleTaskFavorite(taskFavoriteButton).catch(notify);
                return;
            }
            const taskDeleteButton = event.target.closest('[data-task-delete]');
            if (taskDeleteButton) {
                deleteTask(taskDeleteButton).catch(notify);
                return;
            }
            const paginationBtn = event.target.closest('[data-pagination-page]');
            if (paginationBtn) {
                const page = parseInt(paginationBtn.dataset.paginationPage, 10);
                if (page > 0) loadTasks(page).catch(notify);
            }
            if (event.target.closest('[data-wb-close-detail]')) {
                if (!restoreDialogState()) closeDialog();
            }

            const compareSubmit = event.target.closest('[data-task-compare-submit]');
            if (compareSubmit) {
                const ids = Array.from(state.taskCompareIds);
                if (ids.length >= 2) window.open(`/simc-compare/?task_ids=${ids.join(',')}`, '_blank', 'noopener,noreferrer');
                return;
            }
            if (event.target.matches('[data-task-compare-id]')) {
                const compareId = idOf(event.target.dataset.taskCompareId);
                if (!compareId) return;
                if (event.target.checked) state.taskCompareIds.add(compareId);
                else state.taskCompareIds.delete(compareId);
                const host = event.target.closest('#simc-wb-task-list');
                const count = state.taskCompareIds.size;
                const button = host?.querySelector('[data-task-compare-submit]');
                if (button) {
                    button.disabled = count < 2;
                    button.innerHTML = `<i class="fas fa-balance-scale mr-1" aria-hidden="true"></i>生成对比结果（${count}）`;
                }
                return;
            }
            const rerunAction = event.target.closest('[data-task-rerun]');
            if (rerunAction) {
                renderTaskRerunForm(rerunAction.dataset.taskRerun);
                return;
            }
            const runInputAction = event.target.closest('[data-run-input]');
            if (runInputAction) {
                const taskId = idOf(runInputAction.dataset.taskId);
                const runId = idOf(runInputAction.dataset.runId);
                if (taskId && runId) {
                    pushDialogState();
                    showRunInput(taskId, runId).catch(error => {
                        restoreDialogState();
                        notify(error);
                    });
                }
                return;
            }
            const taskStatusAction = event.target.closest('[data-task-status]');
            if (taskStatusAction) {
                const id = idOf(taskStatusAction.dataset.taskId);
                const status = Number.parseInt(taskStatusAction.dataset.taskStatus, 10);
                if (id && [3, 5].includes(status)) updatePendingTaskStatus(id, status).catch(notify);
                return;
            }
            if (event.target.closest('[data-task-rerun-cancel]')) {
                if (!restoreDialogState()) closeDialog();
                return;
            }
            const benchmarkCaseRerun = event.target.closest('[data-benchmark-case-rerun]');
            if (benchmarkCaseRerun) {
                rerunBenchmarkCase(benchmarkCaseRerun).catch(notify);
                return;
            }
            const benchmarkToggle = event.target.closest('[data-benchmark-task-toggle]');
            if (benchmarkToggle) {
                const cases = document.getElementById(benchmarkToggle.getAttribute('aria-controls'));
                const expanded = benchmarkToggle.getAttribute('aria-expanded') === 'true';
                const executionId = idOf(benchmarkToggle.dataset.benchmarkTaskToggle);
                if (!expanded && executionId && !state.benchmarkExecutionDetails.has(String(executionId))) {
                    benchmarkToggle.disabled = true;
                    benchmarkToggle.textContent = '正在加载子任务…';
                    try {
                        const payload = await json(resourceUrl('benchmark-executions', executionId));
                        state.benchmarkExecutionDetails.set(String(executionId), payload.data || {});
                        benchmarkToggle.setAttribute('aria-expanded', 'true');
                        state.taskResponseSignature = '';
                        await loadTasks(state.taskPage, { background: true });
                    } catch (error) {
                        benchmarkToggle.textContent = '展开子任务进度';
                        notify(error);
                    } finally {
                        benchmarkToggle.disabled = false;
                    }
                    return;
                }
                benchmarkToggle.setAttribute('aria-expanded', expanded ? 'false' : 'true');
                benchmarkToggle.textContent = expanded ? '展开子任务进度' : '收起子任务进度';
                if (cases) cases.hidden = expanded;
                return;
            }
            const taskCardAction = event.target.closest('[data-task-card-action]');
            if (taskCardAction && !event.target.closest('a, button, input, label')) {
                const taskId = idOf(taskCardAction.dataset.taskCardId);
                if (!taskId) return;
                if (taskCardAction.dataset.taskCardAction === 'compare') {
                    const checkbox = taskCardAction.querySelector('[data-task-compare-id]');
                    if (checkbox) checkbox.click();
                } else if (taskCardAction.dataset.taskCardAction === 'error') {
                    showTaskDetail('tasks', taskId).catch(notify);
                }
                return;
            }
            const action = event.target.closest('[data-wb-action]');
            if (action) {
                const id = idOf(action.dataset.id), resource = action.dataset.resource, name = action.dataset.wbAction;
                if (!id) return;
                if (name === 'detail') {
                    if (action.closest('#simc-dialog-body')) pushDialogState();
                    showTaskDetail(resource, id).catch(notify);
                }
                else if (name === 'compare' && resource === 'tasks') showTaskComparison(id).catch(notify);
                else if (name === 'template-detail') showTemplateDetail(id).catch(notify);

                else if (name === 'template-edit') editTemplate(id).catch(notify);
                else if (name === 'archive' || name === 'restore' || name === 'rerun') lifecycle(resource, id, name).catch(notify);
            }
            const backendAction = event.target.closest('[data-backend-action]');
            if (backendAction && !backendAction.disabled) {
                const actionName = backendAction.dataset.backendAction;
                if (actionName === 'check' || actionName === 'update') {
                    runBackendAction({ action: actionName }).catch(notify);
                } else if (actionName === 'dispatch-agent-maintenance') {
                    if (!window.confirm('将向该 Backend 的全部启用 Agent 下发一次 SimC 更新并编译任务。任务只会在 Agent 无运行租约时由其下次心跳拉取，是否继续？')) return;
                    runBackendAction({ action: 'dispatch_agent_maintenance', backend_id: idOf(backendAction.dataset.backendId) }).then(() => {
                        loadAgents().catch(notify);
                    }).catch(notify);
                } else if (actionName === 'save-maintenance-schedule') {
                    const scope = backendAction.closest('#simc-wb-backend-actions');
                    const dailyTime = scope?.querySelector('[data-backend-maintenance-time]')?.value || '';
                    const windowMinutes = Number.parseInt(scope?.querySelector('[data-backend-maintenance-window]')?.value || '', 10);
                    const enabled = scope?.querySelector('[data-backend-maintenance-enabled]')?.checked === true;
                    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(dailyTime)) return notify(new Error('维护开始时间必须是 HH:MM'));
                    if (!Number.isSafeInteger(windowMinutes) || windowMinutes < 1 || windowMinutes > 180) return notify(new Error('维护窗口必须是 1 到 180 分钟'));
                    runBackendAction({ action: 'set_maintenance_schedule', enabled, daily_time: dailyTime, window_minutes: windowMinutes }).catch(notify);
                }
            }
            const localWorkerToggle = event.target.closest('[data-local-worker-enabled]');
            if (localWorkerToggle) {
                localWorkerToggle.disabled = true;
                runBackendAction({ action: 'set_local_worker_enabled', enabled: localWorkerToggle.checked })
                    .catch(error => { loadBackend().catch(notify); notify(error); });
            }
            const agentAcceptingToggle = event.target.closest('[data-agent-accepting-toggle]');
            if (agentAcceptingToggle) {
                agentAcceptingToggle.disabled = true;
                setAgentAcceptingTasks(agentAcceptingToggle.dataset.agentId, agentAcceptingToggle.checked)
                    .catch(error => { loadAgents().catch(notify); notify(error); });
            }
            const agentAction = event.target.closest('[data-agent-action]');
            if (agentAction && agentAction.dataset.agentAction === 'refresh') loadAgents().catch(notify);
            const enrollmentAction = event.target.closest('[data-agent-enrollment-action]');
            if (enrollmentAction && !enrollmentAction.disabled) {
                const actionName = enrollmentAction.dataset.agentEnrollmentAction;
                if (actionName === 'refresh') loadAgentEnrollmentCodes().catch(notify);
                else if (actionName === 'revoke') revokeAgentEnrollmentCode(enrollmentAction.dataset.id).catch(notify);
                else if (actionName === 'copy') {
                    const codeInput = document.querySelector('#simc-agent-enrollment-reveal [data-agent-enrollment-code]');
                    if (codeInput?.value) {
                        navigator.clipboard.writeText(codeInput.value).then(() => {
                            window.showMessage('注册码已复制到剪贴板', 'success');
                        }).catch(notify);
                    }
                }
            }
            const refresh = event.target.closest('[data-simc-refresh]');
            if (refresh) activate(refresh.dataset.simcRefresh === 'backend' ? 'backend' : refresh.dataset.simcRefresh);
            const retry = event.target.closest('[data-wb-retry]');
            if (retry) {
                const target = retry.dataset.wbRetry;
                if (target === 'tasks') loadTasks(state.taskPage);
                else if (target === 'templates') loadTemplates();
                else if (target === 'agents') loadAgents();
                else if (target === 'agent-enrollment-codes') loadAgentEnrollmentCodes();
                else if (target === 'apl-storage') loadApl(target, 'simc-unified-apl-list');
            }
        });
        function updateConverterStats() {
            const input = document.getElementById('simc-converter-input');
            const output = document.getElementById('simc-converter-output');
            const inputStats = document.getElementById('simc-converter-input-stats');
            const outputStats = document.getElementById('simc-converter-output-stats');
            if (input && inputStats) {
                const chars = input.value.length;
                const lines = input.value ? input.value.split('\n').length : 0;
                inputStats.textContent = `${chars} 字符 · ${lines} 行`;
            }
            if (output && outputStats) {
                const chars = output.value.length;
                const lines = output.value ? output.value.split('\n').length : 0;
                outputStats.textContent = `${chars} 字符 · ${lines} 行`;
            }
        }
        document.addEventListener('input', event => {

            const aplSearch = event.target.closest('#simc-apl-search');
            if (aplSearch) {
                state.aplQuery = aplSearch.value || '';
                renderUnifiedAplList();
                return;
            }
            const codeEditor = event.target.closest('textarea.simc-code-editor');
            if (codeEditor) {
                const stats = codeEditor.closest('.simc-editor-section')?.querySelector('[data-code-editor-stats]');
                if (stats) stats.textContent = codeStats(codeEditor.value);
            }
            const converterInput = event.target.closest('#simc-converter-input, #simc-converter-output');
            if (converterInput) updateConverterStats();
        });
        document.addEventListener('keydown', event => {
            const editor = event.target.closest('textarea.simc-code-editor');
            if (!editor || event.key !== 'Tab') return;
            event.preventDefault();
            const start = editor.selectionStart;
            const end = editor.selectionEnd;
            editor.setRangeText('    ', start, end, 'end');
            editor.dispatchEvent(new Event('input', { bubbles: true }));
        });
        document.addEventListener('change', event => {
            const taskSpecFilter = event.target.closest('[data-task-history-spec]');
            if (taskSpecFilter) {
                state.taskSpecFilter = taskSpecFilter.value || '';
                if (state.taskSpecFilter) state.taskTypeFilter = 'non_benchmark';
                state.taskResponseSignature = '';
                syncTaskHistoryFilters();
                loadTasks(1).catch(notify);
                return;
            }
            const taskTypeFilter = event.target.closest('[data-task-history-type]');
            if (taskTypeFilter) {
                state.taskTypeFilter = taskTypeFilter.value || 'all';
                state.taskResponseSignature = '';
                loadTasks(1).catch(notify);
                return;
            }
            if (event.target.id === 'simc-apl-branch') {
                state.aplBranch = event.target.value;
                renderUnifiedAplList();
                return;
            }
            const aplSpecFilter = event.target.closest('#simc-apl-spec-filter');
            if (aplSpecFilter) {
                state.aplSpecFilter = aplSpecFilter.value || '';
                renderUnifiedAplList();
                return;
            }
            const agentTaskScope = event.target.closest('[data-agent-task-scope]');
            if (agentTaskScope) {
                agentTaskScope.disabled = true;
                setAgentTaskScope(agentTaskScope.dataset.agentId, agentTaskScope.value)
                    .catch(error => { loadAgents().catch(notify); notify(error); });
                return;
            }
            const autoUpdate = event.target.closest('[data-backend-auto-update]');
            if (autoUpdate && !autoUpdate.disabled) {
                runBackendAction({ action: 'set_auto_update', auto_update: autoUpdate.checked }).catch(notify);
            }
            const converterMode = event.target.closest('#simc-converter-mode');
            if (converterMode) state.converterMode = converterMode.value;
            const aplSpec = event.target.closest('[data-apl-storage-form] select[name="spec"]');
            if (aplSpec && state.aplEditor) state.aplEditor.revalidate();
        });
        document.addEventListener('submit', event => {
            const enrollmentForm = event.target.closest('#simc-agent-enrollment-form');
            if (enrollmentForm) {
                event.preventDefault();
                createAgentEnrollmentCode(enrollmentForm).catch(notify);
                return;
            }
            const aplStorageForm = event.target.closest('[data-apl-storage-form]');
            if (aplStorageForm) {
                event.preventDefault();
                saveAplStorage(aplStorageForm).catch(notify);
                return;
            }
            const templateForm = event.target.closest('[data-template-form]');
            if (templateForm) {
                event.preventDefault();
                saveTemplate(templateForm).catch(notify);
                return;
            }

        });
    });
})();
