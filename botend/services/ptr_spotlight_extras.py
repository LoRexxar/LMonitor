"""测试服开发笔记与日程的独立只读快照。"""
from datetime import datetime, timedelta
import hashlib
import logging
from pathlib import Path
import re
import time
import unicodedata
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Substr
from django.db.models.signals import post_delete, post_save
from django.utils import timezone

from botend.models import WowArticle, WowHotfixReport, WowInstanceChangeReport, WowSkillDiffReport, WowTrinketChangeReport
from botend.services.home_ptr_news import forum_post_identity, is_ptr_dev_notes_bluepost, is_ptr_official_bluepost
from botend.services.ptr_testing_schedule import (
    CST, SCHEDULE_TITLE, article_text, extract_with_ai, has_schedule_cues, parse_schedule, project_schedule,
)
from botend.services.simc_benchmark_result_snapshot import _load, _lock, _write
from botend.services.wow_report_titles import (
    CLASS_REPORT_LABEL, CLASS_TITLE_SOURCE_LENGTH, PTR_BRANCHES, class_report_title, instance_report_labels,
    instance_report_title,
)
from core.glm import GLMClient

logger = logging.getLogger(__name__)
DEV_NOTES_LIMIT = 6
MIRROR_WINDOW = timedelta(hours=48)
REPORTS_PER_TYPE = 2


def snapshot_root():
    return Path(getattr(settings, 'PTR_SPOTLIGHT_SNAPSHOT_ROOT', Path(settings.BASE_DIR) / 'var/ptr-spotlight'))


def _document(path):
    data = _load(path)
    return data if isinstance(data, dict) else {}


def _rows(document, key):
    rows = document.get(key)
    return (row for row in rows if isinstance(row, dict)) if isinstance(rows, list) else ()


def _published(stamp):
    return stamp.astimezone(CST).strftime('%Y-%m-%d %H:%M:%S')


def _build_label(branch, build):
    label = {'wowxptr': 'PTR', 'wowt': 'PTR', 'wow_ptr': 'PTR', 'wow_beta': 'Beta'}.get(branch, branch)
    return f'{label} {build}'.strip()


def _group_note(groups, row, identity):
    # forum_post_identity 已限定美欧官方论坛。主题号、域名不同，楼层相同。
    if identity[0] == 'forum':
        title = ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', row['title'] or '').casefold()))
        if title:
            key = title, identity[-1]
            for group in reversed(groups):
                if (len(group) == 1 and group[0].get('mirror') == key and group[0]['host'] != identity[1]
                        and group[0]['publish_time'] - row['publish_time'] <= MIRROR_WINDOW):
                    group.append(row)
                    row['host'] = identity[1]
                    return
            row.update(mirror=key, host=identity[1])
    groups.append([row])


def _select_notes(groups):
    # 只查询成对候选的正文存在性，不将正文带入首页排序查询。
    paired = [row['id'] for group in groups if len(group) > 1 for row in group]
    articles = WowArticle.objects.filter(pk__in=paired).order_by()

    def populated(field):
        return ~(Q(**{field + '__isnull': True}) | Q(**{field + '__in': ('', '[]', 'null')}))

    quality = {pk: (translated, body) for pk, translated, body in articles.values_list(
        'pk', populated('content_cn') | populated('content_blocks_cn'),
        populated('content') | populated('content_blocks'))}

    def priority(row):
        return (quality.get(row['id'], (False, False)), bool(row['title_cn']),
                row.get('host') == 'us.forums.blizzard.com', row['publish_time'], row['id'])

    chosen = [max(group, key=priority) for group in groups]
    chosen.sort(key=lambda row: (row['publish_time'], row['id']), reverse=True)
    return [{'id': row['id'], 'kind': 'bluepost', 'tag': '开发笔记',
             'title': row['title_cn'] or row['title'], 'source': 'blizzard_tracker',
             'source_label': '暴雪蓝贴', 'href': _source_url(row),
             'publish_time': _published(row['publish_time'])} for row in chosen[:DEV_NOTES_LIMIT]]


def _blueposts(now):
    fields = ('id', 'source', 'category', 'title', 'title_cn', 'url', 'publish_time',
              'blizzard_topic__category__game_version', 'blizzard_topic__category__name')
    rows = (WowArticle.objects.filter(is_active=True, publish_time__isnull=False)
            .filter(Q(source='blizzard_tracker') | Q(category='bluepost'))
            .order_by('-publish_time', '-id').values(*fields))
    cutoff = now-timedelta(days=45)
    groups, schedules, seen = [], {}, set()
    note_cutoff = None
    for row in rows.iterator(chunk_size=256):
        published = row['publish_time']
        if published < cutoff and note_cutoff and published < note_cutoff:
            break
        row['game_version'] = row['blizzard_topic__category__game_version']
        if not is_ptr_official_bluepost(row):
            continue
        if published >= cutoff and any(SCHEDULE_TITLE.search(row[key] or '') for key in ('title', 'title_cn')):
            schedules[row['id']] = row
        if (not note_cutoff or published >= note_cutoff) and is_ptr_dev_notes_bluepost(row):
            identity = forum_post_identity(row)
            if identity in seen:
                continue
            seen.add(identity)
            _group_note(groups, row, identity)
            if not note_cutoff and len(groups) == DEV_NOTES_LIMIT:
                note_cutoff = published - MIRROR_WINDOW
    return _select_notes(groups), schedules


def publish_trinket_cards():
    """手工发布后写入独立快照，定时刷新不采集或覆盖饰品报告。"""
    trinkets = (WowTrinketChangeReport.objects.filter(branch__in=PTR_BRANCHES)
                .defer('document', 'search_text').order_by('-published_at', '-pk')[:REPORTS_PER_TYPE])
    cards = [
        {'id': row.pk, 'kind': 'trinket', 'branch': row.branch, 'title': row.title,
         'build_label': _build_label(row.branch, row.to_build),
         'href': f'/portal/wow-trinket-change/{row.pk}/', 'publish_time': _published(row.published_at)}
        for row in trinkets
    ]
    _write(snapshot_root() / 'trinkets.json', {'reports': cards})


def _reports():
    diffs = (WowSkillDiffReport.objects.filter(branch__in=PTR_BRANCHES)
             .filter(class_count__gt=0, spell_count__gt=0).exclude(content_md='', content_html_path='')
             .annotate(heading=Substr('content_md', 1, CLASS_TITLE_SOURCE_LENGTH)).order_by('-created_at', '-id')
             .values('id', 'branch', 'to_build', 'display_to_build', 'class_count', 'spell_count',
                     'heading', 'created_at')[:REPORTS_PER_TYPE])
    for row in diffs:
        yield {'id': row['id'], 'kind': 'skill_diff', 'tag': '版本挖掘', 'branch': row['branch'],
               'build_label': _build_label(row['branch'], row['display_to_build'] or row['to_build']),
               'title': class_report_title(row['branch'], row['heading']),
               'href': f'/portal/wow-skill-diff/{row["id"]}/', 'publish_time': _published(row['created_at'])}
    hotfixes = (WowHotfixReport.objects.filter(branch__in=PTR_BRANCHES)
                .filter(collection_complete=True, class_class_count__gt=0, class_spell_count__gt=0)
                .exclude(class_content_html_path='').order_by('-created_at', '-id')
                .values('id', 'branch', 'build_str', 'build_num', 'class_class_count', 'class_spell_count',
                        'summary_title', 'created_at')[:REPORTS_PER_TYPE])
    for row in hotfixes:
        yield {'id': row['id'], 'kind': 'hotfix', 'tag': '热修', 'branch': row['branch'],
               'build_label': _build_label(row['branch'], row['build_str'] or row['build_num']),
               'title': class_report_title(row['branch'], row['summary_title'], hotfix=True),
               'href': f'/portal/wow-hotfix-class/{row["id"]}/', 'publish_time': _published(row['created_at'])}


def _instance_reports():
    eligible = WowInstanceChangeReport.objects.filter(status='published', branch__in=PTR_BRANCHES)
    # 分别取两类的最近报告，连续的地下城热修不会挤掉团本，反之亦然。
    selected = [
        ident for channel in ('build', 'hotfix') for category in ('has_dungeon', 'has_raid')
        for ident in eligible.filter(channel=channel, **{category: True})
        .order_by('-published_at', '-pk').values_list('pk', flat=True)[:REPORTS_PER_TYPE]
    ]
    rows = eligible.filter(pk__in=selected).order_by().annotate(build=F('document__coordinate__to_build')).values(
        'id', 'branch', 'channel', 'title', 'build', 'published_at', 'has_dungeon', 'has_raid', 'has_mplus',
    )
    return [
        {'id': row['id'], 'kind': 'instance', 'branch': row['branch'], 'labels': instance_report_labels(row),
         'title': instance_report_title(row['branch'], row['channel'], row['title']),
         'tag': '版本挖掘' if row['channel'] == 'build' else '热修',
         'build_label': row['build'], 'href': f'/portal/wow-instance-change/{row["id"]}/',
         'publish_time': _published(row['published_at'])}
        for row in sorted(rows, key=lambda row: (row['published_at'], row['id']), reverse=True)
    ]


def _source_url(row):
    return f'/portal/article/{row["id"]}/'


def _build_schedule(articles, *, allow_ai, root):
    if not articles:
        return []
    cache_path = root / 'schedule_cache.json'
    cache = _document(cache_path)
    events = {}
    client = None
    bodies = (WowArticle.objects.filter(pk__in=articles)
              .exclude(Q(content__isnull=True) | Q(content=''), Q(content_blocks__isnull=True) | Q(content_blocks=''))
              .order_by('-publish_time', '-id').values_list('id', 'content_blocks', 'content'))
    for pk, blocks, content in bodies.iterator(chunk_size=32):
        text = article_text(blocks, content)
        if not text:
            continue
        article = articles[pk]
        rows = parse_schedule(text, article['publish_time'])
        if not rows and has_schedule_cues(text):
            digest = hashlib.sha256(text.encode()).hexdigest()
            key = f'{pk}:{digest}'
            if key in cache:
                rows = list(_rows(cache, key))
            elif allow_ai:
                if client is None:
                    client = GLMClient(scope='general')
                if client.available:
                    rows = extract_with_ai(client, text, article['publish_time'])
                    cache[key] = rows
                    _write(cache_path, cache)
        for row in rows:
            identity = (row['title'], row['difficulty_label'], row['start_at'], row['end_at'])
            events.setdefault(identity, {**row, 'source_url': _source_url(article)})
    return sorted(events.values(), key=lambda row: row['start_at'])


def read_ptr_spotlight_extras(now=None):
    now = (now if now is not None else timezone.now()).astimezone(CST)
    document = _document(snapshot_root() / 'extras.json')
    notes, reports = [], []
    saved_notes = list(_rows(document, 'dev_notes'))
    saved_reports = list(_rows(document, 'reports')) if 'reports' in document else [
        *saved_notes, *({'kind': 'instance', **row} for row in _rows(document, 'instance_reports')),
    ]
    for row in saved_notes:
        if row.get('kind') == 'bluepost':
            notes.append(row.copy())
    saved_reports.extend(_rows(_document(snapshot_root() / 'trinkets.json'), 'reports'))
    for row in saved_reports:
        kind = row.get('kind')
        branch = row.get('branch')
        if kind in ('skill_diff', 'hotfix') and branch in PTR_BRANCHES:
            reports.append({**row, 'title': class_report_title(branch, row['title'], hotfix=kind == 'hotfix'),
                            'tag': '热修' if kind == 'hotfix' else '版本挖掘', 'labels': [CLASS_REPORT_LABEL]})
        elif kind == 'trinket' and branch in PTR_BRANCHES:
            reports.append({**row, 'tag': '版本挖掘', 'labels': [('trinket', '饰品')]})
        elif kind == 'instance' and (not branch or branch in PTR_BRANCHES):
            reports.append({**row, 'labels': row.get('labels') or [('instance', '副本')]})
    for row in notes + reports:
        try:
            published = datetime.fromisoformat(row.get('publish_time') or '')
        except (ValueError, TypeError):
            row['is_today'] = row['is_new'] = False
            continue
        published = published.astimezone(CST) if published.tzinfo else published.replace(tzinfo=CST)
        row['is_today'] = published.date() == now.date()
        row['is_new'] = timedelta(0) <= now - published <= timedelta(days=3)
    reports.sort(key=lambda row: (row.get('publish_time') or '', row['id']), reverse=True)
    return {'dev_notes': notes[:DEV_NOTES_LIMIT], 'reports': reports,
            'schedule': project_schedule(_rows(document, 'schedule'), now)}


def refresh_ptr_spotlight_extras(*, poll=False, allow_ai=True):
    """后台合并多来源，提交原子快照；公开页面只读已发布结果。"""
    root = snapshot_root()
    with _lock(root / 'publish.lock', blocking=False) as acquired:
        if not acquired:
            return False
        revision = _document(root / 'revision.json')
        checked = _document(root / 'checked.json')
        at = time.time()
        if poll:
            if at - _document(root / 'attempt.json').get('at', 0) < 15:
                return False
            if ((root / 'extras.json').is_file() and checked.get('revision') == revision
                    and checked.get('reports') and (checked.get('allow_ai') or not allow_ai)
                    and at - checked.get('at', 0) < 300):
                return False
        _write(root / 'attempt.json', {'at': at})
        notes, articles = _blueposts(timezone.now())
        schedule = _build_schedule(articles, allow_ai=allow_ai, root=root)
        reports = [*_reports(), *_instance_reports()]
        if revision != _document(root / 'revision.json'):
            return False
        _write(root / 'extras.json', {'dev_notes': notes[:DEV_NOTES_LIMIT], 'schedule': schedule,
                                     'reports': reports})
        _write(root / 'checked.json', {'revision': revision, 'at': at, 'allow_ai': allow_ai, 'reports': True})
        return True


def write_ptr_spotlight_revision():
    try:
        _write(snapshot_root() / 'revision.json', {'revision': uuid.uuid4().hex})
    except OSError:
        logger.exception('测试服专区刷新通知失败，等待周期检查')


def register_ptr_spotlight_extras_signals(*, news_receiver=None):
    def changed(sender, **kwargs):
        transaction.on_commit(write_ptr_spotlight_revision)

    shared = ('WowArticle', 'BlizzardForumCategory', 'BlizzardForumTopic')
    for model in (*shared, 'WowSkillDiffReport', 'WowHotfixReport'):
        receiver = news_receiver if news_receiver and model in shared else changed
        for signal, name in ((post_save, 'save'), (post_delete, 'delete')):
            signal.connect(receiver, sender='botend.' + model, weak=False, dispatch_uid=f'ptr-extras-{name}-{model}')
