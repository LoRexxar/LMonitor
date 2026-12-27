import json

from django.core.management.base import BaseCommand, CommandError

from botend.services.simc_trinket34 import execute, valid_scene, SCENES, OLD_SCENES
from botend.services import simc_benchmark_result_snapshot as snapshots


class Command(BaseCommand):
    help = '34号 PTR 饰品面板冻结补算，默认只读预演'

    def add_arguments(self, parser):
        parser.add_argument('action', nargs='?', default='preview',
                            choices=['preview', 'queue', 'status', 'retry', 'verify', 'publish', 'rollback'])
        parser.add_argument('--confirm', default='')

    def handle(self, *args, **options):
        action = options['action']
        try:
            result = execute(action, options['confirm'])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False))
        if action in ('publish', 'rollback'):
            snapshots.invalidate_result_snapshot(34)
            snapshots.rebuild_panel_result_snapshot(34)
            index = snapshots._index(34) or {}
            if (index.get('publication_revision') != snapshots._publication_revision(34)
                    or len(index.get('files', {})) != 64 or set(index['files']) != set(index['details_files'])):
                raise CommandError('数据库已切换，索引尚未就绪，请重试相同命令')
            expected = 2148 if result['state']['active'] else 2136
            scenes = SCENES if result['state']['active'] else OLD_SCENES
            for kind in ('files', 'details_files'):
                total = 0
                for key, name in index[kind].items():
                    data = snapshots._load(snapshots._panel_dir(34) / 'coordinates' / name, {})
                    rows = data.get('coordinates', [])
                    if len(rows) != 1 or snapshots._coordinate_key(rows[0]) != key or not valid_scene(rows[0], scenes):
                        raise CommandError('坐标文件与索引不符，请重建快照')
                    total += len(rows[0]['candidates'])
                if total != expected:
                    raise CommandError('已切换，快照位置数有误，请复核')
            self.stdout.write('摘要及明细索引已核实 ' + index['generation'])
