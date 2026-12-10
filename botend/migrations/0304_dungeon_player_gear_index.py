from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('botend', '0303_simc_skill_damage_data_branch')]

    operations = [
        migrations.AddIndex(
            model_name='specdungeonranking',
            index=models.Index(fields=['character_name', 'class_name', 'spec_name'], name='idx_dungeon_player_gear'),
        ),
    ]
