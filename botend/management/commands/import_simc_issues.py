"""按稳定编号登记已核问题，重复导入不覆盖后台复核。"""
import hashlib
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.dashboard.permissions import has_dashboard_permission
from botend.dashboard.simc_issues import IssueForm, record_review
from botend.models import SimcKnownIssue


class Command(BaseCommand):
    help = '预演已知问题清单，显式确认文件摘要后登记。'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--actor', type=int, required=True)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--confirm')

    @transaction.atomic
    def handle(self, **options):
        actor = get_user_model().objects.filter(pk=options['actor']).first()
        if not has_dashboard_permission(actor, 'frontend.simulations'):
            raise CommandError('操作人缺少模拟资料管理权限。')
        raw = Path(options['file']).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if options['apply'] and options['confirm'] != digest:
            raise CommandError('请重新预演并确认文件 SHA256。')
        rows = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(rows, list) or not rows:
            raise CommandError('请提供非空的问题数组。')
        seen = set()
        added = 0
        allowed = set(IssueForm().fields) | {'use_ptr', 'import_key'}
        for row in rows:
            if not isinstance(row, dict) or row.keys() - allowed:
                raise CommandError('清单格式或字段错误。')
            key = row.get('import_key')
            if not isinstance(key, str) or not key or key.lower() != key or key in seen:
                raise CommandError('请为每项提供唯一的小写编号。')
            try:
                SimcKnownIssue._meta.get_field('import_key').clean(key, None)
            except ValidationError as exc:
                raise CommandError(f'编号无效 {key}') from exc
            seen.add(key)
            for field in ('use_ptr', 'visible', 'summary_only'):
                if type(row.get(field)) is not bool:
                    raise CommandError(f'{key} 缺少布尔字段 {field}')
            signature = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
            prior = SimcKnownIssue.objects.filter(import_key=key).first()
            if prior:
                if not prior.history or prior.history[0].get('row_sha256') != signature:
                    raise CommandError(f'{key} 与首次导入不一致，请在后台复核。')
                continue
            form = IssueForm(row, instance=SimcKnownIssue(import_key=key, use_ptr=row['use_ptr']))
            if not form.is_valid():
                raise CommandError(f'{key} {form.errors.as_text()}')
            added += 1
            self.stdout.write(f"{key} · {row['title']}")
            if options['apply']:
                record_review(form, actor, import_sha256=digest, row_sha256=signature)
        mode = '已登记' if options['apply'] else '预演'
        self.stdout.write(f'{mode} {added} 项，跳过 {len(rows)-added} 项，SHA256 {digest}')
