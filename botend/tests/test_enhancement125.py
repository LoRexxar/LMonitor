"""沿用单方案隔离库，模拟专用节点凭据，不启动外部进程。"""
from hashlib import sha256
from types import SimpleNamespace
from threading import RLock
from unittest.mock import Mock, patch

from django.db import transaction
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from django.urls import reverse

from botend.models import SimcAgent
from botend.services.simc_scene_selection import identity as default_identity
from botend.services import (simc_enhancement125 as special, simc_reference_rankings as ranks,
    simc_run_control as runs, simc_scheme_publication as publication, simc_schemes as service,
    simc_warlock9 as warlock)
from simc_patches.variants.enhancement125 import agent as launcher, variant as v
from . import test_reference_schemes as fixtures


class RevisionTests(SimpleTestCase):
    def test_checkout_differs_from_upstream(self):
        for cls, expected in [(launcher.PinnedAgent, 'e'*40), (launcher.SimcAgentConsumer, 'a'*40)]:
            consumer = object.__new__(cls)
            consumer.config = SimpleNamespace(host_identifier=v.HOST, auto_update=False, auto_update_simc=False,
                simc_path='unused', name='test', platform='linux', backend_identifier='', max_concurrent_runs=1)
            consumer.instance_id = 'test'
            consumer.agent_token = 'test'
            consumer.transport = Mock()
            consumer.transport.json.return_value = {'heartbeat_interval_seconds': 30}
            consumer._binary_identity_lock = RLock()
            consumer._binary_identity_diagnostics = {}
            consumer._probe_binary_identity = Mock(return_value=dict(native_patchset_sha256=v.PATCH,
                scene_binary=dict(binary_sha256=v.BINARY, binary_revision=v.REV,
                                  ptr_dbc_build=v.BUILD, binary_identity_status='ok')))
            with patch.object(launcher, 'agent_revision', return_value='e'*40), \
                    patch('simc_agent_consumer.agent_upstream_revision', return_value='a'*40):
                consumer.register()
                consumer.heartbeat()
                consumer.claim()
            self.assertEqual([call.kwargs['payload']['agent_revision']
                              for call in consumer.transport.json.call_args_list], [expected]*3)


class EngineTests(TestCase):
    setUp = fixtures.SchemeTests.setUp
    create = fixtures.SchemeTests.create
    complete = fixtures.SchemeTests.complete

    def test_launcher_refuses_unverified_engine(self):
        consumer = object.__new__(launcher.PinnedAgent)
        consumer.config = SimpleNamespace(host_identifier=v.HOST, auto_update=False, auto_update_simc=False)
        report = dict(capabilities=self.node().capabilities)
        with patch.object(launcher, 'agent_revision', return_value=''):
            self.assertRaises(launcher.ConfigError, consumer._reported_revision)
        with patch.object(launcher.SimcAgentConsumer, '_report', return_value=report):
            self.assertEqual(consumer._report(), report)
            report['capabilities']['native_patchset_sha256'] = service.release.PATCH
            self.assertRaises(launcher.ConfigError, consumer._report)
        self.assertRaises(launcher.ConfigError, consumer._maintain_simc, force=True)
        self.assertRaises(launcher.ConfigError, consumer._self_update)

    def node(self):
        return SimcAgent.objects.create(backend=self.old.config.backend, host_identifier=v.HOST,
            binary_available=True, current_version=v.REV, status='online', last_seen_at=timezone.now(),
            task_scope=SimcAgent.TASK_SCOPE_BENCHMARK_ONLY, capabilities={
                'native_patchset_sha256': v.PATCH, 'scene_binary': dict(binary_revision=v.REV,
                binary_sha256=v.BINARY, binary_identity_status='ok', ptr_dbc_build=v.BUILD)})

    @patch.object(v, 'PARENT', 'a'*64)
    @patch.object(special, 'SPEC', 'warrior_fury')
    def test_channel_receipt_ranking_and_offline_rollback(self):
        slot = self.create(self.old).slots.get(scene=self.old.scenario)
        old = slot.current.scheme_trial
        default = self.agent
        self.agent = self.node()
        data = dict(self.data, channel=special.KEY)
        self.assertFalse(special.eligible(slot))
        with self.assertRaises(ValueError):
            service.preview(slot, self.user, data)
        with patch.dict(special.CODES, {(1, 300): sha256(self.old.talent.talent.encode()).hexdigest()}):
            plan = service.preview(slot, self.user, data)
            self.engine = plan['engine']
            self.assertEqual(self.engine['parent'], self.old.pk)
            data['token'] = plan['token']
            self.assertRaises(ValueError, service.submit, slot, self.user, dict(data, channel=''))
            trial = service.submit(slot, self.user, data)
            self.assertEqual(trial, service.submit(slot, self.user, data))
            task = trial.result.task
            self.assertEqual(runs._discover_claim_task_id(self.agent, timezone.now()), task.pk)
            self.assertTrue(special.eligible(slot))
            with patch.dict(special.CODES, {(1, 300): '0'*64}):
                self.assertFalse(special.eligible(slot))
            with patch.object(runs, 'authenticate_bearer', return_value=default), patch.object(runs, '_check_agent_ready'):
                with self.assertRaises(runs._ConditionalIncompatible):
                    runs._claim_task(task.pk, default, '', '')
                with patch.object(runs, '_configured_agent_revision', return_value=''):
                    self.assertIsNone(runs.claim_run({'instance_id': 'default'}, ''))
            with transaction.atomic(), patch.object(runs, 'authenticate_bearer', return_value=self.agent), \
                    patch.object(runs, '_check_agent_ready'):
                job = runs._claim_task(task.pk, self.agent, '', 'dedicated')
                self.assertEqual(job['scene_sha256'], v.BINARY)
                self.assertEqual(job['task_id'], task.pk)
                self.assertTrue(task.simulation_runs.get().resource_manifest['scene_strict'])
                transaction.set_rollback(True)
            self.complete(trial.result)
            run = task.simulation_runs.get()
            run.lease_token_hash = 'a'*64
            run.save()
            task.artifacts.update(file_path=publication.storage.object_key_for_run(run))
            self.agent.is_active = False
            self.agent.save()
            self.assertRaises(ValueError, service.preview, slot, self.user, data)
            with self.assertRaises(ValueError):
                publication.decide(slot, self.user, trial.pk, 'adopt', 0, '缺少可比组')
            with patch.object(warlock, 'published', return_value=dict(
                    prior=(v.REV, v.PARENT, v.BUILD), others=[self.old.pk])), \
                    patch.object(warlock, 'local_filter', return_value=warlock.Q(pk__in=[])):
                publication.decide(slot, self.user, trial.pk, 'adopt', 0, '验证')
            slot.refresh_from_db()
            self.assertEqual(slot.current_id, trial.result_id)
            trial.refresh_from_db()
            self.assertTrue(trial.published)
            self.assertContains(self.client.get(reverse('simc_scheme', args=[slot.scheme_id])
                + '?slot=' + str(slot.pk)), 'value="enhancement125" selected')
            parent = (v.REV, v.PARENT, v.BUILD)
            state = dict(prior=parent, current=(v.REV, warlock.BINARY, v.BUILD),
                         rows={'0': {'id': 999}}, others=[self.old.pk, 998])
            def row(pk, rev):
                return SimpleNamespace(pk=pk, recommended=True, revision=rev)
            candidate = row(trial.result_id, (v.REV, v.BINARY, v.BUILD))
            with patch.object(warlock, 'published', return_value=state), \
                    patch.object(warlock, 'local_filter', return_value=warlock.Q(pk__in=[])):
                groups = ranks._comparable_groups([row(998, parent), row(999, state['current']),
                    candidate, row(997, candidate.revision), row(996, (v.REV, 'x'*64, v.BUILD))])
                self.assertEqual(sorted(len(g) for g in groups), [1, 3])
                self.assertTrue(candidate.frequency_estimate)
                params, visible = ranks._scene_rows(self.config.settings, self.old.scenario)
                self.assertEqual([row.pk for row in visible], [trial.result_id])
                self.assertTrue(visible[0].frequency_estimate)
                self.assertTrue(ranks._ranked_entries(visible)[0]['frequency_estimate'])
                detail = ranks.configuration_results(self.config, trial.result.profile_id,
                    trial.result.talent_id, trial.result.apl_id)
                self.assertTrue(detail[0]['frequency_estimate'])
                self.assertFalse(special.approved([candidate], dict(state, others=[])))
                run.result_summary = dict(run.result_summary, scene_sha256=v.PARENT)
                run.save()
                self.assertFalse(special.approved([candidate], state))
            publication.decide(slot, self.user, old.pk, 'rollback', 1, '恢复原版')
            slot.refresh_from_db()
            self.assertEqual(slot.current_id, self.old.pk)
            self.assertFalse(special.approved([candidate], state))

    def test_dedicated_node_does_not_receive_unrelated_work(self):
        node = self.node()
        task = self.other.task
        task.current_status = 0
        task.save()
        self.assertIsNone(runs._discover_claim_task_id(node, timezone.now()))
        with patch.object(special.scenes, 'talent_version', return_value=SimpleNamespace(current_build=v.BUILD)):
            # 走未打桩的原始查询，专用主机即使错误报告父二进制也不参与普通选择。
            node.capabilities['scene_binary']['binary_sha256'] = 'a'*64
            node.save()
            with self.assertRaises(ValueError):
                default_identity(self.config)
            self.assertFalse(special.scenes.matches_agent(node, dict(agent=node.pk, revision=v.REV,
                sha256=v.BINARY, patch=v.PATCH, ptr=True, build=v.BUILD)))
        node.capabilities = {}
        with patch.object(runs, 'authenticate_bearer', return_value=node), patch.object(runs, '_check_agent_ready'):
            with self.assertRaises(runs._ReservedTask):
                runs._claim_task(task.pk, node, '', '')
