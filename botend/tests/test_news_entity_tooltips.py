from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from botend.models import (
    BlizzardForumCategory, BlizzardForumTopic, WowArticle, WowArticlePresentation, WowItemSnapshot, WowSpellSnapshot,
    WowTalentNodeMetadata, WowTalentVersion,
)
from botend.services.article_content_service import dumps_blocks
from botend.services import article_presentation as presentation
from botend.services import news_entity_tooltips as tooltips
from botend.services.news_entity_tooltips import (
    clear_news_tooltip_cache, decorate_article_blocks_with_tooltips, decorate_legacy_pairs_with_tooltips,
)

try:
    from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
except ImportError:
    sync_playwright = None


_ICON_ROOT = 'https://oss.wowdaily.cn/news-test/'
_SPELL_LINK = 'https://www.wowhead.com/cn/spell=701/spark-burst'
_ITEM_LINK = 'https://www.wowhead.com/ptr/item=901/sea-glass-relic'


def _html(value):
    return [{'type': 'html', 'html': value}]


def _soup(blocks):
    return BeautifulSoup(''.join(block.get('html', '') for block in blocks), 'html.parser')


def _article(title='[PTR] Class Updates', **values):
    return SimpleNamespace(title=title, source='wowhead', **values)


def _spell(branch, ident, name, chinese, description, icon):
    WowSpellSnapshot.objects.create(
        branch=branch, locale='zhCN', spell_id=ident, name=name, name_zh=chinese,
        description=description, icon=_ICON_ROOT + icon + '.jpg',
    )


def _data():
    for branch, spell_source, label in [('ptr', 'wowxptr', '测试服'), ('retail', 'wow', '正式服')]:
        version = WowTalentVersion.objects.create(
            key='news-tooltip-' + branch, branch=branch, is_active=True, is_default_player_tree=True,
        )
        _spell(spell_source, 701, 'Spark Burst', '火花爆发', f'{label}火花描述', branch + '_spark')
        _spell(spell_source, 702, "Witch's Lantern", '巫师提灯', f'{label}提灯描述', branch + '_lantern')
        for cls, spec, node_id, sid in [('Warrior', 'Fury', 801, 710), ('Mage', 'Frost', 802, 711)]:
            _spell(spell_source, sid, 'Flaring', '炽涌', f'{label}{cls}描述', f'{branch}_{cls}')
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name=cls, spec_name=spec, node_id=node_id, spell_id=sid,
                name='Flaring', name_zh='炽涌', description_zh='节点备用说明',
            )
    _spell('wow', 703, 'Retail Spark', '正式服专有火花', '仅有正式服描述', 'retail_only')
    _spell('wowxptr', 704, 'Broken Token', '损坏符文', '造成 $s1 点伤害', 'ptr_broken')
    _spell('wowxptr', 705, 'Feedback', '反馈', '技能反馈描述', 'ptr_feedback')
    _spell('wowt', 706, 'Legacy Ember', '古旧余烬', '测试服历史别名描述', 'ptr_alias')
    _spell('wowxptr', 707, 'Absent Flame', '原文缺失之焰', '原文未提到', 'ptr_missing')
    _spell('wowxptr', 708, 'Healing Damage', '治疗', '普通词候选描述', 'ptr_common')
    WowItemSnapshot.objects.create(
        item_id=901, name='Sea Glass Relic', name_zh='海玻璃遗物', description_zh='正式服旧底稿',
        icon=_ICON_ROOT + 'retail_relic.jpg',
        metadata={'branch_display': {
            'ptr': {'name': 'Test Sea Glass Relic', 'name_zh': '海玻璃遗物', 'icon': _ICON_ROOT + 'ptr_relic.jpg',
                    'description_zh': '物品等级 90\n装备：触发测试服海浪。'},
            'retail': {'name': 'Sea Glass Relic', 'name_zh': '海玻璃遗物', 'icon': _ICON_ROOT + 'retail_relic.jpg',
                       'description_zh': '物品等级 80\n装备：触发正式服海浪。'},
        }},
    )
    WowItemSnapshot.objects.create(
        item_id=902, name='Incomplete Relic', name_zh='不完整遗物', description_zh='仅正式服有描述',
        icon=_ICON_ROOT + 'retail_only_relic.jpg',
        metadata={'branch_display': {'ptr': {'name': 'Incomplete Relic', 'name_zh': '不完整遗物'}}},
    )


def _saved_article(title, *, source='wowhead', channel=None, translated=None, english=None, legacy=False):
    topic = None
    if channel:
        forum_url = 'https://us.forums.blizzard.com/en/wow'
        category, _ = BlizzardForumCategory.objects.get_or_create(
            forum_url=forum_url, external_id={'test': 23, 'retail': 171}[channel],
            defaults={'name': '新闻板块', 'slug': channel, 'url': forum_url, 'game_version': channel},
        )
        topic = BlizzardForumTopic.objects.create(
            forum_url=forum_url, external_id=100 + BlizzardForumTopic.objects.count(), category=category,
        )
    return WowArticle.objects.create(
        title=title, source=source, blizzard_topic=topic,
        content_blocks=dumps_blocks(english or _html('<p>Spark Burst</p>')),
        content_blocks_cn=dumps_blocks(translated or _html(f'<a href="{_SPELL_LINK}">火花爆发</a>')) if not legacy else '',
        content_cn=dumps_blocks([{'original': 'Spark Burst', 'translated': '火花爆发'}]) if legacy else '',
    )


class NewsEntityTooltipTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        _data()

    def test_ptr_nested_spell_label_and_published_icon_keep_ptr_description(self):
        WowSpellSnapshot.objects.filter(branch='wowxptr', spell_id=701).update(icon='', name='', name_zh='',
            display_data={'default': {'name_en': 'Spark Burst', 'name_zh': '火花爆发', 'description_zh': '测试服火花描述'}})
        WowSpellSnapshot.objects.create(branch='wowt', spell_id=701, locale='enUS', name='Spark Burst', name_zh='火花爆发')
        html = f'<a href="{_SPELL_LINK}" data-wh-id="701" data-wh-entity="spell"><span>{{}}</span></a>'

        def render(source):
            return _soup(decorate_article_blocks_with_tooltips(
                _html(html.format('旧名称')), article=_article(), blocks_en=_html(html.format(source)))).a

        link = render('Spark Burst')
        self.assertEqual(link.span.text, link['data-tooltip-title'])
        self.assertEqual(link['data-tooltip-body'], '测试服火花描述')
        self.assertEqual(link.img['src'], _ICON_ROOT + 'retail_spark.jpg')
        self.assertEqual(render('Read full details').span.text, '旧名称')
        WowSpellSnapshot.objects.filter(branch='wow', spell_id=701).update(name='Different Spell')
        _spell('wow', 789, 'Spark Burst', '火花爆发', '其他技能', 'other_spark')
        self.assertIsNone(render('Spark Burst').img)

    def test_ptr_empty_snapshot_icons_use_verified_spell_file_without_importing_retail_text(self):
        for branch, locale in [('wowt', 'enUS'), ('wow', 'enUS'), ('wow', 'zhCN'),
                               ('wowxptr', 'enUS'), ('wowxptr', 'zhCN')]:
            WowSpellSnapshot.objects.create(
                spell_id=1277016, branch=branch, locale=locale, icon='',
                name='' if branch == 'wowxptr' else 'Putrefy',
                name_zh='' if (branch, locale) == ('wowxptr', 'zhCN') else '腐化',
                description='测试服说明' if branch == 'wowxptr' else '其他说明',
            )
        blocks = _html('<a href="https://www.wowhead.com/spell=1277016/putrefy"><span>腐化</span></a>')
        link = _soup(decorate_article_blocks_with_tooltips(blocks, article=_article())).a
        self.assertEqual(link['data-tooltip-body'], '测试服说明')
        self.assertEqual(link.img['src'], tooltips._icon('inv12_ability_deathknight_putrefy'))
        WowSpellSnapshot.objects.filter(spell_id=1277016, branch='wowt').update(name='Another Spell')
        self.assertIsNone(_soup(decorate_article_blocks_with_tooltips(blocks, article=_article())).img)

    def test_class_set_label_without_tooltip_retains_link_and_piece_count(self):
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='enUS', spell_id=810,
                                        name='Monk Windwalker 12.2 Class Set 4pc', name_zh='Monk Windwalker 12.2 Class Set 4pc')
        WowSpellSnapshot.objects.create(branch='wowxptr', locale='zhCN', spell_id=810, description='套装说明')
        html = ('<a data-wh-entity="spell" data-wh-id="810" href="https://www.wowhead.com/spell=810">'
                '<span>{}</span></a>')
        result = decorate_article_blocks_with_tooltips(
            _html(html.format('酒仙踏风武僧 12.2 职业套装 4件套')), article=_article(),
            blocks_en=_html(html.format('Monk Windwalker 12.2 Class Set 4pc')))
        link = _soup(result).a
        self.assertEqual(link.span.text, '踏风武僧 12.2 职业套装 4 件套')
        self.assertFalse(link.has_attr('data-tooltip-body'))

    def test_plain_spell_icon_needs_original_id_label_and_matching_released_file(self):
        row = WowSpellSnapshot.objects.create(
            branch='wow', locale='zhCN', spell_id=101546, name='Spinning Crane Kick', name_zh='神鹤引项踢',
            display_data={'default': {'icon': 'https://assets-ng.maxroll.gg/wow/icons/606543.webp'}},
            description='正式服说明不能带到测试服')
        html = ('<a data-wh-entity="spell" data-wh-id="101546" href="https://www.wowhead.com/spell=101546">'
                '<span>{}</span></a>')

        def render(original):
            return _soup(decorate_article_blocks_with_tooltips(
                _html(html.format('旧译')), article=_article(), blocks_en=_html(original))).a

        source = html.format(row.name)
        link = render(source)
        self.assertEqual(link.span.text, row.name_zh)
        self.assertEqual(link.img['src'], tooltips._icon('ability_monk_cranekick_new'))
        self.assertFalse(link.has_attr('data-guide-tooltip'))
        self.assertIsNone(render(html.format('Custom Label')).img)
        self.assertIsNone(render(source.replace('id="101546"', 'id="123"')).img)
        row.display_data = {'default': {'icon': 'https://assets-ng.maxroll.gg/wow/icons/123.webp'}}
        row.save()
        self.assertIsNone(render(source).img)

    def test_article_api_binds_forum_and_wowhead_versions_without_changing_english(self):
        for source, channel, title, version, label in [
            ('wowhead', None, '【PTR】Class Changes', 'ptr', '测试服'),
            ('wowhead', None, '[Live] Class Changes', 'retail', '正式服'),
            ('blizzard_tracker', 'test', 'Class Changes', 'ptr', '测试服'),
            ('blizzard_tracker', 'retail', 'Class Changes', 'retail', '正式服'),
            ('blizzard_tracker', 'retail', 'World of Warcraft: Forever', 'forever', ''),
            ('wowhead', None, '[无限] 更新说明', 'forever', ''),
            ('wowhead', None, '[Classic] 更新说明', 'classic', ''),
        ]:
            with self.subTest(source=source, title=title, channel=channel):
                original = _html('<p>Spark Burst</p>')
                translated = _html(f'<a href="{_SPELL_LINK}" target="_blank" rel="noreferrer">Spark Burst</a>'
                                   '<h3>战士狂怒</h3><p>炽涌</p>'
                                   f'<a href="{_ITEM_LINK}">海玻璃遗物</a>')
                original[0]['html'] += '<p>Flaring</p>'
                article = _saved_article(title, source=source, channel=channel, translated=translated, english=original)
                self.assertEqual(presentation.materialize_presentation(article.pk), 'published')
                response = self.client.get(reverse('portal_article_detail', args=[article.pk]))
                self.assertEqual(response.status_code, 200)
                data = response.json()['data']
                self.assertEqual(data['resolved_game_version'], version)
                self.assertEqual(data['tooltip_branch'], version if label else '')
                self.assertEqual(data['content_blocks'], original)
                if channel:
                    self.assertEqual(data['game_version'], channel)
                soup = _soup(data['content_blocks_cn'])
                if not label:
                    self.assertFalse(soup.select('.guide-ref, [data-guide-tooltip], [data-wow-item-tooltip]'))
                    continue
                spell, talent, item = soup.select('.guide-ref')
                self.assertEqual(spell['href'], _SPELL_LINK)
                self.assertEqual(spell['target'], '_blank')
                self.assertEqual(spell['rel'], ['noreferrer'])
                self.assertEqual(spell.get_text(), '火花爆发')
                self.assertEqual(spell['data-tooltip-body'], f'{label}火花描述')
                self.assertEqual(spell.img['src'], _ICON_ROOT + version + '_spark.jpg')
                self.assertEqual(talent['data-tooltip-body'], f'{label}Warrior描述')
                self.assertEqual(talent.img['src'], _ICON_ROOT + version + '_Warrior.jpg')
                self.assertIn(f'{label}海浪', item['data-wow-item-tooltip'])
                self.assertEqual(item.img['src'], _ICON_ROOT + version + '_relic.jpg')
                for tag in (spell, talent, item):
                    self.assertEqual(tag['data-reference-branch'], version)
                article.refresh_from_db()
                self.assertEqual(article.content_blocks_cn, dumps_blocks(translated))

    def test_text_anchors_context_and_dom_boundaries(self):
        english = _html('<p>fLaRiNg, spark burst, Witch’s <em>Lantern</em>, Feedback, Healing Damage, '
                        'Test Sea Glass Relic, Legacy Ember and Broken Token.</p>')
        translated = _html(
            '<p>炽涌 反馈 治疗 伤害 平衡 原文缺失之焰。</p>'
            '<h2>战士</h2><ul><li><strong>狂怒</strong><ul><li>炽涌</li></ul></li></ul>'
            '<h3>冰霜法师</h3><p>炽涌、火花爆发、巫师提灯、海玻璃遗物、古旧余烬、损坏符文。</p>'
            '<h2>火花爆发</h2><h4>火花爆发</h4><a href="https://example.org/">火花爆发</a>'
            f'<pre><a href="{_SPELL_LINK}">火花爆发</a></pre><code>火花爆发</code>'
            '<button>火花爆发</button><span class="guide-ref">火花爆发</span>'
            f'<a href="{_SPELL_LINK.replace("www.wowhead.com", "www.wowhead.com.example.org")}">外站</a>'
            '<a href="https://www.wowhead.com/spell=703">正式服专有火花</a>'
            '<a href="https://www.wowhead.com/item=902">不完整遗物</a>'
        )
        result = decorate_article_blocks_with_tooltips(translated, article=_article(), blocks_en=english)
        soup = _soup(result)
        refs = soup.select('[data-reference-kind]')
        self.assertEqual([(ref.get_text(), ref['data-reference-kind']) for ref in refs], [
            ('炽涌', 'talent'), ('炽涌', 'talent'), ('火花爆发', 'spell'), ('巫师提灯', 'spell'),
            ('海玻璃遗物', 'item'), ('古旧余烬', 'spell'),
        ])
        self.assertEqual([ref['data-tooltip-body'] for ref in refs[:2]], ['测试服Warrior描述', '测试服Mage描述'])
        self.assertEqual(refs[2]['tabindex'], '0')
        self.assertEqual(refs[2]['role'], 'button')
        self.assertFalse(soup.select('h2 [data-reference-id], h4 [data-reference-id], pre [data-reference-id]'))
        self.assertNotIn('$s1', result[0]['html'])
        self.assertFalse(_soup(translated).select('[data-reference-id]'))
        self.assertEqual(decorate_article_blocks_with_tooltips(result, article=_article(), blocks_en=english), result)

    def test_plain_and_legacy_text_is_escaped_and_disabled_branches_do_not_query(self):
        translated = [{'type': kind, 'text': '火花爆发 <em>原样</em>'}
                      for kind in ('paragraph', 'list_item', 'quote')]
        result = decorate_article_blocks_with_tooltips(translated, article=_article(), content_en='spark burst')
        self.assertEqual(len(_soup(result).select('.guide-ref')), 3)
        self.assertIn('&lt;em&gt;原样&lt;/em&gt;', result[0]['html'])
        self.assertNotIn('html', translated[0])
        pair = {'original': 'Spark Burst', 'translated': '火花爆发 <em>原样</em>'}
        translated_pairs = decorate_legacy_pairs_with_tooltips([pair], article=_article())
        self.assertEqual(translated_pairs[0]['translated'], pair['translated'])
        self.assertIn('&lt;em&gt;', translated_pairs[0]['translated_html'])
        article = _saved_article('[PTR] Legacy', legacy=True)
        presentation.materialize_presentation(article.pk)
        data = self.client.get(reverse('portal_article_detail', args=[article.pk])).json()['data']
        self.assertIn('data-reference-branch="ptr"', data['content_cn'][0]['translated_html'])
        no_original = _html(f'<p>火花爆发</p><a href="{_SPELL_LINK}">火花爆发</a>')
        direct = decorate_article_blocks_with_tooltips(no_original, article=_article())
        self.assertEqual(len(_soup(direct).select('.guide-ref')), 1)
        for article in (_article('[无限] 更新'), _article('[Classic] Updates'), SimpleNamespace()):
            with self.assertNumQueries(0):
                self.assertEqual(decorate_article_blocks_with_tooltips(no_original, article=article), no_original)
                self.assertEqual(decorate_legacy_pairs_with_tooltips([pair], article=article), [pair])

    def test_modern_article_leaves_legacy_pairs_unprocessed(self):
        article = _saved_article('[PTR] Modern')
        pairs = [{'original': 'Spark Burst', 'translated': '火花爆发'}]
        article.content_cn = dumps_blocks(pairs)
        article.save(update_fields=['content_cn'])
        self.assertEqual(presentation.materialize_presentation(article.pk), 'published')
        with patch('botend.services.news_entity_tooltips.decorate_legacy_pairs_with_tooltips') as legacy:
            response = self.client.get(reverse('portal_article_detail', args=[article.pk]))
        self.assertEqual(response.status_code, 200)
        legacy.assert_not_called()
        self.assertEqual(response.json()['data']['content_cn'], pairs)
        self.assertEqual(len(_soup(response.json()['data']['content_blocks_cn']).select('.guide-ref')), 1)

    def test_fallback_retry_and_metadata_change_leave_last_good_presentation_reliable(self):
        article = _saved_article('[PTR] Testing')
        url = reverse('portal_article_detail', args=[article.pk])
        with patch.object(tooltips, '_branch_index', side_effect=AssertionError('GET 不读取词表')), self.assertNumQueries(1):
            initial = self.client.get(url).json()['data']
        self.assertFalse(_soup(initial['content_blocks_cn']).select('.guide-ref'))
        with patch.object(presentation, 'build_presentation', side_effect=RuntimeError('temporary')):
            self.assertEqual(presentation.materialize_presentation(article.pk), 'failed')
        job = WowArticlePresentation.objects.get(pk=article.pk)
        self.assertEqual(job.failures, 1)
        self.assertGreater(job.due_at, timezone.now())
        WowArticlePresentation.objects.filter(pk=article.pk).update(due_at=timezone.now())
        self.assertEqual(presentation.process_pending_presentations(), ['published'])
        published = WowArticlePresentation.objects.get(pk=article.pk)
        WowSpellSnapshot.objects.filter(spell_id=701).update(description='下一版本描述')
        article.author = '更新作者'
        article.save(update_fields=['author'])
        ready = presentation.article_presentation_rows(WowArticle.objects).get(pk=article.pk)
        for field in WowArticle.PRESENTATION_FIELDS:
            self.assertIn(field, ready.get_deferred_fields())
            self.assertIsNone(getattr(ready, f'fallback_{field}'))
        with (patch.object(presentation, '_base_body', side_effect=AssertionError('应直读成品')),
              patch.object(presentation, 'body_digest', side_effect=AssertionError('GET 不应计算正文摘要')),
              self.assertNumQueries(1)):
            saved = self.client.get(url).json()['data']
        self.assertEqual(saved['author'], '更新作者')
        self.assertEqual(_soup(saved['content_blocks_cn']).select_one('.guide-ref')['data-tooltip-body'], '测试服火花描述')
        self.assertEqual(WowArticlePresentation.objects.get(pk=article.pk).generation, published.generation)
        article.save(update_fields=['content_blocks_cn'])
        article.author = '更新作者二'
        article.save()
        self.assertEqual(WowArticlePresentation.objects.get(pk=article.pk).generation, published.generation)
        presentation.enqueue_presentation(article.pk)
        with patch.object(presentation, 'build_presentation', side_effect=AssertionError('同版不得重做')):
            self.assertEqual(presentation.process_pending_presentations(), ['unchanged'])
        self.assertEqual(WowArticlePresentation.objects.get(pk=article.pk).document, published.document)

    def test_history_preview_idempotency_and_concurrent_body_change(self):
        article = _saved_article('[PTR] Testing')
        WowArticlePresentation.objects.filter(pk=article.pk).delete()
        output = StringIO()
        call_command('materialize_portal_articles', through_id=article.pk, stdout=output)
        self.assertFalse(WowArticlePresentation.objects.filter(pk=article.pk).exists())
        call_command('materialize_portal_articles', ids=str(article.pk), apply=True, stdout=output)
        self.assertIn('已定稿 1', output.getvalue())
        with patch.object(presentation, 'build_presentation') as build:
            call_command('materialize_portal_articles', ids=str(article.pk), apply=True, stdout=output)
            build.assert_not_called()
        previous = WowArticlePresentation.objects.get(pk=article.pk)
        article.content_blocks_cn = dumps_blocks(_html('<p>第二版火花爆发</p>'))
        article.save(update_fields=['content_blocks_cn'])
        build_real = presentation.build_presentation

        def edit_mid_build(snapshot_article):
            article.content_blocks_cn = dumps_blocks(_html('<p>第三版火花爆发</p>'))
            article.save(update_fields=['content_blocks_cn'])
            return build_real(snapshot_article)

        with patch.object(presentation, 'build_presentation', side_effect=edit_mid_build):
            self.assertEqual(presentation.materialize_presentation(article.pk), 'deferred')
        self.assertEqual(WowArticlePresentation.objects.get(pk=article.pk).document, previous.document)
        url = reverse('portal_article_detail', args=[article.pk])
        self.assertIn('第三版', self.client.get(url).json()['data']['content_blocks_cn'][0]['html'])
        self.assertEqual(presentation.process_pending_presentations(), ['published'])
        self.assertIn('第三版', self.client.get(url).json()['data']['content_blocks_cn'][0]['html'])

    def test_queryset_body_updates_invalidate_finalized_reads(self):
        article = _saved_article('[PTR] Testing')
        url = reverse('portal_article_detail', args=[article.pk])
        self.assertEqual(presentation.materialize_presentation(article.pk), 'published')
        rows = WowArticle.objects.filter(pk=article.pk)
        rows.update(content_blocks_cn=dumps_blocks(_html('<p>正文批改</p>')))
        with self.assertNumQueries(1):
            self.assertIn('正文批改', self.client.get(url).json()['data']['content_blocks_cn'][0]['html'])
        self.assertEqual(presentation.materialize_presentation(article.pk), 'published')
        article.content_blocks_cn = dumps_blocks(_html('<p>正文再更新</p>'))
        WowArticle.objects.bulk_update([article], ['content_blocks_cn'])
        WowArticlePresentation.objects.filter(pk=article.pk).update(due_at=None, failures=5)
        with self.assertNumQueries(1):
            self.assertIn('正文再更新', self.client.get(url).json()['data']['content_blocks_cn'][0]['html'])
        self.assertEqual(presentation.materialize_presentation(article.pk, historical=True), 'published')


class NewsEntityTooltipCacheTests(TransactionTestCase):
    def setUp(self):
        clear_news_tooltip_cache()
        self.addCleanup(clear_news_tooltip_cache)
        _data()

    def test_history_batches_reuse_branch_indexes_and_resume_exact_ids(self):
        ready = _saved_article('[PTR] Ready')
        self.assertEqual(presentation.materialize_presentation(ready.pk), 'published')
        ptr = _saved_article('[PTR] Testing')
        retail = _saved_article('[Live] Testing')
        ignored = _saved_article('[PTR] Not selected')
        unmatched = WowArticle.objects.create(source='wowhead', title='没有术语的文章',
                                               content_blocks_cn=dumps_blocks(_html('<p>另有安排。</p>')))
        ids = ','.join(str(row.pk) for row in (ready, ptr, retail, unmatched))
        output = StringIO()
        call_command('materialize_portal_articles', ids=ids, limit=1, batches=2, stdout=output)
        self.assertIn(f'已预览至 ID {ptr.pk}', output.getvalue())
        self.assertTrue(WowArticlePresentation.objects.filter(pk=ptr.pk, body_digest='').exists())
        with patch.object(tooltips, '_current_branch_index', wraps=tooltips._current_branch_index) as lookup:
            call_command('materialize_portal_articles', ids=ids, limit=1, apply=True, stdout=output)
        self.assertEqual([call.args[0] for call in lookup.call_args_list], ['ptr', 'retail'])
        self.assertIn('已定稿 3', output.getvalue())
        docs = WowArticlePresentation.objects.in_bulk([ptr.pk, retail.pk, ignored.pk, unmatched.pk])
        self.assertEqual(docs[ptr.pk].document['tooltip_branch'], 'ptr')
        self.assertEqual(docs[retail.pk].document['tooltip_branch'], 'retail')
        self.assertFalse(docs[ignored.pk].document)
        self.assertEqual(docs[unmatched.pk].document['content_blocks_cn'], _html('<p>另有安排。</p>'))
        with patch.object(presentation, 'build_presentation', wraps=presentation.build_presentation) as build:
            call_command('materialize_portal_articles', ids=f'{ids},{ignored.pk}', after_id=ptr.pk,
                         limit=1, apply=True, stdout=output)
        self.assertEqual([call.args[0].pk for call in build.call_args_list], [ignored.pk])

    def test_long_ptr_article_uses_bounded_cold_queries_and_zero_hot_queries(self):
        _spell('wowxptr', 720, 'Void-Scarred', '虚痕印记', '虚空强化说明', 'ptr_void')
        _spell('wowxptr', 721, "Nature's Swiftness", '自然迅捷', '瞬发法术说明', 'ptr_nature')
        _spell('wowxptr', 722, "Keth'rezar", '凯兹雷萨', '召唤技能说明', 'ptr_keth')
        filler = ' '.join(f'<p>Class changes for specialization {i}; adjustments and bug fixes.</p>'
                          for i in range(300))
        english = _html(filler + '<p>vOiD-sCaRrEd, NATURE’S Swiftness and Keth\'REZAR.</p>'
                                  '<p>Spark Burst’s cooldown and Test Sea Glass Relic.</p>')
        translated = _html('<p>职业调整和问题修复。</p>' * 300
                           + f'<p>虚痕印记、自然迅捷、凯兹雷萨、火花爆发。<a href="{_ITEM_LINK}">海玻璃遗物</a></p>')
        with CaptureQueriesContext(connection) as cold_queries:
            cold = decorate_article_blocks_with_tooltips(translated, article=_article(), blocks_en=english)
        self.assertLessEqual(len(cold_queries), 7)
        for query in cold_queries:
            self.assertNotRegex(query['sql'].lower(), r'["`]name["`]\s+in\s*\(')
            self.assertNotIn('branch_display', query['sql'].lower().partition(' where ')[2])
        with self.assertNumQueries(0):
            hot = decorate_article_blocks_with_tooltips(translated, article=_article(), blocks_en=english)
        self.assertEqual(hot, cold)
        self.assertEqual([node.get_text() for node in _soup(hot).select('.guide-ref')], [
            '虚痕印记', '自然迅捷', '凯兹雷萨', '火花爆发', '海玻璃遗物',
        ])
        partial = _html("<p>super-void-scarred, Nature's SwiftnessExtra, Keth'rezarish.</p>")
        unlinked = _html('<p>虚痕印记、自然迅捷、凯兹雷萨。</p>')
        with self.assertNumQueries(0):
            self.assertEqual(decorate_article_blocks_with_tooltips(unlinked, article=_article(), blocks_en=partial),
                             unlinked)

    def test_atomic_reads_do_not_replace_index_and_explicit_misses_batch_by_id(self):
        for sid in (730, 731):
            WowSpellSnapshot.objects.create(
                branch='wowxptr', locale='zhCN', spell_id=sid, name=f'Hidden Spell {sid}', name_zh='特效技能',
                display_data={'default': {'name_zh': '特效技能', 'description_zh': '仅中央展示的说明'}},
            )
        translated = _html('<p>火花爆发</p>')
        original = _html('<p>Spark Burst and Hidden Spell 730</p>')
        cold = decorate_article_blocks_with_tooltips(translated, article=_article(), blocks_en=original)
        with transaction.atomic():
            WowSpellSnapshot.objects.filter(branch='wowxptr', locale='zhCN', spell_id=701).update(
                description='事务内临时说明',
            )
            atomic = decorate_article_blocks_with_tooltips(translated, article=_article(), blocks_en=original)
            self.assertIn('事务内临时说明', atomic[0]['html'])
            transaction.set_rollback(True)
        with self.assertNumQueries(0):
            self.assertEqual(decorate_article_blocks_with_tooltips(translated, article=_article(), blocks_en=original),
                             cold)
        links = _html(''.join(f'<a href="https://www.wowhead.com/spell={sid}">特效技能</a>' for sid in (730, 731)))
        with self.assertNumQueries(1):
            output = decorate_article_blocks_with_tooltips(links, article=_article())
        self.assertEqual([node['data-tooltip-body'] for node in _soup(output).select('.guide-ref')], [
            '仅中央展示的说明', '仅中央展示的说明',
        ])

    @skipUnless(connection.vendor == 'sqlite', '目录规模夹具使用 SQLite')
    def test_retail_api_only_materializes_matched_details_at_catalog_scale(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                WITH RECURSIVE ids(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM ids WHERE n < 414015)
                INSERT INTO wow_spell_snapshot
                    (branch, locale, spell_id, name, name_zh, description, aura_description,
                     icon, snapshot_build, updated_at, display_data)
                SELECT 'wow', 'zhCN', n + 1000, 'Catalog Spell ' || n, '目录法术' || n,
                       CASE WHEN n <= 10000 THEN '造成额外伤害。' ELSE '' END, '', '',
                       '12.1.7.71240', '2026-12-01', '{}'
                FROM ids
            """)
        WowItemSnapshot.objects.bulk_create([
            WowItemSnapshot(item_id=5000 + i, name=f'Archivist Relic {i}', name_zh=f'典籍遗物{i}',
                            description_zh='使用：延长描述。' * 50, metadata={'details': 'data' * 500})
            for i in range(5000)
        ], batch_size=200)
        filler = '<p>Class ability updates and bug fixes.</p>' * 300
        article = _saved_article('[Live] Catalog Updates',
                                 english=_html(filler + '<p>Spark Burst and Sea Glass Relic.</p>'),
                                 translated=_html('<p>职业改动。</p>' * 300 + '<p>火花爆发和海玻璃遗物。</p>'))
        address = reverse('portal_article_detail', args=[article.pk])
        with CaptureQueriesContext(connection) as build_queries, patch.object(
            WowSpellSnapshot, 'from_db', wraps=WowSpellSnapshot.from_db,
        ) as spells, patch.object(
            WowItemSnapshot, 'from_db', wraps=WowItemSnapshot.from_db,
        ) as items, patch.object(
            tooltips, '_item_reference', wraps=tooltips._item_reference,
        ) as item_tooltip, patch.object(tooltips.SpellDisplayReader, 'preload') as preload:
            self.assertEqual(presentation.materialize_presentation(article.pk), 'published')
        with self.assertNumQueries(1), patch.object(tooltips, '_branch_index', side_effect=AssertionError('已固化')):
            clear_news_tooltip_cache()
            cold = self.client.get(address)
        self.assertEqual(cold.status_code, 200)
        self.assertLessEqual(len(build_queries), 16)
        self.assertEqual(spells.call_count, 1)
        self.assertEqual(items.call_count, 1)
        item_tooltip.assert_called_once()
        preload.assert_not_called()
        data = cold.json()['data']
        self.assertEqual([(node.get_text(), node['data-reference-branch'])
                          for node in _soup(data['content_blocks_cn']).select('.guide-ref')], [
            ('火花爆发', 'retail'), ('海玻璃遗物', 'retail'),
        ])
        with self.assertNumQueries(1):
            hot = self.client.get(address)
        self.assertEqual(hot.json(), cold.json())

    def test_ptr_can_build_while_retail_index_is_waiting(self):
        building_retail, allow_retail = Event(), Event()
        original_build = tooltips._build_tooltip_index

        def build(branch):
            if branch == 'retail':
                building_retail.set()
                if not allow_retail.wait(10):
                    raise AssertionError('正式服等待超时')
            return original_build(branch)

        def render(title):
            try:
                translated, original = _html('<p>火花爆发</p>'), _html('<p>Spark Burst</p>')
                return decorate_article_blocks_with_tooltips(translated, article=_article(title), blocks_en=original)
            finally:
                connections.close_all()

        with patch.object(tooltips, '_build_tooltip_index', side_effect=build), ThreadPoolExecutor(2) as pool:
            retail = pool.submit(render, '[Live] Catalog Updates')
            try:
                self.assertTrue(building_retail.wait(5))
                ptr = pool.submit(render, '[PTR] Catalog Updates').result(timeout=5)
                self.assertIn('测试服火花描述', ptr[0]['html'])
                self.assertFalse(retail.done())
            finally:
                allow_retail.set()
            self.assertIn('正式服火花描述', retail.result(timeout=5)[0]['html'])


@skipUnless(sync_playwright, '需要 Playwright')
class NewsEntityTooltipBrowserTests(StaticLiveServerTestCase):
    def test_edge_shares_guide_and_item_tooltips(self):
        clear_news_tooltip_cache()
        self.addCleanup(clear_news_tooltip_cache)
        _data()
        article = _saved_article('[PTR] Preview', translated=_html(
            f'<p>预览：火花爆发与 <a href="{_ITEM_LINK}">海玻璃遗物</a></p>'
            f'<p><a href="{_SPELL_LINK}">火花爆发</a></p>'
        ))
        self.assertEqual(presentation.materialize_presentation(article.pk), 'published')
        pixel = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jg2sAAAAASUVORK5CYII=')
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel='msedge')
            except PlaywrightError as exc:
                if 'distribution' not in str(exc) and 'Executable doesn' not in str(exc):
                    raise
                self.skipTest('本机未安装 Edge')
            with browser:
                page = browser.new_page()
                errors = []
                reads = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('request', lambda request: reads.append(request.url)
                        if request.resource_type in ('xhr', 'fetch') else None)

                def route_request(route):
                    if route.request.url.startswith(_ICON_ROOT):
                        route.fulfill(body=pixel, content_type='image/png')
                    elif route.request.url.startswith(self.live_server_url + '/'):
                        route.continue_()
                    else:
                        route.fulfill(body='', status=204)

                page.route('**/*', route_request)
                page.goto(self.live_server_url + reverse('portal_article', args=[article.pk]))
                expect(page.locator('.bluepost-channel-badge[data-game-version="test"]')).to_have_text('[测试服]')
                spell = page.locator('.article-content span.guide-ref[data-reference-kind="spell"]')
                icon = spell.locator('img')
                expect(icon).to_have_css('display', 'inline-block')
                expect(icon).to_have_css('width', '18px')
                expect(icon).to_have_css('height', '18px')
                reads_before_hover = list(reads)
                spell.hover()
                expect(page.locator('#guide-reference-tooltip')).to_contain_text('测试服火花描述')
                item = page.locator('.article-content a[data-wow-item-tooltip]')
                item.hover()
                expect(page.locator('.wow-item-tooltip')).to_contain_text('触发测试服海浪')
                item.focus()
                page.keyboard.press('Shift+Tab')
                expect(spell).to_be_focused()
                expect(page.locator('#guide-reference-tooltip')).to_be_visible()
                self.assertEqual(reads, reads_before_hover)
                self.assertEqual(errors, [])
