"""预览或合并当前分支的技能最终展示资料。"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from botend.services.wow_spell_display import prepare_ptr_spell_names, sync_spell_display


class Command(BaseCommand):
    help = '中央技能描述合并：默认仅预览，--apply 写入，重复执行不新增相同资料'

    def add_arguments(self, parser):
        parser.add_argument('--branch', choices=('retail', 'ptr', 'all'), default='all')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--batch-size', type=int, default=200)
        parser.add_argument('--ptr-name-build', help='准备该完整 PTR 构建的只读 Wago 技能名称索引')
        parser.add_argument('--wago-cache-root', type=Path, default=Path(settings.BASE_DIR) / '.cache' / 'ptr-preview')

    def handle(self, *args, **options):
        if options['batch_size'] < 1:
            raise CommandError('批次大小必须大于零')
        if options['ptr_name_build']:
            if options['branch'] != 'ptr':
                raise CommandError('--ptr-name-build 必须指定 --branch ptr')
            report = prepare_ptr_spell_names(options['ptr_name_build'], options['wago_cache_root'], apply=options['apply'])
            self.stdout.write(('已写入：' if options['apply'] else '仅预览：') + json.dumps(report, ensure_ascii=False))
            return
        branches = ('retail', 'ptr') if options['branch'] == 'all' else (options['branch'],)
        for branch in branches:
            report = sync_spell_display(branch=branch, apply=options['apply'], batch_size=options['batch_size'])
            self.stdout.write(('已写入：' if options['apply'] else '仅预览：') + json.dumps(report, ensure_ascii=False))
