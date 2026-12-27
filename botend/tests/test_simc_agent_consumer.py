import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import logging
import os
import stat
import tempfile
import threading
import time
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase


def _command_output(stdout, options):
    text_mode = any(options.get(key) for key in ('text', 'universal_newlines', 'encoding', 'errors'))
    if not text_mode:
        stdout = stdout.encode('utf-8')
    return MagicMock(returncode=0, stdout=stdout, stderr='' if text_mode else b'')


class SimcAgentConsumerTests(SimpleTestCase):
    def write_token(self, values, token):
        token_path = Path(values['token_path'])
        token_path.write_text(token, encoding='ascii')
        token_path.chmod(0o600)

    def config(self, root):
        simc = Path(root) / 'simc'
        simc.write_text('#!/bin/sh\n', encoding='utf-8')
        simc.chmod(0o755)
        return {
            'server_url': 'https://control.example/',
            'backend_identifier': 'midnight-linux64',
            'simc_path': str(simc),
            'token_path': str(Path(root) / 'agent.token'),
            'enrollment_token': 'enroll-secret',
            'name': 'worker-a',
            'platform': 'linux64',
            'poll_interval_seconds': 2,
            'request_timeout_seconds': 10,
        }

    def test_empty_claim_skips_json(self):
        from simc_agent_consumer import HTTPTransport

        transport = HTTPTransport('https://control.example/', 5)
        transport._opener = MagicMock()
        response = transport._opener.open.return_value.__enter__.return_value
        response.status = 204
        self.assertIsNone(transport.json(path='/claim/', payload={}, authorization='test'))
        response.read.assert_not_called()

    def test_idle_heartbeat_and_error_backoff(self):
        from simc_agent_consumer import AgentConfig, APIError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            agent = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)))
            agent.agent_token = 'test'
            agent.logger = MagicMock()
            agent.register_until_available = MagicMock()
            agent._run_scheduled_maintenance_if_due = MagicMock()
            agent._should_run_scheduled_maintenance = MagicMock(return_value=False)
            agent._run_dispatched_maintenance = MagicMock()
            agent.flush_completion_outbox = MagicMock(return_value=True)
            agent._report = MagicMock(return_value={})
            agent.transport.json = MagicMock(return_value={})
            agent.claim = MagicMock(side_effect=[
                APIError('client', 400), APIError('server', 500), TimeoutError(), None, None, TimeoutError(),
            ])
            delays = []

            def wait(delay):
                delays.append(delay)
                if len(delays) == 6:
                    agent.stop()

            with patch.object(agent.stop_event, 'wait', wait), patch('simc_agent_consumer.random.uniform', return_value=1):
                agent.run()
            self.assertEqual(delays, [2, 4, 8, 2, 2, 2])
            agent._report.assert_called_once_with('online')
            agent._run_dispatched_maintenance.assert_called_once()
            agent._last_heartbeat = ('online', time.monotonic() - 31)
            agent._idle_heartbeat('online')
            agent._idle_heartbeat('degraded')
            self.assertEqual(agent._report.call_count, 3)

    def test_dispatched_maintenance_runs_forced_then_reports_terminal_status(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer
        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'x' * 16 + '.' + 'y' * 43)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values))
            consumer.transport.json = MagicMock()
            consumer._maintain_simc_with_heartbeats = MagicMock(return_value=True)

            consumer._run_dispatched_maintenance({'agent_maintenance_task': {'id': 7, 'action': 'update_simc'}})

            consumer._maintain_simc_with_heartbeats.assert_called_once_with(force=True)
            self.assertEqual([call.kwargs['payload'] for call in consumer.transport.json.call_args_list], [
                {'status': 'running'}, {'status': 'success'},
            ])

    def test_dispatched_maintenance_validates_and_pins_revision(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'x' * 16 + '.' + 'y' * 43)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer._maintain_simc_with_heartbeats = MagicMock()
            task = {'id': 7, 'action': 'update_simc'}
            for revision in (None, 123, '', 'a' * 39, 'z' * 40, 'a' * 40 + '\n'):
                consumer._run_dispatched_maintenance({'agent_maintenance_task': {
                    **task, 'target_revision': revision,
                }})
            consumer.transport.json.assert_not_called()
            consumer._maintain_simc_with_heartbeats.assert_not_called()
            consumer._run_dispatched_maintenance({'agent_maintenance_task': {
                **task, 'target_revision': 'AB' * 20,
            }})
            consumer._maintain_simc_with_heartbeats.assert_called_once_with(
                force=True, required_revision='ab' * 20,
            )
            self.assertEqual([c.kwargs['payload'] for c in consumer.transport.json.call_args_list],
                             [{'status': 'running'}, {'status': 'success'}])

    def test_dispatched_maintenance_redacts_failure_and_retries_legacy_400(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'x' * 16 + '.' + 'y' * 43
            self.write_token(values, token)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            error = f'  git\n failed\t{token} https://user:private@host/path token=private ' + 'a' * 500
            consumer._maintain_simc_with_heartbeats = MagicMock(side_effect=RuntimeError(error))
            consumer.transport.json.side_effect = [None, APIError('old server', status=400), None]
            with self.assertRaisesRegex(RuntimeError, 'git'):
                consumer._run_dispatched_maintenance({'agent_maintenance_task': {'id': 7, 'action': 'update_simc'}})
            running, failed, retry = [c.kwargs['payload'] for c in consumer.transport.json.call_args_list]
            self.assertEqual(running, {'status': 'running'})
            self.assertEqual(failed['status'], 'failed')
            self.assertEqual(len(failed['error']), 480)
            self.assertTrue(failed['error'].startswith('git failed '))
            self.assertNotIn(token, failed['error'])
            self.assertNotIn('private', failed['error'])
            self.assertEqual(retry, {'status': 'failed'})

    def test_registration_retries_control_plane_500_until_service_returns(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            consumer = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)), transport=MagicMock())
            consumer.register = MagicMock(side_effect=[
                APIError('temporarily restarting', status=500),
                APIError('temporarily restarting', status=502),
                None,
            ])
            consumer.stop_event.wait = MagicMock()

            consumer.register_until_available()

            self.assertEqual(consumer.register.call_count, 3)
            self.assertEqual(consumer.stop_event.wait.call_args_list[0].args, (1.0,))
            self.assertEqual(consumer.stop_event.wait.call_args_list[1].args, (2.0,))

    def test_registration_keeps_authentication_errors_fatal(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            consumer = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)), transport=MagicMock())
            consumer.register = MagicMock(side_effect=APIError('invalid token', status=401))

            with self.assertRaises(APIError):
                consumer.register_until_available()

            consumer.register.assert_called_once_with()

    def test_config_is_independent_and_rejects_unknown_or_insecure_values(self):
        from simc_agent_consumer import AgentConfig, ConfigError

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            config = AgentConfig.from_dict(values)
            self.assertEqual(config.server_url, 'https://control.example')
            self.assertEqual(config.backend_identifier, 'midnight-linux64')
            self.assertTrue(config.host_identifier)
            with self.assertRaises(ConfigError):
                AgentConfig.from_dict({**values, 'unknown': True})
            with self.assertRaises(ConfigError):
                AgentConfig.from_dict({**values, 'server_url': 'http://control.example'})

    def test_minimal_config_only_requires_enrollment_token_and_simc_path(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root:
            simc = Path(root) / 'simc'
            simc.write_text('#!/bin/sh\n', encoding='utf-8')
            simc.chmod(0o755)
            config_path = Path(root) / 'agent.json'
            config_path.write_text(json.dumps({
                'enrollment_token': 'enroll-secret',
                'simc_path': str(simc),
            }), encoding='utf-8')

            config = AgentConfig.load(str(config_path))

            self.assertEqual(config.server_url, 'https://wowdaily.cn')
            self.assertEqual(config.simc_path, str(simc))
            self.assertEqual(config.token_path, str(Path(root) / 'agent.token'))
            self.assertEqual(config.simc_source_path, str(Path(root) / 'simc-source'))
            self.assertEqual(config.enrollment_token, 'enroll-secret')
            self.assertEqual(config.backend_identifier, '')

    def test_loading_existing_minimal_config_persists_all_example_defaults(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root:
            simc = Path(root) / 'simc'
            simc.write_text('#!/bin/sh\n', encoding='utf-8')
            simc.chmod(0o755)
            config_path = Path(root) / 'simc_agent.json'
            config_path.write_text(json.dumps({
                'enrollment_token': 'enroll-secret',
                'simc_path': str(simc),
            }), encoding='utf-8')

            config = AgentConfig.load(str(config_path))
            persisted = json.loads(config_path.read_text(encoding='utf-8'))

            self.assertEqual(set(persisted), set(AgentConfig.__dataclass_fields__))
            self.assertEqual(persisted['server_url'], 'https://wowdaily.cn')
            self.assertEqual(persisted['max_concurrent_runs'], 1)
            self.assertEqual(persisted['token_path'], config.token_path)
            self.assertEqual(persisted['log_path'], config.log_path)
            self.assertEqual(persisted['simc_source_path'], config.simc_source_path)

    def test_agent_runtime_state_paths_are_ignored_when_config_lives_in_checkout(self):
        repository_ignore = (Path(__file__).resolve().parents[2] / '.gitignore').read_text(encoding='utf-8')

        for pattern in (
            '/agent.json', '/agent.token', '/simc-agent.log', '/completion-outbox/',
            '/simc-source/', '*.lmonitor-build.json',
        ):
            self.assertIn(pattern, repository_ignore)

    def test_minimal_config_derives_a_nonblank_bounded_agent_name(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root:
            simc = Path(root) / 'simc'
            simc.write_text('#!/bin/sh\n', encoding='utf-8')
            simc.chmod(0o755)

            config = AgentConfig.from_dict({'simc_path': str(simc)})

            self.assertRegex(config.name, r'^simc-agent-[0-9a-f]{12}$')

    def test_config_load_discovers_git_source_above_build_output_before_managed_fallback(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            source = root_path / 'simulationcraft'
            (source / '.git').mkdir(parents=True)
            binary = source / 'build' / 'simc'
            binary.parent.mkdir()
            binary.write_text('#!/bin/sh\n', encoding='utf-8')
            binary.chmod(0o755)
            config_path = root_path / 'agent-state' / 'agent.json'
            config_path.parent.mkdir()
            config_path.write_text(json.dumps({
                'enrollment_token': 'enroll-secret',
                'simc_path': str(binary),
            }), encoding='utf-8')

            config = AgentConfig.load(str(config_path))

            self.assertEqual(config.simc_source_path, str(source))

    def test_simc_path_must_be_an_explicit_executable_file_not_a_directory(self):
        from simc_agent_consumer import AgentConfig, ConfigError

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['simc_path'] = root
            with self.assertRaisesRegex(ConfigError, 'executable SimC binary file'):
                AgentConfig.from_dict(values)

    def test_windows_config_accepts_regular_simc_exe_without_posix_execute_mode(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            binary = Path(root) / 'simc.exe'
            binary.write_bytes(b'MZ')
            binary.chmod(0o644)
            values['simc_path'] = str(binary)

            with patch('simc_agent_consumer._is_windows', return_value=True):
                config = AgentConfig.from_dict(values)

            self.assertEqual(config.simc_path, str(binary))

    def test_windows_default_token_path_uses_local_app_data(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'LOCALAPPDATA': root}):
            simc = Path(root) / 'simc.exe'
            simc.write_bytes(b'MZ')
            with patch('simc_agent_consumer._is_windows', return_value=True):
                config = AgentConfig.from_dict({'simc_path': str(simc)})

            self.assertEqual(config.token_path, str(Path(root) / 'LMonitorSimCAgent' / 'agent.token'))

    def test_missing_binary_is_allowed_when_source_path_can_build_it(self):
        from simc_agent_consumer import AgentConfig

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values.update({
                'simc_path': str(Path(root) / 'build' / 'simc'),
                'simc_source_path': str(Path(root) / 'source'),
            })
            config = AgentConfig.from_dict(values)
            self.assertEqual(config.simc_path, values['simc_path'])
            self.assertEqual(config.simc_source_path, values['simc_source_path'])

    def test_config_allows_explicit_agent_run_capacity_and_reports_it(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['max_concurrent_runs'] = 2

            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            self.assertEqual(consumer._report()['capabilities']['max_concurrent_runs'], 2)

    def test_maintenance_failure_keeps_claiming_when_the_existing_binary_is_usable(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.register = MagicMock()
            consumer.flush_completion_outbox = MagicMock(return_value=True)
            consumer._maintain_simc_with_heartbeats = MagicMock(
                side_effect=APIError('compiler failed'),
            )
            consumer.heartbeat = MagicMock()
            consumer.claim = MagicMock(return_value=None)
            consumer._maintenance_policy = {
                'enabled': True, 'policy_revision': 1, 'timezone': 'Asia/Shanghai',
                'daily_time': datetime.now().astimezone(ZoneInfo('Asia/Shanghai')).strftime('%H:%M'),
                'window_minutes': 60,
            }

            consumer.run(once=True)

            consumer.claim.assert_called_once_with()
            consumer.heartbeat.assert_any_call('degraded')

    def test_daily_maintenance_policy_runs_once_only_inside_its_shanghai_slot(self):
        from datetime import datetime, timezone
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            consumer = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)), transport=MagicMock())
            policy = {'enabled': True, 'policy_revision': 7, 'timezone': 'Asia/Shanghai',
                      'daily_time': '03:00', 'window_minutes': 60}
            inside = datetime(2026, 7, 30, 19, 30, tzinfo=timezone.utc)  # 03:30 CST
            self.assertTrue(consumer._should_run_scheduled_maintenance(policy, now=inside))
            consumer._mark_scheduled_maintenance_complete(policy, now=inside)
            self.assertFalse(consumer._should_run_scheduled_maintenance(policy, now=inside))
            outside = datetime(2026, 7, 30, 17, 0, tzinfo=timezone.utc)  # 01:00 CST
            self.assertFalse(consumer._should_run_scheduled_maintenance(policy, now=outside))

    def test_scheduled_conflict_blocks_only_that_window_and_revision(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer
        with tempfile.TemporaryDirectory() as root, patch('simc_agent_consumer.datetime') as clock:
            clock.now.return_value = datetime(2026, 7, 31, 3, 30, tzinfo=ZoneInfo('Asia/Shanghai'))
            consumer = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)), transport=MagicMock())
            policy = {'enabled': True, 'policy_revision': 7, 'timezone': 'Asia/Shanghai',
                      'daily_time': '03:00', 'window_minutes': 60, 'target_revision': 'A' * 40}
            consumer._maintenance_policy = policy
            run = consumer._maintain_simc_with_heartbeats = MagicMock(
                side_effect=[APIError('SimC native patch conflicts with the build source'),
                             APIError('SimC native patch command failed: timeout'), True])
            with self.assertRaises(APIError):
                consumer._run_scheduled_maintenance_if_due()
            self.assertFalse(consumer._should_run_scheduled_maintenance())
            consumer._run_scheduled_maintenance_if_due()
            run.assert_called_once_with(force=True, required_revision='a' * 40)
            policy['target_revision'] = 'b' * 40
            with self.assertRaises(APIError):
                consumer._run_scheduled_maintenance_if_due()
            run.assert_called_with(force=True, required_revision='b' * 40)
            self.assertTrue(consumer._should_run_scheduled_maintenance())
            policy['target_revision'] = 'invalid'
            consumer._run_scheduled_maintenance_if_due()
            run.assert_called_with(force=True)
            self.assertFalse(consumer._should_run_scheduled_maintenance())

    def test_example_configuration_documents_every_supported_field(self):
        from simc_agent_consumer import AgentConfig

        example_path = Path(__file__).resolve().parents[2] / 'simc_agent.example.json'
        values = json.loads(example_path.read_text(encoding='utf-8'))

        self.assertEqual(set(values), set(AgentConfig.__dataclass_fields__))

    def test_first_start_interactively_creates_minimal_configuration(self):
        from simc_agent_consumer import ensure_configuration

        with tempfile.TemporaryDirectory() as root:
            config_path = Path(root) / 'simc_agent.json'
            with patch('builtins.input', side_effect=[
                '  enroll-secret  ',
                '  /opt/simc/bin/simc  ',
            ]):
                created = ensure_configuration(str(config_path), interactive=True)

            self.assertTrue(created)
            self.assertEqual(json.loads(config_path.read_text(encoding='utf-8')), {
                'enrollment_token': 'enroll-secret',
                'simc_path': '/opt/simc/bin/simc',
            })
            self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)

    def test_first_start_requires_both_interactive_values_without_writing_partial_config(self):
        from simc_agent_consumer import ConfigError, ensure_configuration

        with tempfile.TemporaryDirectory() as root:
            config_path = Path(root) / 'simc_agent.json'
            with patch('builtins.input', side_effect=['', '/opt/simc/bin/simc']):
                with self.assertRaisesRegex(ConfigError, 'enrollment token'):
                    ensure_configuration(str(config_path), interactive=True)

            self.assertFalse(config_path.exists())

    def test_main_uses_a_local_default_configuration_path(self):
        import simc_agent_consumer

        with patch.object(simc_agent_consumer, 'ensure_configuration') as ensure, \
                patch.object(simc_agent_consumer, 'AgentConfig') as config_class, \
                patch.object(simc_agent_consumer, 'SimcAgentConsumer') as consumer_class, \
                patch.object(simc_agent_consumer.signal, 'signal'), \
                patch('sys.argv', ['simc_agent_consumer.py', '--once']):
            config_class.load.return_value = MagicMock(log_path='', token_path='/tmp/agent.token')
            consumer_class.return_value.run = MagicMock()

            with patch.object(simc_agent_consumer, 'AgentProcessLock') as lock_class:
                result = simc_agent_consumer.main()

        self.assertEqual(result, 0)
        lock_class.assert_called_once_with(Path('/tmp/.simc-agent-process.lock'))
        lock_class.return_value.acquire.assert_called_once_with()
        lock_class.return_value.release.assert_called_once_with()
        config_class.load.assert_called_once_with(
            str(Path(simc_agent_consumer.__file__).resolve().with_name('simc_agent.json')),
        )
        ensure.assert_called_once_with(
            str(Path(simc_agent_consumer.__file__).resolve().with_name('simc_agent.json')),
            interactive=False,
        )

    def test_main_returns_non_restarting_exit_code_when_agent_is_already_running(self):
        import simc_agent_consumer

        with patch.object(simc_agent_consumer, 'ensure_configuration'), \
                patch.object(simc_agent_consumer, 'AgentConfig') as config_class, \
                patch.object(simc_agent_consumer, 'AgentProcessLock') as lock_class, \
                patch('sys.argv', ['simc_agent_consumer.py']):
            config_class.load.return_value = MagicMock(log_path='', token_path='/tmp/agent.token')
            lock_class.return_value.acquire.side_effect = simc_agent_consumer.AgentAlreadyRunning(
                'Agent is already running',
            )

            result = simc_agent_consumer.main()

        self.assertEqual(result, 75)

    def test_powershell_launcher_does_not_restart_duplicate_instance_exit(self):
        launcher = Path(__file__).resolve().parents[2] / 'scripts' / 'start-simc-agent.ps1'
        content = launcher.read_text(encoding='utf-8')

        self.assertIn('if ($exitCode -eq 75)', content)
        self.assertLess(content.index('if ($exitCode -eq 75)'), content.index('Start-Sleep -Seconds 5'))

    def test_agent_runtime_process_lock_is_git_ignored(self):
        ignore_file = Path(__file__).resolve().parents[2] / '.gitignore'
        self.assertIn('/.simc-agent-process.lock', ignore_file.read_text(encoding='utf-8'))

    def test_agent_process_lock_rejects_a_second_consumer_for_the_same_token(self):
        from simc_agent_consumer import AgentProcessLock, ConfigError

        with tempfile.TemporaryDirectory() as root:
            lock_path = Path(root) / 'agent.token.lock'
            first = AgentProcessLock(lock_path)
            first.acquire()
            try:
                second = AgentProcessLock(lock_path)
                with self.assertRaisesRegex(ConfigError, 'already running'):
                    second.acquire()
            finally:
                first.release()

            replacement = AgentProcessLock(lock_path)
            replacement.acquire()
            replacement.release()

    def test_run_claims_and_executes_to_explicit_capacity_in_parallel(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['max_concurrent_runs'] = 2
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.register = MagicMock()
            consumer.flush_completion_outbox = MagicMock(return_value=True)
            consumer._maintain_simc_with_heartbeats = MagicMock()
            consumer.heartbeat = MagicMock()
            first = {'task_id': 1, 'run_id': 1}
            second = {'task_id': 1, 'run_id': 2}
            consumer.claim = MagicMock(side_effect=[first, second, None])

            def execute(job):
                if job['run_id'] == 2:
                    consumer.stop_event.set()

            consumer.execute_job = MagicMock(side_effect=execute)
            consumer.run()

            self.assertEqual(consumer.claim.call_count, 3)
            self.assertCountEqual(
                [entry.args[0] for entry in consumer.execute_job.call_args_list], [first, second],
            )

    def test_run_stops_refilling_slots_when_daily_maintenance_becomes_due(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['max_concurrent_runs'] = 2
            values['poll_interval_seconds'] = 0.01
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.register = MagicMock()
            consumer.flush_completion_outbox = MagicMock(return_value=True)
            maintenance_due = threading.Event()
            maintenance_ran = threading.Event()
            consumer._should_run_scheduled_maintenance = MagicMock(
                side_effect=lambda: maintenance_due.is_set(),
            )

            def run_maintenance():
                if maintenance_due.is_set():
                    maintenance_ran.set()
                    consumer.stop_event.set()

            consumer._run_scheduled_maintenance_if_due = MagicMock(side_effect=run_maintenance)
            consumer.heartbeat = MagicMock(return_value={})
            first = {'task_id': 1, 'run_id': 1}
            second = {'task_id': 2, 'run_id': 2}
            third = {'task_id': 3, 'run_id': 3}
            consumer.claim = MagicMock(side_effect=[first, second, third])
            release_first = threading.Event()
            second_started = threading.Event()

            def execute(job):
                if job['run_id'] == 1:
                    self.assertTrue(release_first.wait(timeout=2))
                elif job['run_id'] == 2:
                    second_started.set()
                    maintenance_due.set()

            consumer.execute_job = MagicMock(side_effect=execute)
            thread = threading.Thread(target=consumer.run, daemon=True)
            thread.start()
            self.assertTrue(second_started.wait(timeout=2))
            release_first.set()
            self.assertTrue(maintenance_ran.wait(timeout=2))
            thread.join(timeout=2)

            self.assertFalse(thread.is_alive())
            self.assertEqual(consumer.claim.call_count, 2)
            self.assertEqual(
                [entry.args[0] for entry in consumer.execute_job.call_args_list],
                [first, second],
            )

    def test_run_refills_a_completed_slot_without_waiting_for_other_active_runs(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['max_concurrent_runs'] = 2
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.register = MagicMock()
            consumer.flush_completion_outbox = MagicMock(return_value=True)
            consumer._run_scheduled_maintenance_if_due = MagicMock()
            consumer.heartbeat = MagicMock()
            first = {'task_id': 1, 'run_id': 1}
            second = {'task_id': 2, 'run_id': 2}
            third = {'task_id': 3, 'run_id': 3}
            consumer.claim = MagicMock(side_effect=[first, second, third])
            second_started = threading.Event()
            release_second = threading.Event()
            third_started = threading.Event()

            def execute(job):
                if job['run_id'] == 2:
                    second_started.set()
                    self.assertTrue(release_second.wait(timeout=2))
                elif job['run_id'] == 3:
                    third_started.set()
                    consumer.stop_event.set()

            consumer.execute_job = MagicMock(side_effect=execute)
            thread = threading.Thread(target=consumer.run, daemon=True)
            thread.start()
            self.assertTrue(second_started.wait(timeout=2))
            deadline = time.monotonic() + 2
            while consumer.claim.call_count < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(consumer.claim.call_count, 3)
            self.assertTrue(third_started.wait(timeout=2))
            release_second.set()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_busy_report_does_not_block_run_renewal_or_lease_fence(self):
        from simc_agent_consumer import AgentConfig, APIError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            agent = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)), transport=MagicMock())
            agent.agent_token = 'token'
            agent.register = MagicMock()
            agent.flush_completion_outbox = MagicMock(return_value=True)
            agent._complete = MagicMock()
            agent.heartbeat_interval = 1
            expiry = '2999-01-01T00:00:00+00:00'
            agent.claim = MagicMock(return_value=dict(
                task_id=1, run_id=17, lease_token='lease', lease_expires_at=expiry,
                input='abc', input_hash=hashlib.sha256(b'abc').hexdigest(),
                output_filename='simc_task_1_run_17.html', timeout_seconds=60))
            renewed, terminated = threading.Event(), threading.Event()
            observed = []
            process = MagicMock(returncode=1)
            process.poll.return_value = None
            process.terminate.side_effect = terminated.set

            def communicate(**kwargs):
                terminated.wait(5)
                return b'', b''

            def report(status):
                if status == 'busy':
                    observed.append(renewed.wait(3))
                return {}

            def heartbeat(*, path, **kwargs):
                if path != '/api/simc-agent/v1/jobs/17/heartbeat/':
                    raise AssertionError(path)
                if renewed.is_set():
                    raise APIError('Lease expired', 409)
                renewed.set()
                return {'lease_expires_at': expiry}

            process.communicate.side_effect = communicate
            agent.heartbeat = report
            agent.transport.json.side_effect = heartbeat
            with patch('simc_agent_consumer.subprocess.Popen', return_value=process):
                agent.run(once=True)
            self.assertEqual(observed, [True])
            process.terminate.assert_called_once_with()
            agent._complete.assert_not_called()

    def test_busy_error_keeps_claimed_job(self):
        from simc_agent_consumer import AgentConfig, APIError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            agent = SimcAgentConsumer(AgentConfig.from_dict(self.config(root)), transport=MagicMock())
            agent.register = MagicMock()
            agent.flush_completion_outbox = MagicMock(return_value=True)
            job = {'task_id': 1, 'run_id': 17}
            agent.claim = MagicMock(return_value=job)
            agent.execute_job = MagicMock()
            agent.heartbeat = MagicMock(side_effect=[{}, APIError('busy timeout')])
            with self.assertRaisesRegex(APIError, 'busy timeout'):
                agent.run(once=True)
            agent.execute_job.assert_called_once_with(job)

    def test_once_claims_only_one_run_even_when_capacity_is_higher(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['max_concurrent_runs'] = 2
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.register = MagicMock()
            consumer.flush_completion_outbox = MagicMock(return_value=True)
            consumer._maintain_simc_with_heartbeats = MagicMock()
            consumer.heartbeat = MagicMock()
            first = {'task_id': 1, 'run_id': 1}
            second = {'task_id': 1, 'run_id': 2}
            consumer.claim = MagicMock(side_effect=[first, second])
            consumer.execute_job = MagicMock()

            consumer.run(once=True)

            self.assertEqual(consumer.claim.call_count, 1)
            self.assertEqual([call.args[0] for call in consumer.heartbeat.call_args_list], ['online', 'busy', 'online'])
            self.assertEqual(
                [entry.args[0] for entry in consumer.execute_job.call_args_list], [first],
            )

    def test_report_contains_real_simc_revision_and_binary_availability(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            marker = Path(values['simc_path'] + '.lmonitor-build.json')
            marker.write_text(json.dumps({'revision': 'abc123def456'}), encoding='utf-8')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            report = consumer._report()

            self.assertTrue(report['binary_available'])
            self.assertEqual(report['current_version'], 'abc123def456')
            Path(values['simc_path']).unlink()
            self.assertFalse(consumer._report()['binary_available'])

    def test_idle_maintenance_rebuilds_when_existing_binary_lacks_html_locale_patch(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'simc-source'
            source.mkdir()
            (source / '.git').mkdir()
            report = source / 'engine' / 'report' / 'report_html_sim.cpp'
            report.parent.mkdir(parents=True)
            report.write_text(
                '  catch ( const std::runtime_error& )\n'
                '  {\n'
                '    // backup spelling for CI\n'
                '    std::locale::global( std::locale( "en_US.utf8" ) );\n'
                '  }\n', encoding='utf-8',
            )
            values = self.config(root)
            values.update({
                'simc_source_path': str(source),
                'auto_update_simc': False,
            })
            revision = 'a' * 40
            Path(values['simc_path'] + '.lmonitor-build.json').write_text(
                json.dumps({'revision': revision}), encoding='utf-8',
            )
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            def command_result(command, **kwargs):
                stdout = ''
                if command[-3:] == ['config', '--get', 'remote.origin.url']:
                    stdout = 'https://github.com/simulationcraft/simc.git\n'
                elif command[-2:] == ['branch', '--show-current']:
                    stdout = 'midnight\n'
                elif command[-2:] == ['rev-parse', 'HEAD']:
                    stdout = revision + '\n'
                elif command[-2:] == ['rev-parse', 'origin/midnight']:
                    stdout = revision + '\n'
                elif command[:2] == ['cmake', '--build']:
                    candidate = Path(command[2]) / ('simc.exe' if os.name == 'nt' else 'simc')
                    candidate.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
                    candidate.chmod(0o755)
                elif len(command) == 1 and Path(command[0]).name in ('simc', 'simc.exe'):
                    stdout = 'SimulationCraft 1200-01\n'
                return _command_output(stdout, kwargs)

            with patch('simc_agent_consumer.subprocess.run', side_effect=command_result) as run_command:
                changed = consumer._maintain_simc(force=True)

            self.assertTrue(changed)
            self.assertTrue(any(
                call.args[0][:2] == ['cmake', '--build']
                for call in run_command.call_args_list
            ))

    def test_idle_maintenance_pulls_compiles_verifies_and_atomically_replaces_simc(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'simc-source'
            source.mkdir()
            (source / '.git').mkdir()
            values = self.config(root)
            values.update({
                'simc_source_path': str(source),
                'simc_update_interval_seconds': 60,
            })
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            def command_result(command, **kwargs):
                stdout = ''
                if command[-3:] == ['config', '--get', 'remote.origin.url']:
                    stdout = 'https://github.com/simulationcraft/simc.git\n'
                elif command[-2:] == ['branch', '--show-current']:
                    stdout = 'midnight\n'
                elif command[-2:] == ['rev-parse', 'HEAD']:
                    stdout = ('a' * 40) + '\n' if not any(
                        call.args[0][-5:] == ['pull', '--ff-only', '--force', 'origin', 'midnight']
                        for call in run_command.call_args_list
                    ) else ('b' * 40) + '\n'
                elif command[-2:] == ['rev-parse', 'origin/midnight']:
                    stdout = ('b' * 40) + '\n'
                elif command[:2] == ['cmake', '--build']:
                    build_dir = Path(command[2])
                    candidate = build_dir / 'simc'
                    candidate.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
                    candidate.chmod(0o755)
                elif command[0].endswith('/simc') and len(command) == 1:
                    stdout = 'SimulationCraft 1200-01\n'
                return _command_output(stdout, kwargs)

            with patch('simc_agent_consumer.subprocess.run', side_effect=command_result) as run_command:
                changed = consumer._maintain_simc(force=True)

            self.assertTrue(changed)
            self.assertEqual(
                json.loads(Path(values['simc_path'] + '.lmonitor-build.json').read_text(encoding='utf-8')),
                {
                    'revision': 'b' * 40,
                    'html_locale_patch_version': 1,
                    'native_patchset_sha256': hashlib.sha256(
                        (Path(__file__).resolve().parents[2] / 'simc_patches' /
                         '0063-luminescent-phoenixblade.patch').read_bytes()).hexdigest(),
                    'binary_sha256': hashlib.sha256(Path(values['simc_path']).read_bytes()).hexdigest(),
                },
            )
            self.assertTrue(os.access(values['simc_path'], os.X_OK))
            commands = [call.args[0] for call in run_command.call_args_list]
            self.assertIn(
                ['git', '-C', str(source), 'pull', '--ff-only', '--force', 'origin', 'midnight'], commands,
            )
            self.assertFalse(any('reset' in command or 'clean' in command for command in commands))
            self.assertTrue(any(command[:2] == ['cmake', '--build'] for command in commands))
            self.assertTrue(any(command[0].endswith('/simc') and len(command) == 1 for command in commands))
            self.assertFalse(any('--version' in command for command in commands))

    def test_html_build_source_uses_classic_locale_when_en_us_is_unavailable(self):
        from simc_agent_consumer import prepare_simc_html_build_source

        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'simc-source'
            report = source / 'engine' / 'report' / 'report_html_sim.cpp'
            report.parent.mkdir(parents=True)
            report.write_text(
                'try { std::locale::global( std::locale( "en_US.UTF-8" ) ); }\n'
                '  catch ( const std::runtime_error& )\n'
                '  {\n'
                '    // backup spelling for CI\n'
                '    std::locale::global( std::locale( "en_US.utf8" ) );\n'
                '  }\n', encoding='utf-8',
            )
            build_source = Path(root) / 'build-source'

            # A tiny application-owned patch exercises real apply alongside the
            # locale fixture without importing the full upstream C++ source.
            application = Path(root) / 'application'
            native = application / 'simc_patches' / '0063-luminescent-phoenixblade.patch'
            native.parent.mkdir(parents=True)
            native.write_text('diff --git a/native-fixture b/native-fixture\n'
                              'new file mode 100644\n--- /dev/null\n+++ b/native-fixture\n'
                              '@@ -0,0 +1 @@\n+native fixture\n')
            with patch('simc_agent_consumer.__file__', str(application / 'simc_agent_consumer.py')):
                prepare_simc_html_build_source(source, build_source)

            rendered = (build_source / 'engine' / 'report' / 'report_html_sim.cpp').read_text(encoding='utf-8')
            self.assertEqual((build_source / 'native-fixture').read_text(), 'native fixture\n')
            self.assertIn('std::locale::classic()', rendered)
            self.assertEqual(
                rendered.count('catch ( const std::runtime_error& )'), 2,
            )
            self.assertNotIn('std::locale::classic()', report.read_text(encoding='utf-8'))

    def test_windows_maintenance_uses_simc_exe_and_skips_posix_mode_changes(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'simc-source'
            source.mkdir()
            (source / '.git').mkdir()
            values = self.config(root)
            values['simc_source_path'] = str(source)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            def command_result(command, **kwargs):
                stdout = ''
                if command[-3:] == ['config', '--get', 'remote.origin.url']:
                    stdout = 'https://github.com/simulationcraft/simc.git\n'
                elif command[-2:] == ['branch', '--show-current']:
                    stdout = 'midnight\n'
                elif command[-2:] == ['rev-parse', 'HEAD']:
                    stdout = ('a' * 40) + '\n' if not any(
                        call.args[0][-5:] == ['pull', '--ff-only', '--force', 'origin', 'midnight']
                        for call in run_command.call_args_list
                    ) else ('b' * 40) + '\n'
                elif command[-2:] == ['rev-parse', 'origin/midnight']:
                    stdout = ('b' * 40) + '\n'
                elif command[:2] == ['cmake', '--build']:
                    candidate = Path(command[2]) / 'simc.exe'
                    candidate.write_bytes(b'MZ')
                elif command[0].endswith('simc.exe') and len(command) == 1:
                    stdout = 'SimulationCraft 1200-01\n'
                return _command_output(stdout, kwargs)

            with patch('simc_agent_consumer._is_windows', return_value=True), \
                    patch('simc_agent_consumer.os.chmod') as chmod, \
                    patch('simc_agent_consumer.subprocess.run', side_effect=command_result) as run_command:
                changed = consumer._maintain_simc(force=True)

            self.assertTrue(changed)
            self.assertTrue(Path(values['simc_path']).is_file())
            # ``copytree`` may preserve source-directory metadata through the
            # platform module, but Agent activation itself must not chmod the
            # Windows binary's temporary replacement file.
            self.assertFalse(any(
                Path(call.args[0]).name.startswith('.simc.')
                for call in chmod.call_args_list
            ))
            commands = [call.args[0] for call in run_command.call_args_list]
            self.assertTrue(any(command[:2] == ['cmake', '--build'] for command in commands))
            self.assertTrue(any(command[0].endswith('simc.exe') and len(command) == 1 for command in commands))
            self.assertFalse(any('--version' in command for command in commands))

    def test_required_simc_revision_clones_managed_source_and_builds_exact_commit(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer, _simc_binary_name

        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'simc-source'
            values = self.config(root)
            Path(values['simc_path']).unlink()
            values['simc_source_path'] = str(source)
            values['auto_update_simc'] = False
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            required_revision = 'b' * 40
            upstream_revision = 'c' * 40
            checkout = ['git', '-C', str(source), 'checkout', '--no-overwrite-ignore',
                        '-B', 'midnight', required_revision]

            def command_result(command, **kwargs):
                stdout = ''
                if command[:2] == ['git', 'clone']:
                    (source / '.git').mkdir(parents=True)
                elif command[-3:] == ['config', '--get', 'remote.origin.url']:
                    stdout = 'https://github.com/simulationcraft/simc.git\n'
                elif command[-2:] == ['branch', '--show-current']:
                    stdout = 'midnight\n'
                elif command[-2:] == ['rev-parse', 'HEAD']:
                    checked_out = any(call.args[0] == checkout for call in run_command.call_args_list)
                    stdout = (required_revision if checked_out else upstream_revision) + '\n'
                elif command[-2:] == ['rev-parse', 'origin/midnight']:
                    stdout = upstream_revision + '\n'
                elif command[:2] == ['cmake', '--build']:
                    candidate = Path(command[2]) / _simc_binary_name()
                    candidate.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
                    candidate.chmod(0o755)
                elif len(command) == 1 and Path(command[0]).name == _simc_binary_name():
                    stdout = 'SimulationCraft 1200-01\n'
                return _command_output(stdout, kwargs)

            with patch('simc_agent_consumer.subprocess.run', side_effect=command_result) as run_command:
                changed = consumer._maintain_simc(
                    force=True, required_revision=required_revision,
                )

            self.assertTrue(changed)
            commands = [call.args[0] for call in run_command.call_args_list]
            self.assertIn([
                'git', 'clone', '--branch', 'midnight', '--single-branch',
                'https://github.com/simulationcraft/simc.git', str(source),
            ], commands)
            self.assertIn(
                ['git', '-C', str(source), 'merge-base', '--is-ancestor',
                 required_revision, 'origin/midnight'],
                commands,
            )
            self.assertIn(checkout, commands)
            self.assertFalse(any('pull' in command for command in commands))
            self.assertFalse(any('reset' in command or 'clean' in command for command in commands))
            self.assertEqual(
                json.loads(Path(values['simc_path'] + '.lmonitor-build.json').read_text()),
                {
                    'revision': required_revision,
                    'html_locale_patch_version': 1,
                    'native_patchset_sha256': hashlib.sha256(
                        (Path(__file__).resolve().parents[2] / 'simc_patches' /
                         '0063-luminescent-phoenixblade.patch').read_bytes()).hexdigest(),
                    'binary_sha256': hashlib.sha256(Path(values['simc_path']).read_bytes()).hexdigest(),
                },
            )

    def test_simc_maintenance_is_skipped_while_run_lease_may_be_live(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['simc_source_path'] = str(Path(root) / 'missing-source')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values))
            consumer._lease_block_until = 10**20

            self.assertFalse(consumer._maintain_simc(force=True))

    def test_simc_maintenance_refuses_symlink_binary_entry(self):
        from simc_agent_consumer import AgentConfig, ConfigError

        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'simc-source'
            (source / '.git').mkdir(parents=True)
            real_binary = Path(root) / 'real-simc'
            real_binary.write_text('#!/bin/sh\n', encoding='utf-8')
            real_binary.chmod(0o755)
            link = Path(root) / 'simc'
            link.symlink_to(real_binary)
            values = self.config(root)
            values.update({'simc_path': str(link), 'simc_source_path': str(source)})

            with self.assertRaisesRegex(ConfigError, 'executable SimC binary file'):
                AgentConfig.from_dict(values)

    def test_agent_writes_rotating_local_log_with_runtime_errors(self):
        from simc_agent_consumer import configure_logging

        with tempfile.TemporaryDirectory() as root:
            log_path = Path(root) / 'logs' / 'agent.log'
            logger = configure_logging(str(log_path), max_bytes=4096, backup_count=2)
            logger.error('simc compile failed for test')
            for handler in logger.handlers:
                handler.flush()

            content = log_path.read_text(encoding='utf-8')
            self.assertIn('ERROR', content)
            self.assertIn('simc compile failed for test', content)
            self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)
            for handler in list(logger.handlers):
                handler.close()
                logger.removeHandler(handler)

    def test_minimal_config_registration_does_not_send_redundant_backend_identifier(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            simc = Path(root) / 'simc'
            simc.write_text('#!/bin/sh\n', encoding='utf-8')
            simc.chmod(0o755)
            config = AgentConfig.from_dict({
                'enrollment_token': 'enroll-secret',
                'simc_path': str(simc),
                'token_path': str(Path(root) / 'agent.token'),
            })
            transport = MagicMock()
            transport.json.return_value = {
                'success': True, 'agent_token': 'token-id.' + ('x' * 43),
                'heartbeat_interval_seconds': 30, 'lease_seconds': 90,
            }

            SimcAgentConsumer(config, transport=transport).register()

            payload = transport.json.call_args.kwargs['payload']
            self.assertNotIn('backend_identifier', payload)
            self.assertRegex(payload['name'], r'^simc-agent-[0-9a-f]{12}$')

    def test_first_registration_persists_separate_agent_token_with_0600_mode(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            config = AgentConfig.from_dict(self.config(root))
            transport = MagicMock()
            transport.json.return_value = {
                'success': True, 'agent_token': 'token-id.' + ('x' * 43),
                'heartbeat_interval_seconds': 30, 'lease_seconds': 90,
            }
            consumer = SimcAgentConsumer(config, transport=transport)
            consumer.register()

            token_path = Path(config.token_path)
            self.assertEqual(token_path.read_text(encoding='utf-8'), 'token-id.' + ('x' * 43))
            self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)
            request = transport.json.call_args
            self.assertEqual(request.kwargs['authorization'], 'Enrollment enroll-secret')
            self.assertNotIn('enroll-secret', request.kwargs['payload'])

    def test_existing_token_registration_and_claim_use_bearer_identity_after_enrollment_was_consumed(self):
        from simc_agent_consumer import AgentConfig, PROTOCOL_VERSION, SimcAgentConsumer, VERSION

        # 本地合并提交可以不同于上游，领取任务应上报受信任的上游版本。
        with tempfile.TemporaryDirectory() as root, patch(
            'simc_agent_consumer.agent_upstream_revision', return_value='a' * 40,
        ):
            values = self.config(root)
            token = 'token-id.' + ('y' * 43)
            self.write_token(values, token)
            values['enrollment_token'] = ''
            config = AgentConfig.from_dict(values)
            transport = MagicMock()
            transport.json.side_effect = [
                {'success': True, 'heartbeat_interval_seconds': 20, 'lease_seconds': 60},
                None,
            ]
            consumer = SimcAgentConsumer(config, transport=transport)
            consumer.register()
            self.assertIsNone(consumer.claim())
            self.assertEqual(transport.json.call_args_list[0].kwargs['authorization'], 'Bearer ' + token)
            self.assertEqual(transport.json.call_args_list[1].kwargs['authorization'], 'Bearer ' + token)
            self.assertEqual(transport.json.call_args_list[1].kwargs['payload'], {
                'instance_id': consumer.instance_id,
                'agent_version': VERSION,
                'agent_revision': 'a' * 40,
                'protocol_version': PROTOCOL_VERSION,
            })

    def test_valid_persisted_token_ignores_configured_enrollment_code(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'token-id.' + ('y' * 43)
            self.write_token(values, token)
            config_path = Path(root) / 'simc_agent.json'
            config_path.write_text(json.dumps(values), encoding='utf-8')
            transport = MagicMock()
            transport.json.return_value = {
                'success': True, 'heartbeat_interval_seconds': 20, 'lease_seconds': 60,
            }
            consumer = SimcAgentConsumer(
                AgentConfig.from_dict(values), transport=transport, config_path=str(config_path),
            )

            consumer.register()

            self.assertEqual(consumer.agent_token, token)
            self.assertEqual(Path(values['token_path']).read_text(encoding='utf-8'), token)
            self.assertEqual(json.loads(config_path.read_text(encoding='utf-8'))['enrollment_token'], 'enroll-secret')
            self.assertEqual(transport.json.call_count, 1)
            self.assertEqual(transport.json.call_args.kwargs['authorization'], 'Bearer ' + token)

    def test_invalid_persisted_token_recovers_with_configured_enrollment_code(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            stale_token = 'token-id.' + ('s' * 43)
            replacement = 'replacement-id.' + ('r' * 43)
            self.write_token(values, stale_token)
            transport = MagicMock()
            transport.json.side_effect = [
                APIError('Invalid agent token', 401),
                {
                    'success': True, 'agent_token': replacement,
                    'heartbeat_interval_seconds': 20, 'lease_seconds': 60,
                },
            ]
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)

            consumer.register()

            self.assertEqual(consumer.agent_token, replacement)
            self.assertEqual(Path(values['token_path']).read_text(encoding='utf-8'), replacement)
            self.assertEqual(transport.json.call_args_list[0].kwargs['authorization'], 'Bearer ' + stale_token)
            self.assertEqual(transport.json.call_args_list[1].kwargs['authorization'], 'Enrollment enroll-secret')

    def test_invalid_persisted_token_without_new_enrollment_code_keeps_existing_token(self):
        from simc_agent_consumer import APIError, AgentConfig, ConfigError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['enrollment_token'] = ''
            stale_token = 'token-id.' + ('s' * 43)
            self.write_token(values, stale_token)
            transport = MagicMock()
            transport.json.side_effect = APIError('Invalid agent token', 401)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)

            with self.assertRaisesRegex(ConfigError, 'token was rejected and enrollment_token is not configured'):
                consumer.register()

            self.assertEqual(consumer.agent_token, stale_token)
            self.assertEqual(Path(values['token_path']).read_text(encoding='utf-8'), stale_token)
            self.assertEqual(transport.json.call_count, 1)
            self.assertEqual(transport.json.call_args.kwargs['authorization'], 'Bearer ' + stale_token)

    def test_rejected_enrollment_code_after_invalid_token_keeps_existing_token_and_configuration(self):
        from simc_agent_consumer import APIError, AgentConfig, ConfigError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            stale_token = 'token-id.' + ('s' * 43)
            self.write_token(values, stale_token)
            config_path = Path(root) / 'simc_agent.json'
            config_path.write_text(json.dumps(values), encoding='utf-8')
            transport = MagicMock()
            transport.json.side_effect = [
                APIError('Invalid agent token', 401),
                APIError('Invalid enrollment code', 401),
            ]
            consumer = SimcAgentConsumer(
                AgentConfig.from_dict(values), transport=transport, config_path=str(config_path),
            )

            with self.assertRaisesRegex(ConfigError, 'token was rejected and enrollment_token is invalid or expired'):
                consumer.register()

            self.assertEqual(consumer.agent_token, stale_token)
            self.assertEqual(Path(values['token_path']).read_text(encoding='utf-8'), stale_token)
            self.assertEqual(json.loads(config_path.read_text(encoding='utf-8'))['enrollment_token'], 'enroll-secret')
            self.assertEqual(transport.json.call_count, 2)
            self.assertEqual(transport.json.call_args_list[0].kwargs['authorization'], 'Bearer ' + stale_token)
            self.assertEqual(transport.json.call_args_list[1].kwargs['authorization'], 'Enrollment enroll-secret')

    def test_ahead_of_control_plane_revision_stops_without_update_loop(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['repository_path'] = root
            values['enrollment_token'] = ''
            self.write_token(values, 'token-id.' + ('u' * 43))
            transport = MagicMock()
            transport.json.side_effect = [
                {'success': True, 'heartbeat_interval_seconds': 20, 'lease_seconds': 60},
                None,
                APIError(
                    'Agent update required', 426,
                    {'code': 'agent_update_required', 'required_revision': 'a' * 40},
                ),
            ]
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            with patch('simc_agent_consumer.agent_revision', return_value='b' * 40), patch(
                'simc_agent_consumer.agent_revision_contains', return_value=True,
            ), patch.object(consumer, '_self_update') as self_update:
                with self.assertRaisesRegex(APIError, 'ahead of the deployed control plane') as raised:
                    consumer.run(once=True)
            self.assertEqual(raised.exception.status, 426)
            self.assertEqual(raised.exception.details['code'], 'agent_ahead_of_control_plane')
            self_update.assert_not_called()

    def test_update_required_claim_commits_tracked_local_changes_then_merges_matching_control_plane_revision(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['repository_path'] = root
            values['enrollment_token'] = ''
            self.write_token(values, 'token-id.' + ('u' * 43))
            (Path(root) / '.git').mkdir()
            (Path(root) / 'simc_agent_consumer.py').write_text(
                "VERSION = '1.3.3'\n", encoding='utf-8',
            )
            transport = MagicMock()
            transport.json.side_effect = [
                {'success': True, 'heartbeat_interval_seconds': 20, 'lease_seconds': 60},
                None,
                APIError(
                    'Agent update required', 426,
                    {'code': 'agent_update_required', 'required_revision': 'b' * 40},
                ),
            ]
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)

            def git_result(command, **kwargs):
                stdout = ''
                if command[-3:] == ['config', '--get', 'remote.origin.url']:
                    stdout = 'https://github.com/LoRexxar/LMonitor.git\n'
                elif command[-2:] == ['branch', '--show-current']:
                    stdout = 'master\n'
                elif command[-3:] == ['status', '--porcelain', '--untracked-files=no']:
                    stdout = ' M simc_agent_consumer.py\n'
                elif command[-2:] == ['rev-parse', 'origin/master']:
                    stdout = ('b' * 40) + '\n'
                elif command[-4:] == ['merge-base', '--is-ancestor', 'b' * 40, 'b' * 40]:
                    stdout = ''
                return _command_output(stdout, kwargs)

            with patch('simc_agent_consumer.__file__', str(Path(root) / 'simc_agent_consumer.py')), patch(
                'simc_agent_consumer.agent_revision', return_value='b' * 40,
            ), patch(
                'simc_agent_consumer.subprocess.run', side_effect=git_result,
            ) as run_git, patch(
                'simc_agent_consumer.os.execv', side_effect=RuntimeError('reexec'),
            ) as execv:
                with self.assertRaisesRegex(RuntimeError, 'reexec'):
                    consumer.run(once=True)

            commands = [call.args[0] for call in run_git.call_args_list]
            self.assertIn(
                ['git', '-C', root, 'add', '--update'], commands,
            )
            self.assertIn(
                ['git', '-C', root, 'commit', '--message',
                 'chore(simc-agent): preserve local changes before automatic update'], commands,
            )
            self.assertIn(
                ['git', '-C', root, 'merge', '--no-edit', 'b' * 40], commands,
            )
            self.assertFalse(any('--include-untracked' in command for command in commands))
            self.assertFalse(any('reset' in command for command in commands))
            self.assertFalse(any('clean' in command for command in commands))
            execv.assert_called_once()

    def test_legacy_simc_revision_error_does_not_trigger_agent_maintenance_on_claim(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['simc_source_path'] = str(Path(root) / 'simc-source')
            values['enrollment_token'] = ''
            self.write_token(values, 'token-id.' + ('s' * 43))
            transport = MagicMock()
            transport.json.side_effect = [
                {'success': True, 'heartbeat_interval_seconds': 20, 'lease_seconds': 60},
                None,
                APIError(
                    'Agent SimC update required', 409,
                    {'code': 'simc_update_required', 'required_version': 'b' * 40},
                ),
            ]
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)

            with patch.object(
                consumer, '_maintain_simc_with_heartbeats', return_value=False,
            ) as maintain:
                with self.assertRaisesRegex(APIError, 'SimC update required'):
                    consumer.run(once=True)

            self.assertEqual(maintain.call_count, 0)
            maintain.assert_not_called()

    def test_self_update_still_refuses_an_untrusted_repository_before_forcing_reset(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            values['repository_path'] = root
            (Path(root) / '.git').mkdir()
            (Path(root) / 'simc_agent_consumer.py').write_text(
                "VERSION = '1.0.0'\n", encoding='utf-8',
            )
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            def git_result(command, **kwargs):
                stdout = 'https://example.invalid/untrusted.git\n' if command[-3:] == [
                    'config', '--get', 'remote.origin.url',
                ] else ''
                return _command_output(stdout, kwargs)

            with patch('simc_agent_consumer.__file__', str(Path(root) / 'simc_agent_consumer.py')), patch(
                'simc_agent_consumer.subprocess.run', side_effect=git_result,
            ) as run_git:
                with self.assertRaisesRegex(APIError, 'origin is not the trusted repository'):
                    consumer._self_update('1.1.0')

            commands = [call.args[0] for call in run_git.call_args_list]
            self.assertFalse(any(command[-2:] == ['reset', '--hard'] for command in commands))

    def test_existing_token_with_group_or_other_permissions_is_rejected(self):
        from simc_agent_consumer import AgentConfig, ConfigError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token_path = Path(values['token_path'])
            token_path.write_text('token-id.' + ('z' * 43), encoding='ascii')
            token_path.chmod(0o644)

            with self.assertRaisesRegex(ConfigError, 'permissions'):
                SimcAgentConsumer(AgentConfig.from_dict(values), MagicMock())

    def test_windows_token_save_does_not_require_posix_directory_or_fchmod(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            with patch('simc_agent_consumer._is_windows', return_value=True), \
                    patch('simc_agent_consumer.os.fchmod') as fchmod:
                consumer._save_token('token-id.' + ('w' * 43))

            self.assertEqual(Path(values['token_path']).read_text(encoding='ascii'), 'token-id.' + ('w' * 43))
            fchmod.assert_not_called()

    def test_windows_token_mode_bits_are_not_enforced(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token_path = Path(values['token_path'])
            token_path.write_text('token-id.' + ('w' * 43), encoding='ascii')
            token_path.chmod(0o644)

            with patch('simc_agent_consumer._is_windows', return_value=True):
                consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())

            self.assertTrue(consumer.agent_token)

    def test_execute_job_writes_isolated_input_runs_simc_and_uploads_report(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'token-id.' + ('z' * 43)
            self.write_token(values, token)
            config = AgentConfig.from_dict(values)
            transport = MagicMock()
            report = b'<html>ok</html>'
            transport.json.side_effect = [
                {
                    'object_key': 'simc_agent_results/simc_task_1_run_17.html',
                    'url': 'https://bucket.oss.example/signed', 'method': 'PUT',
                    'headers': {'Content-Type': 'text/html; charset=utf-8'},
                },
                {'run_id': 17, 'status': 'completed'},
            ]
            process = MagicMock()
            process.communicate.return_value = ('Player: A\nDPS=1234', '')
            process.returncode = 0
            job = {
                'run_id': 17, 'task_id': 9, 'sequence': 2,
                'lease_token': 'lease-secret',
                'input': 'warrior="A"\nhtml=simc_task_1_run_17.html',
                'input_hash': hashlib.sha256(
                    b'warrior="A"\nhtml=simc_task_1_run_17.html').hexdigest(),
                'output_filename': 'simc_task_1_run_17.html', 'timeout_seconds': 600, 'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }

            def create_report(*args, **kwargs):
                cwd = Path(kwargs['cwd'])
                (cwd / 'simc_task_1_run_17.html').write_text('<html>ok</html>', encoding='utf-8')
                return process

            with patch.dict(
                'simc_agent_consumer.os.environ',
                {'LANG': 'zh_CN.UTF-8', 'LC_ALL': 'zh_CN.UTF-8'}, clear=True,
            ), patch('simc_agent_consumer.subprocess.Popen', side_effect=create_report) as popen:
                consumer = SimcAgentConsumer(config, transport=transport)
                consumer.agent_token = token
                consumer.execute_job(job)

            self.assertEqual(popen.call_args.kwargs['env']['LANG'], 'zh_CN.UTF-8')
            self.assertEqual(popen.call_args.kwargs['env']['LC_ALL'], 'zh_CN.UTF-8')
            transport.put_bytes.assert_called_once_with(
                url='https://bucket.oss.example/signed', body=report,
                headers={'Content-Type': 'text/html; charset=utf-8'},
            )
            completion = transport.json.call_args_list[1].kwargs
            self.assertEqual(completion['path'], '/api/simc-agent/v1/jobs/17/complete/')
            self.assertEqual(completion['authorization'], 'Bearer ' + token)
            self.assertEqual(completion['payload']['status'], 'completed')
            self.assertEqual(completion['payload']['instance_id'], consumer.instance_id)
            self.assertEqual(completion['payload']['stdout'], 'Player: A\nDPS=1234')
            self.assertEqual(completion['payload']['report']['size'], len(report))

    def test_execute_job_rejects_ptr_binary_live_fallback_warning(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'token-id.' + ('p' * 43)
            self.write_token(values, token)
            process = MagicMock(returncode=0)
            process.communicate.return_value = (
                'SimulationCraft 1200-01',
                "SimulationCraft has not been built with PTR data. The 'ptr=' option is ignored.",
            )
            input_text = 'ptr=1\nwarrior="A"\nhtml=simc_task_1_run_18.html'
            job = {
                'run_id': 18, 'task_id': 9, 'sequence': 3,
                'lease_token': 'lease-secret', 'input': input_text,
                'input_hash': hashlib.sha256(input_text.encode()).hexdigest(),
                'output_filename': 'simc_task_1_run_18.html',
                'timeout_seconds': 600, 'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }

            def create_report(*args, **kwargs):
                (Path(kwargs['cwd']) / job['output_filename']).write_text('<html>live fallback</html>', encoding='utf-8')
                return process

            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.agent_token = token
            consumer._complete = MagicMock()
            with patch('simc_agent_consumer.subprocess.Popen', side_effect=create_report):
                consumer.execute_job(job)

            args = consumer._complete.call_args.args
            self.assertEqual(args[3], 'failed')
            self.assertIn('does not support PTR data', args[5])
            self.assertIsNone(args[6])

    def test_execute_job_keeps_lease_heartbeat_alive_through_upload_and_completion(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'token-id.' + ('h' * 43)
            self.write_token(values, token)
            process = MagicMock(returncode=0)
            process.communicate.return_value = ('Player: A\nDPS=1234', '')
            captured = {}

            class CapturingThread:
                def __init__(self, *, target, args, **kwargs):
                    captured['stop'] = args[1]
                    captured['joined'] = False

                def start(self):
                    return None

                def join(self, timeout=None):
                    captured['joined'] = True

            job = {
                'run_id': 17, 'task_id': 1, 'sequence': 1,
                'lease_token': 'lease-secret',
                'input': 'warrior="A"\nhtml=simc_task_1_run_17.html',
                'input_hash': hashlib.sha256(
                    b'warrior="A"\nhtml=simc_task_1_run_17.html').hexdigest(),
                'output_filename': 'simc_task_1_run_17.html',
                'timeout_seconds': 600,
                'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }

            def create_report(*args, **kwargs):
                (Path(kwargs['cwd']) / job['output_filename']).write_text(
                    '<html>ok</html>', encoding='utf-8',
                )
                return process

            observed = []
            consumer = SimcAgentConsumer(
                AgentConfig.from_dict(values), transport=MagicMock(),
            )
            consumer.agent_token = token
            consumer._upload_report = MagicMock(side_effect=lambda *args: (
                observed.append(captured['stop'].is_set()) or {
                    'object_key': 'simc_agent_results/simc_task_1_run_17.html',
                    'size': 15, 'sha256': 'a' * 64,
                }
            ))
            consumer._completion_json = MagicMock(side_effect=lambda *args: (
                observed.append(captured['stop'].is_set()) or True
            ))
            with patch('simc_agent_consumer.subprocess.Popen', side_effect=create_report), patch(
                'simc_agent_consumer.threading.Thread', CapturingThread,
            ):
                consumer.execute_job(job)

            self.assertEqual(observed, [False, False])
            self.assertTrue(captured['stop'].is_set())
            self.assertTrue(captured['joined'])

    def test_execute_job_uploads_report_directly_to_oss_and_completes_with_json_only(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'token-id.' + ('o' * 43)
            self.write_token(values, token)
            transport = MagicMock()
            transport.json.side_effect = [
                {
                    'object_key': 'simc_agent_results/simc_task_1_run_17.html',
                    'url': 'https://bucket.oss.example/signed',
                    'method': 'PUT',
                    'headers': {
                        'Content-Type': 'text/html; charset=utf-8',
                        'x-oss-meta-sha256': hashlib.sha256(b'<html>ok</html>').hexdigest(),
                    },
                },
                {'run_id': 17, 'status': 'completed', 'idempotent': False},
            ]
            process = MagicMock(returncode=0)
            process.communicate.return_value = ('Player: A\nDPS=1234', '')
            job = {
                'run_id': 17, 'task_id': 9, 'sequence': 2,
                'lease_token': 'lease-secret',
                'input': 'warrior="A"\nhtml=simc_task_1_run_17.html',
                'input_hash': hashlib.sha256(
                    b'warrior="A"\nhtml=simc_task_1_run_17.html').hexdigest(),
                'output_filename': 'simc_task_1_run_17.html',
                'timeout_seconds': 600,
                'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }

            def create_report(*args, **kwargs):
                (Path(kwargs['cwd']) / job['output_filename']).write_bytes(b'<html>ok</html>')
                return process

            with patch('simc_agent_consumer.subprocess.Popen', side_effect=create_report):
                consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
                consumer.agent_token = token
                consumer.execute_job(job)

            ticket = transport.json.call_args_list[0].kwargs
            self.assertEqual(ticket['path'], '/api/simc-agent/v1/jobs/17/report-upload/')
            self.assertEqual(ticket['payload']['size'], len(b'<html>ok</html>'))
            self.assertEqual(ticket['payload']['sha256'], hashlib.sha256(b'<html>ok</html>').hexdigest())
            transport.put_bytes.assert_called_once_with(
                url='https://bucket.oss.example/signed', body=b'<html>ok</html>',
                headers={
                    'Content-Type': 'text/html; charset=utf-8',
                    'x-oss-meta-sha256': hashlib.sha256(b'<html>ok</html>').hexdigest(),
                },
            )
            completion = transport.json.call_args_list[1].kwargs
            self.assertEqual(completion['path'], '/api/simc-agent/v1/jobs/17/complete/')
            self.assertEqual(completion['payload']['report']['object_key'],
                             'simc_agent_results/simc_task_1_run_17.html')
            self.assertEqual(completion['payload']['report']['size'], len(b'<html>ok</html>'))
            self.assertEqual(completion['payload']['report']['sha256'],
                             hashlib.sha256(b'<html>ok</html>').hexdigest())
            transport.multipart.assert_not_called()

    def test_failed_process_reports_failure_without_html(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            token = 'token-id.' + ('q' * 43)
            self.write_token(values, token)
            process = MagicMock(returncode=2)
            process.communicate.return_value = ('', 'simc failed')
            transport = MagicMock()
            with patch('simc_agent_consumer.subprocess.Popen', return_value=process):
                consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
                consumer.agent_token = token
                consumer.execute_job({
                    'run_id': 18, 'task_id': 9, 'sequence': 1,
                    'lease_token': 'lease', 'input': 'bad input',
                    'input_hash': hashlib.sha256(b'bad input').hexdigest(),
                    'output_filename': 'simc_task_1_run_18.html', 'timeout_seconds': 600, 'lease_expires_at': '2999-01-01T00:00:00+00:00',
                })
            completion = transport.json.call_args.kwargs
            self.assertEqual(completion['payload']['status'], 'failed')
            self.assertIn('simc failed', completion['payload']['stderr'])
            self.assertIsNone(completion['payload']['report'])

    def test_config_rejects_coercible_types_and_non_finite_numbers(self):
        from simc_agent_consumer import AgentConfig, ConfigError

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            for field, value in (
                ('allow_insecure_http', 'false'), ('server_url', 1),
                ('poll_interval_seconds', True), ('request_timeout_seconds', float('inf')),
                ('max_run_seconds', '10'),
            ):
                with self.subTest(field=field), self.assertRaises(ConfigError):
                    AgentConfig.from_dict({**values, field: value})

    def test_token_symlink_is_rejected_without_touching_target(self):
        from simc_agent_consumer import AgentConfig, ConfigError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            target = Path(root) / 'target'
            target.write_text('keep', encoding='ascii')
            Path(values['token_path']).symlink_to(target)
            with self.assertRaises(ConfigError):
                SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            self.assertEqual(target.read_text(encoding='ascii'), 'keep')

    def test_redirect_handler_never_constructs_followup_request(self):
        from simc_agent_consumer import _NoRedirectHandler

        handler = _NoRedirectHandler()
        request = MagicMock()
        self.assertIsNone(handler.redirect_request(
            request, None, 302, 'Found', {}, 'http://other.example/stolen'))

    def test_oss_put_rejects_unsafe_url_and_sensitive_headers(self):
        from simc_agent_consumer import APIError, HTTPTransport

        transport = HTTPTransport('https://control.example', 1)
        with self.assertRaises(APIError):
            transport.put_bytes(url='http://bucket.example/signed', body=b'x', headers={})
        with self.assertRaises(APIError):
            transport.put_bytes(url='https://bucket.example/signed', body=b'x',
                                headers={'Authorization': 'secret'})
        for url in ('https://bucket.example/signed#fragment', 'https://127.0.0.1/signed'):
            with self.subTest(url=url), self.assertRaises(APIError):
                transport.put_bytes(url=url, body=b'x', headers={})
        for header in ('Host', 'Content-Length', 'Transfer-Encoding', 'Connection'):
            with self.subTest(header=header), self.assertRaises(APIError):
                transport.put_bytes(url='https://bucket.example/signed', body=b'x',
                                    headers={header: 'unsafe'})

    def test_completion_log_tail_is_bounded_by_utf8_bytes(self):
        from simc_agent_consumer import COMPLETION_TEXT_MAX_BYTES, _utf8_tail

        value = _utf8_tail('前' * COMPLETION_TEXT_MAX_BYTES, COMPLETION_TEXT_MAX_BYTES)
        self.assertLessEqual(len(value.encode('utf-8')), COMPLETION_TEXT_MAX_BYTES)
        self.assertTrue(value)

    def test_invalid_hash_and_popen_error_report_failed_completion(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            transport = MagicMock()
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            base = {
                'run_id': 20, 'lease_token': 'lease', 'input': 'input',
                'output_filename': 'simc_task_1_run_20.html', 'timeout_seconds': 10,
                'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }
            consumer.execute_job({**base, 'input_hash': 'A' * 64})
            self.assertIn('input_hash', transport.json.call_args.kwargs['payload']['stderr'])
            transport.reset_mock()
            with patch('simc_agent_consumer.subprocess.Popen', side_effect=OSError('cannot spawn')):
                consumer.execute_job({**base, 'input_hash': hashlib.sha256(b'input').hexdigest()})
            completion = transport.json.call_args.kwargs
            self.assertEqual(completion['payload']['status'], 'failed')
            self.assertIn('cannot spawn', completion['payload']['stderr'])

    def test_claim_timeout_is_capped_and_strictly_validated(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = {**self.config(root), 'max_run_seconds': 7}
            self.write_token(values, 'token')
            process = MagicMock(returncode=2)
            process.communicate.return_value = (b'', b'failed')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            job = {
                'run_id': 21, 'lease_token': 'lease', 'input': 'input',
                'input_hash': hashlib.sha256(b'input').hexdigest(),
                'output_filename': 'simc_task_1_run_21.html', 'timeout_seconds': 99,
                'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }
            with patch('simc_agent_consumer.subprocess.Popen', return_value=process):
                consumer.execute_job(job)
            self.assertEqual(process.communicate.call_args.kwargs['timeout'], 7)
            consumer.transport.reset_mock()
            consumer.execute_job({**job, 'timeout_seconds': True})
            self.assertIn('positive finite number',
                          consumer.transport.json.call_args.kwargs['payload']['stderr'])

    def test_completion_retries_with_one_fixed_completion_id(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            transport = MagicMock()
            transport.json.side_effect = [APIError('temporary'), APIError('temporary'), {}]
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            with patch.object(consumer.stop_event, 'wait', return_value=False):
                consumer._complete(22, 'lease', 'fixed-id', 'failed', '', 'error', None, None)
            self.assertEqual(transport.json.call_count, 3)
            self.assertEqual({call.kwargs['payload']['completion_id']
                              for call in transport.json.call_args_list}, {'fixed-id'})

    def test_cancelled_completion_response_from_http_is_terminal(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from simc_agent_consumer import AgentConfig, HTTPTransport, RunCancelled, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            transport = HTTPTransport('https://control.example', 1)
            values = self.config(root)
            self.write_token(values, 'token')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            for details in ({'error': 'Run was cancelled'},
                            {'code': 'run_cancelled', 'error': '任务已取消'}):
                with self.subTest(details=details):
                    error = HTTPError('https://control.example', 409, 'Conflict', {},
                                      BytesIO(json.dumps(details).encode()))
                    with patch.object(transport._opener, 'open', side_effect=error) as request:
                        with self.assertRaises(RunCancelled):
                            consumer._completion_json(82708, {})
                    request.assert_called_once()

    def test_cancelled_fresh_result_does_not_create_outbox(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        for stage in ('report-upload', 'complete'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as root:
                transport = MagicMock()
                transport.json.side_effect = APIError(
                    'control plane returned HTTP 409: Run was cancelled', 409,
                    {'error': 'Run was cancelled'},
                )
                values = self.config(root)
                self.write_token(values, 'token')
                consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
                if stage == 'complete':
                    consumer._upload_report = MagicMock(return_value={
                        'object_key': 'simc_agent_results/report.html', 'size': 16, 'sha256': 'a' * 64,
                    })
                consumer._complete(82708, 'lease', 'a' * 32, 'completed', 'DPS=1', '',
                                   b'<html>ok</html>', 'report.html')

                self.assertFalse(consumer.completion_outbox_path.exists())
                transport.json.assert_called_once()
                self.assertTrue(transport.json.call_args.kwargs['path'].endswith(f'/{stage}/'))
                transport.put_bytes.assert_not_called()

    def test_cancelled_outbox_is_removed_and_other_records_continue(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        for stage in ('report-upload', 'complete'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as root:
                values = self.config(root)
                self.write_token(values, 'token')
                consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
                metadata = {
                    'lease_token': 'lease', 'instance_id': consumer.instance_id,
                    'completion_id': 'a' * 32, 'status': 'completed',
                    'stdout': 'DPS=1', 'stderr': '',
                    'report': None if stage == 'report-upload' else {
                        'object_key': 'simc_agent_results/report.html', 'size': 16, 'sha256': 'a' * 64,
                    },
                }
                consumer._save_completion_outbox(82708, metadata, 'report.html', b'<html>ok</html>')
                consumer._save_completion_outbox(82709, {
                    **metadata, 'completion_id': 'b' * 32, 'status': 'failed', 'report': None,
                })
                transport = MagicMock()
                transport.json.side_effect = [
                    APIError('Run was cancelled', 409, {'error': 'Run was cancelled'}), {},
                ]
                recovered = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)

                with self.assertLogs('lmonitor.simc_agent', level='INFO') as logs:
                    self.assertTrue(recovered.flush_completion_outbox())
                self.assertTrue(any('82708 已取消' in line for line in logs.output))
                self.assertEqual(list(recovered.completion_outbox_path.glob('*.json')), [])
                self.assertEqual(transport.json.call_count, 2)
                self.assertTrue(transport.json.call_args_list[0].kwargs['path'].endswith(f'/{stage}/'))
                transport.put_bytes.assert_not_called()
                transport.reset_mock()
                self.assertTrue(recovered.flush_completion_outbox())
                transport.json.assert_not_called()

    def test_unconfirmed_cancellation_keeps_outbox_unchanged(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        for status, details in (
            (409, {'error': 'Lease conflict'}),
            (409, {'error': 'Run is not running'}),
            (409, {'error': 'Panel purge is in progress'}),
            (409, {}),
            (401, {'error': 'Run was cancelled', 'code': 'run_cancelled'}),
            (403, {'error': 'Forbidden'}),
            (404, {'error': 'Run not found'}),
            (422, {'error': 'Invalid report'}),
            (503, {'error': 'Run was cancelled', 'code': 'run_cancelled'}),
            (None, {}),
        ):
            with self.subTest(status=status, details=details), tempfile.TemporaryDirectory() as root:
                transport = MagicMock()
                transport.json.side_effect = APIError('Run was cancelled', status, details)
                values = self.config(root)
                self.write_token(values, 'token')
                consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
                consumer._save_completion_outbox(82708, {
                    'lease_token': 'lease', 'instance_id': consumer.instance_id,
                    'completion_id': 'a' * 32, 'status': 'failed',
                    'stdout': '', 'stderr': 'error', 'report': None,
                })
                entry = next(consumer.completion_outbox_path.glob('*.json'))
                original = entry.read_bytes()
                with patch.object(consumer.stop_event, 'wait', return_value=False):
                    self.assertFalse(consumer.flush_completion_outbox())
                self.assertEqual(entry.read_bytes(), original)
                self.assertEqual(transport.json.call_count, 1 if status and status < 500 else 3)

    def test_oss_error_cannot_confirm_run_cancellation(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            transport = MagicMock()
            transport.json.return_value = {
                'object_key': 'simc_agent_results/report.html', 'method': 'PUT',
                'url': 'https://bucket.example/signed', 'headers': {},
            }
            transport.put_bytes.side_effect = APIError(
                'Run was cancelled', 409, {'code': 'run_cancelled'},
            )
            values = self.config(root)
            self.write_token(values, 'token')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            with patch.object(consumer.stop_event, 'wait', return_value=False):
                descriptor = consumer._upload_report(82708, 'lease', b'<html>ok</html>', 'report.html')
            self.assertEqual(descriptor['object_key'], 'simc_agent_results/report.html')
            self.assertEqual(transport.put_bytes.call_count, 3)

    def test_cancellation_after_uncertain_oss_put_stops_completion(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            transport = MagicMock()
            transport.json.side_effect = [
                {'object_key': 'simc_agent_results/report.html', 'method': 'PUT',
                 'url': 'https://bucket.example/signed', 'headers': {}},
                APIError('Run was cancelled', 409, {'code': 'run_cancelled'}),
            ]
            transport.put_bytes.side_effect = APIError('response lost')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            with patch.object(consumer.stop_event, 'wait', return_value=False):
                consumer._complete(82708, 'lease', 'a' * 32, 'completed', 'DPS=1', '',
                                   b'<html>ok</html>', 'report.html')
            self.assertFalse(consumer.completion_outbox_path.exists())
            self.assertEqual(transport.json.call_count, 2)
            self.assertTrue(all(call.kwargs['path'].endswith('/report-upload/')
                                for call in transport.json.call_args_list))
            transport.put_bytes.assert_called_once()

    def test_completion_defers_to_outbox_after_three_transient_failures(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            transport = MagicMock()
            transport.json.side_effect = [
                APIError('gateway timeout'), APIError('gateway timeout'),
                APIError('gateway timeout'),
            ]
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)

            with patch.object(consumer.stop_event, 'wait', return_value=False):
                consumer._complete(22, 'lease', 'a' * 32, 'failed', '', 'error', None, None)

            self.assertEqual(transport.json.call_count, 3)
            self.assertEqual(len(list(consumer.completion_outbox_path.glob('*.json'))), 1)
            self.assertEqual({call.kwargs['payload']['completion_id']
                              for call in transport.json.call_args_list}, {'a' * 32})

    def test_completion_outbox_persists_after_three_transient_failures_and_flushes_on_next_consumer(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            first_transport = MagicMock()
            first_transport.json.side_effect = APIError('network unavailable')
            first = SimcAgentConsumer(AgentConfig.from_dict(values), transport=first_transport)

            with patch.object(first.stop_event, 'wait', return_value=False):
                first._complete(22, 'lease', 'f' * 32, 'failed', '', 'simc failed', None, None)

            self.assertEqual(first_transport.json.call_count, 3)
            outbox = first.completion_outbox_path
            self.assertEqual(len(list(outbox.glob('*.json'))), 1)

            recovered_transport = MagicMock()
            recovered_transport.json.side_effect = APIError('still offline')
            recovered = SimcAgentConsumer(AgentConfig.from_dict(values), transport=recovered_transport)
            self.assertFalse(recovered.flush_completion_outbox())
            self.assertEqual(len(list(outbox.glob('*.json'))), 1)

            recovered_transport.json.side_effect = None
            self.assertTrue(recovered.flush_completion_outbox())
            self.assertEqual(recovered_transport.json.call_count, 4)
            payload = recovered_transport.json.call_args.kwargs['payload']
            self.assertEqual(payload['completion_id'], 'f' * 32)
            self.assertEqual(payload['status'], 'failed')
            self.assertEqual(len(list(outbox.glob('*.json'))), 0)

    def test_completion_outbox_discards_entry_when_report_upload_confirms_run_completed(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer._save_completion_outbox(
                23,
                {'lease_token': 'lease', 'instance_id': consumer.instance_id,
                 'completion_id': 'd' * 32, 'status': 'completed',
                 'stdout': 'DPS=1', 'stderr': '', 'report': None},
                report_name='simc_task_1_run_23.html', report_bytes=b'<html>report</html>',
            )
            with patch.object(consumer, '_upload_report', return_value=None) as upload:
                self.assertTrue(consumer.flush_completion_outbox())

            upload.assert_called_once()
            self.assertEqual(len(list(consumer.completion_outbox_path.glob('*.json'))), 0)
            consumer.transport.json.assert_not_called()

    def test_completion_outbox_persists_report_when_upload_is_unavailable(self):
        from simc_agent_consumer import APIError, AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            with patch.object(consumer, '_upload_report', side_effect=APIError('offline')):
                consumer._complete(
                    23, 'lease', 'e' * 32, 'completed', 'DPS=1', '',
                    b'<html>report</html>', 'simc_task_1_run_23.html',
                )

            entry = next(consumer.completion_outbox_path.glob('*.json'))
            persisted = json.loads(entry.read_text(encoding='utf-8'))
            self.assertEqual(persisted['metadata']['status'], 'completed')
            self.assertIsNone(persisted['metadata']['report'])
            self.assertEqual(persisted['report_name'], 'simc_task_1_run_23.html')
            self.assertEqual(persisted['report_bytes'], 'PGh0bWw+cmVwb3J0PC9odG1sPg==')

    def test_uncertain_success_completion_never_falls_back_to_failed_terminal_state(self):
        from simc_agent_consumer import AgentConfig, APIError, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            Path(values['token_path']).write_text('token', encoding='ascii')
            os.chmod(values['token_path'], 0o600)
            transport = MagicMock()
            transport.json.side_effect = APIError('completion response lost')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            with patch.object(consumer, '_upload_report', return_value={
                    'object_key': 'simc_agent_results/simc_task_1_run_22.html',
                    'size': 16, 'sha256': 'a' * 64,
                 }), patch.object(consumer.stop_event, 'wait', return_value=False):
                consumer._complete(
                    22, 'lease', 'b' * 32, 'completed', 'Player: A\nDPS=1234', '',
                    b'<html>ok</html>', 'simc_task_1_run_22.html',
                )
            completion_calls = [
                call for call in transport.json.call_args_list
                if call.kwargs['path'].endswith('/complete/')
            ]
            self.assertEqual(len(completion_calls), 3)
            self.assertTrue(all(
                call.kwargs['payload']['status'] == 'completed'
                for call in completion_calls
            ))
            self.assertEqual(len(list(consumer.completion_outbox_path.glob('*.json'))), 1)

    def test_oversized_report_is_rejected_before_reading_file(self):
        from simc_agent_consumer import AgentConfig, MAX_REPORT_BYTES, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            transport = MagicMock()
            process = MagicMock(returncode=0)
            process.communicate.return_value = (b'', b'')
            job = {
                'run_id': 24, 'lease_token': 'lease',
                'input': 'html=simc_task_1_run_24.html',
                'input_hash': hashlib.sha256(
                    b'html=simc_task_1_run_24.html').hexdigest(),
                'output_filename': 'simc_task_1_run_24.html',
                'timeout_seconds': 10,
                'lease_expires_at': '2999-01-01T00:00:00+00:00',
            }

            def create_sparse_report(*args, **kwargs):
                report = Path(kwargs['cwd']) / job['output_filename']
                with report.open('wb') as handle:
                    handle.truncate(MAX_REPORT_BYTES + 1)
                return process

            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=transport)
            with patch('simc_agent_consumer.subprocess.Popen', side_effect=create_sparse_report), \
                    patch.object(Path, 'read_bytes', side_effect=AssertionError('must not read')):
                consumer.execute_job(job)

            completion = transport.json.call_args.kwargs
            self.assertEqual(completion['payload']['status'], 'failed')
            self.assertIsNone(completion['payload']['report'])
            self.assertIn('20 MiB', completion['payload']['stderr'])

    def test_windows_launcher_supervises_unexpected_agent_exit(self):
        launcher = Path(__file__).resolve().parents[2] / 'scripts' / 'start-simc-agent.ps1'
        source = launcher.read_text(encoding='utf-8')

        self.assertIn('while ($true)', source)
        self.assertIn('$exitCode = $LASTEXITCODE', source)
        self.assertIn('if ($Once -or $exitCode -eq 0)', source)
        self.assertIn('Start-Sleep -Seconds 5', source)

    def test_lease_deadline_terminates_process(self):
        from simc_agent_consumer import AgentConfig, SimcAgentConsumer

        with tempfile.TemporaryDirectory() as root:
            values = self.config(root)
            self.write_token(values, 'token')
            consumer = SimcAgentConsumer(AgentConfig.from_dict(values), transport=MagicMock())
            consumer.lease_seconds = 0.01
            process = MagicMock()
            process.poll.return_value = None
            process.wait.return_value = 0
            stopped, lost = __import__('threading').Event(), __import__('threading').Event()
            consumer._lease_heartbeat_loop(
                {'run_id': 23, 'lease_token': 'lease'}, stopped, lost, process,
                __import__('time').monotonic() + 0.01)
            self.assertTrue(lost.is_set())
            process.terminate.assert_called_once_with()
