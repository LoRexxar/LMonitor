"""按专精重采治疗榜，在已完成的副本或首领难度处续跑。"""
from contextlib import contextmanager, nullcontext
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from botend.constants.wow import SPEC_ROLE
from botend.controller.plugins.portal.SpecDetailAggregationMonitor import SpecDetailAggregationMonitor
from botend.controller.plugins.portal.SpecDetailRankingMonitor import SpecDetailRankingMonitor
from botend.models import MonitorTask, SeasonMeta
from botend.services.monitor_task_execution import monitor_task_execution
from botend.services.mplus_dps_rankings_service import publish_current_mplus_dps_rankings
from botend.services.spec_aggregation_cache import load_work, save_work
from botend.services.spec_stats_snapshot import content_digest
from botend.services.wcl_collection_cycle import active_cycle, task_lease_guard


class HealerMonitor(SpecDetailRankingMonitor):
    def __init__(self, season, identity, restart, task):
        super().__init__(None, task)
        self.healer_spec = identity
        self.season = season
        self.key = 'healer-hps:' + ':'.join(identity)
        self.signature = content_digest([season.mplus_encounters, season.raid_encounters])
        self.done = set() if restart else set(load_work(season.pk, self.key, self.signature) or [])

    def _ranking_scope(self):
        cls, spec = self.healer_spec
        return {cls: [spec]}, dict(class_name=cls, spec_name=spec)

    @contextmanager
    def _scope_transaction(self):
        # 数据库提交成功后才能推进文件检查点。
        self.writing = True
        with task_lease_guard(self.task), super()._scope_transaction():
            yield
        self.writing = False
        self._save_progress()

    def _scope_complete(self, scope):
        return scope in self.done

    def _checkpoint(self, scope):
        self.done.add(scope)
        if not getattr(self, 'writing', False):
            self._save_progress()

    def _save_progress(self):
        save_work(self.season.pk, self.key, self.signature, sorted(self.done), strict=True)


class Command(BaseCommand):
    help = '仅重采治疗 HPS。默认预览，重复执行续跑，--restart 从头采集。'

    def add_arguments(self, parser):
        parser.add_argument('--mode', choices=['mplus', 'raid', 'all'], default='all')
        parser.add_argument('--limit-specs', type=int, default=7)
        parser.add_argument('--restart', action='store_true')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--apply', action='store_true')
        mode.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        season = SeasonMeta.objects.filter(is_active=True).first()
        if not season or not 1 <= options['limit_specs'] <= 7:
            raise CommandError('需要活跃赛季，专精数量范围为 1–7')
        specs = [key for key, role in SPEC_ROLE.items() if role == 'healer'][:options['limit_specs']]
        self.stdout.write(f"赛季 {season.pk}，{options['mode']} HPS，{specs}")
        if not options['apply']:
            return
        task = 'SpecDetailRankingMonitor'
        lease = monitor_task_execution(task) if MonitorTask.objects.filter(name=task).exists() else nullcontext()
        with lease as owner:
            if active_cycle(season.pk):
                raise CommandError('当前采集周期尚未发布，请发布后重试，避免更换冻结样本。')
            for identity in specs:
                monitor = HealerMonitor(season, identity, options['restart'], owner)
                directory = Path(settings.MEDIA_ROOT or 'media') / 'aggregated' / str(season.pk) / identity[0] / identity[1]
                directory.mkdir(parents=True, exist_ok=True)
                if options['mode'] != 'raid' and season.mplus_encounters:
                    if not monitor._collect_dungeon_rankings(season):
                        raise CommandError('大秘境采集暂停，请在 WCL 退避结束后续跑')
                    SpecDetailAggregationMonitor._aggregate_dungeon(season, *identity, str(directory))
                if options['mode'] != 'mplus' and season.raid_encounters:
                    for difficulty, name in ((5, 'Mythic'), (4, 'Heroic')):
                        if not monitor._collect_raid_rankings(season, difficulty, name):
                            raise CommandError('团本采集暂停，请在 WCL 退避结束后续跑')
                    SpecDetailAggregationMonitor._aggregate_raid(season, *identity, str(directory))
                self.stdout.write(f'{identity} HPS 快照已重建')
            if options['mode'] != 'raid' and season.mplus_encounters:
                publish_current_mplus_dps_rankings(season)
