"""报告页面共用的标题投影，保留已发布制品的原始标题。"""
import re


SERVERS = {'wow': '正式服', 'wowt': 'PTR', 'wowxptr': 'PTR X', 'wow_ptr': 'PTR', 'wow_beta': 'Beta'}
PTR_BRANCHES = ('wowt', 'wowxptr', 'wow_ptr')
CLASS_REPORT_LABEL = ('class', '职业')
CLASS_TITLE_SOURCE_LENGTH = 300
_COORDINATE = r'\d+(?:\.\d+){2,3}'
_BUILD_SCOPE = rf'(?:{_COORDINATE}|构建\s+\d+)'
_PREFIX = re.compile(r'^(?:Retail|正式服|PTR\s*X?|Beta|wowxptr|wowt|wow_beta|wow)\s*(?:[（(](?:正式服|测试服|wowt)[）)])?', re.I)
_COUNTS = re.compile(
    rf'[（(]\s*(?:关联\s*\d+|\d+\s*(?:项|职业|条|个技能)|push\b|[\w-]+\s+{_COORDINATE}|{_COORDINATE})[^（）()]*[）)]', re.I,
)
_HOTFIX_FULL_REPORT = re.compile(r'(?:Hotfix\s+)?全量(?:更新|报告)', re.I)
_HOTFIX_SKILL_SUMMARY = re.compile(r'(.+?)\s*技能(?:基表对照|留档对照|配置|调整)(?:[（(][^（）()]*[）)])?')


def _subject(title):
    title = _COUNTS.sub('', (title or '').strip())
    title = _PREFIX.sub('', title, count=1).strip(' ：:·')
    title = re.sub(rf'^{_BUILD_SCOPE}(?:\s*(?:/|→)\s*{_BUILD_SCOPE})*\s*', '', title).strip(' ：:·')
    title = re.sub(r'^Hotfix 单构建更新\s*[：:]\s*', '热修：', title, flags=re.I)
    title = re.sub(r'\s+push\s+\d+\s*[→-]\s*\d+\s*$', '', title, flags=re.I)
    title = re.sub(r'(等)\s*\d+\s*(职业|座副本)', r'\1\2', title).replace('等座副本', '等副本')
    return re.sub(r'(等职业)\s+', r'\1', title).strip(' ：:·')


def class_report_title(branch, source_title, *, hotfix=False):
    if hotfix:
        subject = _subject(source_title)
        if _HOTFIX_FULL_REPORT.search(subject):
            subject = ''
        else:
            subject = re.sub(r'^热修\s*[：:]\s*', '', subject)
            match = _HOTFIX_SKILL_SUMMARY.fullmatch(subject)
            if match:
                subject = f'{match[1]}技能热修'
    else:
        lines = (source_title or '')[:CLASS_TITLE_SOURCE_LENGTH].splitlines()
        source_title = next((line.strip().lstrip('#').strip() for line in lines if line.strip().startswith('#')),
                            lines[0] if len(lines) == 1 else '')
        subject = _subject(source_title)
    if not subject or subject[0].isdecimal() or '职业技能变更报告' in subject:
        subject = '职业热修' if hotfix else '职业技能更新'
    subject = subject.splitlines()[0]
    return f'{SERVERS.get(branch, branch)} · {subject}'


def instance_report_title(branch, channel, source_title):
    subject = re.sub(r'^(?:版本更新|热修)\s*·\s*', '', _subject(source_title))
    mode = '热修' if channel == 'hotfix' else '改动'
    return f'{SERVERS.get(branch, branch)} · {(subject or "副本与团本")}{mode}'


def instance_report_labels(row):
    labels = (('dungeon', '地下城'), ('raid', '团队副本'), ('mplus', '大秘境'))
    return [label for label in labels if row[f'has_{label[0]}']]
