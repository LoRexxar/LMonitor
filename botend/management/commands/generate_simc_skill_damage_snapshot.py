import fcntl
import json
import os
import stat
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from botend.models import SimcBackendBinary, SimcProfile, SimcSkillDamageSnapshot
from botend.services.simc_heavy_job_lock import (
    SimcHeavyJobLockBusy,
    acquire_simc_heavy_job_lock,
)
from botend.services.simc_skill_damage import SimcSkillDamageSnapshotService
from botend.services.simc_profile_product_io import write_profile_product


class Command(BaseCommand):
    help = 'Generate a skill-damage snapshot, isolating every spec in a short-lived child process.'

    def add_arguments(self, parser):
        parser.add_argument('--snapshot-id', type=int, required=True)
        parser.add_argument('--branch', choices=('retail', 'ptr'), help='默认使用快照记录的分支')
        parser.add_argument('--backend-id', type=int)
        profile = parser.add_mutually_exclusive_group()
        profile.add_argument('--profile-id', type=int)
        profile.add_argument('--augmentation-probe', action='store_true', help='使用归一化专用增辉角色')
        parser.add_argument('--output')
        parser.add_argument('--ready-file')
        parser.add_argument('--scope-catalog', help='父进程已校验的全局增伤 DBC 目录')

    def handle(self, *args, **options):
        snapshot = None
        skip_failure_update = False
        try:
            snapshot = SimcSkillDamageSnapshot.objects.defer('payload').filter(
                pk=options['snapshot_id'],
            ).first()
            if snapshot is None:
                raise CommandError('snapshot 不存在')
            branch = options.get('branch') or snapshot.data_branch
            if branch != snapshot.data_branch:
                skip_failure_update = True
                raise CommandError('--branch 与快照记录不一致')
            backend = None
            if options.get('backend_id'):
                backend = SimcBackendBinary.objects.filter(pk=options['backend_id']).first()
                if backend is None:
                    raise CommandError('backend 不存在')
            service = SimcSkillDamageSnapshotService(snapshot, backend=backend, data_branch=branch)
            if options.get('scope_catalog'):
                service._load_global_damage_talent_catalog(json.loads(
                    Path(options['scope_catalog']).read_text(encoding='utf-8'),
                ))

            profile_id = options.get('profile_id')
            if profile_id or options.get('augmentation_probe'):
                output = options.get('output')
                if not output:
                    raise CommandError('profile 子进程必须指定 --output')
                profile = (SimcProfile.objects.filter(pk=profile_id).first() if profile_id
                           else service.augmentation_probe())
                if profile is None:
                    raise CommandError('profile 不存在')
                if (profile.use_ptr is True) != (branch == 'ptr'):
                    skip_failure_update = True
                    raise CommandError('profile 与快照分支不一致')
                result = service._generate_profile_product_actor(profile)
                write_profile_product(output, result)
                return

            lock_path = Path(tempfile.gettempdir()) / f'lmonitor-skill-snapshot-{snapshot.pk}.lock'
            lock_flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
            lock_fd = os.open(lock_path, lock_flags, 0o600)
            with os.fdopen(lock_fd, 'w') as lock_file:
                lock_stat = os.fstat(lock_file.fileno())
                if lock_stat.st_uid != os.getuid() or not stat.S_ISREG(lock_stat.st_mode):
                    raise CommandError('快照生成锁文件不安全')
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    skip_failure_update = True
                    raise CommandError('该快照已有生成进程') from exc
                try:
                    with acquire_simc_heavy_job_lock():
                        snapshot.refresh_from_db(fields=['status'])
                        if branch == 'ptr' and snapshot.status == SimcSkillDamageSnapshot.STATUS_SUCCEEDED:
                            raise CommandError('PTR 成功快照为只读，请按当前数据集修订申请新快照')
                        ready_file = options.get('ready_file')
                        if ready_file:
                            Path(ready_file).write_text(str(snapshot.pk), encoding='utf-8')
                        service.generate(isolate_profiles=True)
                except SimcHeavyJobLockBusy as exc:
                    raise CommandError('另一个 SimC 重型作业正在运行') from exc
        except Exception as exc:
            if snapshot is not None and not skip_failure_update:
                SimcSkillDamageSnapshot.objects.filter(pk=snapshot.pk).exclude(
                    status=SimcSkillDamageSnapshot.STATUS_SUCCEEDED,
                ).update(
                    status=SimcSkillDamageSnapshot.STATUS_FAILED,
                    error_text=str(exc)[:4000],
                    completed_at=timezone.now(),
                )
            if isinstance(exc, CommandError):
                raise
            raise CommandError(str(exc)) from exc
