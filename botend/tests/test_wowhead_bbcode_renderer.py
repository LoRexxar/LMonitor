from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.test import SimpleTestCase

from botend.services.article_content_service import (
    blocks_to_plain_text,
    extract_structured_article,
    normalize_wowhead_html_fragment,
)
from botend.services.wowhead_bbcode_renderer import extract_wowhead_print_html_calls, render_wowhead_bbcode


class WowheadBBCodeRendererTests(SimpleTestCase):
    def test_extra_row_openers_preserve_cells_before_heading_promotion(self):
        markup = ("[table][tr][td]级别[/td][tr][td]物品[/td][/tr]"
                  "[tr][td]1[/td][tr][td][item=42][/td][/tr]"
                  "[tr][td]2[/td][tr][td][/td][/tr][/table]")
        html = render_wowhead_bbcode(markup)
        self.assertNotIn("<tr><td>级别</td><tr>", html)
        table = BeautifulSoup(normalize_wowhead_html_fragment(html), "html.parser").table
        self.assertEqual([c.text for c in table.select("thead th")], ["级别", "物品"])
        self.assertEqual(len(table.select("tbody td")), 4)
        self.assertEqual(table.select_one("tbody a")["data-wh-id"], "42")
        self.assertEqual(table.select("tbody td")[-1].text, "")

    def test_saved_and_fallback_nested_tables_repair_without_rewriting_article(self):
        from botend.services import article_presentation as service

        old = ('<table><thead><tr><th>甲</th><tr><td>乙</td><tr><td>丙</td></tr>'
               '<tr><td>1</td><tr><td> </td><tr><td><a href="/x">A &amp; B</a></td>'
               '</tr></tr></tr></tr></tr></table>')
        doc = {key: [{"type": "html", "html": old}] for key in ("content_blocks", "content_blocks_cn")}
        article = SimpleNamespace(source="wowhead", finalized_document=doc)
        ready = service.read_presentation(article)
        for blocks in ready.values():
            table = BeautifulSoup(blocks[0]["html"], "html.parser").table
            self.assertEqual([c.text for c in table.select("thead th")], ["甲", "乙", "丙"])
            self.assertEqual([c.text for c in table.select("tbody td")], ["1", " ", "A & B"])
            self.assertEqual(table.a["href"], "/x")
        self.assertEqual(doc["content_blocks"][0]["html"], old)
        article.finalized_document = None
        with patch.object(service, "_BODY_FIELDS", ()), patch.object(service, "_base_body", return_value=doc):
            self.assertEqual(service.read_presentation(article), ready)
        article.finalized_document = ready
        with patch("botend.services.wowhead_tables.BeautifulSoup", side_effect=AssertionError):
            self.assertIs(service.read_presentation(article), ready)

    def test_table_tokens_take_precedence_over_parentheses(self):
        markup = ("[table][tr][td](3) X[/td][td][详情](/news/42)[/td][/tr][/table](备注)"
                  "[item=42](奖励)[b]说明[/b](附注)")
        soup = BeautifulSoup(render_wowhead_bbcode(markup), "html.parser")
        self.assertEqual([c.text for c in soup.select("td")], ["(3) X", "详情"])
        self.assertEqual(soup.td.find_next_sibling().a["href"], "https://www.wowhead.com/news/42")
        self.assertEqual(len(soup.select("a")), 2)
        self.assertIn("(备注)", soup.text)
        self.assertIn("(奖励)说明(附注)", soup.text)

    def test_restore_only_correlated_direct_cell_links(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        bad = '<a href="https://www.wowhead.com/forever/news/3">td</a>'
        html = ('<table><tr><td>' + bad + '</td>' + bad + ' X <strong>Y</strong>[/td]'
                '<a href="https://www.wowhead.com/news/and">td</a>[/td]</tr></table>')
        fixed = repair_wowhead_table_html(html)
        soup = BeautifulSoup(fixed, "html.parser")
        self.assertEqual([x.text for x in soup.select("tr > td")], ["td", "(3) X Y", "(and)"])
        self.assertEqual(len(soup.select("a")), 1)
        self.assertEqual(repair_wowhead_table_html(fixed), fixed)
        for value in (html.replace("[/td]", ""), html.replace("www.wowhead.com", "example.org")):
            self.assertEqual(repair_wowhead_table_html(value), value)

    def test_structural_breaks_and_leading_item_link(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        html = ('<table><br/><tr><td>物品</td><td>备注</td></tr><br/>'
                '<tr><a href="https://www.wowhead.com/item=12/foo">物品</a><td>A<br/>B</td></tr>'
                '<tr><a href="/other">其他</a><td>未证</td></tr></table>')
        soup = BeautifulSoup(repair_wowhead_table_html(html), "html.parser")
        self.assertEqual(len(soup.select("tr > td > a")), 1)
        self.assertEqual(soup.select_one("tr > a").text, "其他")
        self.assertEqual(len(soup.select("td br")), 1)
        self.assertFalse(soup.select("table > br"))
        tail = "<table><tr><td>A</td>B<br/>C<br/></tr></table>"
        self.assertIn("<td>B<br/>C<br/></td>", repair_wowhead_table_html(tail))

    def test_notes_and_known_symbols_preserve_entities(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        rendered = render_wowhead_bbcode("[i](见[spell=123])[/i] [icon name=side_horde]")
        self.assertIn('data-wh-id="123"', rendered)
        self.assertIn("部落", rendered)
        self.assertEqual(render_wowhead_bbcode("[b](Left) 说明[/b](Potency)"),
                         "<strong>(Left) 说明</strong>(Potency)")
        html = ('<table><tr><td rowspan="2">[url=https://www.wowhead.com/news/见'
                '<a href="/q">任务</a>]我[/url] [/i]</td>'
                '<td><span class="wh-unsupported-token">[图标名称=side_alliance]</span>'
                '<span class="wh-unsupported-token">[未知]</span></td></tr></table>')
        fixed = repair_wowhead_table_html(html)
        self.assertIn('<em>(见<a href="/q">任务</a>) </em>', fixed)
        self.assertIn('rowspan="2"', fixed)
        self.assertIn("联盟", fixed)
        self.assertIn("[未知]", fixed)
        self.assertEqual(fixed, repair_wowhead_table_html(fixed))
        self.assertEqual(repair_wowhead_table_html('<a href="https://www.wowhead.com/news/Left">b</a>甲[/b]'),
                         "<strong>(Left)甲</strong>")

    def test_stored_tokens_use_local_names_branch_and_copper_only(self):
        from botend.services.article_presentation import read_presentation

        def token(value):
            return f'<span class="wh-unsupported-token">[{value}]</span>'

        html = ('<table><tr><td><a href="https://www.wowhead.com/forever/zone=42/foo">甲地</a>'
                + token("区域=42") + token("currency=10") + token("金钱=10002")
                + '<a href="/keep">' + token("称号=9") + '</a>'
                + token("zone=oops") + token("未知=123") + '</td></tr></table>')
        doc = {"content_blocks": [{"type": "html", "html": html}]}
        article = SimpleNamespace(source="wowhead", url="https://www.wowhead.com/forever/news/x",
                                  finalized_document=doc)
        with patch("botend.services.article_presentation._base_body", side_effect=AssertionError):
            result = read_presentation(article)
            with patch("botend.services.wowhead_tables.BeautifulSoup", side_effect=AssertionError):
                self.assertEqual(read_presentation(article), result)
        soup = BeautifulSoup(result["content_blocks"][0]["html"], "html.parser")
        self.assertEqual(soup.select_one('[data-wh-entity="zone"]').text, "甲地")
        self.assertEqual(soup.select_one('[data-wh-entity="currency"]')["href"],
                         "https://www.wowhead.com/forever/currency=10")
        self.assertEqual(soup.select_one(".wh-money").text, "1金 2铜")
        self.assertEqual(soup.select_one('[href="/keep"]').text, "头衔 9")
        self.assertFalse(soup.select("a a"))
        self.assertIn("[zone=oops][未知=123]", soup.text)
        article.url = "https://www.wowhead.com/ptr/news/x"
        ptr = read_presentation(article)["content_blocks"][0]["html"]
        self.assertIn("/ptr/zone=42", ptr)
        self.assertIn("区域 42", ptr)

    def test_currency_counts_and_orphan_quest_note(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        row = '<tr><td>A</td>[/td]<td>B</td></tr>'
        html = ('<table>' + row + '[/tr]' + row +
                '<br/>起始于<a data-wh-entity="quest" href="/quest=1">任务甲</a>位于 [/td][/tr]' + row +
                '<tr><td><span class="wh-unsupported-token">[货币=3316 数量=250]</span></td>'
                '<td><span class="wh-unsupported-token">[跨距类="fa fa-dot-circle-o fa-颜色-绿"]</span>'
                '</td>[/td]</tr></table>')
        fixed = repair_wowhead_table_html(html)
        soup = BeautifulSoup(fixed, "html.parser")
        self.assertEqual(soup.select_one('td[colspan="2"]').text.strip(), "起始于 任务甲位于")
        self.assertIn("250 × 货币 3316", soup.text)
        self.assertIn("🟢", soup.text)
        self.assertNotIn("[/", soup.text)
        self.assertEqual(fixed, repair_wowhead_table_html(fixed))
        self.assertIn("250 × ", render_wowhead_bbcode("[currency=3316 amount=250]"))

    def test_only_single_stray_bracket_after_last_table_cell(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        keep = ('<tr><td>[正文]</td>ytu</tr><tr><td>[</td>]<td>]</td></tr>'
                '<tr><td>空</td>[]</tr><tr><td>说明</td> [注]</tr>')
        outside = '<p>[说明]</p><tr><td>表外</td>[</tr>'
        html = '<table><tr><td>甲</td>[</tr><tr><th>乙</th> ] </tr>' + keep + '</table>' + outside
        fixed = repair_wowhead_table_html(html)
        self.assertEqual(fixed, html.replace('甲</td>[', '甲</td>').replace('乙</th> ] ', '乙</th>  '))
        self.assertEqual(repair_wowhead_table_html(fixed), fixed)

    def test_unwrapped_percentage_labels_and_unsplit_tail(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        rows = "<tr>火法<td>5%</td><td>&lt;5%（多目标）</td></tr><tr>未知<td>A</td><td>B</td></tr>"
        fixed = repair_wowhead_table_html("<table>" + rows + "</table>")
        self.assertIn("<td>火法</td><td>5%</td>", fixed)
        self.assertIn("<tr>未知<td>A</td>", fixed)
        original = "<table><tr><td>甲<br/>乙</td>冰霜法师防护战士</tr></table>"
        self.assertIn("<td>冰霜法师防护战士</td>", repair_wowhead_table_html(original))
        unknown = original.replace("冰霜法师防护战士", "ytu")
        self.assertEqual(repair_wowhead_table_html(unknown), unknown)

    def test_table_quote_and_item_description_retain_links_and_lines(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        quote = '<div class="quote-box"><a href="/a"><img src="/img"/></a><br/>图</div>'
        html = '<table><br/>' + quote + '<br/><tr><td>甲</td></tr></table>'
        self.assertEqual(repair_wowhead_table_html(html), quote + '<table><tr><td>甲</td></tr></table>')
        markup = '[table][br][url=https://www.wowhead.com/item=42]甲[/url][br][i]说明[/i][br][/table]'
        self.assertIn('甲</a><br/><em>说明</em>', render_wowhead_bbcode(markup))
        item = '<table><br/><a href="https://www.wowhead.com/item=42">甲</a><br/><i>乙</i><br/></table>'
        self.assertEqual(repair_wowhead_table_html(item), item.replace("table", "div"))

    def test_linked_zone_icon_uses_published_asset_or_text(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        html = ('<a href="https://www.wowhead.com/zone=42/"><span class="wh-unsupported-token">'
                '[图标 名称=test_icon 尺寸=大 内联=是]</span></a>')
        with patch("botend.services.site_image_assets.published_image_url", return_value=""):
            self.assertIn("> 区域 42 </a>", repair_wowhead_table_html(html))
        with patch("botend.services.site_image_assets.published_image_url", return_value="/local.jpg"):
            self.assertIn('src="/local.jpg"', repair_wowhead_table_html(html))
            other = html.replace("test_icon", "../other")
            self.assertEqual(repair_wowhead_table_html(other), other)

    def test_skip_valid_nested_spanning_or_ambiguous_rows(self):
        from botend.services.wowhead_tables import repair_wowhead_table_html

        for rows in ("<tr><td><table><tr><td>A</td></tr></table></td></tr>",
                     "<tr><td>A</td><tr><td>B</td></tr></tr>",
                     "<tr><td>A</td><tr><td>B</td></tr><tr><td>C</td></tr></tr>",
                     '<tr><td colspan="2">A</td><tr><td>B</td></tr>'
                     '<tr><td>C</td><tr><td>D</td></tr></tr></tr>'):
            html = "<table>" + rows + "</table>"
            self.assertEqual(repair_wowhead_table_html(html), html)

    def test_renders_currency_entities_and_tweet_without_wrapper_noise(self):
        markup = ('[/div][/toggler][/li][div][p]Cost: [money=400000], [money=123456], [money=0].[/p]'
                  '[zone=1377] [decor=16036 card] [bluetweet id=2124387242693349501]'
                  '[spell=1328807 tooltip=true] [item=42 tooltip] [spell=16 card]'
                  '[item=43 tooltip=no] [money=-1][/div]')
        soup = BeautifulSoup(render_wowhead_bbcode(markup), "html.parser")
        money = soup.select(".wh-money")
        self.assertEqual([(node["data-copper"], node.get_text(" ", strip=True)) for node in money],
                         [("400000", "40金"), ("123456", "12金 34银 56铜"), ("0", "0铜")])
        self.assertEqual(soup.select_one(".wh-gold").text, "40金")
        self.assertEqual(soup.select_one(".wh-silver").text, "34银")
        self.assertEqual(soup.select_one(".wh-copper").text, "56铜")
        self.assertEqual(soup.select_one('a[data-wh-entity="zone"]')["href"], "https://www.wowhead.com/zone=1377")
        self.assertEqual(soup.select_one('a[data-wh-entity="decor"]')["href"], "https://www.wowhead.com/decor=16036")
        tweet = soup.select_one(".wh-external-embed a")
        self.assertEqual(tweet["href"], "https://x.com/i/status/2124387242693349501")
        self.assertEqual(tweet["rel"], ["noreferrer"])
        self.assertEqual([link["data-wh-id"] for link in soup.select('[data-wh-inline-tooltip="true"]')],
                         ["1328807", "42", "16"])
        self.assertEqual(soup.select_one("div > p").text, "Cost: 40金, 12金 34银 56铜, 0铜.")
        self.assertIn("[money=-1]", soup.text)
        self.assertNotIn("[/", soup.text)

    def test_normalizes_stored_ad_wrappers_paragraphs_and_table_headers(self):
        raw = ('<div id="news-post-54496" data-insert-ads="1"><br>Intro <strong>lead</strong><br>continuation.'
               '<br> <br>Next line [/toggler].<br><h3 data-zaf-slot="slot">Effect</h3>'
               '<span class="wh-unsupported-token">[money=123456]</span>'
               '<span class="wh-unsupported-token">[decor=16036 card]</span>'
               '<span class="wh-unsupported-token">[/li]</span>'
               '<table data-units-dynamic="1"><tr><td>Fabled Stat</td><td>Effect</td></tr>'
               '<tr><td>Chronosurge</td><td>Increase Haste</td></tr></table>'
               '<table id="linked"><tr><td><a href="/spell=1328807">Chronosurge</a></td></tr>'
               '<tr><td>Haste</td></tr></table><pre>[/div]</pre></div>')
        normalized = normalize_wowhead_html_fragment(raw)
        soup = BeautifulSoup(normalized, "html.parser")
        self.assertEqual(normalize_wowhead_html_fragment(normalized), normalized)
        self.assertFalse(soup.select("[data-insert-ads], [data-zaf-slot], [data-units-dynamic], .wh-unsupported-token"))
        first, second, metadata = soup.select("div > p")
        self.assertEqual(first.get_text(" ", strip=True), "Intro lead continuation.")
        self.assertEqual(len(first.select("br")), 1)
        self.assertEqual(second.text.strip(), "Next line .")
        self.assertIsNotNone(metadata.select_one(".wh-money"))
        self.assertIsNotNone(metadata.select_one('a[data-wh-entity="decor"]'))
        self.assertEqual([header.text for header in soup.select("thead th")], ["Fabled Stat", "Effect"])
        self.assertEqual(soup.select_one("tbody td").text, "Chronosurge")
        self.assertIsNone(soup.select_one("#linked thead"))
        self.assertEqual(soup.pre.text, "[/div]")

    def test_decodes_display_escapes_without_touching_code_or_urls(self):
        continuation = "\\ \\"
        code = r"\[x\] " + continuation + " "
        source = (
            r"\[(839.552% of Spell Power) * 4\]" + "\n"
            + f"Flametongue Weapon. {continuation}\n"
            + rf"Keep a \ fragment in prose. [code]{code}[/code]"
            + r"[url=https://www.wowhead.com/path?q=%5Bx%5D]Spell[/url]"
        )
        soup = BeautifulSoup(render_wowhead_bbcode(source), "html.parser")
        self.assertIn("[(839.552% of Spell Power) * 4]", soup.get_text())
        self.assertNotIn("Flametongue Weapon. \\", soup.get_text())
        self.assertIn(r"Keep a \ fragment", soup.get_text())
        self.assertEqual(soup.code.get_text(), code)
        self.assertEqual(soup.a["href"], "https://www.wowhead.com/path?q=%5Bx%5D")

    def test_normalizes_stored_datamining_tools_diff_and_list_like_new_articles(self):
        classes = {"mage": "Mage", "paladin": "Paladin", "rogue": "Rogue", "shaman": "Shaman", "warlock": "Warlock"}
        tool_tables = "".join(
            f'<table><tr><th>Class Tools</th><td><a href="/ptr-2/talent-calc/{key}/spec">Talents</a></td></tr></table>'
            for key in classes
        )
        body = (
            tool_tables
            + '<p id="controlled">Deals damage to <del><br/>nearby enemies. Damage reduced beyond 5 targets.<br/>Frost:<br/></del> '
            '<ins><br/>5 nearby enemies.<br/>Frost:<br/></ins>60% of the direct damage.</p>'
            '<ul id="effects">Effect #1 <li>Effect #2 Apply Aura: Dummy</li></ul>'
            '<ol id="loose">Valid prose <b>must remain.</b><li>Normal item</li></ol>'
            '<h5>Affected Spells</h5><table><tr><td><a href="/spell=445736">Blackened Soul</a></td></tr></table>'
            '<p id="formula">' + r'\[(839.552% of Spell Power) * 4\]' + '</p>'
            '<p id="continuation">' + 'Flametongue Weapon. \\ \\' + '</p>'
            '<p id="breaks">One<br/> <br/><br/>Two</p><pre>' + r'\[code\]' + '</pre>'
        )
        normalized = normalize_wowhead_html_fragment(body)
        newly_extracted, = extract_structured_article(f'<div class="news-post-content">{body}</div>',
                                                    source='wowhead', base_url='https://www.wowhead.com/')
        for result in (normalized, newly_extracted['html']):
            soup = BeautifulSoup(result, 'html.parser')
            self.assertEqual({tag['data-class-key']: tag.text for tag in soup.select('h2.wh-class-heading')}, classes)
            self.assertEqual(len(soup.select('h2.wh-class-heading + table.wh-class-tools')), 5)
            run = soup.select_one('#controlled')
            self.assertEqual(len(run.find_all('br', recursive=False)), 3)
            self.assertEqual(run.get_text().count('Frost:'), 1)
            self.assertEqual(run.find('del').text, 'nearby enemies. Damage reduced beyond 5 targets.')
            self.assertEqual(run.ins.text, '5 nearby enemies.')
            self.assertNotIn('Effect #1', soup.select_one('#effects').text)
            self.assertEqual([item.text for item in soup.select('#loose > li')], ['Valid prose must remain.', 'Normal item'])
            self.assertEqual(soup.select_one('.wh-inline-entity-table').text, 'Blackened Soul')
            self.assertEqual(soup.select_one('#formula').text, '[(839.552% of Spell Power) * 4]')
            self.assertEqual(soup.select_one('#continuation').text.strip(), 'Flametongue Weapon.')
            self.assertEqual(len(soup.select('#breaks br')), 2)
            self.assertEqual(soup.pre.text, r'\[code\]')
        self.assertEqual(normalize_wowhead_html_fragment(normalized), normalized)

    def test_malformed_url_does_not_break_other_source_rendering(self):
        rendered = render_wowhead_bbcode('[url=/news/1]visible[/url][img]https://[invalid[/img][url=/news/2]safe[/url]', base_url='https://www.wowhead.com/')
        self.assertIn('visible', rendered)
        self.assertIn('href="https://www.wowhead.com/news/2"', rendered)
        self.assertNotIn('src="https://[invalid', rendered)

    def test_extracts_javascript_string_without_executing_script(self):
        script = r'''WH.markup.printHtml("Hello \"quoted\" text\r\n[item=42 tooltip]", "target-id", {"uid":1});'''

        calls = extract_wowhead_print_html_calls(script)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["target_id"], "target-id")
        self.assertEqual(calls[0]["markup"], 'Hello "quoted" text\r\n[item=42 tooltip]')

    def test_renders_nested_layout_entities_and_safe_attributes(self):
        markup = (
            "[db=live][db=ptr]Intro\r\n\r\n"
            "[center][table][tr][td colspan=2 valign=top][center]"
            "[item=271884 tooltip][/center][/td][/tr]"
            "[tr][td valign=top][spell=1289744 tempname=\"Potion Spell\"][/td]"
            "[td][npc=268228][/td][/tr][/table][/center]"
        )
        rendered = render_wowhead_bbcode(
            markup,
            base_url="https://www.wowhead.com/news/382192",
            entities={
                ("item", "271884"): {"name": "Health Potion", "icon": "inv_health"},
                ("npc", "268228"): {"name": "Jan'sari the Watchful", "url": "/npc=268228/jansari-the-watchful"},
            },
        )
        soup = BeautifulSoup(rendered, "html.parser")

        self.assertEqual(soup.find("td")["colspan"], "2")
        self.assertIn("vertical-align: top", soup.find("td")["style"])
        self.assertEqual(len(soup.select(".wh-center")), 2)
        self.assertIn("Health Potion", soup.get_text(" ", strip=True))
        self.assertIn("Potion Spell", soup.get_text(" ", strip=True))
        self.assertIn("Jan'sari the Watchful", soup.get_text(" ", strip=True))
        self.assertEqual(soup.select_one('[data-wh-entity="item"]')["data-wh-id"], "271884")
        self.assertEqual(len(soup.select("td .wowhead-item-card")), 1)
        self.assertNotIn("[db=", rendered)

    def test_preserves_unknown_wrapper_content_and_blocks_executable_urls(self):
        rendered = render_wowhead_bbcode(
            '[future-widget mode="x"]Visible [b]body[/b][/future-widget] '
            '[url=javascript:alert(1)]unsafe[/url] [url=/news/2]safe[/url] '
            '[url]https://www.wowhead.com/news/3[/url]',
            base_url="https://www.wowhead.com/news/1",
        )

        self.assertIn("Visible", rendered)
        self.assertIn("<strong>body</strong>", rendered)
        self.assertNotIn("future-widget", rendered)
        self.assertIn("unsafe", rendered)
        self.assertNotIn("javascript:", rendered)
        self.assertIn('href="https://www.wowhead.com/news/2"', rendered)
        self.assertIn('href="https://www.wowhead.com/news/3"', rendered)

    def test_renders_standard_image_bbcode_and_rejects_unsafe_source(self):
        rendered = render_wowhead_bbcode(
            '[img]/uploads/a.png[/img][img]javascript:alert(1)[/img]',
            base_url="https://www.wowhead.com/news/1",
        )

        self.assertIn('src="https://www.wowhead.com/uploads/a.png"', rendered)
        self.assertNotIn("javascript:", rendered)
        self.assertNotIn("[/img]", rendered)

    def test_renders_markdown_links_and_decodes_html_entities_in_text(self):
        rendered = render_wowhead_bbcode(
            "[收割](https://www.wowhead.com/spell=1226019) &nbsp;，"
            "[危险](javascript:alert(1))",
            base_url="https://www.wowhead.com/news/382254",
        )

        self.assertIn('href="https://www.wowhead.com/spell=1226019"', rendered)
        self.assertIn(">收割</a>", rendered)
        self.assertIn("\xa0，", rendered)
        self.assertNotIn("&amp;nbsp;", rendered)
        self.assertIn("危险", rendered)
        self.assertNotIn("javascript:", rendered)

    def test_renders_del_with_attributes_inside_literal_formula_brackets(self):
        rendered = render_wowhead_bbcode(
            r"Damage: \\[(percentOfAttackPower_format, [del copy=true]241.5%[/del][ins]220%[/ins]) * 0.75]",
            base_url="https://www.wowhead.com/news/382254",
        )

        self.assertIn("<del>241.5%</del><ins>220%</ins>", rendered)
        self.assertNotIn("[del copy=true]", rendered)
        self.assertIn("[(percentOfAttackPower_format, ", rendered)
        self.assertNotIn("\\[", rendered)

    def test_renders_safe_html_wrapper_as_html_instead_of_escaped_text(self):
        rendered = render_wowhead_bbcode(
            '[html]<table><tr><th colspan="4">Class Tools</th></tr>'
            '<tr><th>Blood</th><td><a href="/ptr/talent-calc/death-knight/blood">Talents</a></td></tr>'
            '</table>[/html]',
            base_url="https://www.wowhead.com/news/382254",
        )
        soup = BeautifulSoup(rendered, "html.parser")

        self.assertIsNotNone(soup.find("table"))
        self.assertEqual(soup.find("th")["colspan"], "4")
        self.assertEqual(soup.find("a")["href"], "https://www.wowhead.com/ptr/talent-calc/death-knight/blood")
        self.assertNotIn("&lt;table&gt;", rendered)

    def test_html_wrapper_removes_executable_behavior_without_dropping_structure(self):
        rendered = render_wowhead_bbcode(
            '[html]<table onclick="alert(1)"><tr><td>Visible</td></tr></table>'
            '<script>alert(2)</script><a href="javascript:alert(3)" srcdoc="bad">Unsafe link</a>[/html]',
            base_url="https://www.wowhead.com/news/382254",
        )
        soup = BeautifulSoup(rendered, "html.parser")

        self.assertEqual(soup.find("td").get_text(strip=True), "Visible")
        self.assertIsNone(soup.find("script"))
        self.assertNotIn("onclick", soup.find("table").attrs)
        self.assertNotIn("href", soup.find("a").attrs)
        self.assertNotIn("srcdoc", soup.find("a").attrs)

    def test_keeps_screenshot_in_original_article_position(self):
        rendered = render_wowhead_bbcode(
            'Before screenshot.\r\n[screenshot id=1290351 width=800 alt="Raid map"][/screenshot]\r\nAfter screenshot.',
            base_url="https://www.wowhead.com/news/382066",
            screenshot_extensions={"1290351": "png"},
        )

        self.assertLess(rendered.index("Before screenshot."), rendered.index("wowhead-screenshot"))
        self.assertLess(rendered.index("wowhead-screenshot"), rendered.index("After screenshot."))
        self.assertIn("1290351.png", rendered)

    def test_renders_youtube_token_as_privacy_enhanced_embed(self):
        rendered = render_wowhead_bbcode(
            "[center][youtube=CMEYax4Yba0 width=800][/center]",
            base_url="https://www.wowhead.com/news/382422",
        )
        soup = BeautifulSoup(rendered, "html.parser")
        iframe = soup.find("iframe")

        self.assertIsNotNone(iframe)
        self.assertEqual(iframe["src"], "https://www.youtube-nocookie.com/embed/CMEYax4Yba0")
        self.assertEqual(iframe["title"], "YouTube video player")
        self.assertEqual(iframe["loading"], "lazy")
        self.assertIn("allowfullscreen", iframe.attrs)
        self.assertNotIn("wh-unsupported-token", rendered)

        repaired = normalize_wowhead_html_fragment(
            '<div class="wh-center"><span class="wh-unsupported-token">'
            '<span class="wh-unsupported-token">[youtube=CMEYax4Yba0 width=800]</span>'
            '</span></div>'
        )
        repaired_soup = BeautifulSoup(repaired, "html.parser")
        repaired_iframe = repaired_soup.find("iframe")
        self.assertEqual(repaired_iframe["src"], "https://www.youtube-nocookie.com/embed/CMEYax4Yba0")
        self.assertIsNotNone(repaired_soup.select_one(".wh-center .wowhead-youtube"))
        self.assertNotIn("wh-unsupported-token", repaired)

    def test_article_extraction_uses_short_authoritative_print_html(self):
        source = r'''
        <div class="news-post-content text">
          <div id="short-target"></div>
          <script>WH.markup.printHtml("[b]Short[/b]", "short-target", {});</script>
          <noscript>Different and much longer fallback body that must not override BBCode.</noscript>
        </div>
        '''

        blocks = extract_structured_article(source, base_url="https://www.wowhead.com/news/1", source="wowhead")

        self.assertIn("<strong>Short</strong>", blocks[0]["html"])
        self.assertNotIn("Different and much longer", blocks[0]["html"])

    def test_article_extraction_handles_multiple_calls_with_independent_targets(self):
        source = r'''
        <div class="news-post-content text">
          <div id="first"></div><div id="second"></div>
          <script>WH.markup.printHtml("First body", "first", {}); WH.markup.printHtml("Second body", "second", {});</script>
          <noscript>Fallback text</noscript>
        </div>
        '''

        blocks = extract_structured_article(source, base_url="https://www.wowhead.com/news/1", source="wowhead")
        html_result = blocks[0]["html"]

        self.assertEqual(html_result.count("First body"), 1)
        self.assertEqual(html_result.count("Second body"), 1)
        self.assertNotIn("Fallback text", html_result)

    def test_article_extraction_uses_print_html_as_authoritative_body(self):
        source = r'''
        <script>WH.Gatherer.addData(3, 2, {"271884":{"name_enus":"Health Potion","icon":"inv_health"}});</script>
        <div class="news-post-content text">
          <div id="article-target"></div>
          <script>WH.markup.printHtml("Intro.\r\n\r\n[center][table][tr][td colspan=2 valign=top][item=271884 tooltip][\/td][\/tr][\/table][\/center]\r\nAfter table.", "article-target", {"uid":382192});</script>
          <noscript>Intro.<br><br><table><br><tr><td></td></tr><br></table><br>After table.</noscript>
        </div>
        '''

        blocks = extract_structured_article(source, base_url="https://www.wowhead.com/news/382192",
                                            source="wowhead", materialize_tooltips=False)
        html_result = blocks[0]["html"]

        self.assertEqual(html_result.count("Intro."), 1)
        self.assertEqual(html_result.count("After table."), 1)
        self.assertIn('colspan="2"', html_result)
        self.assertIn('data-wh-entity="item"', html_result)
        soup = BeautifulSoup(html_result, "html.parser")
        self.assertFalse(soup.find("table").find_all("br", recursive=False))
        self.assertFalse(soup.find("ul") and soup.find("ul").find_all("br", recursive=False))
        self.assertNotIn("<noscript", html_result)
        self.assertIn("After table.", blocks_to_plain_text(blocks))

    def test_article_extraction_renders_decor_card_grids_tabs_and_cta_buttons(self):
        from unittest.mock import patch
        from botend.services.article_content_service import html_block_translation_segments
        from botend.services.article_image_service import upload_article_html_images

        source = r'''
        <script>
        WH.Gatherer.addData(201, 1, {
          "30748": {"id": 30748, "name_enus": "Fractalite Pentagonal Boulder", "quality": 2, "thumbnailUrl": "https://wow.zamimg.com/images/wow/fileId/ptr2/139/8394635.webp"},
          "32647": {"id": 32647, "name_enus": "Kirin Tor Arcane Brazier", "quality": 3, "thumbnailUrl": "https://wow.zamimg.com/images/wow/fileId/ptr2/139/8394636.webp"},
          "32563": {"id": 32563, "name_enus": "Nazjatar Coral Arch", "quality": 2, "thumbnailUrl": "https://wow.zamimg.com/images/wow/fileId/ptr2/139/8394637.webp"}
        });
        WH.Gatherer.addData(100, 1, {
          "30608": {"name": "Neighborhood Endeavors Guide", "url": "/guide/housing/neighborhood-endeavors", "category": 523}
        });
        </script>
        <div class="news-post-content text">
          <div id="news-post-384231"></div>
          <script>WH.markup.printHtml("[db=live]Intro.\r\n[center][cta-button guide=30608 icon=achievement_zone_azurespan]Neighborhood Endeavors Guide[\/cta-button][\/center]\r\n[grid type=card]\r\n[decor=30748 card]\r\n[\/grid]\r\n[tabs name=\"Rewards\"]\r\n[tab name=\"Kirin Tor\"]\r\n[grid type=card]\r\n[decor=32647 card]\r\n[\/grid]\r\n[\/tab]\r\n[tab name=\"Naga\"]\r\n[grid type=card]\r\n[decor=32563 card]\r\n[\/grid]\r\n[\/tab]\r\n[\/tabs]", "news-post-384231", {});</script>
          <noscript>Intro.</noscript>
        </div>
        '''

        blocks = extract_structured_article(source, base_url="https://www.wowhead.com/news/384231",
                                            source="wowhead", materialize_tooltips=False)
        html_result = blocks[0]["html"]
        soup = BeautifulSoup(html_result, "html.parser")

        cta = soup.select_one("a.wh-cta-button")
        self.assertIsNotNone(cta)
        self.assertEqual(cta["href"], "https://www.wowhead.com/guide/housing/neighborhood-endeavors")
        self.assertEqual(cta.get_text(" ", strip=True), "Neighborhood Endeavors Guide")
        self.assertIn("achievement_zone_azurespan.jpg", cta.find("img")["src"])

        self.assertEqual([h.get_text(strip=True) for h in soup.select(".wh-tabs .wh-tab-title")],
                         ["Kirin Tor", "Naga"])
        grids = soup.select(".wh-card-grid")
        self.assertEqual(len(grids), 3)
        for grid in grids:
            self.assertFalse(grid.find_all("br", recursive=False))
        cards = soup.select("a.wowhead-decor-card")
        self.assertEqual([(c["data-wh-id"], c["href"], c.select_one(".wh-card-name").text) for c in cards], [
            ("30748", "https://www.wowhead.com/decor=30748", "Fractalite Pentagonal Boulder"),
            ("32647", "https://www.wowhead.com/decor=32647", "Kirin Tor Arcane Brazier"),
            ("32563", "https://www.wowhead.com/decor=32563", "Nazjatar Coral Arch"),
        ])
        self.assertEqual([c.find("img")["src"] for c in cards], [
            "https://wow.zamimg.com/images/wow/fileId/ptr2/139/8394635.webp",
            "https://wow.zamimg.com/images/wow/fileId/ptr2/139/8394636.webp",
            "https://wow.zamimg.com/images/wow/fileId/ptr2/139/8394637.webp",
        ])

        _, segments = html_block_translation_segments(html_result)
        segment_sources = [seg.source for seg in segments]
        for expected in ("Fractalite Pentagonal Boulder", "Kirin Tor", "Kirin Tor Arcane Brazier",
                         "Naga", "Nazjatar Coral Arch"):
            self.assertIn(expected, segment_sources)

        with patch(
            "botend.services.article_image_service.download_and_upload_article_image",
            side_effect=lambda url, **kw: "https://oss.wowdaily.cn/portal/articles/wowhead/" + url.rsplit("/", 1)[-1],
        ):
            uploaded = upload_article_html_images(
                html_result + '<a class="article-image-link" href="https://wow.zamimg.com/a.png"><img src="https://wow.zamimg.com/a.png"/></a>',
                article_url="https://www.wowhead.com/news/384231",
                source="wowhead",
            )
        uploaded_soup = BeautifulSoup(uploaded, "html.parser")
        self.assertEqual(
            uploaded_soup.select_one('a.wowhead-decor-card[data-wh-id="30748"]')["href"],
            "https://www.wowhead.com/decor=30748",
        )
        self.assertEqual(
            uploaded_soup.select_one('a.wowhead-decor-card[data-wh-id="30748"] img')["src"],
            "https://oss.wowdaily.cn/portal/articles/wowhead/8394635.webp",
        )
        self.assertEqual(
            uploaded_soup.select_one("a.wh-cta-button")["href"],
            "https://www.wowhead.com/guide/housing/neighborhood-endeavors",
        )
        self.assertEqual(
            uploaded_soup.select_one("a.article-image-link")["href"],
            "https://oss.wowdaily.cn/portal/articles/wowhead/a.png",
        )

    def test_renders_video_previews_box_hr_reddit_entity_urls_and_mount_pet_cards(self):
        from botend.services.article_content_service import number_fact_mismatch

        source = r'''
        <script>
        var _ = g_videos;
        _[449788]={"id":449788,"videoType":2,"videoId":"red-arcane-torrent","caption":"Red Arcane Torrent","thumbnailScreenshot":1312905};
        _[449789]={"id":449789,"videoType":1,"videoId":"CMEYax4Yba0","caption":"YouTube Demo"};
        WH.Gatherer.addData(91, 1, {"1312905":{"id":1312905,"imageType":2,"width":1600,"height":900}});
        WH.Gatherer.addData(1, 1, {"276418":{"name_enus":"Grump"}});
        WH.Gatherer.addData(3, 1, {"286635":{"name_enus":"Primal Stegodon","icon":"8415319"}});
        WH.Gatherer.addData(168, 1, {"3164":{"spellId":1320803}});
        WH.Gatherer.addData(173, 1, {"3164":{"description":"Spiky mount.","itemId":286635}});
        WH.Gatherer.addData(174, 1, {"276418":{"description":"Mighty pet."}});
        </script>
        <div class="news-post-content text">
          <div id="news-post-384314"></div>
          <script>WH.markup.printHtml("[db=ptr2][center][box][ul][li][b]2-Set[/b] - [url=spell=1322202]2-Set Bonus[/url][/li] - [li][b]4-Set[/b] - Bonus[/li] - [/ul][/box][/center][hr][center][video=embed id=449788 width=800][video=embed id=449789][mount=3164 card][battle-pet=276418 card][achievement=64662 tooltip][reddit=https://www.reddit.com/r/classicwow/comments/1ykot5w/test/][/center]", "news-post-384314", {});</script>
          <noscript>Fallback.</noscript>
        </div>
        '''
        blocks = extract_structured_article(
            source,
            base_url="https://www.wowhead.com/news/test-article-384314",
            source="wowhead",
            materialize_tooltips=False,
        )
        soup = BeautifulSoup(blocks[0]["html"], "html.parser")

        self.assertFalse(soup.select(".wh-unsupported-token"))
        self.assertIsNotNone(soup.select_one(".wh-box"))
        self.assertIsNotNone(soup.select_one("hr.wh-hr"))
        self.assertEqual([li.get_text(" ", strip=True) for li in soup.select(".wh-box li")], [
            "2-Set - 2-Set Bonus",
            "4-Set - Bonus",
        ])
        self.assertEqual(
            soup.select_one('a[href="https://www.wowhead.com/spell=1322202"]').text,
            "2-Set Bonus",
        )
        fig = soup.select_one("figure.wowhead-video-preview")
        self.assertIsNotNone(fig)
        self.assertEqual(fig.find("img")["src"], "https://wow.zamimg.com/uploads/screenshots/normal/1312905.jpg")
        self.assertEqual(fig.select_one(".wh-video-caption").text, "Red Arcane Torrent")
        self.assertEqual(
            soup.select_one(".wowhead-youtube iframe")["src"],
            "https://www.youtube-nocookie.com/embed/CMEYax4Yba0",
        )
        mount_card = soup.select_one('.wh-inline-tooltip-card[data-wh-entity="mount"][data-wh-id="3164"]')
        self.assertIsNotNone(mount_card)
        self.assertIn("Primal Stegodon", mount_card.get_text())
        self.assertIn("Spiky mount.", mount_card.get_text())
        pet_card = soup.select_one('.wh-inline-tooltip-card[data-wh-entity="battle-pet"][data-wh-id="276418"]')
        self.assertIsNotNone(pet_card)
        self.assertIn("Grump", pet_card.get_text())
        self.assertIn("Mighty pet.", pet_card.get_text())
        self.assertIsNotNone(soup.select_one('a.wowhead-achievement-card[data-wh-inline-tooltip="true"][data-wh-id="64662"]'))
        reddit = soup.select_one(".wh-external-embed a")
        self.assertEqual(reddit["href"], "https://www.reddit.com/r/classicwow/comments/1ykot5w/test/")
        self.assertIsNone(number_fact_mismatch("2 pieces: Delve Bonus", "2件：地下宝库加成"))

    def test_inline_tooltips_support_forever_branch_achievements_and_proxy(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.test import override_settings

        source = r'''
        <div class="news-post-content text">
          <div id="news-post-384328"></div>
          <script>WH.markup.printHtml("[db=classicplus][center][item=18329 tooltip][achievement=64662 tooltip][/center]", "news-post-384328", {});</script>
          <noscript>Fallback.</noscript>
        </div>
        '''

        def fake_get(url, **kwargs):
            if "/forever/tooltip/item/18329" in url:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "name": "Arcanum of Rapidity",
                        "icon": "inv_misc_gem_02",
                        "tooltip": "<table><tr><td>Binds when picked up</td><th>Head</th></tr><tr><td>+1% Haste</td></tr></table>",
                    },
                )
            if "/forever/tooltip/achievement/64662" in url:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "name": "Amaze! Amaze! Amaze!",
                        "icon": "inv_babycavegiantcrystal_yellow",
                        "tooltip": "<table><tr><td>10 Points</td></tr></table>",
                    },
                )
            return SimpleNamespace(status_code=404, json=lambda: {"error": "not found"})

        fake_req = SimpleNamespace(
            s=SimpleNamespace(proxies={"https": "http://127.0.0.1:7890"}),
            current_task=None,
        )
        with TemporaryDirectory() as folder, override_settings(
            WOWHEAD_INLINE_TOOLTIP_CACHE_PATH=Path(folder) / "cache.json"
        ), patch("requests.get", side_effect=fake_get) as mock_get:
            blocks = extract_structured_article(
                source,
                base_url="https://www.wowhead.com/forever/news/test-384328",
                source="wowhead",
                materialize_tooltips=True,
                req=fake_req,
            )
        soup = BeautifulSoup(blocks[0]["html"], "html.parser")
        cards = soup.select(".wh-inline-tooltip-card")
        self.assertEqual(len(cards), 2)
        item_lines = cards[0].select_one(".wh-inline-tooltip-body").get_text("\n")
        self.assertIn("Binds when picked up\nHead", item_lines)
        self.assertIn("+1% Haste", item_lines)
        self.assertIn("10 Points", cards[1].select_one(".wh-inline-tooltip-body").get_text())
        self.assertTrue(all(call.kwargs.get("proxies") == {"https": "http://127.0.0.1:7890"} for call in mock_get.call_args_list))
