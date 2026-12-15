from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json

from django.core.management import CommandError, call_command
from django.test import TestCase

from botend.models import SeasonMeta, WowDataUpdateState, WowItemSnapshot, WowItemVariantSnapshot as Variant, WowTalentVersion
from botend.services import ptr_fabled
from botend.services.gear_builder import import_simc_profile, serialize_item
from botend.services.gear_builder_branch import builder_scope
from botend.services.ptr_fabled_import import load
from botend.services.gear_builder_branch import active_ptr_build
from botend.services.ptr_journal_difficulty import BATCH, BUILD, OVERLAY, PTR_SEASON
from botend.services.variant_text import catalog_text
from botend.services.wow_item_icon_asset import ptr2_variant_icon_source


class PtrFabledTests(TestCase):
    root = '/portal/api/gear-builder/'

    @classmethod
    def setUpTestData(cls):
        cls.season = SeasonMeta.objects.create(
            season_key=PTR_SEASON, game_build=BUILD, gear_batch_key=BATCH, gear_sync_status='ready',
            is_active=False, mplus_zone_id=0, raid_zone_id=0, gear_sync_report={'preview_digest': OVERLAY},
        )
        WowDataUpdateState.objects.create(branch='ptr', published_build=BUILD)
        WowTalentVersion.objects.create(branch='ptr', key='ptr-fabled-test', is_active=True, current_build=BUILD)
        cls.shared = WowItemSnapshot.objects.create(
            item_id=285241, name='Existing shared ring', name_zh='共享物品', icon='shared_icon',
            description_zh='共享说明', metadata={'branch_display': {'retail': {'name_zh': '正式服描述'}}},
        )

    def preflight(self, token=None):
        stdout = StringIO()
        call_command('import_ptr_fabled', apply_before=token, stdout=stdout)
        return json.loads(stdout.getvalue())

    def apply_package(self):
        return self.preflight(self.preflight()['before'])

    def catalog(self, character='Warrior', spec='Fury', slot='chest', **params):
        response = self.client.get(self.root + 'catalog/', {
            'class': character, 'spec': spec, 'slot': slot, 'branch': 'ptr', **params,
        })
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_picker_uses_branch_and_major_version(self):
        self.apply_package()
        WowTalentVersion.objects.filter(branch='ptr').update(current_build='12.2.0.71330')
        for build in (BUILD, '12.2.0.71330', '12.2.0.71371', '12.2.0.71200', '', '12.1.7.71423'):
            with self.subTest(build=build):
                WowDataUpdateState.objects.filter(branch='ptr').update(published_build=build)
                valid = build.startswith('12.2.')
                self.assertEqual(active_ptr_build(), build if valid else '')
                season = SeasonMeta.objects.get(pk=self.season.pk)
                expected = 'pending' if not valid else ptr_fabled.REVIEWED_SHA256
                self.assertEqual(ptr_fabled.picker_state(season), expected)

        WowDataUpdateState.objects.filter(branch='ptr').update(published_build='12.2.0.71371')
        self.assertEqual(self.preflight()['insert'], 0)
        self.assertEqual([v['item_id'] for v in self.catalog(source='fabled')['items']], [284155])
        Variant.objects.filter(ptr_fabled.reserved()).update(game_build='12.2.1.72000')
        self.assertEqual([v['item_id'] for v in self.catalog(source='fabled')['items']], [284155])
        WowTalentVersion.objects.filter(branch='ptr').update(current_build='12.1.7.71423')
        self.assertEqual(active_ptr_build(), '')
        self.assertEqual(ptr_fabled.picker_state(SeasonMeta.objects.get(pk=self.season.pk)), 'pending')

    def test_seal_preflight_stale_replay_and_shared_facts(self):
        package = load()
        self.assertEqual(sha256(ptr_fabled.PACKAGE_PATH.read_bytes()).hexdigest(), ptr_fabled.REVIEWED_SHA256)
        self.assertEqual(len(package['items']), 10)
        shared_before = WowItemSnapshot.objects.filter(pk=self.shared.pk).values().get()
        first = self.preflight()
        self.assertEqual((first['items'], first['rows'], first['insert'], first['applied']), (10, 10, 10, False))
        self.assertEqual(WowItemSnapshot.objects.count(), 1)
        self.assertFalse(Variant.objects.exists())
        self.assertTrue(self.preflight(first['before'])['applied'])
        with self.assertRaisesMessage(CommandError, 'stale'):
            self.preflight(first['before'])
        self.assertEqual(self.apply_package()['insert'], 0)
        self.assertEqual(WowItemSnapshot.objects.filter(pk=self.shared.pk).values().get(), shared_before)
        self.assertEqual(Variant.objects.filter(ptr_fabled.approved()).count(), 10)
        Variant.objects.filter(item=self.shared).update(socket_count=2)
        with self.assertRaisesMessage(CommandError, '冲突'):
            self.preflight()
        Variant.objects.filter(item=self.shared).update(upgrade_track='myth')
        self.assertEqual(self.catalog(slot='finger1')['items'], [])

    def test_picker_filters_projection_and_all_published_icons(self):
        before = self.catalog(snapshot=1)['snapshot']['generation']
        self.apply_package()
        groups = (
            ('Mage', 'Frost', {'feet': 288773, 'chest': 288774}),
            ('Rogue', 'Outlaw', {'waist': 288775, 'legs': 288776}),
            ('Shaman', 'Elemental', {'shoulders': 288777, 'head': 288778}),
            ('Warrior', 'Fury', {'chest': 284155, 'hands': 288779}),
        )
        slots = {slot for _, _, own in groups for slot in own} | {'back', 'finger1'}
        for character, spec, own in groups:
            expected = {**own, 'back': 288780, 'finger1': 285241}
            with self.subTest(character=character):
                for slot in sorted(slots):
                    ids = [item['item_id'] for item in self.catalog(character, spec, slot, source='fabled')['items']]
                    self.assertEqual(ids, [expected[slot]] if slot in expected else [], slot)
        warrior, = self.catalog()['items']
        paladin, = self.catalog('Paladin', 'Holy')['items']
        self.assertEqual(warrior['variants'][0]['stats']['strength'], 315)
        self.assertNotIn('intellect', warrior['variants'][0]['stats'])
        self.assertEqual(paladin['variants'][0]['stats']['intellect'], 315)
        self.assertNotIn('strength', paladin['variants'][0]['stats'])
        self.assertEqual(self.catalog(exclude_sources='fabled')['items'], [])
        expanded = self.catalog(snapshot=1)
        packed = self.catalog(snapshot=1, text_format=1)
        self.assertNotEqual(expanded['snapshot']['generation'], before)
        self.assertEqual(expanded['source_groups']['fabled'], ['fabled'])
        self.assertIn('variant_text_templates', packed)
        self.assertEqual(catalog_text(packed, expand=True)['items'], expanded['items'])

        for row in Variant.objects.select_related('item').order_by('pk'):
            item = serialize_item(row.item, [row])
            variant, = item['variants']
            self.assertTrue(item['icon_url'].startswith('https://oss.wowdaily.cn/site-images/v1/'), item)
            self.assertEqual(len(variant['fabled_stats']), 2)
            self.assertTrue(variant['tooltip'].startswith('物品等级 389\n异闻\n'))
            self.assertIn('银月城化生台', variant['tooltip'])
            for stat in variant['fabled_stats']:
                self.assertIn(f"+{stat['amount']} {stat['name_zh']}", variant['tooltip'])
                self.assertNotIn(stat['key'], variant['stats'])
            invalid = deepcopy(row.metadata)
            invalid['tooltip_evidence']['url'] += '&x=1'
            self.assertEqual(ptr2_variant_icon_source(item['item_id'], invalid), '')
        ring = self.catalog(slot='finger1')['items'][0]['variants'][0]
        self.assertEqual((ring['socket_types'], ring['socket_count'], ring['max_equipped'], ring['unique_group']),
                         (['prismatic'], 1, 1, '至臻巧思指环'))
        self.assertIn('装备唯一', ring['tooltip'])
        self.assertEqual(ring['tooltip'].count('棱彩插槽'), 1)
        self.assertLess(ring['tooltip'].index('进攻整备'), ring['tooltip'].index('上面刻着'))

    def test_simc_and_share_round_trip_with_branch_and_build_isolation(self):
        self.apply_package()
        entry = next(row for row in load()['items'] if row['item_id'] == 284155)
        bonus = '/'.join(map(str, entry['bonus_ids']))
        profile = f'paladin="PTR"\nspec=holy\nchest=forged_order_breastplate,id=284155,ilevel=389,bonus_id={bonus}'
        with builder_scope('ptr'):
            parsed = import_simc_profile(profile)
            imported, = parsed['equipment']
            self.assertFalse(parsed['warnings'])
            self.assertEqual(imported['variant']['stats']['intellect'], 315)
            self.assertEqual(imported['item']['variants'][0]['stats'], imported['variant']['stats'])
            for wrong in (profile.replace('389', '388'), profile.replace(bonus, '13955'), profile.split(',bonus_id')[0]):
                invalid = import_simc_profile(wrong)
                self.assertEqual(invalid['equipment'], [])
                self.assertTrue(invalid['warnings'])

        args = dict(v=4, c='Paladin', s='Holy', b=BATCH,
                    e=[['chest', 284155, imported['variant']['key'], [], 0, [], 0, 0]], strict=True)
        share = self.root + 'resolve-share/'
        ptr = self.client.post(share + '?branch=ptr', args, content_type='application/json')
        self.assertEqual(ptr.status_code, 200, ptr.content)
        restored = ptr.json()['equipment']['chest']['variant']
        self.assertEqual(restored['fabled_stats'], imported['variant']['fabled_stats'])
        self.assertEqual(self.client.post(share, args, content_type='application/json').status_code, 400)
        self.assertEqual(self.catalog(branch='retail', source='fabled')['items'], [])
        for branch, expected in [('ptr', True), ('retail', False)]:
            bootstrap = self.client.get(self.root + 'bootstrap/', {'branch': branch}).json()
            self.assertEqual('fabled' in bootstrap, expected)
            self.assertEqual(any(row['key'] == 'fabled' for row in bootstrap['upgrade_tracks']), expected)

        WowDataUpdateState.objects.filter(branch='ptr').update(published_build='12.1.7.71423')
        self.assertEqual(self.catalog(source='fabled')['items'], [])
        with builder_scope('ptr'):
            self.assertEqual(import_simc_profile(profile)['equipment'], [])
        with self.assertRaisesMessage(CommandError, 'build changed'):
            self.preflight()
