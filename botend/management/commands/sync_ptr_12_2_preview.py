"""预检或发布已激活的 12.2 PTR 手册与独立装备目录。"""
import json
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from botend.journal_models import JournalState
from botend.services.ptr_12_2_preview import sync_ptr_12_2_preview


class Command(BaseCommand):
    help = '预检 12.2 PTR 手册和装备资料，显式 --apply 才发布'

    def add_arguments(self, parser):
        parser.add_argument('--build', required=True)
        parser.add_argument('--cache-dir', type=Path, default=Path(settings.BASE_DIR) / '.cache' / 'ptr-preview')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--candidate', type=Path)
        parser.add_argument('--confirm-sha256', default='')

    def handle(self, *args, **options):
        try:
            result = sync_ptr_12_2_preview(options['build'], options['cache_dir'], apply=options['apply'],
                                          candidate=options['candidate'], confirm_sha256=options['confirm_sha256'],
                                          progress=self.stderr.write)
        except (JournalState.DoesNotExist, ValueError, TypeError, KeyError, OSError, requests.RequestException) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
