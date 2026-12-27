(() => {
  "use strict";
const publishedImageUrl = window.publishedImageUrl || (() => '');

  const LIST_URL = "/portal/api/simc-benchmarks/panels/";
  const coordinateDetailCache = new Map();
  const numberFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
  const dateTimeFormat = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,
  });

  function formatResultUpdateTime(value) {
    if (!value) return "暂无数据";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "暂无数据" : dateTimeFormat.format(date);
  }

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined && text !== null) element.textContent = String(text);
    return element;
  }

  function safeMarkdownHref(value) {
    try {
      const url = new URL(String(value || "").trim(), window.location.origin);
      return ["http:", "https:"].includes(url.protocol) ? url.href : "";
    } catch (_) { return ""; }
  }

  function renderInlineMarkdown(text) {
    const fragment = document.createDocumentFragment();
    const source = String(text || "");
    const tokenPattern = /(`[^`]+`|\[([^\]]+)\]\(([^)]+)\)|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*]+)\*|_([^_]+)_)/g;
    let cursor = 0;
    for (const match of source.matchAll(tokenPattern)) {
      if (match.index > cursor) fragment.append(document.createTextNode(source.slice(cursor, match.index)));
      const token = match[0];
      if (token.startsWith("`")) fragment.append(node("code", "", token.slice(1, -1)));
      else if (match[2] !== undefined) {
        const href = safeMarkdownHref(match[3]);
        if (href) {
          const link = node("a", "", match[2]); link.href = href;
          if (new URL(href).origin !== window.location.origin) { link.target = "_blank"; link.rel = "noopener noreferrer"; }
          fragment.append(link);
        } else fragment.append(document.createTextNode(match[2]));
      } else if (match[4] !== undefined || match[5] !== undefined) fragment.append(node("strong", "", match[4] ?? match[5]));
      else fragment.append(node("em", "", match[6] ?? match[7]));
      cursor = match.index + token.length;
    }
    if (cursor < source.length) fragment.append(document.createTextNode(source.slice(cursor)));
    return fragment;
  }

  function renderMarkdownDescription(markdown, className = "") {
    const root = node("div", `simc-benchmark-markdown ${className}`.trim());
    const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
    let paragraph = [];
    let list = null;
    let codeLines = null;
    const flushParagraph = () => {
      if (!paragraph.length) return;
      const block = node("p");
      paragraph.forEach((line, index) => { if (index) block.append(node("br")); block.append(renderInlineMarkdown(line)); });
      root.append(block); paragraph = [];
    };
    const flushList = () => { list = null; };
    lines.forEach((line) => {
      if (codeLines !== null) {
        if (/^\s*```/.test(line)) { const pre = node("pre"); pre.append(node("code", "", codeLines.join("\n"))); root.append(pre); codeLines = null; }
        else codeLines.push(line);
        return;
      }
      if (/^\s*```/.test(line)) { flushParagraph(); flushList(); codeLines = []; return; }
      const heading = line.match(/^\s*(#{1,4})\s+(.+)$/);
      const bullet = line.match(/^\s*[-*+]\s+(.+)$/);
      const ordered = line.match(/^\s*\d+[.)]\s+(.+)$/);
      const quote = line.match(/^\s*>\s?(.*)$/);
      if (!line.trim()) { flushParagraph(); flushList(); return; }
      if (heading) { flushParagraph(); flushList(); const h = node(`h${heading[1].length + 1}`); h.append(renderInlineMarkdown(heading[2])); root.append(h); return; }
      if (bullet || ordered) {
        flushParagraph();
        const tag = bullet ? "ul" : "ol";
        if (!list || list.tagName.toLowerCase() !== tag) { list = node(tag); root.append(list); }
        const item = node("li"); item.append(renderInlineMarkdown((bullet || ordered)[1])); list.append(item); return;
      }
      if (quote) { flushParagraph(); flushList(); const block = node("blockquote"); block.append(renderInlineMarkdown(quote[1])); root.append(block); return; }
      flushList(); paragraph.push(line);
    });
    if (codeLines !== null) { const pre = node("pre"); pre.append(node("code", "", codeLines.join("\n"))); root.append(pre); }
    flushParagraph();
    return root;
  }

  function state(message, kind) {
    const element = node("div", `simc-benchmark-state simc-benchmark-state--${kind || "empty"}`, message);
    element.setAttribute("role", kind === "error" ? "alert" : "status");
    return element;
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      signal: options.signal,
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!data || typeof data !== "object") throw new Error("Invalid response");
    const generation = data?.results?.snapshot?.generation;
    if (generation && Array.isArray(data?.results?.coordinates)) {
      data.results.coordinates.forEach((row) => { row._snapshotGeneration = generation; });
    }
    return data;
  }

  function coordinateDetailKey(detailUrl, coordinate) {
    return [detailUrl, coordinate?.spec_key, coordinate?.talent_key, coordinate?.scenario_key, coordinate?._snapshotGeneration]
      .map((value) => String(value || "")).join("|");
  }

  async function loadCoordinateDetail(detailUrl, coordinate) {
    const key = coordinateDetailKey(detailUrl, coordinate);
    if (coordinateDetailCache.has(key)) return coordinateDetailCache.get(key);
    const query = new URLSearchParams();
    query.set("detail", "1");
    query.set("spec", coordinate?.spec_key || "");
    query.set("talent", coordinate?.talent_key || "");
    query.set("scenario", coordinate?.scenario_key || "");
    const request = requestJson(`${detailUrl}?${query.toString()}`).then((payload) => {
      if (payload?.results?.snapshot?.state === "building") {
        const error = new Error("Detail snapshot is building");
        error.snapshotPending = true;
        throw error;
      }
      if (coordinate?._snapshotGeneration && payload?.results?.snapshot?.generation !== coordinate._snapshotGeneration) {
        const error = new Error("Snapshot publication changed");
        error.snapshotChanged = true;
        throw error;
      }
      const rows = Array.isArray(payload?.results?.coordinates) ? payload.results.coordinates : [];
      const resolved = rows.find((row) => (
        String(row?.spec_key || "") === String(coordinate?.spec_key || "")
        && String(row?.talent_key || "") === String(coordinate?.talent_key || "")
        && String(row?.scenario_key || "") === String(coordinate?.scenario_key || "")
      ));
      if (!resolved?.profile_detail) throw new Error("Frozen profile detail unavailable");
      return resolved;
    }).catch((error) => {
      coordinateDetailCache.delete(key);
      throw error;
    });
    coordinateDetailCache.set(key, request);
    return request;
  }

  function validDps(value) {
    const numeric = Number(value);
    return Number.isFinite(numeric) && numeric >= 0 ? numeric : null;
  }

  function safeIconUrl(value) {
    if (!value) return null;
    try {
      const parsed = new URL(String(value), window.location.origin);
      return ["https:", "http:"].includes(parsed.protocol) ? parsed.href : null;
    } catch (_) { return null; }
  }

  // Tiering is a visual projection only. Do not inherit the legacy charts'
  // Number(null)/Number(false) zero fallback for unconfirmed result metrics.
  function tierNumber(value) {
    if (typeof value !== "number" && typeof value !== "string") return null;
    if (typeof value === "string" && !value.trim()) return null;
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : null;
  }

  function tierDps(candidate, useDisplay = true) {
    const raw = tierNumber(candidate?.dps);
    if (raw === null || raw < 0) return null;
    const display = !useDisplay || candidate?.display_dps == null ? raw : tierNumber(candidate.display_dps);
    return display !== null && display >= 0 ? display : null;
  }

  function tierEffectGain(candidate) {
    const control = tierNumber(candidate?.baseline_dps);
    if (tierDps(candidate, false) === null || control === null || control <= 0
      || tierNumber(candidate?.effect_delta_percent) === null) return null;
    return equipmentEffectGain(candidate);
  }

  function activateTierTarget(target, reveal) {
    if (!target) return;
    if (reveal) reveal();
    target.scrollIntoView?.({ behavior: "smooth", block: "center" });
    target.focus?.({ preventScroll: true });
  }

  function equalRangeTier(value, minimum, maximum) {
    if (maximum === minimum) return "S";
    // Compare the input Numbers' decimal values exactly. Float subtraction loses
    // small ranges at large offsets; an epsilon would swallow real lower values.
    const decimals = [value, minimum, maximum].map(number => {
      const [mantissa, exponent = "0"] = String(number).toLowerCase().split("e");
      const fractionDigits = (mantissa.split(".")[1] || "").length;
      return { coefficient: BigInt(mantissa.replace(".", "")), scale: fractionDigits - Number(exponent) };
    });
    const scale = Math.max(...decimals.map(decimal => decimal.scale));
    const [current, low, high] = decimals.map(decimal => decimal.coefficient * 10n ** BigInt(scale - decimal.scale));
    const position = 7n * (current - low) / (high - low);
    const bucket = position < 0n ? 0 : position > 6n ? 6 : Number(position);
    return ["F", "E", "D", "C", "B", "A", "S"][bucket];
  }

  function equalRangeLabels(minimum, maximum, percent, metricLabel) {
    const span = maximum - minimum;
    // Round only the displayed bounds. Interpolate decimal integers so even a
    // one-ULP range has seven distinct labels; never use these as tier cutoffs.
    const decimals = [minimum, maximum].map(value => {
      const [mantissa, exponent = "0"] = String(value).toLowerCase().split("e");
      return { coefficient: BigInt(mantissa.replace(".", "")),
        scale: (mantissa.split(".")[1] || "").length - Number(exponent) };
    });
    const scale = Math.max(...decimals.map(value => value.scale));
    const [low, high] = decimals.map(value => value.coefficient * 10n ** BigInt(scale - value.scale));
    const digits = Math.max(percent ? 2 : 0, 1 - Math.floor(Math.log10(span) - Math.log10(7)));
    const adjustment = digits - scale;
    const multiplier = 10n ** BigInt(Math.max(0, adjustment));
    const divisor = 7n * 10n ** BigInt(Math.max(0, -adjustment));
    const integerFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
    return Array.from({length: 8}, (_, step) => {
      const numerator = (low * BigInt(7 - step) + high * BigInt(step)) * multiplier;
      const rounded = ((numerator < 0n ? -numerator : numerator) + divisor / 2n) / divisor;
      const raw = String(rounded).padStart(digits + 1, "0");
      const integer = digits ? raw.slice(0, -digits) : raw;
      const fraction = digits ? raw.slice(-digits).replace(/0+$/, "") : "";
      const number = `${numerator < 0n && rounded !== 0n ? "−" : ""}${integerFormat.format(BigInt(integer))}${fraction ? `.${fraction}` : ""}`;
      return `${number}${percent ? "%" : ` ${metricLabel}`}`;
    });
  }

  // entries: {label, value, icon_url, metricLabel, metricKind?, metricText?,
  // status?, tooltip?, onActivate?}. Callers pass only their current filtered
  // group, retaining its established ordering and source DTOs unchanged.
  function renderTierOverview(entries, { metricLabel = "DPS" } = {}) {
    const values = entries.map(entry => tierNumber(entry.value));
    const validValues = values.filter(value => value !== null);
    const leader = validValues.reduce((highest, value) => Math.max(highest, value), validValues[0] ?? 0);
    const minimum = validValues.reduce((lowest, value) => Math.min(lowest, value), leader);
    const span = leader - minimum;
    const bandWidth = span / 7;
    const percent = entries.some(entry => entry.metricKind === "percent");
    const preciseNumber = new Intl.NumberFormat("zh-CN", { maximumSignificantDigits: 17 });
    const bounds = span > 0 ? equalRangeLabels(minimum, leader, percent, metricLabel) : [];
    const bands = ["S", "A", "B", "C", "D", "E", "F"].map((tier, index) => [
      tier, !validValues.length ? "—" : span > 0 ? `约 ${bounds[6 - index]}～${bounds[7 - index]}`
        : index === 0 ? `${preciseNumber.format(leader)}${percent ? "%" : ` ${metricLabel}`} · 并列` : "—",
    ]);
    const projected = entries.map((entry, index) => {
      const value = values[index];
      const relative = value !== null && leader > 0 ? value / leader * 100 : null;
      const tier = value === null ? "unrated" : equalRangeTier(value, minimum, leader);
      const metric = value === null ? "暂无有效结果" : entry.metricText || (entry.metricKind === "percent"
        ? `${value >= 0 ? "+" : ""}${value.toFixed(2)}% ${entry.metricLabel || metricLabel}`
        : `${numberFormat.format(value)} ${entry.metricLabel || metricLabel}`);
      const status = entry.status || (value === null ? "暂无有效结果" : "");
      const reference = relative === null ? "" : `相对本组最高 ${relative.toFixed(1)}%`;
      return {entry, value, tier, metric, status, reference};
    });
    const board = node("section", "simc-benchmark-tier-board simc-benchmark-tier-overview mplus-rank-tier-board");
    board.setAttribute("aria-label", "当前模拟结果相对分档总览");
    board.setAttribute("data-tier-mode", "equal_range");
    if (validValues.length) {
      board.setAttribute("data-tier-minimum", String(minimum));
      board.setAttribute("data-tier-maximum", String(leader));
      board.setAttribute("data-tier-width", String(bandWidth));
    }
    const header = node("div", "simc-benchmark-tier-header mplus-rank-tier-heading");
    header.append(node("h2", "", "模拟结果分档总览"), node("small", "simc-benchmark-tier-count", `${entries.length} 项 · 当前筛选范围`));
    const rangeNote = span > 0
      ? `按当前组${metricLabel}最高值 ${preciseNumber.format(leader)}${percent ? "%" : ""} 与最低值 ${preciseNumber.format(minimum)}${percent ? "%" : ""} 的差值等分为7档，每档约 ${preciseNumber.format(bandWidth)} ${percent ? "个百分点" : metricLabel}；第一名 S，最后一名 F。`
      : validValues.length ? "当前组有效结果全部相同，并列 S，不强行拆档。" : "当前组暂无有效结果，未分档。";
    const note = node("p", "simc-benchmark-tier-note", `${rangeNote}左侧区间为约值，精确边界见档位说明；档位只表示本组区间位置，不代表整体游戏强度。`);
    const groups = node("div", "simc-benchmark-tier-groups mplus-rank-tier-groups");
    const detail = node("div", "simc-benchmark-tier-detail", "悬停或聚焦查看数值，点击图标定位原结果与明细。");
    detail.setAttribute("aria-live", "polite");
    const renderGroup = (tier, rangeLabel, members) => {
      const suffix = tier === "unrated" ? "unknown" : tier.toLowerCase();
      const row = node("article", `simc-benchmark-tier-row mplus-rank-tier-group mplus-rank-tier-group-${suffix}`);
      row.setAttribute("data-tier", tier);
      if (span > 0 && tier !== "unrated") {
        const index = bands.findIndex(([name]) => name === tier);
        row.title = `最低值+极差×${6 - index}/7 ≤ ${metricLabel} ${index === 0 ? "≤" : "<"} 最低值+极差×${7 - index}/7（极差=最高值−最低值）`;
      }
      const label = node("div", "simc-benchmark-tier-label mplus-rank-tier-label");
      const range = node("span", "", rangeLabel);
      // The shared 48px tier rail otherwise clips its legacy nowrap labels.
      range.style.whiteSpace = "normal";
      range.style.overflowWrap = "anywhere";
      range.style.maxWidth = "100%";
      label.append(node("strong", `simc-benchmark-tier-letter mplus-rank-tier-letter tier-${suffix}`, tier === "unrated" ? "—" : tier),
        range, node("small", "", `${members.length} 项`));
      const items = node("div", "simc-benchmark-tier-items mplus-rank-tier-items");
      members.forEach(({entry, metric, status, reference}) => {
        const card = node("button", "simc-benchmark-tier-item simc-benchmark-tier-card mplus-rank-tier-card");
        card.type = "button";
        const description = [entry.label, tier === "unrated" ? "未分档" : `${tier} 档`, metric, status, reference].filter(Boolean).join(" · ");
        card.title = description;
        card.setAttribute("aria-label", `${description}，定位原结果明细`);
        const bindTooltip = (element) => {
          if (!entry.tooltip) return;
          element.setAttribute("data-wow-item-tooltip", entry.tooltip);
          element.setAttribute("data-wow-item-tooltip-name", entry.label);
        };
        bindTooltip(card);
        const placeholder = node("span", "simc-benchmark-tier-placeholder", "无图");
        placeholder.setAttribute("aria-hidden", "true");
        const iconUrl = safeIconUrl(entry.icon_url);
        placeholder.hidden = !!iconUrl;
        if (iconUrl) {
          const icon = node("img", "simc-benchmark-tier-icon");
          icon.src = publishedImageUrl(iconUrl); icon.alt = ""; icon.loading = "lazy";
          bindTooltip(icon);
          icon.addEventListener("error", () => { icon.hidden = true; placeholder.hidden = false; }, { once: true });
          card.appendChild(icon);
        }
        card.appendChild(placeholder);
        const identity = node("span", "simc-benchmark-tier-identity mplus-rank-tier-identity");
        const name = node("strong", "simc-benchmark-tier-name", entry.label);
        name.title = entry.label;
        bindTooltip(name);
        identity.append(name, node("span", "simc-benchmark-tier-metric mplus-rank-tier-dps", metric));
        if (status) identity.appendChild(node("small", "simc-benchmark-tier-status", status));
        card.appendChild(identity);
        const showMetric = () => { detail.textContent = description; };
        card.addEventListener("pointerenter", showMetric);
        card.addEventListener("focus", showMetric);
        if (entry.onActivate) card.addEventListener("click", entry.onActivate);
        items.appendChild(card);
      });
      if (!members.length) items.appendChild(node("span", "simc-benchmark-tier-empty mplus-rank-tier-empty", "暂无条目"));
      row.append(label, items); groups.appendChild(row);
    };
    bands.forEach(([tier, range]) => renderGroup(tier, range, projected.filter(row => row.tier === tier)));
    const unrated = projected.filter(row => row.tier === "unrated");
    if (unrated.length) renderGroup("unrated", "未分档", unrated);
    if (!projected.length) groups.appendChild(node("p", "simc-benchmark-tier-status", "暂无有效结果"));
    board.append(header, note, groups, detail);
    return board;
  }

  function isBaseline(candidate) {
    return candidate && (candidate.type === "base" || candidate.type === "baseline"
      || candidate.key === "base" || candidate.key === "baseline");
  }
  function rawReportUrlForCoordinate(coordinate) {
    const candidates = Array.isArray(coordinate?.candidates) ? coordinate.candidates : [];
    const candidate = candidates.find(isBaseline) || candidates[0];
    return safeIconUrl(candidate?.raw_report_url);
  }
  function equipmentEffectGain(candidate) {
    if (candidate?.effect_validation && candidate.effect_validation.status !== "valid") return null;
    if (candidate?.comparison_mode !== "equipment_effect" || candidate.dps == null) return null;
    // The backend owns the display floor; never re-derive raw gain here.
    return candidate.effect_delta_percent == null ? null : validDps(candidate.effect_delta_percent);
  }

  function equipmentEffectUnavailable(candidate) {
    const status = candidate?.effect_validation?.status;
    return status === "invalid" ? "特效结果无效" : status && status !== "valid" ? "特效待验证" : "无特效对照";
  }

  function isEffectComparison(candidates) { return candidates.some(candidate => candidate?.comparison_mode === "equipment_effect"); }

  function gearRankingValue(candidate, effectComparison) {
    return effectComparison ? equipmentEffectGain(candidate) : displayDps(candidate);
  }

  function displayDps(candidate) {
    return (candidate?.display_dps == null ? null : validDps(candidate.display_dps)) ?? validDps(candidate?.dps);
  }

  function gearChartScale(candidates) {
    const effectComparison = isEffectComparison(candidates);
    const values = candidates.map(candidate => gearRankingValue(candidate, effectComparison)).filter(value => value !== null);
    const lowest = values.length ? Math.min(...values, ...(effectComparison ? [0] : [])) : 0;
    let highest = values.length ? Math.max(...values, ...(effectComparison ? [0] : [])) : 0;
    if (effectComparison && lowest === highest) highest = lowest + 1;
    return { lowest, highest, range: highest - lowest };
  }

  function sortCandidates(candidates) { return candidates.slice().sort((a, b) => (validDps(b?.dps) ?? -1) - (validDps(a?.dps) ?? -1)); }

  function scenarioLabel(coordinate) {
    const name = coordinate?.labels?.scenario || coordinate?.scenario_key || "—";
    const detail = coordinate?.scenario_detail || {};
    const targets = Number(detail.desired_targets);
    const maxTime = Number(detail.max_time);
    if (!Number.isFinite(targets) || targets < 1 || !Number.isFinite(maxTime) || maxTime <= 0) return name;
    return `${name} · ${targets} 目标 · ${numberFormat.format(maxTime)} 秒`;
  }

  function comparisonText(candidate, candidates, scale, dps = validDps(candidate.dps)) {
    if (dps === null) return "无有效结果";
    const baseline = candidates.find(isBaseline);
    const baselineDps = candidate.comparison_mode === "equipment_effect"
      ? validDps(candidate.baseline_dps) : (baseline ? validDps(baseline.dps) : null);
    const highestText = scale.highest > 0 ? `${((dps / scale.highest) * 100).toFixed(1)}% · 最高 DPS` : "—";
    if (baselineDps !== null && baselineDps > 0) {
      const delta = ((dps - baselineDps) / baselineDps) * 100;
      return `${delta > 0 ? "+" : ""}${delta.toFixed(1)}% vs baseline · ${highestText}`;
    }
    return highestText;
  }

  function candidateGearLabel(candidate) {
    const label = String(candidate.label || candidate.key || "候选方案");
    const level = Number(candidate.item_level);
    if (!Number.isFinite(level) || level <= 0) return label;
    if (candidate.equipment_group_key) return label.replace(/\s*·\s*\d+(?=\s*＋|$)/g, "");
    return label.replace(new RegExp(`(?:\\s*·\\s*|\\s+装等\\s*)${level}$`), "");
  }

  const TOOLTIP_NUMBER_PATTERN = /[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:%|％)?/g;

  function tooltipLineSignature(line) {
    return String(line || "").replace(TOOLTIP_NUMBER_PATTERN, "#").replace(/\s+/g, " ").trim();
  }

  function tooltipLineNumbers(line) {
    return Array.from(String(line || "").matchAll(TOOLTIP_NUMBER_PATTERN), (match) => match[0]);
  }

  function mergeTooltipLine(lines) {
    const source = String(lines[0] || "");
    const numberRows = lines.map(tooltipLineNumbers);
    const expected = numberRows[0]?.length || 0;
    if (!expected || numberRows.some((numbers) => numbers.length !== expected)) return source;
    let index = 0;
    return source.replace(TOOLTIP_NUMBER_PATTERN, () => {
      const values = Array.from(new Set(numberRows.map((numbers) => numbers[index])));
      index += 1;
      return values.join(" / ");
    });
  }

  function mergeVariantTooltips(variants) {
    const tooltips = variants
      .map((candidate) => String(candidate.tooltip || candidate.effect || "").trim())
      .filter(Boolean)
      .map((tooltip) => tooltip.split(/\r?\n/).map((line) => line.trim()).filter(Boolean));
    if (!tooltips.length) return "";
    const canonical = tooltips.reduce(
      (selected, lines) => lines.length > selected.length ? lines : selected,
      tooltips[0],
    );
    const indexed = tooltips.map((lines) => {
      const bySignature = new Map();
      lines.forEach((line) => {
        const signature = tooltipLineSignature(line);
        if (!bySignature.has(signature)) bySignature.set(signature, []);
        bySignature.get(signature).push(line);
      });
      return bySignature;
    });
    const occurrences = new Map();
    return canonical.map((line) => {
      const signature = tooltipLineSignature(line);
      const occurrence = occurrences.get(signature) || 0;
      occurrences.set(signature, occurrence + 1);
      const matchingLines = indexed
        .map((bySignature) => bySignature.get(signature)?.[occurrence])
        .filter(Boolean);
      return mergeTooltipLine(matchingLines.length ? matchingLines : [line]);
    }).join("\n");
  }

  function groupGearCandidates(candidates) {
    const effectComparison = isEffectComparison(candidates);
    const groups = new Map();
    candidates.forEach((candidate) => {
      const itemId = Number(candidate.item_id);
      const label = candidateGearLabel(candidate);
      const itemIdentity = candidate.equipment_group_key ? `group-${candidate.equipment_group_key}` : Number.isFinite(itemId) && itemId > 0 ? `item-${itemId}` : `candidate-${candidate.key || label}`;
      const variantIdentity = candidate.equipment_group_key || candidate.item_variant_key || label;
      const key = `${itemIdentity}|${variantIdentity}`;
      if (!groups.has(key)) {
        groups.set(key, {
          key, label, icon_url: candidate.icon_url || "",
          source_label: candidate.source_label || "", variants: [],
        });
      }
      const group = groups.get(key);
      if (!group.source_label && candidate.source_label) group.source_label = candidate.source_label;
      group.variants.push(candidate);
    });
    return Array.from(groups.values()).map((group) => {
      group.variants.sort((left, right) => Number(left.item_level || Number.MAX_SAFE_INTEGER) - Number(right.item_level || Number.MAX_SAFE_INTEGER));
      group.tooltip = mergeVariantTooltips(group.variants);
      group.best = group.variants.reduce((winner, candidate) => (gearRankingValue(candidate, effectComparison) ?? -Infinity) > (gearRankingValue(winner, effectComparison) ?? -Infinity) ? candidate : winner, group.variants[0]);
      group.bestValue = gearRankingValue(group.best, effectComparison) ?? -Infinity;
      return group;
    }).sort((left, right) => right.bestValue - left.bestValue);
  }

  function buildItemLevelColorMap(groups) {
    const palette = ["#4e79a7", "#f28e2b", "#59a14f", "#e15759", "#b07aa1", "#76b7b2", "#edc948", "#ff9da7", "#9c755f", "#bab0ac"];
    const levels = Array.from(new Set(groups.flatMap((group) => group.variants
      .map((candidate) => Number(candidate.item_level))
      .filter((level) => Number.isFinite(level) && level > 0)))).sort((a, b) => a - b);
    return new Map(levels.map((level, index) => [level, palette[index % palette.length]]));
  }

  function renderGearResultChart(candidates, baseline, scale, { iconUrl = "", beforeDetails = [] } = {}) {
    const effectComparison = isEffectComparison(candidates);
    if (effectComparison || !scale) scale = gearChartScale(candidates);
    const groups = groupGearCandidates(candidates);
    const levelColors = buildItemLevelColorMap(groups);
    const chart = node("div", "simc-benchmark-gear-chart");
    const targets = new Map();
    chart.appendChild(renderTierOverview(groups.map(group => {
      const value = effectComparison ? tierEffectGain(group.best) : tierDps(group.best);
      const unavailable = effectComparison ? equipmentEffectUnavailable(group.best) : "暂无有效 DPS 结果";
      return {
        label: group.label, icon_url: group.icon_url || iconUrl, tooltip: group.tooltip,
        value, metricKind: effectComparison ? "percent" : "dps",
        metricLabel: effectComparison ? (group.best.comparison_kind === "conditional_increment" ? "条件增量" : "特效提升") : "DPS",
        status: value === null ? [unavailable, group.best.effect_validation?.reason].filter(Boolean).join(" · ") : "",
        onActivate: () => activateTierTarget(targets.get(group.key)),
      };
    }), { metricLabel: effectComparison ? "特效提升（含条件增量）" : "DPS" }));
    chart.append(...beforeDetails);
    const legend = node("div", "simc-benchmark-gear-level-legend");
    legend.setAttribute("aria-label", "装等颜色图例");
    levelColors.forEach((color, level) => {
      const key = node("span", "simc-benchmark-gear-level-key");
      const swatch = node("i"); swatch.style.backgroundColor = color; swatch.setAttribute("aria-hidden", "true");
      key.append(swatch, node("span", "", `模拟装等 ${level}`)); legend.appendChild(key);
    });
    if (effectComparison) legend.appendChild(node("small", "", "负收益及低于 0.1% 的收益按 0 展示；原始结果保留。"));
    if (levelColors.size || effectComparison) chart.appendChild(legend);

    const body = node("div", "simc-benchmark-gear-chart-body");
    const guide = node("div", "simc-benchmark-gear-hover-guide"); guide.hidden = true; guide.setAttribute("aria-hidden", "true");
    const tooltip = node("div", "simc-benchmark-gear-tooltip"); tooltip.hidden = true; tooltip.setAttribute("role", "tooltip");
    body.append(guide, tooltip);
    // 特效展示值由后端归零；平方根刻度展开正收益，原始 DPS 不变。
    const signedSqrt = value => Math.sign(value) * Math.sqrt(Math.abs(value));
    const low = signedSqrt(scale.lowest), span = signedSqrt(scale.highest) - low;
    const position = (dps) => effectComparison && span > 0
      ? Math.max(0, Math.min(100, (signedSqrt(dps) - low) * 100 / span))
      : scale.range > 0 ? Math.max(0, Math.min(100, ((dps - scale.lowest) / scale.range) * 100)) : 100;
    const baselineDps = baseline ? validDps(baseline.dps) : null;

    groups.forEach((group, index) => {
      const row = node("div", "simc-benchmark-gear-row");
      const identity = node("button", "simc-benchmark-gear-identity");
      identity.type = "button";
      targets.set(group.key, identity);
      const ranked = !effectComparison || equipmentEffectGain(group.best) !== null;
      identity.setAttribute("aria-label", `${ranked ? `第 ${index + 1} 名` : "未参与特效排名"}，查看 ${group.label} 的装备说明`);
      if (group.tooltip) {
        identity.setAttribute("data-wow-item-tooltip", group.tooltip);
        identity.setAttribute("data-wow-item-tooltip-name", group.label);
      }
      identity.appendChild(node("span", "simc-benchmark-gear-rank", ranked ? String(index + 1) : "—"));
      const iconUrl = safeIconUrl(group.icon_url);
      if (iconUrl) {
        const icon = node("img", "simc-benchmark-candidate-icon");
        icon.src = publishedImageUrl(iconUrl); icon.alt = ""; icon.loading = "lazy"; icon.addEventListener("error", () => icon.remove(), { once: true });
        identity.appendChild(icon);
      }
      identity.appendChild(node("strong", "simc-benchmark-gear-name", group.label));
      const plot = node("div", "simc-benchmark-gear-plot");

      let previousDps = scale.lowest;
      const previousEffect = { positive: 0, negative: 0 };
      if (effectComparison) {
        const zero = node("i", "simc-benchmark-gear-zero"); zero.setAttribute("aria-hidden", "true");
        Object.assign(zero.style, { position: "absolute", left: `${position(0)}%`, top: "0", bottom: "0", width: "1px", background: "#94a3b8" });
        plot.appendChild(zero);
      }
      // 特效正负收益分别从零点向外；普通配装保持按 DPS 端点排列。
      const endpointOf = candidate => gearRankingValue(candidate, effectComparison) ?? (effectComparison ? 0 : scale.lowest);
      const plotVariants = group.variants.filter(candidate => !effectComparison || equipmentEffectGain(candidate) !== null).sort((left, right) => effectComparison ? Math.abs(endpointOf(left)) - Math.abs(endpointOf(right)) : endpointOf(left) - endpointOf(right));
      plotVariants.forEach((candidate) => {
        const dps = validDps(candidate.dps) ?? previousDps;
        const level = Number(candidate.item_level);
        const endpoint = endpointOf(candidate), side = endpoint < 0 ? "negative" : "positive";
        const start = position(effectComparison ? previousEffect[side] : previousDps); const end = position(endpoint);
        const segment = node("button", "simc-benchmark-gear-segment", Number.isFinite(level) && level > 0 ? String(level) : "装备");
        segment.type = "button";
        const noise = candidate.noise_adjustment;
        if (effectComparison || noise) Object.assign(segment.style, { minWidth: "0", padding: "0", boxSizing: "border-box" });
        segment.style.left = `${Math.min(start, end)}%`;
        segment.style.width = `${Math.max(effectComparison || noise ? 0 : 0.45, Math.abs(end - start))}%`;
        segment.style.backgroundColor = levelColors.get(level) || "#64748b";
        const gain = equipmentEffectGain(candidate);
        const gainLabel = candidate.comparison_kind === "conditional_increment" ? "条件增量" : "特效提升";
        segment.setAttribute("aria-label", `${group.label} ${Number.isFinite(level) && level > 0 ? `模拟装等 ${level}` : ""} ${effectComparison ? (gain === null ? "无特效对照" : `${gainLabel} ${gain >= 0 ? "+" : ""}${gain.toFixed(2)}% · `) : ""}${numberFormat.format(dps)} DPS`);
        const moveTooltip = (event) => {
          const rect = body.getBoundingClientRect();
          if (Number.isFinite(event?.clientX) && Number.isFinite(event?.clientY)) {
            tooltip.style.left = `${Math.min(Math.max(8, rect.width - 190), Math.max(8, event.clientX - rect.left + 12))}px`;
            tooltip.style.top = `${Math.max(8, event.clientY - rect.top - 58)}px`;
          } else {
            tooltip.style.left = `${Math.max(8, rect.width / 2 - 90)}px`;
            tooltip.style.top = `${Math.max(8, row.offsetTop - 8)}px`;
          }
        };
        const showComparison = (event) => {
          row.classList.add("is-hovered"); guide.hidden = false; tooltip.hidden = false;
          const plotRect = plot.getBoundingClientRect(); const bodyRect = body.getBoundingClientRect();
          guide.style.left = `${plotRect.left - bodyRect.left + plotRect.width * end / 100}px`;
          const referenceDps = candidate.comparison_mode === "equipment_effect" ? validDps(candidate.baseline_dps) : baselineDps;
          const delta = referenceDps && referenceDps > 0 ? (endpoint - referenceDps) * 100 / referenceDps : null;
          const deltaText = effectComparison ? (gain === null ? "无特效对照" : `${gainLabel} ${gain >= 0 ? "+" : ""}${gain.toFixed(2)}% · ${candidate.comparison_baseline_label || '本装备无特效对照'}`) : (delta === null ? "无基准对比" : `相对基准 ${delta >= 0 ? "+" : ""}${delta.toFixed(2)}%`);
          tooltip.replaceChildren(node("strong", "", group.label), node("span", "", `${Number.isFinite(level) && level > 0 ? `模拟装等 ${level} · ` : ""}${numberFormat.format(dps)} 总DPS`), node("span", "", deltaText));
          if (noise) {
            tooltip.appendChild(node("span", "", noise.label || "差异在报告误差范围内，按并列展示"));
            const rawGain = candidate.gain_percent != null && Number.isFinite(Number(candidate.gain_percent))
              ? Number(candidate.gain_percent) : referenceDps > 0 ? (dps - referenceDps) * 100 / referenceDps : null;
            if (rawGain !== null) tooltip.appendChild(node("span", "", `原始收益 ${rawGain >= 0 ? "+" : ""}${rawGain.toFixed(2)}%`));
          }
          moveTooltip(event);
        };
        const hideComparison = () => { row.classList.remove("is-hovered"); guide.hidden = true; tooltip.hidden = true; };
        segment.addEventListener("pointerenter", showComparison); segment.addEventListener("pointermove", moveTooltip); segment.addEventListener("pointerleave", hideComparison);
        segment.addEventListener("focus", showComparison); segment.addEventListener("blur", hideComparison);

        plot.appendChild(segment); previousDps = endpoint; previousEffect[side] = endpoint;
      });
      const best = group.best;
      const metrics = node("div", "simc-benchmark-candidate-metrics");
      if (effectComparison) {
        const gain = equipmentEffectGain(best);
        const gainLabel = best.comparison_kind === "conditional_increment" ? "条件增量" : "特效提升";
        metrics.append(node("div", "simc-benchmark-candidate-value", gain === null ? equipmentEffectUnavailable(best) : `${gain >= 0 ? "+" : ""}${gain.toFixed(2)}% ${gainLabel}`), node("div", "simc-benchmark-relative", `${best.item_level} 装等 · ${numberFormat.format(validDps(best.dps) ?? 0)} 总DPS`));
        if (gain === null && best.effect_validation?.reason) metrics.appendChild(node("div", "simc-benchmark-relative", best.effect_validation.reason));
        if (gain !== null) metrics.appendChild(node("div", "simc-benchmark-relative", `${best.comparison_baseline_label || '无特效对照'}：${numberFormat.format(best.baseline_dps)} DPS`));
      } else {
        metrics.append(node("div", "simc-benchmark-candidate-value", `${numberFormat.format(validDps(best.dps) ?? 0)} DPS`), node("div", "simc-benchmark-relative", comparisonText(best, [baseline, ...candidates].filter(Boolean), scale, displayDps(best))));
      }

      row.append(identity, plot, metrics); body.appendChild(row);
    });
    chart.appendChild(body); return chart;
  }

  function profileTalentSimulatorUrl(identity, buildCode, versionKey) {
    const className = String(identity?.class_name || "").trim().toLowerCase();
    const specName = String(identity?.spec_key || identity?.spec || "").trim().toLowerCase();
    const code = String(buildCode || "").trim();
    const version = String(versionKey || "").trim();
    if (!className || !specName || !code) return "";
    const classAliases = { deathknight: "DeathKnight", demonhunter: "DemonHunter" };
    const toPascalCase = (value) => value.split("_").filter(Boolean)
      .map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join("");
    const params = new URLSearchParams();
    params.set('class', classAliases[className] || toPascalCase(className));
    params.set('spec', toPascalCase(specName));
    params.set('code', code);
    if (version) params.set('version', version);
    return `/portal/talents/?${params.toString()}`;
  }

  function appendProfileFactSection(body, title, entries, className = "") {
    const facts = node("dl", `simc-benchmark-profile-identity ${className}`.trim());
    entries.forEach(([label, value]) => {
      if (value === null || value === undefined || value === "") return;
      facts.append(node("dt", "", label), node("dd", "", value));
    });
    if (!facts.childElementCount) return;
    const section = node("section", "simc-benchmark-profile-section");
    section.append(node("h4", "", title), facts);
    body.appendChild(section);
  }

  async function mountProfileTalentThumbnail(details) {
    const host = details?.querySelector('[data-benchmark-profile-talent-thumbnail]');
    if (!details?.open || !host || host.dataset.thumbnailState || !window.TalentTreeThumbnail) return;
    const buildCode = String(host.dataset.buildCode || "").trim();
    if (!buildCode) return;
    host.dataset.thumbnailState = "loading";
    try {
      await window.TalentTreeThumbnail.mount(
        host,
        {buildCode, versionKey: host.dataset.versionKey || ""},
        {width: Math.min(520, Math.max(280, host.clientWidth || 480)), background: "160f0b", borderRadius: 12},
      );
      host.dataset.thumbnailState = "ready";
    } catch (error) {
      host.dataset.thumbnailState = "error";
      host.textContent = "天赋缩略图加载失败";
    }
  }

  function renderProfileDetails(profileDetail, simulationDetail, audit, summaryText = "展开 Profile 配置", reportUrl = "", heroTalent = "无法获取") {
    const details = node("details", "simc-benchmark-profile-details");
    const summary = node("summary", "profile-details-toggle", summaryText);
    if (!summaryText) summary.hidden = true;
    details.appendChild(summary);
    const hasProfile = profileDetail && typeof profileDetail === "object";
    const hasSimulation = simulationDetail && typeof simulationDetail === "object";
    if (!hasProfile && !hasSimulation) {
      details.appendChild(node("div", "simc-benchmark-profile-empty", "该 Profile 没有可展示的配置内容"));
      return details;
    }
    profileDetail = hasProfile ? profileDetail : {};
    simulationDetail = hasSimulation ? simulationDetail : {};
    const identity = profileDetail.identity || {};
    const basics = node("dl", "simc-benchmark-profile-identity");
    [
      ["角色", identity.name], ["职业", identity.class_name], ["专精", identity.spec],
      ["种族", identity.race], ["等级", identity.level], ["服务器", identity.realm],
      ["使用 APL", audit?.apl_label],
    ].forEach(([label, value]) => {
      if (value === null || value === undefined || value === "") return;
      basics.append(node("dt", "", label), node("dd", "", value));
    });
    const body = node("div", "simc-benchmark-profile-detail-body");
    if (reportUrl) {
      const actions = node("div", "simc-benchmark-profile-actions");
      const link = node("a", "simc-benchmark-profile-report-link", "查看 SimC 原始报告");
      link.href = reportUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      actions.appendChild(link);
      body.appendChild(actions);
    }
    if (basics.childElementCount) {
      const section = node("section", "simc-benchmark-profile-section");
      section.append(node("h4", "", "基础信息"), basics); body.appendChild(section);
    }
    const fightStyle = simulationDetail?.fight_style?.label || simulationDetail?.fight_style?.value;
    const simulationNumber = (value) => (
      value === null || value === undefined || value === "" ? null : Number(value)
    );
    const targets = simulationNumber(simulationDetail?.desired_targets);
    const maxTime = simulationNumber(simulationDetail?.max_time);
    const varyCombatLength = simulationNumber(simulationDetail?.vary_combat_length);
    const targetError = simulationNumber(simulationDetail?.target_error);
    appendProfileFactSection(body, "战斗场景", [
      ["战斗类型", fightStyle],
      ["目标数量", Number.isFinite(targets) ? numberFormat.format(targets) : null],
      ["模拟时长", Number.isFinite(maxTime) ? `${numberFormat.format(maxTime)} 秒` : null],
      ["时长浮动", Number.isFinite(varyCombatLength) ? `${numberFormat.format(varyCombatLength * 100)}%` : null],
      ["敌人类型", simulationDetail?.enemy_type],
      ["目标误差", Number.isFinite(targetError) ? `${numberFormat.format(targetError * 100)}%` : null],
    ], "simc-benchmark-simulation-facts");
    const classRaidBuffs = Array.isArray(simulationDetail?.class_raid_buffs)
      ? simulationDetail.class_raid_buffs.map((buff) => buff?.label || buff?.value).filter(Boolean) : [];
    const raidBuffs = Array.isArray(simulationDetail?.raid_buffs)
      ? simulationDetail.raid_buffs.map((buff) => buff?.label || buff?.value).filter(Boolean) : [];
    appendProfileFactSection(body, "团队 Buff", [
      ["职业自身团队增益", simulationDetail?.use_class_raid_buff
        ? `已启用${classRaidBuffs.length ? ` · ${classRaidBuffs.join("、")}` : ""}`
        : "未启用"],
      ["额外团队增益", raidBuffs.length ? raidBuffs.join("、") : "未启用额外团队增益"],
    ], "simc-benchmark-simulation-facts");
    const consumables = simulationDetail?.consumables || {};
    const consumableLabel = (entry) => entry?.label || entry?.value || null;
    appendProfileFactSection(body, "消耗品与临时附魔", [
      ["合剂", consumableLabel(consumables.flask)],
      ["药水", consumableLabel(consumables.potion)],
      ["食物", consumableLabel(consumables.food)],
      ["增幅符文", consumableLabel(consumables.augmentation)],
      ["主手临时附魔", consumableLabel(consumables.temporary_enchant?.main_hand)],
      ["副手临时附魔", consumableLabel(consumables.temporary_enchant?.off_hand)],
    ], "simc-benchmark-simulation-facts");
    const extraOptions = Array.isArray(simulationDetail?.extra_options)
      ? simulationDetail.extra_options.map((option) => {
        const label = option?.label || option?.value;
        return option?.description ? `${label} · ${option.description}` : label;
      }).filter(Boolean) : [];
    appendProfileFactSection(body, "APL 额外选项", [
      ["使用选项", extraOptions.length ? extraOptions.join("、") : "未启用"],
    ], "simc-benchmark-simulation-facts");
    const additionalSimcInput = String(simulationDetail?.additional_simc_input || "").trim();
    if (additionalSimcInput) {
      const section = node("section", "simc-benchmark-profile-section");
      section.append(
        node("h4", "", "附加 SimC 输入"),
        node("pre", "simc-benchmark-profile-additional-input", additionalSimcInput),
      );
      body.appendChild(section);
    }
    const talentName = profileDetail?.talents?.display_name || profileDetail?.talents?.name || "无法获取";
    const talentCode = profileDetail?.talents?.build_code;
    const section = node("section", "simc-benchmark-profile-section");
    const talentFacts = node("dl", "simc-benchmark-profile-identity");
    [["当前天赋", talentName], ["英雄天赋", heroTalent || "无法获取"]].forEach(([label, value]) => {
      talentFacts.append(node("dt", "", label), node("dd", "", value));
    });
    section.append(node("h4", "", "天赋"), talentFacts);
    if (talentCode) {
      const thumbnail = node("div", "simc-benchmark-profile-talent-thumbnail");
      thumbnail.setAttribute("data-benchmark-profile-talent-thumbnail", "");
      thumbnail.dataset.buildCode = talentCode;
      thumbnail.dataset.versionKey = profileDetail?.talent_version || "";
      section.appendChild(thumbnail);
      const simulatorUrl = profileTalentSimulatorUrl(
        identity, talentCode, profileDetail?.talent_version,
      );
      const talentRow = node("div", "simc-benchmark-profile-talent-row");
      talentRow.appendChild(node("code", "simc-benchmark-profile-talent-code", talentCode));
      if (simulatorUrl) {
        const link = node("a", "simc-benchmark-profile-talent-link", "打开天赋模拟器");
        link.href = simulatorUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        talentRow.appendChild(link);
      }
      section.appendChild(talentRow);
    }
    body.appendChild(section);
    const equipment = Array.isArray(profileDetail.equipment) ? profileDetail.equipment : [];
    if (equipment.length) {
      const section = node("section", "simc-benchmark-profile-section");
      const list = node("div", "simc-benchmark-profile-equipment");
      equipment.forEach((item) => {
        const row = node("div", "simc-benchmark-profile-equipment-row");
        const name = item?.display_name || item?.name_zh || item?.name || `#${item?.item_id || "—"}`;
        const description = String(item?.tooltip || item?.display_description || "").trim();
        if (description) {
          row.setAttribute("data-wow-item-tooltip", description);
          row.setAttribute("data-wow-item-tooltip-name", name);
          row.tabIndex = 0;
        }
        const meta = [item?.item_level ? `装等 ${item.item_level}` : "", item?.enchant?.display_name ? `附魔：${item.enchant.display_name}` : ""]
          .filter(Boolean).join(" · ");
        row.append(node("span", "simc-benchmark-profile-equipment-slot", item?.slot_label || item?.slot || "装备"));
        const copy = node("span", "simc-benchmark-profile-equipment-copy");
        const iconUrl = safeIconUrl(item?.icon_url);
        if (iconUrl) {
          const icon = node("img", "wow-item-icon");
          icon.src = publishedImageUrl(iconUrl); icon.alt = ""; icon.loading = "lazy";
          icon.addEventListener("error", () => icon.remove(), { once: true });
          copy.appendChild(icon);
        }
        const text = node("span", "simc-benchmark-profile-equipment-text");
        text.append(node("strong", "", name));
        if (meta) text.appendChild(node("small", "", meta));
        copy.appendChild(text);
        list.appendChild(row); row.appendChild(copy);
      });
      section.append(node("h4", "", `装备 (${equipment.length})`), list); body.appendChild(section);
    }
    details.appendChild(body);
    details.addEventListener("toggle", () => {
      if (details.open) mountProfileTalentThumbnail(details);
    });
    return details;
  }

  function renderDeferredProfileDetails(coordinate, detailUrl, summaryText = "展开 Profile 配置") {
    if (coordinate?.profile_detail || !detailUrl) {
      return renderProfileDetails(
        coordinate?.profile_detail, coordinate?.simulation_detail, coordinate?.audit,
        summaryText, rawReportUrlForCoordinate(coordinate), coordinate?.labels?.hero_talent,
      );
    }
    const details = node("details", "simc-benchmark-profile-details");
    let loading = false;
    const renderState = (message, kind) => {
      const summary = node("summary", "profile-details-toggle", summaryText);
      if (!summaryText) summary.hidden = true;
      details.replaceChildren(summary, state(message, kind));
    };
    renderState("展开后加载 Profile 配置", "empty");
    details.addEventListener("toggle", async () => {
      if (!details.open || coordinate?.profile_detail || loading) return;
      loading = true;
      renderState("正在加载冻结 Profile…", "loading");
      try {
        const loadedCoordinate = await loadCoordinateDetail(detailUrl, coordinate);
        Object.assign(coordinate, loadedCoordinate);
        const loadedDetails = renderProfileDetails(
          coordinate.profile_detail, coordinate.simulation_detail, coordinate.audit,
          summaryText, rawReportUrlForCoordinate(coordinate), coordinate?.labels?.hero_talent,
        );
        details.replaceChildren(...loadedDetails.childNodes);
        mountProfileTalentThumbnail(details);
      } catch (error) {
        if (error?.snapshotPending) {
          renderState("详情文件正在后台准备，稍后收起并展开重试", "empty");
        } else if (error?.snapshotChanged) {
          renderState("结果已更新，请刷新页面后查看详情", "empty");
        } else {
          renderState("冻结 Profile 加载失败，收起后可重试", "error");
        }
      } finally {
        loading = false;
      }
    });
    return details;
  }

  function renderCoordinate(coordinate, { detailUrl = "" } = {}) {
    const allCandidates = Array.isArray(coordinate?.candidates) ? coordinate.candidates : [];
    const baseline = allCandidates.find(isBaseline);
    const candidates = sortCandidates(allCandidates.filter((candidate) => !isBaseline(candidate)));
    const caseNode = node("section", "simc-benchmark-case");
    const info = node("div", "simc-benchmark-basic-info");
    [
      ["simc-benchmark-info-spec", "专精", coordinate?.labels?.spec || coordinate?.spec_key],
      ["simc-benchmark-info-profile", "天赋字符串", coordinate?.labels?.talent || coordinate?.talent_key],
      ["simc-benchmark-info-scenario", "场景", scenarioLabel(coordinate)],
    ].forEach(([className, label, value]) => {
      const item = node("div", className);
      item.append(node("span", "simc-benchmark-info-label", label), node("strong", "simc-benchmark-info-value", value || "—"));
      info.appendChild(item);
    });
    caseNode.append(info, renderDeferredProfileDetails(
      coordinate, detailUrl, "展开 Profile 配置",
    ));
    if (!candidates.length) { caseNode.appendChild(state("当前坐标暂无已完成候选结果", "empty")); return caseNode; }
    const effectComparison = isEffectComparison(candidates);
    const scale = gearChartScale(candidates), { lowest, highest } = scale;
    const axis = node("div", "simc-benchmark-axis-labels");
    const axisRootLow = Math.sign(lowest) * Math.sqrt(Math.abs(lowest));
    const axisRootSpan = Math.sign(highest) * Math.sqrt(Math.abs(highest)) - axisRootLow;
    [0, 25, 50, 75, 100].forEach((value) => axis.appendChild(node("span", "simc-benchmark-axis-label", effectComparison ? `${(Math.sign(axisRootLow + axisRootSpan * value / 100) * (axisRootLow + axisRootSpan * value / 100) ** 2).toFixed(2)}%` : `${value}%`)));
    const range = node("div", "simc-benchmark-range-note", effectComparison
      ? "平方根刻度（非线性）· 按特效提升排名 · 对照为同装备同属性、仅关闭特效 · 每件装备展示特效提升最高的装等"
      : scale.range > 0
      ? `区间对比：${numberFormat.format(lowest)} DPS = 0%，${numberFormat.format(highest)} DPS = 100%`
      : "区间内结果相同");
    const chart = renderGearResultChart(candidates, baseline, scale, {
      iconUrl: coordinate?.spec_icon_url, beforeDetails: [range, axis],
    });
    caseNode.appendChild(chart); return caseNode;
  }

  function renderSpecComparison(shell, payload, { syncLocation = false, detailUrl = "" } = {}) {
    let coordinateOptions = Array.isArray(payload?.results?.coordinate_options)
      ? payload.results.coordinate_options : [];
    let rows = Array.isArray(payload?.results?.coordinates) ? payload.results.coordinates : [];
    if (!coordinateOptions.length) coordinateOptions = rows;
    const roleLabels = { dps: "输出", tank: "坦克", healer: "治疗", unknown: "职责未识别" };
    const specRoles = new Map();
    (Array.isArray(payload?.spec_options) ? payload.spec_options : []).forEach((option) => {
      const role = ["dps", "tank", "healer"].includes(option?.role) ? option.role : "unknown";
      [option?.spec_key, option?.value].forEach((key) => {
        if (typeof key === "string" && key) specRoles.set(key, role);
      });
    });
    const roleFor = coordinate => specRoles.get(coordinate?.spec_key) || "unknown";
    const roles = new Set([...coordinateOptions, ...rows].map(roleFor));
    const scenarios = new Map();
    coordinateOptions.forEach((coordinate) => {
      const key = String(coordinate?.scenario_key || "");
      if (key && !scenarios.has(key)) scenarios.set(key, scenarioLabel(coordinate));
    });
    if (!scenarios.size) {
      shell.body.replaceChildren(state("暂无可对比的职业专精结果", "not-ready"));
      return;
    }

    const params = new URLSearchParams(syncLocation ? window.location.search : "");
    const currentScenario = String(rows[0]?.scenario_key || "");
    const requestedScenario = params.get("scenario") || currentScenario;
    const selectedScenario = scenarios.has(requestedScenario)
      ? requestedScenario : scenarios.keys().next().value;
    const controls = node("div", "simc-benchmark-spec-controls");
    const label = node("label", "simc-benchmark-filter");
    label.appendChild(node("span", "simc-benchmark-filter-label", "场景"));
    const select = node("select", "simc-benchmark-filter-select");
    select.setAttribute("aria-label", "场景");
    scenarios.forEach((text, value) => {
      const option = node("option", "", text); option.value = value; select.appendChild(option);
    });
    select.value = selectedScenario;
    label.appendChild(select);
    const roleLabel = node("label", "simc-benchmark-role-filter simc-benchmark-filter");
    roleLabel.appendChild(node("span", "simc-benchmark-filter-label", "职责"));
    const roleSelect = node("select", "simc-benchmark-role-select simc-benchmark-filter-select");
    roleSelect.setAttribute("aria-label", "职责");
    Object.entries(roleLabels).forEach(([value, text]) => {
      if (!roles.has(value)) return;
      const option = node("option", "", text); option.value = value; roleSelect.appendChild(option);
    });
    roleSelect.value = roles.has(params.get("role")) ? params.get("role")
      : roles.has("dps") ? "dps" : roleSelect.children[0]?.value || "unknown";
    roleLabel.appendChild(roleSelect);
    controls.append(label, roleLabel, node("p", "simc-benchmark-spec-axis-note", "纵轴：职业专精 · 横向条：DPS（相对当前职责及场景最高值）"));
    const result = node("div", "simc-benchmark-spec-results");

    const syncUrl = () => {
      if (!syncLocation) return;
      const next = new URLSearchParams(window.location.search);
      next.set("scenario", select.value);
      next.set("role", roleSelect.value);
      next.delete("spec"); next.delete("profile"); next.delete("selected");
      window.history.replaceState(null, "", `${window.location.pathname}?${next.toString()}`);
    };
    const renderRows = (coordinates) => {
      const projected = coordinates.filter(coordinate => (
        String(coordinate?.scenario_key || "") === select.value && roleFor(coordinate) === roleSelect.value
      )).map((coordinate) => {
        const candidates = Array.isArray(coordinate?.candidates) ? coordinate.candidates : [];
        const baseline = candidates.find(isBaseline);
        return { coordinate, dps: baseline ? validDps(baseline.dps) : null };
      }).sort((left, right) => {
        if (left.dps === null) return right.dps === null ? 0 : 1;
        if (right.dps === null) return -1;
        return right.dps - left.dps;
      });
      const highest = projected.reduce((value, row) => Math.max(value, row.dps || 0), 0);
      const chart = node("div", "simc-benchmark-spec-chart");
      const tierEntries = [];
      projected.forEach((entry, index) => {
        const coordinate = entry.coordinate;
        const row = node("div", "simc-benchmark-spec-row");
        const toggle = node("button", "simc-benchmark-spec-row-toggle");
        toggle.type = "button";
        const identity = node("div", "simc-benchmark-spec-identity");
        identity.appendChild(node("span", "simc-benchmark-spec-rank", entry.dps === null ? "—" : String(index + 1)));
        const iconUrl = safeIconUrl(coordinate?.spec_icon_url);
        if (iconUrl) {
          const icon = node("img", "simc-benchmark-spec-icon");
          icon.src = publishedImageUrl(iconUrl); icon.alt = ""; icon.loading = "lazy";
          icon.addEventListener("error", () => icon.remove(), { once: true });
          identity.appendChild(icon);
        }
        const copy = node("div", "simc-benchmark-spec-copy");
        copy.appendChild(node("strong", "simc-benchmark-spec-name", coordinate?.labels?.spec || coordinate?.spec_key || "未知专精"));
        const heroTalent = coordinate?.labels?.hero_talent || "无法获取";
        copy.appendChild(node("small", "simc-benchmark-spec-profile", `英雄天赋：${heroTalent}`));
        identity.appendChild(copy);
        const track = node("div", "simc-benchmark-spec-track");
        const bar = node("div", "simc-benchmark-spec-bar");
        bar.style.width = `${highest > 0 && entry.dps !== null ? Math.max(0.8, entry.dps * 100 / highest) : 0}%`;
        track.appendChild(bar);
        const metrics = node("div", "simc-benchmark-spec-metrics");
        metrics.appendChild(node("strong", "simc-benchmark-spec-dps", entry.dps === null ? "暂无结果" : `${numberFormat.format(entry.dps)} DPS`));
        metrics.appendChild(node("small", "simc-benchmark-spec-relative", entry.dps === null || highest <= 0 ? "该场景未完成" : `相对最高 ${(entry.dps * 100 / highest).toFixed(1)}%`));
        const profileDetails = renderDeferredProfileDetails(coordinate, detailUrl, "");
        const detailId = `simc-benchmark-spec-profile-${index}`;
        profileDetails.id = detailId;
        profileDetails.classList.add("simc-benchmark-spec-profile-details");
        toggle.setAttribute("aria-expanded", "false");
        toggle.setAttribute("aria-controls", detailId);
        toggle.setAttribute("aria-label", `${coordinate?.labels?.spec || coordinate?.spec_key || "职业专精"} Profile`);
        toggle.addEventListener("click", () => {
          if (profileDetails.open) {
            profileDetails.open = false;
            toggle.setAttribute("aria-expanded", "false");
            row.classList.remove("is-expanded");
            return;
          }
          profileDetails.open = true;
          toggle.setAttribute("aria-expanded", "true");
          row.classList.add("is-expanded");
        });
        toggle.append(identity, track, metrics);
        row.append(toggle, profileDetails); chart.appendChild(row);
        const baseline = (coordinate?.candidates || []).find(isBaseline);
        if (String(coordinate?.scenario_key || "") === select.value) tierEntries.push({
          label: coordinate?.labels?.spec || coordinate?.spec_key || "未知专精",
          icon_url: coordinate?.spec_icon_url, value: roleSelect.value === "unknown" ? null : tierDps(baseline, false),
          status: roleSelect.value === "unknown" ? "职责未识别" : undefined,
          metricLabel: "DPS",
          onActivate: () => activateTierTarget(toggle, () => {
            profileDetails.open = true;
            toggle.setAttribute("aria-expanded", "true");
            row.classList.add("is-expanded");
          }),
        });
      });
      result.replaceChildren(...(projected.length
        ? [renderTierOverview(tierEntries), chart]
        : [state("当前职责及场景暂无职业专精结果", "empty")]));
    };
    renderRows(rows);
    syncUrl();

    let requestController = null;
    roleSelect.addEventListener("change", () => {
      syncUrl();
      if (requestController) result.replaceChildren(state("正在加载场景对比…", "loading"));
      else renderRows(rows);
    });
    select.addEventListener("change", async () => {
      syncUrl();
      if (!detailUrl) { renderRows(rows); return; }
      if (requestController) requestController.abort();
      requestController = new AbortController();
      const current = requestController;
      const query = new URLSearchParams();
      query.set("selected", "1");
      query.set("scenario", select.value);
      result.replaceChildren(state("正在加载场景对比…", "loading"));
      try {
        const nextPayload = await requestJson(`${detailUrl}?${query.toString()}`, { signal: current.signal });
        if (current !== requestController) return;
        rows = Array.isArray(nextPayload?.results?.coordinates) ? nextPayload.results.coordinates : [];
        renderRows(rows);
      } catch (error) {
        if (error?.name !== "AbortError" && current === requestController) {
          result.replaceChildren(state("场景对比加载失败，请稍后重试", "error"));
        }
      } finally {
        if (current === requestController) requestController = null;
      }
    });
    shell.body.replaceChildren(controls, result);
  }

  function renderOptionGain(shell, payload, { detailUrl = "" } = {}) {
    const sourceRows = Array.isArray(payload?.results?.option_gain_rows)
      ? payload.results.option_gain_rows : [];
    const coordinates = Array.isArray(payload?.results?.coordinates)
      ? payload.results.coordinates : [];
    const rows = sourceRows.slice().sort((left, right) => Number(right?.gain_percent || 0) - Number(left?.gain_percent || 0));
    const tierScenario = String(sourceRows[0]?.scenario_key || "");
    const coordinateFor = (entry) => coordinates.find((coordinate) => (
      String(coordinate?.spec_key || "") === String(entry?.spec_key || "")
      && String(coordinate?.profile_key || "") === String(entry?.profile_key || "")
      && String(coordinate?.scenario_key || "") === String(entry?.scenario_key || "")
    ));
    if (!rows.length) {
      shell.body.replaceChildren(state("暂无已完成的场景收益对比结果", "not-ready"));
      return;
    }
    const optionLabel = payload?.results?.comparison_label || payload?.results?.comparison_option_label || "对比场景";
    const intro = node("div", "simc-benchmark-gain-intro");
    intro.append(
      node("strong", "", `${optionLabel}收益对比`),
      node("p", "", "同一 Profile 与 APL，以原战斗场景为基准应用结构化场景覆盖；按提升百分比降序排列。"),
      node("p", "simc-benchmark-spec-axis-note", "左侧：职业专精 · 横向条：提升比例（按本组最大绝对幅度缩放）"),
    );
    const maximumMagnitude = rows.reduce((value, entry) => {
      const gainPercent = Number(entry?.gain_percent);
      return Math.max(value, Number.isFinite(gainPercent) ? Math.abs(gainPercent) : 0);
    }, 0);
    const chart = node("div", "simc-benchmark-spec-chart simc-benchmark-gain-chart");
    const tierEntries = [];
    rows.forEach((entry, index) => {
      const gainDps = Number(entry?.gain_dps);
      const gainPercent = Number(entry?.gain_percent);
      const baselineDps = validDps(entry?.baseline_dps) ?? 0;
      const comparisonDps = validDps(entry?.comparison_dps ?? entry?.enabled_dps) ?? 0;
      const hasGain = Number.isFinite(gainPercent);
      const isNegative = hasGain && gainPercent < 0;
      const coordinate = coordinateFor(entry) || {};
      const row = node("div", "simc-benchmark-spec-row simc-benchmark-gain-row");
      const content = node("button", "simc-benchmark-spec-row-toggle simc-benchmark-gain-row-content");
      content.type = "button";
      const detailId = `simc-benchmark-gain-detail-${index}`;
      content.setAttribute("aria-expanded", "false");
      content.setAttribute("aria-controls", detailId);
      const identity = node("div", "simc-benchmark-spec-identity");
      identity.appendChild(node("span", "simc-benchmark-spec-rank", hasGain ? String(index + 1) : "—"));
      const iconUrl = safeIconUrl(entry?.spec_icon_url);
      if (iconUrl) {
        const icon = node("img", "simc-benchmark-spec-icon");
        icon.src = publishedImageUrl(iconUrl); icon.alt = ""; icon.loading = "lazy";
        icon.addEventListener("error", () => icon.remove(), { once: true });
        identity.appendChild(icon);
      }
      const copy = node("div", "simc-benchmark-spec-copy");
      copy.appendChild(node("strong", "simc-benchmark-spec-name", entry?.spec_label || entry?.spec_key || "未知专精"));
      const heroTalent = coordinate?.labels?.hero_talent || "无法获取";
      copy.appendChild(node("small", "simc-benchmark-spec-profile", `英雄天赋：${heroTalent}`));
      identity.appendChild(copy);
      const track = node("div", "simc-benchmark-spec-track");
      const bar = node("div", `simc-benchmark-spec-bar simc-benchmark-gain-bar${isNegative ? " simc-benchmark-gain-bar--negative" : ""}`);
      bar.style.width = `${hasGain && maximumMagnitude > 0 ? Math.max(0.8, Math.abs(gainPercent) * 100 / maximumMagnitude) : 0}%`;
      track.appendChild(bar);
      const metrics = node("div", "simc-benchmark-spec-metrics");
      metrics.appendChild(node(
        "strong",
        `simc-benchmark-spec-dps simc-benchmark-gain-value${isNegative ? " simc-benchmark-gain-value--negative" : ""}`,
        hasGain ? `${gainPercent >= 0 ? "+" : ""}${gainPercent.toFixed(2)}%` : "暂无结果",
      ));
      metrics.appendChild(node(
        "small", "simc-benchmark-spec-relative",
        `${numberFormat.format(baselineDps)} → ${numberFormat.format(comparisonDps)} DPS · ${gainDps >= 0 ? "+" : ""}${numberFormat.format(Number.isFinite(gainDps) ? gainDps : 0)} DPS`,
      ));
      content.append(identity, track, metrics);
      const profileDetails = renderDeferredProfileDetails(coordinate, detailUrl, "");
      profileDetails.id = detailId;
      profileDetails.classList.add("simc-benchmark-spec-profile-details");
      content.addEventListener("click", () => {
        const expanded = !profileDetails.open;
        profileDetails.open = expanded;
        row.classList.toggle("is-expanded", expanded);
        content.setAttribute("aria-expanded", String(expanded));
      });
      row.append(content, profileDetails); chart.appendChild(row);
      const rawGain = tierNumber(entry?.gain_percent);
      const rawBaseline = tierNumber(entry?.baseline_dps);
      const rawComparison = tierNumber(entry?.comparison_dps ?? entry?.enabled_dps);
      const tierGain = rawBaseline !== null && rawBaseline > 0 && rawComparison !== null && rawComparison >= 0 ? rawGain : null;
      if (String(entry?.scenario_key || "") === tierScenario) tierEntries.push({
        label: entry?.spec_label || entry?.spec_key || "未知专精",
        icon_url: entry?.spec_icon_url || coordinate?.spec_icon_url, value: tierGain,
        metricKind: "percent", metricLabel: `${optionLabel}提升`,
        status: tierGain === null ? "暂无有效收益或基准对照" : "",
        onActivate: () => activateTierTarget(content, () => {
          profileDetails.open = true;
          content.setAttribute("aria-expanded", "true");
          row.classList.add("is-expanded");
        }),
      });
    });
    shell.body.replaceChildren(intro, renderTierOverview(tierEntries, { metricLabel: `${optionLabel}提升百分比` }), chart);
  }

  function renderOptionGainByScenario(shell, payload, { syncLocation = false, detailUrl = "" } = {}) {
    const coordinateOptions = Array.isArray(payload?.results?.coordinate_options)
      ? payload.results.coordinate_options : [];
    const initialRows = Array.isArray(payload?.results?.option_gain_rows)
      ? payload.results.option_gain_rows : [];
    const scenarios = new Map();
    coordinateOptions.forEach((coordinate) => {
      const key = String(coordinate?.scenario_key || "");
      if (key && !scenarios.has(key)) scenarios.set(key, scenarioLabel(coordinate));
    });
    initialRows.forEach((entry) => {
      const key = String(entry?.scenario_key || "");
      if (key && !scenarios.has(key)) scenarios.set(key, entry?.scenario_label || key);
    });

    const result = node("div", "simc-benchmark-gain-results");
    const resultShell = { body: result };
    renderOptionGain(resultShell, payload, { detailUrl });
    if (scenarios.size < 2) {
      shell.body.replaceChildren(result);
      return;
    }

    const params = new URLSearchParams(syncLocation ? window.location.search : "");
    const currentScenario = String(initialRows[0]?.scenario_key || "");
    const requestedScenario = params.get("scenario") || currentScenario;
    const selectedScenario = scenarios.has(requestedScenario)
      ? requestedScenario : scenarios.keys().next().value;
    const controls = node("div", "simc-benchmark-spec-controls");
    const label = node("label", "simc-benchmark-filter");
    label.appendChild(node("span", "simc-benchmark-filter-label", "场景"));
    const select = node("select", "simc-benchmark-filter-select");
    scenarios.forEach((text, value) => {
      const option = node("option", "", text); option.value = value; select.appendChild(option);
    });
    select.value = selectedScenario;
    label.appendChild(select);
    controls.appendChild(label);

    const syncUrl = () => {
      if (!syncLocation) return;
      const next = new URLSearchParams(window.location.search);
      next.set("scenario", select.value);
      next.delete("spec"); next.delete("profile"); next.delete("selected");
      window.history.replaceState(null, "", `${window.location.pathname}?${next.toString()}`);
    };
    syncUrl();

    let requestController = null;
    select.addEventListener("change", async () => {
      syncUrl();
      if (!detailUrl) return;
      if (requestController) requestController.abort();
      requestController = new AbortController();
      const current = requestController;
      const query = new URLSearchParams();
      query.set("selected", "1");
      query.set("scenario", select.value);
      result.replaceChildren(state("正在加载场景收益对比…", "loading"));
      try {
        const nextPayload = await requestJson(`${detailUrl}?${query.toString()}`, { signal: current.signal });
        if (current !== requestController) return;
        renderOptionGain(resultShell, nextPayload, { detailUrl });
      } catch (error) {
        if (error?.name !== "AbortError" && current === requestController) {
          result.replaceChildren(state("场景收益对比加载失败，请稍后重试", "error"));
        }
      }
    });
    shell.body.replaceChildren(controls, result);
  }

  function renderResults(shell, payload, { syncLocation = false, detailUrl = "" } = {}) {
    if (payload?.result_view === "option_gain") {
      renderOptionGainByScenario(shell, payload, { syncLocation, detailUrl });
      return;
    }
    if (payload?.result_view === "spec_comparison") {
      renderSpecComparison(shell, payload, { syncLocation, detailUrl });
      return;
    }
    const coordinates = Array.isArray(payload?.results?.coordinates) ? payload.results.coordinates : [];
    let coordinateOptions = Array.isArray(payload?.results?.coordinate_options)
      ? payload.results.coordinate_options
      : coordinates;
    if (!coordinateOptions.length) { shell.body.replaceChildren(state("暂无已完成模拟结果", "not-ready")); return; }
    const params = new URLSearchParams(syncLocation ? window.location.search : "");
    const requested = {
      spec: params.get("spec") || "",
      talent: params.get("talent") || params.get("profile") || "",
      scenario: params.get("scenario") || "",
    };
    const dimensions = [["spec_key", "spec", "专精"], ["talent_key", "talent", "天赋字符串"], ["scenario_key", "scenario", "场景"]];
    const filters = node("div", "simc-benchmark-filters");
    const selected = {};
    dimensions.forEach(([key, labelKey, title]) => {
      const label = node("label", "simc-benchmark-filter"); label.appendChild(node("span", "simc-benchmark-filter-label", title));
      const select = node("select", "simc-benchmark-filter-select"); select.dataset.dimension = key;
      selected[key] = select; label.appendChild(select); filters.appendChild(label);
    });

    const availableCoordinates = (key) => coordinateOptions.filter((coordinate) => {
      if (key !== "spec_key" && String(coordinate?.spec_key || "") !== selected.spec_key.value) return false;
      if (key === "scenario_key" && String(coordinate?.talent_key || "") !== selected.talent_key.value) return false;
      return true;
    });
    const syncFilterOptions = (key, preferred = "") => {
      const [, labelKey] = dimensions.find(([dimension]) => dimension === key);
      const select = selected[key]; const previous = preferred || select.value; const options = new Map();
      availableCoordinates(key).forEach((coordinate) => {
        const value = String(coordinate?.[key] || "");
        const label = key === "scenario_key"
          ? scenarioLabel(coordinate)
          : String(coordinate?.labels?.[labelKey] || value);
        if (value && !options.has(value)) options.set(value, label);
      });
      select.replaceChildren();
      options.forEach((label, value) => { const option = node("option", "", label); option.value = value; select.appendChild(option); });
      select.value = options.has(previous) ? previous : (options.keys().next().value || "");
    };
    const syncDependentFilters = (preferredTalent = "", preferredScenario = "") => {
      syncFilterOptions("talent_key", preferredTalent);
      syncFilterOptions("scenario_key", preferredScenario);
    };
    syncFilterOptions("spec_key", requested.spec);
    syncDependentFilters(requested.talent, requested.scenario);

    const selectedResult = node("div", "simc-benchmark-cases");
    const syncUrl = () => {
      if (!syncLocation) return;
      const params = new URLSearchParams(window.location.search);
      params.set("spec", selected.spec_key.value);
      params.set("talent", selected.talent_key.value);
      params.set("scenario", selected.scenario_key.value);
      params.delete("profile");
      params.delete("selected");
      window.history.replaceState(null, "", `${window.location.pathname}?${params.toString()}`);
    };
    const matchesSelection = (item) => dimensions.every(
      ([key]) => String(item?.[key] || "") === selected[key].value,
    );
    const renderCoordinateResult = (rows) => {
      const coordinate = rows.find(matchesSelection) || rows[0];
      selectedResult.replaceChildren(
        coordinate ? renderCoordinate(coordinate, { detailUrl }) : state("当前筛选条件下没有结果", "empty"),
      );
    };
    let coordinateRequestController = null;
    const loadSelectedCoordinate = async () => {
      syncUrl();
      if (!detailUrl) {
        renderCoordinateResult(coordinates);
        return;
      }
      if (coordinateRequestController) coordinateRequestController.abort();
      coordinateRequestController = new AbortController();
      const requestController = coordinateRequestController;
      const params = new URLSearchParams();
      params.set("selected", "1");
      params.set("spec", selected.spec_key.value);
      params.set("talent", selected.talent_key.value);
      params.set("scenario", selected.scenario_key.value);
      selectedResult.replaceChildren(state("正在加载当前结果…", "loading"));
      try {
        const nextPayload = await requestJson(`${detailUrl}?${params.toString()}`, { signal: requestController.signal });
        if (requestController !== coordinateRequestController) return;
        const rows = Array.isArray(nextPayload?.results?.coordinates) ? nextPayload.results.coordinates : [];
        const nextOptions = Array.isArray(nextPayload?.results?.coordinate_options)
          ? nextPayload.results.coordinate_options
          : [];
        if (nextOptions.length) coordinateOptions = nextOptions;
        const resolved = rows[0] || null;
        syncFilterOptions("spec_key", String(resolved?.spec_key || ""));
        syncDependentFilters(
          String(resolved?.talent_key || ""),
          String(resolved?.scenario_key || ""),
        );
        syncUrl();
        renderCoordinateResult(rows);
      } catch (error) {
        if (error?.name !== "AbortError" && requestController === coordinateRequestController) {
          selectedResult.replaceChildren(state("当前结果加载失败，请稍后重试", "error"));
        }
      }
    };
    selected.spec_key.addEventListener("change", () => { syncDependentFilters(); loadSelectedCoordinate(); });
    selected.talent_key.addEventListener("change", () => { syncFilterOptions("scenario_key"); loadSelectedCoordinate(); });
    selected.scenario_key.addEventListener("change", loadSelectedCoordinate);
    renderCoordinateResult(coordinates);
    syncUrl();
    shell.body.replaceChildren(filters, selectedResult);
  }

  function applyPanelHeading(panel) {
    const name = String(panel?.name || "模拟结果");
    const description = String(panel?.description || "");
    const title = document.getElementById("simc-benchmarks-title");
    const descriptionCard = document.getElementById("simc-benchmarks-description");
    const copy = descriptionCard?.querySelector(".simc-benchmark-description-content");
    if (title) title.textContent = name;
    if (copy) {
      copy.replaceChildren(renderMarkdownDescription(description));
      descriptionCard.hidden = !description;
    }
    document.title = `${name} · WowDaily.cn`;
  }

  function panelShell(panel) {
    const article = node("article", "simc-benchmark-panel"); article.dataset.benchmarkPanelId = String(panel.id || "");
    const header = node("header", "simc-benchmark-panel-header"); const copy = node("div", "simc-benchmark-panel-copy");
    copy.append(node("h3", "simc-benchmark-panel-title", panel.name || panel.slug || ""));
    if (panel.description) copy.appendChild(renderMarkdownDescription(panel.description, "simc-benchmark-panel-description"));
    header.appendChild(copy);
    const body = node("div", "simc-benchmark-panel-body"); article.append(header, body); return { article, body };
  }

  async function loadPanel(panel, root, { setPageHeading = false } = {}) {
    const shell = panelShell(panel); root.appendChild(shell.article); shell.body.appendChild(state("正在加载模拟结果…", "loading"));
    try {
      const panelId = panel.id;
      const detailUrl = `${LIST_URL}${encodeURIComponent(String(panelId))}/`;
      const params = new URLSearchParams(setPageHeading ? window.location.search : "");
      params.set("selected", "1");
      const payload = await requestJson(`${detailUrl}?${params.toString()}`);
      if (payload.status === "ready") {
        if (setPageHeading) applyPanelHeading(payload.panel || panel);
        renderResults(shell, payload, { syncLocation: setPageHeading, detailUrl });
      } else if (payload.status === "scenario_unavailable") {
        const link = node("a", "underline", "查看当前场景");
        link.href = window.location.pathname;
        shell.body.replaceChildren(state("链接中的场景已不在当前榜单。", "not-ready"), link);
      } else shell.body.replaceChildren(state(
        payload.results?.snapshot?.state === "building"
          ? "结果快照正在后台生成，请稍后刷新；不会重新启动模拟。"
          : "暂无已完成模拟结果", "not-ready"));
    } catch (_) { shell.body.replaceChildren(state("Benchmark 结果加载失败，请稍后重试", "error")); }
  }

  function renderPanelList(root, panels) {
    const list = node("div", "simc-benchmark-list");
    list.setAttribute("role", "list");

    const listHeader = node("div", "simc-benchmark-list-header");
    listHeader.setAttribute("aria-hidden", "true");
    listHeader.append(
      node("span", "", "模拟任务"),
      node("span", "", "更新时间"),
      node("span", "", "操作"),
    );
    list.appendChild(listHeader);

    panels.forEach((panel) => {
      const panelId = Number(panel?.id);
      if (!Number.isInteger(panelId) || panelId <= 0) return;
      const panelName = panel?.name || "未命名基线任务";
      const link = node("a", "simc-benchmark-list-row");
      link.href = `/portal/simc-benchmarks/${encodeURIComponent(String(panel.id))}/`;
      link.setAttribute("role", "listitem");
      link.setAttribute("aria-label", `查看 ${panelName} 的模拟结果`);

      const copy = node("div", "simc-benchmark-list-copy");
      copy.append(
        node("span", "simc-benchmark-list-kicker", "公开模拟任务"),
        node("h2", "simc-benchmark-list-name", panelName),
      );
      if (panel?.description) {
        copy.appendChild(renderMarkdownDescription(panel.description, "simc-benchmark-list-description"));
      }

      const meta = node("div", "simc-benchmark-list-meta");
      const updateMetric = node("span", "simc-benchmark-list-metric");
      updateMetric.append(
        node("span", "simc-benchmark-list-metric-label", "数据更新"),
        node("strong", "simc-benchmark-list-metric-value", formatResultUpdateTime(panel?.result_updated_at)),
      );
      meta.append(updateMetric);

      const action = node("span", "simc-benchmark-list-action");
      action.append(
        node("span", "", "查看结果"),
        node("span", "simc-benchmark-list-arrow", "→"),
      );
      link.append(copy, meta, action);
      list.appendChild(link);
    });
    root.replaceChildren(list);
  }

  async function loadBenchmarks() {
    const root = document.getElementById("simc-benchmark-root"); if (!root) return;
    const panelId = root.dataset.panelId; root.setAttribute("aria-busy", "true");
    try {
      if (panelId) {
        root.replaceChildren();
        await loadPanel({ id: panelId }, root, { setPageHeading: true });
      }
      else {
        root.replaceChildren(state("正在加载公开 Benchmark 列表…", "loading"));
        const payload = await requestJson(LIST_URL);
        const panels = payload.status === "ready" && Array.isArray(payload.panels) ? payload.panels : [];
        if (!panels.length) root.replaceChildren(state("暂无公开的 Benchmark 面板", "empty"));
        else renderPanelList(root, panels);
      }
    } catch (_) { root.replaceChildren(state("Benchmark 列表加载失败，请稍后重试", "error")); }
    finally { root.setAttribute("aria-busy", "false"); }
  }

  document.addEventListener("DOMContentLoaded", loadBenchmarks);
})();
