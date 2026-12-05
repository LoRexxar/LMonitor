"""Resolve a talent icon from its exact-build TraitNodeEntry identity."""
import re


def _positive_int(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def ptr_talent_icon_sources(icon):
    from botend.templatetags.wow_tags import named_icon_source

    if re.fullmatch(r'[a-z0-9_-]{1,160}\.tga', icon or ''):
        return (f'https://render.worldofwarcraft.com/us/icons/56/{icon}.jpg',)
    if small := named_icon_source(icon, 'small'):
        return (small, named_icon_source(icon, 'large'),
                'https://render.worldofwarcraft.com/us/icons/56/' + small.rsplit('/', 1)[-1])
    return (icon,) if icon else ()


def ptr_talent_display_icon(icon):
    from botend.services.site_image_assets import exact_receipt_url, published_image_url

    sources = ptr_talent_icon_sources(icon)
    if not sources:
        return ''
    primary, *alternates = sources
    if alternates:
        if published_image_url(primary):
            return icon
        return next((source for source in alternates if exact_receipt_url(source)), icon)
    return primary


def file_data_icon_source(file_id):
    return f'https://assets-ng.maxroll.gg/wow/icons/{file_id}.webp' if file_id else ''


def ptr_talent_entry_icon(file_id, slug):
    from botend.services.site_image_assets import exact_receipt_url
    from botend.templatetags.wow_tags import wow_icon

    # 文件 ID 直出图只在已有发布凭据时使用；保留尚未发布的原始名称供定向补图。
    numeric = file_data_icon_source(file_id)
    if exact_receipt_url(numeric) and not wow_icon(ptr_talent_display_icon(slug), 'small'):
        return numeric
    return slug


def resolve_talent_entry_icon(entry_id, entry_definitions, definitions, spell_misc, icon_names):
    """Return (FileDataID, CDN slug); unresolved slug remains empty.

    ``SpellIconFileDataID`` is the normal talent art. ``ActiveIconFileDataID``
    is a distinct active-state image, usable only if the normal ID is zero.
    A named override belongs to the exact entry, never its sibling TraitNode.
    """
    definition = definitions.get(_positive_int(entry_definitions.get(entry_id))) or {}
    if not definition:
        return 0, ''
    file_id = _positive_int(definition.get('OverrideIcon'))
    if not file_id:
        for field in ('VisibleSpellID', 'SpellID', 'OverridesSpellID'):
            spell_id = _positive_int(definition.get(field))
            misc = spell_misc.get(spell_id) if spell_id else None
            if not misc:
                continue
            file_id = (_positive_int(misc.get('SpellIconFileDataID'))
                       or _positive_int(misc.get('ActiveIconFileDataID')))
            if file_id:
                break
    slug = re.sub(r'\s+', '', str(icon_names.get(file_id) or '').strip()).lower()
    return file_id, slug
