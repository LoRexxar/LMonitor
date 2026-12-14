const assert = require('node:assert/strict');
const {test} = require('node:test');
const {JSDOM} = require('jsdom');
const {readSource} = require('./vm_harness');

test('reference selection immediately reports loading, preserves GET values and recovers from bfcache', t => {
  const dom = new JSDOM(`<main class="simc-reference"><a data-reference-branch href="?branch=ptr">PTR</a><div id="reference-navigation-status" hidden role="status" aria-live="polite"><strong data-reference-loading-label></strong><p data-reference-loading-detail></p><a data-reference-loading-retry hidden>重新加载</a></div><div class="reference-workbench"><nav data-reference-tabs><a data-reference-tab href="#reference-talents">天赋</a><a data-reference-tab href="#reference-apl">APL</a></nav><section id="reference-talents" data-reference-panel><form method="get"><input name="branch" value="ptr"><input name="spec" value="mage_fire"><input name="profile" value="7"><input type="checkbox" checked name="hero" value="1"><input type="checkbox" checked name="hero" value="2"><select id="reference-talent" name="talent"><option value="10">旧天赋</option><option value="11" selected>新天赋方案</option></select><button type="submit">查看</button></form></section><section id="reference-apl" data-reference-panel></section></div><div id="reference-copy-status"></div></main>`, {runScripts:'outside-only',url:'https://example.test/portal/simc-reference/?spec=mage_fire'});
  t.after(() => dom.window.close());
  const w = dom.window;const timers = new Map();let seq=0;
  w.matchMedia=()=>({matches:false,addEventListener(){}});
  w.setTimeout=fn=>{timers.set(++seq,fn);return seq;};w.clearTimeout=id=>timers.delete(id);
  const form=w.document.querySelector('form');
  form.addEventListener('submit',e=>e.preventDefault());
  form.requestSubmit=()=>form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
  let request;
  w.fetch=(url,options)=>{request={url,options};return new Promise(()=>{});};
  w.eval(readSource('static/portal/js/simc-reference.js'));
  w.document.querySelector('#reference-talent').dispatchEvent(new w.Event('change',{bubbles:true}));
  const status=w.document.querySelector('#reference-navigation-status');
  assert.equal(status.hidden,false);
  assert.match(status.textContent,/正在更新所选配置/);
  assert.equal(w.document.querySelector('.reference-workbench').getAttribute('aria-busy'),'true');
  const values=new w.URLSearchParams(new w.FormData(form));
  assert.deepEqual(values.getAll('hero'),['1','2']);
  assert.equal(values.get('talent'),'11');assert.equal(values.get('profile'),'7');
  for(const fn of [...timers.values()]) fn();
  assert.equal(request.url.searchParams.get('view'),'reference-talents');
  assert.equal(request.url.searchParams.get('branch'),'ptr');
  assert.equal(request.options.headers['X-Simc-Reference'],'workspace');
  for(const fn of [...timers.values()]) fn();
  const retry=status.querySelector('[data-reference-loading-retry]');
  assert.equal(retry.hidden,false);
  const url=new URL(retry.href);
  assert.deepEqual(url.searchParams.getAll('hero'),['1','2']);
  assert.equal(url.searchParams.get('talent'),'11');assert.equal(url.hash,'#reference-talents');
  w.dispatchEvent(new w.PageTransitionEvent('pageshow', {persisted:false}));
  assert.equal(status.hidden,false,'late initial load must not erase pending navigation feedback');
  w.dispatchEvent(new w.PageTransitionEvent('pageshow', {persisted:true}));
  assert.equal(status.hidden,true);
  assert.equal(w.document.querySelector('.reference-workbench').hasAttribute('aria-busy'),false);
  const previous = request;
  w.document.querySelector('[data-reference-branch]').click();
  assert.equal(previous.options.signal.aborted,true);
  assert.equal(request.url.search,'?branch=ptr');
});

test('切到 PTR 装备后同时更新环境、属性、悬浮说明与排行链接', async t => {
  const dom = new JSDOM(`<main class="simc-reference"><div class="simc-module-navigation"><a data-reference-branch href="?branch=ptr&view=reference-equipment">PTR</a></div>
    <div id="reference-navigation-status" hidden><strong data-reference-loading-label></strong><p data-reference-loading-detail></p><a data-reference-loading-retry hidden></a></div>
    <div class="reference-workbench"><section data-reference-panel data-loaded="true" id="reference-equipment">正式服</section></div></main>`,
    {runScripts:'outside-only',url:'https://example.test/portal/simc-reference/?view=reference-equipment'});
  t.after(() => dom.window.close());
  const w = dom.window;
  w.matchMedia = () => ({matches:false,addEventListener(){}});
  w.publishedImageFragment = html => w.document.createRange().createContextualFragment(html);
  w.fetch = async url => ({ok:true, headers:new Headers({'Content-Type':'application/json'}), json:async () => ({
    url:url.href, section:'reference-equipment',
    navigation:'<div class="simc-module-navigation"><nav class="simc-branch-switcher"><a aria-current="page">PTR</a></nav><nav class="simc-module-tabs"><a href="rankings/?branch=ptr">排行</a></nav></div>',
    html:'<section data-reference-panel data-loaded="true" id="reference-equipment"><button class="reference-item" data-wow-item-tooltip="完整说明"><span class="reference-stats">急速 +404</span></button></section>'
  })});
  w.eval(readSource('static/portal/js/simc-reference.js'));
  w.document.querySelector('[data-reference-branch]').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(w.document.querySelector('.simc-branch-switcher [aria-current]').textContent,'PTR');
  assert.match(w.document.querySelector('.simc-module-tabs a').href,/branch=ptr/);
  assert.equal(w.document.querySelector('.reference-stats').textContent,'急速 +404');
  assert.equal(w.document.querySelector('.reference-item').dataset.wowItemTooltip,'完整说明');
  assert.equal(w.location.hash,'#reference-equipment');
});
