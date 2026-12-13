(() => {
    'use strict';

    const reader = document.querySelector('[data-reader]');
    const cards = Array.from(reader?.querySelectorAll('[data-reader-card]') || []);
    if (!cards.length) return;
    const pending = new Set();
    const end = reader.querySelector('[data-reader-end]');
    const status = document.createElement('span');
    status.className = 'wow-report-announcer';
    status.setAttribute('role', 'status');
    reader.prepend(status);
    let loading = false;
    let requested;

    function updateEnd() {
        end.hidden = Boolean(cards.at(-1).querySelector('[data-reader-load]'));
    }

    function mergeUnit(container, unit) {
        const existing = container.querySelector(`[data-reader-unit="${unit.dataset.readerUnit}"]`);
        if (!existing) {
            container.append(unit);
            return;
        }
        for (const spell of Array.from(unit.querySelectorAll('[data-reader-spell]'))) {
            const current = existing.querySelector(`[data-reader-spell="${spell.dataset.readerSpell}"]`);
            if (current) current.lastElementChild.append(...spell.lastElementChild.childNodes);
            else existing.append(spell);
        }
    }

    function append(container, fragment) {
        const footer = container.querySelector('[data-reader-technical]');
        for (const node of Array.from(fragment.children)) {
            if (node.hasAttribute('data-reader-unit')) {
                mergeUnit(container, node);
            } else if (node.hasAttribute('data-reader-technical') && footer) {
                const count = footer.querySelector('[data-reader-count]');
                count.textContent = Number(count.textContent) + Number(node.querySelector('[data-reader-count]').textContent);
            } else {
                container.append(node);
            }
        }
        const summary = container.querySelector('[data-reader-technical]');
        const next = container.querySelector('[data-reader-load]');
        if (summary) container.insertBefore(summary, next);
        if (next) observer?.observe(next);
    }

    async function advance() {
        if (loading || (!requested && !pending.size)) return;
        const link = requested || Array.from(pending).sort((a, b) => Math.abs(a.getBoundingClientRect().top) -
            Math.abs(b.getBoundingClientRect().top))[0];
        requested = null;
        pending.delete(link);
        if (!link.isConnected) return advance();
        observer?.unobserve(link);
        loading = true;
        link.setAttribute('aria-busy', 'true');
        link.textContent = '正在加载副本记录…';
        status.textContent = '正在加载副本记录…';
        const request = new AbortController();
        const slow = window.setTimeout(() => { link.textContent = '仍在加载副本记录…'; }, 3500);
        const timeout = window.setTimeout(() => request.abort(), 30000);
        try {
            const response = await fetch(link.dataset.readerLoad, {signal: request.signal});
            if (!response.ok) throw new Error(String(response.status));
            const fragment = new DOMParser().parseFromString(await response.text(), 'text/html')
                .querySelector('[data-reader-chunk]');
            if (!fragment) throw new Error('响应缺少记录');
            const container = link.parentElement;
            link.remove();
            append(container, fragment);
            updateEnd();
            status.textContent = '已加载副本记录。';
        } catch (_) {
            pending.delete(link);
            link.removeAttribute('aria-busy');
            link.textContent = '读取失败，重试';
            status.textContent = '副本记录加载失败，可重试。';
        } finally {
            window.clearTimeout(slow);
            window.clearTimeout(timeout);
            loading = false;
            advance();
        }
    }

    const observer = 'IntersectionObserver' in window ? new IntersectionObserver(entries => {
        for (const entry of entries) {
            if (entry.isIntersecting && !entry.target.hasAttribute('aria-busy')) pending.add(entry.target);
            else pending.delete(entry.target);
        }
        advance();
    }, {rootMargin: '260px'}) : null;
    reader.querySelectorAll('[data-reader-load]').forEach(link => observer?.observe(link));
    reader.addEventListener('click', event => {
        const link = event.target.closest('[data-reader-load]');
        if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (link.hasAttribute('aria-busy')) return;
        pending.add(link);
        advance();
    });
    const navigation = reader.querySelector('[data-reader-navigation]');
    if (navigation) {
        const select = navigation.querySelector('select');
        const jump = () => { window.location.hash = select.selectedOptions[0].dataset.anchor; };
        select.addEventListener('change', jump);
        navigation.addEventListener('submit', event => {
            event.preventDefault();
            jump();
        });
    }
    function loadAnchor() {
        const anchor = window.location.hash.slice(1);
        const link = document.getElementById(anchor)?.querySelector('[data-reader-load]');
        if (link && !link.hasAttribute('aria-busy')) {
            requested = link;
            advance();
        }
    }
    window.addEventListener('hashchange', loadAnchor);
    loadAnchor();
    if (!window.location.hash && reader.dataset.startAnchor) {
        document.getElementById(reader.dataset.startAnchor)?.scrollIntoView();
    }
    updateEnd();
})();
