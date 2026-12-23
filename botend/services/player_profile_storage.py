"""角色榜单只保存天赋选点事实，超期掉榜资料保留轻量身份及指标。"""
import json
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from botend.models import PlayerObservationAnalysis, PlayerSpecTopPlayer, UserCharacterBinding


def compact_player_talents(talents):
    """保留节点、条目和选择分支，展示信息由当前天赋元数据重建。"""
    result = []
    for raw in talents or ():
        if not isinstance(raw, dict) or raw.get('tree_type') == 'build_code':
            continue
        try:
            points = int(raw.get('points') or 0)
        except (ValueError, TypeError, OverflowError):
            points = 0
        if points <= 0 and not raw.get('selected') and raw.get('granted') is not True:
            continue
        node = dict(tree_type=raw.get('tree_type') or 'spec', points=max(1, points))
        for key, alias in (('node_id', 'nodeID'), ('talent_id', 'talentID'), ('spell_id', 'spellID')):
            value = raw.get(key) if raw.get(key) is not None else raw.get(alias)
            if value is not None:
                node[key] = value
        for key in ('is_choice_node', 'granted'):
            if raw.get(key) is True:
                node[key] = True
        for key in ('choice_selection', 'purchased'):
            if raw.get(key) is not None:
                node[key] = raw[key]
        result.append(node)
    return result


def _references(ids):
    return {pk for model in (UserCharacterBinding, PlayerObservationAnalysis)
            for pk in model.objects.filter(player_id__in=ids).order_by().values_list('player_id', flat=True)}


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())


def maintain_top_player_storage(*, apply=False, stale_days=30, limit=500, after=0, now=None):
    """每批按主键推进，预览与写入均按紧凑 JSON 估算节省字节。"""
    if type(stale_days) is not int or stale_days < 7:
        raise ValueError('保护天数须为至少 7 天的整数')
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 2000:
        raise ValueError('起始主键须为非负整数，每批须为 1 至 2000 行')
    cutoff = (now or timezone.now()) - timedelta(days=stale_days)
    fields = ('pk', 'rank', 'last_updated', 'gear_json', 'talents_json')
    query = PlayerSpecTopPlayer.objects.filter(pk__gt=after).exclude(gear_json=[], talents_json=[])
    batch = list(query.order_by('pk').values(*fields)[:limit + 1])
    rows = {row['pk']: row for row in batch[:limit]}
    result = dict(kind='top_player_storage', apply=apply, status='ok', error='', deleted=0,
                  pruned_unranked_rows=0, compacted_active_rows=0, deleted_bytes=0,
                  scanned=len(rows), has_more=len(batch) > limit, next_cursor=next(reversed(rows), after))
    referenced = _references(rows)
    pruned, compacted = set(), {}
    for pk, row in rows.items():
        if (row['rank'] is None and pk not in referenced
                and (row['last_updated'] is None or row['last_updated'] < cutoff)):
            pruned.add(pk)
        else:
            talents = compact_player_talents(row['talents_json'])
            if talents != row['talents_json']:
                compacted[pk] = talents

    if apply and (pruned or compacted):
        with transaction.atomic():
            locked = PlayerSpecTopPlayer.objects.select_for_update().filter(pk__in=pruned | compacted.keys())
            unchanged = {row['pk'] for row in locked.order_by('pk').values(*fields).iterator(chunk_size=100)
                         if row == rows[row['pk']]}
            # 持有父行锁后再查外键，跳过扫描期间引用状态变化的角色。
            unchanged -= referenced ^ _references(unchanged)
            pruned &= unchanged
            compacted = {pk: value for pk, value in compacted.items() if pk in unchanged}
            if pruned:
                PlayerSpecTopPlayer.objects.filter(pk__in=pruned).update(gear_json=[], talents_json=[])
            if compacted:
                PlayerSpecTopPlayer.objects.bulk_update(
                    [PlayerSpecTopPlayer(pk=pk, talents_json=value) for pk, value in compacted.items()],
                    ['talents_json'], batch_size=100)
    result['pruned_unranked_rows'] = len(pruned)
    result['compacted_active_rows'] = len(compacted)
    result['deleted_bytes'] = (
        sum(_size(rows[pk]['gear_json']) + _size(rows[pk]['talents_json']) - 4 for pk in pruned)
        + sum(_size(rows[pk]['talents_json']) - _size(value) for pk, value in compacted.items()))
    return result
