"""按主键分批修复失败或取消任务下无有效租约的未终结运行记录。"""
import json
from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from botend.models import SimcTask, SimulationRun
from botend.services.simc_task_service import RUN_LEASE_RESET, release_idle_run_agents


TARGETS = {
    3: ('failed', '父任务已失败（僵尸 Run 修复）'),
    5: ('cancelled', '父任务已取消（僵尸 Run 修复）'),
}
OPEN = ('pending', 'running')


@transaction.atomic
def _repair_batch(batch):
    tasks = {task.pk: task for task in SimcTask.objects.select_for_update().filter(
        pk__in={row['task_id'] for row in batch}).order_by('pk').only('current_status', 'completed_at')}
    runs = SimulationRun.objects.select_for_update().filter(pk__in=[row['pk'] for row in batch]).order_by(
        'task_id', 'pk').only('task_id', 'status', 'lease_expires_at', 'lease_agent', 'completed_at', 'error_detail')
    changes, agents = [], set()
    now = timezone.now()
    for run in runs:
        task = tasks.get(run.task_id)
        if (not task or task.current_status not in TARGETS or run.status not in OPEN
                or (run.lease_expires_at and run.lease_expires_at > now)):
            continue
        if run.lease_agent_id:
            agents.add(run.lease_agent_id)
        run.status, reason = TARGETS[task.current_status]
        run.completed_at = run.completed_at or task.completed_at or now
        run.error_detail = run.error_detail or reason
        for field, value in RUN_LEASE_RESET.items():
            setattr(run, field, value)
        changes.append(run)
    SimulationRun.objects.bulk_update(
        changes, ['status', 'completed_at', 'error_detail', *RUN_LEASE_RESET], batch_size=100)
    release_idle_run_agents(agents)
    return len(changes)


class Command(BaseCommand):
    help = '默认只读预览已失败或取消任务下的僵尸 Run，仅 --apply 写入。'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='实际修复')
        parser.add_argument('--after', type=int, default=0, help='从该运行记录主键之后开始')
        parser.add_argument('--batch-size', type=int, default=500, help='每批记录数（1 至 2000）')
        parser.add_argument('--max-batches', type=int, default=20, help='批数上限（1 至 5000）')
        parser.add_argument('--json', action='store_true', help='输出 JSON 摘要')

    def handle(self, *args, **options):
        cursor, size = options['after'], options['batch_size']
        if cursor < 0 or not 1 <= size <= 2000 or not 1 <= options['max_batches'] <= 5000:
            raise CommandError('游标须非负，每批 1 至 2000 条，批数 1 至 5000')
        scanned = repaired = skipped = 0
        tasks, runs = Counter(), Counter()
        candidates = SimulationRun.objects.filter(
            Q(lease_expires_at__isnull=True) | Q(lease_expires_at__lte=timezone.now()),
            status__in=OPEN, task__current_status__in=TARGETS,
        ).order_by('pk').values('pk', 'task_id', 'task__current_status', 'status')
        for _ in range(options['max_batches']):
            page = list(candidates.filter(pk__gt=cursor)[:size + 1])
            more = len(page) > size
            batch = page[:size]
            if not batch:
                break
            scanned += len(batch)
            cursor = batch[-1]['pk']
            tasks.update(str(row['task__current_status']) for row in batch)
            runs.update(row['status'] for row in batch)
            if options['apply']:
                updated = _repair_batch(batch)
                repaired += updated
                skipped += len(batch) - updated
            if not more:
                break
        if options['json']:
            return json.dumps(dict(apply=options['apply'], scanned=scanned, repaired=repaired,
                                   skipped=skipped, by_task_status=tasks, by_run_status=runs,
                                   next_cursor=cursor, has_more=more), sort_keys=True)
        mode = '实际修复' if options['apply'] else '只读预览'
        return f'{mode}，候选 {scanned} 条，已修复 {repaired} 条，跳过 {skipped} 条，游标 {cursor}，还有后续 {more}'
