import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botend', '0326_simctalentstring_use_ptr'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ReferenceScheme',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=100)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('author', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('config', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='botend.simcreferencesimulationconfig')),
            ],
        ),
        migrations.CreateModel(
            name='SchemeScene',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('generation', models.PositiveIntegerField(default=0)),
                ('current', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, to='botend.simcreferencesimulation')),
                ('scene', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='botend.simcreferencesimulationscenario')),
                ('scheme', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='slots', to='botend.referencescheme')),
            ],
        ),
        migrations.CreateModel(
            name='SchemeTrial',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('generation', models.PositiveIntegerField()),
                ('request_key', models.CharField(max_length=64, unique=True)),
                ('input_hash', models.CharField(max_length=64)),
                ('imported', models.BooleanField(default=False)),
                ('published', models.BooleanField(default=False)),
                ('declined', models.BooleanField(default=False)),
                ('receipt', models.JSONField(default=dict)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('baseline', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='botend.simcreferencesimulation')),
                ('result', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='scheme_trial', to='botend.simcreferencesimulation')),
            ],
        ),
        migrations.CreateModel(
            name='SchemeEvent',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(max_length=24)),
                ('reason', models.CharField(max_length=300)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('previous', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='botend.simcreferencesimulation')),
                ('slot', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='events', to='botend.schemescene')),
                ('trial', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to='botend.schemetrial')),
            ],
        ),
        migrations.CreateModel(
            name='SchemeVersion',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('number', models.PositiveIntegerField()),
                ('fingerprint', models.CharField(max_length=64)),
                ('note', models.CharField(max_length=300)),
                ('content', models.TextField()),
                ('inputs', models.JSONField()),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('author', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('parent', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to='botend.schemeversion')),
                ('slot', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='versions', to='botend.schemescene')),
                ('source_apl', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='botend.simcapl')),
            ],
        ),
        migrations.AddField(
            model_name='schemetrial',
            name='version',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='trials', to='botend.schemeversion'),
        ),
        migrations.AddConstraint(
            model_name='schemescene',
            constraint=models.UniqueConstraint(fields=('scheme', 'scene'), name='scheme_scene_once'),
        ),
        migrations.AddConstraint(
            model_name='schemeversion',
            constraint=models.UniqueConstraint(fields=('slot', 'number'), name='scheme_version_no'),
        ),
        migrations.AddConstraint(
            model_name='schemeversion',
            constraint=models.UniqueConstraint(fields=('slot', 'fingerprint'), name='scheme_version_input'),
        ),
    ]
