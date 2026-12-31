"""团本回放独立入口、片源隔离与离线发布校验。"""

import gzip
import hashlib
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import Resolver404, resolve, reverse

from botend.portal import raid_replays
from botend.services.raid_replay_catalog import assets_3d, attach_light, playback
from tools import publish_raid_replays as publisher
from tools import publish_raid3d_assets as publisher_3d


CONFIG = {"base_url": "https://cdn.example.org/"}
VIDEO = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 1024
DIGEST = hashlib.sha256(VIDEO).hexdigest()


def groups():
    return [
        {"raid": raid, "difficulty": difficulty, "bosses": [
            {"k": 78, "films": {v: f"{v}.mp4" for v in variants}}
        ]}
        for raid, difficulty, variants in [
            ("first", "mythic", ("lesson", "quiet", "full")),
            ("first", "heroic", ("full",)),
            ("second", "heroic", ("lesson", "quiet", "full")),
        ]
    ]


@override_settings(OSS_CONFIG=CONFIG)
class RaidReplaysTests(SimpleTestCase):
    def test_single_boss_courses_match_log_arenas(self):
        from botend.services.combat_replay_scene import ARENAS
        seen = set()
        for group in raid_replays.catalog():
            for boss in group["bosses"]:
                if not boss.get("logScene"):
                    continue
                key = boss["k"]
                from PIL import Image
                folder = Path(__file__).resolve().parents[2] / 'static/portal/images/raid-replays'
                with Image.open(folder / group['raid'] / f'{key}.webp') as portrait:
                    self.assertEqual((portrait.format, portrait.size), ('WEBP', (176, 154)))
                    portrait.load()
                self.assertEqual(ARENAS[key][0], key)
                self.assertIn(boss["log"].split("/")[-1].replace("#fight=", "/fights/") + "/?view=3d",
                              boss["replayUrl"])
                self.assertEqual(set(boss["live"]), {"data", "lesson", "quiet", "full"})
                self.assertEqual(set(boss["films"]), {"lesson", "quiet", "full"})
                rows = boss["rows"]
                self.assertEqual((rows[0]["s"],rows[0]["a"]), (0,0))
                self.assertEqual([rows[-1]["b"], rows[-1]["e"]], boss["times"])
                self.assertEqual(boss["cycles"], [i for i,r in enumerate(rows) if i==0 or rows[i-1]["phase"]!=r["phase"]])
                for i, row in enumerate(rows):
                    self.assertEqual(len(row["acts"]), 4)
                    self.assertTrue(all(row["acts"]))
                    self.assertAlmostEqual(row["e"]-row["s"], row["b"]-row["a"])
                    if i:
                        self.assertEqual(row["a"], rows[i-1]["b"])
                        self.assertGreaterEqual(row["s"], rows[i-1]["e"])
                seen.add((key, group["difficulty"]))
        self.assertEqual(seen, {(key, level) for key in (3379,3513) for level in ("heroic","mythic")})

    def test_stage_lessons_keep_chronology_and_the_original_encounter(self):
        """每个原机制只能出现一次。教学时钟连续，战斗时钟只能向前省略已标出的部分。"""
        original = raid_replays.catalog(clips_only=True)
        courses = raid_replays.catalog()
        inspected = set()
        for clips, group in zip(original, courses, strict=True):
            if group["raid"] != "venomous-abyss":
                continue
            for old, boss in zip(clips["bosses"], group["bosses"], strict=True):
                key = group["difficulty"], boss["k"]
                inspected.add(key)
                with self.subTest(key=key):
                    rows = boss["rows"]
                    self.assertEqual((rows[0]["s"], rows[0]["a"]), (0, 0))
                    self.assertAlmostEqual(rows[-1]["e"], old["times"][1], places=4)
                    self.assertEqual(rows[-1]["b"], boss["times"][0])
                    self.assertEqual([r["original"] for r in rows if "original" in r],
                                     list(range(len(old["rows"]))))
                    self.assertEqual(boss["cycles"], [i for i, r in enumerate(rows)
                                                      if not i or r["phase"] != rows[i-1]["phase"]])
                    for i, row in enumerate(rows):
                        self.assertLess(row["s"], row["e"])
                        self.assertLess(0, row["split"])
                        self.assertLess(row["split"], row["b"] - row["a"])
                        if i:
                            self.assertEqual(row["a"], rows[i-1]["b"])
                            self.assertEqual(row["s"], rows[i-1]["e"] + row.get("skip", 0))
                            self.assertGreaterEqual(row["s"], rows[i-1]["e"])
                    for name in ("films", "live", "light"):
                        for variant in ("lesson", "quiet"):
                            self.assertNotEqual(boss[name][variant], old[name][variant])
                        self.assertEqual(boss[name]["full"], old[name]["full"])
                    self.assertEqual(boss["live"]["data"], old["live"]["data"])
                    self.assertNotIn("voices", old)
                    self.assertEqual(set(boss["voices"]), {"50", "75", "100", "125", "150", "200"})
                    for rate, url in boss["voices"].items():
                        self.assertTrue(url.startswith(boss["live"]["lesson"].rsplit("/", 1)[0] + f"/voice-{rate}-"))
                    if key == ("mythic", 78):
                        for transition in (76.874, 145.413, 173, 284, 294.431, 432.109, 583.616):
                            self.assertTrue(any(r["s"] <= transition < r["e"] for r in rows))
                        self.assertEqual(len(boss["cycles"]), 5)
        self.assertTrue({(diff, k) for diff in ("heroic", "mythic")
                         for k in (41, 50, 59, 64, 69, 71, 77, 78)} <= inspected)

    def test_voice_tracks_require_the_same_lesson_and_a_known_speed(self):
        manifest = json.loads(raid_replays.VOICES.read_bytes())
        track = manifest["venomous-abyss/mythic/78"]

        def voices():
            with patch.object(raid_replays, "VOICES") as data:
                data.read_bytes.return_value = json.dumps(manifest).encode()
                return next(b for g in raid_replays.catalog() if g["difficulty"] == "mythic"
                            for b in g["bosses"] if b["k"] == 78).get("voices", {})

        track["rates"] = {"100": DIGEST, "999": DIGEST, "200": "../invalid"}
        self.assertEqual(set(voices()), {"100"})
        track["source"] = "0" * 64
        self.assertFalse(voices())

    def test_arena_materials_have_visible_color(self):
        """透明通道不能让场地贴图转码后丢失整张颜色。"""
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("场地贴图检查需要 Pillow")
        arenas = list(publisher_3d.ASSETS_DIR.glob("arena_*.glb"))
        self.assertTrue(arenas)
        for path in arenas:
            data = path.read_bytes()
            end = 20 + int.from_bytes(data[12:16], "little")
            scene = json.loads(data[20:end])
            layers = scene.get("extras", {}).get("floorLayers")
            if layers:
                self.assertNotEqual(layers["tile"], layers["stone"])
                used = {m["pbrMetallicRoughness"]["baseColorTexture"]["index"]
                        for m in scene["materials"] if "baseColorTexture" in m["pbrMetallicRoughness"]}
                self.assertTrue({layers["tile"], layers["stone"]} <= used, path.name)
            for i, image in enumerate(scene["images"]):
                with self.subTest(arena=path.name, texture=i):
                    view = scene["bufferViews"][image["bufferView"]]
                    start = end + 8 + view.get("byteOffset", 0)
                    with Image.open(BytesIO(data[start:start + view["byteLength"]])) as texture:
                        self.assertIsNotNone(texture.convert("RGB").getbbox())

    def setUp(self):
        self.request = RequestFactory().get(reverse("raid_replays"))
        self.request.user = SimpleNamespace(is_authenticated=True, is_active=True, is_superuser=True)
        self.request._character_menu_context = {"authenticated": True, "shortcuts": []}

    def test_independent_route_and_login(self):
        url = self.request.path
        self.assertEqual(url, "/portal/raid-replays/")
        self.assertIs(resolve(url).func, raid_replays.index)
        self.request.user = AnonymousUser()
        with patch.object(raid_replays, "catalog") as catalog:
            self.assertEqual(raid_replays.index(self.request).status_code, 302)
            catalog.assert_not_called()
        for suffix in ("roles/", "first/mythic/78/full/"):
            with self.assertRaises(Resolver404):
                resolve(url + suffix)

    def test_authenticated_page(self):
        items = groups()
        for _, films, variant, prefix in publisher.clips(items):
            films[variant] = prefix + DIGEST + ".mp4"
        with patch.object(raid_replays, "CATALOG") as catalog:
            catalog.read_bytes.return_value = json.dumps(items).encode()
            response = raid_replays.index(self.request)
        self.assertIn("noindex", response["X-Robots-Tag"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, 'name="robots" content="noindex')
        self.assertNotContains(response, 'controlslist="nodownload"')
        self.assertContains(response, 'id="soundLevel" type="range"')
        self.assertContains(response, 'id="downloadFilm"', count=1)
        self.assertContains(response, 'id="filmOptions"', count=1)
        self.assertContains(response, 'name="edition" value="real3d" checked')
        self.assertContains(response, 'name="edition" value="pixel"')
        self.assertContains(response, '<option selected value="original">原画</option>')
        self.assertNotRegex(response.content, rb'<a\b[^>]*\sdownload[\s=>]')
        self.assertContains(response, f"https://cdn.example.org/raid-replays/first/heroic/78/full-{DIGEST}.mp4")
        self.assertNotContains(response, "first/heroic/78/lesson-")
        self.assertContains(response, "second/heroic/78/lesson-")

    def test_ptr_training_spans_are_independent_of_video_cuts(self):
        folder = Path(__file__).resolve().parents[2] / 'static/portal/raid3d/ptr'
        total = live = past = 0
        for group in raid_replays.catalog():
            if not group.get('ptr'):
                continue
            for boss in group['bosses']:
                key = f"{boss['k']}-{group['journalDifficulty']}"
                pack = json.loads(gzip.decompress((folder / f'{key}.bin').read_bytes()))
                self.assertEqual(len(pack['rows']), len(boss['rows']))
                for row, item in zip(boss['rows'], pack['rows']):
                    total += 1
                    a, b = item['帧']
                    self.assertAlmostEqual(a/30, row['a'], delta=.001)
                    self.assertAlmostEqual(b/30, row['b'], delta=.001)
                    if row['s'] is None:
                        self.assertFalse(item['实战'])
                        self.assertTrue(pack['推演']['sim'])
                        continue
                    live += 1
                    spans = item['实战']
                    past += spans[-1][1] > row['e'] * 1000 + 1
                    for stamp in (item['锚点'], item.get('出手')):
                        if stamp is not None:
                            self.assertTrue(any(lo <= stamp <= hi for lo, hi in spans))
                    if key == '2905-16' and item['章节'] == 3:
                        self.assertEqual(spans, [[34000, 45170]])
        self.assertEqual((total, live), (197, 134))
        self.assertGreaterEqual(past, 100)

    def test_ptr_evidence_and_media(self):
        from PIL import Image
        groups = [g for g in raid_replays.catalog() if g.get("ptr")]
        folder = Path(__file__).resolve().parents[2] / 'static/portal/images/raid-replays'
        keys = set()
        chapters = 0
        with patch.object(raid_replays, "video_download_url", return_value="https://cdn.example.org/file") as sign:
            for group in groups:
                for boss in group["bosses"]:
                    k = boss["k"]
                    diff = group["difficulty"]
                    keys.add((k, group["journalDifficulty"]))
                    self.assertNotIn("live", boss)
                    with Image.open(folder / group["raid"] / f"{k}.webp") as portrait:
                        self.assertEqual((portrait.format, portrait.size), ("WEBP", (176, 154)))
                        portrait.load()
                    rows = boss["rows"]
                    chapters += len(rows)
                    end = last = 0
                    for row in rows:
                        self.assertEqual(row["a"], end)
                        self.assertGreater(row["b"], end)
                        end = row["b"]
                        self.assertEqual(len(row["acts"]), 4)
                        if row["s"] is None:
                            self.assertEqual(row["role"], "手册推演")
                            continue
                        self.assertGreater(row["s"], last)
                        self.assertLess(row["s"], row["e"])
                        last = row["s"]
                    self.assertEqual(end, boss["times"][0])
                    if (k, diff) in {(2909, "heroic"), (2909, "mythic"), (2910, "mythic")}:
                        self.assertEqual(last, 0)
                        with self.assertRaises(Http404):
                            raid_replays.download(self.request, group["raid"], diff, k, "full")
                    else:
                        self.assertGreater(boss["times"][1], last)
                    for variant, url in boss["films"].items():
                        response = raid_replays.download(self.request, group["raid"], diff, k, variant)
                        self.assertEqual(response.status_code, 302)
                        self.assertTrue(url.endswith("/" + sign.call_args.args[0]))
        self.assertEqual(keys, {(k, d) for k in range(2902, 2911) for d in (15, 233 if k == 2910 else 16)})
        self.assertEqual((chapters, sign.call_count), (197, 51))

    def test_season_directory_and_history(self):
        from copy import deepcopy
        from urllib.parse import urlsplit
        from playwright.sync_api import sync_playwright

        items = raid_replays.catalog()
        self.assertEqual({g["season"] for g in items}, {"12.1第二赛季", "12.2第三赛季"})
        html = raid_replays.index(self.request).content
        root = Path(__file__).resolve().parents[2] / "static"

        def respond(route):
            path = urlsplit(route.request.url).path
            if path == self.request.path:
                return route.fulfill(body=html, content_type="text/html; charset=utf-8")
            if path.startswith("/static/") and (root / path[8:]).is_file():
                return route.fulfill(path=root / path[8:])
            return route.fulfill(status=204)

        with sync_playwright() as app, app.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1440, "height": 800})
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("**/*", respond)
            url = "https://local.test" + self.request.path
            page.goto(url)
            page.wait_for_selector(".entry")
            for width in (390, 1440):
                page.set_viewport_size({"width": width, "height": 800})
                self.assertEqual(page.input_value("#season"), "12.2第三赛季")
                self.assertEqual(page.locator(".raid-section").count(), 2)
                self.assertEqual(page.locator(".entry").count(), 9)
                self.assertEqual(page.locator(".level").count(), 18)
                self.assertEqual(page.evaluate("document.body.scrollWidth"), width)
                page.locator(".entry").last.locator(".mythic").click()
                self.assertIn("手册推演", page.inner_text("#evidence"))
                self.assertTrue(page.is_visible("#practiceMode"))
                self.assertTrue(page.is_visible("#renderMode"))
                self.assertEqual(page.locator("#liveView").get_attribute("aria-pressed"), "true")
                for selector in ("#full", "#sync"):
                    self.assertFalse(page.is_visible(selector))
                self.assertEqual(page.locator("#difficulty option:checked").inner_text(), "弹性史诗")
                self.assertEqual(page.locator("#back").bounding_box()["x"], page.locator("#evidence").bounding_box()["x"])
                page.select_option("#difficulty", "heroic")
                self.assertTrue(page.is_visible("#full"))
                self.assertEqual(page.locator(".chapter").count(), 11)
                # 记录播放器收到的定位时间，媒体桩不提供可解码帧。
                page.eval_on_selector("video", """v => {
                    const prop = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime');
                    Object.defineProperty(v, 'currentTime', {
                        get: () => prop.get.call(v),
                        set: t => { v.dataset.seek = t; prop.set.call(v, t); },
                        configurable: true
                    });
                }""")
                # 覆盖三种厘秒舍入余数，每章都从原始帧计算，回跳不累加。
                for index, frame in ((1, 244), (2, 492), (7, 1814)):
                    page.click(f'.chapter[data-i="{index}"]')
                    self.assertAlmostEqual(float(page.get_attribute("video", "data-seek")), (frame + 1.5) / 30)
                page.click("#full")
                self.assertAlmostEqual(float(page.get_attribute("video", "data-seek")), 182.641)
                page.click("#teach")
                self.assertAlmostEqual(float(page.get_attribute("video", "data-seek")), 1815.5 / 30)
                page.eval_on_selector("video", "v => delete v.currentTime")
                self.assertEqual(page.locator(".chapter").count(), 11)
                page.select_option("#bossName", "7")
                self.assertFalse(page.is_visible("#full"))
                self.assertTrue(page.get_attribute("#downloadFilm", "data-url").endswith("/2909/lesson/"))
                page.select_option("#bossName", "5")
                page.select_option("#difficulty", "mythic")
                self.assertIn("灾厄预兆", page.inner_text("#evidence"))
                page.click('.chapter[data-i="1"]')
                self.assertFalse(page.is_visible("#sync"))
                page.click("#full")
                self.assertEqual(page.locator(".chapter").count(), 1)
                self.assertEqual(page.evaluate("document.body.scrollWidth"), width)
                page.click("#back")
                page.wait_for_selector(".entry")
            page.select_option("#season", "12.1第二赛季")
            self.assertEqual(page.locator(".raid-section").count(), 3)
            self.assertEqual(page.locator(".entry").count(), 10)
            self.assertEqual(page.locator(".level").count(), 20)
            styles = page.evaluate("Array.from(document.styleSheets, sheet => sheet.href && new URL(sheet.href).pathname)")
            for name in ('portal', 'raid_replays'):
                self.assertIn(f'/static/portal/css/{name}.css', styles)
            self.assertEqual(page.evaluate("getComputedStyle(document.body).overflowY"), "scroll")
            last = page.locator(".entry").last.locator(".heroic")

            def scroll_down():
                page.evaluate("document.body.scrollTop = document.body.scrollHeight")
                offset = page.evaluate("document.body.scrollTop")
                self.assertGreater(offset, 0)
                return offset

            def check_detail():
                page.wait_for_selector("#back")
                self.assertEqual(page.evaluate("document.body.scrollTop"), 0)
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)

            def check_list():
                page.wait_for_selector(".entry")
                self.assertEqual(page.locator('#scope [aria-pressed="true"]').inner_text(), "坦克")
                self.assertEqual(page.evaluate("history.state.scroll"), scroll)
                self.assertAlmostEqual(page.evaluate("document.body.scrollTop"), scroll, delta=1)
                self.assertTrue(last.evaluate("button => button === document.activeElement"))
                self.assertTrue(last.evaluate('''button => {
                    const rect = button.closest('.entry').getBoundingClientRect();
                    return rect.top >= document.querySelector('.portal-header').getBoundingClientRect().bottom
                        && rect.bottom <= innerHeight;
                }'''))

            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 800})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                page.click('#scope [data-role="1"]')
                scroll = scroll_down()
                self.assertEqual(page.evaluate("scrollY"), 0)
                last.click()
                check_detail()
                self.assertIn("difficulty=heroic", page.url)
                page.go_back()
                check_list()
                page.go_forward()
                check_detail()
                page.click("#full")
                self.assertIn("chapter=full-", page.url)
                self.assertEqual(page.locator("#bossName optgroup").count(), 3)
                # 原生 select_option 会自动滚动到控件，直接派发 change 验证页面自身归顶。
                scroll_down()
                page.eval_on_selector("#difficulty", "s => { s.value='mythic'; s.dispatchEvent(new Event('change')); }")
                check_detail()
                scroll_down()
                page.eval_on_selector("#bossName", '''s => {
                    s.value = Array.from(s.options).find(o => o.label === '尼姆瑞莎·唤波者').value;
                    s.dispatchEvent(new Event('change'));
                }''')
                check_detail()
                self.assertIn("boss=3379", page.url)
                self.assertIn("chapter=all", page.url)
                self.assertIn("difficulty=mythic", page.url)
                page.go_back()
                page.wait_for_url("**/*boss=3513*")
                check_detail()
                page.go_forward()
                page.wait_for_url("**/*boss=3379*")
                check_detail()
                page.reload()
                check_detail()
                page.click("#back")
                check_list()

            # 第二赛季之外的单难度样本，使用相同副本与首领编号验证隔离。
            items = [g for g in items if not g.get("ptr")]
            extra = deepcopy(items[0])
            extra["season"] = "另一赛季"
            extra["bosses"] = extra["bosses"][:1]
            extra["bosses"][0].pop("live", None)
            items[0]["bosses"][0]["rows"][1]["short"] = "史诗独有机制"
            with patch.object(raid_replays, "catalog", return_value=items + [extra]):
                html = raid_replays.index(self.request).content
            page.goto(url + "?fixture=1")
            page.fill("#search", "史诗独有机制")
            self.assertEqual(page.locator(".level").count(), 1)
            page.click(".focus button")
            self.assertIn("difficulty=mythic", page.url)
            self.assertIn("chapter=1", page.url)
            page.click("#back")
            page.wait_for_selector(".entry")
            self.assertEqual(page.input_value("#search"), "史诗独有机制")
            page.select_option("#season", "另一赛季")
            self.assertEqual(page.locator(".entry").count(), 1)
            page.click(".mythic")
            self.assertEqual(page.locator("#difficulty option").count(), 1)
            page.click("#full")
            self.assertIn("chapter=full-", page.url)
            page.reload()
            page.wait_for_selector("#back")
            self.assertEqual(page.input_value("#season"), "另一赛季")
            self.assertEqual(page.locator("#full").get_attribute("aria-pressed"), "true")
            self.assertFalse(errors)

    def test_log_scene_recovers_blocked_track_and_audio_before_switching(self):
        import gzip
        import wave
        from urllib.parse import urlsplit
        from playwright.sync_api import sync_playwright

        # 真页面、模块和模型，浏览器请求仅由本地夹具响应。两个直连请求一直不发响应头。
        html = raid_replays.index(self.request).content
        root = Path(__file__).resolve().parents[2] / "static"
        scenes = {b["k"]: b for g in raid_replays.catalog() if g["difficulty"] == "mythic"
                  for b in g["bosses"] if b.get("logScene")}

        def track(key, npc):
            actors = [dict(id=1, family="Player", name="队员", role="tank", spec_id=73),
                      dict(id=2, family="Creature", name="首领", guid=f"a-b-c-d-e-{npc}", side="enemy", is_boss=True)]
            data = dict(encounter=key, difficulty=5, duration=round(scenes[key]["times"][1] * 1000),
                        actors=actors, deaths=[], points={1: [[0, 8, 6, 1000, 0]], 2: [[0, 0, 0, 1000, 0]]},
                        track=dict(name=str(key), actions=[], casts=[], specials=[], ground=[],
                                   scene=dict(key=key, primary=[npc], x=0, y=0, floor=1)))
            return gzip.compress(json.dumps(data).encode())

        audio = BytesIO()
        with wave.open(audio, "wb") as stream:
            stream.setparams((1, 1, 8000, 0, "NONE", "none"))
            stream.writeframes(bytes([128]) * 80000)
        pending, relays = [], []
        live = scenes[3379]["live"]
        def respond(route):
            url = route.request.url
            path = urlsplit(url).path
            if path == self.request.path:
                return route.fulfill(body=html, content_type="text/html; charset=utf-8")
            if url in (live["data"], live["lesson"]):
                pending.append(route)
                return
            if path.startswith("/portal/raid-replays/track/"):
                relays.append(path)
                return route.fulfill(body=track(3379, 252959))
            if url == scenes[3513]["live"]["data"]:
                return route.fulfill(body=track(3513, 267861), headers={"Access-Control-Allow-Origin": "*"})
            if path.startswith("/portal/raid-replays/media/") or path.endswith(".m4a"):
                relays.append(path)
                return route.fulfill(body=audio.getvalue(), content_type="audio/wav")
            if path.startswith("/static/") and (root / path[8:]).is_file():
                return route.fulfill(path=root / path[8:])
            return route.fulfill(status=204)

        with sync_playwright() as app, app.chromium.launch(args=["--enable-unsafe-swiftshader"]) as browser:
            page = browser.new_page()
            page.route("**/*", respond)
            held_models = []
            page.route("**/*hero_*.glb*", lambda route: held_models.append(route))
            page.goto("https://local.test" + self.request.path + "#raid=the-tidebound-grotto&difficulty=mythic&boss=3379")
            page.locator('#pixelView').click()
            page.wait_for_function("document.querySelector('.log-hint')?.textContent.includes('3379')", timeout=20000)
            self.assertEqual(len(pending), 2)
            # 比较同一暂停帧的实际画布，切换不得重载音轨或新建场景。
            self.assertTrue(held_models)
            page.evaluate("window.firstAudio = raidAudio.currentSrc")
            for button, alpha in (('pixelView', 255), ('liveView', 0)):
                page.locator('#' + button).click()
                if button == 'liveView':
                    for route in held_models:
                        respond(route)
                    page.unroute('**/*hero_*.glb*')
                page.wait_for_function('''a => document.querySelector('#raidScene canvas:last-of-type')
                    .getContext('2d').getImageData(0,0,1,1).data[3] === a''', arg=alpha)
                self.assertEqual(page.locator('#' + button).get_attribute('aria-pressed'), 'true')
                self.assertTrue(page.evaluate("raidAudio.currentSrc === firstAudio && raidAudio.paused"))
            self.assertEqual(page.locator("#raidScene canvas").count(), 2)
            page.locator("#toggle").click()
            page.wait_for_function("document.querySelector('#raidAudio').currentTime > .5", timeout=6000)
            for kind, field in (("track", "data"), ("media", "lesson")):
                digest = live[field].split("-")[-1].split(".")[0]
                self.assertIn(f"/portal/raid-replays/{kind}/{digest}/", relays)
            page.evaluate("location.hash='raid=the-unbinding-of-kithix&difficulty=mythic&boss=3513'")
            page.wait_for_function("document.querySelector('.log-hint')?.textContent.includes('3513')", timeout=15000)
            for route in pending:
                route.fulfill(body=b"late")
            page.locator("#toggle").click()
            page.wait_for_function("document.querySelector('#raidAudio').currentTime > .5", timeout=6000)
            self.assertIn("3513", page.locator(".log-hint").inner_text())
            self.assertEqual(page.locator("#raidScene canvas").count(), 2)

    def test_download_requires_login_and_only_signs_original_films(self):
        items = groups()
        for _, films, variant, prefix in publisher.clips(items):
            films[variant] = prefix + DIGEST + ".mp4"
        group = items[0]
        group.update(name="烈毒之渊", level="史诗")
        group["bosses"][0]["label"] = "乌拉特克"
        path = reverse("raid_replay_download", args=["first", "mythic", 78, "lesson"])
        self.assertIs(resolve(path).func, raid_replays.download)
        anonymous = RequestFactory().get(path)
        anonymous.user = AnonymousUser()
        with patch.object(raid_replays, "CATALOG") as catalog, patch.object(
            raid_replays, "video_download_url", return_value="https://cdn.example.org/file"
        ) as sign:
            catalog.read_bytes.return_value = json.dumps(items).encode()
            download = raid_replays.download
            self.assertEqual(download(anonymous, "first", "mythic", 78, "lesson").status_code, 302)
            catalog.read_bytes.assert_not_called()
            for difficulty, key, variant in (("mythic", 79, "full"), ("heroic", 78, "quiet"),
                                              ("mythic", 78, "audio"), ("mythic", 78, "data")):
                with self.assertRaises(Http404):
                    download(self.request, "first", difficulty, key, variant)
            sign.assert_not_called()
            for variant, label in (("lesson", "机制教学"), ("quiet", "机制教学（无旁白）"), ("full", "完整录像")):
                response = download(self.request, "first", "mythic", 78, variant)
                self.assertEqual(response.status_code, 302)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertEqual(response.url, sign.return_value)
                sign.assert_called_with(f"raid-replays/first/mythic/78/{variant}-{DIGEST}.mp4",
                                        f"烈毒之渊-史诗-乌拉特克-{label}.mp4")

    def test_light_sources_follow_the_original_clip_and_audio(self):
        base = CONFIG["base_url"] + "raid-replays/first/mythic/78/"
        boss = {
            "films": {"lesson": base + f"lesson-{DIGEST}.mp4", "full": base + "full-" + "a"*64 + ".mp4"},
            "live": {"full": base + "full-" + "b"*64 + ".m4a"},
        }
        data = [{"bosses": [boss]}]
        attach_light(data, {DIGEST: "c"*64, "a"*64: "../other", "b"*64: "d"*64})
        self.assertEqual(boss["light"], {
            "lesson": base + "light/lesson-" + "c"*64 + ".mp4",
            "audio": base + "light/full-" + "d"*64 + ".m4a",
        })
        self.assertEqual(boss["films"]["lesson"], base + f"lesson-{DIGEST}.mp4")
        attach_light(data, {})
        self.assertNotIn("light", boss)

    def test_live_assets_are_optional_and_scoped(self):
        items = groups()
        for _, films, variant, prefix in publisher.clips(items):
            films[variant] = prefix + DIGEST + ".mp4"
        items[0]["bosses"][0]["live"] = {"data": "https://invalid.example"}
        identity = "first/mythic/78"
        assets = {
            kind: f"raid-replays/{identity}/{kind}-{DIGEST}.{ext}"
            for kind, ext in (("data", "json.gz"), ("lesson", "m4a"), ("quiet", "m4a"), ("full", "m4a"))
        }
        with patch.object(raid_replays, "CATALOG") as catalog, patch.object(raid_replays, "LIVE_CATALOG") as live:
            catalog.read_bytes.return_value = json.dumps(items).encode()
            live.read_bytes.return_value = json.dumps({identity: assets, "first/heroic/78": assets}).encode()
            first, second, _ = raid_replays.catalog()
            self.assertEqual(first["bosses"][0]["live"], {k: CONFIG["base_url"] + v for k, v in assets.items()})
            self.assertNotIn("live", second["bosses"][0])
            response = raid_replays.index(self.request)
            self.assertContains(response, "portal/raid3d/player.js?v=")
            self.assertContains(response, 'id="raidScene" data-module=')
            self.assertContains(response, 'data-assets=')
            self.assertContains(response, 'id="liveView"')
            self.assertContains(response, 'id="pixelView"')
            self.assertContains(response, 'id="practiceMode"')
            self.assertContains(response, 'id="raid3d-assets-data"')
            self.assertNotRegex(response.content, rb'<script\b[^>]*\bsrc="[^"]*portal/raid3d/player\.js')
            self.assertContains(response, 'id="mediaMessage" role="status"')
            self.assertContains(response, 'id="mediaRetry"')
            self.assertContains(response, 'id="raidScene"')
            for bad in (b"null", b"{", b"[]", *(
                json.dumps({identity: dict(assets, full=value)}).encode()
                for value in (None, assets["lesson"], assets["full"] + "?x", "https://evil.example/",
                              assets["full"].replace(DIGEST, DIGEST.upper()))
            )):
                live.read_bytes.return_value = bad
                boss = raid_replays.catalog()[0]["bosses"][0]
                self.assertNotIn("live", boss)
                self.assertIn("full", boss["films"])
            live.read_bytes.side_effect = FileNotFoundError
            self.assertNotIn("live", raid_replays.catalog()[0]["bosses"][0])

    def test_invalid_origin_or_key_fails_closed(self):
        for base in ("", "http://cdn.example.org", "https://a@b", "https://a?x"):
            with self.assertRaises(ValueError):
                publisher.public_base({"base_url": base})
        for bad in ("../lesson.mp4", "https://evil.example.org/film.mp4",
                    f"raid-replays/first/heroic/78/lesson-{DIGEST}.mp4"):
            items = groups()
            items[0]["bosses"][0]["films"]["lesson"] = bad
            with self.assertRaises(ValueError):
                playback(items, CONFIG)
        with patch.object(raid_replays, "CATALOG") as catalog:
            catalog.read_bytes.side_effect = FileNotFoundError
            with self.assertRaises(Http404):
                raid_replays.catalog()


@override_settings(OSS_CONFIG=CONFIG)
class ReplayMediaTests(SimpleTestCase):
    def setUp(self):
        self.base = CONFIG["base_url"] + "raid-replays/first/mythic/78/"
        self.items = groups()[:1]
        boss = self.items[0]["bosses"][0]
        boss["films"] = {"full": f"raid-replays/first/mythic/78/full-{DIGEST}.mp4"}
        self.sources = (DIGEST, "a"*64, "b"*64, "c"*64)
        for name, data in (
            ("CATALOG", self.items),
            ("LIGHT_CATALOG", {DIGEST: "a"*64, "b"*64: "c"*64}),
            ("LIVE_CATALOG", {"first/mythic/78": {
                key: f"raid-replays/first/mythic/78/{key}-{char*64}.{ext}"
                for key, char, ext in (("data", "e", "json.gz"), ("lesson", "d", "m4a"),
                                       ("quiet", "f", "m4a"), ("full", "b", "m4a"))
            }}),
        ):
            self.enterContext(patch.object(raid_replays, name)).read_bytes.return_value = json.dumps(data).encode()
        self.fetch = self.enterContext(patch("botend.services.raid_replay_media._POOL.request"))

    def call(self, digest=DIGEST, interval=None, method="get", logged=True):
        url = reverse("raid_replay_media", args=[digest])
        request = getattr(RequestFactory(), method)(url, **({"HTTP_RANGE": interval} if interval is not None else {}))
        request.user = SimpleNamespace(is_authenticated=True) if logged else AnonymousUser()
        return resolve(url).func(request, digest)

    def test_only_login_and_listed_sources(self):
        self.assertEqual(self.call(logged=False).status_code, 302)
        self.assertEqual(self.call(method="post").status_code, 405)
        for invalid in (DIGEST.upper(), "e"*64, "a"*63):
            self.assertEqual(self.call(invalid).status_code, 404)
        self.fetch.assert_not_called()
        self.fetch.return_value = Mock(status=200, headers={"Content-Length": "9000000"})
        for digest, prefix, ext in zip(self.sources, ("", "light/", "", "light/"), ("mp4", "mp4", "m4a", "m4a")):
            response = self.call(digest, method="head")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"")
            self.assertEqual(response["Content-Length"], "9000000")
            self.assertEqual(response["Content-Type"], "video/mp4" if ext == "mp4" else "audio/mp4")
            self.assertEqual(self.fetch.call_args.args, ("HEAD", self.base + f"{prefix}full-{digest}.{ext}"))
        # 3D 机制教学音轨（lesson/quiet）同样支持同站备用分段读取
        for digest, variant in (("d"*64, "lesson"), ("f"*64, "quiet")):
            response = self.call(digest, method="head")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.fetch.call_args.args, ("HEAD", self.base + f"{variant}-{digest}.m4a"))

    def test_log_track_is_bounded_authenticated_and_verified(self):
        import gzip
        body = gzip.compress(b'{"encounter":3379}')
        digest = hashlib.sha256(body).hexdigest()
        url = self.base + f"data-{digest}.json.gz"

        def call(key=digest, logged=True):
            path = reverse("raid_replay_track", args=[key])
            request = RequestFactory().get(path)
            request.user = SimpleNamespace(is_authenticated=logged)
            return resolve(path).func(request, key)

        self.assertEqual(call(logged=False).status_code, 302)
        boss = {"live": {"data": url}}
        with patch.object(raid_replays, "catalog", return_value=[{"bosses": [boss]}]):
            with self.assertRaises(Http404):
                call("f" * 64)
            self.fetch.assert_not_called()
            # 烈毒之渊常规 12.1 场次（非 logScene）同样允许同站轨迹备用回源
            origin = self.fetch.return_value = Mock(status=200, headers={"Content-Length": str(len(body))})
            origin.read.return_value = body
            response = call()
            self.assertEqual(response.content, body)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(self.fetch.call_args.args, ("GET", url))
            self.assertFalse(self.fetch.call_args.kwargs["redirect"])
            boss["logScene"] = True
            self.assertEqual(call().content, body)
            origin.read.return_value = body[:-1] + b"x"
            self.assertEqual(call().status_code, 502)
            origin.headers["Content-Length"] = str(4 * 1024 * 1024 + 1)
            self.assertEqual(call().status_code, 502)
            self.assertEqual(origin.read.call_count, 3)
            self.assertEqual(origin.release_conn.call_count, 4)

    def test_open_seek_and_eof(self):
        for interval, start, end in ((None, 0, 1048575), ("bytes=0-", 0, 1048575),
                                     ("bytes=500-503", 500, 503), ("bytes=1999998-", 1999998, 1999999)):
            size = end - start + 1
            span = f"bytes {start}-{end}/2000000"
            origin = self.fetch.return_value = Mock(status=206, headers={
                "Content-Range": span, "Content-Length": str(size)})
            origin.read.return_value = b"x"*size
            response = self.call(interval=interval)
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response["Content-Range"], span)
            self.assertEqual(response["Content-Length"], str(size))
            self.assertEqual(response["Accept-Ranges"], "bytes")
            self.assertIn("no-store", response["Cache-Control"])
            self.assertIn("private", response["Cache-Control"])
            self.assertEqual(len(response.content), size)
            options = self.fetch.call_args.kwargs
            self.assertFalse(options["redirect"] or options["preload_content"])
            self.assertEqual(options["headers"]["Range"], f"bytes={start}-{end if interval == 'bytes=500-503' else start+1048575}")
            origin.release_conn.assert_called_once()
        self.assertEqual(self.fetch.call_count, 4)

    def test_invalid_and_untrusted_responses(self):
        for value in ("bytes=3-2", "bytes=-0", "bytes=1-2,4-5", "bytes=-", "bytes=1-x"):
            self.assertEqual(self.call(interval=value).status_code, 416)
        self.fetch.assert_not_called()
        self.fetch.return_value = Mock(status=416, headers={"Content-Range": "bytes */100"})
        self.assertEqual(self.call(interval="bytes=100-")["Content-Range"], "bytes */100")
        for status, span, length in ((302, "", "0"), (200, "", "100"), (206, "bytes 1-4/100", "4"),
                                     (206, "bytes 0-3/100", "5"), (206, "bytes 0-3/100", "4")):
            origin = self.fetch.return_value = Mock(status=status, headers={
                "Content-Range": span, "Content-Length": length})
            origin.read.return_value = b"x"
            self.assertEqual(self.call(interval="bytes=0-3").status_code, 502)
            if status != 206:
                origin.read.assert_not_called()

    def test_suffix_audio(self):
        chunk = Mock(status=206, headers={"Content-Range": "bytes 96-99/100", "Content-Length": "4"})
        chunk.read.return_value = b"abcd"
        self.fetch.side_effect = [Mock(status=200, headers={"Content-Length": "100"}), chunk]
        response = self.call("c"*64, "bytes=-4")
        self.assertEqual(response.content, b"abcd")
        self.assertEqual(response["Content-Type"], "audio/mp4")
        self.assertEqual(self.fetch.call_args.kwargs["headers"]["Range"], "bytes=96-99")

    def test_films_3d_catalog_download_and_media_relay(self):
        from botend.services.raid_replay_catalog import attach_films_3d
        d3 = "9" * 64
        manifest = {
            "first/mythic/78": {
                "full": f"raid-replays/first/mythic/78/3d-full-{d3}.mp4",
                "lesson": f"raid-replays/first/mythic/78/3d-lesson-{d3}.mp4",  # full-only boss ignores absent lesson
            },
            "first/heroic/78": {
                "full": f"raid-replays/first/mythic/78/3d-full-{d3}.mp4",  # mismatched path rejected
            },
        }
        items = [{"raid": "first", "name": "首本", "difficulty": "mythic", "level": "史诗", "bosses": [
            {"k": 78, "label": "七八", "films": {"full": f"{CONFIG['base_url']}raid-replays/first/mythic/78/full-{DIGEST}.mp4"}}
        ]}]
        attach_films_3d(items, CONFIG, manifest)
        self.assertEqual(items[0]["bosses"][0]["films3d"], {
            "full": f"{CONFIG['base_url']}raid-replays/first/mythic/78/3d-full-{d3}.mp4",
        })
        with patch.object(raid_replays, "FILMS_3D_CATALOG") as f3d:
            f3d.read_bytes.return_value = json.dumps(manifest).encode()
            self.fetch.return_value = Mock(status=200, headers={"Content-Length": "12345"})
            response = self.call(d3, method="head")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.fetch.call_args.args, ("HEAD", self.base + f"3d-full-{d3}.mp4"))
            named_items = [dict(self.items[0], name="首本", level="史诗", bosses=[
                dict(self.items[0]["bosses"][0], label="七八")
            ])]
            with (patch.object(raid_replays, "CATALOG") as cat_mock,
                  patch.object(raid_replays, "video_download_url", return_value="https://signed.example/3d.mp4") as sign):
                cat_mock.read_bytes.return_value = json.dumps(named_items).encode()
                dl_url = reverse("raid_replay_download", args=["first", "mythic", 78, "full"]) + "?edition=real3d"
                req = RequestFactory().get(dl_url)
                req.user = SimpleNamespace(is_authenticated=True)
                res = raid_replays.download(req, "first", "mythic", 78, "full")
                self.assertEqual(res.status_code, 302)
                self.assertEqual(res["Location"], "https://signed.example/3d.mp4")
                self.assertIn("实景3D.mp4", sign.call_args.args[1])


class PublishTests(SimpleTestCase):
    def setUp(self):
        self.store = publisher.Store.__new__(publisher.Store)
        self.store.sdk = Mock()
        self.store.uploader = Mock()
        self.store.bucket = "example"
        self.store.base = "https://cdn.example.org"
        self.head = SimpleNamespace(status_code=200, content_length=len(VIDEO),
                                    content_type="video/mp4", metadata={"sha256": DIGEST})
        self.store.head = Mock(return_value=self.head)
        self.source = Path("目录.json")
        self.clip = Path("full.mp4")

    def test_checkpoint_and_versioning_guard(self):
        sdk = Mock()
        client = sdk.Client.return_value
        result = client.invoke_operation.return_value
        result.status_code = 200
        result.http_response.content = b"<VersioningConfiguration/>"
        checkpoint = Path("checkpoints")
        config = dict(CONFIG, bucket_name="bucket", region="cn-beijing", access_key_id="id", access_key_secret="test")
        with patch.dict("sys.modules", alibabacloud_oss_v2=sdk), patch.object(Path, "mkdir"):
            publisher.Store(config, checkpoint)
            cfg = sdk.Client.call_args.args[0]
            self.assertFalse(cfg.disable_ssl)
            self.assertTrue(cfg.endpoint.startswith("https://"))
            options = client.uploader.call_args.kwargs
            self.assertTrue(options["enable_checkpoint"] and options["leave_parts_on_error"])
            self.assertEqual(Path(publisher.os.path.dirname(options["checkpoint_dir"])), checkpoint)
            result.http_response.content = b"<VersioningConfiguration><Status>Enabled</Status></VersioningConfiguration>"
            with self.assertRaises(publisher.PublishError):
                publisher.Store(config, checkpoint)
            client.uploader.assert_called_once()

    def test_resume_and_public_playback_ranges(self):
        def get(url, **kwargs):
            self.assertEqual(url, "https://cdn.example.org/key")
            self.assertFalse(kwargs["allow_redirects"])
            left, right = map(int, kwargs["headers"]["Range"][6:].split("-"))
            response = MagicMock()
            response.__enter__.return_value = response
            response.status_code = 206
            response.headers = {"Content-Type": "video/mp4", "Content-Range": f"bytes {left}-{right}/{len(VIDEO)}"}
            response.raw = BytesIO(VIDEO[left:right + 1])
            return response

        self.store.head.side_effect = [None, self.head, self.head]
        with patch.object(Path, "open", side_effect=lambda *a: BytesIO(VIDEO)), patch.object(
            publisher.requests, "get", side_effect=get
        ) as requests:
            for _ in range(2):
                self.store.ensure(self.clip, "key", DIGEST, len(VIDEO))
        self.assertEqual(requests.call_count, 6)
        self.store.uploader.upload_file.assert_called_once()
        self.store.sdk.PutObjectRequest.assert_called_once_with(
            bucket="example", key="key", content_type="video/mp4", forbid_overwrite=True,
            metadata={"sha256": DIGEST}, cache_control="public, max-age=31536000, immutable",
        )

    def test_conflict_and_bad_ranges_block_publication(self):
        for field, value in (("metadata", {}), ("content_length", 4), ("content_type", "text/html")):
            with patch.object(self.head, field, value), self.assertRaises(publisher.PublishError):
                self.store.ensure(self.clip, "key", DIGEST, len(VIDEO))
        self.store.uploader.upload_file.assert_not_called()
        with patch.object(Path, "open", return_value=BytesIO(VIDEO)), patch.object(
            publisher.requests, "get"
        ) as get, self.assertRaises(publisher.PublishError):
            result = get.return_value.__enter__.return_value
            result.status_code = 206
            result.headers = {"Content-Type": "video/mp4", "Content-Range": f"bytes 0-65535/{len(VIDEO)}"}
            result.raw = BytesIO(b"wrong")
            self.store.ensure(self.clip, "key", DIGEST, len(VIDEO))

    def test_partial_then_complete_atomic_catalog(self):
        store = Mock()
        raw = json.dumps(groups()).encode()
        stat = SimpleNamespace(st_size=len(VIDEO), st_mtime_ns=1)
        with (patch("builtins.print"), patch.object(Path, "resolve", lambda path, **kw: path.absolute()),
              patch.object(Path, "read_bytes", return_value=raw),
              patch.object(Path, "is_file", return_value=True),
              patch.object(Path, "stat", return_value=stat),
              patch.object(Path, "open", side_effect=lambda *a: BytesIO(VIDEO)),
              patch.object(publisher.tempfile, "NamedTemporaryFile") as temp,
              patch.object(publisher.os, "fsync"), patch.object(publisher.os, "replace") as replace):
            publisher.publish(self.source)
            publisher.publish(self.source, store, ["heroic"], ["full"])
            self.assertEqual(store.ensure.call_count, 2)
            store.ensure.side_effect = publisher.PublishError("回读失败")
            with self.assertRaises(publisher.PublishError):
                publisher.publish(self.source, store)
            temp.assert_not_called()
            replace.assert_not_called()
            store.ensure.side_effect = None
            publisher.publish(self.source, store)
            tmp = temp.return_value.__enter__.return_value
            replace.assert_called_once_with(tmp.name, publisher.CATALOG)
            items = json.loads(tmp.write.call_args.args[0])
            self.assertEqual(len(set(call.args[1] for call in store.ensure.call_args_list)), 7)
            playback(items, CONFIG)

    def test_3d_asset_manifest_validation_and_dry_run(self):
        good_key = f"raid-replays/assets/arena_41-{DIGEST}.glb.gz"
        mapped = assets_3d(CONFIG, {
            "arena_41.glb": good_key,
            "bad.glb": f"raid-replays/assets/other-{DIGEST}.glb.gz",
            "../evil.glb": good_key,
            "hero_thrall.glb": "https://evil.example/a.glb",
            "hero_thrall_0.webp": f"raid-replays/assets/hero_thrall_1-{DIGEST}.webp",
            "hero_arator_0.webp": f"raid-replays/assets/hero_arator_0-{DIGEST}.glb.gz",
        })
        self.assertEqual(mapped, {"arena_41.glb": CONFIG["base_url"] + good_key})
        self.assertEqual(assets_3d({}, {"arena_41.glb": good_key}), {})
        manifest = publisher_3d.publish(store=None)
        textures = {n: key for n, key in manifest.items() if n.endswith(".webp")}
        self.assertEqual(len(manifest) - len(textures), 75)
        self.assertEqual(len(textures), 14)
        self.assertEqual(len({n.rsplit("_", 1)[0] for n in textures}), 9)
        for name, key in textures.items():
            data = (publisher_3d.ASSETS_DIR / name).read_bytes()
            self.assertEqual(key, f"raid-replays/assets/{Path(name).stem}-{hashlib.sha256(data).hexdigest()}.webp")
        for expected in ("arena_ulatek_mythic.glb", "arena_2902.glb", "arena_2910.glb", "boss_xalatath.glb", "prop_titan_cannon.glb"):
            self.assertIn(expected, manifest)
        self.assertEqual(len(assets_3d(CONFIG, manifest)), len(manifest))
        # 验证上传 OSS 元数据仅使用纯字母数字键 sha256（避免下划线触发 OSS V4 签名不匹配）
        raw_glb = b"glTF" + b"\x00" * 32
        gz_glb = publisher_3d.compress_glb(raw_glb)
        raw_sha = hashlib.sha256(raw_glb).hexdigest()
        gz_sha = hashlib.sha256(gz_glb).hexdigest()
        st = publisher_3d.Store.__new__(publisher_3d.Store)
        st.sdk = Mock()
        st.client = Mock()
        st.bucket = "example"
        st.base = "https://cdn.example.org"
        head_ok = SimpleNamespace(status_code=200, content_length=len(gz_glb),
                                  content_type="application/gzip", metadata={"sha256": gz_sha})
        st.head = Mock(side_effect=[None, head_ok])
        with patch.object(publisher_3d, "verify_public") as verify_pub:
            st.ensure("raid-replays/assets/test.glb.gz", gz_glb, raw_sha, gz_sha)
        st.sdk.PutObjectRequest.assert_called_once_with(
            bucket="example", key="raid-replays/assets/test.glb.gz", body=gz_glb,
            content_type="application/gzip", cache_control="public, max-age=31536000, immutable",
            forbid_overwrite=True, metadata={"sha256": gz_sha},
        )
        verify_pub.assert_called_once()
        name = "hero_liadrin_0.webp"
        key = textures[name]
        data = (publisher_3d.ASSETS_DIR / name).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        st.head = Mock(side_effect=[None, SimpleNamespace(
            status_code=200, content_length=len(data), content_type="image/webp", metadata={"sha256": digest}
        )])
        with patch.object(publisher_3d.requests, "get") as get:
            get.return_value.__enter__.return_value = SimpleNamespace(status_code=200, content=data)
            st.ensure(key, data, digest, digest)
        self.assertEqual(st.sdk.PutObjectRequest.call_args.kwargs["content_type"], "image/webp")
