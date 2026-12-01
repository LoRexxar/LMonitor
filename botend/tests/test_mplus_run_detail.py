"""大秘境详情看板中转页、Top Runs 跳转与按需 WCL 日志匹配行为测试。"""

import json
from unittest.mock import Mock, patch

import requests
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from botend.models import PortalMplusRun
from botend.services import mplus_run_detail as service
from botend.services.rio_rankings_snapshot import _mplus_to_dict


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

    def test_detail_page_fetches_once_and_caches_and_links_player(self):
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = _sample_rio_payload()
        mock_resp.raise_for_status.return_value = None

        url = reverse("portal_mplus_run_detail", args=["season-mn-2", 26390144])
        with patch("botend.services.mplus_run_detail.requests.get", return_value=mock_resp) as mocked:
            first = self.client.get(url)
            second = self.client.get(url)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(mocked.call_count, 1)
        body = first.content.decode("utf-8")
        self.assertIn("+25", body)
        self.assertIn("Naowh", body)
        self.assertIn("678.5", body)
        self.assertIn("残暴", body)
        self.assertIn("日志详细分析", body)
        self.assertIn("/portal/talents/?code=CIEAAAAAAAAAAAAAAAAAAAAAA", body)

    def test_detail_page_degrades_to_local_mplus_run_when_rio_fails(self):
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
            run_url="https://raider.io/mythic-plus-runs/season-mn-2/26390144-25-den-of-nalorakk",
            party_json=json.dumps([{"role": "tank", "name": "LocalTank", "class_slug": "paladin", "spec_slug": "protection"}]),
        )
        url = reverse("portal_mplus_run_detail", args=["season-mn-2", 26390144])
        with patch("botend.services.mplus_run_detail.requests.get", side_effect=requests.Timeout("timeout")):
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("LocalTank", body)
        self.assertIn("Raider.IO 实时接口暂不可达", body)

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
            run_url="https://raider.io/mythic-plus-runs/season-mn-2/26390144-25-den-of-nalorakk",
        )
        projected = _mplus_to_dict(row)
        expected = reverse("portal_mplus_run_detail", args=["season-mn-2", 26390144])
        self.assertEqual(projected["detail_url"], expected)

        rendered = render_to_string(
            "portal/spec_detail/_player_raiderio_run.html",
            {"run": {"dungeon_name": "测试副本", "level": 25, "detail_url": expected, "url": row.run_url}},
        )
        self.assertIn(f'href="{expected}"', rendered)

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
