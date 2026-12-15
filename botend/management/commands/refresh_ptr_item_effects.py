import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from requests import RequestException

from botend.models import SeasonMeta
from botend.services.ptr_item_effect_refresh import refresh


class Command(BaseCommand):
    help = '按构建校验并刷新指定 12.2 PTR 掉落装备的当前批次特效，默认只预览。'

    def add_arguments(self, parser):
        parser.add_argument('--build', required=True)
        parser.add_argument('--item-id', type=int, action='extend', nargs='+', required=True)
        parser.add_argument('--dbc-dir', type=Path, default=Path(settings.BASE_DIR) / '.cache' / 'ptr-effects')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true')
        mode.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            report = refresh(options['build'], options['item_id'], options['dbc_dir'], apply=options['apply'])
        except (ValueError, TypeError, KeyError, OSError, RequestException, SeasonMeta.DoesNotExist) as exc:
            raise CommandError(f'PTR 特效刷新失败，未写入：{exc}') from exc
        self.stdout.write(json.dumps(report, ensure_ascii=False))
