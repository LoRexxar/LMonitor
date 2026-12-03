"""Resolve one-word talent mentions only inside an identified class section."""
from collections import defaultdict
import re

from botend.constants.hero_talents import SPEC_HERO_SUBTREE_NAMES
from botend.constants.wow import CLASS_SPEC_MAP
from botend.services.article_content_service import (
    BeautifulSoup, TEXT_BLOCK_TYPES, _clean_inline_text, _translatable_html_text_nodes,
)
from botend.services.wow_news_glossary_service import _name_candidate_queries


_EMPTY = ('', '')
_CLASSES = {key.lower(): key for key in CLASS_SPEC_MAP}
_SPECS = {spec.lower(): spec for specs in CLASS_SPEC_MAP.values() for spec in specs}
# The normal glossary already handles multi-word talents. Match just the name,
# not its grammatical suffix, and never promote a lowercase common noun.
_WORD = re.compile(r"(?<![\w'’/-])[A-Z][a-zA-Z]+(?![\w/-])")
_BEFORE = re.compile(r'\b(?:cast(?:s|ing)?|us(?:e|es|ing)|during|damage (?:dealt )?by|reset (?:the )?cooldown of)\s+$', re.I)
_AFTER = re.compile(r"^(?:['’]s?\s+|\s+|\s*\()(?:ranks?|movement speed|cone of damage|damage|cooldown|"
                    r"duration|healing|(?:(?:now|will)\s+(?:always\s+)?)?triggers?|has a \d+% chance)\b", re.I)
_SECTION = re.compile(r'(?:[A-Z][\w’\'-]*(?:\s+|$)|(?:and|of|the|for)\s+){1,8}$')
_INLINE = {'a', 'b', 'em', 'i', 'span', 'strong', 'u'}


def _heading_scope(text, parent):
    key = text.strip().rstrip(':').replace(' ', '').lower()
    if key in _CLASSES:
        return _CLASSES[key], ''
    if key in _SPECS and _SPECS[key] in CLASS_SPEC_MAP.get(parent[0], ()):
        return parent[0], _SPECS[key]
    if text.casefold() == 'apex talents':
        return parent
    if text.casefold() == 'hero talents':
        return parent[0], ''
    return _EMPTY


def _flat_unit(text, scope, *, heading=False):
    next_scope = _heading_scope(text, scope)
    # Strip the colon for heading recognition, never for the list-entry test below.
    if next_scope[0] or heading or text.isupper() or _SECTION.fullmatch(text.removesuffix(':').rstrip()):
        return (_EMPTY, next_scope)
    return (scope, scope)


def title_scope(text):
    # Only an explicit heading prefix identifies the title's subject; never
    # borrow a class from the article body or an incidental mention.
    prefix = re.match(r'^(?:\[[^\]]+\]\s*)?([A-Za-z ]+?)\s*(?::| [–—-] )', text)
    if prefix:
        label = prefix[1].replace(' ', '').lower()
        if label in _CLASSES:
            return _CLASSES[label], ''
        for cls, specs in CLASS_SPEC_MAP.items():
            for spec in specs:
                if label == (spec + cls).lower():
                    return cls, spec
    return _EMPTY


def plain_scopes(texts):
    scope = _EMPTY
    talent_list = False
    after_hero_heading = False
    for text in texts:
        # Flattening removes the list nesting. Only a known child of this
        # class immediately under Hero Talents can carry the class forward.
        if after_hero_heading and any(text in SPEC_HERO_SUBTREE_NAMES.get((scope[0], spec), ())
                                      for spec in CLASS_SPEC_MAP[scope[0]]):
            after_hero_heading = False
            yield _EMPTY
            continue
        after_hero_heading = bool(scope[0] and text.casefold() == 'hero talents')
        # Plain extraction loses list depth. A list of removed talent names
        # is not a succession of new sections; the next real heading still is.
        if talent_list and _SECTION.fullmatch(text) and not text.isupper() and not _heading_scope(text, scope)[0]:
            yield scope
            continue
        current, scope = _flat_unit(text, scope)
        talent_list = bool(scope[0] and text.endswith(':') and 'talent' in text.lower())
        yield current


def _inline_neighbor(node, *, before):
    """Nearest literal text in the same inline flow; don't cross a block, break or code."""
    from bs4.element import NavigableString

    raw = str(node)
    space = ' ' if (raw[:1] if before else raw[-1:]).isspace() else ''
    while True:
        sibling = node.previous_sibling if before else node.next_sibling
        if sibling is None:
            node = node.parent
            if node.name not in _INLINE:
                return ''
            continue
        while getattr(sibling, 'name', None) in _INLINE and sibling.contents:
            sibling = sibling.contents[-1 if before else 0]
        if type(sibling) is not NavigableString:  # Not e.g. a Comment containing 'Cast'.
            return ''
        if sibling.strip():
            return str(sibling) + space if before else space + str(sibling)
        space += str(sibling)
        node = sibling


def _html_units(html, outer, headings):
    # Use precisely the renderer's visible-node iterator and cleaning. List
    # headings own their descendants, not the next sibling or following prose.
    if not BeautifulSoup:
        return
    soup = BeautifulSoup(html, 'html.parser')
    list_scopes = {}

    for node in _translatable_html_text_nodes(soup):
        text = _clean_inline_text(str(node))
        heading = node.find_parent(re.compile('^h[1-6]$'))
        if heading is not None:
            level = int(heading.name[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            parent = headings[-1][1] if headings else outer
            headings.append((level, _heading_scope(heading.get_text(' ', strip=True), parent)))
            yield text, _EMPTY
            continue
        current = headings[-1][1] if headings else outer
        items = node.find_parents('li')
        for li in items:
            if id(li) in list_scopes:
                current = list_scopes[id(li)]
                break
        if items and (_heading_scope(text, current)[0] or text.isupper()):
            li = items[0]
            label = ''.join(str(c) if isinstance(c, str) else c.get_text() for c in li.contents
                            if getattr(c, 'name', None) not in ('ul', 'ol')).strip()
            if label == text:
                list_scopes[id(li)] = _heading_scope(text, current)
                yield text, _EMPTY
                continue
        # A node consisting of one name is often just an inline link or emphasis,
        # not a standalone talent entry. Neighbours inform the reading only;
        # the actual text, offsets and model request remain the renderer's node.
        if (current[0] and _WORD.fullmatch(text)
                and not _BEFORE.search(_inline_neighbor(node, before=True))
                and not _AFTER.match(_inline_neighbor(node, before=False))):
            current = _EMPTY
        yield text, current


def block_text_items(blocks):
    items, scopes = [], []
    outer = _EMPTY
    headings = []
    for index, block in enumerate(blocks):
        if block.get('type') == 'html':
            units = _html_units(block.get('html') or '', outer, headings)
        elif block.get('type') in TEXT_BLOCK_TYPES and (text := (block.get('text') or '').strip()):
            if headings:
                outer = headings[-1][1]
                headings.clear()
            current, outer = _flat_unit(text, outer, heading=block['type'] == 'heading')
            units = [(text, current)]
        else:
            continue
        for text, scope in units:
            items.append((len(items), index, text))
            scopes.append(scope)
    return items, scopes


def protect_units(glossary, texts, scopes):
    """Collect exact mentions before batching; do not alter shared names."""
    from botend.models import WowTalentNodeMetadata, WowTalentVersion

    mentions = []
    names, classes = set(), set()
    for text, (cls, spec) in zip(texts, scopes):
        matches = []
        if cls:
            for m in _WORD.finditer(text):
                name = m.group()
                if name.lower() in _CLASSES or name.lower() in _SPECS:
                    continue
                if _BEFORE.search(text[:m.start()]) or _AFTER.match(text[m.end():]) or name == text:
                    matches.append(m)
                    names.add(name)
                    classes.add(cls)
        mentions.append(matches)

    translations = defaultdict(set)
    if names:
        version = WowTalentVersion.objects.filter(is_active=True, is_default_player_tree=True,
                                                  branch='retail').order_by('-id').values('pk')[:1]
        query = WowTalentNodeMetadata.all_objects.filter(
            talent_version=version, name_kind='talent', is_current=True, localization_only=False,
            class_name__in=classes,
        ).exclude(tree_type='hero_anchor').exclude(name_zh='').values_list('class_name', 'spec_name', 'name', 'name_zh')
        for batch in _name_candidate_queries(query, names):
            for cls, spec, name, zh in batch:
                translations[cls, spec, name].add(zh)
                translations[cls, None, name].add(zh)

    result = []
    for text, (cls, spec), matches in zip(texts, scopes, mentions):
        local = []
        for m in matches:
            key = m.group()
            values = translations.get((cls, spec or None, key), set()) | translations.get((cls, '', key), set())
            if values:
                # Conflicting ranks/readings are not evidence for either a
                # talent name or a lower-priority world/NPC homonym.
                local.append((m, next(iter(values)) if len(values) == 1 else ''))
        result.append(glossary.protect(text, local_matches=local) if local else glossary.protect(text))
    return result
