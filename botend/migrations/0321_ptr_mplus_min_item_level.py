from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botend', '0320_ptr_mplus_uncapped_decay'),
    ]

    operations = [
        migrations.AddField(
            model_name='ptrmplusconfig',
            name='min_item_level',
            field=models.IntegerField(blank=True, default=380, null=True),
        ),
    ]
