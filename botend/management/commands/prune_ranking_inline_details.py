"""按表分批核验中央事实对旧榜单内联详情的覆盖情况。"""
import json

from django.core.management.base import BaseCommand, CommandError

from botend.models import SpecDungeonRanking, SpecRaidRanking
from botend.services.wcl_combatant_snapshot import prune_covered_ranking_inline_details


class Command(BaseCommand):
    help = '默认只读预览，字节数为紧凑 JSON 估算，不代表数据库文件缩容。'

    def add_arguments(self, parser):
        parser.add_argument('--target', choices=('all', 'dungeon', 'raid'), default='all', help='目标榜单')
        parser.add_argument('--apply', action='store_true', help='清空已核验覆盖的字段')
        parser.add_argument('--limit', type=int, default=500, help='每批扫描行数（1 至 2000）')
        parser.add_argument('--max-batches', type=int, default=1, help='每张表的批数上限（1 至 200）')
        parser.add_argument('--after', type=int, default=0, help='从该主键之后开始，仅限单表')

    def handle(self, *args, **options):
        target, after = options['target'], options['after']
        if after < 0 or (target == 'all' and after):
            raise CommandError('起始主键必须非负，非零时须指定单张榜单')
        if not 1 <= options['max_batches'] <= 200 or not 1 <= options['limit'] <= 2000:
            raise CommandError('批数须在 1 至 200 之间，每批须在 1 至 2000 行之间')
        tables = {}
        for name, model in (('dungeon', SpecDungeonRanking), ('raid', SpecRaidRanking)):
            if target not in ('all', name):
                continue
            cursor = after
            totals = dict(scanned=0, cleared_rows=0, cleared_gear=0, cleared_talents=0,
                          preserved_uncovered_gear=0, preserved_uncovered_talents=0, cleared_bytes=0)
            for batch in range(1, options['max_batches'] + 1):
                result = prune_covered_ranking_inline_details(
                    model, apply=options['apply'], after=cursor, limit=options['limit'])
                for key in totals:
                    totals[key] += result[key]
                cursor = result['next_cursor']
                if not result['has_more']:
                    break
            tables[name] = dict(result, batches=batch, **totals)
        return json.dumps(dict(apply=options['apply'], tables=tables), ensure_ascii=False)
