from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botend', '0322_ptr_mdt_spotlight_tool'),
    ]

    operations = [
        migrations.CreateModel(
            name='WowTrinketChangeReport',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('branch', models.CharField(max_length=32)),
                ('from_build', models.CharField(max_length=64)),
                ('to_build', models.CharField(max_length=64)),
                ('item_level', models.PositiveIntegerField()),
                ('title', models.CharField(max_length=255)),
                ('document', models.JSONField()),
                ('search_text', models.TextField()),
                ('published_at', models.DateTimeField(auto_now_add=True, db_index=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('branch', 'from_build', 'to_build', 'item_level'), name='wow_trinket_interval_level')],
            },
        ),
    ]
