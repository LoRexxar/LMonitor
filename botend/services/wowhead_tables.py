"""按可验证的结构恢复 Wowhead 文章表格及括注，保留单元格内容和实体。"""
import re

from bs4 import BeautifulSoup, Tag


_TABLE_ANOMALY = re.compile(
    r"</t[dh]>\s*<tr\b|\[/t[dh]\]|\[/url\]|wh-unsupported-token|"
    r"(?:<t(?:able|head|body|foot|r)\b[^>]*>|</t(?:r|d|h)>)[^<]*<br\b|<tr\b[^>]*>\s*<a\b", re.I,
)
FACTIONS = {"side_alliance": "联盟", "side_联盟": "联盟", "side_horde": "部落", "side_部落": "部落"}
TABLE_SYMBOLS = {
    **{f"[{prefix}={key}]": name for key, name in FACTIONS.items()
       for prefix in ("icon name", "图标 名称", "图标名称")},
    '[span class="fa fa-check"]': "✓",
    '[span class="fa fa-times"]': "×",
    **{f'[span class="fa fa-dot-circle-o fa-color-{color}"]': symbol
       for color, symbol in (("green", "🟢"), ("gold", "🟡"), ("red", "🔴"))},
}


def repair_wowhead_table_html(value):
    """旧成品与新渲染共用。仅解析带异常特征的表格片段。"""
    if not (("<table" in value and _TABLE_ANOMALY.search(value)) or ">/b</a>" in value
            or (">b</a>" in value and "[/b]" in value)):
        return value
    soup = BeautifulSoup(value, "html.parser")
    return str(soup) if repair_wowhead_tables(soup) else value


def repair_wowhead_tables(soup):
    changed = _restore_cell_links(soup)
    for token in soup.select("table .wh-unsupported-token"):
        raw = (token.string or "").replace("[span 类=", "[span class=").replace("[跨度 类=", "[span class=")
        if token.parent and raw in TABLE_SYMBOLS:
            token.replace_with(TABLE_SYMBOLS[raw])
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
