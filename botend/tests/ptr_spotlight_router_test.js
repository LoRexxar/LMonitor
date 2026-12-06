const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {JSDOM} = require('jsdom');

// Exercise the real submenu click path with a deliberately delayed bundle.
test('a cold PTR deep link mounts only the active panel and keeps its edit target in history', async t => {
    const sections = ['ptr-spotlight-settings', 'ptr-spotlight-news', 'ptr-spotlight-tools'];
    const initial = `?section=${sections[1]}&ptr_target=new%3Anews`;
    const dom = new JSDOM(`<li class="nav-item has-submenu" data-controller-url="/editor.js"><a></a><ul class="submenu">
        ${sections.map(id => `<li class="submenu-item" data-dashboard-section="${id}"><a href="?section=${id}"></a></li>`).join('')}
        </ul></li>${sections.map(id => `<section id="${id}" class="content-section"></section>`).join('')}`,
        {url: 'https://example.org/dashboard/' + initial, runScripts: 'outside-only'});
    const win = dom.window, doc = win.document;
    t.after(() => win.close());
    await new Promise(resolve => win.addEventListener('load', resolve, {once:true}));
    for (const script of ['sidebar', 'main']) win.eval(readFileSync(require.resolve(`../../static/dashboard/js/${script}.js`), 'utf8'));
    win.requestAnimationFrame = callback => callback();
    win.initNavigation();
    win.addEventListener('popstate', win.activateDashboardLocation);
    assert.equal(doc.querySelectorAll('script[src]').length, 0);
    win.activateDashboardLocation();
    assert.equal(win.location.search, initial);
    assert.equal(win.history.length, 1);
    doc.querySelector(`[data-dashboard-section="${sections[2]}"] a`).click();
    assert.equal(win.location.search, `?section=${sections[2]}`);
    const bundles = doc.querySelectorAll('script[src="/editor.js"]');
    assert.equal(bundles.length, 1);
    const mounts = [];
    win.loadPtrSpotlight = id => mounts.push([id, doc.querySelector('.content-section.active').id]);
    bundles[0].dispatchEvent(new win.Event('load'));
    assert.deepEqual(mounts, [[sections[2], sections[2]]]);
    for (const move of ['back', 'forward']) {
        const restored = new Promise(resolve => win.addEventListener('popstate', resolve, {once:true}));
        win.history[move]();
        await restored;
        assert.equal(win.location.search, move === 'back' ? initial : `?section=${sections[2]}`);
    }
    assert.equal(win.history.length, 2);
    assert.deepEqual(mounts, [sections[2], sections[1], sections[2]].map(id => [id, id]));
});
