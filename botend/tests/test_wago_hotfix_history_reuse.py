"""History HTTP reuse must not weaken exact identity or pagination proof."""
import copy
import json
from html import escape
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.services.wago_hotfix_source import collect_hotfix_record_history


class HotfixHistoryReuseTests(SimpleTestCase):
    def setUp(self):
        self.monitor = WagoSkillDiffMonitor(None, SimpleNamespace())
        self.enterContext(patch.object(self.monitor, '_full_hotfix_source_build',
                                       side_effect=lambda source, current: str(source['build'])))
        self.enterContext(patch.object(self.monitor, '_fetch_db2_row_by_id',
                                       return_value={'ID': 7, 'Value': '0'}))
        self.enterContext(patch.object(self.monitor, '_extract_inertia_props',
                                       side_effect=lambda value: value))
        self.rows = [
            {'id': i, 'region_id': region, 'locale': locale, 'table_name': table,
             'record_id': 7, 'build': build, 'push_id': 100, 'status': 1,
             'data': [7, str(i)]}
            for i, (region, locale, table, build) in enumerate([
                (3, 'enUS', 'Spell', 70575), (3, 'enUS', 'Spell', 70529),
                (3, 'enUS', 'SpellName', 70575), (3, 'enUS', 'SpellName', 70529),
                (1, 'enUS', 'Spell', 70575), (3, 'zhCN', 'Spell', 70575),
            ], 1)
        ]
        self.targets = [{**row, 'id': row['id'] + 100, 'push_id': 101,
                         'data': [7, 'new']} for row in self.rows]
        self.calls = []
        self.mode = 'complete'
        self.enterContext(patch.object(self.monitor, '_http_get_text', side_effect=self.fetch))

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        params = parse_qs(urlsplit(url).query)
        page = int(params['page'][0])
        # Two pages; a failed sweep repeats its first slice, never a full set.
        attempt = (len(self.calls) - 1) // 2
        duplicate = self.mode == 'incomplete' or (self.mode == 'recover' and attempt == 0)
        start = 0 if duplicate else (page - 1) * 3
        return {'filters': {'search': params['search'][0]}, 'hotfixes': {
            'data': copy.deepcopy(self.rows[start:start + 3]), 'total': 6,
            'current_page': page, 'last_page': 2, 'per_page': 3}}

    def resolve(self, targets=None):
        return self.monitor._resolve_hotfix_facts(
            self.targets if targets is None else targets, db2_build='12.1.5.70575')

    def test_complete_search_reused_across_exact_scopes(self):
        facts = self.resolve()
        self.assertEqual([f['before_source'] for f in facts], self.rows)
        self.assertEqual([f['source'] for f in facts], self.targets)
        self.assertEqual(len(self.calls), 2)

    def test_incomplete_search_budget_shared_but_next_resolution_can_retry(self):
        self.mode = 'incomplete'
        facts = self.resolve()
        self.assertTrue(all(not f['before_verified'] for f in facts))
        queries = [parse_qs(urlsplit(url).query)['search'][0] for url in self.calls]
        self.assertEqual(queries, ['7'] * 6 + [
            '7 70575 spell', '7 70529 spell',
            '7 70575 spellname', '7 70529 spellname',
        ])
        # Each failed narrow proof is reused across region/locale consumers;
        # mismatched fixture rows must not become a successful empty history.
        self.mode = 'complete'
        self.calls.clear()
        facts = self.resolve()
        self.assertEqual([f['before_source'] for f in facts], self.rows)
        self.assertEqual(len(self.calls), 2)

    def test_fresh_sweep_not_served_cached_incomplete_pages(self):
        self.mode = 'recover'
        facts = self.resolve()
        self.assertEqual([f['before_source'] for f in facts], self.rows)
        self.assertEqual(len(self.calls), 4)

    def test_scope_conflict_does_not_poison_valid_scope(self):
        self.rows[1] = {**self.rows[0], 'id': 2, 'data': [7, 'conflict']}
        facts = self.resolve([self.targets[0], self.targets[2]])
        self.assertFalse(facts[0]['before_verified'])
        self.assertEqual(facts[1]['before_source'], self.rows[2])
        self.assertEqual(len(self.calls), 2)

    def test_xptr_history_starts_with_verified_build_and_table_coordinates(self):
        row, target = self.rows[0], self.targets[0]
        current_rows = [row, target, {**row, 'id': 301, 'region_id': 57}]
        queries = []

        def fetch(url, **kwargs):
            search = parse_qs(urlsplit(url).query)['search'][0]
            queries.append(search)
            return {'filters': {'search': search}, 'hotfixes': {
                'data': current_rows, 'total': len(current_rows), 'current_page': 1,
                'last_page': 1, 'per_page': 10,
            }}

        self.assertEqual(collect_hotfix_record_history(fetch, lambda props: props, 7, table_name='Spell',
            region_id=3, locale='enUS', build_number=70575, prefer_narrow=True), [row, target])
        self.assertEqual(queries, ['7 70575 spell'])

    def test_xptr_history_checks_collected_spell_effect_before_accepting_narrow_result(self):
        target = dict(id=29095236075, push_id=114961, region_id=57, locale='enUS', build=71371,
                      table_name='SpellEffect', record_id=179695, status=1, data=[179695, '-12', 137012])
        before = {**target, 'id': 29095236064, 'push_id': 114948, 'data': [179695, '-8', 137012]}
        other_region = {**target, 'id': 29095236076, 'region_id': 1}
        schema = {'ID': 179695, 'EffectBasePointsF': '-8', 'SpellID': 137012}
        for narrow_rows, queries, expected in (
            ([], ['179695 71371 spelleffect', '179695'], '-8'),
            ('[]', ['179695 71371 spelleffect', '179695'], '-8'),
            ('{"props": [1]}', ['179695 71371 spelleffect', '179695'], '-8'),
            ([before, other_region], ['179695 71371 spelleffect', '179695'], '-8'),
            ([{**target, 'id': 29095236077}], ['179695 71371 spelleffect', '179695'], '-8'),
            ([target], ['179695 71371 spelleffect'], None),
        ):
            observed = []

            def fetch(url, **kwargs):
                search = parse_qs(urlsplit(url).query)['search'][0]
                observed.append(search)
                rows = [before, target] if search == '179695' else narrow_rows
                data = rows if isinstance(rows, str) else json.dumps({'props': {
                    'filters': {'search': search}, 'hotfixes': {'data': rows, 'total': len(rows),
                        'current_page': 1, 'last_page': 1, 'per_page': 25},
                }})
                return f'<div data-page="{escape(data, quote=True)}"></div>'

            with self.subTest(narrow=narrow_rows), patch.object(self.monitor, '_http_get_text', side_effect=fetch), \
                    patch.object(self.monitor, '_fetch_db2_row_by_id', return_value=schema), \
                    patch.object(self.monitor, '_extract_inertia_props',
                                 WagoSkillDiffMonitor._extract_inertia_props.__get__(self.monitor)):
                fact, = self.monitor._resolve_hotfix_facts([target], db2_build='12.2.0.71371',
                    interval_only=True, recover_spell_history=True, prefer_narrow_history=True)
                self.assertEqual(fact['after']['EffectBasePointsF'], '-12')
                self.assertEqual((fact['before'] or {}).get('EffectBasePointsF'), expected)
                self.assertEqual(observed, queries)
