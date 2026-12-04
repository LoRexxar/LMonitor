"""为新闻译文添加有原文证据、且与文章同分支的实体引用。"""
from collections import defaultdict
from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag
from django.db.models import Q

from botend.constants.hero_talents import HERO_SUBTREE_NAME_ZH
from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, SPEC_CN
from botend.models import WowItemSnapshot, WowSpellSnapshot, WowTalentNodeMetadata
from botend.services.class_guide_content import safe_url
from botend.services.wow_data_branch import branch_item
from botend.services.wow_item_display import item_display_metadata
from botend.services.wow_news_glossary_service import (
    _NAME_CONNECTORS, _active_talent_version, _extract_name_candidates, _name_candidate_queries,
    article_tooltip_branch,
)
from botend.services.wow_spell_display import SpellDisplayReader, node_spell_id, plain_text
from botend.templatetags.wow_tags import wow_icon_oss_url
from botend.wow.branches import spell_branch_aliases


_HAN = re.compile(r'[\u3400-\u9fff]')
_TWO_HAN = re.compile(r'[\u3400-\u9fff]{2}')
_HEADINGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
_SKIP = {'script', 'style', 'code', 'pre', 'button', 'a'}
_PLAIN_BLOCKS = {'paragraph', 'list_item', 'quote'}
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


def _english_key(value):
    return ' '.join((value or '').replace('’', "'").casefold().split())


def _source_names(source):
    # SQL 用有限的名称集合查询，之后仍在原文中验证完整的词边界。
    def titled(match):
        word = match[0].lower()
        return word if word in _NAME_CONNECTORS else word.capitalize()

    candidates = _extract_name_candidates(source)
    candidates.update(_extract_name_candidates(re.sub(r"[A-Za-z][A-Za-z'’.-]*", titled, source)))
    return {variant for name in candidates for case in (name, name.lower())
            for variant in (case.replace('’', "'"), case.replace("'", '’'))}


def _source_has(name, source):
    name = _english_key(name)
    return bool(name and re.search(rf'(?<![\w\-]){re.escape(name)}(?![\w\-])', source))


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


def _load_references(branch, source, links):
    names = _source_names(source)
    spell_ids = {ident for kind, ident in links if kind == 'spell'}
    item_ids = {ident for kind, ident in links if kind == 'item'}
    spell_branches = spell_branch_aliases(branch)
    spells = WowSpellSnapshot.objects.filter(branch__in=spell_branches, locale='zhCN')
    spell_names = set()
    for query in _name_candidate_queries(spells.exclude(name_zh=''), names):
        spell_names.update(query.values_list('spell_id', flat=True))

    talents = {}
    if (names or spell_ids) and (version := _active_talent_version(branch)):
        nodes = WowTalentNodeMetadata.all_objects.filter(
            talent_version=version, is_current=True, localization_only=False,
        ).exclude(tree_type='hero_anchor').exclude(name_zh='').order_by('pk')
        for query in _name_candidate_queries(nodes.exclude(name=''), names):
            talents.update((node.pk, node) for node in query)
        if spell_ids:
            talents.update((node.pk, node) for node in nodes.filter(
                Q(spell_id__in=spell_ids) | Q(display_spell_id__in=spell_ids),
            ))

    reader = SpellDisplayReader(branch)
    reader.preload(spell_ids | spell_names | {node_spell_id(node) for node in talents.values()})
    # 同一业务分支的历史别名只在缺少当前中文行时补位。
    missing = {sid for sid, row in reader.rows.items() if not row or row.locale != 'zhCN'}
    if missing:
        pending = {alias: {} for alias in spell_branches[1:]}
        for row in spells.filter(branch__in=pending, spell_id__in=missing):
            pending[row.branch][row.spell_id] = row
        for rows in reversed(pending.values()):
            reader.rows.update(rows)

    by_name, by_link = defaultdict(list), {}
    talent_links = defaultdict(list)
    for node in talents.values():
        sid = node_spell_id(node)
        display = reader.get(sid, class_name=node.class_name, spec_name=node.spec_name, node_id=node.node_id)
        body = _spell_body(display) or _description(node.description_zh)
        if not body:
            continue
        icon = _icon(display.get('icon')) or _icon(node.icon)
        ident = node.node_id or node.talent_id or sid
        if ident:
            by_name[node.name_zh].append(Reference(
                'talent', ident, node.name, node.name_zh, body, icon, _key(node.class_name), _key(node.spec_name),
            ))
        for linked in {node.spell_id, node.display_spell_id} & spell_ids:
            talent_links[linked].append(Reference('spell', linked, node.name, node.name_zh, body, icon))

    for sid in sorted(spell_ids | spell_names):
        row = reader.rows[sid]
        display = reader.get(sid)
        body = _spell_body(display)
        if body:
            ref = Reference('spell', sid, row.name, display.get('name_zh') or row.name_zh,
                            body, _icon(display.get('icon')))
            if sid in spell_ids and ref.name:
                by_link['spell', sid] = ref
            if sid in spell_names:
                by_name[ref.name].append(ref)
        if sid in spell_ids and ('spell', sid) not in by_link and (ref := _unambiguous(talent_links[sid])):
            by_link['spell', sid] = ref

    items = WowItemSnapshot.objects.all()
    item_rows = {item.item_id: item for item in items.filter(item_id__in=item_ids)}
    item_names = sorted(name for name in names if len(name.split()) >= 2)
    for query in _name_candidate_queries(items, item_names):
        item_rows.update((item.item_id, item) for item in query)
    for offset in range(0, len(item_names), 400):
        item_rows.update((item.item_id, item) for item in items.filter(
            **{f'metadata__branch_display__{branch}__name__in': item_names[offset:offset + 400]},
        ))
    for item in item_rows.values():
        ref = _item_reference(item, branch)
        if ref is None or not ref.body or not ref.name:
            continue
        if ref.ident in item_ids:
            by_link['item', ref.ident] = ref
        if ref.icon and len(ref.english.split()) >= 2:
            by_name[ref.name].append(ref)

    source = _english_key(source)
    by_name = {
        name: supported for name, refs in by_name.items()
        if len(name) >= 2 and _HAN.search(name) and name not in _STOP_NAMES
        if (supported := [ref for ref in refs if _source_has(ref.english, source)])
    }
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


def _decorate(blocks, branch, english):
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
    by_link, by_name = _load_references(branch, english, links)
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
                if node.name == 'a' and (ref := by_link.get(_link_id(node))):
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


def _english_text(blocks):
    parts = []
    for block in blocks or ():
        if block.get('type') != 'html':
            parts.append(block.get('text') or '')
            continue
        soup = BeautifulSoup(block.get('html') or '', 'html.parser')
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
    english = _english_text(blocks_en) or _english_text([{'type': 'html', 'html': content_en}])
    return _decorate(blocks_cn, branch, english)


def decorate_legacy_pairs_with_tooltips(pairs, *, article):
    branch = article_tooltip_branch(article)
    if not branch or not pairs:
        return pairs
    english = '\n'.join(str(pair.get('original') or '') for pair in pairs if isinstance(pair, dict))
    blocks = [{'type': 'paragraph', 'text': str(pair.get('translated') or '')}
              if isinstance(pair, dict) else {} for pair in pairs]
    return [{**pair, 'translated_html': block['html']} if 'html' in block else pair
            for pair, block in zip(pairs, _decorate(blocks, branch, english))]
