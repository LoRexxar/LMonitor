import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.models import WowHotfixReport, WowWagoHotfixEvent, WowWagoMonitorState
from botend.portal.api import _state_to_dict
from botend.services.wago_hotfix_source import source_ids_sha256


class HotfixManualBackfillTests(SimpleTestCase):
    def test_frozen_wago_source_must_match_interval_before_collection(self):
        with tempfile.TemporaryDirectory() as root:
            source_path = Path(root) / 'wago.json'
            rows = [{'id': 91, 'region_id': 3, 'locale': 'enUS', 'push_id': 111864,
                     'table_name': 'SpellEffect', 'record_id': 7, 'build': 69933,
                     'status': 1, 'data': [7]}]
            source_path.write_text(json.dumps(rows), encoding='utf-8')
            digest = source_ids_sha256(rows)
            file_digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
            live = SimpleNamespace(branch='wow', locale='enUS', build='12.1.0.69933',
                                   hotfix_region_id=3, hotfix_push_id=112236,
                                   refresh_from_db=lambda: None)
            with self.assertRaisesMessage(Exception, 'must be provided together'):
                call_command('backfill_wow_hotfix_interval', from_push=111863, to_push=112236,
                             region_id=3, expected_count=1, expected_id_sha256=digest,
                             verified_file_sha256=file_digest)
            with patch('botend.management.commands.backfill_wow_hotfix_interval.WowWagoMonitorState.objects.get', return_value=live), \
                 patch('botend.management.commands.backfill_wow_hotfix_interval.WowHotfixReport.objects.filter') as reports, \
                 patch('botend.management.commands.backfill_wow_hotfix_interval.WagoSkillDiffMonitor') as monitor_class:
                reports.return_value.first.return_value = None
                monitor_class.return_value._scan_hotfix_if_needed.return_value = False
                with self.assertRaisesMessage(Exception, 'did not complete'):
                    call_command('backfill_wow_hotfix_interval', from_push=111863, to_push=112236,
                                 region_id=3, expected_count=1, expected_id_sha256=digest,
                                 verified_source_json=str(source_path), verified_file_sha256=file_digest)
                collector = monitor_class.return_value._collect_hotfix_interval_rows
                self.assertEqual(collector(111863, 112236, region_id=3, locale='enUS'), rows)
                rows[0]['region_id'] = 1
                source_path.write_text(json.dumps(rows), encoding='utf-8')
                with self.assertRaisesMessage(Exception, 'file SHA-256'):
                    call_command('backfill_wow_hotfix_interval', from_push=111863, to_push=112236,
                                 region_id=3, expected_count=1, expected_id_sha256=digest,
                                 verified_source_json=str(source_path), verified_file_sha256=file_digest)
                with self.assertRaisesMessage(Exception, 'source identity'):
                    call_command('backfill_wow_hotfix_interval', from_push=111863, to_push=112236,
                                 region_id=3, expected_count=1, expected_id_sha256=digest,
                                 verified_source_json=str(source_path),
                                 verified_file_sha256=hashlib.sha256(source_path.read_bytes()).hexdigest())

    def test_exact_interval_uses_existing_monitor_and_does_not_save_live_cursor(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'static' / 'portal' / 'reports' / 'manual.html'
            path.parent.mkdir(parents=True)
            path.write_text('verified', encoding='utf-8')
            live = SimpleNamespace(branch='wow', locale='enUS', build='12.1.0.69933',
                                   hotfix_region_id=3, hotfix_push_id=112236,
                                   refresh_from_db=lambda: None)
            sources = [{'id': 91}, {'id': 92}]
            digest = source_ids_sha256(sources)
            report = SimpleNamespace(pk=17, from_push=111863, to_push=112236, collection_complete=True,
                                     entry_count=2, source_facts_json=json.dumps([{'source': row} for row in sources]),
                                     content_html_path='portal/reports/manual.html',
                                     class_spell_count=0, class_content_html_path='')
            with override_settings(BASE_DIR=root), \
                 patch('botend.management.commands.backfill_wow_hotfix_interval.WowWagoMonitorState.objects.get', return_value=live), \
                 patch('botend.management.commands.backfill_wow_hotfix_interval.WowHotfixReport.objects.filter') as reports, \
                 patch('botend.management.commands.backfill_wow_hotfix_interval.WagoSkillDiffMonitor') as monitor_class:
                reports.return_value.first.side_effect = [None, report]
                monitor_class.return_value._scan_hotfix_if_needed.return_value = True
                call_command('backfill_wow_hotfix_interval', from_push=111863, to_push=112236, region_id=3,
                             expected_count=2, expected_id_sha256=digest)
                replay = monitor_class.return_value._scan_hotfix_if_needed.call_args
                self.assertEqual(replay.args[1:], ('wow', '12.1.0.69933'))
                self.assertEqual(replay.kwargs['backfill_interval'], (111863, 112236))
                self.assertEqual(replay.kwargs['expected_source_count'], 2)
                self.assertEqual(replay.kwargs['expected_source_sha256'], digest)
                self.assertEqual(replay.args[0].hotfix_push_id, 111863)
                self.assertTrue(monitor_class.return_value._hotfix_report_only)
                self.assertEqual(live.hotfix_push_id, 112236)


class XptrHotfixCoverageTests(TestCase):
    def test_verified_seed_replaces_legacy_cursor_only_after_independent_artifacts_commit(self):
        old = 105603
        scope = WowWagoMonitorState.objects.create(
            branch='wowxptr', locale='enUS', build='12.2.0.71371', hotfix_region_id=1, hotfix_push_id=old,
            hotfix_report_url='/old-report/',
        )
        retail = WowWagoMonitorState.objects.create(
            branch='wow', locale='enUS', build='12.1.7.71401', hotfix_region_id=1, hotfix_push_id=114881,
        )
        observed = {'id': 500, 'region_id': 57, 'locale': 'enUS', 'push_id': 114869, 'build': 71371,
                    'table_name': 'SpellEffect', 'record_id': 91}
        facts = [{'source': observed, 'after_verified': True}]
        full = {'entry_count': 1, 'build_str': scope.build, 'content_html_path': 'portal/reports/full.html',
                'source_facts_json': json.dumps(facts), 'report_url': '/portal/wow-hotfix-report/1/'}
        cls = {'spell_count': 1, 'class_count': 1, 'unresolved_count': 0,
               'content_html_path': 'portal/reports/class.html'}
        args = dict(branch='wowxptr', region_id=57, build=scope.build, start_xptr_coverage=True,
                    expected_old_push=old, from_push=114868, to_push=114869, expected_count=1)
        self.assertEqual(_state_to_dict(scope)['hotfix_push_id'], 0)
        self.assertEqual(_state_to_dict(scope)['hotfix_report_url'], '')
        with tempfile.TemporaryDirectory() as root, override_settings(BASE_DIR=root), \
                patch.object(WagoSkillDiffMonitor, '_collect_hotfix_interval_rows', return_value=[observed]) as collect, \
                patch.object(WagoSkillDiffMonitor, '_resolve_hotfix_facts', return_value=facts), \
                patch.object(WagoSkillDiffMonitor, '_generate_hotfix_full_report', return_value=full), \
                patch.object(WagoSkillDiffMonitor, '_generate_hotfix_class_report', return_value=cls), \
                patch.object(WagoSkillDiffMonitor, '_publish_staged_hotfix_reports') as publish:
            folder = Path(root) / 'static' / 'portal' / 'reports'
            folder.mkdir(parents=True)
            for name in ('full.html', 'class.html'):
                (folder / name).write_text('独立报告', encoding='utf-8')
            with self.assertRaises(CommandError):
                call_command('backfill_wow_hotfix_interval', expected_id_sha256='0' * 64, **args)
            scope.refresh_from_db()
            self.assertEqual((scope.hotfix_region_id, scope.hotfix_push_id), (1, old))
            self.assertFalse(WowHotfixReport.objects.exists())
            publish.assert_not_called()
            call_command('backfill_wow_hotfix_interval', expected_id_sha256=source_ids_sha256([observed]), **args)
            publish.assert_called_once()
            collect.assert_called_with(114868, 114869, region_id=57, locale='enUS', build_number='71371')
        scope.refresh_from_db()
        retail.refresh_from_db()
        self.assertEqual((scope.hotfix_region_id, scope.hotfix_push_id, retail.hotfix_push_id), (57, 114869, 114881))
        report = WowHotfixReport.objects.get(branch='wowxptr', region_id=57, collection_complete=True)
        self.assertEqual((report.from_push, report.to_push), (114868, 114869))
        self.assertNotEqual(report.class_content_html_path, report.content_html_path)
        self.assertTrue(WowWagoHotfixEvent.objects.filter(report=report, ext='xptr_verified_start').exists())
        self.assertEqual(_state_to_dict(scope)['hotfix_push_id'], 114869)
        self.assertIn('未核验', _state_to_dict(scope)['hotfix_history_label'])

    def test_xptr_single_build_backfill_checks_both_sources_and_preserves_live_endpoint(self):
        build = '12.2.0.71371'
        scope = WowWagoMonitorState.objects.create(
            branch='wowxptr', locale='enUS', build=build, hotfix_region_id=57,
            hotfix_push_id=114869, hotfix_report_url='/live-report/',
        )
        latest = WowHotfixReport.objects.create(
            branch='wowxptr', locale='enUS', region_id=57,
            from_push=114868, to_push=114869, collection_complete=True,
        )
        observed = {'id': 500, 'region_id': 57, 'locale': 'enUS', 'push_id': 114666, 'build': 71371,
                    'table_name': 'SpellEffect', 'record_id': 91, 'status': 1, 'data': [91]}
        other_build = {**observed, 'build': 71330}
        facts = [{'source': observed, 'after_verified': True}]
        args = dict(branch='wowxptr', region_id=57, build=build, from_push=114665, to_push=114666,
                    expected_count=1, expected_id_sha256=source_ids_sha256([observed]))
        cls = {'spell_count': 0, 'class_count': 0, 'unresolved_count': 0, 'content_html_path': ''}
        with tempfile.TemporaryDirectory() as root, override_settings(BASE_DIR=root), \
                patch.object(WagoSkillDiffMonitor, '_collect_hotfix_interval_rows', return_value=[other_build]) as collect, \
                patch.object(WagoSkillDiffMonitor, '_resolve_hotfix_facts', return_value=facts) as resolve, \
                patch.object(WagoSkillDiffMonitor, '_generate_hotfix_class_report', return_value=cls):
            source_path = Path(root) / 'wago.json'
            source_path.write_text(json.dumps([other_build]), encoding='utf-8')
            with self.assertRaisesMessage(CommandError, 'source identity'):
                call_command('backfill_wow_hotfix_interval', **args, verified_source_json=str(source_path),
                             verified_file_sha256=hashlib.sha256(source_path.read_bytes()).hexdigest())
            collect.assert_not_called()
            with self.assertRaisesMessage(CommandError, 'did not complete'):
                call_command('backfill_wow_hotfix_interval', **args)
            collect.assert_called_once_with(114665, 114666, region_id=57, locale='enUS', build_number='71371')
            resolve.assert_not_called()
            self.assertFalse(WowHotfixReport.objects.filter(to_push=114666).exists())

            collect.return_value = [observed]
            call_command('backfill_wow_hotfix_interval', **args)
            collect_count = collect.call_count
            report = WowHotfixReport.objects.get(branch='wowxptr', region_id=57, to_push=114666)
            report_html = (Path(root) / 'static' / report.content_html_path).read_text(encoding='utf-8')
            label = f'Hotfix 单构建更新（仅 {build}）'
            self.assertIn(label, report.summary_title)
            self.assertIn(label, report_html)
            with self.assertRaisesMessage(CommandError, 'complete report'):
                call_command('backfill_wow_hotfix_interval', **args)

            frozen = {**observed, 'id': 501, 'push_id': 114805}
            source_path.write_text(json.dumps([frozen]), encoding='utf-8')
            resolve.return_value = [{'source': frozen, 'after_verified': True}]
            call_command(
                'backfill_wow_hotfix_interval',
                **{**args, 'from_push': 114804, 'to_push': 114805,
                   'expected_id_sha256': source_ids_sha256([frozen])},
                verified_source_json=str(source_path),
                verified_file_sha256=hashlib.sha256(source_path.read_bytes()).hexdigest(),
            )
            self.assertEqual(collect.call_count, collect_count)
        scope.refresh_from_db()
        latest.refresh_from_db()
        self.assertTrue(latest.collection_complete)
        self.assertEqual((scope.hotfix_push_id, scope.hotfix_report_url), (114869, '/live-report/'))
        self.assertTrue(report.collection_complete)
        self.assertEqual(json.loads(report.source_facts_json), facts)
        self.assertTrue(WowWagoHotfixEvent.objects.filter(report=report, ext='xptr_single_build').exists())
