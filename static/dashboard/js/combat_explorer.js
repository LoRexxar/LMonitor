(() => {
    const formatAmount = new Intl.NumberFormat('zh-CN');
    function formatTime(seconds) {
        const time = Math.abs(seconds);
        return (seconds < 0 ? '−' : '') + Math.floor(time / 60) + ':' + String(time % 60).padStart(2, '0');
    }
    function showBar(event) {
        const bar = event.target.closest('.plot [data-time]');
        if (!bar) return;
        const reading = bar.closest('.timeline').querySelector('.bar-reading');
        reading.textContent = formatTime(Number(bar.dataset.time)) + '　·　' + formatAmount.format(Number(bar.dataset.value));
        reading.hidden = false;
    }
    function leaveBar(event) {
        const plot = event.target.closest('.plot');
        if (plot && !plot.contains(event.relatedTarget)) plot.closest('.timeline').querySelector('.bar-reading').hidden = true;
    }
    document.addEventListener('pointerover', showBar);
    document.addEventListener('focusin', showBar);
    document.addEventListener('pointerout', leaveBar);
    document.addEventListener('focusout', leaveBar);
    function updateTimeAxis() {
        const axis = document.querySelector('.axis[data-first]');
        if (!axis) return;
        const start = Number(axis.dataset.first);
        const end = Number(axis.dataset.last);
        const labels = Array.from({length: 5}, (_, i) => {
            const seconds = Math.round(start + (end - start) * i / 4);
            const label = document.createElement('span');
            label.textContent = formatTime(seconds);
            label.title = seconds + ' 秒';
            return label;
        });
        axis.replaceChildren(...labels);
    }
    function updatePicker(form) {
        if (!form) return;
        const rows = Array.from(form.querySelectorAll('[data-choice]'));
        const count = rows.filter(row => row.querySelector('input').checked).length;
        const visible = rows.filter(row => !row.hidden).length;
        form.querySelector('[data-no-fights]').hidden = visible > 0;
        form.querySelector('[data-fight-count]').textContent = (count ? '已选 ' + count + ' 场' : '当前范围：整份日志') + ' · 匹配 ' + visible + ' 场';
        form.querySelector('[data-check=visible]').disabled = visible === 0;
        form.querySelector('[data-check=clear]').disabled = count === 0;
        form.querySelector('[data-first]').disabled = count === 0;
        form.querySelector('[data-combine]').textContent = count ? '合并分析所选场次' : '分析整份日志';
    }
    let disposeMechanics;
    function setupMechanics() {
        disposeMechanics?.();
        const toggle = document.querySelector('.mechanic-toggle');
        if (toggle) {
            toggle.hidden = false;
            toggle.onclick = () => toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
        }
        const index = document.querySelector('.mechanic-index');
        if (!index) return;
        const picker = index.querySelector('select');
        const links = [...index.querySelectorAll('a')];
        const cards = links.map(link => document.getElementById(link.hash.slice(1)));
        let current, pending;
        function mark(link) {
            if (link === current) return;
            current?.removeAttribute('aria-current');
            current = link;
            link.setAttribute('aria-current', 'location');
            picker.value = link.hash.slice(1);
            if (link.offsetTop < index.scrollTop || link.offsetTop + link.offsetHeight > index.scrollTop + index.clientHeight) {
                index.scrollTop = link.offsetTop - index.clientHeight / 2;
            }
        }
        function sync() {
            pending = null;
            const last = document.documentElement.scrollHeight - innerHeight - scrollY < 2;
            const top = parseFloat(getComputedStyle(index).top) + (picker.offsetHeight ? index.offsetHeight : 0);
            // 末尾可能同时容纳多张卡片。滚动到底时，仍优先指向刚刚选择的可见机制。
            if (last && scrollY > 0) {
                const selected = links.findIndex(link => link.hash === location.hash);
                const visible = selected >= 0 && cards[selected].getBoundingClientRect().top >= top - 2;
                mark(links[visible ? selected : links.length - 1]);
                return;
            }
            const i = cards.findIndex(card => card.getBoundingClientRect().bottom > top + 24);
            mark(links[Math.max(0, i)]);
        }
        function queue() {
            if (!pending) pending = requestAnimationFrame(sync);
        }
        function jump(id) {
            const card = document.getElementById(id);
            card.focus({preventScroll: true});
            card.scrollIntoView({block:'start'});
            history.replaceState(history.state, '', '#' + id);
            mark(links[cards.indexOf(card)]);
        }
        index.querySelector('label').hidden = false;
        picker.onchange = () => jump(picker.value);
        for (const link of links) {
            link.onclick = event => {
                if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
                event.preventDefault();
                jump(link.hash.slice(1));
            };
        }
        window.addEventListener('scroll', queue, {passive:true});
        window.addEventListener('resize', queue);
        disposeMechanics = () => {
            window.removeEventListener('scroll', queue);
            window.removeEventListener('resize', queue);
            cancelAnimationFrame(pending);
            disposeMechanics = null;
        };
        queue();
    }

    function enhance() {
        setupMechanics();
        updateTimeAxis();
        const metricToggle = document.querySelector('.metric-toggle');
        if (metricToggle) {
            metricToggle.hidden = false;
            metricToggle.onclick = () => {
                hideNotice();
                metricToggle.setAttribute('aria-expanded', String(metricToggle.getAttribute('aria-expanded') !== 'true'));
            };
        }
        const wave = document.getElementById('analysis-wave');
        if (wave) {
            wave.form.querySelector('button').hidden = true;
            wave.onchange = () => wave.form.requestSubmit();
        }
        const form = document.querySelector('.fight-picker');
        if (form) {
            form.querySelector('.fight-tools').hidden = false;
            form.querySelector('[data-first]').hidden = false;
            form.querySelector('[data-cancel]').hidden = false;
            updatePicker(form);
        }
        document.dispatchEvent(new Event('simc:reference-updated'));
    }
    enhance();
    document.addEventListener('input', event => {
        const form = event.target.closest('.fight-picker');
        if (!form) return;
        if (event.target.type === 'search') {
            const term = event.target.value.trim().toLowerCase();
            for (const row of form.querySelectorAll('[data-choice]')) row.hidden = !row.querySelector('label').textContent.toLowerCase().includes(term);
        }
        updatePicker(form);
    });
    document.addEventListener('click', event => {
        const clear = event.target.closest('[data-clear-search]');
        if (clear) {
            const search = clear.form.querySelector('input[type=search]');
            search.value = '';
            search.dispatchEvent(new Event('input', {bubbles:true}));
            search.focus();
            return;
        }
        const button = event.target.closest('button[data-check]');
        if (!button) return;
        const form = button.form;
        for (const row of form.querySelectorAll('[data-choice]')) {
            if (button.dataset.check === 'clear') row.querySelector('input').checked = false;
            else if (!row.hidden) row.querySelector('input').checked = true;
        }
        updatePicker(form);
    });
    function dismissControls(target, restoreFocus) {
        if (document.querySelector('dialog[open]')) return;
        for (const popup of document.querySelectorAll('.controls > details[open]')) {
            if (target && popup.contains(target)) continue;
            const form = popup.querySelector('.fight-picker');
            if (form) {
                form.reset();
                form.querySelectorAll('[data-choice]').forEach(row => row.hidden = false);
                updatePicker(form);
            }
            popup.open = false;
            if (restoreFocus) popup.querySelector('summary').focus();
        }
    }
    document.addEventListener('click', event => {
        if (event.target.closest('[data-cancel]')) dismissControls(null, true);
    });
    document.addEventListener('pointerdown', event => dismissControls(event.target, false));
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            hideNotice();
            dismissControls(null, true);
        }
    });
    function rememberView() {
        const key = document.querySelector('#explorer')?.dataset.resumeKey;
        if (!key || !location.search) return;
        const query = new URLSearchParams(location.search);
        for (const field of ['log', 'sample', 'duel']) query.delete(field);
        try { if (query.size) sessionStorage.setItem(key, '?' + query); } catch { /* 存储不可用时仍可直接分享网址。 */ }
    }
    const cacheName = 'combat:explorer:v4';
    const capacity = 1250000, countLimit = 12;
    const identity = node => node?.dataset.resumeKey;
    const currentView = () => document.getElementById('explorer');
    function cacheUrl(url) {
        const result = new URL(url, location.href);
        result.searchParams.delete('refresh');
        result.searchParams.sort();
        result.hash = '';
        return result.href;
    }
    let views = [];
    try {
        const saved = JSON.parse(sessionStorage.getItem(cacheName) || '[]');
        if (Array.isArray(saved)) views = saved.filter(view => view.scope === identity(currentView()) && typeof view.html === 'string');
    } catch { /* 浏览器可能禁用存储。 */ }
    function persist() {
        try { sessionStorage.setItem(cacheName, JSON.stringify(views)); } catch { /* 保留内存中的视图。 */ }
    }
    function rememberFragment(url, node, navigation, title) {
        const scope = identity(node);
        if (!scope || node.querySelector('[name=csrfmiddlewaretoken]')) return;
        const key = cacheUrl(url);
        const html = node.outerHTML + (navigation?.outerHTML || '');
        views = views.filter(view => view.scope === scope && view.key !== key);
        if (html.length <= capacity) views.unshift({scope, key, html, title});
        let remaining = capacity;
        views = views.slice(0, countLimit).filter(view => (remaining -= view.html.length) >= 0);
        persist();
    }
    function invalidate(scope) {
        views = views.filter(view => view.scope !== scope);
        persist();
    }
    rememberFragment(location.href, currentView(), document.getElementById('combat-navigation'), document.title);
    rememberView();
    let pending, pendingUrl, pendingDetail, failedTarget;
    const notice = document.querySelector('.query-notice');
    function hideNotice() {
        notice.hidden = true;
    }
    function notify(message, url) {
        failedTarget = url;
        notice.querySelector('span').textContent = message;
        notice.hidden = false;
    }
    async function navigate(url, push, trigger, retry = false) {
        pendingDetail?.abort();
        const recovering = !notice.hidden;
        hideNotice();
        const href = new URL(url, location.href);
        const target = cacheUrl(href);
        const samePage = target === cacheUrl(location.href);
        const refresh = retry || href.searchParams.has('refresh') || trigger?.matches('form') || (recovering && samePage);
        if (pendingUrl === target && !pending.signal.aborted && !refresh) return;
        pending?.abort();
        if (push && samePage && !refresh) return;
        const previous = currentView();
        if (!previous) {
            location.assign(href);
            return;
        }
        const request = new AbortController();
        pending = request;
        pendingUrl = target;
        let endLoading;
        try {
            const scope = identity(previous);
            const cached = !refresh && scope && views.find(view => view.scope === scope && view.key === target);
            const stripOffset = previous.querySelector('.attempt-strip')?.scrollLeft;
            const inResults = Boolean(trigger?.closest('.results, .inspect-options'));
            if (!cached) {
                previous.setAttribute('aria-busy', 'true');
                endLoading = window.combatPending?.start('正在按当前场次和筛选条件读取战斗数据…');
            }
            if (refresh) href.searchParams.set('refresh', '1');
            const response = cached ? null : await fetch(href, {signal: request.signal});
            if (request.signal.aborted) return;
            if (response && !response.ok && !response.redirected) {
                if (!push || (retry && response.status >= 500)) {
                    location.assign(href);
                    return;
                }
                let reason = '无法更新视图，请重试。';
                if (response.headers.get('Content-Type')?.includes('application/json')) {
                    const error = await response.json().catch(() => null);
                    reason = error?.message || reason;
                }
                if (!request.signal.aborted) notify(reason, href.href);
                return;
            }
            const html = cached ? cached.html : await response.text();
            const doc = window.publishedImageFragment(html);
            const next = doc.querySelector('#explorer');
            if (request.signal.aborted) return;
            if (!next || response?.redirected) {
                location.assign(href);
                return;
            }
            const navigation = doc.getElementById('combat-navigation');
            const title = cached?.title || doc.querySelector('title')?.textContent;
            if (scope && scope !== identity(next)) invalidate(scope);
            rememberFragment(target, next, navigation, title);
            if (navigation) document.getElementById('combat-navigation').replaceWith(navigation);
            previous.replaceWith(next);
            enhance();
            const strip = next.querySelector('.attempt-strip');
            if (strip && stripOffset) strip.scrollLeft = stripOffset;
            if (push && trigger) {
                const applied = trigger.dataset.applied;
                const wavePicker = trigger.classList.contains('wave-picker');
                let focus;
                if (trigger.closest('.metric-links')) {
                    const toggle = next.querySelector('.metric-toggle');
                    focus = toggle?.offsetWidth ? toggle : next.querySelector('.metric-links [aria-current]');
                } else {
                    focus = applied ? next.querySelector('[data-dimension="' + CSS.escape(applied) + '"]') : next.querySelector(wavePicker ? '#analysis-wave' : inResults ? '.results h2' : '.canvas h1');
                }
                if (focus) {
                    if (focus.matches('h1,h2')) focus.tabIndex = -1;
                    focus.focus({preventScroll:true});
                    if (inResults && focus.getBoundingClientRect().top < 0) focus.scrollIntoView({block:'start'});
                }
            }
            if (title) document.title = title;
            if (push && target !== cacheUrl(location.href)) history.pushState(null, '', target);
            rememberView();
        } catch (error) {
            if (!request.signal.aborted && error.name !== 'AbortError') {
                if (push) notify('连接失败。当前筛选和结果已保留，可以再次操作。', href.href);
                else location.assign(href);
            }
        } finally {
            endLoading?.();
            if (!previous.isConnected) previous.removeAttribute('aria-busy');
            if (pending === request) {
                pending = pendingUrl = undefined;
                previous.removeAttribute('aria-busy');
                currentView()?.removeAttribute('aria-busy');
                if (previous.isConnected && trigger?.matches('.wave-picker')) trigger.reset();
            }
        }
    }
    async function loadPlayerDetail(link) {
        pending?.abort();
        pendingDetail?.abort();
        hideNotice();
        const request = new AbortController();
        pendingDetail = request;
        const slot = document.getElementById('player-detail-slot');
        const status = document.createElement('p');
        status.className = 'player-card player-detail-status';
        status.setAttribute('role', 'status');
        status.textContent = '正在加载…';
        slot.prepend(status);
        slot.setAttribute('aria-busy', 'true');
        try {
            const response = await fetch(link.href, {
                headers: {'X-Combat-View': 'player-detail'},
                signal: request.signal,
            });
            if (!response.ok || response.redirected) throw new Error('无法加载玩家数据');
            const detail = window.publishedImageFragment(await response.text());
            if (request.signal.aborted) return;
            if (!detail.querySelector('[data-player-detail]')) throw new Error('缺少玩家数据片段');

            const view = currentView();
            const replay = view.querySelector('[data-player-replay]');
            const replayUrl = new URL(replay.href);
            const selectedUrl = new URL(link.href);
            replayUrl.searchParams.set('back', selectedUrl.search.slice(1));
            replay.href = replayUrl;
            slot.replaceChildren(detail);
            slot.removeAttribute('aria-busy');
            view.querySelector('[data-player-open][aria-current]')?.removeAttribute('aria-current');
            link.setAttribute('aria-current', 'true');
            history.replaceState(history.state, '', selectedUrl);
            enhance();
            rememberFragment(location.href, view, document.getElementById('combat-navigation'), document.title);
            rememberView();
            slot.focus({preventScroll:true});
            slot.scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
        } catch {
            if (!request.signal.aborted) location.assign(link.href);
        } finally {
            status.remove();
            if (pendingDetail === request) {
                pendingDetail = undefined;
                slot.removeAttribute('aria-busy');
            }
        }
    }
    document.addEventListener('click', event => {
        if (event.target.closest('.query-notice [data-dismiss]')) {
            hideNotice();
            return;
        }
        if (event.target.closest('.query-notice [data-retry]') && failedTarget) {
            navigate(failedTarget, true, undefined, true);
            return;
        }
        const link = event.target.closest('a') || event.target.closest('.player-roster tr')?.querySelector('[data-player-open]');
        if (!link) return;
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
            hideNotice();
            return;
        }
        if (link.closest('.plot') && skipPlotClick) {
            event.preventDefault();
            return;
        }
        if (link.closest('.analysis-scope') || link.origin !== location.origin || link.pathname !== location.pathname ||
            (link.hash && link.search === location.search)) {
            hideNotice();
            return;
        }
        event.preventDefault();
        if (link.hasAttribute('data-player-open')) loadPlayerDetail(link);
        else navigate(link.href, true, link);
    });
    document.addEventListener('submit', event => {
        const form = event.target;
        hideNotice();
        if (form.method.toLowerCase() !== 'get') return;
        event.preventDefault();
        const url = new URL(location.href);
        const query = new URLSearchParams(new FormData(form));
        if (event.submitter?.hasAttribute('data-first') && query.has('part')) query.set('fight',query.get('part'));
        const start = form.querySelector('input[type=number][name=start]');
        const end = form.querySelector('input[type=number][name=end]');
        if (start && end && !query.get('anchor') && end.value && Number(end.value) <= Number(start.value)) {
            end.setCustomValidity('结束秒数须大于起始秒数。');
            end.reportValidity();
            end.setCustomValidity('');
            return;
        }
        url.search = query.toString();
        navigate(url, true, form);
    });
    window.addEventListener('popstate', () => navigate(location.href, false));
    let checking = false;
    async function verifyScope() {
        const scope = identity(currentView());
        if (checking || !scope || document.hidden) return;
        checking = true;
        try {
            const response = await fetch(location.href, {headers:{'X-Combat-View':'revision'}, signal:AbortSignal.timeout(10000)});
            if (scope !== identity(currentView())) return;
            if (response.redirected || [401,403,404].includes(response.status)) {
                invalidate(scope);
                location.reload();
            } else if (response.ok && (await response.json()).identity !== scope && scope === identity(currentView())) {
                invalidate(scope);
                const url = new URL(location.href);
                url.searchParams.set('refresh', '1');
                navigate(url, false);
            }
        } catch { /* 离线时保留当前已加载视图。 */ }
        finally { checking = false; }
    }
    document.addEventListener('visibilitychange', verifyScope);
    addEventListener('focus', verifyScope);
    addEventListener('pageshow', event => { if (event.persisted) verifyScope(); });

    let drag, skipPlotClick = false;
    function bucketAt(plot, x) {
        const box = plot.getBoundingClientRect();
        const index = Math.floor((x - box.left) / box.width * plot.children.length);
        return Math.max(0, Math.min(plot.children.length - 1, index));
    }
    document.addEventListener('pointerdown', event => {
        const bar = event.target.closest('.plot a');
        if (!bar || event.button !== 0) return;
        const plot = bar.parentElement;
        drag = {plot, first: bucketAt(plot, event.clientX), pointer: event.pointerId};
    });
    document.addEventListener('pointermove', event => {
        if (!drag || drag.pointer !== event.pointerId) return;
        const {plot, first} = drag;
        const last = bucketAt(plot, event.clientX);
        Array.from(plot.children).forEach((bar, i) => bar.classList.toggle('mark', i >= Math.min(first,last) && i <= Math.max(first,last)));
    });
    function clearDrag() {
        if (drag) drag.plot.querySelectorAll('.mark').forEach(bar => bar.classList.remove('mark'));
        drag = null;
    }
    document.addEventListener('pointercancel', clearDrag);
    window.addEventListener('blur', clearDrag);
    document.addEventListener('dragstart', event => {
        if (event.target.closest('.plot')) event.preventDefault();
    });
    document.addEventListener('pointerup', event => {
        if (!drag || drag.pointer !== event.pointerId) return;
        const {plot, first} = drag;
        const last = bucketAt(plot, event.clientX);
        clearDrag();
        if (last === first) return;
        skipPlotClick = true;
        setTimeout(() => { skipPlotClick = false; }, 0);
        const low = new URL(plot.children[Math.min(first,last)].href);
        const high = new URL(plot.children[Math.max(first,last)].href);
        low.searchParams.set('end',high.searchParams.get('end'));
        navigate(low, true);
    });
})();
