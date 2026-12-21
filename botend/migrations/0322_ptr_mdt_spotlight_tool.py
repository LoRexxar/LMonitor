"""在首页 12.2 测试服工具板块新增 PTR MDT 路线入口。"""

from django.db import migrations
from django.db.models import Max

URL = '/portal/mythic-planner/?season=midnight-season-3'
TITLE = 'PTR MDT 路线'
DESCRIPTION = '12.2 测试服第三赛季 8 副本路线规划与分享码导入导出'


def add_ptr_mdt_tool(apps, schema_editor):
    db = schema_editor.connection.alias
    spotlight = apps.get_model('botend', 'PtrSpotlightItem').objects.using(db)
    last = spotlight.aggregate(last=Max('position'))['last']
    spotlight.get_or_create(
        kind='tool',
        url=URL,
        defaults=dict(
            title=TITLE,
            description=DESCRIPTION,
            icon='globe',
            position=(last or 0) + 1,
            enabled=True,
        ),
    )


def remove_ptr_mdt_tool(apps, schema_editor):
    db = schema_editor.connection.alias
    apps.get_model('botend', 'PtrSpotlightItem').objects.using(db).filter(
        url=URL, title=TITLE, kind='tool',
    ).delete()


class Migration(migrations.Migration):
    dependencies = [('botend', '0321_ptr_mplus_min_item_level')]
    operations = [migrations.RunPython(add_ptr_mdt_tool, remove_ptr_mdt_tool)]
