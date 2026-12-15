"""为 PTR 怪物数据库添加独立站内入口。"""

from django.db import migrations
from django.db.models import Max

URL = '/portal/ptr/mplus/monsters/'
TITLE = 'PTR 大秘境怪物数据库'
DESCRIPTION = '查看测试服副本地图、敌方技能和公开战斗记录'


def add_navigation(apps, schema_editor):
    db = schema_editor.connection.alias
    group = apps.get_model('botend', 'PortalNavigationGroup').objects.using(db).get(key='mythic')
    items = apps.get_model('botend', 'PortalNavigationItem').objects.using(db)
    items.get_or_create(group=group, url=URL, defaults=dict(
        name=TITLE, desc=DESCRIPTION, icon_key='globe', badge='PTR', sort_order=25,
    ))
    spotlight = apps.get_model('botend', 'PtrSpotlightItem').objects.using(db)
    last = spotlight.aggregate(last=Max('position'))['last']
    spotlight.get_or_create(kind='tool', url=URL, defaults=dict(
        title=TITLE, description=DESCRIPTION, icon='tools', position=(last or 0) + 1, enabled=True,
    ))


def remove_navigation(apps, schema_editor):
    db = schema_editor.connection.alias
    apps.get_model('botend', 'PortalNavigationItem').objects.using(db).filter(url=URL, name=TITLE).delete()
    apps.get_model('botend', 'PtrSpotlightItem').objects.using(db).filter(url=URL, title=TITLE, kind='tool').delete()


class Migration(migrations.Migration):
    dependencies = [('botend', '0310_ptr_mplus_atlas')]
    operations = [migrations.RunPython(add_navigation, remove_navigation)]
