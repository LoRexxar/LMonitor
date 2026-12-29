"""显式启动的单进程编排执行器。无维护、无普通队列扫描。"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, transaction
from django.utils import timezone

from botend.models import SimcBackendBinary, SimcTask
from botend.services.simc_sequence import REVISION, digest, receipt
from botend.services.simc_worker import SimcWorker


def probe(binary, sha):
    if digest(binary) != sha:
        raise CommandError('专用引擎摘要不符')
    for ptr, build in ((0, '12.1.7.71586 Live'), (1, '12.2.0.71601 PTR')):
        result = subprocess.run([
            str(binary), f'ptr={ptr}', 'mage=probe', 'spec=frost', 'level=90', 'iterations=3',
            'threads=1', 'fixed_time=1', 'max_time=10', 'actions=wait,sec=0.2,if=time<0.1',
            'actions+=/lm_finish_v1',
        ], capture_output=True, timeout=20)
        header = result.stdout.partition(b'\n')[0]
        if (result.returncode or build.encode() not in header
                or not re.search(rb'git build HEAD ' + REVISION.encode() + rb'[,)]', header)
                or not re.search(rb'SimSeconds\s*=\s*0\.400\s', result.stdout)):
            raise CommandError('专用引擎实测未通过，请核对双服数据和逐轮终止补丁')


class SequenceWorker(SimcWorker):
    heartbeat_ceiling = 3.0

    def __init__(self, binary, sha):
        probe(binary, sha)
        super().__init__()
        self.backend = SimcBackendBinary.objects.get(identifier='production', is_active=True, current_version=REVISION)
        if self.backend.simc_path and Path(self.backend.simc_path).resolve() == binary:
            raise CommandError('必须使用独立产物，不能指定现役引擎')
        self.sha = sha
        self.monitor.simc_path = str(binary)
        self.monitor.sequence_sha = sha

    def announce(self, online, busy=False):
        path = receipt()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(backend=self.backend.pk, revision=REVISION, busy=busy,
                    sha256=self.sha, at=time.time() if online else 0)
        tmp = path.with_suffix(f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data), encoding='utf-8')
        os.replace(tmp, path)

    def _heartbeat_cycle(self, task_id, claimed_at):
        self.announce(True, busy=True)
        SimcTask.objects.filter(pk=task_id, current_status=1, started_at=claimed_at).update(modified_time=timezone.now())

    def consume_once(self):
        close_old_connections()
        with transaction.atomic():
            task = SimcTask.objects.select_for_update().filter(
                backend_id=self.backend.pk, is_active=True, current_status=0,
                execution_owner=SimcTask.EXECUTION_OWNER_LOCAL, mode='normal', is_benchmark_task=False,
                simulation_params__cast_plan__mode='sequence', mode_params__has_key='sequence_sha',
            ).order_by('id').first()
            if not task:
                return False
            self.announce(True, busy=True)
            task.started_at = timezone.now()
            task.current_status = 1
            task.save(update_fields=['current_status', 'started_at', 'modified_time'])
        stop, thread = self._start_heartbeat(task.pk, task.started_at)
        try:
            if (task.mode_params['sequence_sha'] != self.sha or task.backend.current_version != REVISION
                    or digest(self.monitor.simc_path) != self.sha):
                raise CommandError('编排引擎已变化，请重新确认后试跑')
            self.monitor.process_simc_task(task, already_claimed=True)
        except Exception as exc:
            self._mark_unexpected_failure(task, exc, task.started_at)
            raise
        finally:
            stop.set()
            thread.join()
            self.announce(True)
        return True


class Command(BaseCommand):
    help = '仅运行已验真的按序列结束任务；独立于通用 Worker 和 Agent'

    def add_arguments(self, parser):
        parser.add_argument('--binary', type=Path, required=True)
        parser.add_argument('--sha256', required=True)

    def handle(self, *args, **options):
        worker = SequenceWorker(options['binary'].resolve(strict=True), options['sha256'])
        try:
            while True:
                worker.announce(True)
                if not worker.consume_once():
                    time.sleep(1)
        finally:
            worker.announce(False)
