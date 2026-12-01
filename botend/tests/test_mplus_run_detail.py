"""大秘境详情看板中转页、Top Runs 跳转与按需 WCL 日志匹配行为测试。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse

from botend.controller.plugins.portal.PortalMplusRunMonitor import PortalMplusRunMonitor
from botend.models import PortalMplusRun
from botend.services.rio_rankings_snapshot import _key, _mplus_to_dict, read_rankings


def _sample_rio_payload():
    return {
        "season": "season-mn-2",
        "keystone_run_id": 26390144,
        "mythic_level": 25,
        "clear_time_ms": 1750000,
        "keystone_time_ms": 1920999,
        "time_remaining_ms": 170999,
        "num_chests": 1,
        "score": 562.4,
        "completed_at": "2026-11-28T15:30:00.000Z",
        "dungeon": {
            "name": "Den of Nalorakk",
            "slug": "den-of-nalorakk",
            "num_bosses": 3,
            "map_challenge_mode_id": 586,
            "keystone_timer_ms": 1920999,
        },
        "weekly_modifiers": [
            {"id": 9, "slug": "tyrannical", "name": "Tyrannical", "icon": "achievement_boss_archaedas", "description": "Bosses tougher"},
        ],
        "roster": [
            {
                "role": "tank",
                "guild": {"name": "Echo"},
                "ranks": {"score": 562.4, "world": 1},
                "character": {
                    "name": "Naowh",
                    "path": "/characters/eu/tarren-mill/Naowh",
                    "region": {"slug": "eu"},
                    "realm": {"slug": "tarren-mill", "name": "Tarren Mill"},
                    "class": {"slug": "paladin", "name": "Paladin"},
                    "spec": {"slug": "protection", "name": "Protection", "role": "tank"},
                    "talentLoadout": {"loadoutText": "CIEAAAAAAAAAAAAAAAAAAAAAA"},
                },
                "items": {
                    "item_level_equipped": 678.5,
                    "items": {
                        "trinket1": {"item_id": 219308, "name": "Signet of the Priory", "item_level": 684},
                    },
                },
            }
        ],
    }


class MplusRunDetailTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_detail_page_only_fetches_through_data_endpoint_and_reuses_cache(self):
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = _sample_rio_payload()
        args = ["season-mn-2", 26390144]
        url = reverse("portal_mplus_run_detail", args=args)
        data_url = reverse("portal_mplus_run_data", args=args)

        with patch("botend.services.mplus_run_detail.requests.get", return_value=mock_resp) as mocked:
            first = self.client.get(url)
            self.assertContains(first, "正在加载 Raider.IO 场次详情")
            mocked.assert_not_called()

            response = self.client.get(data_url)
            self.assertEqual(response.status_code, 200)
            payload = response.json()
            self.assertEqual(payload["data"]["level"], 25)
            self.assertIn("Naowh", payload["html"])
            self.assertIn("残暴", payload["html"])
            self.assertNotIn("<!DOCTYPE", payload["html"])
            self.assertEqual(self.client.get(data_url).json(), payload)

            cached_page = self.client.get(url)
            self.assertContains(cached_page, "Naowh")
            self.assertContains(cached_page, "/portal/talents/?code=CIEAAAAAAAAAAAAAAAAAAAAAA")
            self.assertContains(cached_page, 'data-needs-load="false"')
            mocked.assert_called_once()

    def test_detail_page_displays_local_run_and_data_retry_bypasses_cached_failure(self):
        PortalMplusRun.objects.create(
            season="season-mn-2",
            region="eu",
            source="raiderio",
            rank=1,
            dungeon="Den of Nalorakk",
            dungeon_slug="den-of-nalorakk",
            level=25,
            time_seconds=1750,
            score=562.4,
            run_url="https://raider.io/mythic-plus-runs/26390144",
            party_json=json.dumps([{"role": "tank", "name": "LocalTank", "class_slug": "paladin", "spec_slug": "protection"}]),
        )
        args = ["season-mn-2", 26390144]
        url = reverse("portal_mplus_run_detail", args=args)
        data_url = reverse("portal_mplus_run_data", args=args)
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = _sample_rio_payload()

        with patch("botend.services.mplus_run_detail.requests.get", side_effect=[requests.Timeout("timeout"), mock_resp]) as mocked:
            self.assertContains(self.client.get(url), "LocalTank")
            mocked.assert_not_called()

            failure = self.client.get(data_url)
            self.assertEqual(failure.status_code, 502)
            self.assertIn("暂时无法从 Raider.IO", failure.json()["error"])
            self.assertContains(self.client.get(url), "LocalTank")
            mocked.assert_called_once()

            refreshed = self.client.get(data_url, {"refresh": "1"})
            self.assertEqual(refreshed.status_code, 200)
            self.assertContains(self.client.get(url), "Naowh")
            self.assertEqual(mocked.call_count, 2)

    def test_legacy_snapshot_repairs_links_for_summary_and_dungeon(self):
        season = "season-mn-2"
        run_id = 26390144
        dungeon = "den-of-nalorakk"
        legacy = {"run_url": f"https://raider.io/mythic-plus-runs/{run_id}"}
        filename = "0" * 32 + ".json"
        with TemporaryDirectory() as directory, override_settings(RIO_RANKINGS_SNAPSHOT_ROOT=directory):
            root = Path(directory)
            (root / "index.json").write_text(json.dumps({
                "schema": 1,
                "current_season": season,
                "entries": {_key("mplus", season, "world"): {"file": filename}},
            }), encoding="utf-8")
            (root / filename).write_text(json.dumps({
                "schema": 1,
                "coordinate": ["mplus", season, "world"],
                "items": [legacy],
                "runs_by_dungeon": {dungeon: [legacy]},
            }), encoding="utf-8")

            summary = read_rankings("mplus", catalog=True)
            selected = read_rankings("mplus", dungeon=dungeon)

        expected = (f"https://raider.io/mythic-plus-runs/{season}/{run_id}",
                    reverse("portal_mplus_run_detail", args=[season, run_id]))
        for row in (summary["items"][0], summary["runs_by_dungeon"][dungeon][0], selected["items"][0]):
            self.assertEqual((row["run_url"], row["detail_url"]), expected)

    def test_monitor_prefers_full_run_url_and_falls_back_to_season_qualified_url(self):
        season = "season-mn-2"
        base_url = f"https://raider.io/mythic-plus-runs/{season}/26390144"
        run = {"keystone_run_id": 26390144, "dungeon": {"name": "Den of Nalorakk", "slug": "den-of-nalorakk"}}
        monitor = PortalMplusRunMonitor(Mock(), Mock())
        for rank, source_url, expected in (
            (1, None, base_url),
            (2, base_url + "-25-den-of-nalorakk", base_url + "-25-den-of-nalorakk"),
            (3, base_url.replace("26390144", "26390145"), base_url),
        ):
            monitor._upsert_row({"rank": rank, "run": {**run, "url": source_url}},
                                source="raiderio", season=season, region="world")
            self.assertEqual(PortalMplusRun.objects.get(rank=rank).run_url, expected)

    def test_top_runs_projections_include_detail_url(self):
        row = PortalMplusRun(
            season="season-mn-2",
            region="world",
            source="raiderio",
            rank=1,
            dungeon="Den of Nalorakk",
            dungeon_slug="den-of-nalorakk",
            level=25,
            time_seconds=1750,
            score=562.4,
            run_url="https://raider.io/mythic-plus-runs/26390144",
        )
        projected = _mplus_to_dict(row)
        expected = reverse("portal_mplus_run_detail", args=["season-mn-2", 26390144])
        self.assertEqual(projected["detail_url"], expected)
        self.assertEqual(projected["run_url"], "https://raider.io/mythic-plus-runs/season-mn-2/26390144")

        rendered = render_to_string(
            "portal/spec_detail/_player_raiderio_run.html",
            {"run": {"dungeon_name": "测试副本", "level": 25, "detail_url": expected, "url": row.run_url}},
        )
        self.assertIn(f'href="{expected}"', rendered)
        self.assertIn("详情看板 →", rendered)

    def test_combat_log_lookup_matches_wcl_or_reports_failure(self):
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = _sample_rio_payload()
        mock_resp.raise_for_status.return_value = None
        lookup_url = reverse("portal_mplus_run_combat_log", args=["season-mn-2", 26390144])

        # 命中公开 WCL 战斗日志
        from django.utils.dateparse import parse_datetime
        target_end_ms = int(parse_datetime(_sample_rio_payload()["completed_at"]).timestamp() * 1000)
        wcl_char_resp = {
            "characterData": {
                "character": {
                    "recentReports": {
                        "data": [{"code": "AbCdEfGh12345678", "startTime": target_end_ms - 2_000_000, "endTime": target_end_ms + 100_000}]
                    }
                }
            }
        }
        wcl_reports = [{
            "code": "AbCdEfGh12345678",
            "startTime": target_end_ms - 2_000_000,
            "fights": [{
                "id": 7,
                "keystoneLevel": 25,
                "startTime": 250_000,
                "endTime": 2_000_000,
                "gameZone": {"id": 586},
            }],
        }]
        with patch("botend.services.mplus_run_detail.requests.get", return_value=mock_resp), \
             patch("botend.services.mplus_run_detail.wcl.read", return_value=wcl_char_resp), \
             patch("botend.services.mplus_run_detail.combat_wcl_catalog.fetch_reports", return_value=wcl_reports):
            ok_resp = self.client.get(lookup_url)
        self.assertEqual(ok_resp.status_code, 200)
        data = ok_resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["url"], reverse("combat_wcl_single", args=["AbCdEfGh12345678", 7]))

        # 未匹配到日志时返回明确抓取失败提示
        cache.clear()
        with patch("botend.services.mplus_run_detail.requests.get", return_value=mock_resp), \
             patch("botend.services.mplus_run_detail.wcl.read", return_value={"characterData": {"character": {"recentReports": {"data": []}}}}):
            miss_resp = self.client.get(lookup_url)
        self.assertEqual(miss_resp.status_code, 200)
        miss_data = miss_resp.json()
        self.assertFalse(miss_data["ok"])
        self.assertIn("日志抓取失败", miss_data["message"])
