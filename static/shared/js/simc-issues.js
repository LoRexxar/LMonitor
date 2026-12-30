let issueAnchor;
function hideIssueTip() {
    if (!issueAnchor) return;
    issueAnchor.removeAttribute('aria-describedby');
    document.getElementById('simc-issue-tip')?.remove();
    issueAnchor = null;
}
function showIssueTip(event) {
    const button = event.target.closest('.simc-flag');
    if (!button || issueAnchor === button || event.pointerType === 'touch' ||
        document.querySelector('dialog.simc-issue-reader') ||
        (event.type === 'focusin' && !button.matches(':focus-visible'))) return;
    hideIssueTip();
    issueAnchor = button;
    const tip = document.createElement('div');
    tip.id = 'simc-issue-tip';
    tip.setAttribute('role', 'tooltip');
    const lines = button.nextElementSibling.content.querySelectorAll('.issue-entry > summary');
    const rect = button.getBoundingClientRect();
    const room = Math.max(rect.top, innerHeight - rect.bottom) - 14;
    const more = document.createElement('small');
    tip.append(more);
    document.body.append(tip);
    button.setAttribute('aria-describedby', tip.id);
    let shown = 0;
    const groups = new Map();
    for (const line of lines) {
        const status = Array.from(line.querySelectorAll('.issue-state, .issue-local'),
            item => item.firstElementChild.textContent + ' ' + item.lastChild.textContent).join('  ·  ');
        if (!groups.has(status)) groups.set(status, []);
        groups.get(status).push(line);
    }
    const order = rows => Number(rows[0].dataset.order);
    outer: for (const [status, rows] of [...groups].sort((a, b) => order(a[1]) - order(b[1]))) {
        const head = document.createElement('span');
        head.textContent = status;
        more.before(head);
        for (const line of rows) {
            const row = document.createElement('div');
            row.append(line.querySelector('.issue-name').cloneNode(true), line.querySelector('.issue-amount').cloneNode(true));
            more.before(row);
            more.textContent = shown + 1 < lines.length ? '点击查看全部' : '';
            if (tip.offsetHeight > room) {
                row.remove();
                if (line === rows[0]) head.remove();
                break outer;
            }
            shown++;
        }
    }
    more.textContent = shown < lines.length ? `还有 ${lines.length - shown} 项，点击查看全部` : '';
    tip.style.left = Math.max(8, Math.min(rect.left, innerWidth - tip.offsetWidth - 12)) + 'px';
    tip.style.top = (rect.top > tip.offsetHeight + 10 ? rect.top - tip.offsetHeight - 6 : rect.bottom + 6) + 'px';
}
document.addEventListener('pointerover', showIssueTip);
document.addEventListener('focusin', showIssueTip);
document.addEventListener('pointerout', event => {
    if (issueAnchor && !issueAnchor.contains(event.relatedTarget)) hideIssueTip();
});
document.addEventListener('focusout', hideIssueTip);
document.addEventListener('keydown', event => { if (event.key === 'Escape') hideIssueTip(); });
window.addEventListener('scroll', hideIssueTip, true);
window.addEventListener('resize', hideIssueTip);

// 详情工作区会原位重绘，使用事件委托并且一次只打开一个原生对话框。
document.addEventListener('click', event => {
    const button = event.target.closest('.simc-flag');
    if (!button || document.querySelector('dialog.simc-issue-reader')) return;
    hideIssueTip();
    const dialog = document.createElement('dialog');
    dialog.className = 'simc-issue-reader issue-view';
    dialog.setAttribute('aria-label', '当前成绩的已知问题');
    dialog.innerHTML = '<header><strong>当前成绩的已知问题</strong><button type="button">关闭</button></header>';
    const body = document.createElement('div');
    body.className = 'simc-issue-body';
    body.append(button.nextElementSibling.content.cloneNode(true));
    dialog.append(body);
    dialog.querySelector('button').onclick = () => dialog.close();
    dialog.addEventListener('close', () => dialog.remove(), {once: true});
    document.body.append(dialog);
    dialog.showModal();
});
