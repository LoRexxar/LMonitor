"""导入 PTR 地图客户端资料、重放公开日志缓存或增量补采。"""

import json
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from botend.services.ptr_mplus_atlas.storage import (
    auto_control, current_build, import_client, refresh_discovered, refresh_journal, refresh_targeting, supplement_control,
)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--build', help='完整的 PTR 构建号，手动导入默认读取 DB2 来源清单')
        parser.add_argument('--db2', type=Path, help='同构建副本挖掘 DB2 导出目录')
        parser.add_argument('--assets', type=Path, help='同构建补充 DB2 与 CASC 导出目录')
        parser.add_argument('--replay', type=Path, help='当前 PTR 赛季公开报告事件缓存目录')
        actions = parser.add_mutually_exclusive_group()
        actions.add_argument('--follow', action='store_true', help='跟进已完成的 wowxptr 资料，不采集日志')
        actions.add_argument('--players', action='store_true', help='仅同步当前同版职业解法，不访问 WCL')
        parser.add_argument('--offline', action='store_true', help='跟进时仅使用本地已校验的来源')
        actions.add_argument('--refresh-journal', action='store_true', help='仅按同版手册补齐当前目录，可带同源 DB2 和素材')
        actions.add_argument('--fetch', type=int, metavar='场次', help='按已发现的报告补采，最多 20 场')

        actions.add_argument('--refresh-all', action='store_true', help='刷新八本、补名单并为入选场次补控场')
        actions.add_argument('--backfill', action='store_true', help='只回填现有角色名单并重新选样')
        parser.add_argument('--refresh-targeting', action='store_true', help='回补入选场次的目标职责并重新投影')
        parser.add_argument('--translate', action='store_true', help='调用翻译服务补齐当前投影的英文')
        parser.add_argument('--patterns', action='append', default=[], metavar='报告-场次',
                            help='仅给当前公开场次补实战配对，最多六场')
        parser.add_argument('--control', action='append', default=[], metavar='报告-场次',
                            help='仅为指定已入库公开场次补充玩家控制证据，每次最多 6 场')

    def handle(self, **options):
        build, db2, assets, replay, fetch = (options[k] for k in ('build', 'db2', 'assets', 'replay', 'fetch'))
        if build and not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', build):
            raise CommandError('请输入 PTR 的完整客户端构建号')
        controls = [re.fullmatch(r'([A-Za-z0-9]{16})-([1-9][0-9]{0,7})', key) for key in options['control']]
        if len(controls) > 6 or not all(controls):
            raise CommandError('--control 接受报告代码-场次编号，每次最多 6 场')
        action = options['refresh_targeting'] or fetch is not None or controls or options['refresh_all'] or options['translate'] or options['backfill']
        if options['patterns']:
            from botend.services.ptr_mplus_atlas.storage import supplement_patterns
            keys = [re.fullmatch(r'([A-Za-z0-9]{16})-([1-9][0-9]{0,7})', key) for key in options['patterns']]
            if (action or db2 or assets or build or options['players'] or (options['offline'] and not replay)
                    or (replay and (len(keys) != 1 or not replay.is_file()))
                    or options['refresh_journal'] or options['follow'] or len(keys) > 6 or not all(keys)):
                raise CommandError('--patterns 单独使用，接受报告代码-场次编号，每次最多 6 场')
            for code, fight in dict.fromkeys((m[1], int(m[2])) for m in keys):
                try:
                    self.stdout.write(supplement_patterns(code, fight, replay=replay))
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    raise CommandError('补证中止，场次或事件不完整') from exc
            return
        if options['players']:
            from botend.services.ptr_mplus_atlas.player_sources import refresh_players
            if action or replay or db2 or assets or build:
                raise CommandError('--players 仅可搭配 --offline')
            try:
                result = refresh_players(offline=options['offline'])
            except (ValueError, KeyError, TypeError, OSError) as error:
                raise CommandError(f'同步职业解法失败：{error}') from error
            self.stdout.write(json.dumps(result, ensure_ascii=False))
            return
        if options['follow']:
            from botend.services.ptr_mplus_atlas.follow import follow_ptr
            if action or replay or db2 or assets or build:
                raise CommandError('--follow 仅可搭配 --offline')
            try:
                result = follow_ptr(offline=options['offline'])
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise CommandError(f'资料跟进失败：{error}') from error
            self.stdout.write(json.dumps(result, ensure_ascii=False))
            return
        if options['offline']:
            raise CommandError('--offline 仅用于 --follow 或 --players')
        if options['refresh_journal']:
            if action or replay or bool(db2) != bool(assets):
                raise CommandError('补手册须独立执行，--db2 和 --assets 须成对指定')
            try:
                result = refresh_journal(build, db2, assets)
            except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
                raise CommandError(f'补手册失败：{error}') from error
            self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return
        if bool(db2) != bool(assets) or (replay and not db2) or not (db2 or action):
            raise CommandError('初始化需要 --db2 和 --assets，可搭配 --replay。在线增量使用 --fetch，指定场次补证使用 --control。')
        if fetch is not None and not 0 <= fetch <= 20:
            raise CommandError('--fetch 的范围为 0 到 20')
        if replay and not replay.is_dir():
            raise CommandError('缓存目录不存在')
        result = {}
        try:
            if db2:
                build = build or json.loads((db2 / 'Spell.csv.manifest.json').read_bytes())['identity']['build']
                result['导入'] = import_client(build, db2, assets, sorted(replay.glob('*.json')) if replay else ())
            if options['refresh_all']:
                result['增量'] = refresh_discovered(version=build)
                active = current_build()
                if not active:
                    raise CommandError('请先导入怪物库')
                if not result['增量'].get('deferred'):
                    result['控场'] = auto_control(active)
                result['入选'] = {name: len(data['runs']) for name, data in
                                  active.dungeons.values_list('name', 'projection')}
            elif options['backfill']:
                result['回填'] = refresh_discovered(max_fights=0)
            elif fetch is not None:
                result['增量'] = refresh_discovered(version=build, max_fights=fetch)
            if controls:
                result['怪物控场'] = supplement_control([(match[1], int(match[2])) for match in controls], version=build)
            if options['refresh_targeting']:
                result['目标职责'] = refresh_targeting()
            if options['translate']:
                from botend.services.ptr_mplus_atlas.localization import translate_current
                result['翻译'] = translate_current()
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            raise CommandError(f'同步失败，请核查已完成步骤：{error}') from error
        self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
