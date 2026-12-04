"""预检、准备或发布 12.2 PTR 同构建中文资料。"""
import json
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from botend.journal_models import JournalState
from botend.models import SeasonMeta
from botend.services.article_translation_service import TRANSLATION_ENGINES, build_translation_service
from botend.services.ptr_preview_localization import apply_localization, prepare_localization


class Command(BaseCommand):
    help = '核对 12.2 PTR 中文缺项；--prepare 调用翻译，--apply 应用核对过的离线计划'

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--prepare', action='store_true', help='生成缺项译文并缓存')
        mode.add_argument('--apply', action='store_true', help='应用已完成且哈希匹配的中文计划')
        parser.add_argument('--candidate', type=Path, help='037 的已发布候选 JSON')
        parser.add_argument('--plan', type=Path, help='中文计划 JSON')
        parser.add_argument('--confirm-sha256', default='', help='确认本次应用的计划 SHA-256')
        parser.add_argument('--engine', choices=sorted(TRANSLATION_ENGINES), default='fallback')
        parser.add_argument('--refresh-sources', action='store_true', help='重读所属构建的官方中英文表')
        parser.add_argument('--cache-dir', type=Path, default=Path(settings.BASE_DIR) / '.cache' / 'ptr-preview')

    def handle(self, *args, **options):
        try:
            if options['apply']:
                if not options['plan'] or not options['confirm_sha256']:
                    raise ValueError('应用必须指定 --plan 和 --confirm-sha256')
                result = apply_localization(options['plan'], options['confirm_sha256'])
            else:
                if not options['candidate']:
                    raise ValueError('预检和准备必须指定已发布的 --candidate')
                service = build_translation_service(options['engine']) if options['prepare'] else None
                result = prepare_localization(options['candidate'], options['cache_dir'], service, self.stderr.write,
                                              refresh=options['refresh_sources'])
        except (JournalState.DoesNotExist, SeasonMeta.DoesNotExist, OSError, ValueError,
                TypeError, KeyError, requests.RequestException) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
