import json
import shutil
import subprocess
from importlib import import_module
from pathlib import Path
from unittest import skipUnless

from bs4 import BeautifulSoup
from django.apps import apps
from django.contrib.auth.models import User
from django.test import TestCase

from botend.models import PortalNavigationGroup, PortalNavigationItem, PortalToolLink


ROOT = Path(__file__).resolve().parents[2]


class PortalHomeNavigationTests(TestCase):
    def test_home_heading_includes_domain(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        heading = BeautifulSoup(response.content, 'html.parser').select_one('h1.portal-hero-title')
        self.assertIn('今天的艾泽拉斯，从这里开始', heading.get_text())
        self.assertEqual(heading.select_one('.portal-hero-domain').get_text(), 'wowdaily.cn')

    @skipUnless(shutil.which('node'), '需要 Node 执行首页渲染')
    def test_peak_titles_link_to_top_players_for_new_and_legacy_snapshots(self):
        script = """
            const grid = {};
            const context = {
              window: {}, location: {search: ''}, URLSearchParams, URL,
              document: {addEventListener() {}, getElementById() {return grid;}}
            };
            require('vm').runInNewContext(require('fs').readFileSync('static/portal/js/main.js', 'utf8'), context);
            const items = [
              {player_ranking_url:'/portal/spec/Mage/Frost/', aggregate_url:'/portal/spec/Mage/Fire/dungeons/'},
              {aggregate_url:'/portal/spec/Paladin/Holy/dungeons'},
              {class_name:'DeathKnight', spec_name:'Blood'},
              {class_name:'Bad/path', spec_name:'Fire', player_ranking_url:'https://example.org/'},
              {aggregate_url:'/portal/spec/Mage/../dungeons/', player_ranking_url:'/portal/spec/../admin/'}
            ];
            items[0].items = [1, 2, 3].map(i => ({name:'p'+i, character_url:'/character/'+i+'/'}));
            context.renderPeakSpecGrid('grid', {items});
            process.stdout.write(grid.innerHTML);
        """
        html = subprocess.check_output(['node', '-e', script], cwd=ROOT, encoding='utf-8', timeout=10)
        cards = BeautifulSoup(html, 'html.parser').select('.portal-peak-card')
        self.assertEqual([[a['href'] for a in card.select('a')] for card in cards], [
            ['/portal/spec/Mage/Frost/', '/character/1/', '/character/2/', '/character/3/'],
            ['/portal/spec/Paladin/Holy/'], ['/portal/spec/DeathKnight/Blood/'], [], [],
        ])
        self.assertIn('Top 20', cards[0].a['aria-label'])

    def test_gear_navigation_has_one_builder_even_with_legacy_entry(self):
        retail = PortalNavigationItem.objects.get(url='/portal/gear-builder/')
        legacy = '/portal/gear-builder/ptr/'
        PortalNavigationItem.objects.create(group=retail.group, name='旧 PTR 入口', url=legacy)
        urls = [row['url'] for row in self.client.get('/portal/api/navigation/').json()['data']['items']]
        self.assertEqual(urls.count(retail.url), 1)
        self.assertNotIn(legacy, urls)

    def test_simc_navigation_moves_to_existing_page_without_changing_custom_settings(self):
        migration = import_module('botend.migrations.0206_move_simc_baselines_navigation')
        group = PortalNavigationGroup.objects.create(key='simc-migration-test', name='模拟数据')
        item = PortalNavigationItem.objects.create(
            group=group, name='公开模拟任务', url=migration.OLD_URL, desc=migration.OLD_DESC,
        )
        custom = PortalNavigationItem.objects.create(
            group=group, name='自定义入口', url=migration.OLD_URL, desc='自定义说明',
            is_active=False, sort_order=37,
        )
        existing = PortalNavigationItem.objects.create(
            group=group, name='原有模拟入口', url=migration.NEW_URL, desc='原有说明',
        )
        migration.move_navigation(apps, None)
        migration.move_navigation(apps, None)
        for row in (item, custom, existing):
            row.refresh_from_db()
            self.assertEqual(row.url, migration.NEW_URL)
        self.assertEqual(item.desc, migration.NEW_DESC)
        self.assertEqual((custom.name, custom.desc, custom.is_active, custom.sort_order), ('自定义入口', '自定义说明', False, 37))
        self.assertEqual(existing.desc, '原有说明')
        data = self.client.get('/portal/api/navigation/').json()['data']['items']
        public_item = next(row for row in data if row['name'] == item.name)
        self.assertEqual(public_item['url'], migration.NEW_URL)

    def test_navigation_and_external_tools_use_separate_models_and_apis(self):
        group = PortalNavigationGroup.objects.create(
            key='test-navigation', name='测试站内导航', description='仅站内入口', icon_key='chart', sort_order=1,
        )
        navigation = PortalNavigationItem.objects.create(
            group=group, name='站内分数线', url='/#section-mplus-cutoffs', desc='首页板块入口',
            badge='新', badge_tone='new',
        )
        disabled_group = PortalNavigationGroup.objects.create(
            key='disabled-navigation', name='停用分类', description='不应投影', icon_key='chart', sort_order=2,
        )
        disabled_navigation = PortalNavigationItem.objects.create(
            group=disabled_group, name='停用入口', url='/#section-disabled', is_active=False,
        )
        external = PortalToolLink.objects.create(
            name='外部工具', url='https://example.com/tool', url_hash='external-tool-test',
            category='tools', show_in_tools=True, is_active=True,
        )
        leaked_internal = PortalToolLink.objects.create(
            name='不应混入的旧站内数据', url='/portal/talents/', url_hash='legacy-internal-tool-test',
            category='tools', show_in_tools=True, is_active=True,
        )
        leaked_relative = PortalToolLink.objects.create(
            name='不应混入的相对地址', url='portal/talents/', url_hash='legacy-relative-tool-test',
            category='tools', show_in_tools=True, is_active=True,
        )

        navigation_response = self.client.get('/portal/api/navigation/')
        self.assertEqual(navigation_response.status_code, 200)
        navigation_data = navigation_response.json()['data']
        self.assertNotIn('header', navigation_data)
        self.assertNotIn('guide', navigation_data)
        navigation_item = next(item for item in navigation_data['items'] if item['name'] == navigation.name)
        self.assertEqual(navigation_item['category'], group.key)
        self.assertEqual(navigation_item['badge_tone'], 'new')
        self.assertFalse(navigation_item['open_in_new_tab'])
        self.assertIn(group.key, {item['key'] for item in navigation_data['categories']})
        self.assertNotIn(disabled_navigation.name, {item['name'] for item in navigation_data['items']})
        self.assertNotIn(disabled_group.key, {item['key'] for item in navigation_data['categories']})

        tools_response = self.client.get('/portal/api/tools/')
        self.assertEqual(tools_response.status_code, 200)
        tools_data = tools_response.json()['data']
        self.assertNotIn('header', tools_data)
        self.assertNotIn('guide', tools_data)
        self.assertIn(external.name, {item['name'] for item in tools_data['items']})
        self.assertEqual(next(item for item in tools_data['categories'] if item['key'] == 'tools')['name'], '实用工具')
        self.assertNotIn(leaked_internal.name, {item['name'] for item in tools_data['items']})
        self.assertNotIn(leaked_relative.name, {item['name'] for item in tools_data['items']})
        self.assertNotIn(navigation.name, {item['name'] for item in tools_data['items']})

    def test_home_uses_dedicated_navigation_and_external_link_sources(self):
        template = (ROOT / 'templates/portal/index.html').read_text(encoding='utf-8')
        header = (ROOT / 'templates/portal/_header.html').read_text(encoding='utf-8')
        script = (ROOT / 'static/portal/js/main.js').read_text(encoding='utf-8')
        theme_script = (ROOT / 'static/portal/js/portal-theme.js').read_text(encoding='utf-8')
        css = (ROOT / 'static/portal/css/portal.css').read_text(encoding='utf-8')

        for contract in ('今天的艾泽拉斯，从这里开始', 'aria-label="首页内容分类"', 'id="topbar-tools"', 'id="portal-search-meta"', 'class="portal-tools-directory"'):
            self.assertIn(contract, template)
        self.assertIn('id="portal-primary-nav"', header)
        self.assertIn('id="portal-external-links"', header)
        self.assertIn('id="portal-external-links-panel"', header)
        self.assertIn('window.getPortalNavigationData', theme_script)
        self.assertIn('window.getPortalToolsData', theme_script)
        self.assertIn("fetch('/portal/api/navigation/'", theme_script)
        self.assertIn("fetch('/portal/api/tools/'", theme_script)
        self.assertIn('renderExternalLinks', theme_script)
        self.assertIn("link.target = '_blank'", theme_script)
        self.assertIn('portal-guide-group', script)
        self.assertIn('portal-tool-group', script)
        self.assertIn('portal-guide-link-copy', script)
        self.assertIn('portal-guide-link-arrow', script)
        self.assertIn('navigationData?.items', script)
        self.assertIn('data?.items', theme_script)
        self.assertNotIn('navigationData?.guide', script)
        self.assertNotIn('data?.header', theme_script)
        self.assertNotIn('navigationItems.filter((item) => String(item?.category || "tools") === key).slice', script)
        self.assertIn('toolsData?.items', script)
        self.assertIn('/portal/api/navigation/', script)
        self.assertIn('/portal/api/tools/', script)
        self.assertIn('data-portal-section=', script)
        self.assertIn('event.target.closest("[data-portal-section]")', script)
        self.assertNotIn('label: "活动提醒"', script)
        self.assertIn('text: `国服 1% ${todayFormatScore(cnCutoff.cutoff_1)}`', script)
        self.assertNotIn('firstArrayItem("exwind") || firstArrayItem("wowhead")', script)
        self.assertIn('const wowheadNews = firstArrayItem("wowhead");', script)
        self.assertIn('label: "Wowhead 新闻"', script)
        self.assertIn('--portal-canvas: #eef1f4', css)
        self.assertIn('.portal-guide-links {\n    display: grid;', css)
        self.assertIn('.portal-guide-link-badge.is-new', css)
        self.assertIn('.portal-external-menu-panel', css)
        self.assertIn('.portal-external-menu-groups', css)
        self.assertIn('.portal-guide-link-copy small', css)
        self.assertNotIn('portal-hero-jump', template)
        self.assertIn('width: min(46rem, 72%)', css)
        self.assertIn('.portal-hero-search { width: 100%; }', css)

        navigation_data = self.client.get('/portal/api/navigation/').json()['data']
        self.assertNotIn('/#section-tools', {item['url'] for item in navigation_data['items']})
        categories = {item['key']: item for item in navigation_data['categories']}
        self.assertEqual(categories['data']['name'], '职业与实战')
        self.assertEqual(categories['tools']['name'], '模拟与配装')
        category_keys = {item['category'] for item in navigation_data['items']}
        self.assertEqual(category_keys, {'data', 'mythic', 'tools', 'community'})
        self.assertNotIn('today', categories)
        ordered_category_names = [
            item['name'] for item in navigation_data['categories']
            if item['key'] in category_keys
        ]
        self.assertEqual(ordered_category_names, ['职业与实战', '模拟与配装', '副本与路线', '资讯与社区'])
        links = {item['url']: item for item in navigation_data['items']}
        self.assertEqual(links['/portal/simc-reference/']['category'], 'tools')
        for url in ('/portal/gear-builder/', '/portal/talents/'):
            self.assertEqual(links[url]['category'], 'tools')
            self.assertEqual(links[url]['subheading'], '')
            self.assertLess(links[url]['sort_order'], links['/portal/simc-benchmarks/']['sort_order'])
        self.assertEqual(links['/portal/mythic-planner/']['category'], 'mythic')
        journal = next(item for item in navigation_data['items'] if item['url'] == '/portal/adventure-journal/')
        self.assertEqual(journal['category'], 'mythic')

    def test_simulation_management_link_requires_dashboard_permission(self):
        viewer = User.objects.create_user('portal-viewer')
        manager = User.objects.create_superuser('portal-manager')
        management_url = '/dashboard/frontend-simulations/'
        for user in (None, viewer, manager):
            if user:
                self.client.force_login(user)
            for page in ('/', '/portal/specs/'):
                with self.subTest(user=user, page=page):
                    response = self.client.get(page)
                    if user == manager:
                        self.assertContains(response, f'data-simulation-management-url="{management_url}"', count=1)
                        self.assertContains(response, f'class="portal-nav-management" href="{management_url}"')
                    else:
                        self.assertNotContains(response, management_url)
            self.assertNotContains(self.client.get('/portal/api/navigation/'), management_url)

    def test_dashboard_has_dedicated_group_and_item_navigation_editor(self):
        PortalNavigationGroup.objects.all().delete()
        admin = User.objects.create_user(username='portal-navigation-admin', password='test-pass', is_staff=True, is_superuser=True)
        self.client.force_login(admin)

        get_response = self.client.get('/api/dashboard/portal-navigation/')
        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(get_response.json()['records'], [])

        for table_name in ('PortalNavigationGroup', 'PortalNavigationItem'):
            crud_response = self.client.post(
                '/dashboard/',
                data=json.dumps({'action': 'get_table_data', 'table_name': table_name}),
                content_type='application/json',
            )
            self.assertEqual(crud_response.status_code, 404, crud_response.content)

        save_response = self.client.patch(
            '/api/dashboard/portal-navigation/',
            data=json.dumps({'groups': [{
                'id': None, 'key': 'mythic-local', 'name': '大秘境站内入口',
                'description': '只包含 Portal 页面与板块', 'icon_key': 'chart',
                'items': [{
                    'id': None, 'name': 'DPS 排行榜', 'url': '/#section-mythicstats',
                    'subheading': '当季榜单',
                    'desc': '跳转首页排行榜', 'icon_key': 'chart', 'badge': '新', 'badge_tone': 'new',
                    'is_active': True,
                }],
            }]}),
            content_type='application/json',
        )
        self.assertEqual(save_response.status_code, 200, save_response.content)
        self.assertEqual(PortalNavigationGroup.objects.count(), 1)
        self.assertEqual(PortalNavigationItem.objects.get().url, '/#section-mythicstats')
        self.assertEqual(save_response.json()['records'][0]['items'][0]['subheading'], '当季榜单')

        record = save_response.json()['records'][0]
        record['items'][0]['url'] = 'https://example.com/not-allowed'
        external_response = self.client.patch(
            '/api/dashboard/portal-navigation/', data=json.dumps({'groups': [record]}), content_type='application/json',
        )
        self.assertEqual(external_response.status_code, 400)
        self.assertIn('站内地址', external_response.json()['error'])

        dashboard_template = (ROOT / 'templates/dashboard/index.html').read_text(encoding='utf-8')
        dashboard_script = (ROOT / 'static/dashboard/js/portal_navigation_management.js').read_text(encoding='utf-8')
        shell_script = (ROOT / 'static/dashboard/js/main.js').read_text(encoding='utf-8')
        self.assertIn('id="portal-navigation"', dashboard_template)
        self.assertIn('首页导航管理', dashboard_template)
        self.assertIn('每条启用入口会在两处同步显示', dashboard_template)
        self.assertIn('data-item-field="is_active"', dashboard_script)
        self.assertNotIn('data-item-field="show_in_header"', dashboard_script)
        self.assertNotIn('data-item-field="show_in_home_guide"', dashboard_script)
        self.assertNotIn('data-group-field="is_active"', dashboard_script)
        self.assertIn('window.loadPortalNavigationManagement', dashboard_script)
        self.assertIn("sectionId === 'portal-navigation'", shell_script)
        self.assertIn("{ value: 'data', label: '数据站点' }", shell_script)
        self.assertIn("{ value: 'tools', label: '实用工具' }", shell_script)

    def test_navigation_model_is_item_granular(self):
        group_fields = {field.name for field in PortalNavigationGroup._meta.fields}
        item_fields = {field.name for field in PortalNavigationItem._meta.fields}
        self.assertTrue({'key', 'name', 'description', 'icon_key', 'sort_order'}.issubset(group_fields))
        self.assertNotIn('is_active', group_fields)
        self.assertTrue({
            'group', 'name', 'url', 'desc', 'icon_key', 'badge', 'badge_tone',
            'sort_order', 'is_active',
        }.issubset(item_fields))
        self.assertNotIn('show_in_header', item_fields)
        self.assertNotIn('show_in_home_guide', item_fields)
