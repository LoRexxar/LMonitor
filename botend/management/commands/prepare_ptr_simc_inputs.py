"""预览、验证或导入 12.2 PTR 模拟输入，不创建模拟任务。"""

from hashlib import file_digest
import json
from pathlib import Path
import re
from types import SimpleNamespace

from django.core.management.base import BaseCommand, CommandError

from botend.models import SimcBackendBinary, SimcSkillDamageSnapshot
from botend.services.simc_heavy_job_lock import SimcHeavyJobLockBusy, acquire_simc_heavy_job_lock
from botend.services.simc_ptr_inputs import (
    ALL_SPECS, prepare_ptr_apl_refresh, prepare_ptr_inputs, publish_ptr_apl_refresh, publish_ptr_inputs,
    read_frozen_observations, read_native_replay_bundle, read_raid_observations, replay_native_apls,
)
from botend.services.simc_ptr_native import NativePtrInspector
from botend.services.simc_skill_damage import _probe_ptr_game_build


class Command(BaseCommand):
    help = '按成功的 12.2 PTR 归一化快照准备模拟输入，默认只读预览'

    def add_arguments(self, parser):
        parser.add_argument('--snapshot-id', type=int, required=True, help='已验明身份的 PTR 技能归一化快照 ID')
        parser.add_argument('--raid-observations', type=Path, help='同构建脱敏 PTR 单体团本 JSON，可省略')
        parser.add_argument('--frozen-inputs', type=Path, help='只读留档中的 replay-inputs.json，须匹配目标快照')
        parser.add_argument('--replay-coverage', type=Path, help='隔离环境回放已校验的覆盖留档，仅原生初始化')
        parser.add_argument('--talent-observation-build', help='解码观察的 PTR 天赋构建，默认留档、执行构建或大秘境同赛季目录')
        parser.add_argument('--dbc-dir', type=Path, help='执行构建 TraitNodeXTraitNodeEntry.csv 所在已核验目录，用于推导缺树')
        parser.add_argument('--include-mplus', action='store_true', help='读取既有 12.2 PTR 大秘境观察作补充，不发起采集')
        parser.add_argument('--simc-source', type=Path, help='读取与快照同修订的 SimC Git MID3 玩家及变体')
        parser.add_argument('--spec', action='append', choices=ALL_SPECS, help='可重复指定专精，默认全部专精')
        parser.add_argument('--output', type=Path, help='报告的新 JSON 文件，包含实际输入与各项校验结果')
        parser.add_argument('--validate', action='store_true', help='做单线程、一迭代的 PTR 输入原生校验')
        parser.add_argument('--backend', default='production', help='已登记的同修订 SimC 后端')
        parser.add_argument('--simc-binary', type=Path, help='同修订二进制的隔离副本，需提供其 SHA-256')
        parser.add_argument('--binary-sha256', help='经来源核对的隔离二进制文件 SHA-256')
        parser.add_argument('--apply', action='store_true', help='明确授权写入独立系统资源，必须先启用原生校验')
        parser.add_argument('--uniform-ilevel', type=int, help='统一战斗装备装等，保留外观槽及其他物品选项')
        parser.add_argument('--refresh-apls-only', action='store_true',
                            help='复用已发布装备和天赋，换版或统一装等时重新核验，刷新归一化 APL')

    def _binary(self, options, snapshot):
        binary = options['simc_binary']
        if not binary or options['apply']:
            backend = SimcBackendBinary.objects.filter(identifier=options['backend'], is_active=True).first()
            if not backend or backend.current_version != snapshot.simc_revision or backend.is_updating:
                raise ValueError('已登记 SimC 后端与快照修订不一致或正在更新')
            binary = binary or Path(backend.simc_path)
        if options['simc_binary'] and not re.fullmatch(r'[0-9a-f]{64}', options['binary_sha256'] or ''):
            raise ValueError('隔离二进制必须提供经核对的 SHA-256')
        with binary.open('rb') as handle:
            digest = file_digest(handle, 'sha256').hexdigest()
        if options['binary_sha256'] and digest != options['binary_sha256']:
            raise ValueError('隔离二进制 SHA-256 不符')
        path = str(binary.resolve(strict=True))
        if _probe_ptr_game_build(path) != snapshot.game_build:
            raise ValueError('SimC PTR DBC 构建与快照不符')
        return path, digest

    def handle(self, *args, **options):
        level = options['uniform_ilevel']
        if level is not None and (level <= 0 or options['replay_coverage']):
            raise CommandError('统一装等必须为正整数，仅适用于准备及刷新模式')
        if options['replay_coverage']:
            return self._replay(options)
        if options['apply'] and not options['validate']:
            raise CommandError('--apply 需要 --validate')
        snapshot = SimcSkillDamageSnapshot.objects.filter(
            pk=options['snapshot_id'], data_branch='ptr', status=SimcSkillDamageSnapshot.STATUS_SUCCEEDED,
        ).defer('payload').first()
        if (not snapshot or not re.fullmatch(r'12\.2\.\d+\.\d+', snapshot.game_build)
                or not re.fullmatch(r'[0-9a-f]{40}', snapshot.simc_revision)):
            raise CommandError('需要身份完整且成功的 12.2 PTR 快照')
        report_path = options['output']
        if report_path and report_path.exists():
            raise CommandError('报告路径已存在，请指定新文件')
        try:
            specs = tuple(sorted(set(options['spec'] or ())))
            if options['refresh_apls_only']:
                if any(options[name] for name in ('frozen_inputs', 'raid_observations', 'include_mplus',
                                                  'simc_source', 'talent_observation_build')):
                    raise ValueError('--refresh-apls-only 复用既有已发布装备与天赋，不能同时指定外部观察来源')
                if options['validate']:
                    with acquire_simc_heavy_job_lock():
                        path, digest = self._binary(options, snapshot)
                        inspector = NativePtrInspector(path, snapshot, dbc_dir=options['dbc_dir'])
                        report = prepare_ptr_apl_refresh(snapshot, uniform_ilevel=level, specs=specs, inspector=inspector,
                                                         validate=inspector.validate_apl)
                        report['native_validation'] = {'backend': options['backend'], 'binary_sha256': digest,
                                                       'iterations': 1, 'threads': 1, 'apl_targets': [1, 5],
                                                       'trait_node_entries_sha256': inspector.node_entries_sha256}
                        if options['apply']:
                            publish_ptr_apl_refresh(report)
                else:
                    report = prepare_ptr_apl_refresh(snapshot, uniform_ilevel=level, specs=specs)
                frozen_sha, observation_build = None, None
            else:
                raid = None
                if options['raid_observations']:
                    with options['raid_observations'].open(encoding='utf-8-sig') as handle:
                        raid = read_raid_observations(json.load(handle), snapshot.game_build)
                frozen, frozen_sha = None, None
                observation_build = options['talent_observation_build']
                if observation_build is not None and not re.fullmatch(r'12\.2\.\d+\.\d+', observation_build):
                    raise ValueError('天赋观察构建须为完整的 12.2 PTR 版本号')
                if options['frozen_inputs']:
                    with options['frozen_inputs'].open('rb') as handle:
                        frozen_sha = file_digest(handle, 'sha256').hexdigest()
                        handle.seek(0)
                        document = json.load(handle)
                    frozen = read_frozen_observations(document, snapshot)
                    if observation_build and observation_build != document['talent_projection']:
                        raise ValueError('指定的天赋观察构建与留档不符')
                    observation_build = document['talent_projection']
                prepare_options = {'uniform_ilevel': level, 'raid': raid, 'specs': specs, 'native_source': options['simc_source'],
                                   'include_mplus': options['include_mplus'], 'frozen': frozen,
                                   'observation_build': observation_build}
                if options['validate']:
                    with acquire_simc_heavy_job_lock():
                        path, digest = self._binary(options, snapshot)
                        inspector = NativePtrInspector(path, snapshot, dbc_dir=options['dbc_dir'])
                        report = prepare_ptr_inputs(snapshot, **prepare_options, inspector=inspector,
                                                    validate=inspector.validate_apl)
                        report['native_validation'] = {'backend': options['backend'], 'binary_sha256': digest,
                                                       'iterations': 1, 'threads': 1, 'apl_targets': [1, 5],
                                                       'trait_node_entries_sha256': inspector.node_entries_sha256}
                        if options['apply']:
                            publish_ptr_inputs(report)
                else:
                    report = prepare_ptr_inputs(snapshot, **prepare_options)
            if frozen_sha:
                report.update(observation_sha256=frozen_sha, observation_talent_build=observation_build)
            if report_path:
                with report_path.open('x', encoding='utf-8') as handle:
                    json.dump(report, handle, ensure_ascii=False, indent=2)
                    handle.write('\n')
        except (OSError, ValueError, KeyError, TypeError, SimcHeavyJobLockBusy) as error:
            raise CommandError(str(error)) from error

        self.stdout.write(f'{snapshot.game_build} · {snapshot.simc_revision} · 快照 {snapshot.pk}')
        statuses = {'passed': '校验通过', 'pending': '待原生校验', 'missing': '资料缺失', 'failed': '未通过',
                    'reference': '仅资料，不可用于模拟'}
        sources = {'raid_single_target': '团本单体观察', 'simc_ptr_mid3': 'PTR MID3 原生', 'mplus_support': 'PTR 大秘境补充',
                   'inferred_hero_swap': '同专精已验代表推导', 'existing': '沿用既有资源'}
        for entry in report['specializations']:
            profile, apl = entry['profile'], entry['apl']
            talents = '，'.join(f'{talent["hero_name"]} {statuses[talent["validation"]]} '
                               f'{talent.get("reason") or sources.get(talent.get("source"), "")} '
                               f'样本 {talent.get("samples", 0)}'.strip()
                               for talent in entry['hero_talents']) or entry['hero_catalog_reason']
            comparison = profile.get('comparison', {})
            gear_evidence = ''
            if profile.get('comparable_samples') is not None:
                confidence = '，低置信' if profile['low_sample'] else ''
                gear_evidence = (f'（整套 {profile["samples"]}/{profile["comparable_samples"]}，'
                                 f'槽位共识 {comparison["slot_consensus"]}{confidence}）')
            apl_scope = '、'.join(check['hero_name'] for check in apl.get('hero_checks', ()) if check.get('talent_hash'))
            if apl_scope:
                apl_scope = f'（已验 {apl_scope} 的 1/5 目标）'
            self.stdout.write(f'{entry["spec"]}｜{entry["label"]}｜团本 {entry["raid_samples"]} 条，'
                              f'大秘境选样 {entry["mplus_selected_samples"]}，有效事实 {entry["mplus_samples"]}，'
                              f'完整装备 {entry["mplus_gear_samples"]}，留档 {entry["frozen_mplus_loadouts"]} 套｜'
                              f'装备 {sources.get(profile.get("source"), "")} {statuses[profile["validation"]]}{gear_evidence} '
                              f'{profile.get("reason") or profile.get("decision", "")}｜天赋 {talents}｜'
                              f'APL {statuses[apl["validation"]]}{apl_scope} {apl.get("reason", "")}')

    def _replay(self, options):
        if options['apply'] or not options['validate'] or not options['simc_binary'] or not options['output']:
            raise CommandError('留档回放需要 --validate、隔离二进制和 --output，且禁止 --apply')
        if any(options[name] for name in ('frozen_inputs', 'raid_observations', 'include_mplus', 'simc_source',
                                          'talent_observation_build')):
            raise CommandError('留档回放使用包内快照和观察来源')
        if options['output'].exists():
            raise CommandError('报告路径已存在，请指定新文件')
        try:
            snapshot, apl, samples, baseline = read_native_replay_bundle(options['replay_coverage'], options['snapshot_id'])
            if baseline['environment']['binary_sha256'] != options['binary_sha256']:
                raise ValueError('回放二进制与冻结原生证据不符')
            with acquire_simc_heavy_job_lock():
                identity = SimpleNamespace(**snapshot)
                path, digest = self._binary(options, identity)
                inspector = NativePtrInspector(path, identity, dbc_dir=options['dbc_dir'])
                results = replay_native_apls(set(options['spec'] or ()), apl, samples, baseline, inspector)
            with options['output'].open('x', encoding='utf-8') as handle:
                json.dump({'snapshot': snapshot, 'binary_sha256': digest, 'results': results}, handle, ensure_ascii=False, indent=2)
                handle.write('\n')
        except (OSError, ValueError, KeyError, TypeError, SimcHeavyJobLockBusy) as error:
            raise CommandError(str(error)) from error
        passed = sum(row['status'] == 'init_pass' for row in results)
        self.stdout.write(f'{passed}/{len(results)} 项通过原生初始化，详见 {options["output"]}')
