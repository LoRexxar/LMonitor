(() => {
    const form = document.querySelector('#ptr-filter');
    const rows = document.querySelectorAll('.ptr-library article');
    const url = new URL(location.href);
    for (const select of form.querySelectorAll('select')) {
        const value = url.searchParams.get(select.name);
        if ([...select.options].some(option => option.value === value)) select.value = value;
    }
    function filter() {
        const values = [...new FormData(form)];
        for (const [key, value] of values) {
            if (value) url.searchParams.set(key, value);
            else url.searchParams.delete(key);
        }
        history.replaceState(null, '', url);
        let count = 0;
        for (const row of rows) {
            row.hidden = values.some(([key, value]) => value && value !== row.dataset[key]);
            if (!row.hidden) count++;
        }
        for (const pair of document.querySelectorAll('.ptr-pair')) {
            pair.hidden = !pair.querySelector('article:not([hidden])');
        }
        form.querySelector('output').textContent = count ? count+' 场' : '没有符合条件的场次';
    }
    form.addEventListener('change', filter);
    filter();
})();
