import html
import json
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, TestCase, override_settings

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoDiffUnavailable, WagoSkillDiffMonitor
from botend.models import WowInstanceIcon, WowSpellSnapshot, WowSpellSnapshotState, WowWagoMonitorState
from botend.portal.api import _state_to_dict
from botend.services.wago_db2.client import WagoDB2Client


OLD = '12.1.5.70340'
NEW = '12.2.0.71269'
OLD_SPELL = (
    'ID,NameSubtext_lang,Description_lang,AuraDescription_lang\n'
    '1,,Stable description,Stable aura\n2,,Same description,Same aura\n'
    '3,,Old description,Aura\n4,,Removed description,Removed aura\n'
)
OLD_NAMES = 'ID,Name_lang\n1,Stable\n2,Old name\n3,Described\n4,Removed\n'
NEW_SPELL = (
    'ID,Name_lang,NameSubtext_lang,Description_lang,AuraDescription_lang\n'
    '1,Stable,,Stable description,Stable aura\n2,New name,,Same description,Same aura\n'
    '3,Described,,New description,Aura\n5,Added,,Added description,Added aura\n'
)
PLACEHOLDER_FIELDS = tuple(f'Field_12_2_0_71269_{index:03}_lang' for index in range(4))
PLACEHOLDER_HEADER = 'ID,' + ','.join(PLACEHOLDER_FIELDS)
CANONICAL_HEADER = NEW_SPELL.splitlines()[0]
SHIELD_DESCRIPTION = 'Shields an ally for $d, absorbing $s1 damage.'
SHIELD_AURA = 'Absorbs $w1 damage.'


def inertia(props):
    return f'<div data-page="{html.escape(json.dumps({"props": props}), quote=True)}"></div>'


class CsvResponse:
    def __init__(self, table, build, data):
        self.status_code = 200 if data is not None else 400
        self.text = data if data is not None else '{"errors":"Table not found."}'
        self.headers = {'Content-Type': 'text/csv' if data is not None else 'application/json',
                        'Content-Disposition': f'attachment; filename="{table}.{build}.csv"'}

    def iter_content(self, chunk_size):
        yield self.text.encode('utf-8')

    def close(self):
        pass


class SchemaFixture:
    def __init__(self, monitor, exports=None, totals=None, diff_total=20000, diff_rows=None):
        self.monitor = monitor
        self.exports = exports if exports is not None else {
            ('spell', OLD): OLD_SPELL, ('spellname', OLD): OLD_NAMES,
            ('spell', NEW): NEW_SPELL, ('spellname', NEW): None,
        }
        self.totals = totals or {}
        self.diff_total = diff_total
        self.diff_rows = diff_rows if diff_rows is not None else [
            {'ID': '2', 'Name_lang': 'New name', 'Action': 'changed', 'oldData': {'ID': '2'}},
        ]
        self.requests = []

    def pages(self, url, **kwargs):
        path = urlsplit(url)
        table, *tail = path.path.removeprefix('/db2/').lower().split('/')
        params = parse_qs(path.query)
        self.requests.append((table, *tail))
        if tail == ['diff'] and table == 'spell':
            return inertia({'entries': {'total': self.diff_total, 'current_page': 1, 'data': self.diff_rows}})
        if not tail:
            build, locale = params['build'][0], params['locale'][0]
            export = self.exports[table, build]
            total = self.totals.get((table, build), len(export.splitlines()) - 1)
            return inertia({'filters': {'build': build, 'locale': locale}, 'data': {'total': total}})
        raise AssertionError(url)

    def csv(self, url, *, stream, timeout):
        if not stream:
            raise AssertionError(url)
        path = urlsplit(url)
        table = path.path.removeprefix('/db2/').removesuffix('/csv')
        build = parse_qs(path.query)['build'][0]
        return CsvResponse(table, build, self.exports[table.lower(), build])

    def mocked(self):
        stack = ExitStack()
        stack.enter_context(patch.object(self.monitor, '_http_get_text', side_effect=self.pages))
        stack.enter_context(patch.object(self.monitor._http_session, 'get', side_effect=self.csv))
        return stack


class WagoCsvSchemaTests(SimpleTestCase):
    def setUp(self):
        self.monitor = WagoSkillDiffMonitor(None, SimpleNamespace())

    @override_settings(WAGO_SKILL_DIFF_MAX_CSV_DIFF_ROWS=4, WAGO_SKILL_DIFF_MAX_DIFF_ROWS=10000)
    def test_spell_merge_keeps_exact_diffs_on_large_and_small_web_pages(self):
        for total in (20000, 1):
            with self.subTest(total=total), SchemaFixture(self.monitor, diff_total=total).mocked():
                rows = {row['ID']: row for row in self.monitor._fetch_db2_diff_rows('Spell', OLD, NEW)}
            self.assertEqual({key: row['Action'] for key, row in rows.items()},
                             {'2': 'changed', '3': 'changed', '4': 'removed', '5': 'added'})
            self.assertEqual((rows['2']['oldData']['Name_lang'], rows['2']['Name_lang']), ('Old name', 'New name'))
            self.assertEqual((rows['3']['oldData']['Description_lang'], rows['3']['Description_lang']),
                             ('Old description', 'New description'))
            self.assertEqual(rows['4']['oldData']['Name_lang'], 'Removed')
            self.assertEqual(rows['5']['Name_lang'], 'Added')

        with SchemaFixture(self.monitor).mocked():
            reverse = {row['ID']: row for row in self.monitor._fetch_db2_diff_rows_from_csv('Spell', NEW, OLD, 4)}
        self.assertEqual({key: row['Action'] for key, row in reverse.items()},
                         {'2': 'changed', '3': 'changed', '4': 'added', '5': 'removed'})
        self.assertEqual(reverse['2']['Name_lang'], 'Old name')

    def test_incomplete_spellname_count_or_unmatched_id_fails_closed(self):
        fixture = SchemaFixture(self.monitor, totals={('spellname', OLD): 5})
        with fixture.mocked(), self.assertRaisesRegex(WagoDiffUnavailable, 'incomplete SpellName'):
            self.monitor._fetch_db2_diff_rows_from_csv('Spell', OLD, NEW, 50)

    def test_placeholder_spell_export_matches_canonical_diff(self):
        fixture = SchemaFixture(self.monitor)
        fixture.exports['spell', OLD] += f'17,,"{SHIELD_DESCRIPTION}",{SHIELD_AURA}\n'
        fixture.exports['spellname', OLD] += '17,Power Word: Shield\n'
        canonical = NEW_SPELL + f'17,Power Word: Shield,,"{SHIELD_DESCRIPTION}",{SHIELD_AURA}\n'
        fixture.exports['spell', NEW] = canonical
        with fixture.mocked():
            expected = self.monitor._fetch_db2_diff_rows_from_csv('spell', OLD, NEW, 4)
            fixture.exports['spell', NEW] = canonical.replace(CANONICAL_HEADER, PLACEHOLDER_HEADER, 1)
            self.assertTrue(self.monitor._spellname_merged_into_spell(NEW))
            actual = self.monitor._fetch_db2_diff_rows_from_csv('spell', OLD, NEW, 4)
        self.assertEqual(actual, expected)
        self.assertEqual([row['ID'] for row in actual], ['2', '3', '5', '4'])
        fields = ('Name_lang', 'Description_lang')
        self.assertEqual(self.monitor._diff_fields(fields, actual[0]['oldData'], actual[0]), [
            {'field': 'Name_lang', 'before': 'Old name', 'after': 'New name'},
        ])
        self.assertEqual(self.monitor._diff_fields(fields, actual[1]['oldData'], actual[1]), [
            {'field': 'Description_lang', 'before': 'Old description', 'after': 'New description'},
        ])

    def test_small_web_diff_with_placeholders_on_either_side_uses_csv(self):
        placeholder = dict(zip(PLACEHOLDER_FIELDS, ('Old', '', 'description', 'aura')))
        for fields, old_fields in ((placeholder, {}), ({}, placeholder)):
            with self.subTest(fields=fields):
                fixture = SchemaFixture(self.monitor, diff_total=1, diff_rows=[
                    {'ID': 17, 'Action': 'changed', 'oldData': {'ID': 17, **old_fields}, **fields},
                ])
                fixture.exports['spell', NEW] = NEW_SPELL.replace(CANONICAL_HEADER, PLACEHOLDER_HEADER, 1)
                with fixture.mocked():
                    rows = self.monitor._fetch_db2_diff_rows('Spell', OLD, NEW)
                self.assertEqual(rows[0]['Name_lang'], 'New name')
                self.assertEqual(rows[0]['oldData']['Name_lang'], 'Old name')

    def test_incomplete_mixed_or_other_table_placeholders_remain_raw(self):
        for table, fields in (
            ('Spell', PLACEHOLDER_FIELDS[:-1]),
            ('Spell', (*PLACEHOLDER_FIELDS[:-1], 'Field_12_2_0_71270_003_lang')),
            ('Spell', (*PLACEHOLDER_FIELDS, 'NameSubtext_lang')),
            ('SpellDuration', PLACEHOLDER_FIELDS),
        ):
            with self.subTest(table=table, fields=fields):
                header = ('ID', *fields)
                export = ','.join(header) + '\n17,' + ','.join('text' for _ in fields) + '\n'
                fixture = SchemaFixture(self.monitor, {(table.lower(), NEW): export})
                output_fields = set()
                with fixture.mocked():
                    rows = list(self.monitor._iter_db2_csv_rows(table, NEW, fields_out=output_fields))
                self.assertEqual(output_fields, set(header))
                self.assertEqual(rows, [{'ID': '17', **dict.fromkeys(fields, 'text')}])

    def test_spellname_lookup_falls_back_to_placeholder_spell_row(self):
        placeholder = {'ID': 17, **dict(zip(PLACEHOLDER_FIELDS, (
            'Power Word: Shield', '', SHIELD_DESCRIPTION, SHIELD_AURA,
        )))}
        page = inertia({'filters': {'build': NEW, 'locale': 'enUS'}, 'data': {'data': [placeholder]}})
        with patch.object(self.monitor, '_http_get_text', side_effect=['', page]), patch(
                'botend.controller.plugins.wow.WagoSkillDiffMonitor.requests.get', side_effect=[
                    SimpleNamespace(status_code=400), SimpleNamespace(status_code=200, content=page.encode('utf-8')),
                ]):
            row = self.monitor._fetch_db2_row_by_id('SpellName', NEW, 17)
            requests_row = self.monitor._fetch_db2_row_by_id_requests('SpellName', NEW, 17, locale_override='enUS')
        self.assertEqual(row, requests_row)
        self.assertEqual(row, {'ID': 17, 'Name_lang': 'Power Word: Shield', 'NameSubtext_lang': '',
                               'Description_lang': SHIELD_DESCRIPTION, 'AuraDescription_lang': SHIELD_AURA})

        fixture = SchemaFixture(self.monitor)
        fixture.exports['spellname', OLD] = OLD_NAMES.replace('2,Old name', '6,Wrong ID')
        with fixture.mocked(), self.assertRaisesRegex(WagoDiffUnavailable, 'SpellName missing ID 2'):
            self.monitor._fetch_db2_diff_rows_from_csv('Spell', OLD, NEW, 50)

    def test_defaults_in_added_or_removed_columns_do_not_create_row_or_field_changes(self):
        exports = {
            ('spellduration', OLD): 'ID,Duration\n1,10\n2,20\n3,30\n4,\n',
            ('spellduration', NEW): 'ID,Duration,DurationPerLevel\n1,10,0\n2,20,\n3,30,100\n4,0,0.0\n',
        }
        with SchemaFixture(self.monitor, exports).mocked():
            for old, new, expected in (
                (OLD, NEW, [{'field': 'DurationPerLevel', 'before': '', 'after': '100'}]),
                (NEW, OLD, [{'field': 'DurationPerLevel', 'before': '100', 'after': ''}]),
            ):
                rows = self.monitor._fetch_db2_diff_rows_from_csv('SpellDuration', old, new, 2)
                self.assertEqual([row['ID'] for row in rows], ['3', '4'])
                fields = ('Duration', 'DurationPerLevel')
                self.assertEqual(self.monitor._diff_fields(fields, rows[0]['oldData'], rows[0]), expected)
                self.assertEqual(self.monitor._diff_fields(fields, rows[1]['oldData'], rows[1]), [{
                    'field': 'Duration', 'before': '' if new == NEW else '0', 'after': '0' if new == NEW else '',
                }])
                self.assertEqual(self.monitor._filter_diff_fields('spellduration', expected), expected)

    def test_exact_spellname_lookups_fall_back_on_same_build_and_locale(self):
        def transport(url, **kwargs):
            path = urlsplit(url)
            params = parse_qs(path.query)
            self.assertEqual(params['filter[ID]'], ['exact:22570'])
            self.assertEqual(params['build'], [NEW])
            locale = params['locale'][0]
            if path.path.endswith('/SpellName'):
                if locale == 'zhCN':
                    return SimpleNamespace(status_code=400, content=b'{"errors":"Table not found."}')
                return inertia({'filters': {'build': NEW, 'locale': locale}, 'data': {'data': []}})
            row = inertia({'filters': {'build': NEW, 'locale': locale}, 'data': {'data': [
                {'ID': 22570, 'Name_lang': '割碎' if locale == 'zhCN' else 'Maim'},
            ]}})
            return SimpleNamespace(status_code=200, content=row.encode('utf-8')) if locale == 'zhCN' else row

        client = WagoDB2Client(build=NEW, locale='enUS', provider=self.monitor)
        self.monitor.locale = 'deDE'
        with patch.object(self.monitor, '_http_get_text', side_effect=transport) as local, patch(
                'botend.controller.plugins.wow.WagoSkillDiffMonitor.requests.get', side_effect=transport) as requests_get:
            self.assertEqual(client.get_row_by_id('SpellName', 22570)['Name_lang'], 'Maim')
            self.assertEqual(self.monitor.locale, 'deDE')
            self.assertEqual(self.monitor._fetch_db2_row_by_id_requests(
                'SpellName', NEW, 22570, locale_override='zhCN')['Name_lang'], '割碎')
        self.assertEqual((local.call_count, requests_get.call_count), (2, 2))

        for build, locale, row in (
            (OLD, 'enUS', {'ID': 22570, 'Name_lang': 'Old'}),
            (NEW, 'deDE', {'ID': 22570, 'Name_lang': 'Wrong locale'}),
            (NEW, 'enUS', {'ID': 1, 'Name_lang': 'Wrong ID'}),
            (NEW, 'enUS', {'ID': 22570, 'Description_lang': 'No name column'}),
        ):
            wrong = inertia({'filters': {'build': build, 'locale': locale}, 'data': {'data': [row]}})
            with self.subTest(row=row), patch.object(self.monitor, '_http_get_text', side_effect=['', wrong]):
                self.assertEqual(client.get_row_by_id('SpellName', 22570), {})

    def test_hotfix_complete_status_labels(self):
        for status, label in (('has_update', '已收录热修（无职业改动）'),
                              ('init_has_update', '初始化：已收录热修')):
            self.assertEqual(_state_to_dict(WowWagoMonitorState(hotfix_last_event_status=status))[
                'hotfix_last_event_status'], label)


@override_settings(WAGO_SKILL_DIFF_MAX_CSV_DIFF_ROWS=4)
class WagoBuildSchemaReportTests(TestCase):
    def setUp(self):
        self.monitor = WagoSkillDiffMonitor(None, SimpleNamespace())
        self.monitor.locale = 'enUS'
        self.fixture = SchemaFixture(self.monitor)
        overrides = {
            '_load_hotfix_set_specs': {},
            '_fetch_changed_db2_tables': {'Spell', 'SpellName'},
            '_load_chr_classes': {11: 'Druid'},
            '_load_chr_specialization_meta': {102: {'class_id': 11, 'name': 'Balance'}},
            '_load_specialization_spells': {i: {102} for i in range(1, 6)},
            '_ensure_spell_names_zh': {},
            '_glm_summary_title': '测试服职业改动',
        }
        for method, result in overrides.items():
            patcher = patch.object(self.monitor, method, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_report_skips_removed_spellname_and_persists_complete_spell_row(self):
        self.fixture.exports['spellmisc', NEW] = (
            'ID,SpellID,DifficultyID,SpellIconFileDataID\n1,2,0,237488\n2,2,8,123\n3,3,0,0\n')
        with self.fixture.mocked(), patch.object(self.monitor, '_fetch_spell_names_concurrent', return_value={}), patch.object(
                self.monitor, '_write_html_report', return_value={'class_count': 1}) as renderer:
            report = self.monitor._generate_report('wowxptr', OLD, NEW)
        self.assertEqual(list(WowInstanceIcon.objects.filter(branch='wowxptr', build=NEW, kind='spell')
                              .values_list('entity_id', 'file_id')), [(2, 237488)])
        self.assertNotIn(('spellname', 'diff'), self.fixture.requests)
        self.assertEqual(report['class_count'], 1)
        fields = renderer.call_args.kwargs['spell_changes'][2]['diffs']['spell'][0]['fields']
        self.assertEqual(fields, [{'field': 'Name_lang', 'before': 'Old name', 'after': 'New name'}])
        spell = WowSpellSnapshot.objects.get(branch='wowxptr', locale='enUS', spell_id=2)
        self.assertEqual((spell.name, spell.description, spell.aura_description, spell.snapshot_build),
                         ('New name', 'Same description', 'Same aura', NEW))

    def test_missing_name_column_keeps_report_and_snapshot_fail_closed(self):
        self.fixture.exports['spell', NEW] = OLD_SPELL
        with self.fixture.mocked(), self.assertRaisesRegex(WagoDiffUnavailable, 'Spell lacks Name_lang'):
            self.monitor._generate_report('wowxptr', OLD, NEW)
        self.assertFalse(WowSpellSnapshotState.objects.filter(branch='wowxptr', locale='enUS').exists())

    def test_legacy_spellname_diff_failure_is_not_suppressed(self):
        self.monitor._fetch_changed_db2_tables.return_value = {'SpellName'}
        earlier = '12.1.5.70339'
        with self.fixture.mocked(), patch.object(self.monitor, '_fetch_db2_diff_rows',
                side_effect=WagoDiffUnavailable('legacy diff unavailable')) as diff:
            with self.assertRaisesRegex(WagoDiffUnavailable, 'legacy diff unavailable'):
                self.monitor._generate_report('wowxptr', earlier, OLD)
        diff.assert_called_once_with('SpellName', earlier, OLD)
