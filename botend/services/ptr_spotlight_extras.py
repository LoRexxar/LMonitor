"""测试服开发笔记与日程的独立只读快照。"""
from datetime import timedelta
import hashlib
import logging
from pathlib import Path
import time
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Substr
from django.db.models.signals import post_delete, post_save
from django.utils import timezone

from botend.models import WowArticle, WowHotfixReport, WowSkillDiffReport
from botend.services.home_ptr_news import forum_post_identity, is_ptr_dev_notes_bluepost, is_ptr_official_bluepost
from botend.services.ptr_testing_schedule import (
    CST, SCHEDULE_TITLE, article_text, extract_with_ai, has_schedule_cues, parse_schedule, project_schedule,
)
from botend.services.simc_benchmark_result_snapshot import _load, _lock, _write
from core.glm import GLMClient

logger = logging.getLogger(__name__)
DEV_NOTES_LIMIT = 6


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


def skilldiff_title(markdown, classes, spells):
    for line in (markdown or '').splitlines():
        line = line.strip()
        if line.startswith('#'):
            title = line.lstrip('#').strip()
            if title and '职业技能变更报告' not in title:
                return title
            break
    if classes and spells:
        return f'职业技能更新（{classes}职业{spells}项）'
    return f'职业技能更新（{spells}项）' if spells else '职业技能更新'


def _build_label(branch, build):
    label = {'wowxptr': 'PTR', 'wowt': 'PTR', 'wow_ptr': 'PTR', 'wow_beta': 'Beta'}.get(branch, branch)
    return f'{label} {build}'.strip()


def _blueposts(now):
    fields = ('id', 'source', 'category', 'title', 'title_cn', 'url', 'publish_time',
              'blizzard_topic__category__game_version', 'blizzard_topic__category__name')
    rows = (WowArticle.objects.filter(is_active=True, publish_time__isnull=False)
            .filter(Q(source='blizzard_tracker') | Q(category='bluepost'))
            .order_by('-publish_time', '-id').values(*fields))
    cutoff = now-timedelta(days=45)
    notes, schedules, seen = [], {}, set()
    for row in rows.iterator(chunk_size=256):
        published = row['publish_time']
        if published < cutoff and len(notes) >= DEV_NOTES_LIMIT:
            break
        row['game_version'] = row['blizzard_topic__category__game_version']
        if not is_ptr_official_bluepost(row):
            continue
        if published >= cutoff and any(SCHEDULE_TITLE.search(row[key] or '') for key in ('title', 'title_cn')):
            schedules[row['id']] = row
        if len(notes) < DEV_NOTES_LIMIT and is_ptr_dev_notes_bluepost(row):
            identity = forum_post_identity(row)
            if identity in seen:
                continue
            seen.add(identity)
            notes.append({'id': row['id'], 'kind': 'bluepost', 'tag': '开发笔记',
                          'title': row['title_cn'] or row['title'], 'source': 'blizzard_tracker',
                          'source_label': '暴雪蓝贴', 'href': f'/portal/article/{row["id"]}/',
                          'publish_time': _published(published)})
    return notes, schedules


def _reports():
    diffs = (WowSkillDiffReport.objects.exclude(branch__in=('', 'wow'))
             .filter(class_count__gt=0, spell_count__gt=0).exclude(content_md='', content_html_path='')
             .annotate(heading=Substr('content_md', 1, 300)).order_by('-created_at', '-id')
             .values('id', 'branch', 'to_build', 'display_to_build', 'class_count', 'spell_count',
                     'heading', 'created_at')[:DEV_NOTES_LIMIT])
    for row in diffs:
        yield {'id': row['id'], 'kind': 'skill_diff', 'tag': '改动挖掘', 'branch': row['branch'],
               'build_label': _build_label(row['branch'], row['display_to_build'] or row['to_build']),
               'title': skilldiff_title(row['heading'], row['class_count'], row['spell_count']),
               'href': f'/portal/wow-skill-diff/{row["id"]}/', 'publish_time': _published(row['created_at'])}
    hotfixes = (WowHotfixReport.objects.exclude(branch__in=('', 'wow'))
                .filter(collection_complete=True, class_class_count__gt=0, class_spell_count__gt=0)
                .exclude(class_content_html_path='').order_by('-created_at', '-id')
                .values('id', 'branch', 'build_str', 'build_num', 'class_class_count', 'class_spell_count',
                        'summary_title', 'created_at')[:DEV_NOTES_LIMIT])
    for row in hotfixes:
        yield {'id': row['id'], 'kind': 'hotfix', 'tag': '热修挖掘', 'branch': row['branch'],
               'build_label': _build_label(row['branch'], row['build_str'] or row['build_num']),
               'title': row['summary_title'].strip() or
                        f'职业热修（{row["class_class_count"]}职业{row["class_spell_count"]}项）',
               'href': f'/portal/wow-hotfix-class/{row["id"]}/', 'publish_time': _published(row['created_at'])}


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
    today = now.date().isoformat()
    notes = [{**row, 'is_today': (row.get('publish_time') or '')[:10] == today}
             for row in _rows(document, 'dev_notes')][:DEV_NOTES_LIMIT]
    return {'dev_notes': notes, 'schedule': project_schedule(_rows(document, 'schedule'), now)}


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
                    and (checked.get('allow_ai') or not allow_ai) and at - checked.get('at', 0) < 300):
                return False
        _write(root / 'attempt.json', {'at': at})
        notes, articles = _blueposts(timezone.now())
        notes.extend(_reports())
        notes.sort(key=lambda row: (row['publish_time'], row['id']), reverse=True)
        schedule = _build_schedule(articles, allow_ai=allow_ai, root=root)
        if revision != _document(root / 'revision.json'):
            return False
        _write(root / 'extras.json', {'dev_notes': notes[:DEV_NOTES_LIMIT], 'schedule': schedule})
        _write(root / 'checked.json', {'revision': revision, 'at': at, 'allow_ai': allow_ai})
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
