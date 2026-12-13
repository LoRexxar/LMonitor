(() => {
    'use strict';
    let indicator;
    let slowTimer;
    let retryTimer;

    function clear() {
        window.clearTimeout(slowTimer);
        window.clearTimeout(retryTimer);
        indicator?.remove();
    }

    function show(control, retryNavigation) {
        clear();
        indicator = document.createElement('span');
        indicator.className = 'wow-report-progress';
        indicator.setAttribute('role', 'status');
        indicator.setAttribute('data-active', '');
        control.after(indicator);
        const label = control.dataset.reportLoading || '正在加载报告';
        indicator.textContent = `${label}…`;
        if (indicator.getBoundingClientRect().bottom > window.innerHeight) {
            indicator.scrollIntoView({block: 'nearest'});
        }
        slowTimer = window.setTimeout(() => { indicator.textContent = `${label}…等待服务器响应`; }, 3500);
        retryTimer = window.setTimeout(() => {
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.textContent = '重试';
            retry.addEventListener('click', retryNavigation);
            indicator.append(retry);
        }, 12000);
    }

    function sameTab(target) {
        return !target || target.toLowerCase() === '_self';
    }

    document.addEventListener('click', event => {
        if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
            event.altKey || event.shiftKey) return;
        const link = event.target.closest('a[data-report-loading]');
        if (!link || link.hasAttribute('download') || !sameTab(link.target)) return;
        const url = new URL(link.href);
        if (url.origin !== location.origin || (url.pathname === location.pathname &&
            url.search === location.search && url.hash)) return;
        show(link, () => link.click());
    });

    document.addEventListener('submit', event => {
        const form = event.target;
        if (event.defaultPrevented || !form.hasAttribute('data-report-loading') ||
            !sameTab(event.submitter?.getAttribute('formtarget') || form.target)) return;
        show(form, () => form.requestSubmit(event.submitter || undefined));
    });

    window.addEventListener('pagehide', clear);
    window.addEventListener('pageshow', clear);
    document.addEventListener('keydown', event => { if (event.key === 'Escape') clear(); });
})();
