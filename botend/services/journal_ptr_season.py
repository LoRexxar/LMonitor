"""Midnight Season 3 membership (Blizzard development notes 2437748).

Keys are canonical JournalInstance.ID, paired with MapID (not challenge map ID).
Returning instances need distinct public release coordinates alongside retail.
"""
PTR_TIER = {'id': -122, 'name': '至暗之夜第 3 赛季 · 12.2 PTR', 'order': 1202}
RETURNING = {
    67: (725, 'dungeon'),      # The Stonecore
    558: (1195, 'dungeon'),    # Iron Docks
    1022: (1841, 'dungeon'),   # The Underrot
    1189: (2284, 'dungeon'),   # Sanguine Depths
    1197: (2451, 'dungeon'),   # Uldaman: Legacy of Tyr
    1300: (2811, 'dungeon'),   # Midnight Magisters’ Terrace, not 249/585
    1315: (2874, 'dungeon'),   # Maisara Caverns
}
TARGETS = {**RETURNING, 1329: (3062, 'dungeon'), 1327: (3051, 'raid'), 1328: (3086, 'raid')}


KEYSTONE_IDS = frozenset(i for i, (_, kind) in TARGETS.items() if kind == 'dungeon')


def preview_id(journal_id):
    # Keep previously published PTR-only URLs stable. Never overload a retail URL.
    return 1220000 + journal_id if journal_id in RETURNING else journal_id


def published_row(row):
    return {**row, 'id': preview_id(row['id']), 'source_journal_id': row['id'], 'tier_ids': [PTR_TIER['id']]}
