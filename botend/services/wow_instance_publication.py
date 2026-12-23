"""独立重试和原子发布副本报告，原采集记录只读。"""

from datetime import timedelta
import json
import logging
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from botend.models import WowHotfixReport, WowInstanceChangeReport, WowWagoBuildEvent
from botend.services.wago_hotfix_facts import client_baseline_changes
from botend.services.wow_instance_changes import (
    BRANCHES, KINDS, InstanceSource, InstanceSourceUnavailable, build_projection, by_id, hotfix_projection,
    instance_summary, number, rows_by_change,
)
from botend.services.wow_report_titles import PTR_BRANCHES
from botend.services.wow_instance_storage import pack_document, unpack_document


logger = logging.getLogger(__name__)
MODE_LABELS = {'build': '版本更新', 'hotfix': '热修'}
FINAL_BUILD_STATES = ('report_generated', 'no_class_change')


def sources_for(channel, branch=None):
    if channel == 'build':
        query = WowWagoBuildEvent.objects.exclude(from_build=F('to_build'))
    else:
        query = WowHotfixReport.objects.filter(collection_complete=True, entry_count__gt=0)
    return query.filter(branch=branch) if branch else query.filter(branch__in=BRANCHES)


def _source_diff(table, left, right, old_graph, new_graph):
    # 在同构建 CSV 中仅保留两端已核归属法术的行。旧 ID 和新 ID 分开读，避免同名串位。
    names = {'Spell': 'ID', 'SpellName': 'ID'}
    field = names.get(table, 'SpellID')
    locale = 'zhCN' if table in names else 'enUS'
    spell_ids = old_graph.spells.keys() | new_graph.spells.keys()
    def get_rows(source):
        return by_id(source.rows(table, locale, (field,), lambda r: number(r[field]) in spell_ids))
    for before, after in rows_by_change(get_rows(left), get_rows(right)):
        if before is None:
            yield {**after, 'Action': 'added'}
        elif after is None:
            yield {**before, 'Action': 'removed'}
        elif client_baseline_changes(before, after) or before.keys() != after.keys():
            yield {**after, 'oldData': before, 'Action': 'changed'}


def make_document(channel, source, monitor, *, offline_root=None):
    def factory(branch, build):
        root = offline_root or Path(settings.BASE_DIR) / '.cache' / 'wago-instance-changes' / branch
        return InstanceSource(branch, build, root, offline=offline_root is not None)

    if source.branch not in BRANCHES:
        raise InstanceSourceUnavailable('未支持的副本报告分支')
    if channel == 'hotfix':
        return hotfix_projection(source, factory)
    try:
        changed = (json.loads(source.changed_tables_json or 'null')
                   if source.status in FINAL_BUILD_STATES else None)
    except ValueError as exc:
        raise InstanceSourceUnavailable('版本事件缺少有效的变动表清单') from exc
    if not isinstance(changed, list) or any(not isinstance(table, str) for table in changed):
        if offline_root is not None:
            raise InstanceSourceUnavailable('离线回放需要已核验版本事件的变动表清单')
        changed = monitor._fetch_changed_db2_tables(source.from_build, source.to_build)
    return build_projection(source, factory, changed, _source_diff)


def report_title(document):
    if not document['instances']:
        return ''
    def count(unit):
        return sum(len(spell['records']) for spell in unit['spells'])

    instances = sorted(document['instances'], key=lambda i: -sum(count(u) for u in i['units']))
    first = instances[0]
    names = [first['name']]
    bosses = [unit for unit in first['units'] if unit['kind'] == 'boss']
    if bosses:
        names.append(max(bosses, key=count)['name'])
    if len(instances) > 1:
        names.append(instances[1]['name'])
    subject = '、'.join(names)
    if document['instance_count'] > 2:
        subject += f'等 {document["instance_count"]} 座副本'
    count = (f'关联 {document["skill_count"]} 个技能' if document['skill_count']
             else f'{document["record_count"]} 条机制来源记录')
    return (f'{BRANCHES[document["branch"]]} {document["coordinate"]["to_build"]} · '
            f'{MODE_LABELS[document["channel"]]} · {subject}（{count}）')[:255]


def partition(document):
    """按归属拆分一次采集的冻结事实，原记录和证据的相对顺序不变。"""
    groups = {kind: [] for kind in KINDS}
    for instance in document['instances']:
        groups[instance['kind']].append(instance)
    common = {key: document[key] for key in ('channel', 'branch', 'coordinate', 'source_url', 'sources', 'diagnostics')}
    return {kind: {**common, 'instances': items} for kind, items in groups.items() if items}


def report_fields(scope, part, published_at):
    instances = unpack_document(part)['instances']
    if not instances or any(i['kind'] != scope for i in instances):
        raise ValueError('副本报告缺少内容或归属不一致')
    summary = instance_summary(instances)
    document = {**pack_document(part), **summary}
    return dict(
        status='published', published_at=published_at, document=document,
        title=report_title({**document, 'instances': instances}),
        search_text=document['search_text'], has_dungeon=scope == 'dungeon', has_raid=scope == 'raid',
        has_mplus=scope == 'dungeon' and any(i['mplus'] for i in instances),
        next_attempt_at=None, error='',
    )


def _notify(branch):
    if branch in PTR_BRANCHES:
        from botend.services.ptr_spotlight_extras import write_ptr_spotlight_revision
        transaction.on_commit(write_ptr_spotlight_revision)


def _due(now):
    return Q(status='pending') | Q(status__in=('processing', 'retry'), next_attempt_at__lte=now)


def _claim(jobs, replay=False):
    now = timezone.now()
    lease = now + timedelta(hours=1)
    eligible = _due(now)
    if replay:
        eligible |= Q(status='retry')
    if jobs.filter(eligible).update(status='processing', next_attempt_at=lease):
        return jobs.filter(status='processing', next_attempt_at=lease)
    return None


def _retry(owner, exc):
    owner.update(status='retry', error=str(exc)[:3000], next_attempt_at=timezone.now() + timedelta(minutes=30))


def publish_pending(scope, *, source=None, replay=False):
    """每个定时任务仅领取自己的报告，不重新请求原始数据。"""
    if scope not in KINDS:
        raise ValueError('未知的副本报告类型')
    jobs = WowInstanceChangeReport.objects.filter(scope=scope)
    if source is not None:
        jobs = jobs.filter(channel=source.channel, source_id=source.source_id)
    due = _due(timezone.now())
    if replay:
        due |= Q(status='retry')
    success = True
    for pk in list(jobs.filter(due).order_by('queued_at', 'id').values_list('pk', flat=True)):
        owner = _claim(jobs.filter(pk=pk), replay)
        if owner is None:
            continue
        try:
            item = owner.only('branch', 'document').first()
            if item and owner.update(**report_fields(scope, item.document, timezone.now())):
                _notify(item.branch)
        except (DatabaseError, OSError, ValueError, RuntimeError, KeyError) as exc:
            _retry(owner, exc)
            logger.exception('副本报告待重试 scope=%s id=%s', scope, pk)
            success = False
    return success


def publish(channel, source, monitor, *, offline_root=None, replay=False, defer=False):
    """原始事件只解析一次。没有内容的范围不创建报告，也不占用列表。"""
    row, _ = WowInstanceChangeReport.objects.get_or_create(
        channel=channel, source_id=source.pk, scope='', defaults={'branch': source.branch})
    owner = _claim(WowInstanceChangeReport.objects.filter(pk=row.pk), replay)
    if owner is not None:
        try:
            document = make_document(channel, source, monitor, offline_root=offline_root)
            parts = {scope: pack_document(part) for scope, part in partition(document).items()}
            with transaction.atomic():
                if owner.update(status='split' if parts else 'empty', next_attempt_at=None, error='',
                                document={} if parts else document):
                    for scope, part in parts.items():
                        WowInstanceChangeReport.objects.create(
                            channel=channel, source_id=source.pk, branch=source.branch, scope=scope, document=part,
                        )
        except (DatabaseError, OSError, ValueError, RuntimeError, KeyError) as exc:
            _retry(owner, exc)
            logger.exception('副本来源待重试 channel=%s branch=%s source=%s', channel, source.branch, source.pk)
        row.refresh_from_db()
    if not defer and row.status == 'split':
        for scope in KINDS:
            publish_pending(scope, source=row, replay=replay)
    return row


def process_recent(monitor, branch, locale, *, hotfix_locale, channels=('build', 'hotfix')):
    """每次扫描每通道各给新事件和已到期重试一个名额。"""
    if branch not in BRANCHES:
        return
    task = getattr(monitor, 'task', None)
    defer = bool(getattr(task, '_monitor_task_lease_owner', None) and not getattr(task, '_monitor_task_is_manual', False))
    now = timezone.now()
    selected = tuple(ch for ch in ('build', 'hotfix') if ch in channels)
    for channel, source_locale in (('build', locale), ('hotfix', hotfix_locale)):
        if channel not in selected:
            continue
        originals = sources_for(channel, branch).filter(locale=source_locale)
        jobs = WowInstanceChangeReport.objects.filter(branch=branch, channel=channel, scope='')
        # 只在首次启动时回看近期。此后起点固定，排队前的积压也不会过期。
        first_seen = jobs.order_by('queued_at').values_list('queued_at', flat=True).first() or now
        processed = jobs.filter(source_id=OuterRef('pk'))
        new_source = (originals.filter(created_at__gte=first_seen - timedelta(days=14), created_at__lte=now)
                      .filter(~Exists(processed)).order_by('created_at', 'pk').first())
        due = _due(now)
        retry = (jobs.filter(due)
                 .filter(Exists(originals.filter(pk=OuterRef('source_id'))))
                 .order_by('next_attempt_at', 'id').first())
        if new_source:
            publish(channel, new_source, monitor, defer=defer)
        if retry:
            publish(channel, originals.get(pk=retry.source_id), monitor, defer=defer)
