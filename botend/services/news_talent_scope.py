"""Resolve one-word talent mentions only inside an identified class section."""
from collections import defaultdict
import re
from urllib.parse import parse_qs, urlsplit

from django.db import DatabaseError

from botend.constants.hero_talents import SPEC_HERO_SUBTREE_NAMES
from botend.constants.wow import CLASS_SPEC_MAP, SPEC_IDENTITY_MAP
from botend.services.article_content_service import (
    BeautifulSoup, INLINE_MARK, TEXT_BLOCK_TYPES, _has_english_prose, _wowhead_link_entity,
    html_block_translation_segments,
)
from botend.services.ptr_news_spell_names import current_ptr_news_build, current_ptr_news_names
from botend.services.wow_news_glossary_service import (
    ProtectedText, _COMMON_ENGLISH_NON_SKILL_WORDS, _extract_name_candidates, _name_candidate_queries,
    _skill_context, _source_term_aliases, active_spell_name_rows,
)
from utils.log import logger


_EMPTY = ('', '')
_CLASSES = {key.lower(): key for key in CLASS_SPEC_MAP}
_SPECS = {spec.lower(): spec for specs in CLASS_SPEC_MAP.values() for spec in specs}
# The normal glossary already handles multi-word talents. Match just the name,
# not its grammatical suffix, and never promote a lowercase common noun.
_WORD = re.compile(r"(?<![\w'’/-])[A-Z][a-zA-Z]+(?![\w/-])")
_SECTION = re.compile(r'(?:[A-Z][\w’\'-]*(?:\s+|$)|(?:and|of|the|for)\s+){1,8}$')
_FEEDBACK = re.compile(r'\bfeedback\b', re.I)
_FEEDBACK_BEFORE = re.compile(
    r'\b(?:(?:submit(?:ted|ting)?|provid(?:e|ed|ing)|giv(?:e|ing)|collect(?:ed|ing)?'
    r'|shar(?:e|ed|ing)|welcom(?:e|ed|ing))(?:\s+(?:us|your))?|player|community|your)\s+$', re.I,
)
_FEEDBACK_AFTER = re.compile(
    r'^\s+(?:threads?|forums?|surveys?)\b'
    r'|^\s*:\s*[^.?!:\n]{0,100}\b(?:testing|set design|discussion)\b', re.I,
)
_FEEDBACK_LIST_BEFORE = re.compile(
    r'\b(?:testing|bug reports?)\s*(?:,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)$', re.I,
)
_FEEDBACK_LIST_AFTER = re.compile(r'^\s*(?:[,;.!?)]|$)')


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


def _tier_bonus_scope(text, items):
    """A class label outside the list owns only the adjacent spec's bonus rows."""
    from bs4.element import NavigableString

    if len(items) != 2:
        return _EMPTY
    row, spec_item = items
    bonuses, specs = row.parent, spec_item.parent
    if (row.get_text().strip() != text or bonuses.name != 'ul' or bonuses.parent is not spec_item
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


def _html_units(segments, outer, headings):
    list_scopes = {}
    seen_headings = set()

    for segment in segments:
        node = segment.nodes[0]
        text = segment.visible_text
        heading = node.find_parent(re.compile('^h[1-6]$'))
        if heading is not None:
            if id(heading) not in seen_headings:
                seen_headings.add(id(heading))
                level = int(heading.name[1])
                while headings and headings[-1][0] >= level:
                    headings.pop()
                parent = headings[-1][1] if headings else outer
                headings.append((level, _heading_scope(heading.get_text(' ', strip=True), parent)))
            yield segment.source, _EMPTY
            continue
        current = headings[-1][1] if headings else outer
        items = node.find_parents('li')
        for li in items:
            if id(li) in list_scopes:
                current = list_scopes[id(li)]
                break
        if not current[0] and text.startswith(('2-Set Bonus:', '4-Set Bonus:')):
            current = _tier_bonus_scope(text, items)
        if items and (_heading_scope(text, current)[0] or text.isupper()):
            li = items[0]
            label = ''.join(str(c) if isinstance(c, str) else c.get_text() for c in li.contents
                            if getattr(c, 'name', None) not in ('ul', 'ol')).strip()
            if label == text:
                list_scopes[id(li)] = _heading_scope(text, current)
                yield segment.source, _EMPTY
                continue
        if current[0] and _WORD.fullmatch(text):
            current = _EMPTY
        yield segment.source, current


def block_text_items(blocks, segments_by_block=None):
    items, scopes = [], []
    outer = _EMPTY
    headings = []
    for index, block in enumerate(blocks):
        if block.get('type') == 'html':
            if segments_by_block is None:
                if not BeautifulSoup:
                    continue
                _, segments = html_block_translation_segments(block.get('html') or '')
            else:
                segments = segments_by_block.get(index, ())
            units = _html_units(segments, outer, headings)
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
                _skill_context(text[:m.start()], text[m.end():], scoped=bool(spec)) or name == text.strip()):
            yield m, name
    if (cls, spec) == ('Druid', 'Guardian') and text.startswith(('2-Set Bonus:', '4-Set Bonus:')):
        for group in _GUARDIAN_GROUP.finditer(text):
            for m in _GROUP_NAME.finditer(text, *group.span()):
                yield m, m.group()
    if (cls, spec) == ('Priest', 'Discipline') and text.startswith('Developers’ notes:'):
        for m in _DISC_NOTE.finditer(text):
            yield m, 'Atonement'  # Consume the full plural; query only its evidenced central name.


_MASKED_MARK = re.compile(r'\u2002[\u2000\u2001]+\u2003')
_WOWHEAD_SCOPE = {'ptr-2': 'ptr', 'ptr': 'wowt', 'beta': 'beta', 'cn': 'retail'}
_LINK_LABEL_PART = re.compile(
    rf'(?:{INLINE_MARK.pattern}|{_MASKED_MARK.pattern})|(?P<visible>[^⟦\u2002]+)'
)


def _link_parts(text, opening, closing):
    start = text.find(opening)
    if start < 0:
        return []
    start += len(opening)
    end = text.find(closing, start)
    if end < 0:
        return []
    return [m for m in _LINK_LABEL_PART.finditer(text, start, end) if m.lastgroup == 'visible' and m[0].strip()]


def _link_label(text, opening, closing):
    parts = _link_parts(text, opening, closing)
    return parts[0] if len(parts) == 1 else None


def linked_spell_terms(segments, branch, *, verify=True):
    """Identify plain labels on verified Wowhead spell links by ID and branch."""
    result = [{} for _ in segments]
    if branch in ('forever', 'classic'):
        return result
    candidates = defaultdict(list)
    for index, segment in enumerate(segments):
        if segment is None:
            continue
        for ident, tag in segment.tags.items():
            if tag.name != 'a':
                continue
            href = tag.get('href') or ''
            entity = _wowhead_link_entity(href)
            if not entity or entity[0] != 'spell' or len(entity[1]) > 18:
                continue
            parts = _link_parts(segment.source, f'⟦TAG_{ident}⟧', f'⟦/TAG_{ident}⟧')
            if not any(_has_english_prose(part[0]) for part in parts):
                continue
            result[index][ident] = ''  # Nonempty only with source evidence for this anchor.
            if len(parts) != 1 or not verify:
                continue
            url = urlsplit(href)
            prefix = url.path.split('/')[1].lower()
            if prefix in ('classic', 'tbc', 'cata', 'mop-classic', 'forever'):
                continue
            scope = _WOWHEAD_SCOPE.get(prefix, branch or 'retail')
            builds = parse_qs(url.query, keep_blank_values=True).get('build', [])
            label = parts[0].group().strip()
            candidates[scope].append((index, ident, int(entity[1]), label, builds))
    for scope, entries in candidates.items():
        try:
            ptr_build = None
            if scope in ('ptr', 'wowt'):
                ptr_build = current_ptr_news_build('wowxptr' if scope == 'ptr' else 'wowt') or ''
            ids = {entry[2] for entry in entries}
            query = active_spell_name_rows(scope, require_state=True, ptr_build=ptr_build)
            names = {sid: (en, zh, build) for sid, en, zh, build in query.filter(spell_id__in=ids).values_list(
                'spell_id', 'name', 'name_zh', 'snapshot_build',
            )} if query is not None else {}
            if scope == 'ptr' and ptr_build:
                names.update((sid, (en, zh, ptr_build)) for _, sid, en, zh in current_ptr_news_names(ptr_build) if sid in ids)
        except DatabaseError as exc:
            logger.warning('[WowNewsGlossary] cannot load spell link names: %s', str(exc)[:300])
            continue
        for index, ident, sid, label, builds in entries:
            en, zh, build = names.get(sid, ('', '', ''))
            if builds and builds != [build]:
                continue
            if re.search(r'[\u3400-\u9fff]', zh) and label.casefold().replace('’', "'") == en.casefold().replace('’', "'"):
                result[index][ident] = zh
    return result


def keeps_spell_link_terms(text, terms):
    for ident, chinese in terms.items():
        if not chinese:
            continue
        label = _link_label(text, f'⟦TAG_{ident}⟧', f'⟦/TAG_{ident}⟧')
        if not label or label[0].strip() != chinese:
            return False
    return True


def _mask_inline_marks(text):
    # 先用唯一的空白序列表示标签，让前后文判定能越过标签，同时保留原有占位符边界。
    marks = {}

    def replace(match):
        bits = f'{len(marks):b}'.translate(str.maketrans('01', '\u2000\u2001'))
        key = '\u2002' + bits + '\u2003'
        marks[key] = match[0]
        return key

    return INLINE_MARK.sub(replace, text), marks


def _restore_inline_marks(protected, marks):
    if not marks:
        return protected
    return ProtectedText(_MASKED_MARK.sub(lambda match: marks[match[0]], protected.text), protected.replacements)


def _scoped_spell_terms(text, scopes, branch):
    from botend.models import WowSpecSpellMapSnapshot

    identities = {sid: scope for sid, scope in SPEC_IDENTITY_MAP.items() if scope in scopes}
    candidates = {name for name in _extract_name_candidates(text) if len(name.split()) > 1}
    result = defaultdict(lambda: defaultdict(set))
    if not identities or not candidates:
        return result
    try:
        ptr_build = None
        if branch == 'ptr':
            ptr_build = current_ptr_news_build() or ''
            for spec_id, _spell_id, name, chinese in current_ptr_news_names(ptr_build):
                if spec_id in identities and name in candidates:
                    for alias in _source_term_aliases(name, text):
                        result[identities[spec_id]][alias].add(chinese)
        names = active_spell_name_rows(branch, require_state=True, ptr_build=ptr_build)
        if names is None:
            return result
        # Both ends of a printed title must agree on build and product.
        indexed = {(scope, alias) for scope, aliases in result.items() for alias in aliases}
        for batch in _name_candidate_queries(names, candidates):
            verified = {(game_branch, build, sid): (name, chinese) for sid, game_branch, build, name, chinese
                        in batch.values_list('spell_id', 'branch', 'snapshot_build', 'name', 'name_zh')}
            if not verified:
                continue
            relations = WowSpecSpellMapSnapshot.objects.filter(
                branch__in={key[0] for key in verified}, snapshot_build__in={key[1] for key in verified},
                locale='enUS', spec_id__in=identities, spell_id__in={key[2] for key in verified},
            )
            for game_branch, build, sid, spec_id in relations.values_list('branch', 'snapshot_build', 'spell_id', 'spec_id'):
                name, chinese = verified.get((game_branch, build, sid), ('', ''))
                if re.search(r'[\u3400-\u9fff]', chinese):
                    for alias in _source_term_aliases(name, text):
                        scope = identities[spec_id]
                        if (scope, alias) not in indexed:
                            result[scope][alias].add(chinese)
    except DatabaseError as exc:
        logger.warning('[WowNewsGlossary] cannot load scoped spell names: %s', str(exc)[:300])
    return result


def protect_units(glossary, texts, scopes, *, branch: str = 'retail', link_terms=None):
    """按文章版本和段落职责找到可保护的单词天赋。"""
    masked = [_mask_inline_marks(text) for text in texts]
    if branch in ('forever', 'classic'):
        return [_restore_inline_marks(glossary.protect(text), marks) for text, marks in masked]

    from botend.models import WowTalentNodeMetadata

    mentions = []
    names, classes = set(), set()
    for (text, _), (cls, spec) in zip(masked, scopes):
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

    scoped_spells = (_scoped_spell_terms('\n'.join(t for (t, _), (_, spec) in zip(masked, scopes) if spec),
                                       set(scopes), branch) if glossary.allows_current_spell_links else {})
    result = []
    for index, ((text, marks), (cls, spec), matches) in enumerate(zip(masked, scopes, mentions)):
        local = []
        for m, key in matches:
            if key != m.group() and not glossary.allows_local_name(key):
                continue  # An inflection cannot bypass a fence on the canonical spelling.
            values = translations.get((cls, spec or None, key), set()) | translations.get((cls, '', key), set())
            if values:
                # Conflicting ranks/readings are not evidence for either a
                # talent name or a lower-priority world/NPC homonym.
                local.append((m, next(iter(values)) if len(values) == 1 else ''))
        guarded = []
        if link_terms and link_terms[index]:
            masked_by_marker = {marker: mask for mask, marker in marks.items()}
            for ident, chinese in link_terms[index].items():
                opening = masked_by_marker.get(f'⟦TAG_{ident}⟧')
                if opening:
                    parts = _link_parts(text, opening, masked_by_marker[f'⟦/TAG_{ident}⟧'])
                    guarded.extend((part, chinese if len(parts) == 1 else '') for part in parts)
        exact = []
        for name, values in scoped_spells.get((cls, spec), {}).items():
            for match in re.finditer(r'(?<![\w])' + re.escape(name) + r'(?![\w])', text, re.I):
                exact.append((match, next(iter(values)) if len(values) == 1 else ''))
        for match in _FEEDBACK.finditer(text):
            before, after = text[:match.start()], text[match.end():]
            if (_FEEDBACK_BEFORE.search(before) or _FEEDBACK_AFTER.match(after)
                    or (_FEEDBACK_LIST_BEFORE.search(before) and _FEEDBACK_LIST_AFTER.match(after))):
                exact.append((match, '反馈'))
        protected = glossary.protect(text, local_matches=local, exact_matches=exact, guarded_matches=guarded)
        result.append(_restore_inline_marks(protected, marks))
    return result
