"""按现有原始报告或经校验的离线留档回放副本制品。"""

import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor
from botend.models import WowHotfixReport, WowInstanceChangeReport, WowWagoBuildEvent
from botend.services.wago_hotfix_source import source_ids_sha256
from botend.services.wow_instance_changes import get_hotfix_facts
from botend.services.wow_instance_storage import unpack_document
from botend.services.wow_instance_publication import make_document, partition, publish, report_fields, report_title, sources_for


class Command(BaseCommand):
    help = '回放一个已确认的构建事件或热修报告，默认只预览'

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument('--build-event', type=int)
        target.add_argument('--hotfix-report', type=int)
        target.add_argument('--evidence', type=Path, help='离线留档元数据 JSON，只能预览')
        parser.add_argument('--facts', type=Path, help='离线热修冻结事实 JSON')
        parser.add_argument('--source-root', type=Path, help='离线 DB2 CSV 及清单所在的构建父目录')
        parser.add_argument('--expected-id-sha256', help='比对热修来源 ID 摘要')
        parser.add_argument('--expected-facts-sha256', help='比对热修冻结事实摘要')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        monitor = WagoSkillDiffMonitor(None, None)
        if options['evidence'] and options['apply']:
            raise CommandError('离线原事件留档只能预览')
        try:
            channel, original = self._original(options)
            if channel == 'hotfix':
                facts = get_hotfix_facts(original)
                id_digest = source_ids_sha256([fact['source'] for fact in facts])
                facts_digest = hashlib.sha256(original.source_facts_json.encode('utf-8')).hexdigest()
                if (options['expected_id_sha256'] and options['expected_id_sha256'] != id_digest
                        or options['expected_facts_sha256'] and options['expected_facts_sha256'] != facts_digest):
                    raise CommandError('热修冻结事实的数量或摘要不符')
            if options['apply']:
                row = publish(channel, original, monitor, offline_root=options['source_root'], replay=True)
                if row.status not in ('published', 'empty', 'split', 'archived'):
                    raise CommandError(row.error or '报告已由另一进程领取或仍在等待重试')
                if row.status == 'published' and WowInstanceChangeReport.published().filter(pk=row.pk).exists():
                    reports = [self._summary(row.document, row.pk)]
                else:
                    reports = []
                    for child in WowInstanceChangeReport.objects.filter(
                        channel=channel, source_id=original.pk,
                    ).exclude(scope='').order_by('scope'):
                        if child.status != 'published':
                            raise CommandError(child.error or '分组报告尚未发布')
                        reports.append(self._summary(child.document, child.pk))
            else:
                document = make_document(channel, original, monitor, offline_root=options['source_root'])
                reports = [self._summary(report_fields(scope, part, None)['document'])
                           for scope, part in partition(document).items()]
        except (ValueError, OSError, KeyError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({'reports': reports}, ensure_ascii=False))

    @staticmethod
    def _summary(document, public_id=None):
        document = unpack_document(document)
        examples = [
            {'instance': instance['name'], 'unit': unit['name'], 'spell': spell['name'], 'root_spell_id': spell['id'],
             'spell_id': record['spell_id'],
             'record': record['id'], 'proof': record['proof'], 'table': record['table'],
             'action': record['action'], 'difficulty_ids': record['difficulty_ids'], 'fields': record['fields'],
             'source_records': sorted({ref['record_id'] for ref in record['evidence']['after_relations']})}
            for instance in document['instances'] for unit in instance['units']
            for spell in unit['spells'] for record in spell['records']
        ]
        return {
            'scope': document['instances'][0]['kind'],
            'title': report_title(document), 'coordinate': document['coordinate'],
            'record_count': document['record_count'], 'instance_count': document['instance_count'],
            'skill_count': document['skill_count'],
            'diagnostics': document['diagnostics'], 'rows': examples,
            'public_id': public_id,
        }

    @staticmethod
    def _original(options):
        if not options['evidence']:
            if options['facts']:
                raise CommandError('--facts 需要配合 --evidence')
            channel = 'build' if options['build_event'] is not None else 'hotfix'
            ident = options['build_event'] if channel == 'build' else options['hotfix_report']
            original = sources_for(channel).filter(pk=ident).first()
            if original is None:
                raise CommandError('未找到对应的已完成原始事件')
            return channel, original

        evidence = json.loads(options['evidence'].read_text(encoding='utf-8'))
        if evidence.get('tag') == 'build_event' and evidence.get('status') in ('report_generated', 'no_class_change'):
            return 'build', WowWagoBuildEvent(**{
                key: evidence[key] for key in ('id', 'branch', 'locale', 'from_build', 'to_build',
                                               'wago_diff_url', 'changed_tables_json', 'status')
            })
        if evidence.get('tag') != 'hotfix' or evidence.get('verified') is not True or not options['facts']:
            raise CommandError('离线元数据需要已确认类型，热修还需对应的冻结事实')
        raw = options['facts'].read_bytes()
        if hashlib.sha256(raw).hexdigest() != evidence['facts_sha256']:
            raise CommandError('离线冻结事实 SHA-256 不符')
        original = WowHotfixReport(
            pk=evidence['id'], branch=evidence['branch'], build_str=evidence['build'], locale=evidence['locale'],
            region_id=evidence['region'], from_push=evidence['from_push'], to_push=evidence['to_push'],
            entry_count=evidence['count'], wago_url=evidence['source_url'], collection_complete=True,
            source_facts_json=raw.decode('utf-8'),
        )
        if source_ids_sha256([f['source'] for f in get_hotfix_facts(original)]) != evidence['source_ids_sha256']:
            raise CommandError('离线冻结来源 ID 摘要不符')
        return 'hotfix', original
