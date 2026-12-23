from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from botend.models import PortalNavigationGroup, PortalNavigationItem, WowHotfixReport, WowInstanceChangeReport, WowSkillDiffReport


ROOT = Path(__file__).resolve().parents[2]


class PortalWowUpdatesPageTests(TestCase):
    def test_official_announcements_link_to_the_filtered_news_archive(self):
        html = BeautifulSoup(self.client.get(reverse('portal_wow_updates')).content, 'html.parser')
        link = html.find('a', string='查看暴雪蓝贴与官方改动公告')
        self.assertEqual(link['href'], reverse('portal_news') + '?source=blizzard_tracker')
        self.assertIsNotNone(html.select_one('#wow-updates-panel-all'))
        self.assertIsNotNone(html.select_one('#wow-updates-panel-hotfix'))

    def test_hotfix_table_uses_three_columns_and_inline_wrapping_fields(self):
        html = BeautifulSoup(self.client.get(reverse('portal_wow_updates')).content, 'html.parser')
        self.assertEqual(len(html.select('.wow-hotfix-table thead th')), 3)
        css = (ROOT / 'static/portal/css/wow-updates.css').read_text(encoding='utf-8')
        self.assertIn('.wow-hotfix-changes', css)
        self.assertIn('flex-wrap: wrap', css)
        self.assertIn('.wow-hotfix-table { width: 100%; min-width: 0;', css)
        script = (ROOT / 'static/portal/js/wow-updates.js').read_text(encoding='utf-8')
        self.assertIn("element('details', 'wow-hotfix-source-details')", script)
        self.assertNotIn('左右滑动表格', html.get_text(' ', strip=True))

    def test_hotfix_page_defaults_to_latest_and_keeps_priority_sort_optional(self):
        html = BeautifulSoup(self.client.get(reverse('portal_wow_updates')).content, 'html.parser')
        sort = html.select_one('#wow-hotfix-sort')
        self.assertIsNotNone(sort)
        self.assertEqual(sort.select_one('option[selected]')['value'], 'latest')
        self.assertIsNotNone(sort.select_one('option[value="changes_first"]'))
        self.assertIsNotNone(html.select_one('#wow-hotfix-breakdown'))
        script = (ROOT / 'static/portal/js/wow-updates.js').read_text(encoding='utf-8')
        self.assertIn('sort: hotfixSort.value', script)
        self.assertIn('counts.change', script)

    def test_compact_rows_keep_complete_source_and_spell_identity_on_expand(self):
        script = (ROOT / 'static/portal/js/wow-updates.js').read_text(encoding='utf-8')
        for value in ('`build ${item.build', 'item.region_name', 'item.locale',
                      'item.time', '`SpellID ${item.spell_id}`',
                      "addLink(links, '报告'", "addLink(links, 'Wago'",
                      "sourceDetails.append(element('summary', '', '来源详情'), sourceMeta, links)"):
            self.assertIn(value, script)
        css = (ROOT / 'static/portal/css/wow-updates.css').read_text(encoding='utf-8')
        self.assertIn('#wow-updates-panel-hotfix { max-width: 1040px;', css)
        self.assertIn('.wow-hotfix-source-meta', css)

    def test_advanced_filters_are_grouped_without_hiding_type_or_sort(self):
        html = BeautifulSoup(self.client.get(reverse('portal_wow_updates')).content, 'html.parser')
        advanced = html.select_one('#wow-hotfix-advanced')
        self.assertIsNotNone(advanced)
        self.assertTrue(advanced.has_attr('open'))
        self.assertEqual({x['id'] for x in advanced.select('select')},
                         {'wow-hotfix-branch', 'wow-hotfix-build', 'wow-hotfix-table'})
        for control in ('wow-hotfix-search', 'wow-hotfix-mode', 'wow-hotfix-sort'):
            self.assertIsNone(html.select_one(f'#{control}').find_parent(id='wow-hotfix-advanced'))
        script = (ROOT / 'static/portal/js/wow-updates.js').read_text(encoding='utf-8')
        self.assertIn("matchMedia('(max-width: 760px)')", script)
        self.assertIn('更多筛选（已启用）', script)

    def test_standalone_page_is_public_and_preserves_content_containers(self):
        response = self.client.get(reverse('portal_wow_updates'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'portal/wow_updates.html')
        for text in ('魔兽世界更新数据挖掘', 'wow-skill-diff-states', 'wow-skill-diff-list', 'wow-updates-search'):
            self.assertContains(response, text)
        for text in ('data-updates-tab="all"', 'data-updates-tab="hotfix"',
                     'id="wow-hotfix-list"', 'id="wow-hotfix-search"', 'id="wow-hotfix-branch"',
                     'id="wow-hotfix-build"', 'id="wow-hotfix-table"', 'id="wow-hotfix-mode"',
                     'id="wow-hotfix-pagination"', 'id="wow-updates-states-section"',
                     '<option value="values" selected>',
                     '<table', '<tbody id="wow-hotfix-list"',
                     '物理记录 ID', '原始字段 / 含义'):
            self.assertContains(response, text)
        self.assertNotContains(response, "portal/js/main.js")

    def test_hotfix_list_uses_record_endpoint_and_safe_text_rendering(self):
        script = (ROOT / 'static/portal/js/wow-updates.js').read_text(encoding='utf-8')
        self.assertIn('/portal/api/hotfix-entries/?', script)
        self.assertNotIn('/portal/api/hotfix-reports/?', script)
        self.assertIn("mode: hotfixMode.value", script)
        self.assertIn("params.set('build'", script)
        self.assertIn("params.set('table'", script)
        self.assertIn('AbortController', script)
        self.assertIn('textContent = text', script)
        self.assertNotIn('innerHTML', script)

    def test_home_removes_section_and_requests_but_keeps_legacy_redirect(self):
        response = self.client.get('/')
        self.assertNotContains(response, 'id="section-wow-skill-diff"')
        source = (ROOT / 'static/portal/js/main.js').read_text(encoding='utf-8')
        self.assertNotIn('/portal/api/wow-skill', source)
        self.assertNotIn('renderWowSkillDiff', source)
        self.assertIn('window.location.hash === "#section-wow-skill-diff"', source)
        self.assertIn('window.location.replace("/portal/wow-updates/")', source)


class PortalWowUpdatesNavigationTests(TestCase):
    def test_trinket_report_is_separate_from_class_and_instance_reports(self):
        from botend.models import WowTrinketChangeReport
        from botend.services import ptr_spotlight_extras as extras

        coords = dict(branch='wowxptr', from_build='12.2.0.71569', to_build='12.2.0.71601')
        WowSkillDiffReport.objects.create(**coords, content_md='# 法师改动')
        report = WowTrinketChangeReport.objects.create(
            **coords, item_level=380, title='S3 饰品改动', search_text='湮灭断爪 282517',
            document={'groups': [{'title': '团本', 'rows': [{'id': 282517, 'name': '湮灭断爪'}]}]},
        )
        detail = reverse('portal_wow_trinket_change', args=[report.pk])
        listing = reverse('portal_wow_updates')
        for params in ({}, {'branch': 'ptr', 'q': '71601'}, {'kind': 'trinket'}, {'q': '湮灭断爪'}):
            self.assertContains(self.client.get(listing, params), detail)
        for params in ({'kind': 'class'}, {'kind': 'instances'}, {'branch': 'wow'}):
            self.assertNotContains(self.client.get(listing, params), detail)
        self.assertContains(self.client.get(detail), '湮灭断爪')
        with patch.object(extras, '_write') as write:
            extras.publish_trinket_cards()
        with patch.object(extras, '_document', side_effect=[{}, write.call_args.args[1]]):
            cards = extras.read_ptr_spotlight_extras()['reports']
        self.assertIn((detail, [('trinket', '饰品')]), [(r['href'], r['labels']) for r in cards])

    def test_instance_list_links_support_django_reverse_without_query_keyword(self):
        special = '技能+机制 & 50% #1/阶段?=A'
        report = WowInstanceChangeReport.objects.create(
            source_id=1, channel='build', branch='wowxptr', status='published', published_at=timezone.now(),
            title='PTR X 12.2.0.71371 · 版本更新 · 世界之核', has_raid=True,
            search_text=f' 1319739 泰坦弹幕 {special} ',
            document={'coordinate': {'to_build': '12.2.0.71371'}},
        )

        def legacy_reverse(viewname, urlconf=None, args=None, kwargs=None, current_app=None):
            return reverse(viewname, urlconf, args, kwargs, current_app)

        listing = reverse('portal_wow_updates')
        detail = reverse('portal_wow_instance_change', args=[report.pk])
        with patch('botend.portal.wow_report_index.reverse', side_effect=legacy_reverse):
            for params, query in (
                ({}, None), ({'q': '12.2.0.71371'}, None),
                ({'q': '泰坦弹幕'}, '泰坦弹幕'), ({'q': '1319739'}, '1319739'), ({'q': special}, special),
                ({'instances': '1', 'instance_branch': 'wowxptr', 'instance_q': special}, special),
            ):
                with self.subTest(params=params):
                    response = self.client.get(listing, params)
                    self.assertEqual(response.status_code, 200)
                    row, = response.context['report_page']
                    url = urlsplit(row['url'])
                    self.assertEqual((url.path, url.fragment), (detail, ''))
                    self.assertEqual(parse_qs(url.query), {} if query is None else {'q': [query]})

    def test_tab_links_preserve_filters_and_legacy_instance_urls(self):
        url = reverse('portal_wow_updates')
        for params, selected in (({}, 'all'), ({'tab': 'hotfix'}, 'hotfix'),
                                 ({'tab': 'instances'}, 'all'), ({'instances': '1'}, 'all'),
                                 ({'instance_q': '1318610', 'instance_branch': 'wowxptr'}, 'all'),
                                 ({'tab': 'build', 'instances': '1'}, 'all')):
            with self.subTest(params=params):
                response = self.client.get(url, params)
                page = BeautifulSoup(response.content, 'html.parser')
                self.assertEqual(len(page.select('[role=tab]')), 2)
                self.assertEqual(page.select_one('[role=tab][aria-selected=true]')['data-updates-tab'], selected)
                self.assertEqual(page.select_one('[role=tabpanel]:not([hidden])')['id'],
                                 f'wow-updates-panel-{selected}')
                self.assertEqual(page.select_one('#wow-updates-search') is not None, selected == 'all')
                if 'instance_q' in params:
                    self.assertEqual(page.select_one('#wow-updates-search')['value'], params['instance_q'])
                    self.assertEqual(page.select_one('#report-kind option[selected]')['value'], 'instances')
                    self.assertIn('instance_branch=wowxptr', page.select_one('#wow-updates-tab-hotfix')['href'])
                    self.assertIn('tab=hotfix', page.select_one('#wow-updates-tab-hotfix')['href'])

    def test_newest_reports_are_mixed_and_coordinate_search_matches_both_types(self):
        build = WowSkillDiffReport.objects.create(branch='wowxptr', from_build='12.2.0.71269',
                                                  to_build='12.2.0.71330', content_md='# 法师更新（4项）')
        instance = WowInstanceChangeReport.objects.create(
            source_id=1, channel='hotfix', branch='wowxptr', status='published', published_at=timezone.now(),
            title='PTR 12.2.0.71330 · 热修 · 世界之核（关联 5 个技能）', has_raid=True,
            document={'coordinate': {'to_build': '12.2.0.71330', 'from_push': 1, 'to_push': 2}},
        )
        response = self.client.get(reverse('portal_wow_updates'), {'q': '12.2.0.71330'})
        rows = list(response.context['report_page'])
        self.assertEqual([row['title'] for row in rows], ['PTR X · 世界之核热修', 'PTR X · 法师更新'])
        self.assertEqual(rows[0]['labels'], [('raid', '团队副本')])
        self.assertContains(response, reverse('portal_wow_skill_diff_report', args=[build.pk]))
        self.assertEqual(rows[0]['url'], reverse('portal_wow_instance_change', args=[instance.pk]))

    def test_history_titles_keep_topics_and_drop_global_counts(self):
        old_build = WowSkillDiffReport.objects.create(
            branch='wowt', to_build='12.1.7.70892', content_md='# 15更新（2项）\n\n- 版本：12.1.7.70740 → 12.1.7.70892',
        )
        legacy_hotfix = WowHotfixReport.objects.create(
            branch='wow', to_push=114386, class_spell_count=2, collection_complete=True,
            class_content_html_path='legacy.html',
            summary_title='Retail US · Hotfix 全量更新：38 张表 / 1818 项（push 114322→114386）',
        )
        xptr_hotfix = WowHotfixReport.objects.create(
            branch='wowxptr', to_push=114966, class_spell_count=4, collection_complete=True,
            class_content_html_path='xptr.html',
            summary_title='PTR X(测试服) · 12.2.0.71371 · 热修：萨满祭司、死亡骑士等 4 职业 技能基表对照（基础数值、伤害）（push 114933→114966）',
        )
        response = self.client.get(reverse('portal_wow_updates'))
        rows = {row['url']: row for row in response.context['report_page']}
        self.assertEqual(rows[reverse('portal_wow_skill_diff_report', args=[old_build.pk])]['title'],
                         'PTR · 职业技能更新')
        for report, title in ((legacy_hotfix, '正式服 · 职业热修'),
                              (xptr_hotfix, 'PTR X · 萨满祭司、死亡骑士等职业技能热修')):
            row = rows[reverse('portal_wow_hotfix_class_report', args=[report.pk])]
            self.assertEqual(row['title'], title)
            self.assertIn(str(report.to_push), row['subtitle'])

    def test_migration_is_reversible_and_preserves_custom_navigation(self):
        migration = import_module('botend.migrations.0205_move_wow_updates_navigation')
        group = PortalNavigationGroup.objects.create(key='updates-test', name='测试')
        item = PortalNavigationItem.objects.create(
            group=group, name='自定义版本入口', url=migration.OLD_URL,
            desc='保留说明', sort_order=7, is_active=False,
        )
        migration.move_navigation(apps, None)
        migration.move_navigation(apps, None)
        item.refresh_from_db()
        self.assertEqual(item.url, migration.NEW_URL)
        self.assertEqual((item.name, item.desc, item.sort_order, item.is_active), ('自定义版本入口', '保留说明', 7, False))
        migration.restore_navigation(apps, None)
        item.refresh_from_db()
        self.assertEqual(item.url, migration.OLD_URL)
