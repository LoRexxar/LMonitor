"""从官方 PTR 开发说明提取职业摘录，不参与客户端差分或 Hotfix 计数。"""

from bs4 import BeautifulSoup
from django.db.models import Q
from django.utils import timezone

from botend.constants.wow import CLASS_CN, CLASS_SPEC_MAP, SPEC_CN
from botend.models import WowArticle
from botend.services.article_content_service import loads_blocks
from botend.services.blizzard_forum import forum_post_identity


def _label(text):
    return ''.join(text.rstrip(':：').split()).casefold()


_CLASS_LABELS = {_label(label): key for key, name in CLASS_CN.items() for label in (key, name)}
_EDITOR_NOTE = ('developer’s notes:', 'developers’ notes:', "developer's notes:", "developers' notes:",
                '开发者说明', '开发者备注', '开发者注')


def _direct_text(row):
    return ' '.join(value for child in row.contents if child.name not in ('ul', 'ol')
                    if (value := (child.get_text(' ', strip=True) if child.name else str(child).strip())))


def _statements(row, specs, context=()):
    label = _direct_text(row)
    lists = row.find_all(['ul', 'ol'], recursive=False)
    if lists:
        if label:
            context = (*context, specs.get(_label(label), label))
        for group in lists:
            for child in group.find_all('li', recursive=False):
                yield from _statements(child, specs, context)
    elif label and not label.casefold().startswith(_EDITOR_NOTE):
        yield ' · '.join((*context, label))


def _class_extracts(raw_blocks):
    groups = {}
    for block in loads_blocks(raw_blocks):
        if block.get('type') != 'html':
            continue
        doc = BeautifulSoup(block.get('html') or '', 'html.parser')
        for heading in doc.find_all(['h2', 'h3']):
            if _label(heading.get_text(' ', strip=True)) not in ('classes', '职业'):
                continue
            container = heading.find_next_sibling()
            if not container or container.name not in ('ul', 'ol'):
                continue
            for row in container.find_all('li', recursive=False):
                key = _CLASS_LABELS.get(_label(_direct_text(row)))
                if not key:
                    continue
                specs = {_label(spec): SPEC_CN[spec] for spec in CLASS_SPEC_MAP[key]}
                statements = [statement for group in row.find_all(['ul', 'ol'], recursive=False)
                              for child in group.find_all('li', recursive=False) for statement in _statements(child, specs)]
                if statements:
                    groups[key] = statements
    return groups


def ptr_class_announcements(since):
    articles = (WowArticle.objects.filter(source='blizzard_tracker', is_active=True, publish_time__gte=since)
                .filter(Q(title__icontains='PTR Development Notes') | Q(title__icontains='PTR Class Tuning'))
                .order_by('-publish_time', '-id')
                .values('id', 'title', 'title_cn', 'url', 'publish_time', 'content_blocks')[:12])
    result = []
    for article in articles:
        try:
            if not forum_post_identity(article['url'])[2]:
                continue
        except ValueError:
            continue
        original = _class_extracts(article['content_blocks'])
        if not original:
            continue
        classes = [{'name': CLASS_CN[key], 'statements': statements[:12]}
                   for key, statements in original.items()]
        result.append({
            'article_id': article['id'], 'title': article['title_cn'] or article['title'],
            'url': f"/portal/article/{article['id']}/", 'source_url': article['url'],
            'date': timezone.localtime(article['publish_time']).date().isoformat(),
            'evidence': 'official_announcement', 'classes': classes,
        })
        if len(result) == 3:
            break
    return result
