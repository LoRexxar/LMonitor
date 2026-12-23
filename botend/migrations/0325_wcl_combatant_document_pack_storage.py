from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('botend', '0324_instance_report_scope')]

    operations = [
        migrations.AddField(
            model_name='wclcombatantdocument', name='storage_pack',
            field=models.CharField(blank=True, db_default='', default='', max_length=64),
        ),
        migrations.AddField(
            model_name='wclcombatantdocument', name='storage_offset',
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='wclcombatantdocument', name='storage_length',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
