import copy
import html
import json
import re
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from itertools import islice
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import unquote, urljoin, urlsplit

from botend.constants.wow import CLASS_SPEC_MAP
from botend.services.wowhead_tables import repair_wowhead_tables
from botend.services.wowhead_bbcode_renderer import (
    ENTITY_TAGS,
    INLINE_BBCODE,
    WOWHEAD_CLOSING_TAG,
    clean_wowhead_text_escapes,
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
    for token in soup.select(".wh-unsupported-token, .wh-inline-symbol, .wh-media-placeholder, .blizzard-video-link"):
        token.extract()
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


def extract_structured_article(
    html_text: str, *, base_url: str = "", source: str = "", materialize_tooltips: bool = True, req=None, archive_source=False,
) -> List[Dict[str, Any]]:
    if not html_text or not BeautifulSoup:
        return []
    soup = BeautifulSoup(html_text, "html.parser")
    entities = None
    branch = ""
    if source == "wowhead":
        if materialize_tooltips:
            from botend.services.wow_news_glossary_service import resolve_article_game_version

            meta = soup.find("meta", property="og:title")
            heading = soup.find(["h1", "title"])
            branch = _wowhead_markup_branch(soup) or resolve_article_game_version(SimpleNamespace(
                source=source, url=base_url,
                title=(meta.get("content") if meta else "") or (heading.get_text(" ", strip=True) if heading else ""),
            ))
        from .wowhead_source import archive_body, prepare_body
        entities = _wowhead_fallback_entity_metadata(soup, base_url=base_url)
        original = _select_article_root(soup, source="wowhead")
        if original is not None:
            from .wowhead_models import replace_model_frames
            replace_model_frames(original, base_url)
            prepare_body(soup, original)
            if archive_source:
                archive_body(original, base_url, entities=entities, branch=branch, soup=soup)
        rendered_print_html = _materialize_wowhead_print_html(soup, base_url=base_url, entities=entities,
                                                             model_branch=branch)
        if not rendered_print_html:
            _restore_wowhead_markup_screenshots(soup, base_url=base_url)
            _restore_wowhead_markup_item_table_cells(soup, base_url=base_url)
            _restore_wowhead_markup_spell_table_cells(soup, base_url=base_url)
            _restore_wowhead_markup_diff_marks(soup)
    for tag in soup(["script"]):
        tag.decompose()

    root = original if source == "wowhead" else _select_article_root(soup, source=source)
    if not root:
        return []

    if source == "blizzard_tracker":
        _clean_discourse_lightbox_meta(root)

    block = _html_block(root, base_url=base_url, entities=entities, tooltip_branch=branch, req=req)
    if block:
        return [block]
    if source == "wowhead":
        return []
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
        # 正文目标可能由容器外脚本填充，不能让较长的导航 .text 抢走空容器。
        for selector in (".news-post-content, .news-post-text, .article-content",
                         "#blog-post .text, #news-post .text, .news-post .text, .blog-post .text", "article"):
            roots = soup.select(selector)
            if roots:
                return max(roots, key=lambda el: len(el.get_text(" ", strip=True)))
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
    for node_index, text_node in enumerate(_translatable_html_text_nodes(soup)):
        original = _clean_inline_text(str(text_node))
        if translated_by_node_index is not None:
            translated = translated_by_node_index.get(node_index)
        else:
            translated = translated_by_original.get(original)
            if not translated and queue_index < len(translated_queue):
                translated = translated_queue[queue_index]
                queue_index += 1
        if translated:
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


_INLINE_TAGS = frozenset("a span b strong em i u s del ins mark sup sub".split())
_BLOCK_BOUNDARIES = frozenset(
    "address article aside blockquote br dd details div dl dt figcaption figure footer header "
    "h1 h2 h3 h4 h5 h6 hr li main nav ol p pre section summary table tbody td tfoot th thead tr ul".split()
)
_OPAQUE_TAGS = {"script", "style", "iframe", "form", "noscript", "svg", "path", "title", "code", "pre", "template"}
_OPAQUE_CLASSES = {"wh-unsupported-token", "wh-inline-symbol", "wh-media-placeholder", "wh-money", "wh-external-embed",
                   "wh-model-source"}
INLINE_MARK = re.compile(r"⟦(/?TAG|ATOM)_(\d+)⟧")
_BRACKET_MARK = re.compile(r"⟦[^⟦⟧]*⟧")
_ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:[-'’][A-Za-z]+)*")
_NON_PROSE_ENGLISH = {"ap", "aoe", "dps", "hps", "ms", "npc", "ptr", "pve", "pvp", "sp", "wow"}
_SHORT_ENGLISH_WORDS = {"an", "as", "at", "be", "by", "do", "in", "is", "of", "on", "or", "to", "up"}
_NUMBER = re.compile(
    r"(?:(?<![0-9])[+−-])?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|(?<![0-9])\.[0-9]+)"
)
# 英文单位可紧贴中文，但不能截取英文单词或标识符的前缀。
_EN_END = r"(?![A-Za-z0-9_])"
_UNIT = re.compile(
    r"\s*(?:-\s*(?=[A-Za-z]))?(?:(?P<percent>%)"
    rf"|(?P<ms>(?:milliseconds?|ms){_EN_END}|毫秒)"
    rf"|(?P<seconds>sec(?:ond)?s?{_EN_END}|秒(?:钟)?)"
    rf"|(?P<minutes>min(?:ute)?s?{_EN_END}|分钟|分(?=\s*(?:[0-9]|半)))"
    rf"|(?P<hours>(?:hour|hr)s?{_EN_END}|小时)|(?P<days>days?{_EN_END}|天)"
    rf"|(?P<months>months?{_EN_END}|个\s*月)"
    rf"|(?P<yards>(?:yard|yd)s?{_EN_END}|码)|(?P<meters>met(?:er|re)s?{_EN_END}|米))", re.I,
)
_TIME_UNITS = ("months", "days", "hours", "minutes", "seconds", "ms")
_MAGNITUDE = re.compile(
    r"k\b|\s*(?:thousand\b|million\b|billion\b|百万|十亿|千|万|亿)", re.I | re.ASCII,
)
_MAGNITUDE_POWERS = {
    "k": 3, "thousand": 3, "千": 3, "万": 4, "million": 6, "百万": 6,
    "亿": 8, "billion": 9, "十亿": 9,
}
_MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
)
_MONTH_NUMBERS = {key: str(index) for index, name in enumerate(_MONTH_NAMES, 1) for key in (name, name[:3])}
_MONTH_NUMBERS["sept"] = _MONTH_NUMBERS["september"]
_ENGLISH_MONTH = re.compile(
    r"\b(?:M(?i:ay)|(?i:" + "|".join(name for name in _MONTH_NAMES if name != "may") + r"))\b"
    r"|\b(?i:sept|" + "|".join(name[:3] for name in _MONTH_NAMES if name != "may") + r")\b"
)
_MONTH_BEFORE_DATE = re.compile(r"\.?\s+(?:the\s+)?[0-9]", re.I)
_MONTH_AFTER_DAY = re.compile(r"\b(?:0?[1-9]|[12][0-9]|3[01])(?:st|nd|rd|th)?\s+(?:of\s+)?$", re.I)
_MONTH_CONTEXT = (
    r"\b(?i:in|by|during|from|between|since|until|before|after|through"
    r"|begins?|starts?|ends?|returns?|resumes?|opens?|closes?|launch(?:es)?)\s+(?:(?i:early|mid|late)[\s-]+)?"
)
_MONTH_PHRASE_END = (
    r"(?=\s*(?:[,;.!?()]|$|(?i:(?:this|next|last)\s+year|(?:of\s+)?[0-9]{4}"
    r"|at|with|when|while|and|or)\b))"
)
_MONTH_LIST = re.compile(
    _MONTH_CONTEXT + r"(?P<months>(?:" + _ENGLISH_MONTH.pattern + r")"
    r"(?:\.?(?:\s*,\s*(?:(?i:and|or)\s+)?|\s+(?i:and|or|to|through)\s+|\s*[-–—]\s*)"
    r"(?:" + _ENGLISH_MONTH.pattern + r"))+)" + _MONTH_PHRASE_END,
)
_MONTH_SINGLE = re.compile(_MONTH_CONTEXT + "$")
_MONTH_END = re.compile(_MONTH_PHRASE_END)
_CARDINAL_WORDS = dict(zip("one two three four five six seven eight nine ten".split(), map(str, range(1, 11))))
_ORDINAL_WORDS = dict(zip("first second third fourth fifth sixth seventh eighth ninth tenth".split(),
                          map(str, range(1, 11))))
_CARDINAL_HAN = dict(zip("一二三四五六七八九十", map(str, range(1, 11))))
_CARDINAL_HAN["两"] = "2"
_CHARGE_WORDS = {**_CARDINAL_WORDS, "both": "2"}
_ENGLISH_CHARGES = re.compile(r"\b(" + "|".join(_CHARGE_WORDS) + r")\s+charges?\b", re.I)
_HAN_CHARGE_COUNT = r"(?<![一二两三四五六七八九十百千万零〇])([一二两三四五六七八九十])"
_HAN_CHARGES = re.compile(_HAN_CHARGE_COUNT + r"\s*(?:层(?:[\u3400-\u9fff]+的)?|次)?\s*充能")
_HAN_USES = re.compile(_HAN_CHARGE_COUNT + r"\s*次\s*(?:使用|施放)|(?:使用|施放)\s*" + _HAN_CHARGE_COUNT + r"\s*次(?!\s*充能)")
_ENGLISH_COMPONENT_VALUE = r"(?:[0-9]+|" + "|".join(_CARDINAL_WORDS) + r")"
_ENGLISH_COUNT_COMPONENT = re.compile(
    rf"\b(?P<first>{_ENGLISH_COMPONENT_VALUE})\s+from\s+[^,;().!?]+"
    rf"(?=[,;]\s*(?:and\s+)?(?P<second>{_ENGLISH_COMPONENT_VALUE})\s+from\b)", re.I,
)
_HAN_COMPONENT_VALUE = r"(?<![一二两三四五六七八九十百千万零〇0-9])(?:[0-9]+|[一二两三四五六七八九十])"
_HAN_COUNT_COMPONENT = re.compile(
    rf"(?P<first>{_HAN_COMPONENT_VALUE})\s*(?P<unit>[个点层])[^,;().。!?]*"
    rf"(?=[,;][^,;().。!?0-9]*?(?P<second>{_HAN_COMPONENT_VALUE})\s*(?P=unit))",
)
_HAN_SEASON = re.compile(r"第\s*([一二两三四五六七八九十])\s*赛季")
_ENGLISH_SEASON = re.compile(r"\b(" + "|".join(_ORDINAL_WORDS) + r")\s+season\b", re.I)
_INTERVAL = re.compile(r"(?:\b(?:every|per)\s+|(?:每(?:隔)?|间隔)\s*)$", re.I)
_DURATION = re.compile(
    r"(?:\b(?:for|lasts?|lasting|duration of|over|within)\s+"
    r"|(?:持续(?:时间[为是])?|维持|长达|为期|历时|存在)\s*"
    r"|(?:昏迷|眩晕|击晕|沉默|定身|缠绕|恐惧|惊恐|魅惑|迷惑|困惑|瘫痪|冰冻|冻结|减速|"
    r"禁锢|囚禁|睡眠|沉睡|致盲|缴械|封印|放逐|压制|打断|免疫|无敌|隐身|潜行|变形|迷失方向|"
    r"站立(?:不动)?|原地站立|静止(?:不动)?|停留|等待)"
    r"\s*(?:(?:目标|玩家|其)\s*)?(?:(?:在原地|原地)\s*)?)$",
    re.I,
)
_DAMAGE_ROLE = re.compile(
    r"(?P<received>\bdamage taken\b|(?:承受|受到|所受)的?伤害)|"
    r"(?P<dealt>\bdamage dealt\b|(?:造成|所造成)的?伤害)", re.I,
)
_DAMAGE_CLAUSE_BREAK = re.compile(r"(?<![0-9]),|,(?![0-9])|[;；。!！?？()]")
_DAMAGE_SHARE = re.compile(r"\s*%\s*(?:of\s+(?:(?:the|all|your|their)\s+)?|的\s*)$", re.I)
_DAMAGE_QUALIFIER = re.compile(r"\s*\(([^()]*)\)")
_DAMAGE_PREVIOUS_VALUE = re.compile(
    r"\b(?:previously|formerly|(?:down|up)\s+from)\b"
    r"|\bwas(?=\s+(?:(?:about|approximately|a|an)\s+)?[0-9.+−-])"
    r"|(?:原为|原本|此前|之前|原先|旧值|原(?=\s*(?:[0-9]|百分之)))", re.I,
)
_DAMAGE_CURRENT_VALUE = re.compile(
    r"\b(?:now|currently)\b|(?:现为|现在|目前|当前|现降低|现提高|降至|提高至|变为|改为)", re.I,
)
_DAMAGE_CONTINUATION = re.compile(r"^\s*(?:(?:and|but)\s+|[并而]\s*)?(?:(?:it\s+)?(?:is|are)\s+)?", re.I)
_DAMAGE_CHANGE_FROM = re.compile(
    r"\b(?:increase|reduce|raise|lower|change)(?:d|s)?\s+from\s*$|(?:从|由)\s*(?:百分之)?$", re.I,
)
_DAMAGE_CHANGE_TO = re.compile(
    r"\s*(?:to\s+|(?:提高到|降低到|提高至|降低至|降至|升至|变为|改为)\s*(?:百分之)?\s*)$", re.I,
)
_DAMAGE_PERCENT_SUFFIX = re.compile(r"\s*%")
_DAMAGE_SENTENCE_END = re.compile(r"\([^()]*\)|(?P<boundary>[;；。!！?？]|\.(?![0-9]))")
_HAN_SET_SUFFIX = r"(?:件套|(?:-\s*)?套装|(?P<short>件)(?=\s*(?:效果|加成|[-—–:：;,，；。.!?、/]|$)))"
_SET_PIECES = re.compile(
    rf"(?:(?-i:pcs?){_EN_END}|p{_EN_END}(?!\.\s*m{_EN_END})|\s*(?:pcs?\s+set{_EN_END}|-\s*pieces?{_EN_END}|"
    rf"pieces?\s+(?:set|bonus){_EN_END}|-\s*set(?:\s+bonus)?{_EN_END}|{_HAN_SET_SUFFIX}))", re.I,
)
_WRITTEN_SET_PIECES = re.compile(rf"(?<![一二三四五六七八九十百千])([两二四])(?=\s*{_HAN_SET_SUFFIX})")
_HAN_IMPLICIT_INTERVAL = re.compile(
    r"每(?:隔)?\s*(?:(?P<seconds>秒(?:钟)?)|(?P<minutes>分钟)|(?P<hours>小时)|(?P<days>天))"
)
_ENGLISH_MULTIPLIER_WORDS = re.compile(
    r"\b(?:(?P<double>doubles?|doubled|doubling)|(?P<triple>triples?|tripled|tripling))\b", re.I,
)
_HAN_EXPLICIT_MULTIPLIER = re.compile(r"(?<![0-9])([23])\s*倍")


def _skip_html_translation(tag):
    return (tag.name in _OPAQUE_TAGS or tag.has_attr("hidden")
            or tag.get("aria-hidden") == "true" or bool(_OPAQUE_CLASSES.intersection(tag.get("class", ()))))


def _translatable_html_text_nodes(soup):
    from bs4 import NavigableString

    for node in soup.find_all(string=True):
        if type(node) is NavigableString and _clean_inline_text(str(node)) and not any(
            _skip_html_translation(tag) for tag in node.parents
        ):
            yield node


def _number_facts(text, *, components=True, charge_uses=False, implicit_interval_units=(), short_sets=True):
    if short_sets and '件' in text:
        # 保留“<strong>2件</strong>使……”中标签结束所表示的分隔。
        text = re.sub(r"件(?=\s*⟦/TAG_)", "件:", text)
    text = unicodedata.normalize("NFKC", INLINE_MARK.sub(" ", text))
    facts = Counter()
    listed_months = {month.start() for phrase in _MONTH_LIST.finditer(text)
                     for month in _ENGLISH_MONTH.finditer(text, *phrase.span("months"))}
    for month in _ENGLISH_MONTH.finditer(text):
        left, right = text[:month.start()], text[month.end():]
        standalone = not left.strip() and not right.strip() and month[0].lower() in _MONTH_NAMES
        if standalone or month.start() in listed_months or _MONTH_BEFORE_DATE.match(right) or (
            _MONTH_END.match(right) and (_MONTH_AFTER_DAY.search(left) or _MONTH_SINGLE.search(left))
        ):
            facts[_MONTH_NUMBERS[month[0].lower()], "month", ""] += 1
    for pattern, words in ((_ENGLISH_COUNT_COMPONENT, _CARDINAL_WORDS), (_HAN_COUNT_COMPONENT, _CARDINAL_HAN)):
        if not components and pattern is _HAN_COUNT_COMPONENT:
            continue
        counts = {match.start(group): match[group].lower()
                  for match in pattern.finditer(text) for group in ("first", "second")}
        facts.update((words[count], "", "") for count in counts.values() if count in words)
    facts.update((_CHARGE_WORDS[word.lower()], "", "") for word in _ENGLISH_CHARGES.findall(text))
    facts.update((_CARDINAL_HAN[count], "", "") for count in _HAN_CHARGES.findall(text))
    if charge_uses:
        facts.update((_CARDINAL_HAN[a or b], "", "") for a, b in _HAN_USES.findall(text))
    facts.update((_CARDINAL_HAN[count], "", "") for count in _HAN_SEASON.findall(text))
    facts.update((_ORDINAL_WORDS[match[1].lower()], "", "") for match in _ENGLISH_SEASON.finditer(text))
    facts.update(("4" if match[1] == "四" else "2", "set_pieces", "")
                 for match in _WRITTEN_SET_PIECES.finditer(text) if short_sets or not match["short"])
    if implicit_interval_units:
        for match in _HAN_IMPLICIT_INTERVAL.finditer(text):
            if match.lastgroup in implicit_interval_units:
                facts["1", match.lastgroup, "interval"] += 1
    compound = None
    for number in _NUMBER.finditer(text):
        left, right = text[:number.start()], text[number.end():]
        unit_match = _UNIT.match(right)
        unit = unit_match.lastgroup if unit_match else ""
        after_unit = right[unit_match.end():] if unit_match else right
        value = _normalized_number(number[0])
        if left.rstrip().endswith("百分之"):
            unit = "percent"
        elif not unit and value in _MONTH_NUMBERS.values() and re.match(r"\s*月", right):
            unit = "month"
        elif not unit and (pieces := _SET_PIECES.match(right)) and (short_sets or not pieces["short"]):
            unit = "set_pieces"
        elif not unit and (magnitude := _MAGNITUDE.match(right)):
            value = _normalized_number(number[0], _MAGNITUDE_POWERS[magnitude[0].strip().lower()])
        role = ""
        if unit in _TIME_UNITS:
            if _INTERVAL.search(left):
                role = "interval"
            elif _DURATION.search(left) or re.match(r"\s*(?:内|期间)", after_unit):
                role = "duration"
            elif compound and _TIME_UNITS.index(unit) > _TIME_UNITS.index(compound[0]) and re.fullmatch(
                r"\s*(?:and\s+|零\s*)?", text[compound[2]:number.start()], re.I,
            ):
                role = compound[1]
            compound = (unit, role, number.end() + unit_match.end())
        else:
            compound = None
        half = unit in _TIME_UNITS and re.match(r"\s*半", after_unit)
        facts[value, unit, role + ("half" if half else "")] += 1
    return facts


def _normalized_number(value, magnitude=0):
    # format 保留所有有效位，不受 Decimal 当前精度上下文的舍入影响。
    decimal = Decimal(value.replace(",", "").replace("−", "-"))
    if magnitude:
        sign, digits, exponent = decimal.as_tuple()
        decimal = Decimal((sign, digits, exponent + magnitude))
    fixed = format(decimal, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def has_matching_numbers(source, translated):
    return number_fact_mismatch(source, translated) is None


def _fact_delta(expected, actual):
    return {
        "missing": list(islice((expected - actual).elements(), 4)),
        "extra": list(islice((actual - expected).elements(), 4)),
    }


def number_fact_mismatch(source, translated):
    """按校验使用的相同口径返回差异，每侧最多保留四个数值事实。"""
    # 仅在原文确有分项来源时解析中文分项，避免把普通量词“一个……，一个……”当成两项。
    plain_source = INLINE_MARK.sub(" ", source)
    components = bool(_ENGLISH_COUNT_COMPONENT.search(plain_source) or _HAN_COUNT_COMPONENT.search(source))
    charges = bool(_ENGLISH_CHARGES.search(source) or re.search(r"\d+\s+charges?\b", source, re.I))
    source_facts = _number_facts(source)
    implicit_interval_units = frozenset(
        unit for value, unit, role in source_facts if value == "1" and role == "interval" and unit in _TIME_UNITS
    )
    translated_facts = _number_facts(
        translated,
        components=components,
        charge_uses=charges,
        implicit_interval_units=implicit_interval_units,
        # 普通物品数量也用“件”，仅原文有套装件数时接受这种简写。
        short_sets=any(unit == "set_pieces" for _, unit, _ in source_facts),
    )
    if source_facts != translated_facts:
        # 英文动词 doubles/triples 常译为中文 “2倍”/“3倍”，仅抵消与动词数量匹配的额外倍数字。
        verbal_counts = Counter(
            "2" if match.lastgroup == "double" else "3"
            for match in _ENGLISH_MULTIPLIER_WORDS.finditer(plain_source)
        )
        if verbal_counts:
            han_multipliers = Counter(_HAN_EXPLICIT_MULTIPLIER.findall(INLINE_MARK.sub(" ", translated)))
            adjusted = Counter(translated_facts)
            for digit, verbal_total in verbal_counts.items():
                key = (digit, "", "")
                excess = adjusted[key] - source_facts[key]
                cancel = min(verbal_total, han_multipliers[digit], max(0, excess))
                if cancel > 0:
                    adjusted[key] -= cancel
                    if adjusted[key] <= 0:
                        del adjusted[key]
            translated_facts = adjusted
    if source_facts != translated_facts:
        return _fact_delta(source_facts, translated_facts)
    expected = _damage_percentages(source)
    if expected:
        actual = _damage_percentages(translated)
        if expected != actual and (actual or len({(role, age) for role, age, _ in expected}) > 1):
            return {"damage_mismatch": _fact_delta(expected, actual)}
    return None


def _damage_percentages(text):
    text = unicodedata.normalize("NFKC", INLINE_MARK.sub(" ", text))
    roles = list(_DAMAGE_ROLE.finditer(text))
    facts = Counter()
    for index, role in enumerate(roles):
        end = roles[index + 1].start() if index + 1 < len(roles) else len(text)
        start = roles[index - 1].end() if index else 0
        share = next((match for match in _NUMBER.finditer(text, start, role.start())
                      if _DAMAGE_SHARE.fullmatch(text[match.end():role.start()])), None)
        boundary = next((match for match in _DAMAGE_SENTENCE_END.finditer(text, role.end(), end)
                         if match.lastgroup == "boundary"), None)
        if boundary:
            end = boundary.start()
        rates = _damage_role_rates(text[role.end():end])
        if share:
            rates["current"] = _normalized_number(share[0])
        for age, value in rates.items():
            facts[role.lastgroup, age, value] += 1
    return facts


def _damage_clause_rates(text):
    rates = {}
    for index, clause in enumerate(_DAMAGE_CLAUSE_BREAK.split(text)):
        match = _NUMBER.search(clause)
        if not match or (percent_end := _damage_percent_end(clause, match)) is None:
            continue
        following = _NUMBER.search(clause, percent_end)
        value_start = _DAMAGE_CONTINUATION.match(clause).end()
        next_start = percent_end + _DAMAGE_CONTINUATION.match(clause[percent_end:]).end()
        previous = _DAMAGE_PREVIOUS_VALUE.match(clause, value_start) or (
            not following and not clause[value_start:match.start()].strip()
            and _DAMAGE_PREVIOUS_VALUE.match(clause, next_start)
        )
        if previous:
            age = "previous"
        elif index == 0 or _DAMAGE_CURRENT_VALUE.match(clause, value_start):
            age = "current"
        else:
            continue
        value = _normalized_number(match[0])
        if following and _damage_percent_end(clause, following) is not None:
            between = clause[percent_end:following.start()]
            next_value = _normalized_number(following[0])
            if _DAMAGE_CHANGE_FROM.search(clause[:match.start()]) and _DAMAGE_CHANGE_TO.fullmatch(between):
                rates.setdefault("previous", value)
                rates.setdefault("current", next_value)
                continue
            if age == "current" and _DAMAGE_PREVIOUS_VALUE.match(clause, next_start):
                rates.setdefault("previous", next_value)
            elif age == "previous" and _DAMAGE_CURRENT_VALUE.match(clause, next_start):
                rates.setdefault("current", next_value)
        rates.setdefault(age, value)
    return rates


def _damage_percent_end(clause, number):
    suffix = _DAMAGE_PERCENT_SUFFIX.match(clause, number.end())
    if suffix:
        return suffix.end()
    if clause[:number.start()].rstrip().endswith("百分之"):
        return number.end()


def _damage_role_rates(text):
    rates = _damage_clause_rates(_DAMAGE_QUALIFIER.sub(" ", text))
    leading_rates = {}
    for qualifier in _DAMAGE_QUALIFIER.finditer(text):
        prefix = _DAMAGE_QUALIFIER.sub("", text[:qualifier.start()])
        if _DAMAGE_CLAUSE_BREAK.search(prefix):
            break
        qualified = _damage_clause_rates(qualifier[1])
        if not prefix.strip():
            for age, value in qualified.items():
                leading_rates.setdefault(age, value)
        elif "previous" in qualified:
            # 后置括号可能包含其他数值，仅采用明确标为原值的百分比。
            rates.setdefault("previous", qualified["previous"])
    return rates | leading_rates


def _inline_structure(text, diff_tags):
    stack, topology, values, text_tags = [], {}, {}, set()
    for mark in INLINE_MARK.finditer(text):
        kind, ident = mark.groups()
        ident = int(ident)
        if kind == "/TAG":
            if not stack or stack[-1][0] != ident:
                return None
            _, start = stack.pop()
            inside = text[start:mark.start()]
            if INLINE_MARK.sub("", inside).strip():
                text_tags.add(ident)
            if ident in diff_tags:
                values[ident] = _number_facts(inside)
        else:
            topology[kind, ident] = stack[-1][0] if stack else None
            if kind == "TAG":
                stack.append((ident, mark.end()))
    if stack:
        return None
    return topology, values, text_tags


@dataclass
class HtmlTranslationSegment:
    nodes: list
    parts: list
    tags: dict
    visible_text: str
    source: str

    @property
    def has_markup(self):
        return bool(self.tags)

    def accepts(self, translated):
        source = self.source
        if Counter(_BRACKET_MARK.findall(source)) != Counter(_BRACKET_MARK.findall(translated)):
            return False
        residue = _BRACKET_MARK.sub("", translated)
        if "⟦" in residue or "⟧" in residue:
            return False
        diff_tags = {ident for ident, tag in self.tags.items() if tag.name in {"del", "ins"}}
        expected = _inline_structure(source, diff_tags)
        return (expected is not None and len(expected[0]) == len(self.tags)
                and expected == _inline_structure(translated, diff_tags)
                and has_matching_numbers(source, translated))

    def fallback_parts(self):
        from bs4 import NavigableString

        return [(index, _clean_inline_text(part)) for index, part in enumerate(self.parts)
                if isinstance(part, NavigableString) and _has_english_prose(part)]

    @staticmethod
    def accepts_fallback_part(source, translated):
        return (bool(re.search(r"[\u3400-\u9fff]", translated)) and not _has_english_prose(translated)
                and has_matching_numbers(source, translated))

    def join_fallback(self, translations):
        if any(index not in translations or not self.accepts_fallback_part(source, translations[index])
               for index, source in self.fallback_parts()):
            return ""
        parts = list(self.parts)
        for index, value in translations.items():
            raw = parts[index]
            parts[index] = raw[:len(raw) - len(raw.lstrip())] + value + raw[len(raw.rstrip()):]
        return _clean_inline_text("".join(parts))

    def apply(self, translated, soup):
        from bs4 import NavigableString

        fragment = soup.new_tag("div")
        output, pos = [fragment], 0
        for mark in INLINE_MARK.finditer(translated):
            output[-1].append(NavigableString(translated[pos:mark.start()]))
            kind, ident = mark.groups()
            if kind == "/TAG":
                output.pop()
            else:
                tag = copy.copy(self.tags[int(ident)])
                if kind == "TAG":
                    tag.clear()
                output[-1].append(tag)
                if kind == "TAG":
                    output.append(tag)
            pos = mark.end()
        output[-1].append(NavigableString(translated[pos:]))
        first, last = self.nodes[0], self.nodes[-1]
        prefix = str(first)[:len(first) - len(first.lstrip())] if isinstance(first, NavigableString) else ""
        suffix = str(last)[len(last.rstrip()):] if isinstance(last, NavigableString) else ""
        first.replace_with(prefix, *list(fragment.contents), suffix)
        for node in self.nodes[1:]:
            node.extract()


def _has_english_prose(text):
    return any(word not in _NON_PROSE_ENGLISH and (len(word) >= 3 or word in _SHORT_ENGLISH_WORDS)
               for word in _ENGLISH_WORD.findall(text.lower()))


def _html_inline_runs(parent):
    from bs4 import NavigableString

    current = []
    for node in parent.contents:
        if type(node) is NavigableString:
            current.append(node)
        elif getattr(node, "name", None):
            if node.name not in _BLOCK_BOUNDARIES and (
                _skip_html_translation(node) or node.name == "img"
                or (node.name in _INLINE_TAGS and not node.find(
                    _BLOCK_BOUNDARIES - {"br"} if node.name in {"del", "ins"} else _BLOCK_BOUNDARIES
                ))
            ):
                current.append(node)
            else:
                if current:
                    yield current
                    current = []
                if not _skip_html_translation(node):
                    yield from _html_inline_runs(node)
    if current:
        yield current


def html_block_translation_segments(html_text):
    """以块边界和换行划分正文，内联元素只在模型请求中替换为占位符。"""
    from bs4 import NavigableString

    soup = BeautifulSoup(html_text or "", "html.parser")
    _normalize_wowhead_tree(soup)
    segments = []
    for run in _html_inline_runs(soup):
        parts, tags = [], {}

        def serialize(node):
            if type(node) is NavigableString:
                parts.append(node)
                return
            ident = len(tags) + 1
            tags[ident] = node
            if _skip_html_translation(node) or not node.get_text(strip=True):
                parts.append(f"⟦ATOM_{ident}⟧")
            else:
                parts.append(f"⟦TAG_{ident}⟧")
                for child in node.children:
                    serialize(child)
                parts.append(f"⟦/TAG_{ident}⟧")

        for node in run:
            serialize(node)
        text = _clean_inline_text("".join(str(part) for part in parts if isinstance(part, NavigableString)))
        if re.search(r"[^\W\d_]", text):
            source = _clean_inline_text("".join(parts))
            segments.append(HtmlTranslationSegment(run, parts, tags, text, source))
    return soup, segments


def apply_html_block_translations(block, soup, segments, translations):
    for segment, translation in zip(segments, translations):
        if translation:
            segment.apply(translation, soup)
    return {**block, "html": str(soup), "original_html": block["html"]}


def _html_block(root, *, base_url: str, entities=None, tooltip_branch="", req=None) -> Dict[str, Any]:
    cloned = copy.copy(root)
    for tag in cloned.find_all(["script"]):
        tag.decompose()
    for tag in cloned.find_all("noscript"):
        tag.unwrap()
    allowed_image_check = None
    if entities is not None:
        from botend.services.article_image_service import wowhead_image_allowed
        allowed_image_check = lambda url: wowhead_image_allowed(url, include_managed=True)
    _restore_empty_image_links(cloned, base_url=base_url, allowed_check=allowed_image_check)
    for tag in cloned.find_all(True):
        _sanitize_html_tag(tag, base_url=base_url)
    if entities is not None:
        _normalize_wowhead_tree(
            cloned, base_url=base_url, entities=entities, tooltip_branch=tooltip_branch, req=req,
        )
    else:
        _normalize_html_inline_markup(cloned, base_url=base_url)

    html_text = _clean_html_fragment(cloned.decode_contents())
    if not html_text:
        return {}
    return {"type": "html", "html": html_text}


def _is_image_url(value: str) -> bool:
    path = urljoin("", value or "").split("?", 1)[0].lower()
    return bool(re.search(r"\.(?:png|jpe?g|webp|gif)$", path))


def _restore_empty_image_links(root, *, base_url: str, allowed_check=None):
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
        if _is_image_url(absolute_href) and (allowed_check is None or allowed_check(absolute_href)):
            img = factory.new_tag("img", src=absolute_href)
            alt = (link.get("title") or link.get("alt") or "").strip()
            if alt:
                img["alt"] = alt
            link.append(img)


_GATHERER_KINDS = {1: "npc", 2: "object", 3: "item", 4: "item-set", 5: "quest", 6: "spell",
                   8: "faction", 10: "achievement", 17: "currency", 100: "guide",
                   168: "mount", 173: "mount", 174: "battle-pet", 201: "decor"}


def _wowhead_fallback_entity_metadata(soup, *, base_url="") -> Dict[tuple, Dict[str, str]]:
    """Use rendered fallback links as stable names/URLs for BBCode entities."""
    result = {}
    for link in soup.find_all("a", href=True):
        entity = _wowhead_link_entity(urljoin(base_url or _WOWHEAD_ORIGIN, link["href"]))
        if not entity:
            continue
        name = _clean_inline_text(link.get_text(" ", strip=True))
        if not name:
            continue
        kind, entity_id, _ = entity
        result.setdefault((kind, entity_id), {"name": name, "url": link.get("href")})
    for item_id, item in _wowhead_item_metadata(soup).items():
        current = result.setdefault(("item", item_id), {})
        if item.get("name"):
            current["name"] = item["name"]
        if item.get("icon"):
            current["icon"] = item["icon"]
    mount_links = {}
    decoder = json.JSONDecoder()
    for script in soup.find_all("script"):
        source = script.string or script.get_text("", strip=False) or ""
        if "WH.Gatherer.addData" not in source:
            continue
        for match in re.finditer(r"WH\.Gatherer\.addData\(\s*(\d+)\s*,\s*\d+\s*,\s*(?=\{)", source):
            kind = _GATHERER_KINDS.get(int(match[1]))
            if not kind:
                continue
            try:
                data, _ = decoder.raw_decode(source, match.end())
            except json.JSONDecodeError:
                continue
            for ident, row in data.items():
                if not isinstance(row, dict):
                    continue
                ident_str = str(ident)
                entry = result.setdefault((kind, ident_str), {})
                raw_name = (
                    row.get("name_enus")
                    if isinstance(row.get("name_enus"), str) and row["name_enus"].strip()
                    else row.get("name")
                )
                if isinstance(raw_name, str) and raw_name.strip():
                    entry["name"] = raw_name.strip()
                if isinstance(row.get("url"), str) and row["url"].strip():
                    entry["url"] = row["url"].strip()
                if isinstance(row.get("thumbnailUrl"), str) and row["thumbnailUrl"].strip():
                    entry["thumbnail"] = row["thumbnailUrl"].strip()
                if isinstance(row.get("icon"), str) and row["icon"].strip():
                    entry.setdefault("icon", row["icon"].strip())
                if isinstance(row.get("description"), str) and row["description"].strip():
                    entry["description"] = row["description"].strip()
                if type(row.get("quality")) is int:
                    entry["quality"] = row["quality"]
                if kind == "mount":
                    links = mount_links.setdefault(ident_str, {})
                    if type(row.get("itemId")) is int and row["itemId"] > 0:
                        links["item"] = str(row["itemId"])
                    if type(row.get("spellId")) is int and row["spellId"] > 0:
                        links["spell"] = str(row["spellId"])
    for mount_id, links in mount_links.items():
        entry = result.setdefault(("mount", mount_id), {})
        for ref_kind in ("item", "spell"):
            ref_id = links.get(ref_kind)
            ref = result.get((ref_kind, ref_id)) if ref_id else None
            if not ref:
                continue
            if not entry.get("name") and ref.get("name"):
                entry["name"] = ref["name"]
            if not entry.get("icon") and ref.get("icon"):
                entry["icon"] = ref["icon"]
    for (kind, ident_str), entry in list(result.items()):
        if kind == "battle-pet" and not entry.get("name"):
            npc = result.get(("npc", ident_str))
            if npc and npc.get("name"):
                entry["name"] = npc["name"]
    return result


def _wowhead_videos_by_id(soup) -> Dict[str, Dict[str, Any]]:
    """Read embedded ``g_videos`` metadata without evaluating JavaScript."""
    result = {}
    decoder = json.JSONDecoder()
    for script in soup.find_all("script"):
        source = script.string or script.get_text("", strip=False) or ""
        if "g_videos" not in source:
            continue
        for match in re.finditer(r"(?:g_videos|_)\s*\[\s*(\d+)\s*\]\s*=\s*(?=\{)", source):
            try:
                row, _ = decoder.raw_decode(source, match.end())
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                result[match.group(1)] = row
    return result


def _wowhead_markup_branch(soup) -> str:
    """Infer Wowhead tooltip branch from explicit ``[db=...]`` directives in printHtml."""
    branch = ""
    for script in soup.find_all("script"):
        text = script.string or script.get_text("", strip=False) or ""
        if "WH.markup.printHtml" not in text or "[db=" not in text:
            continue
        for call in extract_wowhead_print_html_calls(text):
            for match in re.finditer(r"\[db=([A-Za-z0-9_-]+)\]", call.get("markup") or "", re.I):
                token = match.group(1).lower()
                if token in {"ptr", "ptr2", "ptr-2", "beta"}:
                    branch = "ptr"
                elif token in {"classicplus", "classic-plus", "forever"}:
                    branch = "forever"
                elif token in {"classic", "tbc", "wotlk", "cata", "mop-classic"}:
                    branch = "classic"
    return branch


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


def _materialize_wowhead_print_html(soup, *, base_url: str, entities, model_branch="") -> bool:
    """Render authoritative Wowhead BBCode into its target nodes.

    The browser version calls ``WH.markup.printHtml(markup, target_id, ...)``.
    We parse the same source without executing JavaScript, render it to safe HTML,
    and replace the adjacent noscript fallback only after a text-completeness check.
    """
    if not BeautifulSoup:
        return False
    from botend.services.article_image_service import wowhead_image_allowed
    screenshot_extensions = _wowhead_screenshot_extensions_by_id(soup)
    videos = _wowhead_videos_by_id(soup)
    rendered_any = False
    from .wowhead_source import adjacent_fallback, check_markup, richer
    article_root = _select_article_root(soup, source="wowhead")
    if article_root is None:
        return False
    used = set()
    for script in list(soup.find_all("script")):
        script_text = script.string or script.get_text("", strip=False) or ""
        if not any(parent is article_root for parent in script.parents):
            continue
        calls = extract_wowhead_print_html_calls(script_text)
        if len(calls) < len(re.findall(r"""WH\.markup\.printHtml\s*\(\s*["']""", script_text)):
            raise ValueError("正文调用不完整或超出解析上限")
        if not calls:
            continue
        fallback = adjacent_fallback(script)
        script_rendered = False
        for call in calls:
            target_id = call.get("target_id")
            target = article_root.find(id=target_id) if target_id else None
            if target is None and target_id and soup.find(id=target_id):
                continue
            if target is not None:
                if id(target) in used:
                    raise ValueError("正文重复指向同一容器")
                used.add(id(target))
            markup = call["markup"]
            if len(re.findall(r"\[table\b", markup, re.I)) != len(re.findall(r"\[/table\]", markup, re.I)):
                raise ValueError("正文表格未闭合")
            rendered = render_wowhead_bbcode(
                markup,
                base_url=base_url,
                entities=entities,
                screenshot_extensions=screenshot_extensions,
                videos=videos,
                model_branch=model_branch,
            )
            if not rendered:
                if markup.strip():
                    raise ValueError("正文标记渲染为空")
                continue
            fragment = BeautifulSoup(rendered, "html.parser")
            for img in fragment.select('img'):
                if not wowhead_image_allowed(img.get('src') or '', include_managed=True):
                    img.decompose()
            for tag in fragment.select('img[srcset], picture source[srcset]'):
                del tag['srcset']
            # 共享降级节点不能拿来替换其中一个调用。
            if target is not None and richer(fragment, target,
                                             missing_tail=_wowhead_lost_body_tail(fragment, target, markup)):
                fragment = target
            if len(calls) == 1 and fallback is not None and richer(
                    fragment, fallback, missing_tail=_wowhead_lost_body_tail(fragment, fallback, markup)):
                fragment = fallback
            check_markup(markup, fragment)
            if fragment is target:
                script_rendered = rendered_any = True
                continue
            if target is not None:
                target.clear()
                for child in list(fragment.contents):
                    target.append(child.extract())
            else:
                for child in list(fragment.contents):
                    script.insert_before(child.extract())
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
    image_type_to_ext = {"2": "jpg", "3": "png", "4": "webp"}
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
            spell_match = re.search(r"\[spell=\d+[^\]]*\]", cell_markup, re.I)
            if spell_match:
                spell_cells.append(_decode_wowhead_markup_string(spell_match[0]))
    if not spell_cells:
        return

    cell_index = 0
    for cell in soup.find_all("td"):
        if cell_index >= len(spell_cells):
            break
        if _clean_inline_text(cell.get_text(" ", strip=True)) or cell.find(["a", "img", "span"]):
            continue
        fragment = render_wowhead_bbcode(spell_cells[cell_index], base_url=base_url or _WOWHEAD_ORIGIN)
        cell_index += 1
        if link := BeautifulSoup(fragment, "html.parser").a:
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


def _normalize_html_inline_markup(root, *, base_url: str, entities=None):
    """Normalize imported Markdown links and double-escaped entities in text nodes."""
    if not BeautifulSoup:
        return
    from bs4 import Comment
    for text_node in list(root.find_all(string=True)):
        if isinstance(text_node, Comment):
            continue
        parent = getattr(text_node, "parent", None)
        if not parent or any(_skip_html_translation(tag) for tag in text_node.parents):
            continue
        raw = str(text_node)
        has_markdown_link = re.search(r"\[[^\]\r\n]+\]\([^)\r\n]+\)", raw)
        has_inline_bbcode = INLINE_BBCODE.search(raw) or re.search(r"\[[A-Za-z][\w-]*=", raw)
        has_encoded_entity = re.search(r"&(?:[A-Za-z]{2,32}|\#(?:\d+|x[\da-fA-F]+));", raw)
        if not has_encoded_entity and not has_markdown_link and not has_inline_bbcode:
            continue
        rendered = render_wowhead_bbcode(raw, base_url=base_url, entities=entities)
        if rendered == raw:
            continue
        fragment = BeautifulSoup(rendered, "html.parser")
        text_node.replace_with(*list(fragment.contents))


def _clean_html_fragment(html_text: str) -> str:
    html_text = re.sub(r"\n{3,}", "\n\n", html_text or "")
    return html_text.strip()


def normalize_wowhead_html_fragment(
    html_text: str, *, base_url: str = "", entities=None, stats=None,
    materialize_tooltips: bool = False, branch="retail", fetcher=None,
) -> str:
    if not html_text or not BeautifulSoup:
        return _clean_html_fragment(html_text)
    soup = BeautifulSoup(html_text, "html.parser")
    _normalize_wowhead_tree(
        soup, base_url=base_url, entities=entities, stats=stats,
        tooltip_branch=branch if materialize_tooltips else "", fetcher=fetcher,
    )
    return _clean_html_fragment(soup.decode_contents())


_WOWHEAD_ORIGIN = "https://www.wowhead.com/"
_ENTITY_PATH = re.compile(
    r"/(?:(?:ptr|ptr-2|beta|cn|classic|tbc|cata|mop-classic|forever)/)?"
    rf"({'|'.join(sorted(ENTITY_TAGS))})=(\d+)(?:/([^/]+))?/?", re.I,
)
_DIFFICULTY_OPEN = re.compile(r"difficulty:\s*\d+(?:\s*,\s*\d+)*", re.I)
_WHITE_COLOR = re.compile(r"#([\da-f]{3}|[\da-f]{6})|rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,[^)]+)?\s*\)", re.I)
_SLUG_LOWER = {"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with"}
_CLASS_TOOL_PATH = re.compile(r"/(?:[\w-]+/)?talent-calc/([a-z-]+)(?:/|$)", re.I)
_CLASS_TOOL_NAMES = {
    key.lower(): re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key) for key in CLASS_SPEC_MAP
}
_EFFECT_LABEL = r"(?:REMOVED\s+)?Effect\s*#\s*\d+"


def _wowhead_link_entity(href):
    try:
        url = urlsplit(href)
        host = url.hostname
    except ValueError:
        return None
    if url.scheme not in ("http", "https", "") or not host or not (host == "wowhead.com" or host.endswith(".wowhead.com")):
        return None
    match = _ENTITY_PATH.fullmatch(url.path)
    return (match[1].lower(), match[2], match[3]) if match else None


def _inline_tooltip_links(soup, base_url):
    def entity(link):
        if not link or any(_skip_html_translation(tag) or "wh-inline-tooltip-card" in tag.get("class", ())
                           for tag in link.parents):
            return None
        value = _wowhead_link_entity(urljoin(base_url, link["href"]))
        if value and value[0] in {"spell", "item", "achievement"} and re.fullmatch(r"[1-9][0-9]{0,17}", value[1]):
            return value[:2]
        return None

    targets = {}
    for link in soup.select(
        'a[href][data-wh-inline-tooltip="true"], a.wowhead-spell-card[href], '
        'a.wowhead-item-card[href], a.wowhead-achievement-card[href]'
    ):
        if key := entity(link):
            targets[id(link)] = (link, key)
    for row in soup.select("table tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        first = next((key for link in cells[0].find_all("a", href=True) if (key := entity(link))), None) if len(cells) > 1 else None
        if first is None:
            continue
        for cell in cells[1:]:
            if cell.select_one(".wh-inline-tooltip-card"):
                continue
            for link in cell.find_all("a", href=True):
                if key := entity(link):
                    if key == first:
                        targets[id(link)] = (link, key)
                    break
    return list(targets.values())


def _inline_tooltip_data(name, icon, markup):
    if not isinstance(markup, str) or len(markup) > 100000:
        return None
    name = name.strip() if isinstance(name, str) else ""
    tooltip = BeautifulSoup(markup, "html.parser")
    _normalize_difficulty_comments(tooltip)
    for tag in tooltip.select("script, style, iframe, template, [hidden], [aria-hidden=true]"):
        tag.decompose()
    for tag in tooltip.find_all(["br", "hr", "div", "td", "th", "tr", "p", "li"]):
        tag.insert_after("\n")
    lines = []
    for raw in tooltip.get_text().splitlines():
        line = " ".join(raw.split())
        if line and line.casefold() != name.casefold() and not re.fullmatch(r"Level\s+\d+", line, re.I):
            lines.append(line)
    if not lines or any(re.search(r"\$(?:[@?{]|\d*[a-z])", line, re.I) for line in lines):
        return None
    return {"name": name, "icon": _inline_tooltip_icon(icon), "lines": lines}


def _inline_tooltip_icon(icon):
    if not isinstance(icon, str):
        return ""
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", icon):
        return f"https://wow.zamimg.com/images/wow/icons/medium/{icon}.jpg"
    from botend.services.class_guide_content import safe_url

    try:
        return safe_url(icon, image=True)
    except ValueError:
        return ""


def _local_inline_tooltips(branch, keys):
    from botend.models import WowItemSnapshot, WowSpellSnapshot
    from botend.wow.branches import spell_branch_aliases

    result = {}
    spell_ids = [int(ident) for kind, ident in keys if kind == "spell"]
    if spell_ids:
        aliases = spell_branch_aliases(branch)
        rows = WowSpellSnapshot.objects.filter(branch__in=aliases, locale="enUS", spell_id__in=spell_ids)
        for row in sorted(rows, key=lambda record: aliases.index(record.branch)):
            key = ("spell", str(row.spell_id))
            if key not in result:
                for text in (row.description, row.aura_description):
                    if payload := _inline_tooltip_data(row.name, row.icon, text):
                        result[key] = payload
                        break
    item_ids = [int(ident) for kind, ident in keys if kind == "item"]
    if item_ids:
        for row in WowItemSnapshot.objects.filter(item_id__in=item_ids).only("item_id", "name", "icon", "description", "metadata"):
            display = (row.metadata or {}).get("branch_display", {}).get(branch) or {}
            fields = display if branch == "ptr" else {
                "name": row.name, "icon": row.icon, "description": row.description, **display,
            }
            if payload := _inline_tooltip_data(fields.get("name"), fields.get("icon"), fields.get("description")):
                result["item", str(row.item_id)] = payload
    return result


def _fetch_inline_tooltip(branch, kind, ident, *, wago_fetcher=None, req=None):
    import requests
    from botend.services.article_image_service import _get_request_proxies

    prefixes = {
        "ptr": ("ptr-2/", ""),
        "forever": ("forever/", "classic/"),
        "classic": ("classic/",),
    }.get(branch, ("",))
    proxies = _get_request_proxies(req) if req is not None else None
    options = {"timeout": (4, 10), "allow_redirects": False}
    if proxies:
        options["proxies"] = proxies
    for prefix in prefixes:
        url = f"https://nether.wowhead.com/{prefix}tooltip/{kind}/{ident}?locale=enus"
        try:
            response = requests.get(url, **options)
            payload = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError):
            continue
        if isinstance(payload, dict):
            if data := _inline_tooltip_data(payload.get("name"), payload.get("icon"), payload.get("tooltip")):
                return data
    if kind == "spell" and branch in {"retail", "ptr"}:
        return wago_fetcher(ident) if wago_fetcher is not None else _fetch_wago_inline_spell_tooltip(branch, ident)
    return None


_WAGO_BUILD = re.compile(r"[0-9]+(?:\.[0-9]+){3}")
_WAGO_VALUE = re.compile(r"\$([0-9]+)?(?:([swtmox])([0-9]+)|([duhr])(?![A-Za-z0-9_]))(%)?", re.I)
_WAGO_STATE_BRANCH = r"\$\?!?[as]\d+(?:[|&]!?[as]\d+)*\[([^\[\]]*)\]\[([^\[\]]*)\]"
_WAGO_STATE_CHAIN = re.compile(rf"(?:{_WAGO_STATE_BRANCH})+", re.I)
_ITEM_LEVEL_AMOUNT = "an amount scaling with item level"


def _local_wago_inline_build(product):
    from botend.models import WowSpellSnapshotState, WowWagoMonitorState
    from botend.wow.branches import spell_branch_aliases

    builds = list(WowWagoMonitorState.objects.filter(
        branch=product, is_active=True,
    ).values_list("build", flat=True))
    builds.extend(WowSpellSnapshotState.objects.filter(
        branch__in=spell_branch_aliases(product),
    ).values_list("snapshot_build", flat=True))
    return max((build for build in builds if _WAGO_BUILD.fullmatch(build)),
               key=lambda build: tuple(map(int, build.split("."))), default="")


def _new_wago_inline_spell_reader():
    import requests
    from botend.controller.plugins.wow.WagoSkillDiffMonitor import WagoSkillDiffMonitor

    class InlineSpellReader(WagoSkillDiffMonitor):
        """以精确构建只读 DB2，复用监控器的行解析和基础数值求值。"""

        def __init__(self):
            super().__init__(None, None)
            self.locale = "enUS"
            self._http_session.trust_env = False
            self._inline_related_cache = {}

        def read(self, path, params=None):
            try:
                response = self._http_session.get(
                    "https://wago.tools/" + path, params=params, timeout=(4, 10), allow_redirects=False,
                )
            except requests.RequestException:
                return None
            return response if response.status_code == 200 else None

        def latest_build(self, product):
            response = self.read(f"api/builds/{product}/latest")
            try:
                payload = response.json() if response is not None else None
            except ValueError:
                return ""
            if not isinstance(payload, dict) or payload.get("product") != product:
                return ""
            build = payload.get("version")
            return build if isinstance(build, str) and _WAGO_BUILD.fullmatch(build) else ""

        def _fetch_db2_row_by_id_requests(self, table, build, record_id, locale_override=None):
            locale = locale_override or self.locale
            response = self.read(f"db2/{table}", {"build": build, "locale": locale, "filter[ID]": f"exact:{record_id}"})
            return self._db2_exact_page_row(response.text, table, build, locale, record_id) if response is not None else {}

        def _fetch_db2_row_by_id(self, table, build, record_id):
            return self._fetch_db2_row_by_id_requests(table, build, record_id)

        def _inline_spell_rows(self, table, build, spell_id):
            key = table, build, spell_id
            if key not in self._inline_related_cache:
                response = self.read(f"db2/{table}", {
                    "build": build, "locale": self.locale, "filter[SpellID]": f"exact:{spell_id}",
                })
                props = self._extract_inertia_props(response.text) if response is not None else {}
                data = props.get("entries", props.get("data"))
                rows = data.get("data") if isinstance(data, dict) else data
                self._inline_related_cache[key] = [
                    row for row in rows if isinstance(row, dict) and str(row.get("SpellID")) == str(spell_id)
                    and str(row.get("DifficultyID") or 0) == "0"
                ] if props.get("currentVersion") == build and isinstance(rows, list) else []
            return self._inline_related_cache[key]

        def _fetch_spelleffect_rows_by_spell(self, build, spell_id):
            return self._inline_spell_rows("SpellEffect", build, spell_id)

        def _fetch_spellmisc_by_spellid(self, build, spell_id):
            rows = self._inline_spell_rows("SpellMisc", build, spell_id)
            return rows[0] if len(rows) == 1 else {}

        def _fetch_spellauraoptions_by_spellid(self, build, spell_id):
            rows = self._inline_spell_rows("SpellAuraOptions", build, spell_id)
            return rows[0] if len(rows) == 1 else {}

    return InlineSpellReader()


def _wago_inline_effect_amount(reader, build, spell_id, code, index):
    from botend.services.wago_skill_diff_presenter import number

    row = reader._get_spelleffect_row_by_index(build, spell_id, index - 1)
    ticks = 1
    if code == "o":
        duration = reader._build_spell_duration_ms(build, spell_id)
        period = number(row.get("EffectAuraPeriod")) or number(row.get("EffectAmplitude"))
        if not duration or duration < 0 or not period or period < 0:
            return None
        ticks = duration / period
    base = number(row.get("EffectBasePointsF")) or number(row.get("EffectBasePoints"))
    if base:
        return reader._fmt_num(abs(base) * ticks)
    for field, unit in (("BonusCoefficientFromAP", "Attack Power"), ("EffectBonusCoefficient", "Spell Power")):
        if ratio := number(row.get(field)):
            percent = float(f"{abs(ratio) * ticks * 100:.7g}")
            return f"{reader._fmt_num(percent)}% {unit}"
    return _ITEM_LEVEL_AMOUNT if number(row.get("Coefficient")) else None


def _render_wago_inline_spell(reader, build, spell_id, template):
    def general_state(match):
        choices = re.findall(_WAGO_STATE_BRANCH, match[0], re.I)
        defaults = [off for on, off in choices if not on and off]
        return defaults[0] if len(defaults) == 1 and all(not (on and off) for on, off in choices) else match[0]

    # 新闻没有角色状态。优先使用客户端明确提供的通用分支，避免拼接各职业的技能名。
    template = _WAGO_STATE_CHAIN.sub(general_state, template)
    text = reader._cleanup_tooltip_text(reader._expand_build_spell_refs(build, template, "enUS", (spell_id,)))
    text = _WAGO_STATE_CHAIN.sub(general_state, text)

    def replace(match):
        referenced_id = int(match[1]) if match[1] else spell_id
        code = (match[2] or match[4]).lower()
        index = int(match[3] or 1)
        if index < 1:
            return match[0]
        if code in {"s", "m", "o", "w"}:
            value = _wago_inline_effect_amount(reader, build, referenced_id, code, index)
        else:
            value = reader._resolve_build_tooltip_token(build, referenced_id, code, index, chinese=False)
        if value is None:
            return match[0]
        if value == _ITEM_LEVEL_AMOUNT and match[5]:
            return "a percentage scaling with item level"
        return value + ("%" if match[5] and "%" not in value else "")

    text = _WAGO_VALUE.sub(replace, text)
    return re.sub(r"an amount scaling with item level (health|mana|damage|healing)\b",
                  r"an amount of \1 scaling with item level", text)


@contextmanager
def _wago_inline_spell_batch(branch):
    from botend.wow.branches import spell_branch

    product = spell_branch(branch)
    lock = Lock()
    reader = None
    build = ""

    def fetch(ident):
        nonlocal reader, build
        with lock:
            if reader is None:
                reader = _new_wago_inline_spell_reader()
                build = _local_wago_inline_build(product) or reader.latest_build(product)
            if not build:
                return None
            spell_id = int(ident)
            row = reader._build_spell_text_row(build, spell_id, "enUS")
            name = row.get("Name_lang")
            template = row.get("Description_lang") or row.get("AuraDescription_lang")
            if not template:
                return None
            rendered = _render_wago_inline_spell(reader, build, spell_id, template)
            data = _inline_tooltip_data(name, "", rendered)
            return data if data and all("$" not in line for line in data["lines"]) else None

    try:
        yield fetch
    finally:
        if reader is not None:
            reader._http_session.close()


def _fetch_wago_inline_spell_tooltip(branch, ident):
    with _wago_inline_spell_batch(branch) as fetch:
        return fetch(ident)


def materialize_wowhead_inline_tooltips(soup, *, base_url="", branch="retail", stats=None, fetcher=None, req=None):
    """在抓取或重译时填入提示卡。普通 HTML 规范化只处理已有正文。"""
    from bs4 import Tag
    from django.conf import settings
    from botend.services.simc_benchmark_result_snapshot import _load, _lock, _write

    if branch not in {"retail", "ptr", "forever", "classic"}:
        return
    base_url = base_url or _WOWHEAD_ORIGIN
    targets = _inline_tooltip_links(soup, base_url)
    if not targets:
        return
    path = Path(getattr(settings, "WOWHEAD_INLINE_TOOLTIP_CACHE_PATH",
                        Path(settings.BASE_DIR) / "var" / "wowhead-inline-tooltips-cache.json"))
    cache = _load(path, {}) or {}
    keys = dict.fromkeys(key for _, key in targets)
    cache_keys = {key: ":".join((branch, *key)) for key in keys}
    data = {key: cache[cache_key] for key, cache_key in cache_keys.items() if cache.get(cache_key)}
    missing = [key for key in keys if key not in data]
    found = _local_inline_tooltips(branch, missing) if (missing and branch in {"retail", "ptr"}) else {}
    missing = [key for key in missing if key not in found]
    if missing and fetcher is not False:
        if branch in {"retail", "ptr"}:
            with _wago_inline_spell_batch(branch) as wago_fetcher, ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
                get = fetcher or partial(_fetch_inline_tooltip, wago_fetcher=wago_fetcher, req=req)
                payloads = pool.map(lambda key: get(branch, *key), missing)
                found.update((key, value) for key, value in zip(missing, payloads) if value)
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
                get = fetcher or partial(_fetch_inline_tooltip, wago_fetcher=None, req=req)
                payloads = pool.map(lambda key: get(branch, *key), missing)
                found.update((key, value) for key, value in zip(missing, payloads) if value)
    if found:
        data.update(found)
        try:
            with _lock(path.with_suffix(".lock")):
                current = _load(path, {}) or {}
                current.update({cache_keys[key]: payload for key, payload in found.items()})
                _write(path, current)
        except OSError:
            # 缓存写入失败时仍保存本次已获取的正文。
            pass

    for link, key in targets:
        payload = data.get(key)
        if not payload:
            continue
        name = payload["name"] or link.get_text(" ", strip=True)
        # 行内标记可能已经位于段落或强调文本内，保留合法的 HTML 嵌套。
        tag_name = "span" if any(tag.name in _INLINE_TAGS | {"p", "h1", "h2", "h3", "h4", "h5", "h6"}
                                 for tag in link.parents) else "div"
        attrs = {"data-wh-entity": key[0], "data-wh-id": key[1]}
        card = Tag(name=tag_name, attrs={"class": ["wh-inline-tooltip-card"], **attrs})
        header = Tag(name=tag_name, attrs={"class": ["wh-inline-tooltip-head"]})
        if payload["icon"]:
            header.append(Tag(name="img", attrs={
                "class": ["wh-inline-icon"], "src": payload["icon"], "alt": "", "loading": "lazy",
            }))
        title = Tag(name="a", attrs={"class": ["wowhead-entity-link"], "href": urljoin(base_url, link["href"]), **attrs})
        title.string = name
        header.append(title)
        body = Tag(name=tag_name, attrs={"class": ["wh-inline-tooltip-body"]})
        for index, line in enumerate(payload["lines"]):
            if index:
                body.append(Tag(name="br"))
            body.append(line)
        card.extend([header, body])
        link.replace_with(card)
        if stats is not None:
            stats["inline_tooltips"] = stats.get("inline_tooltips", 0) + 1


def _slug_name(slug):
    words = re.findall(r"[^\W_]+(?:['’][^\W_]+)*", unquote(slug or ""))
    return " ".join(word if i and word in _SLUG_LOWER else word.capitalize() for i, word in enumerate(words))


def _normalize_difficulty_comments(root):
    from bs4 import Comment, Tag

    parents = {}
    for comment in root.find_all(string=lambda node: isinstance(node, Comment)):
        if _DIFFICULTY_OPEN.fullmatch(comment.strip()) or comment.strip().lower() == "difficulty":
            parents[id(comment.parent)] = comment.parent
        else:
            comment.extract()

    for parent in reversed(list(parents.values())):
        children = list(parent.contents)
        opens, closed = [], {}
        for index, node in enumerate(children):
            if isinstance(node, Comment):
                if _DIFFICULTY_OPEN.fullmatch(node.strip()):
                    opens.append(index)
                elif opens:
                    start = opens.pop()
                    closed.setdefault(len(opens), []).append((start, index))
        for depth in sorted(closed, reverse=True):
            previous_end, previous_visible = -1, False
            for start, end in closed[depth]:
                if any(_difficulty_content(node) for node in children[previous_end + 1:start]):
                    previous_visible = False
                body = [node for node in children[start + 1:end] if node.parent is parent and not isinstance(node, Comment)]
                visible = [node for node in body if _difficulty_content(node)]
                if visible:
                    first = visible[0]
                    if previous_visible and not (isinstance(first, Tag) and first.name in _BLOCK_BOUNDARIES):
                        children[start].insert_before(" / ")
                    last = visible[-1]
                    previous_visible = not (isinstance(last, Tag) and last.name in _BLOCK_BOUNDARIES)
                else:
                    for node in body:
                        node.extract()
                previous_end = end
        for node in children:
            if isinstance(node, Comment):
                node.extract()


def _difficulty_content(node):
    from bs4 import Comment, NavigableString

    if isinstance(node, Comment) or node.parent is None:
        return False
    if isinstance(node, NavigableString):
        return bool(node.strip())
    return bool(node.get_text(strip=True) or node.name in {"img", "br"} or node.find(["img", "br"]))


def _remove_white_color(tag):
    kept = []
    highlighted = False
    for declaration in tag["style"].split(";"):
        key, _, value = declaration.partition(":")
        color = re.sub(r"\s*!important$", "", value.strip(), flags=re.I)
        match = _WHITE_COLOR.fullmatch(color)
        near_white = color.casefold() == "white"
        if match and match[1]:
            digits = match[1]
            channels = [int(c * 2, 16) for c in digits] if len(digits) == 3 else [
                int(digits[i:i + 2], 16) for i in (0, 2, 4)
            ]
            near_white = min(channels) >= 235
        elif match:
            near_white = all(235 <= int(c) <= 255 for c in match.groups()[1:])
        if key.strip().lower() == "color" and near_white:
            highlighted = True
        elif declaration.strip():
            kept.append(declaration.strip())
    if highlighted:
        if kept:
            tag["style"] = "; ".join(kept)
        else:
            del tag["style"]
        tag["class"] = list(dict.fromkeys([*tag.get("class", ()), "wh-highlight"]))


def _wowhead_text_block_end(node):
    for current in (node, *node.parents):
        if getattr(current, "name", None) in _BLOCK_BOUNDARIES:
            return True
        following = current.next_sibling
        if following is not None:
            return getattr(following, "name", None) in _BLOCK_BOUNDARIES
    return True


def _lift_wowhead_diff_edges(root, stats):
    for deleted in root.find_all("del"):
        inserted = _significant_sibling(deleted, previous=False)
        if getattr(inserted, "name", None) != "ins" or any(_skip_html_translation(tag) for tag in deleted.parents):
            continue
        prefix, suffix = [], []
        while deleted.contents and inserted.contents and deleted.contents[0] == inserted.contents[0]:
            prefix.append(deleted.contents[0].extract())
            inserted.contents[0].extract()
        while deleted.contents and inserted.contents and deleted.contents[-1] == inserted.contents[-1]:
            suffix.append(inserted.contents[-1].extract())
            deleted.contents[-1].extract()
        if not prefix and not suffix:
            continue
        deleted.insert_before(*prefix)
        inserted.insert_after(*reversed(suffix))
        for side in (deleted, inserted):
            if not _significant_child(side, first=True):
                side.decompose()
        stats["diff_pairs"] += 1


def _normalize_wowhead_lists(root, stats):
    from bs4 import NavigableString, Tag

    for tag in root.find_all(["ul", "ol"]):
        if any(_skip_html_translation(parent) for parent in (tag, *tag.parents)):
            continue
        item = None
        for child in list(tag.contents):
            if getattr(child, "name", None) == "li":
                item = None
                continue
            if type(child) is NavigableString:
                if not child.strip():
                    if item is not None:
                        item.append(child.extract())
                    continue
                adjacent = (_significant_sibling(child, previous=direction) for direction in (False, True))
                if re.fullmatch(r"[\s'\"‘’“”.,;:!?\-–—•]+", child) or (
                    re.fullmatch(_EFFECT_LABEL, child.strip(), re.I) and any(
                        getattr(node, "name", None) == "li" and re.match(_EFFECT_LABEL, node.get_text(" ", strip=True), re.I)
                        for node in adjacent
                    )
                ):
                    child.extract()
                    stats["list_nodes"] += 1
                    continue
            if item is None:
                item = Tag(name="li")
                child.insert_before(item)
            item.append(child.extract())
            stats["list_nodes"] += 1


def _normalize_wowhead_tables(root, base_url, stats):
    from bs4 import Tag

    for table in root.find_all("table"):
        if any(_skip_html_translation(parent) for parent in (table, *table.parents)):
            continue
        rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
        if not rows:
            continue
        cells = rows[0].find_all(["th", "td"], recursive=False)
        links = table.find_all("a", href=True)
        if any(cell.get_text(" ", strip=True).casefold() in {"class tools", "职业工具"} for cell in cells):
            keys = set()
            for link in links:
                try:
                    url = urlsplit(urljoin(base_url, link["href"]))
                except ValueError:
                    continue
                match = _CLASS_TOOL_PATH.match(url.path)
                if match and url.hostname in {"www.wowhead.com", "wowhead.com"}:
                    key = match[1].replace("-", "").lower()
                    if key in _CLASS_TOOL_NAMES:
                        keys.add(key)
            if len(keys) == 1:
                key = keys.pop()
                _add_wowhead_class(table, "wh-class-tools")
                previous = _significant_sibling(table, previous=True)
                while getattr(previous, "name", None) == "br":
                    previous = _significant_sibling(previous, previous=True)
                if getattr(previous, "name", None) in {"h1", "h2", "h3", "h4"}:
                    continue
                heading = Tag(name="h2", attrs={"class": ["wh-class-heading"], "data-class-key": key})
                heading.string = _CLASS_TOOL_NAMES[key]
                table.insert_before(heading)
                stats["class_headings"] += 1
        elif len(rows) == len(cells) == len(links) == 1:
            link = links[0]
            entity = _wowhead_link_entity(urljoin(base_url, link["href"]))
            if (entity and entity[0] in {"spell", "item"}
                    and cells[0].get_text(" ", strip=True) == link.get_text(" ", strip=True)
                    and not any(link not in node.parents for node in cells[0].find_all(["img", "video", "iframe"]))):
                _add_wowhead_class(table, "wh-inline-entity-table")
        if (len(rows) > 1 and cells and "wh-inline-entity-table" not in table.get("class", ())
                and not table.find("thead", recursive=False) and not any(row.find("th", recursive=False) for row in rows)
                and any(cell.get_text(strip=True) or cell.find("img") for cell in rows[1].find_all("td", recursive=False))
                and all(0 < len(cell.get_text(" ", strip=True)) <= 40
                        and not cell.find(["a", "img", "ul", "ol", "table", "br"]) for cell in cells)):
            head = Tag(name="thead")
            start = rows[0] if rows[0].parent is table else rows[0].parent
            start.insert_before(head)
            head.append(rows[0].extract())
            for cell in cells:
                cell.name = "th"
                cell["scope"] = "col"
            body_rows = table.find_all("tr", recursive=False)
            if body_rows:
                body = Tag(name="tbody")
                body_rows[0].insert_before(body)
                body.extend(row.extract() for row in body_rows)


def _add_wowhead_class(tag, css_class):
    tag["class"] = list(dict.fromkeys([*tag.get("class", ()), css_class]))


def _normalize_wowhead_paragraphs(root):
    from bs4 import NavigableString, Tag

    containers = [root]
    direct = [child for child in root.contents if getattr(child, "name", None) or str(child).strip()]
    if len(direct) == 1 and getattr(direct[0], "name", None) == "div" and not _skip_html_translation(direct[0]):
        target = direct[0]
        if target.get("id", "").startswith("news-post-") or "text" in target.get("class", ()):
            containers.append(target)

    for container in containers:
        pending = []

        def wrap():
            while pending and (getattr(pending[-1], "name", None) == "br"
                               or isinstance(pending[-1], NavigableString) and not pending[-1].strip()):
                pending.pop().extract()
            if pending:
                paragraph = Tag(name="p")
                pending[0].insert_before(paragraph)
                paragraph.extend(node.extract() for node in pending)
                pending.clear()

        for node in list(container.contents):
            tag = getattr(node, "name", None)
            if tag == "br":
                if not pending:
                    node.extract()
                elif getattr(_significant_sibling(node, previous=True), "name", None) == "br":
                    wrap()
                    node.extract()
                else:
                    pending.append(node)
            elif tag in _BLOCK_BOUNDARIES or tag in _OPAQUE_TAGS or tag and node.find(_BLOCK_BOUNDARIES - {"br"}):
                wrap()
            elif pending or tag or isinstance(node, NavigableString) and node.strip():
                pending.append(node)
        wrap()


def _normalize_wowhead_tree(soup, *, base_url="", entities=None, stats=None, tooltip_branch="", fetcher=None, req=None):
    from bs4 import NavigableString
    from .wowhead_models import replace_model_frames
    replace_model_frames(soup, base_url)

    stats = Counter() if stats is None else stats
    base_url = base_url or _WOWHEAD_ORIGIN
    ad_attrs = {"data-insert-ads", "data-units-dynamic", "data-zaf-dynamic", "data-zaf-slot"}
    for tag in (soup, *soup.find_all(True)):
        for attr in ad_attrs.intersection(tag.attrs):
            del tag[attr]
    repair_wowhead_tables(soup, base_url=base_url, entities=entities, branch=tooltip_branch)
    _normalize_difficulty_comments(soup)
    soup.smooth()
    for token in soup.select(".wh-unsupported-token"):
        if token.parent is None or token.find_parent(class_="wh-unsupported-token"):
            continue
        raw = token.get_text("", strip=True)
        if not (INLINE_BBCODE.search(raw) or WOWHEAD_CLOSING_TAG.fullmatch(raw)):
            if token.select_one(".wh-unsupported-token"):
                token.string = raw
            continue
        rendered = BeautifulSoup(
            render_wowhead_bbcode(raw, base_url=base_url, entities=entities),
            "html.parser",
        )
        if not rendered.select_one(".wh-unsupported-token"):
            token.replace_with(*list(rendered.contents))
        elif token.select_one(".wh-unsupported-token"):
            token.string = raw
    for node in list(soup.find_all(string=True)):
        if type(node) is NavigableString and "\\" in node and not any(_skip_html_translation(tag) for tag in node.parents):
            clean = clean_wowhead_text_escapes(node, block_end=_wowhead_text_block_end(node))
            if clean != node:
                stats["backslashes"] += node.count("\\") - clean.count("\\")
                node.replace_with(clean)
    _normalize_html_inline_markup(soup, base_url=base_url, entities=entities)
    for node in list(soup.find_all(string=True)):
        if type(node) is NavigableString and not any(_skip_html_translation(tag) for tag in node.parents):
            clean = WOWHEAD_CLOSING_TAG.sub("", node)
            if clean != node:
                node.replace_with(clean)
    for link in soup.select("a[href]"):
        if link.get_text(strip=True) or link.find("img") or any(_skip_html_translation(tag) for tag in link.parents):
            continue
        entity = _wowhead_link_entity(urljoin(base_url, link["href"]))
        if entity:
            kind, ident, slug = entity
            metadata = (entities or {}).get((kind, ident), {})
            link.append(metadata.get("name") or _slug_name(slug) or f"{kind.replace('-', ' ').title()} {ident}")
    for tag in soup.select("span[style]"):
        _remove_white_color(tag)
    _lift_wowhead_diff_edges(soup, stats)
    _normalize_wowhead_lists(soup, stats)
    _normalize_wowhead_tables(soup, base_url, stats)
    if tooltip_branch:
        materialize_wowhead_inline_tooltips(
            soup, branch=tooltip_branch, base_url=base_url, stats=stats, fetcher=fetcher, req=req,
        )
    _normalize_wowhead_inline_breaks(soup)
    _normalize_wowhead_paragraphs(soup)
    soup.smooth()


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
    for tag in root.find_all(["li", "td", "th", "blockquote", "div", "section"]):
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
            if getattr(prev_sig, "name", None) == "br" and (
                (getattr(next_sig, "name", None) == "table"
                 and {"wh-class-tools", "wh-inline-entity-table"}.intersection(next_sig.get("class", ())))
                or getattr(_significant_sibling(prev_sig, previous=True), "name", None) == "br"
            ):
                br.decompose()
                changed = True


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
