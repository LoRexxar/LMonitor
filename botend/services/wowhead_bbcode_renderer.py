"""Render the safe, structural subset of Wowhead ``WH.markup`` BBCode.

Wowhead article pages keep their authoritative rich-text source in
``WH.markup.printHtml(...)`` calls.  This module reads (but never executes) those
calls, parses the BBCode into a small tolerant tree, and renders semantic HTML.
Unknown wrappers keep their visible children; unknown leaf tokens remain visible
as escaped source text so content is never silently discarded.
"""

from __future__ import annotations

import html
import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from botend.services.wowhead_tables import FACTIONS, TABLE_SYMBOLS, repair_wowhead_table_html


_MAX_MARKUP_LENGTH = 2_000_000
_MAX_TOKENS = 50_000
_MAX_DEPTH = 128

_CONTAINER_TAGS = {
    "b", "bold", "i", "italic", "u", "s", "strike", "del", "ins",
    "center", "left", "right", "quote", "box", "code", "pre", "url", "color",
    "size", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
    "ul", "ol", "list", "li", "html", "span", "h1", "h2", "h3", "h4", "h5", "h6",
    "cta-button",
}
_WRAPPER_ONLY_TAGS = {
    "div", "p", "toggler", "tab", "tabs", "pad", "spoiler", "pin", "item-list",
    "markup", "section", "aside", "card", "grid", "row", "col", "tooltip",
    "large", "small",
}
ENTITY_TAGS = {
    "item", "item-set", "spell", "npc", "object", "quest", "achievement", "currency", "faction",
    "zone", "decor", "title", "pet", "battle-pet", "mount", "outfit", "transmog-set", "enchant",
}
_VOID_TAGS = ENTITY_TAGS | {
    "screenshot", "img", "br", "hr", "db", "icon", "model", "modelviewer", "video", "youtube", "money", "bluetweet", "reddit",
}
_KNOWN_TAGS = _VOID_TAGS | _CONTAINER_TAGS | _WRAPPER_ONLY_TAGS
WOWHEAD_CLOSING_TAG = re.compile(r"\[/\s*(?:" + "|".join(sorted(_KNOWN_TAGS)) + r")\s*\]", re.I)
INLINE_BBCODE = re.compile(
    r"\[/?(?:del|ins|strike|s|span|icon|model(?:viewer)?|video|youtube|money|bluetweet|hr|reddit|"
    + "|".join(sorted(ENTITY_TAGS)) + r")(?=[\s=\]])", re.I,
)
_STRUCTURAL_CONTEXTS = {"center", "table", "thead", "tbody", "tfoot", "tr", "ul", "ol", "list", "grid", "tabs"}
_LINE_END_ESCAPE = re.compile(r"(?<!\S)\\(?:[ \t]+\\)*[ \t]*(?=\r?$)", re.M)


def clean_wowhead_text_escapes(text: str, *, block_end: bool = True) -> str:
    """清理 Wowhead 显示用转义符，保留行内反斜杠。"""
    text = re.sub(r"\\+([\[\]])", r"\1", text)
    return _LINE_END_ESCAPE.sub(lambda match: "" if block_end or match.end() != len(text) else match[0], text)


@dataclass
class BBNode:
    kind: str
    text: str = ""
    name: str = ""
    value: str = ""
    attrs: Dict[str, str] = field(default_factory=dict)
    flags: set = field(default_factory=set)
    children: List["BBNode"] = field(default_factory=list)
    raw: str = ""


def extract_wowhead_print_html_calls(script_text: str) -> List[Dict[str, str]]:
    """Extract string arguments from ``WH.markup.printHtml`` without evaluating JS."""
    calls = []
    source = script_text or ""
    needle = "WH.markup.printHtml"
    cursor = 0
    while True:
        start = source.find(needle, cursor)
        if start < 0:
            break
        pos = start + len(needle)
        while pos < len(source) and source[pos].isspace():
            pos += 1
        if pos >= len(source) or source[pos] != "(":
            cursor = pos
            continue
        pos += 1
        while pos < len(source) and source[pos].isspace():
            pos += 1
        markup, pos = _scan_js_string(source, pos)
        if markup is None:
            cursor = max(pos, start + len(needle))
            continue
        target_id = ""
        while pos < len(source) and source[pos].isspace():
            pos += 1
        if pos < len(source) and source[pos] == ",":
            pos += 1
            while pos < len(source) and source[pos].isspace():
                pos += 1
            target_id, next_pos = _scan_js_string(source, pos)
            if target_id is not None:
                pos = next_pos
            else:
                target_id = ""
        # 截断的调用即使第一参数已读完也不代表正文取得完整。
        if len(markup) <= _MAX_MARKUP_LENGTH and _call_ends(source, pos):
            calls.append({"markup": markup, "target_id": target_id or ""})
        cursor = max(pos, start + len(needle))
    return calls


def _call_ends(source, pos):
    depth = 1
    while pos < len(source):
        char = source[pos]
        if char in ("'", '"'):
            _, pos = _scan_js_string(source, pos)
            continue
        if char == ";":
            return False
        if char == "(":
            depth += 1
        if char == ")":
            depth -= 1
            if not depth:
                return True
        pos += 1
    return False


def _scan_js_string(source: str, pos: int) -> Tuple[Optional[str], int]:
    if pos >= len(source) or source[pos] not in {'"', "'"}:
        return None, pos + 1
    quote = source[pos]
    pos += 1
    raw = []
    while pos < len(source):
        char = source[pos]
        if char == quote:
            return _decode_js_string("".join(raw), quote), pos + 1
        if char == "\\" and pos + 1 < len(source):
            raw.append(char)
            raw.append(source[pos + 1])
            pos += 2
            continue
        raw.append(char)
        pos += 1
    return None, pos


def _decode_js_string(raw: str, quote: str) -> str:
    """Decode JSON-compatible JS escapes while preserving Unicode verbatim."""
    escaped = raw
    if quote == "'":
        escaped = escaped.replace('"', '\\"').replace("\\'", "'")
    try:
        return json.loads('"{}"'.format(escaped))
    except (ValueError, TypeError):
        replacements = {r"\/": "/", r"\r": "\r", r"\n": "\n", r"\t": "\t", r"\"": '"', r"\\": "\\"}
        for old, new in replacements.items():
            escaped = escaped.replace(old, new)
        return escaped


def _cell_row_openers(source):
    """同表每格都开 tr、每组只闭合一次时，只有首格是真正的行首。"""
    ignored = set()
    tables = []
    for token in re.finditer(r"(?<!\\)\[(/?)(table|tr|td|th)(?:\s[^\[\]]*)?\]", source, re.I):
        closing, name = token[1], token[2].lower()
        if name == "table":
            if not closing:
                tables.append([[]])
            elif tables:
                groups = tables.pop()
                if not groups[-1]:
                    groups.pop()
                if (len(groups) > 1 and len(groups[0]) > 1
                        and all(len(group) == len(groups[0]) and all(count == 1 for _, count in group)
                                for group in groups)):
                    for group in groups:
                        ignored.update(pos for pos, _ in group[1:])
            continue
        if not tables:
            continue
        groups = tables[-1]
        if name == "tr" and closing:
            groups.append([])
        elif not closing and name == "tr":
            groups[-1].append([token.start(), 0])
        elif not closing and groups[-1]:
            groups[-1][-1][1] += 1
    return ignored


def parse_wowhead_bbcode(markup: str) -> BBNode:
    root = BBNode(kind="root")
    stack = [root]
    token_count = 0
    cursor = 0
    pending_image = None
    source = (markup or "")[:_MAX_MARKUP_LENGTH]
    redundant_rows = _cell_row_openers(source)
    for match in re.finditer(r"(?<!\\)\[([^\[\]\r\n]{1,2048})\]", source):
        if token_count >= _MAX_TOKENS:
            break
        raw = match.group(0)
        body = match.group(1).strip()
        if match.start() > cursor:
            text = source[cursor:match.start()]
            # Images never own the rest of the article. Only an explicit
            # [img]URL[/img] pair consumes the intervening text as its source.
            if body.lower() == "/img" and pending_image is not None:
                pending_image.attrs["src"] = text.strip()
            else:
                stack[-1].children.append(BBNode(kind="text", text=text))
        pending_image = None
        cursor = match.end()
        token_count += 1
        if match.start() in redundant_rows:
            continue
        if body.startswith("/"):
            name = body[1:].strip().lower()
            closed = False
            for index in range(len(stack) - 1, 0, -1):
                if stack[index].name == "table" and name in ("tr", "td", "th", "thead", "tbody", "tfoot"):
                    break
                if stack[index].name == name:
                    del stack[index:]
                    closed = True
                    break
            if not closed and name not in _KNOWN_TAGS:
                stack[-1].children.append(BBNode(kind="text", text=raw))
            continue
        node = _parse_open_tag(body, raw)
        if node is None:
            stack[-1].children.append(BBNode(kind="text", text=raw))
            continue
        if node.name in ("tr", "td", "th", "thead", "tbody", "tfoot"):
            # 限制在最近的表内，内表的行首不能闭合外表的单元格。
            for index in range(len(stack) - 1, 0, -1):
                if stack[index].name == "table":
                    keep = {"tr", "thead", "tbody", "tfoot"} if node.name in ("td", "th") else (
                        {"thead", "tbody", "tfoot"} if node.name == "tr" else set())
                    while len(stack) > index + 1 and stack[-1].name not in keep:
                        stack.pop()
                    break
        stack[-1].children.append(node)
        if node.name == "img" and "src" not in node.attrs:
            pending_image = node
        # All non-void tags may be wrappers.  The renderer decides whether the
        # wrapper itself is supported; unknown wrappers still retain children.
        if node.name not in _VOID_TAGS and len(stack) < _MAX_DEPTH:
            stack.append(node)
    if cursor < len(source):
        stack[-1].children.append(BBNode(kind="text", text=source[cursor:]))
    return root


def _parse_open_tag(body: str, raw: str) -> Optional[BBNode]:
    if body.endswith("/") and re.match(r"^model(?:viewer)?(?:\s|/)", body, re.I):
        body = body[:-1].rstrip()
    match = re.match(r"^([A-Za-z][\w-]*)(?:=([^\s]+))?(?:\s+(.*))?$", body, re.S)
    if not match:
        return None
    name = match.group(1).lower()
    value = _strip_quotes(match.group(2) or "")
    attrs = {}
    flags = set()
    tail = match.group(3) or ""
    if tail:
        try:
            parts = shlex.split(tail, posix=True)
        except ValueError:
            parts = tail.split()
        for part in parts[:64]:
            if "=" in part:
                key, attr_value = part.split("=", 1)
                key = key.lower()
                if re.match(r"^[a-z][\w-]*$", key) and key not in attrs:
                    attrs[key] = _strip_quotes(attr_value)[:4096]
            elif re.match(r"^[A-Za-z][\w-]*$", part):
                flags.add(part.lower())
    return BBNode(kind="tag", name=name, value=value, attrs=attrs, flags=flags, raw=raw)


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def render_wowhead_bbcode(
    markup: str,
    *,
    base_url: str = "https://www.wowhead.com/",
    entities: Optional[Dict[Tuple[str, str], Dict[str, str]]] = None,
    screenshot_extensions: Optional[Dict[str, str]] = None,
    videos: Optional[Dict[str, Dict[str, str]]] = None,
    model_branch: str = "",
) -> str:
    root = parse_wowhead_bbcode(_normalize_markdown_links(markup or "", base_url))
    channels = set(re.findall(r"\[db=([\w-]+)\]", markup or "", re.I))
    channel = next(iter(channels)).lower() if channels else (
        "live" if model_branch in ("", "retail") else model_branch)
    if re.search(r"/(?:classic|forever|ptr|ptr-2|beta|tbc|wotlk|cata|mop-classic)/", base_url or "") and not channels:
        channel = ""
    context = {
        "model_channel": channel,
        "model_ambiguous": len(channels) > 1,
        "base_url": base_url,
        "entities": entities or {},
        "screenshot_extensions": screenshot_extensions or {},
        "videos": videos or {},
    }
    return repair_wowhead_table_html(_render_children(root, context, [], block_end=True),
                                    base_url=base_url, entities=entities)


def _render_children(node, context, ancestors, *, block_end):
    children = node.children
    return "".join(
        _render_node(child, context, ancestors, block_end=(
            children[index + 1].name in _STRUCTURAL_CONTEXTS | {"br", "li", "td", "th"}
            if index + 1 < len(children) else block_end
        ))
        for index, child in enumerate(children)
    )


def _render_node(node: BBNode, context: dict, ancestors: List[str], *, block_end: bool) -> str:
    if node.kind == "text":
        if ancestors and ancestors[-1] in _STRUCTURAL_CONTEXTS and not node.text.strip():
            return ""
        # Imported Wowhead fragments can contain Markdown links and HTML entities
        # inside an otherwise HTML-rendered body. Decode entities first, then
        # render only safe Markdown destinations.
        decoded = html.unescape(html.unescape(node.text))
        escaped = _render_inline_markdown_links(
            decoded, context["base_url"], block_end=None if {"code", "pre"}.intersection(ancestors) else block_end,
        )
        return re.sub(r"\r\n|\r|\n", "<br/>", escaped)

    name = node.name
    if name == "tr":
        # 单元格后紧跟整组按钮时，浏览器会把游离链接提到表格前面。
        content = [child for child in node.children if child.kind != "text" or child.text.strip()]
        if (len(content) > 1 and content[0].name == "td"
                and all(child.name == "cta-button" for child in content[1:])):
            node.children = [content[0], BBNode(kind="tag", name="td", children=content[1:])]
    children = _render_children(node, context, ancestors + [name], block_end=(
        block_end or name in _STRUCTURAL_CONTEXTS | {"li", "td", "th", "quote", "h1", "h2", "h3", "h4", "h5", "h6"}
    ))
    simple = {
        "b": "strong", "bold": "strong", "i": "em", "italic": "em", "u": "u",
        "s": "s", "strike": "s", "del": "del", "ins": "ins", "code": "code",
        "pre": "pre", "table": "table", "thead": "thead", "tbody": "tbody",
        "tfoot": "tfoot", "tr": "tr", "ul": "ul", "ol": "ol", "li": "li",
        "h1": "h1", "h2": "h2", "h3": "h3", "h4": "h4", "h5": "h5", "h6": "h6",
    }
    if name == "table":
        content = [child for child in node.children if child.kind != "text" or child.text.strip()]
        if len(content) == 1 and content[0].name == "div":
            return f'<div class="wh-layout-table">{children}</div>'
    if name in simple:
        tag = simple[name]
        return "<{0}>{1}</{0}>".format(tag, children)
    if name == "list":
        tag = "ol" if node.value in {"1", "decimal"} else "ul"
        return "<{0}>{1}</{0}>".format(tag, children)
    if name in {"center", "left", "right"}:
        return '<div class="wh-{0}" style="text-align: {0}">{1}</div>'.format(name, children)
    if name == "quote":
        return '<blockquote class="wh-quote">{}</blockquote>'.format(children)
    if name == "box":
        return '<div class="wh-box">{}</div>'.format(children) if children.strip() else ""
    if name in {"td", "th"}:
        return _render_table_cell(node, children)
    if name == "url":
        if 'class="wh-model-source"' in children:
            return children
        if "guide" in node.attrs:
            if not re.fullmatch(r"[1-9][0-9]{0,12}", node.attrs["guide"]):
                return children
            return _render_cta_button(node, children, context)
        href = node.value or node.attrs.get("url", "") or _plain_children(node)
        safe = _safe_url(href, context["base_url"])
        return '<a href="{}">{}</a>'.format(html.escape(safe, quote=True), children) if safe else children
    if name == "br":
        return "<br/>"
    if name == "hr":
        return '<hr class="wh-hr"/>'
    if name == "img":
        src = _safe_url(node.attrs.get("src", ""), context["base_url"])
        if not src:
            return ""
        attrs = ['src="{}"'.format(html.escape(src, quote=True))]
        if "alt" in node.attrs:
            attrs.append('alt="{}"'.format(html.escape(html.unescape(node.attrs["alt"]), quote=True)))
        for key in ("width", "height"):
            value = node.attrs.get(key, "")
            if re.fullmatch(r"[1-9][0-9]{0,3}", value) and int(value) <= 4096:
                attrs.append('{}="{}"'.format(key, value))
        return '<img {}/>'.format(" ".join(attrs))
    if name == "html":
        return _render_safe_html(_plain_children(node), context["base_url"])
    if name == "screenshot":
        return _render_screenshot(node, context)
    if name == "youtube":
        return _render_youtube(node)
    if name == "money":
        return _render_money(node)
    if name == "bluetweet":
        ident = node.attrs.get("id") or node.value
        if re.fullmatch(r"[0-9]{1,20}", ident):
            return ('<div class="wh-external-embed">'
                    f'<a href="https://x.com/i/status/{ident}" target="_blank" rel="noreferrer">'
                    '查看暴雪官方推文 (X)</a></div>')
        return html.escape(node.raw, quote=False)
    if name == "reddit":
        return _render_reddit(node)
    if name == "cta-button":
        return _render_cta_button(node, children, context)
    if name == "grid":
        if node.attrs.get("type", "").lower() == "card":
            return f'<div class="wh-card-grid">{children}</div>' if children.strip() else ""
        return children
    if name == "tabs":
        return f'<div class="wh-tabs">{children}</div>' if children.strip() else ""
    if name == "tab":
        if not children.strip():
            return ""
        title = html.unescape(node.attrs.get("name", "")).strip()
        heading = f'<h3 class="wh-tab-title">{html.escape(title, quote=False)}</h3>' if title else ""
        return f'<section class="wh-tab-panel">{heading}{children}</section>'
    if name in ENTITY_TAGS:
        entity = _render_entity(node, context, ancestors)
        amount = node.attrs.get("amount", "")
        if name == "currency" and node.value.isdigit() and re.fullmatch(r"[0-9]{1,20}", amount):
            return f"{amount} × {entity}"
        return entity
    if name == "spoiler":
        title = node.attrs.get("title") or node.attrs.get("name") or node.value or "展开查看"
        return f"<details><summary>{html.escape(title)}</summary>{children}</details>"
    if name in _WRAPPER_ONLY_TAGS:
        return f"<{name}>{children}</{name}>" if children and name in {"div", "p"} else children
    if name == "span":
        classes = set(node.attrs.get("class", "").lower().split())
        if not children.strip() and "fa-dot-circle-o" in classes and node.raw in TABLE_SYMBOLS:
            return TABLE_SYMBOLS[node.raw]
        if not children.strip() and classes & {"fa-check", "fa-times"}:
            return '<span class="wh-inline-symbol" aria-hidden="true">{}</span>'.format(
                '✓' if 'fa-check' in classes else '×',
            )
        return f"<span>{children}</span>" if children else ""
    if name == "icon":
        icon = node.attrs.get("name", "") or node.value
        if icon in FACTIONS:
            return FACTIONS[icon]
        if re.fullmatch(r"[A-Za-z0-9_-]+", icon):
            return f'<img class="wh-inline-icon" src="https://wow.zamimg.com/images/wow/icons/small/{icon}.jpg" alt="" loading="lazy"/>'
        return ""
    if name == "video":
        return _render_video(node, context)
    if name in ("model", "modelviewer"):
        from .wowhead_models import render_model
        return render_model(node, context)
    if name == "db":
        return children
    if name in {"color", "size"}:
        # Preserve semantic content without trusting arbitrary source CSS values.
        return children
    if children:
        return children
    return '<span class="wh-unsupported-token">{}</span>'.format(html.escape(node.raw, quote=False))


def _render_table_cell(node: BBNode, children: str) -> str:
    attributes = []
    for key in ("colspan", "rowspan"):
        value = node.attrs.get(key, "")
        if value.isdigit() and 1 <= int(value) <= 100:
            attributes.append('{}="{}"'.format(key, value))
    valign = node.attrs.get("valign", "").lower()
    if valign in {"top", "middle", "bottom", "baseline"}:
        attributes.append('style="vertical-align: {}"'.format(valign))
    suffix = " " + " ".join(attributes) if attributes else ""
    return "<{0}{1}>{2}</{0}>".format(node.name, suffix, children)


def _render_money(node):
    if not re.fullmatch(r"[0-9]{1,20}", node.value):
        return html.escape(node.raw, quote=False)
    total = int(node.value)
    gold, remainder = divmod(total, 10000)
    silver, copper = divmod(remainder, 100)
    amounts = ((gold, "gold", "金"), (silver, "silver", "银"), (copper, "copper", "铜"))
    text = " ".join(f'<span class="wh-{key}">{amount}{unit}</span>'
                    for amount, key, unit in amounts if amount or (not total and key == "copper"))
    return f'<span class="wh-money" data-copper="{total}">{text}</span>'


def _render_cta_button(node: BBNode, children: str, context: dict) -> str:
    guide_id = node.attrs.get("guide", "").strip()
    label = children
    href = ""
    if guide_id.isdigit():
        metadata = context["entities"].get(("guide", guide_id), {})
        href = metadata.get("url") or f"/guide={guide_id}"
        if not label and metadata.get("name"):
            label = html.escape(metadata["name"], quote=False)
    else:
        href = node.attrs.get("url") or node.value
    safe = _safe_url(href, context["base_url"])
    if not safe:
        return label
    icon = node.attrs.get("icon", "").strip()
    icon_html = (
        f'<img class="wh-inline-icon" src="https://wow.zamimg.com/images/wow/icons/small/{icon}.jpg" alt="" loading="lazy"/>'
        if re.fullmatch(r"[A-Za-z0-9_-]+", icon) else ""
    )
    return '<a class="wh-cta-button" href="{}">{}{}</a>'.format(
        html.escape(safe, quote=True), icon_html, label or html.escape(safe, quote=False),
    )


def _render_entity(node: BBNode, context: dict, ancestors: Optional[List[str]] = None) -> str:
    entity_id = node.value.strip()
    if not entity_id.isdigit():
        return html.escape(node.raw, quote=False)
    kind = node.name
    ancestors = ancestors or []
    metadata = context["entities"].get((kind, entity_id), {})
    name = metadata.get("name") or node.attrs.get("tempname") or "{} {}".format(kind.title(), entity_id)
    default_path = "/{}={}".format(kind, entity_id)
    href = _safe_url(metadata.get("url") or default_path, context["base_url"])
    thumbnail = _safe_url(metadata.get("thumbnail") or "", context["base_url"])
    in_card_grid = "grid" in ancestors
    if kind == "decor" and ("card" in node.flags or in_card_grid) and (thumbnail or in_card_grid):
        parts = []
        if thumbnail:
            parts.append(
                '<div class="wh-card-media"><img alt="{}" src="{}" loading="lazy"/></div>'.format(
                    html.escape(name, quote=True), html.escape(thumbnail, quote=True),
                )
            )
        parts.append('<div class="wh-card-name">{}</div>'.format(html.escape(name, quote=False)))
        quality = metadata.get("quality")
        quality_attr = f' data-wh-quality="{quality}"' if type(quality) is int and 0 <= quality <= 7 else ""
        return '<a class="wowhead-decor-card" data-wh-entity="decor" data-wh-id="{id}"{quality} href="{href}">{body}</a>'.format(
            id=entity_id, quality=quality_attr, href=html.escape(href, quote=True), body="".join(parts),
        )
    if kind in {"mount", "battle-pet"} and ("card" in node.flags or "tooltip" in node.flags or in_card_grid):
        description = (metadata.get("description") or "").strip()
        icon = metadata.get("icon") or ""
        if icon and "://" not in icon:
            icon = "https://wow.zamimg.com/images/wow/icons/medium/{}.jpg".format(icon)
        safe_icon = _safe_url(icon, context["base_url"]) if icon else ""
        if description or safe_icon or thumbnail:
            head_parts = []
            if safe_icon:
                head_parts.append('<img class="wh-inline-icon" src="{}" alt="" loading="lazy"/>'.format(
                    html.escape(safe_icon, quote=True),
                ))
            head_parts.append(
                '<a class="wowhead-entity-link" data-wh-entity="{kind}" data-wh-id="{id}" href="{href}">{name}</a>'.format(
                    kind=kind, id=entity_id, href=html.escape(href, quote=True), name=html.escape(name, quote=False),
                )
            )
            body_html = (
                '<div class="wh-inline-tooltip-body">{}</div>'.format(html.escape(description, quote=False))
                if description else ""
            )
            media_html = (
                '<div class="wh-card-media"><img alt="{}" src="{}" loading="lazy"/></div>'.format(
                    html.escape(name, quote=True), html.escape(thumbnail, quote=True),
                ) if thumbnail else ""
            )
            return (
                '<div class="wh-inline-tooltip-card" data-wh-entity="{kind}" data-wh-id="{id}">'
                '{media}<div class="wh-inline-tooltip-head">{head}</div>{body}</div>'
            ).format(kind=kind, id=entity_id, media=media_html, head="".join(head_parts), body=body_html)
    is_card = kind in {"spell", "item", "achievement"} and (
        bool({"tooltip", "card"} & node.flags) or node.attrs.get("tooltip", "").lower() in {"true", "1", "yes"}
    )
    classes = "wowhead-{}-card".format(kind) if is_card else "wowhead-entity-link"
    parts = []
    icon = metadata.get("icon") or ""
    if icon and is_card:
        if "://" not in icon:
            icon = "https://wow.zamimg.com/images/wow/icons/large/{}.jpg".format(icon)
        safe_icon = _safe_url(icon, context["base_url"])
        if safe_icon:
            parts.append('<img alt="{}" src="{}"/>'.format(html.escape(name, quote=True), html.escape(safe_icon, quote=True)))
    parts.append("<span>{}</span>".format(html.escape(name, quote=False)))
    flag = ' data-wh-inline-tooltip="true"' if is_card else ""
    return '<a class="{cls}" data-wh-entity="{kind}" data-wh-id="{id}" href="{href}"{flag}>{body}</a>'.format(
        cls=classes, kind=kind, id=entity_id, href=html.escape(href, quote=True), flag=flag, body="".join(parts)
    )


def _render_youtube_embed(video_id: str) -> str:
    src = "https://www.youtube-nocookie.com/embed/{}".format(video_id)
    return (
        '<div class="wowhead-youtube">'
        '<iframe src="{src}" title="YouTube video player" loading="lazy" '
        'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
        'referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>'
        '</div>'
    ).format(src=src)


def _render_youtube(node: BBNode) -> str:
    video_id = node.value.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return '<span class="wh-unsupported-token">{}</span>'.format(html.escape(node.raw, quote=False))
    return _render_youtube_embed(video_id)


def _render_video(node: BBNode, context: dict) -> str:
    vid = (node.attrs.get("id") or (node.value if node.value.isdigit() else "")).strip()
    video = context.get("videos", {}).get(vid) if vid.isdigit() else None
    if not isinstance(video, dict):
        return '<span class="wh-media-placeholder" hidden></span>'
    video_id = str(video.get("videoId") or "").strip()
    if video.get("videoType") == 1 and re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return _render_youtube_embed(video_id)
    thumb_id = str(video.get("thumbnailScreenshot") or "").strip()
    if not thumb_id.isdigit():
        return '<span class="wh-media-placeholder" hidden></span>'
    ext = context["screenshot_extensions"].get(thumb_id, "jpg")
    if ext not in {"png", "jpg", "jpeg", "webp"}:
        ext = "jpg"
    src = "https://wow.zamimg.com/uploads/screenshots/normal/{}.{}".format(thumb_id, ext)
    caption = html.unescape(str(video.get("caption") or "").strip())
    width = node.attrs.get("width", "")
    width_attr = ' width="{}"'.format(width) if width.isdigit() and int(width) <= 4096 else ""
    caption_html = (
        '<figcaption class="wh-video-caption">{}</figcaption>'.format(html.escape(caption, quote=False))
        if caption else ""
    )
    return (
        '<figure class="wowhead-video-preview">'
        '<a class="article-image-link" href="{src}"><img alt="{alt}" src="{src}"{width}/></a>'
        '{caption}</figure>'
    ).format(src=html.escape(src, quote=True), alt=html.escape(caption, quote=True), width=width_attr, caption=caption_html)


def _render_reddit(node: BBNode) -> str:
    raw_url = (node.value or node.attrs.get("url") or "").strip()
    try:
        parsed = urlparse(raw_url)
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme != "https" or parsed.hostname not in {"reddit.com", "www.reddit.com", "old.reddit.com"}:
        return html.escape(node.raw, quote=False)
    return (
        '<div class="wh-external-embed">'
        '<a href="{}" target="_blank" rel="noreferrer">查看 Reddit 原帖</a></div>'
    ).format(html.escape(raw_url, quote=True))


def _render_screenshot(node: BBNode, context: dict) -> str:
    screenshot_id = (node.attrs.get("id") or node.value).strip()
    if not screenshot_id.isdigit():
        return html.escape(node.raw, quote=False)
    ext = context["screenshot_extensions"].get(screenshot_id, "png")
    if ext not in {"png", "jpg", "jpeg", "webp"}:
        ext = "png"
    src = "https://wow.zamimg.com/uploads/screenshots/normal/{}.{}".format(screenshot_id, ext)
    alt = node.attrs.get("alt", "")
    width = node.attrs.get("width", "")
    width_attr = ' width="{}"'.format(width) if width.isdigit() and int(width) <= 4096 else ""
    return '<div class="wowhead-screenshot"><a class="article-image-link" href="{src}"><img alt="{alt}" src="{src}"{width}/></a></div>'.format(
        src=html.escape(src, quote=True), alt=html.escape(alt, quote=True), width=width_attr
    )


def _plain_children(node: BBNode) -> str:
    result = []
    for child in node.children:
        if child.kind == "text":
            result.append(child.text)
        else:
            result.append(_plain_children(child))
    return "".join(result).strip()


_MARKDOWN_LINK_RE = re.compile(r"(?<!\\)\[([^\]\r\n]{1,2048})\]\(([^)\r\n]{1,4096})\)")


def _normalize_markdown_links(value: str, base_url: str) -> str:
    """Convert safe Markdown links to BBCode before token parsing."""
    def replace(match):
        # 表格结构、闭标签和带编号的实体优先于紧随其后的括号。
        label = match.group(1).strip().lower()
        tag = re.split(r"[\s=]", label.lstrip("/"), 1)[0]
        if (tag in {"table", "thead", "tbody", "tfoot", "tr", "td", "th"}
                or (tag in ("i", "b", "u") and ("[" in match.group(2)
                    or re.search(rf"\[/{tag}\]", value[match.end():match.end() + 2048], re.I)))
                or (tag in _KNOWN_TAGS and label.startswith("/"))
                or (tag in ENTITY_TAGS and "=" in label)):
            return match.group(0)
        safe_url = _safe_url(match.group(2).strip(), base_url)
        if not safe_url:
            return match.group(1)
        return "[url={}]{}[/url]".format(safe_url, match.group(1))

    return _MARKDOWN_LINK_RE.sub(replace, value or "")


def _render_inline_markdown_links(value: str, base_url: str, *, block_end: Optional[bool] = True) -> str:
    """Render the small Markdown subset found in imported Wowhead fragments."""
    output = []
    cursor = 0
    for match in _MARKDOWN_LINK_RE.finditer(value or ""):
        before = value[cursor:match.start()]
        if block_end is not None:
            before = clean_wowhead_text_escapes(before, block_end=False)
        output.append(html.escape(before, quote=False))
        label = html.escape(match.group(1), quote=False)
        safe_url = _safe_url(match.group(2).strip(), base_url)
        if safe_url:
            output.append('<a href="{}">{}</a>'.format(html.escape(safe_url, quote=True), label))
        else:
            output.append(label)
        cursor = match.end()
    tail = value[cursor:]
    if block_end is not None:
        tail = clean_wowhead_text_escapes(tail, block_end=block_end)
    output.append(html.escape(tail, quote=False))
    return "".join(output)


def _render_safe_html(value: str, base_url: str) -> str:
    """Preserve Wowhead ``[html]`` structure while removing executable behavior."""
    soup = BeautifulSoup(value or "", "html.parser")
    for tag in soup.find_all("script"):
        tag.decompose()
    url_attrs = {"href", "src", "poster", "data-source-src"}
    for tag in soup.find_all(True):
        for attr in list(tag.attrs):
            attr_lower = attr.lower()
            attr_value = tag.get(attr)
            if attr_lower.startswith("on") or attr_lower == "srcdoc":
                del tag.attrs[attr]
                continue
            if attr_lower not in url_attrs:
                continue
            raw_value = " ".join(attr_value) if isinstance(attr_value, list) else str(attr_value or "")
            normalized = raw_value.strip()
            lowered = normalized.lower().lstrip()
            if lowered.startswith(("javascript:", "vbscript:")):
                del tag.attrs[attr]
                continue
            if lowered.startswith("data:") and not lowered.startswith(("data:image/", "data:video/", "data:audio/")):
                del tag.attrs[attr]
                continue
            if normalized and attr_lower != "data-source-src":
                tag.attrs[attr] = urljoin(base_url, normalized)
    return "".join(str(child) for child in soup.contents)


_ROOT_RELATIVE_ENTITY_RE = re.compile(
    r"^(?:(?:ptr|ptr-2|beta|cn|classic|tbc|cata|mop-classic|forever)/)?"
    r"(?:item|item-set|spell|npc|object|quest|achievement|currency|faction|zone|decor|"
    r"title|pet|battle-pet|mount|outfit|transmog-set|enchant|guide)=[0-9]+",
    re.I,
)


def _safe_url(value: str, base_url: str) -> str:
    normalized = html.unescape((value or "").strip())
    if not normalized:
        return ""
    if _ROOT_RELATIVE_ENTITY_RE.match(normalized):
        normalized = "/" + normalized
    try:
        absolute = urljoin(base_url, normalized)
        scheme = urlparse(absolute).scheme.lower()
    except ValueError:
        return ''
    return absolute if scheme in {"http", "https"} else ""
