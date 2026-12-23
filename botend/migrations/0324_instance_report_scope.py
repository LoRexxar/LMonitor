from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('botend', '0323_wow_trinket_change_report')]

    operations = [
        migrations.AddField(
            model_name='wowinstancechangereport', name='scope',
            field=models.CharField(max_length=8, default='', db_default='', blank=True),
        ),
        migrations.AddConstraint(
            model_name='wowinstancechangereport',
            constraint=models.UniqueConstraint(
                fields=('channel', 'source_id', 'scope'), name='wow_instance_scope_unique',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='wowinstancechangereport', name='wow_instance_source_unique',
        ),
    ]
