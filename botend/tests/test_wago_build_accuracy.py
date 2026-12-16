"""版本报告数值、归属及热修终态核对。"""
import json
from unittest.mock import call, patch

from bs4 import BeautifulSoup
from django.test import SimpleTestCase, TestCase

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoDiffUnavailable, WagoSkillDiffMonitor
from botend.models import WowHotfixReport, WowTalentNodeMetadata, WowTalentVersion
from botend.services import wago_build_hotfix as history, wago_skill_diff_presenter as view
from botend.tests.test_wago_skill_diff_presenter import OLD, NEW, diff, render_sample
from botend.tests.test_wago_xptr_12_2_schema import CsvResponse


def render(changes):
    sources = {sid: dict(name=str(sid), english='', icon='', classes={7}, descriptions=('', ''),
                         tooltip=('', '', False, False)) for sid in changes}
    body, stats = render_sample(changes, sources)
    return BeautifulSoup(body, 'html.parser'), stats


class BuildValuesTests(SimpleTestCase):
    def setUp(self):
        self.monitor = WagoSkillDiffMonitor(None, None)

    def test_signed_and_cost(self):
        for sid, base, formula, expected in (
            (1329238, -5000, '$s2/-1000', '5'), (1322234, -10000, '${$s2/-1000}', '10'),
            (1322209, -1000, '-$s1/1000', '1'), (1322209, -1000, '-${$s1/1000}', '1'),
            (1322209, -1000, '$s1', '1000'),
        ):
            with self.subTest(formula=formula), patch.object(
                self.monitor, '_get_spelleffect_row_by_index', return_value={'EffectBasePointsF': base}
            ):
                self.assertEqual(self.monitor._render_spell_text_plain(NEW, sid, formula, readable=True)[0], expected)
        with patch.object(self.monitor, '_fetch_spellpower_by_spellid', return_value={'ManaCost': 25}) as power:
            actual = self.monitor._render_spell_text_plain(NEW, 1322210, '$1326642c点', readable=True, chinese=True)
            self.assertEqual(actual[0], '25点')
            power.assert_called_once_with(NEW, 1326642)

    def test_shaman_reverts_use_each_exact_csv_once(self):
        before, after = '12.2.0.71371', '12.2.0.71509'
        data = ('ID,SpellID,EffectBonusCoefficient,Effect\n1,10,0,0\n'
                '1362261,1325170,1.875,2\n1362264,1325173,3.75,10\n')
        facts, changes = {}, {}
        for rid, sid, hotfix in ((1362261, 1325170, '2.8125'), (1362264, 1325173, '5.625')):
            row = dict(ID=str(rid), SpellID=str(sid), EffectBonusCoefficient=hotfix)
            facts['spelleffect', rid] = dict(source={'table_name': 'SpellEffect'}, after=row,
                                             field_pushes=dict.fromkeys(row, 114942))
        responses = [CsvResponse('SpellEffect', b, data) for b in (before, after)]
        with patch.object(self.monitor._http_session, 'get', side_effect=responses) as scan, \
                patch('requests.get') as web, self.assertNoLogs(history.logger, level='WARNING'):
            web.return_value.status_code = 200
            web.return_value.content = b"""<div data-page='{"props":{"data":{"data":[]}}}'>"""
            history.annotate(changes, facts, lookup=self.monitor._fetch_db2_rows_by_ids_requests,
                             allowed=lambda sid: True, builds=(before, after), locale='enUS')
            web.assert_not_called()
            self.assertEqual([request.args[0] for request in scan.call_args_list], [
                f'https://wago.tools/db2/SpellEffect/csv?build={b}&locale=enUS' for b in (before, after)])
        soup, counts = render(changes)
        self.assertEqual(counts['hotfix_reverted'], 2)
        for sid, old, new in ((1325170, '281.25%', '187.5%'), (1325173, '562.5%', '375%')):
            summary = soup.select_one(f'#spell-{sid} .comparison').text
            self.assertIn('热修撤回（push 114942', summary)
            self.assertIn(f'{old} 法术强度 → {new} 法术强度', summary)

    def test_interrupted_csv_limits_exact_fallback_to_missing_ids(self):
        def partial(*args, **kwargs):
            yield {'ID': '1'}
            raise WagoDiffUnavailable('interrupted')
        with patch.object(self.monitor, '_iter_db2_csv_rows', side_effect=partial), patch.object(
                self.monitor, '_fetch_db2_row_by_id_requests',
                side_effect=lambda table, build, rid, **kw: {'ID': rid}) as exact:
            rows = self.monitor._fetch_db2_rows_by_ids_requests('Spell', NEW, range(1, 20))
        self.assertEqual(sorted(rows), [1, 2, 3, 4, 5])
        self.assertEqual(exact.call_args_list, [call('Spell', NEW, rid, locale_override='enUS') for rid in range(2, 6)])

    def test_description_residue_only_in_raw_details(self):
        raw = 'Deals $s1 damage'
        for key in ('Description_lang', 'AuraDescription_lang'):
            for pair in (('', raw), (raw, '')):
                soup, _ = render({1336210: dict(diffs=diff('spell', **{key: pair}))})
                self.assertNotIn(raw, soup.select_one('.comparison').text)
                self.assertIn(raw, soup.select_one('.tech-details').text)
        text, _ = self.monitor._render_spell_text_plain(NEW, 1334329, '造成$<unknown>点暗影伤害', readable=True)
        self.assertEqual(text, '造成（数值未核实）暗影伤害')
        self.assertEqual(view._render_description('Deals x damage', [], '造成x点火焰伤害'), '造成（数值未核实）火焰伤害')
        self.assertEqual(view._render_description('造成X 点伤害，Max点', [], None), '造成（数值未核实）伤害，Max点')

    def test_indices_and_removed(self):
        changes = {
            1335894: dict(diffs=diff('spellmisc', CastingTimeIndex=('', '1'))),
            1294768: dict(diffs=diff('spellmisc', RangeIndex=('2', '3'))),
            1308522: dict(diffs=diff('spellmisc', DurationIndex=('4', '5'))),
            451235: dict(diffs=diff('spellcooldowns', RecoveryTime=('180000', ''), StartRecoveryTime=('1500', ''))),
            1324102: dict(diffs=diff('spellauraoptions', ProcChance=('101', ''))),
        }
        rows = {1: dict(Base=1000), 2: dict(RangeMax_0=8), 3: dict(RangeMax_0=30),
                4: dict(Duration=12000), 5: dict(Duration=600000)}
        with patch.object(self.monitor, '_fetch_db2_row_by_id', side_effect=lambda t, b, i: rows[i]):
            self.monitor._resolve_misc_fields(changes, OLD, NEW)
        soup, _ = render(changes)
        for sid, text in ((1335894, '新增施法时间 1 秒'), (1294768, '8 码 → 30 码'),
                          (1308522, '12 秒 → 10 分钟'), (451235, '移除冷却时间（原值 180 秒'),
                          (1324102, '移除触发几率（原值 101%')):
            self.assertIn(text, soup.select_one(f'#spell-{sid} .comparison').text)
        self.assertNotIn('→', soup.select_one('#spell-1335894 .comparison').text)

    def test_mechanisms_and_formatting(self):
        changes = {}
        for sid, old, new in ((1322188, 15, 75), (1322210, 225, 200), (1322273, 10, 15),
                              (1329439, 6, 0), (1, -2, 8), (2, -9, -1), (3, 2000, -5000), (1379335, '', 200)):
            changes[sid] = dict(diffs=diff('spelleffect', EffectBasePointsF=(old, new)))
        for sid, pair in ((1322188, ('${$s1/10}', '${$s1/100}')), (1322273, ('old', 'new')),
                          (1329439, ('$s1', '$1322233s1'))):
            changes[sid]['diffs'].update(diff('spell', Description_lang=pair))
        changes[1322210]['diffs']['spelleffect'][0]['meta'] = {'Effect': 6}
        for sid, pair in ((1322279, ('One two', 'One, two.')), (1322234, ('sec.When', 'sec. When'))):
            changes[sid] = dict(diffs=diff('spell', Description_lang=pair))
        soup, stats = render(changes)
        self.assertEqual((stats['mechanism'], stats['minor_count']), (8, 2))
        self.assertFalse(soup.select('.delta'))
        self.assertIn('新增', soup.select_one('#spell-1379335 .comparison').text)
        self.assertEqual(soup.select_one('.minor-section').text.count('仅标点/格式调整'), 2)

    def test_mask_tables_and_terms(self):
        changes = {}
        for sid, table, field in ((1336182, 'spellactivationoverlay', 'IconHighlightSpellClassMask_1'),
                                  (1329147, 'spellclassoptions', 'SpellClassMask_0')):
            self.assertIn(table, self.monitor.core_tables)
            self.assertEqual(self.monitor._extract_spell_id(table, {'SpellID': sid}), sid)
            changes[sid] = dict(diffs=diff(table, **{field: (0, 32)}))
        soup, _ = render(changes)
        self.assertIn('技能高亮触发', soup.text)
        self.assertIn('职业技能覆盖', soup.text)
        terms = {'Rampage': '暴怒', 'Haunt': '鬼影缠身', 'Blackout Kick': '幻灭踢'}
        def rows(table, build, locale):
            self.assertEqual((table, build), ('SpellName', NEW))
            return [dict(ID=i, Name_lang=k if locale == 'enUS' else v) for i, (k, v) in enumerate(terms.items())]
        with patch.object(self.monitor, '_spellname_merged_into_spell', return_value=False), patch.object(
                self.monitor, '_iter_db2_csv_rows', side_effect=rows):
            self.assertEqual(self.monitor._build_terms(NEW, terms), terms)
        with patch('core.glm.GLMClient') as client:
            view._translate_batch(['Rampage'], terms=terms)
            self.assertIn('暴怒', client.return_value.send_message.call_args.args[0])


class BuildHistoryTests(TestCase):
    def test_talent_attribution_uses_active_branch_and_major(self):
        monitor = WagoSkillDiffMonitor(None, None)
        for sid, branch, build, active in (
            (123, 'ptr', '12.2.0.71330', True),
            (124, 'ptr', '12.1.7.71423', True),
            (125, 'retail', '12.2.0.71509', True),
            (126, 'ptr', '12.2.0.71509', False),
            (127, 'ptr', '12.20.0.71509', True),
        ):
            version = WowTalentVersion.objects.create(key=str(sid), branch=branch, current_build=build,
                                                      is_active=active)
            WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Shaman',
                                                 spec_name='Restoration', node_id=sid, spell_id=sid)
        with patch.object(monitor, '_load_hotfix_set_specs', return_value={}), patch.object(
                monitor, '_spell_class_ids', return_value={7}):
            for target, expected in [('12.2.0.71509', {123: {264}}), ('', {})]:
                mapping = {}
                monitor._build_specializations('wowxptr', target, mapping, {264: 7})
                self.assertEqual(mapping, expected)

    def test_set_and_talent_attribution(self):
        monitor = WagoSkillDiffMonitor(None, None)
        version = WowTalentVersion.objects.create(key='test', branch='ptr', current_build=NEW, is_active=True)
        WowTalentNodeMetadata.objects.create(talent_version=version, class_name='Shaman', spec_name='Restoration',
                                            node_id=1, spell_id=123)
        mapping = {}
        with patch.object(monitor, '_load_hotfix_set_specs', return_value={1322268: {264}}), patch.object(
                monitor, '_fetch_db2_rows_by_ids_requests', return_value={
                    1322268: dict(Description_lang='$1325170s1 $1325173s1')}), patch.object(
                monitor, '_spell_class_ids', side_effect=lambda sid, *_: {1} if sid == 1325173 else {7}):
            monitor._build_specializations('wowxptr', NEW, mapping, {264: 7})
        self.assertEqual(mapping, {123: {264}, 1322268: {264}, 1325170: {264}})

    def test_terminal_merge_mixed_and_revert(self):
        def fact(sid, push, value):
            return dict(source=dict(table_name='SpellEffect', build=71269, push_id=push, status=1, record_id=sid+10),
                        after_verified=True, after=dict(ID=sid+10, SpellID=sid, EffectBasePointsF=value))
        facts = [fact(1, 101, 9), fact(1, 102, 10.00000001), fact(2, 102, 10),
                 fact(1325170, 102, 2.8125), fact(1325173, 102, 2.8125)]
        later = fact(1, 103, 10)
        later['after']['EffectAura'] = 22
        facts.append(later)
        removed = fact(4, 104, 10)
        removed['source']['status'] = 2
        facts.extend([fact(4, 100, 10), removed])
        for branch in ('wowxptr', 'wow'):
            WowHotfixReport.objects.create(branch=branch, build_str=OLD, to_push=104, collection_complete=True,
                source_facts_json=json.dumps(facts if branch == 'wowxptr' else [fact(1, 103, 99)]))
        rows = history.terminal_rows('wowxptr', OLD, {'spelleffect'})
        self.assertNotIn(('spelleffect', 14), rows)
        self.assertEqual(rows['spelleffect', 11]['field_pushes']['EffectAura'], 103)
        changes = {}
        for sid in (1, 2, 3):
            data = diff('spelleffect', EffectBasePointsF=('5', '10'))
            data['spelleffect'][0]['id'] = sid+10
            changes[sid] = dict(diffs=data)
        changes[2]['diffs'].update(diff('spellmisc', SchoolMask=('1', '2')))
        changes[2]['diffs']['spellmisc'][0]['id'] = 90
        def lookup(table, build, ids):
            return {i: dict(ID=i, SpellID=i-10, EffectBasePointsF='1.875') for i in ids}
        history.annotate(changes, rows, lookup=lookup, allowed=lambda sid: True, builds=(OLD, NEW), locale='enUS')
        soup, stats = render(changes)
        self.assertEqual((stats['hotfix_merged'], stats['new'], stats['hotfix_reverted']), (2, 2, 2))
        self.assertIn('此前热修已并入 · push 102', soup.select_one('#spell-1').text)
        self.assertIn('含热修并入与新增改动', soup.select_one('#spell-2').text)
        self.assertIn('本周新增改动', soup.select_one('#spell-3').text)
        self.assertIn('2.8125 → 1.875', soup.select_one('#spell-1325170 .comparison').text)
        self.assertTrue(history.same('a\r\nb', 'a\nb'))
