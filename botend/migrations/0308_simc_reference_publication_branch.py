from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('botend', '0307_wow_article_presentation')]
    operations = [
        migrations.AddField('simcreferencepublication', 'use_ptr', models.BooleanField(default=False)),
        migrations.AddConstraint('simcreferencepublication', models.UniqueConstraint(
            fields=['spec_key', 'use_ptr'], name='simc_ref_pub_spec_branch_uniq')),
        migrations.AlterField('simcreferencepublication', 'spec_key', models.CharField(max_length=100)),
    ]
