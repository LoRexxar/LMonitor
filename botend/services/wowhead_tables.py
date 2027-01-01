"""按可验证的结构恢复 Wowhead 文章表格及括注，保留单元格内容和实体。"""
import re

from bs4 import BeautifulSoup, NavigableString, Tag


_TABLE_ANOMALY = re.compile(
    r"<tr>[^<]+<td\b|</td>[^<]+</tr>|<table>\s*<div class=\"quote-box\"|"
    r"</t[dh]>\s*(?:<tr\b|[\[\]]\s*</tr>)|\[/t[dhr]\]|\[/url\]|wh-unsupported-token|"
    r"(?:<t(?:able|head|body|foot|r)\b[^>]*>|</t(?:r|d|h)>)[^<]*<br\b|<tr\b[^>]*>\s*<a\b", re.I,
)
FACTIONS = {"side_alliance": "联盟", "side_联盟": "联盟", "side_horde": "部落", "side_部落": "部落"}
TABLE_SYMBOLS = {
    **{f"[{prefix}={key}]": name for key, name in FACTIONS.items()
       for prefix in ("icon name", "图标 名称", "图标名称")},
    '[span class="fa fa-check"]': "✓",
    '[span class="fa fa-check fa-color-purple"]': "✓",
    '[span class=icon-alliance]': "联盟", '[span class=联盟图标]': "联盟",
    '[span class=icon-horde]': "部落", '[span class=部落图标]': "部落",
    '[span class=icon-部落]': "部落", '[span class=icon-联盟]': "联盟",
    '[span class="点状圆圈图标 颜色为红色"]': "🔴",
    '[span class="fa fa-times"]': "×",
    **{f'[span class="fa fa-dot-circle-o fa-color-{color}"]': symbol
       for color, symbol in (("green", "🟢"), ("gold", "🟡"), ("red", "🔴"))},
}


_STRUCTURE_BREAKS = re.compile(
    r"(<(?:table|thead|tbody|tfoot|tr)>|</(?:thead|tbody|tfoot|tr|td|th)>)"
    r"((?:\s*<br\s*/?>)+)(?=\s*</?(?:thead|tbody|tfoot|tr|td|th|table)\b)", re.I,
)
_EMPTY_LINK_ROW = re.compile(
    r'<tr><a href="https://www\.wowhead\.com/(?:[\w-]+/)*news/([a-zA-Z0-9_-]+)">td</a>\[/td\]</tr>'
)


def repair_wowhead_table_html(value, *, base_url="", branch="", entities=None):
    """旧成品与新渲染共用。仅解析带异常特征的表格片段。"""
    # 长篇职业改动常有数百个提示卡。局部处理已确定边界，避免为孤立残片解析整篇。
    if "<table" in value and "<br" in value:
        value = _STRUCTURE_BREAKS.sub(lambda m: m[1] + re.sub(r"<br\s*/?>", "", m[2], flags=re.I), value)
    if ">td</a>[/td]" in value:
        value = _EMPTY_LINK_ROW.sub(r"<tr><td>(\1)</td></tr>", value)
    if ">/b</a>" in value:
        pos = value.index(">/b</a>")
        start, end = value.rfind("<strong>", 0, pos), value.find("</strong>", pos)
        if start >= 0 and end > pos and "</strong>" not in value[start:pos] and "<strong>" not in value[pos:end]:
            part = BeautifulSoup(value[start:end + 9], "html.parser")
            if _restore_cell_links(part):
                value = value[:start] + str(part) + value[end + 9:]
    if not (("<table" in value and _TABLE_ANOMALY.search(value)) or ">/b</a>" in value
            or ("wh-unsupported-token" in value and ("inline=true]" in value or "内联=是]" in value))
            or (">b</a>" in value and "[/b]" in value)):
        return value
    soup = BeautifulSoup(value, "html.parser")
    return str(soup) if repair_wowhead_tables(soup, base_url=base_url, branch=branch, entities=entities) else value


_ENTITY_NAMES = {
    "zone": "区域", "currency": "货币", "title": "头衔", "money": "金钱",
    "item": "物品", "spell": "法术", "quest": "任务", "npc": "NPC",
    "achievement": "成就", "faction": "阵营",
}
_TOKEN_KIND = {**{v: k for k, v in _ENTITY_NAMES.items()},
               "地区": "zone", "地图": "zone", "称号": "title", "技能": "spell", "金额": "money"}


def _restore_entity(token, raw, names, base_url, branch, entities):
    from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode

    match = re.fullmatch(r"\[([a-zA-Z一-龥]+)=([0-9]{1,20})(?: (?:amount|数量)=([0-9]{1,20}))?\]", raw)
    if not match or token.name != "span" or token.find_parent(["pre", "code"]) or token.find("a"):
        return False
    kind, ident = _TOKEN_KIND.get(match[1], match[1].lower()), match[2]
    if match[3] and kind != "currency":
        return False
    if kind == "money":
        html = render_wowhead_bbcode(f"[money={ident}]")
        token.replace_with(BeautifulSoup(html, "html.parser").span)
        return True
    if kind not in _ENTITY_NAMES or not re.fullmatch(r"[1-9][0-9]{0,17}", ident):
        return False

    # 只用同分支同编号的已有名称。缺名时保留编号，不请求外部数据。
    path = re.match(r"https?://(?:www\.)?wowhead\.com/(ptr|ptr-2|beta|classic|tbc|cata|mop-classic|forever)/", base_url or "")
    prefix = path[1] + "/" if path else ("ptr/" if branch == "ptr" else "")
    href = f"https://www.wowhead.com/{prefix}{kind}={ident}"
    name = ((entities or {}).get((kind, ident)) or {}).get("name")
    name = name or names.get(href) or f"{_ENTITY_NAMES[kind]} {ident}"
    if match[3]:
        token.insert_before(f"{match[3]} × ")
    if token.find_parent("a"):
        token.replace_with(name)
    else:
        html = render_wowhead_bbcode(f"[{kind}={ident}]", entities={(kind, ident): {"url": href, "name": name}})
        token.replace_with(BeautifulSoup(html, "html.parser").a)
    return True


def _restore_quest_note(link):
    # 两条完整记录之间残留的任务说明只原位展示，不把它分给任一任务。
    table = link.parent
    before, after = link.previous_sibling, link.next_sibling
    if not (isinstance(before, str) and isinstance(after, str)
            and before.strip() in ("Starts with", "起始于")
            and re.fullmatch(r"\s*(?:in|位于)\s*\[/td\]\[/tr\]", after)
            and after.next_sibling and after.next_sibling.name == "tr"
            and link.find_previous_sibling("tr") and not table.select_one("[colspan], [rowspan], table")):
        return False
    widths = {len(row.find_all(["td", "th"], recursive=False)) for row in table.find_all("tr", recursive=False)}
    if len(widths) != 1 or not next(iter(widths)):
        return False
    row = Tag(name="tr")
    cell = Tag(name="td", attrs={"colspan": str(widths.pop())})
    row.append(cell)
    before.insert_before(row)
    cell.append(before.extract())
    cell.append(" ")
    cell.append(link.extract())
    cell.append(after.split("[/td]")[0])
    after.extract()
    return True


def _restore_zone_icon(link):
    from botend.services.site_image_assets import published_image_url

    zone = re.fullmatch(r"https://www\.wowhead\.com/(?:[\w-]+/)?zone=(\d+)/?", link["href"])
    icon = re.fullmatch(r"\[(?:icon name|图标 名称)=([a-zA-Z0-9_-]{1,100}) "
                        r"(?:size=large inline=true|尺寸=大 内联=是)\]", link.string or "")
    if not zone or not icon or not link.select_one("span.wh-unsupported-token"):
        return False
    label = f"区域 {zone[1]}"
    src = published_image_url(f"https://wow.zamimg.com/images/wow/icons/large/{icon[1]}.jpg")
    if src:
        link.clear()
        link.append(Tag(name="img", attrs={"class": "wh-inline-icon", "src": src,
                                           "alt": label, "loading": "lazy"}))
    else:
        link.string = f" {label} "
    return True


def _restore_table_content(table):
    changed = False
    rows = table.find_all("tr", recursive=False)
    if not rows:
        # 只有物品链接和斜体说明的表实际是分行正文，保留原有换行。
        parts = [x for x in table.contents if isinstance(x, Tag) or str(x).strip()]
        if (re.fullmatch(r"(?:br )?a br (?:i|em)(?: br)?", " ".join(x.name or "text" for x in parts))
                and re.match(r"https://www\.wowhead\.com/(?:[\w-]+/)?item=\d+(?:/|$)", table.a.get("href", ""))):
            table.name = "div"
            return True
        return False
    quote = table.find("div", class_="quote-box", recursive=False)
    if quote and all(x.name == "br" or (not x.name and not x.strip()) for x in quote.previous_siblings):
        table.insert_before(quote.extract())
        changed = True
    if table.select_one("table, [rowspan], [colspan]"):
        return changed
    for row in rows:
        parts = [x for x in row.contents if isinstance(x, Tag) or str(x).strip()]
        if (len(parts) >= 3 and type(parts[0]) is NavigableString
                and all(x.name == "td" for x in parts[1:])
                and all(re.match(r"^[<>]?\d+(?:\.\d+)?%", x.get_text(strip=True)) for x in parts[1:3])):
            parts[0].wrap(Tag(name="td"))
            if "wh-percent-table" not in table.get("class", ()):
                table["class"] = [*table.get("class", ()), "wh-percent-table"]
            changed = True
        elif (len(rows) == 1 and len(parts) == 2 and parts[0].name == "td" and parts[0].find("br")
              and type(parts[1]) is NavigableString and re.search(r"\w+\s+\w+|[一-龥]{4}", parts[1])):
            parts[1].wrap(Tag(name="td"))
            changed = True
    return changed


def repair_wowhead_tables(soup, *, base_url="", branch="", entities=None):
    changed = _restore_cell_links(soup)
    for link in soup.select('a[href*="zone="]:has(> span.wh-unsupported-token)'):
        if _restore_zone_icon(link):
            changed = True
    for table in soup.find_all("table"):
        if _restore_table_content(table):
            changed = True
    # 浏览器会将行尾游离文字提到表前。只去掉末格紧邻的单个孤括号。
    for node in soup.find_all(string=re.compile(r"^\s*[\[\]]\s*$")):
        if (type(node) is NavigableString and node.parent.name == "tr" and node.next_sibling is None
                and node.previous_sibling and node.previous_sibling.name in ("td", "th")
                and node.find_parent("table")):
            node.replace_with(node.replace(node.strip(), ""))
            changed = True
    for link in soup.select("table > a[data-wh-entity=quest]"):
        if _restore_quest_note(link):
            changed = True
    for node in soup.find_all(string=re.compile(r"^\s*\[/t[dhr]\]\s*$")):
        tag = node.strip()[2:-1]
        if (node.parent.name in ("tr", "table", "tbody", "thead", "tfoot")
                and node.previous_sibling and node.previous_sibling.name == tag
                and (node.next_sibling is None or node.next_sibling.name == tag)):
            node.replace_with(node.replace(f"[/{tag}]", ""))
            changed = True
    tokens = soup.select("table .wh-unsupported-token")
    names = {}
    if tokens:
        for link in soup.find_all("a", href=True):
            match = re.match(r"(https://www\.wowhead\.com/(?:[\w-]+/)?[\w-]+=\d+)(?:/|$)", link["href"])
            if match and not link.find(class_="wh-unsupported-token"):
                names.setdefault(match[1], link.get_text(" ", strip=True))
    for token in tokens:
        raw = re.sub(r"^\[(?:span|跨度|跨距) ?类=", "[span class=", token.string or "")
        raw = raw.replace("侧边_", "side_").replace("fa-颜色-", "fa-color-")
        raw = re.sub(r"fa-color-绿(?:色)?", "fa-color-green", raw)
        raw = re.sub(r"fa-color-红(?:色)?", "fa-color-red", raw)
        if token.parent and raw in TABLE_SYMBOLS:
            token.replace_with(TABLE_SYMBOLS[raw])
            changed = True
        elif token.parent and _restore_entity(token, raw.strip(), names, base_url, branch, entities):
            changed = True
    for node in soup.find_all(string=_NOTE_START):
        if node.parent.name in ("td", "th") and _restore_note(node):
            changed = True
    # 单格后直接跟多行文字时，浏览器会把它们挪到表外。整体保留，不按换行猜列。
    for row in soup.select("tr:has(> br)"):
        cells = row.find_all("td", recursive=False)
        if len(cells) != 1 or cells[0].has_attr("colspan") or cells[0].has_attr("rowspan"):
            continue
        tail = list(cells[0].next_siblings)
        if (all(x.name in (None, "br") for x in tail)
                and any(not x.name and x.strip() for x in tail)
                and any(x.name == "br" for x in tail)):
            extra = Tag(name="td")
            row.append(extra)
            for child in tail:
                extra.append(child.extract())
            changed = True
    for br in soup.select("table > br, thead > br, tbody > br, tfoot > br, tr > br"):
        br.unwrap()
        changed = True
    for table in soup.find_all("table"):
        if _repair_nested_rows(table):
            changed = True
        if table.select_one("tr > a") and _restore_item_cells(table):
            changed = True
    return changed


_NOTE_START = re.compile(r"\[url=https://www\.wowhead\.com/(?:[\w-]+/)*news/")
_NOTE_END = re.compile(r"\](?:i|我|斜体)\[/url\](\s*)\[/i\]")
_BOLD_NOTE = re.compile(r"([^\[\]]+)\[/b\]([^\[\]]+)\]b\[/url\]")


def _restore_note(node):
    # 只替换同格括注的首尾残片，保留中间实体，不能将文字重新当 HTML 解析。
    prefix, content = _NOTE_START.split(node, 1)
    bold = _BOLD_NOTE.fullmatch(content)
    if bold:
        label = Tag(name="strong")
        label.string = bold[1]
        node.replace_with(prefix + "(", label, bold[2] + ")")
        return True
    for tail in node.next_siblings:
        if isinstance(tail, Tag):
            if tail.name not in ("a", "u", "b", "strong", "span", "br"):
                break
            continue
        if _NOTE_START.search(tail):
            break
        if _NOTE_END.search(tail):
            text, space, rest = _NOTE_END.split(tail, 1)
            note = Tag(name="em")
            note.append("(" + content)
            while node.next_sibling is not tail:
                note.append(node.next_sibling.extract())
            note.append(text + ")" + space)
            node.replace_with(prefix, note)
            tail.replace_with(rest)
            return True
    return False


def _restore_item_cells(table):
    if table.find("table") or table.find_parent("table") or table.select_one("[colspan], [rowspan]"):
        return False
    rows = table.find_all("tr")
    first = rows[0].find_all(recursive=False)
    if len(first) < 2 or not all(c.name in ("td", "th") for c in first):
        return False
    changed = False
    for row in rows[1:]:
        parts = [x for x in row.contents if isinstance(x, Tag) or str(x).strip()]
        if (len(parts) == len(first) and parts[0].name == "a"
                and all(c.name == "td" for c in parts[1:])
                and re.fullmatch(r"https://www\.wowhead\.com/(?:[\w-]+/)*item=\d+(?:/[^?#]*)?", parts[0].get("href", ""))):
            parts[0].wrap(Tag(name="td"))
            changed = True
    return changed


def _restore_cell_links(soup):
    """旧文中 [td](选项) 被误转为链接。须同时存在行直属伪链接和对应残留闭标签。"""
    changed = False
    for link in soup.find_all("a", href=True):
        name = link.string
        if name not in ("td", "th", "b", "/b") or set(link.attrs) != {"href"}:
            continue
        if name in ("td", "th") and (link.parent.name != "tr" or not link.find_parent("table")):
            continue
        match = re.fullmatch(r"https://www\.wowhead\.com/(?:[\w-]+/)*news/([a-zA-Z0-9_-]+)", link["href"])
        if not match:
            continue
        if name == "b":
            tail = link.next_sibling
            if isinstance(tail, str) and "[/b]" in tail:
                text, rest = tail.split("[/b]", 1)
                strong = Tag(name="strong")
                strong.string = f"({match[1]})" + text
                link.replace_with(strong)
                tail.replace_with(rest)
                changed = True
            continue
        if name == "/b":
            strong = link.parent
            if strong.name == "strong" and link.find_previous_sibling("a", class_="wowhead-entity-link"):
                for sibling in reversed(list(link.next_siblings)):
                    strong.insert_after(sibling.extract())
                strong.insert_after(f"({match[1]})")
                link.extract()
                changed = True
            continue
        end = f"[/{name}]"
        siblings = []
        for node in link.next_siblings:
            if isinstance(node, Tag):
                if node.name not in ("a", "br", "span", "strong", "em", "i", "b"):
                    break
            elif str(node).rstrip().endswith(end):
                text, space = str(node).rsplit(end, 1)
                cell = Tag(name=str(name))
                link.replace_with(cell)
                cell.append(f"({match[1]})")
                for child in siblings:
                    cell.append(child.extract())
                cell.append(text)
                node.replace_with(space)
                changed = True
                break
            siblings.append(node)
    return changed


def _repair_nested_rows(table):
    """每格误开一行、每行只闭合一次时，叶行结束当前行，其兄弟开始下一行。"""
    def children(node):
        return [child for child in node.contents if isinstance(child, Tag) or str(child).strip()]

    roots = children(table)
    if len(roots) != 1 or table.find_parent("table") or table.find("table"):
        return False
    head = roots[0] if roots[0].name == "thead" else None
    if head:
        roots = children(head)
    if len(roots) != 1 or roots[0].name != "tr" or not roots[0].find("tr", recursive=False):
        return False

    # 只接受单一链条。分叉时第一个子行必须是叶子，第二个是下一行的起点。
    rows = []
    row = roots[0]
    while row is not None:
        cells = []
        following = None
        while True:
            parts = children(row)
            if (row.attrs or not 1 <= len(parts) <= 3 or parts[0].name not in ("td", "th")
                    or any(part.name != "tr" for part in parts[1:])):
                return False
            cell = parts[0]
            if (cell.has_attr("rowspan") or cell.has_attr("colspan") or cell.find("tr")
                    or (cell.name == "th" and (rows or cells))):
                return False
            cells.append(cell)
            if len(parts) == 1:
                break
            if following is not None:
                return False
            if len(parts) == 3:
                following = parts[2]
            row = parts[1]
        if len(cells) < 2 or (rows and len(cells) != len(rows[0])):
            return False
        rows.append(cells)
        row = following
    if len(rows) < 2:
        return False

    # 旧归一化曾把整棵树移入表头。只移原节点，保留空格、空单元及链接属性。
    roots[0].extract()
    body = Tag(name="tbody") if head else table
    if head:
        table.append(body)
    for index, cells in enumerate(rows):
        row = Tag(name="tr")
        header = not index and (head or cells[0].name == "th")
        (head if head and not index else body).append(row)
        for cell in cells:
            if header:
                cell.name = "th"
                cell["scope"] = "col"
            row.append(cell.extract())
    return True
