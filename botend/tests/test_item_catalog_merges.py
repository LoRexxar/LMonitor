"""Central catalog merge contracts preserve raw item facts and apply idempotent metadata updates."""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import WowItemSnapshot
from botend.services import wow_item_catalog_import as catalog
from botend.services.wow_item_catalog_import import merge_item_catalog_metadata


class ItemDisplayFactsMergeTests(TestCase):
    def test_verified_display_gaps_merge_without_replacing_item_facts(self):
        item = WowItemSnapshot.objects.create(
            item_id=37630, name='Moorabi Cloak', source='wago',
            quality=4, inventory_type=16, metadata={'preserved': {'build': 'original'}},
        )
        self.assertTrue(catalog.merge_item_display_facts(
            item, name_zh='莫拉比斗篷', icon='inv_misc_cape_19',
            provenance={'source': 'wowhead-tooltip', 'locale': 'zhCN', 'url': 'https://nether.wowhead.com/tooltip/item/37630?locale=zhcn'},
        ))
        item.refresh_from_db()
        self.assertEqual(item.name_zh, '莫拉比斗篷')
        self.assertEqual(item.icon, 'inv_misc_cape_19')
        self.assertEqual((item.name, item.source, item.quality, item.inventory_type),
                         ('Moorabi Cloak', 'wago', 4, 16))
        self.assertEqual(item.metadata['preserved'], {'build': 'original'})
        self.assertEqual(item.metadata['display_facts']['name_zh']['source'], 'wowhead-tooltip')
        before = item.updated_at
        self.assertFalse(catalog.merge_item_display_facts(
            item, name_zh='不同名称', icon='inv_misc_cape_20',
            provenance={'source': 'another-source'},
        ))
        item.refresh_from_db()
        self.assertEqual(item.updated_at, before)
        self.assertEqual((item.name_zh, item.icon), ('莫拉比斗篷', 'inv_misc_cape_19'))
        for kwargs in ({'icon': 'inv_misc_questionmark'}, {'icon': '../bad'}, {'name_zh': 'English'}, {'icon': 'valid_icon', 'provenance': {}}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                catalog.merge_item_display_facts(item, **{'provenance': {'source': 'source'}, **kwargs})
        item.refresh_from_db()
        self.assertEqual(item.updated_at, before)

    def test_historical_official_chinese_is_imported_as_localized_name(self):
        loot = {'item_id': 37630, 'name': '莫拉比斗篷', 'source': 'wago-localization-12.0.5.67823',
                'class_id': 4, 'subclass_id': 1, 'slot': 16, 'quality': 4}
        catalog.upsert_journal_base_item_facts([{'encounters': [{'loot': [loot]}]}], build='12.1.0.69587')
        item = WowItemSnapshot.objects.get(item_id=37630)
        self.assertEqual(item.name_zh, '莫拉比斗篷')
        catalog.upsert_journal_base_item_facts([{'encounters': [{'loot': [{**loot, 'item_id': 37631, 'name': 'English only'}]}]}], build='12.1.0.69587')
        self.assertEqual(WowItemSnapshot.objects.get(item_id=37631).name_zh, '')

    def test_ptr_journal_backfill_only_imports_field_verified_localization(self):
        retail, ptr = '12.1.7.71263', '12.2.0.71269'
        release = JournalRelease.objects.create(
            build=f'{retail}+ptr-{ptr}', status='completed',
            manifest={'retail_build': retail, 'ptr_overlays': {'1327': {'source_build': ptr}}},
        )
        JournalState.objects.create(active_release=release)
        instance = JournalInstance.objects.create(release=release, journal_id=1327, name='世界之核', kind='raid')
        facts = {'source': 'wago', 'icon': 8593518, 'slot': 8, 'class_id': 4, 'subclass_id': 1, 'quality': 4}
        drops = [
            {**facts, 'item_id': 284350, 'name': '辉光软鞋', 'description': '机器翻译的说明',
             'ptr_original_text': {'name_zh': 'Radiant Slippers', 'description_zh': 'A finely woven pair.'},
             'ptr_text_sources': {'name_zh': 'official', 'description_zh': 'machine'}},
            {**facts, 'item_id': 284351, 'name': '机器翻译的名称', 'description': '由工匠缝制。',
             'ptr_original_name': 'Threaded Boots',
             'ptr_original_text': {'description_zh': 'Stitched by artisans.'},
             'ptr_text_sources': {'name_zh': 'machine', 'description_zh': 'official'}},
            {**facts, 'item_id': 284352, 'name': '术语拼合的名称', 'description': '来历不明的说明',
             'ptr_original_text': {'name_zh': 'Embroidered Boots', 'description_zh': 'A lost pattern.'},
             'ptr_text_sources': {'name_zh': 'official_terms'}},
        ]
        encounter = JournalEncounter.objects.create(
            instance=instance, journal_id=2902, name='艾泽巨兽', payload={'loot': drops},
        )
        WowItemSnapshot.objects.create(item_id=284350, name_zh='辉光软鞋')
        WowItemSnapshot.objects.create(item_id=284352, name_zh='已核实的中央名称')

        call_command('backfill_journal_item_catalog', stdout=StringIO())
        rows = WowItemSnapshot.objects.filter(item_id__in=[row['item_id'] for row in drops]).order_by('item_id')
        self.assertEqual(list(rows.values_list('name', 'name_zh', 'description', 'description_zh')), [
            ('', '辉光软鞋', 'A finely woven pair.', ''),
            ('Threaded Boots', '', '', '由工匠缝制。'),
            ('Embroidered Boots', '已核实的中央名称', 'A lost pattern.', ''),
        ])
        for item in rows:
            self.assertEqual((item.inventory_type, item.slot_key, item.item_class_id), (8, 'feet', 4))
            self.assertEqual(item.metadata['journal_item']['icon'], 8593518)
            self.assertEqual(item.metadata['journal_builds'], [ptr])
        encounter.refresh_from_db()
        self.assertEqual(encounter.payload['loot'], drops)

        written = list(rows.values())
        call_command('backfill_journal_item_catalog', stdout=StringIO())
        self.assertEqual(list(rows.values()), written)


class ItemCatalogMetadataMergeTests(TestCase):
    def test_metadata_repair_preserves_raw_empty_fields_and_is_idempotent(self):
        item = WowItemSnapshot.objects.create(
            item_id=237901, catalog_type='', source='', name='原始名称',
            description='原始说明', metadata={'existing': {'fact': 1}},
        )
        before = WowItemSnapshot.objects.values().get(pk=item.pk)
        facts = {'crafting_reagent_slot_ids': [389], 'crafting_facts_source': {'build': '12.1.0.69933'}}
        self.assertTrue(merge_item_catalog_metadata(item, facts))
        after = WowItemSnapshot.objects.values().get(pk=item.pk)
        self.assertEqual(after['metadata'], {**before['metadata'], **facts})
        for field in before.keys() - {'metadata', 'updated_at'}:
            self.assertEqual(after[field], before[field], field)
        with self.assertNumQueries(0):
            self.assertFalse(merge_item_catalog_metadata(item, facts))
        self.assertEqual(WowItemSnapshot.objects.values().get(pk=item.pk), after)
