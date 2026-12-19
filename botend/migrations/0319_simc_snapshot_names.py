from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('botend', '0318_scene_selection')]

    operations = [
        migrations.AddField(
            model_name=model, name='snapshot_name',
            field=models.CharField(max_length=200, null=True, editable=False, help_text='改名前用于模拟快照的名称'),
        )
        for model in ('simcprofile', 'simctalentstring', 'simcapl')
    ]
