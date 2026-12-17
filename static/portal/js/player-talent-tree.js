// 玩家详情与专精资料共用的天赋缩放及选择节点提示。
(function() {
    const svgNamespace = 'http://www.w3.org/2000/svg';
    const arrowIdsBySvg = new WeakMap();
    const arrowIdsByPath = new WeakMap();
    let nextArrowSet = 0;

    function arrowIds(svg) {
        if (arrowIdsBySvg.has(svg)) return arrowIdsBySvg.get(svg);
        const prefix = `talent-arrow-${++nextArrowSet}`;
        const ids = {};
        const defs = document.createElementNS(svgNamespace, 'defs');
        defs.dataset.talentArrows = '';
        for (const status of ['locked', 'active', 'unlocked', 'related']) {
            const marker = document.createElementNS(svgNamespace, 'marker');
            ids[status] = marker.id = `${prefix}-${status}`;
            for (const [name, value] of Object.entries({
                markerUnits: 'userSpaceOnUse', markerWidth: '7', markerHeight: '6',
                viewBox: '0 0 7 6', refX: '5.5', refY: '3', orient: 'auto',
            })) {
                marker.setAttribute(name, value);
            }
            const arrow = document.createElementNS(svgNamespace, 'path');
            arrow.setAttribute('d', 'M0 0 L7 3 L0 6 Z');
            arrow.style.fill = `var(--talent-path-${status})`;
            marker.appendChild(arrow);
            defs.appendChild(marker);
        }
        // 局部刷新可能克隆已有的树，为新舞台重新分配文档内唯一的箭头 ID。
        svg.querySelector('defs[data-talent-arrows]')?.remove();
        svg.prepend(defs);
        arrowIdsBySvg.set(svg, ids);
        return ids;
    }

    function syncPathArrow(path) {
        const ids = arrowIdsByPath.get(path);
        if (!ids) return;
        const {classList} = path;
        const key = classList.contains('is-active') ? 'active'
            : classList.contains('is-unlocked') ? 'unlocked'
            : classList.contains('is-related') ? 'related' : 'locked';
        const marker = `url(#${ids[key]})`;
        if (path.getAttribute('marker-end') !== marker) path.setAttribute('marker-end', marker);
    }

    function centerOf(card) {
        const {left, top, width, height} = card.style;
        const icon = card.querySelector('.talent-node-icon');
        if (!icon) return;
        const center = {
            x: parseFloat(left) + parseFloat(width) / 2,
            y: parseFloat(top) + parseFloat(height) / 2,
            radius: parseFloat(getComputedStyle(icon).width) / 2,
        };
        if (Number.isFinite(center.x) && Number.isFinite(center.y) && center.radius > 0) return center;
    }

    function initializePaths(stage) {
        const svg = stage.querySelector('.talent-stage-svg');
        const paths = svg?.querySelectorAll('.talent-path[data-parent-key][data-child-key]');
        if (!paths?.length) return;
        const centers = new Map(Array.from(stage.querySelectorAll('.talent-node-card--tree[data-node-key]'),
            card => [card.dataset.nodeKey, centerOf(card)]));
        const ids = arrowIds(svg);
        for (const path of paths) {
            const parent = centers.get(path.dataset.parentKey);
            const child = centers.get(path.dataset.childKey);
            if (!parent || !child) continue;
            const dx = child.x - parent.x;
            const dy = child.y - parent.y;
            const length = Math.hypot(dx, dy);
            const start = (parent.radius + 2) / length;
            const end = (child.radius + 4.5) / length;
            if (start + end >= 1) continue;
            path.setAttribute('d', `M${parent.x + dx * start} ${parent.y + dy * start} L${child.x - dx * end} ${child.y - dy * end}`);
            arrowIdsByPath.set(path, ids);
            syncPathArrow(path);
        }
    }

    window.TalentTreePaths = {initialize: initializePaths, syncArrow: syncPathArrow};
    if (document.querySelector('.talent-sim-page')) return;

    /* ===== Responsive Scaling ===== */
    function scaleTalentStage() {
        var wrappers = document.querySelectorAll('.talent-stage-scale-wrapper');
        wrappers.forEach(function(wrapper) {
            var stage = wrapper.querySelector('.talent-render-stage');
            if (!stage) return;
            var containerWidth = wrapper.parentElement.clientWidth;
            if (containerWidth <= 0) return;
            var stageWidth = parseInt(wrapper.getAttribute('data-stage-width')) || parseInt(stage.style.width);
            var stageHeight = parseInt(wrapper.getAttribute('data-stage-height')) || parseInt(stage.style.height);
            if (wrapper.hasAttribute('data-fit-content-height')) {
                var bottom = 0;
                stage.querySelectorAll('.talent-panel, .talent-node-card--tree').forEach(function(el) {
                    bottom = Math.max(bottom, (parseFloat(el.style.top) || 0) +
                        (parseFloat(el.style.height) || el.offsetHeight || 0));
                });
                stageHeight = Math.min(stageHeight || bottom, (bottom || stageHeight) + 12);
            }
            if (stageWidth > containerWidth) {
                var scale = containerWidth / stageWidth;
                stage.style.transform = 'scale(' + scale + ')';
                stage.style.transformOrigin = 'top left';
                wrapper.style.height = (stageHeight * scale) + 'px';
            } else {
                stage.style.transform = 'none';
                wrapper.style.height = stageHeight + 'px';
            }
        });
    }

    scaleTalentStage();
    window.addEventListener('resize', scaleTalentStage);
    const stageObserver = window.ResizeObserver ? new ResizeObserver(scaleTalentStage) : null;
    const initializedChoices = new WeakSet();
    function initializeTrees() {
        stageObserver?.disconnect();
        document.querySelectorAll('.talent-stage-scale-wrapper').forEach(wrapper => stageObserver?.observe(wrapper.parentElement));
        for (const stage of document.querySelectorAll('.talent-render-stage')) {
            const selections = new Map(Array.from(stage.querySelectorAll('.talent-node-card--tree[data-node-key]'), node =>
                [node.dataset.nodeKey, node.classList.contains('is-selected')]));
            for (const path of stage.querySelectorAll('.talent-path[data-parent-key][data-child-key]')) {
                const {parentKey, childKey} = path.dataset;
                if (!selections.has(parentKey) || !selections.has(childKey)) continue;
                const parentSelected = selections.get(parentKey);
                const childSelected = selections.get(childKey);
                path.classList.toggle('is-active', parentSelected && childSelected);
                path.classList.toggle('is-unlocked', parentSelected && !childSelected);
                path.classList.toggle('is-locked', !parentSelected);
            }
            initializePaths(stage);
        }
        initializeChoices();
        scaleTalentStage();
    }
    document.addEventListener('simc:reference-updated', () => { hideOptionTooltip(); initializeTrees(); });

    /* ===== Choice Node Popup Hover ===== */
    var activeTooltip = null;

    function initializeChoices() {
    document.querySelectorAll('.talent-node-card--tree.is-choice-node').forEach(function(node) {
        if (initializedChoices.has(node)) return;
        initializedChoices.add(node);
        var popup = node.querySelector('.talent-choice-popup');
        if (!popup) return;
        var hoverTimeout = null;

        function showPopup() {
            if (hoverTimeout) clearTimeout(hoverTimeout);
            node.classList.add('popup-active');
            node.style.zIndex = '100';
            var nodeTooltip = node.querySelector('.talent-node-tooltip');
            if (nodeTooltip) nodeTooltip.style.display = 'none';
        }

        function hidePopup() {
            hoverTimeout = setTimeout(function() {
                node.classList.remove('popup-active');
                node.style.zIndex = '';
                hideOptionTooltip();
            }, 150);
        }

        node.addEventListener('mouseenter', showPopup);
        node.addEventListener('mouseleave', hidePopup);
        popup.addEventListener('mouseenter', showPopup);
        popup.addEventListener('mouseleave', hidePopup);

        /* Option tooltip on hover */
        popup.querySelectorAll('.talent-choice-popup-option').forEach(function(option) {
            option.addEventListener('mouseenter', function(e) {
                var name = option.getAttribute('data-option-name');
                var desc = option.getAttribute('data-option-desc');
                if (!name) return;
                showOptionTooltip(name, desc, option);
            });
            option.addEventListener('mouseleave', function() {
                hideOptionTooltip();
            });
        });
    });

    }

    initializeTrees();

    function showOptionTooltip(name, desc, anchor) {
        hideOptionTooltip();
        var tip = document.createElement('div');
        tip.className = 'talent-option-tooltip';
        const title = document.createElement('div');
        title.className = 'talent-option-tooltip-name';
        title.textContent = name;
        tip.append(title);
        if (desc) {
            const description = document.createElement('div');
            description.className = 'talent-option-tooltip-desc';
            description.textContent = desc;
            tip.append(description);
        }
        document.body.appendChild(tip);

        var rect = anchor.getBoundingClientRect();
        tip.style.position = 'fixed';
        const gap = 10;
        const width = document.documentElement.clientWidth;
        const height = document.documentElement.clientHeight;
        tip.style.left = '0';
        let box = tip.getBoundingClientRect();
        if (box.width > width - 2 * gap) {
            tip.style.boxSizing = 'border-box';
            tip.style.minWidth = '0';
            tip.style.maxWidth = (width - 2 * gap) + 'px';
            tip.style.overflowWrap = 'anywhere';
            box = tip.getBoundingClientRect();
        }
        let left = rect.right + gap;
        let top = rect.top;
        if (left + box.width > width - gap) {
            left = rect.left - box.width - gap;
            if (left < gap) {
                // 两侧都放不下时，在选项列表上方或下方展示，避免挡住图标。
                const popup = anchor.closest('.talent-choice-popup').getBoundingClientRect();
                left = (width - box.width) / 2;
                top = popup.bottom + gap + box.height <= height - gap
                    ? popup.bottom + gap : popup.top - box.height - gap;
            }
        }
        tip.style.left = Math.max(gap, left) + 'px';
        tip.style.top = Math.max(gap, Math.min(top, height - box.height - gap)) + 'px';

        activeTooltip = tip;
    }

    function hideOptionTooltip() {
        if (activeTooltip) {
            activeTooltip.remove();
            activeTooltip = null;
        }
    }
})();
