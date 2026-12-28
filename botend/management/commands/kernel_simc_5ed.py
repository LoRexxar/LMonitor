"""仅升级已审核的模拟内核，不导入正式服资料，不生成数据快照。"""
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction

from botend.models import SimcBackendBinary, SimulationRun, SimcSceneBatch
from botend.services.simc_5ed import CHAIN, REV, KEY, public_bindings, in_flight
from botend.services.simc_heavy_job_lock import acquire_simc_heavy_job_lock, SimcHeavyJobLockBusy
from botend.services.simc_ptr_native import NativePtrInspector
from botend.services.simc_release_71601 import REV as PREVIOUS, BUILD
from .update_simc_binary import Command as Loader

SOURCE = '2448dce8e6077c17d440ca7dc9840eac943fe8db41993576d7d715daae48206e'


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def check(ok, message):
    if not ok:
        raise CommandError(message)


def inspector(path):
    return NativePtrInspector(str(path), SimpleNamespace(game_build=BUILD, simc_revision=REV))


class Command(Loader):
    help = '受锁构建、核验或切换指定版本的 SimC，不同步模板和资料'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['adopt', 'build', 'check', 'promote', 'rollback'])
        parser.add_argument('--source')
        parser.add_argument('--binary')
        parser.add_argument('--ticket', default='')
        parser.add_argument('--confirm', default='')

    def _set_status(self, **kwargs):
        # 离线构建进度不能覆盖在用后端的状态。
        self.stdout.write(kwargs.get('status', ''))

    def handle(self, *args, **opts):
        try:
            with acquire_simc_heavy_job_lock():
                self.external = opts['source'], opts['binary']
                self.process(opts['action'], opts['ticket'], opts['confirm'])
        except (SimcHeavyJobLockBusy, ValueError, OSError, subprocess.SubprocessError) as exc:
            raise CommandError(str(exc)) from exc

    def probe(self, path, revision):
        result, text = self._probe_binary(str(path))
        check(result.returncode == 0 and 'SimulationCraft' in text, '二进制探测失败')
        NativePtrInspector(str(path), SimpleNamespace(game_build=BUILD, simc_revision=revision))
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / 'live.json'
            subprocess.run([str(path), 'ptr=0', f'skill_damage_raw_scope_export={scope}'],
                           cwd=tmp, capture_output=True, check=True, timeout=120)
            live = json.loads(scope.read_bytes())
        check(live['ptr'] is False and live['game_build'] == '12.1.7.71586'
              and len(live['binary_revision']) >= 7 and revision.startswith(live['binary_revision']),
              '正式服构建或修订异常')
        for flag, build in enumerate((live['game_build'], BUILD)):
            with tempfile.TemporaryDirectory() as tmp:
                catalog = Path(tmp) / 'scope.json'
                subprocess.run([str(path), f'ptr={flag}', f'skill_damage_scope_export={catalog}',
                                f'skill_damage_revision={revision}', f'skill_damage_game_build={build}'],
                               cwd=tmp, capture_output=True, check=True, timeout=120)
                data = json.loads(catalog.read_bytes())
                check(data['simc_revision'] == revision and data['game_build'] == build, '伤害范围契约不符')
        return live['game_build']

    def adopted(self, source, binary, expected):
        source, binary = Path(source).resolve(), Path(binary).resolve()
        check(digest(binary) == expected,
              '只接收独立构建及已核实的二进制摘要')
        def git(*args):
            return subprocess.check_output(['git', '-C', source, *args], timeout=120).decode().strip()
        check(git('rev-parse', 'HEAD') == REV, '候选源码不是指定修订')
        ledger = json.loads((Path(git('rev-parse', '--absolute-git-dir')) /
                             'lmonitor-applied-patches.json').read_bytes())
        h = hashlib.sha256()
        root = Path((getattr(settings, 'SIMC_CONFIG', {}) or {}).get('simc_patch_dir')
                    or Path(settings.BASE_DIR) / 'simc_patches')
        replacements = self._patch_compatibility(root, REV)
        patches = {p.name: p.read_bytes() for p in root.glob('*.patch')}
        patches.update(replacements)
        check(ledger['patches'] == [dict(name=k, sha256=hashlib.sha256(v).hexdigest())
                                    for k, v in sorted(patches.items())], '候选补丁顺序或摘要变化')
        touched = set(git('diff', '--name-only', 'HEAD').splitlines())
        touched.update(git('ls-files', '--others', '--exclude-standard').splitlines())
        check(touched <= set(ledger['files']), '隔离源码有额外改动')
        for name, value in sorted(ledger['files'].items()):
            path = (source / name).resolve()
            check(source in path.parents and digest(path) == value, f'补丁后像变化 {name}')
            h.update(f'{name} {value}\n'.encode())
        check(h.hexdigest() == SOURCE, '源码与审核后像不符')
        return binary

    def process(self, action, ticket, confirm):
        self.simc_source_dir, self.simc_build_dir, self.simc_binary_path = self._resolve_paths()
        active = Path(self.simc_binary_path)
        root = Path(settings.BASE_DIR) / '.cache' / 'kernel-5ed15ac'
        row = SimcBackendBinary.objects.get(pk=1, identifier='production')
        check(active.is_absolute() and not active.is_symlink() and active.samefile(row.simc_path),
              '在用二进制路径不符')
        if action == 'adopt':
            check(all(self.external) and confirm, '需要 --source --binary --confirm 二进制摘要')
            check(Path(self.external[0]).resolve() != Path(self.simc_source_dir).resolve(), '必须使用隔离源码')
            self.simc_source_dir = str(Path(self.external[0]).resolve())
        if action in ('build', 'adopt'):
            check(row.current_version == PREVIOUS and self._patchset_digest(REV) == CHAIN, '原修订或补丁栈不符')
            old_build = self.probe(active, PREVIOUS)
            root.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(dir=root))
            self.stdout.write(f'构建目录 {folder}')
            source, target = folder / 'source', folder / 'build'
            if action == 'adopt':
                import shutil
                binary = self.adopted(*self.external, confirm)
                target.mkdir()
                shutil.copy2(binary, target / 'simc')
                check(digest(target / 'simc') == confirm, '候选复制时变化')
            else:
                # 只读取明确修订，不以生产源码当前检出的分支或提交为准。
                subprocess.run(['git', 'worktree', 'add', '--detach', str(source), REV],
                               cwd=self.simc_source_dir, timeout=240, check=True)
                self.simc_source_dir = str(source)
                check(self._get_git_hash() == REV, '源码修订不符')
                check(self._apply_local_patches(), '未应用完整补丁栈')
                self._compile_binary(str(source), str(target))
            live_build = self.probe(target / 'simc', REV)
            proof = public_bindings(inspector(target / 'simc'))
            check(self._patchset_digest(REV) == CHAIN, '构建期间补丁变化')
            record = dict(revision=REV, chain=CHAIN, previous=PREVIOUS, path=str(active),
                          old=digest(active), new=digest(target / 'simc'), build=row.game_build,
                          source=str(self.simc_source_dir), old_live=old_build, live=live_build, bindings=proof)
            (folder / 'record.json').write_text(json.dumps(record), encoding='utf-8')
            ticket = folder.name
        check(ticket and Path(ticket).name == ticket and (root / ticket).resolve().parent == root.resolve(),
              '请指定构建目录末段')
        folder = root / ticket
        receipt = folder / 'record.json'
        token = digest(receipt)
        record = json.loads(receipt.read_bytes())
        self.stdout.write(json.dumps(dict(ticket=ticket, confirm=token, count=len(record['bindings']), new=record['new'], live=record['live'])))
        if action in ('build', 'adopt'):
            return
        check(confirm == token and record['revision'] == REV and record['chain'] == CHAIN
              and record['previous'] == PREVIOUS and record['path'] == str(active), '请确认本次构建凭据')
        back = action == 'rollback'
        old, new = (REV, PREVIOUS) if back else (PREVIOUS, REV)
        before, after = (record['new'], record['old']) if back else (record['old'], record['new'])
        candidate = folder / 'previous' if back else folder / 'build' / 'simc'
        if not back:
            self.simc_source_dir = record['source']
            check(self._patchset_digest(REV) == CHAIN, '补丁栈已变化')
        check(digest(candidate) == after, '候选摘要变化')
        self.probe(candidate, new)
        if action == 'check':
            return
        backup = None
        try:
            with transaction.atomic():
                row = SimcBackendBinary.objects.select_for_update().get(pk=row.pk)
                check(row.current_version == old and row.game_build == (record['live'] if back else record['build']) and row.is_active
                      and not in_flight(row) and not row.is_updating and not row.local_worker_enabled and active.samefile(row.simc_path)
                      and digest(active) == before and not SimulationRun.objects.filter(
                          task__backend=row, status='running').exists(), '后端漂移或有在途任务')
                if not back:
                    saved = folder / 'previous'
                    if not saved.exists():
                        import shutil
                        shutil.copy2(active, saved)
                    check(digest(saved) == before, '回退副本不一致')
                backup = self._promote_candidate_binary(str(candidate))
                check(digest(active) == after, '切换后摘要不符')
                self.probe(active, new)
                if back:
                    check(SimcSceneBatch.objects.filter(key=KEY, coordinate__active=True,
                          coordinate__ticket=ticket).update(coordinate={'active': False}) == 1, '凭据已变化')
                else:
                    check(public_bindings() == record['bindings'], '预检后原公开资源变化')
                    SimcSceneBatch.objects.update_or_create(key=KEY, defaults=dict(
                        name='PTR 原资料兼容检查', coordinate=dict(active=True, ticket=ticket),
                        plan=dict(chain=CHAIN, sha256=after, bindings=record['bindings'])))
                row.game_build = record['build'] if back else record['live']
                row.current_version = new
                row.save(update_fields=['current_version', 'game_build'])
        except BaseException:
            if backup:
                self._restore_promoted_binary(backup)
            raise
        self.stdout.write(f'后端当前修订 {new}，保留原副本 {backup}')
