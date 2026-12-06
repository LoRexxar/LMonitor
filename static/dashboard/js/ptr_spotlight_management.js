/* The dashboard router owns section/history entries; editor targets live on that entry. */
(() => {
    const panels = new WeakMap();

    function mount(root) {
        const content = root.querySelector('[data-ptr-content]');
        const status = root.querySelector('[data-ptr-status]');
        const retry = root.querySelector('[data-ptr-retry]');
        const list = root.querySelector('[data-ptr-list]');
        // A legacy document POST may already contain this exact bound form/error.
        let target = content.dataset.ptrInitialTarget, version = 0, writing = false;

        function syncTarget(value) {
            const url = new URL(location.href);
            if (url.searchParams.get('section') !== root.id) return;
            if (value) url.searchParams.set('ptr_target', value);
            else url.searchParams.delete('ptr_target');
            history.replaceState({...history.state, ptrPanel: root.id}, '', url);
        }

        function endpoint(value) {
            const url = new URL(root.dataset.ptrEndpoint, location.origin);
            if (value) {
                const match = /^(settings|new|source|edit):([^:]+)$/.exec(value);
                if (!match) throw new Error('编辑目标无效，请返回列表。');
                url.searchParams.set(match[1], match[2]);
            }
            return url;
        }

        async function failure(response) {
            if (response.headers.get('Content-Type')?.includes('application/json')) {
                const data = await response.json();
                if (data.message) return data.message;
            }
            if (response.status === 403) return '权限或登录验证已失效，请刷新页面。';
            return `请求失败（${response.status}），请检查当前内容。`;
        }

        async function read(value, notice = '') {
            target = value;
            const stamp = ++version;
            content.replaceChildren();
            status.textContent = '正在加载…';
            retry.hidden = list.hidden = true;
            try {
                const response = await fetch(endpoint(value), {cache: 'no-store'});
                if (!response.ok || response.headers.get('X-Ptr-Panel') !== root.dataset.ptrArea) {
                    throw new Error(await failure(response));
                }
                const html = await response.text();
                if (stamp !== version) return;
                content.innerHTML = html;
                status.textContent = notice;
                if (value && root.classList.contains('active')) content.querySelector('input:not([type=hidden])')?.focus();
            } catch (e) {
                if (stamp !== version) return;
                status.textContent = [notice, e.message || '加载失败。'].filter(Boolean).join(' ');
                retry.hidden = false;
                list.hidden = !value;
            }
        }

        root.addEventListener('click', event => {
            if (event.target.closest('[data-ptr-retry]')) {
                read(target);
                return;
            }
            const link = event.target.closest('[data-ptr-target]');
            if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            if (writing) return;
            syncTarget(link.dataset.ptrTarget);
            read(link.dataset.ptrTarget);
        });

        root.addEventListener('submit', async event => {
            const form = event.target;
            if (!form.matches('[data-ptr-form]')) return;
            event.preventDefault();
            if (writing) return;
            const button = event.submitter;
            if (button?.dataset.ptrConfirm && !window.confirm(button.dataset.ptrConfirm)) return;
            const body = new FormData(form);
            body.set('action', button?.value || 'save');
            const buttons = form.querySelectorAll('button');
            buttons.forEach(b => { b.disabled = true; });
            const stamp = version;
            writing = true;
            status.textContent = '正在提交…';
            try {
                const response = await fetch(endpoint(target), {method: 'POST', body});
                if (response.status === 400 && response.headers.get('X-Ptr-Panel') === root.dataset.ptrArea) {
                    const html = await response.text();
                    if (stamp === version) {
                        content.innerHTML = html; // Bound ModelForm, including submitted values and field errors.
                        status.textContent = '';
                        if (root.classList.contains('active')) content.querySelector('[aria-invalid=true]')?.focus();
                    }
                    return;
                }
                if (!response.ok) throw new Error(await failure(response));
                const result = await response.json();
                if (stamp !== version) return;
                syncTarget('');
                await read('', result.message);
            } catch (e) {
                if (stamp === version) status.textContent = e.message || '未收到保存结果，请返回列表核对后再试。';
            } finally {
                writing = false;
                buttons.forEach(b => { b.disabled = false; });
            }
        });

        content.inert = false; // Delegated submit/confirmation is now installed.
        return () => {
            const url = new URL(location.href);
            if (url.searchParams.get('section') !== root.id) return;
            // A newly created sidebar entry resumes this area's form. On popstate,
            // an already marked list entry stays a list (even if a draft exists).
            const value = url.searchParams.get('ptr_target') ?? (history.state?.ptrPanel === root.id ? '' : target || '');
            syncTarget(value);
            if (value !== target) read(value);
        };
    }

    window.loadPtrSpotlight = sectionId => {
        const root = document.getElementById(sectionId);
        if (!root?.dataset.ptrEndpoint) return;
        if (!panels.has(root)) panels.set(root, mount(root));
        panels.get(root)();
    };
})();
