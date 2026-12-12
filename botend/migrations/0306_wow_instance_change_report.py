from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botend', '0305_raid_player_gear_index'),
    ]

    operations = [
        migrations.CreateModel(
            name='WowInstanceChangeReport',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('channel', models.CharField(max_length=8)),
                ('source_id', models.PositiveBigIntegerField()),
                ('branch', models.CharField(max_length=32)),
                ('status', models.CharField(default='pending', max_length=16)),
                ('title', models.CharField(default='', max_length=255)),
                ('has_dungeon', models.BooleanField(default=False)),
                ('has_mplus', models.BooleanField(default=False)),
                ('has_raid', models.BooleanField(default=False)),
                ('document', models.JSONField(default=dict)),
                ('search_text', models.TextField(default='')),
                ('error', models.TextField(default='')),
                ('queued_at', models.DateTimeField(auto_now_add=True)),
                ('next_attempt_at', models.DateTimeField(null=True)),
                ('published_at', models.DateTimeField(null=True)),
            ],
            options={
                'indexes': [models.Index(fields=['branch', 'channel', 'status', 'next_attempt_at'], name='wow_instance_work_idx'), models.Index(fields=['-published_at'], name='wow_instance_public_idx')],
                'constraints': [models.UniqueConstraint(fields=('channel', 'source_id'), name='wow_instance_source_unique')],
            },
        ),
    ]
