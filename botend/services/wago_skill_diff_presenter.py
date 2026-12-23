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
from django.db import close_old_connections, connection

from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, SPEC_CN, SPEC_ICON, canonical_class_spec
from botend.services.simc_benchmark_result_snapshot import _load, _lock, _write
from botend.services.wow_skill_report_metadata import wowhead_spell_url
from botend.templatetags.wow_tags import wow_icon_oss_url


CLASS_KEYS = ('', 'Warrior', 'Paladin', 'Hunter', 'Rogue', 'Priest', 'DeathKnight',
              'Shaman', 'Mage', 'Warlock', 'Monk', 'Druid', 'DemonHunter', 'Evoker')
SET_NAME = re.compile(r'(.+?)\s+(\d+\.\d+(?:\.\d+)?)\s+Class Set\s+([24])\s*pc\b', re.I)
TEST_NAME = re.compile(r'^(?:\[(?:DNT|PH|NYI)\]|\(DNT\)|(?:QA|TEST)\s)', re.I)
SPELL_REF = re.compile(r'\$(?:@spell(?:desc|aura|name)(\d+)|(\d+)[a-z])', re.I)
CJK = re.compile(r'[\u3400-\u9fff]')
NUM = r'[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:%(?:\s*(?:攻击强度|法术强度|(?:of\s+)?(?:Attack|Spell)\s+Power\b))?)?'
INLINE = re.compile(fr'(?P<number>{NUM})|(?P<word>[A-Za-z]+(?:[\'’-][A-Za-z]+)*)|\s+|.', re.S | re.I)
NUMBER = re.compile(NUM, re.I)
ENGLISH_COEFFICIENT_UNIT = re.compile(r'(?<=%)(\s*)(?:of\s+)?(Attack|Spell)\s+Power\b', re.I)
TOKEN = re.compile(r'\[\[(?:(?:DIFF_(?P<index>\d+))|(?P<close>/)?(?P<side>DEL|INS)_(?P<pair>\d+))\]\]')
REPLACEMENT = re.compile(r'(\[\[/DEL_(\d+)\]\])\s*(?=\[\[INS_\2\]\])')
DIFF_ARROW = '<span class="diff-arrow" aria-hidden="true"> → </span>'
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
SECTIONS = {'class': '职业改动', 'pvp': '玩家对玩家（PvP）'}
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
    if old is None or new is None or min(old, new) <= 0:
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
    evidence: str = ''
    source: str = ''
    effect_index: int | None = None
    source_build: str = ''
    source_push: int | None = None
    merged_push: int = 0
    reverted_push: int = 0
    derived: bool = False

    @property
    def formatting(self):
        if self.evidence or not self.key.endswith('_lang') or not self.old or not self.new:
            return False
        def normalized(text):
            return re.sub(r'\s+|(?<!\d)[.,，。]|[.,，。](?!\d)|[!！;；、]', '', text)
        return normalized(self.old) == normalized(self.new)

    @property
    def minor(self):
        return (self.formatting or self.key in ROW_ID_KEYS or self.key in ('CastingTimeIndex', 'EffectAttributes')
                or 'InterruptFlags' in self.key
                or self.table == 'spellmisc' and self.key.startswith(('Attribute', 'Flags'))
                or self.key.endswith('ID') or self.key.endswith('Index'))

    @property
    def pvp(self):
        return 'pvp' in self.key.lower()


HOTFIX_EVIDENCE = {
    'changed': '已核实热修前值 → 本次值',
    'legacy': '留档旧值 → 本次值 · 前次推送未核实',
    'baseline': '同版本客户端基表 → 本次热修（非前次热修值）',
    'observed': '仅本次值 · 热修前值未核实',
}


def hotfix_report_title(branch_label, current_build, from_push, to_push, sources, facts=(), *, spells=None,
                        spell_classes=None, build_only=False):
    from botend.services.wago_db2.schema import WagoDB2Schema

    schema = WagoDB2Schema()
    facts = facts or ()
    by_number = {str(current_build).rsplit('.', 1)[-1]: current_build}
    for fact in facts:
        build = fact.get('source_build')
        if build:
            by_number[str(build).rsplit('.', 1)[-1]] = build
    builds = sorted({str(row['build']) for row in sources if row.get('build')},
                    key=lambda value: (not value.isdecimal(), int(value) if value.isdecimal() else value))
    version = ' / '.join(by_number.get(value, f'构建 {value}') for value in builds) or current_build
    scope = f'Hotfix 单构建更新（仅 {current_build}）' if build_only else f'{version} · 热修'
    if spells:
        for evidence, label in (('changed', '技能调整'), ('baseline', '技能基表对照'),
                                ('legacy', '技能留档对照'), ('observed', '技能配置')):
            relevant = [sid for sid, entry in spells.items()
                        if any(change.evidence == evidence for change in changes_for(sid, entry, hotfix=True))]
            if relevant:
                break
        classes = Counter(cid for sid in relevant for cid in spell_classes[sid])
        class_names = '、'.join(_class_label(cid) for cid, _ in classes.most_common(2))
        if len(classes) > 2:
            class_names += f'等 {len(classes)} 职业'
        fields = Counter(_field_display(change)[0] for sid in relevant
                         for change in changes_for(sid, spells[sid], hotfix=True) if change.evidence == evidence)
        fields.pop('', None)
        topic = f'{class_names} {label}'
        if fields:
            topic += '（' + '、'.join(name for name, _ in fields.most_common(2)) + '）'
    else:
        measured = [fact['source'] for fact in facts if fact.get('after_verified') and (
            fact.get('before_verified') and fact.get('before_source') and fact.get('changes')
            or fact.get('client_baseline'))]
        inputs = measured or sources
        table_labels = {'spell': '法术文本', **schema.TABLE_LABELS}
        topics = Counter(table_labels.get(schema.table_key(row['table_name']), row['table_name']) for row in inputs)
        topic = '、'.join(name for name, _ in topics.most_common(2)) or '来源记录'
        statuses = {str(row.get('status')) for row in inputs}
        if statuses and statuses <= {'2', '3', '4'} and all(row.get('data') is None for row in inputs):
            topic += '失效记录'
        elif measured:
            topic += '字段对照'
        else:
            topic += '更新记录'
    interval = f'（push {from_push}→{to_push}）'
    return f'{branch_label} · {scope}：{topic}'[:255 - len(interval)] + interval


def changes_for(spell_id, entry, *, hotfix=False):
    for table, rows in entry.get('diffs', {}).items():
        for row in rows:
            meta = row.get('meta') or {}
            effect = str(meta.get('Effect') or '')
            effect = {'3': '2', '8': '10', '69': 'absorb'}.get(str(meta.get('EffectAura')), effect)
            if hotfix:
                action = row['action']
                if action == 'changed' and not (meta.get('BeforePushID') and meta.get('BeforeSourceBuild')):
                    action = 'legacy'
                source = f"{table} #{row['id']} · push {meta['PushID']} · {meta.get('SourceBuild') or '构建未核实'}"
                if meta.get('BeforePushID'):
                    source += f" · 前次 push {meta['BeforePushID']} / {meta.get('BeforeSourceBuild') or '构建未核实'}"
                if meta.get('BaselineMissing'):
                    source += ' · 同版本客户端基表无此记录'
                for field in row['fields']:
                    old, new = (str(field[side]) if field.get(side) is not None else '' for side in ('before', 'after'))
                    yield Change(spell_id, table, field['field'], '' if action == 'observed' else old,
                                 new, effect, action, source, meta.get('EffectIndex'),
                                 meta.get('SourceBuild') or '', meta['PushID'])
                continue
            for field in row.get('fields') or ():
                key = field['field']
                old, new = (str(field[side]) if field.get(side) is not None else '' for side in ('before', 'after'))
                if not field.get('derived') and row.get('action') in ('added', 'removed') and (
                    key in ADDED_REMOVED_KEYS or not old and number(new) == 0 or not new and number(old) == 0
                ):
                    continue
                a, b = number(old), number(new)
                if table == 'spelleffect' and key == 'PvpMultiplier' and (not old and b == 1 or not new and a == 1):
                    continue
                if old == new or (key in NUMERIC and a is not None and b is not None
                                  and (a == b or not field.get('reverted_push') and a and b and abs(b - a) < abs(a) * 0.002)):
                    continue
                yield Change(spell_id, table, key, old, new, effect, merged_push=field.get('merged_push', 0),
                             reverted_push=field.get('reverted_push', 0), derived=field.get('derived', False))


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
    if change.evidence and change.table == 'spelleffect' and key == 'Coefficient':
        return '装等缩放系数', format_clean_number, 0
    if key in COEFFICIENTS:
        effect = {'2': '伤害', '9': '伤害', '10': '治疗量', '30': '治疗量', '67': '治疗量',
                  '136': '治疗量', 'absorb': '吸收量'}.get(change.effect, '效果强度')
        stat = '攻击强度' if key == 'BonusCoefficientFromAP' else '法术强度'
        if change.reverted_push:
            return effect, lambda value: f'{value * 100:.9g}% {stat}', 0
        return effect, lambda value: f'{coefficient(value)} {stat}', 1
    if key == 'PvpMultiplier':
        return '在 PvP 战斗中的效果', coefficient, 1
    if key in BASE_POINTS:
        return '基础数值', lambda n: f'{n:.9g}', 1 if change.effect in ('2', '9', '10', '30', '67', '136', 'absorb') else 0
    if key == 'Range':
        return '射程', lambda n: f'{n:g} 码', 0
    if key == 'Duration' and not change.evidence:
        return '持续时间', lambda n: (f'{n / 60000:g} 分钟' if n >= 60000 and not n % 60000
                                  else f'{n / 1000:g} 秒'), 0
    if key == 'ManaCost':
        return '资源消耗', format_clean_number, 0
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
    if direction and old is not None and new is not None and old > 0 and new > 0 and new != old:
        return 'buff' if (new - old) * direction > 0 else 'nerf'
    return ''


def _semantic(change, *, neutral=False):
    if not change.evidence and change.key in ('Description_lang', 'AuraDescription_lang'):
        return ''
    label, display, direction = _field_display(change)
    if change.table in ('spellactivationoverlay', 'spellclassoptions'):
        label = '技能高亮触发' if change.table == 'spellactivationoverlay' else '职业技能覆盖'
        label += ' · ' + html.escape(change.key)
    if not change.evidence and not (change.old and change.new):
        value = change.new or change.old
        numeric = number(value)
        text = display(numeric) if numeric is not None else value
        label = label or html.escape(change.key)
        return (f'新增{label} {_value("new", text)}' if change.new else
                f'移除{label}（原值 {_value("old", text)}）')
    if change.table in ('spellactivationoverlay', 'spellclassoptions'):
        return f'{label}（{_value_pair(change.old, change.new)}）'
    if change.key == 'SchoolMask':
        pair = _value_pair(_school_mask(change.old) if change.old else '',
                           _school_mask(change.new) if change.new else '')
        return f'法术系别（{pair}）'
    if not label:
        if change.reverted_push or change.evidence and change.effect_index is not None and change.old and change.new:
            # 未核实参数指向时仍显示有证据的原始字段和值。
            return f'<code>{html.escape(change.key)}</code>（{_value_pair(change.old, change.new)}）'
        return ''
    old, new = number(change.old), number(change.new)
    pair = _value_pair(display(old) if old is not None else change.old,
                       display(new) if new is not None else change.new)
    if change.evidence:
        return f'{label}（{pair}）'
    delta = format_delta_pct(old, new)
    if not neutral and direction and delta and new != old:
        verb = ('延长' if new > old else '缩短') if change.key in TIMES else ('提高' if new > old else '降低')
        return f'{label}{verb} {delta[1:]}（{pair}） <span class="delta">{delta}</span>'
    if old in (None, 0) and new and change.key == 'ProcCategoryRecovery':
        return f'新增触发间隔（{pair}）'
    return f'{label}（{pair}）'


def _value(kind, value):
    tag = 'del' if kind == 'old' else 'ins'
    text = str(value)
    numeric = ' data-diff-number' if NUMBER.fullmatch(text) else ''
    return f'<{tag} class="diff-{kind}"{numeric}>{html.escape(text)}</{tag}>'


def _value_pair(old, new):
    return DIFF_ARROW.join(_value(kind, value) for kind, value in (('old', old), ('new', new))
                           if value is not None and value != '')


def _number_pair(old, new):
    return NUMBER.fullmatch(old.strip()) and NUMBER.fullmatch(new.strip())


def _small_island(text):
    if re.search(r'[.!?。！？\r\n\d]', text):
        return False
    letters = re.findall(r'[A-Za-z]+(?:[\'’-][A-Za-z]+)*|[\u3400-\u9fff]', text)
    return len(letters) <= (2 if CJK.search(text) and all(CJK.fullmatch(word) for word in letters) else 1)


def _description_diff(before, after):
    """返回逐段旧值、新值，以及是否为整段重做。"""
    a = [match[0] for match in INLINE.finditer(before)]
    b = [match[0] for match in INLINE.finditer(after)]
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    if before and after and max(len(before), len(after)) >= 24 and matcher.ratio() < .30:
        return [(before, after)], True

    pieces = []
    for action, i, j, k, l in matcher.get_opcodes():
        old, new = ''.join(a[i:j]), ''.join(b[k:l])
        if action != 'equal' and len(pieces) >= 2:
            left_old, left_new = pieces[-2]
            island_old, island_new = pieces[-1]
            if (left_old != left_new and island_old == island_new and _small_island(island_old)
                    and not (_number_pair(left_old, left_new) and _number_pair(old, new))):
                pieces[-2:] = [(left_old + island_old + old, left_new + island_new + new)]
                continue
        pieces.append((old, new))
    return pieces, False


def _localize_coefficient_units(text):
    return ENGLISH_COEFFICIENT_UNIT.sub(
        lambda match: match[1] + ('攻击强度' if match[2].lower() == 'attack' else '法术强度'), text,
    )


def _localized_numbers(pieces, chinese, *, chinese_before):
    changes = [(old, new) for old, new in pieces if old != new]
    if not changes or not all(_number_pair(old, new) for old, new in changes):
        return None

    found = list(NUMBER.finditer(chinese))
    replacements = {}
    for old, new in changes:
        old, new = _localize_coefficient_units(old.strip()), _localize_coefficient_units(new.strip())
        expected = old if chinese_before else new
        matches = [match for match in found if re.sub(r'\s+', '', match[0]) == re.sub(r'\s+', '', expected)]
        if len(matches) != 1 or matches[0].start() in replacements:
            return None
        match = matches[0]
        value = new if chinese_before else old
        if '%' in value and '%' in match[0]:
            spacing = re.match(r'\s*', match[0].split('%', 1)[1])[0]
            value = re.sub(r'%\s*', '%' + spacing, value)
        replacements[match.start()] = (match.end(), (match[0], value) if chinese_before else (value, match[0]))

    localized = []
    cursor = 0
    for start, (end, pair) in sorted(replacements.items()):
        prose = chinese[cursor:start]
        localized.extend(((prose, prose), pair))
        cursor = end
    localized.append((chinese[cursor:], chinese[cursor:]))
    return localized


def _protected(pieces, *, translate_words=False):
    fragments = []

    def replace(fragment):
        token = f'[[DIFF_{len(fragments)}]]'
        fragments.append(fragment)
        return token

    def protect_text(value):
        return re.sub(rf'\[\[|\]\]|{NUM}', lambda match: replace(html.escape(match[0])), value, flags=re.I)

    source = []
    for index, (old, new) in enumerate(pieces):
        if old == new:
            source.append(protect_text(new))
        elif translate_words and re.search(r'[A-Za-z]', NUMBER.sub('', old + ' ' + new)):
            source.extend(f'[[{side}_{index}]]{protect_text(value)}[[/{side}_{index}]]'
                          for side, value in (('DEL', old), ('INS', new)) if value.strip())
        else:
            source.append(replace(_value_pair(old, new)))
    return ''.join(source), fragments


def _translation_topology(value):
    order = []
    numbers = {}
    bodies = {}
    active = None
    for mark in TOKEN.finditer(value):
        if not mark['side']:
            if mark['index'] in numbers:
                return None
            numbers[mark['index']] = active
            continue
        key = (mark['side'], mark['pair'])
        order.append(mark[0])
        if mark['close']:
            if active != key or not (body := value[start:mark.start()].strip()):
                return None
            bodies[key] = TOKEN.sub('', body)
            active = None
        else:
            if active or key in bodies:
                return None
            active, start = key, mark.end()
    return None if active else (order, numbers, bodies)


def _valid_translation(source, value):
    if not isinstance(value, str) or not CJK.search(value):
        return False
    plain = TOKEN.sub('', value)
    if re.search(r'\d|\[\[|\]\]|<\s*[/!?]?\s*[A-Za-z]', plain):
        return False
    expected = _translation_topology(source)
    actual = _translation_topology(value)
    if (expected is None or actual is None or actual[:2] != expected[:2]
            or REPLACEMENT.findall(value) != REPLACEMENT.findall(source)):
        return False
    for key, body in expected[2].items():
        if re.search(r'[A-Za-z]{2,}', body):
            translated = actual[2][key]
            words = set(re.findall(r'[A-Za-z]{3,}', translated.lower()))
            if not CJK.search(translated) or words - {'pvp', 'pve', 'dps', 'ptr', 'aoe', 'dot', 'hot', 'npc'}:
                return False
    return True


def _has_inline_changes(source):
    return any(mark['side'] for mark in TOKEN.finditer(source))


def translate_descriptions(sources, *, terms=None):
    """仅生成报告时使用。相同占位文本的译文可用于不同构建数值。"""
    if not sources:
        return {}
    root = Path(settings.BASE_DIR) / 'var' / 'wago-tooltip-zh-cache.json'
    path = Path(getattr(settings, 'WAGO_TOOLTIP_ZH_CACHE_PATH', root))
    try:
        with _lock(path.with_suffix('.lock')):
            translations = _load(path, {}) or {}
            normalized = {source: ' '.join(source.split()) for source in sources}
            def glossary(text):
                return {k: v for k, v in (terms or {}).items() if k in text}

            keys = {source: hashlib.sha256((source + json.dumps(glossary(source), sort_keys=True)).encode()).hexdigest()
                    if glossary(source) else hashlib.sha256(source.encode()).hexdigest()
                    for source in set(normalized.values())}
            missing = sorted(source for source, key in keys.items() if key not in translations
                             or (_has_inline_changes(source) and not _valid_translation(source, translations[key])))
            changed = False
            for offset in range(0, len(missing), 12):
                batch = missing[offset:offset + 12]
                hints = glossary(' '.join(batch))
                output = _translate_batch(batch, terms=hints) if hints else _translate_batch(batch)
                if len(output) != len(batch):
                    continue
                for source, value in zip(batch, output):
                    valid = _valid_translation(source, value)
                    if not valid and _has_inline_changes(source):
                        retry = _translate_batch([source], retry=True, **({'terms': hints} if hints else {}))
                        if not retry or not _valid_translation(source, retry[0]):
                            continue
                        value, valid = retry[0], True
                    translations[keys[source]] = value.strip() if valid else ''
                    changed = True
            if changed:
                _write(path, translations)
            return {source: translations.get(keys[normalized[source]]) for source in sources}
    except (OSError, ValueError, TypeError):
        return {}


def _translate_batch(sources, *, retry=False, terms=None):
    from core.glm import GLMClient

    try:
        # 翻译客户端要读取数据库配置，前面的技能和术语查询可能耗时数分钟。
        if not connection.in_atomic_block:
            close_old_connections()
        client = GLMClient(scope='translation')
        response = client.send_message(
            '将 JSON 数组逐项译为《魔兽世界》国服术语的简体中文。每个 [[DIFF_序号]] 是已核实的数值或改动片段，'
            '原样保留每个占位符及 [[DEL_序号]]/[[/DEL_序号]]、[[INS_序号]]/[[/INS_序号]] 标签对，'
            '保持标签顺序，每个数值占位符仍在原来的标签内或外。翻译标签内外的英文，不残留英文词，不添加数值或 HTML。'
            + ('上次未通过校验，请核对所有占位符、标签配对、位置和片段是否完整翻译。' if retry else '')
            + ('优先采用目标构建官方技能名：' + json.dumps(terms, ensure_ascii=False) if terms else '')
            + '只输出同长度的 JSON 字符串数组。\n'
            + json.dumps(sources, ensure_ascii=False), thinking_type='disabled',
        )
        value = json.loads((response or '').strip().removeprefix('```json').removesuffix('```').strip())
        return value if isinstance(value, list) and len(value) == len(sources) else []
    except (OSError, RuntimeError, ValueError, TypeError):
        return []


def mark_unknown_points(text):
    return re.sub(r'(?<![A-Za-z0-9_])[xX]\s*点', '（数值未核实）', text)


def _render_description(source, fragments, translated):
    visible = translated if _valid_translation(source, translated) else source
    if CJK.search(visible):
        fragments = [_localize_coefficient_units(fragment) for fragment in fragments]
    escaped = html.escape(visible)
    escaped = REPLACEMENT.sub(r'\1' + DIFF_ARROW, escaped)

    def markup(match):
        if match['index'] is not None:
            return fragments[int(match['index'])]
        tag, kind = ('del', 'old') if match['side'] == 'DEL' else ('ins', 'new')
        return f'</{tag}>' if match['close'] else f'<{tag} class="diff-{kind}">'

    # 翻译或缓存译文可能把英文占位符 x 再次拼成“x点”。
    return mark_unknown_points(TOKEN.sub(markup, escaped))


@dataclass(frozen=True)
class TooltipLine:
    source: str
    fragments: list
    chinese: bool
    side: str = ''

    def needs_translation(self):
        return not self.chinese and bool(re.search(r'[A-Za-z]{2,}', TOKEN.sub('', self.source)))


def _tooltip_line(pieces, chinese, *, side='', translate_words=False):
    source, fragments = _protected(pieces, translate_words=translate_words)
    return TooltipLine(source, fragments, chinese, side)


def _tooltip_lines(spell, source, render_text, allow_ai_translate):
    before, after, old_zh, new_zh = source['tooltip']
    if not (before or after):
        return None, ()
    old, new = render_text(spell.id, before, after, old_zh, new_zh)
    if not (old and new):
        text = old or new
        return (_tooltip_line([(text, text)], old_zh if old else new_zh) if text else None), ()

    fallback = (_tooltip_line([(old, old)], old_zh, side='old'),
                _tooltip_line([(new, new)], new_zh, side='new'))
    mixed = old_zh != new_zh
    comparable = (old, new)
    if mixed:
        english = source['descriptions'][:2]
        if len(english) != 2 or not all(text and not CJK.search(text) for text in english):
            return None, fallback
        comparable = render_text(spell.id, *english, False, False)
        if not all(comparable):
            return None, fallback
    if comparable[0] == comparable[1]:
        text = old if old_zh else new
        return (_tooltip_line([(text, text)], old_zh or new_zh) if spell.tier else None), ()

    pieces, rewrite = _description_diff(*comparable)
    if rewrite:
        return None, fallback
    if mixed:
        localized = _localized_numbers(pieces, old if old_zh else new, chinese_before=old_zh)
        if localized:
            return _tooltip_line(localized, True), ()
        if not allow_ai_translate:
            return None, fallback
    inline = _tooltip_line(pieces, old_zh and new_zh,
                           translate_words=allow_ai_translate and not (old_zh and new_zh))
    if _has_inline_changes(inline.source) or (mixed and inline.needs_translation()):
        return inline, fallback
    if mixed:
        return None, fallback
    return inline, ()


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
            if (root != child and not mapped.get(child) and not spells[child].tier
                    and spell.classes and spell.classes == spells[child].classes):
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


def _class_key(class_id):
    return CLASS_KEYS[class_id] if 0 < class_id < len(CLASS_KEYS) else ''


def _class_label(class_id):
    return CLASS_CN.get(_class_key(class_id), '通用')


def _icon(url, css_class, size):
    if not url:
        return ''
    return (f'<img class="{css_class}" src="{html.escape(url)}" alt="" width="{size}" height="{size}" '
            'loading="lazy" onerror="this.remove()">')


def _spec_heading(class_id, spec):
    classes = _class_key(class_id)
    pills = []
    for label in spec.split('、') if spec else ('通用',):
        url = next((url for (key, name), url in SPEC_ICON.items() if key == classes and SPEC_CN.get(name) == label), '')
        icon = _icon(wow_icon_oss_url(url), 'spec-icon', 18) if url else ''
        kind = ' spec-general' if not spec else ''
        pills.append(f'<span class="spec-pill{kind}">{icon}{html.escape(label)}</span>')
    return f'<h4 class="spec-group-head">{"".join(pills)}</h4>'


def _spec_order(class_id, label):
    # 元组按前缀排序，通用为空元组，单专精先于以它开头的组合。
    names = CLASS_SPEC_MAP.get(_class_key(class_id), ())
    ranks = {SPEC_CN[name]: index for index, name in enumerate(names)}
    return tuple((ranks.get(part, len(names)), part) for part in label.split('、')) if label else ()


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
    return [(cid, '、'.join(sorted(mapped[cid], key=lambda label: _spec_order(cid, label))))
            for cid in spell.classes] or [(0, '')]


def _neutral(changes, sources):
    for change in changes:
        if change.reverted_push or not change.old or not change.new:
            return True
        if change.key in BASE_POINTS and (not _tone(change) or any(
                re.search(r'\b(?:spend|spending|spent|costs?|threshold)\b|消耗|门槛|阈值', text or '', re.I)
                for text in sources[change.spell_id]['descriptions'])):
            return True
        if change.table in ('spellactivationoverlay', 'spellclassoptions') or change.key in (
                'Effect', 'EffectAura', 'EffectTriggerSpell', 'SchoolMask', 'PowerCostPct', 'ManaCost'):
            return True
        if change.key.endswith('Description_lang') and not change.formatting:
            descriptions = sources[change.spell_id]['descriptions']
            # 父说明完全相同且只有独立子法术数值改变时，仍可比较子效果。
            if (not descriptions or not descriptions[0] or descriptions[0] != descriptions[1]
                    or any(c.spell_id == change.spell_id and c.key in NUMERIC for c in changes)
                    or any(x in change.old + change.new for x in ('$', '/'))):
                return True
    return False


def _change_tone(changes, sources):
    if _neutral(changes, sources):
        return 'mechanism'
    tones = {_tone(change) for change in changes} - {''}
    return next(iter(tones)) if len(tones) == 1 else 'mechanism'


def present_report(*, spell_changes, spell_sources, spell_to_specs, spec_to_class, spec_meta,
                   branch, version_from, version_to, render_text=None, allow_ai_translate=False,
                   hotfix_title='', source_note='', term_lookup=None):
    hotfix = bool(hotfix_title)
    spells = {}
    for sid, entry in sorted(spell_changes.items()):
        source = spell_sources[sid]
        name = source['name'] or source['english'] or f'技能 {sid}'
        english = source['english']
        if not hotfix and (TEST_NAME.match(name.strip()) or TEST_NAME.match(english.strip())):
            continue
        changes = tuple(changes_for(sid, entry, hotfix=hotfix))
        if not changes:
            continue
        tier = tier_set(english) or tier_set(name)
        if tier and hotfix and tier[0] not in source['classes']:
            tier = None
        if tier:
            cid, spec, patch, pieces = tier
            name = f'{spec}{_class_label(cid)} {patch} 职业套装 {pieces}件'
        refs = set()
        for description in source['descriptions']:
            refs.update(int(a or b) for a, b in SPELL_REF.findall(description))
        spells[sid] = Spell(sid, name, english, tuple(sorted(source['classes'])), tier,
                            source['icon'], changes, frozenset(refs))

    groups = ((spell, spell.changes) for spell in spells.values()) if hotfix else _spell_groups(spells, spell_to_specs)
    sections = {key: defaultdict(dict) for key in SECTIONS}
    counts = Counter()
    class_counts = Counter()
    descriptions = {}
    inline_fallbacks = {}
    minor = []
    ai_sources = set()

    def direction(changes):
        return 'mechanism' if hotfix else _change_tone(changes, spell_sources)

    for spell, changes in groups:
        core = [change for change in changes if not change.minor] or (changes if hotfix else ())
        if not core:
            minor.append((spell, changes))
            continue
        counts['spell_count'] += 1
        counts[direction(core)] += 1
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
                sections['class'][class_id].setdefault(spec, []).append((spell, pve, changes, True))
            if pvp:
                facts = tuple(change for change in changes if change.pvp or (not pve and change.minor))
                sections['pvp'][class_id].setdefault(spec, []).append((spell, pvp, facts, not pve))
        # PvP 系数常不出现在描述中，只有包含 PvE 变更的卡片显示技能说明。
        if pve and not hotfix:
            inline, fallback = _tooltip_lines(spell, spell_sources[spell.id], render_text, allow_ai_translate)
            if inline or fallback:
                lines = (inline,) if inline else fallback
                descriptions[spell.id] = lines
                if inline and fallback:
                    inline_fallbacks[spell.id] = fallback
                if allow_ai_translate:
                    ai_sources.update(line.source for line in lines if line.needs_translation())

    terms = term_lookup(ai_sources) if term_lookup and ai_sources else {}
    def translate(lines):
        return translate_descriptions(sorted(lines), **({'terms': terms} if terms else {}))
    translated = translate(ai_sources) if ai_sources else {}
    fallback_sources = set()
    for sid, fallback in inline_fallbacks.items():
        source = descriptions[sid][0].source
        if not _valid_translation(source, translated.get(source)):
            descriptions[sid] = fallback
            fallback_sources.update(line.source for line in fallback if line.needs_translation())
    fallback_sources.difference_update(ai_sources)
    if fallback_sources:
        translated.update(translate(fallback_sources))
    counts['minor_count'] = len(minor)
    counts['class_count'] = len(class_counts)
    shown = Counter()
    origins = {'new': '仅看本周新增', 'hotfix_merged': '包含热修并入', 'hotfix_reverted': '热修撤回'}
    origin_ids = defaultdict(set)

    def card(spell, core, facts, primary):
        shown[spell.id] += 1
        ident = f'spell-{spell.id}' if shown[spell.id] == 1 else f'spell-{spell.id}-view-{shown[spell.id]}'
        tone = direction(core)
        tag = f'<span class="pieces">{spell.tier[3]}件</span>' if spell.tier else ''
        icon = _icon(spell.icon, 'spell-icon', 32)
        related = {change.spell_id for change in facts} - {spell.id}
        search = f'{spell.name} {spell.english} {spell.id} ' + ' '.join(
            f'{spells[sid].name} {sid}' for sid in sorted(related))
        title = html.escape(spell.name)
        if spell.tier:
            # 既有元数据脚本仍可补图。套装名称由构建与专精决定。
            title = f'<span class="spell-title" hidden>{title}</span><strong>{title}</strong>'
        else:
            title = f'<strong class="spell-title">{title}</strong>'
        lines = []
        neutral = not hotfix and _neutral(core, spell_sources)
        for change in core:
            value = _semantic(change, neutral=neutral)
            if change.reverted_push:
                value = f'热修撤回（push {change.reverted_push} → 新版基线） {value}'
            if not value:
                continue
            if hotfix:
                value = f'<span class="hotfix-evidence">{HOTFIX_EVIDENCE[change.evidence]}</span> {value}'
            lines.append(value)
        summary = ''.join(f'<li>{line}</li>' for line in dict.fromkeys(lines))
        if hotfix and not summary:
            summary = ''.join(f'<li><span class="hotfix-evidence">{label}</span></li>'
                              for label in dict.fromkeys(HOTFIX_EVIDENCE[change.evidence] for change in core))
        if core and not summary:
            summary = '<li>技能说明或作用机制有变动</li>'
        summary = f'<ul class="comparison">{summary}</ul>' if summary else ''
        tip = ''
        if primary and spell.id in descriptions:
            paragraphs = []
            for line in descriptions[spell.id]:
                side, source = line.side, line.source
                label = f'<b class="tooltip-label">{"旧版" if side == "old" else "新版"}</b>' if side else ''
                value = _render_description(source, line.fragments, translated.get(source))
                if side == 'old':
                    value = f'<del class="diff-old-block">{value}</del>'
                elif side == 'new':
                    value = f'<ins class="diff-new-block">{value}</ins>'
                paragraphs.append(f'<p class="tooltip-text" data-side="{side}">{label}<span>{value}</span></p>')
            tip = f'<div class="tooltip-stack">{"".join(paragraphs)}</div>'
        details = []
        for change in facts:
            origin = f'<small>副法术 #{change.spell_id}</small>' if change.spell_id != spell.id else ''
            evidence = ''
            if change.merged_push:
                origin += f'<small>并入 push {change.merged_push}</small>'
            if change.reverted_push:
                origin += f'<small>热修撤回 · 左列为 push {change.reverted_push} 的值</small>'
            if hotfix:
                index = f' · 效果(#{change.effect_index})' if change.effect_index is not None else ''
                origin = (f'<small class="impact-evidence">{html.escape(change.source)}{index} · '
                          f'{HOTFIX_EVIDENCE[change.evidence]}</small>')
                if change.effect_index is not None:
                    evidence = (f' data-effect-index="{change.effect_index}" '
                                f'data-source-build="{html.escape(change.source_build)}" '
                                f'data-source-push="{change.source_push}"')
            key = html.escape(f'{change.table}.{change.key}')
            details.append(f'<tr{evidence}><th scope="row">{origin}<code>{key}</code></th>'
                           f'<td>{_value("old", change.old) if change.old != "" else "—"}</td>'
                           f'<td>{_value("new", change.new) if change.new != "" else "—"}</td></tr>')
        origin_keys = []
        if core and not hotfix:
            raw = [c for c in facts if not c.derived and not c.formatting and c.key not in ROW_ID_KEYS]
            merged = sorted({c.merged_push for c in raw if c.merged_push})
            reverted = any(c.reverted_push for c in raw)
            fresh = any(not c.merged_push and not c.reverted_push for c in raw)
            labels = []
            if merged:
                origin_keys.append('hotfix_merged')
                label = '含热修并入与新增改动' if fresh else '此前热修已并入'
                labels.append(label + ' · push ' + '、'.join(map(str, merged)))
            elif fresh:
                labels.append('本周新增改动')
            if fresh:
                origin_keys.append('new')
            if reverted:
                origin_keys.append('hotfix_reverted')
                labels.append('热修撤回')
            for key in origin_keys:
                origin_ids[key].add(spell.id)
            tag += ''.join(f'<span class="hotfix-evidence">{label}</span>' for label in labels)
        if not core and all(c.formatting for c in facts):
            tag += '<span class="pieces">仅标点/格式调整</span>'
        direction_badge = f'<span class="direction">{TONES[tone]}</span>' if core and not hotfix else ''
        evidence_mode = ' data-hotfix-effect-fields' if hotfix else ''
        return (
            f'<article class="spell" id="{ident}" data-spell-id="{spell.id}" data-tone="{tone}"{evidence_mode} '
            f'data-origin="{" ".join(origin_keys)}" data-search="{html.escape(search.lower())}">'
            f'<header class="spell-head">{icon}<span class="spell-initial" aria-hidden="true">{html.escape(spell.name[:1])}</span>'
            f'<div class="spell-title-row">{title}{tag}{direction_badge}'
            f'<span class="spell-id">#{spell.id}</span><a href="{wowhead_spell_url(branch, spell.id)}" '
            f'target="_blank" rel="noopener noreferrer">Wowhead</a></div></header>{summary}{tip}'
            f'<details class="tech-details"><summary>查看 DB2 原始字段 <span>({len(facts)})</span></summary>'
            f'<div class="tech-table"><table><thead><tr><th scope="col">字段</th>'
            f'<th scope="col">{"比较值（见证据）" if hotfix else "旧值"}</th>'
            f'<th scope="col">新值</th></tr></thead><tbody>{"".join(details)}</tbody></table></div></details></article>'
        )

    body = []
    class_links = {}
    section_counts = {}
    direction_ids = defaultdict(set)
    for section, classes in sections.items():
        if not classes and (hotfix or section == 'pvp'):
            continue
        section_count = len({spell.id for specs in classes.values() for cards in specs.values() for spell, *_ in cards})
        section_counts[section] = section_count
        body.append(f'<section class="diff-section" id="diff-{section}" data-section="{section}">'
                    f'<header class="diff-section-head"><h2>{SECTIONS[section]}</h2>'
                    f'<span class="section-count"><b data-section-count>{section_count}</b> 项</span></header>')
        for class_id in sorted(classes, key=lambda cid: (not _class_key(cid), cid)):
            specs = classes[class_id]
            # 仅有 PvP 改动的职业也使用统一入口，第二个区块才需要独立锚点。
            anchor = f'diff-pvp-{class_id}' if section == 'pvp' and class_id in sections['class'] else f'diff-class-{class_id}'
            key = _class_key(class_id).lower()
            if key:
                class_links.setdefault(class_id, (key, anchor))
            icon = _icon(wow_icon_oss_url(f'classicon_{key}'), 'class-icon', 24) if key else ''
            class_count = sum(len(cards) for cards in specs.values())
            body.append(f'<div class="class-group" id="{anchor}" data-class-key="{key}">'
                        f'<header class="class-group-head">{icon}<h3>{_class_label(class_id)}</h3>'
                        f'<span class="class-count"><b data-class-count>{class_count}</b> 项改动</span></header>')
            for spec in sorted(specs, key=lambda label: _spec_order(class_id, label)):
                cards = specs[spec]
                cards.sort(key=lambda row: (not row[0].tier, row[0].tier[3] if row[0].tier else '', row[0].id))
                body.append(f'<div class="spec-group">{_spec_heading(class_id, spec)}')
                for spell, core, _, _ in cards:
                    direction_ids[direction(core)].add(spell.id)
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

    direction_ids['all'] = set().union(*direction_ids.values())
    buttons = ''.join(f'<button type="button" data-filter-tone="{key}" aria-pressed="{str(key == "all").lower()}">'
                      f'{label} <b data-direction-count>{len(direction_ids[key])}</b></button>'
                      for key, label in (('all', '全部'), *TONES.items()))
    section_links = ''.join(f'<a href="#diff-{key}">{"玩家对玩家" if key == "pvp" else SECTIONS[key]} '
                            f'<b data-anchor-count>{count}</b></a>' for key, count in section_counts.items())
    class_nav = ''.join(f'<a href="#{anchor}" data-class-key="{key}">{_class_label(cid)}</a>'
                        for cid, (key, anchor) in sorted(class_links.items()))
    if class_nav:
        class_nav = f'<nav class="class-nav" aria-label="职业跳转" tabindex="0">{class_nav}</nav>'
    versions = html.escape(f'{version_from} → {version_to}')
    filters = '' if hotfix else f'<div class="diff-filters" role="group" aria-label="改动方向">{buttons}</div>'
    if not hotfix:
        options = ''.join(f'<option value="{key}">{label}（{len(origin_ids[key])}）</option>'
                          for key, label in origins.items())
        filters += (f'<select data-origin-filter aria-label="改动来源"><option value="">全部来源</option>{options}</select>')
        source_note = ('按已记录热修逐字段核对，混合改动可同时计入多项。' +
                       ' · '.join(f'{label.removeprefix("仅看")} {len(origin_ids[key])}' for key, label in origins.items()))
    notice = f'<p class="hotfix-source-note">{html.escape(source_note)}</p>' if source_note else ''
    footer = ('来源为对应构建的 Wago 热修记录与 DB2 基表，比较依据逐条标明。' if hotfix else
              '数值来自对应构建的 Wago DB2，百分比为相对前一构建的变化。')
    fragment = (
        '<div class="skill-report skill-report--v2">'
        f'{notice}<div class="controls"><div class="diff-versions">{versions}</div><div class="diff-controls">'
        f'{filters}<input id="spellFilter" type="search" aria-label="搜索技能" placeholder="搜索技能名称或 ID"></div>'
        f'<div class="diff-nav"><nav class="section-nav" aria-label="报告分区">{section_links}</nav>{class_nav}</div></div>'
        f'{"".join(body)}<p class="diff-empty" hidden role="status">没有符合条件的变动。</p>'
        f'<footer>{footer}</footer></div><script>{FILTER_SCRIPT}</script>'
    )
    title = html.escape(hotfix_title or '职业技能改动')
    heading = f'<h1 class="hotfix-class-title">{title}</h1>' if hotfix else ''
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>'
        f'<style>{STYLE}</style></head><body class="skill-report-standalone">{heading}{fragment}</body></html>'
    )
    stats = {key: counts[key] for key in ('spell_count', 'class_count', 'tier_count', 'pvp_count', 'minor_count', *TONES)}
    if not hotfix:
        stats.update({key: len(origin_ids[key]) for key in origins})
    if hotfix:
        stats['fragment'] = fragment
    return document, {**stats, 'class_spell_counts': dict(class_counts)}


STYLE = '''
.hotfix-class-title { display: none; }
body.skill-report-standalone > .hotfix-class-title {
  display: block; max-width: 76rem; margin: 0 auto 1rem; font: 750 clamp(1.25rem, 3vw, 1.85rem)/1.35 system-ui;
}
.skill-report--v2 .hotfix-source-note { color: var(--secondary); overflow-wrap: anywhere; }
.skill-report--v2 .hotfix-evidence {
  display: inline-block; padding: .12rem .45rem; border-radius: .35rem; background: var(--subtle);
  color: var(--secondary); font-size: .76rem; font-weight: 650;
}
body.skill-report-standalone {
  color-scheme: light dark;
  min-height: 100vh;
  margin: 0;
  padding: 24px 16px 40px;
  background: light-dark(#eef1f4, #171a20);
}
.skill-report--v2 {
  color-scheme: light;
  --surface: var(--portal-surface-raised, light-dark(#fff, #242932));
  --subtle: var(--portal-surface-muted, light-dark(#f4f6fb, #1c2129));
  --line: var(--portal-border, light-dark(#d8dfec, #49515e));
  --line-subtle: var(--portal-border-subtle, light-dark(#e6ebf4, #3b4350));
  --text: var(--portal-text, light-dark(#172036, #eef1f5));
  --secondary: var(--portal-text-secondary, light-dark(#475569, #c4cbd5));
  --muted: var(--portal-text-muted, light-dark(#64748b, #a3adbb));
  --accent: var(--portal-accent-primary, light-dark(#5949a8, #b6aaff));
  --active: light-dark(#504094, #c3b7ff);
  --active-text: light-dark(#fff, #221a3b);
  --shadow: var(--portal-shadow, light-dark(rgba(15, 23, 42, .06), rgba(0, 0, 0, .28)));
  --old: light-dark(#962b43, #fdb1c0); --old-bg: light-dark(#faeaf0, #442936);
  --new: light-dark(#1b6548, #9ce5c4); --new-bg: light-dark(#e6f4ed, #193c33);
  --mechanism: light-dark(#805d27, #e7c587); --mechanism-bg: light-dark(#f7efdf, #433725);
  --palette-base: light-dark(#fff, #242932);
  --stick: 0px; --anchor-offset: 11rem; --spell-title-indent: 42px;
  max-width: 76rem;
  min-width: 0;
  margin-inline: auto;
  background: transparent;
  color: var(--text);
  font-family: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, -apple-system, sans-serif;
  font-size: .91rem;
  line-height: 1.62;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.portal-theme-dark .skill-report--v2 { color-scheme: dark; }
body.skill-report-standalone .skill-report--v2 { color-scheme: light dark; }
.wow-skill-diff-embedded-html .skill-report--v2 { background: transparent; padding: 0; }
.wow-skill-diff-embedded-html .skill-report--v2 .diff-versions { display: none; }
.skill-report--v2 *, .skill-report--v2 { box-sizing: border-box; }
.skill-report--v2 [hidden] { display: none !important; }
.skill-report--v2 a { color: var(--accent); }
.skill-report--v2 :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.skill-report--v2 .class-group, .skill-report--v2 .class-nav a, .skill-report--v2 .minor-section {
  --cls-accent: var(--class-color, var(--muted));
  --cls-soft: color-mix(in srgb, var(--cls-accent) 11%, var(--palette-base));
  --cls-border: color-mix(in srgb, var(--cls-accent) 34%, var(--palette-base));
  --cls-text: color-mix(in srgb, var(--cls-accent) 57%, light-dark(#1e1a1b, #f6f3f2));
}
.skill-report--v2 [data-class-key="warrior"] { --class-color: light-dark(#a67442, #d4a878); }
.skill-report--v2 [data-class-key="paladin"] { --class-color: light-dark(#c84b83, #f58cba); }
.skill-report--v2 [data-class-key="hunter"] { --class-color: light-dark(#528725, #abd473); }
.skill-report--v2 [data-class-key="rogue"] { --class-color: light-dark(#a37b00, #f5e050); }
.skill-report--v2 [data-class-key="priest"] { --class-color: light-dark(#526580, #d8e2f0); }
.skill-report--v2 [data-class-key="deathknight"] { --class-color: light-dark(#b81d38, #ef5a6f); }
.skill-report--v2 [data-class-key="shaman"] { --class-color: light-dark(#0066cc, #4da3ff); }
.skill-report--v2 [data-class-key="mage"] { --class-color: light-dark(#0284c7, #69ccf0); }
.skill-report--v2 [data-class-key="warlock"] { --class-color: light-dark(#6d5ce7, #a5a3ff); }
.skill-report--v2 [data-class-key="monk"] { --class-color: light-dark(#048a5b, #34e89e); }
.skill-report--v2 [data-class-key="druid"] { --class-color: light-dark(#d95b00, #ff9447); }
.skill-report--v2 [data-class-key="demonhunter"] { --class-color: light-dark(#8e24aa, #d06ef0); }
.skill-report--v2 [data-class-key="evoker"] { --class-color: light-dark(#1f7a68, #4dd2b8); }
.skill-report--v2 .controls {
  position: sticky;
  top: var(--stick);
  z-index: 3;
  margin: 0;
  padding: .9rem 1.1rem;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: 0 4px 16px var(--shadow);
}
.skill-report--v2 .diff-versions {
  padding: 0 0 .6rem;
  color: var(--secondary);
  font-size: .88rem;
  font-weight: 750;
}
.skill-report--v2 .diff-controls, .skill-report--v2 .diff-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: .55rem .95rem;
  min-width: 0;
}
.skill-report--v2 [data-origin-filter] {
  color: var(--text); background: var(--subtle); border: 1px solid var(--line-subtle);
  border-radius: 8px; padding: .4rem; font: inherit; max-width: 100%;
}
.skill-report--v2 .diff-nav { margin-top: .65rem; }
.skill-report--v2 .diff-filters, .skill-report--v2 .section-nav, .skill-report--v2 .class-nav {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: .32rem;
  min-width: 0;
}
.skill-report--v2 .diff-filters button {
  --dot: var(--accent);
  display: inline-flex;
  align-items: center;
  gap: .34rem;
  min-height: 34px;
  padding: .16rem .56rem;
  border: 1px solid var(--line-subtle);
  border-radius: 8px;
  background: var(--subtle);
  color: var(--secondary);
  font: inherit;
  font-size: .84rem;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}
.skill-report--v2 .diff-filters [data-filter-tone="buff"] { --dot: var(--new); }
.skill-report--v2 .diff-filters [data-filter-tone="nerf"] { --dot: var(--old); }
.skill-report--v2 .diff-filters [data-filter-tone="mechanism"] { --dot: var(--mechanism); }
.skill-report--v2 .diff-filters button:not([data-filter-tone="all"])::before,
.skill-report--v2 .class-nav a::before {
  content: "";
  flex: 0 0 .5rem;
  width: .5rem;
  height: .5rem;
  border-radius: 50%;
  background: var(--dot, var(--cls-accent));
}
.skill-report--v2 .diff-filters button:hover { border-color: var(--accent); }
.skill-report--v2 .diff-filters button[aria-pressed="true"] {
  border-color: var(--active); background: var(--active); color: var(--active-text);
}
.skill-report--v2 .diff-filters button[aria-pressed="true"]::before { background: currentColor; }
.skill-report--v2 #spellFilter {
  flex: 1 1 12rem;
  width: 100%;
  max-width: 21rem;
  min-width: 0;
  min-height: 36px;
  padding: .25rem .68rem;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
}
.skill-report--v2 #spellFilter::placeholder { color: var(--muted); }
.skill-report--v2 #spellFilter:focus-visible { outline-offset: 1px; }
.skill-report--v2 .section-nav { flex: 0 0 auto; gap: .26rem; }
.skill-report--v2 .section-nav a, .skill-report--v2 .class-nav a {
  display: inline-flex;
  align-items: center;
  gap: .33rem;
  min-height: 30px;
  padding: .12rem .46rem;
  border: 1px solid transparent;
  border-radius: 7px;
  font-size: .79rem;
  font-weight: 700;
  text-decoration: none;
  white-space: nowrap;
}
.skill-report--v2 .section-nav a {
  color: var(--accent);
  background: color-mix(in srgb, var(--accent) 9%, var(--palette-base));
}
.skill-report--v2 .section-nav a:hover { border-color: var(--accent); }
.skill-report--v2 .section-nav a[aria-disabled="true"] {
  color: var(--muted); background: transparent; cursor: default;
}
.skill-report--v2 .class-nav {
  flex: 1 1 22rem;
  padding-inline-start: .85rem;
  border-inline-start: 1px solid var(--line-subtle);
}
.skill-report--v2 .class-nav a {
  min-height: 28px;
  border-color: var(--line-subtle);
  border-radius: 999px;
  color: var(--cls-text);
}
.skill-report--v2 .class-nav a:hover { border-color: var(--cls-accent); background: var(--cls-soft); }
.skill-report--v2 .diff-section, .skill-report--v2 .class-group { scroll-margin-top: var(--anchor-offset); }
.skill-report--v2 .diff-section { margin: 1.85rem 0 0; }
.skill-report--v2 .diff-section-head {
  display: flex;
  align-items: center;
  gap: .6rem;
  margin-bottom: .85rem;
  padding-bottom: .55rem;
  border-bottom: 2px solid var(--line-subtle);
}
.skill-report--v2 .diff-section-head::before {
  content: "";
  width: 4px;
  height: 20px;
  border-radius: 2px;
  flex-shrink: 0;
  background: var(--accent);
}
.skill-report--v2 h2, .skill-report--v2 h3, .skill-report--v2 h4 { margin: 0; }
.skill-report--v2 h2 { font-size: 1.22rem; font-weight: 850; line-height: 1.3; }
.skill-report--v2 .section-count, .skill-report--v2 .class-count {
  flex-shrink: 0;
  padding: .13rem .54rem;
  border-radius: 999px;
  color: var(--secondary);
  background: var(--subtle);
  font-size: .74rem;
}
.skill-report--v2 .class-group {
  margin-top: 1.25rem;
  border: 1px solid var(--cls-border);
  border-left: 4px solid var(--cls-accent);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: 0 2px 10px var(--shadow);
  overflow: hidden;
}
.skill-report--v2 .diff-section-head + .class-group { margin-top: 0; }
.skill-report--v2 .class-group-head {
  display: flex;
  align-items: center;
  gap: .58rem;
  padding: .78rem 1.15rem;
  border-bottom: 1px solid var(--cls-border);
  background: var(--cls-soft);
  color: var(--cls-text);
}
.skill-report--v2 .class-group-head h3 { font-size: 1.08rem; font-weight: 800; line-height: 1.2; }
.skill-report--v2 .class-group-head:not(:has(.class-icon))::before {
  content: "";
  width: .65rem;
  height: .65rem;
  margin-inline: .4rem;
  border-radius: 50%;
  background: var(--cls-accent);
}
.skill-report--v2 .class-icon, .skill-report--v2 .spec-icon { flex: none; display: block; border-radius: 4px; }
.skill-report--v2 .class-count {
  margin-inline-start: auto;
  color: var(--cls-text);
  background: color-mix(in srgb, var(--palette-base) 82%, transparent);
}
.skill-report--v2 .spec-group { padding-block: .35rem .1rem; }
.skill-report--v2 .spec-group + .spec-group { border-top: 1px solid var(--line-subtle); }
.skill-report--v2 .spec-group-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .45rem;
  padding: .58rem 1.15rem .25rem;
  font-size: .8rem;
  font-weight: 750;
}
.skill-report--v2 .spec-pill {
  display: inline-flex;
  align-items: center;
  gap: .3rem;
  padding: .15rem .48rem;
  border: 1px solid var(--cls-border);
  border-radius: 999px;
  color: var(--cls-text);
  background: var(--cls-soft);
}
.skill-report--v2 .spec-general { color: var(--secondary); background: var(--subtle); border-color: var(--line-subtle); }
.skill-report--v2 .spell { padding: .9rem 1.15rem; }
.skill-report--v2 .spell + .spell { border-top: 1px solid var(--line-subtle); }
.skill-report--v2 .spell-head {
  display: grid;
  grid-template-columns: 32px minmax(0, 1fr);
  align-items: center;
  gap: .32rem 10px;
  min-height: 32px;
}
.skill-report--v2 .spell-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: .3rem .54rem; }
.skill-report--v2 .spell-head > .spell-adjustment-source,
.skill-report--v2 .spell-head > .spell-affected-skills { grid-column: 2; }
.skill-report--v2 .spell-title-row strong { font-size: .98rem; font-weight: 780; line-height: 1.4; }
.skill-report--v2 .spell-icon, .skill-report--v2 .spell-initial {
  display: inline-grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--cls-soft);
  color: var(--cls-text);
  font-weight: 800;
}
.skill-report--v2 .spell-head:has(> .spell-icon) > .spell-initial { display: none; }
.skill-report--v2 .spell-id, .skill-report--v2 .spell-title-row a { font-size: .76rem; }
.skill-report--v2 .spell-id, .skill-report--v2 footer, .skill-report--v2 .empty-section { color: var(--muted); }
.skill-report--v2 .spell-title-row a { text-underline-offset: .14rem; }
.skill-report--v2 .direction, .skill-report--v2 .pieces, .skill-report--v2 .delta {
  display: inline-block;
  padding: .12rem .54rem;
  border-radius: 999px;
  font-size: .75rem;
  font-weight: 750;
  line-height: 1.45;
}
.skill-report--v2 .pieces { color: var(--cls-text); background: var(--cls-soft); }
.skill-report--v2 .direction { color: var(--mechanism); background: var(--mechanism-bg); }
.skill-report--v2 .spell[data-tone="buff"] .direction { color: var(--new); background: var(--new-bg); }
.skill-report--v2 .spell[data-tone="nerf"] .direction { color: var(--old); background: var(--old-bg); }
.skill-report--v2 .delta { margin-inline-start: .22rem; color: var(--active-text); background: var(--active); white-space: nowrap; }
.skill-report--v2 .diff-old, .skill-report--v2 .diff-new {
  padding: .07rem .36rem;
  border-radius: 5px;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}
.skill-report--v2 del.diff-old {
  background: var(--old-bg);
  color: var(--old);
  text-decoration: line-through;
  text-decoration-thickness: 1.6px;
}
.skill-report--v2 ins.diff-new { background: var(--new-bg); color: var(--new); text-decoration: none; font-weight: 700; }
.skill-report--v2 [data-diff-number] { display: inline-block; max-width: 100%; }
.skill-report--v2 .diff-arrow { color: var(--muted); font-weight: 700; white-space: nowrap; }
.skill-report--v2 .comparison, .skill-report--v2 .tooltip-stack, .skill-report--v2 .tech-details {
  margin-inline-start: var(--spell-title-indent);
}
.skill-report--v2 .comparison {
  margin-block: .5rem 0;
  padding: 0;
  list-style: none;
  line-height: 1.68;
}
.skill-report--v2 .comparison li + li { margin-top: .25rem; }
.skill-report--v2 .comparison .diff-old, .skill-report--v2 .comparison .diff-new { display: inline-block; max-width: 100%; }
.skill-report--v2 .tooltip-stack { display: grid; gap: .34rem; margin-top: .56rem; }
.skill-report--v2 .tooltip-text {
  display: flex;
  align-items: baseline;
  gap: .65rem;
  margin: 0;
  padding: .68rem .9rem;
  border: 1px solid var(--line-subtle);
  border-left: 3px solid var(--cls-accent);
  border-radius: 9px;
  background: var(--subtle);
  font-size: .865rem;
  line-height: 1.74;
}
.skill-report--v2 .tooltip-text[data-side="old"] { border-left-color: var(--old); background: var(--old-bg); }
.skill-report--v2 .tooltip-text[data-side="new"] { border-left-color: var(--new); background: var(--new-bg); }
.skill-report--v2 .tooltip-label { font-size: .75rem; white-space: nowrap; }
.skill-report--v2 .tooltip-text > span { min-width: 0; overflow-wrap: anywhere; }
.skill-report--v2 del.diff-old-block {
  color: var(--old);
  text-decoration: line-through;
  text-decoration-color: color-mix(in srgb, var(--old) 65%, transparent);
  text-decoration-thickness: 1.6px;
}
.skill-report--v2 ins.diff-new-block { color: var(--new); text-decoration: none; }
.skill-report--v2 [data-side="old"] .tooltip-label { color: var(--old); }
.skill-report--v2 [data-side="new"] .tooltip-label { color: var(--new); }
.skill-report--v2 summary { cursor: pointer; }
.skill-report--v2 .tech-details { margin-top: .55rem; color: var(--secondary); font-size: .78rem; }
.skill-report--v2 .tech-details summary {
  width: fit-content;
  max-width: 100%;
  padding: .19rem .52rem;
  border: 1px solid var(--line-subtle);
  border-radius: 6px;
  background: var(--subtle);
  font-weight: 650;
}
.skill-report--v2 .tech-details summary:hover { color: var(--accent); border-color: var(--accent); }
.skill-report--v2 .tech-details summary span { color: var(--muted); }
.skill-report--v2 .tech-table { margin-top: .5rem; border: 1px solid var(--line-subtle); border-radius: 8px; overflow: hidden; }
.skill-report--v2 .tech-table table { width: 100%; border-collapse: collapse; table-layout: fixed; text-align: left; }
.skill-report--v2 .tech-table thead { background: var(--subtle); }
.skill-report--v2 .tech-table th, .skill-report--v2 .tech-table td {
  padding: .45rem .58rem;
  vertical-align: top;
  text-align: left;
  overflow-wrap: anywhere;
}
.skill-report--v2 .tech-table thead th:first-child { width: 40%; }
.skill-report--v2 .tech-table tbody tr { border-top: 1px solid var(--line-subtle); }
.skill-report--v2 .tech-table td + td { border-inline-start: 1px solid var(--line-subtle); }
.skill-report--v2 .tech-table small { display: block; color: var(--secondary); }
.skill-report--v2 .tech-table code, .skill-report--v2 .tech-table td {
  font-family: ui-monospace, "Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace;
  font-size: .77rem;
}
.skill-report--v2 .minor-section { margin-block: 1.4rem .7rem; border: 1px solid var(--line); border-radius: 14px; background: var(--surface); }
.skill-report--v2 .minor-section > summary { padding: .85rem 1.15rem; color: var(--secondary); font-weight: 700; }
.skill-report--v2 .minor-section .spell:first-of-type { border-top: 1px solid var(--line-subtle); }
.skill-report--v2 footer { padding: .45rem 0; font-size: .78rem; }
@media (max-width: 960px) {
  .skill-report--v2 .class-nav {
    flex-basis: 100%;
    flex-wrap: nowrap;
    overflow-x: auto;
    padding: .16rem .12rem .24rem;
    border-inline-start: 0;
    scrollbar-width: thin;
    scrollbar-color: var(--line) transparent;
  }
  .skill-report--v2 .class-nav a { flex: none; }
}
@media (max-width: 640px) {
  .skill-report--v2 { --spell-title-indent: 0px; }
  .skill-report--v2 .controls { padding: .68rem .7rem; }
  .skill-report--v2 .diff-controls { gap: .48rem; }
  .skill-report--v2 .diff-nav { margin-top: .5rem; gap: .4rem; }
  .skill-report--v2 .diff-filters { gap: .24rem; }
  .skill-report--v2 .diff-filters button { padding-inline: .4rem; font-size: .78rem; }
  .skill-report--v2 #spellFilter { max-width: none; }
  .skill-report--v2 .section-nav { flex-shrink: 1; }
  .skill-report--v2 .class-nav { flex-wrap: wrap; overflow: visible; padding: 0; }
  .skill-report--v2 .class-group-head, .skill-report--v2 .spell { padding-inline: .78rem; }
  .skill-report--v2 .spec-group-head { padding-inline: .78rem; }
  .skill-report--v2 .tooltip-text { padding: .52rem .58rem; gap: .46rem; }
  .skill-report--v2 .tech-table th, .skill-report--v2 .tech-table td { padding-inline: .38rem; }
}
'''


FILTER_SCRIPT = '''
(() => {
  const root = document.querySelector('#spellFilter')?.closest('.skill-report--v2');
  if (!root) return;
  const header = document.querySelector('.portal-header');
  const controls = root.querySelector('.controls');
  const syncTop = () => {
    const top = header?.offsetHeight || 0;
    root.style.setProperty('--stick', `${top}px`);
    root.style.setProperty('--anchor-offset', `${top + controls.offsetHeight + 14}px`);
  };
  const sizes = new ResizeObserver(syncTop);
  if (header) sizes.observe(header);
  sizes.observe(controls);
  syncTop();
  const input = root.querySelector('#spellFilter');
  const buttons = [...root.querySelectorAll('[data-filter-tone]')];
  const cards = [...root.querySelectorAll('.spell')];
  const minor = root.querySelector('.minor-section');
  const classNav = root.querySelector('.class-nav');
  const classLinks = [...root.querySelectorAll('.class-nav a')];
  const groups = [...root.querySelectorAll('.class-group')];
  const sections = [...root.querySelectorAll('.diff-section')];
  const sectionLinks = [...root.querySelectorAll('.section-nav a')];
  const uniqueSpells = list => new Set(list.map(card => card.dataset.spellId)).size;
  const origin = root.querySelector('[data-origin-filter]');
  let tone = 'all';
  function apply() {
    const term = input.value.trim().toLowerCase();
    const matches = cards.filter(card => {
      if (origin?.value && !card.dataset.origin.split(' ').includes(origin.value)) return false;
      const title = card.querySelector('.spell-title')?.textContent.toLowerCase();
      return card.dataset.search.includes(term) || title?.includes(term);
    });
    const matchedCore = matches.filter(card => !card.closest('.minor-section'));
    buttons.forEach(button => {
      const direction = button.dataset.filterTone;
      const list = direction === 'all' ? matchedCore : matchedCore.filter(card => card.dataset.tone === direction);
      button.querySelector('[data-direction-count]').textContent = uniqueSpells(list);
    });
    const matchedSet = new Set(tone === 'all' ? matches : matchedCore.filter(card => card.dataset.tone === tone));
    cards.forEach(card => { card.hidden = !matchedSet.has(card); });
    root.querySelectorAll('.spec-group').forEach(group => {
      group.hidden = !group.querySelector('.spell:not([hidden])');
    });
    groups.forEach(group => {
      const visible = group.querySelectorAll('.spell:not([hidden])').length;
      group.hidden = !visible;
      group.querySelector('[data-class-count]').textContent = visible;
    });
    if (minor) {
      minor.hidden = !minor.querySelector('.spell:not([hidden])');
      if (term && !minor.hidden) minor.open = true;
    }
    const active = term || origin?.value || tone !== 'all';
    sections.forEach((section, index) => {
      const count = uniqueSpells([...section.querySelectorAll('.spell:not([hidden])')]);
      section.hidden = Boolean(active && !count);
      section.querySelector('[data-section-count]').textContent = count;
      const link = sectionLinks[index];
      link.querySelector('[data-anchor-count]').textContent = count;
      if (section.hidden) {
        link.setAttribute('aria-disabled', 'true');
        link.removeAttribute('href');
      } else {
        link.removeAttribute('aria-disabled');
        link.setAttribute('href', `#${section.id}`);
      }
    });
    classLinks.forEach(link => {
      const group = groups.find(group => !group.hidden && group.dataset.classKey === link.dataset.classKey);
      link.hidden = !group;
      if (group) link.setAttribute('href', `#${group.id}`);
    });
    if (classNav) classNav.hidden = classLinks.every(link => link.hidden);
    root.querySelector('.diff-empty').hidden = cards.some(card => !card.hidden) || !active;
  }
  origin?.addEventListener('change', apply);
  input.addEventListener('input', apply);
  buttons.forEach(button => button.addEventListener('click', () => {
    tone = button.dataset.filterTone;
    buttons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    apply();
  }));
})();
'''
