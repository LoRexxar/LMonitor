import hashlib
import io
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import TestCase

from botend.models import SeasonMeta, WowDataUpdateState, WowItemSnapshot, WowItemVariantSnapshot as Variant, WowTalentVersion
from botend.services.gear_builder_branch import active_ptr_build
from botend.services.ptr_journal_difficulty import BATCH, BUILD, OVERLAY, PTR_SEASON


class KeystoneTests(TestCase):
    def setUp(self):
        self.season = SeasonMeta.objects.create(season_key=PTR_SEASON, is_active=False, mplus_zone_id=0,
            raid_zone_id=0, game_build=BUILD, gear_batch_key=BATCH, gear_sync_report={'preview_digest': OVERLAY}, gear_sync_status='ready')
        WowDataUpdateState.objects.create(branch='ptr', published_build=BUILD)
        WowTalentVersion.objects.create(branch='ptr', key='ptr-test', is_active=True, current_build=BUILD)
        self.item = WowItemSnapshot.objects.create(item_id=101, name='Shared identity')
        self.anchor = self.base(self.item, 'dungeon')
        self.raid = self.base(WowItemSnapshot.objects.create(item_id=102), 'raid')
        self.journal = Variant.objects.create(season=self.season, item=self.item, data_branch='ptr',
            batch_key=BATCH, variant_key='ptr2-drop:test', variant_type='drop_equipment', metadata={'difficulty_drop': {}})
        self.package: dict = dict(schema=1, season=PTR_SEASON, build=BUILD, batch=BATCH, branch='ptr',
            tracks={'hero': [201, 202], 'myth': [202, 203]}, pool_sha256='a'*64, curve_sha256='b'*64,
            items=[dict(item_id=101, identity='one', owners=[[7, 8]], anchor_sha256='c'*64, ranks=[
                dict(track=t, rank=r, item_level=l, bonus_ids=[b], stats={'stamina': b}, primary={},
                     quality=4, effects=[], sockets=[], evidence_sha256='e'*64)
                for t,r,l,b in [('hero',1,201,11), ('hero',2,202,12), ('myth',1,202,13), ('myth',2,203,14)]])])
        tmp = TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'transport.json'

    def base(self, item, source):
        facts = dict(name='PTR helm', name_zh='头盔', catalog_type='equipment', slot_key='head',
                     quality=3, item_class_id=4, item_subclass_id=4, inventory_type=1, source='wowhead_ptr_2', icon='')
        return Variant.objects.create(item=item, season=self.season, batch_key=BATCH, data_branch='ptr', game_build=BUILD,
            variant_key='ptr2-tooltip:38', variant_type='drop_equipment', item_level=38, compatible_slots=['head'],
            source_json=[dict(type=source, instance_id=7, encounter_id=8, instance='Dungeon')], stats_json={'stamina': 1},
            metadata={'variant_scope':'ptr-2-default', 'ptr_item':facts, 'tooltip_evidence':{
                'sha256':'c'*64, 'url':f'https://nether.wowhead.com/ptr-2/tooltip/item/{item.item_id}?locale=enus'}})

    def pin(self):
        self.path.write_text(json.dumps(self.package))
        sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.enterContext(patch('botend.services.ptr_keystone.REVIEWED_SHA256', sha))
        self.enterContext(patch('botend.services.ptr_keystone.REVIEWED_ROWS', 4))

    def run_command(self, token=None):
        out = io.StringIO()
        call_command('import_ptr_keystone', str(self.path), stdout=out, apply_before=token)
        return json.loads(out.getvalue())

    def snap(self, **params):
        return self.client.get('/portal/api/gear-builder/catalog/', {'branch':'ptr', 'snapshot':'1', 'slot':'head', **params}).json()

    def test_picker_uses_branch_and_major_version(self):
        from botend.services import ptr_keystone
        self.pin()
        self.run_command(self.run_command()['before'])
        WowTalentVersion.objects.filter(branch='ptr').update(current_build='12.2.0.71330')
        for build in (BUILD, '12.2.0.71330', '12.2.0.71371', '12.2.0.71200', '', '12.1.7.71423'):
            with self.subTest(build=build):
                WowDataUpdateState.objects.filter(branch='ptr').update(published_build=build)
                valid = build.startswith('12.2.')
                self.assertEqual(active_ptr_build(), build if valid else '')
                season = SeasonMeta.objects.get(pk=self.season.pk)
                expected = 'pending' if not valid else ptr_keystone.REVIEWED_SHA256
                self.assertEqual(ptr_keystone.picker_state(season), expected)

        WowDataUpdateState.objects.filter(branch='ptr').update(published_build='12.2.0.71371')
        self.assertEqual(self.run_command()['insert'], 0)
        self.assertEqual(len(self.snap()['items'][0]['variants']), 4)
        Variant.objects.filter(ptr_keystone.reserved()).update(game_build='12.2.1.72000')
        self.assertEqual(len(self.snap()['items'][0]['variants']), 4)
        WowTalentVersion.objects.filter(branch='ptr').update(current_build='12.1.7.71423')
        self.assertEqual(active_ptr_build(), '')
        self.assertEqual(ptr_keystone.picker_state(SeasonMeta.objects.get(pk=self.season.pk)), 'pending')

    def test_simc_skipped_equipped_rank_does_not_promote_bag_and_adaptive_stats_survive(self):
        from botend.services.gear_builder import import_simc_profile
        from botend.services.gear_builder_branch import builder_scope
        rank = self.package['items'][0]['ranks'][0]
        rank['primary'] = {'intellect': 208, 'agility': 208, 'strength': 208}
        self.pin()
        self.run_command(self.run_command()['before'])
        actor = 'mage="Rank test"\nspec=frost\n'
        exact = 'head=helm,id=101,ilevel=201,bonus_id=11'
        with builder_scope('ptr'):
            rejected = import_simc_profile(actor + 'head=helm,id=101,ilevel=202\n### Gear from Bags\n# ' + exact)
            accepted = import_simc_profile(actor + exact)
        with self.subTest('retain input section'):
            self.assertTrue(rejected['warnings'])
            self.assertEqual(rejected['equipment'], [])
            self.assertEqual([r['import_source'] for r in rejected['bag_equipment']], ['simc_bag'])
            self.assertEqual(rejected['owned_equipment'], rejected['bag_equipment'])
        with self.subTest('apply profile specialization to both serialized variants'):
            self.assertFalse(accepted['warnings'])
            row, = accepted['equipment']
            self.assertEqual(row['variant']['key'], 'ptr-mplus:one:hero:1:201')
            for variant in (row['variant'], row['item']['variants'][0]):
                self.assertEqual(variant['stats'], {'stamina': 11, 'intellect': 208})

    def test_refreshed_anchor_cannot_reimport_foreign_spell(self):
        self.anchor.metadata['ptr_effect_refresh'] = dict(build=BUILD, spell_ids=[1323746])
        self.anchor.save(update_fields=['metadata'])
        self.package['items'][0]['ranks'][0]['effects'] = [dict(description='Use: Old', spell_id=165534)]
        self.pin()
        with self.assertRaisesMessage(CommandError, '构建或法术不一致'):
            self.run_command()

    def test_unapproved_rows_not_current_choices(self):
        Variant.objects.create(item=self.item, season=self.season, batch_key=BATCH, data_branch='ptr', game_build=BUILD,
            variant_key='ptr-mplus:one:hero:1:201', variant_type='drop_equipment', item_level=201, compatible_slots=['head'],
            metadata={**self.anchor.metadata, 'variant_scope':'ptr-keystone'}, source_json=[{'type':'mythic_plus'}])
        keys = [v['key'] for item in self.snap()['items'] for v in item['variants']]
        self.assertNotIn('ptr-mplus:one:hero:1:201', keys)

    def test_preview_apply_filter_share_and_unchanged_defaults(self):
        from types import SimpleNamespace
        from botend.services.ptr_item_reference import reference_rows
        from botend.services.ptr_keystone_import import row_digest
        self.pin()
        immutable = [(v.pk, row_digest(v), v.updated_at) for v in Variant.objects.all()]
        before = self.snap()
        self.assertEqual([i['item_id'] for i in before['items']], [102])
        receipt = self.run_command()
        self.assertEqual((receipt['insert'], Variant.objects.count()), (4, 3))
        self.assertEqual(self.run_command(receipt['before'])['insert'], 4)
        with self.assertRaisesMessage(CommandError, 'stale'):
            self.run_command(receipt['before'])
        replay = self.run_command()
        self.assertEqual(self.run_command(replay['before'])['insert'], 0)
        after = self.snap()
        self.assertNotEqual(after['snapshot']['generation'], before['snapshot']['generation'])
        self.assertEqual(after['catalog']['batch_key'], BATCH)
        ranked, raid = after['items']
        self.assertEqual(raid['variants'][0] | {'_order': 0}, before['items'][0]['variants'][0])
        self.assertEqual(raid['variants'][0]['id'], self.raid.pk)
        self.assertEqual((ranked['item_id'], ranked['quality'], raid['quality']), (101, 4, 3))
        self.assertEqual([(v['track'],v['track_rank'],v['item_level'],v['stats']['stamina']) for v in ranked['variants']],
                         [('myth',2,203,14), ('hero',2,202,12), ('myth',1,202,13), ('hero',1,201,11)])
        self.assertEqual([v['_filter']['sources'] for v in ranked['variants']], [['mythic_plus']] * 4)
        root = '/portal/api/gear-builder/'
        from botend.services.variant_text import catalog_text
        packed = self.snap(text_format='1')
        self.assertIn('variant_text_templates', packed)
        self.assertEqual(catalog_text(packed, expand=True)['items'], after['items'])
        for filters, ids in [({'source':'mythic_plus'}, [101]), ({'exclude_sources':'mythic_plus'}, [102]),
                             ({'source':'dungeon'}, [])]:
            rows = self.client.get(root+'catalog/', {'branch':'ptr', 'slot':'head', **filters}).json()['items']
            self.assertEqual([i['item_id'] for i in rows], ids)
        for key, pk in [(self.anchor.variant_key, self.anchor.pk), (ranked['variants'][1]['key'], ranked['variants'][1]['id'])]:
            args = dict(v=4,c='Warrior',s='Fury',b=BATCH,e=[['head',101,key,[],0,[],0,0]],strict=True)
            response = self.client.post(root+'resolve-share/?branch=ptr', args, content_type='application/json')
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['equipment']['head']['variant']['id'], pk)
            self.assertEqual(self.client.post(root+'resolve-share/', args, content_type='application/json').status_code, 400)
        self.assertEqual(self.client.get(root+'catalog/', {'slot':'head'}).json()['items'], [])
        for pk, frozen, stamp in immutable:
            row = Variant.objects.get(pk=pk)
            self.assertEqual((row_digest(row), row.updated_at), (frozen, stamp))
        release = SimpleNamespace(manifest={'ptr_overlays':{'7':{'artifact_sha256':OVERLAY}}})
        ref = reference_rows(release, 7, {'build':BUILD}, [101])[101]
        self.assertEqual((ref['item_level'], ref['variant_scope']), (38, 'ptr-2-default'))
        WowDataUpdateState.objects.update(published_build='12.1.7.71423')
        self.assertEqual([i['item_id'] for i in self.snap()['items']], [102])
        with self.assertRaisesMessage(CommandError, 'build changed'):
            self.run_command()

    def test_rank_display_fields_survive_storage_and_both_public_projections(self):
        from botend.services.gear_builder import serialize_item
        from botend.services.variant_text import catalog_text
        ranks = self.package['items'][0]['ranks']
        for case, cls, sub in [('wand', 2, 19), ('shield', 4, 6), ('arrow', 4, -4)]:
            with self.subTest(case=case):
                slot, inventory, character, spec = {
                    'wand': ('main_hand', 26, 'Mage', 'Frost'),
                    'shield': ('off_hand', 14, 'Warrior', 'Protection'),
                    'arrow': ('trinket1', 12, 'Mage', 'Frost'),
                }[case]
                self.anchor.metadata['ptr_item'].update(item_class_id=cls, item_subclass_id=sub,
                                                       inventory_type=inventory, slot_key=slot)
                self.anchor.compatible_slots = [slot]
                self.anchor.save(update_fields=['metadata', 'compatible_slots'])
                modifiers = {'137048': [['1', '0.66', ''], ['1', '0.66', '']],
                             '137008': [['', '0.66', ''], ['', '0.66', '']]}
                for r in ranks:
                    r.pop('damage_school', None)
                    r.pop('block', None)
                    r.update(stats={'stamina': 233}, effects=[])
                    if case == 'wand':
                        r.update(damage_school='shadow')
                        r['stats'].update(min_damage=93, max_damage=156, weapon_dps=62.3, weapon_speed=2)
                    elif case == 'shield':
                        r.update(block=3560)
                    else:
                        r.update(effects=[{'spell_id': 1323750, 'description': 'Use: ( 107146 * 1 ) and ( 17858 * 1 ) Fire damage.',
                                           'spell_role_modifiers': modifiers}])
                self.pin()
                self.run_command(self.run_command()['before'])
                query = Variant.objects.filter(variant_key__startswith='ptr-mplus:')
                row = query.order_by('pk').first()
                item = serialize_item(row.item, [row])
                expanded = catalog_text(self.snap(text_format='1', slot=slot, **{'class': character, 'spec': spec}), expand=True)
                public = next(i for i in expanded['items'] if i['item_id'] == 101)['variants'][-1]
                v = item['variants'][0]
                self.assertEqual((v['key'], public['key']), (row.variant_key, row.variant_key))
                self.assertEqual(public['effects'], v['effects'])
                self.assertEqual(public['tooltip'], v['tooltip'])
                self.assertEqual(v.get('equipment_info'), public.get('equipment_info'))
                self.assertFalse({'weapon_speed', 'damage_school', 'block'} & public['stats'].keys())
                self.assertEqual(item['display_description'], v['tooltip'])
                if case == 'wand':
                    self.assertEqual(public['equipment_info'], {'damage_school': 'shadow', 'weapon_speed': 2})
                    for text in ('93–156 暗影伤害', '攻击速度：2.00', '62.3 武器秒伤'):
                        self.assertIn(text, public['tooltip'])
                elif case == 'shield':
                    self.assertEqual(public['equipment_info'], {'block': 3560})
                    self.assertIn('格挡：3,560', public['tooltip'])
                else:
                    self.assertEqual(public['effects'][0]['spell_role_modifiers'], modifiers)
                    self.assertIn('conditional multiplier ×0.66', public['tooltip'])
                    self.assertIn('17858', public['tooltip'])
                base = serialize_item(self.anchor.item, [self.anchor])
                self.assertEqual(base['quality'], 3)
                self.assertNotIn('equipment_info', base['variants'][0])
                query.delete()

    def test_rank_text_sources_survive_catalog_without_shared_fallback(self):
        from botend.services.ptr_keystone_text import rank_effect_row, official_text
        from botend.services.variant_text import catalog_text
        # One real linked effect; a removed official proof exercises the sealed
        # build's reviewed machine wording. A changed sentence has no Chinese.
        item_id = 159625
        self.item.item_id = item_id
        self.item.save(update_fields=['item_id'])
        self.anchor.metadata['tooltip_evidence']['url'] = f'https://nether.wowhead.com/ptr-2/tooltip/item/{item_id}?locale=enus'
        self.anchor.save(update_fields=['metadata'])
        entry = self.package['items'][0]
        entry['item_id'] = item_id
        text = 'Use: Sip from the vial, gaining (3 * 349 ) Strength, which decays over 18 sec. (1 Min, 30 Sec Cooldown)'
        proof: dict = dict(id=268828, en='Sip from the vial, gaining ${$268836u1*$268836s1} Strength, which decays over $D.',
                     zh='喝一口药剂，力量提高${$268836u1*$268836s1}点，此加成会在$D内逐渐降低。')
        for index, r in enumerate(entry['ranks']):
            e: dict = dict(description=text, spell_id=268828, rank_points=[[1,268836,'s1']])
            if index == 0:
                e['ptr_spell_template'] = proof
                self.assertIsNone(official_text(dict(e, rank_points=[[1,268837,'s1']]), proof))
                self.assertIsNone(official_text(e, dict(proof, zh=proof['zh'].replace('*','+'))))
            elif index == 1:
                e['reviewed_base_en'] = text.replace('349 )', '9)')
            elif index >= 2:
                e['description'] = text.replace('Strength','Strength while outdoors')
            localized = rank_effect_row(BUILD, item_id, e)
            r['effects'] = [{**e, **{k:v for k,v in localized.items() if k in ('description_zh','ptr_text_sources')}}]
        self.pin()
        self.run_command(self.run_command()['before'])
        ranked = next(i for i in catalog_text(self.snap(text_format='1'), expand=True)['items'] if i['item_id']==item_id)
        for v in ranked['variants']:
            e, = v['effects']; self.assertFalse(v['effects_missing'])
            self.assertEqual(e['ptr_text_sources']['description'], 'wowhead_ptr_2_enUS')
            if v['track']=='myth':
                self.assertNotIn('description_zh', e); self.assertEqual(v['effects_status'], 'untranslated')
                self.assertIn(text.replace('Strength','Strength while outdoors'),v['tooltip'])
            else:
                origin = 'official' if v['track_rank']==1 else 'machine'
                self.assertEqual(e['ptr_text_sources']['description_zh'], origin)
                self.assertIn('1分钟30秒',v['tooltip']); self.assertIn('349',v['tooltip'])
                self.assertIn('喝一口药剂' if origin=='official' else '饮下瓶中的液体',v['tooltip'])
                self.assertEqual('文字含机器译文' in v['tooltip'], origin=='machine')

    def test_unsupported_or_unbound_role_layout_is_not_a_default_effect(self):
        from botend.services.ptr_keystone_import import validate_role_modifiers
        effect = {'description': 'Use: ( 107146 * 1 ) and ( 17858 * 1 ) Fire damage.', 'spell_id': 1323750}
        for extra in ({}, {'spells': []}, {'spell_role_modifiers': {}},
                      {'spell_role_modifiers': {'137048': [['1', '0.66', '']]}},
                      {'spell_role_modifiers': {'137048': [['', '0.66', '']] * 2}},
                      {'spell_role_modifiers': {'137048': [['1', '0.66', '?']] * 2}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate_role_modifiers({**effect, **extra})

    def test_wrong_curve_identity_digest_and_owner_are_refused(self):
        original = deepcopy(self.package)
        for change in [lambda r:r.pop(), lambda r:r.append(r[0]), lambda r:r[0].update(track='champion'),
                       lambda r:r[0].update(rank=True), lambda r:r[0].update(quality=3),
                       lambda r:r[0].pop('quality'), lambda r:r[0].update(quality=4.0),
                       lambda r:r[0].update(block=123), lambda r:r[0].update(damage_school='shadow'),
                       lambda r:r[0]['stats'].update(weapon_speed=2), lambda r:r[1].update(item_level=38),
                       lambda r:r[1].update(bonus_ids=r[0]['bonus_ids']), lambda r:r[0].update(evidence_sha256='')]:
            self.package = deepcopy(original)
            change(self.package['items'][0]['ranks']); self.pin()
            with self.assertRaises(CommandError):
                self.run_command()
        self.package = deepcopy(original); self.package['items'][0]['owners'] = [[7,9]]; self.pin()
        with self.assertRaisesMessage(CommandError, 'owner'):
            self.run_command()
        self.path.write_bytes(self.path.read_bytes() + b' ')
        with self.assertRaisesMessage(CommandError, 'SHA256'):
            self.run_command()
        self.assertEqual(Variant.objects.count(), 3)

    def test_incomplete_bulk_write_rolls_back_before_activation(self):
        self.pin()
        token = self.run_command()['before']
        insert = Variant.objects.bulk_create
        with patch.object(Variant.objects, 'bulk_create', side_effect=lambda rows, **kw: insert(rows[:-1], **kw)):
            with self.assertRaisesMessage(CommandError, 'readback'):
                self.run_command(token)
        self.assertEqual(Variant.objects.count(), 3)
        self.assertEqual(self.run_command()['before'], token)

    def test_drift_and_partial_or_conflicting_existing_rows_fail_closed(self):
        self.pin(); old = self.run_command()
        Variant.objects.filter(pk=self.anchor.pk).update(stats_json={'stamina': 2})
        with self.assertRaisesMessage(CommandError, 'stale'):
            self.run_command(old['before'])
        self.assertEqual(Variant.objects.count(), 3)
        self.run_command(self.run_command()['before'])
        new = Variant.objects.filter(variant_key__startswith='ptr-mplus:').first()
        Variant.objects.filter(pk=new.pk).update(stats_json={'stamina': 999})
        with self.assertRaisesMessage(CommandError, 'conflicting'):
            self.run_command()
        Variant.objects.filter(pk=new.pk).update(source_json=[{'type':'dungeon'}])
        self.assertEqual([i['item_id'] for i in self.snap()['items']], [102])
        new.delete()
        with self.assertRaisesMessage(CommandError, 'partial'):
            self.run_command()
        self.assertEqual([i['item_id'] for i in self.snap()['items']], [102])
