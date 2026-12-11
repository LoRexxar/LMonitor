import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.test import SimpleTestCase, TestCase, override_settings

from botend.models import (WowSpecSpellMapSnapshot, WowSpellSnapshot, WowSpellSnapshotState, WowTalentNodeMetadata,
                           WowTalentVersion, WowWagoMonitorState)
from botend.services.article_content_service import blocks_to_plain_text, dumps_blocks, html_block_text_nodes, loads_blocks
from botend.services.article_translation_service import ArticleTranslationService
from botend.services.news_talent_scope import plain_scopes, protect_units
from botend.services.ptr_news_spell_names import prepare_ptr_news_spell_names
from botend.services.wow_news_glossary_service import TRUSTED_NEWS_TERM_EVIDENCE_PREFIX, WowNewsGlossary


class EchoInputs:
    """No provider: a Chinese name can appear only through real token restoration."""
    def __init__(self):
        self.batches = []

    def available(self):
        return True

    def send_message(self, prompt, *, max_tokens):
        source = prompt.split('\n\n')[-1]
        if not source.startswith('输入JSON：\n'):
            return source
        batch = json.loads(source.split('\n', 1)[1])
        self.batches.append(batch)
        return json.dumps(batch)


class PlainHeroSubtreeTests(SimpleTestCase):
    def test_subtree_keeps_only_its_parent_class(self):
        sentence = 'The one button rotation now uses Shiv as a rotational generator when you have the Season 3 class set bonus.'
        for path, expected in [
            (['Hero Talents', 'Trickster'], ('Rogue', 'Assassination')),
            (['Hero Talents', 'Colossus'], ('', '')),  # Warrior subtree
            (['Hero Talents', 'World Events'], ('', '')),
            (['World Events', 'Hero Talents', 'Trickster'], ('', '')),
        ]:
            with self.subTest(path=path):
                lines = ['ROGUE', *path, 'Outlaw', 'Disorienting Strikes no longer reduces the cooldown of Killing Spree.',
                         'Assassination', sentence]
                self.assertEqual(list(plain_scopes(lines))[-1], expected)


    def test_second_hero_tree_requires_unbroken_class_and_spec_evidence(self):
        for path, expected in [
            (['Hero Talents', 'Archon', 'Shadow'], ('Priest', 'Discipline')),
            (['Shadow'], ('', '')),
            (['Hero Talents', 'Archon', 'Holy'], ('', '')),  # Not a Voidweaver spec.
            (['Hero Talents', 'Archon', 'Shadow', 'NPCs:'], ('', '')),
        ]:
            with self.subTest(path=path):
                units = ['PRIEST', *path, 'Voidweaver', 'Shadow', 'Discipline', 'Atonement healing reduced by 15%.']
                self.assertEqual(list(plain_scopes(units))[-1], expected)


class CoordinatedTalentTests(SimpleTestCase):
    def test_feedback_in_testing_lists_preserves_the_spell_reading_elsewhere(self):
        glossary = WowNewsGlossary.from_trusted_pairs([('Feedback', '反噬')])
        for source, expected in (
            ('Testing, bug reports, and feedback.', 'Testing, bug reports, and 反馈.'),
            ('We welcome bug reports and feedback.', 'We welcome bug reports and 反馈.'),
            ('Testing, feedback, and bug reports.', 'Testing, 反馈, and bug reports.'),
            ('Feedback: Dungeon Testing', '反馈: Dungeon Testing'),
            ('Feedback: Developers’ notes: further testing is planned.', '反噬: Developers’ notes: further testing is planned.'),
            ('Feedback deals damage.', '反噬 deals damage.'),
        ):
            with self.subTest(source=source):
                protected, = protect_units(glossary, [source], [('', '')])
                self.assertEqual(glossary.restore(protected.text, protected.replacements), expected)

    @patch('botend.services.news_talent_scope._scoped_spell_terms', return_value={})
    def test_only_observed_skill_phrases_restore_central_names(self, _scoped_spells):
        guardian, disc = ('Druid', 'Guardian'), ('Priest', 'Discipline')
        names = [(*guardian, 'Maul', '重殴'), (*guardian, 'Raze', '摧折'), (*guardian, 'Ravage', '毁灭'),
                 (*disc, 'Atonement', '救赎')]
        bonus = '2-Set Bonus: Maul/Raze and Ravage deal 20% increased damage.'
        proc = '4-Set Bonus: After collecting 5 shards, your next Maul/Raze or Ravage unleashes them.'
        note = 'Developers’ notes: making Atonement fall off less sharply in raid, spreading Atonements. Quickly ramp up Atonements.'
        ordinary = 'Developers’ notes: selling Atonements and spreading Rumors.'
        cases = [(guardian, bonus, bonus.replace('Maul/Raze and Ravage', '重殴/摧折 and 毁灭')),
                 (guardian, proc, proc.replace('Maul/Raze or Ravage', '重殴/摧折 or 毁灭')),
                 (disc, note, note.replace('Atonements', '救赎').replace('Atonement', '救赎')),
                 (guardian, ordinary, ordinary), (disc, ordinary, ordinary), (('', ''), note, note),
                 (('Druid', 'Feral'), bonus, bonus), (guardian, 'Visit Maul/Raze and Ravage.', 'Visit Maul/Raze and Ravage.')]
        with patch('botend.services.news_talent_scope._name_candidate_queries', return_value=[names]):
            for scope, text, expected in cases:
                with self.subTest(scope=scope, text=text):
                    g = WowNewsGlossary.empty()
                    protected, = protect_units(g, [text], [scope])
                    self.assertEqual(g.restore(protected.text, protected.replacements), expected)
            g = WowNewsGlossary([], blocked_terms=['Atonement'])
            protected, = protect_units(g, [note], [disc])
            self.assertEqual(protected.text, note)


class NewsTalentScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        retail = WowTalentVersion.objects.create(key='scope-retail', branch='retail', is_active=True, is_default_player_tree=True)
        for n, (spec, name, zh) in enumerate([
            ('Arms', 'Ravager', '破坏者'), ('Protection', 'Ravager', '破坏者'),
            ('Fury', 'Rampage', '暴怒'), ('Fury', 'Recklessness', '鲁莽'),
            ('Protection', 'Phalanx', '英武方阵'), ('Protection', 'Phalanx', '英武方阵'),
            ('Fury', 'Surge', '涌动'), ('Protection', 'Surge', '激涌'),
            ('Protection', 'Clash', '冲撞'), ('Protection', 'Clash', '碰撞'),
        ], 1):
            WowTalentNodeMetadata.all_objects.create(talent_version=retail, class_name='Warrior', spec_name=spec,
                                                      node_id=n, spell_id=n, name=name, name_zh=zh)
        WowTalentNodeMetadata.all_objects.create(talent_version=retail, localization_only=True, name_kind='phrase',
                                                  reference_id=99, name='Phalanx', name_zh='法拉克斯',
                                                  localization_evidence=TRUSTED_NEWS_TERM_EVIDENCE_PREFIX + 'NPC')
        WowTalentNodeMetadata.all_objects.create(talent_version=retail, localization_only=True, name_kind='phrase',
                                                  reference_id=100, name='Clash', name_zh='克拉什',
                                                  localization_evidence=TRUSTED_NEWS_TERM_EVIDENCE_PREFIX + 'NPC')

    def setUp(self):
        self.engine = EchoInputs()
        self.service = ArticleTranslationService(engine=self.engine, sleep_func=lambda _: None)

    def test_tuning_effects_use_stacks_summons_and_observed_punctuation(self):
        build = '12.2.0.71371'
        version = WowTalentVersion.objects.create(key='verified-ptr-tuning', branch='ptr', is_active=True)
        WowTalentNodeMetadata.all_objects.create(talent_version=version, class_name='Warlock',
            spec_name='Affliction', spell_id=980, node_id=96572, name='Agony', name_zh='痛楚')
        WowTalentNodeMetadata.all_objects.create(talent_version=version, class_name='Shaman',
            spec_name='Enhancement', spell_id=114051, node_id=96573, name='Ascendance', name_zh='升腾')
        WowSpellSnapshotState.objects.create(branch='wowxptr', locale='zhCN', snapshot_build=build)
        for sid, name, chinese in (
            (384444, "Thorim's Invocation", '托里姆的祈咒'), (110001, 'Comet', '彗星'),
            (110002, 'Shadowflame Weapon', '暗影烈焰武器'), (110003, 'Shadow Conduit Totem', '暗影传导图腾'),
        ):
            WowSpellSnapshot.objects.create(spell_id=sid, branch='wowxptr', locale='zhCN', snapshot_build=build,
                                            name=name, name_zh=chinese)
        leaves = [
            ('Warlock', 'Affliction', 'Fixed an issue for each stack of Agony.', '痛楚'),
            ('Mage', 'Frost', 'Damage of Comet summoned by the 4-set bonus.', '彗星'),
            ('Shaman', 'Enhancement', 'Interface with Thorim’s Invocation or Shadowflame weapon imbued.', '托里姆的祈咒'),
            ('Shaman', 'Restoration', 'Shadow Conduit Totems no longer occupy a slot.', '暗影传导图腾'),
            ('Shaman', 'Enhancement', 'Ascendance secondary effect changed while Ascendance is not active.', '升腾'),
        ]
        plain = '\n'.join(value for cls, spec, source, _ in leaves for value in (cls.upper(), spec, source))
        article = SimpleNamespace(title='PTR Class Adjustments', content=plain)
        glossary = self.service._glossary_for_article(article, branch='ptr')
        rendered = json.loads(self.service.translate_content(plain, glossary=glossary, branch='ptr'))
        for (_, _, _, expected), result in zip(leaves, rendered[2::3]):
            self.assertIn(expected, result['translated'])
        self.assertIn('暗影烈焰武器', rendered[8]['translated'])
        self.assertEqual(rendered[-1]['translated'].count('升腾'), 2)
        untouched = self.service.translate_content('A comet crossed the sky.\nVisit Agony in town.',
                                                   glossary=glossary, branch='ptr')
        self.assertEqual([row['translated'] for row in json.loads(untouched)],
                         ['A comet crossed the sky.', 'Visit Agony in town.'])

    def test_linked_spell_uses_exact_current_branch_id_and_preserves_anchor(self):
        WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', build='12.2.0.71371')
        WowWagoMonitorState.objects.create(branch='wowt', locale='enUS', build='12.1.7.71238')
        for branch, build, chinese in (('wowxptr', '12.2.0.71371', '升腾'),
                                       ('wowt', '12.1.7.71238', '另一测试服译名'),
                                       ('wow', '12.1.7.71401', '正式译名')):
            WowSpellSnapshotState.objects.create(branch=branch, locale='zhCN', snapshot_build=build)
            WowSpellSnapshot.objects.create(branch=branch, locale='zhCN', snapshot_build=build, spell_id=114051,
                                            name='Ascendance', name_zh=chinese)
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', snapshot_build='12.2.0.71330',
                                        spell_id=114052, name='Ascendance', name_zh='过期译名')
        html = ('<p><a href="https://www.wowhead.com/spell=114051">Ascendance</a> plus '
                '<a href="https://www.wowhead.com/spell=114052">Ascendance</a> and '
                '<a href="https://www.wowhead.com/spell=114051">Review</a> and '
                '<a href="https://www.wowhead.com/ptr/spell=114051">Ascendance</a>.</p>')
        for branch, expected in (('ptr', '升腾'), ('retail', '正式译名')):
            blocks, = self.service.translate_content_blocks([{'type': 'html', 'html': html}],
                                                           glossary=WowNewsGlossary.empty(), branch=branch)
            links = BeautifulSoup(blocks['html'], 'html.parser').select('a')
            self.assertEqual([a.get_text() for a in links], [expected, 'Ascendance', 'Review', '另一测试服译名'])
            self.assertEqual([a['href'] for a in links], [
                'https://www.wowhead.com/spell=114051', 'https://www.wowhead.com/spell=114052',
                'https://www.wowhead.com/spell=114051', 'https://www.wowhead.com/ptr/spell=114051',
            ])

    def test_ptr_link_current_name_wins_and_missing_evidence_leaves_the_label_to_translation(self):
        current, previous = '12.2.0.71371', '12.2.0.71330'
        WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', build=current)
        WowSpellSnapshotState.objects.create(branch='wowxptr', locale='zhCN', snapshot_build=previous)
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', snapshot_build=previous, spell_id=44425,
                                        name='Arcane Barrage', name_zh='旧奥术译名')
        glossary = WowNewsGlossary.from_trusted_pairs([('Arcane Barrage', '旧奥术译名')])
        href = 'https://www.wowhead.com/ptr-2/spell=44425/arcane-barrage'
        for evidence, explicit, pinned in (([], '', False), ([(62, 44425, 'Arcane Barrage', '奥术弹幕')], '', True),
                ([(62, 44425, 'Arcane Barrage', '奥术弹幕')], f'?build={previous}', False)):
            received = []

            def provider(prompt, **kwargs):
                inputs = json.loads(prompt.rsplit('输入JSON：\n', 1)[-1])
                received.extend(inputs)
                number = '11' if len(received) == 1 else '10'
                return json.dumps([text.replace('Arcane Barrage', '奥术弹幕').replace(
                    ' damage increased by 10%.', f'伤害提高了{number}%。') for text in inputs])

            self.engine.send_message = provider
            url = href + explicit
            html = f'<p><a href="{url}" target="_blank"><strong>Arcane Barrage</strong></a> damage increased by 10%.</p>'
            with self.subTest(evidence=evidence, explicit=explicit), patch(
                'botend.services.news_talent_scope.current_ptr_news_names', return_value=evidence,
            ) as index:
                block, = self.service.translate_content_blocks([{'type': 'html', 'html': html}],
                                                                glossary=glossary, branch='ptr', bluepost=True)
                index.assert_any_call(current)
                anchor = BeautifulSoup(block['html'], 'html.parser').a
                self.assertEqual((anchor['href'], anchor['target'], anchor.strong.get_text()), (url, '_blank', '奥术弹幕'))
                self.assertEqual(anchor.parent.get_text(), '奥术弹幕伤害提高了10%。')
                self.assertEqual(len(received), 2)
                self.assertEqual('WOWTERM_' in received[-1], pinned)

    def test_ptr_link_node_fallback_keeps_unverified_label_unpinned(self):
        current = '12.2.0.71371'
        WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', build=current)
        href = 'https://www.wowhead.com/ptr-2/spell=44425/arcane-barrage'
        html = f'<p><a href="{href}">Arcane Barrage</a> damage increased by 10%.</p>'
        glossary = WowNewsGlossary.from_trusted_pairs([('Arcane Barrage', '旧奥术译名')])
        nodes = []

        def provider(prompt, **kwargs):
            texts = json.loads(prompt.rsplit('输入JSON：\n', 1)[-1])
            if any('TAG_' in text for text in texts):
                return json.dumps(['完整标签被省略。'] * len(texts))
            nodes.extend(texts)
            return json.dumps([text.replace('Arcane Barrage', '奥术弹幕').replace(
                'damage increased by 10%.', '伤害提高了10%。') for text in texts])

        self.engine.send_message = provider
        with patch('botend.services.news_talent_scope.current_ptr_news_names', return_value=[]):
            block, = self.service.translate_content_blocks([{'type': 'html', 'html': html}],
                                                            glossary=glossary, branch='ptr', bluepost=True)
        anchor = BeautifulSoup(block['html'], 'html.parser').a
        self.assertIn('Arcane Barrage', nodes)
        self.assertEqual((anchor['href'], anchor.get_text()), (href, '奥术弹幕'))
        self.assertIn('伤害提高了10%。', anchor.parent.get_text())

    def test_retranslation_replaces_only_unsupported_old_spell_and_feedback_readings(self):
        build = '12.2.0.71371'
        WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', build=build)
        WowSpellSnapshotState.objects.create(branch='wowxptr', locale='zhCN', snapshot_build=build)
        for sid, name, zh in ((44425, 'Arcane Barrage', '奥术弹幕'), (5143, 'Arcane Missiles', '奥术飞弹'),
                              (1250934, 'Arcane Barrage', '构造体弹幕')):
            WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', spell_id=sid, snapshot_build=build,
                                            name=name, name_zh=zh)
        for branch, snapshot_build, sid in (('wowxptr', build, 44425), ('wowxptr', '12.2.0.71330', 1250934),
                                            ('wow', build, 1250934)):
            WowSpecSpellMapSnapshot.objects.create(branch=branch, locale='enUS', spell_id=sid, spec_id=62,
                                                   snapshot_build=snapshot_build)
        html = ('<ul><li><strong>MAGE</strong><ul><li><strong>Arcane</strong><ul>'
                '<li>Arcane Barrage damage increased by 10%.</li>'
                '<li>Arcane Missiles still has the same name.</li></ul></li></ul></li></ul>'
                '<p>Please submit feedback here: <a href="/topic/17">Tier Set Design</a>。</p>')
        old = (html.replace('MAGE', '法师').replace('Arcane</strong>', '奥术</strong>')
               .replace('Arcane Barrage damage increased by 10%.', '奥术飞弹伤害提高了10%。')
               .replace('Arcane Missiles still has the same name.', '奥术飞弹仍使用相同名称。')
               .replace('Please submit feedback here:', '请在这里提交反噬：').replace('Tier Set Design', '套装设计'))
        source = [{'type': 'html', 'html': html}]
        glossary = self.service._glossary_for_article(SimpleNamespace(title='PTR Notes', content=blocks_to_plain_text(source)),
                                                       branch='ptr')
        submitted = []

        def translate(prompt, **kwargs):
            inputs = json.loads(prompt.rsplit('输入JSON：\n', 1)[-1])
            submitted.extend(inputs)
            return json.dumps([value.replace(' damage increased by 10%.', '伤害提高了10%。')
                               .replace('Please submit ', '请提交').replace(' here:', '：')
                               .replace('Tier Set Design', '套装设计') for value in inputs])

        self.engine.send_message = translate
        stats = {}
        translated, = self.service.translate_content_blocks(source, glossary=glossary, branch='ptr', bluepost=True,
            previous_blocks=[{'type': 'html', 'html': old, 'original_html': html}], diagnostics=stats)
        output = BeautifulSoup(translated['html'], 'html.parser')
        self.assertEqual(len(submitted), 2, (submitted, stats, output.get_text()))
        self.assertEqual(stats['unresolved'], {})
        self.assertIn('奥术弹幕伤害提高了10%。', output.get_text())
        self.assertIn('奥术飞弹仍使用相同名称。', output.get_text())
        self.assertIn('请提交反馈：', output.get_text())
        self.assertEqual((output.a['href'], output.a.get_text()), ('/topic/17', '套装设计'))

    def test_ptr_index_supplies_names_without_current_locale_rows_and_rejects_other_builds(self):
        build = '12.2.0.71371'
        monitor = WowWagoMonitorState.objects.create(branch='wowxptr', locale='enUS', build=build)
        inputs = {('SpecializationSpells', 'enUS'): [{'ID': '6911', 'SpecID': '62', 'SpellID': '44425'}],
                  ('Spell', 'enUS'): [{'ID': '44425', 'Name_lang': 'Arcane Barrage'}],
                  ('Spell', 'zhCN'): [{'ID': '44425', 'Name_lang': '奥术弹幕'}]}
        source = SimpleNamespace(table=lambda table, locale, **kwargs: inputs[table, locale], manifest={
            key: {'sha256': str(index) * 64} for index, key in enumerate(('SpecializationSpells.enUS', 'Spell.enUS', 'Spell'))
        })
        text = 'Arcane Barrage damage increased by 10%.'
        glossary = WowNewsGlossary.empty()

        def read(branch, spec):
            result, = protect_units(glossary, [text], [('Mage', spec)], branch=branch)
            return glossary.restore(result.text, result.replacements)

        with TemporaryDirectory() as folder, override_settings(BASE_DIR=Path(folder)), patch(
            'botend.services.ptr_news_spell_names.WagoJournalSource', return_value=source,
        ):
            self.assertEqual(read('ptr', 'Arcane'), text)
            report = prepare_ptr_news_spell_names(build, folder, apply=True)
            self.assertEqual(report['terms'], 1)
            self.assertEqual(read('ptr', 'Arcane'), '奥术弹幕 damage increased by 10%.')
            self.assertEqual(read('ptr', 'Fire'), text)
            self.assertEqual(read('retail', 'Arcane'), text)
            monitor.build = '12.2.0.71330'
            monitor.save(update_fields=['build'])
            self.assertEqual(read('ptr', 'Arcane'), text)

    def test_bluepost_fury_set_bonus_repairs_a_retained_source_row(self):
        version = WowTalentVersion.objects.create(key='bluepost-ptr', branch='ptr', is_active=True)
        WowTalentNodeMetadata.all_objects.create(
            talent_version=version, class_name='Warrior', spec_name='Fury',
            node_id=9620, spell_id=184367, name='Rampage', name_zh='暴怒',
        )
        line = 'Midnight Season 3 2-piece set bonus: Fixed the trigger when Rampage hit multiple targets.'
        original = [{'type': 'html', 'html':
            '<ul><li><strong>WARRIOR</strong><ul><li><strong>Fury</strong>'
            f'<ul><li>{line}</li></ul></li></ul></li></ul>'
            '<p>官方说明：<a href="/updates" data-id="9">Read patch notes</a>。</p>'
            '<p>官方中文原文保持原样。</p><p>The festival crowd went on a rampage.</p>'}]
        partial = [{'type': 'html', 'html': original[0]['html'].replace('WARRIOR', '战士').replace('Fury', '狂怒')}]
        article = SimpleNamespace(
            source='blizzard_tracker', title='PTR Development Notes', title_cn='测试服开发笔记',
            content=blocks_to_plain_text(original),
            content_cn=json.dumps([{'original': line, 'translated': '已有旧译文'}]),
            content_blocks=dumps_blocks(original), content_blocks_cn=dumps_blocks(partial), save=lambda **_: None,
        )
        glossary = WowNewsGlossary([('Rampage', '另一个读法')], controlled_terms=['Rampage'])
        service = ArticleTranslationService(engine=self.engine, sleep_func=lambda _: None, glossary=glossary)
        attempts = []

        def translate_unit(value):
            self.assertNotIn('官方中文原文保持原样。', value)
            if 'set bonus' in value:
                self.assertNotIn('Rampage', value)
                attempts.append(value)
                term = value.split('when ')[1].split(' ')[0]
                return value if len(attempts) == 1 else f'第3赛季两件套：修正{term}命中多个目标时的触发。'
            if 'went on a rampage' in value:
                self.assertNotIn('WOWTERM_', value)
                return '节日期间，人群到处闹事。'
            return value.replace('Read patch notes', '阅读更新说明').replace('WARRIOR', '战士').replace('Fury', '狂怒')

        def translate(prompt, **kwargs):
            return json.dumps([translate_unit(value) for value in json.loads(prompt.rsplit('输入JSON：\n', 1)[-1])])

        self.engine.send_message = translate
        with patch.object(service, '_glossary_for_article', return_value=glossary):
            self.assertTrue(service.translate_article_fields(article))
        result = BeautifulSoup(loads_blocks(article.content_blocks_cn)[0]['html'], 'html.parser')
        self.assertEqual(len(attempts), 2)
        self.assertIn('第3赛季两件套：修正暴怒命中多个目标时的触发。', result.get_text())
        self.assertIn('暴怒', json.loads(article.content_cn)[0]['translated'])
        self.assertIn('官方中文原文保持原样。', result.get_text())
        self.assertIn('官方说明：阅读更新说明。', result.get_text())
        self.assertEqual((result.a['href'], result.a['data-id']), ('/updates', '9'))
        self.assertFalse(service.needs_translation(article))

    def test_article_routes_title_plain_and_html_to_ptr_and_isolates_forever(self):
        retail = WowTalentVersion.objects.get(key='scope-retail')
        ptr = WowTalentVersion.objects.create(key='scope-ptr', branch='ptr', is_active=True)
        for version, zh in ((retail, '正式服怒击'), (ptr, '测试服怒击')):
            for entry, name, translated in ((300, 'Procblade', zh), (301, 'Burning Sigil', zh + '印记')):
                WowTalentNodeMetadata.all_objects.create(
                    talent_version=version, class_name='Warrior', spec_name='Fury',
                    node_id=entry, spell_id=entry, name=name, name_zh=translated,
                )
        WowTalentNodeMetadata.all_objects.create(
            talent_version=retail, localization_only=True, name_kind='phrase', reference_id=302,
            name='Borrowed Time', name_zh='借来的时间',
            localization_evidence=TRUSTED_NEWS_TERM_EVIDENCE_PREFIX + '官方新闻',
        )
        WowTalentNodeMetadata.all_objects.create(
            talent_version=retail, localization_only=True, name_kind='phrase', reference_id=303,
            name='Raid Signal', name_zh='团本信号', localization_evidence='攻略候选术语',
        )
        lines = 'WARRIOR\nFury\nProcblade damage increased. Burning Sigil and Borrowed Time and Raid Signal.'
        html = ('<h2>WARRIOR</h2><h3>Fury</h3>'
                '<p>Procblade damage increased. Burning Sigil and Borrowed Time and Raid Signal.</p>')
        for title, prefix, expected in (
            ('[PTR] Fury Warrior: Procblade damage increased', '[PTR]', '测试服怒击'),
            ('Fury Warrior: Procblade damage increased in World of Warcraft: Forever', '狂怒战士', 'Procblade'),
        ):
            with self.subTest(title=title):
                article = SimpleNamespace(
                    source='wowhead', title=title, title_cn='', content=lines, content_cn='',
                    content_blocks=json.dumps([{'type': 'html', 'html': html}]), content_blocks_cn='',
                    save=lambda **fields: None,
                )
                self.assertTrue(self.service.translate_article_fields(article))
                self.assertTrue(article.title_cn.startswith(prefix))
                self.assertIn(expected, article.title_cn)
                self.assertNotIn('正式服怒击', article.title_cn)
                plain = json.loads(article.content_cn)[-1]['translated']
                structured = html_block_text_nodes(json.loads(article.content_blocks_cn)[0]['html'])[-1]
                for surface in (plain, structured):
                    self.assertIn(expected, surface)
                    self.assertIn('借来的时间', surface)
                    self.assertNotIn('正式服怒击', surface)
                    if expected == 'Procblade':
                        self.assertIn('Burning Sigil and 借来的时间 and Raid Signal', surface)
                    else:
                        self.assertIn('测试服怒击印记', surface)

    def test_rogue_set_mentions_reset_the_skill_not_another_attack(self):
        version = WowTalentVersion.objects.get(key='scope-retail')
        WowTalentNodeMetadata.all_objects.create(talent_version=version, class_name='Rogue', spec_name='Assassination',
                                                 node_id=110, spell_id=5938, name='Shiv', name_zh='毒刃')
        lines = ['Shiv damage increased by 2000%.', 'Envenom has a 6% chance per combo point to reset Shiv’s cooldown.',
                 'Each combo point spent has a 6% chance to reset the cooldown of Shiv.']
        text = '\n'.join(['ROGUE', 'Assassination', *lines]); glossary = self.service._glossary_for_article(SimpleNamespace(title='PTR', content=text))
        plain = json.loads(self.service.translate_content(text, glossary=glossary))
        html = '<h2>ROGUE</h2><h3>Assassination</h3>' + ''.join('<p>'+s+'</p>' for s in lines)
        rendered, = self.service.translate_content_blocks([{'type':'html', 'html':html}], glossary=glossary)
        for surface in [[row['translated'] for row in plain], html_block_text_nodes(rendered['html'])]:
            self.assertEqual([s.count('毒刃') for s in surface[-3:]], [1, 1, 1])

    def test_plain_scopes_survive_batching_but_not_peer_headings(self):
        lines = ['WARRIOR', 'Arms', 'Ravager’s movement speed increased by 20%.', 'Protection',
                 "Ravager's movement speed increased by 20%.", 'Apex Talents',
                 'Phalanx (Ranks 2 and 3) now increases the damage dealt by Revenge and Phalanx’s cone of damage.',
                 'Surge damage increased.', 'Clash damage increased.', 'WARRIOR', 'Fury',
                 '2-Set Bonus: Rampage has a 30% chance to unleash a Void Blast.',
                 '4-Set Bonus: During Recklessness, Rampage will always trigger a Void Blast and when Rampage triggers a Void Blast, Recklessness’ cooldown is reduced by 2 seconds.',
                 'Cast Surge, then watch the crowds surge forward.', 'They went on a rampage.',
                 'MAGE', 'Rampage damage increased.', 'World Events', 'Visit Phalanx.']
        article = SimpleNamespace(title='[PTR] Class Changes', content='\n'.join(lines))
        glossary = self.service._glossary_for_article(article)
        pairs = json.loads(self.service.translate_content(article.content, glossary=glossary))
        self.assertEqual([p['original'] for p in pairs], lines)
        result = [p['translated'] for p in pairs]
        for i, text in [(2, '破坏者'), (4, '破坏者'), (7, '激涌'), (8, 'Clash'), (10, '狂怒'), (11, '暴怒'),
                        (13, '涌动, then watch the crowds surge'), (14, 'a rampage'), (16, 'Rampage'), (18, '法拉克斯')]:
            self.assertIn(text, result[i])
        self.assertEqual(result[6].count('英武方阵'), 2)
        self.assertEqual(result[12].count('暴怒'), 2)
        self.assertEqual(result[12].count('鲁莽'), 2)
        self.assertEqual([len(b) for b in self.engine.batches], [10, 9])
        self.assertNotIn('Rampage', self.engine.batches[1][1])
        self.assertIn('法拉克斯', self.service.translate_title('Visit Phalanx', glossary=glossary))
        self.assertIn('暴怒', self.service.translate_title('[PTR] Fury Warrior: Rampage damage increased', glossary=glossary))

    def test_html_nested_scope_ends_at_list_boundary(self):
        html = ('<h4>Class Sets</h4><ul><li><strong>WARRIOR</strong><ul><li><strong>Protection</strong>'
                '<ul><li>Phalanx (Ranks 2 and 3) now increases Phalanx’s cone of damage.</li></ul></li>'
                '<li><strong>Fury</strong><ul><li>Cast Rampage.</li></ul></li></ul></li></ul>'
                '<p>Cast Rampage.</p><p>Visit <a href="/Phalanx">Phalanx</a>.</p>'
                '<p>A <strong>Warrior</strong> may visit the city.</p><p>Rampage damage increased.</p>'
                '<pre>WARRIOR</pre>')
        article = SimpleNamespace(title='PTR Notes', content='Meet Phalanx.')
        glossary = self.service._glossary_for_article(article)
        blocks = self.service.translate_content_blocks([{'type': 'html', 'html': html}], glossary=glossary)
        rendered = blocks[0]['html']
        texts = html_block_text_nodes(rendered)
        self.assertEqual(texts[3].count('英武方阵'), 2)
        self.assertEqual(texts[4:7], ['狂怒', 'Cast 暴怒.', 'Cast Rampage.'])
        self.assertIn('法拉克斯', texts)
        self.assertIn('Rampage damage increased.', texts)
        self.assertIn('href="/Phalanx"', rendered)
        self.assertIn('<pre>WARRIOR</pre>', rendered)

    def test_tier_set_labels_authorize_only_the_adjacent_spec_bonus(self):
        bonus = '<ul><li>2-Set Bonus: Phalanx damage increased.</li></ul>'
        specs = f'<ul><li><strong>Protection</strong> {bonus}</li></ul>'
        comment_spec = specs.replace('Protection', '<!--Protection-->')
        hidden_spec = specs.replace('<strong>', '<strong hidden>')
        for html in [
            f'<details>\n<summary>\nWarrior</summary>\n{specs}</details>'
            f'<details><summary>Warrior</summary>{comment_spec}</details>'
            f'<details><summary>Warrior</summary>{hidden_spec}</details>'
            f'<details><summary hidden>Warrior</summary>{specs}</details>'
            f'<details><summary>NPCs</summary>{specs}</details>',
            f'<blockquote class="wh-quote"> Warrior {specs} NPCs {specs}'
            f'<strong>Warrior</strong>{specs}</blockquote>',
        ]:
            with self.subTest(html=html):
                html += f'<h3>World Events</h3>{specs}'
                glossary = self.service._glossary_for_article(SimpleNamespace(title='PTR', content='Meet Phalanx.'))
                rendered, = self.service.translate_content_blocks([{'type': 'html', 'html': html}], glossary=glossary)
                rows = [s for s in html_block_text_nodes(rendered['html']) if s.startswith('2-Set Bonus:')]
                self.assertEqual(rows, ['2-Set Bonus: 英武方阵 damage increased.'] +
                                 ['2-Set Bonus: 法拉克斯 damage increased.'] * (html.count(bonus) - 1))

    def test_plain_peer_heading_and_ordinary_verbs_do_not_promote_npc(self):
        for label, middle in [('peer', ['World Events:']), ('inside section', []),
                              ('peer after list', ['The following talents have been removed:',
                                                   'Focused Vigor', 'World Events:'])]:
            with self.subTest(label=label):
                lines = ['WARRIOR', 'Protection', *middle, 'Phalanx now sells mounts.', 'Phalanx will sell mounts.']
                if middle:
                    # A strong skill cue distinguishes a reset from merely narrowing 'now/will'.
                    lines.append('Phalanx damage increased.')
                article = SimpleNamespace(title='PTR Notes', content='\n'.join(lines))
                glossary = self.service._glossary_for_article(article)
                rows = json.loads(self.service.translate_content(article.content, glossary=glossary))
                self.assertEqual([r['translated'] for r in rows if r['original'].startswith('Phalanx')],
                                 [s.replace('Phalanx', '法拉克斯') for s in lines if s.startswith('Phalanx')])

    def test_inline_name_uses_its_sentence_not_its_html_tag(self):
        html = ('<h2>WARRIOR</h2><h3>Protection</h3>'
                '<p>Speak to <a href="/npc">Phalanx</a> in town.</p>'
                '<p>Cast <a href="/skill">Phalanx</a>.</p>'
                '<h3>Fury</h3><p>Cast <strong>Rampage</strong>.</p>'
                '<p>Cast </p><p><strong>Rampage</strong> through town.</p>')
        article = SimpleNamespace(title='PTR Notes', content='Speak to Phalanx in town.')
        glossary = self.service._glossary_for_article(article)
        rendered, = self.service.translate_content_blocks([{'type': 'html', 'html': html}], glossary=glossary)
        self.assertEqual(html_block_text_nodes(rendered['html']), [
            '战士', '防护', 'Speak to', '法拉克斯', 'in town.', 'Cast', '英武方阵', '.',
            '狂怒', 'Cast', '暴怒', '.', 'Cast', 'Rampage', 'through town.',
        ])

    def test_scoped_terms_preserve_nested_markers_in_a_complete_sentence(self):
        html = ('<h2>WARRIOR</h2><h3>Fury</h3><p>'
                'During <strong><a href="/spell=1719">Recklessness</a></strong>, cast '
                '<span><img src="/icon.png"/><em>Rampage</em></span> after 2 seconds.</p>'
                '<p>Watch the crowds rampage.</p>')
        glossary = WowNewsGlossary.from_pairs([('Fury Warrior', '狂怒战士')])
        block, = self.service.translate_content_blocks([{'type': 'html', 'html': html}], glossary=glossary)
        whole_sentence = self.engine.batches[0][2]
        self.assertIn('⟦TAG_1⟧⟦TAG_2⟧⟦WOWTERM_001⟧⟦/TAG_2⟧⟦/TAG_1⟧', whole_sentence)
        self.assertIn('⟦TAG_3⟧⟦ATOM_4⟧⟦TAG_5⟧⟦WOWTERM_002⟧⟦/TAG_5⟧⟦/TAG_3⟧', whole_sentence)
        self.assertTrue(whole_sentence.endswith('after 2 seconds.'))
        self.assertEqual(self.engine.batches[0][3], 'Watch the crowds rampage.')
        soup = BeautifulSoup(block['html'], 'html.parser')
        self.assertEqual(soup.select_one('strong a').get_text(), '鲁莽')
        self.assertEqual(soup.select_one('span em').get_text(), '暴怒')
        self.assertEqual(soup.img['src'], '/icon.png')
