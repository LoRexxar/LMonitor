from django.test import SimpleTestCase, TestCase

from botend.journal_models import JournalRelease
from botend.models import SeasonMeta, WowItemSnapshot, WowItemVariantSnapshot
from botend.services.gear_builder import serialize_variant
from botend.services.gear_builder_branch import PTR_BATCH_PREFIX, PTR_SEASON
from botend.services.ptr_item_reference import reference_rows
from botend.services.variant_text import encode

from botend.services.ptr_item_reference import effect_rows
from botend.services.ptr_preview_localization import _effect_text


class PtrItemEffectTests(SimpleTestCase):
    def test_prose_with_correct_numbers_and_false_official_label_is_not_an_effect(self):
        english = 'Use: Commune with the Worldsoul and gain 327 Mastery, Critical Strike, and Haste for 15 sec. (1 Min, 30 Sec Cooldown)'
        fake = {'description': english, 'description_zh': '原文涉及327点，15秒，1分钟，30秒，以上为翻译说明。',
                'ptr_text_sources': {'description_zh': 'official'}}
        self.assertEqual(_effect_text('282513', fake, {}, {}, {}), ('', english))
        row, = effect_rows('12.2.0.71269', 282513, [fake], [fake])
        self.assertIn('获得327精通、暴击和急速', row['description_zh'])
        self.assertNotIn('说明', row['description_zh'])
        self.assertEqual(row['ptr_text_sources']['description_zh'], 'machine')
        for build, item, source in [('12.2.0.71270', 282513, english),
                                    ('12.2.0.71269', 282514, english),
                                    ('12.2.0.71269', 282513, english.replace('gain', 'lose'))]:
            with self.subTest(build=build, item=item, source=source):
                self.assertEqual(effect_rows(build, item, [{'description': source}], [fake]),
                                 [{'description': source}])

    def test_complete_official_source_and_all_conditional_effects_are_preserved(self):
        raw = [dict(description='Equip: Your attacks have a high chance to uncover a shiny to stash in the bucket. '
                                'Up to 20 shinies can fit at a time.'),
               dict(description='Use: Dump your stash to bribe a gronnling to assist you for 20 sec. '
                                'Your minion gains 56587 health and deals increased damage per shiny. '
                                '40% of your damage taken is redirected to the gronnling until its demise. '
                                '(20 Sec Cooldown)')]
        equip, use = effect_rows('12.2.0.71269', 281643, raw, [])
        self.assertEqual([r['ptr_text_sources']['description_zh'] for r in (equip, use)], ['official'] * 2)
        self.assertIn('20件', equip['description_zh'])
        for value in ('56587', '40%', '直到它阵亡', '冷却时间：20秒'):
            self.assertIn(value, use['description_zh'])


class PtrStoredEffectTests(TestCase):
    def test_forgebeacon_in_gear_and_journal_before_and_after_packing(self):
        build = '12.2.0.71269'
        digest = 'a' * 64
        batch = PTR_BATCH_PREFIX + build + ':' + digest[:12]
        season = SeasonMeta.objects.create(season_key=PTR_SEASON, is_active=False, game_build=build,
            gear_batch_key=batch, gear_sync_report={'preview_digest': digest}, mplus_zone_id=0, raid_zone_id=0)
        release = JournalRelease(manifest={'ptr_overlays': {'1327': {'artifact_sha256': digest}}})
        item = WowItemSnapshot.objects.create(item_id=282509)
        # Complete enUS tooltip from the build's PTR-2 default (ilvl 389).
        raw = [{'description': 'Use: Activate the beacon and Titanforge yourself. The process is excruciating, '
                'reducing you to 1% of your maximum health, but you gain a shield that absorbs all damage for 8 sec. '
                'If an attack would deal more than 200% of your maximum health to you, the shield breaks immediately.\n'
                'The shield arcs lightning from you every 2 sec, dealing 96043 Nature damage to foes nearby.\n'
                'Valid only for tank specializations. (5 Min Cooldown)'}]
        variant = WowItemVariantSnapshot.objects.create(item=item, season=season, data_branch='ptr', game_build=build,
            batch_key=batch, variant_type='drop_equipment', variant_key='ptr2-tooltip:389', item_level=389,
            effects_json=raw, metadata={'variant_scope': 'ptr-2-default', 'primary_stat_values': {'agility': 299, 'strength': 299},
                'ptr_item': {'source': 'wowhead_ptr_2', 'slot_key': 'trinket', 'inventory_type': 12},
                'tooltip_evidence': {'sha256': '675ee3119bd08fffccf8cde0d5f2d974fd99c4e16ea46e46e42230e795e92ba4',
                                     'url': 'https://nether.wowhead.com/ptr-2/tooltip/item/282509?locale=enus'}})
        for packed in (False, True):
            if packed:
                variant.effects_json = encode(raw, item.variant_text_templates)
                item.save(update_fields=['variant_text_templates'])
                variant.save(update_fields=['effects_json'])
                variant.refresh_from_db()
            self.assertEqual(variant.effects_data, raw)
            with self.subTest(packed=packed, path='journal'):
                row = reference_rows(release, 1327, {'build': build}, [item.item_id])[item.item_id]
                self.assertEqual(row['effect_text_sources'], ['machine'])
                self.assertIn('96043点自然伤害', row['effects'][0])
                self.assertEqual(row['stats'], ['+299 力量 或 +299 敏捷'])
            with self.subTest(packed=packed, path='gear'):
                tooltip = serialize_variant(variant)['tooltip']
                self.assertIn('96043点自然伤害', tooltip)
                self.assertIn('文字含机器译文', tooltip)
