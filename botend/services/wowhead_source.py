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
        for image in old.select("img[src]"):
            if not wowhead_image_allowed(image["src"], include_managed=True):
                image.decompose()
        before, after = counts(old), counts(root)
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


def archive_body(root, url):
    """只保存正文节点及解析出的标记字符串，固定 128 个槽，每槽压缩后最多 512 KiB。"""
    from .wowhead_bbcode_renderer import extract_wowhead_print_html_calls

    try:
        copy = BeautifulSoup(str(root), "html.parser")
        for tag in copy.select("style,form,input,textarea,iframe,object,embed,svg,wh-source,meta,link"):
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
    for tag in soup.find_all("wh-source"):
        calls = json.loads(tag.get_text())
        tag.name = "script"
        tag.string = "".join("WH.markup.printHtml(" + json.dumps(c["markup"]).replace("<", r"\u003c")
                             + "," + json.dumps(c["target_id"]).replace("<", r"\u003c") + ");" for c in calls)
    return str(soup)
