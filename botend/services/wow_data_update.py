"""同分支增量发布：保留稳定入口，天赋原位更新并重建受影响聚合，失败保留当前数据。"""
import csv
import ctypes
import gc
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from io import StringIO
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import current_thread, main_thread

from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from botend.models import (MonitorTask, MonitorTaskLease, MonitorTaskLeaseLost, SeasonMeta,
                           WowDataUpdateState, WowDataUpdateRun, WowItemSnapshot,
                           WowItemVariantSnapshot, WowTalentVersion, WowTalentNodeMetadata)
from botend.plugin_sync import claim_monitor_task, renew_monitor_task_lease, release_monitor_task_lease
from botend.services.gear_builder import active_season
from botend.services.gear_builder_catalog_source import CurrentGearCatalogSource, RAIDBOTS_LIVE_ROOT
from botend.services.journal_source import WagoJournalSource, inertia
from botend.services.download_checkpoint import atomic_bytes, atomic_json, encoded, fsync_directory
from botend.management.commands.sync_gear_builder_catalog import Command as CatalogImporter
from botend.wow.talents.grants import DB2_GRANT_TABLES, DB2_SPEC_VISIBILITY_TABLES, PTR_VISIBILITY_REVISION
from botend.services.wow_data_branch import variant_branch
from botend.services.talent_source_retention import (
    source_access, retained_sources, prune_talent_sources, prune_stale_download_sources, protect_sources,
)
from utils.log import logger

TASK_NAME = 'WowDataVersionMonitor'
TASK_TYPE = 37
# 显式绑定产品，禁止把测试服最新号当成正式服号。
BRANCHES = {'retail': ('wow', 'live', 'live'), 'ptr': ('wowxptr', 'ptr', 'ptr-2'),
            'beta': ('wow_beta', 'beta', 'beta')}
CATALOG_ENVIRONMENTS = {'wow': 'live', 'wowt': 'ptr', 'wowxptr': 'xptr', 'wow_beta': 'beta'}
BRANCH_PRODUCTS = {'retail': ('wow',), 'ptr': ('wowt', 'wowxptr'), 'beta': ('wow_beta',)}
DAILY_TERMINAL_STATES = ('ready', 'partial', 'failed', 'projection_pending', 'catalog_pending')
DEFAULT_FLAGS = ('is_default_simulator', 'is_default_player_tree', 'is_default_stats')
TALENT_TABLES = tuple(dict.fromkeys((
    'TraitNode', 'TraitNodeXTraitNodeEntry', 'TraitNodeEntry', 'TraitDefinition', 'TraitEdge',
    'TraitSubTree', 'SpellMisc', 'SpellEffect', 'SpellDuration', 'SpellRadius', 'SpellRange',
    'SpellAuraOptions', 'SpellTargetRestrictions', *DB2_GRANT_TABLES,
)))


def build_number(value):
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', str(value or '')):
        raise ValueError('上游未提供完整四段构建号')
    return tuple(map(int, value.split('.')))


def get_monitor_task():
    from botend.plugin_sync import monitor_default_wait_time
    return MonitorTask.objects.get_or_create(name=TASK_NAME, defaults={
        'type': TASK_TYPE, 'target': 'https://wago.tools/builds', 'is_active': True,
        'wait_time': monitor_default_wait_time(TASK_NAME), 'last_scan_time': timezone.now(),
        'notes': '每日北京时间 00:00 起随低频队列串行检测已启用分支；下载并发 2，按 ID 原位更新，失败保留数据并在下一周期重试。',
    })[0]


def _active_branches():
    from botend.journal_models import JournalState

    journal = JournalState.objects.select_related('active_release').filter(pk='wow-zhCN').first()
    journal_branches = ('ptr',) if journal and journal.active_release and (
        journal.active_release.manifest or {}).get('ptr_overlays') else ()
    return tuple(dict.fromkeys(('retail', *WowTalentVersion.objects.filter(is_active=True)
                               .values_list('branch', flat=True),
                               *WowItemVariantSnapshot.objects.filter(season__is_active=True)
                               .values_list('data_branch', flat=True).distinct(), *journal_branches)))


def _daily_branch_progress(since):
    progress = {}
    for branch, status in WowDataUpdateRun.objects.filter(started_at__gte=since).order_by('-id').values_list('branch', 'status'):
        progress.setdefault(branch, status in ('published', 'failed'))
    # 未建候选时也可能已经完成发现，例如目录尚未同步或已是当前版本。
    for branch in WowDataUpdateState.objects.filter(
        checked_at__gte=since, status__in=DAILY_TERMINAL_STATES,
    ).values_list('branch', flat=True):
        progress.setdefault(branch, True)
    return progress


def daily_resume_due_at(task_id, started_at, now):
    expiry = MonitorTaskLease.objects.filter(
        task_id=task_id, is_manual=False, claimed_at__gte=started_at, expires_at__lte=now,
    ).values_list('expires_at', flat=True).first()
    if expiry is None:
        return None
    progress = _daily_branch_progress(started_at)
    if progress and any(not progress.get(branch) for branch in _active_branches()):
        return expiry
    return None


@contextmanager
def update_lease(task=None):
    task = task or get_monitor_task()
    if task.name != TASK_NAME:
        raise ValueError('不是装备天赋更新任务')
    manual = not getattr(task, '_monitor_task_lease_owner', None)
    if manual:
        task = claim_monitor_task(task.pk, lease_seconds=1800)
        if task is None:
            raise MonitorTaskLeaseLost('已有装备天赋更新正在执行')

    def heartbeat(*_args):
        if not renew_monitor_task_lease(task.pk, task._monitor_task_lease_owner, lease_seconds=1800):
            raise MonitorTaskLeaseLost('装备天赋更新租约已失效')
    try:
        heartbeat()
        reconcile_interrupted_runs(task)
        yield task, heartbeat
    finally:
        if manual:
            release_monitor_task_lease(task.pk, task._monitor_task_lease_owner)


def assert_lease(task, *, lock=True):
    leases = MonitorTaskLease.objects
    if lock:
        MonitorTask.objects.select_for_update().get(pk=task.pk)
        leases = leases.select_for_update()
    if not leases.filter(
        task_id=task.pk, owner=task._monitor_task_lease_owner, expires_at__gt=timezone.now(),
    ).exists():
        raise MonitorTaskLeaseLost('更新执行权已失效，拒绝发布')


@transaction.atomic
def reconcile_interrupted_runs(task):
    """Only a newly claimed owner may close attempts left by a previous lease."""
    assert_lease(task)
    # All branches share this monitor lease. Age alone never proves interruption.
    running = WowDataUpdateRun.objects.filter(status='running')
    branches = list(running.values_list('branch', flat=True).distinct())
    error = '前次执行租约已结束，由新持有者标记中断；保留已发布资料，等待重试。'
    running.update(status='interrupted', error=error, finished_at=timezone.now())
    WowDataUpdateState.objects.filter(branch__in=branches, status='preparing').update(
        status='interrupted', error=error)


class BranchCatalogSource(CurrentGearCatalogSource):
    """固定来源分支；各来源构建号仅记录，不要求同步升级。"""
    def __init__(self, branch, build, heartbeat, directory, *, product=None):
        super().__init__(cache_dir=directory, progress=heartbeat, workers=2,
                         wowhead_cache_ttl_hours=24)
        if product and product not in BRANCH_PRODUCTS[branch]:
            raise ValueError(f'装备目录产品 {product} 不属于 {branch}')
        self.branch, self.target_build, self.heartbeat = branch, build, heartbeat
        self.catalog_environment = CATALOG_ENVIRONMENTS[product] if product else BRANCHES[branch][1]

    def _get(self, url, **kwargs):
        if current_thread() is main_thread():
            self.heartbeat()
        return super()._get(url, **kwargs)

    def _get_json(self, url):
        root = f'https://www.raidbots.com/static/data/{self.catalog_environment}'
        response = super()._get_json(url.replace(RAIDBOTS_LIVE_ROOT, root))
        if url == f'{RAIDBOTS_LIVE_ROOT}/metadata.json':
            _validate_catalog_environment(response, self.catalog_environment)
        return response

    def _wago_current_build(self):
        return self.target_build

    def _wowhead_tooltip(self, item_id, item_level, cache_dir):
        return self.venomstone_tooltip(item_id, item_level, cache_dir, BRANCHES[self.branch][2])

    def _tooltip_cache_directory(self, game_build):
        return self.cache_root / 'current' / 'wowhead'

    def venomstone_tooltip(self, item_id, item_level, cache_dir, branch='live'):
        details = super().venomstone_tooltip(item_id, item_level, cache_dir,
            BRANCHES[self.branch][2], cache_version=self.target_build)
        if item_level and details.get('item_level') != item_level:
            raise ValueError(f'{item_id} 返回装等与请求的 {item_level} 不同')
        return details

    @staticmethod
    def _resolve_catalog_build(wago_build, raidbots_build):
        if raidbots_build != wago_build:
            raise ValueError(f'装备目录构建 {raidbots_build or "未知"} 与目标构建 {wago_build} 不一致')
        return raidbots_build, 'aligned'


def _validate_catalog_environment(metadata, expected):
    if metadata.get('environment') != expected or metadata.get('game') != 'modern':
        raise ValueError(f'Raidbots 装备目录环境未经核验：{expected}')


def variant_payload(row):
    payload = {field: deepcopy(getattr(row, field)) for field in (
        'item_level', 'upgrade_track', 'track_rank', 'track_max_rank', 'crafting_quality',
        'bonus_ids', 'compatible_slots', 'socket_types', 'socket_count', 'crafting_options',
        'unique_group', 'max_equipped', 'is_intrinsic_embellishment', 'metadata',
    )}
    payload.update(key=row.variant_key, type=row.variant_type, stats=deepcopy(row.stats_json),
                   effects=deepcopy(row.effects_data), sources=deepcopy(row.source_json))
    return payload


def item_payload(item):
    fields = ('item_id', 'name', 'name_zh', 'description', 'description_zh', 'icon', 'quality',
              'source', 'catalog_type', 'inventory_type', 'slot_key', 'item_class_id',
              'item_subclass_id', 'armor_type', 'weapon_type', 'allowable_class_mask',
              'eligible_specs', 'unique_group', 'effect_refs', 'simc_token', 'enchantment_id', 'metadata')
    return {field: deepcopy(getattr(item, field)) for field in fields} | {'variants': []}


class UpdateSource:
    def discover(self, branch):
        source = CurrentGearCatalogSource()
        products = BRANCH_PRODUCTS[branch]
        # The builds page ignores ?product= and only returns 25 mixed rows.
        # This authoritative index supplies the latest build for every product.
        latest = source._get_json('https://wago.tools/api/builds/latest')
        rows = []
        for product in products:
            row = latest.get(product)
            if row is None:
                continue
            if row.get('product') != product:
                raise ValueError('Wago 构建产品身份不匹配')
            build_number(row.get('version'))
            rows.append(row)
        if not rows:
            raise ValueError(f'{branch} 没有可用构建')
        selected = max(rows, key=lambda row: build_number(row['version'])[-1])
        build = selected['version']
        environment = CATALOG_ENVIRONMENTS[selected['product']]
        catalog = source._get_json(f'https://www.raidbots.com/static/data/{environment}/metadata.json')
        _validate_catalog_environment(catalog, environment)
        # 新增采集字段时，即使上游构建未变，也在下一正常周期补齐一次。
        return {'build': build, 'product': selected['product'],
                'catalog_build': str(catalog.get('wowBuild') or catalog.get('wow_build') or ''),
                'data_schema': 'loot-specializations-2'}

    @protect_sources
    def prepare(self, branch, build, run, heartbeat):
        current = WowTalentVersion.objects.filter(key=branch).first()
        old_dir = str(getattr(current, 'source_dir', '') or '').replace('\\', '/')
        slot = 'b' if f'/{branch}/a/' in old_dir else 'a'
        # 两个暂存槽交替使用，准备时不覆盖正在读取的文件，也不按构建累积副本。
        directory = Path(settings.BASE_DIR) / '.cache' / 'wow_data_updates' / branch / slot
        source = BranchCatalogSource(branch, build, heartbeat, directory, product=getattr(run, '_source_product', None))
        season = active_season()
        if not season:
            raise ValueError('需先初始化赛季目录；自动更新不会猜测赛季')
        from botend.services.spec_aggregation_cache import load_work, save_work
        from botend.services.spec_stats_snapshot import content_digest
        stage_scope = f'catalog-source:{branch}'
        from botend.services.gear_builder_venomstone import TRACKS, CRAFTED_LEVELS
        stage_fingerprint = content_digest(['catalog-source-v1', season.season_key, build,
            getattr(run, '_source_fingerprint', None), TRACKS, CRAFTED_LEVELS])
        staged = load_work(season.pk, stage_scope, stage_fingerprint)
        if (staged and staged['catalog'].get('game_build') == build
                and 0 <= time.time() - staged['checked_at'] < 86400):
            payload = staged['catalog']
            logger.info('[WowDataUpdate] %s/%s 复用已完成装备来源阶段', branch, build)
        else:
            payload = source.build(season_key=season.season_key)
            # 只保留完成的来源阶段；缺失属性的目录仍须补采，不能因缓存冻结缺口。
            if payload.get('items') and all(item.get('variants') and all(
                    (value.get('stats') or value.get('effects') or
                     (value.get('metadata') or {}).get('primary_stat_values')) and
                    (value.get('effects') or not (item.get('effect_refs') or item.get('inventory_type') == 12))
                    for value in item['variants']) for item in payload['items']):
                save_work(season.pk, stage_scope, stage_fingerprint,
                    {'checked_at': time.time(), 'catalog': payload})
        # 目录更新须覆盖已有的每种装备/强化及装等，不能只更新新增物品。
        by_id = {int(item['item_id']): item for item in payload['items']}
        previous = list(WowItemVariantSnapshot.objects.filter(
            season=season, batch_key=season.gear_batch_key).select_related('item'))
        supplemental = {}
        for row in previous:
            if 'difficulty_drop' in (row.metadata or {}):
                continue
            # Benchmark tooltip supplements are not upgrade-track catalog drops.
            # Keep their stored variants intact; a key prefix is not provenance.
            if (row.metadata or {}).get('benchmark_candidate') is True:
                continue
            if variant_branch(row) != branch:
                continue
            item = by_id.get(row.item.item_id)
            key = row.variant_key.removeprefix(f'{branch}:')
            if item and any(v.get('key') == key for v in item['variants']):
                continue
            extra = supplemental.setdefault(row.item.item_id, item_payload(row.item))
            value = variant_payload(row)
            # Tooltip 文本只刷新普通特效；结构化中文/模板事实不能被单键文本覆盖。
            from botend.services.gear_builder_catalog_source import has_structured_effects
            value.update(key=key, stats={})
            if not any(has_structured_effects([effect]) for effect in value['effects']):
                value['effects'] = []
            value['metadata'] = {k: v for k, v in value['metadata'].items()
                                 if k not in ('primary_stat_values', 'primary_stat_amount', 'stats_status',
                                              'effects_status', 'simc_revision', 'game_build')}
            extra['variants'].append(value)
        source._enrich_wowhead(list(supplemental.values()), build)
        for item_id, extra in supplemental.items():
            if item_id in by_id:
                by_id[item_id]['variants'].extend(extra['variants'])
            else:
                by_id[item_id] = extra
        payload['items'] = list(by_id.values())
        for item in payload['items']:
            for value in item['variants']:
                value.setdefault('metadata', {}).update(data_branch=branch, ptr_preview=branch == 'ptr')
                if branch != 'retail':
                    value['key'] = branch + ':' + value['key'].removeprefix(f'{branch}:')
        # 展示更新不依赖执行用的精确构建证据是否完成补采。
        identities, activations = [], []
        fact_warnings = []
        loot_specializations = {}
        try:
            from botend.services.item_loot_specializations import prepare_specializations, eligible_names
            spec_source = WagoJournalSource(build, directory, refresh=True, progress=heartbeat, max_workers=2,
                                            branch=branch)
            spec_source.directory = directory / 'loot-specializations'
            loot_specializations = prepare_specializations(branch, spec_source, payload['items'])
            for item in payload['items']:
                if item['item_id'] in loot_specializations:
                    item.update(loot_specializations[item['item_id']])
                    item['eligible_specs'] = eligible_names(item['loot_spec_ids'])
        except MonitorTaskLeaseLost:
            raise
        except Exception as exc:
            fact_warnings.append(f'拾取专精限制补采待重试：{exc}')
        if branch != 'beta':
            try:
                identities, activations = self.facts(source, payload, branch, build, heartbeat)
            except MonitorTaskLeaseLost:
                raise
            except Exception as exc:
                fact_warnings.append(f'执行资料补采待重试：{exc}')
        dump_dir = self.talents(directory, build, heartbeat, branch=branch)
        self.talent_display(source, dump_dir, heartbeat)
        return {'catalog': payload, 'dump_dir': str(dump_dir), 'season_id': season.pk,
                'previous_batch': season.gear_batch_key, 'identities': identities, 'activations': activations,
                'warnings': fact_warnings, 'loot_specializations': loot_specializations}

    @staticmethod
    def facts(source, payload, branch, build, heartbeat):
        from botend.services.wow_item_identity import identity_reference, META_KEY
        from botend.services.wow_item_catalog_import import INVENTORY_SLOTS
        from botend.services.wow_item_effect_activation import ItemEffectActivationCollector, _Collection
        identities, activations = [], []
        ids = [item['item_id'] for item in payload['items']]
        collector = ItemEffectActivationCollector(source=source)
        for item in WowItemSnapshot.objects.filter(item_id__in=ids):
            heartbeat()
            metadata = item.metadata or {}
            if META_KEY in metadata:
                collection = _Collection(source, collector.limits, item.item_id, build, 'enUS')
                rows = {}
                for table in ('Item', 'ItemSparse'):
                    found, _meta = collection._page(table, 'ID', item.item_id, 1)
                    if len(found) != 1:
                        raise ValueError(f'{item.item_id} 缺少精确构建身份')
                    rows[table] = found[0]
                fact = {'schema_version': 1, 'item_id': item.item_id, 'game_build': build,
                        'inventory_type': rows['Item']['InventoryType'],
                        'slot_key': INVENTORY_SLOTS[rows['Item']['InventoryType']],
                        'item_class_id': rows['Item']['ClassID'], 'item_subclass_id': rows['Item']['SubclassID'],
                        'allowable_class_mask': rows['ItemSparse']['AllowableClass'],
                        'name': rows['ItemSparse']['Display_lang'],
                        'source': {'provider': 'wago_db2', 'evidence': collection.evidence}}
                identity_reference(fact, is_ptr=branch == 'ptr')
                identities.append(fact)
            if 'simc_effect_activation_by_build' in metadata:
                fact = collector.collect(item_id=item.item_id, game_build=build)
                if not fact.get('collection_complete'):
                    raise ValueError(f'{item.item_id} 特效激活事实尚未完整，保留旧版')
                activations.append(fact)
        return identities, activations

    @staticmethod
    @protect_sources
    def talents(directory, build, heartbeat, *, branch='unspecified'):
        marker = directory / 'source_build.txt'
        # Completion marker is not a cache identity. An interrupted exact-build
        # attempt can reuse individually validated tables/segments without it.
        source = WagoJournalSource(build, directory / 'source', progress=heartbeat,
                                   max_workers=2, branch=branch)
        tables = [(table, 'zhCN', table) for table in TALENT_TABLES]
        tables += [(table, locale, f'{table}_{locale}')
                   for table in ('Spell', 'SpellName', 'TraitDefinition') for locale in ('enUS', 'zhCN')]
        for table, locale in dict.fromkeys((table, locale) for table, locale, _ in tables):
            heartbeat()
            source.table(table, locale)
        # Never write into legacy current (which may still be a runtime source).
        # Publish the complete DB2 CSV/manifest set, never a partial directory.
        root = directory / 'talents'
        root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(encoded(source.manifest)).hexdigest()
        output = root / digest
        if not output.exists():
            candidate = Path(tempfile.mkdtemp(prefix='.preparing-', dir=root))
            try:
                atomic_json(candidate / 'retention_owner.json', {'branch': branch, 'purpose': 'talent-source-staging'})
                for table, locale, filename in tables:
                    source_path = source.directory / f'{table}{"" if locale == "zhCN" else "." + locale}.csv'
                    content = source_path.read_bytes()
                    key = table if locale == 'zhCN' else f'{table}.{locale}'
                    if hashlib.sha256(content).hexdigest() != source.manifest[key]['sha256']:
                        raise ValueError(f'{filename} 来源在准备中变化，保留当前来源')
                    atomic_bytes(candidate / f'{filename}.csv', content)
                atomic_json(candidate / 'manifest.json', source.manifest)
                os.rename(candidate, output)
                fsync_directory(root)
            finally:
                if candidate.exists():
                    shutil.rmtree(candidate)
        else:
            # A directory name alone does not establish valid cached bytes.
            for table, locale, filename in tables:
                key = table if locale == 'zhCN' else f'{table}.{locale}'
                if hashlib.sha256((output / f'{filename}.csv').read_bytes()).hexdigest() != source.manifest[key]['sha256']:
                    raise ValueError(f'{filename} 候选缓存校验失败，保留当前来源')
            if (output / 'manifest.json').read_bytes() != encoded(source.manifest):
                raise ValueError('天赋候选 manifest 校验失败，保留当前来源')
        atomic_bytes(marker, build.encode('utf-8'))
        return output

    @staticmethod
    @protect_sources
    def talent_display(source, directory, heartbeat):
        """DB2 图标优先，缺少展示字段时才读取同分支 Wowhead；网络不进入发布事务。"""
        from botend.management.commands.fetch_talent_icons import Command as IconSource
        from botend.management.commands.sync_talent_metadata_from_wowhead import Command as TooltipSource
        def rows(name):
            with (directory / name).open(encoding='utf-8-sig', newline='') as stream:
                return list(csv.DictReader(stream))
        definitions = rows('TraitDefinition.csv')
        spell_ids = {int(row.get(field) or 0) for row in definitions
                     for field in ('SpellID', 'VisibleSpellID', 'OverridesSpellID')} - {0}
        files = {int(row.get('OverrideIcon') or 0) for row in definitions} - {0}
        spell_icons = {}
        for row in rows('SpellMisc.csv'):
            sid = int(row.get('SpellID') or 0)
            fdid = int(row.get('SpellIconFileDataID') or row.get('ActiveIconFileDataID') or 0)
            if sid in spell_ids and fdid:
                spell_icons[sid] = fdid
                files.add(fdid)
        parser = IconSource()
        def fetch_icon(fdid):
            response = source._get(f'https://wago.tools/files?search={fdid}')
            return parser._extract_icon_name(response.text, fdid)
        icons = parser._load_icon_cache(str(directory / 'file_data_icon_cache.csv'))
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = {pool.submit(fetch_icon, fdid): fdid for fdid in files if not icons.get(fdid)}
            for future in as_completed(pending):
                heartbeat()
                try:
                    icons[pending[future]] = future.result()
                except Exception:
                    icons[pending[future]] = ''
        parser._write_icon_cache(str(directory / 'file_data_icon_cache.csv'), icons)
        descriptions = {int(row['ID']): row.get('Description_lang') for row in rows('Spell_zhCN.csv')}
        missing = {sid for sid in spell_ids if not descriptions.get(sid) or not icons.get(spell_icons.get(sid))}
        fallback_path = directory / 'display_fallback.json'
        try:
            saved = json.loads(fallback_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            saved = {}
        fallback = {key: value for key, value in saved.items()
                    if isinstance(value, dict) and value.get('_cache_branch') == source.branch
                    and value.get('_cache_build') == source.target_build} if isinstance(saved, dict) else {}
        now = time.time()

        def reusable(sid):
            record = fallback.get(str(sid), {})
            stamp = record.get('_cache_checked_at')
            return (isinstance(stamp, (int, float)) and 0 <= now - stamp < 86400
                    and all(record.get(key) for key in ('name_zh', 'description_zh', 'icon')))

        prefix = '' if source.branch == 'retail' else BRANCHES[source.branch][2] + '/'
        def fetch_text(sid):
            payload = source._get_json(f'https://nether.wowhead.com/{prefix}tooltip/spell/{sid}?locale=zhcn')
            return {**TooltipSource._record_from_payload(payload), '_cache_checked_at': time.time(),
                    '_cache_branch': source.branch, '_cache_build': source.target_build}
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = {pool.submit(fetch_text, sid): sid for sid in missing if not reusable(sid)}
            for future in as_completed(pending):
                heartbeat()
                try:
                    fallback[str(pending[future])] = future.result()
                except Exception:
                    pass
        fallback_path.write_text(json.dumps(fallback, ensure_ascii=False), encoding='utf-8')


def validate_catalog(bundle, branch, build):
    payload = bundle['catalog']
    if payload.get('game_build') != build:
        raise ValueError('装备候选构建与本次发布构建不一致')
    if not payload.get('items'):
        raise ValueError('装备候选为空')
    report = CatalogImporter()._audit_payload(payload)
    if report['blocking_errors']:
        raise ValueError('装备校验失败：' + '; '.join(report['blocking_errors'][:8]))
    missing = []
    for item in payload['items']:
        for row in item['variants']:
            metadata = row.get('metadata') or {}
            if metadata.get('data_branch') != branch:
                raise ValueError('装备数据分支不匹配')
            if not (row.get('stats') or row.get('effects') or metadata.get('primary_stat_values')):
                missing.append(f"{item['item_id']}/{row.get('key')}:属性和特效")
            if (item.get('effect_refs') or item.get('inventory_type') == 12) and not row.get('effects'):
                missing.append(f"{item['item_id']}/{row.get('key')}:特效")
    report['missing_fields'] = missing + bundle.get('warnings', [])
    return report


def prepare_talent_version(bundle, branch, build, heartbeat):
    """完成的解析阶段独立复用，后续发布失败不再重导入所有天赋。"""
    from botend.services.spec_aggregation_cache import load_work, save_work
    from botend.services.spec_stats_snapshot import content_digest
    directory = Path(bundle['dump_dir'])
    if not (directory / 'manifest.json').is_file():
        return _prepare_talent_version(bundle, branch, build, heartbeat)
    with source_access():
        # 图标等补充文件可能每轮重写；使用内容，避免只有时间戳变化就全量导入。
        files = []
        for path in sorted(directory.glob('*.csv')):
            with path.open('rb') as handle:
                files.append((path.name, hashlib.file_digest(handle, 'sha256').hexdigest()))
        fallback_path = directory / 'display_fallback.json'
        fallback = json.loads(fallback_path.read_text(encoding='utf-8')) if fallback_path.exists() else {}
        fingerprint = content_digest(['talent-parse-v5-db2-spec-ownership', branch, build, str(directory), files,
            json.loads((directory / 'manifest.json').read_text(encoding='utf-8')),
            {key: {field: value for field, value in row.items() if not field.startswith('_cache_')}
             for key, row in fallback.items()}])
        scope = f'talent-parse:{branch}'
        cached = load_work(bundle['season_id'], scope, fingerprint)
        if cached:
            baseline_count = WowTalentNodeMetadata.objects.filter(
                talent_version__branch=branch, talent_version__status='active',
                talent_version__is_active=True).count()
            if len(cached['nodes']) >= baseline_count * .8:
                version = WowTalentVersion(**cached['version'])
                version._prepared_nodes = [WowTalentNodeMetadata(**row) for row in cached['nodes']]
                version._missing_fields = cached['missing_fields']
                logger.info('[WowDataUpdate] %s/%s 复用天赋解析结果 %s 条', branch, build, len(cached['nodes']))
                heartbeat()
                return version
        version = _prepare_talent_version(bundle, branch, build, heartbeat)
        fields = [field.attname for field in WowTalentNodeMetadata._meta.concrete_fields
                  if field.name not in ('id', 'talent_version', 'last_updated')]
        save_work(bundle['season_id'], scope, fingerprint, {
            'version': {field: getattr(version, field) for field in
                        ('label', 'branch', 'major_version', 'current_build', 'source_dir', 'granted_entries_json')},
            'nodes': [{field: getattr(node, field) for field in fields} for node in version._prepared_nodes],
            'missing_fields': version._missing_fields})
        return version


@protect_sources
@transaction.atomic
def _prepare_talent_version(bundle, branch, build, heartbeat):
    version = WowTalentVersion.objects.create(
        key=f'{branch}-{build}-{uuid4().hex[:8]}', branch=branch,
        label=f'{dict(retail="正式服", ptr="PTR", beta="Beta")[branch]} {build}',
        major_version='.'.join(build.split('.')[:3]), current_build=build,
        source_dir=bundle['dump_dir'], status='staging', is_active=False,
    )
    output = StringIO()
    call_command('backfill_db2_talent_nodes', dump_dir=bundle['dump_dir'], version_key=version.key,
                 allow_inactive=True, stdout=output)
    heartbeat()
    call_command('repair_talent_metadata_from_db2', dump_dir=bundle['dump_dir'], version_key=version.key,
                 skip_snapshot=True, stdout=output)
    fallback_path = Path(bundle['dump_dir']) / 'display_fallback.json'
    fallback = json.loads(fallback_path.read_text(encoding='utf-8')) if fallback_path.is_file() else {}
    for node in WowTalentNodeMetadata.objects.filter(talent_version=version):
        if branch == 'ptr' and not node.display_spell_id and node.spell_id == node.node_id:
            continue
        details = fallback.get(str(node.display_spell_id or node.spell_id), {})
        changed = []
        for field in (('name_zh', 'description_zh') if branch == 'ptr' else ('name_zh', 'description_zh', 'icon')):
            if not getattr(node, field) and details.get(field):
                setattr(node, field, details[field])
                changed.append(field)
        if changed:
            node.save(update_fields=changed)
    heartbeat()
    call_command('sync_talent_granted_entries', dump_dir=bundle['dump_dir'], version_key=version.key,
                 build=build, apply=True, stdout=output)
    validate_talents(version)
    # 导入器在隔离事务里完成结构验证，取出候选后回滚；不保存构建副本。
    version._prepared_nodes = list(WowTalentNodeMetadata.objects.filter(talent_version=version))
    version._missing_fields = [f'天赋 {node.node_id}:{field}' for node in version._prepared_nodes
                              if node.tree_type != 'hero_anchor'
                              for field in ('name_zh', 'icon', 'description_zh') if not getattr(node, field)]
    transaction.set_rollback(True)
    return version


def _validate_db2_spec_nodes(directory, actual):
    from botend.constants.wow import CLASS_SPEC_MAP
    from botend.wow.talents.db2_components import TREE_TO_CLASS, TalentDb2ComponentResolver

    resolver = TalentDb2ComponentResolver(directory)
    if not resolver.has_db2_spec_visibility:
        raise ValueError('缺少 DB2 专精可见条件')
    trees = {cls: tree for tree, cls in TREE_TO_CLASS.items()}
    for cls, specs in CLASS_SPEC_MAP.items():
        tree = trees[cls]
        for spec in specs:
            expected = {
                node for component in resolver.get_spec_component_ids(cls, spec, tree)
                for node in resolver.tree_components[tree][component - 1]
                if resolver.node_to_entries.get(node) and resolver.is_spec_node_visible(node, cls, spec)
            }
            nodes = actual[cls, spec]
            wrong, missing = nodes - expected, expected - nodes
            if wrong or missing or not expected:
                raise ValueError(f'DB2 专精归属异常 {cls}/{spec}：错入 {len(wrong)} {sorted(wrong)}，'
                                 f'漏入 {len(missing)} {sorted(missing)}，期望 {len(expected)}')


def validate_talents(version):
    from botend.constants.wow import CLASS_SPEC_MAP, SPEC_IDENTITY_MAP
    from botend.wow.talents.metadata import AUTHORITATIVE_TALENT_SOURCES
    rows = list(WowTalentNodeMetadata.objects.filter(talent_version=version))
    visible = {(row.class_name, row.spec_name, row.tree_type) for row in rows}
    required = {(cls, spec, tree) for cls, specs in CLASS_SPEC_MAP.items() for spec in specs for tree in ('class', 'spec')}
    if not required.issubset(visible):
        raise ValueError(f'天赋职业/专精覆盖缺失：{sorted(required - visible)}')
    if any(row.source not in AUTHORITATIVE_TALENT_SOURCES for row in rows):
        raise ValueError('天赋结构来源不可用')
    actual = defaultdict(set)
    for row in rows:
        if row.tree_type == 'spec' and row.talent_id:
            actual[row.class_name, row.spec_name].add(row.talent_id)
    for cls, specs in CLASS_SPEC_MAP.items():
        seen = {}
        for spec in specs:
            nodes = frozenset(actual[cls, spec])
            if nodes in seen:
                raise ValueError(f'同职业专精撞树：{cls}/{seen[nodes]} 与 {cls}/{spec}')
            seen[nodes] = spec
    version.refresh_from_db()
    if version.source_dir:
        with source_access():
            directory = Path(version.source_dir)
            if any((directory / f'{name}.csv').exists() for name in DB2_SPEC_VISIBILITY_TABLES):
                _validate_db2_spec_nodes(directory, actual)
    grants = version.granted_entries_json
    if grants.get('build') != version.current_build or set(grants.get('specs', {})) != {str(v) for v in SPEC_IDENTITY_MAP}:
        raise ValueError('天赋赠送节点未覆盖同版本全部专精')
    if version.branch == 'ptr' and (grants.get('visibility_revision') != PTR_VISIBILITY_REVISION
                                    or grants['specs'].keys() != grants.get('hidden_spec_nodes', {}).keys()):
        raise ValueError('PTR 天赋可见条件未覆盖同版本全部专精')
    baseline = WowTalentVersion.objects.filter(branch=version.branch, status='active', is_active=True).order_by('-activated_at', '-id').first()
    if baseline and len(rows) < WowTalentNodeMetadata.objects.filter(talent_version=baseline).count() * .8:
        raise ValueError('天赋节点较当前版本减少超过 20%，需核实上游结构后发布')
    return len(rows)


@protect_sources
@transaction.atomic
def apply_prepared_talent_version(target, version, *, preserve_missing_icon=True):
    """原子替换同分支稳定槽位的天赋结构，保留独立本地化行。"""
    target.refresh_from_db(from_queryset=WowTalentVersion.objects.select_for_update())
    if target.branch != version.branch:
        raise ValueError('天赋稳定槽位分支不匹配')
    now = timezone.now()
    fields = ('label', 'major_version', 'current_build', 'source_dir', 'granted_entries_json')
    for field in fields:
        setattr(target, field, getattr(version, field))
    target.status, target.is_active, target.activated_at = 'active', True, now
    if target.branch == 'retail':
        for flag in DEFAULT_FLAGS:
            setattr(target, flag, True)
    target.save()
    node_key = lambda node: (node.class_name, node.spec_name, node.tree_type, node.node_id)
    existing_all = list(WowTalentNodeMetadata.all_objects.filter(
        talent_version=target, localization_only=False).order_by('pk'))
    old_nodes = {node_key(node): node for node in existing_all if node.is_current}
    node_fields = [field.name for field in WowTalentNodeMetadata._meta.concrete_fields
                   if field.name not in ('id', 'talent_version', 'last_updated')]
    display_fields = ('name', 'name_zh', 'description', 'description_zh', 'icon')
    preserved_fields = display_fields if preserve_missing_icon else display_fields[:-1]
    retained_pks = set()
    to_update = []
    update_fields = set()
    to_create = []
    for node in version._prepared_nodes:
        old = old_nodes.get(node_key(node))
        if old:
            identity_changed = old.talent_id != node.talent_id or old.spell_id != node.spell_id
            changed = [field for field in node_fields if getattr(old, field) != getattr(node, field)
                       and not (field in preserved_fields and not getattr(node, field) and not identity_changed)]
            if identity_changed:
                changed.extend(field for field in display_fields if field not in changed)
            if changed:
                for field in changed:
                    setattr(old, field, getattr(node, field))
                old.last_updated = now
                to_update.append(old)
                update_fields.update(changed)
            retained_pks.add(old.pk)
        else:
            node.pk, node.talent_version, node.last_updated = None, target, now
            to_create.append(node)
    # 先删旧/失活节点再批量写新节点，避免回归节点触发唯一键冲突并把数千次单行写压成批次 SQL。
    removed_ids = [row.pk for row in existing_all if row.pk not in retained_pks]
    for offset in range(0, len(removed_ids), 500):
        WowTalentNodeMetadata.all_objects.filter(pk__in=removed_ids[offset:offset + 500]).delete()
    if to_update:
        WowTalentNodeMetadata.all_objects.bulk_update(
            to_update, [*sorted(update_fields), 'last_updated'], batch_size=500)
    if to_create:
        WowTalentNodeMetadata.all_objects.bulk_create(to_create, batch_size=500)


@protect_sources
@transaction.atomic
def publish(bundle, version, state, run, task):
    # 入口仅做无锁快速校验，不提前锁住 MonitorTask 行，避免发布期间阻塞其他 worker 领取及自身心跳续租；
    # 真正落盘提交前在事务尾部以相同 MonitorTask -> MonitorTaskLease -> WowDataUpdateState 锁序做排他核验。
    assert_lease(task, lock=False)
    state = WowDataUpdateState.objects.get(pk=state.pk)
    if version.branch != run.branch or state.branch != run.branch:
        raise ValueError('天赋候选分支不匹配，拒绝串服发布')
    if version.current_build != run.build:
        raise ValueError('天赋候选构建与本次来源不匹配')
    target = WowTalentVersion.objects.select_for_update().filter(key=run.branch).first()
    if target and target.branch != run.branch:
        raise ValueError('天赋稳定槽位分支不匹配')
    for current_build in (state.published_build, target.current_build if target else ''):
        if current_build and build_number(run.build)[-1] < build_number(current_build)[-1]:
            raise ValueError('拒绝旧构建覆盖当前分支')
    season = SeasonMeta.objects.select_for_update().get(pk=bundle['season_id'])
    if season.gear_batch_key != bundle['previous_batch']:
        raise ValueError('准备期间当前目录已变化，下轮重新准备')
    importer = CatalogImporter()
    # 批次和主键保持稳定，已保存配装/强化继续引用原记录。
    batch = season.gear_batch_key
    now = timezone.now()
    item_ids = sorted({int(p['item_id']) for p in bundle['catalog']['items']})
    existing_items = {
        row.item_id: row
        for row in WowItemSnapshot.objects.select_for_update().filter(item_id__in=item_ids).order_by('pk')
    }
    previous = list(WowItemVariantSnapshot.objects.filter(season=season, batch_key=season.gear_batch_key))
    previous_by_key = {(row.item_id, row.variant_key.removeprefix(f'{run.branch}:')): row
                       for row in previous if variant_branch(row) == run.branch}
    changed_variants = 0
    variants_to_update = []
    variant_update_fields = set()
    variants_to_create = []
    from botend.services.gear_builder_catalog_source import merge_effects
    from botend.services.variant_text import prepare_effects
    for payload in bundle['catalog']['items']:
        existing = existing_items.get(int(payload['item_id']))
        payload = deepcopy(payload)
        # 中央身份/激活事实及人工中文资料不能被另一分支的目录覆盖。
        payload['metadata'] = {**(existing.metadata if existing else {}), **(payload.get('metadata') or {})}
        for key in ('item_identity_by_build', 'simc_effect_activation_by_build', 'localization'):
            if existing and key in (existing.metadata or {}):
                payload['metadata'][key] = deepcopy(existing.metadata[key])
        displays = payload['metadata'].setdefault('branch_display', {})
        base_display = displays.get(run.branch, {})
        if not base_display and existing and run.branch == 'retail':
            base_display = {key: value for key, value in item_payload(existing).items()
                            if key not in ('metadata', 'variants', 'item_id')}
        displays[run.branch] = {**base_display, **{key: deepcopy(value) for key, value in payload.items()
                                if key not in ('metadata', 'variants', 'item_id') and value not in ('', None, [], {})}}
        payload.update(displays[run.branch])
        if existing and run.branch != 'retail':
            # 正式服兼容字段不能被 PTR/Beta 的同 ID 资料覆盖。
            for key in displays[run.branch]:
                if hasattr(existing, key):
                    payload[key] = deepcopy(getattr(existing, key))
        item = importer._upsert_item(payload, existing=existing)
        existing_items[item.item_id] = item
        for variant in payload['variants']:
            defaults = importer._variant_defaults(variant, bundle['catalog'].get('game_build') or run.build)
            defaults['data_branch'] = run.branch
            row = previous_by_key.get((item.pk, variant['key'].removeprefix(f'{run.branch}:')))
            if row:
                row.item = item
                for field in ('stats_json', 'source_json', 'crafting_options', 'compatible_slots'):
                    if not defaults.get(field):
                        defaults[field] = deepcopy(getattr(row, field))
                defaults['effects_json'] = merge_effects(row.effects_data, defaults.get('effects_json'),
                    same_coordinates=(row.item_level == defaults['item_level']
                                      and sorted(row.bonus_ids or []) == sorted(defaults['bonus_ids'] or [])))
                defaults['metadata'] = {**(row.metadata or {}), **defaults['metadata']}
                defaults['effects_json'] = prepare_effects(item, defaults['effects_json'])
                fields = [field for field, value in defaults.items() if getattr(row, field) != value]
                if fields:
                    for field in fields:
                        setattr(row, field, defaults[field])
                    row.updated_at = now
                    variants_to_update.append(row)
                    variant_update_fields.update(fields)
                    changed_variants += 1
            else:
                if not (defaults['stats_json'] or defaults['effects_json'] or defaults['metadata'].get('primary_stat_values')):
                    continue
                defaults['effects_json'] = prepare_effects(item, defaults['effects_json'])
                variants_to_create.append(WowItemVariantSnapshot(
                    season=season, batch_key=batch, item=item,
                    variant_key=variant['key'], **defaults))
                changed_variants += 1
    if variants_to_update:
        WowItemVariantSnapshot.objects.bulk_update(
            variants_to_update, [*sorted(variant_update_fields), 'updated_at'], batch_size=500)
    if variants_to_create:
        WowItemVariantSnapshot.objects.bulk_create(variants_to_create, batch_size=500)
    from botend.services.wow_item_effects import sync_central_effects
    sync_central_effects(season=season, item_ids=[item['item_id'] for item in bundle['catalog']['items']], notify=False)
    # 可变资料只保留分支当前值；任务内已冻结的引用无需回写。
    fact_groups = (('item_identity_by_build', bundle.get('identities', [])),
                   ('simc_effect_activation_by_build', bundle.get('activations', [])))
    missing_fact_ids = sorted({
        int(fact['item_id'])
        for _, facts in fact_groups
        for fact in facts
        if int(fact['item_id']) not in existing_items
    })
    if missing_fact_ids:
        for row in WowItemSnapshot.objects.select_for_update().filter(item_id__in=missing_fact_ids).order_by('pk'):
            existing_items[row.item_id] = row
    dirty_fact_items = {}
    for field, facts in fact_groups:
        if not facts:
            continue
        from botend.services.wow_item_identity import identity_reference
        from botend.services.wow_item_effect_activation_store import activation_reference
        from botend.services.wow_data_branch import current_fact_store
        for fact in facts:
            ref = (identity_reference(fact, is_ptr=run.branch == 'ptr') if field == 'item_identity_by_build'
                   else activation_reference(fact))
            item = existing_items.get(int(fact['item_id']))
            if item is None:
                item = WowItemSnapshot.objects.select_for_update().get(item_id=fact['item_id'])
                existing_items[item.item_id] = item
            store = current_fact_store(item.metadata.get(field) or {})
            store.setdefault('current_by_branch', {})[run.branch] = deepcopy(fact)
            item.metadata[field] = store
            if field == 'item_identity_by_build':
                display = item.metadata.setdefault('branch_display', {}).setdefault(run.branch, {})
                for key in ('inventory_type', 'slot_key', 'item_class_id', 'item_subclass_id',
                            'allowable_class_mask', 'quality', 'name', 'name_zh'):
                    if ref.get(key) not in ('', None):
                        display[key] = ref[key]
            dirty_fact_items[item.pk] = item
    if dirty_fact_items:
        WowItemSnapshot.objects.bulk_update(list(dirty_fact_items.values()), ['metadata'], batch_size=500)
    source_history = retained_sources(version.source_dir, target.source_dir if target else '', state.report)
    preserve_missing_icon = run.branch != 'ptr' or (target is not None and target.current_build == run.build)
    if target is None:
        target = WowTalentVersion.objects.create(key=run.branch, branch=run.branch)
    apply_prepared_talent_version(target, version, preserve_missing_icon=preserve_missing_icon)
    from botend.services.wow_spell_display import sync_spell_display
    # 发布后 refresh_projections 会在事务外统一触发 SpecDetailAggregationMonitor，避免事务内二次锁 MonitorTask。
    sync_spell_display(branch=run.branch, apply=True, notify_aggregation=False)
    season.gear_batch_key, season.gear_sync_status, season.gear_synced_at = batch, 'ready', timezone.now()
    if bundle.get('loot_specializations'):
        from botend.services.item_loot_specializations import publish_specializations
        publish_specializations(run.branch, bundle['loot_specializations'])
    if run.branch == 'retail':
        season.game_build = run.build
    report = deepcopy(season.gear_sync_report or {})
    if run.branch == 'retail':
        report['catalog_rules'] = bundle['catalog'].get('rules') or report.get('catalog_rules', {})
    report.setdefault('data_versions', {})[run.branch] = {'build': run.build, 'talent_key': target.key, 'run_id': run.pk}
    season.gear_sync_report = report
    season.save(update_fields=['gear_batch_key', 'gear_sync_status', 'gear_synced_at', 'game_build', 'gear_sync_report', 'updated_at'])
    # 最终排他租约围栏：紧邻提交前持锁数毫秒，若租约已失效则整体回滚，杜绝分钟级阻塞其他 worker/心跳。
    assert_lease(task, lock=True)
    state = WowDataUpdateState.objects.select_for_update().get(pk=state.pk)
    if state.branch != run.branch:
        raise ValueError('天赋候选分支不匹配，拒绝串服发布')
    if state.published_build and build_number(run.build)[-1] < build_number(state.published_build)[-1]:
        raise ValueError('拒绝旧构建覆盖当前分支')
    missing_fields = run.report.get('missing_fields', [])
    state.published_build, state.status, state.error = run.build, ('partial' if missing_fields else 'ready'), ''
    state.revision += 1
    state.published_at, state.projections_pending = timezone.now(), True
    state.report = {'batch_key': batch, 'talent_key': target.key, 'items': len(bundle['catalog']['items']),
                    'talent_sources': source_history,
                    'changed_variants': changed_variants, 'missing_fields': missing_fields,
                    'source_fingerprint': getattr(run, '_source_fingerprint', run.build)}
    state.save()
    run.status, run.finished_at, run.report = 'published', timezone.now(), state.report
    run.save()
    return state


def refresh_projections(state):
    """队列写入失败仍保留待办，下次无新构建也会重试；不修改模拟历史数值。"""
    from botend.models import SimcBenchmarkPanel
    from botend.services.gear_catalog_snapshot import invalidate_catalog_snapshots
    invalidate_catalog_snapshots()
    from botend.services.simc_benchmark_result_snapshot import request_snapshot_refresh
    for panel_id in SimcBenchmarkPanel.objects.filter(is_active=True).values_list('pk', flat=True):
        request_snapshot_refresh(panel_id)
    MonitorTask.objects.filter(name='SpecDetailAggregationMonitor', is_active=True).update(
        last_scan_time=timezone.now() - timedelta(days=365))
    WowDataUpdateState.objects.filter(pk=state.pk, revision=state.revision).update(projections_pending=False)


def _release_process_memory():
    """在分支同步或长任务完成后清理巨型 DB2 CSV 缓存并将空闲堆归还操作系统，防止进程常驻吃满内存。"""
    from botend.wow.spell_text import clear_dump_caches
    from botend.services.wow_instance_change_icons import clear_caches as clear_icon_caches
    clear_dump_caches()
    clear_icon_caches()
    gc.collect()
    if sys.platform.startswith('linux'):
        try:
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        except (OSError, AttributeError):
            pass


def sync_game_data(*, monitor_task=None, branches=None, source=None):
    if branches is None:
        branches = _active_branches()
    if not branches or set(branches) - BRANCHES.keys():
        raise ValueError('只支持明确的正式服/PTR/Beta 分支')
    source = source or UpdateSource()
    if isinstance(source, UpdateSource):
        from botend.services.talent_source_retention import source_root
        source_root().mkdir(parents=True, exist_ok=True)
    results, failures = {}, []
    with update_lease(monitor_task) as (task, heartbeat):
        if since := getattr(task, '_wow_data_resume_since', None):
            progress = _daily_branch_progress(since)
            branches = tuple(branch for branch in branches if not progress.get(branch))
        for branch in branches:
            with transaction.atomic():
                assert_lease(task)
                state, _ = WowDataUpdateState.objects.get_or_create(branch=branch)
            run = None
            bundle = None
            version = None
            try:
                if state.projections_pending:
                    refresh_projections(state)
                _maintain_talent_sources(branch, heartbeat)
                observation = source.discover(branch)
                build = observation['build'] if isinstance(observation, dict) else observation
                fingerprint = json.dumps(observation, sort_keys=True) if isinstance(observation, dict) else build
                build_number(build)
                current = WowTalentVersion.objects.filter(key=branch, branch=branch).first()
                for current_build in (state.published_build, current.current_build if current else ''):
                    if current_build and build_number(build)[-1] < build_number(current_build)[-1]:
                        raise ValueError('拒绝旧构建覆盖当前分支')
                with transaction.atomic():
                    assert_lease(task)
                    state.observed_build, state.checked_at = build, timezone.now()
                    state.save(update_fields=['observed_build', 'checked_at'])
                    if isinstance(observation, dict) and 'catalog_build' in observation and observation['catalog_build'] != build:
                        catalog_build = observation['catalog_build']
                        state.status = 'catalog_pending'
                        state.error = f'等待 Raidbots 装备目录更新至 {build}，当前为 {catalog_build or "未知"}'
                        state.save(update_fields=['status', 'error'])
                        results[branch] = {'status': state.status, 'build': state.published_build,
                                           'observed_build': build, 'catalog_build': catalog_build}
                        continue
                    if (state.published_build == build and not state.report.get('missing_fields')
                            and state.report.get('source_fingerprint', state.published_build) == fingerprint):
                        state.status, state.error = 'ready', ''
                        state.save(update_fields=['status', 'error'])
                        results[branch] = {'status': 'unchanged', 'build': state.published_build}
                        continue
                    run = WowDataUpdateRun.objects.create(branch=branch, build=build)
                    run._source_fingerprint = fingerprint
                    if isinstance(observation, dict):
                        run._source_product = observation.get('product')
                    state.status, state.error = 'preparing', ''
                    state.save(update_fields=['status', 'error'])
                with source_access():
                    phase_started = time.monotonic()
                    bundle = source.prepare(branch, build, run, heartbeat)
                    logger.info(f'[WowDataUpdate] {branch}/{build} 来源准备耗时 {time.monotonic() - phase_started:.1f}s')
                    run.report = validate_catalog(bundle, branch, build)
                    with transaction.atomic():
                        assert_lease(task)
                        run.save(update_fields=['report'])
                    phase_started = time.monotonic()
                    version = prepare_talent_version(bundle, branch, build, heartbeat)
                    logger.info(f'[WowDataUpdate] {branch}/{build} 天赋导入耗时 {time.monotonic() - phase_started:.1f}s')
                    run.report.setdefault('missing_fields', []).extend(getattr(version, '_missing_fields', []))
                    heartbeat()
                    phase_started = time.monotonic()
                    state = publish(bundle, version, state, run, task)
                    logger.info(f'[WowDataUpdate] {branch}/{build} 数据发布耗时 {time.monotonic() - phase_started:.1f}s')
                bundle = None
                version = None
                _release_process_memory()
                refresh_projections(state)
                results[branch] = {'status': 'published', **state.report}
                _maintain_talent_sources(branch, heartbeat)
            except MonitorTaskLeaseLost:
                raise
            except Exception as exc:
                with transaction.atomic():
                    assert_lease(task)
                    if run:
                        run.refresh_from_db()
                    # 已发布成功但投影队列失败，绝不能把版本发布状态回滚为失败。
                    if run and run.status == 'running':
                        run.status, run.error, run.finished_at = 'failed', str(exc)[:4000], timezone.now()
                        run.save(update_fields=['status', 'error', 'finished_at'])
                    WowDataUpdateState.objects.filter(pk=state.pk).update(
                        status='projection_pending' if run and run.status == 'published' else 'failed',
                        error=str(exc)[:4000], checked_at=timezone.now())
                failures.append(f'{branch}: {exc}')
            finally:
                bundle = None
                version = None
                _release_process_memory()
            heartbeat()
    if failures:
        raise ValueError('；'.join(failures))
    return results


def _maintain_talent_sources(branch, heartbeat):
    """发布提交后再回收；失败只记录并下轮重试，不能回滚已发布资料。"""
    heartbeat()
    try:
        report = prune_talent_sources(branch)
        if report['removed'] or report['blocked']:
            logger.info('天赋中间文件维护 %s：%s', branch, report)
    except Exception as exc:
        logger.warning('天赋中间文件维护待重试 %s：%s', branch, exc)
    heartbeat()
    try:
        download_report = prune_stale_download_sources(branch, apply=True)
        if download_report['removed'] or download_report['blocked']:
            logger.info('旧构建下载缓存维护 %s：removed=%s bytes=%s blocked=%s',
                        branch, len(download_report['removed']),
                        download_report['deleted_bytes'], len(download_report['blocked']))
    except Exception as exc:
        logger.warning('旧构建下载缓存维护待重试 %s：%s', branch, exc)
