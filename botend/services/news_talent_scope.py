"""Resolve one-word talent mentions only inside an identified class section."""
from collections import defaultdict
import re

from botend.constants.hero_talents import SPEC_HERO_SUBTREE_NAMES
from botend.constants.wow import CLASS_SPEC_MAP
from botend.services.article_content_service import (
    BeautifulSoup, TEXT_BLOCK_TYPES, _clean_inline_text, _translatable_html_text_nodes,
)
from botend.services.wow_news_glossary_service import (
    _COMMON_ENGLISH_NON_SKILL_WORDS, _name_candidate_queries, _skill_context,
)


_EMPTY = ('', '')
_CLASSES = {key.lower(): key for key in CLASS_SPEC_MAP}
_SPECS = {spec.lower(): spec for specs in CLASS_SPEC_MAP.values() for spec in specs}
# The normal glossary already handles multi-word talents. Match just the name,
# not its grammatical suffix, and never promote a lowercase common noun.
_WORD = re.compile(r"(?<![\w'’/-])[A-Z][a-zA-Z]+(?![\w/-])")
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
    first_subtree = False
    subtree = ''
    for text in texts:
        # Flattening loses the boundary between sibling hero trees (Archon →
        # Voidweaver). Require the Hero Talents opener and the central relation.
        if ((first_subtree and any(text in SPEC_HERO_SUBTREE_NAMES.get((scope[0], spec), ())
                                   for spec in CLASS_SPEC_MAP[scope[0]]))
                or (subtree and text in SPEC_HERO_SUBTREE_NAMES.get(scope, ()))):
            first_subtree, subtree = False, text
            scope = scope[0], ''  # A peer subtree does not inherit the previous spec.
            yield _EMPTY
            continue
        first_subtree = bool(scope[0] and text.casefold() == 'hero talents')
        # Plain extraction loses list depth. A list of removed talent names
        # is not a succession of new sections; the next real heading still is.
        if talent_list and _SECTION.fullmatch(text) and not text.isupper() and not _heading_scope(text, scope)[0]:
            yield scope
            continue
        current, scope = _flat_unit(text, scope)
        if current == _EMPTY and subtree not in SPEC_HERO_SUBTREE_NAMES.get(scope, ()):
            subtree = ''  # Unknown section, new class, or spec outside the active tree.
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


def _tier_bonus_scope(node, items):
    """A class label outside the list owns only the adjacent spec's bonus rows."""
    from bs4.element import NavigableString

    if len(items) != 2:
        return _EMPTY
    row, spec_item = items
    bonuses, specs = row.parent, spec_item.parent
    if (row.string is not node or bonuses.name != 'ul' or bonuses.parent is not spec_item
            or specs.name != 'ul'):
        return _EMPTY
    children = [c for c in spec_item.contents if not (isinstance(c, str) and not c.strip())]
    if len(children) != 2 or children[0].name != 'strong' or children[1] is not bonuses:
        return _EMPTY
    label = next((s for s in specs.previous_siblings if not (isinstance(s, str) and not s.strip())), None)
    def direct_label(tag):
        # These source labels are bare text. Tag.string also returns comments
        # and recursively unwraps nested tags, neither of which proves a label.
        if tag.attrs or len(tag.contents) != 1 or type(tag.contents[0]) is not NavigableString:
            return None
        return tag.contents[0]

    if specs.parent.name == 'details' and getattr(label, 'name', None) == 'summary':
        label = direct_label(label)
    elif specs.parent.name != 'blockquote' or 'wh-quote' not in specs.parent.get('class', ()):
        return _EMPTY
    spec_label = direct_label(children[0])
    if type(label) is not NavigableString or spec_label is None:
        return _EMPTY
    parent = _heading_scope(str(label), _EMPTY)
    scope = _heading_scope(str(spec_label), parent)
    return scope if scope[1] else _EMPTY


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
        if not current[0] and text.startswith(('2-Set Bonus:', '4-Set Bonus:')):
            current = _tier_bonus_scope(node, items)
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
                and not _skill_context(_inline_neighbor(node, before=True), _inline_neighbor(node, before=False))):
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


_GROUP_NAME = re.compile(r'[A-Z][a-z]+')
_GUARDIAN_GROUP = re.compile(r'(?<=2-Set Bonus: )Maul/Raze and Ravage(?= deal \d+% increased damage\b)'
                            r'|(?<=your next )Maul/Raze or Ravage(?= unleashes them\b)')
_DISC_NOTE = re.compile(r'(?<=making )Atonement(?= fall off less sharply in raid\b)'
                        r'|(?<=spreading )Atonements\b|(?<=ramp up )Atonements\b')


def _skill_mentions(text, cls, spec):
    for m in _WORD.finditer(text):
        name = m.group()
        key = name.casefold()
        if key not in _CLASSES and key not in _SPECS and key not in _COMMON_ENGLISH_NON_SKILL_WORDS and (
                _skill_context(text[:m.start()], text[m.end():]) or name == text):
            yield m, name
    if (cls, spec) == ('Druid', 'Guardian') and text.startswith(('2-Set Bonus:', '4-Set Bonus:')):
        for group in _GUARDIAN_GROUP.finditer(text):
            for m in _GROUP_NAME.finditer(text, *group.span()):
                yield m, m.group()
    if (cls, spec) == ('Priest', 'Discipline') and text.startswith('Developers’ notes:'):
        for m in _DISC_NOTE.finditer(text):
            yield m, 'Atonement'  # Consume the full plural; query only its evidenced central name.


def protect_units(glossary, texts, scopes, *, branch: str = 'retail'):
    """按文章版本和段落职责找到可保护的单词天赋。"""
    if branch in ('forever', 'classic'):
        return [glossary.protect(text) for text in texts]

    from botend.models import WowTalentNodeMetadata

    mentions = []
    names, classes = set(), set()
    for text, (cls, spec) in zip(texts, scopes):
        matches = list(_skill_mentions(text, cls, spec)) if cls else []
        if matches:
            names.update(key for _, key in matches)
            classes.add(cls)
        mentions.append(matches)

    translations = defaultdict(set)
    if names:
        from django.db.models import Case, IntegerField, Value, When
        from botend.models import WowTalentVersion

        target = branch or 'retail'
        branches = ('ptr', 'retail') if target == 'ptr' else (target,)
        version = WowTalentVersion.objects.filter(
            is_active=True, branch__in=branches,
        ).order_by(
            Case(When(branch=target, then=Value(0)), default=Value(1), output_field=IntegerField()),
            '-is_default_player_tree', '-id',
        ).values('pk')[:1]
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
        for m, key in matches:
            if key != m.group() and not glossary.allows_local_name(key):
                continue  # An inflection cannot bypass a fence on the canonical spelling.
            values = translations.get((cls, spec or None, key), set()) | translations.get((cls, '', key), set())
            if values:
                # Conflicting ranks/readings are not evidence for either a
                # talent name or a lower-priority world/NPC homonym.
                local.append((m, next(iter(values)) if len(values) == 1 else ''))
        result.append(glossary.protect(text, local_matches=local) if local else glossary.protect(text))
    return result
