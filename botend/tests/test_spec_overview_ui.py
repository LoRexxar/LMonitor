import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.core.cache import cache
from django.test import TestCase, override_settings


@override_settings(ALLOWED_HOSTS=['testserver'])
class SpecOverviewIntegrationTests(TestCase):
    """The rendered overview must form a real, independently loadable HTTP graph."""

    def _rendered_endpoints(self):
        response = self.client.get('/portal/spec/Mage/Fire/')
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.content, 'html.parser')
        cards = soup.select('#spec-overview [data-spec-module]')
        self.assertEqual(len(cards), 3)
        return {card['data-spec-module']: card.get('data-endpoint') for card in cards}

    @patch('botend.services.spec_overview_service.SpecOverviewService._aggregate', return_value=({}, None))
    def test_all_three_rendered_endpoints_resolve_and_return_json(self, aggregate):
        endpoints = self._rendered_endpoints()
        self.assertEqual(set(endpoints), {'players', 'mythic-plus', 'raid'})
        for module, endpoint in endpoints.items():
            with self.subTest(module=module, endpoint=endpoint):
                response = self.client.get(endpoint)
                self.assertNotEqual(response.status_code, 404)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Type'], 'application/json')
                self.assertIsInstance(response.json(), dict)

        self.assertEqual(aggregate.call_count, 3)

    @patch('botend.services.spec_overview_service.SpecOverviewService._aggregate')
    def test_stats_endpoints_are_independent_service_projections(
        self, aggregate,
    ):
        aggregate.side_effect = [
            ({'players': [{'rank': 1}], 'updated_at': 'players-time'}, None),
            ({'dungeons': [{'dungeon_id': 11}]}, None),
            ({'zone_groups': [{'zone_id': 22, 'bosses': []}]}, None),
        ]
        endpoints = self._rendered_endpoints()

        players = self.client.get(endpoints['players']).json()
        mythic = self.client.get(endpoints['mythic-plus']).json()
        raid = self.client.get(endpoints['raid']).json()

        self.assertEqual(players, {
            'source': 'Raider.IO', 'updated_at': 'players-time',
            'players': [{'rank': 1}], 'total': 1, 'page': 1, 'pages': 1,
        })
        self.assertEqual(mythic['source'], 'Warcraft Logs')
        self.assertEqual(mythic['metric_unit'], 'DPS')
        self.assertEqual(mythic['dungeons'], [{'dungeon_id': 11}])
        self.assertIn('updated_at', mythic)
        self.assertEqual(raid['source'], 'Warcraft Logs')
        self.assertEqual(raid['zone_groups'], [{'zone_id': 22, 'bosses': []}])
        self.assertEqual(raid['difficulties'], [])
        self.assertIn('updated_at', raid)

    @patch('botend.services.spec_overview_service.SpecOverviewService._aggregate')
    def test_stats_overviews_expose_only_summary_fields_needed_by_first_screen(self, aggregate):
        aggregate.side_effect = [
            ({
                'dungeons': [{
                    'dungeon_id': 11, 'dungeon_name': 'Test dungeon', 'sample_size': 24,
                    'dps': {'median': 123456, 'avg': 120000, 'p75': 130000},
                    'keystone': {'avg': 12.5, 'max': 18},
                    'clear_time': {'median_fmt': '24:00', 'avg_fmt': '25:00'},
                    'talent_popularity': [{'name': 'Heavy payload'}],
                    'talent_usage': {'nodes': ['heavy']},
                    'talent_popularity_tree': {'tree': ['heavy']},
                    'gear_popularity': [{'item_id': 123}],
                    'gem_popularity': [{'item_id': 456}],
                    'enchant_popularity': [{'spell_id': 789}],
                    'top5': [{'character_name': 'Not for overview'}],
                }],
            }, None),
            ({
                'zone_groups': [{
                    'zone_id': 22, 'zone_name': 'Test raid', 'zone_cn': '测试团本',
                    'bosses': [{
                        'boss_id': 33, 'boss_name': 'Test boss', 'sample_size': 48,
                        'dps': {'median': 234567, 'avg': 230000, 'p75': 240000},
                        'kill_time': {'median_fmt': '05:00', 'avg_fmt': '05:30'},
                        'talent_popularity': [{'name': 'Heavy payload'}],
                        'talent_usage': {'nodes': ['heavy']},
                        'gear_popularity': [{'item_id': 123}],
                        'top5': [{'character_name': 'Not for overview'}],
                    }],
                }],
            }, None),
        ]
        endpoints = self._rendered_endpoints()

        mythic = self.client.get(endpoints['mythic-plus']).json()
        raid = self.client.get(endpoints['raid']).json()

        self.assertEqual(mythic['dungeons'], [{
            'dungeon_id': 11, 'dungeon_name': 'Test dungeon', 'sample_size': 24,
            'dps': {'median': 123456, 'avg': 120000},
            'keystone': {'avg': 12.5}, 'clear_time': {'median_fmt': '24:00'},
        }])
        self.assertEqual(raid['zone_groups'], [{
            'zone_id': 22, 'zone_name': 'Test raid', 'zone_cn': '测试团本',
            'bosses': [{
                'boss_id': 33, 'boss_name': 'Test boss', 'sample_size': 48,
                'dps': {'median': 234567, 'avg': 230000},
                'kill_time': {'median_fmt': '05:00'},
            }],
        }])

    @patch('botend.services.spec_overview_service.SpecOverviewService._aggregate')
    def test_stats_overviews_ignore_malformed_collection_fields(self, aggregate):
        aggregate.side_effect = [
            ({'dungeons': 1}, None),
            ({'zone_groups': [{'zone_id': 22, 'bosses': 1}]}, None),
        ]
        endpoints = self._rendered_endpoints()

        self.assertEqual(self.client.get(endpoints['mythic-plus']).json()['dungeons'], [])
        self.assertEqual(self.client.get(endpoints['raid']).json()['zone_groups'], [
            {'zone_id': 22, 'bosses': []},
        ])

    def test_stats_endpoints_reject_stale_season_projection(self):
        with tempfile.TemporaryDirectory() as media_root:
            season_id = 99
            base = Path(media_root) / 'aggregated' / str(season_id) / 'Mage' / 'Fire'
            base.mkdir(parents=True)
            (base / 'dungeon.json').write_text(json.dumps({
                'dungeons': [{'dungeon_id': 1, 'dungeon_name': 'Season one dungeon'}],
            }), encoding='utf-8')
            (base / 'raid.json').write_text(json.dumps({
                'zone_groups': [{'zone_id': 1, 'bosses': [{'boss_id': 2, 'boss_name': 'Season one boss'}]}],
            }), encoding='utf-8')
            cache.clear()
            active_season = SimpleNamespace(
                id=season_id, rio_season='test', season_name='Test season', season_key='test-season',
                mplus_encounters=[{'id': 3, 'name': 'Season two dungeon'}],
                raid_encounters=[{'id': 4, 'name': 'Season two boss'}],
            )
            with override_settings(MEDIA_ROOT=media_root), patch(
                'botend.services.spec_overview_service.SpecStatsService.get_active_season',
                return_value=active_season,
            ):
                endpoints = self._rendered_endpoints()
                self.assertEqual(self.client.get(endpoints['mythic-plus']).json()['dungeons'], [])
                self.assertEqual(self.client.get(endpoints['raid']).json()['zone_groups'], [])

    def test_players_aggregate_is_not_rejected_by_raid_encounter_projection(self):
        with tempfile.TemporaryDirectory() as media_root:
            season_id = 99
            base = Path(media_root) / 'aggregated' / str(season_id) / 'Mage' / 'Fire'
            base.mkdir(parents=True)
            (base / 'leaderboard.json').write_text(json.dumps({
                'players': [{'id': 7, 'rank': 1, 'character_name': 'Ranked'}], 'total': 1,
            }), encoding='utf-8')
            cache.clear()
            active_season = SimpleNamespace(
                id=season_id, rio_season='test', season_name='Test season', season_key='test-season',
                raid_encounters=[{'id': 4, 'name': 'Raid boss'}],
            )
            with override_settings(MEDIA_ROOT=media_root), patch(
                'botend.services.spec_overview_service.SpecStatsService.get_active_season',
                return_value=active_season,
            ):
                endpoint = self._rendered_endpoints()['players']
                self.assertEqual(self.client.get(endpoint).json()['players'][0]['character_name'], 'Ranked')

    def test_stats_endpoints_prefer_aggregate_files_and_refresh_after_atomic_projection_replace(self):
        with tempfile.TemporaryDirectory() as media_root:
            season_id = 99
            base = Path(media_root) / 'aggregated' / str(season_id) / 'Mage' / 'Fire'
            base.mkdir(parents=True)
            (base / 'leaderboard.json').write_text(json.dumps({
                'players': [{'id': 7, 'character_name': 'Safe'}], 'total': 1,
            }), encoding='utf-8')
            (base / 'dungeon.json').write_text(json.dumps({
                '_data_contract': 'wcl-log-v2', 'dungeons': [{'dungeon_id': 3}], 'updated_at': 'aggregate-time',
            }), encoding='utf-8')
            (base / 'raid.json').write_text(json.dumps({
                '_data_contract': 'wcl-log-v2', 'zone_groups': [{'zone_id': 4, 'bosses': []}],
            }), encoding='utf-8')
            cache.clear()
            with override_settings(MEDIA_ROOT=media_root), patch(
                'botend.services.spec_overview_service.SpecStatsService.get_active_season',
                return_value=SimpleNamespace(
                    id=season_id, rio_season='test', season_name='Test season', season_key='test-season',
                ),
            ), patch(
                'botend.services.spec_overview_service.SpecStatsService.get_player_list'
            ) as live_players, patch(
                'botend.services.spec_overview_service.SpecStatsService.get_dungeon_overview'
            ) as live_dungeons, patch(
                'botend.services.spec_overview_service.SpecStatsService.get_raid_overview'
            ) as live_raid:
                endpoints = self._rendered_endpoints()
                players = self.client.get(endpoints['players']).json()
                mythic = self.client.get(endpoints['mythic-plus']).json()
                raid = self.client.get(endpoints['raid']).json()
                replacement = base / 'dungeon.next.json'
                replacement.write_text(json.dumps({
                    '_data_contract': 'wcl-log-v2', 'dungeons': [{'dungeon_id': 3, 'sample_size': 42}], 'updated_at': 'replacement-time',
                }), encoding='utf-8')
                current_mtime = (base / 'dungeon.json').stat().st_mtime_ns
                os.utime(replacement, ns=(current_mtime + 1, current_mtime + 1))
                os.replace(replacement, base / 'dungeon.json')
                self.assertEqual(
                    self.client.get(endpoints['mythic-plus']).json()['updated_at'], 'replacement-time'
                )
            live_players.assert_not_called()
            live_dungeons.assert_not_called()
            live_raid.assert_not_called()
            self.assertEqual(players['players'][0]['detail_url'], '/portal/character/?player_id=7')
            self.assertEqual(mythic['updated_at'], 'aggregate-time')
            self.assertEqual(raid['zone_groups'][0]['zone_id'], 4)


class SpecOverviewDOMContractTests(TestCase):
    """Keep only structural/failure-isolation contracts that HTTP tests cannot cover."""

    def test_cards_keep_independent_state_and_content_nodes(self):
        response = self.client.get('/portal/spec/Mage/Fire/')
        soup = BeautifulSoup(response.content, 'html.parser')
        cards = soup.select('#spec-overview [data-spec-module]')
        self.assertEqual(len(cards), 3)
        for card in cards:
            self.assertIsNotNone(card.select_one('[data-module-state][role="status"]'))
            self.assertIsNotNone(card.select_one('[data-module-content]'))

    def test_loader_is_failure_isolated_for_live_data_modules(self):
        js = (Path(__file__).resolve().parents[2] / 'static/portal/js/spec-overview.js').read_text()
        self.assertIn('cards.forEach(loadModule)', js)
        self.assertIn('fetch(endpoint', js)
        self.assertIn('payload?.status === "not_ready"', js)
        self.assertIn('description.detail_url', js)
        self.assertIn('AbortController', js)
        self.assertIn('signal: controller.signal', js)

    def test_raid_difficulties_render_as_switchable_tabs_inside_the_raid_module(self):
        js = (Path(__file__).resolve().parents[2] / 'static/portal/js/spec-overview.js').read_text()

        self.assertIn('spec-module-raid-tabs', js)
        self.assertIn('tabList.setAttribute("role", "tablist")', js)
        self.assertIn('aria-selected', js)
        self.assertIn('panel.setAttribute("role", "tabpanel")', js)
        self.assertIn('button.addEventListener("click", () => activateTab(index))', js)

    @patch('botend.portal.spec_detail_views._load_json')
    @patch('botend.portal.spec_detail_views._base_context')
    def test_raid_detail_uses_the_selected_heroic_aggregate_and_keeps_its_difficulty_in_boss_links(
        self, base_context, load_json,
    ):
        base_context.return_value = {
            'season': SimpleNamespace(id=99, raid_encounters=[{'id': 33}]),
            'nav': SimpleNamespace(class_cn='法师', spec_cn='火焰', icon=''),
            'class_name': 'Mage', 'spec_name': 'Fire', 'all_specs': [],
        }
        load_json.return_value = {
            'zone_groups': [{'zone_id': 1, 'bosses': [{'boss_id': 33, 'boss_name': '史诗首领'}]}],
            'difficulties': [
                {'difficulty': 5, 'label': '史诗团本表现', 'zone_groups': [{'zone_id': 1, 'bosses': [{'boss_id': 33, 'boss_name': '史诗首领'}]}]},
                {'difficulty': 4, 'label': '英雄团本表现', 'zone_groups': [{'zone_id': 1, 'bosses': [{'boss_id': 33, 'boss_name': '英雄首领'}]}]},
            ],
        }

        response = self.client.get('/portal/spec/Mage/Fire/raid/?difficulty=4')

        self.assertContains(response, '英雄团本表现')
        self.assertContains(response, '英雄首领')
        self.assertContains(response, 'boss_id=33&amp;difficulty=4')

    def test_overview_assets_keep_cache_query_outside_static_path(self):
        response = self.client.get('/portal/spec/Mage/Fire/')
        content = response.content.decode()

        self.assertRegex(content, r'<link rel="stylesheet" href="/static/portal/css/spec-overview\.css\?v=[^"]+">')
        self.assertRegex(content, r'<script src="/static/portal/js/spec-overview\.js\?v=[^"]+" defer></script>')
        self.assertNotIn('spec-overview.js%3Fv', content)
        self.assertNotIn('spec-overview.css%3Fv', content)

    def test_overview_keeps_only_live_data_modules_and_standard_portal_header(self):
        response = self.client.get('/portal/spec/Mage/Fire/')
        soup = BeautifulSoup(response.content, 'html.parser')
        js = (Path(__file__).resolve().parents[2] / 'static/portal/js/spec-overview.js').read_text()

        self.assertEqual(
            {card['data-spec-module'] for card in soup.select('#spec-overview [data-spec-module]')},
            {'players', 'mythic-plus', 'raid'},
        )
        self.assertIsNone(soup.select_one('#module-simc'))
        self.assertNotIn('/portal/api/simc-benchmarks/', response.content.decode())
        self.assertIsNotNone(soup.select_one('.portal-header'))
        self.assertIn('中位 DPS', js)
        self.assertIn('M+ 评分', js)
        self.assertIn('样本有限', js)
        self.assertIn('dungeon_id', js)
        self.assertIn('boss_id', js)
        self.assertNotIn('renderSimc', js)
        self.assertNotIn('simc-benchmarks', js)

    def test_popularity_gem_icons_use_cdn_supported_small_variant(self):
        template_dir = Path(__file__).resolve().parents[1] / 'templates/portal/spec_detail'
        for template_name in ('dungeon_stats.html', 'raid_stats.html'):
            with self.subTest(template=template_name):
                content = (template_dir / template_name).read_text()
                self.assertIn("{% wow_icon gem.icon 'small' %}", content)
                self.assertNotIn("{% wow_icon gem.icon 'tiny' %}", content)

    def test_all_spec_stat_pages_share_the_overview_identity_and_tabs(self):
        template_dir = Path(__file__).resolve().parents[1] / 'templates/portal/spec_detail'
        expected_tabs = {
            'player_list.html': 'overview',
            'dungeon_stats.html': 'dungeons',
            'raid_stats.html': 'raid',
        }
        for template_name, active_tab in expected_tabs.items():
            with self.subTest(template=template_name):
                content = (template_dir / template_name).read_text()
                self.assertIn("portal/spec_detail/_overview_identity_and_tabs.html", content)
                self.assertIn('spec-overview.css', content)
                self.assertIn(f'active_tab="{active_tab}"', content)
