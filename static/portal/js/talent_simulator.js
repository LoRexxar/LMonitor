(function () {
    const publishedImageUrl = window.publishedImageUrl || (() => '');
    const page = document.querySelector('.talent-sim-page');
    if (!page) return;

    const specsPayload = JSON.parse(document.getElementById('talent-specs-data')?.textContent || '[]');
    const versionsPayload = JSON.parse(document.getElementById('talent-versions-data')?.textContent || '[]');
    const els = {
        versionSelect: document.getElementById('talent-version-select'),
        classSelect: document.getElementById('talent-class-select'),
        specSelect: document.getElementById('talent-spec-select'),
        importInput: document.getElementById('talent-import-input'),
        importBtn: document.getElementById('talent-import-btn'),
        searchInput: document.getElementById('talent-search-input'),
        searchClear: document.getElementById('talent-search-clear'),
        searchStatus: document.getElementById('talent-search-status'),
        resetBtn: document.getElementById('talent-reset-btn'),
        copyUrlBtn: document.getElementById('talent-copy-url-btn'),
        copyCodeBtn: document.getElementById('talent-copy-code-btn'),
        stageContainer: document.getElementById('talent-stage-container'),
        simulatorTitle: document.getElementById('talent-simulator-title'),
        pageTitle: document.getElementById('talent-page-title'),
        specIcon: document.getElementById('talent-spec-icon'),
        specTitle: document.getElementById('talent-spec-title'),
        parseStatus: document.getElementById('talent-parse-status'),
        classPoints: document.getElementById('talent-class-points'),
        heroPoints: document.getElementById('talent-hero-points'),
        specPoints: document.getElementById('talent-spec-points'),
        apexPoints: document.getElementById('talent-apex-points'),
        codeOutput: document.getElementById('talent-build-code-output'),
        jumpToTree: document.getElementById('talent-jump-to-tree'),
        details: document.getElementById('talent-details'),
        detailsName: document.getElementById('talent-details-name'),
        detailsExplanation: document.getElementById('talent-details-explanation'),
        detailsOptions: document.getElementById('talent-details-options'),
        detailsPoints: document.getElementById('talent-details-points'),
        detailsRemove: document.getElementById('talent-details-remove'),
        detailsAdd: document.getElementById('talent-details-add'),
        tooltipRoot: document.getElementById('talent-tooltip-root'),
        toastRoot: document.getElementById('talent-toast-root'),
    };

    const state = {
        versionKey: linkVersion(new URLSearchParams(location.search)) || page.dataset.defaultVersion || 'retail',
        className: page.dataset.initialClass || 'DeathKnight',
        specName: page.dataset.initialSpec || 'Blood',
        buildCode: new URLSearchParams(location.search).get('code') || '',
        heroSubtree: new URLSearchParams(location.search).get('hero') || '',
        profileId: new URLSearchParams(location.search).get('profile_id') || new URLSearchParams(location.search).get('profile') || '',
        payload: null,
        nodes: new Map(),
        parentKeysByChild: new Map(),
        detailsKey: '',
        encodeTimer: null,
        encodeRequestSeq: 0,
        encodeAbortController: null,
        loadRequestSeq: 0,
        loadAbortController: null,
        treeLoading: false,
        hoverKey: '',
        tooltipNodeKey: '',
        tooltipHideTimer: null,
    };

    const coarsePointer = window.matchMedia('(pointer: coarse)');
    const touchLayout = () => state.versionKey === 'ptr' && coarsePointer.matches;
    const touchNode = pointerType =>
        state.versionKey === 'ptr' && (pointerType === 'touch' || (!pointerType && coarsePointer.matches));

    function nodeKey(node) {
        const identity = node.node_id || node.talent_id || node.spell_id || node.display_spell_id;
        return identity ? `${node.tree_type || 'spec'}:${identity}` : '';
    }

    function escapeHtml(value) {
        return String(value || '').replace(/[&<>'"]/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'}[ch]));
    }

    function toast(message) {
        const el = document.createElement('div');
        el.className = 'talent-toast';
        el.textContent = message;
        els.toastRoot.appendChild(el);
        setTimeout(() => el.remove(), 2400);
    }

    function currentClassPayload() {
        return specsPayload.find(item => item.class_name === state.className) || specsPayload[0];
    }

    function currentSpecPayload() {
        const cls = currentClassPayload();
        return (cls?.specs || []).find(item => item.spec_name === state.specName) || (cls?.specs || [])[0];
    }

    function initSelects() {
        if (els.versionSelect) {
            els.versionSelect.innerHTML = versionsPayload.map(item => `<option value="${escapeHtml(item.key)}">${escapeHtml(({retail: '正式服', ptr: 'PTR', beta: 'Beta'})[item.branch] || item.label || item.key)}</option>`).join('');
            els.versionSelect.addEventListener('change', () => {
                state.versionKey = els.versionSelect.value;
                state.buildCode = '';
                state.heroSubtree = '';
                state.profileId = '';
                loadTree();
            });
        }
        els.classSelect.innerHTML = specsPayload.map(item => `<option value="${escapeHtml(item.class_name)}">${escapeHtml(item.class_cn)}</option>`).join('');
        syncSelects();
        els.classSelect.addEventListener('change', () => {
            state.className = els.classSelect.value;
            const cls = currentClassPayload();
            state.specName = (cls?.specs || [])[0]?.spec_name || '';
            state.buildCode = '';
            state.heroSubtree = '';
            state.profileId = '';
            renderSpecSelect();
            loadTree();
        });
        els.specSelect.addEventListener('change', () => {
            state.specName = els.specSelect.value;
            state.buildCode = '';
            state.heroSubtree = '';
            state.profileId = '';
            loadTree();
        });
    }

    function syncSelects() {
        if (els.versionSelect) els.versionSelect.value = state.versionKey;
        els.classSelect.value = state.className;
        renderSpecSelect();
    }

    function renderSpecSelect() {
        const cls = currentClassPayload();
        els.specSelect.innerHTML = (cls?.specs || []).map(spec => `<option value="${escapeHtml(spec.spec_name)}">${escapeHtml(spec.spec_cn)}</option>`).join('');
        els.specSelect.value = state.specName;
    }

    async function loadTree({revealHero = '', incoming = null} = {}) {
        // 手动导入先校验，失败时保留当前编辑内容、版本和分享链接。
        if (!incoming) {
            invalidateEncode();
            state.treeLoading = true;
            state.payload = null;
            els.resetBtn.disabled = true;
            els.copyUrlBtn.disabled = true;
            state.nodes.clear();
            state.parentKeysByChild.clear();
            state.hoverKey = '';
            state.detailsKey = '';
            if (els.details.open) els.details.close();
            page.toggleAttribute('data-touch-tree', touchLayout());
            if (!revealHero || !touchLayout()) document.querySelector('.talent-hero-switcher')?.remove();
        }
        const loadRequestSeq = ++state.loadRequestSeq;
        if (state.loadAbortController) state.loadAbortController.abort();
        const controller = new AbortController();
        state.loadAbortController = controller;
        const params = new URLSearchParams({class: state.className, spec: state.specName});
        if (incoming) {
            params.set('version', incoming.version);
            params.set('code', incoming.code);
            if (incoming.hero) params.set('hero', incoming.hero);
        } else {
            hideTooltip('', true);
            els.codeOutput.textContent = '正在加载当前天赋字符串…';
            els.stageContainer.innerHTML = '<div class="talent-loading">正在加载天赋树...</div>';
            updateSearch();
            if (state.versionKey) params.set('version', state.versionKey);
            if (state.buildCode) params.set('code', state.buildCode);
            if (state.heroSubtree) params.set('hero', state.heroSubtree);
            if (state.profileId) params.set('profile_id', state.profileId);
        }
        let data;
        try {
            const res = await fetch(`/portal/api/talents/simulator/?${params.toString()}`, {signal: controller.signal});
            data = await res.json();
        } catch (error) {
            if (error.name === 'AbortError' || loadRequestSeq !== state.loadRequestSeq) return;
            if (incoming) return toast('天赋树加载失败，请重试');
            invalidateEncode();
            state.treeLoading = false;
            els.resetBtn.disabled = false;
            els.stageContainer.innerHTML = '<div class="talent-loading">天赋树加载失败，请重试</div>';
            updateSearch();
            els.codeOutput.textContent = '当前导入字符串不可用';
            return;
        } finally {
            if (state.loadAbortController === controller) state.loadAbortController = null;
        }
        if (loadRequestSeq !== state.loadRequestSeq) return;
        if (!data.success) {
            if (incoming) return toast(data.error || '天赋代码不可用');
            invalidateEncode();
            state.treeLoading = false;
            els.resetBtn.disabled = false;
            els.stageContainer.innerHTML = `<div class="talent-loading">${escapeHtml(data.error || '加载失败')}</div>`;
            updateSearch();
            els.codeOutput.textContent = state.buildCode || '当前导入字符串不可用';
            els.copyCodeBtn.disabled = !state.buildCode;
            return;
        }
        if (incoming) {
            state.profileId = '';
            state.versionKey = incoming.version;
            hideTooltip('', true);
            if (els.details.open) els.details.close();
            state.detailsKey = '';
            state.hoverKey = '';
        }
        invalidateEncode();
        state.treeLoading = false;
        els.resetBtn.disabled = false;
        state.payload = data;
        if (data.talent_version?.key) {
            state.versionKey = data.talent_version.key;
        }
        if (data.class_name && data.spec_name) {
            state.className = data.class_name;
            state.specName = data.spec_name;
        }
        syncSelects();
        state.buildCode = String(data.build_code || '');
        state.heroSubtree = String(data.active_hero_subtree || '');
        indexNodes();
        renderHeader();
        renderStage();
        if (revealHero === state.heroSubtree && revealHero && touchLayout()) revealHeroTree(data.render_model);
        updateUrl(false);
        els.copyUrlBtn.disabled = false;
        if (!state.buildCode || (revealHero && state.buildCode === params.get('code'))) {
            scheduleEncode();
        } else {
            els.codeOutput.textContent = state.buildCode;
            els.copyCodeBtn.disabled = false;
        }
    }

    function indexNodes() {
        state.nodes.clear();
        state.parentKeysByChild.clear();

        // The backend resolves granted talents with class/spec context. Flags
        // alone are insufficient because several root nodes can share flags=8.
        for (const tree of state.payload.render_model?.trees || []) {
            for (const node of tree.nodes || []) {
                const key = node.node_key || nodeKey(node);
                if (!key) continue;
                node.node_key = key;
                node.points = Number(node.points || 0);
                if (node.purchased === undefined) node.purchased = true;
                node.selected = !!node.selected || node.points > 0;

                if (!node.selected && node.choice_selection == null) node.choice_selection = 0;
                node.is_apex_talent = !!node.is_apex_talent;
                node.point_pool = node.point_pool || (node.is_apex_talent ? 'apex' : (node.tree_type || 'spec'));
                state.nodes.set(key, node);
            }
            for (const path of tree.paths || []) {
                if (!path.parent_key || !path.child_key) continue;
                if (!state.parentKeysByChild.has(path.child_key)) state.parentKeysByChild.set(path.child_key, []);
                state.parentKeysByChild.get(path.child_key).push(path.parent_key);
            }
        }
    }

    function renderSimulatorTitle() {
        const className = String(state.payload?.class_cn || '').trim();
        const specName = String(state.payload?.spec_cn || '').trim();
        const simulatorTitle = [className, specName].filter(Boolean).join(' · ');
        const heading = simulatorTitle ? `${simulatorTitle}天赋模拟器` : '天赋模拟器';
        if (els.simulatorTitle) els.simulatorTitle.textContent = heading;
        if (els.pageTitle) els.pageTitle.textContent = `${heading} - WowDaily.cn`;
    }

    function renderHeader() {
        const spec = currentSpecPayload();
        renderSimulatorTitle();
        els.specIcon.src = publishedImageUrl(spec?.icon) || '';
        const versionLabel = state.payload.talent_version?.label || state.versionKey || '';
        els.specTitle.textContent = `${state.payload.class_cn} · ${state.payload.spec_cn}${versionLabel ? ' · ' + versionLabel : ''}`;
        const statusMap = {success: '已导入 build code', empty: '空白模拟器', missing: '暂无天赋元数据'};
        els.parseStatus.textContent = statusMap[state.payload.parse_status] || state.payload.parse_status || '就绪';
        els.importInput.value = state.buildCode;
        updateCounters();
        renderHeroSwitcher();
    }

    function renderHeroSwitcher() {
        document.querySelector('.talent-hero-switcher')?.remove();
        const subtrees = state.payload.hero_subtrees || [];
        if (subtrees.length <= 1) return;
        const wrapper = document.createElement('div');
        wrapper.className = 'talent-hero-switcher';
        const activeLabel = state.heroSubtree ? '已选择英雄天赋' : (touchLayout() ? '选择英雄天赋' : '先选择英雄天赋');
        wrapper.innerHTML = `<span class="talent-hero-switcher-label">${escapeHtml(activeLabel)}</span>` + subtrees.map(item => `
            <button type="button" class="talent-sim-btn ${String(item.id) === String(state.heroSubtree) ? 'talent-sim-btn--primary' : 'talent-sim-btn--ghost'}" data-hero-subtree="${escapeHtml(item.id)}">
                ${escapeHtml(item.title)}
            </button>
        `).join('');
        if (touchLayout()) document.querySelector('.talent-tree-search').prepend(wrapper);
        else document.querySelector('.talent-sim-summary')?.appendChild(wrapper);
        wrapper.addEventListener('click', (event) => {
            const btn = event.target.closest('[data-hero-subtree]');
            if (!btn) return;
            chooseHeroSubtree(btn.dataset.heroSubtree);
        });
    }

    async function chooseHeroSubtree(subtreeId) {
        if (!subtreeId || String(state.heroSubtree) === String(subtreeId)) return;
        // 切树前先保存仍在防抖计时中的职业树和专精树选择。
        if ((state.encodeTimer || state.encodeAbortController) && selectedNodesPayload().length) {
            await encodeCurrent(invalidateEncode());
            if (els.copyCodeBtn.disabled) return;
        }
        state.heroSubtree = String(subtreeId);
        state.profileId = '';
        loadTree({revealHero: state.heroSubtree});
    }

    function nodeMatchesSearch(node, query) {
        if (!node || !query) return false;
        // Consume the canonical payload, including every choice/apex entry,
        // rather than just the currently selected option or its icon label.
        return [node, ...(node.choice_options || [])].some(entry =>
            ['display_name', 'name_zh', 'name', 'display_desc', 'description_zh', 'description']
                .some(field => String(entry[field] || '').toLowerCase().includes(query))
        );
    }

    function updateSearch() {
        const raw = els.searchInput?.value || '';
        const query = raw.trim().toLowerCase();
        let matches = 0;
        const cards = els.stageContainer.querySelectorAll('.talent-node-card--tree');
        for (const card of cards) {
            const matched = nodeMatchesSearch(state.nodes.get(card.dataset.nodeKey), query);
            card.classList.toggle('is-search-match', matched);
            if (matched) matches += 1;
        }
        if (els.searchClear) els.searchClear.disabled = !raw;
        if (els.searchStatus) {
            els.searchStatus.textContent = !query
                ? '搜索当前天赋树的名称和描述（含备选天赋）'
                : state.treeLoading ? '正在加载天赋树…'
                : !cards.length ? '当前没有可搜索的天赋节点'
                : matches ? `匹配 ${matches} 个节点` : '未找到匹配的天赋';
        }
    }

    function renderStage() {
        const mobile = touchLayout();
        page.toggleAttribute('data-touch-tree', mobile);
        const model = state.payload.render_model || {};
        const trees = model.trees || [];
        const nodeCount = trees.reduce((total, tree) => total + (tree.nodes || []).length, 0);
        els.jumpToTree.hidden = !mobile || !nodeCount;
        if (!nodeCount) {
            els.stageContainer.innerHTML = '<div class="talent-loading">当前版本暂无该专精天赋元数据，请先导入/回填对应版本的 DB2 数据。</div>';
            updateSearch();
            return;
        }
        const layout = model.layout || {};
        const width = Math.max(900, Number(layout.width || 1000));
        const height = Math.max(680, Number(layout.height || 700));
        const stage = document.createElement('div');
        stage.className = 'talent-render-stage';
        stage.style.width = `${width}px`;
        stage.style.height = `${height}px`;

        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        svg.setAttribute('class', 'talent-stage-svg');
        svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
        svg.setAttribute('preserveAspectRatio', 'xMinYMin meet');
        stage.appendChild(svg);

        for (const tree of model.trees || []) {
            if (tree.tree_type === 'build_code' || !tree.panel) continue;
            stage.appendChild(renderPanel(tree));
            for (const path of tree.paths || []) {
                const pathEl = document.createElementNS('http://www.w3.org/2000/svg', 'path');
                pathEl.setAttribute('d', path.svg_path || '');
                pathEl.dataset.parentKey = path.parent_key || '';
                pathEl.dataset.childKey = path.child_key || '';
                pathEl.setAttribute('class', 'talent-path');
                svg.appendChild(pathEl);
            }
            for (const node of tree.nodes || []) {
                stage.appendChild(renderNode(node));
            }
        }
        if (!mobile) renderHeroChoicePanel(stage, width, height);
        const wrapper = document.createElement('div');
        wrapper.className = 'talent-stage-scale-wrapper';
        const availableWidth = Math.max(320, els.stageContainer.clientWidth - 36);
        const panelRightEdges = trees
            .filter(tree => tree.tree_type !== 'build_code' && tree.panel)
            .map(tree => Number(tree.panel.x || 0) + Number(tree.panel.width || 0));
        const panelRightEdge = panelRightEdges.length ? Math.max(...panelRightEdges) : width;
        const scaleBaseWidth = Math.min(width, panelRightEdge);
        const scale = mobile ? 1 : Math.min(1.35, Math.max(0.72, availableWidth / scaleBaseWidth));
        wrapper.style.width = `${Math.ceil(scaleBaseWidth * scale)}px`;
        wrapper.style.height = `${Math.ceil(height * scale)}px`;
        stage.style.transform = `scale(${scale})`;
        wrapper.appendChild(stage);
        const {scrollLeft, scrollTop} = els.stageContainer;
        els.stageContainer.replaceChildren(wrapper);
        window.TalentTreePaths?.initialize(stage);
        if (mobile) els.stageContainer.scrollTo(scrollLeft, scrollTop);
        syncStageStates();
    }

    function revealHeroTree(model) {
        const stage = els.stageContainer;
        const tree = model?.trees?.find(tree => tree.tree_type === 'hero' && tree.panel && tree.nodes?.length);
        if (!tree) return;
        const {x, width} = tree.panel;
        const first = tree.nodes[0];
        const center = width <= stage.clientWidth ? x + width / 2 : first.x + first.width / 2;
        const padding = parseFloat(getComputedStyle(stage).paddingLeft);
        stage.scrollLeft = center + padding - stage.clientWidth / 2;
    }

    function renderHeroChoicePanel(stage, width, height) {
        const subtrees = state.payload.hero_subtrees || [];
        if (subtrees.length <= 1 || state.heroSubtree) return;
        const panel = document.createElement('div');
        panel.className = 'talent-hero-choice-panel';
        panel.style.left = `${Math.round(width / 2 - 180)}px`;
        panel.style.top = `${Math.round(Math.max(96, height * 0.16))}px`;
        panel.innerHTML = `
            <div class="talent-hero-choice-kicker">英雄天赋</div>
            <div class="talent-hero-choice-title">选择一棵英雄天赋树</div>
            <div class="talent-hero-choice-desc">英雄天赋需要先在两棵大树中选择其一，然后再点亮该树内节点。</div>
            <div class="talent-hero-choice-options">
                ${subtrees.map(item => `
                    <button type="button" class="talent-hero-choice-card" data-hero-subtree="${escapeHtml(item.id)}">
                        <span>${escapeHtml(item.title)}</span>
                        <small>${Number(item.node_count || 0)} 个节点</small>
                    </button>
                `).join('')}
            </div>
        `;
        panel.addEventListener('click', event => {
            const btn = event.target.closest('[data-hero-subtree]');
            if (!btn) return;
            chooseHeroSubtree(btn.dataset.heroSubtree);
        });
        stage.appendChild(panel);
    }

    function renderPanel(tree) {
        const panel = tree.panel;
        const el = document.createElement('div');
        el.className = `talent-panel talent-panel--${tree.tree_type || 'spec'}`;
        el.style.left = `${panel.x}px`;
        el.style.top = `${panel.y}px`;
        el.style.width = `${panel.width}px`;
        el.style.height = `${panel.height}px`;
        el.innerHTML = `<div class="talent-panel-head"><div class="talent-panel-title">${escapeHtml(tree.title)}</div></div>`;
        renderGateLines(tree, el);
        return el;
    }

    function pathStateClass(parentKey, childKey, selectable) {
        if (!(state.nodes.get(parentKey)?.points > 0)) return 'is-locked';
        if (state.nodes.get(childKey)?.points > 0) return 'is-active';
        return selectable.has(childKey) ? 'is-unlocked' : 'is-locked';
    }

    function parentKeysFor(node) {
        const fromPaths = state.parentKeysByChild.get(node.node_key) || [];
        if (fromPaths.length) return fromPaths;
        return (node.parents || []).map(parentId => `${node.tree_type || 'spec'}:${parentId}`);
    }

    function unlockedParentKeys(node) {
        return parentKeysFor(node).filter(parentKey => (state.nodes.get(parentKey)?.points || 0) > 0);
    }

    const TALENT_TREE_RULES = {
        gatedTrees: new Set(['class', 'spec', 'apex']),
        treePointCaps: {class: 34},
        specApexPointCap: 34,
        earlyGateRows: 4,
        earlyGatePoints: 8,
        deepGateRows: 7,
        classDeepGatePoints: 23,
        specDeepGatePoints: 20,
    };

    function renderGateLines(tree, panel) {
        const type = tree.tree_type;
        if (type !== 'class' && type !== 'spec') return;
        const {earlyGateRows, earlyGatePoints, deepGateRows, classDeepGatePoints, specDeepGatePoints} = TALENT_TREE_RULES;
        const bounds = new Map();
        for (const node of tree.nodes || []) {
            const layer = nodeLayer(node);
            const top = Number(node.y);
            const bottom = top + Math.max(30, Number(node.height || 36));
            const current = bounds.get(layer) || {top, bottom};
            bounds.set(layer, {top: Math.min(top, current.top), bottom: Math.max(bottom, current.bottom)});
        }
        const deepGatePoints = type === 'class' ? classDeepGatePoints : specDeepGatePoints;
        for (const [rows, required] of [[earlyGateRows, earlyGatePoints], [deepGateRows, deepGatePoints]]) {
            const above = bounds.get(rows);
            const below = bounds.get(rows + 1);
            if (!above || !below) continue;
            const gate = document.createElement('div');
            gate.className = 'talent-gate-line';
            gate.dataset.gateTree = type;
            gate.dataset.gateLayer = rows + 1;
            gate.dataset.gateRequired = required;
            gate.style.top = `${(above.bottom + below.top) / 2 - Number(tree.panel.y)}px`;
            gate.setAttribute('role', 'img');
            gate.innerHTML = '<span class="talent-gate-badge" aria-hidden="true">0</span><span class="talent-gate-rule" aria-hidden="true"></span>';
            panel.appendChild(gate);
        }
    }

    function syncGateLines(stage) {
        for (const gate of stage.querySelectorAll('.talent-gate-line')) {
            const {gateTree, gateLayer, gateRequired} = gate.dataset;
            const rows = Number(gateLayer) - 1;
            const remaining = Math.max(0, Number(gateRequired) - pointsInTree(gateTree, rows));
            if (gate.dataset.gateRemaining === String(remaining)) continue;
            const treeName = gateTree === 'class' ? '职业树' : '专精树';
            const title = remaining ? `${treeName}前${rows}层还需投入 ${remaining} 点进入第${gateLayer}层` : `第${gateLayer}层已解锁`;
            gate.dataset.gateRemaining = remaining;
            gate.classList.toggle('is-unlocked', remaining === 0);
            gate.title = title;
            gate.setAttribute('aria-label', remaining ? title : `${treeName}${title}`);
            gate.querySelector('.talent-gate-badge').firstChild.data = remaining ? String(remaining) : '✓';
        }
    }

    function ruleTreeType(node) {
        if (!node) return '';
        const pool = node.point_pool || (node.is_apex_talent ? 'apex' : (node.tree_type || 'spec'));
        return TALENT_TREE_RULES.gatedTrees.has(pool) ? pool : '';
    }

    function gateTreeType(node) {
        const treeType = ruleTreeType(node);
        return treeType === 'apex' ? 'spec' : treeType;
    }

    function treeRows(treeType) {
        const rows = new Set();
        for (const candidate of state.nodes.values()) {
            if (ruleTreeType(candidate) !== treeType) continue;
            const row = Number(candidate.row || 0);
            if (row) rows.add(row);
        }
        const sorted = Array.from(rows).sort((a, b) => a - b);
        
        // 合并相邻的 row 值（差值≤10）为同一层级
        // 例如：4500 和 4501 应该算作同一层
        const merged = [];
        for (const row of sorted) {
            if (merged.length === 0 || row - merged[merged.length - 1] > 10) {
                merged.push(row);
            }
        }
        return merged;
    }

    function nodeLayer(node) {
        const treeType = gateTreeType(node);
        if (!treeType) return 0;
        if (ruleTreeType(node) === 'apex') return TALENT_TREE_RULES.deepGateRows + 1;
        const row = Number(node.row || 0);
        if (!row) return 0;
        const rows = treeRows(treeType);
        
        // 查找最接近的层级代表值
        let layer = 0;
        for (let i = 0; i < rows.length; i++) {
            if (Math.abs(row - rows[i]) <= 10) {
                layer = i + 1;
                break;
            }
        }
        return layer;
    }

    function pointsInTree(treeType, maxLayer) {
        let total = 0;
        for (const candidate of state.nodes.values()) {
            if (ruleTreeType(candidate) !== treeType) continue;
            if (maxLayer && nodeLayer(candidate) > maxLayer) continue;
            // 赠送天赋（selected=true, purchased=false, points=0）不计入门槛统计
            if (candidate.purchased === false) continue;
            total += Number(candidate.points || 0);
        }
        return total;
    }

    function treeGateBlocker(node) {
        const treeType = gateTreeType(node);
        if (!treeType) return '';
        const layer = nodeLayer(node);
        const treeName = treeType === 'class' ? '职业树' : '专精树';
        const deepGatePoints = treeType === 'class' ? TALENT_TREE_RULES.classDeepGatePoints : TALENT_TREE_RULES.specDeepGatePoints;
        if (layer > TALENT_TREE_RULES.deepGateRows && pointsInTree(treeType, TALENT_TREE_RULES.deepGateRows) < deepGatePoints) {
            return `${treeName}前${TALENT_TREE_RULES.deepGateRows}层需要至少 ${deepGatePoints} 点，才能继续点第${TALENT_TREE_RULES.deepGateRows + 1}层及以下天赋`;
        }
        if (layer > TALENT_TREE_RULES.earlyGateRows && pointsInTree(treeType, TALENT_TREE_RULES.earlyGateRows) < TALENT_TREE_RULES.earlyGatePoints) {
            return `${treeName}前${TALENT_TREE_RULES.earlyGateRows}层需要至少 ${TALENT_TREE_RULES.earlyGatePoints} 点，才能继续点第${TALENT_TREE_RULES.earlyGateRows + 1}层及以下天赋`;
        }
        return '';
    }

    function treeRuleBlocker(node, delta = 1) {
        if (delta <= 0) return '';
        const gateBlocker = treeGateBlocker(node);
        if (gateBlocker && Number(node?.points || 0) <= 0) return gateBlocker;
        const treeType = ruleTreeType(node);
        if (!treeType) return '';
        if (treeType === 'spec' || treeType === 'apex') {
            const sharedPoints = pointsInTree('spec') + pointsInTree('apex');
            if (sharedPoints + delta > TALENT_TREE_RULES.specApexPointCap) {
                return `专精与顶峰天赋合计最多只能投入 ${TALENT_TREE_RULES.specApexPointCap} 点`;
            }
            return '';
        }
        const treeName = treeType === 'class' ? '职业树' : (treeType === 'apex' ? '顶峰天赋' : '专精树');
        const pointCap = TALENT_TREE_RULES.treePointCaps[treeType];
        if (pointCap && pointsInTree(treeType) >= pointCap) {
            return `${treeName}最多只能投入 ${pointCap} 点`;
        }
        return '';
    }

    function selectionIsValid(node) {
        const parents = parentKeysFor(node);
        if (parents.length && !unlockedParentKeys(node).length) return false;
        return !treeGateBlocker(node);
    }

    function canSelect(node) {
        const parents = parentKeysFor(node);
        if (parents.length && !unlockedParentKeys(node).length) return false;
        return !treeRuleBlocker(node, 1);
    }

    function parentNamesFor(node) {
        return parentKeysFor(node)
            .map(parentKey => state.nodes.get(parentKey))
            .filter(Boolean)
            .map(parent => parent.display_name || parent.name || parent.node_key);
    }

    function nodeMaxPoints(node) {
        const baseMax = Math.max(1, Number(node?.max_points || 1));
        const options = node?.choice_options || [];
        if (!options.length || !node?.is_apex_talent || node?.is_choice_node) return baseMax;
        let total = 0;
        const seen = new Set();
        for (const option of options) {
            const identity = option?.node_id || option?.spell_id || option?.option_key || '';
            if (identity && seen.has(identity)) continue;
            if (identity) seen.add(identity);
            total += Number(option?.max_points || 1);
        }
        return Math.max(baseMax, total || baseMax);
    }

    function childKeysFor(node) {
        const children = [];
        for (const [childKey, parentKeys] of state.parentKeysByChild.entries()) {
            if (parentKeys.includes(node.node_key)) children.push(childKey);
        }
        return children;
    }

    function hasSelectedChild(node) {
        for (const [childKey, parentKeys] of state.parentKeysByChild.entries()) {
            if (!parentKeys.includes(node.node_key)) continue;
            if ((state.nodes.get(childKey)?.points || 0) > 0) return true;
        }
        return false;
    }

    function setHoverKey(key) {
        if (state.hoverKey === key) return;
        state.hoverKey = key || '';
        syncStageHover(els.stageContainer);
    }

    function syncStageHover(stage) {
        const key = state.hoverKey;
        const node = state.nodes.get(key);
        const related = new Set(node ? [key, ...parentKeysFor(node), ...childKeysFor(node)] : []);
        for (const card of stage.querySelectorAll('.talent-node-card--tree')) {
            card.classList.toggle('is-related', related.has(card.dataset.nodeKey));
        }
        for (const path of stage.querySelectorAll('.talent-path')) {
            path.classList.toggle('is-related', Boolean(node && (key === path.dataset.parentKey || key === path.dataset.childKey)));
            window.TalentTreePaths?.syncArrow(path);
        }
    }

    const choiceArtwork = new WeakMap();

    function syncStageStates() {
        const stage = els.stageContainer.querySelector('.talent-render-stage');
        if (!stage) return;
        const selectableNodes = new Set();
        for (const card of stage.querySelectorAll('.talent-node-card--tree')) {
            const node = state.nodes.get(card.dataset.nodeKey);
            const selectable = canSelect(node);
            if (selectable) selectableNodes.add(node.node_key);
            const selected = Number(node.points || 0) > 0;
            card.classList.toggle('is-selected', selected);
            card.classList.toggle('is-available', !selected && selectable);
            card.classList.toggle('is-locked', !selected && !selectable);
            if (!card.hasAttribute('aria-haspopup')) {
                card.setAttribute('aria-pressed', String(selected));
                card.setAttribute('aria-disabled', String(!selectable));
            }
            card.setAttribute('aria-label', nodeAccessibilityLabel(node, selectable));
            card.querySelector('.talent-node-points').textContent = `${node.points || 0}/${nodeMaxPoints(node)}`;
            card.querySelector('.talent-node-state-badge').textContent = nodeStateLabel(node, selectable);
            if (node.is_choice_node) {
                const art = card.querySelector('.talent-node-art');
                const markup = iconArtwork(node);
                if (markup !== choiceArtwork.get(art)) {
                    art.innerHTML = markup;
                    choiceArtwork.set(art, markup);
                }
            }
        }
        for (const path of stage.querySelectorAll('.talent-path')) {
            const status = pathStateClass(path.dataset.parentKey, path.dataset.childKey, selectableNodes);
            for (const value of ['is-active', 'is-unlocked', 'is-locked']) {
                path.classList.toggle(value, value === status);
            }
        }
        syncGateLines(stage);
        syncStageHover(stage);
        updateSearch();
        const tooltipKey = state.tooltipNodeKey;
        if (tooltipKey && !els.tooltipRoot.hidden && !els.details.open) {
            const anchor = stage.querySelector(`[data-node-key="${cssEscape(tooltipKey)}"]`);
            if (anchor && (state.hoverKey === tooltipKey || anchor === document.activeElement
                || els.tooltipRoot.matches(':hover') || els.tooltipRoot.contains(document.activeElement))) {
                const node = state.nodes.get(tooltipKey);
                showTooltip(node, canSelect(node), anchor);
            }
        }
    }

    function cssEscape(value) {
        if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(value);
        return String(value).replace(/(["\\])/g, '\\$1');
    }

    function renderNode(node) {
        const key = node.node_key;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'talent-node-card--tree';
        btn.classList.toggle('is-choice-node', Boolean(node.is_choice_node));
        btn.classList.toggle('is-apex-talent', Boolean(node.is_apex_talent));
        if (touchLayout()) {
            btn.setAttribute('aria-haspopup', 'dialog');
        }
        btn.dataset.nodeKey = key;
        btn.dataset.treeType = node.tree_type;
        btn.style.left = `${node.x}px`;
        btn.style.top = `${node.y}px`;
        btn.style.width = `${Math.max(30, Number(node.width || 36))}px`;
        btn.style.height = `${Math.max(30, Number(node.height || 36))}px`;
        btn.innerHTML = `<span class="talent-node-icon"><span class="talent-node-art">${node.is_choice_node ? '' : iconArtwork(node)}</span><span class="talent-node-points"></span></span><span class="talent-node-state-badge"></span>`;
        // WebKit 会给触摸产生的 click 报告 mouse，使用本次按下记录识别实际输入。
        let press = null;
        btn.addEventListener('pointerdown', event => {
            press = {id: event.pointerId, type: event.pointerType, cancelled: false};
        });
        btn.addEventListener('pointercancel', event => {
            if (press?.id === event.pointerId) press.cancelled = true;
        });
        btn.addEventListener(state.versionKey === 'ptr' ? 'pointerenter' : 'mouseenter', event => {
            if (touchNode(event.pointerType) || els.details.open) return;
            setHoverKey(key);
            showTooltip(node, canSelect(node), event.currentTarget);
        });
        btn.addEventListener('mousemove', event => positionTooltipNear(event.currentTarget));
        btn.addEventListener('mouseleave', () => {
            if (state.hoverKey === key) setHoverKey('');
            hideTooltip(key);
        });
        btn.addEventListener('focus', event => {
            if (!touchLayout() && !touchNode(press?.type) && !state.detailsKey) showTooltip(node, canSelect(node), event.currentTarget);
        });
        btn.addEventListener('blur', () => hideTooltip(key));
        btn.addEventListener('click', event => {
            const gesture = event.detail === 0 ? null : press;
            press = null;
            if (state.versionKey === 'ptr' && gesture?.cancelled) return;
            if (touchNode(event.detail === 0 ? '' : (gesture?.type || event.pointerType))) showDetails(node);
            else selectNode(node, 1);
        });
        btn.addEventListener('contextmenu', event => {
            event.preventDefault();
            if (!touchNode(press?.type || event.pointerType)) selectNode(node, -1);
        });
        return btn;
    }

    function nodeStateLabel(node, selectable) {
        if (Number(node.points || 0) > 0) return '已选';
        if (selectable) return '可点';
        return '锁定';
    }

    function nodeAccessibilityLabel(node, selectable) {
        const parents = parentNamesFor(node);
        const prefix = `${node.display_name || '未命名天赋'}，${nodeStateLabel(node, selectable)}，${node.points || 0}/${nodeMaxPoints(node)}点`;
        const blocker = treeRuleBlocker(node, 1);
        if (blocker && Number(node.points || 0) <= 0) return `${prefix}，${blocker}`;
        return parents.length ? `${prefix}，前置：${parents.join('或')}` : prefix;
    }

    function tooltipHtml(node, selectable) {
        const parents = parentNamesFor(node);
        const blocker = treeRuleBlocker(node, 1);
        const unlockText = blocker && Number(node.points || 0) <= 0
            ? blocker
            : parents.length
            ? (selectable ? `已满足前置：${parents.filter(name => name).slice(0, 3).join(' / ')}` : `需要前置：${parents.slice(0, 3).join(' / ')}`)
            : '无前置要求';
        const options = choiceOptionsTooltipHtml(node);
        return `<div class="talent-floating-tooltip-name">${escapeHtml(node.display_name)}</div><div class="talent-floating-tooltip-state">${escapeHtml(nodeStateLabel(node, selectable))} · ${escapeHtml(unlockText)}</div><div class="talent-floating-tooltip-desc">${escapeHtml(node.display_desc || '暂无描述')}</div>${options}`;
    }

    function talentIconMarkup(node) {
        const url = node.is_unresolved ? '' : publishedImageUrl(node.icon_url);
        return url ? `<img src="${escapeHtml(url)}" alt="">`
            : '<span class="talent-choice-unresolved-mark" aria-hidden="true">—</span>';
    }

    function choiceOptionsTooltipHtml(node) {
        const options = node.choice_options || [];
        if (!options.length) return '';
        if (node.is_apex_talent && !node.is_choice_node) {
            return `<div class="talent-floating-tooltip-options talent-floating-tooltip-options--apex" role="list" aria-label="顶峰天赋阶段">
                ${options.map(option => `
                    <div class="talent-floating-tooltip-option is-apex-entry" role="listitem">
                        ${talentIconMarkup(option)}
                        <span><strong>${escapeHtml(option.display_name || '未命名阶段')} · ${Number(option.max_points || 1)}点</strong><small>${escapeHtml(option.display_desc || '暂无描述')}</small></span>
                    </div>
                `).join('')}
            </div>`;
        }
        return `<div class="talent-floating-tooltip-options" role="group" aria-label="二选一天赋选项">
            ${options.map((option, index) => `
                <button type="button" class="talent-floating-tooltip-option ${node.points > 0 && node.choice_selection === index ? 'is-active' : ''}" data-option-index="${index}" ${option.is_unresolved ? 'disabled aria-disabled="true"' : ''}>
                    ${talentIconMarkup(option)}
                    <span><strong>${escapeHtml(option.display_name || '未命名选项')}</strong><small>${escapeHtml(option.display_desc || '暂无描述')}</small></span>
                </button>
            `).join('')}
        </div>`;
    }

    function bindTooltipActions(node) {
        if (!els.tooltipRoot) return;
        els.tooltipRoot.querySelectorAll('[data-option-index]').forEach(btn => {
            btn.addEventListener('click', event => {
                event.preventDefault();
                event.stopPropagation();
                chooseOption(node, Number(btn.dataset.optionIndex || 0));
            });
        });
    }

    function showTooltip(node, selectable, anchorEl) {
        if (!els.tooltipRoot || !anchorEl) return;
        clearTimeout(state.tooltipHideTimer);
        state.tooltipNodeKey = node.node_key || '';
        els.tooltipRoot.innerHTML = tooltipHtml(node, selectable);
        bindTooltipActions(node);
        els.tooltipRoot.hidden = false;
        positionTooltipNear(anchorEl);
    }

    function hideTooltip(nodeKey, immediate = false) {
        if (!els.tooltipRoot) return;
        if (nodeKey && state.tooltipNodeKey && state.tooltipNodeKey !== nodeKey) return;
        clearTimeout(state.tooltipHideTimer);
        const doHide = () => {
            state.tooltipNodeKey = '';
            els.tooltipRoot.hidden = true;
        };
        if (immediate) {
            doHide();
        } else {
            state.tooltipHideTimer = setTimeout(doHide, 140);
        }
    }

    function positionTooltipNear(anchorEl) {
        if (!els.tooltipRoot || els.tooltipRoot.hidden || !anchorEl) return;
        const rect = anchorEl.getBoundingClientRect();
        const tooltipRect = els.tooltipRoot.getBoundingClientRect();
        const gap = 12;
        const viewportPadding = 10;
        let left = rect.left + rect.width / 2 - tooltipRect.width / 2;
        left = Math.max(viewportPadding, Math.min(left, window.innerWidth - tooltipRect.width - viewportPadding));
        let top = rect.top - tooltipRect.height - gap;
        if (top < viewportPadding) top = rect.bottom + gap;
        els.tooltipRoot.style.left = `${Math.round(left)}px`;
        els.tooltipRoot.style.top = `${Math.round(top)}px`;
    }

    function iconArtwork(node) {
        const points = Number(node.points || 0);
        if (node.is_choice_node && points <= 0 && (node.choice_options || []).length >= 2
            && node.choice_options.every(option => !option.is_unresolved)) {
            const [left, right] = node.choice_options;
            return `<span class="talent-icon-split"><span class="talent-icon-split-half is-left">${talentIconMarkup(left)}</span><span class="talent-icon-split-half is-right">${talentIconMarkup(right)}</span></span>`;
        }
        return talentIconMarkup(node);
    }

    function resetNodeSelection(node) {
        node.points = 0;
        node.selected = false;
    }

    function pruneInvalidSelections() {
        let changed = false;
        let didPrune = false;
        do {
            changed = false;
            for (const node of state.nodes.values()) {
                if (Number(node.points || 0) > 0 && node.purchased !== false && !selectionIsValid(node)) {
                    resetNodeSelection(node);
                    changed = true;
                    didPrune = true;
                }
            }
        } while (changed);
        return didPrune;
    }

    function selectNode(node, delta) {
        const max = nodeMaxPoints(node);
        // 赠送天赋不能被取消
        if (delta < 0 && node.purchased === false) {
            toast('赠送天赋无法取消');
            return;
        }
        const ruleBlocker = treeRuleBlocker(node, delta);
        if (ruleBlocker) {
            toast(ruleBlocker);
            return;
        }
        if (delta > 0 && !canSelect(node) && node.points <= 0) {
            const names = parentNamesFor(node);
            toast(names.length ? `需要先点亮前置：${names.slice(0, 2).join(' / ')}` : '需要先点亮前置天赋');
            return;
        }
        if (delta < 0 && hasSelectedChild(node)) {
            toast('取消前置天赋会同步清除后续天赋');
        }
        node.points = Math.max(0, Math.min(max, Number(node.points || 0) + delta));
        node.selected = node.points > 0;
        state.profileId = '';
        if (pruneInvalidSelections()) toast('已清除失去前置条件的后续天赋');
        updateDetails(node);
        syncStageStates();
        updateCounters();
        scheduleEncode();
    }

    function updateCounters() {
        const totals = {class: 0, hero: 0, spec: 0, apex: 0};
        const granted = {class: 0, hero: 0, spec: 0}; // 赠送天赋点数（单独统计）
        let apexMax = 0;
        for (const node of state.nodes.values()) {
            const pool = node.point_pool || (node.is_apex_talent ? 'apex' : (node.tree_type || 'spec'));
            if (totals[pool] == null) totals[pool] = 0;
            
            const points = Number(node.points || 0);
            if (points > 0) {
                // 赠送天赋单独统计，不计入消耗的点数
                if (node.purchased === false) {
                    if (granted[pool] != null) granted[pool] += points;
                } else {
                    totals[pool] += points;
                }
            }
            if (pool === 'apex') apexMax += nodeMaxPoints(node);
        }
        // 顶峰属于专精树，与专精普通天赋共享 34 点预算；赠送天赋不占预算。
        els.classPoints.textContent = `${totals.class || 0}/${TALENT_TREE_RULES.treePointCaps.class}`;
        els.heroPoints.textContent = (totals.hero || 0) + (granted.hero || 0);
        els.specPoints.textContent = `${(totals.spec || 0) + (totals.apex || 0)}/${TALENT_TREE_RULES.specApexPointCap}`;
        if (els.apexPoints) els.apexPoints.textContent = apexMax ? `${totals.apex || 0}/${apexMax}` : '0/4';
    }

    function showDetails(node) {
        hideTooltip('', true);
        setHoverKey('');
        state.detailsKey = node.node_key;
        updateDetails(node);
        els.details.showModal();
        els.details.querySelector('.talent-details-body').scrollTop = 0;
    }

    function updateDetails(node) {
        if (state.detailsKey !== node.node_key) return;
        const points = Number(node.points || 0);
        const max = nodeMaxPoints(node);
        const selectable = canSelect(node);
        const granted = node.purchased === false && points > 0;
        const parents = parentNamesFor(node);
        const blocker = treeRuleBlocker(node, 1) || (parents.length && !selectable
            ? `需要先点亮：${parents.join(' / ')}` : '');
        els.detailsName.textContent = node.display_name || '未命名天赋';
        els.detailsPoints.textContent = `${granted ? '赠送 · ' : ''}${points}/${max} 点`;
        els.detailsRemove.disabled = !points || granted;
        els.detailsAdd.disabled = points >= max || !selectable || granted || (node.is_choice_node && !points);
        els.detailsExplanation.innerHTML = `
            <div class="talent-details-meta">${escapeHtml(treeLabel(node.tree_type, node.point_pool))} · ${granted ? '赠送天赋' : nodeStateLabel(node, selectable)}</div>
            ${blocker && !granted ? `<p class="talent-details-meta">${escapeHtml(blocker)}</p>` : ''}
            ${node.is_choice_node && node.choice_options?.length ? '' : `<p class="talent-details-description">${escapeHtml(node.display_desc || '暂无描述')}</p>`}
        `;
        const focusedOption = document.activeElement?.dataset.detailsOption;
        els.detailsOptions.innerHTML = (node.choice_options || []).map((option, index) => {
            const name = option.display_name || '未命名选项';
            const active = points > 0 && node.choice_selection === index;
            const action = active ? '已选' : (points ? '切换至' : '选择并加点：') + name;
            const disabled = active || granted || option.is_unresolved || (!points && !selectable);
            return `<section class="talent-details-option">
                <h3>${talentIconMarkup(option)}${escapeHtml(name)}${node.is_choice_node ? '' : ` · ${Number(option.max_points || 1)}点`}</h3>
                <p class="talent-details-description">${escapeHtml(option.display_desc || '暂无描述')}</p>
                ${node.is_choice_node ? `<button type="button" class="talent-sim-btn talent-sim-btn--ghost" data-details-option="${index}" ${disabled ? 'disabled' : ''}>${escapeHtml(action)}</button>` : ''}
            </section>`;
        }).join('');
        if (focusedOption !== undefined) {
            const option = els.detailsOptions.querySelector(`[data-details-option="${focusedOption}"]`);
            (option?.disabled ? els.details.querySelector('.talent-details-body') : option)?.focus({preventScroll: true});
        }
    }

    function chooseOption(node, index) {
        if (!canSelect(node) && node.points <= 0) {
            toast('需要先点亮前置天赋');
            return;
        }
        const option = (node.choice_options || [])[index];
        if (!option) return;
        if (option.is_unresolved) {
            toast('该天赋选项缺少同 build 技能事实，暂不可选');
            return;
        }
        const wasSelected = Number(node.points || 0) > 0;
        node.choice_selection = index;
        state.profileId = '';
        node.display_spell_id = option.display_spell_id || option.spell_id || null;
        node.spell_id = option.spell_id || option.display_spell_id || null;
        node.icon_url = option.icon_url || '';
        node.display_name = option.display_name || option.name_zh || option.name || '';
        node.display_desc = option.display_desc || option.description_zh || option.description || '';
        if (!wasSelected) {
            selectNode(node, 1);
            return;
        }
        node.selected = true;
        updateDetails(node);
        syncStageStates();
        updateCounters();
        scheduleEncode();
    }

    function treeLabel(type, pool) {
        if (pool === 'apex') return '顶峰天赋';
        return {class: '职业树', hero: '英雄树', spec: '专精树'}[type || 'spec'] || type;
    }

    function selectedNodesPayload() {
        const nodes = [];
        for (const node of state.nodes.values()) {
            if (Number(node.points || 0) <= 0) continue;
            const payload = {
                tree_type: node.tree_type || 'spec',
                node_id: node.node_id || null,
                talent_id: node.talent_id || null,
                spell_id: node.spell_id || null,
                display_spell_id: node.display_spell_id || null,
                points: Number(node.points || 0),
                is_choice_node: node.is_choice_node === true,
            };
            if (node.purchased === false) payload.purchased = false;
            if (node.is_choice_node === true) payload.choice_selection = Number(node.choice_selection || 0);
            nodes.push(payload);
        }
        return nodes;
    }

    function invalidateEncode() {
        clearTimeout(state.encodeTimer);
        state.encodeTimer = null;
        state.encodeRequestSeq += 1;
        if (state.encodeAbortController) {
            state.encodeAbortController.abort();
            state.encodeAbortController = null;
        }
        els.copyCodeBtn.disabled = true;
        return state.encodeRequestSeq;
    }

    function scheduleEncode() {
        const requestSeq = invalidateEncode();
        const selected = selectedNodesPayload();
        if (!selected.length) {
            state.buildCode = '';
            els.codeOutput.textContent = '暂无';
            updateUrl(false);
            return;
        }
        els.codeOutput.textContent = '正在生成最新导入字符串…';
        state.encodeTimer = setTimeout(() => {
            state.encodeTimer = null;
            encodeCurrent(requestSeq);
        }, 250);
    }

    async function encodeCurrent(requestSeq) {
        if (state.treeLoading || requestSeq !== state.encodeRequestSeq) return;
        const selected = selectedNodesPayload();
        if (!selected.length) {
            state.buildCode = '';
            els.codeOutput.textContent = '暂无';
            updateUrl(false);
            return;
        }
        const controller = new AbortController();
        state.encodeAbortController = controller;
        try {
            const res = await fetch('/portal/api/talents/simulator/encode/', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                signal: controller.signal,
                body: JSON.stringify({
                    class_name: state.className,
                    spec_name: state.specName,
                    reference_build_code: state.buildCode,
                    version: state.versionKey,
                    active_hero_subtree: state.heroSubtree,
                    selected_nodes: selected,
                }),
            });
            const data = await res.json();
            if (requestSeq !== state.encodeRequestSeq) return;
            if (data.success && data.build_code) {
                state.buildCode = data.build_code;
                els.codeOutput.textContent = data.build_code;
                els.copyCodeBtn.disabled = false;
                updateUrl(false);
            } else {
                els.codeOutput.textContent = data.error || '暂无可用参考导入头，需先导入一次该专精 build code';
            }
        } catch (error) {
            if (error.name === 'AbortError' || requestSeq !== state.encodeRequestSeq) return;
            els.codeOutput.textContent = '导入字符串生成失败，请重试';
        } finally {
            if (state.encodeAbortController === controller) state.encodeAbortController = null;
        }
    }

    function updateUrl(push) {
        const params = new URLSearchParams({class: state.className, spec: state.specName});
        if (state.versionKey) params.set('version', state.versionKey);
        if (state.heroSubtree) params.set('hero', state.heroSubtree);
        if (state.profileId) params.set('profile_id', state.profileId);
        if (state.buildCode) params.set('code', state.buildCode);
        const url = `/portal/talents/?${params.toString()}`;
        history[push ? 'pushState' : 'replaceState']({}, '', url);
    }

    function linkVersion(params) {
        return params.get('branch') || params.get('version') || params.get('version_key');
    }

    function importCode() {
        const value = els.importInput.value.trim();
        if (!value) return toast('请先粘贴天赋代码或分享链接');
        const incoming = {code: value, version: state.versionKey};
        if (URL.canParse(value)) {
            const params = new URL(value).searchParams;
            incoming.code = params.get('code') || value;
            incoming.version = linkVersion(params) || incoming.version;
            incoming.hero = params.get('hero') || '';
        }
        loadTree({incoming});
    }

    async function copyText(text, fallback) {
        const value = text || fallback || '';
        if (!value) {
            toast('当前没有可复制内容');
            return;
        }
        await navigator.clipboard.writeText(value);
        toast('已复制');
    }

    els.importBtn.addEventListener('click', importCode);
    els.searchInput?.addEventListener('input', updateSearch);
    els.searchClear?.addEventListener('click', () => {
        els.searchInput.value = '';
        updateSearch();
        els.searchInput.focus();
    });
    els.importInput.addEventListener('keydown', event => {
        if (event.key === 'Enter') importCode();
    });
    els.resetBtn.addEventListener('click', () => {
        if (state.treeLoading) return;
        state.profileId = '';
        for (const node of state.nodes.values()) {
            // 默认授予的有效点无论来自空白树或导入串，清空时都保留。
            if (node.purchased === false && node.selected === true) {
                continue;
            }
            resetNodeSelection(node);
        }
        syncStageStates();
        updateCounters();
        scheduleEncode();
    });
    els.copyUrlBtn.addEventListener('click', () => copyText(location.href));
    els.copyCodeBtn.addEventListener('click', () => copyText(state.buildCode));
    els.jumpToTree.addEventListener('click', () => {
        const workspace = els.stageContainer.closest('.talent-sim-workspace');
        const header = document.querySelector('.portal-header');
        const pinnedHeader = header && ['fixed', 'sticky'].includes(getComputedStyle(header).position);
        workspace.style.scrollMarginTop = `${pinnedHeader ? header.getBoundingClientRect().height + 12 : 12}px`;
        workspace.scrollIntoView({block: 'start'});
    });
    els.detailsAdd.addEventListener('click', () => selectNode(state.nodes.get(state.detailsKey), 1));
    els.detailsRemove.addEventListener('click', () => selectNode(state.nodes.get(state.detailsKey), -1));
    els.detailsOptions.addEventListener('click', event => {
        const button = event.target.closest('[data-details-option]');
        if (button) chooseOption(state.nodes.get(state.detailsKey), Number(button.dataset.detailsOption));
    });
    els.details.addEventListener('close', () => {
        if (els.details.open || !state.detailsKey) return;
        const nodeButton = els.stageContainer.querySelector(`[data-node-key="${cssEscape(state.detailsKey)}"]`);
        nodeButton?.focus({preventScroll: true});
        state.detailsKey = '';
    });
    coarsePointer.addEventListener('change', () => {
        if (!state.payload) return;
        renderHeroSwitcher();
        renderStage();
    });
    if (els.tooltipRoot) {
        els.tooltipRoot.addEventListener('mouseenter', () => clearTimeout(state.tooltipHideTimer));
        els.tooltipRoot.addEventListener('mouseleave', () => hideTooltip(state.tooltipNodeKey, true));
    }
    window.addEventListener('popstate', () => {
        const params = new URLSearchParams(location.search);
        state.className = params.get('class') || state.className;
        state.specName = params.get('spec') || state.specName;
        state.versionKey = linkVersion(params) || page.dataset.defaultVersion || state.versionKey;
        state.buildCode = params.get('code') || '';
        state.heroSubtree = params.get('hero') || '';
        state.profileId = params.get('profile_id') || params.get('profile') || '';
        syncSelects();
        loadTree();
    });

    initSelects();
    loadTree();
})();
