"""预览或合并当前分支的技能最终展示资料。"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from botend.services.simc_ptr_spell_tooltips import prepare_ptr_spell_tooltips
from botend.services.wow_spell_display import prepare_ptr_spell_names, sync_spell_display


class Command(BaseCommand):
    help = '中央技能描述合并：默认仅预览，--apply 写入，重复执行不新增相同资料'

    def add_arguments(self, parser):
        parser.add_argument('--branch', choices=('retail', 'ptr', 'all'), default='all')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--batch-size', type=int, default=200)
        indices = parser.add_mutually_exclusive_group()
        indices.add_argument('--ptr-name-build', help='准备该完整 PTR 构建的只读 Wago 技能名称索引')
        indices.add_argument('--ptr-tooltip-build', help='离线求值并准备同构建的只读 Wago 技能说明索引')
        parser.add_argument('--wago-cache-root', type=Path, default=Path(settings.BASE_DIR) / '.cache' / 'ptr-preview')

    def handle(self, *args, **options):
        if options['batch_size'] < 1:
            raise CommandError('批次大小必须大于零')
        index_build = options['ptr_name_build'] or options['ptr_tooltip_build']
        if index_build:
            if options['branch'] != 'ptr':
                flag = '--ptr-tooltip-build' if options['ptr_tooltip_build'] else '--ptr-name-build'
                raise CommandError(f'{flag} 必须指定 --branch ptr')
            prepare = prepare_ptr_spell_tooltips if options['ptr_tooltip_build'] else prepare_ptr_spell_names
            report = prepare(index_build, options['wago_cache_root'], apply=options['apply'])
            self.stdout.write(('已写入：' if options['apply'] else '仅预览：') + json.dumps(report, ensure_ascii=False))
            return
        branches = ('retail', 'ptr') if options['branch'] == 'all' else (options['branch'],)
        for branch in branches:
            report = sync_spell_display(branch=branch, apply=options['apply'], batch_size=options['batch_size'])
            self.stdout.write(('已写入：' if options['apply'] else '仅预览：') + json.dumps(report, ensure_ascii=False))
