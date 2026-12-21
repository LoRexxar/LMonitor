import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from botend.constants.wow import CLASS_SPEC_MAP, SPEC_ROLE
from botend.controller.plugins.portal.PtrMplusMonitor import PtrMplusMonitor
from botend.models import (
    MonitorTask, PtrMplusConfig, PtrMplusFight, PtrMplusSample, SeasonMeta, WclConsumableObservation,
    WowItemSnapshot, WowItemVariantSnapshot, WowTalentNodeMetadata, WowTalentVersion,
)
from botend.services.gear_builder_branch import PTR_SEASON
from botend.services.ptr_mplus_dps_rankings import (
    build_ptr_dps_rankings_payload, load_ptr_dps_rankings, ptr_mplus_snapshot_dir, publish_ptr_dps_rankings,
    select_ptr_rankings_samples,
)
from botend.services.ptr_mplus_selection import (
    DEFAULT_PTR_DUNGEON_TIMERS, get_ptr_mplus_config, select_all_spec_samples_from_db,
)
from botend.services.ptr_mplus_spec_stats import (
    load_ptr_spec_index, load_ptr_spec_summary, publish_ptr_mplus_snapshots, publish_ptr_spec_stats,
)
from botend.services.wcl_combatant_store import persist_events


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
IRON_DOCKS = 161195
STONECORE = 60725


class PtrDpsRankingTests(SimpleTestCase):
    def test_equal_weight_seven_bands_and_role_scope_isolation(self):
        identities = [('Mage', 'Arcane'), ('Mage', 'Fire'), ('Mage', 'Frost'), ('Hunter', 'Survival'),
                      ('Hunter', 'BeastMastery'), ('Hunter', 'Marksmanship'), ('Rogue', 'Outlaw')]

        def samples(average, *, count=5, dungeon=IRON_DOCKS):
            offsets = [-40, -20, 0, 20, 40] if count == 5 else [0]
            return [dict(report_code=f'raid-{i}', fight_id=1, encounter_id=dungeon, dungeon_name='',
                         dps=average + offset, fight_started_at=NOW - timedelta(days=i * 5),
                         keystone_level=15 + i) for i, offset in enumerate(offsets)]

        selected = {identity: samples(100 + i * 10) for i, identity in enumerate(identities)}
        selected.update({
            ('Rogue', 'Subtlety'): samples(500, count=1, dungeon=STONECORE),
            ('Warrior', 'Protection'): samples(80),
            ('Druid', 'Restoration'): [dict(samples(900, count=1)[0], hps=22)],
        })
        result = build_ptr_dps_rankings_payload(PtrMplusConfig(), as_of=NOW, samples_by_scope={
            'overall': selected, f'dungeon:{STONECORE}': {('Rogue', 'Subtlety'): selected['Rogue', 'Subtlety']},
        })
        dps = result['rankings']['overall']
        self.assertEqual([item['tier'] for item in dps], ['—', 'S', 'A', 'B', 'C', 'D', 'E', 'F'])
        self.assertEqual((dps[0]['rank'], dps[0]['average_ratio'], dps[0]['low_sample']), (1, 100, True))
        fire = next(item for item in dps if item['spec_name'] == 'Fire')
        self.assertEqual([fire[key] for key in ('average_dps', 'median_dps', 'lower_dps', 'highest_dps',
                                               'avg_keystone_level', 'average_ratio')], [110, 110, 70, 150, 17, 22])
        self.assertIn('/wow_icons_oss/large/', fire['icon_url'])
        self.assertEqual(fire['detail_url'], '/portal/ptr/spec/Mage/Fire/')
        self.assertEqual(result['role_rankings']['tank']['overall'][0]['spec_name'], 'Protection')
        self.assertEqual(result['role_rankings']['healer']['overall'][0]['average_hps'], 22)
        self.assertEqual(result['role_rankings']['healer']['overall'][0]['tier'], 'S')
        self.assertEqual(result['rankings'][f'dungeon:{STONECORE}'][0]['tier'], 'S')
        self.assertEqual(len(result['scopes']), 1 + len(DEFAULT_PTR_DUNGEON_TIMERS))
        self.assertEqual(result['scopes'][0]['sample_count'], 42)
        self.assertTrue(result['scopes'][0]['has_samples'])
        self.assertEqual(sum(scope['has_samples'] for scope in result['scopes']), 2)
        self.assertEqual(result['summary'], dict(total_fights=5, total_samples=42, dps_spec_count=8, all_spec_count=10))
        self.assertEqual(result['method']['aggregation_weight'], 'selection_score')
        self.assertEqual(result['method']['dedup_scope'], 'per_spec_dungeon_character')
        self.assertIs(result['method']['dedup_ignores_region'], True)
        self.assertEqual(result['source_updated_at'], NOW.isoformat())


class PtrSnapshotTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = self.settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.config = get_ptr_mplus_config()

    def sample(self, code, *, player='样本玩家', actor_id=1, class_name='Mage', spec_name='Fire',
               fight_id=1, dungeon=IRON_DOCKS, dps=120, level=15, age=0, zone_id=64):
        fight, _ = PtrMplusFight.objects.get_or_create(
            report_code=code, fight_id=fight_id, defaults=dict(zone_id=zone_id, encounter_id=dungeon,
                fight_started_at=NOW - timedelta(days=age), keystone_level=level,
                keystone_time_ms=123400, rating=200, fetch_status='fetched'),
        )
        return PtrMplusSample.objects.create(
            fight=fight, actor_id=actor_id, class_name=class_name, spec_name=spec_name,
            role=SPEC_ROLE[class_name, spec_name], character_name=player, region='US', realm='测试服',
            dps=dps, active_dps=dps + 15, item_level=380, has_combatant_info=True,
        )

    def test_published_scopes_reselect_and_spec_index_contains_all_40_specs(self):
        self.sample('iron', dps=100)
        self.sample('iron-repeat', dps=1000, age=1)
        self.sample('stone', dps=250, level=17, dungeon=STONECORE)
        self.sample('stone', player='其他职业', actor_id=2, class_name='Druid', spec_name='Guardian',
                    dps=40, level=17, dungeon=STONECORE)
        self.sample('retail', player='正式服玩家', dps=2000, zone_id=60)
        self.sample('other', player='第二输出', actor_id=7, dps=150, age=2)
        retail = ptr_mplus_snapshot_dir().parent / '60' / 'dps-rankings.json'
        retail.parent.mkdir(parents=True)
        retail.write_bytes(b'retail')

        published = publish_ptr_mplus_snapshots(self.config, as_of=NOW)
        with self.assertNumQueries(0):
            result = load_ptr_dps_rankings()
            index = load_ptr_spec_index()
            fire = load_ptr_spec_summary('mage', 'fire')
            empty = load_ptr_spec_summary('DeathKnight', 'Frost')
            self.assertIsNone(load_ptr_spec_summary('../Mage', 'Fire'))
            self.assertIsNone(load_ptr_spec_summary('Mage', 'Holy'))
        self.assertEqual(retail.read_bytes(), b'retail')
        self.assertEqual((published['total_fights'], published['total_samples'], published['covered_specs']), (3, 4, 2))
        self.assertEqual(len(index['specs']), 40)
        self.assertEqual([group['class_name'] for group in index['classes']], list(CLASS_SPEC_MAP))
        self.assertEqual(len(list(ptr_mplus_snapshot_dir().glob('*/*/summary.json'))), 40)
        expected_overall = (250 * (1.25 ** 2) + 100 * 1.0 + 150 * (0.8 ** 2)) / (1.25 ** 2 + 1.0 + 0.8 ** 2)
        expected_iron = (100 * 1.0 + 150 * (0.8 ** 2)) / (1.0 + 0.8 ** 2)
        self.assertAlmostEqual(result['rankings']['overall'][0]['average_dps'], expected_overall, places=9)
        iron = result['rankings'][f'dungeon:{IRON_DOCKS}'][0]
        stone = result['rankings'][f'dungeon:{STONECORE}'][0]
        self.assertEqual(iron['sample_size'], 2)
        self.assertAlmostEqual(iron['average_dps'], expected_iron, places=9)
        self.assertEqual((stone['sample_size'], stone['average_dps']), (1, 250))
        self.assertEqual(result['rankings']['overall'][0]['dungeon_breakdown'], [
            dict(encounter_id=IRON_DOCKS, dungeon_name='钢铁码头', count=2),
            dict(encounter_id=STONECORE, dungeon_name='巨石之核', count=1),
        ])
        self.assertAlmostEqual(fire['dps']['avg'], expected_overall, places=9)
        self.assertEqual(fire['dps']['avg'], result['rankings']['overall'][0]['average_dps'])
        self.assertEqual([run['report_code'] for run in fire['selected_runs']], ['stone', 'iron', 'other'])
        self.assertEqual(fire['selected_runs'][0]['wcl_url'], 'https://www.warcraftlogs.com/reports/stone#fight=1')
        self.assertEqual(fire['selected_runs'][0]['clear_time_fmt'], '2:03')
        self.assertEqual((empty['sample_size'], empty['selected_runs'], empty['talent_version_available']), (0, [], False))
        self.assertEqual(result['generated_at'], index['generated_at'])

        self.config.cutoff_at = NOW + timedelta(minutes=5)
        publish_ptr_spec_stats(self.config, as_of=NOW)
        self.assertEqual(load_ptr_spec_summary('Mage', 'Fire')['sample_size'], 0)

    def test_overall_and_dungeon_rankings_apply_independent_spec_caps(self):
        self.config.dungeon_timers_json = {
            str(dungeon): DEFAULT_PTR_DUNGEON_TIMERS[str(dungeon)] for dungeon in (IRON_DOCKS, STONECORE)
        }
        for dungeon, level in ((IRON_DOCKS, 22), (STONECORE, 15)):
            for i in range(22):
                self.sample(f'{dungeon}-{i}', dungeon=dungeon, level=level, player=f'角色{i + 1}', dps=200 - i)
            self.sample(f'{dungeon}-repeat', dungeon=dungeon, level=level, player='角色0', dps=100)
        self.sample('iron-best', dungeon=IRON_DOCKS, level=22, player='角色0', dps=201)
        self.sample('stone-best', dungeon=STONECORE, level=23, player='角色0', dps=80)
        self.sample('tank', dungeon=STONECORE, class_name='Druid', spec_name='Guardian')
        self.sample('outside-season', dungeon=900, level=25, dps=5000)

        with self.assertNumQueries(1):
            by_scope = select_ptr_rankings_samples(self.config, as_of=NOW)
        overall = select_all_spec_samples_from_db(self.config, as_of=NOW)
        self.assertEqual(by_scope['overall'], overall)
        payload = build_ptr_dps_rankings_payload(self.config, as_of=NOW)
        self.assertEqual(payload['method']['sample_cap_per_spec'], 20)
        self.assertNotIn('overall_sample_cap_per_spec', payload['method'])
        self.assertEqual(payload['summary']['total_samples'], 21)
        fire_rank = payload['rankings']['overall'][0]
        self.assertEqual((fire_rank['sample_size'], fire_rank['sample_cap']), (20, 20))
        self.assertEqual([row['count'] for row in fire_rank['dungeon_breakdown']], [19, 1])
        for dungeon in (IRON_DOCKS, STONECORE):
            single = select_all_spec_samples_from_db(self.config, as_of=NOW, encounter_id=dungeon)
            with self.subTest(dungeon=dungeon):
                self.assertEqual(by_scope[f'dungeon:{dungeon}'], single)
                board = payload['rankings'][f'dungeon:{dungeon}'][0]
                self.assertEqual((board['sample_size'], board['sample_cap']), (20, 20))

        self.assertEqual(publish_ptr_mplus_snapshots(self.config, as_of=NOW)['total_samples'], 21)
        self.assertEqual(load_ptr_dps_rankings(), payload)
        self.assertEqual(publish_ptr_spec_stats(self.config, as_of=NOW)['total_samples'], 21)
        fire = load_ptr_spec_summary('Mage', 'Fire')
        runs = [row['report_code'] for row in fire['selected_runs']]
        self.assertEqual(runs, ['stone-best', 'iron-best', *(f'{IRON_DOCKS}-{i}' for i in range(18))])
        self.assertEqual((fire['sample_size'], fire['sample_cap']), (20, 20))
        self.assertEqual(fire['dps']['avg'], fire_rank['average_dps'])
        index = load_ptr_spec_index()
        self.assertEqual(next(row['coverage'] for row in index['specs'] if row['spec_name'] == 'Fire'), '20/20')

    def test_exact_wcl_facts_ptr_talent_nodes_and_item_display(self):
        spec = dict(class_name='Druid', spec_name='Balance')
        first = self.sample('first', **spec, dps=100, level=23, age=6)
        first.realm, first.region = '', 'cn'
        first.save(update_fields=['realm', 'region'])
        self.sample('second', **spec, player='第二样本', dps=200)
        build = '12.2.0.71269'
        retail, _ = WowTalentVersion.objects.update_or_create(
            key='retail', defaults=dict(branch='retail', is_active=True, status='active'))
        ptr, _ = WowTalentVersion.objects.update_or_create(
            key='ptr', defaults=dict(branch='ptr', is_active=True, status='active', current_build=build))
        for version, name, hero_name in ((retail, '正式服节点', '正式服英雄树'), (ptr, '测试服节点', '测试服英雄树')):
            WowTalentNodeMetadata.objects.create(
                talent_version=version, **spec, tree_type='hero', node_id=3001, spell_id=9001, talent_id=5001,
                db2_subtree_id=24, source='db2', name='Hero Ability', name_zh=name, row=1, column=1,
            )
            WowTalentNodeMetadata.objects.create(
                talent_version=version, **spec, tree_type='hero_anchor', node_id=3002, spell_id=9002, talent_id=5002,
                db2_subtree_id=24, source='db2', name="Elune's Chosen", name_zh=hero_name,
            )
            for offset, tree in ((3, 'class'), (4, 'spec')):
                WowTalentNodeMetadata.objects.create(
                    talent_version=version, **spec, tree_type=tree, node_id=3000 + offset,
                    spell_id=9000 + offset, talent_id=5000 + offset, source='db2', name=tree, row=1, column=1,
                )
        helm = WowItemSnapshot.objects.create(item_id=500, name_zh='正式服头盔', description_zh='正式服物品说明')
        WowItemSnapshot.objects.create(item_id=501, name_zh='正式服专用饰品', description_zh='正式服饰品说明')
        WowItemSnapshot.objects.create(item_id=502, metadata={'branch_display': {'ptr': {'name_zh': '测试服宝石'}}})
        WowItemSnapshot.objects.create(item_id=503, enchantment_id=8050, name_zh='正式服附魔',
                                       metadata={'branch_display': {'ptr': {'enchantment_id': 8050, 'name_zh': '测试服附魔'}}})
        season = SeasonMeta.objects.create(
            season_key=PTR_SEASON, season_name='PTR', is_active=False, game_build=build, gear_sync_status='ready',
            gear_batch_key=f'ptr-12.2:{build}:fixture', gear_sync_report={'preview_digest': 'fixture'},
            mplus_zone_id=64, raid_zone_id=0,
        )
        WowItemVariantSnapshot.objects.create(
            item=helm, season=season, batch_key=season.gear_batch_key, variant_key='helm',
            data_branch='ptr', game_build=build, variant_type='drop_equipment', item_level=380, bonus_ids=[41],
            stats_json={'haste': 14}, metadata={'ptr_item': {'name': 'Helm', 'name_zh': '头盔原名'},
                'ptr_localization': {'name_zh': '测试服头盔', 'description_zh': '测试服物品说明'}},
        )
        event = dict(fight=1, sourceID=1, source={'id': 1, 'name': '样本玩家', 'server': ''}, specID=102,
                     race='NightElf', critSpell=200, hasteSpell=300, gear=[
                {'id': 500, 'slot': 0, 'itemLevel': 380, 'bonusIDs': [41], 'gems': [{'id': 502}], 'permanentEnchant': 8050},
                {'id': 501, 'slot': 12, 'itemLevel': 380},
            ], talentTree=[{'id': 3000 + offset, 'rank': 1, 'spellID': 9000 + offset} for offset in (1, 3, 4)])
        persist_events('first', {1: [event]}, fetched_at=NOW)
        impostor = dict(event, sourceID=3, source={'id': 3, 'name': '第二样本', 'server': '测试服'}, critSpell=9999)
        persist_events('second', {1: [impostor]}, fetched_at=NOW)
        for code, actor, payload in (('first', 1, {'food': [451921]}), ('second', 1, {'food': []}),
                                     ('second', 3, {'food': [451921]})):
            WclConsumableObservation.objects.create(report_code=code, fight_id=1, actor_id=actor, payload=payload)

        publish_ptr_spec_stats(self.config, as_of=NOW)
        stats = load_ptr_spec_summary('Druid', 'Balance')
        self.assertEqual(stats['talent_version']['current_build'], build)
        self.assertEqual(stats['talent_version']['branch'], 'ptr')
        self.assertEqual(stats['talent_sample_size'], 1)
        self.assertEqual(stats['talent_popularity']['9001']['name'], '测试服节点')
        trees = stats['talent_popularity_tree']['render_model']['trees']
        self.assertEqual(next(tree for tree in trees if tree['tree_type'] == 'hero')['title'], '测试服英雄树')
        self.assertIn('测试服英雄树', json.dumps(stats['talent_build_popularity'], ensure_ascii=False))
        gear = stats['gear_popularity']['头盔'][0]
        self.assertEqual((gear['display_name'], gear['pct']), ('测试服头盔', 50))
        self.assertIn('+14 急速', gear['tooltip'])
        self.assertEqual(stats['trinket_popularity']['singles'][0]['display_name'], '#501')
        self.assertEqual(stats['gem_popularity'][0]['display_name'], '测试服宝石')
        self.assertEqual(stats['enchant_popularity'][0]['enchants'][0]['display_name'], '测试服附魔')
        food = next(row for row in stats['consumables'] if row['key'] == 'food')
        self.assertEqual((food['samples'], food['rows'][0]['pct']), (2, 50))
        crit = next(row for row in stats['secondary_stats'] if row['key'] == 'crit')
        self.assertEqual((crit['sample_size'], crit['rating']['avg']), (1, 200))
        self.assertEqual(stats['race_distribution'][0]['count'], 1)
        self.assertAlmostEqual(stats['dps']['avg'], (100 * 1.0 + 200 * (0.8 ** 2)) / (1.0 + 0.8 ** 2), places=9)
        self.assertNotIn('正式服', json.dumps(stats, ensure_ascii=False))

        ptr.is_active = False
        ptr.save(update_fields=['is_active'])
        publish_ptr_spec_stats(self.config, as_of=NOW)
        stats = load_ptr_spec_summary('Druid', 'Balance')
        self.assertEqual((stats['talent_version_available'], stats['talent_sample_size']), (False, 0))
        self.assertNotIn('talent_popularity_tree', stats)
        self.assertEqual(stats['gear_popularity']['头盔'][0]['display_name'], '测试服头盔')

    def test_ptr_reference_stats_wago_set_and_temporary_enchants_in_snapshot(self):
        self.sample('ptr-reference', class_name='Druid', spec_name='Balance')
        build = '12.2.0.71269'
        season = SeasonMeta.objects.create(
            season_key=PTR_SEASON, season_name='PTR', is_active=False, game_build=build, gear_sync_status='ready',
            gear_batch_key=f'ptr-12.2:{build}:reference', gear_sync_report={'preview_digest': 'fixture'},
            mplus_zone_id=64, raid_zone_id=0,
        )
        trinket = WowItemSnapshot.objects.create(item_id=282514, name_zh='正式服饰品', description_zh='正式服特效')
        effects = [{'description': 'Equip: Gain 100 Haste.'}]
        for key, level, stats, effect_rows in (
            ('incomplete-nearest', 325, {}, []),
            ('second-reference', 390, {'haste': 1000}, effects),
            ('ptr2-tooltip:389', 389, {'haste': 123, 'intellect': 251}, effects),
        ):
            WowItemVariantSnapshot.objects.create(
                item=trinket, season=season, batch_key=season.gear_batch_key, variant_key=key,
                data_branch='ptr', game_build=build, variant_type='drop_equipment', item_level=level, bonus_ids=[41],
                stats_json=stats, effects_json=effect_rows,
                metadata={'ptr_item': {'name': 'Reference Trinket', 'name_zh': '先驱的星蚀玛瑙'},
                          'variant_scope': 'ptr-2-default'},
            )
        WowItemSnapshot.objects.create(item_id=281847, name_zh='正式服头盔', metadata={'branch_display': {'ptr': {
            'name_zh': '测试服套装头盔', 'source': 'wago_item_sparse_xptr', 'icon': '8063298',
            'stat_types': [
                {'key': 'stamina', 'weight': 100}, {'key': 'stragiint', 'weight': 75},
                {'key': 'haste', 'weight': 50}, {'key': 'crit', 'weight': 20},
            ],
            'set_name': '测试服套装', 'set_bonuses': [
                {'threshold': 2, 'spec_id': 0, 'text': '提高急速。'},
                {'threshold': 4, 'spec_id': 102, 'text': '星火术伤害提高。'},
                {'threshold': 4, 'spec_id': 105, 'text': '其他专精效果。'},
            ], 'flavor_zh': '铭文记载着星辰的传说。',
        }}})
        WowItemSnapshot.objects.create(item_id=999, enchantment_id=8014, name_zh='正式服附魔',
                                       metadata={'branch_display': {'ptr': {
                                           'enchantment_id': 8014, 'name_zh': '测试服护甲片',
                                       }}})
        event = dict(fight=1, sourceID=1, source={'id': 1, 'name': '样本玩家', 'server': '测试服'},
                     specID=102, gear=[
                         {'id': 282514, 'slot': 12, 'itemLevel': 324, 'bonusIDs': [99]},
                         {'id': 281847, 'slot': 0, 'itemLevel': 324, 'permanentEnchant': 8014},
                         {'id': 218, 'slot': 15, 'temporaryEnchant': 8052},
                     ])
        persist_events('ptr-reference', {1: [event]}, fetched_at=NOW)
        WclConsumableObservation.objects.create(report_code='ptr-reference', fight_id=1, actor_id=1,
                                                payload={'weapon': [8052]})
        source = 'https://wow.zamimg.com/images/wow/icons/medium/8063298.jpg'
        asset = 'https://oss.wowdaily.cn/site-images/v1/example.jpg'
        with patch('botend.services.ptr_item_reference.matched_effect',
                   return_value={'zh': '装备：提高100点急速。', 'source': 'official'}), patch(
            'botend.services.site_image_assets.exact_receipt_url',
            side_effect=lambda url: asset if url == source else '',
        ):
            publish_ptr_spec_stats(self.config, as_of=NOW)
        stats = load_ptr_spec_summary('Druid', 'Balance')
        reference = stats['trinket_popularity']['singles'][0]
        self.assertTrue(reference['reference_variant'])
        self.assertEqual(reference['reference_item_level'], 389)
        self.assertEqual(reference['tooltip'].splitlines()[0], 'PTR 参考属性（装等 389 · 日志装等 324）')
        for text in ('+251 智力', '+123 急速', '装备：提高100点急速。'):
            self.assertIn(text, reference['tooltip'])
        helm = stats['gear_popularity']['头盔'][0]
        self.assertEqual(helm['icon_url'], asset)
        for text in ('物品等级 324', '属性组成：耐力 · 智力 · 急速（高） / 暴击（低）',
                     '套装：测试服套装', '2 件套：提高急速。', '4 件套：星火术伤害提高。', '铭文记载着星辰的传说。'):
            self.assertIn(text, helm['tooltip'])
        self.assertNotIn('其他专精效果', helm['tooltip'])
        self.assertEqual([row['enchantment_id'] for slot in stats['enchant_popularity'] for row in slot['enchants']], [8014])
        weapon = next(row for row in stats['consumables'] if row['key'] == 'weapon')
        self.assertEqual(weapon['rows'][0]['name'], '萨拉斯凤凰之油')
        self.assertNotIn('正式服', json.dumps(stats, ensure_ascii=False))

    def test_atomic_file_replacement_and_invalid_json(self):
        self.assertIsNone(load_ptr_dps_rankings())
        publish_ptr_mplus_snapshots(self.config, as_of=NOW)
        path = ptr_mplus_snapshot_dir() / 'dps-rankings.json'
        before = path.read_bytes()
        with patch('botend.services.mplus_dps_rankings_service.os.replace', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                publish_ptr_dps_rankings(self.config, as_of=NOW + timedelta(minutes=1))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob('.tmp*')), [])
        path.write_bytes(b'{invalid')
        (path.parent / 'index.json').write_bytes(b'{"branch":"retail"}')
        (path.parent / 'Mage' / 'Fire' / 'summary.json').write_bytes(b'[]')
        self.assertIsNone(load_ptr_dps_rankings())
        self.assertIsNone(load_ptr_spec_index())
        self.assertIsNone(load_ptr_spec_summary('Mage', 'Fire'))

    def test_snapshots_generated_with_per_dungeon_caps_wait_for_recompute(self):
        self.sample('available')
        publish_ptr_mplus_snapshots(self.config, as_of=NOW)
        directory = ptr_mplus_snapshot_dir()
        for relative_path, key, value in (
            ('dps-rankings.json', 'overall_sample_cap_per_spec', 160),
            ('index.json', 'sample_cap_per_dungeon', 20),
            ('Mage/Fire/summary.json', 'sample_cap_per_dungeon', 20),
        ):
            path = directory / relative_path
            payload = json.loads(path.read_text(encoding='utf-8'))
            (payload['method'] if relative_path == 'dps-rankings.json' else payload)[key] = value
            path.write_text(json.dumps(payload), encoding='utf-8')
        self.assertIsNone(load_ptr_dps_rankings())
        self.assertIsNone(load_ptr_spec_index())
        self.assertIsNone(load_ptr_spec_summary('Mage', 'Fire'))

    def test_cli_recompute_normal_skip_and_monitor_publish(self):
        self.sample('available')
        task = MonitorTask.objects.create(name='PtrMplusMonitor', target='')
        command = 'botend.management.commands.sync_ptr_mplus_stats'
        with patch(f'{command}.sync_ptr_mplus', return_value={'enabled': True}) as sync, \
             patch(f'{command}.monitor_task_execution', side_effect=lambda _name: nullcontext()) as admission:
            with patch('botend.services.ptr_mplus_spec_stats.timezone.now', return_value=NOW):
                output = StringIO()
                call_command('sync_ptr_mplus_stats', '--recompute-only', stdout=output)
                self.assertEqual(json.loads(output.getvalue())['publish']['total_samples'], 1)
                sync.assert_not_called()
                admission.assert_called_once_with('PtrMplusMonitor')
                with self.assertRaises(CommandError):
                    call_command('sync_ptr_mplus_stats', '--recompute-only', '--summary-only')
                for args in (['--skip-publish'], ['--dry-run'], []):
                    output = StringIO()
                    call_command('sync_ptr_mplus_stats', *args, stdout=output)
                    self.assertEqual('publish' in json.loads(output.getvalue()), not args)
                self.assertEqual(sync.call_count, 3)

        monitor = PtrMplusMonitor(None, task)
        with patch('botend.controller.plugins.portal.PtrMplusMonitor.sync_ptr_mplus', return_value={'enabled': True}), \
             patch('botend.services.ptr_mplus_spec_stats.timezone.now', return_value=NOW):
            self.assertTrue(monitor.scan())
        task.refresh_from_db()
        self.assertEqual(json.loads(task.flag)['publish']['total_specs'], 40)
        self.assertEqual(load_ptr_spec_index()['total_samples'], 1)
