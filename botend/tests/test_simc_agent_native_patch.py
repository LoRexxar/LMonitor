"""Managed Agent patch delivery: real Git apply and tiny shell/CMake builds."""
import hashlib
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import time
from unittest.mock import patch

from django.test import SimpleTestCase

import simc_agent_consumer as agent


class MidnightPatchManifestTests(SimpleTestCase):
    revision = '3071974863886fe9e79f88f6c6b2dad9f69034e3'
    patches = Path(__file__).resolve().parents[2] / 'simc_patches'

    def test_71601_preserves_default_chain_and_appends_class_fixes_once(self):
        from simc_patches.variants.enhancement125 import variant

        suffix = (self.patches / 'variants' / 'midnight71601' / 'combined.patch').read_bytes().replace(b'\r\n', b'\n')
        self.assertEqual(hashlib.sha256(suffix).hexdigest(),
                         'cec7eb80d0b6f00eed819927c133b37a33dc66d1fe4a602c1b151cf338cd1c8f')
        contents, = agent._native_patch_candidates(variant.REV)
        self.assertTrue(contents.endswith(suffix))
        self.assertEqual(hashlib.sha256(contents[:-len(suffix)]).hexdigest(),
                         '0b09611b552da70d5a21a54cb8c5cd866874e3d2e12c9ecb9efa4fd4a2b24d00')
        self.assertEqual(hashlib.sha256(contents).hexdigest(), variant.DEFAULT_PATCH)
        for revision in (None, self.revision, 'a' * 40):
            self.assertNotIn(suffix, agent._read_simc_native_patch(revision))

    def test_complete_manifest_and_exact_agent_binding(self):
        folder = self.patches / 'compatibility' / self.revision
        raw = (folder / 'manifest.json').read_bytes()
        self.assertNotIn(b'\r', raw)
        manifest = json.loads(raw)
        self.assertEqual(manifest['schema_version'], 1)
        self.assertEqual(manifest['revision'], self.revision)
        self.assertEqual(manifest['game_build'], '12.1.7.71586')
        self.assertEqual([r['original_name'][:4] for r in manifest['patches']],
                         ['0031', '0032', '0063', '0065', '0067', '0068'])
        self.assertEqual([r['name'][:4] for r in manifest['append_patches']],
                         [f'{i:04d}' for i in range(71, 84)])

        def check(path, expected):
            content = path.read_bytes()
            # 旧原件在 Windows 上可能被 autocrlf 转换，新兼容包必须直接满足 LF。
            if os.name == 'nt' and path.parent == self.patches:
                content = content.replace(b'\r\n', b'\n')
            self.assertNotIn(b'\r', content)
            self.assertEqual(hashlib.sha256(content).hexdigest(), expected, path.name)

        for row in manifest['patches']:
            check(self.patches / row['original_name'], row['original_sha256'])
            check(folder / row['replacement'], row['replacement_sha256'])
        for row in manifest['append_patches']:
            self.assertEqual(row['name'], row['path'])
            check(folder / row['path'], row['sha256'])
        selected = folder / '0063-3071974-compatible.patch'
        self.assertEqual(self.patches.parent / agent.SIMC_NATIVE_PATCH_COMPAT_FALLBACK, selected)
        self.assertEqual(agent._native_patch_binding(self.revision),
                         (selected.read_bytes(), True))

    def test_phoenixblade_anchor_survives_new_weapons(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root)
            path = source / 'engine/player/unique_gear_midnight.cpp'
            path.parent.mkdir(parents=True)
            for revision, extra in [(self.revision, ''), ('a' * 40, 'void echoes_of_midnight() {}'),
                                    ('b' * 40, 'void echoes_of_midnight() {}\nvoid future_weapon() {}')]:
                with self.subTest(extra=extra):
                    fixture = """namespace weapons {
void lights_justice( special_effect_t& effect )
{
  damage_cb->activate_with_buff( buff );

  effect.custom_buff = buff;

  new dbc_proc_callback_t( effect.player, effect );
}

// Midnight's Edge
// 1318080 Passive Driver
void midnights_edge( special_effect_t& effect ) {}
""" + extra + """
}  // namespace weapons
void register_special_effects()
{
  register_special_effect( 1291718, bite_of_zuljan::venomfang );
  set_min_version( "12.1.5" );
  register_special_effect( 1309762, weapons::lights_justice );
  set_min_version( "12.2.0" );
  register_special_effect( 1318080, DISABLED_EFFECT ); // Midnight's Edge Passive
  register_special_effect( 1318086, weapons::midnights_edge, true );  // Midnight's Edge Active
}
"""
                    path.write_bytes(fixture.encode())
                    agent._apply_simc_native_patch(source, revision=revision)
                    result = path.read_text(encoding='utf8')
                    self.assertLess(result.index('void luminescent_phoenixblade'), result.index('void midnights_edge'))
                    self.assertEqual(result.count('weapons::luminescent_phoenixblade'), 1)
                    self.assertIn(extra, result)


class SimcAgentNativePatchTests(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = self.root / 'application'
        self.patch_path = self.app / 'simc_patches/0063-luminescent-phoenixblade.patch'
        self.patch_path.parent.mkdir(parents=True)
        module = patch.object(agent, '__file__', str(self.app / 'simc_agent_consumer.py'))
        module.start()
        self.addCleanup(module.stop)
        self.source = self.root / 'upstream'
        self.source.mkdir()
        self.git('init', '-b', 'midnight')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Agent fixture')
        self.git('remote', 'add', 'origin', 'https://github.com/simulationcraft/simc.git')
        self.original = (
            '#!/bin/sh\n'
            "printf '%s\\n' 'SimulationCraft 1210-01 for World of Warcraft 12.1.0.69933 Live'\n"
            '# native: upstream\n'
        )
        (self.source / 'simc.in').write_bytes(self.original.encode())
        (self.source / 'CMakeLists.txt').write_text(
            'cmake_minimum_required(VERSION 3.19)\n'
            'project(agent_fixture NONE)\n'
            'configure_file(simc.in ${CMAKE_BINARY_DIR}/simc COPYONLY)\n'
            'file(CHMOD ${CMAKE_BINARY_DIR}/simc PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE)\n'
            'add_custom_target(simc)\n'
        )
        self.git('add', '.')
        self.git('commit', '-m', 'fixture')
        self.revision = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('update-ref', 'refs/remotes/origin/midnight', self.revision)
        (self.source / 'simc.in').write_bytes(self.original.replace('native: upstream', 'native: phoenix-one').encode())
        self.patch_path.write_bytes(self.git('diff', '--', 'simc.in').stdout.encode())
        (self.source / 'simc.in').write_bytes(self.original.encode())
        # Unselected application patches must never be read or applied.
        (self.patch_path.parent / '0001-exporter.patch').write_text('not a patch\n')
        self.binary = self.root / 'active-simc'
        self.binary.write_text(self.original)
        self.binary.chmod(0o755)
        self.marker = Path(str(self.binary) + '.lmonitor-build.json')
        self.marker.write_text(json.dumps({'revision': self.revision, 'html_locale_patch_version': 1}))
        self.consumer = agent.SimcAgentConsumer(agent.AgentConfig.from_dict({
            'simc_path': str(self.binary), 'simc_source_path': str(self.source),
            'token_path': str(self.root / 'token'), 'auto_update_simc': False,
        }))
        command = self.consumer._command
        self.commands = []

        if os.name == 'nt':
            # Windows 不能直接执行这个无编译语言的 Shell 夹具。通过 Git 自带的 sh 运行真实探针。
            shell = Path(shutil.which('git')).resolve().parents[1] / 'bin' / 'sh.exe'
            run = subprocess.run

            def run_fixture(argv, **kwargs):
                if Path(argv[0]).name in ('active-simc', 'simc.exe'):
                    argv = [str(shell), *argv]
                return run(argv, **kwargs)

            self.enterContext(patch.object(subprocess, 'run', side_effect=run_fixture))

        def local_command(argv, **kwargs):
            self.commands.append(argv)
            if argv[:3] == ['git', '-C', str(self.source)] and argv[3:4] == ['fetch']:
                return subprocess.CompletedProcess(argv, 0, '', '')
            if os.name == 'nt' and argv[0] == 'cmake':
                # 对应夹具唯一的 configure_file(... COPYONLY)，保留实际补丁、探针和安装流程。
                if argv[1] == '--build':
                    build = Path(argv[2])
                    shutil.copyfile(build / 'source' / 'simc.in', build / agent._simc_binary_name())
                return subprocess.CompletedProcess(argv, 0, '', '')
            return command(argv, **kwargs)

        boundary = patch.object(self.consumer, '_command', side_effect=local_command)
        self.command_mock = boundary.start()
        self.addCleanup(boundary.stop)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.source), *args],
                              check=True, capture_output=True, text=True)

    def assert_upstream_unchanged(self):
        self.assertEqual((self.source / 'simc.in').read_text(), self.original)
        self.assertEqual(self.git('status', '--porcelain').stdout, '')
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.revision)

    def compatibility(self):
        directory = self.patch_path.parent / 'compatibility' / self.revision
        directory.mkdir(parents=True)
        original = self.patch_path.read_bytes()
        adapted = original.replace(b'phoenix-one', b'phoenix-compatible')
        replacement = directory / '0063-compatible.patch'
        replacement.write_bytes(adapted.replace(b'\n', b'\r\n'))
        entry = dict(original_name=self.patch_path.name, replacement=replacement.name,
                     original_sha256=hashlib.sha256(original).hexdigest(),
                     replacement_sha256=hashlib.sha256(adapted).hexdigest())
        manifest = directory / 'manifest.json'
        manifest.write_text(json.dumps(dict(schema_version=1, revision=self.revision, patches=[entry])))
        return manifest, replacement, adapted

    def advance_origin(self):
        for value in ('first', 'second'):
            (self.source / 'future.txt').write_text(value)
            self.git('add', 'future.txt')
            self.git('commit', '-m', value)
        self.git('update-ref', 'refs/remotes/origin/midnight', 'HEAD')

    def fallback_patch(self, before=b'upstream'):
        path = self.app / agent.SIMC_NATIVE_PATCH_COMPAT_FALLBACK
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self.patch_path.read_bytes().replace(b'-# native: upstream', b'-# native: ' + before)
        path.write_bytes(data.replace(b'phoenix-one', b'phoenix-fallback'))
        return path

    def test_rolling_tip_uses_fallback_once_and_accepts_reverse_check(self):
        fallback = self.fallback_patch(b'new-upstream')
        digest = hashlib.sha256(fallback.read_bytes()).hexdigest()
        self.assertEqual(agent._resolve_simc_native_patch(self.source, self.revision), self.patch_path.read_bytes())
        new_source = self.original.replace('native: upstream', 'native: new-upstream')
        (self.source / 'simc.in').write_bytes(new_source.encode())
        self.git('commit', '-am', 'upstream change')
        tip = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('update-ref', 'refs/remotes/origin/midnight', tip)
        self.git('checkout', '-B', 'midnight', self.revision)
        command = self.command_mock.side_effect

        def local_pull(argv, **kwargs):
            if argv[3:] == ['pull', '--ff-only', '--force', 'origin', 'midnight']:
                return self.git('merge', '--ff-only', 'origin/midnight')
            return command(argv, **kwargs)

        self.command_mock.side_effect = local_pull
        self.consumer.config = replace(self.consumer.config, auto_update_simc=True)
        self.assertTrue(self.consumer._maintain_simc(force=True))
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), tip)
        self.assertEqual((self.source / 'simc.in').read_text(), new_source)
        self.assertEqual(self.git('status', '--porcelain').stdout, '')
        self.assertIn(b'phoenix-fallback', self.binary.read_bytes())
        self.assertEqual(json.loads(self.marker.read_text())['native_patchset_sha256'], digest)
        self.assertEqual(self.consumer._report()['capabilities']['native_patchset_sha256'], digest)
        self.assertFalse(self.consumer._maintain_simc(force=True))
        self.assertEqual(sum(cmd[:2] == ['cmake', '--build'] for cmd in self.commands), 1)
        self.consumer.config = replace(self.consumer.config, auto_update_simc=False)
        self.commands.clear()
        self.assertFalse(self.consumer._maintain_simc(force=True))
        self.assertEqual(self.commands, [])
        (self.source / 'simc.in').write_bytes(self.binary.read_bytes())
        self.assertEqual(agent._resolve_simc_native_patch(self.source, tip), fallback.read_bytes())

    def test_both_candidates_conflict_before_compilation(self):
        self.fallback_patch(b'new-upstream')
        (self.source / 'simc.in').write_bytes(b'# native: unknown\n')
        with self.assertRaisesRegex(agent.APIError, 'native patch conflicts with the build source'):
            self.consumer._maintain_simc(force=True)
        self.assertFalse(any(cmd[0] == 'cmake' for cmd in self.commands))

    def test_exact_binding_conflict_cannot_use_applicable_fallback(self):
        _, replacement, adapted = self.compatibility()
        self.fallback_patch()
        self.assertEqual(agent._resolve_simc_native_patch(self.source, self.revision), adapted)
        (self.source / 'simc.in').write_bytes(self.original.replace('native: upstream', 'native: tip').encode())
        fallback = self.fallback_patch(b'tip')
        self.assertEqual(agent._resolve_simc_native_patch(self.source), fallback.read_bytes())
        with self.assertRaisesRegex(agent.APIError, 'native patch conflicts'):
            self.consumer._maintain_simc(force=True)
        replacement.write_bytes(b'tampered')
        with self.assertRaisesRegex(agent.APIError, 'replacement hash mismatch'):
            self.consumer._maintain_simc(force=True)
        self.assertFalse(any(cmd[0] == 'cmake' for cmd in self.commands))

    def test_unrelated_manifest_allows_only_safe_fallback(self):
        path, _, _ = self.compatibility()
        manifest = json.loads(path.read_text())
        manifest['patches'][0]['original_name'] = '0031-other.patch'
        path.write_text(json.dumps(manifest))
        fallback = self.fallback_patch(b'tip')
        (self.source / 'simc.in').write_bytes(self.original.replace('native: upstream', 'native: tip').encode())
        self.assertEqual(agent._resolve_simc_native_patch(self.source, self.revision), fallback.read_bytes())
        is_link = Path.is_symlink
        for linked in (fallback, fallback.parent):
            with self.subTest(linked=linked), patch.object(
                    Path, 'is_symlink', lambda entry: entry == linked or is_link(entry)):
                with self.assertRaisesRegex(agent.APIError, 'unsafe'):
                    agent._resolve_simc_native_patch(self.source, self.revision)

    def test_marker_is_not_the_checkout_for_pinned_build(self):
        self.compatibility()
        (self.source / 'simc.in').write_text('incompatible newer source')
        self.git('add', 'simc.in')
        self.git('commit', '-m', 'advance')
        self.git('update-ref', 'refs/remotes/origin/midnight', 'HEAD')
        self.marker.write_text(json.dumps({'revision': self.revision, 'html_locale_patch_version': 1}))
        self.assertTrue(self.consumer._maintain_simc(force=True, required_revision=self.revision))
        self.assert_upstream_unchanged()

    def test_exact_legacy_prefix_upgrade_only_in_copy(self):
        old = self.patch_path.read_bytes().replace(b'\r\n', b'\n')
        (self.source / 'second').write_bytes(b'before\n')
        self.git('add', 'second')
        (self.source / 'second').write_bytes(b'after\n')
        extra = self.git('diff', '--', 'second').stdout.encode()
        (self.source / 'second').write_bytes(b'before\n')
        full = old + extra
        self.patch_path.write_bytes(full)
        target = self.source / 'simc.in'
        applied = self.original.replace('native: upstream', 'native: phoenix-one').encode()
        target.write_bytes(applied)
        with patch.multiple(agent, _PHOENIX_REVISION=self.revision, _PHOENIX_FILE='simc.in',
                            _PHOENIX_RESULT=hashlib.sha256(applied).hexdigest(),
                            _PHOENIX_PATCH=hashlib.sha256(old).hexdigest()):
            dest = self.root / 'upgrade'
            digest = agent.prepare_simc_html_build_source(self.source, dest, revision=self.revision)
            self.assertEqual(digest, hashlib.sha256(full).hexdigest())
            self.assertEqual((dest / 'second').read_bytes(), b'after\n')
            self.assertEqual((self.source / 'second').read_bytes(), b'before\n')
            self.assertEqual(target.read_bytes(), applied)
            self.assertEqual(agent._git_native_patch(dest, full, '--reverse', '--check').returncode, 0)
            target.write_bytes(applied + b'# drift\n')
            with self.assertRaisesRegex(agent.APIError, 'no exact legacy'):
                agent._resolve_simc_native_patch(self.source, self.revision)
            target.write_bytes(applied)
            (self.source / 'second').write_bytes(b'conflict\n')
            with self.assertRaisesRegex(agent.APIError, 'remaining patch'):
                agent._resolve_simc_native_patch(self.source, self.revision)

    def test_pinned_ancestor_uses_compatible_patch_and_keeps_branch(self):
        original = self.patch_path.read_bytes()
        _, _, adapted = self.compatibility()
        digest = hashlib.sha256(adapted).hexdigest()
        self.assertEqual(agent._read_simc_native_patch(), original)
        self.assertEqual(agent.prepare_simc_html_build_source(
            self.source, self.root / 'candidate', revision=self.revision), digest)
        self.advance_origin()
        unrelated = self.source / 'untracked.txt'
        unrelated.write_text('keep')
        self.marker.write_text(json.dumps({'revision': self.git('rev-parse', 'HEAD').stdout.strip(),
                                           'html_locale_patch_version': 1}))
        self.assertTrue(self.consumer._maintain_simc(force=True, required_revision=self.revision))
        self.assertEqual(self.git('branch', '--show-current').stdout.strip(), 'midnight')
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.revision)
        self.assertFalse(any('pull' in argv for argv in self.commands))
        self.assertEqual(unrelated.read_text(), 'keep')
        self.assertEqual(self.patch_path.read_bytes(), original)
        self.assertIn(b'phoenix-compatible', self.binary.read_bytes())
        report = self.consumer._report()
        self.assertEqual(report['current_version'], self.revision)
        self.assertEqual(report['capabilities']['native_patchset_sha256'], digest)
        self.commands.clear()
        self.assertFalse(self.consumer._maintain_simc(force=True))
        self.assertEqual(self.commands, [])

    def test_dirty_pinned_checkout_stops_before_build(self):
        self.advance_origin()
        (self.source / 'future.txt').write_text('local edits')
        with self.assertRaisesRegex(agent.APIError, 'tracked changes'):
            self.consumer._maintain_simc(force=True, required_revision=self.revision)
        self.assertEqual((self.source / 'future.txt').read_text(), 'local edits')
        self.assertFalse(any('checkout' in cmd or 'cmake' in cmd for cmd in self.commands))

    def test_changed_compatibility_binding_rebuilds_but_mid_build_tamper_stops_activation(self):
        path, replacement, adapted = self.compatibility()
        self.assertTrue(self.consumer._maintain_simc())
        before = self.binary.read_bytes(), self.marker.read_bytes()
        updated = adapted.replace(b'phoenix-compatible', b'phoenix-updated')
        replacement.write_bytes(updated)
        data = json.loads(path.read_text())
        data['patches'][0]['replacement_sha256'] = hashlib.sha256(updated).hexdigest()
        path.write_text(json.dumps(data))
        command = self.command_mock.side_effect

        def tamper(argv, **kwargs):
            result = command(argv, **kwargs)
            if argv[:2] == ['cmake', '--build']:
                replacement.write_bytes(b'corrupt')
            return result

        self.command_mock.side_effect = tamper
        with self.assertRaisesRegex(agent.APIError, 'replacement hash mismatch'):
            self.consumer._maintain_simc()
        self.assertEqual((self.binary.read_bytes(), self.marker.read_bytes()), before)

    def test_manifest_fallback_and_fail_closed_validation(self):
        path, replacement, adapted = self.compatibility()
        data = json.loads(path.read_text())
        entry = data['patches'][0]
        self.patch_path.write_bytes(self.patch_path.read_bytes().replace(b'\n', b'\r\n'))
        self.assertEqual(agent._read_simc_native_patch(self.revision), adapted)
        path.write_text(json.dumps(dict(data, patches=[dict(entry, original_name='0031-other.patch')])))
        self.assertEqual(agent._read_simc_native_patch(self.revision), self.patch_path.read_bytes())
        for bad in (dict(data, revision='0' * 40), dict(data, schema_version=True), dict(data, patches=[]),
                    dict(data, patches=[entry, entry]), dict(data, patches=[None]),
                    *(dict(data, patches=[dict(entry, **{field: value})]) for field, value in (
                        ('replacement', '../escape.patch'), ('replacement', r'..\escape.patch'),
                        ('replacement', 'file.txt'), ('original_sha256', '0' * 64),
                        ('replacement_sha256', '0' * 64)))):
            with self.subTest(bad=bad):
                path.write_text(json.dumps(bad))
                with self.assertRaises(agent.APIError):
                    self.consumer._maintain_simc(force=True)
        path.write_text(json.dumps(data))
        replacement.write_bytes(b'corrupt')
        with self.assertRaises(agent.APIError):
            self.consumer._maintain_simc(force=True)
        self.assertFalse(any(cmd[0] == 'cmake' for cmd in self.commands))

    def test_compatibility_links_are_rejected_before_build(self):
        manifest, replacement, _ = self.compatibility()
        is_link = Path.is_symlink
        for linked in (manifest.parent.parent, manifest.parent, manifest, replacement):
            with self.subTest(linked=linked), patch.object(
                    Path, 'is_symlink', lambda path: path == linked or is_link(path)):
                with self.assertRaises(agent.APIError):
                    self.consumer._maintain_simc(force=True)
        self.assertFalse(any(cmd[0] == 'cmake' for cmd in self.commands))

    def test_copy_without_html_still_applies_only_managed_patch_and_reverse_checks(self):
        copy = self.root / 'candidate-source'
        digest = agent.prepare_simc_html_build_source(self.source, copy)
        self.assertIn('native: phoenix-one', (copy / 'simc.in').read_text())
        self.assertEqual(digest, hashlib.sha256(self.patch_path.read_bytes()).hexdigest())
        self.assert_upstream_unchanged()
        # The exact post-image is accepted as already applied, without replay.
        second = self.root / 'second-copy'
        self.assertEqual(agent.prepare_simc_html_build_source(copy, second), digest)
        self.assertEqual((second / 'simc.in').read_bytes(), (copy / 'simc.in').read_bytes())

    def test_same_sha_patch_change_rebuilds_and_reports_actual_binary_bound_digest(self):
        self.consumer._last_simc_check = time.monotonic()
        self.assertTrue(self.consumer._maintain_simc())
        first = self.consumer._report()
        first_digest = hashlib.sha256(self.patch_path.read_bytes()).hexdigest()
        self.assertEqual(first['capabilities']['native_patchset_sha256'], first_digest)
        self.assertEqual(json.loads(self.marker.read_text())['binary_sha256'],
                         hashlib.sha256(self.binary.read_bytes()).hexdigest())
        # Exercise both the periodic same-SHA skip and the disabled-upstream
        # update path: application patch changes still require rebuilding.
        self.consumer.config = replace(self.consumer.config, auto_update_simc=True)
        self.assertFalse(self.consumer._maintain_simc(force=True))
        self.consumer.config = replace(self.consumer.config, auto_update_simc=False)
        self.patch_path.write_bytes(self.patch_path.read_bytes().replace(b'phoenix-one', b'phoenix-two'))
        self.assertTrue(self.consumer._maintain_simc())
        second = self.consumer._report()
        self.assertEqual(first['current_version'], second['current_version'])
        self.assertNotEqual(first['capabilities']['binary_sha256'], second['capabilities']['binary_sha256'])
        self.assertEqual(second['capabilities']['native_patchset_sha256'],
                         hashlib.sha256(self.patch_path.read_bytes()).hexdigest())
        self.assertNotEqual(first_digest, second['capabilities']['native_patchset_sha256'])
        restarted = agent.SimcAgentConsumer(self.consumer.config)
        self.assertEqual(restarted._report()['capabilities']['native_patchset_sha256'],
                         second['capabilities']['native_patchset_sha256'])
        self.assert_upstream_unchanged()
        self.assertEqual(sum(argv[:2] == ['cmake', '--build'] for argv in self.commands), 2)
        # A stale marker cannot attribute its patch to a different installed file.
        self.binary.write_text(self.original)
        self.assertNotIn('native_patchset_sha256', self.consumer._report()['capabilities'])

    def test_missing_or_conflicting_patch_preserves_active_binary_and_marker(self):
        before = self.binary.read_bytes(), self.marker.read_bytes()
        contents = self.patch_path.read_text()
        for reason in ('missing', 'conflict'):
            with self.subTest(reason=reason):
                if reason == 'missing':
                    self.patch_path.unlink()
                else:
                    self.patch_path.write_text(contents.replace('-# native: upstream', '-# native: absent'))
                with self.assertRaisesRegex(agent.APIError, 'native patch'):
                    self.consumer._maintain_simc(force=True)
                self.assertEqual((self.binary.read_bytes(), self.marker.read_bytes()), before)
                self.assert_upstream_unchanged()
        self.assertFalse(any(argv[0] == 'cmake' for argv in self.commands))

    def test_patch_change_during_build_does_not_activate_or_mark(self):
        before = self.binary.read_bytes(), self.marker.read_bytes()
        command = self.command_mock.side_effect

        def change_patch(argv, **kwargs):
            result = command(argv, **kwargs)
            if argv[:2] == ['cmake', '--build']:
                self.patch_path.write_text(self.patch_path.read_text().replace('phoenix-one', 'phoenix-two'))
            return result

        self.command_mock.side_effect = change_patch
        with self.assertRaisesRegex(agent.APIError, 'native patch.*changed'):
            self.consumer._maintain_simc(force=True)
        self.assertEqual((self.binary.read_bytes(), self.marker.read_bytes()), before)
        self.assert_upstream_unchanged()

    def test_failed_compile_or_probe_never_records_patch_success(self):
        before = self.binary.read_bytes(), self.marker.read_bytes()
        command = self.command_mock.side_effect
        for stage in ('compile', 'probe'):
            with self.subTest(stage=stage):
                def fail(argv, **kwargs):
                    if stage == 'compile' and argv[:2] == ['cmake', '--build']:
                        raise agent.APIError('fixture compiler failure')
                    if stage == 'probe' and len(argv) == 1 and Path(argv[0]).name == agent._simc_binary_name():
                        return subprocess.CompletedProcess(argv, 0, 'not a simulator', '')
                    return command(argv, **kwargs)
                self.command_mock.side_effect = fail
                with self.assertRaises(agent.APIError):
                    self.consumer._maintain_simc(force=True)
                self.assertEqual((self.binary.read_bytes(), self.marker.read_bytes()), before)
                self.assertNotIn('native_patchset_sha256', self.consumer._report()['capabilities'])
        self.assert_upstream_unchanged()

    def test_live_lease_does_not_read_patch_or_build(self):
        self.patch_path.unlink()
        self.consumer._lease_block_until = float('inf')
        self.assertFalse(self.consumer._maintain_simc(force=True))
        self.assertEqual(self.commands, [])

    def test_copy_overrides_upstream_absolute_worktree_config(self):
        self.git('config', 'core.worktree', str(self.source))
        candidate = self.root / 'copy-with-absolute-worktree'
        agent.prepare_simc_html_build_source(self.source, candidate)
        self.assertIn('native: phoenix-one', (candidate / 'simc.in').read_text())
        self.assert_upstream_unchanged()

    def test_report_rejects_unbound_or_malformed_marker_but_keeps_legacy_fields(self):
        for native, binary_hash in [('a' * 64, 'b' * 64), ('bad', hashlib.sha256(self.binary.read_bytes()).hexdigest())]:
            with self.subTest(native=native):
                self.marker.write_text(json.dumps({
                    'revision': self.revision, 'html_locale_patch_version': 1,
                    'native_patchset_sha256': native, 'binary_sha256': binary_hash,
                }))
                report = self.consumer._report()
                self.assertEqual(report['current_version'], self.revision)
                self.assertEqual(report['html_locale_patch_version'], 1)
                self.assertNotIn('native_patchset_sha256', report['capabilities'])
