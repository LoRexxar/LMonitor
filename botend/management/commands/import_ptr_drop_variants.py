"""Dry-run by default; admit only the reviewed, sealed release-12 transport."""
import json
from collections import defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from botend.journal_models import JournalEncounter, JournalRelease, JournalState
from botend.models import SeasonMeta, WowItemVariantSnapshot as Variant
from botend.portal.adventure_journal import difficulty_item_context, instance_source
from botend.services.ptr_journal_difficulty import (
    BATCH, BUILD, FIELDS, OVERLAY, PTR_SEASON, RELEASE, digest, selector, shard_index, variant_fields,
)


def check(ok, why):
    if not ok:
        raise CommandError(why)


def read_transport(path):
    data = json.loads(path.read_bytes())
    check({k: digest(v) for k,v in data.items()} == shard_index(), 'unreviewed or incomplete transport')
    return data


class Command(BaseCommand):
    help = 'Preflight central PTR drop variants; pass the reviewed before token to insert atomically.'

    def add_arguments(self, parser):
        parser.add_argument('transport', type=Path)
        parser.add_argument('--apply-before', default=None)

    def handle(self, *args, **opts):
        data = read_transport(opts['transport'])
        token = opts['apply_before']
        def rows(model):
            return model.objects.select_for_update() if token is not None else model.objects.all()
        with transaction.atomic():
            state = rows(JournalState).get(pk='wow-zhCN')
            check(state.active_release_id == RELEASE and not state.sync_token, 'release changed or sync in flight')
            release = rows(JournalRelease).get(pk=RELEASE, locale='zhCN', status='completed')
            season = rows(SeasonMeta).get(season_key=PTR_SEASON, is_active=False, game_build=BUILD,
                       gear_batch_key=BATCH, gear_sync_report__preview_digest=OVERLAY, gear_sync_status='ready')
            ids = sorted({item for records in data.values() for item,_ in records})
            defaults = rows(Variant).filter(season=season, batch_key=BATCH, item__item_id__in=ids, data_branch='ptr',
                        game_build=BUILD, variant_type='drop_equipment', variant_key__startswith='ptr2-tooltip:').select_related('item').order_by('pk')
            item_pks = {}; anchors = []
            for v in defaults:
                item = v.item.item_id; meta = v.metadata; ptr = meta['ptr_item']
                check(item not in item_pks and v.variant_key == f'ptr2-tooltip:{v.item_level}' and
                      meta['variant_scope'] == 'ptr-2-default' and ptr['catalog_type'] == 'equipment' and
                      ptr['inventory_type'] > 0 and ptr['item_class_id'] in (2,4) and ptr['source'] == 'wowhead_ptr_2' and
                      meta['tooltip_evidence']['url'] == f'https://nether.wowhead.com/ptr-2/tooltip/item/{item}?locale=enus',
                      f'unverified existing PTR item {item}')
                item_pks[item] = v.item_id
                anchors.append((v.pk, v.item_id, item, meta['tooltip_evidence']['sha256']))
            check(set(item_pks) == set(ids), 'missing PTR equipment identity')
            instances = sorted({int(k.split(':')[0]) for k in data}); owners = defaultdict(set)
            for boss in rows(JournalEncounter).filter(instance__release=release, instance__journal_id__in=instances).select_related('instance').order_by('pk'):
                for drop in boss.payload['loot']:
                    for diff in drop['difficulty_ids']:
                        if diff in boss.payload['difficulty_ids']:
                            owners[boss.instance.journal_id, diff, drop['item_id']].add((boss.journal_id,drop['id']))
            query = rows(Variant).filter(season=season, batch_key=BATCH, variant_key__startswith=f'ptr2-drop:{RELEASE}:').select_related('item').order_by('pk')
            existing = {(v.item.item_id, v.variant_key):v for v in query}; before = []; pending = []
            for shard, records in sorted(data.items()):
                inst, diff = map(int,shard.split(':')); overlay = release.manifest['ptr_overlays'][str(inst)]
                check(selector(RELEASE, inst, diff, instance_source(release, inst)) and overlay['artifact_sha256'] == OVERLAY, 'journal source mismatch')
                context = difficulty_item_context(release.manifest['catalog']['difficulties'], diff)
                for item, fields in records:
                    drop = fields['metadata']['difficulty_drop']; key = fields['variant_key']
                    check(set(fields) == set(FIELDS) and drop['item_id'] == item and drop['native_instance_id'] == overlay['source_journal_id'] and
                          context == drop['item_context'] and owners[inst,diff,item] == {(drop['encounter_id'],drop['drop_id'])},
                          f'journal owner/context changed: {shard}/{item}')
                    v = existing.pop((item,key), None)
                    check(v is None or digest(variant_fields(v)) == digest(fields), f'conflicting dedicated variant {key}')
                    before.append([item, key, v.pk if v else None])
                    if v is None:
                        pending.append(Variant(item_id=item_pks[item], season=season, batch_key=BATCH, **fields))
            check(not existing, 'extra existing dedicated rows')
            check(len(pending) in (0, len(before)), 'unexpected partial prior import')
            before_hash = digest([RELEASE, season.pk, BATCH, OVERLAY, shard_index(), anchors, before])
            check(len(before) == 786, 'sealed denominator changed')
            if token is not None:
                check(token == before_hash, 'stale before token; obtain a new preflight')
                Variant.objects.bulk_create(pending, batch_size=40)
                saved = {(v.item.item_id,v.variant_key):digest(variant_fields(v)) for v in query.all()}
                check(saved == {(item,f['variant_key']):digest(f) for records in data.values() for item,f in records}, 'central readback mismatch')
        self.stdout.write(json.dumps(dict(release=RELEASE, season=season.pk, batch=BATCH, before=before_hash,
                              existing=len(before)-len(pending), insert=len(pending), applied=token is not None)))
