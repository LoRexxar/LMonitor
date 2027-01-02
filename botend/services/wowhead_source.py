"""Wowhead 正文的结构校验和脱敏回放，仅采集时使用。"""
import gzip
import hashlib
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment
from django.conf import settings

logger = logging.getLogger(__name__)
STRUCTURE = {
    "表格": "table", "单元格": "td,th", "列表": "ul,ol", "列表项": "li",
    "链接": "a[href]", "图片": "img[src]", "跨列": "[colspan]", "跨行": "[rowspan]", "折叠": "details",
}
RESIDUE = re.compile(r"\[/?(?:table|thead|tbody|tfoot|tr|td|th|ul|ol|li|url)(?:[ =][^\]]*)?\]", re.I)


def counts(root):
    return {key: len(root.select(selector)) for key, selector in STRUCTURE.items()}


def richer(fragment, other, *, missing_tail=False):
    """文字完全对应且结构严格增加才替换，禁止用少格的降级表覆盖原表。"""
    def prose(node):
        return "".join(node.get_text().split())
    if not missing_tail and (not prose(fragment) or prose(fragment) != prose(other)):
        return False
    before, after = counts(fragment), counts(other)
    lost = [key for key in before if before[key] > after[key]]
    if missing_tail and (lost or invalid(other)):
        raise ValueError("尾段与结构冲突，备用正文缺失或非法 " + "、".join(lost))
    if lost and any(after[k] > before[k] for k in ("表格", "列表", "列表项")):
        raise ValueError("正文结构冲突，无法同时保留 " + "、".join(lost))
    return missing_tail or (not lost and before != after and not invalid(other))


def adjacent_fallback(script):
    sibling = next((s for s in script.next_siblings
                    if not isinstance(s, Comment) and (getattr(s, "name", None) or str(s).strip())), None)
    return sibling if getattr(sibling, "name", None) == "noscript" else None


def prepare_body(soup, root):
    """仅把明确指向正文的外置调用纳入正文，忽略侧栏、导航与无关脚本。"""
    from .wowhead_bbcode_renderer import extract_wowhead_print_html_calls

    ids = {tag["id"] for tag in root.find_all(id=True)}
    if root.get("id"):
        ids.add(root["id"])
    for script in list(soup.find_all("script")):
        if any(parent is root for parent in script.parents):
            continue
        calls = extract_wowhead_print_html_calls(script.string or "")
        if not calls or not all(c["target_id"] and c["target_id"] in ids for c in calls):
            continue
        if any(c["target_id"] == root.get("id") for c in calls):
            target = soup.new_tag("div", id=root.attrs.pop("id"))
            for child in list(root.contents):
                target.append(child.extract())
            root.append(target)
        fallback = adjacent_fallback(script)
        root.append(script.extract())
        if fallback is not None:
            root.append(fallback.extract())


def check_markup(markup, fragment):
    """渲染器会自动容错，核实原本要求的正文结构确实落地。"""
    for name, selector in (("table", "table,div.wh-layout-table"), ("t[dh]", "td,th"), ("li", "li"),
                           ("url", "a[href]"), ("spoiler", "details")):
        required = len(re.findall(r"(?<!\\)\[" + name + r"(?=[\s=\]])", markup, re.I))
        if required and len(fragment.select(selector)) < required:
            raise ValueError(f"标记未完整渲染 {name}，预期至少 {required}")


def invalid(root):
    for tag in root.find_all(["tr", "td", "th", "thead", "tbody", "tfoot"]):
        parents = (("table", "thead", "tbody", "tfoot") if tag.name == "tr" else
                   ("tr",) if tag.name in ("td", "th") else ("table",))
        if tag.parent.name not in parents:
            return f"非法嵌套 {tag.parent.name} > {tag.name}"
    for table in root.find_all("table"):
        if not table.find(["td", "th"]):
            return "空表格"
    if root.select_one("a a, li > li, tr:empty, table > table, tr > table, thead > table, tbody > table, tr > a"):
        return "非法链接、列表嵌套或空行"
    if RESIDUE.search(root.get_text()):
        return "正文残留未解析的结构标签"
    return ""


def _compare_faction_icons(old, new):
    """仅在抓取比较副本中，把已知阵营图与同一位置的纯文字视为等价。"""
    from .article_image_service import _is_managed_article_image_url
    from .wowhead_tables import FACTIONS

    if not old.select_one("td > img.wh-inline-icon[src]"):
        return
    urls = {f"https://wow.zamimg.com/images/wow/icons/small/{key}.jpg": FACTIONS[key]
            for key in ("side_alliance", "side_horde")}
    managed = {hashlib.sha1(url.encode()).hexdigest()[:16] + ".jpg": label for url, label in urls.items()}

    def faction(image):
        src = image["src"]
        if _is_managed_article_image_url(src):
            path = urlsplit(src).path
            if re.fullmatch(r"/portal/articles/wowhead/[^/]+/[0-9a-f]{16}\.jpg", path):
                return managed.get(path.rsplit("/", 1)[1])
        return urls.get(src)

    def cells(root):
        for i, table in enumerate(root.find_all("table")):
            rows = (r for r in table.find_all("tr") if r.find_parent("table") is table)
            for j, row in enumerate(rows):
                for k, cell in enumerate(row.find_all(["td", "th"], recursive=False)):
                    yield (i, j, k), cell

    current = dict(cells(new))
    for position, cell in cells(old):
        if cell.name != "td" or cell.get_text(strip=True) or len(cell.find_all(True)) != 1:
            continue
        image = cell.select_one("img.wh-inline-icon[src]")
        label = faction(image) if image else None
        if not label:
            continue
        target = current.get(position)
        if target and target.name == "td":
            if not target.find(True) and target.get_text(strip=True) == label:
                image.replace_with(label)
                continue
            if any(faction(img) == label for img in target.select("img.wh-inline-icon[src]")):
                continue
        raise ValueError("原阵营图在同格缺少对应图标或文字")


def check_blocks(blocks, previous=None, *, fetching=False):
    from .article_image_service import wowhead_image_allowed

    def parse(items):
        return BeautifulSoup("".join(b.get("html", "") for b in items if b.get("type") == "html"), "html.parser")
    if not blocks:
        raise ValueError("未取得结构化正文")
    root = parse(blocks)
    if fetching:
        body = root.get_text(" ", strip=True)
        if len(body) < 20 or re.fullmatch(
                r"(?:(?:loading(?: (?:article|content|news))?|please wait|just a moment|checking your browser)[\s.…]*)+",
                body, re.I):
            raise ValueError("正文过短或仍是加载占位")
    reason = invalid(root)
    if reason:
        raise ValueError(reason)
    if previous:
        old = parse(previous)
        if fetching:
            # 仅校验副本。复用已知误吞闭标签、行直属伪链接的严格复原规则。
            from .wowhead_tables import _restore_cell_links
            _restore_cell_links(old)
            _compare_faction_icons(old, root)
            layouts = list(root.select("div.wh-layout-table"))
            for table in old.find_all("table"):
                if not layouts or table.find(["tr", "td", "th", "table"]):
                    continue
                # 旧的无行布局表需在新容器中找回同一个物品和说明。
                link = table.find("a", href=True)
                note = table.find(["i", "em"])
                if not link or not note or not note.get_text(strip=True):
                    continue
                ident = re.search(r"/item=(\d+)(?:/|$)", link["href"])
                if not ident:
                    continue
                for layout in layouts:
                    if (layout.find("a", href=re.compile(r"/item=" + ident[1] + r"(?:/|$)"))
                            and " ".join(note.stripped_strings) in " ".join(layout.stripped_strings)):
                        layouts.remove(layout)
                        table.unwrap()
                        break
        for image in old.select("img[src]"):
            if not wowhead_image_allowed(image["src"], include_managed=True):
                image.decompose()
        before, after = counts(old), counts(root)
        if fetching:
            # 可选模型预览缺失时保留原文入口，新增预览也不能抵消正文图片丢失。
            for node, metrics in ((old, before), (root, after)):
                previews = len(node.select("img.wh-model-preview[src] + a.wh-model-source[href]"))
                metrics["图片"] -= previews
                metrics["正文图片"] = len(node.select("img[src]:not(.wh-inline-icon)")) - previews
        if not invalid(old):
            before["表格行"] = len(old.find_all("tr"))
            after["表格行"] = len(root.find_all("tr"))
        if fetching:
            prior = " ".join(old.stripped_strings).strip()
            current = " ".join(root.stripped_strings).strip()
            if prior != current and prior.startswith(current):
                raise ValueError("正文尾部截断")
        for key, n in before.items():
            if after[key] < n:
                raise ValueError(f"{key}减少 {n} → {after[key]}")


def _body_metadata(body, entities, branch, soup):
    """采集时只保留正文引用的实体及媒体，不保留整页 Gatherer 或请求上下文。"""
    from .article_content_service import (_GATHERER_KINDS, _wowhead_screenshot_extensions_by_id,
                                          _wowhead_videos_by_id)

    kinds = {kind: str(code) for code, kind in _GATHERER_KINDS.items()}
    refs = set(re.findall(r"""(?<![\w-])([\w-]+)=["']?(\d+)\b""", body.lower()))
    rows = {}
    for kind, ident in sorted(refs):
        fields = entities.get((kind, ident))
        if not fields or kind not in kinds:
            continue
        entry = {key: fields[key] for key in ("name", "icon", "quality", "description", "url") if key in fields}
        if fields.get("thumbnail"):
            entry["thumbnailUrl"] = fields["thumbnail"]
        rows.setdefault(kinds[kind], {})[ident] = entry
    ids = {ident for key, ident in refs if key in ("id", "screenshot", "video")}
    videos = {}
    for ident, item in _wowhead_videos_by_id(soup).items():
        if ident in ids:
            videos[ident] = {k: item[k] for k in ("videoType", "videoId", "thumbnailScreenshot", "caption")
                             if isinstance(item.get(k), (str, int))}
    ids.update(str(video.get("thumbnailScreenshot")) for video in videos.values())
    for ident, ext in _wowhead_screenshot_extensions_by_id(soup).items():
        if ident in ids:
            rows.setdefault("91", {})[ident] = {"imageType": {"jpg": 2, "png": 3, "webp": 4}[ext]}
    return {"rows": rows, "videos": videos, "branch": branch}


def archive_body(root, url, *, entities, branch, soup):
    """只保存正文节点及解析出的标记字符串，固定 128 个槽，每槽压缩后最多 512 KiB。"""
    from .wowhead_bbcode_renderer import extract_wowhead_print_html_calls

    try:
        copy = BeautifulSoup(str(root), "html.parser")
        for tag in copy.select("style,form,input,textarea,iframe,object,embed,svg,wh-source,wh-context,meta,link"):
            tag.decompose()
        for comment in copy.find_all(string=lambda t: isinstance(t, Comment)):
            comment.extract()
        for script in copy.find_all("script"):
            calls = extract_wowhead_print_html_calls(script.string or "")
            if not calls:
                script.decompose()
            else:
                script.name = "wh-source"
                script.string = json.dumps(calls, ensure_ascii=False)
        for tag in copy.find_all(True):
            tag.attrs = {k: v for k, v in tag.attrs.items()
                         if k in ("id", "class", "href", "src", "rowspan", "colspan", "alt")}
        context = copy.new_tag("wh-context")
        context.string = json.dumps(_body_metadata(str(copy), entities, branch, soup), ensure_ascii=False)
        copy.append(context)
        body = str(copy)
        if len(body) > 2_000_000:
            return
        body = re.sub(r'(?i)((?:https?:)?/[^\s"<>?]*)\?[^\s"<>\]\\]+', r"\1", body)
        if re.search(r"(?i)cookie|authenticat|authorization|password|session|token[=:]|javascript:|(?:<|&lt;)script\b|[\w.+-]+@[\w.-]+\.", body):
            return
        packed = gzip.compress(body.encode(), compresslevel=3, mtime=0)
        if len(packed) > 512 * 1024:
            return
        folder = Path(settings.BASE_DIR) / ".cache" / "wowhead-source"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = hashlib.sha256(urlsplit(url).path.encode()).digest()[0] % 128
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
            out.write(packed)
        os.replace(out.name, folder / f"{key:03d}.html.gz")
    except Exception as exc:
        logger.warning("正文回放归档失败 %s", type(exc).__name__)


def replay_body(packed):
    """仅供离线解析，恢复正文参数，不恢复或运行任何站点脚本。"""
    soup = BeautifulSoup(gzip.decompress(packed).decode(), "html.parser")
    meta = soup.find("wh-context")
    if meta:
        context = json.loads(meta.get_text())
        title = {"forever": "[无限]", "classic": "[Classic]", "ptr": "[PTR]", "retail": "[Live]"}.get(context["branch"])
        if title:
            soup.insert(0, soup.new_tag("meta", property="og:title", content=title))
        # 只重建原解析器读取的数据参数。所有字符串均经 JSON 编码，禁止恢复原脚本。
        data = [f"WH.Gatherer.addData({int(code)},1,{json.dumps(rows)});" for code, rows in context["rows"].items()]
        data.extend(f"g_videos[{int(ident)}]={json.dumps(row)};" for ident, row in context["videos"].items())
        meta.name = "script"
        meta.string = "".join(data).replace("<", r"\u003c")
    for tag in soup.find_all("wh-source"):
        calls = json.loads(tag.get_text())
        tag.name = "script"
        tag.string = "".join("WH.markup.printHtml(" + json.dumps(c["markup"]).replace("<", r"\u003c")
                             + "," + json.dumps(c["target_id"]).replace("<", r"\u003c") + ");" for c in calls)
    return str(soup)
