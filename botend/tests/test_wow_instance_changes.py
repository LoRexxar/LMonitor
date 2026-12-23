from copy import deepcopy
from datetime import timedelta
from io import StringIO
import json
import re
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from botend.models import (MonitorTask, MythicDungeon, MythicDungeonAbility, MythicDungeonDataVersion, MythicDungeonEnemy,
                           WowHotfixReport, WowInstanceChangeReport, WowWagoBuildEvent)
from botend.services.wow_instance_changes import InstanceGraph, build_projection, hotfix_projection, mdt_relations
from botend.services.wow_instance_publication import process_recent, publish
from botend.services.wow_instance_spell_names import spell_display_name


OLD = '12.2.0.71269'
NEW = '12.2.0.71330'
PTR = 'wowxptr'


class Source:
    def __init__(self, tables, effects=(), baseline=()):
        self.tables = tables
        self.trigger_rows = effects
        self.baseline = baseline
        self.source = SimpleNamespace(manifest={})

    def journal(self):
        return deepcopy(self.tables)

    def effects(self, record_ids=()):
        return deepcopy(self.trigger_rows)

    def names(self, ids):
        return {101: '泰坦弹幕', 102: '奥能余波', 104: '烈焰撕咬'}

    def spell_references(self):
        return {}

    def rows(self, table, locale, fields=(), row_filter=None):
        return [row for row in self.baseline if row_filter(row)]


def row(ident, **fields):
    return {'ID': ident, **fields}


def journal():
    return {
        'Map': {51: row(51, InstanceType=1), 52: row(52, InstanceType=2)},
        'JournalInstance': {1: row(1, Name_lang='时光地窟', MapID=51),
                            2: row(2, Name_lang='齿轮堡', MapID=52)},
        'JournalEncounter': {20: row(20, Name_lang='齿轮卫士', JournalInstanceID=2),
                             21: row(21, Name_lang='齿轮卫士', JournalInstanceID=1)},
        'JournalEncounterSection': {
            30: row(30, JournalEncounterID=20, SpellID=101, Title_lang='泰坦弹幕', Flags=2, DifficultyMask=0),
            31: row(31, JournalEncounterID=20, SpellID=101, Title_lang='泰坦弹幕', Flags=2, DifficultyMask=0),
            32: row(32, JournalEncounterID=21, SpellID=104, Title_lang='野火'),
        },
        'JournalEncounterCreature': {},
        'JournalEncounterXDifficulty': {},
        'JournalSectionXDifficulty': {
            40: row(40, JournalEncounterSectionID=30, DifficultyID=16),
            41: row(41, JournalEncounterSectionID=31, DifficultyID=16),
        },
        'Difficulty': {8: row(8, Name_lang='大秘境'), 14: row(14, Name_lang='普通'),
                       16: row(16, Name_lang='史诗')},
        'MapDifficulty': {50: row(50, MapID=51, DifficultyID=8), 51: row(51, MapID=52, DifficultyID=14),
                          52: row(52, MapID=52, DifficultyID=16)},
    }


def fact(ident, table, record_id, after, *, before=None, status=1):
    source = {'id': ident, 'table_name': table, 'record_id': record_id, 'status': status, 'locale': 'enUS',
              'region_id': 57, 'build': 71330, 'push_id': 11}
    return {
        'source': source, 'before_source': {**source, 'id': ident - 1, 'push_id': 10} if before else None,
        'source_build': NEW, 'before_source_build': NEW if before else '',
        'after_verified': after is not None, 'before_verified': before is not None, 'after': after, 'before': before,
    }


def records(document):
    return [(instance, unit, spell, record) for instance in document['instances'] for unit in instance['units']
            for spell in unit['spells'] for record in spell['records']]


class InstanceChangeTests(TestCase):
    def test_report_list_sorts_only_list_fields_and_reads_summary_for_current_page(self):
        published_at = timezone.now()
        WowInstanceChangeReport.objects.bulk_create([
            WowInstanceChangeReport(
                channel='build', source_id=ident, branch=PTR, status='published', title=f'副本报告 {ident}',
                published_at=published_at, document={'instance_count': ident, 'skill_count': ident * 10},
            ) for ident in range(1, 17)
        ])
        # MySQL 批量插入不回填自增主键。
        first_pk = WowInstanceChangeReport.objects.values_list('pk', flat=True).get(source_id=1, channel='build')
        listing = reverse('portal_wow_updates')
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(listing, {'tab': 'instances', 'instance_page': '2'})
        self.assertEqual(response.status_code, 200)
        page = response.context['report_page']
        self.assertEqual([listed['url'] for listed in page], [
            reverse('portal_wow_instance_change', args=[first_pk]),
        ])
        self.assertContains(response, '1 座副本')
        self.assertContains(response, '关联 10 个技能')
        sql = [query['sql'] for query in queries if WowInstanceChangeReport._meta.db_table in query['sql']]
        self.assertEqual(len(sql), 3)
        order = next(statement for statement in sql if 'ORDER BY' in statement)
        summary = next(statement for statement in sql if 'JSON_EXTRACT' in statement)
        self.assertNotIn('document', order)
        self.assertNotIn('ORDER BY', summary)
        self.assertIn(f'IN ({first_pk})', summary)

    def test_report_streams_records_searches_all_instances_and_loads_one_evidence(self):
        tables = journal()
        tables['JournalEncounterSection'][30]['SpellID'] = 1318610
        source = Source(tables)
        source.names = lambda ids: {1318610: 'Celestial Static', 104: '烈焰撕咬'}
        changes = [row(1000 + r, SpellID=104, EffectBasePointsF=r, Action='added') for r in range(81)]
        changes.append(row(432100, SpellID=1318610, EffectBasePointsF=22.5, Action='added'))
        document = build_projection(self.build_event(), lambda *_: source,
                                    ['SpellEffect'], lambda *args: changes)
        later = document['instances'][1]['units'][0]['spells'][0]['records'][0]
        later['evidence']['audit_marker'] = '只在证据视图载入'
        later['evidence']['after']['EffectIndex'] = 0
        document['instances'][1]['units'][0]['spells'][0]['records'].append({
            **later, 'table': 'SpellMisc', 'id': 432101, 'action': '改动', 'player_fields': [],
        })
        report = WowInstanceChangeReport.objects.create(
            channel='build', source_id=125, branch=PTR, title='多副本报告', status='published',
            document=document, published_at=timezone.now(),
        )
        detail = reverse('portal_wow_instance_change', args=[report.pk])
        first = self.client.get(detail)
        self.assertIn('document', first.context['report'].get_deferred_fields())
        self.assertContains(first, 'class="wow-instance-record"', count=40)
        self.assertNotContains(first, '下一页')
        self.assertContains(first, '跳转副本')
        self.assertNotContains(first, '法术 #1318610')
        self.assertNotContains(first, '只在证据视图载入')
        self.assertNotContains(first, 'evidence=')
        seen = []
        for offset in (0, 40, 80):
            with CaptureQueriesContext(connection) as queries:
                chunk = self.client.get(detail, {'fragment': 0, 'offset': offset, 'verify': 1})
            self.assertEqual(chunk.status_code, 200)
            seen.extend(re.findall(r'evidence=([\d.]+)', chunk.content.decode()))
            if offset:
                sql = [query['sql'] for query in queries if WowInstanceChangeReport._meta.db_table in query['sql']]
                self.assertEqual(len(sql), 1)
                self.assertNotIn('document', sql[0])
        self.assertEqual(seen, [f'0.0.0.{r}' for r in range(81)])
        self.assertNotContains(chunk, 'data-reader-load')

        for params in ({'instance': 2}, {'q': '天界静电'}, {'q': 'Celestial Static'}, {'q': '432100'}):
            with self.subTest(params=params):
                with CaptureQueriesContext(connection) as queries:
                    result = self.client.get(detail, params)
                self.assertNotContains(result, '法术 #1318610')
                self.assertNotContains(result, '效果 1')
                self.assertNotContains(result, 'evidence=1.0.0.0')
                self.assertNotContains(result, '只在证据视图载入')
                if 'q' in params:
                    self.assertIn('document', result.context['report'].get_deferred_fields())
                    report_queries = [query for query in queries
                                      if WowInstanceChangeReport._meta.db_table in query['sql']]
                    self.assertEqual(len(report_queries), 1)

        filtered = self.client.get(detail, {'q': '烈焰撕咬', 'fragment': 0, 'offset': 80, 'verify': 1})
        self.assertContains(filtered, 'q=%E7%83%88%E7%84%B0%E6%92%95%E5%92%AC&amp;verify=1&amp;instance=1&amp;evidence=0.0.0.80')
        technical = self.client.get(detail, {'q': '432101'})
        self.assertNotContains(technical, 'class="wow-instance-record"')
        self.assertContains(technical, '条来源记录未列入正文')
        checked = self.client.get(detail, {'q': '432101', 'verify': 1})
        self.assertContains(checked, 'SpellMisc #432101')
        self.assertContains(checked, 'evidence=1.0.0.1')
        with CaptureQueriesContext(connection) as queries:
            missed = self.client.get(detail, {'q': '只在证据视图载入'})
        self.assertContains(missed, '未找到符合搜索条件的技能或记录')
        self.assertNotContains(missed, 'class="wow-instance-record"')
        self.assertEqual(sum(WowInstanceChangeReport._meta.db_table in query['sql'] for query in queries), 1)

        evidence = self.client.get(detail, {'q': '432100', 'evidence': '1.0.0.0'})
        self.assertIn('document', evidence.context['report'].get_deferred_fields())
        self.assertContains(evidence, '只在证据视图载入')
        self.assertContains(evidence, 'href="?q=432100#instance-1"')
        self.assertEqual(self.client.get(detail, {'evidence': '1.0.0.2'}).status_code, 404)
        report.refresh_from_db()
        self.assertEqual(report.document, json.loads(json.dumps(document)))

    def test_unverified_spell_names_use_current_identity_without_faking_a_change(self):
        source = Source(journal())
        document = build_projection(self.build_event(), lambda *_: source, ['SpellEffect'],
                                    lambda *_: [row(2040, SpellID=104, EffectBasePointsF=22.5, Action='added')])
        _, _, spell, sample = records(document)[0]
        spell['records'] = [
            {**sample, 'table': 'Spell', 'id': 104, 'action': '改动', 'player_fields': [
                {'field': 'Name_lang', 'label': '名称', 'before': '旧值未核实', 'after': '烈焰撕咬'},
            ]},
            {**sample, 'table': 'Spell', 'id': 105, 'action': '改动', 'player_fields': [
                {'field': 'Name_lang', 'label': '名称', 'before': '旧值未核实', 'after': '回响别名'},
            ]},
            {**sample, 'table': 'Spell', 'id': 106, 'action': '改动', 'player_fields': [
                {'field': 'Name_lang', 'label': '名称', 'before': '已核旧名', 'after': '已核新名'},
            ]},
        ]
        report = WowInstanceChangeReport.objects.create(
            channel='build', source_id=126, branch=PTR, title='法术名称回放', status='published',
            document=document, published_at=timezone.now(),
        )
        detail = reverse('portal_wow_instance_change', args=[report.pk])
        for params in ({}, {'q': '104'}, {'q': '烈焰撕咬'}):
            with self.subTest(params=params):
                result = self.client.get(detail, params)
                self.assertContains(result, '<h5>烈焰撕咬</h5>', count=1, html=True)
                self.assertNotContains(result, '当前名称 <strong>烈焰撕咬</strong>')
                self.assertContains(result, '当前名称 <strong>回响别名</strong>')
                self.assertContains(result, '<del>已核旧名</del>')
                self.assertContains(result, '<ins>已核新名</ins>')
                self.assertNotContains(result, '旧值未核实')
        self.assertContains(self.client.get(detail, {'verify': 1}), 'Spell #104')

    def test_old_report_search_uses_verified_spell_labels_without_rewriting_the_document(self):
        tables = journal()
        tables['JournalEncounterSection'][30].update(SpellID=1318610)
        tables['JournalEncounterSection'][32].update(SpellID=101, Title_lang='秩序武器', BodyText_lang='旧说明')
        edited = deepcopy(tables)
        edited['JournalEncounterSection'][32]['BodyText_lang'] = '新说明'
        old = Source(tables)
        new = Source(edited)
        old.names = new.names = lambda ids: {1318610: 'Celestial Static'}
        data = build_projection(
            self.build_event(), lambda _, build: old if build == OLD else new,
            ['SpellEffect', 'JournalEncounterSection'],
            lambda *args: [row(88, SpellID=1318610, DifficultyID=16, EffectBasePointsF=22.5, Action='added')],
        )
        spells = {spell['id']: spell for instance in data['instances'] for unit in instance['units']
                  for spell in unit['spells']}
        self.assertEqual(spells[1318610]['name'], '天界静电')
        self.assertEqual(spells[1318610]['name_original'], 'Celestial Static')
        self.assertEqual(spells[101]['name'], '法术 #101')

        # 回放 924fb094 已发布的结构和只含原名的索引。
        for spell in spells.values():
            original = spell.pop('name_original')
            spell.pop('name_build')
            spell['name'] = original or '秩序武器'
            for item in spell['records']:
                item['spell_name'] = item.pop('spell_name_original')
        selected = WowInstanceChangeReport.objects.create(
            channel='build', source_id=123, branch=PTR, title='副本更新', status='published', has_dungeon=True,
            published_at=timezone.now(), document=data, search_text=' 101 1318610 Celestial Static 秩序武器 ',
        )
        collision = deepcopy(data)
        renamed = next(spell for instance in collision['instances'] for unit in instance['units']
                       for spell in unit['spells'] if spell['id'] == 1318610)
        renamed['name'] = 'Different Static'
        renamed['records'][0]['spell_name'] = 'Different Static'
        wrong = WowInstanceChangeReport.objects.create(
            channel='build', source_id=124, branch=PTR, title='另一份报告', status='published',
            published_at=timezone.now(), document=collision, search_text=selected.search_text,
        )
        listing = reverse('portal_wow_updates')
        detail = reverse('portal_wow_instance_change', args=[selected.pk])
        for name in ('天界静电', 'Celestial Static', '1318610'):
            self.assertContains(self.client.get(listing, {'instance_q': name}), detail)
            self.assertContains(self.client.get(detail, {'q': name}), '天界静电')
        localized = self.client.get(listing, {'instance_q': '静电'})
        self.assertContains(localized, detail)
        self.assertNotContains(localized, reverse('portal_wow_instance_change', args=[wrong.pk]))
        self.assertNotContains(self.client.get(detail), '秩序武器</')
        self.assertContains(self.client.get(detail), '法术 #101')
        selected.refresh_from_db()
        self.assertEqual(selected.document, json.loads(json.dumps(data)))

    def test_catalogue_requires_product_version_and_original_name(self):
        self.assertEqual(spell_display_name(PTR, NEW, 1319739, 'Titanic Barrage'), '泰坦之力弹幕射击')
        self.assertEqual(spell_display_name(PTR, NEW, 1319895, 'Lockdown Network'), '封锁网络')
        self.assertEqual(spell_display_name(PTR, NEW, 1319895, 'Renamed Network'), 'Renamed Network')
        self.assertEqual(spell_display_name('wow', NEW, 1319895, 'Lockdown Network'), 'Lockdown Network')
        self.assertEqual(spell_display_name(PTR, '12.3.0.71330', 1319895, 'Lockdown Network'), 'Lockdown Network')
        self.assertEqual(spell_display_name(PTR, NEW, 1321578, 'Lockdown Network'), 'Lockdown Network')

    def make_hotfix(self, facts):
        return WowHotfixReport.objects.create(
            branch=PTR, locale='enUS', region_id=57, from_push=10, to_push=11, build_str=NEW,
            collection_complete=True, entry_count=len(facts), source_facts_json=json.dumps(facts),
            class_spell_count=2, class_content_html_path='portal/reports/class.html',
            content_html_path='portal/reports/full.html',
        )

    def build_event(self):
        return WowWagoBuildEvent.objects.create(
            branch=PTR, locale='enUS', from_build=OLD, to_build=NEW, status='no_class_change',
            changed_tables_json='["SpellEffect", "JournalEncounterSection"]',
        )

    def test_build_trigger_difficulty_shared_nodes_and_ownership(self):
        old_tables = journal()
        new_tables = journal()
        new_tables['JournalEncounterSection'][32]['BodyText_lang'] = '席卷整个房间。'
        new_tables['JournalEncounterSection'][33] = row(33, JournalEncounterID=21, SpellID=105, Title_lang='裂地')
        old_tables['JournalEncounterSection'][34] = row(34, JournalEncounterID=21, SpellID=106, Title_lang='旧技能')
        edges = [row(71, SpellID=101, EffectTriggerSpell=102, DifficultyID=16),
                 row(72, SpellID=102, EffectTriggerSpell=101, DifficultyID=0)]
        sources = {OLD: Source(old_tables, edges), NEW: Source(new_tables, edges)}
        diffs = [
            row(76, Action='changed', SpellID=102, DifficultyID=16, EffectBasePointsF=8,
                oldData=row(76, SpellID=102, DifficultyID=16, EffectBasePointsF=12)),
            row(77, Action='changed', SpellID=102, DifficultyID=14, EffectBasePointsF=22,
                oldData=row(77, SpellID=102, DifficultyID=14, EffectBasePointsF=12)),
            row(78, Action='added', SpellID=999, DifficultyID=16, Name_lang='泰坦弹幕'),
        ]
        document = build_projection(self.build_event(), lambda _, build: sources[build],
                                    ['SpellEffect', 'JournalEncounterSection'], lambda *args: diffs)
        written = {record['id']: (instance, unit, spell, record) for instance, unit, spell, record in records(document)}
        self.assertEqual(set(written), {32, 33, 34, 76})
        instance, unit, spell, record = written[76]
        self.assertEqual((instance['kind'], unit['id'], spell['id'], record['spell_id'], record['difficulties']),
                         ('raid', 20, 101, 102, ['史诗']))
        self.assertEqual([r['record_id'] for r in record['evidence']['after_relations']], [30, 31])
        self.assertEqual(record['evidence']['after_relations'][0]['trigger_records'], (71,))
        self.assertEqual(written[33][3]['action'], '新增')
        self.assertEqual(written[34][3]['action'], '移除')
        self.assertTrue(written[32][0]['mplus'])

    def test_hotfix_proof_and_removed_record_remain_independent(self):
        facts = [
            fact(501, 'SpellTargetRestrictions', 357163, row(357163, SpellID=101, MaxTargets=3)),
            fact(502, 'SpellMisc', 60, row(60, SpellID=101, Speed=5), before=row(60, SpellID=101, Speed=2)),
            fact(503, 'JournalEncounterSection', 31, None, status=2),
            fact(504, 'SpellEffect', 199, row(199, SpellID=999, Effect=1)),
        ]
        original = self.make_hotfix(facts)
        source = Source(journal(), baseline=[row(357163, SpellID=101, MaxTargets=2)])
        document = hotfix_projection(original, lambda *_: source)
        written = {record['id']: record for _, _, _, record in records(document)}
        self.assertEqual(set(written), {31, 60, 357163})
        self.assertEqual(written[60]['proof'], 'previous')
        self.assertEqual(written[31]['action'], '移除记录')
        self.assertEqual(written[357163]['proof'], 'baseline')
        self.assertEqual(written[357163]['fields'][0]['before'], 2)
        self.assertEqual(len(written[357163]['evidence']['after_relations']), 1)
        original.refresh_from_db()
        self.assertEqual(original.class_spell_count, 2)
        self.assertEqual(json.loads(original.source_facts_json), facts)

    def test_typed_tooltip_reference_keeps_difficulty_and_does_not_follow_condition_id(self):
        tables = journal()
        tables['JournalEncounterSection'][30]['Flags'] = 0
        tables['JournalEncounterSection'][31]['Flags'] = 0
        graph = InstanceGraph(tables, [], texts={101: row(
            101, Description_lang='$?a999[$?DIFF16[造成$1322677s1点伤害。][造成$1322678s1点伤害。]][]',
        )})
        heroic = row(1358563, SpellID=1322677, DifficultyID=14)
        mythic = row(1358563, SpellID=1322677, DifficultyID=16)
        self.assertFalse(graph.relations('SpellEffect', heroic))
        self.assertFalse(graph.relations('SpellEffect', row(1, SpellID=999)))
        self.assertEqual({r.text_references for r in graph.relations('SpellEffect', mythic)},
                         {((101, 'Description_lang', '$1322677s1'),)})

    def test_mdt_requires_same_version_and_explicit_npc_and_spell(self):
        version = MythicDungeonDataVersion.objects.create(
            key='test', label='已验证路线', game_version=NEW, source_name='MythicDungeonTools',
            metadata={'source_digest': 'a' * 64, 'spell_snapshot': {'client_tooltips': {
                'client_version': '12.2.0', 'client_build': '71330', 'client_locale': 'zhCN',
                'manifest_hash': 'b' * 64,
            }}},
        )
        zone = MythicDungeon.objects.create(data_version=version, key='zone', name='测试副本', map_id=51)
        enemy = MythicDungeonEnemy.objects.create(dungeon=zone, key='npc', npc_id=9901, name='守卫', name_zh='石像守卫')
        spell = MythicDungeonAbility.objects.create(enemy=enemy, spell_id=112233, name='喷火',
                                                   metadata={'source': 'MythicDungeonTools'})
        MythicDungeonAbility.objects.create(enemy=enemy, spell_id=112234, name='喷火',
                                           metadata={'source': 'LMonitorAbilitySupplement'})
        graph = InstanceGraph(journal(), [], mdt_relations('wow', NEW))
        [relation] = graph.relations('SpellEffect', row(1, SpellID=112233, DifficultyID=8))
        self.assertEqual((relation.owner.unit_id, relation.record_id, relation.source_digest),
                         (9901, spell.pk, 'a' * 64))
        self.assertFalse(graph.relations('SpellEffect', row(1, SpellID=112234)))
        self.assertFalse(mdt_relations('wow', OLD))
        self.assertFalse(mdt_relations(PTR, NEW))

    def test_parent_difficulty_scopes_merge_without_promoting_common_record_to_mythic_only(self):
        tables = journal()
        sections = tables['JournalEncounterSection']
        sections[130] = row(130, JournalEncounterID=20, SpellID=0, Flags=2)
        sections[131] = row(131, JournalEncounterID=20, SpellID=0, Flags=2)
        sections[30].update(Flags=0, ParentSectionID=130)
        sections[31].update(Flags=0, ParentSectionID=131)
        tables['JournalSectionXDifficulty'] = {
            150: row(150, JournalEncounterSectionID=130, DifficultyID=16),
            151: row(151, JournalEncounterSectionID=131, DifficultyID=14),
        }
        graph = InstanceGraph(tables, [])
        regular = graph.relations('SpellMisc', row(123, SpellID=101, DifficultyID=0))
        self.assertEqual({r.difficulties for r in regular}, {(14,), (16,)})
        [mythic] = graph.relations('SpellEffect', row(125, SpellID=101, DifficultyID=16))
        self.assertEqual((mythic.section_path, mythic.difficulty_records), ((130, 30), (150,)))

    def test_journal_keystone_link_can_precede_map_difficulty(self):
        tables = journal()
        tables['MapDifficulty'][50]['DifficultyID'] = 23
        tables['Difficulty'][23] = row(23, Name_lang='史诗')
        tables['JournalEncounterSection'][32]['Flags'] = 2
        tables['JournalSectionXDifficulty'].update({
            601: row(601, JournalEncounterSectionID=32, DifficultyID=8),
            602: row(602, JournalEncounterSectionID=32, DifficultyID=23),
        })
        graph = InstanceGraph(tables, [])
        [scope] = graph.relations('SpellEffect', row(1, SpellID=104))
        self.assertEqual(scope.difficulties, (8, 23))
        self.assertTrue(graph.instances[1]['mplus'])

    def test_scheduler_retry_empty_and_public_access(self):
        event = self.build_event()
        report = self.make_hotfix([fact(1, 'Spell', 999, row(999, Description_lang='非副本'))])
        source = Source(journal())
        result = hotfix_projection(report, lambda *_: source)
        build_source = Source(journal())
        build_source.tables['JournalEncounterSection'][30]['BodyText_lang'] = '大量伤害'
        build = build_projection(event, lambda _, version: build_source if version == NEW else source,
                                 ['JournalEncounterSection'], lambda *args: [])

        with patch('botend.services.wow_instance_publication.make_document',
                   side_effect=[ValueError('SpellEffect 来源暂不可用'), result, build]) as generate:
            process_recent(None, PTR, 'enUS', hotfix_locale='enUS')
            queued = WowInstanceChangeReport.objects.get(channel='build')
            self.assertEqual(queued.status, 'retry')
            self.assertIn('SpellEffect', queued.error)
            self.assertEqual(WowInstanceChangeReport.objects.get(channel='hotfix').status, 'empty')
            process_recent(None, PTR, 'enUS', hotfix_locale='enUS')
            self.assertEqual(generate.call_count, 2)
            WowInstanceChangeReport.objects.filter(pk=queued.pk).update(next_attempt_at=timezone.now())
            process_recent(None, PTR, 'enUS', hotfix_locale='enUS')
            self.assertEqual(publish('build', event, None).pk, queued.pk)
            self.assertEqual(generate.call_count, 3)
        child = WowInstanceChangeReport.objects.get(channel='build', status='published')
        self.assertEqual(child.scope, 'raid')
        detail = reverse('portal_wow_instance_change', args=[child.pk])
        listing = reverse('portal_wow_updates')
        response = self.client.get(listing, {'instance_kind': 'raid', 'instance_branch': PTR, 'instance_q': '101'})
        self.assertContains(response, detail)
        self.assertNotContains(self.client.get(listing, {'instance_kind': 'mplus'}), detail)
        self.assertNotContains(self.client.get(listing, {'instance_branch': 'wow'}), detail)
        self.assertContains(self.client.get(detail, {'q': '101'}), '大量伤害')
        self.assertNotContains(self.client.get(detail, {'q': '10'}), '大量伤害')
        self.assertContains(self.client.get(detail), '核查来源记录')
        self.assertEqual(self.client.get(reverse('portal_wow_instance_change', args=[
            WowInstanceChangeReport.objects.get(channel='hotfix').pk])).status_code, 404)

    def mixed_document(self, event):
        return build_projection(event, lambda *_: Source(journal()), ['SpellEffect'], lambda *args: [
            row(404, SpellID=104, EffectBasePointsF=18, Action='added'),
            row(505, SpellID=101, EffectBasePointsF=22, Action='added'),
        ])

    def test_independent_build_and_hotfix_jobs_with_one_source_read_and_retry(self):
        from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
        from botend.plugin_sync import sync_monitortasks_from_plugin_list, monitor_scope_key
        from botend.services.wow_instance_publication import publish_pending

        build = self.build_event()
        hotfix = self.make_hotfix([
            fact(502, 'SpellMisc', 60, row(60, SpellID=101, Speed=5), before=row(60, SpellID=101, Speed=2)),
            fact(503, 'SpellMisc', 61, row(61, SpellID=104, Speed=6), before=row(61, SpellID=104, Speed=4)),
        ])
        documents = [self.mixed_document(build), hotfix_projection(hotfix, lambda *_: Source(journal()))]
        base = MonitorTask.objects.create(type=0, name='WagoSkillDiffMonitor', target='wow', env_limit=1)
        sync_monitortasks_from_plugin_list([WagoSkillDiffMonitor])
        dungeon = MonitorTask.objects.get(name='WagoDungeonChangeMonitor')
        raid = MonitorTask.objects.get(name='WagoRaidChangeMonitor')
        self.assertEqual(len({monitor_scope_key(t) for t in (base, dungeon, raid)}), 3)
        self.assertEqual((dungeon.env_limit, raid.env_limit), (1, 1))
        MonitorTask.objects.filter(pk=raid.pk).update(is_active=False, wait_time=7200)
        sync_monitortasks_from_plugin_list([WagoSkillDiffMonitor])
        raid.refresh_from_db()
        self.assertEqual((raid.is_active, raid.wait_time), (False, 7200))
        base._monitor_task_lease_owner = 'test'
        jobs = WowInstanceChangeReport.objects
        with patch('botend.services.wow_instance_publication.make_document', side_effect=documents) as generate:
            for _ in range(2):
                process_recent(WagoSkillDiffMonitor(None, base), PTR, 'enUS', hotfix_locale='enUS')
            self.assertEqual(jobs.filter(status='pending').count(), 4)
            with patch('botend.services.wow_instance_publication.report_title', side_effect=ValueError('模拟错误')):
                self.assertFalse(WagoSkillDiffMonitor(None, dungeon).scan(dungeon.target))
            self.assertEqual(jobs.filter(scope='dungeon', status='retry').count(), 2)
            self.assertTrue(WagoSkillDiffMonitor(None, raid).scan(raid.target))
            self.assertEqual(jobs.filter(status='published', scope='raid').count(), 2)
            self.assertEqual(jobs.filter(status='published', scope='dungeon').count(), 0)
            jobs.filter(scope='dungeon').update(next_attempt_at=timezone.now())
            self.assertTrue(publish_pending('dungeon'))
            self.assertTrue(publish_pending('raid'))
            self.assertEqual(generate.call_count, 2)
        self.assertEqual(jobs.filter(status='published').count(), 4)
        for child in jobs.filter(status='published'):
            d = child.scope == 'dungeon'
            self.assertEqual((child.has_dungeon, child.has_mplus, child.has_raid), (d, d, not d))
            self.assertEqual([i['kind'] for i in child.document['instances']], [child.scope])
            self.assertEqual([child.document[k] for k in ('instance_count','skill_count','boss_count','record_count')],
                             [1, 1, 1, 1])
            self.assertNotIn('齿轮堡' if d else '时光地窟', child.search_text + child.title)
        for kind, q, expected in [('mplus', '时光地窟', 2), ('raid', '齿轮堡', 2),
                                  ('dungeon', '齿轮堡', 0), ('raid', '104', 0)]:
            response = self.client.get(reverse('portal_wow_updates'), {'kind': kind, 'q': q})
            self.assertEqual(len(response.context['report_page']), expected)

    def test_history_split_replay_and_original_evidence_links(self):
        event = self.build_event()
        document = self.mixed_document(event)
        jobs = WowInstanceChangeReport.objects
        original = jobs.create(channel='build', source_id=event.pk, branch=PTR, status='published',
                               has_raid=True, has_dungeon=True, has_mplus=True, published_at=timezone.now(),
                               document=document)
        original.refresh_from_db()
        frozen = original.document
        call_command('split_instance_reports', stdout=StringIO())
        self.assertEqual(jobs.count(), 1)
        for _ in range(2):
            call_command('split_instance_reports', '--apply', stdout=StringIO())
        original.refresh_from_db()
        self.assertEqual(original.status, 'archived')
        self.assertEqual(original.document, frozen)
        children = jobs.filter(status='published').order_by('scope')
        self.assertEqual([c.scope for c in children], ['dungeon', 'raid'])
        self.assertEqual([c.document['instances'][0] for c in children], frozen['instances'])
        self.assertTrue(all(c.published_at == original.published_at for c in children))
        old_url = reverse('portal_wow_instance_change', args=[original.pk])
        page = self.client.get(old_url)
        for child in children:
            self.assertContains(page, reverse('portal_wow_instance_change', args=[child.pk]))
        ids = [item['id'] for item in frozen['instances']]
        self.assertContains(page, f'id="original-instances" type="application/json">{json.dumps(ids)}</script>')
        deep = self.client.get(old_url, {'instance': ids[1], 'verify': '1'})
        self.assertEqual(deep.url, reverse('portal_wow_instance_change', args=[children[1].pk])
                         + f'?instance={ids[1]}&verify=1#instance-0')
        evidence = self.client.get(old_url, {'verify': '1', 'evidence': '1.0.0.0'}, follow=True)
        self.assertEqual(evidence.context['report'].pk, children[1].pk)
        self.assertContains(evidence, 'SpellEffect #505')
        self.assertNotContains(evidence, '时光地窟')
        replay = StringIO()
        call_command('replay_wow_instance_changes', '--build-event', str(event.pk), '--apply', stdout=replay)
        self.assertEqual([r['public_id'] for r in json.loads(replay.getvalue())['reports']], [c.pk for c in children])
        self.assertEqual(jobs.count(), 3)

    @patch('botend.services.wow_instance_storage.PACK_AT', 1)
    def test_large_archive_is_read_only_and_packed_reports_support_all_readers(self):
        from botend.services.wow_instance_storage import unpack_document
        from botend.management.commands.publish_instance_icons import published_reports
        event = self.build_event()
        document = self.mixed_document(event)
        original = WowInstanceChangeReport.objects.create(
            channel='build', source_id=event.pk, branch=PTR, status='published',
            has_raid=True, has_dungeon=True, has_mplus=True, published_at=timezone.now(), document=document)
        with CaptureQueriesContext(connection) as queries:
            call_command('split_instance_reports', '--apply', '--report-id', str(original.pk), stdout=StringIO())
        self.assertFalse(any(q['sql'].startswith('UPDATE') and 'wowinstancechangereport' in q['sql'] for q in queries))
        call_command('split_instance_reports', '--apply', stdout=StringIO())
        original.refresh_from_db()
        self.assertEqual(original.status, 'published')
        self.assertEqual(WowInstanceChangeReport.objects.count(), 3)
        parts = list(WowInstanceChangeReport.published().order_by('scope'))
        self.assertEqual([p.scope for p in parts], ['dungeon', 'raid'])
        self.assertEqual({p.pk for p in published_reports(None)}, {p.pk for p in parts})
        for i, part in enumerate(parts):
            self.assertIn('units_z', part.document)
            self.assertEqual(unpack_document(part.document)['instances'], [original.document['instances'][i]])
            url = reverse('portal_wow_instance_change', args=[part.pk])
            for params in ({}, {'verify': 1, 'fragment': 0}, {'q': part.document['instances'][0]['name']}):
                expected = 'evidence=0.0.0.0' if 'verify' in params else 'wow-instance-record'
                self.assertContains(self.client.get(url, params), expected)
        old_url = reverse('portal_wow_instance_change', args=[original.pk])
        self.assertContains(self.client.get(old_url), '选择副本改动报告')
        evidence = self.client.get(old_url, {'evidence': '1.0.0.0'}, follow=True)
        self.assertContains(evidence, 'SpellEffect #505')
        self.assertEqual(self.client.get(old_url, {'evidence': '1.0.0.1'}, follow=True).status_code, 404)
        replay = StringIO()
        call_command('replay_wow_instance_changes', '--build-event', str(event.pk), '--apply', stdout=replay)
        self.assertEqual([p['public_id'] for p in json.loads(replay.getvalue())['reports']], [p.pk for p in parts])

    @patch('botend.services.wow_instance_storage.PACK_AT', 1)
    def test_deferred_scopes_keep_the_packed_body_through_publication(self):
        from botend.services.wow_instance_publication import publish_pending
        from botend.services.wow_instance_storage import unpack_document
        event = self.build_event()
        document = self.mixed_document(event)
        with patch('botend.services.wow_instance_publication.make_document', return_value=document):
            publish('build', event, None, defer=True)
        frozen = {row.scope: row.document['units_z']
                  for row in WowInstanceChangeReport.objects.filter(status='pending')}
        for index, scope in enumerate(('dungeon', 'raid')):
            self.assertTrue(publish_pending(scope))
            row = WowInstanceChangeReport.published().get(scope=scope)
            self.assertEqual(row.document['units_z'], frozen[scope])
            self.assertEqual(unpack_document(row.document)['instances'], json.loads(json.dumps(
                [document['instances'][index]])))

    def test_management_command_checks_frozen_digest_before_write(self):
        report = self.make_hotfix([fact(1, 'Spell', 999, row(999, Description_lang='未归属'))])
        from django.core.management.base import CommandError
        with self.assertRaisesMessage(CommandError, '摘要不符'):
            call_command('replay_wow_instance_changes', '--hotfix-report', str(report.pk),
                         '--expected-facts-sha256', '0' * 64, '--apply', stdout=StringIO())
        self.assertFalse(WowInstanceChangeReport.objects.exists())

    def test_status_lease_and_missing_decoding_do_not_publish(self):
        original = self.make_hotfix([fact(1, 'SpellEffect', 9, None)])
        row = WowInstanceChangeReport.objects.create(
            channel='hotfix', branch=PTR, source_id=original.pk,
            status='processing', next_attempt_at=timezone.now() + timedelta(minutes=5),
        )
        with patch('botend.services.wow_instance_publication.make_document') as generate:
            self.assertEqual(publish('hotfix', original, None, replay=True).status, 'processing')
            generate.assert_not_called()
        WowInstanceChangeReport.objects.filter(pk=row.pk).update(next_attempt_at=timezone.now())
        source = Source(journal())
        with patch('botend.services.wow_instance_publication.InstanceSource', return_value=source):
            row = publish('hotfix', original, None)
        self.assertEqual(row.status, 'retry')
        self.assertIn('SpellEffect #9', row.error)
        self.assertFalse(row.document)

    def test_due_retry_and_new_events_each_progress_after_discovery_window(self):
        original = self.build_event()
        jobs = WowInstanceChangeReport.objects
        failed = jobs.create(channel='build', branch=PTR, source_id=original.pk, status='retry',
                             next_attempt_at=timezone.now() - timedelta(minutes=1))
        jobs.filter(pk=failed.pk).update(queued_at=timezone.now() - timedelta(days=20))
        success = build_projection(original, None, [], None)

        def generate(channel, source, monitor, **options):
            if source.pk == original.pk:
                raise ValueError('长期缺少同构建来源')
            return success

        with patch('botend.services.wow_instance_publication.make_document', side_effect=generate) as build:
            for index in range(1, 4):
                event = WowWagoBuildEvent.objects.create(
                    branch=PTR, locale='enUS', from_build=NEW, to_build=f'12.2.0.7133{index}',
                    status='no_class_change', changed_tables_json='[]',
                )
                if index == 1:
                    WowWagoBuildEvent.objects.filter(pk=event.pk).update(
                        created_at=timezone.now() - timedelta(days=15))
                jobs.filter(pk=failed.pk).update(next_attempt_at=timezone.now() - timedelta(minutes=1))
                process_recent(None, PTR, 'enUS', hotfix_locale='enUS')
                self.assertEqual(jobs.get(source_id=event.pk).status, 'empty')
                self.assertEqual(jobs.get(pk=failed.pk).status, 'retry')
        self.assertEqual(build.call_count, 6)
