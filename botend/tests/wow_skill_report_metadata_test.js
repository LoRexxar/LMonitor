const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../..');
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/hotfix_relation_display.json'), 'utf8'));
const script = fs.readFileSync(path.join(root, 'static/portal/js/wow-skill-report-metadata.js'), 'utf8');

test('relation rendering preserves frozen changes without repeated empty placeholders', async t => {
  for (const mode of ['unresolved', 'mixed', 'resolved']) {
    await t.test(mode, async t => {
      const payload = structuredClone(fixture.metadata);
      // Synthetic positive/partial variants of the same frozen source coordinates.
      if (mode !== 'unresolved') payload.spells['428076'].effects.forEach((effect, i) => {
        if (mode === 'resolved' || i === 0) {
          effect.targets = [{id: 999001, name: 'Test A & B < C', url: 'https://example.test/spell/999001', icon_url: ''}];
          effect.resolved = true;
        }
      });
      const dom = new JSDOM(`<main class="skill-report" data-report-branch="wow" data-skill-report-metadata="/metadata/">${fixture.html}</main><input id="spellFilter">`, {url: 'https://example.test/', runScripts: 'outside-only'});
      t.after(() => dom.window.close());
      const w = dom.window, doc = w.document;
      await new Promise(resolve => w.addEventListener('load', resolve, {once: true}));
      const originalRows = [...doc.querySelectorAll('.impact-row')].map(row => row.outerHTML);
      const originalTitle = doc.querySelector('.spell-title').textContent;
      const requests = [];
      w.fetch = async url => { requests.push(url); return {ok: true, json: async () => payload}; };
      const ready = new Promise(resolve => doc.getElementById('spellFilter').addEventListener('input', resolve, {once: true}));
      w.eval(script);
      await Promise.race([ready, new Promise((_, reject) => {const timer=setTimeout(() => reject(new Error('metadata did not render')), 1500); timer.unref();})]);
      assert.deepEqual(requests, ['/metadata/']);
      assert.equal(doc.body.textContent.includes('字段事实见本卡片下方'), false);
      assert.equal(doc.body.textContent.includes('关联技能待解析'), false);
      const notices = doc.querySelectorAll('.spell-relation-status');
      const groups = doc.querySelectorAll('.spell-affected-skills');
      if (mode === 'unresolved') {
        assert.equal(doc.querySelector('.spell-title').textContent, originalTitle);
        assert.equal(groups.length, 0);
        assert.equal(notices.length, 1);
        assert.match(notices[0].textContent, /尚未核实/);
        assert.equal(doc.querySelector('.spell-title-row a').href, 'https://www.wowhead.com/spell=428076');
      } else {
        assert.equal(groups.length, mode === 'resolved' ? 4 : 1);
        assert.equal(notices.length, mode === 'resolved' ? 0 : 1);
        assert.equal(doc.querySelector('.spell-title').textContent, 'Test A & B < C');
        assert.equal(doc.querySelector('.spell-title c'), null);
      }
      const sourceBlock = doc.querySelector('.impact-block');
      assert.deepEqual([...sourceBlock.querySelectorAll('.impact-row')].map(row => row.outerHTML), originalRows);
      assert.equal(Boolean(sourceBlock.closest('details.source-facts')), mode === 'resolved');
      if (mode !== 'resolved') {
        assert.equal(doc.querySelectorAll('.impact-row').length, 4);
        assert.equal(sourceBlock.closest('details'), null);
      } else {
        for (const group of groups) {
          const rows = group.querySelectorAll('.impact-row');
          assert.equal(rows.length, 1);
          assert.ok(group.textContent.includes(rows[0].dataset.sourceBuild));
          assert.ok(group.textContent.includes(rows[0].dataset.sourcePush));
        }
      }
    });
  }
});

test('duplicated spell cards show only the matching DB2 build and push fields', async t => {
  function card(suffix, build, push, before) {
    return `<article class="spell" id="spell-42${suffix}" data-spell-id="42" data-hotfix-effect-fields>
      <header class="spell-head"><div class="spell-title-row"><strong class="spell-title">Adjust</strong>
        <a href="https://example.test/">Source</a></div></header>
      <details class="tech-details"><table><thead><tr><th>字段</th><th>比较值</th><th>新值</th></tr></thead>
        <tbody><tr data-effect-index="0" data-source-build="${build}" data-source-push="${push}">
          <th><small class="impact-evidence">效果(#0)</small>EffectBasePointsF</th>
          <td><del>${before}</del></td><td><ins>50</ins></td>
        </tr></tbody></table></details></article>`;
  }
  const dom = new JSDOM(`<main data-report-branch="wowxptr" data-skill-report-metadata="/metadata/">
    ${card('', '12.2.0.71371', 114948, 100)}
    ${card('-view-2', '12.2.0.71330', 114951, 75)}
    <input id="spellFilter"></main>`, {url: 'https://example.test/', runScripts: 'outside-only'});
  t.after(() => dom.window.close());
  const {window: w} = dom;
  const effects = [['12.2.0.71371', 114948, 'First'], ['12.2.0.71330', 114951, 'Second']]
    .map(([source_build, push_id, name]) => ({
      index: 0, source_build, push_id, targets: [{id: push_id, name, url: 'https://example.test/spell'}]
    }));
  w.fetch = async () => ({ok: true, json: async () => ({spells: {'42': {effects, url: 'https://example.test/42'}}})});
  const ready = new Promise(resolve => w.document.getElementById('spellFilter').addEventListener('input', resolve, {once: true}));
  w.eval(script);
  await ready;
  const cards = [...w.document.querySelectorAll('article.spell')];
  assert.deepEqual(cards.map(card => card.querySelector('.spell-title').textContent), ['First', 'Second']);
  assert.deepEqual(cards.map(card => card.querySelector('.spell-effect-change tbody del').textContent), ['100', '75']);
  assert.deepEqual(cards.map(card => card.querySelector('.spell-effect-change tbody tr').dataset.sourcePush),
    ['114948', '114951']);
  assert.doesNotMatch(w.document.body.textContent, /未保存本效果/);
});
