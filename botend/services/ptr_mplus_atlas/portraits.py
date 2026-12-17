"""怪物头像只从手册、客户端与 MDT 明确关联的文件号或显示编号生成。"""
import hashlib
import json
import re
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageOps
from requests import RequestException

from botend.services.download_checkpoint import atomic_bytes
from .client_data import JOURNAL_NPC_NAMES, canonical, rows


IMAGE_HEADERS = {
    'User-Agent': 'Mozilla/5.0',
    'Accept': 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8',
}


def positive(value):
    value = str(value or '')
    return int(value) if re.fullmatch(r'[1-9]\d{0,9}', value) else 0


def mdt_displays(directory, lua=None):
    paths = sorted(directory.glob('mdt_*.json'), key=lambda p: list(map(int, re.findall(r'\d+', p.stem))))
    displays = {}
    for path in paths:
        data = json.loads(path.read_bytes())
        for dungeon in data.get('dungeons', []):
            for enemy in dungeon.get('enemies', []):
                npc = positive(enemy.get('npc_id') or enemy.get('npcId'))
                display = positive(enemy.get('displayId') or enemy.get('metadata', {}).get('display_id'))
                if npc and display:
                    displays[npc] = display
    if lua:
        # 仅配对同一个 Lua 表内的直接字段，不执行插件源码。
        pairs = defaultdict(set)
        for path in lua.rglob('*.lua'):
            stack = []
            for match in re.finditer(
                    r"""--[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{}]|"""
                    r"""(?:\[\s*["'](id|displayId)["']\s*\]|\b(id|displayId))\s*=\s*(\d+)\b""",
                    path.read_text(encoding='utf-8-sig')):
                if match[0] == '{':
                    stack.append({})
                elif stack and match[0] == '}':
                    item = stack.pop()
                    if item.get('id') and item.get('displayId'):
                        pairs[item['id']].add(item['displayId'])
                elif stack and match[3]:
                    stack[-1][match[1] or match[2]] = positive(match[3])
        for npc, values in pairs.items():
            if len(values) == 1:
                displays.setdefault(npc, next(iter(values)))
    return displays


def sources(db2, assets, ids, mdt):
    journal = {(int(r['JournalEncounterID']), int(r['OrderIndex'])): r
               for r in rows(db2 / 'JournalEncounterCreature.csv')}
    creatures = {int(r['ID']): positive(r.get('DisplayID_0')) for r in rows(assets / 'Creature.csv')
                 if int(r['ID']) in ids}
    displays = {}
    for npc in ids:
        member = journal.get(JOURNAL_NPC_NAMES.get(npc), {})
        displays[npc] = (positive(member.get('CreatureDisplayInfoID')) or creatures.get(npc)
                         or mdt.get(npc))
    info = assets / 'CreatureDisplayInfo.csv'
    wanted = set(displays.values())
    textures = {int(r['ID']): positive(r.get('PortraitTextureFileDataID')) for r in rows(info)
                if int(r['ID']) in wanted} if info.is_file() else {}
    for npc in sorted(ids):
        member = journal.get(JOURNAL_NPC_NAMES.get(npc), {})
        display = displays[npc]
        yield npc, display, (positive(member.get('IconFileDataID')) or positive(member.get('FileDataID'))
                             or textures.get(display))


def square(data):
    with Image.open(BytesIO(data), formats=['BLP', 'PNG', 'WEBP', 'JPEG']) as im:
        if max(im.size) > 4096 or min(im.size) < 8:
            raise ValueError('无效头像尺寸')
        buf = BytesIO()
        ImageOps.fit(im.convert('RGBA'), (96, 96), Image.Resampling.LANCZOS).save(buf, 'WEBP', quality=90)
        return buf.getvalue()


def thumbnail(session, display, cache):
    for path in cache.get(display, ()):
        try:
            data = path.read_bytes()
            if path.name == f'display-{display}.webp':
                with Image.open(BytesIO(data), formats=['WEBP']) as image:
                    if image.size == (96, 96):
                        image.load()
                        return data
            return square(data)
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    if session is None:
        return
    suffix = f'webthumbs/npc/{display % 256}/{display}.webp'
    for url in (f'https://oss.wowdaily.cn/mythic-planner/model-previews/{display}.webp',
                f'https://wow.zamimg.com/modelviewer/ptr2/{suffix}',
                f'https://wow.zamimg.com/modelviewer/live/{suffix}'):
        try:
            with session.get(url, headers=IMAGE_HEADERS, timeout=(5, 12), stream=True, allow_redirects=False) as response:
                if response.status_code != 200:
                    continue
                data = bytearray()
                for block in response.iter_content(65536):
                    data.extend(block)
                    if len(data) > 4 * 1024 * 1024:
                        raise ValueError('头像过大')
                return square(data)
        except (RequestException, OSError, ValueError, Image.DecompressionBombError):
            continue


def prepare_portraits(assets, db2, ids, lua):
    root = Path(settings.BASE_DIR)
    mdt = mdt_displays(root / 'botend/data/mythic_planner', lua)
    cache = defaultdict(list)
    for path in (root / 'static/portal/mythic_planner').rglob('*.webp'):
        if positive(path.stem) and any(p in ('portraits', 'npc', 'models') for p in path.parts):
            cache[int(path.stem)].append(path)
    out = assets.out / 'portraits'
    out.mkdir(exist_ok=True)
    found, missing = {}, []
    for npc, display, fid in sources(db2, assets.out, {canonical(i) for i in ids}, mdt):
        if fid:
            try:
                raw = out / f'{fid}.blp'
                assets.image(raw, fid)
                assets.hashes.pop(f'portraits/{fid}.blp', None)
                data = square(raw.read_bytes())
                key = f'file-{fid}'
            except (OSError, ValueError, RequestException, Image.DecompressionBombError):
                data = None
        else:
            data = None
        if not data and display:
            key = f'display-{display}'
            path = out / f'{key}.webp'
            if path.is_file():
                cache[display].insert(0, path)
            data = thumbnail(assets.session, display, cache)
        if not data:
            missing.append(npc)
            continue
        path = out / f'{key}.webp'
        if not path.exists() or path.read_bytes() != data:
            atomic_bytes(path, data)
        found[str(npc)] = dict(key=key, sha256=hashlib.sha256(data).hexdigest())
    return found, missing


def load_portraits(source, images):
    path = source / 'atlas-source.json'
    result = {}
    if path.is_file():
        for npc, entry in json.loads(path.read_bytes()).get('portraits', {}).items():
            key = entry['key']
            if not re.fullmatch(r'(file|display)-[1-9]\d*', key):
                continue
            try:
                data = (source / 'portraits' / f'{key}.webp').read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                if digest != entry['sha256']:
                    continue
                with Image.open(BytesIO(data), formats=['WEBP']) as image:
                    if image.size != (96, 96):
                        continue
                    image.load()
                images[digest] = data
                result[npc] = digest
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
    return result
