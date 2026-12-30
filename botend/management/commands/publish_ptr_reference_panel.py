"""只维护 PTR 分支的公开范围，可选择登记现有场景的排行任务。"""

import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.models import SimcProfile, SimcReferencePublication, SimcReferenceSimulationConfig
from botend.services.simc_ptr_apl_selection import executable_specs, ptr_resources, ptr_snapshot
from botend.services.simc_ptr_inputs import ALL_SPECS, SOURCE
from botend.services.simc_reference_simulations import (
    active_scenarios, enqueue_configs, initialize_settings, scenario_simulation_params, validate_config,
)


class Command(BaseCommand):
    help = '发布 PTR 系统配装、双英雄天赋和 APL，默认不排队，不操作正式服'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--enqueue', action='store_true')
        parser.add_argument('--user-id', type=int)
        parser.add_argument('--snapshot-id', type=int, help='指定目标快照，默认从启用配装推断唯一修订')
        parser.add_argument('--spec', choices=ALL_SPECS, action='append')

    @transaction.atomic
    def handle(self, *args, **opts):
        if opts['enqueue']:
            raise CommandError('旧成绩批次写入已关闭，请在方案管理中试跑并采用')
        try:
            dry = opts['dry_run']
            enqueue = opts['enqueue']
            if enqueue and not dry and (opts['user_id'] or 0) < 1:
                raise CommandError('投递必须指定 --user-id')
            if opts['snapshot_id']:
                revision = ptr_snapshot(opts['snapshot_id']).simc_revision
            else:
                revisions = set(SimcProfile.objects.filter(
                    source=SOURCE, user_id=None, is_active=True, use_ptr=True,
                    spec__in=opts['spec'] or ALL_SPECS,
                ).values_list('sync_version', flat=True))
                if len(revisions) != 1:
                    raise ValueError('无法确定唯一 PTR 修订，请指定 --snapshot-id')
                revision = revisions.pop()
            specs = executable_specs(revision, opts['spec'])
            report = dict(revision=revision, dry_run=dry, specs={})
            configs = []
            bounded = False
            settings = None if dry else initialize_settings(use_ptr=True)
            for spec in specs:
                profile, talents, apl = ptr_resources(spec, revision, lock=not dry)
                public = dict(profiles=[profile.pk], talents=[t.pk for t in talents.values()], apls=[apl.pk])
                report['specs'][spec] = public
                if dry:
                    continue
                config, _ = SimcReferenceSimulationConfig.objects.get_or_create(
                    spec_key=spec, use_ptr=True, defaults={'settings': settings})
                if config.settings_id != settings.pk:
                    raise ValueError(f'{spec} 配置未绑定 PTR 设置')
                publication, _ = SimcReferencePublication.objects.select_for_update().get_or_create(
                    spec_key=spec, use_ptr=True)
                preserve_bindings = publication.is_published
                if not publication.is_published:
                    publication.is_published = True
                    publication.save()
                for field, ids in public.items():
                    relation = getattr(publication, field)
                    if set(relation.values_list('pk', flat=True)) != set(ids):
                        if field == 'talents' and preserve_bindings:
                            bounded |= bool(relation.exclude(pk__in=ids).exists())
                            relation.add(*ids)
                        else:
                            relation.set(ids)
                configs.append(config.pk)
            if enqueue and not dry:
                validate_config(config)
                if settings.backend.current_version != revision or settings.backend.is_updating:
                    raise ValueError('PTR 设置后端修订不符或正在更新')
                counts = [scenario_simulation_params(scene)['desired_targets'] for scene in active_scenarios(config)]
                if sorted(counts) not in ([1, 5], [1, 8]):
                    raise ValueError('请先将 PTR 启用场景配置为单体和一个多目标（五或八目标）')
                if bounded:
                    # 手选项、旧版本及其他场景的绑定只保留，不加入本次基准任务。
                    result = dict(created=0, skipped=0, errors=[])
                    for pk, selected in zip(configs, report['specs'].values()):
                        for talent_id in selected['talents']:
                            combination = (selected['profiles'][0], talent_id, selected['apls'][0])
                            batch = enqueue_configs([pk], opts['user_id'], combination=combination)
                            for field in result:
                                result[field] += batch[field]
                else:
                    result = enqueue_configs(configs, opts['user_id'])
                if result['errors'] or result['created'] + result['skipped'] != 4 * len(specs):
                    raise ValueError(f'投递不完整，整批回滚 {result}')
                report['queue'] = result
            self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
        except (ValueError, TypeError, KeyError) as exc:
            raise CommandError(str(exc)) from exc
