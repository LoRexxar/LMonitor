import json
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.test import SimpleTestCase, TestCase

from botend.models import WowTalentNodeMetadata, WowTalentVersion
from botend.services.article_content_service import blocks_to_plain_text, dumps_blocks, html_block_text_nodes, loads_blocks
from botend.services.article_translation_service import ArticleTranslationService
from botend.services.news_talent_scope import plain_scopes, protect_units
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
    def test_only_observed_skill_phrases_restore_central_names(self):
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
