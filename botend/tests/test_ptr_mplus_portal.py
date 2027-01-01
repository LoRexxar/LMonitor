from datetime import datetime, timedelta, timezone
from importlib import import_module
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
import requests
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connection
from django.template.loader import render_to_string
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone as django_timezone

from botend.constants.wow import SPEC_ROLE
from botend.models import (
    DashboardUserGroup, PtrMplusConfig, PtrMplusFight, PtrMplusSample, PtrSpotlightItem, PtrSpotlightSettings,
    WclConsumableObservation, WowItemSnapshot, WowTalentNodeMetadata, WowTalentVersion,
)
from botend.services.ptr_mplus_selection import DEFAULT_PTR_DUNGEON_TIMERS, get_ptr_mplus_config


RANKINGS = '/portal/ptr/mplus/dps-rankings/'
API = '/portal/api/ptr/mplus/dps-rankings/'
SPECS = '/portal/ptr/specs/'
BALANCE = '/portal/ptr/spec/Druid/Balance/'
CONFIG = '/dashboard/ptr-mplus/'
ADMIN = 'PTR-editor'


def isolated_media(test):
    media = TemporaryDirectory()
    test.addCleanup(media.cleanup)
    override = test.settings(MEDIA_ROOT=media.name)
    override.enable()
    test.addCleanup(override.disable)


def add_admin():
    user = get_user_model().objects.create_user(username=ADMIN, is_staff=True, password='fixture-only')
    DashboardUserGroup.objects.create(name='PTR 统计配置', permission_codes=['portal.navigation']).users.add(user)
    return user


def publish_fixture():
    from botend.services.ptr_mplus_spec_stats import publish_ptr_mplus_snapshots
    from botend.services.wcl_combatant_store import persist_events

    now = django_timezone.now()
    version, _ = WowTalentVersion.objects.update_or_create(
        key='ptr', defaults=dict(branch='ptr', is_active=True, status='active', current_build='12.2.0.71269'),
    )
    reference = []
    for tree, subtree, names in (
        ('class', 0, ['月火术', '星火术', '自然迅捷']),
        ('spec', 0, ['星涌术', '日蚀', '星辰坠落']),
        ('hero', 24, ['月之引导', '月光之触', '星辰回响']),
    ):
        start = 3100 + len(reference)
        for i, name in enumerate(names):
            eid = start + i
            WowTalentNodeMetadata.objects.create(
                talent_version=version, class_name='Druid', spec_name='Balance', tree_type=tree,
                db2_subtree_id=subtree, node_id=eid, spell_id=eid + 1000, talent_id=eid + 2000,
                parents_json=[eid - 1] if i else [], name_zh=name, name=name, source='db2',
                row=i + 1, column=2 + i % 2, icon='spell_nature_starfall',
            )
            reference.append({'id': eid, 'spellID': eid + 1000, 'rank': int(i < 2)})
    for iid, name in ((291001, '月华披风'), (291002, '晶核棱镜'), (291003, '黎明号角'), (291004, '暮色宝石')):
        WowItemSnapshot.objects.create(item_id=iid, metadata={'branch_display': {'ptr': {'name_zh': name, 'icon': '9988819'}}})
    WowItemSnapshot.objects.create(item_id=291005, enchantment_id=8050, metadata={
        'branch_display': {'ptr': {'name_zh': '月光附魔', 'enchantment_id': 8050}},
    })

    for class_name, spec_name, count, dps, dungeon in (
        ('Druid', 'Balance', 6, 365000, 161195), ('Mage', 'Fire', 5, 322000, 60725),
        ('Warlock', 'Affliction', 2, 400000, 161195), ('Warrior', 'Protection', 3, 145000, 60725),
        ('Evoker', 'Preservation', 2, 66000, 161195),
    ):
        for i in range(count):
            code = f'PTR{class_name}{i}'
            name = f'{class_name}{i + 1}'
            fight = PtrMplusFight.objects.create(
                report_code=code, fight_id=1, encounter_id=dungeon, keystone_level=16 + i,
                keystone_time_ms=1224000 - i * 23000, fight_started_at=now - timedelta(hours=i * 7),
                fetch_status='fetched', is_timed=True,
            )
            PtrMplusSample.objects.create(
                fight=fight, actor_id=1, class_name=class_name, spec_name=spec_name, role=SPEC_ROLE[class_name, spec_name],
                character_name=name, realm='测试服务器', region='US', dps=dps + i * 4000,
                hps=88000 + i * 4000 if class_name == "Evoker" else None,
                active_dps=dps + 30000, item_level=380 + i,
            )
            if class_name == 'Druid':
                persist_events(code, {1: [{
                    'sourceID': 1, 'source': {'id': 1, 'name': name, 'server': '测试服务器'}, 'specID': 102,
                    'race': 'Night Elf', 'hasteSpell': 850 + i * 17, 'critSpell': 700 + i * 12,
                    'talentTree': reference, 'gear': [
                        {'id': 291001, 'slot': 14, 'itemLevel': 380 + i, 'gems': [{'id': 291004}], 'permanentEnchant': 8050},
                        {'id': 291002, 'slot': 12}, {'id': 291003, 'slot': 13},
                    ],
                }]})
                WclConsumableObservation.objects.create(report_code=code, fight_id=1, actor_id=1,
                                                        payload={'food': [451921] if i else []})
    publish_ptr_mplus_snapshots(as_of=now)


class PtrMplusPortalTests(TestCase):
    def setUp(self):
        isolated_media(self)

    def test_routes_and_pending_snapshots(self):
        for name, path in (('portal_ptr_mplus_dps_rankings', RANKINGS), ('portal_ptr_mplus_dps_rankings_api', API),
                           ('portal_ptr_specs', SPECS), ('dashboard_ptr_mplus_config', CONFIG)):
            self.assertEqual(reverse(name), path)
        response = self.client.get(API)
        self.assertEqual((response.status_code, response.json()['status'], response.json()['data']), (200, 'empty', None))
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(self.client.post(API).status_code, 405)
        rankings_page = self.client.get(RANKINGS)
        self.assertContains(rankings_page, '12.2 PTR 大秘境 DPS 榜单')
        self.assertContains(rankings_page, '装等 380 及以上')
        self.assertContains(rankings_page, '0.8^天数 × 1.25^(层数 − 15)')
        self.assertContains(rankings_page, '综合榜每专精总计最多 20 份')
        board = BeautifulSoup(self.client.get(RANKINGS).content, 'html.parser')
        self.assertIsNotNone(board.select_one('.mplus-rank-shell .mplus-rank-panel'))
        self.assertFalse(board.select_one('.ptr-rank-method-fold').has_attr('open'))
        document = BeautifulSoup(self.client.get(SPECS).content, 'html.parser')
        self.assertEqual(len(document.select('#spec-class-grid .ptr-class')), 13)
        self.assertEqual(len(document.select('#spec-class-grid .ptr-class a[href^="/portal/ptr/spec/"]')), 40)
        self.assertEqual(len(document.select('#spec-class-grid h2 img[width="24"][src]')), 13)
        self.assertEqual(len(document.select('#spec-class-grid .ptr-spec-icon img[width="36"][src]')), 40)
        self.assertEqual(len(document.find_all(string='待采集')), 40)
        self.assertContains(self.client.get(BALANCE), '还没有此专精的 PTR 限时样本')
        for path in ('/portal/ptr/spec/Druid/Fire/', '/portal/ptr/spec/Ma.ge/Fire/'):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertRedirects(self.client.get('/portal/ptr/spec/druid/balance/'), BALANCE, fetch_redirect_response=False)

    def test_published_snapshot_links_and_sections(self):
        publish_fixture()
        rankings = self.client.get(API).json()
        self.assertEqual((rankings['status'], rankings['data']['branch'], rankings['data']['zone_id']), ('ok', 'ptr', 64))
        self.assertEqual(len(rankings['data']['scopes']), 9)
        self.assertEqual(rankings['data']['method']['sample_cap_per_spec'], 20)
        self.assertEqual(rankings['data']['method']['min_item_level'], 380)
        self.assertIsNone(rankings['data']['method']['decay_cap_days'])
        self.assertContains(self.client.get(SPECS), '全副本综合选样，每专精总计最多 20 份')
        self.assertContains(self.client.get(SPECS), '6/20')
        with patch('botend.portal.ptr_mplus.reverse', side_effect=lambda viewname: reverse(viewname)):
            page = self.client.get(BALANCE)
        document = BeautifulSoup(page.content, 'html.parser')
        for title in ('热门天赋树', '天赋模板与变化', '日志属性绿字区间', '组合选取率', '装备热门度',
                      '宝石热门度', '附魔热门度', '战斗消耗品', '种族分布', '入选限时日志',
                      '全副本按角色和副本去重，本专精共入选 6/20 份'):
            self.assertContains(page, title)
        for selector in ('.spec-detail-page .spec-overview-hero', '.stat-strip', '.secondary-stat-grid',
                         '.gear-slot-grid', '.enchant-popularity-matrix', '.popularity-card-grid'):
            self.assertIsNotNone(document.select_one(selector))
        self.assertContains(page, '12.2.0.71269')
        self.assertContains(page, '月华披风')
        self.assertEqual([item.get_text(strip=True) for item in document.select('.trinket-pair-item')],
                         ['晶核棱镜', '黎明号角'])
        self.assertFalse(document.select('main img[src=""], main img:not([src])'))
        self.assertTrue(document.select('.trinket-pair-item .gear-icon-placeholder'))
        self.assertTrue(document.select('.gear-pop-card a[href^="https://www.wowhead.com/ptr-2/item="]'))
        self.assertTrue(document.select('.talent-stage-svg path[data-child-key]'))
        self.assertTrue(document.select('.talent-node-card[href^="https://www.wowhead.com/ptr-2/spell="]'))
        self.assertEqual(document.find('a', string='PTR 天赋模拟器')['href'],
                         '/portal/talents/?class=Druid&spec=Balance&version=ptr')
        link = document.select_one('.ptr-runs-table a')
        self.assertTrue(link['href'].startswith('https://www.warcraftlogs.com/reports/PTRDruid'))
        self.assertEqual((link['target'], link['rel']), ('_blank', ['noopener', 'noreferrer']))
        self.assertEqual(len(document.select('.ptr-runs-table tbody tr')), 6)
        self.assertNotIn(' / US', document.select_one('.ptr-runs-table').get_text())
        self.assertNotIn('有效层数', document.select_one('.ptr-runs-table').get_text())

    def test_shared_talent_import_link_only_adds_version_when_requested(self):
        template = 'portal/spec_detail/_talent_log_code.html'
        context = {'build': {'code': 'Version+Loadout'}, 'class_name': 'Druid', 'spec_name': 'Balance'}
        for version in ('', 'ptr'):
            body = BeautifulSoup(render_to_string(template, dict(context, talent_version=version)), 'html.parser')
            self.assertEqual(body.select_one('[data-build-code]')['data-build-code'], 'Version+Loadout')
            self.assertEqual(body.find('a')['href'],
                             '/portal/talents/?class=Druid&spec=Balance&code=Version%2BLoadout'
                             + ('&version=ptr' if version else ''))

    def test_migration_is_idempotent_and_home_uses_seeded_links(self):
        seed = import_module('botend.migrations.0302_ptr_mplus_spotlight_tools').add_ptr_mplus_tools
        rows = PtrSpotlightItem.objects.filter(kind='tool', url__in=(RANKINGS, SPECS))
        self.assertEqual(rows.count(), 2)
        current, index = rows.get(url=RANKINGS), rows.get(url=SPECS)
        self.assertEqual(current.position + 1, index.position)
        current.title = '管理员重命名'
        current.save(update_fields=['title'])
        index.delete()
        editor = SimpleNamespace(connection=connection)
        seed(apps, editor)
        seed(apps, editor)
        self.assertEqual(rows.count(), 2)
        current.refresh_from_db()
        self.assertEqual(current.title, '管理员重命名')
        document = BeautifulSoup(self.client.get('/').content, 'html.parser')
        links = document.select('#home-ptr-spotlight .home-ptr-tool-links a')
        self.assertTrue({RANKINGS, SPECS}.issubset(link['href'] for link in links))

    def test_dashboard_access_save_validation_and_clear_in_beijing_time(self):
        self.assertEqual(self.client.get(CONFIG).status_code, 403)
        user = add_admin()
        limited = get_user_model().objects.create_user(username='无权限', is_staff=True)
        member = get_user_model().objects.create_user(username='非后台人员')
        user.dashboard_user_groups.first().users.add(member)
        for denied in (limited, member):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(CONFIG).status_code, 403)
            self.assertEqual(self.client.post(CONFIG, {'action': 'recompute'}).status_code, 403)
        self.client.force_login(user)
        page = self.client.get('/dashboard/')
        self.assertContains(page, '大秘境统计配置')
        sidebar = BeautifulSoup(page.content, 'html.parser').select_one('#sidebar a[href="/dashboard/ptr-mplus/"]')
        self.assertIsNotNone(sidebar)
        config = get_ptr_mplus_config()
        config.last_report_watermark_ms = 1765038299000
        config.save(update_fields=['last_report_watermark_ms'])
        fields = dict(action='save', enabled='on', season_name='测试服样例赛季', min_keystone_level=18,
                      min_item_level=380, sample_cap_per_spec=24, decay_factor=0.75, decay_cap_days=5,
                      cutoff_at='2027-01-21T07:45')
        fields.update({f'par_time_seconds_{eid}': 1801 for eid in DEFAULT_PTR_DUNGEON_TIMERS})
        self.assertEqual(self.client.post(CONFIG, dict(fields, timer_zone='99')).status_code, 409)
        with django_timezone.override('America/Los_Angeles'):
            self.assertRedirects(self.client.post(CONFIG, fields), CONFIG, fetch_redirect_response=False)
            self.assertContains(self.client.get(CONFIG), '2027-01-21T07:45')
        config.refresh_from_db()
        self.assertEqual(config.min_item_level, 380)
        self.assertEqual(config.cutoff_at, datetime(2027, 1, 20, 23, 45, tzinfo=timezone.utc))
        self.assertEqual(config.dungeon_timers_json['161195']['par_time_ms'], 1801000)
        self.assertEqual(config.last_report_watermark_ms, 1765038299000)
        invalid = self.client.post(CONFIG, dict(fields, min_keystone_level=1, min_item_level=0, par_time_seconds_161195=0))
        self.assertEqual(invalid.status_code, 400)
        self.assertTrue(invalid.context['form'].errors)
        config.refresh_from_db()
        self.assertEqual(config.min_keystone_level, 18)
        self.assertRedirects(self.client.post(CONFIG, dict(fields, clear_cutoff='1')), CONFIG, fetch_redirect_response=False)
        self.assertIsNone(PtrMplusConfig.objects.get(pk=1).cutoff_at)
        self.assertEqual(PtrMplusConfig.objects.get(pk=1).decay_cap_days, 5)
        self.assertRedirects(self.client.post(CONFIG, dict(fields, decay_cap_days='', min_item_level='')),
                             CONFIG, fetch_redirect_response=False)
        self.assertIsNone(PtrMplusConfig.objects.get(pk=1).decay_cap_days)
        self.assertIsNone(PtrMplusConfig.objects.get(pk=1).min_item_level)

    def test_dashboard_offline_recompute_and_csrf(self):
        admin = add_admin()
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(admin)
        self.assertEqual(csrf.post(CONFIG, {'action': 'recompute'}).status_code, 403)
        self.assertEqual(csrf.get(CONFIG).status_code, 200)
        with patch('botend.services.wcl_api_budget.graphql_request') as network:
            response = csrf.post(CONFIG, {'action': 'recompute'}, follow=True,
                                 HTTP_X_CSRFTOKEN=csrf.cookies['csrftoken'].value)
            network.assert_not_called()
        self.assertContains(response, '已更新快照，当前覆盖 0/40 个专精')
        self.assertEqual(csrf.get(API).json()['status'], 'ok')


class PtrMplusBrowserTests(StaticLiveServerTestCase):
    def test_ptr_pages_render_and_interact_in_both_themes_and_viewports(self):
        from playwright.sync_api import Error, expect, sync_playwright

        isolated_media(self)
        admin = add_admin()
        self.client.force_login(admin)
        PtrSpotlightSettings.objects.update_or_create(pk=1, defaults={
            'title': '12.2 测试服', 'news_heading': '测试服新闻', 'tools_heading': '测试服工具',
            'enabled': True, 'auto_news': False,
        })
        PtrSpotlightItem.objects.create(kind='news', title='测试服副本开放', url=BALANCE)
        for title, url in (('PTR 全职业数据', SPECS), ('PTR 大秘境 DPS 榜单', RANKINGS)):
            PtrSpotlightItem.objects.get_or_create(kind='tool', url=url, defaults={'title': title, 'enabled': True})
        publish_fixture()
        screenshots = environ.get('LMONITOR_PTR_MPLUS_SCREENSHOTS')
        tailwind = environ.get('LMONITOR_PTR_MPLUS_HOME_TAILWIND')
        assets = {}

        def external(route):
            url = route.request.url
            if tailwind and url.rstrip('/') == 'https://cdn.tailwindcss.com':
                route.fulfill(path=tailwind, content_type='text/javascript')
                return
            if screenshots and url.startswith('https://oss.wowdaily.cn/') and route.request.resource_type == 'image':
                if url not in assets:
                    try:
                        with requests.get(url, timeout=6) as response:
                            assets[url] = (response.headers.get('content-type', 'image/jpeg'), response.content) if response.ok else None
                    except requests.RequestException:
                        assets[url] = None
                if assets[url]:
                    content_type, data = assets[url]
                    route.fulfill(content_type=content_type, body=data)
                    return
            route.fulfill(status=200, body='')

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel='msedge')
            except Error:
                if not Path(pw.chromium.executable_path).is_file():
                    self.skipTest('需要已安装的 Edge 或 Chromium。')
                browser = pw.chromium.launch()
            with browser:
                for width, height in ((1366, 900), (390, 844)):
                    for theme in ('light', 'dark'):
                        with self.subTest(width=width, theme=theme):
                            context = browser.new_context(viewport={'width': width, 'height': height}, color_scheme=theme,
                                                          is_mobile=width == 390, has_touch=width == 390)
                            context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value,
                                                  'url': self.live_server_url}])
                            context.route('https://**/*', external)
                            page = context.new_page()
                            errors = []
                            page.on('pageerror', lambda exc: errors.append(str(exc)))
                            page.on('console', lambda event: errors.append(event.text)
                                    if event.type == 'error' and event.location['url'].startswith(self.live_server_url)
                                    and page.url != self.live_server_url + '/' else None)
                            page.set_default_timeout(10000)

                            def capture(name, locator=None):
                                self.assertEqual(page.locator('html').evaluate(
                                    "(el) => el.classList.contains('portal-theme-dark')"), theme == 'dark')
                                if name == 'home' and not tailwind:
                                    self.assertTrue(locator.evaluate(
                                        'el => el.getBoundingClientRect().right <= innerWidth + 1'))
                                else:
                                    widths = page.evaluate('[document.documentElement.scrollWidth, document.body.scrollWidth]')
                                    self.assertLessEqual(max(widths), width + 1, f'{name} {widths}')
                                if screenshots:
                                    options = {'style': '.portal-header{visibility:hidden}'} if locator else {}
                                    (locator or page).screenshot(path=str(Path(screenshots) / f'{name}-{width}-{theme}.png'), **options)

                            def decode_icons(selector):
                                if screenshots:
                                    page.locator(selector).evaluate_all(
                                        "icons => Promise.all(icons.map(icon => { icon.loading = 'eager'; return icon.decode(); }))")

                            page.goto(self.live_server_url)
                            routes = page.locator('#home-ptr-spotlight')
                            expect(routes.get_by_role('link', name='PTR 全职业数据', exact=False)).to_be_visible()
                            capture('home', routes)
                            routes.get_by_role('link', name='PTR 大秘境 DPS 榜单', exact=False).click()
                            expect(page).to_have_url(self.live_server_url + RANKINGS)
                            expect(page.locator('.mplus-rank-shell [data-rank-rows] .mplus-rank-row')).to_have_count(3)
                            expect(page.locator('.mplus-rank-tier-group[data-tier]')).to_have_count(7)
                            expect(page.locator('.mplus-rank-average-bar')).to_have_count(3)
                            expect(page.get_by_text('样本不足', exact=True)).to_be_visible()
                            decode_icons('.mplus-rank-tier-card img, .mplus-rank-plot img')
                            if screenshots:
                                expect(page.locator('.mplus-rank-tier-card img')).to_have_count(2)
                            capture('rankings')
                            capture('rankings-rows', page.locator('.mplus-rank-list-ptr'))
                            method = page.locator('.ptr-rank-method-fold')
                            self.assertFalse(method.evaluate('el => el.open'))
                            method.locator('summary').click()
                            self.assertTrue(method.evaluate('el => el.open'))
                            expect(method.locator('[data-rank-dedup]')).to_contain_text('忽略 WCL 上传区服差异')
                            expect(method.locator('[data-rank-dedup]')).to_contain_text('综合榜每专精总计最多 20 份')
                            expect(method.locator('[data-rank-method]')).to_contain_text('0.8^天数')
                            expect(method.locator('[data-method-timers] span')).to_have_count(8)
                            expect(method.get_by_text('钢铁码头 1,920 秒')).to_be_visible()
                            capture('rankings-method')
                            method.locator('summary').click()
                            page.get_by_role('tab', name='输出 (DPS)').press('ArrowRight')
                            expect(page.get_by_role('tab', name='坦克')).to_have_attribute('aria-selected', 'true')
                            expect(page.locator('[data-rank-rows]')).to_contain_text('防护战士')
                            page.get_by_role('button', name='钢铁码头', exact=False).click()
                            expect(page.locator('[data-rank-status]')).to_contain_text('暂无该角色')
                            page.get_by_role('tab', name='治疗').click()
                            expect(page.locator('[data-rank-rows]')).to_contain_text('恩护唤魔师')
                            expect(page.locator('[data-rank-rows]')).to_contain_text('2/20')
                            page.get_by_role('link', name='查看 PTR 全职业数据').click()
                            expect(page.locator('#spec-class-grid .ptr-class')).to_have_count(13)
                            expect(page.locator('#spec-class-grid .ptr-class a')).to_have_count(40)
                            columns = page.locator('#spec-class-grid').evaluate(
                                "el => getComputedStyle(el).gridTemplateColumns.split(' ').length")
                            self.assertEqual(columns, 1 if width == 390 else 3)
                            decode_icons('#spec-class-grid img')
                            capture('specs')
                            page.locator(f'.ptr-class a[href="{BALANCE}"]').click()
                            expect(page.get_by_role('heading', name='热门天赋树')).to_be_visible()
                            arrows = page.locator('.talent-popularity-section .talent-path[marker-end]')
                            expect(arrows.first).to_be_attached()
                            self.assertGreater(arrows.count(), 2)
                            active = page.locator('.talent-path.is-active').first
                            unlocked = page.locator('.talent-path.is-unlocked').first
                            expect(active).to_be_attached()
                            expect(unlocked).to_be_attached()
                            self.assertNotEqual(active.evaluate('el => getComputedStyle(el).stroke'),
                                                unlocked.evaluate('el => getComputedStyle(el).stroke'))
                            if width == 390:
                                strip = page.locator('.ptr-talent-strip')
                                self.assertGreater(strip.evaluate('el => el.scrollWidth - el.clientWidth'), 200)
                                self.assertGreater(strip.evaluate('el => { el.scrollLeft = 160; return el.scrollLeft; }'), 0)
                                strip.evaluate('el => el.scrollLeft = 0')
                            expect(page.locator('.ptr-runs-table a')).to_have_count(6)
                            expect(page.locator('.ptr-runs-table a').first).to_have_attribute('rel', 'noopener noreferrer')
                            expect(page.locator('.spec-detail-page .secondary-stat-grid')).to_be_visible()
                            expect(page.locator('.spec-detail-page .enchant-popularity-matrix')).to_be_visible()
                            expect(page.locator('.spec-detail-page img[src=""], .spec-detail-page img:not([src])')).to_have_count(0)
                            decode_icons('.talent-popularity-section img, .spec-overview-icon')
                            capture('detail')
                            capture('detail-tree', page.locator('.talent-popularity-section'))
                            capture('detail-logs', page.locator('.section-block:has(.ptr-runs-table)'))
                            page.goto(self.live_server_url + CONFIG)
                            expect(page.locator('.ptr-config-table input')).to_have_count(8)
                            expect(page.get_by_role('button', name='离线重算快照')).to_be_visible()
                            capture('dashboard')
                            if width == 390 and theme == 'dark':
                                page.get_by_role('button', name='离线重算快照').click()
                                expect(page.get_by_role('status')).to_contain_text('已更新快照')
                            self.assertEqual(errors, [])
                            context.close()
