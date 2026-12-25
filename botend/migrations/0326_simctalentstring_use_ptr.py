from django.db import migrations, models


def backfill_ptr(apps, schema_editor):
    talents = apps.get_model('botend', 'SimcTalentString').objects.using(schema_editor.connection.alias)
    talents.filter(
        models.Q(system_key__startswith='simc_upstream:ptr:') |
        models.Q(system_key__startswith='wcl_ptr:') |
        models.Q(system_key__startswith='ptr_prepared:'),
        use_ptr=False,
    ).update(use_ptr=True)


class Migration(migrations.Migration):
    dependencies = [('botend', '0325_wcl_combatant_document_pack_storage')]

    operations = [
        migrations.AddField(
            model_name='simctalentstring',
            name='use_ptr',
            field=models.BooleanField(default=False, help_text='是否为 PTR 分支天赋字符串'),
        ),
        migrations.RunPython(backfill_ptr, migrations.RunPython.noop),
    ]
