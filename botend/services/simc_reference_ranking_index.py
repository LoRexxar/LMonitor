"""Write-maintained, disposable ranking index. Never called by a GET.

Bulk/QuerySet resource writes bypass signals: callers must refresh_configs(ids).
QuerySet completion writes must call sync_result(id) in the completing transaction.
Lock order is config -> central settings -> reference results -> ranking entries.
"""
import math

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.signals import pre_save, post_save, pre_delete, post_delete, m2m_changed
from django.utils import timezone

from botend.models import (
    SimcApl, SimcBackendBinary, SimcContentTemplate, SimcProfile, SimcTalentString,
    SimcReferencePublication, SimcReferenceRankingEntry as Entry,
    SimcReferenceSimulation as Result, SimcReferenceSimulationConfig as Config,
    SimcReferenceSimulationSettings as Settings, SimcReferenceSimulationScenario as Scenario,
)
from botend.services import simc_reference_simulations as source
from botend.services.simc_task_service import _compute_content_hash
from botend.services.simc_player_config import canonical_simc_profile_identity


def comparison_key(config, params):
    """Comparable full conditions, without binary/build/Git identity."""
    return _compute_content_hash({'params': params, 'use_ptr': config.use_ptr,
                                 'backend': [config.backend_id], 'template': config.template.content})


def _locked_config(config_id):
    config = Config.objects.select_for_update().get(pk=config_id)
    config.settings = Settings.objects.select_for_update().get(pk=config.settings_id)
    return config


def _scenes(config):
    grouped = {}
    for scene in source.active_scenarios(config):
        try:
            key = _compute_content_hash(source.scenario_simulation_params(scene))
        except ValueError:
            continue
        grouped.setdefault(key, []).append(scene)
    return {key: rows[0] for key, rows in grouped.items() if len(rows) == 1}


def _published(config):
    publication = SimcReferencePublication.objects.filter(spec_key=config.spec_key, use_ptr=config.use_ptr, is_published=True).first()
    return {kind: set(getattr(publication, kind).values_list('pk', flat=True)) if publication else set()
            for kind in ('profiles', 'talents', 'apls')}


def _validate(row, config, scenes, published, cache):
    from .simc_5ed import seal
    trial = getattr(row, 'scheme_trial', None)
    if (not trial or not trial.published or trial.version.slot.scheme.config_id != config.pk
            or trial.version.slot.scene_id != row.scenario_id or not row.task_id or not row.talent_id
            or trial.receipt.get('seal') != seal(row)):
        return None
    values = _authorized_values(row, config, scenes, published, cache)
    if values:
        values['is_current'] = trial.version.slot.current_id == row.pk
    return values


def _authorized_values(row, config, scenes, published, cache):
    if (row.status != 'completed' or not isinstance(row.dps, (int, float)) or isinstance(row.dps, bool)
            or not math.isfinite(row.dps) or row.dps <= 0 or not isinstance(row.snapshot, dict)
            or not all((row.profile_id, row.talent_id, row.apl_id))):
        return None
    from .simc_scheme_publication import KEY, projection
    managed = (row.selection or {}).get('batch') == KEY
    if row.selection and not (managed or row.selection.get('winner') or row.selection.get('legacy')):
        return None
    params = row.snapshot.get('simulation_params')
    if not isinstance(params, dict):
        return None
    scene = scenes.get(_compute_content_hash(params))
    if not scene or (row.scenario_id is not None and row.scenario_id != scene.pk):
        return None
    controlled = retired = False
    replacement = None
    if managed:
        checked = projection(row)
        if not checked:
            return None
    elif config.use_ptr:
        from botend.services import simc_5ed
        if 'publication5ed' not in cache:
            cache['publication5ed'] = simc_5ed.publication()
        ids = cache['publication5ed'].get('ids', {})
        if str(row.pk) in ids:
            return None
        controlled = row.pk in ids.values()
        from . import simc_warlock9
        if row.pk in simc_warlock9.SLOTS or (row.selection or {}).get('batch') == simc_warlock9.KEY:
            if 'warlock9' not in cache:
                cache['warlock9'] = simc_warlock9.published().get('rows', {})
            replacements = cache['warlock9']
            if str(row.pk) in replacements:
                return None
            if (row.selection or {}).get('batch') == simc_warlock9.KEY:
                warlock = replacements.get(str(row.selection['source']['original']))
                if not warlock or warlock['id'] != row.pk or warlock['signature'] != row.signature:
                    return None
                controlled = True
        from . import simc_single_apl as single
        if 'single' not in cache:
            cache['single'] = [(item, i > 0) for chain in single.chains() for i, item in enumerate(chain)]
        for item, historical in cache['single']:
            if not single.slot(item, row):
                continue
            if row.apl_id == item['original_apl']:
                if row.pk != item['old'] or simc_5ed.seal(row) != item['original_seal']:
                    return None
                retired = True
            if row.pk == item['new']:
                controlled, replacement, retired = True, item, historical
        if simc_5ed.is_reference(row.selection) and not controlled:
            return None
        from botend.services.simc_release_71601 import previous_engine
        if previous_engine(row, scene, cache):
            return None
    slot = (row.profile_id, row.talent_id, row.apl_id, scene.pk, controlled)
    if slot not in cache:
        try:
            if managed:
                frozen = checked
            elif replacement:
                frozen = single.replacement_snapshot(replacement, row, config, scene, published)
            else:
                frozen = source.snapshot(config, row.profile, row.talent, row.apl, scene,
                    published_resources=published, profile_hashes=cache.setdefault('profile_hashes', {}))
            if controlled and not replacement:
                simc_5ed.project_apl(frozen, row.apl, row.talent)
            class_key, _ = canonical_simc_profile_identity(row.profile.spec, row.profile.class_name)
            cache[slot] = (_compute_content_hash(frozen), class_key, comparison_key(config, params))
        except (ValueError, TypeError, KeyError):
            cache[slot] = None
    current = cache[slot]
    if not current or current[0] != _compute_content_hash(source.normalized_snapshot(row.snapshot)):
        return None
    signature, class_key, cohort = current
    title_key = ('talent_title', row.talent_id)
    if title_key not in cache:
        from botend.services.simc_talent_titles import talent_display_name
        cache[title_key] = talent_display_name(row.talent)
    identity = row.selection['identity'] if managed or row.selection and row.selection.get('winner') else {}
    return dict(config_id=config.pk, profile_id=row.profile_id, talent_id=row.talent_id, apl_id=row.apl_id,
                recommended_agent_id=identity.get('agent'), recommended_backend=identity.get('backend', ''),
                recommended_sha256=identity.get('sha256', ''),
                recommended_revision=identity.get('revision', ''), recommended_build=identity.get('build', ''),
                scenario_id=scene.pk, result_id=row.pk, class_key=class_key, spec_key=config.spec_key,
                talent_display_name=cache[title_key],
                input_signature=signature, comparison_key=cohort, is_current=not retired)


def _store(values, existing=None, *, protect_latest=False):
    slot = {key: values[key] for key in ('config_id', 'profile_id', 'talent_id', 'apl_id', 'scenario_id')}
    if existing is None:
        existing = Entry.objects.select_for_update().filter(**slot).first()
    if not existing:
        Entry.objects.create(**values)
        return True
    # 同一有效输入已发布正式优胜，常规重跑保留在历史中，不能隐式替换发布决策。
    if (protect_latest and existing.is_current and existing.recommended_revision
            and not values['recommended_revision'] and existing.result_id != values['result_id']
            and existing.input_signature == values['input_signature']):
        return False
    if (protect_latest and existing.result_id > values['result_id']
            and existing.input_signature == values['input_signature']):
        return False
    changed = {key: value for key, value in values.items() if getattr(existing, key) != value}
    if not changed:
        return False
    Entry.objects.filter(pk=existing.pk).update(**changed, updated_at=timezone.now())
    return True


def sync_result(result_id):
    """Validate this result alone. Failed/pending reruns never replace success."""
    config_id = Result.objects.filter(pk=result_id).values_list('config_id', flat=True).first()
    if config_id is None:
        return False
    with transaction.atomic():
        config = _locked_config(config_id)
        row = Result.objects.select_for_update().get(pk=result_id)
        values = _validate(row, config, _scenes(config), _published(config), {})
        if values is None:
            Entry.objects.filter(result_id=result_id, is_current=True).update(is_current=False, updated_at=timezone.now())
            return False
        return _store(values, protect_latest=True)


def _titles(rows):
    from botend.services.simc_talent_titles import apply_talent_display_names
    talents = {row.talent_id: row.talent for row in rows if row.talent_id}
    return {('talent_title', t.pk): t.display_name for t in apply_talent_display_names(list(talents.values()))}


def _published_rows(rows):
    # 旧授权根保留只读索引，非方案结果和未采用试跑永不参与重建。
    return rows.filter(scheme_trial__published=True).select_related(
        'scheme_trial__version__slot__scheme', 'talent', 'task', 'profile', 'apl')


def refresh_configs(config_ids=None):
    """按已采用试跑重建当前成绩和历史授权根，禁止用最新完成时间决定当前版。"""
    configs = Config.objects.order_by('pk')
    if config_ids is not None:
        configs = configs.filter(pk__in=config_ids)
    stats = {'configs': 0, 'changed': 0, 'invalidated': 0}
    for config_id in configs.values_list('pk', flat=True).iterator(chunk_size=100):
        with transaction.atomic():
            config = _locked_config(config_id)
            scenes, published, cache, selected = _scenes(config), _published(config), {}, {}
            # Serialize references before entries; only successful history is relevant.
            rows = Result.objects.select_for_update().filter(config_id=config_id, status='completed', dps__gt=0).order_by('-pk')
            rows = list(_published_rows(rows))
            cache.update(_titles(rows))
            for row in rows:
                row.config = config
                values = _validate(row, config, scenes, published, cache)
                if values is not None:
                    slot = tuple(values[k] for k in ('profile_id', 'talent_id', 'apl_id', 'scenario_id'))
                    if slot not in selected or values['is_current']:
                        selected[slot] = values
            existing = { (e.profile_id, e.talent_id, e.apl_id, e.scenario_id): e
                         for e in Entry.objects.select_for_update().filter(config_id=config_id) }
            for slot, values in selected.items():
                stats['changed'] += int(_store(values, existing.get(slot)))
            obsolete = [entry.pk for slot, entry in existing.items() if slot not in selected and entry.is_current]
            if obsolete:
                stats['invalidated'] += Entry.objects.filter(pk__in=obsolete).update(is_current=False, updated_at=timezone.now())
            stats['configs'] += 1
    return stats


def refresh_talent_titles(*, talent_ids=None, config_ids=None):
    """只更新展示名称；按天赋去重并分批读取，不扫描模拟历史或改变排名有效性。"""
    from botend.services.simc_talent_titles import apply_talent_display_names
    entries = Entry.objects.all()
    if talent_ids is not None:
        entries = entries.filter(talent_id__in=talent_ids)
    if config_ids is not None:
        entries = entries.filter(config_id__in=config_ids)
    resources = SimcTalentString.objects.filter(pk__in=entries.values('talent_id')).only(
        'id', 'name', 'spec', 'talent', 'system_key', 'hero_talent_names',
    ).order_by('pk')
    changed, batch = 0, []

    def update(rows):
        count = 0
        apply_talent_display_names(rows)
        for row in rows:
            count += entries.filter(talent_id=row.pk).exclude(talent_display_name=row.display_name).update(
                talent_display_name=row.display_name, updated_at=timezone.now())
        return count

    for resource in resources.iterator(chunk_size=200):
        batch.append(resource)
        if len(batch) == 200:
            changed += update(batch)
            batch = []
    if batch:
        changed += update(batch)
    return changed


def _guide_titles_changed(sender, instance, raw=False, update_fields=None, **kwargs):
    """攻略正文或来源变更后刷新派生标题，不重新模拟或重建有效性索引。"""
    if raw or (update_fields is not None and not set(update_fields) & {
        'source_markdown', 'content_markdown', 'source_url', 'guide_type', 'spec_id',
    }):
        return
    request_guide_talent_titles_refresh(instance.pk)


def request_guide_talent_titles_refresh(guide_id):
    """兼容模型保存和攻略编辑器的乐观锁批量更新，提交成功后才刷新。"""

    def refresh():
        ids = SimcTalentString.objects.filter(
            Q(system_key__startswith=f'guide:icy-veins:{guide_id}:') |
            Q(system_key__startswith=f'guide:maxroll:{guide_id}:')
        ).values_list('pk', flat=True)
        refresh_talent_titles(talent_ids=ids)

    transaction.on_commit(refresh)


def _affected(instance):
    if isinstance(instance, Config):
        return Config.objects.filter(pk=instance.pk)
    if isinstance(instance, Settings):
        return Config.objects.filter(settings_id=instance.pk)
    if isinstance(instance, Scenario):
        return Config.objects.filter(settings_id=instance.settings_id)
    if isinstance(instance, SimcReferencePublication):
        return Config.objects.filter(spec_key=instance.spec_key, use_ptr=instance.use_ptr)
    if isinstance(instance, SimcContentTemplate):
        return Config.objects.filter(settings__template_id=instance.pk)
    if isinstance(instance, SimcBackendBinary):
        return Config.objects.filter(settings__backend_id=instance.pk)
    field = {SimcProfile: 'profile', SimcTalentString: 'talent', SimcApl: 'apl'}[type(instance)]
    publications = SimcReferencePublication.objects.filter(
        spec_key=OuterRef('spec_key'), use_ptr=OuterRef('use_ptr'), **{field + 's': instance.pk})
    return Config.objects.filter(Exists(publications) | Q(**{'simulations__' + field + '_id': instance.pk})).distinct()


def _ids(instance):
    return set(_affected(instance).values_list('pk', flat=True))


def invalidate_configs(config_ids):
    """Bulk-write hook: invalidate now, refresh frozen targets after commit.

    Call inside the resource mutation transaction. Empty input performs no SQL
    and schedules no callback. IDs are captured eagerly, not as a lazy QuerySet.
    """
    ids = tuple(sorted(set(config_ids)))
    # Invalidate in the write transaction; rebuild from authoritative inputs only
    # after commit. Rollbacks also roll back invalidation and discard the callback.
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        Entry.objects.filter(config_id__in=batch, is_current=True).update(is_current=False, updated_at=timezone.now())
        transaction.on_commit(lambda batch=batch: refresh_configs(batch))


def _before(sender, instance, raw=False, **kwargs):
    if raw or not instance.pk:
        return
    previous = sender.objects.filter(pk=instance.pk).first()
    instance._ranking_previous_configs = _ids(previous) if previous else set()
    if sender is SimcBackendBinary:
        instance._ranking_previous_active = previous.is_active if previous else None


def _changed(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw:
        return
    if update_fields is not None and set(update_fields) <= {'updated_at', 'last_used_at'}:
        return
    # SimC maintenance metadata never makes a current ranking stale, including
    # ordinary save() calls with no explicit update_fields.
    if sender is SimcBackendBinary:
        if update_fields is not None and 'is_active' not in update_fields:
            return
        if getattr(instance, '_ranking_previous_active', None) == instance.is_active:
            return
    # 已授权资源即使尚无成绩，也会出现在公开目录。
    field = {SimcProfile: 'profiles', SimcTalentString: 'talents', SimcApl: 'apls'}.get(sender)
    if field:
        SimcReferencePublication.objects.filter(**{field: instance.pk}).update(updated_at=timezone.now())
    invalidate_configs(_ids(instance) | getattr(instance, '_ranking_previous_configs', set()))


def _deleted(sender, instance, **kwargs):
    invalidate_configs(getattr(instance, '_ranking_previous_configs', set()))


def _result_changed(sender, instance, raw=False, **kwargs):
    if not raw:
        transaction.on_commit(lambda pk=instance.pk: sync_result(pk))


def _publication_m2m(sender, instance, action, reverse, model, pk_set, **kwargs):
    if action.startswith('pre_'):
        if reverse:
            ids = _ids(instance)
            # pre_add does not yet appear in the reverse relation.
            if pk_set:
                specs = SimcReferencePublication.objects.filter(pk__in=pk_set, spec_key=OuterRef('spec_key'),
                                                                 use_ptr=OuterRef('use_ptr'))
                ids |= set(Config.objects.filter(Exists(specs)).values_list('pk', flat=True))
        else:
            ids = _ids(instance)
        instance._ranking_m2m_configs = ids
    elif action.startswith('post_'):
        # 即使尚无成绩，公开目录项的增减也应使其他进程的资料页失效。
        publications = SimcReferencePublication.objects
        if reverse:
            ids = getattr(instance, '_ranking_m2m_configs', set())
            publications = publications.filter(Exists(Config.objects.filter(
                pk__in=ids, use_ptr=OuterRef('use_ptr'), spec_key=OuterRef('spec_key'))))
        else:
            publications = publications.filter(pk=instance.pk)
        publications.update(updated_at=timezone.now())
        invalidate_configs(getattr(instance, '_ranking_m2m_configs', set()))


def register_signals():
    """Idempotent registry; called by AppConfig.ready, not during GET."""
    models = (Config, Settings, Scenario, SimcReferencePublication, SimcProfile,
              SimcTalentString, SimcApl, SimcContentTemplate, SimcBackendBinary)
    for model in models:
        label = model._meta.label_lower
        pre_save.connect(_before, sender=model, dispatch_uid='ranking_before_' + label)
        pre_delete.connect(_before, sender=model, dispatch_uid='ranking_delete_before_' + label)
        post_save.connect(_changed, sender=model, dispatch_uid='ranking_after_' + label)
        post_delete.connect(_deleted, sender=model, dispatch_uid='ranking_delete_' + label)
    post_save.connect(_result_changed, sender=Result, dispatch_uid='ranking_result')
    from botend.guide_models import ClassGuide
    post_save.connect(_guide_titles_changed, sender=ClassGuide, dispatch_uid='ranking_guide_titles_saved')
    post_delete.connect(_guide_titles_changed, sender=ClassGuide, dispatch_uid='ranking_guide_titles_deleted')
    for field in ('profiles', 'talents', 'apls'):
        through = getattr(SimcReferencePublication, field).through
        m2m_changed.connect(_publication_m2m, sender=through, dispatch_uid='ranking_m2m_' + field)
