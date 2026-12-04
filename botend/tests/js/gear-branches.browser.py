"""Real Chromium + Django template, isolated branch fixtures. No external requests."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'LMonitor.settings_test_sqlite')
import django
django.setup()
from django.template import Context, Engine
from playwright.sync_api import expect, sync_playwright

BASE = 'http://localhost/portal/gear-builder/'


def run(browser, width):
    ctx = browser.new_context(viewport={'width': width, 'height': 960}, permissions=['clipboard-read', 'clipboard-write'])
    page = ctx.new_page()
    page.set_default_timeout(5000)
    errors, docs, calls, held = [], [], [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    # Make one uncancellable catalog request to prove isolation even beyond fetch.abort().
    page.add_init_script("""const nativeFetch = window.fetch;
      window.fetch = (url, init) => nativeFetch(url, {...init, signal: undefined});""")
    delay = False
    pending_import = []
    available = True
    ranks_live = False
    loadouts, owned = {}, {}
    writes = []

    def action(name):
        page.locator('#gear-actions-toggle').click()
        page.locator('#gear-' + name).click()

    def route(r):
        uri = urlsplit(r.request.url)
        path, q = uri.path, parse_qs(uri.query)
        ptr = q.get('branch') == ['ptr']
        branch = 'ptr' if ptr else 'retail'
        item_id = 202 if ptr else 101
        variant = dict(id=item_id, key=branch, item_level=item_id, type='drop_equipment', stats={'crit': item_id})
        item: dict = dict(item_id=item_id, name=branch + ' helm', slot='head', variants=[variant])
        catalog = dict(available=available or not ptr, batch_key=branch, game_build=branch)
        if uri.hostname != 'localhost':
            return r.abort()
        if path == '/portal/gear-builder/':
            docs.append(r.request.url)
            html = Engine.get_default().get_template('portal/gear_builder.html').render(Context({
                'request': SimpleNamespace(path=path, user=SimpleNamespace(is_authenticated=True, is_active=False), _character_menu_context={}), 'gear_branch': branch, 'csrf_token': 'local-test-token',
            }))
            return r.fulfill(body=html, content_type='text/html; charset=utf-8')
        if path.startswith('/static/'):
            file = ROOT / path.lstrip('/')
            return r.fulfill(path=file) if file.is_file() else r.abort()
        if '/api/gear-builder/' not in path:
            return r.abort()
        api = path.split('/gear-builder/')[1]
        calls.append((branch, api, r.request.method, q))
        if api == 'bootstrap/':
            classes = [{'key': 'Warrior', 'name': '战士', 'specs': [{'key': 'Fury', 'name': '狂怒'}]},
                       {'key': 'Mage', 'name': '法师', 'specs': [{'key': 'Fire', 'name': '火焰'}]}]
            if not ptr:
                classes[1]['specs'].append({'key': 'Frost', 'name': '冰霜'})
            return r.fulfill(json=dict(classes=classes, catalog=catalog, slots=[{'key': 'head', 'label': '头部'}], rules={}))
        if api == 'catalog/':
            response: dict = dict(items=[item] if catalog['available'] else [], catalog=catalog, snapshot={'state': 'ready', 'generation': branch})
            if ptr and ranks_live:
                item['variants'] = [dict(variant, id=idx, key=key, track=key, track_label=label,
                    track_rank=1, track_max_rank=1, item_level=300, _filter={'sources':['mythic_plus']})
                    for idx, key, label in [(203, 'hero', '英雄'), (204, 'myth', '神话')]]
                response['snapshot']['generation'] = 'ptr:ranked'
            if ptr and delay:
                held.append((r, response))
                return
            return r.fulfill(json=response)
        if api == 'resolve-share/':
            return r.fulfill(json={'batch_key': branch, 'warnings': [], 'equipment': {'head': {'item': item, 'variant': variant, 'gems': []}}})
        if api == 'enhancements/':
            return r.fulfill(json=dict(groups={'gems': [], 'enchants': [], 'embellishments': []}, embellishment_options={},
                                       embellishments_by_equipment={}, snapshot={'state': 'ready', 'generation': branch}))
        if api == 'import-simc/':
            pending_import.append(r)
            return
        method = r.request.method
        if method != 'GET':
            writes.append((branch, api, method, r.request.post_data_json or {}))
        if api == 'online-loadouts/':
            if method == 'GET':
                return r.fulfill(json={'loadouts': list(loadouts.values())})
            body = r.request.post_data_json
            row = dict(id=17, name=body['name'], code=body['code'], class_name='Mage', spec_name='Fire')
            loadouts[17] = row
            return r.fulfill(json={'loadout': row})
        if api == 'online-loadouts/17/':
            if method == 'DELETE':
                del loadouts[17]
                return r.fulfill(json={'success': True})
            return r.fulfill(json={'loadout': loadouts[17]})
        if api == 'owned-items/':
            if method == 'GET':
                return r.fulfill(json={'items': list(owned.values())})
            row = dict(id=29, name=item['name'], item=item, variant=variant, quantity=1)
            owned[29] = row
            return r.fulfill(json={'item': row})
        if api == 'owned-items/29/' and method == 'DELETE':
            del owned[29]
            return r.fulfill(json={'success': True})
        if api == 'short-links/' and method == 'POST':
            return r.fulfill(json={'token': 'generated'})
        if api == 'short-links/generated/':
            return r.fulfill(json={'code': next(body['code'] for _, api, _, body in writes if api == 'short-links/')})
        return r.fulfill(json={'loadouts': [], 'items': []})

    page.route('**/*', route)
    page.goto(BASE)
    retail, ptr = [page.locator(f'[data-game-branch="{b}"]') for b in ('retail', 'ptr')]
    candidate = page.locator('.gear-candidate-row')
    expect(candidate).to_contain_text('retail helm')
    assert page.locator('[data-exclude-source]').evaluate_all('nodes => nodes.map(n => n.dataset.excludeSource)') == ['mythic_plus', 'raid', 'delve']
    page.locator('#gear-class-select').select_option('Mage')
    page.locator('#gear-spec-select').select_option('Frost')
    candidate.click()
    if width < 700:
        page.locator('#gear-detail-close').click()
    expect(page.locator('#gear-slot-list')).to_contain_text('retail helm')
    retail_draft = page.evaluate("localStorage.getItem('wowdaily:gear-builder:v1:Mage:Frost')")
    page.evaluate('window.sameDocument = 731')
    delay = True
    retail.press('ArrowRight')
    expect(ptr).to_be_focused()
    expect(ptr).to_have_attribute('aria-selected', 'true')
    expect(page.locator('#gear-spec-select')).to_have_value('Fire')
    assert page.locator('#gear-open-assistant').count() == 0
    for name in ('save-online', 'copy-short-share', 'mode-owned'):
        expect(page.locator('#gear-' + name)).to_have_count(1)
    expect(page.locator('#gear-slot-list')).not_to_contain_text('retail helm')
    assert held and calls[-1][0] == 'ptr' and calls[-1][3]['class'] == ['Mage'] and calls[-1][3]['spec'] == ['Fire']
    assert page.evaluate("localStorage.getItem('wowdaily:gear-builder:v1:Mage:Frost')") == retail_draft
    page.go_back()
    expect(page.locator('#gear-spec-select')).to_have_value('Frost')
    expect(candidate).to_contain_text('retail helm')
    delay = False
    for r, response in held:
        r.fulfill(json=response)
    expect(candidate).not_to_contain_text('ptr helm')
    # Re-entering retail legitimately refreshes its cached entry from the retail response.
    retail_draft = page.evaluate("localStorage.getItem('wowdaily:gear-builder:v1:Mage:Frost')")
    ptr_start = len(calls)
    page.go_forward()
    expect(candidate).to_contain_text('ptr helm')
    candidate.click()
    if width < 700:
        page.locator('#gear-detail-close').click()
    if width == 1440:
        # One open tab, same batch/item; switching the source must re-read the
        # new publication without silently equipping its first rank.
        ranks_live = True
        select = page.locator('#gear-detail-variant')
        page.locator('#gear-source-filter').select_option('mythic_plus')
        expect(select.locator('option:checked')).to_contain_text('已保存')
        assert select.locator('option:checked').evaluate('option => option.disabled')
        draft = "JSON.parse(localStorage.getItem('wowdaily:gear-builder:ptr-12.2:v1:Mage:Fire')).equipment.head.variant"
        assert page.evaluate(draft)['id'] == 202
        expect(select).to_contain_text('英雄 1/1 · 300')
        expect(select).to_contain_text('神话 1/1 · 300')
        select.select_option('204')
        assert page.evaluate(draft)['key'] == 'myth'
        ranks_live = False
        page.locator('#gear-source-filter').select_option('all')
        expect(select.locator('option:checked')).to_contain_text('已保存')
        select.select_option('202')
    page.locator('#gear-view-editor').press('End')
    expect(page.locator('#gear-preview')).to_be_visible()
    expect(page.locator('#gear-preview-left')).to_contain_text('ptr helm')
    page.locator('#gear-view-preview').press('Home')
    if width < 700:
        page.locator('[data-mobile-view="browser"][role="tab"]').press('End')
        expect(page.locator('.gear-stats-panel')).to_be_visible()
        page.locator('[data-mobile-view="stats"][role="tab"]').press('ArrowLeft')
    page.locator('#gear-mode-equipment').press('ArrowRight')
    expect(page.locator('#gear-enhancement-browser')).to_be_visible()
    page.locator('#gear-mode-enhancement').press('Home')
    page.locator('#gear-actions-toggle').click()
    page.locator('#gear-copy-share').click()
    page.wait_for_function("document.querySelector('#gear-toast-root').innerText.includes('已复制')")
    link = page.evaluate('navigator.clipboard.readText()')
    parsed = urlsplit(link)
    assert parsed.path == '/portal/gear-builder/' and parse_qs(parsed.query)['branch'] == ['ptr']
    assert parse_qs(parsed.query)['code'][0]
    assert page.evaluate("localStorage.getItem('wowdaily:gear-builder:v1:Mage:Frost')") == retail_draft
    assert all(b == 'ptr' for b, *_ in calls[ptr_start:]), calls[ptr_start:]
    assert page.locator('[data-exclude-source]').evaluate_all('nodes => nodes.map(n => n.dataset.excludeSource)') == ['dungeon', 'mythic_plus', 'raid']
    assert page.evaluate('window.sameDocument') == 731 and len(docs) == 1
    bars = [el.bounding_box() for el in page.locator('.gear-toolbar-tabs [role=tablist]').all()]
    assert bars[0]['y'] == bars[1]['y'] and bars[0]['height'] == bars[1]['height']
    assert 0 <= bars[0]['x'] and bars[1]['x'] + bars[1]['width'] <= width
    assert not page.get_by_text('装等与属性来自 PTR-2', exact=False).count()
    assert page.locator('#portal-primary-nav a[href*="gear-builder"]').count() == 1
    if out := os.getenv('GEAR_BROWSER_OUTPUT'):
        expect(page.locator('#gear-toast-root')).to_be_empty()
        page.screenshot(path=str(Path(out) / f'ui-{width}.png'))
    # Mounting, navigating, equipping and copying a full link never store account records.
    assert not writes, writes
    action('save-online')
    page.locator('#gear-online-name').fill('PTR test')
    page.locator('#gear-online-submit').click()
    expect(page.locator('#gear-online-list')).to_contain_text('PTR test')
    page.locator('#gear-online-dialog button[value=cancel]').last.click()
    page.locator('#gear-loadout-toggle').click()
    page.locator('[data-overwrite-online-loadout]').click()
    page.wait_for_function("document.querySelector('#gear-toast-root').innerText.includes('覆盖线上')")
    page.on('dialog', lambda dialog: dialog.accept())
    page.locator('[data-load-online-loadout]').click()
    expect(page.locator('#gear-loadout-panel')).to_be_hidden()
    page.locator('#gear-loadout-toggle').click()
    page.locator('[data-delete-online-loadout]').click()
    expect(page.locator('[data-delete-online-loadout]')).to_have_count(0)
    page.locator('#gear-loadout-close').click()
    page.locator('[data-add-owned]').click()
    expect(page.locator('[data-add-owned]')).to_contain_text('已加入')
    page.locator('#gear-mode-equipment').press('End')
    expect(page.locator('#gear-mode-owned')).to_be_focused()
    expect(page.locator('#gear-owned-list')).to_contain_text('ptr helm')
    page.locator('[data-remove-owned]').click()
    expect(page.locator('[data-equip-owned]')).to_have_count(0)
    page.locator('#gear-mode-owned').press('Home')
    action('copy-short-share')
    page.wait_for_function("document.querySelector('#gear-toast-root').innerText.includes('短链接已复制')")
    short = page.evaluate('navigator.clipboard.readText()')
    assert short == BASE + '?branch=ptr&share=generated'
    assert [(b, a, m) for b, a, m, _ in writes] == [
        ('ptr', 'online-loadouts/', 'POST'), ('ptr', 'online-loadouts/', 'POST'),
        ('ptr', 'online-loadouts/17/', 'DELETE'), ('ptr', 'owned-items/', 'POST'),
        ('ptr', 'owned-items/29/', 'DELETE'), ('ptr', 'short-links/', 'POST'),
    ], writes
    assert 'id' not in writes[0][3] and writes[1][3]['id'] == 17 and writes[3][3]['variant_id'] == 202
    assert all(b == 'ptr' for b, *_ in calls[ptr_start:])
    page.goto(short)
    expect(ptr).to_have_attribute('aria-selected', 'true')
    expect(page.locator('#gear-slot-list')).to_contain_text('ptr helm')
    assert ('ptr', 'short-links/generated/', 'GET') in [c[:3] for c in calls]
    # Returning to this same share entry restores edits, not the original import.
    action('clear')
    expect(page.locator('#gear-slot-list')).not_to_contain_text('ptr helm')
    retail.click()
    expect(candidate).to_contain_text('retail helm')
    page.go_back()
    expect(page.locator('.gear-builder-page')).to_have_attribute('aria-busy', 'false')
    expect(page.locator('#gear-slot-list')).not_to_contain_text('ptr helm')
    draft = page.evaluate("JSON.parse(localStorage.getItem('wowdaily:gear-builder:ptr-12.2:v1:Mage:Fire'))")
    assert not draft['equipment'] and [c[:3] for c in calls].count(('ptr', 'short-links/generated/', 'GET')) == 1
    # A new navigation to the link, rather than reloading the consumed entry.
    retail.click()
    expect(candidate).to_contain_text('retail helm')
    page.goto(short)
    expect(page.locator('#gear-slot-list')).to_contain_text('ptr helm')
    assert [c[:3] for c in calls].count(('ptr', 'short-links/generated/', 'GET')) == 2
    # Non-canonical whitespace makes even a silent normalize/persist observable.
    retail.click()
    expect(candidate).to_contain_text('retail helm')
    key = 'wowdaily:gear-builder:ptr-12.2:v1:Mage:Fire'
    saved = page.evaluate("k => {const v = ' ' + localStorage.getItem(k); localStorage.setItem(k,v); return v}", key)
    before = len(calls)
    available = False
    ptr.click()
    expect(page.locator('#gear-catalog-status')).to_contain_text('尚未同步')
    expect(page.locator('#gear-slot-list')).to_contain_text('ptr helm')
    expect(page.locator('.gear-builder-page')).to_have_attribute('aria-busy', 'false')
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    retail.click()
    expect(candidate).to_contain_text('retail helm')
    assert page.evaluate('k => localStorage.getItem(k)', key) == saved
    assert ('ptr', 'resolve-share/', 'POST') not in [c[:3] for c in calls[before:]]
    available = True
    page.go_back()
    expect(candidate).to_contain_text('ptr helm')
    expect(page.locator('#gear-slot-list')).to_contain_text('ptr helm')
    # Back can leave a modal with an import in flight. A late parser result must
    # not trigger its second request (bulk-owned save) or replace either draft.
    action('import-simc')
    page.locator('#gear-simc-input').fill('mage="fixture"\nspec=fire')
    page.evaluate("window.oldSubmit = document.querySelector('#gear-simc-submit')")
    with page.expect_request('**/import-simc/?branch=ptr'):
        page.locator('#gear-simc-submit').click()
    draft_before = page.evaluate('k => localStorage.getItem(k)', key)
    page.go_back()
    expect(candidate).to_contain_text('retail helm')
    pending_import.pop().fulfill(json={'owned_equipment': [{'slot': 'head', 'variant_id': 202, 'item_id': 202}]})
    page.wait_for_function('!oldSubmit.disabled')
    assert page.evaluate('k => localStorage.getItem(k)', key) == draft_before
    expect(page.locator('#gear-open-assistant')).to_have_count(1)
    assert len(writes) == 6
    assert not errors, errors
    print(f'{width}px: history, stale response, keyboard, draft/outage recovery, PTR loadouts/owned/short link and alignment passed; {len(calls)} API calls')
    ctx.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 390):
            run(browser, width)
        browser.close()
