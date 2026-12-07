from django.db import migrations
from django.db.models import Max


TOOLS = (
    ('PTR 大秘境 DPS 榜单', '12.2 测试服 15+ 限时 Top-20 跨副本排名', '/portal/ptr/mplus/dps-rankings/', 'chart'),
    ('PTR 全职业数据', '测试服各专精天赋、属性、装备与日志样本', '/portal/ptr/specs/', 'tools'),
)


def add_ptr_mplus_tools(apps, schema_editor):
    items = apps.get_model('botend', 'PtrSpotlightItem').objects.using(schema_editor.connection.alias)
    position = items.aggregate(last=Max('position'))['last']
    position = position + 1 if position is not None else 0
    for title, description, url, icon in TOOLS:
        if not items.filter(kind='tool', url=url).exists():
            items.create(kind='tool', title=title, description=description, url=url,
                         icon=icon, position=position, enabled=True)
            position += 1


class Migration(migrations.Migration):
    dependencies = [('botend', '0301_ptr_mplus_stats')]

    operations = [migrations.RunPython(add_ptr_mplus_tools, migrations.RunPython.noop)]
