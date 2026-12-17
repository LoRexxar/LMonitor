(() => {
    const form = document.getElementById('ptr-filter');
    const rows = [...form.querySelectorAll('.library-row')];
    const pairs = [...form.querySelectorAll('.ptr-pair')];
    const controls = ['boss', 'level', 'team', 'result', 'q'];
    const key = 'combat-ptr-list:' + form.dataset.user;
    const url = new URL(location.href);
    let scroll;
    if (url.hash === '#ptr-return') {
        try {
            const saved = JSON.parse(sessionStorage.getItem(key));
            if (saved) {
                url.search = saved.query;
                scroll = saved.scroll;
            }
        } catch { /* 无存储权限时仍打开全部场次。 */ }
        url.hash = '';
    }
    for (const name of controls) form.elements[name].value = url.searchParams.get(name) || '';
    function filter() {
        const values = {};
        url.search = '?source=ptr';
        for (const name of controls) {
            const value = form.elements[name].value.trim();
            if (value) url.searchParams.set(name, value);
            values[name] = value;
        }
        const query = values.q.toLowerCase();
        let count = 0;
        for (const row of rows) {
            row.hidden = ['boss','level','team','result'].some(name => values[name] && row.dataset[name] !== values[name])
                || ![row.textContent, row.dataset.code, row.dataset.boss].join(' ').toLowerCase().includes(query);
            if (!row.hidden) count++;
        }
        for (const pair of pairs) pair.hidden = !pair.querySelector('.library-row:not([hidden])');
        form.querySelector('output').textContent = count + ' 场';
        form.querySelector('.ptr-empty').hidden = count > 0;
        history.replaceState(history.state, '', url);
    }
    form.addEventListener('input', event => { if (controls.includes(event.target.name)) filter(); });
    form.addEventListener('submit', event => { event.preventDefault(); filter(); });
    form.addEventListener('reset', event => {
        event.preventDefault();
        for (const name of controls) form.elements[name].value = '';
        filter();
    });
    form.addEventListener('click', event => {
        if (!event.target.closest('.ptr-pair a:not([target])')) return;
        try { sessionStorage.setItem(key, JSON.stringify({query:url.search, scroll:window.scrollY})); } catch {}
    });
    filter();
    if (scroll) requestAnimationFrame(() => window.scrollTo(0, scroll));
})();
