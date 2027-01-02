"""从采集入口回放，网络和图片上传均不访问外部服务。"""
import gzip
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from botend.models import WowArticle

from botend.controller.plugins.portal.PortalArticleTranslateMonitor import PortalArticleTranslateMonitor
from botend.controller.plugins.wow.wowheadMonitor import wowheadMonitor
from botend.management.commands.retranslate_portal_article import Command
from botend.services.article_content_service import extract_structured_article
from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode
from botend.services.wowhead_source import check_blocks, replay_body


URL = "https://www.wowhead.com/news/seasonal-rewards-123"
INTRO = "Seasonal rewards and new equipment changes for the arena are now available for testing. "
RICH = "<table><tr><td>Rank</td><td>Reward</td></tr></table><ul><li><a href='/news/x'>Bonus</a></li></ul>"


def source(markup, fallback="", target=""):
    return ('<article class="news-post-content"><div id="body">' + target + '</div>'
            '<script>WH.markup.printHtml(' + json.dumps(markup) + ', "body", {"uid":123});</script>'
            + (f"<noscript>{fallback}</noscript>" if fallback else "") + "</article>")


class WowheadSourceTests(SimpleTestCase):
    def setUp(self):
        for module in (wowheadMonitor.__module__, PortalArticleTranslateMonitor.__module__):
            engine = patch(module + ".build_translation_service")
            engine.start()
            self.addCleanup(engine.stop)

    def monitor(self, text):
        req = Mock(is_chrome=False)
        req.get.return_value = req.getResponse.return_value = SimpleNamespace(status_code=200, text=text)
        return wowheadMonitor(req, None)

    def test_missing_row_endings_and_per_cell_openers(self):
        # 按公开奖励表复建两种不同的行边界，保留 12 个空位。
        empty = {5, 8, 11, 23, 29, 38, 41, 44, 47, 56, 59, 62}
        cells = [f"[td]{'' if i in empty else i}[/td]" for i in range(63)]
        for per_cell in (False, True):
            rows = ["[tr]" + ("[tr]" if per_cell else "").join(cells[i:i+3]) for i in range(0, 63, 3)]
            markup = "[table]" + ("[/tr]" if per_cell else "").join(rows) + "[/tr][/table]"
            table = BeautifulSoup(render_wowhead_bbcode(markup), "html.parser").table
            self.assertEqual([len(r.find_all("td", recursive=False)) for r in table.select("tr")], [3]*21)
            self.assertFalse(table.select("tr > tr"))
            self.assertEqual({i for i, c in enumerate(table.select("td")) if not c.text}, empty)

    def test_nested_table_implicit_cells(self):
        markup = ("[table][tr][td rowspan=2]A[table][tr][td]I[td]II[/tr][/table]"
                  "[td]B[tr][td colspan=2]C[/table]")
        dom = BeautifulSoup(render_wowhead_bbcode(markup), "html.parser")
        self.assertEqual(dom.select_one("td[rowspan] table").text, "III")
        self.assertEqual(dom.select_one("td[colspan]").text, "C")
        self.assertFalse(dom.select("td > td, tr > tr"))

    def test_real_fetch_without_static_prose(self):
        page = source(INTRO + "[table][tr][td]Rank[/td][td]Reward[/td][/tr][/table]")
        monitor = self.monitor(page)
        self.assertTrue(monitor._fetch_article_blocks(URL))
        self.assertFalse(self.monitor(source("Loading..."))._fetch_article_blocks(URL))
        self.assertFalse(self.monitor(source("[table][tr][td]Loading...[/td][/tr][/table]"))._fetch_article_blocks(URL))

    def test_structure_wins_only_for_corresponding_text(self):
        for fallback, target in ((INTRO + RICH, ""), ("", INTRO + RICH)):
            page = source(INTRO + "Rank Reward Bonus", fallback, target)
            blocks = extract_structured_article(page, source="wowhead")
            dom = BeautifulSoup(blocks[0]["html"], "html.parser")
            self.assertEqual(len(dom.select("table")), 1)
            self.assertTrue(dom.select_one("ul li a"))
            self.assertEqual(dom.text.count("Bonus"), 1)
        other = source(INTRO, "<table><tr><td>Unrelated content</td></tr></table>")
        self.assertNotIn("Unrelated", extract_structured_article(other, source="wowhead")[0]["html"])

    def test_bad_input_cannot_fall_back(self):
        for bad in ("<table><tr><td>One</td><tr><td>Two</td></tr></tr></table>", "[table][tr][td]text"):
            page = '<article class="news-post-content">' + INTRO + bad + '</article>'
            monitor = self.monitor(page)
            self.assertFalse(monitor._fetch_article_blocks(URL))
            self.assertFalse(PortalArticleTranslateMonitor(monitor.req, None)._fetch_content_blocks(URL, "wowhead"))

    def test_refetch_rejects_structure_loss(self):
        article = Mock(pk=1, source="wowhead", url=URL, title="Seasonal rewards", content=INTRO,
                       content_blocks=json.dumps([{"type": "html", "html": INTRO + RICH}]))
        cmd = Command()
        with patch.object(cmd, "_refetch_wowhead_blocks", return_value=[{"type": "html", "html": INTRO}]):
            with self.assertRaises(CommandError):
                cmd._process(article, service=None, dry_run=True, refetch=True)
        article.save.assert_not_called()

    def test_rewards_against_short_noscript(self):
        # 57047 公开成品的格位、实体及等级，按原始响应的 63 开 21 闭复建。
        links = {4: [282888, 282884], 16: [1602], 17: [286421], 22: [247759], 28: [285878],
                 34: [1602], 35: [286422], 37: [289767], 40: [291008], 46: [103533], 52: [1602],
                 53: [286423], 55: [286421], 58: [286422], 61: [277516, 277517]}
        empty = {5, 8, 11, 23, 29, 38, 41, 44, 47, 56, 59, 62}
        cells = ["Rank", "Reward 1", "Reward 2"]
        for i in range(3, 63):
            value = str(i // 3) if not i % 3 else ("" if i in empty else "Reward")
            for ident in links.get(i, []):
                value += f"[url=https://www.wowhead.com/{'currency' if ident == 1602 else 'item'}={ident}]X[/url]"
            cells.append(value)
        markup = "[table]" + "".join("[tr][td]" + v + "[/td]" + ("[/tr]" if i % 3 == 2 else "")
                                       for i, v in enumerate(cells)) + "[/table]"
        short = BeautifulSoup(render_wowhead_bbcode(markup), "html.parser")
        for cell in short.select("td:empty"):
            cell.decompose()
        self.assertEqual(len(short.select("td")), 51)
        page = source(INTRO + markup, INTRO + str(short))
        monitor = self.monitor(page)
        for blocks in (monitor._fetch_article_blocks(URL),
                       PortalArticleTranslateMonitor(monitor.req, None)._fetch_content_blocks(URL, "wowhead")):
            dom = BeautifulSoup(blocks[0]["html"], "html.parser")
            self.assertEqual([len(row.select("td,th")) for row in dom.select("tr")], [3] * 21)
            self.assertEqual(len(dom.select("a[href]")), 17)
            self.assertEqual({i for i, c in enumerate(dom.select("td,th")) if not c.text}, empty)

    def test_mixed_multi_cell_rows(self):
        row = "[tr][td]Alpha[td]Beta"
        markup = "[table]" + (row * 2 + "[/tr]") * 2 + "[/table]"
        dom = BeautifulSoup(render_wowhead_bbcode(markup), "html.parser")
        self.assertEqual([len(r.select("td")) for r in dom.select("tr")], [2] * 4)

    def test_outside_call_replay_and_multiple_calls(self):
        page = ('<div class="text">' + "Navigation " * 100 + '</div>'
                '<div class="news-post-content"><div id="a"></div><div id="b"></div></div>'
                '<script>WH.markup.printHtml("Rank Reward Bonus","a",{"uid":555});</script>'
                '<noscript>' + RICH + '</noscript><script>WH.markup.printHtml("Second part","b");</script>'
                '<script>document.cookie="private";</script><form>Person</form>')
        with patch("botend.services.wowhead_source.os.replace") as save, \
                patch("botend.services.wowhead_source.tempfile.NamedTemporaryFile") as temp:
            blocks = self.monitor(page)._fetch_article_blocks(URL)
            save.assert_called_once()
            packed = temp.return_value.__enter__.return_value.write.call_args.args[0]
        data = gzip.decompress(packed).decode()
        for token in ("555", "cookie", "Navigation", "Person", "<script"):
            self.assertNotIn(token, data)
        self.assertEqual(blocks, extract_structured_article(replay_body(packed), source="wowhead", base_url=URL))
        self.assertEqual(blocks[0]["html"].count("Bonus"), 1)
        self.assertIn("Second part", blocks[0]["html"])
        self.assertIn("<table", blocks[0]["html"])

    def test_tail_conflict_and_failed_archive(self):
        tail = "This final paragraph is hidden by a malformed video token in the original article."
        page = source(INTRO + "[table][tr][td]A[/td][/tr][/table][youtube=CMEYax4Yba0]" + tail,
                      INTRO + "A " + tail)
        monitor = self.monitor(page)
        with patch("botend.services.article_content_service.render_wowhead_bbcode",
                   return_value=INTRO + "<table><tr><td>A</td></tr></table>"):
            self.assertFalse(monitor._fetch_article_blocks(URL))
        self.assertIn("尾段", monitor.body_rejection)
        with patch("botend.services.wowhead_source.tempfile.NamedTemporaryFile", side_effect=OSError):
            self.assertTrue(self.monitor(source(INTRO))._fetch_article_blocks(URL))

    def test_translation_and_upload_loss(self):
        before = [{"type": "html", "html": INTRO + RICH}]
        after = [{"type": "html", "html": INTRO + "Rank Reward Bonus"}]
        with self.assertRaisesRegex(ValueError, "表格减少"):
            check_blocks(after, before)
        with patch(wowheadMonitor.__module__ + ".upload_article_images_in_blocks", return_value=after):
            self.assertFalse(self.monitor(source(INTRO + "Rank Reward Bonus", INTRO + RICH))._fetch_article_blocks(URL))

    def test_sibling_targets_root_and_incomplete_calls(self):
        page = ('<div class="news-post-content" id="news-body"></div>'
                '<script>WH.markup.printHtml("' + INTRO + '","news-body",{});</script>')
        self.assertTrue(self.monitor(page)._fetch_article_blocks(URL))
        for bad in (source(INTRO).replace("});", "}"), source(INTRO + "[table][tr][td]X"),
                    source("Loading article... Please wait...")):
            self.assertFalse(self.monitor(bad)._fetch_article_blocks(URL))

    def test_two_calls_with_distinct_fallbacks(self):
        page = ('<article class="news-post-content"><div id="a"></div><div id="b"></div>'
                '<script>WH.markup.printHtml("Rank Reward Bonus","a");</script><noscript>' + RICH +
                '</noscript><script>WH.markup.printHtml("Other text","b");</script>'
                '<noscript><ul><li>Other text</li></ul></noscript></article>')
        dom = BeautifulSoup(self.monitor(page)._fetch_article_blocks(URL)[0]["html"], "html.parser")
        self.assertEqual(len(dom.select("table")), 1)
        self.assertEqual([li.get_text() for li in dom.select("li")], ["Bonus", "Other text"])

    def test_guide_and_spoiler(self):
        markup = ("[table][tr][td][color=demonhunter][url guide=4527]Havoc DH (Aldrachi)[/url][/color][/td]"
                  "[td][url guide=3111]Feral Druid[/url][/td]"
                  "[td align=center][spoiler]Notes[/spoiler][/td][/tr][/table]")
        blocks = self.monitor(source(INTRO + markup))._fetch_article_blocks(URL)
        dom = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertEqual([a["href"] for a in dom.select("td a")],
                         ["https://www.wowhead.com/guide=4527", "https://www.wowhead.com/guide=3111"])
        self.assertIn("Notes", dom.select_one("td details").text)
        self.assertTrue(dom.select_one("details > summary"))

    def test_trailing_button_group(self):
        button = "[cta-button guide=3143 class=c6 bordenhr=strong colortext]Frost DK[/cta-button]\n"
        markup = ("[table width=65%][tr][td][grid]" + button * 21 + "[/grid][/td]\n"
                  + button * 19 + "[/tr][/table]")
        blocks = self.monitor(source(INTRO + markup))._fetch_article_blocks(URL)
        dom = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertEqual([len(cell.select("a")) for cell in dom.select("tr > td")], [21, 19])
        self.assertFalse(dom.select("tr > a"))

    def test_layout_table(self):
        markup = ("[table][div]\n[item=182083]\n[i]Description[/i]\n"
                  "[img src=https://wow.zamimg.com/uploads/screenshots/normal/1243214.jpg width=800]\n"
                  "[model npc=98167 slot=0 img=https://wow.zamimg.com/images/news/view-in-model-viewer-800.jpg]"
                  "[/model]\n[/div][/table]")
        with patch(wowheadMonitor.__module__ + ".upload_article_images_in_blocks", side_effect=lambda b, **kw: b):
            blocks = self.monitor(source(INTRO + markup))._fetch_article_blocks(URL)
        dom = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertFalse(dom.table)
        self.assertTrue(dom.select_one('a[href*="182083"]'))
        self.assertEqual(dom.em.text, "Description")
        self.assertTrue(dom.select_one('img[src*="1243214"]'))
        self.assertGreaterEqual(len(dom.select("br")), 3)

    def test_refetch_only_discounts_proven_damage(self):
        def block(text):
            return [{"type": "html", "html": INTRO + text}]
        bad = '<a href="https://www.wowhead.com/forever/news/3">td</a> Answer[/td]'
        old = block("<table><tr><td>A</td>" + bad + "</tr></table>")
        fixed = block("<table><tr><td>A</td><td>(3) Answer</td></tr></table>")
        check_blocks(fixed, old, fetching=True)
        for link in (bad.replace("[/td]", ""), bad.replace("td</a>", "real</a>")):
            with self.assertRaisesRegex(ValueError, "链接减少"):
                check_blocks(fixed, block("<table><tr><td>A</td>" + link + "</tr></table>"), fetching=True)
        body = '<a href="https://www.wowhead.com/item=182083/example">Item</a><i>Explanation</i>'
        layout = block('<div class="wh-layout-table">' + body + '</div>')
        check_blocks(layout, block("<table><br>" + body + "</table>"), fetching=True)
        with self.assertRaisesRegex(ValueError, "表格减少"):
            check_blocks(layout, block("<table><tr><td>" + body + "</td></tr></table>"), fetching=True)
        with self.assertRaisesRegex(ValueError, "图片减少"):
            check_blocks(fixed, block('<img src="https://wow.zamimg.com/a.jpg">' * 2), fetching=True)

    def test_faction_conversion_is_local_and_does_not_offset_lost_photos(self):
        prefix = "https://oss.wowdaily.cn/portal/articles/wowhead/example/"
        images = [prefix + "333a16c1df357143.jpg", prefix + "acdc543cb207483b.jpg",
                  "https://wow.zamimg.com/images/wow/icons/small/side_alliance.jpg"]
        icons = [f'<img class="wh-inline-icon" src="{url}">' for url in images]
        photos = [f'<img src="{prefix}{key}.jpg">' for key in ("f86b5474814d4b6e", "507f1d01d3f5f4e4")]
        guide = '<img class="wh-inline-icon" src="https://wow.zamimg.com/images/wow/icons/small/other.jpg">'

        def body(cells, extras):
            rows = "".join(f"<tr><td>{value}</td><td></td></tr>" for value in cells)
            return [{"type": "html", "html": INTRO + "<table>" + rows + "</table>" + "".join(extras)}]

        old = body(icons, photos)
        labels = ["联盟", "部落", "联盟"]
        new = body(labels, photos + [guide])
        check_blocks(new, old, fetching=True)
        with self.assertRaises(ValueError):
            check_blocks(new, old)
        for wrong in (body(["部落", "联盟", "联盟"], photos + [guide]),
                      body(["联盟", "部落", "其他"], photos + [guide]),
                      body(labels, [photos[0], guide])):
            with self.assertRaises(ValueError):
                check_blocks(wrong, old, fetching=True)
        with self.assertRaises(ValueError):
            check_blocks(body(["联盟"], photos), body([guide], photos), fetching=True)

    def test_scan_persists_new_pair_together(self):
        monitor = PortalArticleTranslateMonitor(Mock(), None)
        for same in (True, False):
            blocks = [{"type": "html", "html": INTRO + RICH}]
            prior = blocks if same else [{"type": "html", "html": INTRO}]
            item = Mock(content="", content_blocks=json.dumps(prior), source="wowhead",
                        content_cn="原译" if same else "", content_blocks_cn="原译块" if same else "",
                        title="Title", url=URL)
            with patch.object(monitor, "_select_pending_articles", return_value=[item]), \
                    patch.object(monitor, "_fetch_content_blocks", return_value=blocks), \
                    patch.object(monitor, "_repair_recent", return_value=0), \
                    patch.object(monitor, "_translate", return_value=False), patch("time.sleep"):
                monitor.scan(URL)
            self.assertEqual(json.loads(item.content_blocks), blocks)
            self.assertEqual((item.content_cn, item.content_blocks_cn), ("原译", "原译块") if same else ("", ""))
            item.save.assert_called_once()

    @patch("botend.services.article_content_service.materialize_wowhead_inline_tooltips")
    def test_archive_metadata_replay(self, tooltips):
        page = ('<meta property="og:title" content="[无限] Example">'
                '<script>WH.Gatherer.addData(3,1,{"42":{"name_enus":"Sword","icon":"inv_sword"},'
                '"999":{"name":"Unrelated"}});WH.Gatherer.addData(100,1,'
                '{"123":{"url":"/forever/guide=123/example","user":"private"}});'
                'WH.Gatherer.addData(91,1,{"72":{"imageType":2}});</script>'
                + source(INTRO + "[item=42 tooltip][url guide=123]Guide[/url][screenshot id=72]"))
        with patch("botend.services.wowhead_source.os.replace"), \
                patch("botend.services.wowhead_source.tempfile.NamedTemporaryFile") as temp:
            before = extract_structured_article(page, base_url=URL, source="wowhead", archive_source=True)
            packed = temp.return_value.__enter__.return_value.write.call_args.args[0]
        for word in ("Unrelated", "private", "WH.Gatherer"):
            self.assertNotIn(word, gzip.decompress(packed).decode())
        after = extract_structured_article(replay_body(packed), base_url=URL, source="wowhead")
        self.assertEqual([call.kwargs["branch"] for call in tooltips.call_args_list], ["forever", "forever"])
        for token in ("Sword", "inv_sword.jpg", "/forever/guide=123/example", "72.jpg"):
            self.assertIn(token, before[0]["html"])
        self.assertEqual(after, before)


class WowheadSupplementTests(TestCase):
    def setUp(self):
        self.old = json.dumps([{"type": "html", "html": INTRO}])
        self.new = [{"type": "html", "html": INTRO + RICH}]
        self.item = WowArticle.objects.create(source="wowhead", url=URL, title="Seasonal rewards",
            content="", content_blocks=self.old, content_cn="原译", content_blocks_cn="原译块")
        self.monitor = PortalArticleTranslateMonitor(None, None)

    def scan(self, translate):
        with patch.object(self.monitor, "_select_pending_articles", return_value=[self.item]), \
                patch.object(self.monitor, "_fetch_content_blocks", return_value=self.new), \
                patch.object(self.monitor, "_repair_recent", return_value=0), patch("time.sleep"), \
                patch.object(self.monitor.translation_service, "translate_article_fields", side_effect=translate):
            self.monitor.scan(URL)
        self.item.refresh_from_db()

    def successful(self, draft, **kwargs):
        draft.content_cn = "新译"
        draft.content_blocks_cn = json.dumps([{"type": "html", "html": "新译" + RICH,
                                              "original_html": self.new[0]["html"]}])
        draft.save(update_fields=["content_cn", "content_blocks_cn"])
        return True

    def test_success(self):
        self.scan(self.successful)
        self.assertEqual(json.loads(self.item.content_blocks), self.new)
        self.assertIn("Bonus", self.item.content)
        self.assertEqual(self.item.content_cn, "新译")
        self.assertIn("<table>", self.item.content_blocks_cn)
        self.assertIsNone(self.item.content_fetch_retry_at)

    def test_rejected_keeps_old_pair_and_cools_down(self):
        def broken(draft, **kwargs):
            draft.content_cn = "新译"
            draft.content_blocks_cn = json.dumps([{"type": "html", "html": "缺表", "original_html": self.new[0]["html"]}])
            return True

        for action in (lambda *a, **kw: False, RuntimeError("不可用"), broken):
            self.item.content_fetch_retry_at = None
            self.item.save(update_fields=["content_fetch_retry_at"])
            self.scan(action)
            self.assertEqual((self.item.content, self.item.content_blocks, self.item.content_cn,
                              self.item.content_blocks_cn), ("", self.old, "原译", "原译块"))
            self.assertIsNotNone(self.item.content_fetch_retry_at)

    def test_concurrent_edit(self):
        def changed(draft, **kwargs):
            WowArticle.objects.filter(pk=draft.pk).update(content_cn="编辑校正")
            return self.successful(draft)
        self.scan(changed)
        self.assertEqual((self.item.content, self.item.content_cn), ("", "编辑校正"))
        self.assertIsNone(self.item.content_fetch_retry_at)

    def test_only_one_saved_translation_field(self):
        for plain, rich in (("原译", ""), ("", "原译块")):
            self.item.content_cn, self.item.content_blocks_cn = plain, rich
            self.item.content_fetch_retry_at = None
            self.item.save(update_fields=["content_cn", "content_blocks_cn", "content_fetch_retry_at"])
            self.scan(lambda *a, **kw: False)
            self.assertEqual((self.item.content, self.item.content_blocks, self.item.content_cn,
                              self.item.content_blocks_cn), ("", self.old, plain, rich))
            self.assertIsNotNone(self.item.content_fetch_retry_at)

    def test_old_block_gate(self):
        self.new = [{"type": "html", "html": INTRO}]
        self.item.content_blocks = json.dumps([{"type": "html", "html": INTRO + RICH}])
        self.item.save(update_fields=["content_blocks"])
        self.scan(self.successful)
        self.assertIsNotNone(self.item.content_fetch_retry_at)
        self.assertEqual(self.item.content_cn, "原译")
