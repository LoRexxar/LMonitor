from copy import deepcopy
from datetime import timedelta
import importlib
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.db import connection
from django.db.models import QuerySet
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botend.models import (PtrAtlasBuild, PtrAtlasDungeon, PtrAtlasSample, PtrMplusFight, SeasonMeta,
                           SpecDungeonRanking, SpecRaidRanking, WclCollectionCycle, WclCombatantDocument,
                           WclCombatantFact, WclCombatantSnapshot, WclConsumableObservation)
from botend.services import wcl_combatant_store as store
from botend.services import wcl_document_pack as pack


def event(actor=1, fight=11):
    return dict(sourceID=actor, specID=251, fight=fight, type='combatantinfo', timestamp=42,
                source=dict(id=actor, name=f'Player{actor}', server='Realm', type='Player', unused='x'),
                gear=[{'id': 123, 'gems': [{'id': 77}], 'unknown': [1, 2]}],
                talentTree=[{'id': 456, 'rank': 2, 'extra': {'x': True}}],
                race='Human', critMelee=-1, critSpell=8, critRanged=9,
                hasteMelee=0, hasteSpell=4, hasteRanged=5, mastery=6,
                versatilityDamageDone=-2, versatility=3, versa=4,
                unused=[{'large': 'transport-only'}])


class CompactStoreTests(TestCase):
    def models(self):
        from botend.models import WclCombatantDocument, WclCombatantFact
        return WclCombatantDocument, WclCombatantFact

    def test_projection_is_lossless_for_consumers_and_independent(self):
        from botend.services.wcl_combatant_snapshot import combatant_stats
        raw = event()
        projected = store.canonical_event(raw)
        self.assertEqual(combatant_stats(projected), combatant_stats(raw))
        self.assertEqual(projected['gear'], raw['gear'])
        self.assertEqual(projected['talentTree'], raw['talentTree'])
        self.assertEqual(projected['source'], {k: raw['source'][k] for k in ('id', 'name', 'server')})
        self.assertNotIn('timestamp', projected)
        self.assertNotIn('fight', projected)
        projected['gear'][0]['gems'].clear()
        self.assertEqual(raw['gear'][0]['gems'], [{'id': 77}])
        self.assertEqual(store.canonical_event({'sourceID': 1}), {'sourceID': 1})

    def test_bulk_dedup_all_actors_and_immutable_replay(self):
        Document, Fact = self.models()
        raw = [event(i) for i in range(1, 31)]
        old = timezone.now() - timedelta(days=2)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(store.persist_events('Report', {11: raw}, fetched_at=old), 30)
        self.assertLess(len(queries), 25)
        self.assertEqual(Document.objects.count(), 2)
        self.assertEqual(Fact.objects.count(), 30)
        self.assertEqual(WclCombatantSnapshot.objects.count(), 0)
        with CaptureQueriesContext(connection) as replay_queries:
            self.assertEqual(store.persist_events('Report', {11: raw}), 0)
        self.assertFalse([q for q in replay_queries if q['sql'].lstrip().upper().startswith(
            ('INSERT ', 'UPDATE ', 'DELETE '))])
        self.assertEqual(set(Fact.objects.values_list('fetched_at', flat=True)), {old})
        facts = store.load_facts([dict(report_code='Report', fight_id=11)])
        self.assertEqual(facts[('Report', 11)], [store.canonical_event(x) for x in raw])
        self.assertEqual(store.fact_revision(), (None, Fact.objects.order_by('-pk').first().pk))
        row = Fact.objects.first()
        self.assertNotIn('gear', row.identity_json)
        self.assertNotIn('unused', row.attributes_json)
        with self.assertRaises(ProtectedError):
            row.gear_document.delete()
        changed = deepcopy(raw)
        changed[-1]['mastery'] = 987
        with self.assertRaises(ValueError):
            store.persist_events('Report', {11: changed, 12: [event(1, 12)]})
        self.assertFalse(Fact.objects.filter(fight_id=12).exists())
        self.assertEqual(Document.objects.count(), 2)

    def test_legacy_equivalence_cutoff_merge_and_conflict(self):
        Document, Fact = self.models()
        old = timezone.now() - timedelta(days=2)
        cutoff = old + timedelta(hours=1)
        raw = event()
        WclCombatantSnapshot.objects.create(report_code='Report', fight_id=11, actor_id=1,
                                           payload_json=raw, fetched_at=old)
        records = [dict(report_code='Report', fight_id=11)]
        before = store.load_facts(records, fetched_before=cutoff)
        self.assertEqual(store.persist_events('Report', {11: [raw, event(2)]}), 2)
        self.assertEqual(Fact.objects.get(actor_id=1).fetched_at, old)
        self.assertEqual(store.load_facts(records, fetched_before=cutoff), before)
        self.assertEqual(len(store.load_facts(records)[('Report', 11)]), 2)
        self.assertFalse(store.load_facts(records, fetched_before=old - timedelta(seconds=1)))
        # New wins, even if a legacy row is subsequently corrupted.
        legacy = WclCombatantSnapshot.objects.get()
        legacy.payload_json = {**raw, 'mastery': 99}
        legacy.save(update_fields=['payload_json'])
        self.assertEqual(store.load_facts(records)[('Report', 11)][0]['mastery'], raw['mastery'])
        with self.assertRaises(ValueError):
            store.persist_events('Report', {11: [raw]})

    def test_empty_missing_and_namespaced_documents(self):
        Document, Fact = self.models()
        raw = event()
        raw['gear'] = []
        raw['talentTree'] = []
        store.persist_events('Report', {11: [raw]})
        self.assertEqual(Document.objects.count(), 2)
        self.assertEqual(set(Document.objects.values_list('kind', flat=True)), {'gear', 'talents'})
        row = event(2)
        del row['gear']
        del row['talentTree']
        store.persist_events('Report', {11: [row]})
        loaded = store.load_facts([dict(report_code='Report', fight_id=11)])[('Report', 11)]
        self.assertEqual(loaded[0]['gear'], [])
        self.assertNotIn('gear', loaded[1])
        self.assertIsNone(Fact.objects.get(actor_id=2).gear_document_id)

    def test_legacy_conflict_rolls_back_and_kind_hashes_are_stable(self):
        Document, Fact = self.models()
        raw = event()
        WclCombatantSnapshot.objects.create(report_code='Report', fight_id=11, actor_id=1,
                                           payload_json={**raw, 'race': 'Orc'})
        with self.assertRaises(ValueError):
            store.persist_events('Report', {11: [event(2), raw]})
        self.assertFalse(Fact.objects.exists())
        self.assertFalse(Document.objects.exists())

    def test_multiple_batches_preserve_all_fights_actors_and_reuse_documents(self):
        Document, Fact = self.models()
        by_fight = {fight: [event(actor, fight) for actor in range(70, 0, -1)]
                    for fight in (11, 12, 13)}
        self.assertEqual(store.persist_events('Report', by_fight), 210)
        self.assertEqual(Document.objects.count(), 2)
        self.assertEqual(Fact.objects.count(), 210)
        records = [dict(report_code='Report', fight_id=fight) for fight in by_fight]
        got = store.load_facts(records + records)
        self.assertEqual(set(got), {('Report', fight) for fight in by_fight})
        for fight in by_fight:
            self.assertEqual(got[('Report', fight)],
                             [store.canonical_event(event(actor, fight)) for actor in range(1, 71)])

    def test_compact_reads_skip_covered_legacy_payloads_and_raw_only_replay(self):
        Document, Fact = self.models()
        raw = event()
        WclCombatantSnapshot.objects.create(report_code='Report', fight_id=11, actor_id=1,
                                           payload_json=raw)
        store.persist_events('Report', {11: [raw]})
        original_hash = Fact.objects.get().source_hash
        self.assertEqual(store.persist_events('Report', {11: [{**raw, 'timestamp': 999}]}), 0)
        self.assertEqual(Fact.objects.get().source_hash, original_hash)
        with CaptureQueriesContext(connection) as queries:
            loaded = store.load_facts([dict(report_code='Report', fight_id=11)])
        self.assertEqual(loaded[('Report', 11)], [store.canonical_event(raw)])
        self.assertFalse([q for q in queries if 'wow_wcl_combatant_snapshot' in q['sql']
                          and 'payload_json' in q['sql']])
        with self.assertNumQueries(0):
            self.assertFalse(store.load_facts([]))

    def test_compact_catchup_does_not_reload_shared_documents(self):
        Document, Fact = self.models()
        by_fight = {fight: [event(actor, fight) for actor in range(1, 61)]
                    for fight in (11, 12, 13)}
        store.persist_events('Report', by_fight)
        with CaptureQueriesContext(connection) as queries:
            got = store.load_facts([dict(report_code='Report', fight_id=fight) for fight in by_fight])
        self.assertEqual(Document.objects.count(), 2)
        self.assertEqual(sum(map(len, got.values())), 180)
        # 装备和天赋正文合并读取；补读仍保留，不再次传输已有正文。
        self.assertEqual(len(queries), 4)
        documents = [q for q in queries if 'wow_wcl_combatant_document' in q['sql']]
        self.assertEqual(len(documents), 1)
        self.assertFalse([q for q in queries if 'wow_wcl_combatant_snapshot' in q['sql']
                          and 'payload_json' in q['sql']])

    def test_documents_are_reused_between_fight_batches_with_independent_outputs(self):
        """不同战斗共用正文，只读取一次；修改返回值不污染缓存或其他角色。"""
        from botend.services.aggregation_dependency_reads import DependencyReads
        store.persist_events('Report', {11: [event()], 12: [event(2, 12)]})
        records = [dict(report_code='Report', fight_id=fight) for fight in (11, 12)]
        with patch.object(store, 'BATCH_SIZE', 1), CaptureQueriesContext(connection) as queries:
            actual = store.load_facts(records)
        documents = [q for q in queries if 'FROM "wow_wcl_combatant_document"' in q['sql']]
        self.assertEqual(len(documents), 1)
        self.assertEqual(actual['Report', 12], [store.canonical_event(event(2, 12))])
        reads = DependencyReads()
        first = store.load_facts(records[:1], document_reads=reads)
        first['Report', 11][0]['gear'][0]['gems'].clear()
        with CaptureQueriesContext(connection) as reused:
            second = store.load_facts(records[1:], document_reads=reads)
        self.assertFalse([q for q in reused if 'wow_wcl_combatant_document' in q['sql']])
        self.assertEqual(second, {('Report', 12): actual['Report', 12]})
        with CaptureQueriesContext(connection) as fresh:
            self.assertEqual(store.load_facts(records[1:]), second)
        self.assertTrue([q for q in fresh if 'wow_wcl_combatant_document' in q['sql']])

    def test_document_reuse_never_bypasses_actor_matching_or_cutoff(self):
        """正文命中也必须重新验证角色唯一性和事实采集时间。"""
        from botend.services.aggregation_dependency_reads import DependencyReads
        from botend.services.wcl_combatant_snapshot import load_matched_facts
        old = timezone.now() - timedelta(hours=2)
        cutoff = old + timedelta(hours=1)
        store.persist_events('Report', {11: [event()]}, fetched_at=old)
        row = dict(report_code='Report', fight_id=11, character_name='Player1', realm='Realm')
        reads = DependencyReads()
        kwargs = dict(document_reads=reads)
        first = load_matched_facts([row], 'DeathKnight', 'Frost', **kwargs)
        self.assertEqual(len(first['Report', 11]), 1)
        duplicate = event(2)
        duplicate['source']['name'] = 'Player1'
        store.persist_events('Report', {11: [duplicate]})
        self.assertEqual(load_matched_facts([row], 'DeathKnight', 'Frost', **kwargs), {})
        self.assertEqual(load_matched_facts([row], 'DeathKnight', 'Frost',
                                          fetched_before=cutoff, **kwargs), first)
        self.assertEqual(load_matched_facts([row], 'DeathKnight', 'Frost',
                                          fetched_before=old - timedelta(seconds=1), **kwargs), {})

    def test_document_budget_exhaustion_falls_back_to_reads(self):
        from botend.services.aggregation_dependency_reads import DependencyReads
        store.persist_events('Report', {11: [event()]})
        records = [dict(report_code='Report', fight_id=11)]
        reads = DependencyReads(max_bytes=0)
        first = store.load_facts(records, document_reads=reads)
        with CaptureQueriesContext(connection) as queries:
            second = store.load_facts(records, document_reads=reads)
        self.assertEqual(first, second)
        self.assertEqual(reads.used_bytes, 0)
        self.assertEqual(len([q for q in queries if 'wow_wcl_combatant_document' in q['sql']]), 1)

    def test_migration_reverse_guard(self):
        from django.apps import apps
        migration = importlib.import_module('botend.migrations.0274_wcl_compact_facts')
        migration.guard_reverse(apps, None)
        store.persist_events('Report', {11: [event()]})
        with self.assertRaises(RuntimeError):
            migration.guard_reverse(apps, None)
        Document, Fact = self.models()
        Fact.objects.all().delete()
        with self.assertRaises(RuntimeError):
            migration.guard_reverse(apps, None)
        Document.objects.all().delete()
        migration.guard_reverse(apps, None)

    def test_identity_reads_preserve_matching_without_loading_documents(self):
        from botend.services.wcl_combatant_snapshot import match_combatant
        _, Fact = self.models()
        old = timezone.now() - timedelta(days=2)
        for actor in (1, 2):
            WclCombatantSnapshot.objects.create(report_code='Report', fight_id=11, actor_id=actor,
                                               payload_json=event(actor), fetched_at=old)
        store.persist_events('Report', {11: [event(1), event(3)]}, fetched_at=old)
        store.persist_events('Report', {11: [event(4)]})
        records = [dict(report_code='Report', fight_id=11)]
        cutoff = old + timedelta(hours=1)
        with patch.object(Fact, 'from_db', side_effect=AssertionError('身份校验无需构建 ORM 实例')), \
             CaptureQueriesContext(connection) as queries:
            identities = store.load_facts(records, identities_only=True, fetched_before=cutoff)
        self.assertEqual([e['sourceID'] for e in identities['Report', 11]], [1, 2, 3])
        self.assertFalse(any('wow_wcl_combatant_document' in q['sql'] for q in queries))
        self.assertFalse(any('attributes_json' in q['sql'] for q in queries))
        legacy_payload_reads = [q['sql'] for q in queries if 'payload_json' in q['sql']]
        self.assertEqual(len(legacy_payload_reads), 1)
        self.assertIn('JSON_EXTRACT', legacy_payload_reads[0].upper())
        complete = store.load_facts(records, fetched_before=cutoff)
        for actor in (1, 2, 3):
            row = dict(character_name=f'Player{actor}', realm='Realm')
            light = match_combatant(identities['Report', 11], row, 'DeathKnight', 'Frost')
            full = match_combatant(complete['Report', 11], row, 'DeathKnight', 'Frost')
            self.assertEqual(light['sourceID'], full['sourceID'])
            self.assertNotIn('gear', light)
            self.assertNotIn('talentTree', light)
            self.assertIn('gear', full)
        with self.assertNumQueries(0):
            self.assertFalse(store.load_facts([], identities_only=True))

    def test_identity_reads_ignore_invalid_legacy_actors(self):
        for actor, payload in ((1, []), (2, {'sourceID': 9}), (3, None)):
            WclCombatantSnapshot.objects.create(report_code='Report', fight_id=11, actor_id=actor,
                                               payload_json=payload if payload is not None else {})
        self.assertFalse(store.load_facts([dict(report_code='Report', fight_id=11)], identities_only=True))

    def test_per_fight_clocks_survive_bulk_batches_and_replay(self):
        _, Fact = self.models()
        now = timezone.now()
        clocks = {11: now - timedelta(hours=12), 12: now - timedelta(hours=3)}
        events = {fight: [event(actor, fight) for actor in range(1, 71)] for fight in clocks}
        self.assertEqual(store.persist_events('Report', events, fetched_at_by_fight=clocks), 140)
        self.assertEqual(store.persist_events('Report', events, fetched_at=now), 0)
        for fight, stamp in clocks.items():
            self.assertEqual(set(Fact.objects.filter(fight_id=fight).values_list('fetched_at', flat=True)), {stamp})

    def test_scoped_revisions_are_bounded_and_never_read_json(self):
        records = [dict(report_code=f'Report{i}', fight_id=11) for i in range(201)]
        with CaptureQueriesContext(connection) as queries:
            revisions = store.fact_revisions(records + records)
        self.assertEqual(len(revisions), 201)
        self.assertTrue(all(value == [(0, None), (0, None)] for value in revisions.values()))
        self.assertEqual(len(queries), 6)
        self.assertFalse(any(field in q['sql'] for q in queries
                             for field in ('payload_json', 'identity_json', 'attributes_json', 'document')))
        with self.assertNumQueries(0):
            self.assertEqual(store.fact_revisions([{}, {'report_code': '', 'fight_id': 1}]), {})

    def test_scoped_revision_detects_late_lower_pk_and_retirement(self):
        records = [dict(report_code='Report', fight_id=11)]
        newer = WclCombatantSnapshot.objects.create(pk=20, report_code='Report', fight_id=11,
                                                    actor_id=2, payload_json=event(2))
        first = store.fact_revisions(records)
        older = WclCombatantSnapshot.objects.create(pk=10, report_code='Report', fight_id=11,
                                                    actor_id=1, payload_json=event(1))
        second = store.fact_revisions(records)
        self.assertEqual(first['Report', 11][0], (1, 20))
        self.assertEqual(second['Report', 11][0], (2, 20))
        store.persist_events('Report', {11: [event(1), event(2)]})
        third = store.fact_revisions(records)
        self.assertNotEqual(second, third)
        WclCombatantSnapshot.objects.filter(pk__in=[older.pk, newer.pk]).delete()
        retired = store.fact_revisions(records)
        self.assertEqual(retired['Report', 11][0], (0, None))
        self.assertEqual(retired['Report', 11][1], third['Report', 11][1])

    def test_actor_scopes_keep_exact_fight_identity_and_legacy_precedence(self):
        old = timezone.now() - timedelta(days=2)
        records = [dict(report_code='Report', fight_id=fight) for fight in (11, 12)]
        for fight in (11, 12):
            WclCombatantSnapshot.objects.create(report_code='Report', fight_id=fight, actor_id=1,
                                               payload_json=event(1, fight), fetched_at=old)
            store.persist_events('Report', {fight: [event(2, fight), event(3, fight)]}, fetched_at=old)
        store.persist_events('Report', {11: [event(1)]})
        scopes = {('Report', 11): [1], ('Report', 12): [2]}
        loaded = store.load_facts(records, actor_ids_by_fight=scopes)
        self.assertEqual(loaded, {('Report', 11): [store.canonical_event(event(1))],
                                  ('Report', 12): [store.canonical_event(event(2, 12))]})
        legacy = store.load_facts(records, actor_ids_by_fight={('Report', 12): [1]})
        self.assertEqual(legacy, {('Report', 12): [store.canonical_event(event(1, 12))]})
        self.assertFalse(store.load_facts(records, actor_ids_by_fight=scopes,
                                          fetched_before=old - timedelta(seconds=1)))
        with self.assertNumQueries(0):
            self.assertFalse(store.load_facts(records, actor_ids_by_fight={}))
            self.assertFalse(store.load_facts(records, actor_ids_by_fight={('Report', 11): [0, True, -1, 'bad']}))


class DocumentPackTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / 'packs'
        self.enterContext(override_settings(WCL_DOCUMENT_STORAGE_DIR=self.root,
                                            WCL_DOCUMENT_EXTERNAL_STORAGE_ENABLED=True))
        self.records = [dict(report_code='Report', fight_id=11)]
        self.now = timezone.now()
        self.old = self.now - timedelta(days=20)

    def command(self, name, *args):
        output = StringIO()
        call_command(name, *args, stdout=output)
        return json.loads(output.getvalue())

    @override_settings(WCL_DOCUMENT_PACK_MAX_BYTES=256)
    def test_round_trip_rollover_and_replay(self):
        raw = [dict(event(i), gear=[{'id': i}, {'id': 1}, {'id': 2}],
                    talentTree=[{'id': 50}, {'id': i, 'name': '天赋'}]) for i in range(1, 9)]
        self.assertEqual(store.persist_events('Report', {11: raw}), 8)
        docs = list(WclCombatantDocument.objects.all())
        self.assertTrue(all(d.payload == [] and d.storage_pack and d.storage_offset >= 0
                            and d.storage_length > 13 for d in docs))
        sizes = {p.name: p.stat().st_size for p in self.root.glob('pack-*.bin')}
        self.assertIn('pack-000001.bin', sizes)
        self.assertIn('pack-000002.bin', sizes)
        self.assertLessEqual(max(sizes.values()), 256)
        self.assertEqual(store.persist_events('Report', {11: raw}), 0)
        self.assertEqual(sizes, {p.name: p.stat().st_size for p in self.root.glob('pack-*.bin')})
        with override_settings(WCL_DOCUMENT_EXTERNAL_STORAGE_ENABLED=False):
            actual = store.load_facts(self.records)['Report', 11]
        self.assertEqual(sorted(actual, key=lambda e: e['sourceID']), [store.canonical_event(e) for e in raw])
        with self.assertRaises(ValueError):
            store.persist_events('Report', {11: [dict(raw[0], mastery=100)]})

    def test_corruption_and_invalid_index_fail_closed(self):
        store.persist_events('Report', {11: [event()]})
        doc = WclCombatantDocument.objects.first()
        for changes in (dict(storage_pack='../x'), dict(content_hash='0' * 64), dict(storage_offset=-1),
                        dict(storage_length=doc.storage_length - 1), dict(storage_length=99999999)):
            bad = deepcopy(doc)
            vars(bad).update(changes)
            with self.assertRaises(ValueError):
                pack.read_document_payloads([bad])
        with (self.root / doc.storage_pack).open('r+b') as stream:
            pos = doc.storage_offset + 10
            stream.seek(pos)
            byte = stream.read(1)[0]
            stream.seek(pos)
            stream.write(bytes([byte ^ 1]))
        with self.assertRaisesRegex(ValueError, 'CRC'):
            store.load_facts(self.records)
        with self.assertRaisesRegex(ValueError, 'CRC'):
            store.persist_events('Report', {11: [event()]})

    def test_missing_pack_and_invalid_inline_digest(self):
        store.persist_events('Report', {11: [event()]})
        doc = WclCombatantDocument.objects.first()
        doc.storage_pack = 'pack-999999.bin'
        with self.assertRaises(FileNotFoundError):
            pack.read_document_payloads([doc])
        WclCombatantDocument.objects.create(kind='gear', content_hash='0' * 64, payload=[{'id': 1}])
        with self.assertRaisesRegex(ValueError, '摘要'):
            pack.externalize_wcl_documents(apply=True)
        self.assertEqual(WclCombatantDocument.objects.get(storage_pack='').payload, [{'id': 1}])

    @override_settings(WCL_DOCUMENT_EXTERNAL_STORAGE_ENABLED=False)
    def test_externalization_verifies_before_clearing_and_resumes(self):
        store.persist_events('Report', {11: [event()]})
        before = store.load_facts(self.records)
        name = 'externalize_wcl_combatant_documents'
        with CaptureQueriesContext(connection) as queries:
            preview = self.command(name, '--limit', '1', '--max-batches', '2')
        self.assertTrue(all(q['sql'].startswith('SELECT') for q in queries))
        self.assertEqual((preview['scanned'], preview['externalized'], preview['batches']), (2, 0, 2))
        self.assertEqual(preview['pack_bytes'], preview['compressed_bytes'] + 26)
        self.assertFalse(self.root.exists())
        with patch.object(pack, 'read_document_payloads', side_effect=ValueError('回读失败')):
            with self.assertRaises(ValueError):
                pack.externalize_wcl_documents(apply=True)
        self.assertEqual(WclCombatantDocument.objects.filter(storage_pack='').exclude(payload=[]).count(), 2)
        first = self.command(name, '--apply', '--limit', '1')
        self.assertTrue(first['has_more'])
        self.assertEqual(store.load_facts(self.records), before)
        last = self.command(name, '--apply', '--after', str(first['next_cursor']))
        self.assertEqual(last['externalized'], 1)
        self.assertEqual(WclCombatantDocument.objects.filter(payload=[]).exclude(storage_pack='').count(), 2)
        self.assertEqual(store.load_facts(self.records), before)
        self.assertEqual(pack.externalize_wcl_documents(apply=True)['scanned'], 0)

    def test_legacy_copy_verifies_external_documents(self):
        WclCombatantSnapshot.objects.create(report_code='Report', fight_id=11, actor_id=1,
                                            payload_json=event(), fetched_at=self.old)
        self.command('migrate_wcl_combatant_facts', '--apply', '--retire-legacy')
        self.assertFalse(WclCombatantSnapshot.objects.exists())
        self.assertEqual(store.load_facts(self.records)['Report', 11], [store.canonical_event(event())])

    def seed(self, fights):
        store.persist_events('Report', {i: [dict(event(1, i), gear=[{'id': i}])] for i in fights},
                             fetched_at=self.old)
        WclCombatantDocument.objects.update(created_at=self.old)
        WclConsumableObservation.objects.bulk_create([
            WclConsumableObservation(report_code='Report', fight_id=i, actor_id=1, payload={}, fetched_at=self.old)
            for i in fights])

    def test_gc_references_shared_documents_and_grace(self):
        self.seed(range(1, 9))
        ranking = dict(season_id=1, report_code='Report', dps=1, class_name='Mage', spec_name='Fire')
        SpecDungeonRanking.objects.create(**ranking, dungeon_id=1, fight_id=1)
        SpecRaidRanking.objects.create(**ranking, boss_id=2, difficulty=5, fight_id=2)
        PtrMplusFight.objects.create(report_code='Report', fight_id=3, encounter_id=1,
                                     keystone_level=15, fight_started_at=self.old)
        build = PtrAtlasBuild.objects.create(version='test', zone_id=64, released_at=self.old)
        dungeon = PtrAtlasDungeon.objects.create(build=build, map_id=1, encounter_id=1)
        PtrAtlasSample.objects.create(dungeon=dungeon, report_code='Report', fight_id=4, started_at=self.old)
        season = SeasonMeta.objects.create(season_key='回收', mplus_zone_id=1, raid_zone_id=2)
        WclCollectionCycle.objects.create(season=season, slot=self.old, phase='aggregating')
        WclCombatantFact.objects.filter(fight_id=6).update(fetched_at=self.now - timedelta(days=14))
        WclConsumableObservation.objects.filter(fight_id=7).update(fetched_at=self.now)
        fresh = WclCombatantDocument.objects.create(kind='gear', content_hash=store._hash(['gear', []]))
        with patch('botend.services.wcl_collection_cycle.frozen_combatant_records',
                   return_value=[dict(report_code='Report', fight_id=5)]):
            with CaptureQueriesContext(connection) as queries:
                preview = pack.gc_wcl_combatant_storage(now=self.now)
            self.assertTrue(all(q['sql'].startswith('SELECT') for q in queries))
            self.assertEqual((preview['protected_fights'], preview['deleted_facts'],
                              preview['deleted_consumables'], preview['deleted_documents']), (7, 1, 1, 0))
            done = pack.gc_wcl_combatant_storage(apply=True, now=self.now)
        self.assertEqual((done['deleted_facts'], done['deleted_consumables'], done['deleted_documents']), (1, 1, 1))
        for model in (WclCombatantFact, WclConsumableObservation):
            self.assertEqual(set(model.objects.values_list('fight_id', flat=True)), set(range(1, 8)))
        self.assertTrue(WclCombatantDocument.objects.filter(pk=fresh.pk).exists())
        self.assertEqual(WclCombatantDocument.objects.filter(kind='talents').count(), 1)
        self.assertEqual(len(store.load_facts([dict(report_code='Report', fight_id=1)])['Report', 1]), 1)

    def test_gc_rechecks_new_ranking_and_document_references(self):
        self.seed([1, 2])
        released = WclCombatantFact.objects.get(fight_id=2).gear_document_id
        lock = QuerySet.select_for_update

        def concurrent_reference(query, **kwargs):
            if query.model is WclCombatantFact:
                SpecRaidRanking.objects.create(season_id=1, boss_id=2, difficulty=5, dps=1,
                                               report_code='Report', fight_id=1)
            if query.model is WclCombatantDocument:
                WclCombatantFact.objects.create(report_code='New', fight_id=3, actor_id=1,
                                                 gear_document_id=released)
            return lock(query, **kwargs)

        with patch.object(QuerySet, 'select_for_update', concurrent_reference):
            result = pack.gc_wcl_combatant_storage(apply=True, now=self.now)
        self.assertEqual((result['deleted_facts'], result['deleted_consumables'], result['deleted_documents']),
                         (1, 1, 0))
        self.assertTrue(WclCombatantDocument.objects.filter(pk=released).exists())
        self.assertTrue(WclCombatantFact.objects.filter(fight_id=1).exists())
        self.assertTrue(WclConsumableObservation.objects.filter(fight_id=1).exists())

    @override_settings(WCL_DOCUMENT_EXTERNAL_STORAGE_ENABLED=False)
    def test_gc_command_batches_and_bounds(self):
        self.seed([1, 2, 3])
        name = 'gc_wcl_combatant_storage'
        args = ('--fact-limit', '1', '--doc-limit', '1', '--max-batches', '10')
        preview = self.command(name, *args)
        self.assertEqual(preview['deleted_facts'], 3)
        self.assertEqual(WclCombatantFact.objects.count(), 3)
        done = self.command(name, '--apply', *args)
        self.assertEqual((done['deleted_facts'], done['deleted_consumables'], done['deleted_documents']), (3, 3, 4))
        self.assertGreater(done['deleted_document_inline_bytes'], 0)
        self.assertFalse(WclCombatantDocument.objects.exists())
        for arg, value in (('--fact-limit', '0'), ('--doc-limit', '10001'), ('--grace-days', '6'),
                           ('--max-batches', '2001')):
            with self.assertRaises(CommandError):
                self.command(name, arg, value)
        for arg, value in (('--limit', '5001'), ('--after', '-1'), ('--max-batches', '0')):
            with self.assertRaises(CommandError):
                self.command('externalize_wcl_combatant_documents', arg, value)
