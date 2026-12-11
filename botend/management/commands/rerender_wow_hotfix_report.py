"""重绘完整热修报告；显式选择时补充历史旧值，保持原始来源与采集游标不变。"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.models import WowHotfixReport
from botend.services.wago_hotfix_source import source_ids_sha256


def _baseline_fields(document):
    comparisons = {}
    for card in document.select('[data-baseline-key]'):
        fields = tuple(row.get_text(' ', strip=True) for row in card.select(':scope > ul > li'))
        comparisons.setdefault(card['data-baseline-key'], []).append(fields)
    return comparisons


class Command(BaseCommand):
    help = '重绘已核实热修报告；可显式补充旧值，保持原始来源与采集游标不变'

    def add_arguments(self, parser):
        parser.add_argument('--report-id', type=int, required=True)
        parser.add_argument('--expected-count', type=int, required=True)
        parser.add_argument('--expected-id-sha256', required=True)
        parser.add_argument('--expected-facts-sha256', required=True)
        parser.add_argument('--full-only', action='store_true', help='仅更新正常全量 HTML，保持职业报告原文件不变')
        parser.add_argument('--refresh-predecessors', action='store_true',
                            help='为旧值缺失的记录重新查询历史来源，同步更新事实与两份报告，保持采集游标不变')

    def handle(self, *args, **options):
        report_id, expected_count = options['report_id'], options['expected_count']
        digest = options['expected_id_sha256']
        facts_digest = options['expected_facts_sha256']
        explicit_full_only = bool(options['full_only'])
        refresh_predecessors = bool(options['refresh_predecessors'])
        if explicit_full_only and refresh_predecessors:
            raise CommandError('补充旧值必须同时更新职业报告，不能与 --full-only 合用')
        if (report_id <= 0 or expected_count <= 0
                or not re.fullmatch(r'[0-9a-f]{64}', digest)
                or not re.fullmatch(r'[0-9a-f]{64}', facts_digest)):
            raise CommandError('Specify an existing report and independently verified source identity')
        try:
            row = WowHotfixReport.objects.get(pk=report_id)
        except WowHotfixReport.DoesNotExist as exc:
            raise CommandError('Hotfix report not found') from exc
        if (not row.collection_complete or row.branch not in ('wow', 'wowt', 'wowxptr', 'wow_beta')
                or not re.fullmatch(r'[a-z]{2}[A-Z]{2}', row.locale)
                or row.region_id <= 0 or row.from_push <= 0 or row.to_push <= row.from_push
                or row.entry_count != expected_count or not row.build_str or not row.build_num or not row.wago_url):
            raise CommandError('Complete region-scoped Hotfix report required')
        if bool(row.class_spell_count) != bool(row.class_content_html_path):
            raise CommandError('Incomplete published class projection')
        full_only = explicit_full_only or not row.class_spell_count
        if full_only and refresh_predecessors:
            raise CommandError('补充旧值需要已发布的职业投影')
        if hashlib.sha256(row.source_facts_json.encode('utf-8')).hexdigest() != facts_digest:
            raise CommandError('Saved Hotfix fact payload SHA-256 mismatch')
        try:
            facts = json.loads(row.source_facts_json)
            sources = [item['source'] for item in facts]
            identities = {(int(source['push_id']), str(source['table_name']).lower(), int(source['record_id']), str(source.get('build') or ''))
                          for source in sources}
            valid = (len(facts) == len(sources) == len(identities) == expected_count
                     and len({int(source['id']) for source in sources}) == expected_count
                     and all(int(source['region_id']) == row.region_id and source['locale'] == row.locale
                             and row.from_push < int(source['push_id']) <= row.to_push for source in sources)
                     and source_ids_sha256(sources) == digest)
        except (TypeError, KeyError, ValueError, AttributeError):
            valid = False
        if not valid:
            raise CommandError('Saved Hotfix sources do not match the verified report interval and fingerprint')

        # 旧发布件和新标题都保存了显式单构建标识，且留档必须与之相符。
        build_only = row.branch == 'wowxptr' and f'单构建更新（仅 {row.build_str}）' in row.summary_title
        if build_only and any(str(source.get('build')) != row.build_str.rsplit('.', 1)[-1]
                              or int(source['push_id']) != row.to_push for source in sources):
            raise CommandError('单构建报告的留档与发布范围不一致')
        keep_paired_title = explicit_full_only and bool(row.class_spell_count)
        root = Path(settings.BASE_DIR).resolve()
        public = (root / 'static' / 'portal' / 'reports').resolve()
        private = root / 'tmp' / 'wago-hotfix-staging'
        private.mkdir(parents=True, exist_ok=True)
        targets = []
        for relative in ((row.content_html_path,) if full_only else
                         (row.content_html_path, row.class_content_html_path)):
            if not relative or not relative.startswith('portal/reports/') or not relative.endswith('.html'):
                raise CommandError('Invalid existing Hotfix report file path')
            target = (root / 'static' / relative).resolve()
            if target.parent != public or not target.is_file():
                raise CommandError('Hotfix report file is missing or outside its publication directory')
            targets.append(target)
        if len(set(targets)) != len(targets):
            raise CommandError('Hotfix report projections must be separate files')
        if full_only and row.class_content_html_path == row.content_html_path:
            raise CommandError('Full report must not share its path with the class report')

        lock_path = root / 'tmp' / f'wago-hotfix-scan-r{row.region_id}.lock'
        staged = []
        backups = []
        with lock_path.open('a+') as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CommandError('Hotfix region is currently scanning; no report files were replaced') from exc
            try:
                monitor = WagoSkillDiffMonitor(None, None)
                monitor.locale = row.locale
                monitor._hotfix_report_only = True
                if refresh_predecessors:
                    original_baselines = {int(fact['source']['id']): fact.get('client_baseline') for fact in facts}
                    # Older successful rows stored values without their predecessor
                    # source. They must be re-proven too, not skipped forever by
                    # before_verified (the metadata reader requires provenance).
                    missing = [fact for fact in facts if fact.get('after_verified')
                               and (not fact.get('before_verified') or not fact.get('before_source')
                                    or not fact.get('before_source_build'))
                               and str(fact['source'].get('table_name') or '').lower().startswith('spell')]
                    recovered = monitor._resolve_hotfix_facts(
                        [fact['source'] for fact in missing], db2_build=row.build_str,
                    ) if missing else []
                    if len(recovered) != len(missing):
                        raise CommandError('补充旧值后的来源数量不一致，保留原报告')
                    replacements = {}
                    for original, updated in zip(missing, recovered):
                        if (updated.get('source') != original['source']
                                or not updated.get('after_verified')
                                or updated.get('after') != original.get('after')):
                            raise CommandError('补充旧值改变了原始来源或已核实的新值，保留原报告')
                        if original.get('before_verified') and (
                                not updated.get('before_verified')
                                or not updated.get('before_source')
                                or not updated.get('before_source_build')
                                or updated.get('before') != original.get('before')):
                            raise CommandError('旧值来源未能重新核实或旧值发生漂移，保留原报告')
                        if updated.get('before_verified'):
                            replacements[int(original['source']['id'])] = {**original, **updated}
                    facts = [replacements.get(int(fact['source']['id']), fact) for fact in facts]
                cls = None
                if not full_only:
                    cls = monitor._generate_hotfix_class_report(
                        row.branch, row.build_str, row.from_push, row.to_push, region_id=row.region_id,
                        facts=facts, locale=row.locale, stage_for_publication=True,
                        build_only=build_only, frozen_only=not refresh_predecessors,
                    )
                    staged.append(cls)
                if refresh_predecessors:
                    baseline_count = sum(
                        fact.get('client_baseline') is not None
                        and fact.get('client_baseline') != original_baselines[int(fact['source']['id'])]
                        for fact in facts
                    )
                    if not replacements and not baseline_count:
                        raise CommandError('未找到可核实的新增旧值或基表对照，保留原报告')
                # 正文保留冻结的 Markdown 摘录，只用正常生成器更新投影与标题。
                by_table = {}
                for source in sources:
                    by_table.setdefault(source['table_name'], []).append(source)
                table_stats = sorted(
                    ((name, len(items)) for name, items in by_table.items()),
                    key=lambda item: (-item[1], item[0].lower()),
                )
                max_enrich_setting = getattr(settings, 'WAGO_HOTFIX_REPORT_ENRICH_MAX', 50)
                max_enrich = 0 if explicit_full_only else (50 if max_enrich_setting is None else int(max_enrich_setting))
                previous_full = targets[0].read_text(encoding='utf-8')
                class_fragment = (cls or {}).get('fragment') or ''
                published_full = BeautifulSoup(previous_full, 'html.parser')
                if keep_paired_title:
                    published_class = published_full.select_one('main > .skill-report--v2')
                    if published_class:
                        class_fragment = str(published_class) + str(published_class.find_next_sibling('script') or '')
                summary_title = (row.summary_title if keep_paired_title else
                                 (cls or {}).get('summary_title') or monitor._hotfix_report_title(
                                     row.branch, row.build_str, row.from_push, row.to_push, facts,
                                     build_only=build_only, sources=sources,
                                 ))
                full_path, full_relative = monitor._write_hotfix_full_html(
                    branch=row.branch, locale=row.locale, to_push=row.to_push,
                    summary_title=summary_title, wago_url=row.wago_url,
                    build_num=row.build_num, from_push=row.from_push,
                    table_stats=table_stats, by_table=by_table,
                    sample_per_table=int(getattr(settings, 'WAGO_HOTFIX_REPORT_SAMPLE_PER_TABLE', 20) or 20),
                    enrich_max=max_enrich, db2_build=row.build_str, region_id=row.region_id,
                    facts=facts, stage_for_publication=True,
                    class_fragment=class_fragment,
                )
                full = {'content_html_path': full_relative, 'staging_path': full_path,
                        'entry_count': len(sources), 'table_count': len(table_stats)}
                staged.append(full)
                if (not full or full.get('entry_count') != row.entry_count
                        or full.get('table_count') != row.table_count
                        or full.get('content_html_path') != row.content_html_path
                        or (not full_only and (not cls
                            or (not refresh_predecessors and (
                                cls.get('spell_count') != row.class_spell_count
                                or cls.get('class_count') != row.class_class_count
                                or cls.get('unresolved_count') != row.class_unresolved_count))
                            or cls.get('content_html_path') != row.class_content_html_path))):
                    raise CommandError('Re-rendered Hotfix report identity or counts changed')
                paths = []
                for result in ((full,) if full_only else (full, cls)):
                    source = Path(result.get('staging_path') or '').resolve()
                    if source.parent != private.resolve() or not source.is_file():
                        raise CommandError('Re-rendered Hotfix report staging file is missing')
                    paths.append(source)
                full_text = paths[0].read_text(encoding='utf-8')
                class_text = paths[1].read_text(encoding='utf-8') if not full_only else ''
                spell_ids = {item['data-spell-id'] for item in BeautifulSoup(class_text, 'html.parser')
                             .select('article.spell[data-spell-id]')}
                if (full_text.count("<article class='record'") != expected_count
                        or (not full_only and len(spell_ids) != cls['spell_count'])):
                    raise CommandError('Re-rendered HTML omitted frozen source records or class spells')
                old_comparisons = _baseline_fields(published_full)
                new_comparisons = _baseline_fields(BeautifulSoup(full_text, 'html.parser'))
                lost = old_comparisons.keys() - new_comparisons.keys()
                changed = sum(old_comparisons[key] != new_comparisons[key]
                              for key in old_comparisons.keys() & new_comparisons.keys())
                old_names = previous_full.count("class='reader-db2-name-card'")
                new_names = full_text.count("class='reader-db2-name-card'")
                old_range_refs = set(re.findall(r"data-range-context='([^']+)'", previous_full))
                new_range_refs = set(re.findall(r"data-range-context='([^']+)'", full_text))
                lost_range_refs = old_range_refs - new_range_refs
                if lost or new_names < old_names or lost_range_refs:
                    raise CommandError(
                        f'Re-rendered HTML lost verified client DB2 context: '
                        f'{len(lost)} baseline comparisons, '
                        f'{old_names - min(old_names, new_names)} names, '
                        f'{len(lost_range_refs)} range references; original kept'
                    )
                if changed:
                    raise CommandError(f'Re-rendered HTML changed field values for {changed} verified client DB2 '
                                       'baseline comparisons; original kept')
                expected_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
                files_changed = any(hashlib.sha256(target.read_bytes()).hexdigest() != digest
                                    for target, digest in zip(targets, expected_hashes))
                for target in targets:
                    fd, backup = tempfile.mkstemp(prefix='hotfix-backup-', suffix='.html', dir=private)
                    os.close(fd)
                    shutil.copy2(target, backup)
                    backups.append((target, Path(backup)))
                try:
                    with transaction.atomic():
                        if not keep_paired_title:
                            locked = WowHotfixReport.objects.select_for_update().get(pk=row.pk)
                            fields = ('source_facts_json', 'summary_title', 'content_md', 'updated_at')
                            if any(getattr(locked, field) != getattr(row, field) for field in fields):
                                raise CommandError('报告已被其他进程更新，取消本次替换')
                        for source, target in zip(paths, targets):
                            os.replace(source, target)
                        for target, digest_after in zip(targets, expected_hashes):
                            if hashlib.sha256(target.read_bytes()).hexdigest() != digest_after:
                                raise OSError('Published report file hash mismatch')
                        if not keep_paired_title:
                            heading = f'# {summary_title}'
                            content_md, count = re.subn(r'(?m)^# [^\n]*', lambda _: heading, row.content_md, count=1)
                            content_md = content_md if count else f'{heading}\n\n{row.content_md}'
                            summary_changed = (summary_title, content_md) != (locked.summary_title, locked.content_md)
                            locked.summary_title = summary_title
                            locked.content_md = content_md
                            update_fields = ['summary_title', 'content_md', 'updated_at']
                        if refresh_predecessors:
                            locked.source_facts_json = json.dumps(facts, ensure_ascii=False, separators=(',', ':'))
                            locked.class_spell_count = cls['spell_count']
                            locked.class_class_count = cls['class_count']
                            locked.class_unresolved_count = cls['unresolved_count']
                            update_fields.extend(['source_facts_json', 'class_spell_count', 'class_class_count',
                                                  'class_unresolved_count'])
                        if not keep_paired_title and (files_changed or refresh_predecessors or summary_changed):
                            locked.save(update_fields=update_fields)
                except Exception as exc:
                    failures = []
                    for target, backup in backups:
                        try:
                            os.replace(backup, target)
                        except OSError as restore_exc:
                            failures.append(str(restore_exc))
                    if failures:
                        raise CommandError('Hotfix report rollback failed: ' + '; '.join(failures)) from exc
                    raise CommandError('Hotfix report publication failed; original files restored') from exc
            finally:
                for result in staged:
                    source = str((result or {}).get('staging_path') or '')
                    if source and Path(source).parent.resolve() == private.resolve():
                        Path(source).unlink(missing_ok=True)
                for _target, backup in backups:
                    backup.unlink(missing_ok=True)
                fcntl.flock(lock_file, fcntl.LOCK_UN)
        self.stdout.write(self.style.SUCCESS(
            (f'热修报告 #{row.pk} 已补齐 {len(replacements)} 条同版本旧值、{baseline_count} 条基表对照；原始来源与采集游标保持不变'
             if refresh_predecessors else
             f'Hotfix report #{row.pk} re-rendered from {expected_count} frozen sources; report facts and cursor unchanged')
        ))
