import copy
import html
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urljoin

from botend.services.wowhead_bbcode_renderer import (
    extract_wowhead_print_html_calls,
    render_wowhead_bbcode,
)

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover - runtime dependency is present in production
    BeautifulSoup = None


TEXT_BLOCK_TYPES = {"paragraph", "heading", "quote", "list_item"}
HTML_BLOCK_TYPES = {"html"}
TRANSLATABLE_BLOCK_TYPES = TEXT_BLOCK_TYPES | HTML_BLOCK_TYPES


def dumps_blocks(blocks: Iterable[Dict[str, Any]]) -> str:
    return json.dumps(list(blocks or []), ensure_ascii=False)


def loads_blocks(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        return [b for b in raw if isinstance(b, dict)]
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [b for b in data if isinstance(b, dict)]


def blocks_to_plain_text(blocks: Iterable[Dict[str, Any]]) -> str:
    lines = []
    for block in blocks or []:
        block_type = block.get("type")
        if block_type in TEXT_BLOCK_TYPES:
            text = (block.get("text") or "").strip()
            if text:
                lines.append(text)
        elif block_type == "html":
            text = html_block_to_plain_text(block)
            if text:
                lines.append(text)
    return "\n".join(lines)


def html_block_to_plain_text(block: Dict[str, Any]) -> str:
    html_text = (block or {}).get("html") or ""
    if not html_text or not BeautifulSoup:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    return _clean_plain_text(soup.get_text("\n", strip=True))


def article_blocks_match_reference(blocks: Iterable[Dict[str, Any]], reference_text: str = "", reference_title: str = "") -> bool:
    body = blocks_to_plain_text(blocks)
    if not body or len(body.strip()) < 20:
        return False
    if _contains_bad_article_markers(body):
        return False

    reference = "\n".join([reference_title or "", reference_text or ""]).strip()
    if not reference:
        return True
    if _contains_bad_article_markers(reference):
        return False

    body_tokens = _article_match_tokens(body)
    reference_tokens = _article_match_tokens(reference)
    if not reference_tokens:
        return True
    if not body_tokens:
        return False

    overlap = len(body_tokens & reference_tokens)
    min_required = min(8, max(3, len(reference_tokens) // 25))
    return overlap >= min_required


def _article_match_tokens(text: str) -> set:
    tokens = set()
    stop_words = {
        "with", "from", "that", "this", "have", "will", "your", "they", "them", "were", "been",
        "into", "also", "more", "some", "what", "when", "where", "which", "their", "there",
    }
    for token in re.findall(r"[A-Za-z][A-Za-z'’-]{3,}", text or ""):
        token = token.lower().strip("'’-")
        if token and token not in stop_words:
            tokens.add(token)
    return tokens


def _contains_bad_article_markers(text: str) -> bool:
    lowered = (text or "").lower()
    bad_markers = [
        "高危漏洞库", "漏洞名称", "阿里云安全专家", "avd-", "cve-",
        "直播间", "直播中", "人充电", "个人资料", "预约\n收起", "bilibili",
    ]
    return any(marker in lowered for marker in bad_markers)


def plain_text_to_blocks(text: str) -> List[Dict[str, Any]]:
    blocks = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            blocks.append({"type": "paragraph", "text": line})
    return blocks


def extract_structured_article(html_text: str, *, base_url: str = "", source: str = "") -> List[Dict[str, Any]]:
    if not html_text or not BeautifulSoup:
        return []
    soup = BeautifulSoup(html_text, "html.parser")
    if source == "wowhead":
        rendered_print_html = _materialize_wowhead_print_html(soup, base_url=base_url)
        if not rendered_print_html:
            _restore_wowhead_markup_screenshots(soup, base_url=base_url)
            _restore_wowhead_markup_item_table_cells(soup, base_url=base_url)
            _restore_wowhead_markup_spell_table_cells(soup, base_url=base_url)
            _restore_wowhead_markup_diff_marks(soup)
    for tag in soup(["script"]):
        tag.decompose()

    root = _select_article_root(soup, source=source)
    if not root:
        return []

    if source == "wowhead":
        _normalize_wowhead_inline_breaks(root)
    elif source == "blizzard_tracker":
        _clean_discourse_lightbox_meta(root)

    block = _html_block(root, base_url=base_url)
    if block:
        return [block]
    return plain_text_to_blocks(_clean_plain_text(root.get_text("\n", strip=True)))


def translate_blocks(blocks: Iterable[Dict[str, Any]], translated_pairs: Any) -> List[Dict[str, Any]]:
    source_blocks = [dict(b) for b in (blocks or []) if isinstance(b, dict)]
    pairs = translated_pairs
    if isinstance(translated_pairs, str):
        try:
            pairs = json.loads(translated_pairs)
        except Exception:
            pairs = []
    if not isinstance(pairs, list):
        pairs = []

    translated_by_original = {}
    translated_queue = []
    for pair in pairs:
        if isinstance(pair, dict):
            original = (pair.get("original") or "").strip()
            translated = (pair.get("translated") or "").strip()
            if original and translated:
                translated_by_original.setdefault(original, translated)
                translated_queue.append(translated)
        elif isinstance(pair, str) and pair.strip():
            translated_queue.append(pair.strip())

    queue_index = 0
    result = []
    for block in source_blocks:
        block_type = block.get("type")
        if block_type in TEXT_BLOCK_TYPES:
            original = (block.get("text") or "").strip()
            translated = translated_by_original.get(original)
            if not translated and queue_index < len(translated_queue):
                translated = translated_queue[queue_index]
                queue_index += 1
            new_block = dict(block)
            if translated:
                new_block["text"] = translated
                new_block["original"] = original
            result.append(new_block)
        elif block_type == "html":
            result.append(html_block_translate_texts(block, translated_by_original, translated_queue[queue_index:]))
            queue_index = len(translated_queue)
        else:
            result.append(block)
    return result


def _select_article_root(soup, *, source: str = ""):
    if source == "icy_veins":
        # 限定正文容器，不回退整页，避免收录导航、相关推荐及验证页面。
        root = soup.select_one('[itemprop="articleBody"], .entry-content, .article-content, .post-content')
        if root is not None:
            for ad in root.select('[class*="_in_content_ad"], [data-freestar-dataset]'):
                ad.decompose()
        return root
    if source == "blizzard_cn":
        for selector in ("#blog .detail", ".Blog .detail"):
            root = soup.select_one(selector)
            if root is not None:
                return root
        return None

    selectors = []
    if source == "wowhead":
        selectors.extend([
            "#blog-post .text",
            "#news-post .text",
            ".news-post .text",
            ".blog-post .text",
            "div.news-post-content",
            "div.news-post-text",
        ])
    selectors.extend([
        ".article-content",
        ".post-content",
        "div.content-body",
        ".topic-body.crawler-post .post",
        ".crawler-post .post",
        "article",
        "main",
        ".text",
    ])
    best = None
    best_len = 0
    for selector in selectors:
        for el in soup.select(selector):
            text_len = len(el.get_text(" ", strip=True) or "")
            if text_len > best_len:
                best = el
                best_len = text_len
    return best


def html_block_translate_texts(
    block: Dict[str, Any],
    translated_by_original: Dict[str, str],
    translated_queue: List[str],
    *,
    translated_by_node_index: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    new_block = dict(block or {})
    html_text = new_block.get("html") or ""
    if not html_text or not BeautifulSoup:
        return new_block
    soup = BeautifulSoup(html_text, "html.parser")
    queue_index = 0
    for node_index, (text_node, clause) in enumerate(_html_translation_units(soup)):
        original = _clean_inline_text(clause.source if clause else str(text_node))
        if not original:
            continue
        if translated_by_node_index is not None:
            translated = translated_by_node_index.get(node_index)
        else:
            translated = translated_by_original.get(original)
            if not translated and queue_index < len(translated_queue):
                translated = translated_queue[queue_index]
                queue_index += 1
        if clause:
            clause.apply(translated)
        elif translated:
            _replace_with_safe_inline_translation(text_node, translated)
    new_block["html"] = str(soup)
    if block.get("html"):
        new_block["original_html"] = block.get("html")
    return new_block


def _replace_with_safe_inline_translation(text_node, translated: str):
    """Keep safe links/entities in translated HTML text without allowing raw HTML."""
    if not BeautifulSoup:
        text_node.replace_with(html.unescape(translated or ""))
        return
    from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode

    rendered = render_wowhead_bbcode(translated or "", base_url="https://www.wowhead.com/")
    fragment = BeautifulSoup(rendered, "html.parser")
    text_node.replace_with(*list(fragment.contents))


def html_block_text_nodes(html_text: str) -> List[str]:
    if not html_text or not BeautifulSoup:
        return []
    soup = BeautifulSoup(html_text or "", "html.parser")
    texts = []
    for text_node in _translatable_html_text_nodes(soup):
        text = _clean_inline_text(str(text_node))
        if text:
            texts.append(text)
    return texts


_PTS_MARKER = re.compile(r'pts\d+:\d+:\d+:\d+')
# Inline markup isn't a sentence boundary. Fence its enclosing prose block,
# not just the siblings on one side of a link, emphasis tag or line break.
_PROSE_BLOCKS = frozenset('address article aside blockquote dd div dt figcaption footer header '
                         'h1 h2 h3 h4 h5 h6 li main p pre section td th'.split())


@dataclass
class _PtsClause:
    nodes: list
    source: str
    chinese_tail: str

    def apply(self, translated):
        lead, _, amount, _, tail = self.nodes
        # Compare the WHOLE meaning; do not infer equivalence from nearby digits.
        if translated == f'造成{amount}{self.chinese_tail}':
            lead.replace_with(str(lead)[:len(lead) - len(lead.lstrip())] + '造成')
            tail.replace_with(self.chinese_tail + str(tail)[len(tail.rstrip()):])


def _pts_clause(nodes):
    from bs4 import Comment, NavigableString

    # Support only a complete, literal Inflicts sentence with one marked amount.
    if len(nodes) != 5 or any(a.next_sibling is not b for a, b in zip(nodes, nodes[1:])):
        return None
    lead, opener, amount, closer, tail = nodes
    if not (all(type(n) is NavigableString for n in (lead, amount, tail))
            and isinstance(opener, Comment) and _PTS_MARKER.fullmatch(opener)
            and isinstance(closer, Comment) and not closer.strip() and re.fullmatch(r'[0-9]+', amount)
            and re.fullmatch(r'\s*Inflicts\s+', lead)):
        return None
    for grammar, template in (
        (r' Fire damage to players within ([0-9]+) yards every ([0-9]+) sec\.',
         '点火焰伤害，目标为{}码内的玩家，每{}秒一次。'),
        (r' Fire damage every ([0-9]+) sec for ([0-9]+) sec\.', '点火焰伤害，每{}秒一次，持续{}秒。'),
    ):
        match = re.fullmatch(grammar, tail.rstrip())
        if match:
            return _PtsClause(nodes, lead + amount + tail, template.format(*match.groups()))
    return None


def _wowhead_pts_units(strings, soup):
    from bs4 import Comment

    def owner(node):
        return id(next((p for p in node.parents if p.name in _PROSE_BLOCKS), soup))

    blocks = {owner(n): [] for n in strings if isinstance(n, Comment) and _PTS_MARKER.fullmatch(n)}
    frozen, clauses = set(), {}
    if not blocks:
        return frozen, clauses
    for node in strings:
        group = blocks.get(owner(node))
        if group is not None:
            group.append(node)
    for group in blocks.values():
        frozen.update(map(id, group))
        # A leading spell label is independent only before a description opener.
        nodes = group[next(i for i, n in enumerate(group) if n.strip()):]
        label = nodes[0]
        if (label.parent.name == 'a' and len(label.parent.contents) == 1
                and not any(char.isnumeric() for char in label)
                and re.search(r'/spell=[0-9]+(?:[/#?]|$)', label.parent.get('href', ''))
                and len(nodes) > 1 and re.match(r'\s*(?::|Inflicts\b)', str(nodes[1]))):
            frozen.discard(id(label))
            nodes = nodes[1:]
        clause = _pts_clause(nodes)
        if clause:
            frozen.discard(id(nodes[0]))
            clauses[id(nodes[0])] = clause
    return frozen, clauses


def _html_translation_units(soup):
    from bs4 import Comment

    skip_parents = {"script", "style", "iframe", "form", "noscript", "svg", "path", "title", "code", "pre"}
    strings = soup.find_all(string=True)
    frozen, clauses = _wowhead_pts_units(strings, soup)
    for node in strings:
        if isinstance(node, Comment) or id(node) in frozen:
            continue
        if not node.parent or any(p.name in skip_parents for p in node.parents):
            continue
        clause = clauses.get(id(node))
        text = _clean_inline_text(clause.source if clause else str(node))
        if text and not (node.parent.name == 'a' and len(text) < 3):
            yield node, clause


def _translatable_html_text_nodes(soup):
    for node, clause in _html_translation_units(soup):
        if clause:
            # Only the glossary/prompt reader needs a single DOM text node.
            merged = soup.new_string(clause.source)
            node.replace_with(merged)
            for sibling in clause.nodes[1:]:
                sibling.extract()
            node = merged
        yield node


def _html_block(root, *, base_url: str) -> Dict[str, Any]:
    cloned = copy.copy(root)
    for tag in cloned.find_all(["script"]):
        tag.decompose()
    for tag in cloned.find_all("noscript"):
        tag.unwrap()
    _restore_empty_image_links(cloned, base_url=base_url)
    for tag in cloned.find_all(True):
        _sanitize_html_tag(tag, base_url=base_url)
    _normalize_html_inline_markup(cloned, base_url=base_url)

    html_text = _clean_html_fragment(cloned.decode_contents())
    if not html_text:
        return {}
    return {"type": "html", "html": html_text}


def _is_image_url(value: str) -> bool:
    path = urljoin("", value or "").split("?", 1)[0].lower()
    return bool(re.search(r"\.(?:png|jpe?g|webp|gif)$", path))


def _restore_empty_image_links(root, *, base_url: str):
    """Turn Wowhead-rendered empty image anchors back into visible images.

    Wowhead article HTML can contain rendered ``<a href=image></a>`` anchors while the
    original BBCode ``[img]`` remains only inside a script. Since scripts are removed
    during sanitization, restore these anchors before image upload runs.
    """
    if not BeautifulSoup:
        return
    factory = BeautifulSoup("", "html.parser")
    for link in list(root.find_all("a")):
        href = (link.get("href") or "").strip()
        if not href:
            continue
        has_visible_text = bool(_clean_inline_text(link.get_text(" ", strip=True)))
        has_media = bool(link.find(["img", "picture", "video", "source"]))
        if has_visible_text or has_media:
            continue
        absolute_href = urljoin(base_url, href)
        if _is_image_url(absolute_href):
            img = factory.new_tag("img", src=absolute_href)
            alt = (link.get("title") or link.get("alt") or "").strip()
            if alt:
                img["alt"] = alt
            link.append(img)


def _wowhead_fallback_entity_metadata(soup) -> Dict[tuple, Dict[str, str]]:
    """Use rendered fallback links as stable names/URLs for BBCode entities."""
    result = {}
    entity_pattern = re.compile(r"/(item|spell|npc|object|quest|achievement)=(\d+)(?:/[^?#]*)?", re.I)
    for link in soup.find_all("a", href=True):
        match = entity_pattern.search(link.get("href") or "")
        if not match:
            continue
        name = _clean_inline_text(link.get_text(" ", strip=True))
        if not name:
            continue
        kind, entity_id = match.group(1).lower(), match.group(2)
        result.setdefault((kind, entity_id), {"name": name, "url": link.get("href")})
    for item_id, item in _wowhead_item_metadata(soup).items():
        current = result.setdefault(("item", item_id), {})
        if item.get("name"):
            current["name"] = item["name"]
        if item.get("icon"):
            current["icon"] = item["icon"]
    return result


def _wowhead_lost_body_tail(fragment, fallback, markup: str) -> bool:
    """Trust a longer fallback only with evidence its missing tail came from this call."""
    reference = " ".join(fallback.stripped_strings)
    visible = " ".join(fragment.stripped_strings)
    reference = " ".join(reference.split())
    visible = " ".join(visible.split())
    if len(reference) - len(visible) < 64:
        return False
    tail = reference[-64:]
    if tail in visible:
        return False
    # Token attributes (e.g. image alt text) are not missing body prose.
    prose = re.sub(r"\[[^\[\]\r\n]{1,2048}\]", " ", markup)
    return tail in " ".join(html.unescape(prose).split())


def _materialize_wowhead_print_html(soup, *, base_url: str) -> bool:
    """Render authoritative Wowhead BBCode into its target nodes.

    The browser version calls ``WH.markup.printHtml(markup, target_id, ...)``.
    We parse the same source without executing JavaScript, render it to safe HTML,
    and replace the adjacent noscript fallback only after a text-completeness check.
    """
    if not BeautifulSoup:
        return False
    from botend.services.article_image_service import wowhead_image_allowed
    entities = _wowhead_fallback_entity_metadata(soup)
    screenshot_extensions = _wowhead_screenshot_extensions_by_id(soup)
    rendered_any = False
    article_root = _select_article_root(soup, source="wowhead")
    for script in list(soup.find_all("script")):
        script_text = script.string or script.get_text("", strip=False) or ""
        calls = extract_wowhead_print_html_calls(script_text)
        if not calls:
            continue
        fallback = script.find_next_sibling("noscript")
        script_rendered = False
        for call in calls:
            rendered = render_wowhead_bbcode(
                call.get("markup") or "",
                base_url=base_url,
                entities=entities,
                screenshot_extensions=screenshot_extensions,
            )
            if not rendered:
                continue
            fragment = BeautifulSoup(rendered, "html.parser")
            for img in fragment.select('img'):
                if not wowhead_image_allowed(img.get('src') or '', include_managed=True):
                    img.decompose()
            for tag in fragment.select('img[srcset], picture source[srcset]'):
                del tag['srcset']
            # A shared fallback cannot be compared with just one of several calls.
            if (len(calls) == 1 and fallback is not None
                    and _wowhead_lost_body_tail(fragment, fallback, call["markup"])):
                continue
            target = soup.find(id=call.get("target_id")) if call.get("target_id") else None
            if target is not None and article_root is not None and target not in article_root.descendants:
                target = None
            if target is not None:
                target.clear()
                for child in list(fragment.contents):
                    target.append(child.extract())
            elif fallback is not None and fallback.parent is not None:
                for child in list(fragment.contents):
                    fallback.insert_before(child.extract())
            elif script.parent is not None and article_root is not None and script in article_root.descendants:
                for child in list(fragment.contents):
                    script.insert_before(child.extract())
            elif article_root is not None:
                for child in list(fragment.contents):
                    article_root.append(child.extract())
            else:
                continue
            script_rendered = True
            rendered_any = True
        if script_rendered and fallback is not None and fallback.parent is not None:
            fallback.decompose()
    return rendered_any


def _restore_wowhead_markup_screenshots(soup, *, base_url: str):
    """Restore Wowhead ``[screenshot id=...]`` BBCode into visible images.

    Some Wowhead articles keep screenshots only in ``WH.markup.printHtml`` markup.
    The rendered ``.news-post-content`` fallback may contain only text, so removing
    scripts without first materializing screenshots makes Portal articles lose all
    images.  Build the canonical Wowhead screenshot URL and insert the images near
    matching text positions before scripts are stripped.
    """
    if not BeautifulSoup:
        return
    screenshot_extensions = _wowhead_screenshot_extensions_by_id(soup)
    screenshots = []
    seen = set()
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.markup.printHtml" not in text or "[screenshot" not in text:
            continue
        decoded = _decode_wowhead_markup_string(text)
        for match in re.finditer(r"\[screenshot\b([^\]]*)\](?:\[/screenshot\])?", decoded, re.I):
            attrs = match.group(1) or ""
            id_match = re.search(r"\bid\s*=\s*([0-9]+)", attrs, re.I)
            if not id_match:
                continue
            screenshot_id = id_match.group(1)
            if screenshot_id in seen:
                continue
            seen.add(screenshot_id)
            alt_match = re.search(r"\balt\s*=\s*\"(.*?)\"", attrs, re.I | re.S)
            width_match = re.search(r"\bwidth\s*=\s*([0-9]+)", attrs, re.I)
            screenshots.append({
                "id": screenshot_id,
                "alt": _decode_wowhead_markup_string(alt_match.group(1) if alt_match else ""),
                "width": width_match.group(1) if width_match else "",
                "ext": screenshot_extensions.get(screenshot_id, "png"),
            })
    if not screenshots:
        return

    root = _select_article_root(soup, source="wowhead") or soup
    factory = BeautifulSoup("", "html.parser")
    first_text_node = None
    for text_node in root.find_all(string=True):
        parent = getattr(text_node, "parent", None)
        if any(getattr(ancestor, "name", None) in {"script", "style"} for ancestor in getattr(text_node, "parents", [])):
            continue
        if _clean_inline_text(str(text_node)):
            first_text_node = text_node
            break

    previous = None
    for item in screenshots:
        image_url = "https://wow.zamimg.com/uploads/screenshots/normal/{}.{}".format(item["id"], item.get("ext") or "png")
        link = factory.new_tag("a", href=image_url)
        link["class"] = "article-image-link"
        img = factory.new_tag("img", src=image_url)
        if item.get("alt"):
            img["alt"] = item["alt"]
            link["title"] = item["alt"]
        if item.get("width"):
            img["width"] = item["width"]
        link.append(img)
        wrapper = factory.new_tag("div")
        wrapper["class"] = "wowhead-screenshot"
        wrapper.append(link)
        if previous is not None:
            previous.insert_after(wrapper)
        elif first_text_node is not None:
            first_text_node.insert_after(wrapper)
        else:
            root.append(wrapper)
        previous = wrapper


def _wowhead_screenshot_extensions_by_id(soup) -> Dict[str, str]:
    """Infer Wowhead screenshot file extensions from Gatherer imageType data."""
    result = {}
    image_type_to_ext = {"2": "jpg", "3": "png"}
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.Gatherer.addData(91" not in text or "imageType" not in text:
            continue
        for match in re.finditer(r'"(\d+)"\s*:\s*\{[^{}]*?"imageType"\s*:\s*(\d+)', text):
            ext = image_type_to_ext.get(match.group(2))
            if ext:
                result[match.group(1)] = ext
    return result


def _wowhead_item_metadata(soup) -> Dict[str, Dict[str, str]]:
    """Read the item names/icons embedded in Wowhead Gatherer data."""
    result = {}
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.Gatherer.addData(3" not in text:
            continue
        pattern = r'"(\d+)"\s*:\s*\{[^{}]*?"name_enus"\s*:\s*"((?:\\.|[^"\\])*)"[^{}]*?"icon"\s*:\s*"((?:\\.|[^"\\])*)"'
        for match in re.finditer(pattern, text, re.S):
            result[match.group(1)] = {
                "name": _decode_wowhead_markup_string(match.group(2)),
                "icon": _decode_wowhead_markup_string(match.group(3)),
            }
    return result


def _restore_wowhead_markup_item_table_cells(soup, *, base_url: str):
    """Restore item cards that Wowhead's noscript table leaves as empty cells."""
    if not BeautifulSoup:
        return
    item_cells = []
    centered_tables = False
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.markup.printHtml" not in text or "[item=" not in text:
            continue
        decoded = _decode_wowhead_markup_string(text)
        centered_tables = centered_tables or bool(re.search(r"\[center\]\s*\[table\]", decoded, re.I))
        for cell_match in re.finditer(r"\[td([^\]]*)\](.*?)\[/td\]", decoded, re.I | re.S):
            cell_attrs, cell_markup = cell_match.groups()
            item_match = re.search(r"\[item=(\d+)(?:\s+[^\]]*)?\]", cell_markup, re.I)
            if item_match:
                item_cells.append({
                    "id": item_match.group(1),
                    "attrs": cell_attrs or "",
                    "centered": bool(re.search(r"\[center\]", cell_markup, re.I)),
                })
    if not item_cells:
        return

    metadata = _wowhead_item_metadata(soup)
    factory = BeautifulSoup("", "html.parser")
    cell_index = 0
    restored_tables = []
    for cell in soup.find_all("td"):
        if cell_index >= len(item_cells):
            break
        if _clean_inline_text(cell.get_text(" ", strip=True)) or cell.find(["a", "img", "span"]):
            continue
        item_cell = item_cells[cell_index]
        item_id = item_cell["id"]
        cell_index += 1
        colspan_match = re.search(r"\bcolspan\s*=\s*[\"']?(\d+)", item_cell["attrs"], re.I)
        if colspan_match:
            cell["colspan"] = colspan_match.group(1)
        valign_match = re.search(r"\bvalign\s*=\s*[\"']?([\w-]+)", item_cell["attrs"], re.I)
        if valign_match:
            existing_style = str(cell.get("style") or "").strip().rstrip(";")
            vertical_style = "vertical-align: {}".format(valign_match.group(1))
            cell["style"] = "; ".join(part for part in (existing_style, vertical_style) if part)
        item = metadata.get(item_id) or {}
        name = item.get("name") or "Item {}".format(item_id)
        link = factory.new_tag("a", href=urljoin(base_url, "/item={}".format(item_id)))
        link["class"] = "wowhead-item-card"
        icon = item.get("icon")
        if icon:
            image = factory.new_tag("img", src="https://wow.zamimg.com/images/wow/icons/large/{}.jpg".format(icon))
            image["alt"] = name
            link.append(image)
        label = factory.new_tag("span")
        label.string = name
        link.append(label)
        if item_cell["centered"]:
            centered = factory.new_tag("div")
            centered["class"] = "wh-center"
            centered["style"] = "text-align: center"
            centered.append(link)
            cell.append(centered)
        else:
            cell.append(link)
        table = cell.find_parent("table")
        if table is not None and table not in restored_tables:
            restored_tables.append(table)

    # Wowhead's noscript fallback emits source line breaks as direct children of
    # table/tr. Those nodes are invalid HTML and browsers foster-parent them
    # before the table, producing large blank gaps. Remove only these structural
    # breaks from tables whose missing item cells were restored above.
    for table in restored_tables:
        for direct_break in list(table.find_all("br", recursive=False)):
            direct_break.decompose()
        for row in table.find_all("tr"):
            for direct_break in list(row.find_all("br", recursive=False)):
                direct_break.decompose()

    if centered_tables:
        for table in restored_tables:
            if table.parent and table.parent.get("class") and "wh-center" in table.parent.get("class", []):
                continue
            centered = factory.new_tag("div")
            centered["class"] = "wh-center"
            centered["style"] = "text-align: center"
            table.wrap(centered)


def _restore_wowhead_markup_spell_table_cells(soup, *, base_url: str):
    """Restore Wowhead BBCode spell tokens that noscript renders as empty table cells."""
    if not BeautifulSoup:
        return
    spell_cells = []
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.markup.printHtml" not in text or "[spell=" not in text:
            continue
        for cell_markup in re.findall(r"\[td[^\]]*\](.*?)\[\\?/td\]", text, re.I | re.S):
            spell_match = re.search(r"\[spell=(\d+)([^\]]*)\]", cell_markup, re.I)
            if not spell_match:
                continue
            spell_id = spell_match.group(1)
            attrs = _decode_wowhead_markup_string(spell_match.group(2) or "")
            name_match = re.search(r"\btempname=\"(.*?)\"", attrs, re.I)
            name = _decode_wowhead_markup_string(name_match.group(1) if name_match else "") or "Spell {}".format(spell_id)
            spell_cells.append((spell_id, name))
    if not spell_cells:
        return

    factory = BeautifulSoup("", "html.parser")
    cell_index = 0
    for cell in soup.find_all("td"):
        if cell_index >= len(spell_cells):
            break
        if _clean_inline_text(cell.get_text(" ", strip=True)) or cell.find(["a", "img", "span"]):
            continue
        spell_id, name = spell_cells[cell_index]
        cell_index += 1
        link = factory.new_tag("a", href=urljoin(base_url, "/spell={}".format(spell_id)))
        link.string = name
        cell.append(link)


def _restore_wowhead_markup_diff_marks(soup):
    """Restore Wowhead [del]/[ins] diff markers from markup scripts onto fallback text.

    Wowhead's fallback HTML often contains only flattened text like ``Value: -5-1``
    while the script markup records ``Value: [del]-5[/del][ins]-1[/ins]``. Match
    those changed value runs by text and replace only the affected text node with
    ``<del>``/``<ins>`` markup before scripts are removed.
    """
    if not BeautifulSoup:
        return
    from bs4 import Comment

    segments = []
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.markup.printHtml" not in text or ("[del]" not in text and "[ins]" not in text):
            continue
        decoded = _decode_wowhead_markup_string(text)
        for match in re.finditer(r"([^\r\n\[]*?)(?:\[del\]([\s\S]*?)\[/del\])(?:\[ins\]([\s\S]*?)\[/ins\])?", decoded, re.I):
            old = _clean_inline_text(match.group(2) or "")
            new = _clean_inline_text(match.group(3) or "")
            prefix = _clean_inline_text(match.group(1) or "")
            if not old:
                continue
            # Keep a short label such as "Value:" or "Duration:" to avoid
            # matching unrelated occurrences of the same numeric value.
            label_match = re.search(r"([A-Za-z #/%()]+:\s*)$", prefix)
            label = _clean_inline_text(label_match.group(1) if label_match else "")
            plain = _clean_inline_text("{} {} {}".format(label, old, new))
            if len(plain.replace(" ", "")) < 2:
                continue
            segments.append({"label": label, "old": old, "new": new, "plain": plain})
    if not segments:
        return

    for seg in segments:
        wanted = seg["plain"].replace(" ", "")
        for text_node in list(soup.find_all(string=True)):
            if isinstance(text_node, Comment):
                continue
            parent = getattr(text_node, "parent", None)
            if not parent or parent.name in {"script", "style", "del", "ins"}:
                continue
            current = _clean_inline_text(str(text_node))
            if not current or wanted not in current.replace(" ", ""):
                continue
            restored = _build_diff_marked_fragment(str(text_node), seg)
            if not restored:
                continue
            fragment = BeautifulSoup(restored, "html.parser")
            text_node.replace_with(*list(fragment.contents))
            break


def _build_diff_marked_fragment(text: str, seg: Dict[str, str]) -> str:
    label = re.escape(seg.get("label") or "")
    old = re.escape(seg.get("old") or "")
    new = re.escape(seg.get("new") or "")
    if not old:
        return ""
    if seg.get("new"):
        pattern = r"({}\s*)({})(\s*)({})".format(label, old, new) if label else r"({})(\s*)({})".format(old, new)
    else:
        pattern = r"({}\s*)({})".format(label, old) if label else r"({})".format(old)
    match = re.search(pattern, text)
    if not match:
        return ""
    if seg.get("new"):
        if label:
            repl = "{}<del>{}</del>{}<ins>{}</ins>".format(html.escape(match.group(1)), html.escape(match.group(2)), html.escape(match.group(3)), html.escape(match.group(4)))
        else:
            repl = "<del>{}</del>{}<ins>{}</ins>".format(html.escape(match.group(1)), html.escape(match.group(2)), html.escape(match.group(3)))
    else:
        if label:
            repl = "{}<del>{}</del>".format(html.escape(match.group(1)), html.escape(match.group(2)))
        else:
            repl = "<del>{}</del>".format(html.escape(match.group(1)))
    return html.escape(text[:match.start()]) + repl + html.escape(text[match.end():])


def _decode_wowhead_markup_string(value: str) -> str:
    value = value or ""
    value = value.replace('\\"', '"').replace("\\/", "/")
    try:
        value = bytes(value, "utf-8").decode("unicode_escape")
    except Exception:
        pass
    return html.unescape(value).strip()


def normalize_blizzard_tracker_html_fragment(html_text: str) -> str:
    """Remove Discourse lightbox UI chrome while preserving article media/content."""
    if not html_text:
        return ""
    soup = BeautifulSoup(str(html_text), "html.parser")
    _clean_discourse_lightbox_meta(soup)
    return str(soup)


def _clean_discourse_lightbox_meta(root):
    """Remove only Discourse lightbox UI chrome, preserving article descendants."""
    for wrapper in root.select(".lightbox-wrapper"):
        for meta in wrapper.select(".meta"):
            meta.decompose()
        for svg in wrapper.find_all("svg"):
            use = svg.find("use")
            icon_href = ""
            if use is not None:
                icon_href = (use.get("href") or use.get("xlink:href") or "").strip()
            if "discourse-expand" in icon_href:
                svg.decompose()

        for anchor in wrapper.find_all("a"):
            classes = [name for name in (anchor.get("class") or []) if name != "lightbox"]
            img = anchor.find("img")
            if img is not None and "article-image-link" not in classes:
                classes.append("article-image-link")
            if classes:
                anchor["class"] = classes
            else:
                anchor.attrs.pop("class", None)

            image_url = (img.get("src") or "").strip() if img is not None else ""
            original_url = anchor.get("data-download-href") or anchor.get("href") or image_url
            if original_url:
                anchor["href"] = urljoin("https://us.forums.blizzard.com", original_url)
            anchor.attrs.pop("data-download-href", None)
            if img is not None and not anchor.get("title"):
                anchor["title"] = (img.get("alt") or "Image").strip() or "Image"
        wrapper.unwrap()

    for image_grid in root.select(".d-image-grid"):
        for paragraph in list(image_grid.find_all("p", recursive=False)):
            if paragraph.find(["img", "a", "div", "picture", "figure"]) and not _clean_inline_text(paragraph.get_text(" ", strip=True)):
                paragraph.unwrap()


def _sanitize_html_tag(tag, *, base_url: str):
    """Remove only executable behavior; preserve article markup and metadata."""

    url_attrs = {"href", "src", "poster", "data-source-src"}
    for attr in list(tag.attrs.keys()):
        attr_lower = attr.lower()
        value = tag.get(attr)
        if attr_lower.startswith("on"):
            del tag.attrs[attr]
            continue
        if attr_lower in {"srcdoc"}:
            del tag.attrs[attr]
            continue
        if attr_lower in url_attrs:
            raw_value = " ".join(value) if isinstance(value, list) else str(value or "")
            normalized = raw_value.strip()
            if not normalized:
                continue
            lowered = normalized.lower().lstrip()
            if lowered.startswith(("javascript:", "vbscript:")):
                del tag.attrs[attr]
                continue
            if lowered.startswith("data:") and not lowered.startswith(("data:image/", "data:video/", "data:audio/")):
                del tag.attrs[attr]
                continue
            # Keep data-source-src as source metadata for the image upload stage;
            # it may intentionally be relative and should not become the visible
            # URL until the uploader rewrites it.
            if attr_lower != "data-source-src":
                tag.attrs[attr] = urljoin(base_url, normalized)


def _normalize_html_inline_markup(root, *, base_url: str):
    """Normalize imported Markdown links and double-escaped entities in text nodes."""
    if not BeautifulSoup:
        return
    from bs4 import Comment
    from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode

    for text_node in list(root.find_all(string=True)):
        if isinstance(text_node, Comment):
            continue
        parent = getattr(text_node, "parent", None)
        if not parent or parent.name in {"script", "style", "code", "pre"}:
            continue
        raw = str(text_node)
        has_markdown_link = re.search(r"\[[^\]\r\n]+\]\([^)\r\n]+\)", raw)
        has_inline_bbcode = re.search(r"\[(?:del|ins|strike|s)(?:\s+[^\]]+)?\]", raw, re.I)
        if "&" not in raw and not has_markdown_link and not has_inline_bbcode:
            continue
        rendered = render_wowhead_bbcode(raw, base_url=base_url)
        if rendered == raw:
            continue
        fragment = BeautifulSoup(rendered, "html.parser")
        text_node.replace_with(*list(fragment.contents))


def _clean_html_fragment(html_text: str) -> str:
    html_text = re.sub(r"\n{3,}", "\n\n", html_text or "")
    return html_text.strip()


def normalize_wowhead_html_fragment(html_text: str) -> str:
    if not html_text or not BeautifulSoup:
        return _clean_html_fragment(html_text)
    soup = BeautifulSoup(html_text, "html.parser")
    from botend.services.wowhead_bbcode_renderer import render_wowhead_bbcode

    for token in list(soup.select("span.wh-unsupported-token")):
        if token.find_parent("span", class_="wh-unsupported-token"):
            continue
        raw = token.get_text("", strip=True)
        if not re.fullmatch(r"\[youtube=[A-Za-z0-9_-]{11}(?:\s+[^\]]*)?\]", raw, re.I):
            continue
        rendered = BeautifulSoup(
            render_wowhead_bbcode(raw, base_url="https://www.wowhead.com/"),
            "html.parser",
        )
        token.replace_with(*list(rendered.contents))

    _normalize_wowhead_inline_breaks(soup)
    return _clean_html_fragment(soup.decode_contents())


def _node_inline_text(node) -> str:
    text = node.get_text(" ", strip=True) if hasattr(node, "get_text") else str(node)
    return _clean_inline_text(text)


def _clean_inline_text(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,.;:!?%)\]}>])", r"\1", text)
    text = re.sub(r"([([{<])\s+", r"\1", text)
    text = re.sub(r"(\d+)\s*/\s*(\d+)", r"\1/\2", text)
    text = re.sub(r"\s+([.。])", r"\1", text)
    return text.strip()


def _normalize_wowhead_inline_breaks(root):
    for tag in root.select(".advertisement, .ad, .heading-size, .heading-permalink"):
        tag.decompose()

    block_tags = {
        "address", "article", "aside", "blockquote", "div", "dl", "fieldset", "figcaption", "figure",
        "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
        "nav", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
    }

    noisy_boundary_tags = block_tags - {"table", "tbody", "tfoot", "thead", "tr", "td", "th"}

    # Wowhead uses breaks around lists and ordinary block wrappers as spacing
    # noise, but breaks around tables can be intentional article layout.
    for tag in root.find_all(["li", "td", "th", "blockquote", "div"]):
        if tag is root:
            continue
        _trim_edge_breaks(tag)

    for centered in list(root.select(".wh-center")):
        has_content = bool(_clean_inline_text(centered.get_text(" ", strip=True)))
        has_structure = bool(centered.find(["img", "picture", "video", "iframe", "table", "a"]))
        if not has_content and not has_structure:
            centered.decompose()

    changed = True
    while changed:
        changed = False
        for br in list(root.find_all("br")):
            prev_sig = _significant_sibling(br, previous=True)
            next_sig = _significant_sibling(br, previous=False)
            if prev_sig is not None and getattr(prev_sig, "name", None) in noisy_boundary_tags:
                br.decompose()
                changed = True
                continue
            if next_sig is not None and getattr(next_sig, "name", None) in noisy_boundary_tags:
                br.decompose()
                changed = True
                continue


def _trim_edge_breaks(tag):
    while True:
        first = _significant_child(tag, first=True)
        if first is None or getattr(first, "name", None) != "br":
            break
        first.decompose()
    while True:
        last = _significant_child(tag, first=False)
        if last is None or getattr(last, "name", None) != "br":
            break
        last.decompose()


def _significant_child(tag, *, first: bool):
    children = list(getattr(tag, "children", []) or [])
    if not first:
        children = list(reversed(children))
    for child in children:
        if getattr(child, "name", None) is None and not str(child).strip():
            continue
        return child
    return None


def _significant_sibling(node, *, previous: bool):
    sibling = node.previous_sibling if previous else node.next_sibling
    while sibling is not None:
        if getattr(sibling, "name", None) is None and not str(sibling).strip():
            sibling = sibling.previous_sibling if previous else sibling.next_sibling
            continue
        return sibling
    return None


def _append_text_block(blocks: List[Dict[str, Any]], block_type: str, text: str, **extra):
    text = _clean_plain_text(html.unescape(text or ""))
    if not text:
        return
    block = {"type": block_type, "text": text}
    block.update(extra)
    blocks.append(block)


def _clean_plain_text(text: str) -> str:
    text = re.sub(r"\r", "", text or "")
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join([line for line in lines if line]).strip()


def _dedupe_blocks(blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    result = []
    previous_key = None
    for block in blocks:
        if block.get("type") in TEXT_BLOCK_TYPES:
            key = (block.get("type"), block.get("text"))
        else:
            key = (block.get("type"), block.get("url"))
        if key == previous_key:
            continue
        previous_key = key
        result.append(block)
    return result
