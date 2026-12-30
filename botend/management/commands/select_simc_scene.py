"""按专精、英雄树和独立场景推进一次择优。"""
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, MultipleObjectsReturned
from django.core.management.base import BaseCommand, CommandError

from botend.services.simc_scene_selection import advance, Config, SimcSceneBatch, sim
from botend.services.simc_ptr_plans import eligible_default
from botend.constants.hero_talents import normalize_hero_subtree_names_zh
from botend.models import SimcReferencePublication, SimcProfile, SimcApl


def coordinates(branch, specs):
    """每个公开专精选一套固定装备，每树取一份已有绑定，不做资源笛卡尔积。"""
    configs = Config.objects.filter(settings__is_enabled=True).order_by('use_ptr', 'spec_key')
    if branch != 'both':
        configs = configs.filter(use_ptr=branch == 'ptr')
    if specs:
        configs = configs.filter(spec_key__in=specs)
    for config in configs:
        pub = SimcReferencePublication.objects.filter(spec_key=config.spec_key, use_ptr=config.use_ptr,
                                                      is_published=True).first()
        if not pub:
            continue
        profiles = list(pub.profiles.filter(is_active=True, use_ptr=config.use_ptr, user_id=None,
                                            player_config_mode='manual_equipment').order_by('pk'))
        preferred = SimcProfile.SOURCE_PTR_PREPARED if config.use_ptr else SimcProfile.SOURCE_SIMC_UPSTREAM
        profiles.sort(key=lambda p: p.source != preferred)
        apls = {a.pk: a for a in pub.apls.filter(is_active=True, is_selectable=True, is_system=True,
                                                owner_user_id=None) if (a.source in SimcApl.PTR_SOURCES) == config.use_ptr}
        if not profiles or not apls:
            continue
        talents = list(pub.talents.filter(is_active=True, is_selectable=True, is_system=True,
                                          owner_user_id=None).order_by('pk'))
        talents.sort(key=lambda t: (not (t.system_key or '').startswith(('ptr_prepared:', 'simc_upstream:')),
                                    t.default_apl_id not in apls))
        scenes = sim.active_scenarios(config)
        targets = {s.simulation_params.get('desired_targets') for s in scenes}
        allowed = (1, 8) if config.use_ptr and len(scenes) == 2 and targets == {1, 8} else (1, 5)
        seen = set()
        for talent in talents:
            if config.use_ptr and not eligible_default(talent.system_key, profiles[0].sync_version):
                continue
            heroes = normalize_hero_subtree_names_zh(talent.hero_talent_names)
            if len(heroes) != 1 or heroes[0] in seen or (talent.system_key or '').startswith(talent.SCENE_PREFIXES):
                continue
            apl_id = talent.default_apl_id or (next(iter(apls)) if len(apls) == 1 else None)
            if apl_id not in apls:
                continue
            apl = apls[apl_id]
            if apl.source == SimcApl.SOURCE_PTR_PREPARED and not apl.ptr_prepared_allows_talent(talent.talent):
                continue
            seen.add(heroes[0])
            for scene in scenes:
                if scene.simulation_params.get('desired_targets') in allowed:
                    yield [config.pk, scene.pk, profiles[0].pk, apl_id, talent.pk]



class Command(BaseCommand):
    help = '预演、分阶段补缺、发布或撤回模拟场景推荐'

    def add_arguments(self, parser):
        for key in ('config', 'scene', 'profile', 'apl', 'baseline'):
            parser.add_argument('--' + key, type=int)
        parser.add_argument('--all', action='store_true')
        parser.add_argument('--branch', choices=['both', 'live', 'ptr'], default='both')
        parser.add_argument('--spec', action='append', default=[])
        parser.add_argument('--action', choices=['preview', 'run', 'publish', 'rollback'], default='preview')
        parser.add_argument('--user', type=int)
        parser.add_argument('--agent', type=int)
        parser.add_argument('--batch', default='default')
        parser.add_argument('--retry', action='store_true')
        parser.add_argument('--evidence', type=Path)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--binary', type=Path)
        mode.add_argument('--agent-validation', action='store_true', help='用指定节点的严格初筛验证新增候选')
        mode.add_argument('--export-validation', type=Path, help='预演时导出目标机校验请求')
        mode.add_argument('--validation-results', type=Path, help='执行时读取受信目标机的原始回执')

    def handle(self, **opts):
        if opts['action'] != 'preview':
            raise CommandError('旧批次写入已关闭，请使用方案管理')
        if opts['agent_validation'] and not opts['agent']:
            raise CommandError('节点校验须明确指定 --agent')
        if opts['export_validation'] and opts['action'] != 'preview':
            raise CommandError('只允许预演时导出预检输入')
        if opts['validation_results'] and opts['action'] != 'run':
            raise CommandError('只允许执行时导入预检回执')
        if opts['action'] == 'run' and not get_user_model().objects.filter(
                pk=opts['user'], is_active=True, is_superuser=True).exists():
            raise CommandError('执行需指定有效管理员 --user')
        evidence = json.loads(opts['evidence'].read_text(encoding='utf-8-sig')) if opts['evidence'] else None
        single = [opts[k] for k in ('config', 'scene', 'profile', 'apl', 'baseline')]
        batch = opts['batch']
        if not batch or len(batch) > 80:
            raise CommandError('批次名须为 1 至 80 个字符')
        if opts['all']:
            if any(single) or batch == 'default':
                raise CommandError('批量操作须指定 --batch，并省略单个坐标')
            scope = [opts['branch'], sorted(set(opts['spec']))]
            key = sim.tasks._compute_content_hash(['manifest', batch])
            manifest = SimcSceneBatch.objects.filter(key=key).first()
            if manifest and manifest.plan['scope'] != scope:
                raise CommandError('该批次范围不同，请使用原始分支与专精范围')
            if not manifest and opts['action'] in ('publish', 'rollback'):
                raise CommandError('没有该批次的执行清单')
            rows = manifest.plan['rows'] if manifest else list(coordinates(*scope))
            if not rows:
                raise CommandError('没有可用的公开坐标')
            if not manifest and opts['action'] == 'run':
                SimcSceneBatch.objects.create(key=key, name=batch, coordinate=[], plan=dict(scope=scope, rows=rows))
        elif all(single):
            rows = [single]
        else:
            raise CommandError('请指定完整坐标或使用 --all --batch')
        failures = 0
        for row in rows:
            try:
                proof = evidence
                if evidence and opts['all']:
                    config = Config.objects.get(pk=row[0])
                    proof = evidence.get('ptr' if config.use_ptr else 'live', {}).get(config.spec_key)
                result = advance(*row, action=opts['action'], user_id=opts['user'], retry=opts['retry'],
                                 evidence=proof, binary=opts['binary'], batch=batch, agent_id=opts['agent'],
                                 export_dir=opts['export_validation'], receipts=opts['validation_results'],
                                 agent_validation=opts['agent_validation'])
            except (RuntimeError, ValueError, ObjectDoesNotExist, MultipleObjectsReturned, OSError, KeyError) as exc:
                failures += 1
                result = dict(coordinate=row, error=f'未推进场景：{exc}')
            self.stdout.write(json.dumps(result, ensure_ascii=False))
        if failures:
            raise CommandError(f'{len(rows)} 个坐标中 {failures} 个未推进，请按输出核查')
