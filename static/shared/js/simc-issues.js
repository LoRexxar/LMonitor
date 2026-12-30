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
    tip.textContent = button.dataset.tip;
    document.body.append(tip);
    button.setAttribute('aria-describedby', tip.id);
    const rect = button.getBoundingClientRect();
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
    dialog.className = 'simc-issue-reader';
    dialog.setAttribute('aria-label', '当前成绩的已知问题');
    dialog.innerHTML = '<header><strong>当前成绩的已知问题</strong><button type="button">关闭</button></header>';
    dialog.append(button.nextElementSibling.content.cloneNode(true));
    dialog.querySelector('button').onclick = () => dialog.close();
    dialog.addEventListener('close', () => dialog.remove(), {once: true});
    document.body.append(dialog);
    dialog.showModal();
});
