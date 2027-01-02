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
    @staticmethod
    def ulatek(binding, query, variables):
        if query == index.META:
            return dict(code=variables["code"], title="真实坐标测试", zone={"id":1,"name":"团本"},
                        startTime=1730000000000, fights=[dict(id=78,encounterID=3492,name="乌拉特克",
                        difficulty=4,kill=True,fightPercentage=0,startTime=1000,endTime=10000,keystoneLevel=None,dungeonPulls=[])],
                        masterData=dict(actors=[dict(id=1,type="Player",gameID=123,name="玩家"),
                                                dict(id=2,type="NPC",gameID=257758,name="乌拉特克")],
                                        abilities=[dict(gameID=1298570,name="腐蚀浪潮"),dict(gameID=1295360,name="背蛋")]))
        if query == index.EVENTS:
            def event(t, kind, spell, **more):
                return dict(type=kind, timestamp=t, fight=78, sourceID=2, targetID=1, abilityGameID=spell, **more)

            point = dict(hitPoints=75,maxHitPoints=80,mapID=2610,x=123,y=159981,facing=-472)
            return {"events":{"nextPageTimestamp":None, "data":[
                dict(type="damage",fight=78,timestamp=1080,sourceID=1,targetID=2,abilityGameID=5,amount=100),
                event(1120,"applydebuff",1295360,resourceActor=2,**point),
                event(1200,"begincast",1298570),
                event(1700,"cast",1298570,resourceActor=1,**point),
                event(2300,"removedebuff",1295360),
                event(2600,"cast",1298570,resourceActor=2,**point),
                event(3200,"damage",1292403,amount=9),
                event(4000,"applydebuff",1300312),
                event(5200,"death",0),
            ]}}
        return {"code":variables["code"], "visibility":"public"}

    def test_ulatek_scene_reads_this_fight(self):
        with patch.object(index, "read", side_effect=self.ulatek):
            path = reverse("combat_wcl_single",args=[self.code,78])
            page = self.client.get(path, {"view":"3d"}, follow=True)
            self.assertContains(page, 'id="with-scene"')
            url = reverse("combat_replay",args=[page.context["report"].pk,78])
            self.assertEqual(page.redirect_chain[0][0], url+"?view=3d")
            data = page.context["replay"]
            actor = next(a["id"] for a in data["actors"] if a["family"]=="Player")
            args = {"track":"scene3d","revision":data["revision"]}
            result = self.client.get(url, args).json()
            self.assertEqual(result["eggs"], [[120,1300,actor,"1295360"],[3000,4200,actor,"1300312"]])
            # 第二次拾取前后 1 秒只有首领位置，不能借用其坐标放地蛋。
            self.assertEqual(result["ground"], [dict(kind="small", actor=actor, start=0, end=120,
                                                     x=1599.81, y=-1.23, shield=None)])
            self.assertEqual(result["waves"][0][:3],[200,700,"1298570"])
            self.assertEqual(result["waves"][0][3][:2],[1599.81,-1.23])
            self.assertIsNone(result["waves"][1][3])  # 目标坐标不能冒充施法点。
            self.assertEqual(result["hits"],[[2200,actor,None]])
            self.assertEqual(self.client.get(url,dict(args,revision="旧")).status_code,409)
            self.assertEqual(self.client.get(url,dict(args,chunk=0)).status_code,400)
            self.assertNotIn("eggs",self.client.get(url,{"chunk":0}).json())

    def test_ulatek_ground_and_channel_boundaries(self):
        import sqlite3
        from botend.services.combat_replay_ulatek import timeline

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE actor(id INTEGER, family TEXT, guid TEXT);
            INSERT INTO actor VALUES (1,'Player','Player-1'),(2,'Creature','Creature-0-0-0-0-263535-1'),
                (3,'Creature','Creature-0-0-0-0-264045-1'),(4,'Creature','Creature-0-0-0-0-264045-2');
            CREATE TABLE sample(line INTEGER, actor INTEGER, ms INTEGER, map INTEGER, x REAL,y REAL,facing REAL);
            INSERT INTO sample VALUES (1,2,960,2610,0,0,0),(4,2,1250,2610,1600,72,0),
                (5,3,1400,2610,1600,81,0),(6,4,1400,2610,1600,-85,0),
                (11,1,7600,2610,1640,56,0),(12,1,7699,888,30,40,0),
                (15,8,9900,2610,1589,42,3.1);
            CREATE TABLE fact(line INTEGER, ms INTEGER, kind TEXT, src INTEGER, dst INTEGER, spell TEXT);
            INSERT INTO fact VALUES (2,1100,'SPELL_CAST_START',7,0,'1306862'),
                (4,1250,'SPELL_CAST_SUCCESS',2,0,'1290990'),
                (7,1600,'SPELL_AURA_REMOVED',2,2,'1290990'),
                (9,6800,'UNIT_DIED',0,3,NULL),(10,7500,'UNIT_DIED',0,4,NULL),
                (13,7700,'SPELL_AURA_APPLIED',8,1,'1300312'),
                (14,8800,'SPELL_CAST_START',8,0,'1319282'),
                (15,9900,'SPELL_CAST_SUCCESS',8,0,'1319282'),
                (16,21900,'SPELL_AURA_REMOVED',8,8,'1319282'),
                (17,22500,'SPELL_AURA_APPLIED',8,1,'1295360');
        """)
        fight = dict(kind="首领",game_id="3492",start_line=2,end_line=16,start_ms=1000)
        track = timeline(db, fight, 22000, facing=True)
        self.assertEqual(track["ground"], [
            dict(kind="big",actor=1,start=100,end=6700,x=1640,y=56,shield=5800),
            dict(kind="clutch",actor=2,start=250,end=600,x=1600,y=72),
        ])
        self.assertEqual(track["waves"], [[7800,8900,'1319282',(1589,42,3.1),20900]])

    def test_scene_uses_encounter_and_floor_not_report_fight_number(self):
        def sentinel(binding, query, variables):
            result = self.ulatek(binding, query, variables)
            if query == index.META:
                result["fights"][0].update(encounterID=3445, name="陵寝哨兵")
                npcs = result["masterData"]["actors"]
                npcs[1].update(gameID=258558, name="血")
                npcs.append(dict(id=3, type="NPC", gameID=258557, name="息"))
            if query == index.EVENTS:
                rows = result["events"]["data"]
                for row in rows:
                    if "mapID" in row:
                        row.update(mapID=2608, x=36500, y=71000)
                rows.append(dict(rows[5], timestamp=6500, sourceID=3, resourceActor=3))
            return result

        with patch.object(index, "read", side_effect=sentinel):
            path = reverse("combat_wcl_single", args=[self.code, 78])
            page = self.client.get(path, {"view":"3d"}, follow=True)
            self.assertContains(page, 'id="with-scene"')
            self.assertContains(page, 'id="scene-cast"')
            self.assertNotContains(page, 'id="scene-egg"')
            data = page.context["replay"]
            self.assertEqual(sum(bool(a.get("is_boss")) for a in data["actors"]), 2)
            track = self.client.get(page.request["PATH_INFO"], {"track":"scene3d","revision":data["revision"]}).json()
            self.assertEqual((track["scene"]["key"], track["scene"]["floor"]), (50, 2608))
            self.assertEqual(track["casts"][0][:2], [200, 700])
            self.assertNotIn("waves", track)
            self.assertNotIn("eggs", track)

    def test_scene_generic_boss_and_missing_coordinates(self):
        from botend.services.combat_replay_scene import arena

        for encounter, floor, key in [(3470,2606,41),(3445,2608,50),(3455,2608,59),(3497,2609,64),
                                      (3420,2609,69),(3421,2607,71),(3429,2610,77),(3492,2610,78),
                                      (3540,2705,2902),(3541,2706,2903),(3542,2707,2904),(3543,2708,2905),
                                      (3544,2709,2906),(3545,2710,2907),(3546,2711,2908),(3549,2698,2910)]:
            for ident in (encounter, 50000+encounter):
                fight = dict(kind="首领", game_id=str(ident))
                self.assertEqual(arena(fight, {floor})["key"], key)
                self.assertEqual(arena(fight, {999})["key"], 0)
                self.assertIsNone(arena(fight, set()))
        self.assertIsNone(arena(dict(kind="钥匙"), {2608}))

        def other(binding, query, variables):
            result = self.ulatek(binding, query, variables)
            if query == index.META:
                result["fights"][0].update(encounterID=9999, name="其他首领")
            return result

        with patch.object(index, "read", side_effect=other):
            page = self.client.get(reverse("combat_wcl_single", args=[self.code,78]), {"view":"3d"}, follow=True)
            self.assertContains(page, 'id="with-scene"')
            track = self.client.get(page.request["PATH_INFO"], {"track":"scene3d","revision":page.context["replay"]["revision"]}).json()
            self.assertEqual(track["scene"]["key"], 0)
            self.assertIsNone(track["scene"]["floor"])
            self.assertNotIn("ground", track)

    def test_ulatek_sample_requires_public_visibility(self):
        from types import SimpleNamespace
        from django.http import Http404

        path = index.replay_sample_path()
        path.parent.mkdir(parents=True,exist_ok=True)
        url = reverse("combat_wcl_single", args=index.REPLAY_SAMPLE)
        with patch.object(index, "read", side_effect=self.ulatek):
            index.write_index(SimpleNamespace(pk=0),None,*index.REPLAY_SAMPLE,path)
            key = index.replay_sample_key(self.user)
            page = self.client.get(url, {"view":"3d"},follow=True)
            self.assertEqual(page.context["report"].pk,key)
            self.assertContains(page, 'id="with-scene"')
            self.assertIsNone(index.resolve(SimpleNamespace(pk=456),key))
            self.assertFalse((index.folder()/f"{key}.sqlite3").exists())
        other = SimpleNamespace(pk=567)
        with patch.object(index, "read", return_value={"code":index.REPLAY_SAMPLE[0],"visibility":"private"}):
            with self.assertRaises(Http404):
                index.resolve(other,index.replay_sample_key(other))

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
        replay = reverse("combat_replay",args=[ctx["report"].pk,12])
        self.assertNotContains(self.client.get(replay), 'id="with-scene"')
        self.assertEqual(self.client.get(replay,{"track":"scene3d"}).status_code,404)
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

    def test_cold_replay_shares_pages_and_redirects_to_same_3d_fight(self):
        from playwright.sync_api import expect, sync_playwright

        blocked, release = Event(), Event()
        url = self.url + "?view=3d"
        second = self.client.get(url, **self.document).context["continue_url"]

        def upstream(binding, query, variables):
            if query == index.EVENTS and variables["start"] == 7000:
                blocked.set()
                if not release.wait(15):
                    raise AssertionError("第二页未释放")
            return self.upstream(binding, query, variables)

        with (patch.object(index, "read", side_effect=upstream),
              sync_playwright() as playwright, playwright.chromium.launch(channel="msedge") as browser):
            page = browser.new_page()
            page.context.add_cookies([{"url": self.live_server_url, "name": "sessionid",
                                       "value": self.client.cookies["sessionid"].value}])
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(self.live_server_url + "/") else r.abort())
            try:
                with page.expect_response(lambda r: r.headers.get("x-combat-pending") == "1"):
                    page.goto(self.live_server_url + url)
                self.assertTrue(blocked.wait(5))
                expect(page.locator("[data-stage]")).to_contain_text("已收到 1 页、2 条事件")
                pending = page.request.get(self.live_server_url + second, headers={
                    "X-Combat-Navigation": "continue", "Accept": "text/html"})
                self.assertEqual(pending.status, 202)
                self.assertIn("1 页", pending.json()["message"])
            finally:
                release.set()
            dest = reverse("combat_replay", args=[self.key, 12]) + "?view=3d"
            page.wait_for_url(self.live_server_url + dest, timeout=12000)
            expect(page.locator(".wait-panel")).to_have_count(0)
        self.assertEqual(self.client.get(second, **self.continuation).url, dest)
        self.assertEqual([v["start"] for q, v in self.requests if q == index.EVENTS], [1000, 7000])
        self.assertEqual(sum(q == index.META for q, _ in self.requests), 1)

    def test_cold_replay_failure_is_terminal_until_new_navigation(self):
        import time
        url = self.url + "?view=3d"
        continuation = self.client.get(url, **self.document).context["continue_url"]
        with patch.object(index, "read", side_effect=wcl.AccessDenied("无权读取战斗明细")) as read:
            self.assertEqual(self.client.get(continuation, **self.continuation).status_code, 202)
            for _ in range(50):
                response = self.client.get(continuation, **self.continuation)
                if response.status_code != 202:
                    break
                time.sleep(.02)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["message"], "无权读取战斗明细")
            self.assertEqual(self.client.get(continuation, **self.continuation).status_code, 403)
            self.assertEqual(read.call_count, 1)
        self.assertFalse(index.current(index.folder() / f"{self.key}.sqlite3"))
