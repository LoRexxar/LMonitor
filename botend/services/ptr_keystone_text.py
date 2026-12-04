"""Language projection for sealed Hero/Myth rank effects only (no lookups by level).

The proof contains source templates, not rendered defaults. Bind the full rank
sentence; a marked amount must occupy the named spell/effect slot. Never
compute the formula or infer a player's role.
"""
from collections import Counter
import re

NUM = re.compile(r'[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?')
VAR = re.compile(r'\$(\d+)([sodutax])(\d*)', re.I)
CD = re.compile(r' \((?:(\d+) Min(?:, (\d+) Sec)?|(\d+) Sec) Cooldown\)$')


def norm(s):
    # Whitespace inserted at HTML comment boundaries is not part of a formula.
    s = ' '.join(s.split())
    s = re.sub(r'([\[(])\s+|\s+([\])])', lambda m: m[1] or m[2], s)
    return re.sub(r'\s+([.,;:])', r'\1', s)


def _body(proof, lang):
    text = proof[lang].strip()
    refs = re.findall(r'\$@spelldesc(\d+)', text)
    if refs:
        children = proof.get('links', [])
        if refs != [str(c['id']) for c in children] or text.split() != ['$@spelldesc'+n for n in refs]:
            return ''
        return ' '.join(_body(child, lang) for child in children)
    # Qualify implicit $d, $s1 etc *before* joining linked descriptions.
    return norm(re.sub(r'\$(?=[sodutax]\d*(?![a-zA-Z0-9]))', '$'+str(proof['id']), text, flags=re.I))


def _expressions(text, lang):
    def formula(m):
        expr = m[1].replace('$<rolemult>', '1')
        if '$@versadmg' in expr:
            return '['+expr.replace('$@versadmg', 'Versatility' if lang=='en' else '全能').replace('*', ' * ').replace('+', ' + ')+']'
        return '('+expr.replace('*', ' * ')+')'
    return re.sub(r'\$\{([^{}]+)\}', formula, text).replace('$pri', 'Primary Stat' if lang=='en' else '主属性')


def official_text(effect, proof):
    if not proof or proof.get('id') != effect.get('spell_id'):
        return None
    linked = [c['id'] for c in proof.get('links', [])]
    if [proof['id'], *linked] != effect.get('linked_spell_ids', [effect['spell_id']]):
        return None
    raw_en, raw_zh = (_body(proof, lang) for lang in ('en', 'zh'))
    formulas = r'\$\{([^{}]+)\}'
    if (Counter(re.findall(formulas, raw_en)) != Counter(re.findall(formulas, raw_zh))
            or raw_en.count('$pri') != raw_zh.count('$pri')
            or ('$<rolemult>' in raw_en) != bool(effect.get('spell_role_modifiers'))):
        return None
    en, zh = _expressions(raw_en, 'en'), _expressions(raw_zh, 'zh')
    if not en or not re.search('[\u3400-\u9fff]', zh) or '$' in VAR.sub('', en+zh):
        return None
    if Counter(m[0] for m in VAR.finditer(en)) != Counter(m[0] for m in VAR.finditer(zh)):
        return None
    text = norm(effect['description']); prefix, sep, body = text.partition(': ')
    if not sep or prefix not in ('Equip', 'Use'):
        return None
    suffix = ''
    if cd := CD.search(body):
        suffix = '（冷却时间：'+('' if cd[1] is None else cd[1]+'分钟')+((cd[2] or cd[3])+'秒' if cd[2] or cd[3] else '')+'）'
        body = body[:cd.start()]
    pattern = ''; end = 0; tokens = list(VAR.finditer(en))
    for token in tokens:
        pattern += re.escape(en[end:token.start()]); end = token.end()
        duration = token[2].lower() == 'd' and not en[end:].startswith(')')
        pattern += '(' + NUM.pattern + (r' (?:sec|min)' if duration else '') + ')'
    match = re.fullmatch(pattern+re.escape(en[end:]), body)
    if not match:
        return None
    positions = {m.start():i for i,m in enumerate(NUM.finditer(body))}
    points = {pos:(sid,token) for pos,sid,token in effect.get('rank_points', [])}
    values = {}; used = set(); magnitudes = {}
    for n, t in enumerate(tokens, 1):
        pos = positions[match.start(n)]; value = match[n]; key = t[0]
        if pos in points:
            if points[pos] != (int(t[1]), t[2].lower()+t[3]):
                return None
            used.add(pos)
        elif t[2].lower() == 'o':
            return None
        # A duration inside arithmetic is unitless, but must repeat its value.
        if magnitudes.setdefault(key, value.split()[0]) != value.split()[0]:
            return None
        if t[2].lower() == 'd' and ' ' not in value:
            continue
        localized = value.replace(' sec','秒').replace(' min','分钟')
        if values.setdefault(key, localized) != localized:
            return None
    if used != points.keys():
        return None
    def replace(m):
        key = m[0]
        if m[2].lower() == 'd' and zh[m.end():].startswith(')'):
            return magnitudes[key]
        return values.get(key, '$')
    result = ('使用：' if prefix=='Use' else '装备：')+VAR.sub(replace, zh)+suffix
    if '$' not in result and Counter(NUM.findall(text)) == Counter(NUM.findall(result)):
        return result


def reviewed_text(build, item_id, effect):
    from botend.services.ptr_item_reference import _reviewed_text
    anchor = effect.get('reviewed_base_en')
    if not anchor:
        return None, None
    text = norm(effect['description']); slots = {p[0] for p in effect.get('rank_points', [])}
    ids = effect.get('linked_spell_ids') or [effect.get('spell_id')]; candidates = []
    for row in _reviewed_text().get(build, {}).get(str(item_id), []):
        if row.get('spell_id') and row['spell_id'] not in ids:
            continue
        old = norm(row['en'])
        if old != anchor:
            continue
        zh = row['zh']; before = NUM.findall(old); after = NUM.findall(text)
        if NUM.sub('#', old) != NUM.sub('#', text) or Counter(before) != Counter(NUM.findall(zh)):
            continue
        replacements = {}; changed = False
        for i,(a,b) in enumerate(zip(before, after, strict=True)):
            if a == b:
                continue
            if i not in slots or before.count(a) != 1:
                break
            replacements[a] = b; changed = True
        else:
            translated = NUM.sub(lambda m: replacements.get(m[0],m[0]), zh)
            origin = row['source']
            if changed and origin != 'machine':
                origin = 'derived_reviewed_'+origin
            candidates.append((translated, origin))
    return candidates[0] if len(candidates)==1 else (None, None)


def rank_effect_row(build, item_id, effect):
    row = {k:effect[k] for k in ('description','spell_id','linked_spell_ids','spell_role_modifiers') if k in effect}
    zh = official_text(effect, effect.get('ptr_spell_template'))
    origin, method = 'official', 'native_spell_template'
    if not zh:
        zh, origin = reviewed_text(build, item_id, effect)
        method = 'build_reviewed_template'
    sources = {'description':'wowhead_ptr_2_enUS'}
    if zh and origin:
        row['localization_method'] = method
        row['description_zh'] = zh
        sources['description_zh'] = origin
    return dict(row, ptr_text_sources=sources)
