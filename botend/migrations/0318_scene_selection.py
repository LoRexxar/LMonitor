from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('botend', '0317_healer_hps_stats'),
    ]

    operations = [
        migrations.AddField(
            model_name='simcagent', name='scene_digest',
            field=models.CharField(blank=True, default='', editable=False, max_length=64),
        ),
        migrations.CreateModel(
            name='SimcSceneBatch',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=64, unique=True)),
                ('name', models.CharField(db_index=True, max_length=80)),
                ('coordinate', models.JSONField()),
                ('plan', models.JSONField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.AddField(
            model_name='simcreferencerankingentry', name='recommended_agent',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to='botend.simcagent'),
        ),
        migrations.AddField(
            model_name='simcreferencerankingentry', name='recommended_backend',
            field=models.CharField(blank=True, default='', max_length=128),
        ),
        migrations.AddField(
            model_name='simcreferencerankingentry', name='recommended_sha256',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='simcreferencerankingentry', name='recommended_revision',
            field=models.CharField(blank=True, default='', max_length=40),
        ),
        migrations.AddField(
            model_name='simcreferencerankingentry', name='recommended_build',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
        migrations.AddField(
            model_name='simcreferencesimulation',
            name='selection',
            field=models.JSONField(blank=True, help_text='场景择优阶段、运行版本与发布依据', null=True),
        ),
    ]
