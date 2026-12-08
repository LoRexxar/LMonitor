from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connections
from django.test import Client, TestCase
from django.urls import reverse

from botend.models import CombatLogReport, WclUserBinding, WowSpellSnapshot
from botend.services import combat_wcl_index as index
from botend.services import combat_log_analysis as analysis, combat_replay_activity as activity
from botend.services import combat_loading, combat_wcl_account as wcl


class WclSingleFixture:
    code = "A" * 16

    def setUp(self):
        super().setUp()
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(COMBAT_LOG_ROOT=Path(root)/"logs"))
        self.user = get_user_model().objects.create_user(username="单场测试")
        self.client.force_login(self.user)
        self.url = reverse("combat_wcl_single",args=[self.code,12])
        self.requests = []
        self.enterContext(patch.object(index,"read",side_effect=self.upstream))

    def upstream(self, binding, query, variables):
        self.requests.append((query,variables))
        if query == index.ACCESS:
            return {"code":self.code}
        if query == index.META:
            fight = dict(id=12,encounterID=12923,name="Voidscar Arena",difficulty=10,
                         keystoneLevel=21,keystoneAffixes=[],kill=False,fightPercentage=None,
                         startTime=1000,endTime=11000,dungeonPulls=[
                             dict(id=1,encounterID=0,name="第一组",startTime=1000,endTime=3000,kill=False),
                             dict(id=2,encounterID=77,name="测试首领",startTime=7000,endTime=10000,kill=True)])
            actors = [dict(id=1,type="Player",gameID=123,name="队员"),dict(id=2,type="NPC",gameID=77,name="敌人")]
            return dict(code=self.code,title="测试日志",zone={"id":55,"name":"Mythic+ Season 2"},startTime=1730000000000,
                        fights=[fight],masterData=dict(actors=actors,abilities=[dict(gameID=5,name="技能")]))
        if query != index.EVENTS:
            self.fail("意外的数据请求")
        if variables["start"] == 1000:
            return {"events":{"data":[self.hit(1200,50),self.hit(2500,150)],"nextPageTimestamp":7000}}
        return {"events":{"data":[self.hit(7200,100)],"nextPageTimestamp":None}}

    @staticmethod
    def hit(ms, amount):
        return dict(type="damage",fight=12,timestamp=ms,sourceID=1,targetID=2,abilityGameID=5,amount=amount)


class WclSingleTests(WclSingleFixture, TestCase):
    def test_wcl_combatant_build_and_source_icons(self):
        upstream = self.upstream
        WowSpellSnapshot.objects.create(spell_id=10060, icon='https://assets-ng.maxroll.gg/wow/icons/135939.webp')

        def with_metadata(binding, query, variables):
            payload = upstream(binding, query, variables)
            if query == index.META:
                payload["masterData"]["abilities"][0]["icon"] = "https://wow.zamimg.com/images/wow/icons/small/spell_arcane_blast.jpg"
                payload["masterData"]["actors"][0]["subType"] = "Mage"
                payload["masterData"]["abilities"].append(dict(gameID=10060, name="能量灌注", icon="spell_holy_powerinfusion.jpg"))
            if query == index.EVENTS and variables["start"] == 1000:
                payload["events"]["data"].append(dict(type="applybuff", timestamp=2600, fight=12,
                    sourceID=1, targetID=1, abilityGameID=10060))
                payload["events"]["data"].insert(0, dict(type="combatantinfo", timestamp=1000,
                    fight=12, sourceID=1, specID=63, talentTree=[dict(id=801, rank=2, nodeID=701, spellID=5)]))
            return payload

        with patch.object(index, "read", side_effect=with_metadata):
            page = self.client.get(self.url, follow=True)
            player = page.context["players"][0]
            self.assertEqual(player["icon_label"], "法师 · 火焰")
            actor = self.client.get(player["actor_url"])
            self.assertContains(actor, "spell_arcane_blast.jpg")
            aura = next(a for a in actor.context['auras'] if a['spell'] == '10060')
            self.assertTrue(aura['icon'].endswith('/small/spell_holy_powerinfusion.jpg'))
            self.assertContains(actor, aura['icon'])
            self.assertEqual(actor.context["builds"][0]["items"][0]["rank"], 2)
            skill = self.client.get(page.request["PATH_INFO"], dict(fight=12, group="ability"))
            self.assertContains(skill, "spell_arcane_blast.jpg")

    def test_native_wave_metrics_and_evidence(self):
        page = self.client.get(self.url,follow=True)
        self.assertTemplateUsed(page,"dashboard/combat_explorer.html")
        ctx = page.context
        self.assertEqual((ctx["total"],ctx["rate"],ctx["active_wave"]["id"]),(200,100,1))
        self.assertEqual(len(ctx["waves"]),2)
        native = reverse("combat_analysis",args=[ctx["report"].pk])
        whole = self.client.get(native,{"fight":12,"wave":"all"})
        self.assertEqual((whole.context["total"],whole.context["rate"]),(300,30))
        boss = self.client.get(native,{"fight":12,"wave":ctx["waves"][1]["id"],"panel":"events"})
        self.assertEqual(boss.context["total"],100)
        event = self.client.get(boss.context["events"][0]["url"],HTTP_X_COMBAT_VIEW="evidence")
        self.assertIn('"timestamp":7200',event.json()["raw"])
        self.assertEqual(sum(q == index.EVENTS for q,_ in self.requests),2)
        self.assertFalse(CombatLogReport.objects.exists())
        report = ctx["report"]
        with analysis.database(report) as db:
            for fight in db.execute("SELECT * FROM fight"):
                args = db, fight, fight["end_ms"]
                buckets = activity.checkpoints(*args, report.summary["replay_damage_revision"])
                self.assertEqual(buckets, activity.checkpoints(*args, None))
                self.assertTrue(buckets)
                self.assertEqual(sum(row[2] for row in buckets), 300 if not fight["parent"] else 100)
        self.client.force_login(get_user_model().objects.create_user(username="另一个账号"))
        self.assertEqual(self.client.get(native).status_code,404)

    def test_unbinding_blocks_cached_private_source(self):
        binding = WclUserBinding.objects.create(user=self.user,wcl_id=100)
        page = self.client.get(self.url,{"channel":"private"},follow=True)
        self.assertEqual(page.status_code,200)
        pk = page.context["report"].pk
        binding.delete()
        self.assertEqual(self.client.get(reverse("combat_analysis",args=[pk])).status_code,404)

    def test_browser_entry_reports_real_event_pages_without_repeating_index(self):
        headers = {"HTTP_SEC_FETCH_DEST": "document", "HTTP_ACCEPT": "text/html"}
        shell = self.client.get(self.url, **headers)
        self.assertTemplateUsed(shell, "dashboard/combat_loading.html")
        self.assertFalse(self.requests)
        result = self.client.get(shell.context["continue_url"], **headers)
        self.assertEqual(result.status_code, 302)
        self.assertNotIn("_clwait", result.url)
        status_url = shell.context["progress_url"]
        self.assertIn("2 页", self.client.get(status_url).json()["message"])
        self.assertEqual(sum(q == index.EVENTS for q, _ in self.requests), 2)
        self.client.force_login(get_user_model().objects.create_user(username="独立进度"))
        self.assertIsNone(self.client.get(status_url).json()["message"])

    def test_broken_pagination_does_not_publish_partial_index(self):
        def stalled(binding,query,variables):
            if query == index.EVENTS:
                return {"events":{"data":[self.hit(1200,50)],"nextPageTimestamp":variables["start"]}}
            return self.upstream(binding,query,variables)
        with patch.object(index,"read",side_effect=stalled):
            self.assertEqual(self.client.get(self.url).status_code,503)
        self.assertEqual(list(index.folder().glob("*.sqlite3")),[])
        self.assertEqual(self.client.get(self.url,follow=True).status_code,200)


class WclSingleWaitingTests(WclSingleFixture, StaticLiveServerTestCase):
    document = {"HTTP_SEC_FETCH_DEST": "document", "HTTP_ACCEPT": "text/html"}
    continuation = {**document, "HTTP_X_COMBAT_NAVIGATION": "continue"}

    def setUp(self):
        super().setUp()
        self.key = index.index_key(self.user, None, self.code, 12)
        self.scope = f"wcl-index:{self.key}"
        self.enterContext(patch.object(index, "LOCK_POLL_SECONDS", .01))

    def _get_continuation(self, url):
        client = Client()
        client.cookies.update(self.client.cookies)
        try:
            return client.get(url, **self.continuation)
        finally:
            connections.close_all()

    def _overlapping_requests(self, *, fail_first=False):
        first = self.client.get(self.url, **self.document).context
        second = self.client.get(self.url, **self.document).context
        paginating, joined, release = Event(), Event(), Event()
        pending_message = "已收到 1 页、2 条事件，正在建立索引。"
        original_message = combat_loading.message

        def upstream(binding, query, variables):
            if query == index.EVENTS and variables["start"] == 7000 and not paginating.is_set():
                paginating.set()
                if not release.wait(10):
                    raise AssertionError("并发测试未释放索引构建")
                if fail_first:
                    raise wcl.WclError("模拟上游构建失败")
            return self.upstream(binding, query, variables)

        def observe(value):
            original_message(value)
            if value == pending_message and paginating.is_set():
                joined.set()

        with (patch.object(index, "read", side_effect=upstream),
              patch.object(combat_loading, "message", side_effect=observe),
              ThreadPoolExecutor(max_workers=2) as pool):
            owner = pool.submit(self._get_continuation, first["continue_url"])
            try:
                self.assertTrue(paginating.wait(10))
                waiter = pool.submit(self._get_continuation, second["continue_url"])
                self.assertTrue(joined.wait(10))
                self.assertFalse(waiter.done())
                self.assertEqual(self.client.get(second["progress_url"]).json()["message"], pending_message)
                self.assertEqual(combat_loading.get_shared(self.scope), pending_message)
            finally:
                release.set()
            return owner.result(timeout=10), waiter.result(timeout=10)

    def test_overlapping_continuations_share_progress_and_reuse_index(self):
        owner, waiter = self._overlapping_requests()
        self.assertEqual((owner.status_code, waiter.status_code), (302, 302))
        self.assertEqual(owner.url, waiter.url)
        self.assertEqual([v["start"] for q, v in self.requests if q == index.EVENTS], [1000, 7000])
        self.assertIsNone(combat_loading.get_shared(self.scope))

    def test_waiter_takes_over_after_owner_failure(self):
        owner, waiter = self._overlapping_requests(fail_first=True)
        self.assertEqual((owner.status_code, waiter.status_code), (503, 302))
        self.assertEqual(sum(q == index.META for q, _ in self.requests), 2)
        self.assertEqual([v["start"] for q, v in self.requests if q == index.EVENTS], [1000, 1000, 7000])
        self.assertIsNone(combat_loading.get_shared(self.scope))

    def test_expired_wait_slice_only_returns_pending_to_continuation(self):
        shell = self.client.get(self.url, **self.document).context
        index.folder().mkdir(parents=True)
        message = "已收到 8 页、75,000 条事件，正在建立索引。"
        self.addCleanup(combat_loading.clear_shared, self.scope)
        with (patch.object(index, "LOCK_WAIT_SECONDS", .05),
              (index.folder() / f"{self.key}.lock").open("ab") as guard):
            self.assertTrue(index.locks.lock(guard, index.locks.LOCK_EX | index.locks.LOCK_NB))
            combat_loading.set_shared(self.scope, message)
            response = self.client.get(shell["continue_url"], **self.continuation)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response["X-Combat-Pending"], "1")
            self.assertEqual(response.json(), {"pending": True, "message": message})
            self.assertEqual(self.client.get(shell["progress_url"]).json()["message"], message)
            ordinary = self.client.get(self.url)
            self.assertEqual(ordinary.status_code, 503)
            self.assertNotIn("X-Combat-Pending", ordinary)
        self.assertEqual(self.requests, [])

    def test_browser_waits_after_pending_and_reconnects_before_opening_analysis(self):
        from playwright.sync_api import expect, sync_playwright

        index.folder().mkdir(parents=True)
        guard_path = index.folder() / f"{self.key}.lock"
        url = self.live_server_url + self.url
        message = "已收到 4 页、30,000 条事件，正在建立索引。"
        requests = []
        with (patch.object(index, "LOCK_WAIT_SECONDS", .05),
              guard_path.open("ab") as guard, combat_loading.share(self.scope),
              sync_playwright() as playwright, playwright.chromium.launch(channel="msedge") as browser):
            self.assertTrue(index.locks.lock(guard, index.locks.LOCK_EX | index.locks.LOCK_NB))
            combat_loading.set_shared(self.scope, message)
            page = browser.new_page()
            page.context.add_cookies([{"url": self.live_server_url, "name": "sessionid",
                                       "value": self.client.cookies["sessionid"].value}])

            def interrupt_once(route):
                if route.request.headers.get("x-combat-navigation") == "continue":
                    requests.append(route.request.url)
                    if len(requests) == 2:
                        route.abort("connectionreset")
                        return
                route.continue_()

            page.route(f"{url}*", interrupt_once)
            with page.expect_response(lambda response: response.headers.get("x-combat-pending") == "1") as pending:
                page.goto(url)
            self.assertEqual(pending.value.status, 202)
            expect(page.locator("[data-stage]")).to_have_text(message)
            expect(page.locator(".wait-panel")).to_have_attribute("data-state", "loading")
            self.assertTrue(index.locks.unlock(guard))
            expect(page.locator("[data-stage]")).to_contain_text("正在重新衔接")
            expect(page.locator(".wait-panel")).to_have_attribute("data-state", "loading")
            page.wait_for_url(self.live_server_url + reverse("combat_analysis", args=[self.key]) + "?fight=12")
            expect(page.locator(".wait-panel")).to_have_count(0)
            self.assertEqual(len(requests), 3)
            self.assertEqual([v["start"] for q, v in self.requests if q == index.EVENTS], [1000, 7000])
