// 详情工作区会原位重绘，使用事件委托并且一次只打开一个原生对话框。
document.addEventListener('click', event => {
    const button = event.target.closest('.simc-flag');
    if (!button || document.querySelector('dialog.simc-issue-reader')) return;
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
