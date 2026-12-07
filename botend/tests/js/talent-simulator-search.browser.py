"""Focused browser contract; requires Django + Playwright with Chromium.

Run: python3 botend/tests/js/talent-simulator-search.browser.py
Kept beside the standalone JS tests, outside Django's test discovery so the
optional browser dependency does not expand the ordinary backend test suite.

The API is intercepted with small render-model fixtures; the real template, CSS,
and unmodified simulator script execute in Chromium. No database/server needed.
"""
import copy
import json
import math
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import parse_qs, urlparse

from django.template import Context, Engine
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
SIMULATOR_ASSETS = {
    "/static/portal/js/player-talent-tree.js",
    "/static/portal/js/talent_simulator.js",
    "/static/portal/css/talent_simulator.css",
    "/static/portal/css/talent-tree-theme.css",
}


def simulator_payload(spec="Blood", hero="", empty=False):
    # Synthetic content exercises the actual display/raw fields from
    # botend.portal.talent_simulator._decorate_render_model, not a locale map.
    nodes = [
        dict(node_key="class:1", tree_type="class", display_name="符文护盾",
             name="Rune Shield", display_desc="吸收伤害 [10%]", points=0,
             icon_url="https://oss.wowdaily.cn/shield.jpg"),
        dict(node_key="class:2", tree_type="class", display_name="防御姿态",
             display_desc="获得护盾效果", points=0, parents=[1],
             icon_url="https://oss.wowdaily.cn/defense.jpg"),
        dict(node_key="class:3", tree_type="class", display_name="当前选项",
             display_desc="无关效果", points=1, selected=True, is_choice_node=True,
             icon_url="https://oss.wowdaily.cn/choice.jpg", choice_selection=0, choice_options=[
                 dict(display_name="当前选项", display_desc="无关效果", icon_url="https://oss.wowdaily.cn/choice.jpg"),
                 dict(display_name="备用护盾", display_desc="触发 Arcane Burst"),
             ]),
        dict(node_key="class:4", tree_type="class", display_name="普通攻击",
             display_desc=None, points=0),
    ]
    if spec == "Frost":
        nodes = [dict(node_key="spec:5", tree_type="spec", display_name="冰霜护盾",
                      display_desc="冰霜效果", points=0)]
    if hero:
        nodes.append(dict(node_key="hero:6", tree_type="hero", display_name="英雄护盾",
                          display_desc="英雄效果", points=0))
    for i, node in enumerate(nodes):
        node.update(node_id=i + 1, talent_id=i + 100, x=70 + i * 90, y=100,
                    width=36, height=36, max_points=1, row=1000)
    paths = [] if spec != "Blood" else [
        dict(parent_key="class:1", child_key="class:2", svg_path="M88 118 L178 118"),
        dict(parent_key="class:1", child_key="class:3", svg_path="M88 118 L268 118"),
    ]
    return dict(
        success=True, class_name="DeathKnight", spec_name=spec,
        class_cn="测试职业", spec_cn=spec, build_code="fixture-code",
        parse_status="success", active_hero_subtree=hero,
        hero_subtrees=[dict(id="1", title="测试英雄一"), dict(id="2", title="测试英雄二")],
        render_model=dict(layout=dict(width=900, height=680), trees=[] if empty else [
            dict(tree_type="class", title="测试树", nodes=nodes, paths=paths,
                 panel=dict(x=0, y=0, width=850, height=650)),
        ]),
    )


def simulator_html():
    import django
    from django.conf import settings

    if not settings.configured:
        settings.configure(STATIC_URL="/static/")
        django.setup()
    engine = Engine(
        dirs=[str(ROOT / "templates")],
        libraries={"static": "django.templatetags.static"},
        loaders=[("django.template.loaders.locmem.Loader", {
            "portal/_header.html": "", "shared/_site_images.html": "",
        }), "django.template.loaders.filesystem.Loader"],
    )
    return engine.get_template("portal/talent_simulator.html").render(Context(dict(
        mini_mode=False, class_name="DeathKnight", spec_name="Blood",
        default_talent_version={"key": "retail"},
        talent_versions=[dict(key="retail"), dict(key="ptr")],
        specs_payload=[dict(class_name="DeathKnight", class_cn="测试职业", specs=[
            dict(spec_name="Blood", spec_cn="鲜血"),
            dict(spec_name="Frost", spec_cn="冰霜"),
        ])],
    )))


def gated_payload():
    payload = simulator_payload()
    payload["hero_subtrees"] = []
    model = payload["render_model"]
    model["trees"] = []
    for type_, panel_x in (("class", 12), ("spec", 456)):
        nodes = []
        for index in range(8):
            nodes.append(dict(
                node_key=f"{type_}:{index + 1}", tree_type=type_, node_id=index + 1,
                display_name=f"测试天赋 {index + 1}", points=0, max_points=4,
                row=1000 * (index + 1), x=panel_x + 38 + (index % 2) * 61,
                y=48 + index * 61, width=36, height=36,
            ))
        paths = [dict(parent_key=f"{type_}:1", child_key=f"{type_}:2", svg_path="M0 0 L1 1")]
        if type_ == "class":
            nodes.append(dict(nodes[0], node_key="class:90", node_id=90, x=panel_x + 180,
                              points=1, selected=True, purchased=False))
        model["trees"].append(dict(tree_type=type_, title=type_, nodes=nodes, paths=paths,
                                   panel=dict(x=panel_x, y=0, width=425, height=620)))
    return payload


def arrow_geometry(path):
    return path.evaluate("""edge => {
        const stage = edge.closest('.talent-render-stage');
        function center(key) {
            const card = stage.querySelector(`[data-node-key="${key}"]`);
            return {x: parseFloat(card.style.left) + parseFloat(card.style.width) / 2,
                y: parseFloat(card.style.top) + parseFloat(card.style.height) / 2};
        }
        const parent = center(edge.dataset.parentKey);
        const child = center(edge.dataset.childKey);
        const start = edge.getPointAtLength(0);
        const end = edge.getPointAtLength(edge.getTotalLength());
        const marker = document.getElementById(edge.getAttribute('marker-end').slice(5, -1));
        return {start: Math.hypot(start.x - parent.x, start.y - parent.y),
            end: Math.hypot(end.x - child.x, end.y - child.y),
            angle: Math.atan2(end.y - start.y, end.x - start.x),
            units: marker.getAttribute('markerUnits'),
            fill: getComputedStyle(marker.firstElementChild).fill,
            stroke: getComputedStyle(edge).stroke,
            id: marker.id};
    }""")


def shared_tree_html():
    from django.conf import settings
    if not settings.configured:
        simulator_html()
    engine = Engine(dirs=[str(ROOT / "botend/templates")], libraries={
        "wow_tags": "botend.templatetags.wow_tags", "l10n": "django.templatetags.l10n",
    })
    model = simulator_payload()["render_model"]
    for node in model["trees"][0]["nodes"]:
        node.update(name=node["display_name"], description=node["display_desc"] or '')
        for option in node.get("choice_options", []):
            option.update(name=option["display_name"], description=option["display_desc"])
    model["trees"][0]["nodes"][0].update(points=1, selected=True)
    model["trees"][0]["nodes"][1].update(y=190)
    tree = engine.get_template("portal/spec_detail/_talent_tree.html").render(Context({"render_model": model}))
    return f"""<!doctype html><html><meta charset="utf-8" name="viewport" content="width=device-width, initial-scale=1">
    <link rel="stylesheet" href="/static/portal/css/talent-tree-theme.css">
    <link rel="stylesheet" href="/static/portal/css/player-talent-tree.css">
    <main>{tree}</main><script src="/static/portal/js/player-talent-tree.js"></script></html>"""


def touch_payload(spec, hero):
    payload = simulator_payload(spec, hero)
    model = payload["render_model"]
    model["layout"].update(width=1080, height=1050)
    tree = model["trees"][0]
    tree["panel"].update(width=450, height=1000)
    if spec != "Blood":
        return payload
    available, locked, choice, granted, *hero_nodes = tree["nodes"]
    available.update(x=145, y=155, display_desc="每次攻击吸收伤害。[10%]\n" * 140)
    locked.update(x=190, y=155)
    choice.update(x=785, y=700, points=0, selected=False, tree_type="spec", node_key="spec:3")
    granted.update(x=250, y=155, points=1, selected=True, purchased=False, display_name="默认赠送")
    tree["nodes"] = [available, locked, granted]
    model["trees"].append(dict(tree_type="spec", title="专精天赋", nodes=[choice], paths=[],
                               panel=dict(x=700, y=0, width=360, height=1000)))
    if hero_nodes:
        hero_nodes[0].update(x=530, y=180)
        model["trees"].append(dict(tree_type="hero", title="英雄天赋", nodes=hero_nodes, paths=[],
                                   panel=dict(x=465, y=0, width=220, height=1000)))
    return payload


def swipe(page, cdp, x, y, dx, dy):
    def dispatch(event_type, points):
        cdp.send("Input.dispatchTouchEvent", {"type": event_type, "touchPoints": points})

    dispatch("touchStart", [{"x": x, "y": y}])
    for step in range(1, 11):
        page.wait_for_timeout(28)
        dispatch("touchMove", [{"x": x + dx * step / 10, "y": y + dy * step / 10}])
    page.wait_for_timeout(100)
    dispatch("touchEnd", [])


class TalentSimulatorSearchBrowserTest(unittest.TestCase):
    def test_shared_tree_styles_edges_again_after_simc_refresh(self):
        html = shared_tree_html()
        with sync_playwright() as pw, pw.chromium.launch() as browser:
            page = browser.new_page()

            def route_request(route):
                path = urlparse(route.request.url).path
                if path.startswith('/static/portal/'):
                    route.fulfill(path=str(ROOT / path.lstrip('/')))
                else:
                    route.fulfill(content_type="text/html", body=html)

            page.route('**/*', route_request)
            page.goto('https://talent.test/')
            paths = page.locator('.talent-path')
            expect(paths.nth(0)).to_have_css('stroke-dasharray', '5px, 5px')
            expect(paths.nth(1)).to_have_css('stroke-dasharray', 'none')
            self.assertGreater(float(paths.nth(1).evaluate("el => parseFloat(getComputedStyle(el).strokeWidth)")),
                               float(paths.nth(0).evaluate("el => parseFloat(getComputedStyle(el).strokeWidth)")))
            panel = page.locator('.talent-panel')
            expect(panel).to_have_css('background-image', 'linear-gradient(rgb(239, 242, 246), rgb(232, 237, 243))')
            edge = arrow_geometry(paths.nth(0))
            self.assertAlmostEqual(edge["start"], 17, places=3)
            self.assertAlmostEqual(edge["end"], 19.5, places=3)
            self.assertAlmostEqual(edge["angle"], math.pi / 4, places=3)
            self.assertEqual(edge["units"], "userSpaceOnUse")
            self.assertEqual(edge["fill"], edge["stroke"])
            page.locator('html').evaluate("el => { el.dataset.theme = 'dark'; }")
            expect(panel).to_have_css('background-image', 'linear-gradient(rgb(33, 39, 51), rgb(27, 32, 42))')
            unselected = page.locator('[data-node-key="class:2"]')
            expect(unselected).to_have_css('opacity', '0.54')
            box = unselected.bounding_box()
            unselected.hover()
            self.assertEqual(unselected.bounding_box(), box)
            page.locator('main').evaluate("""el => {
                const updated = el.firstElementChild.cloneNode(true);
                updated.querySelector('[data-node-key="class:1"]').classList.remove('is-selected');
                el.replaceChildren(updated);
                document.dispatchEvent(new Event('simc:reference-updated'));
            }""")
            expect(page.locator('.talent-path.is-locked')).to_have_count(2)
            expect(paths.nth(0)).to_have_css('stroke-width', '2px')
            expect(page.locator('.talent-stage-svg defs[data-talent-arrows]')).to_have_count(1)
            updated = arrow_geometry(paths.nth(0))
            self.assertNotEqual(updated["id"], edge["id"])
            self.assertEqual(updated["fill"], updated["stroke"])
            self.assertAlmostEqual(updated["end"], 19.5, places=3)

    def test_gate_points_and_centered_arrows_update_in_place(self):
        html = simulator_html()
        with sync_playwright() as pw, pw.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1200, "height": 900})

            def route_request(route):
                path = urlparse(route.request.url).path
                if path == "/portal/api/talents/simulator/":
                    route.fulfill(json=gated_payload())
                elif path == "/portal/api/talents/simulator/encode/":
                    route.fulfill(json={"success": True, "build_code": "fixture-edited"})
                elif path == "/portal/talents/":
                    route.fulfill(content_type="text/html", body=html)
                elif path in SIMULATOR_ASSETS:
                    route.fulfill(path=str(ROOT / path.lstrip("/")))
                else:
                    route.fulfill(body="")

            page.route('**/*', route_request)
            page.goto('https://talent.test/portal/talents/')
            gates = page.locator('.talent-gate-line')
            expect(gates).to_have_count(4)
            expect(gates).to_have_text(['8', '23', '8', '20'])
            gates.evaluate_all("""lines => {
                window.originalGates = lines.map(el => [el, el.querySelector('.talent-gate-badge').firstChild]);
            }""")
            path = page.locator('.talent-path[data-parent-key="class:1"]')
            geometry = arrow_geometry(path)
            self.assertAlmostEqual(geometry['angle'], math.pi / 4, places=3)
            self.assertAlmostEqual(geometry['start'], 17, places=3)
            self.assertAlmostEqual(geometry['end'], 19.5, places=3)
            self.assertEqual(geometry['fill'], geometry['stroke'])
            self.assertEqual(geometry['units'], 'userSpaceOnUse')
            gate = gates.first
            self.assertAlmostEqual(gate.evaluate("""el => {
                const center = el.getBoundingClientRect();
                const upper = document.querySelector('[data-node-key="class:4"]').getBoundingClientRect();
                const lower = document.querySelector('[data-node-key="class:5"]').getBoundingClientRect();
                return (center.top + center.bottom - upper.bottom - lower.top) / 2;
            }"""), 0, delta=1)

            def spend(tree, node, count=1, button='left'):
                target = page.locator(f'[data-node-key="{tree}:{node}"]')
                for _ in range(count):
                    target.click(button=button)

            parent = page.locator('[data-node-key="class:1"]')
            parent.scroll_into_view_if_needed()
            box = parent.bounding_box()
            spend('class', 1, 4)
            expect(gates).to_have_text(['4', '19', '8', '20'])
            expect(path).to_have_class(re.compile(r'is-unlocked'))
            spend('class', 2, 4)
            expect(gate).to_have_attribute('data-gate-remaining', '0')
            expect(gate).to_have_attribute('title', '第5层已解锁')
            expect(gate).to_have_text('✓')
            expect(path).to_have_class(re.compile(r'is-active'))
            self.assertEqual(parent.bounding_box(), box)
            spend('class', 2, button='right')
            expect(gates).to_have_text(['1', '16', '8', '20'])
            spend('class', 2)
            for tree, ranks in (('class', (4, 4, 3, 4, 4, 4)),
                                ('spec', (4, 4, 4, 4, 4, 0))):
                for node, rank in enumerate(ranks, 1):
                    if tree == 'class' and node <= 2:
                        continue
                    spend(tree, node, rank)
            expect(gates).to_have_text(['✓', '✓', '✓', '✓'])
            expect(page.locator('.talent-gate-line.is-unlocked')).to_have_count(4)
            updated = arrow_geometry(path)
            self.assertEqual(updated['fill'], updated['stroke'])
            self.assertAlmostEqual(updated['angle'], geometry['angle'])
            self.assertNotEqual(updated['id'], geometry['id'])
            page.locator('#talent-reset-btn').click()
            expect(gates).to_have_text(['8', '23', '8', '20'])
            self.assertTrue(gates.evaluate_all("""lines => lines.every((el, i) =>
                el === originalGates[i][0] && el.querySelector('.talent-gate-badge').firstChild === originalGates[i][1])"""))

    def test_search_highlights_without_editing_build_and_survives_redraws(self):
        html = simulator_html()
        requests = []
        fail_next = False
        ptr_has_tree = False
        with sync_playwright() as pw, pw.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1200, "height": 900})
            page.add_init_script("window.publishedImageUrl = value => value || ''")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route_request(route):
                nonlocal fail_next
                url = urlparse(route.request.url)
                if url.path == "/portal/api/talents/simulator/":
                    params = parse_qs(url.query)
                    requests.append((route.request.method, params))
                    if fail_next:
                        fail_next = False
                        route.fulfill(status=500, json={"success": False, "error": "测试加载失败"})
                    else:
                        route.fulfill(json=simulator_payload(
                            spec=params.get("spec", ["Blood"])[0],
                            hero=params.get("hero", [""])[0],
                            empty=params.get("version") == ["ptr"] and not ptr_has_tree,
                        ))
                elif url.path == "/portal/api/talents/simulator/encode/":
                    requests.append((route.request.method, json.loads(route.request.post_data)))
                    route.fulfill(json={"success": True, "build_code": "fixture-edited"})
                elif url.path == "/portal/talents/":
                    route.fulfill(content_type="text/html", body=html)
                elif url.path in SIMULATOR_ASSETS:
                    route.fulfill(path=str(ROOT / url.path.lstrip("/")))
                else:
                    route.fulfill(body="")

            page.route("**/*", route_request)
            page.goto("https://talent.test/portal/talents/")
            nodes = page.locator(".talent-node-card--tree")
            matches = page.locator(".talent-node-card--tree.is-search-match")
            expect(nodes).to_have_count(4)
            search = page.get_by_role("searchbox", name="搜索天赋")
            expect(search).to_have_count(1)
            layout = search.evaluate("""el => {
                const box = el.getBoundingClientRect();
                const container = el.closest('.talent-tree-search');
                return {width: box.width, height: box.height,
                    aboveTree: container?.nextElementSibling?.id === 'talent-stage-container',
                    inWorkspace: !!container?.closest('.talent-sim-workspace')};
            }""")
            self.assertTrue(layout['aboveTree'] and layout['inWorkspace'])
            self.assertLessEqual(layout['width'], 280)
            self.assertLessEqual(layout['height'], 34)
            status = page.locator("#talent-search-status")
            clear = page.get_by_role("button", name="清空搜索")
            before = page.evaluate("""() => ({url: location.href,
                code: document.querySelector('#talent-build-code-output').textContent,
                nodes: [...document.querySelectorAll('[data-node-key]')].map(n =>
                    [n.dataset.nodeKey, n.getAttribute('aria-pressed'), n.getAttribute('aria-disabled')])})""")
            requests_before = copy.deepcopy(requests)

            search.fill("  护盾  ")
            expect(matches).to_have_count(3)
            expect(status).to_have_text("匹配 3 个节点")
            expect(nodes).to_have_count(4)
            locked = page.locator('[data-node-key="class:2"]')
            expect(locked).to_have_attribute("aria-disabled", "true")
            expect(locked).to_have_css("opacity", "1")
            expect(locked).to_have_css("outline-style", "solid")
            search.fill("  rUnE SHIELD  ")
            expect(matches).to_have_count(1)
            search.fill("arcane burst")
            expect(matches).to_have_count(1)
            expect(matches).to_have_attribute("data-node-key", "class:3")
            search.fill("[10%]")
            expect(matches).to_have_count(1)
            search.fill(".*")
            expect(matches).to_have_count(0)
            expect(status).to_have_text("未找到匹配的天赋")
            search.fill(" ")
            expect(matches).to_have_count(0)
            after = page.evaluate("""() => ({url: location.href,
                code: document.querySelector('#talent-build-code-output').textContent,
                nodes: [...document.querySelectorAll('[data-node-key]')].map(n =>
                    [n.dataset.nodeKey, n.getAttribute('aria-pressed'), n.getAttribute('aria-disabled')])})""")
            self.assertEqual(before, after)
            self.assertEqual(requests_before, requests)

            search.fill("护盾")
            root = page.locator('[data-node-key="class:1"]')
            root.scroll_into_view_if_needed()
            root.evaluate("""el => {
                window.originalTalentNode = el;
                window.originalTalentIcon = el.querySelector('img');
                window.originalTalentPath = document.querySelector('.talent-path');
            }""")
            geometry = root.bounding_box()
            root.hover()
            tooltip = page.locator('.talent-floating-tooltip-state')
            expect(tooltip).to_contain_text('可点')
            self.assertEqual(root.bounding_box(), geometry)
            root.click()
            expect(matches).to_have_count(3)
            expect(root).to_have_attribute("aria-pressed", "true")
            expect(tooltip).to_contain_text('已选')
            expect(root.locator('img')).to_have_css('filter', 'none')
            self.assertIn('saturate', locked.locator('img').evaluate("el => getComputedStyle(el).filter"))
            self.assertEqual(root.bounding_box(), geometry)
            self.assertTrue(root.evaluate("""el => el === originalTalentNode &&
                el.querySelector('img') === originalTalentIcon &&
                document.querySelector('.talent-path') === originalTalentPath"""))
            active = page.locator('.talent-path.is-active')
            unlocked = page.locator('.talent-path.is-unlocked')
            expect(active).to_have_css('stroke-dasharray', 'none')
            expect(unlocked).to_have_css('stroke-dasharray', '5px, 5px')
            self.assertGreater(float(active.evaluate("el => parseFloat(getComputedStyle(el).strokeWidth)")),
                               float(unlocked.evaluate("el => parseFloat(getComputedStyle(el).strokeWidth)")))
            expect(page.locator("#talent-build-code-output")).to_have_text("fixture-edited")
            self.assertTrue(any(method == "POST" for method, _ in requests))
            page.locator("#talent-reset-btn").click()
            expect(matches).to_have_count(3)
            self.assertTrue(root.evaluate("el => el === originalTalentNode && el.querySelector('img') === originalTalentIcon"))
            clear.click()
            expect(search).to_have_value("")
            expect(search).to_be_focused()
            expect(matches).to_have_count(0)
            expect(locked).to_have_css("opacity", "0.32")

            search.fill("护盾")
            page.locator("#talent-import-input").fill("fixture-import")
            page.locator("#talent-import-btn").click()
            expect(matches).to_have_count(3)
            expect(search).to_have_value("护盾")
            page.locator('[data-hero-subtree="1"]').first.click()
            expect(matches).to_have_count(4)
            page.locator("#talent-spec-select").select_option("Frost")
            expect(matches).to_have_count(1)
            expect(status).to_have_text("匹配 1 个节点")
            page.locator("#talent-version-select").select_option("ptr")
            expect(nodes).to_have_count(0)
            expect(status).to_have_text("当前没有可搜索的天赋节点")
            fail_next = True
            page.locator("#talent-version-select").select_option("retail")
            expect(page.locator("#talent-stage-container")).to_contain_text("测试加载失败")
            expect(status).to_have_text("当前没有可搜索的天赋节点")
            page.locator("#talent-import-btn").click()
            expect(matches).to_have_count(1)

            ptr_has_tree = True
            page.locator("#talent-version-select").select_option("ptr")
            expect(nodes).to_have_count(1)
            page.evaluate("""() => {
                const nativeFetch = window.fetch.bind(window);
                window.delayedTalentResponses = [];
                window.fetch = async (url, options) => {
                    const delay = url.includes('/encode/') || url.includes('spec=Blood');
                    if (!delay) return nativeFetch(url, options);
                    const response = await nativeFetch(url, {...options, signal: undefined});
                    return new Promise(resolve => window.delayedTalentResponses.push(() => resolve(response)));
                };
            }""")
            nodes.first.click()
            page.wait_for_function("delayedTalentResponses.length === 1")
            spec = page.locator("#talent-spec-select")
            spec.select_option("Blood")
            page.wait_for_function("delayedTalentResponses.length === 2")
            spec.select_option("Frost")
            expect(nodes).to_have_count(1)
            page.evaluate("async () => {delayedTalentResponses.splice(0).forEach(resolve => resolve()); await new Promise(requestAnimationFrame);}")
            expect(page.locator("#talent-build-code-output")).to_have_text("fixture-code")
            expect(page).to_have_url("https://talent.test/portal/talents/?class=DeathKnight&spec=Frost&version=ptr&code=fixture-code")

            before_pop = len(requests)
            page.evaluate("() => window.dispatchEvent(new PopStateEvent('popstate'))")
            page.wait_for_function("document.querySelectorAll('.talent-node-card--tree').length === 1")
            spec.select_option("Blood")
            page.wait_for_function("delayedTalentResponses.length >= 1")
            page.evaluate("() => delayedTalentResponses.splice(0).forEach(resolve => resolve())")
            expect(nodes).to_have_count(4)
            self.assertEqual(len(requests) - before_pop, 2)
            page.locator('[data-node-key="class:3"]').hover()
            options = page.locator(".talent-floating-tooltip-option")
            expect(options.nth(0).locator("img")).to_have_attribute("src", "https://oss.wowdaily.cn/choice.jpg")
            expect(options.nth(1).locator("img")).to_have_count(0)
            ordinary = page.locator('[data-node-key="class:1"]')
            ordinary.click(button="right")
            expect(ordinary).to_have_attribute("aria-pressed", "false")

            page.set_viewport_size({"width": 375, "height": 812})
            expect(search).to_be_visible()
            expect(clear).to_be_visible()
            for control in (search, clear, status):
                box = control.bounding_box()
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], 375)
            self.assertEqual(errors, [])

    def test_ptr_portrait_touch_pans_and_prioritizes_inspection_over_editing(self):
        html = simulator_html()
        encoded = []
        with sync_playwright() as pw, pw.chromium.launch() as browser:
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            page = context.new_page()
            cdp = context.new_cdp_session(page)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route_request(route):
                url = urlparse(route.request.url)
                if url.path == "/portal/api/talents/simulator/":
                    params = parse_qs(url.query)
                    route.fulfill(json=touch_payload(params.get("spec", ["Blood"])[0], params.get("hero", [""])[0]))
                elif url.path == "/portal/api/talents/simulator/encode/":
                    encoded.append(route.request.post_data_json)
                    route.fulfill(json={"success": True, "build_code": f"touch-edit-{len(encoded)}"})
                elif url.path == "/portal/talents/":
                    route.fulfill(content_type="text/html", body=html)
                elif url.path in SIMULATOR_ASSETS:
                    route.fulfill(path=str(ROOT / url.path.lstrip("/")))
                else:
                    route.fulfill(body="")

            page.route("**/*", route_request)
            page.goto("https://talent.test/portal/talents/?version=ptr")
            stage = page.locator("#talent-stage-container")
            available = page.locator('[data-node-key="class:1"]')
            details = page.get_by_role("dialog")
            close = page.get_by_role("button", name="关闭", exact=True)
            points = page.locator("#talent-details-points")
            add = page.get_by_role("button", name="加点", exact=True)
            remove = page.get_by_role("button", name="减点", exact=True)
            code = page.locator("#talent-build-code-output")

            def position():
                return stage.evaluate("el => [el.scrollLeft, el.scrollTop, window.scrollY + document.body.scrollTop]")

            def center(locator):
                box = locator.bounding_box()
                return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

            expect(available).to_be_visible()
            swipe(page, cdp, 340, 590, 0, -230)
            page.wait_for_function("window.scrollY > 0")
            page.get_by_role("button", name="查看天赋树").tap()
            expect(stage).to_be_in_viewport()
            expect(page.locator(".talent-hero-choice-panel")).to_have_count(0)
            expect(page.get_by_role("button", name="测试英雄一")).to_be_in_viewport()
            self.assertEqual(available.bounding_box()["width"], 36)
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 390)

            x, y = center(available)
            swipe(page, cdp, x, y, -105, 0)
            page.wait_for_function("document.querySelector('#talent-stage-container').scrollLeft > 50")
            sx, sy = center(stage)
            swipe(page, cdp, sx, sy + 110, 0, -170)
            page.wait_for_function("document.querySelector('#talent-stage-container').scrollTop > 80")
            expect(details).to_have_count(0)
            expect(code).to_have_text("fixture-code")
            self.assertEqual(encoded, [])
            swipe(page, cdp, sx, sy - 80, 0, 180)
            page.wait_for_function("document.querySelector('#talent-stage-container').scrollTop < 40")

            available.tap()
            expect(details).to_have_accessible_name("符文护盾")
            expect(points).to_have_text("0/1 点")
            expect(code).to_have_text("fixture-code")
            body = details.get_by_role("region", name="天赋说明")
            bx, by = center(body)
            before = position()
            swipe(page, cdp, bx, by, 0, -180)
            page.wait_for_function("document.querySelector('.talent-details-body').scrollTop > 80")
            expect(add).to_be_in_viewport()
            expect(close).to_be_in_viewport()
            add.tap()
            expect(points).to_have_text("1/1 点")
            expect(code).to_have_text("touch-edit-1")
            remove.tap()
            expect(points).to_have_text("0/1 点")
            expect(code).to_have_text("touch-edit-2")
            close.tap()
            expect(details).to_have_count(0)
            self.assertEqual(position(), before)

            for key, title in (("class:2", "防御姿态"), ("class:4", "默认赠送")):
                page.locator(f'[data-node-key="{key}"]').tap()
                expect(details).to_have_accessible_name(title)
                expect(add).to_be_disabled()
                expect(remove).to_be_disabled()
                if key == "class:4":
                    expect(points).to_have_text("赠送 · 1/1 点")
                else:
                    expect(body).to_contain_text("符文护盾")
                close.tap()

            hero_selector = page.get_by_role("button", name="测试英雄一")
            expect(hero_selector).to_be_in_viewport(ratio=1)
            hx, hy = center(hero_selector)
            self.assertTrue(hero_selector.evaluate(
                "(el, [x, y]) => el.contains(document.elementFromPoint(x, y))", [hx, hy],
            ))
            before_hero = position()
            page.touchscreen.tap(hx, hy)
            hero = page.locator('[data-node-key="hero:6"]')
            expect(hero).to_be_in_viewport(ratio=1)
            self.assertGreater(position()[0], before_hero[0])
            self.assertEqual(position()[2], before_hero[2])
            sx, sy = center(stage)
            hero.tap()
            expect(details).to_have_accessible_name("英雄护盾")
            close.tap()

            swipe(page, cdp, sx + 110, sy, -240, 0)
            for _ in range(2):
                swipe(page, cdp, sx, sy + 160, 0, -230)
            choice = page.locator('[data-node-key="spec:3"]')
            expect(choice).to_be_in_viewport(ratio=1)
            choice.tap()
            expect(body).to_contain_text("无关效果")
            expect(body).to_contain_text("触发 Arcane Burst")
            expect(points).to_have_text("0/1 点")
            expect(add).to_be_disabled()
            self.assertEqual(len(encoded), 2)
            page.get_by_role("button", name="选择并加点：备用护盾").tap()
            expect(details).to_have_accessible_name("备用护盾")
            expect(points).to_have_text("1/1 点")
            expect(code).to_have_text("touch-edit-3")
            page.get_by_role("button", name="切换至当前选项").tap()
            expect(details).to_have_accessible_name("当前选项")
            expect(points).to_have_text("1/1 点")
            expect(code).to_have_text("touch-edit-4")
            self.assertEqual(encoded[-2]["selected_nodes"][-1]["choice_selection"], 1)
            self.assertEqual(encoded[-1]["selected_nodes"][-1]["choice_selection"], 0)

            page.locator("#talent-spec-select").evaluate("el => { el.value = 'Frost'; el.dispatchEvent(new Event('change')); }")
            expect(details).to_have_count(0)
            frost = page.locator('[data-node-key="spec:5"]')
            expect(frost).to_have_count(1)
            frost.evaluate("""el => el.addEventListener('click', event => {
                Object.defineProperty(event, 'pointerType', {value: 'mouse'});
            }, {capture: true, once: true})""")
            frost.tap()
            expect(details).to_have_accessible_name("冰霜护盾")
            expect(points).to_have_text("0/1 点")
            close.tap()
            frost.press("Enter")
            expect(details).to_have_accessible_name("冰霜护盾")
            close.tap()
            frost.click()
            expect(details).to_have_count(0)
            expect(code).to_have_text("touch-edit-5")
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
