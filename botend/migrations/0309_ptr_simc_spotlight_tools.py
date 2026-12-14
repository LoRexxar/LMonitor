from django.db import migrations
from django.db.models import Max


TOOLS = (
    ('PTR 专精模拟资料', '12.2 测试服 33 专精天赋、380 装备与择优 APL 配置',
     '/portal/simc-reference/?branch=ptr', 'tools', True),
    ('PTR 模拟排行榜', '12.2 测试服全专精单体与五目标 SimC 实测 DPS 排名',
     '/portal/simc-reference/rankings/?branch=ptr', 'chart', True),
    ('PTR 12.2 饰品模拟', '12.2 测试服全专精最优配置 S3 团本与大秘境饰品收益',
     '/portal/simc-benchmarks/ptr-12-2-trinket-benchmark/', 'chart', False),
)


def add_ptr_simc_tools(apps, schema_editor):
    items = apps.get_model('botend', 'PtrSpotlightItem').objects.using(schema_editor.connection.alias)
    last = items.aggregate(last=Max('position'))['last']
    position = last + 1 if last is not None else 0
    for title, description, url, icon, enabled in TOOLS:
        if not items.filter(url=url).exists():
            items.create(kind='tool', title=title, description=description, url=url,
                         icon=icon, position=position, enabled=enabled)
            position += 1


class Migration(migrations.Migration):
    dependencies = [('botend', '0308_simc_reference_publication_branch')]
    operations = [migrations.RunPython(add_ptr_simc_tools, migrations.RunPython.noop)]
