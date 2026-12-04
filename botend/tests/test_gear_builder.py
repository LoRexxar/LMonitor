import base64
import gzip
import importlib
import json
import tempfile
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps as django_apps
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from botend.models import (
    SeasonMeta,
    GearBuilderShareLink,
    GearBuilderUserLoadout,
    SimcBenchmarkCandidate,
    SimcBenchmarkPanel,
    SimcMasteryCoefficient,
    SimcSecondaryStatRule,
    WowItemSnapshot,
    WowItemVariantSnapshot,
    WowTalentVersion,
    WowDataUpdateState,
)
from botend.management.commands.sync_gear_builder_catalog import Command as SyncGearBuilderCatalogCommand
from botend.services.gear_builder import (
    SPEC_WEAPON_INVENTORY_TYPES,
    active_season,
    catalog_context,
    catalog_snapshot_items,
    spec_matches,
    stats_for_identity,
)
from botend.constants.wow import CLASS_SPEC_MAP
from botend.services.gear_builder_catalog_source import CatalogSourceError, CurrentGearCatalogSource, _tooltip_details
from botend.services.gear_builder_icon_sync import GearBuilderIconSync


class GearBuilderTestDataMixin:
    def setUp(self):
        super().setUp()
        SimcSecondaryStatRule.objects.update_or_create(
            class_name='warrior',
            defaults={
                'crit_per_percent': 46,
                'haste_per_percent': 44,
                'mastery_per_percent': 46,
                'versatility_per_percent': 54,
            },
        )
        SimcMasteryCoefficient.objects.update_or_create(
            spec='fury', defaults={'mastery_coefficient': 1.4},
        )
        self.season = SeasonMeta.objects.create(
            season_key='midnight-s2-test',
            season_name='午夜 S2 测试',
            is_active=True,
            mplus_zone_id=1,
            raid_zone_id=2,
            game_build='12.1.0.99999',
            gear_batch_key='test-batch',
            gear_sync_status='ready',
            gear_sync_report={
                'catalog_rules': {
                    'socket_additions': [
                        {'slot': 'head', 'max_additional': 1, 'source': 'great_vault'},
                        {'slot': 'wrists', 'max_additional': 1, 'source': 'great_vault'},
                        {'slot': 'waist', 'max_additional': 1, 'source': 'great_vault'},
                        {'slot': 'neck', 'max_additional': 1, 'source': 'socket_item'},
                        {'slot': 'finger', 'max_additional': 1, 'source': 'socket_item'},
                    ],
                    'add_socket_item': {'name': '辉耀珠宝钳'},
                },
            },
        )
        self.helm = WowItemSnapshot.objects.create(
            item_id=10001,
            name='Rift Helm',
            name_zh='裂隙头盔',
            description_zh='装备：测试装备特效。',
            icon='inv_helmet_01',
            quality=4,
            catalog_type='equipment',
            slot_key='head',
            item_class_id=4,
            item_subclass_id=4,
            inventory_type=1,
            armor_type='板甲',
            eligible_specs=['Warrior:Fury'],
        )
        self.hero = WowItemVariantSnapshot.objects.create(
            item=self.helm,
            season=self.season,
            batch_key='test-batch',
            game_build='12.1.0.99999',
            variant_key='hero-2',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=710,
            upgrade_track='hero',
            track_rank=2,
            track_max_rank=6,
            compatible_slots=['head'],
            socket_count=1,
            socket_types=['prismatic'],
            stats_json={'strength': 900, 'stamina': 4000, 'crit': 315, 'haste': 315},
            effects_json=[{'description_zh': '装备：攻击有几率开启裂隙。'}],
            source_json=[{'type': 'raid', 'instance_zh': '测试团本', 'difficulty_zh': '英雄'}],
        )
        self.myth = WowItemVariantSnapshot.objects.create(
            item=self.helm,
            season=self.season,
            batch_key='test-batch',
            game_build='12.1.0.99999',
            variant_key='myth-1',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=720,
            upgrade_track='myth',
            track_rank=1,
            track_max_rank=6,
            compatible_slots=['head'],
            stats_json={'strength': 1000, 'stamina': 4500, 'crit': 350, 'haste': 350},
            source_json=[{'type': 'raid', 'instance_zh': '测试团本', 'difficulty_zh': '史诗'}],
        )
        self.crafted_item = WowItemSnapshot.objects.create(
            item_id=10002,
            name='Forged Helm',
            name_zh='锻造头盔',
            catalog_type='crafted_equipment',
            slot_key='head',
            item_class_id=4,
            item_subclass_id=4,
            inventory_type=1,
            armor_type='板甲',
            metadata={'crafting_reagent_slot_ids': [100]},
        )
        self.crafted = WowItemVariantSnapshot.objects.create(
            item=self.crafted_item,
            season=self.season,
            batch_key='test-batch',
            game_build='12.1.0.99999',
            variant_key='crafted-q5-720',
            variant_type=WowItemVariantSnapshot.TYPE_CRAFTED_EQUIPMENT,
            item_level=720,
            crafting_quality=5,
            compatible_slots=['head'],
            stats_json={'strength': 1000, 'stamina': 4500, 'secondary_total': 700},
            crafting_options={
                'stat_count': 2,
                'stat_pool': ['crit', 'haste', 'mastery', 'versatility'],
                'secondary_total': 700,
            },
            source_json=[{'type': 'crafted', 'profession_zh': '锻造'}],
        )
        self.embellishment_item = WowItemSnapshot.objects.create(
            item_id=10003,
            name='Rift Lining',
            name_zh='裂隙内衬',
            catalog_type='embellishment',
        )
        self.embellishment = WowItemVariantSnapshot.objects.create(
            item=self.embellishment_item,
            season=self.season,
            batch_key='test-batch',
            variant_key='embellishment',
            variant_type=WowItemVariantSnapshot.TYPE_EMBELLISHMENT,
            compatible_slots=['head', 'chest'],
            effects_json=[{'description_zh': '装备：获得裂隙之力。'}],
            unique_group='embellishment-limit',
            max_equipped=2,
            metadata={'reagent_slot_ids': [100]},
            source_json=[{'type': 'profession', 'profession_zh': '裁缝'}],
        )
        self.gem_item = WowItemSnapshot.objects.create(
            item_id=10004,
            name='Quick Gem',
            name_zh='迅捷宝石',
            catalog_type='gem',
            quality=4,
        )
        self.gem = WowItemVariantSnapshot.objects.create(
            item=self.gem_item,
            season=self.season,
            batch_key='test-batch',
            variant_key='gem-q3',
            variant_type=WowItemVariantSnapshot.TYPE_GEM,
            crafting_quality=2,
            compatible_slots=['head', 'finger'],
            stats_json={'haste': 120},
            metadata={'simc_name': 'quick_gem_2'},
            source_json=[{'type': 'profession', 'profession_zh': '珠宝加工'}],
        )
        self.enchant_item = WowItemSnapshot.objects.create(
            item_id=10005,
            name='Helm Enchant',
            name_zh='头部附魔',
            catalog_type='enchant',
            enchantment_id=8001,
            quality=4,
        )
        self.enchant = WowItemVariantSnapshot.objects.create(
            item=self.enchant_item,
            season=self.season,
            batch_key='test-batch',
            variant_key='enchant-q3',
            variant_type=WowItemVariantSnapshot.TYPE_ENCHANT,
            crafting_quality=2,
            compatible_slots=['head'],
            stats_json={'crit': 100},
            metadata={'simc_name': 'helm_enchant_2'},
            source_json=[{'type': 'profession', 'profession_zh': '附魔'}],
        )


class GearBuilderApiTests(GearBuilderTestDataMixin, TestCase):
    def encoded_share_code(self):
        payload = {
            'v': 4,
            'c': 'Warrior',
            's': 'Fury',
            'b': 'test-batch',
            'u': ['head', 'equipment', 'editor', 'browser'],
            'e': [['head', self.helm.item_id, self.hero.variant_key, [], 0, [], 0, 0]],
        }
        compressed = gzip.compress(json.dumps(payload, separators=(',', ':')).encode('utf-8'))
        return 'z' + base64.urlsafe_b64encode(compressed).decode('ascii').rstrip('=')

    def test_page_explains_equipment_only_stats_above_stat_grid(self):
        page = self.client.get('/portal/gear-builder/')
        notice = '以下属性为装备属性换算，不包括职业天赋中的赠送属性'
        self.assertContains(page, notice, count=2)
        html = page.content.decode()
        self.assertLess(html.index(notice), html.index('id="gear-stat-grid"'))
        self.assertGreater(html.index(notice), html.index('当前配装属性'))
        self.assertGreater(html.rindex(notice), html.index('战斗属性'))
        self.assertLess(html.rindex(notice), html.index('id="gear-preview-stats"'))

    def test_page_and_bootstrap_expose_current_catalog(self):
        page = self.client.get('/portal/gear-builder/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '职业配装器')
        self.assertContains(page, 'gear_builder.js')

        response = self.client.get('/portal/api/gear-builder/bootstrap/')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['success'])
        self.assertTrue(payload['catalog']['available'])
        self.assertEqual(payload['catalog']['batch_key'], 'test-batch')
        self.assertEqual(payload['rules']['share_version'], 4)
        self.assertEqual(len(payload['slots']), 16)
        self.assertEqual(
            [row['slot'] for row in payload['rules']['socket_additions']],
            ['head', 'wrists', 'waist'],
        )
        conversion = payload['rules']['secondary_stat_conversion']['Warrior:Fury']
        self.assertEqual(conversion['crit_per_percent'], 46)
        self.assertEqual(conversion['haste_per_percent'], 44)
        self.assertEqual(conversion['mastery_per_percent'], 46)
        self.assertEqual(conversion['versatility_per_percent'], 54)
        self.assertEqual(conversion['mastery_coefficient'], 1.4)

    def test_bootstrap_recovers_socket_rules_lost_by_old_tooltip_repair(self):
        self.season.gear_sync_report = {'tooltip_repair': {'failed': 0}}
        self.season.save(update_fields=['gear_sync_report'])
        payload = self.client.get('/portal/api/gear-builder/bootstrap/').json()
        self.assertEqual(payload['rules']['socket_additions'], [
            {'slot': slot, 'max_additional': 1, 'source': 'socket_item'}
            for slot in ('head', 'wrists', 'waist')
        ])

    def test_bootstrap_respects_explicitly_disabled_socket_rules_and_unknown_builds(self):
        self.season.gear_sync_report = {'catalog_rules': {'socket_additions': []}}
        self.season.save(update_fields=['gear_sync_report'])
        self.assertEqual(self.client.get('/portal/api/gear-builder/bootstrap/').json()['rules']['socket_additions'], [])
        self.season.gear_sync_report = {}
        self.season.game_build = '13.0.0.99999'
        self.season.save(update_fields=['gear_sync_report', 'game_build'])
        self.assertEqual(self.client.get('/portal/api/gear-builder/bootstrap/').json()['rules']['socket_additions'], [])

    def test_catalog_selection_ignores_newer_active_season_without_real_batch(self):
        staged = SeasonMeta.objects.create(
            season_key='mn-s2-staged', season_name='错误的重复活跃赛季',
            is_active=True, mplus_zone_id=3, raid_zone_id=4,
            gear_batch_key='', gear_sync_status='',
        )

        selected = active_season()

        self.assertEqual(selected.pk, self.season.pk)
        self.assertNotEqual(selected.pk, staged.pk)

    def test_catalog_context_rejects_pointer_without_matching_variants(self):
        self.season.gear_batch_key = 'missing-batch'
        self.season.gear_sync_status = 'ready'
        self.season.save(update_fields=['gear_batch_key', 'gear_sync_status'])

        context = catalog_context(self.season)

        self.assertFalse(context['available'])
        self.assertEqual(context['sync_status'], 'missing_batch')

    def test_catalog_groups_legal_variants_and_filters_spec_slot_and_source(self):
        response = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'source': 'raid',
        })
        self.assertEqual(response.status_code, 200)
        rows = response.json()['items']
        self.assertEqual([row['item_id'] for row in rows], [10001])
        self.assertEqual({row['track'] for row in rows[0]['variants']}, {'hero', 'myth'})
        hero = next(row for row in rows[0]['variants'] if row['track'] == 'hero')
        self.assertIn('物品等级 710', hero['tooltip'])
        self.assertIn('+900 力量', hero['tooltip'])
        self.assertIn('装备：攻击有几率开启裂隙。', hero['tooltip'])

        wrong_spec = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Mage', 'spec': 'Fire', 'slot': 'head',
        }).json()
        self.assertNotIn(10001, [row['item_id'] for row in wrong_spec['items']])

        self.helm.eligible_specs = []
        self.helm.allowable_class_mask = 128
        self.helm.save(update_fields=['eligible_specs', 'allowable_class_mask'])
        wrong_class_mask = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head',
        }).json()
        self.assertNotIn(10001, [row['item_id'] for row in wrong_class_mask['items']])

    def test_catalog_does_not_hydrate_journal_evidence(self):
        from django.db.models.signals import post_init
        journal = WowItemVariantSnapshot.objects.create(
            item=self.helm, season=self.season, batch_key='test-batch',
            variant_key='journal-hydration-regression',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=690, compatible_slots=['head'],
            stats_json={'strength': 700},
            metadata={'difficulty_drop': None, 'evidence': 'captured-payload'},
        )
        loaded = []
        def observe(sender, instance, **kwargs):
            loaded.append(instance.pk)
        post_init.connect(observe, sender=WowItemVariantSnapshot, weak=False)
        try:
            rows = catalog_snapshot_items(
                class_name='Warrior', spec_name='Fury', slot='head', season=self.season,
            )
        finally:
            post_init.disconnect(observe, sender=WowItemVariantSnapshot)
        self.assertNotIn(journal.pk, loaded)
        helm = next(row for row in rows if row['item_id'] == self.helm.item_id)
        self.assertEqual({v['id'] for v in helm['variants']}, {self.hero.pk, self.myth.pk})

    def test_catalog_excludes_journal_difficulty_display_variants(self):
        """手册专用难度变体只服务掉落展示，不能成为配装目录装备。"""
        journal_variant = WowItemVariantSnapshot.objects.create(
            item=self.helm, season=self.season, batch_key='test-batch',
            game_build='12.1.0.99999',
            variant_key='journal-difficulty:retail:12.1.0.99999:1320:16:6:690:aa20aa20aa20aa20aa20',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=690, compatible_slots=['head'],
            stats_json={'strength': 700, 'stamina': 3000},
            effects_json=[{'description': 'Equip: english only effect.'}],
            source_json=[],
            metadata={
                'data_branch': 'retail',
                'difficulty_drop': {'schema': 1, 'difficulty_id': 16, 'item_context': 6,
                                    'instance_id': 1320, 'rule_build': '12.1.0.99999',
                                    'quality': 4, 'provider': 'wago', 'bonus_ids': [1, 2]},
                'tooltip_source': {'provider': 'wowhead', 'url': 'https://nether.wowhead.com/tooltip/item/10001',
                                   'game_build': '', 'data_env': '1', 'response_sha256': 'a' * 64},
            },
        )
        journal_only_item = WowItemSnapshot.objects.create(
            item_id=10021, name='Journal Only Helm', name_zh='手册专属头盔',
            catalog_type='equipment', slot_key='head', item_class_id=4,
            item_subclass_id=4, inventory_type=1, armor_type='板甲',
            eligible_specs=['Warrior:Fury'],
        )
        journal_only_variant = WowItemVariantSnapshot.objects.create(
            item=journal_only_item, season=self.season, batch_key='test-batch',
            game_build='12.1.0.99999',
            variant_key='journal-difficulty:retail:12.1.0.99999:1320:17:4:679:bb20bb20bb20bb20bb20',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=679, compatible_slots=['head'],
            stats_json={'strength': 650, 'stamina': 2900},
            effects_json=[],
            source_json=[],
            metadata={
                'data_branch': 'retail',
                'difficulty_drop': {'schema': 1, 'difficulty_id': 17, 'item_context': 4,
                                    'instance_id': 1320, 'rule_build': '12.1.0.99999',
                                    'quality': 4, 'provider': 'wago', 'bonus_ids': [3, 4]},
            },
        )

        response = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head',
        }).json()
        rows = response['items']
        self.assertNotIn(10021, [row['item_id'] for row in rows])
        helm = next(row for row in rows if row['item_id'] == 10001)
        self.assertEqual(
            {row['id'] for row in helm['variants']}, {self.hero.pk, self.myth.pk},
        )
        snapshot_rows = catalog_snapshot_items(
            class_name='Warrior', spec_name='Fury', slot='head', season=self.season,
        )
        snapshot_helm = next(row for row in snapshot_rows if row['item_id'] == 10001)
        self.assertEqual(
            {variant['id'] for variant in snapshot_helm['variants']},
            {self.hero.pk, self.myth.pk},
        )
        self.assertNotIn(10021, [row['item_id'] for row in snapshot_rows])
        # 专用变体数据本身保持冻结，不受目录筛选影响。
        journal_variant.refresh_from_db()
        journal_only_variant.refresh_from_db()

    def test_retail_catalog_excludes_legacy_ptr_and_journal_display_variants(self):
        item = WowItemSnapshot.objects.create(
            item_id=10022, name='PTR Only Helm', name_zh='PTR专属头盔',
            catalog_type='equipment', slot_key='head', item_class_id=4,
            item_subclass_id=4, inventory_type=1, armor_type='板甲',
            eligible_specs=['Warrior:Fury'],
        )
        WowItemVariantSnapshot.objects.create(
            item=item, season=self.season, batch_key='test-batch',
            game_build='12.1.0.99999', variant_key='ptr-hero-1',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=705, upgrade_track='hero', track_rank=1, track_max_rank=6,
            compatible_slots=['head'], data_branch='ptr',
            stats_json={'strength': 880, 'stamina': 3900},
            effects_json=[{'description_zh': '装备：PTR 测试特效。'}],
            source_json=[{'type': 'raid', 'instance_zh': 'PTR 测试团本'}],
            metadata={'data_branch': 'ptr', 'ptr_preview': True},
        )
        WowItemVariantSnapshot.objects.create(
            item=item, season=self.season, batch_key='test-batch',
            game_build='12.1.0.99999',
            variant_key='journal-difficulty:retail:12.1.0.99999:1320:16:6:690:cc20cc20cc20cc20cc20',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=690, compatible_slots=['head'], data_branch='retail',
            stats_json={'strength': 700, 'stamina': 3000},
            effects_json=[], source_json=[],
            metadata={
                'data_branch': 'retail',
                'difficulty_drop': {'schema': 1, 'difficulty_id': 16, 'item_context': 6,
                                    'instance_id': 1320, 'rule_build': '12.1.0.99999',
                                    'quality': 4, 'provider': 'wago', 'bonus_ids': [5, 6]},
            },
        )

        rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head',
        }).json()['items']
        self.assertNotIn(10022, {row['item_id'] for row in rows})

    def test_ptr_catalog_share_and_saved_loadouts_are_branch_scoped(self):
        from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, PTR_SEASON

        build = '12.2.0.71269'
        batch = PTR_BATCH_PREFIX + build + ':123456789abc'
        ptr_season = SeasonMeta.objects.create(
            season_key=PTR_SEASON, season_name='12.2 PTR', is_active=False, mplus_zone_id=0, raid_zone_id=0,
            game_build=build, gear_batch_key=batch, gear_sync_status='ready', gear_sync_report={'preview_digest': 'proof'},
        )
        active = WowDataUpdateState.objects.create(branch='ptr', published_build=build)
        WowTalentVersion.objects.create(key='ptr-12-2-test', branch='ptr', is_active=True, current_build=build)
        facts = {
            'name': 'PTR Helm', 'name_zh': '测试版头盔', 'description_zh': '只显示 PTR 说明',
            'description': '', 'icon': '', 'quality': 4, 'inventory_type': 1, 'item_class_id': 4,
            'item_subclass_id': 4, 'slot_key': 'head', 'allowable_class_mask': 0, 'eligible_specs': [],
            'catalog_type': 'equipment', 'armor_type': '板甲', 'weapon_type': '', 'unique_group': '',
            'simc_token': '', 'enchantment_id': 0,
        }
        for source_build, key, strength in ((build, 'verified', 222), ('12.1.7.71138', 'old', 99)):
            WowItemVariantSnapshot.objects.create(
                item=self.helm, season=ptr_season, data_branch='ptr', batch_key=batch, game_build=source_build,
                variant_key=key, variant_type='drop_equipment', item_level=380, compatible_slots=['head'],
                stats_json={'strength': strength}, metadata={'ptr_item': facts},
                source_json=[{'type': 'dungeon', 'type_zh': '地下城', 'instance': '斯雷加坚守之地'}],
            )
        legacy = self.client.get('/portal/gear-builder/ptr/?code=abc&branch=retail')
        self.assertRedirects(legacy, '/portal/gear-builder/?code=abc&branch=ptr', fetch_redirect_response=False)
        page = self.client.get('/portal/gear-builder/?branch=ptr')
        self.assertContains(page, 'data-branch="ptr"')
        self.assertNotContains(page, '装等与属性来自 PTR-2')
        root = '/portal/api/gear-builder/'
        snapshot = self.client.get(root + 'catalog/?branch=ptr&snapshot=1&slot=head').json()
        ptr_rows = snapshot['items']
        self.assertEqual([(row['name'], [v['key'] for v in row['variants']]) for row in ptr_rows],
                         [('测试版头盔', ['verified'])])
        self.assertEqual(ptr_rows[0]['variants'][0]['stats']['strength'], 222)
        self.assertEqual(snapshot['source_groups'], {'dungeon': ['dungeon'], 'mythic_plus': ['mythic_plus'], 'raid': ['raid']})
        self.assertEqual(ptr_rows[0]['variants'][0]['sources'][0]['type_zh'], '地下城')
        self.assertTrue(self.client.get(root + 'catalog/?branch=ptr&slot=head&source=dungeon').json()['items'])
        self.assertFalse(self.client.get(root + 'catalog/?branch=ptr&slot=head&exclude_sources=dungeon').json()['items'])
        retail = self.client.get(root + 'catalog/?slot=head').json()['items']
        self.assertIn('裂隙头盔', [row['name'] for row in retail])
        self.assertNotIn('测试版头盔', [row['name'] for row in retail])
        self.assertFalse(self.client.get(root + 'enhancements/?branch=ptr&slot=head').json()['groups']['gems'])
        active.published_build = '12.2.0.71300'
        active.save(update_fields=['published_build'])
        self.assertEqual(self.client.get(root + 'bootstrap/?branch=ptr').json()['catalog']['game_build'], build)

        arguments = {'v': 4, 'c': 'Warrior', 's': 'Fury', 'b': batch,
                     'e': [['head', self.helm.item_id, 'verified', [], 0, [], 0, 0]], 'strict': True}
        share = self.client.post(root + 'resolve-share/?branch=ptr', arguments, content_type='application/json')
        self.assertEqual(share.status_code, 200, share.content)
        self.assertEqual(share.json()['equipment']['head']['variant']['data_branch'], 'ptr')
        self.assertEqual(self.client.post(root + 'resolve-share/', arguments, content_type='application/json').status_code, 400)

        self.client.force_login(get_user_model().objects.create_user(username='branch-loadouts'))
        code = 'j' + base64.urlsafe_b64encode(json.dumps(arguments).encode()).decode().rstrip('=')
        online = root + 'online-loadouts/'
        self.assertEqual(self.client.post(online, {'name': '常用', 'code': self.encoded_share_code()},
                                          content_type='application/json').status_code, 200)
        self.assertEqual(self.client.post(online + '?branch=ptr', {'name': '常用', 'code': code},
                                          content_type='application/json').status_code, 200)
        self.assertEqual(len(self.client.get(online).json()['loadouts']), 1)
        self.assertEqual(self.client.get(online + '?branch=ptr').json()['loadouts'][0]['batch_key'], batch)
        short_root = root + 'short-links/'
        token = self.client.post(short_root + '?branch=ptr', {'code': code},
                                 content_type='application/json').json()['token']
        self.assertEqual(self.client.get(f'{short_root}{token}/').status_code, 404)
        self.assertEqual(self.client.get(f'{short_root}{token}/?branch=ptr').json()['code'], code)

        # The same account and item have distinct owned collections in each branch.
        owned = root + 'owned-items/'
        retail_row = self.client.post(owned, {'variant_id': self.hero.pk}, content_type='application/json').json()['item']
        ptr_row = self.client.post(owned + '?branch=ptr', {'variant_id': ptr_rows[0]['variants'][0]['id']},
                                   content_type='application/json').json()['item']
        self.assertNotEqual(ptr_row['id'], retail_row['id'])
        self.assertEqual([r['id'] for r in self.client.get(owned).json()['items']], [retail_row['id']])
        self.assertEqual([r['id'] for r in self.client.get(owned + '?branch=ptr').json()['items']], [ptr_row['id']])
        self.assertEqual(self.client.delete(f"{owned}{retail_row['id']}/?branch=ptr").status_code, 404)
        self.assertEqual(self.client.delete(f"{owned}{ptr_row['id']}/").status_code, 404)
        self.assertEqual(self.client.delete(f"{owned}{ptr_row['id']}/?branch=ptr").status_code, 200)
        self.assertEqual(self.client.get(owned + '?branch=ptr').json()['items'], [])
        self.assertEqual(self.client.get(owned).json()['items'][0]['id'], retail_row['id'])

    def test_catalog_quick_filters_exclude_sources_and_secondary_stats(self):
        mythic_plus = WowItemVariantSnapshot.objects.create(
            item=self.helm, season=self.season, batch_key='test-batch',
            game_build='12.1.0.99999', variant_key='mythic-plus-mastery',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=715, upgrade_track='hero', track_rank=3, track_max_rank=6,
            compatible_slots=['head'], stats_json={'strength': 950, 'mastery': 320},
            source_json=[{'type': 'mythic_plus', 'instance_zh': '测试大秘境'}],
        )
        without_raid = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'exclude_sources': 'raid',
        }).json()['items']
        helm = next(row for row in without_raid if row['item_id'] == self.helm.item_id)
        self.assertEqual([row['id'] for row in helm['variants']], [mythic_plus.id])

        without_mastery = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'exclude_stats': 'mastery,versatility',
        }).json()['items']
        helm = next(row for row in without_mastery if row['item_id'] == self.helm.item_id)
        self.assertNotIn(mythic_plus.id, [row['id'] for row in helm['variants']])

        without_both = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head',
            'exclude_sources': 'raid', 'exclude_stats': 'mastery',
        }).json()['items']
        self.assertNotIn(self.helm.item_id, [row['item_id'] for row in without_both])

    def test_catalog_normalizes_legacy_jewelry_to_one_or_two_native_sockets(self):
        neck = WowItemSnapshot.objects.create(
            item_id=10012, name='Legacy Neck', catalog_type='equipment', slot_key='neck',
            item_class_id=4, inventory_type=2,
        )
        WowItemVariantSnapshot.objects.create(
            item=neck, season=self.season, batch_key='test-batch', variant_key='neck-legacy',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=710,
            compatible_slots=['neck'], socket_count=0, socket_types=[],
        )
        special_ring = WowItemSnapshot.objects.create(
            item_id=10013, name='Legacy Special Ring', catalog_type='equipment', slot_key='finger',
            item_class_id=4, inventory_type=11,
        )
        WowItemVariantSnapshot.objects.create(
            item=special_ring, season=self.season, batch_key='test-batch', variant_key='ring-legacy',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=710,
            compatible_slots=['finger'], socket_count=1, socket_types=['prismatic'],
        )

        neck_rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'neck',
        }).json()['items']
        ring_rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'finger1',
        }).json()['items']
        neck_variant = next(row for row in neck_rows if row['item_id'] == neck.item_id)['variants'][0]
        ring_variant = next(row for row in ring_rows if row['item_id'] == special_ring.item_id)['variants'][0]
        self.assertEqual((neck_variant['socket_count'], neck_variant['socket_types']), (1, ['prismatic']))
        self.assertEqual((ring_variant['socket_count'], ring_variant['socket_types']), (2, ['prismatic', 'prismatic']))
        self.assertTrue(neck_variant['metadata']['jewelry_socket_baseline_applied'])

    def test_crafted_neck_socket_is_total_not_extra_socket(self):
        from botend.services.gear_builder_catalog_source import SEASON_LEVEL_PROFILES
        raw = {'id': 240950, 'name': 'Masterwork Sindorei Amulet', 'inventoryType': 2,
               'itemClass': 4, 'profession': {'id': 755},
               'socketInfo': {'sockets': [{'type': 'PRISMATIC'}]}}
        item = CurrentGearCatalogSource._base_item(raw, 'equipment', ('neck',))
        self.assertEqual(item['metadata']['native_socket_types'], ['prismatic'])
        dropped = {key: value for key, value in raw.items() if key != 'profession'}
        special = CurrentGearCatalogSource._base_item(dropped, 'equipment', ('neck',))
        self.assertEqual(special['metadata']['native_socket_types'], ['prismatic', 'prismatic'])
        CurrentGearCatalogSource._add_crafted_variants(item, SEASON_LEVEL_PROFILES['mid2'], [{'type': 'crafted'}])
        self.assertTrue(all(v['socket_count'] == 1 for v in item['variants']))
        neck = WowItemSnapshot.objects.create(
            item_id=240950, name=raw['name'], catalog_type='equipment',
            slot_key='neck', item_class_id=4, inventory_type=2,
        )
        variant = WowItemVariantSnapshot.objects.create(
            item=neck, season=self.season, batch_key='test-batch',
            variant_key='crafted-legacy', variant_type='crafted_equipment',
            item_level=318, crafting_quality=5, compatible_slots=['neck'],
            socket_count=1, socket_types=['prismatic'], stats_json={'haste': 100},
        )
        rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'neck',
        }).json()['items']
        shown = next(v for row in rows for v in row['variants'] if v['id'] == variant.pk)
        self.assertEqual((shown['socket_count'], shown['socket_types']), (1, ['prismatic']))

    def test_catalog_localizes_raw_english_sources(self):
        self.hero.source_json = [{
            'type': 'raid', 'instance': 'The Venomous Abyss', 'encounter': "Ula'tek",
            'difficulty': 'Mythic',
        }]
        self.hero.save(update_fields=['source_json'])
        rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'source': 'raid',
        }).json()['items']
        source = next(row for row in rows[0]['variants'] if row['id'] == self.hero.id)['sources'][0]
        self.assertEqual(source['type_zh'], '团队副本')
        self.assertEqual(source['instance_zh'], '烈毒之渊')
        self.assertEqual(source['encounter_zh'], '乌拉特克')
        self.assertEqual(source['difficulty_zh'], '史诗')

    def test_bootstrap_numbers_bosses_within_each_raid_and_excludes_trash(self):
        self.season.raid_encounters = [
            {'id': 12, 'sourceInstanceId': 100, 'order': 2},
            {'id': -97, 'sourceInstanceId': 100, 'order': 99},
            {'id': 11, 'sourceInstanceId': 100, 'order': 1},
            {'id': 21, 'sourceInstanceId': 200, 'order': 100},
        ]
        self.season.save(update_fields=['raid_encounters'])

        payload = self.client.get('/portal/api/gear-builder/bootstrap/').json()

        self.assertEqual(payload['raid_boss_numbers'], {
            '100': {'11': 1, '12': 2}, '200': {'21': 1},
        })

    def test_catalog_projects_legacy_tier_sources_to_actual_bosses(self):
        self.helm.metadata = {'is_tier_set': True, 'item_set_id': 2067}
        self.helm.save(update_fields=['metadata'])
        legacy = [{'type': 'raid', 'instance_zh': '错误团本', 'encounter_zh': '职业套装（首领兑换或化生）'}]
        self.hero.source_json = legacy
        self.hero.save(update_fields=['source_json'])

        rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head',
        }).json()['items']
        variant = next(v for row in rows for v in row['variants'] if v['id'] == self.hero.id)

        self.assertEqual([row['encounter_id'] for row in variant['sources']], [2887, 2895])
        self.assertIn('双子毒牙', variant['tooltip'])
        self.assertIn('乌拉特克', variant['tooltip'])
        self.assertNotIn('化生', variant['tooltip'])
        self.assertNotIn('错误团本', variant['tooltip'])
        self.hero.refresh_from_db()
        self.assertEqual(self.hero.source_json, legacy)
        rules = self.client.get('/portal/api/gear-builder/bootstrap/').json()['tier_set_sources']
        self.assertIn(2067, rules['set_ids'])
        self.assertEqual(rules['slots']['head'], variant['sources'])

    def test_bootstrap_prefers_active_journal_boss_order(self):
        from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState

        self.season.raid_encounters = [
            {'id': 11, 'sourceInstanceId': 100, 'order': 1},
            {'id': 12, 'sourceInstanceId': 100, 'order': 2},
        ]
        self.season.save(update_fields=['raid_encounters'])
        release = JournalRelease.objects.create(build='12.1.0.99999', status='completed')
        JournalState.objects.create(key='wow-zhCN', active_release=release)
        raid = JournalInstance.objects.create(
            release=release, journal_id=100, name='测试团本', kind='raid',
        )
        JournalEncounter.objects.create(instance=raid, journal_id=12, name='第一首领', order=0)
        JournalEncounter.objects.create(instance=raid, journal_id=11, name='第二首领', order=10)
        dungeon = JournalInstance.objects.create(
            release=release, journal_id=300, name='测试地下城', kind='dungeon',
        )
        JournalEncounter.objects.create(instance=dungeon, journal_id=31, name='地下城首领', order=1)

        payload = self.client.get('/portal/api/gear-builder/bootstrap/').json()

        self.assertEqual(payload['raid_boss_numbers'], {'100': {'12': 1, '11': 2}})

    def test_catalog_hides_invalid_myth_track_from_legacy_delve_batch(self):
        invalid_delve = WowItemVariantSnapshot.objects.create(
            item=self.helm, season=self.season, batch_key='test-batch',
            game_build='12.1.0.99999', variant_key='delve-myth-invalid',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=720, upgrade_track='myth', track_rank=1, track_max_rank=6,
            compatible_slots=['head'], stats_json={'strength': 1000, 'crit': 350},
            source_json=[{'type': 'delve', 'instance_zh': '地下堡'}],
        )
        rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'source': 'all',
        }).json()['items']
        variant_ids = [variant['id'] for row in rows for variant in row['variants']]
        self.assertNotIn(invalid_delve.id, variant_ids)

        from botend.services.gear_builder_catalog_source import SEASON_LEVEL_PROFILES
        invalid_delve.variant_key = 'delve-myth-6-334'
        invalid_delve.item_level = 334
        invalid_delve.track_rank = 6
        invalid_delve.metadata = {'delve_myth': SEASON_LEVEL_PROFILES['mid2']['delve_myth']}
        invalid_delve.save()
        rows = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'source': 'all',
        }).json()['items']
        self.assertIn(invalid_delve.id, [v['id'] for row in rows for v in row['variants']])

    def test_delve_trinkets_have_no_myth_track_even_with_unlock_marker(self):
        from botend.services.gear_builder_catalog_source import SEASON_LEVEL_PROFILES
        from botend.services.gear_builder_venomstone import upgraded_variant
        profile = SEASON_LEVEL_PROFILES['mid2']
        sources = [{'type': 'delve'}]
        marker = {'delve_myth': profile['delve_myth']}
        item = WowItemSnapshot.objects.create(
            item_id=10090, name='Delve Trinket', catalog_type='equipment',
            slot_key='trinket', inventory_type=12, item_class_id=4, quality=4,
            eligible_specs=['Warrior:Fury'],
        )
        rows = []
        for track, level, rank in [('hero', 328, 8), ('myth', 334, 6), ('myth', 340, 8)]:
            rows.append(WowItemVariantSnapshot.objects.create(
                item=item, season=self.season, batch_key='test-batch',
                variant_key=f'delve-{track}-{level}', variant_type='drop_equipment',
                item_level=level, upgrade_track=track, track_rank=rank, track_max_rank=6,
                compatible_slots=['trinket1', 'trinket2'], stats_json={'crit': 100},
                source_json=sources, metadata=marker,
            ))
        for slot in ('trinket1', 'trinket2'):
            catalog = self.client.get('/portal/api/gear-builder/catalog/', {
                'class': 'Warrior', 'spec': 'Fury', 'slot': slot, 'source': 'all',
            }).json()['items']
            ids = {v['id'] for row in catalog for v in row['variants']}
            self.assertIn(rows[0].pk, ids)
            self.assertTrue(ids.isdisjoint({v.pk for v in rows[1:]}))
        generated = {'inventory_type': 12, 'metadata': {}, 'variants': []}
        CurrentGearCatalogSource._add_drop_variants(generated, profile, 'delve', sources)
        self.assertNotIn('myth', {v['upgrade_track'] for v in generated['variants']})
        self.assertEqual(max(v['item_level'] for v in generated['variants']), 328)
        self.assertIsNone(upgraded_variant(12, {
            'key': 'delve-myth-6', 'type': 'drop_equipment', 'upgrade_track': 'myth',
            'track_rank': 6, 'track_max_rank': 6, 'item_level': 334,
            'sources': sources, 'metadata': marker,
        }))

    def test_catalog_strictly_filters_armor_primary_stat_and_weapon_slot(self):
        cloth = WowItemSnapshot.objects.create(
            item_id=10008, name='Intellect Cloth Hood', catalog_type='equipment', slot_key='head',
            item_class_id=4, item_subclass_id=1, inventory_type=1, armor_type='布甲',
            metadata={'raidbots_stats_alloc': [{'id': 5, 'alloc': 5000}]},
        )
        WowItemVariantSnapshot.objects.create(
            item=cloth, season=self.season, batch_key='test-batch', variant_key='cloth-hero',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=710,
            compatible_slots=['head'], stats_json={'intellect': 900, 'stamina': 4000, 'haste': 300},
        )
        intellect_sword = WowItemSnapshot.objects.create(
            item_id=10009, name='Intellect Sword', catalog_type='equipment', slot_key='weapon',
            item_class_id=2, item_subclass_id=7, inventory_type=13, weapon_type='单手剑',
            metadata={'raidbots_stats_alloc': [{'id': 5, 'alloc': 5000}]},
        )
        WowItemVariantSnapshot.objects.create(
            item=intellect_sword, season=self.season, batch_key='test-batch', variant_key='int-sword',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=710,
            compatible_slots=['main_hand', 'off_hand'], stats_json={'intellect': 900, 'haste': 300},
        )
        strength_two_hand = WowItemSnapshot.objects.create(
            item_id=10010, name='Strength Greatsword', catalog_type='equipment', slot_key='main_hand',
            item_class_id=2, item_subclass_id=8, inventory_type=17, weapon_type='双手剑',
            metadata={'raidbots_stats_alloc': [{'id': 4, 'alloc': 5000}]},
        )
        WowItemVariantSnapshot.objects.create(
            item=strength_two_hand, season=self.season, batch_key='test-batch', variant_key='strength-2h',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=710,
            compatible_slots=['main_hand'], stats_json={'strength': 900, 'crit': 300},
        )
        strength_one_hand = WowItemSnapshot.objects.create(
            item_id=10014, name='Strength One-Hander', catalog_type='equipment', slot_key='weapon',
            item_class_id=2, item_subclass_id=7, inventory_type=13, weapon_type='单手剑',
            metadata={'raidbots_stats_alloc': [{'id': 4, 'alloc': 5000}]},
        )
        WowItemVariantSnapshot.objects.create(
            item=strength_one_hand, season=self.season, batch_key='test-batch', variant_key='strength-1h',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT, item_level=710,
            compatible_slots=['main_hand', 'off_hand'], stats_json={'strength': 900, 'haste': 300},
        )

        fury_head = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head',
        }).json()['items']
        self.assertNotIn(cloth.item_id, [row['item_id'] for row in fury_head])
        fire_head = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Mage', 'spec': 'Fire', 'slot': 'head',
        }).json()['items']
        self.assertIn(cloth.item_id, [row['item_id'] for row in fire_head])
        self.assertNotIn(self.helm.item_id, [row['item_id'] for row in fire_head])

        fury_weapons = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'main_hand',
        }).json()['items']
        self.assertNotIn(intellect_sword.item_id, [row['item_id'] for row in fury_weapons])
        self.assertNotIn(strength_one_hand.item_id, [row['item_id'] for row in fury_weapons])
        protection_weapons = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Protection', 'slot': 'main_hand',
        }).json()['items']
        self.assertIn(strength_one_hand.item_id, [row['item_id'] for row in protection_weapons])
        fire_weapons = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Mage', 'spec': 'Fire', 'slot': 'main_hand',
        }).json()['items']
        self.assertIn(intellect_sword.item_id, [row['item_id'] for row in fire_weapons])
        self.assertEqual(fire_weapons[0]['variants'][0]['stats'], {'intellect': 900, 'haste': 300})
        fury_offhand = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'off_hand',
        }).json()['items']
        self.assertIn(strength_two_hand.item_id, [row['item_id'] for row in fury_offhand])
        arms_offhand = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Warrior', 'spec': 'Arms', 'slot': 'off_hand',
        }).json()['items']
        self.assertNotIn(strength_two_hand.item_id, [row['item_id'] for row in arms_offhand])

    def test_enhancements_only_offer_embellishment_for_crafted_equipment(self):
        self._warm_enhancements()
        drop = self.client.get('/portal/api/gear-builder/enhancements/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'variant_id': self.hero.id,
        }).json()['groups']
        self.assertEqual(drop['embellishments'], [])
        self.assertEqual(drop['gems'][0]['item_id'], 10004)
        self.assertEqual(drop['enchants'][0]['item_id'], 10005)

        crafted = self.client.get('/portal/api/gear-builder/enhancements/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'variant_id': self.crafted.id,
        }).json()['groups']
        self.assertEqual(crafted['embellishments'][0]['item_id'], 10003)

    def test_enhancements_hide_low_quality_and_keep_highest_rank(self):
        low_item = WowItemSnapshot.objects.create(
            item_id=10006, name='Quick Gem Rank 1', catalog_type='gem', quality=2,
        )
        WowItemVariantSnapshot.objects.create(
            item=low_item, season=self.season, batch_key='test-batch',
            variant_key='gem-q1', variant_type=WowItemVariantSnapshot.TYPE_GEM,
            compatible_slots=['head'], crafting_quality=1,
            metadata={'simc_name': 'quick_gem_1'},
        )
        lower_rank_item = WowItemSnapshot.objects.create(
            item_id=10007, name='Quick Gem Lower Rank', catalog_type='gem', quality=4,
        )
        WowItemVariantSnapshot.objects.create(
            item=lower_rank_item, season=self.season, batch_key='test-batch',
            variant_key='gem-q2-low', variant_type=WowItemVariantSnapshot.TYPE_GEM,
            compatible_slots=['head'], crafting_quality=1,
            metadata={'simc_name': 'quick_gem_1'},
        )
        self._warm_enhancements()
        groups = self.client.get('/portal/api/gear-builder/enhancements/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'variant_id': self.hero.id,
        }).json()['groups']
        self.assertEqual([row['item_id'] for row in groups['gems']], [10004])

    def test_enhancements_keep_only_highest_embellishment_quality(self):
        lower_item = WowItemSnapshot.objects.create(
            item_id=10011, name='Rift Lining', name_zh='裂隙内衬',
            catalog_type='embellishment', quality=3,
        )
        WowItemVariantSnapshot.objects.create(
            item=lower_item, season=self.season, batch_key='test-batch',
            variant_key='embellishment-q1', variant_type=WowItemVariantSnapshot.TYPE_EMBELLISHMENT,
            crafting_quality=1, compatible_slots=['head'], unique_group='embellishment-limit',
            max_equipped=2, effects_json=[{'description_zh': '较低数值效果'}],
            metadata={'reagent_slot_ids': [100]},
        )
        self.embellishment.crafting_quality = 2
        self.embellishment.save(update_fields=['crafting_quality'])
        self._warm_enhancements()
        groups = self.client.get('/portal/api/gear-builder/enhancements/', {
            'class': 'Warrior', 'spec': 'Fury', 'slot': 'head', 'variant_id': self.crafted.id,
        }).json()['groups']
        self.assertEqual([row['item_id'] for row in groups['embellishments']], [10003])

    def _warm_enhancements(self):
        from botend.services import gear_catalog_snapshot as snapshots
        override = override_settings(GEAR_CATALOG_SNAPSHOT_ROOT=Path(tempfile.mkdtemp(prefix='enhancement-test-')))
        override.enable()
        self.addCleanup(override.disable)
        key = snapshots.coordinate('Warrior', 'Fury', 'head', 'enhancements')
        snapshots.request_refresh(key)
        self.assertEqual(snapshots.refresh_catalog_snapshots(), [key])

    def test_crafted_resolver_applies_two_stats_and_embellishment_effect(self):
        response = self.client.post(
            '/portal/api/gear-builder/resolve-crafted/',
            data=json.dumps({
                'variant_id': self.crafted.id,
                'selected_stats': ['crit', 'mastery'],
                'embellishment_variant_id': self.embellishment.id,
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['resolved_stats']['crit'], 350)
        self.assertEqual(payload['resolved_stats']['mastery'], 350)
        self.assertEqual(payload['embellishment']['item_id'], 10003)
        self.assertIn('裂隙之力', payload['effects'][-1]['description_zh'])

        invalid = self.client.post(
            '/portal/api/gear-builder/resolve-crafted/',
            data=json.dumps({'variant_id': self.crafted.id, 'selected_stats': ['crit', 'crit']}),
            content_type='application/json',
        )
        self.assertEqual(invalid.status_code, 400)

    def test_compact_share_resolves_stable_catalog_references_from_original_batch(self):
        self.season.gear_batch_key = 'new-active-batch'
        self.season.save(update_fields=['gear_batch_key'])
        response = self.client.post(
            '/portal/api/gear-builder/resolve-share/',
            data=json.dumps({
                'v': 4,
                'c': 'Warrior',
                's': 'Fury',
                'b': 'test-batch',
                'e': [[
                    'head', self.crafted_item.item_id, self.crafted.variant_key,
                    ['crit', 'mastery'],
                    [self.embellishment_item.item_id, self.embellishment.variant_key],
                    [[self.gem_item.item_id, self.gem.variant_key]],
                    [self.enchant_item.item_id, self.enchant.variant_key], 1,
                ]],
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        entry = response.json()['equipment']['head']
        self.assertEqual(entry['item']['name'], '锻造头盔')
        self.assertEqual(entry['variant']['id'], self.crafted.id)
        self.assertEqual(entry['resolvedStats']['crit'], 350)
        self.assertEqual(entry['resolvedStats']['mastery'], 350)
        self.assertEqual(entry['embellishment']['variant']['id'], self.embellishment.id)
        self.assertEqual(entry['gems'][0]['variant']['id'], self.gem.id)
        self.assertEqual(entry['enchant']['variant']['id'], self.enchant.id)
        self.assertTrue(entry['addedSocket'])

    def test_share_restores_two_identical_gems_without_deduplication(self):
        self.hero.socket_count = 2
        self.hero.socket_types = ['prismatic', 'prismatic']
        self.hero.save(update_fields=['socket_count', 'socket_types'])
        reference = [self.gem_item.item_id, self.gem.variant_key]
        response = self.client.post(
            '/portal/api/gear-builder/resolve-share/',
            data=json.dumps({'v': 4, 'c': 'Warrior', 's': 'Fury', 'b': 'test-batch',
                             'e': [['head', self.helm.item_id, self.hero.variant_key, [], None,
                                    [reference, reference], None, 0]]}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([gem['variant']['id'] for gem in response.json()['equipment']['head']['gems']],
                         [self.gem.pk, self.gem.pk])
        self.assertEqual(response.json()['warnings'], [])

    def test_v4_share_selects_exact_variant_key_without_database_id(self):
        response = self.client.post(
            '/portal/api/gear-builder/resolve-share/',
            data=json.dumps({
                'v': 4,
                'c': 'Warrior',
                's': 'Fury',
                'b': 'test-batch',
                'e': [['head', self.helm.item_id, self.hero.variant_key]],
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload['equipment']['head']['variant']['id'], self.hero.id)
        self.assertEqual(payload['warnings'], [])

    def test_share_skips_wrong_slot_equipment_and_loads_other_slots(self):
        response = self.client.post(
            '/portal/api/gear-builder/resolve-share/',
            data=json.dumps({
                'v': 4,
                'c': 'Warrior',
                's': 'Fury',
                'b': 'test-batch',
                'e': [
                    ['head', self.helm.item_id, self.hero.variant_key],
                    ['neck', self.helm.item_id, self.hero.variant_key],
                ],
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(set(payload['equipment']), {'head'})
        self.assertEqual(payload['equipment']['head']['variant']['id'], self.hero.id)
        self.assertIn('颈部的装备不适用于当前专精，已置空', payload['warnings'])

    def test_share_restores_historical_primary_key_and_rejects_wrong_item_identity(self):
        payload = {
            'v': 2, 'c': 'Warrior', 's': 'Fury', 'b': 'test-batch', 'strict': True,
            'e': [['head', self.helm.item_id, self.hero.id]],
        }
        response = self.client.post('/portal/api/gear-builder/resolve-share/',
            data=json.dumps(payload), content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['equipment']['head']['variant']['id'], self.hero.id)
        self.assertEqual(response.json()['issues'], [])
        payload['e'][0][1] = self.crafted_item.item_id
        response = self.client.post('/portal/api/gear-builder/resolve-share/',
            data=json.dumps(payload), content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()['issues'])
        self.assertNotIn('equipment', response.json())

    def test_simc_import_maps_catalog_and_preserves_external_item(self):
        profile = '\n'.join((
            'warrior="Test"',
            'spec=fury',
            'head=rift_helm,id=10001,ilevel=710,bonus_id=1/2,gem_id=10004,enchant_id=8001',
            'neck=outside_item,id=99999,ilevel=710',
        ))
        response = self.client.post(
            '/portal/api/gear-builder/import-simc/',
            data=json.dumps({'profile': profile}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['identity']['class_name'], 'Warrior')
        by_slot = {row['slot']: row for row in payload['equipment']}
        self.assertFalse(by_slot['head']['external'])
        self.assertEqual(by_slot['head']['variant_id'], self.hero.id)
        self.assertEqual(by_slot['head']['gems'][0]['variant_id'], self.gem.id)
        self.assertEqual(by_slot['head']['enchant']['variant_id'], self.enchant.id)
        self.assertTrue(by_slot['neck']['external'])
        self.assertTrue(payload['warnings'])

    def test_simc_import_round_trips_multiple_gems_and_crafted_stats(self):
        profile = '\n'.join((
            'warrior="WowDaily Gear Builder"',
            'spec=fury',
            'head=forged_helm,id=10002,ilevel=720,crafted_stats=40/32,crafting_quality=5,gem_id=10004/10004,enchant_id=8001',
        ))
        response = self.client.post(
            '/portal/api/gear-builder/import-simc/',
            data=json.dumps({'profile': profile}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        entry = response.json()['equipment'][0]
        self.assertEqual(entry['crafted_stats'], ['crit', 'mastery'])
        self.assertEqual([row['item_id'] for row in entry['gems']], [10004, 10004])
        self.assertEqual(entry['enchant']['item_id'], 8001)

    def test_online_storage_buttons_only_render_for_authenticated_users(self):
        anonymous = self.client.get('/portal/gear-builder/')
        self.assertNotContains(anonymous, 'id="gear-save-online"')
        self.assertNotContains(anonymous, 'id="gear-copy-short-share"')

        user = get_user_model().objects.create_user(username='gear-owner', password='test-password')
        self.client.force_login(user)
        authenticated = self.client.get('/portal/gear-builder/')
        self.assertContains(authenticated, 'id="gear-save-online"')
        self.assertContains(authenticated, '保存配装到线上')
        self.assertContains(authenticated, 'id="gear-copy-short-share"')
        self.assertContains(authenticated, '分享短链接')

    def test_online_loadouts_require_login_and_isolate_owners(self):
        code = self.encoded_share_code()
        anonymous = self.client.post(
            '/portal/api/gear-builder/online-loadouts/',
            data=json.dumps({'name': '线上配装', 'code': code}),
            content_type='application/json',
        )
        self.assertEqual(anonymous.status_code, 401)

        owner = get_user_model().objects.create_user(username='gear-owner', password='test-password')
        other = get_user_model().objects.create_user(username='gear-other', password='test-password')
        self.client.force_login(owner)
        saved = self.client.post(
            '/portal/api/gear-builder/online-loadouts/',
            data=json.dumps({'name': '线上配装', 'code': code}),
            content_type='application/json',
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        loadout_id = saved.json()['loadout']['id']
        self.assertEqual(GearBuilderUserLoadout.objects.get(id=loadout_id).user, owner)
        listing = self.client.get('/portal/api/gear-builder/online-loadouts/').json()['loadouts']
        self.assertEqual([row['name'] for row in listing], ['线上配装'])
        self.assertNotIn('code', listing[0])
        detail = self.client.get(f'/portal/api/gear-builder/online-loadouts/{loadout_id}/')
        self.assertEqual(detail.json()['loadout']['code'], code)

        self.client.force_login(other)
        forbidden = self.client.get(f'/portal/api/gear-builder/online-loadouts/{loadout_id}/')
        self.assertEqual(forbidden.status_code, 404)
        self.assertEqual(self.client.get('/portal/api/gear-builder/online-loadouts/').json()['loadouts'], [])

    def test_online_loadout_post_can_replace_the_selected_record(self):
        owner = get_user_model().objects.create_user(username='gear-overwrite-owner', password='test-password')
        loadout = GearBuilderUserLoadout.objects.create(
            user=owner,
            name='待覆盖配装',
            encoded_state='old-code',
            state_hash='old-hash',
            class_name='Warrior',
            spec_name='Fury',
            batch_key='old-batch',
        )
        self.client.force_login(owner)
        code = self.encoded_share_code()

        response = self.client.post(
            '/portal/api/gear-builder/online-loadouts/',
            data=json.dumps({'id': loadout.id, 'name': loadout.name, 'code': code}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['loadout']['id'], loadout.id)
        self.assertEqual(GearBuilderUserLoadout.objects.filter(user=owner).count(), 1)
        loadout.refresh_from_db()
        self.assertEqual(loadout.encoded_state, code)
        self.assertEqual(loadout.batch_key, 'test-batch')

    def test_short_link_creation_requires_login_and_public_read_is_stable(self):
        code = self.encoded_share_code()
        anonymous = self.client.post(
            '/portal/api/gear-builder/short-links/',
            data=json.dumps({'code': code}),
            content_type='application/json',
        )
        self.assertEqual(anonymous.status_code, 401)

        owner = get_user_model().objects.create_user(username='short-owner', password='test-password')
        self.client.force_login(owner)
        first = self.client.post(
            '/portal/api/gear-builder/short-links/',
            data=json.dumps({'code': code}),
            content_type='application/json',
        )
        second = self.client.post(
            '/portal/api/gear-builder/short-links/',
            data=json.dumps({'code': code}),
            content_type='application/json',
        )
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()['token'], second.json()['token'])
        token = first.json()['token']
        self.assertEqual(GearBuilderShareLink.objects.filter(user=owner).count(), 1)

        self.client.logout()
        detail = self.client.get(f'/portal/api/gear-builder/short-links/{token}/')
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(detail.json()['code'], code)
        short_page = self.client.get(f'/g/{token}/')
        self.assertEqual(short_page.status_code, 200)
        self.assertContains(short_page, f'data-initial-share-token="{token}"')
        self.assertNotContains(short_page, 'id="gear-save-online"')
        row = GearBuilderShareLink.objects.get(token=token)
        self.assertEqual(row.access_count, 1)

    def test_online_loadout_can_be_deleted_only_by_owner(self):
        owner = get_user_model().objects.create_user(username='delete-owner', password='test-password')
        row = GearBuilderUserLoadout.objects.create(
            user=owner,
            name='待删除',
            encoded_state=self.encoded_share_code(),
            state_hash='a' * 64,
            class_name='Warrior',
            spec_name='Fury',
            batch_key='test-batch',
        )
        self.client.force_login(owner)
        response = self.client.delete(f'/portal/api/gear-builder/online-loadouts/{row.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(GearBuilderUserLoadout.objects.filter(id=row.id).exists())


class GearBuilderTooltipRepairCommandTests(GearBuilderTestDataMixin, TestCase):
    def test_repair_command_fills_missing_variant_data_and_refreshes_audit(self):
        original_rules = self.season.gear_sync_report['catalog_rules']
        self.hero.stats_json = {}
        self.hero.effects_json = []
        self.hero.save(update_fields=['stats_json', 'effects_json'])
        details = {
            'name_zh': '裂隙头盔', 'name': '', 'icon': 'inv_helmet_01', 'quality': 4,
            'description_zh': '装备：补齐后的效果。', 'description': '',
            'stats': {'strength': 999, 'crit': 333},
            'effects': [{'description_zh': '装备：补齐后的效果。'}],
            'primary_options': {}, 'secondary_total': 0,
        }
        output = StringIO()

        with patch.object(CurrentGearCatalogSource, '_wowhead_tooltip', return_value=details):
            call_command('repair_gear_builder_tooltips', stdout=output)

        self.hero.refresh_from_db()
        self.season.refresh_from_db()
        self.assertEqual(self.hero.stats_json, {'strength': 999, 'crit': 333})
        self.assertEqual(self.hero.effects_data, [{'description_zh': '装备：补齐后的效果。'}])
        self.assertGreaterEqual(self.season.gear_sync_report['tooltip_repair']['updated_variants'], 1)
        self.assertEqual(self.season.gear_sync_report['catalog_rules'], original_rules)
        self.assertIn('活动装备目录 Tooltip 补齐与审计已完成', output.getvalue())

    def test_repair_command_adds_missing_benchmark_candidate_variant(self):
        panel = SimcBenchmarkPanel.objects.create(
            name='目录外候选', slug='external-tooltip-candidate', created_by_id=1,
            is_active=True, is_public=True,
        )
        SimcBenchmarkCandidate.objects.create(
            panel=panel, key='astalor-321', label="Astalor's Anguish Agitator · 321",
            candidate_type='gear_swap',
            params={
                'candidate_type': 'gear_swap', 'is_base': False,
                'gear_swap': {
                    'slot': 'trinket1',
                    'raw_value': 'id=264878,ilevel=321',
                    'item_id': 264878, 'source': 'manual',
                },
            },
        )
        details = {
            'name_zh': '阿斯塔洛的苦痛煽动者', 'name': '',
            'icon': 'inv_10_elementalshardfoozles_blood', 'quality': 4,
            'description_zh': '使用: 发射苦痛箭矢。', 'description': '',
            'stats': {'intellect': 159},
            'effects': [{'description_zh': '使用: 发射苦痛箭矢。'}],
            'primary_options': {}, 'secondary_total': 0,
        }

        with patch.object(CurrentGearCatalogSource, '_wowhead_tooltip', return_value=details):
            call_command('repair_gear_builder_tooltips', stdout=StringIO())

        variant = WowItemVariantSnapshot.objects.get(
            season=self.season, batch_key=self.season.gear_batch_key,
            item__item_id=264878, item_level=321,
        )
        self.assertEqual(variant.compatible_slots, ['trinket'])
        self.assertEqual(variant.stats_json, {'intellect': 159})
        self.assertEqual(variant.effects_data, [{'description_zh': '使用: 发射苦痛箭矢。'}])
        self.assertEqual(variant.source_json[0]['type_zh'], '装备选优配置')

    def test_repair_command_replaces_stale_benchmark_stats_and_effects(self):
        panel = SimcBenchmarkPanel.objects.create(
            name='过期候选', slug='stale-tooltip-candidate', created_by_id=1,
            is_active=True, is_public=True,
        )
        SimcBenchmarkCandidate.objects.create(
            panel=panel, key='rift-helm-710', label='裂隙头盔 · 710',
            candidate_type='gear_swap',
            params={
                'candidate_type': 'gear_swap', 'is_base': False,
                'gear_swap': {
                    'slot': 'head', 'raw_value': 'id=10001,ilevel=710',
                    'item_id': 10001, 'source': 'manual',
                },
            },
        )
        self.hero.stats_json = {'crit': 136, 'strength': 387}
        self.hero.effects_json = [{'description_zh': '使用: 旧的固定装等效果。'}]
        self.hero.save(update_fields=['stats_json', 'effects_json'])
        details = {
            'name_zh': '裂隙头盔', 'name': '', 'icon': 'inv_helmet_01', 'quality': 4,
            'description_zh': '使用: 当前装等效果。', 'description': '',
            'stats': {'crit': 136},
            'effects': [{'description_zh': '使用: 当前装等效果。'}],
            'primary_options': {}, 'secondary_total': 0,
        }

        with patch.object(CurrentGearCatalogSource, '_wowhead_tooltip', return_value=details):
            call_command('repair_gear_builder_tooltips', stdout=StringIO())

        self.hero.refresh_from_db()
        self.assertEqual(self.hero.stats_json, {'crit': 136})
        self.assertEqual(self.hero.effects_data, [{'description_zh': '使用: 当前装等效果。'}])


class GearBuilderImportCommandTests(TestCase):
    def setUp(self):
        self.season = SeasonMeta.objects.create(
            season_key='catalog-import-test', season_name='目录导入测试', is_active=True,
            mplus_zone_id=1, raid_zone_id=2,
        )

    def catalog_payload(self):
        return {
            'season_key': self.season.season_key,
            'batch_key': 'batch-20260831',
            'game_build': '12.1.0.99999',
            'provider': {'structure': 'wago_db2', 'display': 'wowhead'},
            'rules': {'socket_additions': [{'slot': 'head', 'max_additional': 1}]},
            'items': [{
                'item_id': 20001,
                'name': 'Imported Helm',
                'name_zh': '导入头盔',
                'slot_key': 'head',
                'catalog_type': 'equipment',
                'variants': [{
                    'key': 'hero-1',
                    'type': 'drop_equipment',
                    'item_level': 700,
                    'upgrade_track': 'hero',
                    'track_rank': 1,
                    'track_max_rank': 6,
                    'compatible_slots': ['head'],
                    'stats': {'strength': 800, 'crit': 300},
                    'sources': [{'type': 'raid', 'instance_zh': '测试团本'}],
                }],
            }],
        }

    def run_import(self, payload, *extra):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'catalog.json'
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            output = StringIO()
            call_command('sync_gear_builder_catalog', '--input', str(path), *extra, stdout=output)
            return output.getvalue()

    def test_import_reuses_item_master_is_idempotent_and_activates_batch(self):
        existing = WowItemSnapshot.objects.create(item_id=20001, name_zh='旧名称')
        output = self.run_import(self.catalog_payload(), '--activate')
        self.assertIn('已激活装备目录批次', output)
        self.assertEqual(WowItemSnapshot.objects.filter(item_id=20001).count(), 1)
        existing.refresh_from_db()
        self.assertEqual(existing.name_zh, '导入头盔')
        self.assertEqual(WowItemVariantSnapshot.objects.count(), 1)
        self.run_import(self.catalog_payload(), '--activate')
        self.assertEqual(WowItemVariantSnapshot.objects.count(), 1)
        self.season.refresh_from_db()
        self.assertEqual(self.season.gear_batch_key, 'batch-20260831')
        self.assertEqual(self.season.gear_sync_status, 'ready')
        self.assertEqual(self.season.gear_sync_report['variant_counts']['drop_equipment'], 1)
        self.assertEqual(self.season.gear_sync_report['missing_counts']['compatible_slots'], 0)
        self.assertEqual(self.season.gear_sync_report['catalog_rules']['socket_additions'][0]['slot'], 'head')

    def test_activation_is_exclusive_and_reactivates_existing_target(self):
        previous = SeasonMeta.objects.create(
            season_key='previous-s1', season_name='旧赛季', is_active=True,
            mplus_zone_id=3, raid_zone_id=4,
        )
        self.season.is_active = False
        self.season.save(update_fields=['is_active'])

        self.run_import(self.catalog_payload(), '--activate')

        self.season.refresh_from_db()
        previous.refresh_from_db()
        self.assertTrue(self.season.is_active)
        self.assertFalse(previous.is_active)

    def test_new_build_updates_same_variant_and_preserves_missing_effects(self):
        payload = self.catalog_payload()
        payload['items'][0]['variants'][0]['effects'] = [{'description_zh': '原特效'}]
        self.run_import(payload, '--activate')
        original = WowItemVariantSnapshot.objects.get()
        payload['batch_key'] = 'new-source-batch'
        payload['game_build'] = '12.1.0.100000'
        payload['items'][0]['variants'][0].update(stats={'strength': 900}, effects=[])
        self.run_import(payload, '--activate')
        original.refresh_from_db()
        self.assertEqual(WowItemVariantSnapshot.objects.count(), 1)
        self.assertEqual(original.stats_json, {'strength': 900})
        self.assertEqual(original.effects_data, [{'description_zh': '原特效'}])
        self.season.refresh_from_db()
        self.assertEqual(self.season.gear_batch_key, 'batch-20260831')

    def test_midnight_alias_is_normalized_before_creating_season(self):
        payload = self.catalog_payload()
        payload.update({
            'season_key': 'midnight-s2',
            'season_name': 'Midnight Season 2',
            'season_info': {
                'mplus_zone_id': -1, 'mplus_zone_name': '当前大秘境',
                'raid_zone_id': 1320, 'raid_zone_name': '当前团本',
            },
        })

        with patch('botend.management.commands.sync_gear_builder_catalog.CurrentGearCatalogSource.build', return_value=payload):
            call_command(
                'sync_gear_builder_catalog', '--fetch-current', '--create-season',
                '--activate', '--skip-wowhead', stdout=StringIO(),
            )

        self.assertTrue(SeasonMeta.objects.filter(season_key='mn-s2', is_active=True).exists())
        self.assertFalse(SeasonMeta.objects.filter(season_key='midnight-s2').exists())

    def test_reconcile_migration_moves_alias_batch_to_canonical_season(self):
        canonical = SeasonMeta.objects.create(
            season_key='mn-s2', season_name='Midnight S2', is_active=False,
            mplus_zone_id=10, raid_zone_id=20,
        )
        alias = SeasonMeta.objects.create(
            season_key='midnight-s2', season_name='Midnight Season 2', is_active=True,
            mplus_zone_id=10, raid_zone_id=20, game_build='12.1.0.69587',
            gear_batch_key='alias-batch', gear_sync_status='ready',
        )
        item = WowItemSnapshot.objects.create(item_id=29999, name='Alias Helm')
        variant = WowItemVariantSnapshot.objects.create(
            item=item, season=alias, batch_key='alias-batch', variant_key='hero-1',
            variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT,
            item_level=305, compatible_slots=['head'],
        )

        migration = importlib.import_module('botend.migrations.0190_reconcile_gear_catalog_seasons')
        migration.reconcile_gear_catalog_seasons(django_apps, None)

        canonical.refresh_from_db()
        alias.refresh_from_db()
        variant.refresh_from_db()
        self.assertEqual(variant.season_id, canonical.pk)
        self.assertEqual(canonical.gear_batch_key, 'alias-batch')
        self.assertTrue(canonical.is_active)
        self.assertFalse(alias.is_active)
        self.assertEqual(alias.gear_sync_status, 'merged_alias')

    def test_dry_run_and_invalid_track_do_not_write(self):
        self.run_import(self.catalog_payload(), '--dry-run')
        self.assertFalse(WowItemSnapshot.objects.exists())
        payload = self.catalog_payload()
        payload['items'][0]['variants'][0]['upgrade_track'] = 'veteran'
        with self.assertRaisesMessage(Exception, '目录审计失败'):
            self.run_import(payload, '--activate')
        self.assertFalse(WowItemSnapshot.objects.exists())

    def test_audit_reports_tolerated_upstream_build_lag(self):
        payload = self.catalog_payload()
        payload['game_build'] = '12.1.0.69497'
        payload['provider'].update({
            'catalog_build': '12.1.0.69497',
            'wago_build': '12.1.0.69587',
            'raidbots_build': '12.1.0.69497',
            'build_sync_status': 'raidbots_lagging',
        })
        report = SyncGearBuilderCatalogCommand()._audit_payload(payload)
        self.assertTrue(any('上游构建尚未完全同步' in value for value in report['warnings']))

    @patch('botend.management.commands.sync_gear_builder_catalog.CurrentGearCatalogSource.build')
    def test_fetch_current_can_create_and_activate_season_without_input_file(self, build):
        payload = self.catalog_payload()
        payload['season_key'] = 'auto-season-test'
        payload['season_name'] = '自动赛季测试'
        payload['season_info'] = {
            'mplus_zone_id': -1, 'mplus_zone_name': '当前大秘境',
            'raid_zone_id': 1320, 'raid_zone_name': '当前团本',
        }
        build.return_value = payload
        output = StringIO()
        call_command(
            'sync_gear_builder_catalog', '--fetch-current', '--create-season', '--activate',
            '--skip-wowhead', stdout=output,
        )
        season = SeasonMeta.objects.get(season_key='auto-season-test')
        self.assertEqual(season.gear_batch_key, 'batch-20260831')
        self.assertEqual(season.game_build, '12.1.0.99999')
        self.assertIn('已激活装备目录批次', output.getvalue())

    @patch('botend.management.commands.sync_gear_builder_catalog.CurrentGearCatalogSource')
    def test_fetch_current_can_force_refresh_wowhead_tooltip_cache(self, source_class):
        source_class.return_value.build.return_value = self.catalog_payload()
        call_command(
            'sync_gear_builder_catalog', '--fetch-current', '--dry-run',
            '--refresh-wowhead-cache', '--wowhead-cache-ttl-hours', '0',
            stdout=StringIO(),
        )
        source_class.assert_called_once()
        source_options = source_class.call_args.kwargs
        self.assertTrue(source_options['refresh_wowhead_cache'])
        self.assertEqual(source_options['wowhead_cache_ttl_hours'], 0)


class GearBuilderCurrentSourceTests(TestCase):
    @staticmethod
    def _weapon(subclass, inventory_type=13, primary='agility'):
        return SimpleNamespace(
            allowable_class_mask=0,
            eligible_specs=[],
            item_class_id=2,
            item_subclass_id=subclass,
            inventory_type=inventory_type,
            metadata={'primary_stat_options': [primary]},
        )

    def test_every_current_specialization_has_an_explicit_weapon_inventory_rule(self):
        identities = {
            f'{class_name}:{spec_name}'
            for class_name, spec_names in CLASS_SPEC_MAP.items()
            for spec_name in spec_names
        }
        self.assertEqual(set(SPEC_WEAPON_INVENTORY_TYPES), identities)

    def test_midnight_changed_specializations_use_current_weapon_rules(self):
        agility_axe = self._weapon(0)
        agility_dagger = self._weapon(15)
        agility_staff = self._weapon(10, inventory_type=17)
        intellect_dagger = self._weapon(15, primary='intellect')

        # 《午夜》生存猎可双持单手斧、单手剑和匕首，同时保留传统双手武器。
        self.assertTrue(spec_matches(agility_axe, 'Hunter', 'Survival', slot='main_hand'))
        self.assertTrue(spec_matches(agility_axe, 'Hunter', 'Survival', slot='off_hand'))
        self.assertTrue(spec_matches(agility_dagger, 'Hunter', 'Survival', slot='main_hand'))
        self.assertTrue(spec_matches(agility_staff, 'Hunter', 'Survival', slot='main_hand'))
        self.assertFalse(spec_matches(self._weapon(13), 'Hunter', 'Survival', slot='main_hand'))

        # 吞噬是智力双持专精；浩劫和复仇不应取得吞噬使用的智力匕首。
        self.assertTrue(spec_matches(intellect_dagger, 'DemonHunter', 'Devourer', slot='main_hand'))
        self.assertTrue(spec_matches(intellect_dagger, 'DemonHunter', 'Devourer', slot='off_hand'))
        self.assertFalse(spec_matches(agility_dagger, 'DemonHunter', 'Devourer', slot='main_hand'))
        self.assertFalse(spec_matches(agility_dagger, 'DemonHunter', 'Havoc', slot='main_hand'))
        self.assertTrue(spec_matches(self._weapon(7), 'DemonHunter', 'Havoc', slot='main_hand'))

    def test_rogue_and_enhancement_weapon_subtypes_are_slot_aware(self):
        dagger = self._weapon(15)
        sword = self._weapon(7)
        axe = self._weapon(0)

        self.assertTrue(spec_matches(dagger, 'Rogue', 'Assassination', slot='main_hand'))
        self.assertFalse(spec_matches(sword, 'Rogue', 'Assassination', slot='off_hand'))
        self.assertFalse(spec_matches(dagger, 'Rogue', 'Outlaw', slot='main_hand'))
        self.assertTrue(spec_matches(dagger, 'Rogue', 'Outlaw', slot='off_hand'))
        self.assertTrue(spec_matches(dagger, 'Rogue', 'Subtlety', slot='main_hand'))
        self.assertTrue(spec_matches(sword, 'Rogue', 'Subtlety', slot='off_hand'))
        self.assertFalse(spec_matches(dagger, 'Shaman', 'Enhancement', slot='main_hand'))
        self.assertTrue(spec_matches(axe, 'Shaman', 'Enhancement', slot='off_hand'))

    def test_current_midnight_season_uses_same_key_as_season_monitor(self):
        self.assertEqual(CurrentGearCatalogSource._season_key({
            'name': 'Midnight Season 2', 'shortName': 'mid2',
        }), 'mn-s2')

    def test_identity_stats_remove_other_primary_attributes(self):
        raw = {'strength': 500, 'agility': 500, 'intellect': 500, 'crit': 200}
        self.assertEqual(stats_for_identity(raw, {}, 'Warrior', 'Fury'), {'strength': 500, 'crit': 200})
        self.assertEqual(stats_for_identity(raw, {}, 'Mage', 'Fire'), {'intellect': 500, 'crit': 200})

    def test_same_patch_family_uses_real_raidbots_catalog_build(self):
        build, status = CurrentGearCatalogSource._resolve_catalog_build(
            '12.1.0.69587', '12.1.0.69497',
        )
        self.assertEqual(build, '12.1.0.69497')
        self.assertEqual(status, 'raidbots_lagging')

    def test_same_branch_different_patch_keeps_available_catalog(self):
        build, status = CurrentGearCatalogSource._resolve_catalog_build('12.1.5.70000', '12.1.0.69497')
        self.assertEqual(build, '12.1.0.69497')
        self.assertEqual(status, 'raidbots_lagging')

    def test_special_mythic_drop_adds_344_variant_and_native_socket(self):
        item = {
            'inventory_type': 1,
            'metadata': {'native_socket_types': ['prismatic']},
            'variants': [],
        }
        profile = {'tracks': {'champion': [300], 'hero': [315], 'myth': [328]}}
        CurrentGearCatalogSource._add_drop_variants(
            item, profile, 'raid', [{'type': 'raid', 'encounter': '最终首领'}], special_mythic=True,
        )
        special = next(row for row in item['variants'] if row['item_level'] == 344)
        self.assertEqual((special['upgrade_track'], special['track_rank'], special['track_max_rank']), ('myth', 9, 6))
        self.assertEqual(special['socket_count'], 1)
        self.assertTrue(special['metadata']['special_mythic_drop'])

    def test_jewelry_gets_one_base_socket_and_preserves_one_extra_native_socket(self):
        normal_neck = CurrentGearCatalogSource._base_item(
            {'id': 31, 'name': 'Normal Neck', 'inventoryType': 2, 'itemClass': 4},
            'equipment', ('neck',),
        )
        special_ring = CurrentGearCatalogSource._base_item(
            {
                'id': 32, 'name': 'Special Ring', 'inventoryType': 11, 'itemClass': 4,
                'socketInfo': {'sockets': [{'type': 'PRISMATIC'}]},
            },
            'equipment', ('finger',),
        )
        self.assertEqual(normal_neck['metadata']['native_socket_types'], ['prismatic'])
        self.assertEqual(special_ring['metadata']['native_socket_types'], ['prismatic', 'prismatic'])
        self.assertTrue(normal_neck['metadata']['jewelry_socket_baseline_applied'])

    def test_only_head_wrists_and_waist_can_receive_added_sockets(self):
        rules = CurrentGearCatalogSource._socket_addition_rules({
            'sockets': [
                {'slot': 'head', 'vault': 1},
                {'slot': 'wrist', 'vault': 1},
                {'slot': 'waist', 'vault': 1},
                {'slot': 'finger', 'extraSockets': 1},
                {'slot': 'neck', 'extraSockets': 1},
            ],
        })
        self.assertEqual([row['slot'] for row in rules], ['head', 'wrists', 'waist'])

    def test_delve_drop_variants_stop_at_hero_six(self):
        item = {'inventory_type': 1, 'metadata': {}, 'variants': []}
        profile = {
            'tracks': {
                'champion': [292, 295, 298, 302, 305, 308],
                'hero': [305, 308, 311, 315, 318, 321],
                'myth': [318, 321, 324, 328, 331, 334],
            },
        }
        CurrentGearCatalogSource._add_drop_variants(
            item, profile, 'delve', [{'type': 'delve', 'instance': 'Delves Season 2'}],
        )
        self.assertEqual({row['upgrade_track'] for row in item['variants']}, {'champion', 'hero'})
        highest = max(item['variants'], key=lambda row: row['item_level'])
        self.assertEqual((highest['upgrade_track'], highest['track_rank'], highest['track_max_rank']), ('hero', 6, 6))
        self.assertEqual(highest['item_level'], 321)

    def test_enhancement_source_keeps_only_highest_current_quality(self):
        rows = [
            {'itemId': 1, 'expansion': 11, 'quality': 2, 'craftingQuality': 1, 'slot': 'socket', 'tokenizedName': 'gem_1'},
            {'itemId': 2, 'expansion': 11, 'quality': 4, 'craftingQuality': 1, 'slot': 'socket', 'tokenizedName': 'gem_1'},
            {'itemId': 3, 'expansion': 11, 'quality': 4, 'craftingQuality': 2, 'slot': 'socket', 'tokenizedName': 'gem_2'},
        ]
        self.assertEqual(
            [row['itemId'] for row in CurrentGearCatalogSource._highest_quality_enhancements(rows)],
            [3],
        )

    def test_embellishment_source_keeps_only_highest_effect_value(self):
        rows = [
            {
                'id': 21, 'name': 'Sunfire Lining', 'expansion': 11, 'quality': 3,
                'craftingQuality': 1, 'craftingCategoryId': 7,
                'itemLimit': {'category': 512, 'quantity': 2},
            },
            {
                'id': 22, 'name': 'Sunfire Lining', 'expansion': 11, 'quality': 3,
                'craftingQuality': 2, 'craftingCategoryId': 7,
                'itemLimit': {'category': 512, 'quantity': 2},
            },
        ]
        selected = CurrentGearCatalogSource._highest_quality_embellishments(rows)
        self.assertEqual([row['id'] for row in selected], [22])

    def test_current_catalyst_tier_sets_are_added_as_raid_equipment(self):
        by_id = {}
        CurrentGearCatalogSource._add_tier_set_items(
            by_id,
            [{
                'id': 271454, 'name': 'Tier Shoulders', 'expansion': 11,
                'itemSetId': 2067, 'itemClass': 4, 'itemSubClass': 4,
                'inventoryType': 3, 'allowableClasses': [1],
                'sources': [{'instanceId': -100, 'encounterId': -100}],
            }],
            [{
                'id': 2067, 'name': 'Jade Warlord', 'items': [271454],
                'spells': [{'spellId': 1296645, 'reqItems': 2, 'specId': 72}],
            }],
            {'tracks': {'champion': [292], 'hero': [305], 'myth': [318]}},
            {'id': -100, 'type': 'catalyst'},
            [1302],
            {1302: {'id': 1302, 'name': 'The Venomous Abyss'}},
        )
        item = by_id[271454]
        self.assertEqual(item['allowable_class_mask'], 1)
        self.assertTrue(item['metadata']['is_tier_set'])
        self.assertEqual(item['effect_refs'][0]['spec_id'], 72)
        self.assertEqual({row['upgrade_track'] for row in item['variants']}, {'champion', 'hero', 'myth'})
        self.assertEqual(item['variants'][0]['sources'][0]['type'], 'raid')
        self.assertEqual(item['variants'][0]['sources'][0]['encounter_zh'], '迷失的探险者')
        self.assertEqual([row['encounter_id'] for row in item['variants'][0]['sources']], [2894, 2895])
        self.assertEqual({row['instance_id'] for row in item['variants'][0]['sources']}, {1320})

    def test_tier_sources_cover_all_current_classes_and_only_set_slots(self):
        from botend.services.gear_builder_tier_sources import tier_set_sources

        for set_id in range(2055, 2068):
            for slot, encounter_id in {'hands': 2874, 'shoulders': 2894, 'chest': 2882, 'legs': 2871, 'head': 2887}.items():
                with self.subTest(set_id=set_id, slot=slot):
                    sources = tier_set_sources({'item_set_id': set_id}, slot)
                    self.assertEqual([row['encounter_id'] for row in sources], [encounter_id, 2895])
                    self.assertEqual(len(sources[0]['loot_item_ids']), 4)
                    self.assertEqual(sources[1]['loot_item_ids'], [270909])
        for metadata, slot in [({}, 'head'), ({'item_set_id': 1}, 'head'), ({'item_set_id': 2067}, 'feet')]:
            self.assertIsNone(tier_set_sources(metadata, slot))

    def test_wowhead_tooltip_parser_extracts_scaled_stats_and_crafted_options(self):
        details = _tooltip_details({
            'name': '破法者的步伐', 'quality': 4, 'icon': 'inv_boot',
            'tooltip': (
                '<span>266护甲</span><br><span>+138 [力量 or 智力]</span>'
                '<br><span>+2,832 耐力</span><br><span>+74 随机属性1</span>'
                '<br><span>+74 随机属性2</span><br>装备：测试效果。'
            ),
        })
        self.assertEqual(details['stats']['armor'], 266)
        self.assertEqual(details['stats']['stamina'], 2832)
        self.assertEqual(details['primary_options'], {'strength': 138, 'intellect': 138})
        self.assertEqual(details['secondary_total'], 148)
        self.assertEqual(details['effects'][0]['description_zh'], '装备：测试效果。')

    def test_embellishment_tooltips_preserve_full_chinese_property(self):
        from pathlib import Path
        from botend.services.wow_item_text import normalize_catalog_text
        rows = json.loads((Path(__file__).parent / 'fixtures/embellishment_tooltips_zh.json').read_text())
        expected = {
            240165: '周期性效果的治疗和伤害可使主属性提高5点，持续15秒，最多叠加5次。',
            251490: '所有珠宝加工修饰都以双倍强度生效。',
            257741: '造成最多698点火焰伤害或1051点治疗效果。',
            273063: '若此效果由爆击触发，则改为提高你最高的次要属性。',
        }
        for row in rows:
            with self.subTest(item_id=row['id']):
                details = _tooltip_details(row['payload'])
                item = normalize_catalog_text({**details, 'catalog_type': 'embellishment',
                    'variants': [{'effects': details['effects']}]})
                effects = item['variants'][0]['effects']
                self.assertEqual(len(effects), 1)
                text = effects[0]['description_zh']
                self.assertIn(expected[row['id']], text)
                for unwanted in ('primaryStat', '附加制作材料', '配方难度', '用于：', '拍卖行', '售价'):
                    self.assertNotIn(unwanted, text)

    def test_wowhead_tooltip_parser_keeps_embellishment_and_tier_descriptions(self):
        details = _tooltip_details({
            'name': '圣佑穿山甲护符', 'quality': 3,
            'tooltip': (
                '<div>提供下列属性：你的增益性技能有几率赋予全能。</div><br>'
                '<span>(2) 组合 狂怒: 怒击的伤害提高15%。</span><br>'
                '<span>(4) 组合 狂怒: 嗜血的伤害提高10%。</span>'
            ),
        })
        self.assertEqual(details['description_zh'], '')
        self.assertIn('提供下列属性', details['effects'][0]['description_zh'])
        self.assertIn('(2) 组合 狂怒', details['effects'][1]['description_zh'])
        self.assertEqual(len(details['effects']), 3)

    def test_wowhead_tooltip_parser_keeps_english_fallback_stats_and_effects(self):
        details = _tooltip_details({
            'name': 'Fallback Trinket', 'quality': 4, 'icon': 'inv_trinket',
            'tooltip': (
                '<span>+1,234 Strength</span><br><span>+321 Critical Strike</span>'
                '<br><span>Equip: Your attacks grant a test bonus.</span>'
            ),
        })
        self.assertEqual(details['name'], 'Fallback Trinket')
        self.assertEqual(details['name_zh'], '')
        self.assertEqual(details['stats'], {'strength': 1234, 'crit': 321})
        self.assertEqual(
            details['effects'],
            [{'description': 'Equip: Your attacks grant a test bonus.'}],
        )

    def test_wowhead_tooltip_parser_uses_structural_regions_for_dynamic_primary_and_effects(self):
        details = _tooltip_details({
            'name': '大副的甲壳结界', 'quality': 4,
            'tooltip': (
                '<table><tr><td><!--rf--><span><!--stat72-->+159 [敏捷 or 力量]</span>'
                '<!--ebstats--><!--egstats--><!--eistats--><!--nameDescStats--></td></tr></table>'
                '<table><tr><td><!--useText:0:2--><span>使用: '
                '<a>部署甲壳结界，累计化解400911点伤害。<br><br>'
                '结界会造成19946点物理伤害。</a></span><!--useText:2--></td></tr></table>'
            ),
        })
        self.assertEqual(details['stats'], {})
        self.assertEqual(details['primary_options'], {'agility': 159, 'strength': 159})
        self.assertEqual(len(details['effects']), 1)
        self.assertIn('使用:', details['effects'][0]['description_zh'])
        self.assertIn('19946点物理伤害', details['effects'][0]['description_zh'])

    def test_wowhead_tooltip_parser_never_treats_effect_amount_as_static_stat(self):
        details = _tooltip_details({
            'name': '乌拉特克贪婪之心', 'quality': 4,
            'tooltip': (
                '<table><tr><td><!--rf--><!--ebstats--><span>+136暴击</span>'
                '<!--egstats--><!--eistats--><!--nameDescStats--></td></tr></table>'
                '<table><tr><td><!--useText:0:2--><span>使用: '
                '<a>获得387力量或敏捷，造成11589点物理伤害，并进一步提高43点。</a>'
                '</span><!--useText:2--></td></tr></table>'
            ),
        })
        self.assertEqual(details['stats'], {'crit': 136})
        self.assertNotIn('strength', details['stats'])
        self.assertEqual(len(details['effects']), 1)

    def test_wowhead_tooltip_cache_can_be_forced_to_refresh_hotfixed_effects(self):
        old_payload = {
            'name': '无羁深仇腿甲',
            'tooltip': '<span>装备：你的法术和技能有几率使你的精通提高378。</span>',
        }
        current_payload = {
            'name': '无羁深仇腿甲',
            'tooltip': '<span>装备：你的法术和技能有几率使你的暴击提高378。</span>',
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_dir = Path(temp_dir)
            cache_path = cache_dir / '271878-344.json'
            cache_path.write_text(json.dumps(old_payload, ensure_ascii=False), encoding='utf-8')

            cached_source = CurrentGearCatalogSource(cache_dir=temp_dir, wowhead_cache_ttl_hours=6)
            with patch.object(cached_source, '_get_json') as get_json:
                cached = cached_source._wowhead_tooltip(271878, 344, cache_dir)
            get_json.assert_not_called()
            self.assertIn('精通提高', cached['effects'][0]['description_zh'])

            refresh_source = CurrentGearCatalogSource(cache_dir=temp_dir, refresh_wowhead_cache=True)
            with patch.object(refresh_source, '_get_json', return_value=current_payload) as get_json:
                refreshed = refresh_source._wowhead_tooltip(271878, 344, cache_dir)
            get_json.assert_called_once()
            self.assertIn('暴击提高', refreshed['effects'][0]['description_zh'])
            self.assertNotIn('精通提高', refreshed['effects'][0]['description_zh'])


@override_settings(OSS_CONFIG={
    'access_key_id': 'test', 'access_key_secret': 'test', 'region': 'cn-test',
    'bucket_name': 'test', 'base_url': 'https://oss.example.test',
}, PROXY_CONFIG={'http': 'socks5://proxy.test:1080', 'https': 'socks5://proxy.test:1080'})
class GearBuilderIconSyncTests(TestCase):
    @patch('botend.services.gear_builder_icon_sync.ossUploadBytes', return_value='https://oss.example.test/icon.jpg')
    @patch('botend.services.gear_builder_icon_sync.requests.get')
    @patch('botend.services.gear_builder_icon_sync.requests.head')
    def test_streams_missing_icons_directly_and_skips_existing_objects(self, head, get, upload):
        head.side_effect = [SimpleNamespace(status_code=404), SimpleNamespace(status_code=200)]
        get.return_value = SimpleNamespace(status_code=200, content=b'\xff\xd8\xff' + b'x' * 200)
        report = GearBuilderIconSync(workers=1).sync(['inv_missing', 'inv_existing'])
        self.assertEqual(report['uploaded'], 1)
        self.assertEqual(report['skipped'], 1)
        self.assertEqual(report['failed'], 0)
        upload.assert_called_once_with(
            b'\xff\xd8\xff' + b'x' * 200,
            'wow_icons_oss/medium/inv_missing.jpg',
        )
        self.assertEqual(get.call_args.kwargs['proxies'], {
            'http': 'socks5://proxy.test:1080', 'https': 'socks5://proxy.test:1080',
        })
        self.assertEqual(head.call_args.kwargs['proxies'], {
            'http': 'socks5://proxy.test:1080', 'https': 'socks5://proxy.test:1080',
        })


class GearBuilderFrontendContractTests(TestCase):
    def test_current_state_can_overwrite_an_existing_online_loadout(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / 'static/portal/js/gear_builder.js').read_text(encoding='utf-8')

        self.assertIn('data-overwrite-online-loadout', script)
        self.assertIn('data-overwrite-online', script)
        self.assertIn('async function saveOnlineLoadout(existingRecord = null)', script)
        self.assertIn('id: existingRecord?.id || undefined', script)
        self.assertIn('await saveOnlineLoadout(record)', script)

    def test_candidate_requests_are_slot_scoped_and_stale_responses_are_ignored(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / 'static/portal/js/gear_builder.js').read_text(encoding='utf-8')

        self.assertNotIn('if (candidateLoading) return;', script)
        self.assertIn('if (!reset && candidateLoading) return;', script)
        self.assertIn('let candidateRequestId = 0;', script)
        self.assertIn('const requestId = reset ? ++candidateRequestId : candidateRequestId;', script)
        self.assertIn('const requestedPage = reset ? 1 : candidatePage + 1;', script)
        self.assertIn('candidatePage = responsePage;', script)
        self.assertIn('if (requestId !== candidateRequestId) return;', script)
        self.assertIn('data-candidate-slot=', script)
        self.assertIn('async function addItem(item, variant, targetSlot = state.selectedSlot)', script)
        self.assertIn('if (targetSlot !== state.selectedSlot)', script)
        self.assertIn('state.equipment[targetSlot] = entry;', script)

    def test_canonical_tooltip_preserves_backend_source_order(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / 'static/portal/js/gear_builder.js').read_text(encoding='utf-8')
        branch = script[
            script.index('if (canonicalTooltip) {'):
            script.index('const values = [];')
        ]

        self.assertIn('return canonicalTooltip;', branch)
        self.assertNotIn('sortTooltipStats(canonicalTooltip)', branch)

    def test_detail_description_uses_tooltip_content_with_sidebar_styles(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / 'static/portal/js/gear_builder.js').read_text(encoding='utf-8')
        styles = (root / 'static/portal/css/gear_builder.css').read_text(encoding='utf-8')
        detail = script[script.index('function renderDetail()'):script.index('function craftingFields(entry)')]

        self.assertIn('const description = tooltipText(item, variant);', detail)
        self.assertIn('window.WowItemTooltip.renderContent', detail)
        self.assertIn('class="gear-detail-description"', detail)
        self.assertNotIn('class="wow-item-tooltip gear-detail-description"', detail)
        self.assertRegex(styles, r'\.gear-detail-description\s*\{[^}]*display:\s*grid;')
        self.assertRegex(styles, r'\.gear-detail-description\s*\{[^}]*color:\s*var\(--gear-text\);')

    def test_detail_attributes_use_single_column(self):
        root = Path(__file__).resolve().parents[2]
        styles = (root / 'static/portal/css/gear_builder.css').read_text(encoding='utf-8')

        self.assertRegex(styles, r'\.gear-detail-stats\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);')

    def test_shared_header_and_frontend_contract(self):
        root = Path(__file__).resolve().parents[2]
        header = (root / 'templates/portal/_header.html').read_text(encoding='utf-8')
        template = (root / 'templates/portal/gear_builder.html').read_text(encoding='utf-8')
        script = (root / 'static/portal/js/gear_builder.js').read_text(encoding='utf-8')
        styles = (root / 'static/portal/css/gear_builder.css').read_text(encoding='utf-8')
        self.assertIn('/portal/gear-builder/', header)
        self.assertIn('职业配装器', header)
        for value in ('装备', '强化', '美化', '宝石', '永久附魔', '导入 SimC', '复制 SimC', '绿字', '游戏预览', '角色装备预览', '保存配装', '配装列表', '保存配装到线上', '分享短链接', '线上配装'):
            self.assertIn(value, template)
        self.assertIn('gear-add-socket', template)
        self.assertEqual(template.count('class="gear-enhancement-section"'), 3)
        self.assertEqual(template.count('<summary class="gear-enhancement-heading">'), 3)
        self.assertNotIn('<details class="gear-enhancement-section" open>', template)
        for value in ('localStorage', 'CompressionStream', 'parse', 'crafted_stats', 'data-wow-item-tooltip'):
            self.assertIn(value, script)
        for value in ('SHARE_FORMAT_VERSION = 4', 'compactShareState', 'compactVariantReference', 'hydrateSharePayload', 'endpoints.share'):
            self.assertIn(value, script)
        hydration = script.split('async function hydrateSharePayload(payload)', 1)[1].split('async function encodeShare', 1)[0]
        self.assertIn('[2, 3, 4].includes(version)', hydration)
        self.assertIn('structuredClone(row[8])', hydration)
        self.assertIn('strict: true', hydration)
        self.assertIn('e: requestRows', hydration)
        self.assertNotIn('row.slice(0, 8)', hydration)
        self.assertIn('assertCompleteResolution(requestRows, response, version)', hydration)
        for value in ('buildSimcProfile', 'simcEquipmentLine', 'SIMC_CRAFTED_STAT_IDS', 'gem_id=', 'enchant_id=', 'navigator.clipboard.writeText(profile)'):
            self.assertIn(value, script)
        for value in ('refreshOnlineLoadouts', 'saveOnlineLoadout', 'loadOnlineLoadout', 'deleteOnlineLoadout', 'copyShortShare', 'initialShareToken'):
            self.assertIn(value, script)
        for value in ('data-loadout-source', 'data-load-online-loadout', 'data-delete-online-loadout', '本地 ${savedLoadouts.length} · 线上 ${onlineLoadouts.length}'):
            self.assertIn(value, script)
        self.assertIn('const next = normalizeState(payload);', hydration)
        self.assertIn('snapshotSlots: validated.snapshotSlots', hydration)
        self.assertIn('const validated = await hydrateSharePayload({', hydration)
        for value in ('LOADOUT_LIBRARY_KEY', 'MAX_SAVED_LOADOUTS = 30', 'readSavedLoadouts', 'saveCurrentLoadout', 'loadSavedLoadout', 'deleteSavedLoadout'):
            self.assertIn(value, script)
        self.assertIn('code: await encodeShare(compactShareState(state))', script)
        self.assertRegex(template, r"portal/js/gear_builder\.js' %}\?v=\d{8}_[a-z0-9_]+")
        self.assertRegex(template, r"wow-item-tooltip\.js' %}\?v=[a-zA-Z0-9_]+")
        self.assertNotIn('class="gear-option-stat" title=', script)
        self.assertIn('const seen = new Set();', script)
        for value in ('tooltipLineIdentity', 'isStandaloneTooltipStatLine', 'isRedundantDescriptionLine', 'variantEffectDescriptions'):
            self.assertIn(value, script)
        tooltip_script = (root / 'static/shared/js/wow-item-tooltip.js').read_text(encoding='utf-8')
        self.assertIn('window.__wowItemTooltipInitialized', tooltip_script)
        self.assertRegex(template, r"portal/css/gear_builder\.css' %}\?v=\d{8}_[a-z0-9_]+")
        for value in ('gear-owned-add-icon', 'gear-owned-add-label', 'is-saving', 'is-added', '再次点击会增加数量'):
            self.assertIn(value, script)
        self.assertIn('.gear-owned-add:focus-visible', styles)
        self.assertIn('event.target.closest("button")', script)
        self.assertEqual(template.count('data-exclude-stat='), 4)
        self.assertIn('excludedSources, excludedStats', script)
        self.assertIn('WowGearCatalog.filter', script)
        self.assertIn('.gear-loadout-panel', styles)
        self.assertIn('id="gear-actions-toggle"', template)
        self.assertIn('id="gear-actions-panel"', template)
        self.assertIn('class="gear-actions-label">SimC', template)
        self.assertIn('class="gear-actions-label">保存与分享', template)
        self.assertIn('.gear-actions-panel[hidden]', styles)
        self.assertIn('renderCandidates();\n        renderDetail();', script)
        current_item_branch = script[
            script.index('Number(current?.item?.item_id) === Number(item.item_id)'):
            script.index('const replacing = Boolean(current);')
        ]
        self.assertIn('renderDetail();', current_item_branch)
        self.assertIn('openDetail();', current_item_branch)
        for value in ('socketCapacity', 'addedSocket', 'totalsAndEffects', 'gear-option-check'):
            self.assertIn(value, script)
        for value in ('enhancementSummary', 'gear-slot-enhancements', 'item.description'):
            self.assertIn(value, script)
        self.assertIn('const SUMMARY_STATS = ["crit", "haste", "mastery", "versatility"]', script)
        self.assertIn('secondary_stat_conversion', script)
        self.assertIn('gear-stat-percent', script)
        self.assertIn('const BASE_SECONDARY_PERCENTAGES = Object.freeze({', script)
        self.assertIn('crit: 5', script)
        self.assertIn('mastery: 8', script)
        self.assertIn('return (basePercent + ratingPercent) * coefficient;', script)
        self.assertIn('5% 基础暴击', script)
        self.assertIn('8% 基础精通', script)
        self.assertIn('const ADDITIONAL_SOCKET_SLOTS = new Set(["head", "wrists", "waist"])', script)
        self.assertIn('if (!ADDITIONAL_SOCKET_SLOTS.has(family)) return null;', script)
        self.assertIn('data-select-item', script)
        self.assertNotIn('data-add-item', script)
        self.assertIn('SECONDARY_STATS.has(key)', script)
        for value in ('renderPreview', 'data-preview-slot', 'preview_item_level', 'state.viewMode === "preview"'):
            self.assertIn(value, script)
        self.assertIn('background: #eef3f8;', styles)
        for dark_preview_color in ('#0a1020', '#101827', '#151f32', '#080d17'):
            self.assertNotIn(dark_preview_color, styles)
