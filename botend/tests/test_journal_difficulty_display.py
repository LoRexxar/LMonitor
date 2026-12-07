from copy import deepcopy
import json
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
from types import SimpleNamespace

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TestCase
from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot
from botend.services.wow_item_display import load_item_tooltip_metadata
from botend.services.journal_tooltip import cached_tooltip, tooltip
from botend.portal.adventure_journal import build_loot_projection
from botend.services.journal_loot_snapshot import coordinate


def _ptr_reference_details(status):
    label = '普通难度装等随角色等级缩放' if status == 'scaling' else '所选难度初始装等未确认'
    effects = ['装备：造成 800 点伤害。', '使用：提高急速 20%。']
    reference = {'item_level': 380, 'stats': ['+125 智力', '+90 急速'], 'effects': effects,
                 'lines': ['PTR-2 默认参考装等 380', '+125 智力', '+90 急速', *effects],
                 'note': 'PTR-2 默认变体参考，非此难度初始掉落。'}
    return {'status': status, 'complete': False, 'lines': [label], 'note': '', 'quality': 4,
            'item_level': None, 'stats': [], 'effects': [], 'default_reference': reference}


class JournalDifficultyDisplayTests(TestCase):
    def setUp(self):
        self.season = SeasonMeta.objects.create(season_key='difficulty-test', season_name='Test',
            is_active=True, mplus_zone_id=1, raid_zone_id=2, gear_batch_key='difficulty-batch')
        self.item = WowItemSnapshot.objects.create(item_id=250243, name_zh='测试装备', quality=3,
            catalog_type='equipment', slot_key='head', description_zh='+999 智力\n装备：旧效果')
        self.request = dict(item_id=self.item.item_id, difficulty_id=1, item_context=1,
            instance_id=1304, difficulty_rule_build='12.1.0.69587', data_branch='retail',
            allow_default_variant=True, default_variant_order='lowest')
        self.legacy = self.variant('legacy', 292, 9, 3, strict=False)
        self.normal = self.variant('normal', 240, 10, 3)
        self.heroic = self.variant('heroic', 260, 20, 4, difficulty=2)

    def variant(self, key, level, stat, quality, strict=True, difficulty=1):
        metadata = {'difficulty_drop': dict(schema=1, difficulty_id=difficulty, item_context=difficulty,
            instance_id=1304, rule_build='12.1.0.69587', quality=quality, provider='wago',
            bonus_ids=[100 + difficulty])} if strict else {}
        if strict:
            metadata['tooltip_source'] = {'provider': 'wowhead',
                'url': f'https://nether.wowhead.com/tooltip/item/{self.item.item_id}?bonus={100 + difficulty}',
                'game_build': ''}
        return WowItemVariantSnapshot.objects.create(item=self.item, season=self.season,
            batch_key=self.season.gear_batch_key, variant_key=key, variant_type='drop_equipment',
            item_level=level, bonus_ids=[100 + difficulty], stats_json={'intellect': stat},
            effects_json=[f'装备：产生 {stat} 点效果'], metadata=metadata, data_branch='retail')

    def read(self, **changes):
        return load_item_tooltip_metadata([{**self.request, **changes}])[0]

    def test_exact_difficulty_projects_same_variant_and_keeps_legacy_default(self):
        for difficulty, variant, quality in [(1, self.normal, 3), (2, self.heroic, 4)]:
            result = self.read(difficulty_id=difficulty, item_context=difficulty)
            self.assertEqual((result['variant_id'], result['item_level'], result['quality']),
                (variant.pk, variant.item_level, quality))
            self.assertEqual(result['stats'], variant.stats_json)
            self.assertIn(str(variant.item_level), result['tooltip'])
            self.assertNotIn('999', result['tooltip'])
            shown = cached_tooltip('item', self.item.item_id, difficulty, '12.1.0.69587',
                instance_id=1304, item_context=difficulty, data_branch='retail')
            self.assertEqual((shown['item_level'], shown['quality']), (variant.item_level, quality))
            self.assertNotIn('参考装等', shown['note'])
            self.assertIn('未记录客户端构建', shown['note'])
        legacy = load_item_tooltip_metadata([dict(item_id=self.item.item_id,
            allow_default_variant=True, default_variant_order='lowest')])[0]
        self.assertEqual(legacy['variant_id'], self.legacy.pk)

    def test_journal_variant_cannot_change_ordinary_unique_branch_inference(self):
        WowItemVariantSnapshot.objects.filter(item=self.item).exclude(pk=self.legacy.pk).delete()
        self.legacy.data_branch = 'ptr'
        self.legacy.save(update_fields=['data_branch'])
        request = dict(item_id=self.item.item_id, allow_default_variant=True, default_variant_order='lowest')
        before = load_item_tooltip_metadata([request])[0]
        self.assertEqual(before['variant_id'], self.legacy.pk)
        self.variant('retail-journal-added', 214, 10, 3)
        after = load_item_tooltip_metadata([request])[0]
        self.assertEqual(after['variant_id'], self.legacy.pk)
        self.assertEqual((after['stats'], after['item_level']), (before['stats'], before['item_level']))

    def test_unassociated_or_invalid_facts_fail_closed(self):
        for changes in [dict(difficulty_id=23), dict(item_context=7), dict(instance_id=9),
                        dict(difficulty_rule_build='other'), dict(difficulty_id=True), dict(data_branch='ptr')]:
            result = self.read(**changes)
            self.assertIsNone(result['variant_id'])
            self.assertFalse(result['tooltip_complete'])
            self.assertIsNone(result['item_level'])
        original = deepcopy(self.normal.metadata)
        for field, value in [('provider', 'wowhead'), ('schema', True), ('quality', True), ('bonus_ids', [999])]:
            self.normal.metadata = deepcopy(original)
            self.normal.metadata['difficulty_drop'][field] = value
            self.normal.save(update_fields=['metadata'])
            self.assertIsNone(self.read()['variant_id'])
        with patch('botend.services.journal_tooltip.requests.Session', side_effect=AssertionError('network')):
            result = tooltip('item', self.item.item_id, 1, '12.1.0.69587', instance_id=1304, item_context=1)
        self.assertEqual(result['status'], 'unresolved')
        self.assertFalse(result['complete'])
        self.assertEqual(result['stats'], [])

    def test_strict_branch_cannot_be_spoofed_or_inferred(self):
        self.normal.metadata['data_branch'] = 'ptr'
        self.normal.save(update_fields=['metadata'])
        self.assertIsNone(self.read(data_branch='ptr')['variant_id'])
        self.assertIsNone(self.read(data_branch='retail')['variant_id'])
        self.normal.data_branch = 'ptr'
        self.normal.save(update_fields=['data_branch'])
        self.legacy.delete()
        self.heroic.delete()
        self.assertIsNone(self.read(data_branch='')['variant_id'])
        self.assertEqual(self.read(data_branch='ptr')['variant_id'], self.normal.pk)
        self.assertIsNone(self.read(data_branch='beta')['variant_id'])

    def test_context_zero_is_typed_and_rule_build_is_not_attribute_build(self):
        self.normal.metadata['difficulty_drop']['item_context'] = 0
        self.normal.save(update_fields=['metadata'])
        result = self.read(item_context=0)
        self.assertEqual(result['variant_id'], self.normal.pk)
        self.assertEqual(result['stats_game_build'], '')
        self.assertIsNone(self.read(item_context=False)['variant_id'])

    def test_english_misc_without_variants_is_non_equipment_without_network(self):
        WowItemVariantSnapshot.objects.filter(item=self.item).delete()
        self.item.name_zh = ''
        self.item.name = 'English Toy'
        self.item.catalog_type = 'misc'
        self.item.save()
        with patch('botend.services.journal_tooltip.requests.Session', side_effect=AssertionError('network')):
            shown = tooltip('item', self.item.item_id, 1, '12.1.0.69587',
                instance_id=1304, item_context=1, data_branch='retail')
        self.assertEqual(shown['status'], 'not_equipment')
        self.assertEqual(shown['name'], 'English Toy')
        self.item.refresh_from_db()
        self.assertEqual(self.item.name_zh, '')

    def test_unresolved_quality_is_not_base_quality(self):
        result = self.read(difficulty_id=23)
        self.assertIsNone(result['quality'])
        self.assertIsNone(result['difficulty_quality'])
        self.assertEqual(result['base_quality'], 3)
        shown = cached_tooltip('item', self.item.item_id, 23, '12.1.0.69587',
            instance_id=1304, item_context=23, data_branch='retail')
        self.assertIsNone(shown['quality'])

    def test_verified_ptr_and_beta_source_labels_do_not_need_preview_marker(self):
        for branch, label in [('ptr', 'PTR'), ('beta', 'Beta'), ('retail', '正式服')]:
            self.normal.data_branch = branch
            self.normal.metadata['data_branch'] = branch
            self.normal.save(update_fields=['data_branch', 'metadata'])
            shown = cached_tooltip('item', self.item.item_id, 1, '12.1.0.69587',
                instance_id=1304, item_context=1, data_branch=branch)
            self.assertEqual(shown['status'], 'complete')
            self.assertIn('Wowhead ' + label, shown['note'])
            self.assertIn('未记录客户端构建', shown['note'])

    def test_two_legal_branches_select_only_exact_row_branch(self):
        ptr = self.variant('ptr-normal', 245, 15, 4)
        ptr.data_branch = 'ptr'
        ptr.metadata['data_branch'] = 'ptr'
        ptr.save(update_fields=['data_branch', 'metadata'])
        self.assertEqual(self.read(data_branch='retail')['variant_id'], self.normal.pk)
        self.assertEqual(self.read(data_branch='ptr')['variant_id'], ptr.pk)

    def test_unknown_quality_template_is_neutral_not_gray_or_base_blue(self):
        from django.template.loader import render_to_string
        drop = dict(item_id=self.item.item_id, name='old', slot=1, quality=3, faction='',
            display_season_id=0, condition_id=0, difficulty_ids=[1], icon=0,
            allowable_classes=-1, inventory_type=1, item_class_id=4, item_subclass_id=1)
        owner = SimpleNamespace(journal_id=1, name='Boss', payload={'loot': [drop]})
        release = SimpleNamespace(manifest={'catalog': {'difficulties': [dict(id=1, context=1)]}})
        projection = build_loot_projection(release, 1304, [owner], 1, dict(key='retail', build='other'))
        row = {**projection['loot'][0], 'visible': True}
        self.assertIsNone(row['quality'])
        html = render_to_string('portal/adventure_journal_detail.html', {
            'tab': 'loot', 'loot_catalog': [row], 'loot': [row], 'instance': {'id': 1304},
            'difficulty': 1, 'source': {'build': 'other'},
        })
        self.assertIn('journal-loot-title quality-unknown', html)
        self.assertIn('data-wow-item-tooltip-quality=""', html)
        self.assertNotIn('quality-None', html)
        self.assertNotIn('journal-loot-title quality-3', html)
        self.assertNotIn('journal-loot-title quality-0', html)

    def test_conflicting_matching_variants_are_not_arbitrarily_selected(self):
        self.variant('conflict', 241, 11, 3)
        self.assertIsNone(self.read()['variant_id'])

    def test_projection_threads_catalog_context_and_quality(self):
        drop = dict(item_id=self.item.item_id, name='old', slot=1, quality=3, faction='',
            display_season_id=0, condition_id=0, difficulty_ids=[1, 2], icon=0,
            allowable_classes=-1, inventory_type=1, item_class_id=4, item_subclass_id=1)
        owner = SimpleNamespace(journal_id=1, name='Boss', payload={'loot': [drop]})
        release = SimpleNamespace(manifest={'catalog': {'difficulties': [dict(id=1, context=1), dict(id=2, context=2)]}})
        for difficulty, quality in [(1, 3), (2, 4)]:
            projection = build_loot_projection(release, 1304, [owner], difficulty,
                dict(key='retail', build='12.1.0.69587'))
            self.assertEqual(projection['loot'][0]['quality'], quality)
            self.assertEqual(projection['loot'][0]['details']['quality'], quality)
            from django.template.loader import render_to_string
            row = {**projection['loot'][0], 'visible': True}
            html = render_to_string('portal/adventure_journal_detail.html', {
                'tab': 'loot', 'loot_catalog': [row], 'loot': [row], 'instance': {'id': 1304},
                'difficulty': difficulty, 'source': {'build': '12.1.0.69587'},
            })
            self.assertIn(f'data-wow-item-tooltip-quality="{quality}"', html)
            self.assertIn(f'journal-loot-title quality-{quality}', html)
            self.assertNotIn('正在加载属性', html)
        self.assertEqual(coordinate(1, 1304, 1, {})['schema'], 2)

    def test_endpoint_reads_exact_snapshot_context_without_network(self):
        import json
        from django.test import RequestFactory
        from botend.portal.adventure_journal import PortalAdventureJournalTooltipView
        data = {'instance': {'difficulty_ids': [1, 2], 'source': {'key': 'retail', 'build': '12.1.0.69587'}},
                'loot_versions': {'2': 'unit'}, 'references': {'2': {str(self.item.item_id): [{'id': 1, 'name': 'Boss'}]}}}
        index = {'release': {'id': 3}, 'difficulties': [{'id': 2, 'context': 2}]}
        with patch('botend.services.journal_loot_snapshot.read_loot_projection', return_value={'snapshot': {'state': 'building'}}), \
                patch('botend.portal.adventure_journal.journal_files.read_index', return_value=index), \
                patch('botend.portal.adventure_journal.journal_files.read_instance', return_value=data), \
                patch('botend.portal.adventure_journal.journal_files.select_boss', return_value=([], {'id': 1})), \
                patch('botend.services.journal_tooltip.requests.Session', side_effect=AssertionError('network')):
            response = PortalAdventureJournalTooltipView.as_view()(
                RequestFactory().get('/', {'difficulty': 2}), instance_id=1304, kind='item', entry_id=self.item.item_id)
        shown = json.loads(response.content)
        self.assertEqual((shown['item_level'], shown['quality']), (260, 4))

    def test_effect_column_contains_only_effect_lines(self):
        from bs4 import BeautifulSoup
        from django.template.loader import render_to_string
        rows = [dict(item_id=n, description='背景文字', details=dict(status=status, effects=effects,
                    note='90级角色的初始掉落；非升级途中装等。'))
                for n, (status, effects) in enumerate([('complete', []), ('partial', ['装备：测试效果。']),
                                                       ('scaling', []), ('not_equipment', []), ('', [])], 1)]
        rows[2]['details']['default_reference'] = {'lines': ['参考装等 38']}
        context = {'tab': 'loot', 'loot_catalog': rows, 'instance': {'id': 1}, 'source': {'build': 'test'}}
        html = render_to_string('portal/adventure_journal_detail.html', context)
        cells = BeautifulSoup(html, 'html.parser').select('[data-item-effects]')
        self.assertEqual([cell.get_text(strip=True) for cell in cells], ['', '装备：测试效果。', '', '', ''])

    def test_unconfirmed_ptr_details_show_reference_without_claiming_exact_stats(self):
        from bs4 import BeautifulSoup
        from django.template.loader import render_to_string

        for status in ('scaling', 'unconfirmed'):
            with self.subTest(status=status):
                details = _ptr_reference_details(status)
                reference = details['default_reference']
                row = {'item_id': 60, 'name': '测试饰品', 'visible': True, 'details': details}
                html = render_to_string('portal/adventure_journal_detail.html', {
                    'tab': 'loot', 'loot_catalog': [row], 'instance': {'id': 1},
                    'source': {'key': 'ptr', 'label': '12.2 PTR', 'build': '12.2.0.71269'}})
                dom = BeautifulSoup(html, 'html.parser')
                stats = dom.select_one('[data-item-stats]')
                self.assertIsNone(stats.select_one('details'))
                self.assertEqual(stats.select_one('.journal-status-pill').get_text(strip=True), details['lines'][0])
                self.assertEqual(stats.select_one('strong').get_text(strip=True), '参考装等 380（PTR-2 默认）')
                self.assertEqual([span.text for span in stats.select('.journal-ref-stats span')], reference['stats'])
                self.assertEqual([p.text for p in dom.select('[data-item-effects] p')], reference['effects'])
                tips = dom.select_one('[data-wow-item-tooltip]')['data-wow-item-tooltip'].splitlines()
                self.assertEqual(tips, [*details['lines'], *reference['lines'], reference['note']])
                self.assertEqual((details['complete'], details['item_level'], details['stats'], details['effects']),
                                 (False, None, [], []))

    def test_lazy_javascript_applies_quality_and_stops_on_unresolved(self):
        import subprocess
        from pathlib import Path
        from django.conf import settings
        script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
class Node {
  constructor(classes='') { this.dataset={}; this.hidden=false; this.children=[]; this.textContent='';
    this.classList=new Set(classes.split(' ').filter(Boolean));
    this.classList.remove=this.classList.delete.bind(this.classList); }
  querySelectorAll() {return [];}
  replaceChildren(...children) {this.children=children;}
  append(child) {this.children.push(child);}
  addEventListener() {}
}
(async () => {
  for (const data of [{quality:4, complete:true, item_level:260, stats:['+20 智力'], effects:[], lines:['测试装备']},
                     {quality:null, complete:false, status:'unresolved', note:'此难度未知', lines:['测试装备']},
                     ...JSON.parse(process.argv[2])]) {
    const stats=new Node(), effects=new Node(), link=new Node(), symbol=new Node('quality-3'), title=new Node('quality-3');
    const row=new Node(); row.dataset={lootId:'250243',detailsLoaded:'false'};
    row.querySelector=s=>({'[data-item-stats]':stats,'[data-item-effects]':effects,
      '.journal-loot-link':link,'.journal-loot-symbol':symbol,'.journal-loot-title':title}[s] || null);
    let count=0;
    const document={body:{dataset:{journalInstance:'1304',journalDifficulty:'2'}},
      querySelector:s=>s==='.journal-loot-table' ? {} : null,
      querySelectorAll:s=>s==='[data-loot-id][data-details-loaded="false"]' && row.dataset.detailsLoaded==='false' ? [row] : [],
      getElementById:()=>null, addEventListener:()=>{}, createElement:()=>new Node()};
    const context={document, window:{}, AbortSignal, sessionStorage:{getItem:()=>null,removeItem:()=>{}},
      fetch:async()=>{count++;return {ok:true,json:async()=>data};}, console};
    vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(count,1);
    assert.equal(effects.textContent,'');
    const reference=data.default_reference;
    assert.deepEqual(effects.children.map(line=>line.textContent),reference?.effects || data.effects || []);
    const quality = data.quality === null ? 'unknown' : String(data.quality);
    assert(title.classList.has(`quality-${quality}`));
    assert(symbol.classList.has(`quality-${quality}`));
    assert.equal(link.dataset.wowItemTooltipQuality, data.quality === null ? '' : quality);
    if (data.quality === null) assert(!title.classList.has('quality-3'));
    assert.equal(row.dataset.detailsLoaded,data.complete ? 'true' : data.status);
    if (data.status==='unresolved') assert.equal(stats.textContent,'此难度装等与属性未知');
    if (reference) {
      assert.equal(stats.children[0].textContent,data.lines[0]);
      assert.match(stats.children[1].children[0].textContent,/参考装等 380/);
      assert.deepEqual(stats.children[1].children[1].children.map(node=>node.textContent),reference.stats);
      assert.equal(link.dataset.wowItemTooltip,[...data.lines,...reference.lines,reference.note].join('\n'));
    }
  }
})().catch(error=>{console.error(error);process.exit(1)});
'''
        references = json.dumps([_ptr_reference_details(status) for status in ('scaling', 'unconfirmed')])
        result = subprocess.run(['node', '-e', script, str(Path(settings.BASE_DIR) / 'static/portal/js/adventure-journal.js'), references],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class JournalDropBrowserTests(StaticLiveServerTestCase):
    def test_edge_switches_boss_and_displays_ptr_reference(self):
        try:
            from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
        except ImportError:
            self.skipTest('需要 Playwright')

        bosses = [{'id': 30, 'name': '测试首领', 'difficulty_ids': [1]},
                  {'id': 31, 'name': '第二首领', 'difficulty_ids': [1]}]
        source = {'key': 'ptr', 'label': '12.2 PTR', 'build': '12.2.0.71269'}
        instance = {'id': 1221197, 'name': '奥达曼', 'kind': 'dungeon', 'kind_label': '地下城',
                    'difficulty_ids': [1], 'source': source}
        index = {'release': {'id': 12}, 'difficulties': [{'id': 1, 'name': '普通'}]}
        data = {'instance': instance, 'bosses': bosses, 'loot_versions': {'1': 'fixture'}}
        projection = {'snapshot': {'state': 'ready'}, 'loot_total': 2, 'loot': [
            {'item_id': ident, 'name': name, 'quality': 4, 'slot': 12, 'slot_name': '饰品',
             'item_type': 'slot:12', 'type_name': '饰品', 'filter_classes': [1], 'filter_specs': [71],
             'search_names': [name], 'sources': owners, 'details': _ptr_reference_details(status)}
            for ident, name, owners, status in [(60, '共享饰品', bosses, 'scaling'),
                                                (61, '专属饰品', bosses[1:], 'unconfirmed')]
        ]}

        def skills(_index, _data, boss, _difficulty):
            return {'boss': boss, 'roles': [], 'sections': []}

        with (patch('botend.portal.adventure_journal.journal_files.read_index', return_value=index),
              patch('botend.portal.adventure_journal.journal_files.read_instance', return_value=data),
              patch('botend.portal.adventure_journal.journal_files.read_skills', side_effect=skills),
              patch('botend.services.journal_loot_snapshot.read_loot_projection', return_value=projection),
              sync_playwright() as pw):
            try:
                browser = pw.chromium.launch(channel='msedge')
            except PlaywrightError as exc:
                if 'distribution' not in str(exc) and 'Executable doesn' not in str(exc):
                    raise
                self.skipTest('本机未安装 Edge')
            with browser:
                for theme in ('light', 'dark'):
                    for width in (1280, 375, 320):
                        with self.subTest(theme=theme, width=width):
                            mobile = width < 500
                            page = browser.new_page(viewport={'width': width, 'height': 850},
                                                    is_mobile=mobile, has_touch=mobile)
                            try:
                                page.add_init_script(f'localStorage.setItem("lmonitor-portal-theme", "{theme}");')
                                self.exercise_edge(page, expect, mobile, width, theme)
                            finally:
                                page.close()

    def exercise_edge(self, page, expect, mobile, width, theme):
        errors, requests = [], []
        page.on('pageerror', lambda error: errors.append(error.stack or str(error)))
        page.on('request', lambda request: requests.append(request.url))
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(self.live_server_url + '/')
                   else route.fulfill(status=204))
        page.goto(self.live_server_url + '/portal/adventure-journal/1221197/?tab=skills&boss=30&difficulty=1&role=tank')
        if theme == 'dark':
            expect(page.locator('html.portal-theme-dark')).to_have_count(1)
        else:
            expect(page.locator('html.portal-theme-dark')).to_have_count(0)

        def activate(locator):
            locator.tap() if mobile else locator.click()

        def check_width():
            self.assertLessEqual(page.evaluate('Math.max(document.body.scrollWidth, document.documentElement.scrollWidth)'), width)

        check_width()
        activate(page.get_by_role('link', name='本首领掉落 1'))
        page.locator('.journal-boss-pills').wait_for()
        page.evaluate('window.journalDocument = true')
        before_switch = len([url for url in requests if '/portal/adventure-journal/1221197/' in url])
        sidebar = page.locator('.journal-sidebar')
        pills = page.locator('.journal-boss-pills')
        select = page.locator('select[name="loot_boss"]')
        skills_tab = page.locator('[data-journal-skills-tab]')
        visible_rows = page.locator('[data-loot-id]:visible')

        def check_boss(ident, name, count):
            expect(page.locator('[data-loot-heading]')).to_have_text(f'{name} · 首领掉落' if ident else '副本掉落')
            expect(visible_rows).to_have_count(count)
            expect(page.locator('[data-loot-tab-count]')).to_have_text(str(count))
            expect(select).to_have_value(ident)
            selector = f'[data-loot-boss-trigger="{ident}"]'
            expect(sidebar.locator(selector)).to_have_attribute('aria-current', 'page')
            expect(pills.locator(selector)).to_have_attribute('aria-pressed', 'true')
            params = parse_qs(urlsplit(page.url).query)
            self.assertEqual(params.get('loot_boss', ['']), [ident])
            self.assertEqual(params['difficulty'], ['1'])
            back = parse_qs(urlsplit(skills_tab.get_attribute('href')).query)
            self.assertEqual((back['boss'], back['role']), ([ident or '30'], ['tank']))
            expect(skills_tab).to_have_text(f'查看「{name}」战斗指南' if ident else '首领战斗指南')
            check_width()

        check_boss('30', '测试首领', 1)
        page.locator('[name="loot_q"]').fill('饰品')
        activate(sidebar.locator('[data-loot-boss-trigger="31"]'))
        check_boss('31', '第二首领', 2)
        self.assertEqual(parse_qs(urlsplit(skills_tab.get_attribute('href')).query)['loot_q'], ['饰品'])
        for item_id in (60, 61):
            row = page.locator(f'[data-loot-id="{item_id}"]')
            expect(row.locator('.journal-ref-stats')).to_contain_text('参考装等 380（PTR-2 默认）')
            expect(row.locator('[data-item-stats]')).to_contain_text('+125 智力')
            expect(row.locator('[data-item-effects] strong').first).to_have_text('800')
            link = row.locator('.journal-loot-link')
            if not mobile:
                link.hover()
                expect(page.locator('#wow-item-tooltip')).to_contain_text('使用：提高急速 20%')
            activate(link)
            tooltip = page.get_by_role('dialog')
            expect(tooltip).to_contain_text('+90 急速')
            expect(tooltip).to_contain_text('使用：提高急速 20%')
            expect(tooltip).to_contain_text('非此难度初始掉落')
            activate(tooltip.get_by_role('button', name='关闭详情'))

        activate(page.locator('[data-loot-id="60"] .journal-drop-source-btn[data-loot-boss-trigger="30"]'))
        check_boss('30', '测试首领', 1)
        activate(pills.locator('[data-loot-boss-trigger="31"]'))
        check_boss('31', '第二首领', 2)
        activate(sidebar.locator('[data-loot-boss-trigger=""]'))
        check_boss('', '', 2)
        select.select_option('31')
        check_boss('31', '第二首领', 2)
        self.assertTrue(page.evaluate('window.journalDocument'))
        self.assertEqual(len([url for url in requests if '/portal/adventure-journal/1221197/' in url]), before_switch)
        activate(skills_tab)
        expect(page.locator('.journal-boss-heading h2')).to_have_text('第二首领')
        self.assertEqual(errors, [])
