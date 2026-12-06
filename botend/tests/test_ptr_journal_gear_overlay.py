import json
import re
from collections import Counter
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase

from botend.journal_models import JournalEncounter, JournalInstance, JournalRelease, JournalState
from botend.models import SeasonMeta, WowDataUpdateState, WowItemSnapshot, WowItemVariantSnapshot, WowTalentVersion
from botend.services.ptr_journal_gear_overlay import (
    _load_artifact,
    import_ptr_journal_gear_overlay,
)


class PtrJournalGearOverlayTests(TestCase):
    def test_ptr12_localization_reuses_names_and_cache_without_changing_batch(self):
        from botend.services.article_translation_service import build_translation_service
        from botend.services.ptr_12_2_preview import PTR_TIER, sync_ptr_12_2_preview
        from botend.services.ptr_preview_localization import apply_localization, prepare_localization
        from botend.services.ptr_preview_translation import SINGLE_RETRY_PROMPT

        build = '12.2.0.71269'
        WowDataUpdateState.objects.create(branch='ptr', published_build=build)
        WowTalentVersion.objects.create(key='ptr12-localization-test', branch='ptr', is_active=True, current_build=build)
        baseline = JournalState.objects.get(pk='wow-zhCN').active_release
        catalog = {'art_ids': [], 'tiers': [PTR_TIER], 'difficulties': [{'id': 14, 'name': '普通', 'context': 3}]}
        baseline.manifest['catalog'] = catalog
        baseline.save(update_fields=['manifest'])
        item = WowItemSnapshot.objects.get(gear_variants__season=self.season)
        drop = {'id': 1, 'item_id': item.item_id, 'name': 'Owner Bucket', 'quality': 4, 'slot': 5,
                'class_id': 4, 'subclass_id': 1, 'icon': 0, 'description': '', 'faction': 'both',
                'condition_id': 0, 'display_season_id': 0, 'difficulty_ids': [14]}
        text = 'Noctinaxx casts |Hspell:1234|h[Shadow Glyph]|h for $s1 damage at 40%.'
        section = {'id': 5000, 'title': 'Shadow Glyph', 'source_text': text, 'spell_id': 1234, 'type': 2, 'roles': [],
                   'parent': 0, 'descriptions': {'14': text}, 'dynamic': {'14': ['$s1']}, 'difficulty_ids': [14]}
        creatures = [{'name': '小怪', 'image': 0}, {'name': '艾泽巨兽', 'image': 1}]
        bosses = [{'id': 4000, 'name': 'Azhemoth', 'order': 1, 'difficulty_ids': [14],
                   'sections': [], 'loot': [], 'description': '', 'creatures': creatures},
                  {'id': 4001, 'name': 'Noctinaxx', 'order': 2, 'difficulty_ids': [14],
                   'sections': [section], 'loot': [drop], 'description': 'Noctinaxx appears.',
                   'creatures': [{'name': 'Noctinaxx', 'image': 2}]}]
        raw_rows = [{'id': 1327, 'map_id': 3051, 'name': 'Worldcore', 'description': '', 'kind': 'raid', 'expansion': 11,
                     'tier_ids': [-122], 'difficulty_ids': [14], 'boss_counts': {'14': 2}, 'encounters': bosses}]
        native = deepcopy(raw_rows)
        native[0]['name'] = '世界之核'
        english = deepcopy(raw_rows)
        english[0]['encounters'][0]['creatures'] = [{'name': 'Add', 'image': 0}, {'name': 'Azhemoth', 'image': 1}]
        effect = 'Use: Heal for 56587 and redirect 40% for 20 sec. (20 Sec Cooldown)'
        variations = {item.item_id: {'variant_key': 'ptr2-tooltip:380', 'variant_type': 'drop_equipment',
                                     'item_level': 380, 'stats_json': {'intellect': 111}, 'compatible_slots': ['chest'],
                                     'metadata': {'variant_scope': 'ptr-2-default', 'tooltip_evidence': {
                                         'sha256': 'a' * 64, 'url': f'https://nether.wowhead.com/ptr-2/tooltip/item/{item.item_id}?locale=enus'},
                                         'ptr_item': {'source': 'wowhead_ptr_2', 'quality': 4,
                                                      'name': 'Owner Bucket', 'name_zh': '', 'description': '',
                                                              'description_zh': '', 'icon': ''}},
                                     'source_json': [{'instance_id': 1327, 'encounter_id': 4001, 'type': 'raid'}],
                                     'effects_json': [{'description': effect}]}}
        inputs = (native, english, {item.item_id: {'Display_lang': ''}},
                  {item.item_id: {'Display_lang': 'Owner Bucket'}}, {(str(item.item_id), effect): (321,)},
                  {321: {'Description_lang': '恢复$s1点并转移$s2%伤害，持续$d。'}},
                  {321: {'Description_lang': 'Heal for $s1 and redirect $s2% for $d.'}}, [('Azhemoth', '艾泽巨兽')])
        engine = Mock()
        name_map = {'Noctinaxx': '夜鳞龙', 'Shadow Glyph': '影之符文', 'Owner Bucket': '主人的桶'}
        prompts = []
        single_retries = []
        block_name = True

        def answer(prompt, **kwargs):
            batch = json.loads(prompt.split('输入JSON：\n')[1])
            prompts.extend(batch)
            retry = prompt.startswith(SINGLE_RETRY_PROMPT)
            if retry:
                self.assertEqual(len(batch), 1)
                single_retries.extend(batch)
            translations = []
            for value in batch:
                if value == 'Noctinaxx' and (block_name or not retry):
                    translations.append(value)
                elif value in name_map:
                    translations.append(name_map[value])
                else:
                    tokens = re.findall(r'⟦WOWTERM_\d+⟧', value)
                    if ' casts ' in value and not retry:
                        tokens.reverse()
                    translations.append('出现并施放' + ' '.join(tokens))
            return json.dumps(translations, ensure_ascii=False)

        engine.send_message.side_effect = answer
        service = build_translation_service(engine=engine)
        report = {'encounters_without_sections': [], 'encounters_without_loot': []}
        with TemporaryDirectory() as directory, patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.ptr_12_2_preview._source_build'), \
                patch('botend.services.ptr_12_2_preview.TARGETS', {1327: (3051, 'raid')}), \
                patch('botend.services.ptr_12_2_preview.active_ptr_build', return_value=build), \
                patch('botend.services.ptr_12_2_preview.collect_journal', return_value=(raw_rows, catalog, report, {}, {})), \
                patch('botend.services.ptr_12_2_preview.collect_gear', return_value=(variations, {}, set())), \
                patch('botend.services.ptr_preview_localization._language_inputs', return_value=inputs):
            raw = sync_ptr_12_2_preview(build, directory)
            original = sync_ptr_12_2_preview(build, directory, apply=True, candidate=raw['candidate'], confirm_sha256=raw['sha256'])
            variant = WowItemVariantSnapshot.objects.get(batch_key=original['batch'])
            waiting = prepare_localization(raw['candidate'], directory)
            self.assertFalse(waiting['publishable'])
            with self.assertRaisesRegex(ValueError, '未完成译文'):
                apply_localization(waiting['plan'], waiting['sha256'])

            incomplete = prepare_localization(raw['candidate'], directory, service)
            self.assertFalse(incomplete['publishable'])
            self.assertIn('Noctinaxx', json.loads(Path(incomplete['plan']).read_bytes())['unresolved'])
            self.assertEqual(single_retries, ['Noctinaxx', 'Noctinaxx'])
            self.assertEqual(engine.send_message.call_count, 3)
            with self.assertRaisesRegex(ValueError, '未完成译文'):
                apply_localization(incomplete['plan'], incomplete['sha256'])
            self.assertEqual(JournalState.objects.get(pk='wow-zhCN').active_release_id, original['release'])

            block_name = False
            stage = prepare_localization(raw['candidate'], directory, service)
            self.assertTrue(stage['publishable'], stage)
            self.assertEqual(single_retries[:3], ['Noctinaxx'] * 3)
            self.assertEqual(len(single_retries), 4)
            self.assertIn(' casts ', single_retries[3])
            self.assertNotIn('Noctinaxx', single_retries[3])
            self.assertEqual(prompts.count('Shadow Glyph'), 1)
            self.assertEqual(prompts.count('Owner Bucket'), 1)
            self.assertEqual(sum(' appears.' in text for text in prompts), 1)
            self.assertEqual(engine.send_message.call_count, 7)
            localized = apply_localization(stage['plan'], stage['sha256'])
            variant.refresh_from_db()
            self.assertEqual((variant.batch_key, variant.stats_json, variant.effects_json, variant.metadata['ptr_item']['name']),
                             (original['batch'], {'intellect': 111}, [{'description': effect}], 'Owner Bucket'))
            self.assertEqual(variant.metadata['ptr_localization']['effects'][0]['ptr_text_sources']['description_zh'], 'official')
            prepared_again = prepare_localization(raw['candidate'], directory, service)
            self.assertEqual(prepared_again['sha256'], stage['sha256'])
            self.assertTrue(apply_localization(stage['plan'], stage['sha256'])['unchanged'])
            update = sync_ptr_12_2_preview(build, directory, translator=service)
            self.assertEqual(update['localization']['unresolved'], 0)
            self.assertTrue(sync_ptr_12_2_preview(build, directory, apply=True, candidate=update['candidate'],
                                                 confirm_sha256=update['sha256'])['unchanged'])
            self.assertEqual(engine.send_message.call_count, 7)

            state = JournalState.objects.select_related('active_release').get(pk='wow-zhCN')
            self.assertEqual(state.active_release_id, localized['release'])
            self.assertTrue(state.active_release.instances.filter(journal_id=10, name='正式服测试团本').exists())
            call_command('refresh_journal_snapshot')
            call_command('refresh_journal_loot_snapshots', instance=1327)
            portal = '/portal/api/adventure-journal/'
            self.assertEqual(self.client.get(portal + '?q=Noctinaxx&tier=-122').json()['instances'][0]['name'], '世界之核')
            skill = self.client.get(portal + '1327/tooltip/spell/1234/?boss=4001').json()
            self.assertEqual(skill['name'], '影之符文')
            for value in ('夜鳞龙', '影之符文', '|Hspell:1234|h[', ']|h', '$s1', '40%'):
                self.assertIn(value, skill['lines'][0])
            self.assertIn('机器译文', skill['note'])
            loot = self.client.get(portal + '1327/?tab=loot&loot_q=Owner+Bucket').json()['loot'][0]
            self.assertEqual(loot['name'], '主人的桶')
            gear = self.client.get('/portal/api/gear-builder/catalog/?branch=ptr&class=Mage&spec=Frost&slot=chest&q=主人的桶')
            row = gear.json()['items'][0]
            self.assertEqual((row['name'], row['name_en']), ('主人的桶', 'Owner Bucket'))
            self.assertEqual(row['variants'][0]['sources'][0]['encounter_zh'], '夜鳞龙')
            for value in ('56587', '40%', '20秒'):
                self.assertIn(value, row['variants'][0]['tooltip'])
            self.assertEqual(engine.send_message.call_count, 7)

            native[0]['encounters'][1]['name'] = '官方夜鳞'
            inputs[-1].append(('Noctinaxx', '官方夜鳞'))
            late = prepare_localization(raw['candidate'], directory, service, refresh=True)
            self.assertTrue(late['publishable'], late)
            apply_localization(late['plan'], late['sha256'])
            variant.refresh_from_db()
            self.assertEqual(variant.metadata['ptr_localization']['sources'][0]['encounter_zh'], '官方夜鳞')
            boss = JournalState.objects.get(pk='wow-zhCN').active_release.instances.get(journal_id=1327).encounters.get(journal_id=4001)
            self.assertEqual((boss.name, boss.payload['ptr_text_sources']['name']), ('官方夜鳞', 'official'))
            self.assertIn('官方夜鳞', boss.payload['sections'][0]['descriptions']['14'])
            self.assertEqual(boss.payload['ptr_original_text']['description'], 'Noctinaxx appears.')
            self.assertEqual(boss.payload['sections'][0]['ptr_original_text']['descriptions']['14'], text)

    def test_active_preview_translation_preserves_mixed_text_and_item_names(self):
        from botend.services.article_translation_service import build_translation_service
        from botend.services.ptr_preview_translation import PreviewTranslator, build_glossary, faithful, needs_translation

        samples = [
            ('• Neesa periodically shocks players with [Malfunctioning Jumper Cables 9000-XL].',
             '• 妮莎会定期用[故障跨接线9000-XL]电击玩家。'),
            ('Volatile masses inflict （动态数值） Shadow damage to players struck and additionaly reduce their movement speed by 70% for 5秒.',
             '不稳定团块对命中的玩家造成（动态数值）暗影伤害，并使其移动速度降低70%，持续5秒。'),
            ("The victim's life force becomes trapped in time, absorbing （随战斗条件变化）[1][1]% of the caster's maximum health.",
             '受害者的生命力被困在时间中，吸收施法者最大生命值的（随战斗条件变化）[1][1]%。'),
            ('欧泽鲁克在正面形成一道Elementium Bulwark，持续15秒。每3秒触发Quaking Earth和Falling Boulder。',
             '欧泽鲁克在正面形成一道源质壁垒，持续15秒。每3秒触发震地和坠落巨石。'),
            ("长者莉娅克萨受到Taint of G'huun的影响，触发Tainted Explosion。",
             '长者莉娅克萨受到戈霍恩的污染的影响，触发污染爆炸。'),
            ('Vase of the Keepers', '守护者花瓶'), ('Bloodwax Candle Cluster', '血蜡烛簇'),
            ('Decaying Sporebush', '腐朽孢子丛'), ('Twilight Ritual Lamp', '暮光仪式灯'),
        ]
        glossary = build_glossary([
            ('Elementium Bulwark', '源质壁垒'), ('Quaking Earth', '震地'), ('Falling Boulder', '坠落巨石'),
            ("Taint of G'huun", '戈霍恩的污染'), ('Tainted Explosion', '污染爆炸'),
        ])
        translator = PreviewTranslator(glossary)
        replies = {}
        for source, chinese in samples:
            translator.queue(source)
            if source in translator.pending:
                entry = translator.pending[source]
                for token, literal in {**entry.restore_tokens, **entry.packed.replacements}.items():
                    chinese = chinese.replace(literal, token, 1)
                replies[entry.packed.text] = chinese
        engine = Mock()
        engine.send_message.side_effect = lambda prompt, **_: json.dumps([
            replies[text] for text in json.loads(prompt.split('输入JSON：\n')[1])
        ], ensure_ascii=False)
        translator.generate(build_translation_service(engine=engine), lambda _: None)
        self.assertEqual({en: row[0] for en, row in translator.results.items()}, dict(samples))
        self.assertTrue(needs_translation('XL'))
        self.assertFalse(needs_translation('故障跨接线9000-XL'))
        self.assertFalse(faithful(samples[0][0], samples[0][1].replace('9000', '9001')))
        self.assertFalse(faithful(samples[0][0], samples[0][1].replace('-XL', '')))
        for changed in ('11%', '[1][1]', '[1] [1]%'):
            self.assertFalse(faithful(samples[2][0], samples[2][1].replace('[1][1]%', changed)))

    def test_preview_official_chinese_allows_only_uppercase_roman_numerals_i_to_x(self):
        from botend.services.ptr_preview_translation import needs_translation, official_text

        for numeral in ('I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X'):
            name = f'泰坦训练矩阵 {numeral}'
            with self.subTest(name=name):
                self.assertTrue(official_text(name))
                self.assertFalse(needs_translation(name))
        for text in (
            'II', 'IV', 'Titan Training Matrix IV', '泰坦训练矩阵 i', '泰坦训练矩阵 iv',
            '泰坦训练矩阵 v', '泰坦训练矩阵 x', '泰坦训练矩阵 XI', '泰坦训练矩阵 II Matrix',
            '欧泽鲁克在正面形成一道Elementium Bulwark',
            '布罗马奇猛击地面，对所有玩家造成（动态数值）点自然伤害，并引发（随战斗条件变化） In。',
        ):
            with self.subTest(text=text):
                self.assertTrue(needs_translation(text))
                self.assertFalse(official_text(text))

    def test_preview_translation_retries_at_most_80_items_in_each_of_two_rounds(self):
        from botend.services.ptr_preview_translation import PreviewTranslator, SINGLE_RETRY_PROMPT, build_glossary

        translator = PreviewTranslator(build_glossary(()))
        for number in range(81):
            translator.queue(f'Untranslated text {number}')
        service = Mock()
        service._translate_protected_batch.side_effect = lambda batch, **_: [None] * len(batch)
        messages = []
        translator.generate(service, messages.append)
        calls = [call for call in service._translate_protected_batch.call_args_list
                 if call.kwargs.get('prompt_prefix') == SINGLE_RETRY_PROMPT]
        self.assertEqual(len(calls), 160)
        self.assertEqual(sorted(Counter(id(call.args[0][0]) for call in calls).values()), [2] * 80)
        self.assertEqual(len({entry.source for entry in translator.pending.values()}), 81)
        self.assertFalse(translator.results)
        self.assertIn('第 2 轮', messages[-1])

    def test_localize_command_from_active_keeps_other_overlays_and_drop_facts(self):
        from botend.services.download_checkpoint import encoded
        from botend.services.journal_ptr_season import TARGETS, preview_id, published_row
        from botend.services.ptr_journal_difficulty import BATCH, BUILD, OVERLAY, PTR_SEASON
        from botend.services.ptr_preview_localization import _digest

        state = JournalState.objects.get(pk='wow-zhCN')
        previous = state.active_release
        overlays = {str(preview_id(iid)): dict(source_build=BUILD, artifact_sha256=OVERLAY, source_journal_id=iid)
                    for iid in TARGETS}
        overlays['1324'] = {'source_build': '12.1.5.63000', 'artifact_sha256': 'a' * 64, 'legacy': True}
        release = JournalRelease.objects.create(pk=12, build=f'{previous.build}+ptr-{BUILD}', status='completed',
                                                manifest={**previous.manifest, 'ptr_overlays': overlays})
        untouched = {'id': 1324, 'name': '基希克斯破封', 'kind': 'raid', 'expansion': 12, 'background': 901}
        for payload in (previous.instances.get(journal_id=10).payload, untouched):
            JournalInstance.objects.create(release=release, journal_id=payload['id'], name=payload['name'],
                                           kind=payload['kind'], expansion=payload['expansion'], payload=payload)
        state.active_release = release
        state.save(update_fields=['active_release'])
        drop = {'id': 301, 'item_id': 281643, 'name': '宝桶', 'url': 'https://www.wowhead.com/ptr-2/item=281643',
                'image': 801, 'difficulty_ids': [14, 16], 'ptr_default': {'item_level': 380}, 'ptr_cosmetic': False}
        bottle = {**drop, 'id': 302, 'item_id': 293001, 'name': 'Vase of the Keepers', 'ptr_cosmetic': True}
        matrices = dict(zip((198056, 198058, 198059), ('II', 'III', 'IV'), strict=True))
        matrix_drops = [{'id': ident, 'item_id': ident, 'name': f'泰坦训练矩阵 {numeral}',
                         'difficulty_ids': [14, 16]} for ident, numeral in matrices.items()]
        body = 'A silent witness waits.'
        rows = []
        for iid, (_, kind) in TARGETS.items():
            name = 'The Stonecore' if iid == 67 else '已中文副本'
            boss = {'id': iid + 10000, 'name': '首领', 'order': 1, 'creatures': [], 'sections': [],
                    'difficulty_ids': [14, 16], 'loot': [drop, bottle] if iid == 67 else []}
            if iid == 1197:
                boss.update(loot=matrix_drops, description=body)
            row = {'id': iid, 'name': name, 'kind': kind, 'expansion': 12, 'background': 902,
                   'difficulty_ids': [14, 16], 'encounters': [boss]}
            rows.append(row)
            payload = published_row(row)
            instance = JournalInstance.objects.create(
                release=release, journal_id=payload['id'], name=name, kind=kind, expansion=12,
                payload={key: value for key, value in payload.items() if key != 'encounters'},
            )
            JournalEncounter.objects.create(instance=instance, journal_id=boss['id'], name=boss['name'], order=1, payload=boss)
        season = SeasonMeta.objects.create(season_key=PTR_SEASON, game_build=BUILD, is_active=False,
                                           gear_batch_key=BATCH, gear_sync_report={'preview_digest': OVERLAY},
                                           mplus_zone_id=1, raid_zone_id=2)
        item = WowItemSnapshot.objects.create(item_id=281643)
        effect = 'Equip: Your attacks have a high chance to uncover a shiny to stash in the bucket. Up to 20 shinies can fit at a time.'
        variant = WowItemVariantSnapshot.objects.create(
            item=item, season=season, batch_key=BATCH, game_build=BUILD, data_branch='ptr', variant_key='ptr2-tooltip:380',
            metadata={'ptr_item': {'name': 'Bucket'}, 'tooltip_evidence': {'sha256': 'b' * 64}},
            effects_json=[{'description': effect}], source_json=[{'instance_id': 67, 'encounter_id': 10067}],
            stats_json={'intellect': 777}, item_level=380,
        )
        excluded = WowItemVariantSnapshot.objects.create(item=item, season=season, batch_key=BATCH, game_build=BUILD,
            data_branch='ptr', variant_key='ptr-mplus:380', metadata={'reviewed': True})
        difficulty = WowItemVariantSnapshot.objects.create(item=item, season=season, batch_key=BATCH, game_build='',
            data_branch='ptr', variant_key='ptr2-drop:12:1220067:16:301', item_level=385)
        cn_items = {281643: {'Display_lang': '宝桶'}}
        cn_items.update({ident: {'Display_lang': f'泰坦训练矩阵 {numeral}'} for ident, numeral in matrices.items()})
        us_items = {281643: {'Display_lang': 'Bucket'}, 293001: {'Display_lang': 'Vase of the Keepers'}}
        us_items.update({ident: {'Display_lang': f'Titan Training Matrix {numeral}'} for ident, numeral in matrices.items()})
        inputs = (deepcopy(rows), rows, cn_items, us_items, {}, {}, {}, [])

        engine = Mock()
        translated = {'The Stonecore': '巨石之核', 'Vase of the Keepers': '守护者花瓶', body: '沉默的见证者在等待。'}
        engine.send_message.side_effect = lambda prompt, **_: json.dumps([
            translated[text] for text in json.loads(prompt.split('输入JSON：\n')[1])
        ], ensure_ascii=False)
        from botend.services.article_translation_service import build_translation_service

        def command(*args):
            output = StringIO()
            call_command('localize_ptr_12_2_preview', *args, cache_dir=directory, stdout=output, stderr=StringIO())
            return json.loads(output.getvalue())

        with (
            TemporaryDirectory() as directory,
            patch('botend.services.download_checkpoint.fsync_directory'),
            patch('botend.services.ptr_preview_localization._language_inputs', return_value=inputs) as fetch,
            patch('botend.management.commands.localize_ptr_12_2_preview.build_translation_service',
                  return_value=build_translation_service(engine=engine)),
        ):
            with self.assertRaises(CommandError):
                command()
            with self.assertRaises(CommandError):
                command('--from-active', '--candidate', 'different.json')
            preflight = command('--from-active')
            self.assertFalse(preflight['publishable'])
            self.assertEqual(preflight['unresolved'], 3)
            self.assertEqual(preflight['unresolved_samples'], ['The Stonecore', 'Vase of the Keepers', body])
            engine.send_message.assert_not_called()
            self.assertEqual(fetch.call_args.args[0]['variants'].keys(), {'281643'})
            self.assertEqual(set(row['id'] for row in fetch.call_args.args[0]['rows']), set(TARGETS))
            self.assertEqual(JournalState.objects.get().active_release_id, 12)
            prepared = command('--from-active', '--prepare')
            self.assertTrue(prepared['publishable'], prepared)
            batches = [json.loads(call.args[0].split('输入JSON：\n')[1]) for call in engine.send_message.call_args_list]
            self.assertEqual([set(batch) for batch in batches], [{'The Stonecore', 'Vase of the Keepers'}, {body}])
            plan = json.loads(Path(prepared['plan']).read_bytes())
            altered = deepcopy(plan)
            next(row for row in altered['rows'] if row['id'] == 67)['encounters'][0]['loot'][0]['difficulty_ids'] = [14]
            forged = Path(directory) / 'altered-plan.json'
            forged.write_bytes(encoded(altered))
            with self.assertRaisesMessage(CommandError, '非文本数据'):
                command('--apply', '--plan', str(forged), '--confirm-sha256', _digest(altered))
            self.assertEqual(JournalState.objects.get().active_release_id, 12)
            apply = ['--apply', '--plan', prepared['plan'], '--confirm-sha256', prepared['sha256']]
            first = command(*apply)
            self.assertTrue(command(*apply)['unchanged'])
            repeated = command('--from-active', '--prepare')
            self.assertTrue(command('--apply', '--plan', repeated['plan'], '--confirm-sha256', repeated['sha256'])['unchanged'])
            active = JournalRelease.objects.get(pk=first['release'])
            self.assertEqual(active.manifest['ptr_overlays']['1324'], overlays['1324'])
            self.assertEqual(active.instances.get(journal_id=1324).payload, untouched)
            self.assertEqual(active.instances.get(journal_id=10).payload, previous.instances.get(journal_id=10).payload)
            instance = active.instances.get(journal_id=preview_id(67))
            self.assertEqual((instance.payload['source_journal_id'], instance.payload['background']), (67, 902))
            drops = instance.encounters.get().payload['loot']
            self.assertEqual({k: drops[0][k] for k in drop}, drop)
            self.assertEqual(drops[1]['name'], '守护者花瓶')
            self.assertTrue(drops[1]['ptr_cosmetic'])
            uldaman = active.instances.get(journal_id=preview_id(1197)).encounters.get().payload
            self.assertEqual(uldaman['description'], translated[body])
            self.assertEqual(uldaman['ptr_text_sources']['description'], 'machine')
            self.assertEqual([(row['item_id'], row['name'], row['ptr_text_sources']['name_zh']) for row in uldaman['loot']],
                             [(ident, f'泰坦训练矩阵 {numeral}', 'official') for ident, numeral in matrices.items()])
            variant.refresh_from_db()
            self.assertEqual(variant.stats_json, {'intellect': 777})
            self.assertIn('20件', variant.metadata['ptr_localization']['effects'][0]['description_zh'])
            excluded.refresh_from_db()
            difficulty.refresh_from_db()
            self.assertEqual(excluded.metadata, {'reviewed': True})
            self.assertEqual(difficulty.metadata, {})
            next(row for row in inputs[0] if row['id'] == 67)['name'] = '巨石之核官方'
            updated = command('--from-active', '--prepare')
            self.assertTrue(updated['publishable'])
            applied = command('--apply', '--plan', updated['plan'], '--confirm-sha256', updated['sha256'])
            self.assertNotEqual(first['release'], applied['release'])
            final = JournalRelease.objects.get(pk=applied['release'])
            self.assertEqual(final.instances.get(journal_id=preview_id(67)).name, '巨石之核官方')
            for iid in TARGETS:
                marker = final.manifest['ptr_overlays'][str(preview_id(iid))]
                self.assertEqual(marker['base_release_id'], 12)
                self.assertTrue(marker['localization_sha256'])
            with self.assertRaisesMessage(CommandError, '活跃手册发布已变化'):
                command(*apply)
            final.manifest['ptr_overlays'][str(preview_id(67))]['source_journal_id'] = 68
            final.save(update_fields=['manifest'])
            fetched = fetch.call_count
            with self.assertRaisesMessage(CommandError, '覆盖项不一致'):
                command('--from-active')
            self.assertEqual(fetch.call_count, fetched)

    def test_ptr12_linked_and_meaningful_official_spell_names_precede_placeholders(self):
        from botend.services.ptr_preview_localization import _official_section_titles

        def rows(names):
            return [{'encounters': [{'sections': [
                {'id': ident, 'spell_id': sid, 'title': title}
                for ident, sid, title in zip((35874, 35898, 35899), (1308551, 1307463, 1308392), names, strict=True)
            ]}]}]

        original = ['Crystalline Sling', 'Voidclaw Slam', 'Omega Beam']
        cn = rows(original)
        en = rows(original)
        tables_cn = {'JournalEncounterSection': [
            {'ID': '35874', 'Title_lang': '第7部分', 'BodyText_lang': ''},
            {'ID': '35898', 'Title_lang': '虚爪猛击', 'BodyText_lang': '施放|Hspell:1308551|h[晶体投掷]|h。'},
            {'ID': '35899', 'Title_lang': '欧米伽光束', 'BodyText_lang': ''},
        ]}
        tables_en = {'JournalEncounterSection': [
            {'ID': '35874', 'Title_lang': 'Section 7'}, {'ID': '35898', 'Title_lang': 'Voidclaw Slam'},
            {'ID': '35899', 'Title_lang': 'Omega Beam'},
        ]}
        names = ['晶体投掷', '虚爪猛击', '欧米伽光束']
        self.assertEqual(_official_section_titles(cn, en, tables_cn, tables_en, {}), list(zip(original, names)))
        self.assertEqual([s['title'] for s in cn[0]['encounters'][0]['sections']], names)

    def test_ptr12_catalog_keeps_combat_effect_trinket_and_excludes_cosmetic(self):
        from botend.services.ptr_12_2_preview import collect_gear

        rows = [{'id': 1327, 'kind': 'raid', 'name': '世界之核', 'encounters': [{
            'id': 4000, 'name': '预览首领', 'order': 1, 'loot': [{'item_id': 292506}, {'item_id': 281643}],
        }]}]
        items = [{'ID': str(i), 'ClassID': '4', 'SubclassID': '0'} for i in (292506, 281643)]
        english = {292506: {'ID': '292506', 'InventoryType': '1', 'Display_lang': 'Test Glasses'},
                   281643: {'ID': '281643', 'InventoryType': '12', 'Display_lang': 'Test Trinket'}}
        payloads = {
            292506: {'name': 'Test Glasses', 'tooltip': '<span class="whtt-transmogrified-to">Cosmetic</span>'
                     '<br>Item Level <!--ilvl-->1<br>Use: Add this appearance to your Warband collection.'},
            281643: {'name': 'Test Trinket', 'tooltip': 'Item Level <!--ilvl-->380<br>'
                     'Upgrade Level: Myth <!--uindex-->6/6<br>'
                     'Equip: Your attacks may summon a helper.'},
        }
        with TemporaryDirectory() as directory:
            for item_id, payload in payloads.items():
                (Path(directory) / f'{item_id}.json').write_text(json.dumps(payload), encoding='utf-8')
            variants, missing, cosmetics = collect_gear(
                rows, {'Item': items, 'ItemSparse': list(english.values())}, english, '12.2.0.71269',
                lambda text: None, cache_dir=directory,
            )
        self.assertEqual(cosmetics, {292506})
        self.assertFalse(missing)
        self.assertEqual(set(variants), {281643})
        trinket = variants[281643]
        self.assertEqual((trinket['upgrade_track'], trinket['track_rank'], trinket['item_level']), ('myth', 6, 380))
        self.assertFalse(trinket['stats_json'])
        self.assertTrue(trinket['effects_json'])

    def test_ptr12_candidate_is_reused_without_network_and_preserves_retail(self):
        from botend.services.gear_builder_branch import PTR_SEASON
        from botend.services.ptr_12_2_preview import PTR_TIER, sync_ptr_12_2_preview

        build = '12.2.0.71269'
        WowDataUpdateState.objects.create(branch='ptr', published_build=build)
        WowTalentVersion.objects.create(key='ptr12-test', branch='ptr', is_active=True, current_build=build)
        state = JournalState.objects.select_related('active_release').get(pk='wow-zhCN')
        previous = state.active_release
        previous.manifest['catalog'] = {
            'art_ids': [], 'tiers': [{'id': 70, 'name': '正式服', 'order': 11}],
            'difficulties': [{'id': 14, 'name': '普通', 'context': 3}],
        }
        previous.save(update_fields=['manifest'])
        item = WowItemSnapshot.objects.get(gear_variants__season=self.season)
        before = item.name_zh
        item.icon, item.source = '8593518', 'wago-db2'
        item.save(update_fields=['icon', 'source'])
        source_icon = 'https://wow.zamimg.com/images/wow/icons/medium/8593518.jpg'
        published_icon = 'https://oss.wowdaily.cn/wow_icons_oss/medium/8593518.jpg'
        receipts = {}
        drop = {'id': 1, 'item_id': item.item_id, 'name': '测试服掉落', 'quality': 4, 'slot': 1,
                'class_id': 4, 'subclass_id': 4, 'icon': 900002, 'description': '', 'faction': 'both',
                'condition_id': 0, 'display_season_id': 0, 'difficulty_ids': [14],
                'url': f'https://www.wowhead.com/ptr-2/item={item.item_id}'}
        rows = [{
            'id': 1327, 'map_id': 3051, 'name': '世界之核', 'kind': 'raid', 'expansion': 11, 'tier_ids': [-122],
            'difficulty_ids': [14], 'boss_counts': {'14': 1},
            'encounters': [{'id': 4000, 'name': '预览首领', 'order': 1, 'difficulty_ids': [14],
                            'sections': [], 'loot': [drop], 'description': '', 'creatures': []}],
        }]
        catalog = {'art_ids': [], 'tiers': [PTR_TIER], 'difficulties': [{'id': 14, 'name': 'PTR', 'context': 9}]}
        report = {'encounters_without_sections': [4000], 'encounters_without_loot': [4000]}
        variants = {item.item_id: {'variant_key': 'ptr2-tooltip:380', 'variant_type': 'drop_equipment',
                                  'item_level': 380, 'stats_json': {'intellect': 111}, 'compatible_slots': ['head'],
                                  'metadata': {'variant_scope': 'ptr-2-default',
                                               'tooltip_evidence': {'sha256': 'a' * 64, 'url':
                                                   f'https://nether.wowhead.com/ptr-2/tooltip/item/{item.item_id}?locale=enus'},
                                               'ptr_item': {'name_zh': '测试服同 ID 装备', 'icon': '8593518',
                                                            'source': 'wowhead_ptr_2', 'slot_key': 'head', 'inventory_type': 1}}}}
        with TemporaryDirectory() as directory, patch('botend.services.download_checkpoint.fsync_directory'), \
                patch('botend.services.site_image_assets._published', return_value=receipts), \
                patch('botend.services.published_wow_icons._index', return_value={}), \
                patch('botend.services.ptr_12_2_preview._source_build') as discover, \
                patch('botend.services.ptr_12_2_preview.TARGETS', {1327: (3051, 'raid')}), \
                patch('botend.services.ptr_12_2_preview.collect_journal', return_value=(rows, catalog, report, {}, {})), \
                patch('botend.services.ptr_12_2_preview.collect_gear', return_value=(variants, {}, set())) as collect:
            candidate = sync_ptr_12_2_preview(build, directory)
            self.assertEqual(candidate['image_plan']['gear_icons'], [source_icon])
            self.assertFalse(SeasonMeta.objects.filter(season_key=PTR_SEASON).exists())
            options = dict(apply=True, candidate=candidate['candidate'], confirm_sha256=candidate['sha256'])
            result = sync_ptr_12_2_preview(build, directory, **options)
            self.assertFalse(result['unchanged'])
            self.assertTrue(sync_ptr_12_2_preview(build, directory, **options)['unchanged'])
            discover.assert_called_once()
            collect.assert_called_once()
            state.refresh_from_db()
            season = SeasonMeta.objects.get(season_key=PTR_SEASON)
            self.assertFalse(season.is_active)
            self.assertEqual(state.active_release.manifest['catalog']['difficulties'][0]['context'], 3)
            self.assertEqual(set(state.active_release.instances.values_list('journal_id', flat=True)), {10, 1327})
            call_command('refresh_journal_snapshot')
            call_command('refresh_journal_loot_snapshots', instance=1327)
            listing = self.client.get('/portal/api/adventure-journal/?tier=-122').json()
            self.assertEqual([row['id'] for row in listing['instances']], [1327])
            path = '/portal/api/adventure-journal/1327/'
            loot = self.client.get(path + '?tab=loot').json()['loot'][0]
            self.assertEqual((loot['item_id'], loot['name']), (item.item_id, '测试服掉落'))
            self.assertEqual(loot['details']['status'], 'reference')
            self.assertEqual(loot['details']['item_level'], 380)
            self.assertEqual(loot['details']['stats'], ['+111 智力'])
            self.assertIn('非所选难度', loot['details']['note'])
            tooltip_path = path + f'tooltip/item/{item.item_id}/'
            tooltip = self.client.get(tooltip_path).json()
            self.assertEqual(tooltip['source'], '12.2 PTR')
            self.assertEqual(tooltip['url'], drop['url'])
            self.assertEqual((loot['icon_url'], loot['icon'], tooltip['icon']), ('', 0, ''))
            gear_url = '/portal/api/gear-builder/catalog/?class=Mage&spec=Frost&slot='
            self.assertEqual(self.client.get(gear_url + 'head&branch=ptr').json()['items'][0]['icon_url'], '')

            # 发布图标后，先前缓存的掉落列表也会读到新凭据。
            receipts[source_icon] = published_icon
            self.assertEqual(self.client.get(gear_url + 'head&branch=ptr').json()['items'][0]['icon_url'], published_icon)
            self.assertEqual(self.client.get(gear_url + 'chest').json()['items'][0]['icon_url'], '')
            loot = self.client.get(path + '?tab=loot').json()['loot'][0]
            self.assertEqual((loot['icon_url'], loot['details']['icon']), (published_icon, published_icon))
            self.assertEqual(self.client.get(tooltip_path).json()['icon'], published_icon)

            ptr_variant = WowItemVariantSnapshot.objects.get(season=season)
            ptr_variant.metadata['tooltip_evidence']['url'] = 'https://nether.wowhead.com/ptr-2/tooltip/item/1?locale=enus'
            ptr_variant.save(update_fields=['metadata'])
            self.assertEqual(self.client.get(gear_url + 'head&branch=ptr').json()['items'][0]['icon_url'], '')
            item.refresh_from_db()
            self.assertEqual(item.name_zh, before)
            collect.return_value = ({}, {item.item_id: 'PTR-2 缺少原有变体'}, set())
            incomplete = sync_ptr_12_2_preview(build, directory)
            with self.assertRaisesRegex(ValueError, '保留原发布'):
                sync_ptr_12_2_preview(build, directory, apply=True,
                                      candidate=incomplete['candidate'], confirm_sha256=incomplete['sha256'])
            season.refresh_from_db()
            self.assertEqual(season.gear_batch_key, result['batch'])

    def setUp(self):
        from botend.tests.journal_snapshot_fixtures import isolate_journal_snapshots
        isolate_journal_snapshots(self)
        release = JournalRelease.objects.create(
            build='12.1.0.69299',
            status='completed',
            manifest={'tables': {'JournalInstance': {'source_build': '12.1.0.69299'}}},
            report={'instances': 1, 'encounters': 1, 'sections': 1, 'loot': 1},
        )
        instance = JournalInstance.objects.create(
            release=release,
            journal_id=10,
            name='正式服测试团本',
            kind='raid',
            expansion=1200,
            payload={
                'id': 10,
                'name': '正式服测试团本',
                'kind': 'raid',
                'expansion': 1200,
                'tier_ids': [70],
                'difficulty_ids': [14],
                'boss_counts': {'14': 1},
            },
        )
        JournalEncounter.objects.create(
            instance=instance,
            journal_id=30,
            name='正式服测试首领',
            order=1,
            payload={'id': 30, 'name': '正式服测试首领', 'order': 1, 'sections': [], 'loot': [],
                     'description': '', 'creatures': [], 'difficulty_ids': [14]},
        )
        JournalState.objects.create(key='wow-zhCN', active_release=release)
        self.season = SeasonMeta.objects.create(
            season_key='ptr-overlay-test',
            season_name='PTR Overlay Test',
            is_active=True,
            mplus_zone_id=1,
            raid_zone_id=2,
            game_build='12.1.0.69299',
            gear_batch_key='active-live-batch',
            gear_sync_status='ready',
        )
        live_item = WowItemSnapshot.objects.create(
            item_id=190001,
            name='Existing Live Item',
            quality=4,
            catalog_type='equipment',
            inventory_type=5,
            slot_key='chest',
            item_class_id=4,
            item_subclass_id=1,
            armor_type='布甲',
            allowable_class_mask=-1,
        )
        WowItemVariantSnapshot.objects.create(
            season=self.season,
            batch_key='active-live-batch',
            game_build='12.1.0.69299',
            item=live_item,
            variant_key='live-existing',
            variant_type='drop_equipment',
            item_level=300,
            compatible_slots=['chest'],
            stats_json={'intellect': 100},
            source_json=[{'type': 'raid'}],
        )

    def test_artifact_rejects_empty_exact_build_variant(self):
        artifact = Path(settings.BASE_DIR) / 'botend' / 'data' / 'ptr_kithix_unbound_12_1_5.json'
        payload = json.loads(artifact.read_text(encoding='utf-8'))
        payload['gear']['items'][0]['variants'][0]['stats'] = {}
        with TemporaryDirectory() as temp_dir:
            broken = Path(temp_dir) / 'broken.json'
            broken.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '缺少同构建 SimC 属性或特效'):
                _load_artifact(broken)

    def test_overlay_preserves_live_journal_and_appends_preview_gear_to_active_catalog(self):
        artifact = Path(settings.BASE_DIR) / 'botend' / 'data' / 'ptr_kithix_unbound_12_1_5.json'

        plan = import_ptr_journal_gear_overlay(artifact, apply=False)

        self.assertFalse(plan['applied'])
        self.assertEqual(JournalState.objects.get(pk='wow-zhCN').active_release.build, '12.1.0.69299')
        self.assertFalse(WowItemSnapshot.objects.filter(item_id=281235).exists())

        report = import_ptr_journal_gear_overlay(artifact, apply=True)

        active_release = JournalState.objects.get(pk='wow-zhCN').active_release
        self.assertNotEqual(active_release.build, '12.1.0.69299')
        self.assertEqual(
            set(active_release.instances.values_list('journal_id', flat=True)),
            {10, 1324},
        )
        self.assertTrue(
            JournalEncounter.objects.filter(
                instance__release=active_release,
                instance__journal_id=10,
                journal_id=30,
            ).exists()
        )
        self.assertTrue(
            JournalEncounter.objects.filter(
                instance__release=active_release,
                instance__journal_id=1324,
                journal_id=2896,
            ).exists()
        )
        self.assertEqual(report['journal']['added'], 1)
        self.assertEqual(report['gear']['items'], 10)
        self.assertEqual(report['gear']['variants'], 180)
        self.assertIn(7807659, active_release.manifest['catalog']['art_ids'])

        item = WowItemSnapshot.objects.get(item_id=281235)
        self.assertTrue(item.metadata['ptr_preview'])
        variants = WowItemVariantSnapshot.objects.filter(
            item=item,
            season=self.season,
            batch_key='active-live-batch',
        )
        self.assertEqual(variants.count(), 18)
        self.assertTrue(all(v.metadata['stats_status'] == 'exact_build_simc' for v in variants))
        self.assertTrue(all(v.metadata['effects_status'] == 'exact_build_db2_simc' for v in variants))
        self.assertTrue(all(bool(v.stats_json) for v in variants))
        self.assertTrue(all(bool(v.effects_json) for v in variants))

        response = self.client.get('/portal/api/gear-builder/catalog/', {
            'class': 'Mage',
            'spec': 'Fire',
            'slot': 'chest',
            'source': 'raid',
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(281235, {row['item_id'] for row in response.json()['items']})

        release_count = JournalRelease.objects.count()
        repeated = import_ptr_journal_gear_overlay(artifact, apply=True)
        repeated_release = JournalState.objects.get(pk='wow-zhCN').active_release
        self.assertTrue(repeated['already_applied'])
        self.assertEqual(JournalRelease.objects.count(), release_count)
        self.assertEqual(repeated['journal']['added'], 0)
        self.assertEqual(repeated['journal']['replaced'], 1)
        self.assertEqual(repeated_release.build, '12.1.0.69299+ptr-12.1.5.69594')
        self.assertEqual(repeated_release.instances.filter(journal_id=1324).count(), 1)
        self.assertEqual(WowItemSnapshot.objects.filter(item_id__in=[
            280617, 280799, 280835, 281029, 281056,
            281215, 281235, 281236, 281238, 281239,
        ]).count(), 10)
        self.assertEqual(WowItemVariantSnapshot.objects.filter(
            season=self.season,
            batch_key='active-live-batch',
            item__metadata__ptr_preview=True,
        ).count(), 180)
        self.assertTrue(WowItemVariantSnapshot.objects.filter(
            season=self.season,
            batch_key='active-live-batch',
            item__item_id=190001,
            variant_key='live-existing',
        ).exists())

        from botend.tests.journal_snapshot_fixtures import warm_journal
        warm_journal(complete_profile=True)
        ptr_catalog = self.client.get('/portal/api/adventure-journal/', {'tier': ''}).json()
        ptr_instance = next(row for row in ptr_catalog['instances'] if row['id'] == 1324)
        live_instance = next(row for row in ptr_catalog['instances'] if row['id'] == 10)
        self.assertEqual(ptr_instance['source'], {
            'key': 'ptr', 'label': 'PTR 12.1.5', 'build': '12.1.5.69594',
        })
        self.assertEqual(live_instance['source'], {
            'key': 'retail', 'label': '正式服 12.1.0', 'build': '12.1.0.69299',
        })
        detail = self.client.get('/portal/adventure-journal/1324/')
        self.assertContains(detail, 'PTR 12.1.5')
        self.assertNotContains(detail, '正式服 12.1.0.69299+ptr-12.1.5.69594')

    def test_overlay_refuses_to_replace_an_empty_live_catalog(self):
        WowItemVariantSnapshot.objects.all().delete()
        artifact = Path(settings.BASE_DIR) / 'botend' / 'data' / 'ptr_kithix_unbound_12_1_5.json'

        with self.assertRaisesMessage(ValueError, '活动装备批次没有现存正式服装备'):
            import_ptr_journal_gear_overlay(artifact, apply=False)
