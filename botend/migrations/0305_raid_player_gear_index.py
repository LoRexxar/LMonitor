from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('botend', '0304_dungeon_player_gear_index')]

    operations = [
        migrations.AddIndex(
            model_name='specraidranking',
            index=models.Index(fields=['character_name', 'class_name', 'spec_name'], name='idx_raid_player_gear'),
        ),
    ]
