"""指定一期预览、原子替换或按摘要恢复，始终保留原发布记录。"""
import hashlib
import os
import tempfile
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import WowDailyReport
from botend.wow_daily_report.archive import published_file, weekly_archives
from botend.wow_daily_report.reader import compose


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save_copy(path, data):
    if path.exists():
        if path.read_bytes() != data:
            raise CommandError('副本校验失败')
        return
    with path.open('xb') as target:
        target.write(data)
        target.flush()
        os.fsync(target.fileno())


class Command(BaseCommand):
    help = '按内容日期重排一期，默认仅写预览。应用须提供当前文件和预览的 SHA256。'

    def add_arguments(self, parser):
        parser.add_argument('day', type=date.fromisoformat)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--source')
        parser.add_argument('--target')
        parser.add_argument('--restore', action='store_true')

    @transaction.atomic
    def handle(self, day, apply, source, target, restore, **options):
        row = WowDailyReport.objects.select_for_update().filter(report_date=day).first()
        if not row:
            raise CommandError('未找到已发布期次')
        try:
            path, raw, dom, edition = published_file(row)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CommandError(f'原件校验失败：{exc}') from exc
        current = digest(raw)
        folder = Path(settings.BASE_DIR) / '.cache' / 'report-reader' / f'{day}-{row.pk}'
        folder.mkdir(parents=True, exist_ok=True)
        if restore:
            if not target or not source or not dom.select_one('#reader-style'):
                raise CommandError('恢复需指定改版摘要和原件摘要')
            backup = folder / f'{current}.original'
            if not backup.is_file():
                raise CommandError('找不到本次改版对应的原件')
            data = backup.read_bytes()
        else:
            if dom.select_one('#reader-style'):
                self.stdout.write(f'已重排，跳过 {day} {current}')
                return
            data = compose(raw.decode('utf-8'), edition, weekly_archives(edition)).encode('utf-8')
        new = digest(data)
        self.stdout.write(f'{day} ID={row.pk} updated_at={row.updated_at} --source {current} --target {new}')
        if not apply:
            preview = folder / f'{new}.html'
            save_copy(preview, data)
            self.stdout.write(f'预览 {preview}')
            return
        if (source, target) != (current, new):
            raise CommandError('文件或回顾内容已变，请重新预览')
        if not restore:
            save_copy(folder / f'{new}.original', raw)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.reader-', delete=False) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp.name, path.stat().st_mode)
        if path.read_bytes() != raw:
            raise CommandError('原件已改变，停止替换')
        os.replace(tmp.name, path)
        self.stdout.write('已恢复' if restore else '已重排')
