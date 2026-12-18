"""为新闻译文添加有原文证据、且与文章同分支的实体引用。"""
from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import re
from threading import RLock
from time import monotonic
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag
from django.db import connection
from django.db.models import Case, Exists, F, OuterRef, Q, TextField, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform

from botend.constants.hero_talents import HERO_SUBTREE_NAME_ZH
from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, SPEC_CN
from botend.models import WowItemSnapshot, WowSpellSnapshot, WowTalentNodeMetadata
from botend.services.class_guide_content import safe_url
from botend.services.wow_data_branch import branch_item
from botend.services.wow_item_display import item_display_metadata
from botend.services.wow_news_glossary_service import _active_talent_version, article_tooltip_branch
from botend.services.wow_spell_display import SpellDisplayReader, node_spell_id, plain_text
from botend.templatetags.wow_tags import wow_icon_oss_url
from botend.wow.branches import spell_branch_aliases


_HAN = re.compile(r'[\u3400-\u9fff]')
_TWO_HAN = re.compile(r'[\u3400-\u9fff]{2}')
_HEADINGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
_SKIP = {'script', 'style', 'code', 'pre', 'button', 'a'}
_PLAIN_BLOCKS = {'paragraph', 'list_item', 'quote'}
_WORD_TOKEN = re.compile(r"[\w]+(?:['-][\w]+)*")
_INDEX_TTL = 300
_INDEX_LOCKS = {branch: RLock() for branch in ('retail', 'ptr')}
_INDEX_CACHE = {}
_MATERIALIZATION_INDEXES = ContextVar('article_materialization_indexes', default=None)
_DETAIL_LIMIT = 2048
_WOWHEAD_PATH = re.compile(
    r'/(?:(?:ptr|ptr-2|beta|cn|tbc|classic|cata|mop-classic)/)?(spell|item)=([0-9]{1,19})(?:/[^/]*)?/?$',
    re.I,
)
_ITEM_LINES = re.compile(r'(?m)^\s*(?:\+\s*\d|物品等级|装备[:：]|使用[:：]|被动[:：]|效果[:：])')
_STOP_NAMES = (set(CLASS_CN.values()) | set(SPEC_CN.values()) | set(HERO_SUBTREE_NAME_ZH.values())
               | set('伤害 治疗 生命 力量 敏捷 智力 耐力 护甲 暴击 急速 精通 全能 冷却 持续 效果 目标 范围 速度 移动 攻击 '
                     '防御 强化 爆发 反馈 平衡 恢复 暗影 火焰 冰霜 神圣 奥术 自然 物理 武器 防护 狂怒 野性 守护 戒律 '
                     '敏锐 奇袭 狂徒 浩劫 复仇 噬灭 鲜血 邪恶 惩戒 元素 增强 织雾 酒仙 踏风 痛苦 恶魔 毁灭 湮灭 恩护 增辉 '
                     '射击 生存 野兽 团队 副本 地下 任务 世界 时间 系统 选择 挑战 技能 天赋 物品 装备 套装 赛季 测试 更新 调整 改动 说明 奖励'.split()))


def _key(value):
    return ''.join(ch for ch in (value or '').casefold() if ch.isalnum())


_CLASS_HEADINGS = {
    _key(label): cls for cls in CLASS_SPEC_MAP for label in (cls, CLASS_CN.get(cls))
}
_SPEC_HEADINGS = {
    cls: {_key(label): spec for spec in specs for label in (spec, SPEC_CN.get(spec))}
    for cls, specs in CLASS_SPEC_MAP.items()
}
_CLASS_SPEC_HEADINGS = {
    combined: (cls, spec)
    for label, cls in _CLASS_HEADINGS.items() for alias, spec in _SPEC_HEADINGS[cls].items()
    if label and alias for combined in (label + alias, alias + label)
}


@dataclass(frozen=True)
class Reference:
    kind: str
    ident: int
    english: str
    name: str
    body: str
    icon: str
    cls: str = ''
    spec: str = ''
    full_item: bool = False


@dataclass(frozen=True)
class _BranchTooltipIndex:
    by_en_key: dict[str, list[tuple[str, int]]]
    first_words: set[str]
    max_words: int
    talent_links: dict[int, list[int]]
    details: OrderedDict = field(default_factory=OrderedDict)


class _ArticleSpellReader(SpellDisplayReader):
    def preload(self, spell_ids):
        # 已批量登记的 ID 只做字典查找，避免每个 get 遍历全部已加载 ID。
        missing = [sid for sid in spell_ids if sid not in self.rows]
        if missing:
            super().preload(missing)


def clear_news_tooltip_cache():
    with _INDEX_LOCKS['retail'], _INDEX_LOCKS['ptr']:
        _INDEX_CACHE.clear()


@contextmanager
def article_tooltip_index_session():
    """历史补建期间每个分支复用一次索引，退出后释放本批引用。"""
    token = _MATERIALIZATION_INDEXES.set({})
    try:
        yield
    finally:
        _MATERIALIZATION_INDEXES.reset(token)


def _branch_index(branch):
    indexes = _MATERIALIZATION_INDEXES.get()
    if indexes is None:
        return _current_branch_index(branch)
    if branch not in indexes:
        indexes[branch] = _current_branch_index(branch)
    return indexes[branch]


def _current_branch_index(branch):
    if connection.in_atomic_block:
        return _build_tooltip_index(branch)
    with _INDEX_LOCKS[branch]:
        cached = _INDEX_CACHE.get(branch)
        if cached and monotonic() < cached[0]:
            return cached[1]
        index = _build_tooltip_index(branch)
        _INDEX_CACHE[branch] = monotonic() + _INDEX_TTL, index
        return index


def _english_key(value):
    return ' '.join((value or '').replace('’', "'").casefold().split())


def _source_has(name, source, start):
    # 从命中的起点确认边界，避免对每个名称重新搜索全文。
    return re.compile(rf'(?<![\w\-]){re.escape(name)}(?![\w\-])').match(source, start) is not None


def _text_candidates(index, source):
    source = _english_key(source)
    tokens = list(_WORD_TOKEN.finditer(source))
    supported = set()
    candidates = set()
    for i, token in enumerate(tokens):
        word = token[0]
        if word not in index.first_words and word.removesuffix("'s") not in index.first_words:
            continue
        start = token.start()
        for j in range(i, min(i + index.max_words, len(tokens))):
            end = tokens[j].end()
            window = source[start:end]
            # 所有格也保留基础法术名，例如 Moonfire's damage。
            for key in (window, window.removesuffix("'s")):
                if key in index.by_en_key and key not in supported and _source_has(key, source, start):
                    supported.add(key)
                    candidates.update(index.by_en_key[key])
    return candidates


def _description(value, *, item=False):
    if not value:
        return ''
    value = BeautifulSoup(value, 'html.parser').get_text('\n' if item else ' ') if '<' in value else value
    if item:
        value = '\n'.join(line.strip() for line in value.splitlines() if line.strip())
        return value if '$' not in value and _HAN.search(value) else ''
    text = plain_text(value)
    return text if _HAN.search(text) else ''


def _icon(value):
    return safe_url(wow_icon_oss_url(value, size='small'), image=True) if value else ''


def _spell_body(display):
    return _description(display.get('description_zh')) or _description(display.get('aura_description_zh'))


def _link_id(tag):
    if any(p.name in _SKIP - {'a'} or 'guide-ref' in p.get('class', ()) for p in (tag, *tag.parents)):
        return None
    try:
        url = urlsplit(tag.get('href', ''))
    except ValueError:
        return None
    if url.scheme not in ('http', 'https') or url.netloc.casefold() not in ('wowhead.com', 'www.wowhead.com'):
        return None
    match = _WOWHEAD_PATH.fullmatch(url.path)
    if match and 0 < int(match[2]) <= 2**63 - 1:
        return match[1].lower(), int(match[2])
    return None


def _item_reference(item, branch):
    branches = item.metadata.get('branch_display', {})
    fields = branches.get(branch)
    if isinstance(fields, dict):
        item = branch_item(item, branch)
        for field in ('name', 'name_zh', 'description', 'description_zh', 'icon', 'source'):
            setattr(item, field, fields.get(field) or '')
        item._central_icon_provenance = (item.icon, item.source)
        item.metadata = {}
    elif branch != 'retail' or branches:
        return None
    # 批量取得快照后复用攻略的格式化逻辑，避免无分支的批量入口读回共享底稿。
    display = item_display_metadata(item.item_id, item, data_branch=branch, legacy_identity=True)
    body = _description(display['tooltip'], item=True) or _description(item.description_zh, item=True)
    icon = safe_url(display['icon_url'], image=True)
    return Reference('item', item.item_id, item.name, item.name_zh, body, icon,
                     full_item=bool(_ITEM_LINES.search(body)))


def _preferred_spell_rows(query, branches):
    # 同一技能 ID 的中文行按分支优先级选择。首选分支已有中文行时，历史别名不覆盖。
    preferred = Q(branch=branches[0])
    earlier = WowSpellSnapshot.objects.filter(locale='zhCN', spell_id=OuterRef('spell_id'))
    for i, alias in enumerate(branches[1:], start=1):
        preferred |= Q(branch=alias) & ~Exists(earlier.filter(branch__in=branches[:i]))
    return query.filter(preferred)


def _spell_reference(reader, sid):
    row = reader.rows.get(sid)
    if row is None:
        return None
    display = reader.get(sid)
    body = _spell_body(display)
    en = reader.english.get(sid)
    name = display.get('name_zh') or row.name_zh or (en and en.name_zh)
    if body and name and _HAN.search(name):
        icon = _icon(display.get('icon')) or _icon(row.icon) or (en and _icon(en.icon))
        english = display.get('name_en') or row.name or (en.name if en else '')
        return Reference('spell', sid, english, name, body, icon or '')
    return None


def _item_name_rows(branch):
    displays = KeyTransform('branch_display', 'metadata')
    branch_name = KeyTextTransform('name', KeyTransform(branch, displays))
    if branch == 'retail':
        branch_name = Case(
            When(Q(metadata__branch_display__isnull=True) | Q(metadata__branch_display={}), then=F('name')),
            default=branch_name,
            output_field=TextField(),
        )
    return WowItemSnapshot.objects.values_list('item_id', branch_name).iterator()


def _build_tooltip_index(branch):
    by_en_key = defaultdict(list)
    first_words = set()
    max_words = 0

    def add(kind, ident, english):
        nonlocal max_words
        key = _english_key(english)
        words = _WORD_TOKEN.findall(key)
        if 0 < len(words) <= 8:
            by_en_key[key].append((kind, ident))
            first_words.add(words[0])
            max_words = max(max_words, len(words))

    talent_links = defaultdict(list)
    if version := _active_talent_version(branch):
        nodes = WowTalentNodeMetadata.all_objects.filter(
            talent_version=version, is_current=True, localization_only=False,
        ).exclude(tree_type='hero_anchor').exclude(name='').exclude(name_zh='').order_by('pk').values_list(
            'pk', 'name', 'spell_id', 'display_spell_id',
        )
        for pk, name, skill, display in nodes.iterator():
            add('talent', pk, name)
            for sid in {skill, display} - {None, 0}:
                talent_links[sid].append(pk)

    branches = spell_branch_aliases(branch)
    snapshots = WowSpellSnapshot.objects.filter(branch__in=branches, locale='zhCN')
    displayable = ~Q(name='') & ~Q(name_zh='') & (~Q(description='') | ~Q(aura_description='') | ~Q(icon=''))
    rows = _preferred_spell_rows(snapshots.filter(displayable), branches)
    for sid, name in rows.values_list('spell_id', 'name').iterator():
        add('spell', sid, name)

    for ident, name in _item_name_rows(branch):
        if name and len(name.split()) >= 2:
            add('item', ident, name)
    return _BranchTooltipIndex(dict(by_en_key), first_words, max_words, dict(talent_links))


def _load_details(branch, keys):
    spell_ids = {ident for kind, ident in keys if kind == 'spell'}
    item_ids = {ident for kind, ident in keys if kind == 'item'}
    talent_ids = {ident for kind, ident in keys if kind == 'talent'}
    nodes = WowTalentNodeMetadata.all_objects.filter(pk__in=talent_ids).only(
        'class_name', 'spec_name', 'tree_type', 'node_id', 'spell_id', 'display_spell_id', 'talent_id',
        'name', 'name_zh', 'icon', 'description', 'description_zh',
    )
    node_spells = [(node, node_spell_id(node)) for node in nodes]
    branches = spell_branch_aliases(branch)
    reader = _ArticleSpellReader(branch)
    reader.rows.update(dict.fromkeys(spell_ids | {sid for _, sid in node_spells if sid}))
    snapshots = WowSpellSnapshot.objects.filter(spell_id__in=reader.rows)
    chinese = _preferred_spell_rows(snapshots.filter(locale='zhCN'), branches)
    english = snapshots.filter(branch=branches[0], locale='enUS')
    for row in (chinese | english).iterator():
        if row.locale == 'enUS':
            reader.english[row.spell_id] = row
        if row.locale == 'zhCN' or reader.rows[row.spell_id] is None:
            reader.rows[row.spell_id] = row

    details = dict.fromkeys(keys)
    for sid in spell_ids:
        details['spell', sid] = _spell_reference(reader, sid)
    for node, sid in node_spells:
        display = reader.get(sid, class_name=node.class_name, spec_name=node.spec_name, node_id=node.node_id)
        body = _spell_body(display) or _description(node.description_zh)
        ident = node.node_id or node.talent_id or sid
        if body and ident:
            icon = _icon(display.get('icon')) or _icon(node.icon)
            details['talent', node.pk] = Reference('talent', ident, node.name, node.name_zh, body, icon,
                                                   _key(node.class_name), _key(node.spec_name))
    for item in WowItemSnapshot.objects.filter(item_id__in=item_ids).iterator():
        ref = _item_reference(item, branch)
        if ref is not None and ref.body and ref.name:
            details['item', item.item_id] = ref
    return details


def _details_for(index, branch, keys):
    if connection.in_atomic_block:
        return _load_details(branch, keys)
    with _INDEX_LOCKS[branch]:
        found = {key: index.details[key] for key in keys if key in index.details}
    missing = keys - found.keys()
    if missing:
        loaded = _load_details(branch, missing)
        with _INDEX_LOCKS[branch]:
            index.details.update(loaded)
            while len(index.details) > _DETAIL_LIMIT:
                index.details.popitem(last=False)
        found.update(loaded)
    return found


def _fill_ptr_link_icons(by_link, links):
    # 有 PTR 说明时核对两分支身份。普通链接还须核对原文标签与文件 ID，绝不借用正式服说明。
    missing = {sid for kind, sid in links if kind == 'spell' and
               ((kind, sid) not in by_link or not by_link[kind, sid].icon)}
    if not missing:
        return
    from botend.services.combat_replay_activity import _game_icons

    retail = spell_branch_aliases('retail')
    names = defaultdict(set)
    icons = defaultdict(set)
    files = defaultdict(set)
    rows = WowSpellSnapshot.objects.filter(
        spell_id__in=missing, branch__in=(*retail, *spell_branch_aliases('ptr')), locale__in=('zhCN', 'enUS'),
    ).values_list('spell_id', 'branch', 'name', 'name_zh', 'icon', 'display_data__default')
    for sid, branch, name, zh, icon, display in rows:
        display = display or {}
        name = display.get('name_en') or name
        zh = display.get('name_zh') or zh
        if name:
            names[sid, branch in retail].add((_english_key(name), zh))
        if branch in retail and (published := _icon(icon)):
            icons[sid].add(published)
        artwork = display.get('icon')
        if branch in retail and (match := re.fullmatch(r'https://assets-ng\.maxroll\.gg/wow/icons/(\d+)\.webp', str(artwork))):
            files[sid].add(int(match[1]))
    verified = set()
    for sid in missing:
        ref = by_link.get(('spell', sid))
        ptr = names[sid, False]
        if ref and len(ptr) == 1 and ptr == names[sid, True]:
            english, zh = next(iter(ptr))
            if zh == ref.name and (not ref.english or _english_key(ref.english) == english):
                verified.add(sid)
    plain = {sid for sid in files if ('spell', sid) not in by_link and not names[sid, False]
             and len(names[sid, True]) == 1}
    for sid, file_id, name in _game_icons((verified - icons.keys()) | plain, {}):
        if published := _icon(name):
            if sid in plain and files[sid] == {file_id}:
                english, zh = next(iter(names[sid, True]))
                if _HAN.search(zh):
                    by_link['spell', sid] = Reference('spell', sid, english, zh, '', published)
            elif sid in verified:
                icons[sid].add(published)
    for sid in verified:
        if len(icons[sid]) == 1:
            by_link['spell', sid] = replace(by_link['spell', sid], icon=icons[sid].pop())


def _resolve_references(index, branch, source, links):
    candidates = _text_candidates(index, source)
    talents = {('talent', pk) for kind, sid in links if kind == 'spell'
               for pk in index.talent_links.get(sid, ())}
    details = _details_for(index, branch, candidates | links | talents)
    by_link = {}
    for kind, ident in links:
        ref = details[kind, ident]
        if ref:
            by_link[kind, ident] = ref
        elif kind == 'spell':
            alternatives = [
                Reference(kind, ident, node.english, node.name, node.body, node.icon)
                for pk in index.talent_links.get(ident, ()) if (node := details['talent', pk])
            ]
            if ref := _unambiguous(alternatives):
                by_link[kind, ident] = ref
    if branch == 'ptr':
        _fill_ptr_link_icons(by_link, links)
    by_name = defaultdict(list)
    for key in sorted(candidates):
        ref = by_link.get(key) or details[key]
        if (ref and ref.body and len(ref.name) >= 2 and _HAN.search(ref.name) and ref.name not in _STOP_NAMES
                and (ref.kind != 'item' or ref.icon)):
            by_name[ref.name].append(ref)
    return by_link, by_name


def _unambiguous(refs):
    if refs and len({(ref.name, ref.body) for ref in refs}) == 1:
        return min(refs, key=lambda ref: (not bool(ref.icon), ref.kind != 'talent', ref.ident))
    return None


def _resolve_name(name, refs, scope):
    cls, spec = map(_key, scope)
    scoped = [ref for ref in refs if cls and ref.cls == cls and (not spec or ref.spec in ('', spec))]
    if scoped:
        exact = [ref for ref in scoped if spec and ref.spec == spec]
        return _unambiguous(exact or scoped)
    if cls:
        refs = [ref for ref in refs if not ref.cls]
    if _TWO_HAN.fullmatch(name):
        refs = [ref for ref in refs if len(ref.english.split()) >= 2]
    return _unambiguous(refs)


def _heading_scope(text, scope):
    label = _key(text)
    if label in _CLASS_SPEC_HEADINGS:
        return _CLASS_SPEC_HEADINGS[label]
    if label in _CLASS_HEADINGS:
        return _CLASS_HEADINGS[label], ''
    cls = scope[0]
    spec = _SPEC_HEADINGS.get(cls, {}).get(label)
    return (cls, spec) if spec else None


def _is_label(tag):
    if tag.name not in ('strong', 'b'):
        return False
    if tag.parent.name not in ('p', 'li'):
        sibling = tag.next_sibling
        while type(sibling) is NavigableString and not sibling.strip():
            sibling = sibling.next_sibling
        return sibling is None or getattr(sibling, 'name', None) in ('ul', 'ol', 'br', 'p')
    return all(child is tag or (type(child) is NavigableString and not child.strip())
               or getattr(child, 'name', None) in ('ul', 'ol', 'br')
               for child in tag.parent.children)


def _enhance(tag, soup, ref, branch):
    tag['class'] = [*tag.get('class', ()), 'guide-ref']
    tag['data-reference-kind'] = ref.kind
    tag['data-reference-id'] = str(ref.ident)
    tag['data-reference-branch'] = branch
    if ref.full_item:
        tag['data-wow-item-tooltip'] = ref.body
        tag['data-wow-item-tooltip-name'] = ref.name
    else:
        tag['data-guide-tooltip'] = ''
        tag['data-tooltip-title'] = ref.name
        tag['data-tooltip-body'] = ref.body
    if tag.name == 'a' and type(tag.string) is NavigableString and (
        _english_key(tag.string) == _english_key(ref.english)
    ):
        tag.string.replace_with(NavigableString(ref.name))
    if ref.icon and not tag.find('img'):
        tag.insert(0, soup.new_tag('img', attrs={'src': ref.icon, 'alt': '', 'loading': 'lazy'}))
    if tag.name == 'a' and tag.get('data-wh-entity') == 'spell' and _HAN.search(tag.get_text()):
        # 中文行内引用由样式留间距，保留英文词间空格和换行。
        before, after = tag.previous_sibling, tag.next_sibling
        if type(before) is NavigableString and re.search(r'[\u3400-\u9fff。！？] +$', before):
            before.replace_with(before.rstrip(' '))
        if type(after) is NavigableString and re.match(r' +[\u3400-\u9fff，。！？]', after):
            after.replace_with(after.lstrip(' '))


def _spell_label(anchor, source_labels, ref):
    if not source_labels or anchor.get('data-wh-entity') != 'spell' or type(anchor.string) is not NavigableString:
        return ''
    labels = source_labels.get(anchor.get('href'))
    if not labels or len(labels) != 1:
        return ''
    source = next(iter(labels))
    if ref and source == _english_key(ref.english):
        return ref.name
    # 套装被动效果可能没有可展示的技能说明，按英文标签核对职业和专精。
    match = re.fullmatch(r'([a-z ]+) (\d+\.\d+) class set ([24])pc', source)
    if match and (identity := _CLASS_SPEC_HEADINGS.get(_key(match[1]))):
        cls, spec = identity
        return f'{SPEC_CN[spec]}{CLASS_CN[cls]} {match[2]} 职业套装 {match[3]} 件套'
    return ''


def _decorate(blocks, branch, english, source_labels=None):
    documents = []
    for block in blocks:
        soup = None
        if block.get('type') == 'html':
            soup = BeautifulSoup(block.get('html') or '', 'html.parser')
        elif block.get('type') in _PLAIN_BLOCKS and block.get('text'):
            soup = BeautifulSoup('', 'html.parser')
            soup.append(NavigableString(block['text']))
        documents.append((block, soup))
    links = {link for _, doc in documents if doc for anchor in doc.find_all('a') if (link := _link_id(anchor))}
    if not any(doc for _, doc in documents) or not (english.strip() or links):
        return blocks
    index = _branch_index(branch)
    by_link, by_name = _resolve_references(index, branch, english, links)
    if not by_link and not by_name and not source_labels:
        return blocks
    names = sorted(by_name, key=lambda name: (-len(name), name))
    pattern = re.compile('|'.join(map(re.escape, names))) if names else None
    scope = ('', '')
    output = []
    for block, soup in documents:
        block_type = block.get('type')
        if block_type == 'heading':
            scope = _heading_scope(block.get('text'), scope) or ('', '')
        if soup is None:
            output.append(block.copy())
            continue
        changed = False
        heading = None
        if block_type != 'html' and (detected := _heading_scope(block['text'], scope)):
            scope = detected
            output.append(block.copy())
            continue
        for node in list(soup.descendants):
            if node.parent is None:
                continue
            parents = tuple(node.parents)
            if any(p.name in _SKIP or 'guide-ref' in p.get('class', ()) for p in parents):
                continue
            if isinstance(node, Tag):
                if node.name == 'a' and (link := _link_id(node)):
                    ref = by_link.get(link)
                    if (link[0] == 'spell' and node.get('data-wh-id') == str(link[1])
                            and (label := _spell_label(node, source_labels, ref))):
                        node.string.replace_with(NavigableString(label))
                        if ref and not ref.body and ref.icon and not node.img:
                            node.insert(0, soup.new_tag('img', attrs={'class': 'wh-inline-icon', 'src': ref.icon,
                                                                      'alt': '', 'loading': 'lazy'}))
                        changed = True
                    if ref and ref.body:
                        _enhance(node, soup, ref, branch)
                        changed = True
                elif node.name in _HEADINGS or _is_label(node):
                    if not any(p.name in _HEADINGS or p is heading for p in parents):
                        heading = node
                        scope = _heading_scope(node.get_text(' ', strip=True), scope) or ('', '')
                continue
            if not pattern or type(node) is not NavigableString or any(
                p.name in _HEADINGS or p is heading for p in parents
            ):
                continue
            start = 0
            for match in pattern.finditer(node):
                name = match[0]
                if ref := _resolve_name(name, by_name[name], scope):
                    if start < match.start():
                        node.insert_before(NavigableString(node[start:match.start()]))
                    tag = soup.new_tag('span', attrs={'tabindex': '0', 'role': 'button'})
                    tag.string = name
                    _enhance(tag, soup, ref, branch)
                    node.insert_before(tag)
                    start = match.end()
            if start:
                node.replace_with(NavigableString(node[start:]))
                changed = True
        output.append({**block, 'html': str(soup)} if changed else block.copy())
    return output


def _english_text(blocks, source_labels=None):
    parts = []
    for block in blocks or ():
        if block.get('type') != 'html':
            parts.append(block.get('text') or '')
            continue
        soup = BeautifulSoup(block.get('html') or '', 'html.parser')
        if source_labels is not None:
            for anchor in soup.select('a[data-wh-entity="spell"][href]'):
                if (link := _link_id(anchor)) and link[0] == 'spell' and anchor.get('data-wh-id') == str(link[1]):
                    source_labels[anchor['href']].add(_english_key(anchor.get_text(strip=True)))
        for tag in soup.select('script, style, code, pre'):
            tag.decompose()
        # 保留行内强调与链接中的空格，分隔各段以防跨段误拼接。
        for tag in soup.select('p, li, div, h1, h2, h3, h4, h5, h6, blockquote, br'):
            tag.insert_before(NavigableString('\n'))
        parts.append(soup.get_text())
    return '\n'.join(parts)


def decorate_article_blocks_with_tooltips(blocks_cn, *, article, blocks_en=None, content_en=''):
    branch = article_tooltip_branch(article)
    if not branch or not blocks_cn:
        return blocks_cn
    source_labels = defaultdict(set)
    english = _english_text(blocks_en, source_labels) or _english_text([{'type': 'html', 'html': content_en}])
    return _decorate(blocks_cn, branch, english, source_labels)


def decorate_legacy_pairs_with_tooltips(pairs, *, article):
    branch = article_tooltip_branch(article)
    if not branch or not pairs:
        return pairs
    english = '\n'.join(str(pair.get('original') or '') for pair in pairs if isinstance(pair, dict))
    blocks = [{'type': 'paragraph', 'text': str(pair.get('translated') or '')}
              if isinstance(pair, dict) else {} for pair in pairs]
    return [{**pair, 'translated_html': block['html']} if 'html' in block else pair
            for pair, block in zip(pairs, _decorate(blocks, branch, english))]
