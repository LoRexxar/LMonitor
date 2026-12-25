"""Starter grants are physical entry facts, not root/spell guesses."""
import csv
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from botend.constants.wow import SPEC_IDENTITY_MAP
from botend.models import PlayerSpecTopPlayer, WowTalentNodeMetadata, WowTalentVersion
from botend.wow.talents.db2_components import TREE_TO_CLASS, TalentDb2ComponentResolver
from botend.portal.talent_simulator import _merge_nodes_for_simulator
from botend.wow.talents.grants import PTR_VISIBILITY_REVISION, derive_hidden_spec_nodes
from botend.wow.talents.parser import normalize_talent_payload
from botend.wow.talents.metadata import TalentMetadataProvider


def write_spec_fixture(directory, *, visibility=True):
    """每专精一条主树边和一个独立顶峰，战士按防护、狂怒、武器顺序排布。"""
    trees = {cls: tree for tree, cls in TREE_TO_CLASS.items()}
    nodes, links, edges, groups, conditions = [], [], [], [], []
    for tree in trees.values():
        nodes.append((tree, tree, 0, 0, 1000, 1000, 0))
    for sid, (cls, _) in SPEC_IDENTITY_MAP.items():
        root = {73: 10000, 72: 10010, 71: 10020}.get(sid, 20000 + sid * 10)
        for node, x, y in [(root, 8000, 900 if sid == 71 else 899),
                           (root + 1, 8500, 1200), (root + 2, 12000, 7050)]:
            nodes.append((node, trees[cls], 0, 1, x, y, 0))
        edges.append((root, root + 1))
        groups.append((sid, root))
        conditions.append((root + 2, sid))
    # 两个可见范围互斥的相邻节点，组件取并集后必须再次逐节点过滤。
    if visibility:
        for node, sid in [(90001, 71), (90002, 72)]:
            nodes.append((node, 850, 0, 1, 9000, 2000, 0))
            conditions.append((node, sid))
        edges.append((90001, 90002))
    for node, _, _, _, _, y, _ in nodes:
        for index, ranks in enumerate((1, 2, 1) if y == 7050 else (1,)):
            links.append((node, node * 10 + index, ranks))

    def write(name, header, rows):
        with (Path(directory) / (name + '.csv')).open('w', newline='', encoding='utf-8') as stream:
            writer = csv.writer(stream)
            writer.writerow(header.split())
            writer.writerows(rows)

    write('TraitNode', 'ID TraitTreeID TraitSubTreeID Type PosX PosY Flags', nodes)
    write('TraitEdge', 'LeftTraitNodeID RightTraitNodeID', edges)
    write('TraitNodeXTraitNodeEntry', 'TraitNodeID TraitNodeEntryID', (row[:2] for row in links))
    write('TraitNodeEntry', 'ID TraitDefinitionID MaxRanks', ((e, e, r) for _, e, r in links))
    write('TraitDefinition', 'ID SpellID', ((e, e) for _, e, _ in links))
    if visibility:
        write('TraitCond', 'ID CondType SpecSetID Flags', ((s, 1, s, 0) for s in SPEC_IDENTITY_MAP))
        write('SpecSetMember', 'SpecSet ChrSpecializationID', ((s, s) for s in SPEC_IDENTITY_MAP))
        write('TraitNodeXTraitCond', 'TraitNodeID TraitCondID', conditions)
        write('TraitNodeGroupXTraitCond', 'TraitNodeGroupID TraitCondID', ((s, s) for s in SPEC_IDENTITY_MAP))
        write('TraitNodeGroupXTraitNode', 'TraitNodeGroupID TraitNodeID', groups)


class SpecOwnershipTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        PlayerSpecTopPlayer.objects.bulk_create([
            PlayerSpecTopPlayer(season_id=1, character_name=str(i), class_name='Warrior', spec_name='Arms',
                                talents_json=[[], '', '[]'][i % 3]) for i in range(105)
        ])

    def test_db2_ownership_overrides_coordinates_and_filters_shared_components(self):
        write_spec_fixture(self.directory)
        resolver = TalentDb2ComponentResolver(self.directory)
        with self.assertNumQueries(0):
            self.assertTrue(resolver.get_spec_component_ids('Warrior', 'Arms', 850))
        version = WowTalentVersion.objects.create(key='test-ownership', status='staging')
        call_command('backfill_db2_talent_nodes', version_key=version.key, allow_inactive=True,
                     dump_dir=self.directory, class_name='Warrior', stdout=StringIO())
        for spec, expected in [('Arms', {10020, 10021, 10022, 90001}),
                               ('Fury', {10010, 10011, 10012, 90002}),
                               ('Protection', {10000, 10001, 10002})]:
            rows = WowTalentNodeMetadata.objects.filter(talent_version=version, spec_name=spec, tree_type='spec')
            self.assertEqual(set(rows.values_list('talent_id', flat=True)), expected)

    def test_partial_and_empty_visibility_tables_fail_closed(self):
        path = Path(self.directory) / 'TraitCond.csv'
        path.write_text('ID,CondType,SpecSetID,Flags\n1,1,71,0\n')
        with self.assertRaisesRegex(ValueError, 'SpecSetMember'):
            TalentDb2ComponentResolver(self.directory)
        write_spec_fixture(self.directory)
        path.write_text('ID,CondType,SpecSetID,Flags\n')
        with self.assertRaisesRegex(ValueError, 'TraitCond'):
            TalentDb2ComponentResolver(self.directory)

    def test_unknown_set_and_unmatched_spec_never_use_coordinate_fallback(self):
        write_spec_fixture(self.directory)
        path = Path(self.directory) / 'SpecSetMember.csv'
        path.write_text('SpecSet,ChrSpecializationID\n71,72\n72,72\n73,73\n')
        resolver = TalentDb2ComponentResolver(self.directory)
        with self.assertRaisesRegex(ValueError, 'Warrior/Arms.*71.*850'):
            resolver.get_spec_component_ids('Warrior', 'Arms', 850)
        path.write_text('SpecSet,ChrSpecializationID\n72,72\n73,73\n')
        with self.assertRaisesRegex(ValueError, '未知 SpecSetID'):
            TalentDb2ComponentResolver(self.directory).get_spec_component_ids('Warrior', 'Arms', 850)

    def test_legacy_window_excludes_empty_samples_before_limit(self):
        write_spec_fixture(self.directory, visibility=False)
        PlayerSpecTopPlayer.objects.create(season_id=1, character_name='valid', class_name='Warrior',
            spec_name='Arms', talents_json=[{'node_id': 100200}, {'node_id': 100220}])
        resolver = TalentDb2ComponentResolver(self.directory)
        self.assertFalse(resolver.has_db2_spec_visibility)
        self.assertEqual(resolver.get_spec_component_ids('Warrior', 'Arms', 850),
                         {resolver.component_id_for_trait_node(n) for n in (10020, 10022)})


class TalentStarterDisplayTests(SimpleTestCase):
    def test_visible_alternatives_keep_group_scope_and_player_requirements(self):
        requirements = ('QuestID', 'AchievementID', 'RequiredLevel', 'TraitCondAccountElementID',
                        'TraitNodeID', 'TraitNodeEntryID', 'SpentAmountRequired')
        tables = {
            'TraitCond': [dict(ID=49026, CondType=1, SpecSetID=44, Flags=4),
                          dict(ID=49027, CondType=1, SpecSetID=14, Flags=4),
                          dict(ID=26671, CondType=1, SpecSetID=0, Flags=4),
                          *[dict(ID=i, CondType=1, SpecSetID=0, Flags=4, **{field: 1})
                            for i, field in enumerate(requirements, 1)]],
            'SpecSetMember': [dict(SpecSet=44, ChrSpecializationID=253), dict(SpecSet=14, ChrSpecializationID=254)],
            'TraitNodeXTraitCond': [],
            'TraitNodeGroupXTraitCond': [dict(TraitNodeGroupID=group, TraitCondID=cond) for group, cond in
                                        [(12430, 49026), (12431, 49027), (1, 26671),
                                         *((9347, i) for i in range(1, len(requirements) + 1))]],
            'TraitNodeGroupXTraitNode': [dict(TraitNodeGroupID=group, TraitNodeID=node) for node, groups in
                                        [(1, (9347, 12430)), (2, (12430, 12431)), (3, (1, 12430))]
                                        for group in groups],
        }
        metadata = [dict(class_name='Hunter', spec_name=spec, talent_id=node)
                    for spec in ('BeastMastery', 'Marksmanship', 'Survival') for node in (1, 2, 3)]
        hidden = derive_hidden_spec_nodes(tables, metadata)
        self.assertEqual([hidden[spec] for spec in ('253', '254', '255')], [[], [1, 3], [1, 2, 3]])

    def test_empty_protection_tree_grants_two_entries_without_spending_points(self):
        raw = [
            {'tree_type': 'class', 'node_id': 112112, 'talent_id': 90261,
             'spell_id': 386164, 'flags': 8, 'parents': [], 'granted': True},
            {'tree_type': 'class', 'node_id': 112182, 'talent_id': 90325,
             'spell_id': 386196, 'flags': 8, 'parents': []},
            {'tree_type': 'class', 'node_id': 112187, 'talent_id': 90330,
             'spell_id': 386208, 'flags': 8, 'parents': [], 'granted': True},
        ]
        nodes = normalize_talent_payload(raw, 'Warrior', 'Protection')['nodes']
        merged = _merge_nodes_for_simulator(nodes, decoded_states={}, active_hero_subtree=0)
        by_entry = {n['node_id']: n for n in merged}
        self.assertEqual(
            [(by_entry[n]['points'], by_entry[n]['selected'], by_entry[n]['purchased'])
             for n in (112112, 112182, 112187)],
            [(1, True, False), (0, False, None), (1, True, False)],
        )

    def test_explicit_import_state_overrides_metadata_grant(self):
        raw = [{'tree_type': 'class', 'node_id': 112187, 'talent_id': 90330,
                'spell_id': 386208, 'flags': 8, 'parents': [],
                'granted': True, 'points': 1, 'selected': True, 'purchased': True}]
        nodes = normalize_talent_payload(raw, 'Warrior', 'Protection')['nodes']
        self.assertEqual(nodes[0]['purchased'], True)
        merged = _merge_nodes_for_simulator(nodes, decoded_states={
            'class:112187': {'points': 1, 'selected': True, 'purchased': True}
        }, active_hero_subtree=0)
        self.assertEqual((merged[0]['points'], merged[0]['purchased']), (1, True))


class TalentStarterSnapshotTests(TestCase):
    def test_ptr_spec_switch_projects_visible_nodes_without_changing_decoder_order(self):
        from botend.wow.talents.build_code import TalentBuildCodeDecoder
        from botend.wow.talents.grants import derive_granted_entries

        build = '12.2.0.71269'
        version, _ = WowTalentVersion.objects.update_or_create(key='ptr', defaults={
            'branch': 'ptr', 'current_build': build, 'status': 'active', 'is_active': True,
        })
        conditions = [(62117, 18039, 1, 22, 0, 0), (62117, 18040, 2, 22, 0, 1),
                      (62119, 18045, 1, 23, 0, 0), (62119, 18036, 2, 23, 0, 1),
                      (62121, 18041, 1, 21, 0, 0), (62121, 18032, 2, 21, 0, 1),
                      (94939, 25888, 1, 171, 4, 0), (98931, 25886, 1, 174, 4, 0),
                      (82241, 41978, 1, 17, 4, 0), (82241, 41980, 1, 15, 4, 0),
                      (104084, 41977, 1, 18, 0, 0)]
        tables = {
            'TraitCond': [dict(ID=cid, CondType=kind, SpecSetID=s, Flags=flags, GrantedRanks=ranks)
                          for _, cid, kind, s, flags, ranks in conditions] + [
                              dict(ID=20224, CondType=2, SpecSetID=18, Flags=0, GrantedRanks=1),
                              dict(ID=26672, CondType=1, SpecSetID=171, Flags=4),
                              dict(ID=26671, CondType=1, SpecSetID=0, Flags=4),
                              dict(ID=23392, CondType=1, SpecSetID=172, Flags=4, SpentAmountRequired=1,
                                   TraitNodeGroupID=9339),
                              dict(ID=26674, CondType=1, SpecSetID=0, Flags=4)],
            'SpecSetMember': [dict(SpecSet=s, ChrSpecializationID=spec) for s, spec in
                              [(21, 62), (22, 64), (23, 63), (171, 1467), (172, 1468), (174, 1473),
                               (17, 104), (15, 102), (18, 105)]],
            'TraitNodeXTraitCond': [dict(TraitNodeID=n, TraitCondID=cid) for n, cid, *_ in conditions],
            'TraitNodeGroupXTraitCond': [dict(TraitNodeGroupID=group, TraitCondID=cond) for group, cond in
                                        [(8519, 20224), (9336, 26671), (9336, 26672), (9333, 23392), (9333, 26674)]],
            'TraitNodeGroupXTraitNode': [dict(TraitNodeGroupID=group, TraitNodeID=node) for group, node in
                                        [(8519, 82241), (8519, 104084), (9336, 94952), (9333, 94954), (9333, 94948)]],
            'TraitNodeXTraitNodeEntry': [],
        }
        rows = []
        for cls, specs, kind, subtree, entries in (
            ('Mage', ('Arcane', 'Fire', 'Frost'), 'class', 0, [(80176, 62117, 11426), (80178, 62119, 235313),
                                                             (80180, 62121, 235450), (80181, 62122, 130)]),
            ('Druid', ('Balance', 'Guardian', 'Restoration'), 'class', 0, [(103320, 82241, 2782), (128590, 104084, 392378)]),
            ('Evoker', ('Devastation', 'Augmentation'), 'hero', 36, [(117536, 94939, 436335), (122279, 98931, 438587),
                                                                  (117549, 94952, 441705)]),
            ('Evoker', ('Preservation', 'Augmentation'), 'hero', 38, [(117551, 94954, 431442), (117545, 94948, 429483)]),
        ):
            tables['TraitNodeXTraitNodeEntry'].extend(dict(TraitNodeID=n, TraitNodeEntryID=e) for e, n, _ in entries)
            for spec in specs:
                for entry, node, spell in entries:
                    row = dict(class_name=cls, spec_name=spec, tree_type=kind, talent_id=node, node_id=entry)
                    rows.append(row)
                    WowTalentNodeMetadata.objects.create(
                        **row, talent_version=version, source='db2_backfill', spell_id=spell,
                        row=2100 if entry in (80181, 117549, 117545) else 1500,
                        column=3900, name=str(spell), db2_subtree_id=subtree,
                    )
        api = '/portal/api/talents/simulator/'
        version.granted_entries_json = {'build': build, 'specs': {}, 'hidden_spec_nodes': {'1473': [94952, 94954, 94948]}}
        version.save(update_fields=['granted_entries_json'])
        request = {'class': 'Evoker', 'spec': 'Augmentation', 'version': version.key}
        legacy = self.client.get(api, request).json()
        self.assertEqual({x['id']: x['node_count'] for x in legacy['hero_subtrees']}, {36: 3, 38: 2})

        hidden = derive_hidden_spec_nodes(tables, rows)
        grants = derive_granted_entries(tables, (row for row in rows if row['tree_type'] == 'class'), hidden_by_spec=hidden)
        version.granted_entries_json = {'build': build, 'specs': grants, 'hidden_spec_nodes': hidden,
                                        'visibility_revision': PTR_VISIBILITY_REVISION}
        version.save(update_fields=['granted_entries_json'])
        corrected = self.client.get(api, request).json()
        self.assertEqual({x['id']: x['node_count'] for x in corrected['hero_subtrees']}, {36: 2, 38: 2})

        for cls, spec, hero, expected, grant in (
            ('Mage', 'Frost', 0, {80176, 80181}, 80176), ('Mage', 'Fire', 0, {80178, 80181}, 80178),
            ('Mage', 'Arcane', 0, {80180, 80181}, 80180), ('Druid', 'Balance', 0, {103320}, None),
            ('Druid', 'Guardian', 0, {103320}, None), ('Druid', 'Restoration', 0, {128590}, 128590),
            ('Evoker', 'Augmentation', 36, {122279, 117549}, 122279),
            ('Evoker', 'Augmentation', 38, {117551, 117545}, 117551),
            ('Evoker', 'Devastation', 36, {117536, 117549}, 117536),
        ):
            with self.subTest(spec=spec):
                response = self.client.get(api, {'class': cls, 'spec': spec, 'version': version.key, 'hero': hero})
                self.assertEqual(response.status_code, 200)
                visible = {n['node_id']: n for t in response.json()['render_model']['trees'] for n in t['nodes']}
                self.assertEqual(set(visible), expected)
                self.assertEqual({e for e, n in visible.items() if n['purchased'] is False}, {grant} if grant else set())

        decoder = TalentMetadataProvider(talent_version=version).get_decoder_node_list('Mage')
        self.assertEqual([n['talent_id'] for n in decoder], [62117, 62119, 62121, 62122])
        encoded = self.client.post(api + 'encode/', {'class_name': 'Mage', 'spec_name': 'Fire', 'version': version.key,
                                   'selected_nodes': [{'tree_type': 'class', 'node_id': 80181, 'points': 1}]},
                                   content_type='application/json').json()
        self.assertTrue(encoded['success'], encoded)
        states = TalentBuildCodeDecoder.decode_node_states(encoded['build_code'], decoder)
        self.assertEqual(set(states), {'class:80178', 'class:80181'})

    def test_versioned_entry_ids_not_spells_grant_matching_physical_nodes(self):
        version = WowTalentVersion.objects.create(
            key='grant-test', current_build='12.1.0.test', branch='retail',
            granted_entries_json={'build': '12.1.0.test', 'specs': {'73': [112112, 112187]}},
        )
        for entry, physical, spell in ((112112, 90261, 386164),
                                       (112182, 90325, 386196),
                                       (112187, 90330, 386208)):
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name='Warrior', spec_name='Protection',
                tree_type='class', source='db2_backfill', node_id=entry,
                talent_id=physical, spell_id=spell, name=str(spell),
                row=900, column=2400 if entry != 112187 else 4800, flags=8,
            )
        provider = TalentMetadataProvider(talent_version=version)
        nodes = provider.get_full_tree_nodes('Warrior', 'Protection')
        by_id = {n['node_id']: n for n in nodes}
        self.assertEqual({entry for entry, n in by_id.items() if n['granted']},
                         {112112, 112187})
        parsed = normalize_talent_payload(nodes, 'Warrior', 'Protection')['nodes']
        self.assertEqual({n['node_id'] for n in parsed if n['points'] == 1 and n['purchased'] is False},
                         {112112, 112187})
        version.current_build = '12.1.0.next'
        version.save(update_fields=['current_build'])
        self.assertFalse(any(n['granted'] for n in TalentMetadataProvider(
            talent_version=version).get_full_tree_nodes('Warrior', 'Protection')))

    def test_grant_source_joins_spec_node_group_and_universal_conditions(self):
        from botend.wow.talents.grants import derive_granted_entries
        tables = {
            'TraitCond': [
                {'ID': '1', 'CondType': '2', 'GrantedRanks': '1', 'SpecSetID': '9'},
                {'ID': '2', 'CondType': '2', 'GrantedRanks': '1', 'SpecSetID': '0'},
                {'ID': '3', 'CondType': '1', 'GrantedRanks': '1', 'SpecSetID': '9'},
            ],
            'SpecSetMember': [{'SpecSet': '9', 'ChrSpecializationID': '73'}],
            'TraitNodeXTraitCond': [
                {'TraitCondID': '1', 'TraitNodeID': '90261'},
                {'TraitCondID': '2', 'TraitNodeID': '71933'},
                {'TraitCondID': '3', 'TraitNodeID': '90325'},
            ],
            'TraitNodeGroupXTraitCond': [{'TraitCondID': '1', 'TraitNodeGroupID': '10'}],
            'TraitNodeGroupXTraitNode': [{'TraitNodeGroupID': '10', 'TraitNodeID': '90330'}],
            'TraitNodeXTraitNodeEntry': [
                {'TraitNodeID': '90261', 'TraitNodeEntryID': '112112'},
                {'TraitNodeID': '90330', 'TraitNodeEntryID': '112187'},
                {'TraitNodeID': '71933', 'TraitNodeEntryID': '91441'},
            ],
        }
        metadata = [
            {'class_name': 'Warrior', 'spec_name': 'Protection', 'talent_id': 90261, 'node_id': 112112},
            {'class_name': 'Warrior', 'spec_name': 'Protection', 'talent_id': 90330, 'node_id': 112187},
            {'class_name': 'Warrior', 'spec_name': 'Fury', 'talent_id': 90330, 'node_id': 112187},
            {'class_name': 'Warlock', 'spec_name': 'Affliction', 'talent_id': 71933, 'node_id': 91441},
        ]
        got = derive_granted_entries(tables, metadata)
        self.assertEqual(got['73'], [112112, 112187])
        self.assertNotIn('72', got)
        self.assertEqual(got['265'], [91441])

    def test_same_slot_same_spell_prefers_current_specs_granted_entry(self):
        version = WowTalentVersion.objects.create(
            key='stance-test', current_build='12.1.0.test', branch='retail',
            granted_entries_json={'build': '12.1.0.test', 'specs': {'71': [112184, 114643]}},
        )
        for entry, physical, spell, column in (
            (112112, 90261, 386164, 2400), (112184, 90327, 386164, 2404),
            (112187, 90330, 386208, 4800), (114643, 92537, 386208, 4804),
        ):
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name='Warrior', spec_name='Arms',
                tree_type='class', source='db2_backfill', node_id=entry,
                talent_id=physical, spell_id=spell, row=900, column=column,
            )
        nodes = TalentMetadataProvider(talent_version=version).get_full_tree_nodes('Warrior', 'Arms')
        self.assertEqual({n['node_id'] for n in nodes}, {112184, 114643})
        self.assertTrue(all(n['granted'] for n in nodes))
        self.assertEqual({entry for n in nodes for entry in n['node_aliases']},
                         {112112, 112184, 112187, 114643})
