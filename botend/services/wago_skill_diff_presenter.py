"""按玩家可见效果组织 Wago 构建差分报告。"""

import hashlib
import html
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from math import isfinite
from pathlib import Path

from django.conf import settings

from botend.constants.wow import CLASS_CN, SPEC_CN, canonical_class_spec
from botend.services.simc_benchmark_result_snapshot import _load, _lock, _write
from botend.services.wow_skill_report_metadata import wowhead_spell_url


CLASS_KEYS = ('', 'Warrior', 'Paladin', 'Hunter', 'Rogue', 'Priest', 'DeathKnight',
              'Shaman', 'Mage', 'Warlock', 'Monk', 'Druid', 'DemonHunter', 'Evoker')
SET_NAME = re.compile(r'(.+?)\s+(\d+\.\d+(?:\.\d+)?)\s+Class Set\s+([24])\s*pc\b', re.I)
TEST_NAME = re.compile(r'^(?:\[(?:DNT|PH|NYI)\]|\(DNT\)|(?:QA|TEST)\s)', re.I)
SPELL_REF = re.compile(r'\$(?:@spell(?:desc|aura|name)(\d+)|(\d+)[a-z])', re.I)
CJK = re.compile(r'[\u3400-\u9fff]')
NUM = r'[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:%\s*(?:攻击强度|法术强度)|%)?'
INLINE = re.compile(fr'(?P<number>{NUM})|(?P<word>[A-Za-z]+(?:[\'’-][A-Za-z]+)*)|\s+|.', re.S)
TOKEN = re.compile(r'\[\[DIFF_\d+\]\]')
ROW_ID_KEYS = {'ID', 'SpellID', 'DifficultyID', 'ContentTuningID', 'EffectIndex'}
ADDED_REMOVED_KEYS = ROW_ID_KEYS | {'Effect', 'EffectAura'}
COEFFICIENTS = {'BonusCoefficientFromAP', 'EffectBonusCoefficient', 'Coefficient'}
BASE_POINTS = {'EffectBasePoints', 'EffectBasePointsF'}
TIMES = {
    'ProcCategoryRecovery': '触发间隔', 'RecoveryTime': '冷却时间', 'CooldownRecoveryTime': '冷却时间',
    'CategoryRecoveryTime': '分类冷却时间', 'StartRecoveryTime': '公共冷却时间',
    'ChargeRecoveryTime': '充能恢复时间', 'EffectAuraPeriod': '周期效果间隔', 'EffectAmplitude': '效果间隔',
    'Duration': '持续时间', 'MaxDuration': '最长持续时间', 'CastingTime': '施法时间',
}
NUMERIC = COEFFICIENTS | BASE_POINTS | {'PowerCostPct', 'PvpMultiplier'} | TIMES.keys()
SECTIONS = {'tier-set': '职业套装', 'class': '职业改动', 'pvp': '玩家对玩家（PvP）'}
TONES = {'buff': '增强', 'nerf': '削弱', 'mechanism': '机制'}


def number(value):
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if isfinite(result) else None


def format_clean_number(value):
    result = number(value)
    if result is None:
        return str(value or '')
    # 显示一位小数，极小的非零数额外保留有效位。
    if 0 < abs(result) < 0.05:
        return f'{result:.2g}'
    return f'{result:.1f}'.removesuffix('.0') if result else '0'


def format_delta_pct(before, after):
    old, new = number(before), number(after)
    if not old or new is None:
        return ''
    percent = 100 * (new - old) / abs(old)
    return f'{percent:+.0f}%' if abs(percent) >= 10 else f'{percent:+.1f}%'


def coefficient(value):
    return f'{value * 100:.0f}%'


def tier_set(name):
    match = SET_NAME.fullmatch(name.strip())
    if match:
        identity, patch, pieces = match.groups()
        for index, space in enumerate(identity):
            if space != ' ':
                continue
            pair = canonical_class_spec(identity[:index], identity[index + 1:])
            if pair:
                cls, spec = pair
                return CLASS_KEYS.index(cls), SPEC_CN[spec], patch, pieces
    return None


@dataclass(frozen=True)
class Change:
    spell_id: int
    table: str
    key: str
    old: str
    new: str
    effect: str

    @property
    def minor(self):
        return (self.key in ROW_ID_KEYS or self.key in ('CastingTimeIndex', 'EffectAttributes')
                or 'InterruptFlags' in self.key
                or self.table == 'spellmisc' and self.key.startswith(('Attribute', 'Flags'))
                or self.key.endswith('ID') or self.key.endswith('Index'))

    @property
    def pvp(self):
        return 'pvp' in self.key.lower()


def changes_for(spell_id, entry):
    for table, rows in entry.get('diffs', {}).items():
        for row in rows:
            meta = row.get('meta') or {}
            effect = str(meta.get('Effect') or '')
            effect = {'3': '2', '8': '10', '69': 'absorb'}.get(str(meta.get('EffectAura')), effect)
            for field in row.get('fields') or ():
                key = field['field']
                old, new = (str(field[side]) if field.get(side) is not None else '' for side in ('before', 'after'))
                if row.get('action') in ('added', 'removed') and (
                    key in ADDED_REMOVED_KEYS or not old and number(new) == 0 or not new and number(old) == 0
                ):
                    continue
                a, b = number(old), number(new)
                if old == new or (key in NUMERIC and a is not None and b is not None
                                  and (a == b or a and b and abs(b - a) < abs(a) * 0.002)):
                    continue
                yield Change(spell_id, table, key, old, new, effect)


def _school_mask(value):
    n = number(value)
    if n is None or not n.is_integer() or n < 0:
        return value
    mask = int(n)
    schools = ('物理', '神圣', '火焰', '自然', '冰霜', '暗影', '奥术')
    labels = [label for bit, label in enumerate(schools) if mask & (1 << bit)]
    if mask & ~127:
        labels.append(f'其他系别 {mask & ~127:#x}')
    return '、'.join(labels) or '无'


def _field_display(change):
    key = change.key
    if key in COEFFICIENTS:
        effect = {'2': '伤害', '9': '伤害', '10': '治疗量', '30': '治疗量', '67': '治疗量',
                  '136': '治疗量', 'absorb': '吸收量'}.get(change.effect, '效果强度')
        stat = '攻击强度' if key == 'BonusCoefficientFromAP' else '法术强度'
        return effect, lambda value: f'{coefficient(value)} {stat}', 1
    if key == 'PvpMultiplier':
        return '在 PvP 战斗中的效果', coefficient, 1
    if key in BASE_POINTS:
        return '基础数值', format_clean_number, 1
    if key in TIMES or (change.pvp and 'duration' in key.lower()):
        return TIMES.get(key, 'PvP 持续时间'), lambda value: f'{format_clean_number(value / 1000)} 秒', -1
    if key in ('ProcChance', 'PowerCostPct'):
        return ('触发几率' if key == 'ProcChance' else '资源消耗'), lambda value: f'{format_clean_number(value)}%', (1 if key == 'ProcChance' else -1)
    if key == 'CumulativeAura':
        return '最大叠加层数', lambda value: f'{format_clean_number(value)} 层', 1
    if key == 'EffectChainTargets':
        return '弹跳目标数', format_clean_number, 1
    return '', format_clean_number, 0


def _tone(change):
    _, _, direction = _field_display(change)
    # 周期、持续时间和正负型基础数值的增减不总是增强或削弱。
    if change.key in ('Duration', 'MaxDuration', 'CastingTime', 'EffectAuraPeriod', 'EffectAmplitude') or (
        change.pvp and 'duration' in change.key.lower()
    ):
        return ''
    old, new = number(change.old), number(change.new)
    if direction and old is not None and new is not None and old >= 0 and new >= 0 and new != old:
        return 'buff' if (new - old) * direction > 0 else 'nerf'
    return ''


def _semantic(change):
    label, display, direction = _field_display(change)
    if change.key == 'SchoolMask':
        return ('法术系别改为 ' + _value('new', _school_mask(change.new))
                + '（原为 ' + _value('old', _school_mask(change.old)) + '）')
    if not label:
        return ''
    old, new = number(change.old), number(change.new)
    before = _value('old', display(old) if old is not None else change.old)
    after = _value('new', display(new) if new is not None else change.new)
    delta = format_delta_pct(old, new)
    if direction and delta and new != old:
        verb = ('延长' if new > old else '缩短') if change.key in TIMES else ('提高' if new > old else '降低')
        return f'{label}{verb} {delta[1:]}（{before} → {after}） <span class="delta">{delta}</span>'
    if old in (None, 0) and new and change.key == 'ProcCategoryRecovery':
        return f'新增触发间隔（{before} → {after}）'
    return f'{label}（{before} → {after}）'


def _value(kind, value):
    return f'<span class="diff-{kind}">{html.escape(str(value or "—"))}</span>'


def _description_diff(before, after):
    """按可见字词比较，数额、百分号与攻强/法强单位作为整体。"""
    a = [match[0] for match in INLINE.finditer(before)]
    b = [match[0] for match in INLINE.finditer(after)]
    pieces = []
    for action, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        old, new = ''.join(a[i:j]), ''.join(b[k:l])
        if action == 'equal':
            pieces.append((new, ''))
            continue
        fragment = []
        if old:
            fragment.append(_value('old', old))
        if new:
            fragment.append(_value('new', new))
        pieces.append(('', ' → '.join(fragment)))
    return pieces


def _protected(pieces):
    fragments = []

    def replace(fragment):
        token = f'[[DIFF_{len(fragments)}]]'
        fragments.append(fragment)
        return token

    source = ''.join(replace(markup) if markup else re.sub(
        rf'{TOKEN.pattern}|{NUM}', lambda match: replace(html.escape(match[0])), plain,
    ) for plain, markup in pieces)
    return source, fragments


def _valid_translation(source, value):
    if not isinstance(value, str) or not CJK.search(value):
        return False
    tokens = TOKEN.findall(value)
    plain = TOKEN.sub('', value)
    return Counter(tokens) == Counter(TOKEN.findall(source)) and not re.search(r'\d|\[\[|\]\]', plain)


def translate_descriptions(sources):
    """仅生成报告时使用。相同占位文本的译文可用于不同构建数值。"""
    if not sources:
        return {}
    root = Path(settings.BASE_DIR) / 'var' / 'wago-tooltip-zh-cache.json'
    path = Path(getattr(settings, 'WAGO_TOOLTIP_ZH_CACHE_PATH', root))
    try:
        with _lock(path.with_suffix('.lock')):
            translations = _load(path, {}) or {}
            normalized = {source: ' '.join(source.split()) for source in sources}
            keys = {source: hashlib.sha256(source.encode()).hexdigest() for source in set(normalized.values())}
            missing = sorted(source for source, key in keys.items() if key not in translations)
            cached_count = len(translations)
            for offset in range(0, len(missing), 12):
                batch = missing[offset:offset + 12]
                output = _translate_batch(batch)
                if len(output) != len(batch):
                    continue
                for source, value in zip(batch, output):
                    translations[keys[source]] = value.strip() if _valid_translation(source, value) else ''
            if len(translations) != cached_count:
                _write(path, translations)
            return {source: translations.get(keys[normalized[source]]) for source in sources}
    except (OSError, ValueError, TypeError):
        return {}


def _translate_batch(sources):
    from core.glm import GLMClient

    try:
        client = GLMClient(scope='translation')
        response = client.send_message(
            '将 JSON 数组逐项译为《魔兽世界》国服术语的简体中文。每个 [[DIFF_序号]] 是已核实的数值或改动片段，'
            '原样保留每个占位符，不添加数值，不添加 HTML。只输出同长度的 JSON 字符串数组。\n'
            + json.dumps(sources, ensure_ascii=False), thinking_type='disabled',
        )
        value = json.loads((response or '').strip().removeprefix('```json').removesuffix('```').strip())
        return value if isinstance(value, list) and len(value) == len(sources) else []
    except (OSError, RuntimeError, ValueError, TypeError):
        return []


def _render_description(source, fragments, translated):
    visible = translated if _valid_translation(source, translated) else source
    return TOKEN.sub(lambda match: fragments[int(match[0][7:-2])], html.escape(visible))


@dataclass(frozen=True)
class Spell:
    id: int
    name: str
    english: str
    classes: tuple
    tier: tuple | None
    icon: str
    changes: tuple
    references: frozenset


def _spell_groups(spells, mapped):
    """仅合并无独立专精映射且只有一个来源的副法术。"""
    owners = defaultdict(set)
    for root, spell in spells.items():
        if not any(not change.minor for change in spell.changes):
            continue
        for child in spell.references & spells.keys():
            if root != child and not mapped.get(child) and not spells[child].tier:
                owners[child].add(root)
    parent = {child: next(iter(roots)) for child, roots in owners.items() if len(roots) == 1}
    merged = defaultdict(list)
    for child in spells:
        root = child
        visited = set()
        while root in parent and root not in visited:
            visited.add(root)
            root = parent[root]
        if root not in visited and root != child:
            merged[root].append(child)
    removed = {child for children in merged.values() for child in children}
    return [(spell, spell.changes + tuple(change for child in merged[sid] for change in spells[child].changes))
            for sid, spell in spells.items() if sid not in removed]


def _class_label(class_id):
    return CLASS_CN[CLASS_KEYS[class_id]] if 0 < class_id < len(CLASS_KEYS) else '通用'


def _placements(spell, spell_to_specs, spec_to_class, spec_meta):
    if spell.tier:
        return [(spell.tier[0], spell.tier[1])]
    mapped = defaultdict(set)
    for spec_id in spell_to_specs.get(spell.id, ()):
        class_id = spec_to_class.get(spec_id)
        name = spec_meta.get(spec_id, {}).get('name', '')
        key = re.sub(r'[^a-z]', '', name.lower())
        spec = next((label for spec, label in SPEC_CN.items() if spec.lower() == key), name)
        if class_id and spec:
            mapped[class_id].add(spec)
    return [(class_id, '、'.join(sorted(mapped[class_id]))) for class_id in spell.classes] or [(0, '')]


def _change_tone(changes):
    tones = {_tone(change) for change in changes} - {''}
    return next(iter(tones)) if len(tones) == 1 else 'mechanism'


def present_report(*, spell_changes, spell_sources, spell_to_specs, spec_to_class, spec_meta,
                   branch, version_from, version_to, render_text, allow_ai_translate):
    spells = {}
    for sid, entry in sorted(spell_changes.items()):
        source = spell_sources[sid]
        name = source['name'] or source['english'] or f'技能 {sid}'
        english = source['english']
        if TEST_NAME.match(name.strip()) or TEST_NAME.match(english.strip()):
            continue
        changes = tuple(changes_for(sid, entry))
        if not changes:
            continue
        tier = tier_set(english) or tier_set(name)
        if tier:
            cid, spec, patch, pieces = tier
            name = f'{spec}{_class_label(cid)} {patch} 职业套装 {pieces}件'
        refs = set()
        for description in source['descriptions']:
            refs.update(int(a or b) for a, b in SPELL_REF.findall(description))
        spells[sid] = Spell(sid, name, english, tuple(sorted(source['classes'])), tier,
                            source['icon'], changes, frozenset(refs))

    groups = _spell_groups(spells, spell_to_specs)
    sections = {key: defaultdict(dict) for key in SECTIONS}
    counts = Counter()
    class_counts = Counter()
    descriptions = {}
    minor = []
    ai_sources = set()
    for spell, changes in groups:
        core = [change for change in changes if not change.minor]
        if not core:
            minor.append((spell, changes))
            continue
        counts['spell_count'] += 1
        counts[_change_tone(core)] += 1
        primary = 'tier-set' if spell.tier else 'class'
        pve = [change for change in core if not change.pvp]
        pvp = [change for change in core if change.pvp]
        if spell.tier and pve:
            counts['tier_count'] += 1
        if pvp:
            counts['pvp_count'] += 1
        for class_id, spec in _placements(spell, spell_to_specs, spec_to_class, spec_meta):
            if class_id:
                class_counts[class_id] += 1
            if pve:
                sections[primary][class_id].setdefault(spec, []).append((spell, pve, changes, True))
            if pvp:
                facts = tuple(change for change in changes if change.pvp or (not pve and change.minor))
                sections['pvp'][class_id].setdefault(spec, []).append((spell, pvp, facts, not pve))
        # PvP 系数常不出现在描述中，只有包含 PvE 变更的卡片显示技能说明。
        if pve:
            before, after, old_zh, new_zh = spell_sources[spell.id]['tooltip']
            if before or after:
                old, new = render_text(spell.id, before, after, old_zh, new_zh)
                if old == new and not spell.tier:
                    continue
                parts = [('', _description_diff(old, new), old_zh and new_zh)] if old and new else [('', [(old or new, '')], old_zh or new_zh)]
                if old and new and old_zh != new_zh:
                    parts = [('old', [(old, '')], old_zh), ('new', [(new, '')], new_zh)]
                elif not (old_zh or new_zh) and old and new and any(
                    re.search(r'[A-Za-z]{2,}', re.sub(r'<[^>]*>', '', fragment)) for _, fragment in parts[0][1]
                ):
                    parts = [('old', [(old, '')], False), ('new', [(new, '')], False)]
                descriptions[spell.id] = []
                for side, pieces, chinese in parts:
                    source, fragments = _protected(pieces)
                    descriptions[spell.id].append((side, source, fragments))
                    if allow_ai_translate and not chinese and re.search(r'[A-Za-z]{2,}', TOKEN.sub('', source)):
                        ai_sources.add(source)

    translated = translate_descriptions(sorted(ai_sources)) if ai_sources else {}
    counts['minor_count'] = len(minor)
    counts['class_count'] = len(class_counts)
    shown = Counter()

    def card(spell, core, facts, primary):
        shown[spell.id] += 1
        ident = f'spell-{spell.id}' if shown[spell.id] == 1 else f'spell-{spell.id}-view-{shown[spell.id]}'
        tone = _change_tone(core)
        tag = f'<span class="pieces">{spell.tier[3]}件</span>' if spell.tier else ''
        icon = f'<img class="spell-icon" src="{html.escape(spell.icon)}" alt="" loading="lazy" width="28" height="28">' if spell.icon else ''
        related = {change.spell_id for change in facts} - {spell.id}
        search = f'{spell.name} {spell.english} {spell.id} ' + ' '.join(
            f'{spells[sid].name} {sid}' for sid in sorted(related))
        title = html.escape(spell.name)
        if spell.tier:
            # 既有元数据脚本仍可补图。套装名称由构建与专精决定。
            title = f'<span class="spell-title" hidden>{title}</span><strong>{title}</strong>'
        else:
            title = f'<strong class="spell-title">{title}</strong>'
        summary = ''.join(f'<li>{rendered}</li>' for rendered in dict.fromkeys(
            _semantic(change) for change in core) if rendered)
        if core and not summary:
            summary = '<li>技能说明或作用机制有变动</li>'
        summary = f'<ul class="comparison">{summary}</ul>' if summary else ''
        tip = ''
        if primary and spell.id in descriptions:
            for side, source, fragments in descriptions[spell.id]:
                label = _value(side, '旧说明' if side == 'old' else '新说明') + ' ' if side else ''
                tip += f'<p class="tooltip-text">{label}{_render_description(source, fragments, translated.get(source))}</p>'
        details = []
        for change in facts:
            origin = f'副法术 #{change.spell_id} · ' if change.spell_id != spell.id else ''
            key = html.escape(f'{origin}{change.table}.{change.key}')
            details.append(f'<li><code>{key}</code> {_value("old", change.old)} → {_value("new", change.new)}</li>')
        return (
            f'<article class="spell" id="{ident}" data-tone="{tone}" data-search="{html.escape(search.lower())}">'
            f'<header class="spell-head">{icon}<div class="spell-title-row">{title}{tag}'
            f'<span class="spell-id">#{spell.id}</span><a href="{wowhead_spell_url(branch, spell.id)}" '
            f'target="_blank" rel="noopener noreferrer">Wowhead</a></div>'
            f'{f"<span class=direction>{TONES[tone]}</span>" if core else ""}</header>{summary}{tip}'
            f'<details class="tech-details"><summary>DB2 明细</summary><ul>{"".join(details)}</ul></details></article>'
        )

    body = []
    class_links = {}
    for section, classes in sections.items():
        body.append(f'<section class="diff-section" id="diff-{section}" data-section="{section}"><h2>{SECTIONS[section]}</h2>')
        for class_id, specs in sorted(classes.items()):
            anchor = f'diff-{section}-{class_id}'
            if class_id:
                class_links.setdefault(class_id, anchor)
            body.append(f'<div class="class-group" id="{anchor}"><h3>{_class_label(class_id)}</h3>')
            for spec, cards in sorted(specs.items()):
                heading = f'<h4>{html.escape(spec)}</h4>' if spec else ''
                body.append(f'<div class="spec-group">{heading}')
                body.extend(card(*args) for args in cards)
                body.append('</div>')
            body.append('</div>')
        if not classes:
            body.append('<p class="empty-section">此区没有核心变动。</p>')
        body.append('</section>')
    if minor:
        body.append(f'<details class="minor-section"><summary>底层机制与杂项字段变动（{len(minor)} 项，默认折叠）</summary>')
        body.extend(card(spell, [], facts, False) for spell, facts in minor)
        body.append('</details>')

    stats = ''.join(f'<span><b>{counts[key]}</b> {label}</span>' for key, label in (
        ('spell_count', '核心改动'), ('class_count', '涉及职业'), *TONES.items(),
    ))
    buttons = ''.join(f'<button type="button" data-filter-tone="{key}" aria-pressed="{str(key == "all").lower()}">{label}</button>'
                      for key, label in (('all', '全部'), *TONES.items()))
    links = ''.join(f'<a href="#diff-{key}">{value}</a>' for key, value in SECTIONS.items())
    links += ''.join(f'<a href="#{anchor}">{_class_label(cid)}</a>' for cid, anchor in sorted(class_links.items()))
    versions = html.escape(f'{version_from} → {version_to}')
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>职业技能改动</title>'
        f'<style>{STYLE}</style></head><body><div class="skill-report skill-report--v2">'
        f'<div class="diff-overview"><span class="diff-versions">{versions}</span>{stats}</div>'
        f'<div class="controls"><div class="diff-filters">{buttons}'
        '<input id="spellFilter" type="search" aria-label="搜索技能" placeholder="搜索技能名称或 ID"></div>'
        f'<nav class="diff-nav" aria-label="报告分区及职业">{links}</nav></div>'
        f'{"".join(body)}<p class="diff-empty" hidden role="status">没有符合条件的变动。</p>'
        '<footer>数值来自对应构建的 Wago DB2，百分比为相对前一构建的变化。</footer></div>'
        f'<script>{FILTER_SCRIPT}</script></body></html>'
    )
    stats = {key: counts[key] for key in ('spell_count', 'class_count', 'tier_count', 'pvp_count', 'minor_count', *TONES)}
    return document, {**stats, 'class_spell_counts': dict(class_counts)}


STYLE = '''
.skill-report--v2 {
  --surface: #fff; --subtle: #f4f6fb; --text: #172036; --muted: #4d5a72; --line: #d8dfec;
  --accent: #344e9e; --active: #e5edff; --old: #941e35; --old-bg: #fdebf0;
  --new: #116140; --new-bg: #dff5e9; --stick: 0px;
  max-width: 80rem; margin-inline: auto; color: var(--text); background: var(--surface);
  font: 0.91rem/1.55 system-ui, sans-serif; overflow-wrap: anywhere;
}
.portal-theme-dark .skill-report--v2 {
  --surface: #151b28; --subtle: #1f293b; --text: #ecf0f8; --muted: #b1bed3; --line: #37445a;
  --accent: #b3c7ff; --active: #263b66; --old: #ffb6c6; --old-bg: #4b2636;
  --new: #a0efd0; --new-bg: #153e33;
}
@media (prefers-color-scheme: dark) {
  html:not(.portal-theme-light) > body > .skill-report--v2 {
    --surface: #151b28; --subtle: #1f293b; --text: #ecf0f8; --muted: #b1bed3; --line: #37445a;
    --accent: #b3c7ff; --active: #263b66; --old: #ffb6c6; --old-bg: #4b2636;
    --new: #a0efd0; --new-bg: #153e33;
  }
}
.skill-report--v2 *, .skill-report--v2 { box-sizing: border-box; }
.skill-report--v2 [hidden] { display: none !important; }
.skill-report--v2 a { color: var(--accent); }
.skill-report--v2 :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.skill-report--v2 .diff-overview { display: flex; flex-wrap: wrap; gap: .3rem 1rem; align-items: baseline;
  padding: .85rem; border: 1px solid var(--line); border-radius: .75rem; background: var(--subtle); }
.skill-report--v2 .diff-versions { flex: 1 1 15rem; font-weight: 650; }
.skill-report--v2 .diff-overview b, .skill-report--v2 .delta { font-variant-numeric: tabular-nums; }
.skill-report--v2 .controls { position: sticky; top: var(--stick); z-index: 3; margin-block: .7rem;
  padding: .5rem; border: 1px solid var(--line); border-radius: .65rem; background: var(--surface); }
.skill-report--v2 .diff-filters, .skill-report--v2 .diff-nav { display: flex; flex-wrap: wrap; gap: .35rem; }
.skill-report--v2 .diff-nav { margin-top: .35rem; }
.skill-report--v2 .diff-nav a, .skill-report--v2 .diff-filters button { padding: .18rem .54rem; border: 1px solid var(--line);
  border-radius: 9rem; color: var(--accent); background: var(--subtle); font: inherit; text-decoration: none; }
.skill-report--v2 .diff-filters button { cursor: pointer; }
.skill-report--v2 .diff-filters [aria-pressed=true] { background: var(--active); border-color: var(--accent); }
.skill-report--v2 #spellFilter { flex: 1 1 12rem; min-width: 0; padding: .21rem .55rem; border: 1px solid var(--line);
  border-radius: .45rem; background: var(--surface); color: var(--text); font: inherit; }
.skill-report--v2 #spellFilter::placeholder { color: var(--muted); }
.skill-report--v2 .diff-section, .skill-report--v2 .class-group { scroll-margin-top: calc(var(--stick) + 10rem); }
.skill-report--v2 .diff-section { margin-block: 1.3rem; }
.skill-report--v2 h2, .skill-report--v2 h3, .skill-report--v2 h4 { color: var(--text); margin: 0; }
.skill-report--v2 h2 { font-size: 1.23rem; padding-block: .3rem; border-bottom: 1px solid var(--line); }
.skill-report--v2 .class-group { margin-top: .55rem; padding: .58rem; border: 1px solid var(--line); border-radius: .6rem; }
.skill-report--v2 h3 { font-size: 1rem; padding: .15rem .3rem; }
.skill-report--v2 h4 { font-size: .83rem; color: var(--muted); padding: .25rem .3rem; }
.skill-report--v2 .spell { padding: .48rem .35rem; border-top: 1px solid var(--line); }
.skill-report--v2 .spell-head, .skill-report--v2 .spell-title-row { display: flex; align-items: center; gap: .35rem .55rem; }
.skill-report--v2 .spell-title-row { flex: 1; min-width: 0; flex-wrap: wrap; }
.skill-report--v2 .spell-icon { display: inline-block; flex: 0 0 28px; width: 28px; height: 28px; border-radius: .28rem; }
.skill-report--v2 .spell-id, .skill-report--v2 footer, .skill-report--v2 .tech-details, .skill-report--v2 .empty-section { color: var(--muted); }
.skill-report--v2 .direction, .skill-report--v2 .pieces, .skill-report--v2 .delta {
  display: inline-block; flex-shrink: 0; padding: .05rem .43rem; border-radius: .4rem; font-size: .76rem; background: var(--subtle); }
.skill-report--v2 .spell[data-tone=buff] .direction { background: var(--new-bg); color: var(--new); }
.skill-report--v2 .spell[data-tone=nerf] .direction { background: var(--old-bg); color: var(--old); }
.skill-report--v2 .diff-old, .skill-report--v2 .diff-new { padding-inline: .16rem; border-radius: .2rem; box-decoration-break: clone; }
.skill-report--v2 .diff-old { background: var(--old-bg); color: var(--old); text-decoration: line-through; }
.skill-report--v2 .diff-new { background: var(--new-bg); color: var(--new); font-weight: 650; }
.skill-report--v2 .comparison, .skill-report--v2 .tech-details ul { padding: 0; list-style: none; margin: .28rem 0; }
.skill-report--v2 .comparison li + li { margin-top: .2rem; }
.skill-report--v2 .tooltip-text { background: var(--subtle); border-radius: .35rem; padding: .38rem .55rem; margin: .35rem 0; }
.skill-report--v2 summary { cursor: pointer; }
.skill-report--v2 .tech-details { font-size: .8rem; }
.skill-report--v2 .minor-section { margin-block: .85rem; padding: .6rem; border: 1px solid var(--line); border-radius: .6rem; }
.skill-report--v2 .minor-section .spell:first-of-type { margin-top: .5rem; }
.skill-report--v2 footer { font-size: .79rem; padding: .25rem 0; }
@media (max-width: 480px) {
  .skill-report--v2 .diff-nav { flex-wrap: nowrap; overflow-x: auto; }
  .skill-report--v2 .diff-nav a { flex-shrink: 0; }
}
'''


FILTER_SCRIPT = '''
(() => {
  const root = document.querySelector('.skill-report--v2');
  if (!root) return;
  const header = document.querySelector('.portal-header');
  if (header) {
    const syncTop = () => root.style.setProperty('--stick', `${header.offsetHeight}px`);
    syncTop();
    new ResizeObserver(syncTop).observe(header);
  }
  const input = root.querySelector('#spellFilter');
  const buttons = [...root.querySelectorAll('[data-filter-tone]')];
  const cards = [...root.querySelectorAll('.spell')];
  const minor = root.querySelector('.minor-section');
  let tone = 'all';
  function apply() {
    const term = input.value.trim().toLowerCase();
    cards.forEach(card => {
      const included = tone === 'all' || (card.dataset.tone === tone && !card.closest('.minor-section'));
      const title = card.querySelector('.spell-title')?.textContent.toLowerCase();
      card.hidden = !included || !(card.dataset.search.includes(term) || title?.includes(term));
    });
    root.querySelectorAll('.class-group, .spec-group').forEach(group => {
      group.hidden = !group.querySelector('.spell:not([hidden])');
    });
    if (minor) {
      minor.hidden = !minor.querySelector('.spell:not([hidden])');
      if (term && !minor.hidden) minor.open = true;
    }
    const active = term || tone !== 'all';
    root.querySelectorAll('.diff-section').forEach(section => {
      section.hidden = Boolean(active && !section.querySelector('.spell:not([hidden])'));
    });
    root.querySelector('.diff-empty').hidden = cards.some(card => !card.hidden) || !active;
  }
  input.addEventListener('input', apply);
  buttons.forEach(button => button.addEventListener('click', () => {
    tone = button.dataset.filterTone;
    buttons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    apply();
  }));
})();
'''
