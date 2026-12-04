"""Resolve known FileDataIDs offline; never substitute a retail SpellID mapping."""
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3

from botend.services.site_image_assets import published_image_url


@lru_cache(maxsize=256)
def _released(file_ids):
    urls = {}
    for fid in file_ids:
        for source in (f'/portal/adventure-journal/art/{fid}/?v=2',
                       f'https://assets-ng.maxroll.gg/wow/icons/{fid}.webp',
                       f'https://oss.wowdaily.cn/wow_icons_oss/small/{fid}.jpg'):
            if url := published_image_url(source):
                urls[fid] = url
                break
    missing = sorted(set(file_ids) - urls.keys())
    # The shipped icon table binds a filename to a FileDataID. Its older
    # spell table is deliberately NOT a source for PTR spell identities.
    path = Path(__file__).resolve().parents[1] / 'data/combat_spell_icons.sqlite3'
    if missing and path.is_file():
        with closing(sqlite3.connect(path.as_uri() + '?immutable=1&mode=ro', uri=True)) as db:
            for fid, name in db.execute('SELECT file_id, name FROM icon WHERE file_id IN (SELECT value FROM json_each(?))',
                                        (json.dumps(missing),)):
                if url := published_image_url(f'https://wow.zamimg.com/images/wow/icons/medium/{name}.jpg'):
                    urls[fid] = url
    return urls


def section_icon_urls(sections):
    return _released(tuple(sorted({row['icon'] for row in sections
                                   if type(row.get('icon')) is int and row['icon'] > 0})))
