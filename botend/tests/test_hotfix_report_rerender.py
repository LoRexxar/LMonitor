"""Re-render an existing complete Hotfix report only from its frozen facts."""
import hashlib
import json
import os
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.models import WowHotfixReport, WowWagoMonitorState
from botend.services.wago_hotfix_source import source_ids_sha256


class HotfixReportRerenderTests(SimpleTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.reports = self.root / 'static' / 'portal' / 'reports'
        self.reports.mkdir(parents=True)
        self.private = self.root / 'tmp' / 'wago-hotfix-staging'
        self.private.mkdir(parents=True)
        self.full = self.reports / 'full.html'
        self.cls = self.reports / 'class.html'
        self.full.write_text('old full', encoding='utf-8')
        self.cls.write_text('old class', encoding='utf-8')
        self.source = {'id': 13, 'push_id': 112185, 'region_id': 3, 'locale': 'enUS',
                       'table_name': 'SpellEffect', 'record_id': 99, 'build': 69933, 'status': 1,
                       'data': [99]}
        self.digest = source_ids_sha256([self.source])
        self.row = SimpleNamespace(
            pk=126, branch='wow', locale='enUS', region_id=3, from_push=111863, to_push=112236,
            build_str='12.1.0.69933', entry_count=1, table_count=1,
            build_num='69933', summary_title='Verified Hotfix',
            wago_url='https://wago.tools/hotfixes?search=enUS+112236',
            class_spell_count=1, class_class_count=1, class_unresolved_count=0,
            collection_complete=True,
            content_md='# Verified Hotfix\n\n冻结摘要', updated_at=None,
            source_facts_json=json.dumps([{'source': self.source, 'after_verified': True, 'after': {'ID': '99'},
                                           'before_verified': False, 'changes': []}]),
            content_html_path='portal/reports/full.html', class_content_html_path='portal/reports/class.html',
            save=Mock(),
        )
        self.staged_full = self.private / 'new-full.html'
        self.staged_class = self.private / 'new-class.html'
        self.staged_full.write_text("<article class='record'></article>可核实旧→新 0 个字段", encoding='utf-8')
        self.staged_class.write_text('<article class="spell" data-spell-id="42"></article>', encoding='utf-8')
        self.monitor = Mock()
        self.monitor._generate_hotfix_class_report.return_value = {
            'content_html_path': self.row.class_content_html_path, 'staging_path': str(self.staged_class),
            'spell_count': 1, 'class_count': 1, 'unresolved_count': 0,
            'summary_title': '正式服 12.1.0.69933 · 热修：职业技能调整',
        }
        self.monitor._write_hotfix_full_html.return_value = (str(self.staged_full), self.row.content_html_path)
        lock = patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.select_for_update')
        self.addCleanup(lock.stop)
        lock.start().return_value.get.return_value = self.row
        atomic = patch('botend.management.commands.rerender_wow_hotfix_report.transaction.atomic',
                       return_value=nullcontext())
        self.addCleanup(atomic.stop)
        atomic.start()

    def invoke(self, digest=None, facts_digest=None, **options):
        return call_command('rerender_wow_hotfix_report', report_id=126,
                            expected_count=1, expected_id_sha256=digest or self.digest,
                            expected_facts_sha256=facts_digest or hashlib.sha256(
                                self.row.source_facts_json.encode('utf-8')).hexdigest(), **options)

    def test_full_only_replaces_normal_report_without_touching_class_report(self):
        old_class_sha256 = hashlib.sha256(self.cls.read_bytes()).hexdigest()
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            self.invoke(full_only=True)
        self.assertIn("class='record'", self.full.read_text(encoding='utf-8'))
        self.assertEqual(hashlib.sha256(self.cls.read_bytes()).hexdigest(), old_class_sha256)
        self.monitor._generate_hotfix_class_report.assert_not_called()
        self.row.save.assert_not_called()
        self.assertFalse(self.staged_full.exists())
        self.assertTrue(self.staged_class.exists())

    def test_full_only_failed_publication_preserves_both_originals(self):
        before_class = hashlib.sha256(self.cls.read_bytes()).hexdigest()
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor), \
             patch('botend.management.commands.rerender_wow_hotfix_report.os.replace',
                   side_effect=OSError('publish blocked')):
            with self.assertRaises(CommandError):
                self.invoke(full_only=True)
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')
        self.assertEqual(hashlib.sha256(self.cls.read_bytes()).hexdigest(), before_class)
        self.row.save.assert_not_called()

    def test_full_only_refuses_to_erase_verified_client_comparisons(self):
        marker = "data-baseline-key='spelleffect:12.1.0.69933:enUS:1284426:112236'"
        verified_name = "<article class='reader-db2-name-card'>Reuse</article>"
        old = "<article class='reader-impact-card' " + marker + "></article>" + verified_name
        self.full.write_text(old, encoding='utf-8')
        old_class_sha256 = hashlib.sha256(self.cls.read_bytes()).hexdigest()
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            with self.assertRaisesRegex(CommandError, 'verified client DB2'):
                self.invoke(full_only=True)
        self.assertEqual(self.full.read_text(encoding='utf-8'), old)
        self.assertEqual(hashlib.sha256(self.cls.read_bytes()).hexdigest(), old_class_sha256)
        self.row.save.assert_not_called()
        self.staged_full.write_text(
            "<article class='record'></article>" + old, encoding='utf-8')
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            self.invoke(full_only=True)
        self.assertIn(marker, self.full.read_text(encoding='utf-8'))
        self.assertIn(verified_name, self.full.read_text(encoding='utf-8'))
        self.assertEqual(hashlib.sha256(self.cls.read_bytes()).hexdigest(), old_class_sha256)

    def test_full_only_refuses_to_erase_verified_range_reference(self):
        marker = "data-range-context='spellmisc:12.1.0.69814:enUS:865878:112186:6:13'"
        old = "<article class='reader-confirmed-card' " + marker + "></article>"
        self.full.write_text(old, encoding='utf-8')
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            with self.assertRaisesRegex(CommandError, 'range references'):
                self.invoke(full_only=True)
        self.assertEqual(self.full.read_text(encoding='utf-8'), old)
        self.staged_full.write_text("<article class='record'></article>" + old, encoding='utf-8')
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            self.invoke(full_only=True)
        self.assertIn(marker, self.full.read_text(encoding='utf-8'))

    def test_full_only_rejects_shared_class_and_full_file(self):
        self.row.class_content_html_path = self.row.content_html_path
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            with self.assertRaisesRegex(CommandError, 'share its path'):
                self.invoke(full_only=True)
        self.monitor._write_hotfix_full_html.assert_not_called()
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')

    def test_verified_saved_facts_replace_both_files_and_only_update_summary(self):
        original_facts = self.row.source_facts_json
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            self.invoke()
        self.assertIn('可核实旧→新 0 个字段', self.full.read_text(encoding='utf-8'))
        self.assertIn('class="spell"', self.cls.read_text(encoding='utf-8'))
        self.row.save.assert_called_once_with(update_fields=['summary_title', 'content_md', 'updated_at'])
        self.assertEqual(self.row.source_facts_json, original_facts)
        self.assertEqual(self.row.content_md, f'# {self.row.summary_title}\n\n冻结摘要')
        self.monitor._generate_hotfix_full_report.assert_not_called()
        kwargs = self.monitor._write_hotfix_full_html.call_args.kwargs
        self.assertTrue(kwargs['stage_for_publication'])
        self.assertEqual(kwargs['facts'][0]['source'], self.source)
        self.assertEqual(kwargs['table_stats'], [('SpellEffect', 1)])
        self.assertEqual(kwargs['db2_build'], self.row.build_str)
        self.assertFalse(self.staged_full.exists())
        self.assertFalse(self.staged_class.exists())

    def test_wrong_source_fingerprint_never_replaces_or_renders(self):
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            with self.assertRaises(CommandError):
                self.invoke('0' * 64)
        self.monitor._write_hotfix_full_html.assert_not_called()
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')

    def test_wrong_frozen_fact_payload_fingerprint_never_renders(self):
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor):
            with self.assertRaises(CommandError):
                self.invoke(facts_digest='0' * 64)
        self.monitor._write_hotfix_full_html.assert_not_called()
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')

    def test_failed_second_publication_restores_first_and_leaves_facts_untouched(self):
        real_replace = os.replace
        def interrupted(source, destination):
            if str(source) == str(self.staged_class):
                raise OSError('second file failed')
            return real_replace(source, destination)
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get',
                   return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor',
                   return_value=self.monitor), \
             patch('botend.management.commands.rerender_wow_hotfix_report.os.replace', side_effect=interrupted):
            with self.assertRaises(CommandError):
                self.invoke()
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')
        self.assertEqual(self.cls.read_text(encoding='utf-8'), 'old class')
        self.row.save.assert_not_called()

    def test_refresh_predecessors_updates_facts_and_projections_without_changing_sources(self):
        from contextlib import nullcontext
        before_source = {**self.source, 'id': 90, 'push_id': 111800, 'data': [99, '10']}
        original = json.loads(self.row.source_facts_json)[0]
        updated = {**original, 'before': {'ID': '99', 'Value': '10'},
                   'before_verified': True, 'before_source': before_source,
                   'changes': [{'field': 'Value', 'before': '10', 'after': '20'}]}
        self.monitor._resolve_hotfix_facts.return_value = [updated]
        self.row.save.side_effect = None
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get', return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.select_for_update') as lock, \
             patch('botend.management.commands.rerender_wow_hotfix_report.transaction.atomic', return_value=nullcontext()), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor', return_value=self.monitor):
            lock.return_value.get.return_value = self.row
            self.invoke(refresh_predecessors=True)
        saved = json.loads(self.row.source_facts_json)[0]
        self.assertEqual(saved['source'], self.source)
        self.assertEqual(saved['after'], original['after'])
        self.assertEqual(saved['before_source'], before_source)
        self.row.save.assert_called_once()
        self.assertNotIn('hotfix_push_id', self.row.save.call_args.kwargs['update_fields'])
        self.assertEqual(self.monitor._generate_hotfix_class_report.call_args.kwargs['facts'], [updated])

    def test_refresh_recovers_legacy_verified_predecessor_provenance(self):
        from contextlib import nullcontext
        original = json.loads(self.row.source_facts_json)[0]
        original.update(before_verified=True, before={'ID': '99', 'Value': '10'})
        self.row.source_facts_json = json.dumps([original])
        before_source = {**self.source, 'id': 90, 'push_id': 111800, 'data': [99, '10']}
        updated = {**original, 'before_source': before_source,
                   'before_source_build': self.row.build_str}
        self.monitor._resolve_hotfix_facts.return_value = [updated]
        self.row.save.side_effect = None
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get', return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.select_for_update') as lock, \
             patch('botend.management.commands.rerender_wow_hotfix_report.transaction.atomic', return_value=nullcontext()), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor', return_value=self.monitor):
            lock.return_value.get.return_value = self.row
            self.invoke(refresh_predecessors=True)
        self.monitor._resolve_hotfix_facts.assert_called_once_with([self.source], db2_build=self.row.build_str)
        saved = json.loads(self.row.source_facts_json)[0]
        self.assertEqual(saved['before_source'], before_source)
        self.assertEqual(saved['before_source_build'], self.row.build_str)
        self.assertEqual(saved['before'], original['before'])
        self.assertEqual(saved['after'], original['after'])

    def test_refresh_legacy_predecessor_drift_preserves_original(self):
        original = json.loads(self.row.source_facts_json)[0]
        original.update(before_verified=True, before={'ID': '99', 'Value': '10'})
        self.row.source_facts_json = json.dumps([original])
        updated = {**original, 'before': {'ID': '99', 'Value': '11'},
                   'before_source': {**self.source, 'id': 90, 'push_id': 111800}}
        self.monitor._resolve_hotfix_facts.return_value = [updated]
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get', return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor', return_value=self.monitor):
            with self.assertRaisesRegex(CommandError, '旧值'):
                self.invoke(refresh_predecessors=True)
        self.monitor._generate_hotfix_class_report.assert_not_called()
        self.assertEqual(self.full.read_text(), 'old full')
        self.assertEqual(self.cls.read_text(), 'old class')
        self.row.save.assert_not_called()

    def test_refresh_predecessors_rejects_new_value_drift_and_keeps_original_files(self):
        updated = {**json.loads(self.row.source_facts_json)[0], 'after': {'ID': '99', 'Value': '999'},
                   'before_verified': True}
        self.monitor._resolve_hotfix_facts.return_value = [updated]
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get', return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor', return_value=self.monitor):
            with self.assertRaisesRegex(CommandError, '已核实的新值'):
                self.invoke(refresh_predecessors=True)
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')
        self.assertEqual(self.cls.read_text(encoding='utf-8'), 'old class')
        self.row.save.assert_not_called()

    def test_refresh_predecessors_requires_both_projections(self):
        with self.assertRaisesRegex(CommandError, '同时更新职业报告'):
            self.invoke(refresh_predecessors=True, full_only=True)

    def test_refresh_database_failure_restores_both_report_files(self):
        from contextlib import nullcontext
        original = self.row.source_facts_json
        self.monitor._resolve_hotfix_facts.return_value = [{
            **json.loads(original)[0], 'before_verified': True, 'before': {'ID': '99'}}]
        self.row.save.side_effect = OSError('数据库提交失败')
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get', return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.select_for_update') as lock, \
             patch('botend.management.commands.rerender_wow_hotfix_report.transaction.atomic', return_value=nullcontext()), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor', return_value=self.monitor):
            lock.return_value.get.return_value = self.row
            with self.assertRaisesRegex(CommandError, 'original files restored'):
                self.invoke(refresh_predecessors=True)
        self.assertEqual(self.full.read_text(encoding='utf-8'), 'old full')
        self.assertEqual(self.cls.read_text(encoding='utf-8'), 'old class')

    def test_refresh_can_publish_only_new_client_baseline_without_forging_predecessor(self):
        from contextlib import nullcontext
        original = json.loads(self.row.source_facts_json)[0]
        self.monitor._resolve_hotfix_facts.return_value = [original]
        render_result = self.monitor._generate_hotfix_class_report.return_value
        def render(*args, **kwargs):
            kwargs['facts'][0]['client_baseline'] = {'ID': 99, 'Value': 10}
            return render_result
        self.monitor._generate_hotfix_class_report.side_effect = render
        self.row.save.side_effect = None
        with override_settings(BASE_DIR=str(self.root)), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.get', return_value=self.row), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WowHotfixReport.objects.select_for_update') as lock, \
             patch('botend.management.commands.rerender_wow_hotfix_report.transaction.atomic', return_value=nullcontext()), \
             patch('botend.management.commands.rerender_wow_hotfix_report.WagoSkillDiffMonitor', return_value=self.monitor):
            lock.return_value.get.return_value = self.row
            self.invoke(refresh_predecessors=True)
        saved = json.loads(self.row.source_facts_json)[0]
        self.assertEqual(saved['client_baseline'], {'ID': 99, 'Value': 10})
        self.assertFalse(saved['before_verified'])
        self.assertEqual(saved['source'], self.source)
        self.assertEqual(saved['after'], original['after'])

class HotfixPublicationPresentationTests(TestCase):
    build = '12.2.0.71371'

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        settings = override_settings(BASE_DIR=self.root, WAGO_HOTFIX_REPORT_ENRICH_MAX=0)
        settings.enable()
        self.addCleanup(settings.disable)
        reader = patch.multiple(
            WagoSkillDiffMonitor,
            _load_chr_classes=lambda *args, **kwargs: {6: '死亡骑士'},
            _load_chr_specialization_meta=lambda *args, **kwargs: {252: {'name': 'Unholy', 'class_id': 6}},
            _load_specialization_spells=lambda *args, **kwargs: {1322191: {252}},
            _spell_class_ids=lambda self, sid, *_: {6} if sid == 1322191 else set(),
            _load_hotfix_set_specs=lambda *args: {},
            _fetch_hotfix_db2_baseline_row=lambda *args: None,
        )
        reader.start()
        self.addCleanup(reader.stop)

    def fact(self, source_id, table, record_id, after, *, before=None, baseline=None, push=114948):
        source = dict(id=source_id, push_id=push, region_id=57, locale='enUS',
                      table_name=table, record_id=record_id, build=71371, status=1, data=list(after.values()))
        fact = dict(source=source, after=after, after_verified=True, source_build=self.build,
                    before_verified=before is not None)
        if before is not None:
            fact.update(before=before, before_source={**source, 'id': source_id - 50, 'push_id': push - 2},
                        before_source_build=self.build, changes=[
                            {'field': key, 'before': old, 'after': after[key]}
                            for key, old in before.items() if old != after[key]
                        ])
        if baseline is not None:
            fact['client_baseline'] = baseline
        return fact

    def publish(self, facts, *, exact=False):
        sources = [fact['source'] for fact in facts]
        scope = ('wowxptr', self.build, 114947, 114948)
        monitor = WagoSkillDiffMonitor(None, None)
        cls = monitor._generate_hotfix_class_report(*scope, region_id=57, facts=facts, build_only=exact)
        full = monitor._generate_hotfix_full_report(*scope, region_id=57, hotfix_rows=sources, facts=facts,
                                                    class_report=cls, build_only=exact)
        full.pop('staging_path')
        row = WowHotfixReport.objects.create(
            **full, class_content_html_path=cls['content_html_path'],
            class_spell_count=cls['spell_count'], class_class_count=cls['class_count'],
            class_unresolved_count=cls['unresolved_count'],
        )
        return row, sources

    def rerender(self, row, sources):
        call_command('rerender_wow_hotfix_report', report_id=row.pk, expected_count=len(sources),
                     expected_id_sha256=source_ids_sha256(sources),
                     expected_facts_sha256=hashlib.sha256(row.source_facts_json.encode()).hexdigest())
        row.refresh_from_db()

    def read(self, name):
        return BeautifulSoup((self.root / 'static' / name).read_text(encoding='utf-8'), 'html.parser')

    def test_class_and_full_share_title_layout_and_explicit_evidence_after_rerender(self):
        primary = dict(ID='1364133', SpellID='1322191', EffectIndex='0', EffectBasePointsF='50')
        baseline = dict(ID='1364134', SpellID='1322191', EffectIndex='1', EffectBasePointsF='30')
        facts = [
            self.fact(101, 'SpellEffect', 1364133, primary, before={**primary, 'EffectBasePointsF': '100'}),
            self.fact(102, 'SpellEffect', 1364134, baseline, baseline={**baseline, 'EffectBasePointsF': '50'}),
            self.fact(103, 'SpellEffect', 1364135, {**baseline, 'ID': '1364135', 'EffectIndex': '2'}),
            self.fact(104, 'PlayerCondition', 166281, {'ID': '166281', 'MinLevel': '81'}),
        ]
        row, sources = self.publish(facts)
        title = row.summary_title
        saved_facts = row.source_facts_json
        self.assertIn('死亡骑士 技能调整（基础数值）', title)
        state = WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', hotfix_region_id=57,
                                                  hotfix_push_id=114948, hotfix_report_url=row.report_url,
                                                  hotfix_summary_title='旧摘要')
        row.summary_title = '旧标题'
        row.content_md = '# 旧标题\n\n既有归档'
        row.save(update_fields=['summary_title', 'content_md'])
        self.rerender(row, sources)
        self.assertEqual(row.summary_title, title)
        self.assertEqual(row.content_md, f'# {title}\n\n既有归档')
        self.assertEqual(row.source_facts_json, saved_facts)
        state.refresh_from_db()
        self.assertEqual((state.hotfix_push_id, state.hotfix_summary_title), (114948, '旧摘要'))
        cls = self.read(row.class_content_html_path)
        full = self.read(row.content_html_path)
        for report in (cls, full):
            self.assertEqual(report.title.string, title)
            self.assertEqual(report.h1.string, title)
            self.assertEqual(report.select_one('.class-group')['data-class-key'], 'deathknight')
            self.assertEqual(report.select_one('.spec-pill').get_text(strip=True), '邪恶')
            spell = report.select_one('#spell-1322191')
            self.assertEqual([node.get_text() for node in spell.select('.comparison del')], ['100', '50'])
            self.assertIn('仅本次值', spell.get_text())
            self.assertIn('非前次热修值', spell.get_text())
        self.assertEqual(len(full.select('article.record')), 4)
        self.assertIn('166281', full.get_text())
        self.assertEqual(self.client.get('/portal/api/wow-skill-diffs/?branch=wowxptr&q=死亡骑士').json()
                         ['data'][0]['title'], title)
        self.assertEqual(self.client.get('/portal/api/hotfix-reports/?scope=all&q=死亡骑士').json()
                         ['data'][0]['title'], title)
        detail = self.client.get(f'/portal/wow-hotfix-class/{row.pk}/')
        self.assertContains(detail, title)
        metadata = self.client.get(f'/portal/api/wow-hotfix-class/{row.pk}/metadata/').json()
        self.assertEqual(metadata['spells']['1322191']['direct_indices'], [0, 1, 2])
        states = self.client.get('/portal/api/wow-skill-diff/states/').json()['data']
        self.assertEqual(states[0]['hotfix_summary_title'], title)

    def test_exact_build_with_only_full_report_reuses_title_and_keeps_every_record(self):
        fact = self.fact(101, 'PlayerCondition', 166281, {'ID': '166281', 'MinLevel': '81'},
                         baseline={'ID': '166281', 'MinLevel': '80'})
        row, sources = self.publish([fact], exact=True)
        title = row.summary_title
        self.assertIn('单构建更新（仅 12.2.0.71371）：玩家条件字段对照', title)
        row.summary_title = 'Retail XPTR · Hotfix 单构建更新（仅 12.2.0.71371）：旧标题'
        row.save(update_fields=['summary_title'])
        self.rerender(row, sources)
        original = (self.root / 'static' / row.content_html_path).read_bytes()
        self.assertEqual(row.summary_title, title)
        self.assertFalse(row.class_content_html_path)
        self.assertEqual(self.read(row.content_html_path).select_one('h1').get_text(), title)
        self.assertEqual(len(self.read(row.content_html_path).select('article.record')), 1)
        self.rerender(row, sources)
        self.assertEqual((self.root / 'static' / row.content_html_path).read_bytes(), original)

    def test_verified_effect_fields_are_visible_when_metadata_has_no_targets(self):
        after = dict(ID='1364133', SpellID='1322191', EffectIndex='0', EffectAura='648', EffectMiscValue_1='456')
        row, sources = self.publish([
            self.fact(101, 'SpellEffect', 1364133, after, before={**after, 'EffectMiscValue_1': '123'}),
        ])
        self.rerender(row, sources)
        response = self.client.get(f'/portal/wow-hotfix-class/{row.pk}/')
        self.assertEqual(response.status_code, 200)
        doc = BeautifulSoup(response.content, 'html.parser')
        metadata_url = doc.select_one('[data-skill-report-metadata]')['data-skill-report-metadata']
        response = self.client.get(metadata_url)
        self.assertEqual(response.status_code, 200)
        effect, = response.json()['spells']['1322191']['effects']
        self.assertEqual((effect['index'], effect['source_build'], effect['push_id']), (0, self.build, 114948))
        self.assertEqual(effect['targets'], [])
        self.assertFalse(effect['resolved'])
        summary = doc.select_one('#spell-1322191 .comparison')
        self.assertIsNone(summary.find_parent('details'))
        self.assertIn('EffectMiscValue_1', summary.get_text())
        self.assertEqual((summary.select_one('del').get_text(), summary.select_one('ins').get_text()), ('123', '456'))

    def test_frozen_baseline_wins_and_legacy_same_key_value_drift_is_refused(self):
        after = dict(ID='1364133', SpellID='1322191', EffectIndex='0', EffectBasePointsF='50')
        fact = self.fact(101, 'SpellEffect', 1364133, after, baseline={**after, 'EffectBasePointsF': '100'})
        with self.settings(WAGO_HOTFIX_FIELD_BASELINE_LOOKUPS=32), patch.object(
            WagoSkillDiffMonitor, '_fetch_hotfix_db2_baseline_row',
            return_value={**after, 'EffectBasePointsF': '75'},
        ) as lookup:
            row, sources = self.publish([fact])
            path = self.root / 'static' / row.content_html_path
            before = path.read_bytes()
            self.assertIn('100 → 50', self.read(row.content_html_path).select_one('[data-baseline-key]').get_text())
            self.rerender(row, sources)
            self.assertEqual(path.read_bytes(), before)
            lookup.assert_not_called()

            fact.pop('client_baseline')
            row.source_facts_json = json.dumps([fact])
            row.save(update_fields=['source_facts_json'])
            with self.assertRaisesMessage(CommandError, 'changed field values for 1 verified client DB2'):
                self.rerender(row, sources)
            lookup.assert_called_once_with('SpellEffect', self.build, 1364133, 'enUS')
            self.assertEqual(path.read_bytes(), before)
