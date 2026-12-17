"""公开实战只属于运维指定的账号，撤下后旧链接与页面缓存都应失效。"""
import gzip
import hashlib
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from botend.services import combat_log_replay, combat_boss_mechanics, combat_ptr_samples as samples, combat_wcl_index as index


class PublicRaidSampleTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(COMBAT_LOG_ROOT=self.root / "archives"))
        self.owner = get_user_model().objects.create_user(username="收录账号")
        self.other = get_user_model().objects.create_user(username="其他账号")
        self.code = "ABCDEFGHIJKLMNOP"
        fight = dict(id=7, name="Azerite Elemental", encounterID=53540, difficulty=4, kill=True,
                     startTime=0, endTime=10000, fightPercentage=100, keystoneLevel=None)
        raw = dict(code=self.code, visibility="public", title="测试", zone={"id": 60, "name": "The Worldcore (PTR)"},
                   startTime=1800000000000, fights=[fight], masterData=dict(
                       actors=[dict(id=1, name="甲", gameID=1, type="Player"),
                               dict(id=2, name="Azhemoth", gameID=271466, type="NPC"),
                               dict(id=3, name="其他单位", gameID=123, type="NPC")],
                       abilities=[dict(gameID=1310959, name="Rupturing Spikes"),
                                  dict(gameID=1310960, name="Rupturing Spikes")]))
        def event(t, kind, sid, src=2):
            return dict(fight=7, sourceID=src, targetID=1, timestamp=t, type=kind, abilityGameID=sid,
                        amount=80, hitPoints=150, maxHitPoints=300, resourceActor=2, mapID=2705, x=10, y=20)
        events = [dict(event(100, "cast", 1310959), targetID=0), event(110, "applydebuff", 1310960),
                  event(200, "damage", 1310960, 3), event(300, "damage", 1310960),
                  event(400, "death", 0), dict(event(9000, "cast", 1310959), targetID=0),
                  event(9200, "applydebuff", 1310960)]
        self.package = self.root / f"{self.code}-7.jsonl.gz"
        with gzip.open(self.package, "wt", encoding="utf8") as dst:
            for payload in (raw, dict(data=events[:2], nextPageTimestamp=200),
                            dict(data=events[2:], nextPageTimestamp=None)):
                dst.write(json.dumps(payload) + "\n")
        row = dict(code=self.code, id=7, boss=53540, level=4, kill=True, ending=[True], events=7, pages=2,
                   duration=10000, fingerprint="abcdef", count=1, date="2026-12-04 03:40",
                   sha256=hashlib.sha256(self.package.read_bytes()).hexdigest())
        manifest = json.dumps([row]).encode()
        (self.root / "manifest.json").write_bytes(manifest)
        self.enterContext(patch.object(samples, "MANIFEST_SHA256", hashlib.sha256(manifest).hexdigest()))
        self.key = samples.key(self.owner, row)
        self.public = self.enterContext(patch.object(index, "read", return_value=dict(code=self.code, visibility="public")))

    def command(self, action):
        call_command("import_combat_ptr", user_id=self.owner.pk, source=self.root,
                     batch=samples.BATCH, action=action, stdout=StringIO())

    def test_batch_and_wave(self):
        self.command("preview")
        self.assertFalse(samples.catalog(self.owner))
        self.command("apply")
        first = samples.catalog(self.owner)
        self.command("apply")
        self.command("verify")
        self.assertEqual(first, samples.catalog(self.owner))
        self.public.assert_not_called()
        report = index.resolve(self.owner, self.key)
        with combat_boss_mechanics.analysis.database(report) as db:
            fight = dict(db.execute("SELECT * FROM fight").fetchone())
        self.assertEqual((fight["name"], fight["result"]), ("艾泽巨兽", "击杀"))
        checks = combat_boss_mechanics.evaluate_fight(report, fight)
        wave = next(x for x in checks["items"] if x["id"] == "rupturing_spikes")
        self.assertEqual((wave["total_damage"], wave["deaths"], wave["status"]), (80, 1, "warn"))
        self.assertEqual(wave["occurrences"][1]["status_label"], "已观测")
        self.assertEqual(wave["occurrences"][1]["target_name"], "甲")
        _, replay = combat_log_replay.read(report, 7)
        marker = next(e for e in replay["mechanics"]["events"] if e["t"] == 9000)
        self.assertEqual(marker["status_label"], "已观测")
        self.assertEqual(marker["target_id"], marker["targets"][0])
        self.package.write_bytes(b"broken")
        with self.assertRaises(CommandError):
            self.command("apply")
        self.assertEqual(first, samples.catalog(self.owner))

    def test_scope_and_revocation(self):
        self.command("apply")
        urls = [reverse("combat_analysis", args=[self.key]) + "?fight=7",
                reverse("combat_replay", args=[self.key, 7]) + "?chunk=0",
                reverse("combat_evidence", args=[self.key, 1])]
        self.assertEqual(self.client.get(urls[0]).status_code, 302)
        self.client.force_login(self.other)
        for url in [reverse("combat_logs") + "?source=ptr", *urls]:
            self.assertEqual(self.client.get(url).status_code, 404)
        self.public.assert_not_called()
        self.client.force_login(self.owner)
        for url in urls:
            self.assertEqual(self.client.get(url, HTTP_SEC_FETCH_DEST="empty").status_code, 200, url)
        self.assertEqual(self.public.call_count, 1)
        permission = samples.visibility_key(self.owner, samples.catalog(self.owner)[self.key])
        self.assertIs(cache.get(permission), True)
        cache.delete(permission)
        cache.set(f"wcl-view:{self.key}", True, 30)
        self.addCleanup(cache.delete, f"wcl-view:{self.key}")
        self.public.return_value["visibility"] = "private"
        for url in urls:
            self.assertEqual(self.client.get(url, HTTP_SEC_FETCH_DEST="empty").status_code, 404)
        self.assertIsNone(cache.get(permission))
        self.public.side_effect = index.wcl.WclError("上游不可达")
        self.assertEqual(self.client.get(urls[1], HTTP_SEC_FETCH_DEST="empty").status_code, 503)
        self.assertIsNone(cache.get(permission))
        self.public.side_effect = None
        self.public.return_value["visibility"] = "public"
        self.assertEqual(self.client.get(urls[1], HTTP_SEC_FETCH_DEST="empty").status_code, 200)
        self.assertIs(cache.get(permission), True)
        self.command("withdraw")
        self.assertEqual(self.client.get(urls[1], HTTP_SEC_FETCH_DEST="empty").status_code, 404)
        self.assertIsNone(cache.get(permission))
        self.assertIsNone(index.resolve(self.owner, self.key))

    def test_ptr_is_an_account_scoped_source_in_the_shared_library(self):
        self.command("apply")
        url = reverse("combat_logs")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(url), 'value="ptr"')
        self.client.force_login(self.owner)
        for params in ({}, {"source": "uploads"}):
            page = self.client.get(url, params)
            self.assertContains(page, 'class="log-action ptr-entry"')
            self.assertContains(page, '<option value="ptr">12.2 PTR 团本 · 1 场</option>')
            self.assertContains(page, 'id="log-selection"')
        page = self.client.get(url, {"source": "ptr", "boss": 53540, "level": 4,
                                     "also": self.code, "analyze": "battle", "channel": "private"})
        self.assertTemplateUsed(page, "dashboard/combat_library.html")
        self.assertContains(page, '<option value="ptr" selected>')
        self.assertContains(page, 'class="library-row"')
        self.assertContains(page, 'panel=mechanics')
        self.assertContains(page, reverse("combat_replay", args=[self.key, 7]))
        self.assertNotContains(page, "data-log-choice")
        self.assertNotContains(page, "data-sync-url")
        self.assertNotContains(page, 'id="log-selection"')
        self.public.assert_not_called()
        report = self.client.get(reverse("combat_analysis", args=[self.key]), {"fight": 7})
        self.assertContains(report, "?source=ptr#ptr-return")
        self.command("withdraw")
        self.assertNotContains(self.client.get(url), "ptr-entry")
