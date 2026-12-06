from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('botend', '0299_ptr_spotlight'),
    ]

    operations = [
        migrations.AddField(
            model_name='ptrspotlightsettings',
            name='countdown_label',
            field=models.CharField(blank=True, default='', max_length=80),
        ),
        migrations.AddField(
            model_name='ptrspotlightsettings',
            name='countdown_target',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='ptrspotlightsettings',
            name='countdown_done_text',
            field=models.CharField(blank=True, default='', max_length=80),
        ),
    ]
