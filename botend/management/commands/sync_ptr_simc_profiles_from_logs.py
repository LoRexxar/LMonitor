"""从已有 12.2 PTR 大秘境日志样本恢复 SimC 玩家与天赋资源。"""

from functools import partial

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from botend.models import SimcBackendBinary
from botend.services.simc_heavy_job_lock import SimcHeavyJobLockBusy, acquire_simc_heavy_job_lock
from botend.services.simc_player_config import canonical_simc_profile_key
from botend.services.simc_wcl_profile_recovery import recover_ptr_profiles, validate_with_simc


class Command(BaseCommand):
    help = '从站内 PTR 大秘境日志恢复 SimC 实战装备与热门天赋'

    def add_arguments(self, parser):
        parser.add_argument('--specs', default='', help='逗号分隔的职业_专精键，留空处理全部')
        parser.add_argument('--max-talents-per-spec', type=int, default=2)
        parser.add_argument('--min-samples', type=int, default=1)
        parser.add_argument('--validate', action='store_true', help='用本机 SimC 实跑校验 12.2 PTR 输入')
        parser.add_argument('--simc-binary', default='')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        specs = set()
        for raw in options['specs'].split(','):
            if raw.strip():
                key = canonical_simc_profile_key(raw)
                if not key:
                    raise CommandError(f'无法识别专精：{raw.strip()}')
                specs.add(key)
        max_talents = options['max_talents_per_spec']
        min_samples = options['min_samples']
        if max_talents < 1 or min_samples < 1:
            raise CommandError('--max-talents-per-spec 和 --min-samples 必须为正整数')
        recovery_options = dict(specs=specs, max_talents_per_spec=max_talents,
                                min_samples=min_samples, dry_run=options['dry_run'])
        if options['validate']:
            binary_path = options['simc_binary'] or SimcBackendBinary.objects.filter(
                identifier='production', is_active=True,
            ).values_list('simc_path', flat=True).first()
            binary_path = binary_path or (getattr(settings, 'SIMC_CONFIG', {}) or {}).get('simc_path')
            if not binary_path:
                raise CommandError('找不到 SimC 二进制，请传 --simc-binary')
            try:
                with acquire_simc_heavy_job_lock():
                    report = recover_ptr_profiles(
                        **recovery_options, validate=partial(validate_with_simc, binary_path),
                    )
            except SimcHeavyJobLockBusy as exc:
                raise CommandError('另一个 SimC 重型作业正在运行') from exc
        else:
            report = recover_ptr_profiles(**recovery_options)
        action = '预览恢复' if options['dry_run'] else '已恢复'
        self.stdout.write(f'{action}：玩家配置 {report["profiles"]} 项，天赋 {report["talents"]} 项')
        for spec, reason in report['skipped'].items():
            self.stdout.write(f'{spec} 未完全恢复：{reason}')
        for spec, reason in report['validation_failures'].items():
            self.stderr.write(f'{spec} 校验失败，保留原资源：{reason}')
