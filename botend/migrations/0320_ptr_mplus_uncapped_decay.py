from django.db import migrations, models


def clear_default_decay_cap(apps, schema_editor):
    PtrMplusConfig = apps.get_model('botend', 'PtrMplusConfig')
    PtrMplusConfig.objects.filter(pk=1, decay_cap_days=7).update(decay_cap_days=None)


def restore_default_decay_cap(apps, schema_editor):
    PtrMplusConfig = apps.get_model('botend', 'PtrMplusConfig')
    PtrMplusConfig.objects.filter(pk=1, decay_cap_days__isnull=True).update(decay_cap_days=7)


class Migration(migrations.Migration):

    dependencies = [
        ('botend', '0319_simc_snapshot_names'),
    ]

    operations = [
        migrations.AlterField(
            model_name='ptrmplusconfig',
            name='decay_cap_days',
            field=models.IntegerField(blank=True, default=None, null=True),
        ),
        migrations.RunPython(clear_default_decay_cap, restore_default_decay_cap),
    ]
