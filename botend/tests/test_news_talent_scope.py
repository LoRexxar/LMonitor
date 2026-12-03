import json
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from botend.models import WowTalentNodeMetadata, WowTalentVersion
from botend.services.article_content_service import html_block_text_nodes
from botend.services.article_translation_service import ArticleTranslationService
from botend.services.news_talent_scope import plain_scopes
from botend.services.wow_news_glossary_service import TRUSTED_NEWS_TERM_EVIDENCE_PREFIX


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
