"""Tests for build/hotfix scan decoupling and hotfix reliability fixes."""
import copy
import html
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase, override_settings

from botend.controller.plugins.wow.WagoSkillDiffMonitor import (
    WagoDiffUnavailable,
    WagoSkillDiffMonitor,
)
from botend.models import WowWagoBuildEvent, WowWagoMonitorState
from botend.services.wago_hotfix_source import (
    HotfixSourceIncomplete,
    collect_hotfix_push_rows,
)


class WagoBuildHotfixDecouplingTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(override_settings(BASE_DIR=self.root))
        self.wow = WowWagoMonitorState.objects.create(
            branch='wow', locale='enUS', build='12.1.7.71586',
            hotfix_region_id=1, hotfix_push_id=115091, is_active=True,
        )
        self.xptr = WowWagoMonitorState.objects.create(
            branch='wowxptr', locale='enUS', build='12.2.0.71569',
            hotfix_region_id=57, hotfix_push_id=115085, is_active=True,
        )

    def test_scan_sources_runs_all_branch_builds_before_any_hotfix_and_publishes_ptr_on_wow_hotfix_failure(self):
        monitor = WagoSkillDiffMonitor(None, SimpleNamespace())
        order = []

        def fake_current_build(branch):
            order.append(('fetch_build', branch))
            return '12.1.7.71586' if branch == 'wow' else '12.2.0.71601'

        def fake_process_build_event(st, event, is_init=False):
            order.append(('process_build', st.branch, event.from_build, event.to_build))
            st.build = event.to_build
            st.save(update_fields=['build'])
            event.status = 'report_generated'
            event.save(update_fields=['status'])
            return True

        def fake_hotfix(st, branch, current_build):
            order.append(('hotfix', branch, current_build))
            return branch != 'wow'

        def fake_instance(mon, branch, locale, *, hotfix_locale, channels=('build', 'hotfix')):
            order.append(('instance', branch, channels))

        def fake_sync(*, branch, apply=True):
            order.append(('sync_display', branch))

        with patch.object(monitor, '_fetch_current_build', side_effect=fake_current_build), \
             patch.object(monitor, '_process_build_event', side_effect=fake_process_build_event), \
             patch.object(monitor, '_scan_hotfix_if_needed', side_effect=fake_hotfix), \
             patch('botend.services.wow_instance_publication.process_recent', side_effect=fake_instance), \
             patch('botend.services.wow_spell_display.sync_spell_display', side_effect=fake_sync):
            ok = monitor.scan('wow')

        self.assertFalse(ok)
        self.xptr.refresh_from_db()
        self.assertEqual(self.xptr.build, '12.2.0.71601')
        event = WowWagoBuildEvent.objects.get(branch='wowxptr', to_build='12.2.0.71601')
        self.assertEqual(event.status, 'report_generated')

        # Build processing, build instance publication, and PTR spell display sync
        # must all finish BEFORE wow's hotfix begins.
        process_idx = order.index(('process_build', 'wowxptr', '12.2.0.71569', '12.2.0.71601'))
        build_inst_idx = order.index(('instance', 'wowxptr', ('build',)))
        ptr_sync_idx = order.index(('sync_display', 'ptr'))
        wow_hotfix_idx = order.index(('hotfix', 'wow', '12.1.7.71586'))
        self.assertLess(process_idx, build_inst_idx)
        self.assertLess(build_inst_idx, ptr_sync_idx)
        self.assertLess(ptr_sync_idx, wow_hotfix_idx)

    def test_scan_builds_skips_hotfix_completely(self):
        monitor = WagoSkillDiffMonitor(None, SimpleNamespace())
        with patch.object(monitor, '_fetch_current_build', side_effect=lambda b: '12.1.7.71586' if b == 'wow' else '12.2.0.71601'), \
             patch.object(monitor, '_process_build_event', return_value=True) as proc, \
             patch.object(monitor, '_scan_hotfix_if_needed') as hotfix, \
             patch('botend.services.wow_instance_publication.process_recent') as instance, \
             patch('botend.services.wow_spell_display.sync_spell_display'):
            self.assertTrue(monitor.scan_builds())
        proc.assert_called_once()
        hotfix.assert_not_called()
        for call in instance.call_args_list:
            self.assertEqual(call.kwargs['channels'], ('build',))


class WagoHotfixReliabilityTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(override_settings(BASE_DIR=self.root))

    def test_partition_retries_once_on_live_totals_drift_without_mixing_attempts(self):
        base_rows = [
            {'id': 1, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1301, 'build': 71586},
            {'id': 2, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1302, 'build': 71586},
            {'id': 3, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1303, 'build': 71586},
        ]
        # First root view sees 2 rows, then Wago indexes a 3rd row before child queries run.
        root_calls = 0
        queries = []

        def fetch(url, **kwargs):
            nonlocal root_calls
            query = parse_qs(urlsplit(url).query)['search'][0]
            queries.append(query)
            if query == 'enUS 115121':
                root_calls += 1
                rows = base_rows[:2] if root_calls == 1 else base_rows
                return {'filters': {'search': query}, 'hotfixes': {
                    'data': copy.deepcopy(rows[:1]), 'total': len(rows),
                    'current_page': 1, 'last_page': len(rows), 'per_page': 1,
                }}
            prefix = query.split()[2]
            matched = [r for r in base_rows if str(r['record_id']).startswith(prefix)]
            return {'filters': {'search': query}, 'hotfixes': {
                'data': copy.deepcopy(matched[:1]), 'total': len(matched),
                'current_page': 1, 'last_page': max(1, len(matched)), 'per_page': 1,
            }}

        rows = collect_hotfix_push_rows(fetch, lambda p: p, 115121, region_id=1, locale='enUS')
        self.assertEqual([r['id'] for r in rows], [1, 2, 3])
        self.assertEqual(root_calls, 2)

    def test_partition_fails_closed_when_totals_drift_persists_on_retry(self):
        def fetch(url, **kwargs):
            query = parse_qs(urlsplit(url).query)['search'][0]
            tokens = query.split()
            if len(tokens) == 2:
                return {'filters': {'search': query}, 'hotfixes': {
                    'data': [{'id': 1, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1301, 'build': 71586}],
                    'total': 2, 'current_page': 1, 'last_page': 2, 'per_page': 1,
                }}
            if tokens[2] == '1':
                rows = [
                    {'id': 1, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1301, 'build': 71586},
                    {'id': 2, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1302, 'build': 71586},
                    {'id': 3, 'push_id': 115121, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 1303, 'build': 71586},
                ]
                return {'filters': {'search': query}, 'hotfixes': {
                    'data': rows, 'total': 3, 'current_page': 1, 'last_page': 1, 'per_page': 5,
                }}
            return {'filters': {'search': query}, 'hotfixes': {
                'data': [], 'total': 0, 'current_page': 1, 'last_page': 1, 'per_page': 5,
            }}

        with self.assertRaisesRegex(HotfixSourceIncomplete, 'totals differ'):
            collect_hotfix_push_rows(fetch, lambda p: p, 115121, region_id=1, locale='enUS', max_queries=30)

    def test_resolve_hotfix_facts_skips_spellscript_and_spellvisual_external_history(self):
        monitor = WagoSkillDiffMonitor(None, SimpleNamespace())
        monitor._full_hotfix_source_build = lambda source, current: current
        monitor._fetch_db2_row_by_id = lambda table, build, rid: {'ID': rid, 'Value': '0'}
        rows = [
            {'id': 1, 'push_id': 115132, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellScript', 'record_id': 10, 'build': 71586, 'status': 1, 'data': [10, 'x']},
            {'id': 2, 'push_id': 115132, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellScriptText', 'record_id': 11, 'build': 71586, 'status': 1, 'data': [11, 'y']},
            {'id': 3, 'push_id': 115132, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellVisualKitModelAttach', 'record_id': 12, 'build': 71586, 'status': 1, 'data': [12, 'z']},
            {'id': 4, 'push_id': 115132, 'region_id': 1, 'locale': 'enUS', 'table_name': 'QuestV2', 'record_id': 13, 'build': 71586, 'status': 1, 'data': [13, 'q']},
            {'id': 5, 'push_id': 115132, 'region_id': 1, 'locale': 'enUS', 'table_name': 'SpellEffect', 'record_id': 14, 'build': 71586, 'status': 1, 'data': [14, '20']},
        ]
        with patch('botend.controller.plugins.wow.WagoSkillDiffMonitor.collect_hotfix_record_history', return_value=[rows[-1]]) as history:
            monitor._resolve_hotfix_facts(
                rows, db2_build='12.1.7.71586',
                interval_only=True, recover_spell_history=True, prefer_narrow_history=True,
            )
        history.assert_called_once()
        self.assertEqual(history.call_args.kwargs['table_name'], 'spelleffect')

    def test_hotfix_running_status_is_cleared_even_on_unexpected_base_exception(self):
        monitor = WagoSkillDiffMonitor(None, SimpleNamespace())
        state = WowWagoMonitorState.objects.create(
            branch='wow', locale='enUS', build='12.1.7.71586',
            hotfix_region_id=1, hotfix_push_id=115091,
        )
        with patch.object(monitor, '_hotfix_discovery_target', return_value=115092), \
             patch.object(monitor, '_collect_hotfix_interval_rows', side_effect=KeyboardInterrupt('interrupted')):
            with self.assertRaises(KeyboardInterrupt):
                monitor._scan_hotfix_locked(state, 'wow', state.build)
        state.refresh_from_db()
        self.assertEqual(state.hotfix_last_run_status, 'failed')
