import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.models import WowSkillDiffReport
from botend.portal.views import _extract_portal_report_embedded_html
from botend.services import wago_skill_diff_presenter as presenter


OLD, NEW = '12.2.0.71269', '12.2.0.71330'


def diff(table, **fields):
    return {table: [{'action': 'changed', 'meta': {'Effect': '2'}, 'fields': [
        {'field': field, 'before': values[0], 'after': values[1]} for field, values in fields.items()
    ]}]}


def report_sample():
    fixtures = {
        1322276: ('Warrior Arms 12.2 Class Set 2pc', 1, diff('spell', Description_lang=('old', 'new')),
                  ('巨人打击施加虚空灼烧，造成 $1325806s1 伤害。', '巨人打击施加虚空灼烧，造成 $1325806s1 伤害。')),
        1322277: ('Warrior Arms 12.2 Class Set 4pc', 1, diff('spelleffect', EffectBasePointsF=('26', '30')), ('', '')),
        1325806: ('Void Detonation', 1, diff('spelleffect', BonusCoefficientFromAP=('2.79999995232', '2')), ('', '')),
        1325582: ('Void Orb', 1, diff('spellinterrupts', AuraInterruptFlags_0=('1024', '4096')), ('', '')),
        1322264: ('Shaman Elemental 12.2 Class Set 4pc', 7, diff('spelleffect', BonusCoefficientFromAP=('0.6', '0.7')), ('', '')),
        1320001: ('Paladin Holy 12.2 Class Set 2pc', 2, diff('spelleffect', PvpMultiplier=('1', '0.5')), ('', '')),
        1320002: ('Demon Hunter Devourer 12.2 Class Set 2pc', 12, diff('spelleffect', PvpMultiplier=('1', '0.60000002384')), ('', '')),
        1320003: ('[DNT] Internal', 6, diff('spelleffect', EffectBasePointsF=('1', '3')), ('', '')),
        1064: ('治疗链', 7, diff('spellpower', PowerCostPct=('2.075', '2.076')), ('', '')),
        27243: ('腐蚀之种', 9, diff('spelleffect', EffectBonusCoefficient=('8.39552021027', '5.03731012344')), ('', '')),
        5100: ('暗影试验', 5, {**diff('spellmisc', SchoolMask=('124', '32')),
                             **diff('spellauraoptions', ProcCategoryRecovery=('0', '500'))}, ('', '')),
    }
    changes, sources = {}, {}
    for sid, (name, cls, fields, raw) in fixtures.items():
        changes[sid] = {'diffs': fields}
        sources[sid] = {'name': name, 'english': name, 'classes': {cls}, 'icon': '',
                        'descriptions': raw, 'tooltip': (*raw, True, True)}
    return changes, sources


def render_sample(changes=None, sources=None, **overrides):
    if changes is None:
        changes, sources = report_sample()

    def render_text(sid, before, after, *_):
        return before.replace('$1325806s1', '280% 攻击强度'), after.replace('$1325806s1', '200% 攻击强度')

    options = dict(spell_changes=changes, spell_sources=sources, spell_to_specs={27243: {265}},
                   spec_to_class={265: 9}, spec_meta={265: {'name': 'Affliction'}},
                   branch='wowxptr', version_from=OLD, version_to=NEW, render_text=render_text,
                   allow_ai_translate=False)
    return presenter.present_report(**{**options, **overrides})


class WagoSkillDiffPresentationTests(SimpleTestCase):
    def test_clean_player_sections_with_real_build_sample(self):
        document, stats = render_sample()
        soup = BeautifulSoup(document, 'html.parser')
        sets = soup.select_one('[data-section=tier-set]')
        for sid in (1322276, 1322277, 1322264):
            self.assertIsNotNone(sets.select_one(f'#spell-{sid}'))
        arms = sets.select_one('#spell-1322276')
        self.assertIn('武器战士 12.2 职业套装 2件', arms.get_text(' ', strip=True))
        self.assertIn('伤害降低 29%', arms.select_one('.comparison').get_text(' ', strip=True))
        self.assertIn('副法术 #1325806', arms.details.get_text(' ', strip=True))
        self.assertEqual(arms.select_one('.tooltip-text .diff-old').text, '280% 攻击强度')
        self.assertEqual(arms.select_one('.tooltip-text .diff-new').text, '200% 攻击强度')
        self.assertNotIn('本次热修来源事实', soup.get_text())
        for sid in (1325806, 1320003, 1064):
            self.assertIsNone(soup.select_one(f'#spell-{sid}'))
        pvp = soup.select_one('[data-section=pvp]')
        self.assertIn('神圣圣骑士', pvp.select_one('#spell-1320001').get_text())
        self.assertIn('噬灭恶魔猎手', pvp.select_one('#spell-1320002').get_text())
        self.assertIn('-50%', pvp.get_text())
        self.assertIn('-40%', pvp.get_text())
        minor = soup.select_one('.minor-section')
        self.assertFalse(minor.has_attr('open'))
        self.assertIsNotNone(minor.select_one('#spell-1325582'))
        self.assertIn('伤害降低 40%', soup.select_one('#spell-27243').get_text(' ', strip=True))
        self.assertIn('840% 法术强度', soup.select_one('#spell-27243 .diff-old').text)
        self.assertIn('504% 法术强度', soup.select_one('#spell-27243 .diff-new').text)
        self.assertIn('痛苦', soup.select_one('#spell-27243').parent.h4.text)
        mechanism = soup.select_one('#spell-5100')
        self.assertIn('火焰、自然、冰霜、暗影、奥术', mechanism.get_text())
        self.assertIn('法术系别改为 暗影', mechanism.get_text())
        self.assertIn('0.5 秒', mechanism.get_text())
        self.assertEqual(stats['class_spell_counts'], {1: 2, 7: 1, 2: 1, 12: 1, 9: 1, 5: 1})
        self.assertEqual([stats[key] for key in ('spell_count', 'tier_count', 'pvp_count', 'minor_count', 'class_count')],
                         [7, 3, 2, 1, 6])
        self.assertEqual(presenter.format_clean_number('2.79999995232'), '2.8')

    def test_subspell_with_independent_spec_is_preserved_and_mixed_pvp_is_split(self):
        changes, sources = report_sample()
        changes[1325806]['diffs']['spelleffect'][0]['fields'].extend(
            diff('spelleffect', PvpMultiplier=('1', '0.7'))['spelleffect'][0]['fields'])
        doc, counts = render_sample(changes, sources, spell_to_specs={1325806: {71}},
                                    spec_to_class={71: 1}, spec_meta={71: {'name': 'Arms'}})
        soup = BeautifulSoup(doc, 'html.parser')
        self.assertEqual(counts['spell_count'], 8)
        self.assertIsNotNone(soup.select_one('[data-section=class] #spell-1325806'))
        self.assertIn('在 PvP 战斗中的效果', soup.select_one('[data-section=pvp] #spell-1325806-view-2').text)
        self.assertNotIn('副法术 #1325806', soup.select_one('#spell-1322276').text)
        self.assertEqual(len({item['id'] for item in soup.select('.spell')}), len(soup.select('.spell')))

    def test_pvp_default_is_omitted_but_an_actual_multiplier_remains(self):
        changes, sources = report_sample()
        for sid, action, pair in ((1322277, 'added', ('', '1.0')), (1322264, 'removed', ('1.0', '')),
                                  (27243, 'added', ('', '0.8'))):
            row = diff('spelleffect', PvpMultiplier=pair)['spelleffect'][0]
            row['action'] = action
            changes[sid]['diffs']['spelleffect'].append(row)
        document, stats = render_sample(changes, sources)
        soup = BeautifulSoup(document, 'html.parser')
        pvp = soup.select_one('[data-section=pvp]')
        self.assertEqual(stats['pvp_count'], 3)
        self.assertIsNone(pvp.select_one('[id^=spell-1322277]'))
        self.assertIsNone(pvp.select_one('[id^=spell-1322264]'))
        self.assertIn('80%', pvp.select_one('[id^=spell-27243]').get_text())

    def test_readable_range_caster_and_incomplete_conditionals(self):
        monitor = WagoSkillDiffMonitor(None, None)
        with patch.object(monitor, '_fetch_spellmisc_by_spellid', side_effect=lambda build, sid: {
                'RangeIndex': {114089: 5, 114051: 4}[sid],
        }), patch.object(monitor, '_fetch_db2_row_by_id', side_effect=lambda table, build, index: {
            5: {'RangeMax_0': '0', 'RangeMax_1': '20'}, 4: {'RangeMax_0': '35'},
        }[index]) as lookup:
            chinese, _ = monitor._render_spell_text_plain(
                NEW, 114051, '$@auracaster使$r码内的目标承受伤害，范围为$114089r码。?c3[额外伤害。',
                readable=True, chinese=True,
            )
            english, _ = monitor._render_spell_text_plain(
                NEW, 114051, 'The $@auracaster affects targets within $r yards. $?c3[Bonus damage.', readable=True,
            )
            complete, _ = monitor._render_spell_text_plain(
                NEW, 114051, '基础效果。?c3[额外伤害。][替代伤害。]', readable=True, chinese=True,
            )
        lookup.assert_any_call('SpellRange', NEW, 5)
        self.assertEqual(chinese, '施法者使35码内的目标承受伤害，范围为20码。额外伤害。')
        self.assertEqual(english, 'The caster affects targets within 35 yards. Bonus damage.')
        self.assertEqual(complete, '基础效果。额外伤害。')

    def test_tooltip_localization_and_nested_formula_context(self):
        monitor = WagoSkillDiffMonitor(None, None)

        def spell_row(table, build, sid, locale_override=None):
            if sid == 1322276:
                return {'Description_lang': '造成 $1325676o1 伤害，最多 $1325676u 层，触发率 $1325676h%，效果 $@spelldesc1325806。'}
            return {'Description_lang': '对 $x1 个目标造成 $s1 伤害'}

        def effect(build, sid, index):
            return {'EffectChainTargets': 3, 'BonusCoefficientFromAP': '2.79999995232'} if sid == 1325806 else {
                'EffectAuraPeriod': 2000, 'EffectBonusCoefficient': 1.4}

        with patch.object(monitor, '_fetch_db2_row_by_id_requests', side_effect=spell_row) as fetched, \
                patch.object(monitor, '_get_spelleffect_row_by_index', side_effect=effect), \
                patch.object(monitor, '_fetch_spellmisc_by_spellid', return_value={'DurationIndex': 88}), \
                patch.object(monitor, '_fetch_db2_row_by_id', return_value={'Duration': 6000}), \
                patch.object(monitor, '_fetch_spellauraoptions_by_spellid', return_value={'CumulativeAura': 8, 'ProcChance': 20}):
            raw = monitor._fetch_spell_description_zh(NEW, 1322276)
            rendered, _ = monitor._render_spell_text_plain(NEW, 1322276, raw, readable=True, chinese=True)
        fetched.assert_any_call('Spell', NEW, 1322276, locale_override='zhCN')
        self.assertTrue(rendered.startswith('造成 420% 法术强度 伤害，最多 8 层，触发率 20%'))
        self.assertIn('对 3 个目标造成 280% 攻击强度 伤害', rendered)

    def test_ai_translation_preserves_fragments_and_number_cache_is_reused(self):
        changes, sources = report_sample()
        for sid in (1322276, 1322264):
            sources[sid]['tooltip'] = ('Deals 30 damage over 10 sec.', 'Deals 50 damage over 10 sec.', False, False)
        sources[1322277]['tooltip'] = ('Strikes twice.', 'Strikes twice.', False, False)

        def translate(prompt, **kwargs):
            batch = json.loads(prompt.split('\n', 1)[1])
            return json.dumps(['造成 [[DIFF_0]] 点伤害，持续 [[DIFF_1]] 秒。' if 'Deals' in source else '打击三次，伤害 30。'
                               for source in batch], ensure_ascii=False)

        with tempfile.TemporaryDirectory() as temp, override_settings(WAGO_TOOLTIP_ZH_CACHE_PATH=Path(temp) / 'ai.json'), \
                patch('core.glm.GLMClient') as factory:
            factory.return_value.send_message.side_effect = translate
            document, _ = render_sample(changes, sources, allow_ai_translate=True)
            again, _ = render_sample(changes, sources, allow_ai_translate=True)
            factory.assert_called_once_with(scope='translation')
            factory.return_value.send_message.assert_called_once()
        self.assertEqual(document, again)
        soup = BeautifulSoup(document, 'html.parser')
        tip = soup.select_one('#spell-1322276 .tooltip-text')
        self.assertIn('造成', tip.text)
        self.assertIn('持续 10 秒', tip.text)
        self.assertEqual(tip.select_one('.diff-old').text, '30')
        self.assertEqual(tip.select_one('.diff-new').text, '50')
        self.assertIn('Strikes twice.', soup.select_one('#spell-1322277 .tooltip-text').text)
        self.assertNotIn('[[DIFF_', document)

    def test_edge_dashboard_embedding_and_standalone_layout(self):
        from playwright.sync_api import sync_playwright

        document, _ = render_sample()
        embedded = _extract_portal_report_embedded_html(document)
        portal_css = (Path(__file__).resolve().parents[2] / 'static' / 'portal' / 'css' / 'portal.css').read_text(encoding='utf-8')
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='msedge')
            page = browser.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(error))
            page.route('https://**/*', lambda route: route.abort())
            for width in (1360, 390, 320):
                for theme in ('light', 'dark'):
                    with self.subTest(theme=theme, width=width):
                        page.set_viewport_size({'width': width, 'height': 800})
                        page.emulate_media(color_scheme=theme)
                        contents = (
                            f'<!doctype html><html class="portal-theme-{theme}"><head><meta charset="utf-8">'
                            f'<style>{portal_css}</style></head><body class="portal-bg">'
                            f'<main class="wow-skill-diff-embedded-html"><h1>报告</h1>{embedded}</main></body></html>'
                        )
                        page.set_content(contents)
                        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)
                        self.assertEqual(page.locator('h1').count(), 1)
                        self.assertEqual(page.locator('.minor-section').get_attribute('open'), None)
                        shade = page.locator('.skill-report--v2').evaluate('(node) => getComputedStyle(node).backgroundColor')
                        self.assertEqual(shade, 'rgba(0, 0, 0, 0)')
                        self.assertFalse(page.locator('.diff-versions').is_visible())
                        warrior = page.locator('.class-group[data-class-key=warrior]')
                        shaman = page.locator('.class-group[data-class-key=shaman]')
                        self.assertEqual(warrior.evaluate('(node) => getComputedStyle(node).borderLeftWidth'), '4px')
                        self.assertEqual(shaman.evaluate('(node) => getComputedStyle(node).marginTop'), '20px')
                        warrior_color = warrior.evaluate('(node) => getComputedStyle(node).borderLeftColor')
                        self.assertEqual(warrior_color, 'rgb(166, 116, 66)' if theme == 'light' else 'rgb(212, 168, 120)')
                        self.assertNotEqual(shaman.evaluate('(node) => getComputedStyle(node).borderLeftColor'), warrior_color)
                        self.assertTrue(warrior.get_by_role('heading', name='武器').is_visible())
                        jump = page.get_by_role('navigation', name='职业跳转').get_by_role('link', name='萨满祭司')
                        jump.click()
                        self.assertEqual(page.evaluate('location.hash'), '#diff-tier-set-7')
                        self.assertGreater(shaman.bounding_box()['y'], page.locator('.controls').bounding_box()['height'])
                        page.get_by_role('button', name='削弱').click()
                        self.assertTrue(page.locator('#spell-1322276').is_visible())
                        self.assertFalse(page.locator('#spell-1322277').is_visible())
                        page.get_by_role('button', name='增强').click()
                        self.assertFalse(page.locator('#spell-1322276').is_visible())
                        self.assertTrue(page.locator('#spell-1322277').is_visible())
                        page.get_by_role('button', name='全部').click()
                        page.get_by_role('searchbox', name='搜索技能').fill('1325806')
                        self.assertTrue(page.locator('#spell-1322276').is_visible())
                        self.assertFalse(page.locator('#spell-1322277').is_visible())
                        self.assertEqual(page.locator('[data-filter-tone=all] b').text_content(), '1')
                        self.assertEqual(page.locator('.section-nav a').first.locator('b').text_content(), '1')
                        self.assertEqual(page.get_by_role('navigation', name='职业跳转').get_by_role('link').count(), 1)
                        details = page.locator('#spell-1322276 .tech-details')
                        details.locator('summary').click()
                        self.assertTrue(details.get_by_role('columnheader', name='旧值').is_visible())
                        self.assertTrue(details.get_by_text('副法术 #1325806', exact=True).is_visible())
                        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)
            page.set_content(document)
            self.assertTrue(page.locator('.diff-versions').is_visible())
            browser.close()
        self.assertEqual(errors, [])


class RebuildWowSkillDiffReportTests(TestCase):
    def test_build_report_uses_per_build_official_text_and_class_set_counts(self):
        monitor = WagoSkillDiffMonitor(None, None)
        sid = 1322276

        def spell_row(table, build, ident, locale_override=None):
            return {'Name_lang': 'Warrior Arms 12.2 Class Set 2pc',
                    'Description_lang': '虚空灼烧造成 $s1 点伤害。' if build == OLD and locale_override == 'zhCN'
                    else 'Void Burn deals $s1 damage.'}

        change = {'ID': sid, 'Action': 'changed', 'Name_lang': 'Warrior Arms 12.2 Class Set 2pc',
                  'Description_lang': 'new', 'oldData': {'ID': sid, 'Description_lang': 'old'}}
        with tempfile.TemporaryDirectory() as temp, override_settings(BASE_DIR=Path(temp)), \
                patch.object(monitor, '_fetch_changed_db2_tables', return_value={'Spell'}), \
                patch.object(monitor, '_load_chr_classes', return_value={1: 'Warrior'}), \
                patch.object(monitor, '_load_chr_specialization_meta', return_value={71: {'class_id': 1, 'name': 'Arms'}}), \
                patch.object(monitor, '_load_specialization_spells', return_value={900: {71}}), \
                patch.object(monitor, '_fetch_db2_diff_rows', return_value=[change]), \
                patch.object(monitor, '_fetch_db2_row_by_id_requests', side_effect=spell_row), \
                patch.object(monitor, '_get_spelleffect_row_by_index', side_effect=lambda build, *_: {
                    'BonusCoefficientFromAP': 2.8 if build == OLD else 2}), \
                patch.object(monitor, '_load_spell_class_set', return_value={900: 4, sid: 4}):
            result = monitor._generate_report('wowxptr', OLD, NEW, allow_ai_translate=False, update_snapshots=False)
            markup = (Path(temp) / 'static' / result['content_html_path']).read_text(encoding='utf-8')
        soup = BeautifulSoup(markup, 'html.parser')
        old_tip, new_tip = soup.select('.tooltip-text')
        self.assertIn('虚空灼烧造成 280% 攻击强度', old_tip.text)
        self.assertIn('Void Burn deals 200% 攻击强度', new_tip.text)
        self.assertEqual(result['class_count'], 1)
        self.assertIn('战士', result['summary_title'])

    def test_rebuild_existing_report_without_writing_snapshot(self):
        row = WowSkillDiffReport.objects.create(branch='wowxptr', from_build=OLD, to_build=NEW, spell_count=37, class_count=3)
        payload = dict(content_html_path='portal/reports/rebuilt.html', changed_tables_json='["Spell"]',
                       content_md='# 新报告', spell_count=21, class_count=10, tier_count=8, pvp_count=2, minor_count=6)
        output = io.StringIO()
        with patch.object(WagoSkillDiffMonitor, '_generate_report', return_value=payload) as run:
            call_command('rebuild_wow_skill_diff_report', '--ids', str(row.pk), '--no-ai', stdout=output)
        run.assert_called_once_with('wowxptr', OLD, NEW, display_from_build='', display_to_build='',
                                    allow_ai_translate=False, update_snapshots=False)
        row.refresh_from_db()
        self.assertEqual((row.content_md, row.spell_count, row.class_count), ('# 新报告', 21, 10))
        self.assertIn('37 → 21', output.getvalue())
        with patch.object(WagoSkillDiffMonitor, '_generate_report', return_value={'diff_unavailable': True}), \
                self.assertRaises(CommandError):
            call_command('rebuild_wow_skill_diff_report', '--latest', '1')
        row.refresh_from_db()
        self.assertEqual(row.content_html_path, 'portal/reports/rebuilt.html')
