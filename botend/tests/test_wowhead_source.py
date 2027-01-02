"""从采集入口回放，网络和图片上传均不访问外部服务。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from botend.controller.plugins.portal.PortalArticleTranslateMonitor import PortalArticleTranslateMonitor
from botend.controller.plugins.wow.wowheadMonitor import wowheadMonitor
from botend.management.commands.retranslate_portal_article import Command
from botend.services.article_content_service import extract_structured_article
from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode


URL = "https://www.wowhead.com/news/seasonal-rewards-123"
INTRO = "Seasonal rewards and new equipment changes for the arena are now available for testing. "
RICH = "<table><tr><td>Rank</td><td>Reward</td></tr></table><ul><li><a href='/news/x'>Bonus</a></li></ul>"


def source(markup, fallback="", target=""):
    return ('<article class="news-post-content"><div id="body">' + target + '</div>'
            '<script>WH.markup.printHtml(' + json.dumps(markup) + ', "body", {"uid":123});</script>'
            + (f"<noscript>{fallback}</noscript>" if fallback else "") + "</article>")


class WowheadSourceTests(SimpleTestCase):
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
