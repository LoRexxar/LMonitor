"""以已发布的原件拆分历史副本报告，无需再次下载客户端表。"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import WowInstanceChangeReport
from botend.services.wow_instance_changes import KINDS, instance_summary
from botend.services.wow_instance_publication import _notify, partition, report_fields


class Command(BaseCommand):
    help = '拆分已发布的混合副本报告，默认只预览，原链接和冻结文档保留'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')

    def handle(self, *, apply, **options):
        reports = WowInstanceChangeReport.objects.filter(
            status='published', scope='', has_dungeon=True, has_raid=True,
        )
        ids = list(reports.order_by('pk').values_list('pk', flat=True))
        for pk in ids:
            self.split(reports, pk, apply)
        self.stdout.write(f'{"已处理" if apply else "预演"} {len(ids)} 份混合报告')

    def split(self, reports, pk, apply):
        original = reports.get(pk=pk)
        doc = original.document
        parts = partition(doc)
        totals = instance_summary(doc['instances'])
        if parts.keys() != KINDS.keys() or any(
            totals[key] != doc[key] for key in ('instance_count', 'boss_count', 'record_count', 'skill_count')
        ):
            raise CommandError(f'报告 {pk} 的原件统计或分类与存档不符')
        fields = {scope: report_fields(scope, part, original.published_at) for scope, part in parts.items()}
        self.stdout.write(f'原报告 {pk}，共 {doc["instance_count"]} 座副本')
        for scope, values in fields.items():
            self.stdout.write(f'  {KINDS[scope]} {values["document"]["instance_count"]} 座，{values["title"]}')
        if not apply:
            return
        # 每个来源单独提交。任一分片写入失败时，原报告仍在列表且可接续。
        with transaction.atomic():
            if not reports.filter(pk=pk, published_at=original.published_at).update(status='archived'):
                raise CommandError(f'报告 {pk} 发布状态有变，请重新预演')
            for scope, values in fields.items():
                child = WowInstanceChangeReport.objects.create(
                    branch=original.branch, channel=original.channel, source_id=original.source_id,
                    scope=scope, **values,
                )
                self.stdout.write(f'  {KINDS[scope]}报告 {child.pk}')
            _notify(original.branch)
