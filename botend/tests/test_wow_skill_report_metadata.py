from unittest.mock import patch, Mock

from bs4 import BeautifulSoup
from django.test import TestCase, SimpleTestCase

from botend.models import WowInstanceIcon, WowSpellSnapshot, WowTalentNodeMetadata, WowTalentVersion, WowSkillDiffReport
from botend.services.wow_skill_report_metadata import (
    build_report_spell_metadata, build_hotfix_report_spell_metadata,
    database_spell_metadata, report_spell_entries, snapshot_build_icons, with_build_icons, wowhead_spell_url,
)


class ReportDatabaseMetadataTests(TestCase):
    def test_ptr_initial_html_and_metadata_share_exact_published_icons(self):
        build = '12.2.0.71601'
        cards = ''.join(
            f'<article class="spell" id="spell-{sid}-{n}" data-spell-id="{sid}">'
            f'<header class="spell-head"><span class="spell-initial">技</span>'
            f'<strong class="spell-title">技能{sid}</strong></header></article>'
            for n, sid in enumerate((1329239, 1329239, 1325908, 1325916)))
        WowInstanceIcon.objects.create(branch='wow', build=build, kind='spell', entity_id=1325908, file_id=136195)
        WowInstanceIcon.objects.create(branch='wowxptr', build='12.2.0.71602', kind='spell',
                                       entity_id=1325916, file_id=136195)
        with patch('botend.services.wow_skill_report_metadata.file_ids', return_value={('spell', 1329239): 136195}), \
             patch('botend.services.wow_skill_report_metadata._tooltip_icon', side_effect=AssertionError('外部请求')):
            before = with_build_icons(cards, 'wowxptr', build)
            self.assertEqual(snapshot_build_icons('wowxptr', build, [1329239], None), 1)
        with patch('botend.services.wow_skill_report_metadata.file_ids', return_value={}), \
             patch('botend.services.wow_skill_report_metadata._tooltip_icon', side_effect=AssertionError('外部请求')):
            self.assertEqual(snapshot_build_icons('wowxptr', build, [1329239], None), 0)
            self.assertEqual(with_build_icons(before, 'wowxptr', build), before)
            result = build_report_spell_metadata(cards, 'wowxptr', build)
        src = result['1329239']['icon_url']
        self.assertTrue(src.startswith('https://oss.wowdaily.cn/site-images/v1/'))
        self.assertEqual(result['1329239']['icon_source'], 'spell_misc')
        self.assertEqual([img['src'] for img in BeautifulSoup(before, 'html.parser').select('img.spell-icon')], [src, src])
        self.assertEqual(result['1325908']['icon_url'], '')
        self.assertEqual(result['1325916']['icon_url'], '')
        self.assertEqual(report_spell_entries(before), report_spell_entries(cards))

    def test_existing_report_metadata_uses_saved_content_and_ignores_client_spell_ids(self):
        report = WowSkillDiffReport.objects.create(branch='wowt', from_build='12.1.0.69497', to_build='12.1.0.69587', content_html_path='portal/reports/test.html')
        path = Mock()
        path.read_text.return_value = '已保存的报告正文'
        with patch('botend.portal.views._resolve_portal_report_html_path', return_value=path), \
             patch('botend.portal.views.build_report_spell_metadata', return_value={'2098': {'name': '斩击'}}) as build:
            response = self.client.get(f'/portal/api/wow-skill-diff/{report.id}/metadata/?spell_ids=999999')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['spells']['2098']['name'], '斩击')
        build.assert_called_once_with('已保存的报告正文', 'wowt', '12.1.0.69587')
        self.assertEqual(self.client.get('/portal/api/wow-skill-diff/999999/metadata/').status_code, 404)

    def test_reuses_other_locale_and_talents_without_wrong_branch_or_future_build(self):
        build = '12.1.0.69587'
        WowSpellSnapshot.objects.create(branch='wowt', locale='zhCN', spell_id=2098, snapshot_build=build, name='斩击', icon='ability_rogue_waylay')
        WowSpellSnapshot.objects.create(branch='wow', locale='enUS', spell_id=383103, snapshot_build=build, icon='wrong_retail')
        WowSpellSnapshot.objects.create(branch='wow', locale='zhCN', spell_id=101, snapshot_build=build, name='其他分支名称', icon='shared_icon')
        WowSpellSnapshot.objects.create(branch='wow', locale='zhCN', spell_id=102, snapshot_build=build, icon='conflict_a')
        WowSpellSnapshot.objects.create(branch='wow_beta', locale='zhCN', spell_id=102, snapshot_build=build, icon='conflict_b')
        old = WowTalentVersion.objects.create(key='old', branch='ptr', current_build='12.1.0.69283')
        future = WowTalentVersion.objects.create(key='future', branch='ptr', current_build='12.1.0.69999')
        WowTalentNodeMetadata.objects.create(talent_version=old, spell_id=383103, display_spell_id=383103, name='残暴动力', icon='ability_demonhunter_bloodlet')
        WowTalentNodeMetadata.objects.create(talent_version=future, spell_id=383103, icon='wrong_future')
        WowTalentNodeMetadata.objects.create(talent_version=old, spell_id=99, display_spell_id=100, icon='display_only')
        result = database_spell_metadata([2098, 383103, 99, 100, 101, 102], 'wowt', build)
        self.assertEqual(result[2098]['icon'], 'ability_rogue_waylay')
        self.assertEqual(result[2098]['name'], '斩击')
        self.assertEqual(result[383103]['icon_source'], 'talent_metadata')
        self.assertEqual(result[383103]['icon'], 'ability_demonhunter_bloodlet')
        self.assertEqual(result[99]['icon'], '')
        self.assertEqual(result[100]['icon'], 'display_only')
        self.assertEqual(result[383103]['name'], '')
        self.assertEqual(result[101]['icon'], 'shared_icon')
        self.assertEqual(result[101]['icon_source'], 'database_shared')
        self.assertEqual(result[101]['name'], '')
        self.assertEqual(result[102]['icon'], '')

    def test_hotfix_labels_reuse_same_branch_compatible_chinese_snapshot_only(self):
        WowSpellSnapshot.objects.create(branch='wow', locale='zhCN', spell_id=46924,
                                        snapshot_build='12.1.0.69404', name='Bladestorm', name_zh='剑刃风暴')
        WowSpellSnapshot.objects.create(branch='wowt', locale='zhCN', spell_id=46924,
                                        snapshot_build='12.1.0.69933', name_zh='其他分支')
        WowSpellSnapshot.objects.create(branch='wow', locale='zhCN', spell_id=46925,
                                        snapshot_build='12.1.0.70001', name_zh='未来数据')
        self.assertEqual(database_spell_metadata([46924], 'wow', '12.1.0.69933')[46924]['name'], '')
        labels = database_spell_metadata([46924, 46925], 'wow', '12.1.0.69933',
                                         allow_compatible_name=True)
        self.assertEqual(labels[46924]['name'], '剑刃风暴')
        self.assertEqual(labels[46925]['name'], '')


class ReportRelationshipTests(SimpleTestCase):
    html = """<article class='spell' id='spell-1256919'><span class='spell-title'>武器战士</span>
    <span class='impact-evidence'>应用光环(#8)</span><div class='line'>应用光环(#8)</div></article>
    <article class='spell' id='spell-2098'><span class='spell-title'>斩击</span></article>"""

    def test_hotfix_relation_uses_frozen_source_build_not_report_current_build(self):
        html = "<article class='spell' id='spell-123'><span class='spell-title'>旧技能</span><span class='impact-evidence'>效果(#0)</span></article>"
        fact = {'source': {'table_name': 'SpellEffect', 'record_id': 456, 'build': 69814},
                'source_build': '12.1.0.69814', 'after_verified': True,
                'after': {'ID': '456', 'SpellID': '123', 'EffectIndex': '0',
                          'EffectAura': '648', 'EffectMiscValue_1': '3450'}}
        fetched = []
        def db2(table, build, field, value, locale='enUS'):
            fetched.append((table, build))
            if table == 'SpellEffect':
                return [{'EffectIndex': '0', 'EffectAura': '0', 'EffectMiscValue_1': '0'}]
            if table == 'SpellLabel':
                return [{'SpellID': '777'}]
            return []
        with patch('botend.services.wow_skill_report_metadata._db2_rows', side_effect=db2), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata',
                   side_effect=lambda ids, *args: {sid: {'name': f'技能 {sid}', 'icon': 'existing', 'icon_source': 'spell_snapshot'} for sid in ids}):
            result = build_hotfix_report_spell_metadata(html, 'wow', [fact])
        self.assertEqual(result['123']['effects'][0]['targets'][0]['id'], 777)
        self.assertEqual(result['123']['effects'][0]['source_build'], '12.1.0.69814')
        self.assertEqual({build for _, build in fetched}, {'12.1.0.69814'})
        self.assertNotIn('SpellEffect', [table for table, _ in fetched])
        with self.assertRaises(ValueError):
            build_hotfix_report_spell_metadata(html, 'wow', [{**fact, 'source_build': ''}])

    def test_hotfix_direct_effect_counts_its_own_spell_without_inventing_targets(self):
        html = "<article class='spell' id='spell-427453'><span class='spell-title'>光明之锤</span><span class='impact-evidence'>效果(#0)</span></article>"
        fact = {'source': {'table_name': 'SpellEffect', 'record_id': 1106904, 'build': 69933},
                'source_build': '12.1.0.69933', 'after_verified': True,
                'after': {'ID': '1106904', 'SpellID': '427453', 'EffectIndex': '0', 'EffectAura': '0'}}
        with patch('botend.services.wow_skill_report_metadata._db2_rows') as db2, \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata',
                   return_value={427453: {'name': '光明之锤', 'icon': 'hammer', 'icon_source': 'spell_snapshot'}}):
            item = build_hotfix_report_spell_metadata(html, 'wow', [fact])['427453']
        self.assertEqual(item['effects'], [])
        self.assertEqual(item['direct_indices'], [0])
        db2.assert_not_called()

    def test_hotfix_same_effect_index_from_two_builds_preserves_both_physical_relations(self):
        html = "<article class='spell' id='spell-123'><span class='spell-title'>技能</span><span class='impact-evidence'>效果(#0)</span></article>"
        facts = [
            {'source': {'table_name': 'SpellEffect', 'record_id': 1, 'push_id': 112185, 'build': 69814},
             'source_build': '12.1.0.69814', 'after_verified': True,
             'after': {'SpellID': '123', 'EffectIndex': '0', 'EffectAura': '648', 'EffectMiscValue_1': '3450'}},
            {'source': {'table_name': 'SpellEffect', 'record_id': 1, 'push_id': 112208, 'build': 69933},
             'source_build': '12.1.0.69933', 'after_verified': True,
             'after': {'SpellID': '123', 'EffectIndex': '0', 'EffectAura': '648', 'EffectMiscValue_1': '4567'}},
        ]
        def db2(table, build, field, value, locale='enUS'):
            self.assertNotEqual(table, 'SpellEffect')
            return [{'SpellID': '777' if build.endswith('69814') else '888'}] if table == 'SpellLabel' else []
        with patch('botend.services.wow_skill_report_metadata._db2_rows', side_effect=db2), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata',
                   side_effect=lambda ids, *args: {sid: {'name': str(sid), 'icon': 'existing', 'icon_source': 'spell_snapshot'} for sid in ids}):
            effects = build_hotfix_report_spell_metadata(html, 'wow', facts)['123']['effects']
        self.assertEqual([(item['source_build'], item['push_id'], item['targets'][0]['id']) for item in effects], [
            ('12.1.0.69814', 112185, 777), ('12.1.0.69933', 112208, 888),
        ])

    def test_only_changed_effect_is_resolved_and_database_icons_do_not_fetch_tooltips(self):
        def db2(table, build, field, value, locale='enUS'):
            self.assertEqual(build, '12.1.0.69587')
            if table == 'SpellEffect':
                return [
                    {'EffectIndex': '8', 'EffectAura': '649', 'EffectMiscValue_1': '3450'},
                    {'EffectIndex': '9', 'EffectAura': '648', 'EffectMiscValue_1': '2670'},
                ]
            if table == 'SpellLabel':
                self.assertEqual(value, 3450)
                return [{'SpellID': '445579'}]
            return [{'Name_lang': '屠戮者打击'}]

        def local(ids, branch, build):
            return {sid: {'name': '', 'icon': 'existing_icon', 'icon_source': 'talent_metadata'} for sid in ids}

        with patch('botend.services.wow_skill_report_metadata._db2_rows', side_effect=db2), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata', side_effect=local), \
             patch('botend.services.wow_skill_report_metadata._tooltip_icon') as tooltip:
            result = build_report_spell_metadata(self.html, 'wowt', '12.1.0.69587')
        tooltip.assert_not_called()
        effects = result['1256919']['effects']
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0]['targets'][0]['name'], '屠戮者打击')
        self.assertEqual(effects[0]['targets'][0]['icon_source'], 'talent_metadata')
        self.assertIn('/ptr/spell=445579', effects[0]['targets'][0]['url'])
        self.assertEqual(result['2098']['name'], '斩击')

    def test_missing_metadata_retains_source_and_no_invented_targets(self):
        with patch('botend.services.wow_skill_report_metadata._db2_rows', return_value=[]), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata', return_value={sid: {'name': '', 'icon': '', 'icon_source': ''} for sid in (1256919, 2098)}), \
             patch('botend.services.wow_skill_report_metadata._tooltip_icon', return_value=''):
            result = build_report_spell_metadata(self.html, 'wowt', '12.1.0.69587')
        self.assertEqual(result['1256919']['name'], '武器战士')
        self.assertEqual(result['1256919']['effects'], [])
        self.assertEqual(result['1256919']['icon_url'], '')

    def test_pvp_class_mask_resolves_only_matching_family_bits(self):
        def db2(table, build, field, value, locale='enUS'):
            if table == 'SpellEffect':
                return [{'EffectIndex': '8', 'EffectAura': '647', 'EffectSpellClassMask_0': '32'}]
            if table == 'SpellClassOptions' and field == 'SpellID':
                return [{'SpellClassSet': '8'}]
            if table == 'SpellClassOptions':
                self.assertEqual((field, value), ('SpellClassSet', 8))
                return [{'SpellID': '100', 'SpellClassMask_0': '32'}, {'SpellID': '101', 'SpellClassMask_0': '64'}]
            return [{'Name_lang': '匹配的技能'}]

        with patch('botend.services.wow_skill_report_metadata._db2_rows', side_effect=db2), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata', side_effect=lambda ids, *args: {sid: {'icon': 'existing', 'name': '', 'icon_source': 'spell_snapshot'} for sid in ids}):
            result = build_report_spell_metadata(self.html, 'wowt', '12.1.0.69587')
        relation = result['1256919']['effects'][0]
        self.assertEqual(relation['aura'], 647)
        self.assertEqual(relation['spell_ids'], [100])

    def test_label_target_cap_is_reported_as_incomplete(self):
        def db2(table, build, field, value, locale='enUS'):
            if table == 'SpellEffect':
                return [{'EffectIndex': '8', 'EffectAura': '648', 'EffectMiscValue_1': '3450'}]
            if table == 'SpellLabel':
                return [{'SpellID': str(sid)} for sid in range(100, 151)]
            return []

        with patch('botend.services.wow_skill_report_metadata._db2_rows', side_effect=db2), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata', side_effect=lambda ids, *args: {sid: {'icon': '', 'name': str(sid), 'icon_source': ''} for sid in ids}), \
             patch('botend.services.wow_skill_report_metadata._tooltip_icon', return_value=''):
            relation = build_report_spell_metadata(self.html, 'wowt', '12.1.0.69587')['1256919']['effects'][0]
        self.assertEqual(len(relation['targets']), 50)
        self.assertTrue(relation['truncated'])

    def test_branch_links_and_saved_report_effect_indices(self):
        self.assertEqual(report_spell_entries(self.html)[1256919]['indices'], {8})
        for branch, prefix in [('wow', ''), ('wowt', 'ptr/'), ('wowxptr', 'ptr-2/'), ('wow_beta', 'beta/')]:
            self.assertEqual(wowhead_spell_url(branch, 1), f'https://www.wowhead.com/{prefix}spell=1')
        self.assertEqual(build_report_spell_metadata(self.html, 'wowt', 'invalid'), {})

    def test_hotfix_fast_metadata_preserves_relation_evidence_without_remote_enrichment(self):
        html = "<article class='spell' id='spell-123'><span class='spell-title'>技能</span><span class='impact-evidence'>效果(#0)</span></article>"
        fact = {'source': {'table_name': 'SpellEffect', 'record_id': 456, 'push_id': 112185, 'build': 69933},
                'source_build': '12.1.0.69933', 'after_verified': True,
                'after': {'ID': '456', 'SpellID': '123', 'EffectIndex': '0',
                          'EffectAura': '648', 'EffectMiscValue_1': '3450'}}
        with patch('botend.services.wow_skill_report_metadata._db2_rows',
                   side_effect=AssertionError('external DB2 queried')), \
             patch('botend.services.wow_skill_report_metadata._tooltip_icon',
                   side_effect=AssertionError('external icon queried')), \
             patch('botend.services.wow_skill_report_metadata.database_spell_metadata',
                   return_value={123: {'name': '', 'icon': '', 'icon_source': ''}}):
            item = build_hotfix_report_spell_metadata(html, 'wow', [fact], resolve_remote=False)['123']
        self.assertEqual(item['effects'], [{
            'index': 0, 'aura': 648, 'label': 3450, 'relation': 'label',
            'push_id': 112185, 'spell_ids': [], 'targets': [], 'truncated': False,
            'resolved': False, 'source_build': '12.1.0.69933',
        }])
        self.assertEqual(item['direct_indices'], [])
        self.assertEqual(item['name'], '技能')

    def test_hotfix_frozen_name_is_not_overwritten_by_older_snapshot_label(self):
        html = "<article class='spell' id='spell-123'><span class='spell-title'>New Source Name</span></article>"
        fact = {'source': {'table_name': 'SpellName', 'record_id': 123, 'push_id': 112185},
                'source_build': '12.1.0.69933', 'after_verified': True,
                'after': {'ID': '123', 'Name_lang': 'New Source Name'}}
        with patch('botend.services.wow_skill_report_metadata.database_spell_metadata',
                   return_value={123: {'name': 'Old Snapshot Name', 'icon': '', 'icon_source': ''}}):
            item = build_hotfix_report_spell_metadata(html, 'wow', [fact], resolve_remote=False)['123']
        self.assertEqual(item['name'], 'New Source Name')
