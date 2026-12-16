"""按目标 PTR 构建验证物品特效。网络预检完成后才锁定当前装备批次。"""
from collections import defaultdict
import csv
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from django.core import signing
from django.db import transaction
from django.utils import timezone

from botend.models import SeasonMeta, WowItemVariantSnapshot
from botend.services.article_image_service import _get_configured_proxies
from botend.services.gear_builder_branch import PTR_MAJOR_VERSION, PTR_SEASON, major_version
from botend.services.gear_builder_catalog_source import _plain_text, _tooltip_details
from botend.services.item_effect_localization import match_item_effect_templates
from botend.services.journal_source import WagoJournalSource
from botend.services.ptr_journal_difficulty import digest
from botend.services.ptr_keystone_text import CD, NUM, official_text

BLOCK = re.compile(r'<!--useText:[^>]*-->(.*?)<!--useText:[^>]*-->', re.I | re.S)
ANCHOR = re.compile(r'(?:https://www\.wowhead\.com)?/ptr-2/spell=(\d+)(?:[/?#]|$)')
LINK = re.compile(r'\$@spelldesc(\d+)', re.I)
MAX_DEPTH = 4
POINT = re.compile(r'<!--pts(\d+):(\d+):\d+:(\d+):[^>]*-->')
SALT = 'ptr-item-effect-refresh-v1'


def _select(source, table, ids, field='ID', locale='enUS'):
    """显式构建目录支持独立 CSV；缺表使用带版本、条数和摘要校验的 Wago 缓存。"""
    if not ids:
        return []
    root = source.directory.parent
    paths = [root / locale / f'{table}.csv', root / f'{table}.{locale}.csv',
             root / f'{table}-{locale}.csv']
    if table not in ('Spell', 'SpellName') or locale == 'zhCN':
        paths.append(root / f'{table}.csv')
    for path in paths:
        if path.is_file() and not path.with_suffix('.csv.manifest.json').exists():
            with path.open(encoding='utf-8-sig', newline='') as stream:
                rows = [r for r in csv.DictReader(stream) if int(r[field]) in ids]
            if len({int(r['ID']) for r in rows}) != len(rows):
                raise ValueError(f'{table} 行号重复')
            return rows
    return source.select(table, ids, field=field, locale=locale)


def _bonuses(row):
    values = row.bonus_ids or []
    meta = row.metadata
    source = meta.get('tooltip_source') or (meta.get('difficulty_drop') or {}).get('tooltip_source') or {}
    if 'difficulty_drop' in meta and source.get('url'):
        query = parse_qs(urlsplit(source['url']).query)
        if 'bonus' in query:
            parsed = [int(v) for v in query['bonus'][0].split(':')]
            if len(query['bonus']) != 1 or (values and sorted(parsed) != sorted(values)):
                raise ValueError(f'{row.pk} 奖励 ID 与来源冲突')
            values = parsed
    if any(type(n) is not int or n <= 0 for n in values):
        raise ValueError(f'{row.pk} 奖励 ID 无效')
    return tuple(values)


def _bindings(source, item_ids):
    direct = defaultdict(set)
    for r in _select(source, 'ItemXItemEffect', item_ids, 'ItemID'):
        direct[int(r['ItemID'])].add(int(r['ItemEffectID']))
    return direct


def guard_default_effects(source, variants):
    """默认档无额外奖励。只在新预检时校验提示里的显式法术，不改变已签名历史包。"""
    linked = {i: {e['spell_id'] for e in v['effects_json'] if e.get('spell_id')}
              for i, v in variants.items() if v.get('effects_json')}
    linked = {i: ids for i, ids in linked.items() if ids}
    if not linked:
        return
    direct = _bindings(source, set(linked))
    spells = {int(r['ID']): int(r['SpellID']) for r in
              _select(source, 'ItemEffect', set().union(*direct.values()))}
    for ident, ids in linked.items():
        unknown = ids - {spells.get(n) for n in direct[ident]}
        if unknown:
            raise ValueError(f'{ident} 默认提示存在 {source.build} 未绑定法术 {sorted(unknown)}')


def _templates(source, spells):
    # 逐层批量取同一构建的两种语种，链接只提供说明，绝不扩充物品绑定法术。
    texts = {}
    pending = spells
    for _ in range(MAX_DEPTH + 1):
        if not pending:
            break
        for locale in ('enUS', 'zhCN'):
            for row in _select(source, 'Spell', pending, locale=locale):
                texts.setdefault(int(row['ID']), {})[locale[:2]] = row['Description_lang']
        pending = {int(ref) for sid in pending for ref in LINK.findall(texts.get(sid, {}).get('en', ''))} - texts.keys()

    def expand(sid, path):
        if sid in path or len(path) > MAX_DEPTH:
            raise ValueError(f'{sid} 特效说明循环引用或层级过深')
        proof = dict(texts.get(sid, {}), id=sid)
        refs = LINK.findall(proof.get('en', ''))
        if refs != LINK.findall(proof.get('zh', '')):
            raise ValueError(f'{sid} 双语说明引用不一致')
        if refs:
            if len(refs) > 16:
                raise ValueError(f'{sid} 特效说明引用过多')
            children = {ref: expand(int(ref), path + (sid,)) for ref in refs}
            proof['refs'] = [int(ref) for ref in refs]
            for lang in ('en', 'zh'):
                def linked(match):
                    child = children[match[1]]
                    if not child.get(lang):
                        raise ValueError(f'{sid} 缺少内链说明')
                    return re.sub(r'\$(?=[sodutax]\d*(?![a-zA-Z0-9]))', '$' + match[1], child[lang], flags=re.I)
                proof[lang] = LINK.sub(linked, proof[lang])
                if len(proof[lang]) > 32768:
                    raise ValueError(f'{sid} 特效说明过长')
        return proof

    return {sid: expand(sid, ()) for sid in spells}


class _Anchors(HTMLParser):
    def __init__(self, block):
        super().__init__()
        self.ids = []
        self.depth = 0
        self.feed(block)
        self.close()
        if not self.ids or self.depth:
            raise ValueError('特效法术锚点缺失或有歧义')

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            links = [value for key, value in attrs if key == 'href']
            # 首个链接为物品绑定，之后只允许直接嵌套在它里面的说明链接。
            expected_depth = 1 if self.ids else 0
            if self.depth != expected_depth or len(links) != 1 or not (match := ANCHOR.match(links[0] or '')):
                raise ValueError('特效法术锚点缺失或有歧义')
            self.ids.append(int(match[1]))
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == 'a':
            if not self.depth:
                raise ValueError('特效法术锚点未配对')
            self.depth -= 1


def _catalog(source, rows):
    direct = _bindings(source, {v.item.item_id for v in rows})
    bonus = defaultdict(set)
    for r in _select(source, 'ItemBonus', {n for v in rows for n in _bonuses(v)}, 'ParentItemBonusListID'):
        if int(r['Type']) == 23:
            bonus[int(r['ParentItemBonusListID'])].add(int(r['Value_0']))
    required = set().union(*direct.values(), *bonus.values())
    effects = {int(r['ID']): r for r in _select(source, 'ItemEffect', required)}
    if not required or required != effects.keys():
        raise ValueError('目标构建 ItemEffect 关联缺失')
    allowed = {}
    for v in rows:
        ids = direct[v.item.item_id].union(*(bonus[n] for n in _bonuses(v)))
        if not ids:
            raise ValueError(f'{v.item.item_id}/{v.pk} 没有合法物品特效')
        allowed[v.pk] = {int(effects[i]['SpellID']): effects[i] for i in ids}
    spells = {int(r['SpellID']) for r in effects.values()}
    templates = _templates(source, spells)
    uses = {int(r['SpellID']) for r in effects.values() if int(r['TriggerType']) == 0}
    cooldowns = {int(r['SpellID']): int(r['RecoveryTime'])
                 for r in _select(source, 'SpellCooldowns', uses, 'SpellID') if int(r['DifficultyID']) == 0}
    return allowed, templates, cooldowns


def localized_effect(effect):
    proof = effect['ptr_spell_template']
    return (match_item_effect_templates(effect['description'], effect['spell_id'], proof['en'], proof['zh'])
            or official_text(effect, proof))


def _parse(payload, level, allowed, templates, cooldowns):
    html = payload['tooltip']
    detail = _tooltip_details(payload)
    if detail['item_level'] != level or payload.get('itemLevel', level) != level:
        raise ValueError(f'提示装等与变体 {level} 不符')
    blocks = BLOCK.findall(html)
    if len(blocks) != len(detail['effects']):
        raise ValueError('提示特效段落不完整')
    result, rejected = [], []
    for block in blocks:
        sid, *inner = _Anchors(block).ids
        if inner and (sid not in allowed or inner != templates.get(sid, {}).get('refs')):
            raise ValueError('特效法术锚点缺失或有歧义')
        if sid not in allowed:
            rejected.append(sid)
            continue
        text = _plain_text(block)
        trigger = int(allowed[sid]['TriggerType'])
        if trigger not in (0, 1) or not text.startswith('Use: ' if trigger == 0 else 'Equip: '):
            raise ValueError(f'{sid} 触发方式不符')
        if trigger == 0:
            cd = CD.search(text)
            expected = int(allowed[sid].get('CoolDownMSec', -1))
            if expected <= 0:
                expected = cooldowns.get(sid, 0)
            if expected <= 0 and cd:
                raise ValueError(f'{sid} 提示冷却未能在目标构建确认')
            if expected > 0 and (not cd or (60 * int(cd[1] or 0) + int(cd[2] or cd[3] or 0)) * 1000 != expected):
                raise ValueError(f'{sid} 冷却与目标构建不符')
        proof = templates.get(sid, {})
        if not proof.get('en') or not proof.get('zh'):
            raise ValueError(f'{sid} 缺少同构建双语模板')
        points = [[len(NUM.findall(_plain_text(block[:m.start()]))), int(m[3]),
                   ('o' if m[2] == '3' else 's') + m[1]] for m in POINT.finditer(block)]
        effect = dict(spell_id=sid, item_effect_id=int(allowed[sid]['ID']), trigger_type=trigger,
                      description=text, ptr_spell_template=proof, rank_points=points)
        zh = localized_effect(effect)
        if not zh:
            raise ValueError(f'{sid} 无法对齐官方双语模板')
        effect.update(description_zh=zh, ptr_text_sources={'description': 'wowhead_ptr_2_enUS',
                                                         'description_zh': 'official'})
        result.append(effect)
    if not result:
        raise ValueError(f'过滤后没有合法特效，拒绝清空，排除 {rejected}')
    return result, rejected


def _wowhead_session():
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (compatible; LMonitor-GearBuilder/1.0)',
        'Accept': 'application/json',
    })
    session.trust_env = True
    session.proxies.update(_get_configured_proxies() or {})
    session.mount('https://', HTTPAdapter(max_retries=Retry(
        total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504), raise_on_status=False,
    )))
    return session


def _fetch(session, item_id, level, bonuses):
    url = f'https://nether.wowhead.com/ptr-2/tooltip/item/{item_id}?locale=enus'
    if bonuses:
        url += '&bonus=' + ':'.join(map(str, bonuses))
    else:
        url += f'&ilvl={level}'
    response = session.get(url, timeout=(10, 30), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f'{item_id} 提示 HTTP {response.status_code}（{url}）')
    return response.json(), url, sha256(response.content).hexdigest()


def _refresh_identity(item_id, fields):
    meta = fields['metadata']
    audit = meta['ptr_effect_refresh']
    return digest([item_id, fields['variant_key'], fields['effects_json'], meta['ptr_localization']['effects'],
                   {k: v for k, v in audit.items() if k != 'seal'}])


def original_drop(item_id, fields):
    """先验证刷新签名，再仅还原变动的两个文本字段，供原发布分片逐字节验签。"""
    meta = dict(fields['metadata'])
    if 'ptr_effect_refresh' not in meta:
        return fields
    try:
        proof = signing.loads(meta['ptr_effect_refresh']['seal'], salt=SALT)
        if proof['identity'] != _refresh_identity(item_id, fields):
            raise ValueError('PTR 难度特效与刷新记录不一致')
    except (signing.BadSignature, KeyError, TypeError) as exc:
        raise ValueError('PTR 难度特效刷新签名无效') from exc
    del meta['ptr_effect_refresh']
    loc = dict(meta.pop('ptr_localization'))
    loc.pop('effects')
    if 'localized' in proof:
        loc['effects'] = proof['localized']
    if loc or proof['had_localization']:
        meta['ptr_localization'] = loc
    return dict(fields, metadata=meta, effects_json=proof['original'])


def _updated_metadata(row, effects, audit):
    meta = dict(row.metadata, ptr_effect_refresh=audit)
    meta['ptr_localization'] = dict(meta.get('ptr_localization') or {}, effects=effects)
    if 'difficulty_drop' in meta:
        from botend.services.ptr_journal_difficulty import variant_fields
        old = original_drop(row.item.item_id, variant_fields(row))
        localized = old['metadata'].get('ptr_localization')
        identity = _refresh_identity(row.item.item_id, dict(old, metadata=meta, effects_json=effects))
        proof = dict(identity=identity, original=old['effects_json'], had_localization=localized is not None)
        if localized and 'effects' in localized:
            proof['localized'] = localized['effects']
        audit['seal'] = signing.dumps(proof, salt=SALT, compress=True)
    return meta


def _state(rows):
    return digest([[v.pk, v.item.item_id, v.variant_key, v.game_build, v.batch_key, v.item_level,
                    v.bonus_ids, v.effects_data, v.metadata] for v in rows])


def _summary(effects):
    return [(r.get('spell_id'), r.get('description_zh') or r.get('description')) for r in effects]


def refresh(build, item_ids, directory, *, apply=False):
    if not re.fullmatch(r'12\.2\.\d+\.\d+', build) or not item_ids or min(item_ids) < 1:
        raise ValueError('须指定 12.2 PTR 完整构建号和正整数物品 ID')
    directory = Path(directory)
    if re.fullmatch(r'\d+\.\d+\.\d+\.\d+', directory.name):
        if directory.name != build:
            raise ValueError('DB2 路径构建与目标不一致')
        directory = directory.parent
    source = WagoJournalSource(build, directory, branch='ptr', segmented=False)
    season = SeasonMeta.objects.get(season_key=PTR_SEASON, is_active=False, gear_sync_status='ready')
    if not season.gear_batch_key or major_version(season.game_build) != PTR_MAJOR_VERSION:
        raise ValueError('没有已发布的 12.2 PTR 装备批次')
    query = WowItemVariantSnapshot.objects.filter(
        season=season, data_branch='ptr', batch_key=season.gear_batch_key, item__item_id__in=item_ids,
        variant_type=WowItemVariantSnapshot.TYPE_DROP_EQUIPMENT).select_related('item').order_by('pk')
    rows = list(query)
    if any(v.game_build and major_version(v.game_build) != PTR_MAJOR_VERSION for v in rows):
        raise ValueError('当前装备批次混入非 12.2 变体')
    missing = set(item_ids) - {v.item.item_id for v in rows}
    if missing:
        raise ValueError(f'当前 PTR 批次缺少物品 {sorted(missing)}')
    before = _state(rows)
    allowed, templates, cooldowns = _catalog(source, rows)
    reports, cache, pending = {}, {}, []
    now = timezone.now()
    with _wowhead_session() as session:
        for v in rows:
            ident = v.item.item_id
            report = reports.setdefault(ident, dict(item_id=ident, changed=0, rejected_count=0, variants=[]))
            key = (ident, v.item_level, _bonuses(v))
            if key not in cache:
                cache[key] = _fetch(session, *key)
            payload, url, checksum = cache[key]
            try:
                effects, rejected = _parse(payload, v.item_level, allowed[v.pk], templates, cooldowns)
            except ValueError as exc:
                raise ValueError(f'{ident}/{v.pk} 装等 {v.item_level}：{exc}') from exc
            audit = dict(build=build, spell_ids=[r['spell_id'] for r in effects],
                         filtered_spell_ids=rejected, url=url, response_sha256=checksum)
            previous = v.metadata.get('ptr_effect_refresh') or {}
            old = v.effects_data
            localized = (v.metadata.get('ptr_localization') or {}).get('effects')
            changed = (effects != old or effects != localized or
                       any(previous.get(k) != value for k, value in audit.items()))
            report['variants'].append(dict(pk=v.pk, level=v.item_level, key=v.variant_key,
                before=_summary(old), after=_summary(effects), filtered=rejected, changed=changed))
            report['rejected_count'] += len(rejected)
            if changed:
                report['changed'] += 1
                audit['refreshed_at'] = now.isoformat()
                v.metadata = _updated_metadata(v, effects, audit)
                v.effects_json = effects
                v.effect_values = {}
                v.updated_at = now
                pending.append(v)
    if apply and pending:
        with transaction.atomic():
            locked = SeasonMeta.objects.select_for_update().get(pk=season.pk)
            if (locked.gear_batch_key != season.gear_batch_key or locked.game_build != season.game_build
                    or locked.gear_sync_status != 'ready' or locked.is_active
                    or _state(query.select_for_update()) != before):
                raise ValueError('刷新期间装备批次或变体变化，请重新预检')
            WowItemVariantSnapshot.objects.bulk_update(
                pending, ['metadata', 'effects_json', 'effect_values', 'updated_at'], batch_size=50)
    return dict(build=build, apply=apply, checked=len(rows), changed=len(pending), items=list(reports.values()))
