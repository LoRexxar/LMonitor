import io
import json
from collections import Counter
from contextlib import nullcontext
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from bs4 import BeautifulSoup

from botend.services.article_content_service import (
    article_blocks_match_reference,
    blocks_to_plain_text,
    dumps_blocks,
    extract_structured_article,
    has_matching_numbers,
    html_block_translation_segments,
    loads_blocks,
    normalize_blizzard_tracker_html_fragment,
    normalize_wowhead_html_fragment,
    number_fact_mismatch,
    translate_blocks,
)
from botend.services.article_image_service import _fetch_image_response, upload_article_html_images, upload_article_images_in_blocks
from botend.services.article_translation_service import (
    _parse_json_list,
    ArticleTranslationService,
    FallbackTranslationEngine,
    GLMTranslationEngine,
    build_translation_service,
)
from botend.services.wow_news_glossary_service import (
    WowNewsGlossary, article_tooltip_branch, resolve_article_game_version,
)
from botend.models import (
    MythicDungeon,
    MythicDungeonAbility,
    MythicDungeonDataVersion,
    MythicDungeonEnemy,
    MythicDungeonFloor,
    WowArticle,
    WowItemSnapshot,
    WowSpellSnapshot,
    WowSpellSnapshotState,
    WowWagoMonitorState,
)


class FakeEngine:
    name = "fake"
    last_error = ""

    def __init__(self, responses=None, available=True):
        self.responses = list(responses or [])
        self.prompts = []
        self._available = available

    def available(self):
        return self._available

    def send_message(self, prompt, *, max_tokens):
        self.prompts.append((prompt, max_tokens))
        if self.responses:
            resp = self.responses.pop(0)
            if isinstance(resp, Exception):
                raise resp
            return resp
        return ""


class FakeArticle:
    id = 123
    url = "https://example.com/news"

    def __init__(self):
        self.title = "Test Title"
        self.content = "Paragraph one.\nParagraph two."
        self.title_cn = ""
        self.content_cn = ""
        self.content_blocks = ""
        self.content_blocks_cn = ""
        self.saved_fields = []

    def save(self, update_fields=None):
        self.saved_fields.append(list(update_fields or []))


class WowNewsGlossaryBuiltinTests(SimpleTestCase):
    def test_hero_name_does_not_replace_part_of_skill_name(self):
        glossary = WowNewsGlossary.from_builtin_terms()
        source = 'Colossus Hero Talents and Colossus Smash'
        protected = glossary.protect(source)
        self.assertEqual(glossary.restore(protected.text, protected.replacements),
                         '巨神兵 Hero Talents and Colossus Smash')
        glossary = WowNewsGlossary.prioritized(
            glossary, WowNewsGlossary.from_trusted_pairs([('Colossus Smash', '巨人打击')]),
        )
        protected = glossary.protect(source)
        self.assertEqual(glossary.restore(protected.text, protected.replacements),
                         '巨神兵 Hero Talents and 巨人打击')

    def test_hero_name_can_precede_set_labels_but_cannot_split_a_longer_name(self):
        glossary = WowNewsGlossary.from_builtin_terms()
        for source, expected in (
            ('Colossus Tier Set', '巨神兵 Tier Set'),
            ('Colossus of the Arena', 'Colossus of the Arena'),
            ('Colossus’s Resolve', 'Colossus’s Resolve'),
        ):
            with self.subTest(source=source):
                protected = glossary.protect(source)
                self.assertEqual(glossary.restore(protected.text, protected.replacements), expected)

    def test_builtin_terms_cover_class_spec_hero_tree_and_dungeon_names(self):
        glossary = WowNewsGlossary.from_builtin_terms()

        protected = glossary.protect(
            "Death Knight Frost and Sentinel enter Ruby Life Pools."
        )
        restored = glossary.restore(protected.text, protected.replacements)

        self.assertEqual(restored, "死亡骑士 冰霜 and 哨兵 enter 红玉新生法池.")

    def test_builtin_specs_require_a_specialization_reading(self):
        glossary = WowNewsGlossary.from_builtin_terms()
        for original, expected in (
            ('Battle.net Balance, class balance, game balance, balance changes.', None),
            ('Shadow damage, Fire damage, Frost damage, Holy damage, Arcane damage.', None),
            ('Balance Druid and Protection Warrior', '平衡德鲁伊 and 防护战士'),
            ('Frost Death Knight', '冰霜死亡骑士'),
            ('Balance and Restoration', '平衡 and 恢复'),
            ('For Balance, here are some updates.', 'For 平衡, here are some updates.'),
            ('Frost:', '冰霜:'),
            ('World of Warcraft: Forever', '《魔兽世界》：“无限”'),
            ('WoW: Forever', '《魔兽世界》：“无限”'),
        ):
            with self.subTest(original=original):
                protected = glossary.protect(original)
                self.assertEqual(glossary.restore(protected.text, protected.replacements), expected or original)

    def test_article_version_uses_product_priority_and_forum_channel(self):
        def tracker(channel, title):
            category = SimpleNamespace(game_version=channel, external_id=1, name='板块', url='/forums/')
            return SimpleNamespace(source='blizzard_tracker', title=title, blizzard_topic_id=1,
                                   blizzard_topic=SimpleNamespace(category=category))

        for article, branch in (
            (tracker('', 'World of Warcraft: Forever Beta Update'), 'forever'),
            (tracker('test', 'PTR Notes'), 'ptr'),
            (tracker('test', 'WoW Forever Updates'), 'forever'),
            (tracker('forever', 'Public Test Realm Update'), 'forever'),
            (tracker('classic', 'PTR Build Notes'), 'classic'),
            (tracker('retail', 'Latest Updates'), 'retail'),
            (SimpleNamespace(source='wowhead', title='[PTR] Update'), 'ptr'),
            (SimpleNamespace(source='wowhead', title='[Live] Update'), 'retail'),
            (SimpleNamespace(source='wowhead', title='[无限] Update'), 'forever'),
            (SimpleNamespace(source='wowhead', title='[Classic] Update'), 'classic'),
            (SimpleNamespace(source='wowhead', title_cn='【怀旧服】最新消息'), 'classic'),
            (SimpleNamespace(source='icy_veins', url='https://example.com/ptr-2/article'), 'ptr'),
            (SimpleNamespace(source='blizzard_cn', title='News'), 'retail'),
            (SimpleNamespace(title='News'), ''),
        ):
            with self.subTest(article=article):
                self.assertEqual(resolve_article_game_version(article), branch)
                self.assertEqual(article_tooltip_branch(article), branch if branch in ('ptr', 'retail') else '')

    def test_builtin_terms_match_source_names_case_insensitively(self):
        glossary = WowNewsGlossary.from_builtin_terms()

        protected = glossary.protect("death knight enters ruby life pools.")
        restored = glossary.restore(protected.text, protected.replacements)

        self.assertEqual(restored, "死亡骑士 enters 红玉新生法池.")


class ArticleTranslationServiceTests(SimpleTestCase):
    def setUp(self):
        self.glossary_loaders = [
            patch.object(WowNewsGlossary, method, return_value=WowNewsGlossary.empty())
            for method in (
                "from_builtin_terms",
                "from_active_talent_metadata",
                "from_shared_localization",
                "from_active_mythic_dungeon_metadata",
                "from_current_spell_metadata",
                "from_current_item_metadata",
            )
        ]
        for loader in self.glossary_loaders:
            loader.start()
            self.addCleanup(loader.stop)

    def test_ptr_title_prefix_is_removed_from_prompt_and_normalized(self):
        for response in ('版本更新', '【PTR】版本更新', '[测试服]【PTR】版本更新'):
            with self.subTest(response=response):
                engine = FakeEngine([response])
                svc = ArticleTranslationService(engine=engine)
                self.assertEqual(svc.translate_title(' [ ptr ] Version Update'), '[PTR]版本更新')
                self.assertEqual(engine.prompts[0][0].split('\n\n')[-1], 'Version Update')

    def test_needs_translation_preserves_block_completeness_and_english_checks(self):
        article = FakeArticle()
        article.title_cn = '已有标题'
        article.content = 'Complete English article paragraph. ' * 40
        article.content_cn = '已有正文'
        article.content_blocks = dumps_blocks([{'type': 'paragraph', 'text': article.content}])
        engine = FakeEngine()
        svc = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        for translated in ([], [{'type': 'paragraph', 'text': '短译文'}],
                           [{'type': 'paragraph', 'text': article.content}]):
            with self.subTest(translated=translated):
                article.content_blocks_cn = dumps_blocks(translated)
                self.assertTrue(svc.needs_translation(article))
        article.content_blocks_cn = dumps_blocks([{'type': 'paragraph', 'text': '完整中文译文。' * 200}])
        with patch.object(svc, '_glossary_for_article', side_effect=AssertionError('unnecessary glossary read')):
            self.assertFalse(svc.needs_translation(article))
            self.assertFalse(svc.translate_article_fields(article))
        self.assertEqual(engine.prompts, [])
        self.assertEqual(article.saved_fields, [])

    def test_short_chinese_html_with_many_numbers_does_not_trigger_retranslation(self):
        article = FakeArticle()
        article.title_cn = '技能说明'
        article.content = 'The Azerite crystal inflicts 528921 Fire damage to players upon impact. ' * 20
        article.content_cn = '已有正文'
        article.content_blocks = dumps_blocks([{'type': 'html', 'html': f'<p>{article.content}</p>'}])
        article.content_blocks_cn = dumps_blocks([{'type': 'html', 'html': '<p>' + '晶体撞击造成528921点火焰伤害。' * 20 + '</p>'}])
        svc = ArticleTranslationService(engine=FakeEngine(), glossary=WowNewsGlossary.empty())

        self.assertFalse(svc.needs_translation(article))
        article.content_blocks_cn = article.content_blocks
        self.assertTrue(svc.needs_translation(article))

    def test_english_units_adjacent_to_chinese(self):
        for source, translated in (
            ('for 8 sec. Every 1 sec this totem siphons health', '持续8 sec。该图腾每1 sec从生命值最高的盟友身上吸取生命值'),
            ('After 8 seconds', '8 sec后'), ('within 10 yards', '10 yd内'),
            ('After 500 milliseconds', '500 ms后'), ('within 500 ms', '500 ms内'),
            ('4-piece bonus', '4pc效果'), ('4件套', '4pcs加成'),
            ('15000 damage', '15k伤害'), ('15000 damage', '15 thousand伤害'),
        ):
            with self.subTest(translated=translated):
                self.assertTrue(has_matching_numbers(source, translated))
        for source, translated in (
            ('8秒', '8 secondhand'), ('1分钟', '1 minions'), ('10码', '10 yardsale'),
            ('500毫秒', '500 msg'), ('15000', '15 kg'), ('4件套', '4pc_game'),
            ('8秒', '8 sec2'), ('10码', '10 meters外'),
            ('for 8 sec. Every 1 sec', '持续1 sec。每8 sec从目标吸取生命值'),
        ):
            with self.subTest(translated=translated):
                self.assertFalse(has_matching_numbers(source, translated))

    def test_set_piece_abbreviations_keep_count_and_unit_strict(self):
        for suffix in ('4pc', '4pcs', '4p', '4-piece', '4-piece bonus', '4 piece set', '4 PC set'):
            with self.subTest(suffix=suffix):
                source = f'The {suffix} bonus increases damage by 20%.'
                self.assertTrue(has_matching_numbers(source, '4件套使伤害提高20%。'))
                self.assertFalse(has_matching_numbers(source, '2件套使伤害提高20%。'))
                self.assertFalse(has_matching_numbers(source, '效果4使伤害提高20%。'))
        self.assertTrue(has_matching_numbers('The 2p/2p configuration has a 20% bonus.', '2件套/2件套配置提供20%加成。'))
        self.assertFalse(has_matching_numbers('Select 2 effects with a 20% bonus.', '选择两个具有20%加成的效果。'))
        for platforms in ('4 PC games', '4 pc games', '4PC games', '4 PC bonus games'):
            self.assertTrue(has_matching_numbers(platforms, '4款PC游戏'))
            self.assertFalse(has_matching_numbers(platforms, '4件套游戏'))

    def test_partial_rich_recovery_reuses_exact_pair_without_retranslating_other_paragraphs(self):
        plain = 'The 4pc bonus increases damage dealt by 20%.'
        linked = 'The next attack increases damage dealt by 20% after the ability hits.'
        linked_html = linked.replace('attack', '<a href="/spell=2">attack</a>')
        source_html = f'<p>Previous section has already been translated.</p><p>{plain}</p><p>{linked_html}</p>'
        source = [{'type': 'html', 'html': source_html}]
        previous = [{'type': 'html', 'original_html': source_html,
                     'html': source_html.replace('Previous section has already been translated.', '已核实的段落。')}]
        legacy = [dict(original=plain, translated='4件套使造成的伤害提高20%。'),
                  dict(original=linked, translated='下一次攻击在技能命中后使造成的伤害提高20%。')]
        article = FakeArticle()
        article.source, article.title_cn = 'wowhead', '已有标题'
        article.content = blocks_to_plain_text(source)
        article.content_cn = dumps_blocks(legacy)
        article.content_blocks = dumps_blocks(source)
        article.content_blocks_cn = dumps_blocks(previous)
        engine = FakeEngine(available=False)
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty())
        diagnostics = {}
        with patch.object(service, '_glossary_for_article', return_value=WowNewsGlossary.empty()):
            repaired = service.repair_missing_blocks(article, reuse_only=True, diagnostics=diagnostics)
        self.assertEqual(diagnostics, {'gaps': 2, 'reused': 1, 'translated': 0})
        self.assertEqual(engine.prompts, [])
        self.assertIn('<p>已核实的段落。</p><p>4件套使造成的伤害提高20%。</p>', repaired[0]['html'])
        self.assertIn('<a href="/spell=2">attack</a>', repaired[0]['html'])
        self.assertEqual(repaired[0]['original_html'], source_html)
        self.assertEqual(article.content_blocks_cn, dumps_blocks(previous))

    def test_rich_translation_retries_only_the_copied_english_sentence(self):
        copied = 'The next attack increases damage dealt by 20% after the ability hits.'
        engine = FakeEngine([json.dumps(['已翻译的段落。', copied]), json.dumps(['技能命中后下次攻击伤害提高20%。'])])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        block, = service.translate_content_blocks([{'type': 'html', 'html': f'<p>Previous paragraph.</p><p>{copied}</p>'}])
        self.assertEqual(len(engine.prompts), 2)
        self.assertEqual(BeautifulSoup(block['html'], 'html.parser').get_text(), '已翻译的段落。技能命中后下次攻击伤害提高20%。')

    def test_recover_nested_saved_parts_requires_unique_valid_translations(self):
        parts = [('Alternate Idea', '替代方案'), ('Use the next attack to trigger', '用下次攻击触发'),
                 ('Spark', '火花'), ('and gain 6% damage per target.', '每命中一个目标提高6%伤害。')]
        html = '<li><strong>{}</strong> {} <a href="/spell=7"><span>{}</span></a> {}</li>'.format(
            *(key for key, _ in parts))
        article = FakeArticle()
        article.source = 'wowhead'
        article.content = blocks_to_plain_text([{'type': 'html', 'html': html}])
        article.content_blocks = dumps_blocks([{'type': 'html', 'html': html}])
        article.content_blocks_cn = dumps_blocks([{'type': 'html', 'original_html': html, 'html': html}])
        engine = FakeEngine(available=False)
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty())

        def recover(items):
            article.content_cn = dumps_blocks([dict(original=k, translated=v) for k, v in items])
            return service.repair_missing_blocks(article, reuse_only=True, glossary=service.glossary)

        self.assertFalse(recover(parts[:-1]))
        self.assertFalse(recover(parts + [('Spark', '火星')]))
        self.assertFalse(recover(parts[:-1] + [(parts[-1][0], '提高7%伤害。')]))
        fixed, = recover(parts)
        soup = BeautifulSoup(fixed['html'], 'html.parser')
        self.assertEqual(soup.select_one('li > a[href="/spell=7"] > span').text, '火花')
        self.assertEqual(soup.strong.text, '替代方案')
        self.assertEqual(engine.prompts, [])

    def test_missing_linked_segment_rejects_wrong_number_and_retains_exact_link(self):
        html = '<p>The next <a href="https://www.wowhead.com/spell=444633">spell</a> increases damage dealt by 20%.</p>'
        article = FakeArticle()
        article.source = 'wowhead'
        article.content = blocks_to_plain_text([{'type': 'html', 'html': html}])
        article.content_cn = '已有简版'
        article.content_blocks = dumps_blocks([{'type': 'html', 'html': html}])
        article.content_blocks_cn = dumps_blocks([{'type': 'html', 'original_html': html, 'html': html}])
        candidate = '下一个⟦TAG_1⟧法术⟦/TAG_1⟧使造成的伤害提高20%。'
        engine = FakeEngine([json.dumps([candidate.replace('20%', '30%')]), json.dumps([candidate])])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        with patch.object(service, '_glossary_for_article', return_value=WowNewsGlossary.empty()):
            self.assertEqual(service.repair_missing_blocks(article), [])
            fixed, = service.repair_missing_blocks(article)
        self.assertEqual(len(engine.prompts), 2)
        self.assertEqual(BeautifulSoup(fixed['html'], 'html.parser').a['href'],
                         'https://www.wowhead.com/spell=444633')
        self.assertIn('伤害提高20%', fixed['html'])

    def test_translate_title_strips_quotes(self):
        svc = ArticleTranslationService(engine=FakeEngine(['"中文标题"']), sleep_func=lambda _: None)

        self.assertEqual(svc.translate_title("English title"), "中文标题")

    def test_news_version_labels_are_preserved_without_model_classification(self):
        for label in ('正式服', '怀旧服', '正式服/怀旧服/无限', '魔兽世界'):
            with self.subTest(label=label):
                engine = FakeEngine(['中文标题'])
                svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)
                self.assertEqual(svc.translate_title(f'[{label}]English title'), f'[{label}]中文标题')
                self.assertNotIn(f'[{label}]', engine.prompts[0][0])

    def test_translate_title_forces_wowhead_live_label_to_retail(self):
        engine = FakeEngine(["直播版本更新"])
        svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)

        self.assertEqual(svc.translate_title("[Live] Version Update"), "[正式服]直播版本更新")
        self.assertNotIn("[Live]", engine.prompts[0][0])

    def test_forever_prefix_is_deterministic_and_existing_translation_stable(self):
        engine = FakeEngine(['中文标题'])
        svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)
        self.assertEqual(svc.translate_title('[无限] English title'), '[无限]中文标题')
        self.assertNotIn('[无限]', engine.prompts[0][0])
        article = FakeArticle()
        article.title = '[无限] English title'
        article.title_cn = '[无限]已有标题'
        article.content = ''
        self.assertFalse(svc.translate_article_fields(article))
        self.assertEqual(article.title_cn, '[无限]已有标题')
        self.assertEqual(len(engine.prompts), 1)

    def test_json_array_wrappers_and_plain_text_fallback(self):
        values = ['第一段含 ] 和 "引号"', '第二段']
        payload = json.dumps(values, ensure_ascii=False)
        for raw in (payload, f'```json\n{payload}\n```', f'```\n{payload}\n```',
                    f'译文如下：\n{payload}\n完毕', '\n'.join(values)):
            with self.subTest(raw=raw):
                engine = FakeEngine([raw])
                svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)
                pairs = json.loads(svc.translate_content('First paragraph.\nSecond paragraph.'))
                self.assertEqual([p['translated'] for p in pairs], values)
                self.assertEqual(len(engine.prompts), 1)
        for raw in ('{"data":["不提取"]}', '说明 {"data":["不提取"]}', '["一"] ["二"]',
                    '```json\n["一"]', '["一",', '["一",]', '"一"', ''):
            self.assertIsNone(_parse_json_list(raw), raw)

    def test_repair_56300_fenced_set_descriptions_in_one_call(self):
        html = (
            '<ul><li><strong>2-Set</strong> - When you use Healing Stream Totem or Stormstream Totem, '
            'summon a Shadow Conduit Totem nearby for 8 sec. Every 1 sec this totem siphons health from '
            'the highest health ally and heals the lowest health ally for double the amount.</li>'
            '<li><strong>4-Set</strong> - 400% of the healing done by Shadow Conduit Totem is accumulated, '
            "up to 150% of your total Health. Ancestral Swiftness and Nature's Swiftness releases this "
            'stored healing, spread among up to 5 allies near your target.</li></ul>'
        )
        article = FakeArticle()
        article.source = 'wowhead'
        block = {'type': 'html', 'html': html}
        article.content = blocks_to_plain_text([block])
        article.content_blocks = dumps_blocks([block])
        article.content_blocks_cn = dumps_blocks([{**block, 'original_html': html}])
        article.content_cn = json.dumps([{'original': '.', 'translated': '```'}])
        for two, four, duration, interval, amount in (
            ('2件套', '4件套', '持续', '每秒', '双倍'),
            ('两件套', '四件套', '持续', '每1秒', '2倍'),
            ('2套装', '4套装', '存在', '每秒', '双倍'),
            ('2-套装', '4-套装', '存在', '每1秒', '2倍'),
            ('两套装', '四套装', '存在', '每秒', '双倍'),
            ('2件', '4件', '存在', '每1秒', '2倍'),
            ('2件效果', '4件加成', '存在', '每秒', '双倍'),
        ):
            with self.subTest(two=two):
                answers = [
                    f'⟦TAG_1⟧{two}⟦/TAG_1⟧ - 使用治疗之泉图腾或风暴之泉图腾时，在附近召唤暗影导管图腾，'
                    f'{duration}8秒。该图腾{interval}从生命值最高的盟友身上吸取生命值，并为生命值最低的盟友恢复所吸取数值的{amount}。',
                    f'⟦TAG_1⟧{four}⟦/TAG_1⟧ - 储存暗影导管图腾治疗量的400%，上限为你最大生命值的150%。'
                    '先祖迅捷和自然迅捷会释放储存的治疗量，由目标附近最多5名盟友分摊。',
                ]
                engine = FakeEngine(['```json\n' + json.dumps(answers, ensure_ascii=False) + '\n```'])
                svc = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty())
                diag = {}
                fixed = svc.repair_missing_blocks(article, glossary=svc.glossary, diagnostics=diag)
                self.assertEqual(diag, dict(gaps=2, reused=0, translated=2, successful_calls=1))
                self.assertEqual(len(engine.prompts), 1)
                soup = BeautifulSoup(fixed[0]['html'], 'html.parser')
                self.assertEqual([tag.text for tag in soup.select('li strong')], [two, four])
                self.assertIn(amount, soup.text)
                self.assertIn('400%', soup.text)

    def test_batch_failures_are_counted_without_logging_input_or_response(self):
        glossary = WowNewsGlossary.from_pairs([('Arcane Surge', '奥术涌动')])
        sources = ['Arcane Surge', 'Healing by 20%.', 'A private source.']
        engine = FakeEngine(['', '```json\nprivate-response\n```', '[]',
                             json.dumps(['奥术涌动', '治疗量提高30%。', '有效译文'])])
        svc = ArticleTranslationService(engine=engine, glossary=glossary, sleep_func=lambda _: None)
        diag = {}
        with patch('botend.services.article_translation_service.logger.warning') as warning:
            values = svc._translate_protected_batch(
                [glossary.protect(s) for s in sources], glossary=glossary, attempts=4,
                sources=sources, validators=[bool, lambda _: False, bool], diagnostics=diag)
        self.assertEqual(values, [None, None, '有效译文'])
        self.assertEqual(diag['failed_calls'], 3)
        self.assertEqual(diag['successful_calls'], 1)
        self.assertEqual(diag['failure_reasons'], {
            'empty_response': 1, 'invalid_json': 1, 'length_mismatch': 1,
            '术语占位符校验失败': 1, '数值或单位校验失败': 1,
        })
        self.assertEqual(warning.call_count, 4)
        expected = [{'missing': [('20', 'percent', '')], 'extra': [('30', 'percent', '')]}]
        self.assertEqual(diag['number_mismatches'], expected)
        self.assertEqual(warning.call_args.args[-1], expected)
        self.assertNotIn('private', str(warning.call_args_list))
        self.assertNotIn('治疗量', str(warning.call_args_list))
        self.assertNotIn('Healing', str(warning.call_args_list))

    def test_parallel_numeric_failures_preserve_structured_diagnostics(self):
        class WrongDuration(FakeEngine):
            def send_message(self, prompt, *, max_tokens):
                batch = json.loads(prompt.split('输入JSON：\n')[1])
                return json.dumps(['图腾存在8分钟。' for _ in batch])

        svc = ArticleTranslationService(engine=WrongDuration(), max_concurrency=2, glossary=WowNewsGlossary.empty())
        diag = {}
        texts = ['Summon a totem for 8 sec.'] + ['Summon a totem for 8 minutes.'] * 9 + ['Summon a totem for 9 sec.']
        validators = [lambda value, source=source: has_matching_numbers(source, value) for source in texts]
        with patch('botend.services.article_translation_service.logger.warning'):
            svc._translate_block_units(texts, [(None, None)] * len(texts), validators, svc.glossary,
                                       'retail', attempts=1, diagnostics=diag)
        self.assertEqual(diag['failure_reasons'], {'数值或单位校验失败': 2})
        self.assertEqual(diag['successful_calls'], 1)
        self.assertEqual(diag['failed_calls'], 1)
        self.assertEqual(diag['number_mismatches'], [
            {'missing': [(value, 'seconds', 'duration')], 'extra': [('8', 'minutes', 'duration')]}
            for value in ('8', '9')
        ])

    def test_parallel_failure_reasons_are_merged(self):
        svc = ArticleTranslationService(engine=FakeEngine(), max_concurrency=2, sleep_func=lambda _: None)
        diag = {}
        svc.translate_content_blocks([{'type': 'paragraph', 'text': f'Paragraph {i}.'} for i in range(11)],
                                     diagnostics=diag)
        self.assertEqual(diag['failure_reasons'], {'empty_response': 6})
        self.assertEqual(diag['failed_calls'], 6)

    def test_translate_content_returns_json_pairs(self):
        svc = ArticleTranslationService(
            engine=FakeEngine([json.dumps(["第一段", "第二段"], ensure_ascii=False)]),
            sleep_func=lambda _: None,
        )

        result = json.loads(svc.translate_content("Paragraph one.\nParagraph two."))

        self.assertEqual(
            result,
            [
                {"original": "Paragraph one.", "translated": "第一段"},
                {"original": "Paragraph two.", "translated": "第二段"},
            ],
        )

    def test_content_prompt_requires_translating_non_placeholder_english(self):
        svc = ArticleTranslationService(engine=FakeEngine(), sleep_func=lambda _: None)

        self.assertIn("不得保留英文", svc._translation_prompt(["Developers’ notes"]))

    def test_glossary_protects_unique_multiword_terms_and_restores_official_chinese(self):
        glossary = WowNewsGlossary.from_pairs([
            ("Arcane Surge", "奥术涌动"),
            ("Touch of the Magi", "织法者之触"),
            ("Sentinel", "哨兵"),
            ("Flurry", "冰风暴"),
            ("Flurry", "乱舞"),
        ])

        protected = glossary.protect("Arcane Surge buffs Touch of the Magi. Sentinel uses Flurry.")

        self.assertEqual(
            protected.text,
            "⟦WOWTERM_001⟧ buffs ⟦WOWTERM_002⟧. Sentinel uses Flurry.",
        )
        self.assertEqual(
            glossary.restore("⟦WOWTERM_001⟧强化了⟦WOWTERM_002⟧。", protected.replacements),
            "奥术涌动强化了织法者之触。",
        )

    def test_translate_title_and_html_blocks_restore_glossary_terms(self):
        glossary = WowNewsGlossary.from_pairs([
            ("Arcane Surge", "奥术涌动"),
            ("Touch of the Magi", "织法者之触"),
        ])
        svc = ArticleTranslationService(
            engine=FakeEngine([
                "⟦WOWTERM_001⟧更新",
                json.dumps(["⟦TAG_1⟧⟦WOWTERM_001⟧⟦/TAG_1⟧强化⟦WOWTERM_002⟧。"], ensure_ascii=False),
            ]),
            glossary=glossary,
            sleep_func=lambda _: None,
        )

        title = svc.translate_title("Arcane Surge update")
        translated = svc.translate_content_blocks([
            {"type": "html", "html": '<p><a href="/spell=321">Arcane Surge</a> buffs Touch of the Magi.</p>'},
        ])

        self.assertEqual(title, "奥术涌动更新")
        self.assertIn('href="/spell=321"', translated[0]["html"])
        self.assertIn("奥术涌动", translated[0]["html"])
        self.assertIn("织法者之触", translated[0]["html"])
        self.assertNotIn("WOWTERM", translated[0]["html"])

    def test_title_retries_when_engine_damages_a_protected_term(self):
        glossary = WowNewsGlossary.from_pairs([("Arcane Surge", "奥术涌动")])
        engine = FakeEngine(["奥术涌动更新", "⟦WOWTERM_001⟧更新"])
        svc = ArticleTranslationService(engine=engine, glossary=glossary, sleep_func=lambda _: None)

        self.assertEqual(svc.translate_title("Arcane Surge update"), "奥术涌动更新")
        self.assertEqual(len(engine.prompts), 2)

    def test_title_retries_when_engine_invents_a_glossary_token(self):
        engine = FakeEngine(["午夜：⟦WOWTERM_001⟧ 开发说明", "午夜开发说明"])
        svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)

        self.assertEqual(svc.translate_title("Midnight PTR Development Notes"), "午夜开发说明")
        self.assertEqual(len(engine.prompts), 2)

    def test_translate_content_blocks_uses_unique_indexes_for_html_and_text(self):
        glossary = WowNewsGlossary.from_pairs([
            ("Arcane Surge", "奥术涌动"),
            ("Touch of the Magi", "织法者之触"),
            ("Aimed Shot", "瞄准射击"),
        ])
        svc = ArticleTranslationService(
            engine=FakeEngine([
                json.dumps([
                    "⟦WOWTERM_001⟧", "⟦WOWTERM_001⟧", "⟦WOWTERM_001⟧",
                ], ensure_ascii=False),
            ]),
            glossary=glossary,
            sleep_func=lambda _: None,
        )
        blocks = [
            {"type": "html", "html": "<p>Arcane Surge</p><p>Touch of the Magi</p>"},
            {"type": "paragraph", "text": "Aimed Shot"},
        ]

        translated = svc.translate_content_blocks(blocks)

        self.assertIn("奥术涌动", translated[0]["html"])
        self.assertIn("织法者之触", translated[0]["html"])
        self.assertEqual(translated[1]["text"], "瞄准射击")

    def test_wowhead_journal_translates_complete_inline_descriptions(self):
        source = (
            '<p><span><b><img src="https://wow.zamimg.com/images/wow/icons/small/inv_a.jpg"/>'
            '<a href="https://www.wowhead.com/ptr-2/spell=1310225" target="_blank" data-entry="a">'
            'Crystalline Impact</a></b></span>: The Azerite crystal inflicts '
            '<!--pts1:0:0:1310225-->528921<!-- --> Fire damage upon impact.</p>'
            '<p>Firing a <a href="/spell=1308577">Colossal Titanshell</a> inflicts '
            '<!--pts1:0:0:1308577-->660813<!-- --> Arcane damage every 0.5 sec and increases damage taken by '
            '<!--pts2:0:0:1308577-->5<!-- -->% for 20 sec.</p>'
            '<p>Shield of Many reduces damage taken by <!--pts2:0:0:1328249-->99<!-- -->% for '
            '<!--difficulty:14--><!--difficulty--><!--difficulty:15-->20 sec<!--difficulty-->.</p>'
            '<p>Writhing Madness calls <!--singular:Guardian:Guardians-->Guardians<!--singular-->. '
            '<!--difficulty:14-->10 sec<!--difficulty--> <!--difficulty:15--><!--difficulty-->'
            '<!--difficulty:16--><!--pts1:0:0:1305273-->20<!-- --> sec<!--difficulty--></p>'
            '<p>Lens Flare hits enemies within 8yd for 264461 Arcane damage. Cast '
            '<a href="https://www.wowhead.com/ptr-2/spell=1308551/crystalline-sling"></a>.</p>'
        )
        answers = [
            '⟦TAG_1⟧⟦TAG_2⟧⟦ATOM_3⟧⟦TAG_4⟧晶体冲击⟦/TAG_4⟧⟦/TAG_2⟧⟦/TAG_1⟧：'
            '艾泽里特晶体在撞击时造成528,921点火焰伤害。',
            '发射⟦TAG_1⟧巨型泰坦炮弹⟦/TAG_1⟧后，每0.5秒造成660813点奥术伤害，'
            '使目标受到的伤害提高5%，持续20秒。',
            '众生之盾使受到的伤害降低99%，持续20秒。',
            '扭曲疯狂召唤守护者。10秒 / 20秒',
            '透镜耀斑对8码内的敌人造成264461点奥术伤害。施放⟦TAG_1⟧晶体投掷⟦/TAG_1⟧。',
        ]
        engine = FakeEngine([json.dumps(answers, ensure_ascii=False)])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        block, = service.translate_content_blocks([{"type": "html", "html": source}])
        sent = json.loads(engine.prompts[0][0].split('输入JSON：\n')[1])
        self.assertEqual(len(sent), 5)
        self.assertEqual(len(engine.prompts), 1)
        self.assertIn('660813 Arcane damage every 0.5 sec', sent[1])
        self.assertIn('5% for 20 sec', sent[1])
        self.assertIn('99% for 20 sec', sent[2])
        self.assertIn('calls Guardians', sent[3])
        self.assertRegex(sent[3], r'10 sec\s*/\s*20 sec')
        self.assertIn('⟦TAG_1⟧Crystalline Sling⟦/TAG_1⟧', sent[4])
        soup = BeautifulSoup(block['html'], 'html.parser')
        self.assertEqual(block['original_html'], source)
        self.assertNotIn('<!--', block['html'])
        self.assertEqual(soup.a['target'], '_blank')
        self.assertEqual(soup.a['data-entry'], 'a')
        self.assertEqual(soup.a['href'], 'https://www.wowhead.com/ptr-2/spell=1310225')
        self.assertEqual(soup.img['src'], 'https://wow.zamimg.com/images/wow/icons/small/inv_a.jpg')
        self.assertEqual(soup.find_all('a')[-1].get_text(), '晶体投掷')
        self.assertIn('528,921点', soup.p.get_text())
        self.assertIn('每0.5秒造成660813点奥术伤害', soup.find_all('p')[1].get_text())
        self.assertIn('99%，持续20秒', soup.find_all('p')[2].get_text())

    def test_wowhead_wrong_numbers_units_and_nesting_retry_without_losing_valid_items(self):
        source = (
            '<p>Damage changes from <del>10%</del> to <ins>15%</ins> at 8 yards.</p>'
            '<p>Deals 264461 Fire damage every 2 seconds for 20 seconds.</p>'
            '<p><span><b>Ready</b></span></p>'
            '<p>Increases damage dealt by 99% and damage taken by 10%.</p>'
            '<p>Outside</p>'
        )
        ok_diff = '8码处伤害由⟦TAG_1⟧10%⟦/TAG_1⟧变更为⟦TAG_2⟧15%⟦/TAG_2⟧。'
        ok_timer = '每2秒造成264,461点火焰伤害，持续20秒。'
        ok_markup = '⟦TAG_1⟧⟦TAG_2⟧就绪⟦/TAG_2⟧⟦/TAG_1⟧'
        ok_damage = '受到的伤害提高10%，造成的伤害提高99%。'
        engine = FakeEngine([json.dumps(row, ensure_ascii=False) for row in [
            [ok_diff.replace('10%', '15%').replace('15%⟦/TAG_2', '10%⟦/TAG_2'),
             '持续2秒，每20秒造成264461点火焰伤害。',
             '⟦TAG_1⟧⟦TAG_2⟧就绪⟦/TAG_1⟧⟦/TAG_2⟧',
             '受到的伤害提高99%，造成的伤害提高10%。', '外部'],
            [ok_diff.replace('8码', '8秒'), ok_timer.replace('264,461', '264,462'),
             ok_markup + '⟦ATOM_9⟧', ok_damage],
            [ok_diff, ok_timer, ok_markup],
        ]])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        block, = service.translate_content_blocks([{'type': 'html', 'html': source}])
        doc = BeautifulSoup(block['html'], 'html.parser')
        self.assertEqual(doc.find('del').get_text(), '10%')
        self.assertEqual(doc.find('ins').get_text(), '15%')
        self.assertEqual(doc.p.get_text(), '8码处伤害由10%变更为15%。')
        self.assertEqual(doc.find_all('p')[1].get_text(), ok_timer)
        self.assertEqual(doc.select_one('span b').get_text(), '就绪')
        self.assertEqual(doc.find_all('p')[3].get_text(), ok_damage)
        self.assertEqual(doc.find_all('p')[4].get_text(), '外部')
        self.assertEqual([len(json.loads(prompt.split('输入JSON：\n')[1])) for prompt, _ in engine.prompts], [5, 4, 3])

    def test_wowhead_nested_markup_uses_validated_text_fallback(self):
        source = (
            '<p><span><b><a href="/spell=1">Arcane Shot</a></b></span> inflicts '
            '<!--pts1:0:0:1310225-->528921<!-- --> Fire damage every 2 sec for 20 sec.</p>'
        )
        engine = FakeEngine([
            json.dumps(['造成528921点火焰伤害，每2秒一次，持续20秒。']),
            json.dumps(['造成528921点火焰伤害，每2秒一次，持续20秒。']),
            json.dumps(['造成528921点火焰伤害，每2秒一次，持续20秒。']),
            json.dumps(['造成528921点火焰伤害，每2秒一次，持续20秒。']),
            json.dumps(['奥术射击', '造成5289点火焰伤害，每2秒一次，持续20秒。']),
            json.dumps(['造成528921点火焰伤害，每2秒一次，持续20秒。']),
        ])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        block, = service.translate_content_blocks([{'type': 'html', 'html': source}])
        self.assertEqual(len(engine.prompts), 6)
        self.assertTrue(engine.prompts[3][0].startswith('重译整个句子'))
        self.assertEqual(block['original_html'], source)
        document = BeautifulSoup(block['html'], 'html.parser')
        self.assertEqual(document.select_one('span b a')['href'], '/spell=1')
        self.assertEqual(document.p.get_text(), '奥术射击 造成528921点火焰伤害，每2秒一次，持续20秒。')

    def test_wowhead_failed_diff_fragment_keeps_the_entire_sentence_until_recovered(self):
        source = '<p>Damage changes. <del>Deals 10% damage.</del><ins>Deals 15% damage.</ins></p>'
        for last, expected in (('Deals 15% damage.', ('Damage changes. ', 'Deals 10% damage.', 'Deals 15% damage.')),
                               ('造成15%伤害。', ('伤害有变动。 ', '造成10%伤害。', '造成15%伤害。'))):
            with self.subTest(last=last):
                engine = FakeEngine([json.dumps(['伤害改变。'])] * 4 + [
                    json.dumps(['伤害有变动。', '造成10%伤害。', '造成15% damage.']),
                    json.dumps(['Deals 15% damage.']), json.dumps(['造成16%伤害。']), json.dumps([last]),
                ])
                service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
                block, = service.translate_content_blocks([{'type': 'html', 'html': source}])
                soup = BeautifulSoup(block['html'], 'html.parser')
                self.assertEqual((str(soup.p.contents[0]), soup.find('del').text, soup.ins.text), expected)
                self.assertTrue(engine.prompts[-1][0].startswith('完整翻译这段文字'))

    def test_html_translation_requeues_significant_english_residue(self):
        service = ArticleTranslationService(engine=FakeEngine(), glossary=WowNewsGlossary.empty())
        source = [{'type': 'html', 'html': '<p>' + 'The effect is changed. ' * 35 + '</p>'}]
        mixed = [{'type': 'html', 'html': '<p>' + '技能效果' * 70 + 'increased ' * 22 + '</p>'}]
        self.assertTrue(service._needs_content_blocks_translation(source, mixed))

    def test_wowhead_normalizes_gatherer_names_highlights_and_bbcode(self):
        source = (
            '<script>WH.Gatherer.addData(6, 2, {"1308551":{"name_enus":"Crystalline Sling"}});</script>'
            '<div class="news-post-content"><noscript>'
            '<ul>\'<li><span style="color:#FFFFFF;font-weight:bold">Umbral Formation</span> '
            '<a href="https://www.wowhead.com/ptr-2/spell=1308551/incorrect-slug"></a>'
            '<a href="https://www.wowhead.com/item=2/helm-of-the-deep"></a></li></ul>'
            '<p>[icon name=spell_shadow_test] [model npc=101003 img=x] [video=embed id=1] '
            '[span class="fa fa-check"][/span] [span class="normal"]Choice[/span] [item-set=29]</p>'
            '<p>Keep <span class="wh-unsupported-token"><span class="wh-unsupported-token">'
            '[unknown=9]</span></span> clean.</p>'
            '<p><!--difficulty:14-->10 sec<!--difficulty--><!--difficulty:15-->15 sec<!--difficulty-->'
            '<!--difficulty:16-->20 sec<!--difficulty--></p>'
            '<div><!--difficulty:16--><p class="ej-difficult">Mythic</p>A text<br/>Tail<!--difficulty--></div>'
            '</noscript></div>'
        )
        block, = extract_structured_article(source, source='wowhead', base_url='https://www.wowhead.com/')
        doc = BeautifulSoup(block['html'], 'html.parser')
        self.assertEqual(doc.select_one('.wh-highlight')['style'], 'font-weight:bold')
        self.assertEqual(doc.ul.get_text(strip=True), 'Umbral FormationCrystalline SlingHelm of the Deep')
        self.assertEqual(doc.select_one('img.wh-inline-icon')['src'],
                         'https://wow.zamimg.com/images/wow/icons/small/spell_shadow_test.jpg')
        self.assertEqual(doc.select_one('a[data-wh-entity="item-set"]')['href'], 'https://www.wowhead.com/item-set=29')
        self.assertEqual(len(doc.select('.wh-unsupported-token')), 1)
        self.assertEqual(doc.select_one('.wh-inline-symbol').get_text(), '✓')
        self.assertIn('10 sec / 15 sec / 20 sec', doc.get_text())
        self.assertEqual(doc.select_one('p.ej-difficult').get_text(), 'Mythic')
        self.assertIn('A text<br/>Tail', block['html'])
        self.assertEqual(normalize_wowhead_html_fragment(block['html']), block['html'])

        class InspectingEngine(FakeEngine):
            def send_message(self, prompt, *, max_tokens):
                self.prompts.append((prompt, max_tokens))
                items = json.loads(prompt.split('输入JSON：\n')[1])
                return json.dumps([item.replace('Keep', '保持').replace('clean.', '清晰。') for item in items])

        engine = InspectingEngine()
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        rendered, = service.translate_content_blocks([block])
        for prompt, _ in engine.prompts:
            payload = prompt.split('输入JSON：\n')[1]
            for raw in ('[unknown=', '[model ', '[video=', '[span ', '[icon '):
                self.assertNotIn(raw, payload)
        self.assertIn('保持', rendered['html'])
        self.assertIn('[unknown=9]', rendered['html'])

    def test_translate_content_blocks_keeps_html_nodes_aligned_when_one_translation_fails(self):
        class MissingWorldcoreEngine(FakeEngine):
            def send_message(self, prompt, *, max_tokens):
                self.prompts.append((prompt, max_tokens))
                batch = json.loads(prompt.split("输入JSON：\n", 1)[1])
                translations = {
                    "Full Summary": "完整摘要",
                    "Story twist.": "剧情转折",
                    "⟦TAG_1⟧Transmog⟦/TAG_1⟧": "⟦TAG_1⟧幻化⟦/TAG_1⟧",
                    "Armor identity.": "护甲定位",
                }
                return json.dumps([
                    "世界之核" if "WOWTERM" in text else translations[text]
                    for text in batch
                ], ensure_ascii=False)

        glossary = WowNewsGlossary.from_pairs([("The Worldcore", "世界之核")])
        svc = ArticleTranslationService(
            engine=MissingWorldcoreEngine(),
            glossary=glossary,
            sleep_func=lambda _: None,
        )
        blocks = [{
            "type": "html",
            "html": (
                "<h2>Full Summary</h2>"
                "<strong>The Worldcore</strong><ul><li>Story twist.</li></ul>"
                "<strong>Transmog</strong><ul><li>Armor identity.</li></ul>"
            ),
        }]

        translated = svc.translate_content_blocks(blocks)
        soup = BeautifulSoup(translated[0]["html"], "html.parser")

        self.assertEqual(soup.find("strong").get_text(strip=True), "The Worldcore")
        self.assertEqual(soup.find("li").get_text(strip=True), "剧情转折")
        self.assertEqual(soup.find_all("strong")[1].get_text(strip=True), "幻化")
        self.assertEqual(soup.find_all("li")[1].get_text(strip=True), "护甲定位")

    def test_translate_content_blocks_does_not_split_when_engine_is_unavailable(self):
        engine = FakeEngine([])
        svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)
        source_html = (
            "<h2>Full Summary</h2>"
            "<strong>The Worldcore</strong><ul><li>Story twist.</li></ul>"
            "<strong>Transmog</strong><ul><li>Armor identity.</li></ul>"
        )

        translated = svc.translate_content_blocks([{"type": "html", "html": source_html}])

        self.assertEqual(
            BeautifulSoup(translated[0]["html"], "html.parser").get_text("|", strip=True),
            BeautifulSoup(source_html, "html.parser").get_text("|", strip=True),
        )
        self.assertEqual(len(engine.prompts), 3)

    def test_translate_content_blocks_keeps_valid_items_from_partial_aligned_response(self):
        engine = FakeEngine([
            json.dumps(["完整摘要", "", "剧情转折", "⟦TAG_1⟧幻化⟦/TAG_1⟧", "护甲定位"], ensure_ascii=False),
        ])
        svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)
        source_html = (
            "<h2>Full Summary</h2>"
            "<strong>The Worldcore</strong><ul><li>Story twist.</li></ul>"
            "<strong>Transmog</strong><ul><li>Armor identity.</li></ul>"
        )

        translated = svc.translate_content_blocks([{"type": "html", "html": source_html}])
        soup = BeautifulSoup(translated[0]["html"], "html.parser")

        self.assertEqual(soup.find("h2").get_text(strip=True), "完整摘要")
        self.assertEqual(soup.find("strong").get_text(strip=True), "The Worldcore")
        self.assertEqual(soup.find("li").get_text(strip=True), "剧情转折")
        self.assertEqual(soup.find_all("strong")[1].get_text(strip=True), "幻化")
        self.assertEqual(soup.find_all("li")[1].get_text(strip=True), "护甲定位")
        self.assertEqual(len(engine.prompts), 3)

    def test_translate_content_blocks_preserves_structure(self):
        blocks = [
            {"type": "heading", "text": "Classes", "level": 2},
            {"type": "list_item", "text": "Demon Hunter changes.", "ordered": False},
            {"type": "image", "url": "https://example.com/a.png", "alt": "A"},
            {"type": "list_item", "text": "Warrior changes.", "ordered": False},
        ]
        svc = ArticleTranslationService(
            engine=FakeEngine([json.dumps(["职业", "恶魔猎手改动。", "战士改动。"], ensure_ascii=False)]),
            sleep_func=lambda _: None,
        )

        translated = svc.translate_content_blocks(blocks)

        self.assertEqual(len(translated), len(blocks))
        self.assertEqual(translated[0], {"type": "heading", "text": "职业", "level": 2, "original": "Classes"})
        self.assertEqual(translated[1]["text"], "恶魔猎手改动。")
        self.assertEqual(translated[1]["ordered"], False)
        self.assertEqual(translated[2], blocks[2])
        self.assertEqual(translated[3]["text"], "战士改动。")

    def test_translate_article_fields_uses_block_translation_for_content_blocks_cn(self):
        article = FakeArticle()
        article.title_cn = "已有标题"
        article.content = "Classes\nDemon Hunter changes.\nWarrior changes."
        article.content_blocks = dumps_blocks([
            {"type": "heading", "text": "Classes", "level": 2},
            {"type": "list_item", "text": "Demon Hunter changes.", "ordered": False},
            {"type": "image", "url": "https://example.com/a.png", "alt": "A"},
            {"type": "list_item", "text": "Warrior changes.", "ordered": False},
        ])
        engine = FakeEngine([
            json.dumps(["职业", "恶魔猎手改动。", "战士改动。"], ensure_ascii=False),
        ])
        svc = ArticleTranslationService(
            engine=engine,
            sleep_func=lambda _: None,
        )

        ok = svc.translate_article_fields(article, logger_prefix="test")
        translated_blocks = loads_blocks(article.content_blocks_cn)

        self.assertTrue(ok)
        self.assertEqual(len(engine.prompts), 1)
        self.assertEqual(len(translated_blocks), 4)
        self.assertEqual(translated_blocks[0]["text"], "职业")
        self.assertEqual(translated_blocks[1]["text"], "恶魔猎手改动。")
        self.assertEqual(translated_blocks[2]["type"], "image")
        self.assertEqual(translated_blocks[3]["text"], "战士改动。")
        self.assertEqual(
            json.loads(article.content_cn),
            [
                {"original": "Classes", "translated": "职业"},
                {"original": "Demon Hunter changes.", "translated": "恶魔猎手改动。"},
                {"original": "Warrior changes.", "translated": "战士改动。"},
            ],
        )
        self.assertEqual(article.saved_fields, [["content_cn", "content_blocks_cn"]])

    def test_standalone_set_prefix_implicit_interval_and_verbal_multiplier_pass_number_check(self):
        # 复现线上 #56300 与 #55942 的真实套装描述与倍数句式。
        two_set = (
            "⟦TAG_1⟧2-Set⟦/TAG_1⟧ - When you use Healing Stream Totem, summon a Shadow Conduit Totem "
            "nearby for 8 sec. Every 1 sec this totem siphons health."
        )
        four_set = (
            "⟦TAG_1⟧4-Set⟦/TAG_1⟧ - 400% of the healing done by Shadow Conduit Totem is accumulated, "
            "up to 150% of your total Health, spread among up to 5 allies."
        )
        doubles_sentence = (
            "Here are all the recent items discovered from the raids, including an item that doubles "
            "healing power after standing still for 5 seconds!"
        )
        self.assertTrue(has_matching_numbers(
            two_set, "⟦TAG_1⟧2件套⟦/TAG_1⟧ - 使用治疗之泉图腾时召唤暗影导管图腾，持续8秒。每秒吸取生命值。"
        ))
        self.assertTrue(has_matching_numbers(
            two_set, "⟦TAG_1⟧两件套⟦/TAG_1⟧ - 使用治疗之泉图腾时召唤暗影导管图腾，持续8秒。每1秒吸取生命值。"
        ))
        self.assertFalse(has_matching_numbers(
            two_set, "⟦TAG_1⟧2件套⟦/TAG_1⟧ - 持续1秒。每8秒吸取生命值。"
        ))
        self.assertTrue(has_matching_numbers(
            four_set, "⟦TAG_1⟧4件套⟦/TAG_1⟧ - 暗影导管图腾治疗量的400%会被储存，最高达到总生命值的150%，分摊给最多5名盟友。"
        ))
        self.assertTrue(has_matching_numbers(
            four_set, "⟦TAG_1⟧四件套⟦/TAG_1⟧ - 暗影导管图腾治疗量的400%会被储存，最高达到总生命值的150%，分摊给最多5名盟友。"
        ))
        self.assertFalse(has_matching_numbers(
            four_set, "⟦TAG_1⟧2件套⟦/TAG_1⟧ - 暗影导管图腾治疗量的400%会被储存，最高达到总生命值的150%，分摊给最多5名盟友。"
        ))
        self.assertTrue(has_matching_numbers(
            doubles_sentence, "以下是最新发现的团本物品，包括一件站立不动5秒后使治疗效果提升至2倍的物品！"
        ))
        self.assertTrue(has_matching_numbers(
            doubles_sentence, "以下是最新发现的团本物品，包括一件站立不动5秒后使治疗效果翻倍的物品！"
        ))
        self.assertFalse(has_matching_numbers(
            doubles_sentence, "以下是最新发现的团本物品，包括一件站立不动5秒后使治疗效果提升至3倍的物品！"
        ))
        # DPS -> 每秒伤害不应误触发隐式 1 秒间隔匹配。
        self.assertTrue(has_matching_numbers("Increases DPS by 5%.", "每秒伤害提高5%。"))

    def test_non_bluepost_title_rejects_untranslated_echo_and_flags_retranslation(self):
        glossary = WowNewsGlossary.from_trusted_pairs([
            ("Mage", "法师"),
            ("WoW: Forever", "《魔兽世界》：“无限”"),
        ])
        engine = FakeEngine([
            "Another ⟦WOWTERM_001⟧ Gold Farm Removed - Shaper's Terrace Hotfixed in ⟦WOWTERM_002⟧",
            "又一个⟦WOWTERM_001⟧刷金点被移除 - 塑形者露台在⟦WOWTERM_002⟧中被热修",
        ])
        svc = ArticleTranslationService(engine=engine, glossary=glossary, sleep_func=lambda _: None)
        title = "[无限]Another Mage Gold Farm Removed - Shaper's Terrace Hotfixed in WoW: Forever"
        translated = svc.translate_title(title)
        self.assertEqual(translated, "[无限]又一个法师刷金点被移除 - 塑形者露台在《魔兽世界》：“无限”中被热修")
        self.assertEqual(len(engine.prompts), 2)

        article = FakeArticle()
        article.source = "wowhead"
        article.title = title
        article.title_cn = "[无限]Another 法师 Gold Farm Removed - Shaper's Terrace Hotfixed in 《魔兽世界》：“无限”"
        article.content = ""
        self.assertTrue(svc.needs_translation(article))
        article.title_cn = translated
        self.assertFalse(svc.needs_translation(article))

    def test_parallel_batch_translation_uses_isolated_workers_and_preserves_order(self):
        class ForkableEngine:
            name = "forkable"
            last_error = ""
            supports_parallel_workers = True

            def __init__(self, shared_log=None):
                self.shared_log = shared_log if shared_log is not None else []
                self.worker_id = id(self)

            def available(self):
                return True

            def fork_for_worker(self):
                return ForkableEngine(shared_log=self.shared_log)

            def send_message(self, prompt, *, max_tokens):
                items = json.loads(prompt.split("输入JSON：\n", 1)[1])
                self.shared_log.append((self.worker_id, len(items)))
                return json.dumps([f"译文-{item}" for item in items], ensure_ascii=False)

        log = []
        engine = ForkableEngine(shared_log=log)
        svc = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None, max_concurrency=3)
        blocks = [{"type": "paragraph", "text": f"Paragraph number {i} for batch test."} for i in range(25)]
        translated = svc.translate_content_blocks(blocks)
        self.assertEqual(len(translated), 25)
        self.assertEqual([b["text"] for b in translated], [f"译文-Paragraph number {i} for batch test." for i in range(25)])
        self.assertEqual(len(log), 3)
        self.assertTrue(all(worker_id != id(engine) for worker_id, _ in log))

    def test_midnight_dungeon_article_restores_active_mdt_names(self):
        article = FakeArticle()
        article.title = "Midnight Season 2 Dungeon Test"
        article.title_cn = "已有标题"
        article.content = "Ruby Life Pools: Melidrussa Chillworn and Kokia Blazehoof."
        article.content_blocks = dumps_blocks([
            {"type": "paragraph", "text": "Ruby Life Pools: Melidrussa Chillworn and Kokia Blazehoof."},
        ])
        mdt_glossary = WowNewsGlossary.from_pairs([
            ("Ruby Life Pools", "红玉新生法池"),
            ("Melidrussa Chillworn", "梅莉杜莎·寒妆"),
            ("Kokia Blazehoof", "柯姬雅·焰蹄"),
        ])
        svc = ArticleTranslationService(
            engine=FakeEngine([
                json.dumps(["⟦WOWTERM_001⟧：⟦WOWTERM_002⟧与⟦WOWTERM_003⟧。"], ensure_ascii=False),
                json.dumps(["⟦WOWTERM_001⟧：⟦WOWTERM_002⟧与⟦WOWTERM_003⟧。"], ensure_ascii=False),
            ]),
            glossary=WowNewsGlossary.empty(),
            sleep_func=lambda _: None,
        )

        with patch.object(WowNewsGlossary, "from_active_mythic_dungeon_metadata", return_value=mdt_glossary):
            self.assertTrue(svc.translate_article_fields(article, logger_prefix="test"))

        self.assertIn("红玉新生法池：梅莉杜莎·寒妆与柯姬雅·焰蹄。", article.content_cn)
        self.assertEqual(loads_blocks(article.content_blocks_cn)[0]["text"], "红玉新生法池：梅莉杜莎·寒妆与柯姬雅·焰蹄。")

    def test_dungeon_glossary_no_longer_requires_midnight_literal(self):
        article = FakeArticle()
        article.title = "Ruby Life Pools Dungeon Test"
        article.content = "Melidrussa Chillworn uses Frost Overload."
        mdt_glossary = WowNewsGlossary.from_trusted_pairs([
            ("Ruby Life Pools", "红玉新生法池"),
            ("Melidrussa Chillworn", "梅莉杜莎·寒妆"),
            ("Frost Overload", "冰霜过载"),
        ])
        svc = ArticleTranslationService(
            engine=FakeEngine(),
            glossary=WowNewsGlossary.empty(),
            sleep_func=lambda _: None,
        )

        with patch.object(WowNewsGlossary, "from_active_mythic_dungeon_metadata", return_value=mdt_glossary) as loader:
            glossary = svc._glossary_for_article(article)

        protected = glossary.protect("Ruby Life Pools: Melidrussa Chillworn uses Frost Overload.")
        restored = glossary.restore(protected.text, protected.replacements)
        self.assertEqual(restored, "红玉新生法池: 梅莉杜莎·寒妆 uses 冰霜过载.")
        loader.assert_called_once_with(source_text="Ruby Life Pools Dungeon Test Melidrussa Chillworn uses Frost Overload.")

    def test_translate_article_fields_saves_title_when_content_translation_fails(self):
        article = FakeArticle()
        svc = ArticleTranslationService(
            engine=FakeEngine(["标题已翻译", Exception("content failed")]),
            sleep_func=lambda _: None,
        )

        ok = svc.translate_article_fields(article, logger_prefix="test")

        self.assertTrue(ok)
        self.assertEqual(article.title_cn, "标题已翻译")
        self.assertEqual(article.content_cn, "")
        self.assertEqual(article.saved_fields, [["title_cn"]])

    def test_build_translation_service_supports_injected_engine(self):
        engine = FakeEngine(["标题"])
        svc = build_translation_service(engine=engine, sleep_func=lambda _: None)

        self.assertIs(svc.engine, engine)
        self.assertEqual(svc.translate_title("Title"), "标题")

    def test_translate_article_fields_skips_mismatched_content_blocks(self):
        article = FakeArticle()
        article.title_cn = "已有标题"
        article.content_blocks = dumps_blocks([
            {"type": "paragraph", "text": "直播间 1351 人充电 个人资料 预约 收起 bilibili"},
        ])
        svc = ArticleTranslationService(
            engine=FakeEngine([json.dumps(["第一段", "第二段"], ensure_ascii=False)]),
            sleep_func=lambda _: None,
        )

        ok = svc.translate_article_fields(article, logger_prefix="test")

        self.assertTrue(ok)
        self.assertEqual(article.content_blocks_cn, "")
        self.assertEqual(article.saved_fields, [["content_cn"]])

    def test_fallback_engine_uses_codex_when_glm_returns_empty(self):
        glm = FakeEngine([""], available=True)
        glm.name = "glm"
        codex = FakeEngine(["兜底标题"], available=True)
        codex.name = "codex"
        engine = FallbackTranslationEngine([glm, codex])
        svc = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)

        self.assertEqual(svc.translate_title("Title"), "兜底标题")
        self.assertEqual(len(glm.prompts), 1)
        self.assertEqual(len(codex.prompts), 1)

    @patch("botend.services.article_translation_service.GLMClient")
    def test_glm_registry_builds_glm_engine(self, mock_glm_client):
        mock_glm_client.return_value.api_key = "fake"

        svc = build_translation_service(engine_name="glm", sleep_func=lambda _: None)

        self.assertIsInstance(svc.engine, GLMTranslationEngine)
        self.assertTrue(svc.available())

    @patch("botend.services.article_translation_service.GLMClient")
    def test_default_registry_builds_fallback_engine(self, mock_glm_client):
        mock_glm_client.return_value.available = True

        svc = build_translation_service(sleep_func=lambda _: None)

        self.assertIsInstance(svc.engine, FallbackTranslationEngine)
        self.assertTrue(svc.available())
        mock_glm_client.assert_called_once_with(scope="translation")


class WowNewsGlossaryDatabaseTests(TestCase):
    def test_current_spell_metadata_uses_only_active_snapshot_build(self):
        WowSpellSnapshotState.objects.create(
            branch="wow",
            locale="zhCN",
            snapshot_build="12.1.0-current",
        )
        WowSpellSnapshot.objects.create(
            branch="wow",
            locale="zhCN",
            spell_id=1001,
            name="Arcane Surge",
            name_zh="奥术涌动",
            snapshot_build="12.1.0-current",
        )
        WowSpellSnapshot.objects.create(
            branch="wow",
            locale="zhCN",
            spell_id=1002,
            name="Arcane Barrage",
            name_zh="奥术弹幕",
            snapshot_build="12.0.0-stale",
        )
        WowSpellSnapshot.objects.create(
            branch="wow",
            locale="zhCN",
            spell_id=1003,
            name="Blink",
            name_zh="闪现术",
            snapshot_build="12.1.0-current",
        )

        glossary = WowNewsGlossary.from_current_spell_metadata(
            "Arcane changes: Arcane Surge, Arcane Barrage, and Blink cooldown reduced."
        )
        protected = glossary.protect("Arcane Surge, Arcane Barrage, and Blink cooldown reduced.")
        restored = glossary.restore(protected.text, protected.replacements)

        self.assertEqual(restored, "奥术涌动, Arcane Barrage, and 闪现术 cooldown reduced.")

    def test_single_word_spell_requires_class_context(self):
        WowSpellSnapshotState.objects.create(
            branch="wow",
            locale="zhCN",
            snapshot_build="12.1.0-current",
        )
        WowSpellSnapshot.objects.create(
            branch="wow",
            locale="zhCN",
            spell_id=1004,
            name="Blink",
            name_zh="闪现术",
            snapshot_build="12.1.0-current",
        )

        glossary = WowNewsGlossary.from_current_spell_metadata(
            "Movement updates include Blink."
        )

        self.assertEqual(glossary.protect("Blink").text, "Blink")

    def test_common_spell_homonyms_stay_ordinary_outside_skill_uses(self):
        WowSpellSnapshotState.objects.create(branch='wow', locale='zhCN', snapshot_build='current')
        rows = (
            ('Feedback', '反噬'), ('Blizzard', '暴风雪'), ('Mail', '锁甲'),
            ('Play', '嬉戏'), ('Guide', '向导'), ('Gear', '齿轮'), ('Track', '轨道'),
            ('Blink', '闪现术'), ('Arcane Surge', '奥术涌动'),
        )
        for spell_id, (name, zh) in enumerate(rows, 100):
            WowSpellSnapshot.objects.create(branch='wow', locale='zhCN', snapshot_build='current',
                                            spell_id=spell_id, name=name, name_zh=zh)
        examples = (
            ('Feedback: your feedback matters. Blizzard confirmed the schedule.', None),
            ('Accept Mail. Play the game. Gear Guide. Track the event.', None),
            ('Battle.net Balance. Shadow damage.', None),
            ('Blizzard damage increased.', '暴风雪 damage increased.'),
            ('Blink cooldown reduced. Arcane Surge damage increased.', '闪现术 cooldown reduced. 奥术涌动 damage increased.'),
            ('Reset the cooldown of Blink; Blink’s duration increased.', 'Reset the cooldown of 闪现术; 闪现术’s duration increased.'),
            ('Blink and blink cooldown messages.', None),
        )
        source = 'MAGE\nFrost\nArcane\n' + '\n'.join(original for original, _ in examples)
        glossary = WowNewsGlossary.prioritized(
            WowNewsGlossary.from_builtin_terms(), WowNewsGlossary.from_current_spell_metadata(source),
        )
        for original, expected in examples:
            with self.subTest(original=original):
                protected = glossary.protect(original)
                self.assertEqual(glossary.restore(protected.text, protected.replacements), expected or original)

    def test_ptr_spell_aliases_prefer_stateless_wowxptr_and_respect_retail_route(self):
        for branch, build, zh in (
            ('wowxptr', '12.2.0.71269', '新版奥术涌动'), ('wowt', 'legacy', '旧测试技能'),
            ('wow', 'live', '正式服奥术涌动'),
        ):
            WowSpellSnapshot.objects.create(branch=branch, locale='zhCN', snapshot_build=build,
                                            spell_id=2, name='Arcane Surge', name_zh=zh)
        WowSpellSnapshotState.objects.create(branch='wowt', locale='zhCN', snapshot_build='legacy')
        WowSpellSnapshotState.objects.create(branch='wow', locale='zhCN', snapshot_build='live')
        for branch, expected in (('ptr', '新版奥术涌动'), ('retail', '正式服奥术涌动')):
            with self.subTest(branch=branch):
                text = 'PTR: Arcane Surge changes'
                glossary = WowNewsGlossary.from_current_spell_metadata(text, branch=branch)
                result = glossary.protect(text)
                self.assertEqual(glossary.restore(result.text, result.replacements), f'PTR: {expected} changes')

    def test_dungeon_entities_are_scoped_to_dungeon_mentioned_in_article(self):
        version = MythicDungeonDataVersion.objects.create(
            key="glossary-test",
            label="术语测试",
            is_active=True,
        )
        matched_dungeon = MythicDungeon.objects.create(
            data_version=version,
            key="test-depths",
            name="Test Depths",
            name_zh="测试深渊",
        )
        matched_enemy = MythicDungeonEnemy.objects.create(
            dungeon=matched_dungeon,
            key="stoneguard",
            name="Stoneguard",
            name_zh="石卫",
        )
        MythicDungeonFloor.objects.create(
            dungeon=matched_dungeon,
            key="lower-depths",
            floor_index=1,
            name="Lower Depths",
            name_zh="深渊下层",
        )
        MythicDungeonAbility.objects.create(
            enemy=matched_enemy,
            spell_id=2001,
            name="Crushing Blow",
            name_zh="碾压猛击",
        )
        other_dungeon = MythicDungeon.objects.create(
            data_version=version,
            key="other-halls",
            name="Other Halls",
            name_zh="其他大厅",
        )
        MythicDungeonEnemy.objects.create(
            dungeon=other_dungeon,
            key="watcher",
            name="Watcher",
            name_zh="监视者",
        )

        glossary = WowNewsGlossary.from_active_mythic_dungeon_metadata(
            source_text="Test Depths: Stoneguard uses Crushing Blow in Lower Depths. Watcher waits."
        )
        protected = glossary.protect(
            "Test Depths: Stoneguard uses Crushing Blow in Lower Depths. Watcher waits."
        )
        restored = glossary.restore(protected.text, protected.replacements)

        self.assertEqual(restored, "测试深渊: 石卫 uses 碾压猛击 in 深渊下层. Watcher waits.")

    def test_dungeon_glossary_matches_source_punctuation_and_plural_aliases(self):
        version = MythicDungeonDataVersion.objects.create(
            key="alias-test",
            label="别名测试",
            is_active=True,
        )
        dungeon = MythicDungeon.objects.create(
            data_version=version,
            key="magisters-terrace",
            name="Magisters Terrace",
            name_zh="魔导师平台",
        )
        MythicDungeonEnemy.objects.create(
            dungeon=dungeon,
            key="murojin",
            name="Muro'jin",
            name_zh="姆罗金",
        )
        MythicDungeonEnemy.objects.create(
            dungeon=dungeon,
            key="bound-defender",
            name="Bound Defender",
            name_zh="被缚的防御者",
        )

        source = "Magister's Terrace and Magisters’ Terrace: Muro’jin faces Bound Defenders."
        glossary = WowNewsGlossary.from_active_mythic_dungeon_metadata(source)
        protected = glossary.protect(source)
        restored = glossary.restore(protected.text, protected.replacements)

        self.assertEqual(
            restored,
            "魔导师平台 and 魔导师平台: 姆罗金 faces 被缚的防御者.",
        )

    def test_current_item_metadata_reuses_multiword_item_snapshot(self):
        WowItemSnapshot.objects.create(
            item_id=3001,
            name="Crown of the Cosmos",
            name_zh="宇宙之冠",
        )

        glossary = WowNewsGlossary.from_current_item_metadata(
            "Crown of the Cosmos receives a new effect."
        )
        protected = glossary.protect("Crown of the Cosmos receives a new effect.")
        restored = glossary.restore(protected.text, protected.replacements)

        self.assertEqual(restored, "宇宙之冠 receives a new effect.")



_FABLED_EFFECT_TABLE = (
    '<table><tr><td>Fabled Stat</td><td>Effect</td></tr>'
    '<tr><td><a href="/spell=1328807/chronosurge">Chronosurge</a></td>'
    '<td><a href="/spell=1328807/chronosurge">Chronosurge</a><br>'
    '<em>*Stat provided scales with Item level.</em></td></tr></table>'
)


class RetranslatePortalArticleTests(TestCase):
    def test_bluepost_rechecks_unverified_old_spell_label_through_command(self):
        build = '12.2.0.71371'
        WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', build=build)
        WowSpellSnapshotState.objects.create(branch='wowxptr', locale='zhCN', snapshot_build=build)
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', snapshot_build='12.2.0.71330',
            spell_id=44425, name='Arcane Barrage', name_zh='旧奥术译名')
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', snapshot_build=build,
            spell_id=5143, name='Arcane Missiles', name_zh='奥术飞弹')
        barrage = 'https://www.wowhead.com/ptr-2/spell=44425/arcane-barrage'
        missiles = 'https://www.wowhead.com/ptr-2/spell=5143/arcane-missiles'
        original = (f'<p><a href="{barrage}" target="_blank">Arcane Barrage</a> damage increased by 10%.</p>'
                    f'<p><a href="{missiles}">Arcane Missiles</a> damage increased by 20%.</p>')
        verified = f'<p><a href="{missiles}">奥术飞弹</a>的伤害提高了20%。</p>'
        prior = f'<p><a href="{barrage}" target="_blank">奥术飞弹</a>伤害提高了10%。</p>' + verified
        article = WowArticle.objects.create(source='blizzard_tracker', title='PTR Development Notes',
            content_blocks=dumps_blocks([{'type': 'html', 'html': original}]),
            content_blocks_cn=dumps_blocks([{'type': 'html', 'html': prior, 'original_html': original}]))
        good = json.dumps(['⟦TAG_1⟧奥术弹幕⟦/TAG_1⟧伤害提高了10%。'])
        engine = FakeEngine(responses=[json.dumps(['奥术弹幕伤害提高了10%。']),
            good.replace('10%', '11%'), good])
        service = ArticleTranslationService(engine=engine, sleep_func=lambda _: None)
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService',
                   return_value=service), patch('botend.services.news_talent_scope.current_ptr_news_names', return_value=()):
            out = io.StringIO()
            call_command('retranslate_portal_article', '--ids', str(article.pk), '--dry-run', stdout=out)
            self.assertIn('保留旧译 1 段，新增 1 段', out.getvalue())
            self.assertEqual(len(engine.prompts), 3)
            for prompt, _ in engine.prompts:
                self.assertEqual(json.loads(prompt.rsplit('输入JSON：\n', 1)[1]),
                                 ['⟦TAG_1⟧Arcane Barrage⟦/TAG_1⟧ damage increased by 10%.'])
            saved = article.content_blocks_cn
            article.refresh_from_db()
            self.assertEqual(article.content_blocks_cn, saved)
            engine.responses = [good]
            call_command('retranslate_portal_article', '--ids', str(article.pk), stdout=io.StringIO())
        article.refresh_from_db()
        doc = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual((doc.a['href'], doc.a['target'], doc.a.string), (barrage, '_blank', '奥术弹幕'))
        self.assertEqual(str(doc.find_all('p')[1]), verified)
        text = json.loads(article.content_cn)[0]['translated'].replace('\n', '')
        self.assertIn('奥术弹幕伤害提高了10%。', text)
        self.assertIn('奥术飞弹的伤害提高了20%。', text)

    def test_bluepost_retranslation_keeps_valid_linked_segment_and_diagnoses_rejected_number(self):
        first = '<p><a href="/details" data-original="fixture">Read the guide</a> for Season 3 set bonuses.</p>'
        missing = '<p>The 2-piece set bonus increases damage by 4%.</p>'
        prior = ('<p><a href="/details" data-original="fixture">阅读指南</a>，查看第3赛季套装加成。</p>'
                 + missing)
        article = WowArticle.objects.create(
            source='blizzard_tracker', title='PTR Development Notes', title_cn='测试服开发笔记',
            content_blocks=dumps_blocks([{'type': 'html', 'html': first + missing}]),
            content_blocks_cn=dumps_blocks([{'type': 'html', 'html': prior, 'original_html': first + missing}]),
        )
        original = article.content_blocks_cn
        bad_value = json.dumps(['四件套使伤害提高4%。'])
        engine = FakeEngine(responses=[bad_value] * 3)
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        options = {'ids': str(article.pk), 'dry_run': True}
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService',
                   return_value=service):
            with self.assertRaisesMessage(CommandError, '第 1 块第 2 段数值或单位校验失败'):
                call_command('retranslate_portal_article', **options)
            self.assertEqual(len(engine.prompts), 3)
            for prompt, _ in engine.prompts:
                self.assertEqual(json.loads(prompt.rsplit('输入JSON：\n', 1)[1]),
                                 ['The 2-piece set bonus increases damage by 4%.'])
            engine.responses = [json.dumps(['两件套使伤害提高4%。'])]
            stdout = io.StringIO()
            call_command('retranslate_portal_article', stdout=stdout, **options)
            self.assertIn('保留旧译 1 段，新增 1 段', stdout.getvalue())
            article.refresh_from_db()
            self.assertEqual(article.content_blocks_cn, original)
            engine.responses = [json.dumps(['两件套使伤害提高4%。'])]
            call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
        article.refresh_from_db()
        doc = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual((doc.a.string, doc.a['href'], doc.a['data-original']), ('阅读指南', '/details', 'fixture'))
        self.assertIn('两件套使伤害提高4%', json.loads(article.content_cn)[0]['translated'])

    def test_bluepost_command_reuses_verified_counts_and_rechecks_bad_terms_and_missing_ratio(self):
        sections = [
            ("Unity Within now causes the August Celestials to assist you at 100% effectiveness (was 200%).",
             "众神聚心现在会让八月诸天神以100%的效果协助你（原为200%）。"),
            ("You gain 5 combo points (4 from the talent, one from Ruthlessness).",
             "你获得5个连击点（天赋提供4个，无情提供1个）。"),
            ("Brutal Vitality adds 12% of damage dealt to Ignore Pain (was 10%).",
             "野蛮活力使造成的伤害的12%加入无视苦痛（原为10%）。"),
            ('Please submit feedback: <a href="/thread/9">Feedback: Midnight Season 3 Dungeon Testing December 3rd</a>',
             '请提交反噬：<a href="/thread/9">反噬：至暗之夜第三赛季地下城测试，12月3日</a>'),
            ("4-Set Bonus: 100% of the healing is accumulated. Nature’s Swiftness releases it to up to 5 allies.",
             "4件套加成：治疗量会累积，自然迅捷会将其释放给最多5个盟友。"),
        ]
        source, prior = ("".join(f'<p>{row[index]}</p>' for row in sections) for index in (0, 1))
        blocks = dumps_blocks([{'type': 'html', 'html': source}])
        old_translation = dumps_blocks([{'type': 'html', 'html': prior, 'original_html': source}])
        article = WowArticle.objects.create(source='blizzard_tracker', title='PTR Development Notes',
                                             content_blocks=blocks, content_blocks_cn=old_translation)
        feedback = ('请提交⟦WOWTERM_001⟧：⟦TAG_1⟧⟦WOWTERM_001⟧：'
                    '至暗之夜第三赛季地下城测试，12月3日⟦/TAG_1⟧')
        monk = '众神聚心现在会让⟦WOWTERM_001⟧以100%的效果协助你（原为200%）。'
        restoration = '4件套加成：100%的治疗量会累积，⟦WOWTERM_001⟧会将其释放给最多5个盟友。'

        class ReplyEngine(FakeEngine):
            invalid = 'term'

            def send_message(self, prompt, *, max_tokens):
                items = json.loads(prompt.rsplit('输入JSON：\n', 1)[1])
                self.prompts.append(items)
                values = []
                for item in items:
                    if item.startswith('Unity Within'):
                        values.append(monk)
                    elif item.startswith('Please submit'):
                        values.append(feedback)
                    elif item.startswith('4-Set Bonus'):
                        if self.invalid == 'term':
                            values.append(restoration.replace('⟦WOWTERM_001⟧', '自然迅捷'))
                        elif self.invalid == 'number':
                            values.append(restoration.replace('100%', ''))
                        else:
                            values.append(restoration)
                return json.dumps(values)

        engine = ReplyEngine()
        glossary = WowNewsGlossary.prioritized(
            WowNewsGlossary.from_builtin_terms(),
            WowNewsGlossary.from_trusted_pairs([('Nature’s Swiftness', '自然迅捷')]),
        )
        service = ArticleTranslationService(engine=engine, glossary=glossary, sleep_func=lambda _: None)
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService', return_value=service):
            with self.assertRaisesMessage(CommandError, '第 1 块第 5 段术语占位符校验失败'):
                call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
            engine.invalid = 'number'
            with self.assertRaisesMessage(CommandError, '第 1 块第 5 段数值或单位校验失败'):
                call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
            article.refresh_from_db()
            self.assertEqual(article.content_blocks_cn, old_translation)
            engine.invalid = False
            preview = io.StringIO()
            call_command('retranslate_portal_article', ids=str(article.pk), dry_run=True, stdout=preview)
            self.assertIn('保留旧译 2 段，新增 3 段', preview.getvalue())
            article.refresh_from_db()
            self.assertEqual(article.content_blocks_cn, old_translation)
            call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
        article.refresh_from_db()
        translated = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual(translated.a['href'], '/thread/9')
        self.assertEqual(translated.a.string, '反馈：至暗之夜第三赛季地下城测试，12月3日')
        self.assertEqual([p.string for p in translated.find_all('p')[1:3]], [row[1] for row in sections[1:3]])
        rendered_plain = json.loads(article.content_cn)[0]['translated']
        self.assertIn('至尊天神以100%', rendered_plain)
        self.assertIn('100%的治疗量', rendered_plain)
        self.assertNotIn('反噬', rendered_plain)
        self.assertFalse(any('You gain' in item or 'Brutal Vitality' in item
                             for batch in engine.prompts for item in batch))

    def test_bluepost_command_keeps_damage_roles_and_accepts_joined_months(self):
        source = ('<p>Damage taken (10% reduction) and damage dealt (20% increase).</p>'
                  '<p>Testing continues in August and September.</p>')
        article = WowArticle.objects.create(source='blizzard_tracker', title='Development Notes',
                                             content_blocks=dumps_blocks([{'type': 'html', 'html': source}]))
        months = '测试将在8月和9月继续。'
        swapped = '受到的伤害降低20%，造成的伤害提高10%。'
        correct = '受到的伤害（降低10%），造成的伤害（提高20%）。'
        engine = FakeEngine(responses=[json.dumps([swapped, months]), json.dumps([swapped]), json.dumps([swapped])])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService', return_value=service):
            with self.assertRaisesMessage(CommandError, '第 1 块第 1 段数值或单位校验失败'):
                call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
            article.refresh_from_db()
            self.assertFalse(article.content_blocks_cn)
            engine.responses = [json.dumps([correct, months])]
            call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
        article.refresh_from_db()
        translated = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual([p.get_text() for p in translated.find_all('p')], [correct, months])

    def test_bluepost_command_preserves_old_and_current_rates_and_grouped_month_year(self):
        source = ('<p>Damage taken (was 5%, now reduced by 10%), and damage dealt is increased by 20%.</p>'
                  '<p>Testing continues in August and September 2026.</p>')
        article = WowArticle.objects.create(source='blizzard_tracker', title='Development Notes',
                                             content_blocks=dumps_blocks([{'type': 'html', 'html': source}]))
        months = '测试将在2026年8月和9月继续。'
        swapped = '受到的伤害（原为10%，现降低5%），造成的伤害提高20%。'
        correct = '受到的伤害（降低10%，原为5%），造成的伤害提高20%。'
        engine = FakeEngine(responses=[json.dumps([swapped, months]), json.dumps([swapped]), json.dumps([swapped])])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService', return_value=service):
            with self.assertRaisesMessage(CommandError, '第 1 块第 1 段数值或单位校验失败'):
                call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
            article.refresh_from_db()
            self.assertFalse(article.content_blocks_cn)
            engine.responses = [json.dumps([correct, months])]
            call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
        article.refresh_from_db()
        translated = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual([p.get_text() for p in translated.find_all('p')], [correct, months])

    def test_bluepost_command_accepts_directional_predecessor_and_bare_calendar_month(self):
        source = ('<p>Damage taken is reduced to 10% (down from 15%).</p>'
                  '<p>The event returns August.</p>')
        article = WowArticle.objects.create(source='blizzard_tracker', title='Development Notes',
                                             content_blocks=dumps_blocks([{'type': 'html', 'html': source}]))
        damage = '受到的伤害降至10%（原为15%）。'
        month = '该活动将于8月回归。'
        engine = FakeEngine(responses=[json.dumps([damage, month])])
        service = ArticleTranslationService(engine=engine, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService', return_value=service):
            call_command('retranslate_portal_article', ids=str(article.pk), stdout=io.StringIO())
        article.refresh_from_db()
        translated = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual([p.get_text() for p in translated.find_all('p')], [damage, month])

    def test_inline_tooltip_command_previews_saves_translates_and_serves_without_fetching(self):
        block = dumps_blocks([{"type": "html", "html": _FABLED_EFFECT_TABLE}])
        article = WowArticle.objects.create(source="wowhead", title="[PTR] Fabled Stats", title_cn="异闻属性",
                                            url="https://www.wowhead.com/news/fabled", content_blocks=block)
        remote = SimpleNamespace(status_code=200, json=lambda: {
            "name": "Chronosurge", "icon": "inv_belt_armor_waistoftime_d_01",
            "tooltip": "<b>Chronosurge</b><br>Level 90<br>Increases Haste by <!--pts1:0:0:1328807-->154<!-- --> for 6 sec.",
        })
        command = "retranslate_portal_article"
        args = [command, "--ids", str(article.pk)]
        output = io.StringIO()

        class TooltipEngine(FakeEngine):
            def send_message(self, prompt, *, max_tokens):
                items = json.loads(prompt.split("输入JSON：\n")[1])
                translations = {
                    "Fabled Stat": "异闻属性", "Effect": "效果", "Chronosurge": "时序涌动",
                    "Increases Haste by 154 for 6 sec.": "急速提高154，持续6秒。",
                    "*Stat provided scales with Item level.": "*属性随物品等级提升。",
                }
                return json.dumps([self.translate_item(item, translations) for item in items], ensure_ascii=False)

            @staticmethod
            def translate_item(item, translations):
                for source, translation in translations.items():
                    item = item.replace(source, translation)
                return item

        engine = ArticleTranslationService(engine=TooltipEngine(), glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        with TemporaryDirectory() as folder, override_settings(WOWHEAD_INLINE_TOOLTIP_CACHE_PATH=Path(folder) / "cache.json"):
            with patch("requests.get", return_value=remote) as get:
                call_command(*args, "--normalize-only", "--dry-run", stdout=output)
                get.assert_called_once_with("https://nether.wowhead.com/ptr-2/tooltip/spell/1328807?locale=enus",
                                            timeout=(4, 10), allow_redirects=False)
            self.assertIn("内嵌提示卡 1 处", output.getvalue())
            article.refresh_from_db()
            self.assertEqual(article.content_blocks, block)
            with patch("requests.get") as get, patch(
                    "botend.management.commands.retranslate_portal_article.ArticleTranslationService", return_value=engine,
            ), patch.object(engine, "_glossary_for_article", return_value=WowNewsGlossary.empty()):
                call_command(*args, "--no-tooltip-fetch", stdout=output)
                response = self.client.get(f"/portal/api/article/{article.pk}/")
                get.assert_not_called()
            self.assertEqual(response.status_code, 200)
        article.refresh_from_db()
        source = BeautifulSoup(loads_blocks(article.content_blocks)[0]["html"], "html.parser")
        translated = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]["html"], "html.parser")
        self.assertEqual(source.select_one("thead th").text, "Fabled Stat")
        self.assertEqual(source.select_one(".wh-inline-tooltip-body").text, "Increases Haste by 154 for 6 sec.")
        self.assertEqual(source.select_one(".wh-inline-tooltip-head img")["src"],
                         "https://wow.zamimg.com/images/wow/icons/medium/inv_belt_armor_waistoftime_d_01.jpg")
        self.assertEqual(source.select_one(".wh-inline-tooltip-card + em").text,
                         "*Stat provided scales with Item level.")
        self.assertEqual(translated.select_one(".wh-inline-tooltip-body").text, "急速提高154，持续6秒。")
        self.assertEqual(translated.em.text, "*属性随物品等级提升。")
        self.assertIn("急速提高154，持续6秒", response.json()["data"]["content_blocks_cn"][0]["html"])

    def test_new_wowhead_extraction_uses_local_data_and_leaves_failed_cards_retryable(self):
        WowSpellSnapshot.objects.create(branch="wowxptr", locale="enUS", spell_id=1328807,
                                       name="Chronosurge", description="Gain 154 Haste for 6 sec.")
        WowSpellSnapshot.objects.create(branch="wow", locale="enUS", spell_id=1328807,
                                       name="Chronosurge", description="Gain 999 Haste for 6 sec.")
        WowItemSnapshot.objects.create(item_id=42, name="Retail Item", description="Unrelated Live effect.",
                                      metadata={"branch_display": {"ptr": {"name": "PTR Item", "description": "PTR effect."}}})
        html = ('<meta property="og:title" content="[PTR] Fabled Stats"><div class="news-post-content">'
                '<p>[spell=1328807 tooltip=true] [item=42 card]</p>'
                + _FABLED_EFFECT_TABLE + '<p>[spell=32 tooltip=1]</p></div>')
        url = "https://www.wowhead.com/news/fabled"
        missing = SimpleNamespace(status_code=404)
        with TemporaryDirectory() as folder, override_settings(WOWHEAD_INLINE_TOOLTIP_CACHE_PATH=Path(folder) / "cache.json"):
            path = Path(folder) / "cache.json"
            with patch("requests.get", return_value=missing) as get, patch(
                "botend.services.article_content_service._wago_inline_spell_batch", return_value=nullcontext(lambda _: None),
            ):
                source, = extract_structured_article(html, source="wowhead", base_url=url)
                self.assertEqual(get.call_count, 2)
            soup = BeautifulSoup(source["html"], "html.parser")
            self.assertEqual([node.text for node in soup.select(".wh-inline-tooltip-body")],
                             ["Gain 154 Haste for 6 sec.", "PTR effect.", "Gain 154 Haste for 6 sec."])
            self.assertIsNotNone(soup.select_one('a[data-wh-id="32"][data-wh-inline-tooltip="true"]'))
            self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))), {"ptr:spell:1328807", "ptr:item:42"})

            recovered = SimpleNamespace(status_code=200, json=lambda: {
                "name": "Recovery", "icon": "javascript:bad", "tooltip": "<b>Recovery</b><br>Safe effects.",
            })
            with patch("requests.get", side_effect=[missing, recovered]) as get:
                result, = extract_structured_article(html, source="wowhead", base_url=url)
                self.assertEqual(get.call_count, 2)
            doc = BeautifulSoup(result["html"], "html.parser")
            card = doc.select_one('.wh-inline-tooltip-card[data-wh-id="32"]')
            self.assertEqual(card.select_one(".wh-inline-tooltip-body").text, "Safe effects.")
            self.assertIsNone(card.img)
            stats = Counter()
            with patch("requests.get") as get, self.assertNumQueries(0):
                repeated = normalize_wowhead_html_fragment(result["html"], materialize_tooltips=True,
                                                           branch="ptr", stats=stats)
                get.assert_not_called()
            self.assertEqual(repeated, result["html"])
            self.assertEqual(stats["inline_tooltips"], 0)

    def test_normalization_preview_and_atomic_retranslation(self):
        source = '<table><tr><th>Class Tools</th><td><a href="/ptr-2/talent-calc/mage/arcane">Arcane Talents</a></td></tr></table>'
        source += '<p>Its duration is reduced by 4.0 sec. ' + '\\ \\' + '</p>'
        article = WowArticle.objects.create(source='wowhead', title='[PTR] Mage changes', title_cn='法师改动',
                                            url='https://www.wowhead.com/news/test', content='Previous source',
                                            content_blocks=dumps_blocks([{'type': 'html', 'html': source}]),
                                            content_blocks_cn=dumps_blocks([{'type': 'html', 'html': '<p>Some old words</p>'}]))
        old = article.content_blocks
        command = 'retranslate_portal_article'
        output = io.StringIO()
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService') as engine:
            call_command(command, '--ids', str(article.pk), '--normalize-only', '--dry-run', stdout=output)
            engine.assert_not_called()
        article.refresh_from_db()
        self.assertEqual(article.content_blocks, old)
        self.assertIn('职业标题 1 处', output.getvalue())
        self.assertIn('反斜杠 2 个', output.getvalue())

        fake = FakeEngine([json.dumps(['法师', '职业工具', '⟦TAG_1⟧奥术天赋⟦/TAG_1⟧', '持续时间缩短4秒。'])])
        service = ArticleTranslationService(engine=fake, glossary=WowNewsGlossary.empty(), sleep_func=lambda _: None)
        with patch('botend.management.commands.retranslate_portal_article.ArticleTranslationService', return_value=service):
            with patch.object(service, '_glossary_for_article', return_value=WowNewsGlossary.empty()):
                call_command(command, '--ids', str(article.pk), stdout=output)
                with self.assertRaisesMessage(CommandError, '未生成可用译文'):
                    call_command(command, '--ids', str(article.pk), stdout=output)
        article.refresh_from_db()
        zh = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual(zh.select_one('h2.wh-class-heading').text, '法师')
        self.assertEqual(zh.p.text.strip(), '持续时间缩短4秒。')
        self.assertIn('持续时间缩短4秒', json.loads(article.content_cn)[0]['translated'])
        self.assertIn('4.0 sec', article.content)
        self.assertNotIn('\\', article.content)
        self.assertIn('已保存', output.getvalue())
        self.assertIn('长英文词 2 → 0', output.getvalue())


class WagoInlineTooltipTests(TransactionTestCase):
    build = "12.2.0.71330"

    def test_forbidden_wowhead_uses_wago_and_caches_cards_without_external_reads(self):
        WowWagoMonitorState.objects.create(branch="wowxptr", locale="enUS", build=self.build)
        WowSpellSnapshotState.objects.create(branch="wowxptr", locale="enUS", snapshot_build="12.2.0.71269")
        WowWagoMonitorState.objects.create(branch="wow", locale="enUS", build="12.3.0.73000")
        raw = _FABLED_EFFECT_TABLE.replace(
            "</table>", '<tr><td><a href="/spell=1329517">Critical Overpower</a></td>'
            '<td><a href="/spell=1329517">Critical Overpower</a></td></tr></table>',
        )
        rows = {
            ("Spell", 1328807): [{"ID": 1328807, "Name_lang": "Chronosurge", "Description_lang": (
                "Your spells and abilities have a chance to slow the flow of time around you, "
                "increasing your Haste by $1328806s1 for $d."
            )}],
            ("Spell", 1329517): [{"ID": 1329517, "Name_lang": "Critical Overpower", "Description_lang": (
                "Critical damage and healing has a $1328805h% chance to echo for an additional $1328805s1% "
                "of the damage or healing dealt as Fire."
            )}],
            ("SpellEffect", 1328806): [
                {"SpellID": 1328806, "DifficultyID": 15, "EffectIndex": 0, "EffectBasePointsF": 99},
                {"SpellID": 1328806, "DifficultyID": 0, "EffectIndex": 0, "EffectBasePointsF": 0,
                 "EffectBonusCoefficient": 0, "Coefficient": 1.0},
            ],
            ("SpellMisc", 1328807): [{"SpellID": 1328807, "DifficultyID": 0, "DurationIndex": 32}],
            ("spellduration", 32): [{"ID": 32, "Duration": 6000}],
            ("SpellEffect", 1328805): [{"SpellID": 1328805, "EffectIndex": 0, "EffectBasePointsF": 50}],
            ("SpellAuraOptions", 1328805): [{"SpellID": 1328805, "ProcChance": 10}],
        }
        sessions = set()

        def wago(session, url, **kwargs):
            sessions.add(session)
            self.assertFalse(session.trust_env)
            return self.db2_response(url, rows, **kwargs)

        with TemporaryDirectory() as folder, override_settings(WOWHEAD_INLINE_TOOLTIP_CACHE_PATH=Path(folder) / "cache.json"):
            with patch("requests.get", return_value=SimpleNamespace(status_code=403)) as wowhead, patch(
                "requests.sessions.Session.get", autospec=True, side_effect=wago,
            ) as transport:
                result = normalize_wowhead_html_fragment(raw, materialize_tooltips=True, branch="ptr")
                self.assertEqual(wowhead.call_count, 4)
                self.assertEqual(transport.call_count, len(rows))
                self.assertEqual(len(sessions), 1)
            body = BeautifulSoup(result, "html.parser")
            chronosurge = body.select_one('[data-wh-id="1328807"] .wh-inline-tooltip-body').text
            self.assertIn("an amount scaling with item level for 6 sec.", chronosurge)
            self.assertNotIn("Spell Power", chronosurge)
            critical = body.select_one('[data-wh-id="1329517"] .wh-inline-tooltip-body').text
            self.assertIn("10% chance to echo for an additional 50%", critical)
            self.assertNotIn("$", body.get_text())
            self.assertEqual(body.em.text, "*Stat provided scales with Item level.")
            self.assertEqual(set(json.loads((Path(folder) / "cache.json").read_text(encoding="utf-8"))),
                             {"ptr:spell:1328807", "ptr:spell:1329517"})

            article = WowArticle.objects.create(
                source="wowhead", title="[PTR] Fabled Stats", title_cn="异闻属性", url="https://www.wowhead.com/news/fabled-wago",
                content_blocks=dumps_blocks([{"type": "html", "html": raw}]),
                content_blocks_cn=dumps_blocks([{"type": "html", "html": result}]),
            )
            with patch("requests.get") as wowhead, patch("requests.sessions.Session.get") as transport:
                with self.assertNumQueries(0):
                    self.assertEqual(normalize_wowhead_html_fragment(raw, materialize_tooltips=True, branch="ptr"), result)
                response = self.client.get(f"/portal/api/article/{article.pk}/")
                wowhead.assert_not_called()
                transport.assert_not_called()
            self.assertEqual(response.status_code, 200)
            self.assertIn("an amount scaling with item level", response.json()["data"]["content_blocks_cn"][0]["html"])

    def test_wago_latest_is_shared_and_only_explicit_power_coefficients_are_used(self):
        rows = {
            ("Spell", 41): [{"ID": 41, "Name_lang": "Blaze", "Description_lang": "Deal $s1 damage and $m2 damage."}],
            ("SpellEffect", 41): [
                {"SpellID": 41, "EffectIndex": 0, "EffectBonusCoefficient": 2, "Coefficient": 1},
                {"SpellID": 41, "EffectIndex": 1, "BonusCoefficientFromAP": 2.79999995232,
                 "EffectBonusCoefficient": 2, "Coefficient": 1},
            ],
            ("Spell", 42): [{"ID": 42, "Name_lang": "Vigilance", "AuraDescription_lang": (
                "The cooldown of $?a137005[$@spellname48792][]$?a212612|a1213636[$@spellname198589][]"
                "$?a137005|a212612|a1213636[][your major defensive ability] recovers $w1% faster."
            )}],
            ("SpellEffect", 42): [{"SpellID": 42, "EffectIndex": 0, "EffectBasePointsF": 0, "EffectBasePoints": 10}],
            ("Spell", 43): [{"ID": 43, "Name_lang": "Spirit", "Description_lang": (
                "Spirit restores $43s1 health and 0.$43s2% mana every $t1 sec."
            )}],
            ("SpellEffect", 43): [
                {"SpellID": 43, "EffectIndex": 0, "Coefficient": 1.92701256275, "EffectAuraPeriod": 5000},
                {"SpellID": 43, "EffectIndex": 1, "EffectBasePointsF": 25},
            ],
        }

        def wago(url, **kwargs):
            if url == "https://wago.tools/api/builds/wowxptr/latest":
                return SimpleNamespace(status_code=200, json=lambda: {"product": "wowxptr", "version": self.build})
            return self.db2_response(url, rows, **kwargs)

        raw = "".join(f'<a href="/spell={ident}" data-wh-inline-tooltip="true">Spell</a>' for ident in (41, 42, 43))
        with TemporaryDirectory() as folder, override_settings(WOWHEAD_INLINE_TOOLTIP_CACHE_PATH=Path(folder) / "cache.json"):
            with patch("requests.get", side_effect=requests.Timeout), patch(
                "requests.sessions.Session.get", side_effect=wago,
            ) as transport:
                result = normalize_wowhead_html_fragment(raw, materialize_tooltips=True, branch="ptr")
                self.assertEqual(transport.call_count, len(rows) + 1)
                self.assertEqual(sum(call.args[0].endswith("/latest") for call in transport.call_args_list), 1)
        body = BeautifulSoup(result, "html.parser")
        self.assertEqual([card.text for card in body.select(".wh-inline-tooltip-body")], [
            "Deal 200% Spell Power damage and 280% Attack Power damage.",
            "The cooldown of your major defensive ability recovers 10% faster.",
            "Spirit restores an amount of health scaling with item level and 0.25% mana every 5 sec.",
        ])

    def test_unverified_effects_and_items_stay_links_without_negative_cache(self):
        WowSpellSnapshotState.objects.create(branch="wowxptr", locale="enUS", snapshot_build=self.build)
        rows = {
            ("Spell", 51): [{"ID": 51, "Name_lang": "Zero", "Description_lang": "Inflicts $s1 damage."}],
            ("SpellEffect", 51): [{"SpellID": 51, "EffectIndex": 0, "EffectBasePointsF": 0, "Coefficient": 0}],
            ("Spell", 52): [{"ID": 52, "Name_lang": "Unknown", "Description_lang": "Deals $@unverified damage."}],
        }
        raw = ('<a href="/spell=51" data-wh-inline-tooltip="true">Zero</a>'
               '<a href="/spell=52" data-wh-inline-tooltip="true">Unknown</a>'
               '<a href="/item=51" data-wh-inline-tooltip="true">Item</a>')
        with TemporaryDirectory() as folder, override_settings(WOWHEAD_INLINE_TOOLTIP_CACHE_PATH=Path(folder) / "cache.json"):
            with patch("requests.get", return_value=SimpleNamespace(status_code=403)), patch(
                "requests.sessions.Session.get", side_effect=lambda url, **kw: self.db2_response(url, rows, **kw),
            ) as transport:
                result = normalize_wowhead_html_fragment(raw, materialize_tooltips=True, branch="ptr")
                self.assertEqual(transport.call_count, len(rows))
            self.assertFalse((Path(folder) / "cache.json").exists())
        body = BeautifulSoup(result, "html.parser")
        self.assertFalse(body.select(".wh-inline-tooltip-card"))
        self.assertEqual([link.text for link in body.select("a")], ["Zero", "Unknown", "Item"])

    def db2_response(self, url, rows, *, params, timeout, allow_redirects):
        self.assertEqual(timeout, (4, 10))
        self.assertFalse(allow_redirects)
        self.assertEqual(params["build"], self.build)
        self.assertEqual(params["locale"], "enUS")
        self.assertTrue(url.startswith("https://wago.tools/db2/"))
        table = url.rsplit("/", 1)[1]
        ident = int((params.get("filter[SpellID]") or params["filter[ID]"]).split(":")[-1])
        payload = {"props": {"currentVersion": self.build, "filters": params, "data": {"data": rows[table, ident]}}}
        return SimpleNamespace(status_code=200, text=f'<div data-page="{escape(json.dumps(payload), quote=True)}"></div>')


class ArticleContentServiceTests(SimpleTestCase):
    def test_bare_months_in_calendar_phrases_and_abbreviated_ranges(self):
        for source, valid, invalid in (
            ('The event returns August with new rewards.', '活动将于8月回归并带来新奖励。', '活动将于9月回归并带来新奖励。'),
            ('The event ends 30th of Sept. at noon.', '活动于9月30日中午结束。', '活动于8月30日中午结束。'),
            ('Testing runs from Aug. to Sept.', '测试从8月持续到9月。', '测试持续到9月。'),
            ('Registration opens in late August (date subject to change).', '报名于8月下旬开放。', '报名于9月下旬开放。'),
            ('Testing continues in August and September with new rewards.', '测试于8月和9月继续。', '测试于8月继续。'),
        ):
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, valid))
                self.assertFalse(has_matching_numbers(source, invalid))
        self.assertTrue(has_matching_numbers('You may test it with friends.', '你可以和朋友测试。'))
        self.assertTrue(has_matching_numbers('The event returns August Celestials with new allies.',
                                             '活动让至尊天神与新盟友一同回归。'))

    def test_written_count_components_in_either_position(self):
        for source in (
            'Gain 5 combo points (4 from the talent, one from Ruthlessness).',
            'Gain 5 combo points (four from the talent, 1 from Ruthlessness).',
            'Gain 5 combo points (four from the talent, and one from Ruthlessness).',
        ):
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, '获得5个连击点（天赋提供四个，无情提供1个）。'))
                self.assertTrue(has_matching_numbers(source, '获得5个连击点（天赋提供四个，无情提供一个）。'))
                self.assertFalse(has_matching_numbers(source, '获得5个连击点（天赋提供四个，无情提供两个）。'))
        self.assertTrue(has_matching_numbers(
            'Gain 6 combo points (three from the talent, two from the effect, one from Ruthlessness).',
            '获得6个连击点（天赋提供三个，效果提供两个，无情提供一个）。'))

    def test_damage_comparisons_in_one_clause_and_after_non_numeric_qualifiers(self):
        for source in (
            'Damage taken is reduced to 10% down from 15%.',
            'Damage taken is reduced from 15% to 10%.',
            'Damage taken (PvP) is reduced to 10% (down from 15%).',
            'Damage taken is reduced to 10% (PvP) (down from 15%).',
            'Damage taken (PvP) (reduced to 10%) (down from 15%).',
            'Damage taken (was 15%; now 10%).',
        ):
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, '受到的伤害从百分之15降至百分之10。'))
                self.assertTrue(has_matching_numbers(source, '受到的伤害（PvP）降至10%（原为15%）。'))
                self.assertFalse(has_matching_numbers(source, '受到的伤害降至15%（原为10%）。'))
        self.assertTrue(has_matching_numbers(
            'Damage taken (PvP) reduced by 10%, cooldown (previously 15%).',
            '受到的伤害（PvP）降低10%，冷却时间（原为15%）。'))

    def test_damage_roles_in_qualifiers_and_month_groups_keep_scope(self):
        damage = 'Damage taken (10% reduction) and damage dealt (20% increase).'
        self.assertTrue(has_matching_numbers(damage, '造成的伤害提高20%，受到的伤害降低10%。'))
        self.assertFalse(has_matching_numbers(damage, '受到的伤害（降低20%），造成的伤害（提高10%）。'))
        self.assertFalse(has_matching_numbers(damage, '降低10%，提高20%。'))
        self.assertTrue(has_matching_numbers(
            'Damage taken (reduced by 10%, previously 5%) and damage dealt (20% increase).',
            '受到的伤害降低10%（原为5%），造成的伤害提高20%。'))
        self.assertTrue(has_matching_numbers(
            'Testing continues in August, September, and October.',
            '测试将在8月、9月和10月继续。'))
        self.assertTrue(has_matching_numbers('Testing runs from August through September.', '测试从8月到9月。'))
        self.assertFalse(has_matching_numbers('Testing continues in August and September.', '测试将在8月和10月继续。'))
        self.assertTrue(has_matching_numbers(
            'August Celestials assist you for 2 seconds in August and September.',
            '至尊天神将在8月和9月协助你，持续2秒。'))

    def test_damage_old_and_current_rates_and_year_qualified_month_lists(self):
        historical_first = 'Damage taken (was 5%, now reduced by 10%), and damage dealt is increased by 20%.'
        current_first = 'Damage taken (reduced by 10%, was 5%), and damage dealt is increased by 20%.'
        for source in (historical_first, current_first):
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, '受到的伤害（原为5%，现降低10%），造成的伤害提高20%。'))
                self.assertTrue(has_matching_numbers(source, '造成的伤害提高20%，受到的伤害降低10%（原为5%）。'))
                self.assertFalse(has_matching_numbers(source, '受到的伤害（原为10%，现降低5%），造成的伤害提高20%。'))
        self.assertTrue(has_matching_numbers(
            'Damage taken decreased by 10%, cooldown was reduced (was 20%).',
            '受到的伤害降低10%，冷却时间缩短（原为20%）。'))
        self.assertTrue(has_matching_numbers(
            'Damage taken decreased by 10%, cooldown was reduced by 20%.',
            '受到的伤害降低10%，冷却时间缩短20%。'))
        self.assertTrue(has_matching_numbers(
            'Damage taken was decreased by 10%.', '受到的伤害降低10%。'))
        self.assertTrue(has_matching_numbers(
            'Brutal Vitality adds 12% of damage dealt to Ignore Pain (was 10%).',
            '野蛮活力将造成伤害的12%计入无视苦痛（原为10%）。'))
        self.assertFalse(has_matching_numbers(
            'Brutal Vitality adds 12% of damage dealt to Ignore Pain (was 10%).',
            '野蛮活力将造成伤害的10%计入无视苦痛（原为12%）。'))
        months = 'Testing continues in August and September 2026.'
        self.assertTrue(has_matching_numbers(months, '测试将在2026年8月和9月继续。'))
        self.assertFalse(has_matching_numbers(months, '测试将在2026年9月继续。'))
        self.assertFalse(has_matching_numbers(months, '测试将在2027年8月和9月继续。'))
        self.assertTrue(has_matching_numbers(
            'The August Celestials assist during August and September 2026.',
            '至尊天神将在2026年8月和9月提供协助。'))

    def test_relative_predecessors_and_bare_months_preserve_existing_translations(self):
        for source, faithful, swapped in (
            ('Damage taken is reduced to 10% (down from 15%).',
             '受到的伤害降至10%（原为15%）。', '受到的伤害降至15%（原为10%）。'),
            ('Damage dealt increases to 20% (up from 10%).',
             '造成的伤害提高至20%（原为10%）。', '造成的伤害提高至10%（原为20%）。'),
        ):
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, faithful))
                self.assertFalse(has_matching_numbers(source, swapped))
        self.assertTrue(has_matching_numbers('The event returns August.', '该活动将于8月回归。'))
        self.assertFalse(has_matching_numbers('The event returns August.', '该活动将于9月回归。'))
        self.assertTrue(has_matching_numbers('The season starts September 2026.', '该赛季于2026年9月开启。'))
        self.assertTrue(has_matching_numbers('The event returns August Celestials to the plaza.',
                                             '该活动让至尊天神重返广场。'))
        self.assertFalse(has_matching_numbers('The event returns August Celestials to the plaza.',
                                              '该活动让8月的天神返回广场。'))

    def test_charge_counts_accept_uses_without_counting_unrelated_actions(self):
        for text in ('2层充能', '两层充能', '两次使用', '可以使用两次', '使用两次充能', '可施放两次'):
            with self.subTest(text=text):
                self.assertTrue(has_matching_numbers('Two charges', text))
                self.assertFalse(has_matching_numbers('Three charges', text))
        self.assertTrue(has_matching_numbers('Use twice.', '使用两次。'))

    def test_word_counts_month_names_and_damage_shares_preserve_the_actual_quantity(self):
        examples = (
            ('Gain 6% per target up to 5 targets. This is a poor ability beyond 5 targets.',
             '每命中一个目标提高6%，最多5个目标。这是一个超过5个目标就很弱的技能。',
             '每命中一个目标提高6%，最多5个目标。这是一个超过6个目标就很弱的技能。'),
            ('If you have two charges of Spark, consume both charges.',
             '如果有两层火花的充能，消耗两层充能。', '如果有两层火花的充能，消耗三层充能。'),
            ('The August Celestials assist at 100% (was 200%).',
             '至尊天神以100%的效果协助你（原为200%）。', '至尊天神以200%的效果协助你。'),
            ('Gain 5 combo points (4 from the talent, one from Ruthlessness).',
             '获得5个连击点（天赋提供4个，无情提供一个）。', '获得5个连击点（天赋提供4个，无情提供2个）。'),
            ('Feedback: Midnight Season 3 Dungeon Testing December 3rd',
             '反馈：至暗之夜第三赛季地下城测试，12月3日', '反馈：至暗之夜第四赛季地下城测试，12月3日'),
            ('Add 12% of damage dealt to Ignore Pain (was 10%).',
             '将造成的伤害的12%加入无视苦痛（原为10%）。', '将承受的伤害的12%加入无视苦痛（原为10%）。'),
        )
        for source, valid, invalid in examples:
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, valid))
                self.assertFalse(has_matching_numbers(source, invalid))
        self.assertTrue(has_matching_numbers('The new date is in August.', '新日期在8月。'))
        self.assertFalse(has_matching_numbers('August 5', '9月5日'))
        self.assertTrue(has_matching_numbers('The third season begins.', '第三赛季即将开始。'))
        self.assertFalse(has_matching_numbers('Gain 5 points (4 from the talent, one from the effect).',
                                             '获得5点（天赋提供4点，效果提供十一点）。'))
        self.assertFalse(has_matching_numbers('Damage taken by 1,200% and damage dealt by 105%.',
                                             '受到的伤害提高105%，造成的伤害提高1,200%。'))

    def test_set_piece_count_accepts_written_chinese_and_keeps_its_role(self):
        original = 'Season 3 2-piece set bonus increases damage by 4%.'
        self.assertTrue(has_matching_numbers(original, '第3赛季两件套使伤害提高4%。'))
        self.assertTrue(has_matching_numbers(original, '第3赛季2件套使伤害提高4%。'))
        self.assertFalse(has_matching_numbers(original, '第2赛季4件套使伤害提高3%。'))
        self.assertFalse(has_matching_numbers(original, '第3赛季四件套使伤害提高4%。'))
        self.assertFalse(has_matching_numbers(original, '第3赛季套装使伤害提高4%。'))
        self.assertTrue(has_matching_numbers('Season 3 set bonuses increase damage.', '第3赛季套装提高伤害。'))

    def test_set_context_and_duration_roles_remain_strict(self):
        source = '2-Set: Summon a totem for 8 sec. Every 1 sec it heals.'
        for label in ('2件：', '2件 — ', '两件效果：', '二 - 套装：', '⟦TAG_1⟧2件⟦/TAG_1⟧'):
            self.assertTrue(has_matching_numbers(source, label + '召唤图腾存在8秒，每秒治疗。'), label)
        self.assertTrue(has_matching_numbers('4-Set', '4件'))
        self.assertTrue(has_matching_numbers('Collect 2.', '收集2件。'))
        self.assertFalse(has_matching_numbers('2-Set', '2件装备'))
        self.assertFalse(has_matching_numbers('4-Set', '十四套装'))
        for invalid in ('4套装：图腾存在8秒，每秒治疗。', '2件：图腾存在8分钟，每秒治疗。',
                        '2套装：图腾存在1秒，每8秒治疗。', '2-套装：图腾存在9秒，每秒治疗。'):
            self.assertFalse(has_matching_numbers(source, invalid), invalid)
        self.assertEqual(number_fact_mismatch('2-Set', '4件'), {
            'missing': [('2', 'set_pieces', '')], 'extra': [('4', 'set_pieces', '')]})
        self.assertEqual(number_fact_mismatch('Damage taken by 10%.', '造成的伤害提高10%。'), {
            'damage_mismatch': {'missing': [('received', 'current', '10')],
                                'extra': [('dealt', 'current', '10')]}})

    def test_compound_units_magnitudes_and_calendar_months_preserve_number_facts(self):
        valid = (
            ("Turns a 2-minute ability into a 1-minute 54-second ability.", "将2分钟技能缩短为1分54秒。"),
            ("Hits every 1-minute 54-second cycle for 3 days.", "每1分54秒触发一次，持续3天。"),
            ("A 10-yard range for 5-sec.", "10码范围，持续5秒。"),
            ("68.9 million, 3 billion and 472 million", "6890万、30亿和4.72亿"),
            ("15k and 12 thousand", "1.5万和1.2万"),
            ("December 9th and January 5th.", "12月9日和1月5日。"),
            ("Save the date: Dec. 9, Jan 5, and May 10.", "日期为12月9日、1月5日和5月10日。"),
            ("MAY 10", "5月10日"),
            ("This may last for 3 months.", "这可能会持续3个月。"),
        )
        invalid = (
            ("Turns a 2-minute ability into a 1-minute 54-second ability.", "将2分钟技能缩短为1分45秒。"),
            ("Hits every 1-minute 54-second cycle for 3 days.", "每1分钟触发一次，持续54秒和3天。"),
            ("A 10-yard range for 5-sec.", "10米范围，持续5秒。"),
            ("68.9 million", "6900万"),
            ("15 kg", "15000"),
            ("December 9", "11月9日"),
            ("December 9", "12月10日"),
            ("3 months", "3月"),
            ("You may use it 5 times.", "你可以在5月使用。"),
        )
        for expected, pairs in ((True, valid), (False, invalid)):
            for source, translated in pairs:
                with self.subTest(source=source, translated=translated):
                    self.assertEqual(has_matching_numbers(source, translated), expected)

    def test_decimal_spelling_and_time_change_language_have_the_same_facts(self):
        self.assertTrue(has_matching_numbers('4.0 sec', '4秒'))
        self.assertTrue(has_matching_numbers('duration is reduced by 4.0 sec', '持续时间缩短4秒'))
        self.assertTrue(has_matching_numbers('cooldown reduced by 30.0 sec', '冷却时间减少30秒'))
        self.assertTrue(has_matching_numbers("Avenging Wrath's cooldown is reduced by 15 sec", '复仇之怒的冷却缩短15秒'))
        self.assertTrue(has_matching_numbers('damage taken 15.0% and damage dealt 5.0%', '承受的伤害15%，造成的伤害5%。'))
        self.assertFalse(has_matching_numbers('damage taken 15.0% and damage dealt 5.0%', '承受的伤害5%，造成的伤害15%。'))
        self.assertFalse(has_matching_numbers('damage taken reduced by 15.0%', '造成的伤害降低15%。'))
        for translated in ('持续时间缩短5秒', '持续时间缩短4分钟', '每4秒触发一次', '持续4秒。'):
            self.assertFalse(has_matching_numbers('duration is reduced by 4.0 sec', translated))
        self.assertFalse(has_matching_numbers('deals 839.552% damage for 1.5 sec', '造成839.553%伤害，持续1.6秒。'))

    def test_datamining_diff_boundaries_preserve_individual_number_facts(self):
        samples = [
            (
                f'{percent}% of {school} Splinter damage is also dealt to '
                '<del>nearby enemies. Damage reduced beyond 5 targets.</del><ins>5 nearby enemies.</ins>',
                f'{school_cn}碎片伤害的{percent}%也会作用于'
                '⟦TAG_1⟧附近的敌人。超过5个目标时伤害降低。⟦/TAG_1⟧⟦TAG_2⟧附近的5个敌人。⟦/TAG_2⟧',
            )
            for school, school_cn, percent in (('Arcane', '奥术', 40), ('Frost', '冰霜', 60))
        ]
        samples += [
            (
                f"{spell}'s cooldown is reduced by {cooldown} sec, but its duration is reduced by "
                f'<del>{old} sec.</del><ins>{new} sec.</ins>',
                f'{spell_cn}的冷却缩短{cooldown}秒，但持续时间缩短'
                f'⟦TAG_1⟧{float(old):g}秒。⟦/TAG_1⟧⟦TAG_2⟧{float(new):g}秒。⟦/TAG_2⟧',
            )
            for spell, spell_cn, cooldown, old, new in (
                ('Avenging Wrath', '复仇之怒', 15, '4.0', '2.5'),
                ('Avenging Wrath', '复仇之怒', 30, '8.0', '5.0'),
                ('Avenging Crusader', '复仇十字军', 15, '5.0', '3.0'),
            )
        ]
        samples.extend([
            (
                'Spenders have <del>a 0.5% chance</del><ins>chance per stack consumed</ins> to unleash Doom Winds '
                '<del>per Maelstrom Weapon spent</del><ins>for 4.0 sec</ins> while Ascendance is not active.',
                '升腾未激活时，消耗层数⟦TAG_1⟧有0.5%几率⟦/TAG_1⟧⟦TAG_2⟧按消耗层数获得几率⟦/TAG_2⟧触发毁灭之风，'
                '⟦TAG_3⟧每消耗一层漩涡武器⟦/TAG_3⟧⟦TAG_4⟧持续4秒⟦/TAG_4⟧。',
            ),
            (
                '<strong>Cull the Weak</strong> reduces the cooldown of Dark Harvest by 1.5 sec.',
                '⟦TAG_1⟧淘汰弱者⟦/TAG_1⟧使暗影收割的冷却时间缩短1.5秒。',
            ),
        ])
        for source, translated in samples:
            with self.subTest(source=source):
                _, (segment,) = html_block_translation_segments(f'<p>{source}</p>')
                self.assertTrue(has_matching_numbers(segment.source, translated))
                self.assertTrue(segment.accepts(translated))

        source, translated = samples[2]
        _, (segment,) = html_block_translation_segments(f'<p>{source}</p>')
        swapped = (translated.replace('⟦TAG_1⟧4秒', '⟦TAG_1⟧2.5秒')
                   .replace('⟦TAG_2⟧2.5秒', '⟦TAG_2⟧4秒'))
        self.assertTrue(has_matching_numbers(segment.source, swapped))
        self.assertFalse(segment.accepts(swapped))

    def test_chinese_percent_prefix_survives_inline_tag_boundaries(self):
        _, (segment,) = html_block_translation_segments('<p>Damage taken <b>15</b>% and damage dealt <b>5</b>%.</p>')
        translated = '承受的伤害百分之⟦TAG_1⟧15⟦/TAG_1⟧，造成的伤害百分之⟦TAG_2⟧5⟦/TAG_2⟧。'
        swapped = '承受的伤害百分之⟦TAG_1⟧5⟦/TAG_1⟧，造成的伤害百分之⟦TAG_2⟧15⟦/TAG_2⟧。'
        self.assertTrue(segment.accepts(translated))
        self.assertFalse(has_matching_numbers(segment.source, swapped))
    def setUp(self):
        self.glossary_loaders = [
            patch.object(WowNewsGlossary, method, return_value=WowNewsGlossary.empty())
            for method in ("from_builtin_terms", "from_active_talent_metadata")
        ]
        for loader in self.glossary_loaders:
            loader.start()
            self.addCleanup(loader.stop)

    def test_natural_chinese_control_phrases_keep_duration(self):
        for source, translated in (
            ("stuns them for 1 sec.", "使其昏迷1秒。"),
            ("silencing them for 12 sec.", "使其沉默12秒。"),
            ("stunning them in place for 20 sec.", "使其原地昏迷20秒。"),
            ("stunning the target in place for 8 sec.", "使目标原地定身8秒。"),
            ("stuns them for 6 sec.", "击晕目标在原地6秒。"),
            ("grants immunity for 0.5 sec.", "免疫0.5秒。"),
        ):
            with self.subTest(source=source):
                self.assertTrue(has_matching_numbers(source, translated))

    def test_control_duration_cannot_be_swapped_with_interval(self):
        source = "Deals damage every 1 sec and stuns them for 6 sec."
        self.assertTrue(has_matching_numbers(source, "每1秒造成伤害，使其昏迷6秒。"))
        self.assertFalse(has_matching_numbers("every 1 sec for 6 sec", "持续1秒，每6秒一次"))
        self.assertFalse(has_matching_numbers(source, "使其昏迷1秒，每6秒造成伤害。"))

    def test_extract_structured_article_keeps_source_html(self):
        html = """
        <article>
          <h2>Patch Notes</h2>
          <p>Class changes are live.</p>
          <ul><li>Buff A</li><li>Nerf B</li></ul>
          <blockquote>Developer note</blockquote>
          <img src="/images/a.png" alt="A">
        </article>
        """

        blocks = extract_structured_article(html, base_url="https://example.com/news/1")

        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["type"], "html")
        self.assertIn("<h2>Patch Notes</h2>", blocks[0]["html"])
        self.assertIn('src="https://example.com/images/a.png"', blocks[0]["html"])
        self.assertIn("Class changes are live.", blocks_to_plain_text(blocks))

    def test_extract_structured_article_keeps_nested_list_html(self):
        html = """
        <article>
          <ul>
            <li><strong>DEATH KNIGHT</strong>
              <ul>
                <li><strong>Frost</strong>
                  <ul>
                    <li><em>Developers' notes: tuning changes.</em></li>
                    <li>Pillar of Frost now increases Strength by 20%.</li>
                  </ul>
                </li>
              </ul>
            </li>
          </ul>
        </article>
        """

        blocks = extract_structured_article(html, base_url="https://example.com/news/1")
        self.assertEqual(blocks[0]["type"], "html")
        self.assertIn("<ul>", blocks[0]["html"])
        self.assertIn("<strong>DEATH KNIGHT</strong>", blocks[0]["html"])
        self.assertIn("Pillar of Frost now increases Strength by 20%.", blocks_to_plain_text(blocks))

    def test_extract_wowhead_article_keeps_inline_links_in_paragraph(self):
        html = """
        <div id="news-post"><div class="text">
          <div>The <a href="/item=1">Sun Festival's Painted Roc</a>
          is a brand new mount from this year's <a href="/event=341">Midsummer Fire Festival</a>
          which drops from <span><img src="/icon.jpg" alt=""> Frost Lord Ahune</span>.</div>
          <h2>Rewards</h2>
          <div>Requires Level <a href="/spell=1">70</a> Max Stack: 1000</div>
        </div></div>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        self.assertEqual(blocks[0]["type"], "html")
        self.assertIn('href="https://www.wowhead.com/item=1"', blocks[0]["html"])
        self.assertIn("Sun Festival's Painted Roc", blocks_to_plain_text(blocks))
        self.assertIn("Requires Level", blocks_to_plain_text(blocks))

    def test_extract_wowhead_article_preserves_inline_paragraph_breaks(self):
        html = """
        <div id="news-post"><div class="text">
          First paragraph.<br><br>Second paragraph.<br>Continuation.
        </div></div>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        soup = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertEqual([p.get_text(" ", strip=True) for p in soup.select("p")],
                         ["First paragraph.", "Second paragraph. Continuation."])
        self.assertEqual(len(soup.select("p > br")), 1)

    def test_extract_wowhead_article_preserves_breaks_around_source_blocks(self):
        html = """
        <div id="news-post"><div class="text">
          Intro line.<br><br><table><tr><td>Data</td></tr></table><br><br>After table.
        </div></div>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        soup = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertEqual([node.name for node in soup.find_all(recursive=False)], ["p", "table", "p"])
        self.assertEqual([node.text.strip() for node in soup.find_all("p")], ["Intro line.", "After table."])

    def test_extract_wowhead_article_removes_layout_only_breaks(self):
        html = """
        <div id="news-post"><div class="text">
          First paragraph.<br><br>Second paragraph.<br><br>
          <div class="wh-center" style="text-align: center"><br></div><br><br>
          <blockquote>Missing trophies:<br><br>
            <ul><li><br><a href="/item=1">First trophy</a><br></li></ul><br>
            Follow-up paragraph.<br><br>Thank you.
          </blockquote>
        </div></div>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/382425", source="wowhead")
        html_result = blocks[0]["html"]
        soup = BeautifulSoup(html_result, "html.parser")

        self.assertEqual(html_result.count("<br"), 2)
        self.assertIsNone(soup.select_one(".wh-center"))
        self.assertIsNone(soup.select_one("li > br"))
        self.assertEqual([node.text.strip() for node in soup.find_all("p", recursive=False)],
                         ["First paragraph.", "Second paragraph."])
        self.assertIn("Follow-up paragraph.<br/><br/>Thank you.", html_result)

        translated_html = html_result.replace("First paragraph.", "第一段。")
        self.assertEqual(normalize_wowhead_html_fragment(translated_html), translated_html)

    def test_extract_wowhead_article_preserves_semantic_source_breaks(self):
        html = """
        <div id="news-post"><div class="text">
          Intro line.<br><br>
          <ul>
            <li><br><b>July 2nd - July 6th:</b> Midnight Dungeons<br><br>The Blinding Vale<br></li>
            <li><br>Den of Nalorakk<br></li>
          </ul><br><br>
          <b>Dungeon Update</b><br><br>
          <ul><li><br><b>The Blinding Vale</b><br><br>General<br><br>Updated spawning.</li></ul>
        </div></div>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]
        soup = BeautifulSoup(html_result, "html.parser")

        self.assertIsNone(soup.select_one("li > br:first-child"))
        self.assertNotIn("<br/></li>", html_result)
        self.assertIn("Midnight Dungeons<br/><br/>The Blinding Vale", html_result)
        self.assertIn("<b>The Blinding Vale</b><br/><br/>General<br/><br/>Updated spawning.", html_result)
        self.assertIn("<b>Dungeon Update</b>", html_result)
        self.assertIn("Updated spawning.", blocks_to_plain_text(blocks))

    def test_extract_article_keeps_non_js_body_wrappers(self):
        html = """
        <article><style>.source-style { color: red }</style><nav>Source nav text</nav>
          <div class="source-wrapper">Body <span data-source="x">text</span></div>
        </article>
        """
        blocks = extract_structured_article(html, base_url="https://example.com/news/1", source="generic")
        result = blocks[0]["html"]
        self.assertIn("source-wrapper", result)
        self.assertIn("source-style", result)
        self.assertIn("Source nav text", result)

    def test_extract_article_preserves_format_attributes_but_removes_execution(self):
        html = """
        <article>
          <table class="diff-table" data-source="wowhead" style="width: 100%">
            <tr onclick="evil()"><td colspan="2" style="color: red" data-stat="haste">Value</td></tr>
          </table>
          <p class="note" style="font-weight: bold" data-kind="body">Keep <del>old</del><ins>new</ins></p>
          <a class="safe-link" href="/spell=1" onmouseover="evil()">Spell</a>
          <a class="bad-link" href="javascript:evil()">Bad</a>
          <img src="/image.png" onerror="evil()" data-source-src="/source.png" style="max-width: 100%">
        </article>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertIn('class="diff-table"', html_result)
        self.assertIn('data-source="wowhead"', html_result)
        self.assertIn('style="width: 100%"', html_result)
        self.assertIn('colspan="2"', html_result)
        self.assertIn('data-stat="haste"', html_result)
        self.assertIn('<del>old</del>', html_result)
        self.assertIn('<ins>new</ins>', html_result)
        self.assertIn('href="https://www.wowhead.com/spell=1"', html_result)
        self.assertIn('data-source-src="/source.png"', html_result)
        self.assertNotIn('onclick', html_result)
        self.assertNotIn('onmouseover', html_result)
        self.assertNotIn('onerror', html_result)
        self.assertNotIn('javascript:evil', html_result)

    def test_extract_wowhead_article_restores_empty_image_links(self):
        html = """
        <div id="news-post"><div class="text">
          <p>Trading Post rewards are live.</p>
          <a href="https://bnetcmsus-a.akamaihd.net/cms/content_entry_media/ay/IMAGE.png"></a>
          <a href="https://www.wowhead.com/item=1"></a>
        </div></div>
        """

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertIn('<img src="https://bnetcmsus-a.akamaihd.net/cms/content_entry_media/ay/IMAGE.png"/>', html_result)
        self.assertIn('href="https://bnetcmsus-a.akamaihd.net/cms/content_entry_media/ay/IMAGE.png"', html_result)
        self.assertIn('<a href="https://www.wowhead.com/item=1">Item 1</a>', html_result)

    def test_extract_wowhead_article_restores_screenshot_markup_from_script(self):
        html = r'''
        <script>WH.Gatherer.addData(91, 1, {"1290351":{"id":1290351,"imageType":3,"width":1024,"height":768},"1290356":{"id":1290356,"imageType":2,"width":1280,"height":720}});</script>
        <div class="news-post news-post-style-full" id="news-post-382066">
          <div class="news-post-content text">
            Raid maps for The Venomous Abyss have been updated on the Patch 12.1 PTR.
          </div>
        </div>
        <script>WH.markup.printHtml("Raid maps for The Venomous Abyss have been updated on the Patch 12.1 PTR.\r\n\r\n[center][screenshot id=1290351 width=800 size=normal alt=\"The Venomous Abyss raid map\"][\/screenshot][\/center]\r\n\r\n[screenshot id=1290356 width=400 size=normal alt=\"Second map\"][\/screenshot]");</script>
        '''

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/382066", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertIn('src="https://wow.zamimg.com/uploads/screenshots/normal/1290351.png"', html_result)
        self.assertIn('href="https://wow.zamimg.com/uploads/screenshots/normal/1290351.png"', html_result)
        self.assertIn('alt="The Venomous Abyss raid map"', html_result)
        self.assertIn('src="https://wow.zamimg.com/uploads/screenshots/normal/1290356.jpg"', html_result)
        self.assertIn("Raid maps for The Venomous Abyss", blocks_to_plain_text(blocks))

    def test_extract_wowhead_article_restores_item_table_cells_from_markup_script(self):
        html = r'''
        <script>WH.Gatherer.addData(3, 2, {"271884":{"name_enus":"Concentrated Silvermoon Health Potion","icon":"inv_health"},"271887":{"name_enus":"Liquid Luster","icon":"inv_luster"},"271890":{"name_enus":"Alluring Nostrum","icon":"inv_nostrum"}});</script>
        <div id="news-post"><div class="text">
          <p>Players will have more consumables to choose from in Patch 12.1.</p>
          <script>WH.markup.printHtml("[center][table][tr][td colspan=2 valign=top][center][item=271884 tooltip][\/center][\/td][\/tr][tr][td valign=top][item=271887 tooltip][\/td][td valign=top][item=271890 tooltip][\/td][\/tr][\/table][\/center]");</script>
          <noscript><br><table><br><tr><td colspan="2"></td></tr><br><tr><td></td><br><td></td></tr><br></table><br></noscript>
        </div></div>
        '''

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/382192",
                                            source="wowhead", materialize_tooltips=False)
        html_result = blocks[0]["html"]

        self.assertIn('href="https://www.wowhead.com/item=271884"', html_result)
        self.assertIn("Concentrated Silvermoon Health Potion", html_result)
        self.assertIn('src="https://wow.zamimg.com/images/wow/icons/large/inv_health.jpg"', html_result)
        self.assertIn("Liquid Luster", html_result)
        self.assertIn("Alluring Nostrum", html_result)
        self.assertEqual(html_result.count('class="wowhead-item-card"'), 3)
        self.assertIn('class="wh-center"', html_result)
        self.assertIn('style="text-align: center"', html_result)
        self.assertIn('colspan="2"', html_result)
        self.assertIn('style="vertical-align: top"', html_result)
        result_soup = BeautifulSoup(html_result, "html.parser")
        item_table = result_soup.find("table")
        self.assertIsNotNone(item_table)
        self.assertFalse(item_table.find_all("br", recursive=False))
        for row in item_table.find_all("tr"):
            self.assertFalse(row.find_all("br", recursive=False))

    def test_extract_wowhead_article_restores_spell_table_cells_from_markup_script(self):
        html = r'''
        <div id="news-post"><div class="text">
          <p>Datamined class tuning changes.</p>
          <script>WH.markup.printHtml("[table][tr][td][spell=162243 tempname=\"Demon's Bite\"][\/td][td][spell=179057 tempname=\"Chaos Nova\"][\/td][\/tr][\/table]");</script>
          <noscript><table><tr><td></td><td></td></tr></table></noscript>
        </div></div>
        '''

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertIn('href="https://www.wowhead.com/spell=162243"', html_result)
        self.assertIn("Demon's Bite", blocks_to_plain_text(blocks))
        self.assertIn('href="https://www.wowhead.com/spell=179057"', html_result)
        self.assertIn("Chaos Nova", blocks_to_plain_text(blocks))
        self.assertNotIn("<td></td>", html_result)

    def test_extract_wowhead_article_restores_del_markup_from_script(self):
        html = r'''
        <div id="news-post"><div class="text">
          <p>Datamined class tuning changes.</p>
          <script>WH.markup.printHtml("[table][tr][td]Value: [del]36[\/del][ins]30[\/ins][\/td][td]Duration: [del]8 sec[\/del][ins]6 sec[\/ins][\/td][\/tr][\/table]");</script>
          <noscript><table><tr><td>Value: 36 30</td><td>Duration: 8 sec 6 sec</td></tr></table></noscript>
        </div></div>
        '''

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertIn("<del>36</del>", html_result)
        self.assertIn("<ins>30</ins>", html_result)
        self.assertIn("<del>8 sec</del>", html_result)
        self.assertIn("<ins>6 sec</ins>", html_result)
        self.assertIn("Value:", blocks_to_plain_text(blocks))
        self.assertIn("36", blocks_to_plain_text(blocks))
        self.assertIn("30", blocks_to_plain_text(blocks))

    def test_extract_wowhead_article_normalizes_del_with_copy_attribute_in_html_text(self):
        html = '''
        <div id="news-post"><div class="text">
          <p>Damage: ([del copy=true]241.5%[/del]<ins>220%</ins>)</p>
        </div></div>
        '''

        blocks = extract_structured_article(html, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertIn("<del>241.5%</del><ins>220%</ins>", html_result)
        self.assertNotIn("[del copy=true]", html_result)
        self.assertNotIn("[/del]", html_result)

    def test_translate_blocks_translates_html_text_without_removing_tags(self):
        blocks = [{"type": "html", "html": '<h2>Patch Notes</h2><p>Class changes are live.</p><img src="https://example.com/a.png"/>'}]
        pairs = [
            {"original": "Patch Notes", "translated": "补丁说明"},
            {"original": "Class changes are live.", "translated": "职业改动已上线。"},
        ]

        translated = translate_blocks(loads_blocks(dumps_blocks(blocks)), pairs)

        self.assertIn("<h2>补丁说明</h2>", translated[0]["html"])
        self.assertIn("<p>职业改动已上线。</p>", translated[0]["html"])
        self.assertIn('src="https://example.com/a.png"', translated[0]["html"])

    def test_translate_blocks_skips_non_visible_html_text(self):
        blocks = [{"type": "html", "html": '<p>Patch Notes</p><svg><title>pulverize</title></svg><noscript>fallback</noscript>'}]
        pairs = [{"original": "Patch Notes", "translated": "补丁说明"}]

        translated = translate_blocks(loads_blocks(dumps_blocks(blocks)), pairs)

        self.assertIn("<p>补丁说明</p>", translated[0]["html"])
        self.assertIn("pulverize", translated[0]["html"])
        self.assertIn("fallback", translated[0]["html"])

    def test_polluted_html_block_translation_is_rejected(self):
        blocks = [{"type": "html", "html": "<p>A normal article paragraph.</p>"}]
        translated = [{"type": "html", "html": "<p>{}</p>".format(" ".join(["pulverize"] * 40))}]
        svc = ArticleTranslationService(engine=FakeEngine([]), sleep_func=lambda _: None)

        self.assertTrue(svc._blocks_look_polluted(blocks, translated))

    def test_translate_blocks_preserves_non_text_blocks(self):
        blocks = [
            {"type": "heading", "text": "Patch Notes", "level": 2},
            {"type": "paragraph", "text": "Class changes are live."},
            {"type": "image", "url": "https://example.com/a.png", "alt": "A"},
        ]
        pairs = [
            {"original": "Patch Notes", "translated": "补丁说明"},
            {"original": "Class changes are live.", "translated": "职业改动已上线。"},
        ]

        translated = translate_blocks(loads_blocks(dumps_blocks(blocks)), pairs)

        self.assertEqual(translated[0]["text"], "补丁说明")
        self.assertEqual(translated[1]["text"], "职业改动已上线。")
        self.assertEqual(translated[2], blocks[2])

    def test_article_blocks_match_reference_rejects_wrong_page_markers(self):
        blocks = [{"type": "paragraph", "text": "直播间 1351 人充电 个人资料 预约 收起 bilibili"}]
        reference = "Our Unholy Death Knight writer discusses class changes and tier set bonuses."

        self.assertFalse(article_blocks_match_reference(blocks, reference_text=reference))

    def test_article_blocks_match_reference_accepts_shared_article_terms(self):
        blocks = [{"type": "paragraph", "text": "Unholy Death Knight class changes and tier set bonuses are discussed."}]
        reference = "Our Unholy Death Knight writer discusses class changes and tier set bonuses."

        self.assertTrue(article_blocks_match_reference(blocks, reference_text=reference))

    def test_upload_article_html_images_replaces_link_and_removes_source_attr(self):
        html = '<a class="article-image-link" href="https://cdn.example.com/original.jpg"><picture><source media="(min-width: 800px)" srcset="https://cdn.example.com/wide.jpg 1x"><img data-source-src="https://cdn.example.com/thumb.jpg" src="https://cdn.example.com/thumb.jpg" srcset="https://cdn.example.com/thumb-2x.jpg 2x" sizes="100vw"/></picture></a>'

        with patch("botend.services.article_image_service.download_and_upload_article_image", return_value="https://oss.wowdaily.cn/portal/articles/a.jpg"):
            result = upload_article_html_images(html, article_url="https://example.com/post/1", source="blizzard_tracker")

        self.assertIn('href="https://oss.wowdaily.cn/portal/articles/a.jpg"', result)
        self.assertIn('src="https://oss.wowdaily.cn/portal/articles/a.jpg"', result)
        self.assertNotIn("data-source-src", result)
        self.assertNotIn("srcset", result)
        self.assertNotIn("sizes", result)
        self.assertIn("<picture>", result)
        self.assertIn('<source media="(min-width: 800px)"/>', result)

    def test_upload_article_html_images_removes_external_source_attr_when_src_is_already_oss(self):
        html = '<img data-source-src="https://wow.zamimg.com/uploads/screenshots/normal/1.png" sizes="100vw" src="https://oss.wowdaily.cn/portal/articles/wowhead/1.png" srcset="https://wow.zamimg.com/uploads/screenshots/normal/1@2x.png 2x"/>'

        with patch("botend.services.article_image_service.download_and_upload_article_image") as mocked_upload:
            result = upload_article_html_images(html, article_url="https://www.wowhead.com/news/test", source="wowhead")

        self.assertIn('src="https://oss.wowdaily.cn/portal/articles/wowhead/1.png"', result)
        self.assertNotIn("data-source-src", result)
        self.assertNotIn("srcset", result)
        self.assertNotIn("sizes", result)
        mocked_upload.assert_not_called()

    def test_upload_article_html_images_replaces_managed_thumbnail_with_uploaded_link_original(self):
        html = (
            '<a class="article-image-link" href="https://cdn.example.com/original.jpg">'
            '<img src="https://oss.wowdaily.cn/portal/articles/old-thumb.jpg" '
            'srcset="https://cdn.example.com/thumb-2x.jpg 2x"/></a>'
        )
        uploaded = "https://oss.wowdaily.cn/portal/articles/new-original.jpg"

        with patch(
            "botend.services.article_image_service.download_and_upload_article_image",
            return_value=uploaded,
        ) as mocked_upload:
            result = upload_article_html_images(
                html,
                article_url="https://us.forums.blizzard.com/en/wow/t/example/1",
                source="blizzard_tracker",
            )

        self.assertEqual(result.count(uploaded), 2)
        self.assertNotIn("old-thumb.jpg", result)
        self.assertNotIn("cdn.example.com", result)
        self.assertNotIn("srcset", result)
        mocked_upload.assert_called_once_with(
            "https://cdn.example.com/original.jpg",
            req=None,
            article_url="https://us.forums.blizzard.com/en/wow/t/example/1",
            source="blizzard_tracker",
        )

    def test_upload_article_images_replaces_href_only_images_and_reuses_cache(self):
        blocks = [
            {"type": "html", "html": '<a href="https://wow.zamimg.com/uploads/screenshots/normal/1.png"><img src="https://wow.zamimg.com/uploads/screenshots/normal/1.png"/></a>'},
            {"type": "html", "html": '<a href="https://wow.zamimg.com/uploads/screenshots/normal/1.png">full image</a>'},
        ]
        cache = {}

        with patch("botend.services.article_image_service.download_and_upload_article_image", return_value="https://oss.wowdaily.cn/portal/articles/wowhead/1.png") as mocked_upload:
            result = upload_article_images_in_blocks(blocks, article_url="https://www.wowhead.com/news/test", source="wowhead", upload_cache=cache)

        html_result = result[0]["html"] + result[1]["html"]
        self.assertNotIn("wow.zamimg.com", html_result)
        self.assertEqual(html_result.count("https://oss.wowdaily.cn/portal/articles/wowhead/1.png"), 3)
        self.assertEqual(mocked_upload.call_count, 1)
        self.assertEqual(cache["https://wow.zamimg.com/uploads/screenshots/normal/1.png"], "https://oss.wowdaily.cn/portal/articles/wowhead/1.png")

    def test_upload_article_images_replaces_original_html_images(self):
        blocks = [
            {
                "type": "html",
                "html": '<img src="https://oss.wowdaily.cn/portal/articles/wowhead/1.png"/>',
                "original_html": '<a href="https://wow.zamimg.com/uploads/screenshots/normal/1.png"><img src="https://wow.zamimg.com/uploads/screenshots/normal/1.png"/></a>',
            }
        ]

        with patch("botend.services.article_image_service.download_and_upload_article_image", return_value="https://oss.wowdaily.cn/portal/articles/wowhead/1.png") as mocked_upload:
            result = upload_article_images_in_blocks(blocks, article_url="https://www.wowhead.com/news/test", source="wowhead")

        self.assertNotIn("wow.zamimg.com", result[0]["original_html"])
        self.assertIn("oss.wowdaily.cn", result[0]["original_html"])
        self.assertEqual(mocked_upload.call_count, 1)

    @override_settings(PROXY_CONFIG={"http": "http://proxy.example:8883", "https": "http://proxy.example:8883"})
    def test_fetch_image_response_inherits_proxy_from_enabled_monitor_task(self):
        class FakeSession:
            proxies = {}

            def __init__(self):
                self.calls = []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return object()

        class FakeTask:
            proxy_enabled = True

        class FakeReq:
            def __init__(self):
                self.s = FakeSession()
                self.current_task = FakeTask()

            def get_header(self, url, cookies, ext=None):
                return {"User-Agent": "Fake", **(ext or {})}

        req = FakeReq()
        _fetch_image_response("https://wow.zamimg.com/uploads/screenshots/normal/1.png", req=req)

        self.assertEqual(req.s.calls[0][1]["proxies"]["https"], "http://proxy.example:8883")
        self.assertIn("image/", req.s.calls[0][1]["headers"]["Accept"])

    @override_settings(PROXY_CONFIG={"http": "http://proxy.example:8883", "https": "http://proxy.example:8883"})
    def test_fetch_image_response_does_not_add_proxy_when_monitor_task_disabled(self):
        class FakeSession:
            proxies = {}

            def __init__(self):
                self.calls = []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return object()

        class FakeTask:
            proxy_enabled = False

        class FakeReq:
            def __init__(self):
                self.s = FakeSession()
                self.current_task = FakeTask()

        req = FakeReq()
        _fetch_image_response("https://cdn.example.com/a.png", req=req)

        self.assertIsNone(req.s.calls[0][1]["proxies"])

    def test_extract_structured_article_normalizes_discourse_lightbox_structure(self):
        html = """
        <article>
          <p>Check out this image:</p>
          <div class="d-image-grid">
            <p><div class="lightbox-wrapper">
              <a class="lightbox" href="https://example.com/original.jpg" title="Screenshot">
                <img src="https://example.com/thumb.jpg" alt="Screenshot">
                <div class="meta">
                  <svg class="fa-icon" aria-hidden="true"><use href="#discourse-expand"></use></svg>
                  <span class="filename">screenshot.jpg</span>
                  <span class="informations">1920×1080 234 KB</span>
                </div>
              </a>
            </div></p>
          </div>
          <p>More text here.</p>
        </article>
        """

        blocks = extract_structured_article(html, base_url="https://example.com/post/1", source="blizzard_tracker")

        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["type"], "html")
        html_result = blocks[0]["html"]
        self.assertNotIn('class="lightbox-wrapper"', html_result)
        self.assertNotIn('class="lightbox"', html_result)
        self.assertIn('class="article-image-link"', html_result)
        self.assertIn('href="https://example.com/original.jpg"', html_result)
        self.assertIn('<img alt="Screenshot" src="https://example.com/thumb.jpg"/>', html_result)
        self.assertNotIn('class="meta"', html_result)
        self.assertNotIn('class="filename"', html_result)
        self.assertNotIn('class="informations"', html_result)
        self.assertNotIn("<svg", html_result)
        self.assertNotIn("<p><div", html_result)
        self.assertIn("More text here.", blocks_to_plain_text(blocks))

    def test_normalize_blizzard_lightbox_preserves_non_chrome_descendants(self):
        html = """
        <div class="lightbox-wrapper">
          <a class="lightbox custom-link" href="/uploads/full.jpg">
            <picture>
              <source media="(min-width: 800px)" srcset="https://cdn.example.com/full.jpg">
              <img src="https://example.com/thumb.jpg" alt="Screenshot">
            </picture>
            <span class="credit">Artist credit</span>
            <div class="meta"><span class="filename">screenshot.jpg</span></div>
          </a>
          <figcaption>Meaningful caption</figcaption>
        </div>
        <div class="d-image-grid">
          <div class="lightbox-wrapper"><span>Fallback body without an image</span></div>
        </div>
        """

        result = normalize_blizzard_tracker_html_fragment(html)

        self.assertNotIn("lightbox-wrapper", result)
        self.assertNotIn('class="meta"', result)
        self.assertIn('class="custom-link article-image-link"', result)
        self.assertIn("<picture>", result)
        self.assertIn("Artist credit", result)
        self.assertIn("Meaningful caption", result)
        self.assertIn("Fallback body without an image", result)
