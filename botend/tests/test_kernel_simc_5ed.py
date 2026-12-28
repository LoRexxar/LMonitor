import hashlib
import json
from pathlib import Path
from unittest.mock import patch, MagicMock

from django.core.management.base import CommandError
from botend.services import simc_5ed as compat
from django.test import SimpleTestCase

from botend.management.commands import kernel_simc_5ed as kernel


class KernelTests(SimpleTestCase):
    def test_chain_bytes(self):
        root = Path(__file__).resolve().parents[2] / 'simc_patches'
        folder = root / 'compatibility' / kernel.REV
        manifest = json.loads((folder / 'manifest.json').read_bytes())
        files = {p.name: p for p in root.glob('*.patch')}
        for row in manifest['patches']:
            files[row['original_name']] = folder / row['replacement']
        for row in manifest['append_patches']:
            files[row['name']] = folder / row['path']
        h = hashlib.sha256()
        self.assertEqual(len(files), 88)
        cmd = kernel.Command()
        cmd.simc_source_dir = 'source'
        with patch.object(kernel.subprocess, 'run', return_value=MagicMock(
                returncode=0, stdout='#define CLIENT_DATA_WOW_VERSION "12.1.7.71586"')):
            self.assertEqual(cmd._patchset_digest(kernel.REV), kernel.CHAIN)
        for name, path in sorted(files.items()):
            data = path.read_bytes()
            h.update(name.encode() + b'\\0' + data + b'\\0')
            if name.startswith('0063'):
                self.assertEqual(hashlib.sha256(data).hexdigest(), compat.PATCH)
                self.assertNotIn(b'1325798', data)
        self.assertEqual(h.hexdigest(), kernel.CHAIN)

    def test_probe_rejects_missing_banner(self):
        command = kernel.Command()
        with patch.object(command, '_probe_binary', return_value=(MagicMock(returncode=0), '')):
            with self.assertRaises(CommandError):
                command.probe('candidate', kernel.REV)

    def test_actions(self):
        original = {'spec': 'deathknight_unholy', 'content': 'foo=1\nactions=wait'}
        new = compat.revised(original)
        self.assertEqual(new['content'].count('set_bonus.midnight_season_3_4pc'), 3)
        self.assertIn('target_if=target.is_boss', new['content'])
        self.assertIn('foo=1', new['content'])
        self.assertEqual(original['content'], 'foo=1\nactions=wait')
        guardian = compat.revised(dict(original, spec='druid_guardian'))
        self.assertEqual(guardian['content'].count('actions'), 77)
        for spec in ('warlock_destruction', 'druid_feral', 'druid_balance'):
            x = dict(original, spec=spec)
            self.assertIs(compat.revised(x), x)

    def test_only_exact_binding(self):
        from types import SimpleNamespace as Row
        backend = Row(pk=1, current_version=kernel.REV)
        profile = Row(pk=1, use_ptr=True, spec='test')
        with patch.object(compat.old.SimcReferencePublication.objects, 'filter') as pub, \
                patch.object(compat.SimcSceneBatch.objects, 'filter') as proofs, \
                patch.object(compat, 'fingerprint', return_value='verified') as key:
            proofs.return_value.values_list.return_value.first.return_value = dict(
                chain=compat.CHAIN, bindings={'verified': ['test', 1, 2, 3, 'hash']})
            pub.return_value.exists.return_value = True
            self.assertTrue(compat.compatible(backend, profile, 2, 3))
            key.return_value = 'changed'
            self.assertFalse(compat.compatible(backend, profile, 2, 3))
            key.return_value = 'verified'
            pub.return_value.exists.return_value = False
            self.assertFalse(compat.compatible(backend, profile, 2, 3))
            pub.return_value.exists.return_value = True
            backend.current_version = 'a' * 40
            self.assertFalse(compat.compatible(backend, profile, 2, 3))

    def test_promote_then_rollback_restores_revision_and_proof(self):
        cmd = kernel.Command()
        live = '12.1.7.71586'
        row = MagicMock(pk=1, current_version=kernel.PREVIOUS, is_updating=False,
                        game_build=live, local_worker_enabled=False, is_active=True)
        cmd._resolve_paths = lambda: ('src', 'out', str(Path.cwd() / 'simc'))
        record = dict(revision=kernel.REV, chain=kernel.CHAIN, previous=kernel.PREVIOUS,
                      source='src', path=cmd._resolve_paths()[-1], old='old', new='new', build=live, live=live, bindings={})
        state = ['old']

        def sha(path):
            return {'record.json': 'token', 'previous': 'old'}.get(path.name,
                'new' if path.parent.name == 'build' else state[0])

        def promote(path):
            state[0] = sha(Path(path))
            return 'backup'

        with patch.object(kernel.SimcBackendBinary, 'objects') as db, patch.object(
                kernel.SimulationRun, 'objects') as runs, patch.object(kernel.SimcSceneBatch, 'objects') as proofs, patch(
                'django.db.transaction.atomic'), patch.object(Path, 'samefile', return_value=True), patch.object(
                Path, 'read_bytes', return_value=json.dumps(record).encode()), patch.object(
                Path, 'exists', return_value=True), patch.object(kernel, 'digest', side_effect=sha), patch.object(
                cmd, '_patchset_digest', return_value=kernel.CHAIN), patch.object(cmd, 'probe', return_value=live), patch.object(
                cmd, '_promote_candidate_binary', side_effect=promote), patch.object(
                kernel, 'public_bindings', return_value={}), patch.object(kernel, 'in_flight') as busy:
            db.get.return_value = db.select_for_update.return_value.get.return_value = row
            runs.filter.return_value.exists.return_value = False
            proofs.filter.return_value.update.return_value = 1
            busy.return_value = False
            cmd.process('promote', 'ticket', 'token')
            self.assertEqual((row.current_version, state[0]), (kernel.REV, 'new'))
            proofs.update_or_create.assert_called_once()
            busy.return_value = True
            with self.assertRaises(CommandError):
                cmd.process('rollback', 'ticket', 'token')
            busy.return_value = False
            cmd.process('rollback', 'ticket', 'token')
            proofs.filter.return_value.update.assert_called_once_with(coordinate={'active': False})
            self.assertEqual((row.current_version, row.game_build, state[0]), (kernel.PREVIOUS, live, 'old'))
