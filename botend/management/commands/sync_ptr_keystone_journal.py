"""原子替换 12.2 PTR 八本手册，不修改装备批次、团本和正式服。"""
from copy import deepcopy
import hashlib
from pathlib import Path
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.journal_models import JournalState
from botend.services.download_checkpoint import encoded
from botend.services.journal_ptr_season import KEYSTONE_IDS, published_row
from botend.services.journal_source import WagoJournalSource
from botend.services.ptr_12_2_preview import collect_journal, _eligible_instances, _new_release, _sync_in_progress


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--build', required=True)
        parser.add_argument('--directory', type=Path, required=True)
        parser.add_argument('--offline', action='store_true')
        parser.add_argument('--translate', action='store_true', help='发布时翻译缺失中文，复用已校验译文')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--apply', action='store_true')
        mode.add_argument('--dry-run', action='store_true')

    def handle(self, build, directory, offline, apply, **options):
        if not re.fullmatch(r'12\.2\.\d+\.\d+', build):
            raise CommandError('请提供 12.2 PTR 完整来源版本')
        previous = JournalState.objects.get(pk='wow-zhCN').active_release
        if not previous:
            raise CommandError('缺少正式服手册基线')
        _eligible_instances(previous)
        source = WagoJournalSource(build, directory, branch='ptr', offline=offline, segmented=False)
        rows, catalog, _, _, _ = collect_journal(source, KEYSTONE_IDS)
        if ({r['id'] for r in rows} != KEYSTONE_IDS or any(r['difficulty_ids'] != [8] or
                not r['encounters'] for r in rows)):
            raise CommandError('史诗钥石副本不完整')
        from botend.services.ptr_item_reference import attach_defaults
        from botend.services.ptr_journal_translation import localize
        attach_defaults([drop for row in rows for boss in row['encounters'] for drop in boss['loot']])
        manifest = deepcopy(previous.manifest)
        summary = localize(rows, build, manifest, translate_missing=options['translate'] and apply and not offline)
        self.stdout.write(str(summary))
        rows = [published_row(r) for r in rows]
        digest = hashlib.sha256(encoded([build, rows, catalog])).hexdigest()
        self.stdout.write(f"{build} 首领合计 {sum(len(r['encounters']) for r in rows)}，摘要 {digest}")
        overlays = manifest.get('ptr_overlays', {})
        if not apply or all(overlays.get(str(r['id']), {}).get('artifact_sha256') == digest for r in rows):
            return
        with transaction.atomic():
            state = JournalState.objects.select_for_update().get(pk='wow-zhCN')
            if state.active_release_id != previous.pk or _sync_in_progress(state):
                raise CommandError('手册基线变化，请重试')
            state.active_release = _new_release(previous, rows, catalog, source.manifest, build, digest, '', manifest)
            state.save(update_fields=['active_release'])
        self.stdout.write(f'已发布手册 #{state.active_release_id}')
